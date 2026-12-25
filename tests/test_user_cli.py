"""navigator-setup user show / chat / seen / access, and connect hermes --chat-identity."""
from __future__ import annotations

import json

import pytest
import yaml

from navigator_engineer import connect
from navigator_gate import access, cli, identity, users


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("NAVIGATOR_CONFIG_DIR", str(tmp_path / "cfg"))
    nav = tmp_path / "navigator.yml"
    nav.write_text(f"STATE_PATH: {tmp_path / 'state'}\n")
    monkeypatch.setenv("NAVIGATOR_BOOTSTRAP", str(nav))
    monkeypatch.setenv("NAVIGATOR_CHAT_KEY", str(tmp_path / "cfg" / "chat.key"))
    return tmp_path


def _cli(*argv):
    lines = []
    rc = cli.main(list(argv), out=lines.append)
    return rc, "\n".join(lines)


def test_chat_link_move_and_clear(env):
    users.add("alice", "engineer")
    users.add("bob", "engineer")
    rc, text = _cli("user", "chat", "alice", "--slack", "U01ABC2DEF", "--telegram", "123456")
    assert rc == 0 and "slack linked to U01ABC2DEF" in text and "telegram 123456" in text
    assert identity.linked("slack", "U01ABC2DEF") == ("alice", "engineer")
    # a chat account links to one user only: it moves
    rc, text = _cli("user", "chat", "bob", "--slack", "U01ABC2DEF")
    assert rc == 0 and identity.linked("slack", "U01ABC2DEF") == ("bob", "engineer")
    assert users.show("alice")["chat"] == {"telegram": "123456"}
    rc, text = _cli("user", "chat", "alice", "--clear", "telegram")
    assert rc == 0 and users.show("alice")["chat"] == {} and "telegram unlinked" in text
    assert "HTTP user chat: alice" in (env / "state" / "settings.log").read_text()


def test_chat_refuses_bad_ids_and_unknown_users(env, capsys):
    users.add("alice", "engineer")
    assert _cli("user", "chat", "alice", "--slack", "U01 ; rm")[0] == 2
    assert _cli("user", "chat", "nobody", "--slack", "U01ABC")[0] == 2
    assert "add it first" in capsys.readouterr().err


def test_access_merge_default_and_reset(env):
    users.add("alice", "engineer")
    rc, text = _cli("user", "access", "alice", "EVPN_DC=ro", "lab=NONE")
    assert rc == 0 and "EVPN_DC RW -> RO" in text and "LAB RW -> NONE" in text
    assert access.level("alice", "EVPN_DC") == "RO" and access.level("alice", "OTHER") == "RW"
    # more levels are added to what the user has
    _cli("user", "access", "alice", "CORE=FULL", "--default", "NONE")
    assert access.level("alice", "EVPN_DC") == "RO" and access.level("alice", "CORE") == "FULL"
    assert access.level("alice", "OTHER") == "NONE"
    rc, text = _cli("user", "access", "alice", "--reset")
    assert rc == 0 and access.level("alice", "EVPN_DC") == "RW" and access.level("alice", "OTHER") == "RW"
    assert "every inventory RW" in text


def test_access_refusals(env, capsys):
    users.add("root1", "admin")
    users.add("alice", "engineer")
    assert _cli("user", "access", "root1", "X=RO")[0] == 2           # an admin is always FULL
    assert _cli("user", "access", "alice", "X=WRITE")[0] == 2        # not a level
    assert _cli("user", "access", "alice", "XRO")[0] == 2            # not INVENTORY=LEVEL
    err = capsys.readouterr().err
    assert "FULL access" in err and "access level" in err and "INVENTORY=LEVEL" in err


def test_show_and_seen(env):
    users.add("alice", "engineer")
    rc, text = _cli("user", "show", "alice")
    assert rc == 0 and "engineer" in text and "user chat alice --slack" in text
    rc, text = _cli("user", "seen")
    assert rc == 0 and "No chat users seen yet" in text
    identity._log({"platform": "slack", "chat_user": "U09XYZ", "name": "Dana", "result": "ok"})
    rc, text = _cli("user", "seen")
    assert "U09XYZ" in text and "(not linked)" in text and "user chat <user> --slack" in text
    users.set_chat("alice", {"slack": "U09XYZ"})
    assert "alice" in _cli("user", "seen")[1]


