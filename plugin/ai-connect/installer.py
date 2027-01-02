"""The platform-independent steps of the AI-Connect installation.

install.sh (Linux) and install.ps1 (Windows) create the venv, install the
dependencies and set up the services. Everything else happens here, run
with the venv's Python, so it is written once for both:

    installer.py config --server    # Bridge machine: write the config, generate its tokens
    installer.py config --client    # every other machine: write the config, ask for its token
        --fingerprint SHA256        # pin the Bridge's certificate: wss:// (--port if not 10000)
        --plain                     # plain ws:// instead, deprecated (--port if not 9999)
    installer.py observer-token     # Bridge machine: (re)generate the observer token
    installer.py user-token         # Bridge machine: (re)generate the user token
    installer.py add-peer <name>    # Bridge machine: add a peer, print its new token once
    installer.py revoke-peer <name> # Bridge machine: remove a peer's token
    installer.py ports              # Bridge machine: the ports its firewall rule opens, by the config
    installer.py claude             # register the MCP server and the state hooks with Claude Code
    installer.py unregister         # remove both from Claude Code again

The plugin itself (the watcher hooks) comes from the ai-connect marketplace:
claude plugin install ai-connect@ai-connect

The state hooks (busy / idle / waiting) are not in the plugin's hooks.json:
they call the MCP server, which exists only once it is registered here, and
an mcp_tool hook has no quiet mode. So `claude` writes them into the user's
Claude Code settings next to the registration, and `unregister` takes them
out again (state_hooks.py).
"""

import argparse
import contextlib
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

import bridge_tls
import firewall_ports
import fs_replace
import join_codes
import root_policy
import state_hooks
from config_loader import (CONFIG_PATH, OBSERVER_TOKEN_PATH, USER_TOKEN_PATH, _tls_settings, auth_refusal,
                           config_refusal, read_yaml, split_url, url_port)

REPO = Path(__file__).resolve().parent
CONFIG_EXAMPLE = REPO / "config.yaml.example"
MCP_SERVER = state_hooks.MCP_SERVER
# The MCP server and the services run from a copy in the per-user folder: a plugin update replaces REPO, whose
# name carries the version. Not deploy's app/: that one is deploy's to sync and to purge
RUNTIME = "runtime"
# In the copy: says the installer made it, and lists the only files a later update may remove
RUNTIME_MANIFEST = ".ai-connect-runtime"
# Beside it after install.sh / install.ps1 uninstalled: nothing of theirs runs from the copy any more, so
# deploy uninstall --purge need not keep the venv for it. The next stage removes it
RUNTIME_RELEASED = ".ai-connect-uninstalled"
STAGE_SKIP_DIRS = {"venv", ".venv", "ENV", "tests", "__pycache__", ".pytest_cache", ".ruff_cache", ".git", ".idea",
                   ".vscode"}
STAGE_SKIP_SUFFIXES = {".pyc", ".pyo", ".db", ".log", ".token"}
PLUGIN = "ai-connect@ai-connect"
# What `claude mcp remove` says when there is nothing to remove
NOT_REGISTERED = "No MCP server named"
# The template's sections a machine without the Bridge reads. server: and auth: are the Bridge's; mcp: has defaults
CLIENT_SECTIONS = ("client", "logging")
# client.bridge_url as config.yaml.example had it up to 0.2.60: copies of that file exist
OLD_EXAMPLE_URL = "ws://127.0.0.1:9999"
# Exit code of `unregister` when the MCP server may still be registered (no Claude Code CLI found); install.sh and
# install.ps1 then keep the venv and the runtime copy marked as in use. Not 1 (a failure) or 2 (argparse)
STILL_REGISTERED = 3
# In CLAUDE_CONFIG_DIR when that is set, where Claude Code then keeps its settings
CLAUDE_SETTINGS = state_hooks.user_settings_path()
# Reading all traffic and writing as a user are the user's tools: agents run
# as the same user and could read the token files or run the observer
# program; these keep Claude Code from doing it by accident (not against an
# agent set on it). A peer's own client.token is not denied: an agent already
# acts as that peer, so reading it grants nothing new.
# In Claude Code rules "/path" is relative to the settings file, "~/path" to home
TOKEN_DENY_RULES = [
    rule
    for path in (OBSERVER_TOKEN_PATH, USER_TOKEN_PATH)
    for rule in (f"Read(~/{path.relative_to(Path.home()).as_posix()})", f"Bash(*{path.name}*)")
] + ["Bash(*observer_client*)"]


def _dotted_keys(tree: dict, prefix: str = "") -> set[str]:
    keys = set()
    for key, value in tree.items():
        path = f"{prefix}{key}"
        keys |= _dotted_keys(value, f"{path}.") if isinstance(value, dict) else {path}
    return keys


