"""Merge step 1: navigator_gate.inventories is the one answer to "which inventories, and may this user see X",
used by the gate and ATLAS's list (and by the console and CHART)."""
import textwrap

import pytest
from fastmcp.exceptions import ToolError

from atlas_inventory import server as A
from navigator_gate import access, gate, inventories, users


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("NAVIGATOR_CONFIG_DIR", str(tmp_path / "cfg"))
    nav = tmp_path / "navigator.yml"
    nav.write_text(f"STATE_PATH: {tmp_path / 'state'}\n")
    monkeypatch.setenv("NAVIGATOR_BOOTSTRAP", str(nav))
    data = tmp_path / "data"
    data.mkdir()
    for n in ("LAB1", "LAB2", "SECRETDC"):
        (data / f"INVENTORY_{n}.yml").write_text("META: {DESCRIPTION: x}\nINVENTORY: []\n")
    (tmp_path / "atlas.yml").write_text(textwrap.dedent(f"""\
        DATA_PATH: {data}
        STATE_PATH: {tmp_path / 'atlasstate'}
        """))
    monkeypatch.setenv("ATLAS_BOOTSTRAP", str(tmp_path / "atlas.yml"))
    users.add("admin", "admin")
    users.add("eng", "engineer")
    d = users._load()
    access.set_levels(d, "eng", {"*": "RO", "INVENTORY_SECRETDC": "NONE", "LAB2": "RW"})
    users._save(d)
    return tmp_path


def test_one_answer(env):
    assert inventories.names() == ["LAB1", "LAB2", "SECRETDC"]
    assert inventories.visible("admin") == ["LAB1", "LAB2", "SECRETDC"]
    assert inventories.visible("eng") == ["LAB1", "LAB2"]
    assert inventories.visible("eng", need="RW") == ["LAB2"]
    assert inventories.visible("nobody") == []
    assert inventories.visible("eng", ["INVENTORY_LAB1", "INVENTORY_SECRETDC"]) == ["INVENTORY_LAB1"]
    assert inventories.can("eng", "INVENTORY_LAB2", "RW") and not inventories.can("eng", "LAB1", "RW")
    assert "no access to inventory SECRETDC" in inventories.refusal("eng", "INVENTORY_SECRETDC")
    assert "needs FULL" in inventories.refusal("eng", "LAB2", "FULL", "change_apply")
    assert inventories.refusal("admin", "SECRETDC", "FULL") is None


def test_gate_and_atlas_list_use_it(env, monkeypatch):
    assert "no access to inventory SECRETDC" in gate.inventory_refusal("eng", "inventory", {"action": "show",
                                                                                         "name": "SECRETDC"})
    listing = getattr(A.inventory_list, "fn", A.inventory_list)
    monkeypatch.setattr(gate, "_who", lambda: ("stdio", "admin", "-"))       # the host (the bot over stdio)
    assert "INVENTORY_SECRETDC" in listing()
    monkeypatch.setattr(gate, "_who", lambda: ("eng", "engineer", "10.0.0.1"))   # a user behind the gate
    out = listing()
    assert "INVENTORY_LAB1" in out and "INVENTORY_SECRETDC" not in out
    with pytest.raises(ToolError, match="no access"):
        A._path(A._cfg(), "SECRETDC")
