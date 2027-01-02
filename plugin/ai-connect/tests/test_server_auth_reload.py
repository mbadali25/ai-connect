"""The Bridge's hot auth reload and its join endpoint, against a real Bridge on a free port.

Must-block: a revoked peer's live connection is closed and it cannot connect
again; a broken config never replaces the table; a used, expired or unknown
code gets the one generic 403, and a flood of them a 429. Must-allow: a peer
added to config.yaml connects with no restart; peers still in the table keep
their connections across a reload. Files live under tmp_path only.
"""

import asyncio
import http.client
import json
import logging

import pytest
import yaml
from websockets.exceptions import ConnectionClosed, InvalidStatus

import test_server_harness as h  # noqa: F401  # puts the repo root on sys.path first

import config_loader  # noqa: E402
import installer  # noqa: E402
import join_codes as jc  # noqa: E402
import server.main as bridge_main  # noqa: E402
from config_loader import server_settings  # noqa: E402
from server.auth_reload import AuthReloader  # noqa: E402
from server.main import build_server  # noqa: E402
from server.roles import token_sha256  # noqa: E402
from test_server_harness import connect, recv_type, register  # noqa: E402

ALICE, BOB, CAROL = "alice", "bob", "carol"
TOKENS = {ALICE: "a" * 64, BOB: "b" * 64, CAROL: "c" * 64}
POLL = 0.05


def run(coro):
    return asyncio.run(coro)


def write(path, config):
    jc.write_config(path, config)


@pytest.fixture
def config_path(tmp_path):
    path = tmp_path / "ai-connect" / "config.yaml"
    path.parent.mkdir()
    config = installer._example()  # pylint: disable=protected-access
    config["server"]["port"] = 0
    config["auth"]["peers"] = {ALICE: token_sha256(TOKENS[ALICE]), BOB: token_sha256(TOKENS[BOB])}
    write(path, config)
    return path


def edit_peers(path, change):
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(config["auth"]["peers"])
    write(path, config)


class Bridge:
    def __init__(self, config_path, tmp_path):
        self.server = build_server(server_settings(yaml.safe_load(config_path.read_text(encoding="utf-8"))),
                                   db_path=str(tmp_path / "messages.db"), config_path=config_path)
        self.server.reload_seconds = POLL

    async def __aenter__(self):
        await self.server.start()
        return self.server

    async def __aexit__(self, *exc):
        await self.server.stop()


async def wait_reloaded(server, at_least: int = 2) -> None:
    # A couple of polls past the edit
    await asyncio.sleep(POLL * (at_least + 2))


async def closed_with(ws, timeout=3.0):
    try:
        while True:
            await asyncio.wait_for(ws.recv(), timeout)
    except ConnectionClosed as err:
        return err.rcvd.code if err.rcvd else None


def get_join(port, secret_hex, name):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", jc.JOIN_PATH, headers={jc.SECRET_HEADER: secret_hex, jc.NAME_HEADER: name})
        response = connection.getresponse()
        return response.status, response.read().decode()
    finally:
        connection.close()


# --- revocation -----------------------------------------------------------------

def test_revoked_peer_is_disconnected_and_cannot_return(config_path, tmp_path):
    async def go():
        async with Bridge(config_path, tmp_path) as server:
            async with connect(server, TOKENS[ALICE]) as alice, connect(server, TOKENS[BOB]) as bob:
                assert (await register(alice, ALICE))["type"] == "registered"
                assert (await register(bob, BOB))["type"] == "registered"
                edit_peers(config_path, lambda peers: peers.pop(BOB))
                code = await closed_with(bob)
                # Alice, still in the table, keeps her connection
                await alice.send(json.dumps({"type": "ping"}))
                assert (await recv_type(alice, "pong"))["type"] == "pong"
            with pytest.raises(InvalidStatus) as err:
                async with connect(server, TOKENS[BOB]):
                    pass
            return code, err.value.response.status_code

    code, status = run(go())
    assert code == 1008
    assert status == 401


def test_replaced_token_closes_the_old_connection(config_path, tmp_path):
    async def go():
        async with Bridge(config_path, tmp_path) as server:
            async with connect(server, TOKENS[BOB]) as bob:
                await register(bob, BOB)
                edit_peers(config_path, lambda peers: peers.__setitem__(BOB, token_sha256("new" * 22)))
                return await closed_with(bob)

    assert run(go()) == 1008


