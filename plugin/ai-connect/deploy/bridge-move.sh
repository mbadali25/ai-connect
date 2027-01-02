#!/usr/bin/env bash
# bridge-move: copy a Bridge's own state (message store, TLS material, peer tokens) between
# hosts, and stop/start its service -- a companion to deploy.sh, not a replacement. All logic
# lives in bridge_move.py, so this script and bridge-move.ps1 run the same steps in the same
# order with the same text. `deploy bridge` (install.sh / install.ps1 on a fresh host) still
# does the provisioning: a venv, the app copy, the service, the firewall rule and this host's
# own address and token. Run that FIRST on each host; this script only moves what it does not.
#   ./bridge-move.sh backup [--out DIR] [--dry-run]
#   ./bridge-move.sh status
#   ./bridge-move.sh stop [--dry-run] [--yes]
#   ./bridge-move.sh restore --from DIR [--dry-run] [--yes]
#   ./bridge-move.sh decommission [--dry-run] [--yes]
#   ./bridge-move.sh rollback [--dry-run] [--yes]
# See docs/runbooks/ai-connect-bridge-host-move.md for the full procedure and when each verb
# runs on which host.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR
# shellcheck source=../vpn/_common.sh
source "$here/../vpn/_common.sh"
if ! py="$(vpn_python)"; then
  echo "ai-connect bridge-move: no working Python 3 found on PATH (tried python3, python, py)" >&2
  exit 1
fi
exec "$py" "$here/bridge_move.py" "$@"
