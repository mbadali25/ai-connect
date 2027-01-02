"""bridge_move's one YAML-aware step: merge the old Bridge's state into the new host's
config.yaml. Run with the venv's Python (PyYAML), same as config_tool.py.

  bridge_move_config.py merge-auth --backup FILE --local FILE --out FILE
  bridge_move_config.py check --backup FILE [--local FILE] [--tls-dir DIR]

`check` runs the same merge and refusals and writes nothing. Without --local the backup stands in for
this host too, which is all `bridge_move.py backup` can know. --tls-dir is the directory whose tls/
restore would end up with (default: beside --local).

The BACKUP is authoritative: it is the old host's real state at the moment of the move, and
that is what every peer, user and observer token must still match after the cutover. `auth:`
(peer hashes, user and observer token hashes, `allow_shared_token` and the like) and every
`server:` setting but `host` and `port` (which stay this host's own) come from the backup. So do the
role hashes and history_days a pre-2.3 backup still holds under `bridge:` (the Bridge reads them
there): they are written under `auth:` and `server:`, and this host's own `bridge:` copies of them
are removed. A backup whose `server:` is not a mapping is refused, and so is a merged result that
the Bridge would refuse (config_loader.config_refusal): --out is then not written.
`client:` is never read from --backup: this host's own address, name and token (written by
`deploy bridge` on this machine) are left as they are, with one change. When the merged
`server.tls.required` is true (no ws:// listener), or this host's peer is pinned already
(restore replaced tls/, so its old pin would fail closed), client.bridge_url becomes wss://
pinned (client.bridge_fingerprint) to the certificate in the tls/ beside --local, which the
caller has already restored. A pinned peer that cannot be re-pinned, on a Bridge that does not
require TLS, keeps its pin and is reported as stale: a restore never downgrades it to ws://.

The one exception: `auth.peers` keeps this host's own entry (the name matching the local
file's `client.name`) from the LOCAL file, not the backup's, since that entry is what `deploy
bridge` just made for this host's own address -- it is not the stale entry for the host being
retired. Every OTHER name is the backup's, full stop, even where the local file already has a
DIFFERENT hash for it: that local value is never this host's own data, it is only what an
earlier restore from an older backup put there (or, failing that, an unrelated local
enrolment that a host move overrides along with everything else `auth:` holds) -- treating it
as a "collision" to refuse would make a second restore (a revoke, then a backup, then a
restore repeated once the first has already landed) refuse forever on exactly the peer that
was revoked or rotated, which is the one case backup-authoritative restore exists to get
right. Nothing here is a silent guess: the rule is fixed and one-directional, stated here and
in the restore output's own peer counts, not a coin flip between two sources that both claim
to be current.

Prints one JSON object on its last stdout line: {"peers_from_backup": N, "peers_kept_local": N,
"client_pinned": true|false, "client_pin_stale": true|false, "tls_required": true|false,
"wrote": "<out>"}. Changes nothing but --out. Never prints a token or a hash, nor an auth.peers key
that could be a token.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import NoReturn

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bridge_tls  # noqa: E402  pylint: disable=wrong-import-position,import-error
import installer  # noqa: E402  pylint: disable=wrong-import-position,import-error
import join_codes  # noqa: E402  pylint: disable=wrong-import-position,import-error
from config_loader import auth_settings, config_refusal, read_yaml, server_settings  # noqa: E402  pylint: disable=wrong-import-position,import-error

# server: keys that are this host's own, never taken from the backup (deploy bridge just wrote them here)
ADDRESS_KEYS = ("host", "port")
# keys a pre-2.3 config holds under bridge:, which the Bridge still reads there, and the section each is in now
LEGACY_KEYS = {"user_token_sha256": "auth", "observer_token_sha256": "auth", "history_days": "server"}


def _refuse(why: str) -> NoReturn:
    """Exit with why, chaining nothing: the exception being handled may quote the file."""
    raise SystemExit(f"bridge_move_config: {why}") from None


def _yaml_error_location(err: yaml.YAMLError) -> str:
    """'(line N, column M)' or '' -- never the message itself: PyYAML's str(err) can echo the
    raw line it choked on (a scanner/parser error quotes a snippet of the file), which can be a
    token or a secret written where YAML did not expect it."""
    mark = getattr(err, "problem_mark", None) or getattr(err, "context_mark", None)
    return f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""


def _load(path: Path) -> dict:
    try:
        data = read_yaml(path.read_text(encoding="utf-8-sig")) or {}
    except OSError as err:
        _refuse(f"cannot read {path}: {err.strerror or err}")
    except yaml.YAMLError as err:
        _refuse(f"{path} is not valid YAML{_yaml_error_location(err)} -- not showing PyYAML's own message "
                "here, which can echo the raw line including a token or secret")
    except ValueError:  # a wrong !! tag (read_yaml), or a file that is not UTF-8
        _refuse(f"{path} holds a value that cannot be read; check any !! tag, date or number, and that the "
                "file is UTF-8")
    if not isinstance(data, dict):
        _refuse(f"{path} is not a mapping at the top level")
    # Read as empty by the merge, every setting under it would be dropped without a word
    if not isinstance(data.get("server"), (dict, type(None))):
        _refuse(f"{path}: server: is not a mapping")
    # Before anything is merged: an auth: the Bridge refuses would be read here as empty, and the peer,
    # user and observer hashes beside it dropped without a word
    try:
        auth_settings(data)
    except (AttributeError, TypeError):
        _refuse(f"{path}: bridge: or auth: is not laid out as a mapping")
    except ValueError as err:  # fixed wording, naming the setting
        _refuse(f"{path}: {err}")
    return data


def _as_dict(value: object) -> dict:
    """Narrow to a dict, defaulting to {} -- a plain `isinstance(x, dict)` ternary that calls
    `.get(...)` twice does not narrow for the type checker, since it cannot assume the second
    call returns the same value as the first."""
    return value if isinstance(value, dict) else {}


def merge_auth(backup_path: Path, local_path: Path) -> tuple[dict, int, int]:
    """The local config with its auth: block, and server:'s address-independent settings,
    replaced by the backup's -- the backup is the old host's real state at the moment of the
    move. Only this host's own peer entry (client.name) and server.host/server.port survive
    from the local file; every other peer name is the backup's, even one the local file
    already has a different hash for (a second restore, after a revoke or a rotation on the
    old host, must not resurrect or undo it by treating the local leftover as a conflict).
    The LEGACY_KEYS a backup holds under bridge: move to their present section; the local
    bridge: loses them, so none of this host's own is read. client: is untouched."""
    backup, local = _load(backup_path), _load(local_path)
    backup_auth = _as_dict(backup.get("auth"))
    local_auth = _as_dict(local.get("auth"))
    backup_peers = _as_dict(backup_auth.get("peers"))
    local_peers = _as_dict(local_auth.get("peers"))
    own_name = _as_dict(local.get("client")).get("name")
    own_entry = {own_name: local_peers[own_name]} if own_name in local_peers else {}

    merged_peers = {**backup_peers, **own_entry}
    merged_auth = {**backup_auth, "peers": merged_peers}
    # A restriction is never lost to a restore: both hosts' count, and one set on both keeps what both allow
    if "allow" in local_auth:
        allow = dict(_as_dict(backup_auth.get("allow")))
        for name, entries in _as_dict(local_auth["allow"]).items():
            allow[name] = [entry for entry in entries if entry in allow[name]] if name in allow else entries
        merged_auth["allow"] = allow

    backup_server = _as_dict(backup.get("server"))
    local_server = _as_dict(local.get("server"))
    merged_server = {**backup_server, **{k: local_server[k] for k in ADDRESS_KEYS if k in local_server}}
    for key in ADDRESS_KEYS:  # never carry the old host's address if the new host somehow has none of its own
        if key not in local_server:
            merged_server.pop(key, None)

    backup_bridge = _as_dict(backup.get("bridge"))
    sections = {"auth": merged_auth, "server": merged_server}
    for key, section in LEGACY_KEYS.items():
        in_backup = _as_dict(backup.get(section))  # the present key wins, as it does for the Bridge
        if key in backup_bridge and key not in in_backup:
            sections[section][key] = backup_bridge[key]

    out = dict(local)
    out["auth"] = merged_auth
    if isinstance(out.get("bridge"), dict):
        out["bridge"] = {k: v for k, v in out["bridge"].items() if k not in LEGACY_KEYS}
        if not out["bridge"]:
            del out["bridge"]
    if merged_server:
        out["server"] = merged_server
    return out, len(backup_peers), len(own_entry)


