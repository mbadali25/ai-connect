"""deploy/bridge_move.py and bridge_move_config.py, against fakes only (CLDDEV-326, CLDDEV-355).

Two fake machines (tests/deploy_box.py): an OLD host, fully provisioned by `deploy bridge`, and
a NEW host, provisioned the same way. Every test backs the old host up and restores onto the
new one with bridge_move.py itself, run as a real subprocess with no terminal -- the same way a
Claude session or a human at a non-interactive shell would run it. Nothing here reaches a real
Tailscale, a real systemd/schtasks, or a real Bridge: FakeBridge stands in for the WebSocket
listener, and the fakes on PATH stand in for every system tool.
"""
import hashlib
import json
import shutil
import ssl
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import bridge_tls
from config_loader import server_settings
from deploy_box import Box, FakeBridge, Phase, leaks

sys.path.append(str(Path(__file__).resolve().parent.parent / "deploy"))
import bridge_move_config  # noqa: E402  pylint: disable=wrong-import-position,import-error


@pytest.fixture(params=["linux", "windows"])
def hosts(request, tmp_path_factory, venv):
    """An OLD and a NEW Bridge host, each fully provisioned by `deploy bridge`, on one OS
    flavour. The old host has two peers (laptop, desk) besides its own; the new host has none
    besides its own -- the shape every restore in this file starts from."""
    target = request.param
    old_box = Box(tmp_path_factory.mktemp(f"old-{target}"), venv, target)
    new_box = Box(tmp_path_factory.mktemp(f"new-{target}"), venv, target)

    def accepted(box):
        return lambda: set(((box.config().get("auth") or {}).get("peers") or {}).values()) \
            if box.config_file.exists() else set()

    old_server = FakeBridge(accepted(old_box), old_box.config_file.parent)
    new_server = FakeBridge(accepted(new_box), new_box.config_file.parent)
    try:
        old_run = Phase(old_box, "bridge", "--name", "old-host", "--peer", "laptop", "--peer", "desk",
                        "--port", str(old_server.port))
        assert old_run.res.returncode == 0, old_run.text
        new_run = Phase(new_box, "bridge", "--name", "new-host", "--port", str(new_server.port))
        assert new_run.res.returncode == 0, new_run.text
        serve_both(old_box)  # the host being retired was set up before 0.3.1: ws:// beside wss://
        yield SimpleNamespace(old=old_box, new=new_box, target=target)
    finally:
        old_server.close()
        new_server.close()


def serve_both(box) -> None:
    config = box.config()
    del config["server"]["tls"]
    box.config_file.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def stop(box) -> None:
    res = box.bridge_move("stop", "--yes")
    assert res.returncode == 0, res.stdout + res.stderr


def backup(box, out: Path):
    res = box.bridge_move("backup", "--out", str(out))
    assert res.returncode == 0, res.stdout + res.stderr
    return res


def restore(box, backup_dir: Path, *, yes: bool = True):
    args = ["restore", "--from", str(backup_dir)]
    if yes:
        args.append("--yes")
    return box.bridge_move(*args)


def auth_peers(config: dict) -> dict:
    return (config.get("auth") or {}).get("peers") or {}


# ---------------------------------------------------------------- round trip


def test_backup_then_restore_round_trip(hosts, tmp_path):
    """A plain backup of the old host, restored onto the new host, leaves the new host serving
    the old host's peers and message-adjacent secrets, while keeping its own address and
    identity -- the move this whole script exists to do."""
    old_config = hosts.old.config()
    old_peers = set(auth_peers(old_config))
    assert old_peers == {"old-host", "laptop", "desk"}

    stop(hosts.new)  # a just-deployed service is running; restore refuses until it is stopped
    bk = backup(hosts.old, tmp_path / "backup1")
    assert "WARNING" not in bk.stdout, bk.stdout

    new_config_before = hosts.new.config()
    own_bridge_url_before = new_config_before["client"]["bridge_url"]
    own_token_before = new_config_before["client"]["token"]

    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode == 0, res.stdout + res.stderr

    merged = hosts.new.config()
    # The backup's peers (other than this host's own) are now here, with the backup's hashes
    assert auth_peers(merged)["laptop"] == old_peers_hash(old_config, "laptop")
    assert auth_peers(merged)["desk"] == old_peers_hash(old_config, "desk")
    # This host's own entry, address and identity are untouched -- the backup never supplies them
    assert merged["client"]["bridge_url"] == own_bridge_url_before
    assert merged["client"]["token"] == own_token_before
    assert merged["server"]["host"] == new_config_before["server"]["host"]
    assert merged["server"]["port"] == new_config_before["server"]["port"]
    assert auth_peers(merged)["new-host"] == auth_peers(new_config_before)["new-host"]

    # user.token / observer.token moved with the now-authoritative auth: hashes
    config_dir = hosts.new.home / ".config" / "ai-connect"
    old_dir = hosts.old.home / ".config" / "ai-connect"
    assert (config_dir / "user.token").read_text(encoding="utf-8") == \
        (old_dir / "user.token").read_text(encoding="utf-8")
    assert (config_dir / "observer.token").read_text(encoding="utf-8") == \
        (old_dir / "observer.token").read_text(encoding="utf-8")
    # own-peer.token (if either host had one) is never clobbered by the other host's copy
    new_own_token = config_dir / "own-peer.token"
    if new_own_token.exists():
        before_text = new_own_token.read_text(encoding="utf-8")
        assert before_text != (old_dir / "own-peer.token").read_text(encoding="utf-8") \
            if (old_dir / "own-peer.token").exists() else True


