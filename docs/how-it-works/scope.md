# Principle and scope

!!! abstract "The guiding principle"
    **Helm owns changing the world safely: approvals, interlocks, limits and a record of every command.** **It owns
    nothing about deciding to change it.**

If a change makes commands safer, more accountable or able to reach another kind of equipment, it belongs in Helm.
If it decides *whether* something should change, it belongs to whoever is deciding.

## Deciding where something goes

Ask these in order. The first "yes" decides.

1. **Is it about what a thing is or how things connect?** Lattice. A command's target is a Lattice id.
2. **Is it a judgment that something is wrong, or what will happen next?** Sigint.
3. **Is it deciding who does what, by when?** Dispatch. A process step can *request* a command.
4. **Is it reasoning about what to do?** Seer, or a person. Seer can preview and request, never approve.
5. **Is it getting a message there?** Relay, which Helm uses as its transport and to publish its events.
6. **Is it about carrying out a change safely** (policies, approvals, limits, interlocks, dry runs, adapters,
   audit)? **It belongs in Helm.**

A shorter test: *if it would matter even when the decision was right, it's Helm's.*

## Outside Helm

| Belongs elsewhere | Where |
|---|---|
| Deciding the porch light should be on | Whoever decides: a person, a Dispatch step, Seer |
| Noticing the freezer is warming | Sigint |
| The case that tracks the fix | Dispatch |
| Reading equipment state | Relay's bridges carry it; the time series store keeps it |
| Who someone is and which roles they hold | The shared sign-in |

Relay's bridges translate and never write to equipment. Anything that writes goes through Helm.
