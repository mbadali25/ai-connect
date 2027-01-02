"""deploy.py's hands inside the venv: config.yaml through installer.py's own functions.

Run with the venv's Python (installer.py needs PyYAML, verify needs websockets).
Prints one JSON object on its last stdout line and never a secret: the peer
token comes in through AI_CONNECT_PEER_TOKEN, a new peer's token goes straight
to an owner-only file.

  config_tool.py inspect
  config_tool.py bridge --host IP --port N --name NAME [--unpin]
                                                               (also makes the TLS certificate; a new config's own
                                                               peer is on wss://, pinned, unless server.tls.enabled
                                                               is false; an existing one keeps its pin or ws://)
  config_tool.py bridge-check --port N                         (would `bridge` be refused for this port; changes
                                                               nothing)
  config_tool.py add-peer NAME --out FILE
  config_tool.py enrol NAME --sha256 HEX                       (the peer made its own token; only the hash is here)
  config_tool.py revoke NAME                                   (take the peer out of auth.peers)
  config_tool.py client --name NAME --bridge HOST --port N [--fingerprint SHA256 | --unpin | --plain]
                                                               (token in AI_CONNECT_PEER_TOKEN; with the
                                                               fingerprint wss:// pinned to it, without one the
                                                               pin it has, else ws://; --unpin: ws://)
  config_tool.py verify                                        (client.bridge_url, pinned when it is wss://)
  config_tool.py check --bridge HOST --port N [--fingerprint SHA256]
                                                               (the same, for an endpoint not written yet: token in
                                                               AI_CONNECT_PEER_TOKEN, nothing is changed)
  config_tool.py smoke --bridge HOST --port N --name NAME [--fingerprint SHA256]
                                                               (token in AI_CONNECT_PEER_TOKEN, else client.token;
                                                               no --fingerprint: client's pin, if it has one)
"""
import argparse
import asyncio
import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import sys
from http import HTTPStatus
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bridge_tls  # noqa: E402  pylint: disable=wrong-import-position,import-error
import installer  # noqa: E402  pylint: disable=wrong-import-position,import-error
import join_codes  # noqa: E402  pylint: disable=wrong-import-position,import-error
import peer_name  # noqa: E402  pylint: disable=wrong-import-position,import-error
sys.path.append(str(Path(__file__).resolve().parent.parent / "vpn"))
import tsadmin  # noqa: E402  pylint: disable=wrong-import-position,import-error
from config_loader import CONFIG_PATH, UNPIN_REMEDY, _tls_settings, bridge_endpoint, config_refusal, configured_digests, connect_options, read_yaml, shown_url, split_url, tls_required, url_port  # noqa: E402  pylint: disable=wrong-import-position,import-error

# client/ goes last: its server.py must not shadow the plugin's server package
sys.path.append(str(Path(__file__).resolve().parent.parent / "client"))
import untrusted  # noqa: E402  pylint: disable=wrong-import-position,import-error

_DIGEST = re.compile(r"[0-9a-f]{64}")
SMOKE_WAIT = float(os.environ.get("AI_CONNECT_DEPLOY_SMOKE_WAIT") or 10)


def emit(payload: dict) -> None:
    # Redacted as a whole: a detail may quote what a Bridge answered, and a Bridge can echo the token
    print(tsadmin.redact(json.dumps(payload)))


def load() -> dict:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            config = read_yaml(f) or {}
    except yaml.YAMLError as err:
        # Never the parser's own message: it quotes the file, and the file holds tokens
        mark = getattr(err, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        raise SystemExit(f"{CONFIG_PATH} is not valid YAML{where}") from None
    except ValueError as err:
        raise SystemExit(f"{CONFIG_PATH}: {err}") from None
    if not isinstance(config, dict):
        raise SystemExit(f"{CONFIG_PATH} is not a YAML mapping")
    return config


def client_section(config: dict) -> dict:
    """client: of config.yaml, {} for none; SystemExit for one that is not a mapping."""
    client = config.get("client")
    if client is not None and not isinstance(client, dict):
        raise SystemExit(f"{CONFIG_PATH}: client: is not a mapping; fix it and run this again")
    return client or {}


def quietly(fn, *args, **kwargs):
    """Call an installer.py function with its stdout swallowed: some of them print a token."""
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*args, **kwargs)