def old_peers_hash(config: dict, name: str) -> str:
    return auth_peers(config)[name]


# ---------------------------------------------------------------- repeat restore after revoke + rotate


def test_repeat_restore_after_revoke_and_rotate_does_not_resurrect_or_undo(hosts, tmp_path):
    """The exact repro a 'local wins on a name both hold' merge gets wrong: revoke a peer and
    rotate another's hash on the old host, take a second backup, and restore it onto a host that
    already has the FIRST backup's peers. The revoked peer must disappear and the rotated hash
    must win -- not come back because the new host's own copy (from the first restore) still has
    the old entry."""
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    assert restore(hosts.new, tmp_path / "backup1").returncode == 0

    # Revoke "laptop" and rotate "desk" directly on the old host's own config.yaml -- this test
    # is about bridge_move.py's merge, not about deploy.py's own revoke/rotate commands
    old_config_path = hosts.old.config_file
    old_config = yaml.safe_load(old_config_path.read_text(encoding="utf-8"))
    del old_config["auth"]["peers"]["laptop"]
    rotated_hash = hashlib.sha256(b"a-brand-new-desk-token").hexdigest()
    old_config["auth"]["peers"]["desk"] = rotated_hash
    old_config_path.write_text(yaml.safe_dump(old_config, sort_keys=False), encoding="utf-8")

    stop(hosts.new)  # the first restore's `deploy bridge` rerun is out of scope here; stay stopped
    backup(hosts.old, tmp_path / "backup2")
    res = restore(hosts.new, tmp_path / "backup2")
    assert res.returncode == 0, res.stdout + res.stderr

    merged = hosts.new.config()
    assert "laptop" not in auth_peers(merged), "a revoked peer must not survive a second restore"
    assert auth_peers(merged)["desk"] == rotated_hash, "a rotated hash must win over the stale local copy"
    assert "new-host" in auth_peers(merged), "this host's own entry must still be there"


def test_repeat_restore_of_the_same_backup_is_not_a_collision(hosts, tmp_path):
    """Restoring the same backup twice (a retry, or a rehearsal before the real move) must not
    be refused as a name collision: the peers are identical both times, not a genuine conflict."""
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    first = restore(hosts.new, tmp_path / "backup1")
    assert first.returncode == 0, first.stdout + first.stderr
    stop(hosts.new)
    second = restore(hosts.new, tmp_path / "backup1")
    assert second.returncode == 0, second.stdout + second.stderr


def test_backup_wins_even_over_a_differing_local_entry_for_another_name(hosts, tmp_path):
    """A peer name that is NOT this host's own, present on both sides with DIFFERENT hashes, is
    not a conflict restore stops and asks a person about: the backup is authoritative for every
    name but this host's own, by design (see merge_auth's own docstring) -- a local value under
    another name is never this host's data, only whatever an earlier restore left there."""
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")

    new_config_path = hosts.new.config_file
    new_config = yaml.safe_load(new_config_path.read_text(encoding="utf-8"))
    different_hash = hashlib.sha256(b"a-completely-different-desk").hexdigest()
    new_config["auth"]["peers"]["desk"] = different_hash
    new_config_path.write_text(yaml.safe_dump(new_config, sort_keys=False), encoding="utf-8")

    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode == 0, res.stdout + res.stderr
    merged = hosts.new.config()
    assert auth_peers(merged)["desk"] != different_hash
    assert auth_peers(merged)["desk"] == auth_peers(hosts.old.config())["desk"]


# ---------------------------------------------------------------- corrupt / missing backup


def test_restore_refuses_a_backup_missing_a_manifest_file(hosts, tmp_path):
    """A file the manifest lists but that is missing from the backup directory -- restore must
    refuse before touching the new host's config directory at all, not report success. The fake
    machine never runs a real Bridge process, so messages.db is never created; config.yaml is
    always there, and the manifest always lists it."""
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    broken = tmp_path / "broken"
    shutil.copytree(tmp_path / "backup1", broken)
    (broken / "config.yaml").unlink()

    config_dir = hosts.new.home / ".config" / "ai-connect"
    before = sorted(p.relative_to(config_dir) for p in config_dir.rglob("*") if p.is_file())

    res = restore(hosts.new, broken)
    assert res.returncode != 0
    assert "config.yaml" in res.stderr

    after = sorted(p.relative_to(config_dir) for p in config_dir.rglob("*") if p.is_file())
    assert before == after, "a refused restore must not have touched the config directory at all"


