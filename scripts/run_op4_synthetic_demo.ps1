[CmdletBinding()]
param([string]$Python = "python")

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
    & $Python (Join-Path $root 'scripts/op4_synthetic_demo.py') --output-root (Join-Path $root '.tmp')
    if ($LASTEXITCODE -ne 0) { throw 'isolated synthetic approval dry-run failed' }
} finally {
    if ($null -eq $previousPythonPath) {
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONPATH = $previousPythonPath
    }
}
