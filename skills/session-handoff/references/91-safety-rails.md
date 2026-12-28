## Safety rails (non-negotiable)

- **One process and one stamp.** A fresh `--kind CLOSE` process performs the full ritual, writes exactly one `## Session #N`, and runs delivery.


- **Docs/reporting plus scoped write rails.** Reads live `gh`/CI/log state;
  writes the SoT markdown, its own report and the configured handoff mirror.
  NEVER a wrapper, plist, launchd job, scheduler, secret,
  `inventory/automations.md`, or a deploy. No `merge`; the only push this skill
  may perform is the `sot_commit` landing of the SoT itself.
- **Overload-class tool failures retry once (bounded pause), then surface —
  a close never lets a tool-level failure vanish (AZ10).** Scope, stated
  precisely because a future reader must not extend it past what it actually
  covers: this rule applies to every step in this flow that shells out
  through a **tool call the parent can observe fail** — `gh`, `codex exec`,
  an MCP call, the Artifact-publish tool, and the `close-escalation-reviewer`
  sub-agent spawn (step 3b) are all real instances, because each surfaces
  back to the parent as a `tool_use` result the parent's own logic can
  inspect and react to. **It does NOT cover, and is not claimed to cover, the
  parent's own top-level inference failing** — an API error on the call that
  is producing this very session's own next turn, with no `tool_use` block
  anywhere for any rule to catch, because no code in this skill ever ran.
  That is what actually killed the 2026-08-18 13:05 close: the retrieved
  transcript shows two assistant turns, each `API Error: 529 Overloaded`,
  zero tool calls in the entire session — the skill was never read. **This
  rule does not close that incident and does not claim to.** That gap is
  real, is a different (harness-level, not tool-level) failure class, and
  was chartered separately as its own row — a "close didn't land" detector
  that notices a missing mirror file, the way session-148's absence between
  session-147 and session-149 in `handoff_mirror_path` made the 08-18
  vanish visible after the fact. **Update (BB4, claude-toolkit#145): the
  bookend-open half of that detector has since shipped, in this skill's own
  prose, at § Flow step 1's Mirror-gap check** — it reads that same
  missing-mirror-file signature at the next OPEN; only a faster,
  sub-bookend-cycle (launchd-watcher) variant remains supervised wrapper
  work outside this skill's reach. Nothing below substitutes for that
  detector.
- **Retry scope — 529/429 only, one retry, with a pause, never zero-delay.**
  On an overload-class error (HTTP `529` `overloaded_error`, or `429`
  rate-limit) from a call in scope above, retry that one call **exactly
  once**: honor a `Retry-After` value if the error carries one, else pause a
  fixed 30 seconds before retrying — never immediately. An instant retry
  right after a 529 is close to ritual, not resilience: the runtime's own
  internal retry has typically already spent minutes on the same call before
  the error ever surfaces, and the observed overload window outlasted even a
  human-paced retry (the 08-18 incident's own manual retry, ~75 seconds
  later, hit the same 529). A short bounded pause at least gives the window a
  chance to clear; the count still caps at one — retrying without bound
  against an already-overloaded upstream is its own failure mode.
- **Surfacing scope is wider than retry scope — every error return from an
  in-scope call is surfaced; only 529/429 is retried.** Retrying a
  non-overload error would risk masking a real defect (unchanged reasoning);
  staying silent on one reproduces this row's own failure mode with a
  different trigger. So a `gh` non-zero exit (including a `403` — GitHub's
  actual primary rate-limit response, not `429`), an MCP timeout, a
  `codex exec` non-zero exit (including a `400` on a rotted model pin — a
  live risk once a dispatch drifts from
  `skills/orchestrate/references/codex-exec-form.md`), an Artifact `409`, or a `500`/`502`/`503` from any
  in-scope call is **never retried** by this rule but **is always surfaced**
  the same way an unretried 529/429 is (below) — once, immediately, no loop.
- **Where the trace lands, and why it targets the report, not the mirror,
  first.** On any in-scope call failing after its retry (or, for the
  non-retried classes above, on its one failure), before attempting anything
  else this skill writes one dated line —
  `CLOSE FAILURE <YYYY-MM-DD HH:MM ET>: <step name> failed (<error>) — <what
  was being attempted>` (local time, ET — matching every other dated token in
  this file) — to **`<report_dir>/<date>.md`** (`report_dir` from the
  `harness_paths.py` print), a surface this skill already writes every close
  and whose write does not depend on the SoT edit succeeding.
  No `report_dir` in the `harness_paths.py` print means stop and show its stderr reason, never the default folder.
  The **same line also
  ships in the close's own final message** (the surface the NEEDS-YOU banner
  and step 7's verdict lines already own — never only the transcript).
  **The mirror per-session file is deliberately NOT this trace's immediate
  target:** step 6 (§ Handoff mirror) regenerates that file **whole** every
  time it runs, so an emergency write there is destroyed the moment step 6
  next completes normally — exactly the branch this failure most often lands
  on (below), which makes an immediate write to the standard file fatal to
  its own purpose, not just redundant. Where the Desktop glance-path still
  needs the trace before, or independent of, a normal step-6 pass, it is
  written as its **own, distinctly-named file** in the mirror directory —
  `<YYYY-MM-DD>-<sot-stem>-CLOSE-FAILURE-<HHMM>.md`, never the standard
  `-session<N>.md` shape — so step 6's whole-file regeneration of the
  *standard* per-session file can never touch it. The union index already has
  a rule for exactly this case (step 6 § Union index: "a file whose name
  doesn't match the convention... still listed, as an unrecognized/legacy
  entry sorted last — never silently excluded"), so this file reaches
  Andrew's glance-path through the existing regeneration, not a new
  mechanism.
- **What happens next is branch-specific, never left to guess.** A failure in
  a **read-only** step (step 2/2a recon, a
  codex second-review call, or the close-escalation-reviewer spawn) is
  written to `report_dir` + the final message + a distinctly-named mirror
  file as above, **and** is folded into the normal step-3 ledger stamp as a
  records defect (stamped for SWEEP, the same shape every other close-time
  defect uses) — so when the close continues degraded and step 6 runs its
  own normal, complete regeneration of the standard per-session file, that
  regeneration already carries the defect note; there is no second,
  conflicting write to reconcile. A failure **inside the SoT write itself**
  (one of step 6's or step 7's four scoped edits — widened from three at
  AZ12, § What this skill is) stops the close from
  attempting any further scoped edit — but this skill has **no transactional
  mechanism across the four edits** (each is a separate file edit; nothing
  here provides atomicity, and asserting "never partially applied" would
  claim a guarantee this skill cannot back). Instead, the trace names exactly
  which edits are confirmed-applied, which are unconfirmed, and which were
  never attempted — e.g. `SoT edits at failure: (1) ledger stamp — confirmed
  applied. (2) pending-row maturation — not attempted. (3) §6 replacement —
  not attempted. (4) live-chartered contract-block backfill — not attempted.`
  — and stamps a records defect for SWEEP to reconcile the
  doc's true state against the four-edit contract, because only a live
  re-read of the doc afterward can confirm what actually landed. On this
  branch, step 6 never reaches its own normal report/mirror writes, so
  `report_dir` and the distinctly-named mirror file are this close's only
  trace; the standard per-session file is left exactly as the last successful
  close wrote it — never claimed as refreshed.
- **The equality assertion (step 6, AS5) has no defined outcome for the abort
  branch above, and doesn't get one invented.** Its two documented non-pass
  states — mirror disabled; mirror write failed — don't describe a close that
  aborted before there was new §6 content to extract in the first place. On
  this branch, report the assertion as `not run — SoT write aborted
  (retry-or-surface failure, AZ10)`, the same non-pass discipline the other
  two cases already use — never inferred as a pass by the absence of a diff,
  and never silently omitted.
- **Report-first.** Show the SoT diff before writing; `--write` only after.
  The single exemption is step 7's post-close §6 conditional resolution,
  which is gated on that `--write` having already happened, bounded to
  resolving conditionals to what is now true, and reported with its verdict
  (step 7 § write gating) — a dry-run-only close writes no SoT from step 7
  at all, and reports the resolution as owed instead.
- **Four scoped SoT edits (widened from three at AZ12); maturation stays in
  its lane.** The write-back is
  exactly (1) append the ledger stamp — with step 3's item-level cross-stamps
  and, on a primary close, its wave-level one, this episode's `## 0`
  Active-waves registry row — (2)
  mature prior `pending` rows in place, (3) replace §6, (4, AZ12) write a
  `contract: v3` block, beneath the **session-ledger stamp table** it
  reconciles (re-targeted from an earlier "beneath the queue table" draft —
  the live-chartered shape has no queue-table row to be beneath, only a
  ledger row), for each row step 2c identified as **live-chartered** — DONE,
  no block anywhere in the SoT, and passing 2c's v3-era sibling discriminator
  (never a raw pre-v3 sweep) — marked `(live-chartered #<session>,
  transcribed at close)`, all six v3 keys, `DECISIONS: none yet` retained as a
  structural placeholder. Decision values live only in ledger receipts;
  step 2b reads `decisions-show` and verifies the PR-less session-stamp form.
  Backfilling an intent block never invents or repairs a receipt. The
  maturation edit touches ONLY the skill's own prior `pending
  (matures …)` tokens — never a queue table, an Andrew note, or another
  session's prose — and never restructures the doc. **Edit (4) touches only a
  row that has no block at all** — a row that already carries one, however
  thin, is never rewritten by this edit.
  **Why widening to four is safe:** it fires only on rows already stamped
  DONE and discriminator-eligible (nothing is authored for work not yet
  decided, and nothing is authored for a pre-v3 row); it only fills an
  absent block, never overwrites an existing one; and it produces the
  identical block shape `chart-wave` already produces every wave, so no new
  format enters the SoT — transcription of what already happened, not
  authorship of what to build.
  **This never authorizes the ROLL to write queue tables.** Edit (4) is
  performed exclusively by `session-handoff`, at close. The ROLL writes
  ledger proposals/notes, never markdown decision values or the contract's
  other five keys except the narrow `ORIGIN` exception (`orchestrate`
  § *Safety rails*). A row still open or still being
  worked mid-ROLL is never eligible for edit (4) — only a row this wave's
  ledger already stamps DONE is.
- **The Active-waves registry is read from its ONE home — the primary SoT
  (`sot_path`'s configured default), never the resolved SoT** (registry rule
  5). A path arg redirects the stamp, never the registry; a side/project SoT
  having no registry table is normal, never a finding.
- **It is written only on a primary close, one row, its own, inside edit (1)**
  (rule 7). A side/project close **reports a registry delta and writes
  nothing** — one file per run is the rail. Never re-status, re-stamp or tidy
  another episode's row; never reconstruct a missing or unparseable table;
  never hold the close over either. An unregistered stem — including a mirror
  filename whose `<sot-stem>` matches no row (rule 3) — is a reconciliation
  finding stamped in the ledger, then either opened as a row (primary close) or
  stated as a delta (side close), never fixed by renaming the mirror to fit a
  row that isn't this wave.
- **Question sinks are READ-ONLY to this skill, and a note may never be
  acted on.** The close never writes, creates, renames or prunes a sink.
  Acting on free text because its intent looks obvious converts a
  channel deliberately denied credentials into a privileged act
  performed by a session that holds them — the escalation this rail exists to
  close. An answer never moves authority either: it merges nothing, deploys
  nothing, and promotes no rung.
- **The wake-up report MINTS NOTHING (step 6a).** It hands existing question references to `question_socket`; the declared adapter owns read-only attachment checks, rendering and sending. No adapter means a named `no_transport_declared` skip, continued parking, zero sends and no retry. A broken declaration never falls back. The adapter checks required environment names without resolving secrets or putting values in socket records. A failed attempted send retries once, including unknown outcomes; it never fails the close. Delivery's presence stamps remain compatibility reporting, not receipts.
- **Live state overrides the doc.** Every reconciliation conflict is a ledger
  line, not a silent doc-trust.
- **Provider-honest.** Model ids and the pinning/routing policy come from
  `standards/model-routing.md`, never from assumptions baked into this skill.
- **Supervised/Andrew-only work is surfaced, not scheduled — and dated.** §3 and
  §4 items land in the ledger as HELD/BLOCKED-on-whom; the emitted kickoff
  explicitly tells the next session to skip them. Every NEW §3/§4 entry this
  handoff surfaces carries `(added: <today>)` so the SWEEP trigger stays
  evaluable (backdating legacy undated entries is a SWEEP's `git blame` job, not
  the handoff's). When the SWEEP trigger is due, the emitted next-kickoff is a
  SWEEP — which likewise ships nothing, reconciliation only.
- **Memory is read, not gardened.** Index reconciliation is `memory-gardener`'s
  job — point the user there, don't rewrite memory here.
- **The v3 Andrew-facing layer is report-only — it introduces no SoT edit type
  of its own.** The
  NEEDS-YOU banner, the HANDOFF projection, and the wave-card artifact (step
  3b/5b) render as part of this skill's own report output — the four scoped
  SoT edits (step 6, § What this skill is; widened from three at AZ12) are
  unchanged and exhaustive. **"Exhaustive" bounds the
  edit TYPES, not the number of write events**, and two of the four are
  legitimately touched a second time in the post-close window: the
  **ledger-stamp addendum** (the Gotchas entry has always mandated it) and,
  since AS5, a **§6 conditional resolution** when post-close work makes a
  kickoff conditional false (step 7 sub-step 3 — resolved in §6, then
  extracted to the mirror, never resolved on the mirror alone). Both are the
  same sections under the same scoping rules; neither is a new edit type,
  and nothing else in the SoT is rewritten at any point. The `## 0`
  Active-waves registry row (step 3) is likewise not a new type: on a primary
  close it is the wave-level instance of the cross-stamp discipline edit (1)
  has always carried — the same reason stamping an item's `## 3` twin was never
  counted as its own edit — and on any other close it is not an edit at all,
  only a reported delta.
- **Decisions digest is receipt-sourced ONLY.** Step 3b renders
  `row-item.sh decisions-show <ID>` output with common harness/agent options
  and the configured ledger; no `--head` and no markdown decision read.
  The receipt is an index: render its one-liners and final canonical pointer,
  never open the PR to paraphrase rationale or infer an unrecorded decision.
- **Receipt terminality is checked at every close (step 2b).** A DONE row
  without a receipt is a reconciliation finding; unbuilt rows are not
  flagged for absence. Ambiguous BUILT status fails closed. An unreadable
  ledger or malformed receipt blocks the stamp. PR-less receipts additionally
  require verification against their session stamp. An explicit row-local
  `decisions-waiver` note disposes only of absence, never malformed data;
  `decisions-show` names `row_item_decisions_waived` and the closer puts the
  row under NEEDS-YOU. Neither lint nor close compares markdown values,
  invents a receipt or treats a post-merge proposal as repair.
- **NEEDS-YOU banner is mandatory at OPEN and at CLOSE, every handoff.** Not
  conditioned on the SWEEP trigger, not conditioned on session type — this
  generalizes v2's SWEEP-packet shape to every ROLL/CHART/SWEEP this skill
  closes (`delegation-loop.md` § v3). A banner entry missing its effort,
  unblock, or default-consequence field is not valid — fill it in, don't drop
  it.
- **The NEEDS-YOU scratchpad is APPEND-ONLY, and only positive evidence
  resolves an entry (BG3).** `<roadmaps>/needs-you.md` is the durable
  record the banner renders from (steps 3b(a)/5b). An entry is never deleted,
  never edited away, never re-numbered — it moves to `## Resolved` with a dated
  line naming how. **An entry this close's aggregation simply stopped surfacing
  is not resolved**; only a positive ledger or scratchpad record resolves one.
  Silence leaves it open, deliberately: an ask that quietly disappears from a
  file built to stop asks disappearing is the one failure that would teach the
  reader to skim past real findings. Append-only permits adding a missing
  mandatory field to a malformed entry and permits nothing else that touches an
  existing value. A scratchpad that cannot be read is loud and costs durability,
  never the banner — the aggregation is a complete fallback source and the close
  never blocks on this file.
- **Dedup on `key:` across the WHOLE file, and a `## Resolved` entry is a
  tombstone (BG3).** Before appending, match the ask's key literally against
  every section, `## Resolved` included. A settled ask that a later
  aggregation independently re-derives must hit its tombstone and stop — never
  be minted as a fresh `NY-<n>`, which would resurrect an answered ask in the
  banner and spend Andrew's attention on a decision he already made. Reopening
  a tombstone requires explicit positive reopening evidence (his word, or live
  state falsifying the `resolved:` line), keeps the original id and key, and is
  this skill's alone — an aggregation re-surfacing the topic is not evidence.
- **Classify ELECTION vs SHARPEN before posing any close-time question**
  (step 3b(a); `delegation-loop.md` § *Elicitation demarcation — ELECTION vs
  SHARPEN*, normative). A SHARPEN-class ask — one whose outcome is what the
  question is trying to learn — is **never** posed as an `AskUserQuestion`
  election and never acquires an option list this close invented; it ships as
  a banner entry scheduling a sharpening session (`sharpen`), in the same four
  fields. The guard binds both ways: a bounded, reversible call with a real
  option set stays an election, and is never promoted to a sitting because
  sharpening sounds more careful. Both mis-routes spend the same scarce channel
  this banner exists to protect.
- **Scheduling a session decides nothing; only a RATIFIED brief does.** A
  sharpening session's mini-brief carries no `ORIGIN` authority until Andrew
  stamps it `STATUS: RATIFIED <date>` **and that stamp passes the four-part
  authority check** (`sharpen` § Ratification — one status line, a real
  non-future date, a filled-in payload; an unverifiable stamp reads as
  unratified) — the lineage rule, unchanged. Until
  then the banner entry stays live, and it is decision debt counted **once**,
  at the §4/needs-design entry it already lives in — never as a second census
  member (step 4).
- **Mint no new session type or vocabulary for this routing.** Kickoffs stay
  CHART / ROLL / SWEEP; a sharpening sitting is emitted as the existing Fable
  judgment block naming `/sharpen <topic>` (step 5). No `SHARPEN` kickoff
  keyword, no third `QUESTIONS:` type, no sixth `ORIGIN` form — an operator doc
  must not assert authority its normative source lacks.
- **Use the five existing `ORIGIN` forms:**
  ```
  ORIGIN: verbatim-Andrew "<quote>" (ref) | structured-election(<instrument>) <five-field record> | AI-inferred(from <what>) | AI-invented | sharpen-transcript <five-field record>
  ```
  The standard's fifth-form condition is: “`sharpen-transcript` recognizes a `/sharpen` interview answer as `CONFIRMED`-bearing origin — the same standing as `verbatim-Andrew` and `structured-election(<instrument>)` — when **both** observable legs hold: (1) **recorded** — the answer carries the same five fields an election needs: Andrew's words verbatim, the question they answered, the date, and what was on the table; and (2) **shape-settling** — those words settle the row's `OUTCOME` *shape*, not merely name its problem.” A transcript answer failing either leg does not confirm the row.
- **The calibration SoT is READ-ONLY, and the gauge widens nothing.** Step 4
  reads `calibration.md` for the declared mode, band, cadence, STALE horizon,
  and dated `CAL-CHK-n` answer stamps; it never writes that file, and never
  writes a checkpoint anywhere except the one `**Calibration:**` line inside
  its own session-ledger stamp (step 3 — scoped edit 1). The write-back stays
  exactly the four scoped SoT edits. A checkpoint's *answer* is transcribed
  into `calibration.md` by a calibration/transcription sitting, never by this
  skill.
- **The gauge measures declared-vs-actual, and prints the list.** The mode
  comes from the ratified calibration, not from a preference for growth: an
  unratified or MAINTAIN calibration turns the gauge OFF, and a STALE one makes
  it advisory. Untagged rows are excluded and named, never back-classified.
  Every ratio ships with its growth-row list (`calibration.md` §2's F6
  hardening) — a bare percentage is not a valid render.
- **One outstanding checkpoint, one reminder, one escalation — derived, never
  invented.** At most one `CAL-CHK-n` outstanding at a time; the reminder
  budget is exactly one; the STALE backstop escalates **once per calibration
  period** and `ESCALATED` / `FULL-CALIBRATION REQUESTED` are **terminal**
  until a new calibration is ratified — a post-STALE close never re-escalates
  and never re-enters the banner. Ids are consumed forever across all periods:
  a calibration-declared id is honoured only while unconsumed, and a declared
  id `≤ max(consumed)` **fails closed** (allocate `max+1`, stamp a records
  defect) rather than reusing a number.
- **The checkpoint history is validated in two tiers, and every failure
  resolves toward silence.** Recoverable defects (a duplicated
  `MINTED`/`REMINDED`, two outstanding ids) have a stated conservative
  resolution, so the machinery keeps running under it. Unrecoverable ones (a
  `**Calibration:**` line that stops appearing mid-period, a contradictory
  token sequence) stamp `UNVERIFIABLE — <reason>` and **suspend**
  mint/remind/escalate. Both tiers stamp a records defect for SWEEP; both let
  the close complete and the gauge print — a records defect never blocks a
  handoff, the same way a mirror failure never blocks the SoT write. All
  validation is period-scoped, so a defect cannot outlive the calibration it
  occurred under.
- **The decision-debt line is mandatory at every close, promoted or not
  (T11).** Step 4 always prints count + oldest, even when nothing promotes —
  a shrinking or growing count is itself signal. Scope is fixed by
  `delegation-loop.md` § v3 Decision debt: `## 3` + `## 4` + `Needs-design-first`
  + open BLOCKING questions — DEFAULTABLE questions, `pending (matures …)`
  maturation rows, date/event-conditioned PARKED rows, and a ledger outcome
  stamped DEFERRED/BLOCKED/ROUTED that is not HELD are never debt (a HELD row
  IS debt). Items older than 21 days promote into the NEEDS-YOU banner at
  **both** bookends and stay promoted every close until decided or explicitly
  dropped with a reason — never silently re-parked. **The banner renders only
  the oldest 5 in full, rolled up thereafter (T11 volume control, step
  3b(a))** — the census line above is never capped, only the banner's
  full-detail display is.

