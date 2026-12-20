# Commands

A command is a request to change one thing: a **target** (a Lattice entity id), an **action** (such as
`light.turn_on` or `valve.set_position`), **params**, who asked (`requested_by`), why (`reason`), and optionally the
Dispatch `case_id` and a `correlation` id that ties it to the alert and case that led to it.

## States

| State | Meaning |
|---|---|
| `pending` | Allowed so far, waiting for approvals |
| `blocked` | Refused by policy, a limit, an interlock or the rate limit; never ran |
| `rejected` | An approver said no |
| `cancelled` | The requester withdrew it |
| `expired` | Nobody approved it within its policy's `expires` window |
| `running` | Handed to its adapter |
| `succeeded`, `failed` | What the adapter reported. Helm never retries on its own. |

`reasons` says why a command was blocked, rejected or failed.

## Approvals

A policy's `approvals` sets how many distinct people must approve, and `approvers` which roles they need (empty means
anyone). The requester can never approve their own command, and nobody approves twice. When the last approval arrives,
Helm checks limits and interlocks **again** (time has passed) and runs the command, or blocks it.

Agents get no approve tool over MCP: approving is for people.
