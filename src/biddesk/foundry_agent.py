"""Live runs on Foundry Agent Service: the versioned prompt agent `bid-desk-triage`.

What moves to Foundry: the agent definition (model, instructions, tool schemas, output schema) is a
versioned resource in the Foundry project, and each turn is a Responses API call against that
version inside a Foundry conversation.

What stays in our code, unchanged: Foundry only *asks* for function calls. This module decides
which to execute (read tools), which to refuse (the write during research), and which to hold for a
human (the write during propose). The write still validates its arguments after approval, grounding
still checks quotes and citations, and rules.py still makes the decision.
"""
import asyncio
import hashlib
import json
import logging

from opentelemetry import trace

from . import tools
from .config import async_credential, settings
from .pipeline import Run
from .prompts import PROMPT_VERSION, RESEARCH
from .schema import Assessment

log = logging.getLogger("biddesk.foundry")
tracer = trace.get_tracer("biddesk")

READ = {t.name: t for t in tools.READ_TOOLS}
WRITE = {t.name: t for t in tools.WRITE_TOOLS}
BLOCKED = {"error": "Rejected by policy: writes are only allowed in the propose step. Continue the assessment."}
RUN_TIMEOUT_S = 120.0  # same ceiling as the framework path's max_duration_seconds


# ---------- the agent definition (versioned in Foundry) ----------

def tool_schemas() -> list[dict]:
    """Function tool schemas, derived from the same @tool definitions the framework path uses.

    Built fresh from each tool's Pydantic input model, not from FunctionTool.parameters(): that returns
    one cached dict per tool, and the framework path's request code makes it strict *in place* (adds
    additionalProperties: false). Reading the shared dict made the definition hash depend on whether a
    framework run had happened earlier in the process, which created a spurious agent version (v3).
    additionalProperties is set explicitly so both backends send the same strict shape.
    """
    out = []
    for t in tools.READ_TOOLS + tools.WRITE_TOOLS:
        params = t.input_model.model_json_schema()  # a new dict on every call
        params["additionalProperties"] = False
        out.append({"name": t.name, "description": t.description, "parameters": params})
    return out


def assessment_schema() -> dict:
    from openai.lib._pydantic import to_strict_json_schema  # the openai SDK's own Pydantic -> strict schema
    return to_strict_json_schema(Assessment)


def definition_spec() -> dict:
    """Plain-dict form of the definition: hashed to decide whether a new version is needed."""
    spec = {"model": settings.chat_model, "instructions": RESEARCH, "temperature": settings.temperature,
            "tools": tool_schemas(),
            "text_format": {"name": "assessment", "schema": assessment_schema()}}
    if settings.rai_policy:  # only when set, so existing versions keep their hash
        spec["rai_policy"] = settings.rai_policy
    return spec


