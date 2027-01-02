# Add another system

You need Python 3.11+, Claude Code, and a Bridge that is already running.

## 1. Network (skip if the machine is already on the VPN)

On the Bridge machine:

```bash
plugin/ai-connect/vpn/mint-key.sh --name laptop --out laptop.tskey
```

On the new machine, after copying the file over:

```bash
plugin/ai-connect/vpn/vpn-up.sh --auth-key-file laptop.tskey --bridge 100.x.y.z --hostname laptop
```

`vpn-up` probes ports 10000 (`wss://`) and 9999 (`ws://`), and reports the Bridge reachable when either
answers, so a TLS-only Bridge (no port 9999) passes.

## 2. Install the plugin on the new machine

```bash
claude plugin marketplace add <path or repository of ai-connect>
claude plugin install ai-connect@ai-connect
```

Set `AI_CONNECT_DIR` to the installed plugin directory before step 3, on the new machine and on the
Bridge machine. Claude Code normally keeps it here, one folder per version (under
`CLAUDE_CONFIG_DIR` instead of `~/.claude` if you set that):

On Linux, macOS or Git Bash, list the versions, then use the one `claude plugin list` shows:

```bash
ls ~/.claude/plugins/cache/ai-connect/ai-connect/
export AI_CONNECT_DIR="$HOME/.claude/plugins/cache/ai-connect/ai-connect/<version>"
```

```powershell
# Windows
Get-ChildItem "$env:USERPROFILE\.claude\plugins\cache\ai-connect\ai-connect"
$env:AI_CONNECT_DIR = "$env:USERPROFILE\.claude\plugins\cache\ai-connect\ai-connect\<version>"
```

