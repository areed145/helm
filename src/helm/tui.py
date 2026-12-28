"""The terminal console: Helm's main interface for a person, opened by ``helm`` with no command and served in the
browser at ``/`` by ``helm serve`` (:mod:`helm.terminal`).

It reads a running Helm over its HTTP API. ``1`` to ``4`` switch between Home, Commands, Policies and the Audit
log; the highlighted row is shown in full below its table. It only shows things: nothing here asks for,
approves or rejects a command. Built on `Textual <https://textual.textualize.io>`_, and laid out for a
phone as well as a wide terminal.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from time import monotonic
from typing import Any, TypeVar

from rich.console import RenderableType
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import DataTable, Footer, Header, Input, Static, TabbedContent, TabPane

from . import console as C
from .console import (
    ACCENT,
    ACCENT_SOFT,
    BAD,
    CANVAS,
    DIM,
    GOOD,
    INK,
    LINE,
    NARROW,
    PANEL,
    WARN,
    Row,
    Server,
    Unreachable,
)
from .projects import Picking

THEME = Theme(
    name="areed145-dark",
    dark=True,
    primary=ACCENT,
    secondary=ACCENT,
    accent=ACCENT,
    foreground=INK,
    background=CANVAS,
    surface=PANEL,
    panel=PANEL,
    success=GOOD,
    warning=WARN,
    error=BAD,
    variables={
        "block-cursor-background": ACCENT_SOFT,
        "block-cursor-foreground": INK,
        "block-cursor-text-style": "none",
        "footer-key-foreground": ACCENT,
        "border": LINE,
        "border-blurred": LINE,
    },
)
W = TypeVar("W", bound=Widget)
HOME = "home"


@dataclass(frozen=True)
class List:
    """One tab: what it reads, its columns (a narrow screen shows only ``narrow``), and its row's detail."""

    label: str
    path: str
    columns: tuple[str, ...]
    narrow: tuple[str, ...]
    key: str
    empty: str
    params: tuple[tuple[str, Any], ...] = ()
    rows: Callable[[list[Row]], list[Row]] = list  # the API's rows as the table wants them
    full: str | None = None  # where the highlighted row is read in full
    detail: Callable[[Row], RenderableType] = C.command_view


LISTS: dict[str, List] = {
    "commands": List(
        "Commands",
        "/commands",
        ("action", "on", "state", "approved", "on_hold", "left", "requested_by", "took_effect", "reasons", "updated"),
        ("action", "on", "state"),
        "id",
        "no commands yet",
        (("limit", 200),),
        rows=C.with_on,
        full="/commands/{}",
    ),
    "policies": List(
        "Policies",
        "/api/policies",
        ("order", "name", "action", "target", "approvals", "approvers", "interlock", "max_per_hour"),
        ("name", "action", "approvals"),
        "key",
        "no policies: every command is refused",
        rows=C.in_order,
        detail=lambda r: C.setup_view(r) if "setup" in r else C.policy_view(r),
    ),
    "audit": List(
        "Audit log",
        "/audit",
        ("seq", "at", "event", "actor", "command_id"),
        ("at", "event", "actor"),
        "seq",
        "nothing has happened yet",
        (("limit", 200),),
        rows=C.newest_first,
        detail=C.audit_view,
    ),
}
TABS = [HOME, *LISTS]
MOVED = {"waiting": "commands", "setups": "policies"}  # tabs there used to be, and what has their rows now
WAITING = List(
    "Waiting",
    "/commands",
    ("action", "on", "requested_by", "reason", "approved", "on_hold", "expires"),
    ("action", "on", "expires"),
    "id",
    "nothing waits for approval",
    (("state", "pending"), ("limit", 200)),
    rows=C.with_on,
)
FEW = ("action", "on", "state", "took_effect", "reasons", "updated")  # what a command says on Home: its own row says the rest
AT_HOME = {"waiting": WAITING, "commands": replace(LISTS["commands"], columns=FEW)}  # what Home reads
INFO_S = 60.0  # how long Home keeps what Helm says about itself: each time, Helm checks its whole audit log

