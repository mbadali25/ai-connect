# 6. Verify

[Back to the index](README.md)

## On each machine

From the [plugin directory](03-plugin-install.md#find-the-plugin-directory):

```bash
claude plugin list             # ai-connect@ai-connect is installed and enabled
claude mcp list                # ai-connect shows as connected
bin/ai-connect status          # Windows: bin\ai-connect.cmd status
```

For a new user, `claude mcp list` may show `Not checked (folder not trusted; run claude here)` for
`ai-connect` instead of connected. "here" is the folder the command ran in. Do not work in the
plugin directory, which is Claude Code's cache: go to your own project folder, run `claude` there,
accept the trust prompt, exit and run `claude mcp list` in that folder. **Untested:** accepting the
prompt and checking again was not tried.

A good `status` shows:

- your peer name;
- a token shown only as `****` and its last four characters;
- a `wss://` Bridge address that is `reachable`;
- `the certificate matches the pin`.

### Exit codes of `status`

Read the text, not only the exit code: `0` does not mean the machine is set up correctly.

| Code | Meaning |
|---|---|
| `0` | None of the checks under `1` failed. |
| `1` | The config is missing or cannot be read, the Bridge is not answering, the transport is `NOT USABLE`, or the certificate pin is not met (a `MISMATCH`, or the check could not be made). |
| `2` | Wrong command line: usage text and no report. |

`status` can exit `0` while the report says:

- `peer name: (not set)`;
- `token: NOT SET`;
- `bridge: client.bridge_url is not set` (also shown for an address with no port), so nothing was tried;
- on the Bridge machine, `Bridge certificate: UNUSABLE` or `EXPIRED`;
- a plain `ws://` transport.

With `--offline` the Bridge is not contacted, so only the config and the transport settings can make
it exit `1`.

If the `bin/ai-connect` launcher finds no Python 3.11 or newer, it exits `127`.

## In Claude Code

Open a new session and type:

> Check the AI Connect status and list the peers.

`peer_status` should show a connection, and `peer_list` the other sessions, named like
`laptop:my-project`.

## Send a test message

On machine A:

> Send "hello from A" to `<the name of B from peer_list>`.

Machine B's idle session should wake by itself and read the message. Claude Code may label the
wake-up "Stop hook blocking error" or "SessionStart". That is normal.

If B does not wake, ask it "did anyone write to me?". If the message is there, the connection works
and only the watcher has a problem: see [Troubleshooting](08-troubleshooting.md).

## Optional: end-to-end script

```bash
bash deploy/deploy.sh test --bridge 100.x.y.z --name laptop      # Windows: deploy\deploy.ps1 test ...
```

It needs the Python environment that `deploy` makes, so it may not run on a machine set up with
`install`. **Untested.** On a pinned machine it checks the `wss://` port (10000 by default), otherwise
the unencrypted port 9999, which a Bridge set up with 0.3.1 or later does not serve. It leaves one
test message in the history. Run it with no session open under that name.
