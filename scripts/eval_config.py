#!/usr/bin/env python3
"""Score local models on a config-writing task: same task, same project data, several models and runs, each
answer checked by navigator_engineer.config_check (no model judges another).

    .venv/bin/python scripts/eval_config.py TASK.yml [--models a,b] [--runs N] [--out DIR] [--batfish]

TASK.yml:
    project: /path/to/a projects folder/JOB          # the project folder (configs in it; OUT/ is not read)
    task: |                                 # what the user asked, word for word
      Move VLAN 3102 from ... Save ... one section per device ...
    search: "310[25]"                       # the config blocks the model gets, as local_model ask search=
    regex: true
    models: [gemma4:12b, qwen3.5:9b]        # or --models
    runs: 3
    expect:                                 # optional, see config_check.check
      hostnames: [...]
      keep_addresses: true
      root: {vlans: [3102], primary: [...], secondary: [...]}

The model gets what NAVIGATOR's local_model ask would give it (the project's top-level notes and the matching
config blocks) through MODELS.LOCAL (navigator.yml). Answers, checks and summary.md go to --out (default
<project>/OUT/EVAL/<time>/); nothing in the project is overwritten.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from navigator_engineer import config_check as C  # noqa: E402
from navigator_engineer import project_files as PF  # noqa: E402
from navigator_engineer.models import LocalModel  # noqa: E402

RULES = ("header", "stp", "hsrp", "platform", "source", "vlan_name", "remove", "steps", "expect", "batfish")


def context(pdir: Path, search: str, regex: bool, limit: int) -> str:
    nts = PF.notes(pdir)
    head = "".join(f"===== {n} (project notes) =====\n{t}\n" for n, t in nts)
    found = PF.search(pdir, search, None, regex, 200, max(10000, limit - len(head)))
    return head + "".join(f"===== {b['file']} (line {b['line']}) =====\n{b['block']}\n" for b in found["blocks"])


def answer_text(text: str) -> str:
    """The change file out of a reply: the fenced blocks if there are any, else the whole reply."""
    blocks = re.findall(r"```[^\n]*\n(.*?)```", text, re.S)
    return "\n".join(blocks) if blocks else text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("task")
    ap.add_argument("--models")
    ap.add_argument("--runs", type=int)
    ap.add_argument("--out")
    ap.add_argument("--url", help="OpenAI-compatible address of the local models (default MODELS.LOCAL.URL)")
    ap.add_argument("--batfish", action="store_true", help="also Batfish (VALIDATION MODE batfish on 127.0.0.1)")
    ap.add_argument("--rescore", metavar="DIR", help="check the answers saved in DIR again (no model calls)")
    a = ap.parse_args(argv)
    spec = yaml.safe_load(Path(a.task).read_text())
    pdir = Path(spec["project"])
    if a.rescore:
        return rescore(Path(a.rescore), pdir, spec, {"MODE": "batfish", "HOST": "127.0.0.1"} if a.batfish else None)
    models = a.models.split(",") if a.models else list(spec.get("models") or [])
    runs = a.runs or int(spec.get("runs") or 1)
    out = Path(a.out) if a.out else pdir / "OUT" / "EVAL" / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=False)
    from navigator_engineer.server import _s
    lm = LocalModel(_s())
    lm.cfg = dict(lm.cfg, TIMEOUT_SEC=max(900, int(lm.cfg["TIMEOUT_SEC"])))
    if a.url:
        lm.cfg["URL"] = a.url
    if not lm.cfg.get("URL"):
        ap.error("no local model address: MODELS.LOCAL.URL in navigator.yml (NAVIGATOR_BOOTSTRAP) or --url")
    ctx = context(pdir, spec["search"], bool(spec.get("regex")), int(lm.cfg["MAX_INPUT_CHARS"]))
    devices = C.load_sources(pdir)
    bf = {"MODE": "batfish", "HOST": "127.0.0.1"} if a.batfish else None
    rows = []
    for m in models:
        lm.cfg["MODEL"] = m
        for n in range(1, runs + 1):
            print(f"{m} run {n}/{runs} ...", flush=True)
            try:
                res = lm.chat(spec["task"], ctx)
            except Exception as e:                       # one model failing must not stop the others
                rows.append({"model": m, "run": n, "status": "error", "seconds": None, "fails": None,
                             "warns": None, "rules": str(e)[:80]})
                continue
            tag = f"{re.sub(r'[^A-Za-z0-9._-]', '_', m)}_{n}"
            (out / f"{tag}.txt").write_text(res["text"] + "\n")
            chk = score(res["text"], devices, spec.get("expect"), bf)
            (out / f"{tag}.check.md").write_text(C.report(chk, f"{m} run {n}"))
            failed = sorted({x["rule"] for x in chk["findings"] if x["level"] == "fail"})
            rows.append({"model": m, "run": n, "status": chk["status"], "seconds": res["seconds"],
                         "fails": chk["fails"], "warns": chk["warns"], "rules": ", ".join(failed) or "-"})
            print(f"  {chk['status']}: {chk['fails']} fail(s), {chk['warns']} warn(s) in {res['seconds']} s", flush=True)
    write_summary(out, Path(a.task).name, pdir, spec, runs, models, rows, bf)
    return 0


def score(text: str, devices: dict, expect: dict | None, bf) -> dict:
    try:
        return C.check(answer_text(text), devices, expect, bf)
    except C.CheckError as e:
        return {"status": "fail", "fails": 1, "warns": 0, "sections": 0,
                "findings": [{"rule": "format", "level": "fail", "device": "", "message": str(e)}]}


def rescore(d: Path, pdir: Path, spec: dict, bf) -> int:
    devices = C.load_sources(pdir)
    old = {(r["model"], r["run"]): r for r in json.loads((d / "results.json").read_text())}
    rows = []
    for (m, n), r in old.items():                    # results.json keeps the run order
        f = d / f"{re.sub(r'[^A-Za-z0-9._-]', '_', m)}_{n}.txt"
        if r["status"] == "error" or not f.exists():
            rows.append(r)
            continue
        chk = score(f.read_text(), devices, spec.get("expect"), bf)
        (d / f"{f.stem}.check.md").write_text(C.report(chk, f"{m} run {n}"))
        failed = sorted({x["rule"] for x in chk["findings"] if x["level"] == "fail"})
        rows.append(dict(r, status=chk["status"], fails=chk["fails"], warns=chk["warns"], rules=", ".join(failed) or "-"))
    models = list(dict.fromkeys(r["model"] for r in rows))
    write_summary(d, "rescored", pdir, spec, max(r["run"] for r in rows), models, rows, bf)
    return 0


def write_summary(out: Path, title: str, pdir: Path, spec: dict, runs: int, models: list, rows: list, bf) -> None:
    lines = [f"# Config eval: {title}", "", f"Project: {pdir.name}; search: `{spec['search']}`; "
             f"{runs} run(s) per model; checks: config_check{' + Batfish' if bf else ''}", "",
             "| model | run | result | fails | warns | seconds | failed rules |", "|---|---|---|---|---|---|---|"]
    lines += [f"| {r['model']} | {r['run']} | {r['status'].upper()} | {r['fails']} | {r['warns']} | {r['seconds']} | "
              f"{r['rules']} |" for r in rows]
    lines += ["", "| model | passes | mean fails | mean seconds |", "|---|---|---|---|"]
    for m in models:
        rs = [r for r in rows if r["model"] == m and r["fails"] is not None]
        if rs:
            lines.append(f"| {m} | {sum(r['status'] != 'fail' for r in rs)}/{len(rs)} | "
                         f"{sum(r['fails'] for r in rs) / len(rs):.1f} | {sum(r['seconds'] for r in rs) / len(rs):.0f} |")
    (out / "summary.md").write_text("\n".join(lines) + "\n")
    (out / "results.json").write_text(json.dumps(rows, indent=2) + "\n")
    print("\n".join(lines))
    print(f"\n-> {out}")


if __name__ == "__main__":
    sys.exit(main())
