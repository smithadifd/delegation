## Intent contracts (the v3 layer — `contract: v3`)

`standards/delegation-loop.md` § v3 diagnosed the loop's *other* failure mode — not "did this land safely" (ceremony/merge-class, above) but **"did anyone confirm this is what Andrew wants"** (the drowned-question autopsy: a good clarifying question goes unanswered → a self-authored charter is written into the SoT as if it were confirmed intent → cited by the next CHART as "sole source" → built, reviewed, merged — correct code, unvalidated product). v3's fix is **authority separation**: *the session that AUTHORS an interpretation of Andrew's intent never also CERTIFIES it buildable.* chart-wave is the AUTHOR — see § What this skill is.

### The block

File exactly one row-bound block in the item's current `item.spec.body_md`. Strict chart lint and readiness read only that newest spec, never a markdown Queue or a keyed note. The six-column table is historical presentation, not the contract source.

```
**<row-id>**
contract: v3
INTENT: CONFIRMED | MECHANICAL | BOUNDED_EXPERIMENT | UNRESOLVED
ORIGIN: verbatim-Andrew "<quote>" (ref) | structured-election(<instrument>) <five-field record> | AI-inferred(from <what>) | AI-invented | sharpen-transcript <five-field record>
adr: <four-digit ADR id>
follow_up: <identifier in that ADR's list>
GOAL: GROWTH | RELIABILITY | OBLIGATION | PERSONAL — <one-line why, in Andrew's terms>
OUTCOME: <user-visible outcome> ⊢ <check: runnable | HUMAN_DEMO>
QUESTIONS: Qn (BLOCKING | DEFAULTABLE): <text; DEFAULTABLE carries default + reversibility + blast radius> | none
DECISIONS: none yet
```

**`DECISIONS: none yet` is structural, never replaced by a decision value.** ROLL derives the builder's index with `row_state_writeback.py --derive-only` and writes `row-item.sh decisions-propose <ID> --value <V> --head <head40>` before review. The seat supplies both families that row's `facts --pr` and `decisions-show --head` outputs; reviewers never access the ledger themselves. After merge, `decisions` resolves the approved head internally and copies its proposal verbatim. Close step 2b, the digest and wave-card read only `decisions-show <ID>` receipts. Values are indexed records with a final canonical PR pointer, builder-attested empty, or PR-less DONE session records/orchestrator-empty verified at the stamp. Common harness/agent options and a configured ledger are required; no markdown fallback or post-merge proposal repair.

**Parser contract:** every block opens with the literal line `contract: v3`.
The six required keys retain their fixed order (`INTENT:` / `ORIGIN:` /
`GOAL:` / `OUTCOME:` / `QUESTIONS:` / `DECISIONS:`). The optional `adr:` and
`follow_up:` lines occur together, in that order, immediately after `ORIGIN:`;
one without the other is a contract error. Each value stays on one physical
line. The nearest preceding `**<row-id>**` line names the row. This is a
versioned, parseable block, not free text: never invent another field or drop
the version line.

For roadmap import, put the block inside the existing fenced continuation of
the Ticket's `Prompt` field:

````markdown
- Prompt: Preserve the filed contract.
```text
**EXAMPLE**
contract: v3
INTENT: MECHANICAL
ORIGIN: AI-inferred(from the existing parser contract)
GOAL: RELIABILITY — retain admission
OUTCOME: Existing admission remains unchanged
QUESTIONS: none
DECISIONS: none yet
```
- Test: The current spec retains the line-oriented contract.
````

Unfenced Prompt continuation folds into prose; a blank-separated block is
outside Prompt and omitted. Neither is supported contract authoring.
Before filing, run `pre_seat_lint.py --body-file PATH --row ID`; after filing,
run `pre_seat_lint.py --item ID --at-chart [--db PATH] [--spec-event N]`.
`--item` alone is deterministic design/provenance lint and retains an explicit
`contract: n/a` result for legacy contract-free specs. It never certifies.
`--item ID --classify --scratch DIR` reruns the existing classifier and confirm
policy, binding exclusive artifacts to the resolved item, spec event/version,
content and semantic hashes. Stored artifacts never replace fresh classification.
When the contract source's file identity is unavailable, a ratified-brief
citation cannot waive the stronger bare-ratification confirmation pass.
Readiness is separately `readiness_gate.py check --item ID [--db PATH]`;
its pure `check(spec_text, row_id)` seam still accepts historical Notion specs.


