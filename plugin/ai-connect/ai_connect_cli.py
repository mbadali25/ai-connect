"""ai-connect: enrol machines with one-time join codes and bridge-issued tokens.

    ai-connect bridge invite --name N [--expiry 1h] [--allow-long-expiry] [--host H] [--out F]
                                        Bridge machine: a single-use join code for machine N
                                        (at most 24h; 7d with --allow-long-expiry)
    ai-connect join [<code>]            the new machine: redeem the code, write its client config
                                        (omit <code> to be asked, hidden: the command line is kept
                                        in shell history)
    ai-connect join --token-file F --bridge HOST:PORT --name N
                                        the new machine, with a token from `bridge token`
                                        (a pinned machine stays on wss:// with its pin;
                                        --fingerprint replaces it, --unpin drops it)
    ai-connect bridge token --name N [--out F]
                                        Bridge machine: a long-lived token for N, into an owner-only file
    ai-connect bridge revoke --name N   Bridge machine: remove N; the running Bridge drops it within seconds
    ai-connect bridge list              Bridge machine: enrolled peers and the join codes made
    ai-connect bridge tls status        Bridge machine: which credentials were seen on plain ws:// (reads only)
    ai-connect bridge tls require       Bridge machine: close plain ws:// (server.tls.required), if the records
                                        show nobody left on it (--force closes it anyway); restart the Bridge
    ai-connect bridge tls allow-plain   Bridge machine: serve ws:// again; restart the Bridge
    ai-connect pin <fingerprint>        this machine: pin the Bridge's certificate and switch to wss://
    ai-connect unpin [--port N]         this machine: drop the pin and go back to plain ws:// (deprecated),
                                        keeping the token; writes only if the port answers (or --offline).
                                        Refused, as is join --unpin, where server.tls.required is true
    ai-connect status                   this machine's config, token (masked) and whether the Bridge answers
                                        (exit 1 when it does not, or the certificate pin is not met)

Every verb that changes something takes --dry-run: it prints what it would
do (`  would: ...`) and changes nothing, as `deploy` does.

This wraps installer.py (the config template, owner-only writes, add-peer)
and join_codes.py (the code format, the invite store, redemption); it does
not replace them. A token is never printed: output shows its last 4
characters, and the token itself goes into an owner-only file. A join code is
printed once, on purpose, by `bridge invite` (or written owner-only with
--out); it is single use and expires.

The join is plain HTTP in this release: the code's secret goes to the
Bridge, and the new peer's permanent token comes back, unencrypted. So
`bridge invite` warns when the address it puts in the code is not loopback
or Tailscale, and caps a code's life at 24h unless --allow-long-expiry.

Bridge-issued tokens do not expire. `bridge revoke` ends one, and a running
Bridge closes the peer's live connections within a few seconds (it polls
config.yaml, server/auth_reload.py); no restart is needed.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import getpass
import http.client
import ipaddress
import json
import os
import socket
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import yaml

import bridge_tls
import installer
import join_codes
from config_loader import (CONFIG_PATH, UNPIN_REMEDY, auth_refusal, bridge_endpoint, bridge_target, config_refusal, server_settings,
                           configured_digests, peer_refusal, shown_url, split_url, tls_required, url_port, ws_uri)
from peer_name import shows_peer_name

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2
ISSUED_DIR = "issued-tokens"
JOIN_TIMEOUT_SECONDS = 15.0
# Longer than auth_lock's default: a join code is single use, so giving up after redeeming it loses the token
REDEEMED_LOCK_TIMEOUT_SECONDS = 60.0
STATUS_TIMEOUT_SECONDS = 3.0
REACHABLE = "reachable"
PIN_MATCHES = "the certificate matches the pin"


class Failure(Exception):
    def __init__(self, message: str, code: int = EXIT_FAILED):
        super().__init__(message)
        self.code = code


def out(message: str) -> None:
    print(message, flush=True)


def _tsadmin():
    sys.path.append(str(installer.REPO / "vpn"))
    import tsadmin  # pylint: disable=import-error,import-outside-toplevel
    return tsadmin


def write_owner_only(path: Path, text: str) -> None:
    """A secret file readable by its owner only: 0600, on Windows an ACL of the current user alone."""
    tsadmin = _tsadmin()
    try:
        tsadmin.write_owner_only(path, text)
    except tsadmin.Failure as err:
        raise Failure(str(err)) from None


def _config_path(args) -> Path:
    return Path(args.config) if args.config else CONFIG_PATH


def _reason(err: Exception) -> str:
    """An error as output may show it. A YAML error names its place only: PyYAML's message quotes the
    offending line, and config.yaml holds tokens."""
    if isinstance(err, yaml.YAMLError):
        return f"not valid YAML ({join_codes.yaml_error_place(err)})"
    return str(err)


def _load(config_path: Path) -> dict:
    if not config_path.exists():
        raise Failure(f"{config_path} not found: run the installer first (install.sh --server / install.cmd)")
    try:
        return join_codes.read_config(config_path)
    except (OSError, ValueError, yaml.YAMLError) as err:
        raise Failure(f"{config_path} could not be read: {_reason(err)}") from None


def _client_section(config: dict) -> dict:
    """client:, {} for none; Failure for one that is not a mapping."""
    client = config.get("client")
    if client is not None and not isinstance(client, dict):
        raise Failure("client: is not a mapping in config.yaml: fix it and run this again")
    return client or {}


def _check_name(name: str) -> None:
    if not join_codes.PEER_NAME_RE.match(name or ""):
        raise Failure(f"--name '{name}' must be 1-63 letters, digits or hyphens", EXIT_USAGE)


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


# Tailscale's address ranges: its CGNAT IPv4 block and its IPv6 ULA prefix
TAILSCALE_NETS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
# RFC 1918 and IPv6 unique-local: a WireGuard tunnel's or the LAN's, which this cannot tell apart
PRIVATE_NETS = tuple(ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                                           "fc00::/7"))


def join_exposure(host: str) -> str | None:
    """Why a plain-HTTP join to host may cross more than a VPN; None for loopback and Tailscale addresses.

    A private LAN address (RFC 1918, IPv6 ULA) is not exempt: it may be a
    WireGuard tunnel, or the LAN at large, and this cannot tell which. A host
    name is not exempt either (except Tailscale's *.ts.net): where it resolves
    is unknown here, and unknown is not safe.
    """
    if host.lower().rstrip(".").endswith(".ts.net"):
        return None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if host == "localhost":
            return None
        return f"'{host}' is a host name, and whether it resolves to a VPN address cannot be told here"
    if address.is_loopback or any(address in net for net in TAILSCALE_NETS):
        return None
    if any(address in net for net in PRIVATE_NETS):
        return f"{host} is a private address: fine for a WireGuard tunnel, not for the LAN at large"
    return f"{host} is neither loopback nor a Tailscale address (100.64.0.0/10, fd7a:115c:a1e0::/48)"


def _bridge_address(config: dict, host: str | None, port: int | None) -> tuple[str, int]:
    """The address a join code carries: --host/--port, else this Bridge's own client.bridge_url / server: keys."""
    server = config.get("server") or {}
    url = split_url(join_codes.client_in(config).get("bridge_url"))
    if not host:
        # Only with a port: without one a token or "user:password" stands where the host goes
        candidates = [url.hostname if url_port(url) is not None else None, server.get("host")]
        host = next((c for c in candidates if c and not _is_loopback(c) and c not in ("0.0.0.0", "::")), None)
        if host is None:
            raise Failure("this Bridge listens on loopback only, so no other machine can use a code that "
                          "carries it: pass --host <this machine's VPN address>", EXIT_USAGE)
    if not port:
        port = server.get("port")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise Failure("no Bridge port: set server.port in config.yaml or pass --port", EXIT_USAGE)
    if not join_codes.HOST_RE.match(host):
        raise Failure(f"--host '{host}' is not an IP address or host name", EXIT_USAGE)
    return host, port


def _when(seconds: int | None) -> str:
    if not seconds:
        return "-"
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------------------------------------------------------- bridge verbs


def _check_restriction(args, config: dict) -> None:
    """Say what the peer being enrolled will see; Failure when other peers are restricted and it is not."""
    if join_codes.unrestricted_beside_restrictions(config, args.name) and not args.unrestricted:
        raise Failure(f"auth.allow restricts other peers and has no entry for '{args.name}'. Restrict it first "
                      f"(ai-connect bridge allow --name {args.name} --to NAME --before-invite), or pass "
                      "--unrestricted for a machine of your own")
    allow = _allow_in(config)
    if args.name in allow:
        out(f"  '{args.name}' is {_restriction(allow[args.name])}")
    else:
        out(f"  '{args.name}' is UNRESTRICTED: it sees and reaches every peer but the restricted ones that do "
            "not list it. For someone else's machine, stop and run `ai-connect bridge allow` first")


def cmd_bridge_invite(args) -> int:
    _check_name(args.name)
    try:
        expiry = join_codes.parse_expiry(args.expiry)
    except ValueError as err:
        raise Failure(str(err), EXIT_USAGE) from None
    if expiry > join_codes.SAFE_MAX_EXPIRY_SECONDS and not args.allow_long_expiry:
        raise Failure(f"--expiry {args.expiry} is longer than 24h; the join is plain HTTP in this release, so a "
                      "code that lives longer is longer to intercept. Pass --allow-long-expiry to allow up to 7d",
                      EXIT_USAGE)
    config_path = _config_path(args)
    config = _load(config_path)
    settings = _tls_settings(config)
    # A TLS Bridge's code carries its wss:// port and certificate fingerprint; --plain (or TLS off) the old way
    tls = settings.tls_enabled and not args.plain
    if tls:
        # Before "revoke it first" below: nobody should revoke a peer for a code that cannot then be made
        _require_cryptography()
    if args.plain and settings.tls_required:
        raise Failure("--plain: this Bridge has no ws:// listener (server.tls.required), so a plain code could "
                      "not be redeemed", EXIT_USAGE)
    host, port = _bridge_address(config, args.host, args.port or (settings.tls_port if tls else None))
    if args.name in join_codes.peers_in(config):
        raise Failure(f"peer '{args.name}' already exists; revoke it first (ai-connect bridge revoke --name "
                      f"{args.name})")
    if why := join_codes.refusal_with_peer(config, args.name):
        raise Failure(join_codes.not_written(why))
    _check_restriction(args, config)
    out(f"=== ai-connect bridge invite '{args.name}'{' (dry run)' if args.dry_run else ''} ===")
    exposure = join_exposure(host)
    if exposure:
        out(f"  WARNING: the join is plain HTTP in this release: the code's secret goes to {host}:{port}, and "
            f"the permanent token for '{args.name}' comes back, unencrypted. {exposure}. Hand out this code only "
            "where the path to the Bridge is a VPN.")
    if expiry > join_codes.SAFE_MAX_EXPIRY_SECONDS:
        out(f"  WARNING: --allow-long-expiry: this code works for {args.expiry}, longer than the 24h cap. Revoke "
            f"it with `ai-connect bridge revoke --name {args.name}` if it is not used soon.")
    where = f"write it owner-only to {args.out}" if args.out else "show it once"
    transport = "wss://, pinned to this Bridge's certificate" if tls else "plain ws://, deprecated"
    what = f"a single-use join code for '{args.name}' (Bridge {host}:{port}, {transport}, expires in {args.expiry})"
    if args.dry_run:
        out(f"  would: make {what}, keep only its secret's SHA-256 in {join_codes.invites_path(config_path)}, "
            f"and {where}")
        return EXIT_OK
    fingerprint = join_codes.NO_FINGERPRINT
    if tls:
        info, created = _ensure_cert(config_path, settings.tls_validity_days)
        if created:
            out(f"  done: made this Bridge's TLS certificate ({info.cert_path}); RESTART the Bridge so it serves "
                "it, or this code cannot be redeemed")
        fingerprint = bridge_tls.fingerprint_bytes(info.fingerprint)
    else:
        out("  WARNING: a code without a fingerprint: the new machine redeems it and joins over plain ws:// "
            "(deprecated since 0.2.15)")
    try:
        code = join_codes.create_invite(config_path, args.name, expiry, host, port, fingerprint)
    except (ValueError, TimeoutError, OSError, yaml.YAMLError) as err:
        raise Failure(_reason(err)) from None
    out(f"  done: {what}")
    out("  WARNING: until it is used or expires, whoever holds this code can join as "
        f"'{args.name}'. Hand it over a private channel.")
    if args.out:
        write_owner_only(Path(args.out), code + "\n")
        out(f"  written owner-only to {Path(args.out).resolve()}")
        out(f"  On '{args.name}': ai-connect join --code-file <that file>")
    else:
        out("  The code, shown once:")
        print(f"  {code}", flush=True)  # the one deliberate secret on stdout: the admin asked for it
        out(f"  On '{args.name}': ai-connect join, and paste it at the hidden prompt (or --code-file F, or "
            "AI_CONNECT_JOIN_CODE). Not on the command line: shell history and the process list keep it")
    return EXIT_OK


def _issued_path(config_path: Path, name: str) -> Path:
    return config_path.parent / ISSUED_DIR / f"{name}.token"


def cmd_bridge_token(args) -> int:
    _check_name(args.name)
    config_path = _config_path(args)
    config = _load(config_path)
    target = Path(args.out) if args.out else _issued_path(config_path, args.name)
    out(f"=== ai-connect bridge token '{args.name}'{' (dry run)' if args.dry_run else ''} ===")
    if args.name in join_codes.peers_in(config):
        raise Failure(f"peer '{args.name}' already exists; revoke it first to replace its token")
    if why := join_codes.refusal_with_peer(config, args.name):
        raise Failure(join_codes.not_written(why))
    _check_restriction(args, config)
    if args.dry_run:
        out(f"  would: make a long-lived token for '{args.name}' (no expiry; revocable), keep its SHA-256 in "
            f"auth.peers of {config_path}, and write the token owner-only to {target}")
        return EXIT_OK
    with join_codes.auth_lock(config_path.parent):
        try:
            # installer.py's own add-peer: 256 random bits, the SHA-256 into auth.peers
            token = installer._add_peer(args.name, config_path)  # pylint: disable=protected-access
        except SystemExit as err:
            raise Failure(str(err.code)) from None
        try:
            write_owner_only(target, token + "\n")
        except Failure:
            # A token nobody holds must not stay valid
            join_codes.revoke_peer_locked(config_path, args.name)
            raise
        join_codes.cancel_invites(config_path, args.name)
    out(f"  done: token {join_codes.mask(token)} for '{args.name}' written owner-only to {target.resolve()}")
    out("  It does not expire; `ai-connect bridge revoke --name "
        f"{args.name}` ends it. A running Bridge accepts it within seconds.")
    out(f"  Carry that file to '{args.name}' privately, then there: ai-connect join --token-file <file> "
        f"--bridge <this Bridge's address:port> --name {args.name}")
    return EXIT_OK


def _check_reissue(args, config: dict) -> None:
    """Failure, with nothing revoked, when the invite or token meant to follow would refuse the name."""
    if args.name not in join_codes.peers_in(config):
        raise Failure(f"nothing revoked: '{args.name}' is not enrolled, so there is nothing to replace")
    if join_codes.unrestricted_beside_restrictions(config, args.name) and not args.unrestricted:
        raise Failure(f"nothing revoked: auth.allow restricts other peers and has no entry for '{args.name}'. "
                      "Pass --unrestricted for a machine of your own, or restrict it first (ai-connect bridge allow)")


def cmd_bridge_revoke(args) -> int:
    _check_name(args.name)
    config_path = _config_path(args)
    config = _load(config_path)
    known = args.name in join_codes.peers_in(config)
    issued = _issued_path(config_path, args.name)
    out(f"=== ai-connect bridge revoke '{args.name}'{' (dry run)' if args.dry_run else ''} ===")
    if args.dry_run:
        # Checked as the real run checks it: the file as it would be left, without the name
        try:
            join_codes.peers_of(config).pop(args.name, None)
        except ValueError as err:
            raise Failure(str(err)) from None
        if why := config_refusal(config):
            if not known:
                raise Failure(join_codes.not_in_effect(args.name, why, removed=False))
            raise Failure(f"nothing changed (dry run). '{args.name}' would still not be revoked: the Bridge would "
                          f"refuse this config without it ({why}). Until that is fixed it keeps its old auth list, so "
                          "the token still works")
        out(f"  would: remove '{args.name}' from auth.peers of {config_path}" if known
            else f"  already done: '{args.name}' is not in auth.peers")
        out(f"  would: end any pending join code for '{args.name}'")
        if issued.exists():
            out(f"  would: delete {issued}")
        return EXIT_OK
    with join_codes.auth_lock(config_path.parent):
        if args.before_reissue:
            _check_reissue(args, _load(config_path))
        try:
            removed = join_codes.revoke_peer_locked(config_path, args.name)
            ended = join_codes.cancel_invites(config_path, args.name)
            why = config_refusal(join_codes.read_config(config_path))
        except (ValueError, OSError, yaml.YAMLError) as err:
            raise Failure(_reason(err)) from None
    if issued.exists():
        issued.unlink()
        out(f"  done: deleted {issued}")
    if ended:
        out(f"  done: ended {ended} pending join code(s) for '{args.name}'")
    # Before "no such peer": the same revocation run again is still not in effect
    if why:
        raise Failure(join_codes.not_in_effect(args.name, why, removed))
    if not removed:
        if not ended:
            raise Failure(f"no such peer: '{args.name}'")
        return EXIT_OK
    out(f"  done: '{args.name}' removed from auth.peers. A running Bridge closes its connections within "
        "a few seconds; no restart needed")
    return EXIT_OK


def _allow_in(config: dict) -> dict:
    """auth.allow as a listing may read it; {} for a layout it cannot, which config_refusal() reports."""
    auth = config.get("auth")
    allow = auth.get("allow") if isinstance(auth, dict) else None
    return allow if isinstance(allow, dict) else {}


def _restriction(entries: object) -> str:
    if not isinstance(entries, list):
        return "restriction not readable"
    return "restricted to: " + (", ".join(map(str, entries)) or "its own sessions only")


def cmd_bridge_allow(args) -> int:
    _check_name(args.name)
    config_path = _config_path(args)
    _load(config_path)
    out(f"=== ai-connect bridge allow '{args.name}'{' (dry run)' if args.dry_run else ''} ===")
    with _config_lock(args, config_path):
        config = _load(config_path)
        auth = {} if config.get("auth") is None else config["auth"]
        allow = auth.get("allow", {}) if isinstance(auth, dict) else None
        if not isinstance(allow, dict):
            raise Failure("auth: or auth.allow is not a mapping; correct config.yaml by hand")
        allow = dict(allow)
        peers = join_codes.peers_in(config)
        if not args.remove:
            if args.name not in peers and not args.before_invite:
                raise Failure(f"'{args.name}' is not enrolled, so this would restrict nobody yet: check the "
                              "spelling, or pass --before-invite to restrict it before it joins")
            unknown = [entry for entry in args.to or () if entry != "*" and not entry.startswith("User:")
                       and not any(entry == peer or entry.startswith(f"{peer}:") for peer in peers)]
            if unknown:
                raise Failure(f"--to {', '.join(unknown)}: no enrolled peer of that name (see "
                              "`ai-connect bridge list`)")
        if args.remove:
            allow.pop(args.name, None)
        else:
            allow[args.name] = [] if args.none else list(dict.fromkeys(args.to))
        auth = {**auth, "allow": allow}
        if not allow:
            del auth["allow"]
        changed = {**config, "auth": auth}
        if why := config_refusal(changed):
            raise Failure(join_codes.not_written(why))
        what = "unrestricted" if args.remove else _restriction(allow[args.name])
        if args.dry_run:
            out(f"  would: make '{args.name}' {what}")
            return EXIT_OK
        try:
            join_codes.write_config(config_path, changed)
        except OSError as err:
            raise Failure(_reason(err)) from None
    out(f"  done: '{args.name}' is {what}. A running Bridge applies it within a few seconds")
    if args.name not in join_codes.peers_in(config):
        out(f"  WARNING: '{args.name}' is not enrolled. This restricts nothing until a peer of exactly that name "
            "joins: check the spelling")
    return EXIT_OK


def cmd_bridge_list(args) -> int:
    config_path = _config_path(args)
    config = _load(config_path)
    auth = config.get("auth") or {}
    peers = (auth.get("peers") or {}) if isinstance(auth, dict) else {}
    peers = peers if isinstance(peers, dict) else {}
    out(f"Peers enrolled in {config_path}: {len(peers)}")
    why = config_refusal(config)
    # Only from a config the Bridge takes: a refused one may hold anything, a token included
    allow = {} if why else _allow_in(config)
    positions = {name: position for position, name in enumerate(peers, 1)}  # as the file has them
    configured = configured_digests(config)
    for name in sorted(peers, key=str):
        digest, position = peers[name], positions[name]
        note = " (token file in issued-tokens)" if _issued_path(config_path, str(name)).exists() else ""
        # Each entry on its own, so the line that is wrong is marked
        if isinstance(name, str) and isinstance(digest, str):
            bad = peer_refusal(name, digest, position, configured)
        else:
            bad = auth_refusal({"auth": {"peers": {name: digest}}})
        if bad:
            note += f" - REFUSED: {bad}"
        if name in allow:
            note += f" - {_restriction(allow[name])}"
        # A key that could be a token (a mapping written backwards) is not listed
        shown = name if shows_peer_name(name, digest, configured) else f"(entry {position} of auth.peers: name not shown)"
        out(f"  {shown}{note}")
    unenrolled = {name: entries for name, entries in allow.items() if name not in peers}
    if unenrolled:
        out("auth.allow for names that are not enrolled (restricts nothing until they join):")
        for name, entries in unenrolled.items():
            out(f"  {name}: {_restriction(entries)}")
    if why:
        out(f"REFUSED: the Bridge refuses this config, so no listed change is in effect: {why}")
    try:
        invites = join_codes.pending_names(config_path)
    except (ValueError, OSError) as err:
        raise Failure(f"{join_codes.invites_path(config_path)} could not be read: {err}") from None
    out(f"Join codes: {len(invites)}")
    for entry in invites:
        out(f"  {entry['name']}: {entry['state']} (expires {_when(entry['expires'])})")
    return EXIT_FAILED if why else EXIT_OK


# ---------------------------------------------------------------- join


def _read_code(args) -> str:
    if args.code:
        return args.code
    if args.code_file:
        try:
            return Path(args.code_file).read_text(encoding="utf-8")
        except OSError as err:
            raise Failure(f"cannot read the code file {args.code_file}: {err.strerror}", EXIT_USAGE) from None
    if os.environ.get("AI_CONNECT_JOIN_CODE", "").strip():
        return os.environ["AI_CONNECT_JOIN_CODE"]
    if not sys.stdin.isatty():
        raise Failure("no join code: pass it, --code-file F, or AI_CONNECT_JOIN_CODE", EXIT_USAGE)
    return getpass.getpass("  Join code (not shown): ")


def redeem_remote(code: join_codes.JoinCode, timeout: float = JOIN_TIMEOUT_SECONDS) -> str:
    """Ask the Bridge the code names for this machine's token; Failure with the Bridge's reason otherwise.

    A code with a fingerprint is redeemed over TLS with that pin, checked in
    the handshake before the secret is sent; a mismatch fails closed, and
    nothing is ever retried over plain HTTP. A code without one (an older
    Bridge, or `bridge invite --plain`) goes over plain HTTP, with a warning.
    """
    if code.tls:
        connection = http.client.HTTPSConnection(code.host, code.port, timeout=timeout,
                                                 context=bridge_tls.client_context(code.fingerprint_hex))
    else:
        out("  WARNING: this join code carries no certificate fingerprint, so it is redeemed over plain HTTP and "
            "this machine joins over plain ws:// (deprecated since 0.2.15; ask for a new code to get wss://)")
        connection = http.client.HTTPConnection(code.host, code.port, timeout=timeout)
    try:
        connection.request("GET", join_codes.JOIN_PATH, headers={
            join_codes.SECRET_HEADER: code.secret.hex(), join_codes.NAME_HEADER: code.name})
        response = connection.getresponse()
        body = response.read(64 * 1024).decode("utf-8", "replace")
    except bridge_tls.PinMismatch as err:
        # Before the OSError below: a PinMismatch is one, and must not read as "unreachable"
        raise Failure(f"not joined: {err}") from None
    except (OSError, http.client.HTTPException) as err:
        raise Failure(f"could not reach the Bridge at {code.host}:{code.port}: {err} (is the VPN up?)") from None
    finally:
        connection.close()
    if response.status == 403:
        raise Failure(f"the Bridge refused the code: {join_codes.GENERIC_REFUSAL}. Ask for a new one")
    if response.status == 429:
        raise Failure("the Bridge refused: too many failed join attempts from here; wait a minute")
    if response.status != 200:
        raise Failure(f"the Bridge answered {response.status}: {body.strip()[:200]}")
    try:
        answer = json.loads(body)
        token = answer["token"]
        if answer.get("name") != code.name or not isinstance(token, str) or len(token) < 32:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise Failure("the Bridge's answer is not a token for this name") from None
    return token


def _bridge_url(host: str, port: int, tls: bool = False) -> str:
    return ws_uri(host, port, tls)


def _client_config(config_path: Path, force: bool) -> dict:
    """The existing config, or the template: what a join checks before it sends or writes anything.

    Never what it saves: _write_identity reads the file again.
    """
    if not config_path.exists():
        return installer._example()  # pylint: disable=protected-access
    config = _load(config_path)
    token = _client_section(config).get("token")  # before anything is redeemed: it could not be written to
    if token and token != installer._placeholder_token() and not force:  # pylint: disable=protected-access
        raise Failure(f"{config_path} already holds a peer token ({join_codes.mask(token)}): pass --force to "
                      "replace this machine's identity", EXIT_USAGE)
    return config


def _refuse_locked_out_unpin(config: dict, config_path: Path, refused: str) -> None:
    """A Bridge that requires TLS has no ws:// listener: its own peer, taken off wss://, could not connect."""
    if tls_required(config):
        raise Failure(f"{refused}: {config_path} has server.tls.required true, so this Bridge has no ws:// listener "
                      f"and its own peer would be locked out. {UNPIN_REMEDY}")


def _write_identity(config_path: Path, name: str, host: str, port: int, token: str, fingerprint: str = "",
                    lock_timeout: float = join_codes.LOCK_TIMEOUT_SECONDS, unpin: bool = False) -> None:
    """client.name, token, bridge_url and the pin: wss:// with client.bridge_fingerprint, or ws:// without one.

    Only these, into the file as it is now: it may have changed during the network call before (on the Bridge
    machine, redeeming the code adds this peer to this very file).
    """
    with join_codes.auth_lock(config_path.parent, lock_timeout):
        config = _load(config_path) if config_path.exists() else installer._example()  # pylint: disable=protected-access
        if unpin and config_path.exists():
            _refuse_locked_out_unpin(config, config_path, "--unpin was refused")
        client = config["client"] = _client_section(config)  # an empty "client:" key too
        client["name"], client["token"] = name, token
        _set_endpoint(client, host, port, fingerprint)
        installer._save_config(config, config_path)  # pylint: disable=protected-access  # owner-only, atomic


def _set_endpoint(client: dict, host: str, port: int, fingerprint: str) -> None:
    client["bridge_url"] = _bridge_url(host, port, bool(fingerprint))
    if fingerprint:
        client["bridge_fingerprint"] = fingerprint
    else:
        client.pop("bridge_fingerprint", None)


def _parse_bridge(text: str) -> tuple[str, int]:
    url = urlsplit(text if "//" in text else f"//{text}")
    try:
        port = url.port
    except ValueError:
        port = None
    if not url.hostname or not port or not join_codes.HOST_RE.match(url.hostname):
        raise Failure(f"--bridge '{text}' must look like HOST:PORT", EXIT_USAGE)
    return url.hostname, port


def _is_pinned(client: dict) -> bool:
    return bool(client.get("bridge_fingerprint")) or str(client.get("bridge_url") or "").lower().startswith("wss:")


def _kept_pin(args, config_path: Path, config: dict, host: str, port: int | None = None) -> tuple[int, str] | None:
    """(wss:// port, fingerprint) of the pin a join without a new fingerprint keeps; None when there is none.

    A pinned machine never goes back to ws:// unless --unpin says so. A join to
    another Bridge (host, or port when one was typed) and a half-written pin are
    refused, before anything is sent or written.
    """
    if args.unpin or not config_path.exists():
        return None
    client = config.get("client") or {}
    if not _is_pinned(client):
        return None
    remedy = ("pass the new certificate's --fingerprint (with --token-file) or use a join code that carries one, "
              "or pass --unpin for plain ws://")
    try:
        held_host, held_port, fingerprint = bridge_endpoint(client)
    except ValueError as err:
        raise Failure(f"not joined: {config_path} has a certificate pin that cannot be used ({err}); {remedy}",
                      EXIT_USAGE) from None
    if host.lower() != held_host.lower() or port not in (None, held_port):
        target = host if port is None else f"{host}:{port}"
        raise Failure(f"not joined: this machine is pinned to the Bridge at {held_host}:{held_port}, not {target}; "
                      f"{remedy}", EXIT_USAGE)
    return held_port, fingerprint


def _new_machine_refusal(config_path: Path) -> Failure:
    return Failure(f"not joined: {config_path} names no Bridge yet, and a new machine joins over plain ws:// only "
                   "with --plain. Use a join code that carries a fingerprint (`bridge invite` without --plain), "
                   "--fingerprint with --token-file, or pass --plain (deprecated)", EXIT_USAGE)


def _check_transport(args, config_path: Path, config: dict, tls: bool) -> None:
    """Refuse a transport nobody asked for, or one against what this machine holds: before anything is sent, a
    code is redeemed or a token file is read."""
    if tls:
        return
    if args.plain and config_path.exists() and _is_pinned(config.get("client") or {}):
        raise Failure(f"not joined: --plain: {config_path} is pinned to its Bridge's certificate; pass --unpin "
                      "to drop the pin", EXIT_USAGE)
    if not args.plain and (not config_path.exists() or installer.client_is_new(config)):
        raise _new_machine_refusal(config_path)


def cmd_join(args) -> int:
    config_path = _config_path(args)
    if args.unpin and config_path.exists():  # before a code is read or redeemed, or a plan is printed
        _refuse_locked_out_unpin(_load(config_path), config_path, "not joined")
    if args.token_file:
        return _join_with_token(args, config_path)
    if args.offline:
        raise Failure("--offline goes with --token-file: a join code is redeemed at the Bridge", EXIT_USAGE)
    if args.dry_run and not (args.code or args.code_file or os.environ.get("AI_CONNECT_JOIN_CODE")):
        out("=== ai-connect join (dry run) ===")
        out("  would: ask for the join code, redeem it at the Bridge it names for this machine's token, and "
            f"write name, token and bridge_url into {config_path} (owner-only)")
        return EXIT_OK
    try:
        code = join_codes.decode(_read_code(args))
    except join_codes.CodeError as err:
        raise Failure(str(err), EXIT_USAGE) from None
    out(f"=== ai-connect join '{code.name}' to {code.host}:{code.port}{' (dry run)' if args.dry_run else ''} ===")
    if code.expires <= time.time():
        raise Failure(f"this join code expired at {_when(code.expires)}: ask for a new one")
    if args.fingerprint and _fingerprint_arg(args.fingerprint) != code.fingerprint_hex:
        raise Failure("--fingerprint goes with --token-file: a join code carries its own, and this one does not "
                      "match it. For wss:// use a code from `bridge invite` without --plain", EXIT_USAGE)
    if (args.unpin or args.plain) and code.tls:
        raise Failure(f"{'--unpin' if args.unpin else '--plain'}: this join code carries a certificate fingerprint, "
                      "so it joins over wss://. For plain ws:// use a code from `bridge invite --plain`", EXIT_USAGE)
    config = _client_config(config_path, args.force)
    _check_transport(args, config_path, config, code.tls)
    if not code.tls:
        kept = _kept_pin(args, config_path, config, code.host)
        if kept:
            # Redeemed over TLS with the pin this machine holds, at its own wss:// port
            code = dataclasses.replace(code, port=kept[0], fingerprint=bridge_tls.fingerprint_bytes(kept[1]))
            out(f"  this code carries no fingerprint; keeping this machine's certificate pin, at {code.host}:"
                f"{code.port} (--unpin drops it)")
    transport = (f"wss:// pinned to certificate SHA-256 {code.fingerprint_hex}" if code.tls
                 else "plain ws:// (the code carries no fingerprint; deprecated)")
    if not code.tls:
        out("  WARNING: this machine joins over plain ws:// (deprecated since 0.2.15); pin the Bridge afterwards: "
            "`ai-connect pin <fingerprint>`")
    if args.dry_run:
        out(f"  would: redeem the code at {code.host}:{code.port} (single use) for this machine's token, "
            f"over {'TLS with that pin' if code.tls else 'plain HTTP'}")
        out(f"  would: write client.name '{code.name}', the token, bridge_url ({transport}) into {config_path} "
            "(owner-only)")
        return EXIT_OK
    token = redeem_remote(code)  # never under the lock: the Bridge takes it to redeem
    try:
        _write_identity(config_path, code.name, code.host, code.port, token, code.fingerprint_hex,
                        REDEEMED_LOCK_TIMEOUT_SECONDS, unpin=args.unpin)
    except (Exception, SystemExit) as err:  # pylint: disable=broad-exception-caught
        # Whatever stopped the write, the code was redeemed: the peer exists on the Bridge and the token is lost.
        # An unforeseen error is named by type only: its message may quote a value
        known = (OSError, ValueError, yaml.YAMLError, SystemExit, Failure)
        why = _reason(err) if isinstance(err, known) else f"config.yaml could not be written ({type(err).__name__})"
        raise Failure(f"not joined: {why}, and the join code is used up: on the Bridge run `ai-connect "
                      f"bridge revoke --name {code.name}`, then ask for a new code") from None
    if args.code_file:
        Path(args.code_file).unlink(missing_ok=True)
        out(f"  done: used code file {args.code_file} deleted")
    out(f"  done: joined as '{code.name}'; token {join_codes.mask(token)} written owner-only to {config_path}")
    out(f"  transport: {transport}")
    out(f"  Next: register with Claude Code: \"{sys.executable}\" \"{installer.REPO / 'installer.py'}\" claude")
    return EXIT_OK


def _join_with_token(args, config_path: Path) -> int:
    if not (args.bridge and args.name):
        raise Failure("--token-file needs --bridge HOST:PORT and --name N", EXIT_USAGE)
    _check_name(args.name)
    host, port = _parse_bridge(args.bridge)
    fingerprint = _fingerprint_arg(args.fingerprint) if args.fingerprint else ""
    out(f"=== ai-connect join '{args.name}' to {host}:{port} with a token file"
        f"{' (dry run)' if args.dry_run else ''} ===")
    config = _client_config(config_path, args.force)
    _check_transport(args, config_path, config, bool(fingerprint))
    kept = None if fingerprint else _kept_pin(args, config_path, config, host, port)
    if kept:
        fingerprint = kept[1]
        out("  keeping this machine's certificate pin: wss:// (--unpin drops it)")
    elif not fingerprint:
        out("  WARNING: no --fingerprint: this machine joins over plain ws:// (deprecated since 0.2.15). On the "
            "Bridge machine `ai-connect bridge cert show` prints the fingerprint and the wss:// port")
    url = _bridge_url(host, port, bool(fingerprint))
    # Checked before it is written: a new wss:// pin, a kept one, and --unpin taking one off
    checked = bool(fingerprint) or (config_path.exists() and _is_pinned(config.get("client") or {}))
    if args.dry_run:
        out(f"  would: write client.name '{args.name}', the token from {args.token_file} and bridge_url "
            f"{url} into {config_path} (owner-only)"
            + (", if the check there succeeds" if checked and not args.offline else ""))
        return EXIT_OK
    try:
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
    except OSError as err:
        raise Failure(f"cannot read the token file {args.token_file}: {err.strerror}", EXIT_USAGE) from None
    if len(token) < 32 or any(c.isspace() for c in token):
        raise Failure(f"{args.token_file} does not hold one token", EXIT_USAGE)
    if args.offline:
        out(f"  {url}: not checked (--offline)")
    elif checked:
        check = (_pin_check(bridge_target(host), port, fingerprint) if fingerprint
                 else _reachable(bridge_target(host), port))
        if check not in (PIN_MATCHES, REACHABLE):
            raise Failure(f"not joined: {url}: {check}. {config_path} is unchanged. Check --bridge, the fingerprint "
                          "and that the Bridge is running, or pass --offline to write without checking")
        out(f"  {url}: {check}")
    _write_identity(config_path, args.name, host, port, token, fingerprint, unpin=args.unpin)
    out(f"  done: token {join_codes.mask(token)} for '{args.name}' written owner-only to {config_path}")
    out(f"  Delete {args.token_file} once the Bridge accepts this machine (ai-connect status)")
    return EXIT_OK


# ---------------------------------------------------------------- status


def _reachable(host: str, port: int) -> str:
    try:
        with socket.create_connection((host, port), timeout=STATUS_TIMEOUT_SECONDS):
            return REACHABLE
    except OSError as err:
        return f"NOT reachable ({err.strerror or err})"


def cmd_status(args) -> int:
    config_path = _config_path(args)
    out("=== ai-connect status ===")
    if not config_path.exists():
        out(f"  config: missing ({config_path}); join a Bridge with `ai-connect join`")
        return EXIT_FAILED
    config = _load(config_path)
    client = join_codes.client_in(config)
    bad_client = config.get("client") is not None and not isinstance(config.get("client"), dict)
    token = client.get("token") or ""
    placeholder = token == installer._placeholder_token()  # pylint: disable=protected-access
    out(f"  config: {config_path}")
    out(f"  peer name: {client.get('name') or '(not set)'}")
    out(f"  token: {'NOT SET (the example placeholder)' if placeholder or not token else join_codes.mask(token)}")
    url = split_url(client.get("bridge_url"))
    port = url_port(url)
    failed = False  # exit 1: the Bridge does not answer, the pin is not met, or client: cannot be read
    if bad_client:
        failed = True
        out("  bridge: NOT USABLE - client: is not a mapping")
    elif url.hostname and port:
        reach = "not checked (--offline)" if args.offline else _reachable(url.hostname, port)
        failed = not args.offline and reach != REACHABLE
        out(f"  bridge: {shown_url(client.get('bridge_url'))} - {reach}")
        try:
            _host, _port, fingerprint = bridge_endpoint(client)
        except ValueError as err:
            out(f"  transport: NOT USABLE - {err}")
            failed = True
        else:
            if not fingerprint:
                out("  transport: plain ws:// (deprecated since 0.2.15; pin the Bridge: ai-connect pin <fingerprint>)")
            else:
                check = "not checked (--offline)" if args.offline else _pin_check(url.hostname, port, fingerprint)
                failed = failed or (not args.offline and check != PIN_MATCHES)
                out(f"  transport: wss:// pinned to SHA-256 {fingerprint} - {check}")
    elif client.get("bridge_url"):
        failed = True
        out("  bridge: NOT USABLE - client.bridge_url cannot be read as ws://HOST:PORT or wss://HOST:PORT (the "
            "value is not shown)")
    else:
        out("  bridge: client.bridge_url is not set")
    auth = {} if config.get("auth") is None else config["auth"]
    peers = join_codes.peers_in(config)
    unreadable = not isinstance(auth, dict) or not isinstance(auth.get("peers") or {}, dict)
    if peers:
        try:
            pending = sum(1 for entry in join_codes.pending_names(config_path) if entry["state"] == "pending")
        except (ValueError, OSError):
            pending = "unknown (invites.json unreadable)"
        out(f"  this is a Bridge: {len(peers)} peer(s) enrolled, {pending} join code(s) pending")
        if why := config_refusal(config):
            failed = True
            out(f"  config: NOT USABLE - the Bridge refuses this config: {why}")
        try:
            info = bridge_tls.load(config_path.parent)
        except (bridge_tls.TlsError, ImportError) as err:
            out(f"  Bridge certificate: UNUSABLE - {err}")
        else:
            described = "none yet (made at the next Bridge start)" if info is None else _describe(info)
            out(f"  Bridge certificate: {described}")
    # No peers: a server: section or an unreadable auth: still makes it a Bridge's config, or meant as one.
    # A client machine has neither, or the template's server:, which the Bridge takes
    elif (config.get("server") or unreadable) and (why := config_refusal(config)):
        failed = True
        out(f"  config: NOT USABLE - the Bridge refuses this config: {why}")
    return EXIT_FAILED if failed else EXIT_OK


def _pin_check(host: str, port: int, fingerprint: str) -> str:
    """A pinned TLS handshake to host:port, no HTTP sent: whether the certificate there is the pinned one."""
    try:
        with socket.create_connection((host, port), timeout=STATUS_TIMEOUT_SECONDS) as raw:
            with bridge_tls.client_context(fingerprint).wrap_socket(raw, server_hostname=host):
                return PIN_MATCHES
    except bridge_tls.PinMismatch as err:
        return f"MISMATCH: the certificate there has SHA-256 {err.got} (not connecting; re-pin only if it was rotated)"
    except OSError as err:
        return f"not checked: {err.strerror or err}"


def _describe(info: bridge_tls.CertInfo) -> str:
    expired = " - EXPIRED: rotate it" if info.not_after <= datetime.now(timezone.utc) else ""
    return f"SHA-256 {info.fingerprint}, valid until {info.not_after:%Y-%m-%d}{expired}"


# ---------------------------------------------------------------- TLS: the certificate and the pin


def _fingerprint_arg(text: str) -> str:
    try:
        return bridge_tls.normalize_fingerprint(text)
    except ValueError as err:
        raise Failure(str(err), EXIT_USAGE) from None


def _require_cryptography() -> None:
    """Failure, in words, when the package the Bridge's certificate needs cannot be imported."""
    try:
        # pylint: disable=import-outside-toplevel,unused-import  # only the Bridge machine needs it
        from cryptography import x509  # noqa: F401
        from cryptography.hazmat.primitives.asymmetric import ec  # noqa: F401
    except ImportError as err:
        raise Failure(f"the Python package 'cryptography' cannot be imported ({err}), and the Bridge's TLS "
                      f"certificate needs it: install the plugin's requirements.txt for {sys.executable}. "
                      "Nothing was changed") from None


def _ensure_cert(config_path: Path, validity_days: int) -> tuple[bridge_tls.CertInfo, bool]:
    """The Bridge's certificate, made now if there is none; under the auth lock, as the Bridge takes it at start."""
    _require_cryptography()
    try:
        with join_codes.auth_lock(config_path.parent):
            return bridge_tls.ensure(config_path.parent, validity_days)
    except bridge_tls.TlsError as err:
        raise Failure(str(err)) from None


def _tls_settings(config: dict):
    """The settings of a Bridge config the Bridge takes whole: a bad auth: stops the TLS commands and invite too."""
    if why := config_refusal(config):
        raise Failure(f"the Bridge refuses this config.yaml, so nothing was changed: {why}")
    return server_settings(config)


def cmd_bridge_cert_show(args) -> int:
    config_path = _config_path(args)
    settings = _tls_settings(_load(config_path))
    info, created = _ensure_cert(config_path, settings.tls_validity_days)
    out("=== ai-connect bridge cert show ===")
    if created:
        out(f"  done: made a new self-signed certificate (valid {settings.tls_validity_days} days); restart the "
            "Bridge so it serves it")
    out(f"  certificate: {info.cert_path}")
    out(f"  private key: {info.key_path} (owner-only; never copy it off this machine)")
    out(f"  fingerprint (SHA-256): {info.fingerprint}")
    out(f"  valid: {info.not_before:%Y-%m-%d} to {info.not_after:%Y-%m-%d}"
        + (" - EXPIRED: rotate it" if info.not_after <= datetime.now(timezone.utc) else ""))
    if settings.tls_enabled:
        out(f"  wss:// port: {settings.tls_port or '(any free port)'}; plain ws:// port: "
            f"{'closed (server.tls.required)' if settings.tls_required else settings.port}")
    else:
        out("  server.tls.enabled is false: the Bridge does not serve this certificate")
    out("  Join codes carry this fingerprint. A peer joined with a token file pins it with: "
        f"ai-connect pin {info.fingerprint} --port {settings.tls_port}")
    return EXIT_OK


def cmd_bridge_cert_rotate(args) -> int:
    config_path = _config_path(args)
    config = _load(config_path)
    settings = _tls_settings(config)
    validity = args.validity_days or settings.tls_validity_days
    _require_cryptography()
    try:
        old = bridge_tls.load(config_path.parent)
    except bridge_tls.TlsError:
        old = None  # unusable: rotation is exactly what replaces it
    out(f"=== ai-connect bridge cert rotate{' (dry run)' if args.dry_run else ''} ===")
    if args.dry_run:
        out(f"  would: replace {bridge_tls.cert_paths(config_path.parent)[0]} and its key with a new self-signed "
            f"pair valid {validity} days; the fingerprint changes")
        out("  would: end every pending join code (each carries the old fingerprint)")
        out("  then: every peer must re-pin (ai-connect pin <new fingerprint>) or join again; restart the Bridge")
        return EXIT_OK
    try:
        with join_codes.auth_lock(config_path.parent):
            info = bridge_tls.generate(config_path.parent, validity)
            ended = sum(join_codes.cancel_invites(config_path, entry["name"])
                        for entry in join_codes.pending_names(config_path) if entry["state"] == "pending")
            # This machine's own peer follows its own Bridge's new certificate
            config = join_codes.read_config(config_path)
            client = join_codes.client_in(config)
            bad_client = config.get("client") is not None and not isinstance(config.get("client"), dict)
            own = bool(old and client.get("bridge_fingerprint") == old.fingerprint)
            # With no old certificate to compare, a pin here is not known to be this Bridge's: left, and said
            unmatched = old is None and bool(client.get("bridge_fingerprint"))
            if own:
                client["bridge_fingerprint"] = info.fingerprint
                installer._save_config(config, config_path)  # pylint: disable=protected-access
    except (bridge_tls.TlsError, ValueError, OSError) as err:
        raise Failure(str(err)) from None
    out(f"  done: new certificate, SHA-256 {info.fingerprint}, valid until {info.not_after:%Y-%m-%d}")
    if old:
        out(f"  the old fingerprint {old.fingerprint} is no longer this Bridge's")
    if ended:
        out(f"  done: ended {ended} pending join code(s): they carried the old fingerprint")
    if own:
        out("  done: this machine's own client.bridge_fingerprint now pins the new certificate")
    if bad_client:
        out("  NOTE: client: is not a mapping in config.yaml, so this machine's own pin was not read or changed. Fix "
            "it, then pin again with the command below")
    if unmatched:
        out("  NOTE: this machine's client.bridge_fingerprint was left as it was: there was no readable old "
            "certificate, so whether it pinned this Bridge is not known. If it did, pin it again with the command "
            "below")
    out("  NEXT: restart the Bridge so it serves the new certificate. Until each peer re-pins, it FAILS CLOSED "
        "(it refuses the new certificate and never falls back to ws://). On each peer:")
    out(f"    ai-connect pin {info.fingerprint}")
    out("  or make it a new join code (ai-connect bridge invite, after revoking the peer)")
    return EXIT_OK


def _transport_state(row: dict | None) -> str:
    """One credential's record in ADR 0012's words."""
    if row is None:
        return "never seen"
    if row["plain_open"]:
        return "plain, connected"
    if row["last_plain"]:
        later = f" (last connection: wss://, {row['last_seen']})" if row["last_transport"] == "wss" else ""
        return f"plain {row['last_plain']}{later}"
    return "tls only"


def _credential_label(credential: str) -> str:
    named = {"shared": "shared token", "observer:": "observer token", "user:": "user token"}
    return named.get(credential) or f"peer {credential.partition(':')[2]}"


def cmd_bridge_tls_status(args) -> int:
    """What this Bridge listens on, and which credentials were seen on plain ws://. Reads only."""
    # pylint: disable=import-outside-toplevel  # only the Bridge machine needs the server package
    from server.auth_reload import roles_from
    from server.message_store import DEFAULT_DB_PATH
    from server.transport_record import gap, gap_path, read, record_path

    config_path = _config_path(args)
    settings = _tls_settings(_load(config_path))
    try:
        credentials = roles_from(settings).credentials()
    except ValueError as err:
        raise Failure(f"auth: in {config_path}: {err}") from None
    db_path = Path(args.db or DEFAULT_DB_PATH).expanduser()
    out("=== ai-connect bridge tls status ===")
    if not settings.tls_enabled:
        out(f"  configured: plain ws:// only, port {settings.port} (server.tls.enabled is false). Peers cannot pin. "
            "To move: set server.tls.enabled: true, restart the Bridge (the certificate is made then), then pin "
            "each peer")
    elif settings.tls_required:
        out(f"  configured: wss:// only, port {settings.tls_port} (server.tls.required)")
    else:
        out(f"  configured: wss:// port {settings.tls_port} and plain ws:// port {settings.port}")
    try:
        record = read(db_path)
    except (OSError, sqlite3.Error) as err:
        raise Failure(f"{record_path(db_path)} could not be read: {err}") from None
    lost = gap(db_path)
    if lost:
        out(f"  INCOMPLETE: a write to these records was lost (last at {lost}). ws:// use before then may be "
            f"missing: do not close ws:// on this list alone. After every credential has connected again, delete "
            f"{gap_path(db_path)}")
    if record is None:
        out(f"  no transport records in {record_path(db_path)}: the Bridge has not started since it began keeping them "
            "(restart it)")
        return EXIT_OK
    since, rows, started = record
    out(f"  recorded since {since} in {record_path(db_path)}")
    for credential in sorted(credentials):
        row = rows.get(credential)
        old = " - not seen since the Bridge last started" if row and started and not row["this_run"] else ""
        out(f"    {_credential_label(credential)}: {_transport_state(row)}{old}")
    if not credentials:
        out("    no peer or role token is configured")
    out("  Holders of the shared token cannot be told apart, nor can several machines using the observer or the "
        "user token: one of them on wss:// says nothing about the others.")
    out("  Connections open are as the Bridge last wrote them; nothing is recorded while an older Bridge runs.")
    return EXIT_OK


def _set_tls_required(config_path: Path, config: dict, required: bool, dry_run: bool) -> None:
    """Write server.tls.required, atomically, after checking the Bridge would still start with it."""
    server = dict(config.get("server") or {})
    server["tls"] = {**(server.get("tls") or {}), "required": required}
    config["server"] = server
    value = str(required).lower()
    # The callers have checked the file as it is, so this is about the change and says so
    if why := config_refusal(config):
        raise Failure(f"not changed: with server.tls.required: {value} the Bridge would refuse config.yaml: {why}")
    if dry_run:
        out(f"  would: set server.tls.required: {value} in {config_path}")
        return
    installer._save_config(config, config_path)  # pylint: disable=protected-access  # owner-only, atomic
    out(f"  done: server.tls.required: {value} in {config_path}")


def _config_lock(args, config_path: Path):
    """The lock every config.yaml writer takes; none for a dry run, which creates nothing."""
    return contextlib.nullcontext() if args.dry_run else join_codes.auth_lock(config_path.parent)


def _pending_plain_codes(config_path: Path) -> tuple[list[str], list[tuple[str, str]]]:
    """(names with a pending code that is or may be plain, the reasons not to close ws:// for them)."""
    try:
        pending = [entry for entry in join_codes.pending_names(config_path)
                   if entry["state"] == "pending" and entry["plain"] is not False]
    except (ValueError, OSError, TypeError) as err:
        return [], [("", f"{join_codes.invites_path(config_path)} could not be read, so pending join codes are "
                         f"not known: {err}")]
    reasons = []
    for entry in pending:
        kind = ("is plain (--plain or TLS off)" if entry["plain"]
                else "was made by an older version, which did not note whether it is plain")
        reasons.append(("", f"the pending join code for '{entry['name']}' {kind}: a plain code cannot be redeemed "
                            f"once ws:// is closed. Let it be used or expire ({_when(entry['expires'])}), or end it "
                            f"with `ai-connect bridge revoke --name {entry['name']}`"))
    return [str(entry["name"]) for entry in pending], reasons


def cmd_bridge_tls_require(args) -> int:
    """Close plain ws:// on this Bridge, only when the transport records show nobody left on it."""
    # pylint: disable=import-outside-toplevel  # only the Bridge machine needs the server package
    from server.auth_reload import roles_from
    from server.message_store import DEFAULT_DB_PATH
    from server.transport_record import blockers, gap, gap_path, read, record_path, running

    config_path = _config_path(args)
    _load(config_path)
    db_path = Path(args.db or DEFAULT_DB_PATH).expanduser()
    out(f"=== ai-connect bridge tls require{' (dry run)' if args.dry_run else ''} ===")
    with _config_lock(args, config_path):
        config = _load(config_path)
        settings = _tls_settings(config)
        if not settings.tls_enabled:
            raise Failure("not closed: server.tls.enabled is false, so this Bridge has no wss:// listener and no "
                          "peer can pin. Set it to true, restart the Bridge, pin each peer, then run this again "
                          "(--force does not override this)")
        if settings.tls_required:
            out("  already done: server.tls.required is true (a Bridge started before that needs a restart)")
            return EXIT_OK
        try:
            credentials = roles_from(settings).credentials()
        except ValueError as err:
            raise Failure(f"auth: in {config_path}: {err}") from None
        unreadable = []
        # The Bridge first, then its records: a Bridge that starts between the two has emptied "this run" by the
        # time they are read, so the last run's rows do not pass on the new run's lock
        try:
            up = running(db_path)
        except OSError as err:
            up = False
            unreadable.append(("", f"whether the Bridge is running could not be told: {err}"))
        else:
            if not up:
                unreadable.append(("", f"no Bridge of this version is running on {db_path}: its records are as old as "
                                       "its last run. Start or restart it, let the peers connect, then run this again "
                                       "(--db F if it uses another message store)"))
        try:
            record = read(db_path)
        except (OSError, sqlite3.Error) as err:
            record = None
            unreadable.append(("", f"{record_path(db_path)} could not be read: {err}"))
        plain_codes = _pending_plain_codes(config_path)
        unreadable.extend(plain_codes[1])
        lost = gap(db_path)
        found = unreadable + blockers(credentials, record, lost, datetime.now(timezone.utc))
        for credential, reason in found:
            out(f"  {_credential_label(credential) + ': ' if credential else ''}{reason}")
        if lost:
            out(f"  after every credential has connected again, delete {gap_path(db_path)}")
        if found and not args.force:
            raise Failure("not closed: the reasons are listed above. Nothing was changed. `bridge tls status` shows "
                          "the records; --force closes ws:// all the same")
        if found:
            if plain_codes[0]:
                out("  --force: these pending join codes can no longer be redeemed if they are plain: "
                    + ", ".join(plain_codes[0]))
            named = ", ".join(_credential_label(c) for c, _reason_ in found if c)
            out("  --force: closing ws:// anyway. Cut off after the restart if still on ws://: "
                + (f"{named}" if named else "none named above")
                + ("" if record and up and not lost else ", and any machine the missing records do not show"))
        _set_tls_required(config_path, config, True, args.dry_run)
    out(f"  NEXT: restart the Bridge; until then ws:// is still served. Then check each peer (ai-connect status) and "
        f"close port {settings.port} in the firewall by hand (the installer and deploy still open it). To undo: "
        "ai-connect bridge tls allow-plain")
    return EXIT_OK


def cmd_bridge_tls_allow_plain(args) -> int:
    """Serve plain ws:// again: server.tls.required false."""
    config_path = _config_path(args)
    _load(config_path)
    out(f"=== ai-connect bridge tls allow-plain{' (dry run)' if args.dry_run else ''} ===")
    with _config_lock(args, config_path):
        config = _load(config_path)
        settings = _tls_settings(config)
        if not settings.tls_required:
            out("  already done: server.tls.required is not set (a Bridge started while it was needs a restart)")
            return EXIT_OK
        _set_tls_required(config_path, config, False, args.dry_run)
    out(f"  NEXT: restart the Bridge; it then serves plain ws:// on port {settings.port} again (reopen it in the "
        "firewall and the tailnet policy if you closed it). Pinned peers stay on wss://")
    return EXIT_OK


def cmd_pin(args) -> int:
    """Pin this machine's peer to the Bridge's certificate: wss:// with client.bridge_fingerprint."""
    config_path = _config_path(args)
    fingerprint = _fingerprint_arg(args.fingerprint)
    config = _load(config_path)
    client = _client_section(config)
    url = split_url(client.get("bridge_url"))
    port = url_port(url)
    if not url.hostname or not port:
        state = "cannot be read (the value is not shown)" if client.get("bridge_url") else "is not set"
        raise Failure(f"client.bridge_url {state}: join a Bridge first (ai-connect join)")
    host = args.host or url.hostname
    if args.port:
        new_port = args.port
    elif url.scheme == "wss":
        new_port = port
    else:
        # The Bridge's default: server.tls.port = server.port + 1
        new_port = port + 1
    new_url = _bridge_url(host, new_port, True)
    out(f"=== ai-connect pin{' (dry run)' if args.dry_run else ''} ===")
    if args.dry_run:
        out(f"  would: set client.bridge_url to {new_url} and client.bridge_fingerprint to {fingerprint} in "
            f"{config_path}" + ("" if args.offline else ", if the certificate check there succeeds"))
        return EXIT_OK
    if args.offline:
        out(f"  {new_url}: not checked (--offline)")
    else:
        # Only a match writes: an unchecked wss:// that nothing serves would strand this machine (CLDDEV-303)
        check = _pin_check(bridge_target(host), new_port, fingerprint)
        if check.startswith("MISMATCH"):
            raise Failure(f"not pinned: {new_url}: {check}")
        if check != PIN_MATCHES:
            raise Failure(f"not pinned: {new_url}: {check}. {config_path} is unchanged. Check the address and "
                          "--port and that the Bridge is running, or pass --offline to write without checking")
        out(f"  {new_url}: {check}")
    # Read again under the lock: the certificate check above takes a while
    with join_codes.auth_lock(config_path.parent):
        config = _load(config_path)
        client = _client_section(config)
        _set_endpoint(client, host, new_port, fingerprint)
        config["client"] = client
        installer._save_config(config, config_path)  # pylint: disable=protected-access
    out(f"  done: client.bridge_url {new_url}, pinned to SHA-256 {fingerprint}")
    out("  Restart the Claude Code sessions on this machine so their AI-Connect clients reconnect over wss://")
    return EXIT_OK


def cmd_unpin(args) -> int:
    """Put this machine's peer back on plain ws://: the rollback of `pin`, keeping the token and name."""
    config_path = _config_path(args)
    config = _load(config_path)
    client = _client_section(config)
    held = (client.get("bridge_url"), client.get("bridge_fingerprint"))
    url = split_url(held[0])
    port = url_port(url)
    if url.scheme not in ("ws", "wss") or not url.hostname or not port:
        state = "cannot be read (the value is not shown)" if held[0] else "is not set"
        raise Failure(f"client.bridge_url {state}: join a Bridge first (ai-connect join)")
    if not _is_pinned(client):
        raise Failure(f"not changed: this machine is already on plain ws:// and holds no pin ({config_path})")
    # Before the port check and --offline: an answering port is no proof, `tls require` may await a restart
    _refuse_locked_out_unpin(config, config_path, "not unpinned")
    # The Bridge's default: server.tls.port = server.port + 1. A ws:// URL (half a pin) is at the plain port now
    new_port = args.port if args.port is not None else port - 1 if url.scheme == "wss" else port
    if not 1 <= new_port <= 65535:
        raise Failure(f"no ws:// port {new_port}: pass --port with the Bridge's server.port (1-65535)", EXIT_USAGE)
    if url.scheme == "wss" and new_port == port:
        raise Failure(f"--port {new_port} is this machine's wss:// port: the token would go to the TLS listener "
                      "in clear. Pass the Bridge's server.port", EXIT_USAGE)
    host = url.hostname
    new_url = _bridge_url(host, new_port)
    out(f"=== ai-connect unpin{' (dry run)' if args.dry_run else ''} ===")
    out("  WARNING: plain ws:// is deprecated: the token and every message are not encrypted by AI-Connect")
    if args.dry_run:
        out(f"  would: set client.bridge_url to {new_url} and remove client.bridge_fingerprint in {config_path}"
            + ("" if args.offline else ", if the port there answers"))
        return EXIT_OK
    if args.offline:
        out(f"  {new_url}: not checked (--offline)")
    else:
        check = _reachable(bridge_target(host), new_port)
        if check != REACHABLE:
            raise Failure(f"not unpinned: {new_url}: {check}. {config_path} is unchanged. A Bridge that closed "
                          "ws:// needs `ai-connect bridge tls allow-plain` and a restart first; else check --port "
                          "and that the Bridge is running, or pass --offline to write without checking")
        out(f"  {new_url}: {check}")
    # Read again under the lock: a pin or join made during the check is not undone
    with join_codes.auth_lock(config_path.parent):
        config = _load(config_path)
        _refuse_locked_out_unpin(config, config_path, "not unpinned")  # `tls require` during the check
        client = _client_section(config)
        if (client.get("bridge_url"), client.get("bridge_fingerprint")) != held:
            raise Failure(f"not unpinned: client.bridge_url or the pin in {config_path} changed during the check; "
                          "nothing was written. Run this again")
        _set_endpoint(client, host, new_port, "")
        config["client"] = client
        installer._save_config(config, config_path)  # pylint: disable=protected-access
    out(f"  done: client.bridge_url {new_url}, the certificate pin removed; the token is unchanged")
    out("  Restart the Claude Code sessions on this machine so their AI-Connect clients reconnect over ws://")
    return EXIT_OK


# ---------------------------------------------------------------- entry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-connect", description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--config", help=f"config.yaml to use (default {CONFIG_PATH})")
    verbs = parser.add_subparsers(dest="verb", required=True)

    bridge = verbs.add_parser("bridge", help="on the Bridge machine: invite, token, revoke, list")
    bridge_verbs = bridge.add_subparsers(dest="bridge_verb", required=True)
    invite = bridge_verbs.add_parser(
        "invite", help="a single-use join code for one new machine",
        description="A single-use join code for one new machine. Exposure in this release: the join is plain "
                    "HTTP. The new machine sends the code's secret to the Bridge (header X-AI-Connect-Join) and "
                    "the Bridge answers with that machine's permanent peer token, both unencrypted, so whoever "
                    "can watch the path between them can take the token. Put a VPN address in the code: this "
                    "warns when the address is not loopback or Tailscale (100.64.0.0/10, fd7a:115c:a1e0::/48, "
                    "*.ts.net), a private LAN address included. TLS with a pinned certificate follows.")
    invite.add_argument("--name", required=True, help="the new machine's peer name")
    invite.add_argument("--expiry", default="1h",
                        help="how long the code works: 1h (default), 30m, 2h; at most 24h, or 7d with "
                             "--allow-long-expiry")
    invite.add_argument("--allow-long-expiry", action="store_true",
                        help="allow an --expiry past 24h (up to 7d), with a warning")
    invite.add_argument("--host", help="the Bridge address the code carries (default: from config.yaml)")
    invite.add_argument("--port", type=int, help="the Bridge port the code carries (default: server.port)")
    invite.add_argument("--out", help="write the code owner-only to this file instead of showing it")
    invite.set_defaults(func=cmd_bridge_invite)
    token = bridge_verbs.add_parser("token", help="a long-lived token for a peer, into an owner-only file")
    token.add_argument("--name", required=True, help="the peer's name")
    token.add_argument("--out", help=f"the token file (default: <config dir>/{ISSUED_DIR}/<name>.token)")
    token.set_defaults(func=cmd_bridge_token)
    revoke = bridge_verbs.add_parser("revoke", help="remove a peer; a running Bridge drops it within seconds")
    revoke.add_argument("--name", required=True, help="the peer's name")
    revoke.add_argument("--before-reissue", action="store_true",
                        help="revoke only if a new code or token could then be made for this name")
    revoke.add_argument("--unrestricted", action="store_true", help="with --before-reissue: the reissue will have it")
    revoke.set_defaults(func=cmd_bridge_revoke)
    listing = bridge_verbs.add_parser("list", help="enrolled peers and the join codes made")
    listing.set_defaults(func=cmd_bridge_list, dry_run=False)
    allow = bridge_verbs.add_parser(
        "allow", help="restrict a peer to the names you list (auth.allow)",
        description="Restrict a peer: it sees and reaches only the names listed, and only they reach it. Set it "
                    "before inviting someone who is not you.")
    allow.add_argument("--name", required=True, help="the peer to restrict")
    allow.add_argument("--before-invite", action="store_true", help="--name is not enrolled yet")
    choice = allow.add_mutually_exclusive_group(required=True)
    choice.add_argument("--to", action="append", help="a machine, session or User:<name> it may talk to; repeat")
    choice.add_argument("--none", action="store_true", help="it may talk to its own sessions only")
    choice.add_argument("--remove", action="store_true", help="lift the restriction: it sees everyone")
    allow.set_defaults(func=cmd_bridge_allow)
    cert = bridge_verbs.add_parser("cert", help="the Bridge's TLS certificate: show its fingerprint, or rotate it")
    cert_verbs = cert.add_subparsers(dest="cert_verb", required=True)
    cert_show = cert_verbs.add_parser("show", help="path, SHA-256 fingerprint and validity (made if missing)")
    cert_show.set_defaults(func=cmd_bridge_cert_show, dry_run=False)
    rotate = cert_verbs.add_parser("rotate", help="a new key and certificate: every peer must re-pin")
    rotate.add_argument("--validity-days", type=int, help="days the new certificate is valid (default "
                        "server.tls.validity_days, 730)")
    rotate.set_defaults(func=cmd_bridge_cert_rotate)
    tls = bridge_verbs.add_parser("tls", help="who still uses plain ws://, and close it")
    tls_verbs = tls.add_subparsers(dest="tls_verb", required=True)
    tls_status = tls_verbs.add_parser("status", help="per credential: tls only, plain, or never seen (reads only)")
    tls_status.add_argument("--db", help="the Bridge's message store (default ~/.config/ai-connect/messages.db)")
    tls_status.set_defaults(func=cmd_bridge_tls_status, dry_run=False)
    require = tls_verbs.add_parser("require", help="close plain ws:// (server.tls.required), when the records allow")
    require.add_argument("--db", help="the Bridge's message store (default ~/.config/ai-connect/messages.db)")
    require.add_argument("--force", action="store_true", help="close it although the records do not allow it")
    require.set_defaults(func=cmd_bridge_tls_require)
    allow_plain = tls_verbs.add_parser("allow-plain", help="serve plain ws:// again")
    allow_plain.set_defaults(func=cmd_bridge_tls_allow_plain)
    invite.add_argument("--plain", action="store_true", help="a code without the certificate fingerprint, redeemed "
                        "over plain ws:// (deprecated; only for a machine still on ai-connect 0.2.6 to 0.2.8)")

    pin = verbs.add_parser("pin", help="this machine: pin the Bridge's certificate and switch to wss://")
    pin.add_argument("fingerprint", help="the SHA-256 that `ai-connect bridge cert show` prints on the Bridge")
    pin.add_argument("--port", type=int, help="the Bridge's wss:// port (default: the current one for wss://, "
                     "else the ws:// port + 1, the Bridge's default)")
    pin.add_argument("--host", help="the Bridge's address (default: the one in client.bridge_url)")
    pin.add_argument("--offline", action="store_true", help="write without checking the certificate at the Bridge "
                     "(otherwise nothing is written unless the check succeeds)")
    pin.set_defaults(func=cmd_pin)

    unpin = verbs.add_parser("unpin", help="this machine: drop the pin, back to plain ws:// (deprecated)")
    unpin.add_argument("--port", type=int, help="the Bridge's ws:// port (default: the wss:// port - 1, the "
                       "Bridge's default)")
    unpin.add_argument("--offline", action="store_true", help="write without checking that the port answers "
                       "(otherwise nothing is written unless it does)")
    unpin.set_defaults(func=cmd_unpin)

    join = verbs.add_parser("join", help="this machine: redeem a join code (or a token file) and write its config")
    join.add_argument("code", nargs="?",
                      help="the join code. The weakest form: shell history and the process list keep it. Prefer "
                           "omitting it (asked for, hidden), --code-file or AI_CONNECT_JOIN_CODE")
    join.add_argument("--code-file", help="read the code from this file (deleted once used)")
    join.add_argument("--token-file", help="use a token from `bridge token` instead of a code")
    join.add_argument("--bridge", help="with --token-file: the Bridge's HOST:PORT")
    join.add_argument("--name", help="with --token-file: this machine's peer name")
    pin_choice = join.add_mutually_exclusive_group()
    pin_choice.add_argument("--fingerprint", help="with --token-file: the Bridge certificate's SHA-256 (`bridge cert "
                            "show`); --bridge is then its wss:// port. Without it a pinned machine keeps its pin "
                            "(same Bridge only), an unpinned one stays on plain ws://, and a new one needs --plain")
    pin_choice.add_argument("--unpin", action="store_true",
                            help="drop this machine's certificate pin: plain ws://, deprecated")
    pin_choice.add_argument("--plain", action="store_true",
                            help="join over plain ws://, deprecated: needed on a new machine for a code from `bridge "
                                 "invite --plain` or a --token-file without --fingerprint")
    join.add_argument("--force", action="store_true", help="replace a peer token this machine already has")
    join.add_argument("--offline", action="store_true", help="with --token-file: write without checking at the Bridge "
                      "(otherwise a pinned join, or --unpin, writes only if the check succeeds)")
    join.set_defaults(func=cmd_join)

    status = verbs.add_parser("status", help="this machine's config, token (masked) and the Bridge's reachability")
    status.add_argument("--offline", action="store_true", help="do not try to reach the Bridge")
    status.set_defaults(func=cmd_status, dry_run=False)

    for verb in (invite, token):
        verb.add_argument("--unrestricted", action="store_true",
                          help="enrol without an auth.allow entry although other peers are restricted")
    for verb in (invite, token, revoke, allow, join, rotate, pin, unpin, require, allow_plain):
        verb.add_argument("--dry-run", action="store_true", help="print what would change, change nothing")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Failure as err:
        print(f"ai-connect: {err}", file=sys.stderr, flush=True)
        return err.code
    except (TimeoutError, join_codes.LockError) as err:
        print(f"ai-connect: {err}", file=sys.stderr, flush=True)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
