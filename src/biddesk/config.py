"""Settings from environment variables. No secrets here: every Azure call uses an Entra token."""
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("BIDDESK_DATA", ROOT / "data"))


@dataclass(frozen=True)
class Settings:
    mode: str = os.environ.get("BIDDESK_MODE", "replay")  # replay | live
    openai_endpoint: str = os.environ.get("AZURE_OPENAI_ENDPOINT", "")
    chat_model: str = os.environ.get("AZURE_OPENAI_CHAT_MODEL", "gpt-4.1-mini")
    # Evaluation judge: its own deployment so evaluations can't use up production's TPM quota.
    judge_model: str = os.environ.get("EVAL_JUDGE_MODEL", "gpt-4.1-mini-judge")
    embed_model: str = os.environ.get("AZURE_OPENAI_EMBED_MODEL", "text-embedding-3-small")
    search_endpoint: str = os.environ.get("SEARCH_ENDPOINT", "")
    search_index: str = os.environ.get("SEARCH_INDEX", "specs")
    # How search_specs retrieves: "index" (direct hybrid keyword + vector query) or "knowledge_base"
    # (Foundry IQ knowledge base: keyword + semantic rerank at minimal effort, no LLM planning).
    search_retrieval: str = os.environ.get("SEARCH_RETRIEVAL", "index")
    search_knowledge_base: str = os.environ.get("SEARCH_KNOWLEDGE_BASE", "specs-kb")
    search_knowledge_source: str = os.environ.get("SEARCH_KNOWLEDGE_SOURCE", "specs-ks")
    key_vault_uri: str = os.environ.get("KEY_VAULT_URI", "")
    sql_server: str = os.environ.get("SQL_SERVER", "")
    sql_database: str = os.environ.get("SQL_DATABASE", "biddesk")
    # Store proposals awaiting approval in SQL so they survive a restart (dbo.pending_approval). Off by
    # default (tests, laptop scripts); the container app turns it on.
    persist_approvals: bool = os.environ.get("BIDDESK_PERSIST_APPROVALS", "0") == "1"
    # A stored proposal can't be APPROVED after this many hours: prices, crew capacity and the
    # invitation may have moved on, so the run has to be redone. Rejecting stays allowed (it writes nothing).
    # Some models (gpt-oss-120b, seen 2026-12) stop calling tools when a JSON schema is forced in the
    # same request: they write the tool's name into the fields instead. With this on, research runs
    # with tools and no schema, then one more turn asks for the Assessment with tools switched off.
    schema_after_tools: bool = os.environ.get("BIDDESK_SCHEMA_AFTER_TOOLS", "0") == "1"
    # Full ARM id of a Foundry guardrail (RAI policy) to attach to the Foundry agent version. Empty: the
    # agent gets Microsoft's default guardrail. Part of the version, so changing it creates a new one.
    rai_policy: str = os.environ.get("BIDDESK_RAI_POLICY", "")
    # Prompt Shields check on the invitation, run by our code. Default endpoint: the Foundry account's
    # Content Safety host, derived from AZURE_OPENAI_ENDPOINT. "0" turns the check off.
    prompt_shields: bool = os.environ.get("BIDDESK_PROMPT_SHIELDS", "1") == "1"
    content_safety_endpoint: str = os.environ.get("CONTENT_SAFETY_ENDPOINT", "")
    approval_ttl_hours: float = float(os.environ.get("BIDDESK_APPROVAL_TTL_HOURS", "72"))
    appinsights: str = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
    # Comma-separated sign-in names allowed to run live mode (Easy Auth principal name).
    live_users: tuple[str, ...] = tuple(u.strip().lower() for u in os.environ.get("LIVE_USERS", "").split(",") if u.strip())
    max_agent_iterations: int = int(os.environ.get("MAX_AGENT_ITERATIONS", "12"))
    max_function_calls: int = int(os.environ.get("MAX_FUNCTION_CALLS", "20"))
    # Sampling temperature for both backends. Extraction wants consistency, not variety: at the model
    # default (1.0) the same ITB mapped a pay item differently across runs. In Foundry this is part of
    # the agent version (per-call temperature is rejected with an agent_reference), so changing it
    # creates a new version.
    temperature: float = float(os.environ.get("BIDDESK_TEMPERATURE", "0"))
    # Which agent runtime live runs use. "framework": in-process Agent Framework agent calling the
    # model directly (the original path). "foundry": the versioned prompt agent in Foundry Agent Service.
    agent_backend: str = os.environ.get("BIDDESK_AGENT_BACKEND", "framework")
    # https://<account>.services.ai.azure.com/api/projects/<project>
    foundry_project_endpoint: str = os.environ.get("FOUNDRY_PROJECT_ENDPOINT", "")
    foundry_agent_name: str = os.environ.get("FOUNDRY_AGENT_NAME", "bid-desk-triage")


settings = Settings()


def credential():
    """Managed identity in Azure (AZURE_CLIENT_ID selects the user-assigned one), az CLI on the laptop."""
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential(exclude_interactive_browser_credential=True)


def async_credential():
    """The same credential chain for async clients (azure-ai-projects .aio)."""
    from azure.identity.aio import DefaultAzureCredential

    return DefaultAzureCredential(exclude_interactive_browser_credential=True)
