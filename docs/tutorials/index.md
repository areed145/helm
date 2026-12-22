# Getting started

## Install

```bash
pip install "helm-control[all] @ git+https://github.com/areed145/helm"
```

## Try it in memory

```bash
helm demo
```

A light turns on at once, a lock waits for an owner's approval, and a thermostat setting over its limit is blocked.
The audit chain is checked at the end.

## Run a node

The example config routes every action to the `log` adapter, so nothing changes while you try policies out:

```bash
helm -c examples/helm.local.yaml preview ent_01JFRONTDOOR lock.unlock
helm -c examples/helm.local.yaml serve       # terminal console on http://localhost:8102
```

```bash
curl -X POST localhost:8102/commands -H 'content-type: application/json' \
     -d '{"target": "ent_01JFRONTDOOR", "action": "lock.unlock", "requested_by": "bea", "reason": "plumber"}'
curl -X POST localhost:8102/commands/<id>/approve -H 'content-type: application/json' -d '{"by": "adam"}'
```

## Point it at Home Assistant

Add a `homeassistant` adapter with a long-lived token and its `site`, so it finds each device in Lattice, and route actions
to it. See [Connect Home Assistant](../how-to/home-assistant.md). Start with lights, keep locks behind an approval.

## Join Relay

Register `src/helm/kinds/control.yaml` at the hub, add `control` to Relay's `topology.domains`, and set
`relay.enabled: true` (or `HELM_NATS_URL`). Every command's steps then appear as `control.<site>.command.*`.