def _example() -> dict:
    with open(CONFIG_EXAMPLE, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _token_sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _placeholder_token() -> str:
    """The example's own client.token value -- public, since it ships in the repo."""
    return _example()["client"]["token"]


def _reject_placeholder(token: str, what: str) -> None:
    if token == _placeholder_token():
        sys.exit(f"{what} is still the example placeholder, not a real token. Generate one and use that instead.")


def check_config(config_path: Path | None = None, server: bool = True) -> None:
    """Stop if config.yaml lacks keys this machine needs, or still trusts the example token.

    server: the Bridge machine needs every key the template has, any other machine CLIENT_SECTIONS only.
    """
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    config = _read_config(config_path)
    example = _example()
    if not server:
        example = {section: example[section] for section in CLIENT_SECTIONS}
    missing = _dotted_keys(example) - _dotted_keys(config)
    if missing:
        sys.exit(
            f"{config_path} lacks: {', '.join(sorted(missing))}\n"
            f"Add them as in {CONFIG_EXAMPLE} and run the installer again."
        )
    auth = {} if config.get("auth") is None else config["auth"]
    if not isinstance(auth, dict):
        sys.exit(f"{config_path}: auth: is not a mapping. Fix it and run the installer again.")
    if auth.get("allow_shared_token") and auth.get("token") in (None, "", _placeholder_token()):
        sys.exit(
            f"{config_path}: auth.allow_shared_token is true but auth.token is unset or the example "
            "placeholder -- that value is public (it ships in the repo), so anyone who finds it could "
            "connect as any peer. Generate a real token (openssl rand -hex 32) or turn allow_shared_token off."
        )


def check_auth(config_path: Path | None = None) -> None:
    """Bridge machine: stop if the Bridge would refuse server: or auth: as config.yaml has them, as check_listen does."""
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    if why := config_refusal(_read_config(config_path)):
        sys.exit(f"{config_path}: {why}. The Bridge would not start on it, so this stops here; fix that entry "
                 "and run this again.")


def _ask(question: str, default: str | None = None) -> str:
    answer = input(f"  {question}" + (f" [{default}]" if default else "") + ": ").strip()
    if answer:
        return answer
    if default is None:
        sys.exit(f"No answer to '{question}'. Aborted.")
    return default


def check_listen(config_path: Path | None = None) -> None:
    """Bridge machine: stop if the Bridge would refuse the listen address config.yaml already has.

    server/main.py check_listen_address refuses it at start, so going on would restart the service into a crash
    loop and still report success. Ending here leaves the services as they are.
    """
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    from config_loader import DEFAULT_SERVER_HOST, listen_refusal  # pylint: disable=import-outside-toplevel
    server = _read_config(config_path).get("server") or {}
    if server.get("allow_public_listen") is True:
        return
    why = listen_refusal(server.get("host") or DEFAULT_SERVER_HOST)
    if why:
        sys.exit(f"server.host in {config_path}: {why}. The Bridge would not start on it, so this stops here, "
                 "before the services are updated. Set server.host to this machine's Tailscale/WireGuard address, or, "
                 "if this is deliberate, set server.allow_public_listen: true there, then run this again.")


def is_legacy_client(config: dict) -> bool:
    """A pre-2.3 bridge: section with a host and no client: (config_loader.client_settings still reads it)."""
    legacy = config.get("bridge")
    return not config.get("client") and isinstance(legacy, dict) and bool(legacy.get("host"))


def client_is_new(config: dict) -> bool:
    """No Bridge chosen yet: nothing in this config says that the machine is meant to talk ws://.

    Not pinned, and no client.bridge_url, or the token and the URL are both still the example's. A legacy bridge:
    section with a host is an endpoint the machine holds (config_loader.client_settings reads it).
    """
    if is_legacy_client(config):
        return False
    client = config.get("client") or {}
    url = client.get("bridge_url")
    if client.get("bridge_fingerprint") or str(url or "").lower().startswith("wss:"):
        return False
    return not url or (client.get("token") == _placeholder_token() and url == OLD_EXAMPLE_URL)


def _given_fingerprint(text: str) -> str:
    try:
        return bridge_tls.normalize_fingerprint(text)
    except ValueError as err:
        sys.exit(f"--fingerprint: {err}. `ai-connect bridge cert show` on the Bridge machine prints it")


def _new_transport(fingerprint: str | None, plain: bool) -> str:
    """The pin a new client config is written with, "" for ws:// asked for with --plain. Without either option a
    person at a terminal is asked; anything else ends here, before anything is written."""
    if plain:
        return ""
    if fingerprint is None and sys.stdin is not None and sys.stdin.isatty():
        try:
            answered = _ask("SHA-256 fingerprint of the Bridge's certificate (`ai-connect bridge cert show` on the "
                            "Bridge machine; empty stops)", "")
        except EOFError:  # Windows calls NUL a terminal
            answered = ""
        fingerprint = answered or None
    if fingerprint is None:
        sys.exit("Nothing was written: a new machine needs --fingerprint SHA256 (`ai-connect bridge cert show` on "
                 "the Bridge machine prints it), or --plain for plain ws://, deprecated (install.sh: --fingerprint=, "
                 "--plain; install.cmd: -Fingerprint, -Plain)")
    return _given_fingerprint(fingerprint)


def _check_kept_transport(config_path: Path, fingerprint: str | None, plain: bool, port: int | None) -> None:
    """An existing client config is never rewritten: stop when an option asks for what it does not hold, so that
    nobody believes a rerun changed it. Without a pin and without a refusal, say how to set one."""
    config = _read_config(config_path)
    client = join_codes.client_in(config)
    url = split_url(client.get("bridge_url"))
    held = client.get("bridge_fingerprint")
    pinned = bool(held) or url.scheme == "wss"
    kept = f"{config_path} is kept as it is"
    if not pinned and client_is_new(config):
        # `ai-connect pin` needs an endpoint to check, so it is no way on from here
        step = (f"{config_path} names no Bridge yet, and the installer does not change an existing config. Run "
                "`ai-connect join` with a join code, or with --token-file, --bridge HOST:PORT, --name N and "
                "--fingerprint SHA256 or --plain (--force replaces a token it holds); or move the file away and "
                "run the installer again with the option")
        if plain or fingerprint is not None or port is not None:
            sys.exit(step)
        print(f"  WARNING: {step}")
        return
    if plain and pinned:
        sys.exit(f"--plain: this machine is pinned to its Bridge's certificate; {kept}. `ai-connect unpin` drops "
                 "the pin")
    if fingerprint is not None:
        given = _given_fingerprint(fingerprint)
        try:
            same = bool(held) and bridge_tls.normalize_fingerprint(held) == given
        except (ValueError, TypeError, AttributeError):
            same = False
        if not same:
            sys.exit(f"--fingerprint: the installer does not change an existing config; {kept}. Run `ai-connect pin "
                     f"{given}`, which checks it at the Bridge")
    if port is not None and port != url_port(url):
        sys.exit(f"--port {port}: the installer does not change an existing config; {kept}. `ai-connect pin` and "
                 "`ai-connect join` change the endpoint")
    if not pinned:
        print("  WARNING: this machine has no certificate pin (plain ws://, deprecated since 0.2.15): pin the Bridge "
              "with `ai-connect pin <fingerprint>`, the fingerprint `ai-connect bridge cert show` prints on the "
              "Bridge machine")


def _require_tls(server: dict) -> None:
    """A new Bridge's server: opens no plain ws:// listener (ADR 0012). Only for a file this run creates: the code
    default stays false and the template carries no key, so an existing config keeps its listeners. What the
    template says about tls wins."""
    tls = server.get("tls") or {}
    if tls.get("enabled", True):
        server["tls"] = {"required": True, **tls}


def write_config(server: bool, config_path: Path | None = None, finish=None, *, fingerprint: str | None = None,
                 plain: bool = False, port: int | None = None) -> None:
    """Write config.yaml from the template; an existing one is only checked.

    finish(config), for a new file only, sets what must be in it from the first save: a second save that fails
    would leave the file without it, and the next run takes such a file for an existing machine's. It owns the
    endpoint too (deploy), so no transport is asked for.

    fingerprint, plain, port: a client's --fingerprint, --plain and --port. A new client config needs one of the
    first two."""
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    given = fingerprint is not None or plain or port is not None
    if server and given:
        sys.exit("--fingerprint, --plain and --port go with --client: a Bridge machine pins its own certificate")
    if plain and fingerprint is not None:
        sys.exit("--plain and --fingerprint exclude each other")
    if port is not None and not 0 < port <= 65535:
        sys.exit(f"--port {port} is not a port (1-65535)")
    if config_path.exists():
        check_config(config_path, server)
        if server:
            check_auth(config_path)
            check_listen(config_path)
        elif finish is None:
            _check_kept_transport(config_path, fingerprint, plain, port)
        print(f"  Config kept: {config_path}")
        return
    # Decided before any other question: a refusal leaves nothing behind
    pin = "" if server or finish else _new_transport(fingerprint, plain)

    config = _example()
    # The name this machine's token is bound to on the Bridge
    config["client"]["name"] = _ask("Peer name of this machine", socket.gethostname())
    ws_port = config["server"]["port"]
    if server:
        # Before anything is written: this name goes into auth.peers below
        # The name alone: there is no server: to judge yet
        if why := auth_refusal({"auth": {"peers": {config["client"]["name"]: "0" * 64}}}):
            sys.exit(join_codes.not_written(why))
        # Never 0.0.0.0: that listens on every interface this machine has,
        # including any public one. TLS (a pinned certificate) protects the
        # traffic, but the plain ws:// port of the transition release does
        # not -- only a VPN interface should ever be able to reach either
        config["server"]["host"] = _ask(
            "Bridge listen address (this machine's Tailscale/WireGuard IP)", "127.0.0.1"
        )
        from config_loader import listen_refusal  # pylint: disable=import-outside-toplevel
        why = listen_refusal(config["server"]["host"])
        if why:
            print(f"  WARNING: {why}. The Bridge will not start on it: change server.host in {config_path}, or, "
                  "if this is deliberate, set server.allow_public_listen: true there")
        config["client"]["bridge_url"] = _bridge_url(config["server"]["host"], ws_port)
        _require_tls(config["server"])
    else:
        if pin:
            config["client"]["bridge_fingerprint"] = pin
        config["client"]["bridge_url"] = _bridge_url(
            _ask("IP or hostname of the Bridge machine (its VPN address)"),
            port or (_tls_settings(config["server"], ws_port)["tls_port"] if pin else ws_port), tls=bool(pin)
        )
        token = _ask("This machine's peer token (from `installer.py add-peer <name>` on the Bridge machine)")
        _reject_placeholder(token, "Peer token")
        config["client"]["token"] = token

    if finish:
        finish(config)

    with _config_lock(config_path):
        # Looked at again: the prompts above take as long as the person does
        created_meanwhile = config_path.exists()
        if not created_meanwhile:
            # A Bridge's own peer is pinned before the file exists: a certificate that cannot be made leaves no
            # config on plain ws:// for the next run to keep
            pinned = _pin_into(config, config_path) if server else None
            _save_config(config, config_path)
    if created_meanwhile:
        # Kept and checked, like one that was there all along
        write_config(server, config_path, finish, fingerprint=fingerprint, plain=plain, port=port)
        return
    print(f"  Config written: {config_path}")

    if server:
        for role in TOKEN_PATHS:
            create_token(role, config_path)
        # The Bridge machine runs a peer of its own Bridge too
        peer_name = config["client"]["name"]
        with _config_lock(config_path):
            own_token = _add_peer(peer_name, config_path)
            config = _read_config(config_path)
            config["client"]["token"] = own_token
            _save_config(config, config_path)
        print(f"  This machine's own peer token ('{peer_name}') generated and filled in")
        _say_pinned(config, pinned)
    elif join_codes.client_in(config).get("bridge_fingerprint"):
        # Not checked here: the VPN may not be up yet, and a wrong pin or port fails closed (no token is sent)
        print(f"  Pinned: {config['client']['bridge_url']}. Check it with `ai-connect status`; `ai-connect pin` "
              "corrects a wrong fingerprint or port")
    else:
        print("  bridge_url is plain ws:// (deprecated since 0.2.15): pin the Bridge with `ai-connect pin "
              "<fingerprint>`, the fingerprint `ai-connect bridge cert show` prints on the Bridge machine")


def bridge_ports(config_path: Path | None = None) -> tuple[list[int], list[int]] | None:
    """(ports the Bridge's firewall rule opens, ports it closes) by config.yaml; None when that cannot be
    told, and the caller then changes no rule. No value of the config is in any message."""
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    try:
        config = _read_config(config_path)
        server, bridge = config.get("server") or {}, config.get("bridge") or {}
        port = server.get("port", bridge.get("port"))
        if type(port) is not int or not 0 < port <= 65535:  # pylint: disable=unidiomatic-typecheck  # not a bool
            return None
        tls = _tls_settings(server, port)
    except (OSError, AttributeError, TypeError, ValueError, OverflowError):
        return None
    opened = firewall_ports.listen_ports(port, tls["tls_port"] if tls["tls_enabled"] else 0, tls["tls_required"])
    if not opened:
        return None
    return opened, [port] if tls["tls_required"] and port not in opened else []


def pin_own_bridge(config_path: Path | None = None) -> str:
    """Bridge machine: make its TLS certificate (if none) and point its own peer at wss:// with that pin.

    Returns the fingerprint. The certificate goes into <config dir>/tls/
    (bridge_tls.py: 0700 directory, owner-only key); the Bridge serves it from
    its next start.
    """
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    # One lock from the read to the save (the Bridge takes it too, at start, to make the certificate)
    with _config_lock(config_path):
        config = _read_config(config_path)
        pinned = _pin_into(config, config_path)
        if pinned:
            _save_config(config, config_path)
    _say_pinned(config, pinned)
    return pinned[0].fingerprint if pinned else ""


def _pin_into(config: dict, config_path: Path):
    """Make the certificate (if none) and set the own peer's wss:// endpoint and pin in `config`, unsaved.

    (certificate, whether it was made); None with TLS off. The caller holds _config_lock."""
    import bridge_tls  # pylint: disable=import-outside-toplevel  # needs cryptography, the Bridge's dependency
    from config_loader import server_settings  # pylint: disable=import-outside-toplevel
    settings = server_settings(config)
    if not settings.tls_enabled:
        return None
    _private_dir(config_path.parent)
    try:
        info, created = bridge_tls.ensure(config_path.parent, settings.tls_validity_days)
    except bridge_tls.TlsError as err:
        sys.exit(str(err))
    config["client"]["bridge_url"] = _bridge_url(config["server"]["host"], settings.tls_port, tls=True)
    config["client"]["bridge_fingerprint"] = info.fingerprint
    return info, created


def _say_pinned(config: dict, pinned) -> None:
    if not pinned:
        print("  server.tls.enabled is false: no certificate made; this Bridge serves plain ws:// only")
        return
    info, created = pinned
    print(f"  TLS certificate {'made' if created else 'kept'}: {info.cert_path} (SHA-256 {info.fingerprint}, "
          f"valid until {info.not_after:%Y-%m-%d}); this machine's peer uses {config['client']['bridge_url']}")
    if ((config.get("server") or {}).get("tls") or {}).get("required") is True:
        print("  server.tls.required is true: no plain ws:// listener, so every peer needs that SHA-256. For a peer "
              "that cannot use wss://: `ai-connect bridge tls allow-plain`, then restart the Bridge")


def _bridge_url(host: str, port: int, tls: bool = False) -> str:
    host = f"[{host}]" if ":" in host else host
    return f"{'wss' if tls else 'ws'}://{host}:{port}"


def _private_dir(path: Path) -> None:
    """The directory a secret file goes in. AI-Connect's own config directory is closed to everyone but its
    owner, new or already there (vpn/tsadmin.py private_dir: 0700, on Windows an ACL of this user alone);
    any other directory is the caller's, and is only made when missing."""
    if path != CONFIG_PATH.parent:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return
    sys.path.append(str(REPO / "vpn"))
    import tsadmin  # pylint: disable=import-error,import-outside-toplevel
    try:
        tsadmin.private_dir(path)
    except tsadmin.Failure as err:
        sys.exit(str(err))


def _write_private(path: Path, text: str) -> None:
    """Write a secret file whole, readable by its owner only from the first byte.

    mkstemp creates the temp file 0600 on POSIX whatever the umask, and
    os.replace moves it into place atomically, so the secret never sits in a
    file others may open (a reader that opens it early keeps its descriptor
    after a later chmod). On Windows the file inherits the directory's ACL,
    and the config directory's is the user's alone.
    """
    _private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        fs_replace.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _save_config(config: dict, config_path: Path | None = None) -> None:
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    # The config holds a token: it is a secret file
    _write_private(config_path, yaml.safe_dump(config, sort_keys=False))


@contextlib.contextmanager
def _config_lock(config_path: Path):
    """join_codes.auth_lock around one read-modify-write of config.yaml.

    The running Bridge redeems join codes into the same file, and the
    ai-connect CLI writes it too: a read-modify-write outside this lock can
    write a revoked peer back, or drop a peer redeemed in between.
    """
    try:
        with join_codes.auth_lock(config_path.parent):
            yield
    except TimeoutError as err:
        sys.exit(f"{err}: another ai-connect command or the Bridge is writing it; run this again")
    except join_codes.LockError as err:
        sys.exit(str(err))


def _read_config(config_path: Path) -> dict:
    """config.yaml as a mapping. A YAML error names its place only: PyYAML's message quotes the line, a token."""
    try:
        with open(config_path, encoding="utf-8") as f:
            config = read_yaml(f)
    except yaml.YAMLError as err:
        sys.exit(f"{config_path} is not valid YAML ({join_codes.yaml_error_place(err)}); fix it and run this again")
    except ValueError as err:
        sys.exit(f"{config_path}: {err}")
    if not isinstance(config, dict):
        sys.exit(f"{config_path} is not a YAML mapping")
    return config


# Role -> token file; the config key of its hash is auth.<role>_token_sha256
TOKEN_PATHS = {"observer": OBSERVER_TOKEN_PATH, "user": USER_TOKEN_PATH}


def create_token(role: str, config_path: Path | None = None) -> None:
    """Write a new token of the role to its file, its hash into the config, and deny agents reading it.

    The Bridge only learns the hash; the token stays in its own file for the
    person's tools (reading all traffic, writing as a user). A new token
    locks out the old one within seconds: a running Bridge polls config.yaml
    (server/auth_reload.py) and closes connections made with the old one.
    """
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    path = TOKEN_PATHS[role]
    token = secrets.token_hex(32)
    with _config_lock(config_path):
        config = _read_config(config_path)
        if config.get("auth") is None:
            config["auth"] = {}
        if isinstance(config["auth"], dict):  # anything else: refused below
            config["auth"][f"{role}_token_sha256"] = _token_sha256(token)
        # Before the token file: a refused write leaves both as they were
        if why := config_refusal(config):
            sys.exit(join_codes.not_written(why))
        _write_private(path, token + "\n")
        _save_config(config, config_path)
    print(f"  {role.capitalize()} token written: {path} (a running Bridge picks it up within seconds)")
    _deny_tokens_to_claude()


def _add_peer(name: str, config_path: Path) -> str:
    """Create a peer, store its token's SHA-256, return the raw token (caller shows/uses it once).

    Under the auth lock (reentrant: the CLI's `bridge token` already holds it).
    """
    with _config_lock(config_path):
        config = _read_config(config_path)
        try:
            peers = join_codes.peers_of(config)
        except ValueError as err:
            sys.exit(join_codes.not_written(str(err)))
        if name in peers:
            sys.exit(f"Peer '{name}' already exists. Run `revoke-peer {name}` first to replace its token.")
        token = secrets.token_hex(32)  # 256 bits
        if why := join_codes.refusal_with_peer(config, name, _token_sha256(token)):
            sys.exit(join_codes.not_written(why))
        peers[name] = _token_sha256(token)
        _save_config(config, config_path)
    return token


def add_peer(name: str, config_path: Path | None = None) -> None:
    """Bridge machine: generate a new peer's token, print it once."""
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    # The names a join code and `ai-connect bridge` take. Checked here, not in _add_peer: `config --server`
    # enrols this machine under whatever name it was given (a host name may hold dots)
    if not join_codes.PEER_NAME_RE.fullmatch(name):
        sys.exit(f"Invalid peer name {name!r}: use 1-63 letters, digits or hyphens, starting with a letter or digit")
    if config_path.exists() and join_codes.unrestricted_beside_restrictions(_read_config(config_path), name):
        sys.exit(f"Not added: auth.allow restricts other peers and has no entry for '{name}'. Restrict it first "
                 f"(ai-connect bridge allow --name {name} ... --before-invite), or, for a machine of your own, "
                 f"ai-connect bridge token --name {name} --unrestricted")
    token = _add_peer(name, config_path)
    print(f"  Peer '{name}' added. On that machine set client.name: '{name}' and client.token to this (shown once):")
    print(f"    {token}")
    print("  It also needs this Bridge's certificate: `ai-connect bridge cert show` here, then on that machine")
    print("  install.sh --client --fingerprint=SHA256 (install.cmd -Client -Fingerprint SHA256), or "
          "`ai-connect pin SHA256`.")
    print("  A running Bridge accepts it within seconds; no restart needed.")


def revoke_peer(name: str, config_path: Path | None = None) -> None:
    """Bridge machine: remove a peer so its token no longer authenticates."""
    config_path = config_path or CONFIG_PATH  # at call time: a patched CONFIG_PATH must count
    with _config_lock(config_path):
        config = _read_config(config_path)
        peers = join_codes.peers_in(config)
        if name not in peers:
            # Before "no such peer": the same revocation run again is still not in effect
            if why := config_refusal(config):
                sys.exit(join_codes.not_in_effect(name, why, removed=False))
            sys.exit(f"No such peer: '{name}'")
        del peers[name]
        _save_config(config, config_path)
        why = config_refusal(config)
    if why:
        sys.exit(join_codes.not_in_effect(name, why))
    print(f"  Peer '{name}' revoked (a running Bridge picks it up within seconds)")


def _deny_tokens_to_claude() -> None:
    if not CLAUDE_SETTINGS.exists():
        print(f"  {CLAUDE_SETTINGS} not found; add these deny rules once Claude Code is installed:")
        print("    " + ", ".join(TOKEN_DENY_RULES))
        return
    with open(CLAUDE_SETTINGS, encoding="utf-8") as f:
        settings = json.load(f)
    deny = settings.setdefault("permissions", {}).setdefault("deny", [])
    added = [rule for rule in TOKEN_DENY_RULES if rule not in deny]
    if not added:
        return
    deny.extend(added)
    with open(CLAUDE_SETTINGS, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"  Claude Code may not read the token files or run observer_client: {', '.join(added)} in {CLAUDE_SETTINGS}")


def _find_claude() -> str | None:
    """Claude Code's CLI: from PATH, else where its native installer puts it.

    On Windows the native installer does not add ~/.local/bin to PATH.
    """
    found = shutil.which("claude")
    if found:
        return found
    native = Path.home() / ".local" / "bin" / ("claude.exe" if sys.platform == "win32" else "claude")
    if native.exists():
        print(f"  {native} is not in PATH; using it directly. Add {native.parent} to PATH for the terminal.")
        return str(native)
    return None


def _claude(claude: str, *args: str) -> subprocess.CompletedProcess:
    # check=False: the callers judge the return code themselves (see _check)
    return subprocess.run([claude, *args], capture_output=True, text=True, check=False)


def _check(result: subprocess.CompletedProcess, what: str) -> None:
    if result.returncode != 0:
        sys.exit(f"{what} failed:\n{result.stdout}{result.stderr}")


def _state_hooks(step):
    """Run a state_hooks step on the user's settings; a file it will not touch ends the installer."""
    try:
        return step(CLAUDE_SETTINGS)
    except state_hooks.SettingsError as error:
        sys.exit(str(error))


def runtime_dir() -> Path:
    """<AI_CONNECT_HOME, else the per-user folder>/runtime; install.sh and install.ps1 spell the same place."""
    home = os.environ.get("AI_CONNECT_HOME") or Path.home().joinpath(
        *(("AppData", "Local") if os.name == "nt" else (".local", "share")), "ai-connect")
    return Path(os.path.abspath(Path(home) / RUNTIME))


def _stage_files(root: Path) -> dict[str, Path]:
    files = {}
    for here, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in STAGE_SKIP_DIRS]
        for name in names:
            path = Path(here) / name
            if path.suffix not in STAGE_SKIP_SUFFIXES and name not in ("config.yaml", RUNTIME_MANIFEST,
                                                                      RUNTIME_RELEASED):
                files[path.relative_to(root).as_posix()] = path
    return files


