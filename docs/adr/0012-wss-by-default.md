# 12. `wss://` by default: new installs in 0.3.1, the plain port closed per Bridge on evidence

**Status:** accepted, 2026-12-28 (proposed 2026-12-22). Ticket: CLDDEV-272, item 6.
**Decided by:** the owner.
**Supersedes:** the announcement, made with 0.2.15, that **0.3.1 serves `wss://` only**. Under this ADR,
0.3.1 does not do that: an existing Bridge keeps serving `ws://` until its operator closes it.

Read at ai-connect 0.2.31. Paths are under `plugin/ai-connect/`. Nothing here was run.

**Built in 0.2.59:** the section 2 writers `deploy bridge`, `deploy peer`, `deploy join`, `deploy invite` and
`setup peer` (the new-config refusal ships now, not at 0.3.1), and the stale-pin-on-restore fix. Still open:
`installer.py config`, `ai-connect join`, `config.yaml.example`, the install scripts and `required: true` for
new servers. The "current code" descriptions below are of the code before 0.2.59.

**Built in 0.2.61:** `installer.py config --client` (`--fingerprint`, `--plain`, `--port`), `ai-connect join`
(`--plain`), `config.yaml.example` (an empty `bridge_url`, the `wss://` lines as comments) and the install
scripts' options. Still open: `required: true` for new servers.

**Built in 0.3.1:** `required: true` in a new server config (`installer.py config --server`, `deploy bridge`), and
the texts that said 0.3.1 serves `wss://` only. One addition to section 2: `deploy bridge --unpin` on a machine with
no config is an explicit opt-out; its config is written without the key, so both listeners open and its own peer is
on `ws://`. Nothing of section 2 is left open. Closing a running Bridge (rollout steps 2 to 6) is its operator's.

## Notes at acceptance (2026-12-28)

- **Acceptance does not turn on required TLS.** It changes no code, config or listener. A Bridge closes `ws://`
  only when its operator runs `bridge tls require` (section 4) or sets `server.tls.required: true`. The default for
  new installs (section 2) is not built yet.
- **The Bridge moved hosts on 2026-12-28** and kept the same certificate, so existing pins stay valid.
- **Known defect: a host-move restore can leave the new host's own peer with a stale pin.** Read from the code at
  0.2.56, not reproduced.
  - The restore replaces `tls/` with the old Bridge's, but re-pins the new host's own peer only when the backup has
    `server.tls.required: true` (`deploy/bridge_move_config.py`, `pin_client_if_tls_required`). Without it,
    `client:` is left as it is, and a later `deploy bridge` keeps the fingerprint it finds.
  - A fresh `deploy bridge` does **not** reach this today: it writes its own peer back to `ws://`.
  - It can be reached when that peer was pinned before the restore, to the new host's own certificate (a new server
    config written by `installer.py config`, or `ai-connect pin`). The pin then no longer matches, and the client
    does not send its token.
  - The `deploy bridge` change in section 2, which keeps the peer pinned, would make the move runbook's "deploy
    bridge, then restore" order reach it. That change needs the fix too: re-pin whenever the local peer is pinned,
    not only with `required`.

## Context

TLS with a pinned certificate has existed since 0.2.15. Plain `ws://` is still the default in these places:

