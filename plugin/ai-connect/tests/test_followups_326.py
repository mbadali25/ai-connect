"""The low findings left on CLDDEV-326 after 0.2.47, each with what must be refused and what must still work."""

# ruff: noqa: F811  (the pytest fixtures imported from the sibling test files)
import argparse
import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first
from test_auth_peers_rules import GOOD, OTHER, ai, base_config, config_tool, make_config, no_real_files, snapshot  # noqa: E501,F401  # pylint: disable=unused-import

import ai_connect_cli as cli  # noqa: E402
import installer  # noqa: E402
import join_codes as jc  # noqa: E402
from config_loader import client_settings, shown_url  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
UNREADABLE_AUTH = {"auth-a-string": "text", "auth-a-number": 5, "peers-a-number": {"peers": 5},
                   "peers-a-string": {"peers": "desk"}}


def with_auth(make_config, auth):
    path = make_config({})
    config = jc.read_config(path)
    config["auth"] = auth
    jc.write_config(path, config)
    return path


@pytest.fixture
def tool_at(monkeypatch):
    """deploy/config_tool.py pointed at a throwaway config."""
    def point(path):
        monkeypatch.setattr(config_tool, "CONFIG_PATH", path)
        monkeypatch.setattr(installer, "check_config", lambda *_a, **_k: None)
        monkeypatch.setattr(installer, "check_auth", lambda *_a, **_k: None)
        monkeypatch.setattr(installer, "_save_config",
                            lambda config, config_path=path: jc.write_config(config_path, config))
    return point


# ---------------------------------------------------------------- an auth: that cannot be read


@pytest.mark.parametrize("auth", UNREADABLE_AUTH.values(), ids=UNREADABLE_AUTH)
@pytest.mark.parametrize("argv", [["status", "--offline"],
                                  ["bridge", "revoke", "--name", "desk"],
                                  ["bridge", "revoke", "--name", "desk", "--dry-run"],
                                  ["bridge", "token", "--name", "desk"],
                                  ["bridge", "token", "--name", "desk", "--dry-run"],
                                  ["bridge", "invite", "--name", "desk", "--plain", "--host", "127.0.0.1"]],
                         ids=["status", "revoke", "revoke-dry", "token", "token-dry", "invite"])
def test_an_unreadable_auth_is_reported_not_a_crash(capsys, make_config, auth, argv):
    path = with_auth(make_config, auth)
    before = snapshot(path.parent)
    code, out, err = ai(capsys, path, *argv)
    assert code != 0, out + err
    assert "peer(s) enrolled" not in out and "already done" not in out and "would:" not in out, out
    assert snapshot(path.parent) == before


@pytest.mark.parametrize("auth", UNREADABLE_AUTH.values(), ids=UNREADABLE_AUTH)
def test_config_tool_and_installer_report_an_unreadable_auth(make_config, tool_at, auth):
    path = with_auth(make_config, auth)
    tool_at(path)
    before = snapshot(path.parent)
    facts = config_tool.cmd_inspect(None)
    assert facts["auth_refusal"] and facts["peers"] == []
    with pytest.raises(SystemExit):
        config_tool.cmd_revoke(argparse.Namespace(name="desk"))
    with pytest.raises(SystemExit):
        installer.revoke_peer("desk", path)
    assert snapshot(path.parent) == before


@pytest.mark.parametrize("auth", [None, {}, {"peers": None}, {"peers": {}}])
def test_status_still_passes_an_empty_auth(capsys, make_config, auth):
    code, out, err = ai(capsys, with_auth(make_config, auth), "status", "--offline")
    assert code == 0 and "refuses" not in out, out + err


# ---------------------------------------------------------------- revoke --dry-run, name present


