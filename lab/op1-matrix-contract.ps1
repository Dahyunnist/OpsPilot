function Get-SpanService($Trace, $Span) {
    $process = $Trace.processes.PSObject.Properties[$Span.processID]
    if ($process) { return $process.Value.serviceName }
    return $null
}

function Get-SpanTag($Span, [string]$Key) {
    $tag = @($Span.tags | Where-Object { $_.key -eq $Key } | Select-Object -First 1)
    if ($tag.Count) { return $tag[0].value }
    return $null
}

function Test-InEvidenceWindow($Timestamp, [string]$Start, [string]$End) {
    try {
        $instant = if ($Timestamp -is [DateTimeOffset]) { $Timestamp } elseif ($Timestamp -is [DateTime]) { [DateTimeOffset]$Timestamp.ToUniversalTime() } else { [DateTimeOffset]::Parse([string]$Timestamp) }
        return $instant -ge [DateTimeOffset]::Parse($Start) -and $instant -lt [DateTimeOffset]::Parse($End)
    } catch { return $false }
}

function Select-Op1MatrixCases($Cases, [string[]]$Faults) {
    $requested = @($Faults | Where-Object { $_ })
    if (-not $requested.Count) { return @($Cases) }
    if (@($requested | Select-Object -Unique).Count -ne $requested.Count) {
        throw "Fault filter contains duplicates."
    }
    $known = @($Cases | ForEach-Object { $_.fault })
    $unknown = @($requested | Where-Object { $_ -notin $known })
    if ($unknown.Count) { throw "Fault filter contains unknown scenarios." }
    $selected = @($Cases | Where-Object { $_.fault -in $requested })
    if ($selected.Count -ne $requested.Count) { throw "Fault filter must select each scenario exactly once." }
    return $selected
}

function Get-WindowSpans($TraceData, [string]$Start, [string]$End, [string]$OrderId) {
    $epochTicks = [DateTimeOffset]::new(1970,1,1,0,0,0,[TimeSpan]::Zero).UtcDateTime.Ticks
    $fromTicks = ([DateTimeOffset]::Parse($Start)).UtcDateTime.Ticks
    $toTicks = ([DateTimeOffset]::Parse($End)).UtcDateTime.Ticks
    $spans = @()
    foreach ($trace in @($TraceData)) {
        foreach ($span in @($trace.spans)) {
            $spanTicks = $epochTicks + ([long]$span.startTime * 10)
            if ($spanTicks -ge $fromTicks -and $spanTicks -lt $toTicks) {
                $spanOrderId = Get-SpanTag $span "opspilot.order_id"
                if ($OrderId -and $spanOrderId -ne $OrderId) { continue }
                $spans += [pscustomobject]@{
                    service = (Get-SpanService $trace $span)
                    trace_id = $trace.traceID
                    span_id = $span.spanID
                    operation = $span.operationName
                    start = [long]$span.startTime
                    duration = [long]$span.duration
                    status = Get-SpanTag $span "http.response.status_code"
                    order_id = $spanOrderId
                    attributes = @($span.tags | Where-Object { $_.key -in @("opspilot.order_id", "http.response.status_code") } | ForEach-Object { [pscustomobject]@{key=$_.key;value=$_.value} })
                }
            }
        }
    }
    return $spans
}

