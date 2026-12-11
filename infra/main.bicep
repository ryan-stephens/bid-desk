// Bid Desk application infrastructure. Deployed into rg-biddesk by scripts/deploy-app.sh.
// Principles: no keys in app config (managed identity everywhere a service supports it),
// least-privilege role assignments, and hard ceilings that act instantly (model TPM,
// replica count, log ingestion cap) because the budget alert lags by hours.
param location string = resourceGroup().location
@description('Entra object id of the human operator (seeding SQL, recording runs from the laptop).')
param operatorObjectId string
@description('Operator public IP for the SQL firewall (seeding only). Empty = no rule.')
param operatorIp string = ''
@description('Exact OIDC subject GitHub presents. GitHub now embeds immutable owner/repo ids, so a renamed or re-created repo cannot inherit this trust.')
param githubOidcSubject string = 'repo:ryan-stephens@6893981/bid-desk@1485301095:environment:production'
@description('Container image. First deploy uses a public placeholder until CI pushes the real one.')
param image string = 'mcr.microsoft.com/k8se/quickstart:latest'
param chatModel string = 'gpt-4.1-mini'
param chatModelVersion string = '2025-04-14'
@description('Thousands of tokens per minute. The instant cost ceiling on model spend.')
param chatCapacityK int = 30
@description('Tokens-per-minute (thousands) for the evaluation judge deployment. Pay per token; no standing cost.')
param judgeCapacityK int = 100

@description('0 = scale to zero ($0 idle, ~30 s cold start). 1 = always warm, ~$0.39/day idle at 0.5 vCPU + 1 GiB. Day to day, .github/workflows/demo-scale.yml changes it.')
@allowed([0, 1])
param minReplicas int = 0
param embedModel string = 'text-embedding-3-small'
@description('Comma-separated Easy Auth principal names allowed to use live mode.')
param liveUsers string = ''
@description('Entra app registration client id for Easy Auth (from scripts/setup-auth.sh). Empty = auth off.')
param authClientId string = ''
@description('Agent runtime for live runs: framework (in-process Agent Framework) or foundry (Foundry Agent Service prompt agent).')
@allowed([ 'framework', 'foundry' ])
param agentBackend string = 'foundry'

var suffix = uniqueString(resourceGroup().id)
var tags = { project: 'bid-desk', purpose: 'interview-demo' }

// ---------- Observability ----------
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-biddesk-${suffix}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: json('0.2') } // ingestion ceiling: a log storm can't run up a bill
  }
}

resource appi 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-biddesk-${suffix}'
  location: location
  kind: 'web'
  tags: tags
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: law.id
    DisableLocalAuth: true // telemetry must be sent with an Entra token (the app's managed identity)
  }
}

// ---------- Identities ----------
resource appId 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-biddesk-app'
  location: location
  tags: tags
}

// GitHub Actions signs in as this identity through OIDC federation: no client secret exists.
resource deployId 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-biddesk-deploy'
  location: location
  tags: tags
}

resource deployFed 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = {
  parent: deployId
  name: 'github-production'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: githubOidcSubject
    audiences: [ 'api://AzureADTokenExchange' ]
  }
}

// ---------- Key Vault ----------
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-biddesk-${take(suffix, 10)}'
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Enabled'
  }
}

// ---------- Foundry (Azure AI Services) + model deployments ----------
resource foundry 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: 'aif-biddesk-${suffix}'
  location: location
  tags: tags
  kind: 'AIServices'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: 'aif-biddesk-${suffix}'
    disableLocalAuth: true // no API keys: callers need an Entra token and an RBAC role
    publicNetworkAccess: 'Enabled'
    allowProjectManagement: true
  }
}

