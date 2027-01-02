# Documentation

Start with the [project README](../README.md).

## Guides

- [Setup](setup/README.md): prerequisites, VPN, plugin, Bridge host, adding machines, verification and
  troubleshooting.
- [macOS (client)](setup/10-macos.md): install, join, verify, switch marketplaces, rollback.
- [Tokens](tokens/README.md): creating tokens and adding them to other machines.
- [External Peer Onboarding](tokens/external-peer-onboarding.md): letting sessions that are not
  yours join: network lockdown, one secret per person, hand-off, revoke.
- [Bridge host-move runbook](runbooks/ai-connect-bridge-host-move.md): the repeatable procedure
  (and `deploy/bridge-move.*` scripts) for moving the Bridge to a different host — backup,
  cutover, verify, decommission, rollback.
- [Earlier bridge migration runbook](runbooks/ai-connect-bridge-migration.md): the one prior,
  host-specific plan (`<old-host>` → `<new-host>`) the runbook above generalizes from; not
  executed as written, partly stale (see its note).

## Design and security

- [Architecture](architecture.md)
- [Security and trust model](../SECURITY.md)
- [Architecture decision records](adr/)
  - [0010: supervised restart](adr/0010-supervised-restart.md)
  - [0011: native packages](adr/0011-native-packages-for-ai-connect.md)
  - [0012: `wss://` by default](adr/0012-wss-by-default.md)

## Project

- [Contributing](../CONTRIBUTING.md)
- [Changelog](../CHANGELOG.md) and the [plugin changelog](../plugin/ai-connect/CHANGELOG.md)
- [Open work](../TODO.md)

## Plugin reference

- [Plugin README](../plugin/ai-connect/README.md) ([German](../plugin/ai-connect/README_DE.md))
- [Deploy runbook](../plugin/ai-connect/deploy/README.md) and
  [onboarding](../plugin/ai-connect/deploy/ONBOARDING.md)
- [VPN tooling](../plugin/ai-connect/vpn/README.md)
- [Claude Code integration](../plugin/ai-connect/integrations/claude-code/README.md)
