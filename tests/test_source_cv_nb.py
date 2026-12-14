"""CloudVision (CVP / CVaaS) and NetBrain as inventory sources: import, deselect (EXCLUDE), tag filter, review
of new devices, name / IP changes on sync, hand records kept, discovery for the console, periodic sync."""
from __future__ import annotations

import json

import httpx
import pytest
import yaml

from atlas_inventory import autosync, config, interview as iv, source, source_more
from conftest import SECRET


def cfg():
    return config.load()


def cv_dev(serial, host, status="STREAMING_STATUS_ACTIVE"):
    return {"result": {"value": {"key": {"deviceId": serial}, "hostname": host, "fqdn": f"{host}.lab",
                                 "modelName": "DCS-7050", "softwareVersion": "4.32", "streamingStatus": status},
                       "type": "INITIAL"}}


def cv_tag(serial, label, value, ws=""):
    return {"result": {"value": {"key": {"workspaceId": ws, "elementType": "ELEMENT_TYPE_DEVICE", "label": label,
                                         "value": value, "deviceId": serial}}}}


class FakeCV:
    def __init__(self):
        self.devs = [cv_dev("SN1", "DC1-LEAF1"), cv_dev("SN2", "DC1-LEAF2"), cv_dev("SN3", "DC2-LEAF1"),
                     cv_dev("SN4", "DC1-OLD", status="STREAMING_STATUS_INACTIVE")]
        self.tags = [cv_tag("SN1", "dc", "dc1"), cv_tag("SN2", "dc", "dc1"), cv_tag("SN2", "role", "leaf"),
                     cv_tag("SN3", "dc", "dc2"), cv_tag("SN4", "dc", "dc1"), cv_tag("SN3", "dc", "dc1", ws="ws9")]
        self.ips = {"SN1": "10.1.0.1", "SN2": "10.1.0.2", "SN3": "10.2.0.1", "SN4": "10.1.0.9"}
        self.writes = 0

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.method != "GET":
            self.writes += 1
            return httpx.Response(405)
        if req.headers.get("authorization") != "Bearer cv-tok":
            return httpx.Response(401)
        path = req.url.path
        if path == "/api/resources/inventory/v1/Device/all":
            return httpx.Response(200, text="\n".join(json.dumps(x) for x in self.devs))
        if path == "/api/resources/tag/v2/TagAssignment/all":
            return httpx.Response(200, text="\n".join(json.dumps(x) for x in self.tags))
        if path == "/cvpservice/inventory/devices":
            return httpx.Response(200, json=[{"serialNumber": k, "ipAddress": v} for k, v in self.ips.items()])
        return httpx.Response(404)


