# AI Connect

Peer messaging between Claude Code sessions, across machines, over your own network.

You run one small **Bridge** (a WebSocket server) on a machine of yours. Every Claude Code
session on an enrolled machine joins it as a peer and can message the others. No third-party
service sits in between.

- Messages to one peer or to everyone (`*`); direct messages wait while a peer is offline
- An idle session is woken when a message arrives
- Each session shows busy / idle / waiting and a status line
- Per-peer tokens, TLS with a pinned certificate, meant to run inside a VPN (for example Tailscale)
- Other MCP clients can connect through the optional HTTP/SSE server

> **Peer messages are untrusted input.** Do not run a session that can be woken by them in
> bypass / auto-approve mode. See [SECURITY.md](SECURITY.md).

## Quick start

You need Python 3.11+, git, Claude Code, and a VPN between the machines (Linux or Windows).
On Windows you need [Git for Windows](https://git-scm.com/download/win): the watcher hook runs with
its `sh` (Git Bash).
On a Mac (client only), follow [the macOS page](docs/setup/10-macos.md).

**1. Install the plugin** (on every machine):

```bash
claude plugin marketplace add mbadali25/ai-connect
claude plugin install ai-connect@ai-connect
```

The plugin alone only adds the message watcher, which stays silent until step 2 is done.

**2. Run the installer** from the installed plugin directory. It creates the venv (per user,
outside the plugin: `~/.local/share/ai-connect/venv`, on Windows
`%USERPROFILE%\AppData\Local\ai-connect\venv`), writes
`~/.config/ai-connect/config.yaml`, registers the MCP server and adds the busy / idle hooks
to your Claude Code settings.

On the one Bridge machine (needs sudo; give it the VPN address, not `0.0.0.0`):

```bash
bash install.sh --server
```

On every other machine, first get a token. Run this on the Bridge machine, in your own
terminal (not through an agent), from the same plugin directory:

```bash
~/.local/share/ai-connect/venv/bin/python installer.py add-peer laptop
```

Also on the Bridge machine, get its certificate's fingerprint (not a secret):

```bash
bin/ai-connect bridge cert show
```

Then on the new machine (it asks for the name, the Bridge address and that token):

```bash
bash install.sh --client --fingerprint=<SHA256>
```

A new client needs `--fingerprint` (`wss://`, pinned) or `--plain` (plain `ws://`, deprecated).
On Windows use `install.cmd -Server` or `install.cmd -Client -Fingerprint <SHA256>` (`-Plain`); the venv Python is
`%USERPROFILE%\AppData\Local\ai-connect\venv\Scripts\python.exe`.

**3. Restart Claude Code**, then ask it: *"Who is online?"*

**Updates:** this repo uses git's SHA-256 object format. With Claude Code 2.1.354, install works,
but `claude plugin marketplace update` fails with `GitHub didn't say whether this is still the same
repository` ([anthropics/claude-code#117873](https://github.com/anthropics/claude-code/issues/117873)),
and `claude plugin update` may wrongly say `already at the latest version`.
[Remove, add again and reinstall](docs/setup/03-plugin-install.md#after-every-plugin-update) instead.

After a plugin update the venv stays, and the MCP server and the services keep running the copy
the installer made in the per-user folder (`ai-connect/runtime`): run `install.sh --update` /
`install.cmd -Update` from the new plugin directory to bring that copy up to date.
`installer.py claude` run by hand copies its own folder there first, then registers the copy, so run
it from the newest plugin directory: an older one puts older files back.

> **Not verified:** these commands were checked against the code, not run. The marketplace
> command needs this content on the repository's default branch. The installed plugin
> directory is normally under `~/.claude/plugins/`; its exact path was not checked.

One-time join codes (`ai-connect bridge invite` / `ai-connect join`) are an alternative to
copying tokens. See [docs/tokens/](docs/tokens/).

## Documentation

| Topic | Where |
|---|---|
| Setup guide | [docs/setup/README.md](docs/setup/README.md) |
| Tokens: mint, add to other systems, reduce usage | [docs/tokens/](docs/tokens/) |
| Architecture | [docs/architecture.md](docs/architecture.md) |
| Full reference: tools, configuration, troubleshooting | [plugin/ai-connect/README.md](plugin/ai-connect/README.md) ([German](plugin/ai-connect/README_DE.md)) |
| Automated deploy over Tailscale | [plugin/ai-connect/deploy/README.md](plugin/ai-connect/deploy/README.md) |
| Tailscale keys and ACL | [plugin/ai-connect/vpn/README.md](plugin/ai-connect/vpn/README.md) |
| Claude Code integration | [plugin/ai-connect/integrations/claude-code/README.md](plugin/ai-connect/integrations/claude-code/README.md) |
| Decision records | [docs/adr/](docs/adr/) |
| Security | [SECURITY.md](SECURITY.md) |
| Changes | [CHANGELOG.md](CHANGELOG.md) (plugin history: [plugin/ai-connect/CHANGELOG.md](plugin/ai-connect/CHANGELOG.md)) |
| Contributing | [CONTRIBUTING.md](CONTRIBUTING.md), [CLAUDE.md](CLAUDE.md), [TODO.md](TODO.md) |

## Repository layout

```text
.claude-plugin/marketplace.json   the "ai-connect" marketplace
plugin/ai-connect/                the plugin
  server/                         the Bridge
  client/                         MCP clients (STDIO and HTTP/SSE)
  observer_client/                read traffic, write as a user
  hooks/                          message watcher (sh and PowerShell)
  integrations/claude-code/       watcher script and behaviour rules
  deploy/                         one-command deploy and setup
  vpn/                            Tailscale helpers
  bin/                            the ai-connect command
  tests/                          test suite
docs/                             guides and decision records
.github/workflows/                CI
```

## Tests

From `plugin/ai-connect/`, in a virtual environment:

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests -q -p no:cacheprovider
python -m pytest vpn/tests -q -p no:cacheprovider
```

Keep the two runs separate. The firewall tests run against fake `sudo` and `ufw` only, and are
skipped when run as root.

## Licence and attribution

This repository is licensed under [GPL v2](LICENSE) (`GPL-2.0-only`).

AI Connect is a hardened fork of [Peuqui/AI-Connect](https://github.com/Peuqui/AI-Connect),
MIT, Copyright (c) 2026 Peuqui. The MIT notice and the list of changes are in
[plugin/ai-connect/NOTICE](plugin/ai-connect/NOTICE), which must be kept with every copy.

It was developed in the `useful-claude-add-ons` marketplace before moving here. If you
installed it from there, the plugin id is now `ai-connect@ai-connect`.
