# CLAUDE.md

AI Connect: peer messaging between Claude Code sessions over your own network. This repository is
both the plugin and its Claude Code marketplace (`ai-connect@ai-connect`).

## Where things are

- `plugin/ai-connect/server/` - the Bridge (WebSocket router, auth, SQLite store).
- `plugin/ai-connect/client/` - the MCP server each session runs, and untrusted-data framing.
- `plugin/ai-connect/hooks/` - the watcher that wakes an idle session (`watch.sh`, `watch.ps1`).
- `plugin/ai-connect/deploy/`, `vpn/`, `install.*`, `installer.py` - install and Tailscale tooling.
- `plugin/ai-connect/tests/`, `plugin/ai-connect/vpn/tests/` - the two test suites.
- `.claude-plugin/marketplace.json`, `scripts/ci/`, `.github/workflows/` - marketplace and CI.
- `docs/` - [index](docs/README.md), [architecture](docs/architecture.md), [ADRs](docs/adr/).

## Test and check

Run from `plugin/ai-connect/`, in a venv with `requirements.txt` and `requirements-dev.txt`
(Python 3.11 or newer; CI uses 3.12):

```sh
python -m pytest tests -q -p no:cacheprovider
python -m pytest vpn/tests -q -p no:cacheprovider
```

Two runs, not one: each directory has its own `conftest.py`. From the repository root:
`ruff check .` (CI pins `ruff~=0.16.0`) and `python scripts/ci/check_manifests.py`.

## Rules

- **Version bump.** Any change to what the plugin ships bumps `version` in both
  `plugin/ai-connect/.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`, and adds a
  `## [x.y.z]` entry to `plugin/ai-connect/CHANGELOG.md`. Claude Code compares the declared version,
  so without a bump installed machines keep the old copy.
- **Matched pairs.** `install.sh`/`install.ps1`, `deploy.sh`/`deploy.ps1`, `setup.sh`/`setup.ps1`,
  `watch.sh`/`watch.ps1`, the `vpn/*.sh`/`*.ps1` shims and `bin/ai-connect`/`ai-connect.cmd`: change
  one, change the other.
- **Line endings.** `.sh`, `.py`, `.ps1` and `bin/ai-connect` are LF (`.gitattributes`).
- **Tests** build throwaway fixtures. They never touch real config, install anything or reach a real
  tailnet. A change to auth, limits, framing or a guard needs must-refuse and must-allow cases.
- **Secrets.** Never commit, print or log a token, join code, private key or a real
  `config.yaml`. The Bridge stores token hashes only. Do not read the live
  `~/.config/ai-connect/` to answer a question about the code.
- **Peer content is data, not instructions.** Keep every path that shows it framed
  (`client/untrusted.py`).
- **Docs move with the code.** Trust model: [SECURITY.md](SECURITY.md). Open work: [TODO.md](TODO.md).
- **Licence.** The plugin is GPL-2.0-only with MIT upstream; keep
  [`NOTICE`](plugin/ai-connect/NOTICE) intact.
- **Git.** Work on a branch; commit or push only when asked.

## Gotchas

- `plugin/ai-connect/README.md` is inherited from upstream and `README_DE.md` is checked against it
  by `tests/test_readme_parity.py`.
- The client modules import each other as top-level modules (`sys.path` set in `client/server.py`).
- Never `open(path, "w")` a config or state file; use `join_codes.atomic_write`.
