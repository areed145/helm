# Connect Home Assistant

Send Helm's commands to a house's Home Assistant. Start with lights, and keep locks behind an approval.

## 1. Make a token

In Home Assistant, open your profile and create a long-lived access token. Keep it in the environment of the machine
that runs Helm, not in the config file:

```bash
export LAKE_HA_TOKEN=...
```

## 2. Add the adapter

Map each Lattice id Helm will act on to its Home Assistant entity. A target with no mapping is refused.

```yaml
adapters:
  lake-ha:
    type: homeassistant
    url: "http://homeassistant.local:8123"
    token: "${LAKE_HA_TOKEN}"
    entities: {ent_01JPORCH: light.porch, ent_01JFRONTDOOR: lock.front_door}
  dry: {type: log}
```

An action is `<domain>.<service>`, such as `light.turn_on` or `lock.unlock`, and becomes
`POST /api/services/<domain>/<service>` with the mapped `entity_id` and the command's params. Params with
an `entity_id`, `device_id`, `area_id`, `floor_id` or `label_id` are refused, since they would change what it acts on.

Some services take other things to act on in params of their own, such as `camera.play_stream`'s `media_player`, and a
script does whatever its variables tell it. Helm doesn't know those ([#27](https://github.com/areed145/helm/issues/27)),
so put an approval on them, or leave them without a policy.

## 3. Route actions to it

The first route that matches picks the adapter. Send everything else to the `log` adapter while you try it out:

```yaml
routes:
  - {match: {action: "light.*"}, adapter: lake-ha}
  - {match: {action: "lock.*"}, adapter: lake-ha}
  - {match: {action: "*"}, adapter: dry}
```

## 4. Write the policies

A command no policy matches is blocked, so name what may run. Locks wait for an owner:

```yaml
roles: {adam: [owners], bea: [owners]}
policies:
  - name: locks
    match: {action: "lock.*"}
    approvals: 1
    approvers: [owners]
    expires: 15m
  - name: lights
    match: {action: "light.*"}
```

## 5. Preview, then run

```bash
helm -c helm.yaml preview ent_01JPORCH light.turn_on       # the policy, any reasons, and what would be sent
helm -c helm.yaml serve
```

The preview shows the exact Home Assistant call without making it. Request a lock and it waits in
`pending` until someone in `owners` other than the requester approves it. See [Policies](../explanation/policies.md)
for limits, interlocks and rate limits.
