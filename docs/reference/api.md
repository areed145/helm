# HTTP API

`helm serve` serves the API and the [consoles](console.md) on port 8102. Once a shared token, a caller or
sign-in is [configured](configuration.md#who-is-calling), every route except `/healthz`, `/`, `/web` and `/terminal/*` needs
`Authorization: Bearer <token>`.

A caller's own token or a person's sign-in says who is asking, so `requested_by` and `by` may be left out; naming
anyone else is refused. With only the shared token, or none, they are needed and taken as given.

| Route | Does |
|---|---|
| `GET /` | The [terminal console](console.md), or a redirect to `/web` when it is off or not installed |
| `GET /web` | The [web page](console.md#the-web-page) |
| `GET`, `POST /terminal/session`, `/terminal/ws` | How the console's page signs in and runs; not for other callers |
| `GET /actions?target=...&by=&case_id=` | What can be asked of one entity, from a case when there is one: the [actions its adapter offers](../explanation/adapters.md) that a policy covers, by their [catalog](../explanation/catalog.md) name when they have one, each `{action, allowed, reasons, policy, approvals_needed, own_approval, expected, params}`. `params` are the values it needs, each `{name, min, max, step, unit, allowed, now}` within what the equipment, the policy and the catalog allow. It is empty for an action that needs none. `own_approval` is whether the yes of whoever asks would count for their own command: the token's person, or `by`. Empty for something no adapter knows. When Helm can't tell which site it is at, and so which rules it goes by, the actions are listed with that as the reason, and without a policy. Not in the audit log |
| `GET /api/catalog?target=&by=` | The [catalog](../explanation/catalog.md): every action as it is configured. With `target`, only those of the interfaces it has, each `{action, label, description, allowed, reasons, policy, approvals_needed, own_approval, expected, params}`, with the values as for `/actions` and their `label`, `type` and whether each is `required`. `409` when Lattice can't say what the target is |
| `POST /commands/preview` | Dry run: `target`, `action`, `params`, `case_id`. An action from the [catalog](../explanation/catalog.md) also answers `call`, the adapter's action it becomes. Answers what policy says, what would be sent, and what is `expected` to show that it worked |
| `POST /commands` | Request: `target`, `action` (the adapter's, or one from the [catalog](../explanation/catalog.md)), `params`, `requested_by`, `reason`, `case_id`, `correlation`, `causation` (the id of the message that caused the request), `key`, and `exercise: true` to be refused unless the target is part of an exercise. Asking again with the same `key`, after an answer that was lost, gives the command already asked for with it, whatever became of it, and makes no other. A `key` belongs to whoever asks, and one used for another command is a `409`. `checked` has the ids of the checks you made, for one that [starts equipment again](../explanation/commands.md#starting-equipment-again): then the command has `restart`, `{because, checks: [{id, says}], people}`, as do a preview, `/actions` and `/api/catalog?target=`, and it is `blocked` without the checks or a `reason` |
| `GET /api/projects` | The projects this Helm acts in, its own first: `{name, sites, exercise, own, open, urgent}`. `name` is the namespace in Lattice, and `open` counts the commands that wait for approval there. `/commands`, `/holds`, `/audit`, `/api/policies` and `/api/setups` take `project=` for only that one's |
| `GET /commands?state=&target=&owner=&key=&project=&limit=` | Commands, newest first. `owner` keeps those someone has to follow, and `key` those asked for with it: whether a request that got no answer was heard, without asking again |
| `GET /commands/{id}?by=` | One command with its audit rows. While it waits, `checks` is `{policy, looks_at, stops}`: what the policy it goes by [looks at](../explanation/policies.md), in words, and what would stop it now, apart from its holds. All of it is checked again before it runs. `refuses` is why whoever asks, the token's person or `by`, couldn't `approve` or `reject` it: `{}` when they could once its holds are lifted, and not there when nobody is named. `403` when `by` is someone else than the token's person. Nothing changes, and it isn't in the audit log. Here and in the list, a waiting command has its `holds`, and one that ran its `confirmation`. `exercise` is whether its target is at a site whose [setup](../how-to/set-up-a-site.md) says that it isn't real |
| `POST /commands/{id}/approve` | `{"by": ..., "note": ..., "checked": [...]}`; `checked` has the id of every check in the command's `restart`, and is needed when it has one |
| `POST /commands/{id}/reject` | `{"by": ..., "note": ...}`; `note` says why and is needed. Only someone who could approve it may |
| `POST /commands/{id}/cancel` | `{"by": ...}`, its `owner` only: who asked for it, until it is reassigned |
| `POST /commands/{id}/reassign` | `{"to": ..., "by": ..., "from": ..., "handover_id": ...}`: give a waiting command to another person. Its owner can, or a service carrying out a handover; an agent can't. `requested_by` doesn't change |
| `POST /holds` | `{"command_id" or "target" or "site": ..., "for_work": ..., "by": ..., "reason": ...}`: stop one waiting command, every command to an entity, or every command at a site. Any person may; `reason` is optional. Each person's hold is their own, and all of them have to be lifted; the same person asking twice gets the hold they have. `for_work` is with a `target`: [someone works on it](../explanation/commands.md#holds-for-work-on-equipment) |
| `GET /holds?active=&project=&limit=` | What is on hold now, newest first; `active=false` also lists holds that ended. `exercise` is as on a command, and `only_at` the exercise's site outside which it stops nothing |
| `GET /api/cards?entity=&inside=` | What to show about one thing, as the [cards](https://areed145.github.io/relay/reference/cards/) that every piece offers in one shape: the commands that wait for approval, what is on hold, and the commands before. `inside` (repeatable) has the things in it, for what waits or is on hold there |
| `POST /holds/{id}/lift` | `{"by": ..., "reason": ..., "override": ...}`: end a hold. `reason` is needed, and so is someone who may approve what it stops. One for work takes whoever placed it, or `override`. Where that [takes two people](../explanation/commands.md#holds-for-work-on-equipment) the first gets `202`, and the hold stays on with `override_asked`, `{by, reason, at}`. A hold in a list has `two_to_override: true` where it does |
| `GET /audit?command=&project=&limit=` | Audit rows |
| `GET /audit/verify` | Check the hash chain |
| `GET /api/measures?days=` | [How the commands](../explanation/commands.md#measures) of the last `days` (7, up to 90) went |
| `GET /api/policies` | The policies, in order |
| `GET /api/setups`, `GET /api/setups/{site}` | What each site adds to this node: `site`, `at`, `by` and the `setup` as it was sent, with its `namespace` and `place` when it is part of [another project](../how-to/set-up-a-site.md#several-projects-on-one-node) |
| `PUT /api/setups/{site}?dry_run=&by=&why=` | Set a site up, or change it, without a restart. See [Set up a site](../how-to/set-up-a-site.md). Answers `{"site", "changed", "names", "warnings"}`; `dry_run=true` only checks. 409 when a policy's name is taken or an adapter isn't here, 422 when it doesn't load. `202` with `{"asked": true, "waiting", "says"}` when it loosens a policy that [takes two people](../explanation/policies.md#a-second-person), and then nothing changed yet |
| `DELETE /api/setups/{site}?by=&why=` | Take everything a site added away. `202` as above |
| `GET /waiting-changes` | The setups that wait for [a second person](../explanation/policies.md#a-second-person), the oldest first: `id`, `title`, all it `does`, `site`, `by`, `why`, `lapses`, `agreed`, how many more it `needs`, and the `role` that agrees |
| `POST /waiting-changes/{id}/agree` | `{"by": ...}`: want it too. `{"made", "waiting"}`. 409 for whoever asked, an agent or a service, and somebody without the role |
| `POST /waiting-changes/{id}/turn-down` | `{"by": ..., "why": ...}`: say no, with why, or take back your own |
| `GET /api/me` | Who this request is from: `name` (null if the token doesn't say), `kind`, `roles`, `may` |
| `GET /api/info` | Site, Relay connection, holds, unsent and refused events, adapters, policies, audit check |
| `GET /healthz` | Liveness: 200 while it can answer. `ok` is false, with a `detail`, while an event is refused by its check or a site's setup is left out |

Errors: `401` for no token or one that proves nothing, `403` for a good token that may not do this or names someone
else, `503` when the sign-in provider's keys can't be read, `404` for an unknown command, `409` for a decision that can't be made (approving your own command or one you have
owned, approving twice, reassigning someone else's, a command that is no longer pending, an
agent or a service approving, rejecting, holding or lifting a hold, a rejection without its reason, approving what is on hold, lifting a hold without the role, lifting someone's hold for work without `override`), `422` for a malformed request.
