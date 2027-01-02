# Configuration

One YAML file per node (`-c` or `$HELM_CONFIG`), then `HELM_*` environment variables. `examples/helm.local.yaml` is a
complete example, and `examples/helm.home.yaml` one with a catalog. Policies, routes and roles can also come over the API, a site at a time, without a restart: see
[Set up a site](../how-to/set-up-a-site.md).

```yaml
site: lake
store: "postgresql://helm@db/helm"      # or sqlite:///path
relay: {enabled: true}                  # Helm's own kinds ship with it; `kinds: [dir/]` adds others to check against
http:
  port: 8102
  token: "${HELM_TOKEN}"                 # the shared token; it says nothing about who is calling
  console: true                          # serve the terminal console at /; when false, / is the web page
  console_sign_in: true                  # a browser gives the token once to open it; HELM_CONSOLE_SIGN_IN
  consoles: 8                            # how many can be open at once, about 80 MB each
  callers:                               # services and agents, each with its own token
    - {name: "agent:seer", token: "${SEER_HELM_TOKEN}"}
    - {name: "service:conn", token: "${CONN_HELM_TOKEN}", may: []}   # reads only
    - {name: "service:practice", token: "${PRACTICE_TOKEN}", may: [setup], exercises: [pad7]}   # only for that exercise

roles: {adam: [owners], bea: [owners]}  # for people who don't come through sign_in; owners@hewie is owners at hewie only
sign_in:                                 # optional: people sign in, see below
  issuer: https://id.example.net
  audience: ["<client id of Conn>"]
  roles: {house: [owners]}
sweep: 30s                               # how often unapproved commands are expired

adapters:                                # name -> adapter; see Adapters
  lake-ha: {type: homeassistant, url: "http://homeassistant.local:8123", token: "${LAKE_HA_TOKEN}", site: lake}
routes:                                  # first match picks the adapter
  - {match: {action: "light.*"}, adapter: lake-ha}
policies:                                # first match decides; see Policies
  - {name: lights, match: {action: "light.*"}}
second_person: {policies: [locks], role: owners}   # the policies it takes two people to loosen; see Policies. Nothing, when left out
lattice:                                 # asked which site a target is at, by the site_reachable interlock, and by a
                                         # homeassistant adapter with a site, which entity a target is.
                                         # Rules and roles for one site need it too, so a node with a site's setup does
  url: "http://lattice:8095"
  namespace: home                        # the node's own project; a site's setup can name another
  scheme: ha_site                        # the identifier that names a site entity with Relay's site name (default: site)
  hierarchy: location                    # leads up to the site, and says what is part of equipment on hold for work (default: the ontology's only one).
                                         # For the node's own project: a site in another says its own in its setup
  token: "${LATTICE_TOKEN}"
catalog:                                 # the actions of each Lattice interface; needs lattice. See The catalog
  lockable: {actions: {lock: {confirm: {signal: locked, value: locked}, calls: [{action: lock.lock}]}}}
```

## Who is calling

[Know who is calling](../how-to/sign-in.md) sets these up.

`http.callers` gives a service or an agent its own token:

| Key | Sets |
|---|---|
| `name` | Who it is, and by its prefix what: `agent:seer`, `service:conn`, or a person's plain name |
| `token` | Its token. A caller whose variable is unset can't get in, and Helm's log says so |
| `may` | `request` (preview, request, cancel its own) and `decide` (approve, reject, call and lift holds). Default: a person has both, anyone else `request`. Everyone may read. `setup` ([changing what a site adds](../how-to/set-up-a-site.md)) is never given unless named. `decide` for an agent or a service, and `setup` for an agent, are configuration errors |

`sign_in` accepts tokens that an OpenID Connect provider issued to a person:

| Key | Sets |
|---|---|
| `issuer` | The provider, whose published keys check every token |
| `audience` | The client ids whose tokens to accept |
| `name_claim` | The claim with the person's name (`preferred_username`). A token without it isn't a person's and is refused |
| `roles_claim` | The claim with their groups (`groups`) |
| `roles` | Group to the roles it gives. A group not listed is a role of the same name |
| `timeout` | Seconds to wait for the provider's keys (5) |

## Secrets

`${NAME}` in `http.token` reads the environment, and Helm won't start if it isn't set. `${NAME}` in a caller's, an adapter's or `lattice`'s `token` reads the environment, so secrets stay out of the file. So does it in `nats.password` and `nats.token`, where an unset variable is an error too. A variable has to be the whole value: with anything around it, or with a default, Helm won't start.

| Variable | Sets |
|---|---|
| `HELM_CONFIG` | The config file. Helm doesn't start when it isn't there; leave it empty to run without one |
| `HELM_SITE`, `HELM_STORE`, `HELM_PORT` | `site`, `store`, `http.port` |
| `HELM_TOKEN` | `http.token`, the shared bearer token for the API |
| `OPS_OS_LINKS` | Where a person opens each piece's console, for the `0` key: `conn=:8110,relay=:8096`. The same value for every piece |
| `HELM_CONSOLE_SIGN_IN` | `http.console_sign_in`: `false` lets anyone who can reach Helm open the [console](console.md#in-the-browser), which only shows things |
| `HELM_URL` | The Helm that `helm` with no command opens |
| `HELM_NATS_URL` | `nats.servers`, and turns `relay.enabled` on |
| `HELM_NATS_USER`, `HELM_NATS_PASSWORD`, `HELM_NATS_CREDS` | NATS credentials |

An empty `HELM_TOKEN` is the same as an unset one: it never turns off the token the file asks for. To run without a token, leave `http.token` out of the file.
