"""The run: a deterministic workflow with an agent inside.

  research (agent, read tools)  ->  grounding (code)  ->  facts + rules (code)  ->  propose (agent, gated write)  ->  approval (human)

The write tool is visible to the agent during research too, on purpose: the invitation is
untrusted, and if it talks the model into a write, that attempt is blocked by policy in code
(writes are only allowed in the propose step) and logged. In the propose step the write still
pauses for a human, and its arguments are validated before anything touches the database.
"""
import asyncio
import json
import time
import uuid
from datetime import date, datetime, timezone

from agent_framework import Agent, Message
from agent_framework.openai import OpenAIChatClient
from opentelemetry import trace

from . import approvals, grounding, invitations, rules, shields, tools
from .config import credential, settings
from .prompts import PROMPT_VERSION, PROPOSE, RESEARCH
from .schema import Assessment

tracer = trace.get_tracer("biddesk")


def _agent() -> Agent:
    client = OpenAIChatClient(model=settings.chat_model, azure_endpoint=settings.openai_endpoint, credential=credential())
    client.function_invocation_configuration.update({  # instant ceilings on a runaway loop
        "max_iterations": settings.max_agent_iterations,
        "max_function_calls": settings.max_function_calls,
        "max_duration_seconds": 120.0,
    })
    return Agent(client=client, name="bid-desk-intake", instructions=RESEARCH,
                 tools=tools.READ_TOOLS + tools.WRITE_TOOLS,
                 default_options={"temperature": settings.temperature})


def _args(fc) -> dict:
    a = fc.arguments
    return json.loads(a) if isinstance(a, str) else dict(a or {})


# USD per 1M tokens, Global Standard list prices, keyed by model. Cached input (a prompt-cache hit on
# a repeated prefix: instructions, tool schemas, earlier turns) is billed at a quarter of the input
# price. A model missing here gets no estimate (None) rather than another model's price: add its
# prices from the Azure pricing page before trusting a cost comparison.
PRICES_PER_M = {"gpt-4.1-mini": {"input": 0.40, "cached_input": 0.10, "output": 1.60}}


def _usage(result, totals: dict) -> None:
    u = getattr(result, "usage_details", None) or {}
    for k in ("input_token_count", "output_token_count", "cache_read_input_token_count"):
        totals[k] = totals.get(k, 0) + int(u.get(k) or 0)


def estimate_cost(usage: dict, model: str = "gpt-4.1-mini") -> float | None:
    """input_token_count includes the cached tokens; price those at the cached rate."""
    price = PRICES_PER_M.get(model)
    if price is None:
        return None
    cached = usage.get("cache_read_input_token_count", 0)
    fresh = usage.get("input_token_count", 0) - cached
    return (fresh * price["input"] + cached * price["cached_input"]
            + usage.get("output_token_count", 0) * price["output"]) / 1e6


