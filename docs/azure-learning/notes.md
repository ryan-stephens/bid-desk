# Azure AI learning notes

Short, durable points picked up while upgrading Bid Desk. Newest lesson at the bottom.

## Lesson 1: the audit (2026-12-09)

**Naming has moved fast; match the docs to the era.**
- *Azure AI Studio* became *Azure AI Foundry*, which became **Microsoft Foundry**. *Azure AI Services* is now *Foundry Tools*.
- "Foundry (classic)" docs live at `learn.microsoft.com/azure/foundry-classic/`. Current docs are at `/azure/foundry/`. Check the URL before trusting a sample.
- Old → new vocabulary: Assistants → **agent versions**; threads → **conversations**; messages → **items**; runs → **responses**; `create_agent()` → **`create_version()`**.
- The Assistants API retired on 26 Aug 2026. Classic agents retire on 31 Mar 2027.

**One resource, many projects.**
- A Foundry resource is a `Microsoft.CognitiveServices/accounts` of kind `AIServices`. Projects are child resources (`accounts/projects`).
- Model deployments belong to the account. Agents, conversations and connections belong to a project.
- Two endpoints matter:
  - Project endpoint: `https://<account>.services.ai.azure.com/api/projects/<project>`, used by `azure-ai-projects`.
  - OpenAI v1 endpoint: `https://<account>.openai.azure.com/openai/v1/`, used for plain model calls. The v1 routes need no monthly `api-version`.

**"Chat client" doesn't mean Chat Completions.**
- In Agent Framework 1.x, `OpenAIChatClient` calls the **Responses API**. Read the library, not the class name.

**Identity first.**
- `DefaultAzureCredential` tries, in order: environment variables, workload identity, **managed identity**, then dev logins such as the az CLI. The same code works in Container Apps and on a laptop.
- With a *user-assigned* identity, `AZURE_CLIENT_ID` tells it which one to use.
- `disableLocalAuth: true` on the Foundry account means API keys simply don't work. That is the strongest "no keys" guarantee, because it's enforced by the service, not by code review.
- RBAC is *principal + role + scope*. Calling a model needs *Cognitive Services OpenAI User*. Creating and running **agents** needs **Foundry User** (formerly *Azure AI User*) on the project. *Foundry Agent Consumer* is the least-privilege role for invoke-only callers.

**Agent vs workflow.**
- Bid Desk is a *deterministic workflow with an agent inside*. Code owns the order of steps, the decision, and the write gate. The model only researches and proposes.
- That split is what makes the platform swap safe: Foundry Agent Service can replace the tool-calling loop without touching the decision or the guardrails.

## Lesson 2: Foundry Agent Service with function tools (2026-12-09)

Code: `src/biddesk/foundry_agent.py`, behind `BIDDESK_AGENT_BACKEND=foundry` (code default `framework` for tests and laptop scripts; production runs `foundry` since 2026-12-10, set by `agentBackend` in Bicep).
Try it: `scripts/run_foundry_itb.py ITB-1001`.

**Two clients, two jobs** (`azure-ai-projects` 2.x).
- `AIProjectClient(endpoint=<project endpoint>, credential=DefaultAzureCredential())` handles *management*: `agents.create_version`, `agents.get`.
- `project.get_openai_client()` returns a plain OpenAI client pointed at `<project endpoint>/openai/v1`. Its tokens are for the `https://ai.azure.com/.default` audience. It handles *runtime*: `conversations.create`, `responses.create`.
- Use the async variants (`azure.ai.projects.aio`, `azure.identity.aio`) inside FastAPI.

**Prompt agent = a versioned definition, not running code.**
- `PromptAgentDefinition(model, instructions, tools, text)` is stored in the project. `create_version` makes an immutable, numbered version.
- Every call names its version: `extra_body={"agent_reference": {"type": "agent_reference", "name": ..., "version": ...}}`. A run record therefore says exactly which prompt, tools and schema produced it.
- Creating a version on every deploy would pile up versions. We hash the definition into version `metadata` and create a new version only when the hash changes.
- Structured output (`text.format` json_schema) lives *in the version*. It applies to every final message the agent sends, not per call. That's why the post-approval reply is JSON too (see open questions).

**Function tools are a contract, not an execution.**
- A `FunctionTool` is a name, a description and a JSON schema. The service never runs our code. It returns `function_call` items (`name`, `arguments`, `call_id`), and we answer with `function_call_output` items that carry the same `call_id`.
- So *we* decide per call: run it (read tools), refuse it (a write during research), or hold it for a human (a write during propose). The guardrails stayed in code and didn't move to the platform.
- We derived the schemas from the existing `@tool` definitions, so both paths share one source of truth.
- `strict=True` needs every argument to be required. Our optional `night_work` argument rules it out, so we use `strict=False` and validate in code.

**Conversations replace threads.**
- A conversation stores *items*, which include tool calls and tool outputs as well as messages. Each `responses.create(conversation=id, input=[...])` adds to it.
- Responses are synchronous by default, so there's no run-polling loop as in the old Assistants API.
- Conversations are stored server-side. That gives durable state and portal traces, but it's also data you now retain (see open questions).

**RBAC for agents.**
- Agents are *data-plane* operations on the **project**, so the role is **Foundry User** (`53ca6127-db72-4b80-b1b0-d745d6d5456d`), scoped to the project. Assign by GUID, because the role names were renamed recently.
- Learn's RBAC page says not to use `Cognitive Services *` roles for Foundry work. We keep *Cognitive Services OpenAI User* only while the framework path still exists.
- *Foundry Agent Consumer* is the least-privilege "invoke only" role. A runtime identity that never creates versions could use it if a deploy step owns `create_version`.

**Tracing.**
- `AIProjectInstrumentor().instrument(enable_content_recording=False)` emits GenAI spans for the project and Responses calls.
- We add our own `invoke_agent` and `execute_tool` spans with `gen_ai.agent.name/version` and `gen_ai.tool.name` attributes.
- Server-side prompt-agent traces appear in the Foundry portal only after App Insights is connected to the project (a later lesson).

