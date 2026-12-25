<#
.SYNOPSIS
    One-click deploy AgomTradePro to VPS via git-clone.
.DESCRIPTION
    Reads all config from environment variables, creates a temp password file,
    calls the remote build/deploy script, and cleans up.
    Celery is enabled by default. Use -DisableCelery to opt out.
    Supports optional flags: -IncludeSqlite, -PreserveDataCenterCatalog,
    -DisableCelery, -Upgrade, -BuildTimeoutSeconds.
.EXAMPLE
    .\scripts\deploy-vps.ps1
    .\scripts\deploy-vps.ps1 -DisableCelery
    .\scripts\deploy-vps.ps1 -IncludeSqlite
    .\scripts\deploy-vps.ps1 -PreserveDataCenterCatalog
    .\scripts\deploy-vps.ps1 -Upgrade
    .\scripts\deploy-vps.ps1 -BuildTimeoutSeconds 5400
#>
param(
    [switch]$IncludeSqlite,
    [switch]$PreserveDataCenterCatalog,
    [switch]$EnableCelery,
    [switch]$DisableCelery,
    [switch]$Upgrade,
    [switch]$BootstrapDecisionRepair,
    [string]$DecisionAssetCodes,
    [double]$DecisionQuoteMaxAgeHours = 4.0,
    [switch]$DecisionRepairSkipPulse,
    [switch]$DecisionRepairSkipAlpha,
    [switch]$SkipPreDeployBackup,
    [switch]$DisableAutoRollback,
    [switch]$GlobalDockerCleanup,
    [ValidateRange(600, 86400)]
    [int]$BuildTimeoutSeconds = 3600,
    [string]$GitBranch,
    [string]$ReleaseRehearsalManifest,
    [string]$ReleaseRehearsalReceipt,
    [ValidateSet('full-market', 'first-financial-batch')]
    [string]$ReleaseRehearsalProfile = 'full-market',
    [string]$RehearsalBatchScopeSha256,
    [string]$PrebuiltReleaseTag,
    [string]$PrebuiltImageId,
    [string]$CompatibleRollbackReceipt,
    [string]$CompatibleRollbackReceiptSha256,
    [string]$RehearsalTargetDate,
    [string]$RehearsalUniverseSha256,
    [string]$RehearsalProviderIdentitiesSha256,
    [string]$RehearsalProviderSettingsRawFileSha256,
    [string]$RehearsalProviderSettingsCanonicalPayloadSha256,
    [string]$GitHubRepository,
    [long]$GitHubRunId,
    [ValidateRange(0.25, 168.0)]
    [double]$RehearsalMaxAgeHours = 24.0
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

. "$PSScriptRoot\shared\common.ps1"

function Get-ProviderSettingsDigestValidatorArguments {
    param(
        [AllowNull()]
        [string]$RawFileSha256,
        [AllowNull()]
        [string]$CanonicalPayloadSha256
    )

    if ([string]::IsNullOrWhiteSpace($RawFileSha256)) {
        throw [System.ArgumentException]::new("Provider settings raw-file SHA-256 is required.")
    }
    if ($RawFileSha256 -cnotmatch '^[0-9a-f]{64}$') {
        throw [System.ArgumentException]::new("Provider settings raw-file SHA-256 must be lowercase 64-hex.")
    }
    if ([string]::IsNullOrWhiteSpace($CanonicalPayloadSha256)) {
        throw [System.ArgumentException]::new("Provider settings canonical-payload SHA-256 is required.")
    }
    if ($CanonicalPayloadSha256 -cnotmatch '^[0-9a-f]{64}$') {
        throw [System.ArgumentException]::new("Provider settings canonical-payload SHA-256 must be lowercase 64-hex.")
    }

    return @(
        '--expected-provider-settings-raw-file-sha256', $RawFileSha256,
        '--expected-provider-settings-canonical-payload-sha256', $CanonicalPayloadSha256
    )
}

function Invoke-PostDeployVerification {
    param(
        [Parameter(Mandatory)]
        [scriptblock]$Verifier,
        [Parameter(Mandatory)]
        [ref]$ExitCode
    )
    try {
        & $Verifier
        $verifyExitCode = $LASTEXITCODE
        if ($verifyExitCode -ne 0) {
            Write-Err "Post-deploy verification failed (exit code $verifyExitCode)."
            $ExitCode.Value = $verifyExitCode
        }
    } catch {
        Write-Err "Post-deploy verification failed: $($_.Exception.Message)"
        $ExitCode.Value = 1
    }
}

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$providerSettingsDigestValidatorArgs = @(
    Get-ProviderSettingsDigestValidatorArguments `
        -RawFileSha256 $RehearsalProviderSettingsRawFileSha256 `
        -CanonicalPayloadSha256 $RehearsalProviderSettingsCanonicalPayloadSha256
)

$VpsHost = $env:AGOM_VPS_HOST
$VpsUser = if ($env:AGOM_VPS_USER) { $env:AGOM_VPS_USER } else { 'root' }
$VpsPass = $env:AGOM_VPS_PASS
$VpsPort = if ($env:AGOM_VPS_PORT) { [int]$env:AGOM_VPS_PORT } else { 22 }
$HttpPort = if ($env:AGOM_VPS_HTTP_PORT) { [int]$env:AGOM_VPS_HTTP_PORT } else { $null }
$TargetDir = if ($env:AGOM_VPS_TARGET_DIR) { $env:AGOM_VPS_TARGET_DIR } else { '/opt/agomtradepro' }

if (-not $VpsHost) {
    Throw-Err "AGOM_VPS_HOST is not set. Set it in your environment before running this script."
}
if (-not $VpsPass) {
    Throw-Err "AGOM_VPS_PASS is not set. Set it in your environment before running this script."
}

$Action = if ($Upgrade) { 'upgrade' } else { 'fresh' }
$UseCelery = $true
if ($DisableCelery) {
    $UseCelery = $false
}
elseif ($EnableCelery) {
    $UseCelery = $true
}

if (-not $GitBranch) {
    $GitBranch = git rev-parse --abbrev-ref HEAD 2>$null
    if (-not $GitBranch) {
        Throw-Err "Cannot detect current git branch. Pass -GitBranch explicitly."
    }
}

$expectedCommit = (& git -C $ProjectRoot rev-parse HEAD).Trim()
if ($expectedCommit -notmatch '^[0-9a-f]{40}$') {
    Throw-Err "Cannot resolve an exact source commit before deployment."
}
$ProjectPython = Join-Path $ProjectRoot "agomtradepro\Scripts\python.exe"
$PythonExe = if (Test-Path $ProjectPython) { $ProjectPython } else { 'python' }
if (-not $ReleaseRehearsalManifest -or -not $ReleaseRehearsalReceipt -or -not $RehearsalTargetDate -or -not $RehearsalUniverseSha256 -or -not $RehearsalProviderIdentitiesSha256 -or -not $GitHubRepository -or $GitHubRunId -le 0) {
    Throw-Err "Candidate-bound release rehearsal manifest, target date, universe digest, provider identity digest and GitHub Actions run are required."
}
if ($ReleaseRehearsalProfile -eq 'first-financial-batch' -and $RehearsalBatchScopeSha256 -cnotmatch '^[0-9a-f]{64}$') {
    Throw-Err "The first-financial-batch profile requires an exact batch scope SHA-256."
}
if ($ReleaseRehearsalProfile -eq 'full-market' -and $RehearsalBatchScopeSha256) {
    Throw-Err "A batch scope SHA-256 is only valid for the first-financial-batch profile."
}
if ($PrebuiltReleaseTag -notmatch '^[0-9]{14}$' -or $PrebuiltImageId -notmatch '^sha256:[0-9a-f]{64}$') {
    Throw-Err "An exact prebuilt release tag and Docker image ID are required after candidate rehearsal."
}
$rehearsalManifestItem = Get-Item -LiteralPath $ReleaseRehearsalManifest -Force
if ($rehearsalManifestItem.PSIsContainer -or $rehearsalManifestItem.LinkType) {
    Throw-Err "Release rehearsal manifest must be a regular non-symlink file."
}
$rehearsalReceiptItem = Get-Item -LiteralPath $ReleaseRehearsalReceipt -Force
if ($rehearsalReceiptItem.PSIsContainer -or $rehearsalReceiptItem.LinkType) {
    Throw-Err "Release rehearsal handoff receipt must be a regular non-symlink file."
}
$rehearsalManifestHashBefore = (Get-FileHash -LiteralPath $ReleaseRehearsalManifest -Algorithm SHA256).Hash.ToLowerInvariant()
$rehearsalValidator = Join-Path $PSScriptRoot "validate_release_rehearsal.py"
$ageHours = $RehearsalMaxAgeHours.ToString("R", [System.Globalization.CultureInfo]::InvariantCulture)
$rehearsalArgs = @(
    $rehearsalValidator,
    '--manifest', $ReleaseRehearsalManifest,
    '--profile', $ReleaseRehearsalProfile,
    '--expected-candidate', $expectedCommit,
    '--expected-target-date', $RehearsalTargetDate,
    '--expected-universe-sha256', $RehearsalUniverseSha256,
    '--expected-provider-identities-sha256', $RehearsalProviderIdentitiesSha256,
    '--expected-candidate-image-id', $PrebuiltImageId,
    '--expected-github-repository', $GitHubRepository,
    '--expected-github-run-id', "$GitHubRunId",
    '--max-age-hours', $ageHours
)
$rehearsalArgs += $providerSettingsDigestValidatorArgs
if ($RehearsalBatchScopeSha256) {
    $rehearsalArgs += @('--expected-batch-scope-sha256', $RehearsalBatchScopeSha256)
}
Write-Info "Validating candidate-bound release rehearsal evidence..."
& $PythonExe @rehearsalArgs
if ($LASTEXITCODE -ne 0) {
    Throw-Err "Release rehearsal validation failed."
}
$rehearsalManifestHash = (Get-FileHash -LiteralPath $ReleaseRehearsalManifest -Algorithm SHA256).Hash.ToLowerInvariant()
if ($rehearsalManifestHash -ne $rehearsalManifestHashBefore) {
    Throw-Err "Release rehearsal manifest changed during validation."
}

$AllowedHosts = "$VpsHost,demo.agomtrade.pro,localhost,127.0.0.1"

Write-Info "=== AgomTradePro VPS Deploy ==="
Write-Info "Host:       $VpsUser@${VpsHost}:$VpsPort"
Write-Info "Target:     $TargetDir"
Write-Info "Action:     $Action"
Write-Info "Branch:     $GitBranch"
Write-Info "HTTP Port:  $(if ($null -ne $HttpPort) { $HttpPort } else { 'auto' })"
Write-Info "SQLite:     $(if ($IncludeSqlite) { 'YES (overwrite DB and use source encryption key)' } else { 'No (preserve remote data)' })"
Write-Info "Data Center catalog: $(if ($PreserveDataCenterCatalog) { 'Preserved (explicit)' } else { 'Synchronized (default)' })"
Write-Info "Celery:     $(if ($UseCelery) { 'Enabled (default)' } else { 'Disabled' })"
Write-Info "Build timeout: $BuildTimeoutSeconds seconds"
Write-Info "Pre-deploy backup: $(if ($SkipPreDeployBackup) { 'Skipped (emergency)' } else { 'Required' })"
Write-Info "Auto rollback: $(if ($DisableAutoRollback) { 'Disabled (emergency)' } else { 'Enabled' })"
Write-Info "Docker cleanup: $(if ($GlobalDockerCleanup) { 'GLOBAL (explicit)' } else { 'AgomTradePro project only' })"
Write-Info "Decision repair: $(if ($BootstrapDecisionRepair) { 'Enabled' } else { 'Disabled' })"
Write-Info "================================"

$uncommitted = git status --porcelain 2>$null
if ($uncommitted) {
    Write-Warn "There are uncommitted changes:"
    Write-Host $uncommitted
    $confirm = Read-Host "Continue without committing? (y/N)"
    if ($confirm -notmatch '^[yY]') {
        Write-Info "Aborted."
        exit 1
    }
}

$unpushed = git log "@{u}..HEAD" --oneline 2>$null
if ($unpushed) {
    Write-Warn "There are unpushed commits on $GitBranch"
    $confirm = Read-Host "Push to origin/$GitBranch first? (Y/n)"
    if ($confirm -notmatch '^[nN]') {
        Write-Info "Pushing to origin/$GitBranch ..."
        git push origin $GitBranch
        if ($LASTEXITCODE -ne 0) {
            Throw-Err "git push failed."
        }
    }
}

if (Test-Path (Join-Path $ProjectRoot "package.json")) {
    Require-Command npm
    Write-Info "Running TUI runtime preflight..."
    npm ci
    if ($LASTEXITCODE -ne 0) { Throw-Err "npm ci failed." }
    npm run check:tui
    if ($LASTEXITCODE -ne 0) { Throw-Err "TUI runtime bundle check failed." }
    npm run test:tui-js
    if ($LASTEXITCODE -ne 0) { Throw-Err "TUI runtime JavaScript tests failed." }
}

$passFile = Join-Path $env:TEMP "agomtradepro_vps_pass_$([guid]::NewGuid().ToString('N').Substring(0,8)).txt"
try {
    Write-Info "Revalidating release rehearsal evidence immediately before VPS handoff..."
    & $PythonExe @rehearsalArgs
    if ($LASTEXITCODE -ne 0) {
        Throw-Err "Final release rehearsal validation failed before VPS handoff."
    }
    $handoffManifestHash = (Get-FileHash -LiteralPath $ReleaseRehearsalManifest -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($handoffManifestHash -ne $rehearsalManifestHash) {
        Throw-Err "Release rehearsal manifest changed before VPS handoff."
    }

    Set-Content -Path $passFile -Value $VpsPass -NoNewline

    $pyArgs = @(
        "$PSScriptRoot\remote_build_deploy_vps.py",
        '--host', $VpsHost,
        '--user', $VpsUser,
        '--password-file', $passFile,
        '--port', $VpsPort,
        '--action', $Action,
        '--git-clone',
        '--git-branch', $GitBranch,
        '--expected-source-commit', $expectedCommit,
        '--prebuilt-release-tag', $PrebuiltReleaseTag,
        '--prebuilt-image-id', $PrebuiltImageId,
        '--release-rehearsal-sha256', $rehearsalManifestHash,
        '--release-rehearsal-receipt', $ReleaseRehearsalReceipt,
        '--release-rehearsal-profile', $ReleaseRehearsalProfile,
        '--release-rehearsal-max-age-hours', $ageHours,
        '--allowed-hosts', $AllowedHosts,
        '--timeout', "$BuildTimeoutSeconds"
    )

    if ($RehearsalBatchScopeSha256) {
        $pyArgs += @('--release-batch-scope-sha256', $RehearsalBatchScopeSha256)
    }
    if ($CompatibleRollbackReceipt -or $CompatibleRollbackReceiptSha256) {
        $pyArgs += @('--compatible-rollback-receipt', $CompatibleRollbackReceipt,
                     '--compatible-rollback-receipt-sha256', $CompatibleRollbackReceiptSha256)
    }
    if ($null -ne $HttpPort) { $pyArgs += @('--http-port', $HttpPort) }
    if ($IncludeSqlite) { $pyArgs += '--include-sqlite' }
    if ($PreserveDataCenterCatalog) { $pyArgs += '--preserve-data-center-catalog' }
    if ($UseCelery)  { $pyArgs += '--enable-celery' } else { $pyArgs += '--disable-celery' }
    if ($BootstrapDecisionRepair) { $pyArgs += '--bootstrap-decision-repair' }
    if ($DecisionAssetCodes) { $pyArgs += @('--decision-asset-codes', $DecisionAssetCodes) }
    if ($DecisionQuoteMaxAgeHours) { $pyArgs += @('--decision-quote-max-age-hours', "$DecisionQuoteMaxAgeHours") }
    if ($DecisionRepairSkipPulse) { $pyArgs += '--decision-repair-skip-pulse' }
    if ($DecisionRepairSkipAlpha) { $pyArgs += '--decision-repair-skip-alpha' }
    if ($SkipPreDeployBackup) { $pyArgs += '--skip-predeploy-backup' }
    if ($DisableAutoRollback) { $pyArgs += '--disable-auto-rollback' }
    if ($GlobalDockerCleanup) { $pyArgs += '--wipe-docker' }

    Write-Info "Launching deploy..."
    & $PythonExe @pyArgs
    $exitCode = $LASTEXITCODE

    if ($exitCode -eq 0) {
        Write-Info "=== Deploy succeeded ==="
        Write-Info "Verifying health..."
        $verifyScriptPath = Join-Path $PSScriptRoot "deploy_vps_verify.py"
        $verifyArgs = @(
            $verifyScriptPath,
            '--host', $VpsHost,
            '--user', $VpsUser,
            '--password-file', $passFile,
            '--port', $VpsPort,
            '--target-dir', $TargetDir,
            '--expected-commit', $expectedCommit,
            # A freshly restarted stack can need more than the SSH probe
            # timeout while healthcheck runs migrations/readiness checks.
            '--timeout', '120'
        )
        if ($null -ne $HttpPort) { $verifyArgs += @('--http-port', $HttpPort) }
        if ($UseCelery) { $verifyArgs += '--expect-celery' }
        if (-not $DisableAutoRollback) { $verifyArgs += '--auto-rollback' }
        if ($Upgrade) {
            $verifyArgs += @('--predeploy-backup-release-tag', $PrebuiltReleaseTag)
        }
        if ($CompatibleRollbackReceipt) {
            $verifyArgs += @('--compatible-rollback-release-tag', $PrebuiltReleaseTag)
        }
        Invoke-PostDeployVerification -Verifier {
            & $PythonExe @verifyArgs
        } -ExitCode ([ref]$exitCode)
    } else {
        Write-Err "=== Deploy FAILED (exit code $exitCode) ==="
    }
}
finally {
    Remove-Item $passFile -Force -ErrorAction SilentlyContinue
}
exit $exitCode
