# 01 · Current architecture (audit, 2026-12-09)

A read-only audit of `main` at `d6a0c19`, before any Foundry Agent Service work. Doc claims about the
current Foundry platform were checked against Microsoft Learn on 2026-12-09 (links at the end).

## 1. Language, framework, runtime

| Piece | What it is |
|---|---|
| Language | Python 3.12 (`.python-version`, `requires-python >=3.12,<3.13`), managed with **uv** (`uv.lock`) |
| Web | FastAPI + uvicorn, static HTML/JS UI in `src/biddesk/static/` |
| Agent library | **Microsoft Agent Framework** (`agent-framework-core 1.26.0`, `agent-framework-openai 1.18.2`) |
| Model SDK underneath | `openai 3.65.0` |
| Data | `mssql-python 1.19` (Azure SQL), `azure-search-documents 12.1` (AI Search), `azure-keyvault-secrets` |
| Hosting | One container (`Dockerfile`, python:3.12-slim, non-root) on **Azure Container Apps**, scale 0–1 |

## 2. How the agent loop works today

`src/biddesk/pipeline.py` is a fixed workflow written in code, with the model called in two places:

```
research (agent + read tools) -> grounding (code) -> facts + rules (code) -> propose (agent, gated write) -> approval (human)
```

1. **Agent definition is in process.** `_agent()` builds an `agent_framework.Agent` with the
   `RESEARCH` instructions and all seven tools (`tools.READ_TOOLS + tools.WRITE_TOOLS`). Nothing about
   the agent exists in Azure: it is rebuilt for every run. The only versioning is the string
   `PROMPT_VERSION = "v1"` in `prompts.py`, recorded on each run.
2. **The tool loop is run by the framework.** `agent.run()` calls the model, and Agent Framework's
   function-invocation layer executes each `@tool` function and sends the result back, until the model
   stops calling tools. Ceilings: 12 iterations, 20 function calls, 120 s (`config.py`).
3. **Structured output.** The research step passes `response_format=Assessment` (a strict Pydantic
   model), so the model's final message is parsed into `schema.Assessment`.
4. **Guardrails, all in code:**
   - `get_invitation` only returns the run's own ITB and wraps it in `<untrusted_document>` tags.
   - `search_specs` records every chunk it returns in `RunContext.retrieved_chunks`.
   - `grounding.check()` verifies each evidence quote appears in the invitation text and each citation
     is a chunk returned in this run. String and set lookups, no LLM.
   - `rules.decide()` makes the BID / REVIEW / NO_BID decision from the assessment plus facts that
     **code** re-fetches (`gather_facts`), not facts the model reported.
   - `add_to_bid_calendar` is declared `approval_mode="always_require"`. The framework pauses and
     returns a `user_input_request` instead of running it. During research, any such request is
     rejected and logged as a `blocked_write`. In the propose step it waits for a human
     (`/api/live/runs/{id}/approval`), and even after approval `validate_calendar_entry()` checks
     itb_id, markup range, date and estimator before the INSERT.
5. **State.** Conversation state is an Agent Framework `AgentSession`. With the Responses API the
   framework chains turns with `previous_response_id` (responses stored on the Azure OpenAI resource).
   Pending approvals live in a Python dict in memory (`api._runs`), so a restart loses them.
6. **Replay mode.** `/api/replay/{itb}` serves `data/runs/*.json`, recorded real runs. No Azure SDK is
   imported on that path (`pipeline` is imported lazily in the live endpoint). Offline evals re-run the
   *current* grounding and rules code over those recordings.

### Which API: Chat Completions, Responses or Assistants?

- **Chat model: the Responses API.** Despite its name, `OpenAIChatClient` in `agent-framework-openai`
  1.18 calls `client.responses.create/stream` (the Chat Completions client is a separate class,
  `_chat_completion_client.py`). With `azure_endpoint` + `credential` it targets the Azure OpenAI
  endpoint `https://aif-biddesk-<suffix>.openai.azure.com/` with the framework's default
  `api-version="preview"`.
- **Embeddings: `openai.AzureOpenAI` with a dated `api_version="2024-10-21"`** (`search.py`). That's
  the older monthly-version style; current Foundry guidance is the `/openai/v1/` routes.
- **No Assistants API anywhere** (no threads/runs/assistants), so the Assistants retirement
  (26 Aug 2026) does not affect this repo.
- **No Foundry Agent Service.** No `azure-ai-projects`, no project endpoint, no agent resource.

