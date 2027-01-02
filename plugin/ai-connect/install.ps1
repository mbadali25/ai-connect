# AI-Connect installation for Windows (Linux: install.sh)
#
# Usage (or double-click install.cmd for the interactive installation):
#   install.cmd -Client -Fingerprint SHA256  # Client: venv, config, Claude Code (no service, no admin)
#   install.cmd -Client -Plain   # a new client on plain ws:// (deprecated); -Port N: the Bridge's port
#   install.cmd -Server          # Server: Bridge task + firewall rule + everything the client gets (admin, via UAC)
#   install.cmd -Server -VpnSubnet 10.0.0.0/24  # firewall remote scope, default is Tailscale's 100.64.0.0/10
#   install.cmd -Client -Http    # also the HTTP/SSE task for other MCP clients
#   install.cmd -Update          # Update; detects what is installed
#   install.cmd -Status          # Show status
#   install.cmd -Uninstall       # Uninstall
#
# Config and the Claude Code registration are platform independent and live
# in installer.py; this script does the Windows part: venv, scheduled tasks
# (started at logon, restarted on failure) and the firewall rule. Tasks and
# firewall need administrator rights; the script then restarts itself
# elevated, but the tasks run as the user without elevation.
# The venv is per user and outside this directory (a plugin update replaces the
# directory): %USERPROFILE%\AppData\Local\ai-connect\venv, the one deploy uses;
# AI_CONNECT_HOME / AI_CONNECT_VENV move it.
# ASCII only: Windows PowerShell 5.1 misreads UTF-8 files without a BOM.

param(
    [switch]$Server,
    [switch]$Client,
    [switch]$Http,
    [switch]$Update,
    [switch]$Status,
    [switch]$Uninstall,
    # A new client's transport, as installer.py config takes it: the Bridge certificate's SHA-256, or plain
    # ws:// (deprecated), and the Bridge's port. Strings: what was given is passed on, installer.py checks it
    [string]$Fingerprint,
    [switch]$Plain,
    [string]$Port,
    # -Server's firewall rule allows only remote addresses in this range, not
    # the whole Private profile; default is Tailscale's CGNAT range. Set this
    # to your VPN's own subnet if it differs (e.g. WireGuard's 10.0.0.0/24)
    [string]$VpnSubnet = '100.64.0.0/10',
    # Set by Restart-Elevated: keep the elevated window open at the end
    [switch]$Elevated,
    # Set by Restart-Elevated: the account the tasks run as, from before elevation
    [string]$TaskUser,
    # Set by Restart-Elevated: AI_CONNECT_HOME / AI_CONNECT_VENV, which the elevated process does not inherit
    [string]$AiConnectHome,
    [string]$AiConnectVenv,
    # Set by Restart-Elevated: the directory the installer was started in (the elevated one is system32)
    [string]$ProjectDir
)

$ErrorActionPreference = 'Stop'
# On any error: show it, and keep an elevated window open so it can be read
trap {
    Write-Host "Error: $_" -ForegroundColor Red
    if ($Elevated) { Read-Host 'Press Enter to close this window' | Out-Null }
    exit 1
}
$Repo = $PSScriptRoot
# deploy\deploy_core.py spells the same place; hooks\watch.ps1 looks there first
if ($AiConnectHome) { $env:AI_CONNECT_HOME = $AiConnectHome }
if ($AiConnectVenv) { $env:AI_CONNECT_VENV = $AiConnectVenv }
# USERPROFILE, as Python's Path.home() and hooks\watch.ps1 read it
$UserHome = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }
$DefaultVenv = Join-Path $UserHome 'AppData\Local\ai-connect\venv'
$AppHome = if ($env:AI_CONNECT_HOME) { $env:AI_CONNECT_HOME } else { Join-Path $UserHome 'AppData\Local\ai-connect' }
$Venv = if ($env:AI_CONNECT_VENV) { $env:AI_CONNECT_VENV } else { Join-Path $AppHome 'venv' }
$Venv = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Venv)
# installer.py stage copies the plugin here; the MCP server and the tasks run from the copy
$Runtime = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath((Join-Path $AppHome 'runtime'))
$AppDir = $PSScriptRoot
$Python = Join-Path $Venv 'Scripts\python.exe'
# pythonw.exe runs without a console window
$PythonW = Join-Path $Venv 'Scripts\pythonw.exe'
# An install from before the venv moved has it in this directory
$OldVenv = Join-Path $Repo 'venv'
$ConfigFile = Join-Path $HOME '.config\ai-connect\config.yaml'
$BridgeTask = 'AI-Connect Bridge'
$HttpTask = 'AI-Connect MCP HTTP'
$FirewallRule = 'AI-Connect Bridge'
$HttpPort = 9998
# Fully qualified (MACHINE\user): a bare name such as "mp" is read by the
# task scheduler as an SDDL abbreviation (MP = an integrity level), not an
# account. Taken before elevation, so it is the user, not the admin who
# confirmed UAC.
if (-not $TaskUser) { $TaskUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name }

