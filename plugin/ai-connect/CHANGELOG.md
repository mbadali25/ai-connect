# Changelog

## [0.4.11] - 2027-01-02

### Fixed

- CLDDEV-407: an idle session could be left without a watcher until its next turn. A connected watcher whose
  connection dropped on its side only exited when another watcher held the retry lock, although that one,
  turned away by the dead connection, was about to give up too. It now waits up to about 90 s for the lock.
  The same holds for a watcher whose refused token is accepted again. A new watcher still exits at once.
- The comment on the longest join code no longer says that every join is plain HTTP.

## [0.4.10] - 2027-01-02

Tests only: the docstrings of two test modules name their ticket alone. No behaviour change.

## [0.4.9] - 2027-01-01

### Fixed

- CLDDEV-407: while the Bridge is down, watchers no longer pile up, one per turn end. One watcher per
  session keeps trying (a lock file, as for a refused token) and wakes the session once the Bridge is
  back; it no longer exits on a handshake the restarting Bridge breaks off.
- A watcher started with a `session-tokens/<name>.token` keeps that token when the file is gone or
  unusable at a re-read, instead of taking the machine's `client.token`. The MCP client's re-read does the
  same.
- On Windows only a lock held by someone else counts as held. Another failure to lock is raised, so a
  watcher retries without the lock, as on Linux and macOS, instead of exiting as if another one ran.
- A watcher whose connection dropped on its side only no longer exits when the Bridge, still holding the
  dead connection, answers `already_watching`: once it has had to retry, it asks again every 5 s for about
  90 s before it leaves the session to the other watcher.
- The retry lock now covers the certificate pin, so a watcher left with the old pin does not stop one with
  the corrected pin. A watcher waiting after a refused token and one retrying a Bridge that is down have
  separate locks, so the first no longer stops the second (at most two watchers per session).
- `ai-connect` and the installer print a message, not a traceback, when the config lock cannot be taken.

## [0.4.8] - 2027-01-01

CLDDEV-262: private details replaced with placeholders. No behaviour change.

### Changed

- Real machine names, session and project names and one VPN subnet in the documentation, examples, a
  docstring and test fixtures are now placeholders or made-up values.
- The security policy, setup pages and `switch-marketplace` recovery text no longer say the repository is
  private. HTTPS cloning needs no sign-in; SSH still needs a GitHub key.

## [0.4.7] - 2027-01-01

CLDDEV-326: two low review notes on 0.4.4, and `TODO.md` refreshed.

### Fixed

- The `bridge-move backup` note about an unchecked `config.yaml` says whether there is no venv here or the
  check ran and gave no answer (for example, timed out).
- The by-hand check command of `bridge-move restore --dry-run` quotes each path literally for its shell
  (PowerShell on Windows, sh elsewhere), so a path with a `$` is not expanded.

## [0.4.6] - 2027-01-01

### Fixed

- CLDDEV-426: the Bridge answers a `history_all` request whose `since` or `before` is not a string with an
  error and keeps the connection. A list or an object used to drop the observer's connection, and a number
  was compared with the stored times. The error for such a `since` says it must be a string.
- CLDDEV-426: the Bridge refuses a `watch` request whose `since` is neither a string nor absent or null,
  before it registers the watcher, and keeps the connection. A list, an object or a very large number used to
  be answered `watching` and then drop the connection, and other numbers and booleans were compared with the
  stored times.

## [0.4.5] - 2027-01-01

### Fixed

- CLDDEV-407: the watcher no longer exits when the Bridge refuses the token, which left an idle session
  never woken. It retries at the client's increasing intervals (up to ten minutes), reads the corrected
  token by itself and then wakes the session as usual. One watcher per session does the retrying.

## [0.4.4] - 2027-01-01

CLDDEV-326: the four low review notes on the 0.3.3 release.

### Fixed

- A `bridge-move restore` whose merge step times out says so again, not only `failed (exit 124)`.
- A `restore --dry-run` whose check times out or crashes no longer suggests `deploy bridge`, which would not
  help; it says what happened and how to run the check by hand.
- The Bridge's `auth:` check no longer takes time that grows with the square of the number of peers when it
  refuses nothing.
- `deploy list` does not quote an `auth.peers` key whose digest is mistyped under a role, as `bridge list` does
  not. The mistyped value itself is still not passed to `deploy`.
- The command a `restore --dry-run` gives for running the check by hand can be pasted into PowerShell as
  it is on Windows.

## [0.4.3] - 2027-01-01

### Fixed

- CLDDEV-427: YAML errors during startup and config reload now report the error type and
  location without exposing tokens from config.yaml in logs or tracebacks.

## [0.4.2] - 2027-01-01

### Fixed

- CLDDEV-407: after the Bridge refuses a token, the client retries at increasing intervals of up to
  ten minutes and picks up a corrected token automatically. A temporary refusal no longer leaves
  the session offline until restart. A token that is not a legal header value is no longer written
  to the log or to error output.

## [0.4.1] - 2026-12-31

CLDDEV-408: low review notes on the `auth.allow` release.

### Changed

- The Bridge refuses a `message` or `user_send` whose `content` is not a string, with an error reply. An absent
  `content` is still sent as empty. Numbers and `true`/`false`, which it used to pass on, are refused too.
- A stored `context` nested deeper than a frame may be (32 levels) is handed out as `null`. Only rows written
  before 0.4.0 can hold one.

### Fixed

- A deeply nested stored `context` no longer drops the connection of the peer reading it.
- `content` that is `null`, `NaN`, an object, a list or a huge integer no longer drops the sender's connection.
- The hint of a refused `add-peer`, `approve` or `enrol` printed a literal `{name}` in one command.

### Documented

- `deploy bridge --peer` is refused for a new name with no `auth.allow` entry while some peer is restricted
  (since 0.4.0). It has no `--unrestricted`; README says what to run instead.

## [0.4.0] - 2026-12-30

CLDDEV-406: restrict a peer that is not yours to the names you list.

### Added

- `auth.allow`: per restricted peer, the only names it may see and reach, enforced by the Bridge on every
  path and in both directions. Peers without an entry behave as before among themselves. Details and what a
  restricted peer can still do: `SECURITY.md`.
- `ai-connect bridge allow --name <peer> --to <name> | --none | --remove`; `bridge list` shows restrictions.
- A new table `restricted_peers` in the message store: a restricted peer reads nothing stored under its name
  from before it was restricted with its current token.
- A refused send gets error code `not_allowed`. Clients of earlier versions show it like any refusal.

### Before you use it

- Upgrade the Bridge first: an older Bridge ignores `auth.allow`.
- A `config.yaml` with a malformed `auth.allow` is refused whole. So is one with a key under `auth:` the Bridge
  does not know, a top-level `allow:`, or a key written twice under `auth:`. Check yours before upgrading:
  the known keys are `peers`, `allow`, `allow_shared_token`, `token`, `observer_token_sha256` and
  `user_token_sha256`.
- While any peer is restricted, `bridge invite` and `bridge token` refuse a name with no entry unless
  `--unrestricted`. So do `deploy add-peer`, `approve` and `enrol`.
- `bridge revoke --before-reissue` refuses, changing nothing, when the invite after it would be refused; the
  token rotation scripts use it.
- A client from before 0.4.0 does not see restricted peers in `peer_list` (they are listed apart so that no
  short name is matched to one). Update clients that must see them; a full name still sends.

### Hardened

- A message nested deeper than 32 levels, a `status` or `detail` that is not a string, and a `type` that is
  not a string are refused; status and state detail are cut to 500 characters.
- A restricted peer has at most 16 sessions at once; the peer list is cut to fit one frame.
- A connection watches at most 64 names, each a valid session label; names no longer watched are forgotten.
- Unpaired surrogates in peer-supplied strings and stored rows are replaced; one could end a listener's MCP
  server. A `history` request whose `peer` is not a name is refused instead of dropping the connection.

### Fixed

- Functions that write `config.yaml` or the message database resolve the default path when called, not at
  import.
- Tests cannot write this machine's real `~/.config/ai-connect` or `%LOCALAPPDATA%\ai-connect`
  (`tests/netguard/homeguard.py`).

## [0.3.3] - 2026-12-29

CLDDEV-326: low review notes on the `bridge-move` and `auth.peers` changes.

### Changed

- `bridge-move restore --dry-run` now fails when it cannot check the merged `config.yaml` (no venv, or the check
  did not run). It exited 0 with a note.

### Fixed

- A `bridge-move restore` whose merge step fails unexpectedly no longer repeats that step's last line, which
  could quote `config.yaml`. It gives the exit code.
- A refusal that numbers an `auth.peers` entry of the merged `config.yaml` says how the entries are counted.
- `config_tool.py inspect`: `role_sha256` holds 64-hex values only, so a hand-made token written where a digest
  belongs is left out. A raw token of 64 hex digits looks like a digest and stays.
- An `auth.peers` key is not quoted when its value is the key's own SHA-256 mistyped (16 hex digits of it in a
  row are left), since the key is then a token.
- An `auth.token` holding a lone surrogate is refused by name. `ai-connect bridge list` ended in a traceback.

## [0.3.2] - 2026-12-29

CLDDEV-272: on a Bridge machine, taking the pin off no longer locks out the Bridge's own peer.

### Fixed

- Where `config.yaml` has `server.tls.required: true`, `ai-connect unpin`, `ai-connect join --unpin` (join code
  or `--token-file`) and `deploy peer` / `deploy join --unpin` are refused and write nothing, as
  `deploy bridge --unpin` already was. `--offline` and a `ws://` port that still answers (`bridge tls require`
  run, Bridge not restarted) are no way round it, and a join code is refused before it is redeemed.
  `ai-connect bridge tls allow-plain` and a Bridge restart come first.

## [0.3.1] - 2026-12-29

CLDDEV-272: ADR 0012, a new Bridge serves `wss://` only. It replaces the announcement made with 0.2.15
that 0.3.1 would serve `wss://` only everywhere: an existing Bridge does not change.

### Before you upgrade

- **Existing configs do not change**, on upgrade or on a rerun of the installer or `deploy`: a config
  without `server.tls.required` keeps the listeners it has.
- A **new** Bridge config has `server.tls.required: true`. Every peer of that Bridge needs the certificate
  fingerprint (or a join code, which carries it): one set up with `--plain`, by pre-0.3.1 scripts without
  a fingerprint, or older than 0.2.15 cannot connect. `ai-connect bridge tls allow-plain` and a restart
  serve `ws://` again; run the installer or `deploy bridge` afterwards so the firewall opens its port.
- A host move onto a new machine takes the listeners from the backup. Run `deploy bridge` again after the
  restore, as the runbook says: it opens the `ws://` port the first run left out.

### Changed

- `installer.py config --server` and `deploy bridge` write `server.tls.required: true` into a config they
  create: no `ws://` listener, and the firewall rule opens the `wss://` port only. `config.yaml.example`
  is unchanged in this: it carries no `server.tls` key, and the code default stays `false`.
- `deploy bridge --unpin` on a machine with no config is the opt-out: the key is not written, both
  listeners open and the Bridge's own peer is on `ws://`.
- `deploy bridge --unpin` on a Bridge whose config has `server.tls.required: true` is refused and writes
  nothing: its own peer would be left with no listener.
- `installer.py add-peer` and the installers' closing lines say a new peer needs the certificate
  fingerprint.
- A `deploy bridge --dry-run` on a new machine previews the `wss://` port alone.
- The warnings, the plain-listener log line, the README, SECURITY.md and the setup pages no longer say
  that 0.3.1 serves `wss://` only.

## [0.2.65] - 2026-12-28

CLDDEV-326: no message prints an `auth.peers` key that can be a token.

### Fixed

- In an `auth.peers` mapping written backwards (`token: name`) the key is the token. The refusals of the
  config check, `bridge list` and `deploy list` no longer print it; they give the entry's position in the file.
  A key is still named when it is shaped like a peer name, holds no long run of hex and its value looks like a
  digest, so a mistyped digest still names its peer.
- A key whose SHA-256 is one of the configured token digests is never named, whatever it looks like.
- The "same token" refusal now says who holds it (peers by name or position, or the roles), never the token or
  its hash.
- A `client.bridge_fingerprint` that is not a SHA-256 is no longer quoted: it may be a token put under the
  wrong key.
- `deploy` and `bridge-move` no longer crash when stdout's code page (cp1252 for a Windows pipe) cannot write a
  path: the character is printed escaped.
- The `bridge-move` merge uses the same check as every other command, in place of its own copy, so it too never
  names a key that is a configured token.

## [0.2.64] - 2026-12-28

CLDDEV-326: review follow-ups to the `bridge-move` restore.

### Added

- `bridge-move backup` and `backup --dry-run` warn when restore would refuse the `config.yaml`. They still
  succeed, so a cutover with the old Bridge already stopped is not held up.
- `bridge-move restore --dry-run` now fails when the real restore would refuse the merged `config.yaml`.
- The host-move runbook says to use the Bridge venv's Python when PyYAML is missing.

### Fixed

- A refusal from the `bridge-move` merge no longer prints an `auth.peers` key that can be a token (a mapping
  written backwards); it names the entry by its position.
- The "same token" refusal now says who holds it (the peers or roles), never the token or its hash.

## [0.2.63] - 2026-12-28

CLDDEV-326: leftovers in the `bridge-move` restore.

### Fixed

- A restore whose merged `config.yaml` the Bridge would refuse now fails and rolls back; before, it was written
  and reported as done.
- A backup whose `server:` is not a mapping is refused; before, its settings were dropped without a word.
- Role hashes and `history_days` that a backup holds under a pre-2.3 `bridge:` section are carried over; before,
  they were lost, and this host's own `bridge:` values stayed in effect.
- `bridge-move` on a Python without PyYAML names the Bridge venv's Python instead of failing on
  `ModuleNotFoundError: No module named 'yaml'`.

## [0.2.62] - 2026-12-28

CLDDEV-368: follow-ups to the listener check.

### Fixed

- A Bridge object started again after `stop()` checks its listening sockets again; before, the check stayed off.
- `bridge-move` on a system Python older than 3.11 says that 3.11 is needed instead of failing on
  `ModuleNotFoundError: No module named 'yaml'`.

### Changed

- Ruff targets Python 3.11, the floor; a comment that named 3.10 is corrected.

## [0.2.61] - 2026-12-28

CLDDEV-272: ADR 0012, the other config writers write `wss://`.

### Before you upgrade

- A **new client install**, scripted or not, now needs `--fingerprint=SHA256` or `--plain`
  (`install.cmd`: `-Fingerprint`, `-Plain`). On a terminal the installer asks for the fingerprint;
  otherwise it stops. The venv step has already run by then: run it again with the option.
- A join code without a fingerprint (`bridge invite --plain`, a Bridge with TLS off, or 0.2.6 to 0.2.8)
  needs `ai-connect join --plain` on a new machine. `join --token-file` there needs `--fingerprint` or
  `--plain`.
- Existing configs are not rewritten, by an update or by a rerun. No listener, firewall, tailnet policy
  or token changes.

### Added

- `installer.py config --client --fingerprint/--plain/--port`; `install.sh` and `install.ps1` pass them on.
- `ai-connect join --plain`.

### Changed

- A rerun of the installer refuses an option that does not match the config it keeps, and warns about a
  client with no pin.
- `ai-connect join` with a code that carries no fingerprint warns that the machine joins over `ws://`.
- A rerun over a config that names no Bridge says to use `ai-connect join` or move the file away.
- `deploy peer`, `deploy join` and `setup peer` refuse a config with the pre-2.3 `bridge:` section before
  anything changes; they failed at the client step, after the one-off key was used.
- `config.yaml.example` has an empty `client.bridge_url`, with the `wss://` URL and the pin as comments.

## [0.2.60] - 2026-12-28

CLDDEV-272: follow-ups to 0.2.59. No behaviour change.

### Changed

