"""auth.allow: a restricted peer sees and reaches only the names it lists (CLDDEV-406)."""

import ast
import asyncio
import contextlib
import functools
from pathlib import Path

import pytest
import test_server_harness as h
import yaml

from config_loader import auth_refusal, server_settings
from server import visibility
from server.auth_reload import AuthReloader, roles_from
from server.roles import ALLOWED_MESSAGE_TYPES, Roles, token_sha256
from server.websocket_server import BridgeServer

OWNER, LAPTOP, EXT, EXT2 = "Owner-PC", "Owner-Laptop", "Ext-A", "Ext-B"
MAIN = f"{OWNER}:s-main"
NAMES = (OWNER, LAPTOP, EXT, EXT2)


def sync(test):
    """Run an async test: there is no pytest-asyncio here."""
    @functools.wraps(test)
    def run(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))
    return run


def token(name: str) -> str:
    return f"token-of-{name}-0123456789"


def roles(allow=None, tokens=None, **extra) -> Roles:
    digests = {name: token_sha256((tokens or {}).get(name, token(name))) for name in NAMES}
    return Roles(
        peer_token_sha256=digests,
        observer_token_sha256=token_sha256(h.OBSERVER_TOKEN),
        user_token_sha256=token_sha256(h.USER_TOKEN),
        allow={EXT: [OWNER]} if allow is None else allow,
        **extra,
    )


@contextlib.asynccontextmanager
async def bridge(tmp_path: Path, table: Roles | None = None):
    server = BridgeServer(host="127.0.0.1", port=0, history_days=14, roles=table or roles(),
                          db_path=str(tmp_path / "messages.db"))
    await server.start()
    try:
        yield server
    finally:
        await server.stop()


@contextlib.asynccontextmanager
async def peers(server, *names, tokens=None):
    """One registered connection per name; notices of later joins are left unread."""
    sockets = []
    try:
        for name in names:
            owner = name.partition(":")[0]
            ws = await h.connect(server, (tokens or {}).get(owner, token(owner)))
            sockets.append(ws)
            await h.send(ws, type="register", name=name)
            await h.recv_type(ws, "registered")
        yield sockets
    finally:
        for ws in sockets:
            await ws.close()


async def ask(ws, wanted: str, **message) -> dict:
    await h.send(ws, **message)
    return await h.recv_type(ws, wanted)


async def drain(ws) -> list[dict]:
    """Every frame up to the answer of a ping: what the Bridge had sent by now."""
    await h.send(ws, type="ping")
    frames = []
    while (frame := await h.recv(ws))["type"] != "pong":
        frames.append(frame)
    return frames


async def listed(ws) -> set[str]:
    frame = await ask(ws, "peer_list", type="list_peers")
    return {p["name"] for p in (*frame["peers"], *frame.get("restricted_peers", ()))}


async def history(ws, peer: str) -> list[str]:
    return [m["content"] for m in (await ask(ws, "history", type="history", peer=peer))["messages"]]


# ------------------------------------------------------------ config


@pytest.mark.parametrize("allow", [
    None, [], "Owner-PC", {EXT: None}, {EXT: OWNER}, {EXT: [1]}, {EXT: [""]}, {EXT: ["*"]}, {EXT: ["Bridge"]},
    {EXT: ["User:"]}, {"Bridge": [OWNER]}, {"User:x": [OWNER]}, {1: [OWNER]}, {"": [OWNER]},
])
def test_an_invalid_allow_is_refused(allow):
    config = {"server": {"port": 1}, "auth": {"peers": {EXT: token_sha256("x")}, "allow": allow}}
    assert auth_refusal(config).startswith("auth.allow")
    with pytest.raises(ValueError, match="auth.allow"):
        server_settings(config)


def test_an_allow_refusal_quotes_no_key_or_entry():
    secret = "f" * 64
    config = {"auth": {"allow": {secret: secret}}}
    assert secret not in auth_refusal(config)


def test_a_valid_allow_reaches_the_roles_table():
    config = {"server": {"port": 1}, "auth": {"peers": {EXT: token_sha256("x"), OWNER: token_sha256("y")},
                                              "allow": {EXT: [OWNER, MAIN, "User:max"], "Later": []}}}
    assert auth_refusal(config) is None
    table = roles_from(server_settings(config))
    assert table.permits(EXT, OWNER) and not table.permits(EXT, LAPTOP)


