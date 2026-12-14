"""CloudVision (on-prem CVP and CVaaS) and NetBrain as inventory sources for source.py (import + sync).

Both give source.Device rows, so the rest (plan, preview, commit, sync, disable-not-delete, hand records kept,
CRED_MAP) is the NetBox code unchanged. Filters are applied here, on the device list (neither API filters the
way NetBox does).

CloudVision (Resource API over REST, service-account token as an API_TOKEN credential):
    GET /api/resources/inventory/v1/Device/all          hostname, FQDN, serial, model, EOS, streaming state
    GET /api/resources/tag/v2/TagAssignment/all         device tags (label:value), mainline workspace only
    GET /cvpservice/inventory/devices                   management IPs where the server still has it (on-prem
                                                        CVP); otherwise the FQDN / hostname is resolved by DNS
    SOURCE_ID cvp:<serial> or cvaas:<serial>. A device that stops streaming is disabled (IS_ENABLED false).
    FILTER: tag=dc:dc1 (or tag=dc1: any label), name=<text in the hostname>, streaming=active

NetBrain (REST API V1, a LOGIN credential: USERNAME + LOGIN_PASSWORD; TENANT and DOMAIN names):
    POST /ServicesAPI/API/V1/Session, PUT Session/CurrentDomain, GET CMDB/Devices (paged),
    GET CMDB/Sites/Devices?sitePath=... for FILTER site=, GET CMDB/DeviceGroups/Devices for FILTER group=;
    DELETE Session at the end. SOURCE_ID netbrain:<device id>.
    FILTER: site=My Network/DC1, group=<device group>, name=<text in the hostname>

Both are written to the vendors' published APIs and tested with recorded-shape fakes; neither has been run
against a real CloudVision or NetBrain yet (2026-12-12).
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket

import httpx

SITE_LABELS = ("site", "dc", "datacenter", "data-center", "location")
ROLE_LABELS = ("role", "device-role", "devicerole")
NB_TYPES = {"arista": "EOS", "nexus": "NXOS", "ios xe": "IOSXE", "ios-xe": "IOSXE", "asa": "ASA",
            "palo alto": "PANOS", "junos": "JUNOS", "juniper": "JUNOS", "ios": "IOS", "cisco router": "IOS",
            "cisco switch": "IOS", "fortigate": "FORTIOS"}


def resolve_name(name: str) -> str | None:
    """A host name's first IPv4 address (tests replace this)."""
    try:
        for fam, *_rest, sa in socket.getaddrinfo(name, None, socket.AF_INET):
            return sa[0]
    except (OSError, UnicodeError):
        return None
    return None


def _ip(v) -> str | None:
    try:
        return str(ipaddress.ip_address(str(v).split("/")[0])) if v else None
    except ValueError:
        return None


def _rows(text: str) -> list[dict]:
    """A Resource API answer: one JSON object per line ({"result": {"value": ...}}) or a JSON array."""
    s = (text or "").strip()
    items = json.loads(s) if s.startswith("[") else [json.loads(x) for x in s.splitlines() if x.strip()]
    out = []
    for it in items:
        v = ((it.get("result") or it) if isinstance(it, dict) else {}).get("value")
        if isinstance(v, dict):
            out.append(v)
    return out


def _match_name(flt: dict, name: str) -> bool:
    want = str(flt.get("name") or "").strip().lower()
    return not want or want in name.lower()


