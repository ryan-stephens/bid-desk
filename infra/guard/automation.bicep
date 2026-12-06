// Azure Automation account with a system-assigned managed identity.
// The runbook body is uploaded by scripts/deploy-guard.sh (Bicep can only reference runbook
// content by public URL, and this repo is private).
param location string
param targetResourceGroup string
param tags object

resource account 'Microsoft.Automation/automationAccounts@2023-11-01' = {
  name: 'aa-biddesk-guard-${uniqueString(resourceGroup().id)}'
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    sku: {
      name: 'Basic' // Basic is the pay-per-minute tier; the first 500 job minutes a month are free
    }
    publicNetworkAccess: true
    disableLocalAuth: false // webhooks are a local-auth feature; the budget's action group calls one
  }
}

resource subVar 'Microsoft.Automation/automationAccounts/variables@2023-11-01' = {
  parent: account
  name: 'SubscriptionId'
  properties: {
    value: '"${subscription().subscriptionId}"'
    isEncrypted: false
  }
}

resource rgVar 'Microsoft.Automation/automationAccounts/variables@2023-11-01' = {
  parent: account
  name: 'TargetResourceGroup'
  properties: {
    value: '"${targetResourceGroup}"'
    isEncrypted: false
  }
}

resource runbook 'Microsoft.Automation/automationAccounts/runbooks@2023-11-01' = {
  parent: account
  name: 'Delete-AppResourceGroup'
  location: location
  tags: tags
  properties: {
    runbookType: 'PowerShell'
    description: 'Cost kill switch: deletes the app resource group when the $5 budget fires.'
    logProgress: false
    logVerbose: false
  }
}

output accountId string = account.id
output accountName string = account.name
output runbookName string = runbook.name
output principalId string = account.identity.principalId
