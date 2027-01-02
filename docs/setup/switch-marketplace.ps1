# Switch AI Connect from the useful-claude-add-ons marketplace to the ai-connect one, or upgrade a
# machine that is already on ai-connect@ai-connect (Windows; also runs under pwsh on macOS and
# Linux). Twin: switch-marketplace.sh. Page: 06-switch-marketplace.md.
#
# Usage:
#   .\switch-marketplace.ps1 -DryRun          # show what would happen, change nothing
#   .\switch-marketplace.ps1                  # back up, then swap or upgrade the plugin
#   .\switch-marketplace.ps1 -RunInstaller    # swap, then run the new client installer
#   -ClaudeDir DIR     Claude Code's config folder, when it is not the default
#
# An upgrade removes the ai-connect marketplace, adds it again from where it was added, reinstalls,
# and on a plain, configured client runs the client installer without being asked.
# It never stops a process or a session, never runs a server install, never edits
# ~/.config/ai-connect itself (config.yaml is copied into the backup), keeps the old marketplace,
# and prints no file contents.
# ASCII only: Windows PowerShell 5.1 misreads UTF-8 files without a BOM.

param(
    [switch]$DryRun,
    [switch]$RunInstaller,
    [string]$ClaudeDir
)

$ErrorActionPreference = 'Stop'
$OldId = 'ai-connect@useful-claude-add-ons'
$NewId = 'ai-connect@ai-connect'
$NewMarket = 'ai-connect'
$NewRepo = 'mbadali25/ai-connect'
$OnWindows = $env:OS -eq 'Windows_NT'
$UserHome = if ($OnWindows -and $env:USERPROFILE) { $env:USERPROFILE } else { $HOME }

function Stop-Switch([string]$Message) {
    [Console]::Error.WriteLine("switch-marketplace: $Message")
    exit 1
}

# A folder given here or in the environment is also where Claude Code keeps .claude.json.
# It is passed on to claude and the installer only when it was chosen that way.
$Chosen = if ($ClaudeDir) { $ClaudeDir } else { $env:CLAUDE_CONFIG_DIR }
# The variable outlives the script in the caller's session, so it is put back at the end
$PriorConfigDir = $env:CLAUDE_CONFIG_DIR
try {
if ($Chosen) {
    # [IO.File] resolves against the process's folder, not this location, and does not know "~"
    $Chosen = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Chosen)
    $env:CLAUDE_CONFIG_DIR = $Chosen
    $Dir = $Chosen
    $ClaudeJson = Join-Path $Chosen '.claude.json'
} else {
    $Dir = Join-Path $UserHome '.claude'
    $ClaudeJson = Join-Path $UserHome '.claude.json'
}
$Plugins = Join-Path $Dir 'plugins'

$Found = Get-Command claude -ErrorAction SilentlyContinue | Select-Object -First 1
if ($Found) {
    $Claude = $Found.Source
} else {
    $Exe = if ($OnWindows) { 'claude.exe' } else { 'claude' }
    $Claude = Join-Path (Join-Path (Join-Path $UserHome '.local') 'bin') $Exe
    if (-not (Test-Path -LiteralPath $Claude)) { Stop-Switch 'Claude Code (claude) was not found' }
}

