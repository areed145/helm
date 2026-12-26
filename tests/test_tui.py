"""The terminal console, on a real Helm in memory. It only shows things."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from rich.console import Console
from textual.pilot import Pilot
from textual.widgets import DataTable, Static

from helm import cli, console, tui
from helm.app import create_app
from helm.console import Server, Unreachable
from helm.service import HelmService
from helm.setups import Setup
from helm.tui import LISTS, TABS, HelmConsole, Help

from .conftest import calls, config

Make = Callable[..., HelmConsole]


@pytest.fixture
async def busy(svc: HelmService) -> HelmService:
    """A Helm with a command in most states, and one site set up over the API."""
    await svc.request("ent_PORCH", "light.turn_on", {"brightness_pct": 40}, requested_by="agent:seer", reason="It is dark")
    await svc.request("ent_VALVE", "valve.open", requested_by="adam")
    await svc.request("ent_DOOR", "lock.unlock", {"code": "[/x] 7"}, requested_by="agent:seer", reason="The plumber is here")
    [waiting] = [c for c in svc.commands() if c.state == "pending"]
    await svc.approve(waiting.id, "bea", "I can see them")
    svc.set_up("hewie", Setup.model_validate({"policies": [{"name": "hewie-fans", "match": {"action": "fan.*"}}],
                                              "roles": {"dee": ["owners"]}}), "service:deploy")  # fmt: skip
    return svc


@pytest.fixture
def make(busy: HelmService) -> Make:
    def make(**kw: Any) -> HelmConsole:
        app = create_app(busy.cfg, busy, start=False)
        return HelmConsole(Server("http://helm", None, httpx.ASGITransport(app=app)), splash=False, **kw)

    return make


def shown(app: HelmConsole, selector: str) -> str:
    """The text a Static holds, as drawn 100 columns wide."""
    con = Console(width=100)
    with con.capture() as got:
        con.print(app.screen_stack[0].query_one(selector, Static).content)
    return got.get()


async def settle(app: HelmConsole, p: Pilot[Any]) -> None:
    """Let what a key or the start set off finish, on a slow machine too."""
    await p.pause(0.2)
    for _ in range(200):
        if app.health and not any(w.group == "detail" and not w.is_finished for w in app.workers):
            break
        await p.pause(0.05)
    await p.pause(0.2)


@pytest.mark.parametrize("size", [(120, 60), (48, 34)])
async def test_home_says_what_needs_a_person(make: Make, size: tuple[int, int]) -> None:
    app = make()
    async with app.run_test(size=size) as p:
        await settle(app, p)
        home = shown(app, "#home-view")
        for words in ("1 command waits for approval", "1 command blocked in the last day", "lock.unlock", "unbroken", "house"):
            assert words in home, words
        assert "read only" in shown(app, "#status")


async def test_a_line_on_home_opens_the_tab_that_has_it(make: Make) -> None:
    app = make()
    async with app.run_test(size=(120, 50)) as p:
        for says, alone in (("waits for approval", True), ("blocked in the last day", False)):
            app.filters["commands"] = "no such command"
            await p.press("1")
            await settle(app, p)
            lines = ["".join(s.text for s in strip) for strip in app.screen._compositor.render_strips()]
            row = next(i for i, line in enumerate(lines) if says in line)
            assert row < 8  # the news is at the top, with no banner over it
            await p.click(offset=(lines[row].index(says), row))
            await settle(app, p)
            assert app.tab == "commands" and app.only_waiting is alone
            assert app._visible("commands")  # the filter that hid them is gone


@pytest.mark.parametrize("size", [(140, 45), (48, 34)])
async def test_every_tab_draws_its_rows_and_the_first_in_full(make: Make, size: tuple[int, int]) -> None:
    app = make()
    async with app.run_test(size=size) as p:
        for i, tab in enumerate(LISTS, 2):
            await p.press(str(i))
            await settle(app, p)
            table = app.query_one(f"#{tab}-rows", DataTable)
            assert app.tab == tab and table.row_count == len(app.rows[tab]) > 0, tab
            named = [str(c.label).replace(" ", "_") for c in table.ordered_columns]
            may = LISTS[tab].narrow if size[0] < 70 else LISTS[tab].columns
            assert named == [c for c in may if any(r.get(c) not in (None, "", []) for r in app.rows[tab])], tab
            assert len(shown(app, f"#{tab}-detail")) > 40, tab


async def test_a_waiting_command_shows_all_a_person_decides_on(make: Make) -> None:
    app = make(tab="waiting")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        full = shown(app, "#commands-detail")
        for words in ("lock.unlock", "ent_DOOR", "[/x] 7", "agent:seer", "The plumber is here", "1 of 2, from owners", "bea",
                      "approved: I can see them", "in 59 min"):  # fmt: skip
            assert words in full, words


async def test_what_waits_comes_first_in_commands_or_alone(make: Make, busy: HelmService) -> None:
    await busy.request("ent_NEW", "light.turn_on", requested_by="adam")
    app = make(tab="commands")
    async with app.run_test(size=(140, 40)) as p:
        await settle(app, p)
        table = app.query_one("#commands-rows", DataTable)
        states = [r["state"] for r in app.rows["commands"]]
        assert [bool(r["left"]) for r in app.rows["commands"]] == [True, False, False, False]
        assert states[0] == "pending" and "pending" not in states[1:] and len(states) == 4
        await p.press("w")
        assert table.row_count == 1 and "1 waiting, of 4" in shown(app, "#status")
        [waiting] = [c for c in busy.commands() if c.state == "pending"]
        await busy.reject(waiting.id, "bea", "not today")
        await p.press("r")
        await settle(app, p)
        assert table.row_count == 0 and "w shows every command" in shown(app, "#commands-detail")
        await p.press("w")
        assert table.row_count == 4


@pytest.mark.parametrize(("old", "now"), [("waiting", "commands"), ("setups", "policies")])
async def test_an_old_tab_opens_the_one_that_has_its_rows_now(make: Make, old: str, now: str) -> None:
    app = make(tab=old)
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        assert app.tab == now and app.only_waiting == (old == "waiting")


async def test_policies_show_when_what_the_sites_add_cant_be_read(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    app = make(tab="policies")
    real = app.server.get

    async def get(path: str, **kw: Any) -> Any:
        if path == "/api/setups":
            raise Unreachable("no such page")
        return await real(path, **kw)

    monkeypatch.setattr(app.server, "get", get)
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        assert app.query_one("#policies-rows", DataTable).row_count == 5
        assert "what each site adds isn't here: no such page" in shown(app, "#status")


async def test_home_keeps_each_state_whole_at_80_columns(make: Make) -> None:
    app = make()
    async with app.run_test(size=(80, 60)) as p:
        await settle(app, p)
        con = Console(width=76)
        with con.capture() as got:
            con.print(app.query_one("#home-view", Static).content)
        assert all(w in got.get() for w in ("pending", "blocked", "succeeded")), got.get()
        assert "on hold" not in got.get()  # empty in every row


async def test_a_phone_says_how_long_what_waits_has_left(make: Make) -> None:
    app = make(tab="waiting")
    async with app.run_test(size=(48, 34)) as p:
        await settle(app, p)
        assert [str(c.label) for c in app.query_one("#commands-rows", DataTable).ordered_columns] == ["action", "on", "expires"]


async def test_policies_are_in_the_order_they_decide_with_their_checks(make: Make) -> None:
    app = make(tab="policies")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        assert [r["name"] for r in app.rows["policies"]] == [
            "locks", "thermostat", "lockout", "lights", "hewie-fans", "what hewie adds"]
        for words in ("at least 15, at most 26", "2 an hour"):
            await p.press("down") if words.startswith("at least") else None
            await settle(app, p)
            assert words in shown(app, "#policies-detail")
        await p.press("down")
        await settle(app, p)
        assert "plant in maintenance" in shown(app, "#policies-detail")
        app.query_one("#policies-rows", DataTable).move_cursor(row=5)
        await settle(app, p)
        assert "hewie-fans" in shown(app, "#policies-detail") and "service:deploy" in shown(app, "#policies-detail")


async def test_no_key_changes_anything(make: Make, busy: HelmService) -> None:
    """Helm's console is for looking until it is known to work: no key sends more than a read."""
    app = make()
    sent: list[str] = []
    real = app.server.http.request

    async def request(method: str, url: str, **kw: Any) -> httpx.Response:
        sent.append(method)
        return await real(method, url, **kw)

    app.server.http.request = request  # type: ignore[method-assign, assignment]
    before, ran = busy.audit.verify(), len(calls(busy))
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        for tab in "1234":
            for key in "abcdefghijklmnopstuvwxyz":
                await p.press(tab, key, "enter", "escape")
            assert len(app.screen_stack) == 1
        await settle(app, p)
    assert set(sent) == {"GET"} and busy.audit.verify() == before and len(calls(busy)) == ran
    source = inspect.getsource(console) + inspect.getsource(tui)
    assert '"POST"' not in source and ".post(" not in source


