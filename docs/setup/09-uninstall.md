# Uninstall

[Back to the index](README.md)

Do the steps in this order. The installer must run **before** you remove the plugin, because it
lives inside the plugin directory.

## 1. Take the machine off the Bridge (on the Bridge host)

```bash
bin/ai-connect bridge revoke --name laptop
```

## 2. Run the uninstaller (on the machine)

From the [plugin directory](03-plugin-install.md#find-the-plugin-directory):

```bash
bash install.sh --uninstall        # Linux, macOS
```

```powershell
.\install.cmd -Uninstall           # Windows
```

It asks before it starts. It removes the services or scheduled tasks, the `ai-connect` tools and the
status hooks. It also removes the firewall rules the installer added: on Windows the rule
**AI-Connect Bridge**, with ufw the rules that carry the comment `AI-Connect Bridge`, with firewalld
the rules listed in `~/.config/ai-connect/firewalld-rules`. It then asks whether to delete
`~/.config/ai-connect`.

**Answering yes deletes the config, tokens, certificate and logs.** On a Bridge host every other
machine would have to join again.

On Linux and macOS it asks for your `sudo` password only when it removes a service or a firewall
rule (before 0.2.26 it may ask even on a client). **Untested on macOS.**

Set up with `deploy` instead? Use:

```bash
bash deploy/deploy.sh uninstall --dry-run     # preview
bash deploy/deploy.sh uninstall --yes         # add --purge to delete config and tokens too
```

## 3. Remove the plugin and marketplace

```bash
claude plugin uninstall ai-connect@ai-connect
claude plugin marketplace remove ai-connect
```

## 4. Clean up by hand

The uninstaller leaves these:

- **Linux firewall rules the installer did not add** (added by hand, or firewalld rules from an
  install made before the installer recorded them). For ufw, with your own subnet:

  ```bash
  sudo ufw delete allow from 100.64.0.0/10 to any port 9999 proto tcp
  sudo ufw delete allow from 100.64.0.0/10 to any port 10000 proto tcp
  ```

  For firewalld, list them with `sudo firewall-cmd --list-rich-rules`, remove them with
  `sudo firewall-cmd --permanent --remove-rich-rule='<rule>'`, then `sudo firewall-cmd --reload`.
- The `@.../integrations/claude-code/CLAUDE.md` line in your `CLAUDE.md`.
- `permissions.deny` entries in `~/.claude/settings.json` that name `observer.token`, `user.token`
  or `observer_client` (Bridge host), and any `mcp__ai-connect__*` allow entries you added.
- The venv, `~/.local/share/ai-connect/venv` (Windows:
  `%USERPROFILE%\AppData\Local\ai-connect\venv`; the uninstaller prints the command). `deploy` uses
  it too.
- Any leftover `venv` folder in a plugin directory.

## 5. Tailscale (optional)

Only if nothing else uses it. These scripts are in the plugin directory, so run them **before
step 3**:

```bash
bash vpn/vpn-down.sh --logout       # Windows: vpn\vpn-down.ps1 --logout
bash vpn/revoke.sh --name laptop    # on the Bridge host: delete the node from the tailnet
```
