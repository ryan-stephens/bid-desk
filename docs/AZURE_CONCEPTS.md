# Azure concepts, as used in this repo

Plain-language notes on each Azure piece in Bid Desk: what it is, why it's here, and what was learned setting it up. Written for talking about it at a high level.

## Subscription, tenant, resource group

- **Tenant (Microsoft Entra ID directory):** the identity boundary, holding users, groups and app identities. Mine is a personal "Default Directory".
- **Subscription:** the billing and quota boundary. Every resource belongs to exactly one subscription.
  - Mine turned out to be **Free Trial** (`quotaId FreeTrial_2014-09-01`) with the **spending limit on**, even though sign-up described it as pay-as-you-go.
  - Free Trial restricts some regions. For example, Automation accounts can only go in eastus, eastus2, westus and a few others, so the kill switch lives in East US 2 while everything else is in Central US.
  - Free Trial also blocks action-group test notifications.
- **Resource group:** a folder that sets lifecycle and permission scope. `az group delete` removes everything inside it. A resource's region doesn't have to match its group's.
- **Resource providers:** each service (Microsoft.App, Microsoft.Search and so on) must be registered on a subscription before first use. Registration is free.

## Identity and access

- **MFA on writes:** Azure requires MFA for create, update and delete operations through ARM, the CLI and the portal. Reads didn't prompt; the first deployment did (`AADSTS50076`). Automation therefore uses workload identities, not people.
- **Managed identity:** an Entra identity that Azure creates for a resource, with no secret to store or rotate. Code inside the resource asks a local endpoint for a token.
  - In Azure Automation that endpoint is `IDENTITY_ENDPOINT`, called with a GET plus an `api-version` (a POST returned HTTP 400).
- **RBAC (role-based access control):** a role assignment is *who* (principal) + *what* (role) + *where* (scope).
  - The kill switch gets **Contributor on `rg-biddesk` only**. It can delete that group, and nothing else in the subscription.
  - That is the "scoped permissions" pattern in practice.

## Infrastructure as code: Bicep

- **Bicep** is Azure's own declarative language. It compiles to ARM JSON, and Azure Resource Manager works out the create, update or delete order from the dependencies.
- **`what-if`** is the preview, like `terraform plan`.
- **Deployment scopes:** `targetScope = 'subscription'` is needed to create resource groups. Modules then deploy *into* a group with `scope:`.
- **Secrets in deployments:** a `@secure()` parameter isn't logged in the deployment history. The webhook URL is passed this way, and it is never printed or written to disk.
- **Bicep vs Terraform:**
  - Bicep: no state file, because Azure is the state. It supports new Azure features on day one, and it is Azure only.
  - Terraform: multi-cloud, with a state file to manage, and a plan/apply workflow that teams know well.
  - Either fits the job; I'd follow the team's existing choice.

## Cost control (`infra/guard/`)

| Layer | What it is | Reacts in |
|---|---|---|
| Spending limit (Free Trial) | Azure stops resources when credit runs out; the card is never charged | when credit runs out |
| Instant limits in the app | Model tokens-per-minute caps, max agent steps, live mode behind sign-in | immediately |
| Budget `biddesk-monthly-cap`, $5 | Cost Management emails at 40% and 80% actual and 100% forecast | hours (billing data lags) |
| Kill switch | At 100% actual: budget → **action group** → Automation **webhook** → **runbook** deletes `rg-biddesk` | hours + about a minute |

- **Budgets are not caps.** They notify. A cap has to be built, and it acts late because cost data trails usage. That's why the instant limits come first.
- **The action group** is Azure Monitor's reusable "notify or do something" list (email, SMS, webhook, Function, Logic App, runbook). Budgets and metric alerts share it.
- **The runbook** (`Delete-AppResourceGroup.ps1`) is a PowerShell script hosted by Azure Automation.
  - It acts only on payloads with `schemaId == 'AIP Budget Notification'`, so a stray call to the webhook can't trigger a delete.
  - It calls the ARM REST API with its managed-identity token, so it needs no Az modules.
- **Separate guard group (`rg-biddesk-guard`):** the switch deletes the app group, so it can't live inside it.
- **Tested on 2026-12-05:** a manual run deleted the (empty) `rg-biddesk`, and `scripts/deploy-guard.sh` recreated it in about a minute. That's IaC as the recovery plan.
  - The first two test runs failed. One error was masked as "not found"; the other was a token request using the wrong method. Both are fixed, and the runbook now surfaces the real HTTP status.

## Teardown

```bash
az group delete -n rg-biddesk --yes        # the app
az group delete -n rg-biddesk-guard --yes  # the guard
az consumption budget delete --budget-name biddesk-monthly-cap
```
