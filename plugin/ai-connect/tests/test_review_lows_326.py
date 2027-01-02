"""Low review notes of the CLDDEV-326 bridge-move and auth.peers changes.

Each has a must-refuse (or must-hide) case and a must-allow one. Every token here is made up.
"""

# ruff: noqa: F811  (the pytest fixtures imported from the sibling test files)
import base64
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first
from test_auth_peers_rules import GOOD, ai, make_config, no_real_files  # noqa: F401
from test_bridge_move import auth_peers, backup, edit_config, hosts, stop  # noqa: F401

import bridge_move  # noqa: E402  pylint: disable=import-error
import bridge_move_config  # noqa: E402  pylint: disable=import-error
import config_loader  # noqa: E402
import config_tool  # noqa: E402  pylint: disable=import-error
import deploy  # noqa: E402  pylint: disable=import-error
import join_codes as jc  # noqa: E402
from config_loader import auth_refusal, config_refusal  # noqa: E402
from peer_name import shows_peer_name  # noqa: E402

PHRASE = "horse-battery-staple"


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


# ---------------------------------------------------------------- restore --dry-run that cannot check


def test_restore_dry_run_that_cannot_check_fails_and_changes_nothing(hosts, tmp_path):
    stop(hosts.new)
    backup(hosts.old, tmp_path / "bk")
    before = hosts.new.snapshot()
    res = hosts.new.bridge_move("restore", "--from", str(tmp_path / "bk"), "--dry-run",
                                extra_env={"AI_CONNECT_VENV": str(tmp_path / "no-venv")})
    assert res.returncode != 0 and "NOT checked" in res.stderr, res.stdout + res.stderr
    assert hosts.new.snapshot() == before


# ---------------------------------------------------------------- the child's output


def child(monkeypatch, returncode, stderr):
    monkeypatch.setattr(bridge_move, "venv_python", lambda: "python")
    monkeypatch.setattr(bridge_move, "run",
                        lambda *a, **k: subprocess.CompletedProcess([], returncode, "", stderr))


@pytest.mark.parametrize("stderr", [f"Traceback (most recent call last):\nKeyError: '{PHRASE}'\n",
                                    f"bridge_move_config: earlier line\n    token: {PHRASE}\n", ""],
                         ids=["traceback", "prefix-not-last", "silent"])
def test_child_output_that_is_not_its_refusal_is_not_passed_on(monkeypatch, tmp_path, stderr):
    child(monkeypatch, 1, stderr)
    assert bridge_move.config_check(tmp_path / "config.yaml", tmp_path) == (False, None)


def test_the_childs_own_refusal_is_passed_on(monkeypatch, tmp_path):
    child(monkeypatch, 1, "a warning\nbridge_move_config: server: is not a mapping\n")
    assert bridge_move.config_check(tmp_path / "config.yaml", tmp_path) == (True, "server: is not a mapping")


