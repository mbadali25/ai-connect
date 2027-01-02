# bridge-move: copy a Bridge's own state (message store, TLS material, peer tokens) between
# hosts, and stop/start its service -- a companion to deploy.ps1, not a replacement. All logic
# lives in bridge_move.py, so this script and bridge-move.sh run the same steps in the same
# order with the same text. `deploy bridge` (install.ps1 / install.sh on a fresh host) still
# does the provisioning: a venv, the app copy, the service, the firewall rule and this host's
# own address and token. Run that FIRST on each host; this script only moves what it does not.
#   bridge-move.ps1 backup [--out DIR] [--dry-run]
#   bridge-move.ps1 status
#   bridge-move.ps1 stop [--dry-run] [--yes]
#   bridge-move.ps1 restore --from DIR [--dry-run] [--yes]
#   bridge-move.ps1 decommission [--dry-run] [--yes]
#   bridge-move.ps1 rollback [--dry-run] [--yes]
# Run from an elevated PowerShell: stopping, disabling or re-enabling the scheduled task needs
# administrator rights, same as deploy.ps1 bridge / uninstall.
# See docs/runbooks/ai-connect-bridge-host-move.md for the full procedure and when each verb
# runs on which host.
# Self-contained on purpose: scripts/check-powershell.ps1 cannot follow a dot-source.
# Every PATH match of python3/python/py is tried: a WindowsApps python3 stub can sit ahead of a
# real interpreter and fail on launch.
$ErrorActionPreference = 'Stop'
$bridgeMove = Join-Path $PSScriptRoot 'bridge_move.py'
$probe = 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'
foreach ($name in 'python3', 'python', 'py') {
    foreach ($cmd in @(Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue)) {
        & $cmd.Source -c $probe *> $null
        if ($LASTEXITCODE -eq 0) {
            & $cmd.Source $bridgeMove @args
            exit $LASTEXITCODE
        }
    }
}
[Console]::Error.WriteLine('ai-connect bridge-move: no working Python 3 found on PATH (tried python3, python, py)')
exit 1
