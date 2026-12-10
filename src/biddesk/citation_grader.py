"""Citation provenance as a Foundry code-based evaluator.

This whole file is uploaded as the evaluator's code_text and runs in Foundry's sandbox (stdlib plus a
few listed packages, no network, no project imports). It applies the rule of grounding.check: every
spec citation must be a chunk that search_specs actually returned in this run. The LLM groundedness
judge scored a run with two never-retrieved citations 5/5, because the claims themselves were true
(they came from the invitation); provenance needs a lookup, not a judge.

Input: one evaluation row from foundry_evals.build_item (item["response"] is the message array:
tool calls, tool results, and the final assistant message holding the assessment JSON).
Score: valid citations / total citations (1.0 when there are none). Pass threshold: 1.0.
"""
import json


def grade(sample: dict, item: dict) -> float:
    messages = item.get("response") or []
    if isinstance(messages, str):
        messages = json.loads(messages)

    calls = {}  # tool_call_id -> tool name
    retrieved = set()
    answer = None
    for m in messages:
        content = m.get("content")
        if m.get("role") == "assistant" and isinstance(content, list):
            for c in content:
                if c.get("type") == "tool_call":
                    calls[c.get("tool_call_id")] = c.get("name")
        elif m.get("role") == "tool" and calls.get(m.get("tool_call_id")) == "search_specs":
            for c in content or []:
                hits = c.get("tool_result")
                if isinstance(hits, list):
                    retrieved.update(h.get("id") for h in hits if isinstance(h, dict))
        elif m.get("role") == "assistant" and isinstance(content, str):
            answer = content  # the last plain assistant message is the assessment

    if answer is None:
        return 0.0
    try:
        findings = json.loads(answer).get("spec_findings") or []
    except (ValueError, AttributeError):
        return 0.0
    cited = [f.get("chunk_id") for f in findings if isinstance(f, dict)]
    if not cited:
        return 1.0
    return sum(1 for c in cited if c in retrieved) / len(cited)
