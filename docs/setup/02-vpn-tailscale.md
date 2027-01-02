# 2. VPN / Tailscale

[Back to the index](README.md)

Every machine must reach the Bridge on TCP **10000** (encrypted, `wss://`). A Bridge set up with
0.3.1 or later serves nothing else. An earlier one also serves TCP **9999** (unencrypted, `ws://`,
deprecated) until its operator closes it: for such a Bridge, allow both.

Already have all machines on one VPN with open access? Note the Bridge's VPN IP and go to
[page 3](03-plugin-install.md).

```bash
tailscale ip -4      # run on the Bridge host: the 100.x.y.z address everything else uses
```

Use that IP, not the host name.

## Option A: join by hand

Install Tailscale and sign in on each machine as you normally would. To keep another VPN on the
same machine working, take no routes, exit node or DNS from the tailnet:

```bash
tailscale up --accept-routes=false --exit-node= --accept-dns=false
```

Linux usually needs `sudo` for this. **Untested.**

If your tailnet policy restricts traffic, allow these machines to reach the Bridge on port 10000
(and 9999 for a Bridge that still serves `ws://`). The shipped policy template ([`acl-template.hujson`](../../plugin/ai-connect/vpn/acl-template.hujson))
only lets machines tagged `tag:ai-peer` (and the admin) reach a machine tagged `tag:bridge`. A
machine you joined by hand without the tag is blocked by that policy unless it belongs to the admin.

## Option B: let AI Connect set up the tailnet

For a locked-down setup: tagged machines, and one single-use key for each new one.

**Warning: `tailnet-setup --apply` replaces your whole tailnet policy.** If you already have rules,
merge the template into your own policy file and pass it with `--acl FILE`.

You need a Tailscale API access token (admin console, Settings, Keys). It is used once and not
stored. Revoke it afterwards. Run these on the Bridge host, from the
[plugin directory](03-plugin-install.md#find-the-plugin-directory).

Linux, macOS:

```bash
read -rs TS_API_TOKEN && export TS_API_TOKEN     # paste the token; it is not shown
bash deploy/deploy.sh tailnet-setup              # preview only: shows the change
bash deploy/deploy.sh tailnet-setup --apply      # asks before it replaces the policy
unset TS_API_TOKEN
```

Windows (without `TS_API_TOKEN` set, the command asks for the token):

```powershell
deploy\deploy.ps1 tailnet-setup
deploy\deploy.ps1 tailnet-setup --apply
```

Options: `--admin you@example.com` (who owns the tags), `--device NAME` (the Bridge is another
machine). The old policy is saved to `~/.config/ai-connect/acl-backups/`. To undo, paste it back in
the admin console.

Then, for each new machine:

```bash
# on the Bridge host
bash vpn/mint-key.sh --name laptop --expiry 1h --out laptop.key    # Windows: vpn\mint-key.ps1
# move laptop.key to the new machine privately, then on the new machine
bash vpn/vpn-up.sh --auth-key-file laptop.key --bridge 100.x.y.z --hostname laptop   # Windows: vpn\vpn-up.ps1
```

The key works once. `vpn-up` deletes the key file after a successful join. It checks ports 10000 and
9999, so run it after the Bridge is up ([page 4](04-bridge-host.md)).

More detail: [VPN README](../../plugin/ai-connect/vpn/README.md) and
[deploy runbook](../../plugin/ai-connect/deploy/README.md). **Untested here:** none of the
Tailscale commands were run.

Next: [Install the plugin](03-plugin-install.md)
