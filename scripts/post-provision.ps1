# Post-provision hook — Public Health RFP POC (Windows / PowerShell)
# Equivalent to scripts/post-provision.sh
param()
$ErrorActionPreference = 'Stop'

# Safe azd env accessor — see lib-env.ps1 for why the direct
# `$v = azd env get-value KEY` pattern breaks with azd 1.30's stdout error text.
. "$(Join-Path $PSScriptRoot 'lib-env.ps1')"

Write-Host "=== Post-provision: Public Health RFP POC ==="

# Resolve AZD environment variables
$ACCOUNT          = Get-AzdEnvValue AZURE_STORAGE_ACCOUNT
$SEARCH_ENDPOINT  = Get-AzdEnvValue AZURE_SEARCH_ENDPOINT
$OPENAI_ENDPOINT  = Get-AzdEnvValue AZURE_OPENAI_ENDPOINT
$APPINSIGHTS_CONN = Get-AzdEnvValue APPLICATIONINSIGHTS_CONNECTION_STRING
$FOUNDRY_PROJECT  = Get-AzdEnvValue AZURE_AI_FOUNDRY_PROJECT_NAME
$MONTHLY_BUDGET_USD = Get-AzdEnvValue MONTHLY_BUDGET_USD 2500
$CONTAINER        = "rfp-corpus"

# The storage account and endpoints are required by the upload/ingestion
# steps: when missing, print a clear error per key and skip those steps
# instead of running az commands with empty values (mirrors post-provision.sh).
$requiredOk = $true
foreach ($pair in @(
        @('AZURE_STORAGE_ACCOUNT', $ACCOUNT),
        @('AZURE_SEARCH_ENDPOINT', $SEARCH_ENDPOINT),
        @('AZURE_OPENAI_ENDPOINT', $OPENAI_ENDPOINT))) {
    if ([string]::IsNullOrWhiteSpace($pair[1])) {
        Write-Host "ERROR: azd env value '$($pair[0])' is not set — set it with 'azd env set $($pair[0]) <value>' and re-run."
        $requiredOk = $false
    }
}

Write-Host ""
Write-Host "[1/6] Uploading sample RFPs to blob storage: $ACCOUNT/$CONTAINER"
if (-not $requiredOk) {
    Write-Host "      Skipped - required azd env values missing (see ERROR above)"
} elseif (Test-Path "data/sample-rfps") {
    az storage blob upload-batch `
        --account-name $ACCOUNT `
        --destination  $CONTAINER `
        --source       "data/sample-rfps" `
        --pattern      "*.md" `
        --auth-mode    key `
        --overwrite `
        --output none
} else {
    Write-Host "      WARNING: data/sample-rfps not found — skipping"
}

Write-Host "[2/6] Uploading eval examples to golden-dataset container"
if (-not $requiredOk) {
    Write-Host "      Skipped - required azd env values missing (see ERROR above)"
} elseif (Test-Path "data/eval-examples") {
    az storage blob upload-batch `
        --account-name $ACCOUNT `
        --destination  "golden-dataset" `
        --source       "data/eval-examples" `
        --pattern      "*.json" `
        --auth-mode    key `
        --overwrite `
        --output none
} else {
    Write-Host "      WARNING: data/eval-examples not found — skipping"
}

Write-Host "[3/6] Creating AI Search index and running ingestion pipeline"
if (-not $requiredOk) {
    Write-Host "      Skipped - required azd env values missing (see ERROR above)"
} elseif (-not (Test-Path "src/ingestion/create_index.py")) {
    Write-Host "      WARNING: src/ingestion/create_index.py not found — skipping ingestion"
} else {
    $env:AZURE_SEARCH_ENDPOINT  = $SEARCH_ENDPOINT
    $env:AZURE_OPENAI_ENDPOINT  = $OPENAI_ENDPOINT
    $env:AZURE_STORAGE_ACCOUNT  = $ACCOUNT

    # CLI user lacks data-plane RBAC on Search and OpenAI — fetch keys via ARM.
    # Without the resource group these lookups would resolve nothing meaningful,
    # so skip the step with a clear message (mirrors post-provision.sh).
    $RESOURCE_GROUP  = Get-AzdEnvValue AZURE_RESOURCE_GROUP
    if ([string]::IsNullOrWhiteSpace($RESOURCE_GROUP)) {
        Write-Host "      ERROR: AZURE_RESOURCE_GROUP not set — cannot fetch keys for ingestion"
    } else {
        $SEARCH_SERVICE  = ($SEARCH_ENDPOINT -replace "https://","") -split "\." | Select-Object -First 1
        $OPENAI_RESOURCE = ($OPENAI_ENDPOINT -replace "https://","") -split "\." | Select-Object -First 1

        $env:AZURE_SEARCH_ADMIN_KEY = (az search admin-key show `
            --resource-group $RESOURCE_GROUP `
            --service-name $SEARCH_SERVICE `
            --query primaryKey -o tsv)
        $env:AZURE_OPENAI_API_KEY = (az cognitiveservices account keys list `
            --resource-group $RESOURCE_GROUP `
            --name $OPENAI_RESOURCE `
            --query key1 -o tsv)

        Write-Host "      Installing ingestion dependencies..."
        pip install --target "$env:TEMP\aphl-ingest-deps" -r src/ingestion/requirements.txt -q 2>$null
        if ($LASTEXITCODE -ne 0) {
            pip install --target "$env:TEMP\aphl-ingest-deps" -r src/ingestion/requirements.txt -q
        }

        $env:PYTHONPATH = "$env:TEMP\aphl-ingest-deps;$PWD\src\ingestion"
        python src/ingestion/create_index.py
        python src/ingestion/pipeline.py
    }
}

