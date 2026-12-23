### 2c. Backfill contract blocks for live-chartered rows (AZ12 — `delegation-loop.md` § *Live-chartered rows get a contract block at close*, normative)
A row **chartered mid-ROLL** — invented and worked without ever passing
through `chart-wave` — never gets a `chart-wave`-authored `contract: v3`
block. This step supplies the missing intent fields beneath its session-ledger
stamp after DONE. Decision values are independent: the digest reads ledger
receipts with `decisions-show`, never an intent block's markdown placeholder.
Backfilling the block cannot manufacture a missing receipt.

**Detection — reuses 2b's own iteration, on the condition 2b explicitly
carves out, retargeted to where a live-chartered row actually lives (AZ12
review finding, 2026-08-19 — the original wording iterated "the wave's
queue," and a row chartered mid-ROLL has no queue-table row at all: it exists
only as an entry in a session-ledger stamp table, step 3).** Iterate **every
row any session-ledger stamp in the SoT lists as DONE** (2b's own
"identifying a BUILT row" test, above — this session's stamp or a prior one
already in the SoT), whether or not that row also has a queue-table row, and
check whether it carries a `contract: v3` block **anywhere** in the SoT. A
DONE row with a block, however thin — including one still reading a 2b
finding — is untouched here; this step only ever acts on a row with **no
block at all**.

Use the same bounded inputs as 2b:

```
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --queue <current>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --sessions
```

The live session pages preserve this chapter's cross-session coverage; the
current queue page supplies queue siblings and their contract blocks. Archived
stamps remain out of scope exactly as specified below.

**The scope discriminator — invents nothing, fires only in the v3 era
(closes the pre-v3 collision the review found).** Iterating every historical
DONE row is backward-unbounded: unfiltered, it would also catch every pre-v3
DONE row (queues P through V, charted 2026-07-11–07-18, before `contract: v3`
existed on 2026-07-21) — rows the Gotchas entry **"Pre-v3 rows have no
contract block — don't backfill one"** (below) correctly forbids fabricating
a block for. A block-less DONE row is **only** in scope here when its own
**siblings** already carry blocks — the observable signal that v3 already
governed when the row was worked, never a guess and never a hardcoded date:
- **Row has a queue-table row:** eligible only if **other rows in that same
  queue table** carry `contract: v3` blocks — i.e. the queue is v3-era. A
  queue where nothing carries a block (every pre-v3 queue) never qualifies,
  regardless of how many of its rows read DONE.
- **Row has no queue-table row at all (the live-chartered shape):** eligible
  only if **another row in that same session-ledger stamp** carries a
  `contract: v3` block — i.e. the session that stamped it DONE is v3-era.
  This applies the identical test to the only container a queue-less row
  actually has.
- **Decomposition-sub-row guard (AZ12 review finding, 2026-08-19 — blocking,
  fixed before any `--write`).** A row whose id is a **suffixed variant of a
  row that already carries a block** (`AC1a`/`AC1b`/`AC1c` → `AC1`) is a
  **sub-part of an already-chartered row, never a live-chartered row on its
  own** — it **inherits that parent's contract and is out of scope**, even
  when it independently reads DONE and even when it independently passes
  either sibling test above. The sibling discriminator alone cannot tell
  "sub-row of a chartered parent" from "live-chartered row": both read DONE
  with no block of their own, and both sit beside siblings that carry one.
  Without this guard, one already-chartered parent decomposed into an
  `a`/`b`/`c` PR chain would draw a separate backfilled block for every
  sub-row — four blocks for one charter, none of them warranted, since the
  parent's block already carries the row's real `ORIGIN`/`GOAL`/`OUTCOME`.
  Check the parent **before** applying either sibling test, not after: a
  suffix match short-circuits eligibility regardless of what the sibling
  tests would otherwise say.

A row failing its discriminator (including a sub-row inheriting its parent's
contract) is never backfilled and never flagged as a defect here — it is
exactly the pre-v3 case the Gotchas entry already governs, or a sub-row the
parent's own block already covers, and this step stays silent about it (2b's
own false-positive-guard discipline, reused).

**Construction.** For every row this step finds, draft a full `contract: v3`
block:
- **`INTENT` / `ORIGIN` / `GOAL` / `OUTCOME` / `QUESTIONS`** — populated from
  whatever evidence this session actually has for how the row was chartered
  (Andrew's own words, a structured election, or `AI-inferred`/`AI-invented` —
  the normal `ORIGIN` rules, `delegation-loop.md` § the item intent contract;
  no relaxed evidentiary bar because the block is late). Evidence too thin to
  populate a key honestly is a records defect, stamped for SWEEP, the same as
  any other unparseable block — never a fabricated field.