def test_restore_refuses_a_backup_with_a_tampered_file(hosts, tmp_path):
    """A file present but not matching its manifest sha256 (edited or corrupted since the
    backup was made) is refused the same way a missing file is."""
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    tampered = tmp_path / "tampered"
    shutil.copytree(tmp_path / "backup1", tampered)
    (tampered / "user.token").write_text("not-the-real-token\n", encoding="utf-8")

    res = restore(hosts.new, tampered)
    assert res.returncode != 0
    assert "user.token" in res.stderr


# ---------------------------------------------------------------- --yes gate


def test_restore_refuses_without_yes_non_interactively(hosts, tmp_path):
    """No terminal and no --yes: restore must refuse and name the flag, never proceed."""
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    res = restore(hosts.new, tmp_path / "backup1", yes=False)
    assert res.returncode != 0
    assert "--yes" in res.stderr


def test_restore_refuses_while_the_new_hosts_service_is_running(hosts, tmp_path):
    """restore must refuse while the host it is restoring onto still has its own, just-deployed
    service running -- it should not be writing to the message store it is about to replace."""
    backup(hosts.old, tmp_path / "backup1")
    # hosts.new was never stopped here: `deploy bridge` leaves it running
    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode != 0
    assert "running" in res.stderr


# ---------------------------------------------------------------- status / stop smoke


def test_status_reports_the_masked_url_and_a_version(hosts):
    res = hosts.old.bridge_move("status")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "bridge version:" in res.stdout
    token = hosts.old.config()["client"]["token"]
    assert token not in res.stdout, "status must never print the raw peer token"


def test_stop_leaves_the_service_enabled_not_decommissioned(hosts):
    res = hosts.old.bridge_move("stop", "--yes")
    assert res.returncode == 0, res.stdout + res.stderr
    again = hosts.old.bridge_move("status")
    assert "stopped" in again.stdout or "absent" in again.stdout


# ---------------------------------------------------------------- server.tls.required on the old host


def unpin(box) -> None:
    """The new host's own peer on plain ws://, as a `deploy bridge` before 0.2.59 left it."""
    config = box.config()
    config["client"]["bridge_url"] = f"ws://{config['server']['host']}:{config['server']['port']}"
    config["client"].pop("bridge_fingerprint", None)
    box.config_file.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def fingerprint_in(backup_dir: Path) -> str:
    pem = (backup_dir / "tls" / "bridge-cert.pem").read_text(encoding="ascii")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


@pytest.mark.parametrize("required", [False, True], ids=["not-required", "required"])
def test_restore_repins_a_pinned_client_to_the_restored_certificate(hosts, tmp_path, required):
    """A fresh `deploy bridge` pins its own peer; restore replaces tls/, so the old pin would fail closed."""
    if required:
        require_tls(hosts.old)
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    before = hosts.new.config()["client"]
    assert before["bridge_url"].startswith("wss://")
    assert before["bridge_fingerprint"] != fingerprint_in(tmp_path / "backup1")

    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode == 0, res.stdout + res.stderr
    client = hosts.new.config()["client"]
    assert client["bridge_url"] == before["bridge_url"]
    assert client["bridge_fingerprint"] == fingerprint_in(tmp_path / "backup1")
    assert client["token"] == before["token"]


def test_restore_keeps_a_pin_it_cannot_honour_and_says_so(hosts, tmp_path):
    config = hosts.old.config()
    config["server"]["tls"] = {"enabled": False}
    hosts.old.config_file.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    before = hosts.new.config()["client"]

    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode == 0, res.stdout + res.stderr
    assert hosts.new.config()["client"] == before
    assert "ai-connect unpin" in res.stdout and "ai-connect pin" in res.stdout


def test_a_move_of_a_wss_only_bridge_passes_the_second_deploy_and_refuses_unpin(hosts, tmp_path):
    """The old Bridge required TLS: the new host stays wss:// only, and --unpin there cannot lock it out."""
    port = hosts.new.config()["server"]["port"]
    config = hosts.old.config()
    config["server"]["tls"] = {"required": True}
    hosts.old.config_file.write_text(yaml.safe_dump(config), encoding="utf-8")
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    assert restore(hosts.new, tmp_path / "backup1").returncode == 0
    run = Phase(hosts.new, "bridge", "--name", "new-host", "--port", str(port))
    assert run.res.returncode == 0, run.text
    assert f"wss://127.0.0.1:{port + 1} accepted" in run.out
    before = hosts.new.config_file.read_bytes()
    refused = Phase(hosts.new, "bridge", "--name", "new-host", "--port", str(port), "--unpin")
    assert refused.res.returncode != 0 and "allow-plain" in refused.text, refused.text
    assert hosts.new.config_file.read_bytes() == before