def test_revoke_dry_run_with_the_name_present_says_the_real_run_would_fail(capsys, make_config):
    path = make_config({"desk": GOOD, "keep": OTHER, "twin": OTHER})
    before = snapshot(path.parent)
    code, out, err = ai(capsys, path, "bridge", "revoke", "--name", "desk", "--dry-run")
    assert code == 1, out + err
    assert "would still not be revoked" in err and "is removed from the file" not in err and "would:" not in out
    assert snapshot(path.parent) == before
    assert ai(capsys, path, "bridge", "revoke", "--name", "desk")[0] == 1


@pytest.mark.parametrize("peers", [{"desk": GOOD, "keep": OTHER}, {"desk": OTHER, "twin": OTHER}],
                         ids=["good-config", "removal-repairs-it"])
def test_revoke_dry_run_allows_what_the_real_run_allows(capsys, make_config, peers):
    path = make_config(peers)
    before = snapshot(path.parent)
    code, out, err = ai(capsys, path, "bridge", "revoke", "--name", "desk", "--dry-run")
    assert code == 0 and "would: remove 'desk'" in out, out + err
    assert snapshot(path.parent) == before
    assert ai(capsys, path, "bridge", "revoke", "--name", "desk")[0] == 0


# ---------------------------------------------------------------- client.bridge_url and client.name_mode


SECRET = "Sekrit0Password"
BAD_URLS = [f"http://u:{SECRET}@host:1", f"ws://u:{SECRET}@host", f"ws://host:{SECRET}",
            f"ws://u:{SECRET}@host\u2100:1", f"ws://[{SECRET}]:1"]


@pytest.mark.parametrize("url", BAD_URLS)
def test_a_refused_bridge_url_is_never_quoted(capsys, make_config, url):
    with pytest.raises(ValueError) as refused:
        client_settings({"client": {"bridge_url": url, "token": "t"}}, environ={})
    assert "client.bridge_url must look like" in str(refused.value)
    assert SECRET not in str(refused.value) and refused.value.__context__ is None
    path = make_config({})
    jc.write_config(path, {"client": {"bridge_url": url, "token": "a" * 64}})
    for argv in (["status", "--offline"], ["pin", "a" * 64, "--offline", "--dry-run"]):
        _code, out, err = ai(capsys, path, *argv)
        assert SECRET not in out + err


def test_a_refused_name_mode_is_never_quoted():
    with pytest.raises(ValueError) as refused:
        client_settings({"client": {"bridge_url": "ws://100.64.0.1:1", "token": "t", "name_mode": SECRET}}, environ={})
    assert "client.name_mode must be 'per-project'" in str(refused.value) and SECRET not in str(refused.value)


@pytest.mark.parametrize("url,shown", [
    ("ws://100.64.0.1:9999", "ws://100.64.0.1:9999"),
    ("wss://Bridge.ts.net:10000", "wss://Bridge.ts.net:10000"),
    ("ws://[fd7a:115c:a1e0::1]:9999", "ws://[fd7a:115c:a1e0::1]:9999"),
    (f"ws://u:{SECRET}@100.64.0.1:9999", "ws://100.64.0.1:9999"),
    (f"ws://100.64.0.1:9999/?key={SECRET}#{SECRET}", "ws://100.64.0.1:9999"),
    (f"ws://u:12/{SECRET}@host:1", "(not shown)"),
])
def test_shown_url_keeps_the_address_only(url, shown):
    assert shown_url(url) == shown


def test_status_and_verify_show_the_address_only(capsys, make_config, tool_at):
    path = make_config({})
    url = f"ws://u:{SECRET}@127.0.0.1:1/?key={SECRET}"
    jc.write_config(path, {"client": {"name": "laptop", "bridge_url": url, "token": "a" * 64}})
    code, out, err = ai(capsys, path, "status", "--offline")
    assert code == 0 and "bridge: ws://127.0.0.1:1 -" in out and SECRET not in out + err, out + err
    tool_at(path)
    assert config_tool.cmd_inspect(None)["bridge_url_shown"] == "ws://127.0.0.1:1"
    assert SECRET not in str(config_tool.cmd_verify(None))


