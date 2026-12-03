[CmdletBinding()]
param([string]$Python = "python")

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
& $Python (Join-Path $root 'scripts/op4_synthetic_demo.py') --output-root (Join-Path $root '.tmp')
if ($LASTEXITCODE -ne 0) { throw 'isolated synthetic approval dry-run failed' }