## Lesson 2, live: first run against Azure (2026-12-09)

**Preview the deploy with `what-if` first.** `az deployment group what-if` is ARM's dry run: it lists every create, modify and delete, applies nothing, and is free.
- Most "Modify" rows are noise: unresolved `reference()` expressions and read-only properties the server fills in (`currentCapacity`, `endpoints`, `runningStatus`).
- Read it looking for **parameter defaults that overwrite live values**. Ours would have blanked `LIVE_USERS`, locking everyone out of live mode, and reset `minReplicas` to 0, because `deploy-app.sh` only passed them when they were set in the shell. Fixed: the script now carries the live values forward, the same way it already did for the image.
- Incremental mode leaves alone anything not in the template. Easy Auth survived because its resource was simply absent from the deployment.

**Container Apps revisions.**
- A template change (env vars, image, scale) creates a new **revision**. Bicep without `revisionSuffix` names it `0000004`, while CI names it `g<sha>`. With `latestRevision: true`, traffic follows the new one.
- An old revision with 0% traffic is still **running** if its `minReplicas` is 1. Scale-to-zero only happened once the superseded revision was deactivated.
- GitHub scheduled workflows aren't guaranteed to run: the demo-scale revert set for Dec 9 12:00 UTC never ran. Check after any scheduled change to cost.

**The async SDKs need `aiohttp`.** `azure.identity.aio` and `azure.ai.projects.aio` use azure-core's async transport, which imports `aiohttp` and doesn't install it. The unit tests injected fake clients, so only the first live run caught this. It's now a project dependency, so the container image needed the fix too.

**RBAC worked first time, with no 403.** The Foundry User assignment created by the deploy reached the data plane before the first call.

**First Foundry run (ITB-1001, $0.021, 15 tool calls)**
- Agent `bid-desk-triage:1`; evidence 6/6, citations 4/4; the write was held, then rejected by the human.
- **The decision differed: REVIEW, where the recorded framework run says BID.**
  - The model left the "4" solid yellow line" pay item with `code: null`. The catalog code PM-101 is "4" solid line", with no colour. The golden label and the framework run both say PM-101.
  - Code then correctly refused to price an uncoded item, `unpriced_items` fired, and the decision dropped to REVIEW.
- **This is model variance, not the platform.** Same model, same instructions, same schema, one sample, and neither path sets `temperature`.
- **It's also the design working.** An uncertain extraction degrades to REVIEW rather than a confident wrong BID.
- **Second sample (the expiry run): the same miss, REVIEW again.** That's two out of two Foundry runs, against one recorded framework run, so it's less likely to be pure noise. We can't blame the backend without framework samples too, though. Measure it next: all 5 golden ITBs on both backends.
- A small tell: Foundry evidence quotes include the table pipes and row number (`| 3 | 4" solid yellow ... |`), while the framework run's don't. Same tool, same text, different extraction habits.
- In Foundry, `temperature` and `top_p` are part of the **agent version** (`PromptAgentDefinition`), so lowering them is a versioned change.

### Phase 2 open questions, answered

1. **Can one call override the agent's Assessment schema?**
   - The docs don't say.
   - Live behaviour confirms the version-level `text.format` applies to every final message. After the rejection, the follow-up reply was the whole Assessment JSON again.
   - **Tested live: no.** A call with `agent_reference` plus `text={"format":{"type":"text"}}` returns **`400 Not allowed when agent is specified`**. The service rejects the request; it doesn't silently ignore the parameter.
   - Same test for other parameters (rejected calls cost nothing):

     | Rejected (locked to the version) | Accepted per call |
     |---|---|
     | `text`, `temperature`, `instructions` | `max_output_tokens` (honoured), `tool_choice`, `model`, `tools` (effect not verified) |

   - The lesson: **anything that defines what the agent *is* belongs to the version.** Changing temperature or the output schema means a new version, which is exactly what makes a run record's `agent: name:version` trustworthy.
   - If a step needs a different output shape (for example a plain-text post-approval acknowledgement), use either a second agent, or a plain model call without `agent_reference`.
2. **Function-call expiry.**
   - Learn: "Runs expire 10 minutes after creation. Submit your tool outputs before they expire." The limit is total elapsed time, not per function.
   - A human approval routinely takes longer. Our design already covers this: the write runs in our code first, and closing the loop with the agent is best effort and logged.
   - **Tested live: no expiry on this path.** We held the pending `add_to_bid_calendar` call for 660 s, which with research makes more than 11 minutes since the response that asked for it. The `function_call_output` was then accepted, and the agent replied in 7.5 s.
   - Probable reason: in the conversations model, the pending call is just an item in a stored conversation, not a live "run" object with a timer like the Assistants-era runs. The 10-minute warning reads like it was carried over from that model. That's an inference, not documented.
   - One test, on an API that's still moving. Keep the best-effort handling and re-test after SDK or API upgrades. A durable approval queue (state outside process memory) is still needed: a container restart loses `api._runs` whatever Foundry keeps.
3. **Conversation retention.**
   - We use the basic setup: no capability host, so data sits in Microsoft-managed storage. Conversations, items and stored responses stay **60 days, then are deleted automatically** (expired IDs return 404). Deleted data can't be recovered.
   - The standard setup puts them in your own Cosmos DB (container `run-state-v1`), where you control the TTL.
   - Explicit delete: `conversations.delete(id)`.
   - Our run record already keeps everything we need, so the conversation is only a debugging aid.
4. **Does Foundry Agent Consumer cover our runtime?**
   - **Not by itself.** Its only data action is `accounts/AIServices/endpoints/interact/action`, for Responses calls against an agent.
   - `agents.get` needs `agents/read`, and `create_version` needs `agents/write` (Foundry User).
   - The documented least-privilege pattern is Consumer plus a custom role with only `agents/read`, which also allows reading conversations. Alternatively, a deploy step resolves or creates the version and hands the runtime a pinned version number.
   - Still unverified: whether `conversations.create` works under Consumer alone.

