# Write an adapter

Adapters are the only code that touches equipment. This guide adds a new adapter type as a plug-in, without changing
Helm.

## 1. Write the class

An adapter takes `(name, **options)`, where the options are the rest of its entry under `adapters:` in the config.
It has two async methods, each taking the `Command` and returning a dict that goes into the audit log:

- `dry_run(cmd)`: what `execute` would do, **with no side effects**. Raise `AdapterError` when the command can't be
  carried out (an unknown target, an action the equipment doesn't have); Helm then blocks it before anyone approves.
  If a target's name in the equipment can change, return it as `acts_on`, a string: Helm keeps it on the command, so whoever approves
  sees it and `execute` can refuse when `cmd.acts_on` isn't what the target is now.
  When you know what the equipment shows afterwards, return it as `expected`, such as `{"component": "position", "value": 40}`
  or `{"ref": "light.porch", "value": "on"}` with the name its source uses on Relay. Helm watches for it to
  [confirm the command](../explanation/commands.md#did-it-take-effect).
- `execute(cmd)`: do it. Raise `AdapterError` if the equipment refuses; the command ends `failed`, and Helm never
  retries it on its own. What it returns is kept as the command's `result`. If the equipment tells its time and that differs from
  Helm's by more than 5 seconds, return the difference as `clock_s`, in seconds and positive when it is ahead. Helm needs it to
  tell a value from after the command from one before. It counts for values on Relay from the same source as the `acts_on` entity.

```python
from typing import Any

from helm.adapters import AdapterError
from helm.models import Command


class OpcUaAdapter:
    def __init__(self, name: str, endpoint: str, nodes: dict[str, str]) -> None:
        self.name, self.endpoint, self.nodes = name, endpoint, nodes

    def _node(self, cmd: Command) -> str:
        if cmd.target not in self.nodes:
            raise AdapterError(f"{cmd.target} has no node in adapter {self.name!r}")
        return self.nodes[cmd.target]

    async def dry_run(self, cmd: Command) -> dict[str, Any]:
        return {"would": f"write {cmd.params} to {self._node(cmd)} at {self.endpoint}"}

    async def execute(self, cmd: Command) -> dict[str, Any]:
        node = self._node(cmd)
        ...  # write through the DMZ to the approved endpoint
        return {"written": node}
```

`cmd.target` is a Lattice id, `cmd.action` the action and `cmd.params` its parameters.

## 2. Register it

```toml
[project.entry-points."helm.adapters"]
opcua = "helm_opcua:OpcUaAdapter"
```

## 3. Configure and route to it

```yaml
adapters:
  plant: {type: opcua, endpoint: "opc.tcp://dmz-broker:4840", nodes: {ent_01JVALVE7: "ns=2;s=Valve7.SP"}}
routes:
  - {match: {action: "valve.*"}, adapter: plant}
```

If a target has actions a person may ask for, name them in an optional `offers`. Then [`GET /actions`](../reference/api.md) lists
them, and a person can ask for one from a button:

```python
    async def offers(self, target: str) -> list[str | Offer]:
        return ["valve.open", "valve.close"]
```

An action that needs a value is an `Offer` that says which, so a person can be asked for it:

```python
        return [Offer(action="valve.set_position", params=[Param(name="position", min=0, max=100, unit="%", now=40)])]
```

Helm narrows `min` and `max` to the policy's `limits`. With `why_not` instead of `params`, it shows why the equipment can't take one now.

Declare the first words of your actions in `domains`, so that no interface in the [catalog](../explanation/catalog.md) can take the name:

```python
    domains = frozenset({"valve"})
```

Then `helm preview` a command for it, and check that the dry run says exactly what would be written.

At work, plant networks send data up and out through a DMZ, never down into the control layer. A work adapter writes
through the DMZ to an approved endpoint, with the plant's own approval on top of Helm's.
