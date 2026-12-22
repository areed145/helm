# Set up a site

A node can start with nothing about any site in its config file but its adapters, and be given each site over the API.
A setup holds what the site adds, in the same shape as the [config file](../reference/configuration.md), and it works
from the moment it is sent: no restart. To onboard a site to every piece of Ops OS at once, use Relay's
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
- **A policy isn't limited to its site by itself.** `match: {action: "pump.*"}` fits a pump anywhere. Name the `target`s,
  or add the `site_reachable` interlock with the site's name.
- **Roles add up.** A person has the roles the file gives them and those of every setup, so a role two sites share means
  the same people at both.
- **A waiting command** keeps the approvals it was asked with. Its limits and interlocks are checked against the new
  policies before it runs, and it is blocked if none allows it anymore.
- **Adapters stay in the file.** They hold the addresses and secrets of equipment. The devices needn't: with `site`, a
  [Home Assistant adapter](home-assistant.md#2-add-the-adapter) reads each one's entity from Lattice.

If a later change to the config file takes a name that a stored setup uses, the file wins. Helm starts without that
setup, and `/healthz` says `"ok": false` and why.