def test_new_peer_is_accepted_with_no_restart(config_path, tmp_path):
    async def go():
        async with Bridge(config_path, tmp_path) as server:
            with pytest.raises(InvalidStatus):
                async with connect(server, TOKENS[CAROL]):
                    pass
            edit_peers(config_path, lambda peers: peers.__setitem__(CAROL, token_sha256(TOKENS[CAROL])))
            await wait_reloaded(server)
            async with connect(server, TOKENS[CAROL]) as carol:
                return await register(carol, CAROL)

    assert run(go())["type"] == "registered"


@pytest.mark.parametrize("broken", [
    "auth: [this is: not yaml",                          # does not parse
    "server: {port: 0}\nauth: {peers: {bob: nothex}}\n",  # parses, invalid auth
    "just a string\n",                                  # not a mapping
])
def test_broken_config_keeps_the_old_table(config_path, tmp_path, caplog, broken):
    async def go():
        async with Bridge(config_path, tmp_path) as server:
            async with connect(server, TOKENS[BOB]) as bob:
                await register(bob, BOB)
                config_path.write_text(broken, encoding="utf-8")
                await wait_reloaded(server)
                # Still connected, and a new connection with the old table's token works
                await bob.send(json.dumps({"type": "ping"}))
                pong = await recv_type(bob, "pong")
                async with connect(server, TOKENS[ALICE]) as alice:
                    registered = await register(alice, ALICE)
                return pong, registered

    with caplog.at_level(logging.ERROR):
        pong, registered = run(go())
    assert pong["type"] == "pong" and registered["type"] == "registered"
    assert "auth_reload_failed" in caplog.text


def test_fixing_a_broken_config_is_picked_up(config_path, tmp_path):
    good = config_path.read_text(encoding="utf-8")

    async def go():
        async with Bridge(config_path, tmp_path) as server:
            config_path.write_text("auth: [broken", encoding="utf-8")
            await wait_reloaded(server)
            config = yaml.safe_load(good)
            config["auth"]["peers"][CAROL] = token_sha256(TOKENS[CAROL])
            write(config_path, config)
            await wait_reloaded(server)
            async with connect(server, TOKENS[CAROL]) as carol:
                return await register(carol, CAROL)

    assert run(go())["type"] == "registered"


def test_bridge_without_a_config_path_never_reloads(tmp_path):
    async def go():
        async with h.running_bridge(tmp_path) as server:
            return await server.reload_auth(), server._reload_task  # pylint: disable=protected-access

    assert run(go()) == (False, None)


# --- the join endpoint ------------------------------------------------------------

def test_join_code_redeems_over_the_bridge_and_the_peer_connects_at_once(config_path, tmp_path, caplog):
    async def go():
        async with Bridge(config_path, tmp_path) as server:
            code = jc.decode(jc.create_invite(config_path, CAROL, 3600, "127.0.0.1", server.bound_port))
            status, body = await asyncio.to_thread(get_join, server.bound_port, code.secret.hex(), CAROL)
            token = json.loads(body)["token"]
            # No poll wait: redemption swaps the table itself
            async with connect(server, token) as carol:
                registered = await register(carol, CAROL)
            again = await asyncio.to_thread(get_join, server.bound_port, code.secret.hex(), CAROL)
            return status, token, registered, again

    # INFO, the Bridge's own level: websockets' DEBUG lines echo every request header, the
    # handshake's Bearer token included, for every connection alike
    with caplog.at_level(logging.INFO):
        status, token, registered, again = run(go())
    assert status == 200 and registered["type"] == "registered"
    assert again == (403, jc.GENERIC_REFUSAL + "\n")
    assert token not in caplog.text


