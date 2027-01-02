# pylint: disable=logging-fstring-interpolation  # upstream AI-Connect style, kept to minimise the fork's diff
"""Reads the AI-Connect config for the Bridge Server and both MCP clients."""

import errno
import hashlib
import ipaddress
import math
import logging
import os
import re
import socket
import stat
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, urlsplit

import yaml

from peer_name import PER_PROJECT, is_reserved_name, project_dir, project_peer_name, shows_peer_name

CONFIG_PATH = Path.home() / ".config" / "ai-connect" / "config.yaml"
# One owner-only token per second peer name on this machine (session_token)
SESSION_TOKEN_DIR = CONFIG_PATH.parent / "session-tokens"
# vpn/tsadmin.py PEER_NAME_RE: the names deploy and setup accept
_SESSION_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}")
# Kept out of config.yaml, which every agent reads: the Claude Code settings
# deny reading these files (see installer.py observer-token, user-token)
OBSERVER_TOKEN_PATH = CONFIG_PATH.parent / "observer.token"
USER_TOKEN_PATH = CONFIG_PATH.parent / "user.token"


def load_config() -> dict:
    """Load ~/.config/ai-connect/config.yaml.

    No defaults: without a config the services would silently talk to
    some built-in address. Missing file or missing keys stop the start
    with a message instead.
    """
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(
            f"AI-Connect config not found: {CONFIG_PATH}\n"
            f"Run ./install.sh or create it from config.yaml.example."
        )
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return read_yaml(f)


@dataclass(frozen=True)
class _Location:
    line: int
    column: int


def _error_location(err: yaml.YAMLError, text: str | bytes) -> _Location | None:
    mark = getattr(err, "problem_mark", None) or getattr(err, "context_mark", None)
    if mark is not None:
        return _Location(mark.line, mark.column)
    if isinstance(err, yaml.reader.ReaderError):
        # ReaderError counts characters for non-printables, bytes for decoding errors.
        if isinstance(text, bytes):
            encoding = "utf-16" if text.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8"
            if err.encoding != "unicode":
                text = text[:err.position]
            text = text.decode(encoding, errors="ignore")
        lines = re.split(r"\r\n|[\r\n\x85\u2028\u2029]", text[:err.position].removeprefix("\ufeff"))
        return _Location(len(lines) - 1, len(lines[-1]))
    return None


def _config_yaml_error(kind: str, location: _Location | None) -> yaml.YAMLError:
    # Loggers use type(error).__name__. Keep the name without PyYAML's original fields or formatter.
    error_type = type(kind, (yaml.YAMLError,), {})
    place = f" at line {location.line + 1}, column {location.column + 1}" if location else ""
    error = error_type(kind + place)
    error.problem_mark = location
    return error


def read_yaml(handle):
    """Keep only the error type and coordinates. Even a PyYAML mark can hold the entire config."""
    text = handle.read() if hasattr(handle, "read") else handle
    try:
        return load_strictly(text)
    except yaml.YAMLError as err:
        failure = _config_yaml_error(type(err).__name__, _error_location(err, text))
    except (OSError, UnicodeDecodeError):
        raise
    except Exception as err:  # pylint: disable=broad-exception-caught
        # A wrong !! tag can raise a plain exception quoting its value.
        failure = ValueError(parse_error_for_log(err))
    # Raising inside the handler, even with "from None", retains the original as __context__.
    raise failure


def load_strictly(handle):
    """yaml.safe_load() that refuses a doubled key under auth:, its other errors unchanged (for the callers
    that log an error's type and never its text)."""
    text = handle.read() if hasattr(handle, "read") else handle
    _refuse_doubled_keys(text)
    return yaml.safe_load(text)


