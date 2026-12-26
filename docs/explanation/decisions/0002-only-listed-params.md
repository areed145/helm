# 2. A command has only the params its policy lists

Accepted December 2026. Issue: [#27](https://github.com/areed145/helm/issues/27).

## Context

A policy's `limits` capped the params it named, and any other went to the equipment unseen. A limit on `temperature` didn't stop
`climate.set_temperature` with `target_temp_high`. Some Home Assistant services take more things to act on in a param of their own, such as
`media_player.join` with `group_members`, so a command could act on what its policy, approval and audit row didn't name.

## Decision

- **`limits` is the list.** A param that isn't there is refused, with the reason. A policy without `limits` allows none.
- **`{}` allows any value** of one param, so saying "I looked at this one" takes one word.
- **There is no way to allow all params.** Name them.
- It holds for every adapter, at request time and again before the command runs, like every limit.

## What it costs

A policy has to be written with the params in mind, and one that was too short blocks a command that ran before. The reason names the param.
Nothing that switches equipment was installed yet when this was decided, so it was the cheapest time.

## Not chosen

- **Refuse only where a policy has `limits`.** The policy without them is the one where nobody thought about params.
- **A separate `params` list.** Two lists to keep the same.
- **Known-bad params, per service.** Home Assistant's services change, and an integration can add its own.
