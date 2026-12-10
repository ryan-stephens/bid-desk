"""Run one invitation end to end on the Foundry Agent Service path (live: calls the model, ~2 cents).

  source scripts/local-env.sh            # endpoints only (FOUNDRY_PROJECT_ENDPOINT, SQL_SERVER, ...)
  az login                                # DefaultAzureCredential uses this identity on a laptop
  uv run python scripts/run_foundry_itb.py ITB-1001            # human decision defaults to REJECT: no write
  uv run python scripts/run_foundry_itb.py ITB-1001 --approve  # really writes to dbo.bid_calendar (after validation)

Needs the Foundry User role on the project for your identity (infra/main.bicep, opFoundryUser).
The result goes to .runs/foundry/<itb>.json (gitignored). data/runs/ (Replay) is never touched.
"""
import argparse
import asyncio
import json
import logging
import os
import time
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from biddesk.config import DATA, settings  # noqa: E402
from biddesk.foundry_agent import FoundryRun  # noqa: E402


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("itb_id", nargs="?", default="ITB-1001")
    ap.add_argument("--approve", action="store_true", help="approve the proposed calendar write (default: reject)")
    ap.add_argument("--hold-seconds", type=float, default=0,
                    help="wait this long before the human decision (simulates a slow approver; the service expires a run after 10 min)")
    ap.add_argument("--out", default=str(ROOT / ".runs" / "foundry"))
    args = ap.parse_args()
    if not settings.foundry_project_endpoint:
        print("FOUNDRY_PROJECT_ENDPOINT is not set (source scripts/local-env.sh after a deploy).", file=sys.stderr)
        return 2

    run = FoundryRun(args.itb_id, user=os.environ.get("RECORD_USER", "operator (run_foundry_itb.py)"))
    snap = await run.start()
    print(f"agent {snap['agent']['name']}:{snap['agent']['version']}  conversation {snap['conversation_id']}")
    if snap["awaiting_approval"]:
        print("proposed:", json.dumps(snap["proposal"]["requested"]))
        if args.hold_seconds:
            print(f"holding the decision for {args.hold_seconds:.0f}s ...", flush=True)
            await asyncio.sleep(args.hold_seconds)
        t0 = time.monotonic()
        print("human decision:", "APPROVE" if args.approve else "REJECT (pass --approve to write)")
        snap = await run.resolve(approve=args.approve)
        print(f"  follow-up to the agent took {time.monotonic() - t0:.1f}s; agent said: {(snap['proposal'].get('final_text') or '')[:160]}")

    d, g = snap["decision"], snap["grounding"]
    tools_used = [e["name"] for e in snap["events"] if e["type"] == "tool"]
    print(f"{args.itb_id}: {d['recommendation']}  ${d['estimated_value_usd']:,.0f}  rules={[h['rule'] for h in d['rules_fired']]}")
    print(f"  evidence {g['evidence_found']}/{g['evidence_total']}  citations {g['citations_valid']}/{g['citations_total']}  "
          f"tool calls {len(tools_used)}  blocked writes {len(snap['blocked_writes'])}  "
          f"writes {len((snap.get('proposal') or {}).get('writes', []))}  cost ${snap['usage']['est_cost_usd']}")
    recorded = DATA / "runs" / f"{args.itb_id}.json"
    if recorded.exists():
        old = json.loads(recorded.read_text(encoding="utf-8"))["decision"]["recommendation"]
        print(f"  recorded framework-path decision: {old}  ->  {'same' if old == d['recommendation'] else 'DIFFERENT'}")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{args.itb_id}.json").write_text(json.dumps(snap, indent=1, default=str), encoding="utf-8")
    print(f"  saved {out / (args.itb_id + '.json')}")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    sys.exit(asyncio.run(main()))
