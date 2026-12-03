[CmdletBinding()]
param(
    [string]$Python = "python",
    [ValidatePattern('^op4-demo-[A-Za-z0-9][A-Za-z0-9_-]{0,48}$')]
    [string]$CaseId = 'op4-demo-retest-01'
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$previousPythonPath = $env:PYTHONPATH
$pathSeparator = [IO.Path]::PathSeparator
if ([string]::IsNullOrWhiteSpace($previousPythonPath)) {
    $env:PYTHONPATH = $root
} else {
    $env:PYTHONPATH = "$root$pathSeparator$previousPythonPath"
}
try {
    Write-Host "Type the full approval text exactly: APPROVE $CaseId (do not enter only APPROVE)"
    & $Python (Join-Path $root 'scripts/op4_synthetic_demo.py') --output-root (Join-Path $root '.tmp') --case-id $CaseId
    if ($LASTEXITCODE -ne 0) { throw 'isolated synthetic approval dry-run failed' }
} finally {
    if ($null -eq $previousPythonPath) {
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONPATH = $previousPythonPath
    }
}
