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