| Where | What it does today |
|---|---|
| `config_loader._tls_settings` | `server.tls.required` defaults to false, so the Bridge serves `ws://` (`server.port`, 9999) and `wss://` (`server.tls.port`, port + 1) |
| `installer.write_config`, client path | writes `ws://`; the person has to run `ai-connect pin` afterwards |
| `installer.write_config`, server path | already pins the Bridge's own peer over `wss://` (`pin_own_bridge`) |
| `deploy/config_tool.py` `cmd_bridge` | writes `ws://`, on purpose in the transition release, also over that pin on a config it has just created; a pin set on an existing config is kept |
| `deploy.py` `client_endpoint` | `ws://` on 9999 unless `--fingerprint` is given or the machine is already pinned |
| `ai_connect_cli` `join --token-file` | `ws://` with a warning when there is no `--fingerprint` and no held pin |
| `ai_connect_cli` `bridge invite` | already carries the fingerprint and `wss://` port; `--plain` opts out |
| `config.yaml.example` | `client.bridge_url: ws://127.0.0.1:9999` |
| `ai_connect_cli` `pin` | refuses a certificate mismatch only. When the check cannot be made (port closed, timeout, no TLS there) it still writes `wss://` and exits 0 (CLDDEV-303; fixed in 0.2.34, section 3) |
| `install.sh`, `install.ps1`, `deploy.bridge_ports` | open 9999 and 10000 whatever `server.tls.required` says; `install.sh --update` adds the 9999 rule again |
| `deploy tailnet-setup --apply` | replaces the **whole** tailnet policy with `vpn/acl-template.hujson`, which grants `tcp:9999` |

The token travels in the handshake, so every `ws://` connection shows it to whatever can read the path. The VPN
is the only protection on that path.

Constraints:

- An unpinned machine holds no trust anchor. It cannot be moved to `wss://` without the fingerprint arriving
  from somewhere other than the connection it is meant to protect.
- Peers upgrade at different times, and some are offline for weeks.
- A closed port cannot tell the Bridge operator who is still trying to use it.
- The Bridge does not learn a client's version at registration.
- The 0.2.15 changelog, the logs, `config.yaml.example` and the docs all say **0.3.1 serves `wss://` only**.

## Decision

Change what gets **written** in 0.3.1. Do not change what an **existing** config **does**.

### 1. No implicit flip on an existing Bridge

The code default of `server.tls.required` stays false. A config without the key keeps the listeners it has today
after any upgrade: both, or `ws://` only where `server.tls.enabled` is false. This replaces the earlier "0.3.1
serves `wss://` only" announcement, and the changelog, warning texts and docs must say so. Removing the `ws://`
code is left to a later minor release, decided on field evidence.

A Bridge with `server.tls.enabled: false` has no `wss://` listener, so its peers cannot pin. To move it, set
`enabled: true`, restart (the certificate is made then) and follow the rollout order. `bridge tls status` says
this, and `bridge tls require` refuses there, `--force` included (`required` with `enabled: false` stops the
Bridge from starting).

### 2. Everything newly written is `wss://`

"Newly written" means no real `client.bridge_url` is held: no `config.yaml`, no client section, or only the
example's placeholder values. There, `ws://` needs an explicit `--plain` and is never the result of an omitted
argument.

- A **new Bridge config** (`write_config(server=True)`, `deploy bridge`) is written with
  `server.tls.required: true`. It has no peers yet, so nothing can break.
- `deploy` must move to `wss://` in 0.3.1. For `deploy bridge` that means a new config keeps the fingerprint
  `pin_own_bridge` wrote instead of going back to `ws://`, but not its URL: `write_config` pins it on the default
  port (10000), and `deploy bridge --port` sets `server.port` afterwards. The `wss://` port is taken from the final
  server settings (`server.tls.port`, else `server.port` + 1). This must land in the same change as
  `required: true`, or a new Bridge locks out its own peer.
- A **new client config** asks for the fingerprint (`--fingerprint`), default port 10000. With none it stops and
  names the two ways forward: a join code, or `--plain` (only for a Bridge that has no TLS listener).
- `installer.py config`, `deploy peer`, `deploy join`, `setup peer` and `ai-connect join` (code and
  `--token-file`) follow the same rule and gain `--plain` (and `--fingerprint` where they lack it).
- A join code without a fingerprint (`bridge invite --plain`, a Bridge with TLS off, or a Bridge from 0.2.6 to
  0.2.8) is not by itself an opt-out on the new machine: a new config also needs `join --plain`. The refusal comes
  before the code is redeemed, so the code is not spent.
- `--plain` never removes a pin. On a machine that holds one it is refused; only `--unpin` or `ai-connect unpin`
  drops a pin.
