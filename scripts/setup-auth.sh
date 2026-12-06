#!/usr/bin/env bash
# Entra app registration for Container Apps built-in auth (Easy Auth). Idempotent.
# The client secret goes straight from Entra into Key Vault through a shell variable: it is never
# printed, logged, or written to disk. The container app reads it from Key Vault with its managed identity.
set -euo pipefail
cd "$(dirname "$0")/.."
AZ="${AZ:-az}"
NAME="biddesk-easyauth"
FQDN=$(python -c "import json;print(json.load(open('.deploy-outputs.json'))['appUrl']['value'])")
KV=$(python -c "import json;print(json.load(open('.deploy-outputs.json'))['keyVaultUri']['value'].split('//')[1].split('.')[0])")

APP_ID=$("$AZ" ad app list --display-name "$NAME" --query "[0].appId" -o tsv)
if [ -z "$APP_ID" ]; then
  APP_ID=$("$AZ" ad app create --display-name "$NAME" --sign-in-audience AzureADMyOrg \
    --web-redirect-uris "$FQDN/.auth/login/aad/callback" --enable-id-token-issuance true --query appId -o tsv)
  "$AZ" ad sp create --id "$APP_ID" -o none
  echo "created app registration $APP_ID"
fi

if ! "$AZ" keyvault secret show --vault-name "$KV" -n easyauth-client-secret -o none 2>/dev/null; then
  SECRET=$("$AZ" ad app credential reset --id "$APP_ID" --display-name easyauth --years 1 --query password -o tsv)
  "$AZ" keyvault secret set --vault-name "$KV" -n easyauth-client-secret --value "$SECRET" -o none
  unset SECRET
  echo "client secret stored in Key Vault $KV"
fi
echo "AUTH_CLIENT_ID=$APP_ID"
