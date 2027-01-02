"""Every writer and reporter of auth.peers applies the rules of the Bridge's loader (CLDDEV-310).

Must-refuse: a reserved name in any case, a malformed or duplicate hash, a name with a trailing newline,
and any write onto a config the loader already rejects; a refused write changes no file.
Must-allow: ordinary names that merely resemble reserved ones, an upper-case hash (the loader lowers it),
and revoking the entry that broke the config.
"""

import argparse
import hashlib
import sys
from pathlib import Path

import pytest
import yaml

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first

import ai_connect_cli as cli  # noqa: E402
import installer  # noqa: E402
import join_codes as jc  # noqa: E402
from config_loader import auth_refusal, server_settings  # noqa: E402
from server.auth_reload import roles_from  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.append(str(PLUGIN / "deploy"))
sys.path.append(str(PLUGIN / "vpn"))
import config_tool  # noqa: E402  pylint: disable=wrong-import-position,import-error
import deploy  # noqa: E402  pylint: disable=wrong-import-position,import-error

GOOD = "a" * 64
OTHER = "b" * 64
RESERVED = ["bridge", "Bridge", "BRIDGE", "bRiDgE"]


def base_config(peers):
    config = installer._example()  # pylint: disable=protected-access
    config["server"]["port"] = 0
    config["server"]["host"] = "127.0.0.1"
    config["client"]["bridge_url"] = "ws://127.0.0.1:9999"
    config.setdefault("auth", {})["peers"] = peers
    return config


@pytest.fixture(autouse=True)
def no_real_files(tmp_path, monkeypatch):
    """Nothing here may reach the real token files or Claude settings, whatever the code under test does."""
    monkeypatch.setattr(installer, "TOKEN_PATHS",
                        {"observer": tmp_path / "observer.token", "user": tmp_path / "user.token"})
    monkeypatch.setattr(installer, "CLAUDE_SETTINGS", tmp_path / "settings.json")


@pytest.fixture
def make_config(tmp_path):
    def make(peers):
        path = tmp_path / "bridge" / "config.yaml"
        path.parent.mkdir(exist_ok=True)
        jc.write_config(path, base_config(peers))
        return path
    return make