def answers(mapping: dict):
    """Stand-in for installer._ask: answer by question, and refuse one deploy does not know."""
    def ask(question: str, default: str | None = None) -> str:  # pylint: disable=unused-argument
        for needle, value in mapping.items():
            if needle in question:
                return value
        raise SystemExit(f"installer.py asked an unexpected question: {question!r}")
    return ask


def _tls_port(server: dict) -> int | None:
    """The port the Bridge serves wss:// on, 0 with server.tls.enabled false; None when the values cannot be read."""
    try:
        tls = _tls_settings(server, int(server.get("port") or 9999))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None
    return tls["tls_port"] if tls["tls_enabled"] else 0


def _tls_required(server: dict) -> bool | None:
    """server.tls.required, the Bridge's own reading of it; None when server.tls cannot be read."""
    try:
        return _tls_settings(server, int(server.get("port") or 9999))["tls_required"]
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _compared(stored) -> str:
    """The pin as it is compared with one given: `AB:CD:..` and `abcd..` are the same certificate. One that is
    no SHA-256 is returned as it is, for the refusal that follows."""
    try:
        return bridge_tls.normalize_fingerprint(stored) if stored else ""
    except (ValueError, TypeError, AttributeError):
        return str(stored)


def cmd_inspect(_args) -> dict:
    if not CONFIG_PATH.exists():
        return {"exists": False}
    config = load()
    server, client = config.get("server") or {}, client_section(config)
    peers = join_codes.peers_in(config)
    auth = {} if config.get("auth") is None else config["auth"]
    # An auth: that cannot be read may hold peers: hiding its refusal would pass a Bridge that does not start, and
    # peers: [] here means "not known", so deploy.py takes no step on it
    unreadable = not isinstance(auth, dict) or not isinstance(auth.get("peers") or {}, dict)
    serves = bool(server or peers or unreadable)  # any of these: meant to be a Bridge's config
    server = server if isinstance(server, dict) else {}  # auth_refusal below says so
    token = client.get("token") or ""
    client_new = installer.client_is_new(config)
    try:  # public, as every join code carries it; a certificate that cannot be read does not fail `inspect`
        info = bridge_tls.load(CONFIG_PATH.parent)
        cert_fingerprint = info.fingerprint if info else ""
    except Exception:  # pylint: disable=broad-exception-caught
        cert_fingerprint = ""
    # A mistyped digest under a role is left out of role_sha256, so the reader of these facts cannot tell that
    # a peer's key is that digest's token: it is told here which keys not to quote
    digests = configured_digests(config)
    dropped = {d for d in digests if not _DIGEST.fullmatch(d)}
    unshown = [str(name) for name, digest in peers.items()
               if dropped and not peer_name.shows_peer_name(name, digest, dropped)]
    return {"client_new": client_new, "legacy_bridge": installer.is_legacy_client(config), "cert_fingerprint": cert_fingerprint, "exists": True, "serves": serves, "auth_unreadable": unreadable, "host": server.get("host"), "port": server.get("port"), "tls_port": _tls_port(server), "tls_required": _tls_required(server), "ws_closed": tls_required(config),
            "name": client.get("name"), "name_mode": client.get("name_mode"), "bridge_url": client.get("bridge_url"),
            # What output prints; bridge_url itself is for comparing
            "bridge_url_shown": shown_url(client.get("bridge_url")) if client.get("bridge_url") else None,
            # Public: the SHA-256 of the Bridge's certificate, as every join code carries it
            "bridge_fingerprint": _compared(client.get("bridge_fingerprint")),
            # Hashes, as config.yaml itself holds them: not secrets
            "peers": sorted(peers, key=str), "auth_refusal": config_refusal(config), "peer_sha256": {str(name): str(digest) for name, digest in peers.items()},
            # Only what has a digest's shape: a raw token misplaced under a role stays out of the pipe
            "role_sha256": sorted(digests - dropped), "unshown_peers": unshown,
            "token_sha256": hashlib.sha256(token.encode()).hexdigest() if token else None}


