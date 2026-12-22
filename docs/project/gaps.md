# Gaps

What Helm doesn't cover yet, and the questions still open. Gaps that span pieces are on the
[Ops OS gaps](https://areed145.github.io/relay/ops-os/gaps/) page.

## Not covered yet

- **The safety line isn't written down** ([relay#24](https://github.com/areed145/relay/issues/24)). Helm should state
  that it never replaces safety instrumented systems or management of change, and that writes stay inside the
  approved network zones. Nothing writes at work until it does.
- **Who approves is taken on trust.** Roles come from `roles:` in config and the approver's name from the request
  body. Approvals should come from a verified sign-in ([relay#35](https://github.com/areed145/relay/issues/35)).
- **No interlock sees equipment state.** `window`, `lockout` and `site_reachable` know the time, a flag and whether the site is heard, not whether the door is
  open ([relay#21](https://github.com/areed145/relay/issues/21)).
- **Targets are mapped by hand.** Each adapter has its own Lattice id to entity map
  ([relay#20](https://github.com/areed145/relay/issues/20)).
- **Nobody is told a command is waiting.** A pending command shows in Conn, but nothing pages the approver
  ([relay#36](https://github.com/areed145/relay/issues/36)).
- **Not running anywhere.** Home Assistant has only been tested against a fake server
  ([relay#19](https://github.com/areed145/relay/issues/19)).

## Open questions

- Should approvals come from Dispatch (an approval task per pending command) or stay in Helm with Conn as the
  screen? The design leans to Helm owning the decision record and Dispatch owning the reminder.
- Two-person rule at work: is `approvals: 2` with an `approvers` role enough, or does it need "different team"?
- Should Helm itself hold every command an agent requests for a person, whatever the policy says? Seer checks this
  before it asks, but a check in Helm would also cover other agents.
