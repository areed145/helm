# Events on Relay

Each audit step is also written to the outbox in the same transaction and published as
`control.<site>.command.<event>`. Every event carries the target as its entity and the command's correlation id.

| Kind | When |
|---|---|
| `control.command.requested` | Someone asked |
| `control.command.blocked` | Policy, a limit, an interlock or the rate limit refused it |
| `control.command.approved` | One approval was added |
| `control.command.rejected`, `.cancelled`, `.expired` | It ended without running |
| `control.command.started` | Handed to its adapter |
| `control.command.succeeded`, `.failed` | What the adapter reported |

Schemas are in `examples/kinds/control.yaml`; register them at the hub.
