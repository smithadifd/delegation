---
name: work
kind: personal
version: 0.2.0
description: >
  Work one ledger item from its resume card to a closed outcome through the
  loop-only ledger writer: pick up the item, brief the builder, run a
  fresh-context review, merge only under an item-local election, and close.
  Each external action has a deterministic write-ahead operation key. Use when
  the user says "work <item>", "pick up <item>", or "resume <item>" for one
  item already in the local ledger. NOT for markdown-queue items or multi-item
  session closure.
---

# work

`work <item>` advances one ledger item. The card is the human-facing projection;
workflow phase and authority come only from `loop.*` events written by
`skills/_lib/ledger/loop.py`, plus elections recorded on this item. Generic
`item.state`, `item.note`, and `item.linked` events are never workflow
authority.

This skill writes only ledger events and an optional `*.card.md` projection. It
never writes wave-current.md or needs-you.md and never loads session-handoff.

## Setup

```sh
export LEDGER_DB=<path>
export LEDGER_HARNESS=<harness>
export LEDGER_AGENT=<seat> LEDGER_MODEL=<model> LEDGER_SESSION=<session>
W=~/claude-toolkit/skills/work/work_loop.py
```

For unattended tests or automation, `WORK_RUNNER=<executable>` receives
`<action> <item>` and the card JSON on stdin. Actions are `build`, `review`,
`merge`, `pr`, and `review-state`; each prints one JSON object. The review card
includes `review_head`, and the merge card includes `merge_head`; both are the
exact commit the external command must act on. No test may use network, a real
GitHub command, or real Discord.

Every command prints one envelope: `{"ok": true, "data": ...}` or
`{"ok": false, "error": "..."}`. Exit codes: 0 success, 2 usage, 3 refusal,
4 out of phase.

## Read and advance

```sh
python3 $W next <item>
python3 $W run <item> [--merge-scope <scope>] [--card-md <item.card.md>]
```

`next` is read-only. `run` advances helper-owned steps and stops at fresh work
that a session must perform when `WORK_RUNNER` is unset. Before returning
`build`, `review`, or `merge`, `run` atomically claims the corresponding
`loop.intent`; a concurrent invocation holds. A resumed invocation reconciles
external state or holds instead of returning the started step again. Record the
result only after the external action completes.

| step | meaning |
|---|---|
| `claim` | install `loop.managed` and project `claimed` for readers |
| `build` | build intent exists; brief the builder and open/update the DRAFT PR |
| `review` | review intent exists; use a fresh-context adversarial reviewer |
| `ask-merge` / `decide` | create or await one loop-owned merge decision |
| `merge` | merge intent exists under an item-local elected authority |
| `close` | merge completion exists; write `loop.closed` |
| `hold` | stop; an unfinished effect or missing authority must not be retried |
| `done` | `loop.closed` is present |
| `refused` | event history is not a valid loop state |

The helper ignores projected status, generic notes, and generic links when it
chooses a step. A generic writer therefore cannot close, reopen, build, review,
link a PR, merge, suppress a ping, or manufacture an outcome for a managed
item.

## Build

Brief the existing `builder` agent for this item using the existing
orchestration brief shape and review rails. Require a DRAFT PR and prohibit the
builder from merging. `run` has already written the deterministic build intent.
After the builder returns:

```sh
python3 $W record <item> built --pr <url>
```

The build completion carries the PR target. Cards project that completion as the
PR link; generic `item.linked rel=pr` writes are refused after management. The
intent records the PR target and head visible before dispatch. Resume reconciles
only when the current PR is new or its head moved after that evidence. An
unchanged pre-existing PR cannot prove the builder ran, so the item holds. A
successful runner response, including one that intentionally leaves the head
unchanged, is recorded immediately without another builder call.

## Review

`run` next writes a review intent after fetching the PR head and returns
`review`. Give a fresh-context reviewer that exact head, the PR, card, and
original brief. Record its actual verdict and the head it reviewed:

```sh
python3 $W record <item> reviewed --verdict pass --head <commit>
python3 $W record <item> reviewed --verdict changes --head <commit>
```

The recorded head must equal the head captured in the review intent. The loop
completion records that head even if the PR advances while review runs. A
free-text pass note and `WORK_REVIEW_STATE` are not authority. `changes` creates
a new, deterministically keyed build round. Merge requires the latest loop
review to be `pass` on the PR's current head.

## Merge authority and merge

Authority is the newest accepted `decision.elected` on this item. Accepted
scopes are `merge`, `merge:<item>`, and an explicitly supplied standing scope.
A scope naming another item is refused; an election stored on another item is
never read.

Without authority, the helper appends one deterministic `decision.asked`,
writes the decision and ping intents, sends at most one ping, waits no more than
15 minutes from the ask timestamp, and applies the safe `hold` default through
a loop-only decision completion. Resume does not create or ping a second ask.

