# The safety line

!!! abstract "The line"
    **Helm adds a check before equipment changes. It never stands in for what keeps people and equipment safe when Helm is wrong,
    slow or gone.**

Helm is software on an ordinary computer. It can be down, cut off, misconfigured or asked for the wrong thing. So whatever has to work
then lives outside it, at a house and at a work site alike.

## What Helm never replaces

| | Who keeps it | What Helm does beside it |
|---|---|---|
| **Safety systems**: emergency shutdowns, trips, relief, gas and fire detection | The site's own safety instrumented system, controllers and devices | Nothing. It doesn't write to them, bypass them, reset them or count as one of their layers |
| **The controller's own limits and permissives** | The controller | Its [limits and interlocks](policies.md) come on top. A command that passes them can still be refused at the equipment, and that refusal stands |
| **Locks and tags on equipment being worked on** | The person doing the work, with a lock on the isolating device | A [hold](commands.md#holds) stops commands sent through Helm, and nothing else. It isn't an isolation, also when it is [for work](commands.md#holds-for-work-on-equipment) and covers the equipment's parts and what feeds it: anything else can still start them. The [checks before a start](commands.md#starting-equipment-again) are what people say they saw, not something Helm measured |
| **Permits to work and management of change** | The site's own process | Helm's approval is for one command. It doesn't approve a new setpoint range, a changed alarm or a piece of equipment used in a new way |
| **The person at the equipment** | The local panel, switch or handwheel | Nothing yet stops Helm from acting after somebody has switched the same thing by hand ([relay#57](https://github.com/areed145/relay/issues/57)) |

## What never gets a route

- **A safety function.** No adapter, route or policy may reach a shutdown, trip, relief or detection device, not even to
  test or reset it.
- **Fast or continuous control.** Helm carries one-off changes that a person could have made by hand. A loop that has to act within
  seconds, or that fails if a message is late, belongs in a controller.
- **Anything that is dangerous if it runs twice, late or not at all,** unless the equipment itself makes that safe. Helm
  hands a command over at most once and never retries it, but it can't promise that it arrived.

## Where writes go at a work site

- **Data goes up and out of the plant network. Only Helm's writes come back,** through the DMZ, to an endpoint that the site has
  approved for this. No adapter connects straight to a controller, and no other piece writes.
- **The endpoint lists what may be written.** The list at the endpoint is the site's, so a mistake in Helm's config
  can't reach past it.
- **Reading and writing are separate accounts.** Relay's bridges only read.

## Before Helm writes at a work site

All of these, each agreed with whoever answers for the site's equipment:

1. The site's management of change covers Helm, its adapter and the list of what may be written.
2. Everyone signs in ([how](../how-to/sign-in.md)), and approver roles come from the sign-in and count only at
   their own site ([relay#342](https://github.com/areed145/relay/issues/342)).
3. The site's own trips and limits have been tested with Helm switched off, and with Helm asking for the wrong thing.
4. Every policy names its approvers and its limits, and has run against the `log` adapter first.
5. Somebody can stop Helm's writes from the site's side without Helm's help.

Helm doesn't check this list, and nothing in the code can tell a safety device from any other target. The line holds because the people who
write a site's adapters, routes and policies keep it. No adapter for a work site exists yet
([relay#25](https://github.com/areed145/relay/issues/25)).

## At a house

The same line, with fewer words: smoke and gas alarms, breakers, the furnace's and water heater's own cutoffs and a door's inside handle work
without Helm, and Helm isn't connected to them.
