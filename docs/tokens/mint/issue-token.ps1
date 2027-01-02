# Run on the Bridge machine. Makes a long-lived token (no expiry) for a machine that
# cannot use a join code. The token goes into an owner-only file, never to the screen.
#   issue-token.ps1 NAME TOKEN_FILE [-Unrestricted]
param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][string]$TokenFile,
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

& $cli bridge token --name $Name --out $TokenFile @flag
exit $LASTEXITCODE
