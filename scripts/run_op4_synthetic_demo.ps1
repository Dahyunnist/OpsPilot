[CmdletBinding()]
param([string]$Python = "python")

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$caseDirectory = Join-Path $root '.tmp'
$runTag = [guid]::NewGuid().ToString('N')
$reportPath = Join-Path $caseDirectory "op4-synthetic-demo-$runTag.json"
$approvalDirectory = Join-Path $root 'var/action-approvals'
$auditPath = Join-Path $root 'var/action-audit.jsonl'

New-Item -ItemType Directory -Force -Path $caseDirectory | Out-Null
& $Python (Join-Path $root 'scripts/op4_synthetic_demo.py') --output $reportPath | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'synthetic report generation failed' }
$report = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json
if (-not $report.synthetic_only -or $report.recommendation.action -ne 'rollback_release' -or
    $report.recommendation.target -ne 'orders' -or $report.recommendation.environment -ne 'test' -or
    $report.evidence_refs.Count -lt 1 -or $report.run_id -notmatch '^op4-demo-run-') {
    throw 'synthetic report verification failed'
}

$before = @()
if (Test-Path -LiteralPath $approvalDirectory) {
    $before = @(Get-ChildItem -LiteralPath $approvalDirectory -Filter '*.json' | Select-Object -ExpandProperty Name)
}
$expected = "APPROVE $($report.incident_id)"
$confirmation = Read-Host "本地测试演示。输入精确确认语：$expected"
if ($confirmation -cne $expected) { throw 'human confirmation mismatch; no approval issued' }

$approvalOutput = @($confirmation | & $Python -m opspilot.action_cli approve --case-id $report.incident_id `
    --action rollback_release --target orders --environment test --actor-id local-release-manager `
    --identity-mode local-test --investigation-report $reportPath 2>&1)
if ($LASTEXITCODE -ne 0) { throw 'signed approval failed' }
$after = @(Get-ChildItem -LiteralPath $approvalDirectory -Filter '*.json' | Where-Object { $_.Name -notin $before })
if ($after.Count -ne 1) { throw 'expected exactly one new local approval ticket' }

$dryOutput = @(& $Python -m opspilot.action_cli dry-run --approval-file $after[0].FullName `
    --investigation-report $reportPath --environment test --dry-run --actor-id local-release-manager `
    --identity-mode local-test 2>&1)
if ($LASTEXITCODE -ne 0) { throw 'signed dry-run failed' }
$result = ($dryOutput -join "`n") | ConvertFrom-Json
$auditLines = Get-Content -LiteralPath $auditPath
$event = $null
foreach ($line in $auditLines) {
    $candidate = $line | ConvertFrom-Json
    if ($candidate.event_type -eq 'dry_run_completed' -and $candidate.case_id -eq $report.incident_id) { $event = $candidate }
}
if (-not $event) { throw 'dry_run_completed audit event missing' }
if ($result.status -ne 'simulated_execution' -or $result.rollback_verification.status -ne 'simulated_pass' -or
    $result.rollback_verification.real_environment_verified -ne $false -or
    $result.external_system_calls -ne 0 -or $result.external_writes -ne 0 -or
    $event.external_system_calls -ne 0 -or $event.external_writes -ne 0) {
    throw 'simulation audit verification failed'
}
Write-Output (@{status='verified_simulated_only'; case_id=$report.incident_id; run_id=$report.run_id;
    external_calls=0; external_writes=0; real_environment_verified=$false} | ConvertTo-Json -Compress)

