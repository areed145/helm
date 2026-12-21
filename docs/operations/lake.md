# Running at the lake house

The lake NUC already runs the Relay hub (NATS and Relay, with the `lake-ha` bridge publishing every Home Assistant
state change as `ha.lake.state.changed`). Helm runs beside it, calls the lake's Home Assistant for lights and the
front door lock, and reads the bridge's state events for its interlocks.

```mermaid
flowchart LR
  A[Agent, Conn or curl] -->|request| H[Helm :8102]
  P[Adam] -->|approve| H
  H -->|"POST /api/services/..."| HA[Home Assistant]
  HA --> B[Relay lake-ha bridge]
  B -->|ha.lake.state.changed| N[NATS hub]
  N -->|state for interlocks| H
  H -->|control.lake.command.*| N
```

`examples/helm.lake.yaml` is the config:

| Command | Policy |
|---|---|
| `light.*` on the office, living room, kitchen and bedroom lights | Runs at once; `brightness_pct` 0 to 100; at most 60 an hour per light |
| `lock.lock` on the front door | Runs at once, only while `binary_sensor.front_door` is `off` (shut) |
| `lock.unlock` on the front door | Waits for one approval from `owners`; the requester can't approve; expires after 15 minutes |
| Anything else | Refused: no route, no policy |

## 1. Relay: carry `control`

The hub's registry is strict, so Helm's events need their kinds registered, and a stream to land in. In the Relay
repo's `deploy/`:

1. Copy Helm's `examples/kinds/control.yaml` into Relay's `examples/kinds/` (the directory the hub mounts).
2. Add `control: {max_age: 365d}` to `topology.domains` in `relay.hub.yaml` and `relay.leaf.yaml`.
3. Restart Relay and run `relay streams --apply` at the hub.

## 2. Map the entities

The adapter's `entities` map turns the Lattice ids that commands target into Home Assistant entity ids. Look each one
up in Lattice and replace the placeholders:

```bash
lattice lookup ha_entity=light.office          # -> lt-...
```

Later, once the lake's Home Assistant records in Lattice carry an `ha_entity` identifier, swap the map for the Lattice
lookup shown in the file, and new lights need no config change. See [Adapters](../how-it-works/adapters.md).

## 3. Start Helm

```bash
cd deploy
cp helm.env.example helm.env     # HELM_NATS_PASSWORD is the hub's LAKE_NATS_PASSWORD; add HELM_TOKEN, LAKE_HA_TOKEN
docker compose -f docker-compose.lake.yml --env-file helm.env up -d
```

Or under systemd with `deploy/helm.service`. Then check it:

```bash
export H=http://lake-nuc:8102 AUTH="Authorization: Bearer $HELM_TOKEN"
curl -s -H "$AUTH" $H/api/info          # connected: true, audit ok, state.entities climbing as Home Assistant reports
curl -s -H "$AUTH" "$H/api/states?entity=binary_sensor.front_door"
```

The first time Helm starts it reads every `ha.lake.state.changed` event the hub still holds (30 days), so the front
door's state is known from the start. A sensor that hasn't reported in that time has no state, and the lock
interlock refuses until the door has opened and shut once. That is the safe side to fail on.

## 4. A light

```bash
OFFICE=lt-...   # from step 2
curl -s -H "$AUTH" -H 'content-type: application/json' $H/commands/preview \
     -d "{\"target\": \"$OFFICE\", \"action\": \"light.turn_on\", \"params\": {\"brightness_pct\": 40}}"
curl -s -H "$AUTH" -H 'content-type: application/json' $H/commands \
     -d "{\"target\": \"$OFFICE\", \"action\": \"light.turn_on\", \"params\": {\"brightness_pct\": 40}, \"requested_by\": \"adam\"}"
```

The preview shows exactly what would be posted to Home Assistant. The request runs at once and comes back
`succeeded`; the light comes on, and `control.lake.command.succeeded` shows in Relay's console.

## 5. The lock behind an approval

```bash
FRONT=lt-...
curl -s -H "$AUTH" -H 'content-type: application/json' $H/commands \
     -d "{\"target\": \"$FRONT\", \"action\": \"lock.unlock\", \"requested_by\": \"seer\", \"reason\": \"cleaner at 10\"}"
# -> state: pending, approvals_needed: 1
curl -s -H "$AUTH" -H 'content-type: application/json' $H/commands/<id>/approve -d '{"by": "adam"}'
# -> state: succeeded, and the door unlocks
```

Then lock it with the door open: the request comes back `blocked` with "the front door is open, or its state is
unknown". Shut the door, ask again, and it locks.

Until Conn has approve buttons, approvals are this `curl` (or any HTTP client on the tailnet). `helm verify` checks
the audit chain at any time.
