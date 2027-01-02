"""What the terminal console draws and where it reads from: the banner, the shared colors, a view of each row, and the
client for a running Helm's HTTP API.

The console keeps nothing and works nothing out: every view takes the API's JSON as it comes back. Brand colors appear
only in the banner; everything else uses the shared areed145 dark tokens (Relay's ``docs/conventions.md``), where color
means state.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from rich import box
from rich.console import Group, RenderableType
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from . import __version__

Row = dict[str, Any]

CANVAS, PANEL, LINE = "#111217", "#181b1f", "#2c2f35"
INK, DIM = "#f3f1ee", "#9fa1ab"
ACCENT, ACCENT_SOFT = "#36e8ff", "#163237"
GOOD, WARN, BAD = "#4ade80", "#fbbf24", "#f87171"
STATE = {
    "succeeded": GOOD, "pending": WARN, "expired": WARN, "running": ACCENT,
    "blocked": BAD, "failed": BAD, "rejected": BAD, "refused": BAD, "confirmed": GOOD, "unconfirmed": BAD,
}  # fmt: skip
NARROW = 70  # columns: below this the tables drop what the detail below them repeats

# -- the banner: a brass engine-order telegraph, its handle set and its lamp lit --
TITLE_RAMP = ["#7fa39d", "#969c75", "#ad954e", "#9fa244", "#6dc557", "#3be86a"]
MARK_COLORS = {
    "w": "#6b4a2e",
    "b": "#e0b860",
    "t": "#8a7a5a",
    "L": "bold #3be86a",
    "a": "bold #f5f0e0",
}
MARK = [
    ("╭─────────────────╮", "wwwwwwwwwwwwwwwwwww"),
    ("│   ⢀⡠⠔⠒⠒⠒⠒⠒⠢⢄⡀   │", "w   bbbbbbbbbbb   w"),
    ("│ ⢀⠎ ┊ ┊ ┊ ┊ ┊ ⠱⡀ │", "w bb t t t t t bb w"),
    ("│ ⡇ ⠈⠢⡀  ┊  ⢀⠔⠁ ⢸ │", "w b aaa  t  aaa b w"),
    ("│ ⢣    ⠈⠢◉⠔⠁    ⡜ │", "w b    aaaaa    b w"),
    ("│  ⠑⠤⣀⣀⣀⣀⣀⣀⣀⣀⠤⠊ ● │", "w  bbbbbbbbbbbb L w"),
    ("╰─────────────────╯", "wwwwwwwwwwwwwwwwwww"),
]


def banner(width: int = 100) -> Group:
    """The mark beside the name, or above it where both don't fit."""
    import pyfiglet

    mark = Text("\n").join(
        Text.assemble(*((ch, MARK_COLORS.get(p, "")) for ch, p in zip(line, paint, strict=True))) for line, paint in MARK
    )
    font = "ansi_shadow" if width >= 64 else "calvin_s"  # the full name doesn't fit on a phone
    art = [ln.rstrip() for ln in pyfiglet.figlet_format("HELM", font=font, width=200).splitlines() if ln.strip()]
    title = Text("\n").join(Text(ln, style=f"bold {c}") for ln, c in zip(art, TITLE_RAMP, strict=False))
    says = Text.assemble(("Changing the world safely", f"bold {INK}"), (f"  ·  v{__version__}", DIM))
    words = Text("commands · policies · approvals · interlocks · audit log", style=DIM)
    if width < 96:
        return Group(mark, Text(""), title, Text(""), says, words)
    head = Table.grid(padding=(0, 3))
    head.add_column(vertical="middle")
    head.add_column(vertical="middle")
    head.add_row(mark, title)
    return Group(head, Text(""), says, words)


# Control characters, apart from tab and newline: in a terminal they are commands, and other people's text has none to give.
CONTROL = dict.fromkeys([*range(9), 11, 12, *range(13, 32), *range(127, 160)])


def clean(v: Any) -> Any:
    """What an API answered, with the control characters taken out of its text."""
    if isinstance(v, str):
        return v.translate(CONTROL)
    if isinstance(v, list):
        return [clean(x) for x in v]
    return {clean(k): clean(x) for k, x in v.items()} if isinstance(v, dict) else v


