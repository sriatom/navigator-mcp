"""Who is asking, when NAVIGATOR's MCP server runs over stdio for a chat bot (Hermes on Slack or Telegram).

Over HTTPS the gate knows the logged-in user. Over stdio there is no login: the chat bot is one process for every
chat user. So the bot's Hermes plugin (integrations/hermes/navigator-guard) stamps every NAVIGATOR tool call with
the chat user who sent the message, in the extra argument `_navigator_caller`:

    <base64url(JSON {"p": platform, "u": chat user id, "n": display name, "s": session, "t": unix time})>.<HMAC>

HMAC-SHA256 with the key in <config dir>/chat-identity.key (mode 600, made by `navigator-mcp chat-key`). The model
cannot read that file (navigator-guard blocks it) so it cannot make a stamp; a stamp is good for MAX_AGE seconds.

users.yml links chat users to NAVIGATOR users:   CHAT_IDS: {slack: U01ABC, telegram: "123456789"}

Modes (env NAVIGATOR_CHAT_IDENTITY, set only in the bot's MCP settings; the host's own CLI use is never affected):
  off       as before: the bot acts as the host (admin)
  log       as before, and each call's stamp, chat user and linked NAVIGATOR user are written to
            <STATE_PATH>/chat-identity.log, so an admin can link the chat users the bot has seen
            (`navigator-setup user seen`, then `navigator-setup user chat`)
  enforce   the call runs as the linked NAVIGATOR user: that user's role and per-inventory levels, the same
            checks as HTTPS. No stamp, a bad or old one, or a chat user not linked: refused.
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from .paths import config_dir, state_dir, write_private

MODES = ("off", "log", "enforce")
ARG = "_navigator_caller"
MAX_AGE = 900                         # seconds a stamp stays good (a long turn still fits)
LOG_NAME = "chat-identity.log"
_current: contextvars.ContextVar[tuple[str, str, str] | None] = contextvars.ContextVar("navigator_caller",
                                                                                      default=None)


class IdentityError(Exception):
    pass


def mode() -> str:
    m = str(os.environ.get("NAVIGATOR_CHAT_IDENTITY") or "off").strip().lower()
    return m if m in MODES else "off"


def key_file() -> Path:
    return Path(os.environ.get("NAVIGATOR_CHAT_KEY") or config_dir() / "chat-identity.key").expanduser()


def make_key() -> Path:
    """Create the stamp key if there is none (mode 600). Returns its path; an existing key is kept."""
    p = key_file()
    if not p.is_file():
        p.parent.mkdir(parents=True, exist_ok=True)
        write_private(p, secrets.token_hex(32) + "\n")
    return p


def _key() -> bytes | None:
    try:
        k = key_file().read_text().strip()
    except OSError:
        return None
    return k.encode() if len(k) >= 32 else None


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def stamp(platform: str, chat_user: str, name: str = "", session: str = "", now: float | None = None) -> str:
    """A stamp, as the Hermes plugin makes it (tests and tools use this; the plugin has its own copy)."""
    k = _key()
    if not k:
        raise IdentityError(f"no stamp key at {key_file()}: run `navigator-mcp chat-key` on the host")
    body = _b64(json.dumps({"p": platform, "u": str(chat_user), "n": name, "s": session,
                            "t": int(now if now is not None else time.time())}, separators=(",", ":")).encode())
    return body + "." + hmac.new(k, body.encode(), hashlib.sha256).hexdigest()


def verify(token, now: float | None = None) -> dict | None:
    """The stamp's claims if it is genuine and fresh, else None."""
    k = _key()
    if not k or not isinstance(token, str) or token.count(".") != 1:
        return None
    body, sig = token.split(".")
    if not hmac.compare_digest(hmac.new(k, body.encode(), hashlib.sha256).hexdigest(), sig):
        return None
    try:
        c = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, TypeError):
        return None
    t = c.get("t") if isinstance(c, dict) else None
    if not isinstance(t, int) or abs((now if now is not None else time.time()) - t) > MAX_AGE:
        return None
    if not c.get("p") or not c.get("u"):
        return None
    return c


def _users() -> dict:
    from . import users
    return users._load()                                 # noqa: SLF001


def linked(platform: str, chat_user: str, d: dict | None = None) -> tuple[str, str] | None:
    """(NAVIGATOR user, role) linked to this chat user, or None. A disabled account links to nothing."""
    d = _users() if d is None else d
    p, u = str(platform).lower(), str(chat_user)
    for name, e in d.items():
        if not isinstance(e, dict) or str(e.get("HASH") or "").startswith("!"):
            continue
        ids = (e.get("CHAT_IDS") or {}).get(p)
        if u in ([str(x) for x in ids] if isinstance(ids, list) else [str(ids)] if ids else []):
            return name, str(e.get("ROLE") or "")
    return None