def refuse_locked_out_unpin(config: dict, unpin: bool) -> None:
    """unpin takes the client here off wss://: refused where server.tls.required leaves no ws:// listener."""
    if unpin and tls_required(config):
        raise SystemExit(f"{CONFIG_PATH} was not updated: taking the pin off would put this Bridge's own peer on "
                         f"plain ws://, and server.tls.required is true, so there is no ws:// listener. {UNPIN_REMEDY}")


def cmd_bridge_check(args) -> dict:
    """SystemExit when the config, or the template for a new one, is refused with server.port as asked."""
    config = load() if CONFIG_PATH.exists() else installer._example()  # pylint: disable=protected-access
    if CONFIG_PATH.exists():  # a new one drops the key for --unpin (cmd_bridge)
        refuse_locked_out_unpin(config, args.unpin)
    server = config.get("server") or {}
    if isinstance(server, dict):
        config["server"] = {**server, "port": args.port}
    if why := config_refusal(config):
        raise SystemExit(f"{CONFIG_PATH} was not updated: with server.port as asked, the Bridge would refuse it "
                         f"({why})")
    return {"action": "ok"}


def cmd_bridge(args) -> dict:
    url = installer._bridge_url(args.host, args.port)  # pylint: disable=protected-access
    existed = CONFIG_PATH.exists()
    if not existed:
        cmd_bridge_check(args)  # before write_config makes the file and the tokens
        # installer.write_config itself: tokens, own peer, deny rules. Only the prompts are answered here.
        ask = answers({"Peer name": args.name, "listen address": args.host})
        installer._ask = ask  # pylint: disable=protected-access
        def new_bridge(config: dict) -> None:
            config["server"]["port"] = args.port
            if args.unpin:  # asked for: the own peer goes on ws://, so the Bridge needs that listener
                config["server"].get("tls", {}).pop("required", None)

        quietly(installer.write_config, server=True, finish=new_bridge)
        action = "written"
    else:
        action = "updated"
    installer.check_config(CONFIG_PATH)
    installer.check_auth(CONFIG_PATH)
    # One locked read-change-save: a revoke or a redeemed join code in between must not be saved over
    with installer._config_lock(CONFIG_PATH):  # pylint: disable=protected-access
        config = load()
        refuse_locked_out_unpin(config, args.unpin)
        config["server"]["host"], config["server"]["port"] = args.host, args.port
        # A new config's own peer is pinned by installer.write_config itself, and stays on wss://; only the port
        # is rebuilt, for --port. An existing one keeps what it has: a pin set since (`ai-connect pin`) is taken
        # off by --unpin alone, and ws:// stays ws://
        client = config["client"]
        current = str(client.get("bridge_url") or "")
        pinned = bool(client.get("bridge_fingerprint")) or current.lower().startswith("wss:")
        if args.unpin or not pinned:
            client["bridge_url"] = url
            client.pop("bridge_fingerprint", None)
        elif not existed:
            client["bridge_url"] = installer._bridge_url(  # pylint: disable=protected-access
                args.host, _tls_port(config["server"]), tls=True)
        else:
            held = split_url(current)
            # A half-written pair is left as it is: the client refuses it, so no token goes out
            held_port = url_port(held)
            if held.scheme == "wss" and held_port and client.get("bridge_fingerprint"):
                client["bridge_url"] = installer._bridge_url(args.host, held_port, tls=True)  # pylint: disable=protected-access
        # The file as it is about to be written: a new port can collide with server.tls.port
        if why := config_refusal(config):
            raise SystemExit(f"{CONFIG_PATH} was not updated: with server.host and server.port as asked, the Bridge "
                             f"would refuse it ({why})")
        installer._save_config(config, CONFIG_PATH)  # pylint: disable=protected-access
    return {"action": action}


