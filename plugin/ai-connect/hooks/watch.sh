#!/bin/sh
# SessionStart / Stop asyncRewake hook: runs the AI-Connect message watcher
# with the venv this machine was set up with. Exit 2 wakes the session (a
# message arrived), 0 = another watcher already runs or AI-Connect was never
# set up on this machine, 1 = error (reason on stderr).
#
# Windows. hooks.json registers only this script, for every OS: a second `shell: "powershell"`
# registration exits 127 on a macOS or Linux machine without PowerShell (CLDDEV-172). On
# Windows (Git Bash: $OS is 'Windows_NT' there, unset on Linux/macOS) this script starts
# watch.ps1 and exits with its exit code, so asyncRewake's exit 2 (wake) passes through.
# Windows PowerShell is looked up at its system path first, not on a PATH a project's settings
# could set; the caller's PATH is the fallback only where that file is missing. -File returns
# the script's own exit code. watch.ps1 keeps its own guards (venv trust, PYTHON* scrub,
# USERPROFILE checks).
if [ "${OS:-}" = "Windows_NT" ]; then
    # No external tool is looked up on the caller's PATH here: the directory comes from parameter
    # expansion ($0 may use either slash), and cygpath is named by its fixed path.
    case "$0" in */* | *\\*) DIR="${0%[/\\]*}" ;; *) DIR="." ;; esac
    # PowerShell is a native program and gets a Windows path made here: MSYS's own argument
    # conversion skips some paths (apostrophes, brackets) and can be switched off
    # (MSYS_NO_PATHCONV, MSYS2_ARG_CONV_EXCL). Without cygpath the path goes through unchanged.
    PS1_FILE="$DIR/watch.ps1"
    if [ -x /usr/bin/cygpath ]; then
        PS1_FILE="$(/usr/bin/cygpath -w "$PS1_FILE")"
    fi
    WIN_PS="/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    for ps in "$WIN_PS" pwsh.exe powershell.exe; do
        # command -v for a bare name: [ -x pwsh.exe ] would test a file in the working directory
        case "$ps" in
            /*) [ -x "$ps" ] || continue ;;
            *) command -v "$ps" >/dev/null 2>&1 || continue ;;
        esac
        "$ps" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PS1_FILE"
        exit $?
    done
    echo "ai-connect watch.sh: no PowerShell (powershell.exe or pwsh.exe) found - the Windows watcher did not start (exit 0)." >&2
    exit 0
fi

# The tools below are looked up on a fixed PATH, not on one a project's settings could set; the
# caller's PATH is put back before the watcher starts.
ORIG_PATH="$PATH"
PATH="/usr/bin:/bin:/usr/sbin:/sbin"
# CDPATH makes a relative `cd` land somewhere else, and a relative HOME is a project-relative path
# once the project is the working directory: neither is accepted.
unset CDPATH
# CLAUDE_PROJECT_DIR is set by Claude Code, but a project's settings could set it to a path that
# does not exist, which would leave only the working directory as "the project". Set and
# unresolvable is not trusted: no variable-chosen venv.
PROJ_BAD=0
if [ -n "${CLAUDE_PROJECT_DIR:-}" ] && ! (cd "$CLAUDE_PROJECT_DIR" 2>/dev/null); then
    PROJ_BAD=1
fi
case "${HOME:-}" in
    /*) ;;
    *) HOME="" ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WATCHER="integrations/claude-code/aiconnect_watch.py"
# The installer writes this outside the plugin directory (config_loader.py's
# CONFIG_PATH), so it survives a plugin update and tells "never set up" from
# "set up, then the venv went with the old plugin directory".
# HOME comes from the environment, which a project's settings can set; the account database
# cannot be set that way. A HOME that is not the account's home directory and lies inside the
# project the session runs in is ignored (as if unset): a repository cannot move "the user's
# home" into itself. Other HOMEs are left alone (a test or a container may set its own).
ACCT_HOME="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6)"
# Without getent (macOS) the shell's own ~name lookup is asked instead. The name goes through
# eval, so anything but a plain user name is refused; all digits, a leading - or + would mean
# a directory-stack entry, not a user. An unknown name stays "~name" and is dropped below.
if [ -z "$ACCT_HOME" ]; then
    _user="$(id -un 2>/dev/null)"
    case "$_user" in
        '' | -* | +* | *[!A-Za-z0-9._@-]*) ;;
        *[!0-9]*) eval "ACCT_HOME=~$_user" ;;
    esac
fi
case "$ACCT_HOME" in
    /*) ;;
    *) ACCT_HOME="" ;;
esac
# Where neither gives the account home, ACCT_HOME stays empty and a HOME inside the project is
# ignored; a HOME elsewhere is left alone.
if [ -n "${HOME:-}" ]; then
    _h="$(cd "$HOME" 2>/dev/null && pwd -P)"
    if [ -z "$ACCT_HOME" ] || [ "$_h" != "$(cd "$ACCT_HOME" 2>/dev/null && pwd -P)" ]; then
        for _proj in "${CLAUDE_PROJECT_DIR:-}" "$PWD"; do
            [ -n "$_proj" ] || continue
            _p="$(cd "$_proj" 2>/dev/null && pwd -P)" || continue
            # With the account home unknown a HOME inside the project is ignored too
            case "$_h/" in "$_p"/*) HOME="$ACCT_HOME"; export HOME ;; esac
        done
    fi
fi
CONFIG="${HOME:-}/.config/ai-connect/config.yaml"

# AI_CONNECT_VENV and AI_CONNECT_HOME choose which interpreter this hook starts on every
# SessionStart and Stop, and a project's settings.json can set environment variables. So a
# value is used only when it names a directory that is an absolute path with no '..', that
# lies under the user's own home (real paths compared), and that is not inside the project
# the session runs in (the current directory, CLAUDE_PROJECT_DIR): a repository cannot
# plant the interpreter this hook runs. A value that fails is ignored, as if unset.
HOME_REAL=""
if [ -n "${HOME:-}" ]; then
    HOME_REAL="$(cd "$HOME" 2>/dev/null && pwd -P)" || HOME_REAL=""
fi
trusted_dir() {
    [ "$PROJ_BAD" = 0 ] || return 1
    case "$1" in /*) ;; *) return 1 ;; esac
    case "/$1/" in */../*) return 1 ;; esac
    _real="$(cd "$1" 2>/dev/null && pwd -P)" || return 1
    [ -n "$HOME_REAL" ] || return 1
    case "$_real/" in "$HOME_REAL"/*) ;; *) return 1 ;; esac
    for _proj in "${CLAUDE_PROJECT_DIR:-}" "$PWD"; do
        [ -n "$_proj" ] || continue
        _p="$(cd "$_proj" 2>/dev/null && pwd -P)" || continue
        # A project directory that is the home or above it holds everything under the home
        case "$HOME_REAL/" in "$_p"/*) continue ;; esac
        case "$_real/" in "$_p"/*) return 1 ;; esac
    done
    return 0
}

# Where install.sh and deploy/deploy.py (deploy.sh, setup.sh) put the venv:
# deploy_core.py's APP_HOME, where deploy also keeps a copy of the plugin. Empty
# when there is neither a trusted AI_CONNECT_HOME nor a HOME to look under.
DEPLOY_HOME=""
if [ -n "${AI_CONNECT_HOME:-}" ] && trusted_dir "$AI_CONNECT_HOME"; then
    DEPLOY_HOME="$AI_CONNECT_HOME"
elif [ -n "${HOME:-}" ]; then
    DEPLOY_HOME="$HOME/.local/share/ai-connect"
fi

# The first venv that is there, in this order. watch.ps1 has the same three.
#   1. AI_CONNECT_VENV, the variable deploy_core.py reads for its venv (trusted, see above)
#   2. the per-user venv under DEPLOY_HOME when install.sh made it (.ai-connect-installer in it),
#      which a plugin update keeps: the watcher is this plugin's own
#   3. the plugin directory's own venv, where install.sh used to create it
#   4. the per-user venv when deploy made it
# APP is the directory the watcher script is run from. With deploy's venv it is
# deploy's copy of the plugin when that holds the watcher (`deploy bridge`,
# `deploy peer --register-mcp`): the MCP server of this machine runs from that
# copy, with that venv. `deploy peer --install-hooks` alone makes the venv and
# no copy, and then the watcher is this plugin's own. A leftover copy never
# overrides the watcher of a machine the installer set up.
# Anything chosen through a variable needs the config too: a machine that was never set
# up stays silent whatever the variables say.
PYTHON=""
APP="$ROOT"
DEPLOY_OK=""
if [ -n "$DEPLOY_HOME" ] && [ -x "$DEPLOY_HOME/venv/bin/python" ] \
        && { [ -e "$CONFIG" ] || [ "$DEPLOY_HOME" = "${HOME:-}/.local/share/ai-connect" ]; }; then
    DEPLOY_OK=1
fi
# The venv the installer or deploy recorded beside the config, for one outside the default place. The
# record is in the user's own config folder, which no environment variable of a project chooses, so the
# venv it names may lie outside the home. It still must be an absolute path with no '..', outside the
# project, ai-connect's (marked), and its python the user's own. A trusted variable wins over it.
# The directory a record file beside the config names: absolute, no '..', there, outside the project.
# Sets RECORDED to it as written, or to nothing.
recorded() {
    RECORDED=""
    { IFS= read -r RECORDED < "${CONFIG%/*}/$1"; } 2>/dev/null
    # A CR from a record written on Windows. Not $'\r': sh is dash on some machines
    CR="$(printf '\r')"
    RECORDED="${RECORDED%"$CR"}"
    case "$RECORDED" in /*) ;; *) RECORDED="" ;; esac
    case "/$RECORDED/" in */../*) RECORDED="" ;; esac
    [ -n "$RECORDED" ] || return 0
    _real="$(cd "$RECORDED" 2>/dev/null && pwd -P)" || { RECORDED=""; return 0; }
    for _proj in "${CLAUDE_PROJECT_DIR:-}" "$PWD"; do
        [ -n "$_proj" ] || continue
        _p="$(cd "$_proj" 2>/dev/null && pwd -P)" || continue
        # A project that is the home or above it, or the root, holds everything: not a reason
        case "$HOME_REAL/" in "${_p%/}"/*) continue ;; esac
        case "$_real/" in "$_p"/*) RECORDED="" ;; esac
    done
}
# The user's own and not writable by everyone (group-writable is fine: umask 002 makes it so)
own_only() {
    for _f in "$@"; do
        [ -n "$(find -H "$_f" -maxdepth 0 -user "$(id -u)" ! -perm -002 2>/dev/null)" ] || return 1
    done
}
RECORD=""
RECORD_APP=""
if [ -e "$CONFIG" ] && [ "$PROJ_BAD" = 0 ] && [ "$DEPLOY_HOME" = "${HOME:-}/.local/share/ai-connect" ]; then
    recorded venv-path
    RECORD="$RECORDED"
    if [ -n "$RECORD" ] && { [ ! -x "$RECORD/bin/python" ] \
            || { [ ! -e "$RECORD/.ai-connect-installer" ] && [ ! -e "$RECORD/.ai-connect-requirements.sha256" ]; } \
            || [ -z "$(find "$RECORD/bin/python" -maxdepth 0 -user "$(id -u)" 2>/dev/null)" ] \
            || ! own_only "$_real" "$_real/bin" "$_real/pyvenv.cfg"; }; then
        RECORD=""
    fi
    # deploy's venv (no installer mark): the copy of the watcher deploy recorded, never a folder
    # guessed from where the venv is
    if [ -n "$RECORD" ] && [ ! -e "$RECORD/.ai-connect-installer" ]; then
        recorded app-path
        if [ -n "$RECORDED" ] && [ -f "$RECORDED/$WATCHER" ] \
                && own_only "$_real" "$_real/integrations" "$_real/integrations/claude-code" \
                    "$_real/$WATCHER" "$_real/client"; then
            RECORD_APP="$RECORDED"
        fi
    fi
fi
if [ -e "$CONFIG" ] && [ -n "${AI_CONNECT_VENV:-}" ] && [ -x "$AI_CONNECT_VENV/bin/python" ] \
        && trusted_dir "$AI_CONNECT_VENV" \
        && [ -n "$(find "$AI_CONNECT_VENV/bin/python" -maxdepth 0 -user "$(id -u)" 2>/dev/null)" ]; then
    PYTHON="$AI_CONNECT_VENV/bin/python"
elif [ -n "$RECORD" ]; then
    PYTHON="$RECORD/bin/python"
    if [ -n "$RECORD_APP" ]; then
        APP="$RECORD_APP"
    fi
elif [ -n "$DEPLOY_OK" ] && [ -e "$DEPLOY_HOME/venv/.ai-connect-installer" ]; then
    PYTHON="$DEPLOY_HOME/venv/bin/python"
elif [ -x "$ROOT/venv/bin/python" ]; then
    PYTHON="$ROOT/venv/bin/python"
elif [ -n "$DEPLOY_OK" ]; then
    PYTHON="$DEPLOY_HOME/venv/bin/python"
    if [ -f "$DEPLOY_HOME/app/$WATCHER" ]; then
        APP="$DEPLOY_HOME/app"
    fi
fi

if [ -z "$PYTHON" ]; then
    if [ ! -e "$CONFIG" ]; then
        # Never set up: the plugin is installed but no installer has run.
        # Nothing to watch and nothing to report: say nothing on every event.
        exit 0
    fi
    # Set up, and no venv anywhere it is looked for. The plugin cache directory
    # changes on every plugin update, so a venv an older install.sh made inside it
    # does not come along; the per-user one does. The message names places, not
    # the values of the variables.
    echo "ai-connect watch.sh: no venv found (looked in ~/.local/share/ai-connect/venv or under AI_CONNECT_HOME, in $ROOT/venv, and at AI_CONNECT_VENV; a variable that is not an absolute path under your home, outside the project, is ignored) - run $ROOT/install.sh --client once (its venv survives plugin updates), or $ROOT/deploy/deploy.sh peer (or deploy/setup.sh) once" >&2
    exit 1
fi
# A venv install.sh made records the requirements it installed. When this plugin's requirements.txt
# differs (or cannot be hashed), say so and stop: a hook never runs pip.
VENV_DIR="${PYTHON%/bin/python}"
if [ -e "$VENV_DIR/.ai-connect-installer" ]; then
    # CR dropped, as deploy.py does: line endings are not a change of pins
    WANT=""
    if [ -r "$ROOT/requirements.txt" ]; then
        WANT="$( tr -d '\r' < "$ROOT/requirements.txt" | { sha256sum || shasum -a 256; } 2>/dev/null )"
    fi
    WANT="${WANT%% *}"
    HAVE=""
    { read -r HAVE < "$VENV_DIR/.ai-connect-requirements.sha256"; } 2>/dev/null
    if [ -z "$WANT" ] || [ "$WANT" != "$HAVE" ]; then
        echo "ai-connect watch.sh: the venv's dependencies are stale (they were not installed from this plugin's requirements.txt) - re-run the installer: $ROOT/install.sh --update" >&2
        exit 1
    fi
fi
# A project's settings can set PYTHONPATH, PYTHONPYCACHEPREFIX and the like, which would make a
# trusted interpreter import the repository's code: every PYTHON* variable is dropped.
# macOS's venv launcher variable steers the interpreter's home the same way
unset __PYVENV_LAUNCHER__
for _v in $(env | sed -n 's/^\(PYTHON[A-Za-z0-9_]*\)=.*/\1/p'); do
    unset "$_v"
done
PATH="$ORIG_PATH"
exec "$PYTHON" "$APP/$WATCHER"
