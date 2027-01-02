"""client/bridge_client.py: URI building, a bounded inbound queue, one request per
response type at a time, and refusals that reach the model instead of only the log."""

import asyncio
import dataclasses
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "client") not in sys.path:
    sys.path.append(str(ROOT / "client"))  # last, so client/server.py shadows nothing

import bridge_client  # noqa: E402  # pylint: disable=import-error,wrong-import-position
from bridge_client import BridgeClient, MessageTooLarge  # noqa: E402  # pylint: disable=import-error,wrong-import-position


def _client() -> BridgeClient:
    return BridgeClient("127.0.0.1", 1, "Me:P", "t")


def _msg(i: int, size: int = 10) -> dict:
    return {"type": "message", "id": str(i), "from": "A:B", "content": "x" * size,
            "timestamp": "2026-10-11T00:00:00+00:00"}


# --- IPv6 -----------------------------------------------------------------


@pytest.mark.parametrize("host, uri", [("::1", "ws://[::1]:9999"), ("100.64.0.1", "ws://100.64.0.1:9999"),
                                       ("bridge.tailnet.ts.net", "ws://bridge.tailnet.ts.net:9999")])
def test_connect_brackets_an_ipv6_host(monkeypatch, host, uri):
    seen = []

    async def fake_connect(target, **_kwargs):
        seen.append(target)
        raise OSError("stop here")

    monkeypatch.setattr(bridge_client.websockets, "connect", fake_connect)
    client = BridgeClient(host, 9999, "Me:P", "t")
    assert asyncio.run(client.connect()) is False
    assert seen == [uri]


def test_connect_hides_malformed_token(malformed_settings, caplog):
    settings = malformed_settings
    caplog.set_level("DEBUG", logger="bridge_client")
    client = BridgeClient(settings.host, settings.port, settings.name, settings.token)
    assert asyncio.run(client.connect()) is False
    assert "fake-marker" not in caplog.text
    assert "InvalidHeaderValue" in caplog.text


@pytest.mark.parametrize("suffix", ["\n", "\u200b", " x", "\t", "\u00a0"])
def test_reload_rejects_malformed_token(suffix):
    import mcp_app
    from config_loader import ClientSettings

    initial = ClientSettings(name="Me", host="localhost", port=1, project_dir="", token="old")
    current = dataclasses.replace(initial, token="fake-marker" + suffix)
    with pytest.raises(ValueError, match="^Invalid client token$") as error:
        mcp_app._reload_token(initial, lambda: current)
    assert "fake-marker" not in str(error.value)


def test_retry_keeps_old_token_after_invalid_reload(retries, malformed_settings, caplog):
    import mcp_app

    connect, delays, _, step = retries
    connect.side_effect = _status(401)
    initial = dataclasses.replace(malformed_settings, token="old")
    client = BridgeClient(initial.host, initial.port, initial.name, initial.token,
                          reload_token=lambda: mcp_app._reload_token(initial, lambda: malformed_settings))

    async def go():
        assert not await client.connect()
        client.start_reconnect()
        await delays.get()
        await step()
        await client.disconnect()

    asyncio.run(go())
    assert connect.await_args_list[1].kwargs["additional_headers"]["Authorization"] == "Bearer old"
    assert "fake-marker" not in caplog.text


def _status(code):
    return InvalidStatus(SimpleNamespace(status_code=code))


@pytest.fixture
def retries(monkeypatch):
    # Pause at each sleep so a test can inspect the loop before the next handshake.
    delays = asyncio.Queue()
    resume = asyncio.Event()

    async def sleep(delay):
        delays.put_nowait(delay)
        await resume.wait()
        resume.clear()

    async def step():
        resume.set()
        return await asyncio.wait_for(delays.get(), 1)

    connect = AsyncMock()
    monkeypatch.setattr(bridge_client.websockets, "connect", connect)
    monkeypatch.setattr(bridge_client.asyncio, "sleep", sleep)
    return connect, delays, resume, step