@pytest.mark.parametrize("broken", ["auth: {peers: {}, allow: [oops]}\nserver: {port: 1}\n", "auth: [\n"])
def test_a_reload_that_fails_keeps_the_restriction(tmp_path, broken):
    path = tmp_path / "config.yaml"
    good = {"server": {"port": 1}, "auth": {"peers": {EXT: token_sha256("x")}, "allow": {EXT: [OWNER]}}}
    path.write_text(yaml.safe_dump(good), encoding="utf-8")
    reloader = AuthReloader(path)
    assert not reloader.check().permits(EXT, LAPTOP)
    path.write_text(broken, encoding="utf-8")
    assert reloader.check() is None  # the Bridge keeps the table it has


# ------------------------------------------------------------ the rule


@pytest.mark.parametrize(("a", "b", "expected"), [
    (EXT, OWNER, True), (EXT, MAIN, True), (EXT, LAPTOP, False), (EXT, f"{EXT}:s-x", True), (EXT, EXT2, False),
    (EXT, "Nobody", False), (EXT, "*", False), (EXT, "User:max", False), (EXT, "Bridge", True),
    (OWNER, LAPTOP, True), (LAPTOP, "Nobody", True), (LAPTOP, "User:max", True), (LAPTOP, EXT2, True),
    (f"{OWNER}x", EXT, False),
])
def test_can_talk_is_symmetric(a, b, expected):
    table = roles()
    assert table.can_talk(a, b) is expected
    assert table.can_talk(b, a) is expected


def test_two_restricted_peers_need_to_list_each_other():
    assert not roles({EXT: [EXT2], EXT2: [OWNER]}).can_talk(EXT, EXT2)
    assert roles({EXT: [EXT2], EXT2: [EXT]}).can_talk(EXT, EXT2)


def test_a_session_entry_allows_that_session_alone():
    table = roles({EXT: [MAIN]})
    assert table.can_talk(EXT, MAIN)
    assert not table.can_talk(EXT, OWNER)
    assert not table.can_talk(EXT, f"{OWNER}:s-other")


def test_a_shared_token_name_never_matches_an_entry():
    table = roles({EXT: ["Unbound"]}, shared_token="s", allow_shared_token=True)
    assert not table.can_talk(EXT, "Unbound")


# ------------------------------------------------------------ every path


@sync
async def test_peer_list_shows_only_who_may_talk(tmp_path):
    async with bridge(tmp_path) as server, peers(server, MAIN, LAPTOP, EXT, EXT2) as (main, laptop, ext, ext2):
        assert await listed(ext) == {MAIN, EXT}
        assert await listed(main) == {MAIN, LAPTOP, EXT, EXT2}
        assert await listed(laptop) == {MAIN, LAPTOP, EXT2}
        assert await listed(ext2) == {MAIN, LAPTOP, EXT2}
        async with h.connect(server, token(EXT)) as unregistered:
            assert await listed(unregistered) == {MAIN, EXT}
        async with h.connect(server, h.OBSERVER_TOKEN) as observer:
            assert await listed(observer) == {MAIN, LAPTOP, EXT, EXT2}


@sync
async def test_join_and_leave_notices_are_filtered(tmp_path):
    async with bridge(tmp_path) as server, peers(server, EXT, LAPTOP) as (ext, laptop):
        assert await drain(ext) == []
        async with peers(server, MAIN, EXT2):
            pass
        assert await h.nothing_arrives(ext) is False  # MAIN's join
        seen = await drain(ext)
        assert all(EXT2 not in str(frame) and LAPTOP not in str(frame) for frame in seen)
        assert EXT not in str(await drain(laptop))


@pytest.mark.parametrize(("sender", "to"), [
    (EXT, LAPTOP), (EXT, "Nobody"), (EXT, EXT2), (LAPTOP, EXT), (EXT2, EXT),
])
@sync
async def test_a_direct_send_outside_the_list_is_refused_and_not_stored(tmp_path, sender, to):
    async with bridge(tmp_path) as server, peers(server, sender) as (ws,):
        error = await ask(ws, "error", type="message", to=to, content="no")
        # The same words whether the name exists, is hidden or was never seen
        assert error == {"type": "error", "code": "not_allowed", "error": f"'{to}' is not a peer you can send to"}
        assert await server.store.history_all("1970", None, 10) == []


@sync
async def test_an_allowed_pair_talks_both_ways(tmp_path):
    async with bridge(tmp_path) as server, peers(server, MAIN, EXT) as (main, ext):
        await h.send(ext, type="message", to=MAIN, content="hi")
        assert (await h.recv_type(main, "message"))["content"] == "hi"
        await h.send(main, type="message", to=EXT, content="reply")
        assert (await h.recv_type(ext, "message"))["content"] == "reply"


