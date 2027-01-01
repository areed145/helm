# Helm

## Guiding principle

Helm owns changing the world safely: approvals, interlocks, limits and a record of every command. It owns nothing
about deciding to change it.

Before adding a capability, place it with the test in `docs/explanation/scope.md`. Commands, policies, approvals,
limits, interlocks, dry runs, adapters to equipment and the audit log are in scope. Deciding that something should
change (Sigint, Dispatch, Seer, a person), assigning the work (Dispatch), moving messages (Relay) and what a thing is
(Lattice) are not. Helm stays domain-free: policies, routes, adapters and entity mappings are configuration, never
code.

## Ops OS

Helm is one of the seven pieces of Ops OS: Lattice (identity), Relay (messages), Sigint (behavior), Dispatch (work),
Helm (control), Seer (reasoning and lessons) and Conn (one screen). The pieces connect through Relay,
with events on NATS and requests over HTTP, never by importing each other's code. Lattice ids are the only keys they
share.

The architecture, with the subjects each piece publishes and what is built or planned, is
https://areed145.github.io/relay/ops-os/ (source: `docs/ops-os.md` in the relay repo).
Keep it current when a link between pieces changes.

How every piece is built (repo layout, stack, APIs, messages, data, UI, security, observability, testing and
releases) is https://areed145.github.io/relay/conventions/ (source: `docs/conventions.md` in the relay repo). Follow
it in new code, fix a gap when you touch it, and change the page before changing a convention. Relay's
`tools/check_conventions.py` reports what each repo is missing.

Every domain word, with the piece that owns it, its class or schema name, its subjects and the words not to use, is
in the glossary at https://areed145.github.io/relay/ops-os/glossary/ (source: `docs/ops-os/glossary.md` in the
relay repo). Name classes, fields, subjects and screens from it, and add a row in the same pull request when you need
a new word.

Commands reach Helm as requests from a person, a Dispatch step or Seer, aimed at Lattice entities, and every change
goes out on Relay as `control.<site>.command.*`. Agents may preview and request but never approve. Conn shows commands
waiting for approval and forwards a person's approve or reject.

Keep the "Part of Ops OS" section in `README.md` and `docs/index.md` the same in all seven repos, apart from which row
is this one.

## Conventions

- Safety first: refuse by default. A command with no matching policy is blocked. Limits and interlocks are checked
  at request time and again right before an adapter runs. Helm never retries a command on its own.
- Only adapters touch equipment. An adapter must implement `dry_run` without side effects.
- Agents may preview and request, never approve. The requester can't approve their own command,
  except a person with the role, on a target the policy lists under `own_approval`.
- The audit log is insert-only and hash-chained; nothing updates or deletes its rows. Every event also goes through
  the outbox to Relay as `control.<site>.command.*`.
- Talk to other pieces over HTTP and Relay only; import nothing from them except `relay`. Lattice ids are targets.
- Adapters and interlocks are plug-ins under the `helm.adapters` and `helm.interlocks` entry-point groups.
- Python 3.11+, fully typed (`mypy` strict), `ruff` clean, American English in code, docs and UI text.
- Docs are MkDocs Material (`mkdocs build --strict` must pass), in the shared areed145 style. The console
  (`src/helm/static/console.html`) follows the same tokens.
- Tests: `pytest -q`. They run without NATS; `tests/test_relay.py` needs `nats-server` on the PATH (or
  `NATS_SERVER=/path/to/nats-server`) and skips without it.

## Working here

This section is the same in all seven repos; `relay/tools/sync_devkit.py` writes it, so change it there. The rest is
in the [conventions](https://areed145.github.io/relay/conventions/).

- **Setup.** The dev container, or `make install`. Clone the seven repos side by side to work across them.
- **Commands.** `make check` (lint, types, tests, docs), `make fix`, `make demo`, `make conventions`. Skills:
  `/check`, `/ship`, `/release`, `/add-route`, `/add-subject`, `/new-plugin`. Hooks run ruff after each edit and
  block a commit that fails ruff, mypy or pytest.
- **Work from an issue.** Every change has a GitHub issue, and each pull request fixes one issue in one repo and
  says `Fixes areed145/relay#N`. Cross-piece work is in Relay's repo, by phase milestone; one piece's work is in its
  own repo. File what you find as an issue with a type and a priority rather than fixing it on the side, and keep no
  other list. Drill-found bugs come before new features. See *Work tracking* in the conventions.
- **Definition of done.** For a bug, a test or drill check that failed first; `make check` passes; a change to how
  pieces work together keeps every drill in `relay/drill/` passing; reference docs cover any changed route, MCP
  tool, command or config key; `CHANGELOG.md` has a line under Unreleased; `make conventions` shows nothing new; a
  changed link between pieces is in Relay's `docs/ops-os.md`; a settled design choice has a decision record. Never
  skip a test to get green, and never merge without a review from someone who didn't write the change.
