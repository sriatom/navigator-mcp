"""Per-inventory access levels (navigator_gate.access) and the MCP gate's check of them."""
import pytest

from navigator_gate import access, gate, users


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("NAVIGATOR_CONFIG_DIR", str(tmp_path / "cfg"))
    nav = tmp_path / "navigator.yml"
    nav.write_text(f"STATE_PATH: {tmp_path / 'state'}\n")
    monkeypatch.setenv("NAVIGATOR_BOOTSTRAP", str(nav))
    users.add("admin", "admin")
    users.add("eng", "engineer")
    return tmp_path


def _set(name, levels):
    d = users._load()
    changed = access.set_levels(d, name, levels)
    users._save(d)
    return changed


def test_defaults_admin_full_engineer_rw(env):
    assert access.level("admin", "PALAB2") == "FULL"
    assert access.level("eng", "PALAB2") == "RW"
    assert access.level("nobody", "PALAB2") == "NONE"


def test_levels_per_inventory_and_names_normalised(env):
    changed = _set("eng", {"*": "NONE", "INVENTORY_PALAB2": "full", "DC_CORE": "RO"})
    assert "PALAB2 RW -> FULL" in changed and "DC_CORE RW -> RO" in changed
    assert access.level("eng", "PALAB2") == "FULL"
    assert access.level("eng", "inventory_palab2.yml") == "FULL"
    assert access.level("eng", "DC_CORE") == "RO"
    assert access.level("eng", "EVPN_LAB") == "NONE"
    assert access.visible("eng", ["PALAB2", "DC_CORE", "EVPN_LAB"]) == ["PALAB2", "DC_CORE"]
    assert access.may("eng", "DC_CORE", "RO") and not access.may("eng", "DC_CORE", "RW")
    _set("eng", None)                                      # back to the role default
    assert access.level("eng", "EVPN_LAB") == "RW"


def test_admin_cannot_be_lowered_deleted_or_demoted(env):
    d = users._load()
    with pytest.raises(ValueError):
        access.set_levels(d, "admin", {"*": "RO"})
    with pytest.raises(users.UserError):
        users.remove("admin")
    with pytest.raises(users.UserError):
        users.set_role("admin", "engineer")
    with pytest.raises(ValueError):
        access.norm("WRITE")


def test_prefs(env):
    assert access.prefs("eng") == {"theme": "auto", "assurance_hide_nodata": True}
    assert access.set_prefs("eng", {"theme": "light"})["theme"] == "light"
    assert access.prefs("eng")["assurance_hide_nodata"] is True
    assert access.prefs("admin")["theme"] == "auto"
    with pytest.raises(ValueError):
        access.set_prefs("eng", {"theme": "pink"})
    with pytest.raises(ValueError):
        access.set_prefs("eng", {"assurance_hide_nodata": "yes"})
    with pytest.raises(ValueError):
        access.set_prefs("eng", {"password": "x"})
    assert "theme" in access._prefs_file().read_text()
    assert "HASH" not in access._prefs_file().read_text()


def test_gate_inventory_refusal(env):
    _set("eng", {"*": "NONE", "PALAB2": "RO", "PALAB1": "RW", "LAB3": "FULL"})
    r = gate.inventory_refusal
    assert r("eng", "device_read", {"inventory": "PALAB2"}) is None
    assert "no access" in r("eng", "device_read", {"inventory": "DC_CORE"})
    assert "needs RW" in r("eng", "change_propose", {"inventory": "PALAB2"})
    assert r("eng", "change_propose", {"inventory": "PALAB1"}) is None
    assert "needs RW" in r("eng", "change", {"action": "propose", "inventory": "PALAB2"})
    assert r("eng", "change", {"action": "status", "inventory": "PALAB2"}) is None
    assert "needs FULL" in r("eng", "change", {"action": "apply", "inventory": "PALAB1"})
    assert r("eng", "change", {"action": "apply", "inventory": "LAB3"}) is None
    assert "no access" in r("eng", "inventory", {"action": "show", "name": "DC_CORE"})
    assert r("eng", "skill", {"action": "list"}) is None             # no inventory: role rules only