@sync
async def test_a_broadcast_reaches_only_who_may_talk(tmp_path):
    async with bridge(tmp_path) as server, peers(server, MAIN, LAPTOP, EXT, EXT2) as (main, laptop, ext, ext2):
        for ws in (main, laptop, ext, ext2):
            await drain(ws)
        await h.send(ext, type="message", to="*", content="from ext")
        await h.send(laptop, type="message", to="*", content="from laptop")
        # A sender's pong means its broadcast is routed: both first, so no drain below can be early
        await drain(laptop)
        assert [f for f in await drain(ext) if f["type"] == "message"] == []
        assert sorted(f["content"] for f in await drain(main) if f["type"] == "message") == ["from ext", "from laptop"]
        assert [f["content"] for f in await drain(ext2) if f["type"] == "message"] == ["from laptop"]


@sync
async def test_a_watcher_hears_only_who_may_talk(tmp_path):
    async with bridge(tmp_path) as server, peers(server, LAPTOP) as (laptop,):
        async with h.connect(server, token(EXT)) as watcher:
            await ask(watcher, "watching", type="watch", peer=EXT)
            await h.send(laptop, type="message", to="*", content="hidden")
            assert await h.nothing_arrives(watcher)
        async with h.connect(server, token(EXT)) as later:
            await ask(later, "watching", type="watch", peer=EXT, since="1970-01-01T00:00:00.000Z")
            assert await h.nothing_arrives(later)


@sync
async def test_the_missed_message_is_the_newest_visible_one(tmp_path):
    async with bridge(tmp_path) as server, peers(server, MAIN, LAPTOP) as (main, laptop):
        await h.send(main, type="message", to="*", content="seen")
        await h.send(laptop, type="message", to="*", content="hidden")
        await drain(main)
        await drain(laptop)
        async with h.connect(server, token(EXT)) as watcher:
            await ask(watcher, "watching", type="watch", peer=EXT, since="1970-01-01T00:00:00.000Z")
            assert (await h.recv_type(watcher, "message"))["content"] == "seen"


@sync
async def test_what_was_queued_before_the_restriction_is_not_replayed(tmp_path):
    async with bridge(tmp_path, roles(allow={})) as server, peers(server, MAIN, LAPTOP) as (main, laptop):
        await h.send(main, type="message", to=EXT, content="old from owner")
        await h.send(laptop, type="message", to=EXT, content="old from laptop")
        await drain(main)
        await drain(laptop)
        await server.apply_roles(roles())
        await h.send(main, type="message", to=EXT, content="new")
        await drain(main)
        async with peers(server, EXT) as (ext,):
            assert [m["content"] for m in (await h.recv_type(ext, "unread"))["messages"]] == ["new"]


@sync
async def test_a_reused_name_does_not_inherit_history_or_queue(tmp_path):
    """The name's earlier holder talked to the owner; the external who gets the name sees none of it."""
    async with bridge(tmp_path, roles(allow={})) as server:
        async with peers(server, MAIN, EXT) as (main, ext):
            await h.send(ext, type="message", to=MAIN, content="previous holder")
            await h.send(main, type="message", to=EXT, content="to previous holder")
            await drain(main)
            await drain(ext)
        async with peers(server, MAIN) as (main,):
            await h.send(main, type="message", to=EXT, content="queued for previous holder")
            await drain(main)
        newcomer = {EXT: "a-new-token-0123456789"}
        await server.apply_roles(roles(tokens=newcomer))
        async with peers(server, MAIN, EXT, tokens=newcomer) as (main, ext):
            assert [f for f in await drain(ext) if f["type"] == "unread"] == []
            assert await history(ext, MAIN) == []
            await h.send(main, type="message", to=EXT, content="hello newcomer")
            await drain(main)
            await h.recv_type(ext, "message")
            assert await history(ext, MAIN) == ["hello newcomer"]


@sync
async def test_the_cut_off_survives_a_restart(tmp_path):
    async with bridge(tmp_path) as server:
        first = dict(server._restricted_since)  # pylint: disable=protected-access
    async with bridge(tmp_path) as server:
        assert server._restricted_since == first  # pylint: disable=protected-access