@pytest.fixture
def cv(vault, monkeypatch):
    (vault / "CREDENTIALS.yml").write_text((vault / "CREDENTIALS.yml").read_text()
                                           + "- {TAG: CVP_TOKEN, TYPE: API_TOKEN, API_KEY: cv-tok}\n"
                                           + "- {TAG: NB_LOGIN, TYPE: LOGIN, USERNAME: api, LOGIN_PASSWORD: nb-pw}\n")
    (vault / "INVENTORY_DC1.yml").write_text("META: {DESCRIPTION: dc1, DEFAULTS: {PRODUCTION: false}}\n"
                                             "INVENTORY:\n- {DEVICE_ID: HANDFW, DEVICE_NAME: HANDFW, DEVICE_ADDR: 10.9.9.9,"
                                             " OS: EOS, VENDOR: ARISTA, CREDENTIAL: FAB, CONN_TYPE: EAPI, PORT: 443,"
                                             " PRODUCTION: false, IS_ENABLED: true}\n")
    fake = FakeCV()
    monkeypatch.setattr(source, "TRANSPORT", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(source_more, "resolve_name", lambda n: None)
    return fake


CV = {"SOURCE": "cvp", "URL": "https://cvp.test", "AUTH_CREDENTIAL": "CVP_TOKEN", "VERIFY_TLS": "no",
      "FILTER": "tag=dc:dc1", "CRED_MAP": "*=FAB"}


def run(topic, answers=None, inv="DC1"):
    d = iv.start(cfg(), topic, host=True, inventory_name=inv)
    if answers:
        _, probs = iv.answer(cfg(), d["id"], answers, host=True)
        assert not probs, probs
    return d["id"], iv.preview(cfg(), d["id"], host=True)


def recs(vault, inv="DC1"):
    return {r["DEVICE_NAME"]: r for r in yaml.safe_load((vault / f"INVENTORY_{inv}.yml").read_text())["INVENTORY"]}


def test_cvp_import_tag_filter_and_deselect(cv, vault):
    did, pv = run("source_import", {**CV, "EXCLUDE": "cvp:SN2"})
    assert pv["errors"] == [], pv["errors"]
    assert any("add 2" in s for s in pv["summary"]) and any("deselected" in s and "DC1-LEAF2" in s for s in pv["summary"])
    iv.commit(cfg(), did, pv["commit_code"], host=True)
    r = recs(vault)
    assert set(r) == {"HANDFW", "DC1-LEAF1", "DC1-OLD"}                 # DC2 and the workspace-only tag left out
    assert r["DC1-LEAF1"]["SOURCE_ID"] == "cvp:SN1" and r["DC1-LEAF1"]["DEVICE_ADDR"] == "10.1.0.1"
    assert r["DC1-LEAF1"]["OS"] == "EOS" and r["DC1-LEAF1"]["TAGS"]["SITE"] == "DC1"
    assert r["DC1-OLD"]["IS_ENABLED"] is False                         # not streaming
    assert "SOURCE_ID" not in r["HANDFW"]                               # hand record kept as is
    src = yaml.safe_load((vault / "INVENTORY_DC1.yml").read_text())["META"]["SOURCE"]
    assert src["EXCLUDE"] == ["cvp:SN2"] and src["FILTER"] == {"tag": "dc:dc1"} and "cv-tok" not in str(src)
    assert cv.writes == 0


def test_device_order_does_not_change_the_preview_code(cv, vault):
    """CloudVision lists devices in a different order on each read: the commit must still match the preview."""
    did, pv = run("source_import", CV)
    cv.devs.reverse()
    cv.tags.reverse()
    assert iv.preview(cfg(), did, host=True)["commit_code"] == pv["commit_code"]
    iv.commit(cfg(), did, pv["commit_code"], host=True)
    assert {"DC1-LEAF1", "DC1-LEAF2"} <= set(recs(vault))


def test_sync_follows_name_and_ip_changes_and_review_mode(cv, vault):
    did, pv = run("source_import", {**CV, "NEW_DEVICES": "review", "APPROVE": "cvp:SN1, cvp:SN2, cvp:SN4"})
    iv.commit(cfg(), did, pv["commit_code"], host=True)
    assert {"DC1-LEAF1", "DC1-LEAF2"} <= set(recs(vault))
    cv.devs[0]["result"]["value"]["hostname"] = "DC1-LEAF1-NEW"
    cv.ips["SN2"] = "10.1.0.22"
    cv.devs.append(cv_dev("SN5", "DC1-LEAF5"))
    cv.tags.append(cv_tag("SN5", "dc", "dc1"))
    cv.ips["SN5"] = "10.1.0.5"
    did, pv = run("inventory_sync")
    assert pv["pending"] == [{"sid": "cvp:SN5", "name": "DC1-LEAF5", "addr": "10.1.0.5", "os": "EOS"}]
    assert any("DEVICE_NAME DC1-LEAF1 -> DC1-LEAF1-NEW" in s for s in pv["summary"])
    assert any("DEVICE_ADDR 10.1.0.2 -> 10.1.0.22" in s for s in pv["summary"])
    iv.commit(cfg(), did, pv["commit_code"], host=True)
    r = recs(vault)
    assert "DC1-LEAF1-NEW" in r and "DC1-LEAF5" not in r and r["DC1-LEAF2"]["DEVICE_ADDR"] == "10.1.0.22"
    did, pv = run("inventory_sync", {"APPROVE": "cvp:SN5"})              # the OK from the console
    iv.commit(cfg(), did, pv["commit_code"], host=True)
    assert "DC1-LEAF5" in recs(vault)


def test_discover_for_the_picker(cv, vault):
    src = {"TYPE": "cvp", "URL": "https://cvp.test", "AUTH_CREDENTIAL": "CVP_TOKEN", "VERIFY_TLS": False,
           "FILTER": {"tag": "dc1"}, "EXCLUDE": ["cvp:SN4"], "CRED_MAP": "*=FAB"}
    res = source.discover(cfg(), src, [{"DEVICE_NAME": "DC1-LEAF1", "DEVICE_ADDR": "10.1.0.1", "SOURCE_ID": "cvp:SN1"},
                                       {"DEVICE_NAME": "GONE", "DEVICE_ADDR": "10.1.0.8", "SOURCE_ID": "cvp:SN8"}])
    st = {d["name"]: d["status"] for d in res["devices"]}
    assert st == {"DC1-LEAF1": "in", "DC1-LEAF2": "new", "DC1-OLD": "excluded", "GONE": "gone"}
    assert "cv-tok" not in json.dumps(res)


def test_cvaas_without_ips_resolves_names(vault, cv, monkeypatch):
    cv.ips.clear()
    monkeypatch.setattr(source_more, "resolve_name", lambda n: {"DC1-LEAF1.lab": "10.1.0.1"}.get(n))
    src = {"TYPE": "cvaas", "URL": "https://www.arista.io", "AUTH_CREDENTIAL": "CVP_TOKEN", "CRED_MAP": "*=FAB",
           "FILTER": {"tag": "dc:dc1", "streaming": "active"}}
    res = source.discover(cfg(), src, [])
    rows = {d["name"]: d for d in res["devices"]}
    assert rows["DC1-LEAF1"]["addr"] == "10.1.0.1" and rows["DC1-LEAF1"]["sid"] == "cvaas:SN1"
    assert "DC1-OLD" not in rows and any("no management address" in n for n in res["notes"])


def test_bad_cv_token(cv, vault):
    (vault / "CREDENTIALS.yml").write_text((vault / "CREDENTIALS.yml").read_text().replace("cv-tok", "wrong"))
    _, pv = run("source_import", CV)
    assert any("service account was refused" in e for e in pv["errors"])


class FakeNB:
    def __init__(self):
        self.devs = [{"id": f"id{i}", "hostname": f"NB-SW{i}", "mgmtIP": f"10.5.0.{i}", "subTypeName": "Arista Switch",
                      "vendor": "Arista", "site": "My Network/DC1"} for i in range(1, 131)]
        self.devs.append({"id": "idx", "hostname": "NB-FW1", "mgmtIP": "10.5.1.1", "subTypeName": "Palo Alto Firewall",
                          "vendor": "Palo Alto Networks"})
        self.calls, self.logged_out, self.domain = [], False, None

    def handler(self, req: httpx.Request) -> httpx.Response:
        p = req.url.path.removeprefix("/ServicesAPI/API/V1/")
        self.calls.append((req.method, p))
        ok = {"statusCode": 790200}
        if p == "Session" and req.method == "POST":
            body = json.loads(req.content)
            if body != {"username": "api", "password": "nb-pw"}:
                return httpx.Response(200, json={"statusCode": 795007, "statusDescription": "wrong login"})
            return httpx.Response(200, json={**ok, "token": "nbtok"})
        if req.headers.get("token") != "nbtok":
            return httpx.Response(401)
        if p == "Session" and req.method == "DELETE":
            self.logged_out = True
            return httpx.Response(200, json=ok)
        if p == "CMDB/Tenants":
            return httpx.Response(200, json={**ok, "tenants": [{"tenantId": "t1", "tenantName": "Default"}]})
        if p == "CMDB/Domains":
            return httpx.Response(200, json={**ok, "domains": [{"domainId": "d1", "domainName": "Lab"},
                                                               {"domainId": "d2", "domainName": "Prod"}]})
        if p == "Session/CurrentDomain":
            self.domain = json.loads(req.content)
            return httpx.Response(200, json=ok)
        skip, lim = int(req.url.params.get("skip", 0)), int(req.url.params.get("limit", 100))
        rows = self.devs
        if p == "CMDB/Sites/Devices":
            rows = [d for d in rows if d.get("site") == req.url.params.get("sitePath")]
        return httpx.Response(200, json={**ok, "devices": rows[skip:skip + lim]})


def test_netbrain_login_domain_paging_and_site(vault, cv, monkeypatch):
    fake = FakeNB()
    monkeypatch.setattr(source, "TRANSPORT", httpx.MockTransport(fake.handler))
    did, pv = run("source_import", {"SOURCE": "netbrain", "URL": "https://nb.test", "AUTH_CREDENTIAL": "NB_LOGIN",
                                    "TENANT": "Default", "DOMAIN": "Lab", "CRED_MAP": "*=FAB"})
    assert pv["errors"] == [], pv["errors"]
    assert any("add 131" in s for s in pv["summary"])
    assert fake.domain == {"tenantId": "t1", "domainId": "d1"} and fake.logged_out
    assert ("GET", "CMDB/Devices") in fake.calls and "nb-pw" not in json.dumps(pv)
    iv.commit(cfg(), did, pv["commit_code"], host=True)
    r = recs(vault)
    assert r["NB-SW1"]["OS"] == "EOS" and r["NB-SW1"]["SOURCE_ID"] == "netbrain:id1"
    assert r["NB-FW1"]["OS"] == "PANOS"
    src = {"TYPE": "netbrain", "URL": "https://nb.test", "AUTH_CREDENTIAL": "NB_LOGIN", "TENANT": "Default",
           "DOMAIN": "Lab", "FILTER": {"site": "My Network/DC1"}}
    assert len(source.discover(cfg(), src, [])["devices"]) == 130


def test_autosync_due_runs_and_records(cv, vault):
    did, pv = run("source_import", {**CV, "SYNC_HOURS": "6"})
    iv.commit(cfg(), did, pv["commit_code"], host=True)
    assert autosync.due(cfg()) == ["DC1"]
    r = autosync.run(cfg(), "DC1")
    assert r["result"] == "no change" and autosync.due(cfg()) == []
    cv.ips["SN1"] = "10.1.0.111"
    r = autosync.run(cfg(), "DC1")
    assert r["result"] == "synced" and recs(vault)["DC1-LEAF1"]["DEVICE_ADDR"] == "10.1.0.111"
    assert autosync.load_state(cfg())["DC1"]["result"] == "synced"
    assert autosync.due(cfg(), now=autosync.load_state(cfg())["DC1"]["at"] + 6 * 3600) == ["DC1"]
    (vault / "CREDENTIALS.yml").write_text((vault / "CREDENTIALS.yml").read_text().replace("cv-tok", "bad"))
    r = autosync.run(cfg(), "DC1")
    assert r["result"] == "error" and recs(vault)["DC1-LEAF1"]["DEVICE_ADDR"] == "10.1.0.111"
    assert SECRET not in json.dumps(autosync.load_state(cfg()))