def _refuse_doubled_keys(text) -> None:
    """A YAMLError when auth:, or a key under it, is written twice: YAML keeps the last and drops the first,
    which can be a restriction. Elsewhere in the file a repeated key loads as it always has."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(root, yaml.MappingNode):
        return
    blocks = [(key, value) for key, value in root.value if key.value == "auth"]
    doubled = blocks[1][0] if len(blocks) > 1 else None
    pending, visited = [value for _key, value in blocks], set()
    while pending and doubled is None:
        node = pending.pop()
        if id(node) in visited:  # an anchor can point back at itself
            continue
        visited.add(id(node))
        if isinstance(node, yaml.SequenceNode):
            pending += node.value
        elif isinstance(node, yaml.MappingNode):
            keys: set[tuple] = set()
            for key, value in node.value:
                if isinstance(key, yaml.ScalarNode):
                    if (key.tag, key.value) in keys:
                        doubled = key
                    keys.add((key.tag, key.value))
                pending.append(value)
    if doubled is not None:
        raise yaml.constructor.ConstructorError(None, None, "a key is written twice under auth:", doubled.start_mark)


# The most a frame may be nested: what walks it (scrub_surrogates among them) recurses
MAX_FRAME_DEPTH = 32


def too_deep(value: object, limit: int) -> bool:
    """value nests lists and objects more than limit levels; found without recursing."""
    pending = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        if isinstance(item, (dict, list)):
            if depth > limit:
                return True
            pending.extend((child, depth + 1) for child in (item.values() if isinstance(item, dict) else item))
    return False


_SURROGATES = re.compile(r"[\ud800-\udfff]")


def scrub_surrogates(value):
    """value with every lone surrogate, in keys too, replaced by U+FFFD. JSON carries one as an escape,
    nothing can encode it, and it ends whatever tries (a session's MCP server among them)."""
    if isinstance(value, str):
        return _SURROGATES.sub("\ufffd", value)
    if isinstance(value, list):
        return [scrub_surrogates(item) for item in value]
    if isinstance(value, dict):
        return {scrub_surrogates(key): scrub_surrogates(item) for key, item in value.items()}
    return value


# Listening on these means "on every address of this machine"; as a target
# they mean this machine. Linux accepts 0.0.0.0 as a target, Windows refuses
# it (WinError 1214), so clients on the Bridge machine connect to loopback.
_LISTEN_ALL_TO_LOOPBACK = {"0.0.0.0": "127.0.0.1", "::": "::1"}


def bridge_target(host: str) -> str:
    """The address a client connects to for a Bridge listening on host."""
    return _LISTEN_ALL_TO_LOOPBACK.get(host, host)


# The Bridge Server's settings. Unlike the rest of the config these have
# defaults: each one is the safe choice, so a missing key closes, not opens.
DEFAULT_SERVER_HOST = "127.0.0.1"
DEFAULT_HISTORY_DAYS = 14
DEFAULT_MAX_MESSAGE_BYTES = 64 * 1024
DEFAULT_RATE_PER_SECOND = 10.0
DEFAULT_MAX_STORED_PER_PEER = 10_000
DEFAULT_MAX_UNREAD_PER_PEER = 500
DEFAULT_MAX_UNREAD_BYTES_PER_PEER = 8 * 1024 * 1024
# Authenticated connections open at once, in all and per per-peer token (a
# session holds one, its watcher another). 0 = no limit
DEFAULT_MAX_CONNECTIONS = 1024
DEFAULT_MAX_CONNECTIONS_PER_TOKEN = 256
# server.max_stored_per_machine left out: this many times max_stored_per_peer
STORED_PER_MACHINE_FACTOR = 10
# server.max_unread_reserved_*_per_sender left out: this fraction of the queue cap
UNREAD_RESERVE_DIVISOR = 25


def _resolve_host(host: str) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]


def listen_refusal(host: object, resolve: Callable[[str], list[str]] = _resolve_host) -> str | None:
    """Why the Bridge may not listen on host without server.allow_public_listen, None if it may.

    Refused: "every interface" (0.0.0.0, ::) and public addresses. Loopback,
    private (RFC 1918, IPv6 ULA), link-local and Tailscale's 100.64.0.0/10
    addresses may be listened on. A host name is judged by every address it
    resolves to; a list by each of its entries.
    """
    if isinstance(host, (list, tuple)):
        return next((why for why in (listen_refusal(entry, resolve) for entry in host) if why), None)
    if not isinstance(host, str) or not host:
        return "the listen address is not an address or host name"
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addresses = [ipaddress.ip_address(found) for found in resolve(host)]
        except (OSError, ValueError):
            return f"'{host}' cannot be resolved, so where it would listen is unknown"
        if not addresses:
            return f"'{host}' resolves to no address"
    for address in addresses:
        address = getattr(address, "ipv4_mapped", None) or address
        named = f"'{host}'" if str(address) == host else f"'{host}' ({address})"
        if address.is_unspecified:
            return f"{named} listens on every interface of this machine, any public one included"
        if address.is_global:
            return f"{named} is a public address"
    return None


@dataclass(frozen=True)
class ServerSettings:
    host: str
    port: int
    history_days: int
    # auth.peers: peer name -> SHA-256 hex of that peer's own token
    peer_token_sha256: dict[str, str]
    # auth.token, the legacy token every peer shared; used only if allowed
    shared_token: str | None
    allow_shared_token: bool
    observer_token_sha256: str
    user_token_sha256: str
    max_message_bytes: int
    rate_per_second: float
    rate_burst: int
    max_stored_per_peer: int
    max_unread_per_peer: int
    max_unread_bytes_per_peer: int
    # server.tls: the wss:// listener (bridge_tls.py). On by default; its port
    # defaults to server.port + 1 (0 stays 0: any free port, for tests)
    tls_enabled: bool = True
    tls_port: int = 0
    # True: no plain ws:// listener at all, so no token ever crosses in clear
    tls_required: bool = False
    tls_validity_days: int = 730
    # True: listen on a public address or 0.0.0.0 / :: all the same (listen_refusal)
    allow_public_listen: bool = False
    max_connections: int = DEFAULT_MAX_CONNECTIONS
    max_connections_per_token: int = DEFAULT_MAX_CONNECTIONS_PER_TOKEN
    # None: derived from the matching per-peer cap (server/limits.py)
    max_stored_per_machine: int | None = None
    max_unread_reserved_per_sender: int | None = None
    max_unread_reserved_bytes_per_sender: int | None = None
    # auth.allow: restricted peer -> the only names it may see and reach (server/visibility.py)
    allow: dict[str, list[str]] = field(default_factory=dict)

    @property
    def plain_enabled(self) -> bool:
        return not self.tls_required


