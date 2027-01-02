"""Join codes: the format, the invite store, and exactly-once redemption (join_codes.py).

Must-block: a second redemption (sequential, concurrent, or after a crash
between marking the code used and adding the peer), an expired code, a code
for another name, a mistyped code. Must-allow: one fresh code, once. Every
file lives under tmp_path; nothing touches ~/.config.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

import fs_replace
import installer
import join_codes as jc
import state_hooks

HOST, PORT = "100.64.0.7", 9999
PLUGIN = Path(__file__).resolve().parents[1]


@pytest.fixture
def bridge_config(tmp_path):
    path = tmp_path / "ai-connect" / "config.yaml"
    path.parent.mkdir()
    config = installer._example()  # pylint: disable=protected-access
    config["auth"]["peers"] = {"existing": jc.sha256_hex("x" * 64)}
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def peers(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))["auth"]["peers"]


# --- the code -----------------------------------------------------------------

def test_code_round_trips_every_field():
    code = jc.JoinCode(host=HOST, port=PORT, fingerprint=bytes(range(32)), secret=b"s" * 16,
                       name="laptop-2", expires=1_900_000_000)
    text = jc.encode(code)
    assert set(text) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567-")
    assert jc.decode(text) == code
    # Case, spaces and line breaks from a chat client do not matter
    assert jc.decode(text.lower().replace("-", " \n")) == code
    assert jc.decode(text).tls and jc.decode(text).fingerprint_hex == bytes(range(32)).hex()


def test_code_without_fingerprint_is_plain_ws():
    code = jc.decode(jc.encode(jc.JoinCode(HOST, PORT, jc.NO_FINGERPRINT, b"s" * 16, "laptop", 1)))
    assert not code.tls and code.fingerprint_hex == ""


@pytest.mark.parametrize("damage", ["flip", "cut", "junk"])
def test_damaged_code_is_refused_by_the_checksum(damage):
    text = jc.encode(jc.JoinCode(HOST, PORT, jc.NO_FINGERPRINT, b"s" * 16, "laptop", 1_900_000_000))
    letters = text.replace("-", "")
    if damage == "flip":
        bad = letters[:20] + ("A" if letters[20] != "A" else "B") + letters[21:]
    elif damage == "cut":
        bad = letters[:-3]
    else:
        bad = letters + "!"
    with pytest.raises(jc.CodeError):
        jc.decode(bad)


def test_unknown_version_is_refused():
    text = jc.encode(jc.JoinCode(HOST, PORT, jc.NO_FINGERPRINT, b"s" * 16, "laptop", 1, version=2))
    with pytest.raises(jc.CodeError, match="version 2"):
        jc.decode(text)


def test_secret_is_128_bits_and_only_its_hash_is_stored(bridge_config):
    text = jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT)
    code = jc.decode(text)
    assert len(code.secret) == 16
    stored = jc.invites_path(bridge_config).read_text(encoding="utf-8")
    assert code.secret.hex() not in stored and text not in stored
    assert jc.sha256_hex(code.secret) in stored


# --- redemption: must-allow ---------------------------------------------------

def test_fresh_code_redeems_once_and_adds_the_peer(bridge_config):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    token = jc.redeem(bridge_config, code.secret, "laptop")
    assert len(token) == 64
    assert peers(bridge_config)["laptop"] == jc.sha256_hex(token)
    assert token not in bridge_config.read_text(encoding="utf-8")


# --- redemption: must-block ---------------------------------------------------

def test_second_redemption_is_refused(bridge_config):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    jc.redeem(bridge_config, code.secret, "laptop")
    with pytest.raises(jc.Refused, match=jc.GENERIC_REFUSAL):
        jc.redeem(bridge_config, code.secret, "laptop")


def test_used_code_stays_spent_after_its_peer_is_revoked(bridge_config):
    """The used mark alone refuses it: with the name free again, a held code must not re-enrol it."""
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    jc.redeem(bridge_config, code.secret, "laptop")
    with jc.auth_lock(bridge_config.parent):
        assert jc.revoke_peer_locked(bridge_config, "laptop")
    with pytest.raises(jc.Refused):
        jc.redeem(bridge_config, code.secret, "laptop")
    assert "laptop" not in peers(bridge_config)


def test_concurrent_double_redemption_exactly_one_wins(bridge_config):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    racers = 8
    barrier = threading.Barrier(racers)
    won, refused, errors = [], [], []

    def race():
        barrier.wait()
        try:
            won.append(jc.redeem(bridge_config, code.secret, "laptop"))
        except jc.Refused:
            refused.append(1)
        except Exception as err:  # pylint: disable=broad-exception-caught
            errors.append(err)

    threads = [threading.Thread(target=race) for _ in range(racers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not errors
    assert len(won) == 1 and len(refused) == racers - 1
    assert peers(bridge_config)["laptop"] == jc.sha256_hex(won[0])


# Each racer is its own process, as the Bridge and an admin's command are: it waits for the go file, then
# runs its steps back to back. argv: role, config path, go file, then the steps
RACER = r"""
import os, sys, time
from pathlib import Path
import installer, join_codes
role, config, go, steps = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:]
while not go.exists():
    time.sleep(0.001)
