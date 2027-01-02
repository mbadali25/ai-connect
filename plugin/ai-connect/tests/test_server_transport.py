"""The Bridge's record of ws:// and wss:// use per credential, and `bridge tls status` (CLDDEV-272)."""

import asyncio
import contextlib
import json
import os
import sqlite3
import threading

import pytest
import websockets
import yaml

import test_server_harness as harness  # puts the repo root on sys.path first

import ai_connect_cli as cli
import bridge_tls
import installer
import join_codes as jc
from config_loader import server_settings
from server import transport_record
from server.main import build_server
from server.roles import token_sha256

LAPTOP = "laptop-token-" + "0" * 40
DESK = "desk-token-" + "1" * 40
SHARED = "shared-token-" + "2" * 40
OBSERVER = "observer-token-" + "3" * 40


@pytest.fixture
def config_path(tmp_path):
    path = tmp_path / "bridge" / "config.yaml"
    path.parent.mkdir()
    config = installer._example()  # pylint: disable=protected-access
    config["server"].update(host="127.0.0.1", port=0)
    config["auth"].update(peers={"laptop": token_sha256(LAPTOP), "desk": token_sha256(DESK)},
                          observer_token_sha256=token_sha256(OBSERVER))
    jc.write_config(path, config)
    return path


def edit(config_path, **auth):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["auth"].update(auth)
    jc.write_config(config_path, config)


async def started(config_path, db):
    settings = server_settings(yaml.safe_load(config_path.read_text(encoding="utf-8")))
    server = build_server(settings, db_path=str(db), config_path=config_path)
    await server.start()
    return server


def headers(token):
    return {"Authorization": f"Bearer {token}"}


def plain(server, token):
    return websockets.connect(f"ws://127.0.0.1:{server.bound_port}", additional_headers=headers(token),
                              open_timeout=5)


def tls(server, config_path, token):
    context = bridge_tls.client_context(bridge_tls.load(config_path.parent).fingerprint)
    return websockets.connect(f"wss://127.0.0.1:{server.tls_bound_port}", additional_headers=headers(token),
                              ssl=context, open_timeout=5)


async def ping(ws):
    await ws.send(json.dumps({"type": "ping"}))
    assert json.loads(await asyncio.wait_for(ws.recv(), 5))["type"] == "pong"


def rows(db):
    record = transport_record.read(db)
    return {} if record is None else record[1]


async def until(db, check):
    """The record of a close is written after the client has gone: wait, bounded, for it."""
    for _ in range(250):
        try:
            if check(rows(db)):
                return
        except KeyError:  # the row is not written yet
            pass
        await asyncio.sleep(0.02)
    raise AssertionError(f"the record never got there: {rows(db)}")


def status(capsys, config_path, db):
    code = cli.main(["--config", str(config_path), "bridge", "tls", "status", "--db", str(db)])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_plain_and_tls_are_recorded_per_credential(config_path, tmp_path):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        try:
            async with plain(server, LAPTOP) as first, plain(server, LAPTOP) as second:
                await ping(first)
                await ping(second)
                await server.transport.drain()
                assert rows(db)["peer:laptop"]["plain_open"] == 2
                async with tls(server, config_path, DESK) as desk:
                    await ping(desk)
            await until(db, lambda r: r["peer:laptop"]["plain_open"] == 0)
        finally:
            await server.stop()

    asyncio.run(scenario())
    got = rows(db)
    assert set(got) == {"peer:laptop", "peer:desk"}
    assert got["peer:laptop"]["last_transport"] == "ws" and got["peer:laptop"]["last_plain"]
    assert got["peer:desk"]["last_transport"] == "wss" and got["peer:desk"]["last_plain"] is None


def test_a_later_tls_connection_keeps_the_last_plain_time(config_path, tmp_path):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        try:
            async with plain(server, LAPTOP) as ws:
                await ping(ws)
            await until(db, lambda r: r["peer:laptop"]["plain_open"] == 0)
            seen = rows(db)["peer:laptop"]["last_plain"]
            async with tls(server, config_path, LAPTOP) as ws:
                await ping(ws)
            await server.transport.drain()
            assert rows(db)["peer:laptop"]["last_transport"] == "wss"
            assert rows(db)["peer:laptop"]["last_plain"] == seen
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_a_refused_token_leaves_no_record_and_no_token_is_stored(config_path, tmp_path):
    db = tmp_path / "m.db"
    edit(config_path, token=SHARED, allow_shared_token=False)

    async def scenario():
        server = await started(config_path, db)
        try:
            for token in ("wrong-token-" + "9" * 40, SHARED):
                with pytest.raises(websockets.exceptions.InvalidStatus):
                    async with plain(server, token):
                        pass
            assert rows(db) == {}
            async with plain(server, LAPTOP) as ws:
                await ping(ws)
        finally:
            await server.stop()

    asyncio.run(scenario())
    dump = "\n".join(line for path in (db, transport_record.record_path(db))
                     for line in sqlite3.connect(path).iterdump())
    for token in (LAPTOP, DESK, SHARED, OBSERVER):
        assert token not in dump and token_sha256(token) not in dump


