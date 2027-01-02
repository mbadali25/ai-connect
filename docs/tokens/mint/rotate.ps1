# Run on the Bridge machine. Replaces a machine's token: revoke, then a new join code.
# The machine is OFF the Bridge until it redeems the new code (join.ps1 CODE_FILE -Force).
#   rotate.ps1 NAME BRIDGE_VPN_ADDRESS CODE_FILE [-Unrestricted]
# -Unrestricted: needed once auth.allow restricts some peer, for a machine of your own that has no
# entry. A restricted machine keeps its entry and needs no switch.
param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][string]$BridgeAddress,
    [Parameter(Mandatory)][string]$CodeFile,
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

# Before revoking: check that invite can run. `bridge cert show` loads what invite needs (PyYAML,
# cryptography, the config). Like invite, it makes the certificate if there is none.
$cert = (& $cli bridge cert show) -join "`n"
if ($LASTEXITCODE -ne 0) {
    Write-Output $cert
    [Console]::Error.WriteLine("ROTATE NOT STARTED: '$Name' is NOT revoked. Fix the error above (is the plugin's venv there?).")
    exit 1
}
if ($cert -match 'made a new') { Write-Output $cert }

$flag = @(if ($Unrestricted) { '--unrestricted' })
# Revokes nothing when the invite below would refuse the name
& $cli bridge revoke --name $Name --before-reissue @flag
if ($LASTEXITCODE -ne 0) {
    [Console]::Error.WriteLine("ROTATE NOT STARTED or not complete: read the message above, then ``bridge list``.")
    exit $LASTEXITCODE
}
& $cli bridge invite --name $Name --host $BridgeAddress --out $CodeFile @flag
if ($LASTEXITCODE -ne 0) {
    [Console]::Error.WriteLine("ROTATE HALF DONE: '$Name' is revoked and has NO new code. Fix the error, then run invite.ps1.")
    exit 1
}
