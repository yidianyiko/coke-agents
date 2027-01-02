# Coke product expectations before implementation review

Baseline inspected on 2027-01-02, tracked commit `bfac8c930995c5c44d7e2ff9f85f4401f985e9f6`. This note was written from the project introduction, advertised channel entry points, and terminal help text before opening tests, past audits, or internal reminder code. The terminal help invites users to try “提醒我5分钟后喝水” and “晚安.” These are documented entry points. Their live behavior remains to be verified.

## What a user is hiring Coke to do

Capture an obligation at the moment it occurs, keep the current version while life changes, and surface it where the user can still act. The same conversation can feel like a companion. That helps people speak naturally, and makes confident but unsupported commitments especially costly. Users know the chat thread, the people in it, their local clock, and what they just said. They cannot reasonably know queue order, account keys, model access to history, or the distinction between a stored record and a delivered message.

An explicit request can authorize a private reminder. Quoted instructions, reports of another person's wishes, and tentative plans carry different authority. “改到周五” normally supersedes the preceding plan. “算了” cancels in context. A send during do-not-disturb and a message arriving while a user is asleep are different from a reminder lost during an outage. Users should be able to see which version Coke holds, correct it without guessing an internal term, and discover an unfulfilled promise while it still matters.

Trust is particularly hard to recover after a clear confirmation followed by a silent miss, a canceled action that reappears, a private matter surfacing in a group, or a repeated reminder the user cannot stop.

## Journeys to explore

| User and elapsed time | Journey | Outcome to inspect |
|---|---|---|
| Shift coordinator, three days | Captures a handover, appends the location, moves the time in a second message, then cancels while the first confirmation is in flight | One understandable plan and one final state, with receipts in a usable order |
| Caregiver, repeated over a month | Asks for a daily check-in, skips today, changes future timing, later checks why one reminder is missing | Skip, snooze, completion, pause, and deletion have different effects. A stale reminder cannot impersonate today's action |
| Frequent traveler, two weekends | Asks for one alarm anchored to a destination and another anchored to morning wherever they are. Revises after arrival | Coke exposes the clock and date it used. Recurrence and daylight-saving transitions preserve the intended meaning |
| Group organizer and private user, several weeks | Forwards a colleague's message, quotes an earlier commitment, asks privately about it, then alters the plan from a group | Quoted or forwarded words carry provenance. Identity, authority, and audience follow the user's context |
| User with intermittent connectivity, several days | Repeats a request after no answer. The platform retries the first delivery. Processing resumes after the agreed time | One action when duplication is established. A late real-world reminder is visibly late, and an unresolved commitment remains discoverable |
| Long-term companion user, three months | Makes casual statements alongside actual reminders. A conversation ages, and weeks later a short correction refers to an old subject | The companion can ask for context when needed. Familiar language cannot substitute for explicit authorization or reliable state |
| Off-hours user, during a platform incident | Receives a capture confirmation, then the platform loses delivery for a period. Comes back to ask what happened | Stored, due, dispatched, provider-accepted, and actionable outcomes can diverge. The product gives the user a way to recover |

Pre-mortem hypothesis: users first report “it said it would remind me” after an ordinary delay or channel interruption. The consequential unit is an obligation with a promised outcome, not a model turn. Track the user's words, the confirmation, the active schedule and all its versions, each delivery attempt, and the eventual user-visible result. Compare equivalent actions across ordinary phrasing, message batching, retries, and elapsed time. Preserve ambiguity when two superficially similar messages could mean separate commitments.