@pytest.mark.parametrize("case", ["unknown", "wrong_name", "expired", "not_hex"])
def test_every_refusal_is_the_same_403(config_path, tmp_path, case):
    async def go():
        async with Bridge(config_path, tmp_path) as server:
            expiry = 60
            code = jc.decode(jc.create_invite(config_path, CAROL, expiry, "127.0.0.1", server.bound_port))
            secret, name = code.secret.hex(), CAROL
            if case == "unknown":
                secret = "00" * 16
            elif case == "wrong_name":
                name = "mallory"
            elif case == "not_hex":
                secret = "zz"
            else:
                store = jc.invites_path(config_path)
                data = json.loads(store.read_text(encoding="utf-8"))
                data["invites"][-1]["expires"] = 1
                store.write_text(json.dumps(data), encoding="utf-8")
            return await asyncio.to_thread(get_join, server.bound_port, secret, name)

    assert run(go()) == (403, jc.GENERIC_REFUSAL + "\n")


def test_failed_redemptions_are_rate_limited(config_path, tmp_path):
    async def go():
        async with Bridge(config_path, tmp_path) as server:
            code = jc.decode(jc.create_invite(config_path, CAROL, 3600, "127.0.0.1", server.bound_port))
            statuses = [(await asyncio.to_thread(get_join, server.bound_port, "00" * 16, CAROL))[0]
                        for _ in range(6)]
            # Even the right code waits now: the limiter answers before the store is read
            right = await asyncio.to_thread(get_join, server.bound_port, code.secret.hex(), CAROL)
            return statuses, right[0]

    statuses, right = run(go())
    assert statuses[:5] == [403] * 5 and statuses[5] == 429
    assert right == 429


def test_config_broken_mid_redemption_is_a_503_not_a_crash(config_path, tmp_path, monkeypatch, caplog):
    """config.yaml can break between redeem's check and the peer's write: a 503, and its text is not logged."""
    secret = "e" * 40

    def broken(_path, _secret, _name, **_kwargs):
        yaml.safe_load(f"auth: {{peers: *{secret}}}\n")  # raises, quoting the alias

    async def go():
        async with Bridge(config_path, tmp_path) as server:
            monkeypatch.setattr(jc, "redeem", broken)
            return await asyncio.to_thread(get_join, server.bound_port, "00" * 16, CAROL)

    with caplog.at_level(logging.INFO):
        status, body = run(go())
    assert status == 503 and body == "The Bridge could not record the join\n"
    assert "join_failed" in caplog.text and secret not in caplog.text
    failed = [r.getMessage() for r in caplog.records if "join_failed" in r.getMessage()]
    assert failed and "reason" not in json.loads(failed[0])


# Made-up values in the shapes a token takes: each as an auth.peers key, a mapping written backwards
TOKEN_SHAPES = {
    "hex": "d" * 64,
    "base64": "Zm9v+YmFy/YmF6+cXV4/Zm9vYmFyYmF6cXV4Zm9vYg==",
    "urlsafe-base64": "Zm9v-YmFy_YmF6-cXV4_Zm9vYmFyYmF6cXV4Zm9",
    "uuid": "123e4567-e89b-12d3-a456-426614174000",
}


@pytest.mark.parametrize("case", ["server", *TOKEN_SHAPES])
def test_a_join_refused_by_the_config_check_logs_why(config_path, tmp_path, caplog, case):
    token = TOKEN_SHAPES.get(case, "")

    async def go():
        async with Bridge(config_path, tmp_path) as server:
            code = jc.decode(jc.create_invite(config_path, CAROL, 3600, "127.0.0.1", server.bound_port))
            config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            if case == "server":
                config["server"]["rate_per_second"] = 0
            else:  # a mapping written backwards: the config check names the key
                config["auth"]["peers"][token] = "desk"
            write(config_path, config)
            status = (await asyncio.to_thread(get_join, server.bound_port, code.secret.hex(), CAROL))[0]
            await server.reload_auth()  # the reload's line for the same file, not left to the poll's timing
            return status

    with caplog.at_level(logging.INFO):
        assert run(go()) == 503
    failed = [json.loads(r.getMessage()) for r in caplog.records if "join_failed" in r.getMessage()]
    assert len(failed) == 1
    # What to fix, and where to see the rest; nothing out of the file
    setting = "server.rate_per_second" if case == "server" else "auth.peers"
    assert failed[0]["reason"] == (f"config.yaml: {setting} is not accepted; run `ai-connect bridge list` on the "
                                   "Bridge for the details")
    if token:  # in no line at all: the reload's auth_reload_failed saw the same file
        assert token not in caplog.text and token[:12] not in caplog.text


