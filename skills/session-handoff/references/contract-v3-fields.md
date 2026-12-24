# Reference: the `contract: v3` block

The item intent contract `chart-wave`/`orchestrate` write beneath a queue
row — or, for a live-chartered row with no queue row of its own, that this
skill's own step 2c/6 writes beneath the row's session-ledger stamp table
instead (AZ12, `delegation-loop.md` § *Live-chartered rows get a contract
block at close*) — and what this skill parses off it. Companion to
`~/claude-toolkit/skills/session-handoff/SKILL.md` ([in-repo](../SKILL.md)) —
moved verbatim from SKILL.md's step 3b. `<standards>/delegation-loop.md` (config
`delegation_loop_standard`, resolved through `harness_root` — SKILL.md § Sources)
§ v3 is the normative definition of the block; `chart-wave`'s § *Grep contract*
is normative for its six-physical-line shape. This file is the closer's read
side.

Read this before rendering the HANDOFF projection (step 3b) or running the
DECISIONS-terminality check (step 2b).

## The block

For current chart lint and readiness, the authoritative block is the sole
row-bound block in the newest `item.spec.body_md`, headed by `**<ID>**`.
Historical Queue/session renderings below remain readable prose, not a source
fallback. The optional `adr:` / `follow_up:` pair follows `ORIGIN:`; required
keys keep their physical lines and fixed order. Roadmap authors use the fenced
Prompt continuation documented in [Intent contracts](../../chart-wave/references/01-intent-contracts.md).


Per `delegation-loop.md` § v3, a queue row may carry a keyed block beneath
it — and, per that standard's § *Live-chartered rows get a contract block at
close* (AZ12), a live-chartered row with no queue row of its own carries one
beneath its session-ledger stamp table instead, marked `(live-chartered
#<session>, transcribed at close)`. Both shapes parse identically below —
only where chart-wave vs. this skill placed the block differs:

```
contract: v3
INTENT: CONFIRMED | MECHANICAL | BOUNDED_EXPERIMENT | UNRESOLVED
ORIGIN: verbatim-Andrew "<quote>" (ref) | structured-election(<instrument>) <five-field record> | AI-inferred(from <what>) | AI-invented | sharpen-transcript <five-field record>
GOAL: GROWTH | RELIABILITY | OBLIGATION | PERSONAL — <one-line why>
OUTCOME: <user-visible outcome> ⊢ <check: runnable | HUMAN_DEMO>
QUESTIONS: Qn (BLOCKING | DEFAULTABLE): <text> | none
DECISIONS: none yet
```

The standard's fifth-form condition is: “`sharpen-transcript` recognizes a `/sharpen` interview answer as `CONFIRMED`-bearing origin — the same standing as `verbatim-Andrew` and `structured-election(<instrument>)` — when **both** observable legs hold: (1) **recorded** — the answer carries the same five fields an election needs: Andrew's words verbatim, the question they answered, the date, and what was on the table; and (2) **shape-settling** — those words settle the row's `OUTCOME` *shape*, not merely name its problem.” A transcript answer failing either leg does not confirm the row.

Parse `GOAL` and `QUESTIONS` from worked rows (and still-open BLOCKING
questions from other rows). The markdown `DECISIONS: none yet` is structure,
never a decision-value source and never replaced.

Read decisions through `row-item.sh decisions-show <ID> --harness <harness>
--agent <closer>` using `--db` or `LEDGER_DB`. Without `--head` it reads the
receipt; `--head <head40>` is only for pre-merge proposal review.
The seat supplies both Claude and Sol the row-local `facts --pr` and
`decisions-show --head` outputs; neither family accesses the ledger.

The receipt's `DECISIONS: <value>` line is an index. Records contain
`Dn: <choice> — <reversibility>` and a final canonical PR or session-stamp
pointer to the verbatim rationale. Builder-empty and orchestrator-empty
attestations carry no records. Step 3b renders indexes and pointers
together without fetching or paraphrasing rationale. Step 2b verifies
PR-less session stamps and flags missing/malformed/unreadable receipts.
`row_item_decisions_waived` names a row for NEEDS-YOU, never an invented
decision. No consumer falls back to markdown or the latest proposal.

**A row with no `contract: v3` block — a pre-v3 queue row, or a block whose
version this skill doesn't recognize — has no intent fields to infer.** List
it using existing Item/Constraints text and say "no intent contract on file —
pre-v3 row"; read any decision receipt independently, never invent a GOAL or
decision to fill the projection. **A block-less live-chartered
row is not this case** — step 2c/6 (AZ12) backfills it at the close that
finds it eligible (DONE, v3-era siblings, not a decomposition sub-row of an
already-blocked parent); only a row that fails that eligibility, or one from
before v3 existed, stays genuinely block-less.
