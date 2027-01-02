# 1. Prerequisites

[Back to the index](README.md)

## Access to the repository

`mbadali25/ai-connect` is a public GitHub repository: cloning it over HTTPS needs no GitHub account or
sign-in. Before page 3, every machine needs git and network access to GitHub. SSH is different:
GitHub asks for a key added to an account even for a public repository.

In the clean-user run, without an SSH key, `claude plugin marketplace add mbadali25/ai-connect` and
`git clone` over SSH failed with `Could not read from remote repository`, and the clone first stopped
at an SSH prompt. Check access with the form you use.

SSH (needs a key added to a GitHub account):

```bash
git ls-remote git@github.com:mbadali25/ai-connect.git HEAD
```

HTTPS (no sign-in needed; **Untested** here):

```bash
git ls-remote https://github.com/mbadali25/ai-connect.git HEAD
```

A working check prints one commit id. Answer any prompt here, so that it does not come up during the
install (for SSH, check the host fingerprint against the ones GitHub publishes). With HTTPS only,
clone with the HTTPS address and add the local clone on
[page 3](03-plugin-install.md#add-the-marketplace-and-install). Whether the short
`mbadali25/ai-connect` form works with HTTPS credentials alone was not tested.

## Every machine

| Need | Notes |
|---|---|
| Python 3.11 or newer | Windows: from python.org (includes `py`) or the Microsoft Store |
| git | To add the marketplace and, if you like, to clone this repo |
| Windows only: [Git for Windows](https://git-scm.com/download/win) | Required. The watcher hook runs with its `sh` (Git Bash), which then starts PowerShell; without it an idle session is not woken |
| Claude Code, installed natively | Old versions (for example 2.1.50) reject the plugin. 2.1.289 is the version the plugin README reports as tested |
| Tailscale (or another VPN) | See [page 2](02-vpn-tailscale.md) |

Check:

```bash
python3 --version    # Linux, macOS
claude --version
```

```powershell
py -3 --version      # Windows (use `python --version` if there is no `py`)
claude --version
```

Also check:

- Debian and Ubuntu may need the `python3-venv` package, or creating the venv fails. **Untested.**
- Windows: Claude Code's installer does not add `%USERPROFILE%\.local\bin` to `PATH`. The AI Connect
  installer finds `claude.exe` there anyway. Add it to `PATH` so your terminal finds it too.
- Make sure an old second `claude` (for example an npm install) is not first on `PATH`.
- Linux: `~/.local/bin` may not be on `PATH` after an install, so `claude` is not found there. Add it
  to `PATH` and open a new terminal.
- WSL: `claude` can resolve to the Windows npm copy, which Windows puts on the WSL `PATH`. Run
  `command -v claude`. A path under `/mnt/` is the Windows one: install Claude Code inside WSL and
  put `~/.local/bin` first on `PATH`.

## Bridge host only

- Linux with systemd and `sudo`, or Windows with an administrator account.
- It should stay on. On Windows the Bridge starts when your user **logs on**, not at boot.
- It should have `ufw` or `firewalld` (Linux) switched on. The installer adds rules but never turns
  a firewall on.

## Names

Every machine gets a peer name. Use only letters, digits and hyphens, up to 63 characters
(`laptop`, `home-server`). A host name with dots or underscores is refused by `ai-connect bridge
invite`, so type a clean name when asked.

Next: [VPN / Tailscale](02-vpn-tailscale.md)
