# Windows: whether a venv or a copy of the plugin outside the user profile may be run from, and the ACL
# that makes it so. install.ps1 and deploy\deploy.py call this before running anything there: C:\ lets
# every signed-in user change what is made under it. Callers skip folders inside the profile.
#
# The folder's ACL is replaced (the user, Administrators, SYSTEM, inherited by what is in it) only when
# this run creates it (-Create) or it carries one of -Marks, and -Restrict was given. A parent, or a folder
# that is not marked, is never changed. Nor is a marked folder that was there before and holds something that
# -Holds and -Manifest do not name (0.2.29 marked folders it did not make). In every case the folder and -Items must be owned by the user,
# Administrators, SYSTEM or TrustedInstaller and be writable by nobody else. Exit 0: fine. Exit 1: the
# reason on stderr.
# ASCII only: Windows PowerShell 5.1 misreads UTF-8 files without a BOM.
param(
    [Parameter(Mandatory)][string]$Path,
    # Comma-separated (powershell -File passes no arrays): files that say the installer or deploy made it
    [string]$Marks = '',
    # Comma-separated: what must be there to be checked too (missing ones are left to whoever makes them)
    [string]$Items = '',
    # Comma-separated folders whose direct entries must have a trusted owner ('.' is -Path itself)
    [string]$Children = '.',
    # Comma-separated name patterns: all a marked folder of this kind holds; empty = not looked at
    [string]$Holds = '',
    # A file in -Path listing relative paths ('/' separated) that are also its own
    [string]$Manifest = '',
    [switch]$Create,
    [switch]$Restrict,
    # The account that is granted access; default the current one
    [string]$User = ''
)
$ErrorActionPreference = 'Stop'
trap {
    [Console]::Error.WriteLine("could not check ${Path}: $_")
    exit 1
}

function Stop-Refused([string]$Why) {
    [Console]::Error.WriteLine($Why)
    exit 1
}

$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$grantee = if ($User) {
    (New-Object Security.Principal.NTAccount $User).Translate([Security.Principal.SecurityIdentifier]).Value
} else { $me }
# The user, Administrators, SYSTEM, TrustedInstaller
$owners = @($me, $grantee, 'S-1-5-32-544', 'S-1-5-18',
    'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
# OWNER RIGHTS and CREATOR OWNER stand for the owner, who is checked
$writers = $owners + @('S-1-3-4', 'S-1-3-0')
# write data, append, write EA, delete child, write attributes, delete, change permissions, take ownership,
# generic all, generic write
$writeMask = 0x2 -bor 0x4 -bor 0x10 -bor 0x40 -bor 0x100 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor
    0x10000000 -bor 0x40000000

function Get-Security($Item) {
    if ($PSVersionTable.PSEdition -eq 'Core') { return [IO.FileSystemAclExtensions]::GetAccessControl($Item) }
    return $Item.GetAccessControl()
}

function Assert-Owner($Item) {
    $owner = (Get-Security $Item).GetOwner([Security.Principal.SecurityIdentifier]).Value
    if ($owners -notcontains $owner) {
        Stop-Refused "$($Item.FullName) is owned by another account ($owner)"
    }
}

function Assert-Private($Item) {
    Assert-Owner $Item
    $rules = (Get-Security $Item).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
    foreach ($rule in $rules) {
        if ($rule.AccessControlType -ne 'Allow') { continue }
        if ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) { continue }
        if (([int]$rule.FileSystemRights -band $writeMask) -and ($writers -notcontains $rule.IdentityReference.Value)) {
            Stop-Refused "$($Item.FullName) can be changed by another account ($($rule.IdentityReference.Value))"
        }
    }
}

$made = $false
if (-not (Test-Path -LiteralPath $Path)) {
    if (-not $Create) { exit 0 }
    New-Item -ItemType Directory -Force -Path $Path | Out-Null
    $made = $true
}
$marked = $false
foreach ($mark in ($Marks -split ',' | Where-Object { $_ })) {
    if (Test-Path -LiteralPath (Join-Path $Path $mark)) { $marked = $true }
}
# Owners first: what another account put there stays theirs to change, whatever the folder's ACL says
Assert-Owner (Get-Item -LiteralPath $Path -Force)
foreach ($folder in ($Children -split ',' | Where-Object { $_ })) {
    $full = Join-Path $Path $folder
    if (Test-Path -LiteralPath $full -PathType Container) {
        foreach ($entry in Get-ChildItem -LiteralPath $full -Force) { Assert-Owner $entry }
    }
}
if ($Restrict -and $marked -and -not $made -and $Holds) {
    $patterns = @($Holds -split ',' | Where-Object { $_ })
    $listed = @()
    $list = if ($Manifest) { Join-Path $Path $Manifest }
    if ($list -and (Test-Path -LiteralPath $list -PathType Leaf)) {
        $listed = @(Get-Content -LiteralPath $list -Encoding UTF8 | ForEach-Object { ($_ -split '/')[0] })
    }
    foreach ($entry in Get-ChildItem -LiteralPath $Path -Force) {
        $name = $entry.Name
        if ($listed -contains $name -or @($patterns | Where-Object { $name -like $_ })) { continue }
        [Console]::Error.WriteLine("$Path holds more than ai-connect puts there ($name): its permissions are left as they are")
        $marked = $false
        break
    }
}
if ($Restrict -and ($made -or $marked)) {
    $icacls = Join-Path ([Environment]::SystemDirectory) 'icacls.exe'
    $grant = @("*${grantee}:(OI)(CI)F", '*S-1-5-32-544:(OI)(CI)F', '*S-1-5-18:(OI)(CI)F')
    $drop = @('*S-1-1-0', '*S-1-5-11', '*S-1-5-32-545', '*S-1-3-4', '*S-1-3-0')
    $said = & $icacls $Path /inheritance:r /grant:r @grant /remove:g @drop
    if ($LASTEXITCODE -ne 0) { Stop-Refused "could not restrict $Path (icacls exited $LASTEXITCODE): $said" }
}
Assert-Private (Get-Item -LiteralPath $Path -Force)
foreach ($name in ($Items -split ',' | Where-Object { $_ })) {
    $full = Join-Path $Path $name
    if (Test-Path -LiteralPath $full) { Assert-Private (Get-Item -LiteralPath $full -Force) }
}
exit 0