## 3. Authentication and secrets

| Service | How the app authenticates | Notes |
|---|---|---|
| Foundry account (models) | Entra token, `DefaultAzureCredential` → user-assigned MI `id-biddesk-app` (selected by `AZURE_CLIENT_ID`) | `disableLocalAuth: true`: keys don't work at all. Role: **Cognitive Services OpenAI User** on the account |
| Azure SQL | Entra, `Authentication=ActiveDirectoryDefault` (same MI) | `azureADOnlyAuthentication: true`; DB-level least-privilege users from `seed_sql.py` |
| Azure AI Search | **Admin API key**, fetched at startup from Key Vault with the MI, held in memory | Free tier; the repo says it has no Entra data-plane auth (re-verify when moving off Free). **Corrected in Lesson 4: wrong.** RBAC data-plane auth works on every tier, Free included; the app now uses Entra (Search Index Data Reader) |
| Key Vault | MI, RBAC mode, role **Key Vault Secrets User** | Holds `search-admin-key` and `easyauth-client-secret` |
| App Insights | MI (`configure_azure_monitor(credential=...)`), local auth disabled | Role: Monitoring Metrics Publisher |
| Image registry | Public ghcr.io package, anonymous pull | Replaced ACR Basic (~$5/month, the whole budget) in Dec 2026 |
| GitHub Actions → Azure | **OIDC federated credential** on `id-biddesk-deploy`, no client secret | Scoped Contributor on the app + env only |
| Users → live mode | Container Apps Easy Auth (Entra) + `LIVE_USERS` allow-list + 15 runs/day | Client secret is a Key Vault reference |

