param(
    [Parameter(Mandatory = $true)] [string] $CaseFile,
    [Parameter(Mandatory = $true)] [string] $OutputFile,
    [Parameter(Mandatory = $true)] [string] $SnapshotFile
)

$ErrorActionPreference = "Stop"
$projectName = $env:OP1_COMPOSE_PROJECT
if (-not $projectName -or $projectName -notmatch '^opspilot-op1-[a-z0-9-]{8,48}$') { throw "Invalid OP1_COMPOSE_PROJECT." }
$composeFile = Join-Path $PSScriptRoot "compose.yaml"
$outputRoot = [IO.Path]::GetFullPath((Split-Path -Parent $OutputFile))
$composeOverride = $env:OPSPILOT_COMPOSE_OVERRIDE
$deploymentFile = $env:OPSPILOT_PRIVATE_DEPLOYMENT_FILE
if (-not $composeOverride -or -not $deploymentFile -or
    -not (Test-Path -LiteralPath $composeOverride -PathType Leaf) -or
    -not (Test-Path -LiteralPath $deploymentFile -PathType Leaf)) {
    throw "A per-run private telemetry mount is required."
}
foreach ($privatePath in @($composeOverride, $deploymentFile)) {
    $resolved = [IO.Path]::GetFullPath($privatePath)
    if (-not $resolved.StartsWith($outputRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Private telemetry files must stay under this run output directory."
    }
}
$beforeContainerIds = @(docker ps --all --quiet)
if ($LASTEXITCODE -ne 0) { throw "Cannot snapshot existing containers." }
$projectContainersBefore = @(docker ps --all --quiet --filter "label=com.docker.compose.project=$projectName")
if ($LASTEXITCODE -ne 0) { throw "Cannot inspect target Compose project containers." }
$projectVolumesBefore = @(docker volume ls --quiet --filter "label=com.docker.compose.project=$projectName")
if ($LASTEXITCODE -ne 0) { throw "Cannot inspect target Compose project volumes." }
foreach ($volumeName in $projectVolumesBefore) {
    $volumeProject = docker volume inspect --format '{{ index .Labels "com.docker.compose.project" }}' $volumeName
    if ($LASTEXITCODE -ne 0 -or $volumeProject -ne $projectName) { throw "Target volume label mismatch; no lab service started." }
}
$projectNetworksBefore = @(docker network ls --quiet --filter "label=com.docker.compose.project=$projectName")
if ($LASTEXITCODE -ne 0) { throw "Cannot inspect target Compose project networks." }
$beforeVolumeNames = @(docker volume ls --quiet)
if ($LASTEXITCODE -ne 0) { throw "Cannot snapshot existing volume inventory." }
$beforeNetworkIds = @(docker network ls --quiet)
if ($LASTEXITCODE -ne 0) { throw "Cannot snapshot existing network inventory." }
$matrixRunId = $env:OPSPILOT_MATRIX_RUN_ID
$matrixFresh = $env:OPSPILOT_MATRIX_FRESH
if ($projectContainersBefore.Count -ne 0 -or $projectNetworksBefore.Count -ne 0 -or
    $projectVolumesBefore.Count -gt 2) { throw "Target Compose project is not idle or has unexpected volumes." }
if ($matrixRunId) {
    $matrixSuffix = ($matrixRunId -replace "-", "").Substring(0, 12)
    if ($projectName -ne "opspilot-op1-matrix-$matrixSuffix" -or $matrixFresh -notin @("0", "1")) {
        throw "Matrix project identity or stage marker is invalid."
    }
    if ($matrixFresh -eq "1" -and $projectVolumesBefore.Count -ne 0) {
        throw "Fresh matrix project already owns volumes; no lab service started."
    }
    if ($matrixFresh -eq "0" -and $projectVolumesBefore.Count -ne 2) {
        throw "Reused matrix project must retain exactly two named volumes."
    }
} elseif ($projectVolumesBefore.Count -ne 0) {
    throw "Unexpected project volumes exist; no lab service started."
}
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
    $projectVolumesAfter = @(docker volume ls --quiet --filter "label=com.docker.compose.project=$projectName")
    $projectVolumeListExit = $LASTEXITCODE
    $projectVolumeLabelsValid = $true
    foreach ($volumeName in $projectVolumesAfter) {
        $volumeProject = docker volume inspect --format '{{ index .Labels "com.docker.compose.project" }}' $volumeName
        if ($LASTEXITCODE -ne 0 -or $volumeProject -ne $projectName) { $projectVolumeLabelsValid = $false }
    }
    $projectNetworksAfter = @(docker network ls --quiet --filter "label=com.docker.compose.project=$projectName")
    $projectNetworkListExit = $LASTEXITCODE
    $afterVolumeNames = @(docker volume ls --quiet)
    $volumeInventoryExit = $LASTEXITCODE
    $afterNetworkIds = @(docker network ls --quiet)
    $networkInventoryExit = $LASTEXITCODE
    docker compose -p $projectName -f $composeFile ps --all --quiet | Out-Null
    $psExit = $LASTEXITCODE
    $afterContainerIds = @(docker ps --all --quiet)
    $inventoryExit = $LASTEXITCODE
    $changedExisting = @(Compare-Object ($beforeContainerIds | Sort-Object) ($afterContainerIds | Sort-Object))
    $removedVolumes = @(Compare-Object ($beforeVolumeNames | Sort-Object) ($afterVolumeNames | Sort-Object) |
        Where-Object { $_.SideIndicator -eq "<=" } | ForEach-Object { $_.InputObject })
    $addedVolumes = @(Compare-Object ($beforeVolumeNames | Sort-Object) ($afterVolumeNames | Sort-Object) |
        Where-Object { $_.SideIndicator -eq "=>" } | ForEach-Object { $_.InputObject })
    $projectVolumesNew = @(Compare-Object ($projectVolumesBefore | Sort-Object) ($projectVolumesAfter | Sort-Object) |
        Where-Object { $_.SideIndicator -eq "=>" } | ForEach-Object { $_.InputObject })
    $volumeBoundaryVerified = $removedVolumes.Count -eq 0 -and
        $projectVolumesAfter.Count -le 2 -and $projectVolumeLabelsValid -and
        (@(Compare-Object ($addedVolumes | Sort-Object) ($projectVolumesNew | Sort-Object)).Count -eq 0)
    $networksUnchanged = @(Compare-Object ($beforeNetworkIds | Sort-Object) ($afterNetworkIds | Sort-Object)).Count -eq 0
    $cleanupOk = $stopExit -eq 0 -and $projectPsExit -eq 0 -and $projectContainers.Count -eq 0 -and
        $projectVolumeListExit -eq 0 -and $projectNetworkListExit -eq 0 -and $projectNetworksAfter.Count -eq 0 -and
        $volumeInventoryExit -eq 0 -and $networkInventoryExit -eq 0 -and $networksUnchanged -and
        $volumeBoundaryVerified -and $psExit -eq 0 -and $inventoryExit -eq 0 -and $changedExisting.Count -eq 0
    if (-not $cleanupOk) { $runExit = 1 }
    $cleanupEvidence = @{
        status = if ($cleanupOk) { "passed" } else { "failed" }
        matrix_run_id = $matrixRunId
        project = $projectName
        project_containers_remaining = $projectContainers.Count
        project_networks_remaining = $projectNetworksAfter.Count
        project_volumes_before = $projectVolumesBefore.Count
        project_volumes_after = $projectVolumesAfter.Count
        project_volumes_retained = $projectVolumesAfter.Count -gt 0
        global_volume_boundary_verified = $volumeBoundaryVerified
        global_network_inventory_unchanged = $networksUnchanged
        preexisting_container_ids_unchanged = $changedExisting.Count -eq 0
        volume_deletion_performed = $false
    }
    $cleanupEvidence | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath ($OutputFile + ".cleanup.json") -Encoding utf8
}

if ($failure) { Write-Error $failure }
exit $runExit
