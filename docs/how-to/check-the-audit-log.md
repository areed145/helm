# Check the audit log

Every step of every command is one row in an insert-only, hash-chained log. To prove nobody changed or deleted a
row:

```bash
helm -c helm.yaml verify            # exit code 1 if the chain is broken
curl localhost:8102/audit/verify    # {"ok": true, "rows": 1234, "head": "<hash>"}
```

Run `helm verify` from cron or a health check and alert on a non-zero exit. `/api/info` includes the same check.

Keep the `head` hash somewhere outside Helm (a note in a ticket, a line in another system) when you need to show
later that the log hasn't been rewritten since. The same steps are also published on Relay as
`control.<site>.command.*`, so a second copy of the record lives outside Helm's database.

See [The audit log](../explanation/audit.md) for how the chain works.