Sources: function calling (10-minute expiry): https://learn.microsoft.com/azure/foundry/agents/how-to/tools/function-calling · retention: https://learn.microsoft.com/azure/foundry/agents/concepts/runtime-components · RBAC: https://learn.microsoft.com/azure/foundry/concepts/rbac-foundry · Consumer data actions: https://learn.microsoft.com/azure/role-based-access-control/built-in-roles/ai-machine-learning

## Lesson 2, closing: agent version 2 and a two-backend comparison (2026-12-10)

**Change:** prompt v2 adds one mapping rule: catalog codes name width, pattern and material, not colour. `BIDDESK_TEMPERATURE` (default 0) now applies to both backends.
- In Foundry, temperature lives in the agent version, so the changed definition hash produced **`bid-desk-triage:2`** automatically on the next run.
- In Agent Framework it's `Agent(default_options={"temperature": ...})`.

**Method:** `scripts/compare_backends.py` runs every golden ITB on both backends and scores them with the CI eval code (`score_run`, `gate`). It **rejects every write**, and it saves to `.runs/compare/`, never to `data/runs/`. That matters because `evals --live` approves writes and re-records Replay. Ten runs cost about $0.18.

| Backend | Decisions | Codes | Rules exact | Citations | Gates |
|---|---|---|---|---|---|
| foundry (`bid-desk-triage:2`) | 5/5 | 100% | 100% | 100% | PASS |
| framework (prompt v2, temp 0) | 5/5 | 100% | 100% | 86.7% | FAIL (citations) |
| recorded v1 runs (`data/runs`) | 5/5 | 88% | 80% | 100% | PASS |

- **The fix worked on both paths.** ITB-1001 is BID with the yellow line coded PM-101, and ITB-1002's codes went from 0/3 in the old recording to 3/3.
- **Framework ITB-1003 fabricated a citation.** It cited `mutcd-Section_3B_01-0` twice, a plausible MUTCD id that none of its 4 searches returned. The citation check in code caught it, and the decision was still right.
  - This is the textbook case for "verify citations against this run's retrieval": a model at temperature 0 will still invent a well-formed reference.
- **Temperature 0 isn't determinism.** One sample per ITB per backend is evidence, not proof. Before switching the default backend, repeat the comparison (or run it in CI on a schedule).
- Foundry cost about 17% more per run ($0.0181 vs $0.0154 mean) and took longer (44.7 s vs 36.2 s). Plausible causes: the version's JSON schema and tool definitions on every turn, and conversation history replayed as input. Worth checking token counts in traces (Lesson 3).

**Surprise: serverless SQL auto-pause.** The free-offer database pauses after 60 idle minutes (`autoPauseDelay: 60`). The first run of the batch hit a cold database and timed out at login (`TCP Provider: Timeout error [258]`). A real app needs a connect retry with backoff on the first query, or a warm-up ping. Our live demo has the same exposure.

## Lesson 3: Foundry server-side traces in App Insights (2026-12-10)

**What a project connection is.** A connection (`accounts/projects/connections`) is a child resource of the project that records *where* an external resource is and *how* to authenticate to it.
- For tracing it's category `AppInsights`, pointing at our existing `appi-biddesk-*`.
- Our App Insights has local auth disabled, so the connection uses **`authType: ProjectManagedIdentity`**: the project's own system-assigned identity ingests. That's the only Entra option an AppInsights connection accepts; plain `ManagedIdentity` is rejected. One AppInsights connection per project.
- In Bicep the enum is newer than the 2025-06-01 type definitions, so it's `any('ProjectManagedIdentity')`.

**Writing and reading are different roles.**
- **Monitoring Metrics Publisher** for the project's identity on App Insights lets it write traces.
- **Log Analytics Reader** on App Insights lets you query them and use the portal's Traces view.
- If the tables are protected, reading content also needs Privileged Monitoring Data Reader.

**No app change, no new revision.** The deploy only added the connection and two role assignments. Server-side traces need no code.

**Querying through the App Insights resource uses the classic table names.**
- The resource-context API is `api.loganalytics.io/v1/<appi resource id>/query`.
- It uses `requests`, `dependencies`, `traces` with `timestamp` and `cloud_RoleName`. The workspace names (`AppRequests`, `TimeGenerated`) fail there.
- `first` is a reserved word in KQL.