def stage(source: Path = REPO, dest: Path | None = None) -> Path:
    """Bring the per-user copy of the plugin up to source's files and return the folder to run from.

    A folder there that this did not make is left alone, and source is returned. An update removes only
    files an earlier one listed in the manifest, never anything else found there.
    """
    dest = dest or runtime_dir()
    # In use again
    if (dest / RUNTIME_MANIFEST).is_file():
        (dest / RUNTIME_RELEASED).unlink(missing_ok=True)
    if source.resolve() == dest.resolve():
        return dest
    # Ends here rather than returning source: the shell installers run a marked runtime they find
    if hasattr(os, "getuid") and dest.exists() and dest.stat().st_uid != os.getuid():
        sys.exit(f"{dest} is not owned by this user: nothing was copied there. Move it away, then run this again.")
    manifest = dest / RUNTIME_MANIFEST
    if not manifest.is_file() and dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        print(f"  WARNING: {dest} is not a copy the installer made; it is left alone, and the MCP server and "
              f"services run from {source} (a plugin update moves that folder)", file=sys.stderr)
        return source
    want = _stage_files(source)
    had = set(manifest.read_text(encoding="utf-8").splitlines()) if manifest.is_file() else set()
    dest.mkdir(parents=True, exist_ok=True)
    # Both lists first: a copy that stops halfway is still known as the installer's
    manifest.write_text("".join(f"{rel}\n" for rel in sorted(had | set(want))), encoding="utf-8")
    for rel, path in want.items():
        target = dest / rel
        if target.is_file() and target.read_bytes() == path.read_bytes():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        # Replaced, not rewritten in place: a running Bridge may have the old file open
        part = target.with_name(target.name + ".install-part")
        shutil.copy2(path, part)
        os.replace(part, target)
    for rel in had - set(want):
        target = (dest / rel).resolve()
        if rel and target.is_relative_to(dest.resolve()) and target.is_file():
            target.unlink()
    manifest.write_text("".join(f"{rel}\n" for rel in sorted(want)), encoding="utf-8")
    return dest


