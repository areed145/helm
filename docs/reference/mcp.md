# MCP server

```bash
helm mcp                                  # stdio
helm mcp --transport http --port 8103
claude mcp add helm -- helm mcp -c /etc/helm/helm.yaml
```

| Tool | Does |
|---|---|
| `policies` | The policies, in order |
| `preview` | Dry run a command; changes nothing |
| `request_command` | Ask for a command; it runs at once only if its policy needs no approval |
| `get_command` | One command with its audit trail |
| `pending_commands` | Commands waiting for approval |

There is no approve tool. The server's instructions tell agents to preview first and show the person what would
happen.
