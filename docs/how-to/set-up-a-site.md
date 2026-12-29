# Set up a site

A node can start with nothing about any site in its config file but its adapters, and be given each site over the API.
A setup holds what the site adds, in the same shape as the [config file](../reference/configuration.md), and it works
from the moment it is sent: no restart, also of another Helm on the same database, such as `helm mcp`. To onboard a site
to every piece of Ops OS at once, use Relay's
[onboarding tool](https://areed145.github.io/relay/how-to/onboard-a-site/), which sends this for you.

```yaml
# hewie.yaml
namespace: home                       # the Lattice namespace with its things; the node's when left out
policies:
  - name: hewie-pumps
    match: {action: "pump.*"}
    approvals: 1
    approvers: [owner]
    interlocks: [{type: site_reachable, site: hewie}]
routes:
  - {match: {action: "pump.*"}, adapter: hewie-ha}      # an adapter in the node's config file
roles: {adam: [owner]}
```

1. Give a caller its own token that may do this, and restart once. A setup decides who has to approve a command, so it
   is stricter than the rest of the API: no caller has it by default, an agent can't be given it, and neither the
   shared token nor an open node will do.

    ```yaml
    http:
      callers:
        - {name: "service:onboard", token: "${ONBOARD_HELM_TOKEN}", may: [setup]}
    ```

    Once there is a caller, every other request needs a token too.

2. Check it. Nothing changes, and `warnings` name a policy that no one could approve under:

    ```bash
    yq -o json hewie.yaml | curl -sX PUT "$HELM_URL/api/setups/hewie?dry_run=true" \
      -H "Authorization: Bearer $ONBOARD_HELM_TOKEN" -H "Content-Type: application/json" -d @-
    ```

3. Send it again without `dry_run`.

To change the site, send the whole setup again: it replaces the old one, so what you left out is gone.

## Several projects on one node

A project is a Lattice namespace and the sites whose things are in it. A setup's `namespace` says which project its site is part
of. One that says none, a site with no setup, and the config file itself are in the node's own project, `lattice.namespace`.

```yaml
# northfield.yaml
namespace: field
hierarchy: equipment                  # which one leads up to the site, when the namespace has several
place: "site=northfield"              # what the site itself is in Lattice; lattice.scheme and the site's name when left out
```

- **The file's rules are for the node's own project.** A command to a thing in another goes by its own site's policies and
  routes, or is refused, even when a policy in the file allows everything.
- **Helm asks which namespace has the target**, once a setup names another. A target that none has, that two have, or that Lattice
  doesn't answer for is refused. A thing of the node's own project that is at no site goes by the file's rules as before.
- **`lattice.hierarchy` is the node's own project's.** Another project with one hierarchy needs nothing. One with several, such as
  equipment and routes, has to say which leads up to the site: `hierarchy: equipment` in its setup. Without it Lattice can't say where a
  thing is, every command there is refused, and sending the setup warns about it. Sites in one project say the same.
- **`place` is checked too.** When Lattice has nothing by that name, sending the setup warns, since every command there is refused.

A role in the config file counts in every project, since it counts at every site. An adapter can be used by any real site's
routes.

### A project that isn't real

`exercise: true` in a setup says that its project is made up, for practice or for testing. Helm then refuses the setup unless

- its `namespace` is one of its own: neither the node's, nor one that a real site's setup names, and
- every adapter its routes name is marked in the node's file as one for exercises:

```yaml
adapters:
  lake-ha: {type: homeassistant, ...}
  sim: {type: log, exercise: true}      # the only kind that an exercise's routes may name
```

The people it names are made up too, so they do nothing to what is real. A command they ask for at another project's site is
`blocked`, with why, and they can't approve, reject, hold, lift or be given one there. Where Helm can't tell the site, it takes it for
a real one. Somebody is real, and may do both, when the node's file or a real site's setup gives them a role, when they signed in with the
[provider](sign-in.md), or when nothing here names them.

Give a caller that is there for exercises only the sites it is for. It can then set up those sites, as exercises, and act there,
and nowhere else. It sees only the commands and holds there. The setups it sends name only people who are callers for that exercise too:

```yaml
http:
  callers:
    - {name: "service:practice", token: "${PRACTICE_TOKEN}", may: [setup], exercises: [pad7]}
    - {name: nora, token: "${NORA_TOKEN}", exercises: [pad7]}
```

Such a caller has the HTTP API only, not MCP. A hold on anything in an exercise stops nothing outside it.

## How it fits with what is there

- **It comes last.** The first policy or route that fits a command decides. The file's come first, then each site's, in
  the order the sites first came. A setup can allow what was refused so far, and never loosen what is already there.
- **It is about its own site only.** `match: {action: "pump.*"}` in hewie's setup fits a pump at hewie and no other. Helm asks
  [Lattice](../reference/configuration.md) where the target is, so the config file needs `lattice`. When Helm can't tell, a command that
  a site's rule could decide is refused. Without `lattice` it can tell only for the node's own site, and only while Relay
  answers and neither Relay nor a setup or rule here names another site.
- **A role counts at its site.** Someone who is an `owner` in hewie's setup can approve at hewie and nowhere else. The roles in the
  config file count everywhere. To give one there for one site, write `owner@hewie`, also under
  [`sign_in.roles`](sign-in.md): `{hewie-owners: ["owner@hewie"]}`. People who sign in have the roles of their groups only,
  so with sign-in a group that isn't mapped that way counts at every site.
- **What moves is asked for again.** A command that waits is blocked when its target has moved to another site by the time it would run.
- **A waiting command** keeps the approvals it was asked with. Its limits and interlocks are checked against the new
  policies before it runs. It is blocked if none allows it anymore, or if another policy decides now that asks for
  other approvals or is for one site, or if its route goes to another adapter now.
- **Adapters stay in the file.** They hold the addresses and secrets of equipment. The devices needn't: with `site`, a
  [Home Assistant adapter](home-assistant.md#2-add-the-adapter) reads each one's entity from Lattice.

If a later change to the config file takes a name that a stored setup uses, the file wins. Helm starts without that
setup, and `/healthz` says `"ok": false` and why.
