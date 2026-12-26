# 3. A site's rules are its own

Accepted December 2026. Issue: [areed145/relay#342](https://github.com/areed145/relay/issues/342).

## Context

A site's setup adds policies, routes and roles to a node. They applied at every site. With two fields on one node, a compressor start at the
second went by the first's policy, and someone with a role only at the first approved it. Control room authority is per area of
responsibility: holding a role at one field gives none at the next.

## Decision

- **What a setup adds is for targets at its site.** Helm asks Lattice where the target is, when the command is asked for and again before
  it runs.
- **A role from a setup counts at its site.** It is kept as `owner@hewie`. The same form gives a role at one site in the config file and from
  a sign-in's groups, so there is one way to say it.
- **Not knowing refuses.** If a site's rule could have decided and Helm can't tell where the target is, no later rule decides instead.
- **The config file's rules and roles stay for every site,** unless they name one.

## What it costs

- A node with a setup for another site needs `lattice`, and Lattice has to answer for a command there.
- Someone who should approve at two sites needs the role in both setups, or in the file.

## Not chosen

- **`site_reachable` in every policy.** It blocks a command, and doesn't pass it to the policy that should decide.
- **Naming every target.** It doesn't scale to hundreds of wells.
- **A Helm for each site.** Some have no machine for one, and the same mix-up would come back at the hub.
