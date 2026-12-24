# Reference: ledger formats

The exact stamp grammars `session-handoff` writes. Companion to
`~/claude-toolkit/skills/session-handoff/SKILL.md`
([in-repo](../SKILL.md)) — the playbook keeps the flow and the decisions and
points here for the shapes. Everything below is moved verbatim from SKILL.md's
steps 2a and 3; the rules about *when* to stamp, *where* to cross-stamp and what
a defect costs stay in SKILL.md.

Read this before writing a session-ledger stamp.

## The matured-token forms (step 2a)

- **`matured <YYYY-MM-DD>: clean`** — no revert / hotfix / rollback attributable
  to that merge within its 7-day window, and no flag from the weekly standing
  audit (portfolio-health / serotine digest). The evidence now counts.
- **`matured <YYYY-MM-DD>: dirty (<reason + SHA>)`** — a revert/hotfix/rollback
  landed in the window, OR a post-merge mislabel was found → the item's evidence
  is voided and the outcome stamps dirty (trust-ladder §1 Adjudication).

## The outcome table (step 3)

The five outcomes, and what each row's record must carry:

| Outcome | Meaning | Record (always incl. the item's MC) |
|---|---|---|
| **DONE** | merged / already-done | merge SHA (squash), what was verified, the MC, and — for a real merge — `pending (matures YYYY-MM-DD)` |
| **DEFERRED** | consciously not done this session | the MC + why + what it waits on |
| **BLOCKED** | can't proceed | the MC + the gate AND who owns it (Andrew / supervised-one-per-sitting / ai-tasks pipeline) |
| **ROUTED** | handed to a pipeline or re-entered into a later Queue | the MC + which queue (ai-coding-tasks / Notion triage) |
| **HELD** | needs Andrew's call/permission | the MC + the decision awaiting him |

A row whose cross-family review could not run, or whose model order the user
promoted above the shipped default, also carries `reduced-assurance: <reason>`
from the row's status in its record, beside the outcome and merge class.
It changes no outcome and blocks nothing; a full-assurance row
carries no marker (`skills/orchestrate/references/reduced-assurance.md`).

## Per-reviewer attribution (step 3, AZ7 — going forward only)

**No backfill.** This section governs rows reviewed from the day this
convention lands forward. A row reviewed before it existed, or reviewed by
only one pass with no comparison possible, is never retrofitted with a
record it didn't produce.

**Where it comes from.** The **orchestrator** writes a `**Review:**` block
into the PR description (`orchestrate` § *Review-attribution record*) once
every review pass that will run on the row has returned — both of them
normally, or the fresh-context reviewer alone when no codex pass ran (the
single-reviewer form below) — because the fresh reviewer never sees codex's
output and so cannot produce this comparison itself; only the orchestrator
holds both return sets at once.
Transcribe the block into the ledger row verbatim — the same discipline as
the outcome table's other fields (step 2's live-recon read): never invented,
never inferred from an unstructured "looks fine" comment.

**The block:**

```
**Review:**
fresh-reviewer: <n> found (<u> unique · <s> shared) — <one clause per unique finding>
codex (<model>, requested effort: <level>|not run): <n> found (<u> unique · <s> shared) — <one clause per unique finding>, verdict: <cleared|flagged|not run>
inversions: <n> — <one clause per inversion>, or `none`, or `n/a — single reviewer`
contested readings: <n> — <one clause per item>, or `none`, or `n/a — single reviewer`
```

**Field semantics:**
- **shared** — both reviewers independently flagged the same issue.
- **unique** — only one reviewer flagged it. **`fresh-reviewer unique` +
  `codex unique` + `shared` accounts for every distinct *finding* on the
  row** — a bug, a gap, an over-claim, anything either pass flagged as
  wrong. **A contested reading is not a finding and is never inside that
  total** — it has its own field, counted separately, on top of it.
- **inversion vs. contested reading — one annotates, the other introduces.**
  An inversion **annotates a finding already counted** in the total above:
  it is one reviewer's *unique* finding that the *other* reviewer
  affirmatively cleared **without engaging its substance** — a blanket
  verdict ("no bugs/issues found") or an unreasoned explicit pass — which is
  evidence that reviewer was **wrong**, not merely quieter. A contested
  reading **introduces an item counted nowhere in the total**: both
  reviewers examined the same material, both gave reasons, and the reasons
  conflict — neither one "found" something the other missed, so it was
  never a candidate for `unique` or `shared`. **Tiebreak, when a clearing
  could read as either:** if the clearing reviewer engaged the substance and
  gave a conflicting reason, it is **contested**, never an inversion,
  however the clearing is phrased — an inversion only ever takes the shape
  of a bare, unreasoned clearing. **Never file a contested reading as an
  inversion** — that overstates one reviewer at the other's expense, the
  exact overstatement this record exists to prevent.
