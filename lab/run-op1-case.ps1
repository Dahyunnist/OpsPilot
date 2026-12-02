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
$composeOverride = $env:OPSPILOT_COMPOSE_OVERRIDE
$deploymentFile = $env:OPSPILOT_PRIVATE_DEPLOYMENT_FILE
if (-not $composeOverride -or -not (Test-Path -LiteralPath $composeOverride -PathType Leaf) -or
    -not $deploymentFile -or -not (Test-Path -LiteralPath $deploymentFile -PathType Leaf)) {
    throw "A per-run private telemetry mount is required."
}
$outputRoot = [IO.Path]::GetFullPath((Split-Path -Parent $OutputFile))
$overridePath = [IO.Path]::GetFullPath($composeOverride)
if (-not $overridePath.StartsWith($outputRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Compose override must stay under this run output directory."
}
$composeArgs += @("-f", $overridePath)
$case = Get-Content -LiteralPath $CaseFile -Raw | ConvertFrom-Json
$caseRunGuid = [guid]::Empty
$caseSeed = 0L
if (-not [guid]::TryParse([string]$case.run_id, [ref]$caseRunGuid) -or
    -not [long]::TryParse([string]$case.seed, [ref]$caseSeed) -or
    $caseSeed -lt 0 -or $caseSeed -gt 4294967295) {
    throw "Case run_id and seed are required."
}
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
    db_pool_exhaustion = @{ pool_hold_seconds = @{ minimum = 1; maximum = 20; environment = "LAB_POOL_HOLD_SECONDS" } }
    double_root = @{
        sql_delay_seconds = @{ minimum = 0.1; maximum = 8.0; environment = "LAB_SQL_DELAY_SECONDS" }
        payment_delay_seconds = @{ minimum = 0.1; maximum = 8.0; environment = "LAB_PAYMENT_DELAY_SECONDS" }
        payment_timeout_seconds = @{ minimum = 0.05; maximum = 5.0; environment = "LAB_PAYMENT_TIMEOUT_SECONDS" }
    }
    bad_release = @{ orders_version = @{ values = @("v2", "v3"); environment = "LAB_ORDERS_VERSION" }; inventory_host = @{ values = @("inventory-v2", "inventory-v3"); environment = "LAB_INVENTORY_HOST" } }
    redis_unavailable = @{ redis_failure_mode = @{ values = @("unresolved_host"); environment = "LAB_REDIS_FAILURE_MODE" } }
    payment_reject = @{ payment_status = @{ values = @(429, 503); environment = "LAB_PAYMENT_REJECT_STATUS" } }
}
$allowedFaults = @("dependency_timeout", "db_pool_exhaustion", "retry_storm", "slow_sql", "inventory_latency", "bad_release", "redis_unavailable", "payment_reject", "double_root", "stale_inventory", "duplicate_delivery", "inventory_depleted")
$expectedService = if ($fault -eq "inventory_latency") { "inventory" } elseif ($fault -eq "payment_reject") { "payment" } else { "orders" }
if ($fault -notin $allowedFaults -or
    $case.injection.service -ne $expectedService) {
    throw "Only reviewed dependency_timeout, db_pool_exhaustion, retry_storm, slow_sql, inventory_latency, and bad_release cases are allowed."
}
$supportedParameters = if ($parameterRules.ContainsKey($fault)) { $parameterRules[$fault] } else { @{} }
foreach ($property in $parameters.PSObject.Properties) {
    if (-not $supportedParameters.ContainsKey($property.Name)) { throw "Unsupported parameter for selected fault." }
    $rule = $supportedParameters[$property.Name]
    if ($rule.ContainsKey("values")) {
        if ($property.Value -notin $rule.values) { throw "Fault parameter is outside its supported values." }
        if ($property.Name -eq "inventory_host") { Set-Item -Path "Env:$($rule.environment)" -Value "http://$($property.Value):8080" }
        else { Set-Item -Path "Env:$($rule.environment)" -Value ([string]$property.Value) }
        continue
    }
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
$env:LAB_INVENTORY_HOST = "inventory-v2"
$scenarioServices = @("orders", "payment")
if ($fault -in @("inventory_latency", "stale_inventory", "inventory_depleted")) { $scenarioServices += "inventory" }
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
if ($fault -eq "bad_release" -and -not $parameters.orders_version) {
    $env:LAB_ORDERS_VERSION = "v2"
    $env:LAB_INVENTORY_URL = "http://inventory-v2:8080"
} elseif ($fault -eq "bad_release") {
    $env:LAB_ORDERS_VERSION = [string]$parameters.orders_version
    $env:LAB_INVENTORY_URL = "http://$($parameters.inventory_host):8080"
}
docker compose @composeArgs up --no-build --force-recreate -d @scenarioServices
if ($LASTEXITCODE -ne 0) { throw "Could not enable reviewed fault." }
Wait-Ready
$faultStart = [DateTime]::UtcNow.ToString("o")
$deploymentVersion = if ($fault -eq "bad_release") { $env:LAB_ORDERS_VERSION } else { "v1" }
$deployment = @{record_id=[guid]::NewGuid().ToString();timestamp=$faultStart;service="orders";version=$deploymentVersion;run_id=$case.run_id;case_id=$case.case_id}|ConvertTo-Json -Compress
[IO.File]::AppendAllText($deploymentFile,$deployment+[Environment]::NewLine,[Text.UTF8Encoding]::new($false))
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
& $python (Join-Path $repoRoot "scripts/capture_lab_snapshot.py") --start $assessmentStart --end $windowEnd --output $SnapshotFile --run-id $case.run_id --case-id $case.case_id --seed $case.seed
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
    $expectedHost = if ($parameters.inventory_host) { [string]$parameters.inventory_host } else { "inventory-v2" }
    $expectedVersion = if ($parameters.orders_version) { [string]$parameters.orders_version } else { "v2" }
    $dnsFailures = @($snapshotData.logs.records | Where-Object {
        $_.raw.service -eq "orders" -and $_.raw.order_id -eq $faultId -and
        ($_.raw.dependency_host -eq $expectedHost -or $_.raw.error_reason -match "No address associated|Name or service not known")
    })
    $deploymentEvidence = @($snapshotData.deployments.records | Where-Object {
        $_.raw.service -eq "orders" -and $_.raw.version -eq $expectedVersion
    })
    if ($faultStatus -notin @(502, 504) -or $dnsFailures.Count -eq 0 -or $deploymentEvidence.Count -eq 0) {
        throw "Bad-release evidence requires an upstream failure, matching DNS log, and deployment record."
    }
}
if ($fault -eq "db_pool_exhaustion") {
    $snapshotData = Get-Content -LiteralPath $SnapshotFile -Raw | ConvertFrom-Json
    $poolEvidence = @($snapshotData.logs.records | Where-Object { $_.raw.order_id -eq $faultId -and $_.raw.message -eq "database sessions remain occupied" })
    if ($faultStatus -notin @(500, 502) -or $poolEvidence.Count -eq 0) { throw "Pool variant lacks correlated pressure and checkout failure evidence." }
}
if ($fault -eq "redis_unavailable") {
    $snapshotData = Get-Content -LiteralPath $SnapshotFile -Raw | ConvertFrom-Json
    $redisEvidence = @($snapshotData.logs.records | Where-Object { $_.raw.order_id -eq $faultId -and $_.raw.message -eq "cache connection failed" -and $_.raw.dependency_host -eq "redis-unavailable" -and $_.raw.error_type -eq "ConnectionError" })
    if ($faultStatus -ne 502 -or $redisEvidence.Count -eq 0) { throw "Redis host variant lacks a correlated resolver failure." }
}
if ($fault -eq "payment_reject") {
    $snapshotData = Get-Content -LiteralPath $SnapshotFile -Raw | ConvertFrom-Json
    $status = if ($parameters.payment_status) { [int]$parameters.payment_status } else { 503 }
    $paymentEvidence = @($snapshotData.logs.records | Where-Object { $_.raw.order_id -eq $faultId -and $_.raw.status -eq $status })
    if ($faultStatus -ne 502 -or $paymentEvidence.Count -eq 0) { throw "Payment rejection variant lacks matching status and checkout failure." }
}
if ($fault -eq "double_root") {
    $snapshotData = Get-Content -LiteralPath $SnapshotFile -Raw | ConvertFrom-Json
    $slowQuery = @($snapshotData.traces.records | Where-Object {
        $_.attributes.operation -eq "postgres.query" -and $_.attributes.duration_us -ge 1200000
    })
    $paymentTimeout = @($snapshotData.logs.records | Where-Object {
        $_.raw.service -eq "orders" -and $_.raw.order_id -eq $faultId -and
        $_.raw.message -eq "payment attempt failed" -and $_.raw.error_type -eq "TimeoutError"
    })
    if ($slowQuery.Count -eq 0 -or $paymentTimeout.Count -eq 0) {
        throw "Double-root evidence requires correlated slow SQL and payment timeout signals."
    }
}
if ($fault -eq "stale_inventory") {
    $snapshotData = Get-Content -LiteralPath $SnapshotFile -Raw | ConvertFrom-Json
    $stale = @($snapshotData.logs.records | Where-Object {
        $_.raw.service -eq "inventory" -and $_.raw.order_id -eq $faultId -and
        $_.raw.message -eq "inventory stale replica response"
    })
    if ($faultStatus -ne 200 -or $stale.Count -eq 0) { throw "Stale-inventory evidence is missing for the fault order." }
}
if ($fault -eq "duplicate_delivery") {
    $snapshotData = Get-Content -LiteralPath $SnapshotFile -Raw | ConvertFrom-Json
    $replayed = @($snapshotData.logs.records | Where-Object {
        $_.raw.service -eq "orders" -and $_.raw.order_id -eq $faultId -and
        $_.raw.message -eq "duplicate delivery replayed payment"
    })
    $paymentSpans = @($snapshotData.traces.records | Where-Object {
        $_.attributes.operation -eq "payment/charge" -and
        ($_.attributes.order_id -eq $faultId -or $_.attributes.'opspilot.order_id' -eq $faultId)
    })
    if ($faultStatus -ne 200 -or $replayed.Count -eq 0 -or $paymentSpans.Count -lt 2) {
        throw "Duplicate-delivery evidence requires a replay log and repeated payment spans."
    }
}
if ($fault -eq "inventory_depleted") {
    $snapshotData = Get-Content -LiteralPath $SnapshotFile -Raw | ConvertFrom-Json
    $exhausted = @($snapshotData.logs.records | Where-Object {
        $_.raw.service -eq "inventory" -and $_.raw.order_id -eq $faultId -and $_.raw.message -eq "inventory exhausted"
    })
    $rejected = @($snapshotData.logs.records | Where-Object {
        $_.raw.service -eq "orders" -and $_.raw.order_id -eq $faultId -and $_.raw.message -eq "inventory reservation rejected"
    })
    if ($faultStatus -ne 200 -or $exhausted.Count -eq 0 -or $rejected.Count -eq 0) {
        throw "Inventory-depleted evidence requires exhaustion and reservation rejection logs."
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
    case_id=$case.case_id; run_id=$case.run_id; seed=$case.seed; synthetic_only=$true
    gold_separation="expected_labels_not_in_snapshot"; scenario=$fault; trial_id=[guid]::NewGuid().ToString()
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
    ($fault -notin @("bad_release", "retry_storm", "db_pool_exhaustion", "redis_unavailable", "payment_reject", "stale_inventory", "duplicate_delivery", "inventory_depleted") -and
        ($faultWatch.Elapsed.TotalMilliseconds -le $baselineWatch.Elapsed.TotalMilliseconds -or
         $faultWatch.Elapsed.TotalMilliseconds -le $recoveryWatch.Elapsed.TotalMilliseconds))) {
    throw "Fault did not create a measurable degradation followed by recovery."
}