### INTENT — classified from observable triggers, not vibes

Classify every candidate against this fixed, grep-able trigger list before it enters the Queue: **new user-visible behavior · new command/API/config surface · new persistence · new notification destination · new schedule/timer · new domain object · new external side effect.** The list exists so "net-new" can't be gamed by relabeling a feature as a fix, an extension, or a first slice.

- **`UNRESOLVED`** — any trigger hit **without** a confirmed Andrew origin. This is the default/fail-closed verdict — everything that isn't clearly one of the three below lands here.
- **`MECHANICAL`** — bugfix / refactor / retrofit of *existing, already-confirmed* behavior; no trigger hit. No elicitation needed — this is most of the Queue's volume and flows exactly as v2 always did.
- **`CONFIRMED`** — Andrew's own words are quoted in `ORIGIN`/`OUTCOME` (this session's interview answer, a prior session log, a memory-index quote with its ref) — a real quote, never a paraphrase or an AI-authored summary of what he "probably meant." **A row whose `ORIGIN` is a structured election or a qualifying sharpen transcript also classifies here** — see *ORIGIN forms* immediately below.
- **`BOUNDED_EXPERIMENT`** — a probe/spike with a declared budget (agents, size) and no product surface — charted like any other row, never mistaken for a shipped feature.

**ORIGIN forms — five spellings, all valid** (`standards/delegation-loop.md` § v3, *ORIGIN forms*; fourth added 2026-08-11, fifth added 2026-08-19). The grammar line above carries all five: `verbatim-Andrew "<quote>" (ref)` · `structured-election(<instrument>)` · `AI-inferred(from <what>)` · `AI-invented` · `sharpen-transcript`. This is an **addition, not a replacement** — the original three are unchanged and stay valid on their own terms. `structured-election(<instrument>)` is the **first-class spelling of the standard's structured-election clause** and carries its semantics exactly, including the same `CONFIRMED`-bearing standing as `verbatim-Andrew` — so an election-backed row classifies `CONFIRMED` above even though its `ORIGIN` carries no quoted span. When you write it, the **five required record fields follow the token inside the same `ORIGIN` value**: `structured-election(AskUserQuestion) — elected label · description in full · question text · date · rejected: <labels>`, where `<instrument>` names the elicitation instrument the election ran through (`AskUserQuestion` is the usual one). The records procedure is otherwise unchanged, and the token **names** the semantics rather than widening them — every other ORIGIN rule (lineage, literal-quote) applies exactly as it did before. **Historical election records labelled `verbatim-Andrew`** — the spelling real contracts used through wave AP, before a dedicated token existed — are **not** retroactively defective: they are the same origin under its older name, they lint as such, and they are never rewritten just to re-token them. New contracts write the token.

The standard's fifth-form condition is: “`sharpen-transcript` recognizes a `/sharpen` interview answer as `CONFIRMED`-bearing origin — the same standing as `verbatim-Andrew` and `structured-election(<instrument>)` — when **both** observable legs hold: (1) **recorded** — the answer carries the same five fields an election needs: Andrew's words verbatim, the question they answered, the date, and what was on the table; and (2) **shape-settling** — those words settle the row's `OUTCOME` *shape*, not merely name its problem.” A transcript answer failing either leg does not confirm the row.

**A `CONFIRMED` row's `ORIGIN` names ONLY its confirming instrument**: a literal quoted span `verbatim-Andrew "<quote>" (ref)`, a five-field `structured-election(<instrument>)`, or a five-field `sharpen-transcript` meeting both conditions above. A new command mechanism must be elected per row at CHART or remain `UNRESOLVED`. Never write `CONFIRMED` with an `AI-inferred` clause. Spec lint applies the retained pure `origin_write_rail.py` value checks, including malformed elections and invalid GOAL classes; its diff API/CLI is retired.