// Guardrail (RAI policy) for the triage agent: Microsoft's DefaultV2 controls plus Prompt Shields
// document-attack detection at user input and on tool responses (PostToolCall). Attached to the agent
// version by the app (BIDDESK_RAI_POLICY). Tool-response screening only covers Foundry-run tools
// (AI Search, OpenAPI, Functions...), not our function tools, so code still checks invitation text.
var harmFilters = [for i in range(0, 8): {
  name: ['Hate', 'Sexual', 'Violence', 'Selfharm'][i / 2]
  source: i % 2 == 0 ? 'Prompt' : 'Completion'
  blocking: true
  enabled: true
  severityThreshold: 'Medium'
}]

resource guardrail 'Microsoft.CognitiveServices/accounts/raiPolicies@2026-11-01' = {
  parent: foundry
  name: 'biddesk-guardrail'
  properties: {
    basePolicyName: 'Microsoft.DefaultV2'
    mode: 'Blocking'
    contentFilters: concat(harmFilters, [
      { name: 'Jailbreak', source: 'Prompt', blocking: true, enabled: true }
      { name: 'Indirect Attack', source: 'Prompt', blocking: true, enabled: true }
      { name: 'Indirect Attack', source: 'PostToolCall', blocking: true, enabled: true }
      { name: 'Protected Material Text', source: 'Completion', blocking: true, enabled: true }
      { name: 'Protected Material Code', source: 'Completion', blocking: false, enabled: true }
    ])
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: foundry
  name: 'bid-desk'
  dependsOn: [ guardrail ] // one write at a time per account: a parallel guardrail write fails with RequestConflict
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    displayName: 'Bid Desk'
    description: 'Invitation-to-bid triage agent (synthetic data)'
  }
}

// Server-side agent traces: Foundry Agent Service writes a trace of every prompt-agent response into
// this App Insights, read back by the portal's Traces view. App Insights has local auth disabled, so the
// connection authenticates with the project's own managed identity (the only Entra option an AppInsights
// connection accepts). One AppInsights connection per project.
resource projectTraces 'Microsoft.CognitiveServices/accounts/projects/connections@2025-06-01' = {
  parent: project
  name: 'appinsights-traces'
  properties: {
    category: 'AppInsights'
    authType: any('ProjectManagedIdentity') // newer than this API version's enum; the service accepts it
    target: appi.id
    isSharedToAll: false
    metadata: { ApplicationInsightsConnectionString: appi.properties.ConnectionString, ResourceId: appi.id }
  }
}

// Project endpoint: one URL for agents, conversations and the project's OpenAI-compatible /openai/v1 route.
var projectEndpoint = 'https://${foundry.properties.customSubDomainName}.services.ai.azure.com/api/projects/${project.name}'

resource chat 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: foundry
  name: chatModel
  dependsOn: [ project ] // one operation at a time per account
  sku: { name: 'GlobalStandard', capacity: chatCapacityK }
  properties: {
    model: { format: 'OpenAI', name: chatModel, version: chatModelVersion }
    versionUpgradeOption: 'NoAutoUpgrade' // model version is pinned; upgrades go through the eval
  }
}

resource embed 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: foundry
  name: embedModel
  dependsOn: [ chat ] // deployments on one account must be created one at a time
  sku: { name: 'GlobalStandard', capacity: 50 }
  properties: {
    model: { format: 'OpenAI', name: embedModel, version: '1' }
  }
}

// Evaluation judge (Lesson 5): same model, its own deployment and TPM quota, so a batch evaluation's
// parallel judge calls can't exhaust the quota production Live mode runs on. GPT-5.6 (recommended for
// composite evaluators) has zero quota on this subscription; switch here if that changes.
resource judge 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: foundry
  name: '${chatModel}-judge'
  dependsOn: [ embed ] // deployments on one account must be created one at a time
  sku: { name: 'GlobalStandard', capacity: judgeCapacityK }
  properties: {
    model: { format: 'OpenAI', name: chatModel, version: chatModelVersion }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
}

