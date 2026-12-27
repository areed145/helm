# Set up a site

A node can start with nothing about any site in its config file but its adapters, and be given each site over the API.
A setup holds what the site adds, in the same shape as the [config file](../reference/configuration.md), and it works
from the moment it is sent: no restart, also of another Helm on the same database, such as `helm mcp`. To onboard a site
to every piece of Ops OS at once, use Relay's
[onboarding tool](https://areed145.github.io/relay/how-to/onboard-a-site/), which sends this for you.

```yaml
# hewie.yaml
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
  other approvals or is for one site. One whose route
  goes to another adapter now is blocked, and has to be asked for again.
- **Adapters stay in the file.** They hold the addresses and secrets of equipment. The devices needn't: with `site`, a
  [Home Assistant adapter](home-assistant.md#2-add-the-adapter) reads each one's entity from Lattice.

If a later change to the config file takes a name that a stored setup uses, the file wins. Helm starts without that
setup, and `/healthz` says `"ok": false` and why.
