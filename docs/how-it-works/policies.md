# Policies

Policies are an ordered list. The **first** whose `match` fits a command decides; a command no policy matches is
blocked. Patterns are shell-style (`*`, `?`) on `action` and `target`.

```yaml
policies:
  - name: locks
    match: {action: "lock.*"}
    approvals: 1
    approvers: [owners]
    expires: 15m
    interlocks:
      - {type: window, start: "06:00", end: "23:30"}
      - {type: state, entity: binary_sensor.front_door, is: "off", why: "the front door is open"}
  - name: thermostat
    match: {action: "climate.set_temperature"}
    limits: {temperature: {min: 15, max: 26, required: true}}
    max_per_hour: 6
  - name: lights
    match: {action: "light.*"}
```

## Limits

Per parameter: `min`, `max`, `allowed` (a list of values) and `required`. A non-number against `min` or `max` fails.

## Interlocks

Conditions that must hold when a command is requested and again just before it runs. Built in:

| Type | Holds when |
|---|---|
| `window` | Local time is between `start` and `end` (`HH:MM`; wraps past midnight) |
| `lockout` | Never: refuses every matching command with its `reason`, for maintenance or an unattended site |
| `state` | An entity's current state, as Relay last reported it, meets every condition given |

An interlock type is a plug-in under `helm.interlocks`: a class with `async check(cmd, at) -> str | None`. A plug-in
whose constructor takes a `states` argument is given Helm's state store, the same one the `state` interlock reads.

### The state interlock

Helm reads state events from the Relay subjects in `state.subjects` (see
[Configuration](../getting-started/configuration.md)) and keeps the newest state of each entity, under the Lattice
ids on the envelope and under the equipment's own name. `GET /api/states` shows what it has.

```yaml
interlocks:
  - {type: state, entity: binary_sensor.front_door, is: "off", why: "the front door is open"}
  - {type: state, attribute: level, above: 20, max_age: 10m}     # the command's own target
  - {type: state, entity: lt-pump3, not: ["on", "starting"]}
```

| Option | Means |
|---|---|
| `entity` | A Lattice id or the equipment's own name; `$target` (the default) is the command's target |
| `is`, `not` | The state must be (one of), or must not be (one of), these values |
| `above`, `below` | The state must be a number above or below these |
| `attribute` | Check this attribute instead of the state |
| `max_age` | Refuse a state reported longer ago than this (`10m`, `1d`) |
| `why` | The reason given when it doesn't hold, instead of the generated one |

It fails safe: a state Helm has never seen is refused, and so is `unavailable` or `unknown` unless `is` names it.
Like every interlock it is checked at request and again just before the adapter runs, so a door opened while an
unlock waited for approval still stops it.

## Rate limits

`max_per_hour` counts commands with the same target and action that ran in the last hour.

## Dry runs

`POST /commands/preview` (or `helm preview`, or the MCP `preview` tool) reports the policy, the approvals needed,
every reason it would be blocked, and the adapter's own dry run: exactly what it would send. Nothing changes; the
preview is recorded in the audit log.
