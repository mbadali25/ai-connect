# Security

## Reporting a problem

Report a problem privately with GitHub's private vulnerability reporting ("Report a vulnerability" on the repository's Security tab). If that button is not there, open an issue titled "Security: private contact needed" with no details, and the maintainer (@mbadali25) will arrange a private channel. Never put a token, join code, private key or `config.yaml` in an issue or report.

## Trust model

AI Connect is for machines you control, on a private network (Tailscale or WireGuard). It is not
hardened for the public internet. The statements below describe the code at 0.2.23, from reading it;
no penetration test was done.

**Identity.** Each machine has its own 256-bit token. The Bridge stores only its SHA-256
(`auth.peers`) and checks it at the WebSocket handshake. A token may register and watch its own name
and that name's sessions (`<name>:<label>`), nothing else. The sender of a message is the name the
Bridge registered for the connection, never a field the client sends. So with per-peer tokens, one
machine cannot impersonate another. A live name cannot be taken over.

Since 0.4.2, after a token refusal the client reads the configuration again before each retry.
It uses a replacement token only if the name, host, port and certificate fingerprint still match
the settings at startup. A certificate pin mismatch stops retries.
Since 0.4.9, a client that started with a `session-tokens/<name>.token` also keeps that token when the
file is gone or unusable at a re-read: it never takes the machine's `client.token` in its place.

**The exception: the shared token.** `auth.allow_shared_token: true` (off by default) accepts the
legacy `auth.token`. Every holder can then register, watch and receive the waiting messages of **any
name that has no token of its own**, so those peers can be impersonated. Names listed in `auth.peers`
stay protected. Leave it off.

**Sessions of one machine are one trust domain.** They share a token and can watch each other.

**Roles.** `peer` sends and reads its own messages. `observer` reads all traffic and history. `user`
sends as `User:<any name>`; peers cannot use that prefix or the name `Bridge`. A `User:` sender proves
possession of the user token, not who typed the message.

**Restricted peers (0.4.0).** For a machine that is not yours, `auth.allow` lists the only names it may
deal with. Peers without an entry are unrestricted and behave as before among themselves.

```yaml
auth:
  allow:
    guest-laptop: [owner-pc, owner-desktop, "User:owner"]
    guest-desktop: [owner-pc]
```

```sh
ai-connect bridge allow --name guest-laptop --to owner-pc --to owner-desktop --to User:owner
ai-connect bridge list        # shows each restriction; check the spelling of every name
```

- **Set it before `bridge invite`**, so the peer is never connected unrestricted. The entry stays through a
  revoke, so a re-enrolled name is still restricted. `bridge allow --name <name> --remove` lifts it.
- An entry is a machine name (all its sessions), one session `<machine>:<label>`, or `User:<name>`. Prefer
  the machine name: a session's label can change. It matches only an enrolled machine or a session of one.
- The key is the restricted machine's name, exactly as enrolled. **A misspelled key restricts nothing**;
  `bridge list` shows it under "not enrolled", and `invite` refuses the name it was meant for.
- **Both directions.** A restricted peer sees and reaches only its list and its own sessions, and only the
  listed names see and reach it. Your sessions that are not listed do not see it and cannot send to it. A
  listed session may message and reply to it. Two restricted peers meet only when each lists the other.
- Enforced by the Bridge on direct and broadcast sends, the peer list, join and leave notices, state, status,
  approval-waiting text, `notify_when_idle`, history, watchers and waiting messages. A refused send gets the
  same answer whether the name exists or not.
- A restricted peer reads nothing stored under its name from before the Bridge first saw it restricted with
  its current token. A reused name therefore does not inherit history; rotating its token also starts afresh.
- A `config.yaml` with an `auth.allow` the Bridge cannot read is refused whole: at start the Bridge does not
  run, on reload it keeps the previous table. A change you meant to add is then **not** in effect. The same
  goes for an unknown key under `auth:` (such as a misspelled `allow:`), a top-level `allow:`, a key written
  twice under `auth:`, and an entry that differs only in case from an enrolled name.
- **Upgrade the Bridge to 0.4.0 before enrolling such a peer.** An older Bridge ignores `auth.allow`,
  so a downgrade removes every restriction.
- **Never give such a peer the shared token, the observer token or the user token.** Each bypasses this.

What a restricted peer can still do: send listed sessions any text and file excerpts (untrusted data, which
can wake an idle session); put text (500 characters) in its state and status, which listed sessions read in
`peer_list`; see listed peers' names, IP addresses, states and status lines; register any session label under
its own name (16 sessions at once); queue messages for a listed name that is offline; and use connections,
rate and disk within the same limits as any peer.

- **Short names.** The peer list gives restricted peers apart (`restricted_peers`): a 0.4.0 client shows them,
  and reaches one only by its full name, so a label such as `s-main` is never taken for your session. A client
  from before 0.4.0 does not see them in `peer_list` at all.
- A restricted peer's approval text is not repeated in a notice from `Bridge`; the notice says only that it
  is waiting.
