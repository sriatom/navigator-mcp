"""Check a generated change file (configs for several devices, one section each) against the project's own
device configs, before anyone pushes it. Deterministic: no model involved.

A change file looks like this (the format NAVIGATOR asks for):

    ================================================================================
     BOS-SAN-NEX-93360A                      <- the device's real hostname
    ================================================================================
    configure terminal
    interface Vlan3102
      ...

Sections are applied in file order to the devices' running configs (taken from the project's files, also
from full captures with show output around them), and checked:

  header     the section names a device by its real hostname (an alias fails; the closest hostname is named)
  stp        spanning-tree priority is a multiple of 4096 up to 61440; NX-OS takes it as
             "spanning-tree vlan N priority P" (not under "vlan N"); a device that sets a VLAN's priority
             becomes root: no other device carrying the VLAN has an equal or lower priority
  hsrp       HSRP groups above 255 need "hsrp version 2" (NX-OS) / "standby version 2" (IOS); the virtual IP is
             inside the interface's subnet
  platform   no IOS commands on NX-OS ("standby") and no NX-OS ones on IOS ("hsrp N")
  source     every address the change adds is in some source config (not made up)
  vlan_name  a VLAN's existing name on that device is not changed by the way
  remove     "no interface X" names an interface the device has
  steps      after each section, in file order, no interface address is on two devices; a removed interface's
             addresses are configured somewhere at the end
  expect     the task's own expectations, when given: sections for these hostnames, these devices root for
             these VLANs, addresses kept (a move)
  batfish    optional: before / after running configs through Batfish (parse errors, undefined references)

Result: {"status": pass | warn | fail, "fails": n, "warns": n, "findings": [{rule, level, device, message}]}.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from pathlib import Path

HEADER = re.compile(r"^=+[ \t]*\n[ \t]*(\S[^\n]*?)[ \t]*\n=+[ \t]*$", re.M)
PROMPT = re.compile(r"^[A-Za-z0-9_.-]+[#>]\s*\S")
SKIP = re.compile(r"^\s*(configure terminal|conf t|end|exit|copy run\S* start\S*|write mem\S*)\s*$", re.I)
IP = re.compile(r"\b(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\b")
PLATFORM_ID = {"nxos": "CISCO_NXOS", "ios": "CISCO_IOSXE"}


class CheckError(ValueError):
    pass


# ------------------------------------------------------------------ running configs
def running_config(text: str) -> str:
    """The running config out of a capture (show commands, prompts and echoes around it); whole text if none."""
    lines = text.replace("\r", "").lstrip("﻿").splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith("!Command: show running-config")
                  or ln.startswith("Building configuration")), None)
    if start is None:
        start = next((i for i, ln in enumerate(lines) if re.match(r"^version \d", ln)), None)
    if start is None:
        return "\n".join(lines) + "\n"
    out = []
    for ln in lines[start:]:
        if PROMPT.match(ln) and not ln.startswith("!"):
            break
        if re.match(r"^(show|sh)\s", ln):            # commands typed while the output scrolled
            continue
        out.append(ln)
        if ln.strip() == "end" and not ln.startswith(" "):
            break
    return "\n".join(out) + "\n"


def _vlans(spec: str) -> list[int]:
    out = []
    for part in spec.split(","):
        part = part.strip()
        if re.fullmatch(r"\d+-\d+", part):
            a, b = map(int, part.split("-"))
            out += range(a, b + 1)
        elif part.isdigit():
            out.append(int(part))
    return out


@dataclass
class Device:
    hostname: str
    platform: str                                    # nxos | ios
    config: str = ""                                 # the running config text
    source: str = ""                                 # the project file it came from
    interfaces: dict[str, list[str]] = field(default_factory=dict)
    vlans: dict[int, str | None] = field(default_factory=dict)
    stp: dict[int, int] = field(default_factory=dict)

    def addresses(self) -> dict[str, str]:
        """interface address (not HSRP virtual IPs) -> interface, for interfaces not shut down."""
        out = {}
        for name, block in self.interfaces.items():
            if any(b.strip() == "shutdown" for b in block):
                continue
            for ln in block:
                ip = _if_address(ln)
                if ip:
                    out[ip] = name
        return out

    def copy(self) -> "Device":
        return Device(self.hostname, self.platform, self.config, self.source,
                      {k: list(v) for k, v in self.interfaces.items()}, dict(self.vlans), dict(self.stp))


def _if_address(ln: str) -> str | None:
    m = re.match(r"^\s+ip address (\d+\.\d+\.\d+\.\d+)(?:/\d+|\s+\d+\.\d+\.\d+\.\d+)?(\s+secondary)?\s*$", ln)
    return m.group(1) if m else None


def _if_networks(block: list[str]) -> list:
    nets = []
    for ln in block:
        m = re.match(r"^\s+ip address (\d+\.\d+\.\d+\.\d+)(?:/(\d+)|\s+(\d+\.\d+\.\d+\.\d+))", ln)
        if m:
            try:
                nets.append(ipaddress.ip_interface(f"{m.group(1)}/{m.group(2) or m.group(3)}").network)
            except ValueError:
                pass
    return nets


def parse_device(text: str, source: str = "") -> Device | None:
    cfg = running_config(text)
    m = re.search(r"^hostname (\S+)", cfg, re.M)
    if not m:
        return None
    nxos = bool(re.search(r"^feature \S+|^!Command: show running-config", cfg, re.M))
    d = Device(m.group(1), "nxos" if nxos else "ios", cfg, source)
    cur = vlan = None
    for ln in cfg.splitlines():
        if not ln.strip() or ln.strip() == "!":
            cur = vlan = None
            continue
        if not ln.startswith(" "):
            cur = vlan = None
            if ln.startswith("interface "):
                cur = ln.split(None, 1)[1].strip()
                d.interfaces[cur] = []
            elif re.match(r"^vlan [\d,-]+\s*$", ln):
                ids = _vlans(ln.split(None, 1)[1])
                for v in ids:
                    d.vlans.setdefault(v, None)
                vlan = ids[0] if len(ids) == 1 else None
            else:
                sm = re.match(r"^spanning-tree vlan ([\d,-]+) priority (\d+)", ln)
                if sm:
                    for v in _vlans(sm.group(1)):
                        d.stp[v] = int(sm.group(2))
            continue
        if cur:
            d.interfaces[cur].append(ln.rstrip())
        elif vlan is not None:
            nm = re.match(r"^\s+name (.+)$", ln)
            if nm:
                d.vlans[vlan] = nm.group(1).strip()
    return d


def load_sources(pdir: Path, skip: tuple[str, ...] = ("OUT",)) -> dict[str, Device]:
    """hostname -> Device for every project file with a hostname line (OUT/ and dot files left out)."""
    pdir = Path(pdir)
    out = {}
    for p in sorted(pdir.rglob("*")):
        rel = p.relative_to(pdir).parts
        if not p.is_file() or rel[0] in skip or any(x.startswith(".") for x in rel) or p.stat().st_size > 20_000_000:
            continue
        try:
            d = parse_device(p.read_text(errors="replace"), str(p.relative_to(pdir)))
        except OSError:
            continue
        if d and d.hostname not in out:
            out[d.hostname] = d
    return out


# ------------------------------------------------------------------ the change file
def sections(text: str) -> list[tuple[str, list[str]]]:
    text = re.sub(r"^```\w*\s*$", "", text.replace("\r", ""), flags=re.M)
    hits = list(HEADER.finditer(text))
    if not hits:
        raise CheckError("no device sections: put each device under a header (a line of =, its hostname, "
                         "a line of =)")
    return [(h.group(1).strip(), text[h.end(): hits[i + 1].start() if i + 1 < len(hits) else len(text)].splitlines())
            for i, h in enumerate(hits)]


def _match(header: str, devices: dict) -> tuple[str | None, bool]:
    """(hostname, exact). A note in brackets ("BOS-9504A (source)") is not part of the name, and not exact."""
    bare = re.sub(r"\s*[(\[][^)\]]*[)\]]\s*", " ", header).strip()
    if bare != header:
        h, _ = _match(bare, devices)
        return h, False
    for h in devices:
        if h.lower() == header.lower():
            return h, True
    def toks(x):
        return [t for t in re.split(r"[-_\s]+", x.lower()) if t]

    def has(part, tokens):          # a whole part of the hostname, or (3+ characters) inside one
        return any(part == t or (len(part) >= 3 and part in t) for t in tokens)
    parts = toks(header)
    cands = [h for h in devices if parts and all(has(p, toks(h)) for p in parts)]
    return (cands[0], False) if len(cands) == 1 else (None, False)


def _ifname(name: str, dev: Device) -> str:
    n = name.replace(" ", "")
    for k in dev.interfaces:
        if k.replace(" ", "").lower() == n.lower():
            return k
    return n[0].upper() + n[1:] if n.lower().startswith("vlan") else n


def _strip_interface(cfg: str, name: str) -> str:
    out, skip = [], False
    for ln in cfg.splitlines():
        if not ln.startswith(" ") and ln.strip():
            skip = ln.strip().replace(" ", "").lower() == f"interface{name}".replace(" ", "").lower()
        if not skip:
            out.append(ln)
    return "\n".join(out) + "\n"


class _Findings(list):
    def add(self, rule, level, device, message):
        self.append({"rule": rule, "level": level, "device": device, "message": message})


def _apply(dev: Device, lines: list[str], f: _Findings, src: dict, known: set, touched_stp: dict) -> list[str]:
    """Apply one section to dev (in place), with the per-line rules. Returns the lines to append to its config."""
    h, nx = dev.hostname, dev.platform == "nxos"
    cur = vlan = None
    keep = []
    for raw in lines:
        ln = raw.rstrip().expandtabs(2)
        s = ln.strip()
        if not s or s.startswith(("!", "#")) or SKIP.match(ln):
            continue
        if not ln.startswith(" "):
            cur = vlan = None
            m = re.match(r"^no interface (\S+(?:\s\S+)?)$", s, re.I)
            if m:
                name = _ifname(m.group(1), dev)
                if name not in dev.interfaces:
                    f.add("remove", "warn", h, f"'{s}': {h} has no interface {m.group(1)}")
                dev.interfaces.pop(name, None)
                dev.config = _strip_interface(dev.config, name)
                continue
            keep.append(ln)
            m = re.match(r"^interface (\S+(?:\s\S+)?)$", s, re.I)
            if m:
                cur = _ifname(m.group(1), dev)
                dev.interfaces.setdefault(cur, [])
                continue
            m = re.match(r"^vlan ([\d,-]+)$", s)
            if m:
                ids = _vlans(m.group(1))
                for v in ids:
                    dev.vlans.setdefault(v, None)
                vlan = ids[0] if len(ids) == 1 else None
                continue
            m = re.match(r"^(no )?spanning-tree vlan ([\d,-]+) priority (\d+)$", s)
            if m:
                p = int(m.group(3))
                for v in _vlans(m.group(2)):
                    if m.group(1):
                        dev.stp.pop(v, None)
                    else:
                        dev.stp[v] = p
                        touched_stp.setdefault(v, set()).add(h)
                if not m.group(1) and (p % 4096 or p > 61440):
                    f.add("stp", "fail", h, f"'{s}': the priority must be a multiple of 4096 from 0 to 61440 "
                                            "(e.g. 4096 for the root, 8192 for the secondary)")
            continue
        keep.append(ln)
        if cur is not None:
            if s.startswith("no "):
                dev.interfaces[cur] = [b for b in dev.interfaces[cur] if b.strip() != s[3:]]
                continue
            if nx and re.match(r"^standby \d+", s):
                f.add("platform", "fail", h, f"interface {cur}: '{s}' is IOS; NX-OS uses 'hsrp <group>' with "
                                             "'ip', 'priority' and 'preempt' under it")
            if not nx and re.match(r"^hsrp \d+", s):
                f.add("platform", "fail", h, f"interface {cur}: '{s}' is NX-OS; IOS uses 'standby <group> ...'")
            for ip in IP.findall(s):
                if ip not in known and not ip.startswith("255."):
                    f.add("source", "warn", h, f"interface {cur}: {ip} is in no source config (made up?)")
            dev.interfaces[cur].append(ln)
        elif vlan is not None:
            m = re.match(r"^name (.+)$", s)
            if m:
                old = src[h].vlans.get(vlan) if h in src else None
                if old and old != m.group(1).strip():
                    f.add("vlan_name", "warn", h, f"vlan {vlan}: renames '{old}' to '{m.group(1).strip()}'")
                dev.vlans[vlan] = m.group(1).strip()
            elif nx and s.startswith("spanning-tree"):
                f.add("stp", "fail", h, f"vlan {vlan}: '{s}' is not NX-OS; use 'spanning-tree vlan {vlan} priority "
                                        "<multiple of 4096>' at the top level")
    return keep


def _hsrp_rules(dev: Device, ifs: set, f: _Findings):
    nx = dev.platform == "nxos"
    for name in sorted(ifs):
        blk = dev.interfaces.get(name)
        if blk is None:
            continue
        txt = "\n".join(blk)
        groups = [int(g) for g in re.findall(r"^\s+hsrp (\d+)\s*$" if nx else r"^\s+standby (\d+)\b", txt, re.M)]
        v2 = re.search(r"^\s+hsrp version 2" if nx else r"^\s+standby version 2", txt, re.M)
        if any(g > 255 for g in groups) and not v2:
            f.add("hsrp", "fail", dev.hostname, f"interface {name}: HSRP group {max(groups)} needs "
                                                f"'{'hsrp' if nx else 'standby'} version 2' (version 1 stops at 255)")
        nets = _if_networks(blk)
        vips = re.findall(r"^\s+ip (\d+\.\d+\.\d+\.\d+)\s*$" if nx else r"^\s+standby \d+ ip (\d+\.\d+\.\d+\.\d+)",
                          txt, re.M)
        for vip in vips:
            if nets and not any(ipaddress.ip_address(vip) in n for n in nets):
                f.add("hsrp", "fail", dev.hostname,
                      f"interface {name}: virtual IP {vip} is outside {', '.join(map(str, nets))}")


def _owners(state: dict) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for h, d in state.items():
        for ip, ifn in d.addresses().items():
            out.setdefault(ip, []).append(f"{h} {ifn}")
    return out


def check(change: str, devices: dict[str, Device], expect: dict | None = None, batfish: dict | None = None) -> dict:
    """change: the change file's text. devices: hostname -> Device (load_sources).
    expect (optional): {"hostnames": [...], "keep_addresses": true,
                        "root": {"vlans": [...], "primary": [hostnames], "secondary": [hostnames]}}:
    a primary must have a lower priority than every carrier of the VLAN but the primaries (other sites),
    a secondary lower than every carrier but the primaries and secondaries.
    batfish (optional): RUDDER's VALIDATION settings ({"MODE": "batfish", "HOST": ...})."""
    f = _Findings()
    state = {h: d.copy() for h, d in devices.items()}
    known = {ip for d in devices.values() for blk in d.interfaces.values() for ln in blk for ip in IP.findall(ln)}
    base_dups = {ip for ip, who in _owners(state).items() if len(who) > 1}
    touched_if: dict[str, set] = {}
    touched_stp: dict[int, set] = {}
    removed: list[tuple[str, str, list[str]]] = []
    added: dict[str, list[str]] = {}
    seen = []
    for i, (header, lines) in enumerate(sections(change), 1):
        h, exact = _match(header, devices)
        if not h:
            f.add("header", "fail", header, f"section {i} '{header}': no device with that hostname in the project")
            continue
        if not exact:
            f.add("header", "fail", header, f"section {i} '{header}': use the hostname {h}")
        seen.append(h)
        before = {k: list(v) for k, v in state[h].interfaces.items()}
        added.setdefault(h, []).extend(_apply(state[h], lines, f, devices, known, touched_stp))
        for name, blk in before.items():
            if name not in state[h].interfaces:
                removed.append((h, name, [a for a in map(_if_address, blk) if a]))
        touched_if.setdefault(h, set()).update(k for k, v in state[h].interfaces.items() if before.get(k) != v)
        for ip, who in sorted(_owners(state).items()):
            if len(who) > 1 and ip not in base_dups and any(w.startswith(h + " ") for w in who):
                f.add("steps", "fail", h, f"after section {i} ({header}) {ip} is on {' and '.join(who)}: remove it "
                                          "from the old device first (and say so), or use a new address")
    for h, ifs in touched_if.items():
        _hsrp_rules(state[h], ifs, f)
    now = {ip for d in state.values() for ip in d.addresses()}
    keep = bool((expect or {}).get("keep_addresses"))
    for h, name, addrs in removed:
        gone = [a for a in addrs if a not in now]
        if gone:
            f.add("steps" if not keep else "expect", "fail" if keep else "warn", h,
                  f"{name} removed; {', '.join(gone)} is configured nowhere now")
    for v, setters in sorted(touched_stp.items()):
        carriers = {h: d.stp.get(v, 32768) for h, d in state.items() if v in d.vlans}
        best = min((carriers[h] for h in setters if h in carriers), default=None)
        if best is None:
            continue
        others = {h: p for h, p in carriers.items() if h not in setters and p <= best}
        if others:
            f.add("stp", "fail", ",".join(sorted(setters)), f"vlan {v}: the root stays elsewhere: "
                  + ", ".join(f"{h} has priority {p}" for h, p in sorted(others.items())) + f" (the change sets {best})")
    if expect:
        for h in expect.get("hostnames") or []:
            if h not in seen:
                f.add("expect", "fail", h, f"no section for {h}")
        root = expect.get("root") or {}
        prim, sec = list(root.get("primary") or []), list(root.get("secondary") or [])
        for v in root.get("vlans") or []:
            carriers = {h: d.stp.get(int(v), 32768) for h, d in state.items() if int(v) in d.vlans}
            for role, want, beat in (("root", prim, set(prim)), ("secondary root", sec, set(prim) | set(sec))):
                for h in (x for x in want if x in carriers):
                    low = {o: p for o, p in carriers.items() if o not in beat and p <= carriers[h]}
                    if low:
                        f.add("expect", "fail", h, f"vlan {v}: should be the {role} but has priority {carriers[h]}; "
                              + ", ".join(f"{o} has {p}" for o, p in sorted(low.items())))
    if batfish:
        f.extend(_batfish(batfish, devices, state, added, sorted(touched_if)))
    fails = sum(1 for x in f if x["level"] == "fail")
    warns = sum(1 for x in f if x["level"] == "warn")
    return {"status": "fail" if fails else "warn" if warns else "pass", "fails": fails, "warns": warns,
            "sections": len(seen), "findings": list(f)}


