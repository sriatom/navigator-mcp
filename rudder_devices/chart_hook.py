"""CHART before/after snapshots around a change (CHART decision C8).

When CHART (the navigator-chart package) is installed, every change RUDDER applies gets:
  before  a CHART snapshot of the ticket's devices plus their neighbours, taken once the apply starts
          (approval used, before the drift check and any commit);
  after   the same scope again once the apply finished (verified and confirmed, or rolled back), and the diff
          between the two, saved with the after snapshot and summarised on the ticket.

A snapshot never blocks or fails a change: an error is recorded on the ticket and the change goes on.

CHART (rudder.yml / rudder.local.yml, optional):
  SNAPSHOTS   auto (default: on when navigator-chart is installed) | on | off
  NEIGHBOURS  true (default) | false: include the devices next to the changed ones
  PROJECT     a CHART project name for the snapshots (default: none, the inventory's own store)
"""
from __future__ import annotations

import time

MAX_DIFF_LINES = 40


def settings(s) -> dict:
    raw = dict(getattr(s, "chart", None) or {})
    mode = str(raw.get("SNAPSHOTS") or "auto").strip().lower()
    if mode not in ("auto", "on", "off"):
        mode = "auto"
    nb = raw.get("NEIGHBOURS")
    return {"SNAPSHOTS": mode,
            "NEIGHBOURS": True if nb is None else str(nb).strip().lower() in ("1", "true", "yes", "on"),
            "PROJECT": (str(raw["PROJECT"]).strip() or None) if raw.get("PROJECT") else None}


def _import_hooks():
    try:
        from navigator_chart import hooks
    except ImportError:
        return None
    return hooks


_hooks = _import_hooks          # tests replace this (tests/conftest.py turns CHART off for every test)


def enabled(s) -> bool:
    mode = settings(s)["SNAPSHOTS"]
    if mode == "off":
        return False
    return _hooks() is not None or mode == "on"


def _rudder(s):
    from .core import Rudder
    return Rudder(s)


def before(s, t: dict, rudder=None) -> dict | None:
    """Take the before snapshot for ticket t. Returns what goes on the ticket (t['chart']), or None when off."""
    if not enabled(s):
        return None
    cfg = settings(s)
    hooks = _hooks()
    started = time.monotonic()
    if hooks is None:
        return {"status": "error", "error": "CHART.SNAPSHOTS is on but navigator-chart is not installed"}
    try:
        r = hooks.before(t["id"], t["inventory"], [d["device"] for d in t["devices"]], cfg["PROJECT"],
                         rudder=rudder or _rudder(s), with_neighbours=cfg["NEIGHBOURS"])
    except Exception as e:  # noqa: BLE001  (a snapshot must never stop a change)
        return {"status": "error", "error": f"before snapshot: {type(e).__name__}: {e}"}
    return {"status": "before_taken" if r.get("status") == "done" else "error", "before": r.get("snapshot"),
            "scope": r.get("scope"), "before_counts": r.get("counts"),
            "before_sec": round(time.monotonic() - started, 1),
            **({"error": f"before snapshot ended {r.get('status')}"} if r.get("status") != "done" else {})}


def _short(d: dict) -> dict:
    """The diff as it goes on the ticket: per table counts, config diff lines (capped)."""
    changes, churn = d.get("changes") or {}, d.get("churn") or {}
    counts = d.get("counts") or {}
    out = {"tables": {t: counts[t] for t in changes if t in counts}, "config_lines": {}}
    for dev, lines in (d.get("config") or {}).items():
        if lines:
            out["config_lines"][dev] = lines[:MAX_DIFF_LINES] + (
                [f"... {len(lines) - MAX_DIFF_LINES} more lines"] if len(lines) > MAX_DIFF_LINES else [])
    if churn:
        out["churn"] = {t: counts[t] for t in churn if t in counts}
    return out


def after(s, t: dict, rudder=None) -> dict | None:
    """Take the after snapshot and the diff. Only when the before snapshot was taken."""
    ch = dict(t.get("chart") or {})
    if ch.get("status") != "before_taken":
        return ch or None
    cfg = settings(s)
    hooks = _hooks()
    started = time.monotonic()
    try:
        r = hooks.after(t["id"], t["inventory"], cfg["PROJECT"], rudder=rudder or _rudder(s))
    except Exception as e:  # noqa: BLE001
        ch.update(status="error", error=f"after snapshot: {type(e).__name__}: {e}")
        return ch
    ch.update(after=r.get("after"), after_sec=round(time.monotonic() - started, 1))
    if r.get("status") != "done":
        ch.update(status="error", error=f"after snapshot ended {r.get('status')}")
        return ch
    ch.update(status="diffed", same=bool(r.get("same")), summary=r.get("summary"), diff=_short(r.get("diff") or {}))
    return ch


def line(ch: dict | None) -> str:
    """One line for logs and notices."""
    if not ch:
        return ""
    if ch.get("status") == "error":
        return f"CHART: {ch.get('error')}"
    if ch.get("status") == "before_taken":
        return f"CHART: before snapshot {ch.get('before')} ({len(ch.get('scope') or [])} devices)"
    return (f"CHART: {ch.get('before')} -> {ch.get('after')}: "
            + ("no change" if ch.get("same") else (ch.get("summary") or "changes").splitlines()[0]))