@pytest.mark.parametrize("url", [f"ws://{SECRET}@127.0.0.1:1", f"ws://127.0.0.1:1/#{SECRET}"])
def test_verify_reports_a_url_websockets_will_not_take(make_config, tool_at, url):
    path = make_config({})
    jc.write_config(path, {"client": {"bridge_url": url, "token": "a" * 64}})
    tool_at(path)
    result = config_tool.cmd_verify(None)
    assert result["result"] == "unknown" and SECRET not in str(result), result


# ---------------------------------------------------------------- deploy bridge and tls allow-plain


def test_config_tool_bridge_will_not_write_a_config_the_bridge_refuses(make_config, tool_at):
    path = make_config({})
    config = jc.read_config(path)
    config["server"].update(port=9999, tls={"port": 10000})
    jc.write_config(path, config)
    tool_at(path)
    before = snapshot(path.parent)
    with pytest.raises(SystemExit) as refused:
        config_tool.cmd_bridge(argparse.Namespace(host="127.0.0.1", port=10000, name="hub", unpin=False))
    assert "server.tls.port" in str(refused.value.code)
    assert snapshot(path.parent) == before
    assert config_tool.cmd_bridge(argparse.Namespace(host="127.0.0.1", port=9998, name="hub", unpin=False)) == {
        "action": "updated"}
    assert jc.read_config(path)["server"]["port"] == 9998


def test_allow_plain_says_it_is_the_change_that_is_refused(capsys, make_config):
    path = make_config({"desk": GOOD})
    config = jc.read_config(path)
    config["server"].update(port=9999, tls={"required": True, "port": 9999})
    jc.write_config(path, config)
    before = snapshot(path.parent)
    code, out, err = ai(capsys, path, "bridge", "tls", "allow-plain")
    assert code == 1 and "with server.tls.required: false the Bridge would refuse" in err, out + err
    assert snapshot(path.parent) == before
    config["server"]["tls"]["port"] = 10000
    jc.write_config(path, config)
    assert ai(capsys, path, "bridge", "tls", "allow-plain")[0] == 0


# ---------------------------------------------------------------- join: the code is used up


@pytest.mark.parametrize("fails_with", [PermissionError(13, "Permission denied"), ValueError("unreadable")],
                         ids=["os-error", "value-error"])
def test_a_save_that_fails_after_redeeming_says_the_code_is_used_up(capsys, make_config, tmp_path, monkeypatch,
                                                                    fails_with):
    bridge = make_config({})
    code, out, err = ai(capsys, bridge, "bridge", "invite", "--name", "laptop", "--plain", "--host", "127.0.0.1",
                        "--port", "9999", "--out", str(tmp_path / "code.txt"))
    assert code == 0, out + err

    def fail(*_args, **_kwargs):
        raise fails_with

    monkeypatch.setattr(cli, "redeem_remote", lambda *_a, **_k: "c" * 64)
    monkeypatch.setattr(installer, "_save_config", fail)
    code, out, err = ai(capsys, tmp_path / "laptop" / "config.yaml", "join", "--code-file",
                        str(tmp_path / "code.txt"), "--plain")
    assert code == 1, out + err
    assert "the join code is used up" in err and "revoke --name laptop" in err, err
    assert "c" * 64 not in out + err


# ---------------------------------------------------------------- cert rotate over an unreadable certificate


@pytest.mark.parametrize("damaged,pinned,noted", [(True, True, True), (True, False, False), (False, True, False)],
                         ids=["unreadable-and-pinned", "unreadable-not-pinned", "readable"])