def set_link(d: dict, name: str, platform: str, chat_user: str | None) -> bool:
    """Link (or with None unlink) a chat user to a NAVIGATOR user in a loaded users dict; the caller saves.
    A chat user links to one NAVIGATOR user only: an older link is moved."""
    p = str(platform or "").strip().lower()
    if p not in ("slack", "telegram") or name not in d:
        raise IdentityError("platform: slack or telegram, and an existing user")
    u = str(chat_user or "").strip()
    if u and not all(ch.isalnum() or ch in "-_" for ch in u):
        raise IdentityError("chat user id: letters, digits, - and _ only (Slack: U01ABC..., Telegram: digits)")
    changed = False
    for n, e in d.items():
        ids = (e.get("CHAT_IDS") or {}) if isinstance(e, dict) else {}
        if u and n != name and str(ids.get(p) or "") == u:
            ids.pop(p)
            changed = True
    e = d[name]
    ids = dict(e.get("CHAT_IDS") or {})
    if u:
        changed |= ids.get(p) != u
        ids[p] = u
    elif p in ids:
        ids.pop(p)
        changed = True
    if ids:
        e["CHAT_IDS"] = ids
    else:
        e.pop("CHAT_IDS", None)
    return changed


def current() -> tuple[str, str, str] | None:
    """(user, role, where) of the chat user this call runs for (enforce mode), else None."""
    return _current.get()


def _log(line: dict) -> None:
    try:
        d = state_dir()
        d.mkdir(parents=True, exist_ok=True)
        fd = os.open(d / LOG_NAME, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), **line}) + "\n")
    except OSError:
        pass


def seen(limit: int = 50) -> list[dict]:
    """The chat users the bot has seen lately (newest first, one row each): platform, id, name, linked user."""
    try:
        lines = (state_dir() / LOG_NAME).read_text().splitlines()[-5000:]
    except OSError:
        return []
    out: dict[tuple, dict] = {}
    for ln in reversed(lines):
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not r.get("chat_user"):
            continue
        k = (r.get("platform"), r.get("chat_user"))
        if k not in out:
            out[k] = {"platform": k[0], "chat_user": k[1], "name": r.get("name") or "", "last": r.get("time"),
                      "user": (linked(k[0], k[1]) or ("", ""))[0]}
        if len(out) >= limit:
            break
    return list(out.values())


def check(args: dict, tool: str) -> tuple[str, str, str] | None:
    """Take the stamp out of the call's arguments (always) and decide who the call runs as.
    Returns (user, role, where) for enforce mode, None for off/log. Raises IdentityError when refused."""
    m = mode()
    tok = args.pop(ARG, None) if isinstance(args, dict) else None
    if m == "off":
        return None
    c = verify(tok)
    who = linked(c["p"], c["u"]) if c else None
    _log({"mode": m, "tool": tool, "stamp": "ok" if c else ("bad" if tok else "missing"),
          "platform": (c or {}).get("p"), "chat_user": (c or {}).get("u"), "name": (c or {}).get("n"),
          "user": who[0] if who else None})
    if m == "log":
        return None
    if not c:
        raise IdentityError("this call carries no valid chat identity, so NAVIGATOR does not know who is asking; "
                            "nothing was done")
    if not who:
        raise IdentityError(f"your {c['p']} user ({c.get('n') or c['u']}) is not linked to a NAVIGATOR user yet; "
                            f"an admin links it: navigator-setup user chat <user> --{c['p']} {c['u']}")
    return who[0], who[1], f"chat:{c['p']}"


def middleware():
    """FastMCP middleware for the stdio server: strips the stamp and, in enforce mode, runs the call as the
    linked user (gate._who() and everything behind it see that user)."""
    from fastmcp.exceptions import ToolError
    from fastmcp.server.middleware import Middleware

    class Caller(Middleware):
        async def on_call_tool(self, context, call_next):
            args = getattr(context.message, "arguments", None)
            try:
                who = check(args if isinstance(args, dict) else {}, context.message.name)
            except IdentityError as e:
                raise ToolError(str(e)) from None
            if who is None:
                return await call_next(context)
            tok = _current.set(who)
            try:
                return await call_next(context)
            finally:
                _current.reset(tok)

    return Caller()