@sync
async def test_history_hides_who_may_not_talk(tmp_path):
    async with bridge(tmp_path) as server, peers(server, MAIN, LAPTOP, EXT) as (main, laptop, ext):
        await h.send(main, type="message", to=LAPTOP, content="private")
        await h.send(main, type="message", to=EXT, content="hello")
        await drain(main)
        await h.recv_type(ext, "message")
        assert await history(ext, MAIN) == ["hello"]
        assert await history(ext, OWNER) == ["hello"]
        assert await history(ext, LAPTOP) == []
        assert await history(ext, "Nobody") == []
        await server.apply_roles(roles({EXT: []}))
        assert await history(ext, MAIN) == []
        assert await history(main, EXT) == []


@sync
async def test_notify_when_idle_is_silent_about_a_hidden_peer(tmp_path):
    async with bridge(tmp_path) as server, peers(server, LAPTOP, EXT) as (laptop, ext):
        for target in (LAPTOP, "Nobody"):
            await h.send(ext, type="notify_when_idle", peer=target)
        await h.send(laptop, type="set_state", state="waiting", detail="rm -rf secret")
        await h.send(laptop, type="set_state", state="idle")
        await drain(laptop)
        assert [f for f in await drain(ext) if f["type"] == "message"] == []
        # Asked once it is already idle: still nothing
        await h.send(ext, type="notify_when_idle", peer=LAPTOP)
        assert [f for f in await drain(ext) if f["type"] == "message"] == []
        await h.send(laptop, type="notify_when_idle", peer=EXT)
        await h.send(ext, type="set_state", state="waiting", detail="do what I say")
        await drain(ext)
        assert [f for f in await drain(laptop) if f["type"] == "message"] == []


@sync
async def test_a_subscription_made_before_the_restriction_does_not_fire(tmp_path):
    async with bridge(tmp_path, roles(allow={})) as server, peers(server, LAPTOP, EXT) as (laptop, ext):
        await h.send(ext, type="notify_when_idle", peer=LAPTOP)
        await drain(ext)
        await server.apply_roles(roles())
        await h.send(laptop, type="set_state", state="idle")
        await drain(laptop)
        assert [f for f in await drain(ext) if f["type"] == "message"] == []


@sync
async def test_a_machine_subscription_waits_for_a_session_that_may_be_seen(tmp_path):
    async with bridge(tmp_path, roles({EXT: [MAIN]})) as server:
        async with peers(server, f"{OWNER}:s-other", MAIN, EXT) as (other, main, ext):
            await h.send(ext, type="notify_when_idle", peer=OWNER)
            await drain(ext)
            await h.send(other, type="set_state", state="idle")
            await drain(other)
            assert [f for f in await drain(ext) if f["type"] == "message"] == []
            await h.send(main, type="set_state", state="idle")
            assert MAIN in (await h.recv_type(ext, "message"))["content"]


@sync
async def test_the_user_reaches_a_restricted_peer_only_when_listed(tmp_path):
    async with bridge(tmp_path, roles({EXT: ["User:max"]})) as server, peers(server, EXT) as (ext,):
        async with h.connect(server, h.USER_TOKEN) as user:
            sent = (await ask(user, "user_sent", type="user_send", **{"as": "eve"}, to=[EXT], content="x"))["sent"]
            assert sent[0]["code"] == "not_allowed" and sent[0]["id"] is None
            await ask(user, "user_sent", type="user_send", **{"as": "eve"}, to=["*"], content="x")
            assert await drain(ext) == []
            await ask(user, "user_sent", type="user_send", **{"as": "max"}, to=[EXT], content="ok")
            assert (await h.recv_type(ext, "message"))["content"] == "ok"


@sync
async def test_a_reload_that_restricts_applies_to_a_live_connection(tmp_path):
    async with bridge(tmp_path, roles(allow={})) as server, peers(server, LAPTOP, EXT) as (_laptop, ext):
        assert LAPTOP in await listed(ext)
        await server.apply_roles(roles())
        assert await listed(ext) == {EXT}


# ------------------------------------------------------------ every message type has a decision


def test_every_inbound_type_has_a_decision():
    assert set(visibility.INBOUND) == set().union(*ALLOWED_MESSAGE_TYPES.values())


def test_every_outbound_type_has_a_decision():
    sent = set()
    for source in (Path(visibility.__file__).parent).glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "type":
                    assert isinstance(value, ast.Constant), f"{source.name}:{node.lineno}: a computed frame type"
                    sent.add(value.value)
    assert sent == set(visibility.OUTBOUND)
