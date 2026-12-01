$ErrorActionPreference = "Stop"
$composeFiles = @("-f", (Join-Path $PSScriptRoot "compose.yaml"))
if ($env:OPSPILOT_COMPOSE_OVERRIDE) { $composeFiles += @("-f", $env:OPSPILOT_COMPOSE_OVERRIDE) }
$composeProjectArgs = @()
if ($env:OP1_COMPOSE_PROJECT) {
    if ($env:OP1_COMPOSE_PROJECT -notmatch '^opspilot-op1-[a-z0-9-]{8,48}$') { throw "Invalid OP1_COMPOSE_PROJECT." }
    $composeProjectArgs = @("-p", $env:OP1_COMPOSE_PROJECT)
}
docker compose @composeProjectArgs @composeFiles down
if ($LASTEXITCODE -ne 0) { throw "Compose failed to stop the lab." }
