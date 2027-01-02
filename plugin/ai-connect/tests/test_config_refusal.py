"""A config the Bridge's loader rejects, for server: as much as auth:, is never reported as in effect (CLDDEV-310).

The hot reload reads server: too and keeps the old auth table on any error, so a revocation written beside a
bad server: value does nothing. Must-refuse: every writer and report on such a file, with no file changed and
no join code spent; the reloader outlives any value. Must-allow: valid revocations, the deprecated
bridge.port, tls.required, port 0, a changed server: value, a fresh Bridge config, repairing auth.peers.
"""

# ruff: noqa: F811  (the pytest fixtures imported from the sibling test files)
import argparse
import asyncio
import hashlib
import json
import logging

import pytest
import yaml

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first
from test_auth_peers_rules import GOOD, OTHER, ai, base_config, config_tool, loads, make_config, no_real_files, snapshot  # noqa: E501,F401  # pylint: disable=unused-import
from test_server_auth_reload import BOB, TOKENS, Bridge, closed_with, config_path, wait_reloaded  # noqa: F401  # pylint: disable=unused-import
from test_server_harness import connect, register

import ai_connect_cli as cli  # noqa: E402
import installer  # noqa: E402
import join_codes as jc  # noqa: E402
import deploy  # noqa: E402  # pylint: disable=import-error
from config_loader import config_refusal  # noqa: E402
from server.auth_reload import AuthReloader  # noqa: E402


def _server(**values):
    def change(config):
        config["server"].update(values)
    return change


def _tls(**values):
    def change(config):
        config["server"].setdefault("tls", {}).update(values)
    return change


def _no_port(config):
    del config["server"]["port"]
    config.get("bridge", {}).pop("port", None)


BROKEN = {
    "rate-zero": _server(rate_per_second=0),
    "rate-inf": _server(rate_per_second=float("inf")),
    "rate-inf-with-burst": _server(rate_per_second=float("inf"), rate_burst=5),
    "rate-nan": _server(rate_per_second=float("nan")),
    "rate-nan-with-burst": _server(rate_per_second=float("nan"), rate_burst=5),
    "no-port": _no_port,
    "tls-enabled-a-string": _tls(enabled="yes"),
    "server-a-string": lambda c: c.update(server="sekrit-server-text"),
    "server-a-number": lambda c: c.update(server=5),
    "no-host-and-rate-zero": lambda c: (c["server"].pop("host"), c["server"].update(rate_per_second=0)),
    # Values that hold what looks like a token, as a mis-indented mapping would: never printed
    "rate-holds-a-mapping": _server(rate_per_second={"token": "sekrit"}),
    "port-a-string": _server(port="sekrit"),
    "tls-port-a-string": _tls(port="sekrit"),
    "duplicate-token": lambda c: c["auth"]["peers"].update(twin=OTHER),
}


def broken_config(path, change, peers=None):
    config = base_config({"desk": GOOD, "keep": OTHER} if peers is None else peers)
    change(config)
    jc.write_config(path, config)
    return path


@pytest.fixture(params=BROKEN.values(), ids=BROKEN)
def broken(request, make_config, monkeypatch):
    path = broken_config(make_config({}), request.param)
    monkeypatch.setattr(config_tool, "CONFIG_PATH", path)
    monkeypatch.setattr(config_tool.installer, "_save_config",
                        lambda config, config_path=path: jc.write_config(config_path, config))
    return path


def assert_refused_revocation(text):
    assert "still works" in text
    assert "within a few seconds" not in text and "within seconds" not in text
    assert "sekrit" not in text


def test_every_broken_value_is_one_the_bridge_rejects(broken):
    try:
        ok = loads(broken)
    except OverflowError:
        ok = False
    assert not ok
    why = config_refusal(jc.read_config(broken))
    assert why and "sekrit" not in why


def test_cli_revoke_says_it_is_not_in_effect_both_times(capsys, broken):
    for _ in range(2):
        code, out, err = ai(capsys, broken, "bridge", "revoke", "--name", "desk")
        assert code != 0, out
        assert_refused_revocation(out + err)
    assert "desk" not in jc.read_config(broken)["auth"]["peers"]


