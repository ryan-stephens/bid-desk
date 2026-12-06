"""Embed data/corpus/chunks.jsonl and upload it to the Azure AI Search index. Idempotent.
Run: uv run python scripts/build_index.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biddesk import search  # noqa: E402

rows = [json.loads(line) for line in open("data/corpus/chunks.jsonl", encoding="utf-8")]
search.create_index()
for i in range(0, len(rows), 64):
    batch = rows[i:i + 64]
    vectors = search.embed([f"{r['source']} {r['section']} {r['title']}\n{r['text']}" for r in batch])
    docs = [{**{k: r[k] for k in ("id", "source", "url", "section", "title", "text")},
             "page": r["page"], "state": search.SOURCE_STATE[r["id"].split("-")[0]], "vector": v}
            for r, v in zip(batch, vectors)]
    res = search.client().upload_documents(docs)
    print(f"uploaded {i + len(batch)}/{len(rows)}; failed: {sum(not x.succeeded for x in res)}")