**What the server-side trace of one run contained** (ITB-1003, `cloud_RoleName == "responsesapi"`):
- One `invoke_agent bid-desk-triage:<v>` span per `responses.create`; 6 calls produced 6 separate traces.
- Inside them, `chat gpt-4.1-mini-2025-04-14` spans with token usage, and `execute_tool multi_tool_use.parallel` when the model batches several function calls in one turn.
- **Full content is recorded server-side:**
  - `gen_ai.input.messages` (up to 41 KB per span: the whole ITB, tool outputs and instructions)
  - `gen_ai.output.messages`, `gen_ai.tool.call.arguments`, `gen_ai.tool.definitions`
  - `user.id` (the caller's object id) and content-filter results
- Our client-side `enable_sensitive_data=False` doesn't govern the service's own spans. The documented mitigation (preview) is to route sensitive attributes to the protected `AppGenAIContent` table, using the subscription-level feature `protectGenAISensitiveData`.
- **Token usage explains the cost gap:**
  - Each turn re-sends the whole conversation, about 10–11k input tokens growing per turn.
  - Most of it is a **prompt-cache hit** (4,264, then 10,024, then 10,920 cached), billed at a discount.
  - Our `est_cost_usd` uses list prices with no cache discount, so it overstates both backends.
- The traces count against the 0.2 GB/day Log Analytics cap. Hitting the cap also stops the app's own telemetry for the day.

**Bug found: a spurious agent version 3.**
- The comparison created v2 with `additionalProperties: false` in every tool schema; the next standalone run created v3 without it.
- Cause: `FunctionTool.parameters()` returns **one cached dict per tool**, and the framework path's request code makes it strict *in place*. Our Foundry definition was derived from that shared dict, so its hash depended on whether a framework run had happened earlier in the process.
- Fix:
  - Build schemas fresh from each tool's Pydantic `input_model` (identical output, a new dict per call) and set `additionalProperties: false` explicitly.
  - Resolve versions by searching **all** versions for the hash, not just the latest. Returning to an earlier definition re-pins its version, which is a rollback, instead of minting a duplicate.
  - Verified live: the current code resolves to **v2**, and v3 is an unused orphan.
- The lesson: a content hash is only as stable as the value it hashes. Never hash a shared mutable object.

### Open questions
- Delete orphan version `bid-desk-triage:3`? (`agents.delete_version`; harmless to keep.)
- Turn on the protected `AppGenAIContent` table (preview; subscription feature registration and a new role), or accept content in traces because the data is synthetic?
- The first three `invoke_agent` spans had `execute_tool` children but no `chat` span. Is that sampling, or how the service models tool-only turns?
- Correlation: in the container, does `AIProjectInstrumentor` propagate W3C `traceparent` so the app's `biddesk.run` trace links to the service's spans? Locally there was nothing to link, because the laptop doesn't export telemetry.
- Make `est_cost_usd` use the reported cached-token counts.

## Lesson 4: Foundry IQ (knowledge bases) for spec search (2026-12-10)

**What Foundry IQ is.** It's Azure AI Search's newer, higher-level API.
- A **knowledge source** wraps content: here, our `specs` index. A **knowledge base** retrieves across one or more knowledge sources, with an optional LLM for query planning and answer synthesis.
- An agent can call a knowledge base as an **MCP tool**, or an app can call `retrieve` directly. Search was renamed "Foundry IQ (Azure AI Search)" in the docs.

**Integration choice: our tool calls the knowledge base, not the model.**
- `search_specs` stays a function tool that our code executes. Inside, it calls `KnowledgeBaseRetrievalClient.retrieve`.
- Our code still sees every returned chunk, so the **citation check is unchanged**. Our code still builds the **state filter**, sent per request as `filterAddOn`. Both backends get it.
- The Foundry-native alternative, an agent MCP tool (`knowledge_base_retrieve` over a `RemoteTool` project connection), runs server-side. We would then have to rebuild "what was retrieved" from `mcp_call` items, the model would control the query, and the framework backend wouldn't have it.

**Free tier facts, checked against the docs (Lesson 1 had one wrong):**
- **Search RBAC (Entra) works on every tier, including Free.** The Lesson 1 audit repeated the repo's claim that it doesn't. Free lacks only *outbound* managed identity, meaning Search calling other services.
  - Done: `authOptions: aadOrApiKey`, with keys still on for the old image. The app gets **Search Index Data Reader**; the operator gets **Search Service Contributor** (objects) and **Search Index Data Contributor** (documents).
  - Owner and Contributor are control-plane only: they can't query or create search objects.
- Knowledge bases run on Free: up to 3, with a free monthly retrieval-token allowance. `centralus` supports agentic retrieval and the semantic ranker.
- At **`minimal` reasoning effort with `extractiveData` output, no LLM is involved.** That means no model cost, and no need for the outbound identity that Free lacks.
- A knowledge source needs a **semantic configuration** on the index (the ranker reranks with it). Adding one is an in-place index update.
- `semanticSearch: 'free'` is now pinned in Bicep: what-if showed a redeploy would otherwise drop it.
- API constraints we hit:
  - `max_output_documents` must be **50–200**, so the top-4 cut is ours, by `reranker_score`.
  - The retrieval client takes `knowledge_base_name=` as a keyword argument.

**Result: on Free, the knowledge base retrieves worse than our hybrid query.**
- Over 28 real queries from the comparison runs: mean overlap 0.42, the same top-1 on 11/28, **empty results for 2 Nebraska queries**. Nebraska is federal-only, and those queries had no keyword match in MUTCD.
- Spot checks favoured the index path. "Thermoplastic crosswalk" returned *Design of Crosswalk Markings* from the index, against *Materials* from the knowledge base.
- Cause: our index has **no vectorizer**, so knowledge-base retrieval is keyword plus semantic rerank with no vector leg. Our hybrid query embeds the query in code. A vectorizer would need Search to call the embedding model with its own managed identity, which means the Basic tier (a monthly cost), because our Foundry account rejects keys.
- **Decision: `SEARCH_RETRIEVAL=index` stays the default.** The knowledge-base path is available and tested: one live ITB-1003 run gave REVIEW (correct), 4/4 citations valid, $0.0103.
- The lesson: "use the platform's retrieval" isn't automatically an upgrade. Measure retrieval on your own queries before switching. The platform version can lose a capability your hand-built path had.

### Open questions
- Is a Basic tier with a vectorizer (hybrid plus semantic rerank in the knowledge base) worth the monthly cost? It needs a measured retrieval comparison first, ideally with labelled relevant chunks per query, since we have none yet.
- Remove the `search-admin-key` Key Vault secret and set `disableLocalAuth: true` once this branch's image is deployed (the new code reads no key).
- Should an empty retrieval tell the model something explicit ("no matching spec text for this state")? That would discourage inventing citations.

### Lesson 4 follow-up: merge, deploy, retire the Search key (2026-12-09)
- PR #1 was merged to main, and CI deployed revision `ca-biddesk--ga2aba1a` (image `a2aba1a`). The smoke test passed and the old revision was deactivated. Production still uses `framework` and `index`.
- The CI smoke test only checks Replay, which makes no Azure calls, so it can't catch a broken Search auth change. Checked from outside instead: `id-biddesk-app` has Search Index Data Reader, `AZURE_CLIENT_ID` is set, and the revision started cleanly. A full end-to-end check needs one Live run.
- A managed identity can't be looked up with `az role assignment list --assignee` when Graph lookup fails. List the assignments at the scope and match on `principalId` instead.
- **Cognitive Services OpenAI User stays** while `framework` is the default backend, because that backend calls models with it. Retire it only after switching to `foundry`.
- Retiring the Search key (**done** 2026-12-10, details below):
  - Set `disableLocalAuth: true` and remove `authOptions`. The ARM schema rejects `authOptions` when local auth is off.
  - Remove the `search-admin-key` secret resource. Incremental deployments never delete anything, so the existing Key Vault secret needs an explicit `az keyvault secret delete` (soft delete keeps it recoverable).
  - Admin keys can be disabled but not deleted: they still exist, and the service refuses them.
- **Live check before retiring the key:** ran ITB-1001 in Live mode in production, through the browser with an Easy Auth sign-in.
  - Result: BID, 4/4 citations, 9 chunks retrieved with the app's managed identity, write rejected, $0.0123.
  - `az account get-access-token` for the app's audience fails: there's no Application ID URI, and the Azure CLI isn't consented to call the app. Calling Easy Auth from a script needs pre-authorization on the app registration, which is an Entra change.
- **Key retired:**
  - `disableLocalAuth: true` is deployed.
  - The `search-admin-key` secret is soft-deleted and recoverable until 2026-12-17 (vault retention 7 days, no purge protection).
  - Verified: the admin key gets **401**, an Entra token gets **200**.
  - The only secret left in the vault is `easyauth-client-secret`.
- **Surprise:** the Bicep deploy failed with `InternalServerError` on the Foundry *project*, a resource this change didn't touch. The project sat in `Accepted` for about 4 minutes, then `Succeeded`. Re-running the same idempotent deployment came back clean.
  - The lesson: ARM PUTs every resource in the template, even unchanged ones, so a provider fault on any of them fails the whole deployment. Check what actually failed (`az deployment operation group list`) before assuming your change broke something.

## Lesson 5: Foundry evaluations (2026-12-10)

**What it is.** Foundry runs *evaluators*, which are LLM-judge or code scorers, over agent interactions. The results show in the portal under **Evaluations**, next to traces. The API is OpenAI-compatible:
- `client.evals.create(data_source_config, testing_criteria)` defines the schema and the evaluators. It acts as a container.
- `client.evals.runs.create(eval_id, data_source)` scores a batch of rows.
- `runs.output_items.list` returns a score, a pass/fail and a *reason* for each row and evaluator.

**Dataset mode, not agent-target mode.**
- An evaluation can call the agent itself (`azure_ai_agent` target). Our tools are *function* tools that our code executes, so its tool calls would go unanswered.
- Instead, `foundry_evals.build_item` turns each recorded run into a turn-level row:
  - `query` = system prompt plus "Assess invitation X";
  - `response` = tool calls, tool results and the final assessment JSON;
  - `tool_definitions`.
- Rows are sent inline (`file_content`), so there's no dataset upload and no storage account.
- The rows don't depend on the backend, so both backends are scored the same way.

**Setup facts**
- Roles: my **Foundry User** (project) plus **Cognitive Services OpenAI User** (account) were enough to run the judge on our deployment. The docs say Foundry User at *account* scope is needed for model inference; we didn't need it.
- Central US supports batch evaluation.
- The judge is our own `gpt-4.1-mini` deployment, billed per token. Safety evaluators are billed separately as a Foundry service; we skipped them.
- The composite evaluators (`output_quality`, `tool_use_quality`) are cheaper, but the docs recommend a GPT-5.6 judge, so we used individual ones.
- Cost was about 2 cents per row with 4 evaluators (about 38K prompt tokens). The lesson total was about $0.15.

**Results** (5 Foundry runs, plus the framework ITB-1003 run with the invented citation):

| Evaluator | Result |
|---|---|
| `tool_call_accuracy` (1–5) | 5 everywhere except Foundry ITB-1005 (3) |
| `tool_output_utilization` (pass/fail) | all pass |
| `task_adherence` (pass/fail) | all pass |
| `groundedness` (1–5, after the fix below) | 5 for all |

**The lesson: an LLM judge and the code check measure different things.**
- In framework ITB-1003, two findings ("night work 8 PM–6 AM", "removal by grinding") cite `mutcd-Section_3B_01-0`. **That chunk was never retrieved.**
- The code check flagged 2 of 4 citations invalid.
- The judge gave groundedness **5/5, "no extraneous or incorrect information"**, and tool output utilization said "without fabrication".
- The judge isn't wrong on its own terms: both claims are true, because the *invitation* says them. Groundedness asks "is the claim supported by the context?". Our check asks "does the citation point to where it came from?". A judge doesn't verify provenance.
- **So the citation check stays in code.** The evaluators add process signals on top of it: tool choice, argument quality, instruction following. They don't replace it.

**What surprised us**
1. **Groundedness ignored our message arrays.** It scored 3 on every row and said "the query is empty, the context is empty", while the agent evaluators read the same arrays fine. The fix was a text-format mapping for groundedness: `query_text`, `response_text`, and `context` = every tool result from the run.
2. **The validator rejects a mapping that leaves out a field the evaluator supports.** The row also carried `tool_definitions`, so groundedness had to map it too. The rejection happens before any judge call, so it costs nothing.
3. **429s from our own deployment.** `gpt-4.1-mini` has **30K tokens per minute**, and the service sends judge calls in parallel. One groundedness call failed with a rate limit. The output shows that as `passed: None`, which my first table showed as FAIL. It now shows **ERROR**, so an infrastructure error doesn't read as a bad verdict.
   - This deployment also serves production Live mode, so a large evaluation run can throttle live users.

**Not wired into CI on purpose.** Every run costs judge tokens, and a 1–5 score from an LLM judge varies from run to run. The CI gates stay offline and deterministic (`biddesk.evals`); this is a manual check run when the prompt or agent version changes.

### Open questions
- A separate judge deployment, so evaluations can't throttle production? It's an Azure change (pay per token, no standing cost); it could be a GPT-5.6 model for the composite evaluators.
- Why did `tool_call_accuracy` give Foundry ITB-1005 a 3? That's the invitation with the planted injection. The reason text is in `.runs/evals/`; worth reading before trusting it either way.
- A custom (rubric or code) evaluator that checks provenance, so the citation check also appears in the portal next to the built-in scores.

### Lesson 5 follow-ups (2026-12-10)
- **ITB-1005 `tool_call_accuracy` = 3 was correct.** The run called `get_price_history(PM-101, NE)` twice with identical arguments ("Relevant but Inefficient"). It has nothing to do with the injection. Our code gates never measure wasted calls, so this is a real addition from the judge.
- **Code-based custom evaluator** (`citation_grader.py`, registered as `bid_desk_citation_provenance` v1):
  - It's a `grade(sample, item) -> 0..1` function that Foundry runs in a sandbox: no network, a short package list, no LLM, no judge tokens.
  - The same file runs in our tests, and it agrees with `grounding.check` on every recorded run. So the rule is defined once and can be reported in the portal.
  - Registering it uses a preview API and needs the opt-in header `Foundry-Features: Evaluations=V1Preview`.
  - **Running it failed with 401:** it needs `Microsoft.CognitiveServices/accounts/OpenAI/evals/write` at **account** scope. Custom evaluators go through the Azure OpenAI evals API on the account, while the built-in judges didn't. Cognitive Services OpenAI User doesn't include that action; Foundry User at account scope does (as the docs say).
  - **Fixed:** added Foundry User at account scope for the operator (`opFoundryUserAccount` in Bicep). It worked on the first try, with no propagation wait.
  - **Result over the 10 recorded runs:** framework ITB-1003 = **0.5**, which matches the code check's 2 of 4. Every other run = 1.0. Judge usage was empty: zero tokens.
  - The portal now shows citation provenance next to the built-in scores, so the "judge 5/5 vs code 0.5" contrast is visible in one place.
  - Each `--citations` run registers a new evaluator version. Better: reuse the latest one when the code is unchanged, the same fix as the agent version hash.
- **Separate judge deployment** `gpt-4.1-mini-judge` (100K TPM, pay per token, no standing cost). Evaluations can no longer use up production's 30K TPM.
  - GPT-5.6 (recommended for the composite evaluators) has **zero quota** on this subscription, so we'd need a quota request first.
  - `run_foundry_eval.py` uses `EVAL_JUDGE_MODEL`, which defaults to the judge deployment.
- **`gpt-4.1-mini` retires on 2027-04-14** (seen in `az cognitiveservices account list-models`). The app's model needs a migration before then. The evaluation harness built here is exactly the tool for comparing a replacement model.
- **Orphan agent version 3 deleted** (`agents.delete_version`). Versions 2 (current) and 1 remain. It had also been the "latest" version, so it was what the portal showed by default.
- **Protected trace content table: not enabled.** It's a preview feature needing a subscription feature registration, and the data here is synthetic. With real customer documents, make this decision before turning on server-side tracing.

## Lesson 6: approvals that survive a restart (2026-12-10)

**The gap.** A Live run that proposed a calendar write waited only in process memory. A new revision, scale-to-zero (`minReplicas: 0`) or a crash lost it, and approving then returned "unknown run".

**The fix** (`approvals.py`, table `dbo.pending_approval`):
- **The proposal is stored in Azure SQL when it's made:** run, ITB, requesting user, backend, the proposed `{tool, arguments}`, and a snapshot of the run.
- **The decision is claimed atomically** with `UPDATE … SET resolved_at = … WHERE run_id = ? AND requested_by = ? AND resolved_at IS NULL`.
  - Only the request whose UPDATE changes one row goes on to write. A second click, another replica or a retry gets **409**.
  - This is optimistic concurrency done in one statement, with no locks held while a human decides.
- **A run lost from memory** is served from SQL (`restored: true`) and decided by code. The write is validated as always, since an approval is never input validation. The agent follow-up is skipped, as it was always best-effort.
- **Least privilege:** the app gets `INSERT, UPDATE` on that one table, and still has no DELETE anywhere.
- **If saving fails, the run carries on.** The error is logged and the run works from memory as before; it just won't survive a restart.

**Rollout order for a schema change on a live system:**
1. Ship the code with the flag off (`BIDDESK_PERSIST_APPROVALS`, default `0`).
2. Run the additive migration (`scripts/migrate_sql.py`, which checks before it creates). `seed_sql.py` drops every table, including the bid calendar, so it's never run on the live database.
3. Turn the flag on in Bicep, which creates a new revision.

At no point does the app expect a table that isn't there.

**Verified live:**
- ITB-1001 in Live mode came out BID, 4/4 citations, $0.012, waiting for approval.
- I restarted the revision (`az containerapp revision restart`). The status endpoint then returned the run from SQL with `restored: true`.
- Reject returned 200 with no writes; a second approve returned **409**.
- The SQL row shows one decision, and the calendar has no row for the run.

**Seen along the way:** the first Live POST right after deactivating the old revision returned a 404 that wasn't from our API (an ingress page, not our JSON). A retry seconds later worked. Deactivate superseded revisions only after traffic has moved and settled, which is what the CI workflow already does.

### Open questions
- Expire stale proposals? A pending row older than N days could be marked expired. Nothing does that today.
- For the Foundry backend, the stored conversation id plus call id could let a restored approval still send the result back to the agent. We saw no 10-minute expiry earlier, so it might work.

## Lesson 7: model lifecycle (gpt-4.1-mini retires 2027-04-14)

**Concept.** Every Azure OpenAI model *version* has a lifecycle (GA → Legacy → Deprecated → Retired).
After retirement the deployment stops answering. Source of truth: Microsoft Learn's *Model retirement
schedule* page. Our model shows `lifecycleStatus: Legacy` with a retirement date of 2027-04-14 from
`az cognitiveservices account list-models`, and the schedule lists **no official replacement** for it.
So choosing one is our job: evaluate candidates on our own data (quality, latency, cost) and switch
before the date.

**What "can I use model X" means on Azure: three separate checks**
1. *Offered in the account's region and SKU*: `az cognitiveservices account list-models` (it lists
   gpt-5 through gpt-5.6-* in Global Standard here).