- **codex model + requested effort** — records what was *asked for*, never
  what was served. Read the current model id and effort levers live (never
  hardcode them here — AZ8's levers own that surface). **This field never
  claims to confirm what was actually served** — the served model/effort is
  not independently verifiable from the response, and a ledger that implies
  otherwise misrepresents its own evidence.
- **Only one reviewer ran** (no codex pass, or codex was unavailable/skipped)
  — record that reviewer's findings normally, mark the other side `not run`,
  and stamp both `inversions` and `contested readings` `n/a — single
  reviewer`. **Never `0`** for either field in this case — `0` asserts a
  comparison happened and found nothing; `n/a` says no comparison was
  possible. Collapsing the two is exactly the ambiguity the future
  single-reviewer decision (the row this convention exists to unblock) needs
  the ledger to be able to tell apart.

**The codex-built block:**

```
**Review (codex-built):**
fresh-reviewer: <n> found (<u> unique · <s> shared) — <one clause per unique finding>
second-claude-reviewer (<model>, requested effort: <level>): <n> found (<u> unique · <s> shared) — <one clause per unique finding>, verdict: <cleared|flagged>
codex: not run (codex-built)
inversions: <n> — <one clause per inversion>, or `none`
contested readings: <n> — <one clause per item>, or `none`
```

**Codex-built field semantics:**
- **Replacement, not composition** — a codex-built row gets one fresh Claude
  reviewer plus an **independent second Claude pass**; neither sees the
  other's output. These two passes replace the ordinary Codex second-review
  lane on that row rather than adding a third review.
- **The `codex:` line is run-state metadata** — it is excluded from the
  finding arithmetic. `shared`, `unique`, `inversions`, and `contested
  readings` all compare the two Claude passes under the same finding,
  inversion, and contested-reading semantics above.
- **Never apply the single-reviewer stamp here** — a codex-built row is never
  a single-reviewer row: `n/a — single reviewer` is **wrong** on this block.
  Because both Claude passes ran, `inversions` and `contested readings` always
  carry real counts or `none`.
- A row that fell back to a Claude builder is no longer codex-built and takes
  the standard `Review` block, not this one; see `orchestrate/SKILL.md` §
  **Fallback is a decision, never an invisible provider swap**.
- **Provider separation** — never let the same provider build and review the
  same row.
- **Recommend cap** — a codex-built row is capped at the **recommend** rung
  regardless of its merge class. Replacing the Codex pass means the row
  cannot satisfy the gate bundle's literal `codex pass` term; neither Claude
  pass may be reinterpreted as that missing pass.

**Accepted heading forms.** The heading that opens the block is one of
these (case-insensitive on the `Review` token; optional leading
indentation):

- `**Review:**` — plain, on its own line (optional trailing whitespace)
- `**Review (<label>):**` — optional parenthetical label (`codex-built`,
  `round 2`, `light batch`, or any other), on its own line
- either form on the same line as its first bullet:
  `**Review:** fresh-reviewer: …`
  `**Review (round 2):** fresh-reviewer: …`
- either bold form as a structured same-line rounds summary, for example
  `**Review:** rounds 1–3 (heads 4fa89e8, 428adc3, 773a301).` or
  `**Review (light batch):** rounds 1 (heads through e653b6f)`

Matching is case-insensitive for the whole line, including `rounds`, `heads`,
and `through`; each head is 3–40 hexadecimal characters (bare or backticked),
`through` takes exactly one head, and one optional final period is accepted.
A review line inside a fenced code block never counts.

A passing mention (`we should review this`, `**Reviewer notes:**`) is
not a heading. Unstructured trailing same-line prose (`**Review:** looks
fine`) is not a heading either — same-line content must be either the
first `fresh-reviewer:` bullet or the structured rounds summary above.

**Illustrative only — not a ledger stamp.** The two rows below demonstrate
the schema against the AZ7 wave's own dual-review findings; they predate
this convention and are never written into an actual ledger stamp (no
backfill).

```
AZ14 (hoard bugfix)
**Review:**
fresh-reviewer: 2 found (1 unique · 1 shared) — unique: PARK-class intent-break, fix admits 346 extra rows to reach 1 genuinely-stale record (measured against the real DB)
codex (gpt-5.6-sol, requested effort: medium): 1 found (0 unique · 1 shared) — verdict: cleared ("No bugs or security issues found")
inversions: 1 — codex cleared (via its "no bugs" verdict) the diff Claude PARKed for the intent-break above
contested readings: none

AZ3 (standards change)
**Review:**
fresh-reviewer: 3 found (2 unique · 1 shared) — unique: missing decision record on the live-floor rewrite; tier-mapping guard gap
codex (gpt-5.6-sol, requested effort: medium): 3 found (2 unique · 1 shared) — unique: leash-vs-grant contradiction; non-deterministic default
inversions: none
contested readings: 1 — both reviewers gave conflicting reasons reading the same ratified sentence; recorded as a split reading, not a miss by either side
```

**Reconciled totals.** AZ14: 1 finding (the fresh-reviewer's unique PARK) is
also the row's one inversion — inversions *annotate* a finding already in
the 1-unique/1-shared count, they never add to it, so `1 unique + 0 unique +
1 shared` = **2 distinct findings**, exactly what the two `found` lines say.
AZ3: `2 unique + 2 unique + 1 shared` = **5 distinct findings** — the
contested reading is a **6th, separately-counted item**, never folded into
either side's `found` total, because neither reviewer "found" it in the
findings sense; they disagreed about how to read it. `3 found` on each
`fresh-reviewer`/`codex` line already excludes it (2+1=3), which is why
those lines don't need to change when the contested-reading count does.

## The maturation stamp — merges only (step 3)

**The maturation stamp (merges only).** A merge's evidence does not count until
its 7-day revert window closes (trust-ladder §1). So a DONE-by-merge row is
stamped **`pending (matures <merge-date + 7 days>)`** at close — the date is
`mergedAt + 7d` (the squash-merge date from `gh`, **not** "today"). Non-merge
outcomes (DEFERRED/BLOCKED/ROUTED/HELD) carry their MC but no maturation token —
nothing merged, nothing to mature. Prior sessions' `pending` rows are matured at
THIS handoff's reconcile (step 2a).

## The `Calibration:` line (step 3)

**The `Calibration:` line — one line in every stamp, and the only place a
checkpoint is ever persisted.** Every session-ledger stamp carries one line
recording what the calibration gauge read at this close and what the
checkpoint did. **It has a fixed grammar, and the grammar is load-bearing** —
it is what makes the next close's state re-derivation *checkable* rather than
a reading of free prose:

```
**Calibration:** mode <MODE> (ratified <YYYY-MM-DD>, STALE <YYYY-MM-DD>) · growth-share <ratio> (<growth-row list, or a pointer to the card's enumeration when it runs long>) · CAL-CHK: <TOKEN>
```

The `(<list>)` half is **not optional** — `calibration.md` §2's F6 hardening is
that the ratio always ships with the actual growth-row list, because a legible
list resists gaming and a bare percentage does not. When the list is too long
for one stamp line, the parenthetical carries a pointer to where the card
enumerates it in full; it is never simply dropped.

**Exactly one line per stamp, and `<TOKEN>` is exactly one of these eight**,
written verbatim — no synonyms, no prose variants, no two tokens on one line:

| Token | Repeats? | Means |
|---|---|---|
| `NONE` | yes | no checkpoint outstanding at this close, and no in-period full-calibration request outstanding either |
| `CAL-CHK-<n> MINTED <YYYY-MM-DD>` | **once ever** | this close minted it — the id's birth record. **Carries the packet's artifact URL as a trailing clause on this SAME line** (BO16, 2026-08-29 — see below) |
| `CAL-CHK-<n> REMINDED <YYYY-MM-DD>` | **once ever** | this close spent the one permitted reminder |
| `CAL-CHK-<n> OPEN <minted-YYYY-MM-DD>` | yes | outstanding, quiet close — the reference-line state |
| `CAL-CHK-<n> ANSWERED <YYYY-MM-DD>` | **once ever** | **observation only** — this close saw the dated answer land in the calibration SoT. `calibration.md` stays authoritative for answers; this token records that the closer noticed, it never constitutes the answer |
| `CAL-CHK-<n> ESCALATED <YYYY-MM-DD>` | **once per period** | the STALE backstop escalated it into a full-calibration request. Terminal for the period |
| `FULL-CALIBRATION REQUESTED <YYYY-MM-DD>` | **once per period** | the STALE backstop fired with nothing outstanding. Terminal for the period |
| `AWAITING-RATIFICATION <original-request-YYYY-MM-DD>[ · CAL-CHK-<n>]` | yes | **the terminal quiet close.** The period's full-calibration request has already been made and is waiting on Andrew. Carries the id when the request came from an escalation, bare when it came from the backstop firing alone |
| `UNVERIFIABLE — <reason>` | yes | the history could not be resolved; the checkpoint machinery is suspended this close (step 4's fail-closed rules) |

**`AWAITING-RATIFICATION` is what makes "exactly one banner entry" reachable,
and its date NEVER advances.** Without it, the close after an escalation has no
legal token: `NONE` reads as a contradiction against the still-unresolved mint,
omitting the line is a history gap, and re-stamping `ESCALATED` with today's
date would walk the "full calibration requested \<date\>" forward every close —
the "the ask is still being made" reading this skill rejects by name. So the
close after an escalation, and every close after that until a new calibration is
ratified, stamps `AWAITING-RATIFICATION` **copying the original request date
verbatim**. It is deliberately **repeatable and exempt from the duplicate
check** (below and step 4): many identical `AWAITING-RATIFICATION` tokens
carrying the same date is the *correct* history for a long stale period, not a
defect.

(Nine rows: eight live tokens plus the fail-closed one — `UNVERIFIABLE` is a
state this skill *reports*, never a state it plans for.)

**The `MINTED` token carries its packet's artifact URL on the same physical
line — not a second line, not deferred to the wave-card alone (BO16,
2026-08-29; the packet-always rule, `calibration.md` §2, made mechanical
after its own on-the-record instrument defect — § CAL-CHK-3 lifecycle item
7).** The full line reads:

```
**Calibration:** mode <MODE> (ratified <YYYY-MM-DD>, STALE <YYYY-MM-DD>) · growth-share <ratio> (<list>) · CAL-CHK: CAL-CHK-<n> MINTED <YYYY-MM-DD> · packet: <https://claude.ai/code/artifact/…>
```

This is a trailing clause on the token's own line, never a second `CAL-CHK:`
token and never a rewording of the fixed nine — the "written verbatim" rule
above is about `<TOKEN>` itself, which is unchanged; the URL rides beside
it. **Publish the packet before writing this stamp**, so the URL exists to
put on the line — `calibration_line_rail.py` catches a `MINTED` line with
no URL before the SoT lands, with the same STOP-on-`FAIL` discipline as the
ORIGIN and header checks.
The other seven tokens carry no such requirement — they reference
an already-shipped packet (`OPEN`, `REMINDED`, `ANSWERED`, `ESCALATED`,
`AWAITING-RATIFICATION`) or ship none at all (`NONE`, `UNVERIFIABLE`).

This line is inside the ledger stamp — **scoped edit (1), not a fourth write
surface** — and it is deliberately the *whole* persistence story for the
one-outstanding rule: the ids this skill has minted, how many times it has
spoken about each, and which are terminal are re-derived next close by reading
its own prior stamps (step 4). Nothing new is stored anywhere else, and
`calibration.md` stays read-only.

**The ratification date in the line is what scopes the period.** A prior
stamp's checkpoint tokens count toward the current period only when the
`(ratified <date>, …)` it records **equals** the current calibration's
ratification date. When a new calibration is ratified the date changes, every
prior period's tokens fall out of scope, and the checkpoint cycle starts clean
— which is exactly what makes `ESCALATED` and `FULL-CALIBRATION REQUESTED`
terminal *until the next ratification* rather than terminal forever. Consumed
**ids**, by contrast, never come back into scope (allocation, step 4).

Omitting this line is not a cosmetic miss: the next close then cannot tell a
fresh trigger from an outstanding checkpoint. The quiet state has its own token
(`NONE`) precisely so "nothing happened this close" is still recorded, and a
stamp that carries no line at all **after** an earlier stamp that did is a
history gap step 4 fails closed on.

## `(added: YYYY-MM-DD)` on every new §3/§4 entry (step 3)

**`(added: YYYY-MM-DD)` on every new §3/§4 entry.** When the handoff surfaces a
new Supervised (§3) or Andrew-only (§4) entry (the "new §3/§4 surfaced" line
every ROLL produces), stamp it `(added: <today>)` — this is what makes the SWEEP
trigger's age branch evaluable (step 4; `standards/delegation-loop.md` v2 § SWEEP
dating rule). This skill dates only the entries IT surfaces, with today's date;
**backdating legacy undated entries via `git blame`
(`(added: ≤YYYY-MM-DD, backdated at SWEEP #N)`) is the SWEEP's job, not the
handoff's** — an undated legacy line reads as maximally-old until a SWEEP dates
it (which keeps the trigger fired — step 4).

## Stamp voice, and how the stamp lands (step 3)

Write it as a dated **session-ledger stamp** appended into the SoT. Match the
doc's existing stamp voice (see its `## 0. State notes` and the per-block
`— EXECUTED <date> (session #N)` / `~~struck~~ **DONE**` conventions — the
wave-1 `last-stretch.md` ledgers are the reference example) — terse, SHA-cited,
drift-flagged, **class-and-maturation stamped**. Do not restructure the doc;
append the stamp and strike/annotate the specific rows the session closed.
