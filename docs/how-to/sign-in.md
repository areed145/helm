# Know who is calling

Out of the box Helm takes the name in a request as given. That is fine on a laptop, and not for approvals that matter:
the two-person rule is only as good as the names. Do the first step for agents and services, and the second for people.
Both are optional, and a Helm with neither works as before.

## Give each agent and service its own token

```yaml
http:
  token: "${HELM_TOKEN}"
  callers:
    - {name: "agent:seer", token: "${SEER_HELM_TOKEN}"}
```

Make a token with `openssl rand -hex 32`, put it in the environment of both sides, and restart Helm. Requests with it are
recorded as `agent:seer`'s whatever their body says, and it can never approve or reject.

```bash
curl -H "Authorization: Bearer $SEER_HELM_TOKEN" http://localhost:8102/api/me
# {"name":"agent:seer","kind":"agent","roles":[],"may":["request"]}
```

## Let people sign in

People sign in to Conn, and Conn passes their sign-in on to Helm. Helm checks it against the provider itself, so it
trusts the provider and not Conn.

```yaml
sign_in:
  issuer: https://id.example.net          # Pocket ID's address
  audience: ["<client id of Conn>"]
  roles: {house: [owners]}                # members of the group "house" may approve what "owners" may
```

1. In Pocket ID, make a group for the people who may approve and add them to it.
2. Create the OIDC client for Conn, as Conn's docs describe, and copy its client id into `audience`.
3. Restart Helm.

From then on:

- a person's roles come from their groups. The `roles` section of the file no longer applies to them;
- the shared token may only read, because a request with it can't say who is asking. Anything that requests commands with
  it needs a token of its own first;
- a sign-in is good until it expires, an hour with Pocket ID, even if the person is removed from a group meanwhile.

If the provider can't be reached, sign-ins keep working with the keys Helm already has. A Helm that starts while it is down
answers `503` to people until it is back; callers with their own tokens are not affected.
