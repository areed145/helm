# Adapters

Adapters are the only code that touches equipment. Each has `dry_run` (what it would do, with no side effects) and
`execute`. `routes` pick the adapter for a command; the first match wins, and a command no route matches is blocked.

```yaml
adapters:
  lake-ha:
    type: homeassistant
    url: "http://homeassistant.local:8123"
    token: "${LAKE_HA_TOKEN}"
    entities: {lt-porchlight: light.porch, lt-frontlock: lock.front_door}
  dry: {type: log}
routes:
  - {match: {action: "light.*"}, adapter: lake-ha}
  - {match: {action: "lock.*"}, adapter: lake-ha}
  - {match: {action: "*"}, adapter: dry}
```

| Type | Does |
|---|---|
| `log` | Records the call and changes nothing |
| `homeassistant` | `POST /api/services/<domain>/<service>` with the mapped `entity_id` and the params. `action` is `<domain>.<service>`. A target with no mapping is refused, and so is a service from another domain than the entity's own (`lock.unlock` on a `light.*`); `homeassistant.*` services work on any entity. |

## Entity mapping

Commands target Lattice ids; an adapter needs the equipment's own name. `entities` says how to get there, either by
hand or by asking Lattice:

```yaml
entities: {lt-porchlight: light.porch, lt-frontlock: lock.front_door}
entities: {lattice: "http://lattice:8095", namespace: home, scheme: ha_entity, token_env: LATTICE_TOKEN, ttl: 600}
```

With Lattice, Helm reads `GET /api/ns/<namespace>/entities/<id>` and takes the `<scheme>` identifier from the
entity's records (or, with `source: <name>` in place of `scheme`, the keys of its records from that source). It's the
other direction of the lookup Relay's bridges make. Exactly one name must come back: an id Lattice doesn't know, or
one whose records name two different entities, is refused rather than guessed, at preview and request time, so it
never reaches an approver. Answers are cached for `ttl` seconds; when Lattice is down, an earlier answer is used, and
with none the command is refused.

## Writing one

A class taking `(name, **options)` with `async dry_run(cmd)` and `async execute(cmd)`, registered under the
`helm.adapters` entry point. Raise `AdapterError` from `dry_run` when the command can't be carried out; Helm then
blocks it before anyone approves.

```toml
[project.entry-points."helm.adapters"]
opcua = "helm_opcua:OpcUaAdapter"
```

At work, plant networks send data up and out through a DMZ, never down into the control layer. A work adapter writes
through the DMZ to an approved endpoint, with its own approval on top of Helm's.