- **`DECISIONS`** — write the structural placeholder `none yet`, never a
  decision value. Read the row's receipt with `row-item.sh decisions-show
  <ID> --harness <harness> --agent <closer>` using the configured ledger.
  Step 2b owns missing, waived and malformed receipt handling, including
  PR-less stamp verification. A backfilled intent block cannot repair a
  missing receipt, replace a proposal or authorize a late proposal after
  merge. If no builder return or receipt can be located for a PR-bound row,
  surface the records defect for SWEEP; never invent an empty attestation.
- **The item-id heading line carries the marker** `(live-chartered #<session>,
  transcribed at close)` — `<session>` is this close's own session number, not
  necessarily the session that did the live-chartering, so a reader can tell
  the block was authored after the fact rather than at CHART.
- **Six PHYSICAL lines — never a wrapped value.** The shape is `chart-wave`'s
  § *Grep contract*: the literal `contract: v3` line followed by exactly six
  keyed lines in fixed order, **every value on ONE physical line however long
  it runs**. A wrapped continuation breaks structural parsing even though
  decisions now live in the ledger. A backfilled `ORIGIN`, which must carry
  post-hoc provenance prose, is the likeliest key to wrap — check it
  explicitly before the write.

**Placement — beneath the session-ledger table, not a queue table it never
had (re-targeted, AZ12 review finding, elected 2026-08-19 over synthesizing
the missing queue row first or re-scoping AZ12 to a dedicated section).**
The placement reaches AY17 with the smallest change, keeps one parsing rule,
and leaves the block under a table a reader and a lint can find. AY16 stays
out until it goes DONE, and #153's row-less items are out of reach of any
row-keyed rule.
The block goes beneath the **session-ledger stamp table** (step 3) that carries the row's own DONE
outcome — the table the row actually lives in, whether or not it also has a
queue-table row. A row that also has a queue-table row still gets its block
placed with the ledger stamp, not split across two locations: one placement
rule, one place a reader or a lint looks, regardless of which shape the row
is. Never inline in either table, never in a different section.

**Out of reach, named rather than silently uncovered.** A live-chartered row
that never received **any** row of any kind — no queue-table row, no
session-ledger row, nothing keyed to an item id (the `#153`-shaped case) —
has nothing this row-keyed rule can attach a block to or key a marker off of.
This step does not cover it, does not invent a row to hang a block from (the
declined "synthesize the missing queue row first" option), and does not
claim coverage it lacks: a session that live-charters and works an item
**must** leave it a session-ledger row at minimum for this rule to ever
reach it. A row with no row of any kind is a records defect in its own
right, named as such, never something this step papers over.

**Reach at ship-time — history only, superseded below (AZ12 review,
2026-08-19).** The rule reached further than the three examples that first
prompted it: `AE21`/`AE23` alongside `AY16`/`AY17` were confirmed reachable
too — **five** confirmed reachable-or-named instances (`#153`'s items stay
out-of-reach, above). And because this step iterates every session-ledger
stamp rather than just the wave being closed, its first `--write` reached
back across every past wave carrying a v3-era, block-less DONE row — the
review's full-SoT trace found **6 backfill-eligible rows spanning waves AC,
AE, and AY** on that first run (a cross-wave dry-run diff the first time this
runs is intended, not a bug). That was the step's reach at the moment AZ12
shipped, before the archiving convention below existed; the amendment
immediately following supersedes it for anything already archived.

**Post-AZ4 reach, stated honestly (AZ12 archive-aware amendment, 2026-08-19 —
the #156 close finding: "the rule as shipped reaches nothing historical
anymore").** The standing archiving convention — AZ4, `delegation-loop.md` §
*Standing archiving convention* (not documented in this file) — moves a
wave's session-ledger stamps out of the live SoT into
`roadmaps/wave-archive/queue-<letter>.md` once that wave is fully landed and
archived, and this step only ever iterates session-ledger stamps **still in
the live SoT** — it has never opened, and still never opens, an archive file.
AZ4's first pass already archived Queue P through Queue AY, so the AC/AE/
AY16/AY17 examples above are **no longer reachable**: not because this rule
changed, but because AZ4 moved the data it reads out from under it.
- **Default: pre-archive DONE rows are declared OUT OF REACH.** Their
  decision records already have a durable home — the PR body a builder's
  return points to, the same as any other row's — so nothing is lost, only
  left unbackfilled into a `contract: v3` block. A row this step can no
  longer reach is a stated limit, not a silent gap.
- **The rule binds go-forward.** Every wave not yet archived — the current
  wave and any closed-but-not-yet-archived wave — stays fully in reach under
  the rule exactly as specified above; only already-archived history drops
  out of reach.
- **Writing a backfilled block into a `wave-archive/` file is NOT the
  default.** `wave-archive/` is byte-reconciled against its pre-archive
  original — `scripts/wave-archive-verify.py`, per `delegation-loop.md` §
  *Standing archiving convention* — and editing an already archived file, a
  backfill included, invalidates that reconciliation and demands a re-verify
  this step does not perform. A human may choose to re-open and re-verify an
  archive file to backfill it deliberately (an ELECTED, one-off act, out of
  this step's scope); this step never does so on its own.

**This is the fourth scoped SoT edit (step 6, below) — never a ROLL write.**
This step only *identifies and drafts* the block; the write to disk happens
at step 6, under the same report-first/`--write` gating as the other three
edits. It is never performed by `orchestrate` mid-ROLL: the ROLL writes
ledger decision proposals/notes, not markdown decision values, queue tables
or the contract's other five keys (apart from the narrow `ORIGIN` exception
in `orchestrate` § *Safety rails*). The close alone fills the absent block
after DONE; this rule does not widen the ROLL's authority.

If no rows qualify, say "no live-chartered rows to backfill" and move on; do
not invent backfill work.

