# Write an interlock

An interlock is a condition that must hold when a command is requested and again just before it runs. Helm ships
`window`, `lockout` and `site_reachable`; this guide adds another as a plug-in.

## 1. Write the class

An interlock takes its options from its entry in a policy's `interlocks:` list, and has one async method:
`check(cmd, at)`, which returns `None` when the command may go ahead, or the reason it may not.

```python
from datetime import datetime

from helm.models import Command


class Quiet:
    """Refuse commands with a `loud` param during quiet hours."""

    def __init__(self, after: int = 22) -> None:
        self.after = after

    async def check(self, cmd: Command, at: datetime) -> str | None:
        if cmd.params.get("loud") and at.astimezone().hour >= self.after:
            return f"quiet hours after {self.after}:00"
        return None
```

If yours goes by the action, look at `cmd.names` and not at `cmd.action`: an action from the [catalog](../explanation/catalog.md), such as
`lockable.lock`, has its call `lock.lock` there too.

Keep `check` free of side effects: it runs at request time and again right before the adapter.

Add a method `says()` that returns what it looks at, such as `"it isn't loud after 22:00"`, and whoever approves a command reads that.
Without it they read the interlock's type.

## 2. Register it

```toml
[project.entry-points."helm.interlocks"]
quiet = "mypkg.interlocks:Quiet"
```

## 3. Use it in a policy

```yaml
policies:
  - name: speakers
    match: {action: "media_player.*"}
    limits: {loud: {}}
    interlocks: [{type: quiet, after: 21}]
```

`helm preview` lists the interlock's reason when it refuses, so you can check it without running anything.
