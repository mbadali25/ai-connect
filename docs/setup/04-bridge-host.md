# 4. Set up the Bridge host

[Back to the index](README.md)

Do this once, on one machine, after [installing the plugin](03-plugin-install.md). Have its VPN IP
ready (`tailscale ip -4`). Run the installer in a real terminal: it asks questions.

## Linux

From the [plugin directory](03-plugin-install.md#find-the-plugin-directory):

```bash
bash install.sh --server
```

Type `bash install.sh` rather than `./install.sh`: it works whether or not the file is marked as runnable.

It asks for:

1. **Peer name of this machine** (letters, digits, hyphens).
2. **Bridge listen address**: the VPN IP. Never `0.0.0.0`. Do not keep the default `127.0.0.1`, or
   no other machine can connect.

The Bridge does not start on `0.0.0.0`, `::`, a public address, or a host name that resolves to one
of these (or does not resolve). Loopback, private, link-local and Tailscale (`100.64.0.0/10`)
addresses need nothing extra. To listen there deliberately, add the override to `config.yaml` and
restart the Bridge:

```yaml
server:
  host: "0.0.0.0"
  allow_public_listen: true
```

Then make sure a firewall limits who can reach ports 10000 and, on a Bridge that still serves
`ws://`, 9999. A Bridge that already listens
on such an address needs the override before it is restarted on a new version.

It then creates the Python environment, writes `~/.config/ai-connect/config.yaml`, makes the TLS
certificate, registers AI Connect with Claude Code, installs the `ai-connect` systemd service and
adds a firewall rule for port 10000.

A new Bridge config has `server.tls.required: true` (0.3.1): there is no unencrypted `ws://`
listener, so every peer needs the certificate fingerprint the installer prints. An existing config is
left as it is and keeps its listeners. To serve `ws://` again, run
`bin/ai-connect bridge tls allow-plain` and restart the Bridge; the firewall then needs port 9999
too (run the installer again).

Options:

- `--vpn-subnet=CIDR`: who may connect (default `100.64.0.0/10`, Tailscale).
- `--http`: also run a server on `127.0.0.1:9998` for other MCP clients.

## Windows

In the plugin directory:

```powershell
.\install.cmd -Server
```

Windows asks for administrator rights (UAC); the installer continues in a new window. The questions
are the same. It creates the scheduled task **AI-Connect Bridge** and a firewall rule for port
10000 (Private network profile only; an existing Bridge config keeps 9999 as well). Options: `-VpnSubnet 10.0.0.0/24`, `-Http`.

## macOS

There is no Bridge installer for macOS. Use Linux or Windows.

## Check it

```bash
bash install.sh --status          # Linux
bin/ai-connect status
```

```powershell
.\install.cmd -Status             # Windows
bin\ai-connect.cmd status
```

Expect the service or task running, a `wss://<VPN IP>:10000` bridge address and a certificate that
matches the pin.

## The other way: `deploy`

`bash deploy/deploy.sh bridge` (Windows: `deploy\deploy.ps1 bridge` in an elevated PowerShell) also
sets up a Bridge. Add `--dry-run` to see the steps first. Its copy of the code survives plugin
updates, but:

- it does not register AI Connect with Claude Code on the Bridge host.

For that reason these pages use `install`. Do not mix the two on one machine.

See the [deploy runbook](../../plugin/ai-connect/deploy/README.md) if you want it anyway.

Next: [Add a machine](05-add-a-machine.md)