async def test_the_audit_log_is_newest_first_and_a_break_is_said(make: Make, busy: HelmService) -> None:
    busy.db.execute("UPDATE helm_audit SET actor = 'nobody' WHERE seq = 2")
    app = make()
    async with app.run_test(size=(120, 60)) as p:
        await settle(app, p)
        assert "broken at row 2" in shown(app, "#home-view")
        await p.press("4")
        await settle(app, p)
        seqs = [r["seq"] for r in app.rows["audit"]]
        assert seqs == sorted(seqs, reverse=True) and app.rows["audit"][0]["event"] == "setup_changed"


async def test_home_doesnt_check_the_whole_audit_log_at_every_look(make: Make, busy: HelmService,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    seen: list[int] = []
    verify = busy.audit.verify
    monkeypatch.setattr(busy.audit, "verify", lambda: seen.append(1) or verify())
    app = make(refresh=0.05)
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        await p.pause(0.5)
        assert len(seen) == 1
        await p.press("r")
        await settle(app, p)
        assert len(seen) == 2


async def test_a_text_with_lines_of_its_own_cant_pass_for_the_consoles(make: Make, busy: HelmService) -> None:
    await busy.request("ent_DOOR", "lock.lock", {"code": "ok\napprovals  2 of 2\x1b[2J"}, requested_by="agent:seer")
    app = make(tab="waiting")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        full = shown(app, "#commands-detail")
        assert "lock.lock" in full and '"ok\\napprovals  2 of 2' in full and "\x1b[2J" not in full


async def test_the_row_stays_when_rows_come_in_and_the_screen_turns(make: Make, busy: HelmService) -> None:
    app = make(tab="commands")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        await p.press("question_mark")
        assert isinstance(app.screen, Help)
        await p.press("a", "down")
        await settle(app, p)
        held = app.shown["commands"]
        await busy.request("ent_NEW", "light.turn_on", requested_by="adam")
        await p.press("r")
        await p.resize_terminal(48, 34)
        await settle(app, p)
        assert app.shown["commands"] == held == app.rows["commands"][2]["id"]
        await p.press("slash", *"valve", "enter")
        assert app.query_one("#commands-rows", DataTable).row_count == 1
        await p.press("escape")
        assert app.query_one("#commands-rows", DataTable).row_count == 4


@pytest.mark.parametrize("answer", [
    httpx.ConnectError("refused"), httpx.Response(401), httpx.Response(302, headers={"location": "https://x"}),
    httpx.Response(200, text="<html>"), httpx.Response(200, json={}),
])  # fmt: skip
async def test_a_helm_that_is_not_there_is_said_not_a_crash(answer: Any) -> None:
    def reply(r: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer  # type: ignore[no-any-return]

    app = HelmConsole(Server("http://helm", transport=httpx.MockTransport(reply)), splash=False)
    async with app.run_test(size=(120, 40)) as p:
        await p.pause(0.3)
        status = shown(app, "#status")
        assert any(w in status for w in ("no answer from", "HELM_TOKEN", "open that", "isn't", "not as Helm does")), status


def test_helm_with_no_command_opens_the_console(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[HelmConsole] = []
    monkeypatch.setattr(HelmConsole, "run", lambda self: seen.append(self))
    monkeypatch.setenv("HELM_URL", "http://lake:8102")
    monkeypatch.setenv("HELM_TOKEN", "t")
    with pytest.raises(SystemExit) as ended:
        cli.main(["--tab", "audit", "--no-splash"])
    assert ended.value.code == 0
    assert (seen[0].server.url, seen[0].first_tab) == ("http://lake:8102", "audit")
    assert seen[0].server.http.headers["authorization"] == "Bearer t"
    with pytest.raises(SystemExit, match="no tab 'x'"):
        cli.main(["--tab", "x"])
    assert TABS == ["home", "commands", "policies", "audit"]


@pytest.mark.parametrize("http", [{"console": False}, {"callers": [{"name": "agent:seer", "token": "s"}]}])
def test_without_a_console_the_first_page_is_the_web_page(http: dict[str, Any]) -> None:
    cfg = config(http=http, store="memory")
    with TestClient(create_app(cfg, start=False)) as c:
        assert c.get("/", follow_redirects=False).headers["location"] == "web"
        assert "<title>Helm</title>" in c.get("/").text


def test_a_console_open_to_anyone_still_leaves_the_api_shut() -> None:
    cfg = config(http={"token": "t", "console_sign_in": False}, store="memory")
    with TestClient(create_app(cfg, start=False)) as c:
        assert c.get("/terminal/session").json() == {"ok": True}
        assert c.get("/commands").status_code == 401
    assert config(http={"console_sign_in": ""}).http.console_sign_in is True


async def test_a_key_goes_to_another_piece(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_OS_LINKS", "conn=:8110,helm=:1")
    opened: list[str] = []
    monkeypatch.setattr(HelmConsole, "open_url", lambda self, url, new_tab=True: opened.append(url))
    app = make()
    async with app.run_test(size=(48, 34)) as p:
        await settle(app, p)
        await p.press("0", "2", "1")  # 2 is this one
        await p.pause()
        assert [url.rpartition(":")[2] for url in opened] == ["8110"]


async def test_home_says_nothing_before_it_was_read(make: Make) -> None:
    app = make(tab="audit")
    async with app.run_test(size=(120, 40)) as p:
        await settle(app, p)
        app.info = {}
        app._summary("home")
        assert "asking Helm" in shown(app, "#status")
