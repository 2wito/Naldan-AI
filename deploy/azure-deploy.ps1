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
    - Model versions, deployment SKUs and quota below (gpt-4.1-mini / text-embedding-3-small)
  Safe to re-run: existing resources in the group are detected and reused.
    - Prices in the Azure Pricing Calculator

.EXAMPLE
  ./deploy/azure-deploy.ps1 -Location swedencentral
#>
param(
  [string]$ResourceGroup = "rg-nadlan-copilot",
  [string]$Location = "swedencentral",       # resource group + Azure OpenAI
  # PostgreSQL + App Service region (kept together: the app queries the DB often).
  # Empty = same as -Location. Use another region if Postgres reports
  # RegionalAllocationFailed (no capacity), e.g. -DataLocation northeurope.
  [string]$DataLocation = "",
  # App Service plan SKU. Free Trial subscriptions often have 0 quota for B1;
  # F1 (Free) works for a demo: sleeps when idle, 60 CPU-minutes/day.
  # Upgrade later: az appservice plan update -n <plan> -g <rg> --sku B1
  [ValidateSet("F1", "B1", "B2", "S1", "P0V3")]
  [string]$AppSku = "B1",
  # Empty = reuse the resources already in the resource group, or generate a new suffix.
  [string]$Suffix = "",

  # Model settings: verify versions/SKUs/quota for your region before running:
  #   az cognitiveservices usage list -l <region> -o table
  # gpt-4o-mini 2024-07-18 can no longer be deployed (deprecated 31/03/2026).
  # gpt-4.1-mini: supports temperature, tools and strict structured outputs.
  # GlobalStandard = Azure may process requests in any region; in production
  # prefer Standard / DataZoneStandard for data residency (quota permitting).
  [string]$ChatModel = "gpt-4.1-mini",
  [string]$ChatModelVersion = "2025-04-14",
  [string]$ChatSku = "GlobalStandard",
  [int]$ChatCapacity = 50,            # thousands of tokens per minute (a web question can use ~8K over its steps)
  # USD per 1M tokens for the chat model (estimates: verify on the Azure pricing page)
  [double]$PriceChatInput = 0.40,
  [double]$PriceChatOutput = 1.60,
  [string]$EmbeddingModel = "text-embedding-3-small",
  [string]$EmbeddingModelVersion = "1",
  [string]$EmbeddingSku = "GlobalStandard",  # swedencentral offers only GlobalStandard/DataZoneStandard
  [int]$EmbeddingCapacity = 10,
  # OCR for scanned files (Azure AI Document Intelligence, S0: every page is read). -SkipOcr to leave it out.
  [switch]$SkipOcr
)

$ErrorActionPreference = "Stop"
# Make a failing `az` call stop the script (PowerShell 7.3+). Without this,
# native command failures are ignored and the script would keep going.
$PSNativeCommandUseErrorActionPreference = $true
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PgAdmin  = "nadlanadmin"
$DbName   = "nadlan"

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Skip($msg) { Write-Host "    already exists, reusing: $msg" -ForegroundColor DarkGray }

# True if the `az ... show` command succeeds (resource exists).
function Test-AzExists([scriptblock]$Show) {
  try { & $Show 2>$null | Out-Null; return $true } catch { return $false }
}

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
if ($PSVersionTable.PSVersion.Major -lt 7) { throw "Run this with PowerShell 7 (pwsh), not Windows PowerShell 5." }
if (-not (Get-Command az -ErrorAction SilentlyContinue)) { throw "Azure CLI not found. Install: winget install -e --id Microsoft.AzureCLI" }
$account = $null
try { $account = az account show --query "{name:name, id:id}" -o json | ConvertFrom-Json } catch { }
if (-not $account) { throw "Not logged in. Run 'az login' first." }

