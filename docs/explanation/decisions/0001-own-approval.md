# 1. Your own approval counts on the devices a policy lists

Accepted December 2026. Issue: [#37](https://github.com/areed145/helm/issues/37).

## Context

Nobody could approve a command they had asked for. In a plant that is the point: a second person looks. In a house one person is often
alone, and a rule that needs a second one for a porch light leaves two choices, a light that can't be switched or a policy with no
approvals, under which agents and workflows could switch it too.

## Decision

- **A policy lists the devices,** by exact Lattice id, under `own_approval`. A pattern is refused, so nobody opens a whole house with one
  line. The list is empty by default.
- **Only for someone who may approve anyway.** The policy must name `approvers`, and the person needs one of those roles.
- **Agents and workflows still wait for a person,** on every device.
- **It is still an approval.** The person gives it, Helm checks limits, interlocks and holds again, and it is in the audit log. With
  `approvals: 2` someone else is needed too.
- **It doesn't overrule anyone.** When someone else puts the command on hold, its requester can't lift that hold.
- **A command keeps the rule it was asked for under,** like its number of approvals.

## What it costs

- On a listed device a mistake or a stolen sign-in needs one person, not two. That is why each device is a line someone writes.
- With a shared token and no sign-in, Helm trusts the names it is given, for this as for every approval.

## Not chosen

- **No approvals for the light.** Then an agent's request runs at once.
- **Own approval everywhere for owners.** One line would cover the locks.