def _tls_settings(server: dict, port: int) -> dict:
    """server.tls as ServerSettings fields; ValueError for a value that would leave the Bridge unsafe or unreachable."""
    tls = server.get("tls")
    if tls is None:
        tls = {}
    if not isinstance(tls, dict):
        raise ValueError("server.tls must be a mapping (enabled, port, required, validity_days)")
    enabled, required = tls.get("enabled", True), tls.get("required", False)
    if not isinstance(enabled, bool) or not isinstance(required, bool):
        raise ValueError("server.tls.enabled and server.tls.required must be true or false")
    if required and not enabled:
        raise ValueError("server.tls.required is true but server.tls.enabled is false: the Bridge would listen "
                         "on nothing")
    tls_port = _number(tls.get("port", port + 1 if port else 0), "server.tls.port", 0)
    if not 0 <= tls_port <= 65535:
        raise ValueError("server.tls.port must be 0 to 65535")
    if enabled and not required and tls_port and tls_port == port:
        raise ValueError(f"server.tls.port ({tls_port}) must differ from server.port: during the transition "
                         "release ws:// and wss:// listen on two ports (set server.tls.required: true to drop ws://)")
    validity = _number(tls.get("validity_days", 730), "server.tls.validity_days", 1)
    return {"tls_enabled": enabled, "tls_port": tls_port, "tls_required": required, "tls_validity_days": validity}


UNPIN_REMEDY = ("To go on: run `ai-connect bridge tls allow-plain` on this machine (an old Bridge host keeps server: "
                "after a move), restart the Bridge if one runs here, then run this again")


def tls_required(config: dict) -> bool:
    """Whether server.tls.required closes plain ws:// on the Bridge this config.yaml is for; False without server:.

    What every way of taking a pin off asks first. Read loosely on purpose: a set value counts even beside one
    the Bridge would refuse (a bad server.tls.port, say).
    """
    server = config.get("server")
    tls = server.get("tls") if isinstance(server, dict) else None
    return isinstance(tls, dict) and bool(tls.get("required"))


def _number(value: Any, key: str, minimum: float, kind: type = int) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (kind is int and not isinstance(value, int)):
        # No message here echoes the value: a mis-indented mapping under a key would print a token nested in it
        raise ValueError(f"{key} must be a number")
    # .inf and .nan pass every comparison below, or none; int() of either raises
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{key} must be a finite number")
    if value < minimum:
        raise ValueError(f"{key} must be at least {minimum}")
    return value


_deprecation_logger = logging.getLogger("ai_connect.config")


def _deprecated(old: str, new: str) -> None:
    _deprecation_logger.warning(f"config.yaml: {old} is deprecated, read as {new}; rename it")


def _optional_number(section: dict, key: str) -> int | None:
    """server.<key> as a whole number of at least 0, None when left out."""
    value = section.get(key)
    return None if value is None else _number(value, f"server.{key}", 0)


def _setting(section: dict, key: str, bridge: dict, new_section: str, default: Any = None) -> Any:
    """section[key]; else the pre-2.3 bridge[key] with a deprecation warning; else default."""
    if key in section:
        return section[key]
    if key in bridge:
        _deprecated(f"bridge.{key}", f"{new_section}.{key}")
        return bridge[key]
    return default


# What auth.peers and the role hashes must hold. The Bridge (server/roles.py) and every command that writes
# or reports them go through the three functions below, so none takes what the Bridge would refuse
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# server/user_send.py: what may follow "User:"
_USER_ENTRY = re.compile(r"[A-Za-z0-9_.-]+")


def _allow_entry_ok(entry: object) -> bool:
    if not isinstance(entry, str) or not entry or entry == "*":
        return False
    if not is_reserved_name(entry):
        return True
    # Of the reserved names only one user's, "User:<name>", can be listed
    prefix, _, user = entry.partition(":")
    return prefix == "User" and bool(_USER_ENTRY.fullmatch(user))


# Every key auth: may hold. Another is refused: a misspelled "allow" would restrict nobody
_AUTH_KEYS = frozenset({"peers", "allow", "allow_shared_token", "token",
                        "observer_token_sha256", "user_token_sha256"})


def _allow_setting(auth: dict, peers: dict) -> dict[str, list[str]]:
    """auth.allow as written, checked. Left out: nobody is restricted. Anything else that cannot be read
    whole is a ValueError, so a restriction is never dropped and the peer left unrestricted. A key need not
    be in auth.peers: a restriction set before the peer joins, or kept after a revoke, holds when it joins.

    No message quotes a key or an entry: either could be a token pasted in the wrong place.
    """
    if "allow" not in auth:
        return {}
    allow = auth["allow"]
    if not isinstance(allow, dict):
        raise ValueError("auth.allow must map peer names to lists of names ({} for none)")
    enrolled = {name.casefold() for name in peers}
    seen: set[str] = set()
    for position, (name, entries) in enumerate(allow.items(), 1):
        if not isinstance(name, str) or not name or is_reserved_name(name):
            raise ValueError(f"auth.allow: entry {position} is not keyed by a peer name")
        if not isinstance(entries, list) or not all(_allow_entry_ok(entry) for entry in entries):
            raise ValueError(f"auth.allow: entry {position} must be a list of peer, session or User:<name> names "
                             "([] for none; \"*\" is not one, leave the peer out instead)")
        # Names are compared exactly, so these would leave a peer unrestricted without a word
        if name.casefold() in seen or (name not in peers and name.casefold() in enrolled):
            raise ValueError(f"auth.allow: entry {position} differs only in case from another entry or an "
                             "enrolled peer's name")
        seen.add(name.casefold())
    return {name: list(entries) for name, entries in allow.items()}


