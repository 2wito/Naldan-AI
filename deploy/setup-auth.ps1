# Finish App Service Authentication (Easy Auth) for the deployed app, after you added an identity
# provider in the portal (App Service > Authentication > Add identity provider > Microsoft).
#
# What it does (creates nothing):
#   1. Checks that Easy Auth is on.
#   2. Leaves /api/health open (excludedPaths), so the GitHub deploy's health check is not sent to the login page.
#   3. Sets REQUIRE_AUTH=true: the app then trusts the X-MS-CLIENT-PRINCIPAL-* headers Easy Auth adds,
#      and keeps chat history per signed-in user.
#
# Run yourself, after `az login`:
#   pwsh -File .\deploy\setup-auth.ps1
# Undo the app side only: pwsh -File .\deploy\setup-auth.ps1 -Off   (Easy Auth itself is turned off in the portal)
param(
  [string]$ResourceGroup = "rg-nadlan-copilot",
  [string]$AppName = "",          # empty = the single app-nadlan-* web app in the group
  [string[]]$OpenPaths = @("/api/health"),
  [switch]$Off
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

Step "Checking Azure CLI login and the web app"
$sub = az account show --query id -o tsv
if (-not $AppName) {
  $apps = @(az webapp list -g $ResourceGroup --query "[?starts_with(name, 'app-nadlan-')].name" -o tsv)
  if ($apps.Count -ne 1) { throw "Found $($apps.Count) app-nadlan-* web apps in $ResourceGroup. Pass -AppName." }
  $AppName = $apps[0]
}
Write-Host "Web app: $AppName"

if ($Off) {
  Step "REQUIRE_AUTH=false"
  az webapp config appsettings set -n $AppName -g $ResourceGroup --settings REQUIRE_AUTH=false --output none
  Write-Host "Done. Turn Easy Auth off in the portal too (Authentication > Edit > App Service authentication: Disabled)."
  exit 0
}

$uri = "/subscriptions/$sub/resourceGroups/$ResourceGroup/providers/Microsoft.Web/sites/$AppName/config/authsettingsV2?api-version=2023-12-01"
$cfg = az rest --method get --uri $uri | ConvertFrom-Json -AsHashtable
if (-not $cfg.properties.platform.enabled) {
  throw "Easy Auth is not on yet. Portal: $AppName > Authentication > Add identity provider > Microsoft, then run this again."
}
$providers = @($cfg.properties.identityProviders.Keys | Where-Object { $cfg.properties.identityProviders[$_].enabled })
Write-Host "Easy Auth is on. Providers: $($providers -join ', ')"

Step "Leaving open: $($OpenPaths -join ', ')"
$g = $cfg.properties.globalValidation
$current = @($g.excludedPaths | Where-Object { $_ })
$wanted = @($current + $OpenPaths | Select-Object -Unique)
if (@(Compare-Object $current $wanted).Count -eq 0) {
  Write-Host "    already open" -ForegroundColor DarkGray
} else {
  $g.excludedPaths = $wanted
  $body = Join-Path ([System.IO.Path]::GetTempPath()) "authsettingsV2-$AppName.json"
  @{ properties = $cfg.properties } | ConvertTo-Json -Depth 30 | Set-Content -Path $body -Encoding utf8
  try { az rest --method put --uri $uri --body "@$body" --output none } finally { Remove-Item $body -ErrorAction SilentlyContinue }
}

Step "REQUIRE_AUTH=true (the app restarts in about a minute)"
az webapp config appsettings set -n $AppName -g $ResourceGroup --settings REQUIRE_AUTH=true --output none

Write-Host "`nDone. Check: https://$AppName.azurewebsites.net/api/health should answer without a login page."
