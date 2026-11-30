"""A test approver's !pushok is answered by push-approve before the gateway's bot loop guard counts it.

On 2026-11-27 the guard (gateway.bot_loop_guard max_hops) dropped approvals 5+ in a row from the test approver,
whose user-token posts Slack marks as an app's. The plugin now decides and answers bot-posted approval commands
in pre_gateway_dispatch and drops the event, so the guard never sees them."""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

CHAN, TESTER, HUMAN = "C0APPROVE1", "U0TESTER01", "U0HUMAN001"
RULES = {"method": "slack", "channel": CHAN, "approvers": "*", "requester": "", "self_approve": True,
         "label": "QALEAF1A", "test_approvers": [TESTER]}


def _plugin(tmp_path, monkeypatch):
    src = Path(__file__).resolve().parents[1] / "integrations" / "hermes" / "push-approve" / "__init__.py"
    spec = importlib.util.spec_from_file_location("push_approve_loop_guard", src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.APPROVAL_DIR = tmp_path
    monkeypatch.setenv("PUSH_APPROVE_CHANNELS", CHAN)
    return mod


class Adapter:
    def __init__(self):
        self.sent = []

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append((chat_id, content, metadata))


class Gateway:
    """Only what the plugin uses; counts what reaches the loop guard the way the real gateway would."""
    def __init__(self, authorized=True):
        self.adapter, self.authorized = Adapter(), authorized

    def _is_user_authorized_for_source(self, source):
        return self.authorized

    def _delivery_adapter_for(self, source):
        return self.adapter

    def _reply_metadata(self, event):
        return {"thread_id": "1.2"}


def _event(text, user=TESTER, is_bot=True, chat=CHAN):
    src = SimpleNamespace(platform="slack", chat_id=chat, parent_chat_id="", user_id=user, user_name="t", is_bot=is_bot)
    return SimpleNamespace(text=text, source=src)


def _pending(mod, code):
    (mod.APPROVAL_DIR / mod._hash("pending", code)).write_text(json.dumps(RULES))


def _run(mod, ev, gw):
    return asyncio.run(mod.on_gateway_dispatch_async(event=ev, gateway=gw))


def test_eight_test_approver_pushoks_in_a_row_are_all_decided_and_none_reaches_the_gateway(tmp_path, monkeypatch):
    mod, gw = _plugin(tmp_path, monkeypatch), Gateway()
    codes = [f"QAC0DE{i:02d}" for i in range(8)]
    for code in codes:
        _pending(mod, code)
        r = _run(mod, _event(f"!pushok `{code}`"), gw)
        assert r["action"] == "skip"                                       # the loop guard never counts it
        assert (tmp_path / mod._hash("decision", code)).read_text().startswith("approved")
    assert len(gw.adapter.sent) == 8 and all("Approved" in s[1] for s in gw.adapter.sent)
    assert gw.adapter.sent[0][2] == {"thread_id": "1.2"} and gw.adapter.sent[0][0] == CHAN


def test_pushno_from_the_test_approver_rejects(tmp_path, monkeypatch):
    mod, gw = _plugin(tmp_path, monkeypatch), Gateway()
    _pending(mod, "REJECT01")
    assert _run(mod, _event("!pushno REJECT01"), gw)["action"] == "skip"
    assert (tmp_path / mod._hash("decision", "REJECT01")).read_text().startswith("rejected")


def test_an_unlisted_bot_is_still_refused_and_the_code_stays_open(tmp_path, monkeypatch):
    mod, gw = _plugin(tmp_path, monkeypatch), Gateway()
    _pending(mod, "OPEN0001")
    assert _run(mod, _event("!pushok OPEN0001", user="U0OTHERBOT"), gw)["action"] == "skip"
    assert "cannot approve" in gw.adapter.sent[0][1]
    assert (tmp_path / mod._hash("pending", "OPEN0001")).exists()


def test_a_sender_the_gateway_refuses_is_left_to_the_gateway(tmp_path, monkeypatch):
    mod, gw = _plugin(tmp_path, monkeypatch), Gateway(authorized=False)
    _pending(mod, "NOAUTH01")
    assert _run(mod, _event("!pushok NOAUTH01"), gw) == {"action": "rewrite", "text": "/pushok NOAUTH01"}
    assert not gw.adapter.sent and (tmp_path / mod._hash("pending", "NOAUTH01")).exists()


def test_people_and_other_channels_take_the_normal_path(tmp_path, monkeypatch):
    mod, gw = _plugin(tmp_path, monkeypatch), Gateway()
    _pending(mod, "HUMAN001")
    assert _run(mod, _event("/pushok HUMAN001", user=HUMAN, is_bot=False), gw) is None
    assert _run(mod, _event("/pushok HUMAN001", chat="C0ELSEWHERE"), gw) is None
    assert _run(mod, _event("hello", is_bot=True), gw)["reason"] == "approval channel: approval commands only"
    assert not gw.adapter.sent and (tmp_path / mod._hash("pending", "HUMAN001")).exists()


def test_without_a_gateway_the_old_sync_hook_still_works(tmp_path, monkeypatch):
    mod = _plugin(tmp_path, monkeypatch)
    assert mod.on_gateway_dispatch(_event("!pushok `ABCD1234`")) == {"action": "rewrite", "text": "/pushok ABCD1234"}
    assert asyncio.run(mod.on_gateway_dispatch_async(event=_event("!pushok ABCD1234"))) == \
        {"action": "rewrite", "text": "/pushok ABCD1234"}