def test_cert_rotate_says_when_this_machines_pin_was_left(capsys, make_config, damaged, pinned, noted):
    path = make_config({})
    assert ai(capsys, path, "bridge", "cert", "show")[0] == 0
    old = cli.bridge_tls.load(path.parent).fingerprint
    config = jc.read_config(path)
    config["client"].pop("bridge_fingerprint", None)
    if pinned:
        config["client"]["bridge_fingerprint"] = old
    jc.write_config(path, config)
    if damaged:
        cli.bridge_tls.cert_paths(path.parent)[0].write_text("not a certificate", encoding="utf-8")
    code, out, err = ai(capsys, path, "bridge", "cert", "rotate")
    assert code == 0, out + err
    assert ("client.bridge_fingerprint was left as it was" in out) is noted, out
    held = jc.read_config(path)["client"].get("bridge_fingerprint")
    new = cli.bridge_tls.load(path.parent).fingerprint
    assert held == {(True, True): old, (True, False): None, (False, True): new}[(damaged, pinned)]


# ---------------------------------------------------------------- a start that cannot bind


def start_bridge(tmp_path, port):
    """`python -m server.main` with its own home directory, so only a throwaway config is read."""
    directory = tmp_path / "home" / ".config" / "ai-connect"
    directory.mkdir(parents=True)
    config = base_config({"desk": GOOD})
    config["server"].update(host="127.0.0.1", port=port)
    config["server"]["tls"] = {"port": 0}
    jc.write_config(directory / "config.yaml", config)
    env = {**os.environ, "HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
           "PYTHONDONTWRITEBYTECODE": "1"}
    output = open(tmp_path / "start.log", "wb")  # pylint: disable=consider-using-with
    process = subprocess.Popen([sys.executable, "-m", "server.main"], cwd=PLUGIN, env=env,  # pylint: disable=consider-using-with
                               stdout=output, stderr=subprocess.STDOUT)
    output.close()
    return process


def test_a_start_that_cannot_bind_exits(tmp_path):
    with socket.socket() as taken:  # held by another listener, so bind fails
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        process = start_bridge(tmp_path, taken.getsockname()[1])
        try:
            code = process.wait(timeout=60)
        finally:
            process.kill()
    text = (tmp_path / "start.log").read_text(encoding="utf-8", errors="replace")
    assert code != 0 and "start_failed" in text, text
    assert "Traceback" not in text, text


def test_a_start_that_can_bind_keeps_running(tmp_path):
    process = start_bridge(tmp_path, 0)
    text = ""
    try:
        deadline = time.monotonic() + 60
        while "listening on ws://" not in text and process.poll() is None and time.monotonic() < deadline:
            asyncio.run(asyncio.sleep(0.1))
            text = (tmp_path / "start.log").read_text(encoding="utf-8", errors="replace")
        assert "listening on ws://" in text and process.poll() is None and "start_failed" not in text, text
    finally:
        process.kill()
        process.wait(timeout=30)


# ---------------------------------------------------------------- a bridge_url that cannot be read is not unset


HIDDEN = "PLACEHOLDERpw123"
UNREADABLE_URLS = ["ws://[invalid]:9999", f"wss://user:{HIDDEN}", f"wss://{HIDDEN}", f"ws://host:{HIDDEN}",
                   f"ws://u:{HIDDEN}\uff03@host:1", 5, [HIDDEN]]


def with_client(make_config, client):
    path = make_config({})
    config = jc.read_config(path)
    config["client"] = client
    jc.write_config(path, config)
    return path


def with_url(make_config, url):
    path = make_config({})
    return with_client(make_config, {**jc.read_config(path)["client"], "bridge_url": url})


@pytest.mark.parametrize("url", UNREADABLE_URLS)
def test_status_and_pin_say_an_unreadable_url_is_unreadable(capsys, make_config, url):
    path = with_url(make_config, url)
    before = snapshot(path.parent)
    for argv in (["status", "--offline"], ["pin", "a" * 64, "--offline", "--dry-run"]):
        code, out, err = ai(capsys, path, *argv)
        assert code != 0, out + err
        assert "client.bridge_url cannot be read" in out + err and "is not set" not in out + err, out + err
        assert HIDDEN not in out + err and "invalid]" not in out + err
    assert snapshot(path.parent) == before


