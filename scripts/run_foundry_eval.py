"""Score recorded runs with Foundry's built-in agent evaluators (LLM judge = our model deployment).

    uv run python scripts/run_foundry_eval.py .runs/compare/foundry/ITB-1001.json [more run files...]

Creates one evaluation (the schema + evaluators) and one run over the given rows, sent inline
(file_content: no dataset upload, no storage account). Waits for the result, prints a score table and
saves the raw output items to .runs/evals/<run id>.json. The run also appears in the Foundry portal
under Evaluations. Costs judge tokens: roughly 2 cents per row with gpt-4.1-mini and 4 evaluators.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from azure.ai.projects import AIProjectClient  # noqa: E402

from biddesk.config import credential, settings  # noqa: E402
from biddesk.foundry_evals import EVALUATORS, ITEM_SCHEMA, load_items, testing_criteria  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--name", default="bid-desk-recorded-runs")
    ap.add_argument("--only", nargs="+", choices=EVALUATORS, default=list(EVALUATORS))
    args = ap.parse_args()

    items = load_items(args.runs)
    project = AIProjectClient(endpoint=settings.foundry_project_endpoint, credential=credential())
    client = project.get_openai_client()

    ev = client.evals.create(
        name=args.name,
        data_source_config={"type": "custom", "item_schema": ITEM_SCHEMA, "include_sample_schema": False},
        testing_criteria=testing_criteria(settings.chat_model, tuple(args.only)),
    )
    run = client.evals.runs.create(
        eval_id=ev.id,
        name=f"{len(items)} rows: " + ", ".join(f"{i['backend']}/{i['itb_id']}" for i in items),
        data_source={"type": "jsonl", "source": {"type": "file_content",
                                                  "content": [{"item": i} for i in items]}},
    )
    print(f"eval {ev.id}  run {run.id}  judge {settings.chat_model}  rows {len(items)}")

    t0 = time.time()
    while run.status not in ("completed", "failed", "canceled"):
        time.sleep(10)
        run = client.evals.runs.retrieve(run.id, eval_id=ev.id)
        print(f"  {time.time() - t0:5.0f}s  {run.status}", flush=True)
    if run.status != "completed":
        sys.exit(f"run {run.status}: {getattr(run, 'error', None)}")

    out = [o.model_dump() for o in client.evals.runs.output_items.list(run_id=run.id, eval_id=ev.id)]
    dest = Path(".runs/evals") / f"{run.id}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"eval_id": ev.id, "run": run.model_dump(), "items": out}, indent=2, default=str),
                    encoding="utf-8")

    print(f"\n{'row':24s}" + "".join(f"{e[:22]:>24s}" for e in args.only))
    for o in out:
        item = o["datasource_item"]
        by = {r["name"]: r for r in o["results"]}
        cells = []
        for e in args.only:
            r = by.get(e, {})
            score = r.get("score")
            # passed=None means the judge call itself failed (e.g. a 429 from our deployment): not a verdict.
            verdict = "-" if not r else "ERROR" if r.get("passed") is None else "PASS" if r["passed"] else "FAIL"
            cells.append(verdict + (f" ({score:g})" if isinstance(score, (int, float)) else ""))
        print(f"{item['backend'] + '/' + item['itb_id']:24s}" + "".join(f"{c:>24s}" for c in cells))
    usage = getattr(run, "per_model_usage", None)
    print(f"\njudge usage: {usage}\nreport: {getattr(run, 'report_url', None)}\nsaved: {dest}")


if __name__ == "__main__":
    main()
