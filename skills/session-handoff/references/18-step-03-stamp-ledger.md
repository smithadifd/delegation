### 3. Stamp the just-completed session (the ledger)

**Exactly one heading.** Draft the reconciled stamp for step 6's stage-1 file,
whose first line is `## Session #N`. Reserve the literal bounded delivery
region at the end. `delivery.py --stage1` reads it without modifying it and
finalizes its owned result in a separate final stamp.

```text
<!-- close-stage2:start -->
delivery: pending stage2 adapters
<!-- close-stage2:end -->
```

This pending line records unfinished delivery; it does not predict success.
After the adapters execute, `delivery.py` may replace only that line.
For a headless envelope close, place the three exact lines printed by
`headless_close.py envelope-plan` in this same canonical stamp outside the
bounded delivery region. They name the continuation, configured report
directory, and Desktop mirror no-ops; the report line names its scratch path.
`delivery.py` requires these lines before it writes any delivery output.


Build a per-item outcome table over the rows worked, with merge class
(MC-0..MC-4) and outcome. The final stamp is the session record.

Before stamping, run `row_state_writeback.py --row <ID> --pr <owner/repo#N>
--head <head> (--merged <sha>|--draft|--receipt <text>) --harness <H> --agent <A>`
with the configured ledger. Decision writeback requires the merge's
`--receipts <scratch>/receipts` and full merged PR head, writes only the ledger
receipt, and never repairs markdown. Rerun an interrupted valid writeback with
the original return/store. An unbound or unreviewed merge takes a row-local
`decisions-waiver` note, never a late proposal; `decisions-show` names waived
rows for NEEDS-YOU.

When the resolved `sot_path` is a regular file, run
`row_state_lint.py <sot_path> --db <DB>` as today:
`merged_without_receipt`, `decisions_receipt_malformed` or
`decisions_ledger_unreadable` blocks the stamp; no configured ledger refuses
`decisions_ledger_not_configured`. Otherwise skip that historical lint and
print exactly one `row_state_lint skipped: no SoT at <path>` line. Ledger-only
rows' receipts are gated on the merge path; no absent-SoT fallback is needed.

Run this check before creating the stage-1 stamp (substitute the resolved paths):

```sh
if [ -f "<sot_path>" ]; then
  python3 skills/session-handoff/row_state_lint.py "<sot_path>" --db "<DB>"
else
  printf 'row_state_lint skipped: no SoT at %s\n' "<sot_path>"
fi
```

Each row-state outcome is one bounded, fail-open row-item call: merged or
DONE/LANDED/MERGED receipts close; drafted or other receipts link the PR;
PARKED/BLOCKED/HELD/HOLD receipts block with their reason in the same batch.
No item is minted and close does not link a PR. Loop-managed state stays
with the loop. An owed decision records nothing. A refusal prints one
`ledger close dual-write refused:` line; surface it without undoing the
completed merge. Never fall back to markdown.

**The stamp's formats are in
`~/claude-toolkit/skills/session-handoff/references/ledger-formats.md`
([in-repo](references/ledger-formats.md)) — open it by that absolute path (§
Sources) and read it before writing the stamp.** It carries, verbatim: the five outcomes (**DONE ·
DEFERRED · BLOCKED · ROUTED · HELD**) and what each record must contain · the
maturation stamp `pending (matures <mergedAt + 7d>)` and step 2a's
`matured <date>: clean|dirty` forms · the mandatory one-per-stamp
`**Calibration:**` line, its fixed grammar and its nine-token table · the
`(added: YYYY-MM-DD)` rule for new §3/§4 entries · the stamp voice and how the
stamp lands in the doc. **How a row's class is parsed and which class to record
is in `~/claude-toolkit/skills/session-handoff/references/merge-classes.md`**
([in-repo](references/merge-classes.md)) — its § *Merge-class per row* (the
mixed-cell max-MC rule, the reviewer-verified final class, the `MC-?` fallback).

**Orchestrator-error stamp — mandatory, every ledger entry this skill writes
(BM11, the BL14 election at the 2026-08-26 wave-3 retro).** Alongside the
`**Calibration:**` line above, every stamp this step writes carries one more
fixed, one-per-stamp line, tallying this session's own orchestrator errors by
the three catch-attribution labels (step 6 § *Catch attribution*, normative —
read its scope note before filling this line; never invent a fourth label or
collapse the first two back into "self-caught"):

```
Orchestrator errors this session: N — n orchestrator-caught · n lane-caught · n externally-caught
```

`N` is the sum of the three counts, and all three print even at zero — the
same "never let a number hide" discipline as the SWEEP-trigger breakdown and
step 4's decision-debt census. A session with no orchestrator error still
writes `Orchestrator errors this session: 0 — 0 orchestrator-caught · 0
lane-caught · 0 externally-caught`, never silence: an absent line reads as
"not counted," a present zero reads as "counted, found none," and those are
not the same claim. **Scope — orchestrator errors only, never a builder
bug.** This line counts errors made by the orchestrating seat itself. A
lane-found *builder* bug — something a reviewer or codex pass catches in a
builder's own diff — is a different population and is never folded into `N`;
step 6 § *Catch attribution* states the boundary in full. **`externally-caught`
is timestamped to the session that makes the catch, never backfilled onto a
prior session's already-landed stamp** — a later session catching an earlier
session's error counts that catch in *that later session's own* `N`, not a
rewrite of the earlier session's line (the same no-backfill discipline as the
per-reviewer attribution rule, AZ7, and the `(added: …)` dating rule).

**Per-reviewer attribution (AZ7, going forward only).** When the orchestrator
has written a `**Review:**` block into the PR description — its hand, at the
moment both the fresh reviewer and codex have returned (`orchestrate` §
*Review-attribution record*, modeled on § *Decision write-back*'s
actor-and-moment precedent) — transcribe it into that row's ledger record
verbatim — the same read-from-the-PR-body discipline as every other
reconciled field (step 2), never invented and never inferred from an
unstructured "LGTM." A row reviewed before this convention existed carries no
such block and gets none; it is **never** backfilled onto an older stamp. The
exact grammar, the inversion-vs-contested-reading distinction, and the
single-reviewer form are in
`~/claude-toolkit/skills/session-handoff/references/ledger-formats.md`
([in-repo](references/ledger-formats.md)) § *Per-reviewer attribution* — open
it by that absolute path (a relative `references/…` does not resolve at
runtime; § Sources) and read it before stamping a reviewed row.

**Row state has one home.** Close each item through `row-item.sh`; do not
cross-stamp queue tables, old session sections, supervised lists or calendar
gates. A rerun uses the same keyed outcome rather than rewriting history.

**Registry delta, every close.** Report this episode's row in column order:
`stem (session N) | status | opened | last stamp | merge target`.
Do not write the registry on either a primary or a side close. Do not infer
another episode's status. Report missing evidence instead of inventing dates.
