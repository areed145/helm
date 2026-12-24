# Commands

A command is a request to change one thing: a **target** (a Lattice entity id), an **action** (such as
`light.turn_on` or `valve.set_position`), **params**, who asked (`requested_by`), why (`reason`), and optionally the
Dispatch `case_id` and a `correlation` id that ties it to the alert and case that led to it.

## States

| State | Meaning |
|---|---|
| `pending` | Allowed so far, waiting for approvals |
| `blocked` | Refused by policy, a limit, an interlock or the rate limit; never ran |
| `rejected` | A person said no, and why |
| `cancelled` | Its owner withdrew it |
| `expired` | Nobody approved it within its policy's `expires` window |
| `running` | Handed to its adapter |
| `succeeded`, `failed` | What the adapter reported. Helm never retries on its own. |

`reasons` says why a command was blocked, rejected or failed.

## Approvals

A policy's `approvals` sets how many distinct people must approve, and `approvers` which roles they need (empty means
anyone). The requester can never approve their own command, and nobody approves twice. When the last approval arrives,
Helm checks limits and interlocks **again** (time has passed) and runs the command, or blocks it. A reject, a cancel or the
end of its window during those checks still stops it, and it is handed to its adapter at most once.

**A rejection needs its reason.** The command's `reasons`, the audit log and the event on Relay all say who rejected it
and why. `approvers` isn't checked for a rejection today, so any person can make one.

Agents get no approve tool over MCP, and Helm refuses an agent's or a service's approval over HTTP too: approving is
for people. With [sign-in](../how-to/sign-in.md), "the requester" and "distinct people" rest on who signed in, not on a
name in the request, and hold even if a person's name changes in between.

## Holds

A **hold** stops commands without deciding them. Stopping is cheap and going on takes agreement, so the two ends differ:

| | Who | Reason |
|---|---|---|
| Call a hold | Any person | Optional |
| Lift it | Someone who may approve what it stops | Needed |

Agents and services can do neither. A hold is on one of three things:

- **One waiting command.** It stays `pending`, can't be approved, and can still be rejected or cancelled. Its approval
  window keeps running, so it expires on time. The hold ends when the command does. Whoever could approve the command can
  lift it, so not whoever asked for it.
- **An entity.** Commands that wait can't be approved, and new ones are `blocked`, also those that need no approval. It
  covers that Lattice id only, not what is inside or below it.
- **A site.** The same, for everything at the site. Helm finds a target's site in
  [Lattice](../reference/configuration.md). When it can't tell, a hold on any site stops the command.

A hold on an entity or a site is lifted by someone with an `approvers` role in a policy that covers it. If those policies
name no role, any person can. Each person's hold is their own: with two on the same thing, both have to be lifted.

Lifting runs nothing. A command that waited still needs its approvals, and a blocked one has to be asked for again. A
command already handed to its adapter can't be held. One that is caught while Helm makes its last checks is blocked, also
when the new hold is on another site, because there is no time left to ask where the target is.

## Whose it is

A command has an **owner**: the person who follows it, and the only one who can cancel it. That is whoever asked for it,
until it is reassigned. Its owner can give it to someone else, and so can a service: when a
[Dispatch handover](https://areed145.github.io/dispatch/explanation/handover/) is accepted, Dispatch reassigns the
commands in it to the next person.

`requested_by` never changes. The requester still can't approve the command after handing it over, and nor can anyone
who has owned it since. Someone who already approved it can't become its owner. Each reassignment is in the audit log,
under whoever made it, with who it went from and to.

A reassignment names the next person, and Helm has no sign-in id for them. So for an owner it was reassigned to, the name
decides who can cancel it and who can't approve it. Names have to be unique among the people who sign in.