def register_claude() -> None:
    """Register the MCP server (with this venv's Python) and the state hooks with Claude Code.

    The server is registered from the per-user copy, brought up to date here
    first (stage), so a run by hand from the versioned plugin folder does not
    leave the registration pointing at a folder the next update replaces.
    The hooks plugin is not installed here: it ships in the
    ai-connect marketplace, and this directory is that plugin.
    The state hooks go into the user's settings only here, once the server
    they call is registered: without it each of them is an error on every
    prompt, tool call and turn end.
    """
    claude = _find_claude()
    if claude is None:
        print(
            "  Claude Code not found in PATH. Once it is installed, run:\n"
            f'    "{os.path.abspath(sys.executable)}" "{REPO / "installer.py"}" claude'
        )
        return

    # Read first: settings this cannot read end the step before anything is
    # registered, not halfway
    _state_hooks(state_hooks.read)
    # Copied before the old registration goes: a copy that fails leaves that one in place
    app = stage(REPO)

    # Replace an existing registration, so a moved repository or a new venv
    # takes effect
    removed = _claude(claude, "mcp", "remove", "-s", "user", MCP_SERVER)
    if removed.returncode != 0 and NOT_REGISTERED not in removed.stdout + removed.stderr:
        _check(removed, "claude mcp remove")
    # abspath, not resolve(): resolving follows the venv's symlink to the system Python
    python = os.path.abspath(sys.executable)
    _check(
        _claude(claude, "mcp", "add", "-s", "user", MCP_SERVER, "--", python, str(app / "client" / "server.py")),
        "claude mcp add",
    )
    print(f"  MCP server '{MCP_SERVER}' registered: {python}")
    if _state_hooks(state_hooks.add):
        print(f"  State hooks ({', '.join(state_hooks.STATE_HOOKS)}) written to {CLAUDE_SETTINGS}")
    else:
        print(f"  State hooks already in {CLAUDE_SETTINGS}")
    print(f"  Watcher hooks: claude plugin install {PLUGIN} (if not already installed)")


