# Add OCR to the deployed app: creates an Azure AI Document Intelligence resource and
# writes its endpoint and key straight into the web app's settings (never printed).
# Default tier S0: every page of a file is read (about $1.50 per 1,000 pages, verify on the
# Azure pricing page). -Sku F0 is free (500 pages a month) but reads only the first 2 pages of each file.
#
# Run yourself, after `az login`:
#   pwsh -File .\deploy\setup-ocr.ps1
# Optional: -WriteLocalEnv also adds the endpoint and key to your local .env (git-ignored),
# so OCR works when you run the app on your own computer too.
param(
  [string]$ResourceGroup = "rg-nadlan-copilot",
  [string]$AppName = "",          # empty = the single app-nadlan-* web app in the group
  [string]$Location = "swedencentral",
  [ValidateSet("F0", "S0")]
  [string]$Sku = "S0",
  [switch]$WriteLocalEnv,
  [switch]$Force                  # no confirmation prompt (used by azure-deploy.ps1)
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true
$RepoRoot = Split-Path -Parent $PSScriptRoot

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

Step "Checking Azure CLI login and the web app"
$subName = az account show --query name -o tsv
if (-not $AppName) {
  $apps = @(az webapp list -g $ResourceGroup --query "[?starts_with(name, 'app-nadlan-')].name" -o tsv)
  if ($apps.Count -ne 1) { throw "Found $($apps.Count) app-nadlan-* web apps in $ResourceGroup. Pass -AppName." }
  $AppName = $apps[0]
}
$suffix = $AppName -replace '^app-nadlan-', ''
$Name = "docintel-nadlan-$suffix"
Write-Host "Subscription: $subName"
Write-Host "Resource:     $Name (Document Intelligence, $Sku) in $Location"
Write-Host "Web app:      $AppName (settings DOCINTEL_ENDPOINT / DOCINTEL_KEY, values not printed)"
if (-not $Force) {
  $note = if ($Sku -eq "F0") { "free tier, first 2 pages per file" } else { "billed per page, about `$1.50 per 1,000 pages" }
  $answer = Read-Host "Create it ($note)? (yes/no)"
  if ($answer -ne "yes") { Write-Host "Aborted."; exit 1 }
}

Step "Document Intelligence resource"
$exists = $false
try { az cognitiveservices account show -n $Name -g $ResourceGroup --output none 2>$null; $exists = $true } catch {}
if ($exists) {
  Write-Host "    already exists, reusing: $Name" -ForegroundColor DarkGray
  $current = az cognitiveservices account show -n $Name -g $ResourceGroup --query sku.name -o tsv
  if ($current -ne $Sku) {
    Write-Host "    changing tier $current -> $Sku"
    az cognitiveservices account update -n $Name -g $ResourceGroup --sku $Sku --output none
  }
} else {
  try {
    # --custom-domain gives the resource its own endpoint (https://<name>.cognitiveservices.azure.com/)
    az cognitiveservices account create -n $Name -g $ResourceGroup -l $Location `
      --kind FormRecognizer --sku $Sku --custom-domain $Name --yes --output none
  } catch {
    if ($Sku -eq "F0") {
      Write-Host "Creating the free tier failed. A subscription may have only one F0 Document Intelligence resource." -ForegroundColor Yellow
      Write-Host "Run again with -Sku S0." -ForegroundColor Yellow
    }
    throw
  }
}
$endpoint = az cognitiveservices account show -n $Name -g $ResourceGroup --query properties.endpoint -o tsv
$key = az cognitiveservices account keys list -n $Name -g $ResourceGroup --query key1 -o tsv

Step "Web app settings (values are not printed; the app restarts)"
$price = if ($Sku -eq "F0") { "0" } else { "1.50" }
az webapp config appsettings set -n $AppName -g $ResourceGroup --output none --settings `
  "DOCINTEL_ENDPOINT=$endpoint" "DOCINTEL_KEY=$key" "DEPLOY_OCR_REGION=$Location" "PRICE_OCR_PER_1K_PAGES=$price"

if ($WriteLocalEnv) {
  Step "Local .env"
  $envFile = Join-Path $RepoRoot ".env"
  $lines = if (Test-Path $envFile) { @(Get-Content $envFile | Where-Object { $_ -notmatch '^(DOCINTEL_ENDPOINT|DOCINTEL_KEY)=' }) } else { @() }
  $lines += "DOCINTEL_ENDPOINT=$endpoint", "DOCINTEL_KEY=$key"
  Set-Content -Path $envFile -Value $lines -Encoding utf8
  Write-Host "    wrote DOCINTEL_ENDPOINT and DOCINTEL_KEY to .env (git-ignored)"
}

Step "Done"
Write-Host "Scanned PDFs and photos (JPG/PNG) are now read with OCR on https://$AppName.azurewebsites.net"
Write-Host "Give the app a minute to restart, then try the 'load sample files' button: it includes a scanned file."
