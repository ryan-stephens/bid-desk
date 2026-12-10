"""Foundry evaluations over recorded runs (Lesson 5).

Dataset mode, not agent-target mode: our tools are function tools that *our* code executes, so the
evaluation service can't drive the agent itself (its tool calls would go unanswered). Instead each
recorded run becomes one turn-level row in the documented "separate query and response" format:

    query    = [system: research instructions, user: "Assess invitation ITB-xxxx."]
    response = [assistant tool_call, tool tool_result, ..., assistant: the assessment JSON]
    tool_definitions = the same schemas the Foundry agent version is built from

Rows are backend-neutral, so framework and Foundry runs are scored on equal terms. The judge is our
own model deployment (billed per token). These scores sit *beside* the code gates in biddesk.evals:
the decision, codes and citations are still checked by code; the judge adds process signals.
"""
from __future__ import annotations

import json
from pathlib import Path

from .foundry_agent import tool_schemas
from .prompts import RESEARCH

# Research phase only: the calendar write belongs to the propose/approval turn, which code validates.
EXCLUDED_TOOLS = {"add_to_bid_calendar"}

# Turn-level agent evaluators that support function tools. Composite evaluators (output_quality,
# tool_use_quality) are cheaper but the docs recommend a GPT-5.6 judge; we only deploy gpt-4.1-mini.
EVALUATORS = ("tool_call_accuracy", "tool_output_utilization", "task_adherence", "groundedness")

ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "array"},
        "response": {"type": "array"},
        "tool_definitions": {"type": "array"},
        "query_text": {"type": "string"},
        "response_text": {"type": "string"},
        "context": {"type": "string"},
        "itb_id": {"type": "string"},
        "backend": {"type": "string"},
    },
    "required": ["query", "response", "tool_definitions", "query_text", "response_text", "context",
                 "itb_id", "backend"],
}


def build_item(run: dict) -> dict:
    """One recorded run -> one evaluation row."""
    query = [
        {"role": "system", "content": RESEARCH},
        {"role": "user", "content": f"Assess invitation {run['itb_id']}."},
    ]
    response: list[dict] = []
    context: list[str] = []
    n = 0
    for e in run["events"]:
        if e.get("type") != "tool" or e.get("name") in EXCLUDED_TOOLS:
            continue
        n += 1
        call_id = f"call_{n}"
        response.append({"role": "assistant", "content": [
            {"type": "tool_call", "tool_call_id": call_id, "name": e["name"], "arguments": e.get("args") or {}}]})
        result = e.get("result") if e.get("status") == "ok" else {"error": e.get("result") or e.get("status")}
        response.append({"role": "tool", "tool_call_id": call_id, "content": [
            {"type": "tool_result", "tool_result": result}]})
        context.append(f"[{e['name']}({json.dumps(e.get('args') or {})})]\n{json.dumps(result)}")
    answer = json.dumps(run["assessment"])
    response.append({"role": "assistant", "content": answer})
    return {
        "query": query,
        "response": response,
        "tool_definitions": [t for t in tool_schemas() if t["name"] not in EXCLUDED_TOOLS],
        # Plain-text view for groundedness, which (unlike the agent evaluators) ignored our message
        # arrays and judged "empty query, empty context". Context = everything the tools returned in this
        # run: the same material the code citation check verifies against.
        "query_text": f"Assess invitation {run['itb_id']}.",
        "response_text": answer,
        "context": "\n\n".join(context),
        "itb_id": run["itb_id"],
        "backend": run.get("agent_backend", "framework"),
    }


def load_items(paths: list[Path]) -> list[dict]:
    return [build_item(json.loads(p.read_text(encoding="utf-8"))) for p in paths]


AGENT_MAPPING = {"query": "{{item.query}}", "response": "{{item.response}}",
                 "tool_definitions": "{{item.tool_definitions}}"}
# The service's validator insists that every row field an evaluator *can* use is mapped, so groundedness
# gets tool_definitions too even though it's judging response_text against context.
TEXT_MAPPING = {"query": "{{item.query_text}}", "response": "{{item.response_text}}", "context": "{{item.context}}",
                "tool_definitions": "{{item.tool_definitions}}"}


def testing_criteria(judge_deployment: str, only: tuple[str, ...] = EVALUATORS) -> list[dict]:
    return [
        {
            "type": "azure_ai_evaluator",
            "name": name,
            "evaluator_name": f"builtin.{name}",
            "initialization_parameters": {"deployment_name": judge_deployment},
            "data_mapping": TEXT_MAPPING if name == "groundedness" else AGENT_MAPPING,
        }
        for name in only
    ]


CITATION_EVALUATOR = "bid_desk_citation_provenance"


def register_citation_evaluator(project) -> str:
    """Upload citation_grader.py as a code-based evaluator (preview API; no LLM, no judge tokens)."""
    from azure.ai.projects.models import EvaluatorCategory, EvaluatorDefinitionType

    from . import citation_grader

    code = Path(citation_grader.__file__).read_text(encoding="utf-8")
    preview = {"Foundry-Features": "Evaluations=V1Preview"}  # custom evaluators are preview: opt-in header
    # Versions are immutable, so a new upload is only needed when the code changed. Reusing the
    # matching version keeps one version per grader revision (the same rule as the agent's versions).
    try:
        for existing in project.evaluators.list_versions(CITATION_EVALUATOR, headers=preview):
            if (existing.get("definition") or {}).get("code_text") == code:
                return existing["version"]
    except Exception as e:  # first registration: the evaluator name doesn't exist yet
        if getattr(e, "status_code", None) != 404:
            raise
    v = project.evaluators.create_version(
        name=CITATION_EVALUATOR,
        evaluator_version={
            "name": CITATION_EVALUATOR,
            "categories": [EvaluatorCategory.QUALITY],
            "display_name": "Citation provenance (Bid Desk)",
            "description": "Share of spec citations whose chunk_id search_specs actually returned in this run.",
            "definition": {
                "type": EvaluatorDefinitionType.CODE,
                "code_text": code,
                "init_parameters": {
                    "type": "object",
                    "properties": {"deployment_name": {"type": "string"}, "pass_threshold": {"type": "number"}},
                    "required": ["deployment_name", "pass_threshold"],
                },
                "metrics": {"result": {"type": "continuous", "desirable_direction": "increase",
                                       "min_value": 0.0, "max_value": 1.0}},
                "data_schema": {"type": "object", "required": ["item"],
                                "properties": {"item": {"type": "object",
                                                        "properties": {"response": {"type": "array"}}}}},
            },
        },
        headers=preview,
    )
    return v.version


def citation_criterion(judge_deployment: str) -> dict:
    # deployment_name is required by the API schema for orchestration even though no model is called.
    return {"type": "azure_ai_evaluator", "name": "citation_provenance", "evaluator_name": CITATION_EVALUATOR,
            "initialization_parameters": {"deployment_name": judge_deployment, "pass_threshold": 1.0}}