class CloudVision:
    def __init__(self, url: str, token: str, verify: bool = True, transport=None, kind: str = "cvp"):
        from .source import TRANSPORT, SourceError, _url_ok
        self.kind, self.err = kind, SourceError
        u = _url_ok(url)
        self.notes: list[str] = []
        self.http = httpx.Client(base_url=u, timeout=60, verify=verify,
                                 transport=transport if transport is not None else TRANSPORT,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})

    def _get(self, path: str, optional: bool = False) -> httpx.Response | None:
        try:
            r = self.http.get(path)
        except httpx.HTTPError as e:
            if optional:
                return None
            raise self.err(f"{self.kind}: cannot reach {self.http.base_url} ({type(e).__name__})") from None
        if r.status_code in (401, 403) and not optional:
            raise self.err(f"{self.kind}: HTTP {r.status_code}: the service account was refused (check its API token)")
        if r.status_code >= 400:
            if optional:
                return None
            raise self.err(f"{self.kind} GET {path}: HTTP {r.status_code}")
        return r

    def tags(self) -> dict[str, list[str]]:
        r = self._get("/api/resources/tag/v2/TagAssignment/all", optional=True)
        if r is None:
            self.notes.append("device tags could not be read (tag/v2): tag filters match nothing")
            return {}
        out: dict[str, list[str]] = {}
        for v in _rows(r.text):
            k = v.get("key") or {}
            if k.get("workspaceId") not in (None, ""):
                continue                                        # a workspace not yet submitted
            if k.get("elementType") not in (None, "", "ELEMENT_TYPE_DEVICE"):
                continue                                        # interface tags
            did, label, val = k.get("deviceId"), k.get("label"), k.get("value")
            if did and label:
                out.setdefault(str(did), []).append(f"{label}:{val}")
        return out

    def addresses(self) -> dict[str, str]:
        r = self._get("/cvpservice/inventory/devices?provisioned=false", optional=True)
        out = {}
        if r is None:
            return out
        try:
            body = r.json()
        except ValueError:
            return out
        for d in body if isinstance(body, list) else []:
            ip = _ip(d.get("ipAddress"))
            if d.get("serialNumber") and ip:
                out[str(d["serialNumber"])] = ip
        return out

    def devices(self, flt: dict | None = None):
        from .source import MAX_DEVICES, Device
        flt = {str(k).lower(): v for k, v in (flt or {}).items()}
        rows = _rows(self._get("/api/resources/inventory/v1/Device/all").text)
        if len(rows) > MAX_DEVICES:
            raise self.err(f"more than {MAX_DEVICES} devices: narrow it with FILTER")
        tags, ips = self.tags(), self.addresses()
        want_tag = str(flt.get("tag") or "").strip().lower()
        out, unresolved = [], []
        for v in rows:
            serial = str((v.get("key") or {}).get("deviceId") or "")
            name = str(v.get("hostname") or "").strip()
            if not serial:
                continue
            ts = sorted(tags.get(serial, []))
            if want_tag and not any(want_tag == t.lower() or want_tag == t.split(":", 1)[1].lower() for t in ts):
                continue
            if not _match_name(flt, name):
                continue
            active = str(v.get("streamingStatus") or "") == "STREAMING_STATUS_ACTIVE"
            if str(flt.get("streaming") or "").lower() == "active" and not active:
                continue
            addr = ips.get(serial)
            if not addr:
                for n in (v.get("fqdn"), name):
                    addr = _ip(n) or (resolve_name(n) if n else None)
                    if addr:
                        break
                if not addr:
                    unresolved.append(name or serial)
            lab = {t.split(":", 1)[0].lower(): t.split(":", 1)[1] for t in ts if ":" in t}
            site = next((lab[k] for k in SITE_LABELS if lab.get(k)), "")
            role = next((lab[k] for k in ROLE_LABELS if lab.get(k)), "")
            out.append(Device(sid=f"{self.kind}:{serial}", name=name, addr=addr,
                              platform=["EOS", "arista-eos"], vendor="Arista", site=site, role=role,
                              tags=ts, active=active))
        if unresolved:
            self.notes.append(f"no management address for {len(unresolved)} device(s) (not in CloudVision's "
                              f"device list, and the name does not resolve in DNS): {', '.join(unresolved[:10])}")
        return out


