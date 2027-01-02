"""CLDDEV-272: listen address, per-token stored cap, connection limits, reserved offline queue, ASCII JSON lines."""

import test_server_harness as h

import asyncio
import json
import logging
import random
import sqlite3

import pytest
import websockets

from config_loader import listen_refusal, server_settings
from observer_client import jsonl
from server.limits import Limits
from server.main import build_server
from server.message_store import MessageStore, _from_group
from server.roles import Roles, SenderGroup, token_sha256


def _no_dns(host):
    raise AssertionError(f"looked up {host}")


# ---------------------------------------------------------------- listen address


@pytest.mark.parametrize("host", [
    "127.0.0.1", "127.5.0.1", "::1", "10.0.0.5", "172.16.3.1", "192.168.1.10", "100.64.0.1", "100.127.255.254",
    "fd7a:115c:a1e0::1", "fc00::1", "169.254.1.1", "fe80::1", "::ffff:10.0.0.1", ["127.0.0.1", "100.64.0.1"],
])
def test_private_addresses_may_be_listened_on(host):
    assert listen_refusal(host, _no_dns) is None


@pytest.mark.parametrize("host", [
    "0.0.0.0", "::", "0:0:0:0:0:0:0:0", "::ffff:0.0.0.0", "8.8.8.8", "100.128.0.1", "172.32.0.1", "2606:4700::1111",
    "::ffff:8.8.8.8", ["127.0.0.1", "0.0.0.0"], 7, "",
])
def test_every_interface_and_public_addresses_are_refused(host):
    assert listen_refusal(host, _no_dns)


@pytest.mark.parametrize(("addresses", "allowed"), [
    (["127.0.0.1", "::1"], True),
    (["100.64.0.9"], True),
    (["10.0.0.1", "8.8.8.8"], False),
    (["0.0.0.0"], False),
    ([], False),
])
def test_host_name_is_judged_by_what_it_resolves_to(addresses, allowed):
    assert (listen_refusal("bridge.example", lambda _: addresses) is None) is allowed


def test_unresolvable_host_name_is_refused():
    def fail(_):
        raise OSError("no such host")

    assert "cannot be resolved" in listen_refusal("nowhere.example", fail)


def _settings(**server):
    return server_settings({"server": {"port": 0, "tls": {"enabled": False}, **server}})


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "8.8.8.8"])
def test_bridge_is_not_built_on_a_public_address(tmp_path, host):
    with pytest.raises(ValueError, match="allow_public_listen"):
        build_server(_settings(host=host), db_path=str(tmp_path / "m.db"))


@pytest.mark.parametrize("host", ["0.0.0.0", "8.8.8.8"])
def test_override_builds_it_and_says_so(tmp_path, caplog, host):
    with caplog.at_level(logging.WARNING):
        server = build_server(_settings(host=host, allow_public_listen=True), db_path=str(tmp_path / "m.db"))
    assert server.host == host
    assert "public_listen_allowed" in caplog.text


@pytest.mark.parametrize("value", ["true", "yes", 1])
def test_override_must_be_a_boolean(value):
    with pytest.raises(ValueError, match="allow_public_listen"):
        _settings(allow_public_listen=value)


def test_settings_reach_the_bridge_limits(tmp_path):
    server = build_server(
        _settings(max_connections=5, max_connections_per_token=2, max_stored_per_machine=7,
                  max_unread_reserved_per_sender=3, max_unread_reserved_bytes_per_sender=99),
        db_path=str(tmp_path / "m.db"),
    )
    limits = server.limits
    assert (limits.max_connections, limits.max_connections_per_token) == (5, 2)
    assert (limits.stored_per_machine, limits.unread_reserve) == (7, (3, 99))


