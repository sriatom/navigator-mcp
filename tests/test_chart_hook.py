"""CHART before/after snapshots around an applied change (CHART decision C8, rudder_devices/chart_hook.py)."""
from __future__ import annotations

import os
import types
from pathlib import Path

import pytest

from rudder_devices import chart_hook
from rudder_devices.config import Settings
from test_multi_device_change import A, B, PER, _decide, _start
from test_p3 import rig  # noqa: F401  (fixture)


class FakeHooks:
    """Stands in for navigator_chart.hooks; records what RUDDER asked and when."""

    def __init__(self, net=None, fail_before=False, fail_after=False, same=False):
        self.calls, self.net = [], net
        self.fail_before, self.fail_after, self.same = fail_before, fail_after, same

    def _running(self):
        return {k: list(sw.running) for k, sw in self.net.sw.items()} if self.net else {}

    def before(self, ticket, inventory, devices, project=None, rudder=None, with_neighbours=True):
        self.calls.append(("before", ticket, inventory, sorted(devices), project, with_neighbours, self._running()))
        if self.fail_before:
            raise RuntimeError("collector down")
        return {"snapshot": f"S-{ticket}_BEFORE", "status": "done", "scope": sorted(devices) + ["SPINE1"],
                "counts": {"ok": 3}}

    def after(self, ticket, inventory, project=None, rudder=None):
        self.calls.append(("after", ticket, inventory, project, self._running()))
        if self.fail_after:
            raise RuntimeError("after failed")
        d = {"same": self.same, "counts": {"vrf_routes": {"added": 1, "removed": 0, "changed": 0}},
             "changes": {} if self.same else {"vrf_routes": {"added": [["X"]]}},
             "config": {} if self.same else {A: ["+router-id 10.0.0.11"]}, "churn": {}}
        return {"before": f"S-{ticket}_BEFORE", "after": f"S-{ticket}_AFTER", "status": "done", "same": self.same,
                "summary": "no changes" if self.same else "vrf_routes: +1 -0 ~0\nconfig: QALEAF1A", "diff": d}


@pytest.fixture()
def mx(rig, monkeypatch):  # noqa: F811
    x = _start(rig)
    monkeypatch.setattr(chart_hook, "_rudder", lambda s: object())
    return x


def _use(monkeypatch, fake):
    monkeypatch.setattr(chart_hook, "_hooks", lambda: fake)


def test_before_and_after_wrap_the_apply(mx, monkeypatch):
    fake = FakeHooks(mx["net"])
    _use(monkeypatch, fake)
    st = mx["c"].propose("FAB", [A, B], PER, "OSPF on both leaves")
    assert not fake.calls                                   # nothing at propose time
    _decide(mx)
    done = mx["c"].apply(st["ticket"])
    assert done["state"] == "applied"
    (b, *_), (a, *_) = fake.calls
    assert (b, a) == ("before", "after")
    before, after = fake.calls
    assert before[1] == st["ticket"] and before[2] == "FAB" and before[3] == sorted([A, B])
    assert before[5] is True                                  # neighbours by default
    assert all("router-id 10.0.0.11" not in r for r in before[6].values())     # taken before any commit
    assert "router-id 10.0.0.11" in after[4][A]                                # after the change was confirmed
    ch = done["chart"]
    assert ch["status"] == "diffed" and ch["before"].endswith("_BEFORE") and ch["after"].endswith("_AFTER")
    assert ch["scope"] == sorted([A, B]) + ["SPINE1"] and ch["same"] is False
    assert ch["diff"]["config_lines"] == {A: ["+router-id 10.0.0.11"]}
    assert ch["diff"]["tables"] == {"vrf_routes": {"added": 1, "removed": 0, "changed": 0}}
    assert any("CHART: S-" in ln and "vrf_routes" in ln for ln in done["log"])


def test_a_rolled_back_change_still_gets_its_after_snapshot(mx, monkeypatch):
    fake = FakeHooks(mx["net"], same=True)
    _use(monkeypatch, fake)
    st = mx["c"].propose("FAB", [A, B], PER, "verify fails on B", verify_commands=["show interfaces Loopback10"])
    mx["net"].sw[A].running.append("interface Loopback10")
    _decide(mx)
    done = mx["c"].apply(st["ticket"])
    assert done["state"] == "failed" and done["result"] == "none_kept"
    assert [c[0] for c in fake.calls] == ["before", "after"]
    assert done["chart"]["status"] == "diffed" and done["chart"]["same"] is True   # rollback left nothing behind
    assert any("no change" in ln for ln in done["log"])


