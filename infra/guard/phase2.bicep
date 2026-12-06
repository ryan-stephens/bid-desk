// Cost guard, phase 2: the $5 monthly budget, its email alerts, and the action group that
// fires the kill-switch runbook at 100% of actual spend.
//
// Budgets are evaluated on billed usage, which lags real usage by hours. That is why the app
// also has instant limits (model rate limits, capped agent steps, sign-in-only live mode);
// this budget is the backstop, not the first line of defence.
targetScope = 'subscription'

param guardRgName string = 'rg-biddesk-guard'
param automationAccountName string
param runbookName string
@description('Alert recipient. Passed at deploy time so no email address is committed.')
param alertEmail string
@secure()
@description('Automation webhook URL from generateUri. Anyone holding it can start the runbook.')
param webhookUri string
param budgetAmount int = 5
param budgetStart string = '2026-12-01T00:00:00Z'
param webhookExpiry string = '2027-12-01T00:00:00Z'

resource guardRg 'Microsoft.Resources/resourceGroups@2024-03-01' existing = {
  name: guardRgName
}

module alerting 'alerting.bicep' = {
  name: 'guard-alerting'
  scope: guardRg
  params: {
    automationAccountName: automationAccountName
    runbookName: runbookName
    webhookUri: webhookUri
    webhookExpiry: webhookExpiry
  }
}

resource budget 'Microsoft.Consumption/budgets@2023-11-01' = {
  name: 'biddesk-monthly-cap'
  properties: {
    category: 'Cost'
    amount: budgetAmount
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: budgetStart
    }
    notifications: {
      actual40: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 40
        thresholdType: 'Actual'
        contactEmails: [ alertEmail ]
      }
      actual80: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 80
        thresholdType: 'Actual'
        contactEmails: [ alertEmail ]
      }
      forecast100: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 100
        thresholdType: 'Forecasted'
        contactEmails: [ alertEmail ]
      }
      actual100KillSwitch: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 100
        thresholdType: 'Actual'
        contactEmails: [ alertEmail ]
        contactGroups: [ alerting.outputs.actionGroupId ]
      }
    }
  }
}
