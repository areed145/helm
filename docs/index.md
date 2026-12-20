<div class="hero" markdown>

![Helm logo](assets/logo.svg){ .hero-logo }

# Helm

<p class="hero-tag">Change the world safely, and keep a record of every change.</p>

</div>

<div class="principle" markdown>

**Helm owns changing the world safely: approvals, interlocks, limits and a record of every command.** **It owns
nothing about deciding to change it.**

[The guiding principle and what's in scope](how-it-works/scope.md)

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

    [Commands](how-it-works/commands.md)

-   :material-shield-check-outline: **Refuse by default**

    ---

    The first matching policy sets approvals, approver roles, limits, interlocks and a rate limit. No policy, no
    command.

    [Policies](how-it-works/policies.md)

-   :material-account-check-outline: **Approvals by people**

    ---

    Agents may preview and request. Approving takes a person with the right role, and never the requester.

    [Commands](how-it-works/commands.md#approvals)

-   :material-test-tube: **Dry runs**

    ---

    See which policy applies, what would stop the command, and exactly what would be sent, without sending it.

    [Policies](how-it-works/policies.md#dry-runs)

-   :material-power-plug-outline: **Adapters as plug-ins**

    ---

    Home Assistant ships with Helm. OPC UA through a DMZ is next. Only adapters touch equipment.

    [Adapters](how-it-works/adapters.md)

-   :material-link-lock: **An audit log you can check**

    ---

    Every step, chained by hash, and published on Relay as `control.<site>.command.*`.

    [The audit log](how-it-works/audit.md)

</div>

## Quick start

```bash
pip install "helm-control[all] @ git+https://github.com/areed145/helm"
helm demo                                    # a light, a lock that waits for approval, a setpoint over its limit
helm -c examples/helm.local.yaml serve       # API and console on http://localhost:8102
```
