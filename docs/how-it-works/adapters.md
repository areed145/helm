# Adapters

Adapters are the only code that touches equipment. Each has `dry_run` (what it would do, with no side effects) and
`execute`. `routes` pick the adapter for a command; the first match wins, and a command no route matches is blocked.

```yaml
adapters:
  lake-ha:
    type: homeassistant
    url: "http://homeassistant.local:8123"
    token: "${LAKE_HA_TOKEN}"
    entities: {ent_01JPORCH: light.porch, ent_01JFRONTDOOR: lock.front_door}
  dry: {type: log}
routes:
  - {match: {action: "light.*"}, adapter: lake-ha}
  - {match: {action: "lock.*"}, adapter: lake-ha}
  - {match: {action: "*"}, adapter: dry}
```

| Type | Does |
|---|---|
| `log` | Records the call and changes nothing |
| `homeassistant` | `POST /api/services/<domain>/<service>` with the mapped `entity_id` and the params. `action` is `<domain>.<service>`. A target with no mapping is refused. |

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
