"""One answer, for every NAVIGATOR surface (the bot, ATLAS, the console, CHART), to: which inventories exist, and
which may this user see or change. Merge plan step 1: callers use these and never re-implement the check.

Names are short (EVPN_DCI_LAB, not INVENTORY_EVPN_DCI_LAB). Levels and their meaning: access.py
(NONE hidden, RO see, RW work on it, FULL manage it; admins FULL everywhere).
"""
from __future__ import annotations

from . import access


def short(name) -> str:
    return str(name or "").removeprefix("INVENTORY_").removeprefix("INVENTORY-")


def names() -> list[str]:
    """Every ATLAS inventory (the host's view), short names, sorted. [] when ATLAS is not set up here."""
    try:
        from atlas_inventory import config, inventory
        return sorted(short(n) for n in inventory.list_names(config.load().data_path))
    except Exception:                                    # noqa: BLE001  (no ATLAS on this host)
        return []


def _entry(user):
    """users.yml entry for a name (looked up once), or the dict as given."""
    return access._users().get(user) if isinstance(user, str) else user   # noqa: SLF001


def level(user, inventory) -> str:
    """The user's level on one inventory. user: a user name, or a users.yml entry (dict)."""
    return access.level(_entry(user), short(inventory))


def can(user, inventory, need: str = "RO") -> bool:
    return access.at_least(level(user, inventory), need)


def visible(user, inventories=None, need: str = "RO") -> list[str]:
    """The inventories (all of ATLAS by default) this user may see (or reach `need` on). Names as given."""
    u = _entry(user)
    invs = names() if inventories is None else list(inventories)
    return [i for i in invs if access.at_least(access.level(u, short(i)), need)]


def refusal(user, inventory, need: str = "RO", what: str = "") -> str | None:
    """Why the user may not do this on the inventory, or None. `what` names the action (a tool, a page)."""
    have = level(user, inventory)
    if access.at_least(have, need):
        return None
    who = user if isinstance(user, str) else "you"
    lead = f"{what}: " if what else ""
    if have == "NONE":
        return f"{lead}you ({who}) have no access to inventory {short(inventory)}"
    return (f"{lead}needs {need} access to inventory {short(inventory)} (you, {who}, have {have}); "
            f"an admin can change this in the NAVIGATOR console, Users")
