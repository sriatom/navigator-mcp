"""navigator-guard (integrations/hermes/navigator-guard): private paths, LOCAL projects, web queries."""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from navigator_engineer import research

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def G(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("navigator_guard", ROOT / "integrations/hermes/navigator-guard/__init__.py")
    g = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(g)
    home = tmp_path / "home"
    (home / ".config/navigator").mkdir(parents=True)
    ws = home / "jobs"
    (ws / "SECRETJOB/CONFIG").mkdir(parents=True)
    (ws / "SECRETJOB/CONFIG/BOS-93360A [10.3.1.3].txt").write_text("hostname BOS-93360A\n")
    (ws / "OPENJOB").mkdir()
    (ws / "OPENJOB/.navigator_mode").write_text("CLOUD\n")
    (home / ".config/navigator/navigator.yml").write_text(
        f"PROJECT_ROOT: {ws}\nMODELS:\n  LOCAL:\n    URL: http://10.9.9.9:11434/v1\n")
    hh = tmp_path / "hermes"
    hh.mkdir()
    (hh / "navigator-guard.json").write_text('{"always_local": false}')
    for k in ("NAVIGATOR_BOOTSTRAP", "ATLAS_BOOTSTRAP", "RUDDER_BOOTSTRAP"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HERMES_HOME", str(hh))
    g.home, g.ws, g.hh = home, ws, hh
    return g


def call(g, tool, sid="s1", **args):
    return g.on_pre_tool_call(tool_name=tool, args=args, session_id=sid)


def on(g, sid, url):
    g.on_api_request(session_id=sid, base_url=url, model="m", provider="p")


def test_off_without_the_profile_file(G):
    (G.hh / "navigator-guard.json").unlink()
    assert call(G, "read_file", path="~/.atlas/data/CREDENTIALS.yml") is None


def test_private_paths_in_any_form(G):
    for p in ("~/.atlas/data/CREDENTIALS.yml", f"{G.home}/.config/atlas/vault.key", "$HOME/.rudder/audit.log",
              "~/.hermes/push-approvals/x.decision"):
        r = call(G, "terminal", command=f"cat {p}")
        assert r and r["action"] == "block" and "private" in r["message"], p
    assert call(G, "mcp__navigator__inventory", action="list") is None       # NAVIGATOR's own tools pass


def test_mode_files_only_through_navigator(G):
    r = call(G, "write_file", path=f"{G.ws}/SECRETJOB/.navigator_mode", content="CLOUD")
    assert r["action"] == "block" and "mode action=set" in r["message"]


def test_local_project_on_a_cloud_model(G):
    on(G, "c", "https://cloud.example.com/v1")
    r = call(G, "read_file", sid="c", path=f"{G.ws}/SECRETJOB/CONFIG/x.txt")
    assert r["action"] == "block" and "/model local" in r["message"] and "SECRETJOB" in r["message"]
    assert call(G, "read_file", sid="c", path=f"{G.ws}/OPENJOB/notes.txt") is None          # CLOUD project
    assert call(G, "mcp__navigator__project", sid="c", action="search", project="SECRETJOB", search="x") is None
    # unknown endpoint counts as cloud
    assert call(G, "read_file", sid="new", path=f"{G.ws}/SECRETJOB/a")["action"] == "block"
    # a cd is remembered for later relative paths
    on(G, "c2", "https://cloud.example.com/v1")
    assert call(G, "terminal", sid="c2", command=f"cd {G.ws}/SECRETJOB")["action"] == "block"


def test_local_model_may_read_but_web_queries_stay_generic(G):
    on(G, "l", "http://10.9.9.9:11434/v1")                 # the configured local model
    assert call(G, "read_file", sid="l", path=f"{G.ws}/SECRETJOB/CONFIG/x.txt") is None
    assert call(G, "web_search", sid="l", query="nx-os hsrp version 2 preempt delay")is None
    for q in ("hsrp issue on 10.3.1.3", "BOS-93360A hsrp flapping", "SECRETJOB vlan question",
              "interface Vlan3102\n ip address 10.1.2.251/24\n hsrp 3102"):
        r = call(G, "web_search", sid="l", query=q)
        assert r and r["action"] == "block" and "LOCAL session" in r["message"], q


def test_navigator_tool_marks_the_session_local(G):
    on(G, "n", "http://127.0.0.1:11434/v1")
    call(G, "mcp__navigator__project", sid="n", action="search", project="SECRETJOB", search="vlan")
    assert call(G, "web_search", sid="n", query="SECRETJOB vlan 3102")["action"] == "block"


def test_always_local(G):
    (G.hh / "navigator-guard.json").write_text('{"always_local": true}')
    assert call(G, "web_search", query="bgp flap 192.0.2.7")["action"] == "block"
    assert call(G, "web_search", query="eos bgp graceful restart defaults") is None


def test_settings_files_named_by_connect(G, tmp_path):
    atlas = tmp_path / "atlas.yml"
    atlas.write_text(f"DATA_PATH: {tmp_path}/vault-data\n")
    (G.hh / "navigator-guard.json").write_text(json.dumps({"always_local": False, "atlas_bootstrap": str(atlas)}))
    assert call(G, "terminal", command=f"ls {tmp_path}/vault-data")["action"] == "block"


def test_broken_settings_fail_closed(G):
    (G.home / ".config/navigator/navigator.yml").write_text("PROJECT_ROOT: [unclosed\n")
    r = call(G, "terminal", command="echo hi")
    assert r["action"] == "block" and "cannot read NAVIGATOR's settings" in r["message"]


def test_model_command_unwrap(G):
    assert G.on_gateway_dispatch(SimpleNamespace(text="`/model local`")) == {"action": "rewrite", "text": "/model local"}
    assert G.on_gateway_dispatch(SimpleNamespace(text="please /model local now")) is None
    assert G.on_gateway_dispatch(SimpleNamespace(text="/model local")) is None


@pytest.mark.parametrize("q", ["bgp on 10.1.1.1", "fe80::1:2 neighbor", "aa:bb:cc:dd:ee:ff moved", "remote-as 65001",
                               "router bgp 65000", "eos 4.33.1 release notes", "hostname leaf1", "%BGP-5-ADJCHANGE",
                               "how to configure hsrp", "SECRET node", "a\nb\nc"])
def test_same_rules_as_research(G, q):
    assert G.check_generic(q, ["SECRET"]) == research.check_generic(q, ["SECRET"])


def test_chat_identity_stamp(G, monkeypatch):
    """Merge step 1b: the latest speaker of a conversation stamps NAVIGATOR's tool calls; NAVIGATOR verifies it."""
    from navigator_gate import identity
    monkeypatch.setenv("NAVIGATOR_CONFIG_DIR", str(G.home / ".config/navigator"))
    monkeypatch.delenv("NAVIGATOR_CHAT_KEY", raising=False)
    identity.make_key()
    entry = SimpleNamespace(session_key="agent:x:slack:group:T1:C1:th1", origin=None)
    store = SimpleNamespace(lookup_by_session_id=lambda sid: entry if sid == "sess-1" else None)
    G.on_gateway_dispatch(event=SimpleNamespace(text="hello"), session_store=store)
    G.on_admission(session_key=entry.session_key, platform="slack",
                   source={"platform": "slack", "user_id": "U0SRI", "user_name": "Pat"})
    r = G.on_stamp(tool_name="mcp__navigator__inventory", args={"action": "list", "_navigator_caller": "fake"},
                   session_id="sess-1")
    c = identity.verify(r["args"]["_navigator_caller"])
    assert r["action"] == "modify" and c["p"] == "slack" and c["u"] == "U0SRI" and c["n"] == "Pat"
    assert G.on_stamp(tool_name="terminal", args={}, session_id="sess-1") is None          # only NAVIGATOR's tools
    r = G.on_stamp(tool_name="mcp__navigator__inventory", args={"_navigator_caller": "fake"}, session_id="cron-9")
    assert r == {"action": "modify", "args": {"_navigator_caller": ""}}                     # no speaker: no stamp
    blocked = call(G, "terminal", command="cat ~/.config/navigator/chat-identity.key")
    assert blocked and blocked.get("action") == "block"


# ------------------------------------------------------------------ both YAML parsers (Hermes on 3.14 has only ruamel)
@pytest.fixture(params=["pyyaml", "ruamel"])
def parser(request, monkeypatch):
    if request.param == "ruamel":
        pytest.importorskip("ruamel.yaml")
        monkeypatch.setitem(sys.modules, "yaml", None)               # import yaml -> ImportError
    return request.param


SAMPLE = """a: on
b: off
c: yes
d: No
e: TRUE
f: "on"
g: y
h: N
i: 0o17
j: 017
k: 1:30
l: ~
m: [Yes, n, 1.5, 1_000]
n: 2026-12-24
on: key
twice: first
twice: last
base: &b {x: 1, y: 2}
merged:
  <<: *b
  x: 3
"""


def test_both_parsers_read_the_same(G, parser):
    import datetime
    assert G._yaml_load().__name__ == ("safe_load" if parser == "pyyaml" else "_ruamel_load")
    f = G.home / "s.yml"
    f.write_text(SAMPLE)
    d = G._yaml(str(f))
    assert d == {"a": True, "b": False, "c": True, "d": False, "e": True, "f": "on", "g": "y", "h": "N",
                 "i": "0o17", "j": 15, "k": 90, "l": None, "m": [True, "n", 1.5, 1000],
                 "n": datetime.date(2026, 12, 24), True: "key", "twice": "last", "base": {"x": 1, "y": 2},
                 "merged": {"x": 3, "y": 2}}
    assert all(type(d[k]) is bool for k in "abcde")
    f.write_text("")
    assert G._yaml(str(f)) == {} and G._yaml(str(G.home / "none.yml")) == {}


def test_guard_works_with_either_parser(G, parser):
    assert call(G, "mcp__navigator__inventory", action="list") is None
    assert "private" in call(G, "terminal", command="cat ~/.atlas/data/CREDENTIALS.yml")["message"]
    on(G, "s1", "https://api.example.com/v1")
    assert call(G, "read_file", path=f"{G.ws}/SECRETJOB/CONFIG/x.txt")["action"] == "block"
    on(G, "s2", "http://10.9.9.9:11434/v1")                          # MODELS.LOCAL.URL, from navigator.yml
    assert call(G, "read_file", sid="s2", path=f"{G.ws}/SECRETJOB/CONFIG/x.txt") is None


@pytest.mark.parametrize("text", ["PROJECT_ROOT: [unclosed\n", "just text\n", "a: !!python/object:os.system x\n"])
def test_bad_settings_still_block_everything(G, parser, text):
    (G.home / ".config/navigator/navigator.yml").write_text(text)
    r = call(G, "mcp__navigator__inventory", action="list")
    assert r["action"] == "block" and "every tool is blocked" in r["message"]


def test_no_parser_blocks_everything(G, monkeypatch):
    for m in ("yaml", "ruamel", "ruamel.yaml"):
        monkeypatch.setitem(sys.modules, m, None)
    r = call(G, "mcp__navigator__inventory", action="list")
    assert r["action"] == "block" and "neither PyYAML nor ruamel.yaml" in r["message"]