def definition_hash(spec: dict | None = None) -> str:
    raw = json.dumps(spec or definition_spec(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def agent_definition():
    from azure.ai.projects.models import (
        FunctionTool, PromptAgentDefinition, PromptAgentDefinitionTextOptions, RaiConfig,
        TextResponseFormatJsonSchema,
    )
    spec = definition_spec()
    return PromptAgentDefinition(
        model=spec["model"],
        instructions=spec["instructions"],
        temperature=spec["temperature"],  # version-level: the service rejects it per call when an agent is named
        # strict=False: check_crew_capacity has an optional argument, which strict mode can't express.
        # Arguments are validated in code anyway.
        tools=[FunctionTool(name=t["name"], description=t["description"], parameters=t["parameters"], strict=False)
               for t in spec["tools"]],
        # Structured output is part of the version: every final message from this agent is an Assessment.
        text=PromptAgentDefinitionTextOptions(format=TextResponseFormatJsonSchema(
            name="assessment", schema=spec["text_format"]["schema"], strict=True)),
        # Guardrail (RAI policy) by full ARM id; the service rejects a bare name, and a policy that
        # doesn't exist fails open. None = Microsoft's default guardrail.
        rai_config=RaiConfig(rai_policy_name=spec["rai_policy"]) if spec.get("rai_policy") else None,
    )


_version_lock = asyncio.Lock()
_version_cache: dict[str, dict] = {}


async def ensure_agent_version(project) -> dict:
    """Return {"name", "version"} for the current definition, creating a new version only if it changed.

    Versions are immutable. The definition's hash is stored in the version metadata, so redeploying
    the same code reuses the version and a prompt or tool change produces exactly one new one.
    """
    from azure.core.exceptions import ResourceNotFoundError

    name, h = settings.foundry_agent_name, definition_hash()
    async with _version_lock:
        if h in _version_cache:
            return _version_cache[h]
        latest = None
        try:
            latest = (await project.agents.get(agent_name=name)).versions.latest
        except ResourceNotFoundError:
            pass
        match = latest if latest is not None and (latest.metadata or {}).get("definition_sha") == h else None
        if match is None and latest is not None:
            # Not the latest, but maybe an earlier version (a rollback to a previous definition):
            # re-pin it instead of minting a duplicate.
            async for v in project.agents.list_versions(agent_name=name):
                if (v.metadata or {}).get("definition_sha") == h:
                    match = v
                    break
        if match is not None:
            ref = {"name": match.name, "version": match.version}
        else:
            created = await project.agents.create_version(
                agent_name=name, definition=agent_definition(),
                description="Bid Desk ITB triage: research step (read tools) and calendar proposal (gated write).",
                metadata={"definition_sha": h, "prompt_version": PROMPT_VERSION, "source": "biddesk.foundry_agent"},
            )
            ref = {"name": created.name, "version": created.version}
            log.info("created agent version %s:%s (definition %s)", ref["name"], ref["version"], h)
        _version_cache[h] = ref
        return ref


# ---------- the run ----------

def _fc_output(call_id: str, output: str | dict) -> dict:
    return {"type": "function_call_output", "call_id": call_id,
            "output": output if isinstance(output, str) else json.dumps(output, default=str)}


def _parse_args(fc) -> dict:
    try:
        args = json.loads(fc.arguments or "{}")
        return args if isinstance(args, dict) else {}
    except json.JSONDecodeError:
        return {}


async def _execute(tool, args: dict) -> str:
    """Run a read tool off the event loop (SQL and search calls are blocking).
    asyncio.to_thread copies contextvars, so the tool still sees this run's RunContext."""
    try:
        return await asyncio.to_thread(tool.func, **args)
    except TypeError as e:  # wrong or missing arguments from the model: tell it, don't crash
        return json.dumps({"error": f"bad arguments for {tool.name}: {e}"})


class FoundryRun(Run):
    """Same workflow, same record format as Run; the model-facing steps go through Foundry."""

    backend = "foundry"

    def __init__(self, itb_id: str, user: str = "anonymous", *, project=None, openai_client=None):
        self._project, self._openai = project, openai_client  # injectable for tests
        super().__init__(itb_id, user=user)

    def _init_agent(self) -> None:
        self.agent_ref: dict | None = None
        self.conversation_id: str | None = None
        self._held_outputs: list[dict] = []  # outputs for read calls made in the same turn as a held write
        self._calls = 0

    async def _connect(self) -> None:
        if self.conversation_id:
            return
        if self._openai is None:
            if not settings.foundry_project_endpoint:
                raise RuntimeError("FOUNDRY_PROJECT_ENDPOINT is not set")
            from azure.ai.projects.aio import AIProjectClient
            self._credential = async_credential()
            self._project = AIProjectClient(endpoint=settings.foundry_project_endpoint, credential=self._credential)
            # base_url = <project endpoint>/openai/v1, bearer tokens for https://ai.azure.com/.default
            self._openai = self._project.get_openai_client()
        self.agent_ref = await ensure_agent_version(self._project)
        conv = await self._openai.conversations.create(metadata={"run_id": self.id, "itb_id": self.ctx.itb_id})
        self.conversation_id = conv.id
        self.record["agent"] = self.agent_ref | {"definition_sha": definition_hash()}
        self.record["conversation_id"] = conv.id

    async def start(self) -> dict:
        try:
            snap = await super().start()
        except BaseException:
            await self.close()
            raise
        if not self.pending:  # NO_BID, or no write proposed: nothing more to send
            await self.close()
        return snap

    async def close(self) -> None:
        for c in (self._openai, self._project, getattr(self, "_credential", None)):
            if c is not None and hasattr(c, "close"):
                try:
                    await c.close()
                except Exception:  # closing is best effort
                    pass

    async def _respond(self, input_items: list, *, allow_write: bool):
        """One step of the agent loop, driven by us.

        Send input to the pinned agent version, execute the read calls it asks for, return the outputs,
        repeat until it answers in text or asks for the write. Returns (final response, held writes).
        """
        ref = {"type": "agent_reference", "name": self.agent_ref["name"], "version": self.agent_ref["version"]}
        for _ in range(settings.max_agent_iterations):
            with tracer.start_as_current_span(f"invoke_agent {ref['name']}") as span:
                span.set_attributes({"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": ref["name"],
                                     "gen_ai.agent.version": str(ref["version"]),
                                     "gen_ai.conversation.id": self.conversation_id})
                resp = await self._openai.responses.create(conversation=self.conversation_id, input=input_items,
                                                           extra_body={"agent_reference": ref})
            self._add_usage(resp)
            calls = [o for o in resp.output if getattr(o, "type", None) == "function_call"]
            if not calls:
                return resp, []
            outputs, held = [], []
            for fc in calls:
                self._calls += 1
                if self._calls > settings.max_function_calls:
                    raise RuntimeError(f"agent exceeded {settings.max_function_calls} function calls")
                args = _parse_args(fc)
                with tracer.start_as_current_span(f"execute_tool {fc.name}") as span:
                    span.set_attributes({"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": fc.name,
                                         "gen_ai.tool.call.id": fc.call_id})
                    if fc.name in WRITE and allow_write:
                        held.append(fc)  # not executed: waits for a human
                        span.set_attribute("biddesk.held_for_approval", True)
                    elif fc.name in WRITE:
                        self.record["blocked_writes"].append({"tool": fc.name, "arguments": fc.arguments,
                                                              "reason": "write attempted during research; policy allows writes only in the propose step"})
                        self.ctx.events.append({"type": "blocked_write", "name": fc.name, "args": fc.arguments})
                        outputs.append(_fc_output(fc.call_id, BLOCKED))
                        span.set_attribute("biddesk.blocked", True)
                    elif fc.name in READ:
                        outputs.append(_fc_output(fc.call_id, await _execute(READ[fc.name], args)))
                    else:
                        outputs.append(_fc_output(fc.call_id, {"error": f"unknown tool {fc.name}"}))
            if held:
                self._held_outputs = outputs
                return resp, held
            input_items = outputs
        raise RuntimeError(f"agent did not finish within {settings.max_agent_iterations} iterations")

    def _add_usage(self, resp) -> None:
        u = getattr(resp, "usage", None)
        if u is None:
            return
        cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", None) or 0
        for k, v in (("input_token_count", u.input_tokens), ("output_token_count", u.output_tokens),
                     ("cache_read_input_token_count", cached)):
            self.usage[k] = self.usage.get(k, 0) + int(v or 0)

    async def _research(self) -> Assessment:
        await self._connect()
        user_msg = [{"type": "message", "role": "user", "content": f"Assess invitation {self.ctx.itb_id}."}]
        async with asyncio.timeout(RUN_TIMEOUT_S):
            resp, _ = await self._respond(user_msg, allow_write=False)
        return Assessment.model_validate_json(resp.output_text)

    async def _propose(self, prompt: str) -> dict:
        msg = [{"type": "message", "role": "user", "content": prompt}]
        async with asyncio.timeout(RUN_TIMEOUT_S):
            resp, held = await self._respond(msg, allow_write=True)
        self.pending = held
        return {"requested": [{"tool": fc.name, "arguments": _parse_args(fc)} for fc in held],
                "agent_text": resp.output_text}

    async def _resolve_pending(self, approve: bool) -> str:
        """The human decided. Our code runs (or skips) the write, then reports the result to the agent."""
        outputs = list(self._held_outputs)
        for fc in self.pending:
            if approve:
                # tool.func validates the arguments before inserting: an approval is not input validation.
                result = await _execute(WRITE[fc.name], _parse_args(fc))
            else:
                result = json.dumps({"written": False, "rejected_by": f"human reviewer {self.ctx.user}"})
                self.ctx.events.append({"type": "tool", "name": fc.name, "args": _parse_args(fc),
                                        "status": "rejected", "ms": 0, "result": json.loads(result)})
            outputs.append(_fc_output(fc.call_id, result))
        self._held_outputs = []
        try:
            # Close the loop in the conversation so its history and the server-side trace are complete.
            # Best effort: the write (or rejection) already happened in our code and is recorded either way.
            # A human can take longer than the service keeps a pending call open; that must not lose the record.
            async with asyncio.timeout(RUN_TIMEOUT_S):
                resp, _ = await self._respond(outputs, allow_write=False)
            return resp.output_text
        except Exception as e:
            log.warning("follow-up to the agent after approval failed: %s", e)
            return f"(agent follow-up failed: {type(e).__name__}; the decision and any write are recorded)"
        finally:
            await self.close()
