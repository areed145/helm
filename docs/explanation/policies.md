# Policies

Policies are an ordered list. The **first** whose `match` fits a command decides; a command no policy matches is
blocked. Patterns are shell-style (`*`, `?`) on `action` and `target`. An action from the [catalog](catalog.md) is fitted by its own name or its call's.

```yaml
policies:
  - name: locks
    match: {action: "lock.*"}
    approvals: 1
    approvers: [owners]
    expires: 15m
    interlocks: [{type: window, start: "06:00", end: "23:30"}]
  - name: thermostat
    match: {action: "climate.set_temperature"}
    limits: {temperature: {min: 15, max: 26, required: true}}
    max_per_hour: 6
  - name: lights
    match: {action: "light.*"}
    limits: {brightness_pct: {}}
```

Policies that a site [adds over the API](../how-to/set-up-a-site.md) come after the file's, in the order the sites first came.
So they can allow what was refused so far, and never loosen a policy that is already there.

## Who may approve

`approvals` is how many people must say yes, and `approvers` lists the roles they may come from; without it, any
second person will do. Two rules hold:

- **Only a person approves or rejects.** An actor named `agent:<name>` or `service:<name>` is refused. A low-risk
  command that should run without a person gets a policy with no approvals instead. No policy can turn this off.
- **The requester doesn't approve their own command,** except on the targets a policy lists under `own_approval`.

`own_approval` is for a place where one person is often alone, such as a house. It lists Lattice ids one by one, never a
pattern, and needs `approvals` and `approvers`. On those targets, a person with one of the `approvers` roles may approve what they
asked for themselves:

```yaml
- name: lights
  match: {action: "light.*"}
  approvals: 1
  approvers: [owners]
  own_approval: [ent_01JPORCH]
```

The approval is still given, checked and recorded like any other. With `approvals: 2`, someone else is needed too. What an agent or a
workflow asks for still waits for a person. A command keeps the rule it was asked for under.

