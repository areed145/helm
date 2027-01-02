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
| `succeeded`, `failed` | What the adapter reported. For whether it worked, see [below](#did-it-take-effect). Helm never retries on its own. |

`reasons` says why a command was blocked, rejected or failed.

If Helm stops while an adapter is carrying out a command, nobody has written down how it ended, though the equipment may have acted. The
next Helm fails such a command within about two minutes of its start, with a reason that says the outcome isn't known, and doesn't run it again.
Look at the equipment before you ask again. A command that another Helm on the same database is still carrying out is left alone. If a
Helm was only held up, and does finish, the command ends with what it writes down then.

## Did it take effect?

`succeeded` means the adapter's system took the order. A lock can take it and jam. So Helm then watches the target's last
value on Relay for what the command should have caused, and settles its `confirmation`:

| `confirmation.state` | Meaning |
|---|---|
| `waiting` | Watching, for up to the policy's `confirm.within` (30 seconds) |
| `confirmed` | The world shows it |
| `unconfirmed` | It didn't in time. `why` says what was seen instead, such as `lock.front is jammed, not locked` |

Helm never sends an unconfirmed command again. It publishes `control.command.unconfirmed`, which a
[Dispatch trigger](https://areed145.github.io/dispatch/) can turn into a case, so that a person looks.

Proof is a value that came to be so after the command, by the time its source gave it: a report that a slow link brings late doesn't
count, nor does an old state that is only read again. A value that was there before doesn't confirm it at once, because it may
be about to change. If it was as asked all along, nothing newer comes in time and Relay calls it good, the command is
confirmed with `it was already so`.

A thermostat's last value is its mode, such as `cool`, and its temperature is one of the attributes said with it. Then `expected` has
`attributes`, and proof is a report from after the command that has them as asked. If they were so already, Helm waits for the deadline
before it says `it was already so`, since the same setting may only have been said again.

A Helm that restarts picks up what it was watching. If it comes back after the deadline and the value has changed since, it says it couldn't
look in time. While Relay doesn't answer, it goes on looking for 5 minutes past the deadline, or past its first look if that came later.

The clocks of Helm and the site may differ by 5 seconds. When they differ by more and the adapter says so, as the Home Assistant one does
from the time in its answer (behind a proxy, that is often the proxy's clock),
Helm reckons with it: the difference is in the log and in the confirmation, as `clock_s`. When nobody said so, a value from the future shows
it. The same goes for a witness from another system, whose clock isn't the adapter's. Then no time from there proves anything, so the command ends `unconfirmed` and `why` names the clock.

Relay has to know the target by its Lattice id, so its bridge needs `entities`
([how](https://areed145.github.io/relay/how-to/home-deployment/)). Without that, every command ends `unconfirmed`.

`expected` says what Helm will look for, also in a preview. It comes from the adapter, or from the policy's
[`confirm`](policies.md#confirming). It is empty when neither knows, as for a scene, and `confirmation` is then empty too. So
it is when Helm runs without Relay.

## Approvals

A policy's `approvals` sets how many distinct people must approve, and `approvers` which roles they need (empty means
anyone). The requester can't approve their own command, except on a target the
policy lists under [`own_approval`](policies.md#who-may-approve), and nobody approves twice. When the last approval arrives,
Helm checks limits and interlocks **again** (time has passed) and runs the command, or blocks it. A reject, a cancel or the
end of its window during those checks still stops it, and it is handed to its adapter at most once.

**A rejection needs its reason.** The command's `reasons`, the audit log and the event on Relay all say who rejected it
and why. Only someone who could approve the command can reject it, because a no takes the decision from whoever has it. Its owner can
cancel it, and anyone else can put it [on hold](#holds).

Agents get no approve tool over MCP, and Helm refuses an agent's or a service's approval over HTTP too: approving is
for people. With [sign-in](../how-to/sign-in.md), "the requester" and "distinct people" rest on who signed in, not on a
name in the request, and hold even if a person's name changes in between.

## Starting equipment again

An ordinary start is somebody starting what somebody stopped. After a trip, a shutdown, a power cut or work on it, people may be at the
equipment and nobody may know why it stopped. Where a policy has a [`restart`](policies.md#starting-it-again), such a start takes more:

| | An ordinary start | Starting it again |
|---|---|---|
| Who says yes | What the policy's `approvals` says | At least one person who isn't the one who asked. Two when an agent or a service asked. `own_approval` doesn't count |
| What has to be so | The policy's limits and interlocks | Those, and the checks, by default that everybody is clear and that the cause is known |
| Who says so | Nobody | Whoever asks, if a person, and everyone who approves, each for themselves (`checked`) |
| The reason | Optional | Needed: why it stopped and what was done about it |

**It is ordinary only when Helm knows it is:** the last thing Helm did to it, within the last hour, was to stop it, Helm
[saw that it ran before and stopped](#did-it-take-effect), nobody had a hold on it or worked in it since, and no case asks for it. A stop of what stood still already,
as after a trip, doesn't count, and neither does one that Helm can't confirm. A command's `restart` says why it isn't one. Both people's checks are in the audit log. Helm can't look whether
somebody is at the equipment, so it asks people who can.

While anybody has a hold for work on the equipment, on something in it or on something it feeds, it isn't started at all.

## Holds

A **hold** stops commands without deciding them. Stopping is cheap and going on takes agreement, so the two ends differ:

| | Who | Reason |
|---|---|---|
| Call a hold | Any person | Optional |
| Lift it | Someone who may approve what it stops | Needed |

Agents and services can do neither. A hold is on one of these:

- **One waiting command.** It stays `pending`, can't be approved, and can still be rejected or cancelled. Its approval
  window keeps running, so it expires on time. The hold ends when the command does. Whoever could approve the command can
  lift it, so not whoever asked for it.
- **An entity.** Commands that wait can't be approved, and new ones are `blocked`, also those that need no approval. It
  covers that one thing, not what is inside or below it, unless it is [for work](#holds-for-work-on-equipment). When Lattice
  merges the thing into another, the hold is on that one. While Lattice doesn't answer, a hold on any thing stops every command.
- **Everything.** Only from the command line, with [`helm hold-all`](../reference/cli.md), for after Helm was put back from a backup.
  Its `site` is `*`, and it is lifted by someone who may approve at every site, or by whoever placed it if they may approve
  somewhere.
- **A site.** The same, for everything at the site. Helm finds a target's site in
  [Lattice](../reference/configuration.md). When it can't tell, a hold on any site stops the command.

A hold on an entity or a site is lifted by someone with an `approvers` role in a policy that covers it. If those policies
name no role, any person can. After a merge that is the policies for any of its ids. While Lattice doesn't answer it is the
roles of every policy there. Each person's hold is their own: with two on the same thing, both have to be lifted.

Lifting runs nothing. A command that waited still needs its approvals, and a blocked one has to be asked for again. A
command already handed to its adapter can't be held. One that is caught while Helm makes its last checks is blocked, also
when the new hold is on another site or another thing, because there is no time left to ask Lattice where the target is and what
it was merged with.

### Holds for work on equipment

Someone who opens a compressor needs it, and everything on it, to stay as it is until they say they are clear. For that, place
a hold on it with `for_work`:

| | A hold on an entity | The same, for work |
|---|---|---|
| Stops commands to | That entity | That entity and everything that is part of it in Lattice |
| Lifted by | Someone who may approve | Whoever placed it, with or without a role |
| Someone else | The same as anyone who may approve | Someone who may approve, with `override`. `control.hold.overridden` names whose it was. When no policy for the equipment names a role, it takes one from any policy at its site |

- **What is part of it** is read from [Lattice](../reference/configuration.md) each time, up the hierarchy in
  `lattice.hierarchy`. **Check that this hierarchy has your equipment's parts in it**, because a part that isn't under the
  equipment there isn't held. What it is itself part of still runs, unless its policy has a `restart`. What stands beside it does too.
- **Not knowing counts as held.** When Lattice doesn't answer, doesn't know a target, or isn't set up, a hold for work stops
  every command. Placing one works then too. While Lattice answers, equipment it doesn't know is refused, so a
  misspelled id is noticed.
- **An override is for when that person can't lift it.** First make sure that nobody is at the equipment, and that they
  know before they come back. Helm publishes the event and pages nobody itself.

Where a policy at the site has a [`restart`](policies.md#starting-it-again), the hold does more:

- **It stops the start of what the equipment is part of,** and of what feeds it along the relations in `fed_by`. Opening or stopping
  those is still possible, since that is how they are made safe.
- **Lifting somebody else's takes two others.** The first `override` is kept on the hold as `override_asked`, and the hold stays on.
  Another person's, within 24 hours, lifts it. `control.hold.override_asked` and `control.hold.overridden` both name whose hold it was, so
  that they can be told at once.

!!! danger "It is not a lock"
    A hold stops commands sent through Helm. A switch on the wall, a local panel or another system still starts the equipment.
    Isolate it, and lock and tag it, as you would without Helm. See [the safety line](safety.md).

## Whose it is

A command has an **owner**: the person who follows it, and the only one who can cancel it. That is whoever asked for it,
until it is reassigned. Its owner can give it to someone else, and so can a service: when a
[Dispatch handover](https://areed145.github.io/dispatch/explanation/handover/) is accepted, Dispatch reassigns the
commands in it to the next person.

`requested_by` never changes. Handing the command over doesn't change whether the requester may approve it, and nobody
who has owned it since can. Someone who already approved it can't become its owner. Each reassignment is in the audit log,
under whoever made it, with who it went from and to.

A reassignment names the next person, and Helm has no sign-in id for them. So for an owner it was reassigned to, the name
decides who can cancel it and who can't approve it. Names have to be unique among the people who sign in.

Names are compared without their capitals and extra spaces everywhere Helm asks whether two are one person, so `Dana` can't approve what
`dana` asked for, and the two don't count as two approvals.

## Measures

`GET /api/measures?days=7` counts the commands asked for in the last days, at most 90, from the commands themselves.

- `states` is how many are in each state now.
- `seen` splits those that succeeded: `confirmed`, `unconfirmed`, `waiting`, and `unknown` when nothing says what to look for. The last are
  neither good nor bad, so leave them out when you work out a share.
- `approved` is the time from asking to the last approval a command needed: a `count`, a median (`median_s`) and the longest
  (`longest_s`), in seconds. One that was approved and then blocked or failed is in it. A
  command that ran without a person isn't, nor is one that nobody approved, which shows as `expired`.
