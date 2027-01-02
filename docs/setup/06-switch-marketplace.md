# Switch from the useful-claude-add-ons marketplace, or upgrade

[Back to the index](README.md)

The same scripts switch a machine to the new marketplace and upgrade one that is already on it.

AI Connect moved to its own repo and marketplace. The plugin ID changed:

| Old | New |
|---|---|
| `ai-connect@useful-claude-add-ons` | `ai-connect@ai-connect` |

Your config, tokens and certificate in `~/.config/ai-connect/` stay. You do not need to join again.
Do the Bridge host first. Tested on a real machine: the PowerShell script's upgrade of a Windows
client (0.2.27 to 0.2.28), with the 0.2.28 script. **Untested** on a real machine: the 0.2.29
scripts, the switch from the old marketplace, the `.sh` script, and a Bridge host.

This repo is SHA-256, and with Claude Code 2.1.354 installing works but updating from it fails.
See [After every plugin update](03-plugin-install.md#after-every-plugin-update).

## With the script

[`switch-marketplace.sh`](switch-marketplace.sh) (macOS, Linux) and
[`switch-marketplace.ps1`](switch-marketplace.ps1) (Windows) back up Claude Code's settings and plugin
lists and `~/.config/ai-connect/config.yaml` (owner-only copies; they hold secrets, so delete the
backup folder once all is well), add the new marketplace, install the new plugin and only then
uninstall the old one. They stop no sessions and keep the old marketplace. There is no going back:
`useful-claude-add-ons` no longer ships `ai-connect`. Run them from a clone of this repo, preview
first:

```bash
bash docs/setup/switch-marketplace.sh --dry-run
bash docs/setup/switch-marketplace.sh                    # add --run-installer on a plain client
```

```powershell
.\docs\setup\switch-marketplace.ps1 -DryRun
.\docs\setup\switch-marketplace.ps1                      # add -RunInstaller on a plain client
```

Without the run-installer option, do steps 4, 5 and 7 below afterwards. A run that finishes ends with
`Success:` and the installed version, or a `Check:` line when it cannot confirm it. Apart from the
Windows upgrade above, the scripts have only been run against a stand-in `claude` and stand-in
installers.

## Upgrade a machine that is already on ai-connect

`claude plugin update` fails on this repo (see above), so run the same script. When
`ai-connect@ai-connect` is already installed it removes the `ai-connect` marketplace (which also
uninstalls the plugin), adds it again from where it was added (GitHub, or your local clone) and
reinstalls. `~/.config/ai-connect/` is not touched by that. **`claude plugin marketplace remove` also
deletes the plugin's saved options and data** (the options, secrets and data Claude Code keeps for the
plugin), so note any you set and enter them again afterwards. If the script cannot read where the
marketplace was added from, or a local folder is gone, it stops before removing anything.

- Plain client with a config: the script then runs the new client installer itself.
- Bridge host or other service: nothing is installed or restarted. The script prints the client
  command, and the server command for when you want to move and restart the Bridge. Until then the
  service runs from the old version folder, which Claude Code may delete later.
- Set up with `deploy`: nothing is installed. Run the same `deploy` command again when you want to.

If a step fails after the removal, run the script again: it keeps the source in
`backups/ai-connect-pending-source.json` in Claude Code's folder (owner-only; it may hold a sign-in)
until the plugin is installed. If you recover by hand, delete that file. A source that holds a sign-in
or token is never printed, so no add command is shown for it.

If the add fails, check that git on this machine can read the repository, over SSH (needs a GitHub
SSH key: `git ls-remote git@github.com:mbadali25/ai-connect.git`) and HTTPS, or add your clone
(`claude plugin marketplace add "/full/path/to/ai-connect"`). A git URL on another host needs its
`.git` suffix.

## Steps by hand, on each machine

1. Close other Claude Code sessions.
2. Note how this machine was set up: client or Bridge host, with `install` or with `deploy`, and
   whether you used `--http` or a custom VPN subnet.
3. Add the new marketplace and install the new plugin. Leave the old plugin installed for now:

   ```bash
   claude plugin marketplace add mbadali25/ai-connect
   claude plugin install ai-connect@ai-connect
   ```

   If the add cannot clone it (for example over SSH with no GitHub key), a local clone also
   [works](03-plugin-install.md#add-the-marketplace-and-install). On a machine already on
   `ai-connect@ai-connect`, `claude plugin update` fails, so
   [remove the marketplace, add it again and reinstall](03-plugin-install.md#after-every-plugin-update)
   instead. Removing it uninstalls the plugin and deletes its saved options and data.

4. Run the installer again from the
   [new plugin directory](03-plugin-install.md#find-the-plugin-directory). **This is required.** The
   registration, and on a Bridge host the service, still point into the old folder.

   | Set up as | Linux, macOS | Windows |
   |---|---|---|
   | Client | `bash install.sh --client` | `.\install.cmd -Client` |
   | Bridge host | `bash install.sh --server` | `.\install.cmd -Server` |

   Add `--http` / `-Http` and the VPN subnet option again if you used them.

5. If you added the `@.../integrations/claude-code/CLAUDE.md` line to your `CLAUDE.md`, point it at
   the new path.
6. Last, uninstall the old plugin, if you have it:

   ```bash
   claude plugin uninstall ai-connect@useful-claude-add-ons
   ```

   It cannot be installed again: that marketplace no longer ships it. Keep the
   `useful-claude-add-ons` marketplace if you use its other plugins.

7. Restart Claude Code and [verify](07-verify.md).

## If the machine was set up with `deploy`

Run the same `deploy` command again from the new plugin directory (`bridge`, or
`peer ... --register-mcp`). It updates its own copy of the code.

If you once used `deploy --install-hooks`, uninstall the old plugin ID yourself (step 6), or leave
it to `deploy uninstall`, which removes both IDs.

## Do not keep both

Two copies installed means two sets of watcher hooks, so finish with step 6.
