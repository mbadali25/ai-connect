#!/usr/bin/env bash
# Run on the Bridge machine. Makes a single-use join code for one new machine.
# The code goes into an owner-only file, never to the screen.
#   invite.sh NAME BRIDGE_VPN_ADDRESS CODE_FILE [EXPIRY] [--unrestricted]   EXPIRY: 1h (default), 30m, up to 24h
# CLI: AI_CONNECT_DIR (the INSTALLED plugin directory) or AI_CONNECT_CLI must be set.
set -euo pipefail
flag=""
if [ $# -ge 4 ] && [ "${!#}" = "--unrestricted" ]; then flag="--unrestricted"; set -- "${@:1:$#-1}"; fi
[ $# -ge 3 ] || { echo "usage: invite.sh NAME BRIDGE_VPN_ADDRESS CODE_FILE [EXPIRY]" >&2; exit 2; }
cli="${AI_CONNECT_CLI:-${AI_CONNECT_DIR:+$AI_CONNECT_DIR/bin/ai-connect}}"
[ -n "$cli" ] || { echo "set AI_CONNECT_DIR to the installed plugin directory (or AI_CONNECT_CLI to its bin/ai-connect)" >&2; exit 1; }
[ -f "$cli" ] || { echo "ai-connect CLI not found at $cli" >&2; exit 1; }

sh "$cli" bridge invite --name "$1" --host "$2" --out "$3" --expiry "${4:-1h}" ${flag:+"$flag"}
