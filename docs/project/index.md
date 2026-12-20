# Project status and next steps

Helm is phase 5 of the [operating system build plan](https://claude.ai/artifact/LqL3gajSVf3hPoSThjQ4cm): commands as
requests with approval, interlocks, limits, a dry run and an audit log, carried over Relay. Home first (lights, locks,
HVAC through Home Assistant), then approval-gated write-back at work. This page is the handover.

## Where things stand

| Piece | State |
|---|---|
| Commands, states, approvals with roles, reject, cancel, expiry | Built, tested |
| Policies: first match, refuse by default, limits, `window` and `lockout` interlocks, rate limits | Built, tested |
| Dry runs (preview) | Built, tested |
| Adapters: `log`, `homeassistant` | Built; Home Assistant tested against a fake server |
| Hash-chained audit log and `verify` | Built, tested |
| Outbox to Relay as `control.<site>.command.*` | Built, tested over a real NATS |
| HTTP API, MCP server (no approve tool), CLI, console | Built; console is a read-only first cut |
| Running at the houses | Not started |

## Decisions already made

- **Guiding sentence:** Helm owns changing the world safely; nothing about deciding to change it.
- **Write-back is Helm's.** Relay's bridges translate and never write to equipment.
- **Refuse by default**, check twice (at request and before running), never retry on its own.
- **Agents preview and request; people approve.** The requester never approves their own command.
- **Separate repo, contracts not imports.** Helm imports only `relay`. Targets are Lattice ids.

## Next steps

1. **Home first:** a `homeassistant` adapter for the lake house with a few lights, then a lock behind an approval.
   Map entities by hand in config for now.
2. **Entity mapping from Lattice:** look up the Home Assistant entity for a Lattice id instead of a fixed map, the
   way Relay's bridges resolve ids.
3. **A state interlock** that reads current equipment state from Relay (the door is open, the pump is running).
4. **Requests over Relay:** serve `control.command.request` with Relay's request/reply, so a Dispatch step can ask
   without HTTP.
5. **Approvals in Conn and from Dispatch:** an approval as a Dispatch task for the right role, and buttons in Conn.
6. **Sign-in:** roles from Authentik at home and Microsoft at work instead of `roles:` in config.
7. **Work adapters:** OPC UA write through a DMZ broker, with the plant's own approval on top.

## Open questions

- Should approvals come from Dispatch (an approval task per pending command) or stay in Helm with Conn as the
  screen? The design leans to Helm owning the decision record and Dispatch owning the reminder.
- Two-person rule at work: is `approvals: 2` with an `approvers` role enough, or does it need "different team"?
