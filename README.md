<p align="center">
  <img src="docs/assets/logo.svg" alt="Helm" width="96">
</p>

<h1 align="center">Helm</h1>

<p align="center">Change the world safely, and keep a record of every change.</p>

Helm is the control layer for a stack of small services (Lattice, Relay, Sigint, Dispatch, Helm, Seer, Conn), at two
houses and in an oil and gas operations center alike. Everything that changes equipment (lights, locks, HVAC at
home; valves and setpoints at work) goes through Helm, never through an ordinary subscription:

- **Commands as requests:** a target (a Lattice entity), an action, parameters, who asked and why.
- **Policies:** the first policy that matches decides how many approvals a command needs and from which roles. A
  command no policy matches is refused.
- **Limits and interlocks:** parameter ranges, time windows, lockouts and rate limits, checked when a command is
  asked for and again just before it runs.
- **Dry runs:** see which policy applies, what would stop it, and exactly what the adapter would send.
- **Adapters as plug-ins:** Home Assistant today; work adapters (OPC UA through a DMZ) later. Only adapters touch
  equipment.
- **An audit log** chained by hash, so an edited or deleted row shows, and every step published on Relay as
  `control.<site>.command.*`.
- **An HTTP API, an MCP server, a command line and a terminal console, also in the browser and on a phone.** Agents can preview and request; only people approve.

## The guiding principle

> **Helm owns changing the world safely: approvals, interlocks, limits and a record of every command.** **It owns
> nothing about deciding to change it.**

See [Principle and scope](docs/explanation/scope.md).

## Part of Ops OS

Helm is one of the seven pieces of **Ops OS**, a small operating system of services where each piece owns one
question:

| Piece | Owns |
|---|---|
| [Lattice](https://areed145.github.io/lattice/) | What things exist, which records are the same thing, and how they connect |
| [Relay](https://areed145.github.io/relay/) | How the pieces reach each other: events on NATS, requests over HTTP |
| [Sigint](https://areed145.github.io/sigint/) | What's normal, what changed, why, and what comes next |
| [Dispatch](https://areed145.github.io/dispatch/) | Who does what about it, and by when |
| **Helm** (this one) | Changing the world safely, with approvals, interlocks, limits and a record of every command |
| [Seer](https://areed145.github.io/seer/) | Reasoning over the other pieces, and memory of lessons |
| [Conn](https://areed145.github.io/conn/) | One screen over all of it |

The pieces connect through Relay, with events on NATS and requests over HTTP, never by importing each other's code.
Lattice ids are the only keys they share.

How they work together, with one alert followed end to end: [Ops OS architecture](https://areed145.github.io/relay/ops-os/).

Commands reach Helm as requests from a person, a Dispatch step or Seer, aimed at Lattice entities, and every change
goes out on Relay as `control.<site>.command.*`. Agents may preview and request but never approve. Conn shows commands
waiting for approval and forwards a person's approve or reject.

## Quick start

```bash
pip install "helm-control[all] @ git+https://github.com/areed145/helm"
helm demo                                                    # a light, a lock that needs approval, a limit
helm -c examples/helm.local.yaml preview ent_01JTHERMO climate.set_temperature '{"temperature": 30}'
helm -c examples/helm.local.yaml serve                       # terminal console on http://localhost:8102, web page at /web
```

The example config uses the `log` adapter, so nothing in the house changes until you route actions to a real one.

## Docs

- **Tutorials:** [Getting started](docs/tutorials/index.md)
- **How-to guides:** [Connect Home Assistant](docs/how-to/home-assistant.md) · [Write an adapter](docs/how-to/write-an-adapter.md) · [Write an interlock](docs/how-to/write-an-interlock.md) · [Check the audit log](docs/how-to/check-the-audit-log.md)
- **Reference:** [Console](docs/reference/console.md) · [Command line](docs/reference/cli.md) · [Configuration](docs/reference/configuration.md) · [HTTP API](docs/reference/api.md) · [MCP server](docs/reference/mcp.md) · [Events on Relay](docs/reference/events.md)
- **Explanation:** [Principle and scope](docs/explanation/scope.md) · [Commands](docs/explanation/commands.md) · [Policies](docs/explanation/policies.md) · [Adapters](docs/explanation/adapters.md) · [The audit log](docs/explanation/audit.md)
- **Project:** [Plan](docs/project/plan.md) · [Roadmap](docs/project/roadmap.md) · [Gaps](docs/project/gaps.md)

The styled site is at [areed145.github.io/helm](https://areed145.github.io/helm/). Run `mkdocs serve` to preview it.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev,docs]"
pytest -q && ruff check . && mypy
```