// ---------- AI Search (Free tier; Entra/RBAC only, keys disabled) ----------
resource search 'Microsoft.Search/searchServices@2023-11-01' = {
  name: 'srch-biddesk-${suffix}'
  location: location
  tags: tags
  sku: { name: 'free' }
  properties: {
    replicaCount: 1
    partitionCount: 1
    hostingMode: 'default'
    // Entra (RBAC) data-plane auth works on every tier, Free included. Keys are off: every caller
    // (app MI, operator, scripts) uses a token and a Search data role. authOptions must be unset
    // when local auth is disabled.
    disableLocalAuth: true
    // Semantic ranker on the free plan (monthly allowance, no charge); Foundry IQ knowledge bases rerank with it.
    // Stated explicitly: an omitted value would let a redeploy switch it off.
    semanticSearch: 'free'
  }
}

// No Search key secret: the admin key was retired in Lesson 4 (the Key Vault secret was deleted
// separately, since incremental deployments never delete resources).

// ---------- Azure SQL (free offer, Entra-only auth) ----------
resource sql 'Microsoft.Sql/servers@2023-08-01-preview' = {
  name: 'sql-biddesk-${suffix}'
  location: location
  tags: tags
  properties: {
    minimalTlsVersion: '1.2'
    publicNetworkAccess: 'Enabled'
    administrators: {
      administratorType: 'ActiveDirectory'
      azureADOnlyAuthentication: true // SQL logins with passwords are disabled
      login: 'biddesk-operator'
      sid: operatorObjectId
      tenantId: subscription().tenantId
      principalType: 'User'
    }
  }
}

resource sqlDb 'Microsoft.Sql/servers/databases@2023-08-01-preview' = {
  parent: sql
  name: 'biddesk'
  location: location
  tags: tags
  sku: { name: 'GP_S_Gen5_2', tier: 'GeneralPurpose' }
  properties: {
    useFreeLimit: true
    freeLimitExhaustionBehavior: 'AutoPause' // when the free allowance runs out it pauses, never bills
    autoPauseDelay: 60
    minCapacity: json('0.5')
  }
}

resource sqlAzure 'Microsoft.Sql/servers/firewallRules@2023-08-01-preview' = {
  parent: sql
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

resource sqlOperator 'Microsoft.Sql/servers/firewallRules@2023-08-01-preview' = if (!empty(operatorIp)) {
  parent: sql
  name: 'operator'
  properties: { startIpAddress: operatorIp, endIpAddress: operatorIp }
}

// ---------- Container Registry ----------
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'crbiddesk${suffix}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false } // pulls and pushes use Entra identities only
}

// ---------- Container Apps ----------
resource cae 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-biddesk'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: law.properties.customerId
        sharedKey: law.listKeys().primarySharedKey
      }
    }
    workloadProfiles: [ { name: 'Consumption', workloadProfileType: 'Consumption' } ]
  }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-biddesk'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${appId.id}': {} }
  }
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Multiple' // keeps old revisions around so rollback is a traffic switch
      ingress: {
        external: true
        targetPort: 8000
        traffic: [ { latestRevision: true, weight: 100 } ]
      }
      registries: [ { server: acr.properties.loginServer, identity: appId.id } ]
      // Key Vault reference: the platform fetches the secret with the app's managed identity.
      secrets: empty(authClientId) ? [] : [
        { name: 'microsoft-provider-authentication-secret', keyVaultUrl: '${kv.properties.vaultUri}secrets/easyauth-client-secret', identity: appId.id }
      ]
    }
    template: {
      containers: [
        {
          name: 'app'
          image: image
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'AZURE_CLIENT_ID', value: appId.properties.clientId }
            { name: 'AZURE_OPENAI_ENDPOINT', value: 'https://${foundry.properties.customSubDomainName}.openai.azure.com/' }
            { name: 'AZURE_OPENAI_CHAT_MODEL', value: chat.name }
            // Proposals awaiting approval are kept in dbo.pending_approval (scripts/migrate_sql.py) so they survive a restart.
            { name: 'BIDDESK_PERSIST_APPROVALS', value: '1' }
            { name: 'AZURE_OPENAI_EMBED_MODEL', value: embed.name }
            { name: 'SEARCH_ENDPOINT', value: 'https://${search.name}.search.windows.net' }
            { name: 'KEY_VAULT_URI', value: kv.properties.vaultUri }
            { name: 'SQL_SERVER', value: sql.properties.fullyQualifiedDomainName }
            { name: 'SQL_DATABASE', value: sqlDb.name }
            { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appi.properties.ConnectionString }
            { name: 'BIDDESK_MODE', value: 'replay' }
            { name: 'LIVE_USERS', value: liveUsers }
            { name: 'SEARCH_INDEX', value: 'specs' }
            { name: 'FOUNDRY_PROJECT_ENDPOINT', value: projectEndpoint }
            { name: 'BIDDESK_AGENT_BACKEND', value: agentBackend }
            { name: 'BIDDESK_RAI_POLICY', value: guardrail.id }
          ]
        }
      ]
      scale: { minReplicas: minReplicas, maxReplicas: 1 } // one replica caps concurrent load
    }
  }
  dependsOn: [ acrPull ]
}

