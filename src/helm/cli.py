"""``helm``: open the terminal console, run the service or its MCP server, preview a command, verify the audit log, or demo."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from typing import Any

from . import __version__
from .config import Config, load_config


def _console(cfg: Config, a: argparse.Namespace) -> None:
    try:
        from .console import Server
        from .tui import MOVED, TABS, HelmConsole
    except ImportError as e:
        sys.exit(f"helm: the console needs the tui extra: pip install 'helm-control[tui]' ({e})")
    if a.tab not in (*TABS, *MOVED):
        sys.exit(f"helm: no tab {a.tab!r}: one of {', '.join(TABS)}")
    url = a.url or os.environ.get("HELM_URL") or f"http://127.0.0.1:{cfg.http.port}"
    app = HelmConsole(Server(url, cfg.http.token), tab=a.tab,
                      splash=not a.no_splash and "NO_COLOR" not in os.environ)
    app.run()
    sys.exit(app.return_code or 0)


def _serve(cfg: Config, a: argparse.Namespace) -> None:
    import uvicorn

    from .app import create_app

    cfg.http.host, cfg.http.port = a.host or cfg.http.host, a.port or cfg.http.port  # the served console reads them
    uvicorn.run(create_app(cfg), host=cfg.http.host, port=cfg.http.port, log_level="info")


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _mcp(cfg: Config, a: argparse.Namespace) -> None:
    from .app import build_service
    from .mcp_server import build_server

    if a.transport == "http" and a.host not in LOOPBACK and not cfg.http.callers:
        raise SystemExit(f"{a.host} is open to other machines, and without http.callers the MCP server lets anyone in")
    mcp = build_server(build_service(cfg))
    if a.transport == "http":
        mcp.run(transport="http", host=a.host, port=a.port or cfg.http.port + 1)
    else:
        mcp.run()


def _preview(cfg: Config, a: argparse.Namespace) -> None:
    from .app import build_service

    params = json.loads(a.params) if a.params else {}

    async def go() -> dict[str, Any]:
        svc = build_service(cfg)
        with contextlib.suppress(Exception):  # which sites are heard is Relay's to say; without it the preview says so
            await asyncio.wait_for(svc.bus.start(), 5)
        try:
            return await svc.preview(a.target, a.action, params, requested_by="cli")
        finally:
            with contextlib.suppress(Exception):
                await svc.bus.close()

    print(json.dumps(asyncio.run(go()), indent=2))


def _catalog(cfg: Config, a: argparse.Namespace) -> None:
    from .app import build_service
    from .catalog import CatalogError

    async def go() -> list[dict[str, Any]]:
        svc = build_service(cfg)
        if a.target is None:
            return svc.in_catalog()
        with contextlib.suppress(Exception):  # what a thing is now is Relay's to say; without it the answer says so
            await asyncio.wait_for(svc.bus.start(), 5)
        try:
            return await svc.catalog_for(a.target)
        finally:
            with contextlib.suppress(Exception):
                await svc.bus.close()

    try:
        print(json.dumps(asyncio.run(go()), indent=2))
    except CatalogError as e:
        sys.exit(f"helm: {e}")


def _hold_all(cfg: Config, a: argparse.Namespace) -> None:
    """Before serving: one person's hold on every site, and the commands that wait."""
    from .app import build_service
    from .models import CommandState
    from .service import CommandError

    async def go() -> dict[str, Any]:
        svc = build_service(cfg)
        with contextlib.suppress(Exception):  # sites that are only heard are Relay's to name
            await asyncio.wait_for(svc.bus.start(), 5)
        try:
            holds = await svc.hold_all(a.by, a.reason)
            waiting = svc.commands(state=CommandState.PENDING, limit=10_000)
            return {"holds": [{"id": h.id, "site": h.site} for h in holds],
                    "waiting": [{"id": c.id, "target": c.target, "action": c.action, "requested_by": c.requested_by,
                                 "expires": c.expires} for c in waiting]}
        finally:
            with contextlib.suppress(Exception):
                await svc.bus.close()

    try:
        print(json.dumps(asyncio.run(go()), indent=2, default=str))
    except CommandError as e:
        sys.exit(f"helm: {e}")