Rows implementing an accepted ADR's Consequences or follow-up list are `CONFIRMED` without a re-ask; their `ORIGIN` records the acceptance itself:
a `verbatim-Andrew` quote of the acceptance with its ref, or a `structured-election` record.
They also carry `adr: <id>` and `follow_up: <name>`. The pre-spawn lint reads
ticket identifiers from the roadmap files explicitly named by that ADR's
follow-up lines and checks the ADR's own status. Only a matching pair on an
accepted ADR certifies the origin; `ORIGIN` acceptance prose alone never does.
The follow-up list sets the row's scope, not its evidence; the accepted status
and matching structured pair make that scope machine-checkable.

**Lineage rule:** an AI artifact never upgrades a row to `CONFIRMED` by citing another AI artifact, however many hops back — a prior CHART's own inference is not evidence, no matter how many sessions have since treated it as settled. An asked-but-unanswered question confirms nothing; only Andrew's verbatim answer or his explicit delegation moves a row off `UNRESOLVED`.

### GOAL — and where the growth verdict does and doesn't apply

Every row's `GOAL` is exactly one of `GROWTH | RELIABILITY | OBLIGATION | PERSONAL`, plus a one-line why **in Andrew's terms** (what does it let him stop worrying about, or do, that he couldn't before — not "improves code quality").

- **`GROWTH`** rows run the growth standard (`growth_standard`, inside `<roadmaps>`) §1's **(a)/(b)/(c) decision rule** — does it (a) make the machine build more per unit of Andrew-attention, (b) convert an existing private asset into public credibility at ~writing-it-down cost, or (c) feed the Fleet residual bet — and the one-line why names which.
- **`RELIABILITY` / `OBLIGATION` / `PERSONAL`** rows do **not** run the growth verdict — applying a growth-loop test to a reliability fix or a family-facing item is a category error, not a stricter bar. They ladder to their own one-line why instead (what breaks / what's owed / who this is for).
- **No goal parent found** (the item doesn't obviously serve any of the four) ⇒ the row's why reads **"prioritize explicitly with Andrew"** — never silently dropped from the survey, never silently kept in the Queue on the strength of "seemed useful."

### Where `UNRESOLVED` rows live

An `UNRESOLVED` row still gets a full Queue row — ceremony tag, probe, and contract block — same as any other AI-able-NOW candidate; it is **not** the same thing as the v2 `gated-on-Andrew` (§4) bucket. `gated-on-Andrew` items need Andrew's *hands* (a credential, a click, a brief-read); an `UNRESOLVED` row needs Andrew's *words* — and once given, the row is fully AI-delegatable, no different from a `MECHANICAL` one. It stays in the Queue table through the CHART-close interview (Flow step 5); if still unanswered when the wave is written back, it stays `UNRESOLVED` in place — ROLL's own fail-closed lint, not a chart-wave stamp, is what keeps a builder from spawning on it.

**A records backfill into an existing row's `ORIGIN` is never an in-place
edit — it is a re-charter row in the next Queue, with the block folded in
verbatim.** This authoring rule is unchanged by retiring the markdown diff
checker. `origin_write_rail.py` now validates spec values only; it neither
grants writer authority nor authorizes rewriting an existing election.

**If a ROLL later parks this row at runtime** (`orchestrate/SKILL.md` § 7
*Value exhaustion*, item 5), the disposition it records uses that section's
fixed shape (retro-elected, § #256 (o)): `PARKED (final|until) · expires:
YYYY-MM-DD · cause: <spec|design|builder|reviewer-disagreement> · <reason>`. Staying `UNRESOLVED` in the Queue table (this
section) and being runtime-`PARKED` by a ROLL are two different states on
two different axes — the first is chart-wave's own classification, still
open to a builder once Andrew answers; the second is a ROLL's declared
tail — but a row can carry both across its life, and the same dated-park
grammar governs the second whichever section put it there.