def cmd_add_peer(args) -> dict:
    if (CONFIG_PATH.exists() and not getattr(args, "unrestricted", False)
            and join_codes.unrestricted_beside_restrictions(load(), args.name)):
        raise SystemExit(join_codes.restrict_first(args.name))
    token = installer._add_peer(args.name, CONFIG_PATH)  # pylint: disable=protected-access
    try:
        # Owner-only from the first byte, on Windows too (icacls), and nothing written when that fails
        tsadmin.write_owner_only(Path(args.out), token + "\n")
    except (OSError, tsadmin.Failure) as err:
        # The token exists nowhere else: a peer nobody can log in as must not stay provisioned
        quietly(installer.revoke_peer, args.name)
        why =err.strerror if isinstance(err, OSError) else "it could not be restricted to this user"
        raise SystemExit(f"could not write the token file {args.out} ({why}); peer '{args.name}' was not "
                         "provisioned") from None
    return {"action": "added", "masked": "****" + token[-4:]}


def cmd_enrol(args) -> dict:
    """Let a peer in by the SHA-256 of a token it generated itself: the token never leaves its machine."""
    if not CONFIG_PATH.exists():
        raise SystemExit(f"{CONFIG_PATH} missing: this machine is not a Bridge yet (run deploy bridge first)")
    installer.check_config(CONFIG_PATH)
    # One locked read-check-write: the running Bridge and the CLI write auth.peers too
    with installer._config_lock(CONFIG_PATH):  # pylint: disable=protected-access
        config = load()
        try:
            peers = join_codes.peers_of(config)
        except ValueError as err:
            raise SystemExit(join_codes.not_written(str(err))) from None
        if peers.get(args.name) == args.sha256:
            if why := config_refusal(config):
                raise SystemExit(f"peer '{args.name}' is in the file, but the Bridge refuses this config ({why})")
            return {"action": "present"}
        if args.name in peers:
            raise SystemExit(f"peer '{args.name}' is already provisioned with another token; to replace it: "
                             f"installer.py revoke-peer {args.name}, then enrol it again")
        if not getattr(args, "unrestricted", False) and join_codes.unrestricted_beside_restrictions(config, args.name):
            raise SystemExit(join_codes.restrict_first(args.name))
        if why := join_codes.refusal_with_peer(config, args.name, args.sha256):
            raise SystemExit(join_codes.not_written(why))
        peers[args.name] = args.sha256
        installer._save_config(config, CONFIG_PATH)  # pylint: disable=protected-access
    return {"action": "enrolled"}


def cmd_revoke(args) -> dict:
    """Take a peer out of auth.peers: its token stops working once the Bridge restarts."""
    if not CONFIG_PATH.exists():
        raise SystemExit(f"{CONFIG_PATH} missing: this machine is not a Bridge")
    config = load()
    if args.name not in join_codes.peers_in(config):
        # "absent" is not "revoked": on a config the Bridge refuses, an earlier revocation is not in effect
        if why := config_refusal(config):
            raise SystemExit(join_codes.not_in_effect(args.name, why, removed=False))
        return {"action": "absent"}
    quietly(installer.revoke_peer, args.name)
    return {"action": "revoked"}


def _fingerprint(text: str | None) -> str:
    """--fingerprint normalised, or "" (plain ws://, deprecated); SystemExit for one that is not a SHA-256."""
    if not text:
        return ""
    try:
        return bridge_tls.normalize_fingerprint(text)
    except ValueError as err:
        raise SystemExit(f"--fingerprint: {err}") from None


