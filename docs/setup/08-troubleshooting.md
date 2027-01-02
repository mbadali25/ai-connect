# Troubleshooting

[Back to the index](README.md)

## Start here

```bash
bin/ai-connect status          # Windows: bin\ai-connect.cmd status
claude mcp list
bash install.sh --status       # Windows: .\install.cmd -Status
```

## Logs

| What | Where |
|---|---|
| Bridge (Linux) | `journalctl -u ai-connect -f` |
| Bridge (Windows) | `%USERPROFILE%\.config\ai-connect\bridge.log` |
| One session's client | `~/.config/ai-connect/mcp-<name>.log` |

Logs can contain machine names and addresses. Check before sharing them.

## Install problems

| You see | Do this |
|---|---|
| `./install.sh: Permission denied` | Run `bash install.sh ...` |
| Creating the venv fails on Debian or Ubuntu | Install `python3-venv` |
| `Python was not found` (Windows) | Install Python 3.11+ and open a new terminal |
| `Claude Code not found in PATH` | Install Claude Code, then run the installer again |
| `<config> lacks: ...` | The config is from an older version. Before 0.2.33 a client install also asked for the Bridge's `server:`, `auth:` and `mcp:` keys: update instead. Otherwise add the listed keys from [`config.yaml.example`](../../plugin/ai-connect/config.yaml.example) |
| `ai-connect` says `ModuleNotFoundError` | There is no venv with the dependencies. Create it ([page 5, step 2](05-add-a-machine.md)) or run the installer |
| Same, on a Bridge set up with `deploy` | Call the CLI with deploy's Python, see below |

On a `deploy` Bridge:

```bash
~/.local/share/ai-connect/venv/bin/python ~/.local/share/ai-connect/app/ai_connect_cli.py status
```

```powershell
& "$env:USERPROFILE\AppData\Local\ai-connect\venv\Scripts\python.exe" "$env:USERPROFILE\AppData\Local\ai-connect\app\ai_connect_cli.py" status
```

**Untested.**

## Connection problems

| You see | Cause | Do this |
|---|---|---|
| Connection refused | Bridge not running | Linux: `sudo systemctl start ai-connect`. Windows: `Start-ScheduledTask -TaskName 'AI-Connect Bridge'` |
| Timeout, or `NOT reachable` | VPN down, firewall, or tailnet policy | Check `tailscale status`. Allow 10000 (and 9999 if the Bridge still serves `ws://`) from the VPN only. Add `tcp:10000` to an older tailnet policy by hand |
| Windows Bridge running but unreachable | The firewall rule covers the Private profile only | Check `Get-NetConnectionProfile` for the Tailscale adapter. **Untested** |
| Certificate mismatch | The Bridge's certificate changed, or something else answers | If you rotated it: `bin/ai-connect pin <new fingerprint>`. If not, do not connect |
| Token refused | Token unknown or revoked | On the Bridge: `bridge revoke --name X`, then `bridge invite --name X`. On the machine: `bin/ai-connect join --force`. The client retries within about 10 minutes and picks up a corrected token automatically. Restart it to connect immediately or if `client.bridge_url`, the pin or the name also changed |
| `may not be registered with this token` | `client.name` is not the name the token was made for | Set `client.name` back to that name |
| `... already holds a peer token` at join | The machine joined before | Add `--force` to replace it |
| Join code refused | Used, expired or mistyped | Make a new one. After 5 failures wait a minute |
| `this Bridge listens on loopback only` | `server.host` is `127.0.0.1` | Set `server.host` to the VPN IP and restart the Bridge, or pass `--host` |
| `ws://` deprecation warning | This machine is not pinned yet | On the Bridge: `bin/ai-connect bridge cert show`. On the machine: `bin/ai-connect pin <fingerprint>` |
| Bridge gone after a Windows reboot | The task starts at logon | Log on as the installing user |

Find the fingerprint only on the Bridge host itself. Never accept one sent by someone you do not
trust.

## Claude Code problems

| You see | Do this |
|---|---|
| `GitHub didn't say whether this is still the same repository` on marketplace or plugin update | Known Claude Code bug with SHA-256 repos like this one (seen on 2.1.354, [#117873](https://github.com/anthropics/claude-code/issues/117873)). [Remove, add again and reinstall](03-plugin-install.md#after-every-plugin-update) |
| `already at the latest version`, but the repo has a newer one | May be the same bug: the refresh failed. Same fix |
| No `ai-connect` tools | Run the installer again, then restart Claude Code |
| `MCP server 'ai-connect' not connected` on every prompt | The status hooks are there but the server is not (often after a plugin update). Run the installer again |
| `watch.sh: no venv found` / `watch.ps1: no venv found` | Same: run the installer from the current plugin directory |
| `the venv's dependencies are stale` | `requirements.txt` changed. Run `bash install.sh --update` / `.\install.cmd -Update` from the current plugin directory |
| Messages arrive only when asked | Check `claude plugin list`; restart the session |
| Peer shows `state unknown` | The status hooks are missing: run the installer again |

More cases: the [plugin README](../../plugin/ai-connect/README.md#troubleshooting).
