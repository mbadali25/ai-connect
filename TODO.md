# TODO

Last updated 2027-01-02 (UTC). Open work only, under epic **CLDDEV-262**. The tickets have the detail.
Report a security problem as [SECURITY.md](SECURITY.md) says, not here.
Finished work is in the [plugin changelog](plugin/ai-connect/CHANGELOG.md).

## CLDDEV-272: `wss://` by default

[ADR 0012](docs/adr/0012-wss-by-default.md) is built as of 0.3.1: new configs are `wss://`, and a new
Bridge has `server.tls.required: true`. An existing Bridge keeps `ws://` until its operator closes it, in
the ADR's rollout order.

Removing the `ws://` code is left to a later minor release, decided on field evidence.

## Setup and token docs: CLDDEV-266, CLDDEV-267

- CLDDEV-266: from inside Claude Code, the `env -u` list in the token docs leaves `CLAUDE_CODE_*` set. The
  venv path in the check step needs a second look, and the `.ps1` scripts have no recorded run.
- CLDDEV-267: a person following [docs/setup](docs/setup/README.md) on a clean machine is not shown yet.

## Held upstream: CLDDEV-279

This repository is SHA-256 (kept by decision). With Claude Code 2.1.354 install works, but
`marketplace update` fails after new commits
([anthropics/claude-code#117873](https://github.com/anthropics/claude-code/issues/117873), open on
2027-01-01). When it is fixed, remove the workaround from `README.md` and `docs/setup/03`, `06`, `08`
and `10`.

## Low review findings: CLDDEV-326

The full list is on the ticket. Among them:

- `deploy bridge` without `--name` on a host named `bridge` is refused.
- `bridge tls require` holds the config lock while it checks and reads the records.
- `tailnet-setup --json` says `"applied": false` for any failure, including one after it replaced the
  policy.
- Lock retry stall in `server/transport_record.py`.
- The CI `tests` job limit is 45 minutes on Linux and 60 on Windows. Why a job that hit an earlier limit
  stayed open is not known.

## Other tickets

- CLDDEV-172 (no epic): the watcher hooks on macOS, and one clean session start there with current
  versions.

## Not verified on real machines

- The installer and `deploy` changes were mostly tested with fakes: elevation, scheduled tasks, systemd,
  firewall rules and macOS are largely untried.
- `bridge-move restore` after a real 60 s timeout of its check.
- The watcher's retries and hand-over (CLDDEV-407) were tested on loopback and with fakes, not with a real
  Bridge and an idle session; its lock file was not tried on macOS.

## Found while documenting (no ticket)

- `plugin/ai-connect/README.md`: the licence footer says MIT and keeps upstream's star-history and
  support sections; the manifest says GPL-2.0-only. The star-history image (also in `README_DE.md`)
  points at `.github/traffic/star-history.svg`, which is not there.
- `NOTICE` gives the file-share cap as 256 KiB; the code default is 48 KiB (`client/tools.py`).
- CI does not run `pylint`, which the old repository did.
- CI does not check for version-bump drift: a change under `plugin/ai-connect` without a bump passes.

## Later

- Remove the deprecated `deploy invite` / `join` verbs (deprecated in 0.2.12; ADR 0012 still changes
  them, so settle that first).
- [ADR 0010](docs/adr/0010-supervised-restart.md): supervised restart (accepted; open measurements).
- [ADR 0011](docs/adr/0011-native-packages-for-ai-connect.md): native packages (draft). It refers to
  paths and checks of the old repository and needs revisiting.