def test_status_and_pin_still_say_an_unset_url_is_unset(capsys, make_config):
    path = with_url(make_config, "")
    code, out, err = ai(capsys, path, "status", "--offline")
    assert code == 0 and "client.bridge_url is not set" in out, out + err
    code, out, err = ai(capsys, path, "pin", "a" * 64, "--offline", "--dry-run")
    assert code == 1 and "client.bridge_url is not set" in err, out + err


@pytest.mark.parametrize("url", [f"wss://{HIDDEN}", f"wss://user:{HIDDEN}"])
def test_invite_does_not_take_its_host_from_an_unreadable_url(capsys, make_config, url):
    path = with_url(make_config, url)
    code, out, err = ai(capsys, path, "bridge", "invite", "--name", "laptop", "--plain", "--port", "9999")
    assert code != 0, out + err
    assert HIDDEN.lower() not in (out + err).lower() and "user" not in out, out + err


@pytest.mark.parametrize("url,shown", [
    (f"wss://user:{HIDDEN}", "(not shown)"),
    (f"wss://{HIDDEN}", "(not shown)"),
    (f"user:{HIDDEN}", "(not shown)"),
    (f"{HIDDEN}://host:1", "(not shown)"),
    ("wss://[fd7a::1]:9999", "wss://[fd7a::1]:9999"),
    ("WS://Host.example:1", "ws://Host.example:1"),
    ("wss://user:1234", "(not shown)"),  # the host left out, or a host called user: not told apart
    ("ws://hub:9999", "(not shown)"),
    ("ws://localhost:9999", "ws://localhost:9999"),
    ("ws://u:p@hub:9999", "ws://hub:9999"),  # after an @ it is the host
])
def test_shown_url_shows_only_a_ws_url_with_a_port(url, shown):
    assert shown_url(url) == shown


# ---------------------------------------------------------------- a client: that is not a mapping


NOT_A_CLIENT = [["x"], HIDDEN, 5]


@pytest.mark.parametrize("client", NOT_A_CLIENT)
def test_cert_rotate_over_a_bad_client_still_says_how_to_re_pin(capsys, make_config, client):
    path = with_client(make_config, client)
    assert ai(capsys, path, "bridge", "cert", "show")[0] == 0
    cli.bridge_tls.cert_paths(path.parent)[0].write_text("not a certificate", encoding="utf-8")
    code, out, err = ai(capsys, path, "bridge", "cert", "rotate")
    assert code == 0, out + err
    assert "client: is not a mapping" in out and "ai-connect pin " in out, out
    assert jc.read_config(path)["client"] == client and HIDDEN not in out + err


@pytest.mark.parametrize("client", NOT_A_CLIENT)
@pytest.mark.parametrize("argv", [["status", "--offline"], ["pin", "a" * 64, "--offline"],
                                  ["bridge", "invite", "--name", "laptop", "--plain", "--host", "127.0.0.1",
                                   "--port", "9999"]], ids=["status", "pin", "invite"])
def test_commands_report_a_bad_client(capsys, make_config, client, argv):
    path = with_client(make_config, client)
    before = snapshot(path.parent)
    code, out, err = ai(capsys, path, *argv)
    if argv[0] == "bridge":  # an invite needs nothing from client: once --host and --port are given
        assert code == 0, out + err
    else:
        assert code != 0 and "client: is not a mapping" in out + err, out + err
        assert snapshot(path.parent) == before
    assert HIDDEN not in out + err