def test_unlinked_refusal_names_the_command(env, monkeypatch):
    monkeypatch.setenv("NAVIGATOR_CHAT_IDENTITY", "enforce")
    identity.make_key()
    args = {identity.ARG: identity.stamp("slack", "U0NOBODY", "Nobody")}
    with pytest.raises(identity.IdentityError, match="navigator-setup user chat <user> --slack U0NOBODY"):
        identity.check(args, "inventory")


# ---------------------------------------------------------------- connect hermes --chat-identity
OLD = """mcp_servers:
  navigator:
    command: /old/navigator-mcp
    env:
      NAVIGATOR_BOOTSTRAP: /x/navigator.yml   # keep me
    timeout: 900
  other:
    command: /usr/bin/other
plugins:
  enabled: [navigator-guard, navigator-reply, navigator-qc]
"""


def test_set_server_env_adds_and_replaces():
    t, ch = connect.set_server_env(OLD, "NAVIGATOR_CHAT_IDENTITY", "log")
    d = yaml.safe_load(t)
    assert ch and d["mcp_servers"]["navigator"]["env"]["NAVIGATOR_CHAT_IDENTITY"] == "log"
    assert d["mcp_servers"]["navigator"]["env"]["NAVIGATOR_BOOTSTRAP"] == "/x/navigator.yml" and "# keep me" in t
    assert d["mcp_servers"]["other"] == {"command": "/usr/bin/other"} and d["mcp_servers"]["navigator"]["timeout"] == 900
    t2, ch2 = connect.set_server_env(t, "NAVIGATOR_CHAT_IDENTITY", "enforce")
    assert ch2 and yaml.safe_load(t2)["mcp_servers"]["navigator"]["env"]["NAVIGATOR_CHAT_IDENTITY"] == "enforce"
    assert t2.count("NAVIGATOR_CHAT_IDENTITY") == 1
    assert connect.set_server_env(t2, "NAVIGATOR_CHAT_IDENTITY", "enforce") == (t2, False)
    no_env = "mcp_servers:\n  navigator:\n    command: /a\n"
    t3, _ = connect.set_server_env(no_env, "K", "v")
    assert yaml.safe_load(t3)["mcp_servers"]["navigator"] == {"command": "/a", "env": {"K": "v"}}


def test_connect_hermes_sets_the_mode_and_makes_the_key(env, monkeypatch):
    from pathlib import Path
    h = env / "hermes"
    pdir = h / "profiles" / "navigator"
    pdir.mkdir(parents=True)
    (pdir / "config.yaml").write_text(OLD)
    monkeypatch.setenv("HERMES_HOME", str(h))
    monkeypatch.setenv("NAVIGATOR_HOME", str(Path(__file__).resolve().parent.parent))
    monkeypatch.setattr(connect, "_restart", lambda out, no: None)
    monkeypatch.setattr(connect, "_hermes_bin", lambda: None)          # never the real Hermes of this host
    out = connect.hermes(reply_profiles=lambda p, o: None)
    env_ = yaml.safe_load((pdir / "config.yaml").read_text())["mcp_servers"]["navigator"]["env"]
    assert env_["NAVIGATOR_CHAT_IDENTITY"] == "log" and (env / "cfg" / "chat.key").is_file()
    assert any(x.startswith("chat identity: log") for x in out)
    assert json.loads((pdir / "navigator-guard.json").read_text())["chat_identity_key"].endswith("chat.key")
    # again with no flag: the mode is kept
    connect.hermes(reply_profiles=lambda p, o: None, chat_identity="enforce")
    connect.hermes(reply_profiles=lambda p, o: None)
    env_ = yaml.safe_load((pdir / "config.yaml").read_text())["mcp_servers"]["navigator"]["env"]
    assert env_["NAVIGATOR_CHAT_IDENTITY"] == "enforce"
    with pytest.raises(connect.ConnectError):
        connect.hermes(reply_profiles=lambda p, o: None, chat_identity="loud")


def test_packaged_plugins_are_found(monkeypatch, tmp_path):
    """A pip install has no integrations/ folder: the copy in the wheel (navigator_hermes) is used."""
    import importlib.resources
    pkg = tmp_path / "navigator_hermes"
    (pkg / "navigator-guard").mkdir(parents=True)
    monkeypatch.delenv("NAVIGATOR_HOME", raising=False)
    monkeypatch.setattr(connect.sys, "executable", str(tmp_path / "a" / "b" / "c" / "python"))
    monkeypatch.setattr(connect, "__file__", str(tmp_path / "site" / "navigator_engineer" / "connect.py"))
    monkeypatch.setattr(importlib.resources, "files", lambda name: pkg)
    assert connect.integrations() == pkg
