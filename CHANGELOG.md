# Changelog

All notable changes to Helm. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- The shared developer kit's work tracking: bug and gap issue forms, a pull request template that links its issue, a Triage workflow that keeps the `needs triage` label honest, a Drills workflow that runs the five drills in `relay/drill/` against each change, and a shorter "Working here" section in `CLAUDE.md`.

### Changed

- Commands follow the correlation rule (Ops OS #12): a request from a case keeps the case's correlation, and one that
  nothing caused starts a chain from its `requested` event, so every later event carries it.
- Outbox events keep the envelope id they were written with, so a re-send after an outage is stored once.
- Command events name their causation, the message that directly caused each one (`POST /commands` takes
  `causation`; `started` names the request or last approval, the outcome names `started`). It is stored in a new
  `causation` column of `helm_events` and sent in the envelope once relay-bus has the field.