def _batfish(cfg: dict, devices: dict, state: dict, added: dict, changed: list[str]) -> list[dict]:
    from rudder_devices import validation
    if not changed:
        return []
    before = {h: d.config for h, d in devices.items()}
    after = {h: (state[h].config.rstrip("\n") + "\n" + "\n".join(added.get(h, [])) + "\n") for h in before}
    s = type("S", (), {"validation": cfg, "consumer": "NAVI"})()
    r = validation.run(s, "check", before, after, {h: PLATFORM_ID[d.platform] for h, d in devices.items()},
                       changed, "config-check")
    if not r:
        return []
    lvl = {"fail": "fail", "warn": "warn"}.get(r["status"], "info")
    out = [{"rule": "batfish", "level": lvl, "device": ",".join(changed), "message": r["summary"]}]
    out += [{"rule": "batfish", "level": "info", "device": "", "message": d} for d in r.get("details") or []]
    return out


def report(res: dict, title: str = "") -> str:
    lines = [f"# Config check{': ' + title if title else ''}", "",
             f"**{res['status'].upper()}**: {res['fails']} fail(s), {res['warns']} warning(s), "
             f"{res['sections']} section(s)", ""]
    lines += [f"- {x['level'].upper()} [{x['rule']}] {x['device']}: {x['message']}" for x in res["findings"]]
    return "\n".join(lines) + "\n"