def auth_settings(config: dict) -> dict:
    """auth: as the keywords of server.roles.Roles; ValueError for auth.peers or auth.token of the wrong type."""
    # Only a left-out or null auth: is empty: [], false, 0 and "" are mistakes, not "nothing set"
    auth = config.get("auth")
    if auth is None:
        auth = {}
    if not isinstance(auth, dict):
        raise ValueError("auth: is not a mapping")
    if "allow" in config:
        raise ValueError("auth: a top-level allow: restricts nobody; move it under auth:")
    if set(auth) - _AUTH_KEYS:
        raise ValueError(f"auth: holds a key this Bridge does not know (it knows {', '.join(sorted(_AUTH_KEYS))})")
    bridge = config.get("bridge") or {}
    peers = auth.get("peers") or {}
    if not isinstance(peers, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in peers.items()):
        raise ValueError("auth.peers must map peer names to SHA-256 hex strings")
    # Checked with the shared token off too: server.roles.Roles hashes it either way, to say why it refused
    token = auth.get("token")
    if token == "":
        token = None
    if token is not None and not isinstance(token, str):
        raise ValueError("auth.token must be a string (quote it in config.yaml)")
    if token is not None and any("\ud800" <= char <= "\udfff" for char in token):  # it cannot be hashed or sent
        raise ValueError("auth.token holds a character that is not text (a lone surrogate); replace the token")
    return {
        "peer_token_sha256": dict(peers),
        "observer_token_sha256": _setting(auth, "observer_token_sha256", bridge, "auth", "") or "",
        "user_token_sha256": _setting(auth, "user_token_sha256", bridge, "auth", "") or "",
        "shared_token": token,
        "allow_shared_token": auth.get("allow_shared_token") is True,
        "allow": _allow_setting(auth, peers),
    }


def token_digests(peer_digests: object, observer: object, user: object, shared: object) -> set[str]:
    """Every token digest configured, lower case (the shared token's too, allowed or not); what is not a string
    is left out."""
    digests = {value.lower() for value in (*peer_digests, observer, user) if isinstance(value, str) and value}
    if isinstance(shared, str) and shared:
        # surrogatepass: a listing asks before auth_settings has refused a token that is not text
        digests.add(hashlib.sha256(shared.encode("utf-8", "surrogatepass")).hexdigest())
    return digests


def configured_digests(config: dict) -> set[str]:
    """token_digests() of a config as a command reads it, whatever its layout."""
    auth = config.get("auth") if isinstance(config.get("auth"), dict) else {}
    bridge = config.get("bridge") if isinstance(config.get("bridge"), dict) else {}
    peers = auth.get("peers") if isinstance(auth.get("peers"), dict) else {}
    return token_digests(peers.values(), auth.get("observer_token_sha256", bridge.get("observer_token_sha256")),
                         auth.get("user_token_sha256", bridge.get("user_token_sha256")), auth.get("token"))


def _holder(name: str, digest: str, position: int, configured: Iterable[str]) -> str:
    if shows_peer_name(name, digest, configured):
        return f"peer '{name}'"
    return f"entry {position} of auth.peers"


def peer_refusal(name: str, digest: str, position: int, configured: Iterable[str]) -> str | None:
    """Why the Bridge would refuse this one auth.peers entry, None if it would not. position: its place in the
    file, from 1, said instead of a key that could be a token (peer_name.shows_peer_name, which configured is
    for)."""
    if is_reserved_name(name):
        return f"auth.peers: {_holder(name, digest, position, configured)} has a reserved name, one of the Bridge's or a user's"
    if not _SHA256_HEX.fullmatch(digest.lower()):
        return (f"auth.peers: {_holder(name, digest, position, configured)} is not a SHA-256 hex digest (each line is "
                "`name: digest`, in that order)")
    return None


def auth_entries(
    peer_token_sha256: dict[str, str],
    observer_token_sha256: str = "",
    user_token_sha256: str = "",
    shared_token: str | None = None,
    allow_shared_token: bool = False,
) -> list[tuple[str, str, str | None]]:
    """(digest, "peer" | "observer" | "user" | "shared", peer name) of every token let in.

    ValueError for a reserved name, a hash that is not SHA-256 hex, or one token configured twice. The
    message names the peer or its position, never a hash or a key that could be a token.
    """
    entries: list[tuple[str, str, str | None]] = []
    # Who holds each entry's token: a peer's (name, digest, position), else the words a message uses. A peer's
    # words are made only for a refusal: _holder reads every configured digest, so one per peer is quadratic
    holders: list[tuple[str, str, int] | str] = []
    configured = token_digests(peer_token_sha256.values(), observer_token_sha256, user_token_sha256, shared_token)
    for position, (name, digest) in enumerate(peer_token_sha256.items(), 1):
        if why := peer_refusal(name, digest, position, configured):
            raise ValueError(why)
        entries.append((digest.lower(), "peer", name))
        holders.append((name, digest, position))
    for digest, role in ((observer_token_sha256, "observer"), (user_token_sha256, "user")):
        if digest:
            entries.append((digest.lower(), role, None))
            holders.append(f"the {role} token")
    if shared_token and allow_shared_token:
        entries.append((hashlib.sha256(shared_token.encode()).hexdigest(), "shared", None))
        holders.append("the shared token")
    by_digest: dict[str, list[tuple[str, str, int] | str]] = {}
    for (digest, _, _), holder in zip(entries, holders):
        by_digest.setdefault(digest, []).append(holder)
    for held_by in by_digest.values():
        if len(held_by) > 1:
            named = [who if isinstance(who, str) else _holder(*who, configured) for who in held_by]
            raise ValueError("auth: the same token is configured for more than one peer or role "
                             f"({' and '.join(named)})")
    return entries


