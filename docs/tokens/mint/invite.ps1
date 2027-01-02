# Run on the Bridge machine. Makes a single-use join code for one new machine.
# The code goes into an owner-only file, never to the screen.
#   invite.ps1 NAME BRIDGE_VPN_ADDRESS CODE_FILE [EXPIRY] [-Unrestricted]   EXPIRY: 1h (default), 30m, up to 24h
param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][string]$BridgeAddress,
    [Parameter(Mandatory)][string]$CodeFile,
    [string]$Expiry = '1h',
    [switch]$Unrestricted
)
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
$flag = @(if ($Unrestricted) { '--unrestricted' })

& $cli bridge invite --name $Name --host $BridgeAddress --out $CodeFile --expiry $Expiry @flag
exit $LASTEXITCODE
