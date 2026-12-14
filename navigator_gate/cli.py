"""navigator-setup tls ... / user ... / http ...: the HTTPS certificate, the HTTP users and the client settings.

  navigator-setup tls init [--name NAME ...]   make the local CA (once) and the server certificate
  navigator-setup tls renew [--name NAME ...]  a new server certificate, same CA (clients keep trusting it)
  navigator-setup tls show
  navigator-setup user add NAME [--role engineer|admin]    prints the new password ONCE
  navigator-setup user reset NAME                           a new password, printed once
  navigator-setup user role NAME ROLE
  navigator-setup user remove NAME
  navigator-setup user list
  navigator-setup user show NAME                            role, chat accounts, inventory access
  navigator-setup user chat NAME [--slack ID] [--telegram ID] [--clear slack|telegram]
                                                            link the user's chat accounts (the chat bot runs as them)
  navigator-setup user seen                                 chat users the bot has seen, and who they are linked to
  navigator-setup user access NAME [INVENTORY=LEVEL ...] [--default LEVEL] [--reset]
                                                            per-inventory access: NONE, RO, RW or FULL
  navigator-setup http show                    the URLs, ports and how to connect Claude Code / Cursor / Hermes
"""
from __future__ import annotations

import argparse
import getpass
import socket
import sys
import time

from . import tls, users
from .paths import http_settings, state_dir

SERVERS = (("NAVIGATOR", "navigator-mcp", "the front door: every tool"),
           ("ATLAS", "atlas-mcp", "ATLAS on its own: inventories"),
           ("RUDDER", "rudder-mcp", "RUDDER on its own: device reads and changes"))


def _log(line: str) -> None:
    try:
        d = state_dir()
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(d / "settings.log", "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{getpass.getuser()}\t{line}\n")
    except OSError:
        pass


def _show_password(name: str, pw: str, out=print) -> None:
    out(f"\nUser {name}: password (shown once, not stored anywhere in clear text):\n\n    {pw}\n")
    out(f"Clients send:  Authorization: Bearer {name}.<password>")
    out("Keep it in your password manager. Lost: navigator-setup user reset " + name + "\n")


def tls_show(out=print) -> None:
    i = tls.info()
    if not i.get("ready"):
        out(f"TLS: not set up ({i['dir']}): navigator-setup tls init")
        return
    out(f"CA file (give it to clients): {i['ca_file']}")
    out(f"CA: {i['ca_subject']}, expires {i['ca_expires']}")
    out(f"CA SHA-256: {i['ca_sha256']}")
    out(f"server certificate: {i['cert_file']}, expires {i['cert_expires']} ({i['days_left']} days)")
    out(f"names in it: {', '.join(i['names'])}")


def http_show(out=print) -> None:
    h = http_settings()
    host = socket.getfqdn() or socket.gethostname()
    out(f"bind {h['BIND']} (navigator.yml HTTP.BIND)")
    for key, prog, what in SERVERS:
        out(f"  {prog:14} https://{host}:{h['PORTS'][key]}/mcp   {what}   (systemd: {prog}-https)")
    tls_show(out)
    us = users.listing()
    out("users: " + (", ".join(f"{u['user']} ({u['role']})" for u in us) if us else
                     "none yet: navigator-setup user add <name> --role admin"))
    port = h["PORTS"]["NAVIGATOR"]
    ca = tls.files()["ca"]
    out(f"""
Connect (copy {ca} to the client machine first):
  Claude Code:
    claude mcp add --transport http navigator https://{host}:{port}/mcp --header "Authorization: Bearer <user>.<password>"
    and start Claude Code with NODE_EXTRA_CA_CERTS=<path to ca.pem>
  Cursor (~/.cursor/mcp.json), with NODE_EXTRA_CA_CERTS set the same way:
    {{"mcpServers": {{"navigator": {{"url": "https://{host}:{port}/mcp",
                                  "headers": {{"Authorization": "Bearer <user>.<password>"}}}}}}}}
  Hermes on another machine (config.yaml mcp_servers), with SSL_CERT_FILE=<path to ca.pem>:
    navigator: {{url: "https://{host}:{port}/mcp", headers: {{Authorization: "Bearer <user>.<password>"}}}}
  Check:  curl --cacert ca.pem https://{host}:{port}/mcp   -> 401 (login required) means TLS works""")


def _user_show(name: str, out=print) -> None:
    s = users.show(name)
    out(f"user     {s['user']}  ({s['role']}{', disabled' if s['disabled'] else ''}), created {s['created'] or '-'}")
    chat = ", ".join(f"{k} {v}" for k, v in sorted(s["chat"].items())) or \
        f"none (navigator-setup user chat {name} --slack <member ID>)"
    out(f"chat     {chat}")
    acc = s["access"]
    rest = [f"{k}={v}" for k, v in sorted(acc.items()) if k != "*"]
    out(f"access   every inventory {acc['*']}" + (f"; {', '.join(rest)}" if rest else ""))


def _user_chat(a, out=print) -> None:
    name = a.name.lower()
    links = {}
    if a.slack is not None:
        links["slack"] = a.slack
    if a.telegram is not None:
        links["telegram"] = a.telegram
    for p in a.clear:
        links[p] = ""
    if links:
        changed = users.set_chat(name, links)
        _log(f"HTTP user chat: {name}: {'; '.join(changed) or 'no change'}")
        out(f"{name}: {'; '.join(changed) or 'no change'} (the bot sees it with the next message)")
    _user_show(name, out)