// Built-in auth: anonymous visitors still reach the replay UI; live endpoints check the signed-in
// identity the platform injects (and the platform strips client-supplied X-MS-* headers).
resource auth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = if (!empty(authClientId)) {
  parent: app
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: { unauthenticatedClientAction: 'AllowAnonymous' }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: authClientId
          clientSecretSettingName: 'microsoft-provider-authentication-secret'
          openIdIssuer: '${environment().authentication.loginEndpoint}${subscription().tenantId}/v2.0'
        }
        validation: { allowedAudiences: [ 'api://${authClientId}', authClientId ] }
      }
    }
    login: { tokenStore: { enabled: false } }
  }
}

// ---------- Role assignments (who, what, where) ----------
var roles = {
  openAiUser: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd' // framework path; Foundry docs steer new work to Foundry User
  foundryUser: '53ca6127-db72-4b80-b1b0-d745d6d5456d' // formerly "Azure AI User": create agent versions, run responses/conversations
  cognitiveServicesUser: 'a97b65f3-24c7-4388-baec-2e87135dc908' // Content Safety (Prompt Shields) data plane
  kvSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  kvSecretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  acrPush: '8311e382-0749-4cb8-b61a-304f252e45ec'
  metricsPublisher: '3913510d-42f4-4e42-8a64-420c390055eb'
  logAnalyticsReader: '73c42c96-874c-492b-b04d-ab87d138a893'
  searchIndexReader: '1407120a-92aa-4202-b7e9-c0e197c71c8f' // query indexes and retrieve from knowledge bases
  searchIndexContributor: '8ebe5a00-799e-43f5-93ac-243d3dce84a7' // load documents
  searchServiceContributor: '7ca78c08-252a-4471-8644-bb5ff32d4ba0' // manage indexes, knowledge sources, knowledge bases
  contributor: 'b24988ac-6180-42a0-ab88-20f7382dd24c'
}

// The app screens each invitation with Prompt Shields (src/biddesk/shields.py). Content Safety calls
// aren't covered by Cognitive Services OpenAI User, so the app needs Cognitive Services User here.
resource appContentSafety 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry.id, appId.id, roles.cognitiveServicesUser)
  scope: foundry
  properties: { principalId: appId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.cognitiveServicesUser) }
}

resource appOpenAi 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry.id, appId.id, roles.openAiUser)
  scope: foundry
  properties: { principalId: appId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.openAiUser) }
}

resource appKv 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(kv.id, appId.id, roles.kvSecretsUser)
  scope: kv
  properties: { principalId: appId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.kvSecretsUser) }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, appId.id, roles.acrPull)
  scope: acr
  properties: { principalId: appId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull) }
}

resource appMetrics 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appi.id, appId.id, roles.metricsPublisher)
  scope: appi
  properties: { principalId: appId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.metricsPublisher) }
}