function Invoke-Native {
    # Windows PowerShell does not stop on a failing native command by itself
    param([string]$Command, [string[]]$Arguments)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command $($Arguments -join ' ') failed (exit code $LASTEXITCODE)" }
}

# -Fingerprint, -Plain and -Port as given ($PSBoundParameters: an empty value is passed on, not dropped), for
# installer.py
function Get-TransportArguments([Collections.IDictionary]$Given) {
    if ($Given.ContainsKey('Fingerprint')) { "--fingerprint=$($Given['Fingerprint'])" }
    if ($Given['Plain']) { '--plain' }
    if ($Given.ContainsKey('Port')) { "--port=$($Given['Port'])" }
}

# The same, for Restart-Elevated's command line: quoted, and refused where a value could leave its quotes
function Get-TransportSwitches([Collections.IDictionary]$Given) {
    foreach ($Name in 'Fingerprint', 'Port') {
        if (-not $Given.ContainsKey($Name)) { continue }
        $Value = [string]$Given[$Name]
        if ($Value -notmatch '^[A-Za-z0-9:=]*$') { throw "-$Name holds a character it cannot have" }
        "-$Name"
        "`"$Value`""
    }
    if ($Given['Plain']) { '-Plain' }
}

# The ports the firewall rule opens, by config.yaml (installer.py ports). None when they cannot be told
function Get-BridgePorts([string]$PythonExe, [string]$Installer) {
    $Answer = @(& $PythonExe $Installer 'ports')
    if ($LASTEXITCODE -ne 0) { return }
    foreach ($Line in $Answer) {
        if ($Line -match '^open (\d+(?: \d+)*)\s*$') { $Matches[1] -split ' ' }
    }
}

# Scoped to the VPN subnet, not the whole Private profile: anything else on the same LAN/profile must not be
# able to reach these ports. An existing rule keeps its scope and gets exactly the ports of the config
function Set-BridgeFirewall([string[]]$Ports, [string]$Scope) {
    if (-not $Ports) {
        Write-Warning "Firewall: the Bridge's ports cannot be read from config.yaml: no rule added or changed"
        return
    }
    $ExistingRule = Get-NetFirewallRule -DisplayName $FirewallRule -ErrorAction SilentlyContinue
    if (-not $ExistingRule) {
        New-NetFirewallRule -DisplayName $FirewallRule -Direction Inbound -Protocol TCP `
            -LocalPort $Ports -RemoteAddress $Scope -Action Allow -Profile Private | Out-Null
        Write-Host "  Firewall: port(s) $($Ports -join ', ') open for $Scope (private networks)" -ForegroundColor Green
        return
    }
    $Open = @((Get-NetFirewallPortFilter -AssociatedNetFirewallRule $ExistingRule).LocalPort)
    if ((@($Open | Sort-Object -Unique) -join ',') -ne (@($Ports | Sort-Object -Unique) -join ',')) {
        Set-NetFirewallRule -DisplayName $FirewallRule -LocalPort $Ports
        Write-Host "  Firewall: '$FirewallRule' now opens port(s) $($Ports -join ', ') only" -ForegroundColor Green
    }
}