# Re-running? Reuse the suffix of the resources already in the group, so the
# script continues where it stopped instead of creating duplicates.
if (-not $Suffix -and (az group exists --name $ResourceGroup) -eq "true") {
  $existing = az cognitiveservices account list --resource-group $ResourceGroup `
    --query "[?starts_with(name, 'aoai-nadlan-')].name | [0]" -o tsv
  if ($existing) { $Suffix = $existing.Substring("aoai-nadlan-".Length) }
}
if (-not $Suffix) { $Suffix = -join ((97..122) + (48..57) | Get-Random -Count 6 | ForEach-Object { [char]$_ }) }

if (-not $DataLocation) { $DataLocation = $Location }

$OpenAIName = "aoai-nadlan-$Suffix"
# Region in the name when the DB is elsewhere: a failed create in one region keeps
# the plain name reserved there for a while (InvalidResourceLocation).
$PgName     = if ($DataLocation -eq $Location) { "pg-nadlan-$Suffix" } else { "pg-nadlan-$Suffix-$DataLocation" }
$AppName    = "app-nadlan-$Suffix"
$PlanName   = "plan-nadlan-$Suffix"

Write-Host "Subscription: $($account.name)"
Write-Host "Resources: $ResourceGroup + $OpenAIName in $Location; $PgName + $AppName in $DataLocation"
$answer = Read-Host "This creates billable resources. Continue? (yes/no)"
if ($answer -ne "yes") { Write-Host "Aborted."; exit 1 }

# --- 1. Providers + resource group --------------------------------------------
Step "Registering resource providers (no-op if already registered)"
foreach ($ns in "Microsoft.CognitiveServices", "Microsoft.DBforPostgreSQL", "Microsoft.Web") {
  az provider register --namespace $ns --wait --output none
}

Step "Resource group"
az group create --name $ResourceGroup --location $Location --output none

# --- 2. Azure OpenAI + deployments ------------------------------------------
Step "Azure OpenAI account"
if (Test-AzExists { az cognitiveservices account show --name $OpenAIName --resource-group $ResourceGroup }) {
  Skip $OpenAIName
} else {
  az cognitiveservices account create `
    --name $OpenAIName --resource-group $ResourceGroup --location $Location `
    --kind OpenAI --sku S0 --custom-domain $OpenAIName --yes --output none
}

Step "Model deployments (verify versions/SKUs/quota if this fails)"
$deployments = @(
  @{ Name = $ChatModel; Version = $ChatModelVersion; Sku = $ChatSku; Capacity = $ChatCapacity },
  @{ Name = $EmbeddingModel; Version = $EmbeddingModelVersion; Sku = $EmbeddingSku; Capacity = $EmbeddingCapacity }
)
foreach ($d in $deployments) {
  if (Test-AzExists { az cognitiveservices account deployment show --name $OpenAIName --resource-group $ResourceGroup --deployment-name $d.Name }) {
    Skip $d.Name
    continue
  }
  az cognitiveservices account deployment create `
    --name $OpenAIName --resource-group $ResourceGroup `
    --deployment-name $d.Name --model-name $d.Name --model-version $d.Version `
    --model-format OpenAI --sku-name $d.Sku --sku-capacity $d.Capacity --output none
}

$OpenAIEndpoint = az cognitiveservices account show --name $OpenAIName --resource-group $ResourceGroup --query "properties.endpoint" -o tsv
$OpenAIKey      = az cognitiveservices account keys list --name $OpenAIName --resource-group $ResourceGroup --query "key1" -o tsv

# --- 3. PostgreSQL Flexible Server + pgvector -------------------------------
Step "PostgreSQL Flexible Server (Burstable B1ms, PG 16) - takes several minutes"
$PgPassword = New-Password
# --public-access 0.0.0.0 = allow connections from Azure services only (no internet IPs).
# For production use VNet integration / private endpoint instead.
if (Test-AzExists { az postgres flexible-server show --name $PgName --resource-group $ResourceGroup }) {
  # We never stored the old password, so set a new one (it goes only into app settings).
  Skip "$PgName (resetting admin password)"
  az postgres flexible-server update --name $PgName --resource-group $ResourceGroup `
    --admin-password $PgPassword --output none
} else {
  az postgres flexible-server create `
    --name $PgName --resource-group $ResourceGroup --location $DataLocation `
    --tier Burstable --sku-name Standard_B1ms --storage-size 32 --version 16 `
    --admin-user $PgAdmin --admin-password $PgPassword `
    --public-access 0.0.0.0 --yes --output none
}

Step "Database '$DbName'"
# Newer az CLI versions accept --database-name on create only for elastic clusters,
# so the database is created separately.
if (Test-AzExists { az postgres flexible-server db show --resource-group $ResourceGroup --server-name $PgName --name $DbName }) {
  Skip $DbName
} else {
  az postgres flexible-server db create --resource-group $ResourceGroup --server-name $PgName `
    --name $DbName --output none
}

Step "Allow-list the pgvector extension"
az postgres flexible-server parameter set `
  --resource-group $ResourceGroup --server-name $PgName `
  --name azure.extensions --value VECTOR --output none

$DatabaseUrl = "postgresql://${PgAdmin}:${PgPassword}@${PgName}.postgres.database.azure.com:5432/${DbName}?sslmode=require"