def auth_refusal(config: dict) -> str | None:
    """Why the Bridge would refuse config's auth:, None when it would take it."""
    try:
        tokens = auth_settings(config)
        del tokens["allow"]  # checked by auth_settings itself
        auth_entries(**tokens)
    except (AttributeError, TypeError):
        return "auth: is not laid out as a mapping of names and strings"
    except ValueError as err:
        return str(err)
    return None


def server_settings(config: dict) -> ServerSettings:
    """The Bridge's settings from server: and auth:, with safe defaults.

    bridge.host is not a fallback for the listen address: it is also the
    address clients connected to, and an old "0.0.0.0" there would keep the
    Bridge open on every interface. bridge.port, bridge.history_days and the
    bridge.*_token_sha256 keys are still read, with a deprecation warning, so
    an existing config keeps working. bridge.token is not: it was what clients
    sent, now client.token.
    """
    server = config.get("server") or {}
    bridge = config.get("bridge") or {}

    port = _setting(server, "port", bridge, "server")
    if port is None:
        raise ValueError("server.port is required")
    rate = _number(server.get("rate_per_second", DEFAULT_RATE_PER_SECOND), "server.rate_per_second", 0.001, float)
    max_message_bytes = _number(
        server.get("max_message_bytes", DEFAULT_MAX_MESSAGE_BYTES), "server.max_message_bytes", 1
    )
    # Minimum 1, not 0: the caps are compared as count + 1 <= cap, so 0 would
    # refuse every message to an offline peer rather than lift the cap
    max_unread_bytes = _number(
        server.get("max_unread_bytes_per_peer", DEFAULT_MAX_UNREAD_BYTES_PER_PEER),
        "server.max_unread_bytes_per_peer", 1,
    )
    if max_unread_bytes < max_message_bytes:
        raise ValueError(
            f"server.max_unread_bytes_per_peer ({max_unread_bytes}) must be at least "
            f"server.max_message_bytes ({max_message_bytes}), or an offline peer cannot be sent one large message"
        )

    tokens = auth_settings(config)

    allow_public = server.get("allow_public_listen", False)
    if not isinstance(allow_public, bool):
        raise ValueError("server.allow_public_listen must be true or false")

    port = _number(port, "server.port", 0)
    return ServerSettings(
        host=server.get("host") or DEFAULT_SERVER_HOST,
        port=port,
        **_tls_settings(server, port),
        history_days=_number(
            _setting(server, "history_days", bridge, "server", DEFAULT_HISTORY_DAYS), "server.history_days", 1
        ),
        **tokens,
        max_message_bytes=max_message_bytes,
        rate_per_second=rate,
        rate_burst=_number(server.get("rate_burst", max(1, int(rate))), "server.rate_burst", 1),
        max_stored_per_peer=_number(
            server.get("max_stored_per_peer", DEFAULT_MAX_STORED_PER_PEER), "server.max_stored_per_peer", 0
        ),
        max_unread_per_peer=_number(
            server.get("max_unread_per_peer", DEFAULT_MAX_UNREAD_PER_PEER), "server.max_unread_per_peer", 1
        ),
        max_unread_bytes_per_peer=max_unread_bytes,
        allow_public_listen=allow_public,
        max_connections=_number(
            server.get("max_connections", DEFAULT_MAX_CONNECTIONS), "server.max_connections", 0
        ),
        max_connections_per_token=_number(
            server.get("max_connections_per_token", DEFAULT_MAX_CONNECTIONS_PER_TOKEN),
            "server.max_connections_per_token", 0,
        ),
        max_stored_per_machine=_optional_number(server, "max_stored_per_machine"),
        max_unread_reserved_per_sender=_optional_number(server, "max_unread_reserved_per_sender"),
        max_unread_reserved_bytes_per_sender=_optional_number(server, "max_unread_reserved_bytes_per_sender"),
    )


def config_refusal(config: dict) -> str | None:
    """Why the Bridge would refuse config, server: and auth: alike; None when it would take it.

    The hot reload (server/auth_reload.py) keeps the old auth table on any such error, so a change to auth: is
    in effect only when this is None. Every command that writes or reports the config asks here.
    """
    # With no server: section the missing port would be named, and a broken auth: beside it left unsaid
    if not config.get("server"):
        auth = config.get("auth")
        if auth is not None and not isinstance(auth, dict):
            return "auth: is not a mapping"
        if not isinstance((auth or {}).get("peers") or {}, dict):
            return "auth.peers is not a mapping"
    try:
        settings = server_settings(config)
        auth_entries(settings.peer_token_sha256, settings.observer_token_sha256, settings.user_token_sha256,
                     settings.shared_token, settings.allow_shared_token)
    except (AttributeError, TypeError, OverflowError):
        # Never the exception's own message: it may quote the file, which holds tokens
        return "server: or auth: is not laid out as a mapping with values of the right types"
    except ValueError as err:
        return str(err)
    return None


