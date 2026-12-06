#!/usr/bin/env bash
# Deploys the $5 cost guard. Idempotent: safe to re-run.
#   1. phase1.bicep: resource groups, Automation account, scoped role
#   2. upload + publish the kill-switch runbook
#   3. generate a webhook URL (kept in a shell variable, never printed or written to disk)
#   4. phase2.bicep: webhook, action group, budget
set -euo pipefail
cd "$(dirname "$0")/.."

AZ="${AZ:-az}"
LOCATION="${LOCATION:-centralus}"
ALERT_EMAIL="${ALERT_EMAIL:-$("$AZ" account show --query user.name -o tsv)}"
SUB=$("$AZ" account show --query id -o tsv)

echo "== phase 1"
OUT=$("$AZ" deployment sub create -n biddesk-guard-1 -l "$LOCATION" \
  -f infra/guard/phase1.bicep --query properties.outputs -o json)
AA_ID=$(echo "$OUT" | python -c "import sys,json;print(json.load(sys.stdin)['automationAccountId']['value'])")
AA_NAME=$(echo "$OUT" | python -c "import sys,json;print(json.load(sys.stdin)['automationAccountName']['value'])")
RB=$(echo "$OUT" | python -c "import sys,json;print(json.load(sys.stdin)['runbookName']['value'])")
API="api-version=2023-11-01"

echo "== runbook: upload + publish"
"$AZ" rest --method put --url "https://management.azure.com${AA_ID}/runbooks/${RB}/draft/content?${API}" \
  --headers "Content-Type=text/powershell" --body @infra/guard/Delete-AppResourceGroup.ps1 >/dev/null
"$AZ" rest --method post --url "https://management.azure.com${AA_ID}/runbooks/${RB}/publish?${API}" >/dev/null

echo "== webhook"
# A webhook URI can only be read once, at creation. Re-runs reuse the existing webhook.
if "$AZ" rest --method get --url "https://management.azure.com${AA_ID}/webhooks/budget-kill-switch?api-version=2015-10-31" >/dev/null 2>&1; then
  echo "webhook exists; skipping phase 2 (delete the webhook to rotate it)"
  exit 0
fi
URI=$("$AZ" rest --method post --url "https://management.azure.com${AA_ID}/webhooks/generateUri?api-version=2015-10-31" -o tsv)

echo "== phase 2"
"$AZ" deployment sub create -n biddesk-guard-2 -l "$LOCATION" -f infra/guard/phase2.bicep \
  -p automationAccountName="$AA_NAME" runbookName="$RB" alertEmail="$ALERT_EMAIL" webhookUri="$URI" \
  --query properties.provisioningState -o tsv
unset URI
echo "done: budget 'biddesk-monthly-cap' on subscription $SUB"