# --- no config.yaml value in any log ----------------------------------------------

# A value under the wrong !! tag: PyYAML raises what is no YAMLError, and quotes the value (bool: lower-cased)
BAD_TAGS = ["!!int", "!!float", "!!bool", "!!timestamp"]
FOR_DETAILS = "; run `ai-connect bridge list` on the Bridge for the details"
BAD_TAG_DETAIL = "config.yaml holds a value that cannot be read; check any !! tag, date or number"


def absent(token: str, text: str) -> bool:
    return token[:12].lower() not in text.lower()


def logged(caplog, event: str) -> list[dict]:
    return [json.loads(r.getMessage()) for r in caplog.records if f'"{event}"' in r.getMessage()]


def spoil(config_path, case: str, token: str) -> None:
    """Make config.yaml one the Bridge refuses, with token where the refusal or the parser would quote it."""
    if case in BAD_TAGS:
        with open(config_path, "a", encoding="utf-8") as handle:
            handle.write(f"note: {case} {token}\n")
    elif case == "syntax":
        config_path.write_text(f"auth: {{token: {token}\n", encoding="utf-8")
    else:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if case == "backwards":
            config["auth"]["peers"][token] = "desk"
        else:
            config["server"]["host"] = token
        write(config_path, config)


@pytest.mark.parametrize("shape", TOKEN_SHAPES)
def test_a_refused_reload_logs_the_setting_not_the_key(config_path, caplog, shape):
    token = TOKEN_SHAPES[shape]
    reloader = AuthReloader(config_path)
    assert reloader.check() is not None
    spoil(config_path, "backwards", token)
    with caplog.at_level(logging.DEBUG):
        assert reloader.check() is None
    assert [e["detail"] for e in logged(caplog, "auth_reload_failed")] == [
        "config.yaml: auth.peers is not accepted" + FOR_DETAILS]
    assert absent(token, caplog.text)


@pytest.mark.parametrize("tag", BAD_TAGS)
def test_a_reload_of_a_badly_tagged_value_does_not_log_it(config_path, caplog, tag):
    token = TOKEN_SHAPES["uuid"]
    reloader = AuthReloader(config_path)
    assert reloader.check() is not None
    spoil(config_path, tag, token)
    with caplog.at_level(logging.DEBUG):
        assert reloader.check() is None
    assert [e["detail"] for e in logged(caplog, "auth_reload_failed")] == [BAD_TAG_DETAIL]
    assert absent(token, caplog.text)


def test_a_join_over_a_badly_tagged_config_is_answered_and_logs_only_the_type(config_path, tmp_path, caplog):
    token = TOKEN_SHAPES["uuid"]

    async def go():
        async with Bridge(config_path, tmp_path) as server:
            code = jc.decode(jc.create_invite(config_path, CAROL, 3600, "127.0.0.1", server.bound_port))
            spoil(config_path, "!!bool", token)  # KeyError: none of the types the join path named
            return (await asyncio.to_thread(get_join, server.bound_port, code.secret.hex(), CAROL))[0]

    with caplog.at_level(logging.DEBUG):
        assert run(go()) == 503
    assert [e["error"] for e in logged(caplog, "join_failed")] == ["KeyError"]
    assert absent(token, caplog.text)


START_REFUSALS = {
    "backwards": "config.yaml: auth.peers is not accepted" + FOR_DETAILS,
    **{tag: BAD_TAG_DETAIL for tag in BAD_TAGS},
    "syntax": "line 2, column 1",
}


@pytest.mark.parametrize(("case", "shape"), [
    *[("backwards", shape) for shape in TOKEN_SHAPES],
    *[(case, "uuid") for case in START_REFUSALS if case != "backwards"],
])
def test_a_refused_start_names_what_to_fix_and_quotes_nothing(config_path, caplog, monkeypatch, case, shape):
    token = TOKEN_SHAPES[shape]
    spoil(config_path, case, token)
    # Both names of the path: the live config is never read
    monkeypatch.setattr(config_loader, "CONFIG_PATH", config_path)
    monkeypatch.setattr(bridge_main, "CONFIG_PATH", config_path)
    with caplog.at_level(logging.DEBUG), pytest.raises(SystemExit) as stopped:
        run(bridge_main.run_server())
    assert str(stopped.value) == f"AI-Connect Bridge not started: {START_REFUSALS[case]}"
    assert [e["detail"] for e in logged(caplog, "start_refused")] == [START_REFUSALS[case]]
    # The journal gets no traceback ending in the refused exception's own message
    assert stopped.value.__suppress_context__ and stopped.value.__cause__ is None
    assert absent(token, caplog.text + str(stopped.value))