NOT_A_MAPPING = "config.yaml is not a mapping"
# The literal text a config check's message begins with (server_settings, auth_entries)
_SETTING_PREFIX = re.compile(r"server: or auth:|(?:server|auth)(?:\.[a-z0-9_]+)*")


def refusal_for_log(why: str) -> str:
    """A config check's reason as a log may carry it: the setting it starts with, never its text.

    The text can quote the file, which holds tokens: auth.peers names its keys, and a mapping written backwards
    has a token as one, of any shape; server.host's value is quoted too. Commands print why in full.
    """
    if why == NOT_A_MAPPING:
        return why
    setting = _SETTING_PREFIX.match(why)
    return (f"config.yaml: {setting.group() if setting else 'server: or auth:'} is not accepted; "
            "run `ai-connect bridge list` on the Bridge for the details")


def parse_error_for_log(err: Exception) -> str:
    """A failure to read config.yaml as YAML, as a log may carry it: a place, or fixed wording.

    PyYAML's messages quote the file: a YAMLError its text, and a value under the wrong !! tag raises a plain
    ValueError, KeyError or AttributeError that quotes the value.
    """
    if isinstance(err, yaml.YAMLError):
        mark = getattr(err, "problem_mark", None)
        return f"line {mark.line + 1}, column {mark.column + 1}" if mark else "not valid YAML"
    return "config.yaml holds a value that cannot be read; check any !! tag, date or number"


@dataclass(frozen=True)
class ClientSettings:
    """This machine's peer identity: kept apart from auth:, which is the Bridge's.

    A Bridge machine runs a peer of its own Bridge too, from the same
    config.yaml; with the client's token in auth.token the two would collide.
    """
    # "" = the STDIO client names itself Host:Project (see peer_name.py)
    name: str
    token: str
    host: str
    port: int
    # "" = the directory the MCP server started in
    project_dir: str
    # client.bridge_fingerprint: the Bridge certificate's SHA-256 (64 hex).
    # Set = wss:// with that pin, and nothing else; "" = plain ws:// (deprecated)
    fingerprint: str = ""
    # token is the name's own, from session-tokens/, not client.token
    own_token: bool = False

    @property
    def tls(self) -> bool:
        return bool(self.fingerprint)

    @property
    def uri(self) -> str:
        return ws_uri(self.host, self.port, self.tls)

    def connect_options(self) -> dict:
        """websockets.connect() keywords: the pinned TLS context for wss://, none for ws://."""
        return connect_options(self.fingerprint)


def ws_uri(host: str, port: int, tls: bool = False) -> str:
    """The Bridge's WebSocket URI, wss:// when tls; an IPv6 literal is bracketed."""
    host = f"[{host}]" if ":" in host else host
    return f"{'wss' if tls else 'ws'}://{host}:{port}"


def connect_options(fingerprint: str) -> dict:
    """websockets.connect() keywords for a Bridge pinned to fingerprint ("" = plain ws://, no options)."""
    if not fingerprint:
        return {}
    import bridge_tls  # pylint: disable=import-outside-toplevel  # stdlib ssl only on a client
    return bridge_tls.connect_options(fingerprint)


PLAIN_WS_WARNING = (
    "client.bridge_url is plain ws://: the token and every message cross the VPN unencrypted by AI-Connect. "
    "Deprecated since 0.2.15: pin the Bridge with `ai-connect pin <fingerprint>` "
    "(the fingerprint is what `ai-connect bridge cert show` prints on the Bridge machine) or join with a new code"
)
_warned_plain = False
# Its own logger, with a NullHandler: the warning goes to a process's configured log (the MCP client's
# file, the Bridge's journal), never to bare stderr through logging's last resort, which a hook or a
# CLI prints as its own output
_transport_logger = logging.getLogger("ai_connect.transport")
_transport_logger.addHandler(logging.NullHandler())


def mcp_listen(config: dict) -> tuple[str, int]:
    """(host, port) of the local HTTP/SSE server: mcp.host and mcp.port, loopback:9998 for what is left out."""
    mcp = config.get("mcp") or {}
    return mcp.get("host") or "127.0.0.1", mcp.get("port") or 9998


def split_url(url: str | None) -> SplitResult:
    """urlsplit() of url, empty for one it cannot read: its ValueError quotes the netloc, password and all."""
    try:
        return urlsplit(url if isinstance(url, str) else "")
    except ValueError:
        return urlsplit("")


def url_port(parts: SplitResult) -> int | None:
    """parts.port, None for one that is not a number: its ValueError quotes what may be a password."""
    try:
        return parts.port
    except ValueError:
        return None


