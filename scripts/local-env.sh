# Source this to point laptop scripts at the deployed resources (endpoints only, no secrets).
#   source scripts/local-env.sh
export PATH="/c/Program Files/Microsoft SDKs/Azure/CLI2/wbin:$PATH"
eval "$(python -c "
import json
o = json.load(open('.deploy-outputs.json'))
m = {'AZURE_OPENAI_ENDPOINT':'openAiEndpoint','SEARCH_ENDPOINT':'searchEndpoint','KEY_VAULT_URI':'keyVaultUri','SQL_SERVER':'sqlServer','FOUNDRY_PROJECT_ENDPOINT':'projectEndpoint'}
for k, v in m.items(): print(f'export {k}={o[v][\"value\"]}')
")"