def unregister_claude() -> bool:
    """Remove the MCP server and the state hooks from Claude Code; the plugin is uninstalled separately.

    False when the MCP server may still be registered: there is no Claude Code CLI to remove it with.
    """
    # Read first, as in register_claude. The hooks go whether or not the CLI
    # is found: they are in a file, and without the server they only fail.
    _state_hooks(state_hooks.read)
    claude = _find_claude()
    if claude is None:
        print(f"  Claude Code not found in PATH: the MCP server was not unregistered: claude mcp remove -s user "
              f"{MCP_SERVER}")
    else:
        removed = _claude(claude, "mcp", "remove", "-s", "user", MCP_SERVER)
        if removed.returncode != 0 and NOT_REGISTERED not in removed.stdout + removed.stderr:
            _check(removed, "claude mcp remove")
        print("  AI-Connect MCP server removed from Claude Code")
    if _state_hooks(state_hooks.remove):
        print(f"  State hooks removed from {CLAUDE_SETTINGS}")
    print(f"  Watcher hooks: claude plugin uninstall {PLUGIN}")
    return claude is not None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    # Every step takes it: root_policy.py says what it allows, and in what order the switches count
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(root_policy.FLAG, action="store_true", dest="allow_root",
                        help="allow running as root (Linux/macOS); also AI_CONNECT_ALLOW_ROOT or install.allow_root")
    steps = parser.add_subparsers(dest="step", required=True)
    config = steps.add_parser("config", parents=[common], help="write or check ~/.config/ai-connect/config.yaml")
    mode = config.add_mutually_exclusive_group(required=True)
    mode.add_argument("--server", action="store_true", help="Bridge machine: generate its tokens")
    mode.add_argument("--client", action="store_true", help="other machines: ask for the peer token")
    transport = config.add_mutually_exclusive_group()
    transport.add_argument("--fingerprint", help="with --client: the Bridge certificate's SHA-256 (`bridge cert "
                           "show`): wss://, pinned")
    transport.add_argument("--plain", action="store_true", help="with --client: plain ws://, deprecated")
    config.add_argument("--port", type=int, help="with --client: the Bridge's port (default: 10000 with "
                        "--fingerprint, 9999 with --plain)")
    steps.add_parser("observer-token", parents=[common],
                     help="Bridge machine: generate the token for reading all traffic")
    steps.add_parser("user-token", parents=[common],
                     help="Bridge machine: generate the token for writing to agents as a user")
    add_peer_parser = steps.add_parser("add-peer", parents=[common],
                                       help="Bridge machine: add a peer, print its new token once")
    add_peer_parser.add_argument("name", help="peer name, as used in auth.peers and that machine's client.name")
    revoke_peer_parser = steps.add_parser("revoke-peer", parents=[common], help="Bridge machine: remove a peer's token")
    revoke_peer_parser.add_argument("name", help="peer name to remove from auth.peers")
    steps.add_parser("stage", parents=[common], help="copy the plugin to the per-user folder the MCP server "
                                                    "and the services run from")
    steps.add_parser("claude", parents=[common], help="register the MCP server and the state hooks with Claude Code")
    steps.add_parser("unregister", parents=[common], help="remove the MCP server and the state hooks from Claude Code")
    steps.add_parser("ports", parents=[common], help="print the Bridge ports the firewall opens, by the config")
    args = parser.parse_args(argv)

    # install.sh has already said it once (AI_CONNECT_ROOT_WARNED): each step need not say it again
    try:
        root = root_policy.check(args.allow_root, config_path=CONFIG_PATH,
                                 warn=not os.environ.get("AI_CONNECT_ROOT_WARNED"))
    except root_policy.RootPolicyError as err:
        sys.exit(f"ai-connect: {err}")

    if args.step == "config":
        write_config(server=args.server, config_path=CONFIG_PATH, fingerprint=args.fingerprint, plain=args.plain,
                     port=args.port)
    elif args.step in ("observer-token", "user-token"):
        create_token(args.step.removesuffix("-token"), CONFIG_PATH)
    elif args.step == "add-peer":
        add_peer(args.name, CONFIG_PATH)
    elif args.step == "revoke-peer":
        revoke_peer(args.name, CONFIG_PATH)
    elif args.step == "stage":
        print(f"  Runs from: {stage()}")
    elif args.step == "claude":
        register_claude()
    elif args.step == "ports":  # what install.sh and install.ps1 read: "open ..." and, with required, "closed ..."
        found = bridge_ports(CONFIG_PATH)
        if found is None:
            sys.exit(f"ai-connect: the Bridge's ports cannot be read from {CONFIG_PATH} (server.port, server.tls)")
        print("open", *found[0])
        if found[1]:
            print("closed", *found[1])
    else:
        unregistered = unregister_claude()
    if root == root_policy.ALLOWED:
        root_policy.secure(CONFIG_PATH.parent)
    # A config just written with an address the Bridge refuses ends the install before the services, as a kept one
    # does in write_config. Here, not there: deploy writes the config through write_config too
    if args.step == "config" and args.server:
        check_listen(CONFIG_PATH)
    if args.step == "unregister" and not unregistered:
        sys.exit(STILL_REGISTERED)


if __name__ == "__main__":
    main()
