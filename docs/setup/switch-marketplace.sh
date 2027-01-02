#!/usr/bin/env bash
#
# Switch AI Connect from the useful-claude-add-ons marketplace to the ai-connect one, or upgrade a
# machine that is already on ai-connect@ai-connect (macOS, Linux).
# Windows twin: switch-marketplace.ps1. Page: 06-switch-marketplace.md.
#
# Usage:
#   bash switch-marketplace.sh --dry-run          # show what would happen, change nothing
#   bash switch-marketplace.sh                    # back up, then swap or upgrade the plugin
#   bash switch-marketplace.sh --run-installer    # swap, then run the new "install.sh --client"
#   --claude-dir DIR   Claude Code's config folder, when it is not the default
#
# An upgrade removes the ai-connect marketplace, adds it again from where it was added,
# reinstalls, and on a plain, configured client runs "install.sh --client" without being asked.
# It never stops a process or a session, never runs a server install, never edits
# ~/.config/ai-connect itself (config.yaml is copied into the backup), keeps the old marketplace,
# and prints no file contents. Runs under the stock macOS bash 3.2.

set -eu

OLD_ID="ai-connect@useful-claude-add-ons"
NEW_ID="ai-connect@ai-connect"
NEW_MARKET="ai-connect"
NEW_REPO="mbadali25/ai-connect"

DRY_RUN=0
RUN_INSTALLER=0
CLAUDE_DIR_ARG=""

usage() { sed -n '3,17p' "$0" | sed 's/^# \{0,1\}//'; }
fail() { echo "switch-marketplace: $1" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1 ;;
        --run-installer) RUN_INSTALLER=1 ;;
        --claude-dir) [ $# -ge 2 ] || fail "--claude-dir needs a folder"; CLAUDE_DIR_ARG="$2"; shift ;;
        --help|-h) usage; exit 0 ;;
        *) usage >&2; fail "unknown option: $1" ;;
    esac
    shift
done

[ -n "${HOME:-}" ] || fail "HOME is not set"

# A folder given here or in the environment is also where Claude Code keeps .claude.json.
# It is passed on to `claude` and the installer only when it was chosen that way.
CHOSEN="${CLAUDE_DIR_ARG:-${CLAUDE_CONFIG_DIR:-}}"
# Git Bash: C:\dir, C:/dir and \\host\share are absolute too. Elsewhere they are names like any other
windows_absolute() {
    case "${OSTYPE:-}" in msys*|cygwin*) ;; *) return 1 ;; esac
    case "$1" in [A-Za-z]:[/\\]*|'\\'*) return 0 ;; esac
    return 1
}
if [ -n "$CHOSEN" ]; then
    # A quoted "~" is not expanded by the shell, and a relative folder must not depend on who reads it
    case "$CHOSEN" in
        '~') CHOSEN="$HOME" ;;
        '~/'*) CHOSEN="$HOME/${CHOSEN#??}" ;;
        /*) ;;
        *) windows_absolute "$CHOSEN" || CHOSEN="$PWD/$CHOSEN" ;;
    esac
    export CLAUDE_CONFIG_DIR="$CHOSEN"
    CLAUDE_DIR="$CHOSEN"
    CLAUDE_JSON="$CHOSEN/.claude.json"
else
    CLAUDE_DIR="$HOME/.claude"
    CLAUDE_JSON="$HOME/.claude.json"
fi
PLUGINS="$CLAUDE_DIR/plugins"

if command -v claude >/dev/null 2>&1; then
    CLAUDE="claude"
elif [ -x "$HOME/.local/bin/claude" ]; then
    CLAUDE="$HOME/.local/bin/claude"
else
    fail "Claude Code (claude) was not found"
fi

installed() {
    if [ -f "$PLUGINS/installed_plugins.json" ]; then
        grep -q "\"$1\"" "$PLUGINS/installed_plugins.json"
    else
        "$CLAUDE" plugin list 2>/dev/null | grep -q "$1"
    fi
}

market_added() {
    [ -f "$PLUGINS/known_marketplaces.json" ] \
        && grep -q "\"$NEW_MARKET\"[[:space:]]*:" "$PLUGINS/known_marketplaces.json"
}

# The version folders of one marketplace's copy, one per line
versions_of() {
    for d in "$PLUGINS/cache/$1/ai-connect"/*/; do
        [ -d "$d" ] || continue
        d="${d%/}"
        echo "${d##*/}"
    done
}

