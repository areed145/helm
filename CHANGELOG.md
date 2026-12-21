# Changelog

All notable changes to Helm. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Changed

- Commands follow the correlation rule (Ops OS #12): a request from a case keeps the case's correlation, and one that
  nothing caused starts a chain from its `requested` event, so every later event carries it.
- Outbox events keep the envelope id they were written with, so a re-send after an outage is stored once.