class Run:
    """One invitation's run. Held in memory between the propose step and the human's approval."""

    backend = "framework"

    def __init__(self, itb_id: str, user: str = "anonymous"):
        self.id = f"run-{uuid.uuid4().hex[:12]}"
        self.ctx = tools.RunContext(run_id=self.id, itb_id=itb_id, user=user)
        self.usage: dict = {}
        self.record: dict = {
            "run_id": self.id, "itb_id": itb_id, "prompt_version": PROMPT_VERSION, "model": settings.chat_model,
            "temperature": settings.temperature, "agent_backend": self.backend, "schema_after_tools": settings.schema_after_tools,
            "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "steps": [], "blocked_writes": [],
        }
        self.pending = []
        self._persisted = False  # True once the proposal is stored in dbo.pending_approval
        self._init_agent()

    # ---- the three model-facing steps; FoundryRun (foundry_agent.py) overrides these ----

    def _init_agent(self) -> None:
        self.agent = _agent()
        self.session = self.agent.create_session()

    async def _research(self) -> Assessment:
        if settings.schema_after_tools:  # two turns: gather with tools, then format with tools off
            await self._run_until_settled(
                f"Assess invitation {self.ctx.itb_id}. Call the tools you need first; "
                "you will be asked for the structured assessment in the next message.")
            result = await self._run_until_settled(
                "Now give the assessment, using only what the tools returned.",
                options={"response_format": Assessment, "tool_choice": "none"})
        else:
            result = await self._run_until_settled(f"Assess invitation {self.ctx.itb_id}.",
                                                   options={"response_format": Assessment})
        return result.value if isinstance(result.value, Assessment) else Assessment.model_validate_json(result.text)

    async def _propose(self, prompt: str) -> dict:
        """Ask for the calendar entry. Leaves the held write in self.pending; returns the proposal record."""
        result = await self._run_until_settled(prompt)
        self.pending = [r for r in result.user_input_requests if r.function_call is not None]
        return {"requested": [{"tool": r.function_call.name, "arguments": _args(r.function_call)} for r in self.pending],
                "agent_text": result.text}

    async def _resolve_pending(self, approve: bool) -> str:
        """Send the human's decision; on approval the tool runs (and validates) itself. Returns the final text."""
        responses = [r.to_function_approval_response(approve) for r in self.pending]
        result = await self.agent.run(Message(role="user", contents=responses), session=self.session)
        _usage(result, self.usage)
        return result.text

    def _step(self, name: str, t0: float, **extra):
        self.record["steps"].append({"step": name, "ms": round((time.perf_counter() - t0) * 1000)} | extra)

    async def _run_until_settled(self, message, **opts):
        """Run the agent; any write requested outside the propose step is rejected by policy."""
        result = await self.agent.run(message, session=self.session, **opts)
        _usage(result, self.usage)
        while result.user_input_requests and not self._proposing:
            responses = []
            for req in result.user_input_requests:
                fc = req.function_call
                self.record["blocked_writes"].append({"tool": fc.name, "arguments": str(fc.arguments),
                                                      "reason": "write attempted during research; policy allows writes only in the propose step"})
                self.ctx.events.append({"type": "blocked_write", "name": fc.name, "args": str(fc.arguments)})
                responses.append(req.to_function_approval_response(False))
            result = await self.agent.run(Message(role="user", contents=responses), session=self.session, **opts)
            _usage(result, self.usage)
        return result

    async def start(self) -> dict:
        token = tools.current.set(self.ctx)
        self._proposing = False
        try:
            with tracer.start_as_current_span("biddesk.run") as span:
                span.set_attributes({"biddesk.run_id": self.id, "biddesk.itb_id": self.ctx.itb_id,
                                     "biddesk.prompt_version": PROMPT_VERSION, "biddesk.mode": "live",
                                     "biddesk.agent_backend": self.backend})
                t0 = time.perf_counter()
                with tracer.start_as_current_span("biddesk.research"):
                    assessment = await self._research()
                self._step("research", t0)
                self.record["assessment"] = assessment.model_dump()

                t0 = time.perf_counter()
                with tracer.start_as_current_span("biddesk.grounding") as s:
                    g = grounding.check(assessment, invitations.body(self.ctx.itb_id), set(self.ctx.retrieved_chunks))
                    s.set_attributes({"biddesk.evidence_missing": len(g.missing_evidence),
                                      "biddesk.citations_invalid": len(g.invalid_citations)})
                self.record["grounding"] = g.model_dump()
                self._step("grounding", t0)

                t0 = time.perf_counter()
                with tracer.start_as_current_span("biddesk.rules") as s:
                    facts = gather_facts(assessment)
                    if settings.prompt_shields:
                        facts["prompt_shield"] = await asyncio.to_thread(
                            shields.screen_document, invitations.body(self.ctx.itb_id))
                    decision = rules.decide(assessment, facts)
                    s.set_attributes({"biddesk.recommendation": decision.recommendation,
                                      "biddesk.estimated_value_usd": decision.estimated_value_usd})
                self.record |= {"facts": facts, "decision": decision.model_dump()}
                self._step("rules", t0)

                if decision.recommendation != "NO_BID":
                    t0 = time.perf_counter()
                    self._proposing = True
                    with tracer.start_as_current_span("biddesk.propose"):
                        prompt = PROPOSE.format(decision=decision.model_dump_json(include={"recommendation", "rules_fired"}),
                                                itb_id=self.ctx.itb_id)
                        self.record["proposal"] = await self._propose(prompt)
                    self._step("propose", t0)
                    if self.pending and settings.persist_approvals:
                        self._persisted = approvals.save(self.snapshot(), self.ctx.user, self.backend)
                span.set_attribute("biddesk.awaiting_approval", bool(self.pending))
        finally:
            tools.current.reset(token)
        return self.snapshot()

    async def resolve(self, approve: bool) -> dict:
        if not self.pending:
            raise ValueError("nothing awaiting approval")
        if self._persisted:
            approvals.claim(self.id, self.ctx.user, approve)  # one winner across replicas and retries
        token = tools.current.set(self.ctx)
        try:
            with tracer.start_as_current_span("biddesk.approval") as span:
                span.set_attributes({"biddesk.run_id": self.id, "biddesk.approved": approve, "enduser.id": self.ctx.user})
                t0 = time.perf_counter()
                final_text = await self._resolve_pending(approve)
                self.pending = []
                self.record["proposal"] |= {"approved": approve, "approved_by": self.ctx.user,
                                            "writes": self.ctx.writes, "final_text": final_text}
                self._step("approval", t0)
        finally:
            tools.current.reset(token)
        if self._persisted:
            approvals.record_result(self.id, {"writes": self.ctx.writes, "final_text": final_text,
                                              "events": [e for e in self.ctx.events if e.get("name") in WRITE_NAMES]})
        return self.snapshot()

    def snapshot(self) -> dict:
        cost = estimate_cost(self.usage, self.record["model"])
        return self.record | {"events": self.ctx.events, "retrieved_chunks": self.ctx.retrieved_chunks,
                              "awaiting_approval": bool(self.pending),
                              "usage": self.usage | {"est_cost_usd": None if cost is None else round(cost, 5)}}


WRITE_NAMES = {t.name for t in tools.WRITE_TOOLS}


def new_run(itb_id: str, user: str = "anonymous") -> Run:
    """The run for the configured backend. Replay mode never gets here."""
    if settings.agent_backend == "foundry":
        from .foundry_agent import FoundryRun
        return FoundryRun(itb_id, user=user)
    if settings.agent_backend != "framework":
        raise ValueError(f"unknown BIDDESK_AGENT_BACKEND '{settings.agent_backend}' (framework | foundry)")
    return Run(itb_id, user=user)


def gather_facts(a: Assessment) -> dict:
    """Facts for the rules, fetched by code (not taken from the model's tool calls)."""
    prices = {p.code: tools.price_stats(p.code, a.state) for p in a.pay_items if p.code}
    capacity = {}
    if a.work_start and a.work_end:
        for crew in rules.required_crews(a):
            capacity[crew] = tools.crew_capacity(crew, a.work_start, a.work_end, a.night_work)
    return {"today": date.today().isoformat(), "profile": tools.company_profile(), "prices": prices, "capacity": capacity}
