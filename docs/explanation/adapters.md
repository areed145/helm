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
| `homeassistant` | `POST /api/services/<domain>/<service>` with the mapped `entity_id` and the params. `action` is `<domain>.<service>`. With `site`, a target's entity is read from [Lattice](../how-to/home-assistant.md#2-add-the-adapter); `entities` maps it by hand. A target with neither is refused, and so are params that would change it (`entity_id`, `area_id` and the like). It knows what lights, switches, fans, sirens, humidifiers, locks, covers and valves should show after being turned on or off, locked, unlocked, opened or closed, and that a thermostat should show the temperature it was given. |

## Writing one

An adapter type is a plug-in under the `helm.adapters` entry-point group. See [Write an adapter](../how-to/write-an-adapter.md).

At work, plant networks send data up and out through a DMZ, never down into the control layer. A work adapter writes
through the DMZ to an approved endpoint, with its own approval on top of Helm's. [The safety line](safety.md) says what has to be true first.