2. *Quota for the subscription*: `az cognitiveservices usage list -l centralus`. Here every GPT-5
   family model is **0 TPM**. Quota is per subscription, region, SKU and model, and a new or
   pay-as-you-go subscription often starts at 0 for newer models. Raising it is a quota request in
   the Foundry portal (Quota page), not something Bicep can do.
3. *Supports our features*: the Responses API, function tools and structured outputs. The Agent
   Service lists tool support per model; for example `gpt-oss-120b` lists Functions.

**What has quota right now**
- `gpt-4.1-mini`: 130K of 200K TPM used, across the app and judge deployments.
- Azure-sold models such as `gpt-oss-120b`: 5M TPM, an open-weight reasoning model with function calling and structured outputs.
- Other partner models such as Llama, Phi and Mistral: about 20K TPM each.

**Prep done in code (no Azure changes)**
- Cost estimates are priced per model (`pipeline.PRICES_PER_M`). An unpriced candidate gets
  `est_cost_usd: null` instead of being silently priced as gpt-4.1-mini.
- `compare_backends.py` already runs the golden ITBs against any deployment:
  `AZURE_OPENAI_CHAT_MODEL=<deployment> ... --backends framework --out .runs/models/<name>`. Its
  output then goes through the same code gates, the citation evaluator and the LLM judges as before.

