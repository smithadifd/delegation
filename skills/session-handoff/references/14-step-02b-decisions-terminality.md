### 2b. Decision-receipt terminality (the closer audits the roller)

Read decision values only from the ledger. The markdown `DECISIONS: none yet`
is a structural placeholder, never a decision value and never replaced.
Before review the orchestrator derives V from the builder return and writes
`row-item.sh decisions-propose <ID> --value <V> --head <head40>`; after merge,
`decisions` resolves the reviewed head inside the verb and copies that head's
proposal into the receipt. A proposal alone is not a post-merge receipt.

The receipt has three terminal classes: indexed records with a final canonical
`<owner>/<repo>#<PR>` pointer; `none — no material decision this build
(builder-attested, transcribed YYYY-MM-DD)`; or, for PR-less DONE rows, records
with a final `<sot-file>.md § Session #<N>` pointer or `none — no material
decision this execution (orchestrator-attested at the #<N> stamp, transcribed
YYYY-MM-DD)`. The PR body or session stamp holds the verbatim rationale;
the receipt is the index. The executor's PR-less attestation still needs the
independent stamp verification below.

**Identifying a BUILT row (this is the crux — a check that flags an unbuilt
row is wrong, full stop).** "BUILT" means the row's ledger outcome is
**DONE** (`standards/trust-ladder.md` §4 — merged, or already-done) at some
session-ledger stamp already in this wave's SoT — this session's stamp
(step 3) or a prior session's, already appended. The other four outcomes —
DEFERRED, BLOCKED, ROUTED, HELD — are by definition **not built**: nothing
shipped, so absence of a receipt is not a DONE-row defect and must not be
flagged here. **When a row's built-ness
is genuinely ambiguous** (a ledger stamp this pass can't confidently parse,
or a row worked across more than one session with a mixed record), **this
check fails closed: it flags rather than stays silent**, labeled
"ambiguous BUILT status, flagged for a human read" — never "assume unbuilt
and skip." Silence here reproduces the exact gap that let a BUILT row pass
its own self-check unnoticed; an over-flagged row costs a glance, an
unflagged one costs the loop its record.

Build that population from section pages, not a whole-document scan:

```
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --queue <current>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --sessions
```

The queue page supplies current contract blocks and PARKED dispositions; the
session pages supply DONE outcomes and session-stamp pointers. Reuse these
pages for every audit in this chapter.

**The check itself.** For every row whose ledger stamp reads DONE, run:

```
bash scripts/row-item.sh decisions-show <ID> --harness <harness> --agent <closer>
```

Use the configured ledger (`--db` or `LEDGER_DB`); omit `--head` because
this is a receipt read. Reuse the row-local result in step 3b rather than
re-reading markdown. Resolution is `rm-<ID>` when present, otherwise `<ID>`.

- Exit 0 prints exactly `DECISIONS: <value>`. Use that value only.
- Exit 1 `row_item_decisions_none` or `row_item_not_found` on a DONE row:
  record `<ID> — DONE, no ledger decision receipt (writeback missing)` and
  block the close stamp. Do not substitute a proposal or markdown value.
- Exit 1 `row_item_decisions_waived`: the row's own `decisions-waiver` note
  names an unbindable historical/hand merge. Report the waived row under
  NEEDS-YOU; it contributes no digest decision. It is not a fabricated
  receipt and does not license a malformed receipt.
- Exit 2 (including `row_item_read_failed`), exit 3
  `row_item_decisions_malformed`, timeout or off-grammar output: name the
  failure and block the stamp. Missing/unreadable ledger never falls back
  to markdown.

`row_state_lint.py --db <DB>` independently enforces `merged_without_receipt`,
`decisions_receipt_malformed` and `decisions_ledger_unreadable`; without a
configured ledger it refuses `decisions_ledger_not_configured`. A row-local
waiver disposes only of the absent-receipt finding, printing
`row_state_lint: decisions_waived <ID> <reason>`.

The old markdown-placeholder and pointer-grain findings do not apply: receipt
grammar already requires a final canonical pointer for records. The closer
never reconstructs a rationale from that pointer and never repairs markdown.

**PR-less DONE verification.** Resolve the receipt's session-stamp pointer
(or the empty form's `#<N>`) and confirm the named stamp contains the claimed
`Dn:` set or orchestrator-empty attestation. Session numbers are
`[1-9][0-9]{0,5}`. An unresolved pointer or a stamp lacking the claimed record
is a self-certification finding, not terminal on the executor's say-so.
This verification retains the PR-less class's 2026-08-27 adoption scope and
the named BA16 retroactive exception; archived stamps remain read-only.

**Repair boundary.** Step 2b surfaces gaps, never authors decision values.
For a merged row, `unbound`, `unreviewed`, `mismatch` or `malformed` is not
repaired with a proposal written after merge. The orchestrator records
`row-item.sh note <ID> '<reason>' --key decisions-waiver` with common
harness/agent options; `decisions-show` then names that waived row. An
interrupted, valid writeback may be rerun with the original return and the
merge's scratch receipt store. PR-less direct writes use `decisions --value`
without PR/store/head options and refuse an item holding a PR link.

A valid receipt (and, for PR-less rows, verified stamp), an explicit waiver,
or a row not DONE produces no terminality finding. A row lacking an intent
block is considered by step 2c's backfill rules; that never supplies a
decision value from markdown.


**Confirm-pass terminality audit (CD8 — the closer audits pre-spawn lint parks).**
For every current-wave `PARKED` disposition caused by pre-spawn lint
(disagreement, independently derived `UNRESOLVED`, or an UNSURE/malformed
lint return), require the same ledger entry to carry both
`linter: <label>` and `confirm: <label>` alongside the contract's real
label. This is the read-side enforcement of `orchestrate/SKILL.md` § 3a
and § 7: the cheap linter cannot finalize a park by itself. Missing either
verdict is an incomplete disposition, not a terminal park; name the row
and missing field, stop the close before its SoT stamp, and resume only
after the independent confirm pass has run and its actual verdict is
transcribed. Parks created for a dependency, calendar gate, or explicit
Andrew decision are outside this audit unless their own reason says
pre-spawn lint caused the disposition.

