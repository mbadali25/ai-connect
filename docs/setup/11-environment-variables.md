# Environment variables

[Back to the index](README.md)

You do not need any of these for a normal setup. Settings live in
`~/.config/ai-connect/config.yaml`. This page lists every `AI_CONNECT_*` variable the plugin
reads, checked against the source code of version 0.2.38. The Tailscale variables (`TS_*`) are not
listed here.

## Session and client

Set these in the shell that starts `claude`. For example, `AI_CONNECT_PEER_NAME=<name> claude`
(PowerShell: `$env:AI_CONNECT_PEER_NAME = '<name>'; claude`).

Variables set in that shell do not reach the HTTP/SSE server for other MCP clients. It runs as its
own service (a systemd unit, on Windows a scheduled task) with its own environment.

| Variable | What it does |
|---|---|
| `AI_CONNECT_PEER_NAME` | The whole peer name, instead of `<client.name>:<label>`. It wins over `client.name_mode: per-project`. The Bridge accepts `client.token` only for `client.name` and `<client.name>:<label>` (label: letters, digits, `.`, `_`, `-`, at most 64). Any other name needs [its own token](#a-name-with-its-own-token) |
| `AI_CONNECT_PEER_SUFFIX` | Added to the session's label as `-<suffix>` (at most 16 characters). Ignored when `AI_CONNECT_PEER_NAME` is set, when `per-project` mode uses the project's own token, and by the HTTP/SSE server |
| `AI_CONNECT_PROJECT_DIR` | The only directory `peer_send` and `peer_context` may share files from. Overrides `client.project_dir` |
| `AI_CONNECT_MAX_FILE_BYTES` | Largest file `peer_send` and `peer_context` share. Default `49152` (48 KiB). The Bridge's message limit still applies |
| `AI_CONNECT_MAX_MESSAGE_BYTES` | The Bridge's message limit as the client assumes it. Default `65536`. It does not change the Bridge: set it to match `server.max_message_bytes` |
| `AI_CONNECT_REQUEST_TIMEOUT` | Seconds to wait for the Bridge to answer `peer_list` and `peer_history`. Default `30`. An invalid value or one of 0 or less is ignored |

### A name with its own token

Such a name starts with a letter or digit, has letters, digits and hyphens only, is at most 63
characters long and is not `Bridge` in any case (a reserved name). What to run depends on the machine
the second session is on. Run the commands in the plugin folder (`plugin/ai-connect` in a clone).

**Warning: on the Bridge machine, do not add a name with `deploy/setup.sh` or `deploy\setup.ps1`.**

- `session --name <name> --apply` also copies the plugin to `deploy`'s folder and restarts the Bridge
  service. On a Bridge set up with `install.sh` or `install.cmd` it registers the service again to
  run from that folder (with `sudo` on Linux, an elevated PowerShell on Windows). On Windows it stops
  the task first, so a refused step leaves the Bridge down.
- `bridge --enrol <name>=<token_sha256> --apply` first runs the whole `deploy bridge`: it moves the
  service to `deploy`'s copy, can rewrite the listen address and port (port 9999 unless you pass
  `--port`), can install Tailscale and resets the firewall rule to `100.64.0.0/10` (unless you pass
  `--vpn-subnet`). On a Bridge set up with `install.sh` or `install.cmd` this can cut off peers.

The steps below change only the Bridge's `config.yaml` and, for a session on the Bridge machine,
add the token file. A running Bridge (0.2.12 or later) reads new names within a few seconds: no restart, no `sudo`,
no elevation. They are the same for a Bridge set up with `install.sh` or `install.cmd`
([as these pages do](04-bridge-host.md)) and for one set up with `deploy`. Do them as the user who
set up the Bridge.

#### The second session is on the Bridge machine

```sh
mkdir -p ~/.config/ai-connect/session-tokens && chmod 700 ~/.config/ai-connect/session-tokens
bin/ai-connect bridge token --name <name> --out ~/.config/ai-connect/session-tokens/<name>.token
```

```powershell
bin\ai-connect.cmd bridge token --name <name> --out "$env:USERPROFILE\.config\ai-connect\session-tokens\<name>.token"
```

This makes the token, writes it to an owner-only file where the session looks for it, and adds its
hash to the Bridge's `config.yaml`. The token is not printed. Ignore the line it prints about
carrying the file to another machine and running `ai-connect join`: the file is already in place.
If the name is already enrolled, the command refuses and changes nothing.

#### The second session is on another machine