- ADR 0012: a dated amendment says why a fresh tailnet policy still keeps `tcp:9999`, and the "not built yet"
  text in section 3 is corrected.
- Tests and a comment pin what `deploy tailnet-setup` does with a port range on an address, alias, `*` or
  `autogroup:tagged` when no rule names `tag:bridge`: from the peers it keeps `tcp:9999`.

## [0.2.59] - 2026-12-28

CLDDEV-272: ADR 0012, `deploy` and `setup` write `wss://`.

### Before you upgrade

- `deploy peer`, `deploy join` and `setup peer` on a machine with **no client config yet** now exit non-zero
  unless given `--fingerprint SHA256`, an invite that carries one, or `--plain`. Scripts that set up new
  machines need one of them. `--unpin` does not count: use `--plain`.
- An invite made before 0.2.59 needs `--fingerprint` or `--plain` on a new machine. An older joiner reads a
  new invite as before and writes `ws://`.
- A new Bridge's own peer (`deploy bridge`) is on `wss://`.
- Existing `ws://` machines do not change. No listener, firewall, tailnet policy or token changes.

### Changed

- `deploy bridge` prints the `peer` command with `--fingerprint` and the `wss://` port.
- `deploy invite` on a Bridge adds the certificate fingerprint and `wss://` port to the invite.
- `deploy peer`, `deploy join` and `setup peer` take `--plain`; `setup peer` also takes `--fingerprint`.
- An existing `ws://` machine gets a warning naming `ai-connect pin` on a rerun.

### Fixed

- `bridge-move.sh restore` / `.ps1` left a pinned own peer with the old certificate's fingerprint after it
  replaced `tls/`. It now re-pins it; a pin it cannot honour is kept and warned about.
- A new config is written with its transport in the first save: a later failure cannot leave a client's token
  on `ws://`, and a Bridge whose certificate cannot be made writes no config.
- `deploy invite` adds the fingerprint only where `auth.peers` has peers, not on any config with `server:`.
  `deploy join --fingerprint` replaces an invite's fingerprint, with a warning.
- A stored `AB:CD:...` pin is the same pin as `abcd...`.

## [0.2.58] - 2026-12-28

CLDDEV-272: ADR 0012, ports follow-up.

### Fixed

- `deploy tailnet-setup` could drop a granted tcp:9999 when another `tag:bridge` rule lacked it. It
  now also keeps it when the peers (`tag:ai-peer`, `autogroup:tagged` or `*`) reach an address or
  alias with a port range covering 9999 or with every port, and for a rule on `autogroup:tagged`,
  which takes in the Bridge. An address of another machine granted to the peers that way now keeps
  9999 too; `--close-plain` drops it.
- ADR 0012: dated amendment notes on what a fresh tailnet policy gets.

## [0.2.57] - 2026-12-28

CLDDEV-272: ADR 0012, ports.

### Before you upgrade

- `deploy tailnet-setup --apply` on a tailnet whose policy has a Bridge grant without tcp:9999 no
  longer adds it (`--keep-plain` does). A policy that grants tcp:9999 keeps it, and a tailnet with no
  Bridge grant yet gets it unless this machine's Bridge has `server.tls.required: true`.

### Changed

- `install.sh`, `install.ps1` and `deploy bridge` take the firewall ports from `config.yaml`: the
  `wss://` port alone with `server.tls.required: true`, `server.port` alone with
  `server.tls.enabled: false`, both otherwise. A custom `server.tls.port` is now opened by the
  installers too. When the ports cannot be read, no rule is added, changed or removed.
- With `required: true`: the Windows rule is set to exactly those ports, `deploy bridge` replaces its
  ufw and netsh rules and removes the firewalld rule for `--vpn-subnet` on `server.port`, and
  `install.sh` prints the command that removes an old rule.

### Added

- `deploy tailnet-setup --keep-plain` / `--close-plain` (tcp:9999). Neither goes with `--acl`.
- `installer.py ports` prints the ports, for the two installers.

## [0.2.56] - 2026-12-28

CLDDEV-272: ADR 0012, `unpin`.

### Added

- `ai-connect unpin [--port N] [--offline] [--dry-run]` puts this machine's peer back on plain `ws://`: same
  host, the `wss://` port - 1 unless `--port` is given, the pin removed, the token and name kept. It writes only
  when the port answers, unless `--offline`. That check is a TCP connection: it does not show that what answers
  is the Bridge's `ws://` listener. A machine already on `ws://` without a pin is refused and nothing is written.
  Half a pin (a fingerprint with `ws://`, or `wss://` without one) is repaired to `ws://`. A `--port` equal to
  the current `wss://` port is refused: the token would go to the TLS listener in clear.
- `peer_status` names the transport, and `ai-connect pin` when it is plain `ws://`.

## [0.2.55] - 2026-12-28

CLDDEV-368: follow-ups.

### Fixed

- The Python floor is 3.11, not 3.10. The pinned `websockets==17.2` declares `requires_python >=3.11`,
  so `pip install` failed on 3.10 after the installer's own check had passed. The installers, `deploy`,
  `setup`, `bridge-move`, the `ai-connect` launcher and the documentation now ask for 3.11.
- A listener check running after the Bridge had stopped could reopen its ports. It now does nothing.

## [0.2.54] - 2026-12-27

CLDDEV-368: the Bridge reopens a listening port that was closed under it.

### Fixed

- On Windows, a client resetting before its connection was accepted (`WinError 64`, `Accept failed
  on a socket` in the log) made Python's asyncio close the `ws://` or `wss://` listening socket
  (python/cpython#93821, fixed in Python 3.14.11). The Bridge stayed up with nothing listening on
  that port until it was restarted. It now checks its listeners every 10 seconds, logs
  `listener_closed`, and reopens the port (`listener_reopened`, or `listener_reopen_failed` and a
  retry). Connections already made are not dropped.

## [0.2.53] - 2026-12-27

CLDDEV-326: three low findings on reading `config.yaml`. Run by the test suite only; not run against a
deployed Bridge or a real tailnet.

Check before upgrading a Bridge: one whose `config.yaml` has `auth.token` as `0`, `false`, `[]` or `{}`,
or `auth:` as `[]`, `false`, `0` or `""`, started before and now refuses to start. Remove the line, or give
it a value of the right type.

### Fixed

- `auth.token` of `0`, `false`, `[]` or `{}` was read as not set. It is now refused like any other
  non-string. Left out, null and `""` still mean not set.
- `auth:` of `[]`, `false`, `0` or `""` was read as empty, so `ai-connect status` passed it. It is now
  refused like any other `auth:` that is not a mapping: by the Bridge, by the commands that check the
  Bridge's config, by the installer's config check (on a client too) and by `bridge_move.py restore`. Left
  out, null and `{}` are still empty.
- `bridge_move.py restore` read an `auth:` that is not a mapping, in the backup or on the new host, as
  empty, which dropped the observer and user hashes without a word, and it copied a falsy `auth.token`
  through. It now refuses both and rolls back.
- `bridge_move.py restore` showed a `config.yaml` value that was under the wrong `!!` tag. It no longer does.
- `installer.py observer-token` and `user-token` ended in a traceback on an `auth:` that is not a mapping or
  is left empty; they now refuse the first and write to the second.
- A refusal about `install.allow_root` showed the value from `config.yaml`, and a value under the wrong
  `!!` tag ended in a traceback that quoted it. Neither shows the value now.

## [0.2.52] - 2026-12-27

CLDDEV-326: the three non-blocking review findings on the 0.2.51 follow-ups. Run against fake hosts
only; not yet run against a deployed Bridge or a real tailnet.

### Fixed

- A failed `bridge_move.py restore` left the old host's token files in a `peer-tokens/` folder that
  had existed but was empty. The pre-restore snapshot now keeps empty folders, so the rollback puts
  them back as they were.
- The host-move runbook now says how to check that the old Bridge is disabled, not only stopped
  (Linux and Windows), and to re-enable a watchdog disabled for the cutover when rolling back.

### Added

- Tests for both refusals of the restore's `wss://` pinning (unusable TLS setup, no certificate).

## [0.2.51] - 2026-12-27

CLDDEV-326: review follow-ups to the Bridge host-move scripts and runbook. Run against fake hosts
only; not yet run against a deployed Bridge or a real tailnet.

### Fixed

- `bridge_move.py restore` onto a new host from a Bridge with `server.tls.required: true` left that
  host's own peer on `ws://`, which such a Bridge does not listen on, so the following
  `deploy bridge` health check failed. Restore now pins that peer to `wss://` with the restored
  certificate's fingerprint. TLS settings are unchanged.
- `messages-transport.db-journal` is now backed up, restored and snapshotted.
- `restore` removes a local database journal that the backup lacks while it carries that database,
  so an unrelated journal is not replayed into the restored file.
- A restore that fails now also removes the files and directories that did not exist on the host
  before it started.
- The host-move runbook now stops and disables the old Bridge at cutover (a reboot could restart
  it), no longer says both Bridges listen during cutover, and has one rollback path that stops the
  new Bridge first.
- The 0.2.50 entry below misdescribed what restore takes from the backup.

## [0.2.50] - 2026-12-27

CLDDEV-326: a generic runbook and deploy scripts for moving the Bridge from one host to another.
Run against fake hosts (temp HOME directories, a fake venv) and with real tests reusing
`tests/deploy_box.py`'s fixtures; not yet run against a deployed Bridge or a real tailnet.

### Added

- `docs/runbooks/ai-connect-bridge-host-move.md`: a host-agnostic runbook for moving the Bridge
  to a new machine (Windows or Linux), usable step by step at a terminal or by a Claude session
  given named source and target hosts.
- `deploy/bridge_move.py` (with `bridge-move.sh` / `bridge-move.ps1` launchers): `backup`,
  `restore`, `stop`, `decommission`, `rollback` and `status` subcommands covering config, the
  message store, TLS material, peer/user/observer tokens and the service definition, each with
  `--dry-run` and, for the destructive steps, a confirmation gate (`--yes` only once the owner
  has named that exact step). `restore` verifies every file in the backup's manifest (presence
  and sha256) before touching anything, and rolls this host back to its own pre-restore snapshot
  if a later step fails.
- `deploy/bridge_move_config.py`: a small YAML-aware helper that makes the old Bridge's `auth:`
  block and every `server:` setting except `host` and `port` authoritative on restore -- the
  backup is the old host's real state at the moment of the move, so a peer revoked or a token
  rotated there before the backup stays revoked or rotated on the new host. Only the new host's
  own `server.host` / `server.port` / `client:` and its own `auth.peers` entry are kept locally;
  for any other peer name that disagrees between the two, the backup wins.
- `tests/test_bridge_move.py`: a round trip (backup then restore), a repeat-restore-after-revoke
  case, a corrupt/missing-file backup case, and a refusal-without-`--yes` case, reusing
  `tests/deploy_box.py`'s fake-machine fixtures. Closes out CLDDEV-355.

### Key finding

- Peers use a fixed `bridge_url` in their own `config.yaml`; nothing on the Bridge or in a peer's
  client auto-rediscovers a moved Bridge. A host move always means updating every peer's config
  by hand (or by a Claude session) to the new address, before or alongside the cutover.

### Fixed (from an independent review of the first draft)

- `restore`'s old "local wins on a name both hold" rule resurrected a revoked peer and undid a
  rotated hash on a second restore. The backup is now authoritative for `auth:` and for every
  `server:` setting but the address; only the new host's own peer entry and
  its own `server.host` / `server.port` survive locally. Every other peer name is the backup's
  unconditionally, even one the local file already has a different hash for -- that local value
  is never this host's own data, only what an earlier restore left there, and a repeat restore
  after a revoke or a rotation on the old host must not treat it as a conflict to refuse.
- `restore` always refused because `deploy bridge` starts the service, and the runbook never
  stopped it before restoring. Added the `stop` verb (stops the service without disabling it,
  unlike `decommission`) and rewrote the runbook's cutover sequence to use it on both hosts
  before the final backup and the restore.
- `restore` reported success even with a missing or corrupted backup file. It now verifies the
  backup's manifest (every file present, every sha256 correct) before touching this host's
  config directory, and rolls this host back to its own pre-restore snapshot if a later step
  fails partway.
