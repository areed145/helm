# Plan

## Goal

Helm owns changing the world safely: approvals, interlocks, limits and a record of every command. It owns nothing
about deciding to change it. A person, a Dispatch step or Seer asks; Helm checks, waits for approval, runs the
command through an adapter and records it.

**Done when** a light and a lock at the lake house change through Helm, the lock only after an approval
([phase 5](https://github.com/areed145/relay/milestone/5) of the Ops OS roadmap). Write-back at work comes after the
[shared foundations](https://github.com/areed145/relay/milestone/8) and a written safety line.

## Decisions already made

- **Guiding sentence:** Helm owns changing the world safely; nothing about deciding to change it. See
  [Principle and scope](../explanation/scope.md).
- **Write-back is Helm's.** Relay's bridges translate and never write to equipment.
- **Refuse by default**, check twice (at request and before running), never retry on its own.
- **Agents preview and request; people approve.** The requester doesn't approve their own command, except on
  the targets a policy lists (areed145/helm#37).
- **Insert-only, hash-chained audit log,** with every step also published on Relay as `control.<site>.command.*`.
- **Separate repo, contracts not imports.** Helm imports only `relay`. Targets are Lattice ids.