def ai(capsys, config, *argv):
    code = cli.main(["--config", str(config), *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def snapshot(directory: Path) -> dict:
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in directory.rglob("*")
            if p.is_file() and p.name != jc.LOCK_FILE}


def loads(path: Path) -> bool:
    """The Bridge's own start and reload path."""
    try:
        roles_from(server_settings(yaml.safe_load(path.read_text(encoding="utf-8"))))
    except (ValueError, AttributeError, TypeError):
        return False
    return True


BROKEN = {
    "reserved": {"Bridge": GOOD},
    "reserved-user": {"user:bob": GOOD},
    "short-hash": {"typo": "a" * 63},
    "not-hex": {"typo": "g" * 64},
    "duplicate": {"one": GOOD, "two": GOOD.upper()},
    "name-not-a-string": {5: GOOD},
    "hash-not-a-string": {"one": 5},
}


@pytest.mark.parametrize("peers", BROKEN.values(), ids=BROKEN)
def test_auth_refusal_agrees_with_the_loader_on_refusals(make_config, peers):
    path = make_config(peers)
    assert not loads(path)
    assert auth_refusal(jc.read_config(path))


@pytest.mark.parametrize("peers", [{}, None, {"Bridge2": GOOD}, {"bridge-host": GOOD, "user": OTHER.upper()},
                                   {"host.lan": GOOD}])
def test_auth_refusal_agrees_with_the_loader_on_what_it_takes(make_config, peers):
    path = make_config(peers)
    assert loads(path)
    assert auth_refusal(jc.read_config(path)) is None


@pytest.mark.parametrize("name", RESERVED + ["desk\n"])
@pytest.mark.parametrize("verb", [["bridge", "token"], ["bridge", "invite", "--plain", "--host", "127.0.0.1",
                                                        "--port", "9999"]], ids=["token", "invite"])
@pytest.mark.parametrize("dry", [[], ["--dry-run"]], ids=["apply", "dry-run"])
def test_cli_refuses_a_bad_name_and_changes_nothing(capsys, make_config, name, verb, dry):
    path = make_config({"desk0": GOOD})
    before = snapshot(path.parent)
    code, out, err = ai(capsys, path, *verb, "--name", name, *dry)
    assert code != 0, out
    assert "accepts it" not in out
    assert "reserved" in err or "must be" in err
    assert snapshot(path.parent) == before


@pytest.mark.parametrize("peers", BROKEN.values(), ids=BROKEN)
def test_cli_token_refuses_to_write_onto_a_config_the_bridge_rejects(capsys, make_config, peers):
    path = make_config(peers)
    before = snapshot(path.parent)
    code, out, err = ai(capsys, path, "bridge", "token", "--name", "desk")
    assert code != 0, out
    assert "Bridge would refuse" in err
    assert snapshot(path.parent) == before


@pytest.mark.parametrize("name", ["Bridge2", "bridge-host", "user"])
def test_cli_token_allows_a_name_that_only_resembles_a_reserved_one(capsys, make_config, name):
    path = make_config({})
    code, out, err = ai(capsys, path, "bridge", "token", "--name", name)
    assert code == 0, out + err
    assert loads(path)


@pytest.mark.parametrize("peers", BROKEN.values(), ids=BROKEN)
def test_cli_list_reports_a_config_the_bridge_rejects(capsys, make_config, peers):
    path = make_config(peers)
    before = snapshot(path.parent)
    code, out, err = ai(capsys, path, "bridge", "list")
    assert code != 0, out
    assert "REFUSED" in out
    assert GOOD not in out + err
    assert snapshot(path.parent) == before


def test_cli_list_marks_only_the_bad_entry_and_passes_a_good_config(capsys, make_config):
    code, out, _ = ai(capsys, make_config({"good": GOOD, "typo": "a" * 63}), "bridge", "list")
    lines = {line.split()[0]: line for line in out.splitlines() if line.startswith("  ")}
    assert code != 0
    assert "REFUSED" in lines["typo"] and "REFUSED" not in lines["good"]
    code, out, _ = ai(capsys, make_config({"good": GOOD}), "bridge", "list")
    assert code == 0 and "REFUSED" not in out


def test_cli_status_reports_a_config_the_bridge_rejects(capsys, make_config):
    code, out, _ = ai(capsys, make_config({"typo": "a" * 63}), "status", "--offline")
    assert code != 0
    assert "the Bridge refuses" in out


def test_cli_revoke_of_the_bad_entry_repairs_the_config(capsys, make_config):
    path = make_config({"Bridge": GOOD, "desk": OTHER})
    code, out, err = ai(capsys, path, "bridge", "revoke", "--name", "Bridge")
    assert code == 0, out + err
    assert loads(path)


def test_cli_revoke_on_a_broken_config_says_it_has_not_taken_effect(capsys, make_config):
    path = make_config({"typo": "a" * 63, "desk": OTHER})
    code, out, err = ai(capsys, path, "bridge", "revoke", "--name", "desk")
    assert code != 0
    assert "old auth list" in err
    assert "within a few seconds" not in out
    assert "desk" not in jc.read_config(path)["auth"]["peers"]


def test_installer_revoke_on_a_broken_config_says_it_has_not_taken_effect(make_config):
    path = make_config({"typo": "a" * 63, "desk": OTHER})
    with pytest.raises(SystemExit) as refused:
        installer.revoke_peer("desk", path)
    assert "old auth list" in str(refused.value.code)


@pytest.mark.parametrize("name", RESERVED + ["User:bob"])
def test_add_peer_writers_refuse_a_reserved_name(make_config, name):
    path = make_config({})
    before = snapshot(path.parent)
    with pytest.raises(SystemExit):
        installer._add_peer(name, path)  # pylint: disable=protected-access
    with pytest.raises(ValueError):
        jc.add_peer_locked(path, name)
    assert snapshot(path.parent) == before


def test_add_peer_takes_an_empty_peers_key(make_config):
    path = make_config(None)
    installer._add_peer("desk", path)  # pylint: disable=protected-access
    assert loads(path)


@pytest.mark.parametrize("name", RESERVED)
def test_a_join_code_an_older_version_made_for_a_reserved_name_is_not_redeemed(make_config, name):
    path = make_config({})
    secret = b"s" * jc.SECRET_BYTES
    jc.write_invites(jc.invites_path(path), [{"name": name, "secret_sha256": jc.sha256_hex(secret),
                                              "expires": 2_000, "used": None}], 1_000)
    before = snapshot(path.parent)
    with pytest.raises(ValueError):
        jc.redeem(path, secret, name, clock=lambda: 1_000)
    assert snapshot(path.parent) == before


def test_create_invite_refuses_a_reserved_name(make_config):
    path = make_config({})
    before = snapshot(path.parent)
    with pytest.raises(ValueError):
        jc.create_invite(path, "Bridge", 3600, "127.0.0.1", 9999)
    assert snapshot(path.parent) == before


@pytest.mark.parametrize("role", ["observer", "user"])
def test_role_token_is_not_written_for_a_config_the_bridge_rejects(make_config, role):
    path = make_config({"typo": "a" * 63})
    before = snapshot(path.parent)
    with pytest.raises(SystemExit):
        installer.create_token(role, path)
    assert snapshot(path.parent) == before
    assert not installer.TOKEN_PATHS[role].exists()


@pytest.mark.parametrize("name", RESERVED)
def test_new_bridge_config_for_a_reserved_host_name_writes_nothing(tmp_path, monkeypatch, name):
    answers = iter([name, "127.0.0.1"])
    monkeypatch.setattr(installer, "_ask", lambda *_a, **_k: next(answers))
    monkeypatch.setattr(installer, "pin_own_bridge", lambda *_a: "")
    path = tmp_path / "new" / "config.yaml"
    with pytest.raises(SystemExit) as refused:
        installer.write_config(True, path)
    assert "reserved" in str(refused.value.code)
    assert not path.exists()
    assert not installer.TOKEN_PATHS["observer"].exists()


def test_rerun_on_a_bridge_config_the_bridge_rejects_stops(make_config):
    path = make_config({"typo": "a" * 63})
    with pytest.raises(SystemExit):
        installer.write_config(True, path)


@pytest.mark.parametrize("name,digest", [("Bridge", OTHER), ("new", "b" * 63), ("new", OTHER + "\n"),
                                         ("new", GOOD), ("new", GOOD.upper())],
                         ids=["reserved", "short", "newline", "duplicate", "duplicate-case"])
def test_config_tool_enrol_refuses_what_the_loader_rejects(make_config, monkeypatch, name, digest):
    path = make_config({"desk": GOOD})
    monkeypatch.setattr(config_tool, "CONFIG_PATH", path)
    monkeypatch.setattr(installer, "check_config", lambda *_a, **_k: None)
    monkeypatch.setattr(config_tool.installer, "_save_config",
                        lambda config, config_path=path: jc.write_config(config_path, config))
    before = snapshot(path.parent)
    with pytest.raises(SystemExit):
        config_tool.cmd_enrol(argparse.Namespace(name=name, sha256=digest))
    assert snapshot(path.parent) == before


def test_config_tool_enrol_allows_a_good_peer_and_inspect_reports_a_bad_config(make_config, monkeypatch):
    path = make_config({"desk": GOOD})
    monkeypatch.setattr(config_tool, "CONFIG_PATH", path)
    monkeypatch.setattr(installer, "check_config", lambda *_a, **_k: None)
    monkeypatch.setattr(config_tool.installer, "_save_config",
                        lambda config, config_path=path: jc.write_config(config_path, config))
    new = hashlib.sha256(b"new").hexdigest()
    assert config_tool.cmd_enrol(argparse.Namespace(name="new", sha256=new)) == {"action": "enrolled"}
    assert config_tool.cmd_inspect(None)["auth_refusal"] is None
    make_config({"typo": "a" * 63})
    assert "typo" in config_tool.cmd_inspect(None)["auth_refusal"]


@pytest.mark.parametrize("name", RESERVED + ["desk\n"])
def test_deploy_refuses_a_bad_name_before_it_plans_anything(name):
    with pytest.raises(deploy.Failure):
        deploy.check_name(name, "--name")


def test_deploy_allows_a_name_that_only_resembles_a_reserved_one():
    deploy.check_name("bridge-host", "--name")


def test_deploy_does_not_report_a_peer_as_enrolled_on_a_config_the_bridge_rejects(monkeypatch):
    monkeypatch.setattr(deploy, "inspect_config",
                        lambda: {"exists": True, "peer_sha256": {"desk": GOOD}, "auth_refusal": "bad entry"})
    with pytest.raises(deploy.Failure, match="bad entry"):
        deploy.step_enrol(deploy.Run(True, total=1), "desk", GOOD)