# older_than 0.2.9 0.2.15  -> true. Plain x.y.z numbers only.
older_than() {
    local a1 a2 a3 b1 b2 b3
    IFS=. read -r a1 a2 a3 <<EOF
$1
EOF
    IFS=. read -r b1 b2 b3 <<EOF
$2
EOF
    case "$a1$a2$a3" in ''|*[!0-9]*) return 1 ;; esac
    [ "$a1" -ne "$b1" ] && { [ "$a1" -lt "$b1" ]; return; }
    [ "$a2" -ne "$b2" ] && { [ "$a2" -lt "$b2" ]; return; }
    [ "$a3" -lt "$b3" ]
}

newest_new_dir() {
    local best="" v
    for v in $(versions_of "$NEW_MARKET"); do
        if [ -z "$best" ] || older_than "$best" "$v"; then best="$v"; fi
    done
    [ -n "$best" ] && echo "$PLUGINS/cache/$NEW_MARKET/ai-connect/$best"
}

# The folder of the version Claude Code has installed (user scope first); empty when unknown
installed_new_dir() {
    [ -f "$PLUGINS/installed_plugins.json" ] || return 0
    python3 -I -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    entries = json.load(f)["plugins"].get(sys.argv[2], [])
entries.sort(key=lambda e: e.get("scope") != "user")
if entries:
    print(entries[0].get("installPath", ""))
' "$PLUGINS/installed_plugins.json" "$NEW_ID" 2>/dev/null | tr -d '\r'
}

# Where the marketplace was added from, as "plugin marketplace add" takes it. Fails when that
# cannot be told, so that an upgrade does not remove a marketplace it cannot add again.
recorded_source() {
    python3 -I -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    source = json.load(f)[sys.argv[2]].get("source")
if not source:
    print(sys.argv[3])
else:
    kind = source["source"]
    value = source[{"github": "repo", "git": "url", "url": "url", "directory": "path", "file": "path"}[kind]]
    # "add" clones an https URL only when it ends in .git (or is an Azure DevOps one); any other
    # is read as a marketplace.json file
    if kind == "git" and value.lower().startswith(("http://", "https://")):
        base, mark, query = value.partition("?")
        if not base.rstrip("/").endswith(".git") and "/_git/" not in base:
            value = base.rstrip("/") + ".git" + mark + query
    ref = source.get("ref")
    print(value + "#" + ref if ref and kind in ("github", "git") else value)
' "$1" "$NEW_MARKET" "$NEW_REPO" 2>/dev/null | tr -d '\r'
}