def test_temporary_refusal_recovers_with_same_token(retries):
    connect, delays, resume, _ = retries
    connect.side_effect = [_status(401), AsyncMock()]
    client = _client()
    client._receive_loop = asyncio.Event().wait  # Keep the mock connection open.

    async def go():
        assert not await client.connect()
        client.start_reconnect()
        assert client.reconnecting
        assert 30 <= await delays.get() <= 60
        resume.set()
        await client._reconnect_task
        assert client.connected and not client.token_refused
        assert connect.await_args_list[0] == connect.await_args_list[1]
        await client.disconnect()

    asyncio.run(go())


def test_revoked_token_retries_once_per_slow_step(retries, caplog):
    connect, delays, _, step = retries
    connect.side_effect = _status(401)
    client = _client()

    async def go():
        assert not await client.connect() and client.token_refused
        client.start_reconnect()
        assert client.reconnecting
        task = client._reconnect_task
        assert not await client._send({})
        assert task is client._reconnect_task
        delay = await delays.get()
        for count, limit in enumerate((60, 120, 240, 480, 600, 600), 1):
            assert limit / 2 <= delay <= limit
            assert client.token_refused and connect.await_count == count
            assert not await client._send({})
            assert task is client._reconnect_task
            if count < 6:
                delay = await step()
        await client.disconnect()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not client.reconnecting and connect.await_count == 6

    asyncio.run(go())
    assert "refused the token: check client.token in config.yaml" in caplog.text
    assert "retrying slowly" in caplog.text


def test_reconnect_switches_backoff_and_stops_on_pin_mismatch(retries, caplog):
    connect, delays, resume, step = retries
    connect.side_effect = [_status(503), _status(503), _status(401), OSError(), InvalidHandshake(),
                           bridge_client.PinMismatch("a", "b")]
    reload_token = Mock(return_value=None)
    client = BridgeClient("localhost", 1, "Me", "original-marker", reload_token=reload_token)

    async def go():
        with pytest.raises(InvalidStatus):
            await client.connect()
        client.start_reconnect()
        assert await delays.get() == 2
        assert await step() == 3
        for limit in (60, 120, 240):
            assert limit / 2 <= await step() <= limit
            assert client.token_refused
        resume.set()
        await client._reconnect_task
        assert client.pin_mismatch and not client.token_refused
        client.start_reconnect()
        assert not client.reconnecting and reload_token.call_count == 3

    asyncio.run(go())
    assert "503" in caplog.text and "original-marker" not in caplog.text


def test_reload_failure_then_rotation_and_loss_during_register(retries, caplog):
    connect, delays, resume, step = retries
    socket = AsyncMock()
    socket.send.side_effect = ConnectionClosed(None, None)
    connect.side_effect = [_status(401), _status(401), socket, _status(401)]
    reload_token = Mock(side_effect=[ValueError("private-marker"), "new-marker"])
    client = BridgeClient("localhost", 1, "Me", "old-marker", reload_token=reload_token)

    async def go():
        assert not await client.connect()
        client.start_reconnect()
        first = client._reconnect_task
        assert 30 <= await delays.get() <= 60
        assert 60 <= await step() <= 120
        resume.set()
        await first
        assert not client.token_refused and client.reconnecting
        second = client._reconnect_task
        client.start_reconnect()
        assert second is not first and second is client._reconnect_task
        assert await delays.get() == 2
        assert 30 <= await step() <= 60
        await client.disconnect()
        headers = [call.kwargs["additional_headers"]["Authorization"] for call in connect.await_args_list]
        assert headers == ["Bearer old-marker"] * 2 + ["Bearer new-marker"] * 2

    asyncio.run(go())
    assert "ValueError" in caplog.text and "-marker" not in caplog.text


@pytest.mark.parametrize("change", [{}, {"host": "elsewhere"}, {"port": 2}, {"name": "Other"},
                                    {"fingerprint": "a" * 64}])
def test_token_reload_only_for_same_identity_and_transport(change):
    import mcp_app
    from config_loader import ClientSettings

    initial = ClientSettings(name="Me", host="localhost", port=1, fingerprint="", project_dir="", token="old")
    current = dataclasses.replace(initial, token="new", **change)
    assert mcp_app._reload_token(initial, lambda: current) == (None if change else "new")


