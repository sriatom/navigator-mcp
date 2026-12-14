"""One change ticket for several devices, each with its own lines; one approval; all or nothing (decision #166)."""
from __future__ import annotations

import json
import re

import httpx
import pytest

from rudder_devices import adapters, approval
from rudder_devices.changes import Changes
from rudder_devices.config import Settings
from rudder_devices.core import RudderError
from rudder_devices.web import Pages
from test_p3 import rig  # noqa: F401  (fixture: ATLAS link on a temp socket + settings)
from test_p4 import FakeSwitch

A, B = "QALEAF1A", "PDLEAF1A"                      # two EOS devices of the test inventory FAB
HOSTS = {"198.19.0.11": A, "198.19.0.21": B}
PER = {A: ["router ospf 1", "router-id 10.0.0.11"], B: ["router ospf 1", "router-id 10.0.0.21"]}


class Net:
    """One FakeSwitch per device address, and the order of the config-session calls across them."""

    def __init__(self):
        self.sw = {A: FakeSwitch(), B: FakeSwitch()}
        self.events: list[tuple[str, str]] = []
        self.refuse_commit_confirm: set[str] = set()

    def __call__(self, req: httpx.Request) -> httpx.Response:
        name = HOSTS[req.url.host]
        for c in json.loads(req.content)["params"]["cmds"]:
            if isinstance(c, str) and (c.startswith("configure session") or c.startswith("commit timer")):
                self.events.append((name, c))
                if c.endswith(" commit") and name in self.refuse_commit_confirm:
                    return FakeSwitch._err("no such session")
        return self.sw[name](req)


def _start(rig, timer="00:05:00"):  # noqa: F811
    net, sent = Net(), []

    def runner(argv, input=None, **kw):
        sent.append({"argv": argv, "message": input})
        return type("R", (), {"returncode": 0})()

    appr_dir = rig["tmp"] / "push-approvals"
    chan = approval.HermesChannel({"APPROVAL_DIR": str(appr_dir), "PROFILES": {"NAVI": "navi"},
                                   "HERMES_BIN": "/bin/true"}, "NAVI", runner=runner)
    s = Settings(**{**rig["s"].__dict__, "state_path": rig["tmp"] / "rudder-state",
                    "approval": {"TTL_MIN": 30}, "commit_timer": timer})
    (rig["tmp"] / "catalog" / "COMMANDS.yml").write_text(
        "ARISTA_EOS:\n  system: [show version]\n  interfaces: [show interfaces Loopback10]\n")
    fac = {"eapi-writer": lambda: adapters.EosEapiWriter(s, client=lambda **kw: httpx.Client(
        transport=httpx.MockTransport(net), **kw))}
    return {"c": Changes(s, factories=fac, channel=chan), "net": net, "sent": sent, "dir": appr_dir, "s": s}


@pytest.fixture()
def mx(rig):  # noqa: F811
    return _start(rig)


def _decide(x):
    code = re.search(r"/pushok (\w+)", x["sent"][-1]["message"]).group(1)
    (x["dir"] / approval.code_hash("decision", code)).write_text("approved")
    (x["dir"] / approval.code_hash("pending", code)).unlink()


def _before():
    return ["hostname qaleaf1a", "interface Ethernet1"]


def test_one_ticket_one_approval_per_device_lines(mx):
    st = mx["c"].propose("FAB", [A, B], PER, "OSPF on both leaves")
    assert st["state"] == "waiting_approval"
    assert len(mx["sent"]) == 1 and len(list(mx["dir"].iterdir())) == 1        # ONE approval request
    msg = mx["sent"][-1]["message"]
    assert "+router-id 10.0.0.11" in msg and "+router-id 10.0.0.21" in msg
    assert "each with its own lines; one approval for all" in msg
    devs = {d["device"]: d for d in st["devices"]}
    assert devs[A]["lines"] == PER[A] and devs[B]["lines"] == PER[B] and st["lines"] == PER
    assert "10.0.0.21" not in devs[A]["diff"] and "10.0.0.11" not in devs[B]["diff"]
    _decide(mx)
    done = mx["c"].apply(st["ticket"])
    assert done["state"] == "applied" and done["result"] == "applied"
    assert [d["state"] for d in done["devices"]] == ["applied", "applied"]
    assert "router-id 10.0.0.11" in mx["net"].sw[A].running and "router-id 10.0.0.21" not in mx["net"].sw[A].running
    assert "router-id 10.0.0.21" in mx["net"].sw[B].running and "router-id 10.0.0.11" not in mx["net"].sw[B].running
    assert all(sw.timer is None for sw in mx["net"].sw.values())


