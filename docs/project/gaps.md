# Gaps

What Helm doesn't cover yet, and the questions still open. Gaps that span pieces are on the
[Ops OS gaps](https://areed145.github.io/relay/ops-os/gaps/) page.

## Not covered yet

- **One site's policies and roles apply at every site** ([relay#342](https://github.com/areed145/relay/issues/342)). With two
  sites on one Helm, the first site's rule and approvers can decide for the second.
- **A hold isn't enough for work on equipment** ([relay#345](https://github.com/areed145/relay/issues/345)). One on a piece of
  equipment doesn't cover its parts, and someone else can lift it. See [the safety line](../explanation/safety.md).
- **Who approves is taken on trust until sign-in is on.** With `sign_in`, a person's name and roles come from a verified
  sign-in. Without it, roles come from `roles:` in config and the approver's name from the request body ([relay#35](https://github.com/areed145/relay/issues/35)).
- **No interlock sees equipment state.** `window`, `lockout` and `site_reachable` know the time, a flag and whether the site is heard, not whether the door is
  open ([relay#21](https://github.com/areed145/relay/issues/21)).
- **Nobody is told a command is waiting unless a page rule says so.** Dispatch can page for one. The lake's setup only pages
  for a command that expired, and an approval isn't a task for anyone ([relay#23](https://github.com/areed145/relay/issues/23)).
- **No real device yet.** A Helm that may switch nothing is installed at the lake house. Home Assistant has only been
  tested against a pretend house ([relay#19](https://github.com/areed145/relay/issues/19)).
- **Manual control isn't seen.** Helm doesn't know that a person has just switched the same thing by hand
  ([relay#57](https://github.com/areed145/relay/issues/57)).

## Open questions

- Should approvals come from Dispatch (an approval task per pending command) or stay in Helm with Conn as the
  screen? The design leans to Helm owning the decision record and Dispatch owning the reminder.
- Two-person rule at work: is `approvals: 2` with an `approvers` role enough, or does it need "different team"?
- Should Helm itself hold every command an agent requests for a person, whatever the policy says? Seer checks this
  before it asks, but a check in Helm would also cover other agents.