# --- bounded inbound queue -----------------------------------------------


def test_queue_stops_at_the_message_cap_with_one_notice(monkeypatch):
    monkeypatch.setattr(bridge_client, "MAX_QUEUED_MESSAGES", 3)
    client = _client()
    for i in range(10):
        asyncio.run(client._handle(_msg(i)))  # pylint: disable=protected-access
    queued = client.peek_messages()
    assert [m.get("id") for m in queued[:3]] == ["0", "1", "2"]
    notices = [m for m in queued if m.get("from") == bridge_client.NOTICE_SENDER]
    assert len(notices) == 1 and "peer_history" in notices[0]["content"]
    assert len(queued) == 4


def test_queue_stops_at_the_byte_cap(monkeypatch):
    monkeypatch.setattr(bridge_client, "MAX_QUEUED_BYTES", 3 * len(json.dumps(_msg(0, 300))) + 5)
    client = _client()
    asyncio.run(client._handle({"type": "unread", "messages": [_msg(i, 300) for i in range(5)]}))  # pylint: disable=protected-access
    queued = client.peek_messages()
    assert [m.get("id") for m in queued if "id" in m] == ["0", "1", "2"]
    assert sum(1 for m in queued if m.get("from") == bridge_client.NOTICE_SENDER) == 1


def test_queue_takes_messages_again_once_read(monkeypatch):
    monkeypatch.setattr(bridge_client, "MAX_QUEUED_MESSAGES", 2)
    client = _client()
    for i in range(4):
        asyncio.run(client._handle(_msg(i)))  # pylint: disable=protected-access
    client.drop_messages(len(client.peek_messages()))
    for i in range(4, 7):
        asyncio.run(client._handle(_msg(i)))  # pylint: disable=protected-access
    queued = client.peek_messages()
    assert [m.get("id") for m in queued if "id" in m] == ["4", "5"]
    assert sum(1 for m in queued if m.get("from") == bridge_client.NOTICE_SENDER) == 1  # a new run, a new notice


# --- one request per response type at a time -----------------------------


def test_concurrent_requests_of_one_type_get_their_own_answers():
    async def go():
        client = _client()
        sent = []

        async def fake_send(data):
            sent.append(data)
            return True

        client._send = fake_send  # pylint: disable=protected-access
        first = asyncio.create_task(client.get_history("A:B", 1))
        second = asyncio.create_task(client.get_history("C:D", 1))
        await asyncio.sleep(0.01)
        assert [d["peer"] for d in sent] == ["A:B"]  # the second waits for the first's answer
        await client._handle({"type": "history", "messages": ["for A:B"]})  # pylint: disable=protected-access
        await asyncio.sleep(0.01)
        assert [d["peer"] for d in sent] == ["A:B", "C:D"]
        await client._handle({"type": "history", "messages": ["for C:D"]})  # pylint: disable=protected-access
        return await first, await second

    assert asyncio.run(go()) == (["for A:B"], ["for C:D"])


# --- refusals reach the model --------------------------------------------


def test_send_over_the_frame_limit_is_refused_before_sending(monkeypatch):
    monkeypatch.setenv("AI_CONNECT_MAX_MESSAGE_BYTES", "1000")
    client = _client()
    client._connected = True  # pylint: disable=protected-access
    sent = []

    async def fake_send(data):
        sent.append(data)
        return True

    client._send = fake_send  # pylint: disable=protected-access
    # JSON escapes each non-ASCII character: 400 characters become far more than 1000 bytes
    with pytest.raises(MessageTooLarge) as refused:
        asyncio.run(client.send_message("A:B", "ü" * 400))
    assert refused.value.size > refused.value.limit == 1000
    assert sent == []
    assert asyncio.run(client.send_message("A:B", "small")) is True


