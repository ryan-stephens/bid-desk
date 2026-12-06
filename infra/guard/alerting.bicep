// Webhook on the kill-switch runbook, and the action group the budget calls.
param automationAccountName string
param runbookName string
@secure()
param webhookUri string
param webhookExpiry string

resource account 'Microsoft.Automation/automationAccounts@2023-11-01' existing = {
  name: automationAccountName
}

resource webhook 'Microsoft.Automation/automationAccounts/webhooks@2015-10-31' = {
  parent: account
  name: 'budget-kill-switch'
  properties: {
    isEnabled: true
    expiryTime: webhookExpiry
    uri: webhookUri
    runbook: {
      name: runbookName
    }
  }
}

resource actionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: 'ag-biddesk-kill-switch'
  location: 'global'
  properties: {
    groupShortName: 'killswitch'
    enabled: true
    automationRunbookReceivers: [
      {
        name: 'delete-app-rg'
        automationAccountId: account.id
        runbookName: runbookName
        webhookResourceId: webhook.id
        isGlobalRunbook: false
        serviceUri: webhookUri
        useCommonAlertSchema: false
      }
    ]
  }
}

output actionGroupId string = actionGroup.id