def cmd_client(args) -> dict:
    token = os.environ.get("AI_CONNECT_PEER_TOKEN", "").strip()
    if not token:
        raise SystemExit("AI_CONNECT_PEER_TOKEN is not set")
    installer._reject_placeholder(token, "Peer token")  # pylint: disable=protected-access
    fingerprint = _fingerprint(args.fingerprint)
    def endpoint(config: dict, pin: str) -> None:
        url = installer._bridge_url(args.bridge, args.port, tls=bool(pin))  # pylint: disable=protected-access
        config["client"].update(name=args.name, token=token, bridge_url=url)
        if pin:
            config["client"]["bridge_fingerprint"] = pin
        else:
            config["client"].pop("bridge_fingerprint", None)

    if not CONFIG_PATH.exists():
        ask = answers({"Peer name": args.name, "IP or hostname": args.bridge, "peer token": token})
        installer._ask = ask  # pylint: disable=protected-access
        # The transport goes in with the token: never a file holding the token on a ws:// nobody asked for
        quietly(installer.write_config, server=False, finish=lambda config: endpoint(config, fingerprint))
    installer.check_config(CONFIG_PATH, server=False)
    # The pin kept is the one the file holds now, not one read before the lock
    with installer._config_lock(CONFIG_PATH):  # pylint: disable=protected-access
        if not fingerprint and not (args.unpin or args.plain):
            fingerprint = _pinned_fingerprint()
        config = load()
        held = config.get("client") or {}
        pinned = bool(held.get("bridge_fingerprint")) or str(held.get("bridge_url") or "").lower().startswith("wss:")
        refuse_locked_out_unpin(config, args.unpin or (args.plain and pinned))
        endpoint(config, fingerprint)
        installer._save_config(config, CONFIG_PATH)  # pylint: disable=protected-access
    return {"action": "written"}


async def _handshake(url: str, token: str, fingerprint: str = "") -> dict:
    import websockets  # pylint: disable=import-outside-toplevel
    shown = shown_url(url)  # url may hold a user and password: only shown goes into the answer
    try:
        async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {token}"},
                                      open_timeout=5, **connect_options(fingerprint)):
            return {"result": "ok", "url": shown}
    except bridge_tls.PinMismatch as err:
        # Fail closed, before the OSError below: the token was not sent, and nothing retries over ws://
        return {"result": "mismatch", "url": shown, "detail": str(err)}
    except websockets.exceptions.InvalidURI:  # its message quotes the whole URL
        return {"result": "unknown", "detail": "client.bridge_url is not a URL a WebSocket client takes (a user "
                                               "without a password, or a #fragment)"}
    except websockets.exceptions.InvalidStatus as err:
        if err.response.status_code == HTTPStatus.UNAUTHORIZED:
            return {"result": "refused", "url": shown, "detail": f"{shown} refused this machine's token (client.token)"}
        return {"result": "unreachable", "url": shown, "detail": f"{shown} answered HTTP {err.response.status_code}"}
    except (OSError, asyncio.TimeoutError, websockets.exceptions.InvalidHandshake) as err:
        return {"result": "unreachable", "url": shown, "detail": f"cannot reach {shown}: {type(err).__name__}"}


def cmd_verify(_args) -> dict:
    """Open a WebSocket to client.bridge_url with client.token and close it: no register, no message.

    wss:// is opened with client.bridge_fingerprint's pin and nothing else.
    """
    if not CONFIG_PATH.exists():
        return {"result": "unknown", "detail": f"{CONFIG_PATH} missing"}
    client = client_section(load())
    tsadmin.remember_secret(client.get("token"))
    try:
        _host, _port, fingerprint = bridge_endpoint(client)
    except ValueError as err:
        return {"result": "unknown", "detail": str(err)}
    return asyncio.run(_handshake(client.get("bridge_url", ""), client.get("token") or "", fingerprint))


def cmd_check(args) -> dict:
    """cmd_verify for the endpoint `client` is about to write. Reads no config and changes nothing."""
    token = os.environ.get("AI_CONNECT_PEER_TOKEN", "").strip()
    if not token:
        raise SystemExit("AI_CONNECT_PEER_TOKEN is not set")
    tsadmin.remember_secret(token)
    fingerprint = _fingerprint(args.fingerprint)
    url = installer._bridge_url(args.bridge, args.port, tls=bool(fingerprint))  # pylint: disable=protected-access
    return asyncio.run(_handshake(url, token, fingerprint))


async def _frame_of(ws, wanted: str, deadline: float, accept=lambda frame: True) -> dict:
    """The next frame of type wanted that accept() takes, or the Bridge's error frame, or {} at the deadline."""
    loop = asyncio.get_running_loop()
    while (left := deadline - loop.time()) > 0:
        try:
            frame = json.loads(await asyncio.wait_for(ws.recv(), left))
        except (asyncio.TimeoutError, ValueError):
            continue
        kind = frame.get("type") if isinstance(frame, dict) else None
        if kind == "error" or (kind == wanted and accept(frame)):
            return frame
    return {}


