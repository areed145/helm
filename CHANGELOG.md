# Changelog

All notable changes to Helm. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- Starting equipment again takes a second person (areed145/relay#866), where a policy has a `restart`. Unless Helm itself stopped it within the hour, saw it stop, and
  nobody worked on it since, whoever asks and whoever approves each say that everybody is clear and that the cause is known (`checked`), and nobody approves their
  own. After an agent's or a service's request, two people approve. There a hold for work also stops what the equipment is part of and what feeds it, and
  lifting somebody else's takes two people: the first gets `202`. `/actions` and a
  preview take the `case_id` it would be asked for from. `control.hold.override_asked` is new. Without a `restart` nothing changes. Register the
  kinds at the Relay hub again.
- What takes two people to loosen (areed145/relay#748): `second_person` in the config file or a site's setup lists policies. A setup that loosens one, puts
  another before it, or takes it off the list answers `202` and waits until somebody else agrees. `GET /waiting-changes` with `agree` and `turn-down`, and
  the kinds `control.setup_change.*`, are new. Without such a list nothing changes. Register the kinds at the Relay hub again.
- `helm hold-all --by <person> --reason <why>` holds every command (#109), for after the store was put back from a backup.
- The console's project picker shows a project's label where there is one, and its name where there isn't (areed145/relay#798). The file is Relay's, the same in every piece.
- `helm mcp --transport http` takes `--host` (areed145/relay#738), so that agents on other machines can reach it. It doesn't start on an address open to
  others without `http.callers`.
- A caller in `http.callers` can be for exercises only (#103): `exercises: [pad7]`. It may set up, ask for, approve and stop things at those
  sites and nowhere else, and sees only what is there. A hold in an exercise has the site in `only_at` and stops nothing outside it.
- `GET /api/cards?entity=` says what Helm has to show about one thing (#111), as the cards that every piece offers in one shape: the commands that wait for
  approval, what is on hold, and the commands before.
- `POST /commands` takes `exercise: true` and answers `403` unless the target is part of an exercise (#103).
- A setup's `namespace` is a name as Lattice has them, and what is real in Lattice is real whatever an exercise's namespace answers (#103).
- `control.*.command.requested` says who asked, `requested_by`, and whether their own approval counts, `own_approval` (#99), so that Dispatch
  can page somebody else to approve it. Register the kinds at the Relay hub again.
- One project at a time (areed145/relay#553). Where one Helm acts in several, `N` in the console picks one, or all of them, from a line at the top
  of each tab. It opens on the node's own, and says when a command waits for approval in another that is real. `GET /api/projects` and the
  MCP tool `list_projects` list them, and commands, holds, the audit log, policies and setups take `project=`. A preview's audit row says the
  `site` its target is at.
- Somebody made up for an exercise can't act on what is real (areed145/relay#493). A command they ask for there is `blocked`, and they
  can't approve, reject, hold, lift or be given one. Whoever signed in, or has a role in the config file or at a real site, may do both.
- A command and a hold say whether they are an exercise's (#95): `exercise` in `GET /commands`, `GET /commands/{id}`, `GET /holds` and the MCP
  tools, so that a screen can keep a made-up one apart from a real one.
- A setup can say that its project isn't real (areed145/relay#455): `exercise: true`. It needs a namespace that nothing real is in, and its
  routes may name only adapters that the node's file marks `exercise: true`, so a made-up command can't reach a real device.
- A site's setup says which project the site is part of (areed145/relay#452): `namespace`, the Lattice namespace with its things, and
  `place`, what the site itself is there. Helm finds a target in whichever namespace has it, and refuses one that two have. The config
  file's policies and routes are for the node's own project only, so what a house allows is never allowed at an oilfield beside it.
- An event about a command says which `site` its target is at, when Helm knows. Relay's subject names only where Helm runs.
- A [catalog](docs/explanation/catalog.md) of actions by Lattice interface (areed145/relay#81): `lockable.lock` or `switchable.turn_on`, with
  typed values, what must be so first, what shows that it worked and the adapter's action that carries it out. `GET /api/catalog`, the MCP
  tool `catalog` and `helm catalog` list them, for one target too, and `POST /commands/preview` takes them. An action an interface doesn't
  have is refused with those it has.
- `POST /commands` takes the catalog's actions (areed145/relay#81). Everything is checked at the request and again before the command runs,
  also whether the catalog and Lattice still say the same. A command has its adapter's action in `call`, and so do its `requested` and
  `started` events; register the kinds at the Relay hub again. `GET /actions` lists actions by their catalog name. A rate limit counts both.
- `GET /api/measures` and the MCP tool `get_measures` say how the commands of the last days went: how many are in each state, how many
  were seen to work, and how long approval took (#62).
- A waiting command says how it stands (#73): `checks` on `GET /commands/{id}` and `get_command` has the limits, rate and interlocks it is
  checked for, and what would stop it now. `refuses` on `GET /commands/{id}?by=` says why whoever asks couldn't approve or reject it. An
  interlock can say what it looks at with `says()`.
- `POST /commands` takes a `key` (areed145/relay#225). Whoever loses the answer can ask again with the same one, and gets the command they
  already have, so nothing is switched twice. `GET /commands?key=` says whether it was heard without asking again.
- A command can be confirmed by a value that is near enough (areed145/relay#348): `confirm.tolerance` on a policy says how far off a number
  may be, and `confirm.param` takes what to look for from the command. A choke asked for 40 % that reads 39.8 took effect. Without
  `tolerance` a value still has to be exact.
- A thermostat can be asked for a temperature (#51). `GET /actions` and `actions_for` say which values an action needs in `params`, each
  with its lowest and highest by the equipment and the policy both, its step, its unit and what it is now. The Home Assistant adapter
  reads those from the thermostat. `climate.set_temperature` is confirmed when the thermostat shows the temperature in its attributes, and
  refused when it doesn't fit the mode the thermostat is in, also when that changed while the command waited.
- A hold on equipment can be for work on it: `for_work` on `POST /holds` (areed145/relay#345). It covers what is part of the equipment in
  Lattice, and only whoever placed it lifts it. Someone else who may approve needs `override`, and the new event
  `control.hold.overridden` says whose it was. Not knowing what a target is part of counts as held. Register the kinds at the
  Relay hub again.

### Changed

- The roadmap page leaves what runs at the lake to Relay's roadmap, which keeps it for every piece (areed145/relay#653).
- What checks a person's sign-in is now `id_token.py`, the same file in every piece, copied from Relay's developer kit (areed145/relay#416).
  Who gets in, and what they may do, is as before.
- The review check on a pull request fails when nothing was reviewed, and the drills job runs every drill in Relay's `drill/`
  (areed145/relay#406). It prints how the review ended, in the review's own words (areed145/relay#419), and warns about one that only
  skimmed.
- The files every piece's terminal console shares are Relay's latest: a console can open with a person's own sign-in
  (areed145/relay#368). Nothing here uses it yet.
- What a site's setup adds is for that site only (areed145/relay#342). Its policies and routes fit targets that Lattice has there, and its
  roles count there: someone who approves at one site no longer does at the next. A target whose site can't be told is refused where a site's
  rule could decide. `match.site` and roles such as `owner@hewie` say the same in the config file and under `sign_in.roles`. A command says
  its `site`. A waiting command that another policy decides now, with other approvals, is
  blocked. **Before upgrading,** a node with a setup needs `lattice` in its config file, unless the setup is
  for its own site and nothing here knows of another, Relay included. Where people sign in, map a group that is for one site to `role@site`.
- `helm mcp` and `helm preview` connect to Relay, so they can tell which sites are heard.
- The files every piece's terminal console shares are Relay's latest: a console can have the browser keep a line of text
  (areed145/relay#339). Nothing here uses it yet.
- A command may only have the params its policy names under `limits`; any other is refused with the reason (#27). Before, a param nobody
  named went to the equipment unseen: `target_temp_high` got around a limit on `temperature`. **Before upgrading,** name every param your
  commands send, such as `limits: {brightness_pct: {}}`, which allows any value.
- The project pages say what is built and what is installed at the lake house (areed145/relay#290).
- The terminal console's Home starts with what needs a look, without the banner, and a click or tap on a line opens the tab that has its
  rows. Commands not seen to take effect come before the holds (#44).
- The terminal console has 4 tabs instead of 6: Home, Commands, Policies and Audit log. Commands lists what waits for approval first,
  and `w` shows only that. Policies has what each site adds. A column that is empty in every row is left out. `--tab` and addresses
  with the old names open the tab that has their rows now (#41).
- Only someone who could approve a command can reject it: a person with one of the policy's `approvers` roles who didn't ask for it
  and hasn't had it handed to them (#16). With no `approvers`, that is anyone else. Its owner can still cancel it, and anyone can put it on hold. **Before upgrading,** update Conn, so that people can pause.
- A rejection needs its reason: `POST /commands/{id}/reject` with an empty `note` is refused with `409` (#35). **Before upgrading,** update Conn, whose phone page rejected without asking why.

### Fixed

- The automatic review of a pull request waits for the agents it starts, and no longer ends with nothing reviewed (areed145/relay#427).
- A project whose things are in two hierarchies of Lattice, such as equipment and routes, had every command refused beside the node's own project (#92).
  A site's setup says which one leads up to it, `hierarchy`. Sending a setup that needs one and doesn't say it warns, as does one whose site
  Lattice doesn't have by that name, and a refusal repeats what Lattice said.
- A command that was running when Helm stopped no longer stays `running` for good (#72). It fails within two minutes of the next start, with a
  reason that says nobody knows whether the equipment acted, in the audit log too. Helm doesn't run it again.
- Two spellings of a name no longer count as two people (#76). `Dana` could approve what `dana` had asked for, or approve a second time,
  where people don't sign in, and could become the owner of a command that `dana` had approved.
- When Helm refuses its config, the error names the setting and no longer repeats its value, which can be a token (#79).
- Helm doesn't start when the config file it was given isn't there (areed145/relay#422). It ran on its defaults, without the token the
  file asks for. The image names `/etc/helm/helm.yaml`: to run it without a file, set `HELM_CONFIG` to nothing.
- Two Helms on one Postgres keep one audit chain (#68). Both could add an entry after the same one, and `/audit/verify` then said the
  log was changed.
- A hold on a thing follows it when Lattice merges it into another (#67). A command to the id it became was not held. While an entity is on
  hold and Lattice doesn't answer, every command is held, as with a hold on a site.
- A command that waited while its route changed is blocked, and has to be asked for again (#66). An approval still sent it to the adapter it
  had when it was asked for.
- Every Helm on one database goes by a site's setup as it is now (#65). A running `helm mcp` kept the policies it started with, so after
  `helm serve` was given a stricter setup, or had one taken away, an agent could still run what the old one allowed.
- `max_per_hour` counts from when a command ran, not from when it was asked for (#64). One that waited long for its approval was not
  counted, so another could run right after it.
- Helm won't start with a secret such as `"p-${NAME}"` or `"${NAME:-}"` (areed145/relay#231). A variable has to be the whole
  value: with anything around it, the text in the file was taken as the secret. `nats.password` and `nats.token` read
  the environment too (areed145/relay#227), and one whose variable isn't set is an error.
- `NaN` no longer passes a `min` and a `max` (#27).
- Four ways to a wrong or missing word on whether a command took effect (#39). A Helm that was down for long gives Relay its 5 minutes
  to answer. An old state that is only said again is no proof, with a Relay that says when a value `changed` (areed145/relay#320).
  A site's clock that differs is reckoned with, from the time in Home Assistant's answer, and named in `why` when nobody could tell
  Helm by how much. A time that can't be read no longer stops the look at other commands.
- An empty `HELM_TOKEN`, such as a blank line in an env file, no longer turns off the `http.token` in the config file and leaves the API open (areed145/relay#220). With no token in the file, Helm runs open as before.
- A command to Home Assistant can't be pointed away from its target or action (#25). Params with an `entity_id`, `device_id`, `area_id`,
  `floor_id` or `label_id` replaced the target or added to it, and an action with a `/` led to another service, so a
  command could act on something its policy, approval and audit row didn't name. Both are refused now.
- Helm says when its events are refused (#22). Its own kinds ship in the package (`src/helm/kinds/control.yaml`, moved
  from `examples/kinds/`), every event is checked against them, and they win over the same ones in `relay.kinds`, so a
  folder left from an older version can't make Helm refuse its own events. An event its check refuses is counted as
  `refused_events` in `/api/info`, turns `ok` false in `/healthz`, and is tried again at the next start. It goes out
  with the time it happened, as does one that waited for Relay. **Before upgrading,** take `examples/kinds` out of
  `relay.kinds`: that folder is gone, and Helm doesn't start with a folder that isn't there.
- A command runs at most once, also with several Helms on one Postgres. Approvals that arrived together could run it twice, and a reject or cancel while Helm was checking it again was lost. An approval window that closes during those checks now stops the command too (#17).
- Agents and services can't approve or reject a command, whatever its policy says. Before, a policy with no `approvers` let `agent:seer` approve over HTTP (areed145/relay#111).
- VS Code picks this folder's own `.venv`: the dev kit no longer sets `python.defaultInterpreterPath` to `${workspaceFolder}/...`, which reported an invalid interpreter in the multi-root workspace, and the dev container writes `/workspaces/ops-os.code-workspace` (areed145/relay#133).

### Added

- [The safety line](docs/explanation/safety.md): what Helm never replaces, what never gets a route, and what has to be true before it
  writes at a work site (areed145/relay#24).
- `GET /actions?target=` and the MCP tool `actions_for` list what can be asked of one entity, each with the approvals it needs, what
  would stop it, whether your own approval would count and what is expected after (areed145/relay#33). An adapter offers them with an optional `offers`; the Home Assistant
  one offers what switches the entity.
- `own_approval` in a policy lists the targets where the requester's own approval counts, for a person with one of the policy's
  `approvers` roles (#37). Empty by default. It doesn't lift a hold someone else put on their command. A command and a preview say it as `own_approval`.
- Whether a command took effect (areed145/relay#56). After its adapter succeeds, Helm watches the target's last value on Relay
  for what the command should have caused, and records `confirmed` or `unconfirmed` in the command's `confirmation`, in the
  audit log and on Relay as `control.command.confirmed` or `.unconfirmed`. It never sends the command again. The Home
  Assistant adapter knows what to expect of lights, switches, fans, locks, covers and valves, and a policy's `confirm` can name
  another component, allow longer than 30 seconds, or turn it off. A preview and a command say what is `expected`. **When
  upgrading,** register the two kinds at the hub.
- Holds (areed145/relay#69). `POST /holds` stops one waiting command, every command to an entity, or every command at a
  site. Any person may call one, and it needs no reason; agents and services can't. A held command can't be approved or
  run, its approval window keeps running, and a new command to a held entity or site is blocked. `POST /holds/{id}/lift`
  takes a reason and someone who may approve, and runs nothing by itself. Commands list their `holds`, both changes are in
  the audit log, and Relay hears `control.hold.placed` and `control.hold.lifted`. **When upgrading,** register the two
  kinds at the hub, and upgrade every Helm that shares a database together: an older one runs what is on hold.

- `0` in the terminal console goes to another piece's, in the same browser tab, once `OPS_OS_LINKS` says where the pieces are
  (areed145/relay#193, #31). A phone's key bar has a button for it.
- A terminal console: `helm` with no command, and in the browser at `/`, on a computer or a phone. It shows what waits for approval, commands, policies, what each site adds and the audit log. It only shows things: nothing in it asks for or decides a command. The web page moves to `/web`. `http.console`, `http.console_sign_in` and `http.consoles` set how it is served (#29).
- A new Home Assistant device needs no change to Helm's file (#23, areed145/relay#20). With `site` on a `homeassistant`
  adapter, a target's entity is read from its `ha_entity` identifier in Lattice, and `entities` is only an override. A
  target Lattice doesn't know, has at another house, or shares with another id is refused. Without `site` nothing
  changes. A command has the entity as `acts_on`, also in the audit log, and fails without acting if it changed between
  the request and the run.
- A site is set up over the API, without a restart (areed145/relay#115). `PUT /api/setups/{site}` takes its policies,
  routes and roles in the config file's own shape and replaces what it had; the same one again changes nothing, and
  `dry_run` only checks. A setup's policies come after what is already there, so they can't loosen it. It always takes
  a caller with its own token and `may: [setup]`, on an open node too, and never an agent. Each change is in the audit
  log in full, and on Relay as `control.setup.changed` or `control.setup.removed`.

- A waiting command can be reassigned to another person (`POST /commands/{id}/reassign`), so it moves with a Dispatch handover (areed145/relay#50). Commands have an `owner`, who can cancel them, and `GET /commands?owner=` lists theirs. Who asked never changes, and nobody who has owned a command can approve it. It is audited and published as `control.command.reassigned`.
- Helm knows who is calling. `http.callers` gives each agent and service its own token, and `sign_in` accepts a person's OpenID Connect sign-in, such as Pocket ID's, with roles from their groups. A verified caller can't act as anyone else, and `GET /api/me` says who Helm thinks is asking. Both are off by default (areed145/relay#35, areed145/relay#80).
- The `site_reachable` interlock: a command to equipment at a site Relay's hub can't hear is blocked, at request and again before it runs. The target's site comes from Lattice (the new `lattice` config) or from the policy (areed145/relay#102).
- The shared developer kit's work tracking: bug and gap issue forms, a pull request template that links its issue, a Triage workflow that keeps the `needs triage` label honest, a Drills workflow that runs the five drills in `relay/drill/` against each change, and a shorter "Working here" section in `CLAUDE.md`.

### Changed

- Over MCP every caller is recorded as an agent: a name without a prefix gets `agent:`.
- The roadmap names Pocket ID as the source of roles at home, not Authentik (relay#35).
- Commands follow the correlation rule (Ops OS #12): a request from a case keeps the case's correlation, and one that
  nothing caused starts a chain from its `requested` event, so every later event carries it.
- Outbox events keep the envelope id they were written with, so a re-send after an outage is stored once.
- Command events name their causation, the message that directly caused each one (`POST /commands` takes
  `causation`; `started` names the request or last approval, the outcome names `started`). It is stored in a new
  `causation` column of `helm_events` and sent in the envelope once relay-bus has the field.