Any person can put a command, an entity or a site [on hold](commands.md#holds), whatever the policy says. Lifting the hold
takes someone who may approve. Your own approval doesn't reach that far: when someone else puts your command on hold, you
can't lift that hold, and someone else who may approve has to.

## One site

`match: {site: hewie}` fits targets that Lattice has at hewie. What a [site's setup](../how-to/set-up-a-site.md) adds always has its own
site there, so one site's rule never decides for another. If Helm can't tell where a target is, the first rule that would fit it at some
site stops the command: a later one could be looser. A role can be for one site too, as `owner@hewie`
([decision 3](decisions/0003-a-sites-rules-are-its-own.md)).

## Limits

`limits` names the params a command may have. **A command with any other param is refused**, and a policy without `limits` allows
none. Per param: `min`, `max`, `allowed` (a list of values) and `required`. `{}` allows any value. A non-number against `min` or `max`
fails.

A param nobody named is refused because Helm can't tell what it does. `target_temp_high` would get around a limit on
`temperature`, and some services take more things to act on in a param of their own
([decision 2](decisions/0002-only-listed-params.md)).

## Interlocks

Conditions that must hold when a command is requested and again just before it runs. Built in:

| Type | Holds when |
|---|---|
| `window` | Local time is between `start` and `end` (`HH:MM`; wraps past midnight) |
| `lockout` | Never: refuses every matching command with its `reason`, for maintenance or an unattended site |
| `site_reachable` | Relay's hub is hearing from the site the target is at |

An interlock type is a plug-in under `helm.interlocks`; see [Write an interlock](../how-to/write-an-interlock.md).

A command to a cut-off site at best times out, and at worst reports success for something that never happened. So
`site_reachable` finds the target's site by walking up from it in Lattice (the `lattice` section of the
[configuration](../reference/configuration.md)), or takes it from the policy (`{type: site_reachable, site: hewie}`),
and asks Relay whether that site is being heard. Not knowing blocks too: a site never heard from, a target whose site
can't be found, or Relay or Lattice not answering. Helm's own site needs no link, so it always passes.

Planned: an interlock that reads current equipment state from Relay (the door is open, the pump is running).

## Confirming

How Helm sees that a command [took effect](commands.md#did-it-take-effect). By default it looks for what the adapter expects,
for 30 seconds.

```yaml
policies:
  - name: locks
    match: {action: "lock.lock"}
    confirm: {within: 1m}                                  # what the adapter expects, given longer
  - name: pump
    match: {action: "switch.turn_on", target: "lt-01jpump"}
    confirm: {component: power, value: "on", within: 2m}   # a better witness: another component of the same entity
  - name: scenes
    match: {action: "scene.*"}
    confirm: false                                         # nothing to look for
  - name: chokes
    match: {action: "choke.set"}
    limits: {percent: {min: 0, max: 100, required: true}}
    confirm: {component: position, param: percent, tolerance: 1}   # what was asked for, give or take 1
```

`component` is one of the target's components in Relay's last values. Put `on` and `off` in quotes: YAML reads them bare as
true and false.

A choke asked for 40 % reads 39.8. `tolerance` says how far from what is looked for a number may be, in the reading's own unit, and
applies to what the adapter expects too. Without it the value has to be exact. `param` takes what to look for from the command, in place of a
fixed `value`; that param has to be `required` under `limits`. When the reading was near enough before the command, a small change
proves nothing, so the command is confirmed only at the end of `within`, with `it was already so`.

## A second person

A policy is what stands between a request and the equipment, so the quickest way around it is to change it. A site can list the
policies that one person can't loosen, in the node's file or in [its setup](../how-to/set-up-a-site.md):

```yaml
second_person:
  policies: [shut-in, "gas-*"]   # by name, with wildcards
  role: supervisor               # who agrees (default: whoever may change a setup)
```

Nothing is listed unless a site says so. Then `PUT` or `DELETE /api/setups/{site}` answers `202` with what waits when it would:

- loosen a listed policy: fewer approvals, other approvers, wider limits, an interlock gone or changed, less of a `restart`, other commands, and so on
- leave a listed policy out, or put another before it that could decide instead
- give somebody a role that approves under a listed policy, or that agrees here
- take a policy off the list, name another `role`, or call a real site an exercise
- say that the site is somewhere else in Lattice (`namespace`, `place` or `hierarchy`), so that its equipment goes by other rules

Until somebody else agrees, the old setup holds whole. What only makes a policy stricter is done at once. Two *people* have to want it, so when a
service sends the setup, two people agree. `GET /waiting-changes` lists what waits. Without a yes it lapses after 24 hours. When the setup
was changed meanwhile, it has to be asked again. What was agreed is for good, and the audit log has who asked, who agreed and why.

Name a `role` that people hold: with sign-in, no person may change a setup, so without one nobody could agree. Without sign-in it takes a
person's own token with `may: [decide, setup]`. The list in the node's file counts at every real site, its `role` comes before a
site's, and its own policies are changed only there. No other site can take the place of one that has such a list. Whoever can edit that file or the database isn't stopped.
This never replaces a site's own management of change.

## Starting it again

`restart` is for policies that start or energize equipment. It says what [starting it again](commands.md#starting-equipment-again) takes,
after anything but an ordinary stop:

```yaml
- name: compressors
  match: {action: compressor.start}
  approvers: [control-room, foreman]
  restart:
    checks:                              # what everyone has to have checked; these two are the default
      clear: Everybody is clear of it
      cause: Why it stopped is known and dealt with
    ordinary_after: [compressor.stop]    # soon after one of these, it is an ordinary start
    running: [running, starting]         # what its last value on Relay is while it runs
    fed_by: [powered_by]                 # relations in Lattice from a thing to what feeds it
```

Nothing of it holds for a policy without `restart`. `restart: {}` takes the default checks, and takes every start for one that starts it again.

- **Match only what starts.** A stop under the same policy would take two people as well, so give it a policy of its own.
- **`ordinary_after`** lists actions with wildcards, as in `match`. Helm has to [see such a stop work](#confirming), so with `confirm: false`
  on the stop every start takes two people. The value on Relay before the stop
  has to have been one of those in `running`: one that says `tripped`, or none at all, and the stop doesn't count. It counts for `ordinary_within` (`1h`). In that time Helm doesn't notice when somebody starts it
  by hand and it trips, so leave `ordinary_after` out where that can happen.
- **`fed_by`** reads from the thing to its feeder: a well is `powered_by` its pad. It counts for what is in the
  thing and what the thing is part of too, Helm follows it on to what feeds the feeder, and starting what a feeder is part of counts as
  starting the feeder. Starting only a part of a feeder doesn't, so name what is started. A relation that the ontology doesn't have stops
  every such start while somebody works. It covers only what Lattice says, and a thing with a hand valve that closes it off is better left out.
- `approvals` above 1 still holds, and `expires` and the limits hold as ever.

## Rate limits

`max_per_hour` counts commands with the same target and action that ran in the last hour. It goes by when each one
started, not by when it was asked for.

## Dry runs

`POST /commands/preview` (or `helm preview`, or the MCP `preview` tool) reports the policy, the approvals needed,
every reason it would be blocked, and the adapter's own dry run: exactly what it would send. Nothing changes; the
preview is recorded in the audit log.