@pytest.mark.parametrize("client", NOT_A_CLIENT)
def test_the_client_and_the_deploy_tool_refuse_a_bad_client(make_config, tool_at, client):
    path = with_client(make_config, client)
    tool_at(path)
    for call in (config_tool.cmd_inspect, config_tool.cmd_verify):
        with pytest.raises(SystemExit) as refused:
            call(None)
        assert "client: is not a mapping" in str(refused.value) and HIDDEN not in str(refused.value)
    with pytest.raises(ValueError, match="client: is not a mapping"):
        client_settings(jc.read_config(path))


def invite(capsys, make_config, tmp_path):
    bridge = make_config({})
    code, out, err = ai(capsys, bridge, "bridge", "invite", "--name", "laptop", "--plain", "--host", "127.0.0.1",
                        "--port", "9999", "--out", str(tmp_path / "code.txt"))
    assert code == 0, out + err
    return tmp_path / "laptop" / "config.yaml", ["join", "--code-file", str(tmp_path / "code.txt"), "--plain"]


@pytest.mark.parametrize("client", NOT_A_CLIENT)
def test_join_refuses_a_bad_client_before_the_code_is_redeemed(capsys, make_config, tmp_path, monkeypatch, client):
    target, argv = invite(capsys, make_config, tmp_path)
    target.parent.mkdir()
    jc.write_config(target, {"client": client})
    redeemed = []
    monkeypatch.setattr(cli, "redeem_remote", lambda *_a, **_k: redeemed.append(1) or "c" * 64)
    code, out, err = ai(capsys, target, *argv)
    assert code != 0 and "client: is not a mapping" in err and not redeemed, out + err
    assert HIDDEN not in out + err


def test_join_fills_an_empty_client_key(capsys, make_config, tmp_path, monkeypatch):
    target, argv = invite(capsys, make_config, tmp_path)
    target.parent.mkdir()
    target.write_text("client:\n", encoding="utf-8")
    monkeypatch.setattr(cli, "redeem_remote", lambda *_a, **_k: "c" * 64)
    code, out, err = ai(capsys, target, *argv)
    assert code == 0, out + err
    assert jc.read_config(target)["client"]["token"] == "c" * 64


def test_any_failure_after_redeeming_says_the_code_is_used_up(capsys, make_config, tmp_path, monkeypatch):
    target, argv = invite(capsys, make_config, tmp_path)

    def fail(*_args, **_kwargs):
        raise TypeError(HIDDEN)

    monkeypatch.setattr(cli, "redeem_remote", lambda *_a, **_k: "c" * 64)
    monkeypatch.setattr(installer, "_save_config", fail)
    code, out, err = ai(capsys, target, *argv)
    assert code == 1 and "the join code is used up" in err and "TypeError" in err, out + err
    assert HIDDEN not in out + err


# ---------------------------------------------------------------- deploy: a refused auth: and the restart marker


@pytest.mark.parametrize("auth,serves", [({"peers": 5}, True), ("text", True), (None, False), ({}, False)])
def test_inspect_counts_an_unreadable_auth_as_a_bridges(make_config, tool_at, auth, serves):
    path = make_config({})
    config = jc.read_config(path)
    del config["server"]
    config["auth"] = auth
    jc.write_config(path, config)
    tool_at(path)
    assert config_tool.cmd_inspect(None)["serves"] is serves


@pytest.fixture
def deploy_at(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PLUGIN / "deploy"))
    import deploy  # pylint: disable=import-outside-toplevel,import-error
    config, pending = tmp_path / "config.yaml", tmp_path / "state" / ".bridge-restart-pending"
    config.write_text("server: {}\n", encoding="utf-8")
    monkeypatch.setattr(deploy, "CONFIG_FILE", config)
    monkeypatch.setattr(deploy, "RESTART_PENDING", pending)
    monkeypatch.setattr(deploy.tsadmin, "private_dir", lambda path: path.mkdir(parents=True, exist_ok=True))
    return deploy, config, pending