def client_is_pinned(config: dict) -> bool:
    """A fingerprint or a wss:// URL: half a pin counts, the client refuses it rather than use ws://."""
    client = _as_dict(config.get("client"))
    return bool(client.get("bridge_fingerprint")) or str(client.get("bridge_url") or "").lower().startswith("wss:")


def tls_is_required(config: dict) -> bool:
    return bool(_as_dict(_as_dict(config.get("server")).get("tls")).get("required"))


def pin_client_if_tls_required(config: dict, config_dir: Path) -> bool:
    """With server.tls.required, or a client that is pinned already, point client: at this host's wss://
    listener, pinned to the certificate in <config_dir>/tls/. Changes config in place; True when it did.

    When that cannot be done it exits if TLS is required, and otherwise changes nothing. Never loosens a
    server.tls setting, never writes a certificate and never removes a pin."""
    required = tls_is_required(config)
    if not (required or client_is_pinned(config)):
        return False
    try:
        settings = server_settings(config)
        info = bridge_tls.load(config_dir)
    except (AttributeError, TypeError, ValueError, OverflowError, bridge_tls.TlsError) as err:
        if not required:
            return False
        sys.exit(f"bridge_move_config: server.tls.required is true but this host cannot be pinned: {err}")
    if info is None or not (required or settings.tls_enabled):
        if not required:
            return False
        sys.exit(f"bridge_move_config: server.tls.required is true but there is no certificate in {config_dir / 'tls'}")
    client = dict(_as_dict(config.get("client")))
    client["bridge_url"] = installer._bridge_url(  # pylint: disable=protected-access
        config["server"]["host"], settings.tls_port, tls=True)
    client["bridge_fingerprint"] = info.fingerprint
    config["client"] = client
    return True


