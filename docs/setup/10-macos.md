# macOS (client)

[Back to the index](README.md)

A Mac can be a **client** only. The Bridge needs Linux (systemd) or Windows. From 0.2.26,
`install.sh` on a Mac refuses `--server` and `--http` and installs the client without asking which
installation you want. Earlier versions do not refuse: do not pass either switch to them.

**Nothing on this page has been run on a Mac.** It was checked against the code, and the scripts were
tried with stand-in tools on Windows.

## Prerequisites

| Need | Notes |
|---|---|
| Python 3.11 or newer | `brew install python`. macOS's own `/usr/bin/python3` is too old. The installer stops if `python3`, or an existing `venv`, is older |
| git | `brew install git`, or Apple's command line tools |
| Claude Code, installed natively | `claude --version` |
| Tailscale, or another VPN | Signed in, and able to reach the Bridge on TCP 10000 (and 9999 if that Bridge still serves `ws://`) |

The stock `/bin/bash` (3.2) and Homebrew's bash are both meant to work. PowerShell is not needed.

```bash
command -v python3
python3 --version
claude --version
```

With Python 3.15, versions before 0.2.33 make pip build PyYAML 6.0.3 from source (it has no
ready-made 3.15 wheel). If that step fails, update, or use Python 3.12, 3.13 or 3.14 for the venv:
`brew install python@3.13`, make the venv with
`"$(brew --prefix python@3.13)/bin/python3.13" -m venv ~/.local/share/ai-connect/venv`,
then run the installer. **Untested.**

### The `tailscale` command

The Mac apps from the App Store and from Tailscale's site do not always put `tailscale` on `PATH`
([Tailscale's CLI page](https://tailscale.com/kb/1080/cli)).

- App Store app: the command is `/Applications/Tailscale.app/Contents/MacOS/Tailscale`. An alias
  helps: `alias tailscale="/Applications/Tailscale.app/Contents/MacOS/Tailscale"`.
- Standalone app: in its settings, find **CLI integration**, choose **Show me how**, then
  **Install Now**. This puts `tailscale` in `/usr/local/bin` (macOS 13 or newer).

Check the Bridge host's address shows up: `tailscale status`.

## Fresh client install

1. Add the plugin:

   ```bash
   claude plugin marketplace add mbadali25/ai-connect
   claude plugin install ai-connect@ai-connect
   ```

2. Go to the plugin folder (pick the newest version listed):

   ```bash
   ls ~/.claude/plugins/cache/ai-connect/ai-connect/
   cd ~/.claude/plugins/cache/ai-connect/ai-connect/<version>
   ```

3. On the **Bridge host**, make a one-time code: `bin/ai-connect bridge invite --name <this-mac>`
   (Windows: `bin\ai-connect.cmd`).
4. On the Mac, make the venv and join. Paste the code at the hidden prompt:

   ```bash
   python3 -m venv ~/.local/share/ai-connect/venv
   ~/.local/share/ai-connect/venv/bin/python -m pip install -r requirements.txt
   bin/ai-connect join
   ```

   A code made with `bridge invite --plain` needs `bin/ai-connect join --plain` on a new Mac.

5. Register with Claude Code, then restart Claude Code:

   ```bash
   bash install.sh --client
   ```

No `sudo` is needed to install, or to uninstall a client with `bash install.sh --uninstall`
(before 0.2.26, uninstall may ask for your password).

## Verify

```bash
claude plugin list         # ai-connect@ai-connect
claude mcp list            # ai-connect connected
bin/ai-connect status      # reachable, certificate matches the pin
```

Then, in Claude Code, ask: *"Check the AI Connect status and list the peers."* To test waking, send
the session a message from another machine.

## Switch from useful-claude-add-ons

For a Mac that has `ai-connect@useful-claude-add-ons` (for example 0.2.17). Your config and token stay.

The script comes with this repository, not with the plugin:

```bash
git clone https://github.com/mbadali25/ai-connect.git
bash ai-connect/docs/setup/switch-marketplace.sh --dry-run
bash ai-connect/docs/setup/switch-marketplace.sh --run-installer
```

It backs up Claude Code's settings, plugin lists and your `config.yaml` under `~/.claude/backups/`, adds the new
marketplace, installs the new plugin, then uninstalls the old one. `--run-installer` then runs the
new `install.sh --client`, and first checks that `python3` is 3.11 or newer; without it, the script
prints that step. It stops no sessions: restart them yourself. Details: [Switch marketplaces](06-switch-marketplace.md).

## If the switch fails

There is no going back: `useful-claude-add-ons` no longer ships `ai-connect`. The old plugin is
uninstalled last, so a step that fails before that leaves it installed. Fix the cause and run the
script again. If adding `mbadali25/ai-connect` fails, check that git can read it
(`git ls-remote https://github.com/mbadali25/ai-connect`), or add the clone instead:
`claude plugin marketplace add /full/path/to/ai-connect`. The backup folder holds the earlier settings
files if something needs to be copied back by hand; delete it afterwards, as it may hold secrets.

## Updates do not work yet

This repository uses git's SHA-256 format, and `claude plugin marketplace update` fails on it
([anthropics/claude-code#117873](https://github.com/anthropics/claude-code/issues/117873)).
[Remove, add again and reinstall](03-plugin-install.md#after-every-plugin-update), then run
`bash install.sh --client` again. `bash ai-connect/docs/setup/switch-marketplace.sh` (after a
`git pull` in the clone) does all of it.

## Troubleshooting

| You see | Do this |
|---|---|
| `Python 3.11 or newer is needed`, or before 0.2.26 pip cannot find `fastmcp` | `brew install python`, open a new terminal, remove `~/.local/share/ai-connect/venv` and run it again |
| `macOS is a client only`, or before 0.2.26 `systemctl: command not found` | `--server` or `--http` was used. Run `bash install.sh --client` |
| pip fails while building `PyYAML` | Update to 0.2.33 or later, or use Python 3.13 (see Prerequisites) |
| `tailscale: command not found` | See [the `tailscale` command](#the-tailscale-command) |
| `watch.sh: no venv found` | Run `bash install.sh --client` from the newest plugin folder |

More: [Troubleshooting](08-troubleshooting.md).