@pytest.mark.parametrize("writes,fails,owed_before,owed", [
    (False, True, False, False), (False, True, True, True), (True, True, False, True), (True, False, False, True),
], ids=["refused", "refused-already-owed", "failed-after-writing", "done"])
def test_a_refused_config_change_leaves_no_restart_owed(deploy_at, writes, fails, owed_before, owed):
    deploy, config, pending = deploy_at
    if owed_before:
        pending.parent.mkdir()
        pending.write_text("owed\n", encoding="utf-8")

    def action():
        if writes:
            config.write_text("server: {port: 1}\n", encoding="utf-8")
        if fails:
            raise deploy.Failure("refused")

    run = deploy.Run(False, total=1)
    if fails:
        with pytest.raises(deploy.Failure):
            deploy.change_config(run, "write it", action)
    else:
        deploy.change_config(run, "write it", action)
    assert pending.exists() is owed


# ---------------------------------------------------------------- a value under a !! tag is never quoted


BAD_TAGS = [f"!!int {HIDDEN}", f"!!float {HIDDEN}", f"!!bool {HIDDEN}", f"!!timestamp {HIDDEN}"]


@pytest.mark.parametrize("value", BAD_TAGS)
def test_a_value_under_a_bad_tag_is_never_quoted(capsys, make_config, tool_at, value):
    path = make_config({})
    path.write_text(f"client:\n  name: {value}\n", encoding="utf-8")
    for argv in (["status", "--offline"], ["bridge", "list"], ["bridge", "revoke", "--name", "desk"],
                 ["pin", "a" * 64, "--offline"]):
        code, out, err = ai(capsys, path, *argv)
        assert code != 0 and HIDDEN.lower() not in (out + err).lower(), out + err
        assert "cannot be read" in err, err
    tool_at(path)
    for call in (lambda: config_tool.load(), lambda: installer._read_config(path)):  # noqa: E501  # pylint: disable=protected-access,unnecessary-lambda
        with pytest.raises(SystemExit) as refused:
            call()
        assert HIDDEN.lower() not in str(refused.value).lower() and "cannot be read" in str(refused.value)


def test_a_good_tag_still_loads(make_config, tool_at):
    path = make_config({})
    path.write_text("server:\n  port: !!int '5'\n", encoding="utf-8")
    tool_at(path)
    assert jc.read_config(path) == config_tool.load() == installer._read_config(path) == {"server": {"port": 5}}  # pylint: disable=protected-access


# ---------------------------------------------------------------- deploy: nothing is destroyed before the refusal


DESTROYS = {**UNREADABLE_AUTH, "auth-a-list": ["desk"], "auth-an-empty-list": [], "auth-false": False}


