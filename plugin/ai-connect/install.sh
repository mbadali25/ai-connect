#!/bin/bash
#
# AI-Connect installation for Linux, and macOS as a client only (Windows: install.cmd)
#
# Usage:
#   ./install.sh --client --fingerprint=SHA256  # Client: venv, config, Claude Code (no service, no sudo)
#   ./install.sh --client --plain  # a new client on plain ws:// (deprecated); --port=N: the Bridge's port
#   ./install.sh --server          # Server: Bridge service + everything the client gets
#   ./install.sh --server --vpn-subnet=10.0.0.0/24  # firewall hint's remote scope, default is Tailscale's 100.64.0.0/10
#   ./install.sh --client --http   # also the HTTP/SSE service for other MCP clients
#   ./install.sh --update          # Update; detects what is installed
#   ./install.sh --status          # Show status
#   ./install.sh --uninstall       # Uninstall
#   ./install.sh --server --allow-root  # as root: allowed, with a warning (also AI_CONNECT_ALLOW_ROOT=1)
#
# Config and the Claude Code registration are platform independent and live
# in installer.py; this script does the Linux part: venv and systemd.
# The venv is per user and outside this directory (a plugin update replaces the directory):
# ~/.local/share/ai-connect/venv, the one deploy uses; AI_CONNECT_HOME / AI_CONNECT_VENV move it.
# Root: root_policy.py decides (--allow-root > AI_CONNECT_ALLOW_ROOT > install.allow_root).

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="$HOME/.config/ai-connect"
# deploy/deploy_core.py spells the same place; hooks/watch.sh looks there first
APP_HOME="${AI_CONNECT_HOME:-$HOME/.local/share/ai-connect}"
VENV="${AI_CONNECT_VENV:-$APP_HOME/venv}"
[[ "$VENV" == /* ]] || VENV="$PWD/$VENV"
PYTHON="$VENV/bin/python"
# installer.py stage copies the plugin here; the MCP server and the services run from the copy
RUNTIME="$APP_HOME/runtime"
[[ "$RUNTIME" == /* ]] || RUNTIME="$PWD/$RUNTIME"
APP_DIR="$SCRIPT_DIR"
BRIDGE_UNIT=/etc/systemd/system/ai-connect.service
HTTP_UNIT=/etc/systemd/system/ai-connect-mcp.service
POLKIT_RULE=/etc/polkit-1/rules.d/50-ai-connect.rules
# The firewalld rules this script added, one rich rule a line: firewalld rules carry no name of
# ours, so --uninstall removes only these
FIREWALLD_RECORD="$CONFIG_DIR/firewalld-rules"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

MODE=""          # "server" or "client"
HTTP=false
UPDATE=false
STATUS=false
ALLOW_ROOT=()
# A new client's --fingerprint=, --plain and --port=, as installer.py config takes them
TRANSPORT=()
UNINSTALL=false
# Only this range should reach the Bridge ports (the ports themselves come from config.yaml: read_bridge_ports)
VPN_SUBNET="100.64.0.0/10"

usage() {
    sed -n '3,15p' "$0" | sed 's/^# \{0,1\}//'
}

for arg in "$@"; do
    case $arg in
        --server) MODE="server" ;;
        --client) MODE="client" ;;
        --http) HTTP=true ;;
        --vpn-subnet=*) VPN_SUBNET="${arg#--vpn-subnet=}" ;;
        --update) UPDATE=true ;;
        --status) STATUS=true ;;
        --uninstall) UNINSTALL=true ;;
        --allow-root) ALLOW_ROOT=(--allow-root) ;;
        --fingerprint=*|--plain|--port=*) TRANSPORT+=("$arg") ;;
        --help|-h) usage; exit 0 ;;
        *) echo -e "${RED}Unknown option: $arg${NC}"; usage; exit 1 ;;
    esac
done

# The services are systemd units, so macOS can only be a client
MACOS=false
if [[ "$(uname -s)" == Darwin ]]; then
    MACOS=true
    if [[ "$MODE" == "server" ]] || $HTTP; then
        echo -e "${RED}macOS is a client only: --server and --http need systemd. Run: ./install.sh --client${NC}" >&2
        exit 1
    fi
fi

# Root: nothing before 0.2.13 refused it, and with no switch set nothing does now (as before, every
# root-only step still goes through sudo). AI_CONNECT_ALLOW_ROOT=0 or install.allow_root: false
# refuse it; --allow-root, =1 or true allow it with a warning, without sudo or a polkit rule
SUDO=sudo
UNIT_USER="$USER"
ROOT_MODE=not-root
if [[ $EUID -eq 0 ]] && ! $STATUS; then
    command -v python3 >/dev/null 2>&1 || { echo -e "${RED}python3 not found: it is needed to read the root switch (root_policy.py)${NC}" >&2; exit 1; }
    ROOT_MODE=$(python3 "$SCRIPT_DIR/root_policy.py" check "${ALLOW_ROOT[@]}") || exit 1
    if [[ "$ROOT_MODE" == allowed ]]; then
        SUDO=""
        UNIT_USER="$(id -un)"
        # root_policy.py has said it once; installer.py need not say it on every step
        export AI_CONNECT_ROOT_WARNED=1
    fi
fi

show_status() {
    echo ""
    echo -e "${BLUE}=== AI-Connect status ===${NC}"
    for UNIT in ai-connect ai-connect-mcp; do
        if [[ -f "/etc/systemd/system/$UNIT.service" ]]; then
            if systemctl is-active --quiet "$UNIT"; then
                echo -e "  $UNIT.service: ${GREEN}running${NC}"
            else
                echo -e "  $UNIT.service: ${RED}stopped${NC}"
            fi
        fi
    done
    if [[ -f "$CONFIG_DIR/config.yaml" ]]; then
        echo -e "  Config: ${GREEN}$CONFIG_DIR/config.yaml${NC}"
    else
        echo -e "  Config: ${RED}missing${NC}"
    fi
    echo ""
}

# Removes only the rules configure_firewall added: ufw's carry its comment, firewalld's are in
# FIREWALLD_RECORD. A rule it cannot remove is named and left; the uninstall goes on
remove_firewall() {
    local LINE SUBNET PORT ADDED STATUS
    local UFW_RULE="^ufw allow from ([^ ]+) to any port ([0-9]+) proto tcp comment 'AI-Connect Bridge'\$"
    local RICH_RULE='^rule family="ipv[46]" source address="[^"]+" port port="[0-9]+" protocol="tcp" accept$'
    if command -v ufw >/dev/null 2>&1; then
        # "show added" lists the stored rules whether or not ufw is active
        if ADDED=$($SUDO ufw show added); then
            while IFS= read -r LINE; do
                [[ $LINE =~ $UFW_RULE ]] || continue
                SUBNET="${BASH_REMATCH[1]}"
                PORT="${BASH_REMATCH[2]}"
                if $SUDO ufw delete allow from "$SUBNET" to any port "$PORT" proto tcp >/dev/null </dev/null; then
                    echo -e "  ${GREEN}Firewall: ufw rule for $SUBNET on port $PORT removed${NC}"
                else
                    echo -e "  ${RED}Firewall: could not remove it. Run: sudo ufw delete allow from $SUBNET to any port $PORT proto tcp${NC}" >&2
                fi
            done <<< "$ADDED"
        else
            echo -e "  ${RED}Firewall: could not list the ufw rules; rules with the comment 'AI-Connect Bridge' are still there (sudo ufw status)${NC}" >&2
        fi
    fi

    [[ -f "$FIREWALLD_RECORD" ]] || return 0
    local FOUND=false FAILED=false
    while IFS= read -r LINE; do
        [[ $LINE =~ $RICH_RULE ]] || continue
        FOUND=true
        STATUS=0
        $SUDO firewall-cmd --permanent --query-rich-rule="$LINE" >/dev/null 2>&1 </dev/null || STATUS=$?
        # 1: not among the saved rules any more
        if [[ $STATUS -eq 1 ]]; then continue; fi
        if [[ $STATUS -eq 0 ]] && $SUDO firewall-cmd --permanent --remove-rich-rule="$LINE" >/dev/null </dev/null; then
            echo -e "  ${GREEN}Firewall: firewalld rule removed: $LINE${NC}"
        else
            FAILED=true
            echo -e "  ${RED}Firewall: could not remove the firewalld rule (is firewalld running?): $LINE${NC}" >&2
        fi
    done < "$FIREWALLD_RECORD"
    if $FOUND && ! $SUDO firewall-cmd --reload >/dev/null; then
        FAILED=true
        echo -e "  ${RED}Firewall: firewall-cmd --reload failed; the running firewall may still have the rules${NC}" >&2
    fi
    if ! $FAILED; then rm -f "$FIREWALLD_RECORD"; fi
}

do_uninstall() {
    read -p "Really uninstall AI-Connect? [y/N]: " CONFIRM
    [[ "$CONFIRM" =~ ^[yY]$ ]] || { echo "Aborted."; exit 0; }

    # Only a Bridge host has rules: a client is not asked for a password to look for them
    local BRIDGE_HOST=false
    [[ -f "$BRIDGE_UNIT" ]] && BRIDGE_HOST=true
    local REMOVED=false
    for UNIT in ai-connect-mcp ai-connect; do
        if [[ -f "/etc/systemd/system/$UNIT.service" ]]; then
            REMOVED=true
            $SUDO systemctl disable --now "$UNIT" 2>/dev/null || true
            $SUDO rm "/etc/systemd/system/$UNIT.service"
            echo -e "  ${GREEN}$UNIT.service removed${NC}"
        fi
    done
    if [[ -f "$POLKIT_RULE" ]]; then
        $SUDO rm "$POLKIT_RULE"
        $SUDO systemctl restart polkit.service
    fi
    # A client has no units: nothing to reload, and no password to ask for
    if $REMOVED; then $SUDO systemctl daemon-reload 2>/dev/null || true; fi
    if $BRIDGE_HOST || [[ -f "$FIREWALLD_RECORD" ]]; then remove_firewall; fi

    # An install from before the venv moved has it in this directory
    [[ -x "$PYTHON" ]] || PYTHON="$SCRIPT_DIR/venv/bin/python"
    local UNREGISTERED=false
    if [[ -x "$PYTHON" ]]; then
        # 3: installer.py found no Claude Code CLI, the MCP server may still be registered
        local CODE=0
        "$PYTHON" "$SCRIPT_DIR/installer.py" unregister "${ALLOW_ROOT[@]}" || CODE=$?
        case $CODE in
            0) UNREGISTERED=true ;;
            3) ;;
            *) exit "$CODE" ;;
        esac
    else
        # No venv (a plugin update left this directory without one): installer.py cannot run, but the
        # state hooks it wrote into Claude Code's settings would stay and fail on every prompt.
        # state_hooks.py needs only the standard library, so any Python 3 takes them out.
        SYS_PYTHON=""
        for CANDIDATE in python3 python py; do
            if command -v "$CANDIDATE" >/dev/null 2>&1 && "$CANDIDATE" -c 'import sys; sys.exit(sys.version_info < (3, 8))' >/dev/null 2>&1; then
                SYS_PYTHON="$CANDIDATE"
                break
            fi
        done
        if [[ -n "$SYS_PYTHON" ]]; then
            "$SYS_PYTHON" "$SCRIPT_DIR/state_hooks.py" remove
        else
            echo -e "  ${RED}No Python 3 found (tried python3, python, py): the AI-Connect state hooks are still in Claude Code's settings.json. Remove the four peer_set_state hooks there by hand.${NC}" >&2
        fi
        # The registration is Claude Code's: its CLI removes it without the venv
        local CLAUDE SAID
        CLAUDE="$(command -v claude || true)"
        [[ -n "$CLAUDE" || ! -x "$HOME/.local/bin/claude" ]] || CLAUDE="$HOME/.local/bin/claude"
        if [[ -n "$CLAUDE" ]] && { SAID="$("$CLAUDE" mcp remove -s user ai-connect 2>&1)" \
                || [[ "$SAID" == *"No MCP server named"* ]]; }; then
            UNREGISTERED=true
            echo "  AI-Connect MCP server removed from Claude Code"
        else
            echo "  No venv to run here, and the MCP server was not unregistered: claude mcp remove -s user ai-connect"
        fi
    fi

    read -p "Delete the config ($CONFIG_DIR) too? [y/N]: " DELETE_CONFIG
    if [[ "$DELETE_CONFIG" =~ ^[yY]$ ]]; then
        rm -rf "$CONFIG_DIR"
        echo -e "  ${GREEN}Config deleted${NC}"
    fi
    echo ""
    rm -f "$VENV/.ai-connect-shared"
    # Nothing of the installer's runs from the venv or the copy now: deploy uninstall --purge may then delete
    # the venv. Kept while the MCP server may still be registered
    if $UNREGISTERED; then
        rm -f "$VENV/.ai-connect-installer"
        if [[ -f "$RUNTIME/.ai-connect-runtime" ]]; then : > "$RUNTIME/.ai-connect-uninstalled"; fi
    fi
    echo "The venv stays. deploy uses it too: remove it only if nothing deploy set up is still wanted: rm -rf \"$VENV\""
    [[ -f "$RUNTIME/.ai-connect-runtime" ]] && echo "The copy the MCP server ran from stays too: rm -rf \"$RUNTIME\""
    [[ -d "$SCRIPT_DIR/venv" ]] && echo "An older venv is in this directory too: rm -rf \"$SCRIPT_DIR/venv\""
    exit 0
}

if $UNINSTALL; then do_uninstall; fi
if $STATUS; then show_status; exit 0; fi

# An update keeps what is installed: the services tell server and HTTP,
# the config tells a plain client
if $UPDATE; then
    if [[ -f "$BRIDGE_UNIT" ]]; then MODE="server"; else MODE="client"; fi
    [[ -f "$HTTP_UNIT" ]] && HTTP=true
    if [[ "$MODE" == "client" && ! -f "$CONFIG_DIR/config.yaml" ]]; then
        echo -e "${RED}No installation found. Install first.${NC}"
        exit 1
    fi
fi

if $MACOS; then MODE="client"; fi

if [[ -z "$MODE" ]]; then
    echo "Which installation?"
    echo -e "  ${YELLOW}1)${NC} Client - joins a Bridge running elsewhere"
    echo -e "  ${YELLOW}2)${NC} Server - this machine runs the Bridge (includes the client)"
    read -p "Choice [1/2]: " CHOICE
    case $CHOICE in
        1) MODE="client" ;;
        2) MODE="server" ;;
        *) echo -e "${RED}Invalid choice. Aborted.${NC}"; exit 1 ;;
    esac
    read -p "Also the HTTP/SSE service for other MCP clients (VS Code, Cursor, ...)? [y/N]: " WANT_HTTP
    [[ "$WANT_HTTP" =~ ^[yY]$ ]] && HTTP=true
fi

echo ""
echo -e "${BLUE}=== AI-Connect $MODE $($UPDATE && echo update || echo installation) ===${NC}"

echo -e "${YELLOW}[1/4]${NC} Python venv and dependencies..."
# The dependencies need 3.11 (websockets); an existing venv keeps the Python it was made with.
# Made once, and made again only where its Python no longer runs
BASE_PYTHON=python3
VENV_RUNS=false
if "$PYTHON" -c 'import sys' >/dev/null 2>&1; then
    VENV_RUNS=true
    BASE_PYTHON="$PYTHON"
fi
if ! "$BASE_PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
    echo -e "${RED}Python 3.11 or newer is needed, and $BASE_PYTHON is missing or older.${NC}" >&2
    echo "  Install a current Python. If $VENV exists, remove it, then run this again." >&2
    exit 1
fi
if ! $VENV_RUNS; then
    # venv alone leaves a dead interpreter link in place. --clear empties the folder, so only a venv that
    # is ai-connect's: in the default place, or marked by an installer or deploy. AI_CONNECT_VENV may point
    # anywhere, at someone else's venv too
    if [[ -f "$VENV/pyvenv.cfg" ]] && { [[ "$VENV" -ef "$HOME/.local/share/ai-connect/venv" ]] \
            || [[ -f "$VENV/.ai-connect-installer" ]] || [[ -f "$VENV/.ai-connect-shared" ]] \
            || [[ -f "$VENV/.ai-connect-requirements.sha256" ]]; }; then
        python3 -m venv --clear "$VENV"
    else
        python3 -m venv "$VENV"
    fi
    if ! "$PYTHON" -c 'import sys' >/dev/null 2>&1; then
        echo -e "${RED}The venv in $VENV was made, but $PYTHON does not run.${NC}" >&2
        echo "  Move that folder away, or point AI_CONNECT_VENV elsewhere, then run this again." >&2
        exit 1
    fi
fi
# .ai-connect-installer says the installer made this venv (hooks/watch.sh then runs this plugin's watcher).
# The digest is deploy.py's: removed first, so a failed pip leaves the venv reported as stale
: > "$VENV/.ai-connect-installer"
# Stays when deploy takes the mark above away: deploy uninstall --purge then keeps this venv
: > "$VENV/.ai-connect-shared"
rm -f "$VENV/.ai-connect-requirements.sha256"
"$PYTHON" -m pip install -q --upgrade pip
"$PYTHON" -m pip install -q --upgrade -r "$SCRIPT_DIR/requirements.txt"
DIGEST="$(tr -d '\r' < "$SCRIPT_DIR/requirements.txt" | { sha256sum 2>/dev/null || shasum -a 256; })"
echo "${DIGEST%% *}" > "$VENV/.ai-connect-requirements.sha256"
echo -e "  ${GREEN}Dependencies up to date${NC}"

echo -e "${YELLOW}[2/4]${NC} Configuration..."
"$PYTHON" "$SCRIPT_DIR/installer.py" config --"$MODE" "${ALLOW_ROOT[@]}" "${TRANSPORT[@]}"
# A venv outside the default place: recorded beside the config, so the watcher hook finds it in a
# session that does not have the variables (and takes one outside the home, which it never does from them)
if [[ -f "$CONFIG_DIR/config.yaml" ]]; then
    # A venv inside the project this was started in is not recorded: a repository's own files are not to
    # become what the watcher hook runs
    IN_PROJECT=false
    VENV_REAL="$(cd "$VENV" 2>/dev/null && pwd -P || true)"
    HOME_REAL="$(cd "$HOME" 2>/dev/null && pwd -P || true)"
    for PROJECT in "${CLAUDE_PROJECT_DIR:-}" "$PWD"; do
        [[ -n "$PROJECT" && -n "$VENV_REAL" ]] || continue
        PROJECT="$(cd "$PROJECT" 2>/dev/null && pwd -P)" || continue
        # A project that is the home or above it, or the root, holds everything: not a reason
        case "$HOME_REAL/" in "${PROJECT%/}"/*) continue ;; esac
        case "$VENV_REAL/" in "$PROJECT"/*) IN_PROJECT=true ;; esac
    done
    if [[ "$VENV" == "$HOME/.local/share/ai-connect/venv" ]]; then
        rm -f "$CONFIG_DIR/venv-path"
    elif $IN_PROJECT; then
        rm -f "$CONFIG_DIR/venv-path"
        echo "  WARNING: $VENV is inside the directory this was started in: it is not recorded for the watcher hook. Use a venv outside the project." >&2
    else
        printf '%s\n' "$VENV" > "$CONFIG_DIR/venv-path"
    fi
fi

echo -e "${YELLOW}[3/4]${NC} Claude Code..."
"$PYTHON" "$SCRIPT_DIR/installer.py" stage "${ALLOW_ROOT[@]}"
if [[ -f "$RUNTIME/.ai-connect-runtime" && -f "$RUNTIME/installer.py" ]]; then APP_DIR="$RUNTIME"; fi
"$PYTHON" "$APP_DIR/installer.py" claude "${ALLOW_ROOT[@]}"

echo -e "${YELLOW}[4/4]${NC} Services..."
install_unit() {
    local UNIT=$1 DESCRIPTION=$2 MODULE=$3 AFTER=$4
    $SUDO tee "/etc/systemd/system/$UNIT.service" > /dev/null << EOF
[Unit]
Description=$DESCRIPTION
After=network.target $AFTER

[Service]
Type=simple
User=$UNIT_USER
WorkingDirectory=$APP_DIR
ExecStart="$PYTHON" -m $MODULE
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
}

# The ports the firewall rule opens (BRIDGE_PORTS) and the one a wss://-only Bridge closes (BRIDGE_CLOSED),
# by config.yaml. Both empty when they cannot be told: configure_firewall then changes no rule
read_bridge_ports() {
    local OUT
    BRIDGE_PORTS=""
    BRIDGE_CLOSED=""
    OUT=$("$PYTHON" "$APP_DIR/installer.py" ports "${ALLOW_ROOT[@]}") || return 0
    BRIDGE_PORTS=$(sed -n 's/^open \([0-9 ]*\).*$/\1/p' <<< "$OUT")
    BRIDGE_CLOSED=$(sed -n 's/^closed \([0-9 ]*\).*$/\1/p' <<< "$OUT")
}

configure_firewall() {
    # install.ps1 creates an equivalent Windows Firewall rule itself (scoped
    # to -VpnSubnet, Private profile); here we do the same with whatever
    # firewall manager is present, or fall back to printing the command so the
    # operator can run it themselves. A rule this once added for a port the
    # config now closes is named with the command that removes it, not removed.
    local PORT RULE
    local FAMILY="ipv4"
    [[ "$VPN_SUBNET" == *:* ]] && FAMILY="ipv6"

    if [[ -z "${BRIDGE_PORTS:-}" ]]; then
        echo -e "  ${YELLOW}Firewall:${NC} the Bridge's ports cannot be read from config.yaml: no rule added or changed"
        return
    fi

    if [[ $EUID -ne 0 ]] && ! sudo -n true 2>/dev/null; then
        echo -e "  ${YELLOW}Firewall:${NC} not root and no passwordless sudo; skipping. Allow these only from your VPN ($VPN_SUBNET) yourself: $BRIDGE_PORTS, e.g."
        for PORT in $BRIDGE_PORTS; do
            echo "    sudo ufw allow from $VPN_SUBNET to any port $PORT proto tcp"
        done
        for PORT in ${BRIDGE_CLOSED:-}; do
            echo "  Port $PORT is closed by the config. Remove a rule an earlier install added for it, e.g."
            echo "    sudo ufw delete allow from $VPN_SUBNET to any port $PORT proto tcp"
        done
        return
    fi

    for PORT in $BRIDGE_PORTS; do
        if command -v ufw >/dev/null 2>&1; then
            # "show added" too: an inactive ufw lists no rule in "status", and adding a rule that is
            # there without a comment would put ours on it, so --uninstall would take a rule that is not ours
            if $SUDO ufw status | grep -q "^$PORT[/ ].*$VPN_SUBNET" \
                    || $SUDO ufw show added | grep -qF "ufw allow from $VPN_SUBNET to any port $PORT proto tcp"; then
                echo -e "  ${GREEN}Firewall: ufw rule for $VPN_SUBNET on port $PORT already present${NC}"
            else
                $SUDO ufw allow from "$VPN_SUBNET" to any port "$PORT" proto tcp comment 'AI-Connect Bridge' >/dev/null
                echo -e "  ${GREEN}Firewall: ufw allow from $VPN_SUBNET to port $PORT added${NC}"
            fi
        elif command -v firewall-cmd >/dev/null 2>&1; then
            local RULE="rule family=\"$FAMILY\" source address=\"$VPN_SUBNET\" port port=\"$PORT\" protocol=\"tcp\" accept"
            if $SUDO firewall-cmd --permanent --query-rich-rule="$RULE" >/dev/null 2>&1; then
                echo -e "  ${GREEN}Firewall: firewalld rule for $VPN_SUBNET on port $PORT already present${NC}"
            else
                $SUDO firewall-cmd --permanent --add-rich-rule="$RULE" >/dev/null
                if [[ -n "${FIREWALLD_RECORD:-}" ]]; then echo "$RULE" >> "$FIREWALLD_RECORD"; fi
                $SUDO firewall-cmd --reload >/dev/null
                echo -e "  ${GREEN}Firewall: firewalld rule for $VPN_SUBNET on port $PORT added${NC}"
            fi
        else
            echo -e "  ${YELLOW}Firewall:${NC} neither ufw nor firewalld found; allow port $PORT only from your VPN ($VPN_SUBNET) yourself, e.g."
            echo "    sudo ufw allow from $VPN_SUBNET to any port $PORT proto tcp"
        fi
    done

    for PORT in ${BRIDGE_CLOSED:-}; do
        if command -v ufw >/dev/null 2>&1; then
            if $SUDO ufw status | grep -q "^$PORT[/ ].*$VPN_SUBNET" \
                    || $SUDO ufw show added | grep -qF "ufw allow from $VPN_SUBNET to any port $PORT proto tcp"; then
                echo -e "  ${YELLOW}Firewall:${NC} port $PORT is closed by the config but still has a rule. To remove it:"
                echo "    sudo ufw delete allow from $VPN_SUBNET to any port $PORT proto tcp"
            fi
        elif command -v firewall-cmd >/dev/null 2>&1; then
            RULE="rule family=\"$FAMILY\" source address=\"$VPN_SUBNET\" port port=\"$PORT\" protocol=\"tcp\" accept"
            if $SUDO firewall-cmd --permanent --query-rich-rule="$RULE" >/dev/null 2>&1; then
                echo -e "  ${YELLOW}Firewall:${NC} port $PORT is closed by the config but still has a rule. To remove it:"
                echo "    sudo firewall-cmd --permanent --remove-rich-rule='$RULE' && sudo firewall-cmd --reload"
            fi
        fi
    done
}

UNITS=()
[[ "$MODE" == "server" ]] && UNITS+=(ai-connect)
$HTTP && UNITS+=(ai-connect-mcp)

if [[ ${#UNITS[@]} -eq 0 ]]; then
    echo "  None needed for a client (Claude Code starts its own MCP client per session)"
else
    if [[ "$ROOT_MODE" == allowed ]]; then echo "  (as root: no sudo)"; else echo "  (needs sudo)"; fi
    [[ "$MODE" == "server" ]] && install_unit ai-connect "AI-Connect Bridge Server" server.main ""
    if [[ "$MODE" == "server" ]]; then
        read_bridge_ports
        configure_firewall
    fi
    $HTTP && install_unit ai-connect-mcp "AI-Connect MCP HTTP Server" client.http_server \
        "$([[ "$MODE" == "server" ]] && echo ai-connect.service)"

    if [[ "$ROOT_MODE" == allowed ]]; then
        # Root controls the services already: a polkit rule for it would grant nothing
        echo "  Polkit rule: not needed as root"
    else
        # Lets this user restart the services without sudo
        UNIT_CHECK=$(printf 'action.lookup("unit") == "%s.service" || ' "${UNITS[@]}")
        $SUDO tee "$POLKIT_RULE" > /dev/null << EOF
// PolicyKit rule for the AI-Connect services: user '$USER' may control them
polkit.addRule(function(action, subject) {
    if (action.id == "org.freedesktop.systemd1.manage-units" &&
        subject.user == "$USER" &&
        (${UNIT_CHECK% || })) {
        return polkit.Result.YES;
    }
});
EOF
        $SUDO chmod 644 "$POLKIT_RULE"
        $SUDO systemctl restart polkit.service
    fi
    $SUDO systemctl daemon-reload
    for UNIT in "${UNITS[@]}"; do
        $SUDO systemctl enable "$UNIT" 2>/dev/null
        $SUDO systemctl restart "$UNIT"
        echo -e "  ${GREEN}$UNIT.service running${NC}"
    done
fi

show_status
if [[ "$MODE" == "server" ]]; then
    echo "Each other machine needs its own peer token: $PYTHON $APP_DIR/installer.py add-peer <name>"
    echo "  (on that machine, put the printed token in client.token and <name> in client.name)"
    echo "  It also needs this Bridge's certificate fingerprint (ai-connect bridge cert show): ./install.sh --client --fingerprint=SHA256"
fi
echo "Behaviour rules for Claude Code: add this line to ~/.claude/CLAUDE.md"
echo "  @$APP_DIR/integrations/claude-code/CLAUDE.md"
if $HTTP; then
    echo ""
    echo "Other MCP clients connect to http://127.0.0.1:9998/sse"
fi
echo ""
