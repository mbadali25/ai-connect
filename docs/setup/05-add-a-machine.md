# 5. Add a machine

[Back to the index](README.md)

Before you start, the new machine needs: the [prerequisites](01-prerequisites.md), the
[VPN](02-vpn-tailscale.md) up, and the [plugin](03-plugin-install.md) installed.

It then needs its own identity from the Bridge. The usual way is a one-time **join code**. For
token files and other methods see [Create a token](../tokens/mint/) and
[Add it to other systems](../tokens/add-to-other-systems/).

## Step 1: make a join code (on the Bridge host)

In the Bridge host's plugin directory:

```bash
bin/ai-connect bridge invite --name laptop        # Windows: bin\ai-connect.cmd bridge invite --name laptop
```

The code is shown once, works once and expires after 1 hour. Treat it like a password. Send it
privately.

## Step 2: join (on the new machine)

In the new machine's plugin directory, create the Python environment first, then join.

Linux, macOS:

```bash
python3 -m venv ~/.local/share/ai-connect/venv
~/.local/share/ai-connect/venv/bin/python -m pip install -r requirements.txt
bin/ai-connect join
```

Windows:

```powershell
py -3 -m venv "$env:USERPROFILE\AppData\Local\ai-connect\venv"
& "$env:USERPROFILE\AppData\Local\ai-connect\venv\Scripts\python.exe" -m pip install -r requirements.txt
bin\ai-connect.cmd join
```

This is the per-user place the installer uses in step 3, so a plugin update keeps it.

Paste the code at the hidden prompt. Do not put it on the command line, where shell history keeps
it. This writes the machine's name, token and Bridge address to `~/.config/ai-connect/config.yaml`.

A code made the default way is redeemed over TLS, pinned to the Bridge's certificate fingerprint. It is
sent in **clear text** only if it was made with `--plain` or the Bridge has TLS off
(`server.tls.enabled: false`). Use the VPN either way.
On a new machine such a plain code is taken only with `bin/ai-connect join --plain` (0.2.61); without
it the join stops and the code is not used up.

## Step 3: register with Claude Code (on the new machine)

```bash
bash install.sh --client          # Linux, macOS
```

```powershell
.\install.cmd -Client             # Windows
```

It keeps the config from step 2, adds the `ai-connect` tools to Claude Code for your user, and
writes four small hooks that report busy, idle or waiting. Restart Claude Code.

No service and no administrator rights are needed on a client. **Untested on macOS.**

## Optional extras

Let Claude follow the peer rules: add this line to `~/.claude/CLAUDE.md` (the installer prints the
exact line). The path contains the version, so change it after each update.

```text
@<plugin directory>/integrations/claude-code/CLAUDE.md
```

The plugin README also lists
[permission entries](../../plugin/ai-connect/README.md#4-claude-code-permissions-optional) that skip
confirmation prompts for these tools. Skipping prompts means less review of what a session sends.

## Remove a machine later (on the Bridge host)

```bash
bin/ai-connect bridge list
bin/ai-connect bridge revoke --name laptop
```

The Bridge drops it within seconds. No restart is needed. To remove it from the tailnet too:
`bash vpn/revoke.sh --name laptop` (only if you used `mint-key`).

Next: [Verify](07-verify.md)
