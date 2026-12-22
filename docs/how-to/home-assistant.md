# Connect Home Assistant

Send Helm's commands to a house's Home Assistant. Start with lights, and keep locks behind an approval.

## 1. Make a token

In Home Assistant, open your profile and create a long-lived access token. Keep it in the environment of the machine
that runs Helm, not in the config file:

```bash
export LAKE_HA_TOKEN=...
```

## 2. Add the adapter

Name the house with `site`, and tell Helm where Lattice is. Helm then reads each target's entity from Lattice, where its
`ha_entity` identifier is `<site>/<entity id>`, such as `lake/light.porch`. A device added to Lattice can be commanded
with no change here, wherever a policy allows it.

```yaml
adapters:
  lake-ha:
    type: homeassistant
    url: "http://homeassistant.local:8123"
    token: "${LAKE_HA_TOKEN}"
    site: lake
    # entities: {lt-01jporch: light.porch}     # a target named here isn't looked up
  dry: {type: log}
lattice: {url: "http://lattice:8095", namespace: home, token: "${LATTICE_TOKEN}"}
```

A target is refused when Lattice doesn't know it, has no entity for it at this house or more than one, or doesn't answer.
So is an id that was merged into another: ask for the one it is now, which the reason names. Leave `site` out to allow
only what `entities` maps.

!!! warning "What `site` opens up"
    Without it, the map limits what Helm can reach. With it, a policy such as `light.*` covers every light Lattice has at
    the house, and whoever may write to Lattice decides which entity a target is. Put an approval on what matters by its
    action, such as `lock.*`: a policy that names a `target` doesn't follow it when Lattice merges it into another id.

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
helm -c helm.yaml preview lt-01jporch light.turn_on       # the policy, any reasons, and what would be sent
helm -c helm.yaml serve
```

The preview shows the exact Home Assistant call without making it. Request a lock and it waits in
`pending` until someone in `owners` other than the requester approves it. See [Policies](../explanation/policies.md)
for limits, interlocks and rate limits.