function Get-ObservedSignals($Case, [string]$OrderId, $Logs, $Deployments, $TraceData, [string]$Start, [string]$End, [string]$RunId = "") {
    $Logs = @($Logs | Where-Object { Test-InEvidenceWindow $_.timestamp $Start $End })
    $Deployments = @($Deployments | Where-Object { Test-InEvidenceWindow $_.timestamp $Start $End })
    $spans = @(Get-WindowSpans $TraceData $Start $End $OrderId)
    $results = @()
    foreach ($signal in $Case.must_observe) {
        $matches = @()
        switch ($signal) {
            "orders_db_errors" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.order_id -eq $OrderId -and $_.severity -eq "error" -and $_.message -eq "request failed" -and $_.error_type }) }
            "db_session_pressure" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.order_id -eq $OrderId -and $_.message -eq "database sessions remain occupied" }) }
            "payment_latency" { $matches = @($spans | Where-Object { $_.service -eq "payment" -and $_.operation -match "charge" -and $_.duration -ge 500000 }) }
            "orders_timeout" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.order_id -eq $OrderId -and $_.message -eq "payment attempt failed" -and $_.error_type -eq "TimeoutError" }) }
            "orders_v2" { $matches = @($Deployments | Where-Object { $_.service -eq "orders" -and $_.version -eq "v2" }) }
            "inventory_connection_errors" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.order_id -eq $OrderId -and $_.message -eq "inventory dependency failed" -and ($_.dependency_host -eq "inventory-v2" -or $_.error_reason -match "No address associated|Name or service not known") }) }
            "postgres_slow_query" { $matches = @($spans | Where-Object { $_.operation -eq "postgres.query" }) }
            "orders_latency" { $matches = @($spans | Where-Object { $_.service -eq "orders" -and $_.operation -match "orders" -and $_.duration -ge 750000 }) }
            "payment_attempts" { $matches = @($Logs | Where-Object { $_.service -eq "payment" -and $_.order_id -eq $OrderId -and $_.message -eq "request returned an error response" -and [int]$_.status -eq 503 }) }
            "orders_retry_logs" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.order_id -eq $OrderId -and $_.message -eq "payment attempt failed" }) }
            "inventory_duration" { $matches = @($spans | Where-Object { $_.service -eq "inventory" -and $_.operation -match "reserve" -and $_.duration -ge 750000 }) }
            "payment_503" { $matches = @($Logs | Where-Object { $_.service -eq "payment" -and $_.order_id -eq $OrderId -and $_.message -eq "request returned an error response" -and [int]$_.status -eq 503 }) }
            "orders_payment_attempt_failure" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.order_id -eq $OrderId -and $_.message -eq "payment attempt failed" -and $_.error_type -eq "HTTPError" }) }
            "inventory_stale_replica_response" { $matches = @($Logs | Where-Object { $_.service -eq "inventory" -and $_.order_id -eq $OrderId -and $_.message -eq "inventory stale replica response" }) }
            "inventory_remaining_20" { $matches = @($Logs | Where-Object { $_.service -eq "inventory" -and $_.order_id -eq $OrderId -and $_.message -eq "inventory stale replica response" -and [int]$_.remaining -eq 20 }) }
            "duplicate_delivery_replayed_payment" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.message -eq "duplicate delivery replayed payment" -and $_.order_id -eq $OrderId }) }
            "same_order_id" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.message -eq "duplicate delivery replayed payment" -and $_.order_id -eq $OrderId }) }
            "cache_connection_failed" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.order_id -eq $OrderId -and $_.message -eq "cache connection failed" }) }
            "orders_cache_error" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.order_id -eq $OrderId -and $_.message -eq "request failed" -and $_.error_type -match "ConnectionError" }) }
            "inventory_remaining_zero" { $matches = @($Logs | Where-Object { $_.service -eq "inventory" -and $_.order_id -eq $OrderId -and $_.message -eq "inventory exhausted" -and [int]$_.remaining -eq 0 }) }
            "reservation_rejected" { $matches = @($Logs | Where-Object { $_.service -eq "orders" -and $_.message -eq "inventory reservation rejected" -and $_.order_id -eq $OrderId }) }
            default { throw "No observable-signal mapping for: $signal" }
        }
        $minimumCount = if ($signal -in @("payment_attempts", "orders_retry_logs")) { 3 } else { 1 }
        $source = if ($signal -eq "orders_v2") { "deployments" } elseif ($signal -in @("payment_latency", "postgres_slow_query", "orders_latency", "inventory_duration")) { "traces" } else { "logs" }
        $references = @($matches | ForEach-Object {
            $recordId = if ($_.record_id) { $_.record_id }
                elseif ($source -eq "traces") { "$($_.trace_id):$($_.span_id)" }
                else { "$($_.service):$($_.timestamp):$($_.message):$($_.order_id)" }
            $attributes = $_.attributes
            if ($source -eq "logs") {
                $attributes = @($_.PSObject.Properties | Where-Object { $_.Name -in @("severity", "service_version", "error_type", "dependency_host", "status", "attempt", "remaining", "path") } | ForEach-Object { [pscustomobject]@{key=$_.Name;value=$_.Value} })
            }
            [pscustomobject]@{run_id=$RunId;window_start=$Start;window_end=$End;source=$source;record_id=$recordId;service=$_.service;timestamp=$_.timestamp;trace_id=$_.trace_id;span_id=$_.span_id;operation=$_.operation;message=$_.message;order_id=$_.order_id;attributes=$attributes}
        })
        $results += [pscustomobject]@{name=$signal;observed=($matches.Count -ge $minimumCount);match_count=$matches.Count;minimum_count=$minimumCount;evidence=$references;query_scope=@{run_id=$RunId;start=$Start;end=$End;order_id=$OrderId;source=$source};raw_matches=$references}
    }
    return $results
}

function Test-MatrixScenarioPass($Evidence) {
    return ($Evidence.ExpectedStatusObserved -and $Evidence.VersionObserved -and $Evidence.DnsObserved -and @($Evidence.Logs).Count -gt 0 -and @($Evidence.TraceSpans).Count -gt 0 -and @($Evidence.SignalResults | Where-Object { -not $_.observed }).Count -eq 0)
}