for step in steps:
    if role == "redeem":
        secret, name = step.split(":")
        join_codes.redeem(config, bytes.fromhex(secret), name)
    else:
        verb, name = step.split(":")
        (installer.revoke_peer if verb == "revoke" else installer.add_peer)(name, config)
"""


def test_legacy_writers_and_redemption_in_parallel_lose_nothing(bridge_config, tmp_path):
    """installer.py revoke-peer / add-peer racing the Bridge's redemptions: every change of both survives.

    Without join_codes.auth_lock in installer.py's writers, one side's read-modify-write lands on a stale
    read and writes a revoked peer back, or drops a peer just redeemed or added.
    """
    rounds = 30
    config = yaml.safe_load(bridge_config.read_text(encoding="utf-8"))
    config["auth"]["peers"].update({f"old-{i}": jc.sha256_hex(f"{i:064d}") for i in range(rounds)})
    jc.write_config(bridge_config, config)
    redeems = []
    for i in range(rounds):
        code = jc.decode(jc.create_invite(bridge_config, f"joined-{i}", 3600, HOST, PORT))
        redeems.append(f"{code.secret.hex()}:joined-{i}")
    legacy = [step for i in range(rounds) for step in (f"revoke:old-{i}", f"add:added-{i}")]
    go = tmp_path / "go"
    env = {**os.environ, "PYTHONPATH": str(PLUGIN) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    # Not `with`: both must be running before the go file appears; communicate() below reaps each
    racers = [subprocess.Popen([sys.executable, "-c", RACER, role, str(bridge_config), str(go), *steps],  # pylint: disable=consider-using-with
                               cwd=str(PLUGIN), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               text=True)
              for role, steps in (("redeem", redeems), ("legacy", legacy))]
    time.sleep(1.0)  # both imported and waiting
    go.write_text("", encoding="utf-8")
    for racer in racers:
        _out, err = racer.communicate(timeout=120)
        assert racer.returncode == 0, err
    final = set(peers(bridge_config))
    assert not {f"old-{i}" for i in range(rounds)} & final, "a revoked peer was written back"
    assert {f"joined-{i}" for i in range(rounds)} <= final, "a redeemed peer was dropped"
    assert {f"added-{i}" for i in range(rounds)} <= final, "an added peer was dropped"
    assert "existing" in final


def test_auth_lock_is_reentrant_in_one_thread_and_exclusive_across_threads(bridge_config):
    entered = threading.Event()
    with jc.auth_lock(bridge_config.parent):
        with jc.auth_lock(bridge_config.parent):  # a locked caller calling a locking writer
            pass

        def other():
            with jc.auth_lock(bridge_config.parent, timeout=5):
                entered.set()

        thread = threading.Thread(target=other)
        thread.start()
        assert not entered.wait(0.3), "another thread got in while this one held the lock"
    thread.join(10)
    assert entered.is_set()


def test_expired_code_is_refused_with_the_same_answer(bridge_config):
    clock = Clock()
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 60, HOST, PORT, clock=clock))
    clock.now += 61
    with pytest.raises(jc.Refused) as err:
        jc.redeem(bridge_config, code.secret, "laptop", clock=clock)
    assert str(err.value) == jc.GENERIC_REFUSAL
    assert "laptop" not in peers(bridge_config)


def test_code_for_another_name_is_refused(bridge_config):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    with pytest.raises(jc.Refused):
        jc.redeem(bridge_config, code.secret, "desktop")
    assert "desktop" not in peers(bridge_config)


def test_unknown_secret_is_refused(bridge_config):
    jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT)
    with pytest.raises(jc.Refused):
        jc.redeem(bridge_config, b"\0" * 16, "laptop")


def test_reuse_after_a_crash_between_mark_and_add_is_refused(bridge_config):
    """The code is marked used before the peer is added: a crash in between burns it, never reopens it."""
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))

    # A process that dies there: no handler runs
    script = ("import os, sys; from pathlib import Path; import join_codes as jc\n"
              "jc.redeem(Path(sys.argv[1]), bytes.fromhex(sys.argv[2]), 'laptop', add_peer=lambda *_: os._exit(7))\n")
    child = subprocess.run([sys.executable, "-c", script, str(bridge_config), code.secret.hex()],
                           env={**os.environ, "PYTHONPATH": str(PLUGIN)}, timeout=60, check=False)
    assert child.returncode == 7
    with pytest.raises(jc.Refused):
        jc.redeem(bridge_config, code.secret, "laptop")
    assert "laptop" not in peers(bridge_config)


def test_leftover_temp_file_from_a_crashed_write_changes_nothing(bridge_config):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    # What a writer killed before os.replace leaves behind
    (bridge_config.parent / ".invites.json-crashed").write_text("{", encoding="utf-8")
    assert jc.redeem(bridge_config, code.secret, "laptop")


def test_broken_invite_store_refuses_rather_than_reads_as_empty(bridge_config):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    jc.invites_path(bridge_config).write_text("{not json", encoding="utf-8")
    with pytest.raises(jc.Refused):
        jc.redeem(bridge_config, code.secret, "laptop")


def test_new_code_for_a_name_ends_the_older_one(bridge_config):
    old = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    new = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    with pytest.raises(jc.Refused):
        jc.redeem(bridge_config, old.secret, "laptop")
    assert jc.redeem(bridge_config, new.secret, "laptop")


def test_invite_for_an_enrolled_name_is_refused(bridge_config):
    with pytest.raises(ValueError, match="already exists"):
        jc.create_invite(bridge_config, "existing", 3600, HOST, PORT)


def test_revoked_name_cannot_be_redeemed_by_its_pending_code(bridge_config):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    with jc.auth_lock(bridge_config.parent):
        assert jc.cancel_invites(bridge_config, "laptop") == 1
    with pytest.raises(jc.Refused):
        jc.redeem(bridge_config, code.secret, "laptop")


def test_old_entries_are_pruned_after_the_keep_window(bridge_config):
    clock = Clock()
    jc.create_invite(bridge_config, "laptop", 60, HOST, PORT, clock=clock)
    clock.now += jc.KEEP_SECONDS + 120
    jc.create_invite(bridge_config, "desktop", 60, HOST, PORT, clock=clock)
    names = [e["name"] for e in json.loads(jc.invites_path(bridge_config).read_text(encoding="utf-8"))["invites"]]
    assert names == ["desktop"]


@pytest.mark.parametrize("text,seconds", [("1h", 3600), ("30m", 1800), ("2d", 172800), ("90", 90)])
def test_expiry_parses(text, seconds):
    assert jc.parse_expiry(text) == seconds


@pytest.mark.parametrize("text", ["8d", "10s", "soon", ""])
def test_expiry_out_of_range_is_refused(text):
    with pytest.raises(ValueError):
        jc.parse_expiry(text)


def test_failure_limiter_blocks_per_address_and_in_total():
    clock = Clock(0.0)
    limiter = jc.FailureLimiter(per_ip=2, total=3, window=60, clock=clock)
    limiter.failed("a")
    assert not limiter.blocked("a")
    limiter.failed("a")
    assert limiter.blocked("a") and not limiter.blocked("b")
    limiter.failed("b")
    assert limiter.blocked("c")  # the total
    clock.now += 61
    assert not limiter.blocked("a")


def test_mask_shows_only_the_last_four():
    assert jc.mask("0123456789abcdef") == "****cdef"
    assert jc.mask("abc") == "****"


# --- a write that fails: retried, and never at the code's cost ----------------

def failing_replace(monkeypatch, target_name, times, winerror=5):
    """os.replace raises for target_name the first `times` times; returns the list of attempts."""
    real, attempts = os.replace, []

    def replace(source, target):
        if Path(target).name == target_name:
            attempts.append(target)
            if len(attempts) <= times:
                err = PermissionError(13, "Access is denied")
                err.winerror = winerror  # set by hand: only Windows fills it, and these run everywhere
                raise err
        real(source, target)

    monkeypatch.setattr(os, "replace", replace)
    return attempts


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_transient_sharing_violation_is_retried(bridge_config, monkeypatch, winerror):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    attempts = failing_replace(monkeypatch, "config.yaml", 3, winerror)
    token = jc.redeem(bridge_config, code.secret, "laptop")
    assert len(attempts) == 4 and peers(bridge_config)["laptop"] == jc.sha256_hex(token)


def test_settings_write_is_retried(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text("{}", encoding="utf-8")
    attempts = failing_replace(monkeypatch, "settings.json", 3)
    assert state_hooks.add(path)
    assert len(attempts) == 4 and state_hooks.present(path)


@pytest.mark.parametrize("winerror", [None, 19])
def test_other_permission_errors_are_not_retried(tmp_path, monkeypatch, winerror):
    target = tmp_path / "state.json"
    target.write_text("old", encoding="utf-8")
    attempts = failing_replace(monkeypatch, "state.json", 99, winerror)
    with pytest.raises(PermissionError):
        jc.atomic_write(target, "new")
    assert len(attempts) == 1 and target.read_text(encoding="utf-8") == "old"


def test_lasting_violation_ends_after_the_bound_and_leaves_the_file(tmp_path, monkeypatch):
    target, source = tmp_path / "state.json", tmp_path / "new"
    target.write_text("old", encoding="utf-8")
    source.write_text("new", encoding="utf-8")
    attempts = failing_replace(monkeypatch, "state.json", 10**9)
    started = time.monotonic()
    with pytest.raises(PermissionError):
        fs_replace.replace(source, target, timeout=0.2)
    assert 0.2 <= time.monotonic() - started < 5 and len(attempts) > 1
    assert target.read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize("name", ["config.yaml", "invites.json"])
def test_redemption_that_cannot_be_written_does_not_burn_the_code(bridge_config, monkeypatch, name):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    with monkeypatch.context() as patch:
        failing_replace(patch, name, 10**9)
        with pytest.raises(PermissionError):
            jc.redeem(bridge_config, code.secret, "laptop")
    assert "laptop" not in peers(bridge_config)
    assert not [p for p in bridge_config.parent.iterdir() if p.name.startswith((".config.yaml-", ".invites.json-"))]
    # The same code still works, once
    assert jc.redeem(bridge_config, code.secret, "laptop")
    with pytest.raises(jc.Refused):
        jc.redeem(bridge_config, code.secret, "laptop")


def test_code_stays_spent_when_it_cannot_be_given_back(bridge_config, monkeypatch):
    """Both writes fail: the safe side is a spent code, and the caller still sees the first error."""
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))

    def fail_and_break(_path, _name):
        def refuse(*_args):
            raise OSError("disk full")
        patch.setattr(os, "replace", refuse)
        raise ValueError("first")

    with monkeypatch.context() as patch, pytest.raises(ValueError, match="first"):
        jc.redeem(bridge_config, code.secret, "laptop", add_peer=fail_and_break)
    with pytest.raises(jc.Refused):
        jc.redeem(bridge_config, code.secret, "laptop")


def test_redemption_gives_up_on_a_held_lock_before_the_handshake_would(bridge_config, monkeypatch):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    monkeypatch.setattr(jc, "JOIN_LOCK_TIMEOUT_SECONDS", 0.2)
    held, release = threading.Event(), threading.Event()

    def hold():
        with jc.auth_lock(bridge_config.parent):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            jc.redeem(bridge_config, code.secret, "laptop")
        assert time.monotonic() - started < 5
    finally:
        release.set()
        holder.join()
    assert jc.redeem(bridge_config, code.secret, "laptop")


def test_redemption_started_too_late_writes_nothing(bridge_config):
    code = jc.decode(jc.create_invite(bridge_config, "laptop", 3600, HOST, PORT))
    with pytest.raises(TimeoutError):
        jc.redeem(bridge_config, code.secret, "laptop", lock_deadline=time.monotonic() - 1)
    assert "laptop" not in peers(bridge_config)
    assert jc.redeem(bridge_config, code.secret, "laptop")


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to replace an open file")
def test_write_succeeds_while_another_handle_is_briefly_open(tmp_path):
    target = tmp_path / "config.yaml"
    target.write_text("old", encoding="utf-8")
    handle = open(target, "rb")  # noqa: SIM115
    closer = threading.Timer(0.2, handle.close)
    closer.start()
    try:
        jc.atomic_write(target, "new")
    finally:
        closer.join()
        handle.close()
    assert target.read_text(encoding="utf-8") == "new"
