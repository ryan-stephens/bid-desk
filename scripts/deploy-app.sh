#!/usr/bin/env bash
# Deploys infra/main.bicep into rg-biddesk. Idempotent.
# Key Vault and AI Services accounts are soft-deleted when their resource group is deleted
# (by teardown or by the cost kill switch). A redeploy with the same name would then fail,
# so purge any soft-deleted leftovers from this project first.
set -euo pipefail
cd "$(dirname "$0")/.."
AZ="${AZ:-az}"
RG="${RG:-rg-biddesk}"
LOCATION="${LOCATION:-centralus}"
IMAGE="${IMAGE:-}"

"$AZ" group create -n "$RG" -l "$LOCATION" -o none
for name in $("$AZ" keyvault list-deleted --query "[?starts_with(name,'kv-biddesk')].name" -o tsv); do
  echo "purging soft-deleted vault $name"; "$AZ" keyvault purge -n "$name"
done
for row in $("$AZ" cognitiveservices account list-deleted --query "[?starts_with(name,'aif-biddesk')].[name,location]" -o tsv | tr '\t' ','); do
  n=${row%,*}; l=${row#*,}
  echo "purging soft-deleted AI account $n"; "$AZ" cognitiveservices account purge -n "$n" -l "$l" -g "$RG"
done

OP_ID=$("$AZ" ad signed-in-user show --query id -o tsv)
OP_IP=$(curl -s https://api.ipify.org || true)
PARAMS=(operatorObjectId="$OP_ID" operatorIp="$OP_IP")
# Keep whatever image CI last deployed, so an infra redeploy never reverts the app to the placeholder.
[ -z "$IMAGE" ] && IMAGE=$("$AZ" containerapp show -n ca-biddesk -g "$RG" --query "properties.template.containers[0].image" -o tsv 2>/dev/null || true)
[ -n "$IMAGE" ] && PARAMS+=(image="$IMAGE")
# Same for the live allow-list, Easy Auth and the replica floor: Bicep defaults ('' and 0) would
# otherwise blank LIVE_USERS (locking everyone out of live mode) and end a demo warm window early.
# Set the variable in the shell to change a value on purpose.
[ -z "${LIVE_USERS:-}" ] && LIVE_USERS=$("$AZ" containerapp show -n ca-biddesk -g "$RG" --query "properties.template.containers[0].env[?name=='LIVE_USERS'].value | [0]" -o tsv 2>/dev/null || true)
[ -z "${AUTH_CLIENT_ID:-}" ] && AUTH_CLIENT_ID=$("$AZ" containerapp auth show -n ca-biddesk -g "$RG" --query "identityProviders.azureActiveDirectory.registration.clientId" -o tsv 2>/dev/null || true)
[ -z "${MIN_REPLICAS:-}" ] && MIN_REPLICAS=$("$AZ" containerapp show -n ca-biddesk -g "$RG" --query "properties.template.scale.minReplicas" -o tsv 2>/dev/null || true)
[ -n "${LIVE_USERS:-}" ] && PARAMS+=(liveUsers="$LIVE_USERS")
[ -n "${AUTH_CLIENT_ID:-}" ] && PARAMS+=(authClientId="$AUTH_CLIENT_ID")
[ -n "${MIN_REPLICAS:-}" ] && PARAMS+=(minReplicas="$MIN_REPLICAS")
[ -n "${AGENT_BACKEND:-}" ] && PARAMS+=(agentBackend="$AGENT_BACKEND")  # foundry (default since 2026-12-10) | framework

"$AZ" deployment group create -g "$RG" -n biddesk-app -f infra/main.bicep -p "${PARAMS[@]}" \
  --query properties.outputs -o json > .deploy-outputs.json
python -c "import json;[print(f'{k}={v[\"value\"]}') for k,v in json.load(open('.deploy-outputs.json')).items()]"