def _verify(cfg: Config, a: argparse.Namespace) -> None:
    from .app import build_service

    r = build_service(cfg).audit.verify()
    print(json.dumps(r, indent=2))
    sys.exit(0 if r["ok"] else 1)


def _demo(cfg: Config, a: argparse.Namespace) -> None:
    """A light that runs at once, a lock that waits for approval, and a thermostat setting over its limit."""
    from .bus import MemoryBus
    from .db import Database
    from .service import HelmService

    demo = Config.model_validate({
        "site": "local", "roles": {"adam": ["owners"]},
        "adapters": {"house": {"type": "log"}}, "routes": [{"adapter": "house"}],
        "policies": [{"name": "locks", "match": {"action": "lock.*"}, "approvals": 1, "approvers": ["owners"]},
                     {"name": "thermostat", "match": {"action": "climate.*"}, "limits": {"temperature": {"min": 15, "max": 26}}},
                     {"name": "lights", "match": {"action": "light.*"}}]})

    async def go() -> None:
        svc = HelmService(demo, Database("memory"), MemoryBus("helm", "local"))
        for target, action, params, who in [("ent_PORCH", "light.turn_on", {}, "seer"),
                                            ("ent_FRONTDOOR", "lock.unlock", {}, "seer"),
                                            ("ent_THERMOSTAT", "climate.set_temperature", {"temperature": 30}, "seer")]:
            c = await svc.request(target, action, params, requested_by=who, reason="demo")
            print(f"{action:<26} {c.state.value:<10} {'; '.join(c.reasons)}")
            if c.state.value == "pending":
                c = await svc.approve(c.id, "adam")
                print(f"{'  approved by adam':<26} {c.state.value}")
        print(f"audit: {svc.audit.verify()}")

    asyncio.run(go())


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="helm", description="Helm: change the world safely, and keep a record. "
                                "With no command, opens the terminal console on a running Helm.")
    p.add_argument("--version", action="version", version=f"helm {__version__}")
    p.add_argument("-c", "--config", help="YAML config (default $HELM_CONFIG)")
    c = p.add_argument_group("console (the default)")
    c.add_argument("--url", help="the Helm to open (default $HELM_URL, else this machine's)")
    c.add_argument("--tab", default="home", help="the tab to open on, such as commands or audit")
    c.add_argument("--no-splash", action="store_true", help="skip the banner")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="run the API, the terminal console and the web page")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    m = sub.add_parser("mcp", help="run the MCP server")
    m.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    m.add_argument("--host", default="127.0.0.1", help="for http: another than this machine only with http.callers set")
    m.add_argument("--port", type=int)
    pv = sub.add_parser("preview", help="dry-run a command against the policies and adapters")
    pv.add_argument("target")
    pv.add_argument("action")
    pv.add_argument("params", nargs="?", help="JSON object")
    ct = sub.add_parser("catalog", help="the actions each interface has, or those for one target")
    ct.add_argument("target", nargs="?")
    ha = sub.add_parser("hold-all", help="hold every command at every site, such as after Helm was put back from a backup")
    ha.add_argument("--by", required=True, help="the person whose hold it is")
    ha.add_argument("--reason", required=True)
    sub.add_parser("verify", help="check the audit log's hash chain")
    sub.add_parser("demo", help="three commands through policies, approval and limits, in memory")
    a = p.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except Exception as e:
        sys.exit(f"helm: {e}")
    {None: _console, "serve": _serve, "mcp": _mcp, "preview": _preview, "catalog": _catalog, "hold-all": _hold_all,
     "verify": _verify, "demo": _demo}[a.cmd](cfg, a)