function Test-Inside([string]$Child, [string]$Parent) {
    return ($Child.TrimEnd('\', '/') + '\').StartsWith(($Parent.TrimEnd('\', '/') + '\'), [StringComparison]::OrdinalIgnoreCase)
}

# A venv or runtime outside the profile: deploy\win_acl.ps1 restricts the ones the installer made to this
# user, Administrators and SYSTEM, and says whether it may be run from. $true inside the profile
function Test-SafeFolder([string]$Path, [hashtable]$Check) {
    if (Test-Inside $Path $UserHome) { return $true }
    & (Join-Path $Repo 'deploy\win_acl.ps1') -Path $Path -User $TaskUser @Check
    return $LASTEXITCODE -eq 0
}

$VenvCheck = @{
    Marks = '.ai-connect-installer,.ai-connect-shared,.ai-connect-requirements.sha256'
    Items = 'Scripts,Scripts\python.exe,pyvenv.cfg,Lib\site-packages'
    Children = '.,Scripts,Lib\site-packages'
    # What a venv holds: a marked folder with anything else in it was there before, and keeps its permissions
    Holds = 'pyvenv.cfg,Scripts,Lib,Include,share,etc,man,bin,lib64,DLLs,tcl,.gitignore,pip-selfcheck.json,desktop.ini,.lock,CACHEDIR.TAG,.ai-connect-*'
}

# The venv record is not written for a venv inside the project the installer was started in: the watcher
# hook of a session there does not take it, and a repository's own files are not to become the watcher's
function Test-InProject([string]$Path) {
    $From = if ($ProjectDir) { $ProjectDir } else { (Get-Location).ProviderPath }
    foreach ($Project in @($env:CLAUDE_PROJECT_DIR, $From)) {
        if (-not $Project) { continue }
        $Full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Project + '\')
        # A project that is the home or above it, or a drive's root, holds everything: not a reason
        if ((Test-Inside $UserHome $Full) -or $Full.TrimEnd('\') -match '^[A-Za-z]:$') { continue }
        if (Test-Inside $Path $Full) { return $true }
    }
    return $false
}

function Test-Task([string]$Name) {
    return [bool](Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue)
}

function Test-Admin {
    $Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal $Identity).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Restart-Elevated([string[]]$Switches) {
    # Logon tasks and firewall rules need administrator rights, even for the
    # own user; Windows asks once through UAC, then this script runs again
    Write-Host 'Tasks and firewall need administrator rights; Windows asks for them now...'
    $Arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"") + $Switches +
        @('-Elevated', '-TaskUser', "`"$TaskUser`"")
    # The elevated process starts with its own environment and in system32: the two variables go along as
    # full paths. No trailing backslash, which would escape the closing quote
    foreach ($Pair in @(@('-AiConnectHome', $env:AI_CONNECT_HOME), @('-AiConnectVenv', $env:AI_CONNECT_VENV))) {
        if (-not $Pair[1]) { continue }
        $Full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Pair[1]).TrimEnd('\')
        $Arguments += @($Pair[0], "`"$Full`"")
    }
    $From = if ($ProjectDir) { $ProjectDir } else { (Get-Location).ProviderPath }
    if ($From) { $Arguments += @('-ProjectDir', "`"$($From.TrimEnd('\'))`"") }
    $Run = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList $Arguments
    exit $Run.ExitCode
}

function Show-Status {
    Write-Host ''
    Write-Host '=== AI-Connect status ===' -ForegroundColor Blue
    foreach ($Task in @($BridgeTask, $HttpTask)) {
        if (Test-Task $Task) {
            Write-Host "  ${Task}: $((Get-ScheduledTask -TaskName $Task).State)"
        }
    }
    $Rule = Get-NetFirewallRule -DisplayName $FirewallRule -ErrorAction SilentlyContinue
    if ($Rule) {
        $Scope = (Get-NetFirewallAddressFilter -AssociatedNetFirewallRule $Rule).RemoteAddress -join ', '
        $Ports = (Get-NetFirewallPortFilter -AssociatedNetFirewallRule $Rule).LocalPort -join ', '
        Write-Host "  Firewall: port(s) $Ports open for $Scope"
    }
    if (Test-Path $ConfigFile) {
        Write-Host "  Config: $ConfigFile" -ForegroundColor Green
    } else {
        Write-Host '  Config: missing' -ForegroundColor Red
    }
    Write-Host ''
}

function Install-Task([string]$Name, [string]$Module) {
    $Action = New-ScheduledTaskAction -Execute $PythonW -Argument "-m $Module" -WorkingDirectory $AppDir
    $Trigger = New-ScheduledTaskTrigger -AtLogOn -User $TaskUser
    # Runs as the user without elevation, although registered from an elevated shell
    $Principal = New-ScheduledTaskPrincipal -UserId $TaskUser -LogonType Interactive -RunLevel Limited
    $Settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $Name -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
    Stop-ScheduledTask -TaskName $Name
    Start-ScheduledTask -TaskName $Name
    Write-Host "  $Name running" -ForegroundColor Green
}

# $true when Claude Code no longer has the ai-connect server. Its own preference: Windows PowerShell stops on a
# redirected stderr line otherwise
function Remove-McpRegistration([string]$Claude) {
    $ErrorActionPreference = 'Continue'
    $Said = (& $Claude mcp remove -s user ai-connect 2>&1 | Out-String)
    return ($LASTEXITCODE -eq 0) -or ($Said -match 'No MCP server named')
}

function Uninstall-AIConnect {
    # Asked before elevating, so an abort does not close the elevated window unseen
    if (-not $Elevated) {
        $Confirm = Read-Host 'Really uninstall AI-Connect? [y/N]'
        if ($Confirm -notmatch '^[yY]$') { Write-Host 'Aborted.'; exit 0 }
    }
    # Tasks and the firewall rule need administrator rights to remove; a
    # broken task may even be invisible to the user, so any trace counts
    $NeedsAdmin = (Test-Task $BridgeTask) -or (Test-Task $HttpTask) -or
        [bool](Get-NetFirewallRule -DisplayName $FirewallRule -ErrorAction SilentlyContinue)
    if ($NeedsAdmin -and -not (Test-Admin)) {
        Restart-Elevated @('-Uninstall')
    }

    foreach ($Task in @($HttpTask, $BridgeTask)) {
        if (Test-Task $Task) {
            Stop-ScheduledTask -TaskName $Task
            Unregister-ScheduledTask -TaskName $Task -Confirm:$false
            Write-Host "  $Task removed" -ForegroundColor Green
        }
    }
    if (Get-NetFirewallRule -DisplayName $FirewallRule -ErrorAction SilentlyContinue) {
        Remove-NetFirewallRule -DisplayName $FirewallRule
        Write-Host '  Firewall rule removed' -ForegroundColor Green
    }
    # Not the venv's Python where another account could have changed it
    $Candidates = @((Join-Path $OldVenv 'Scripts\python.exe'))
    if (Test-SafeFolder $Venv $VenvCheck) { $Candidates = @($Python) + $Candidates }
    $Unregister = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    $Unregistered = $false
    if ($Unregister) {
        # 3: installer.py found no Claude Code CLI, the MCP server may still be registered
        & $Unregister (Join-Path $Repo 'installer.py') 'unregister'
        if ($LASTEXITCODE -notin 0, 3) { throw "installer.py unregister failed (exit code $LASTEXITCODE)" }
        $Unregistered = $LASTEXITCODE -eq 0
    } else {
        # No venv (a plugin update left this directory without one): installer.py cannot run, but the
        # state hooks it wrote into Claude Code's settings would stay and fail on every prompt.
        # state_hooks.py needs only the standard library, so any Python 3 takes them out.
        $SysPython = $null
        foreach ($Candidate in 'python3', 'python', 'py') {
            $Found = Get-Command $Candidate -ErrorAction SilentlyContinue | Select-Object -First 1
            if (-not $Found) { continue }
            & $Found.Source -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>$null
            if ($LASTEXITCODE -eq 0) { $SysPython = $Found.Source; break }
        }
        if ($SysPython) {
            & $SysPython (Join-Path $Repo 'state_hooks.py') remove
        } else {
            [Console]::Error.WriteLine("  No Python 3 found (tried python3, python, py): the AI-Connect state hooks are still in Claude Code's settings.json. Remove the four peer_set_state hooks there by hand.")
        }
        # The registration is Claude Code's: its CLI removes it without the venv
        $Claude = (Get-Command claude -ErrorAction SilentlyContinue | Select-Object -First 1).Source
        $Native = Join-Path $UserHome '.local\bin\claude.exe'
        if (-not $Claude -and (Test-Path -LiteralPath $Native)) { $Claude = $Native }
        if ($Claude) { $Unregistered = Remove-McpRegistration $Claude }
        if ($Unregistered) {
            Write-Host '  AI-Connect MCP server removed from Claude Code'
        } else {
            Write-Host '  No venv to run here, and the MCP server was not unregistered: claude mcp remove -s user ai-connect'
        }
    }
    $ConfigDir = Split-Path $ConfigFile
    $DeleteConfig = Read-Host "Delete $ConfigDir with everything in it (config, token, logs, message history)? [y/N]"
    if ($DeleteConfig -match '^[yY]$') {
        # One by one: a running Claude Code session keeps its MCP client's
        # log open, and Windows does not delete open files
        $Locked = @()
        foreach ($Item in Get-ChildItem $ConfigDir -Recurse -File) {
            try { Remove-Item $Item.FullName -Force } catch { $Locked += $Item.FullName }
        }
        if ($Locked) {
            Write-Host '  In use, delete after closing Claude Code:' -ForegroundColor Yellow
            $Locked | ForEach-Object { Write-Host "    $_" }
        } else {
            Remove-Item -Recurse -Force $ConfigDir
            Write-Host '  Config deleted' -ForegroundColor Green
        }
    }
    Remove-Item -LiteralPath (Join-Path $Venv '.ai-connect-shared') -ErrorAction SilentlyContinue
    # Nothing of the installer's runs from the venv or the copy now: deploy uninstall --purge may then delete
    # the venv. Kept while the MCP server may still be registered
    if ($Unregistered) {
        Remove-Item -LiteralPath (Join-Path $Venv '.ai-connect-installer') -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath (Join-Path $Runtime '.ai-connect-runtime')) {
            Set-Content -LiteralPath (Join-Path $Runtime '.ai-connect-uninstalled') -Value '' -Encoding Ascii `
                -ErrorAction SilentlyContinue
        }
    }
    Write-Host ''
    if (Test-Path -LiteralPath (Join-Path $Runtime '.ai-connect-runtime')) {
        Write-Host "The copy the MCP server ran from stays: Remove-Item -Recurse `"$Runtime`""
    }
    Write-Host "The venv stays. deploy uses it too: remove it only if nothing deploy set up is still wanted: Remove-Item -Recurse `"$Venv`""
    if (Test-Path $OldVenv) { Write-Host "An older venv is in this directory too: Remove-Item -Recurse `"$OldVenv`"" }
    if ($Elevated) { Read-Host 'Done. Press Enter to close this window' | Out-Null }
    exit 0
}

if ($Uninstall) { Uninstall-AIConnect }
if ($Status) { Show-Status; exit 0 }

$Mode = ''
if ($Server) { $Mode = 'server' }
if ($Client) { $Mode = 'client' }

# An update keeps what is installed: the tasks tell server and HTTP, the
# config tells a plain client
if ($Update) {
    if (Test-Task $BridgeTask) { $Mode = 'server' } else { $Mode = 'client' }
    if (Test-Task $HttpTask) { $Http = $true }
    if ($Mode -eq 'client' -and -not (Test-Path $ConfigFile)) {
        Write-Host 'No installation found. Install first.' -ForegroundColor Red
        exit 1
    }
}

if (-not $Mode) {
    Write-Host 'Which installation?'
    Write-Host '  1) Client - joins a Bridge running elsewhere'
    Write-Host '  2) Server - this machine runs the Bridge (includes the client)'
    switch (Read-Host 'Choice [1/2]') {
        '1' { $Mode = 'client' }
        '2' { $Mode = 'server' }
        default { Write-Host 'Invalid choice. Aborted.' -ForegroundColor Red; exit 1 }
    }
    if ((Read-Host 'Also the HTTP/SSE task for other MCP clients (VS Code, Cursor, ...)? [y/N]') -match '^[yY]$') {
        $Http = $true
    }
}

if (($Mode -eq 'server' -or $Http) -and -not (Test-Admin)) {
    $Switches = @("-$Mode")
    if ($Http) { $Switches += '-Http' }
    # -VpnSubnet has a default, so it must be forwarded explicitly even when
    # the caller did not pass it -- otherwise the elevated relaunch silently
    # drops whatever value the caller set
    if ($Mode -eq 'server') { $Switches += @('-VpnSubnet', $VpnSubnet) }
    $Switches += @(Get-TransportSwitches $PSBoundParameters)
    Restart-Elevated $Switches
}

Write-Host ''
Write-Host "=== AI-Connect $Mode installation ===" -ForegroundColor Blue

Write-Host '[1/4] Python venv and dependencies...' -ForegroundColor Yellow
# Python from python.org brings the launcher "py", the Microsoft Store
# version only "python"
if (Get-Command py -ErrorAction SilentlyContinue) {
    $BasePython = @('py', '-3')
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $BasePython = @('python')
} else {
    Write-Host 'Python was not found (neither "py" nor "python"). Install Python 3.11 or newer.' -ForegroundColor Red
    exit 1
}
$BaseArgs = @($BasePython | Select-Object -Skip 1)
& $BasePython[0] @BaseArgs -c 'import sys; sys.exit(sys.version_info < (3, 11))'
if ($LASTEXITCODE -ne 0) {
    Write-Host "$($BasePython -join ' ') is not Python 3.11 or newer. Install a current Python." -ForegroundColor Red
    exit 1
}
# Outside the profile: restricted (or refused) before anything in it runs
if (-not (Test-SafeFolder $Venv ($VenvCheck + @{ Create = $true; Restrict = $true }))) {
    Write-Host "Nothing in $Venv was run: other accounts can change it (see above)." -ForegroundColor Red
    Write-Host '  Point AI_CONNECT_VENV / AI_CONNECT_HOME at a folder that does not exist yet, or inside your'
    Write-Host '  profile, or restrict this one to yourself, Administrators and SYSTEM, then run this again.'
    exit 1
}
# Made once, and made again only where its Python no longer runs
$VenvWorks = $false
if (Test-Path $Python) {
    & $Python -c 'import sys'
    $VenvWorks = $LASTEXITCODE -eq 0
}
if (-not $VenvWorks) {
    # venv alone keeps the old packages (Lib\site-packages is shared by every Python version). --clear
    # empties the folder, so only a venv that is ai-connect's: in the default place, or marked by an
    # installer or deploy. AI_CONNECT_VENV may point anywhere, at someone else's venv too
    $VenvArgs = @('-m', 'venv')
    $Ours = $Venv.TrimEnd('\', '/') -eq $DefaultVenv
    foreach ($Mark in '.ai-connect-installer', '.ai-connect-shared', '.ai-connect-requirements.sha256') {
        if (Test-Path -LiteralPath (Join-Path $Venv $Mark)) { $Ours = $true }
    }
    if ($Ours -and (Test-Path -LiteralPath (Join-Path $Venv 'pyvenv.cfg'))) { $VenvArgs += '--clear' }
    Invoke-Native $BasePython[0] ($BaseArgs + $VenvArgs + @($Venv))
    $VenvWorks = $false
    if (Test-Path $Python) {
        & $Python -c 'import sys'
        $VenvWorks = $LASTEXITCODE -eq 0
    }
    if (-not $VenvWorks) {
        Write-Host "The venv in $Venv was made, but $Python does not run." -ForegroundColor Red
        Write-Host '  Move that folder away, or point AI_CONNECT_VENV elsewhere, then run this again.'
        exit 1
    }
}
# An existing venv keeps the Python it was made with
& $Python -c 'import sys; sys.exit(sys.version_info < (3, 11))'
if ($LASTEXITCODE -ne 0) {
    Write-Host "$Python is not Python 3.11 or newer. Remove $Venv and run this again." -ForegroundColor Red
    exit 1
}
# .ai-connect-installer says the installer made this venv (hooks\watch.ps1 then runs this plugin's watcher).
# The digest is deploy.py's: removed first, so a failed pip leaves the venv reported as stale
$Digest = Join-Path $Venv '.ai-connect-requirements.sha256'
Set-Content -LiteralPath (Join-Path $Venv '.ai-connect-installer') -Value '' -Encoding Ascii
# Stays when deploy takes the mark above away: deploy uninstall --purge then keeps this venv
Set-Content -LiteralPath (Join-Path $Venv '.ai-connect-shared') -Value '' -Encoding Ascii
Remove-Item -LiteralPath $Digest -ErrorAction SilentlyContinue
# Windows does not replace a file a running process has loaded. The tasks this run registers again in
# step 4 are stopped first; sessions' MCP clients are not ours to stop, so a failure names them
$Stopped = @()
$Restarting = @()
if ($Mode -eq 'server') { $Restarting += $BridgeTask }
if ($Http) { $Restarting += $HttpTask }
foreach ($Task in $Restarting) {
    if ((Test-Task $Task) -and (Get-ScheduledTask -TaskName $Task).State -eq 'Running') {
        Stop-ScheduledTask -TaskName $Task
        $Stopped += $Task
    }
}
try {
    Invoke-Native $Python @('-m', 'pip', 'install', '-q', '--upgrade', 'pip')
    Invoke-Native $Python @('-m', 'pip', 'install', '-q', '--upgrade', '-r', (Join-Path $Repo 'requirements.txt'))
} catch {
    Write-Host 'pip failed. If it said "Access is denied", a running program still has the venv open:' -ForegroundColor Red
    Write-Host '  close every Claude Code session and other MCP client that uses AI-Connect, then run this again.'
    Get-Process -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path.StartsWith("$Venv\", [StringComparison]::OrdinalIgnoreCase) } |
        ForEach-Object { Write-Host "  running from the venv: $($_.ProcessName) (PID $($_.Id))" }
    throw
} finally {
    # Started again at once, pip failed or not: a later step that fails must not leave the Bridge stopped
    foreach ($Task in $Stopped) { Start-ScheduledTask -TaskName $Task }
}
# .NET, not Get-FileHash: Windows PowerShell started from PowerShell 7 can fail to load that cmdlet
$Sha = [Security.Cryptography.SHA256]::Create()
# CR dropped, as deploy.py does: line endings are not a change of pins
$Bytes = [byte[]]@([IO.File]::ReadAllBytes((Join-Path $Repo 'requirements.txt')) | Where-Object { $_ -ne 13 })
$Hash = $Sha.ComputeHash($Bytes)
Set-Content -LiteralPath $Digest -Value (-join ($Hash | ForEach-Object { $_.ToString('x2') })) -Encoding Ascii
Write-Host '  Dependencies up to date' -ForegroundColor Green

Write-Host '[2/4] Configuration...' -ForegroundColor Yellow
Invoke-Native $Python (@((Join-Path $Repo 'installer.py'), 'config', "--$Mode") + @(Get-TransportArguments $PSBoundParameters))
# A venv outside the default place: recorded beside the config, so the watcher hook finds it in a
# session that does not have the variables (and takes one outside the home, which it never does from them)
$ConfigDirNow = Join-Path $UserHome '.config\ai-connect'
if (Test-Path -LiteralPath (Join-Path $ConfigDirNow 'config.yaml')) {
    $VenvRecord = Join-Path $ConfigDirNow 'venv-path'
    if ($Venv.TrimEnd('\', '/') -eq $DefaultVenv) {
        Remove-Item -LiteralPath $VenvRecord -ErrorAction SilentlyContinue
    } elseif (Test-InProject $Venv) {
        Remove-Item -LiteralPath $VenvRecord -ErrorAction SilentlyContinue
        Write-Warning "$Venv is inside the directory this was started in: it is not recorded for the watcher hook. Use a venv outside the project."
    } else {
        Set-Content -LiteralPath $VenvRecord -Value $Venv -Encoding UTF8
    }
}

Write-Host '[3/4] Claude Code...' -ForegroundColor Yellow
# The runtime is run from (elevated in a server install): the same rule as the venv. A folder the installer
# did not make is left alone by stage and not run from, so it is not looked at
$RuntimeMarked = Test-Path -LiteralPath (Join-Path $Runtime '.ai-connect-runtime')
if ($RuntimeMarked -or -not (Test-Path -LiteralPath $Runtime) -or -not (Get-ChildItem -LiteralPath $Runtime -Force)) {
    if (-not (Test-SafeFolder $Runtime @{ Marks = '.ai-connect-runtime'; Items = 'installer.py,client,server';
                Children = '.,client,server'; Create = $true; Restrict = $true; Manifest = '.ai-connect-runtime'
                Holds = '.ai-connect-*,__pycache__,*.install-part,desktop.ini' })) {
        throw "nothing in $Runtime was run: other accounts can change it (see above)"
    }
}
Invoke-Native $Python @((Join-Path $Repo 'installer.py'), 'stage')
if ((Test-Path -LiteralPath (Join-Path $Runtime '.ai-connect-runtime')) -and
        (Test-Path -LiteralPath (Join-Path $Runtime 'installer.py'))) {
    $AppDir = $Runtime
}
Invoke-Native $Python @((Join-Path $AppDir 'installer.py'), 'claude')

Write-Host '[4/4] Services...' -ForegroundColor Yellow
if ($Mode -eq 'server') {
    Install-Task $BridgeTask 'server.main'
    Set-BridgeFirewall @(Get-BridgePorts $Python (Join-Path $AppDir 'installer.py')) $VpnSubnet
}
if ($Http) {
    $Listener = Get-NetTCPConnection -LocalPort $HttpPort -State Listen -ErrorAction SilentlyContinue
    if ($Listener -and -not (Test-Task $HttpTask)) {
        Write-Host "  Port $HttpPort is taken (process $($Listener[0].OwningProcess)); HTTP task not installed" -ForegroundColor Red
    } else {
        Install-Task $HttpTask 'client.http_server'
    }
}
if ($Mode -eq 'client' -and -not $Http) {
    Write-Host '  None needed for a client (Claude Code starts its own MCP client per session)'
}

Show-Status
if ($Mode -eq 'server') {
    Write-Host "Each other machine needs its own peer token: & `"$Python`" `"$(Join-Path $AppDir 'installer.py')`" add-peer <name>"
    Write-Host '  (on that machine, put the printed token in client.token and <name> in client.name)'
    Write-Host "  It also needs this Bridge's certificate fingerprint (ai-connect bridge cert show): .\install.cmd -Client -Fingerprint SHA256"
}
Write-Host 'Behaviour rules for Claude Code: add this line to ~/.claude/CLAUDE.md'
Write-Host "  @$((Join-Path $AppDir 'integrations\claude-code\CLAUDE.md') -replace '\\', '/')"
if ($Http) {
    Write-Host ''
    Write-Host 'Other MCP clients connect to http://127.0.0.1:9998/sse'
}
Write-Host ''
if ($Elevated) { Read-Host 'Done. Press Enter to close this window' | Out-Null }
