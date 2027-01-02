"""The Bridge reopens a listener asyncio closed under it (CLDDEV-368, python/cpython#93821).

On Windows a failed AcceptEx (a client resetting first, WinError 64) makes the proactor loop close the
listening socket and keep the process running. The closed socket stays in asyncio.Server.sockets with
fileno() == -1.

Each test runs on every event loop this platform has: Linux has the selector loop only, Windows both.
On a selector loop asyncio.Server.close() raises ValueError on a socket closed under it.
"""

import asyncio
import contextlib
import errno
import functools
import inspect
import json
import logging
import sys

import pytest
import websockets

# config_path is a fixture, used by name
# ruff: noqa: F811
from test_server_transport import LAPTOP, config_path, ping, plain, started, tls  # noqa: F401  pylint: disable=unused-import

SCHEMES = ("ws", "wss")


SELECTOR = asyncio.SelectorEventLoop
LOOPS = [SELECTOR] + ([asyncio.ProactorEventLoop] if sys.platform == "win32" else [])
# run_on's wait_for fails a scenario still awaiting at DEADLINE. It does not bound everything: a call that
# blocks the loop, or cleanup that never finishes once cancelled, still hangs the run
DEADLINE = 30


def run_on(loop_factory, scenario):
    loop = loop_factory()
    try:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(asyncio.wait_for(scenario, DEADLINE))
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()
        asyncio.set_event_loop(None)


def run(scenario):
    @functools.wraps(scenario)
    def test(loop_factory, **kwargs):
        run_on(loop_factory, scenario(**kwargs))

    signature = inspect.signature(scenario)
    extra = inspect.Parameter("loop_factory", inspect.Parameter.POSITIONAL_OR_KEYWORD)
    test.__signature__ = signature.replace(parameters=[extra, *signature.parameters.values()])
    return test


@pytest.fixture(params=LOOPS, ids=lambda factory: factory.__name__)
def loop_factory(request):
    return request.param


def listener(server, scheme):
    return server._server if scheme == "ws" else server._tls_server  # pylint: disable=protected-access


def port_of(server, scheme):
    return server.bound_port if scheme == "ws" else server.tls_bound_port


def connect(server, path, scheme):
    return plain(server, LAPTOP) if scheme == "ws" else tls(server, path, LAPTOP)


def kill(server, scheme, unregister=True):
    """Close a listener's sockets under it, leaving the asyncio.Server none the wiser.

    unregister: on Windows' selector loop select() fails on a closed handle that is still registered
    (epoll drops it by itself), so a test that lets the loop run before the check removes it first.
    """
    loop = asyncio.get_running_loop()
    for sock in listener(server, scheme).server._sockets:  # pylint: disable=protected-access
        if unregister and sys.platform == "win32" and isinstance(loop, SELECTOR):
            loop.remove_reader(sock.fileno())
        sock.close()
    assert [s.fileno() for s in listener(server, scheme).sockets] == [-1]


def events(caplog, name):
    return [r for r in caplog.records if f'"event": "{name}"' in r.getMessage()]


@contextlib.asynccontextmanager
async def bridge(path, tmp_path):
    server = await started(path, tmp_path / "bridge.db")
    try:
        yield server
    finally:
        await asyncio.wait_for(server.stop(), 15)


async def refused(server, path, scheme):
    with pytest.raises((OSError, TimeoutError)):
        async with connect(server, path, scheme):
            pass


@pytest.mark.parametrize("scheme", SCHEMES)
@run
async def test_a_closed_listener_is_reopened_and_connections_stay(config_path, tmp_path, caplog, scheme):
    other = "wss" if scheme == "ws" else "ws"
    async with bridge(config_path, tmp_path) as server:
        port, untouched = port_of(server, scheme), listener(server, other)
        async with connect(server, config_path, scheme) as before:
            kill(server, scheme)
            await refused(server, config_path, scheme)
            assert port_of(server, scheme) == port
            assert await server.check_listeners() == [scheme]
            await ping(before)
            async with connect(server, config_path, scheme) as after:
                await ping(after)
        assert port_of(server, scheme) == port
        assert listener(server, other) is untouched
        assert await server.check_listeners() == []
    closed = events(caplog, "listener_closed")
    assert len(closed) == 1 and closed[0].levelno == logging.ERROR
    assert json.loads(closed[0].getMessage())["url"] == f"{scheme}://127.0.0.1:{port}"
    assert len(events(caplog, "listener_reopened")) == 1