@pytest.fixture
def remove_box(tmp_path, monkeypatch, make_config, tool_at):
    """deploy remove over the real inspect_config and config_tool, with the tailnet and the service faked."""
    monkeypatch.syspath_prepend(str(PLUGIN / "deploy"))
    import deploy  # pylint: disable=import-outside-toplevel,import-error
    path = make_config({"desk": GOOD})
    tool_at(path)
    deleted, served, tokens = [], [], tmp_path / "peer-tokens"
    tokens.mkdir()
    (tokens / "desk.token").write_text("t\n", encoding="utf-8")

    def helper(command, *args):
        if command == "inspect":
            return config_tool.cmd_inspect(None)
        assert command == "revoke"
        monkeypatch.setattr(config_tool.installer, "revoke_peer", lambda name: jc.revoke_peer_locked(path, name))
        return config_tool.cmd_revoke(argparse.Namespace(name=args[0]))

    monkeypatch.setattr(deploy, "venv_python", lambda: sys.executable)
    monkeypatch.setattr(deploy, "config_tool", helper)
    monkeypatch.setattr(deploy, "CONFIG_FILE", path)
    monkeypatch.setattr(deploy, "TOKEN_DIR", tokens)
    monkeypatch.setattr(deploy, "RESTART_PENDING", tmp_path / "state" / "pending")
    monkeypatch.setattr(deploy.tsadmin, "private_dir", lambda p: p.mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(deploy.tsadmin, "access_token", lambda: "t")
    monkeypatch.setattr(deploy.tsadmin, "list_devices", lambda _t: [{"id": "1", "name": "desk"}])
    monkeypatch.setattr(deploy.tsadmin, "devices_named", lambda devices, _name, _tag: devices)
    monkeypatch.setattr(deploy.tsadmin, "device_id", lambda dev: dev["id"])
    monkeypatch.setattr(deploy.tsadmin, "delete_device", lambda _t, dev: deleted.append(dev["id"]))
    monkeypatch.setattr(deploy, "step_service", lambda _r: served.append(True))
    return argparse.Namespace(deploy=deploy, path=path, deleted=deleted, served=served, token=tokens / "desk.token")


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
@pytest.mark.parametrize("auth", DESTROYS.values(), ids=DESTROYS)
def test_deploy_remove_deletes_nothing_over_an_unreadable_auth(capsys, remove_box, auth, dry_run):
    config = jc.read_config(remove_box.path)
    config["auth"] = auth
    jc.write_config(remove_box.path, config)
    before = snapshot(remove_box.path.parent)
    with pytest.raises(remove_box.deploy.Failure) as refused:
        remove_box.deploy.cmd_remove(argparse.Namespace(name="desk", yes=True, dry_run=dry_run))
    assert "refuses" in str(refused.value) and "not in auth.peers" not in str(refused.value)
    assert not remove_box.deleted and remove_box.token.is_file() and not remove_box.served
    assert snapshot(remove_box.path.parent) == before
    assert "delete" not in capsys.readouterr().out


def test_deploy_remove_still_removes_over_a_good_config(remove_box):
    assert remove_box.deploy.cmd_remove(argparse.Namespace(name="desk", yes=True, dry_run=False)) == 0
    assert remove_box.deleted == ["1"] and not remove_box.token.exists() and remove_box.served
    assert "desk" not in jc.read_config(remove_box.path)["auth"]["peers"]


@pytest.mark.parametrize("auth", [None, {}, {"peers": []}])
def test_an_empty_auth_is_not_unreadable_to_deploy(remove_box, auth):
    config = jc.read_config(remove_box.path)
    config["auth"] = auth
    jc.write_config(remove_box.path, config)
    assert remove_box.deploy.inspect_config()["peers"] == []


def test_deploy_stops_every_other_step_on_an_unreadable_auth_but_still_reports(remove_box):
    config = jc.read_config(remove_box.path)
    config["auth"] = {"peers": 5}
    jc.write_config(remove_box.path, config)
    deploy = remove_box.deploy
    for call in (deploy.inspect_config, deploy.bridge_here, deploy.bridge_facts):
        with pytest.raises(deploy.Failure, match="auth"):
            call()
    assert deploy.held_facts() is None
    assert deploy.reported_facts()["auth_refusal"]  # what status and list print


# ---------------------------------------------------------------- the refusal names auth:, not server.port


@pytest.mark.parametrize("auth,named", [("text", "auth: is not a mapping"), ({"peers": 5}, "auth.peers is not")])
def test_with_no_server_section_the_bad_auth_is_named(capsys, make_config, tool_at, auth, named):
    path = make_config({})
    config = jc.read_config(path)
    del config["server"]
    config["auth"] = auth
    jc.write_config(path, config)
    tool_at(path)
    assert named in config_tool.cmd_inspect(None)["auth_refusal"]
    code, out, err = ai(capsys, path, "status", "--offline")
    assert code != 0 and named in out and "server.port" not in out, out + err


def test_a_missing_port_is_still_named_over_a_good_auth(make_config, tool_at):
    path = make_config({})
    config = jc.read_config(path)
    del config["server"]
    jc.write_config(path, config)
    tool_at(path)
    assert "server.port" in config_tool.cmd_inspect(None)["auth_refusal"]