def test_installer_revoke_says_it_is_not_in_effect_both_times(broken):
    for _ in range(2):
        with pytest.raises(SystemExit) as refused:
            installer.revoke_peer("desk", broken)
        assert_refused_revocation(str(refused.value.code))
    assert "desk" not in jc.read_config(broken)["auth"]["peers"]


def test_config_tool_revoke_says_it_is_not_in_effect_both_times(broken, monkeypatch):
    revoke = installer.revoke_peer
    monkeypatch.setattr(config_tool.installer, "revoke_peer", lambda name: revoke(name, broken))
    for _ in range(2):
        with pytest.raises(SystemExit) as refused:
            config_tool.cmd_revoke(argparse.Namespace(name="desk"))
        assert_refused_revocation(str(refused.value.code))
    assert "desk" not in jc.read_config(broken)["auth"]["peers"]


def test_list_status_and_inspect_report_it(capsys, broken):
    before = snapshot(broken.parent)
    code, out, err = ai(capsys, broken, "bridge", "list")
    assert code != 0 and "REFUSED" in out, out + err
    code, out2, err = ai(capsys, broken, "status", "--offline")
    assert code != 0 and "the Bridge refuses" in out2, out2 + err
    reason = config_tool.cmd_inspect(None)["auth_refusal"]
    assert reason
    assert "sekrit" not in out + out2 + reason
    assert snapshot(broken.parent) == before


@pytest.mark.parametrize("argv", [["bridge", "token", "--name", "new"],
                                  ["bridge", "invite", "--name", "new", "--plain", "--host", "127.0.0.1",
                                   "--port", "9999"]], ids=["token", "invite"])
def test_cli_writers_change_nothing(capsys, broken, argv):
    before = snapshot(broken.parent)
    code, out, err = ai(capsys, broken, *argv)
    assert code != 0, out
    assert "sekrit" not in out + err
    assert snapshot(broken.parent) == before


def test_other_writers_change_nothing(broken, monkeypatch):
    monkeypatch.setattr(installer, "check_config", lambda *_a, **_k: None)
    before = snapshot(broken.parent)
    with pytest.raises(SystemExit):
        installer._add_peer("new", broken)  # pylint: disable=protected-access
    with pytest.raises(ValueError):
        jc.add_peer_locked(broken, "new")
    with pytest.raises(ValueError):
        jc.create_invite(broken, "new", 3600, "127.0.0.1", 9999)
    for name, digest in (("new", "c" * 64), ("desk", GOOD)):  # a new peer, and one already there
        with pytest.raises(SystemExit):
            config_tool.cmd_enrol(argparse.Namespace(name=name, sha256=digest))
    for role in ("observer", "user"):
        with pytest.raises(SystemExit):
            installer.create_token(role, broken)
        assert not installer.TOKEN_PATHS[role].exists()
    with pytest.raises(SystemExit):
        installer.check_auth(broken)
    assert snapshot(broken.parent) == before


def test_a_join_code_is_not_spent_on_a_broken_config(broken):
    secret = b"s" * jc.SECRET_BYTES
    jc.write_invites(jc.invites_path(broken), [{"name": "new", "secret_sha256": jc.sha256_hex(secret),
                                                "expires": 2_000, "used": None}], 1_000)
    before = snapshot(broken.parent)
    with pytest.raises(ValueError):
        jc.redeem(broken, secret, "new", clock=lambda: 1_000)
    assert snapshot(broken.parent) == before


def test_revoking_a_name_that_was_never_there_does_not_claim_it_was_removed(capsys, make_config):
    path = broken_config(make_config({}), BROKEN["rate-zero"])
    code, out, err = ai(capsys, path, "bridge", "revoke", "--name", "ghost")
    assert code != 0
    assert "is removed" not in out + err and "still works" in err


