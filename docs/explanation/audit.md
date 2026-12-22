# The audit log

Every step of every command (requested, previewed, blocked, approved, rejected, cancelled, expired, started,
succeeded, failed) is one row in `helm_audit`: who, when, what, and the details. A change to [what a site adds](../how-to/set-up-a-site.md) is a row too, under `setup:<site>`, with the
setup in full.

Rows are only ever inserted. Each row stores the previous row's hash and its own: SHA-256 over the previous hash and
the row's fields. Changing or deleting any row breaks every hash after it.

```bash
helm verify                         # exit code 1 if the chain is broken
curl localhost:8102/audit/verify    # {"ok": true, "rows": 1234, "head": "<hash>"}
```

`/api/info` includes the check too. The same steps are published on Relay as `control.<site>.command.*`, so a copy
of the record lives outside Helm's database as well.