@run
async def test_healthy_listeners_are_left_alone(config_path, tmp_path, caplog):
    async with bridge(config_path, tmp_path) as server:
        before = [(listener(server, s), [sock.fileno() for sock in listener(server, s).sockets]) for s in SCHEMES]
        async with connect(server, config_path, "ws") as ws:
            assert await server.check_listeners() == []
            await ping(ws)
        after = [(listener(server, s), [sock.fileno() for sock in listener(server, s).sockets]) for s in SCHEMES]
    assert after == before
    assert not events(caplog, "listener_closed")


@run
async def test_the_bridge_checks_on_its_own(config_path, tmp_path, monkeypatch):
    monkeypatch.setattr("server.websocket_server.LISTENER_CHECK_SECONDS", 0.05)
    async with bridge(config_path, tmp_path) as server:
        dead = listener(server, "wss")
        kill(server, "wss")
        for _ in range(100):
            if listener(server, "wss") is not dead:
                break
            await asyncio.sleep(0.05)
        async with connect(server, config_path, "wss") as ws:
            await ping(ws)


@run
async def test_a_port_that_cannot_be_reopened_is_retried_and_logged_once(config_path, tmp_path, caplog,
                                                                          monkeypatch):
    async with bridge(config_path, tmp_path) as server:
        real = websockets.serve

        def taken(*_args, **_kwargs):
            raise OSError(10048, "address in use")

        kill(server, "ws")
        monkeypatch.setattr(websockets, "serve", taken)
        assert await server.check_listeners() == []
        assert await server.check_listeners() == []
        monkeypatch.setattr(websockets, "serve", real)
        assert await server.check_listeners() == ["ws"]
        async with connect(server, config_path, "ws") as ws:
            await ping(ws)
    assert len(events(caplog, "listener_closed")) == 1
    assert len(events(caplog, "listener_reopen_failed")) == 1


@run
async def test_stop_closes_connections_made_through_a_replaced_listener(config_path, tmp_path):
    server = await started(config_path, tmp_path / "bridge.db")
    async with connect(server, config_path, "ws") as ws:
        kill(server, "ws")
        await server.check_listeners()
        stopping = asyncio.create_task(server.stop())
        with pytest.raises(websockets.exceptions.ConnectionClosedOK) as closed:
            await asyncio.wait_for(ws.recv(), 10)
        await asyncio.wait_for(stopping, 10)
    assert closed.value.rcvd.code == 1001


@pytest.mark.parametrize("scheme", SCHEMES)
@run
async def test_the_check_leaves_nothing_of_the_closed_socket_registered(config_path, tmp_path, scheme):
    """No await between the close and the check: the new socket reuses the fd, and must still be heard."""
    async with bridge(config_path, tmp_path) as server:
        kill(server, scheme, unregister=False)
        assert await server.check_listeners() == [scheme]
        async with connect(server, config_path, scheme) as ws:
            await ping(ws)


@pytest.mark.parametrize("scheme", SCHEMES)
@run
async def test_stop_returns_with_a_listener_the_check_has_not_seen(config_path, tmp_path, scheme):
    server = await started(config_path, tmp_path / "bridge.db")
    kill(server, scheme)
    await asyncio.wait_for(server.stop(), 10)


@run
async def test_stop_during_a_reopen_leaves_nothing_listening(config_path, tmp_path, monkeypatch):
    server = await started(config_path, tmp_path / "bridge.db")
    port, real = server.bound_port, websockets.serve
    reopening, release = asyncio.Event(), asyncio.Event()

    async def slow(*args, **kwargs):
        reopening.set()
        await release.wait()
        return await real(*args, **kwargs)

    kill(server, "ws")
    monkeypatch.setattr(websockets, "serve", slow)
    check = asyncio.create_task(server.check_listeners())
    await asyncio.wait_for(reopening.wait(), 5)
    stopping = asyncio.create_task(server.stop())
    done, _ = await asyncio.wait([stopping], timeout=0.5)
    release.set()
    await asyncio.wait_for(asyncio.gather(check, stopping), 10)
    assert not done, "stop() did not wait for the reopen"
    assert not listener(server, "ws").is_serving()
    with pytest.raises((OSError, TimeoutError)):
        async with websockets.connect(f"ws://127.0.0.1:{port}", open_timeout=5):
            pass