def test_derived_limits():
    assert Limits().stored_per_machine == 100_000
    assert Limits().unread_reserve == (20, 8 * 1024 * 1024 // 25)
    # A deliberate "no cap" per sender stays no cap
    assert Limits(max_stored_per_peer=0).stored_per_machine == 0
    # A queue too small to share out keeps its cap exactly
    assert Limits(max_unread_per_peer=2).unread_reserve[0] == 0


# ---------------------------------------------------------------- stored cap per token


def _roles():
    return Roles({"Mini": token_sha256("a"), "Mini:Own": token_sha256("b"), "Other": token_sha256("c")})


async def _stored(store, sender, cap=3):
    await store.store(sender, "Nobody", sender, None, delivered=True, group=_roles().sender_group(sender),
                      max_stored_per_group=cap)


async def _senders(store):
    return [m["from"] for m in await store.history_all("2000", None, 100)]


async def _with_store(tmp_path, senders, cap=3, per_name=0):
    store = MessageStore(str(tmp_path / "m.db"), max_stored_per_peer=per_name)
    await store.connect()
    try:
        for sender in senders:
            await _stored(store, sender, cap)
        return await _senders(store)
    finally:
        await store.close()


def test_new_session_labels_do_not_buy_new_room(tmp_path):
    left = asyncio.run(_with_store(tmp_path, [f"Mini:{i}" for i in range(10)]))
    assert left == ["Mini:7", "Mini:8", "Mini:9"]


@pytest.mark.parametrize("other", ["Mini:Own", "Mini:Own:x", "Other:1", "MiniOther", "User:a", "Bridge"])
def test_one_token_cannot_delete_anothers_messages(tmp_path, other):
    left = asyncio.run(_with_store(tmp_path, [other] + ["Mini", "Mini:a", "Mini:b", "Mini:c", "Mini:d"]))
    assert left == [other, "Mini:b", "Mini:c", "Mini:d"]


def test_user_names_share_one_cap(tmp_path):
    left = asyncio.run(_with_store(tmp_path, ["Mini"] + [f"User:u{i}" for i in range(5)]))
    assert left == ["Mini", "User:u2", "User:u3", "User:u4"]


def test_shared_token_names_share_one_cap(tmp_path):
    left = asyncio.run(_with_store(tmp_path, ["Mini", "User:a"] + [f"Loose{i}" for i in range(5)]))
    assert left == ["Mini", "User:a", "Loose2", "Loose3", "Loose4"]


@pytest.mark.parametrize("seed", range(20))
def test_the_excluded_names_match_as_one_comparison_per_message_did(seed):
    """CLDDEV-300: the excluded names' rows are looked up once from the list. Same rows as matching per message,
    and as the definition: not an excluded name and not one of its sessions."""
    rng = random.Random(seed)
    # ':' and its neighbour ';', LIKE's wildcards, JSON's escapes, non-ASCII, beyond the BMP, case
    pieces = ["a", "A", "b", ":", ";", "%", "_", '"', "\\", "\t", " ", "é", "É", "ß", "名", "\uffff", "\U0001f600"]

    def name():
        return "".join(rng.choice(pieces) for _ in range(rng.randint(1, 4)))

    excluded = tuple(sorted({name() for _ in range(rng.randint(1, 12))}))
    near = [r + tail for r in excluded for tail in ("", ":", ":x", ";", ";x", "x", ":名")]
    senders = [rng.choice(near) if rng.random() < 0.6 else name() for _ in range(300)]
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE messages (from_peer TEXT NOT NULL)")
    db.execute("CREATE INDEX idx_from_peer ON messages(from_peer)")
    db.executemany("INSERT INTO messages VALUES (?)", [(s,) for s in senders])

    def rows(where, params):
        return [r[0] for r in db.execute(f"SELECT rowid FROM messages WHERE {where} ORDER BY rowid", params)]

    old = ("NOT EXISTS (SELECT 1 FROM json_each(?) AS root WHERE from_peer = root.value "
           "OR (from_peer >= root.value || ':' AND from_peer < root.value || ';'))")
    expected = [i for i, s in enumerate(senders, 1)
                if not any(s == r or s.startswith(r + ":") for r in excluded)]
    new = rows(*_from_group(SenderGroup(None, excluded)))
    assert new == expected
    assert new == rows(old, [json.dumps(excluded, ensure_ascii=False)])
    db.close()


@pytest.mark.parametrize("enrolled", [500, 12_000])
def test_shared_token_cap_with_very_many_enrolled_names(tmp_path, enrolled):
    """CLDDEV-300: an OR per enrolled name passed SQLite's expression depth (1000) near 500 names. Every enrolled
    name, its sessions and the Bridge's own stay out of the shared token's cap; the rest are still capped."""
    names = {f"Peer{i}": token_sha256(str(i)) for i in range(enrolled)}
    roles = Roles(names, shared_token="s", allow_shared_token=True)
    kept = ["Peer0", f"Peer{enrolled - 1}:x", "Peer499", "User:a", "Bridge"]

    async def run():
        store = MessageStore(str(tmp_path / "m.db"))
        await store.connect()
        try:
            for sender in kept + ["Peer0x", "Loose1", "Peer1;x", "Loose2"]:
                await store.store(sender, "Nobody", sender, None, delivered=False, group=roles.sender_group(sender),
                                  max_stored_per_group=2 if sender.startswith(("Loose", "Peer0x", "Peer1;")) else 0)
            waiting = await store.unread_size("Nobody", roles.sender_group("Loose1"))
            return await _senders(store), waiting
        finally:
            await store.close()

    left, waiting = asyncio.run(run())
    # "Peer0x" and "Peer1;x" are not Peer0 or a session of Peer1: the shared token's, and its two oldest went
    assert left == kept + ["Peer1;x", "Loose2"]
    assert waiting[0] == 2


def test_no_machine_cap_keeps_every_message(tmp_path):
    assert len(asyncio.run(_with_store(tmp_path, [f"Mini:{i}" for i in range(9)], cap=0))) == 9


def test_bridge_applies_the_machine_cap(tmp_path):
    async def run():
        async with h.running_bridge(tmp_path, limits=Limits(max_stored_per_machine=2)) as bridge:
            for label in ("1", "2", "3"):
                async with h.connect(bridge, h.ALICE_TOKEN) as ws:
                    await h.register(ws, f"{h.ALICE}:{label}")
                    await h.send(ws, type="message", to=h.BOB, content=label)
                    await h.send(ws, type="ping")
                    await h.recv_type(ws, "pong")
            return [m["content"] for m in await bridge.store.get_unread(h.BOB)]

    assert asyncio.run(run()) == ["2", "3"]


# ---------------------------------------------------------------- offline queue


async def _say(ws, content):
    """Send to the offline third peer; the refusal code, or None."""
    await h.send(ws, type="message", to="Host:Away", content=content)
    await h.send(ws, type="ping")
    frame = await h.recv(ws)
    if frame["type"] == "pong":
        return None
    await h.recv_type(ws, "pong")
    return frame["code"]


def _queue(tmp_path, limits):
    async def run():
        async with h.running_bridge(tmp_path, limits=limits) as bridge:
            async with h.connect(bridge, h.ALICE_TOKEN) as alice, h.connect(bridge, h.BOB_TOKEN) as bob:
                await h.register(alice, h.ALICE)
                await h.register(bob, h.BOB)
                await h.recv_type(alice, "peer_joined")
                flood = [await _say(alice, "a") for _ in range(6)]
                return flood, [await _say(bob, "b") for _ in range(3)]

    return asyncio.run(run())


def _limits(**extra):
    return Limits(max_unread_per_peer=4, rate_burst=100, **extra)


def test_full_queue_still_takes_each_senders_reserve(tmp_path):
    flood, other = _queue(tmp_path, _limits(max_unread_reserved_per_sender=2))
    # A sole sender keeps the whole queue, as before
    assert flood == [None] * 4 + ["recipient_queue_full"] * 2
    assert other == [None, None, "recipient_queue_full"]


@pytest.mark.parametrize("reserve", [
    {"max_unread_reserved_per_sender": 0},
    {"max_unread_reserved_per_sender": 2, "max_unread_reserved_bytes_per_sender": 0},
])
def test_without_a_reserve_the_queue_is_full_for_all(tmp_path, reserve):
    _, other = _queue(tmp_path, _limits(**reserve))
    assert other == ["recipient_queue_full"] * 3


# ---------------------------------------------------------------- connection limits


async def _open(bridge, token):
    """A connection the Bridge keeps (answers a ping); else the close code."""
    ws = await h.connect(bridge, token)
    try:
        await h.send(ws, type="ping")
        await h.recv_type(ws, "pong")
    except websockets.exceptions.ConnectionClosed as err:
        return err.rcvd.code
    return ws


def _connections(tmp_path, limits, tokens, **bridge_options):
    async def run():
        async with h.running_bridge(tmp_path, limits=limits, **bridge_options) as bridge:
            opened = [await _open(bridge, token) for token in tokens]
            result = [c if isinstance(c, int) else "open" for c in opened]
            for connection in opened:
                if not isinstance(connection, int):
                    await connection.close()
            return result

    return asyncio.run(run())


def test_connections_per_token_are_limited(tmp_path):
    result = _connections(tmp_path, Limits(max_connections_per_token=2),
                          [h.ALICE_TOKEN] * 3 + [h.BOB_TOKEN])
    assert result == ["open", "open", 1013, "open"]


def test_connections_in_all_are_limited(tmp_path):
    result = _connections(tmp_path, Limits(max_connections=2), [h.ALICE_TOKEN, h.BOB_TOKEN, h.OBSERVER_TOKEN])
    assert result == ["open", "open", 1013]


def test_shared_token_has_only_the_total_limit(tmp_path):
    result = _connections(tmp_path, Limits(max_connections_per_token=1), [h.SHARED_TOKEN] * 3,
                          allow_shared_token=True)
    assert result == ["open"] * 3


def test_zero_means_no_connection_limit(tmp_path):
    result = _connections(tmp_path, Limits(max_connections=0, max_connections_per_token=0), [h.ALICE_TOKEN] * 4)
    assert result == ["open"] * 4


def test_a_closed_connection_frees_its_place(tmp_path):
    async def run():
        async with h.running_bridge(tmp_path, limits=Limits(max_connections=1)) as bridge:
            first = await _open(bridge, h.ALICE_TOKEN)
            await first.close()
            for _ in range(100):
                if not bridge._connections:
                    break
                await asyncio.sleep(0.02)
            second = await _open(bridge, h.ALICE_TOKEN)
            assert not isinstance(second, int)
            await second.close()

    asyncio.run(run())


# ---------------------------------------------------------------- observer JSON lines


def test_json_lines_are_ascii_and_decode_to_the_same_text(capsys):
    content = "C1 \x9b31m bidi \u202e\u2066 text \u00e4 \U0001f600"
    jsonl._emit({"content": content})
    out = capsys.readouterr().out
    assert out.isascii()
    assert json.loads(out) == {"content": content}
