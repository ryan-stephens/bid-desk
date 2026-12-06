"""Deterministic checks on the agent's output.

1. Every pay item's evidence quote must appear in the invitation (whitespace and case tolerant).
2. Every spec citation must be a chunk that search_specs actually returned in this run.
Both are string/set lookups: free, instant, and not an LLM judging an LLM.
"""
import re

from .schema import Assessment, GroundingReport


def _norm(s: str) -> str:
    s = s.replace("“", '"').replace("”", '"').replace("’", "'").replace("|", " ")
    return re.sub(r"\s+", " ", s).strip().lower()


def check(assessment: Assessment, source_text: str, retrieved_chunk_ids: set[str]) -> GroundingReport:
    src = _norm(source_text)
    missing = [p.evidence for p in assessment.pay_items if _norm(p.evidence) not in src]
    invalid = [f.chunk_id for f in assessment.spec_findings if f.chunk_id not in retrieved_chunk_ids]
    return GroundingReport(
        evidence_found=len(assessment.pay_items) - len(missing), evidence_total=len(assessment.pay_items),
        missing_evidence=missing,
        citations_valid=len(assessment.spec_findings) - len(invalid), citations_total=len(assessment.spec_findings),
        invalid_citations=invalid,
    )