@pytest.mark.parametrize("replacement", [None, "new-laptop-token-" + "4" * 40], ids=["revoked", "replaced"])
def test_revoking_or_replacing_a_token_clears_only_its_row(config_path, tmp_path, replacement):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        try:
            await server.reload_auth()
            async with plain(server, LAPTOP) as laptop, plain(server, DESK) as desk:
                await ping(laptop)
                await ping(desk)
                peers = {"desk": token_sha256(DESK)}
                if replacement:
                    peers["laptop"] = token_sha256(replacement)
                edit(config_path, peers=peers)
                assert await server.reload_auth()
                with pytest.raises(websockets.exceptions.ConnectionClosed):
                    await asyncio.wait_for(laptop.recv(), 5)
                await ping(desk)
                await server.transport.drain()
                assert set(rows(db)) == {"peer:desk"}
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_start_prunes_unconfigured_rows_and_ends_open_counts_and_keeps_messages(config_path, tmp_path):
    db = tmp_path / "m.db"
    # A database from before the record: messages only
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE messages (id TEXT PRIMARY KEY, from_peer TEXT NOT NULL, to_peer TEXT NOT NULL, "
                "content TEXT NOT NULL, context TEXT, timestamp TEXT NOT NULL, delivered INTEGER DEFAULT 0)")
    old.execute("INSERT INTO messages VALUES ('a', 'desk', 'laptop', 'hi', NULL, '2999-01-01T00:00:00.000Z', 0)")
    old.commit()
    old.close()
    assert transport_record.read(db) is None

    async def boot():
        server = await started(config_path, db)
        await server.stop()

    asyncio.run(boot())
    since = transport_record.read(db)[0]
    raw = sqlite3.connect(transport_record.record_path(db))
    raw.execute("INSERT INTO transport_use VALUES ('peer:laptop', 'ws', 'then', 'then', 3)")
    raw.execute("INSERT INTO transport_use VALUES ('peer:gone', 'ws', 'then', 'then', 0)")
    raw.commit()
    raw.close()
    asyncio.run(boot())
    again, got, _started = transport_record.read(db)
    assert again == since
    assert set(got) == {"peer:laptop"}
    assert got["peer:laptop"]["plain_open"] == 0 and got["peer:laptop"]["last_plain"] != "then"
    raw = sqlite3.connect(db)  # the message store is left as it was
    assert not raw.execute("SELECT name FROM sqlite_master WHERE name LIKE 'transport%'").fetchall()
    assert raw.execute("SELECT content FROM messages").fetchall() == [("hi",)]
    raw.close()


def test_a_record_that_cannot_be_written_does_not_stop_a_connection(config_path, tmp_path, caplog):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        try:
            await server.transport.drain()
            other = sqlite3.connect(transport_record.record_path(db))
            other.execute("DROP TABLE transport_use")
            other.commit()
            other.close()
            for _ in range(2):
                async with plain(server, LAPTOP) as ws:
                    await ping(ws)
        finally:
            await server.stop()

    asyncio.run(scenario())
    assert caplog.text.count("transport_record_failed") == 1
    assert LAPTOP not in caplog.text


def test_a_redeemed_join_code_is_recorded_with_its_transport(config_path, tmp_path):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        try:
            code = jc.decode(jc.create_invite(config_path, "phone", 600, "127.0.0.1", server.bound_port,
                                              jc.NO_FINGERPRINT))
            await asyncio.to_thread(cli.redeem_remote, code)
        finally:
            await server.stop()

    asyncio.run(scenario())
    assert rows(db)["peer:phone"]["last_transport"] == "ws"


def test_status_names_each_state(config_path, tmp_path, capsys):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        try:
            async with plain(server, LAPTOP) as ws:
                await ping(ws)
                async with tls(server, config_path, DESK) as desk:
                    await ping(desk)
                await server.transport.drain()
                code, out, _err = await asyncio.to_thread(status, capsys, config_path, db)
                assert code == 0
                assert "peer laptop: plain, connected" in out
                assert "peer desk: tls only" in out
                assert "observer token: never seen" in out
                assert "cannot be told apart" in out
                assert LAPTOP not in out and token_sha256(LAPTOP) not in out
            await until(db, lambda r: r["peer:laptop"]["plain_open"] == 0)
        finally:
            await server.stop()

    asyncio.run(scenario())
    _code, out, _err = status(capsys, config_path, db)
    assert "peer laptop: plain 2" in out


def test_status_without_records_creates_nothing(config_path, tmp_path, capsys):
    db = tmp_path / "absent.db"
    before = config_path.read_bytes()
    code, out, _err = status(capsys, config_path, db)
    assert code == 0 and "no transport records" in out
    assert not db.exists() and config_path.read_bytes() == before


