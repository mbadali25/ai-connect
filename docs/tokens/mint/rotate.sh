#!/usr/bin/env bash
# Run on the Bridge machine. Replaces a machine's token: revoke, then a new join code.
# The machine is OFF the Bridge until it redeems the new code (join.sh CODE_FILE --force).
#   rotate.sh NAME BRIDGE_VPN_ADDRESS CODE_FILE [--unrestricted]
# --unrestricted: needed once auth.allow restricts some peer, for a machine of your own that has no
# entry. A restricted machine keeps its entry and needs no flag.
# CLI: AI_CONNECT_DIR (the INSTALLED plugin directory) or AI_CONNECT_CLI must be set.
set -euo pipefail
flag=""
if [ $# -eq 4 ] && [ "$4" = "--unrestricted" ]; then flag="$4"; set -- "$1" "$2" "$3"; fi
[ $# -eq 3 ] || { echo "usage: rotate.sh NAME BRIDGE_VPN_ADDRESS CODE_FILE [--unrestricted]" >&2; exit 2; }
cli="${AI_CONNECT_CLI:-${AI_CONNECT_DIR:+$AI_CONNECT_DIR/bin/ai-connect}}"
[ -n "$cli" ] || { echo "set AI_CONNECT_DIR to the installed plugin directory (or AI_CONNECT_CLI to its bin/ai-connect)" >&2; exit 1; }
[ -f "$cli" ] || { echo "ai-connect CLI not found at $cli" >&2; exit 1; }

# Before revoking: check that invite can run. `bridge cert show` loads what invite needs (PyYAML,
# cryptography, the config). Like invite, it makes the certificate if there is none.
if ! cert="$(sh "$cli" bridge cert show)"; then
  printf '%s\n' "$cert"
  echo "ROTATE NOT STARTED: '$1' is NOT revoked. Fix the error above (is the plugin's venv there?)." >&2
  exit 1
fi
case "$cert" in *"made a new"*) printf '%s\n' "$cert" ;; esac

# Revokes nothing when the invite below would refuse the name
if ! sh "$cli" bridge revoke --name "$1" --before-reissue ${flag:+"$flag"}; then
  echo "ROTATE NOT STARTED or not complete: read the message above, then \`bridge list\`." >&2
  exit 1
fi
if ! sh "$cli" bridge invite --name "$1" --host "$2" --out "$3" ${flag:+"$flag"}; then
  echo "ROTATE HALF DONE: '$1' is revoked and has NO new code. Fix the error, then run invite.sh." >&2
  exit 1
fi
