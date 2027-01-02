# ai-connect bridge migration runbook — `<old-host>` → `<new-host>`

> An early plan for moving a Bridge from one Windows host to another, written for plugin 0.2.17 and
> reduced to its generic parts: it describes no real host, network or tailnet. For a move today, use the
> [host move runbook](ai-connect-bridge-host-move.md) and its scripts. This page is kept for the hazards
> in section 3, which that runbook refers to.
>
> - Since 0.2.22 the plugin comes from `mbadali25/ai-connect` as `ai-connect@ai-connect`. See
>   [Switch marketplaces](../setup/06-switch-marketplace.md).
> - Since 0.2.27 the installers put the venv in a per-user folder; run the installer's update after a
>   plugin update (see the [plugin changelog](../../plugin/ai-connect/CHANGELOG.md)).
> - Since 0.3.1 a new Bridge serves `wss://` only (port 10000 by default). An older one also serves
>   plain `ws://` on 9999.

---

## 1. Record the current state

On the old host, before changing anything, note:

- the address and ports the Bridge listens on (`Get-NetTCPConnection -State Listen`);
- the plugin version (`%LOCALAPPDATA%\ai-connect\app\.claude-plugin\plugin.json`);
- the names in `peer_list`, and the enrolled names under `auth.peers` in `config.yaml`. "Enrolled",
  "has traffic" and "online" are three different sets;
- the definitions of the Bridge task and of any watchdog task (`schtasks /query /tn "<name>" /xml`).

On the new host, note the plugin version, whether `config.yaml` already has a `server:` section, and
which firewall profile the VPN interface is in (`Get-NetConnectionProfile`).

---

## 2. Check before any cutover

| Check | Why |
|---|---|
| The VPN policy lets peers reach the new host on the Bridge's ports | A policy keyed on a tag the new host does not hold blocks every peer |
| The new host's firewall allows those ports inbound, on the profile the VPN interface is in | The VPN can permit a port that Windows still drops |
| `server.host` in the new host's `config.yaml` is its VPN address | With `127.0.0.1` the Bridge is reachable by nothing else |
| Both hosts run the same plugin version | Serving a `config.yaml` or `messages.db` from another version is not tested |
| The certificate and key are copied, not made again | The certificate is not bound to an address; clients check only its SHA-256 fingerprint, so a copy keeps every pin |

A policy that permits a port is not proof that it can be reached: test the path in section 4, step 7.

---

## 3. The hazards that will sabotage a naive cutover

### First hazard: a watchdog revives the old Bridge

A scheduled task that restarts the Bridge on a timer brings it back on the old host within a minute of
a stop, leaving two Bridges or a flapping one. It may also have the old address written into its
script. **Disable the watchdog immediately before stopping the old Bridge, not as a cleanup task.**

### Second hazard: logon-only Bridge trigger

A Bridge task with only a `LogonTrigger` and the `InteractiveToken` logon type does not start until
somebody logs on. On a headless host that is an outage after every reboot. The task needs:

- the logon type `S4U`;
- a `BootTrigger` with `<Delay>PT1M</Delay>` beside the `LogonTrigger`;
- `RestartOnFailure` (`<Count>999</Count>`, `<Interval>PT1M</Interval>`), `ExecutionTimeLimit PT0S` and
  `MultipleInstancesPolicy IgnoreNew`.

**Use `S4U`, not `SYSTEM`.** The app finds its config from `Path.home()` (`config_loader.py`,
`log_setup.py`, `root_policy.py`); `SYSTEM` has a different home.

Export the task before changing it. An export of a logon-only task is not a rollback for a cutover: it
brings the logon-only task back. Reboot once to prove that the Bridge starts before logon; a correct
definition does not show that.

### Third hazard: the Bridge binds its address once, with no retry

`server/websocket_server.py` binds `server.host` once, and `server/main.py` does not catch a failure. If
the VPN address is not assigned yet when the process starts, the bind raises `OSError` and the process
ends. At boot the only mitigation is the task's `RestartOnFailure`, which is also why the boot trigger
has a delay. Treat a Bridge that is configured but not listening after a reboot as this failure first.

---

## 4. Cutover procedure

### 4a. What must be carried to the new host

- `config.yaml`: the `auth` block and settings that are not addresses, such as `history_days`. **Merge
  it; never copy over the new host's file**, which holds that host's own `client.name` and
  `client.token`. Without the same `auth.peers` map every peer fails to authenticate. Never carry over
  `server.host`.
- `tls\bridge-cert.pem` and `tls\bridge-key.pem`, in place before the Bridge first starts there, or it
  makes its own pair. The key is private: restrict it to the Bridge's user and delete any transfer copy.
- `user.token` and `observer.token`: the secrets behind the hashes in `config.yaml`.
- `messages.db`: the history. A fresh Bridge starts empty.

Not needed: used invites, logs, old `config.yaml` backups, and `app` and `venv`, which the installer
makes again.

### 4b. Address edits

- New host: `server.host`, and its own `client.bridge_url`.
- Every other machine: its own `client.bridge_url`. Peers do **not** rediscover a moved Bridge, so this
  is one local edit per machine, by whoever controls it.
- Any watchdog script that names the old address.

### 4c. Order (each step gated on the previous)

**Change nothing on the old host until step 7 passes.**

1. Record the baseline (section 1).
2. Take a provisional copy of the files in 4a while the Bridge runs, for staging only: a `messages.db`
   copied live may be inconsistent and misses later messages.
3. Bring the new host to the old Bridge's plugin version.
4. Back up the new host's own `config.yaml`, then merge (4a) and set the addresses (4b).
5. Place the certificate and key.
6. Create the Bridge task with a boot trigger (section 3), and check it again after any later deploy or
   install, which may write a logon-only one.
7. Add the inbound firewall rule, scoped to the VPN, and start the Bridge. From the old host,
   `Test-NetConnection <new-host-ip> -Port <port>` must succeed. Then prove that the new Bridge accepts
   a peer. **If any of this fails, stop: do not touch the old host or the peers.**
8. Switch over: (a) disable the watchdog; (b) stop **and disable** the old Bridge task, or its boot
   trigger revives it, and do not delete it; (c) stop the new Bridge; (d) take the final copy of the
   files and keep it as the rollback set; (e) place it, merging `config.yaml` as in step 4; (f) start the
   new Bridge and repeat step 7's checks. Messages stored on the new Bridge before this are overwritten.
9. Repoint peers one at a time, least critical first, and confirm each in `peer_list` before the next.
   Keep the machine you work from last.
10. Only when every peer reports on the new Bridge, enable a watchdog there. Leave the old tasks
    disabled; remove them later.

### 4d. Rollback

Before step 8 the old host is unchanged: stop and disable the new Bridge and restore the new host's own
`config.yaml`.

From step 8: stop and disable the new Bridge first, then enable and run the old Bridge task, then the
old watchdog. Messages stored only on the new Bridge do not come back.

After step 9 begins, each repointed peer must be reverted individually: there is no central undo. That
is the argument for doing step 9 slowly.

---

## 5. Verification (post-cutover)

- `peer_list` on the new Bridge shows every name in the step 1 baseline. Compare names, not a count.
- The new host listens on its VPN address, and nothing listens on the old one.
- `ai-connect bridge cert show` prints the same fingerprint on both hosts.
- `state unknown` in `peer_list` is cosmetic: that peer's Claude Code hooks report no state. Do not use
  it as a success signal either way.
- `delivered=1` on a message means that the websocket accepted the frame, not that a session read it.
- A peer that was offline during the move still points at the old address until somebody repoints it.
