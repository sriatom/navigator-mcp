"""Periodic inventory sync: every inventory whose META.SOURCE has SYNC_HOURS > 0 is synced from its source
(NetBox, Nautobot, CloudVision, NetBrain) when due. Run by a timer on the host:

    python -m atlas_inventory.autosync            sync what is due
    python -m atlas_inventory.autosync --all      sync every inventory with a source now
    python -m atlas_inventory.autosync --status   the last result of each

It is the same interview as a sync by hand (topic inventory_sync): preview first, and the commit only when the
preview has no errors and changes something. The admin turned this on for the inventory (SYNC_HOURS), so no one
confirms each run; every write is versioned and audited as usual (who: HOST:<user>, action interview:inventory_sync).
New devices follow NEW_DEVICES: added at once (add) or listed as pending (review) for an OK in the console.
Deselected devices (EXCLUDE) are never added. Results: <ATLAS STATE_PATH>/autosync.json.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import yaml

from . import config, interview, inventory


def _state_file(cfg) -> Path:
    return Path(cfg.state_path) / "autosync.json"


def load_state(cfg) -> dict:
    try:
        return json.loads(_state_file(cfg).read_text())
    except (OSError, ValueError):
        return {}


def _save_state(cfg, st: dict) -> None:
    f = _state_file(cfg)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, sort_keys=True))
    tmp.replace(f)


def sources(cfg) -> dict[str, dict]:
    """{inventory name (no INVENTORY_): META.SOURCE} for every inventory with a source."""
    out = {}
    for n in inventory.list_names(cfg.data_path):
        try:
            doc = yaml.safe_load(inventory.resolve(cfg.data_path, n).read_text()) or {}
        except (OSError, yaml.YAMLError, inventory.InventoryError):
            continue
        src = (doc.get("META") or {}).get("SOURCE") if isinstance(doc, dict) else None
        if isinstance(src, dict) and src.get("TYPE"):
            out[n.removeprefix("INVENTORY_")] = src
    return out


def due(cfg, now: float | None = None) -> list[str]:
    now = now or time.time()
    st = load_state(cfg)
    out = []
    for name, src in sources(cfg).items():
        h = int(src.get("SYNC_HOURS") or 0)
        if h > 0 and now - float((st.get(name) or {}).get("at") or 0) >= h * 3600 - 60:
            out.append(name)
    return out


def run(cfg, name: str, approve=None) -> dict:
    """One sync of one inventory. Returns (and stores) {at, result, summary, errors, pending}."""
    rec = {"at": time.time(), "when": time.strftime("%Y-%m-%d %H:%M:%S")}
    did = None
    try:
        d = interview.start(cfg, "inventory_sync", host=True, inventory_name=name)
        did = d["id"]
        if approve:
            _, probs = interview.answer(cfg, did, {"APPROVE": list(approve)}, host=True)
            if probs:
                raise interview.InterviewError("; ".join(probs))
        pv = interview.preview(cfg, did, host=True)
        rec.update(summary=pv["summary"], errors=pv["errors"], warnings=pv["warnings"][:50],
                   pending=pv.get("pending") or [])
        if pv["errors"] or not pv["commit_code"]:
            rec["result"] = "error"
        elif pv["diff"].startswith("(no file text changes"):
            rec["result"] = "no change"
        else:
            interview.commit(cfg, did, pv["commit_code"], host=True)
            rec["result"] = "synced"
            did = None
    except (interview.InterviewError, OSError, ValueError) as e:
        rec.update(result="error", errors=[str(e)])
    finally:
        if did:
            interview.cancel(cfg, did)
    st = load_state(cfg)
    st[name] = rec
    _save_state(cfg, st)
    return rec


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg = config.load()
    if "--status" in argv:
        for n, r in sorted(load_state(cfg).items()):
            print(f"{n:28} {r.get('when')}  {r.get('result')}  {(r.get('summary') or [''])[0]}")
        return 0
    names = list(sources(cfg)) if "--all" in argv else due(cfg)
    bad = 0
    for n in names:
        r = run(cfg, n)
        bad += r["result"] == "error"
        print(f"{n}: {r['result']}" + (f" - {'; '.join(r.get('errors') or [])}" if r["result"] == "error" else
                                       f" - {(r.get('summary') or [''])[0]}"))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
