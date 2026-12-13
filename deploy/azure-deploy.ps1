<#
.SYNOPSIS
  Deploy Nadlan Copilot to Azure: Azure OpenAI + PostgreSQL Flexible Server (pgvector) + App Service.

.DESCRIPTION
  YOU run this yourself. It creates billable resources.
  Prerequisites: Azure CLI (az), `az login`, a subscription with Azure OpenAI access.
  Secrets (DB password, OpenAI key) are generated or fetched into variables and written
  straight into App Service settings. They are never printed.

  VERIFY BEFORE RUNNING (these change over time):
    - Model availability in the region:  az cognitiveservices model list -l <region> -o table
    - Model versions and deployment SKUs below (gpt-4o-mini / text-embedding-3-small)
    - Prices in the Azure Pricing Calculator

.EXAMPLE
  ./deploy/azure-deploy.ps1 -Location swedencentral
#>
param(
  [string]$ResourceGroup = "rg-nadlan-copilot",
  [string]$Location = "swedencentral",
  [string]$Suffix = (-join ((97..122) + (48..57) | Get-Random -Count 6 | ForEach-Object { [char]$_ })),

  # Model settings: verify versions/SKUs for your region before running.
  [string]$ChatModel = "gpt-4o-mini",
  [string]$ChatModelVersion = "2024-07-18",
  [string]$ChatSku = "GlobalStandard",
  [int]$ChatCapacity = 10,            # thousands of tokens per minute
  [string]$EmbeddingModel = "text-embedding-3-small",
  [string]$EmbeddingModelVersion = "1",
  [string]$EmbeddingSku = "Standard",
  [int]$EmbeddingCapacity = 10
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot

$OpenAIName = "aoai-nadlan-$Suffix"
$PgName     = "pg-nadlan-$Suffix"
$AppName    = "app-nadlan-$Suffix"
$PlanName   = "plan-nadlan-$Suffix"
$PgAdmin    = "nadlanadmin"
$DbName     = "nadlan"

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

function New-Password {
  # Alphanumeric only (safe inside a connection URL), with upper, lower and digits.
  $chars = [char[]]"ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
  $bytes = [byte[]]::new(28)
  [System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
  $body = -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
  return "Aa1" + $body
}

# --- 0. Preconditions --------------------------------------------------------
Step "Checking Azure CLI login"
$account = az account show --query "{name:name, id:id}" -o json | ConvertFrom-Json
if (-not $account) { throw "Run 'az login' first." }
Write-Host "Subscription: $($account.name)"
Write-Host "Resources: $ResourceGroup / $OpenAIName / $PgName / $AppName in $Location"
$answer = Read-Host "This creates billable resources. Continue? (yes/no)"
if ($answer -ne "yes") { Write-Host "Aborted."; exit 1 }

# --- 1. Resource group -------------------------------------------------------
Step "Resource group"
az group create --name $ResourceGroup --location $Location --output none

# --- 2. Azure OpenAI + deployments ------------------------------------------
Step "Azure OpenAI account"
az cognitiveservices account create `
  --name $OpenAIName --resource-group $ResourceGroup --location $Location `
  --kind OpenAI --sku S0 --custom-domain $OpenAIName --yes --output none

Step "Model deployments (verify versions/SKUs if this fails)"
az cognitiveservices account deployment create `
  --name $OpenAIName --resource-group $ResourceGroup `
  --deployment-name $ChatModel --model-name $ChatModel --model-version $ChatModelVersion `
  --model-format OpenAI --sku-name $ChatSku --sku-capacity $ChatCapacity --output none
az cognitiveservices account deployment create `
  --name $OpenAIName --resource-group $ResourceGroup `
  --deployment-name $EmbeddingModel --model-name $EmbeddingModel --model-version $EmbeddingModelVersion `
  --model-format OpenAI --sku-name $EmbeddingSku --sku-capacity $EmbeddingCapacity --output none

$OpenAIEndpoint = az cognitiveservices account show --name $OpenAIName --resource-group $ResourceGroup --query "properties.endpoint" -o tsv
$OpenAIKey      = az cognitiveservices account keys list --name $OpenAIName --resource-group $ResourceGroup --query "key1" -o tsv

# --- 3. PostgreSQL Flexible Server + pgvector -------------------------------
Step "PostgreSQL Flexible Server (Burstable B1ms, PG 16) - takes several minutes"
$PgPassword = New-Password
# --public-access 0.0.0.0 = allow connections from Azure services only (no internet IPs).
# For production use VNet integration / private endpoint instead.
az postgres flexible-server create `
  --name $PgName --resource-group $ResourceGroup --location $Location `
  --tier Burstable --sku-name Standard_B1ms --storage-size 32 --version 16 `
  --admin-user $PgAdmin --admin-password $PgPassword `
  --public-access 0.0.0.0 --database-name $DbName --yes --output none

Step "Allow-list the pgvector extension"
az postgres flexible-server parameter set `
  --resource-group $ResourceGroup --server-name $PgName `
  --name azure.extensions --value VECTOR --output none

$DatabaseUrl = "postgresql://${PgAdmin}:${PgPassword}@${PgName}.postgres.database.azure.com:5432/${DbName}?sslmode=require"

# --- 4. App Service (code deploy with az webapp up) -------------------------
Step "Staging a clean copy of the code (no .venv, .env, tests)"
$Stage = Join-Path ([System.IO.Path]::GetTempPath()) "nadlan-deploy-$Suffix"
if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
New-Item -ItemType Directory $Stage | Out-Null
foreach ($item in @("app", "static", "data", "requirements.txt")) {
  Copy-Item (Join-Path $RepoRoot $item) -Destination $Stage -Recurse
}

Step "App Service B1, Python 3.12 (az webapp up)"
Push-Location $Stage
try {
  az webapp up --name $AppName --resource-group $ResourceGroup --plan $PlanName `
    --location $Location --sku B1 --runtime "PYTHON:3.12" --output none
} finally {
  Pop-Location
}

Step "Startup command and app settings (values are not printed)"
az webapp config set --name $AppName --resource-group $ResourceGroup `
  --startup-file "gunicorn -w 2 -k uvicorn.workers.UvicornWorker -b 0.0.0.0:8000 --timeout 120 app.main:app" `
  --output none
az webapp config appsettings set --name $AppName --resource-group $ResourceGroup --output none --settings `
  "SCM_DO_BUILD_DURING_DEPLOYMENT=true" `
  "DATABASE_URL=$DatabaseUrl" `
  "AZURE_OPENAI_ENDPOINT=$OpenAIEndpoint" `
  "AZURE_OPENAI_API_KEY=$OpenAIKey" `
  "AZURE_OPENAI_API_VERSION=2024-10-21" `
  "AZURE_OPENAI_CHAT_DEPLOYMENT=$ChatModel" `
  "AZURE_OPENAI_EMBEDDING_DEPLOYMENT=$EmbeddingModel" `
  "REQUIRE_AUTH=false"
az webapp config set --name $AppName --resource-group $ResourceGroup --always-on false --output none
az webapp restart --name $AppName --resource-group $ResourceGroup --output none

Remove-Item $Stage -Recurse -Force
$PgPassword = $null; $OpenAIKey = $null; $DatabaseUrl = $null

$Url = "https://$AppName.azurewebsites.net"
Step "Done"
Write-Host "App:    $Url"
Write-Host "Health: $Url/api/health   (first start ingests the documents; give it a minute)"
Write-Host ""
Write-Host "Next steps (see README):"
Write-Host "  1. Portal > $AppName > Authentication > Add identity provider (Microsoft or Google)."
Write-Host "  2. Then: az webapp config appsettings set -n $AppName -g $ResourceGroup --settings REQUIRE_AUTH=true --output none"
Write-Host "  3. Set a Budget alert on the subscription / resource group."
Write-Host "  4. Stop the DB when idle: az postgres flexible-server stop -n $PgName -g $ResourceGroup"
Write-Host "  5. Delete everything:     az group delete -n $ResourceGroup --yes"
