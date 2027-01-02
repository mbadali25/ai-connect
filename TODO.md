# TODO

Last updated 2027-01-01 (UTC). Open work only, under epic **CLDDEV-262**. Checked against the
Jira tickets and, where an item says "in the code", the code; where this file and a ticket differ, the
ticket has the detail.
Finished work is in the [plugin changelog](plugin/ai-connect/CHANGELOG.md).

## In flight and next

- **CLDDEV-407**: a refused token no longer ends the client (0.4.2) or the watcher (0.4.5), and watchers no
  longer pile up while the Bridge is down (0.4.9). The ticket has what is left.

## CLDDEV-272: `wss://` by default

[ADR 0012](docs/adr/0012-wss-by-default.md) is built as of 0.3.1: new configs are `wss://`, and a new
Bridge has `server.tls.required: true`. What is left is per running Bridge, by its operator (ADR 0012,
rollout order).

- **Pin every peer still on `ws://`**, then rotate the tokens that crossed it.
- **`bridge tls require` on each Bridge**, no earlier than 14 days after its last `ws://` use. Check `ai-connect bridge tls status` first; never `--force`.
- Then remove the `ws://` firewall rule and, once every Bridge is closed,
  `deploy tailnet-setup --apply --close-plain`.

Removing the `ws://` code is left to a later minor release, decided on field evidence.

## Setup and token docs: CLDDEV-266, CLDDEV-267

- CLDDEV-266: the token steps were followed on a second physical machine (macOS, 0.2.65, 2026-12-29),
  with a temporary `HOME` and a test client in place of Claude Code. The doc gaps it found were fixed,
  except: from inside Claude Code, the `env -u` list leaves `CLAUDE_CODE_*` set. Two low review
  notes are open: the venv path in the check step, and no address check on the password-manager route. The
  updated docs were not re-run, and the `.ps1` scripts have no recorded run.
- CLDDEV-267: the clean-user run of 2026-12-28 was on the Bridge's own PC (WSL). A person following
  [docs/setup](docs/setup/README.md) on a clean machine is still not shown.

## Held upstream: CLDDEV-279

This repository is SHA-256 (kept by decision). With Claude Code 2.1.354 install works, but
`marketplace update` fails after new commits
([anthropics/claude-code#117873](https://github.com/anthropics/claude-code/issues/117873), open on
2027-01-01). When it is fixed, remove the workaround from `README.md` and `docs/setup/03`, `06`, `08`
and `10`.

## Low review findings on CLDDEV-326

Seen to be still there in the code:

- `join` keeps a pin read before the network call (10).
- A non-default `--config` directory gets umask permissions (12): `join_codes.py` makes it with a plain
  `mkdir`.
- `deploy bridge` without `--name` on a host named `bridge` is refused (14).
- `bridge tls require` holds the config lock while it checks and reads the records (16).
- Removing a still-listed peer beside an invalid `auth.peers` entry stops at the revoke, before its
  token file is deleted.
- `tailnet-setup --json` says `"applied": false` for any failure, including one after it replaced the
  policy.
- `deploy invite --bridge` naming another host still attaches this Bridge's certificate fingerprint.

From the ticket, not re-checked in the code:

- Two `write_config` / `config_tool` timing cases (13).
- Lock retry stall in `server/transport_record.py` (17).
- Two concurrent `deploy` runs: a refused one can remove the restart marker the other relies on.
- With TLS not required, `client --plain` can drop a pin made between `deploy`'s read and write.
- A raw 64-hex token misplaced under a role still looks like a digest in `config_tool inspect`.
- The CI `tests` job limit is 45 minutes on Linux and 60 on Windows. Why the job that hit 30 minutes stayed open
  is not known.

## Other tickets

- CLDDEV-172 (no epic): the watcher hooks on macOS, and one clean session start there with current
  versions.

## Not verified on real machines

- The installer and `deploy` changes were mostly tested with fakes: elevation, scheduled tasks, systemd,
  firewall rules and macOS are largely untried.
- `bridge-move restore` after a real 60 s timeout of its check.
- Bridge startup after a reboot was last seen before the 0.2.65 upgrade.
- Move to the current Bridge host on 2026-12-28: message history counts across it were not
  compared. Backup details are on CLDDEV-326.

## Found while documenting (no ticket)

- Shared-token mode only: a connection dropped by the heartbeat keeps its name for sending, although
  another shared holder may have registered it since (`server/websocket_server.py`; read from the
  code, not reproduced). See [SECURITY.md](SECURITY.md).
- `plugin/ai-connect/README.md`: the licence footer says MIT and keeps upstream's star-history and
  support sections; the manifest says GPL-2.0-only. The star-history image (also in `README_DE.md`)
  points at `.github/traffic/star-history.svg`, which is not there.
- The `join_codes.py` comment at `SAFE_MAX_EXPIRY_SECONDS` says the join is plain HTTP; a code with a
  fingerprint is redeemed over TLS.
- `NOTICE` gives the file-share cap as 256 KiB; the code default is 48 KiB (`client/tools.py`).
- CI does not run `pylint`, which the old repository did.
- CI does not check for version-bump drift: a change under `plugin/ai-connect` without a bump passes.

## Later

- Remove the deprecated `deploy invite` / `join` verbs (deprecated in 0.2.12; ADR 0012 still changes
  them, so settle that first).
- [ADR 0010](docs/adr/0010-supervised-restart.md): supervised restart (accepted; open measurements).
- [ADR 0011](docs/adr/0011-native-packages-for-ai-connect.md): native packages (draft). It refers to
  paths and checks of the old repository and needs revisiting.