# A source may carry a sign-in before an "@" or a token in a query; neither is ever printed.
# A password may itself hold "@", "/" or "?", so this hides too much rather than too little.
masked() {
    local v="$1" scheme="" rest query=""
    rest="$v"
    case "$v" in
        *://*) scheme="${v%%://*}://"; rest="${v#*://}" ;;
        /*|.*|'~'*|[A-Za-z]:[/\\]*) printf '%s\n' "$v"; return ;;
    esac
    case "$rest" in
        *\?*)
            case "${rest#*\?}" in *@*) printf '%s***\n' "$scheme"; return ;; esac
            rest="${rest%%\?*}"; query="?***" ;;
    esac
    case "$rest" in
        *@*)
            # Without a scheme, "git@host:path" holds no secret; "user:secret@host:path" does
            if [ -n "$scheme" ]; then
                rest="***@${rest##*@}"
            else
                case "${rest%%@*}" in *:*) rest="***@${rest##*@}" ;; esac
            fi ;;
    esac
    printf '%s\n' "$scheme$rest$query"
}

# One quoted shell word, so that a printed command can be pasted as it is and nothing in it runs
quoted() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }
# The same, only where it is needed
shown() {
    case "$1" in
        ''|*[!A-Za-z0-9._/:@=+-]*) quoted "$1" ;;
        *) printf '%s' "$1" ;;
    esac
}

# The version a plugin folder holds; its own name when plugin.json does not say
version_in() {
    python3 -I -c '
import json, os, re, sys
try:
    with open(os.path.join(sys.argv[1], ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
        print(json.load(f)["version"])
except (OSError, ValueError, KeyError):
    name = os.path.basename(sys.argv[1].rstrip("/"))
    print(name if re.fullmatch(r"\d+\.\d+\.\d+", name) else "")
' "$1" 2>/dev/null | tr -d '\r'
}

# The version the added marketplace ships; empty when it cannot be read
shipped_version() {
    python3 -I -c '
import json, os, sys
with open(sys.argv[1], encoding="utf-8") as f:
    where = json.load(f)[sys.argv[2]]["installLocation"]
with open(os.path.join(where, ".claude-plugin", "marketplace.json"), encoding="utf-8") as f:
    print(next(p["version"] for p in json.load(f)["plugins"] if p["name"] == "ai-connect"))
' "$PLUGINS/known_marketplaces.json" "$NEW_MARKET" 2>/dev/null | tr -d '\r'
}

# The line that adds the marketplace again. A source with a hidden part cannot be pasted, so
# then the way to it is printed instead of a command that would not work.
add_again_text() {
    local hidden
    hidden="$(masked "$SOURCE")"
    if [ "$hidden" = "$SOURCE" ]; then
        echo "  $(shown "$CLAUDE") plugin marketplace add $(quoted "$SOURCE")     # only if it is not added"
        return
    fi
    echo "  The marketplace source ($hidden) holds a sign-in or token, so no add command is printed."
    if [ -f "$PENDING" ]; then
        echo "  If it is not added, run this script again; it kept the source in $PENDING:"
        echo "    bash $(quoted "$SELF")${CLAUDE_DIR_ARG:+ --claude-dir $(quoted "$CLAUDE_DIR")}"
    else
        echo "  The full source is in known_marketplaces.json, in $BACKUP"
    fi
}

rollback_text() {
    cat <<EOF

If the plugin is missing or does not work:
$(add_again_text)
  $(shown "$CLAUDE") plugin install $NEW_ID
  then, from the new plugin folder: bash install.sh --client (Bridge host: --server)
If the add fails, check that git can read the $NEW_REPO repo, over SSH (the add may clone that
way, and SSH needs a GitHub key) and over HTTPS:
  git ls-remote git@github.com:$NEW_REPO.git
  git ls-remote https://github.com/$NEW_REPO
or add this clone instead:
  $(shown "$CLAUDE") plugin marketplace add $(quoted "$CLONE")
That installs the version the marketplace ships now; an earlier one cannot be picked.
Your settings in ~/.config/ai-connect are not changed by the plugin steps; the backup folder has a
copy of config.yaml.
EOF
    [ "$HAVE_OLD" -eq 1 ] || return 0
    cat <<EOF
The old plugin is uninstalled last, so a step that fails before that leaves it installed. There is no
going back once it is gone: useful-claude-add-ons no longer ships ai-connect.
EOF
}

SOURCE="$NEW_REPO"
CLONE="$(cd "$(dirname "$0")/../.." 2>/dev/null && pwd)" || CLONE=""
SELF="$(cd "$(dirname "$0")" 2>/dev/null && pwd)/${0##*/}"
# Kept from just before an upgrade removes the marketplace until the plugin is installed again,
# so that a rerun after a failure still knows where it was added from. Owner-only.
PENDING="$CLAUDE_DIR/backups/ai-connect-pending-source.json"
BACKUP="$CLAUDE_DIR/backups/ai-connect-switch-$(date -u +%Y%m%dT%H%M%SZ)"
[ -f "$CLONE/.claude-plugin/marketplace.json" ] || CLONE="/full/path/to/a/clone/of/ai-connect"