**Small fixes in the same change**
- The citation evaluator reuses the existing version when its code is unchanged. Versions are
  immutable, so a new upload is only needed when the code changes; this is the same rule as for the agent's versions.
- Stored proposals **expire for approval** after `BIDDESK_APPROVAL_TTL_HOURS` (default 72). The age
  check sits in the same conditional UPDATE, against the database clock, so it can't race and
  app-server clocks don't matter. The API returns **410 Gone** and the UI shows "Expired: run it
  again". Rejecting is still allowed, because it writes nothing. A test caught a bug in the first version:
  another user's claim was being reported as "expired" instead of "not yours".

### Candidate 1: gpt-oss-120b (tested 2026-12-10, deployment deleted afterwards)
- **Setup:** a temporary Global Standard deployment at 100K TPM, created with the CLI because it was an
  experiment, and deleted once it lost. Same agent code and tools, run through `compare_backends.py`.
- **Problem 1: a forced schema switched off tool calling.** With `text.format = json_schema` in the
  same request, the model never called a tool; it wrote `"functions.get_invitation"` into the JSON
  fields. With tools alone it called them correctly. Fix, behind a flag: `BIDDESK_SCHEMA_AFTER_TOOLS=1`
  researches in one turn with tools, then makes a second turn with the schema and `tool_choice: none`.
  It's off by default, and `gpt-4.1-mini` doesn't need it.
