# ai-connect Bridge host move runbook

A repeatable procedure for moving the Bridge (the WebSocket router, auth and SQLite store in
`server/`) from its current host to a different one, with its scripts in
[`plugin/ai-connect/deploy/`](../../plugin/ai-connect/deploy/) (`bridge_move.py`,
`bridge-move.sh`, `bridge-move.ps1`). It is generic: it names no host. For the one prior,
host-specific move (`<old-host>` → `<new-host>`, plan only, partly stale), see the
[earlier migration runbook](ai-connect-bridge-migration.md) — read it first, since several of its hazards (the watchdog's hardcoded host, the
logon-only scheduled-task trap, the unguarded listener bind) apply again here.

**Status of this document: the scripts are tested against fake hosts (`tests/test_bridge_move.py`,
temp HOME directories), and one real host move has been run since.** Notes marked **First run**
report what was seen or learned then; they were not reproduced when written down. Everything else in
those notes comes from reading the code. The corrected steps have not been run end to end.

## What this runbook assumes you already know

- **The Bridge has no rediscovery mechanism.** Every peer's `client.bridge_url` in its own
  `config.yaml` is a literal `ws://` or `wss://` URL with a host and port — not a name, not a
  DNS record the Bridge updates. [`docs/architecture.md`](../architecture.md) and the
  [deploy runbook](../../plugin/ai-connect/deploy/README.md) both say to use the Bridge's
  Tailscale address, not its name. **Moving the Bridge to a new host with a new Tailscale
  address means every peer needs its own `client.bridge_url` changed, one machine at a time,
  by whoever controls that machine.** There is no code path in this repository that moves a
  peer automatically. This is unchanged from the earlier runbook's own conclusion ("peers do
  not rediscover a moved bridge") and is the real coordination cost of any host move.
- **The TLS certificate is not address-bound.** `bridge_tls.py` puts no SAN and no IP address
  in the self-signed certificate it makes; a pinned client checks only the SHA-256 fingerprint
  (`bridge_tls.fingerprint_of_der`). Copying `tls/bridge-cert.pem` and `tls/bridge-key.pem`
  byte-for-byte to the new host keeps every existing pin valid. **Do not rotate the
  certificate as part of a move** (`bridge cert rotate` makes a new one on purpose, and every
  pinned peer would then have to re-pin for no reason connected to the move itself).
