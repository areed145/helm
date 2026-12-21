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
    interlocks: [{type: window, start: "06:00", end: "23:30"}]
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

An interlock type is a plug-in under `helm.interlocks`; see [Write an interlock](../how-to/write-an-interlock.md).
Planned: an interlock that reads current equipment state from Relay (the door is open, the pump is running).

## Rate limits

`max_per_hour` counts commands with the same target and action that ran in the last hour.

## Dry runs

`POST /commands/preview` (or `helm preview`, or the MCP `preview` tool) reports the policy, the approvals needed,
every reason it would be blocked, and the adapter's own dry run: exactly what it would send. Nothing changes; the
preview is recorded in the audit log.
