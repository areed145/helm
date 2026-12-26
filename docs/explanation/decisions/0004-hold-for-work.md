# 4. A hold for work on equipment

Accepted December 2026. Issue: [areed145/relay#345](https://github.com/areed145/relay/issues/345).

## Context

A hold on an entity stopped commands to that one id, and anyone who may approve could lift it. A mechanic who held a compressor could
have its suction valve opened, and the hold lifted, without hearing of either. In lockout, whoever put the lock on takes it off, and
anyone else needs a set procedure
([OSHA 1910.147(e)(3)](https://www.osha.gov/laws-regs/regulations/standardnumber/1910/1910.147)).

## Decision

- **It is a hold that says what it is for**, `for_work`, and not a new thing beside holds. Everything that shows or checks a hold does so
  for this one.
- **It covers what is part of the equipment in Lattice**, asked each time a command is checked.
- **Not knowing counts as held**, for every target, as with a hold on a site.
- **Whoever placed it lifts it**, whatever their roles. They are the one who knows that they are clear.
- **Someone else says that they override it.** It takes the role an ordinary hold takes, `override` in the request, and a
  reason. It has its own event, `control.hold.overridden`, so a rule can tell the person without reading every lift.

## What it costs

- While Lattice is away, one hold for work stops every command on the node.
- Helm publishes that someone was overridden, and doesn't check that they heard it. Telling people is Dispatch's.

## Not chosen

- **Making every hold on an entity cover its parts.** Holds in use would stop more than the person who placed them meant.
- **No override.** Someone who went home would leave the equipment held for good, and people would learn to go around Helm.
- **Calling it a lock.** A software hold isolates nothing, and a name that says otherwise invites someone to trust it.
