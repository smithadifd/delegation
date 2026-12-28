## Gotchas

- **Post-close work re-opens the mirror obligation — refresh it in the same
  breath, every time, and report the verdict, unprompted (step 7, AJ12b).**
  `--write` is not the last word: when the session does ANY further
  state-changing work after the handoff has run (banner items cleared live,
  extra merges, a promotion, a supervised apply), the follow-up is not done
  until all three surfaces moved together: the action itself → a dated
  **post-close addendum** on the session's SoT ledger stamp (**plus §6
  itself when the action makes a kickoff conditional false** — since AS5 the
  resolution is written there and extracted from there, never rendered
  straight into the mirror) → a refreshed mirror (this session's OWN
  per-session file under `handoff_mirror_path`, AJ12a — banner rows dropped
  AND renumbered, kickoff conditionals resolved to what is now true, the
  paste-block re-extracted from §6 — plus the regenerated union index so the
  glance-path reflects it too; never another session's file). A cleared ask still
  showing on the Desktop is the NEEDS-YOU failure inverted — resolved work
  that looks outstanding, or a kickoff that re-litigates a gate already
  cleared. The
  mirror refresh is part of the follow-up action, never a separate later
  step. **The refresh is now mandatory AND self-reporting** — step 7 is what
  actually re-derives, diffs, sweeps, and states the verdict; an unreported
  refresh counts as not done, so this entry states the "why," step 7 states
  the mechanics and the enforcement.
- **A close can die with NOTHING on either surface, and the exact failure
  that did it is outside the retry-or-surface rail's reach — the 2026-08-18
  13:05 incident.** That close hit two consecutive 529s and the session ended
  right there: no report, no ledger stamp, no mirror write, no trace anywhere
  Andrew would think to look, and it was only diagnosable after the fact
  because `handoff_mirror_path` holds session-147 and session-149 files but
  **no session-148** — the vanish is visible as a hole in a sequence, never
  as anything the close itself said. **The rail (Safety rails, AZ10) was
  prompted by this incident but does not close it, and must not be read as
  though it does:** the retrieved transcript shows zero `tool_use` blocks in
  the entire dead session — the 529 hit the parent's own top-level inference,
  before any step in this flow ever ran, so there was no tool-level call for
  the rail to retry or surface on. The rail covers the narrower, more common
  case where a *step* fails mid-flow; it does nothing for the case where the
  *session itself* never gets past its own first inference call. That
  harness-level gap — detecting a close that never ran at all — was
  chartered separately, as a "close didn't land" detector keyed on exactly
  the missing-mirror-file signature this incident left behind. **Update
  (BB4, claude-toolkit#145): the bookend-open half now IS this skill's own
  prose — see § Flow step 1's Mirror-gap check, which reads that same
  signature at the next OPEN** — only the faster, sub-bookend-cycle
  launchd-watcher variant is still chartered separately, out of this
  skill's reach.
- **Read literally, "retry once, then surface" sounds like the trace write is
  just another step in the normal sequence — it isn't, on purpose.** For the
  tool-level failures the rail does cover, the trace write is deliberately
  **first**, ahead of anything else this skill would otherwise try next, and
  it goes to `report_dir` immediately rather than waiting for step 6's
  end-of-flow write ordering — and when it also needs the Desktop, it lands
  in its own distinctly-named file, never the standard per-session file step
  6 regenerates whole (Safety rails, AZ10, "why it targets the report, not
  the mirror, first").
  No `report_dir` in the `harness_paths.py` print means stop and show its stderr reason, never the default folder.
  A close in trouble cannot be trusted to still be
  running by the time it would otherwise get around to writing something
  down, and the standard mirror file cannot be trusted to still hold what was
  written to it once step 6 runs its own normal pass over it.
- **The tell for a SHARPEN-class ask is that YOU wrote the options.** A close
  under time pressure reaches for an `AskUserQuestion` because it is the
  instrument at hand, and a well-shaped election around an invented option
  space is *more* dangerous than a badly-shaped one — the ceremony makes the
  guess look sound, and the record launders it into `CONFIRMED`. If the
  alternatives came from this session rather than from Andrew, it is a
  sharpening topic (step 3b(a)). Shaping the options better cannot convert a
  requirement into an election.
- **Don't schedule a sitting for something a one-minute election settles.**
  Over-routing wears the costume of diligence and spends a 15-30 minute block
  of the scarcest resource in the loop; `sharpen` will refuse the topic and
  hand the drafted election back, one round trip later than honest
  classification would have. The reviewer's `RESOLVABLE-NOW` verdict is
  evidence about this direction, not just the escalate direction.
- **A scheduled sharpening session is not a cleared gate.** It stays in the
  banner until the mini-brief carries its dated `RATIFIED` stamp — not when
  the sitting is booked, not when it runs, not when a draft exists. Treating
  "the session is scheduled" as an answer is the same fail-open as treating an
  asked-but-unanswered question as one.
- **The doc lies by omission.** The SoT's `## 0. State notes` exists
  precisely because the queue tables go stale mid-session. Always re-derive
  outcomes from live `gh`, then reconcile — a row still showing "GATED" may
  already be unblocked by a merge the doc never recorded.
- **Exit codes through pipes.** `gh ... | tail` reports tail's code, not gh's.
  For anything gating a DONE/BLOCKED call, capture the real result.
- **Fable is a moving target.** The "reserve Fable for surgical review" rule is
  policy, not a model fact — confirm the
  current Fable posture against the standard/memory before recommending it, and
  always give the Opus fallback for the judgment seat.
- **Don't over-write the SoT.** Four scoped edits only: append the stamp (with
  its cross-stamps — item-level, plus the one registry row on a primary close),
  mature prior
  `pending` rows in place, replace §6, and (AZ12) backfill a `contract: v3`
  block for a live-chartered, discriminator-eligible DONE row that has none.
  Resist "tidying" the queue
  tables — striking closed rows is fine, restructuring is scope creep (and
  clobbers Andrew's own edits). Maturation flips only the skill's own `pending`
  tokens, nothing else; the AZ12 backfill only ever adds a block beneath the
  **session-ledger stamp table** the row's DONE outcome lives in (never a
  queue table — the live-chartered shape has none) — it never touches a row
  that already has one, and it never edits either table itself.
- **The registry lives at the primary SoT even when this close doesn't.** The
  reflex is to look for `### Active waves` inside whatever file the path arg
  named and, not finding it, to report the SoT as malformed — or to helpfully
  create the table there. Both are wrong and the second is worse: a second
  registry is the two-tables-one-authority failure the registry exists to end.
  Side and project SoTs have no registry table by design (rule 5); read the
  real one at `sot_path`'s configured default, and when the row needs to move,
  **report the delta rather than reaching across to write it** (rule 7) — the
  same "one file per run" line the mirror's own ordering rules hold.
- **A quiet close still stamps the registry row.** "Nothing shipped" is not
  "nothing to record": `last stamp` is how a reader tells a running wave from
  an abandoned one, so a judgment-only or zero-merge close advances it exactly
  like a heavy one — the same reason the `Calibration:` line has a `NONE`
  token instead of being omitted. And the row's `status` moves only on what
  this close made true; a wave is not `closed` because its queue emptied, only
  because its survivors landed (rule 2) or it was stood down.
- **The maturation window keys on the MERGE date, not "today."** `pending
  (matures …)` = `mergedAt + 7 days` (the squash-merge date from `gh`). Stamping
  it from the handoff date over-counts the window. And "no revert *yet*" is not
  clean — the row stays `pending` until the window actually closes at a later
  handoff (trust-ladder §1).
- **Undated §3/§4 entries read as oldest.** The SWEEP-trigger age branch treats
  an entry with no `(added: …)` stamp as maximally old — so a lot with legacy
  undated lines reads as *fired* until a SWEEP git-blame-backdates them. That is
  intended pressure, not a bug; don't "fix" it by guessing dates at handoff time.
- **A decision-debt item's age comes from its OWN origin, not its latest
  mention (T11).** A `Needs-design-first` line restated verbatim at every CHART
  close as "carried" looks fresh every single time; its true age is when it (or
  its pre-rename ancestor) first entered the SoT, which can be materially
  older. Same failure class as the P8 wanfix four-sweep miss in
  `wave-current.md` §3 (four sweeps read the *script default* instead of the
  *live container env* because the surface text looked unchanged) — don't
  compute decision-debt age from the freshest paraphrase; when the true origin
  is unclear, the maximally-old fallback applies.
- **Mixed-class cells take the highest MC.** A `Constraints/gate` cell naming
  more than one `MC-N` (e.g. "MC-2 refactor + MC-3 index migration") stamps at
  the **highest** — a mixed PR is judged as its top class (trust-ladder §4). The
  extract regex grabs the leading tag; scan the whole cell for the max.
  **Do not delete this entry as a duplicate of
  `references/merge-classes.md` § *Merge-class per row*.** It is an **external
  contract surface**: `skills/chart-wave/SKILL.md` (§ Ceremony & merge-class)
  asserts that *"consumers scan the WHOLE cell for every `MC-N` token and take
  the maximum — both `orchestrate` and `session-handoff` do this"*, and since
  AW11 moved the parse rule into that reference, this restatement is the only
  place the claim still resolves inside SKILL.md. A future widening cut that
  removes it silently breaks chart-wave's cited dependency without any grep
  going red.
- **Stamp voice matches the doc.** Terse, dated, SHA-cited, drift-flagged, now
  also **class-and-maturation stamped** (MC + `pending (matures …)`) — read the
  existing stamps first and match them; extend the ledger format per T2, don't
  reinvent it.
- **Pre-v3 rows have no contract block — don't backfill one.** A queue row
  charted before this retrofit landed (or by a session that hasn't adopted the
  `contract: v3` shape yet) has no GOAL to parse. List it in the HANDOFF
  projection with its Item text and flag "no intent contract on file";
  read any ledger decision receipt independently. Guessing intent or decisions to
  look complete is exactly the failure v3 exists to prevent. **Reconciled with
  step 2c's backfill (AZ12, 2026-08-19 — the two stood in unstated tension
  until the review that landed AZ12 named it):** 2c never targets a genuinely
  pre-v3 row. Its scope discriminator requires the row's siblings (its queue's
  other rows, or its own session-ledger stamp's other rows when it has no
  queue row) to already carry a `contract: v3` block — a signal a pre-v3 row
  or pre-v3 queue can never produce, since nothing carried one before
  2026-07-21. A row failing that discriminator IS this entry's case,
  unchanged: list it, flag "no intent contract on file," never fabricate.
