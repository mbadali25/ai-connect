"""CLDDEV-323: a config.yaml writer reads, changes and saves under the auth lock, so it cannot undo another writer.

Every writer is run against a throwaway Bridge config while something else changes the same file: a change made
just before the writer takes the lock (it must read after that), a revoke that starts at its first save (it must
still hold the lock then), a change made during its network call, or a lock held by another process.
"""

import contextlib
import errno
import hashlib
import os
import sys
import threading
from pathlib import Path

import pytest
import yaml

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first

import ai_connect_cli as cli  # noqa: E402
import installer  # noqa: E402
import join_codes as jc  # noqa: E402
from test_ops_cli import LiveBridge, code_in  # noqa: E402

sys.path.append(str(Path(__file__).resolve().parents[1] / "deploy"))
import config_tool  # noqa: E402  pylint: disable=wrong-import-position,import-error

PIN = "ab" * 32
VICTIM = "c" * 64
TOKEN = "d" * 64


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def read(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture
def path(tmp_path, monkeypatch):
    """A Bridge's config.yaml in tmp_path, with every default that names the real one pointed at it."""
    config_path = tmp_path / "bridge" / "config.yaml"
    real = installer.CONFIG_PATH
    for value in vars(installer).values():
        defaults = getattr(value, "__defaults__", None)
        if defaults and real in defaults:
            monkeypatch.setattr(value, "__defaults__", tuple(config_path if d == real else d for d in defaults))
    monkeypatch.setattr(installer, "CONFIG_PATH", config_path)
    monkeypatch.setattr(config_tool, "CONFIG_PATH", config_path)
    monkeypatch.setattr(installer, "CLAUDE_SETTINGS", tmp_path / "settings.json")
    monkeypatch.setitem(installer.TOKEN_PATHS, "observer", tmp_path / "observer.token")
    monkeypatch.setitem(installer.TOKEN_PATHS, "user", tmp_path / "user.token")
    monkeypatch.setattr(installer, "_ask", installer._ask)  # config_tool replaces it
    monkeypatch.setenv("AI_CONNECT_PEER_TOKEN", TOKEN)

    # Whatever a writer does, it stays in tmp_path
    def inside(target):
        assert Path(target).resolve().is_relative_to(tmp_path.resolve()), f"a test reached outside tmp_path: {target}"

    write_private, auth_lock = installer._write_private, jc.auth_lock

    def guarded_write(target, text):
        inside(target)
        write_private(target, text)

    def guarded_lock(config_dir, *args, **kwargs):
        inside(config_dir)
        return auth_lock(config_dir, *args, **kwargs)

    monkeypatch.setattr(installer, "_write_private", guarded_write)
    monkeypatch.setattr(jc, "auth_lock", guarded_lock)

    config = installer._example()
    config["server"].update(host="127.0.0.1", port=0)
    config["client"].update(name="box", token="e" * 64, bridge_url="ws://127.0.0.1:9999")
    config["auth"]["peers"] = {"victim": digest(VICTIM), "box": digest("e" * 64)}
    config_path.parent.mkdir()
    jc.write_config(config_path, config)
    return config_path


def tool(*argv):
    """deploy/config_tool.py in this process."""
    saved = sys.argv
    sys.argv = ["config_tool", *argv]
    try:
        return config_tool.main() or 0
    finally:
        sys.argv = saved


def ai(path, *argv):
    return cli.main(["--config", str(path), *argv])


def token_file(path) -> str:
    target = path.parent.parent / "t.token"
    target.write_text(TOKEN + "\n", encoding="utf-8")
    return str(target)


def join_code(path, name="laptop") -> str:
    return jc.create_invite(path, name, 3600, "127.0.0.1", 9999)


def stub_network(monkeypatch, during=lambda: None):
    """No Bridge: redeem_remote and the certificate checks answer at once, after running during()."""
    def redeem(*_args, **_kwargs):
        during()
        return TOKEN

    def pin_check(*_args, **_kwargs):
        during()
        return cli.PIN_MATCHES

    monkeypatch.setattr(cli, "redeem_remote", redeem)
    monkeypatch.setattr(cli, "_pin_check", pin_check)


# name -> (run it, what it must have written)
WRITERS = {
    "deploy-bridge": (lambda p: tool("bridge", "--host", "127.0.0.2", "--port", "9999", "--name", "box"),
                      lambda c: c["server"]["host"] == "127.0.0.2" and c["server"]["port"] == 9999),
    "deploy-client": (lambda p: tool("client", "--name", "desk", "--bridge", "127.0.0.1", "--port", "9999"),
                      lambda c: c["client"]["name"] == "desk" and c["client"]["token"] == TOKEN),
    "join-code": (lambda p: ai(p, "join", join_code(p), "--force"),
                  lambda c: c["client"]["name"] == "laptop" and c["client"]["token"] == TOKEN),
    "join-token-file": (lambda p: ai(p, "join", "--token-file", token_file(p), "--bridge", "127.0.0.1:9999",
                                     "--name", "desk", "--force", "--offline"),
                        lambda c: c["client"]["name"] == "desk" and c["client"]["token"] == TOKEN),
    "pin": (lambda p: ai(p, "pin", PIN), lambda c: c["client"]["bridge_fingerprint"] == PIN),
    "pin-own-bridge": (lambda p: 0 if installer.pin_own_bridge(p) else 1,
                       lambda c: c["client"]["bridge_url"].startswith("wss://") and c["client"]["bridge_fingerprint"]),
}


def run_against(monkeypatch, run, other):
    """run() a writer; at its first save start other() in a second thread (the lock is reentrant within one)."""
    real_save = installer._save_config
    writer = threading.current_thread()
    started, errors = [], []

    def change():
        try:
            other()
        except BaseException as err:  # noqa: BLE001  # raised again in the test's thread
            errors.append(err)

    def save(*args, **kwargs):
        if threading.current_thread() is not writer or started:
            return real_save(*args, **kwargs)
        thread = threading.Thread(target=change)
        started.append(thread)
        thread.start()
        thread.join(0.5)  # unlocked writer: the change lands here, and the save below loses it
        return real_save(*args, **kwargs)

    monkeypatch.setattr(installer, "_save_config", save)
    assert run() == 0
    assert started, "the writer never saved"
    started[0].join(30)
    assert not started[0].is_alive() and not errors, errors


@pytest.mark.parametrize("writer", WRITERS)
def test_a_concurrent_revoke_stays_revoked(path, monkeypatch, writer):
    run, applied = WRITERS[writer]
    stub_network(monkeypatch)
    run_against(monkeypatch, lambda: run(path), lambda: installer.revoke_peer("victim", path))
    config = read(path)
    assert "victim" not in config["auth"]["peers"]
    assert applied(config)


@pytest.mark.parametrize("writer", ["pin", "pin-own-bridge"])
def test_pin_does_not_restore_a_rotated_observer_hash(path, monkeypatch, writer):
    installer.create_token("observer", path)
    old = read(path)["auth"]["observer_token_sha256"]
    stub_network(monkeypatch)
    run_against(monkeypatch, lambda: WRITERS[writer][0](path), lambda: installer.create_token("observer", path))
    new = digest(installer.TOKEN_PATHS["observer"].read_text(encoding="utf-8").strip())
    assert new != old
    assert read(path)["auth"]["observer_token_sha256"] == new


def before_the_lock(monkeypatch, change):
    """change(n) just before each outermost acquisition of the auth lock (n = 1, 2, ...): what another writer did
    after anything the writer under test read without it. Returns the n that fired."""
    auth_lock, fired, changing = jc.auth_lock, [], []

    def hooked(config_dir, *args, **kwargs):
        held = getattr(jc._HELD, "dirs", set())
        if not changing and os.path.realpath(config_dir) not in held:  # changing: change() takes the lock too
            changing.append(True)
            try:
                fired.append(len(fired) + 1)
                change(fired[-1])
            finally:
                changing.clear()
        return auth_lock(config_dir, *args, **kwargs)

    monkeypatch.setattr(jc, "auth_lock", hooked)
    return fired


def edit(path, section, **values):
    """Set keys of one section of config.yaml, as another writer would."""
    config = read(path)
    config[section] = {**(config.get(section) or {}), **values}
    installer._save_config(config, path)


@pytest.mark.parametrize("writer", WRITERS)
def test_each_writer_reads_the_config_under_the_lock(path, monkeypatch, writer):
    run, applied = WRITERS[writer]
    if writer == "join-code":
        code = join_code(path)  # made before the hook: making it takes the lock too
        run = lambda p: ai(p, "join", code, "--force")  # noqa: E731
    stub_network(monkeypatch)

    def meanwhile(n):
        installer._add_peer(f"meanwhile{n}", path)
        if n == 1:
            installer.revoke_peer("victim", path)

    fired = before_the_lock(monkeypatch, meanwhile)
    assert run(path) == 0
    assert fired, "the writer never took the lock"
    config = read(path)
    assert applied(config)
    assert set(config["auth"]["peers"]) == {"box", *(f"meanwhile{n}" for n in fired)}


@pytest.mark.parametrize("command, url", [("client", "wss://127.0.0.1:9999"), ("bridge", "wss://127.0.0.2:9998")])
def test_deploy_keeps_a_pin_set_just_before_the_lock(path, monkeypatch, command, url):
    """client without --fingerprint and bridge without --unpin keep the pin the file holds under the lock."""
    fired = before_the_lock(monkeypatch, lambda _n: edit(path, "client", bridge_url="wss://127.0.0.1:9998",
                                                         bridge_fingerprint=PIN))
    assert WRITERS[f"deploy-{command}"][0](path) == 0
    assert fired
    client = read(path)["client"]
    assert client["bridge_fingerprint"] == PIN
    assert client["bridge_url"] == url


def test_pin_own_bridge_sees_tls_turned_off_just_before_the_lock(path, monkeypatch):
    client = read(path)["client"]

    def tls_off(_n):
        edit(path, "server", tls={**(read(path)["server"].get("tls") or {}), "enabled": False})

    fired = before_the_lock(monkeypatch, tls_off)
    assert installer.pin_own_bridge(path) == ""
    assert fired
    assert read(path)["client"] == client
    assert not (path.parent / "tls").exists()


def require_tls(path):
    with jc.auth_lock(path.parent):
        config = read(path)
        config["server"]["tls"] = {**(config["server"].get("tls") or {}), "required": True}
        installer._save_config(config, path)


def test_tls_required_set_during_the_certificate_check_survives(path, monkeypatch):
    stub_network(monkeypatch, lambda: require_tls(path))
    assert ai(path, "pin", PIN) == 0
    assert read(path)["server"]["tls"]["required"] is True


NETWORK_WRITERS = {
    "join-code": lambda p: ai(p, "join", join_code(p), "--force"),
    "join-token-file": lambda p: ai(p, "join", "--token-file", token_file(p), "--bridge", "127.0.0.1:9999",
                                    "--name", "desk", "--force", "--fingerprint", PIN),
    "pin": lambda p: ai(p, "pin", PIN),
}


@pytest.mark.parametrize("writer", NETWORK_WRITERS)
def test_the_lock_is_free_during_the_network_call_and_a_peer_added_then_survives(path, monkeypatch, writer):
    called = []

    def during():
        # As another process would: its own descriptor on the lock file
        os.close(jc.lock_file(path.parent / jc.LOCK_FILE, 0.2, create=True))
        installer._add_peer("newcomer", path)
        called.append(True)

    stub_network(monkeypatch, during)
    assert NETWORK_WRITERS[writer](path) == 0
    assert called
    assert "newcomer" in read(path)["auth"]["peers"]


@pytest.mark.parametrize("writer", WRITERS)
def test_each_writer_applies_its_change_uncontended(path, monkeypatch, writer):
    run, applied = WRITERS[writer]
    stub_network(monkeypatch)
    assert run(path) == 0
    config = read(path)
    assert applied(config)
    assert set(config["auth"]["peers"]) == {"victim", "box"}


@pytest.mark.parametrize("writer", WRITERS)
def test_a_lock_held_elsewhere_fails_the_writer_and_changes_nothing(path, monkeypatch, writer):
    stub_network(monkeypatch)
    run = WRITERS[writer][0]
    if writer == "join-code":
        code = join_code(path)  # made before the lock is taken
        run = lambda p: ai(p, "join", code, "--force")  # noqa: E731
    asked, auth_lock = [], jc.auth_lock

    def impatient(config_dir, timeout=jc.LOCK_TIMEOUT_SECONDS):
        asked.append(timeout)
        return auth_lock(config_dir, 0.2)

    monkeypatch.setattr(jc, "auth_lock", impatient)
    before = path.read_bytes()
    held = jc.lock_file(path.parent / jc.LOCK_FILE, 1, create=True)
    try:
        try:
            status = run(path)
        except SystemExit as err:
            status = err.code
    finally:
        os.close(held)
    assert status not in (0, None)
    assert path.read_bytes() == before
    if writer == "join-code":
        # The code is used up by then: giving up loses the token, so this one waits longer
        assert max(asked) > jc.LOCK_TIMEOUT_SECONDS


@pytest.mark.parametrize("writer", ["join-code", "join-token-file", "pin"])
def test_a_dry_run_makes_no_lock_file(path, writer):
    code = jc.encode(jc.JoinCode("127.0.0.1", 9999, b"\x01" * 32, b"\x02" * 16, "laptop", 2**31))
    argv = {"join-code": ("join", code, "--force", "--dry-run"),
            "join-token-file": ("join", "--token-file", "unread", "--bridge", "127.0.0.1:9999", "--name", "desk",
                                "--force", "--dry-run"),
            "pin": ("pin", PIN, "--dry-run")}[writer]
    before = path.read_bytes()
    (path.parent / jc.LOCK_FILE).unlink(missing_ok=True)
    assert ai(path, *argv) == 0
    assert not (path.parent / jc.LOCK_FILE).exists()
    assert path.read_bytes() == before


@pytest.mark.parametrize("how", ["join-code", "join-token-file"])
def test_a_first_join_writes_from_the_template(path, tmp_path, monkeypatch, how):
    laptop = tmp_path / "laptop" / "config.yaml"
    stub_network(monkeypatch)
    if how == "join-code":
        assert ai(laptop, "join", join_code(path), "--plain") == 0
    else:
        assert ai(laptop, "join", "--token-file", token_file(path), "--bridge", "127.0.0.1:9999", "--name", "laptop",
                  "--offline", "--plain") == 0
    config = read(laptop)
    assert config["client"]["name"] == "laptop" and config["client"]["token"] == TOKEN
    assert set(config) == set(installer._example())


def test_a_self_join_keeps_the_hash_the_bridge_just_added(path, capsys, tmp_path):
    """The Bridge machine redeems its own code: the peer it adds to this same file must not be saved over."""
    with LiveBridge(path, tmp_path) as bridge:
        assert ai(path, "bridge", "invite", "--name", "box2", "--host", "127.0.0.1", "--port",
                  str(bridge.tls_port)) == 0
        assert ai(path, "join", code_in(capsys.readouterr().out), "--force") == 0
    config = read(path)
    assert config["client"]["name"] == "box2"
    assert config["auth"]["peers"].get("box2") == digest(config["client"]["token"])


@pytest.mark.parametrize("server", [False, True], ids=["client", "server"])
def test_write_config_keeps_a_config_created_during_its_prompts(path, monkeypatch, server):
    meanwhile = path.read_bytes()
    path.unlink()

    def ask(question, default=None):
        path.write_bytes(meanwhile)
        if "Peer name" in question:
            return "other"
        if "peer token" in question:
            return TOKEN
        return default or "127.0.0.1"

    monkeypatch.setattr(installer, "_ask", ask)
    installer.write_config(server, path, plain=not server)
    assert path.read_bytes() == meanwhile


def test_config_server_nests_its_locks_without_a_deadlock(path, monkeypatch):
    path.unlink()
    monkeypatch.setattr(installer, "_ask", lambda question, default=None: "box" if "Peer name" in question
                        else "127.0.0.1")
    with contextlib.redirect_stdout(None):
        installer.write_config(True, path)
    config = read(path)
    assert config["auth"]["peers"]["box"] == digest(config["client"]["token"])
    assert config["client"]["bridge_url"].startswith("wss://")


@pytest.mark.parametrize("writer", ["cli", "installer"])
def test_a_lock_that_cannot_be_taken_is_a_message_not_a_traceback(path, monkeypatch, capsys, writer):
    """CLDDEV-407: auth_lock raises an OSError that is no TimeoutError for a lock nobody holds but that fails."""
    def broken(*args, **kwargs):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(jc, "_lock_fd", broken)
    before = path.read_bytes()
    if writer == "cli":
        assert cli.main(["--config", str(path), "bridge", "revoke", "--name", "victim"]) == cli.EXIT_FAILED
        message = capsys.readouterr().err
    else:
        with pytest.raises(SystemExit) as stop, installer._config_lock(path):
            pass
        message = str(stop.value.code)
    assert "cannot lock" in message and "No locks available" in message and jc.LOCK_FILE in message
    assert "another" not in message
    assert path.read_bytes() == before