- `deploy bridge` prints the peer command with `--fingerprint` and the `wss://` port filled in (the fingerprint
  is public).
- `config.yaml.example` shows `wss://` and `bridge_fingerprint`.
- Both halves of each matched pair change together.

A rerun on an existing unpinned config keeps `ws://`, prints the warning and the `ai-connect pin` command, and
succeeds.

**`aic1` invites and `setup peer`.** An invite carries `name`, `bridge`, `port` and a one-off Tailscale key, no
fingerprint, and `deploy join` uses the key before it writes the client config.

- `deploy invite`, run on the Bridge machine, adds `fingerprint` and `tls_port`. `v` stays 1 and `port` stays the
  `ws://` port, so an older joiner reads the invite as it does today. Run elsewhere, it has no certificate to
  read and says that the joiner will need `--fingerprint`.
- `deploy join` settles the transport (the invite, `--fingerprint`, a held pin or `--plain`) **before** it
  installs or joins anything. With none, or with two fingerprints that differ, it stops: the key is not used, the
  invite file stays and nothing is written.
- `setup peer` gains `--fingerprint` and `--plain`, passes them to `deploy peer` / `deploy join`, and checks the
  `wss://` port in its tailnet check when the machine is pinned.

### 3. Existing unpinned machines move with `ai-connect pin`

`pin` changes in one respect: it writes only after the certificate check **succeeds**. An unreachable port, a
timeout or a failed handshake leaves `config.yaml` as it was and exits non-zero, as a mismatch already does.
`--offline` still writes without checking. This part is done in 0.2.34 (CLDDEV-303). 0.2.35 (CLDDEV-304) applies the
same rule to `deploy peer`, `deploy join`, `setup peer` and `join --token-file` (pinned or `--unpin`). Also built:
the transport record and `bridge tls status` of section 4 (0.2.36),
`bridge tls require` / `allow-plain` (0.2.37, tightened in 0.2.38),
and `ai-connect unpin` with `pin` named in `peer_status` (0.2.56). For the section 2 writers and what is still open,
see **Built in 0.2.59** above.
`ai-connect status` and `peer_status`
name `pin` for an unpinned machine. The fingerprint comes from `bridge cert show` on
the Bridge, over a channel the operator trusts.

A new join code also works and carries the fingerprint: `bridge revoke`, `bridge invite`, then `join --force` on
the peer (it already holds a token, so `join` refuses without `--force`). Old codes without a fingerprint work
against an existing Bridge until it closes the port, subject to the `--plain` rule above. A Bridge with
`required: true` already refuses `invite --plain`.

### 4. The Bridge closes `ws://` when the operator says so, with evidence

**What is recorded.** A table in its own database beside the message store (`messages-transport.db`, so these
writes and the messages' never wait for each other), one row per credential: each enrolled name (its sessions
and watchers count under it), the shared token, the observer token and the user token. Each row holds the last
transport and its time, the last time `ws://` was seen, and how many `ws://` connections are open now. The Bridge
writes it at handshake, join redemption and close, and zeroes the open counts when it starts. Names, counts and
times only, never tokens or hashes. Revoking or replacing a token clears its row.

- `ai-connect bridge tls status` lists each row as `tls only`, `plain <date>`, `plain, connected` or `never
  seen`. Holders of the shared token cannot be told apart, nor can several machines using one observer or user
  token, and the output says so.
- `ai-connect bridge tls require` sets `server.tls.required: true` with an atomic write. It refuses while any of
  these holds:
  - a row's **last** transport was `ws://`, however long ago;
  - a row has an open `ws://` connection, however old;
  - a row was seen on `ws://` in the last 14 days;
  - an enrolled name was never seen on either transport (an unused observer or user token does not count);
  - `auth.allow_shared_token` is true and the shared token was ever seen on `ws://`: one holder on `wss://` says
    nothing about the others. Turning the shared token off ends this;
  - the observer or user token was ever seen on `ws://`. Either may be copied to several machines, so it has the
    same blind spot as the shared token. Replacing the token clears its row.
