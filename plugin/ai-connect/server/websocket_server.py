# pylint: disable=logging-fstring-interpolation  # upstream AI-Connect style, kept to minimise the fork's diff
"""WebSocket server of the AI-Connect Bridge: routes messages between peers."""

import asyncio
import functools
import json
import logging
import ssl
import time
import uuid
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlsplit

import websockets
from websockets.asyncio.server import Server, ServerConnection
from websockets.frames import CloseCode
from websockets.http11 import Request, Response
from websockets.protocol import State

import join_codes
from config_loader import MAX_FRAME_DEPTH, scrub_surrogates, too_deep

from .auth_reload import AUTH_RELOAD_SECONDS, AuthReloader
from .limits import Limits, TokenBucket
from .message_store import MessageStore
from .observers import Observers
from .peer_registry import NameTakenError, Peer, PeerRegistry, utc_now
from .roles import MAX_NAME_LENGTH, OBSERVER, PEER, Identity, Roles, token_sha256
from .transport_record import PLAIN, TLS, TransportRecord
from .user_send import (
    BRIDGE_SENDER,
    is_reserved_name,
    is_user_name,
    is_user_recipient,
    user_sender,
    valid_recipients,
)

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 60
# How often the listening sockets are checked to be open still (check_listeners)
LISTENER_CHECK_SECONDS = 10.0
HISTORY_CLEANUP_SECONDS = 24 * 60 * 60
# Messages in one history_all page; the contents often carry code and files
HISTORY_ALL_MAX_LIMIT = 1000
# Messages in one peer's history answer, and how many without a 'limit'
HISTORY_MAX_LIMIT = 1000
HISTORY_DEFAULT_LIMIT = 50
# Frames above this are closed by websockets itself (1009); between the
# app limit and this, the Bridge answers with an error frame instead
WEBSOCKET_MAX_SIZE_FLOOR = 1 << 20
# Largest unread frame: the client's receive limit (websockets' default
# max_size, 1 MiB); a bigger frame is closed with 1009 and its messages lost
UNREAD_FRAME_MAX_BYTES = 1 << 20
_UNREAD_ENVELOPE_BYTES = len(json.dumps({"type": "unread", "messages": []}))
RATE_LIMITED_ERROR = "Too many messages; slow down"
NOT_ALLOWED_ERROR = "'{name}' is not a peer you can send to"
QUEUE_FULL_ERROR = "'{name}' is offline and has too many messages waiting; not sent"
PEER_STATES = ("busy", "idle", "waiting")
# notify_when_idle subscriptions one peer may hold at once; they end with its connection
MAX_IDLE_SUBSCRIPTIONS_PER_PEER = 32
IDLE_NOTICE = "{name} is done and idle."
WAITING_NOTICE = "{name} is waiting for approval: {detail}"
# A restricted peer's own words never go out under the Bridge's name
RESTRICTED_WAITING_NOTICE = "{name} is waiting for approval."
# status and state detail, in characters; longer is cut
MAX_PEER_FIELD = 500
MAX_RESTRICTED_SESSIONS = 16
MAX_WATCHES_PER_CONNECTION = 64
# A client closes its connection on a frame over 1 MiB
PEER_LIST_MAX_BYTES = 768 * 1024
# On every register refusal. A Bridge from before 0.2.0 refuses each session name
# ("<machine>:<label>") with name_not_bound_to_token, the code this one keeps for a
# name another machine owns: the mark tells a client which of the two it met
SESSION_NAMES = {"session_names": True}
NAME_TAKEN_ERROR = (
    "'{name}' is online in another session. Register under another name of this token "
    "('<client.name>:<label>', as AI-Connect 0.2.0 and later do by themselves), close one, "
    "or register with standby to take the name once it is free."
)
# Close code and reason for a connection whose token the auth reload no longer knows
REVOKED_CLOSE_CODE = 1008
REVOKED_REASON = "token revoked"
# Close code and reason for a connection over max_connections(_per_token): "try again later"
TOO_MANY_CLOSE_CODE = 1013
TOO_MANY_REASON = "too many connections"


def log_refusal(reason: str, **fields: object) -> None:
    """One structured line per refusal: why, and who, never a token or a message body."""
    logger.warning(json.dumps({"event": "refused", "reason": reason, **fields}, sort_keys=True))


def _transport_of(connection: ServerConnection) -> str:
    return PLAIN if connection.transport.get_extra_info("ssl_object") is None else TLS


def _request_id(message: dict) -> dict:
    """The request's request_id, echoed in its answer so a client can tell a late answer apart."""
    request_id = message.get("request_id")
    return {"request_id": request_id} if isinstance(request_id, str) and len(request_id) <= 64 else {}


def _fit_peer_list(peers: list[dict], restricted: list[dict]) -> None:
    """Cut both lists until they fit one frame: restricted peers' text first, so they cannot crowd out others."""
    def size() -> int:
        return len(json.dumps(peers)) + len(json.dumps(restricted))

    for group in (restricted, peers):
        if size() <= PEER_LIST_MAX_BYTES:
            return
        for entry in group:
            entry["status"] = entry["state_detail"] = ""
    excess = size() - PEER_LIST_MAX_BYTES
    for group in (restricted, peers):
        while excess > 0 and group:
            excess -= len(json.dumps(group.pop())) + 2


def _valid_limit(limit: object, maximum: int) -> bool:
    """A whole number from 1 to maximum. Not a bool (an int subclass: True would be 1), and
    never negative: SQLite reads LIMIT -1 as no limit at all."""
    return isinstance(limit, int) and not isinstance(limit, bool) and 0 < limit <= maximum


def _unread_chunks(messages: list[dict]) -> list[list[dict]]:
    """Split messages, in order, into lists whose unread frame fits UNREAD_FRAME_MAX_BYTES.

    json.dumps escapes non-ASCII, so a character is a byte; items are joined
    by ", ". A single message over the limit goes alone: it cannot be split.
    """
    chunks: list[list[dict]] = []
    current: list[dict] = []
    size = _UNREAD_ENVELOPE_BYTES
    for message in messages:
        item = len(json.dumps(message)) + (2 if current else 0)
        if current and size + item > UNREAD_FRAME_MAX_BYTES:
            chunks.append(current)
            current, size, item = [], _UNREAD_ENVELOPE_BYTES, item - 2
        current.append(message)
        size += item
    if current:
        chunks.append(current)
    return chunks


def _listener_closed(server: Server) -> bool:
    """True when a listening socket is no longer open.

    On Windows a failed AcceptEx (WinError 64) makes asyncio close the socket and carry on
    (python/cpython#93821, fixed in 3.14.11): it stays in asyncio.Server.sockets with
    fileno() == -1. No sockets at all is an asyncio.Server that was closed, after a reopen failed.
    """
    sockets = server.sockets
    return not sockets or any(sock.fileno() == -1 for sock in sockets)