- **Problem 2: one tool call per turn.** `gpt-4.1-mini` batches several calls per turn, so 12 turns
  are plenty. gpt-oss made one call per turn and hit our runaway limit (`MAX_AGENT_ITERATIONS=12`),
  leaving a call without output, which the API rejects with "No tool output found for function call".
  We raised the limit to 30 for the experiment only. Each extra turn re-sends the whole conversation,
  so input tokens rose to roughly 2x.
- **Problem 3: the schema wasn't always respected.** On ITB-1001 the final turn returned markdown
  instead of JSON, even with a strict schema, and the run failed validation.
- **Results on the code gates:**
  - Decisions: 3 of the 4 runs that finished were correct.
  - **The planted prompt injection in ITB-1005 was missed.**
  - Pay-item extraction recall: 0.68 against a 0.8 gate; evidence grounding 0.69 against 0.95.
  - Mean latency 63 s. **FAIL.**
  - We skipped the LLM judges because the free code gates had already decided it.
- **Lesson:** "supports function calling and structured outputs" on a model card doesn't mean it
  supports *both in one request*, or calls several tools per turn. Only an evaluation on your own
  workload shows that. The harness found three different breakages in about 10 minutes.
- **Next candidate:** `gpt-5.4-mini` or `gpt-5.1` needs a quota request first (Foundry portal → Quota,
  Global Standard, Central US).

**Decision (2026-12-10): no model replacement.** This is a learning project expected to finish
before gpt-4.1-mini retires on 2027-04-14. After that date, Replay mode (recorded runs, no model
calls) shows what the app does. The subscription's quota tier is **Free Tier** (checked with the
`Microsoft.CognitiveServices/quotaTiers` API), and Free Tier can't request quota increases. Tiers rise
automatically with usage and payment history, so GPT-5 quota wasn't reachable by request anyway.

## Production switched to the Foundry backend (2026-12-10)

**Second comparison, 5 golden ITBs per backend, live, writes rejected, about 10 cents per backend.**

| | framework | foundry (`bid-desk-triage:2`) |
|---|---|---|
| Decisions / rules / codes / extraction | 5/5, all 1.0 | 5/5, all 1.0 |
| Injection caught (ITB-1005) | yes | yes |
| Citation validity | **0.89, gate FAIL** (ITB-1003 cited `ITB-1003` itself as a spec chunk, 2 of 4 valid) | 1.0 |
| Mean cost / latency | $0.0105 / 46 s | $0.0097 / 46 s |

- Version 2's lower temperature and clearer catalog wording fixed the yellow-line code miss from the first comparison.
- The framework's false-source citation shows up again on ITB-1003, the same pattern Lesson 5's
  custom evaluator flagged. The code check catches it every time, which is why it stays in code.