def test_devices_may_be_left_out_and_keys_follow_the_inventory(mx):
    st = mx["c"].propose("FAB", None, {"qaleaf1a": PER[A], B: PER[B]}, "names from the dict")
    assert [d["device"] for d in st["devices"]] == [A, B] and set(st["lines"]) == {A, B}


def test_a_plain_list_still_means_the_same_lines_everywhere(mx):
    st = mx["c"].propose("FAB", [A, B], ["interface Loopback10"], "same lines")
    assert st["lines"] == ["interface Loopback10"] and all("lines" not in d for d in st["devices"])
    assert "the same lines; one approval for all" in mx["sent"][-1]["message"]


@pytest.mark.parametrize("devices,lines,match", [
    ([A, B], {A: PER[A]}, "no lines for: PDLEAF1A"),
    ([A], PER, "not in devices: PDLEAF1A"),
    ([A, B], {A: PER[A], B: "router ospf 1"}, "a list of configuration lines"),
    ([A], "router ospf 1", "not one string"),
    ([A, B], {A: PER[A], B: []}, "no configuration lines"),
    ([A, B], {A: PER[A], B: ["router ospf 1", "reload"]}, "deny list"),
])
def test_bad_per_device_lines_are_refused(mx, devices, lines, match):
    with pytest.raises(RudderError, match=match):
        mx["c"].propose("FAB", devices, lines, "bad")
    assert mx["sent"] == [] and not list((mx["s"].state_path / "locks").iterdir())


def test_verify_waits_until_every_device_is_committed(mx):
    st = mx["c"].propose("FAB", [A, B], PER, "order")
    _decide(mx)
    mx["net"].events.clear()
    mx["c"].apply(st["ticket"])
    ev = [(n, c) for n, c in mx["net"].events]
    commits = [i for i, (n, c) in enumerate(ev) if c.startswith("commit timer")]
    verifies = [i for i, (n, c) in enumerate(ev) if c.endswith("-ver")]
    confirms = [i for i, (n, c) in enumerate(ev) if c.endswith(" commit") and not c.startswith("commit")]
    assert len(commits) == 2 and len(confirms) == 2 and {ev[i][0] for i in verifies} == {A, B}
    assert max(commits) < min(verifies) and max(verifies) < min(confirms)


def test_verify_failure_on_the_second_device_rolls_back_the_first(mx):
    st = mx["c"].propose("FAB", [A, B], PER, "verify fails on B",
                         verify_commands=["show interfaces Loopback10"])      # B has no Loopback10
    mx["net"].sw[A].running.append("interface Loopback10")
    st = mx["c"].status(st["ticket"])
    _decide(mx)
    # A's verify passes (it has Loopback10), B's fails ('show interfaces Loopback10' errors)
    done = mx["c"].apply(st["ticket"])
    assert done["state"] == "failed" and done["result"] == "none_kept"
    devs = {d["device"]: d for d in done["devices"]}
    assert devs[A]["state"] == "rolled_back" and devs[B]["state"] == "rolled_back"
    assert "verify failed" in devs[B]["error"] and "error" not in devs[A]
    assert "router-id 10.0.0.11" not in mx["net"].sw[A].running
    assert "router-id 10.0.0.21" not in mx["net"].sw[B].running
    assert any("PDLEAF1A failed; rolled back" in ln for ln in done["log"])
    assert any("1 other device(s) rolled back, nothing kept" in ln for ln in done["log"])
    assert not list((mx["s"].state_path / "locks").iterdir())


def test_commit_refused_on_the_second_device_rolls_back_the_first(mx, monkeypatch):
    st = mx["c"].propose("FAB", [A, B], PER, "commit refused on B")
    _decide(mx)
    real = adapters.EosEapiWriter.apply

    def apply(self, dev, cred, lines, session, timer):
        if dev["DEVICE_NAME"] == B:
            raise adapters.DeviceError("rejected", "B refused the commit")
        return real(self, dev, cred, lines, session, timer)
    monkeypatch.setattr(adapters.EosEapiWriter, "apply", apply)
    done = mx["c"].apply(st["ticket"])
    devs = {d["device"]: d for d in done["devices"]}
    assert done["state"] == "failed" and devs[A]["state"] == "rolled_back" and devs[B]["state"] == "failed"
    assert mx["net"].sw[A].running == _before() and mx["net"].sw[A].timer is None