HAVE_OLD=0; HAVE_NEW=0
installed "$OLD_ID" && HAVE_OLD=1
installed "$NEW_ID" && HAVE_NEW=1

echo "Claude Code folder: $CLAUDE_DIR"
OLD_VERSIONS="$(versions_of useful-claude-add-ons | tr '\n' ' ')"
echo "Old plugin ($OLD_ID): $([ $HAVE_OLD -eq 1 ] && echo installed || echo not installed)${OLD_VERSIONS:+, cached versions: $OLD_VERSIONS}"
echo "New plugin ($NEW_ID): $([ $HAVE_NEW -eq 1 ] && echo installed || echo not installed)"

CONFIGURED=0
[ -f "$HOME/.config/ai-connect/config.yaml" ] && CONFIGURED=1

# An earlier upgrade that stopped after the removal
RESUME=0
if [ -f "$PENDING" ] && { [ $HAVE_NEW -eq 0 ] || ! market_added; }; then RESUME=1; fi

if [ $HAVE_OLD -eq 0 ] && [ $HAVE_NEW -eq 0 ] && [ $CONFIGURED -eq 0 ] && [ $RESUME -eq 0 ]; then
    fail "AI Connect is not on this machine, so there is nothing to switch. Follow the fresh install pages instead."
fi

if [ $HAVE_OLD -eq 1 ]; then
    for v in $OLD_VERSIONS; do
        if older_than "$v" 0.2.15; then
            echo "Note: version $v is older than 0.2.15 (no TLS pin). After the switch, pin the Bridge: bin/ai-connect pin <fingerprint>."
        fi
        if older_than "$v" 0.2.6; then
            echo "Note: version $v is very old. If the installer says the config 'lacks' keys, add them from config.yaml.example."
        fi
    done
fi

SERVICES=0
if [ -f /etc/systemd/system/ai-connect.service ] || [ -f /etc/systemd/system/ai-connect-mcp.service ]; then
    SERVICES=1
fi
DEPLOYED=0
# deploy puts its copy under AI_CONNECT_HOME when that is set; an earlier one may be in the default
if [ -d "$HOME/.local/share/ai-connect/app" ] || { [ -n "${AI_CONNECT_HOME:-}" ] && [ -d "$AI_CONNECT_HOME/app" ]; }; then
    DEPLOYED=1
fi
if [ $RUN_INSTALLER -eq 1 ] && { [ $SERVICES -eq 1 ] || [ $DEPLOYED -eq 1 ]; }; then
    fail "--run-installer is for a plain client. This machine has services or a deploy install: run without it and follow the printed step."
fi

# Already on the new plugin: an upgrade, which finishes with the client installer on a plain client.
# Without a config that installer would ask questions, so it is left to you.
UPGRADE=$HAVE_NEW
[ $RESUME -eq 0 ] || UPGRADE=1
if [ $UPGRADE -eq 1 ] && [ $CONFIGURED -eq 1 ] && [ $SERVICES -eq 0 ] && [ $DEPLOYED -eq 0 ]; then
    RUN_INSTALLER=1
fi

# Check the installer's Python before the swap: it needs 3.11, and an existing venv keeps its own
if [ $RUN_INSTALLER -eq 1 ]; then
    PY=python3
    # install.sh's per-user venv; one that does not run is remade with python3
    VENV="${AI_CONNECT_VENV:-${AI_CONNECT_HOME:-$HOME/.local/share/ai-connect}/venv}"
    if "$VENV/bin/python" -c 'import sys' >/dev/null 2>&1; then PY="$VENV/bin/python"; fi
    "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1 \
        || fail "the client installer needs Python 3.11 or newer, and $PY is missing or older. Nothing was changed."