function Test-Installed([string]$Id) {
    $File = Join-Path $Plugins 'installed_plugins.json'
    if (Test-Path -LiteralPath $File) {
        return (Get-Content -LiteralPath $File -Raw) -match [regex]::Escape("`"$Id`"")
    }
    return (& $Claude plugin list | Out-String) -match [regex]::Escape($Id)
}

function Test-MarketAdded {
    $File = Join-Path $Plugins 'known_marketplaces.json'
    return (Test-Path -LiteralPath $File) -and
        ((Get-Content -LiteralPath $File -Raw) -match ('"' + [regex]::Escape($NewMarket) + '"\s*:'))
}

# One marketplace's version folders, oldest first; only plain x.y.z names
function Get-CachedVersion([string]$Market) {
    $Root = Join-Path (Join-Path (Join-Path $Plugins 'cache') $Market) 'ai-connect'
    if (-not (Test-Path -LiteralPath $Root)) { return }
    Get-ChildItem -LiteralPath $Root -Directory | Where-Object { $_.Name -match '^\d+\.\d+\.\d+$' } |
        Sort-Object { [version]$_.Name } | ForEach-Object { $_.Name }
}

# The folder of the version Claude Code has installed (user scope first); nothing when unknown
function Get-InstalledDir {
    $File = Join-Path $Plugins 'installed_plugins.json'
    if (-not (Test-Path -LiteralPath $File)) { return }
    try { $Entries = @((Get-Content -LiteralPath $File -Raw | ConvertFrom-Json).plugins.$NewId) } catch { return }
    $Entries | Where-Object { $_.installPath } | Sort-Object { $_.scope -ne 'user' } |
        Select-Object -First 1 | ForEach-Object { $_.installPath }
}

# Where the marketplace was added from, as "plugin marketplace add" takes it. Nothing when that
# cannot be told, so that an upgrade does not remove a marketplace it cannot add again.
function Get-RecordedSource([string]$File) {
    try { $Recorded = (Get-Content -LiteralPath $File -Raw | ConvertFrom-Json).$NewMarket.source } catch { return }
    if (-not $Recorded) { return [pscustomobject]@{ Value = $NewRepo; Local = $false } }
    $Kind = [string]$Recorded.source
    $Key = @{ github = 'repo'; git = 'url'; url = 'url'; directory = 'path'; file = 'path' }[$Kind]
    if (-not $Key -or -not $Recorded.$Key) { return }
    $Value = [string]$Recorded.$Key
    # "add" clones an https URL only when it ends in .git (or is an Azure DevOps one); any other
    # is read as a marketplace.json file
    if ($Kind -eq 'git' -and $Value -match '^https?://') {
        $Base, $Query = $Value -split '\?', 2
        $Base = $Base.TrimEnd('/')
        if ($Base -notmatch '\.git$' -and $Base -notmatch '/_git/') {
            $Value = "$Base.git"
            if ($null -ne $Query) { $Value = "$Value`?$Query" }
        }
    }
    if ($Recorded.ref -and ($Kind -eq 'github' -or $Kind -eq 'git')) { $Value = "$Value#$($Recorded.ref)" }
    [pscustomobject]@{ Value = $Value; Local = ($Kind -eq 'directory' -or $Kind -eq 'file') }
}

# A source may carry a sign-in before an "@" or a token in a query; neither is ever printed.
# A password may itself hold "@", "/" or "?", so this hides too much rather than too little.
function Hide-SignIn([string]$Text) {
    $Scheme = ''
    $Rest = $Text
    $At = $Text.IndexOf('://')
    if ($At -ge 0) {
        $Scheme = $Text.Substring(0, $At + 3)
        $Rest = $Text.Substring($At + 3)
    } elseif ($Text -match '^([A-Za-z]:[\\/]|[\\/.~])') {
        return $Text
    }
    $Query = ''
    $Mark = $Rest.IndexOf('?')
    if ($Mark -ge 0) {
        if ($Rest.Substring($Mark + 1).Contains('@')) { return "$Scheme***" }
        $Rest = $Rest.Substring(0, $Mark)
        $Query = '?***'
    }
    $Last = $Rest.LastIndexOf('@')
    # Without a scheme, "git@host:path" holds no secret; "user:secret@host:path" does
    if ($Last -ge 0 -and ($Scheme -or $Rest.Substring(0, $Rest.IndexOf('@')).Contains(':'))) {
        $Rest = '***@' + $Rest.Substring($Last + 1)
    }
    "$Scheme$Rest$Query"
}

# One single-quoted word, so that a printed command can be pasted as it is and nothing in it runs.
# PowerShell also ends such a string at the typographic single quotes.
function Get-Quoted([string]$Text) { "'" + ($Text -replace "(['\u2018\u2019\u201A\u201B])", '$1$1') + "'" }
# The same, only where it is needed
function Get-Shown([string]$Text) {
    if ($Text -match '^[A-Za-z0-9._/\\:=+-][A-Za-z0-9._/\\:@=+-]*$') { $Text } else { Get-Quoted $Text }
}
function Get-ClaudeShown {
    $Word = Get-Shown $Claude
    if ($Word -ne $Claude) { "& $Word" } else { $Word }
}

