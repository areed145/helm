# 6. Starting equipment again

Accepted January 2027. Issue: [areed145/relay#866](https://github.com/areed145/relay/issues/866).

## Context

Locking and tagging out has three rules that one approval doesn't give: each person's own lock, nothing energized while a lock is on, and
somebody else who looks before the equipment is started. Helm had [holds for work](0004-hold-for-work.md), which one approver could lift for
somebody else and which said nothing of what feeds the equipment. It treated a start after a trip like any other.

## Decision

- **`restart` is a part of a policy,** and off without it. One setting turns on the checks, the second person, the holds that cover what feeds
  the equipment and the two people who lift somebody else's. They are one practice, and half of it would look like all of it.
- **A start is ordinary only when Helm knows so.** It knows what it did itself, and only when it saw the equipment stop because of it. Else
  one person could press Stop after a trip, and then Start. After an hour, or with anything in doubt, it is a start again.
- **Each person says what they checked.** One tick by one person would be that person's alone. The words are the site's own.
- **An agent can ask, and its word on who is at the equipment counts for nothing.** So two people look.
- **What feeds a thing is named by relation.** Lattice's `impact` is wider: it has what trips a thing and what it is exposed to.
- **Not knowing what feeds it stops the start,** as not knowing what it is part of does.

## What it costs

- Lattice is asked for more before each such start while somebody works anywhere, and while it is away nothing is started.
- Within that hour, somebody who starts it by hand and a trip after that aren't noticed. A policy can leave `ordinary_after` out.
- A start after somebody stopped the equipment by hand takes two people too, since Helm didn't see that stop as one.
- A policy that matches stops as well as starts asks two people to stop. The docs say to split it.

## Not chosen

- **Reading the trip from Relay or Sigint.** A missed or late event would make a restart look ordinary.
- **A hold placed by itself after a trip.** Nobody would own it, and lifting it would come to mean nothing.
- **Calling a hold a lock.** It still isolates nothing, and it isn't one.