def test_a_start_that_cannot_parse_the_config_stops_before_logging_is_set_up(config_path, monkeypatch):
    token = TOKEN_SHAPES["uuid"]
    spoil(config_path, "syntax", token)
    monkeypatch.setattr(config_loader, "CONFIG_PATH", config_path)
    # setup_logging reads the file too: reaching it would raise PyYAML's quoting error
    with pytest.raises(SystemExit) as stopped:
        bridge_main.main()
    assert "line 2, column 1" in str(stopped.value) and absent(token, str(stopped.value))


@pytest.mark.parametrize("shape", TOKEN_SHAPES)
@pytest.mark.parametrize("allowed", [False, True], ids=["refused", "allowed"])
def test_a_listen_address_warning_or_refusal_does_not_log_server_host(config_path, caplog, monkeypatch, shape,
                                                                      allowed):
    token = TOKEN_SHAPES[shape]
    spoil(config_path, "host", token)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["server"]["allow_public_listen"] = allowed
    # No DNS in a test: the reason the real listen_refusal gives for a name that does not resolve
    monkeypatch.setattr(bridge_main, "listen_refusal",
                        lambda host: f"'{host}' cannot be resolved, so where it would listen is unknown")
    settings = server_settings(config)
    with caplog.at_level(logging.DEBUG):
        if allowed:
            bridge_main.check_listen_address(settings)
        else:
            with pytest.raises(ValueError, match="allow_public_listen") as refused:
                bridge_main.check_listen_address(settings)
            assert absent(token, str(refused.value))
    assert "server.host" in caplog.text and "allow" in caplog.text
    assert absent(token, caplog.text)


def test_failing_redemptions_are_rate_limited_and_keep_the_code(config_path, tmp_path, monkeypatch):
    def broken(_path, _name):
        raise OSError("disk full")

    redeem = jc.redeem

    async def go():
        async with Bridge(config_path, tmp_path) as server:
            code = jc.decode(jc.create_invite(config_path, CAROL, 3600, "127.0.0.1", server.bound_port))
            with monkeypatch.context() as patch:
                patch.setattr(jc, "redeem", lambda *args, **kwargs: redeem(*args, add_peer=broken, **kwargs))
                statuses = [(await asyncio.to_thread(get_join, server.bound_port, code.secret.hex(), CAROL))[0]
                            for _ in range(6)]
            return statuses, code

    statuses, code = run(go())
    assert statuses == [503] * 5 + [429]
    assert jc.redeem(config_path, code.secret, CAROL)


def test_join_endpoint_is_off_without_a_config(tmp_path):
    async def go():
        async with h.running_bridge(tmp_path) as server:
            return await asyncio.to_thread(get_join, server.bound_port, "00" * 16, CAROL)

    assert run(go())[0] == 404


def test_a_yaml_error_logs_its_place_not_the_text_and_only_once(config_path, caplog):
    """The offending YAML can be a token: only the error type and line/column are logged, once per file."""
    from server.auth_reload import AuthReloader  # pylint: disable=import-outside-toplevel
    secret = "f" * 40
    reloader = AuthReloader(config_path)
    assert reloader.check() is not None  # the good file first
    # An undefined alias: PyYAML's own message quotes its name ("found undefined alias '<secret>'")
    config_path.write_text(f"auth: {{peers: *{secret}}}\n", encoding="utf-8")
    with caplog.at_level(logging.ERROR):
        assert reloader.check() is None
        assert reloader.check() is None
    failures = [r.getMessage() for r in caplog.records if "auth_reload_failed" in r.getMessage()]
    assert len(failures) == 1 and secret not in failures[0] and "line " in failures[0]