def test_deploy_bridge_restore_deploy_bridge_passes_the_health_check(hosts, tmp_path):
    """The runbook's order, without server.tls.required."""
    port = hosts.new.config()["server"]["port"]
    assert hosts.new.config()["server"]["tls"]["required"] is True  # a new host's own default
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    assert restore(hosts.new, tmp_path / "backup1").returncode == 0
    # The backup is authoritative: the old Bridge served ws://, so the new host does too
    assert "tls" not in hosts.new.config()["server"]
    run = Phase(hosts.new, "bridge", "--name", "new-host", "--port", str(port))
    assert run.res.returncode == 0, run.text
    assert f"wss://127.0.0.1:{port + 1} accepted" in run.out
    if hosts.target == "windows":  # the second deploy bridge opens the ws:// port the first one left out
        assert hosts.new.state()["rule_ports"]["AI-Connect Bridge"] == f"{port},{port + 1}"
    else:
        assert sorted(line.split("/tcp")[0] for line in hosts.new.state()["ufw"]) == [str(port), str(port + 1)]


def require_tls(box, **tls) -> None:
    config = box.config()
    config["server"]["tls"] = {"required": True, **tls}
    box.config_file.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


@pytest.mark.parametrize("tls_port", [None, 23456])
def test_restore_pins_the_new_hosts_own_client_when_the_backup_requires_tls(hosts, tmp_path, tls_port):
    """With server.tls.required the Bridge opens no ws:// listener, and `deploy bridge` leaves this
    host's own peer on ws://: restore must move it to wss://, pinned to the restored certificate."""
    require_tls(hosts.old, **({"port": tls_port} if tls_port else {}))
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    unpin(hosts.new)
    before = hosts.new.config()
    assert before["client"]["bridge_url"].startswith("ws://")

    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode == 0, res.stdout + res.stderr

    merged = hosts.new.config()
    port = tls_port or before["server"]["port"] + 1
    assert merged["client"]["bridge_url"] == f"wss://{before['server']['host']}:{port}"
    pem = (tmp_path / "backup1" / "tls" / "bridge-cert.pem").read_text(encoding="ascii")
    assert merged["client"]["bridge_fingerprint"] == hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    assert merged["client"]["token"] == before["client"]["token"]
    assert merged["server"]["tls"]["required"] is True


def test_restore_leaves_an_unpinned_client_alone_when_tls_is_not_required(hosts, tmp_path):
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    unpin(hosts.new)
    before = hosts.new.config()["client"]
    assert restore(hosts.new, tmp_path / "backup1").returncode == 0
    assert hosts.new.config()["client"] == before


# ---------------------------------------------------------------- journals and a failed restore


JOURNALS = ("messages.db-journal", "messages-transport.db-journal")


def config_dir_of(box) -> Path:
    return box.home / ".config" / "ai-connect"


def write_files(directory: Path, names, text: str) -> None:
    for name in names:
        (directory / name).write_text(f"{text} {name}", encoding="utf-8")


def test_backup_includes_the_transport_journal(hosts, tmp_path):
    write_files(config_dir_of(hosts.old), ("messages-transport.db", *JOURNALS), "old")
    backup(hosts.old, tmp_path / "backup1")
    for name in JOURNALS:
        assert (tmp_path / "backup1" / name).read_text(encoding="utf-8") == f"old {name}"


def test_restore_removes_a_local_journal_the_backup_lacks(hosts, tmp_path):
    """A journal left beside a replaced database would be replayed into it on the next start."""
    write_files(config_dir_of(hosts.old), ("messages.db", "messages-transport.db"), "old")
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    write_files(config_dir_of(hosts.new), JOURNALS, "new")

    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode == 0, res.stdout + res.stderr
    for name in JOURNALS:
        assert not (config_dir_of(hosts.new) / name).exists(), name


def test_restore_keeps_the_journal_of_a_database_the_backup_does_not_carry(hosts, tmp_path):
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")  # the fake old host has no message store
    write_files(config_dir_of(hosts.new), ("messages.db", "messages.db-journal"), "new")

    assert restore(hosts.new, tmp_path / "backup1").returncode == 0
    assert (config_dir_of(hosts.new) / "messages.db-journal").read_text(encoding="utf-8") == \
        "new messages.db-journal"