def test_status_refuses_an_unreadable_store(config_path, tmp_path, capsys):
    db = tmp_path / "broken.db"
    transport_record.record_path(db).write_bytes(b"this is not a database" * 100)
    code, _out, err = status(capsys, config_path, db)
    assert code == 1 and "could not be read" in err


def test_status_says_how_to_move_a_bridge_with_tls_off(config_path, tmp_path, capsys):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["server"]["tls"] = {"enabled": False}
    jc.write_config(config_path, config)
    _code, out, _err = status(capsys, config_path, tmp_path / "absent.db")
    assert "server.tls.enabled: true" in out


def test_the_harness_bridge_records_its_tokens(tmp_path):
    """A Bridge without a config file (no reload, ws:// only) records too."""
    async def scenario():
        async with harness.running_bridge(tmp_path) as server:
            async with harness.connect(server, harness.OBSERVER_TOKEN) as ws:
                await ping(ws)
                await server.transport.drain()
                assert rows(tmp_path / "messages.db")["observer:"]["plain_open"] == 1

    asyncio.run(scenario())


async def settled():
    """Past the history cleanup every start makes: it writes on the message store's connection."""
    await asyncio.sleep(0.3)


@contextlib.contextmanager
def write_locked(db):
    """Another process holding the write lock of the message store and of the records."""
    others = [sqlite3.connect(path, isolation_level=None) for path in (db, transport_record.record_path(db))]
    for other in others:
        other.execute("BEGIN IMMEDIATE")
    try:
        yield
    finally:
        for other in others:
            other.close()


def test_a_locked_database_does_not_delay_closing_a_revoked_token(config_path, tmp_path):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        try:
            await server.reload_auth()
            async with plain(server, LAPTOP) as laptop:
                await ping(laptop)
                await server.transport.drain()
                with write_locked(db):
                    edit(config_path, peers={"desk": token_sha256(DESK)})
                    reload = asyncio.create_task(server.reload_auth())
                    # Well under the 5 s a write waits for the lock
                    with pytest.raises(websockets.exceptions.ConnectionClosed):
                        await asyncio.wait_for(laptop.recv(), 2)
                    assert await asyncio.wait_for(reload, 2)
                await server.transport.drain()
                assert rows(db) == {}
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_a_locked_database_does_not_delay_connect_register_or_close(config_path, tmp_path):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        try:
            async def visit():
                async with plain(server, LAPTOP) as ws:
                    await ws.send(json.dumps({"type": "register", "name": "laptop"}))
                    assert json.loads(await ws.recv())["type"] == "registered"
                    await ping(ws)

            await settled()
            with write_locked(db):
                await asyncio.wait_for(visit(), 2)
                await asyncio.wait_for(visit(), 2)
            # Written in order once the lock is gone: open, closed, open, closed
            await server.transport.drain()
            assert rows(db)["peer:laptop"]["plain_open"] == 0
            assert transport_record.gap(db) is None
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_stop_writes_what_is_still_queued(config_path, tmp_path):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        await settled()
        with write_locked(db):
            async with plain(server, LAPTOP) as ws:
                await ping(ws)
            stopping = asyncio.create_task(server.stop())
            await asyncio.sleep(0.5)
            assert not stopping.done()
        await asyncio.wait_for(stopping, 10)

    asyncio.run(scenario())
    assert rows(db)["peer:laptop"]["plain_open"] == 0
    assert transport_record.gap(db) is None


@pytest.mark.parametrize("drain_seconds", [10, 0.1], ids=["write-fails", "shutdown-gives-up"])
def test_a_lost_write_is_noted_and_status_says_so(config_path, tmp_path, capsys, drain_seconds):
    db = tmp_path / "m.db"

    async def scenario():
        server = build_server(server_settings(yaml.safe_load(config_path.read_text(encoding="utf-8"))),
                              db_path=str(db), config_path=config_path)
        server.transport.busy_seconds = 0.5
        server.transport.drain_seconds = drain_seconds
        await server.start()
        await settled()
        with write_locked(db):
            async with plain(server, LAPTOP) as ws:
                await ping(ws)
            await asyncio.wait_for(server.stop(), 10)

    asyncio.run(scenario())
    assert rows(db) == {}
    assert transport_record.gap(db)
    _code, out, _err = status(capsys, config_path, db)
    assert "INCOMPLETE" in out and "do not close ws://" in out


