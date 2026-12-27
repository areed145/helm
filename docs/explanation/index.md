# How it works

```mermaid
flowchart LR
  A[Request<br/><small>person, agent, Dispatch step</small>] --> R{Route<br/>to an adapter}
  R --> P{First matching<br/>policy}
  P -- none --> B((Blocked))
  P --> L{Limits,<br/>interlocks, rate}
  L -- fail --> B
  L --> W{Approvals<br/>needed?}
  W -- yes --> Q[Pending] -- approved --> L2{Check again}
  W -- no --> L2
  Q -- rejected, cancelled, expired --> X((Ended))
  L2 -- fail --> B
  L2 --> E[Adapter runs] --> S((Succeeded<br/>or failed))
```

Every arrow writes an audit row and a `control.<site>.command.*` event.

- [Principle and scope](scope.md)
- [The safety line](safety.md): what Helm never replaces, and what comes before it writes at a work site.
- [Commands](commands.md): states, approvals, expiry.
- [Policies](policies.md): matching, limits, interlocks, rate limits, dry runs.
- [Adapters](adapters.md): the only code that touches equipment.
- [The catalog](catalog.md): actions by what a thing can do, whatever system it is on.
- [The audit log](audit.md): the hash chain and how to check it.
