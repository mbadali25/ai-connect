"""bridge-move: carry a Bridge's own state from one host to another.

A companion to deploy.py, not a replacement. It never installs Tailscale, a venv, the
app copy, a firewall rule or the service: that is `deploy bridge` (or install.sh /
install.ps1), run on each host as the plugin README and the migration runbook say.
This script only ever touches what `deploy bridge` does NOT provision fresh: the
message store, the TLS certificate and key, the peer token hashes and the user/
observer token files, and the service's running state (stop, disable, re-enable). It
copies; it never deletes a database, a certificate or a backup. Decommissioning a host
stops and disables its service and nothing else -- removing files afterwards is a
separate, owner-approved step, by hand.

  bridge_move.py backup [--out DIR] [--dry-run]
      Run on the OLD host, while its Bridge may still be running (but see `stop` below --
      the FINAL backup for a cutover should be taken after the service is stopped, so
      the message store is not copied mid-write). Copies config.yaml, the message
      store, tls/, peer tokens, user.token, observer.token and the service definition
      into a new, timestamped directory (restricted to this user only), plus a
      manifest with every file's sha256. Changes nothing else. Safe to run more than
      once (each run makes its own directory; a name collision within the same second
      gets a `-2`, `-3`, ... suffix rather than failing). Also checks config.yaml as restore
      would, with --dry-run too, and prints a WARNING when restore would refuse it. It still
      succeeds: the final backup is taken with the old Bridge already stopped.

  bridge_move.py status
      Run on either host. Read-only: this host's own config facts (no secrets, the
      bridge_url masked the same way `deploy status` shows it), its Bridge version, its
      Tailscale address, and its service state (running / stopped / absent).

  bridge_move.py stop [--yes] [--dry-run]
      Run on either host, to reach a stopped service before a restore, or to take a
      clean backup without a live Bridge mid-write (the old host's FINAL backup at
      cutover uses `decommission`, so a reboot cannot restart it). Stops the service but leaves
      it ENABLED -- a reboot or a logon can start it again. Not a retirement: that is
      `decommission`, below. Needs confirmation (interactive y/N, or --yes for a
      non-interactive session).

  bridge_move.py restore --from DIR [--dry-run] [--yes]
      Run on the NEW host, AFTER `deploy bridge` has set up its own config, venv,
      service and firewall rule there, and after `stop` has left its just-started
      service stopped (restore refuses while the service is running). First verifies
      every file the backup's manifest.json lists is present and matches its recorded
      sha256 -- before touching anything in this host's own config directory, so a
      backup that was only partly copied, or edited afterwards, is refused loudly
      rather than silently leaving this host half-restored. With --dry-run it also merges the two
      config.yaml files without writing anything, and fails where the real restore would refuse.

      Then snapshots whatever this host already holds (never discarded, restricted to
      this user only), copies in the old host's message store, TLS material,
      peer-tokens/, user.token, observer.token and invites.json, and makes the
      BACKUP's auth: block and every server: setting but host and port
      authoritative in this host's own config.yaml -- the backup is the old
      host's real state at the moment of the move, so a peer revoked or a token rotated
      there before the backup stays revoked or rotated here. With
      server.tls.required true in the backup, or this host's own peer pinned
      already, that peer is moved to wss://, pinned to the restored certificate
      (a pin that cannot be honoured, TLS not required, is left and warned about). A local database journal the
      backup lacks is removed. Only this host's own
      server.host, server.port, client.bridge_url, client.name, client.token, and its
      own entry in auth.peers (the one `deploy bridge` just made for this address), are
      kept from what was already here -- every OTHER peer name is the backup's, even one
      this host already has a different hash for (that local value is never this host's
      own data, only what an earlier restore left there; a second restore after a revoke
      or a rotation on the old host must not treat it as a conflict). own-peer.token
      is deliberately NOT restored: it is this host's own identity as a peer, not data
      that belongs to the host being retired.

      The role hashes and history_days a pre-2.3 backup holds under bridge: move to auth: and
      server: (the present key wins), and this host's own bridge: copies of them are removed.
      The merge is refused when either config.yaml cannot be read, its server: is not a mapping
      or its auth: is malformed, when server.tls.required is true and this host cannot be pinned,
      and when the Bridge would refuse the merged result (a bad setting, an auth.peers entry that
      is not `name: digest`, one token held twice). A refusal never prints a token or a hash, nor
      an auth.peers key that could be one.

      If any step after the snapshot fails,
      this host is rolled back to its pre-restore state from the snapshot, and the
      failure says so. Needs confirmation (interactive y/N, or --yes for a
      non-interactive session) because it overwrites this host's config directory,
      even though the old contents are snapshotted first.

  bridge_move.py decommission [--yes] [--dry-run]
      Run on the OLD host at cutover, before the final backup (and on the NEW host
      first, if the cutover is rolled back). Stops and disables the
      service (the scheduled task / systemd unit stays defined, just off, so nothing
      revives it on the next boot or logon). Deletes nothing. Needs confirmation
      (interactive y/N, or --yes for a non-interactive session): this is the step the
      owner must have named.

  bridge_move.py rollback [--yes] [--dry-run]
      Run on the OLD host, if a cutover must be undone before every peer is repointed.
      The exact inverse of decommission: re-enables and (re)starts the service. Needs
      confirmation for the same reason decommission does: it is the step the owner must
      have named, because reviving the old Bridge beside a live new one, even briefly,
      is the two-live-bridges state the runbook tells peers to avoid.

Exit codes: 0 done, 1 a step failed, 2 bad arguments.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shlex
import shutil
import socket
import sys
import time
from pathlib import Path

# Before the imports below: join_codes needs PyYAML, which an old system Python (what the wrappers run)
# often lacks, and it would fail on that instead of saying why
if __name__ == "__main__" and sys.version_info < (3, 11):
    print("bridge_move: Python 3.11 or newer is required", file=sys.stderr)
    sys.exit(1)

# pylint: disable=wrong-import-position
from deploy_core import (APP, CONFIG_DIR, CONFIG_FILE, EXIT_FAILED, EXIT_OK, EXIT_USAGE, VENV, Failure, Run,
                          config_tool, has_terminal, must, out, privileged, run, tailscale_ip, tool, tsadmin,
                          venv_python)

HERE = Path(__file__).resolve().parent
# join_codes.py lives at the plugin root (deploy_core.py already put vpn/ on sys.path for tsadmin; this adds
# the plugin root the same way config_tool.py does, for atomic_write and auth_lock)
sys.path.insert(0, str(HERE.parent))
try:
    import join_codes  # noqa: E402  pylint: disable=wrong-import-position,import-error
except ModuleNotFoundError as err:
    if __name__ != "__main__" or err.name != "yaml":
        raise
    print(f"bridge_move: PyYAML is not installed for {sys.executable}. Run this script with the Bridge venv's "
          f"Python instead: {venv_python() or f'none found in {VENV}, so run `deploy bridge` first'}",
          file=sys.stderr)
    sys.exit(1)

# Kept in sync with deploy.py's own TASK / UNIT (same service, same names install.ps1 / install.sh use).
TASK = "AI-Connect Bridge"
UNIT = "ai-connect"
TARGET = os.environ.get("AI_CONNECT_DEPLOY_OS") or ("windows" if os.name == "nt" else "linux")
SYSTEMD_DIR = Path(os.environ.get("AI_CONNECT_SYSTEMD_DIR") or "/etc/systemd/system")
STOP_WAIT = float(os.environ.get("AI_CONNECT_DEPLOY_STOP_WAIT") or 15)

# What a restore or backup treats as the Bridge's own, address-independent state: not server.host, not
# client.bridge_url (those are `deploy bridge`'s job on the host they belong to), everything else that a
# fresh `deploy bridge` run does NOT create correctly on its own.
DATABASES = ("messages.db", "messages-transport.db")
DB_NAMES = (*DATABASES, *(f"{name}-journal" for name in DATABASES), "messages-transport.gap")
# not messages-transport.lock or messages.db-wal/-shm: transient, recreated by the next start
TOKEN_DIR_NAME = "peer-tokens"
OWN_TOKEN_NAME = "own-peer.token"  # this host's OWN identity as a peer -- never restored from a backup
USER_TOKEN_NAME = "user.token"
OBSERVER_TOKEN_NAME = "observer.token"
INVITES_NAME = "invites.json"
TLS_DIR_NAME = "tls"
# Copied both ways (backup and restore), travels with the auth: hashes it must keep matching
AUTH_FILE_NAMES = (TOKEN_DIR_NAME, USER_TOKEN_NAME, OBSERVER_TOKEN_NAME)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_into(src: Path, dest_dir: Path, manifest: list[dict], *, keep_empty: bool = False) -> None:
    """Copy a file or a whole directory from src into dest_dir, recording each file's relative
    name and sha256 in manifest. Missing src is silently skipped -- not every host has every
    optional file (invites.json, peer-tokens/, an own peer token).

    keep_empty also makes src's own directory and every directory under it, files or not. The
    pre-restore snapshot needs that to roll back; a backup must not have it, since restore
    replaces this host's peer-tokens/ with whatever peer-tokens/ directory a backup holds."""
    if not src.exists():
        return
    if src.is_dir():
        if keep_empty:
            (dest_dir / src.name).mkdir(parents=True, exist_ok=True)
        for child in sorted(src.rglob("*")):
            if keep_empty and child.is_dir():
                (dest_dir / src.name / child.relative_to(src)).mkdir(parents=True, exist_ok=True)
            elif child.is_file():
                rel = Path(src.name) / child.relative_to(src)
                target = dest_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(child, target)
                manifest.append({"path": rel.as_posix(), "sha256": sha256_file(target)})
    else:
        target = dest_dir / src.name
        shutil.copy2(src, target)
        manifest.append({"path": src.name, "sha256": sha256_file(target)})


