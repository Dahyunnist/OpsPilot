param(
    [Parameter(Mandatory = $true)] [string] $CaseFile,
    [Parameter(Mandatory = $true)] [string] $OutputFile,
    [Parameter(Mandatory = $true)] [string] $SnapshotFile
)

$ErrorActionPreference = "Stop"
$composeFile = Join-Path $PSScriptRoot "compose.yaml"
$projectName = $env:OP1_COMPOSE_PROJECT
if (-not $projectName -or $projectName -notmatch '^opspilot-op1-[a-z0-9-]{8,48}$') {
    throw "OP1_COMPOSE_PROJECT must be a unique opspilot-op1-* project name."
}
$composeArgs = @("-p", $projectName, "-f", $composeFile)
$case = Get-Content -LiteralPath $CaseFile -Raw | ConvertFrom-Json
$fault = [string]$case.injection.fault
$parameters = $case.injection.parameters
if ($null -eq $parameters) { $parameters = [pscustomobject]@{} }
$parameterRules = @{
    slow_sql = @{ sql_delay_seconds = @{ minimum = 0.1; maximum = 8.0; environment = "LAB_SQL_DELAY_SECONDS" } }
    dependency_timeout = @{
        payment_delay_seconds = @{ minimum = 0.1; maximum = 8.0; environment = "LAB_PAYMENT_DELAY_SECONDS" }
        payment_timeout_seconds = @{ minimum = 0.05; maximum = 5.0; environment = "LAB_PAYMENT_TIMEOUT_SECONDS" }
    }
    inventory_latency = @{ inventory_delay_seconds = @{ minimum = 0.1; maximum = 5.0; environment = "LAB_INVENTORY_DELAY_SECONDS" } }
    retry_storm = @{ retry_failures = @{ minimum = 1; maximum = 8; environment = "LAB_RETRY_FAILURES" } }
}
$allowedFaults = @("dependency_timeout", "db_pool_exhaustion", "retry_storm", "slow_sql", "inventory_latency", "bad_release")
if ($fault -notin $allowedFaults -or
    ($fault -eq "inventory_latency" -and $case.injection.service -ne "inventory") -or
    ($fault -ne "inventory_latency" -and $case.injection.service -ne "orders")) {
    throw "Only reviewed dependency_timeout, db_pool_exhaustion, retry_storm, slow_sql, inventory_latency, and bad_release cases are allowed."
}
$supportedParameters = if ($parameterRules.ContainsKey($fault)) { $parameterRules[$fault] } else { @{} }
foreach ($property in $parameters.PSObject.Properties) {
    if (-not $supportedParameters.ContainsKey($property.Name)) { throw "Unsupported parameter for selected fault." }
    $rule = $supportedParameters[$property.Name]
    $value = 0.0
    if (-not [double]::TryParse([string]$property.Value, [Globalization.NumberStyles]::Float,
        [Globalization.CultureInfo]::InvariantCulture, [ref]$value) -or
        [double]::IsNaN($value) -or [double]::IsInfinity($value) -or
        $value -lt $rule.minimum -or $value -gt $rule.maximum) {
        throw "Fault parameter is outside its supported numeric range."
    }
    if ($property.Name -eq "retry_failures" -and $value -ne [math]::Truncate($value)) {
        throw "retry_failures must be an integer."
    }
    Set-Item -Path "Env:$($rule.environment)" -Value ([string]$property.Value)
}
$null = Get-Command docker -ErrorAction Stop
docker info --format "{{.ServerVersion}}" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Docker daemon unavailable; no services were started." }
foreach ($port in @(18080, 18081, 18082, 18083, 14318, 16686, 19090)) {
    $listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
    if ($listener) { throw "Required lab port $port is already in use; no services were started." }
}
$images = @(
    "postgres:16-alpine", "redis:7-alpine", "otel/opentelemetry-collector-contrib:0.138.0",
    "jaegertracing/all-in-one:1.76.0", "prom/prometheus:v3.7.3", "python:3.12-slim"
)
foreach ($image in $images) {
    docker image inspect $image --format "{{.Id}}" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Missing local base image; refusing pull: $image" }
}