- **There is no "move the Tailscale node identity instead" option backed by this repository's
  code.** Tailscale itself can, in principle, keep a node's `100.x.y.z` address on a new piece
  of hardware by moving its `tailscaled` state (the node's key) rather than letting the new
  host enroll as a fresh node — but no script here does that, nothing in this plugin assumes
  it, and it needs the old and new host to never run Tailscale with that identity at the same
  time (a collision drops one of them, unpredictably as far as this codebase is concerned).
  Treat it as an infrastructure-level alternative outside this runbook's scope, not as a
  supported path. **The documented, supported cutover is: the new host gets its own new
  Tailscale node and its own new address, and every peer's `client.bridge_url` is updated.**
- **`deploy bridge` / `install.sh` / `install.ps1` still do the provisioning.** This runbook's
  own scripts (`bridge_move.py` and its `.sh`/`.ps1` wrappers) never install Tailscale, a venv,
  the app copy, the service or the firewall rule. They only carry over what a fresh `deploy
  bridge` run does **not** create correctly on its own: the message store, the TLS material,
  the peer token hashes, and the running/stopped state of the service. Run `deploy bridge` (or
  the installer) on the new host before `bridge_move.py restore`, exactly as the plugin README
  and the deploy runbook already describe for standing up any new Bridge.
- **A 14-day `tls require` observation may be running** on the Bridge you move. Section 5 below says
  exactly how a move interacts with it. Read it before touching anything if one is open.

## 1. Pre-move checklist

Do these before anything else. Steps 1–3 and 6 are run from the **current** (old) Bridge host and
change nothing. Step 4 writes a file on the **new** host, and step 5 reads settings on the new host
and on each peer.

1. **Confirm the current Bridge's version and health.**
   - `bridge-move.sh status` / `bridge-move.ps1 status` (or `deploy status`): service state
     (running/stopped), this host's Tailscale address, and the config facts `deploy status`
     already prints.
   - Compare the version in `%LOCALAPPDATA%\ai-connect\app\.claude-plugin\plugin.json`
     (Windows) or the Linux equivalent under `AI_CONNECT_HOME/app` against
     [`plugin/ai-connect/CHANGELOG.md`](../../plugin/ai-connect/CHANGELOG.md)'s latest entry.
     Install the same version on the new host (see section 3) — moving onto an older or newer
     version than the one that wrote the current `config.yaml` and databases is not tested.
2. **Confirm the target host's reachability and prerequisites**, matching the OS support
   matrix [`docs/setup/01-prerequisites.md`](../setup/01-prerequisites.md) requires for a
   Bridge host (the setup docs say a Bridge is Linux or Windows only — `deploy bridge` itself
   refuses on macOS, "a Bridge on macOS is not supported"):
   - Python 3.11+ on the new host.
   - `tailscale ping --c 3 <new host's existing or expected Tailscale address>` from the old
     host, once the new host has joined the tailnet (it may not have yet — if not, this check
     waits until section 3 brings it up).
   - An elevated PowerShell (Windows) or `sudo` (Linux) available on the new host, as `deploy
     bridge` needs.
3. **Confirm no in-flight `tls require` observation would be invalidated silently.** Run
   `ai-connect bridge tls status` on the old host and record its output verbatim (per-credential
   last transport, last `ws://` date, open-connection count) before touching anything. See
   section 5 for what "invalidated" would actually mean here — in short, it should not be,
   provided `messages-transport.db` is carried over rather than left behind, but take the
   reading now so there is something to compare after the move.
4. **Save the new host's original `config.yaml`, if it has one** (it is already a client of this
   Bridge, say), before `deploy bridge` or an installer runs there. A rollback (section 7) needs
   it, and restore's `pre-restore-backup-<timestamp>` snapshot is too late: it holds the file as
   `deploy bridge` left it. Keep the copy inside the config directory, which only your user can
   read, since it holds the peer token; `restore` does not touch this name. Do not overwrite a copy
   you already saved: after a deploy the file is no longer the original. Both commands leave an
   existing copy alone:
   ```
   # Linux
   cp -n -p ~/.config/ai-connect/config.yaml ~/.config/ai-connect/config.yaml.pre-move
   # Windows
   if (-not (Test-Path $HOME\.config\ai-connect\config.yaml.pre-move)) { Copy-Item $HOME\.config\ai-connect\config.yaml $HOME\.config\ai-connect\config.yaml.pre-move }
   ```
   - **First run:** such a host came out of the deploy with a new token, so pointing it back at the
     old address failed: the old Bridge holds only the old token's hash. From the code, `deploy
     bridge` keeps `client.token` when `config.yaml` exists and makes a new one when it writes the
     file fresh; why the first run got a new one was not established. Save the file either way.
5. **Check whether the new host or any peer needs routes, an exit node or DNS from the tailnet.**
   `deploy bridge` on the new host, and `deploy peer` or `deploy join` on each re-pointed peer
   (section 4, and again in a rollback), set
   `--accept-routes=false --exit-node= --accept-dns=false` on a machine that is already on the
   tailnet with other settings. Run `deploy status` on each of those machines and record
   `RouteAll`, `ExitNode` and `CorpDNS`. Where a machine relies on Tailscale DNS (MagicDNS), pass
   `--accept-dns` to **every** `deploy bridge`, `deploy peer` or `deploy join` run on it. No flag
   keeps subnet routes or an exit node: a machine that relies on either loses it.
6. **List every peer that will need reconfiguring.** `deploy list` (or `ai-connect bridge list`)
   on the old host names every enrolled peer. Every one of them needs its own
   `client.bridge_url` (and nothing else, if it is pinned — see above) pointed at the new
   host's address after cutover. Write this list down now; section 4 works through it one name
   at a time, and nothing here can check it off automatically.

## 2. Backup (old host, before touching anything)

Run on the **old** host, while its Bridge may still be running:

```
./bridge-move.sh backup [--out DIR] [--dry-run]       # Linux / macOS shell
.\bridge-move.ps1 backup [--out DIR] [--dry-run]       # Windows PowerShell
```

This copies, into a new timestamped directory, restricted to this user only (never overwriting
an existing one — a second backup started within the same UTC second gets a `-2` suffix rather
than colliding):

- `config.yaml`
- `messages.db`, `messages.db-journal` (if present — a stale rollback journal from an unclean
  stop), `messages-transport.db` and `messages-transport.gap` (if present; not
  `messages-transport.lock`, which is transient)
- `tls/bridge-cert.pem` and `tls/bridge-key.pem`
- `peer-tokens/`, `user.token` and `observer.token` (the secrets behind the `auth:` hashes —
  without these, a user or observer token that still matches its hash in `config.yaml` has no
  file on the new host to present) and `invites.json`, if present
- `own-peer.token` (this host's own token, if it made one for itself as a peer) — backed up for
  the record only; **restore never writes it onto the new host** (section 3), since it is this
  host's own identity, not data that belongs to whichever host ends up serving the Bridge
- the service definition: `schtasks /Query /TN "AI-Connect Bridge" /XML` on Windows, or the
  systemd unit file on Linux

and writes a `manifest.json` with a SHA-256 of every file copied, the source host's name,
Tailscale address and Bridge version, and a note repeating the points above. `restore` (section
3) verifies this manifest — every listed file present, every SHA-256 matching — before it
touches anything on the new host, and refuses loudly if the backup is incomplete or was edited
since.

`bridge-move.sh` / `bridge-move.ps1` run the system Python. If it says PyYAML is not installed, run
`bridge_move.py` with the Bridge venv's Python instead (the message names it; by default
`~/.local/share/ai-connect/venv/bin/python`, on Windows
`$HOME\AppData\Local\ai-connect\venv\Scripts\python.exe`), with the same
arguments. This holds for every verb.

`backup` and `backup --dry-run` also check the `config.yaml` as `restore` would, and print `WARNING:
restore would refuse this config.yaml: ...` when it would. They still succeed: at cutover the old Bridge is
already stopped, and a backup must not be held up by a setting that can be fixed afterwards. Fix
`config.yaml` on the old host and take the backup again before restoring. Where there is no venv they say
the config was not checked. The check cannot see the new host, so run `restore --dry-run` there too
(section 3, step 5).

This step changes nothing on the old host and can be run more than once. It does **not** stop
the service — a `messages.db` copied from a live Bridge can miss the last few messages or be
mid-write. Treat this first backup as the **provisional** copy for staging the new host (section
3, step 1). Section 3, steps 2–4 below take the **final** copy explicitly, after the new host's
service is stopped and the old host's is stopped and disabled — read them before you start the
cutover itself.

## 3. Stand up the Bridge on the new host

1. **Install with the existing tooling**, not by hand: run `deploy bridge --name <new host's
   own peer name> [--peer <name> ...]` (or `install.sh` / `install.ps1`, per
   [`docs/setup/04-bridge-host.md`](../setup/04-bridge-host.md)) on the new host. This creates
   the venv, the app copy, the systemd unit or scheduled task and the firewall rule for the
   listener ports. With no `config.yaml` there, either way writes a new one with this host's own
   address, name and token. **A host that already has a `config.yaml` must use `deploy bridge`.**
   Only `deploy bridge` updates the address in an existing file (it keeps `client.token`).
   `install.sh` / `install.ps1` only check the file and print `Config kept`, so `server.host` can
   stay `127.0.0.1` and `client.bridge_url` can still name the old Bridge.
   **Do this before `bridge_move.py restore`** — restore refuses if `config.yaml` does not
   exist yet, on purpose, so the new host always has its own correct address before anything
   else is layered on top of it.
   - If the earlier migration runbook's hazards apply to your target OS (Windows,
     scheduled-task logon-only trigger): after `deploy bridge` runs, check the task's
     `LogonType` and triggers. `deploy bridge`'s own `task_xml` writes `LogonTrigger` +
     `InteractiveToken` only — it does **not** add a boot trigger. If the new host should serve
     the Bridge before anyone logs on (as `<new-host>` in the earlier move now does), change the task by hand to
     `S4U` plus a delayed (`PT1M`) `BootTrigger`, exactly as the earlier runbook's section 3
     did, and re-check after every later `deploy bridge` / install run.
   - **Starting at boot on Windows may also need Tailscale's unattended mode** (**First run**).
     Without it Tailscale may not be connected before logon, and the Bridge cannot listen on an
     address that is not there. `deploy` passes `--unattended` only to a `tailscale up` it runs
     itself, not to a machine already on the tailnet. Set it by hand with
     `tailscale set --unattended=true`. No reboot test is recorded.
   - **The health check at the end of this first run may fail.** It is the last step, so the
     service and firewall rule are already in place; carry on with step 2. On a host that had a
     `config.yaml`, expect it to fail until restore (**First run**): from the code, the new Bridge
     does not know this host's token yet, or the host is pinned to the old certificate. Waiting
     longer does not help a refusal or a fingerprint mismatch. A first start can also take longer
     than the check's 20 seconds (**First run**): set `AI_CONNECT_DEPLOY_HEALTH_WAIT`, in seconds,
     in the shell that runs `deploy` (`$env:AI_CONNECT_DEPLOY_HEALTH_WAIT = '90'`, or
     `export AI_CONNECT_DEPLOY_HEALTH_WAIT=90`).
2. **Stop the new host's just-started service**, so step 4's restore does not have to contend
   with a live Bridge pointed at the wrong data:
   ```
   ./bridge-move.sh stop --yes       # on the NEW host
   .\bridge-move.ps1 stop --yes       # Windows
   ```
   `stop` leaves the service enabled — a reboot or logon can start it again — it is a pause, not
   `decommission`'s retirement.
3. **Stop AND disable the old host's service, then take the FINAL backup there**, now that
   nothing can write to the message store mid-copy:
   ```
   ./bridge-move.sh decommission --yes       # on the OLD host
   ./bridge-move.sh backup --out <final backup dir>       # on the OLD host
   ```
   Use `decommission` here, not `stop`: `stop` leaves the service enabled, so a reboot or logon of
   the old host during the cutover would start the old Bridge again beside the new one.
   `decommission` deletes nothing, and `rollback` (section 7) undoes it. If the old host runs a
   watchdog that restarts the Bridge task on a timer (as the earlier runbook's `<old-host>`
   did), disable that watchdog **first**. The provisional backup from section 2 is fine for a
   rehearsal or for staging ahead of time, but the backup that actually gets restored onto the new
   host should be this one.
4. **Transfer the final backup to the new host, treating it as sensitive** — it holds the TLS
   private key and every raw token the backup copied (`peer-tokens/`, `user.token`,
   `observer.token`, `own-peer.token`). `bridge_move.py backup` already restricted the directory
   to this user only; keep that property across the transfer. Over the tailnet, `scp -p` or
   `rsync -a` (both preserve permissions) to the new host, directly between the two machines'
   Tailscale addresses, is enough — Tailscale's own WireGuard encrypts the hop end to end. Avoid
   copying it through a general-purpose cloud drop, a shared folder, or anything that leaves a
   lingering unencrypted copy; delete the transferred copy from both hosts once restore (next
   step) and verification (section 5) succeed.
5. **Copy in the old host's state**. Run it with `--dry-run` first: on top of the manifest and service
   checks, it merges the two `config.yaml` files without writing anything, and fails as the real restore
   would if the Bridge would refuse the result (for example one token held by a peer of the old host and by
   the new host's own peer). It also fails when it cannot make that check (no venv, or the check does not run).
   ```
   ./bridge-move.sh restore --from <backup dir> [--yes]       # Linux / macOS
   .\bridge-move.ps1 restore --from <backup dir> [--yes]       # Windows
   ```
   This verifies the backup's manifest (every file present, every SHA-256 matching) before
   touching anything, and refuses if the new host's Bridge service is still running (it should
   not be, after step 2 — if it is, something restarted it; stop it again first). It then:
   - snapshots whatever the new host's own `config.yaml`, databases, `tls/` and token files
     currently hold, into a `pre-restore-backup-<timestamp>` directory beside
     `~/.config/ai-connect`, restricted to this user only (never deleted by this step, and used
     to roll this host back automatically if a later step in restore fails);
   - copies in `messages.db` (+ `.db-journal`), `messages-transport.db` (+ `.gap`), `tls/`,
     `peer-tokens/`, `user.token`, `observer.token` and `invites.json` from the backup, wherever
     the backup held them — **not** `own-peer.token`, which stays this host's own;
   - makes the backup's `auth:` block (every peer's token hash, the user and observer token
     hashes, `allow_shared_token` and similar) and every other `server:` setting except `host`
     and `port` (`tls`, `history_days`, the message, rate and connection limits,
     `allow_public_listen`) **authoritative** in the new host's own `config.yaml` — the backup is
     the old host's real state at the moment of the move, so a peer revoked or a token rotated
     there before the backup stays revoked or rotated here. The new host's own `server.host`,
     `server.port`, `client.bridge_url`, `client.name` and `client.token` — the things `deploy
     bridge` just wrote for *this* host — are never touched by the merge, and neither is its own
     entry in `auth.peers` (kept from the LOCAL file, not the backup's). Every OTHER peer name
     is the backup's, even one this host's own `config.yaml` already has a different hash for
     (from an earlier restore) — this is what keeps a second restore, after a revoke or a
     rotation on the old host, from undoing it: the local leftover under another name is never
     this host's own data, only what the last restore put there. Role hashes and `history_days`
     still under a pre-2.3 `bridge:` section move with the backup too, and this host's own `bridge:`
     copies are removed. A backup whose `server:` is not a mapping, or a merged `config.yaml` the
     Bridge would refuse, fails the restore, which then rolls back;
   - removes a local `messages.db-journal` or `messages-transport.db-journal` that the backup
     lacks while it carries that database (the old journal does not belong to the new file; the
     snapshot keeps a copy);
   - **when this host's own peer is pinned** (as a fresh `deploy bridge` leaves it since 0.2.59) **or
     the backup has `server.tls.required: true`**, moves that peer to
     `wss://<server.host>:<TLS port>`, pinned to the restored certificate (`client.bridge_url` and
     `client.bridge_fingerprint`); an old pin is for the certificate restore just replaced. If TLS is
     off or there is no usable certificate, and TLS is not required, the pin is left as it is (never
     downgraded) and restore warns: run `ai-connect unpin` or `pin` before the health check. These are
     the only cases in which restore changes `client:`. TLS settings are not relaxed.
