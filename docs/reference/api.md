# HTTP API

`helm serve` serves the API and the console on port 8102. Once a shared token, a caller or
sign-in is [configured](configuration.md#who-is-calling), every route except `/healthz` and `/` needs
`Authorization: Bearer <token>`.

A caller's own token or a person's sign-in says who is asking, so `requested_by` and `by` may be left out; naming
anyone else is refused. With only the shared token, or none, they are needed and taken as given.

| Route | Does |
|---|---|
| `POST /commands/preview` | Dry run: `target`, `action`, `params` |
| `POST /commands` | Request: `target`, `action`, `params`, `requested_by`, `reason`, `case_id`, `correlation`, `causation` (the id of the message that caused the request) |
| `GET /commands?state=&target=&limit=` | Commands, newest first |
| `GET /commands/{id}` | One command with its audit rows |
| `POST /commands/{id}/approve` | `{"by": ..., "note": ...}` |
| `POST /commands/{id}/reject` | `{"by": ..., "note": ...}` |
| `POST /commands/{id}/cancel` | `{"by": ...}`, the requester only |
| `GET /audit?command=&limit=` | Audit rows |
| `GET /audit/verify` | Check the hash chain |
| `GET /api/policies` | The policies, in order |
| `GET /api/me` | Who this request is from: `name` (null if the token doesn't say), `kind`, `roles`, `may` |
| `GET /api/info` | Site, Relay connection, adapters, policies, audit check |

Errors: `401` for no token or one that proves nothing, `403` for a good token that may not do this or names someone
else, `503` when the sign-in provider's keys can't be read, `404` for an unknown command, `409` for a decision that can't be made (approving your own command, approving
twice, a command that is no longer pending, an
agent or a service approving or rejecting), `422` for a malformed request.
