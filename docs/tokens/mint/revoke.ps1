# Run on the Bridge machine. Ends a machine's Bridge token and any unused join code.
# A running Bridge drops it within seconds. Does NOT remove the Tailscale node.
#   revoke.ps1 NAME
param([Parameter(Mandatory)][string]$Name)
$ErrorActionPreference = 'Stop'
# CLI: AI_CONNECT_DIR (the INSTALLED plugin directory) or AI_CONNECT_CLI must be set.
$cli = $env:AI_CONNECT_CLI
if (-not $cli) {
    $launcher = if ($env:OS -eq 'Windows_NT') { 'ai-connect.cmd' } else { 'ai-connect' }
    if (-not $env:AI_CONNECT_DIR) {
        throw 'set AI_CONNECT_DIR to the installed plugin directory (or AI_CONNECT_CLI to its bin/ai-connect)'
    }
    $cli = Join-Path $env:AI_CONNECT_DIR "bin/$launcher"
}
if (-not (Test-Path $cli)) { throw "ai-connect CLI not found at $cli" }

& $cli bridge revoke --name $Name
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $cli bridge list
exit $LASTEXITCODE
