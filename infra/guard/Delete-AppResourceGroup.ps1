<#
Cost kill switch. Triggered by the budget's action group (via an Automation webhook) when
actual spend reaches 100% of the monthly budget. Deletes the app resource group.

No Az modules needed: it gets a token from the Automation account's managed identity
endpoint and calls the Azure Resource Manager REST API directly.
#>
param([object]$WebhookData)

$sub    = Get-AutomationVariable -Name 'SubscriptionId'
$target = Get-AutomationVariable -Name 'TargetResourceGroup'

if ($WebhookData) {
    Write-Output "Webhook body: $($WebhookData.RequestBody)"
    $body = $WebhookData.RequestBody | ConvertFrom-Json
    # Only act on budget notifications, never on anything else that might reach the webhook.
    if ($body.schemaId -ne 'AIP Budget Notification') {
        Write-Output "Not a budget notification (schemaId '$($body.schemaId)'); doing nothing."
        return
    }
} else {
    Write-Output 'Started manually (no webhook data).'
}

$headers = @{ 'X-IDENTITY-HEADER' = $env:IDENTITY_HEADER; 'Metadata' = 'True' }
$token = (Invoke-RestMethod -Method Get -Headers $headers `
    -Uri "$($env:IDENTITY_ENDPOINT)?resource=https%3A%2F%2Fmanagement.azure.com%2F&api-version=2019-08-01").access_token
if (-not $token) { throw 'Managed identity returned no token.' }

$uri = "https://management.azure.com/subscriptions/$($sub)/resourcegroups/$($target)?api-version=2021-04-01"
$auth = @{ Authorization = "Bearer $token" }

try {
    Invoke-RestMethod -Method Get -Uri $uri -Headers $auth | Out-Null
} catch {
    $status = $_.Exception.Response.StatusCode.value__
    if ($status -eq 404) {
        Write-Output "Resource group '$target' not found; nothing to delete."
        return
    }
    throw "Could not read resource group '$target' (HTTP $status): $($_.Exception.Message)"
}

Invoke-RestMethod -Method Delete -Uri $uri -Headers $auth | Out-Null
Write-Output "Delete requested for resource group '$target' (runs asynchronously)."