class NetBrain:
    def __init__(self, url: str, user: str, password: str, verify: bool = True, transport=None,
                 tenant: str | None = None, domain: str | None = None):
        from .source import TRANSPORT, SourceError, _url_ok
        self.kind, self.err, self.notes = "netbrain", SourceError, []
        u = _url_ok(url)
        self.http = httpx.Client(base_url=u + "/ServicesAPI/API/V1/", timeout=60, verify=verify,
                                 transport=transport if transport is not None else TRANSPORT,
                                 headers={"Accept": "application/json", "Content-Type": "application/json"})
        self.tenant, self.domain, self.token = tenant, domain, None
        self._user, self._pw = user, password

    def _call(self, method: str, path: str, **kw) -> dict:
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise self.err(f"netbrain: cannot reach {self.http.base_url} ({type(e).__name__})") from None
        if r.status_code in (401, 403):
            raise self.err(f"netbrain: HTTP {r.status_code}: the login was refused")
        if r.status_code >= 400:
            raise self.err(f"netbrain {method} {path}: HTTP {r.status_code}")
        try:
            body = r.json()
        except ValueError:
            body = {}
        code = body.get("statusCode") if isinstance(body, dict) else None
        if code not in (None, 790200):
            raise self.err(f"netbrain {path}: {body.get('statusDescription') or code}")
        return body if isinstance(body, dict) else {}

    def login(self) -> None:
        body = self._call("POST", "Session", json={"username": self._user, "password": self._pw})
        self._pw = None
        self.token = body.get("token")
        if not self.token:
            raise self.err("netbrain: the login returned no token")
        self.http.headers["Token"] = self.token
        if self.tenant or self.domain:
            ts = self._call("GET", "CMDB/Tenants").get("tenants") or []
            t = next((x for x in ts if str(x.get("tenantName")).lower() == str(self.tenant or "").lower()),
                     ts[0] if len(ts) == 1 else None)
            if not t:
                raise self.err(f"netbrain: no tenant {self.tenant!r} ({', '.join(str(x.get('tenantName')) for x in ts)})")
            ds = self._call("GET", "CMDB/Domains", params={"tenantId": t.get("tenantId")}).get("domains") or []
            d = next((x for x in ds if str(x.get("domainName")).lower() == str(self.domain or "").lower()),
                     ds[0] if len(ds) == 1 else None)
            if not d:
                raise self.err(f"netbrain: no domain {self.domain!r} ({', '.join(str(x.get('domainName')) for x in ds)})")
            self._call("PUT", "Session/CurrentDomain", json={"tenantId": t.get("tenantId"),
                                                             "domainId": d.get("domainId")})

    def logout(self) -> None:
        if self.token:
            try:
                self.http.request("DELETE", "Session")
            except httpx.HTTPError:
                pass
            self.token = None

    def _all(self, path: str, params: dict) -> list[dict]:
        from .source import MAX_DEVICES
        out, skip, lim = [], 0, 100
        while True:
            body = self._call("GET", path, params={**params, "skip": skip, "limit": lim})
            got = body.get("devices") or []
            out += got
            if len(out) > MAX_DEVICES:
                raise self.err(f"more than {MAX_DEVICES} devices: narrow it with FILTER")
            if len(got) < lim:
                return out
            skip += lim

    def devices(self, flt: dict | None = None):
        from .source import Device
        flt = {str(k).lower(): v for k, v in (flt or {}).items()}
        self.login()
        try:
            if flt.get("site"):
                rows = self._all("CMDB/Sites/Devices", {"sitePath": str(flt["site"])})
            elif flt.get("group"):
                rows = self._all("CMDB/DeviceGroups/Devices", {"deviceGroupName": str(flt["group"])})
            else:
                rows = self._all("CMDB/Devices", {})
        finally:
            self.logout()
        out = []
        for r in rows:
            name = str(r.get("hostname") or r.get("name") or "").strip()
            if not _match_name(flt, name):
                continue
            typ = " ".join(str(r.get(k) or "") for k in ("subTypeName", "devTypeName", "vendor", "model")).lower()
            guess = next((os_ for key, os_ in NB_TYPES.items() if key in typ), None)
            plat = [x for x in (guess, r.get("subTypeName"), r.get("devTypeName")) if x]
            out.append(Device(sid=f"netbrain:{r.get('id')}", name=name, addr=_ip(r.get("mgmtIP")),
                              platform=[str(x) for x in plat], vendor=str(r.get("vendor") or ""),
                              site=str(r.get("site") or flt.get("site") or ""), role="",
                              tags=[f"group:{flt['group']}"] if flt.get("group") else [], active=True))
        return out
