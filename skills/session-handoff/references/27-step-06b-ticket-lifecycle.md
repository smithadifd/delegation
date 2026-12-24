### 6b. Ticket lifecycle write-back — Notion comment + Lane flip (BY3)
Must-do 6 (sharpen-brief roadmaps/sharpen-headless-wave-2026-09-02.md
§ Success criteria A7): a ticket split by triage stays one ticket with
several rows behind it; it closes when its last row is terminal, and its
outcome is written back as a comment. This step is that rule, mechanized —
a sibling leaf off step 6's completion, the same relationship step 6a's
wake-up report has to it (both run after the SoT has landed; neither depends
on the other). **Depends on BY1's `notion_tasks.py` `comment`/`set-state`
verbs** (the dedicated AI Coding Tasks database, its `Lane` select) — this
step targets that database, never a shared tasks database.

**This is the WAVE-path half of a two-path write-back split** (`ai-coding-
tasks` § *Scope: this skill's single-ticket path vs the triage-wave path*):
a Ready ticket worked end-to-end via a direct `ai-coding-tasks` invocation
writes its own outcome + Lane/AI Label back inside that skill's own Phase 7
and never touches this step; this step only ever fires for tickets that
became Queue rows via a triage-wave CHART → ROLL, and is correctly a no-op
when this session's ledger carries no `ticket:`-citing row.

**What this step is, and is not.** It is a Notion write-back over the just-
completed session's own newly-closed rows, never a second scan of every row
this wave has ever closed. **It is not** the queue's own Lane-triage
mechanics (BY4/BY5's territory) — this step only ever moves a ticket from
`In-wave` to `Done`/`Review`, never the reverse and never any of the other six
lanes.

**Assembling the input (this close's own job, the same "fed already-derived
data" shape `pr_count_autodiff.py` uses — `ticket_lifecycle.py` derives
nothing about which rows cite a ticket or what their outcome is; it only
decides what follows from what it's handed).**
1. From step 3's own per-item outcome table (**this session's own stamp
   only** — never a prior session's, already-appended stamp), take every row
   whose contract `ORIGIN` cites `ticket: <notion page id>`
   (`ticket_lifecycle.extract_ticket_id`) and build one record per row:
   `{row_id, ticket_id, outcome: <this session's own outcome token for it>,
   new_this_session: true, comment_text: <the row's own outcome line, exactly
   as step 3 stamped it>}`.
2. For every DISTINCT `ticket_id` collected in step 1, locate every OTHER row
   with `python3 ~/claude-toolkit/skills/_lib/sot_rows.py grep <resolved-sot>
   'ticket:\s*<escaped-id>'`. This keeps cross-queue coverage while
   returning only a line-numbered, 160-character-capped match list. For each
   hit, page its container with `sot_rows.py section <resolved-sot> --queue
   <letters>`, `--roll <letters>`, `--sessions --last <N>`, or `--heading
   '<exact ## heading prefix>'`; derive that row's most recent outcome from
   its paged session-ledger stamp. Each such row is `{row_id, ticket_id,
   outcome, new_this_session: false, comment_text: null}`. Step 2b's ledger
   decision-receipt audit still governs terminality; never use a markdown
   decision value to infer a terminal outcome.
3. Feed the union of (1) and (2) to `ticket_lifecycle.plan_ticket_lifecycle`.

**The seam itself (declared before implementation; `ticket_lifecycle.py`'s own
module docstring carries the full reasoning).** A ticket whose every citing
row (from step 2 above, not only step 1's new ones) reads a terminal outcome
— `DONE` / `MERGED` / `PARKED-FINAL` / `MOOT` — flips its `Lane` to `Done`,
or to `Review` when any of those terminal rows is a (final) `PARKED` row. A
ticket with any non-terminal citing row is left alone entirely: it "stays
In-wave" — no write, not a redundant re-set to a lane it should already be
sitting in. Every row from step 1 (this session's own newly-closed,
ticket-citing rows) gets exactly one outcome comment, regardless of whether
its ticket flips this close or stays open. Any outcome token this module does
not recognize is fail-safe non-terminal (never triggers a flip on an
ambiguous read) — see `is_terminal_outcome`'s docstring.

- **Report first, same as everywhere else in this step.** Dry-run (no
  `--write`) prints the plan — which comments would post, which tickets would
  flip, and to what — via `ticket_lifecycle.py`'s plan mode, which makes NO
  subprocess call and touches nothing. Never chain plan→apply in one breath.
- **`--write`/`--apply` (headless: implied, same as step 6) executes it**:
  `python3 ~/claude-toolkit/skills/session-handoff/ticket_lifecycle.py <rows.json>
  --apply` — a ticket's own comment must post successfully before its lane
  flip is even attempted; if that comment fails, the flip is skipped
  entirely (recorded as its own `failed` entry, not silently dropped) so a
  ticket's Lane never reads `Done`/`Review` while its own outcome
  commentary is still missing. This gate is per-ticket only — a different
  ticket's comments and flip proceed normally regardless.
- **Fail-forward, never a close-blocking STOP** (brief A10: no retries,
  fail forward — the same posture this loop's whole failure
  policy already commits to). One ticket's failing comment or lane-flip call
  is logged (the CLI's `failed` list, nonzero exit) and every other action in
  the plan still runs; the close reports the failure and moves on, it never
  retries and never halts on it.
- **This step writes to Notion, never to the wave-SoT.** It is not one of
  step 6's four scoped edits and does not compete with them for that budget —
  the same "a different file, the count does not move" reasoning the
  NEEDS-YOU scratchpad's write already established, applied here to a
  destination outside this repo's SoT entirely.

**Verification.** `python -m pytest skills/session-handoff/tests/test_ticket_lifecycle.py`
covers the seam (the row's own three fixtures: one live row stays In-wave;
both-terminal flips Done with two comments; one PARKED flips Review) plus the
extraction/terminality helpers and the fail-forward execution layer. Nothing
in the suite calls the real Notion API or spawns a real `notion_tasks.py`
subprocess — `_run_notion` is the one stubbed seam.