@pytest.mark.parametrize("change", [BROKEN["rate-inf"], BROKEN["server-a-string"]], ids=["inf", "string"])
def test_the_reloader_outlives_it_and_the_repair_revokes(config_path, tmp_path, caplog, change):
    good = yaml.safe_load(config_path.read_text(encoding="utf-8"))

    async def go():
        async with Bridge(config_path, tmp_path) as server:
            async with connect(server, TOKENS[BOB]) as bob:
                await register(bob, BOB)
                config = json.loads(json.dumps(good))
                del config["auth"]["peers"][BOB]
                change(config)
                jc.write_config(config_path, config)
                await wait_reloaded(server)
                assert not server._reload_task.done()  # pylint: disable=protected-access
                del config["server"]
                config["server"] = good["server"]
                jc.write_config(config_path, config)
                return await closed_with(bob)

    with caplog.at_level(logging.ERROR):
        closed = asyncio.run(go())
    assert closed == 1008
    assert "auth_reload_failed" in caplog.text and "sekrit" not in caplog.text


def test_the_reloader_logs_only_the_type_of_an_unexpected_error(config_path, caplog, monkeypatch):
    reloader = AuthReloader(config_path)

    def boom(_config):
        raise RuntimeError("sekrit")

    monkeypatch.setattr("server.auth_reload.server_settings", boom)
    with caplog.at_level(logging.ERROR):
        assert reloader.check() is None
    assert "RuntimeError" in caplog.text and "sekrit" not in caplog.text


# ---------------------------------------------------------------- must allow


def _deprecated_port(config):
    del config["server"]["port"]
    config["bridge"] = {"port": 0}


@pytest.mark.parametrize("change", [lambda c: None, _deprecated_port, _tls(required=True), _server(port=0),
                                    _server(rate_per_second=0.5, max_message_bytes=1024)],
                         ids=["plain", "bridge.port", "tls-required", "port-0", "changed-value"])
def test_a_valid_config_revokes(capsys, make_config, change):
    path = broken_config(make_config({}), change)
    assert config_refusal(jc.read_config(path)) is None
    code, out, err = ai(capsys, path, "bridge", "revoke", "--name", "desk")
    assert code == 0, out + err
    assert "within a few seconds" in out


def test_a_valid_revoke_closes_the_running_bridges_connection(capsys, config_path, tmp_path):
    async def go():
        async with Bridge(config_path, tmp_path) as server:
            async with connect(server, TOKENS[BOB]) as bob:
                await register(bob, BOB)
                config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
                config["server"]["rate_per_second"] = 3  # changed but valid: auth still reloads
                jc.write_config(config_path, config)
                code = await asyncio.to_thread(cli.main, ["--config", str(config_path), "bridge", "revoke",
                                                          "--name", BOB])
                return code, await closed_with(bob)

    code, closed = asyncio.run(go())
    assert code == 0 and closed == 1008


def test_a_fresh_bridge_config_is_written(tmp_path, monkeypatch):
    answers = iter(["bridgehost", "127.0.0.1"])
    monkeypatch.setattr(installer, "_ask", lambda *_a, **_k: next(answers))
    path = tmp_path / "new" / "config.yaml"
    installer.write_config(True, path)
    config = jc.read_config(path)
    assert config_refusal(config) is None
    assert config["auth"]["peers"]["bridgehost"] == hashlib.sha256(config["client"]["token"].encode()).hexdigest()
    assert installer.TOKEN_PATHS["observer"].exists() and installer.TOKEN_PATHS["user"].exists()


# ---------------------------------------------------------------- deploy and the TLS commands


@pytest.fixture
def box(tmp_path, monkeypatch):
    """deploy.py over a real config_tool, with the tailnet and the service stubbed; .path sets the config."""
    served = []

    class Box:
        services = served

        def path(self, path):
            monkeypatch.setattr(config_tool, "CONFIG_PATH", path)
            monkeypatch.setattr(deploy, "CONFIG_FILE", path)

    def helper(command, *args):
        assert command == "revoke"
        revoke = installer.revoke_peer
        with monkeypatch.context() as patch:
            patch.setattr(config_tool.installer, "revoke_peer",
                          lambda name: revoke(name, config_tool.CONFIG_PATH))
            try:
                return config_tool.cmd_revoke(argparse.Namespace(name=args[0]))
            except SystemExit as err:
                raise deploy.Failure(str(err.code)) from None

    monkeypatch.setattr(deploy, "inspect_config", lambda: config_tool.cmd_inspect(None))
    monkeypatch.setattr(deploy, "config_tool", helper)
    monkeypatch.setattr(deploy, "step_service", lambda _r: served.append(True))
    monkeypatch.setattr(deploy, "TOKEN_DIR", tmp_path / "peer-tokens")
    monkeypatch.setattr(deploy, "RESTART_PENDING", tmp_path / "pending")
    monkeypatch.setattr(deploy.tsadmin, "access_token", lambda: "t")
    monkeypatch.setattr(deploy.tsadmin, "list_devices", lambda _t: [])
    return Box()