# -- reading a Helm --
class Unreachable(Exception):
    """Helm didn't answer, or not as it should; the message is for the reader."""


class Server:
    """A running ``helm serve``, over its HTTP API."""

    def __init__(self, url: str, token: str | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = url.rstrip("/")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = httpx.AsyncClient(base_url=self.url, headers=headers, timeout=20, transport=transport)

    async def _call(self, method: str, path: str, **kw: Any) -> Any:
        try:
            r = await self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise Unreachable(f"no answer from {self.url}: {type(e).__name__}") from e
        self._check(r, r.text)
        try:
            return clean(r.json())
        except ValueError as e:
            raise Unreachable(f"{self.url} answered with something that isn't Helm's") from e

    async def get(self, path: str, **params: Any) -> Any:
        return await self._call("GET", path, params={k: v for k, v in params.items() if v is not None})

    def _check(self, r: httpx.Response, body: str) -> None:
        if r.status_code == 401:
            raise Unreachable("this Helm needs its token: set HELM_TOKEN")
        if r.is_redirect:
            raise Unreachable(f"{self.url} sends us on to {r.headers.get('location')}: open that instead")
        if r.is_error:
            try:
                detail = clean(json.loads(body)["detail"])
                if isinstance(detail, list):  # what a request got wrong, a line each
                    detail = "; ".join(f"{e['loc'][-1]}: {e['msg']}" for e in detail)
            except (ValueError, LookupError, TypeError):
                detail = clean(body[:200])
            raise Unreachable(detail if isinstance(detail, str) and detail else f"{r.status_code}: {detail or r.reason_phrase}")

    async def close(self) -> None:
        await self.http.aclose()


# -- small parts --
def dim(s: object) -> Text:
    return Text(str(s), style=DIM)


def heading(s: str) -> Text:
    return Text(s, style=f"bold {ACCENT}")


def moment(iso: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(iso))
    except ValueError:
        return None
    return t.astimezone() if t.tzinfo else t.replace(tzinfo=UTC).astimezone()


def clock(iso: Any) -> str:
    """The time, with the day when it isn't today."""
    t = moment(iso)
    if t is None:
        return ""
    return t.strftime("%H:%M" if t.date() == datetime.now().astimezone().date() else "%b %d %H:%M")


def span(seconds: float) -> str:
    s = max(0, int(seconds))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if s >= size * (2 if unit == "d" else 1):
            return f"{s // size} {unit}"
    return f"{s} s"


def due(iso: Any) -> Text:
    """How long is left to approve it."""
    t = moment(iso)
    if t is None:
        return Text("")
    left = (t - datetime.now(UTC)).total_seconds()
    return Text(f"in {span(left)}", style=WARN if left < 900 else "") if left > 0 else Text("ran out", style=BAD)


def compact(data: Any) -> str:
    return json.dumps(data, default=str, ensure_ascii=False, separators=(", ", ": "))


TIMES = {"at", "created", "updated"}


def cell(column: str, v: Any) -> Text:
    """One value of a row, by its column's name: a person's words stay plain text, never Rich markup."""
    if v is None or v == "" or v == []:
        return Text("")
    if column in ("expires", "left"):
        return due(v)
    if column in TIMES:
        return dim(clock(v) or v)
    if column in ("state", "took_effect"):
        return Text(str(v), style=STATE.get(str(v), DIM))
    if column == "event":
        return Text(str(v), style=STATE.get(str(v), ""))
    if isinstance(v, list) and all(isinstance(x, (str, int)) for x in v):
        return Text(", ".join(map(str, v)))
    return Text(" ".join(v.split()) if isinstance(v, str) else compact(v) if isinstance(v, (dict, list)) else str(v))


def label(column: str) -> str:
    return column.replace("_", " ")


def grid(*rows: tuple[str, RenderableType]) -> Table:
    t = Table.grid(padding=(0, 2))
    t.add_column(style=DIM, no_wrap=True)
    t.add_column(overflow="fold")
    for k, v in rows:
        t.add_row(Text(k), Text(v) if isinstance(v, str) else v)
    return t


def as_json(data: Any) -> Syntax:
    text = json.dumps(data, indent=2, default=str, ensure_ascii=False)
    return Syntax(text, "json", theme="github-dark", background_color=CANVAS, word_wrap=True)


def table(*columns: str) -> Table:
    t = Table(box=box.SIMPLE_HEAD, header_style=f"bold {INK}", border_style=LINE, pad_edge=False)
    for c in columns:
        t.add_column(label(c), overflow="ellipsis", no_wrap=True)
    return t


# -- rows as the tables want them --
def with_on(commands: list[Row]) -> list[Row]:
    """Each command with ``on``, what it acts on as its adapter names it, else its Lattice id; its approvals, when it needs
    any; how long is ``left`` to approve it, while it waits; and whoever has it on hold."""
    return [
        c | {"on": c.get("acts_on") or c["target"], "left": c["expires"] if c["state"] == "pending" else None,
             "approved": f"{len(c['approvals'])} of {c['approvals_needed']}" if c["approvals_needed"] else None,
             "took_effect": (c.get("confirmation") or {}).get("state"),
             "on_hold": ", ".join(h["by"] for h in c.get("holds") or [])}
        for c in commands
    ]


def in_order(policies: list[Row]) -> list[Row]:
    return [p | {"key": f"policy:{p['name']}", "order": i, "action": p["match"]["action"], "target": p["match"]["target"],
                 "interlock": [str(x.get("type")) for x in p["interlocks"]]} for i, p in enumerate(policies, 1)]  # fmt: skip


def as_policies(setups: list[Row]) -> list[Row]:
    """What each site adds, as rows below the policies: its name, and the policies and people it brings."""
    return [s | {"key": f"setup:{s['site']}", "name": f"what {s['site']} adds",
                 "action": [p["name"] for p in s["setup"].get("policies") or []],
                 "approvers": sorted(s["setup"].get("roles") or {})} for s in setups]  # fmt: skip


def newest_first(audit: list[Row]) -> list[Row]:
    return audit[::-1]


# -- one view per kind of row --
def one_line(v: Any) -> str:
    """A value on one line. Text that has lines of its own is quoted, so it can't pass for a line of the console's."""
    return v if isinstance(v, str) and v == " ".join(v.split()) and v else compact(v)


def params_view(params: Row) -> RenderableType:
    """What a command is told, a line each."""
    return grid(*((one_line(k), one_line(v)) for k, v in params.items()))


def command_view(c: Row) -> RenderableType:
    """One command: what it does and to what, who asked and why, who approved, and what happened to it."""
    out: list[RenderableType] = [Text.assemble((str(c["action"]), f"bold {INK}"), "  ", cell("state", c["state"]))]
    out += [Text(str(r), style=STATE.get(str(c["state"]), WARN)) for r in c.get("reasons") or []]
    if seen := c.get("confirmation"):
        words = {"waiting": "checking that it took effect", "confirmed": "confirmed: seen to take effect",
                 "unconfirmed": "not seen to take effect"}[seen["state"]]  # fmt: skip
        out.append(Text(f"{words}{': ' + seen['why'] if seen.get('why') else ''}", style=STATE.get(seen["state"], WARN)))
    for h in c.get("holds") or []:
        what = "this command" if h["command_id"] else h["target"] or f"everything at {h['site']}"
        who = h["by"] + (", who is working on it" if h.get("for_work") else "")
        out.append(Text(f"on hold by {who} ({what})" + (f": {h['reason']}" if h["reason"] else ""), style=WARN))
    if c["state"] == "pending" and (again := c.get("restart")):
        out.append(Text(f"this starts it again ({again['because']}), so whoever approves checks first:", style=WARN))
        out += [Text(f"  {x['says']}", style=WARN) for x in again["checks"]]
    about: list[tuple[str, RenderableType]] = [("target", str(c["target"]))]
    if c.get("call"):  # what its adapter gets, for an action from the catalog
        about.insert(0, ("calls", str(c["call"])))
    if c.get("acts_on"):  # what the adapter found the target to be, such as a Home Assistant entity
        about.insert(0, ("acts on", str(c["acts_on"])))
    out += [Text(""), grid(*about)]
    if c.get("params"):
        out += [Text(""), heading("With"), params_view(c["params"])]
    asked: list[tuple[str, RenderableType]] = [
        ("asked by", Text.assemble(str(c["requested_by"]), (f"  {clock(c['created'])}", DIM))),
        ("why", str(c.get("reason") or "-")),
    ]
    if c.get("owner") and c["owner"] != c["requested_by"]:
        asked.append(("owner now", str(c["owner"])))
    if c.get("case_id"):
        asked.append(("case", str(c["case_id"])))
    out += [Text(""), grid(*asked)]
    policy: list[tuple[str, RenderableType]] = [("policy", str(c.get("policy") or "none")),
                                                ("adapter", str(c.get("adapter") or "none"))]  # fmt: skip
    if c.get("approvals_needed"):
        said = f"{len(c['approvals'])} of {c['approvals_needed']}, from {approvers(c)}"
        policy.append(("approvals", said))
        policy += [("", Text.assemble(str(a["by"]), (f"  {clock(a['at'])}  {a.get('note') or ''}", DIM))) for a in c["approvals"]]
    if c["state"] == "pending":
        policy.append(("runs out", due(c.get("expires"))))
    out += [Text(""), grid(*policy, ("id", str(c["id"])))]
    if c.get("audit"):
        out += [Text(""), heading("What happened")]
        out.append(grid(*((clock(h["at"]), Text.assemble((happened(h), INK), (f"  {h['actor']}", DIM))) for h in c["audit"])))
    if c.get("result"):
        out += [Text(""), heading("Result"), as_json(c["result"])]
    return Group(*out)


def approvers(p: Row) -> str:
    return f"{' or '.join(p['approvers'])}, but never who asked" if p.get("approvers") else "anyone but who asked"


def happened(h: Row) -> str:
    """One audit row in words: what it was, and the reason or name it carries."""
    d = h.get("detail") or {}
    more = d.get("note") or d.get("why") or d.get("error") or d.get("to") or "; ".join(map(str, d.get("reasons") or []))
    what = str(h["event"]).replace("_", " ")
    return f"{what}: {more}" if more else what


def policy_view(p: Row) -> RenderableType:
    """One policy: what it covers, and everything a command must pass under it."""
    n = p.get("approvals") or 0
    rows: list[tuple[str, RenderableType]] = [
        ("covers", f"{p['action']} on {p['target']}"),
        ("approvals", f"{n}, from {approvers(p)}" if n else "none: it runs at once"),
    ]
    if n:
        rows.append(("time to approve", str(p.get("expires"))))
    if p.get("max_per_hour"):
        rows.append(("at most", f"{p['max_per_hour']} an hour on each target"))
    out: list[RenderableType] = [Text(str(p["name"]), style=f"bold {INK}"), Text(""), grid(*rows)]
    if p.get("limits"):
        out += [Text(""), heading("Limits"), grid(*((k, limit_words(v)) for k, v in p["limits"].items()))]
    if p.get("interlocks"):
        out += [Text(""), heading("Interlocks")]
        out.append(
            grid(*((str(x.get("type")), ", ".join(f"{k} {v}" for k, v in x.items() if k != "type")) for x in p["interlocks"]))
        )
    return Group(*out, Text(""), dim("The first policy that covers a command decides. A command that none covers is refused."))


def limit_words(limit: Row) -> str:
    out = [f"{word} {limit[k]:g}" for k, word in (("min", "at least"), ("max", "at most")) if limit.get(k) is not None]
    if limit.get("allowed") is not None:
        out.append(f"one of {', '.join(map(str, limit['allowed']))}")
    if limit.get("required"):
        out.append("required")
    return ", ".join(out) or "any value"


def setup_view(s: Row) -> RenderableType:
    said = grid(("site", str(s["site"])), ("set up by", str(s["by"])), ("at", cell("at", s["at"])))
    return Group(said, Text(""), heading("Adds"), as_json(s["setup"]))


def audit_view(h: Row) -> RenderableType:
    out: list[RenderableType] = [
        Text(happened(h), style=f"bold {INK}"),
        Text(""),
        grid(("row", str(h["seq"])), ("at", cell("at", h["at"])), ("by", str(h["actor"])), ("about", str(h["command_id"])),
             ("hash", str(h["hash"]))),
    ]  # fmt: skip
    if h.get("detail"):
        out += [Text(""), heading("Detail"), as_json(h["detail"])]
    return Group(*out)


# -- the first page --
def many(n: int, one: str, more: str) -> str:
    return f"{n:,} {one if n == 1 else more}"


def chain_words(audit: Row) -> Text:
    if audit.get("ok"):
        return Text(f"unbroken, {many(audit['rows'], 'row', 'rows')}", style=GOOD)
    return Text(f"broken at row {audit.get('broken_at')}: it was edited, or rows are missing", style=BAD)


def attention(health: Row, info: Row, rows: dict[str, list[Row]]) -> list[tuple[str, Text]]:
    """What needs a person, worst first, each with the list to open for it, if one has it. Empty when nothing does."""
    out: list[tuple[str, Text]] = []
    if not info["audit"].get("ok"):
        out.append(("audit", Text.assemble("the audit log is ", chain_words(info["audit"]), style=BAD)))
    if info.get("relay") and not health.get("relay"):
        out.append(("", Text("not connected to Relay: nobody hears about commands", style=BAD)))
    if health.get("detail"):
        out.append(("", Text(str(health["detail"]), style=BAD)))
    today = [c for c in rows["commands"] if (m := moment(c["updated"])) and datetime.now(UTC) - m < timedelta(days=1)]
    for state in ("failed", "blocked"):
        if n := sum(1 for c in today if c["state"] == state):
            out.append(("commands", Text(f"{many(n, 'command', 'commands')} {state} in the last day", style=BAD)))
    if n := sum(1 for c in today if (c.get("confirmation") or {}).get("state") == "unconfirmed"):
        out.append(("commands", Text(f"{many(n, 'command', 'commands')} not seen to take effect in the last day", style=BAD)))
    if on := int(info.get("holds") or 0):
        out.append(("", Text(f"{many(on, 'hold is', 'holds are')} on, so some commands can't run", style=WARN)))
    if n := len(rows["waiting"]):
        out.append(("waiting", Text(many(n, "command waits for approval", "commands wait for approval"), style=WARN)))
    return out


def with_something(columns: Iterable[str], rows: Collection[Row]) -> tuple[str, ...]:
    """The columns that say something in at least one of the rows. All of them when there are no rows."""
    return tuple(c for c in columns if not rows or any(r.get(c) not in (None, "", []) for r in rows))


def looks(todo: Iterable[tuple[str, Text]]) -> list[RenderableType]:
    """What needs a person, a line each. One that a list has is a link to it, in a link's own color."""
    out: list[RenderableType] = []
    for name, says in todo:
        go = Style(meta={"@click": f"app.look({name!r})"}) if name else Style.parse(str(says.style))
        out.append(Text.assemble(("● ", str(says.style)), (says.plain, go)))
    return out or [Text("nothing", style=GOOD)]


def home_view(width: int, health: Row, info: Row, rows: dict[str, list[Row]],
              lists: list[tuple[str, str, tuple[str, ...]]]) -> RenderableType:  # fmt: skip
    """What needs a person, then the first rows of ``lists`` (each a name, a title and the columns to show), then this Helm."""
    out: list[RenderableType] = [heading("Needs a look"), *looks(attention(health, info, rows))]
    for name, title, columns in lists:
        out += [Text(""), Text.assemble((title, f"bold {ACCENT}"), (f"  {len(rows[name])}", DIM))]
        if not rows[name]:
            out.append(dim("nothing"))
            continue
        columns = with_something(columns, rows[name][:5])
        t = table(*columns)
        for r in rows[name][:5]:
            cells = [cell(c, r.get(c)) for c in columns]
            for c, said in zip(columns, cells, strict=True):
                if width < NARROW and c in ("action", "on"):  # the long ones give way, so that the state stays whole
                    said.truncate(max(8, (width - 18) // 2), overflow="ellipsis")
            t.add_row(*cells)
        out.append(t)
        if len(rows[name]) > 5:
            out.append(dim(f"and {len(rows[name]) - 5} more"))
    out += [Text(""), heading("This Helm")]
    facts: list[tuple[str, RenderableType]] = [
        ("audit log", chain_words(info["audit"])),
        ("adapters", ", ".join(info["adapters"]) or "none"),
        ("policies", str(len(info["policies"]))),
        ("Relay", ("connected" if health.get("relay") else "not connected") if info.get("relay") else "off"),
    ]
    if info.get("unsent_events"):
        facts.append(("unsent events", str(info["unsent_events"])))
    return Group(*out, grid(*facts))