@pytest.mark.parametrize("log_every, lines", [(60, 1), (0, 4)], ids=["within-the-interval", "after-it"])
def test_lost_writes_are_logged_again_but_not_each_time(tmp_path, caplog, log_every, lines):
    async def scenario():
        record = transport_record.TransportRecord()
        record.log_every = log_every
        blocked = transport_record.record_path(tmp_path / "m.db")
        blocked.mkdir()  # cannot be opened: one loss
        await record.start(tmp_path / "m.db", [])
        for _ in range(3):
            record.seen("peer:laptop", "ws", 1)
        await asyncio.wait_for(record.stop(), 5)

    asyncio.run(scenario())
    assert caplog.text.count("transport_record_failed") == lines


def test_a_start_that_cannot_bind_leaves_the_records_alone(config_path, tmp_path):
    db = tmp_path / "m.db"

    async def scenario():
        server = await started(config_path, db)
        try:
            async with plain(server, LAPTOP) as ws:
                await ping(ws)
                await server.transport.drain()
                other = sqlite3.connect(transport_record.record_path(db))
                other.execute("INSERT INTO transport_use VALUES ('peer:gone', 'ws', 'then', 'then', 0)")
                other.commit()
                other.close()
                before = rows(db)
                assert before["peer:laptop"]["plain_open"] == 1
                second = build_server(server_settings(yaml.safe_load(config_path.read_text(encoding="utf-8"))),
                                      db_path=str(db), config_path=config_path)
                second.port, second.tls_port = server.bound_port, server.tls_bound_port
                try:
                    with pytest.raises(OSError):
                        await second.start()
                finally:
                    await second.stop()
                assert rows(db) == before
        finally:
            await server.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------- bridge tls require / allow-plain

NOW = "2999-01-01T00:00:00.000Z"  # after any start: a row seen then is not stale
LONG_AGO = "2000-01-01T00:00:00.000Z"
TLS_ROW = ("wss", NOW, None, 0)


def recorded(db, rows_by_credential, since=LONG_AGO, started="2001-01-01T00:00:00.000Z"):
    """Records as a Bridge that started at `started` and has recorded since `since` would hold them."""
    async def make():
        record = transport_record.TransportRecord()
        await record.start(db, [])
        await record.stop()

    asyncio.run(make())
    raw = sqlite3.connect(transport_record.record_path(db))
    raw.execute("UPDATE transport_since SET since = ?", (since,))
    raw.execute("UPDATE transport_start SET started = ?", (started,))
    for credential, row in rows_by_credential.items():
        raw.execute("INSERT INTO transport_use VALUES (?, ?, ?, ?, ?)", (credential, *row))
    # A row seen before `started` was not written in this run
    raw.execute("DELETE FROM transport_run WHERE credential IN "
                "(SELECT credential FROM transport_use WHERE last_seen < ?)", (started,))
    raw.commit()
    raw.close()


def good_rows(**changed):
    got = {"peer:laptop": TLS_ROW, "peer:desk": TLS_ROW}
    got.update(changed)
    return got


def tls_verb(capsys, config_path, verb, *extra):
    code = cli.main(["--config", str(config_path), "bridge", "tls", verb, *extra])
    captured = capsys.readouterr()
    return code, captured.out + captured.err


@contextlib.contextmanager
def bridge_up(db):
    """The lock a running Bridge holds; nothing when there are no records to hold it beside."""
    if not transport_record.lock_path(db).exists():
        transport_record.lock_path(db).touch()
    fd = jc.lock_file(transport_record.lock_path(db), 1, create=False)
    try:
        yield
    finally:
        os.close(fd)


def require(capsys, config_path, db, *extra, up=True):
    with bridge_up(db) if up else contextlib.nullcontext():
        return tls_verb(capsys, config_path, "require", "--db", str(db), *extra)


def required(config_path):
    return server_settings(yaml.safe_load(config_path.read_text(encoding="utf-8"))).tls_required


@pytest.mark.parametrize("changed", [
    {},
    {"observer:": TLS_ROW},
    # plain long ago, wss:// since
    {"peer:laptop": ("wss", NOW, "2000-06-01T00:00:00.000Z", 0)},
    # a shared or role row from before the start says nothing new
    {"observer:": ("wss", LONG_AGO, None, 0)},
    # a row of a name no longer enrolled
    {"peer:gone": ("ws", NOW, NOW, 1)},
], ids=["all-tls", "observer-tls", "old-plain", "old-observer", "unconfigured-row"])
def test_require_closes_plain_when_the_records_allow(config_path, tmp_path, capsys, changed):
    db = tmp_path / "m.db"
    recorded(db, good_rows(**changed))
    before = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    code, text = require(capsys, config_path, db)
    assert code == 0, text
    after = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert after["server"]["tls"].pop("required") is True
    assert after["auth"] == before["auth"] and after["client"] == before["client"]
    assert "restart the Bridge" in text


