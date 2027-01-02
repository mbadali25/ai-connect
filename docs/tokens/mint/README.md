# Mint, list, revoke, rotate

All of this runs on the **Bridge machine**.

## Two different secrets

| | AI Connect token / join code | Tailscale auth key |
|---|---|---|
| Lets a machine | talk on the Bridge under one name | join your private network |
| Made by | `ai-connect bridge ...` | `plugin/ai-connect/vpn/mint-key` |
| Lifetime | code: 1h (max 24h, or 7d with `--allow-long-expiry`). Token: **never expires** | key: 1 day, single use |
| Ended by | `ai-connect bridge revoke` | `vpn/revoke` removes the joined node |

A new machine that is not on the VPN needs both. Revoking one does not revoke the other.

## Scripts

| Script | Does |
|---|---|
| `invite.sh NAME ADDRESS CODE_FILE [EXPIRY] [--unrestricted]` | single-use join code (the usual way) |
| `issue-token.sh NAME TOKEN_FILE [--unrestricted]` | long-lived token, for a machine that cannot use a code |
| `revoke.sh NAME` | end the token and any unused code, then list |
| `rotate.sh NAME ADDRESS CODE_FILE [--unrestricted]` | revoke, then a new code; the machine is offline until it joins again |

- The scripts write secrets to owner-only files. They never print them. Delete a file once it is used.
- `NAME` is 1-63 letters, digits or hyphens. An existing name must be revoked before it gets a new code or token.
- Set `AI_CONNECT_DIR` to the Bridge's [installed plugin directory](../../setup/03-plugin-install.md#find-the-plugin-directory)
  first, or `AI_CONNECT_CLI` to its `bin/ai-connect` (`.cmd` on Windows). The scripts here do not fall
  back to this checkout. `check.sh` needs the same on each machine.
- An "installed plugin directory" can be an old copy: a plugin update adds a new folder and leaves the
  old one (seen: 0.2.28 while the Bridge ran 0.2.52). Better, set `AI_CONNECT_CLI` to the launcher in
  the per-user copy that the installer made:

  | Set up with | Linux | Windows |
  |---|---|---|
  | `install.sh` / `install.cmd` | `~/.local/share/ai-connect/runtime/bin/ai-connect` | `%LOCALAPPDATA%\ai-connect\runtime\bin\ai-connect.cmd` |
  | `deploy/deploy.sh` / `deploy.ps1` | `~/.local/share/ai-connect/app/bin/ai-connect` | `%LOCALAPPDATA%\ai-connect\app\bin\ai-connect.cmd` |

  If both folders exist, compare the version in each one's `.claude-plugin/plugin.json` with the
  Bridge's. `AI_CONNECT_HOME`, when set, replaces the `ai-connect` folder above.
- `join.sh` (in [add-to-other-systems/](../add-to-other-systems/README.md)) is different: with
  `AI_CONNECT_DIR` unset it uses this checkout's `plugin/ai-connect`, and does not read `AI_CONNECT_CLI`.
- `rotate.sh` checks that the CLI can make a code before it revokes anything.
- Once `auth.allow` restricts any peer, a name with no entry is refused a code or token. For a machine of
  your own add `--unrestricted` (`-Unrestricted` to the `.ps1` scripts). A restricted machine keeps its
  entry through `rotate`. `deploy add-peer` and `approve` take `--unrestricted` too.
- To preview, run `ai-connect bridge invite|token|revoke` directly with `--dry-run`.

## List

```bash
plugin/ai-connect/bin/ai-connect bridge list
```

On Windows the launcher is `plugin\ai-connect\bin\ai-connect.cmd`.

Shows enrolled names and each join code as pending, used or expired. It shows no secrets.

## Join code safety

The code is redeemed over TLS with a pinned certificate. If there is no certificate yet, `invite` makes
one and tells you to **restart the Bridge**. The `wss://` port (default 10000) must be open on the VPN.
A `--plain` code (for very old peers) sends the secret and the token unencrypted.

## Tailscale keys

```bash
plugin/ai-connect/vpn/mint-key.sh --name laptop --out laptop.tskey
plugin/ai-connect/vpn/revoke.sh --name laptop
```

`revoke` removes the node. On Windows use the `.ps1` scripts.

Needs the one-time OAuth setup in [vpn/README.md](../../../plugin/ai-connect/vpn/README.md).
Always pass `--out`; without it the key is printed. `revoke` deletes nodes only: these scripts have
no command that cancels an unused key, so let it expire or delete it in the Tailscale admin console.

## Observer and user tokens

`installer.py observer-token` (read all traffic) and `installer.py user-token` (write as a person) make a
new token, which replaces the old one within seconds. Run them with the plugin's venv Python.
