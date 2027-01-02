#!/usr/bin/env bash
# Run on the Bridge machine. Makes a long-lived token (no expiry) for a machine that
# cannot use a join code. The token goes into an owner-only file, never to the screen.
#   issue-token.sh NAME TOKEN_FILE [--unrestricted]
# CLI: AI_CONNECT_DIR (the INSTALLED plugin directory) or AI_CONNECT_CLI must be set.
set -euo pipefail
flag=""
if [ $# -eq 3 ] && [ "$3" = "--unrestricted" ]; then flag="$3"; set -- "$1" "$2"; fi
[ $# -eq 2 ] || { echo "usage: issue-token.sh NAME TOKEN_FILE [--unrestricted]" >&2; exit 2; }
cli="${AI_CONNECT_CLI:-${AI_CONNECT_DIR:+$AI_CONNECT_DIR/bin/ai-connect}}"
[ -n "$cli" ] || { echo "set AI_CONNECT_DIR to the installed plugin directory (or AI_CONNECT_CLI to its bin/ai-connect)" >&2; exit 1; }
[ -f "$cli" ] || { echo "ai-connect CLI not found at $cli" >&2; exit 1; }

sh "$cli" bridge token --name "$1" --out "$2" ${flag:+"$flag"}
