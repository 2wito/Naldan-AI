# Turn on the chat's "search the web" toggle in the deployed app.
# The app connects as an MCP client to a remote search server (default: Tavily's hosted MCP server).
# This script creates nothing in Azure: it only stores your API key in the web app's settings.
#
# 1. Create a free Tavily account and copy your API key (https://app.tavily.com, 1,000 credits a month).
# 2. Run yourself, after `az login`:
#      pwsh -File .\deploy\setup-web-search.ps1
#    The key is read without echo and never printed. -WriteLocalEnv also adds it to your local .env (git-ignored).
# To turn it off again: -Remove
# To test the key that is already saved in the web app (one real search, 1 credit): -Check
param(
  [string]$ResourceGroup = "rg-nadlan-copilot",
  [string]$AppName = "",          # empty = the single app-nadlan-* web app in the group
  [string]$McpUrl = "https://mcp.tavily.com/mcp/",
  [string]$Tool = "tavily_search",
  [switch]$WriteLocalEnv,
  [switch]$Remove,
  [switch]$Check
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
Write-Host "Subscription: $subName"
Write-Host "Web app:      $AppName"

if ($Check) {
  Step "Testing the saved key with one real search (the key is read from the app settings and never printed)"
  $env:WEB_MCP_KEY = az webapp config appsettings list -n $AppName -g $ResourceGroup --query "[?name=='WEB_MCP_KEY'].value | [0]" -o tsv
  $env:WEB_MCP_URL = az webapp config appsettings list -n $AppName -g $ResourceGroup --query "[?name=='WEB_MCP_URL'].value | [0]" -o tsv
  $env:WEB_MCP_TOOL = az webapp config appsettings list -n $AppName -g $ResourceGroup --query "[?name=='WEB_MCP_TOOL'].value | [0]" -o tsv
  if (-not $env:WEB_MCP_KEY) { throw "No WEB_MCP_KEY in the web app settings. Run this script without -Check to add one." }
  $py = Join-Path $RepoRoot ".venv\Scripts\python.exe"
  if (-not (Test-Path $py)) { $py = "python" }
  Push-Location $RepoRoot
  try {
    $env:PYTHONIOENCODING = "utf-8"
    & $py -c "from app import mcp_web; r = mcp_web.search('שכירות ממוצעת שכונת חרוזים רמת גן'); print('OK:', len(r['results']), 'results from', r['server']['host']); [print(' -', x['url']) for x in r['results'][:5]]"
    if ($LASTEXITCODE -ne 0) { throw "The search failed (see the error above)." }
  } finally {
    Pop-Location
    Remove-Item Env:WEB_MCP_KEY, Env:WEB_MCP_URL, Env:WEB_MCP_TOOL -ErrorAction SilentlyContinue
  }
  exit 0
}

if ($Remove) {
  Step "Removing WEB_MCP_KEY (the toggle shows 'not configured')"
  az webapp config appsettings delete -n $AppName -g $ResourceGroup --setting-names WEB_MCP_KEY --output none
  Write-Host "Done. The app restarts in about a minute."
  exit 0
}

Write-Host "MCP server:   $McpUrl (tool $Tool)"
$secure = Read-Host "Paste your API key (not shown)" -AsSecureString
$key = [System.Net.NetworkCredential]::new("", $secure).Password.Trim()
if (-not $key) { throw "No key entered." }

Step "Checking the key against the MCP server (initialize only, no search credits)"
$body = @{ jsonrpc = "2.0"; id = 1; method = "initialize"; params = @{ protocolVersion = "2025-06-18"; capabilities = @{}; clientInfo = @{ name = "nadlan-copilot-setup"; version = "1.0" } } } | ConvertTo-Json -Depth 5 -Compress
try {
  $r = Invoke-WebRequest -Method Post -Uri $McpUrl -Body $body -ContentType "application/json" `
    -Headers @{ Authorization = "Bearer $key"; Accept = "application/json, text/event-stream" } -TimeoutSec 30
  Write-Host "    server answered $($r.StatusCode)" -ForegroundColor DarkGray
} catch {
  $code = $_.Exception.Response.StatusCode.value__
  if ($code -eq 401) { throw "The MCP server rejected the key (401). Check that you copied the whole key." }
  throw "Could not reach the MCP server: $($_.Exception.Message)"
}

Step "Saving to the web app's settings (values are not printed)"
az webapp config appsettings set -n $AppName -g $ResourceGroup --output none --settings `
  "WEB_MCP_URL=$McpUrl" "WEB_MCP_TOOL=$Tool" "WEB_MCP_KEY=$key"

if ($WriteLocalEnv) {
  Step "Writing WEB_MCP_* to your local .env"
  $envFile = Join-Path $RepoRoot ".env"
  $lines = if (Test-Path $envFile) { @(Get-Content $envFile | Where-Object { $_ -notmatch '^WEB_MCP_(URL|KEY|TOOL)=' }) } else { @() }
  $lines += "WEB_MCP_URL=$McpUrl", "WEB_MCP_TOOL=$Tool", "WEB_MCP_KEY=$key"
  Set-Content -Path $envFile -Value $lines -Encoding utf8
}

$key = $null
Write-Host "`nDone. The app restarts in about a minute; then the chat's 'search the web' toggle is available."