- `--force` overrides these and lists who will be cut off. `bridge tls allow-plain` sets the key back. Both say
  that a restart is needed.
- The 14 days count from the first start that records them; before that the command refuses without `--force`.
- Added in 0.2.37, because the record can miss `ws://` use: `require` also refuses while a write is noted as lost,
  and while an enrolled name has not connected since the Bridge's latest start (a token replaced while it was
  stopped, an older Bridge in between, or writes a killed one lost). Shared, observer and user tokens are not held
  to this.
- Added in 0.2.38: `require` refuses unless the Bridge is running (it holds a lock on `messages-transport.lock`),
  so that old records, and the row of a token replaced while it was stopped, do not pass. "Since the latest start"
  is kept by the database, not compared by clock. It also refuses while a pending join code is plain or may be, or
  the invite store cannot be read.
- Fixed in 0.2.41: `require` looks for the running Bridge before it reads the records, reads them as one snapshot,
  and two looks at once do not see each other as a Bridge. A Bridge that could not take the lock tries again.

**The port must then stay closed.**

- `install.sh`, `install.ps1` and `deploy` (`bridge_ports`) take the ports from the config: `server.tls.port`
  only with `required: true`, `server.port` only with TLS off, both otherwise. This covers install, update and a
  new Bridge, which is `required: true` from the start. Narrowing the list is not enough to remove an old rule:
  - `deploy bridge`: `_firewall_rule` removes its stale rules only with ufw. With netsh it treats a rule that
    holds every wanted port as already correct, extra ports included, so it must also replace a rule whose ports
    differ from the list. With firewalld it only adds, so it must remove the `server.port` rule explicitly (and
    reload), or print the command that does.
  - `deploy uninstall` (`remove_firewall`) finds firewalld rules by the ports in `bridge_ports`, so it must still
    check `server.port`, whatever `required` says.
  - `install.ps1` changes its existing rule only when the `wss://` port is missing from it, so a rule with extra
    ports counts as correct. It must set the rule's ports to the list above (`Set-NetFirewallRule`) whenever they
    differ. `install.sh` only adds rules, so it prints the command that removes an old 9999 rule.
- `deploy tailnet-setup --apply` replaces the whole tailnet policy, and one policy serves every Bridge in the
  tailnet. It therefore keeps `tcp:9999` if the current policy grants it and drops it only with `--close-plain`
  (once every Bridge is closed). `--keep-plain` adds it. A policy with no Bridge grant yet gets 10000 only,
  unless this machine's Bridge serves `ws://`. The tests block follows the same choice. A file given with `--acl`
  is applied as written. The template keeps 9999 for people who paste it by hand, with a corrected comment.

  *Amended 2026-12-28 (0.2.57, CLDDEV-272):* "a policy with no Bridge grant yet gets 10000 only, unless this
  machine's Bridge serves `ws://`" is not what was built. Such a policy keeps `tcp:9999` too, because `deploy`,
  `peer` and `join` still write `ws://`. It goes without only with `--close-plain`, or when this machine's Bridge
  (not looked at with `--device`) has `server.tls.required: true`.

  *Amended 2026-12-28 (0.2.60):* the reason above is out of date. Since 0.2.59, `deploy peer` and `deploy join` write
  `wss://` for new machines. A fresh policy still keeps `tcp:9999` because peers set up before 0.2.59, or with
  `--plain`, are on `ws://`, and because the writers still open (`installer.py config`, `ai-connect join` without a
  fingerprint) can still write `ws://`.

## Mixed versions