$env:LAB_FAULT = "none"
$env:LAB_ORDERS_VERSION = "v1"
$env:LAB_INVENTORY_URL = "http://inventory:8080"
$scenarioServices = @("orders", "payment")
if ($fault -eq "inventory_latency") { $scenarioServices += "inventory" }
docker compose @composeArgs config --quiet
if ($LASTEXITCODE -ne 0) { throw "Invalid compose configuration." }
$applicationImages = @("opspilot-lab-gateway:latest", "opspilot-lab-orders:latest", "opspilot-lab-inventory:latest", "opspilot-lab-payment:latest")
$missingApplicationImages = @()
foreach ($image in $applicationImages) {
    docker image inspect $image --format "{{.Id}}" | Out-Null
    if ($LASTEXITCODE -ne 0) { $missingApplicationImages += $image }
}
if ($missingApplicationImages.Count -gt 0) {
    docker compose @composeArgs build --pull=false gateway orders inventory payment
    if ($LASTEXITCODE -ne 0) { throw "Offline application image build failed; pull is disabled." }
}
docker compose @composeArgs up --no-build --force-recreate -d
if ($LASTEXITCODE -ne 0) { throw "Could not start local services from existing images." }

function Wait-Ready([int]$Attempts = 60) {
    for ($i = 0; $i -lt $Attempts; $i++) {
        try {
            Invoke-RestMethod -Uri "http://127.0.0.1:18081/health" -TimeoutSec 2 | Out-Null
            Invoke-RestMethod -Uri "http://127.0.0.1:18083/ready" -TimeoutSec 2 | Out-Null
            return
        } catch { Start-Sleep -Seconds 1 }
    }
    throw "Orders/payment did not become ready."
}

Wait-Ready
docker compose @composeArgs exec -T postgres psql -U opspilot -d opspilot -c "UPDATE inventory SET available=20 WHERE sku='demo-1'; DELETE FROM orders;"
if ($LASTEXITCODE -ne 0) { throw "Could not reset local database." }

$baselineId = [guid]::NewGuid().ToString()
$faultId = [guid]::NewGuid().ToString()
$recoveryId = [guid]::NewGuid().ToString()
$assessmentStart = [DateTime]::UtcNow.ToString("o")
$baselineWatch = [Diagnostics.Stopwatch]::StartNew()
$baselineStatus = $null
try {
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:18080/checkout" -ContentType "application/json" -Body (@{order_id=$baselineId}|ConvertTo-Json) -TimeoutSec 15 | Out-Null
    $baselineStatus = 200
} catch { if ($_.Exception.Response) {$baselineStatus=[int]$_.Exception.Response.StatusCode} }
$baselineWatch.Stop()
if ($baselineStatus -ne 200) { throw "Healthy baseline failed; injection skipped." }
Start-Sleep -Seconds 4