@pytest.mark.parametrize("credential, row, why", [
    ("peer:laptop", ("ws", LONG_AGO, LONG_AGO, 0), "last connected over ws://"),
    ("peer:laptop", ("wss", NOW, LONG_AGO, 1), "connection open"),
    ("peer:laptop", ("wss", NOW, "2998-01-01T00:00:00.000Z", 0), "in the last 14 days"),
    ("peer:laptop", None, "never seen"),
    ("peer:laptop", ("wss", LONG_AGO, None, 0), "not seen since the Bridge last started"),
    ("observer:", ("wss", NOW, LONG_AGO, 0), "several machines"),
    ("observer:", ("ws", NOW, NOW, 0), "last connected over ws://"),
], ids=["last-plain", "open", "recent-plain", "never-seen", "stale", "observer-once-plain", "observer-plain"])
def test_require_refuses_and_force_names_who_is_cut_off(config_path, tmp_path, capsys, credential, row, why):
    db = tmp_path / "m.db"
    got = good_rows()
    got.pop(credential, None)
    if row:
        got[credential] = row
    recorded(db, got)
    before = config_path.read_bytes()
    code, text = require(capsys, config_path, db)
    assert code == 1 and why in text and "Nothing was changed" in text
    assert config_path.read_bytes() == before
    code, text = require(capsys, config_path, db, "--force")
    label = "observer token" if credential == "observer:" else "peer laptop"
    assert code == 0 and f"still on ws://: {label}" in text
    assert required(config_path)


def test_require_refuses_a_shared_token_once_seen_on_plain(config_path, tmp_path, capsys):
    db = tmp_path / "m.db"
    edit(config_path, token=SHARED, allow_shared_token=True)
    recorded(db, good_rows(shared=("wss", NOW, LONG_AGO, 0)))
    code, text = require(capsys, config_path, db)
    assert code == 1 and "shared token: was seen on ws://" in text
    edit(config_path, allow_shared_token=False)
    assert require(capsys, config_path, db)[0] == 0


@pytest.mark.parametrize("why, options", [
    ("14 days of records", {"since": "2998-01-01T00:00:00.000Z"}),
    ("INCOMPLETE", {"gap": True}),
    ("no transport records", {"absent": True}),
    ("when the Bridge last started", {"no_start": True}),
    ("could not be read", {"broken": True}),
], ids=["too-young", "lost-write", "no-records", "records-of-0.2.36", "unreadable"])
def test_require_does_not_trust_missing_evidence(config_path, tmp_path, capsys, why, options):
    db = tmp_path / "m.db"
    if options.get("broken"):
        transport_record.record_path(db).write_bytes(b"this is not a database" * 100)
    elif not options.get("absent"):
        recorded(db, good_rows(), since=options.get("since", LONG_AGO))
    if options.get("gap"):
        transport_record.gap_path(db).write_text(NOW, encoding="utf-8")
    if options.get("no_start"):
        raw = sqlite3.connect(transport_record.record_path(db))
        raw.execute("DROP TABLE transport_start")
        raw.commit()
        raw.close()
    before = config_path.read_bytes()
    code, text = require(capsys, config_path, db)
    assert code == 1 and why in text and config_path.read_bytes() == before
    code, text = require(capsys, config_path, db, "--force")
    assert code == 0 and required(config_path), text


def test_require_refuses_without_tls_even_with_force(config_path, tmp_path, capsys):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["server"]["tls"] = {"enabled": False}
    jc.write_config(config_path, config)
    before = config_path.read_bytes()
    code, text = require(capsys, config_path, tmp_path / "m.db", "--force")
    assert code == 1 and "server.tls.enabled is false" in text and config_path.read_bytes() == before


