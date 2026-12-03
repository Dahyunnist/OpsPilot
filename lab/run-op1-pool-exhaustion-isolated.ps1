param(
    [Parameter(Mandatory = $true)] [string] $OutputFile,
    [string] $SnapshotFile
)

$ErrorActionPreference = "Stop"
$composeFile = Join-Path $PSScriptRoot "compose.yaml"
$caseFile = Join-Path $PSScriptRoot "scenarios/injection-db-pool-exhaustion.json"
$runner = Join-Path $PSScriptRoot "run-op1-case.ps1"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv/Scripts/python.exe"
$runId = [guid]::NewGuid().ToString("N")
$projectName = "opspilot-op1-pool-$runId"
$runnerOutputFile = Join-Path ([IO.Path]::GetTempPath()) "$projectName-run.json"
$startedAt = [DateTime]::UtcNow.ToString("o")
$priorEnvironment = @{}
foreach ($name in @("COMPOSE_PROJECT_NAME", "LAB_FAULT", "LAB_ORDERS_VERSION", "LAB_INVENTORY_URL")) {
    $priorEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}
if (-not $SnapshotFile) {
    $snapshotName = [IO.Path]::GetFileNameWithoutExtension($OutputFile) + ".snapshot.json"
    $SnapshotFile = Join-Path (Split-Path -Parent $OutputFile) $snapshotName
}
$outputFullPath = [IO.Path]::GetFullPath($OutputFile)
$snapshotFullPath = [IO.Path]::GetFullPath($SnapshotFile)
if ($outputFullPath -eq $snapshotFullPath) { throw "OutputFile and SnapshotFile must be different files." }

$runExit = 0
$failureCategory = $null
$cleanupExit = 1
$servicesEmpty = $false
$timeline = $null
$recordCounts = @{ metrics = 0; logs = 0; traces = 0; deployments = 0 }
$snapshotSha256 = $null
$snapshotBytes = $null
$dockerPreflightPassed = $false

try {
    $env:COMPOSE_PROJECT_NAME = $projectName
    $null = Get-Command docker -ErrorAction Stop
    docker info --format "{{.ServerVersion}}" *> $null
    if ($LASTEXITCODE -ne 0) {
        $failureCategory = "docker_unavailable"
        throw "Docker daemon unavailable."
    }
    $dockerPreflightPassed = $true
    & $runner -CaseFile $caseFile -OutputFile $runnerOutputFile -SnapshotFile $snapshotFullPath *> $null
    if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "Runner exited nonzero." }
    if (-not (Test-Path -LiteralPath $runnerOutputFile -PathType Leaf)) { throw "Runner evidence missing." }
    if (-not (Test-Path -LiteralPath $snapshotFullPath -PathType Leaf)) { throw "Telemetry snapshot missing." }

    $runEvidence = Get-Content -LiteralPath $runnerOutputFile -Raw | ConvertFrom-Json
    $timeline = $runEvidence.timeline
    $snapshot = Get-Content -LiteralPath $snapshotFullPath -Raw | ConvertFrom-Json
    $sources = if ($snapshot.sources) { $snapshot.sources } else { $snapshot }
    foreach ($name in @("metrics", "logs", "traces", "deployments")) {
        if ($sources.$name.records) { $recordCounts[$name] = @($sources.$name.records).Count }
    }
    $snapshotHash = Get-FileHash -LiteralPath $snapshotFullPath -Algorithm SHA256
    $snapshotSha256 = $snapshotHash.Hash.ToLowerInvariant()
    $snapshotBytes = (Get-Item -LiteralPath $snapshotFullPath).Length
} catch {
    $runExit = 1
    if (-not $failureCategory) {
        $failureCategory = if ($dockerPreflightPassed) { "runner_failed" } else { "docker_unavailable" }
    }
} finally {
    try {
        $env:COMPOSE_PROJECT_NAME = $projectName
        docker compose -f $composeFile down *> $null
        $cleanupExit = $LASTEXITCODE
        $remaining = docker compose -f $composeFile ps --all --quiet 2>$null
        $psExit = $LASTEXITCODE
        $servicesEmpty = ($psExit -eq 0 -and [string]::IsNullOrWhiteSpace(($remaining -join "")))
    } catch {
        $cleanupExit = 1
        $servicesEmpty = $false
    } finally {
        foreach ($name in $priorEnvironment.Keys) {
            if ($null -eq $priorEnvironment[$name]) {
                Remove-Item "Env:$name" -ErrorAction SilentlyContinue
            } else {
                [Environment]::SetEnvironmentVariable($name, $priorEnvironment[$name], "Process")
            }
        }
    }
}

if ($cleanupExit -ne 0 -or -not $servicesEmpty) {
    $runExit = 1
    if (-not $failureCategory) { $failureCategory = "cleanup_failed" }
}
$baseline = $null
$fault = $null
$recovery = $null
if ($timeline) {
    $baseline = @{ response_status = $timeline.baseline_response_status; duration_ms = $timeline.baseline_request_duration_ms }
    $fault = @{ response_status = $timeline.fault_response_status; duration_ms = $timeline.fault_request_duration_ms }
    $recovery = @{ response_status = $timeline.recovery_response_status; duration_ms = $timeline.recovery_request_duration_ms }
}
$status = if ($runExit -eq 0 -and $baseline.response_status -eq 200 -and $fault.response_status -ne 200 -and $recovery.response_status -eq 200) { "passed" } else { "failed" }
if ($status -eq "failed" -and -not $failureCategory) { $failureCategory = "evidence_incomplete" }
$endedAt = [DateTime]::UtcNow.ToString("o")
$report = [ordered]@{
    schema_version = 1
    artifact_type = "op1_pool_exhaustion_compose_evidence"
    run_id = $runId
    scenario = "db_pool_exhaustion"
    synthetic_only = $true
    started_at = $startedAt
    ended_at = $endedAt
    baseline = $baseline
    fault = $fault
    recovery = $recovery
    evidence_record_counts = $recordCounts
    snapshot_sha256 = $snapshotSha256
    snapshot_bytes = $snapshotBytes
    cleanup = @{ compose_project = $projectName; services_empty = $servicesEmpty; stop_exit_code = $cleanupExit; volumes_preserved = $true }
    status = $status
    failure_category = $failureCategory
}
$reportParent = Split-Path -Parent $outputFullPath
New-Item -ItemType Directory -Path $reportParent -Force | Out-Null
$report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $outputFullPath -Encoding utf8
if ($runExit -ne 0 -or $status -ne "passed") { exit 1 }
exit 0