1. On that machine, already set up, make the token. Without `--apply` it only prints the plan and
   makes no token.

   ```sh
   deploy/setup.sh session --name <name> --apply
   ```

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\setup.ps1 session --name <name> --apply
   ```

   The token is written to an owner-only file under `~/.config/ai-connect/session-tokens/` and is
   not printed. The command prints the name and `token_sha256`, the token's hash. It also prints
   commands to run on the Bridge, to add the name (`bridge --enrol`, `deploy add-peer`) and to
   remove it (`deploy remove`, `installer.py revoke-peer`): **run none of them** (see the warning
   above).

2. On the Bridge machine, copy `~/.config/ai-connect/config.yaml`
   (Windows: `%USERPROFILE%\.config\ai-connect\config.yaml`) to `config.yaml.bak`. Open
   `config.yaml` in a text editor, without `sudo`, and add one line under `auth:` > `peers:`,
   indented like the other names:

   ```yaml
   auth:
     peers:
       <name>: "<token_sha256>"
   ```

   Keep every other line. Do not add a second `auth:` or `peers:`. If it reads `peers: {}`, remove
   the `{}`. If `<name>` is already listed, replace its line: the token it had stops working. The
   file holds a token, so do not paste it anywhere.

   Save and close it at once. Until then, run no `ai-connect` command that changes the Bridge and
   let no machine join: your save would undo that change, and could bring back a revoked name.

3. Check the file the way the Bridge loads it, then check that the name is listed:

   ```sh
   bin/ai-connect bridge tls status   # Windows: bin\ai-connect.cmd bridge tls status
   bin/ai-connect bridge list         # Windows: bin\ai-connect.cmd bridge list
   ```

   If the first command prints an error, fix the file or restore the copy now: a running Bridge
   keeps its old list of names, and will not start again with a broken file. `bridge list` alone
   does not check the hashes. When both are good, delete `config.yaml.bak` (it holds a token too).

Only the hash goes to the Bridge machine. The token file stays where it was made.

#### Start the session and check it

On the machine that has the token file:

```sh
AI_CONNECT_PEER_NAME=<name> claude
```

```powershell
$env:AI_CONNECT_PEER_NAME = '<name>'; claude
```

In that session, ask "Check the AI Connect status". It should say `Connected as '<name>'`.

#### Remove a name or replace a lost token

On the Bridge machine, run this, then delete the name's token file:

```sh
bin/ai-connect bridge revoke --name <name>   # Windows: bin\ai-connect.cmd bridge revoke --name <name>
```

For a lost token, then follow the steps above again.

## Install locations

| Variable | What it does |
|---|---|
| `AI_CONNECT_HOME` | Folder for the Python environment, the copy of the plugin that `deploy` makes, and the installers' runtime copy of the plugin. Default `~/.local/share/ai-connect` (Windows: `%USERPROFILE%\AppData\Local\ai-connect`) |
| `AI_CONNECT_VENV` | The Python environment itself. Default: `venv` under `AI_CONNECT_HOME` |

The installers, `deploy` and the `ai-connect` command use these. The watcher hooks use them only
when the value is an absolute path under your home directory and outside the current project.

## Install, join and deploy

A command-line option wins over the matching variable, with one exception: a set `AI_CONNECT_INVITE`
wins over the `--invite` prompt flag.

| Variable | What it does |
|---|---|
| `AI_CONNECT_JOIN_CODE` | Join code for `ai-connect join`, instead of an argument or `--code-file` |
| `AI_CONNECT_INVITE` | Invite code for `deploy join`. `--invite-file` wins over it. While it is set, `--invite` does not prompt and this code is used |
| `AI_CONNECT_PEER_TOKEN` | This machine's peer token for `deploy peer` and `deploy test`, instead of `--token-file` |
| `AI_CONNECT_ALLOW_ROOT` | Linux and macOS: `1` allows running as root, `0` refuses it (`true`/`false`, `yes`/`no`, `on`/`off` also work). `--allow-root` wins; this wins over `install.allow_root` |
| `AI_CONNECT_BRIDGE_HOST` | Bridge address for the reachability check of `vpn-up`, instead of `--bridge` |
| `AI_CONNECT_INSTALLER` | Path to `installer.py` for `mint-key --peer-token`, instead of `--installer` |
| `AI_CONNECT_OAUTH_FILE` | File for the Tailscale OAuth client. Default `~/.config/ai-connect/tailscale-oauth.json` |
| `AI_CONNECT_TS_STATE_DIR` | State folder for userspace-mode `tailscaled`. Default `~/.config/ai-connect/tailscale-userspace` |

`AI_CONNECT_JOIN_CODE`, `AI_CONNECT_INVITE` and `AI_CONNECT_PEER_TOKEN` hold secrets. Prefer the
file options or the hidden prompt. Do not put them in shell profiles or project settings.

## Internal and test variables

Leave these unset. They exist for the test suite or for the scripts' own use.

| Variable | What it changes |
|---|---|
| `AI_CONNECT_DEPLOY_OS` | Treat the machine as `linux` or `windows` |
| `AI_CONNECT_DEPLOY_PLATFORM` | Which OS the Tailscale installer targets (`linux`, `windows`, `darwin`) |
| `AI_CONNECT_DEPLOY_ROOT` | `1` acts as root, `0` as not root |
| `AI_CONNECT_ROOT_HOME` | Stands in for root's home directory |
| `AI_CONNECT_ROOT_WARNED` | Set by `install.sh` so the root warning is shown once |
| `AI_CONNECT_SYSTEMD_DIR` | Where systemd units are written. Default `/etc/systemd/system` |
| `AI_CONNECT_UFW_CONF` | The `ufw.conf` that is read. Default `/etc/ufw/ufw.conf` |
| `AI_CONNECT_OS_RELEASE` | The `os-release` that is read. Default `/etc/os-release` |
| `AI_CONNECT_TAILSCALE_DIRS` | Folders searched for the `tailscale` command when it is not on `PATH` |
| `AI_CONNECT_TSD_WAIT` | Seconds to wait after starting userspace `tailscaled`. Default `2` |
| `AI_CONNECT_DEPLOY_HEALTH_WAIT` | Seconds `deploy` waits for the Bridge to answer. Default `20` |
| `AI_CONNECT_DEPLOY_STOP_WAIT` | Seconds `deploy` waits for the Windows Bridge task to stop. Default `15` |
| `AI_CONNECT_DEPLOY_SMOKE_WAIT` | Seconds the `deploy test` message check waits. Default `10` |
