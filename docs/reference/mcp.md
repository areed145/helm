# MCP server

```bash
helm mcp                                  # stdio
helm mcp --transport http --port 8103
claude mcp add helm -- helm mcp -c /etc/helm/helm.yaml
```

| Tool | Does |
|---|---|
| `policies` | The policies, in order |
| `preview` | Dry run a command; changes nothing. `restart` is there when it [starts equipment again](../explanation/commands.md#starting-equipment-again), which takes two people after an agent asks |
| `request_command` | Ask for a command; it runs at once only if its policy needs no approval |
| `get_command` | One command with its audit trail |
| `list_projects` | The projects this Helm acts in, whether each is an exercise, and how many commands wait for approval there |
| `pending_commands` | Commands waiting for approval, with the holds on them, of every `project` or one |
| `actions_for` | What can be asked of one entity now, each with what a preview says and the values it needs |
| `catalog` | The [catalog's](../explanation/catalog.md) actions, or those for one `target` with what would stop each now |
| `get_measures` | [How the commands](../explanation/commands.md#measures) of the last `days` went |
| `active_holds` | What people have on hold now |

Whoever comes through MCP is recorded as an agent: a name without a prefix gets `agent:`. Over HTTP, once
`http.callers` is set, each agent needs its own token and is recorded under that token's name.
Without callers it takes no token at all, so it listens on this machine only, with or without `sign_in`.

There is no approve tool, and none to call or lift a hold. The server's instructions tell agents to preview first and show the person what would
happen.

## From another machine

Over HTTP it answers only this machine, unless `--host` says otherwise. It doesn't start on another address without `http.callers`, because it would let anyone in who reaches it:

```bash
helm mcp --transport http --host 0.0.0.0 --port 8103
```

Each agent sends its own token from `http.callers`. A site with a [gateway](https://areed145.github.io/relay/how-to/a-name-for-each-piece/) can give the server a name there.
