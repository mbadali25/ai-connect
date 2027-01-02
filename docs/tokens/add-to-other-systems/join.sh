#!/usr/bin/env bash
# Run on the NEW machine, with the VPN up. Makes the per-user venv, redeems the
# join code and registers AI-Connect with Claude Code. No token is shown.
#   join.sh CODE_FILE [--force]      --force replaces a token this machine already has
# AI_CONNECT_DIR: the INSTALLED plugin directory (default: this checkout's plugin/ai-connect).
set -euo pipefail
[ $# -ge 1 ] || { echo "usage: join.sh CODE_FILE [--force]" >&2; exit 2; }
code_file="$1"; shift
[ -f "$code_file" ] || { echo "no such code file: $code_file" >&2; exit 2; }
# grep: 1 is no match (blank), 2 is a read error
rc=0; grep -q '[^[:space:]]' "$code_file" || rc=$?
case $rc in
  0) ;;
  1) echo "code file is blank: $code_file" >&2; exit 2 ;;
  *) echo "cannot read the code file: $code_file" >&2; exit 2 ;;
esac
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
plugin="${AI_CONNECT_DIR:-$here/../../../plugin/ai-connect}"
[ -f "$plugin/requirements.txt" ] || { echo "not a plugin directory: $plugin" >&2; exit 1; }

# 1. the venv, per user like the installers' (Git Bash has no python3, so try each name)
if [ "${OS:-}" = "Windows_NT" ]; then app_home="$HOME/AppData/Local/ai-connect"; else app_home="$HOME/.local/share/ai-connect"; fi
venv="${AI_CONNECT_VENV:-${AI_CONNECT_HOME:-$app_home}/venv}"
if [ ! -x "$venv/bin/python" ] && [ ! -x "$venv/Scripts/python.exe" ]; then
  made=""
  for py in python3 python py; do
    if "$py" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
      "$py" -m venv "$venv"
      made=yes
      break
    fi
  done
  [ -n "$made" ] || { echo "no Python 3.11+ found" >&2; exit 1; }
fi
venv_py="$venv/bin/python"
[ -x "$venv_py" ] || venv_py="$venv/Scripts/python.exe"
"$venv_py" -m pip install -q -r "$plugin/requirements.txt"

# 2. redeem the code (the CLI deletes the code file once it is used)
sh "$plugin/bin/ai-connect" join --code-file "$code_file" "$@"

# 3. MCP server and state hooks
echo "join.sh: registering with Claude Code now (the 'Next:' step above)."
"$venv_py" "$plugin/installer.py" claude
echo "join.sh: registered; you do not need to run the 'Next:' command."
