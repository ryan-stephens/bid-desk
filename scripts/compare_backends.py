"""Run the golden invitations live on both agent backends and score them with the CI eval code.

  source scripts/local-env.sh
  uv run python scripts/compare_backends.py                       # all golden ITBs, both backends (~2 cents per run)
  uv run python scripts/compare_backends.py ITB-1001 --backends foundry

Every proposed calendar write is REJECTED (nothing is written to dbo.bid_calendar), and results go to
.runs/compare/<backend>/ (gitignored). data/runs/ (Replay and the offline evals) is never touched.
Unlike `python -m biddesk.evals --live`, which approves writes and re-records data/runs/.
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from biddesk.config import DATA, settings  # noqa: E402
from biddesk.evals import gate, score_run, summarize  # noqa: E402


def make_run(backend: str, itb: str, user: str):
    if backend == "foundry":
        from biddesk.foundry_agent import FoundryRun
        return FoundryRun(itb, user=user)
    from biddesk.pipeline import Run
    return Run(itb, user=user)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("itb_ids", nargs="*", help="default: every data/golden ITB")
    ap.add_argument("--backends", default="framework,foundry")
    ap.add_argument("--out", default=str(ROOT / ".runs" / "compare"))
    args = ap.parse_args()
    golds = {p.stem: json.loads(p.read_text()) for p in sorted((DATA / "golden").glob("ITB-*.json"))}
    ids = args.itb_ids or list(golds)
    user = os.environ.get("RECORD_USER", "operator (compare_backends.py)")
    print(f"model {settings.chat_model}  temperature {settings.temperature}", flush=True)

    results: dict[str, list[dict]] = {}
    for backend in args.backends.split(","):
        out = Path(args.out, backend)
        out.mkdir(parents=True, exist_ok=True)
        rows = []
        for itb in ids:
            try:
                run = make_run(backend, itb, user)
                snap = await run.start()
                if snap["awaiting_approval"]:
                    snap = await run.resolve(approve=False)  # never write during a comparison
            except Exception as e:  # one failed run shouldn't lose the others
                print(f"{backend:9s} {itb}: ERROR {type(e).__name__}: {str(e)[:300]}", flush=True)
                continue
            (out / f"{itb}.json").write_text(json.dumps(snap, indent=1, default=str), encoding="utf-8")
            r = score_run(snap, golds[itb])
            rows.append(r)
            agent = snap.get("agent") or {}
            print(f"{backend:9s} {itb}: {r['got']:7s} (expected {r['expected']})  codes {r['codes_correct']}/{r['items_expected']}  "
                  f"rules {r['rules_fired']}  {'; '.join(r['code_misses'])}  cost ${snap['usage']['est_cost_usd']}"
                  f"{'  agent ' + str(agent.get('name')) + ':' + str(agent.get('version')) if agent else ''}", flush=True)
        results[backend] = rows

    for backend, rows in results.items():
        if not rows:
            continue
        s = summarize(rows)
        fails = gate(s)
        print(f"\n== {backend}: {json.dumps(s)}")
        print(f"   GATES: {'PASS' if not fails else 'FAIL -> ' + '; '.join(fails)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