With authority, `run` writes the merge intent before returning `merge` in
session mode. Merge exactly the head recorded by the passing review, through
`scripts/merge-pr.sh`, which pins that head and merges only through the review
gate (both model families' review records, read from the ledger `LEDGER_DB`
names):

```sh
~/claude-toolkit/scripts/merge-pr.sh <url> <reviewed-commit> --items <ids>
python3 $W record <item> merged --pr <url> [--outcome "<one line>"]
```

`<url>` is the full PR URL, `<reviewed-commit>` the full 40-hex sha the passing
review recorded, and `<ids>` the ledger item ids this merge closes, comma
separated; `--items` is required. A loop-managed item stays open
(`items_loop_managed`) for `close` below. Never merge any other way. If the
script exits non-zero, do not record `merged`; PR state is reconciled as below.

In runner mode the card includes `merge_head` and `operation_key`; the runner
merges through the same `scripts/merge-pr.sh` form with `merge_head` as the
sha. A crash after merge is reconciled by
reading PR state in either mode. If a read is stale and still says unmerged, the
loop holds and reads again on a later invocation; it never calls or directs a
second merge.

## Close

```sh
python3 $W record <item> close --outcome "<what shipped>" --card-md <item.card.md>
```

Close requires all three:

1. current merge authority elected on this item;
2. a loop-only merge completion linked to its write-ahead intent;
3. PR state reporting the loop's PR merged.

It writes `loop.closed`, whose payload carries the merge completion and outcome.
The ledger projects that event as status `closed`. Generic `item.state closed`
is refused for a managed item. `--card-md` accepts only a real `*.card.md`
destination and refuses a symlink to any other file.

When the item's PRs merged outside the loop and its claim holder is gone,
`record close` cannot run. Close it with:

```sh
python3 $W reconcile-merged <item> --pr <full PR URL> [--pr <url> ...] --reason "<why>"
```

It needs `LEDGER_AGENT`, an elected merge decision on the item, no other
holder's live claim (a lease that has not run out, or an unstamped claim 7 days
old or less), every `--pr` merged with a merge commit, and every PR a build
recorded among the `--pr` values. Any failed check refuses by name and writes
nothing. It then finishes each open non-merge intent as abandoned, finishes an
open merge intent as the merge (or reuses an existing merge completion, or
writes one under operation id `reconcile:<merge sha>`), and writes `loop.closed`.
Every event names the caller and source `reconcile-merged`; it never writes the
item's state or claim. A rerun finishes a partial run; on a closed item it
writes nothing.

## Open decisions

```sh
python3 $W ask <item> \
  --question "<question>" \
  --recommendation "<label>" \
  --default "<safe label>" \
  [--option <label> ...]
```

The ask key is content-derived. The helper binds the generic
`decision.asked` row to a loop-only decision intent, then writes a ping intent
before delivery. Only asks with that loop intent can pause or default the work
loop; a generic writer's ask is ignored. The ping's `--why` carries
`asked_event_id=<id>`, so an election can settle exactly that ask. An unanswered
ask defaults after at most 15 minutes and never blocks the process indefinitely.

## Crash rules

Each external action has this ledger shape:

1. `loop.intent(operation, deterministic operation_id)`;
2. external action;
3. `loop.done(..., intent_event_id)`.

Retries under a changed actor, harness, model, or session return the original
intent or completion for that operation key. The transaction that creates an
intent also reports ownership; only its creator may invoke the external action.
Resume behavior is identical in runner and session modes:

- started build + a new PR or changed head since intent: finish build without
  another builder call; unchanged or absent evidence holds;
- started review + matching durable runner review state: finish review without
  another reviewer call; session mode or absent/mismatched state holds;
- started merge + merged PR: finish merge; unmerged or stale state holds;
- started ping: never deliver again; the decision still defaults on time;
- finished operations: continue from their loop completion;
- close: retry returns the original `loop.closed` event.

This chooses at-most-once external effects over speculative retry. An ambiguous
started operation holds until external state can reconcile it.

## Several items at once

Run independent ready items through the same single-item path:

```sh
python3 ~/claude-toolkit/skills/work/work_wave.py run <a> <b> ... \
  [--jobs <count>] [--summary <path>]
```

The helper reads `ledger ready` once, starts only named ready items, and runs
each as its own `work_loop.py run <item>` process in a bounded pool (default 3;
`WORK_WAVE_JOBS` or `--jobs` overrides it). An item unblocked during the run
waits for the next invocation. Failure, hold, or refusal remains item-local.
The single-item close performs the only card refresh. The combined summary is
output only: item, final step, PR if any, and reason; it writes no ledger event.

## Rails

- One item per invocation.
- Builder uses its own worktree, opens a DRAFT PR, and never merges.
- Reviewer is fresh-context and adversarial.
- Merge requires the newest item-local authority and a loop review pass on the
  current head.
- The helper never reads free-text notes or generic links as workflow phase.
- The helper never writes queue or close-ritual files.

## Seat card

A launched seat starts from `references/seat-card.md`, then runs `next` and
follows this skill.