def _framed_as_untrusted(frame: dict, name: str, nonce: str) -> str | None:
    """None when the client's own renderer shows the message inside one untrusted block; else what is wrong."""
    shown = untrusted.frame_message(frame.get("from"), frame.get("content"))
    lines = shown.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith(untrusted.START)]
    ends = [i for i, line in enumerate(lines) if line.startswith(untrusted.END)]
    if len(starts) != 1 or len(ends) != 1 or starts[0] > ends[0]:
        return "the message was not rendered as exactly one untrusted block"
    if f'from="{name}"' not in lines[starts[0]]:
        return "the block does not name the sender"
    if nonce not in "\n".join(lines[starts[0] + 1:ends[0]]) or nonce in "\n".join(lines[:starts[0]] + lines[ends[0]:]):
        return "the message text is not inside the untrusted block"
    return None


async def _round_trip(ws, name: str) -> tuple[bool, str]:
    """Register as name, send one message to name itself, and read it back through the untrusted frame."""
    deadline = asyncio.get_running_loop().time() + SMOKE_WAIT
    await ws.send(json.dumps({"type": "register", "name": name, "standby": False}))
    frame = await _frame_of(ws, "registered", deadline)
    if frame.get("type") != "registered":
        why = f"{frame.get('code') or 'refused'}: {frame.get('error')}" if frame else "no answer in time"
        return False, f"the Bridge did not register '{name}' ({why})"
    nonce = f"ai-connect deploy test {secrets.token_hex(8)}"
    await ws.send(json.dumps({"type": "message", "to": name, "content": nonce, "context": None}))
    frame = await _frame_of(ws, "message", deadline, lambda f: f.get("content") == nonce)
    if frame.get("type") != "message":
        why = f"{frame.get('code') or 'refused'}: {frame.get('error')}" if frame else "it did not come back in time"
        return False, f"sent a message to '{name}', but {why}"
    wrong = _framed_as_untrusted(frame, name, nonce)
    return (False, wrong) if wrong else (True, f"a message to '{name}' came back inside the untrusted frame")


async def _smoke(url: str, name: str, token: str, fingerprint: str = "") -> list[dict]:
    import websockets  # pylint: disable=import-outside-toplevel
    checks = []
    opened = False
    try:
        async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {token}"},
                                      open_timeout=5, **connect_options(fingerprint)) as ws:
            opened = True
            checks.append({"check": "auth", "ok": True, "detail": f"{url} accepted this machine's token"})
            ok, detail = await _round_trip(ws, name)
            checks.append({"check": "round_trip", "ok": ok, "detail": detail})
    except bridge_tls.PinMismatch as err:
        checks.append({"check": "auth", "ok": False, "detail": f"{url}: {err}"})
    except websockets.exceptions.InvalidStatus as err:
        refused = err.response.status_code == HTTPStatus.UNAUTHORIZED
        checks.append({"check": "auth", "ok": False, "detail": f"{url} refused this machine's token" if refused
                       else f"{url} answered HTTP {err.response.status_code}"})
    except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as err:
        what = "the connection broke during the round trip" if opened else f"cannot reach {url}"
        checks.append({"check": "round_trip" if opened else "auth", "ok": False,
                       "detail": f"{what}: {type(err).__name__}"})
    if len(checks) < 2:
        checks.append({"check": "round_trip", "ok": False, "detail": "not run: no authenticated connection"})
    wrong = await _handshake(url, secrets.token_hex(32), fingerprint)
    detail = {"refused": "a random token was refused (HTTP 401)", "ok": "the Bridge ACCEPTED a random token"}.get(
        wrong["result"], f"could not tell: {wrong.get('detail')}")
    checks.append({"check": "wrong_token", "ok": wrong["result"] == "refused", "detail": detail})
    return checks


def _pinned_fingerprint() -> str:
    """The pin this machine's config holds, "" for a plain ws:// setup; SystemExit when it cannot be honoured.

    A pin, or a wss:// bridge_url, means the token never goes out over ws://:
    a half-written pair is refused as the client refuses it.
    """
    if not CONFIG_PATH.exists():
        return ""
    client = client_section(load())
    if not client.get("bridge_fingerprint") and not str(client.get("bridge_url") or "").lower().startswith("wss:"):
        return ""
    try:
        return bridge_endpoint(client)[2]
    except ValueError as err:
        raise SystemExit(str(err)) from None