| Bridge | Peer | Result |
|---|---|---|
| existing, upgraded to 0.3.1 | any, unpinned | works over `ws://`, as today |
| existing, `server.tls.enabled: false` | any, unpinned | `ws://`, as today; pinning needs TLS turned on first |
| existing, upgraded | 0.2.15 or later, pinned | `wss://` |
| new 0.3.1 (`required: true`) | 0.2.15 or later, with a fingerprint or join code | `wss://` |
| new 0.3.1 | 0.2.15 or later, installed without a fingerprint by pre-0.3.1 scripts | cannot connect; run `ai-connect pin` |
| new 0.3.1 | `deploy join` or `setup peer` from before 0.3.1, with an invite | joins the tailnet, then cannot connect; run `ai-connect pin` |
| any with `ws://` closed | before 0.2.15 | cannot connect; upgrade the peer |
| before 0.2.15 (no TLS) | new 0.3.1 peer | needs `--plain`; upgrade the Bridge instead |

The watcher hooks run from the plugin directory, but the MCP server and services run from the installed runtime
copy. A plugin update alone therefore leaves a machine on mixed code until `install.sh --update` /
`install.cmd -Update` (or the `deploy` command) is run. Transport comes from config, so both halves agree.

## Rollout order

1. **Release 0.3.1.** Version bump and changelog; no listener changes on any existing install.
2. **Bridge first:** upgrade, restart, check that the log names both listeners and that `bridge cert show`
   works. Make sure `tcp:10000` is in the tailnet policy and the firewall.
3. **Peers, one at a time:** update the plugin, run the installer update, `ai-connect pin <fingerprint>`, restart
   sessions, check `ai-connect status`. Include the Bridge's own peer and any observer or HTTP MCP client.
4. **Rotate the tokens** that crossed `ws://`, each machine after it is pinned, so that the new token only travels
   over TLS. Pinning alone does not make an old token safe.
   - A peer: `bridge revoke --name N`, `bridge invite --name N`, then `ai-connect join --force` there.
   - A peer with its own token (`deploy join`): revoke it, delete its own-token file, run `deploy join` again
     and enrol the new hash.
   - Observer and user: `installer.py observer-token` and `user-token`, then copy to wherever they are used.
   - Shared token: give each machine its own token and set `auth.allow_shared_token: false`.
5. **Watch** `bridge tls status` for at least 14 days.
6. **Close:** `bridge tls require`, restart the Bridge, check each peer, remove the 9999 firewall rule, and, when
   every Bridge in the tailnet is closed, `deploy tailnet-setup --apply --close-plain` (or edit the policy by
   hand).

A new deployment skips steps 2 to 6: it starts on `wss://`.

## Rollback

Order matters: the Bridge listens on `ws://` again first, then peers are unpinned.

- **Bridge:** `bridge tls allow-plain` (or `server.tls.required: false`) and restart. Reopen 9999 in the firewall
  and, if it was removed, in the tailnet policy (`--keep-plain`). Certificate and tokens are untouched, so pinned
  peers stay on `wss://`.
- **One peer:** new command `ai-connect unpin [--port N]`. It writes `ws://` to the same host (default port: the
  `wss://` port minus 1), removes `client.bridge_fingerprint` and keeps the token, so it works however the
  machine joined. Like `pin`, it writes only if the port answers, unless `--offline`. Restart the sessions. The
  existing `--unpin` options need a token at hand (`deploy peer`), or a token file plus `--bridge`, `--name` and
  `--force` (`join --token-file`); a peer joined by code has no token file.
- **Downgrade to 0.2.15 - 0.2.35:** reads the same config keys, including `required`. The new database is not opened, and
  `ws://` use while the older Bridge runs is not recorded.