def shown_url(url: str | None) -> str:
    """client.bridge_url as output may show it: ws(s)://host:port, no user, password, path or query.

    Only what is plainly a host, with a port: an address, a dotted name, localhost, or what follows an "@".
    Anything else may be "user:password" or a bare token with the host left out.
    """
    parts = split_url(url)
    host = parts.hostname or ""
    # ":" is an IPv6 address out of its brackets
    plain = "@" in parts.netloc or "." in host or ":" in host or host == "localhost"
    # An unescaped / ? or # in a password ends the netloc early, leaving part of the password as the "address"
    if (parts.scheme not in ("ws", "wss") or not host or not plain or url_port(parts) is None
            or "@" in parts.path + parts.query + parts.fragment):
        return "(not shown)"
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"


def bridge_endpoint(client: dict) -> tuple[str, int, str]:
    """(host, port, fingerprint) of client.bridge_url and client.bridge_fingerprint; ValueError when unsafe.

    wss:// needs the fingerprint: there is no CA, the pin is the only trust
    anchor. A fingerprint with ws:// is refused rather than ignored: that pair
    would send the token in clear to a Bridge this machine knows serves TLS
    (a downgrade). ws:// alone still works in the transition release, with
    one warning per process.
    """
    global _warned_plain  # pylint: disable=global-statement
    if not isinstance(client, dict):
        raise ValueError("client: is not a mapping")
    url = split_url(client.get("bridge_url"))
    port = url_port(url)
    if url.scheme not in ("ws", "wss") or not url.hostname or port is None:
        # The value is left out: a URL can carry a user and password, or a token in its query
        raise ValueError("client.bridge_url must look like wss://<bridge VPN address>:<port> (or, deprecated, "
                         "ws://)")
    raw = client.get("bridge_fingerprint") or ""
    try:
        fingerprint = normalize_fingerprint(raw) if raw else ""
    except ValueError:  # its message quotes the value, which may be a token put under the wrong key
        raise ValueError("client.bridge_fingerprint is not a SHA-256 fingerprint (64 hex digits)") from None
    if url.scheme == "wss" and not fingerprint:
        raise ValueError("client.bridge_url is wss:// but client.bridge_fingerprint is not set: the Bridge's "
                         "certificate is self-signed and the pinned fingerprint is the only way to trust it "
                         "(`ai-connect pin <fingerprint>`)")
    if url.scheme == "ws" and fingerprint:
        raise ValueError("client.bridge_fingerprint pins a TLS Bridge but client.bridge_url is ws://: refusing to "
                         "send the token in clear. Set bridge_url to wss://<host>:<the Bridge's TLS port>")
    if not fingerprint and not _warned_plain:
        _warned_plain = True
        _transport_logger.warning(PLAIN_WS_WARNING)
    return url.hostname, port, fingerprint


def normalize_fingerprint(text: str) -> str:
    import bridge_tls  # pylint: disable=import-outside-toplevel
    return bridge_tls.normalize_fingerprint(text)


MISSING = "missing"


