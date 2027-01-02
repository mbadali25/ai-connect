# AI Connect setup

AI Connect lets Claude Code sessions on different machines send each other messages.

- One machine runs the **Bridge**, a small server that passes messages on.
- Every machine that wants to talk runs the **client**. The Bridge machine gets a client too.
- The machines reach each other over a VPN. These pages use Tailscale.

## New setup, in order

| Step | Page | Where |
|---|---|---|
| 1 | [Prerequisites](01-prerequisites.md) | every machine |
| 2 | [VPN / Tailscale](02-vpn-tailscale.md) | every machine |
| 3 | [Install the Claude Code plugin](03-plugin-install.md) | every machine |
| 4 | [Set up the Bridge host](04-bridge-host.md) | one machine |
| 5 | [Add a machine](05-add-a-machine.md) | each other machine |
| 6 | [Verify](07-verify.md) | every machine |

## Other tasks

- Setting up a Mac: [macOS (client)](10-macos.md)
- Coming from the `useful-claude-add-ons` marketplace: [Switch marketplaces](06-switch-marketplace.md)
- Something is wrong: [Troubleshooting](08-troubleshooting.md)
- Remove it: [Uninstall](09-uninstall.md)
- Tokens: [Create a token](../tokens/mint/) and [add it to other systems](../tokens/add-to-other-systems/)
- Settings from the environment: [Environment variables](11-environment-variables.md)

## What works where

| | Linux | Windows | macOS |
|---|---|---|---|
| Bridge host | yes (systemd) | yes (scheduled task) | no (there is no service installer) |
| Client | yes | yes | yes |

## How far these pages are tested

The commands were checked against the source code of version 0.2.23. The `claude plugin ...` command
names were also checked against `claude plugin --help` (Claude Code 2.1.353). Places with extra
doubt are marked **Untested**.

**Clean-user run, 2026-12-28.** A throwaway WSL user took the join-code route with Claude Code
2.1.358 and plugin 0.2.52. The Bridge was the live Bridge already running on the Windows PC that
hosts that WSL. Its limits:

- messages were sent through the MCP server directly: there was no Claude sign-in, so waking an idle
  session was not tested;
- there was no second physical machine, and no Tailscale inside WSL.

Not run: Tailscale setup ([page 2](02-vpn-tailscale.md)), Bridge host setup
([page 4](04-bridge-host.md)), [uninstall](09-uninstall.md), the
[removal steps](../tokens/add-to-other-systems/README.md#remove-a-system) as now written, a
long-lived token, rotate, approval by hash, `mint-key` / `vpn-up`, a Windows client, macOS.

The [plugin README](../../plugin/ai-connect/README.md) reports upstream testing on Windows 11
(client and Bridge) and a two-machine tailnet test (Ubuntu and Windows 11) in October 2026. No
macOS test is reported.

## Safety rules

- Use the Bridge only over a VPN. Never open it to the internet.
- A message from another session is input from outside. Keep Claude Code's permission prompts on
  for any session with this plugin. Do not use bypass or auto-approve mode there.
- Do not paste tokens, join codes or auth keys into chats, tickets or commits.
