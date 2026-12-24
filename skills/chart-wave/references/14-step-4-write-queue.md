### 4. File fresh rows in the ledger
Prepare the report and each row's body file. The report MUST contain:
- **The wave budget + stop condition**, stated up front: the item/agent budget for this wave, an explicit target for concurrent lanes, and the stop condition — **"all contracts terminal or budget exhausted"** (`standards/delegation-loop.md` § v3). The concurrency target states how many independent rows should remain in flight while that many are unblocked. This is what makes v2's value-exhaustion auditable instead of discretionary.
- **Size the queue against the `BINDING CONSTRAINT:` line from the brief.** A concrete constraint (CI saturation, lanes draining, a freeze, a pool floor) lowers the target row count and concurrency; `BINDING CONSTRAINT: none named` leaves the normal sizing heuristics in effect. Never silently ignore the constraint or pad the wave to reach a band.
- **An ungated-first row list**, each entry self-contained and paste-ready, with title, assignee, size, source, ceremony+merge-class, `Probe:` and `TAG:` clauses.
- **One body file per row**, carrying its `**ID**` heading, `contract: v3` and DESIGN blocks byte for byte. Every AI-able-NOW row gets one, including UNRESOLVED rows; retain `DECISIONS: none yet`.
- The **explicit AI-able-now-vs-gated split** printed as counts + a one-line-per-bucket summary — this is non-negotiable; it's what stops a scoping gap being read as an Andrew-gate. Break the AI-able count down by ceremony (e.g. "18 items — 4 `light` / 14 `full`"), **by INTENT** (e.g. "11 `CONFIRMED`/`MECHANICAL`, 5 `UNRESOLVED`, 2 `BOUNDED_EXPERIMENT`") **by TAG** (e.g. "8 `GROWTH` · 9 `BAU` · 1 `RECORDS`") so the ROLL knows its batch vs per-item load, its elicitation load, and the wave's shape up front.
- **After the gate-split: one `### INITIATIVE — "<name>"` block per live initiative this wave charts toward** (`standards/delegation-loop.md` § *Initiative standing* — first instance: § Queue CP's `### INITIATIVE — "Notion loop live"` block, charted session #337; read it as the worked example). Each block carries the gate table (`# | Gate | State | Owner · expected wave`), Andrew's own definition-of-done quoted verbatim, `Gates cleared n of m`, and — the naming this bullet exists for — **which gates THIS wave's rows are chartered to clear and which it leaves, with owners** — never a bare "some progress was made." A wave with no live initiative in scope prints nothing here; that is not a gap. A wave that DOES chart toward a live initiative without touching its gate table is incomplete (the standard's own rule).
- **No-re-park-for-origin.** A row whose `ORIGIN` is a prior `structured-election(<instrument>)` (§ Intent contracts) on that exact row's content is charted `INTENT: CONFIRMED` verbatim from that election — it is never re-derived `UNRESOLVED` and parked again on the origin question that election already settled (`standards/delegation-loop.md` § *Initiative standing* → *No-re-park-for-origin*, which binds ROLL's fresh-context pre-spawn lint the same way this CHART's mint does). A genuinely new reason surfacing mid-build — a file conflict, a budget bound, a real ambiguity the election didn't cover — may still park the row; the same origin question may not be re-litigated a second time.
- **The calibration line + the growth-share print** (§ Calibration binding), immediately after those breakdowns: the state verdict from step 0, then the share, the band it is measured against, and the **growth-row list**. Both print in every calibration state — with `band: n/a (calibration <state>)` under fallback and `band: n/a (MAINTAIN — gauge off)` under a MAINTAIN mode. A below-band wave prints its number and its one-line reason; it is never padded, re-tagged, or withheld. When the calibration is STALE, the refresh is also carried into the needs-design bucket below as a dated entry.
- **The row tags themselves** ride in each row's `Constraints / gate` cell, not here — this bullet is the aggregate. A row missing its tag is malformed (§ Calibration binding).
- The **scoping-gap lesson** restated for any items reclaimed from a blocked pipeline.
- **Every SHARPEN-routed question as a scheduled sharpening session** — one dated entry in the Gated-on-Andrew bucket per session, in the NEEDS-YOU four-field shape so it is actionable without re-reading the wave: *the ask (the topic, one line) · effort (~15-30 min of his voice) · what it unblocks (which rows or vein it would seed) · the default if it never happens (those rows stay needs-design; nothing is charted from invented options)*. Name the row ids and question ids it carries, so the session and the rows find each other later (§ Elicitation demarcation).
- **Review generated work before the tail.** A row that regenerates a repo-wide sweep or generated artifact has its generator and exclusions reviewed **EARLY**, in parallel with the rest of the wave. Only the mechanical regenerate plus a no-op check runs at the tail.
- **Rollup-born proposal write (CQ2/CQ3 — must-do 3, two-party proposals).**
  Each idea a cluster produced under step 3's two-outlet rule is posted to
  the board as a Type `proposal` page with NO Lane set (`notion_tasks.py
  create --type proposal --no-lane`, CQ3's seam) and named by id in this
  report — never silently off-report.
- Short **Gated / Supervised / Needs-design** bucket lists (or pointers into §3/§4) so nothing surveyed is silently dropped. **Every bucket entry carries `(added: YYYY-MM-DD)`** — the v2 dating convention extended beyond §3/§4 to needs-design and pending-decision items (unread design briefs, unratified proposals, arm-flips), so decision debt ages visibly and SWEEP's probe set can include it instead of it rotting quietly. **A rollup-born proposal page lists in Gated-on-Andrew too** — his agreement, setting Lane → Inbox, is the trigger that takes it offline into a sharpen session or an investigation row; until he sets it, the page sits Lane-empty, triggers no automation, and charters nothing on its own.
- **Any candidate already filed or claimed in the ledger**, named with its item id; never silently drop it or overwrite its spec.

**Initiative gate rail — before filing.** Run
`python3 ~/claude-toolkit/skills/session-handoff/initiative_gate_rail.py --mode chart [--mapped-row <ROW-ID> ...] <report-candidate-file>`.
Pass each mapped row once; none only when no row maps to an initiative.
Only PASS and exit 0 permit filing. A missing gate field or process error stops
the step; retain the initiative's FINISH PLAN and all gate owners in the report.

**Contract lint — before each filing, on that row's exact body file:**

```
python3 ~/claude-toolkit/skills/orchestrate/pre_seat_lint.py --body-file <body-file> --row <ID>
```

Exit 0 is required. A missing contract refuses `contract_block_missing <ID>`;
an orphan, duplicate or unparsable block refuses `contract_block_malformed <ID>`.
The lint runs `check_chart_candidate` plus DESIGN, unknown-part and design-tier
checks without opening a ledger or SoT. Refused persistence rows need a valid
owner quote or a BOUNDED_EXPERIMENT/UNRESOLVED classification before filing.

Under `--write`, after showing the proposal and passing lint, file each row
with exactly one call (no separate check-then-file):

```
~/claude-toolkit/scripts/row-item.sh file <ID> --new --title <title> --body-file <body-file> --size <S|M|L> --merge-class <MC-n> --harness chart-wave --agent <seat> [--acceptance <text>] [--parent <ID>] [--initiative <ID>]
```

`row_item_spec_exists`, `row_item_case_collision`, `row_item_closed` or
`row_item_parent_missing` stops the step, naming the row. Do not re-spec or mint
a differently cased id. One CAS owns the spec intent and relationships; an
interrupted owner can rerun the same call. A losing call leaves at most its bare mint.

No Queue table, ticket heading, kickoff section or registry row is written.
Every run reports a registry delta in column order
`stem (session N) | status | opened | last stamp | merge target`, without reading
or writing the registry. `file --new` prevents double-charting.

**Item lint** rechecks the newest spec with
`python3 ~/claude-toolkit/skills/orchestrate/pre_seat_lint.py --item <ID> [--db PATH] [--spec-event N] [--scratch DIR]`.
It runs the same contract check before its design checks; legacy specs without
a contract retain their no-contract pass. No classifier runs in either mode.
Scratch records remain exclusive human-readable artifacts, never authority.
Exit 1 is a content refusal; exit 2 names an unreadable input, ledger or spec.

Self-demonstrating report entries (contracts go in their body files):
- X1: `**full** (MC-3 — schema+auth)`, Probe query → ABSENT, TAG BAU — existing isolation promise.
- X2: `**light** (MC-1 — docs)`, Probe closed issue → stale text present, TAG RECORDS — resolved outcome.

```
**X1**
contract: v3
INTENT: BOUNDED_EXPERIMENT
ORIGIN: AI-inferred(from audit-IC's already-documented per-user isolation contract in AGENTS.md; this closes a leak in existing confirmed behavior, not a new surface)
GOAL: RELIABILITY — user-data isolation is an existing promise; this closes a gap in it, not a new feature
OUTCOME: watchlist/alert queries never cross user_id boundaries; migration + cross-user regression test both pass ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**X2**
contract: v3
INTENT: MECHANICAL
ORIGIN: AI-inferred(from gh issue #48 CLOSED vs. stale AGENTS.md/audit-sweep.js text — a docs-drift bugfix)
GOAL: OBLIGATION — stale docs cost the next reader (or CHART) time re-deriving what's already resolved
OUTCOME: AGENTS.md and audit-sweep.js no longer reference closed issue #48 ⊢ runnable (doc grep)
QUESTIONS: none
DECISIONS: none yet
```

Keep both `DECISIONS: none yet` lines as structural placeholders forever.
Decision values go to ledger proposals at the review head, then to the
approved-proposal receipt after merge; readers use `row-item.sh decisions-show`,
never replace or interpret these markdown placeholders.
