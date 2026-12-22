# HTTP API

`helm serve` serves the API and the console on port 8102. With `http.token` set, every route except `/healthz` and
`/` needs `Authorization: Bearer <token>`.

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
| `GET /api/info` | Site, Relay connection, adapters, policies, audit check |

Errors: `404` for an unknown command, `409` for a decision that can't be made (approving your own command, approving
twice, a command that is no longer pending, an
agent or a service approving or rejecting), `422` for a malformed request.