- **The ORIGIN diff checker is retired, not an authority grant.** Its pure
  spec-value policy runs through chart lint on the newest ledger spec. Existing
  election authorship rules remain unchanged; a deterministic lint pass is
  neither classifier certification nor permission to rewrite an election.
- **A PR-less DONE row is exempt from the draft-PR-and-review gate — don't
  invent a `gh pr view` call for a row with no PR.** Step 2e's gate only ever
  reaches a row that carries a PR (report-only-by-charter and no-PR-by-design
  rows, the same BA16-shaped class 2b/2c both already carve out, have nothing
  for `gh pr view` to inspect), and only a row this session's own step 3 is
  stamping DONE for the first time — never the SoT's already-merged history
  (a merged PR's `isDraft` is trivially `false` forever, and AZ7's own
  "no backfill" rule already governs a pre-convention row's missing
  `**Review:**` block; re-checking either would manufacture exactly the flood
  2b's first unscoped run had to be narrowed away from). Widening this gate's
  scope to "every DONE row, ever" is the same mistake, twice inherited.
- **The decisions digest is a transcription, not a summary.** Read the
  receipt with `row-item.sh decisions-show <ID>` (common harness/agent
  options, configured ledger), never a markdown `DECISIONS:` value.
  Render its indexed lines and final canonical pointer together; do not fetch
  the PR to fold rationale back in. Missing, malformed or unreadable receipts
  are step 2b findings, not permission to infer an empty decision set.
  `row_item_decisions_waived` means an explicitly waived row goes to
  NEEDS-YOU, not an invented digest line. A missing reviewed-head binding
  cannot be repaired by proposing after merge.
- **An untagged wave is not a zero-growth wave.** The tag discipline started
  mid-history, so the three most recent waves usually include some charted
  before it. Treating their rows as non-growth silently tanks the ratio and
  fires a checkpoint on an artifact of the rollout; back-classifying them from
  their titles inflates it and is the gaming §2 warns about. Both are wrong the
  same way — the honest render excludes them, names the exclusion, and says
  `INSUFFICIENT DATA` until three tagged waves exist. Expect the first several
  closes after the wiring lands to print exactly that.
- **The checkpoint's state lives in the stamps this skill already writes —
  so a skipped `**Calibration:**` line breaks the next close.** The
  one-outstanding rule has no database; it re-reads prior ledger stamps. Drop
  the line "because nothing happened this close" and the next handoff finds a
  history gap and suspends the checkpoint machinery. The quiet state has its
  own token (`NONE`) precisely so "nothing happened" is still recorded, and the
  token grammar is exact for the same reason — a paraphrase is not a valid
  stamp, because the next close's validation is a token scan, not a reading
  comprehension exercise.
- **`ESCALATED` means the ask has been made, not that it is still being
  made.** The tempting reading of "the 8-week backstop escalates the open
  checkpoint" is that escalation is a *condition* of being past the horizon, so
  every post-STALE close re-announces it. That turns one ask into a weekly
  drumbeat on an item that is slow to action — a full
  calibration is a 30–45 minute sitting, and nagging does not shorten it. The
  request is made once per period, terminal until the next ratification; the
  card keeps the STALE fact visible without the banner re-litigating it. The
  place staleness *is* supposed to change behavior is CHART, per §2 Authority
  — not the closer's banner.
- **A calibration-declared checkpoint id is a reservation, not a standing
  instruction.** `calibration.md` names `CAL-CHK-1` and keeps naming it after
  `CAL-CHK-1` has been answered — the declaration does not clear itself. Read
  unconditionally, that reuses the id on the *next* cycle, which is the first
  cycle after the one it was written for. Honour a declaration only while its
  id is unconsumed, and fail closed (allocate, stamp the defect) the moment the
  document has fallen behind the ledger.
- **A sitting kickoff that re-asks the merge cap is a records defect, not
  caution.** The cap question was ruled at #92 and the re-ask was flagged at
  #120. Asking it again reads as diligence and is actually an election spent on
  settled ground — cite trust-ladder §4 and state the count. The genuinely
  open questions in a big sitting are order, conflicts, and live reach; ask
  those instead.
- **A banner shown once doesn't count as "at open and close."** Step 3b(a) and
  step 5b are two separate renders, not one banner referenced twice in prose —
  the whole point is that a skimming reader who only reads the end of the
  output still sees it.
- **`codex exec` has one canonical home.** The kickoff and any reconciliation
  call must use and cite the matching form at
  `~/claude-toolkit/skills/orchestrate/references/codex-exec-form.md`. That
  reference owns the pins, tier defaults, stdin rule, repository exception,
  worktree grant and served-model constraint. The ledger still records both
  levers — an unrecorded tier reads as an inherited default.

