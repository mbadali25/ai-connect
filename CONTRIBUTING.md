# Contributing

## Set up

Python 3.11 or newer (CI uses 3.12).

```sh
cd plugin/ai-connect
python -m venv .venv
. .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r requirements-dev.txt
```

Dependencies are pinned exactly. Bump one deliberately and test it; `fastmcp` 3 and later break the
MCP servers.

## Test

```sh
python -m pytest tests -q -p no:cacheprovider
python -m pytest vpn/tests -q -p no:cacheprovider
```

Run them as two commands, because each directory has its own `conftest.py`. The deploy suites start
subprocesses against fake system tools and take several minutes; `pytest-xdist` (`-n auto`) speeds
them up. The tests use temporary directories and loopback ports only. They must never touch your real
`~/.config/ai-connect` or `~/.claude`, install anything, or reach a real tailnet.

From the repository root:

```sh
ruff check .                              # CI pins ruff~=0.16.0
python scripts/ci/check_manifests.py      # marketplace.json and plugin.json agree
```

CI (`.github/workflows/`) also checks shell and PowerShell syntax and runs both suites on Linux and
Windows. The Windows run is left out when every changed file is Markdown (`*.md`);
`scripts/ci/windows_needed.py` decides. It runs `claude plugin validate --strict .` and
`claude plugin validate --strict plugin/ai-connect` with the Claude Code version pinned in `ci.yml`.

Every CI job runs on a GitHub-hosted runner, including for pull requests from forks. Do not add a
self-hosted runner label or a `pull_request_target` trigger: a fork's code runs in these jobs.

## Change rules

- Bump the version in `plugin/ai-connect/.claude-plugin/plugin.json` **and**
  `.claude-plugin/marketplace.json` for any change to what the plugin ships, and add an entry to
  `plugin/ai-connect/CHANGELOG.md`.
- Keep the matched pairs together: every `.sh` script with its `.ps1` twin, and `bin/ai-connect` with
  `bin/ai-connect.cmd`.
- `.sh`, `.py`, `.ps1` and `bin/ai-connect` use LF line endings.
- A security-relevant change (auth, roles, limits, TLS, framing, file sharing) needs tests for what is
  refused and what is allowed, and an update to [SECURITY.md](SECURITY.md).
- Never commit a token, join code, key or real config file.
- Keep [`NOTICE`](plugin/ai-connect/NOTICE) and the upstream MIT text. Contributions are under
  GPL-2.0-only ([LICENSE](LICENSE)).

## Pull requests

Branch from `main`. Say what changed, which checks ran and what you did not verify. Larger design
decisions go in [`docs/adr/`](docs/adr/), numbered in sequence. Report vulnerabilities as described in
[SECURITY.md](SECURITY.md), not in a public pull request or issue.
