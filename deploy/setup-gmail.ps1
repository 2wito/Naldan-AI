# Send the chat summaries from a regular Gmail mailbox instead of Azure's azurecomm.net address,
# which mail providers often put in spam. Mail from gmail.com is signed by Google (SPF/DKIM/DMARC).
#
# Before running (once, in the browser):
#   1. Open a new Gmail account for the site (recommended: not your personal mailbox).
#   2. Turn on 2-Step Verification for it: https://myaccount.google.com/security
#   3. Create an app password: https://myaccount.google.com/apppasswords  (16 letters)
#
# The script asks for the address and the app password (hidden while you type), checks the login with
# smtp.gmail.com, and writes both straight into the web app's settings. Nothing is printed or saved locally.
# Creates nothing in Azure. Gmail sends up to about 500 mails a day; the app allows 40 an hour.
#
# Run yourself, after `az login`:
#   pwsh -File .\deploy\setup-gmail.ps1
# Back to Azure's sender: pwsh -File .\deploy\setup-gmail.ps1 -Off
param(
  [string]$ResourceGroup = "rg-nadlan-copilot",
  [string]$AppName = "",          # empty = the single app-nadlan-* web app in the group
  [switch]$Off
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true
$RepoRoot = Split-Path -Parent $PSScriptRoot

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

Step "Checking Azure CLI login and the web app"
az account show --query name -o tsv | Out-Null
if (-not $AppName) {
  $apps = @(az webapp list -g $ResourceGroup --query "[?starts_with(name, 'app-nadlan-')].name" -o tsv)
  if ($apps.Count -ne 1) { throw "Found $($apps.Count) app-nadlan-* web apps in $ResourceGroup. Pass -AppName." }
  $AppName = $apps[0]
}
Write-Host "Web app: $AppName"

if ($Off) {
  az webapp config appsettings delete -n $AppName -g $ResourceGroup --setting-names MAIL_SMTP_USER MAIL_SMTP_PASSWORD --output none
  Write-Host "Done: the site sends through Azure Communication Services again (if it is set up)."
  exit 0
}

$user = (Read-Host "Gmail address for the site (e.g. nadlan.copilot.demo@gmail.com)").Trim()
if ($user -notmatch '^[^@\s]+@(gmail|googlemail)\.com$') { throw "Expected a @gmail.com address." }
$secure = Read-Host "App password (16 letters, hidden)" -AsSecureString
$pass = [System.Net.NetworkCredential]::new("", $secure).Password -replace '\s', ''
if ($pass.Length -ne 16) { throw "An app password has 16 letters. Create one at https://myaccount.google.com/apppasswords" }

Step "Checking the login with smtp.gmail.com"
$py = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
$env:NADLAN_G_USER = $user
$env:NADLAN_G_PASS = $pass
try {
  & $py -c "import os, smtplib, ssl; s = smtplib.SMTP('smtp.gmail.com', 587, timeout=30); s.starttls(context=ssl.create_default_context()); s.login(os.environ['NADLAN_G_USER'], os.environ['NADLAN_G_PASS']); s.quit(); print('    login ok')"
} catch {
  throw "Gmail refused the login. Check 2-Step Verification and create a new app password."
} finally {
  Remove-Item Env:NADLAN_G_USER, Env:NADLAN_G_PASS -ErrorAction SilentlyContinue
}

Step "Web app settings (values are not printed)"
$body = Join-Path ([System.IO.Path]::GetTempPath()) "gmail-settings-$AppName.json"
@(
  @{ name = "MAIL_SMTP_USER"; value = $user; slotSetting = $false },
  @{ name = "MAIL_SMTP_PASSWORD"; value = $pass; slotSetting = $false }
) | ConvertTo-Json | Set-Content -Path $body -Encoding utf8
try { az webapp config appsettings set -n $AppName -g $ResourceGroup --settings "@$body" --output none }
finally { Remove-Item $body -ErrorAction SilentlyContinue; $pass = $null }

Write-Host "`nDone. Summaries are now sent from $user. The site restarts in about a minute."
Write-Host "The 'לוגים' tab shows each mail as mail.sent with via=smtp."