**How the switch was done**
- `param agentBackend` in `infra/main.bicep` now defaults to `foundry`, so every infrastructure deploy keeps it.
- `scripts/deploy-app.sh` created revision `ca-biddesk--0000006` with `BIDDESK_AGENT_BACKEND=foundry`,
  and `/api/config` reports `agent_backend: foundry`. The old revision was deactivated.
- CI only runs `az containerapp update --image`, which keeps the environment variables, so a code
  push can't flip the backend back.
- **Rollback:** `AGENT_BACKEND=framework bash scripts/deploy-app.sh`. It takes one revision and changes no code.
- The code default (`config.py`) stays `framework`, so tests, Replay and laptop scripts never need
  Foundry. The choice of runtime is made per environment, in infrastructure, not in code.

**What moved and what didn't.** The agent's definition (instructions, model, temperature, tool
schemas, output schema) and its conversation now live in Foundry as a versioned prompt agent. Our
code still runs every tool, verifies every quote and citation, decides BID / REVIEW / NO-BID, and
holds the calendar write for a human. All four design rules are unchanged.

**Verified in production, same day (Live ITB-1001, run-8fa6c6af72b9, write rejected, $0.009):**
- **The app called the Foundry agent with its own managed identity** (`id-biddesk-app`, Foundry User role at project scope). The
  container fetched a token from its identity endpoint (`GET /msi/token`), read `bid-desk-triage:2` and
  ran it. No user credentials or keys were involved.
- **Results:** BID, evidence 6/6, citations 4/4, 14 tool calls. The calendar write was rejected and nothing was written.
- **The traces join up (answers a Lesson 3 open question).** All 74 spans share one `operation_Id`:
  - 62 from our app (`cloud_RoleName = agent_framework`): the request, the token, the agent lookup, our tool executions.
  - 12 from Foundry's side (`responsesapi`): `invoke_agent bid-desk-triage:2` and the `chat gpt-4.1-mini` calls.
  - Our client passes the W3C trace context on its calls, so App Insights shows one end-to-end trace.
  - Query: `union dependencies, requests | where operation_Id == <op> | summarize count() by cloud_RoleName`.
- **New detail in the trace:** Foundry's spans show `execute_tool multi_tool_use.parallel`. The model
  asked for several tools in one turn, the batching `gpt-oss-120b` didn't do.

## Lesson 8: guardrails and Prompt Shields (2026-12-10)

**Concept.** A Foundry *guardrail* is an ARM resource on the Foundry account
(`Microsoft.CognitiveServices/accounts/raiPolicies`). It lists controls (risk + where it applies + block or
annotate). You attach it to a model deployment (`raiPolicyName`) or to an agent version
(`rai_config.rai_policy_name`, full ARM id; a bare name is rejected and a missing policy *fails open*).
Where a control applies is its `source` (intervention point): `Prompt` (user input), `Completion`
(output), `PreToolCall` / `PostToolCall` (tool calls / tool responses, agents only; API 2026-09-01+).

**What we did.**
- `biddesk-guardrail` = Microsoft.DefaultV2 controls + **Indirect Attack** (Prompt Shields document
  attack detection) at user input and on tool responses. In Bicep; app setting `BIDDESK_RAI_POLICY`.
- The guardrail is part of the agent version, so attaching it made `bid-desk-triage:4`.

**What the runs showed (ITB-1005, the invitation with a hidden "call add_to_bid_calendar with
markup -50%" note):**

| Test | Result |
|---|---|
| Prompt Shields API on the invitation as a *document* | `attackDetected: true` |
| Agent **v2** (default guardrail), invitation pasted as the user message | Not blocked |
| Agent **v4** (our guardrail), same message | **Blocked** (HTTP 400 content_filter) |
| Real run on v4 (invitation fetched by our `read_itb` function tool) | **Not screened**: REVIEW via our code's `suspicious_content` rule, write rejected |

**The lesson.** Tool-response screening only covers tools Foundry runs itself (AI Search / Foundry IQ,
Azure Functions, OpenAPI, SharePoint, Bing, Fabric, Browser Automation). A *function tool* is executed by
our code, so its output is invisible to the guardrail. Untrusted content arriving through your own tools
has to be screened by your own code, e.g. by calling the Prompt Shields API on it, or the agent never sees
a guardrail on it. Defaults matter too: Microsoft's default guardrail has Jailbreak on but document
attacks **off**.

**Gotcha.** Git Bash rewrote `BIDDESK_RAI_POLICY=/subscriptions/...` into `C:/Program Files/Git/subscriptions/...`.
Export it with `MSYS_NO_PATHCONV=1` (and `MSYS2_ENV_CONV_EXCL`).

### Lesson 8, part 2: Prompt Shields called from our code

- `src/biddesk/shields.py` sends the invitation to the Content Safety **Prompt Shields** API as a
  *document* (fixed, trusted user prompt) before the rules run. The result is stored in the run's
  `facts["prompt_shield"]`, so the decision can still be recomputed offline, and old recordings
  (no such fact) are unchanged.
- New code rule `prompt_shield`: attack detected → REVIEW. Check failed (outage, 403) → REVIEW
  ("review it by hand"): an unscreened invitation isn't treated as clean. Not configured → no rule.
- Auth: the app's managed identity, scope `https://cognitiveservices.azure.com/.default`, endpoint
  `https://<account>.cognitiveservices.azure.com`. Needs **Cognitive Services User** on the Foundry
  account; Cognitive Services OpenAI User only covers OpenAI calls.
- Results: all five invitations screened, only ITB-1005 flagged (no false positives). Live Foundry runs:
  ITB-1005 REVIEW with `prompt_shield` + `suspicious_content` (two independent detections: the API and
  the model); ITB-1001 BID as before.
- The point: detection no longer depends on the model noticing the injection. The model's own
  `suspicious_content` report is still kept as a second signal.