def checked_merge(backup: Path, local: Path, tls_dir: Path) -> tuple[dict, dict]:
    """The merged config and the facts main() reports; exits when restore must refuse. Writes nothing."""
    merged, peers_from_backup, peers_kept_local = merge_auth(backup, local)
    client_pinned = pin_client_if_tls_required(merged, tls_dir)
    stale = client_is_pinned(merged) and not client_pinned
    why = config_refusal(merged)  # names no key that could be a token
    if why:
        if re.search(r"entry \d+ of auth\.peers", why):  # the merged file is never written when it is refused
            why += (" (entries are counted in the merged auth.peers: the backup's in its file's order, then this "
                    "host's own if the backup has none of that name; this host's own digest is from its config.yaml)")
        _refuse(f"the Bridge would refuse the merged config.yaml: {why}")
    return merged, {"peers_from_backup": peers_from_backup, "peers_kept_local": peers_kept_local,
                    "client_pinned": client_pinned, "client_pin_stale": stale, "tls_required": tls_is_required(merged)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("merge-auth", help="merge the old Bridge's auth: block into a local config.yaml")
    m.add_argument("--backup", required=True, type=Path, help="the old Bridge's config.yaml (from a backup)")
    m.add_argument("--local", required=True, type=Path, help="this host's own config.yaml (from `deploy bridge`)")
    m.add_argument("--out", required=True, type=Path, help="where to write the merged file")
    k = sub.add_parser("check", help="say whether restore would refuse, writing nothing")
    k.add_argument("--backup", required=True, type=Path, help="the old Bridge's config.yaml")
    k.add_argument("--local", type=Path, help="this host's own config.yaml (default: the backup)")
    k.add_argument("--tls-dir", type=Path, help="the directory holding the tls/ to pin (default: beside --local)")
    args = p.parse_args(argv)
    if args.cmd == "check":
        local = args.local or args.backup
        checked_merge(args.backup, local, args.tls_dir or local.parent)
        return 0
    merged, facts = checked_merge(args.backup, args.local, args.local.parent)
    text = yaml.safe_dump(merged, default_flow_style=False, sort_keys=False)
    # atomic_write: a temp file in the same directory (0600 on POSIX from mkstemp) then os.replace, never a
    # plain write_text that truncates at open time or leaves the output world-readable. The caller
    # (bridge_move.py cmd_restore) holds auth_lock(CONFIG_DIR) around this call and its own replace of the
    # real config.yaml -- taking the lock here too, in a child process, would deadlock against it.
    join_codes.atomic_write(args.out, text)
    print(json.dumps({**facts, "wrote": str(args.out)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
