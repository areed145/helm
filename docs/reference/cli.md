# Command line

```
helm [-c CONFIG] [--url URL] [--tab TAB] [--no-splash]   # the terminal console
helm [-c CONFIG] serve | mcp | preview | catalog | hold-all | verify | demo
```

With no command, `helm` opens the [terminal console](console.md) on the Helm at `--url` (default `$HELM_URL`, else this
machine's port in the config), with `HELM_TOKEN` as its token. It only shows things. It needs the `tui` extra.

| Option | Means |
|---|---|
| `--tab commands` | Open on that tab: `home`, `commands`, `policies` or `audit`. `waiting` opens Commands with only those that wait for approval |
| `--no-splash` | Skip the banner |

| Command | Does |
|---|---|
| `serve` | Run Helm, and serve the terminal console at `/`, the web page at `/web` and the [HTTP API](api.md). `--host`, `--port` |
| `mcp` | Run the [MCP server](mcp.md). `--transport stdio` or `http`, `--host`, `--port` |
| `preview TARGET ACTION [PARAMS]` | Dry-run a command against the policies and adapters. `PARAMS` is a JSON object |
| `catalog [TARGET]` | The [catalog's](../explanation/catalog.md) actions, or those for one target with what would stop each now |
| `hold-all --by PERSON --reason WHY` | Place that person's [hold](../explanation/commands.md#holds) on everything, also at sites it hears of later, and list the commands that wait. For before `serve`, after the store was put back from a backup: Helm then doesn't know what ran since |
| `verify` | Check the audit log's hash chain; exits with 1 when it is broken |
| `demo` | Three commands through policies, approval and limits, in memory |