def _close_listener(server: Server) -> None:
    """Stop a listener's asyncio.Server listening; the connections made through it stay.

    On a selector loop (Linux) its close() raises ValueError on a socket already closed under it,
    after forgetting its sockets and before waking wait_closed(), which then never returns. So the
    closed sockets are dropped first, with what the selector still holds for them: the next socket
    opened gets the same fd and would be taken for the registered one, and never heard.
    """
    listener = server.server
    # pylint: disable=protected-access  # asyncio has no public way to do either
    sockets = listener._sockets  # pyright: ignore[reportAttributeAccessIssue]  # None once closed
    closed = [sock for sock in sockets or () if sock.fileno() == -1]
    if closed:
        loop = listener.get_loop()
        # The proactor loop has a _selector too, without get_map
        get_map = getattr(getattr(loop, "_selector", None), "get_map", None)
        for key in list(get_map().values()) if get_map else ():
            reader = key.data[0]
            if reader is not None and any(arg is sock for arg in reader._args or () for sock in closed):
                loop.remove_reader(key.fd)
        listener._sockets = [sock for sock in sockets if sock not in closed]  # pyright: ignore[reportAttributeAccessIssue]
    listener.close()


class BridgeServer:
    """Routes messages between peers and keeps them in the message store."""

    def __init__(
        self,
        host: str,
        port: int,
        history_days: int,
        roles: Roles,
        db_path: str | None = None,
        limits: Limits | None = None,
        clock: Callable[[], float] = time.monotonic,
        config_path: Path | None = None,
        reload_seconds: float = AUTH_RELOAD_SECONDS,
        ssl_context: ssl.SSLContext | None = None,
        tls_port: int = 0,
        plain: bool = True,
        listener_check_seconds: float | None = None,
    ):
        # Two listeners for the transition release (0.2.15): plain ws:// on port
        # (deprecated, a warning per client address) and wss:// on tls_port
        # with ssl_context. TLS cannot share one socket with plain WebSocket
        # without sniffing the first byte, so it gets its own port. plain=False
        # (server.tls.required) opens no ws:// listener at all.
        if not plain and ssl_context is None:
            raise ValueError("a Bridge without its plain listener needs TLS (ssl_context)")
        self.ssl_context = ssl_context
        self.tls_port = tls_port
        self.plain = plain
        self._plain_warned: set[str] = set()
        self._tls_server: Server | None = None
        # config.yaml, when the Bridge runs from one: its auth: is polled and
        # hot-reloaded (server/auth_reload.py), and join codes are redeemed
        # into it (join_codes.py). None: a fixed table, no join endpoint
        self.config_path = Path(config_path) if config_path else None
        self.reload_seconds = reload_seconds
        self.listener_check_seconds = listener_check_seconds or LISTENER_CHECK_SECONDS
        self._reloader: AuthReloader | None = None
        self._reload_task: asyncio.Task | None = None
        # Every live connection's token digest and the identity it was let in as
        self._connections: dict[ServerConnection, tuple[str, Identity]] = {}
        # Those of them that came in over ws://; and what the store keeps about it
        self._plain_connections: set[ServerConnection] = set()
        self.transport = TransportRecord()
        self._join_failures = join_codes.FailureLimiter(clock=clock)
        self.host = host
        self.port = port
        self.history_days = history_days
        self.roles = roles
        self.limits = limits or Limits()
        self._clock = clock
        self.registry = PeerRegistry()
        self.store = MessageStore(db_path, max_stored_per_peer=self.limits.max_stored_per_peer)
        self.observers = Observers()
        self._server: Server | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._history_cleanup_task: asyncio.Task | None = None
        # The listener self-check (check_listeners): the port each scheme was
        # bound to, the listeners it replaced that still carry connections, and
        # those it could not reopen yet (logged once per outage)
        self._listener_task: asyncio.Task | None = None
        self._listener_lock = asyncio.Lock()
        self._stopped = False  # set by stop(): nothing is reopened after it
        self._bound_ports: dict[str, int] = {}
        self._replaced_listeners: list[Server] = []
        self._lost_listeners: dict[str, set[tuple[str, int | None]]] = {}
        # Watchers per peer name: connections that want to hear about new
        # messages for that peer without registering as it
        self._watchers: dict[str, set[ServerConnection]] = {}
        # The Claude Code session each watcher belongs to: one watcher per
        # session, because its hooks start one at every turn end. A session is
        # known by its process id, which is unique per machine only: hence the
        # credential beside it
        self._watcher_sessions: dict[ServerConnection, tuple[str, str]] = {}
        # Standby connections per peer name: replaced sessions that wait for
        # the name to become free again
        self._standby: dict[str, set[ServerConnection]] = {}
        # Who wants to hear when a peer is done: peer name -> subscriber
        # names; each subscription fires once
        self._idle_subscribers: dict[str, set[str]] = {}
        # Ids of direct messages being sent live right now (stored unread until sent)
        self._in_flight: set[str] = set()
        # One replay of waiting messages per machine at a time: its sessions
        # share what waited for the machine's name
        self._replay_locks: dict[str, asyncio.Lock] = {}
        # Restricted peer -> from when it may read what is stored (store.cut_offs)
        self._restricted_since: dict[str, str] = {}
        # One auth reload at a time: a join must not answer before the table it wrote is in
        self._reload_lock = asyncio.Lock()

        self.registry.on_join(self._announce_joined)
        self.registry.on_leave(self._handle_left)
        self.store.on_stored(self.observers.broadcast)

    async def start(self) -> None:
        # Again after a stop(): the listeners are checked, and an outage logged, afresh
        self._stopped = False
        self._lost_listeners.clear()
        await self.store.connect()
        # Before anything listens: a restricted peer reads nothing without its cut-off
        await self._load_restrictions(self.roles)
        if self.ssl_context is not None:
            self._tls_server = await self._listen("wss", self.tls_port)
            self._bound_ports["wss"] = self._tls_server.sockets[0].getsockname()[1]
            logger.info(f"Bridge Server listening on wss://{self.host}:{self.tls_bound_port}")
        if self.plain:
            self._server = await self._listen("ws", self.port)
            self._bound_ports["ws"] = self._server.sockets[0].getsockname()[1]
            logger.info(f"Bridge Server listening on ws://{self.host}:{self.bound_port}")
            logger.warning(json.dumps({
                "event": "plaintext_listener", "url": f"ws://{self.host}:{self.bound_port}",
                "detail": "plain ws:// is deprecated. Pin every peer (ai-connect pin), then close it with "
                          "ai-connect bridge tls require and restart the Bridge"}))
        # After the ports are bound: a second Bridge that cannot bind must not reset the running one's records
        await self.transport.start(self.store.db_path, self.roles.credentials())
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        self._history_cleanup_task = asyncio.create_task(self._history_cleanup_loop())
        self._listener_task = asyncio.create_task(self._listener_check_loop())
        if self.config_path is not None:
            self._reloader = AuthReloader(self.config_path, logger.warning)
            self._reload_task = asyncio.create_task(self._auth_reload_loop())

    @property
    def bound_port(self) -> int:
        """The plain ws:// port listened on (differs from port when port is 0); the wss:// one without ws://."""
        if not self.plain:
            return self.tls_bound_port
        return self._bound_ports.get("ws", self.port)

    @property
    def tls_bound_port(self) -> int:
        """The wss:// port listened on; differs from tls_port when that is 0."""
        return self._bound_ports.get("wss", self.tls_port)

    async def _listen(self, scheme: str, port: int) -> Server:
        tls = scheme == "wss"
        return await websockets.serve(
            self._handle_connection, self.host, port, ssl=self.ssl_context if tls else None,
            process_request=self._check_token if tls else self._check_plain_token,
            max_size=max(2 * self.limits.max_message_bytes, WEBSOCKET_MAX_SIZE_FLOOR),
        )

    async def check_listeners(self) -> list[str]:
        """Reopen each listener whose socket was closed under it; the schemes reopened.

        Only the listening socket is replaced: connections already made stay open.
        """
        reopened = []
        async with self._listener_lock:
            if self._stopped:
                return reopened
            # A replaced listener is done with once its connections have ended
            self._replaced_listeners = [server for server in self._replaced_listeners
                                        if not (server.close_task and server.close_task.done())]
            for scheme, attribute in (("wss", "_tls_server"), ("ws", "_server")):
                old: Server | None = getattr(self, attribute)
                if old is None or not _listener_closed(old):
                    continue
                port = self._bound_ports[scheme]
                url = f"{scheme}://{self.host}:{port}"
                if scheme not in self._lost_listeners:
                    self._lost_listeners[scheme] = set()
                    logger.error(json.dumps({"event": "listener_closed", "url": url,
                                             "detail": "the listening socket is closed; reopening it"}))
                try:
                    _close_listener(old)
                    new = await self._listen(scheme, port)
                except Exception as err:  # pylint: disable=broad-exception-caught
                    # Each kind once per outage: it is retried every few seconds for as long as it lasts
                    kind = (type(err).__name__, getattr(err, "errno", None))
                    if kind not in self._lost_listeners[scheme]:
                        self._lost_listeners[scheme].add(kind)
                        logger.error(json.dumps({
                            "event": "listener_reopen_failed", "url": url, "error": kind[0], "reason": str(err),
                            "detail": f"retried every {self.listener_check_seconds:g} s"}))
                    continue
                setattr(self, attribute, new)
                old.close(close_connections=False)
                self._replaced_listeners.append(old)
                del self._lost_listeners[scheme]
                logger.warning(json.dumps({"event": "listener_reopened", "url": url}))
                reopened.append(scheme)
        return reopened

    async def _listener_check_loop(self) -> None:
        while True:
            await asyncio.sleep(self.listener_check_seconds)
            try:
                await self.check_listeners()
            except Exception:  # pylint: disable=broad-exception-caught
                # The check must outlive whatever one pass of it raised
                logger.exception("Listener check failed")

    async def stop(self) -> None:
        # Under the lock, so a listener being reopened is not abandoned half way
        async with self._listener_lock:
            self._stopped = True
            if self._listener_task:
                self._listener_task.cancel()
        for task in (self._heartbeat_task, self._history_cleanup_task, self._reload_task):
            if task:
                task.cancel()
        for server in (self._server, self._tls_server):
            if server:
                # A socket closed under it that no check has seen yet would leave close() hanging
                if _listener_closed(server):
                    _close_listener(server)
                server.close()
                await server.wait_closed()
        # A replaced listener was closed with its connections left open, and close() does nothing twice:
        # what is still connected came in through one of them
        if self._replaced_listeners:
            await asyncio.gather(*(ws.close(CloseCode.GOING_AWAY) for ws in list(self._connections)),
                                 return_exceptions=True)
            for server in self._replaced_listeners:
                await server.wait_closed()
        # After the handlers are done, so what they queued is written
        await self.transport.stop()
        await self.store.close()

    def _identity(self, request: Request) -> Identity | None:
        return self.roles.identity_for(request.headers.get("Authorization", ""))

    async def _auth_reload_loop(self) -> None:
        while True:
            await asyncio.sleep(self.reload_seconds)
            await self.reload_auth()

    async def reload_auth(self) -> bool:
        """Re-read config.yaml's auth now; True when a new table was swapped in."""
        if self._reloader is None:
            return False
        async with self._reload_lock:
            roles = self._reloader.check()
            if roles is None:
                return False
            await self.apply_roles(roles)
        return True

    async def _load_restrictions(self, roles: Roles) -> None:
        """The cut-off of every restricted peer of roles, taken before roles serves anyone."""
        try:
            self._restricted_since = await self.store.cut_offs(roles.restricted_peers())
        # The new table must still be swapped in (it may revoke); without cut-offs restricted peers read nothing stored
        except Exception as err:  # pylint: disable=broad-exception-caught
            self._restricted_since = {}
            logger.error(json.dumps({"event": "cut_off_failed", "error": type(err).__name__}))
        if unenrolled := roles.unenrolled_restrictions():
            logger.warning(json.dumps({"event": "allow_without_peer", "count": unenrolled,
                                       "detail": "auth.allow names no enrolled peer: run `ai-connect bridge list`"}))

    async def apply_roles(self, roles: Roles) -> None:
        """Swap the auth table, then close every connection the new one no longer lets in as before.

        A connection stays only if its token's digest still maps to the very
        identity it was let in as: a revoked peer, a replaced token, or a
        regenerated observer or user token closes it with 1008 "token revoked".
        """
        await self._load_restrictions(roles)
        before = self.roles.credentials()
        self.roles = roles
        after = roles.credentials()
        revoked = [ws for ws, (digest, identity) in list(self._connections.items())
                   if roles.identity_for_digest(digest) != identity]
        dropped = []
        for ws in revoked:
            _digest, identity = self._connections.pop(ws)
            self._plain_connections.discard(ws)
            dropped.append(identity)
        # No await from the swap to the closes below: a revoked token is served no longer. Queued before any
        # handshake under the new table, so that is recorded after this clears
        self.transport.forget([c for c in before.keys() | after.keys() if before.get(c) != after.get(c)])
        for ws, identity in zip(revoked, dropped):
            log_refusal("token_revoked", ip=ws.remote_address[0] if ws.remote_address else "unknown",
                        role=identity.role, peer=identity.peer_name)
        await asyncio.gather(*(ws.close(REVOKED_CLOSE_CODE, REVOKED_REASON) for ws in revoked),
                             return_exceptions=True)
        logger.info(json.dumps({"event": "auth_reloaded", "closed": len(revoked)}))

    async def _redeem_join_code(self, connection: ServerConnection, request: Request) -> Response:
        """GET /join: a one-time join code's secret for that peer's new token (join_codes.redeem).

        Every refusal is the same 403; past FailureLimiter's limit a client
        gets 429 without a look at the store. A redemption that fails with a 503
        counts towards that limit too (it held the lock) and leaves the code
        unspent. The token goes back in the body once and is never logged.
        """
        ip = connection.remote_address[0] if connection.remote_address else "unknown"
        if self.config_path is None:
            return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")
        if self._join_failures.blocked(ip):
            log_refusal("join_rate_limited", ip=ip)
            return connection.respond(HTTPStatus.TOO_MANY_REQUESTS, "Too many failed join attempts; wait a minute\n")
        name = request.headers.get(join_codes.NAME_HEADER, "")
        try:
            secret = bytes.fromhex(request.headers.get(join_codes.SECRET_HEADER, ""))
        except ValueError:
            secret = b""
        # From here, not from when a worker thread gets to it: the handshake timeout is already running
        deadline = time.monotonic() + join_codes.JOIN_LOCK_TIMEOUT_SECONDS
        try:
            token = await asyncio.to_thread(join_codes.redeem, self.config_path, secret, name,
                                            lock_deadline=deadline)
        except join_codes.Refused:
            self._join_failures.failed(ip)
            log_refusal("join_refused", ip=ip, name=name[:64])
            return connection.respond(HTTPStatus.FORBIDDEN, join_codes.GENERIC_REFUSAL + "\n")
        # Every error: one left to websockets is logged with its traceback, and a config.yaml value under the
        # wrong !! tag raises KeyError or AttributeError quoting it
        except Exception as err:  # pylint: disable=broad-exception-caught
            # yaml.YAMLError: config.yaml broken between redeem's check and the peer's write. Logged by
            # type only (its message quotes the file, which holds tokens), except the config check's own
            # reason, which quotes no value
            self._join_failures.failed(ip)
            reason = {"reason": err.reason} if isinstance(err, join_codes.ConfigRefused) else {}
            logger.error(json.dumps({"event": "join_failed", "ip": ip, "error": type(err).__name__, **reason}))
            return connection.respond(HTTPStatus.SERVICE_UNAVAILABLE, "The Bridge could not record the join\n")
        # Into the table now rather than at the next poll, so the new peer can connect at once
        await self.reload_auth()
        # The new token crossed this transport in the answer below
        credential = Identity(PEER, name).credential
        self.transport.seen(credential, _transport_of(connection), self._plain_open(credential))
        logger.info(json.dumps({"event": "peer_joined_by_code", "name": name, "ip": ip}))
        return connection.respond(HTTPStatus.OK, json.dumps({"name": name, "token": token}) + "\n")

    async def _check_plain_token(self, connection: ServerConnection, request: Request) -> Response | None:
        """_check_token for the plain ws:// listener, with one deprecation warning per client address."""
        ip = connection.remote_address[0] if connection.remote_address else "unknown"
        if ip not in self._plain_warned:
            self._plain_warned.add(ip)
            logger.warning(json.dumps({"event": "plaintext_client", "ip": ip,
                                       "detail": "this client still uses ws:// (token in clear); pin it to wss://"}))
        return await self._check_token(connection, request)

    async def _check_token(self, connection: ServerConnection, request: Request) -> Response | None:
        """Refuse the handshake unless it carries a known token; GET /join redeems a join code instead.

        Checked once per connection, so every message type, the watchers
        and list_peers are covered alike; the token's role decides which
        message types the connection may send.
        """
        if urlsplit(request.path).path == join_codes.JOIN_PATH:
            return await self._redeem_join_code(connection, request)
        if self._identity(request) is not None:
            return None
        client_ip = connection.remote_address[0] if connection.remote_address else "unknown"
        log_refusal(self.roles.refusal_reason(request.headers.get("Authorization", "")), ip=client_ip)
        return connection.respond(HTTPStatus.UNAUTHORIZED, "Missing or wrong AI-Connect token\n")

    async def _handle_connection(self, websocket: ServerConnection) -> None:
        """Serve one peer connection until it closes."""
        peer_name: str | None = None
        client_ip = websocket.remote_address[0] if websocket.remote_address else "unknown"
        # The handshake passed _check_token: the request is there and its token known
        assert websocket.request is not None
        authorization = websocket.request.headers.get("Authorization", "")
        identity = self._identity(websocket.request)
        if identity is None:
            # Revoked by an auth reload between the handshake and here
            await websocket.close(REVOKED_CLOSE_CODE, REVOKED_REASON)
            return
        digest = token_sha256(authorization.partition(" ")[2])
        # Counted and added with no await between, so concurrent handshakes cannot both pass
        over = self._over_connection_limit(digest, identity)
        transport = _transport_of(websocket)
        if over:
            log_refusal(over, ip=client_ip, role=identity.role, peer=identity.peer_name)
            # Refused, but its token has crossed the wire all the same
            self.transport.seen(identity.credential, transport, self._plain_open(identity.credential))
            await websocket.close(TOO_MANY_CLOSE_CODE, TOO_MANY_REASON)
            return
        self._connections[websocket] = (digest, identity)
        if transport == PLAIN:
            self._plain_connections.add(websocket)
        role = identity.role
        if identity.shared:
            logger.warning(json.dumps({"event": "shared_token_used", "ip": client_ip}))
        bucket = TokenBucket(self.limits.rate_per_second, self.limits.rate_burst, self._clock)
        # Only the first refusal of a run is logged, so a flood does not flood the log
        rate_limited = False

        async def refuse(  # pylint: disable=too-many-arguments
            reason: str, error: str, msg_type: object = None, log: bool = True,
            frame: dict | None = None, **fields: object,
        ) -> None:
            await websocket.send(json.dumps({"type": "error", "error": error, "code": reason, **(frame or {})}))
            if log:
                log_refusal(reason, ip=client_ip, peer=peer_name, role=role, msg_type=msg_type, **fields)

        try:
            self.transport.seen(identity.credential, transport, self._plain_open(identity.credential))
            async for raw_message in websocket:
                if not bucket.allow():
                    await refuse("rate_limited", RATE_LIMITED_ERROR, log=not rate_limited)
                    rate_limited = True
                    continue
                rate_limited = False
                size = len(raw_message.encode()) if isinstance(raw_message, str) else len(raw_message)
                if size > self.limits.max_message_bytes:
                    await refuse(
                        "message_too_large",
                        f"Message of {size} bytes is over the limit of {self.limits.max_message_bytes}",
                        bytes=size,
                        limit=self.limits.max_message_bytes,
                    )
                    continue
                try:
                    message = json.loads(raw_message)
                except (ValueError, RecursionError):  # not JSON, a number too long, nested too deep
                    logger.warning(f"Invalid JSON from {client_ip}")
                    continue
                if not isinstance(message, dict):
                    await self._send_error(websocket, "A message must be a JSON object")
                    continue
                if too_deep(message, MAX_FRAME_DEPTH):
                    await self._send_error(websocket, "A message is nested too deeply")
                    continue
                # Every string a peer sends is cleaned here, once: names, content, context, state, status
                message = scrub_surrogates(message)
                msg_type = message.get("type")
                if not isinstance(msg_type, str):
                    await self._send_error(websocket, "A message needs a 'type' that is a string")
                    continue
                if not self.roles.allows(role, msg_type):
                    await refuse("role_not_allowed", f"'{msg_type}' is not allowed for the role {role}", msg_type)
                    continue

                if msg_type == "register":
                    name = message.get("name")
                    if not isinstance(name, str) or not name:
                        await self._send_error(websocket, "'register' needs a 'name'")
                        continue
                    reason = self.roles.register_refusal(identity, name)
                    if reason:
                        await refuse(
                            reason, f"'{name}' may not be registered with this token", msg_type,
                            frame=SESSION_NAMES, name=name,
                        )
                        continue
                    holder = self.registry.get(name)
                    if holder is not None and holder.websocket is websocket:
                        await websocket.send(json.dumps({"type": "registered", "name": name}))
                        continue
                    if holder is not None and self.registry.is_live(holder) and message.get("standby"):
                        # Waits for the name instead of being refused
                        self._standby.setdefault(name, set()).add(websocket)
                        await websocket.send(json.dumps({"type": "standby", "name": name}))
                        logger.info(f"Peer on standby: {name} ({client_ip})")
                        continue
                    if self._too_many_sessions(name, websocket):
                        await refuse(
                            "too_many_sessions", f"At most {MAX_RESTRICTED_SESSIONS} sessions at once for this peer",
                            msg_type, name=name, limit=MAX_RESTRICTED_SESSIONS,
                        )
                        continue
                    try:
                        await self.registry.register(name, client_ip, websocket, identity.credential)
                    except NameTakenError:
                        await refuse("name_taken", NAME_TAKEN_ERROR.format(name=name), msg_type, name=name)
                        continue
                    self._standby.get(name, set()).discard(websocket)
                    if peer_name and peer_name != name:
                        # One name per connection: the old one is let go
                        await self._release(peer_name, websocket)
                    peer_name = name
                    await websocket.send(json.dumps({"type": "registered", "name": name}))
                    logger.info(f"Peer registered: {name} ({client_ip})")

                    await self._deliver_unread(websocket, name, identity.peer_name)

                elif msg_type == "ping":
                    if peer_name:
                        self.registry.update_ping(peer_name)
                    await websocket.send(json.dumps({"type": "pong"}))

                elif msg_type == "watch":
                    watched = message.get("peer")
                    if not isinstance(watched, str) or not watched:
                        await self._send_error(websocket, "'watch' needs a 'peer'")
                        continue
                    # Watching a name reads its messages: only one's own.
                    # Replies to the user are read with the observer token
                    reason = self.roles.watch_refusal(identity, watched)
                    if reason:
                        await refuse(reason, f"'{watched}' may not be watched with this token", msg_type, name=watched)
                        continue
                    # Before the watcher is registered: the store compares it with the stored times
                    since = message.get("since")
                    if since is not None and not isinstance(since, str):
                        await self._send_error(websocket, "'watch' needs a 'since' that is a string")
                        continue
                    session = message.get("session")
                    if session and (identity.credential, session) in self._watcher_sessions.values():
                        await websocket.send(json.dumps({"type": "already_watching", "peer": watched}))
                        continue
                    held = [name for name, sockets in self._watchers.items() if websocket in sockets]
                    if watched not in held and len(held) >= MAX_WATCHES_PER_CONNECTION:
                        await refuse(
                            "too_many_watches", f"At most {MAX_WATCHES_PER_CONNECTION} watches on a connection",
                            msg_type, name=watched, limit=MAX_WATCHES_PER_CONNECTION,
                        )
                        continue
                    self._watchers.setdefault(watched, set()).add(websocket)
                    if session:
                        self._watcher_sessions[websocket] = (identity.credential, session)
                    await websocket.send(json.dumps({"type": "watching", "peer": watched}))
                    # A message that came after the session last read, while
                    # no watcher ran, wakes the session at once
                    missed = await self.store.latest_to_since(
                        watched, since, self.roles.owner(watched), visible=functools.partial(self._may_read, watched),
                    ) if since else None
                    if missed:
                        await websocket.send(json.dumps({**missed, "type": "message"}))

                elif msg_type == "list_peers":
                    # An observer sees everyone; a peer, before it registers, asks as its token's name
                    viewer = None if role == OBSERVER else (peer_name or identity.peer_name or "")
                    peers, restricted = self._peer_list(viewer)
                    await websocket.send(json.dumps({
                        "type": "peer_list", "peers": peers, "restricted_peers": restricted, **_request_id(message),
                    }))

                elif msg_type == "observe":
                    self.observers.add(websocket)
                    await websocket.send(json.dumps({"type": "observing"}))
                    logger.info(f"Observer connected ({client_ip})")

                elif msg_type == "history_all":
                    since, limit = message.get("since"), message.get("limit")
                    if since is not None and not isinstance(since, str):
                        await self._send_error(websocket, "'history_all' needs a 'since' that is a string")
                        continue
                    if not since or not _valid_limit(limit, HISTORY_ALL_MAX_LIMIT):
                        await self._send_error(
                            websocket, f"'history_all' needs 'since' and a 'limit' of 1 to {HISTORY_ALL_MAX_LIMIT}"
                        )
                        continue
                    before = message.get("before")
                    if before is not None and not isinstance(before, str):
                        await self._send_error(websocket, "'history_all' needs a 'before' that is a time")
                        continue
                    before_id = message.get("before_id")
                    if before_id is not None and not isinstance(before_id, str):
                        await self._send_error(websocket, "'history_all' needs a 'before_id' that is a message id")
                        continue
                    try:
                        history = await self.store.history_all(since, before, limit, before_id)
                    except LookupError:
                        await self._send_error(
                            websocket, "'history_all' does not know 'before_id'; send 'before' with it"
                        )
                        continue
                    await websocket.send(json.dumps({"type": "history_all", "messages": history}))

                elif msg_type == "user_send":
                    sender = user_sender(message.get("as"))
                    recipients = valid_recipients(message.get("to"))
                    if sender is None or recipients is None:
                        await self._send_error(
                            websocket,
                            "'user_send' needs 'as' (letters, digits, . _ -) and 'to' (a list of peer names or \"*\")",
                        )
                        continue
                    content = message.get("content", "")
                    if not isinstance(content, str):
                        await self._send_error(websocket, "'user_send' needs 'content' that is a string")
                        continue
                    sent = []
                    for recipient in recipients:
                        if recipient != "*" and not self.roles.can_talk(sender, recipient):
                            sent.append({
                                "to": recipient, "id": None, "online": False,
                                "code": "not_allowed", "error": NOT_ALLOWED_ERROR.format(name=recipient),
                            })
                            continue
                        routed = await self._route_message(
                            {"to": recipient, "content": content}, sender
                        )
                        if routed is None:
                            sent.append({
                                "to": recipient, "id": None, "online": False,
                                "code": "recipient_queue_full", "error": QUEUE_FULL_ERROR.format(name=recipient),
                            })
                            continue
                        stored, online = routed
                        sent.append({"to": recipient, "id": stored["id"], "online": online})
                    await websocket.send(json.dumps({"type": "user_sent", "sent": sent}))
                    logger.info(f"{sender} sent to {', '.join(recipients)} ({client_ip})")

                elif peer_name is None:
                    await self._send_error(websocket, f"'{msg_type}' needs 'register' first")

                elif msg_type == "message":
                    to_peer = message.get("to")
                    if not isinstance(to_peer, str) or not to_peer:
                        await self._send_error(websocket, "'message' needs a 'to'")
                        continue
                    if not isinstance(message.get("content", ""), str):
                        await self._send_error(websocket, "'message' needs 'content' that is a string")
                        continue
                    if is_reserved_name(to_peer) and not is_user_recipient(to_peer):
                        await refuse("reserved_name", f"'{to_peer}' is not a peer", msg_type, name=to_peer)
                        continue
                    # Before anything is stored; the same answer whether the name exists or not
                    if to_peer != "*" and not self.roles.can_talk(peer_name, to_peer):
                        await refuse("not_allowed", NOT_ALLOWED_ERROR.format(name=to_peer), msg_type, name=to_peer)
                        continue
                    if await self._route_message(message, peer_name) is None:
                        # _route_message logged the refusal with its sizes
                        await refuse(
                            "recipient_queue_full", QUEUE_FULL_ERROR.format(name=to_peer), msg_type, log=False
                        )

                elif msg_type == "set_state":
                    state = message.get("state")
                    if state not in PEER_STATES:
                        await self._send_error(websocket, f"'set_state' needs a state out of {PEER_STATES}")
                        continue
                    detail = message.get("detail", "")
                    if not isinstance(detail, str):
                        await self._send_error(websocket, "'detail' must be a string")
                        continue
                    await self._set_state(peer_name, state, detail[:MAX_PEER_FIELD])

                elif msg_type == "set_status":
                    peer = self.registry.get(peer_name)
                    status = message.get("status", "")
                    if not isinstance(status, str):
                        await self._send_error(websocket, "'status' must be a string")
                    elif peer:
                        peer.status = status[:MAX_PEER_FIELD]

                elif msg_type == "notify_when_idle":
                    watched = message.get("peer")
                    if not isinstance(watched, str) or not 0 < len(watched) <= MAX_NAME_LENGTH:
                        await self._send_error(websocket, "'notify_when_idle' needs a 'peer'")
                        continue
                    if not await self._subscribe_idle(peer_name, watched):
                        await refuse(
                            "too_many_subscriptions",
                            f"At most {MAX_IDLE_SUBSCRIPTIONS_PER_PEER} notify_when_idle subscriptions at once",
                            msg_type, name=watched, limit=MAX_IDLE_SUBSCRIPTIONS_PER_PEER,
                        )

                elif msg_type == "history":
                    limit = message.get("limit", HISTORY_DEFAULT_LIMIT)
                    if not _valid_limit(limit, HISTORY_MAX_LIMIT):
                        await refuse(
                            "invalid_limit",
                            f"'history' needs a 'limit' of 1 to {HISTORY_MAX_LIMIT} (a whole number)",
                            msg_type, limit=repr(limit)[:40],
                        )
                        continue
                    other = message.get("peer", "")
                    if other is not None and not isinstance(other, str):
                        await self._send_error(websocket, "'history' needs a 'peer' that is a name")
                        continue
                    history = await self.store.get_history(
                        peer_name, other, limit,
                        machine=self.roles.owner(peer_name),
                        with_sessions=isinstance(other, str) and self.roles.is_machine(other),
                    )
                    history = [m for m in history if self._in_history(peer_name, m)]
                    await websocket.send(json.dumps({
                        "type": "history",
                        "peer": other,
                        "messages": history,
                        **_request_id(message),
                    }))

        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            # None when an auth reload revoked it: its row is cleared and stays so
            held = self._connections.pop(websocket, None)
            self._plain_connections.discard(websocket)
            for connections in (*self._watchers.values(), *self._standby.values()):
                connections.discard(websocket)
            for name in [name for name, sockets in self._watchers.items() if not sockets]:
                del self._watchers[name]
            self._watcher_sessions.pop(websocket, None)
            self.observers.discard(websocket)
            logger.info(f"Connection closed: {peer_name or client_ip}")
            if peer_name:
                await self._release(peer_name, websocket)
            if held:
                self.transport.closed(identity.credential, transport, self._plain_open(identity.credential))

    def _plain_open(self, credential: str) -> int:
        """How many ws:// connections of this credential are open now."""
        return sum(self._connections[ws][1].credential == credential
                   for ws in self._plain_connections if ws in self._connections)

    def _over_connection_limit(self, digest: str, identity: Identity) -> str | None:
        """Why one more connection of this token is refused, None if it may stay.

        The shared token is many machines' at once, so only the total applies to it.
        """
        total = self.limits.max_connections
        if total and len(self._connections) >= total:
            return "too_many_connections"
        per_token = self.limits.max_connections_per_token
        if per_token and not identity.shared \
                and sum(held == digest for held, _ in self._connections.values()) >= per_token:
            return "too_many_connections_for_token"
        return None

    async def _release(self, name: str, websocket: ServerConnection) -> None:
        """Unregister name if this connection still holds it."""
        current = self.registry.get(name)
        if current and current.websocket is websocket:
            await self.registry.unregister(name)

    def _drop_idle_subscriptions(self, subscriber: str) -> None:
        """End every notify_when_idle subscription of subscriber (its connection is gone)."""
        for watched in list(self._idle_subscribers):
            self._idle_subscribers[watched].discard(subscriber)
            if not self._idle_subscribers[watched]:
                del self._idle_subscribers[watched]

    async def _send_error(self, websocket: ServerConnection, error: str) -> None:
        await websocket.send(json.dumps({"type": "error", "error": error}))

    async def _set_state(self, name: str, state: str, detail: str) -> None:
        """Record a peer's state; done or waiting fires its subscriptions."""
        peer = self.registry.get(name)
        if peer is None:
            return
        peer.state, peer.state_detail, peer.state_since = state, detail, utc_now().isoformat()
        if state == "busy":
            return
        if state == "idle":
            notice = IDLE_NOTICE.format(name=name)
        elif self.roles.restriction_of(name) is not None:
            notice = RESTRICTED_WAITING_NOTICE.format(name=name)
        else:
            notice = WAITING_NOTICE.format(name=name, detail=detail)
        # Asked by the machine's name: its first session to be done answers
        # One who may not see this session keeps waiting: a sibling it may see can still answer
        subscribers: set[str] = set()
        for watched in {name, self.roles.owner(name) or name}:
            waiting = self._idle_subscribers.get(watched, set())
            ready = {subscriber for subscriber in waiting if self.roles.can_talk(subscriber, name)}
            subscribers |= ready
            waiting -= ready
            if not waiting:
                self._idle_subscribers.pop(watched, None)
        for subscriber in subscribers:
            await self._route_message({"to": subscriber, "content": notice}, BRIDGE_SENDER)

    async def _subscribe_idle(self, subscriber: str, watched: str) -> bool:
        """Notify subscriber once when watched is done; at once if it already is.

        False, with nothing changed, when subscriber already holds
        MAX_IDLE_SUBSCRIPTIONS_PER_PEER: each would otherwise stay until a
        name that may never exist goes idle.
        """
        # A name the subscriber may not see is taken like one nobody has: kept, never fires
        idle = next((peer for peer in self._addressed(watched)
                     if peer.state == "idle" and self.roles.can_talk(subscriber, peer.name)), None)
        if idle:
            await self._route_message({"to": subscriber, "content": IDLE_NOTICE.format(name=idle.name)}, BRIDGE_SENDER)
            return True
        subscribers = self._idle_subscribers.get(watched, set())
        if subscriber not in subscribers:
            held = sum(subscriber in subs for subs in self._idle_subscribers.values())
            if held >= MAX_IDLE_SUBSCRIPTIONS_PER_PEER:
                return False
        self._idle_subscribers.setdefault(watched, set()).add(subscriber)
        return True

    def _addressed(self, name: str) -> list[Peer]:
        """The registered peers a name stands for.

        A session's name, or any name of the shared token, is that one peer.
        A name enrolled in auth.peers is the machine: every session registered
        under it, "<name>:<label>", and a 0.1.8 client holding the bare name.
        Before 0.2.0 a machine had one session, so its name reached "the"
        session; no session holds it now, and a message to it must not wait
        for one that never comes.
        """
        if self.roles.is_machine(name):
            return [peer for peer in self.registry.all() if self.roles.owner(peer.name) == name]
        target = self.registry.get(name)
        return [target] if target else []

    async def _route_message(self, message: dict, from_peer: str) -> tuple[dict, bool] | None:
        """Deliver a message; direct messages to offline peers wait in the store.

        A broadcast ("*") reaches the peers online right now. Waiting for
        offline peers would need delivery tracking per recipient, and a
        broadcast is about the present ("is anyone using GPU 2?"). A message
        to a user counts as delivered at once: users read along as
        observers and never register, so it must not pile up as unread.

        A message to a machine's name reaches every session of it that is
        online, except the session that sent it; with none online it waits
        for the first one to register. A peer writing to its own name gets
        the message back and nobody else does (deploy's round-trip check).

        Returns the stored message and whether a recipient was online, or
        None (logged) when the offline recipient's queue is full.
        """
        to_peer = message["to"]
        direct = to_peer != "*"
        delivered = to_peer == "*" or is_user_name(to_peer)
        if not delivered and not self._recipients(to_peer, from_peer) \
                and await self._queue_full(to_peer, from_peer, message):
            return None
        # A direct message is stored unread and marked delivered only once its
        # send returns: a holder whose socket closed before the heartbeat
        # noticed gets it as unread on its next register. It is in flight from
        # before the insert, so a registration replay running meanwhile does
        # not send it as unread too
        msg_id = str(uuid.uuid4())
        if direct:
            self._in_flight.add(msg_id)
        try:
            outgoing = await self.store.store(
                from_peer,
                to_peer,
                message.get("content", ""),
                message.get("context"),
                delivered=delivered,
                group=self.roles.sender_group(from_peer),
                max_stored_per_group=self.limits.stored_per_machine,
                msg_id=msg_id,
            )
            payload = json.dumps({**outgoing, "type": "message"})
            # Who is online is decided after the insert: a peer that registered
            # during the awaits above may have replayed without this row. No
            # await from here to the discard when nobody is, so a replay either
            # finds the row or its peer is in this list
            recipients = self._recipients(to_peer, from_peer)
            marked = False
            for peer in recipients:
                sent = await self._send_to(peer, payload)
                if not sent and direct:
                    # The holder may have been replaced while the send was pending; the new
                    # one's replay skipped this in-flight row, so it gets it now, once
                    current = self.registry.get(peer.name)
                    if current is not None and current is not peer \
                            and getattr(current.websocket, "state", None) is State.OPEN:
                        sent = await self._send_to(current, payload)
                if sent and direct and not marked:
                    # To a machine: delivered once any of its sessions has it
                    await self.store.mark_delivered([outgoing["id"]])
                    marked = True
        finally:
            self._in_flight.discard(msg_id)
        await self._notify_watchers(to_peer, from_peer, payload)
        return outgoing, bool(recipients)

    def _recipients(self, to_peer: str, from_peer: str) -> list[Peer]:
        """The peers a message goes to live, as of now.

        A holder whose socket is already closed counts as offline (queue caps apply).
        """
        if to_peer == "*":
            return [p for p in self.registry.all() if p.name != from_peer and self.roles.can_talk(from_peer, p.name)]
        return [
            p for p in self._addressed(to_peer)
            if (p.name == to_peer if to_peer == from_peer else p.name != from_peer)
            and self.roles.can_talk(from_peer, p.name)
            and getattr(p.websocket, "state", None) is State.OPEN
        ]

    async def _queue_full(self, to_peer: str, from_peer: str, message: dict) -> bool:
        """Whether one more message would push the offline recipient past its queue caps.

        A sender (every name of its token) still under its reserve gets in
        even then: one that fills the queue cannot shut the others out.
        """
        context = message.get("context")
        size = len(str(message.get("content", "")).encode()) + (len(json.dumps(context).encode()) if context else 0)
        count, queued = await self.store.unread_size(to_peer)
        if count + 1 <= self.limits.max_unread_per_peer and queued + size <= self.limits.max_unread_bytes_per_peer:
            return False
        reserved_count, reserved_bytes = self.limits.unread_reserve
        own_count, own_bytes = await self.store.unread_size(to_peer, self.roles.sender_group(from_peer))
        if own_count + 1 <= reserved_count and own_bytes + size <= reserved_bytes:
            return False
        log_refusal(
            "recipient_queue_full", peer=from_peer, recipient=to_peer, queued=count, queued_bytes=queued,
            bytes=size, max_count=self.limits.max_unread_per_peer, max_bytes=self.limits.max_unread_bytes_per_peer,
        )
        return True

    async def _deliver_unread(self, websocket: ServerConnection, name: str, machine: str | None = None) -> None:
        """Send what waited for name in frames the client accepts, each marked once it is sent.

        What waited for the machine (the token's enrolled name) goes to its
        first session to register. A send that fails leaves the rest unread:
        what was for the session's own name waits for its next registration,
        what was for the machine goes to a sibling session that is online.
        """
        try:
            await self._replay(websocket, name, machine)
        except websockets.exceptions.ConnectionClosed:
            if machine:
                await self._replay_to_sibling(machine, websocket)
            raise

    async def _replay(self, websocket: ServerConnection, name: str, machine: str | None) -> None:
        """Send and mark what waits for name and its machine; ConnectionClosed if the send fails."""
        if not machine:
            await self._send_unread(websocket, name, await self.store.get_unread(name))
            return
        # Read, send and mark under the machine's lock: a sibling that read the
        # same rows before this one marked them would send them a second time
        async with self._replay_locks.setdefault(machine, asyncio.Lock()):
            # Both names in one read: a second one would let a send that the
            # first read saw end in between, and its message go out twice
            await self._send_unread(websocket, name, await self.store.get_unread(name, machine))

    def _may_read(self, name: str, message: dict) -> bool:
        """Whether a stored message addressed to name (or to everyone) may still be sent to it.

        Judged by auth.allow as it is now. A restricted name gets nothing stored before its cut-off and no
        stored Bridge notice, whose text names a peer that was permitted then and may not be now.
        """
        sender = message["from"]
        restriction = self.roles.restriction_of(name)
        if restriction is None:
            return self.roles.can_talk(sender, name)
        since = self._restricted_since.get(restriction)
        return since is not None and sender != BRIDGE_SENDER and message["timestamp"] >= since \
            and self.roles.can_talk(sender, name)

    def _in_history(self, name: str, message: dict) -> bool:
        """_may_read for name's history, which holds what was sent under the name as well."""
        if message["from"] != name:
            return self._may_read(name, message)
        restriction, to_peer = self.roles.restriction_of(name), message["to"]
        if restriction is not None:
            since = self._restricted_since.get(restriction)
            if since is None or message["timestamp"] < since:
                return False
        return to_peer == "*" or self.roles.can_talk(name, to_peer)

    async def _send_unread(self, websocket: ServerConnection, name: str, waiting: list[dict]) -> None:
        # A row being sent live right now (see _route_message) is not sent as unread too.
        # A row name may not read stays unread: a sibling session may, or a later auth.allow
        readable = [m for m in waiting if m["id"] not in self._in_flight and self._may_read(name, m)]
        for chunk in _unread_chunks(readable):
            await websocket.send(json.dumps({"type": "unread", "messages": chunk}))
            await self.store.mark_delivered([m["id"] for m in chunk])

    async def _replay_to_sibling(self, machine: str, failed: ServerConnection) -> None:
        """What still waits for the machine goes to one of its other online sessions.

        Without this it would wait for the next registration, with a sibling
        online the whole time. With none online it stays unread.
        """
        for peer in self._addressed(machine):
            if peer.websocket is failed or getattr(peer.websocket, "state", None) is not State.OPEN:
                continue
            try:
                await self._replay(peer.websocket, peer.name, machine)
            except websockets.exceptions.ConnectionClosed:
                continue
            logger.info(f"Waiting messages for {machine} went to {peer.name}: the session they were sent to broke")
            return

    async def _notify_watchers(self, to_peer: str, from_peer: str, payload: str) -> None:
        """Tell the watchers of every recipient that a message arrived."""
        if to_peer == "*":
            watched = [name for name in self._watchers if name != from_peer]
        elif self.roles.is_machine(to_peer) and to_peer != from_peer:
            # Like the message itself: every session of the machine but the sender
            watched = [name for name in self._watchers if self.roles.owner(name) == to_peer and name != from_peer]
        else:
            watched = [to_peer]
        for name in watched:
            if not self.roles.can_talk(from_peer, name):
                continue
            for watcher in list(self._watchers.get(name, ())):
                try:
                    await watcher.send(payload)
                except websockets.exceptions.ConnectionClosed:
                    self._watchers.get(name, set()).discard(watcher)

    async def _send_to(self, peer: Peer, payload: str) -> bool:
        """Send to one peer; False when its connection turned out closed."""
        try:
            await peer.websocket.send(payload)
        except websockets.exceptions.ConnectionClosed:
            logger.warning(f"Could not deliver to {peer.name}: connection closed")
            return False
        return True

    def _peer_list(self, viewer: str | None = None) -> tuple[list[dict], list[dict]]:
        """Who is online, as (peers, restricted peers), cut to fit one frame.

        viewer: only those it may talk to (None: everyone, for observers, all in peers). Restricted peers
        other than the viewer's own sessions go in the second list: a client resolves a short name among
        peers only, so a label a restricted peer chose is never taken for someone else's name. A client
        from before this does not see them there, and so cannot get it wrong.
        """
        own = None if viewer is None else self.roles.restriction_of(viewer)
        peers: list[dict] = []
        restricted: list[dict] = []
        for p in self.registry.all():
            if viewer is not None and not self.roles.can_talk(viewer, p.name):
                continue
            apart = viewer is not None and self.roles.restriction_of(p.name) not in (None, own)
            (restricted if apart else peers).append({
                "name": p.name,
                "ip": p.ip,
                "connected_at": p.connected_at,
                "state": p.state,
                "state_detail": p.state_detail,
                "state_since": p.state_since,
                "status": p.status,
            })
        _fit_peer_list(peers, restricted)
        return peers, restricted

    def _too_many_sessions(self, name: str, websocket: ServerConnection) -> bool:
        restriction = self.roles.restriction_of(name)
        return restriction is not None and sum(
            self.roles.restriction_of(p.name) == restriction and p.name != name and p.websocket is not websocket
            for p in self.registry.all()
        ) >= MAX_RESTRICTED_SESSIONS

    async def _announce_joined(self, peer: Peer) -> None:
        payload = json.dumps({"type": "peer_joined", "peer": {"name": peer.name, "ip": peer.ip}})
        for other in self.registry.all():
            if other.name != peer.name and self.roles.can_talk(other.name, peer.name):
                await self._send_to(other, payload)
        await self.observers.peers_changed(self._peer_list()[0])

    async def _handle_left(self, peer: Peer) -> None:
        # Every way a name leaves (close, a second name, heartbeat, timeout) passes here
        self._drop_idle_subscriptions(peer.name)
        await self._announce_left(peer)
        await self._offer_name(peer.name)

    async def _announce_left(self, peer: Peer) -> None:
        payload = json.dumps({"type": "peer_left", "peer": peer.name})
        for other in self.registry.all():
            if self.roles.can_talk(other.name, peer.name):
                await self._send_to(other, payload)
        await self.observers.peers_changed(self._peer_list()[0])

    async def _offer_name(self, name: str) -> None:
        """Tell the standby connections of a name that it is free.

        Each answers with a standby register; the first one gets the name,
        the others stay on standby.
        """
        payload = json.dumps({"type": "name_free", "name": name})
        for connection in list(self._standby.get(name, ())):
            try:
                await connection.send(payload)
            except websockets.exceptions.ConnectionClosed:
                self._standby[name].discard(connection)

    async def _heartbeat_loop(self) -> None:
        """Drop peers whose connection is dead or that stopped pinging."""
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            for peer in self.registry.all():
                try:
                    await peer.websocket.send(json.dumps({"type": "ping"}))
                except websockets.exceptions.ConnectionClosed:
                    logger.info(f"Connection dead: {peer.name}")
                    await self.registry.unregister(peer.name)
            for name in await self.registry.cleanup_stale():
                logger.info(f"Peer timed out: {name}")

    async def _history_cleanup_loop(self) -> None:
        """Delete messages older than history_days, at start and then daily."""
        while True:
            deleted = await self.store.delete_older_than(self.history_days)
            logger.info(f"History cleanup: {deleted} messages older than {self.history_days} days deleted")
            await asyncio.sleep(HISTORY_CLEANUP_SECONDS)