// Search by Entra token instead of the admin key. The app only reads (queries, knowledge base retrieval).
resource appSearch 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(search.id, appId.id, roles.searchIndexReader)
  scope: search
  properties: { principalId: appId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.searchIndexReader) }
}

// The operator builds the index, knowledge source and knowledge base (scripts/build_index.py).
// Owner/Contributor are control-plane only: they can't create search objects or query without these.
resource opSearchService 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(search.id, operatorObjectId, roles.searchServiceContributor)
  scope: search
  properties: { principalId: operatorObjectId, principalType: 'User', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.searchServiceContributor) }
}

resource opSearchData 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(search.id, operatorObjectId, roles.searchIndexContributor)
  scope: search
  properties: { principalId: operatorObjectId, principalType: 'User', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.searchIndexContributor) }
}

// The project's identity writes the server-side traces (ingestion is Entra-only).
resource projectMetrics 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appi.id, project.id, roles.metricsPublisher)
  scope: appi
  properties: { principalId: project.identity.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.metricsPublisher) }
}

resource deployPush 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, deployId.id, roles.acrPush)
  scope: acr
  properties: { principalId: deployId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPush) }
}

// The pipeline may update this one container app, nothing else in the group.
resource deployApp 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(app.id, deployId.id, roles.contributor)
  scope: app
  properties: { principalId: deployId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.contributor) }
}

// Creating a new revision needs Microsoft.App/managedEnvironments/join/action on the environment.
resource deployEnv 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(cae.id, deployId.id, roles.contributor)
  scope: cae
  properties: { principalId: deployId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.contributor) }
}

// Live evals in CI call the model as the deploy identity.
resource deployOpenAi 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry.id, deployId.id, roles.openAiUser)
  scope: foundry
  properties: { principalId: deployId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.openAiUser) }
}

resource opOpenAi 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry.id, operatorObjectId, roles.openAiUser)
  scope: foundry
  properties: { principalId: operatorObjectId, principalType: 'User', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.openAiUser) }
}

// Foundry Agent Service is data-plane work on the project: create agent versions, conversations, responses.
// Scoped to the project, not the account, so another project on the same account stays out of reach.
resource appFoundryUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(project.id, appId.id, roles.foundryUser)
  scope: project
  properties: { principalId: appId.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.foundryUser) }
}

resource opFoundryUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(project.id, operatorObjectId, roles.foundryUser)
  scope: project
  properties: { principalId: operatorObjectId, principalType: 'User', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.foundryUser) }
}

// Custom (code/prompt) evaluators run through the Azure OpenAI evals API on the *account*
// (OpenAI/evals/write), which a project-scope assignment doesn't reach. Operator only; the app doesn't evaluate.
resource opFoundryUserAccount 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry.id, operatorObjectId, roles.foundryUser)
  scope: foundry
  properties: { principalId: operatorObjectId, principalType: 'User', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.foundryUser) }
}

// Reading traces (portal Traces view, KQL) is a separate permission from writing them.
resource opLogs 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appi.id, operatorObjectId, roles.logAnalyticsReader)
  scope: appi
  properties: { principalId: operatorObjectId, principalType: 'User', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.logAnalyticsReader) }
}

resource opKv 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(kv.id, operatorObjectId, roles.kvSecretsOfficer)
  scope: kv
  properties: { principalId: operatorObjectId, principalType: 'User', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.kvSecretsOfficer) }
}

output appUrl string = 'https://${app.properties.configuration.ingress.fqdn}'
output appName string = app.name
output acrName string = acr.name
output acrLoginServer string = acr.properties.loginServer
output openAiEndpoint string = 'https://${foundry.properties.customSubDomainName}.openai.azure.com/'
output projectEndpoint string = projectEndpoint
output searchEndpoint string = 'https://${search.name}.search.windows.net'
output keyVaultUri string = kv.properties.vaultUri
output sqlServer string = sql.properties.fullyQualifiedDomainName
output appClientId string = appId.properties.clientId
output appPrincipalName string = appId.name
output deployClientId string = deployId.properties.clientId