def cmd_smoke(args) -> dict:
    """The Bridge checks of `deploy test`, with the client's own token and its own untrusted framing."""
    token = os.environ.get("AI_CONNECT_PEER_TOKEN", "").strip()
    if not token and CONFIG_PATH.exists():
        token = (client_section(load()).get("token") or "").strip()
    if not token:
        raise SystemExit(f"no peer token: pass --token-file, set AI_CONNECT_PEER_TOKEN, or deploy this machine "
                         f"first ({CONFIG_PATH} has no client.token)")
    tsadmin.remember_secret(token)
    fingerprint = _fingerprint(args.fingerprint) or _pinned_fingerprint()
    url = installer._bridge_url(args.bridge, args.port, tls=bool(fingerprint))  # pylint: disable=protected-access
    return {"checks": asyncio.run(_smoke(url, args.name, token, fingerprint))}


def main() -> int:
    p = argparse.ArgumentParser(prog="config_tool")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("inspect").set_defaults(func=cmd_inspect)
    b = sub.add_parser("bridge")
    b.add_argument("--host", required=True)
    b.add_argument("--port", type=int, required=True)
    b.add_argument("--name", required=True)
    b.add_argument("--unpin", action="store_true", help="put a pinned own peer back on plain ws://")
    b.set_defaults(func=cmd_bridge)
    bc = sub.add_parser("bridge-check")
    bc.add_argument("--port", type=int, required=True)
    bc.add_argument("--unpin", action="store_true")
    bc.set_defaults(func=cmd_bridge_check)
    a = sub.add_parser("add-peer")
    a.add_argument("name")
    a.add_argument("--out", required=True)
    a.add_argument("--unrestricted", action="store_true")
    a.set_defaults(func=cmd_add_peer)
    e = sub.add_parser("enrol")
    e.add_argument("name")
    e.add_argument("--sha256", required=True)
    e.add_argument("--unrestricted", action="store_true")
    e.set_defaults(func=cmd_enrol)
    v = sub.add_parser("revoke")
    v.add_argument("name")
    v.set_defaults(func=cmd_revoke)
    c = sub.add_parser("client")
    c.add_argument("--name", required=True)
    c.add_argument("--bridge", required=True)
    c.add_argument("--port", type=int, required=True)
    pin = c.add_mutually_exclusive_group()
    pin.add_argument("--fingerprint", help="the Bridge certificate's SHA-256: wss:// pinned to it")
    pin.add_argument("--unpin", action="store_true", help="drop the pin: plain ws://")
    pin.add_argument("--plain", action="store_true",
                     help="plain ws://, not asked for as an unpin (deploy, on a machine with no pin)")
    c.set_defaults(func=cmd_client)
    sub.add_parser("verify").set_defaults(func=cmd_verify)
    k = sub.add_parser("check")
    k.add_argument("--bridge", required=True)
    k.add_argument("--port", type=int, required=True)
    k.add_argument("--fingerprint", help="the Bridge certificate's SHA-256: wss:// pinned to it")
    k.set_defaults(func=cmd_check)
    s = sub.add_parser("smoke")
    s.add_argument("--bridge", required=True)
    s.add_argument("--port", type=int, required=True)
    s.add_argument("--name", required=True)
    s.add_argument("--fingerprint", help="the Bridge certificate's SHA-256: test over wss:// pinned to it")
    s.set_defaults(func=cmd_smoke)
    args = p.parse_args()
    try:
        emit(args.func(args))
    except SystemExit as err:
        if err.code in (None, 0):
            raise
        # installer.py stops with sys.exit("message"); carry the message, never a token
        emit({"error": str(err.code)})
        return 1
    except Exception as err:  # pylint: disable=broad-exception-caught  # a traceback could quote config.yaml
        emit({"error": f"config_tool {args.cmd} stopped on an unexpected {type(err).__name__}"})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