# --- 4. App Service: plan + web app + zip deploy -----------------------------
# (`az webapp up` is retired in current az CLI versions; this is the supported flow.)
Step "App Service plan (Linux $AppSku)"
if (Test-AzExists { az appservice plan show --name $PlanName --resource-group $ResourceGroup }) {
  Skip $PlanName
} else {
  az appservice plan create --name $PlanName --resource-group $ResourceGroup `
    --location $DataLocation --sku $AppSku --is-linux --output none
}
# F1 has 1 GB RAM and a daily CPU budget: one worker is enough for a demo.
$Workers = if ($AppSku -eq "F1") { 1 } else { 2 }

Step "Web app (Python 3.12)"
if (Test-AzExists { az webapp show --name $AppName --resource-group $ResourceGroup }) {
  Skip $AppName
} else {
  az webapp create --name $AppName --resource-group $ResourceGroup --plan $PlanName `
    --runtime "PYTHON:3.12" --output none
}

Step "Startup command and app settings (values are not printed)"
az webapp config set --name $AppName --resource-group $ResourceGroup `
  --startup-file "python -m gunicorn -w $Workers -k uvicorn.workers.UvicornWorker -b 0.0.0.0:8000 --timeout 120 app.main:app" `
  --always-on false --output none
# Packages are prebuilt into .python_packages (see below), so App Service does not build:
# the server-side build crashed on F1, and skipping it makes deploys faster too.
# REQUIRE_AUTH is not set here, so re-running never switches auth off once you enabled it.
az webapp config appsettings set --name $AppName --resource-group $ResourceGroup --output none --settings `
  "SCM_DO_BUILD_DURING_DEPLOYMENT=false" `
  "PYTHONPATH=/home/site/wwwroot/.python_packages" `
  "DATABASE_URL=$DatabaseUrl" `
  "AZURE_OPENAI_ENDPOINT=$OpenAIEndpoint" `
  "AZURE_OPENAI_API_KEY=$OpenAIKey" `
  "AZURE_OPENAI_API_VERSION=2024-10-21" `
  "AZURE_OPENAI_CHAT_DEPLOYMENT=$ChatModel" `
  "AZURE_OPENAI_EMBEDDING_DEPLOYMENT=$EmbeddingModel" `
  "PRICE_CHAT_INPUT_PER_M=$PriceChatInput" `
  "PRICE_CHAT_OUTPUT_PER_M=$PriceChatOutput" `
  "DEPLOY_OPENAI_REGION=$Location" `
  "DEPLOY_DB_REGION=$DataLocation"

Step "Packaging the code (app, static, data, requirements.txt only)"
$Stage = Join-Path ([System.IO.Path]::GetTempPath()) "nadlan-deploy-$Suffix"
$Zip = "$Stage.zip"
if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
if (Test-Path $Zip) { Remove-Item $Zip -Force }
New-Item -ItemType Directory $Stage | Out-Null
foreach ($item in @("app", "static", "data", "requirements.txt")) {
  Copy-Item (Join-Path $RepoRoot $item) -Destination $Stage -Recurse
}
Get-ChildItem $Stage -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

Step "Prebuilding Linux packages for Python 3.12 (wheels only, no server-side build)"
python -m pip install --quiet --target (Join-Path $Stage ".python_packages") `
  --platform manylinux2014_x86_64 --python-version 3.12 --implementation cp --only-binary=:all: `
  -r (Join-Path $RepoRoot "requirements.txt")

# .NET's ZipFile writes forward-slash paths, which Linux App Service needs.
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory($Stage, $Zip)

Step "Deploying the code"
# --clean: remove files of earlier deploys (e.g. a half-finished server-side build).
az webapp deploy --name $AppName --resource-group $ResourceGroup `
  --src-path $Zip --type zip --clean true --track-status false --output none

Remove-Item $Stage -Recurse -Force
Remove-Item $Zip -Force
$PgPassword = $null; $OpenAIKey = $null; $DatabaseUrl = $null

$Url = "https://$AppName.azurewebsites.net"
Step "Done"
Write-Host "App:    $Url"
Write-Host "Health: $Url/api/health   (first start ingests the documents; give it a minute)"
Write-Host ""
if (-not $SkipOcr) {
  # Same resource and settings as running deploy/setup-ocr.ps1 on its own.
  & (Join-Path $PSScriptRoot "setup-ocr.ps1") -ResourceGroup $ResourceGroup -AppName $AppName -Location $Location -Force
}

Write-Host "Next steps (see README):"
Write-Host "  1. Portal > $AppName > Authentication > Add identity provider (Microsoft or Google)."
Write-Host "  2. Then: az webapp config appsettings set -n $AppName -g $ResourceGroup --settings REQUIRE_AUTH=true --output none"
Write-Host "  3. Set a Budget alert on the subscription / resource group."
Write-Host "  4. Stop the DB when idle: az postgres flexible-server stop -n $PgName -g $ResourceGroup"
Write-Host "  5. Delete everything:     az group delete -n $ResourceGroup --yes"
