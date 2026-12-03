param(
    [string]$Python = "python",
    [string]$EnvFile = (Join-Path (Split-Path $PSScriptRoot -Parent) "..\opspilot\.env"),
    [string]$OutputDirectory = (Join-Path $env:TEMP "opspilot-op3-preflight")
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path $PSScriptRoot -Parent
$PlanPath = Join-Path $RepoRoot "reports\op3-three-case-pending-plan-a977d04e-0ed0-4d49-9e8b-ef65bbd45d07.json"
$ExpectedPlanSha256 = "693a6568fc74aeecbae16ca885c63fddc8cb13d5cc976ec533aeeeadc4828a27"
$ExpectedRunId = "a977d04e-0ed0-4d49-9e8b-ef65bbd45d07"
$PlanHash = (Get-FileHash -LiteralPath $PlanPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($PlanHash -ne $ExpectedPlanSha256) { throw "Pending plan hash differs from the user-confirmed plan." }
$Plan = Get-Content -LiteralPath $PlanPath -Raw | ConvertFrom-Json
if ($Plan.run_id -ne $ExpectedRunId -or $Plan.executable -ne $false) {
    throw "Pending plan identity or execution state is invalid."
}
if (-not (Test-Path -LiteralPath $EnvFile -PathType Leaf)) { throw "Configured dotenv file is missing." }

New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$EvidencePath = Join-Path $OutputDirectory ("op3-preflight-{0}-{1}.json" -f $ExpectedRunId, [guid]::NewGuid().ToString("N"))
$UnusedRunOutput = Join-Path $OutputDirectory ("unused-{0}.json" -f [guid]::NewGuid().ToString("N"))
$CaseIds = @($Plan.scope.case_ids)
$Strategies = @($Plan.scope.strategies)
Push-Location $RepoRoot
try {
    $Raw = & $Python -m scripts.evaluate_op2_frozen `
        --preflight-only `
        --run-id $ExpectedRunId `
        --case-ids $CaseIds `
        --strategies $Strategies `
        --max-run-reserve-usd ([string]$Plan.budget.reserve_ceiling_usd) `
        --env-file $EnvFile `
        --output $UnusedRunOutput
    if ($LASTEXITCODE -ne 0) { throw "Preflight command failed with exit code $LASTEXITCODE." }
    $Preflight = ($Raw -join [Environment]::NewLine) | ConvertFrom-Json
} finally {
    Pop-Location
}

if ($Preflight.status -ne "preflight_passed" -or $Preflight.run_id -ne $ExpectedRunId -or
    $Preflight.inference_calls -ne 0 -or $Preflight.budget_gate -ne "passed" -or
    $Preflight.balance_available -ne $true -or $Preflight.cny_available -ne $true -or
    $Preflight.model_list_ok -ne $true -or $Preflight.fresh -ne $true -or
    $Preflight.snapshot_hashes_verified -ne $true -or
    $Preflight.dataset_spec_sha256 -ne $Plan.scope.dataset_spec_sha256 -or
    $Preflight.case_count -ne $Plan.scope.case_ids.Count -or
    ($Preflight.case_ids -join ",") -ne ($Plan.scope.case_ids -join ",") -or
    ($Preflight.strategies -join ",") -ne ($Plan.scope.strategies -join ",") -or
    $Preflight.max_provider_requests -ne $Plan.scope.max_provider_requests -or
    $Preflight.max_run_reserve_usd -ne $Plan.budget.reserve_ceiling_usd -or
    $Preflight.project_cap_usd -ne $Plan.budget.project_cap_usd) {
    throw "Preflight result did not satisfy the confirmed plan; no inference was sent."
}
foreach ($CaseId in $Plan.scope.case_ids) {
    if ($Preflight.snapshot_sha256.$CaseId -ne $Plan.scope.snapshot_sha256.$CaseId) {
        throw "A frozen snapshot hash differs from the confirmed plan; no inference was sent."
    }
}

$Evidence = [ordered]@{
    schema_version = 1
    artifact_type = "op3_three_case_provider_preflight"
    run_id = $ExpectedRunId
    plan_sha256 = $PlanHash
    observed_at = $Preflight.observed_at
    status = $Preflight.status
    balance_available = $Preflight.balance_available
    cny_available = $Preflight.cny_available
    model_list_ok = $Preflight.model_list_ok
    fresh = $Preflight.fresh
    snapshot_hashes_verified = $Preflight.snapshot_hashes_verified
    dataset_spec_sha256 = $Preflight.dataset_spec_sha256
    case_ids = @($Preflight.case_ids)
    snapshot_sha256 = $Preflight.snapshot_sha256
    strategies = @($Preflight.strategies)
    case_count = $Preflight.case_count
    max_provider_requests = $Preflight.max_provider_requests
    max_run_reserve_usd = $Preflight.max_run_reserve_usd
    project_cap_usd = $Preflight.project_cap_usd
    budget_gate = $Preflight.budget_gate
    inference_calls = 0
}
$Json = $Evidence | ConvertTo-Json -Depth 8
Set-Content -LiteralPath $EvidencePath -Value $Json -Encoding UTF8
$EvidenceSha256 = (Get-FileHash -LiteralPath $EvidencePath -Algorithm SHA256).Hash.ToLowerInvariant()
[ordered]@{ status = "preflight_passed"; evidence_path = $EvidencePath; evidence_sha256 = $EvidenceSha256;
    run_id = $ExpectedRunId; inference_calls = 0 } | ConvertTo-Json -Compress