HELP = f"""[b {ACCENT}]Keys[/]

[b]1-4[/]    a tab, by its number
[b]\\[ ][/]    the tab before, the tab after
[b]↑ ↓[/]    move; the row is in full below
[b]tab[/]    to the detail below, and back
[b]/[/]      filter this tab
[b]esc[/]    clear the filter
[b]r[/]      refresh now
[b]w[/]      on Commands: only those that wait
         for approval, and all again
[b]N[/]      another project, or all of them,
         when there are several
[b]0[/]      go to another piece, when it is set up
[b]q[/]      quit

This console only shows things. It can't
ask for, approve or reject a command.

On a phone, tap a tab, a row or a key,
and swipe to scroll.

[dim]any key closes this[/]"""


class Splash(ModalScreen[None]):
    DEFAULT_CSS = f"""
    Splash {{ align: center middle; background: {CANVAS}; }}
    Splash > Static {{ width: auto; height: auto; }}
    """

    def compose(self) -> ComposeResult:
        yield Static(C.banner(self.app.size.width))

    def on_mount(self) -> None:
        self.set_timer(1.5, self.close)

    def close(self) -> None:
        if self.is_current:
            self.dismiss()

    def on_key(self, event: Any) -> None:
        event.stop()
        self.close()

    def on_click(self) -> None:
        self.close()


class Help(ModalScreen[None]):
    DEFAULT_CSS = f"""
    Help {{ align: center middle; background: {CANVAS} 60%; }}
    Help > VerticalScroll {{ width: 60; max-width: 96%; height: auto; max-height: 96%; padding: 1 2; background: {PANEL};
                             border: round {ACCENT}; }}
    """

    def compose(self) -> ComposeResult:
        yield VerticalScroll(Static(HELP))

    def close(self) -> None:
        if self.is_current:  # a second key can be waiting behind the one that closed it
            self.dismiss()

    def on_key(self, event: Any) -> None:
        event.stop()
        self.close()

    def on_click(self) -> None:
        self.close()


class Rows(DataTable[Any]):
    """A panel's table."""

    @property
    def key(self) -> str | None:
        """The highlighted row's key. The message that says it moved can still be on its way."""
        rows = self.ordered_rows
        return rows[self.cursor_row].key.value if 0 <= self.cursor_row < len(rows) else None


def pane_for(title: str, tid: str) -> TabPane:
    """A list's tab: its table over the highlighted row in full."""
    keys = [Binding("slash", "app.filter", "filter"), Binding("escape", "app.unfilter", "clear", show=False)]
    keys += [Binding("w", "app.waiting", "waiting")] if tid == "commands" else []
    kind: type[TabPane] = type("ListPane", (TabPane,), {"BINDINGS": keys})
    table = Rows(id=f"{tid}-rows", cursor_type="row", cursor_foreground_priority="renderable")
    detail = VerticalScroll(Static(id=f"{tid}-detail"), classes="page")
    return kind(title, Static(classes="choices"), Vertical(table, detail), id=tid)