def _unique_dir(path: Path) -> Path:
    """path, or path-2, path-3, ... -- the first name that does not exist yet. Two backups or
    restores started within the same UTC second would otherwise collide on the timestamp alone."""
    candidate, n = path, 1
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.name}-{n}")
    return candidate


def _verify_manifest(backup_dir: Path) -> dict:
    """Read manifest.json and confirm every file it lists is present under backup_dir and
    matches its recorded sha256, BEFORE cmd_restore touches anything in CONFIG_DIR. Lists every
    problem found, not just the first, and raises rather than let a restore report success
    against a backup that is incomplete or was edited after the fact."""
    manifest_path = backup_dir / "manifest.json"
    try:
        info = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise Failure(f"{manifest_path} could not be read as JSON: {err}", EXIT_USAGE) from err
    files = info.get("files")
    if not isinstance(files, list):
        raise Failure(f"{manifest_path} has no 'files' list: this does not look like a backup "
                      "bridge_move.py made", EXIT_USAGE)
    problems = []
    for entry in files:
        rel = entry.get("path") if isinstance(entry, dict) else None
        want = entry.get("sha256") if isinstance(entry, dict) else None
        if not rel or not want:
            problems.append("a manifest entry is missing its path or sha256")
            continue
        path = backup_dir / rel
        if not path.is_file():
            problems.append(f"{rel}: listed in the manifest but missing from {backup_dir}")
            continue
        got = sha256_file(path)
        if got != want:
            problems.append(f"{rel}: does not match the manifest's sha256 (edited or corrupted "
                            "since the backup was made)")
    if problems:
        raise Failure(f"{backup_dir} does not match its own manifest.json -- refusing to restore from a "
                      "backup that may be incomplete or corrupted:\n  " + "\n  ".join(problems), EXIT_USAGE)
    return info


