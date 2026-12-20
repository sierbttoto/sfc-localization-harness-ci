"""CLI:  python -m sfcloc {stages|status|run} ..."""
from __future__ import annotations

import argparse
import json
import sys

from .core import SfcLocError
from .pipeline import STAGES, Ctx, load_state, run_all, run_stage


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sfcloc")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stages", help="list pipeline stages")
    for name in ("status", "run"):
        sp = sub.add_parser(name)
        sp.add_argument("game_dir")
        sp.add_argument("--rom", help="path to the ORIGINAL ROM (never modified)")
        sp.add_argument("--workspace")
        if name == "run":
            sp.add_argument("--stage", help="run only this stage")
            sp.add_argument("--to", help="run up to and including this stage")
    a = ap.parse_args(argv)
    if a.cmd == "stages":
        for n, _, req, d in STAGES:
            print(f"{n:15} requires={','.join(req) or '-':18} {d}")
        return 0
    try:
        ctx = Ctx(a.game_dir, a.rom, a.workspace)
        if a.cmd == "status":
            state = load_state(ctx)
        elif a.stage:
            run_stage(ctx, a.stage)
            state = load_state(ctx)
        else:
            state = run_all(ctx, a.to)
    except SfcLocError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for n, *_ in STAGES:
        rec = state["stages"].get(n)
        if rec:
            print(f"{n:15} {rec['status']:16} {'; '.join(rec.get('notes', []))[:120]}")
    bad = [n for n, r in state["stages"].items() if r["status"] == "failed"]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
