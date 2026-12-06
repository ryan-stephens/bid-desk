// Cost guard, phase 1: resource groups, the Automation account that runs the kill switch,
// and its scoped permission. Subscription-scoped because it creates resource groups.
//
// Why two resource groups: the kill switch deletes rg-biddesk. If it lived inside rg-biddesk
// it would delete itself mid-run, and a redeploy would have no guard until it was rebuilt.
targetScope = 'subscription'

param location string = 'centralus'
@description('Free Trial subscriptions may create Automation accounts only in eastus, eastus2, westus, northeurope, southeastasia, japanwest.')
param automationLocation string = 'eastus2'
param appRgName string = 'rg-biddesk'
param guardRgName string = 'rg-biddesk-guard'

var tags = {
  project: 'bid-desk'
  purpose: 'interview-demo'
  teardown: 'az group delete -n ${appRgName}; az group delete -n ${guardRgName}'
}

resource appRg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: appRgName
  location: location
  tags: tags
}

resource guardRg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: guardRgName
  location: location
  tags: tags
}

module automation 'automation.bicep' = {
  name: 'guard-automation'
  scope: guardRg
  params: {
    location: automationLocation
    targetResourceGroup: appRgName
    tags: tags
  }
}

// Least privilege: the kill switch's identity is Contributor on rg-biddesk ONLY,
// not on the subscription and not on its own resource group.
module killSwitchRole 'role.bicep' = {
  name: 'guard-role'
  scope: appRg
  params: {
    principalId: automation.outputs.principalId
  }
}

output automationAccountId string = automation.outputs.accountId
output automationAccountName string = automation.outputs.accountName
output runbookName string = automation.outputs.runbookName