def test_a_failed_snapshot_never_stops_the_change(mx, monkeypatch):
    _use(monkeypatch, FakeHooks(mx["net"], fail_before=True))
    st = mx["c"].propose("FAB", [A, B], PER, "OSPF")
    _decide(mx)
    done = mx["c"].apply(st["ticket"])
    assert done["state"] == "applied"
    assert done["chart"]["status"] == "error" and "collector down" in done["chart"]["error"]


def test_a_failed_after_snapshot_is_reported(mx, monkeypatch):
    _use(monkeypatch, FakeHooks(mx["net"], fail_after=True))
    st = mx["c"].propose("FAB", [A, B], PER, "OSPF")
    _decide(mx)
    done = mx["c"].apply(st["ticket"])
    assert done["state"] == "applied"
    assert done["chart"]["status"] == "error" and done["chart"]["before"].endswith("_BEFORE")


def test_off_and_not_installed(mx, monkeypatch):
    fake = FakeHooks(mx["net"])
    _use(monkeypatch, fake)
    mx["c"].s = Settings(**{**mx["s"].__dict__, "chart": {"SNAPSHOTS": "off"}})
    st = mx["c"].propose("FAB", [A, B], PER, "OSPF")
    _decide(mx)
    done = mx["c"].apply(st["ticket"])
    assert done["state"] == "applied" and "chart" not in done and not fake.calls
    _use(monkeypatch, None)                                    # auto + not installed: silently off
    assert chart_hook.enabled(Settings(**{**mx["s"].__dict__, "chart": None})) is False
    s_on = Settings(**{**mx["s"].__dict__, "chart": {"SNAPSHOTS": "on"}})
    assert chart_hook.enabled(s_on) is True                    # on + not installed: an error on the ticket
    assert "not installed" in chart_hook.before(s_on, {"id": "C1", "inventory": "FAB", "devices": []})["error"]


def test_settings():
    s = types.SimpleNamespace(chart={"SNAPSHOTS": "ON", "NEIGHBOURS": "false", "PROJECT": "LABPROJ"})
    assert chart_hook.settings(s) == {"SNAPSHOTS": "on", "NEIGHBOURS": False, "PROJECT": "LABPROJ"}
    assert chart_hook.settings(types.SimpleNamespace(chart=None))["SNAPSHOTS"] == "auto"


# ---- with the real navigator-chart package, replaying the palab1 lab (skipped when CHART is not installed)
PALAB1 = Path(os.environ.get("CHART_FIXTURES", "~/navigator-chart/tests/fixtures")).expanduser() / "palab1"


def test_real_chart_on_the_palab1_fixture(tmp_path, monkeypatch):
    pytest.importorskip("navigator_chart")
    if not (PALAB1 / "inventory.json").is_file():
        pytest.skip(f"no palab1 fixture at {PALAB1}")
    from navigator_chart import collect, store
    from navigator_chart.replay import ReplayRudder
    monkeypatch.setenv("NAVIGATOR_CHART_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NAVIGATOR_CHART_PROJECTS", str(tmp_path / "projects"))
    monkeypatch.setattr(chart_hook, "_hooks", chart_hook._import_hooks)
    collect.take("PALAB1", "BASE", None, None, None, rudder=ReplayRudder(PALAB1))     # neighbours come from here
    s = types.SimpleNamespace(chart=None)
    t = {"id": "C20261206-abc123", "inventory": "PALAB1", "devices": [{"device": "CORE1"}]}
    t["chart"] = chart_hook.before(s, t, rudder=ReplayRudder(PALAB1))
    assert t["chart"]["status"] == "before_taken"
    assert set(t["chart"]["scope"]) == {"CORE1", "PA-EDGE", "PA-DC", "WAN1"}          # CORE1 and its neighbours
    ch = chart_hook.after(s, t, rudder=ReplayRudder(PALAB1))
    assert ch["status"] == "diffed" and ch["same"] is True                             # replay: nothing changed
    names = {m.get("name") for _, m in store.list_snapshots("PALAB1")}
    assert {"C20261206-abc123_BEFORE", "C20261206-abc123_AFTER"} <= names
