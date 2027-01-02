#!/usr/bin/env bash
# Run on the Bridge machine. Ends a machine's Bridge token and any unused join code.
# A running Bridge drops it within seconds. Does NOT remove the Tailscale node.
#   revoke.sh NAME
# CLI: AI_CONNECT_DIR (the INSTALLED plugin directory) or AI_CONNECT_CLI must be set.
set -euo pipefail
[ $# -eq 1 ] || { echo "usage: revoke.sh NAME" >&2; exit 2; }
cli="${AI_CONNECT_CLI:-${AI_CONNECT_DIR:+$AI_CONNECT_DIR/bin/ai-connect}}"
[ -n "$cli" ] || { echo "set AI_CONNECT_DIR to the installed plugin directory (or AI_CONNECT_CLI to its bin/ai-connect)" >&2; exit 1; }
[ -f "$cli" ] || { echo "ai-connect CLI not found at $cli" >&2; exit 1; }

sh "$cli" bridge revoke --name "$1"
sh "$cli" bridge list
