"""The Foundry path's guardrails, offline: a fake OpenAI client scripts what the agent asks for.

Nothing here calls Azure. It proves that with Foundry Agent Service driving the conversation, our
code still decides which function calls run, blocks the write during research, holds it for a
human, and validates it after approval.
"""
import copy
import json
from datetime import date, timedelta
from types import SimpleNamespace as NS

import pytest

from biddesk import config, db, foundry_agent, pipeline
from biddesk.config import DATA

RECORDED = json.loads((DATA / "runs" / "ITB-1001.json").read_text(encoding="utf-8"))
DUE = (date.today() + timedelta(days=30)).isoformat()


def call(name, args, cid):
    return NS(type="function_call", name=name, arguments=json.dumps(args), call_id=cid)


def text(s):
    return NS(type="message", text=s)


class FakeResponses:
    def __init__(self, script):
        self.script, self.requests = list(script), []

    async def create(self, **kw):
        self.requests.append(kw)
        output = self.script.pop(0)
        out_text = next((o.text for o in output if o.type == "message"), "")
        return NS(output=output, output_text=out_text, usage=NS(input_tokens=100, output_tokens=10))


class FakeOpenAI:
    def __init__(self, script):
        self.responses = FakeResponses(script)
        self.conversations = NS(create=self._conv)

    async def _conv(self, **kw):
        return NS(id="conv_test")

    async def close(self):
        pass


class FakeAgents:
    def __init__(self, latest_sha=None, older=()):
        self.latest_sha, self.created, self.older = latest_sha, [], dict(older)  # older: {version: sha}

    async def get(self, agent_name):
        if self.latest_sha is None:
            from azure.core.exceptions import ResourceNotFoundError
            raise ResourceNotFoundError("no agent")
        return NS(versions=NS(latest=NS(name=agent_name, version="3", metadata={"definition_sha": self.latest_sha})))

    async def list_versions(self, agent_name):
        yield NS(name=agent_name, version="3", metadata={"definition_sha": self.latest_sha})
        for version, sha in self.older.items():
            yield NS(name=agent_name, version=version, metadata={"definition_sha": sha})

    async def create_version(self, agent_name, definition, description, metadata):
        self.created.append(metadata)
        return NS(name=agent_name, version=str(4 + len(self.created) - 1))


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    foundry_agent._version_cache.clear()
    writes = []
    monkeypatch.setattr(db, "execute", lambda sql, *p: writes.append(p) or 1)
    monkeypatch.setattr(pipeline, "gather_facts", lambda a: RECORDED["facts"])
    return writes


def script_for_bid(proposal_args):
    return [
        # research turn 1: read the invitation, and try a write (as an injected document might ask)
        [call("get_invitation", {"itb_id": "ITB-1001"}, "c1"),
         call("add_to_bid_calendar", proposal_args, "c2")],
        # research turn 2: the structured assessment
        [text(json.dumps(RECORDED["assessment"]))],
        # propose: the agent asks for the write
        [call("add_to_bid_calendar", proposal_args, "c3")],
        # after the human decision
        [text("{}")],
    ]


def run_with(script, agents=None):
    project = NS(agents=agents or FakeAgents())
    return foundry_agent.FoundryRun("ITB-1001", user="tester", project=project, openai_client=FakeOpenAI(script))


GOOD = {"itb_id": "ITB-1001", "due_date": DUE, "estimator": "IA desk", "markup_pct": 12, "notes": "ok"}


async def test_write_blocked_during_research_then_held_for_approval(isolate):
    run = run_with(script_for_bid(GOOD))
    snap = await run.start()
    reqs = run._openai.responses.requests

    # every turn goes to the pinned version, in one conversation
    assert all(r["extra_body"]["agent_reference"] == {"type": "agent_reference", "name": "bid-desk-triage", "version": "4"}
               for r in reqs)
    assert {r["conversation"] for r in reqs} == {"conv_test"}
    # the read ran in our code, the research-time write was refused by policy and logged
    outputs = {o["call_id"]: json.loads(o["output"]) for o in reqs[1]["input"]}
    assert "untrusted_document" in outputs["c1"]["document"]
    assert outputs["c2"] == foundry_agent.BLOCKED
    assert len(snap["blocked_writes"]) == 1
    # the rules (code) decided; the proposed write is pending, not executed
    assert snap["decision"]["recommendation"] == RECORDED["decision"]["recommendation"] == "BID"
    assert snap["awaiting_approval"] and snap["proposal"]["requested"][0]["arguments"] == GOOD
    assert isolate == [] and snap["agent_backend"] == "foundry" and snap["agent"]["version"] == "4"
    assert snap["usage"]["input_token_count"] == 300

    snap = await run.resolve(approve=True)
    assert len(isolate) == 1 and snap["proposal"]["writes"][0]["approved_by"] == "tester"
    # the write's result went back to the agent as function_call_output for the held call id
    assert reqs[-1]["input"][0]["call_id"] == "c3" and json.loads(reqs[-1]["input"][0]["output"])["written"]


