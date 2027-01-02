#!/usr/bin/env bash
# Run on any joined machine. Shows `ai-connect status` (token masked) and exits 1
# when it reports a problem. The CLI itself exits 1 when the Bridge is unreachable or the pin is not met.
# It does not prove the Bridge accepts the token: ask Claude for peer_status.
#   check.sh
# CLI: AI_CONNECT_DIR (the INSTALLED plugin directory) or AI_CONNECT_CLI must be set.
set -euo pipefail
cli="${AI_CONNECT_CLI:-${AI_CONNECT_DIR:+$AI_CONNECT_DIR/bin/ai-connect}}"
[ -n "$cli" ] || { echo "set AI_CONNECT_DIR to the installed plugin directory (or AI_CONNECT_CLI to its bin/ai-connect)" >&2; exit 1; }
[ -f "$cli" ] || { echo "ai-connect CLI not found at $cli" >&2; exit 1; }

report="$(sh "$cli" status)" || { printf '%s\n' "$report"; echo "CHECK FAILED" >&2; exit 1; }
printf '%s\n' "$report"
case "$report" in
  *"NOT reachable"* | *"NOT USABLE"* | *"UNUSABLE"* | *"EXPIRED"* | *"peer name: (not set)"* | *"NOT SET"* | *"MISMATCH"* | *"not checked:"* | *"is not set"*)
    echo "CHECK FAILED" >&2
    exit 1
    ;;
esac
echo "CHECK OK"