def remove(name, dry_run=False):
    return deploy.cmd_remove(argparse.Namespace(name=name, yes=True, dry_run=dry_run))


def test_deploy_remove_never_reports_success_on_it(capsys, broken, box):
    box.path(broken)
    with pytest.raises(deploy.Failure) as first:  # provisioned: config_tool revoke says so
        remove("desk")
    assert_refused_revocation(str(first.value))
    for dry_run in (False, True):  # already gone from auth.peers
        with pytest.raises(deploy.Failure) as again:
            remove("desk", dry_run)
        assert_refused_revocation(str(again.value))
    assert "not provisioned" not in capsys.readouterr().out
    assert not box.services  # no restart of the Bridge onto a config it refuses


def test_deploy_list_reports_it(capsys, broken, box):
    box.path(broken)
    assert deploy.cmd_list(None) != 0
    out = capsys.readouterr().out
    assert "REFUSED" in out and "sekrit" not in out and "not a Bridge here" not in out


@pytest.mark.parametrize("value", ["sekrit", 5], ids=["string", "number"])
def test_deploy_list_reports_a_bad_server_section_with_no_peers(capsys, make_config, box, value):
    path = make_config({})
    box.path(broken_config(path, lambda c: c.update(server=value), peers={}))
    assert deploy.cmd_list(None) != 0
    assert "REFUSED" in capsys.readouterr().out


def test_deploy_takes_a_client_machine_and_a_good_bridge(capsys, make_config, box):
    path = make_config({})
    jc.write_config(path, {"client": {"name": "laptop", "bridge_url": "ws://100.64.0.1:9999"}})
    box.path(path)
    assert deploy.cmd_list(None) == 0
    assert "not a Bridge here" in capsys.readouterr().out
    box.path(make_config({"desk": GOOD}))
    assert remove("ghost") == 0
    assert "not provisioned" in capsys.readouterr().out
    assert deploy.cmd_list(None) == 0


TLS_COMMANDS = [["tls", "allow-plain"], ["tls", "allow-plain", "--dry-run"], ["tls", "status"], ["cert", "show"],
                ["cert", "rotate"], ["cert", "rotate", "--dry-run"]]


@pytest.mark.parametrize("command", TLS_COMMANDS, ids=" ".join)
def test_tls_commands_refuse_it_and_change_nothing(capsys, broken, command):
    config = jc.read_config(broken)
    if isinstance(config["server"], dict):
        config["server"]["tls"] = {"required": True, **(config["server"].get("tls") or {})}
        jc.write_config(broken, config)
    before = snapshot(broken.parent)
    code, out, err = ai(capsys, broken, "bridge", *command)
    assert code != 0, out
    assert "done:" not in out and "sekrit" not in out + err
    assert snapshot(broken.parent) == before


def test_tls_commands_work_on_a_good_config(capsys, make_config):
    path = broken_config(make_config({}), _tls(required=True))
    for command in (["cert", "show"], ["cert", "rotate"], ["tls", "status"], ["tls", "allow-plain"]):
        code, out, err = ai(capsys, path, "bridge", *command)
        assert code == 0, out + err
    assert jc.read_config(path)["server"]["tls"]["required"] is False


# ---------------------------------------------------------------- what the operator is told (CLDDEV-326)


@pytest.mark.parametrize("change", [BROKEN["rate-zero"], BROKEN["server-a-string"], lambda c: c.update(auth="sekrit")],
                         ids=["rate-zero", "server-a-string", "auth-a-string"])