def break_the_merge(backup_dir: Path) -> None:
    """A backup that passes its manifest check but whose config.yaml the merge cannot parse, so
    restore fails after every file is already copied in."""
    bad = backup_dir / "config.yaml"
    bad.write_text("auth: [unclosed\n", encoding="utf-8")
    manifest_path = backup_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["files"]:
        if entry["path"] == "config.yaml":
            entry["sha256"] = hashlib.sha256(bad.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def test_a_failed_restore_removes_what_was_not_there_before(hosts, tmp_path):
    """The merge fails after the files are copied in: every one that did not exist on this host
    must be gone again, and every one that did must hold its old bytes."""
    new_dir = config_dir_of(hosts.new)
    added = ("messages.db", "messages.db-journal", "messages-transport.db", "messages-transport.gap",
             "invites.json")
    write_files(config_dir_of(hosts.old), added, "old")
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    for name in added:
        (new_dir / name).unlink(missing_ok=True)
    shutil.rmtree(new_dir / "peer-tokens", ignore_errors=True)
    break_the_merge(tmp_path / "backup1")

    def files() -> dict:
        return {p.relative_to(new_dir).as_posix(): p.read_bytes() for p in new_dir.rglob("*")
                if p.is_file() and p.suffix != ".lock"}

    before = files()
    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode != 0
    assert "rolled" in res.stderr
    assert files() == before
    assert not (new_dir / "peer-tokens").exists()


@pytest.mark.parametrize("subdir", [None, "kept-empty"])
def test_a_failed_restore_empties_a_token_folder_that_was_empty_before(hosts, tmp_path, subdir):
    """peer-tokens/ existed with no file in it: the old host's token files copied in must be gone
    again, and the folder itself, with any empty folder inside it, must still be there."""
    old_tokens = config_dir_of(hosts.old) / "peer-tokens"
    assert any(old_tokens.iterdir()), "the old host must have token files for restore to copy in"
    new_tokens = config_dir_of(hosts.new) / "peer-tokens"
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    shutil.rmtree(new_tokens, ignore_errors=True)
    new_tokens.mkdir()
    if subdir:
        (new_tokens / subdir).mkdir()
    break_the_merge(tmp_path / "backup1")

    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode != 0
    assert "rolled" in res.stderr
    assert "WARNING" not in res.stdout, res.stdout
    assert new_tokens.is_dir()
    assert [p.name for p in new_tokens.rglob("*")] == ([subdir] if subdir else [])


# ---------------------------------------------------------------- refusals of pin_client_if_tls_required


def tls_required_config(**tls) -> dict:
    return {"server": {"host": "127.0.0.1", "port": 9999, "tls": {"required": True, **tls}},
            "client": {"name": "new-host", "bridge_url": "ws://127.0.0.1:9999"}}


def write_cert(config_dir: Path, cert: str | None, key: str | None) -> None:
    (config_dir / "tls").mkdir()
    for name, text in (("bridge-cert.pem", cert), ("bridge-key.pem", key)):
        if text is not None:
            (config_dir / "tls" / name).write_text(text, encoding="ascii")


@pytest.mark.parametrize("tls, cert, key, expected", [
    ({}, None, None, "there is no certificate"),
    ({}, "not a certificate", "not a key", "cannot be pinned"),
    ({}, "not a certificate", None, "cannot be pinned"),
    ({"port": "not-a-port"}, None, None, "cannot be pinned"),
], ids=["no-certificate", "unreadable-certificate", "key-missing", "bad-tls-setting"])
def test_pinning_refuses_when_this_host_cannot_be_pinned(tmp_path, tls, cert, key, expected):
    if cert or key:
        write_cert(tmp_path, cert, key)
    config = tls_required_config(**tls)
    with pytest.raises(SystemExit) as refused:
        bridge_move_config.pin_client_if_tls_required(config, tmp_path)
    assert expected in str(refused.value.code)
    assert config == tls_required_config(**tls), "a refusal must leave the config as it was"


def test_pinning_allows_a_host_with_a_usable_certificate(tmp_path):
    info = bridge_tls.generate(tmp_path)
    config = tls_required_config(port=23456)
    assert bridge_move_config.pin_client_if_tls_required(config, tmp_path) is True
    assert config["client"] == {"name": "new-host", "bridge_url": "wss://127.0.0.1:23456",
                                "bridge_fingerprint": info.fingerprint}


@pytest.mark.parametrize("tls, cert", [({}, False), ({"enabled": False}, True)], ids=["no-certificate", "tls-off"])
def test_pinning_leaves_a_pinned_client_it_cannot_repin_when_tls_is_not_required(tmp_path, tls, cert):
    if cert:
        bridge_tls.generate(tmp_path)
    config = tls_required_config(**tls)
    config["server"]["tls"]["required"] = False
    config["client"].update(bridge_url="wss://127.0.0.1:10000", bridge_fingerprint="ab" * 32)
    before = dict(config["client"])
    assert bridge_move_config.pin_client_if_tls_required(config, tmp_path) is False
    assert config["client"] == before


def test_pinning_repins_a_pinned_client_on_the_backups_own_tls_port(tmp_path):
    info = bridge_tls.generate(tmp_path)
    config = tls_required_config(port=23456)
    config["server"]["tls"]["required"] = False
    config["client"].update(bridge_url="wss://127.0.0.1:10000", bridge_fingerprint="ab" * 32)
    assert bridge_move_config.pin_client_if_tls_required(config, tmp_path) is True
    assert config["client"]["bridge_url"] == "wss://127.0.0.1:23456"
    assert config["client"]["bridge_fingerprint"] == info.fingerprint


def test_pinning_allows_tls_not_required_without_a_certificate(tmp_path):
    config = tls_required_config()
    config["server"]["tls"]["required"] = False
    assert bridge_move_config.pin_client_if_tls_required(config, tmp_path) is False
    assert config["client"]["bridge_url"] == "ws://127.0.0.1:9999"


# ---------------------------------------------------------------- an old system Python


def test_an_old_python_is_told_so_before_anything_needs_yaml():
    """The wrappers run the system Python: an old one, without PyYAML, must get the version message."""
    script = Path(__file__).resolve().parent.parent / "deploy" / "bridge_move.py"
    code = ("import runpy, sys\n"
            "sys.version_info = (3, 8, 0, 'final', 0)\n"
            "sys.modules['yaml'] = None\n"  # makes `import yaml` raise ModuleNotFoundError
            "sys.path.insert(0, sys.argv[1].rpartition(sys.argv[2])[0])\n"  # as running the script would
            "runpy.run_path(sys.argv[1], run_name='__main__')\n")
    res = subprocess.run([sys.executable, "-c", code, str(script), script.name], capture_output=True, text=True,
                         timeout=60, check=False)
    assert res.returncode == 1, res.stdout + res.stderr
    assert res.stderr.strip() == "bridge_move: Python 3.11 or newer is required"


def test_a_python_without_pyyaml_is_told_so():
    """A new enough system Python without PyYAML gets a message naming the fix, not a traceback."""
    script = Path(__file__).resolve().parent.parent / "deploy" / "bridge_move.py"
    code = ("import runpy, sys\n"
            "sys.modules['yaml'] = None\n"  # makes `import yaml` raise ModuleNotFoundError
            "sys.path.insert(0, sys.argv[1].rpartition(sys.argv[2])[0])\n"
            "runpy.run_path(sys.argv[1], run_name='__main__')\n")
    res = subprocess.run([sys.executable, "-c", code, str(script), script.name], capture_output=True, text=True,
                         timeout=60, check=False)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "Traceback" not in res.stderr
    assert res.stderr.startswith("bridge_move: PyYAML is not installed"), res.stderr
    assert "venv" in res.stderr


# ---------------------------------------------------------------- what the merge writes, or refuses to


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def merge_files(tmp_path: Path, backup_config: dict, local_config: dict | None = None) -> list[str]:
    """Write a backup and a local config.yaml and return the merge-auth argv for them."""
    if local_config is None:
        local_config = {"server": {"host": "127.0.0.1", "port": 9999}, "client": {"name": "new-host"},
                        "auth": {"peers": {"new-host": sha("new")}}}
    for name, data in (("backup.yaml", backup_config), ("local.yaml", local_config)):
        (tmp_path / name).write_text(yaml.safe_dump(data), encoding="utf-8")
    return ["merge-auth", "--backup", str(tmp_path / "backup.yaml"), "--local", str(tmp_path / "local.yaml"),
            "--out", str(tmp_path / "out.yaml")]


@pytest.mark.parametrize("old, expected", [
    ({"server": {"history_days": 0}}, "server.history_days"),
    ({"auth": {"peers": {"laptop": sha("new")}}}, "same token"),  # this host's own entry collides
    ({"server": {"allow_public_listen": "yes"}}, "server.allow_public_listen"),
], ids=["bad-setting", "one-token-twice", "bad-flag"])
def test_merge_refuses_a_result_the_bridge_would_refuse(tmp_path, old, expected):
    argv = merge_files(tmp_path, old)
    with pytest.raises(SystemExit) as refused:
        bridge_move_config.main(argv)
    assert expected in str(refused.value.code)
    assert sha("new") not in str(refused.value.code)
    assert not (tmp_path / "out.yaml").exists()


@pytest.mark.parametrize("server", ["text", ["port"], [], "", 0, False])
def test_merge_refuses_a_server_section_that_is_not_a_mapping(tmp_path, server):
    argv = merge_files(tmp_path, {"server": server, "auth": {"peers": {"laptop": sha("laptop")}}})
    with pytest.raises(SystemExit) as refused:
        bridge_move_config.main(argv)
    assert "server: is not a mapping" in str(refused.value.code)
    assert not (tmp_path / "out.yaml").exists()


def test_merge_allows_a_null_server_section(tmp_path):
    assert bridge_move_config.main(merge_files(tmp_path, {"server": None})) == 0


def merged_from(tmp_path: Path, backup_config: dict, local_config: dict | None = None) -> dict:
    assert bridge_move_config.main(merge_files(tmp_path, backup_config, local_config)) == 0
    return yaml.safe_load((tmp_path / "out.yaml").read_text(encoding="utf-8"))


def test_merge_carries_the_old_bridge_sections_role_hashes_and_history(tmp_path):
    """auth_settings and server_settings still read these from a pre-2.3 bridge: section."""
    merged = merged_from(tmp_path, {"bridge": {"user_token_sha256": sha("user"),
                                               "observer_token_sha256": sha("observer"), "history_days": 7}})
    settings = server_settings(merged)
    assert settings.user_token_sha256 == sha("user")
    assert settings.observer_token_sha256 == sha("observer")
    assert settings.history_days == 7


def test_merge_drops_this_hosts_own_old_bridge_section_values(tmp_path):
    """The backup is authoritative: a role hash it does not hold must not come from a local bridge:."""
    local_config = {"server": {"host": "127.0.0.1", "port": 9999}, "client": {"name": "new-host"},
                    "bridge": {"user_token_sha256": sha("stale-user"), "observer_token_sha256": sha("stale"),
                               "history_days": 3, "host": "kept"}}
    merged = merged_from(tmp_path, {}, local_config)
    settings = server_settings(merged)
    assert settings.user_token_sha256 == ""
    assert settings.observer_token_sha256 == ""
    assert settings.history_days != 3
    assert merged["bridge"] == {"host": "kept"}


def test_merge_prefers_the_new_key_over_the_old_one(tmp_path):
    merged = merged_from(tmp_path, {"auth": {"user_token_sha256": sha("new-key")}, "server": {"history_days": 9},
                                    "bridge": {"user_token_sha256": sha("old-key"), "history_days": 2}})
    settings = server_settings(merged)
    assert (settings.user_token_sha256, settings.history_days) == (sha("new-key"), 9)


def test_restore_of_a_config_the_bridge_would_refuse_is_rolled_back(hosts, tmp_path):
    config = hosts.old.config()
    config["server"]["history_days"] = 0
    hosts.old.config_file.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    stop(hosts.new)
    backup(hosts.old, tmp_path / "backup1")
    before = hosts.new.config_file.read_bytes()

    res = restore(hosts.new, tmp_path / "backup1")
    assert res.returncode != 0
    assert "server.history_days" in res.stderr and "rolled" in res.stderr
    assert hosts.new.config_file.read_bytes() == before


# ---------------------------------------------------------------- what a refusal names


FAKE_TOKEN = "deadbeef" * 8  # the shape of a real token (64 hex digits), made up


def refusal_of(tmp_path: Path, backup_config: dict) -> str:
    with pytest.raises(SystemExit) as refused:
        bridge_move_config.main(merge_files(tmp_path, backup_config))
    assert not (tmp_path / "out.yaml").exists()
    return str(refused.value.code)


@pytest.mark.parametrize("peers, expected", [
    ({"desk": sha("desk"), FAKE_TOKEN: "laptop"}, "entry 1 of auth.peers is not a SHA-256 hex digest"),
    ({f"user:{FAKE_TOKEN}": sha("x")}, "entry 1 of auth.peers has a reserved name"),
    ({FAKE_TOKEN: sha("desk"), "desk": sha("desk")}, "same token"),
    ({"not a name " + FAKE_TOKEN[:20]: sha("desk"), "desk": sha("desk")}, "same token"),
], ids=["written-backwards", "reserved", "token-as-key-twice", "token-in-a-longer-key"])
def test_merge_never_prints_a_key_that_could_be_a_token(tmp_path, peers, expected):
    message = refusal_of(tmp_path, {"auth": {"peers": peers}})
    assert expected in message
    assert not leaks(FAKE_TOKEN, message), message


@pytest.mark.parametrize("auth, holders", [
    ({"peers": {"laptop": sha("one"), "desk": sha("one").upper()}}, ["peer 'laptop'", "peer 'desk'"]),
    ({"peers": {"Host:Alice": sha("one")}, "user_token_sha256": sha("one")}, ["peer 'Host:Alice'", "the user token"]),
    ({"observer_token_sha256": sha("one"), "user_token_sha256": sha("one")},
     ["the observer token", "the user token"]),
    ({"peers": {"laptop": sha("shared-value")}, "token": "shared-value", "allow_shared_token": True},
     ["peer 'laptop'", "the shared token"]),
], ids=["two-peers", "peer-and-user", "two-roles", "shared"])
def test_merge_names_who_holds_the_same_token(tmp_path, auth, holders):
    message = refusal_of(tmp_path, {"auth": auth})
    assert "same token" in message and all(holder in message for holder in holders), message
    assert not leaks(sha("one"), message.lower()) and "shared-value" not in message


# A hand-made secret that passes every shape check: a key, and also a token configured elsewhere
@pytest.mark.parametrize("secret", ["horse-battery-staple", "Host:horse-secret"], ids=["words", "colon"])
@pytest.mark.parametrize("elsewhere", ["peer", "user", "observer", "shared"])
def test_merge_never_prints_a_key_that_is_also_a_configured_token(tmp_path, secret, elsewhere):
    auth = {"peers": {secret: sha("one"), "twin": sha("one")}}  # refused: one token twice, the key a holder
    if elsewhere == "peer":
        auth["peers"]["zdesk"] = sha(secret)  # sorts after the secret in the file
    elif elsewhere == "shared":
        auth["token"] = secret
    else:
        auth[f"{elsewhere}_token_sha256"] = sha(secret).upper()
    message = refusal_of(tmp_path, {"auth": auth})
    assert "entry 1 of auth.peers and peer 'twin'" in message, message
    assert secret not in message


# ---------------------------------------------------------------- a config restore would refuse, said early


def edit_config(box, change) -> None:
    config = box.config()
    change(config)
    box.config_file.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def bad_history(config: dict) -> None:
    config["server"]["history_days"] = 0


@pytest.mark.parametrize("dry", [[], ["--dry-run"]], ids=["apply", "dry-run"])
def test_backup_warns_of_a_config_restore_would_refuse_and_still_succeeds(hosts, tmp_path, dry):
    """A warning, never a refusal: at cutover the old Bridge is already stopped and needs its final backup."""
    edit_config(hosts.old, bad_history)
    before = hosts.old.snapshot()
    res = hosts.old.bridge_move("backup", "--out", str(tmp_path / "bk"), *dry)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "WARNING" in res.stdout and "server.history_days" in res.stdout, res.stdout
    assert hosts.old.snapshot() == before
    assert (tmp_path / "bk" / "manifest.json").is_file() is not bool(dry)


@pytest.mark.parametrize("dry", [[], ["--dry-run"]], ids=["apply", "dry-run"])
def test_backup_of_a_good_config_has_no_warning(hosts, tmp_path, dry):
    res = hosts.old.bridge_move("backup", "--out", str(tmp_path / "bk"), *dry)
    assert res.returncode == 0 and "WARNING" not in res.stdout, res.stdout + res.stderr


def test_backup_without_a_venv_still_succeeds_and_says_it_was_not_checked(hosts, tmp_path):
    res = hosts.old.bridge_move("backup", "--out", str(tmp_path / "bk"),
                                extra_env={"AI_CONNECT_VENV": str(tmp_path / "no-venv")})
    assert res.returncode == 0, res.stdout + res.stderr
    assert "not checked" in res.stdout and (tmp_path / "bk" / "manifest.json").is_file()


def test_restore_dry_run_refuses_what_restore_would_and_changes_nothing(hosts, tmp_path):
    """The new host's own entry is only known there: a backup that is fine on its own can collide with it."""
    own_hash = auth_peers(hosts.new.config())["new-host"]
    edit_config(hosts.old, lambda config: config["auth"]["peers"].update(laptop=own_hash))
    stop(hosts.new)
    backup(hosts.old, tmp_path / "bk")
    before = hosts.new.snapshot()
    res = hosts.new.bridge_move("restore", "--from", str(tmp_path / "bk"), "--dry-run")
    assert res.returncode != 0, res.stdout
    assert "same token" in res.stderr and "peer 'laptop'" in res.stderr and "peer 'new-host'" in res.stderr
    assert own_hash not in res.stdout + res.stderr
    assert hosts.new.snapshot() == before


def test_restore_dry_run_passes_a_backup_restore_would_take(hosts, tmp_path):
    stop(hosts.new)
    backup(hosts.old, tmp_path / "bk")
    before = hosts.new.snapshot()
    res = hosts.new.bridge_move("restore", "--from", str(tmp_path / "bk"), "--dry-run")
    assert res.returncode == 0 and "would:" in res.stdout, res.stdout + res.stderr
    assert hosts.new.snapshot() == before


@pytest.mark.parametrize("cert", [True, False], ids=["backup-has-tls", "nobody-has-tls"])
def test_restore_dry_run_looks_for_the_certificate_restore_would_use(hosts, tmp_path, cert):
    require_tls(hosts.old)
    stop(hosts.new)
    backup(hosts.old, tmp_path / "bk")
    shutil.rmtree(config_dir_of(hosts.new) / "tls", ignore_errors=True)
    if not cert:
        manifest = json.loads((tmp_path / "bk" / "manifest.json").read_text(encoding="utf-8"))
        manifest["files"] = [f for f in manifest["files"] if not f["path"].startswith("tls/")]
        (tmp_path / "bk" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        shutil.rmtree(tmp_path / "bk" / "tls")
    res = hosts.new.bridge_move("restore", "--from", str(tmp_path / "bk"), "--dry-run")
    assert (res.returncode == 0) is cert, res.stdout + res.stderr
    assert cert or "no certificate" in res.stderr