fi

# An upgrade adds the marketplace again from where it was added (a local clone, say), so that is
# read, and a local one looked for, before anything is removed
if [ $UPGRADE -eq 1 ]; then
    if market_added; then
        SOURCE="$(recorded_source "$PLUGINS/known_marketplaces.json")" || SOURCE=""
        [ -n "$SOURCE" ] || fail "cannot read where the '$NEW_MARKET' marketplace was added from. Nothing was changed."
    elif [ $RESUME -eq 1 ]; then
        SOURCE="$(recorded_source "$PENDING")" || SOURCE=""
        [ -n "$SOURCE" ] || fail "cannot read the source an earlier run kept in $PENDING (delete it to add from GitHub). Nothing was changed."
    fi
    case "$SOURCE" in /*) LOCAL=1 ;; *) LOCAL=0; if windows_absolute "$SOURCE"; then LOCAL=1; fi ;; esac
    if [ $LOCAL -eq 1 ]; then
        [ -f "$SOURCE" ] || [ -f "$SOURCE/.claude-plugin/marketplace.json" ] \
            || fail "the '$NEW_MARKET' marketplace was added from $SOURCE, which is not there now. Nothing was changed."
    fi
fi

# Back up: copies only, owner-only, nothing printed from them
backup_file() {
    [ -f "$1" ] || return 0
    if [ $DRY_RUN -eq 1 ]; then
        echo "  would copy $1 -> $BACKUP/$2"
    else
        cp -p "$1" "$BACKUP/$2"
        chmod 600 "$BACKUP/$2"
        echo "  copied $1"
    fi
}
echo "Backup folder: $BACKUP (may hold secrets; delete it once all is well)"
# A subshell, so the tight umask does not reach claude or the installer
(
    umask 077
    if [ $DRY_RUN -eq 0 ]; then
        mkdir -p "$BACKUP"
        chmod 700 "$BACKUP"
    fi
    backup_file "$CLAUDE_DIR/settings.json" settings.json
    backup_file "$CLAUDE_DIR/settings.local.json" settings.local.json
    backup_file "$CLAUDE_JSON" claude.json
    backup_file "$PLUGINS/installed_plugins.json" installed_plugins.json
    backup_file "$PLUGINS/known_marketplaces.json" known_marketplaces.json
    # Holds this machine's token: copied, never printed
    backup_file "$HOME/.config/ai-connect/config.yaml" ai-connect-config.yaml
)

# A switch adds the new plugin first and removes the old last: if a step fails, the old one is
# still there. An upgrade has to remove its marketplace first ("plugin update" fails on this repo).
step() {
    local a line
    line="$(shown "$CLAUDE")"
    for a in "$@"; do line="$line $(shown "$(masked "$a")")"; done
    if [ $DRY_RUN -eq 1 ]; then
        echo "  would run: $line"
        return 0
    fi
    echo "  running: $line"
    if ! "$CLAUDE" "$@"; then
        echo "switch-marketplace: that command failed; stopped. Nothing after it was run." >&2
        rollback_text >&2
        exit 1
    fi
}

echo "Plugin:"
if [ $UPGRADE -eq 1 ]; then
    if [ $RESUME -eq 1 ]; then
        echo "  an earlier upgrade stopped part way: finishing it"
    else
        echo "  $NEW_ID is already installed: upgrading it"
    fi
    # Removing the marketplace also uninstalls its plugin; ~/.config/ai-connect is not part of either
    if market_added; then
        echo "  note: removing the marketplace also deletes the plugin's saved options and data"
        if [ $DRY_RUN -eq 0 ]; then
            ( umask 077; cp "$PLUGINS/known_marketplaces.json" "$PENDING"; chmod 600 "$PENDING" )
        fi
        step plugin marketplace remove "$NEW_MARKET"
    fi
    step plugin marketplace add "$SOURCE"
    step plugin install "$NEW_ID"
else
    if market_added; then
        echo "  marketplace '$NEW_MARKET' is already added. If the install gives an old version, see 'After every plugin update'."
    else
        step plugin marketplace add "$NEW_REPO"
    fi
    step plugin install "$NEW_ID"
fi
[ $DRY_RUN -eq 1 ] || rm -f "$PENDING"
if [ $HAVE_OLD -eq 1 ]; then
    step plugin uninstall "$OLD_ID"
fi

echo
NEW_DIR="$(installed_new_dir || true)"
INSTALLED_DIR="$NEW_DIR"
# Only for the printed step or a dry run: the highest cached version may not be the installed one
[ -n "$NEW_DIR" ] || NEW_DIR="$(newest_new_dir || true)"
[ -n "$NEW_DIR" ] || NEW_DIR="$PLUGINS/cache/$NEW_MARKET/ai-connect/<version>"
# A dry run installs nothing, so what is installed now is the old folder
[ $DRY_RUN -eq 0 ] || NEW_DIR="$PLUGINS/cache/$NEW_MARKET/ai-connect/<new version>"
if [ $RUN_INSTALLER -eq 1 ]; then
    if [ $DRY_RUN -eq 1 ]; then
        echo "  would run: bash $NEW_DIR/install.sh --client"
    else
        [ -n "$INSTALLED_DIR" ] || { rollback_text >&2; fail "the installed version's folder is unknown; run the installer by hand"; }
        [ -f "$NEW_DIR/install.sh" ] || { rollback_text >&2; fail "no install.sh under $NEW_DIR; run the installer by hand"; }
        bash "$NEW_DIR/install.sh" --client || { rollback_text >&2; fail "the installer failed"; }
    fi
elif [ $UPGRADE -eq 1 ] && [ $DEPLOYED -eq 1 ]; then
    echo "The Bridge and services were not touched. This machine has a deploy install, which keeps its own"
    echo "copy of the code: run the same deploy command again from $NEW_DIR when you want to update it."
elif [ $UPGRADE -eq 1 ] && [ $SERVICES -eq 1 ]; then
    echo "The Bridge and services were not touched; they still run from the old folder, which Claude Code"
    echo "may delete later. To move this machine's AI Connect tools to the new version only:"
    echo "  cd $NEW_DIR"
    echo "  bash install.sh --client"
    echo "Only when you want to move and restart the Bridge or services as well:"
    echo "  bash install.sh --server      # plus --http / --vpn-subnet=... if you used them"
else
    echo "Still to do (required): the MCP server still points at the old folder. Run"
    echo "  cd $NEW_DIR"
    if [ $SERVICES -eq 1 ]; then
        echo "  bash install.sh --server      # plus --http / --vpn-subnet=... if you used them"
    else
        echo "  bash install.sh --client"
    fi
    if [ $DEPLOYED -eq 1 ]; then
        echo "  This machine has a deploy install: run the same deploy command again instead."
    fi
fi
echo "If ~/.claude/CLAUDE.md has an '@.../integrations/claude-code/CLAUDE.md' line, point it at the new folder."
echo "Restart your Claude Code sessions yourself when ready; this script stops none."
rollback_text
echo
if [ $DRY_RUN -eq 1 ]; then
    echo "Dry run: nothing was changed."
    exit 0
fi
VERSION=""
[ -z "$INSTALLED_DIR" ] || VERSION="$(version_in "$INSTALLED_DIR" || true)"
SHIPS="$(shipped_version || true)"
if [ -z "$VERSION" ]; then
    echo "Check: the plugin steps ran, but the installed version could not be confirmed. Run: claude plugin list"
elif [ -n "$SHIPS" ] && [ "$SHIPS" != "$VERSION" ]; then
    echo "Check: $NEW_ID $VERSION is installed, but the marketplace ships $SHIPS."
else
    echo "Success: $NEW_ID $VERSION is installed."
fi
