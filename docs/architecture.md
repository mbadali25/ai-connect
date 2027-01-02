# Architecture

AI Connect lets Claude Code sessions on different machines send each other messages through one
self-hosted server, the **Bridge**. Trust model: [SECURITY.md](../SECURITY.md).

```mermaid
flowchart LR
    subgraph A["Machine A"]
        CA[Claude Code session] <-->|MCP stdio| MA[client/server.py]
        WA[watcher hook]
    end
    subgraph B["Machine B"]
        CB[Claude Code session] <-->|MCP stdio| MB[client/server.py]
        WB[watcher hook]
    end
    BR[Bridge<br/>server/]
    DB[(messages.db)]
    MA <-->|WebSocket over VPN| BR
    MB <-->|WebSocket over VPN| BR
    WA -->|watch| BR
    WB -->|watch| BR
    BR <--> DB
    O[observer / user tools] <--> BR
```

## Components

Paths are under `plugin/ai-connect/`.

| Component | Files | Role |
|---|---|---|
| Bridge | `server/` | Authenticates, routes, stores and limits messages. Run by `server/main.py` as a service (systemd or a scheduled task) |
| Session client | `client/server.py`, `mcp_app.py`, `tools.py`, `bridge_client.py` | One MCP server per session: the `peer_*` tools, reconnect, file sharing |
| HTTP/SSE client | `client/http_server.py` | One shared peer for MCP clients that connect by URL (`mcp.port`, 9998) |
| Watcher | `hooks/`, `integrations/claude-code/aiconnect_watch.py` | Wakes an idle session when a message arrives |
| State hooks | `state_hooks.py` | Hooks written into Claude Code settings that report busy, idle and waiting |
| Observer / user tools | `observer_client/` | A person reads all traffic, or writes as `User:<name>` |
| CLI and install | `ai_connect_cli.py`, `bin/`, `installer.py`, `install.*`, `deploy/`, `vpn/` | Enrolment, join codes, certificates, services, firewall, Tailscale |
| Shared | `config_loader.py`, `peer_name.py`, `join_codes.py`, `bridge_tls.py` | Configuration, naming, enrolment, TLS |

## Listeners

| Port | Protocol | Note |
|---|---|---|
| `server.port` (9999) | `ws://` | Deprecated, on unless `server.tls.required: true` (written into a new Bridge config since 0.3.1) |
| `server.tls.port` (10000, `port + 1`) | `wss://` | Self-signed certificate, pinned by clients |

The Bridge checks every 10 seconds that each listening socket is still open, and reopens one that was
closed under it (Windows, python/cpython#93821) without dropping established connections.

`GET /join` on either listener redeems a join code. Everything else needs `Authorization: Bearer`.

## Names

A machine is enrolled once, under a name. Each session registers as `<name>:<label>`, the label coming
from the Claude Code session name or the project folder; a clash adds the process id. A message to
`<name>:<label>` reaches that session, to `<name>` every session of the machine, and to `*` every peer
online now.

## Message flow

```mermaid
sequenceDiagram
    participant S as Sender session
    participant B as Bridge
    participant W as Recipient watcher
    participant R as Recipient session
    R->>B: register (token at handshake)
    W->>B: watch own name
    S->>B: message {to, content, context}
    B->>B: set sender from the connection, check limits, store
    B->>R: message
    B->>W: message
    W->>R: exit 2 wakes the session with a framed notice
    R->>R: peer_read shows it as untrusted data
```

- **Recipient offline:** a direct message waits, up to 500 messages or 8 MiB, and is sent on the next
  register. Past that the sender gets `recipient_queue_full`, except that each sender (all names of
  one token) may still queue 20 messages of its own, so one sender cannot shut the others out. A
  broadcast is not queued.
- **Idle notice:** `peer_notify_when_idle` asks the Bridge to send one message when a peer reports
  idle or waiting.
- **Observers** receive a copy of every stored message.

## State

On the Bridge, in `~/.config/ai-connect/`: `config.yaml` (`server:`, `auth:`), `messages.db`,
`messages-transport.db` (per credential which transport it was seen on: names and times, no tokens),
`invites.json`, `tls/`. On each client: `config.yaml` (`client:`). Online peers, watchers and idle
subscriptions are in memory and are rebuilt when clients reconnect. `auth:` is reloaded every 2
seconds; `server:` changes need a restart. Every setting is shown in
[`config.yaml.example`](../plugin/ai-connect/config.yaml.example).

## Defaults and limits

64 KiB per message, 10 messages per second per connection, 10,000 stored messages per sender name and
100,000 over all names of one token, 1,024 open connections (256 per peer token), 14 days of history,
48 KiB per shared file. The Bridge refuses to listen on `0.0.0.0`, `::` or a public address unless
`server.allow_public_listen: true`.

## Decisions

- [ADR 0010: supervised restart](adr/0010-supervised-restart.md)
- [ADR 0011: native packages](adr/0011-native-packages-for-ai-connect.md) (draft)