def test_a_real_restore_does_not_quote_an_unexpected_child_failure(hosts, tmp_path, monkeypatch):
    stop(hosts.new)
    backup(hosts.old, tmp_path / "bk")
    config_dir = tmp_path / "config-dir"
    shutil.copytree(hosts.new.config_file.parent, config_dir)
    monkeypatch.setattr(bridge_move, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(bridge_move, "CONFIG_FILE", config_dir / "config.yaml")
    monkeypatch.setattr(bridge_move, "service_state", lambda: "stopped")
    child(monkeypatch, 1, f"Traceback (most recent call last):\nTypeError: {PHRASE}\n")
    before = (config_dir / "config.yaml").read_bytes()
    with pytest.raises(bridge_move.Failure) as failed:
        bridge_move.cmd_restore(SimpleNamespace(from_dir=tmp_path / "bk", dry_run=False, yes=True))
    assert PHRASE not in str(failed.value) and "exit 1" in str(failed.value), str(failed.value)
    assert (config_dir / "config.yaml").read_bytes() == before


# ---------------------------------------------------------------- entry numbers of the merged mapping


def merged_refusal(tmp_path, backup_auth, local_auth):
    for name, auth in (("backup", backup_auth), ("local", local_auth)):
        config = {"server": {"host": "127.0.0.1", "port": 9999}, "auth": auth, "client": {"name": "new"}}
        (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    with pytest.raises(SystemExit) as refused:
        bridge_move_config.checked_merge(tmp_path / "backup.yaml", tmp_path / "local.yaml", tmp_path)
    return str(refused.value)


def test_an_entry_number_says_it_counts_the_merged_mapping(tmp_path):
    why = merged_refusal(tmp_path, {"peers": {"a": GOOD}}, {"peers": {"new": PHRASE}})
    assert "entry 2 of auth.peers" in why and "counted in the merged auth.peers" in why, why
    assert PHRASE not in why


def test_a_refusal_with_no_entry_number_has_no_counting_note(tmp_path):
    why = merged_refusal(tmp_path, {"peers": {"desk": GOOD, "twin": GOOD}}, {"peers": {}})
    assert "same token" in why and "counted in the merged" not in why, why


# ---------------------------------------------------------------- inspect's role_sha256


@pytest.mark.parametrize("where", ["peer", "user", "observer"])
def test_inspect_keeps_only_digests_in_role_sha256(monkeypatch, make_config, where):
    path = make_config({})
    config = jc.read_config(path)
    config["auth"] = {"peers": {"desk": GOOD}}
    if where == "peer":
        config["auth"]["peers"]["laptop"] = PHRASE
    else:
        config["auth"][f"{where}_token_sha256"] = PHRASE
    jc.write_config(path, config)
    monkeypatch.setattr(config_tool, "CONFIG_PATH", path)
    facts = config_tool.cmd_inspect(None)
    assert facts["role_sha256"] == [GOOD]


# ---------------------------------------------------------------- a token used as a name, its digest mistyped


DIGEST = sha(PHRASE)


@pytest.mark.parametrize("value", [DIGEST[:-1], DIGEST[:30] + "x" + DIGEST[31:], "sha256:" + DIGEST.upper(),
                                   DIGEST[1:] + " "], ids=["cut", "one-char", "labelled", "shifted"])
def test_a_key_whose_value_is_its_own_digest_mistyped_is_not_quoted(value):
    why = auth_refusal({"auth": {"peers": {PHRASE: value}}})
    assert why and "entry 1 of auth.peers" in why and PHRASE not in why, why


def test_a_key_whose_digest_is_mistyped_elsewhere_is_not_quoted():
    assert not shows_peer_name(PHRASE, GOOD, {GOOD, sha(PHRASE)[:-2]})


def test_a_peer_with_a_mistyped_digest_is_still_named():
    why = auth_refusal({"auth": {"peers": {"desk": sha("some other token")[:-1]}}})
    assert why and "peer 'desk'" in why, why


# ---------------------------------------------------------------- a shared token that is not text


@pytest.mark.parametrize("allowed", [True, False])
def test_a_lone_surrogate_shared_token_is_refused_without_a_traceback_or_a_quote(capsys, make_config, allowed):
    path = make_config({})
    text = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    text["auth"] = {"peers": {"desk": GOOD}, "token": "made-up-\udcff-secret", "allow_shared_token": allowed}
    path.write_text(yaml.safe_dump(text), encoding="utf-8")
    code, out, err = ai(capsys, path, "bridge", "list")
    assert code != 0 and "REFUSED" in out and "lone surrogate" in out, out + err
    assert "made-up" not in out + err and "udcff" not in out + err and "Traceback" not in err
    assert "lone surrogate" in config_refusal(yaml.safe_load(path.read_text(encoding="utf-8")))


def test_a_shared_token_of_ordinary_text_is_listed_as_before(capsys, make_config):
    path = make_config({})
    config = jc.read_config(path)
    config["auth"] = {"peers": {"desk": GOOD}, "token": "made-up-é-secret"}
    jc.write_config(path, config)
    code, out, err = ai(capsys, path, "bridge", "list")
    assert code == 0 and "desk" in out and "made-up" not in out + err, out + err


# ---------------------------------------------------------------- a child that timed out or crashed


@pytest.mark.parametrize("returncode, said", [(124, "timed out after 60 s"), (1, "failed (exit 1)")])
def test_a_real_restore_says_how_the_merge_ended(hosts, tmp_path, monkeypatch, returncode, said):
    stop(hosts.new)
    backup(hosts.old, tmp_path / "bk")
    config_dir = tmp_path / "config-dir"
    shutil.copytree(hosts.new.config_file.parent, config_dir)
    monkeypatch.setattr(bridge_move, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(bridge_move, "CONFIG_FILE", config_dir / "config.yaml")
    monkeypatch.setattr(bridge_move, "service_state", lambda: "stopped")
    child(monkeypatch, returncode, f"Traceback: {PHRASE}")
    with pytest.raises(bridge_move.Failure) as failed:
        bridge_move.cmd_restore(SimpleNamespace(from_dir=tmp_path / "bk", dry_run=False, yes=True))
    assert said in str(failed.value) and PHRASE not in str(failed.value), str(failed.value)


@pytest.mark.parametrize("returncode, said", [(124, "timed out after 60 s"), (1, "failed (exit 1)")])
def test_a_dry_run_whose_check_ran_and_gave_no_answer_does_not_suggest_deploy(hosts, tmp_path, monkeypatch,
                                                                             returncode, said):
    stop(hosts.new)
    backup(hosts.old, tmp_path / "bk")
    monkeypatch.setattr(bridge_move, "CONFIG_DIR", hosts.new.config_file.parent)
    monkeypatch.setattr(bridge_move, "CONFIG_FILE", hosts.new.config_file)
    monkeypatch.setattr(bridge_move, "service_state", lambda: "stopped")
    child(monkeypatch, returncode, f"Traceback: {PHRASE}")
    with pytest.raises(bridge_move.Failure) as failed:
        bridge_move.cmd_restore(SimpleNamespace(from_dir=tmp_path / "bk", dry_run=True, yes=True))
    why = str(failed.value)
    assert "NOT checked" in why and said in why and "deploy bridge --name" not in why, why
    assert PHRASE not in why


# ---------------------------------------------------------------- the digest scan runs only for a refusal


def scans(monkeypatch):
    seen = []
    monkeypatch.setattr(config_loader, "shows_peer_name", lambda name, *a: seen.append(name) or True)
    return seen


def test_peers_that_are_taken_are_not_scanned(monkeypatch):
    seen = scans(monkeypatch)
    assert auth_refusal({"auth": {"peers": {f"p{n}": sha(str(n)) for n in range(20)}}}) is None
    assert not seen


def test_only_the_peers_sharing_a_token_are_scanned_and_named(monkeypatch):
    seen = scans(monkeypatch)
    why = auth_refusal({"auth": {"peers": {"desk": GOOD, "other": sha("x"), "twin": GOOD}}})
    assert "peer 'desk' and peer 'twin'" in why and seen == ["desk", "twin"], why


# ---------------------------------------------------------------- a key's digest mistyped under a role


@pytest.mark.parametrize("role", ["user", "observer"])
@pytest.mark.parametrize("key, value, quoted", [(PHRASE, sha(PHRASE)[:-2], False),
                                                ("desk", sha("another token")[:-2], True)],
                         ids=["the-key's-own", "unrelated"])
def test_deploy_list_and_a_mistyped_role_digest(capsys, monkeypatch, make_config, role, key, value, quoted):
    path = make_config({})
    config = jc.read_config(path)
    config["auth"] = {"peers": {key: GOOD}, f"{role}_token_sha256": value}
    jc.write_config(path, config)
    monkeypatch.setattr(config_tool, "CONFIG_PATH", path)
    facts = config_tool.cmd_inspect(None)
    assert value not in facts["role_sha256"] and value not in str(facts)
    facts.update(host="127.0.0.1", name="own", peers=[key])
    monkeypatch.setattr(deploy.tsadmin, "access_token", lambda: "t")
    monkeypatch.setattr(deploy.tsadmin, "list_devices", lambda _t: [])
    monkeypatch.setattr(deploy, "reported_facts", lambda: facts)
    deploy.cmd_list(None)
    out = capsys.readouterr().out
    assert (key in out) is quoted and ("(auth.peers entry 1)" in out) is not quoted, out


@pytest.mark.parametrize("target, starts", [("windows", "see why: & 'python' -B '"), ("linux", "see why: python -B ")])
def test_the_by_hand_check_command_can_be_pasted_into_the_hosts_shell(hosts, tmp_path, monkeypatch, target, starts):
    stop(hosts.new)
    backup(hosts.old, tmp_path / "bk")
    monkeypatch.setattr(bridge_move, "CONFIG_DIR", hosts.new.config_file.parent)
    monkeypatch.setattr(bridge_move, "CONFIG_FILE", hosts.new.config_file)
    monkeypatch.setattr(bridge_move, "service_state", lambda: "stopped")
    child(monkeypatch, 1, "")
    monkeypatch.setattr(bridge_move, "TARGET", target)
    with pytest.raises(bridge_move.Failure) as failed:
        bridge_move.cmd_restore(SimpleNamespace(from_dir=tmp_path / "bk", dry_run=True, yes=True))
    assert starts in str(failed.value), str(failed.value)


# Every character here is legal in a file name on Windows and Linux
AWKWARD = ["plain", "with space", "$HOME", "$(echo gone)", "it's", "a`b", "x\u2019;y", "\u2018q\u201a\u201b", "a&b;(c)"]


def in_shell(target, command):
    """command run by the shell it is printed for."""
    if target == "windows":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        argv = [shell, "-NoProfile", "-NonInteractive", "-EncodedCommand",
                base64.b64encode(command.encode("utf-16-le")).decode()]
    else:
        shell = shutil.which("sh")
        argv = [shell, "-c", command]
    if shell is None:
        pytest.skip(f"no shell for {target} here")
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)


@pytest.mark.parametrize("target", ["windows", "linux"])
def test_the_by_hand_command_hands_awkward_paths_to_the_check_unchanged(tmp_path, monkeypatch, target):
    here = tmp_path / "it's $HOME here"
    here.mkdir()
    (here / "bridge_move_config.py").write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n",
                                                encoding="utf-8")
    monkeypatch.setattr(bridge_move, "HERE", here)
    monkeypatch.setattr(bridge_move, "venv_python", lambda: Path(sys.executable))
    monkeypatch.setattr(bridge_move, "TARGET", target)
    for name in AWKWARD:
        paths = [tmp_path / name / leaf for leaf in ("config.yaml", "tls", "local.yaml")]
        res = in_shell(target, bridge_move.by_hand_check(*paths))
        assert res.returncode == 0, (name, res.stderr)
        assert json.loads(res.stdout) == ["check", "--backup", str(paths[0]), "--tls-dir", str(paths[1]),
                                          "--local", str(paths[2])], name


@pytest.mark.parametrize("returncode, stderr, said", [
    (124, "python timed out", "the check timed out after 60 s"),
    (1, f"Traceback: {PHRASE}", "the check failed (exit 1)")], ids=["timeout", "crash"])
def test_the_backup_note_says_how_the_check_ended(monkeypatch, capsys, tmp_path, returncode, stderr, said):
    child(monkeypatch, returncode, stderr)
    bridge_move.warn_if_restore_would_refuse(tmp_path / "config.yaml", tmp_path)
    note = capsys.readouterr().out
    assert "not checked" in note and said in note and "venv" not in note and PHRASE not in note, note


def test_the_backup_note_without_a_venv_names_only_that(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(bridge_move, "venv_python", lambda: None)
    bridge_move.warn_if_restore_would_refuse(tmp_path / "config.yaml", tmp_path)
    note = capsys.readouterr().out
    assert "(no venv here)" in note and "the check" not in note, note


def test_the_backup_has_no_note_when_the_check_passes(monkeypatch, capsys, tmp_path):
    child(monkeypatch, 0, "")
    bridge_move.warn_if_restore_would_refuse(tmp_path / "config.yaml", tmp_path)
    assert capsys.readouterr().out == ""


def test_a_dry_run_whose_check_could_not_be_started_says_so(hosts, tmp_path, monkeypatch):
    stop(hosts.new)
    backup(hosts.old, tmp_path / "bk")
    monkeypatch.setattr(bridge_move, "CONFIG_DIR", hosts.new.config_file.parent)
    monkeypatch.setattr(bridge_move, "CONFIG_FILE", hosts.new.config_file)
    monkeypatch.setattr(bridge_move, "service_state", lambda: "stopped")

    def unstartable(*_args, **_kwargs):
        raise PermissionError(13, "made-up refusal", PHRASE)

    monkeypatch.setattr(bridge_move, "venv_python", lambda: "python")
    monkeypatch.setattr(bridge_move, "run", unstartable)
    with pytest.raises(bridge_move.Failure) as failed:
        bridge_move.cmd_restore(SimpleNamespace(from_dir=tmp_path / "bk", dry_run=True, yes=True))
    why = str(failed.value)
    assert "could not be started (made-up refusal)" in why and "deploy bridge --name" not in why, why
    assert PHRASE not in why