If you added the marketplace from a local clone and the folder is not there, see
[Find the plugin directory](../../setup/03-plugin-install.md#find-the-plugin-directory). On the
Bridge machine, a [per-user copy](../mint/README.md#scripts) made by the installer is better.

`invite` and `check` stop without it (or `AI_CONNECT_CLI`); `join` falls back to the clone's
`plugin/ai-connect` and installs that copy instead. The venv is per user
(`~/.local/share/ai-connect/venv`, on Windows `%USERPROFILE%\AppData\Local\ai-connect\venv`), so a
plugin update keeps it; run the new directory's `install.sh --update` / `install.cmd -Update` so the
MCP server runs the new code.

## 3. Join

The `docs/tokens` scripts are in this repository, not in the installed plugin. On both machines, clone
it and run them from the clone's root. HTTPS needs no sign-in; SSH needs a GitHub SSH key (see
[access](../../setup/01-prerequisites.md#access-to-the-repository)):

SSH:

```bash
git clone git@github.com:mbadali25/ai-connect.git
```

HTTPS:

```bash
git clone https://github.com/mbadali25/ai-connect.git
```

Then `cd ai-connect`. On the Bridge machine, make the code:

```bash
docs/tokens/mint/invite.sh laptop 100.x.y.z laptop.code
```

Get `laptop.code` to the new machine ([below](#getting-the-code-to-the-new-machine)),
[check it](#check-the-code-before-you-join), then on the new machine:

```bash
docs/tokens/add-to-other-systems/join.sh laptop.code
```

### Getting the code to the new machine

Until it is used or expires (1 hour by default), whoever holds the code can join as that name. Never
put it in a chat, ticket, email or command line. Delete the Bridge machine's copy once it is across.

- **You have a private file channel** (for example `scp` over the VPN): copy the file, and check that
  only your user can read the copy.
- **You can see the code on the new machine** (for example through a shared password manager): skip
  the file and `join.sh`, and follow [page 5](../../setup/05-add-a-machine.md#step-2-join-on-the-new-machine),
  pasting at the hidden prompt.
- **No file transfer at all:** encrypt the code to a key that only the new machine holds. You only
  need to copy and paste text that is safe to see. The commands are for `bash` (Git Bash on Windows)
  and need `openssl`.

1. New machine: make an RSA 4096 key, and print the public half and its fingerprint.

   ```bash
   ( umask 077; openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:4096 -out join.key )
   openssl pkey -in join.key -pubout -out join.pub
   openssl pkey -pubin -in join.pub -outform DER | openssl dgst -sha256
   cat join.pub
   ```

2. Bridge machine: run this line on its own, paste the public key, press Enter, then Ctrl-D.

   ```bash
   cat > join.pub
   ```

   Run the fingerprint command and compare the result with the new machine's. **Stop if they differ:**
   someone else's key would get the code.

   ```bash
   openssl pkey -pubin -in join.pub -outform DER | openssl dgst -sha256
   ```

3. Bridge machine: make the code, encrypt it (OAEP with SHA-1, the `openssl` default) and delete the
   plain copy. Copy the printed base64 block.

   ```bash
   docs/tokens/mint/invite.sh laptop 100.x.y.z laptop.code
   openssl pkeyutl -encrypt -pubin -inkey join.pub -pkeyopt rsa_padding_mode:oaep -in laptop.code | openssl base64
   rm laptop.code join.pub
   ```

4. New machine: run this line on its own, paste the block, press Enter, then Ctrl-D.

   ```bash
   cat > code.enc
   ```

   Then decrypt it. The code goes straight into a new file with mode 0600 (on Windows the file takes
   the folder's permissions instead) and is not shown. An old `laptop.code` is removed first, because
   writing over a file keeps its old mode.

   ```bash
   rm -f laptop.code
   ( umask 077; openssl base64 -d -in code.enc | openssl pkeyutl -decrypt -inkey join.key -pkeyopt rsa_padding_mode:oaep -out laptop.code )
   grep -q '[^[:space:]]' laptop.code && echo "code file OK" || echo "code file is blank"
   rm join.key join.pub code.enc
   ```

   Then [check the code](#check-the-code-before-you-join) and join.

   If the check says blank, start again at step 1. `test -s` is not enough here: it passes a file that
   holds only a newline.

One RSA 4096 message holds 470 bytes. A code for an IP address or short host name is well under
that; for a very long host name `openssl` stops with `data too large`.

### Check the code before you join

Nothing proves who sent you the code or the encrypted block: anyone who has your public key can
encrypt a code of their own, for their own Bridge. Before `join.sh`, do a dry run. It redeems
nothing and keeps the file. It needs the venv
([page 5, step 2](../../setup/05-add-a-machine.md#step-2-join-on-the-new-machine); create it and
install the requirements, but do not run `join` there yet). Add `--force` if this machine already
has a token.

```bash
plugin/ai-connect/bin/ai-connect join --code-file laptop.code --dry-run
```

Check that the Bridge address and port it prints are your Bridge's, and that the certificate SHA-256
matches what `ai-connect bridge cert show` prints on the Bridge machine. If either differs, delete
`laptop.code` and do not join.

`join.sh` also registers AI-Connect with Claude Code. The join prints a `Next: register with Claude
Code` line first; you only need that command if `join.sh` does not get to the end.

There is **no approve step** with a join code: making the code is the approval. Restart Claude Code afterwards.

## 4. Test

```bash
docs/tokens/add-to-other-systems/check.sh
```

Then in Claude Code ask for `peer_status` (the Bridge accepted the token), `peer_list` (you see the
others), and send a short message to one.

`deploy/deploy.sh test --bridge 100.x.y.z --name laptop` also exists, but it needs Tailscale and
connects over plain `ws://`, even on a machine pinned to `wss://`. It sends the token without TLS
and fails against a TLS-only Bridge.

## Other ways in

**With a long-lived token** (the machine cannot use a code):

On the Bridge machine, make the token and print the fingerprint (not secret):

```bash
docs/tokens/mint/issue-token.sh ci-box ci-box.token
plugin/ai-connect/bin/ai-connect bridge cert show
```

On the new machine:

```bash
plugin/ai-connect/bin/ai-connect join --token-file ci-box.token \
  --bridge 100.x.y.z:10000 --name ci-box --fingerprint <fingerprint>
```

The new machine needs the venv first ([page 5, step 2](../../setup/05-add-a-machine.md#step-2-join-on-the-new-machine)).
Delete the token file yourself once `check.sh` passes, then run `installer.py claude` with the venv Python.
On a machine that is already pinned, `join` keeps `wss://` and the pin without `--fingerprint`, and refuses another
Bridge address or port; `--fingerprint` replaces the pin and `--unpin` drops it. A pinned join, or `--unpin`, writes only
when the check at the Bridge succeeds; `--offline` writes unchecked.
On the Bridge machine, `--unpin` is refused while `server.tls.required` is true (`ai-connect bridge tls allow-plain` first).
A new machine needs `--fingerprint`, or `--plain` for plain `ws://`: without one the token file is not read.

**With approval by hash** (the token never leaves the new machine):

On the new machine. This prints `{"name": ..., "token_sha256": ...}`; the hash is not the token.

```bash
plugin/ai-connect/deploy/deploy.sh peer --name laptop --bridge 100.x.y.z --print-enrolment
```

On the Bridge machine. This is the approval (it may restart the Bridge service).

```bash
plugin/ai-connect/deploy/deploy.sh add-peer --name laptop --token-sha256 <token_sha256>
```

On the new machine, finish the setup (see `deploy/README.md`):

```bash
plugin/ai-connect/deploy/deploy.sh peer --name laptop --bridge 100.x.y.z --fingerprint <fingerprint> --register-mcp --install-hooks
```

`<fingerprint>` is what `ai-connect bridge cert show` prints on the Bridge machine. This route writes `wss://`, pinned.
A new machine gets plain `ws://` only with `--plain` in its place.

## Remove a system

1. Bridge: `docs/tokens/mint/revoke.sh laptop`
2. That machine, while it is still on the VPN: ask for `peer_status` in Claude Code. The revocation is
   confirmed only if the answer says the Bridge Server `refused the token`. `Reconnecting` or
   `Not connected` proves nothing: a network fault gives the same answer. `check.sh` does not show
   this either, because it does not test whether the Bridge accepts the token.
3. Bridge: `plugin/ai-connect/vpn/revoke.sh --name laptop` (only if you used `mint-key`). This removes
   the machine's Tailscale node, so do the check in step 2 first.
4. That machine: from the [plugin directory](../../setup/03-plugin-install.md#find-the-plugin-directory),
   run `installer.py unregister` with the venv's Python (typed on its own it is `command not found`),
   then uninstall the plugin:

   Linux, macOS:

   ```bash
   ~/.local/share/ai-connect/venv/bin/python installer.py unregister
   claude plugin uninstall ai-connect@ai-connect
   ```

   ```powershell
   # Windows
   & "$env:USERPROFILE\AppData\Local\ai-connect\venv\Scripts\python.exe" installer.py unregister
   claude plugin uninstall ai-connect@ai-connect
   ```
