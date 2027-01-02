# Changelog

Repository-level changes, and a summary of the AI Connect releases carried over with the code. The
detailed, authoritative history of every plugin version is
[`plugin/ai-connect/CHANGELOG.md`](plugin/ai-connect/CHANGELOG.md).

## [Unreleased]

- CI runs every job on GitHub-hosted runners, and pull requests from forks now run it (CLDDEV-262).
- ai-connect 0.2.36: the Bridge records `ws://`/`wss://` use per credential and `ai-connect bridge tls status`
  shows it (CLDDEV-272, ADR 0012, first slice). No listener or default changes.
- ai-connect 0.2.35: `deploy peer`/`join`, `setup peer` and `ai-connect join --token-file` write a pin only after
  the check at the Bridge succeeds (CLDDEV-304). Read "Before you upgrade" in the plugin changelog.
- ai-connect 0.2.30: Bridge limits and the public listen address check (CLDDEV-272), setup and CLI fixes
  (CLDDEV-273, CLDDEV-274), the registration race (CLDDEV-282), the runtime copy and venv safety
  (CLDDEV-284), history test changes (CLDDEV-290). Read "Before you upgrade" in the plugin changelog.
- CI runs `claude plugin validate --strict` on the marketplace and the plugin, with a pinned Claude Code
  CLI (CLDDEV-285).
- ai-connect 0.2.29: a pinned machine keeps its certificate pin in `deploy`, `setup peer`, `ai-connect join`
  and `deploy test` (CLDDEV-271, CLDDEV-295); history tie order (CLDDEV-291); observer CLI escaping
  (CLDDEV-272, part); marketplace switch script fixes (CLDDEV-293); flaky tests (CLDDEV-275).
- ai-connect 0.2.28: the marketplace switch scripts also upgrade a machine already on `ai-connect@ai-connect`
  and back up `config.yaml`; the shipped entry scripts are executable.
- ai-connect 0.2.27: the venv is in a per-user folder outside the versioned plugin directory, so a plugin
  update keeps it (CLDDEV-261).
- ai-connect 0.2.26: the installer refuses services on macOS, checks for Python 3.10, and a client uninstall
  needs no `sudo`.
- ai-connect 0.2.24: test-only fix for a race in the two backlog delivery tests (CLDDEV-275).
- CI uses `actions/checkout@v7`; this repository is SHA-256, which needs v6.0.3 or newer (CLDDEV-269).
- Docs: plugin update fails for this SHA-256 repository with Claude Code 2.1.354
  (anthropics/claude-code#117873), with the remove-and-reinstall workaround (CLDDEV-267).
- Project documents added: `CLAUDE.md`, `SECURITY.md`, `CONTRIBUTING.md`, `TODO.md`, `docs/README.md`,
  `docs/architecture.md`, this file (CLDDEV-268).
- ai-connect 0.2.23: plugin docs, `NOTICE`, `plugin.json` links and the `ruff.toml` header point at this
  repository and its marketplace; the upstream release download option is removed. No behaviour change.
- ai-connect 0.2.25: no `shell: "powershell"` hook registrations; on Windows `watch.sh` starts
  `watch.ps1` (CLDDEV-172). Git for Windows is now required on Windows.

## 2026-12-21 - moved to its own repository (ai-connect 0.2.22)

- AI Connect moved to its own repository, `mbadali25/ai-connect` (epic CLDDEV-262).
- This repository is its own marketplace (`.claude-plugin/marketplace.json`). The plugin id the
  installer and deploy use is `ai-connect@ai-connect` (was `ai-connect@useful-claude-add-ons`).
- Its architecture records came along: [`docs/adr/`](docs/adr/).
- No other behaviour change.

## Release history before the move

Released before the move, as a fork of [Peuqui/AI-Connect](https://github.com/Peuqui/AI-Connect) (see [`NOTICE`](plugin/ai-connect/NOTICE)).
Lint-only and test-only releases are grouped.

| Version | Date | Change |
|---|---|---|
| 0.2.21 | 2026-12-20 | Test-only fix (CLDDEV-243) |
| 0.2.20 | 2026-12-20 | Client waits 30 s for `peer_list` and `peer_history`; `AI_CONNECT_REQUEST_TIMEOUT` (CLDDEV-230) |
| 0.2.17 | 2026-11-09 | Release bump merging 0.2.13 and 0.2.14 into the TLS line |
| 0.2.15, 0.2.16 | 2026-11-08 | TLS with a pinned certificate fingerprint; `ws://` served alongside until 0.3.1 |
| 0.2.13, 0.2.14 | 2026-11-08 | Root install is a configurable option |
| 0.2.12 | 2026-11-08 | One-time join codes; revocation without a Bridge restart |
| 0.2.6 to 0.2.11 | 2026-11-08 | Lint, test isolation and a deploy test seam |
| 0.2.4, 0.2.5 | 2026-11-06 | Session state reporting on by default |
| 0.2.3 | 2026-11-06 | Easier to tell peers apart and address them |
| 0.2.2 | 2026-10-20 | Sessions named after the Claude Code session |
| 0.2.1 | 2026-10-20 | Watcher hooks find the venv `deploy` creates |
| 0.2.0 | 2026-10-12 | Every session on a machine is online at once |
| 0.1.12 to 0.1.16 | 2026-10-12 | One-run setup, firewall reporting, per-project peer names |
| 0.1.11 | 2026-10-12 | Silent when installed but never set up |
| 0.1.8 | 2026-10-12 | One-command Tailscale deployment and onboarding |
| 0.1.1 to 0.1.5 | 2026-10-11 | Review fixes and the VPN tooling |
| 2.3.0-hardened | 2026-10-11 | Security hardening of the upstream code |

Upstream releases 1.0.0 to 2.2.0 are in the plugin changelog.
