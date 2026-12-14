"""ANY_READ (any safe read command on every inventory) and exec tickets (clear commands with /pushok)."""
from __future__ import annotations

import json
import types

import httpx
import pytest
from test_p3 import rig  # noqa: F401  (fixture)
from test_p4 import _decide, ch  # noqa: F401  (fixture: Changes with a Hermes approval channel)

from rudder_devices import adapters, execcmd
from rudder_devices.core import RudderError, Rudder, read_refusal, resolve_commands


@pytest.mark.parametrize("cmd", [
    "show ip route vrf all", "show interfaces Ethernet1/1 | include CRC|errors", "sh ip int br",
    "show running-config | section router bgp", "show version | json", "show bgp summary | display json",
    "show log | last 50", "ping 10.0.0.1 repeat 5", "traceroute 10.0.0.1", "show ip route vrf *",
    "show interfaces | no-more", "show mac address-table | count"])
def test_safe_reads(cmd):
    assert read_refusal(cmd) is None


@pytest.mark.parametrize("cmd,why", [
    ("configure terminal", "not a read command"), ("clear ip bgp *", "clear commands are a ticket"),
    ("reload", "not a read command"), ("copy run start", "not a read command"), ("debug ip packet", "not a read"),
    ("show run | redirect flash:x", "not an output filter"), ("show run | tee x", "not an output filter"),
    ("show run | append x", "not an output filter"), ("show config | save /tmp/x", "not an output filter"),
    ("show run | bash ls", "not an output filter"), ("show version; reload", "shell characters"),
    ("show log > x", "shell characters"), ("show $(id)", "shell characters"), ("show x\nreload", "shell characters"),
    ("ping 10.0.0.1 flood", "flood"), ("ping 10.0.0.1 repeat 100000", "at most 1000"),
    ("show conf | display foo", "display"), ("request system reboot", "not a read command"),
    ("bash", "not a read command")])
def test_refused(cmd, why):
    assert why in (read_refusal(cmd) or "")


def test_resolve_with_any_read():
    allow = {"system": ["show version"]}
    assert resolve_commands(allow, None, ["show ip route vrf MGMT | include 10.", "show version"], "IOSXE",
                            any_show=True) == ["show ip route vrf MGMT | include 10.", "show version"]
    with pytest.raises(RudderError, match="Not a safe read: clear counters"):
        resolve_commands(allow, None, ["clear counters"], "IOSXE", any_show=True)
    with pytest.raises(RudderError, match="ANY_READ"):
        resolve_commands(allow, None, ["show ip route"], "IOSXE", any_show=False)
    assert resolve_commands({}, None, ["show version"], "JUNOS", any_show=True) == ["show version"]


def test_any_read_modes(rig):  # noqa: F811
    s = rig["s"]
    labs = type(s)(**{**s.__dict__, "lab_inventories": ("LAB1",)})
    assert Rudder(labs).any_read("PROD") is True                                   # default: all
    assert Rudder(type(s)(**{**labs.__dict__, "any_read": "labs"})).any_read("PROD") is False
    assert Rudder(type(s)(**{**labs.__dict__, "any_read": "labs"})).any_read("LAB1") is True
    off = type(s)(**{**labs.__dict__, "any_read": "off"})
    assert Rudder(off).any_read("LAB1") is False
    assert Rudder(type(s)(**{**off.__dict__, "lab_any_show": True})).any_read("LAB1") is True


def test_read_any_show_on_device(rig):  # noqa: F811
    r = rig["rudder"]
    res = r.read("FAB", devices=["QALEAF1A"], commands=["show ip route vrf all | include 10."], via="ssh")
    assert res["devices"][0]["status"] == "ok"
    bad = r.read("FAB", devices=["QALEAF1A"], commands=["clear counters"], via="ssh")["devices"][0]
    assert bad["status"] == "skipped" and "clear commands are a ticket" in bad["reason"]


def test_exec_check():
    assert execcmd.check(["clear  ip bgp 10.0.0.2 soft", "clear counters Ethernet1"]) == \
        ["clear ip bgp 10.0.0.2 soft", "clear counters Ethernet1"]
    for bad in ["clear configure all", "clear startup-config", "clear line vty 0", "clear logging",
                "clear crypto ca certificates", "show version", "clear counters | x", "clear counters; reload", ""]:
        with pytest.raises(ValueError):
            execcmd.check([bad])
    assert execcmd.WIDE.search("clear ip bgp *") and not execcmd.WIDE.search("clear ip bgp 10.0.0.2 soft")


def test_confirming_send_answers_prompts():
    class Conn:
        def __init__(self):
            self.sent = []

        def send_command_timing(self, c, read_timeout=None):
            self.sent.append(c)
            return {"clear counters": 'Clear "show interface" counters on all interfaces [confirm]',
                    "\n": "R1#"}.get(c, "")
    ad = types.SimpleNamespace(s=types.SimpleNamespace(timeout=5), _log=lambda m: None)
    conn = Conn()
    out = execcmd._confirming_send(ad, conn, "clear counters")
    assert conn.sent == ["clear counters", "\n"] and out.endswith("R1#")


def test_exec_ticket_needs_pushok_then_runs(ch):  # noqa: F811
    calls = []

    def eapi(req: httpx.Request):
        body = json.loads(req.content)
        cmds = body["params"]["cmds"]
        calls.append([c if isinstance(c, str) else c.get("cmd") for c in cmds])
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"],
                                         "result": [{"output": ""} for _ in cmds]})
    fac = {**ch["fac"], "eapi": lambda: adapters.EosEapi(ch["s"], client=lambda **kw: httpx.Client(
        transport=httpx.MockTransport(eapi), **kw))}
    ch["c"].factories = fac
    st = ch["c"].propose_exec("FAB", ["QALEAF1A"], ["clear ip bgp *", "clear counters Ethernet1"],
                              "reset BGP after the fix")
    tid = st["ticket"]
    assert st["state"] == "waiting_approval" and st["mode"] == "exec" and calls == []
    msg = ch["sent"][-1]["message"]
    assert "EXEC commands" in msg and "WIDE IMPACT: clear ip bgp *" in msg and "> clear counters Ethernet1" in msg
    with pytest.raises(RudderError, match="waiting_approval"):
        ch["c"].apply(tid)
    _decide(ch)
    done = ch["c"].apply(tid)
    assert done["state"] == "applied" and done["devices"][0]["state"] == "applied"
    assert [c[-1] for c in calls] == ["clear ip bgp *", "clear counters Ethernet1"]
    assert "Ran on every device" in done["next"]
    assert not list((ch["s"].state_path / "locks").iterdir())
    with pytest.raises(RudderError, match="never allowed"):
        ch["c"].propose_exec("FAB", ["QALEAF1A"], ["clear configure all"], "no")
    with pytest.raises(RudderError, match="not an allowed exec command"):
        ch["c"].propose_exec("FAB", ["QALEAF1A"], ["reload"], "no")