@run
async def test_a_check_after_stop_opens_nothing(config_path, tmp_path):
    server = await started(config_path, tmp_path / "bridge.db")
    kill(server, "ws")
    dead = listener(server, "ws"), listener(server, "wss")
    await asyncio.wait_for(server.stop(), 10)
    assert await server.check_listeners() == []
    assert (listener(server, "ws"), listener(server, "wss")) == dead
    assert not any(each.is_serving() for each in dead)


@run
async def test_each_kind_of_reopen_failure_is_logged_once(config_path, tmp_path, caplog, monkeypatch):
    async with bridge(config_path, tmp_path) as server:
        failures = [OSError(errno.EADDRINUSE, "in use"), OSError(errno.EADDRNOTAVAIL, "no such address"),
                    ValueError("something else")]
        current = []

        async def fail(*_args, **_kwargs):
            raise current[0]

        real = websockets.serve
        kill(server, "ws")
        monkeypatch.setattr(websockets, "serve", fail)
        for failure in failures:
            current[:] = [failure]
            assert await server.check_listeners() == []
            assert await server.check_listeners() == []
        monkeypatch.setattr(websockets, "serve", real)
        assert await server.check_listeners() == ["ws"]
    logged = events(caplog, "listener_reopen_failed")
    assert [json.loads(r.getMessage())["error"] for r in logged] == ["OSError", "OSError", "ValueError"]
    assert not any(r.exc_info for r in caplog.records if r.name == "server.websocket_server")


@pytest.mark.skipif(sys.platform != "win32", reason="the failure is in Windows' proactor accept loop")
def test_a_listener_lost_to_a_failed_accept_is_reopened(config_path, tmp_path, monkeypatch):
    run_on(asyncio.ProactorEventLoop, lost_to_a_failed_accept(config_path, tmp_path, monkeypatch))


async def lost_to_a_failed_accept(config_path, tmp_path, monkeypatch):
    """The real path: AcceptEx raising WinError 64. A Python with the upstream fix keeps the listener."""
    loop = asyncio.get_running_loop()
    async with bridge(config_path, tmp_path) as server:
        # The accept after the next connection fails
        def reset(_sock):
            monkeypatch.undo()
            raise OSError(None, "the specified network name is no longer available", None, 64)

        monkeypatch.setattr(loop._proactor, "accept", reset)  # pylint: disable=protected-access
        loop.set_exception_handler(lambda *_: None)
        async with connect(server, config_path, "ws") as before:
            fixed_upstream = all(s.fileno() != -1 for s in listener(server, "ws").sockets)
            assert await server.check_listeners() == ([] if fixed_upstream else ["ws"])
            await ping(before)
            if not fixed_upstream:
                async with connect(server, config_path, "ws") as after:
                    await ping(after)


@pytest.mark.parametrize("scheme", SCHEMES)
@run
async def test_a_restarted_bridge_reopens_a_closed_listener(config_path, tmp_path, scheme):
    server = await started(config_path, tmp_path / "bridge.db")
    await asyncio.wait_for(server.stop(), 10)
    await server.start()
    try:
        kill(server, scheme)
        assert await server.check_listeners() == [scheme]
        async with connect(server, config_path, scheme) as ws:
            await ping(ws)
    finally:
        await asyncio.wait_for(server.stop(), 15)


@run
async def test_a_restart_logs_a_closed_listener_again(config_path, tmp_path, caplog, monkeypatch):
    """stop() during an outage must not leave the next start() thinking it has already logged it."""
    server = await started(config_path, tmp_path / "bridge.db")

    async def fail(*_args, **_kwargs):
        raise OSError(errno.EADDRINUSE, "in use")

    real = websockets.serve
    kill(server, "ws")
    monkeypatch.setattr(websockets, "serve", fail)
    assert await server.check_listeners() == []
    monkeypatch.setattr(websockets, "serve", real)
    await asyncio.wait_for(server.stop(), 10)
    await server.start()
    try:
        kill(server, "ws")
        assert await server.check_listeners() == ["ws"]
    finally:
        await asyncio.wait_for(server.stop(), 15)
    assert len(events(caplog, "listener_closed")) == 2
