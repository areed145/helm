# The catalog

An adapter's actions are in its own words: Home Assistant has `light.turn_on`, `switch.turn_on` and `fan.turn_on` for one and the same wish.
The catalog has one action for each thing a Lattice [interface](https://areed145.github.io/lattice/explanation/ontology/#interfaces) can be told
to do: `switchable.turn_on`, `lockable.lock`. It means the same at every house and in every field.

A command can be asked for by either name. By the catalog's, whoever asks needs to know nothing about the system the thing is on.

```yaml
catalog:
  lockable:                                   # an interface in Lattice's ontology
    label: Can be locked
    actions:
      lock:                                   # asked for as lockable.lock
        label: Lock
        needs: [{signal: locked, is: [unlocked, locked]}]
        confirm: {signal: locked, value: locked}
        calls: [{action: lock.lock}]
  adjustable:
    actions:
      set_position:
        params: {percent: {type: number, min: 0, max: 100, unit: "%"}}
        confirm: {signal: position, param: percent, tolerance: 1}
        calls: [{action: choke.set}]
```

Lattice says which interfaces a thing has, and which reading gives each signal. Helm says the rest:

| Key | Says |
|---|---|
| `params` | The values it takes, sent to the adapter under the same names. `type` is `number`, `integer`, `text` or `boolean`; `min`, `max`, `allowed`, `unit` and `label` are optional. A value is required unless `required: false` |
| `needs` | What has to be so first: a `signal`, and the values it may have. It is read from Relay. It binds only this name: `lock.lock`, asked for in the adapter's words, is checked by its policy alone |
| `confirm` | What shows that it worked: a `signal` at a `value`, or at what a `param` was given, give or take `tolerance`. Without it, Helm goes by what the adapter expects, and so it does for a thermostat, whose temperature is an attribute and no signal. If a value can turn the effect around, as a brightness of 0 does, keep it out with `min` |
| `calls` | The adapter's action that carries it out. The first whose `where` fits the thing's attributes in Lattice is taken |

## What is checked

A preview and a request check all of this. The moment just before the command runs it is checked again, apart from the dry run, which is the
adapter's own to repeat:

1. **The action is there.** `lockable.open` is refused with what `lockable` does have.
2. **It is for this thing.** The target has the interface in Lattice now, and one of the calls fits it.
3. **Its values** are of the right type and within the catalog's range.
4. **What it needs is so.** A signal counts only while Relay calls its last value `good`. One that is missing, old, from a source that is
   away, or can't be read counts as no.
5. **Everything that is checked for the call:** the policy with its limits, interlocks and rate, holds, and the adapter's dry run.

The command keeps both names: `action` is what was asked for, and `call` what its adapter gets. The audit log and the `requested` and `started`
events have both. If the catalog, the thing's interfaces or its call change while a command waits for approval, the command is blocked, and
whoever asked has to ask again.

The rate limit counts both names as one: `light.turn_on` and `switchable.turn_on` on the same light share it.

[`GET /actions`](../reference/api.md), which Conn's buttons come from, lists a thing's actions by their catalog name when they have one, with the values
they can't do without, each within what the catalog, the policy and the equipment all allow. An action that needs a free text is left out there.
While Lattice is away it lists the adapter's own, and one whose catalog action `needs` something is refused there.

A policy's own `confirm` with a `component` goes before the catalog's, and `confirm: false` still means that nothing is looked for.

## Policies go by either name

A policy or a route fits a catalog action by its own name or by that of its call. A policy for `lock.*` decides for `lockable.lock` on a
lock, and a wide one further down can't let it through by its other name. A policy can also be written for `lockable.*`. It decides for
catalog actions only: `lock.lock` asked for by that name still needs a policy that fits `lock.lock`
([decision 5](decisions/0005-actions-by-interface.md)).

The first that fits decides here too, so a loose policy for `lockable.*` before a strict one for `lock.*` wins.

## Naming an interface

Everything that starts with an interface's name is the catalog's to answer. So an interface can't be called what an adapter's own actions
start with: with one called `valve`, `valve.open_valve` would no longer reach Home Assistant. Helm doesn't start with a name that the
`homeassistant` adapter uses, or that the catalog itself calls. It can't tell for a Home Assistant integration that isn't in its list, the `log` adapter,
or a plug-in that doesn't [declare its `domains`](../how-to/write-an-adapter.md). Name an interface for what can be done to a thing,
`lockable` or `adjustable`, and it won't meet one.
