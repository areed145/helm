# Events on Relay

Each audit step is also written to the outbox in the same transaction and published as
`control.<site>.command.<event>`. Every event carries the target as its entity and the command's
correlation id, and `data.site` says where the target is when Helm knows: the subject names only where Helm runs.

Helm follows Relay's [correlation rule](https://areed145.github.io/relay/explanation/envelope/): a command requested
from a case carries the `correlation` it was given (the case's), so the alert, the case and the command share one
chain. A command nothing caused starts its own: its `requested` event's id is the correlation of every event after it.
Each event's envelope id is fixed when it is written to the outbox, so a re-send after an outage is stored once. Its `time` is
when it happened, however late it is sent.

Each event also names its causation, the id of the message that directly caused it. `requested` names the
`causation` the requester gave (say, the Dispatch event its step acted on); a person's own request has none.
`started`, or `blocked` at run time, names the event that let the command run: its `requested` event when no approval
was needed, else the last `approved`. `succeeded` and `failed` name `started`, `confirmed` and `unconfirmed` name `succeeded`, and `blocked` at request time names
`requested`. Approvals, rejections, cancels and holds are a person's and have none. A hold on one command carries that command's correlation.

| Kind | When |
|---|---|
| `control.command.requested` | Someone asked: `requested_by`, and `own_approval`, whether their own approval counts if they have the role. One that [starts equipment again](../explanation/commands.md#starting-equipment-again) has `restart`, why it isn't an ordinary start, and how many `people` have to approve |
| `control.command.blocked` | Policy, a limit, an interlock or the rate limit refused it |
| `control.command.approved` | One approval was added |
| `control.command.rejected`, `.cancelled`, `.expired` | It ended without running |
| `control.command.reassigned` | It has another owner (`from`, `to`), as when a shift is handed over (`handover_id`) |
| `control.command.started` | Handed to its adapter |
| `control.command.succeeded`, `.failed` | What the adapter reported |
| `control.command.confirmed` | The target's last value on Relay shows it took effect: `expected`, `saw` |
| `control.command.unconfirmed` | Nothing showed that in time: `expected`, `saw`, `why`. Worth a case |
| `control.hold.placed` | A person stopped one waiting command (`command_id`), an entity (`target`) or a `site`. `by` and `reason` say who and why, and `for_work` that they work on it |
| `control.hold.lifted` | An approver ended that hold, with the `reason`, or whoever placed one for work did. Nothing runs because of it |
| `control.hold.overridden` | Someone else (`by`) ended a hold that `placed_by` had on equipment for their work. They have to be told. `asked_by` is who wanted it first, where it takes two people |
| `control.hold.override_asked` | Someone (`by`) wants to end the hold that `placed_by` has for their work, and it takes one more person. The hold is still on |
| `control.setup.changed`, `.removed` | What a [site adds](../how-to/set-up-a-site.md) to this node was changed or taken away: the `site`, who did it (`by`), and its policies, routes and people by name. `agreed_by` and `why` when it took two people |
| `control.setup_change.asked`, `.agreed`, `.turned_down`, `.withdrawn`, `.lapsed` | A setup that loosens a policy which [takes two people](../explanation/policies.md#a-second-person): its `title`, `site`, who asked (`asked_by`), `why`, and how many more people it `needs`. Agreed with `needs` 0, it was made |

Schemas are in `src/helm/kinds/control.yaml`; register them at the hub. Helm checks each event against that file, which
ships with it, before sending.

An event refused by that check is parked so the rest keep moving. `GET /api/info` counts it as `refused_events`,
`/healthz` says `"ok": false`, and Helm tries it again at the next start. A `requested` event
whose command has run, been decided or run out of time since isn't sent, because it would page someone to approve it; it
stays in the audit log.
