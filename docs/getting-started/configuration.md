# Configuration

One YAML file per node (`-c` or `$HELM_CONFIG`), then `HELM_*` environment variables. `examples/helm.local.yaml` is a
complete example on a laptop; `examples/helm.lake.yaml` is the lake house.

```yaml
site: lake
store: "postgresql://helm@db/helm"      # or sqlite:///path
relay: {enabled: true, kinds: [kinds/]}
http: {port: 8102, token: "..."}

roles: {adam: [owners], bea: [owners]}  # until the shared sign-in supplies roles
sweep: 30s                               # how often unapproved commands are expired
state:                                   # state events for the state interlock, read durably from Relay
  subjects: ["ha.lake.state.changed"]
  deliver: all                           # first start reads every event Relay still holds; "new" starts empty

adapters:                                # name -> adapter; see Adapters
  lake-ha: {type: homeassistant, url: "http://homeassistant.local:8123", token: "${LAKE_HA_TOKEN}", entities: {...}}
routes:                                  # first match picks the adapter
  - {match: {action: "light.*"}, adapter: lake-ha}
policies:                                # first match decides; see Policies
  - {name: lights, match: {action: "light.*"}}
```

`${NAME}` in an adapter's `token` reads the environment, so secrets stay out of the file.

| Variable | Sets |
|---|---|
| `HELM_CONFIG` | The config file |
| `HELM_SITE`, `HELM_STORE`, `HELM_PORT` | `site`, `store`, `http.port` |
| `HELM_TOKEN` | `http.token`, the bearer token for the API |
| `HELM_NATS_URL` | `nats.servers`, and turns `relay.enabled` on |
| `HELM_NATS_USER`, `HELM_NATS_PASSWORD`, `HELM_NATS_CREDS` | NATS credentials |