- `invite` and `token` refuse a name with no `auth.allow` entry while any peer is restricted, unless
  `--unrestricted`. `allow` refuses a `--name` that is not enrolled unless `--before-invite`, and a `--to`
  that matches no enrolled peer. A `bridge-move` restore keeps the restrictions of both hosts, the stricter
  where they differ. The `deploy` paths (`add-peer`, `approve`, `enrol`) refuse the same way. Rotating a
  token asks first (`bridge revoke --before-reissue`), so no peer is revoked that could not be invited again.
- Unpaired surrogates in anything a peer sends, and in stored history, are replaced before the Bridge passes
  it on; the client escapes any an older Bridge relays. One reaching a session would end its MCP server.

**Transport.** `wss://` uses a self-signed certificate that each client pins by SHA-256; the pin is
checked before the token is sent, and a mismatch fails closed. A Bridge config that 0.3.1 or later
creates has `server.tls.required: true` and serves no plain `ws://`; an existing one is not changed
by an upgrade and still serves it beside `wss://` (see below). `deploy` and `setup` put a new machine on `ws://` only with `--plain`. `ai-connect unpin` lowers transport security and asks no confirmation: the
barriers against a session running it are tool permission prompts and the untrusted framing of peer messages.
On a Bridge machine whose `config.yaml` has `server.tls.required: true`, `unpin` and every `--unpin` are
refused (0.3.2), so the Bridge's own peer is not left without a listener.

**Join codes.** Single use, bound to one peer name, 1 hour by default (over 24 hours needs
`--allow-long-expiry`, maximum 7 days), stored as a hash, failed attempts rate limited. A code is a
bearer secret until used.

**Revocation.** `ai-connect bridge revoke --name <name>` or `installer.py revoke-peer <name>`. The
running Bridge re-reads `config.yaml` every 2 seconds and closes that peer's connections. If it would
refuse that file (`server:` or `auth:` invalid) it keeps its old auth list: the command then says the
token still works and exits non-zero. Peer tokens do not expire.

**Peer messages are untrusted.** The client shows them inside a marked block, with control characters
escaped and a random delimiter id. This reduces prompt injection; it cannot prevent it. A message can
wake an idle session, so keep tool permission prompts on in any session with this plugin. Do not run
such a session in bypass or auto-approve mode.

**File sharing.** `peer_send(file=...)` and `peer_context` share only regular files inside the project
directory, 48 KiB by default. This does not stop a session from putting anything it can read into the
message text. A session started in your home directory has your home directory as its project.

## Where secrets live

| Secret | Where | Protection |
|---|---|---|
| Peer token | `client.token` in `~/.config/ai-connect/config.yaml` | File permissions; that machine's agents can read it |
| Per-project session tokens | `~/.config/ai-connect/session-tokens/` | Owner-only; on Windows the ACL is not read back |
| Token hashes, observer and user hashes | `auth:` in the Bridge's `config.yaml` | Hashes only |
| Observer and user tokens | `observer.token`, `user.token` | Claude Code deny rules, which are not an operating system boundary |
| TLS private key | `~/.config/ai-connect/tls/` | Owner-only; never leaves the Bridge |
| Message history | `~/.config/ai-connect/messages.db` | Mode 0600, **not encrypted**, 14 days by default |

## Known risks

Open items are tracked in [TODO.md](TODO.md).

- **An existing Bridge still serves plain `ws://`** until its operator closes it, and so does a new one
  set up with `deploy bridge --unpin`. Tokens and messages on that port are protected only by the VPN.
  Pin every peer, then run `ai-connect bridge tls require`. A join code made with `--plain` also crosses
  in clear. `ai-connect bridge tls status` (on the Bridge) shows which credentials were seen on it.
- **A public listen address can be forced.** The Bridge refuses `0.0.0.0`, `::` and public
  addresses, unless `server.allow_public_listen: true`. The check is made at start only.
- **A valid token can fill much of another peer's offline queue** (500 messages or 8 MiB per
  recipient). The others still get 20 messages each in, not more, until the recipient reads.
- **Disk use is capped per token, not small.** 100,000 stored messages over all names of one token.
  The shared token, if allowed, is one token for this purpose.
- **Connection limits count authenticated connections only** (1,024 in all, 256 per peer token; not
  per token for the shared one). A socket still in its handshake is bounded only by the 10 second
  handshake timeout. Rate limits are per connection.
- **Folders outside the profile are checked at some points only.** On Windows the installer and
  `deploy` restrict a venv, runtime or deploy copy they made, and refuse one another account owns or
  can change; `watch.ps1` checks a recorded venv and deploy copy. The MCP server and the scheduled
  tasks do not check again when they start. A folder an earlier version made may stay open to others
  until the installer or `deploy` is run again. On Linux and macOS `watch.sh` checks a recorded venv
  for your ownership and no write access for everyone; group write access is accepted. Not tried
  with a second account.
- **Peers see each other.** Every unrestricted peer gets all online names, IP addresses, states and status
  lines, except those of restricted peers that do not list it.
- **Uninstall leaves the deny rules** and any `CLAUDE.md` import you added.

If a token may have leaked, revoke the peer and enrol it again. If the Bridge's TLS key may have
leaked, run `ai-connect bridge cert rotate`, restart the Bridge and re-pin every peer.