@pytest.mark.parametrize("code", ["recipient_queue_full", "message_too_large", "rate_limited", "reserved_name"])
def test_a_refusal_from_the_bridge_is_queued_for_peer_read(code):
    client = _client()
    frame = {"type": "error", "code": code, "error": f"refused because {code}"}
    asyncio.run(client._handle(frame))  # pylint: disable=protected-access
    asyncio.run(client._handle(frame))  # pylint: disable=protected-access
    queued = client.peek_messages()
    assert len(queued) == 1  # the same refusal twice in a row is one notice
    assert queued[0]["from"] == bridge_client.NOTICE_SENDER
    assert code in queued[0]["content"] and f"refused because {code}" in queued[0]["content"]


def test_queue_bytes_are_counted_as_json():
    client = _client()
    message = _msg(1, 50)
    asyncio.run(client._handle(message))  # pylint: disable=protected-access
    assert client._queued_bytes == len(json.dumps(message))  # pylint: disable=protected-access
    client.drop_messages(1)
    assert client._queued_bytes == 0  # pylint: disable=protected-access


def test_request_timeout_defaults_to_30_seconds(monkeypatch):
    monkeypatch.delenv("AI_CONNECT_REQUEST_TIMEOUT", raising=False)
    assert bridge_client.request_timeout_seconds() == 30.0


@pytest.mark.parametrize(("value", "expected"), [
    ("12.5", 12.5), (" 90 ", 90.0), ("0.05", 0.05),
    ("", 30.0), ("abc", 30.0), ("0", 30.0), ("-3", 30.0),
    ("nan", 30.0), ("inf", 30.0),
])
def test_request_timeout_env_override_ignores_invalid_values(monkeypatch, value, expected):
    monkeypatch.setenv("AI_CONNECT_REQUEST_TIMEOUT", value)
    assert bridge_client.request_timeout_seconds() == expected


def test_request_uses_the_env_timeout(monkeypatch):
    monkeypatch.setenv("AI_CONNECT_REQUEST_TIMEOUT", "0.05")
    client = _client()

    async def fake_send(_data):
        return True

    client._send = fake_send  # pylint: disable=protected-access

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await client.list_peers()

    async def bounded():
        await asyncio.wait_for(go(), timeout=1)

    asyncio.run(bounded())


def test_a_late_answer_to_an_abandoned_request_is_not_given_to_the_next(monkeypatch):
    monkeypatch.delenv("AI_CONNECT_REQUEST_TIMEOUT", raising=False)
    monkeypatch.setattr(bridge_client, "REQUEST_TIMEOUT_SECONDS", 0.05)

    async def go():
        client = _client()
        sent = []

        async def fake_send(data):
            sent.append(data)
            return True

        client._send = fake_send  # pylint: disable=protected-access
        with pytest.raises(asyncio.TimeoutError):
            await client.get_history("A:B", 1)  # never answered, so it times out however slow the run
        # Only the first is meant to time out: under load the short limit would end the second too
        monkeypatch.setattr(bridge_client, "REQUEST_TIMEOUT_SECONDS", 30.0)
        second = asyncio.create_task(client.get_history("C:D", 1))

        async def second_is_sent():
            while len(sent) < 2:
                await asyncio.sleep(0)

        await asyncio.wait_for(second_is_sent(), timeout=5)
        first_id, second_id = sent[0]["request_id"], sent[1]["request_id"]
        assert first_id != second_id
        # A's answer arrives late, then Z's own
        await client._handle({"type": "history", "request_id": first_id, "messages": ["for A:B"]})  # pylint: disable=protected-access
        # _handle resolves the future before it returns, so this needs no waiting
        assert not client._pending["history"].done()  # pylint: disable=protected-access
        assert not second.done()
        await client._handle({"type": "history", "request_id": second_id, "messages": ["for C:D"]})  # pylint: disable=protected-access
        return await second

    assert asyncio.run(go()) == ["for C:D"]


def test_an_answer_without_request_id_is_accepted_from_an_older_bridge():
    async def go():
        client = _client()

        async def fake_send(_data):
            return True

        client._send = fake_send  # pylint: disable=protected-access
        task = asyncio.create_task(client.list_peers())
        await asyncio.sleep(0.01)
        await client._handle({"type": "peer_list", "peers": [{"name": "X:Y"}]})  # pylint: disable=protected-access
        return await task

    assert asyncio.run(go()) == [{"name": "X:Y"}]