class HelmConsole(Picking[None]):
    TITLE = "helm"
    OPEN_SAYS = ("command waits for approval", "commands wait for approval")
    ENABLE_COMMAND_PALETTE = False
    CSS = f"""
    Screen {{ background: {CANVAS}; }}
    * {{ scrollbar-background: {CANVAS}; scrollbar-background-hover: {CANVAS}; scrollbar-corner-color: {CANVAS};
         scrollbar-color: {LINE}; }}
    Header {{ background: {PANEL}; color: {ACCENT}; }}
    Footer {{ background: {PANEL}; }}
    TabbedContent {{ height: 1fr; }}
    Tabs {{ background: {PANEL}; }}
    TabPane {{ padding: 0; }}
    DataTable {{ height: 1fr; background: {CANVAS}; border: round {LINE}; scrollbar-size: 1 1; }}
    DataTable:focus {{ border: round {ACCENT}; }}
    DataTable > .datatable--header {{ background: {PANEL}; color: {INK}; text-style: bold; }}
    DataTable > .datatable--cursor {{ background: {ACCENT_SOFT}; }}
    .page {{ height: 1fr; border: round {LINE}; padding: 0 1; scrollbar-size: 1 1; }}
    .page:focus {{ border: round {ACCENT}; }}
    #filter {{ display: none; height: 3; border: round {ACCENT}; background: {CANVAS}; }}
    #filter.open {{ display: block; }}
    #status {{ height: 1; padding: 0 1; background: {PANEL}; color: {DIM}; }}
    """
    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("question_mark", "help", "keys"),
        *(Binding(str(i), f"tab_at({i})", f"tab {i}", show=False) for i in range(1, 10)),
        Binding("left_square_bracket", "step(-1)", "tab before", show=False),
        Binding("right_square_bracket", "step(1)", "tab after", show=False),
        Binding("r", "refresh", "refresh"),
    ]

    def __init__(self, server: Server, *, tab: str = HOME, splash: bool = True, refresh: float = 5.0) -> None:
        super().__init__()
        self.register_theme(THEME)
        self.theme = THEME.name
        self.server = server
        self.first_tab = MOVED.get(tab, tab)
        self.only_waiting = tab == "waiting"
        self.splash = splash
        self.every = refresh
        self.where = self.switch_base = server.url
        self.health: Row = {}
        self.missing = ""  # what the last read couldn't get, when the rest is shown
        self.info: Row = {}  # what Helm says about itself, for Home
        self.info_read = float("-inf")
        self.rows: dict[str, list[Row]] = {t: [] for t in LISTS}
        self.at_home: dict[str, list[Row]] = {t: [] for t in AT_HOME}
        self.filters: dict[str, str] = {}
        self.shown: dict[str, str] = {}  # the row each detail shows, by its key

    # -- layout --
    def compose(self) -> ComposeResult:
        yield Header(icon="")
        with TabbedContent(initial=self.first_tab, id="tabs"):
            with TabPane("1 Home", id=HOME):
                yield Static(classes="choices")
                with VerticalScroll(classes="page", id="home-page"):
                    yield Static(C.dim("asking Helm"), id="home-view")
            for i, (tid, spec) in enumerate(LISTS.items(), 2):
                yield pane_for(f"{i} {spec.label}", tid)
        yield Input(id="filter", placeholder="words to look for")
        yield Static(id="status")
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.say("connecting")
        self._focus()
        if self.splash:
            self.push_screen(Splash(), lambda _: self.refresh_bindings())
        if self.is_web:  # a page starts without the focus, and the footer would hide the row's keys until a tap
            self.call_after_refresh(setattr, self, "app_focus", True)
        self.poll()

    async def on_unmount(self) -> None:
        await self.server.close()

    @property
    def tab(self) -> str:
        return self._base("#tabs", TabbedContent).active or self.first_tab

    def _table(self, tid: str) -> Rows:
        return self._base(f"#{tid}-rows", Rows)

    def _base(self, selector: str, kind: type[W]) -> W:
        """A widget of the main screen, also while the splash, the keys or a question cover it."""
        return self.screen_stack[0].query_one(selector, kind)

    def say(self, what: str, style: str = "") -> None:
        line = Text.assemble(
            (self.where, f"bold {ACCENT}"), ("  ·  ", DIM), (what, style or DIM), no_wrap=True, overflow="ellipsis"
        )
        self._base("#status", Static).update(line)

    def on_resize(self) -> None:
        self.call_after_refresh(self._redraw)

    def project_changed(self) -> None:
        self.rows, self.at_home = {t: [] for t in LISTS}, {t: [] for t in AT_HOME}  # the other project's
        self._redraw()
        self.say("asking Helm")
        self.poll()

    def _redraw(self) -> None:
        self.draw_choices()
        if self.tab == HOME:
            self._draw_home()
        else:
            self._draw(self.tab)

    # -- reading --
    @work(exclusive=True, group="poll")
    async def poll(self) -> None:
        """Read the current tab now and then every few seconds."""
        while True:
            await self._read(self.tab)
            await asyncio.sleep(self.every)

    async def _read(self, tid: str) -> None:
        self.missing = ""
        try:
            self.health = await self.server.get("/healthz")
            self.where = self.sub_title = f"{self.health['site']} · read only"
            await self._read_projects()
            if tid == HOME:
                lists = await asyncio.gather(*map(self._ask, AT_HOME.values()))
                if monotonic() - self.info_read > INFO_S:
                    self.info, self.info_read = await self.server.get("/api/info"), monotonic()
                self.at_home = dict(zip(AT_HOME, lists, strict=True))
                self._draw_home()
            else:
                self.rows[tid] = await self._list(tid)
                self._draw(tid)
            self._summary(tid)
            if self.missing:
                self.say(self.missing, BAD)
        except NoMatches:  # the console was closed while Helm was answering
            return
        except Unreachable as e:
            self.say(str(e), BAD)
        except (KeyError, TypeError, AttributeError):
            self.say(f"{self.server.url} answers, but not as Helm does", BAD)

    async def _read_projects(self) -> None:
        """Which projects there are. An older Helm has none, and shows everything."""
        with contextlib.suppress(Unreachable):
            self.projects_read(await self.server.get("/api/projects"))

    async def _list(self, tid: str) -> list[Row]:
        if tid == "commands":  # one that waits is there however many newer ones there are
            waiting, newest = await asyncio.gather(self._ask(WAITING), self._ask(LISTS[tid]))
            ids = {c["id"] for c in waiting}
            return waiting + [c for c in newest if c["id"] not in ids]
        rows = await self._ask(LISTS[tid])
        if tid == "policies":
            try:
                rows += C.as_policies(await self.server.get("/api/setups", **self.of_project))
            except Unreachable as e:  # the policies were read, so they are shown
                self.missing = f"what each site adds isn't here: {e}"
        return rows

    async def _ask(self, spec: List) -> list[Row]:
        return spec.rows(await self.server.get(spec.path, **dict(spec.params), **self.of_project))

    # -- drawing --
    def _draw_home(self) -> None:
        if self.info:
            narrow = self.size.width < NARROW
            lists = [(t, spec.label, spec.narrow if narrow else spec.columns) for t, spec in AT_HOME.items()]
            view = C.home_view(self.size.width - 4, self.health, self.info, self.at_home, lists)
            self._base("#home-view", Static).update(view)

    def _visible(self, tid: str) -> dict[str, Row]:
        want = self.filters.get(tid, "").lower().split()
        key = LISTS[tid].key
        rows = self.rows[tid]
        if tid == "commands" and self.only_waiting:
            rows = [r for r in rows if r["state"] == "pending"]
        return {str(r[key]): r for r in rows if all(w in C.compact(r).lower() for w in want)}

    def _draw(self, tid: str) -> None:
        """Fill the list's table, staying on the selected row, and show that row in full."""
        spec, rows = LISTS[tid], self._visible(tid)
        t = self._table(tid)
        columns = spec.narrow if self.size.width < NARROW else spec.columns
        if tid == "commands" and self.only_waiting and self.size.width < NARROW:
            columns = WAITING.narrow  # they are all pending: how long is left says more
        columns = C.with_something(columns, rows.values())
        keys = list(rows)
        held = t.key or self.shown.get(tid)
        at = keys.index(held) if held in rows else min(t.cursor_row, len(keys) - 1) if held else 0
        top = t.scroll_y
        with self.batch_update(), t.prevent(DataTable.RowHighlighted):
            t.clear(columns=True)
            t.add_columns(*(C.label(c) for c in columns))
            for k, r in rows.items():
                t.add_row(*(C.cell(c, r.get(c)) for c in columns), key=k)
            if rows:
                t.move_cursor(row=at, animate=False, scroll=False)
                t.scroll_to(y=top if at else 0, animate=False)
        self._detail(tid, keys[at] if rows else None)

    def _detail(self, tid: str, key: str | None) -> None:
        """Show a row in full: the row itself at once, then what only its own page has."""
        spec, view = LISTS[tid], self._base(f"#{tid}-detail", Static)
        if key is None:
            self.shown.pop(tid, None)
            self.workers.cancel_group(self, "detail")
            empty = "nothing waits for approval: w shows every command" if tid == "commands" and self.only_waiting else spec.empty
            view.update(C.dim("nothing matches the filter" if self.filters.get(tid) else empty))
            return
        row = self._visible(tid)[key]
        if self.shown.get(tid) != key:
            self.shown[tid] = key
            view.update(spec.detail(row))
            if isinstance(view.parent, VerticalScroll):
                view.parent.scroll_home(animate=False)
        elif not spec.full:
            view.update(spec.detail(row))
        if spec.full:
            self._fetch(tid, key, spec.full.format(key))

    @work(exclusive=True, group="detail")
    async def _fetch(self, tid: str, key: str, path: str) -> None:
        await asyncio.sleep(0.15)  # rows passed on the way to another aren't read
        try:
            got = await self.server.get(path)
        except Unreachable as e:
            self.say(str(e), BAD)
            return
        if self.shown.get(tid) == key:
            self._base(f"#{tid}-detail", Static).update(LISTS[tid].detail(got))

    @on(DataTable.RowHighlighted)
    def _moved(self, ev: DataTable.RowHighlighted) -> None:
        tid = (ev.data_table.id or "").removesuffix("-rows")
        key = self._table(tid).key  # where it is now, not where it was when this was sent
        if key and key != self.shown.get(tid) and key in self._visible(tid):
            self._detail(tid, key)

    def _summary(self, tid: str) -> None:
        if tid == HOME:
            if not self.info:
                return self.say("asking Helm")
            n = len(C.attention(self.health, self.info, self.at_home))
            return self.say(f"{n} thing{'s' if n > 1 else ''} to look at" if n else "nothing needs you")
        total, words = len(self.rows[tid]), self.filters.get(tid)
        what = f"{len(self._visible(tid)):,} of {total:,} match {words!r}" if words else f"{total:,}"
        if tid == "commands" and self.only_waiting:
            match = f" match {words!r}" if words else ""
            what = f"{len(self._visible(tid)):,} waiting{match}, of {total:,}: w shows all"
        self.say(f"{LISTS[tid].label.lower()}: {what}")

    # -- keys --
    def _focus(self) -> None:
        self._base("#home-page" if self.tab == HOME else f"#{self.tab}-rows", Widget).focus()

    def action_tab(self, name: str) -> None:
        self._base("#tabs", TabbedContent).active = name
        self._focus()

    def action_look(self, name: str) -> None:
        """Open the tab that has the rows a line on Home is about."""
        if name in ("waiting", "commands"):
            self.only_waiting = name == "waiting"
        self.filters.pop(tid := MOVED.get(name, name), None)  # it could hide the very rows the line is about
        self.action_tab(tid)

    def action_tab_at(self, i: int) -> None:
        if i <= len(TABS):
            self.action_tab(TABS[i - 1])

    def action_step(self, by: int) -> None:
        self.action_tab(TABS[(TABS.index(self.tab) + by) % len(TABS)])

    @on(TabbedContent.TabActivated)
    def _tab_changed(self) -> None:
        self._close_filter()
        self._focus()  # also after a tap on the tab, so that the row's keys work and show
        if self.is_web:
            self.open_url(f"#{self.tab}", new_tab=False)  # the page puts it in its address (static/terminal.html)
        self._redraw()
        self._summary(self.tab)
        self.poll()

    def action_waiting(self) -> None:
        """Show only the commands that wait for approval, or all of them again."""
        self.only_waiting = not self.only_waiting
        self._draw("commands")
        self._summary("commands")

    def action_refresh(self) -> None:
        self.say("refreshing")
        self.info_read = float("-inf")
        self.poll()

    def action_help(self) -> None:
        self.push_screen(Help())

    def action_filter(self) -> None:
        box = self._base("#filter", Input)
        box.value = self.filters.get(self.tab, "")
        box.add_class("open")
        box.focus()

    def _close_filter(self) -> None:
        box = self._base("#filter", Input)
        if box.has_class("open"):
            box.remove_class("open")
            self._focus()

    @on(Input.Submitted, "#filter")
    def _filtered(self, ev: Input.Submitted) -> None:
        self._apply(ev.value.strip())
        self._close_filter()

    def action_unfilter(self) -> None:
        self._apply("")

    def _apply(self, words: str) -> None:
        if self.tab in LISTS:
            self.filters[self.tab] = words
            self._draw(self.tab)
            self._summary(self.tab)

    def on_key(self, event: Any) -> None:
        if event.key == "escape" and self._base("#filter", Input).has_class("open"):
            event.stop()
            self._close_filter()