6. **Run `deploy bridge` again** (same name and `--peer` arguments as step 1) so the service
   picks up the merged `config.yaml` and starts again. This is the same idempotent re-run the
   deploy runbook already documents ("a step that is already done says already done and changes
   nothing") — it restarts the service because `config.yaml` changed, and it does **not**
   regenerate the TLS certificate: `bridge_tls.load()` finds the restored `tls/bridge-cert.pem`
   and `bridge-key.pem` already there and keeps them, so every existing fingerprint pin still
   matches (confirmed by reading `server/main.py`, which calls `bridge_tls.ensure()` at Bridge
   startup — a certificate is only *generated* when `bridge_tls.load()` finds none already
   there; `ai_connect_cli.py`'s own `_ensure_cert`, at line 759, is the CLI's separate
   convenience wrapper for `bridge cert show` and `bridge invite`, not what the service itself
   runs on start). This health check is expected to pass. If it says the Bridge gave no answer,
   see `AI_CONNECT_DEPLOY_HEALTH_WAIT` in step 1.
   This run also matters for the ports: since 0.3.1 the step 1 run on a new host writes
   `server.tls.required: true`, and restore takes the old Bridge's `server.tls` in its place. If the
   old one served `ws://`, only this second run opens that port in the firewall.
   Do not add `--unpin` to this run if the old Bridge had `server.tls.required: true`: there is no
   `ws://` listener for this host's own peer then, and `deploy bridge` refuses it.
7. **Pin the new host's own peer if it came out on `ws://`.** **First run** (before 0.2.59): it did.
   Since 0.2.59 a `config.yaml` that `deploy bridge` wrote fresh is pinned and restore re-pins it; one
   that was on `ws://` before stays there unless `server.tls.required`. Check `bridge_url` in
   `bridge-move.sh status` / `bridge-move.ps1 status`. For `ws://`, on the **new** host:
   ```
   ai-connect bridge cert show          # prints the SHA-256 fingerprint
   ai-connect pin <fingerprint>         # add --port if server.tls.port is not server.port + 1
   ```
   `pin` checks the certificate at the running Bridge before it writes. Restart that machine's
   Claude Code sessions afterwards.
   - The same two commands apply if `install.sh` / `install.ps1` wrote this host's `config.yaml`
     fresh. From the code, that file is pinned to a certificate made then, which `restore`
     replaces, so expect step 6's health check to report a fingerprint mismatch until you pin again.
8. **Check the user and observer tokens.** `restore` takes their hashes from the backup, but copies
   `user.token` and `observer.token` only if the backup holds them. If the old host had no such
   file, a file already on the new host stays and does not match the restored config. Where you
   need that token, make a new one on the new host with `installer.py user-token` or
   `installer.py observer-token`; copies of the previous one stop working.

## 4. Cutover

The new host is now serving the migrated identity, message store and certificate on its own
address. The old Bridge is stopped and disabled (section 3, step 3), so only one Bridge is
listening: each peer that has not moved yet is offline until it is re-pointed. Plan the cutover
as an outage for those peers, not as a period with two live Bridges.

1. **Re-point peers one at a time, least critical first**, each with the existing tool, not a
   hand edit of `config.yaml`. This also turns off accept-routes, the exit node and DNS on that
   peer: check section 1, step 5 first, and add `--accept-dns` where the peer needs it.
   ```
   deploy peer --name <peer> --bridge <new host's Tailscale IP> --token-file <that peer's existing token file>
   ```
   (or `deploy.ps1 peer ...` on Windows). `deploy.py`'s own `peer` command keeps a pin: "a
   pinned machine (`client.bridge_url` is `wss://`) stays pinned when bridge, peer or join runs
   again, on its own `wss://` port unless `--port` says otherwise." Because the new host serves
   the exact same certificate (section 3), a pinned peer re-pointed this way keeps working on
   `wss://` with no re-pin and no new join code. A peer that joined by code instead of its own
   token runs `deploy join` with the new `--bridge` address the same way.
   - Confirm each peer appears in `peer_list` (or `ai-connect status`) on the **new** Bridge
     before moving to the next name on the list from section 1, step 6. There is no bulk
     operation and no central undo once a peer is repointed — this is why it goes slowly, one
     name at a time, per the earlier runbook's own reasoning.
2. **If the machine this runbook is being run from is itself a peer, re-point it last**, so its
   settings for reaching the old address are unchanged until every other peer is confirmed.
3. **Only after every peer in the section 1 list reports on the new bridge**, move on to
   verification (section 5) and then retiring the old host (section 6).

## 5. Verify

- Service and version: `bridge-move.sh status` / `bridge-move.ps1 status` on the new host shows
  `running` and the Bridge version matches what section 1 recorded.
- Peers: every name from the section 1 checklist appears in `peer_list` (or `deploy list`) on
  the new host, and nowhere surprising is missing.
- Message store: spot-check `ai-connect bridge tls status` (or a read-only `peer_history` /
  `peer_read` from a session) for a couple of peers and confirm the history still shows
  messages from before the move — the database file was carried over whole, not recreated.
- Logs: the new host's Bridge log shows no `ERROR`/`CRITICAL`/traceback after the restart, only
  pre-existing, expected lines (`name_taken`, `rate_limited` refusals and similar).
- **The `tls require` observation, specifically**: run `ai-connect bridge tls status` on the new
  host and compare row by row against the reading taken in section 1, step 3.
  - Because `messages-transport.db` was carried over byte-for-byte (section 3), the per-peer
    history itself (whether a peer has EVER used plain `ws://`, and its TLS adoption state)
    should be intact after the move — that is what to check row by row. The **date** of an
    open `ws://` peer's last-plain record is a different matter: `transport_record.py`'s
    `_setup` resets `last_plain` to the moment of this start for every peer still recorded as
    open over plain `ws://`, on **any** restart, including the one this move causes — this is
    expected behaviour, not a sign the file copy failed, and it is not the 14-day observation
    window restarting. Only a peer that the data shows as already fully on TLS, then showing as
    plain again after the move, is a real sign something went wrong with the copy.
  - **Expect `ai-connect bridge tls require` to refuse immediately after the move**, even once
    the 14-day data itself is intact. 0.2.38 added a separate rule: `require` also refuses
    while an enrolled name "has not connected since the Bridge's latest start," and a host move
    is, from the Bridge's point of view, a new start. This is not the observation
    restarting — it is the same safety check that would fire after any ordinary restart, and it
    clears itself exactly when section 4's peer-by-peer reconnection is complete. Do not read
    that refusal as "the 14 days reset by the move"; read `bridge tls status`'s per-row dates,
    not just whether `require` currently succeeds.
  - Do not run `bridge tls require` or `bridge tls allow-plain` as part of this move at all
    unless the owner has separately asked for the TLS-mode change itself; moving hosts and
    closing plain `ws://` are two different decisions.

## 6. Retire the old host

If the old Bridge had `server.tls.required: true`, its `config.yaml` still says so after the move, and
`ai-connect unpin` and every `--unpin` are refused there (0.3.2). To put that machine's peer on plain
`ws://`, run `ai-connect bridge tls allow-plain` on it first. That edits only its own `config.yaml`;
it has no Bridge to restart, and the new Bridge is not changed. A rollback (section 7) that brings the
old Bridge back would then serve `ws://` again until you run `ai-connect bridge tls require` there.

The old host's service was already stopped and disabled in section 3, step 3. Only after section
5 passes in full, confirm it has stayed that way:

```
./bridge-move.sh status       # on the OLD host; expect "service: stopped"
.\bridge-move.ps1 status       # Windows
```

`status` shows only whether the service is running: "stopped" looks the same for a disabled
service and for one that the next boot or logon will start again. Check that it is disabled too:

```
systemctl is-enabled ai-connect                               # Linux; expect "disabled"
(Get-ScheduledTask -TaskName 'AI-Connect Bridge').State       # Windows PowerShell; expect "Disabled"
```

`systemctl is-enabled` exits non-zero when it prints `disabled`; that is the expected result here.
Any other answer (`enabled` on Linux, `Ready` or `Running` on Windows) means the old Bridge can
come back: run `decommission` there again (section 3, step 3).

**First run:** the old host's `ai-connect` CLI may warn that the venv's dependencies are stale.
Re-run the installer (`install.cmd -Update` / `install.sh --update`) before relying on that CLI for
anything beyond the rollback. **On a host that has the Bridge task or unit, the installer also
turns it back on and starts it**, so the old Bridge runs beside the new one until you run
`decommission` there again. Do that straight afterwards, and check the watchdog and boot-trigger
changes from section 3.

The scheduled task or systemd unit **definition stays**, just turned off. **Nothing is deleted**:
not the service definition, not `config.yaml`, not the databases, not `tls/`. Keep the old host's
backup for a defined retention window — 30 days is a reasonable default absent other guidance —
before anyone deletes it. Deleting the backup, the databases or the service definition is a
separate step that needs its own, explicit go-ahead; this runbook and its scripts never do it on
their own.

## 7. Rollback

If the cutover must be undone, **stop the new Bridge first**, then bring the old one back, so two
Bridges are never live with peers split across them:

1. On the **new** host, stop and disable its service (`stop` alone would let a reboot start it
   again):
   ```
   ./bridge-move.sh decommission --yes       # on the NEW host
   .\bridge-move.ps1 decommission --yes       # Windows
   ```
2. On the **old** host, re-enable and start the service (the inverse of `decommission`):
   ```
   ./bridge-move.sh rollback --yes       # on the OLD host
   .\bridge-move.ps1 rollback --yes       # Windows
   ```
3. If you disabled a watchdog on the **old** host in section 3, step 3, re-enable it now, after
   step 2 has the old Bridge running again. `rollback` does not touch it, so until you do, nothing
   restarts that Bridge if it stops.
4. Re-point every peer that had already been moved back to the old address, with section 4's
   `deploy peer --bridge <old address>` command. It sets the same Tailscale settings again, so add
   `--accept-dns` on the same peers.
5. If the **new** host was already a client before the move, put its saved `config.yaml` back
   instead of re-pointing it (section 1, step 4), then restart its Claude Code sessions:
   ```
   cp -p ~/.config/ai-connect/config.yaml.pre-move ~/.config/ai-connect/config.yaml                     # Linux
   Copy-Item $HOME\.config\ai-connect\config.yaml.pre-move $HOME\.config\ai-connect\config.yaml         # Windows
   ```

**The rollback does not restore earlier Tailscale settings**, on the new host or on any peer.
Where the values recorded in section 1, step 5 differ, set them back by hand with `tailscale set`
(`--accept-routes`, `--exit-node`, `--accept-dns`).

Nothing stored only on the new host after the cutover point comes back with this rollback; that is
why section 4 moves one peer at a time and confirms each before the next.

## 8. Two invocation modes

Every `bridge_move.py` verb (and its `.sh`/`.ps1` wrappers) works both ways without a flag to
choose between them:

- **A human, interactively, on both hosts.** Run each verb from a real terminal. `stop`,
  `restore`, `decommission` and `rollback` — the steps that change a running service or
  overwrite a config directory — ask `... really do this now? [y/N]` before doing anything;
  `backup` and `status` never ask, because they change nothing destructive (`backup` only ever
  creates a new directory; it does not touch what is already there).
- **A Claude session, non-interactively, once the owner has named the exact move.** With no
  terminal to ask (`has_terminal()` false — the same check `deploy.py` itself uses), `stop`,
  `restore`, `decommission` and `rollback` refuse outright unless `--yes` is also given, and the
  refusal names the exact flag needed. A session passes `--yes` only for the step the owner's
  own words named — "move the Bridge from `<source host>` to `<target host>`," and, for section
  3, step 3, "disable the Bridge service on `<source host>` at cutover" — never as a blanket
  default across the whole runbook. A rollback's `decommission` of the new host and `rollback` of
  the old one need naming the same way. `--dry-run` always works with no confirmation, in either
  mode, and previews the step without needing a terminal or a `--yes`.
- Every verb's `--dry-run` makes no MUTATING call and changes no file (no `schtasks /End` or
  `/Change`, no `systemctl stop/disable/enable`, no backup/restore/merge write) — the same
  contract `deploy.py --dry-run` already has. It can still make a READ-ONLY call to decide what
  it would do: `restore --dry-run`, for instance, still queries the service's current state
  (`systemctl is-active` / a read-only scheduled-task query) so its preview can say whether a
  live restore would refuse.

Backup, status and the `deploy bridge` / `deploy peer` / `install.sh` / `install.ps1` steps this
runbook calls out are unchanged between the two modes: there is nothing in this runbook that a
human can do that a Claude session cannot do the same way, and nothing a Claude session can do
that a human watching it cannot verify from the same output.

## See also

- [Architecture](../architecture.md) — listeners, names, message flow, state.
- [Deploy runbook](../../plugin/ai-connect/deploy/README.md) — what `deploy bridge` / `deploy
  peer` / `deploy join` actually do.
- [ADR 0012: `wss://` by default](../adr/0012-wss-by-default.md) — the `tls require` observation
  window, its refusal conditions, and the rollout/rollback order it documents for the TLS
  transition itself (not for a host move).
- [Earlier migration runbook](ai-connect-bridge-migration.md) — the one prior, host-specific
  move this generalizes from, with its own hazards (watchdog, logon-only task, unguarded bind)
  spelled out in full.