$env:LAB_FAULT = $fault
if ($fault -eq "bad_release") {
    $env:LAB_ORDERS_VERSION = "v2"
    $env:LAB_INVENTORY_URL = "http://inventory-v2:8080"
}
docker compose @composeArgs up --no-build --force-recreate -d @scenarioServices
if ($LASTEXITCODE -ne 0) { throw "Could not enable reviewed fault." }
Wait-Ready
$faultStart = [DateTime]::UtcNow.ToString("o")
$deploymentVersion = if ($fault -eq "bad_release") { "v2" } else { "v1" }
$deployment = @{record_id=[guid]::NewGuid().ToString();timestamp=$faultStart;service="orders";version=$deploymentVersion}|ConvertTo-Json -Compress
[IO.File]::AppendAllText((Join-Path $PSScriptRoot "telemetry/deployments.jsonl"),$deployment+[Environment]::NewLine,[Text.UTF8Encoding]::new($false))
$faultWatch = [Diagnostics.Stopwatch]::StartNew()
$faultStatus = $null
$faultError = $null
try {
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:18080/checkout" -ContentType "application/json" -Body (@{order_id=$faultId}|ConvertTo-Json) -TimeoutSec 15 | Out-Null
    $faultStatus = 200
} catch {
    $faultError = $_.Exception.GetType().Name
    if ($_.Exception.Response) {$faultStatus=[int]$_.Exception.Response.StatusCode}
}
$faultWatch.Stop()
$faultCompleted = [DateTime]::UtcNow.ToString("o")
Start-Sleep -Seconds 4
$windowEnd = [DateTime]::UtcNow.ToString("o")
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = $env:OP1_PYTHON
if (-not $python) {
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCommand) { $python = $pythonCommand.Source }
}
if (-not $python -or -not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Set OP1_PYTHON or install system Python; snapshot capture requires Python." }
& $python (Join-Path $repoRoot "scripts/capture_lab_snapshot.py") --start $assessmentStart --end $windowEnd --output $SnapshotFile
if ($LASTEXITCODE -ne 0) { throw "Could not freeze truth-free telemetry before service recovery." }
if ($fault -eq "retry_storm") {
    $snapshotData = Get-Content -LiteralPath $SnapshotFile -Raw | ConvertFrom-Json
    $expectedFailures = if ($parameters.retry_failures) { [int]$parameters.retry_failures } else { 3 }
    $failedAttempts = @($snapshotData.logs.records | Where-Object {
        $_.raw.service -eq "orders" -and $_.raw.message -eq "payment attempt failed" -and $_.raw.order_id -eq $faultId
    })
    if ($failedAttempts.Count -lt $expectedFailures) { throw "Retry storm evidence is below the configured failure count for the unique fault order." }
}
if ($fault -eq "bad_release") {
    $snapshotData = Get-Content -LiteralPath $SnapshotFile -Raw | ConvertFrom-Json
    $dnsFailures = @($snapshotData.logs.records | Where-Object {
        $_.raw.service -eq "orders" -and $_.raw.order_id -eq $faultId -and
        ($_.raw.dependency_host -eq "inventory-v2" -or $_.raw.error_reason -match "No address associated|Name or service not known")
    })
    if ($faultStatus -notin @(502, 504) -or $dnsFailures.Count -eq 0) {
        throw "Bad-release evidence requires an upstream failure and matching synthetic DNS log."
    }
}

$env:LAB_FAULT = "none"
$env:LAB_ORDERS_VERSION = "v1"
$env:LAB_INVENTORY_URL = "http://inventory:8080"
docker compose @composeArgs up --no-build --force-recreate -d @scenarioServices
if ($LASTEXITCODE -ne 0) { throw "Could not disable fault for recovery." }
Wait-Ready
$recoveryWatch = [Diagnostics.Stopwatch]::StartNew()
$recoveryStatus = $null
try {
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:18080/checkout" -ContentType "application/json" -Body (@{order_id=$recoveryId}|ConvertTo-Json) -TimeoutSec 15 | Out-Null
    $recoveryStatus = 200
} catch { if ($_.Exception.Response) {$recoveryStatus=[int]$_.Exception.Response.StatusCode} }
$recoveryWatch.Stop()

$result = @{
    case_id=$case.case_id; scenario=$fault; trial_id=[guid]::NewGuid().ToString()
    parameters=$parameters
    timeline=@{
        assessment_start=$assessmentStart; assessment_window=@{start=$assessmentStart;end=$windowEnd}
        baseline_order_id=$baselineId; baseline_response_status=$baselineStatus; baseline_request_duration_ms=[math]::Round($baselineWatch.Elapsed.TotalMilliseconds,1)
        fault_window_start=$faultStart; fault_window_end=$windowEnd; fault_order_id=$faultId; fault_response_status=$faultStatus
        fault_response_error_type=$faultError; fault_request_duration_ms=[math]::Round($faultWatch.Elapsed.TotalMilliseconds,1); fault_request_completed=$faultCompleted
        recovery_order_id=$recoveryId; recovery_response_status=$recoveryStatus; recovery_request_duration_ms=[math]::Round($recoveryWatch.Elapsed.TotalMilliseconds,1)
    }
}
$parent = Split-Path -Parent $OutputFile
New-Item -ItemType Directory -Path $parent -Force | Out-Null
$result | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $OutputFile -Encoding utf8
Write-Host "scenario=$fault baseline=$baselineStatus/$([math]::Round($baselineWatch.Elapsed.TotalMilliseconds,1))ms fault=$faultStatus/$([math]::Round($faultWatch.Elapsed.TotalMilliseconds,1))ms recovery=$recoveryStatus/$([math]::Round($recoveryWatch.Elapsed.TotalMilliseconds,1))ms"
if ($null -eq $faultStatus -or $recoveryStatus -ne 200 -or
    ($fault -notin @("bad_release", "retry_storm") -and
        ($faultWatch.Elapsed.TotalMilliseconds -le $baselineWatch.Elapsed.TotalMilliseconds -or
         $faultWatch.Elapsed.TotalMilliseconds -le $recoveryWatch.Elapsed.TotalMilliseconds))) {
    throw "Fault did not create a measurable degradation followed by recovery."
}
