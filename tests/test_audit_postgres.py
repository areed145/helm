"""Two Helms on one Postgres, as ``helm serve`` and ``helm mcp`` are at a hub (helm#68)."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from helm.audit import AuditLog
from helm.db import Database


def test_two_that_write_at_once_keep_one_chain() -> None:
    if not (url := os.environ.get("HELM_TEST_POSTGRES")):
        pytest.skip("set HELM_TEST_POSTGRES to an empty Postgres database")
    logs = [AuditLog(Database(url)) for _ in range(2)]

    def write(log: AuditLog) -> None:
        for n in range(200):
            log.append(f"cmd_{n}", "adam", "requested")

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(write, logs))
    seen = logs[0].verify()
    assert seen["ok"] and seen["rows"] == 400