def test_status_reports_a_refused_bridge_config_with_no_peers(capsys, make_config, change):
    path = broken_config(make_config({}), change, peers={})
    code, out, err = ai(capsys, path, "status", "--offline")
    assert code != 0 and "the Bridge refuses this config" in out, out + err
    assert "sekrit" not in out + err


@pytest.mark.parametrize("client_only", [True, False], ids=["client-sections", "template"])
def test_status_says_nothing_about_a_bridge_on_a_good_config_with_no_peers(capsys, make_config, client_only):
    path = make_config({})
    if client_only:
        jc.write_config(path, {"client": {"name": "laptop", "token": "a" * 64,
                                          "bridge_url": "ws://100.64.0.1:9999"}})
    code, out, err = ai(capsys, path, "status", "--offline")
    assert code == 0 and "refuses" not in out, out + err


def test_revoke_dry_run_on_a_refused_config_is_not_already_done(capsys, broken):
    before = snapshot(broken.parent)
    code, out, err = ai(capsys, broken, "bridge", "revoke", "--name", "ghost", "--dry-run")
    assert code != 0 and "already done" not in out, out + err
    assert_refused_revocation(out + err)
    assert snapshot(broken.parent) == before


def test_revoke_dry_run_on_a_good_config_is_already_done(capsys, make_config):
    code, out, err = ai(capsys, make_config({"desk": GOOD}), "bridge", "revoke", "--name", "ghost", "--dry-run")
    assert code == 0 and "already done" in out, out + err


@pytest.fixture
def status(box, tmp_path, monkeypatch):
    """deploy status over the real inspect, everything outside the config stubbed; returns the ports checked."""
    checked = []
    for name, value in (("venv_python", lambda: "python"), ("deps_ok", lambda _p: True),
                        ("backend_state", lambda: "Stopped"), ("ts_prefs", lambda: None),
                        ("service_state", lambda: "active"), ("firewall_kind", lambda: "ufw"),
                        ("IS_ROOT", True), ("firewall_present", lambda _k, _s, port: checked.append(port))):
        monkeypatch.setattr(deploy, name, value)
    monkeypatch.setattr(deploy, "config_tool", lambda *_args: {"result": "ok"})

    def run(path):
        box.path(path)
        return deploy.cmd_status(argparse.Namespace(vpn_subnet="100.64.0.0/10")), checked

    return run


@pytest.mark.parametrize("port", ["sekrit", [1], {"token": "sekrit"}, 99999, -1, "", [], {}, False, True],
                         ids=["string", "list", "mapping", "too-high", "negative", "empty-string", "empty-list",
                              "empty-mapping", "false", "true"])
def test_deploy_status_takes_a_port_that_is_none(capsys, make_config, status, port):
    code, checked = status(broken_config(make_config({}), _server(port=port)))
    out = capsys.readouterr().out
    assert code != 0 and "REFUSED" in out and "not a port number" in out
    assert "sekrit" not in out and not checked


def test_deploy_status_does_not_check_another_port_for_port_0(capsys, make_config, status):
    code, checked = status(make_config({"desk": GOOD}))  # port 0: any free port, which the Bridge takes
    assert code == 0 and not checked and "not a port number" in capsys.readouterr().out


def test_deploy_status_checks_the_default_port_with_no_server_port(capsys, make_config, status):
    path = make_config({})
    jc.write_config(path, {"client": {"name": "laptop", "bridge_url": "ws://100.64.0.1:9999"}})
    code, checked = status(path)
    assert code == 0 and checked[0] == deploy.DEFAULT_PORT and "not a port number" not in capsys.readouterr().out


@pytest.mark.parametrize("change", [BROKEN["rate-zero"], lambda _c: None], ids=["refused", "good"])
def test_deploy_status_exit_code_follows_the_refusal(capsys, make_config, status, change):
    path = broken_config(make_config({"desk": GOOD}), lambda c: (c["server"].update(port=9999), change(c)))
    refused = bool(config_refusal(jc.read_config(path)))
    code, checked = status(path)
    out = capsys.readouterr().out
    assert (code != 0) is refused and ("REFUSED" in out) is refused
    assert checked and "not a port number" not in out
