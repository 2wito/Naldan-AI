# One-time setup for .github/workflows/deploy.yml (GitHub Actions -> Azure App Service).
# Creates an Entra app registration whose ONLY right is deploying to this web app
# (Website Contributor on the app), trusted for GitHub OIDC tokens from the repo's
# "production" environment. No password or secret is created.
#
# Run yourself, after `az login`:
#   pwsh -File .\deploy\setup-github-deploy.ps1
param(
  [string]$Repo = "2wito/Naldan-AI",
  [string]$ResourceGroup = "rg-nadlan-copilot",
  [string]$AppName = "app-nadlan-ty4aeo",
  [string]$IdentityName = "github-deploy-nadlan",
  # Shown on the "how it works" page (the full deploy script sets these too).
  [string]$OpenAIRegion = "swedencentral",
  [string]$DbRegion = "northeurope"
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

Step "Checking Azure CLI login and the web app"
$sub = az account show --query "{id:id, tenant:tenantId, name:name}" -o json | ConvertFrom-Json
$appId = az webapp show -n $AppName -g $ResourceGroup --query id -o tsv
Write-Host "Subscription: $($sub.name)"
Write-Host "Web app:      $AppName"
Write-Host "GitHub repo:  $Repo (environment: production)"
$answer = Read-Host "Create an identity that can deploy to this web app only? (yes/no)"
if ($answer -ne "yes") { Write-Host "Aborted."; exit 1 }

Step "App registration '$IdentityName'"
$clientId = az ad app list --display-name $IdentityName --query "[0].appId" -o tsv
if ($clientId) {
  Write-Host "    already exists, reusing" -ForegroundColor DarkGray
} else {
  $clientId = az ad app create --display-name $IdentityName --query appId -o tsv
}
$spExists = $false
try { az ad sp show --id $clientId --output none 2>$null; $spExists = $true } catch {}
if (-not $spExists) { az ad sp create --id $clientId --output none }

Step "Trust GitHub OIDC tokens from $Repo (environment: production)"
# GitHub sends either the classic subject (repo:owner/name:...) or, for newer repos,
# one with immutable IDs (repo:owner@<owner_id>/name@<repo_id>:...). Trust both.
$subjects = [ordered]@{ "github-production" = "repo:${Repo}:environment:production" }
if (Get-Command gh -ErrorAction SilentlyContinue) {
  $ids = gh api "repos/$Repo" --jq '[.owner.id, .id] | @tsv'
  $ownerId, $repoId = $ids -split "`t"
  $owner, $name = $Repo -split "/"
  $subjects["github-production-ids"] = "repo:${owner}@${ownerId}/${name}@${repoId}:environment:production"
}
foreach ($credName in $subjects.Keys) {
  $subject = $subjects[$credName]
  $existing = az ad app federated-credential list --id $clientId --query "[?subject=='$subject'].name" -o tsv
  if ($existing) { Write-Host "    already trusted: $subject" -ForegroundColor DarkGray; continue }
  $cred = @{
    name      = $credName
    issuer    = "https://token.actions.githubusercontent.com"
    subject   = $subject
    audiences = @("api://AzureADTokenExchange")
  } | ConvertTo-Json -Compress
  $credFile = New-TemporaryFile
  Set-Content -Path $credFile -Value $cred -Encoding utf8
  az ad app federated-credential create --id $clientId --parameters "@$credFile" --output none
  Remove-Item $credFile
  Write-Host "    trusted: $subject"
}

Step "Role: Website Contributor on $AppName only"
# A new service principal can take a few seconds to be visible to role assignments.
for ($i = 1; $i -le 6; $i++) {
  try {
    az role assignment create --assignee-object-id (az ad sp show --id $clientId --query id -o tsv) `
      --assignee-principal-type ServicePrincipal --role "Website Contributor" --scope $appId --output none
    break
  } catch {
    if ($i -eq 6) { throw }
    Write-Host "    waiting for the identity to propagate..." -ForegroundColor DarkGray
    Start-Sleep -Seconds 10
  }
}

Step "Region settings for the 'how it works' page"
az webapp config appsettings set -n $AppName -g $ResourceGroup --output none --settings `
  "DEPLOY_OPENAI_REGION=$OpenAIRegion" "DEPLOY_DB_REGION=$DbRegion"

Step "GitHub secrets (IDs only: they are not passwords)"
$values = [ordered]@{
  AZURE_CLIENT_ID       = $clientId
  AZURE_TENANT_ID       = $sub.tenant
  AZURE_SUBSCRIPTION_ID = $sub.id
}
if (Get-Command gh -ErrorAction SilentlyContinue) {
  foreach ($k in $values.Keys) { gh secret set $k --repo $Repo --body $values[$k] }
  Write-Host "Set AZURE_CLIENT_ID, AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID on $Repo"
} else {
  Write-Host "GitHub CLI not found. Add these in GitHub > Settings > Secrets and variables > Actions:"
  $values.GetEnumerator() | ForEach-Object { Write-Host "  $($_.Key) = $($_.Value)" }
}

Step "Done"
Write-Host "Every push to main that changes app/, static/, data/ or requirements.txt now tests and deploys."
Write-Host "Watch it: https://github.com/$Repo/actions"
