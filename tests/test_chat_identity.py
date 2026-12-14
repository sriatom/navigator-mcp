"""Merge step 1b: the chat bot's caller stamp (navigator_gate.identity): signed, fresh, linked to a NAVIGATOR
user, and in enforce mode the call runs with that user's role and per-inventory levels."""
import asyncio
import json
import textwrap

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from atlas_inventory import server as A
from navigator_engineer.server import stdio_identity
from navigator_gate import access, gate, identity, users


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("NAVIGATOR_CONFIG_DIR", str(tmp_path / "cfg"))
    nav = tmp_path / "navigator.yml"
    nav.write_text(f"STATE_PATH: {tmp_path / 'state'}\n")
    monkeypatch.setenv("NAVIGATOR_BOOTSTRAP", str(nav))
    data = tmp_path / "data"
    data.mkdir()
    for n in ("LAB1", "SECRETDC"):
        (data / f"INVENTORY_{n}.yml").write_text("META: {DESCRIPTION: x}\nINVENTORY: []\n")
    (tmp_path / "atlas.yml").write_text(textwrap.dedent(f"""\
        DATA_PATH: {data}
        STATE_PATH: {tmp_path / 'atlasstate'}
        """))
    monkeypatch.setenv("ATLAS_BOOTSTRAP", str(tmp_path / "atlas.yml"))
    users.add("admin", "admin")
    users.add("eng", "engineer")
    d = users._load()
    access.set_levels(d, "eng", {"*": "RO", "SECRETDC": "NONE"})
    identity.set_link(d, "eng", "slack", "U0ENG")
    identity.set_link(d, "admin", "slack", "U0BOSS")
    users._save(d)
    identity.make_key()
    return tmp_path


def server():
    s = FastMCP("t")

    @s.tool()
    def who() -> str:
        return json.dumps(gate._who())

    @s.tool()
    def inventory_list() -> str:
        return getattr(A.inventory_list, "fn", A.inventory_list)()

    @s.tool()
    def inventory_edit(name: str) -> str:
        return "edited " + name
    return s


def call(s, tool, **args):
    async def go():
        async with Client(s) as c:
            r = await c.call_tool(tool, args)
            return r.content[0].text
    return asyncio.run(go())


def test_stamp_verify_and_links(env):
    t = identity.stamp("slack", "U0ENG", "Eng", "sess1")
    c = identity.verify(t)
    assert c["u"] == "U0ENG" and c["p"] == "slack"
    body, sig = t.split(".")
    assert identity.verify(body + "." + "0" * len(sig)) is None                     # forged
    assert identity.verify(identity.stamp("slack", "U0ENG", now=1)) is None          # too old
    assert identity.linked("slack", "U0ENG") == ("eng", "engineer")
    assert identity.linked("slack", "U0NOBODY") is None
    d = users._load()
    identity.set_link(d, "admin", "slack", "U0ENG")                                  # a chat user moves
    assert identity.linked("slack", "U0ENG", d) == ("admin", "admin")
    with pytest.raises(identity.IdentityError):
        identity.set_link(d, "admin", "slack", "U0 ENG; rm")


def test_off_and_log_modes_keep_host_behaviour(env, monkeypatch):
    monkeypatch.setenv("NAVIGATOR_CHAT_IDENTITY", "off")
    s = server()
    assert stdio_identity(s) == "off"
    assert "INVENTORY_SECRETDC" in call(s, "inventory_list")
    assert "INVENTORY_SECRETDC" in call(s, "inventory_list", **{identity.ARG: "anything"})   # stripped, ignored
    monkeypatch.setenv("NAVIGATOR_CHAT_IDENTITY", "log")
    s = server()
    stdio_identity(s)
    out = call(s, "inventory_list", **{identity.ARG: identity.stamp("slack", "U0NEW", "New Person")})
    assert "INVENTORY_SECRETDC" in out                                               # not enforced yet
    seen = identity.seen()
    assert seen[0]["chat_user"] == "U0NEW" and seen[0]["name"] == "New Person" and seen[0]["user"] == ""


def test_enforce_runs_as_the_linked_user(env, monkeypatch):
    monkeypatch.setenv("NAVIGATOR_CHAT_IDENTITY", "enforce")
    s = server()
    stdio_identity(s)
    eng = {identity.ARG: identity.stamp("slack", "U0ENG", "Eng")}
    assert json.loads(call(s, "who", **eng))[:2] == ["eng", "engineer"]
    out = call(s, "inventory_list", **eng)
    assert "INVENTORY_LAB1" in out and "INVENTORY_SECRETDC" not in out
    with pytest.raises(ToolError, match="needs the admin role"):
        call(s, "inventory_edit", name="LAB1", **eng)
    boss = {identity.ARG: identity.stamp("slack", "U0BOSS", "Boss")}
    assert "INVENTORY_SECRETDC" in call(s, "inventory_list", **boss)
    assert call(s, "inventory_edit", name="LAB1", **boss) == "edited LAB1"
    with pytest.raises(ToolError, match="not linked"):
        call(s, "inventory_list", **{identity.ARG: identity.stamp("slack", "U0NOBODY", "Stranger")})
    with pytest.raises(ToolError, match="no valid chat identity"):
        call(s, "inventory_list")
    with pytest.raises(ToolError, match="no valid chat identity"):
        call(s, "inventory_list", **{identity.ARG: "forged.stamp"})
