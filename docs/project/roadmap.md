# Roadmap

Helm's work is tracked in Relay's [phase 5 milestone](https://github.com/areed145/relay/milestone/5), with the issues
labeled `helm`. The [Ops OS roadmap](https://areed145.github.io/relay/ops-os/roadmap/) has the order of every phase.

## Where things stand

| Piece | State |
|---|---|
| Commands, states, approvals with roles, reject, cancel, expiry | Built, tested |
| [Holds](../explanation/commands.md#holds) on a command, an entity or a site | Built, tested |
| [Starting equipment again](../explanation/commands.md#starting-equipment-again): a second person, checks, and holds for work that cover what feeds it ([relay#866](https://github.com/areed145/relay/issues/866)) | Built, tested; on only where a policy has a `restart` |
| Policies: first match, refuse by default, limits, `window`, `lockout` and `site_reachable` interlocks, rate limits | Built, tested |
| Dry runs (preview) | Built, tested |
| [The catalog](../explanation/catalog.md): actions by interface | Built, tested against a pretend house |
| [Confirming](../explanation/commands.md#did-it-take-effect) that a command took effect | Built, tested against a pretend house |
| Adapters: `log`, `homeassistant` | Built; Home Assistant tested against a pretend house, and on with real lights at both houses |
| Who is asking: tokens for agents and services, and people's sign-in | Built, tested; sign-in is off by default |
| Hash-chained audit log and `verify` | Built, tested |
| Outbox to Relay as `control.<site>.command.*` | Built, tested over a real NATS |
| HTTP API, MCP server (no approve tool), CLI | Built, tested |
| [Terminal console](../reference/console.md), in a shell and in the browser | Built; it only shows things |
| Running at the houses | On at the lake house since December 26, 2026, for lights at both houses and Hewie's thermostat. [Where each piece stands](https://areed145.github.io/relay/ops-os/roadmap/#where-each-piece-stands) has what is on there |

## Next steps

1. **Home first** ([relay#19](https://github.com/areed145/relay/issues/19)): the `homeassistant` adapter at the lake
   house. The kitchen lights and a light at Hewie work. What is left is a lock behind an approval.
2. **Entity mapping from Lattice** ([relay#20](https://github.com/areed145/relay/issues/20)): look up the Home
   Assistant entity for a Lattice id instead of a fixed map. Built.
3. **A state interlock** ([relay#21](https://github.com/areed145/relay/issues/21)) that reads current equipment state
   from Relay (the door is open, the pump is running).
4. **Requests over Relay** ([relay#22](https://github.com/areed145/relay/issues/22)): serve
   `control.command.request` with Relay's request/reply, so a Dispatch step can ask without HTTP.
5. **Approvals from Dispatch** ([relay#23](https://github.com/areed145/relay/issues/23)): an approval as a Dispatch task for
   the right role. The buttons in Conn are built.
6. **The correlation rule** ([relay#12](https://github.com/areed145/relay/issues/12), phase 2): copy `correlation`
   from the case to the command, or start a chain from the requested event. Built.
7. **Sign-in** ([relay#35](https://github.com/areed145/relay/issues/35), shared foundations): roles from Pocket ID at
   home and Microsoft at work instead of `roles:` in config. Built in Helm, and on at the lake with Pocket ID.
8. **[The safety line](../explanation/safety.md)** ([relay#24](https://github.com/areed145/relay/issues/24)), written, then **work adapters**
   ([relay#25](https://github.com/areed145/relay/issues/25)): OPC UA write through a DMZ broker, with the plant's own
   approval on top.
