"""Operational (exec-mode) commands that change state without configuration: today `clear ...`.

They are never reads: each is a change ticket (change action=run) that needs the user's /pushok like any
change, and runs once after approval, in exec mode, through the device's normal read connection. Nothing to
roll back (a clear cannot be undone), so the approval message says so.
"""
from __future__ import annotations

import re
import types

EXEC_VERBS = ("clear",)
_CMD = re.compile(r"^clear(\s+[A-Za-z0-9_./:,\-*]+)+$", re.I)
# clears that wipe configuration, kill management sessions or destroy evidence: never, even with approval
DENY = re.compile(r"^clear\s+(configure|configuration|config|conf|startup|startup-config|nvram|line|vty|users?|ssh|"
                  r"terminal|logging|log|license|boot|system|crypto\s+(ca|key|pki)|aaa|archive|flash|disk)\b", re.I)
# wide-impact clears: allowed with approval, flagged in the approval request
WIDE = re.compile(r"\*|\ball\b|^clear\s+(ip\s+)?(bgp|ospf|isis|route|arp-cache|arp|mac|session)\s*$", re.I)
# adapters that run a plain command string in exec mode (delegated servers and vManage / FortiGate tools do not)
EXEC_ADAPTERS = {"native:eapi", "native:ssh-json", "native:netmiko-text", "native:netmiko-cli",
                 "native:panos-xml-api"}
_CONFIRM = re.compile(r"\[confirm\]|\[yes/no\]|\(yes/no\)|\[y/n\]|\(y/n\)|\[y/N\]|continue\?\s*$", re.I)


def check(commands: list[str]) -> list[str]:
    """The commands, normalised; RudderError-ready message (ValueError) for anything that is not an allowed
    exec command."""
    out = []
    for c in commands or []:
        s = " ".join(str(c).split())
        if not s:
            continue
        if not _CMD.match(s) or "|" in str(c):
            raise ValueError(f"not an allowed exec command: {c!r} (only 'clear ...', no pipes or chaining)")
        if DENY.match(s):
            raise ValueError(f"never allowed, even with approval: {c!r} (wipes configuration, ends management "
                             f"sessions or destroys evidence)")
        out.append(s)
    if not out:
        raise ValueError("give the clear commands to run")
    return out


def _confirming_send(self, conn, cmd):
    """SSH: send, then answer a confirmation prompt ([confirm] -> Enter, yes/no -> yes, y/n -> y)."""
    timeout = getattr(self.s, "timeout", 60)
    out = last = conn.send_command_timing(cmd, read_timeout=timeout) or ""
    for _ in range(3):
        tail = last[-120:]
        if not _CONFIRM.search(tail):
            break
        ans = "\n" if "[confirm]" in tail.lower() else ("yes" if "yes/no" in tail.lower() else "y")
        last = conn.send_command_timing(ans, read_timeout=timeout) or ""
        out += last
    self._log(f"exec {cmd!r}: {len(out or '')} characters")
    return out


def prepare(adapter):
    """The read adapter, set up to run exec commands: the device's own text, confirmations answered."""
    adapter.raw = True
    if hasattr(adapter, "_send") and hasattr(adapter, "_open"):          # SSH (netmiko) adapters
        adapter._send = types.MethodType(_confirming_send, adapter)
    return adapter
