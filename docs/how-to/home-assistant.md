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

A target is refused when Lattice doesn't know it, doesn't answer, or can't name one entity for it at this house that is no
other Lattice id's too, there or in `entities`. So is an id that was merged into another: ask for the one it is now, which the reason names. The
entity is on the command as `acts_on`, for whoever approves it, and in the audit log. If it has changed by the time the
command runs, the command fails without acting, and has to be asked for again.

Leave `site` out to allow only what `entities` maps.

!!! warning "What `site` opens up"
    Without it, the map limits what Helm can reach. With it, a policy such as `light.*` covers every light Lattice has at
    the house, and whoever may write to Lattice decides which entity a target is.

    A policy that names a `target` doesn't follow it to a new id, which Lattice may give it when it is merged, or renamed
    in Home Assistant. The next policy that fits its action then decides. So if one switch runs a pump and needs an
    approval, put the approval on all of `switch.*`, or leave `site` out and map the switches that don't need one.

With two houses on one Helm, give each its own adapter, and routes that name its `target`s: a route goes by target and
action only, and an adapter refuses another house's devices.

An action is `<domain>.<service>`, such as `light.turn_on` or `lock.unlock`, and becomes
`POST /api/services/<domain>/<service>` with the mapped `entity_id` and the command's params. Params with
an `entity_id`, `device_id`, `area_id`, `floor_id` or `label_id` are refused, since they would change what it acts on.

Some services take other things to act on in params of their own, such as `camera.play_stream`'s `media_player`, and a
script does whatever its variables tell it. Helm doesn't know those, so a command may only have the params its policy names
under `limits`. Before you name one there, check what it does.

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
    limits: {brightness_pct: {min: 1, max: 100}}     # and no other param
```

A thermostat needs a temperature, so its policy names the params that set one:

```yaml
routes:
  - {match: {action: "climate.set_temperature"}, adapter: lake-ha}
policies:
  - name: thermostat
    match: {action: "climate.set_temperature"}
    approvals: 1
    approvers: [owners]
    limits:                                          # in the unit your Home Assistant uses
      temperature: {min: 60, max: 82}                # while it heats or cools
      target_temp_low: {min: 60, max: 82}            # while it does both, it holds two
      target_temp_high: {min: 60, max: 82}
    confirm: {within: 5m}                            # a thermostat read through its maker's cloud takes minutes to show it
```

`GET /actions` then says which of them it takes in the mode it is in, and within what. While it has no temperature set, as an ecobee that is
off, it takes none, and Helm says so. Helm reads the thermostat when a command is asked for and again right before it is sent, and refuses one
that no longer fits its mode, that isn't in its steps or that would change its mode too.

## 5. Preview, then run

```bash
helm -c helm.yaml preview lt-01jporch light.turn_on       # the policy, any reasons, and what would be sent
helm -c helm.yaml serve
```

The preview shows the exact Home Assistant call without making it. Request a lock and it waits in
`pending` until someone in `owners` other than the requester approves it. See [Policies](../explanation/policies.md)
for limits, interlocks and rate limits.
