# Run on any joined machine. Shows `ai-connect status` (token masked) and exits 1
# when it reports a problem. The CLI itself exits 1 when the Bridge is unreachable or the pin is not met.
# It does not prove the Bridge accepts the token: ask Claude for peer_status.
#   check.ps1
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

$report = (& $cli status) -join "`n"
$code = $LASTEXITCODE
Write-Output $report
if ($code -ne 0 -or $report -cmatch 'NOT reachable|NOT USABLE|UNUSABLE|EXPIRED|peer name: \(not set\)|NOT SET|MISMATCH|not checked:|is not set') {
    [Console]::Error.WriteLine('CHECK FAILED')
    exit 1
}
Write-Output 'CHECK OK'
