# Console

`helm serve` serves Helm's terminal console in the browser at `/`: open `http://<host>:8102/` on a computer or a phone. The
same console opens in a shell with `helm` (see [Command line](cli.md)). It reads Helm over its HTTP API.

**It only shows things.** Nothing in it asks for, approves, rejects, cancels or reassigns a command. Commands are approved
through [Conn](https://areed145.github.io/conn/) or the [HTTP API](api.md).

![Commands, those that wait for approval first, with the highlighted one in full](../assets/terminal-commands.png)

| Tab | Key | Shows |
|---|---|---|
| Home | `1` | What needs a look (a broken audit log, Relay away, refused events, commands that failed or were blocked in the last day, holds that are on, commands that wait), then the first waiting and newest commands, and this Helm's adapters |
| Commands | `2` | The commands that wait for approval, who has them on hold and how long is left, then the newest 200 in every state, why any was blocked, rejected or failed, and whether it was seen to take effect |
| Policies | `3` | The [policies](../explanation/policies.md) in the order they decide, with their limits and interlocks, then what each site [adds to this node](../how-to/set-up-a-site.md) |
| Audit log | `4` | The newest 200 rows of the [audit log](../explanation/audit.md) |

A click or tap on a line under **Needs a look** opens the tab that has its rows.

The highlighted row is shown in full below its table. For a command that is what it acts on and with what, who asked and why,
its policy and approvals, and every audit row about it. `on` is what the adapter found the target to be, such as a Home
Assistant entity, or else its Lattice id.

| Key | Does |
|---|---|
| `[` `]` | The tab before, the tab after |
| `↑` `↓`, `tab` | Move; to the detail, to scroll it, and back |
| `/`, `esc` | Show only rows with these words; clear that |
| `w` | On Commands: show only those that wait for approval, and all of them again |
| `N` | Another project, or all of them, where this Helm [has several](#projects) |
| `0` | Go to another piece of Ops OS, once `OPS_OS_LINKS` [says where they are](https://areed145.github.io/relay/reference/console/#going-to-another-piece) |
| `r`, `?`, `q` | Refresh, show the keys, quit |

A column that is empty in every row isn't shown. Lists are read again every 5 seconds. Helm checks its whole audit log each time it is asked how it is, so Home asks once a
minute; `r` asks at once.

## Projects

Where one Helm acts in several [projects](https://areed145.github.io/relay/ops-os/projects/), each tab shows one of them, and the line
at its top says which. `N`, or a tap on that line, lists them all with how many commands wait for approval in each. The console
always opens on the node's own project. While you look at another, the line says so when a command waits in one that is real; an
exercise doesn't call, but its count is in the list. The config file's policies are the own project's. What Helm can't place, such as
a command to a thing that Lattice doesn't know, is there too. With one project there is no line and no key.

## In the browser

- **Addresses.** Each tab has its own (`/#commands`), for bookmarks and links. A reload comes back to it. The tabs there used to be still
  work: `/#waiting` opens Commands with only those that wait, and `/#setups` opens Policies.
- **Times** are in the browser's time zone.
- **On a phone,** tap a tab, a row or a key in the footer, and swipe to scroll. The bar at the bottom has the keys a phone
  lacks. `?fontsize=11` in the address fits more on the screen.
- **Sign-in.** When Helm has a `HELM_TOKEN`, the page asks for it once and stays signed in for 30 days.
- **Open to anyone.** `http.console_sign_in: false` skips that, for a network where everyone may look, and so does having no
  token at all. The API still asks for the token.
- **Without a shared token,** when `sign_in` or `http.callers` is set, the console has nothing to read with. It isn't served
  and `/` goes to the web page.
- **Behind a proxy,** pass WebSockets and the `Host` header on.

![The console on a phone](../assets/terminal-phone.png){ width="320" }

`http.consoles` limits how many can be open at once, and `http.console: false` turns the served console off (see
[Configuration](configuration.md)).

## The web page

The web page is at `/web`. It only shows things too. It asks for the token once and keeps it in the browser.
