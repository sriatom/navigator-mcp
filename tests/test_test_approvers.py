"""APPROVAL.TEST_APPROVERS: a test account may approve from a script; every other bot or app post never does."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from navigator_engineer import setup as S
from rudder_devices import approval

CHAN, HUMAN, TESTER, OTHER_BOT = "C0APPROVE1", "U0HUMAN001", "U0TESTER01", "U0BOTUSER1"


def _plugin(tmp_path):
    src = Path(__file__).resolve().parents[1] / "integrations" / "hermes" / "push-approve" / "__init__.py"
    spec = importlib.util.spec_from_file_location("push_approve_under_test", src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.APPROVAL_DIR = tmp_path
    return mod


def _src(user, is_bot):
    return SimpleNamespace(platform="slack", chat_id=CHAN, parent_chat_id="", user_id=user, user_name="t",
                           is_bot=is_bot)


def _pending(mod, code, rules):
    (mod.APPROVAL_DIR / mod._hash("pending", code)).write_text(json.dumps(rules) if rules is not None else "nv-push x")


RULES = {"method": "slack", "channel": CHAN, "approvers": "*", "requester": "", "self_approve": True,
         "label": "C1", "test_approvers": [TESTER]}


def test_a_bot_or_app_post_never_approves_unless_listed(tmp_path):
    mod = _plugin(tmp_path)
    _pending(mod, "ABCD1234", RULES)
    assert "cannot approve" in mod._ok("ABCD1234", _src(OTHER_BOT, True))
    assert (tmp_path / mod._hash("pending", "ABCD1234")).exists()          # still open
    assert "cannot approve" in mod._ok("ABCD1234", _src(HUMAN, True))      # a person's ID via an app: still no
    assert "Approved" in mod._ok("ABCD1234", _src(TESTER, True))
    assert (tmp_path / mod._hash("decision", "ABCD1234")).read_text().startswith("approved")


def test_without_test_approvers_only_people_decide(tmp_path):
    mod = _plugin(tmp_path)
    _pending(mod, "WXYZ5678", {k: v for k, v in RULES.items() if k != "test_approvers"})
    assert "cannot approve" in mod._ok("WXYZ5678", _src(TESTER, True))
    assert "cannot approve" in mod._no("WXYZ5678", _src(TESTER, True))
    assert "Approved" in mod._ok("WXYZ5678", _src(HUMAN, False))


def test_codes_without_rules_refuse_bot_posts(tmp_path):
    mod = _plugin(tmp_path)
    _pending(mod, "PLAIN123", None)
    assert "cannot approve" in mod._ok("PLAIN123", _src(TESTER, True))
    assert "Approved" in mod._ok("PLAIN123", _src(HUMAN, False))


def test_rules_carry_the_test_approvers():
    ch = approval.HermesChannel({"METHOD": "slack", "BOT": "navi", "CHANNEL": CHAN,
                                 "TEST_APPROVERS": f"{TESTER}, *"}, "NAVI")
    assert ch.rules()["test_approvers"] == [TESTER]
    assert approval.HermesChannel({"METHOD": "slack", "BOT": "navi", "CHANNEL": CHAN}, "NAVI").rules()[
        "test_approvers"] == []


@pytest.fixture
def env(tmp_path, monkeypatch):
    nav = tmp_path / "navigator.yml"
    nav.write_text(f"PROJECT_ROOT: {tmp_path}\nSTATE_PATH: {tmp_path / 'state'}\n")
    monkeypatch.setenv("NAVIGATOR_BOOTSTRAP", str(nav))
    local = tmp_path / "rudder.local.yml"
    local.write_text(f"APPROVAL: {{METHOD: slack, BOT: navi, CHANNEL: {CHAN}}}\n")
    monkeypatch.setenv("RUDDER_LOCAL", str(local))
    monkeypatch.setenv("RUDDER_APPROVE_CONFIG", str(tmp_path / "approve.yml"))
    hh = tmp_path / "hermes"
    (hh / "profiles" / "navi").mkdir(parents=True)
    (hh / "profiles" / "navi" / ".env").write_text("SLACK_ALLOWED_USERS=U0HUMAN001\n")
    monkeypatch.setattr(S, "hermes_home", lambda: hh)
    return SimpleNamespace(local=local, envfile=hh / "profiles" / "navi" / ".env")


def _ok_test(*_a, **_k):
    return True


def test_setting_it_turns_bot_posts_on_for_the_approval_bot_only(env):
    msgs = S.apply_changes([("APPROVAL.TEST_APPROVERS", [TESTER])], test=_ok_test)
    assert yaml.safe_load(env.local.read_text())["APPROVAL"]["TEST_APPROVERS"] == [TESTER]
    text = env.envfile.read_text()
    assert S.ALLOW_BOTS_LINE in text and "SLACK_ALLOWED_USERS=U0HUMAN001" in text
    assert any("SLACK_ALLOW_BOTS=all set" in m for m in msgs)
    assert list(env.envfile.parent.glob(".env.bak-*"))
    assert f"APPROVAL.TEST_APPROVERS {TESTER}" in S.show()
    S.apply_changes([("APPROVAL.TEST_APPROVERS", [])], test=_ok_test)
    assert env.envfile.read_text() == "SLACK_ALLOWED_USERS=U0HUMAN001\n"
    assert "never approves" in S.show()


def test_a_change_needs_the_approval_test(env):
    with pytest.raises(S.SetupError, match="approval test did not pass"):
        S.apply_changes([("APPROVAL.TEST_APPROVERS", [TESTER])], test=lambda *a, **k: False)
    assert "SLACK_ALLOW_BOTS" not in env.envfile.read_text()


@pytest.mark.parametrize("value,err", [(["*"], "never"), (["bad id!"], "user IDs only")])
def test_bad_values(env, value, err):
    with pytest.raises(S.SetupError, match=err):
        S.apply_changes([("APPROVAL.TEST_APPROVERS", value)], test=_ok_test)


def test_must_be_an_approver_and_slack(env):
    with pytest.raises(S.SetupError, match="also be in APPROVAL.APPROVERS"):
        S.apply_changes([("APPROVAL.APPROVERS", [HUMAN]), ("APPROVAL.TEST_APPROVERS", [TESTER])], test=_ok_test)
    with pytest.raises(S.SetupError, match="only for METHOD slack"):
        S.normalize_approval({"METHOD": "telegram", "BOT": "navi", "TEST_APPROVERS": [TESTER]})


def test_an_allow_bots_line_someone_else_wrote_is_left_alone(env):
    env.envfile.write_text("SLACK_ALLOW_BOTS=mentions\n")
    with pytest.raises(S.SetupError, match="already sets SLACK_ALLOW_BOTS"):
        S.apply_changes([("APPROVAL.TEST_APPROVERS", [TESTER])], test=_ok_test)


def test_the_interview_asks_it_for_slack_only_default_no():
    seen = []

    def q(text, default=""):
        seen.append(text)
        return default

    assert S.test_approver_question(q, {}, "slack") == [("APPROVAL.TEST_APPROVERS", "-")]
    assert "may a test account approve from a script?" in seen[0]
    assert S.test_approver_question(q, {"TEST_APPROVERS": [TESTER]}, "slack") == [("APPROVAL.TEST_APPROVERS", TESTER)]
    assert S.test_approver_question(q, {}, "telegram") == []
