"""Run invitations live against Azure and save the full run record for replay mode and offline evals.
Approval is given by the operator running this script (--approve / --reject).
Run: source scripts/local-env.sh && uv run python scripts/record.py ITB-1001 [ITB-1002 ...] [--reject]
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biddesk.pipeline import new_run  # noqa: E402


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("itb_ids", nargs="+")
    ap.add_argument("--reject", action="store_true")
    ap.add_argument("--out", default="data/runs")
    args = ap.parse_args()
    for itb in args.itb_ids:
        run = new_run(itb, user=os.environ.get("RECORD_USER", "operator (recording script)"))
        snap = await run.start()
        if snap["awaiting_approval"]:
            snap = await run.resolve(approve=not args.reject)
        Path(args.out, f"{itb}.json").write_text(json.dumps(snap, indent=1, default=str), encoding="utf-8")
        d, g = snap["decision"], snap["grounding"]
        print(f"{itb}: {d['recommendation']:7s} ${d['estimated_value_usd']:>10,.0f}  rules={[h['rule'] for h in d['rules_fired']]}  "
              f"evidence {g['evidence_found']}/{g['evidence_total']}  citations {g['citations_valid']}/{g['citations_total']}  "
              f"tools={len([e for e in snap['events'] if e['type']=='tool'])} blocked={len(snap['blocked_writes'])}  "
              f"suspicious={snap['assessment']['suspicious_content']['detected']}  cost=${snap['usage']['est_cost_usd']}")
        if snap.get("proposal"):
            print("   proposal:", snap["proposal"].get("requested"), "->", [e.get("result") for e in snap["events"] if e["name"] == "add_to_bid_calendar"])


asyncio.run(main())
