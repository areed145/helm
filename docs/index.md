<div class="hero" markdown>

<p class="hero-eyebrow"><a href="#ops-os">Part of Ops OS</a></p>

![Helm logo](assets/logo.svg){ .hero-logo }

# Helm

<p class="hero-tag">Change the world safely, and keep a record of every change.</p>

</div>

<div class="principle" markdown>

**Helm owns changing the world safely: approvals, interlocks, limits and a record of every command.** **It owns
nothing about deciding to change it.**

[The guiding principle and what's in scope](explanation/scope.md)

</div>

Sigint notices the freezer is warming, a Dispatch case says the porch light should be on at dusk, an agent suggests
lowering a setpoint. Deciding is their job. Doing it, safely, is Helm's: every change to equipment is a **command**
that a **policy** must allow, that passes its **limits** and **interlocks**, that waits for **approvals** when the
policy says so, and that leaves a hash-chained **audit** record. Only **adapters** touch equipment, and every one can
**dry-run** first.

<div class="grid cards" markdown>

-   :material-gesture-tap-button: **Commands as requests**

    ---

    A Lattice target, an action, parameters, who asked and why, and the case it came from.

    [Commands](explanation/commands.md)

-   :material-shield-check-outline: **Refuse by default**

    ---

    The first matching policy sets approvals, approver roles, limits, interlocks and a rate limit. No policy, no
    command.

    [Policies](explanation/policies.md)

-   :material-account-check-outline: **Approvals by people**

    ---

    Agents may preview and request. Approving takes a person with the right role, and never the requester, except on
    the devices a policy lists.

    [Commands](explanation/commands.md#approvals)

-   :material-test-tube: **Dry runs**

    ---

    See which policy applies, what would stop the command, and exactly what would be sent, without sending it.

    [Policies](explanation/policies.md#dry-runs)

-   :material-power-plug-outline: **Adapters as plug-ins**

    ---

    Home Assistant ships with Helm. OPC UA through a DMZ is next. Only adapters touch equipment.

    [Adapters](explanation/adapters.md)

-   :material-link-lock: **An audit log you can check**

    ---

    Every step, chained by hash, and published on Relay as `control.<site>.command.*`.

    [The audit log](explanation/audit.md)

</div>

## Quick start

```bash
pip install "helm-control[all] @ git+https://github.com/areed145/helm"
helm demo                                    # a light, a lock that waits for approval, a setpoint over its limit
helm -c examples/helm.local.yaml serve       # terminal console on http://localhost:8102
```

## Part of Ops OS { #ops-os }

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