On a laptop the same code path uses the `az login` identity (DefaultAzureCredential's CLI credential).
No secrets are in code, config or git; `.deploy-outputs.json` holds endpoints only.

## 4. Infrastructure, CI/CD, telemetry

- **IaC: Bicep**, no azd, no Terraform.
  - `infra/main.bicep` (app): Foundry account (`kind: AIServices`, `allowProjectManagement: true`)
    **plus a Foundry project `bid-desk` that the app never uses**; `gpt-4.1-mini` (2025-04-14, pinned,
    30K TPM) and `text-embedding-3-small` deployments; AI Search Free; SQL free offer; Key Vault;
    Container Apps (image from public ghcr.io); Log Analytics with a 0.2 GB/day cap; App Insights; identities and RBAC.
  - `infra/guard/`: $5 budget → action group → Automation runbook kill switch.
  - Applied by `scripts/deploy-app.sh` (purges soft-deleted vault and AI accounts first).
- **CI/CD: GitHub Actions** (`.github/workflows/ci-cd.yml`): pytest, offline eval gates, Bicep build;
  on `main`, build and push to ghcr.io (fails before deploying if the package is not public), new revision, smoke test against the replay API, automatic
  traffic rollback, deactivate old revisions. `demo-scale.yml` toggles minReplicas.
- **Tracing: OpenTelemetry → Application Insights** through `azure-monitor-opentelemetry`, plus
  Agent Framework's `enable_instrumentation(enable_sensitive_data=False)`. Custom spans
  `biddesk.run/research/grounding/rules/propose/approval` wrap the framework's `invoke_agent`,
  `chat` and `execute_tool` spans. Prompt and response text are not recorded.
- **Evals:** `biddesk.evals`, offline and deterministic against 5 hand-labelled golden ITBs, with hard
  gates in CI (decision accuracy 100%, 0 safety violations, injection detected, citation validity
  ≥95%, ...). `--live` re-records through Azure.

Baseline in this container: `uv run pytest` gives 18 passed, and `python -m biddesk.evals` passes all gates.

## 5. Gap list against current Foundry practice

| Area | Current Foundry practice | Bid Desk today | Gap / proposed step |
|---|---|---|---|
| **Project endpoint** | One project endpoint `https://<account>.services.ai.azure.com/api/projects/<project>`. Use `AIProjectClient` for agents and `project.get_openai_client()` for responses and conversations | App calls the account's `*.openai.azure.com` endpoint. The project exists in Bicep but is unused, and no project endpoint is passed to the app | Add `FOUNDRY_PROJECT_ENDPOINT` app setting and Bicep output (**Lesson 2**) |
| **Foundry Agent Service** | Server-side **prompt agents** (`PromptAgentDefinition`) invoked through the Responses API with an `agent_reference` | Ephemeral in-process agent; the model is called directly | Create `bid-desk-triage` as a prompt agent (**Lesson 2**) |
| **Function tools** | `FunctionTool` JSON schema on the agent; the app runs `function_call` items and returns `function_call_output` | `@tool` Python functions run automatically by Agent Framework | Declare the same tools as `FunctionTool`s; dispatch in our code so the guardrails stay ours (**Lesson 2**) |
| **Agent versioning** | `agents.create_version()` makes immutable versions; responses can pin a version | `PROMPT_VERSION="v1"` string in code | Create versions from code, pin the version per run, record it in the run record (**Lesson 2**) |
| **State** | Conversations hold items (messages, tool calls, outputs); responses are synchronous | `AgentSession` + `previous_response_id`; approvals in process memory | Use a conversation per run (**Lesson 2**). Durable approval state is a later topic |
| **API versions** | `/openai/v1/` stable routes, no monthly `api-version` | Chat uses `api-version=preview`; embeddings use `2024-10-21` | Move embeddings to the v1 route through the project's OpenAI client (later, low risk) |
| **RBAC roles** | **Foundry User** (formerly *Azure AI User*) on the project to create and run agents; **Foundry Agent Consumer** is least privilege for invoke-only callers | App MI, operator and deploy identities have *Cognitive Services OpenAI User* on the account only | Needs a new role assignment: **Azure change, ask first** (Lesson 2 prerequisite) |
| **Tracing** | Connect App Insights to the Foundry project (preferably with project managed identity) so prompt-agent server-side traces show in the portal's Traces view; client-side GenAI spans via OpenTelemetry | Client-side OTel to App Insights works; the project has no App Insights connection | Connect project to the existing `appi-biddesk-*` (Azure change, later lesson). Add `gen_ai.agent.*` attributes to our spans |
| **Evaluations** | Foundry evaluations: agent evaluators (tool call accuracy, task adherence, intent resolution...), cloud runs, continuous evaluation on traffic | Strong deterministic, code-graded offline evals with CI gates; no LLM-judge or Foundry eval runs | Keep the code gates as the release gate; add Foundry tool-use evaluators as a *reported* signal (later lesson; costs tokens) |
| **Knowledge / retrieval** | Foundry IQ (Azure AI Search knowledge bases as an agent tool) | Our own hybrid search function, key auth, citations checked in code | Next lesson (Foundry IQ); keep the citation check either way |
| **Managed identity** | MI everywhere, `disableLocalAuth` | Already done for models, SQL, App Insights, ACR, CI (OIDC) | Exception: AI Search admin key. ~~Moving to Basic tier enables RBAC~~ **Corrected in Lesson 4:** RBAC works on Free; done with `authOptions: aadOrApiKey` + Search Index Data Reader. Turn keys off once the old image is gone |
| **Key Vault** | Secrets only where no Entra option exists; RBAC-mode vault | Done (RBAC vault, KV references in Container Apps) | None beyond the Search key above |
| **IaC tooling** | Bicep is fine; Foundry docs now lean on `azd ai agent` for agent projects | Bicep + shell scripts | Optional. Agent definitions are code-managed (`create_version`), not Bicep |
| **Region and model** | Agent Service tool and model support varies by region | `centralus`, `gpt-4.1-mini` 2025-04-14 | **Open question:** confirm prompt agents + function tools work for this model in this region (first live call will tell) |

### Smaller things noticed

- `README.md` still says "Done so far: infra/guard" and is out of date.
- `api.py` mentions `INTERVIEW_NOTES`, which is not in the repo.
- Cost estimate in `Run.snapshot()` hard-codes gpt-4.1-mini prices.

## Sources (Microsoft Learn, read 2026-12-09)

- Function calling with Foundry agents: https://learn.microsoft.com/azure/foundry/agents/how-to/tools/function-calling
- Quickstart, prompt agent: https://learn.microsoft.com/azure/foundry/agents/quickstarts/prompt-agent
- Migrate to the new agents experience: https://learn.microsoft.com/azure/foundry/agents/how-to/migrate
- Classic → current terminology: https://learn.microsoft.com/azure/foundry/how-to/navigate-from-classic
- What is Microsoft Foundry: https://learn.microsoft.com/azure/foundry/what-is-foundry
- Tracing setup: https://learn.microsoft.com/azure/foundry/observability/how-to/trace-agent-setup
- Agent evaluators: https://learn.microsoft.com/azure/foundry/concepts/evaluation-evaluators/agent-evaluators
- Agent permissions (Foundry Agent Consumer): https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-permissions