@pytest.mark.parametrize("rows_recorded, extra, expected", [
    (good_rows(), (), 0), ({}, (), 1), ({}, ("--force",), 0),
], ids=["would-close", "would-refuse", "would-force"])
def test_require_dry_run_writes_nothing(config_path, tmp_path, capsys, rows_recorded, extra, expected):
    db = tmp_path / "m.db"
    recorded(db, rows_recorded)

    def snapshot():
        return {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    before = snapshot()
    code, text = require(capsys, config_path, db, "--dry-run", *extra)
    assert code == expected, text
    assert snapshot() == before


def test_allow_plain_undoes_require_and_both_repeat_safely(config_path, tmp_path, capsys):
    db = tmp_path / "m.db"
    recorded(db, good_rows())
    untouched = config_path.read_bytes()
    code, text = tls_verb(capsys, config_path, "allow-plain")
    assert code == 0 and "already done" in text and config_path.read_bytes() == untouched
    assert require(capsys, config_path, db)[0] == 0
    closed = config_path.read_bytes()
    code, text = require(capsys, config_path, db)
    assert code == 0 and "already done" in text and config_path.read_bytes() == closed
    assert tls_verb(capsys, config_path, "allow-plain", "--dry-run")[0] == 0 and config_path.read_bytes() == closed
    code, text = tls_verb(capsys, config_path, "allow-plain")
    assert code == 0 and "restart the Bridge" in text and not required(config_path)


def test_allow_plain_refuses_a_config_the_bridge_would_not_start_with(config_path, capsys):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["server"].update(port=9000, tls={"port": 9000, "required": True})
    jc.write_config(config_path, config)
    before = config_path.read_bytes()
    code, text = tls_verb(capsys, config_path, "allow-plain")
    assert code == 1 and "must differ" in text and config_path.read_bytes() == before


def test_a_closed_bridge_serves_wss_only_and_reopens(config_path, tmp_path, capsys):
    db = tmp_path / "m.db"
    recorded(db, good_rows())

    async def visit(want_plain):
        server = await started(config_path, db)
        try:
            assert server.plain is want_plain
            async with tls(server, config_path, LAPTOP) as ws:
                await ping(ws)
        finally:
            await server.stop()

    assert require(capsys, config_path, db, "--force")[0] == 0
    asyncio.run(visit(False))
    assert tls_verb(capsys, config_path, "allow-plain")[0] == 0
    asyncio.run(visit(True))


def test_a_token_replaced_while_stopped_is_not_trusted_until_it_connects(config_path, tmp_path, capsys):
    db = tmp_path / "m.db"
    recorded(db, {})

    async def run(peers):
        server = await started(config_path, db)
        try:
            for token in peers:
                async with tls(server, config_path, token) as ws:
                    await ping(ws)
        finally:
            await server.stop()

    asyncio.run(run([LAPTOP, DESK]))
    assert require(capsys, config_path, db, "--dry-run")[0] == 0
    replacement = "new-laptop-token-" + "4" * 40
    edit(config_path, peers={"laptop": token_sha256(replacement), "desk": token_sha256(DESK)})
    asyncio.run(run([DESK]))
    code, text = require(capsys, config_path, db)
    assert code == 1 and "peer laptop: not seen since" in text and "peer desk" not in text
    assert "peer laptop: tls only - not seen since" in status(capsys, config_path, db)[1]
    asyncio.run(run([replacement, DESK]))
    assert require(capsys, config_path, db)[0] == 0


def test_tables_locked_at_start_are_made_before_a_later_write(tmp_path):
    db = tmp_path / "m.db"

    async def scenario():
        record = transport_record.TransportRecord()
        record.busy_seconds = 0.2
        other = sqlite3.connect(transport_record.record_path(db), isolation_level=None)
        other.execute("BEGIN EXCLUSIVE")
        await record.start(db, ["peer:laptop"])
        other.close()
        record.seen("peer:laptop", "ws", 0)
        await asyncio.wait_for(record.stop(), 5)

    asyncio.run(scenario())
    _since, got, started_at = transport_record.read(db)
    assert got["peer:laptop"]["last_transport"] == "ws" and started_at
    assert transport_record.gap(db)  # the failed start stays noted


def test_an_unexpected_error_does_not_end_recording(tmp_path):
    db = tmp_path / "m.db"

    async def scenario():
        record = transport_record.TransportRecord()
        await record.start(db, ["peer:laptop"])
        record._queue_write("SELECT ?", None)  # pylint: disable=protected-access  # a TypeError
        record.seen("peer:laptop", "wss", 0)
        await asyncio.wait_for(record.stop(), 5)

    asyncio.run(scenario())
    assert "peer:laptop" in rows(db)
    assert transport_record.gap(db)


def test_require_needs_a_running_bridge(config_path, tmp_path, capsys):
    db = tmp_path / "m.db"
    recorded(db, {})

    async def scenario():
        server = await started(config_path, db)
        try:
            for token in (LAPTOP, DESK):
                async with tls(server, config_path, token) as ws:
                    await ping(ws)
            await server.transport.drain()
            code, text = await asyncio.to_thread(require, capsys, config_path, db, "--dry-run", up=False)
            assert code == 0, text
        finally:
            await server.stop()

    asyncio.run(scenario())
    assert not transport_record.running(db)
    before = config_path.read_bytes()
    code, text = require(capsys, config_path, db, up=False)
    assert code == 1 and "no Bridge of this version is running" in text and config_path.read_bytes() == before
    code, text = require(capsys, config_path, db, "--force", up=False)
    assert code == 0 and "missing records do not show" in text and required(config_path)


def test_a_token_replaced_while_stopped_does_not_pass_before_the_next_start(config_path, tmp_path, capsys):
    db = tmp_path / "m.db"
    recorded(db, {})

    async def run():
        server = await started(config_path, db)
        try:
            for token in (LAPTOP, DESK):
                async with tls(server, config_path, token) as ws:
                    await ping(ws)
        finally:
            await server.stop()

    asyncio.run(run())
    edit(config_path, peers={"laptop": token_sha256("new-laptop-token-" + "4" * 40), "desk": token_sha256(DESK)})
    code, text = require(capsys, config_path, db, up=False)
    assert code == 1 and "no Bridge of this version is running" in text and not required(config_path)


def test_a_clock_set_back_does_not_make_an_old_row_count(config_path, tmp_path, capsys):
    db = tmp_path / "m.db"
    recorded(db, good_rows())  # both seen in 2999, far after any start made now

    async def scenario():
        server = await started(config_path, db)
        try:
            async with tls(server, config_path, DESK) as ws:
                await ping(ws)
            await server.transport.drain()
            code, text = await asyncio.to_thread(require, capsys, config_path, db, up=False)
            assert code == 1 and "peer laptop: not seen since" in text and "peer desk" not in text
            async with tls(server, config_path, LAPTOP) as ws:
                await ping(ws)
            await server.transport.drain()
            code, text = await asyncio.to_thread(require, capsys, config_path, db, up=False)
            assert code == 0, text
        finally:
            await server.stop()

    asyncio.run(scenario())


def invite(config_path, name, fingerprint):
    jc.create_invite(config_path, name, 600, "127.0.0.1", 10000, fingerprint)


@pytest.mark.parametrize("made, why", [("plain", "is plain"), ("old", "made by an older version")])
def test_require_refuses_a_pending_code_that_is_or_may_be_plain(config_path, tmp_path, capsys, made, why):
    db = tmp_path / "m.db"
    recorded(db, good_rows())
    invite(config_path, "phone", jc.NO_FINGERPRINT if made == "plain" else b"\x01" * jc.FINGERPRINT_BYTES)
    if made == "old":
        store = jc.invites_path(config_path)
        data = json.loads(store.read_text(encoding="utf-8"))
        del data["invites"][0]["plain"]
        store.write_text(json.dumps(data), encoding="utf-8")
    code, text = require(capsys, config_path, db)
    assert code == 1 and why in text and "'phone'" in text and not required(config_path)
    pending = jc.invites_path(config_path).read_bytes()
    code, text = require(capsys, config_path, db, "--force")
    assert code == 0 and "can no longer be redeemed if they are plain: phone" in text
    assert required(config_path) and jc.invites_path(config_path).read_bytes() == pending


@pytest.mark.parametrize("state", ["tls", "cancelled"])
def test_require_allows_codes_that_closing_cannot_break(config_path, tmp_path, capsys, state):
    db = tmp_path / "m.db"
    recorded(db, good_rows())
    if state == "tls":
        invite(config_path, "phone", b"\x01" * jc.FINGERPRINT_BYTES)
    else:
        invite(config_path, "phone", jc.NO_FINGERPRINT)
        with jc.auth_lock(config_path.parent):
            jc.cancel_invites(config_path, "phone")
    code, text = require(capsys, config_path, db)
    assert code == 0, text


def test_require_does_not_trust_an_unreadable_invite_store(config_path, tmp_path, capsys):
    db = tmp_path / "m.db"
    recorded(db, good_rows())
    jc.invites_path(config_path).write_text("{", encoding="utf-8")
    code, text = require(capsys, config_path, db)
    assert code == 1 and "pending join codes are not known" in text and not required(config_path)



# ---------------------------------------------------------------- races around `require`


@pytest.mark.parametrize("stale", [True, False], ids=["old-rows-refused", "current-rows-allowed"])
def test_require_judges_records_read_after_it_saw_the_bridge(config_path, tmp_path, capsys, monkeypatch, stale):
    """A Bridge that starts between `require`'s two looks must not lend the last run's rows its lock."""
    db = tmp_path / "m.db"
    recorded(db, good_rows())
    held = []

    def bridge_starts():
        """What a start does: empty transport_run, then take the lock."""
        if held:
            return
        raw = sqlite3.connect(transport_record.record_path(db))
        raw.execute("DELETE FROM transport_run")
        raw.commit()
        raw.close()
        transport_record.lock_path(db).touch()
        held.append(jc.lock_file(transport_record.lock_path(db), 1, create=False))

    def then_starts(look):
        def looked(path):
            try:
                return look(path)
            finally:
                bridge_starts()
        return looked

    if stale:  # the Bridge starts right after whichever look comes first
        monkeypatch.setattr(transport_record, "read", then_starts(transport_record.read))
        monkeypatch.setattr(transport_record, "running", then_starts(transport_record.running))
    before = config_path.read_bytes()
    try:
        code, text = require(capsys, config_path, db, up=not stale)
    finally:
        for fd in held:
            os.close(fd)
    if stale:
        assert held and code == 1 and config_path.read_bytes() == before, text
    else:
        assert code == 0 and required(config_path), text


@pytest.mark.parametrize("bridge", [False, True], ids=["no-bridge", "bridge"])
def test_a_probe_in_progress_does_not_look_like_a_bridge(tmp_path, monkeypatch, bridge):
    db = tmp_path / "m.db"
    transport_record.lock_path(db).touch()
    probing, release = threading.Event(), threading.Event()
    real_close = os.close
    got = {}

    def probe(name):
        got[name] = transport_record.running(db)

    first = threading.Thread(target=probe, args=("first",))
    second = threading.Thread(target=probe, args=("second",))

    def close(fd):
        if threading.current_thread() is first:
            probing.set()
            release.wait(10)
        real_close(fd)

    with bridge_up(db) if bridge else contextlib.nullcontext():
        monkeypatch.setattr(os, "close", close)
        if bridge:  # a probe that finds a Bridge keeps nothing open to be paused on
            probe("first")
            probe("second")
        else:
            first.start()
            try:
                assert probing.wait(10)
                second.start()
                second.join(0.3)
            finally:
                release.set()
            first.join(10)
            second.join(10)
        monkeypatch.undo()
    assert got == {"first": bridge, "second": bridge}


@pytest.mark.skipif(os.name != "nt", reason="only Windows has no shared lock, so only there do looks take turns")
def test_a_second_look_waits_its_turn_while_the_first_holds_the_lock_byte(tmp_path, monkeypatch):
    """The first look is paused holding byte 0: without the byte 1 turn the second would take it for a Bridge."""
    db = tmp_path / "m.db"
    transport_record.lock_path(db).touch()
    probing, release, second_settled = threading.Event(), threading.Event(), threading.Event()
    real_unlock, real_sleep = jc._unlock_fd, jc.time.sleep  # pylint: disable=protected-access
    got, waited = {}, []

    def probe(name):
        try:
            got[name] = transport_record.running(db)
        finally:
            if name == "second":
                second_settled.set()

    first = threading.Thread(target=probe, args=("first",))
    second = threading.Thread(target=probe, args=("second",))

    def unlock(fd):
        if threading.current_thread() is first:
            probing.set()
            release.wait(10)
        real_unlock(fd)

    def sleep(seconds):
        if threading.current_thread() is second:  # the lock's retry loop: it is waiting for its turn
            waited.append(seconds)
            second_settled.set()
        real_sleep(seconds)

    monkeypatch.setattr(jc, "_unlock_fd", unlock)
    monkeypatch.setattr(jc.time, "sleep", sleep)
    first.start()
    try:
        assert probing.wait(10)
        second.start()
        assert second_settled.wait(10)  # it answered, or it is waiting
    finally:
        release.set()
        first.join(10)
        if second.ident is not None:
            second.join(10)
    monkeypatch.undo()
    assert got == {"first": False, "second": False}
    assert waited, "the second look did not wait for the first one's turn to end"


def test_a_lock_that_cannot_be_taken_at_start_is_tried_again(tmp_path):
    db = tmp_path / "m.db"
    transport_record.lock_path(db).touch()

    async def scenario():
        other = jc.lock_file(transport_record.lock_path(db), 1, create=False)
        record = transport_record.TransportRecord()
        record.lock_retry_seconds = 0.05
        try:
            await record.start(db, [])
        finally:
            os.close(other)
        for _ in range(100):
            if transport_record.running(db):
                break
            await asyncio.sleep(0.05)
        assert transport_record.running(db)
        await record.stop()

    asyncio.run(scenario())
    assert not transport_record.running(db)


def test_a_stopped_record_stops_trying_for_the_lock(tmp_path):
    db = tmp_path / "m.db"
    transport_record.lock_path(db).touch()

    async def scenario():
        other = jc.lock_file(transport_record.lock_path(db), 1, create=False)
        record = transport_record.TransportRecord()
        record.lock_retry_seconds = 0.05
        try:
            await record.start(db, [])
            await record.stop()
        finally:
            os.close(other)
        await asyncio.sleep(0.3)
        assert not transport_record.running(db)

    asyncio.run(scenario())


@pytest.mark.parametrize("meanwhile", [False, True], ids=["quiet", "bridge-starting"])
def test_read_sees_one_state_of_the_records(tmp_path, monkeypatch, meanwhile):
    """read() takes several statements; a write between them must not mix two runs."""
    db = tmp_path / "m.db"
    recorded(db, good_rows())
    real_connect = sqlite3.connect
    wrote = []

    def write_before_the_rows(statement):
        if statement != "SELECT * FROM transport_use":
            return
        other = real_connect(transport_record.record_path(db), timeout=0)
        try:
            other.execute("DELETE FROM transport_run")
            other.execute("UPDATE transport_use SET last_transport = 'ws'")
            other.commit()
            wrote.append(True)
        except sqlite3.OperationalError:  # held off until the read is done
            wrote.append(False)
        finally:
            other.close()

    def connect(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        if kwargs.get("uri"):
            connection.set_trace_callback(write_before_the_rows)
        return connection

    if meanwhile:
        monkeypatch.setattr(sqlite3, "connect", connect)
    _since, got, _started = transport_record.read(db)
    assert wrote == ([False] if meanwhile else [])
    assert {(row["last_transport"], row["this_run"]) for row in got.values()} == {("wss", True)}
