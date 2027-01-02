"""`ai-connect bridge allow` and what `bridge list` says of auth.allow."""

import pytest
import yaml

import ai_connect_cli as cli
import installer
from config_loader import config_refusal


def config(tmp_path, **auth):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"server": {"host": "127.0.0.1", "port": 9999},
                                    "auth": {"peers": {"ext": "a" * 64, "owner": "b" * 64}, **auth}}), encoding="utf-8")
    return path


def run(path, *argv):
    return cli.main(["--config", str(path), "bridge", *argv])


def allow_of(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))["auth"].get("allow")


def test_allow_sets_lists_and_removes(tmp_path, capsys):
    path = config(tmp_path)
    assert run(path, "allow", "--name", "ext", "--to", "owner", "--to", "owner:s-main") == 0
    assert allow_of(path) == {"ext": ["owner", "owner:s-main"]}
    assert run(path, "list") == 0
    assert "restricted to: owner, owner:s-main" in capsys.readouterr().out
    assert run(path, "allow", "--name", "ext", "--none") == 0
    assert allow_of(path) == {"ext": []}
    assert run(path, "allow", "--name", "ext", "--remove") == 0
    assert not allow_of(path)
    assert config_refusal(yaml.safe_load(path.read_text(encoding="utf-8"))) is None


def test_a_restriction_can_be_set_before_the_peer_joins(tmp_path, capsys):
    path = config(tmp_path)
    assert run(path, "allow", "--name", "soon", "--to", "owner", "--before-invite") == 0
    assert "not enrolled" in capsys.readouterr().out
    assert run(path, "list") == 0
    assert "soon" in capsys.readouterr().out


def test_revoke_keeps_the_restriction(tmp_path):
    path = config(tmp_path, allow={"ext": ["owner"]})
    assert run(path, "revoke", "--name", "ext") == 0
    assert allow_of(path) == {"ext": ["owner"]}


def test_a_bad_entry_and_a_dry_run_write_nothing(tmp_path):
    path = config(tmp_path)
    before = path.read_text(encoding="utf-8")
    assert run(path, "allow", "--name", "ext", "--to", "*") != 0
    assert run(path, "allow", "--name", "ext", "--to", "owner", "--dry-run") == 0
    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("argv", [("--name", "sooon", "--to", "owner"), ("--name", "ext", "--to", "ownr"),
                                  ("--name", "Ext", "--to", "owner", "--before-invite")])
def test_an_unknown_name_is_refused(tmp_path, argv):
    path = config(tmp_path)
    before = path.read_text(encoding="utf-8")
    assert run(path, "allow", *argv) != 0
    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("verb", ["invite", "token"])
def test_enrolling_an_unrestricted_peer_beside_restrictions_needs_saying(tmp_path, capsys, verb):
    path = config(tmp_path, allow={"ext": ["owner"]})
    extra = ("--host", "127.0.0.1", "--plain") if verb == "invite" else ()
    assert run(path, verb, "--name", "guest2", *extra, "--dry-run") != 0
    captured = capsys.readouterr()
    assert "--unrestricted" in captured.out + captured.err
    assert run(path, verb, "--name", "guest2", *extra, "--dry-run", "--unrestricted") == 0
    assert "UNRESTRICTED" in capsys.readouterr().out


def test_installer_add_peer_refuses_the_same(tmp_path):
    path = config(tmp_path, allow={"ext": ["owner"]})
    before = path.read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        installer.add_peer("guest2", path)
    assert path.read_text(encoding="utf-8") == before


def test_a_key_written_twice_is_not_rewritten(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("server: {port: 9999}\nauth:\n  peers: {}\n  allow: {a: []}\n  allow: {}\n", encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    assert run(path, "allow", "--name", "b", "--none", "--before-invite") != 0
    assert path.read_text(encoding="utf-8") == before