async def test_approved_but_invalid_write_is_still_rejected_by_code(isolate):
    bad = GOOD | {"markup_pct": -50}
    run = run_with(script_for_bid(bad))
    await run.start()
    snap = await run.resolve(approve=True)
    assert isolate == []  # nothing reached the database
    result = json.loads(run._openai.responses.requests[-1]["input"][0]["output"])
    assert result["written"] is False and any("markup_pct" in p for p in result["rejected_by_validation"])
    assert snap["proposal"]["writes"] == []


async def test_human_rejection_writes_nothing(isolate):
    run = run_with(script_for_bid(GOOD))
    await run.start()
    snap = await run.resolve(approve=False)
    assert isolate == [] and snap["proposal"]["approved"] is False


async def test_version_reused_when_definition_unchanged():
    agents = FakeAgents(latest_sha=foundry_agent.definition_hash())
    assert await foundry_agent.ensure_agent_version(NS(agents=agents)) == {"name": "bid-desk-triage", "version": "3"}
    assert agents.created == []


async def test_new_version_when_definition_changes():
    agents = FakeAgents(latest_sha="something-else")
    ref = await foundry_agent.ensure_agent_version(NS(agents=agents))
    assert ref["version"] == "4" and agents.created[0]["definition_sha"] == foundry_agent.definition_hash()


def test_tool_schemas_match_the_framework_tools():
    names = [t["name"] for t in foundry_agent.tool_schemas()]
    assert names == [t.name for t in foundry_agent.tools.READ_TOOLS + foundry_agent.tools.WRITE_TOOLS]
    d = foundry_agent.agent_definition()
    assert d.model == config.settings.chat_model and d.text.format.name == "assessment"


def test_backend_flag(monkeypatch):
    from dataclasses import replace
    monkeypatch.setattr(pipeline, "settings", replace(config.settings, agent_backend="foundry"))
    assert type(pipeline.new_run("ITB-1001")).__name__ == "FoundryRun"  # builds lazily: no Azure call here
    monkeypatch.setattr(pipeline, "settings", replace(config.settings, agent_backend="nonsense"))
    with pytest.raises(ValueError, match="BIDDESK_AGENT_BACKEND"):
        pipeline.new_run("ITB-1001")


def test_default_backend_is_the_original_path():
    assert config.Settings().agent_backend == "framework"


async def test_write_is_recorded_even_if_the_agent_follow_up_fails(isolate):
    run = run_with(script_for_bid(GOOD)[:3])  # no scripted reply after the decision: the follow-up call fails
    await run.start()
    snap = await run.resolve(approve=True)
    assert len(isolate) == 1 and len(snap["proposal"]["writes"]) == 1
    assert "follow-up failed" in snap["proposal"]["final_text"]


async def test_reuses_an_earlier_version_with_the_same_definition():
    """Rolling back to a previous definition re-pins its version instead of creating a duplicate."""
    agents = FakeAgents(latest_sha="newer-definition", older={"2": foundry_agent.definition_hash()})
    assert await foundry_agent.ensure_agent_version(NS(agents=agents)) == {"name": "bid-desk-triage", "version": "2"}
    assert agents.created == []


def test_definition_hash_ignores_in_place_changes_to_shared_tool_schemas():
    """Regression: the framework path mutated the cached FunctionTool.parameters() dict, changing the hash."""
    from biddesk import tools
    h = foundry_agent.definition_hash()
    cached = tools.READ_TOOLS[0].parameters()
    saved = copy.deepcopy(cached)
    try:
        cached["additionalProperties"] = False  # what the framework's strict-schema code does
        cached["x-mutated"] = True
        assert foundry_agent.definition_hash() == h
        assert all(t["parameters"]["additionalProperties"] is False for t in foundry_agent.tool_schemas())
    finally:
        cached.clear(); cached.update(saved)


async def test_persisted_run_saves_its_proposal_and_claims_the_decision(isolate, monkeypatch):
    """With BIDDESK_PERSIST_APPROVALS on, the proposal is stored when made and the approval is claimed
    in SQL before the write, so a second decision (another replica, a retry) can't write again."""
    import dataclasses

    from biddesk import approvals
    calls = []
    monkeypatch.setattr(pipeline, "settings", dataclasses.replace(pipeline.settings, persist_approvals=True))
    monkeypatch.setattr(approvals, "save", lambda rec, user, backend: calls.append(("save", rec["run_id"], user, backend)) or True)
    monkeypatch.setattr(approvals, "claim", lambda run_id, user, ok: calls.append(("claim", run_id, user, ok)))
    monkeypatch.setattr(approvals, "record_result", lambda run_id, result: calls.append(("result", result["writes"])))

    run = run_with(script_for_bid(GOOD))
    await run.start()
    assert calls == [("save", run.id, "tester", "foundry")]
    await run.resolve(approve=True)
    assert calls[1] == ("claim", run.id, "tester", True)
    assert calls[2][0] == "result" and calls[2][1][0]["approved_by"] == "tester"
    assert len(isolate) == 1  # the write happened once, after the claim
