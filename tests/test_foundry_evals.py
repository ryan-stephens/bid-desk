"""Evaluation rows are built offline from recorded runs; no service calls."""
import json
from pathlib import Path

from biddesk import foundry_evals

RUN = {
    "itb_id": "ITB-9",
    "agent_backend": "foundry",
    "assessment": {"itb_id": "ITB-9", "summary": "ok"},
    "events": [
        {"type": "tool", "name": "get_invitation", "args": {"itb_id": "ITB-9"}, "status": "ok", "result": {"text": "doc"}},
        {"type": "tool", "name": "search_specs", "args": {"query": "q", "state": "IA"}, "status": "error", "result": "boom"},
        {"type": "tool", "name": "add_to_bid_calendar", "args": {}, "status": "ok", "result": {}},
        {"type": "note", "name": "ignored"},
    ],
}


def test_row_pairs_each_tool_call_with_its_result_and_ends_with_the_assessment():
    item = foundry_evals.build_item(RUN)
    assert [m["role"] for m in item["query"]] == ["system", "user"]
    assert item["query"][1]["content"] == "Assess invitation ITB-9."
    roles = [m["role"] for m in item["response"]]
    assert roles == ["assistant", "tool", "assistant", "tool", "assistant"]  # calendar write excluded
    call, result = item["response"][0]["content"][0], item["response"][1]
    assert call["name"] == "get_invitation" and result["tool_call_id"] == call["tool_call_id"]
    assert item["response"][3]["content"][0]["tool_result"] == {"error": "boom"}
    assert json.loads(item["response"][-1]["content"]) == RUN["assessment"]
    assert "add_to_bid_calendar" not in {t["name"] for t in item["tool_definitions"]}
    assert item["backend"] == "foundry"


def test_rows_build_from_the_recorded_replay_runs():
    paths = sorted(Path("data/runs").glob("*.json"))
    items = foundry_evals.load_items(paths)
    assert items and all(i["response"][-1]["role"] == "assistant" for i in items)


def test_agent_evaluators_get_messages_and_groundedness_gets_text_with_context():
    for c in foundry_evals.testing_criteria("judge"):
        assert c["evaluator_name"].startswith("builtin.")
        assert c["initialization_parameters"] == {"deployment_name": "judge"}
        want = {"query", "response", "context", "tool_definitions"} if c["name"] == "groundedness" else {"query", "response", "tool_definitions"}
        assert set(c["data_mapping"]) == want


def test_groundedness_context_holds_every_tool_result_and_the_answer_is_plain_text():
    item = foundry_evals.build_item(RUN)
    assert "[get_invitation(" in item["context"] and '"doc"' in item["context"]
    assert "add_to_bid_calendar" not in item["context"]
    assert json.loads(item["response_text"]) == RUN["assessment"]


def test_citation_grader_matches_the_code_grounding_check_on_every_recorded_run():
    """The function uploaded to Foundry must agree with grounding.check, run for run."""
    from biddesk.citation_grader import grade
    paths = sorted(Path("data/runs").glob("*.json")) + sorted(Path(".runs/compare").glob("*/*.json"))
    for p in paths:
        run = json.loads(p.read_text(encoding="utf-8"))
        g = run.get("grounding")
        if not g:
            continue
        expected = g["citations_valid"] / g["citations_total"] if g["citations_total"] else 1.0
        assert grade({}, foundry_evals.build_item(run)) == expected, p


def test_citation_grader_fails_a_citation_that_was_never_retrieved():
    from biddesk.citation_grader import grade
    run = dict(RUN, events=[
        {"type": "tool", "name": "search_specs", "args": {}, "status": "ok", "result": [{"id": "a"}, {"id": "b"}]}],
        assessment={"spec_findings": [{"chunk_id": "a"}, {"chunk_id": "zzz"}]})
    assert grade({}, foundry_evals.build_item(run)) == 0.5


def test_citation_grader_source_is_self_contained_for_the_sandbox():
    src = Path("src/biddesk/citation_grader.py").read_text(encoding="utf-8")
    imports = [line for line in src.splitlines() if line.startswith(("import ", "from "))]
    assert imports == ["import json"]
