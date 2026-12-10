"""Add the semantic configuration to the specs index and create the Foundry IQ knowledge source and
knowledge base. Idempotent, no re-embedding, no documents touched. Free on the Free tier.
Run: source scripts/local-env.sh && uv run python scripts/build_knowledge_base.py
Needs Search Service Contributor on the search service (infra/main.bicep, opSearchService).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from biddesk import search  # noqa: E402
from biddesk.config import settings  # noqa: E402

search.create_index()
print(f"index {settings.search_index}: semantic configuration {search.SEMANTIC_CONFIG}")
search.create_knowledge_base()
print(f"knowledge source {settings.search_knowledge_source}, knowledge base {settings.search_knowledge_base}")
for q, st in (("epoxy pavement marking application temperature", "IA"), ("retroreflectivity minimum", "MN")):
    hits = search.search_specs_kb(q, st)
    print(f"  kb  '{q}' ({st}): {[(h['id'], h['state'], h['score']) for h in hits]}")
