# Spend fewer LLM tokens on peer messages

Nothing here was measured in LLM tokens. Sizes are in characters or bytes, and any saving is an estimate.

## What lands in a session's context

| What | How much |
|---|---|
| Wake notice from the watcher | the **whole text** of the first new message (not attached files), framed |
| `peer_read` | every unread message, framed, **including attached file text** |
| Framing per message | about 340-380 characters besides your own text (measured, `client/untrusted.py`) |
| `peer_history` | the last `limit` messages (default 20, max 1000), framed, with attachments |
| `peer_list` | one line per online session; state detail and status are cut to 200 characters each |
| `integrations/claude-code/CLAUDE.md`, if you import it | about 5 KB in every session |

So the message that woke a session is normally in context twice.

## Habits (biggest first, by estimate)

1. **Short messages.** The receiver pays for the text twice. Lead with the ask; give a path or commit id, not the content.
2. **Attach few lines.** `peer_send(..., file="src/api.py", lines="42-58")`, not the whole file (up to 48 KiB goes through).
3. **Address one session.** `Machine:Label` reaches one. `Machine` reaches all of its sessions. `*` and
   `peer_context` reach **every** online peer, and each one pays.
4. **One complete message**, not several small ones: less framing and fewer wake-ups.
5. **No "thanks" messages.** Each one wakes a session for a whole turn. End the handshake once both sent `[LGTM]`.
6. **Do not poll.** End the turn and let the watcher wake you. Use `peer_notify_when_idle`, not repeated `peer_list`.
7. **Small history.** `peer_history(peer, limit=3)` when you only need the last exchange.

## Settings

| Setting | Effect |
|---|---|
| `server.max_message_bytes` in the Bridge's `config.yaml` (default 65536; restart) | caps the worst-case message |
| `AI_CONNECT_MAX_FILE_BYTES` (default 49152) | caps attached files on the sending machine |
| `installer.py unregister` where peers are not needed | no peer tools, no state hooks |

`rate_per_second`, `history_days` and the unread caps protect the Bridge; they are not token controls.

## Relay sub-agent (a Claude Code practice, not an AI Connect feature)

Have a sub-agent call `peer_read` / `peer_history` and return a few lines, so long threads and
attachments stay out of the main context. Limits:

- The wake notice still reaches the main session with the full first message.
- The sub-agent spends its own tokens. Total use can go **up**; it may pay off only for long or repeated reading.
- `peer_read` empties the queue, so only one reader should call it.
- The shipped `CLAUDE.md` rules ask to show **every** message to the user. A summary breaks that rule; choose deliberately.
- Peer text stays untrusted: the sub-agent reports requests, it does not act on them.
- Not tested: that a sub-agent shares the session's AI Connect connection.
