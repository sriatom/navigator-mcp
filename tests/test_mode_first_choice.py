"""A folder made by hand asks LOCAL / CLOUD once (no /pushok for that first choice); /model or !model inside a
longer message switches the thread first (2026-11-20)."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from navigator_engineer import server
from navigator_engineer.modes import ModeChanger
from test_p7 import FakeChannel, nav  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]


def _hand_made(nav, name="HAND"):
    d = nav["ws"] / name
    (d / "CONFIG").mkdir(parents=True)
    (d / "CONFIG" / "SW1.txt").write_text("interface Vlan400\n ip address 10.40.0.2/24\n")
    return d


def test_hand_made_folder_has_no_mode_yet(nav):
    d = _hand_made(nav)
    assert not nav["p"].mode_chosen(d) and nav["p"].mode(d) == "LOCAL"       # still protected as LOCAL
    shown = nav["p"].show("HAND")
    assert shown["mode"] == "UNSET" and shown["mode_chosen"] is False and "mode action=set" in shown["next"]
    used = nav["ws"] / "USED"
    used.mkdir()
    (used / "RUNLOG.md").write_text("# RUNLOG\n")                             # NAVIGATOR worked here as LOCAL
    assert nav["p"].mode_chosen(used) and nav["p"].show("USED")["mode"] == "LOCAL"


def test_tools_ask_before_reading(nav, monkeypatch):
    _hand_made(nav)
    monkeypatch.setattr(server, "_s", lambda: nav["s"])
    r = server.project.fn(action="search", project="HAND", search="Vlan400")
    assert r["mode"] == "UNSET" and r["answered"] is False and "mode action=set" in r["next"]
    assert not (nav["ws"] / "HAND" / "RUNLOG.md").exists()                   # nothing read, nothing logged


@pytest.mark.parametrize("first", ["CLOUD", "LOCAL"])
def test_first_choice_needs_no_pushok_but_a_switch_does(nav, first):
    d = _hand_made(nav)
    fc = FakeChannel(nav["tmp"])
    mc = ModeChanger(nav["s"], channel=fc.ch)
    assert mc.get("HAND")["mode"] == "UNSET"
    r = mc.set("HAND", first)
    assert r["state"] == "first_choice" and r["mode"] == first and not fc.sent
    assert (d / ".navigator_mode").read_text().strip() == first
    assert "chosen by the user on first use" in (d / "RUNLOG.md").read_text()
    if first == "LOCAL":
        assert mc.set("HAND", "CLOUD")["state"] == "waiting_approval" and "/pushok" in fc.sent[-1]
    else:
        assert mc.set("HAND", "LOCAL")["mode"] == "LOCAL"                  # to LOCAL: at once, as before
        assert mc.set("HAND", "CLOUD")["state"] == "waiting_approval"     # back to CLOUD: /pushok


def test_folder_used_without_mode_file_still_needs_pushok(nav):
    used = nav["ws"] / "USED"
    used.mkdir()
    (used / "TASK.md").write_text("x")
    fc = FakeChannel(nav["tmp"])
    assert ModeChanger(nav["s"], channel=fc.ch).set("USED", "CLOUD")["state"] == "waiting_approval"


# ------------------------------------------------------------------ inline /model, !model
def _reply(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "navigator_reply_inline", ROOT / "integrations" / "hermes" / "navigator-reply" / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._home = lambda: str(tmp_path)
    return mod


@pytest.mark.parametrize("text,want", [
    ("Do not write to the file, answer me on the chat. /model cloud", ("cloud", "Do not write to the file, answer me on the chat.")),
    ("!MODEL Local which device has vlan 400?", ("local", "which device has vlan 400?")),
    ("/model cloud what is the VNI for vlan 120", ("cloud", "what is the VNI for vlan 120")),
    ("answer in chat `!model cloud`", ("cloud", "answer in chat")),
    ("/model cloud", None), ("!model local", None),                         # only the command: run as it is
    ("hello", None), ("set /model cloud and /model local", None),          # none, or two (unclear)
    ("see docs/model cloud", None), ("!model gemma what", None),
])
def test_split_model_cmd(tmp_path, text, want):
    assert _reply(tmp_path).split_model_cmd(text) == want


class FakeGateway:
    def __init__(self, fail: str | None = None):
        self._session_model_overrides, self.fail, self.ran = {}, fail, []

    def _normalize_source_for_session_key(self, src):
        return src

    def _session_key_for_source(self, src):
        return "K"

    def _is_user_authorized(self, src):
        return True

    async def _handle_model_command(self, ev):
        self.ran.append(ev.text)
        if self.fail:
            return self.fail
        url = "http://127.0.0.1:11434/v1" if ev.text.endswith("local") else "https://cloud.example/v1"
        self._session_model_overrides["K"] = {"base_url": url}
        return "switched"


def _event(text):
    from dataclasses import dataclass

    @dataclass
    class Ev:
        text: str
        source: object = None
    return Ev(text, SimpleNamespace())


def test_inline_switches_then_runs_the_rest(tmp_path):
    p, g = _reply(tmp_path), FakeGateway()
    r = asyncio.run(p.on_gateway_dispatch(event=_event("answer me in chat. !model cloud"), gateway=g))
    assert g.ran == ["/model cloud"] and r == {"action": "rewrite", "text": "answer me in chat."}
    r = asyncio.run(p.on_gateway_dispatch(event=_event("/model LOCAL which device has vlan 400"), gateway=g))
    assert g.ran[-1] == "/model local" and r["text"] == "which device has vlan 400"


def test_inline_switch_failure_runs_only_the_command(tmp_path):
    p, g = _reply(tmp_path), FakeGateway(fail="Agent is running - wait or /stop first")
    r = asyncio.run(p.on_gateway_dispatch(event=_event("answer me in chat. /model cloud"), gateway=g))
    assert r == {"action": "rewrite", "text": "/model cloud"}               # nothing runs on the wrong model
