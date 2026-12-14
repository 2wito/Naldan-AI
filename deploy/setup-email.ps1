# Lets the site send chat summaries by e-mail: creates Azure Communication Services (Email) with a free
# Azure-managed sender domain (DoNotReply@<random>.azurecomm.net), and writes the connection string and the
# sender address straight into the web app's settings (never printed).
#
# Cost: the resources themselves are free; each e-mail is billed (about $0.00025 per mail, verify on the Azure
# pricing page). An Azure-managed domain has low sending limits, which is enough for a demo.
# The app adds its own limits: 5 mails per user per hour, 40 per hour for the whole site.
#
# Run yourself, after `az login`:
#   pwsh -File .\deploy\setup-email.ps1
param(
  [string]$ResourceGroup = "rg-nadlan-copilot",
  [string]$AppName = "",          # empty = the single app-nadlan-* web app in the group
  [ValidateSet("Europe", "United States", "UK", "Switzerland", "Norway", "France", "Germany")]
  [string]$DataLocation = "Europe"
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

Step "Checking Azure CLI login and the web app"
$subName = az account show --query name -o tsv
if (-not $AppName) {
  $apps = @(az webapp list -g $ResourceGroup --query "[?starts_with(name, 'app-nadlan-')].name" -o tsv)
  if ($apps.Count -ne 1) { throw "Found $($apps.Count) app-nadlan-* web apps in $ResourceGroup. Pass -AppName." }
  $AppName = $apps[0]
}
$suffix = $AppName -replace '^app-nadlan-', ''
$EmailService = "ecs-nadlan-$suffix"
$CommService = "acs-nadlan-$suffix"
$Domain = "AzureManagedDomain"
Write-Host "Subscription:  $subName"
Write-Host "Email service: $EmailService (Azure-managed domain) and $CommService, data in $DataLocation"
Write-Host "Web app:       $AppName (settings MAIL_CONNECTION_STRING / MAIL_SENDER, values not printed)"
$answer = Read-Host "Create them (free resources, each e-mail is billed)? (yes/no)"
if ($answer -ne "yes") { Write-Host "Aborted."; exit 1 }

Step "Resource provider and CLI extension"
az provider register --namespace Microsoft.Communication --wait --output none
az extension add --name communication --upgrade --only-show-errors --output none

function Test-Exists([scriptblock]$show) {
  try { & $show 2>$null | Out-Null; return $true } catch { return $false }
}

Step "Email Communication Service"
if (Test-Exists { az communication email show --email-service-name $EmailService -g $ResourceGroup --output none }) {
  Write-Host "    already exists, reusing: $EmailService" -ForegroundColor DarkGray
} else {
  az communication email create --email-service-name $EmailService -g $ResourceGroup `
    --location global --data-location $DataLocation --output none
}

Step "Azure-managed sender domain (a few minutes)"
if (Test-Exists { az communication email domain show --domain-name $Domain --email-service-name $EmailService -g $ResourceGroup --output none }) {
  Write-Host "    already exists, reusing" -ForegroundColor DarkGray
} else {
  az communication email domain create --domain-name $Domain --email-service-name $EmailService -g $ResourceGroup `
    --location global --domain-management AzureManaged --output none
}
$domainId = az communication email domain show --domain-name $Domain --email-service-name $EmailService -g $ResourceGroup --query id -o tsv
$senderDomain = az communication email domain show --domain-name $Domain --email-service-name $EmailService -g $ResourceGroup --query mailFromSenderDomain -o tsv
if (-not $senderDomain) { throw "The domain has no sender address yet. Wait a minute and run this again." }

Step "Communication Service, linked to the domain"
if (Test-Exists { az communication show --name $CommService -g $ResourceGroup --output none }) {
  Write-Host "    already exists, reusing: $CommService" -ForegroundColor DarkGray
  az communication update --name $CommService -g $ResourceGroup --linked-domains $domainId --output none
} else {
  az communication create --name $CommService -g $ResourceGroup --location global `
    --data-location $DataLocation --linked-domains $domainId --output none
}

Step "Web app settings (values are not printed)"
$conn = az communication list-key --name $CommService -g $ResourceGroup --query primaryConnectionString -o tsv
$sender = "DoNotReply@$senderDomain"
$body = Join-Path ([System.IO.Path]::GetTempPath()) "mail-settings-$AppName.json"
@(
  @{ name = "MAIL_CONNECTION_STRING"; value = $conn; slotSetting = $false },
  @{ name = "MAIL_SENDER"; value = $sender; slotSetting = $false }
) | ConvertTo-Json | Set-Content -Path $body -Encoding utf8
try { az webapp config appsettings set -n $AppName -g $ResourceGroup --settings "@$body" --output none }
finally { Remove-Item $body -ErrorAction SilentlyContinue }

Write-Host "`nDone. Mails are sent from $sender. The site restarts in about a minute."
Write-Host "Try it: chat > 'שליחת סיכום למייל'. If a mail does not arrive, check the spam folder and the 'לוגים' tab (mail.*)."