- **Downgrade below 0.2.15:** that code does not read the pin and accepts only `ws://`, so it refuses a `wss://`
  `client.bridge_url` (read in the old repository's source, not tested). Run `ai-connect unpin` **before**
  downgrading; afterwards the two keys have to be edited by hand. A downgraded Bridge serves `ws://` only, so
  unpin every peer first.
- A token that crossed `ws://` again after a rollback needs rotating again (rollout step 4).

## Alternatives rejected

- **Flip the default to `required: true` in 0.3.1,** as announced. Every unpinned peer drops at the next Bridge
  restart, and the operator has no list of them beforehand.
- **Auto-pin from the `ws://` session** (the Bridge sends its fingerprint and the client stores it). Anyone able
  to read or alter that path can supply their own, and the client would then trust it permanently.
- **Try `wss://`, fall back to `ws://`.** A downgrade anyone on the path can force; 0.2.15 refuses it on purpose.
- **One port for both,** sniffing the first byte. Rejected in 0.2.15: it hides client addresses from the logs and
  the join rate limit.

## Consequences

- Existing deployments stay exposed until their operator runs step 6. This is the cost of breaking nobody; the
  `plaintext_listener` warning at each start stays.
- New scripted installs that pass no fingerprint, and new machines given a code without one, now fail and need
  `--fingerprint` or `--plain`. This goes under "Before you upgrade".
- Two listeners and `ws://` code stay for at least one more release.

## Test list

Must-allow and must-refuse cases, in `tests/` and `vpn/tests/`, on throwaway fixtures.

Listeners and config:

1. A config without `tls.required` opens the same listeners as before, with `tls.enabled` true and false.
2. A new server config has `required: true` and opens no `ws://` listener (installer and `deploy bridge`).
3. An existing server config is not given the key by a rerun of the installer or deploy.
4. A new `deploy bridge` leaves its own peer on `wss://` with the pin (`test_bridge_happy_path` expects `ws://` today and changes with it). With `--port 8000` the URL is on 8001, not 10000.

Writers, each of installer, `deploy peer`, `deploy join`, `setup peer`, `join` (code and `--token-file`):

5. New config with a fingerprint: `wss://` on 10000.
6. New config without one: refused, nothing sent or written, no code or key used.
7. New config with `--plain`: `ws://` and a warning. `--plain` with `--fingerprint` is refused.
8. Existing unpinned config, rerun: stays `ws://`, warns, exits 0.
9. Existing pinned config: pin kept, `--plain` refused; a half pin refused.
10. A join code with a fingerprint gives `wss://`; a plain code works against a two-listener Bridge with
    `--plain` or an existing unpinned config.
11. An invite with a fingerprint gives `wss://`; an invite without one is refused for a new config before the
    Tailscale key is used; the older decoder accepts a new invite.

Migration and readiness:

12. `pin` moves `ws://`:9999 to `wss://`:10000; a mismatch, a closed port and a port without TLS each leave the
    file unchanged and exit non-zero; `--offline` writes.
13. `unpin` moves back to `ws://`, keeps the token, and leaves the file unchanged when the port does not answer.
14. Transport records: written for plain, TLS, join and close; none for a refused token; no token or hash stored.
15. `tls require` refuses on a last transport of `ws://` older than 14 days, on a `ws://` connection open longer
    than 14 days, on recent plain (also when the last connection was TLS), on a never seen name, on shared,
    observer and user `ws://` use, with TLS off, and before 14 days of records; allows when none applies;
    `--force` lists who is cut off; `--dry-run` writes nothing.
16. `allow-plain` reopens `ws://` after a restart and a pinned peer still connects.
17. A pinned client facing a closed or wrong `wss://` port never sends anything over `ws://`.

Ports:

18. Installer update and `deploy bridge` open no 9999 with `required: true`, only 9999 with TLS off, both
    otherwise. With `required: true`, an old 9999 rule is removed (firewalld: or its removal command printed),
    and `deploy uninstall` still finds and removes one left behind. On Windows, an existing rule for 9999,10000
    with `required: true` ends as 10000 only, after `deploy bridge` and after `install.cmd -Update`.
19. `tailnet-setup` keeps a granted 9999, drops it only with `--close-plain`, and adds none to a fresh policy.
    *Amended 2026-12-28 (0.2.57):* a fresh policy keeps 9999, unless `--close-plain` or this machine's Bridge has
    `server.tls.required: true` (see the amendment in section 4).

Packaging and docs:

20. `.sh` / `.ps1` pairs take the same new options; README parity test passes.

Not coverable by tests, to check on real machines: a two-machine upgrade over a tailnet, Windows scheduled
tasks and Linux units after `required: true`, macOS peers, and the firewall and ACL removal.
