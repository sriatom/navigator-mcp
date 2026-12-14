"""Per-inventory access (RO / RW / FULL) and per-user settings, shared by every NAVIGATOR web app and MCP server.

users.yml (users.py) keeps, per user, an optional

  INVENTORIES: {"*": RW, INVENTORY_PALAB2: FULL, INVENTORY_DC_CORE: NONE}

"*" is every inventory not named. A missing INVENTORIES means the role's default (DEFAULT_LEVEL): engineers RW,
as before this existed. The admin role has FULL on every inventory and nothing can lower it.

  NONE   the inventory is hidden: not listed, not readable
  RO     see it: CHART snapshots, maps, collected data, Assurance, Excel; NAVIGATOR reads (show commands)
  RW     RO + work on it: Assurance "check again", map layouts; NAVIGATOR change proposals and clear tickets
  FULL   RW + manage it: rename / delete snapshots, WATCH orders, collection schedules; apply, schedule or cancel
         approved changes over MCP (approval itself stays /pushok on the approval channel)

The built-in `admin` account (PROTECTED) is always an admin with every app; it cannot be deleted, disabled or
demoted.

prefs.yml (next to users.yml, mode 600) keeps each user's settings for the web apps: the theme, and
Assurance's "hide checks with no data". Not secrets; kept apart so the password file is written less often.
"""
from __future__ import annotations

import threading

import yaml

from .paths import users_file, write_private

LEVELS = ("NONE", "RO", "RW", "FULL")
LEVEL_TITLES = {"NONE": "no access", "RO": "read only", "RW": "read and work", "FULL": "full"}
DEFAULT_LEVEL = {"admin": "FULL", "engineer": "RW"}
PROTECTED = "admin"
ALL = "*"

PREF_DEFAULTS = {"theme": "auto", "assurance_hide_nodata": True}
PREF_CHOICES = {"theme": ("auto", "light", "dark")}

_lock = threading.Lock()
_cache: dict = {"key": None, "users": {}}


def _users() -> dict:
    p = users_file()
    try:
        st = p.stat()
    except OSError:
        return {}
    key = (str(p), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] != key:
            try:
                _cache["users"] = dict((yaml.safe_load(p.read_text()) or {}).get("USERS") or {})
            except (OSError, yaml.YAMLError):
                _cache["users"] = {}
            _cache["key"] = key
        return _cache["users"]


def inv_key(name) -> str:
    """Inventory name as compared everywhere (as RUDDER's config.inv_key): upper case, no INVENTORY_ or .yml."""
    n = str(name or "").strip().upper()
    n = n[:-4] if n.endswith(".YML") else n
    return n.removeprefix("INVENTORY_")


def norm(level) -> str:
    v = str(level or "").strip().upper()
    if v not in LEVELS:
        raise ValueError(f"access level: one of {', '.join(LEVELS)} (not {level!r})")
    return v


def at_least(have: str, need: str) -> bool:
    return LEVELS.index(have) >= LEVELS.index(need)


def table(u: dict | None) -> dict[str, str]:
    """The user's levels as stored, with the role default filled in for "*" (admin: FULL, fixed)."""
    if not isinstance(u, dict):
        return {ALL: "NONE"}
    role = str(u.get("ROLE") or "")
    if role == "admin":
        return {ALL: "FULL"}
    raw = u.get("INVENTORIES")
    if not isinstance(raw, dict):
        return {ALL: DEFAULT_LEVEL.get(role, "NONE")}
    out = {}
    for k, v in raw.items():
        try:
            out[ALL if str(k) == ALL else inv_key(k)] = norm(v)
        except ValueError:
            continue
    out.setdefault(ALL, "NONE")
    return out


def level(user: str | dict | None, inventory: str | None) -> str:
    """The user's level on one inventory. A dict is the user's users.yml entry; a name is looked up now."""
    u = _users().get(user) if isinstance(user, str) else user
    t = table(u)
    if not inventory:
        return t[ALL]
    return t.get(inv_key(inventory), t[ALL])


def may(user, inventory: str | None, need: str = "RO") -> bool:
    return at_least(level(user, inventory), need)


def visible(user, inventories) -> list[str]:
    """The inventories (of those given) the user may see (RO or more)."""
    u = _users().get(user) if isinstance(user, str) else user
    return [i for i in inventories if at_least(level(u, i), "RO")]


def set_levels(users: dict, name: str, levels: dict | None) -> list[str]:
    """Write a user's INVENTORIES into a loaded users dict (the caller saves). None = back to the role default.
    Returns what changed, for the log."""
    u = users.get(name)
    if u is None:
        raise ValueError(f"no user {name}")
    if str(u.get("ROLE") or "") == "admin":
        raise ValueError("an admin has FULL access to every inventory; that cannot be changed")
    before = table(u)
    if levels is None:
        u.pop("INVENTORIES", None)
    else:
        clean = {}
        for k, v in levels.items():
            k = ALL if str(k).strip() == ALL else inv_key(k)
            if not k or len(k) > 128:
                continue
            clean[k] = norm(v)
        clean.setdefault(ALL, "NONE")
        star = clean[ALL]
        clean = {k: v for k, v in clean.items() if k == ALL or v != star}     # same as "*": not stored
        u["INVENTORIES"] = clean
    after = table(u)
    return [f"{k} {before.get(k, before[ALL])} -> {after.get(k, after[ALL])}"
            for k in sorted(set(before) | set(after))
            if before.get(k, before[ALL]) != after.get(k, after[ALL])]


# ------------------------------------------------------------------ settings (prefs.yml)
def _prefs_file():
    return users_file().with_name("prefs.yml")


def _prefs_all() -> dict:
    p = _prefs_file()
    try:
        return dict((yaml.safe_load(p.read_text()) or {}).get("PREFS") or {})
    except (OSError, yaml.YAMLError):
        return {}


def prefs(name: str) -> dict:
    got = _prefs_all().get(name) or {}
    out = dict(PREF_DEFAULTS)
    for k in PREF_DEFAULTS:
        if k in got:
            out[k] = got[k]
    return out


def set_prefs(name: str, changes: dict) -> dict:
    clean = {}
    for k, v in (changes or {}).items():
        if k not in PREF_DEFAULTS:
            raise ValueError(f"unknown setting {k}")
        if isinstance(PREF_DEFAULTS[k], bool):
            if not isinstance(v, bool):
                raise ValueError(f"{k}: true or false")
        elif k in PREF_CHOICES and v not in PREF_CHOICES[k]:
            raise ValueError(f"{k}: one of {', '.join(PREF_CHOICES[k])}")
        clean[k] = v
    with _lock:
        d = _prefs_all()
        d.setdefault(name, {}).update(clean)
        write_private(_prefs_file(), "# NAVIGATOR web app settings per user (theme, page options). No secrets.\n"
                      + yaml.safe_dump({"PREFS": d}, sort_keys=True))
    return prefs(name)