def read_session_token(name: str, directory: Path | None = None) -> tuple[str | None, str]:
    """(token, "") for session-tokens/<name>.token, else (None, why); why is MISSING when there is no file.

    The file must be a regular file (a symbolic link is not followed), and on
    Linux and macOS owned by this user with no group or other permission bit
    (mode 600, or stricter). On Windows only the regular-file part is checked:
    setup writes the file with an ACL of the current user alone
    (vpn/tsadmin.py write_owner_only), and nothing here reads that ACL back.
    """
    path = (directory or SESSION_TOKEN_DIR) / f"{name}.token"
    # O_NONBLOCK: a FIFO put there must not hang the client; a regular file reads as usual
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if os.name == "nt" and path.is_symlink():
            return None, f"{path} is not a regular file"
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, MISSING
    except OSError as err:
        if err.errno == errno.ELOOP:
            return None, f"{path} is not a regular file (a symbolic link)"
        return None, f"{path} could not be read ({err.strerror})"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, f"{path} is not a regular file"
        if os.name != "nt":
            if st.st_uid != os.getuid():
                return None, f"{path} is not owned by this user"
            if st.st_mode & 0o077:
                return None, f"{path} has mode {stat.S_IMODE(st.st_mode):o}, not 600 (owner-only)"
        chunks = []
        while chunk := os.read(fd, 4096):
            chunks.append(chunk)
        token = b"".join(chunks).decode("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None, f"{path} could not be read"
    finally:
        os.close(fd)
    return (token, "") if token else (None, f"{path} is empty")


def recorded_project(name: str, directory: Path | None = None) -> tuple[str | None, str]:
    """(path, "") from session-tokens/<name>.dir, (None, "") when there is none, else (None, why).

    The format: UTF-8 text, one line, the project's absolute resolved path
    (Path(dir).resolve()); one trailing newline is allowed, nothing else.
    """
    path = (directory or SESSION_TOKEN_DIR) / f"{name}.dir"
    try:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            return None, f"{path} is not a regular file"
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, ""
    except (OSError, UnicodeDecodeError):
        return None, f"{path} could not be read"
    recorded = text[:-1] if text.endswith("\n") else text
    recorded = recorded[:-1] if recorded.endswith("\r") else recorded
    if not recorded or "\n" in recorded or not Path(recorded).is_absolute():
        return None, f"{path} does not hold one absolute directory"
    return recorded, ""


def session_token(name: str | None, configured: str = "", directory: Path | None = None) -> str | None:
    """The token of a second peer name on this machine, or None.

    Every session here joins as client.name with client.token, and a live name
    cannot be taken over, so only one is online at a time. A second session
    started with AI_CONNECT_PEER_NAME=<name> needs a token bound to that name:
    `deploy/setup.sh session --name <name>` makes it, owner-only, in
    session-tokens/<name>.token. Without that file the session sends
    client.token, as before, and the Bridge refuses the name.

    The name becomes a file name, so only a plain peer name is looked up, and
    never a name the Bridge reserves. The file is read_session_token()'s.
    """
    if not name or name == configured or not _SESSION_NAME.fullmatch(name) or is_reserved_name(name):
        return None
    return read_session_token(name, directory)[0]


def _fall_back(why: str, configured: str) -> None:
    """The one line per-project mode says when it joins under client.name: stderr, as stdout is the MCP protocol.

    Under, not as: since 0.2.0 the session is then "<client.name>:<project>" (peer_name.py).
    """
    print(f"ai-connect: client.name_mode per-project: {why}; joining under client.name "
          f"'{configured}' with client.token", file=sys.stderr, flush=True)


def per_project_identity(configured: str, environ: Mapping[str, str], cwd: Path,
                         directory: Path | None = None) -> tuple[str, str | None, str]:
    """(name, token, "") for client.name_mode: per-project, or (configured, None, why) to fall back.

    The name is project_peer_name(client.name, the project); the token is that
    name's session-tokens/<name>.token, and a <name>.dir beside it, if there,
    must record this very project.
    """
    project = project_dir(environ, cwd)
    if not configured:
        return configured, None, "it needs client.name"
    name = project_peer_name(configured, project)
    if name is None:
        return configured, None, f"'{project.name}' gives no usable peer name"
    token, why = read_session_token(name, directory)
    if token is None:
        if why == MISSING:
            why = (f"no token for '{name}' in {(directory or SESSION_TOKEN_DIR) / (name + '.token')} "
                   f"(deploy/setup.sh session --project {project})")
        return configured, None, why
    recorded, why = recorded_project(name, directory)
    if why:
        return configured, None, why
    if recorded is not None and os.path.normcase(recorded) != os.path.normcase(str(project)):
        return configured, None, f"'{name}' belongs to {recorded}, not {project}"
    return name, token, ""


def reloaded_token(initial: ClientSettings, current: ClientSettings) -> str | None:
    """The token to try after a refusal, from config.yaml read again (current).

    None when the name, address or pin changed since initial: never send a different
    identity's token to the old address or over the old transport. None too when initial
    was a session-tokens/ file's and that file is gone or unusable now: client.token is
    another identity's, so the one in use is kept. ValueError, without
    the value, for a token that cannot go in a header.
    """
    if (current.name, current.host, current.port, current.fingerprint) != (
        initial.name, initial.host, initial.port, initial.fingerprint
    ):
        return None
    if initial.own_token and not current.own_token:
        return None
    if not isinstance(current.token, str) or not re.fullmatch(r"[!-~]+", current.token):
        raise ValueError("Invalid client token")
    return current.token


def client_settings(config: dict, environ: Mapping[str, str] | None = None, cwd: Path | None = None,
                    name: str | None = None, *, warn_fallback: bool = True) -> ClientSettings:
    """client: {name, name_mode, token, bridge_url, project_dir}; a pre-2.3 bridge: section is read with a warning.

    The token is session_token()'s when AI_CONNECT_PEER_NAME names a second
    peer that has one, else client.token. With client.name_mode: per-project
    and no AI_CONNECT_PEER_NAME, name and token are per_project_identity()'s,
    or client.name and client.token with one line on stderr.

    name: a peer name already chosen, by the session's client (the watcher
    passes the one it recorded): only its token is looked up.
    """
    environ = os.environ if environ is None else environ
    client = config.get("client")
    if not client and config.get("bridge"):
        bridge = config["bridge"]
        _deprecated("bridge.host/port/token", "client.bridge_url/token")
        client = {
            "name": (config.get("peer") or {}).get("name", ""),
            "token": bridge.get("token", ""),
            "bridge_url": f"ws://{bridge.get('host', '')}:{bridge.get('port', '')}",
        }
    client = client or {}
    hostname, port, fingerprint = bridge_endpoint(client)
    if not client.get("token"):
        raise ValueError("client.token is required (installer.py add-peer <name> on the Bridge machine prints one)")
    mode = client.get("name_mode") or ""
    if mode not in ("", PER_PROJECT):
        raise ValueError(f"client.name_mode must be {PER_PROJECT!r} or left out")
    configured = client.get("name") or ""
    chosen, token = configured, None
    if name is not None:
        token = session_token(name, configured)
    elif "AI_CONNECT_PEER_NAME" in environ:
        token = session_token(environ.get("AI_CONNECT_PEER_NAME"), configured)
    elif mode == PER_PROJECT:
        chosen, token, why = per_project_identity(configured, environ, Path.cwd() if cwd is None else cwd)
        if why and warn_fallback:
            _fall_back(why, configured)
    return ClientSettings(
        name=chosen,
        token=token or client["token"],
        host=bridge_target(hostname),
        port=port,
        project_dir=client.get("project_dir") or "",
        fingerprint=fingerprint,
        own_token=bool(token),
    )
