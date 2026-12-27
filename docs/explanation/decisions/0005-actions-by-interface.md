# 5. Actions by interface

Accepted December 2026. Issue: [areed145/relay#81](https://github.com/areed145/relay/issues/81).

## Context

A command's action was in its adapter's words, so whoever asked had to know which system a thing is on. A form, a playbook or an agent
needed one case for a light, another for a plug, and more for each new adapter. Lattice now says which interfaces a thing has and names
their verbs. It doesn't say what a verb takes, when it may be used or how to see that it worked.

## Decision

- **A catalog in the node's file** gives each interface its actions: values, preconditions, the effect to look for and the adapter's
  action that carries it out. It is configuration, so Helm still knows no lock from a light.
- **Rules fit a catalog action by both its names.** Else adding a catalog would open a way around every policy written for the adapter's
  words.
- **Not knowing is no.** A thing whose interfaces can't be read, or a precondition whose signal can't, is refused.
- **A command keeps both names,** and is looked up again just before it runs. A yes was given for one call on one thing, so when either
  has changed, someone has to ask again.
- **The rate is one for both names,** or a limit of six an hour would be twelve.

## What it costs

- Every preview, request and run asks Lattice what the thing is, and Relay for each signal it needs. While Lattice is away, no catalog
  action runs. The adapter's own words still work.
- An interface can't have the name of an adapter's domain, such as `light`: one name would mean two things. Helm refuses those it knows of,
  and an adapter that doesn't declare its domains can still lose an action to a catalog that takes its name.
- Verbs are named twice, in the ontology and in the catalog. A verb that only Lattice has can't be asked for.

## Not chosen

- **Putting values and calls in Lattice's ontology.** What may be done to equipment, and when, is Helm's.
- **A `{domain}.turn_on` pattern for the call.** It is shorter, but no policy could be checked against an action that isn't written down.
- **Rewriting the action to its call and forgetting the first.** The audit log would not say what was asked for.
