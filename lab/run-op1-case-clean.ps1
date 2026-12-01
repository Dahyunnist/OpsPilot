param(
    [Parameter(Mandatory = $true)] [string] $CaseFile,
    [Parameter(Mandatory = $true)] [string] $OutputFile,
    [Parameter(Mandatory = $true)] [string] $SnapshotFile
)

$ErrorActionPreference = "Stop"
$projectName = $env:OP1_COMPOSE_PROJECT
if (-not $projectName -or $projectName -notmatch '^opspilot-op1-[a-z0-9-]{8,48}$') { throw "Invalid OP1_COMPOSE_PROJECT." }
$composeFile = Join-Path $PSScriptRoot "compose.yaml"
$beforeContainerIds = @(docker ps --all --quiet)
if ($LASTEXITCODE -ne 0) { throw "Cannot snapshot existing containers." }
$runExit = 0
$failure = $null
try {
    & (Join-Path $PSScriptRoot "run-op1-case.ps1") -CaseFile $CaseFile -OutputFile $OutputFile -SnapshotFile $SnapshotFile
    if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { $runExit = $LASTEXITCODE; throw "OP-1 runner exited with $runExit" }
} catch {
    if ($runExit -eq 0) { $runExit = 1 }
    $failure = $_
} finally {
    & (Join-Path $PSScriptRoot "stop.ps1")
    $stopExit = $LASTEXITCODE
    $projectContainers = @(docker ps --all --quiet --filter "label=com.docker.compose.project=$projectName")
    $projectPsExit = $LASTEXITCODE
    docker compose -p $projectName -f $composeFile ps --all --quiet | Out-Null
    $psExit = $LASTEXITCODE
    $afterContainerIds = @(docker ps --all --quiet)
    $inventoryExit = $LASTEXITCODE
    $changedExisting = @(Compare-Object ($beforeContainerIds | Sort-Object) ($afterContainerIds | Sort-Object))
    if ($stopExit -ne 0 -or $projectPsExit -ne 0 -or $projectContainers.Count -ne 0 -or $psExit -ne 0 -or $inventoryExit -ne 0 -or $changedExisting.Count -ne 0) { $runExit = 1 }
}

if ($failure) { Write-Error $failure }
exit $runExit