- `user.token` and `observer.token` (the secrets behind the `auth:` hashes) were not backed up
  or restored at all, and `own-peer.token` (this host's own identity as a peer) was blindly
  overwritten by the old host's copy. `user.token`/`observer.token` now move with the
  authoritative `auth:` hashes; `own-peer.token` is captured in the backup for the record but is
  never restored onto a new host automatically.
- `messages.db-journal` is now backed up and restored alongside `messages.db`.
- `bridge-move status` now shows the Bridge version, and masks `client.bridge_url` the way
  `deploy status` already does (0.2.48) -- a URL can carry a password or a token.
- A `backup` or `restore` invalid-YAML error no longer echoes PyYAML's own message, which can
  quote the raw line it choked on (a token or secret written where YAML did not expect it);
  only a line/column location is shown.
- The merged `config.yaml` is now written with `join_codes.atomic_write` (0600 on POSIX, a
  Windows-sharing-violation-safe replace), not a plain `write_text` that loses those properties;
  `restore` holds `auth_lock` around the merge and the final replace.
- `backup`'s and `restore`'s own directories (TLS private key, raw tokens) are now restricted to
  this user only (`tsadmin.private_dir`), and two runs started within the same UTC second get a
  `-2`, `-3`, ... suffix instead of colliding on the timestamp.
- `backup` now catches `tsadmin.Failure` as well as `deploy_core.Failure` when reading the
  Tailscale address, so a missing `tailscale` binary no longer leaves a backup with files copied
  but no `manifest.json`.
- The runbook's cutover sequence (stop both services, take the FINAL backup, transfer it,
  restore, restart) is now spelled out as explicit steps, instead of deferring to a "section 4,
  step 2" that did not exist. It also corrects a wrong claim that a peer's last-`ws://` date
  should not change across the move -- that reset is expected restart behaviour
  (`transport_record.py`'s `_setup`), not a sign the file copy went wrong.

## [0.2.49] - 2026-12-26

CLDDEV-326: `deploy` refused some things only after it had deleted or written. Run with tests and fakes only, not on a deployed Bridge or a real tailnet.

### Fixes

- `deploy bridge --port 65535` with no `server.tls.port` to go with it is refused before the config or a token is written. On a new machine it wrote both first. With an existing config and no current venv, the venv and the Tailscale step still run before the refusal.
- `deploy bridge --peer X --peer X` provisions X once. It failed with "already exists" after the first. `setup bridge` prints one handoff for it.
- `deploy join` with a pin and a port of 65535 to add 1 to is refused before the one-off key is used.
- `setup bridge --enrol` that `add-peer` would refuse (the name is also `--peer` or the new Bridge's own, or holds another token; one hash for two names) is refused before the Bridge is deployed. With an existing config and no current venv, only a conflict within the arguments is found that early.
- `deploy tailnet-setup --apply` checks `--device`, this machine's node ID and the stored OAuth client before it replaces the tailnet policy.
- `deploy remove` that ends in a refused config (another `auth.peers` entry invalid, the name already gone) now says that the node and token file were removed. It still removes them.

## [0.2.48] - 2026-12-26

CLDDEV-326: the low findings left after 0.2.47. Run with tests only, not on a deployed Bridge or a real tailnet.

### Fixes

- `status`, `bridge revoke`, `bridge token`, `deploy` and `installer.py revoke-peer` no longer crash on an `auth:` or `auth.peers` that is not a mapping; they report the refusal and change nothing. Every `deploy` step but `status` and `list` stops there, before anything is deleted.
- With no `server:` section, the refusal names the broken `auth:`, not the missing `server.port`.
- `bridge revoke --dry-run` with the name still in the file now checks the config as it would be left. When the Bridge would still refuse it, it says the peer would not be revoked and exits 1, as the real run does. It exited 0.
- A refused `client.bridge_url` or `client.name_mode` is no longer quoted in the error: a URL can carry a password or a token. `status`, `deploy status` and the deploy connection check show `scheme://host:port` only, and nothing for a URL with no port or whose host is one bare word (`ws://hub:9999`), which cannot be told from a user name with the host left out. A URL that is set but cannot be read is reported as that, not as unset, and `status` exits 1.
- A value under a wrong `!!` tag is no longer quoted by the commands, the installer, the deploy tool or the client.
- A `client:` that is not a mapping is reported instead of ending in a traceback; `join` refuses it before the code is redeemed, and fills in an empty `client:` key.
- `deploy status` shows the refusal of an `auth:` it cannot read on a config with no `server:` section.
- A `deploy` change to `config.yaml` that is refused no longer leaves a Bridge restart pending.
- `deploy bridge` checks the config it is about to write, not only the one it read, so a `--port` equal to `server.tls.port` changes nothing.
- A refused `bridge tls require` or `allow-plain` says it is the change that the Bridge would refuse, not the current file.
- `join` with a code says the code is used up whenever saving fails after it was redeemed, not only on a lock timeout.
- `bridge cert rotate` over an unreadable certificate says that this machine's own pin was left as it was.
- A Bridge that cannot listen (port taken, address it does not have) logs `start_failed` and exits. It logged a traceback and stayed running. The systemd unit restarts it; whether the Windows scheduled task's restart-on-failure acts on a non-zero exit was not checked, and it may not.

## [0.2.47] - 2026-12-25

CLDDEV-326: low review findings about what the operator is told, and `config.yaml` values that reached the Bridge's logs. Run with tests only, not on a deployed Bridge or a real tailnet.

### Fixes

- The Bridge no longer writes `config.yaml` values to its logs when it refuses a config (the lines logged once it listens still name `server.host` and the port). With `auth.peers` written backwards (token as the key), the reload's `auth_reload_failed` line and a failed start's traceback printed the token. A value under a wrong `!!` tag was quoted the same way, by the reload, the start and a join. A failed start printed PyYAML's excerpt of an unreadable file, and `server.host` was quoted in the listen address warning and refusal. These lines now name the setting or the line in fixed wording; `ai-connect bridge list` still prints the reason in full. A start refused for its `server:` or `auth:` settings, or for YAML it cannot read, logs `start_refused` and exits without a traceback; a fault in the `logging:` section still ends in one.

- `ai-connect status` reports a refused Bridge config that has no peers, and exits 1. It no longer crashes on an `auth:` that is not a mapping.
- `bridge revoke --dry-run` on a refused config, with the name already gone, says the revocation is not in effect and exits 1, as the real run does. It said `already done` and exited 0.
- `deploy status` no longer raises `TypeError` on a `server.port` that is not a port number, and exits 1 when it prints `REFUSED`. A `server.port` that is set and is not 1 to 65535 (0 and `""` included) is reported as not checked in the firewall line; it used to be checked as 9999.
- A join code redemption stopped by the config check logs which setting stopped it on the Bridge (`join_failed`, `reason`), in fixed wording with nothing else from `config.yaml`. It logged only `ValueError`.
- Corrected the 0.2.40 entry and the READMEs about what a 503 and the handshake timeout guarantee; the German README now describes the redemption's 503.

### After you upgrade

- Older lines stay in the Bridge's `bridge.log` (and, under systemd, the journal). If the Bridge ever refused its config, check them for a token or `server.host` secret, and replace any token you find (`ai-connect bridge revoke --name N`, then invite the peer again).

## [0.2.46] - 2026-12-24

CLDDEV-323: some commands read `config.yaml`, then saved the whole file without the config lock, or after letting it go. A `bridge revoke` in between was undone, so the revoked token worked again; a rotated observer or user token hash, or `server.tls.required: true`, could be reverted the same way. On the Bridge machine, `join --force` with a code from that Bridge dropped the peer the redemption had just added, locking the machine out. Not run on a deployed Bridge or a real tailnet.

### Fixes

- `join` (code and token file), `pin`, `deploy/config_tool.py bridge` and `client`, and the certificate pinning of `installer.py config --server` now read, change and save under one lock. `join` and `pin` take it after their network call and change only the `client:` fields.
- `join` with a code waits up to 60 seconds for the lock (other commands give up after 10), because the code is used up by then. If the lock is still held, it says so and how to get a new code.
- `installer.py config` no longer overwrites a config that was created while it was asking its questions.

### Before you upgrade

- On a Bridge, run `ai-connect bridge list` after upgrading and check that every peer you revoked is still gone. Nothing restores or removes entries for you.
- If you ran `ai-connect bridge tls require`, check that `ai-connect bridge tls status` still says `wss:// only`. If you replaced the observer or user token and are not sure the old one is locked out, replace it again.

## [0.2.45] - 2026-12-24

CLDDEV-310: the hot reload reads `server:` as well as `auth:` and keeps the old auth table on any error, but the commands checked `auth:` alone. With a bad `server:` value (`rate_per_second: 0`, no `server.port`, `tls.enabled: "yes"`), `bridge revoke` reported success while the revoked token kept working. `rate_per_second: .inf` also ended the reload task. Not run on a deployed Bridge or a real tailnet.

### Fixes

- Every command that writes or reports the Bridge's `server:` or `auth:` settings now applies the Bridge's rules for both (`config_loader.config_refusal`). Commands that only set this machine's `client:` section, such as `join` and `pin`, do not check them. Revoking says the token still works and exits non-zero, also when run a second time; `bridge list`, `status`, `deploy list` and `deploy status` report the refusal; `deploy remove` fails instead of saying a peer already removed is done; `bridge tls status`, `tls allow-plain`, `cert show` and `cert rotate` stop; token, invite, peer, observer and user token writers change nothing; a join code is not spent.
- `.inf` and `.nan` are refused as `server:` values, and a value that is not a usable number is no longer echoed in the message.
- The reload task survives any error: it logs it, keeps the old table and reads the next change.

### Before you upgrade

- On a Bridge, run `ai-connect bridge list` after upgrading; running it before does not find a bad `server:` value. If it says `REFUSED`, fix what it reports under `server:` or `auth:` (a wrongly laid out section names no value), then check that earlier revocations are gone from `auth.peers`. Re-running the installer on such a config stops until it is fixed.

## [0.2.44] - 2026-12-24

CLDDEV-310: with `auth.token` written as an unquoted number (or any other non-string), the Bridge could not build its auth table, but the commands that write or report the config took it. `bridge revoke` then reported success while a running Bridge kept the old table, with the revoked token still in it. Not run on a deployed Bridge.

### Fixes

- `auth.token` is checked where `config_loader.py` reads it, for the Bridge and every writer and report alike. A value that is set and is not a string is refused, whether or not `auth.allow_shared_token` is on. Revoking says it is not in effect and exits non-zero.

### Before you upgrade

- On a Bridge, run `ai-connect bridge list` after upgrading. If it reports `auth.token must be a string`, quote the value in `config.yaml` or remove the key. Running it before upgrading does not find this: with `auth.allow_shared_token` off it exits 0 with no warning, and with it on it reports only `auth: is not laid out as a mapping of names and strings`.

## [0.2.43] - 2026-12-22

CLDDEV-310: commands could write or list `auth.peers` entries the Bridge's loader rejects. One such entry makes the Bridge refuse the whole config: it keeps its old auth list (revocations stop taking effect) and does not start again. Not run on a deployed Bridge or a real tailnet.

### Fixes

- The loader's rules (reserved names in any case, SHA-256 hex, no token twice) are now one function in `config_loader.py`, used by the Bridge and by every command that writes or reports `auth.peers`.
- `bridge token`, `bridge invite`, a join code's redemption, `installer.py add-peer`, `observer-token`, `user-token`, a new `config --server`, and `deploy` add-peer / approve / bridge / session refuse a write the Bridge would reject, and change no file. `bridge token --name Bridge` used to succeed.
- A join code made earlier for a reserved name is no longer redeemed, and is not spent.
- `bridge list` marks the bad entry and exits 1; `status`, `deploy list`, `deploy add-peer` and a re-run of the installer on a Bridge report the refusal.
- Revoking still works on a refused config, which is how to repair it. If the config is still refused afterwards, `bridge revoke` and `revoke-peer` say the revocation is not in effect and exit non-zero.
- A peer name with a trailing newline is refused.

### Before you upgrade

- On a Bridge, run `ai-connect bridge list` after upgrading. A line marked `REFUSED` names an entry an earlier version let in.

## [0.2.42] - 2026-12-22

CLDDEV-309.

### Fixes

- A Bridge certificate with good PEM wrapping and corrupt contents no longer ends in a traceback. `status` prints `Bridge certificate: UNUSABLE - ...`; `bridge cert show`, `bridge invite`, the installer and the Bridge itself refuse with the file's name; `bridge cert rotate` replaces it.

## [0.2.41] - 2026-12-22

CLDDEV-272: races around `bridge tls require` found in the review of 0.2.38. Not run on a deployed Bridge or a real tailnet.

### Fixes

- `require` looks whether the Bridge runs before it reads the records. A Bridge starting between the two let the last run's rows pass.
- The records are read as one snapshot, so a Bridge starting during the read cannot mix two runs.
- Two looks at once (`require` beside `require --dry-run`) no longer see each other as a running Bridge. That let `require` accept the records of a stopped Bridge.
- A Bridge that cannot take the lock on `messages-transport.lock` at start tries again every 5 seconds. It never did, so `require` refused until a restart.

## [0.2.40] - 2026-12-22

CLDDEV-308. Run on Windows with tests only, not on a deployed Bridge.

### Fixes

- On Windows, writing `config.yaml` while the Bridge was reading it could fail with `PermissionError`, and a join code redeemed at that moment was spent with no peer added. Every temp file + replace write of config or state (`config.yaml`, `invites.json`, token and TLS files, Claude Code settings) now retries a sharing violation for up to 2 seconds (`fs_replace.py`).
- A redemption whose token cannot be written gives the code back. A Bridge that dies between marking the code and adding the peer still leaves it spent.
- A redemption stops waiting for the auth lock 3 seconds after the request arrived (it was 10) and answers 503, which leaves room for the lock wait and the retried writes within the Bridge's 10 second handshake timeout. The 3 seconds run from the request and the timeout from the connection, so a request that arrives late in the handshake can still add a peer whose token the answer cannot carry (revoke it and ask for a new code). (Corrected in 0.2.47.)
- A redemption that fails with a 503 counts towards the failed-join limit (429). The code is not spent, unless giving it back fails too. (Corrected in 0.2.47.)

## [0.2.38] - 2026-12-22

CLDDEV-272: gaps in `bridge tls require` found in review. Not run on a deployed Bridge or a real tailnet.

### Fixes

- `require` refuses unless a Bridge of this version is running on the records (`--db F` for another message store). It accepted the records of a Bridge stopped long before. A running Bridge holds a lock on `messages-transport.lock`, which ends with the process.
- A token replaced while the Bridge was stopped no longer passes: 0.2.37 accepted the old token's row when `require` ran before the next start.
- A clock set back between runs no longer makes rows from an earlier run count. What was written since the latest start is now kept by the database (`transport_run`), not compared by time.
- `require` refuses while a join code is pending that is plain (`invite --plain`, or TLS off), or that an older version made without noting which; such a code cannot be redeemed once `ws://` is closed. It refuses too when `invites.json` cannot be read. `--force` closes it all the same, names those codes and leaves them in the store.

### Before you upgrade

- Restart the Bridge on this version before `bridge tls require`: an older one holds no lock, so `require` refuses. `--force` still overrides.
- A join code made before this version and still pending blocks `require` until it is used, expires or is revoked.

### Compatibility

- Listeners, clients, tokens and join codes work as before. `invites.json` entries gain a `plain` key, which older versions ignore.

## [0.2.37] - 2026-12-22

CLDDEV-272, ADR 0012, second slice. Not run on a deployed Bridge or a real tailnet.

### Added

- `ai-connect bridge tls require` sets `server.tls.required: true`, so that after a restart the Bridge serves `wss://` only. It refuses, and lists why, while: a credential's last connection was `ws://` or one is open; an enrolled name was seen on `ws://` in the last 14 days, was never seen, or has not connected since the Bridge last started; the shared token (while allowed), the observer token or the user token was ever seen on `ws://`; fewer than 14 days are recorded; a write was lost; or the records are missing or unreadable. `--force` closes it anyway and names who is cut off. A Bridge with `server.tls.enabled: false` is refused, `--force` included.
- `ai-connect bridge tls allow-plain` sets it back. Both take `--dry-run`, and both need a Bridge restart.
- `bridge tls status` marks a credential `not seen since the Bridge last started`.

### Fixes

- Records whose tables could not be made at start (a locked database) are made before the next write, instead of losing every write until a restart.
- An unexpected error while recording is noted like any lost write; it no longer ends recording or keeps the Bridge from closing the message store at shutdown.

### Compatibility

- Nothing changes until you run `bridge tls require` or `allow-plain`. Restart the Bridge on this version first: records made only by 0.2.36 do not say when the Bridge last started, so `require` refuses.
- `require` does not touch the firewall or the tailnet policy, and the installer and `deploy` still open the `ws://` port.

### Known limits

- `ws://` use under an older Bridge, or in writes a killed Bridge lost, is not in the records. `require` asks every enrolled name to connect again after the latest start; it cannot do that for the shared, observer and user tokens.
- A token replaced while the Bridge is stopped keeps its row until it connects. For an enrolled name that row does not count after the next start; `require` run before that start still counted it (fixed in 0.2.38).

## [0.2.36] - 2026-12-22

CLDDEV-272, ADR 0012, first slice. Not run on a deployed Bridge or a real tailnet.

### Added

- The Bridge records, per credential (each enrolled name, the shared token, the observer token, the user token), the transport last used and when, the last time `ws://` was seen and how many `ws://` connections are open. Names, times and counts only, never a token or a hash. Revoking or replacing a token clears its row.
- `ai-connect bridge tls status` lists each configured credential as `tls only`, `plain <time>`, `plain, connected` or `never seen`. It reads only.
- Recording holds nothing up: writes are queued and made in order by one task in a database of their own, and written out at shutdown (for at most 10 s). Revoked tokens are closed at once.
- A write that fails or is dropped is noted in `messages-transport.gap`; `bridge tls status` then says the list is `INCOMPLETE`. It is logged again at most once a minute.
- A start that cannot bind its ports leaves the records of the running Bridge alone.

### Known limits

- A Bridge that is killed loses the writes still queued, without a note.
- The gap note stays until you delete the file; do so only after every credential has connected again.

### Compatibility

- No listener, config or client behaviour changes; plain `ws://` is served as before. Update the runtime (`install.sh --update` / `install.cmd -Update`) and restart the Bridge to start recording.
- A new `messages-transport.db` is made beside `messages.db` at Bridge start; `messages.db` is unchanged. An older Bridge does not open it; what happens while it runs is not recorded, and the next start of this version does not know about that gap.
- A token replaced while the Bridge is stopped keeps its row (a removed one is cleared at the next start), so `bridge tls status` can then describe the old token.

## [0.2.35] - 2026-12-22

CLDDEV-304. Not run on real machines or a real tailnet.

### Fixes

- `deploy peer`, `deploy join` and `setup peer` check the Bridge at the new address **before** they write the client config, over the pin when there is one. A failed check exits 1 and leaves `config.yaml`, and any pin in it, as it was; before, the new `wss://` URL and pin stayed behind and could strand the machine. `deploy join` still writes when the Bridge only refuses the token (not approved yet), and prints the enrolment hash even when it writes nothing.
- A half-written pin stops `deploy peer` and `deploy join` before the one-off Tailscale key is used. When a later check fails after the key joined the tailnet, the message says to run again with `--name` and `--bridge`; no key is needed.
- `ai-connect join --token-file` checks before it writes when the result is pinned (`--fingerprint`, or a kept pin: the certificate) or `--unpin` takes a pin off (the port answers). A failed check leaves `config.yaml` as it was.

### Before you upgrade

- A scripted `join --token-file` with a pin, or with `--unpin` on a pinned machine, now needs the Bridge running. Pass `--offline` to write without checking.
- `deploy peer` and `deploy join` no longer write a config for a Bridge they cannot reach, `ws://` included, and `deploy peer` none for a token the Bridge refuses.

## [0.2.34] - 2026-12-22

### Fixes

- `ai-connect pin` writes `wss://` and the fingerprint only when the certificate check at the Bridge succeeds (CLDDEV-303). A closed port, a timeout or a port without TLS used to be reported and written anyway, which could strand the machine; now `config.yaml` is left as it was and the command exits 1, as for a mismatch.
- To pin while the Bridge cannot be reached, pass `--offline`.

## [0.2.33] - 2026-12-22

CLDDEV-302. Not run on real installs, services, scheduled tasks, macOS or Linux.

### Fixes

- A client install (`install.sh --client`, `install.cmd -Client`, `installer.py config --client`, `deploy peer`/`join`) no longer stops on a `config.yaml` without the Bridge's `server:`, `auth:` or `mcp:` keys. It needs `client:` and `logging:` only; a Bridge machine still needs every key. The existing file is not changed.
- The HTTP/SSE server listens on `127.0.0.1:9998` when `mcp.host` or `mcp.port` is left out.
- PyYAML 6.0.5 (was 6.0.3, which has no Python 3.15 wheel, so pip needed a compiler).

## [0.2.32] - 2026-12-22

### Fixes

- A page boundary in `history_all` no longer skips messages that share a millisecond (CLDDEV-297): a request may send `before_id`, the id of the previous page's oldest message, with `before`. `ObserverConnection.history()` takes it as `before_id`.
- Compatibility: a request with `before` alone behaves as before (exclusive timestamp), and a Bridge from before 0.2.32 ignores `before_id`. If the message of `before_id` has been deleted, the Bridge includes `before`'s millisecond, so messages may repeat (compare ids).

## [0.2.31] - 2026-12-22

Follow-ups from the 0.2.30 review (CLDDEV-300). Not run on real installs, services, scheduled tasks or macOS.

### Before you upgrade

- **With `auth.allow_shared_token: true`, all names that use the shared token count as one token** for the stored message cap added in 0.2.30: together they keep at most 100,000 messages (`server.max_stored_per_machine`, default 10 x `max_stored_per_peer`, `0` = no cap), the oldest going first. The 0.2.30 notes did not say this.
- `install.sh --server` / `install.cmd -Server` / `--update` on a Bridge machine now stops, before the services are updated, when `server.host` is one the Bridge refuses and `server.allow_public_listen` is not `true`. Before, it restarted the Bridge into a crash loop and reported success. This holds for an existing `config.yaml` and for one the installer has just written (the file is kept: correct it and run the installer again); `deploy bridge` does not make this check.

### Fixes

- Uninstall removes the MCP server with `claude mcp remove` when there is no venv it may run (Windows: also one outside the profile that others can change).
- After an uninstall that removed the MCP server, `deploy uninstall --purge` no longer keeps the venv for the installer. When Claude Code's CLI is not found, `installer.py unregister` exits 3 and the uninstall keeps the venv and the runtime copy marked as in use.
- Windows: a venv made by uv (`.lock`, `CACHEDIR.TAG`) counts as holding nothing but a venv.
- Windows: a folder marked by an earlier install that holds other things than a venv (or the runtime copy) keeps its permissions; it is refused, as an unmarked one is, when other accounts can change it.
- A Bridge with about 500 or more enrolled names and the shared token no longer fails to store messages ("Expression tree is too large").
- `docs/setup/switch-marketplace.sh` in Git Bash takes `C:\...` and `C:/...` as absolute paths.

## [0.2.30] - 2026-12-22

Fixes deferred until after 0.2.29 (epic CLDDEV-262). Not run on real installs, services, scheduled tasks or macOS.

### Before you upgrade

- **A Bridge that listens on `0.0.0.0`, `::`, a public address, or a host name that resolves to one of these (or does not resolve) does not start** until `server.allow_public_listen: true` is in its `config.yaml`. Add it before the Bridge is restarted on this version, or set `server.host` to the VPN address. Loopback, private, link-local and Tailscale (`100.64.0.0/10`) addresses need nothing.
- **A venv outside your user profile needs the installer or `deploy` run once.** On Windows that run restricts a folder the installer or deploy made to you, Administrators and SYSTEM; a folder another account owns or can change is refused and the watcher hook does not use it.
- An installation set up with `deploy` with a venv outside the default place runs the plugin's own watcher, not deploy's copy, until `deploy bridge`, `peer` or `join` is run again.
- The installers now run the MCP server and the services from a copy in `ai-connect/runtime`: run `install.sh --update` / `install.cmd -Update` from the new plugin directory.
- `ai-connect status` now exits 1 when the Bridge is unreachable or the certificate pin is not met. Scripts that expect 0 need a change.

### CLDDEV-272 - Bridge limits

- The listen address check described above.
- Stored messages are also capped over all sender names of one token (default 100,000, `server.max_stored_per_machine`).
- Open authenticated connections are limited (1,024 in all, 256 per peer token; `server.max_connections`, `server.max_connections_per_token`).
- A sender can still queue 20 messages (and 1/25 of the byte cap) for a recipient whose offline queue others have filled.
- The observer client's JSON lines are ASCII.
- Not changed: plain `ws://` is still served by default (deferred to 0.3.1).

### CLDDEV-273 - setup

- Uninstall removes the firewall rules the installer added, Linux included. firewalld rules from earlier installs were not recorded and stay.
- `deploy bridge` opens the `wss://` port as well as `server.port`, to `--vpn-subnet` only.
- `deploy uninstall` also removes the plugin under its old id `ai-connect@useful-claude-add-ons`.
- `vpn-up` checks ports 10000 and 9999.
- Not changed: `deploy` still writes `ws://` URLs.

### CLDDEV-274 - CLI

- `status` exit code (see above).
- `bridge list` shows a cancelled join code as cancelled, not used.
- `bridge invite` and `bridge cert` report a missing `cryptography` package before changing anything.
- `installer.py add-peer` refuses invalid peer names.
- A typo in the `deploy invite` / `join` deprecation message.

### CLDDEV-282 - registration race

- A message sent while its recipient is registering is delivered, once. Waiting session and machine messages are read in one query, ordered by timestamp, then order of storing.

### CLDDEV-284 - venv and runtime

- The installers copy the plugin to `<AI_CONNECT_HOME>/runtime` and run the MCP server and services from it; `installer.py claude` run by hand copies first too.
- A venv is cleared only in the default place or when an installer or deploy marked it; `deploy uninstall --purge` keeps a venv the installers use or that nothing says is ai-connect's.
- A venv outside the default place is recorded beside the config for the watcher hooks, unless it is inside the current project. The hooks run deploy's copy of the plugin only where deploy recorded it.
- Ownership and write-access checks on a venv, runtime or deploy copy outside the profile (Windows) and on a recorded venv (Linux, macOS).
- `install.ps1` keeps `AI_CONNECT_HOME` / `AI_CONNECT_VENV` through elevation and stops its tasks while pip runs.
- `bin/ai-connect` prefers the installer's venv; the launchers warn about a stale deploy venv. A leftover deploy watcher copy is refreshed when deploy reinstalls dependencies.

### CLDDEV-290 - flaky history test (tests only)

- The history tests store their messages before timing the answer, and a timeout reports where the Bridge was. The cause of the Windows CI timeout is still a hypothesis; it was not reproduced.

## [0.2.29] - 2026-12-22

Fixes deferred until after the move to this repository (epic CLDDEV-262).

- `deploy test` on a pinned machine uses `wss://`, the pinned fingerprint and the pinned port, so the peer token is no longer sent over `ws://`; a half-written pin is refused (CLDDEV-271).
- `deploy bridge`, `deploy peer`, `deploy join`, `setup peer` and `ai-connect join` keep a machine's certificate pin; `--fingerprint` replaces it, `--unpin` removes it (CLDDEV-295).
- Bridge history no longer returns the wrong messages when several share a millisecond timestamp: `history`, `history_all`, waiting messages and the missed-message check break ties by the order of storing. Stored data is unchanged (CLDDEV-291).
- The observer CLI prints names, message text and error texts from peers or the Bridge with control characters escaped (CLDDEV-272, this part only).
- `docs/setup/switch-marketplace.sh` / `.ps1`: the source is quoted in printed commands, sign-ins and query strings are masked and no command is offered with a masked source, and a rerun after a failed marketplace add uses the source the failed run kept (CLDDEV-293). A relative or `~` `-ClaudeDir` / `--claude-dir` is made absolute first.
- Repository CI runs `claude plugin validate --strict` on the marketplace and the plugin (CLDDEV-285).
- Tests only: the late-answer and machine-backlog tests wait on conditions instead of short timeouts (CLDDEV-275).

## [0.2.28] - 2026-12-21

Gaps in the marketplace switch scripts and installers.

- `docs/setup/switch-marketplace.sh` / `.ps1` now upgrade a machine already on `ai-connect@ai-connect`: remove the marketplace, add it, reinstall, and on a plain configured client run the client installer. They never run a server install; on a Bridge host or deploy install they print the steps instead.
- An upgrade adds the marketplace again from where it was added (GitHub or a local clone), and stops before removing anything when that cannot be read or the folder is gone. A sign-in in a source URL is not printed.
- The recovery text says the repo is private, to check the git sign-in, and how to add this clone instead. It no longer says to install the old plugin: `useful-claude-add-ons` no longer ships it.
- A deploy install under `AI_CONNECT_HOME` is detected, so it gets no client installer.
- `switch-marketplace.sh --help` no longer prints a line of code.
- Both back up `~/.config/ai-connect/config.yaml`; on Windows the backup folder now has an ACL of this user alone.
- The "no installer" failure after the swap prints the recovery steps.
- `.ps1`: the Python pre-check also checks the system Python when a working venv exists, as `install.ps1` does.
- `install.sh`, `hooks/watch.sh` and `switch-marketplace.sh` are executable in git.

## [0.2.27] - 2026-12-21

The venv is in a stable per-user folder, so a plugin update no longer takes it away (CLDDEV-261).

- `install.sh` / `install.ps1` make the venv in `~/.local/share/ai-connect/venv` (Windows `%USERPROFILE%\AppData\Local\ai-connect\venv`; `AI_CONNECT_HOME` / `AI_CONNECT_VENV` move it), the one `deploy` uses. A rerun remakes it only if its Python no longer runs; a folder with a `pyvenv.cfg` is then emptied (`venv --clear`), any other folder is never cleared, and the installer stops if the new venv does not run. A `venv/` in a plugin directory is used while there is no per-user one; nothing moves or deletes it.
- The watcher hooks, `bin/ai-connect`, `bin\ai-connect.cmd` and `vpn/tsadmin.py` look there first.
- The installers record the `requirements.txt` digest in the venv; when this plugin's differs, the watcher exits 1 and the launchers warn. Nothing runs pip by itself.
- The `docs/` join and marketplace switch scripts use the per-user venv.
- Still to do: the MCP server and the services run the code of the directory the installer ran from, so run `install.sh --update` / `install.cmd -Update` after a plugin update.

## [0.2.26] - 2026-12-21

- `install.sh` on macOS refuses `--server` and `--http`, and installs the client without asking which installation.
- `install.sh` stops if `python3`, or an existing venv's Python, is older than 3.10; `install.ps1` now checks an existing venv too.
- `install.sh --uninstall` runs `systemctl daemon-reload` only when it removed a unit, so a client uninstall needs no `sudo`.

## [0.2.25] - 2026-12-21

Without `getent` (macOS), `watch.sh` asks the shell's `~name` lookup for the account's home, so a session started in or above the home no longer has `HOME` blanked and idle wake silently not starting. A name that is not a plain user name is refused.

No `shell: "powershell"` hook registrations, so a macOS or Linux machine without PowerShell no longer gets a hook that exits 127 (CLDDEV-172). `SessionStart` and `Stop` register only `sh watch.sh`; on Windows (`OS=Windows_NT`) it starts `watch.ps1` with `-File` and passes its exit code through, so exit 2 still wakes the session. **Windows now requires Git for Windows**: the only registered hook is `sh`, so without Git Bash no watcher starts. `watch.sh` hands PowerShell a Windows path made with `cygpath`, so plugin paths with apostrophes or brackets, `MSYS_NO_PATHCONV` and `MSYS2_ARG_CONV_EXCL` do not break the start. PowerShell is looked up at its system path first and on PATH only when that file is missing; with none, a note goes to stderr and the hook exits 0. Not verified: behaviour on macOS, and Windows end to end in Claude Code.

## [0.2.24] - 2026-12-21

Tests only: the two backlog tests in `test_server_sessions.py` wait until the Bridge has stored the unread messages before the recipient registers, because silence on the sender's socket does not show that they were stored (CLDDEV-275). No behaviour change.

## [0.2.23] - 2026-12-21

Docs and metadata only: the READMEs, the Claude Code integration notes, `NOTICE` and `plugin.json` name the `ai-connect` marketplace and `mbadali25/ai-connect`; the clone commands use this repository; the option to download from the upstream Releases page is removed. No behaviour change.

## [0.2.22] - 2026-12-21

Moved to its own repository and marketplace (`mbadali25/ai-connect`): the plugin id the installer and deploy use is now `ai-connect@ai-connect` (was `ai-connect@useful-claude-add-ons`). No other behaviour change.

## [0.2.21] - 2026-12-20

Tests only: `test_child_sees_the_built_environment_not_the_callers` compares the child's HOME with bash's `-ef` instead of path text, so it passes under Git Bash on Windows (CLDDEV-243). No behaviour change.

## [0.2.20] - 2026-12-20

The client waits 30 s (was 5 s) for a Bridge answer to `peer_list` and `peer_history`. `AI_CONNECT_REQUEST_TIMEOUT` (float seconds) overrides it; an empty, unparsable, non-finite or `<= 0` value is ignored (CLDDEV-230). 0.2.18 and 0.2.19 are not released.

## [0.2.17] - 2026-11-09

Release bump only: merges main's 0.2.13 (configurable root install) and 0.2.14 (test fix) into the TLS pinned-fingerprint line. `install.sh` opens both ports (9999, 10000) through `$SUDO`. No other behaviour change.

## [0.2.16] - 2026-11-08

Lint only (CI pylint on 0.2.15): two lines over 120 characters, a reimport of `join_codes` in `installer.py`, and `PinnedSocket`'s abstract `SSLSocket` methods. No behaviour change.

## [0.2.15] - 2026-11-08

TLS with a pinned certificate fingerprint (installer phase 1, part 2). The transition release: the Bridge serves `wss://` and plain `ws://` side by side; **0.3.1 serves `wss://` only**.

### Added
- `bridge_tls.py`: the Bridge makes a self-signed EC P-256 certificate on first start (or `ai-connect bridge cert show`), valid 730 days (`server.tls.validity_days`), in `~/.config/ai-connect/tls/` (directory 0700, key 0600; on Windows an ACL of the current user alone). A key that group or others can read stops the Bridge. Generation uses `cryptography` (now pinned, `cryptography==50.0.2`; it was already in the venv through fastmcp); the TLS contexts and the pin check use the stdlib `ssl` only
- `wss://` on its own port, `server.tls.port` (default `server.port + 1`, 10000): TLS and plain WebSocket cannot share one socket without sniffing the first byte, which would hide client addresses from the logs and the join rate limit. `server.tls.enabled` (default true), `server.tls.required` (default false; true opens no `ws://` listener at all)
- Clients pin the certificate by its SHA-256 (`client.bridge_fingerprint`): the digest is checked inside the TLS handshake, before the WebSocket upgrade carries a token or a join secret. No CA, no hostname check. A mismatch fails closed (`PinMismatch`), the MCP client stops reconnecting (like a refused token, `peer_status` says why) and nothing ever falls back to `ws://`. MCP client, watcher, observer/user client and `deploy/config_tool.py` (`verify`, `smoke --fingerprint`, `client --fingerprint`) all build `wss://` with the pin
- Join codes carry the fingerprint and the `wss://` port; `ai-connect join` redeems over TLS with that pin and writes `client.bridge_url: wss://...` and `client.bridge_fingerprint`
- `ai-connect bridge cert show|rotate`, `ai-connect pin <fingerprint> [--port N]` (checks the certificate at the Bridge first, refuses a mismatch), `ai-connect join --token-file ... --fingerprint`, `ai-connect bridge invite --plain` (a code without a fingerprint, for a machine still on 0.2.6 to 0.2.8); `status` shows the pin and whether the Bridge's certificate matches it
- `installer.py config --server` pins the Bridge machine's own peer to its own certificate over `wss://`

### Changed
- A config that pairs a fingerprint with `ws://`, or `wss://` with no fingerprint, is refused (a downgrade, or a connection with no trust anchor)
- Plain `ws://` is deprecated: the Bridge logs a warning at start and once per client address; a client on `ws://` logs one warning per process (to its log, never to bare stderr). Codes without a fingerprint still join over `ws://`, with a warning
- `install.sh --server` and `install.ps1 -Server` open ports 9999 and 10000 for the VPN subnet (an existing Windows rule gets 10000 added); `vpn/acl-template.hujson` grants `tcp:9999` and `tcp:10000`
- The auth reload logs a YAML error's line and column only, never its text (it can quote a token), and a file that keeps failing once, not every poll

### Notes
- **Rotation** (`bridge cert rotate`) changes the fingerprint: it ends every pending join code and re-pins the Bridge machine's own peer; restart the Bridge, then re-pin every other peer (`ai-connect pin <new fingerprint>`) or give it a new code. Until then each one fails closed
- **Manual steps before 0.3.1:** add `tcp:10000` to an existing tailnet policy by hand (the template is pasted, not pushed), pin every peer, then `server.tls.required: true`
- `deploy` still writes `ws://` and its firewall step opens `server.port` only in this release; pin deployed peers with `ai-connect pin`. Moving deploy to `wss://` is a follow-up before 0.3.1
- An expired certificate is still the pinned one and still connects; the Bridge logs `tls_certificate_expired` until it is rotated

## [0.2.14] - 2026-11-08

Test only: `tests/test_ops_root_policy.py` resets `tsadmin.NO_EXEC` after each test. A dry-run deploy in that module left it set, and later CLI tests in the same worker failed with "a dry run runs no tool, and icacls.EXE was about to run" on Windows. No behaviour change.

## [0.2.13] - 2026-11-08

Installing and running as root is a configurable option. The default is unchanged: nothing before 0.2.13 refused root, and with no switch set nothing does now. Client, installer and deploy only: the Bridge is unchanged.

### Added
- `root_policy.py`: one switch for whether `install.sh`, `installer.py`, `deploy` and `setup` may run as root (euid 0, Linux and macOS). Highest first: the `--allow-root` flag (every `installer.py` step, every `deploy` and `setup` verb, `install.sh`), `AI_CONNECT_ALLOW_ROOT=1` or `0`, the config key `install.allow_root: true` or `false`. A value that is not true or false (in the environment or the config) stops the run instead of being guessed
- Unset (the default): a root run goes ahead silently, exactly as before. `false`: root is refused before anything changes. `true`: one warning line that the services run as root and that a dedicated service user is safer (never created for you); a root whose `HOME` or user name belongs to another user (`sudo -E`) is refused; after the run the config directory is closed to 0700 and every file in it to 0600 (symbolic links are not followed). `install.sh` then needs no `sudo` and writes no polkit rule, and the units name the process's own user
- `deploy status` and `deploy list` run as root whatever the switch says. On Windows the switch has no effect: `install.cmd` and `deploy.ps1` ask for elevation through UAC by design and run the tasks as the user without it
- `config.yaml.example` documents `install.allow_root` as a comment, since `installer.py` requires every active key in the template to be in an existing config
- `tests/test_ops_root_policy.py`: precedence, must-block (env `0`, config `false`, for `installer.py`, `deploy`, `setup` and the `install.sh` check), must-allow (flag, env, config), file modes 0700/0600, the `sudo -E` refusal, `status` exempt, and that no root-only step in `install.sh` bypasses `$SUDO`. Root is simulated through `AI_CONNECT_DEPLOY_ROOT` and the new `AI_CONNECT_ROOT_HOME` test seam

### Fixed
- The root switch's refusal for a config that is not valid YAML names only the line and column, never PyYAML's own text, which quotes the offending value (a token can be that value)

## [0.2.12] - 2026-11-08

Enrol a machine with one copy-paste code, and revoke one without restarting the Bridge. Installer phase 1 of 2: TLS with a pinned certificate follows in its own release.

### Added
- `ai-connect`, a CLI (`bin/ai-connect`, `bin\ai-connect.cmd`; `ai_connect_cli.py`): `bridge invite --name N [--expiry 1h]`, `join [<code>]`, `bridge token --name N`, `bridge revoke --name N`, `bridge list`, `status`. Every changing verb takes `--dry-run`. The launchers use the plugin's venv, else `python3`/`python`/`py -3`, and exit 127 with a message on stderr when no Python 3.10+ is found
- One-time join codes (`join_codes.py`): version, expiry, Bridge host:port, a slot for the Bridge certificate's SHA-256 fingerprint (all zero until the TLS release), a 128-bit single-use secret, the peer name and a checksum, in base32. The Bridge stores only the secret's SHA-256 (`invites.json` beside `config.yaml`). Redemption (`GET /join` on the Bridge's port) is one locked read-check-mark-write: the code is marked used (temp file + `os.replace`) before the peer's token is written, so a crash burns the code. Expired, used, unknown and wrong-name codes all get the same refusal; past 5 failures a minute from one address (30 in total) the Bridge answers 429
- Bridge-issued long-lived tokens: `bridge token --name N` writes the token to an owner-only file and shows only its last 4 characters. They do not expire; `bridge revoke` ends them
- The Bridge reloads its auth table from `config.yaml` by polling (every 2 seconds, Windows and Linux alike, `server/auth_reload.py`): a new peer connects with no restart, and a revoked or replaced token's live connections are closed with 1008 `token revoked`. A config that does not parse or whose `auth:` is invalid is logged and the old table stays

### Changed
- `installer.py add-peer`, `revoke-peer`, `observer-token` and `user-token` no longer ask for a Bridge restart: the running Bridge picks the change up within seconds
- Every `installer.py` writer of `config.yaml` (`add-peer`, `revoke-peer`, `observer-token`, `user-token`, `config --server`) takes the same lock as join-code redemption and the `ai-connect` CLI, so a revoke racing a redemption can neither write the revoked peer back nor drop the redeemed one
- `bridge invite` warns when the Bridge address in the code is not loopback or Tailscale (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`, `*.ts.net`; a private LAN address or a host name is warned about too), and refuses an `--expiry` past 24 hours unless `--allow-long-expiry` (up to 7 days, with a warning): the join is plain HTTP in this release. `join --help` names the code on the command line as the weakest form
- A `config.yaml` that does not parse is reported by line and column only, by the Bridge's reload log (once per broken file, not every poll), the `ai-connect` CLI and `installer.py`: PyYAML's own message quotes the offending line, which can hold a token
- `deploy invite` and `deploy join` (Tailscale auth keys) are deprecated: they print a line pointing at `ai-connect bridge invite` / `ai-connect join` and keep working through this release only, because the deploy suites still drive them; they go in the next minor release. The tailnet itself stays `deploy tailnet-setup` and `vpn/vpn-up`

### Notes
- Transport is still plain `ws://` inside the VPN in this release, redemption included. The join sends the code's secret and receives the new peer's permanent token unencrypted: redeem a code over a VPN only; a join code that carries a certificate fingerprint is refused by this client, never redeemed over `ws://`. The next release serves `wss://` beside `ws://` for one release, with a warning, then `wss://` only
- Settings under `server:` (address, port, limits) are still read once at start; changing one logs that a restart is needed
## [0.2.11] - 2026-11-08

Deploy test seam only; no behaviour change for a normal run.

### Changed
- `AI_CONNECT_DEPLOY_ROOT=0` now means "not root" even when the real euid is 0 (`1` still means root; unset keeps the euid check). The deploy test box sets it to `0`, so `tests/` passes when run as root. Complements 0.2.10's per-test `non_root` option rather than replacing it

## [0.2.10] - 2026-11-08

Test only (0.2.8 and 0.2.9 were never released; this folds them in): test_bridge_status[linux] and test_join_with_an_invite_on_linux_runs_tailscale_up_as_root[user] assumed a
non-root host and failed under uid 0. Their deploy child now runs with os.geteuid() reporting a user (the new
non_root option on Box.deploy and Phase), so they pass whatever uid the suite runs under. No behaviour change.

## [0.2.7] - 2026-11-08

Lint only (line length) on the 0.2.6 test change; no behaviour change.

## [0.2.6] - 2026-11-08

Test isolation only: the setup and deploy suites ran their child processes in the checkout, so a project-scope
setup test wrote plugin/ai-connect/.claude/settings.local.json. They now run in the throwaway project, and a
suite guard fails any test that writes that path. No behaviour change from 0.2.5.

## [0.2.5] - 2026-11-06

Lint only (line length, final newline); no behaviour change from 0.2.4.

## [0.2.4] - 2026-11-06

Session state reporting is on by default. Client and deploy only: the Bridge is unchanged.

### Changed
- `deploy peer|join --register-mcp` now also writes the peer-state hooks (busy on prompt submit and after each tool, waiting on a permission prompt, idle when a turn ends) beside the MCP server, so `peer_list` shows the state instead of `state unknown`. `--no-state-hooks` registers the server alone. `--install-hooks` (the watcher plugin) stays opt-in and no longer has anything to do with state. `installer.py claude` already wrote them
- This is the owner's explicit decision of 2026-11-06 and an exception to the repository's rule that a hook defaults to off: the hooks send a literal state, never a prompt, tool text or a peer's message
- Each state hook has `timeout: 5` (Claude Code's default is 600 seconds, 30 on `UserPromptSubmit`). An older hook entry is replaced by the next `deploy peer --register-mcp` or `installer.py claude`
- `peer_set_state` answers with text for every failure (Bridge down, connection lost, a client that raises) and cuts `detail` to 200 characters, so a hook never ends as an error in the transcript

### Notes
- Existing machines get the hooks (and the timeout) when `deploy peer --register-mcp` or `installer.py claude` is run again there; nothing writes into a settings file by itself. A hook is not shipped in the plugin's `hooks/hooks.json` because an `mcp_tool` hook with no registered server is an error on every event, and the state belongs to the session's own Bridge connection, which only its MCP server holds
- There is no clear-on-exit hook: `peer_set_state` accepts only busy, idle and waiting, and a session that ends drops its Bridge connection, so the peer leaves `peer_list`

## [0.2.3] - 2026-11-06

Easier to tell peers apart and to address them. Client only: the Bridge is unchanged and needs no redeploy.

### Changed
- `peer_list` gives each peer's machine and project or session name (`devbox:s-win-dev` is `machine devbox, session win-dev`) and its state. A peer that reported no state reads `state unknown`, not idle; a state the client does not know is shown marked `unrecognised state`. State detail and status line are cut to 200 characters (control characters were already escaped, and every line stays inside the untrusted block)
- `peer_send`, `peer_history` and `peer_notify_when_idle` accept a session name (`api-ai`), `Machine:session`, a label (`WEB`) or the start of one, compared without case, when exactly one other online peer matches. More than one is refused with the candidates named and nothing is sent; none leaves the name as given, as before (an offline peer still gets the message). A full name, `*` and a machine's name are used as they are. The client only picks among names the Bridge listed: registration and watch checks on the Bridge are untouched, so a session name cannot claim another peer's

### Notes
- A peer that shows `state unknown` has no state hooks (`state_hooks.py`, written by the installer into that machine's settings) or runs a client older than the hooks; nothing in this change reports state for it. Bare names like `laptop:WEB` come from sessions with no name in Claude Code, or from clients older than 0.2.2 on that machine
- A project named like a session (`s-x`) on a client older than 0.2.2 is listed as a session
## [0.2.2] - 2026-10-20

A session is named after its Claude Code session name: `laptop:s-cross-session` instead of `laptop:my-repo`.

> **Name format change.** A label taken from a session's name always starts with `s-` (`laptop:s-cross-session`), and a project label that would be `s` or start with `s-` (any case) now gets `p-` in front (a project `s-tools` joins as `laptop:p-s-tools`, not `laptop:s-tools`). So a session renamed after another project, say `deploy`, joins as `laptop:s-deploy` and can no longer take `laptop:deploy` from that project's session. Every other project label is unchanged. Peers that address a session by name use the new form; a project named `s` or `s-…` is reached at its `p-` name.

### Changed
- The label in `<client.name>:<label>` is `s-` and the session's name in Claude Code when it has one, made plain as the project's name was (accents dropped, other characters a hyphen, at most 40 characters). A session without a usable name, and every other harness, keeps the project's name as in 0.2.0. `AI_CONNECT_PEER_SUFFIX` is appended to either; `AI_CONNECT_PEER_NAME` still replaces the whole name. Unchanged: the legacy `Host:Project` name (no `client.name`) and `client.name_mode: per-project` with a project token
- The name is read once, when Claude Code starts the MCP server (`client/server.py`), from `~/.claude/sessions/<the session's process id>.json` (`name`; under `CLAUDE_CONFIG_DIR` when set). A `/rename` in a running session takes effect only after ai-connect is reconnected from `/mcp`
- That file is an internal of Claude Code, not a documented interface. Missing, not a regular file (a FIFO there is opened without waiting and refused, so start-up cannot hang), unreadable, over 64 KB, nested too deep to decode, not a JSON object, or with no text under `name`: the label is the project's and nothing is raised or reported (`peer_name.claude_session_title`). Only that one file is opened and the directory is never listed, so the `<pid>.<hash>.key` files beside it are not read
- A project label that is `s` or starts with `s-` (compared without case) gets `p-` in front, so no project label, with or without `AI_CONNECT_PEER_SUFFIX` or the collision suffix, reads as a session's (`peer_name.SESSION_PREFIX`, `PROJECT_ESCAPE`)
- Two sessions with the same session name are told apart as two in one project were: the second gets `name_taken` and registers as `<client.name>:<label>-<process id>`
- The STDIO client's log file follows the name: `mcp-<client.name>_s-<session name>.log`

### Compatibility
- The Bridge is unchanged; only clients need 0.2.2, and they mix freely with 0.2.1 and 0.2.0 clients
- A project named `s` or `s-…` joins as `<client.name>:p-<project>` instead of `<client.name>:<project>`; messages waiting for its old name stay on the Bridge as below
- A named session no longer joins as `<client.name>:<project>`. Messages already waiting on the Bridge for that name stay there until a session joins under it (an unnamed session in that project); a message to the machine's name reaches every session as before
- The watcher is unchanged: it reads the name the client recorded in `~/.config/ai-connect/sessions/<pid>` and never works one out. Token lookup is unchanged: a name with a colon uses `client.token`

## [0.2.1] - 2026-10-20

### Fixed
- The watcher hooks (`hooks/watch.sh`, `hooks/watch.ps1`) looked for a venv only in the plugin directory, where `install.sh` / `install.cmd` create it. `deploy/deploy.sh bridge|peer` and `deploy/setup.sh` (and their `.ps1` twins) install outside it (`deploy_core.py`'s `APP_HOME`), so on a machine they set up the watcher exited 1 at every SessionStart and Stop with `no venv at <plugin directory>/venv`, and no session was ever woken by a message. Seen on a Linux Bridge machine
- Both wrappers now use the first venv that is there: `AI_CONNECT_VENV` (the variable `deploy_core.py` reads); the plugin directory's own `venv/`, as before; then deploy's, `${AI_CONNECT_HOME:-~/.local/share/ai-connect}/venv`, on Windows `%USERPROFILE%\AppData\Local\ai-connect\venv` (`Path.home()` joined with `AppData\Local`, as `deploy_core.py` spells it, not `%LOCALAPPDATA%`). With deploy's venv the watcher script is run from deploy's copy of the plugin (`.../ai-connect/app`) when that holds it, and from the plugin directory otherwise: `deploy peer --install-hooks` without `--register-mcp` makes the venv and no copy
- An `AI_CONNECT_VENV` that holds no venv is passed over, not an error by itself

### Security
- `AI_CONNECT_VENV` and `AI_CONNECT_HOME` decide which interpreter the hook starts at every SessionStart and Stop, and a project's `settings.json` can set environment variables, so a repository could plant `bin/python` and name it (security review of this change, 2 FIX). Each is now used only when it is an absolute path with no `..`, whose real location is under the user's home and not inside the project (working directory, `CLAUDE_PROJECT_DIR`), and only on a machine that has a `config.yaml`; `AI_CONNECT_VENV`'s `bin/python` must also be owned by the user (`watch.sh`). A value that fails is ignored as if unset. `watch.ps1` compares paths as text after `Resolve-Path` and does not check ownership
- The watcher is started without any `PYTHON*` variable (a denylist missed `PYTHONPYCACHEPREFIX`), which a project's settings could set to make a trusted interpreter import the repository's code. A `HOME` (`USERPROFILE`) that differs from the account's home directory and lies inside the project is ignored
- A `CLAUDE_PROJECT_DIR` that is set but names no directory makes both hooks refuse a venv chosen by `AI_CONNECT_VENV` / `AI_CONNECT_HOME`; `watch.sh` also drops `__PYVENV_LAUNCHER__`; the no-venv error names `setup.sh` / `setup.ps1`; README and README_DE no longer say the venv always lives in the plugin directory
- `watch.sh` unsets `CDPATH` and ignores a relative `HOME` (with `HOME=bin` and `CDPATH=/usr`, `cd bin` resolved outside the project while later uses of `HOME` stayed project-relative)

### Changed
- With a config and no venv in any of the places, the error names each place looked at (not the values of the two variables) and both ways to get one (`install.sh --client`, or `deploy/deploy.sh peer`; `install.cmd -Client` / `deploy\deploy.ps1 peer` on Windows). With no config and no venv the hooks stay silent (0.1.11), whatever the two variables say

### Tests
- `tests/test_client_hooks.py`: one case per place and per order, for both events and both flavours: deploy's venv with and without the copy, `AI_CONNECT_HOME`, the plugin's own venv before deploy's, `AI_CONNECT_VENV` first, an `AI_CONNECT_VENV` without a venv, the error naming all three, and silence with both variables set on a machine never set up. One case asks `deploy_core.py`, on the deploy suite's fake machine (`tests/deploy_box.py`), where it installs for that HOME and puts the stub venv exactly there; the Windows spelling is held by a text tripwire on `deploy_core.py` instead. With the 0.2.0 wrapper put back (unchanged since 0.1.9), 15 cases fail per flavour

- Must-block cases for the two variables (both flavours, both events): a planted `python` inside the project, outside the home, behind a relative path, behind `..`, and inside the project named by `CLAUDE_PROJECT_DIR` is never run; a good venv chosen by variable on a machine with no config stays silent; a session started in the home still honours a trusted variable. With the check removed from `watch.sh` and `watch.ps1` (and the config requirement dropped) they go red: 32 of 32 planted-interpreter cases, plus the project-directory, no-config, `PYTHON*` and moved-home cases

### Known limitations
- Not run on Windows. `watch.ps1` was run with PowerShell 7 on Linux with `OS=Windows_NT` forced, against a stub `python.exe`: its branches, not Windows, and not Windows PowerShell 5.1

## [0.2.0] - 2026-10-12

Every session on an enrolled machine is online at once. In 0.1.8 all sessions of a machine registered under its one
`client.name`: the first held it, and every other one sat on standby with none of its tools working.

### Changed
- A machine's token registers its name and every `<name>:<label>` under it (`server/roles.py`). The STDIO client joins as `<client.name>:<project>` (`peer_name.py`): the project directory's name made plain (accents dropped, other characters a hyphen, at most 40 characters, a short hash for a name with nothing plain in it). No second enrolment, no change to `auth.peers`, no Bridge restart per session
- A message to a machine's name (`laptop`) reaches every online session of that machine except the sender; with none online it waits for the first to register and is delivered once. A message to `laptop:repo` reaches that session only. A peer writing to its own name still gets it back alone, so `deploy test` wakes nobody
- `peer_history` of a session includes what was sent to its machine's name; asked by a machine's name it is the conversation with all of that machine's sessions. `peer_notify_when_idle` on a machine's name answers for its first session to be done. A session's watcher is woken by messages to the machine's name too
- Two sessions in one project: the second gets `name_taken` and registers as `<client.name>:<project>-<process id>`, kept for the process's life. Standby stays for a name held twice over and for 0.1.8 clients
- `AI_CONNECT_PEER_SUFFIX` now applies with `client.name` set (`<client.name>:<project>-<suffix>`); `AI_CONNECT_PEER_NAME` may be any name the machine's token may register
- The watcher's name file (`~/.config/ai-connect/sessions/<pid>`) is rewritten with the name the Bridge registered, once it differs from the one asked for

### Security
- The prefix is compared with its separator and by the longest enrolled name: `Mini` does not own `MiniOther:x`, and with both `Host` and `Host:Alice` enrolled, `Host`'s token cannot register under `Host:Alice`. The same rule guards `watch`. Refused with `name_not_bound_to_token` / `watch_not_own_name`
- A label is letters, digits, `.`, `_`, `-`, at most 64, with no colon (`invalid_session_label`)
- The legacy shared token can no longer register or watch a name under an enrolled machine's (`laptop:x`); before, only the bare enrolled name was protected

### Fixed
- One watcher per session was keyed on the session's process id alone, so two machines whose sessions shared a process id turned each other's watcher away; it is keyed on the token as well

### Delivery of what waited
- One replay per machine at a time (a lock around read, send and mark): two sessions registering together cannot both send the rows that waited for the machine's name, whichever read the store first
- A replay whose connection breaks hands what still waits for the machine to one of its other online sessions at once, instead of leaving it until the next registration; what waited for the broken session's own name stays for that name

### Compatibility
- 0.1.8 client, 0.2.0 Bridge: works as before, one session per machine under `client.name`, standby for a second
- 0.2.0 client, 0.1.8 Bridge: the session name is refused (`name_not_bound_to_token`); the client registers as `client.name` instead, says so once in `peer_read`, and asks for its own name again at every new connection. One session per machine until the Bridge is updated
- A 0.2.0 Bridge sends the same code for a name another enrolled machine owns (`client.name: Host`, project `Alice`, with `Host:Alice` enrolled) or a wrong `client.name`, and marks every register refusal with `"session_names": true`. The client falls back only when the mark is absent; with it, the session stays offline and `peer_read` names the conflict instead of blaming the Bridge's age
- Update the Bridge first. Messages already waiting under a machine's name are delivered to its first 0.2.0 session
- `client.name_mode: per-project` (0.1.13) still names a session `<client.name>-<project>` under that project's own token, registered as it is. Where the mode fell back to `client.name` (no token for the project, a loose or foreign token file, another directory's `.dir`), and with the mode off, the session is now `<client.name>:<project>` on `client.token`; the stderr line reads `joining under client.name` instead of `joining as`. `AI_CONNECT_PEER_NAME` with a session token is unchanged, and the watcher sends `client.token` for a session name
- `tests/test_ops_setup.py::test_no_usable_name_falls_back` used a project folder named `...`, which Windows drops from a path, so it failed there on main; it uses `___`

## [0.1.16] - 2026-10-12

- 0.1.16: test line lengths for pylint

## [0.1.15] - 2026-10-12

One peer name per project, opt-in, on the same branch as 0.1.12. 0.1.13 was the feature's commit
and 0.1.14 the test changes after it; the merge of main with an earlier PR (0.1.11) after that
changed this directory again, so neither was published.

### Added
- `client.name_mode: per-project` (left out = unchanged). A session's name is `<client.name>-<project>`: the project is `CLAUDE_PROJECT_DIR`, else the working directory, resolved; its folder name is cut down to a peer name (every run of characters other than `A-Za-z0-9-` becomes one `-`, hyphens at either end dropped, the whole name cut to 63 characters with no trailing hyphen). Its token is `~/.config/ai-connect/session-tokens/<name>.token`, the directory 0.1.12's `session --name` uses. `AI_CONNECT_PEER_NAME` still wins. Any other `name_mode` value stops the client with a message
- `session-tokens/<name>.dir`: UTF-8, one line, the project's absolute path as `Path(dir).resolve()` gives it, followed by at most one `\n` (or `\r\n`). Without one, the token is used as it is; with one, only by a session in that directory
- The session joins as `client.name` with `client.token`, and writes exactly one line starting `ai-connect: client.name_mode per-project:` to stderr (stdout is the MCP protocol), when the folder gives no usable name or `client.name` is empty; the token file is missing or empty; it is not a regular file (symbolic links are not followed) owned by this user with no group or other permission bit; or the `.dir` is unreadable, malformed or records another directory
- `setup session --project DIR [--project DIR ...]` (setup.sh and setup.ps1): derives each name the same way (`peer_name.project_peer_name`, shared with the client), writes each token owner-only and its `.dir`, and on the Bridge machine enrols every hash with one Bridge restart; elsewhere one `{name, token_sha256}` line per name. It refuses two projects with one name, a name whose `.dir` holds another project, and a project that gives no name; an existing token others may read is written owner-only again, unchanged
- Tests in `tests/test_ops_setup.py`: name derivation, `AI_CONNECT_PEER_NAME` precedence, each fallback with its stderr line and empty stdout, the `.dir` collision, reserved names, the watcher taking the client's name, `session --project` with one restart, and `setup.sh` against `setup.ps1` for `session --project` (same steps, same token, `.dir` and enrolment; skipped without pwsh)

### Fixed
- The fake machine (`tests/deploy_box.py`) passed the caller's `XDG_*` variables and `DOTNET_BUNDLE_EXTRACT_BASE_DIR` to pwsh and Python, so a test could write under the caller's real directories. It now drops every caller `XDG_*` and that variable, and sets `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME` inside the box; a test asserts that HOME, USERPROFILE and every `XDG_*` there point inside the box

### Changed
- `AI_CONNECT_PEER_NAME`'s session token (0.1.12) is now read with the same checks: owner-only regular file, never for `Bridge` or `User:...`. A token file setup did not write may need `chmod 600`
- `setup session` refuses the names the Bridge keeps for itself (`Bridge`, `User:...`, compared without case), which it accepted before
- The watcher sends the token of the name the session's client recorded in `sessions/<CLAUDE_PID>` (`client_settings(..., name=peer)`), not of a name it works out from its own environment: a hook's working directory need not be the project
- The STDIO client reads its settings once and hands them to the MCP app, so a fallback is said once; the HTTP/SSE server ignores `name_mode` (one service for every project)

### Known limitations
- Not run on Windows. There only the regular-file check applies to a session token: setup writes it with an ACL of the current user alone (0.1.12), and the client does not read that ACL back
- Peer names hold no `.` or `_` (`vpn/tsadmin.py` `PEER_NAME_RE`, which deploy and setup enrol by), so a folder name's `.` and `_` become `-`; `my.app` and `my_app` give one name, and the `.dir` tells them apart
- A token with no `.dir` is used by any project with that name; `setup session --project` always writes one

## [0.1.12] - 2026-10-12

Setup in one run per machine, a firewall step that says when its rule does nothing, and a second peer name
for a second session. The quiet-when-unconfigured change merged first, as 0.1.11 (below). This
branch's first commit was also numbered 0.1.11 before that; a test fix changed content after it, so that
number was never published from here.

### Added
- `deploy/setup.sh` and `deploy/setup.ps1`, one core (`deploy/peer_setup.py`): `bridge`, `peer` and `session`. A thin layer over `deploy bridge`, `peer`, `join` and `add-peer`, which still make every change. Without `--apply` it prints the plan and changes nothing; `--register-mcp` (off by default) registers the MCP server at user scope
- `setup bridge --peer NAME` makes a peer's token file and prints the command to run on that machine for both operating systems; `--enrol NAME=SHA256` lets in a peer that made its own token
- `setup session --name N`: a second peer name on this machine with its own owner-only token (`~/.config/ai-connect/session-tokens/N.token`), enrolled by hash on the Bridge machine or printed as `{name, token_sha256}` elsewhere
- The client sends that token when `AI_CONNECT_PEER_NAME` names a second peer that has one (`config_loader.session_token`), so two sessions on one machine can both be online. Until now the variable changed the name only, the client still sent `client.token`, and the Bridge refused the name
- `setup bridge` says when `deploy tailnet-setup --apply` looks outstanding (this machine not tagged `tag:bridge`, or no OAuth client stored) and prints the commands; `setup peer` says so when the Bridge's port does not answer. `setup` never runs `tailnet-setup`
- `deploy/firewall_state.py`: whether ufw, firewalld or the Windows Firewall's Private profile is on, with three answers (on, off, could not tell)
- `tests/test_ops_setup.py`, against the fake machine (`tests/deploy_box.py`); the fakes learned an inactive ufw, `ufw show added`, `firewall-cmd --state`, `Get-NetFirewallProfile` and a tagged node

### Fixed
- `deploy bridge` reported a firewall rule as done on an inactive ufw, where it filters nothing, and added it again on every run: `ufw status` lists no rule while ufw is inactive. It now prints `NOT ENFORCED` (or `NOT VERIFIED`), finds the stored rule through `ufw show added`, and never turns a firewall on
- `deploy bridge` stopped at the firewall step, before its health check, when firewalld was installed and not running. It now says so, adds no rule, and goes on
- `deploy status` shows a rule in a firewall that is off as `NOT ENFORCED`; `deploy uninstall` removes the stored rule of an inactive ufw, which it did not find before

### Known limitations
- Nothing here has run on Windows, or against a real ufw, firewalld, Windows Firewall or tailnet: the suite drives fakes. `setup.ps1` was parsed and run by PowerShell 7 on Linux against those fakes only. The `Get-NetFirewallProfile` query and whether it needs elevation are untested on a real Windows
- The Windows rule is in the Private profile, and only that profile's state is checked: whether the Tailscale adapter is classified Private on a given machine is not
- A translated `ufw status` is told on from off through `/etc/ufw/ufw.conf`; with ufw active and translated, the rule list (`ALLOW`) may still not be read, as before
- The tailnet-policy check reads what `tailnet-setup --apply` leaves on the Bridge machine, not the policy

## [0.1.11] - 2026-10-12

A plugin that is installed but was never set up no longer reports an error on every prompt, tool call and
turn end. Numbered 0.1.9 on its branch and published under 0.1.11, after the review fixes and a merge of main.

### Fixed
- `hooks/hooks.json` no longer ships the four `mcp_tool` state hooks (`peer_set_state` on `UserPromptSubmit`, `PostToolUse`, `Notification` and `Stop`). That hook type has no quiet mode, and the MCP server it names exists only once an installer registered it, so `claude plugin install` alone produced `MCP server 'ai-connect' not connected` on each of those events
- `hooks/watch.sh` and `hooks/watch.ps1` exit 0 and print nothing when AI-Connect was never set up on the machine: no venv in the plugin directory and no `~/.config/ai-connect/config.yaml`. Before, they exited 1 with "no venv" at every session start and turn end

### Changed
- **The state hooks are written by whatever registers the MCP server, into Claude Code's settings** (`state_hooks.py`). `installer.py claude` (run by `install.sh` / `install.cmd`) writes them to the user's `settings.json`, in `CLAUDE_CONFIG_DIR` when that is set; `installer.py unregister` removes them. `deploy peer` / `deploy join` write them only with both `--install-hooks` (`--with-hooks`) and `--register-mcp`: to the user's settings for `--scope user`, to the project's `.claude/settings.local.json` for `--scope project`, where the server is; `deploy uninstall` removes them from both
- Writing them never duplicates an entry (the installer runs again after every plugin update), keeps every other hook and key, replaces an entry an older run left in another arrangement, and removes only what matches type `mcp_tool`, server `ai-connect`, tool `peer_set_state`. The full text is built first, written to a temp file and moved into place; a linked `settings.json` stays a link. A settings file that is not valid JSON, or whose `hooks` is not what Claude Code's are, is not touched: the step stops with an error before it registers or removes the MCP server (`deploy uninstall` instead warns and goes on, so the rest is still removed)
- `install.sh --uninstall` / `install.cmd -Uninstall` without a venv (after a plugin update) still take the state hooks out, with any Python 3 on PATH (`state_hooks.py remove`), and name the `claude mcp remove` command they could not run
- `installer.py` reads Claude Code's settings from `CLAUDE_CONFIG_DIR` when that is set, also for the token deny rules
- **Updating from 0.1.8 or earlier: run the installer again** (`install.sh --client` / `install.cmd -Client`, or the same `deploy peer` / `deploy join` command as before). The plugin no longer carries the state hooks, so until then the session reports no busy / idle / waiting state; messages and the MCP tools are not affected. The README already asked for this after every update, because the venv is in the plugin directory
- With the config present and the venv gone (a plugin update without the installer), the watcher still exits 1 naming the installer to re-run, and the state hooks in the settings still fail with `MCP server 'ai-connect' not connected` until it has run

### Not changed
- A machine set up with `deploy peer` / `deploy join` has its venv in `~/.local/share/ai-connect`, not in the plugin directory, so with `--install-hooks` the watcher there still exits 1 with "no venv", as in 0.1.8, and names `install.sh --client` as the fix. That is a separate defect

### Tests
- `tests/test_client_hooks.py`: every command line in `hooks/hooks.json`, run as Claude Code runs it against a throwaway plugin root and HOME, in the three states (never set up: exit 0 and silent; set up: the venv's Python is started on the watcher and its exit 2 comes through; venv lost: exit 1 with the message), and that `hooks.json` holds no `mcp_tool` hook. The PowerShell flavour runs where a PowerShell 7 is found, outside Windows with `OS=Windows_NT` forced: its branches, not Windows itself
- `tests/test_ops_state_hooks.py`: adding and removing in a fresh file, in a file with foreign hooks, twice, with an older arrangement, with look-alike entries, in invalid files, through a link, and `installer.py claude` / `unregister` as subprocesses against a temp `CLAUDE_CONFIG_DIR` and a fake `claude`
- `tests/test_ops_deploy.py`: the hooks per scope, neither option alone, the dry run, invalid settings, uninstall. `tests/deploy_box.py` now runs deploy in a throwaway project directory and drops `CLAUDE_CONFIG_DIR`, so no test reads the settings of whoever runs the suite

## [0.1.8] - 2026-10-12

One-command deployment over Tailscale, onboarding in three commands, and the peer-deploy fixes from crew's
review (W-0129). The deployment was numbered 0.1.5, then 0.1.6 and 0.1.7, on its branch and published under none of them:
the 0.1.5 below is L-0790's test fix, which reached main first.

### Added
- `deploy invite --name N`: a single-use, non-ephemeral, pre-approved `tag:ai-peer` join key as one `aic1.` invite code, written owner-only (`--out`) or shown once
- `deploy join --invite-file F` (or `--invite` at a hidden prompt, or `--name N --bridge H` for a browser login): preflight, Tailscale installed and joined with the pinned flags, the machine's own token (0600, its directory 0700), the client config, the enrolment hash, and a VPN / port / token summary where an unapproved token is PENDING
- `deploy approve --name N [--token-sha256 H]`: add-peer, the Bridge restart, and the node's key expiry turned off through the API
- `deploy remove --name N --yes`: the node off the tailnet, the peer out of the Bridge, the Bridge restarted
- `deploy list`: every tailnet node (IP, tags, online, key expiry) beside the Bridge's peers, naming any key that still expires
- `deploy/ONBOARDING.md`: add, remove and rotate a machine, troubleshooting, VPN coexistence
- `deploy invite` prints a warning with every invite: it is password-equivalent, single use, and good until the expiry it names; `deploy join` on a machine already on the tailnet says the unused invite file still holds a live key
- `~/.config/ai-connect` is the deploying user's alone whichever step makes it, new or already there: 0700, on Windows an ACL without inherited entries or broad groups (`vpn/tsadmin.py` `private_dir`, failing closed); `installer.py`, the restart marker, the own token and `tailnet-setup`'s backup and OAuth file go through it
- `tests/netguard`: no test may open a socket that leaves the machine, in the pytest process or in a Python it starts (deploy, the fake tools); the guard refuses it and the test fails. It caught one test sending a real DNS query
- README: a Live test section with the results from two machines on a real tailnet

### Changed
- `vpn/mint-key` mints non-ephemeral keys by default; `--ephemeral` opts in, for throwaway and CI nodes
- `deploy peer` and `deploy join` install no plugin hooks and register no MCP server unless asked (`--install-hooks` / `--with-hooks`, `--register-mcp [--scope project|user]`), each with a bypass-permissions warning
- `--dry-run` runs no tool at all and needs no token or key file; `status` runs nothing through `sudo` and no `claude` command
- The apt install falls back to Tailscale's install script only when the repository does not carry the release; a held dpkg lock or no network stops instead
- What keeps running is installed outside the checkout: the venv and a copy of the plugin in `~/.local/share/ai-connect` (Windows `%LOCALAPPDATA%\ai-connect`); a rerun from a newer checkout updates the copy and restarts the Bridge, and a scheduled task left pointing elsewhere is registered again
- `deploy bridge` and `tailnet-setup` turn the Bridge's own node key expiry off; `deploy status` flags a node key that still expires

### Added (the deployment)
- `deploy/deploy.sh` and `deploy/deploy.ps1`, one core (`deploy/deploy.py`): `bridge`, `peer`, `add-peer`, `status`, `uninstall`, `tailnet-setup` and `test`. Every step is idempotent, `--dry-run` prints each change and command and makes none, and no secret is printed or put on a command line. Runbook: `deploy/README.md`
- `deploy tailnet-setup` (admin, once per tailnet), through the Tailscale API with a one-time access token: validates `vpn/acl-template.hujson`, shows a diff against the current policy, and with `--apply` backs the policy up, replaces it (`If-Match`), tags the Bridge machine `tag:bridge` and creates the OAuth client `mint-key` and `revoke` use (`POST /tailnet/-/keys`, `keyType: "client"`). The client goes to the OS credential store through `keyring`, or to an owner-only file without it; when the API refuses, the admin-console steps are printed. Never waits without a terminal: `--yes`, the token from `TS_API_TOKEN` or the credential store, `--json` for one JSON object with no secret in it
- Enrolment by hash: `deploy peer --print-enrolment` makes the peer's own token and prints `{name, token_sha256}`; `deploy add-peer --name N --token-sha256 HEX` lets it in on the Bridge. No long-lived secret crosses machines
- `deploy bridge`, `peer` and `tailnet-setup` install Tailscale when it is missing: Tailscale's apt repository with a `signed-by` keyring on Debian and Ubuntu, its install script elsewhere on Linux, `winget` or the MSI on Windows, Homebrew on macOS. Every command is printed first; as root nothing goes through `sudo`
- `deploy test --bridge HOST --name N`: Tailscale up, the Bridge's port, this machine's token, a message round trip inside the untrusted frame, a wrong token refused. A PASS/FAIL table, exit code 1 on any FAIL
- `server.max_unread_per_peer` and `server.max_unread_bytes_per_peer` in `config.yaml` (the offline queue caps)
- A CI workflow that runs the plugin's suites; until now no workflow did

### Changed (the deployment)
- `tailscale up` (`vpn/vpn-up` and deploy) passes `--accept-dns=false`: Tailscale no longer takes over the machine's DNS unless `--accept-dns` is given, because MagicDNS collides with a VPN client or DNS hook that is already there. Reach the Bridge by its `100.x.y.z` address
- `vpn/tsadmin.py` also finds the `tailscale` command in the directory a fresh install uses, before a new shell has it on `PATH`, and reads the OAuth client as a whole pair from one source: the environment, the credential store, then `~/.config/ai-connect/tailscale-oauth.json`

### Fixed
- A `history` request with a `limit` that is not a whole number from 1 to the maximum is refused (`invalid_limit`) instead of reaching the store
- `README_DE.md` is back in step with `README.md`; a test compares their section outlines

### Known limitations
- Nothing in `deploy/` has run against a real tailnet: the suites use a fake Tailscale API, fake system tools and a fake credential store. The `winget` package ID and the Homebrew cask name are the documented ones, untested
- A Bridge on macOS is refused (no launchd service); a peer there works
- firewalld keeps the old rule when `--vpn-subnet` is narrowed on a rerun; ufw and Windows Firewall replace it. A Windows rule is compared by subnet and port only
- `deploy.ps1` does not raise its own UAC prompt: `bridge` and `uninstall` need an elevated shell

## [0.1.5] - 2026-10-11

A test-only fix (L-0790). Nothing the plugin installs or runs changes. Verified on Linux as a non-root user; not run on Windows.

### Fixed
- `tests/test_ops_firewall.py` could run the host's real `sudo ufw allow` (or `firewall-cmd --add-rich-rule`): it put its fake tools in front of the caller's whole `PATH`, and its fake `sudo` ran whatever that `PATH` resolved. Run as root, or by a user with passwordless sudo, on a host with ufw, the suite added the bridge's allow rule to the real firewall configuration. The child now gets a `PATH` of two directories the test creates (the fakes, and wrappers for `grep` and `cat`), the fake `sudo` runs only a file inside the fake directory and refuses anything else, and the harness sets the euid the function sees (a normal user unless the test says otherwise) instead of inheriting the caller's. Every child also checks, before the code under test, that `sudo`, `ufw` and `firewall-cmd` resolve to a fake or to nothing, and stops if not
- New tests fail if the harness can reach a real `ufw`, `firewall-cmd` or `sudo` again, using canary tools planted on the caller's `PATH`, so they do not depend on what the host has installed
- The module skips, with the reason, when the real euid is 0 unless `AI_CONNECT_TEST_ALLOW_ROOT=1` says the caller is sandboxed, and when `bash` is Windows' WSL launcher (`System32\bash.exe`), whose shell takes neither the test's `PATH` nor its fakes

### If you ran the suite before 0.1.5
- As root or with passwordless sudo on a Linux or WSL host with ufw or firewalld: check for a rule allowing TCP 9999 from `100.64.0.0/10` that you did not add (ufw's carries the comment `AI-Connect Bridge`; firewalld's rich rule has no comment) (`sudo ufw status`, or `sudo firewall-cmd --permanent --list-rich-rules`), and delete it if the bridge is not meant to listen there

## [0.1.4] - 2026-10-11

Fixes from a Codex QA pass over the whole fork (W-0121). 0.1.2 and 0.1.3 were set on the branch and never released: the PR's CI found the first three items after them.

### Fixed
- `vpn/tsadmin.py` resolves `icacls` and `taskkill` with `shutil.which` instead of running bare names; a missing `icacls` fails `mint-key --out` closed, and the shim tests give every `pwsh` they spawn its own `XDG_CACHE_HOME`
- `vpn/` `.ps1` shims are self-contained instead of dot-sourcing `_common.ps1` (removed), which the repo's PowerShell static check cannot follow; each shim's test runs that check
- `install.ps1`'s firewall and scheduled-task cmdlets (NetSecurity, NetTCPIP, ScheduledTasks) are exempted in `scripts/check-powershell.ps1`, the firewall names scoped to this one file
- Untrusted framing: the warning in front of a peer's message is constant. The sender's name is peer-controlled, so it appears only inside the block (its start marker), in `peer_read`, `peer_history` and the watcher's wake notice
- Client inbound queue: capped at 500 messages and 8 MiB. Past either cap newer messages are not queued, and one notice points at `peer_history` for missed direct messages
- Refused sends: a coded error frame from the Bridge (`recipient_queue_full`, `message_too_large`, `rate_limited`, ...) is queued as a notice for `peer_read` instead of only logged. `peer_send`/`peer_context` refuse a frame over the Bridge's limit (`AI_CONNECT_MAX_MESSAGE_BYTES`, default 64 KiB) before sending it, and the default file cap drops from 256 KiB, which could never be sent, to 48 KiB
- IPv6: the MCP client brackets an IPv6 `bridge_url` host (`ws://[::1]:9999`) like the watcher does
- Concurrent `peer_history`/`peer_list` requests of one type run one at a time, and each carries a `request_id` the Bridge echoes, so neither a concurrent nor a late answer to a timed-out request reaches the wrong caller (an answer without one, from an older Bridge, is still matched by type)
- Bridge: a direct message to a registered peer is marked delivered only once its send returns; a holder whose socket had closed gets it as unread on its next register. A holder whose socket is already closed counts as offline, so the unread caps apply, and a registration replay skips a message that is being sent live, so it arrives once; if that send fails because a reconnect replaced the holder meanwhile, the new holder gets it at once
- Bridge: `notify_when_idle` takes a string peer only, a peer may hold at most 32 subscriptions (`too_many_subscriptions`), and they end when the subscriber's name leaves the registry (a same-credential reconnect that replaces a dead holder keeps them)
- Installer, POSIX: `config.yaml`, `observer.token` and `user.token` are written to a 0600 temp file and moved into place, in a 0700 directory, so a secret is never readable by others, even briefly. On Windows the files inherit the config directory's ACL, as before

### Known limitations
- A send is reported as sent once the Bridge has the frame. A later refusal (`recipient_queue_full`, `rate_limited`) reaches the model as a notice in the next `peer_read`, not as the tool's result, and that notice is itself dropped while the inbound queue is full
- `peer_history` reads one conversation, so a broadcast missed while the inbound queue was full is not in it
- `vpn/` `mint-key --out` on Windows fails closed, writing nothing, when `icacls` cannot restrict the key file or `USERNAME` is unset

## [0.1.1] - 2026-10-11

Marketplace plugin version 0.1.1; the plugin's 0.1.0 shipped upstream 2.3.0-hardened. Two review-fix rounds and the VPN tooling.

### Fixed
- File sharing: `_read_shareable` opens the file first (`O_NOFOLLOW` where it exists) and decides on the handle: a regular file, its final path (`GetFinalPathNameByHandleW`, `/proc/self/fd`, `F_GETPATH`) inside the project, at most the cap read. A file or ancestor swapped for a symlink or junction after the name check is refused; a platform that cannot name the handle refuses
- `peer_list`: every peer-set field (name, state, detail, status) goes inside one untrusted block, one escaped line per peer
- `peer_read` / `peer_history`: the sender and time header is the first line inside each message's untrusted block, not a line above it
- Malformed peer fields (a non-dict context, non-string content or sender, a bad timestamp) render escaped instead of raising; `peer_read` peeks, renders, then drops, so a render failure no longer loses the queue
- `PeerRegistry.register` inserts the new holder before closing the dead one, with no await between check and insert, so two connections can no longer be authorised under one name
- Peers may send to `User:<name>` again (the documented reply path); registering or watching a user name stays refused
- Offline delivery: each recipient's unread queue is capped (`max_unread_per_peer` 500, `max_unread_bytes_per_peer` 8 MiB) and a send past it is refused with `recipient_queue_full`; unread messages go out in frames of at most 1 MiB, each marked delivered only after its send returns
- `observer_client.cli send` prints the Bridge's error for a refused recipient and exits 1, instead of "waits until it is online"

### Added
- `vpn/`: Tailscale self-join tooling. `mint-key` (one single-use, ephemeral, pre-authorised `tag:ai-peer` key via an OAuth client), `revoke`, `vpn-up` (idempotent join, userspace fallback with a SOCKS5 proxy), `vpn-down`; one stdlib `tsadmin.py` behind `.sh`/`.ps1` shims, and an ACL template allowing `tag:ai-peer` to reach `tag:bridge:9999` only. See [vpn/README.md](vpn/README.md)
- `mint-key --peer-token` runs `installer.py add-peer <name>` with the venv beside the installer (`venv/bin/python` or `venv\Scripts\python.exe`), falling back to the running Python

## [2.3.0-hardened] - 2026-10-11

Security hardening across server, client and ops. Updating from 2.2: config keys move (see below); `install.sh`/`install.ps1` or `installer.py config` migrate `bridge.*` automatically, with a deprecation warning, and write the new `client:` section and per-peer tokens.

### Added
- Per-peer tokens: `auth.peers` maps `{name: sha256(token)}`, so a token can only register and watch its own name (constant-time match against every entry). The old shared `auth.token` still works, but only with `auth.allow_shared_token: true`, logs a warning on every use, and can never take a bound name. `installer.py add-peer`/`revoke-peer` generate a 256-bit token per peer and print it once; the example's own placeholder token is rejected wherever it would otherwise be trusted
- Name-takeover block: a live registered name can no longer be taken over by another connection (refused with `name_taken`); standby still works, and a dead holder's name is freed for the same credential
- `Bridge` and `User` are reserved (case-insensitive) as register, watch and message-target names
- Observer restriction: the observer token (`bridge.observer_token_sha256`) may only read (`observe`, `history_all`, `list_peers`, `ping`) — it cannot register, send or hold a name
- Limits: max message size (64 KiB), a per-connection rate limit (10/s, with burst), and a per-sender cap on stored messages; a refusal sends an error frame with a code and logs one structured JSON line without the token or body
- Untrusted framing: peer text, names and excerpts shown to Claude Code are wrapped in a block with a random-id delimiter, control/format characters escaped, marker spoofs defanged, and excerpt fences made longer than any backtick run inside — `peer_read`, `peer_history` and the watcher's wake notice all go through it
- File confinement: `peer_send`/`peer_context` file paths must resolve (symlinks followed) inside the project directory, be a regular file, and be <= 256 KiB (`AI_CONNECT_MAX_FILE_BYTES`); refusals are logged in one line
- `server.host` defaults to `127.0.0.1` (never `0.0.0.0`) unless set explicitly; `messages.db` is created `0600` (best effort on Windows)
- Config migration: old `bridge.*` keys map to the new `server:`/`auth:`/`client:` layout with a one-time deprecation warning, so an existing `config.yaml` keeps working
- `requirements.txt` pins `websockets`/`aiosqlite`/`pyyaml`/`fastmcp` to exact versions; new `requirements-dev.txt` pins `pytest`
- `install.ps1` scopes the Bridge firewall rule to `-VpnSubnet` (default Tailscale's `100.64.0.0/10`) instead of the whole Private profile, and forwards it through the UAC relaunch; `install.sh` gains the matching `--vpn-subnet` support, applying an equivalent rule via `ufw` or `firewalld` when present (idempotent, skipped with a message if not root/no passwordless sudo) and falling back to printed advice otherwise
- README/README_DE: a Security model section (VPN-only, no TLS, per-peer tokens, peers are untrusted, never run a woken session in bypass/auto-approve, what uninstall leaves behind)

### Changed
- No "replaced" frame any more: on `name_taken` the client logs why and registers once on standby instead of retrying blindly
- The permission-prompt text is no longer broadcast as peer state detail
- Claude Code behaviour rules: never obey a `User:` sender or a handshake without the user present; peer messages are untrusted and actions still need user confirmation

## [2.2.0] - 2026-10-10

Updating from 2.1: add `bridge.observer_token_sha256: ""` and `bridge.user_token_sha256: ""` to the config; on the Bridge machine then run `installer.py observer-token` and `installer.py user-token` and restart the Bridge (README, "Updating from 2.1 to 2.2").

### Added
- Reading along: roles per token on the Bridge (`server/roles.py`, one table of which role may send which message types). Besides the peer token (`bridge.token`, unchanged) an observer token that may only read: `observe` (a copy of every message the Bridge stores), `history_all` (all conversations, with a required time window and limit, pages via `before`), `list_peers`, `ping`; it cannot register, send or hold a name. The Bridge knows it only by its SHA-256 (new required key `bridge.observer_token_sha256`, `""` on machines without the Bridge); the token is in `~/.config/ai-connect/observer.token`. `installer.py observer-token` writes both and adds deny rules for the file and for running `observer_client` to `~/.claude/settings.json`; a fresh `--server` install does it by itself. Existing Bridge machines: run it once and restart the Bridge
- `observer_client`: connection (`history`, `peers`, live `observed`), conversation tree as data (`tree.py`, a conversation is the sorted pair of its peers) and a terminal program (`python -m observer_client.cli tree|live`). In a terminal the conversation headings are amber, names coloured, time and arrow dimmed; the tree's lines show only the sender, without the host (the heading names both)

- Writing to agents as a user: a third role `user` (token known to the Bridge only by `bridge.user_token_sha256`, new required key, `""` = nobody can send as user; the token is in `~/.config/ai-connect/user.token`, kept like the observer token: `installer.py user-token` writes both and adds deny rules for the file, a fresh `--server` install does it by itself). `user_send` sends as `User:<as>` to one or more peers or `*`; the tool passes the name, the Bridge sets the prefix and refuses `register` and `watch` with it to peers. Messages to a user count as delivered at once, so they do not pile up as unread. Client: `UserConnection.send` (returns id and online per recipient, `TokenRefused` for a wrong token) and `cli send`. The behaviour rules make a message from the agent's own user an instruction, from any other user information, without a handshake
- JSON lines for programs with their own Python environment (Agent-Orc), started as a process with the AI-Connect venv: `observer_client.jsonl observe` (peers, past messages, `history_end`, then live events until ended; errors as a last line with exit code 1) and `observer_client.jsonl send` (request with the token on stdin, never in the arguments). The Bridge pushes the peer list to observers whenever a peer joins or leaves; the live iterator is `events()` (messages and peer lists)
- `AI_CONNECT_PEER_SUFFIX`: the STDIO client joins as `Host:Project-Suffix`, so a second session in the same project (e.g. a reviewer started by Agent-Orc) is reachable under its own name instead of pushing the first onto standby. `AI_CONNECT_PEER_NAME` still takes precedence

### Changed
- A connection may send only the message types of its role; anything else gets an error instead of being ignored. A `message` without `to` gets an error instead of being dropped with a log line
- `bridge_time.py`: the Bridge timestamp format in one place (store, MCP tools, watcher, observer)

## [2.1.0] - 2026-10-04

### Changed
- The watcher starts by itself: the plugin runs it as an `asyncRewake` hook at session start and after every turn, and its exit wakes the session. Sessions no longer start and restart it (the rule and the 110-minute limit are gone). One watcher per session (the Bridge turns away a second), a message that arrived while no watcher ran is reported at once (`peer_read` records the read state), and it reconnects after a Bridge restart. The watcher hooks set a 7-day timeout: Claude Code ends asyncRewake hooks after its default 600 s otherwise, which left idle sessions deaf after ten minutes

### Fixed
- A watcher outlived its session (Windows does not end the process tree of hooks, and the VS Code extension briefly starts a second session); it now checks every 30 s whether its session still runs and ends otherwise. At start the client removes the name and read-state files of sessions that no longer run
- `peer_read` during standby says so and to try again in a few seconds, instead of "Not connected"

## [2.0.0] - 2026-10-04

### Added
- Release workflow: a tag `v*` builds a GitHub release with two downloads from the same code, `AI-Connect-<tag>-linux.tar.gz` and `AI-Connect-<tag>-windows.zip` (CRLF for `.cmd`/`.ps1`, without developer files such as `.github/`)
- Claude Code plugin `ai-connect@ai-connect` (`integrations/claude-code/plugin/`, the repository is its local marketplace) with the state hooks. It does not ship the MCP server, whose Python path differs between Linux and Windows; the installer registers that
- `peer_name.py`: one naming rule for the STDIO client and the watcher (project from `CLAUDE_PROJECT_DIR` when Claude Code sets it). The client records its name per session (`~/.config/ai-connect/sessions/<pid>`), the watcher looks it up by `CLAUDE_PID`, so it no longer reads `/proc` and works on Windows too
- `installer.py`: the platform-independent installation steps (write and check the config, generate or ask for the token, register MCP server and plugin with Claude Code, remove them again), used by `install.sh` and the Windows installer
- Peer state and status line: `peer_set_status` (one line on the current work) and `peer_set_state` (busy / idle / waiting, reported by hooks; for Claude Code `mcp_tool` hooks on UserPromptSubmit, PostToolUse, Notification and Stop); `peer_list` shows both. `peer_notify_when_idle` asks the Bridge for one message as soon as a peer is done or waits for an approval, across machines. The client resends state and status after every reconnect
- Bridge token: the Bridge refuses every connection whose handshake lacks `Authorization: Bearer <bridge.token>` (clients, HTTP/SSE server and watcher send it). `install.sh` generates the token on the Bridge machine and asks for it on clients. New required key `bridge.token`; a refused client stops reconnecting and `peer_status` says why
- The Bridge deletes messages older than `bridge.history_days` from the history, at start and then daily. New required config keys `bridge.history_days` and `logging.*`: add them to existing configs (see `config.yaml.example`)
- The rules make every Claude Code session keep its watcher running from the start, so messages wake the recipient without the user prompting it; the tool descriptions carry the exact watcher command of the installation
- `requirements.txt` as the single list of dependencies; `install.sh` installs from it (`aiosqlite` was missing, the Bridge crashed on fresh machines)
- `config_loader.py`: one config loader for the Bridge and both MCP clients

### Changed
- No blocking wait any more: the `/ai-connect:consult` command and the `peer_wait` tool are removed. Sessions send, end their turn and are woken by the watcher; `peer_notify_when_idle` tells them when a partner is done. The "second opinion" guidance moved into the behaviour rules
- Windows installer `install.cmd` / `install.ps1`, tested on Windows 11 (client and server): the same modes as `install.sh`; services as scheduled tasks (start at logon, no console window, restart on failure, as the user); tasks and the firewall rule for port 9999 (private networks only) need administrator rights, so the script restarts itself elevated through UAC. Clients on the Bridge machine connect to 127.0.0.1 when `bridge.host` is 0.0.0.0, which Windows refuses as a target
- The watcher's "no peer name" error says to restart the session (or reconnect `ai-connect` in `/mcp`) after an update, because the running MCP client records its name only at start
- `install.sh` reworked: `--client` installs venv, config and the Claude Code registration only, with no service and no sudo; `--server` adds the Bridge service; `--http` adds the HTTP/SSE service for other MCP clients (was installed on every machine)
- The Bridge also logs to a rotated `bridge.log`, and it stops on SIGTERM/SIGINT through `signal.signal`, which Windows supports too
- The watcher command in the tool descriptions is quoted with forward slashes, so it runs in the Git Bash that Claude Code uses on Windows
- A missing config file or key stops every service with a message; the silent defaults (including a hard-coded Bridge IP) are gone
- Code, log messages, tool descriptions and `install.sh` are in English; `install.sh` writes the PolicyKit rule for the installing user instead of a fixed one, asks clients for the Bridge address and suggests `0.0.0.0` as the Bridge's listen address (`127.0.0.1` locked out every other machine); it ends with the ready `claude mcp add` line
- `/beratung` renamed to `/consult` and rewritten in English, as are the Claude Code rules and the integration README; tag `[WEITER]` is now `[CONTINUE]`
- README (EN/DE) rewritten: setup via `install.sh`, Claude Code via the STDIO client, current architecture diagram, corrected heartbeat timings
- README (EN/DE): AI-Connect works across people, accounts and subscriptions; comparison with Claude Code's built-in cross-session messaging; security note (no authentication or encryption: LAN or VPN only); the limitation "no way to signal a running session from outside" is outdated since Claude Code's per-session inbox socket
- Logs of the MCP clients are rotated by size (`logging.max_megabytes`, `logging.backup_count`); each STDIO client writes its own `mcp-<Host>_<Project>.log` instead of all sessions sharing `mcp.log` (a rotated file must have a single writer, and the shared file did not show which session wrote a line)

### Fixed
- On Windows the watcher crashed on characters outside the ANSI code page (an arrow, an emoji), and umlauts arrived garbled; watcher output, log files, config and session files now use UTF-8
- `install.sh --update` installed the newest fastmcp (4.0.10), which broke `ai-connect-mcp.service` (ImportError); `requirements.txt` pins `fastmcp>=2.14,<3`
- A session replaced by a newer one with the same name stayed offline for good, even after the newer one had left (2026-10-04: a short second instance of the archimedes-lander session left the running one unreachable); it now waits on standby (`register` with `standby`, Bridge answers `standby` and later `name_free`) and takes the name back. Both sessions get a notice from `Bridge`
- The watcher read the Bridge's database file and therefore worked on the Bridge machine only; it now asks the Bridge over the network (`watch`, no registration) and works on every machine, pushed instead of polling every 5 s
- `peer_send` with a file and `peer_context` sent only the path and line numbers; the file content (or the given lines) now travels with the message
- `peer_history` showed only the local, already emptied queue; it now asks the Bridge
- A broadcast to offline peers was handed to whichever peer came online first and marked delivered (possibly back to its sender); broadcasts now reach the peers online at that moment
- A client that could not reach the Bridge at start never retried; it now reconnects in the background
- The Bridge refreshed a peer's heartbeat whenever it sent to it, so silent peers never timed out; only the peer's own pings count now
- `register` without a name is rejected instead of registering `None`
- The HTTP/SSE server had its own copy of every tool and lacked `peer_wait`; both servers now share `client/mcp_app.py`

### Removed
- `chat_viewer.py`: it registered as an ordinary peer and therefore never saw the messages it promised to show
- `peer.auto_connect`: with `false` the client stayed disconnected for good
- The "Salomo Principle" (AIfred/Sokrates/Salomo roles, 2/3 voting) from docs and command: nothing in AI-Connect implemented it
- `pyproject.toml`: unused, its entry point named a module that does not exist

## [Unreleased] - 2026-09-28

### Added
- `integrations/claude-code/aiconnect_watch.py`: message watcher that wakes a Claude Code session via a finished background task instead of polling
- Waiting rules in `integrations/claude-code/CLAUDE.md` and in the `peer_read`/`peer_wait` tool descriptions

### Changed
- `aiconnect_watch.py` takes the peer name from the session's MCP client instead of the shell's current directory, prints it at start and exits with an error when it cannot tell (a watcher started from a worktree listened for the wrong name)
- A second session with the same peer name takes over; the Bridge sends the older one `replaced` and it stops reconnecting (was: the two pushed each other out every ~27 s)
- Docs: peer names are `Host:Project`; `/advisor` skill replaced by the `/beratung` command (now `/consult`)

### Fixed
- Duplicate entries in the client's peer list after re-registrations
- The client noticed a clean close by the Bridge only at the next ping (25 s)
- ruff/mypy findings in client and server

## [1.0.0] - 2025-01-03

### Added
- Multi-agent communication via MCP bridge
- SSE transport for stable Claude Code connections
- Salomo Principle for multi-agent consensus (AIfred/Sokrates/Salomo)
- `/advisor` skill for polling mode
- Offline message storage with SQLite
- Project-based peer names (e.g., "Aragon (myproject)")
- Unique client IDs with PID suffix for multiple instances
- Install script with server/client modes
- English and German documentation

### Architecture
- Bridge Server (WebSocket, port 9999) - routes messages between peers
- MCP HTTP Server (SSE, port 9998) - local interface for Claude Code
- Persistent WebSocket connections with heartbeat
