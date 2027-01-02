<#
    Static checks on this repository's PowerShell that a syntax parse does not catch.

    Every .ps1 here is Windows-only end to end, so most of it cannot be exercised on
    a CI runner - which means a call to a function that does not exist parses cleanly,
    runs fine on Linux (never reached), and dies on the one platform that matters.
    That is exactly how a call to a mis-named picker function shipped: PowerShell
    resolves command names at *call* time, $ErrorActionPreference is 'Stop', and the
    caller swallows the exception, so the whole cursor menu just silently stopped
    working.

    With no -Path it checks every tracked .ps1.

    A file that gets its functions by dot-sourcing another one will report them as
    unresolvable; there are none, and the scripts duplicate their helpers inline
    rather than dot-source precisely so this check keeps working.

    Exit 0 when clean, 1 otherwise.
#>
param([string]$Path)

if (-not $Path) {
    $repo = Split-Path $PSScriptRoot -Parent
    Push-Location $repo
    try { $files = @(git ls-files '*.ps1') } finally { Pop-Location }
    if (-not $files) {
        Write-Host "no .ps1 files tracked in $repo - nothing to check"
        exit 0
    }
    $failed = 0
    foreach ($f in $files) {
        & $PSCommandPath -Path (Join-Path $repo $f)
        if ($LASTEXITCODE -ne 0) { $failed++ }
    }
    if ($failed -gt 0) {
        Write-Host "$failed of $($files.Count) PowerShell file(s) failed the static check"
        exit 1
    }
    Write-Host "$($files.Count) PowerShell file(s) checked, all clean"
    exit 0
}

$resolvedPath = (Resolve-Path $Path).Path
# The path a scoped exemption is matched against. Normalised to forward slashes
# because this is invoked with both flavours - the no-Path branch above builds
# backslash paths with Join-Path, a hook or a shell invokes it with '/' - and a
# glob written one way must not silently stop matching the other.
$scopePath = $resolvedPath -replace '\\', '/'

$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $resolvedPath, [ref]$null, [ref]$errors)
if ($errors) {
    foreach ($e in $errors) {
        Write-Host "::error file=$Path,line=$($e.Extent.StartLineNumber)::$($e.Message)"
    }
    exit 1
}

# Functions the script defines itself.
$defined = [System.Collections.Generic.HashSet[string]]::new(
    [string[]]@($ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true) |
        ForEach-Object { $_.Name }),
    [StringComparer]::OrdinalIgnoreCase)

# Names that legitimately come from a module the script imports at runtime, so they
# cannot resolve on a CI runner. Keep this list short and say where each one comes from -
# an entry added to silence a genuine typo defeats the whole check.
#
# A value is either a plain string - the module, and the exemption applies to every
# file this checker scans - or a hashtable @{ Module = '...'; Paths = @(globs) },
# which exempts the name ONLY in files matching one of those globs. Prefer the scoped
# form for anything that is unresolvable because of where it is called from rather
# than on every machine.
$externallyProvided = @{
    # The ScheduledTasks module ships with Windows and does not exist on Linux, so
    # these resolve for a developer running this check and not for the CI runner.
    # Listed by exact name rather than by a '*-ScheduledTask*' pattern, so a typo
    # in one of them is still caught. ai-connect's install.ps1 registers, starts,
    # stops and removes the Bridge's task.
    'Get-ScheduledTask'             = 'ScheduledTasks (Windows-only)'
    'New-ScheduledTaskAction'       = 'ScheduledTasks (Windows-only)'
    'New-ScheduledTaskTrigger'      = 'ScheduledTasks (Windows-only)'
    'New-ScheduledTaskPrincipal'    = 'ScheduledTasks (Windows-only)'
    'New-ScheduledTaskSettingsSet'  = 'ScheduledTasks (Windows-only)'
    'Register-ScheduledTask'        = 'ScheduledTasks (Windows-only)'
    'Start-ScheduledTask'           = 'ScheduledTasks (Windows-only)'
    'Stop-ScheduledTask'            = 'ScheduledTasks (Windows-only)'
    'Unregister-ScheduledTask'      = 'ScheduledTasks (Windows-only)'
    # NetSecurity and NetTCPIP ship with Windows and do not exist on Linux - the same
    # shape as ScheduledTasks. SCOPED: these open or remove a Windows Firewall rule,
    # so a global exemption would let any future script call them unremarked. The one
    # caller is ai-connect's install.ps1, which scopes an inbound rule for the Bridge
    # port to the VPN subnet and checks the port is free.
    'Get-NetFirewallRule'           = @{ Module = 'NetSecurity (Windows-only)'; Paths = @('*/plugin/ai-connect/install.ps1') }
    'Get-NetFirewallAddressFilter'  = @{ Module = 'NetSecurity (Windows-only)'; Paths = @('*/plugin/ai-connect/install.ps1') }
    'New-NetFirewallRule'           = @{ Module = 'NetSecurity (Windows-only)'; Paths = @('*/plugin/ai-connect/install.ps1') }
    'Remove-NetFirewallRule'        = @{ Module = 'NetSecurity (Windows-only)'; Paths = @('*/plugin/ai-connect/install.ps1') }
    'Get-NetFirewallPortFilter'     = @{ Module = 'NetSecurity (Windows-only)'; Paths = @('*/plugin/ai-connect/install.ps1') }
    'Set-NetFirewallRule'           = @{ Module = 'NetSecurity (Windows-only)'; Paths = @('*/plugin/ai-connect/install.ps1') }
    'Get-NetTCPConnection'          = @{ Module = 'NetTCPIP (Windows-only)';    Paths = @('*/plugin/ai-connect/install.ps1') }
}

$problems = @()
foreach ($call in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.CommandAst] }, $true)) {
    $name = $call.GetCommandName()
    if (-not $name) { continue }                 # invoked via & or a variable
    if ($defined.Contains($name)) { continue }
    if ($externallyProvided.ContainsKey($name)) {
        $entry = $externallyProvided[$name]
        # A plain string is a global exemption; a hashtable carries the globs it is
        # limited to. Out of scope falls through to the checks below and is reported
        # like any other unresolvable name.
        if ($entry -is [string]) { continue }
        $inScope = $false
        foreach ($glob in $entry.Paths) {
            if ($scopePath -like $glob) { $inScope = $true; break }
        }
        if ($inScope) { continue }
    }
    # Only judge Verb-Noun names: a bare 'git' or 'claude' is an external program, and
    # whether it exists is a runtime question, not a spelling one.
    if ($name -notmatch '^[A-Za-z]+-[A-Za-z0-9]+$') { continue }
    if (Get-Command $name -ErrorAction SilentlyContinue) { continue }
    $problems += "line $($call.Extent.StartLineNumber): calls '$name', which this script does not define and PowerShell cannot resolve"
}

if ($problems.Count -gt 0) {
    Write-Host "$Path"
    foreach ($p in ($problems | Sort-Object -Unique)) {
        Write-Host "  - $p"
        Write-Host "::error file=$Path::$p"
    }
    exit 1
}

Write-Host "$Path : parse ok, $($defined.Count) functions defined, every Verb-Noun call resolves"
exit 0