def _rollback_from_snapshot(snapshot: Path, names: tuple[str, ...], existed: set[str]) -> None:
    """Best-effort: put back whatever cmd_restore's own pre-restore snapshot holds for each name,
    and remove each one that was not there before the restore (`existed`), so a restore that fails
    partway does not leave this host part old, part new. Never raises -- a failure here is
    reported, pointing at the snapshot, never swallowed silently."""
    for name in names:
        src, dest = snapshot / name, CONFIG_DIR / name
        try:
            if name not in existed:
                if dest.is_dir():
                    shutil.rmtree(dest)
                else:
                    dest.unlink(missing_ok=True)
            elif src.is_dir():
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                shutil.copytree(src, dest)
            elif src.is_file():
                shutil.copy2(src, dest)
        except OSError:
            out(f"  WARNING: could not roll {name} back from the snapshot; restore it from {snapshot} by hand")


def bridge_version() -> str | None:
    try:
        data = json.loads((APP / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        return data.get("version")
    except (OSError, ValueError):
        return None


def tailscale_ip_or_unknown() -> str:
    try:
        return tailscale_ip()
    except (Failure, tsadmin.Failure):
        return "unknown (not on the tailnet, or `tailscale` not on PATH)"


# ---------------------------------------------------------------- service state (schtasks / systemctl)


def service_state() -> str:
    """'running', 'stopped' or 'absent'. Mirrors deploy.py's service_state/task_info, duplicated (not
    imported) so this script never pulls in deploy.py's provisioning code, only the service's state."""
    if TARGET == "linux":
        if not (SYSTEMD_DIR / f"{UNIT}.service").is_file():
            return "absent"
        res = run([tool("systemctl"), "is-active", UNIT], timeout=30)
        return "running" if res.stdout.strip() == "active" else "stopped"
    res = run([tool("powershell"), "-NoProfile", "-NonInteractive", "-Command",
              f"$ErrorActionPreference='Stop'; $t = Get-ScheduledTask | "
              f"Where-Object {{ $_.TaskName -eq '{TASK}' }} | Select-Object -First 1; "
              "if ($null -eq $t) { 'absent' } else { [int]$t.State }"], timeout=60)
    word = (res.stdout.strip().splitlines() or [""])[0]
    if res.returncode != 0 or not (word == "absent" or word.isdigit()):
        raise Failure(f"could not read the state of scheduled task '{TASK}' (powershell exit {res.returncode})")
    return "absent" if word == "absent" else "running" if word == "4" else "stopped"


def _stop_windows_task() -> None:
    must(run([tool("schtasks"), "/End", "/TN", TASK]), "schtasks /End")
    deadline = time.monotonic() + STOP_WAIT
    while service_state() == "running":
        if time.monotonic() >= deadline:
            raise Failure(f"scheduled task '{TASK}' is still running after schtasks /End")
        time.sleep(0.5)


def stop_service(r: Run) -> None:
    state = service_state()
    if state != "running":
        r.already(f"{'systemd unit' if TARGET == 'linux' else 'scheduled task'} not running ({state})")
        return
    if TARGET == "linux":
        r.change(f"systemctl stop {UNIT}", lambda: must(run(privileged("systemctl") + ["stop", UNIT]),
                                                         "systemctl stop"))
    else:
        r.change(f"schtasks /End /TN \"{TASK}\"", _stop_windows_task)


def disable_service(r: Run) -> None:
    if service_state() == "absent":
        r.already("no Bridge service installed here")
        return
    if TARGET == "linux":
        r.change(f"systemctl disable {UNIT} (unit definition kept)",
                 lambda: must(run(privileged("systemctl") + ["disable", UNIT]), "systemctl disable"))
    else:
        r.change(f"schtasks /Change /TN \"{TASK}\" /Disable (task definition kept)",
                 lambda: must(run([tool("schtasks"), "/Change", "/TN", TASK, "/Disable"]), "schtasks /Change"))


def enable_and_start_service(r: Run) -> None:
    if service_state() == "absent":
        raise Failure(f"no {'systemd unit' if TARGET == 'linux' else 'scheduled task'} here to re-enable: "
                      "run `deploy bridge` first")
    if TARGET == "linux":
        r.change(f"systemctl enable --now {UNIT}",
                 lambda: must(run(privileged("systemctl") + ["enable", "--now", UNIT]), "systemctl enable --now"))
    else:
        r.change(f"schtasks /Change /TN \"{TASK}\" /Enable, then /Run",
                 lambda: (must(run([tool("schtasks"), "/Change", "/TN", TASK, "/Enable"]), "schtasks /Change"),
                         must(run([tool("schtasks"), "/Run", "/TN", TASK]), "schtasks /Run")))


# ---------------------------------------------------------------- confirmation (the two invocation modes)


def confirm(args, step: str, *, flag_name: str) -> None:
    """A human at a terminal is asked y/N; a non-interactive run (a Claude session acting on a named
    owner approval) must pass --yes instead -- refused otherwise, with the exact flag to name."""
    if args.dry_run or getattr(args, "yes", False):
        return
    if has_terminal():
        reply = input(f"{step} -- really do this now? [y/N] ").strip().lower()
        if reply in ("y", "yes"):
            return
        raise Failure(f"{step}: not confirmed")
    raise Failure(f"{step} needs confirmation. In a non-interactive session this runs only when the owner has "
                  f"named this exact step: pass --{flag_name} once that approval is in hand, or --dry-run to "
                  "preview with no prompt and no change", EXIT_USAGE)


# ---------------------------------------------------------------- would restore refuse this config?

CHECK_SECONDS = 60  # for one bridge_move_config.py run


def config_check(backup: Path, tls_dir: Path, local: Path | None = None,
                 failed: list[str] | None = None) -> tuple[bool, str | None]:
    """(checked, why restore would refuse or None), from `bridge_move_config.py check`, which writes nothing.
    Not checked (no venv, or the check itself failed) is never a refusal. Only the check's own one-line
    refusal is passed on: anything else it prints could quote config.yaml. failed, when given, gets what
    happened to a check that ran and gave no answer."""
    python = venv_python()
    if python is None:
        return False, None
    argv = [str(python), "-B", str(HERE / "bridge_move_config.py"), "check", "--backup", str(backup),
            "--tls-dir", str(tls_dir)]
    if local is not None:
        argv += ["--local", str(local)]
    try:
        res = run(argv, timeout=CHECK_SECONDS)
    except OSError as err:
        if failed is not None:
            failed.append(f"could not be started ({err.strerror or type(err).__name__})")
        return False, None
    if res.returncode == 0:
        return True, None
    why = _own_refusal(res.stderr)
    if why is None and failed is not None:
        failed.append(_child_failure(res))
    return (why is not None), why


def _child_failure(res) -> str:
    """How a bridge_move_config.py run without a refusal of its own ended, in words of ours only."""
    if res.returncode == 124:  # deploy_core.run's code for a child it stopped
        return f"timed out after {CHECK_SECONDS} s"
    return f"failed (exit {res.returncode}); its output is not shown, as it could quote config.yaml"


def _own_refusal(stderr: str) -> str | None:
    """bridge_move_config.py's own one-line refusal, None for any other output, which could quote config.yaml."""
    last = (stderr.strip().splitlines() or [""])[-1]
    prefix = "bridge_move_config: "
    return last.removeprefix(prefix) if last.startswith(prefix) else None


def warn_if_restore_would_refuse(config: Path, tls_dir: Path) -> None:
    """A warning only: the final backup is taken with the old Bridge already stopped, so it must not fail."""
    failed: list[str] = []
    checked, why = config_check(config, tls_dir, failed=failed)
    if why:
        out(f"  WARNING: restore would refuse this config.yaml: {why}")
        out(f"  The backup is not held up by this. Fix {CONFIG_FILE} and take it again before restoring.")
    elif not checked:
        reason = f": the check {failed[0]}" if failed else " (no venv here)"
        out(f"  note: config.yaml was not checked for what restore would refuse{reason}")


def shell_word(value: str) -> str:
    """value as one literal word for this host's shell (PowerShell on Windows, sh elsewhere): a `$` in a path
    is not expanded. PowerShell also ends a single-quoted string at the typographic single quotes."""
    if TARGET != "windows":
        return shlex.quote(value)
    return "'" + "".join(c * 2 if c in "'\u2018\u2019\u201a\u201b" else c for c in value) + "'"


def by_hand_check(backup: Path, tls_dir: Path, local: Path) -> str:
    """The config_check command, to paste. PowerShell needs `&` to run a quoted program."""
    argv = [str(venv_python()), "-B", str(HERE / "bridge_move_config.py"), "check", "--backup", str(backup),
            "--tls-dir", str(tls_dir), "--local", str(local)]
    words = [word if word in ("-B", "check", "--backup", "--tls-dir", "--local") else shell_word(word)
             for word in argv]
    return ("& " if TARGET == "windows" else "") + " ".join(words)


# ---------------------------------------------------------------- commands


def cmd_backup(args) -> int:
    out(f"=== bridge-move: backup{' (dry run)' if args.dry_run else ''} ===")
    if not CONFIG_FILE.exists():
        raise Failure(f"{CONFIG_FILE} does not exist: this does not look like a Bridge host "
                      "(run this on the host being moved FROM)")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = args.out or _unique_dir(CONFIG_DIR.parent / f"ai-connect-bridge-backup-{stamp}")
    out(f"  destination: {dest}")
    if args.dry_run:
        out("  would: copy config.yaml, the message store, tls/, peer tokens, user.token and observer.token "
            "there, restricted to this user only, and write a manifest.json. Nothing is deleted or stopped.")
        warn_if_restore_would_refuse(CONFIG_FILE, CONFIG_DIR)
        return EXIT_OK
    if dest.exists():
        raise Failure(f"{dest} already exists")
    tsadmin.private_dir(dest)  # 0700 / this-user-only ACL: this directory holds the TLS key and raw tokens
    manifest: list[dict] = []
    _copy_into(CONFIG_FILE, dest, manifest)
    for name in DB_NAMES:
        _copy_into(CONFIG_DIR / name, dest, manifest)
    _copy_into(CONFIG_DIR / TLS_DIR_NAME, dest, manifest)
    for name in AUTH_FILE_NAMES:
        _copy_into(CONFIG_DIR / name, dest, manifest)
    _copy_into(CONFIG_DIR / OWN_TOKEN_NAME, dest, manifest)
    _copy_into(CONFIG_DIR / INVITES_NAME, dest, manifest)
    service_note = None
    if TARGET == "windows":
        res = run([tool("schtasks"), "/Query", "/TN", TASK, "/XML"], timeout=30)
        if res.returncode == 0 and res.stdout.strip():
            (dest / "task-backup.xml").write_text(res.stdout, encoding="utf-16")
            manifest.append({"path": "task-backup.xml", "sha256": sha256_file(dest / "task-backup.xml")})
        else:
            service_note = f"could not export scheduled task '{TASK}' (schtasks exit {res.returncode})"
    else:
        unit = SYSTEMD_DIR / f"{UNIT}.service"
        if unit.is_file():
            _copy_into(unit, dest, manifest)
        else:
            service_note = f"no unit file at {unit}"
    info = {
        "made_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "source_host": socket.gethostname(),
        "source_tailscale_ip": tailscale_ip_or_unknown(),
        "bridge_version": bridge_version(),
        "service_target": TARGET,
        "service_note": service_note,
        "files": manifest,
        "note": "server.host and client.bridge_url are NOT carried by this backup on purpose: the new host "
                "gets its own address from `deploy bridge` there. auth: (peer hashes, user and observer "
                "token hashes), every server: setting but host and port, the message store, the "
                "TLS certificate/key, peer-tokens/, user.token and observer.token all move and become "
                "authoritative on restore. own-peer.token is backed up here for the record but is NOT "
                "restored onto the new host automatically -- it is this host's own identity as a peer, not "
                "data that belongs to whichever host serves the Bridge. Before treating this as the FINAL "
                "backup for cutover, run `bridge_move.py decommission --yes` first (so messages.db is not "
                "copied mid-write and a reboot cannot restart the old Bridge) and check `ai-connect bridge tls status` for any observation window in progress.",
    }
    (dest / "manifest.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    out(f"  done: {len(manifest)} files backed up to {dest}")
    if service_note:
        out(f"  WARNING: {service_note}")
    warn_if_restore_would_refuse(dest / CONFIG_FILE.name, dest)
    return EXIT_OK


def cmd_status(_args) -> int:  # argparse callback signature; unused -- same `_args` convention as
    # cmd_inspect/cmd_verify in config_tool.py and cmd_list in deploy.py
    out("=== bridge-move: status ===")
    out(f"  host: {socket.gethostname()}")
    out(f"  bridge version: {bridge_version() or 'unknown'}")
    out(f"  Tailscale IPv4: {tailscale_ip_or_unknown()}")
    try:
        out(f"  service: {service_state()}")
    except (Failure, tsadmin.Failure) as err:
        out(f"  service: unknown ({err})")
    if not CONFIG_FILE.exists():
        out(f"  {CONFIG_FILE}: does not exist (not a Bridge host, or not provisioned yet)")
        return EXIT_OK
    if venv_python() is None:
        out("  no venv here yet: run `deploy bridge` (or `deploy peer`) first to read config.yaml's facts")
        return EXIT_OK
    try:
        facts = config_tool("inspect")
    except Failure as err:
        out(f"  {CONFIG_FILE}: {err}")
        return EXIT_OK
    for key in ("exists", "host", "port", "name", "tls_port"):
        if key in facts:
            out(f"  {key}: {facts[key]}")
    if facts.get("bridge_url_shown"):  # masked the same way deploy.py's own status shows it (0.2.48):
        out(f"  bridge_url: {facts['bridge_url_shown']}")  # a bridge_url can carry a password or a token
    peers = facts.get("peers") or []
    out(f"  enrolled peers: {len(peers)}")
    out("  next: `ai-connect bridge tls status` for the plain/TLS transport record per peer, and `deploy status` "
        "for the full picture deploy.py already prints")
    return EXIT_OK


def cmd_stop(args) -> int:
    out(f"=== bridge-move: stop{' (dry run)' if args.dry_run else ''} ===")
    confirm(args, f"stop the Bridge service on {socket.gethostname()} (its scheduled task / systemd unit "
            "definition stays enabled -- a boot or logon can start it again; this is a pause for a clean "
            "final backup or a restore, not a retirement -- use `decommission` for that)", flag_name="yes")
    if args.dry_run:
        out(f"  would: stop the {'scheduled task' if TARGET == 'windows' else 'systemd unit'}; it stays "
            "enabled, and nothing is deleted")
        return EXIT_OK
    r = Run(args.dry_run, total=1)
    r.step("Stop the Bridge service (left enabled)")
    stop_service(r)
    out("")
    out("  The service is stopped but still enabled: a reboot or logon can start it again. On the old host of a "
        "cutover run `decommission` instead (that also disables it); `rollback` starts it again right away.")
    return EXIT_OK


def cmd_restore(args) -> int:
    out(f"=== bridge-move: restore{' (dry run)' if args.dry_run else ''} ===")
    backup_dir = args.from_dir
    if not (backup_dir / "manifest.json").is_file():
        raise Failure(f"{backup_dir} does not look like a bridge_move.py backup (no manifest.json)", EXIT_USAGE)
    _verify_manifest(backup_dir)  # every listed file present and sha256-correct, before anything is touched
    if not CONFIG_FILE.exists():
        raise Failure(f"{CONFIG_FILE} does not exist: run `deploy bridge --name <this host>` here first, "
                      "so this host has its own address, token and service before anything is restored "
                      "into it", EXIT_USAGE)
    state = service_state()
    if state == "running":
        raise Failure("the Bridge service is running on this host: run `bridge_move.py stop --yes` first "
                      "(its own `deploy bridge` run started it, pointed at the wrong data) -- restoring "
                      "into a config directory a live Bridge has open risks a half-written message store",
                      EXIT_USAGE)
    confirm(args, f"restore {backup_dir} into {CONFIG_DIR} (this host's current config directory is "
            "snapshotted first, nothing in it is deleted)", flag_name="yes")
    if args.dry_run:
        out(f"  would: snapshot {CONFIG_DIR} to a pre-restore-<timestamp> directory beside it (restricted to "
            "this user only), copy in the message store, tls/, peer-tokens/, user.token, observer.token and "
            "invites.json from the backup, and make the backup's auth: block and every server: setting but "
            "the address authoritative in this host's config.yaml -- only its own server.host / server.port / "
            "client.bridge_url / client.name / client.token, and its own auth.peers entry, stay this host's "
            "own (except that when it is pinned here, or the backup has server.tls.required, client.bridge_url moves to "
            "a pinned wss://). own-peer.token is NOT restored -- it is this host's own identity, not data that "
            "travels with the move.")
        tls_dir = backup_dir if (backup_dir / TLS_DIR_NAME).is_dir() else CONFIG_DIR
        failed: list[str] = []
        checked, why = config_check(backup_dir / CONFIG_FILE.name, tls_dir, CONFIG_FILE, failed)
        if why:
            raise Failure(f"restore would refuse: {why}. Nothing was changed.")
        if not checked:  # exit 0 here would read as "restore would take this"
            if failed:  # there is a venv, so `deploy bridge` is not what is missing
                raise Failure(f"the merged config.yaml was NOT checked: the check {failed[0]}. So this dry run "
                              "cannot say restore would take it. Try again; if it fails again, run the check "
                              f"yourself to see why: {by_hand_check(backup_dir / CONFIG_FILE.name, tls_dir, CONFIG_FILE)}"
                              " (its output can quote config.yaml: do not share it). Nothing was changed.")
            raise Failure("the merged config.yaml was NOT checked (no venv here), so this dry run cannot say "
                          "restore would take it. Run `deploy bridge --name <this host>` here and try again. "
                          "Nothing was changed.")
        out("  checked: the merged config.yaml is one the Bridge would take.")
        return EXIT_OK
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snapshot = _unique_dir(CONFIG_DIR.parent / f"pre-restore-backup-{stamp}")
    if snapshot.exists():
        raise Failure(f"{snapshot} already exists")
    tsadmin.private_dir(snapshot)  # this snapshot also holds the TLS key and raw tokens
    snap_manifest: list[dict] = []
    rollback_names = (CONFIG_FILE.name, *DB_NAMES, TLS_DIR_NAME, *AUTH_FILE_NAMES, INVITES_NAME)
    existed = {name for name in rollback_names if (CONFIG_DIR / name).exists()}
    for name in (*rollback_names, OWN_TOKEN_NAME):
        _copy_into(CONFIG_DIR / name, snapshot, snap_manifest, keep_empty=True)
    out(f"  this host's own, pre-restore state is snapshotted at {snapshot} ({len(snap_manifest)} files)")
    try:
        for name in DB_NAMES:
            src = backup_dir / name
            if src.exists():
                shutil.copy2(src, CONFIG_DIR / name)
        # A local journal beside a database that was just replaced belongs to the old file: SQLite
        # would replay it into the new one. The snapshot above keeps a copy
        for name in DATABASES:
            if (backup_dir / name).exists() and not (backup_dir / f"{name}-journal").exists():
                (CONFIG_DIR / f"{name}-journal").unlink(missing_ok=True)
        if (backup_dir / TLS_DIR_NAME).is_dir():
            dest = CONFIG_DIR / TLS_DIR_NAME
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(backup_dir / TLS_DIR_NAME, dest)
        if (backup_dir / TOKEN_DIR_NAME).is_dir():
            dest = CONFIG_DIR / TOKEN_DIR_NAME
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(backup_dir / TOKEN_DIR_NAME, dest)
        for name in (USER_TOKEN_NAME, OBSERVER_TOKEN_NAME, INVITES_NAME):
            src = backup_dir / name
            if src.exists():
                shutil.copy2(src, CONFIG_DIR / name)
    except OSError as err:
        _rollback_from_snapshot(snapshot, rollback_names, existed)
        raise Failure(f"restore failed while copying in the backup ({err}); rolled this host's config "
                      f"directory back to its pre-restore state from {snapshot} -- verify with "
                      "`bridge_move.py status` before relying on this host again", EXIT_FAILED) from err
    out("  copied in: message store, tls/, peer-tokens/, user.token, observer.token, invites.json (whichever "
        "of these the backup held). own-peer.token was NOT copied -- it is this host's own identity, not the "
        "old host's.")
    python = venv_python()
    if python is None:
        _rollback_from_snapshot(snapshot, rollback_names, existed)
        raise Failure("no venv here (deploy bridge should have made one): the merge needs PyYAML in it; "
                      "rolled this host's config directory back to its pre-restore state")
    merged = CONFIG_FILE.with_name("config.yaml.restoring")
    with join_codes.auth_lock(CONFIG_DIR):
        res = run([str(python), str(HERE / "bridge_move_config.py"), "merge-auth", "--backup",
                  str(backup_dir / "config.yaml"), "--local", str(CONFIG_FILE), "--out", str(merged)], timeout=CHECK_SECONDS)
        if res.returncode != 0:
            _rollback_from_snapshot(snapshot, rollback_names, existed)
            reason = _own_refusal(res.stderr) or f"bridge_move_config.py merge-auth {_child_failure(res)}"
            raise Failure(f"{reason}; rolled this host's config directory back to its pre-restore state "
                         f"from {snapshot}")
        try:
            merged.replace(CONFIG_FILE)
        except OSError as err:
            merged.unlink(missing_ok=True)  # it did not exist before, and holds the client token
            _rollback_from_snapshot(snapshot, rollback_names, existed)
            raise Failure(f"could not put the merged config.yaml in place ({err}); rolled this host's "
                          f"config directory back to its pre-restore state from {snapshot}", EXIT_FAILED) from err
    try:
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        out(f"  merged auth: {payload.get('peers_from_backup', '?')} peer(s) from the backup kept (the "
            f"backup is authoritative), {payload.get('peers_kept_local', '?')} of this host's own entries "
            "kept (its own client.name peer, never the backup's). Every server: setting is now the backup's "
            "too -- only server.host and server.port stayed this host's own.")
        if payload.get("client_pinned"):
            why = ("server.tls.required is true, so this Bridge has no ws:// listener"
                   if payload.get("tls_required") else "this host's own peer was pinned already")
            out(f"  {why}: it now uses wss://, pinned to the restored certificate.")
        if payload.get("client_pin_stale"):
            out("  WARNING: this host's own peer keeps its certificate pin, which the restored Bridge cannot "
                "honour (TLS off, or no usable certificate): it will fail closed until `ai-connect unpin` "
                "(plain ws://) or `ai-connect pin <fingerprint>`.")
    except (ValueError, IndexError):
        pass
    out("")
    out("  Next: run `deploy bridge --name <this host>` again (same arguments as before) so the service picks "
        "up the merged config.yaml, then verify with `bridge_move.py status` and `ai-connect bridge tls status`.")
    return EXIT_OK


def cmd_decommission(args) -> int:
    out(f"=== bridge-move: decommission{' (dry run)' if args.dry_run else ''} ===")
    confirm(args, f"stop and disable the Bridge service on {socket.gethostname()} (its scheduled task / "
            "systemd unit is kept, just off; nothing is deleted)", flag_name="yes")
    r = Run(args.dry_run, total=2)
    if args.dry_run:
        out(f"  would: stop and disable the {'scheduled task' if TARGET == 'windows' else 'systemd unit'}; "
            "nothing is deleted")
        return EXIT_OK
    r.step("Stop the Bridge service")
    stop_service(r)
    r.step("Disable the Bridge service (definition kept)")
    disable_service(r)
    out("")
    out("  The service definition, config.yaml, the message store and tls/ are all still here. Keep this "
        "host's own backup (bridge_move.py backup) for the retention window the runbook names; deleting it "
        "is a separate, owner-approved step.")
    return EXIT_OK


def cmd_rollback(args) -> int:
    out(f"=== bridge-move: rollback{' (dry run)' if args.dry_run else ''} ===")
    confirm(args, f"re-enable and start the Bridge service on {socket.gethostname()} again", flag_name="yes")
    if args.dry_run:
        out("  would: re-enable and start the scheduled task / systemd unit here")
        return EXIT_OK
    r = Run(args.dry_run, total=1)
    r.step("Re-enable and start the Bridge service")
    enable_and_start_service(r)
    out("")
    out("  This host's Bridge is running again. If the new host's Bridge is also still running, stop that "
        "one now -- two live Bridges with peers split between them is the state this rollback exists to end.")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bridge_move.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("backup", help="copy this host's Bridge state to a new, timestamped directory")
    b.add_argument("--out", type=Path, default=None, help="destination (default: a timestamped directory "
                   "beside ~/.config/ai-connect)")
    b.set_defaults(func=cmd_backup)

    s = sub.add_parser("status", help="this host's config facts, Tailscale address and service state")
    s.set_defaults(func=cmd_status)

    st = sub.add_parser("stop", help="stop this host's Bridge service for a clean backup or a restore "
                        "(left enabled -- not a decommission)")
    st.set_defaults(func=cmd_stop)

    rs = sub.add_parser("restore", help="bring a backup's auth, message store and TLS material onto this host")
    rs.add_argument("--from", dest="from_dir", required=True, type=Path, help="a directory bridge_move.py backup made")
    rs.set_defaults(func=cmd_restore)

    d = sub.add_parser("decommission", help="stop and disable this host's Bridge service (nothing deleted)")
    d.set_defaults(func=cmd_decommission)

    rb = sub.add_parser("rollback", help="re-enable and start this host's Bridge service again")
    rb.set_defaults(func=cmd_rollback)

    for cmd in (b, rs, d, rb, st):
        cmd.add_argument("--dry-run", action="store_true", help="print what would change, change nothing")
    for cmd in (rs, d, rb, st):
        cmd.add_argument("--yes", action="store_true",
                         help="confirm a destructive step non-interactively -- pass this only once the owner "
                              "has named this exact step; without it and without a terminal, this refuses")
    return p


def main(argv: list[str] | None = None) -> int:
    if TARGET not in ("linux", "windows"):
        print(f"bridge_move: AI_CONNECT_DEPLOY_OS must be linux or windows, not {TARGET}", file=sys.stderr)
        return EXIT_USAGE
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Failure as err:
        print(f"bridge_move {args.cmd}: {err}", file=sys.stderr, flush=True)
        return err.code
    except Exception as err:  # pylint: disable=broad-exception-caught  # never a bare traceback over a config path
        print(f"bridge_move {args.cmd}: unexpected {type(err).__name__}: {err}", file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