Write-Host "[4/6] Setting up AI Foundry connections"
if ($FOUNDRY_PROJECT) {
    Write-Host "      AI Foundry project: $FOUNDRY_PROJECT"
    $endpoint = Get-AzdEnvValue AZURE_AI_FOUNDRY_PROJECT_ENDPOINT
    if ($endpoint) { azd env set AZURE_AI_FOUNDRY_PROJECT_ENDPOINT $endpoint }
    Write-Host "      OK AI Foundry environment vars set"
} else {
    Write-Host "      WARNING: AZURE_AI_FOUNDRY_PROJECT_NAME not found — skipping Foundry setup"
}

Write-Host "[5/6] Fabric setup"
# NOTE: this Windows path has not been updated to match post-provision.sh's
# idempotent, auto-provisioning Fabric setup (added 2026-08-28) -- it still
# only checks whether FABRIC_WORKSPACE_ID is cached, and does not re-wire the
# container's env vars or self-heal after a teardown. Run fabric/setup.py
# manually (see scripts/post-provision.sh's [5/9] step for the full
# idempotent flow this should eventually mirror) or use the bash script via
# WSL/Git Bash for the automated path.
$FABRIC_WORKSPACE = Get-AzdEnvValue FABRIC_WORKSPACE_ID
if ($FABRIC_WORKSPACE) {
    Write-Host "      Fabric workspace already provisioned: $FABRIC_WORKSPACE"
} else {
    Write-Host "      INFO: Fabric not provisioned yet."
    Write-Host "      To provision, run:"
    Write-Host "        python fabric/setup.py ``"
    Write-Host "          --workspace-name pubhealth-rfp-poc ``"
    Write-Host "          --sharepoint-site-id <YOUR_SITE_ID> ``"
    Write-Host "          --tenant-id <YOUR_TENANT_ID> ``"
    Write-Host "          --api-managed-identity-principal-id <YOUR_IDENTITY_PRINCIPAL_ID>"
}

Write-Host "[6/6] Writing .env file from AZD environment"
# The retired AZURE_OPENAI_O3_DEPLOYMENT=o3-mini line was removed — nothing in
# src/ reads it. MONTHLY_BUDGET_USD mirrors the azd env value (the same one
# infra/main.bicepparam reads at provision time) with the 2500 default.
@"
AZURE_SEARCH_ENDPOINT=$SEARCH_ENDPOINT
AZURE_OPENAI_ENDPOINT=$OPENAI_ENDPOINT
AZURE_OPENAI_GPT_DEPLOYMENT=gpt-6-sol
AZURE_OPENAI_MINI_DEPLOYMENT=gpt-6-luna
AZURE_OPENAI_EMBEDDING_DEPLOYMENT=text-embedding-3-small
APPLICATIONINSIGHTS_CONNECTION_STRING=$APPINSIGHTS_CONN
ORCHESTRATOR_URL=http://localhost:5001
MONTHLY_BUDGET_USD=$MONTHLY_BUDGET_USD
BUDGET_WARN_THRESHOLD=0.80
BUDGET_CRITICAL_THRESHOLD=0.95
"@ | Set-Content -Path ".env" -Encoding UTF8
Write-Host "      .env written (do not commit — already in .gitignore)"

Write-Host ""
Write-Host "=== Post-provision complete ==="
Write-Host ""
Write-Host "Next steps:"
Write-Host "  1. Run Fabric provisioning:  python fabric/setup.py ..."
Write-Host "  2. Start orchestrator:       cd src/orchestrator; dotnet run"
Write-Host "  3. Start API:                cd src/api; uvicorn main:app --reload"
Write-Host "  4. Run tests:                cd tests; pip install -r requirements-test.txt; pytest -v"