def _user_seen(out=print) -> None:
    from . import identity
    rows = identity.seen()
    if not rows:
        out("No chat users seen yet. The bot writes them when its NAVIGATOR server runs with "
            "NAVIGATOR_CHAT_IDENTITY log or enforce (navigator-setup connect hermes sets log): send it a message "
            "that uses a NAVIGATOR tool, then look again.")
        return
    out(f"{'platform':9} {'chat user id':16} {'name':20} {'last seen':20} linked to")
    for r in rows:
        out(f"{r['platform'] or '-':9} {r['chat_user']:16} {(r['name'] or '-')[:20]:20} {r['last'] or '-':20} "
            f"{r['user'] or '(not linked)'}")
    if any(not r["user"] for r in rows):
        out("\nLink one: navigator-setup user chat <user> --slack <id>   (or --telegram <id>)")


def _user_access(a, out=print) -> None:
    name = a.name.lower()
    if a.reset or a.levels or a.default:
        levels = {}
        for item in a.levels:
            inv, sep, lv = item.partition("=")
            if not sep or not inv.strip():
                raise users.UserError(f"{item!r}: write INVENTORY=LEVEL, for example EVPN_DC=RO")
            levels[inv.strip()] = lv.strip()
        changed = users.set_access(name, None) if a.reset else users.set_access(name, levels, a.default)
        _log(f"HTTP user access: {name}: {'; '.join(changed) or 'no change'}")
        out(f"{name}: {'; '.join(changed) or 'no change'}")
        from . import inventories
        known = set(inventories.names())
        unknown = [k for k in levels if known and inventories.short(k) not in known]
        if unknown:
            out(f"note: no inventory named {', '.join(unknown)} here yet (kept: it applies once one exists)")
    _user_show(name, out)


def main(argv: list[str], out=print) -> int:
    ap = argparse.ArgumentParser(prog="navigator-setup", description="HTTPS and users of the HTTP MCP servers")
    sub = ap.add_subparsers(dest="area", required=True)
    t = sub.add_parser("tls").add_subparsers(dest="cmd", required=True)
    for c in ("init", "renew"):
        x = t.add_parser(c)
        x.add_argument("--name", action="append", default=[], help="another DNS name or IP for the certificate")
    t.add_parser("show")
    u = sub.add_parser("user").add_subparsers(dest="cmd", required=True)
    x = u.add_parser("add")
    x.add_argument("name")
    x.add_argument("--role", default="engineer", choices=users.ROLES)
    for c in ("reset", "remove", "show"):
        u.add_parser(c).add_argument("name")
    x = u.add_parser("chat", help="link Slack / Telegram accounts to a user")
    x.add_argument("name")
    x.add_argument("--slack", metavar="ID", help="Slack member ID (U01ABC...)")
    x.add_argument("--telegram", metavar="ID", help="Telegram user ID (digits)")
    x.add_argument("--clear", action="append", default=[], choices=("slack", "telegram"))
    u.add_parser("seen", help="chat users the bot has seen (log or enforce mode)")
    x = u.add_parser("access", help="per-inventory access levels")
    x.add_argument("name")
    x.add_argument("levels", nargs="*", metavar="INVENTORY=LEVEL")
    x.add_argument("--default", metavar="LEVEL", help='level on every other inventory ("*")')
    x.add_argument("--reset", action="store_true", help="back to the role default")
    x = u.add_parser("role")
    x.add_argument("name")
    x.add_argument("role", choices=users.ROLES)
    u.add_parser("list")
    sub.add_parser("http").add_subparsers(dest="cmd", required=True).add_parser("show")
    a = ap.parse_args(argv)
    try:
        if a.area == "tls":
            if a.cmd == "show":
                tls_show(out)
            else:
                r = tls.init(a.name, renew=a.cmd == "renew")
                _log(f"TLS {a.cmd}: made {', '.join(r['made']) or 'nothing'}; names {', '.join(r.get('names', []))}")
                out(f"made: {', '.join(r['made']) or 'nothing (already there; tls renew for a new certificate)'}")
                tls_show(out)
                if r["made"]:
                    out("Now: systemctl --user restart rudder-scheduler (change pages, 8794) and the *-mcp-https "
                        "units you use")
        elif a.area == "user":
            if a.cmd == "add":
                pw = users.add(a.name, a.role)
                _log(f"HTTP user added: {a.name.lower()} ({a.role})")
                _show_password(a.name.lower(), pw, out)
            elif a.cmd == "reset":
                pw = users.reset(a.name)
                _log(f"HTTP user password reset: {a.name}")
                _show_password(a.name, pw, out)
                out("Running servers accept the old password for up to 10 more minutes (login cache).")
            elif a.cmd == "role":
                users.set_role(a.name, a.role)
                _log(f"HTTP user role: {a.name} -> {a.role}")
                out(f"{a.name}: {a.role} (running servers: within 10 minutes, or restart them)")
            elif a.cmd == "remove":
                users.remove(a.name)
                _log(f"HTTP user removed: {a.name}")
                out(f"{a.name} removed (running servers: within 10 minutes, or restart them)")
            elif a.cmd == "show":
                _user_show(a.name.lower(), out)
            elif a.cmd == "chat":
                _user_chat(a, out)
            elif a.cmd == "seen":
                _user_seen(out)
            elif a.cmd == "access":
                _user_access(a, out)
            else:
                for r in users.listing() or [{"user": "(none)", "role": "", "created": ""}]:
                    out(f"{r['user']:20} {r['role']:9} created {r['created'] or '-'}")
        else:
            http_show(out)
    except (tls.TlsError, users.UserError) as e:
        print(f"navigator-setup: {e}", file=sys.stderr)
        return 2
    return 0