# claude may be a .cmd shim, which cmd.exe runs: there "&" and the like in an argument would be
# read as commands. So cmd.exe is called here, with each such argument quoted.
$IsBatch = $OnWindows -and $Claude -match '\.(cmd|bat)$'
# The exit code goes to $script:ClaudeExit, so that claude's own output is not captured
function Invoke-Claude([string[]]$Arguments) {
    if (-not $IsBatch) {
        & $Claude @Arguments
        $script:ClaudeExit = $LASTEXITCODE
        return
    }
    $Words = foreach ($A in $Arguments) { if ($A -match '[\s&|<>^(),;=]') { "`"$A`"" } else { $A } }
    $Start = New-Object System.Diagnostics.ProcessStartInfo
    $Start.FileName = Join-Path ([Environment]::SystemDirectory) 'cmd.exe'
    $Start.Arguments = "/d /v:off /s /c `"`"$Claude`" $($Words -join ' ')`""
    $Start.UseShellExecute = $false
    $Start.WorkingDirectory = (Get-Location).ProviderPath
    $Process = [System.Diagnostics.Process]::Start($Start)
    $Process.WaitForExit()
    $script:ClaudeExit = $Process.ExitCode
}

# The version a plugin folder holds; its own name when plugin.json does not say
function Get-VersionIn([string]$Folder) {
    try {
        $File = Join-Path (Join-Path $Folder '.claude-plugin') 'plugin.json'
        $Version = (Get-Content -LiteralPath $File -Raw | ConvertFrom-Json).version
        if ($Version) { return $Version }
    } catch { Write-Verbose 'no readable plugin.json' }
    $Name = Split-Path -Leaf $Folder
    if ($Name -match '^\d+\.\d+\.\d+$') { $Name }
}

# The version the added marketplace ships; nothing when it cannot be read
function Get-ShippedVersion {
    try {
        $Known = Get-Content -LiteralPath (Join-Path $Plugins 'known_marketplaces.json') -Raw | ConvertFrom-Json
        $File = Join-Path (Join-Path $Known.$NewMarket.installLocation '.claude-plugin') 'marketplace.json'
        $Listed = (Get-Content -LiteralPath $File -Raw | ConvertFrom-Json).plugins
        ($Listed | Where-Object { $_.name -eq 'ai-connect' }).version
    } catch { return }
}

$MarketSource = $NewRepo
$PSCommandPathAtStart = $PSCommandPath
$Clone = if ($PSScriptRoot) { Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }
if (-not $Clone -or -not (Test-Path -LiteralPath (Join-Path (Join-Path $Clone '.claude-plugin') 'marketplace.json'))) {
    $Clone = '<full path to a clone of ai-connect>'
}

# Kept from just before an upgrade removes the marketplace until the plugin is installed again,
# so that a rerun after a failure still knows where it was added from. This user's alone.
$Pending = Join-Path (Join-Path $Dir 'backups') 'ai-connect-pending-source.json'
$Backup = Join-Path (Join-Path $Dir 'backups') "ai-connect-switch-$([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ'))"

# The line that adds the marketplace again. A source with a hidden part cannot be pasted, so
# then the way to it is printed instead of a command that would not work.
function Show-AddAgain {
    $Hidden = Hide-SignIn $MarketSource
    if ($Hidden -ceq $MarketSource) {
        Write-Host "  $(Get-ClaudeShown) plugin marketplace add $(Get-Quoted $MarketSource)     # only if it is not added"
        return
    }
    Write-Host "  The marketplace source ($Hidden) holds a sign-in or token, so no add command is printed."
    if (Test-Path -LiteralPath $Pending) {
        Write-Host "  If it is not added, run this script again; it kept the source in $Pending"
        $Again = "    & $(Get-Quoted $PSCommandPathAtStart)"
        if ($ClaudeDir) { $Again += " -ClaudeDir $(Get-Quoted $Dir)" }
        Write-Host $Again
    } else {
        Write-Host "  The full source is in known_marketplaces.json, in $Backup"
    }
}

function Show-Rollback {
    Write-Host ''
    Write-Host 'If the plugin is missing or does not work:'
    Show-AddAgain
    Write-Host "  $(Get-ClaudeShown) plugin install $NewId"
    Write-Host '  then, from the new plugin folder: .\install.cmd -Client (Bridge host: -Server)'
    Write-Host "If the add fails, check that git can read the $NewRepo repo, over SSH (the add may clone that"
    Write-Host 'way, and SSH needs a GitHub key) and over HTTPS:'
    Write-Host "  git ls-remote git@github.com:$NewRepo.git"
    Write-Host "  git ls-remote https://github.com/$NewRepo"
    Write-Host 'or add this clone instead:'
    Write-Host "  $(Get-ClaudeShown) plugin marketplace add $(Get-Quoted $Clone)"
    Write-Host 'That installs the version the marketplace ships now; an earlier one cannot be picked.'
    Write-Host 'Your settings in ~/.config/ai-connect are not changed by the plugin steps; the backup folder has a'
    Write-Host 'copy of config.yaml.'
    if ($HaveOld) {
        Write-Host 'The old plugin is uninstalled last, so a step that fails before that leaves it installed. There is no'
        Write-Host 'going back once it is gone: useful-claude-add-ons no longer ships ai-connect.'
    }
}

$HaveOld = Test-Installed $OldId
$HaveNew = Test-Installed $NewId
$OldVersions = @(Get-CachedVersion 'useful-claude-add-ons')

Write-Host "Claude Code folder: $Dir"
$Cached = if ($OldVersions) { ", cached versions: $($OldVersions -join ' ')" } else { '' }
Write-Host "Old plugin ($OldId): $(if ($HaveOld) { 'installed' } else { 'not installed' })$Cached"
Write-Host "New plugin ($NewId): $(if ($HaveNew) { 'installed' } else { 'not installed' })"

$ConfigFile = Join-Path (Join-Path (Join-Path $UserHome '.config') 'ai-connect') 'config.yaml'
# An earlier upgrade that stopped after the removal
$Resume = (Test-Path -LiteralPath $Pending) -and (-not $HaveNew -or -not (Test-MarketAdded))

if (-not $HaveOld -and -not $HaveNew -and -not $Resume -and -not (Test-Path -LiteralPath $ConfigFile)) {
    Stop-Switch 'AI Connect is not on this machine, so there is nothing to switch. Follow the fresh install pages instead.'
}

if ($HaveOld) {
    foreach ($V in $OldVersions) {
        if ([version]$V -lt [version]'0.2.15') {
            Write-Host "Note: version $V is older than 0.2.15 (no TLS pin). After the switch, pin the Bridge: ai-connect pin <fingerprint>."
        }
        if ([version]$V -lt [version]'0.2.6') {
            Write-Host "Note: version $V is very old. If the installer says the config 'lacks' keys, add them from config.yaml.example."
        }
    }
}

$Services = $false
if ($OnWindows) {
    foreach ($Task in 'AI-Connect Bridge', 'AI-Connect MCP HTTP') {
        # schtasks, not Get-ScheduledTask: it writes to stderr for a missing task, which must not stop this
        $Previous = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        & schtasks.exe /query /tn $Task *> $null
        if ($LASTEXITCODE -eq 0) { $Services = $true }
        $ErrorActionPreference = $Previous
    }
    $DeployApp = Join-Path $UserHome 'AppData\Local\ai-connect\app'
} else {
    $Services = (Test-Path '/etc/systemd/system/ai-connect.service') -or (Test-Path '/etc/systemd/system/ai-connect-mcp.service')
    $DeployApp = Join-Path $UserHome '.local/share/ai-connect/app'
}
# deploy puts its copy under AI_CONNECT_HOME when that is set; an earlier one may be in the default
$Deployed = (Test-Path -LiteralPath $DeployApp) -or
    ($env:AI_CONNECT_HOME -and (Test-Path -LiteralPath (Join-Path $env:AI_CONNECT_HOME 'app')))
if ($RunInstaller -and ($Services -or $Deployed)) {
    Stop-Switch '-RunInstaller is for a plain client. This machine has services or a deploy install: run without it and follow the printed step.'
}

# Already on the new plugin: an upgrade, which finishes with the client installer on a plain client.
# Without a config that installer would ask questions, so it is left to you.
$Upgrade = $HaveNew -or $Resume
if ($Upgrade -and (Test-Path -LiteralPath $ConfigFile) -and -not $Services -and -not $Deployed) {
    $RunInstaller = $true
}

# True when the given Python command line runs and is 3.11 or newer
function Test-PythonVersion([string[]]$Command) {
    if (-not (Get-Command $Command[0] -ErrorAction SilentlyContinue)) { return $false }
    $CommandArgs = @($Command | Select-Object -Skip 1)
    # A broken python.exe throws instead of setting an exit code
    try {
        & $Command[0] @CommandArgs -c 'import sys; sys.exit(sys.version_info < (3, 11))'
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

# Check the installer's Python before the swap: it needs 3.11, and an existing venv keeps its own
if ($RunInstaller) {
    # The installers' per-user venv; one that does not run is remade, so then the base Python counts
    $DefaultHome = Join-Path $UserHome $(if ($OnWindows) { 'AppData\Local\ai-connect' } else { '.local/share/ai-connect' })
    $AppHome = if ($env:AI_CONNECT_HOME) { $env:AI_CONNECT_HOME } else { $DefaultHome }
    $Venv = if ($env:AI_CONNECT_VENV) { $env:AI_CONNECT_VENV } else { Join-Path $AppHome 'venv' }
    $VenvPython = Join-Path $Venv $(if ($OnWindows) { 'Scripts\python.exe' } else { 'bin/python' })
    $VenvRuns = $false
    if (Test-Path -LiteralPath $VenvPython) {
        try {
            & $VenvPython -c 'import sys'
            $VenvRuns = $LASTEXITCODE -eq 0
        } catch {
            $VenvRuns = $false
        }
    }
    # install.ps1 always wants a base Python of 3.11 or newer, and a venv that runs must be that new
    # too. install.sh (not Windows) takes a running venv's Python instead of python3.
    $Needed = @()
    if ($OnWindows) {
        $Base = if (Get-Command py -ErrorAction SilentlyContinue) { @('py', '-3') } else { @('python') }
        $Needed += , $Base
        if ($VenvRuns) { $Needed += , @($VenvPython) }
    } elseif ($VenvRuns) {
        $Needed += , @($VenvPython)
    } else {
        $Needed += , @('python3')
    }
    foreach ($Python in $Needed) {
        if (-not (Test-PythonVersion $Python)) {
            Stop-Switch "the client installer needs Python 3.11 or newer, and $($Python -join ' ') is missing or older. Nothing was changed."
        }
    }
}

# An upgrade adds the marketplace again from where it was added (a local clone, say), so that is
# read, and a local one looked for, before anything is removed
$Recorded = $null
if ($Upgrade -and (Test-MarketAdded)) {
    $Recorded = Get-RecordedSource (Join-Path $Plugins 'known_marketplaces.json')
    if (-not $Recorded) {
        Stop-Switch "cannot read where the '$NewMarket' marketplace was added from. Nothing was changed."
    }
} elseif ($Resume) {
    $Recorded = Get-RecordedSource $Pending
    if (-not $Recorded) {
        Stop-Switch "cannot read the source an earlier run kept in $Pending (delete it to add from GitHub). Nothing was changed."
    }
}
if ($Recorded) {
    $MarketSource = $Recorded.Value
    if ($Recorded.Local -and -not (Test-Path -LiteralPath $MarketSource -PathType Leaf) -and
        -not (Test-Path -LiteralPath (Join-Path (Join-Path $MarketSource '.claude-plugin') 'marketplace.json'))) {
        Stop-Switch "the '$NewMarket' marketplace was added from $MarketSource, which is not there now. Nothing was changed."
    }
    # Quotes keep "&" and the like inert for a .cmd shim, but not a quote or a %VARIABLE%
    if ($IsBatch -and ($MarketSource.Contains('"') -or
            [Environment]::ExpandEnvironmentVariables($MarketSource) -cne $MarketSource)) {
        Stop-Switch "the '$NewMarket' marketplace source holds a quote or a %VARIABLE%, which cannot be passed safely to $Claude. Add it again by hand. Nothing was changed."
    }
}

# Back up: copies only, nothing printed from them

# This user alone; on a folder, files made in it inherit that
function Protect-Item([string]$Path, [string]$Rights) {
    if (-not $OnWindows) {
        & chmod $(if ($Rights) { '700' } else { '600' }) $Path
        return
    }
    $Sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    # The groups vpn/tsadmin.py removes too: a folder can get explicit entries that /inheritance:r keeps
    $Others = '*S-1-1-0', '*S-1-5-11', '*S-1-5-32-545', '*S-1-5-18', '*S-1-5-32-544', '*S-1-3-4', '*S-1-3-0'
    & icacls.exe $Path /inheritance:r /grant:r "*${Sid}:${Rights}F" /remove:g @Others | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-Switch "could not restrict $Path to this user. Nothing was changed." }
}
Write-Host "Backup folder: $Backup (may hold secrets; delete it once all is well)"
if (-not $DryRun) {
    New-Item -ItemType Directory -Force -Path $Backup | Out-Null
    # Before anything is copied in
    Protect-Item $Backup '(OI)(CI)'
}
$Files = [ordered]@{
    'settings.json'           = Join-Path $Dir 'settings.json'
    'settings.local.json'     = Join-Path $Dir 'settings.local.json'
    'claude.json'             = $ClaudeJson
    'installed_plugins.json'  = Join-Path $Plugins 'installed_plugins.json'
    'known_marketplaces.json' = Join-Path $Plugins 'known_marketplaces.json'
    # Holds this machine's token: copied, never printed
    'ai-connect-config.yaml'  = $ConfigFile
}
foreach ($Name in $Files.Keys) {
    $Source = $Files[$Name]
    if (-not (Test-Path -LiteralPath $Source)) { continue }
    $Target = Join-Path $Backup $Name
    if ($DryRun) {
        Write-Host "  would copy $Source -> $Target"
    } else {
        Copy-Item -LiteralPath $Source -Destination $Target
        if (-not $OnWindows) { & chmod 600 $Target }
        Write-Host "  copied $Source"
    }
}

# A switch adds the new plugin first and removes the old last: if a step fails, the old one is
# still there. An upgrade has to remove its marketplace first ("plugin update" fails on this repo).
function Invoke-Step([string[]]$Arguments) {
    $Line = @(Get-ClaudeShown) + @($Arguments | ForEach-Object { Get-Shown (Hide-SignIn $_) })
    if ($DryRun) {
        Write-Host "  would run: $($Line -join ' ')"
        return
    }
    Write-Host "  running: $($Line -join ' ')"
    Invoke-Claude $Arguments
    if ($script:ClaudeExit -ne 0) {
        Show-Rollback
        Stop-Switch 'that command failed; stopped. Nothing after it was run.'
    }
}

Write-Host 'Plugin:'
if ($Upgrade) {
    if ($Resume) {
        Write-Host '  an earlier upgrade stopped part way: finishing it'
    } else {
        Write-Host "  $NewId is already installed: upgrading it"
    }
    # Removing the marketplace also uninstalls its plugin; ~/.config/ai-connect is not part of either
    if (Test-MarketAdded) {
        Write-Host "  note: removing the marketplace also deletes the plugin's saved options and data"
        if (-not $DryRun) {
            # Restricted while still empty, then filled
            [IO.File]::WriteAllText($Pending, '')
            Protect-Item $Pending ''
            [IO.File]::WriteAllText($Pending, [IO.File]::ReadAllText((Join-Path $Plugins 'known_marketplaces.json')))
        }
        Invoke-Step @('plugin', 'marketplace', 'remove', $NewMarket)
    }
    Invoke-Step @('plugin', 'marketplace', 'add', $MarketSource)
    Invoke-Step @('plugin', 'install', $NewId)
} else {
    if (Test-MarketAdded) {
        Write-Host "  marketplace '$NewMarket' is already added. If the install gives an old version, see 'After every plugin update'."
    } else {
        Invoke-Step @('plugin', 'marketplace', 'add', $NewRepo)
    }
    Invoke-Step @('plugin', 'install', $NewId)
}
if (-not $DryRun -and (Test-Path -LiteralPath $Pending)) { Remove-Item -LiteralPath $Pending }
if ($HaveOld) { Invoke-Step @('plugin', 'uninstall', $OldId) }

Write-Host ''
$InstalledDir = Get-InstalledDir
$NewDir = $InstalledDir
if (-not $NewDir) {
    # Only for the printed step or a dry run: the highest cached version may not be the installed one
    $Newest = @(Get-CachedVersion $NewMarket) | Select-Object -Last 1
    if (-not $Newest) { $Newest = '<version>' }
    $NewDir = Join-Path (Join-Path (Join-Path (Join-Path $Plugins 'cache') $NewMarket) 'ai-connect') $Newest
}
# A dry run installs nothing, so what is installed now is the old folder
if ($DryRun) {
    $NewDir = Join-Path (Join-Path (Join-Path (Join-Path $Plugins 'cache') $NewMarket) 'ai-connect') '<new version>'
}
if ($RunInstaller) {
    $Installer = Join-Path $NewDir $(if ($OnWindows) { 'install.cmd' } else { 'install.sh' })
    $Option = if ($OnWindows) { '-Client' } else { '--client' }
    if ($DryRun) {
        Write-Host "  would run: $Installer $Option"
    } else {
        if (-not $InstalledDir) {
            Show-Rollback
            Stop-Switch "the installed version's folder is unknown; run the installer by hand"
        }
        if (-not (Test-Path -LiteralPath $Installer)) {
            Show-Rollback
            Stop-Switch "no installer under $NewDir; run it by hand"
        }
        if ($OnWindows) { & $Installer $Option } else { & bash $Installer $Option }
        if ($LASTEXITCODE -ne 0) {
            Show-Rollback
            Stop-Switch 'the installer failed'
        }
    }
} elseif ($Upgrade -and $Deployed) {
    Write-Host 'The Bridge and services were not touched. This machine has a deploy install, which keeps its own'
    Write-Host "copy of the code: run the same deploy command again from $NewDir when you want to update it."
} elseif ($Upgrade -and $Services) {
    $Client = if ($OnWindows) { '.\install.cmd -Client' } else { 'bash install.sh --client' }
    $Server = if ($OnWindows) { '.\install.cmd -Server      # plus -Http / -VpnSubnet if you used them' } else { 'bash install.sh --server      # plus --http / --vpn-subnet=... if you used them' }
    Write-Host 'The Bridge and services were not touched; they still run from the old folder, which Claude Code'
    Write-Host "may delete later. To move this machine's AI Connect tools to the new version only:"
    Write-Host "  cd $NewDir"
    Write-Host "  $Client"
    Write-Host 'Only when you want to move and restart the Bridge or services as well:'
    Write-Host "  $Server"
} else {
    Write-Host 'Still to do (required): the MCP server still points at the old folder. Run'
    Write-Host "  cd $NewDir"
    if ($OnWindows) {
        $Line = if ($Services) { '.\install.cmd -Server      # plus -Http / -VpnSubnet if you used them' } else { '.\install.cmd -Client' }
    } else {
        $Line = if ($Services) { 'bash install.sh --server      # plus --http / --vpn-subnet=... if you used them' } else { 'bash install.sh --client' }
    }
    Write-Host "  $Line"
    if ($Deployed) { Write-Host '  This machine has a deploy install: run the same deploy command again instead.' }
}
Write-Host "If CLAUDE.md has an '@.../integrations/claude-code/CLAUDE.md' line, point it at the new folder."
Write-Host 'Restart your Claude Code sessions yourself when ready; this script stops none.'
Show-Rollback
Write-Host ''
if ($DryRun) {
    Write-Host 'Dry run: nothing was changed.'
    exit 0
}
$Version = if ($InstalledDir) { Get-VersionIn $InstalledDir }
$Ships = Get-ShippedVersion
if (-not $Version) {
    Write-Host 'Check: the plugin steps ran, but the installed version could not be confirmed. Run: claude plugin list'
} elseif ($Ships -and $Ships -ne $Version) {
    Write-Host "Check: $NewId $Version is installed, but the marketplace ships $Ships."
} else {
    Write-Host "Success: $NewId $Version is installed."
}
exit 0
} finally {
    $env:CLAUDE_CONFIG_DIR = $PriorConfigDir
}
