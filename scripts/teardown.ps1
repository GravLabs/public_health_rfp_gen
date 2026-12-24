# Tears down all Azure resources for this environment.
# Purges soft-deleted Key Vault and Cognitive Services so the next `azd up` starts clean.
# The Cognitive Services purge is limited to accounts recorded from THIS
# environment's resource group below — the subscription is shared and a purge
# cannot be undone.
$ErrorActionPreference = "Stop"

# Safe azd env accessor — see lib-env.ps1 for why the direct
# `(azd env get-value KEY) ?? ""` pattern breaks with azd 1.30's stdout error text.
. "$(Join-Path $PSScriptRoot 'lib-env.ps1')"

Write-Host "=== Teardown: Public Health RFP POC ===" -ForegroundColor Cyan
Write-Host ""

$confirm = Read-Host "This will DELETE all Azure resources. Type 'yes' to continue"
if ($confirm -ne "yes") {
    Write-Host "Aborted."
    exit 0
}

# Resolve environment values before tearing down
$resourceGroup = Get-AzdEnvValue AZURE_RESOURCE_GROUP
$location      = Get-AzdEnvValue AZURE_LOCATION "eastus"
$envName       = Get-AzdEnvValue AZURE_ENV_NAME

# Record this environment's Cognitive Services names BEFORE azd down so the
# purge in [2/3] can be scoped to them. Record ONLY when the resource group
# is known and actually exists — `az cognitiveservices account list -g ""`
# lists the WHOLE SUBSCRIPTION, which would scope purges to other teams'
# resources. If the names cannot be resolved, [2/3] purges nothing and says so.
$ourCogServices = @()
if ($resourceGroup) {
    $groupExists = az group exists --name $resourceGroup 2>$null
    if ($LASTEXITCODE -eq 0 -and "$groupExists".Trim() -eq "true") {
        $listed = az cognitiveservices account list -g $resourceGroup --query "[].name" -o tsv 2>$null
        if ($LASTEXITCODE -eq 0 -and $listed) {
            $ourCogServices = @($listed -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
            Write-Host "      Recorded Cognitive Services for purge scoping: $($ourCogServices -join ' ')"
        }
    }
}

Write-Host ""
Write-Host "[1/3] Running azd down..." -ForegroundColor Yellow
azd down --force --purge

Write-Host ""
Write-Host "[2/3] Purging remaining soft-deleted Cognitive Services accounts from this environment..." -ForegroundColor Yellow
if ($ourCogServices.Count -gt 0) {
    $deleted = az cognitiveservices account list-deleted `
        --query "[?location=='$location'].name" -o tsv 2>$null
    if ($deleted) {
        foreach ($acct in $deleted -split "`n" | Where-Object { $_ }) {
            $name = $acct.Trim()
            if ($ourCogServices -contains $name) {
                Write-Host "      Purging: $name"
                az cognitiveservices account purge `
                    --name $name --location $location --resource-group $resourceGroup 2>$null
            } else {
                Write-Host "      Skipping (not recorded from this environment): $name"
            }
        }
    } else {
        Write-Host "      No soft-deleted Cognitive Services found."
    }
} else {
    Write-Host "      Resource-group account names unknown - purging nothing (shared subscription)."
}

Write-Host ""
Write-Host "[3/3] Clearing local AZD environment state..." -ForegroundColor Yellow
if ($envName -and (Test-Path ".azure\$envName")) {
    $delLocal = Read-Host "Delete local .azure\$envName directory? (yes/no)"
    if ($delLocal -eq "yes") {
        Remove-Item -Recurse -Force ".azure\$envName"
        Write-Host "      Removed .azure\$envName"
    }
}

Write-Host ""
Write-Host "=== Teardown complete ===" -ForegroundColor Green
Write-Host ""
Write-Host "To redeploy from scratch:"
Write-Host "  azd env new <env-name>"
Write-Host "  azd env set AZURE_LOCATION eastus"
Write-Host "  azd env set APIM_PUBLISHER_EMAIL your@email.com"
Write-Host "  azd env set OWNER_EMAIL your@email.com"
Write-Host "  azd up"
