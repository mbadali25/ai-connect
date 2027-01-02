# Run on the NEW machine, with the VPN up. Makes the per-user venv, redeems the
# join code and registers AI-Connect with Claude Code. No token is shown.
#   join.ps1 CODE_FILE [-Force]      -Force replaces a token this machine already has
# AI_CONNECT_DIR: the INSTALLED plugin directory (default: this checkout's plugin/ai-connect).
param(
    [Parameter(Mandatory)][string]$CodeFile,
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path $CodeFile)) { throw "no such code file: $CodeFile" }
try { $content = Get-Content -LiteralPath $CodeFile -Raw } catch { throw "cannot read the code file: $CodeFile" }
if (-not "$content".Trim()) { throw "code file is blank: $CodeFile" }
$plugin = if ($env:AI_CONNECT_DIR) { $env:AI_CONNECT_DIR } else { Join-Path $PSScriptRoot '../../../plugin/ai-connect' }
$requirements = Join-Path $plugin 'requirements.txt'
if (-not (Test-Path $requirements)) { throw "not a plugin directory: $plugin" }
$windows = $env:OS -eq 'Windows_NT'
# The per-user place the installers use
$defaultHome = Join-Path $HOME $(if ($windows) { 'AppData/Local/ai-connect' } else { '.local/share/ai-connect' })
$appHome = if ($env:AI_CONNECT_HOME) { $env:AI_CONNECT_HOME } else { $defaultHome }
$venv = if ($env:AI_CONNECT_VENV) { $env:AI_CONNECT_VENV } else { Join-Path $appHome 'venv' }
$venvPython = Join-Path $venv $(if ($windows) { 'Scripts/python.exe' } else { 'bin/python' })
$launcher = Join-Path $plugin $(if ($windows) { 'bin/ai-connect.cmd' } else { 'bin/ai-connect' })

# 1. the venv
if (-not (Test-Path $venvPython)) {
    $made = $false
    foreach ($candidate in 'python3', 'python', 'py') {
        $found = Get-Command $candidate -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $found) { continue }
        & $found.Source -c 'import sys; sys.exit(sys.version_info < (3, 11))' *> $null
        if ($LASTEXITCODE -ne 0) { continue }
        & $found.Source -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw 'venv creation failed' }
        $made = $true
        break
    }
    if (-not $made) { throw 'no Python 3.11+ found' }
}
& $venvPython -m pip install -q -r $requirements
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }

# 2. redeem the code (the CLI deletes the code file once it is used)
$extra = @(if ($Force) { '--force' })
& $launcher join --code-file $CodeFile @extra
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 3. MCP server and state hooks
Write-Output "join.ps1: registering with Claude Code now (the 'Next:' step above)."
& $venvPython (Join-Path $plugin 'installer.py') claude
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Output "join.ps1: registered; you do not need to run the 'Next:' command."
exit 0