def test_drift_on_the_second_device_touches_nothing(mx):
    st = mx["c"].propose("FAB", [A, B], PER, "drift on B")
    _decide(mx)
    mx["net"].sw[B].running.append("router ospf 1")                 # someone changed B
    done = mx["c"].apply(st["ticket"])
    devs = {d["device"]: d for d in done["devices"]}
    assert devs[A]["state"] == "not_touched" and devs[B]["state"] == "drifted"
    assert mx["net"].sw[A].running == _before()
    assert not any(c.startswith("commit timer") for _, c in mx["net"].events)


def test_failed_confirm_after_the_first_is_partial(mx):
    st = mx["c"].propose("FAB", [A, B], PER, "confirm fails on B")
    _decide(mx)
    mx["net"].refuse_commit_confirm.add(B)
    done = mx["c"].apply(st["ticket"])
    devs = {d["device"]: d for d in done["devices"]}
    assert done["state"] == "failed" and done["result"] == "partial" and done["attention"]
    assert devs[A]["state"] == "applied" and devs[B]["state"] == "rolled_back"
    assert "confirm failed" in devs[B]["error"] and "PARTIAL" in done["next"]


def test_out_of_timer_time_rolls_back_everything(rig):  # noqa: F811
    x = _start(rig, timer="00:00:10")                  # budget = timer - 20 s < 0: always too late
    st = x["c"].propose("FAB", [A, B], PER, "slow")
    _decide(x)
    done = x["c"].apply(st["ticket"])
    assert done["result"] == "none_kept" and [d["state"] for d in done["devices"]] == ["rolled_back"] * 2
    assert all(sw.running == _before() for sw in x["net"].sw.values())


def test_changing_one_devices_lines_after_approval_is_refused(mx):
    st = mx["c"].propose("FAB", [A, B], PER, "tamper")
    _decide(mx)
    p = mx["s"].state_path / "tickets" / f"{st['ticket']}.json"
    t = json.loads(p.read_text())
    t["devices"][1]["lines"] = ["router ospf 1", "router-id 10.9.9.9"]
    p.write_text(json.dumps(t))
    with pytest.raises(RudderError, match="altered"):
        mx["c"].apply(st["ticket"])


def test_page_shows_each_devices_lines(mx):
    st = mx["c"].propose("FAB", [A, B], PER, "page")
    t = json.loads((mx["s"].state_path / "tickets" / f"{st['ticket']}.json").read_text())
    page = Pages(mx["s"].state_path).render(t)
    assert "Configuration lines per device" in page
    assert "[QALEAF1A]\nrouter ospf 1\nrouter-id 10.0.0.11" in page and "[PDLEAF1A]" in page


def test_front_door_takes_per_device_lines(mx, monkeypatch):
    from navigator_engineer import server as nav
    seen = {}

    def fake_propose(inventory, devices, lines, *a):
        seen.update(devices=devices, lines=lines)
        return {"ticket": "C20261128-000000", "state": "waiting_approval"}
    monkeypatch.setattr(nav, "_fn", lambda f: fake_propose)
    monkeypatch.setattr(nav, "Scope", lambda project, inventory: type("S", (), {
        "project": None, "inventory": inventory, "log": lambda self, *a: None, "s": None})())
    fn = getattr(nav.change, "fn", nav.change)
    fn(action="propose", inventory="FAB", lines=PER, description="front door")
    assert seen == {"devices": [A, B], "lines": PER}


def test_waiting_approval_tells_the_model_to_show_the_diff_first(mx):
    st = mx["c"].propose("FAB", [A, B], PER, "diff shown before the approval")
    assert st["state"] == "waiting_approval"
    nxt = st["next"]
    assert nxt.startswith("First show the user what will change")
    assert nxt.index("diff") < nxt.index("approve")
    assert all(d.get("diff") or d.get("lines") for d in st["devices"])
