### 6. Write-back (dry-run FIRST)

**Stage-1 first; no SoT write.** Show the proposed stamp, ledger outcomes,
kickoff and report before `--write`. The report-only default files no row
state and creates no stamp. Never chain report and write without that review.

Under `--write`, after the final fresh-state guard below:
1. Draft a UTF-8 stamp whose first line is `## Session #N`, with no other
   session heading and exactly one pending bounded delivery region.
2. Exclusively create
   `<report_dir>/<date>-<sot_stem>-session<N>-stamp-stage1.md`:
   `python3 ~/claude-toolkit/skills/session-handoff/stage1_stamp.py write --path <stage1-file> --session <N> --from <candidate-file>`.
   Identical bytes are a no-op; different bytes refuse `stage1_exists`.
   Envelope closes use the envelope report directory and include its exact
   stamp lines before creation. Invalid input writes nothing.
3. Record due maturation through `row-item.sh note --key matured` (step 2a).
   Row state and decision receipts use step 3's ledger verbs, not table edits.
4. Save the single rendered kickoff to
   `<report_dir>/<date>-<sot_stem>-session<N>-kickoff.md`. This file supplies
   delivery's optional `--paste-block`; do not render a second copy.

Rows are filed with their specs at chart time. Do not backfill contracts,
cross-stamp old sections, update a registry row or replace a kickoff section.
The stage-1 file remains unchanged; delivery writes the finalized `-stamp.md`
and `session.closed`. After an interruption, rerun from the same stage-1
bytes and receipt inputs; a conflicting final stamp refuses replacement.
  - **`train=<id>` on a landed row's write-back (merge train).** A row that
    landed as a member of a merge train carries `train=<id>` beside its
    merged head, the id `scripts/train-pr.sh form` made (`<YYYYMMDD>T<HHMMSS>Z-<6 hex>`, the
    `train/<id>` branch and the `trains/<id>/` manifest directory; the
    `merge-pr.sh` digest line shows ` train=#<train PR> <i>/<N>`). A row that merged alone writes the
    field empty (`train=`), never omitted and never a guessed id. The
    train's own pull request is not a row and is never stamped as one.
  - **Final fresh-state guard — immediately before any stamp write.**
    After showing the report and proposed stamp, but before creating the
    stage-1 file, re-read each drafted PR's `headRefOid` with
    `gh pr view --json headRefOid`; re-sample `omp usage`, the Grok Build meter,
    Codex 7-day, and the live Claude plan meter (`python3
    ~/claude-toolkit/scripts/lanes/anthropic_usage.py`, DE8); then run
    both checks below. The scripts make no live calls:
    the close supplies their JSON. **Both must print `PASS` and exit `0`; a
    `FAIL` (exit `1`) or process error is a STOP. There is no write-before-guard
    path, including headless `--write`.** A failure means rewrite the drafted
    stamp from the fresh values, re-render the report and diff, and repeat this
    guard before writing.

    **PR-head SHA re-read.** Assemble `{"drafted": [{"pr_ref", "stamped_sha"},
    ...], "live": [{"pr_ref", "headRefOid"}, ...]}` and run:

    ```
    python3 ~/claude-toolkit/skills/session-handoff/pr_head_sha_check.py
    ```

    Every live `headRefOid` must be a full 40-hex OID. A drafted 7–40-hex SHA
    passes only when that live OID starts with it, case-insensitively; never
    accept a truncated live OID or reverse-prefix match. A missing drafted PR
    counterpart, malformed token, or mismatch stops the write. An empty drafted
    list passes; extra live-only PRs are ignored.

    **Meter resample.** Assemble `{"stamp": {"omp_usage",
    "grok_build", "codex_7d", "anthropic_usage", ...}, "step9": {the
    same keys, just sampled}}` and run:

    ```
    python3 ~/claude-toolkit/skills/session-handoff/step9_meter_resample.py
    ```

    The live sample must carry nonblank normalized values for the three
    REQUIRED keys (`omp_usage`, `grok_build`, `codex_7d`), even when the
    stamp omits one. A stamp claim on one of those three that goes
    unresampled, a null/blank required sample, or a normalized mismatch
    stops the write. Empty stamp meters pass only with a complete, nonblank
    required sample; extra live-only sample keys are fine.

    `anthropic_usage` (read fresh via `anthropic_usage.py`, DE8) is
    carried on the same stamp/sample pair but is **advisory, never
    close-blocking (DE8 r2)** — informational at seat open exactly as this
    board already is, never gating here either. A missing, blank, or
    `UNAVAILABLE` `anthropic_usage` sample never stops the write;
    `UNAVAILABLE` is that script's own documented failure value, a
    legitimate recorded reading rather than a missing one. A stamp claim
    about it that the fresh sample cannot confirm is still printed, on
    both PASS and FAIL, so nothing is silently dropped — it just never
    turns a PASS into a FAIL. The reason: the endpoint behind it is a
    third-party service outside this repo's control, and on an outage a
    close could transcribe the failure two equally natural ways — pasting
    the tool's own `UNAVAILABLE` string (a gate that treats it as required
    would let that through) or leaving the key off entirely (the same gate
    would hard-stop the write) — so whether the write completed would come
    down to chance on exactly the kind of outage this meter exists to
    survive.

    Record a catch here with its attribution (step 6 § *Catch attribution*),
    same discipline as the other close-blocking rails. The focused fixtures are
    `tests/test_pr_head_sha_check.py` and
    `tests/test_step9_meter_resample.py`.

    **PR-CI wall time.** Print the successful `pull_request` run distribution
    for every repository covered by this close, using the close's time window:

    ```
    python3 ~/claude-toolkit/skills/session-handoff/ci_wall.py --repo <owner/name> [--repo <owner/name> ...] --since <start-ISO> --until <finish-ISO>
    ```

    The report groups by repository and workflow and prints median, p90, and
    `n`; an empty interval prints `n=0`. This is a read-only measurement and
    does not gate the write.
- **Headless: `--write` is implied, and the PUSH stops (§ Headless-close
  mode).** The "stop here and let Andrew read it" gate above is a
  human-in-the-loop step with no human in the loop, so a headless close still
  produces the report and proposal first, then performs the same ledger and
  stage-1 writes without waiting — logged `headless-implied: --write`.
  The no-SoT-write boundary and remaining rails are unchanged. **The push is a
  separate question and it currently STOPS:** run
  `headless_close.push_gate`, and while BX10's scoped git-guard exception
  (`GIT_GUARD_ALLOW_PUSH_REPOS`) is unmerged the verdict is
  `STOP-AND-REPORT` — leave the diff on disk, say exactly what is missing,
  and never attempt an unscoped push or skip the step silently (ADR 0020
  § *Amendment — 2026-09-02* GRANT items 1 and 4).

  **The NEEDS-YOU scratchpad retains its existing write discipline.**
  Its reconciliation (step 3b(a): appends, resolutions and creation when absent)
  is shown with the proposal and applied only at `--write`.
  Exactly four kinds of scratchpad write remain permitted:
  (a) **append** a new entry; (b) **move** an
  entry to `## Resolved` with a dated `resolved:` line, or back to
  `## Open asks` with a dated `reopened:` line on explicit positive reopening
  evidence, keeping its original id and key either way; (c) **add** a missing
  mandatory field to a malformed entry, carrying the same marked estimate the
  banner rendered (step 3b(a)'s malformed case — an addition only, never a
  rewrite of a value the entry already has); (d) **create** the file, seeded
  from this close's aggregation, when it does not exist. Two rules bind all
  four: **append-only** — nothing is ever deleted, edited away or re-numbered,
  and (c) adds a field rather than changing one — and **positive evidence
  only**, so a close never resolves an entry its own aggregation merely stopped
  surfacing, and never reopens one just because an aggregation re-derived it.
  No SoT landing or `sot_commit` operation accompanies it.

  **Immediately after that needs-you write at `--write`, sync its decision
  events to the configured ledger:**
  `python3 ~/claude-toolkit/skills/session-handoff/needs_you_ledger_sync.py
  --needs-you <roadmaps>/needs-you.md --db <ledger.db>`. Resolve the existing
  ledger DB from `--db` or the CLI's `LEDGER_DB` environment variable; if
  neither is set, report exit `2` (`ledger not configured; dual-write skipped`).
  When this close recorded a structured close-time election, add
  `--election '<JSON>'` with
  `ask_key`, `question`, `chosen`, `chosen_description`, `rejected`, `scope`,
  `quote_ref`, and verbatim `quotes`; `quote_ref` must name an existing
  `utterance.captured` event. Open-asks entries become open decisions with
  an ask; `## Held by Andrew` entries become blocked decisions with no open
  ask, as `ledger import` maps them. The command does not edit markdown. Exit `2`
  means no ledger DB was configured; exit `3` means an entry, the append or
  the evidence was refused. An entry the ledger refuses (for example an
  edited key) is skipped while the other entries are still appended, with
  one `ledger sync refused:` line per refused entry. Either exit is
  **STOP-AND-REPORT for the ledger half**: surface its reason lines and
  leave the completed markdown write standing. The
  markdown scratchpad remains the source through Phase 3.

  **Write order.** Create the validated stage-1 file and kickoff file first,
  then run delivery from those files. The final stamp, report and own Desktop
  mirror derive from this one close. No SoT diff is produced or checked.
  ORIGIN, registry-row, in-seat-build and stamp-first diff rails are not run
  on this ledger-only write path; their read-only modules remain available
  for historical SoT readers.
- **Header-preservation check — same rail, second defect class (#199 error 4,
  2026-08-26).** The ORIGIN check above guards a value silently changed; this
  one guards a boundary silently deleted. #199's close added NY-17 to
  `needs-you.md` with an Edit whose `old_string` spanned into the next
  section's own `## Held by Andrew` header and whose `new_string` dropped
  it — the deletion survived a committed-and-pushed commit and was found only
  by an unprompted extra check (foundry `0f15e2c`), after the ledger's own
  error tally had already landed. Nothing mandated would have caught it. On
  every `--write` close, for the NEEDS-YOU scratchpad when edited, run

  ```
  git -C <repo> diff HEAD -- <file> | grep -E '^-#{1,6}[ \t]'
  ```

  **Zero hits is the only mechanical pass.** This check covers column-zero
  ATX headings followed by whitespace in the scratchpad.
  A hit is a heading this close deleted or rewrote; unless this close
  explicitly owns that heading's removal (state which edit, in the ledger
  stamp), STOP: revert the hunk, restore the heading, record the violation
  with its catch attribution (below), re-run the check, then land. Same
  discipline: the check gates the scratchpad landing and
  writes nothing.
- **PR-count prose auto-diff — same rail family, but session-data-driven
  rather than diff-driven (NY-29(c); session #221's own incident).** A
  SoT `git diff` cannot catch this defect: #221's own close read
  "... landed at recommend rung across 15 PRs in 4
  repos (serotine ×7 incl. one live-directed follow-up, claude-toolkit ×6,
  foundry ×1, feed-condenser ×1) ..." — a hand-carried repo-group tally
  (7+6+1+1=15) that was internally self-consistent as WRITTEN (the diff
  alone shows nothing wrong) but never actually counted against the real
  per-item list: the true count was 16 (the toolkit sub-count undercounted
  by one — six named, seven actually merged), and the mismatch went
  unnoticed until the next session's own merge-sitting kickoff independently
  derived 16 and filed the gap as an inherited-claim delta
  (`wave-current.md` § Session #223 SWEEP #45, CHART input (e): count the
  list you emit mechanically before writing any total, and print the
  count). Only the close itself — never a diff grep — holds
  "what the real list was," at the exact moment step 3 builds the per-item
  outcome table from step 2's live recon. So this check takes that
  already-derived list as an argument, the same division of labor
  `draft_review_gate.py` (NY-29(a)) keeps with `gh pr view`: it calls `gh`
  nowhere and a test never mocks one. Run it once step 3's per-item table is
  built and BEFORE printing this close's own header/summary sentence (the
  "`<N> PRs in <M> repos`" claim every ROLL/CHART close's ledger stamp
  prints — `wave-current.md`'s own established convention, e.g. § Session
  #226: "7 PRs in 3 repos"):

  ```
  python3 ~/claude-toolkit/skills/session-handoff/pr_count_autodiff.py
  ```

  fed on stdin (or a file arg) `{"prose": "<the sentence you are about to
  print>", "items": [{"item_id", "outcome"?, "pr_refs"?}, ...]}` — `items`
  is step 3's own per-item table, one entry per row this close is stamping
  this session, each carrying the `<repo>#<number>` pointer(s) its own DONE
  record already names (a bundled/multi-row PR shares one pointer across
  its rows — `pr_count_autodiff.py` counts it once, never once per row).

  **`PASS` and exit `0` is the only mechanical pass; `FAIL` (exit `1`) is a
  STOP naming BOTH numbers** — the prose's claimed total and the table's
  real, distinct-PR count, plus the table's own PR list, so the close can
  see which count to trust. Recount and rewrite the sentence (the prose is
  almost always the one that's wrong — it's the hand-carried side) and
  re-run before printing it — never print a total this check has not
  passed. **A close whose header/summary prints no PR-count claim at all is
  untouched** (a PR-less DONE row, a CHART close with nothing yet merged) —
  the check has nothing to contradict (`pr_count_autodiff.py`'s own
  docstring, § the no-claim case); this is not a mandate that every close
  print such a claim, only that a claim which IS printed cannot contradict
  its own table.

  **A "no claim" reading fails closed when the prose is PR-count-shaped
  anyway (PR #216 review fix; both the fresh reviewer and codex
  independently found this).** The first version of this check treated
  every unparsed prose as "no claim, pass" — which silently no-opped on
  every real merge-sitting close (session #188 "7/7 PRs MERGED across 4
  repos", #192 "9/9 PRs MERGED across 4 repos", #196 "7/7 PRs merged
  across 5 repos"): the strict pattern required "PRs" immediately next to
  "in"/"across", and none of these real closes are worded that way. That
  was the exact "no claim found -> silent false PASS" bug this row exists
  to close, and it hit precisely the close type that actually lands PRs.
  Fixed: the pattern now tolerates a verb between "PRs" and the connector,
  AND a `None` parse additionally checks for PR-count-shaped language near
  a repo count that still failed to parse — if that language is present,
  the check FAILS closed naming neither number (there is nothing to
  compare — that IS the failure) rather than staying silent. Recount by
  hand or widen the pattern; never treat "I couldn't parse it" as "there
  was nothing to check." Record a catch here with its attribution (below),
  same discipline as the other rails. `check_pr_count_autodiff`
  implements the accounting as a pure function (`extract_prose_pr_total` /
  `table_pr_total` / `_looks_like_unparsed_pr_count_claim` are its three
  parts); `tests/test_pr_count_autodiff.py` carries the fixtures,
  including the #221 shape itself replayed (prose claims 15, the real
  per-item table counts 16 — STOPs naming both), the three real
  merge-sitting sentences above (parse correctly and are checked for
  real, not silently skipped), a fail-closed case on prose the pattern
  still cannot parse, and a matching stamp that passes — this row's own
  OUTCOME.
- **Calibration-line write-rail check — a retained defect class
  (retro-elected, § #256 (m); § #255 (i)).** This rail guards the
  `**Calibration:**` line's own fixed grammar (`SKILL.md:1570`,
  `references/ledger-formats.md` § *The `Calibration:` line*) — #254 and
  #255 both stamped that line with **prose in the `CAL-CHK:` token slot**
  instead of one of its nine fixed forms, and nothing caught either one.
  On **every** `--write` close, run this alongside the other rails,
  against the same diff:

  ```
  git -C <sot-repo> diff HEAD -- <sot-file> \
    | python3 ~/claude-toolkit/skills/session-handoff/calibration_line_rail.py
  ```

  No flags — unconditional, primary or side close alike. **`PASS` and exit
  `0` is the only mechanical pass; `FAIL` (exit `1`) or the process
  erroring is a STOP**, same discipline as the origin/header/registry
  rails. A `FAIL` means at least one ADDED `**Calibration:**`
  line fails `validate_calibration_line` — the token slot holds prose
  instead of one of the nine fixed CAL-CHK forms, the `mode`/`growth-share`
  segments don't match their own fixed shape, or the `packet:` clause is
  present without a `MINTED` token (or a `MINTED` token with no `packet:`
  clause) — each reported individually, same as the other rails. A diff
  that stamps no new `**Calibration:**` line is untouched by this rail.
  Record the violation in this close's own ledger stamp with its catch
  attribution, same as the other rails. `calibration_line_rail.py`'s
  `check_calibration_line_write_rail` implements this accounting as a pure
  function over `validate_calibration_line` (the line-level seam);
  `tests/test_calibration_line_rail.py` carries the fixtures, including a
  line with prose in the token slot (STOPs) and the canonical shape
  (passes) — this row's own OUTCOME.
- **Initiative gate write rail — mandatory on every close write.** Run the
  same shared rail over the rendered close report before the SoT lands:

  ```
  python3 ~/claude-toolkit/skills/session-handoff/initiative_gate_rail.py \
    --mode close \
    [--mapped-row <ROW-ID> ...] \
    <rendered-close-report>
  ```

  Pass `--mapped-row` once for every row in the closing Queue that maps to a
  live initiative; pass none only when no Queue row maps to one. `PASS` and
  exit `0` is the only write permission. `FAIL`, exit `1`, or a process error
  is a STOP. The check requires the ratified initiative-standing gate fields
  and the close's `this session/wave/sitting cleared:` update, while accepting
  a report with no INITIATIVE block only for the no-mapping case. Record a
  catch with the same attribution as the other close-blocking rails.
- **Close-ask write-rail check (CS10 — CQ7 re-minted CONFIRMED by the #342
  build-as-charted election; § *The close-ask rule holds in every mode*, above).**
  The mechanized version of that section's rule: FAILs when THIS session's
  own transcript carries a further structured election after the
  close-escalation-reviewer spawn (step 3b(a)'s escalation-review marker —
  the same sub-agent step 3b(a) runs unconditionally, in every mode), naming
  each offending tool-use. Unlike its diff-driven siblings above, this rail
  is transcript-driven: it takes a session JSONL PATH, never the SoT diff.

  ```sh
  python3 ~/claude-toolkit/skills/session-handoff/close_ask_rail.py [--spawn-ledger <OMP close spawns.tsv>] <this session's own transcript path>
  ```

  **Three outcomes, the same shape as `stamp_first_rail.py`'s.** `PASS` and
  exit `0` — the marker is present and nothing follows it. `FAIL` (exit `1`)
  — either the marker is absent (fail-closed: the rule cannot be verified
  without a boundary to check against) or at least one further election
  followed it: STOP, and if one did land it already rode the NEEDS-YOU
  banner on its conservative `park` arm, so nothing here is lost — it is a
  records defect, not a live block. `REFUSE` (exit `2`, distinct from
  `FAIL`) — the given path does not resolve under `~/.claude/projects/`
  (pass `--allow-path` for a fixture) or is not readable as UTF-8, the same
  fail-closed-on-the-wrong-kind-of-input discipline `omp_error_ledger.py`'s
  own guard uses (the CO4 sibling-guard rule, ported to this rail's own
  sessions root). `close_ask_rail.py`'s `check_close_ask_rail` implements
  the accounting as a pure function over `iter_tool_uses` (the ORDERED
  tool-use-event parsing seam) and `find_marker_index` (the escalation-
  review-marker seam); `tests/test_close_ask_rail.py` carries the fixtures,
  including this row's own three OUTCOME cases (none-after: passes;
  one-after: fails naming it; marker-absent: fails closed) plus the REFUSE
  cases (outside the sessions root, non-UTF-8, a missing path, a symlink
  escaping the root).
- **PR-head SHA check — same rail family, session-data-driven like the
  PR-count autodiff, run by step 6's final pre-write fresh-state guard
  (CC5; session #280 retro finding 2).** The rails above guard a value
  changed, a boundary deleted, a claim with nothing behind it, a write
  skipped, a prose count, a CI cell, and the Calibration-line grammar; this
  one guards a **PR-table head SHA that is not the live head** — three of
  them in one #280 stamp (typo, stale, nonexistent). The live re-read is
  `gh pr view --json headRefOid` per drafted PR; the close makes that call,
  then invokes `pr_head_sha_check.py` under § 6's mandatory guard.
- **Final meter resampling — sibling of the SHA check, in the same pre-write
  guard (CC5; session #280 retro finding 9).** Guards a **meter line carried
  from earlier in the sitting** rather than freshly sampled — #280 stamped
  Grok Build at 0% while it read 23% at write. Re-sample `omp usage`, Grok
  Build, Codex 7-day, and the live Claude plan meter (`anthropic_usage.py`,
  DE8); feed stamp vs sample into `step9_meter_resample.py` under § 6's
  mandatory guard. Only `omp usage` / Grok Build / Codex 7-day are
  close-blocking; the Claude plan meter is advisory-only (DE8 r2) — see
  § 6's *Meter resample* text above for why.
- **Catch attribution — three labels, never "self-caught" (#199 retro,
  2026-08-26).** Every orchestrator error a ledger stamp or A/B ledger
  records names which machinery caught it: **orchestrator-caught** (the
  seat's own reflection or an unprompted audit — evidence about the seat's
  vigilance), **lane-caught** (a review lane OR a mandated mechanical rail —
  the ORIGIN check, the header check, the registry-row check, the
  PR-count autodiff check, the stamp-first check, the close-ask check, the
  PR-head SHA check, the final meter-resample check above — doing its normal
  job: evidence about the system's design, not the seat; codex finding
  2026-08-26, a rail catch counted as seat vigilance would defeat the
  split), or
  **externally-caught** (Andrew, or a later session). "Self-caught"
  conflated the first two and overstated the seat: #199's honest tally
  re-read as 3 orchestrator-caught · 1 lane-caught · 0 externally-caught,
  not "4 self-caught".
  **Scope — orchestrator errors only, never a builder bug (BM11, the BL14
  scoping election, 2026-08-26 wave-3 retro).** These three labels attribute
  an *orchestrator* error specifically — one the orchestrating seat itself
  made. A lane-found **builder** bug — something a reviewer or codex pass
  catches in a builder's own diff, never in the orchestrator's own edit — is
  evidence about the builder/review loop, not the orchestrator, and is a
  categorically different count: it lives in that row's own review record,
  never here. It is **never** folded into `lane-caught` or either of the
  other two labels, and never summed into step 3's `Orchestrator errors this
  session:` line — that line's `N` counts only these three labels, over
  orchestrator errors alone, never a builder's. **Mixed-cause diffs are a
  judgment call, by cause, never by artifact location.** A collaborative diff
  both seats touched, or a builder correctly implementing an erroneous
  orchestrator instruction, is not classified by which diff it physically
  sits in: the reviewer or closer making the catch-attribution call traces it
  to whoever introduced the defect — an erroneous instruction is the
  orchestrator's error even when a builder's hand typed it; a builder's own
  misstep inside an otherwise-correct instruction is the builder's — and this
  is never mechanical; state the reasoning inline rather than defaulting to
  the diff's surface location.
- **Single-family record-only-docs batch receipt — mandatory on every close.**
  `merge-pr.sh` no longer writes this log: the merge gate has no one-family
  path. The required set is whatever earlier one-family merges left in
  `<canonical-receipt-store-parent>/single-family-docs-merges.log`, one intent
  line per attempt, beside the receipt store those merges used. A line may
  name a head that did not merge (a refused or failed merge, or an earlier
  head of a PR that merged later); the batch covers that head too. Never edit
  this log, and never reconstruct or copy it from seat output. The fixed
  grammar names the GitHub repo, PR and full 40-hex head:
  `merge-pr: single_family_docs https://github.com/<owner>/<repo>/pull/<n> head=<sha>`.
  Any non-empty line outside that grammar refuses; the stdout digest
  `merge-pr: merged ... squash single_family_docs` is not a log line. A
  missing log means no one-family merge was attempted and passes with no
  batch receipt; any other log read failure refuses.

  Run one GPT-family OMP batch lane. Its brief MUST require the output to
  open with the bare verdict line, to list every logged entry as the exact
  token `<owner>/<repo>#<pr>@<40-hex-head>` (it may note that a head did not
  merge), and never to quote a verdict line or write a `[BUG]` finding line.
  The batch writer takes evidence from that lane's `lane-result/v1` envelope,
  not from caller-asserted verdict or family flags:
  ```
  python3 ~/claude-toolkit/skills/session-handoff/single_family_docs_batch.py write \
    <canonical-receipt-store-parent>/single-family-docs-merges.log \
    <lane-result.json> <scratch>/single-family-docs-batch-gpt.json
  ```
  The writer sha-binds the envelope and its `output_path`, requires
  `completion_state=completed`, `exit_status=0`, and a served model that maps
  to the GPT family. It derives `verdict` from the output's first non-blank
  line, which must be exactly `VERDICT: APPROVE` or `VERDICT: CHANGES`;
  anything else refuses `single_family_docs_batch_output_verdict_not_first`.
  The rest of the output is closed: a later line shaped like a verdict (any
  case, optionally after `#` heading marks) refuses
  `single_family_docs_batch_output_verdict_conflict`, and a `- [BUG]` or
  `* [BUG]` line refuses `single_family_docs_batch_output_bug_line`, whatever
  the first line said. The lane's final `INTERVAL:` record is not a verdict.
  Its fixed schema is `claude-toolkit.single-family-docs-batch.v2`:
  envelope/output path and sha256, derived verdict, and entries with `repo`,
  `pr`, and `head`. It requires every entry's exact token in the output and
  creates the receipt once.

  Before the close lands, run the check with every batch receipt:
  ```
  python3 ~/claude-toolkit/skills/session-handoff/single_family_docs_batch.py check \
    <canonical-receipt-store-parent>/single-family-docs-merges.log \
    <scratch>/single-family-docs-batch-gpt.json
  ```
  A logged one-family merge counted only a Claude-family merge receipt, so a
  non-empty log always requires this one GPT-family batch envelope. The check calls
  no network command and no `gh`; it re-reads both evidence files, verifies
  their hashes, completed/zero-exit state, GPT family and the verdict grammar
  above with APPROVE, requires every exact entry token in the output, then
  requires exact coverage of the logged set. Any mismatch refuses by
  name. These receipts are close-only: never put them in the merge receipt
  store; `review_receipts.py` reads neither batch artifact.
- **Close records, final check:** after the other write rails, run
  `close_records_rail.py <close-stamp-or-diff> --scratch <scratch>
  --transcript <this session's own JSONL path> --headless` in a headless close.
  The launcher writes `permission-denials.json` only after the process exits,
  so the live JSONL is the source during the close; the JSON record is also
  checked when present. A denial is a `user` message `tool_result` with
  `is_error: true` and text saying permission or access denied, denied by a
  hook, hook denied/blocked/rejected, or user denied/rejected. Every such
  result's `tool_use_id` must occur as a whole ID in the session stamp or have
  a nonblank `reason` in the JSON record. An unreadable or missing source
  fails a headless close. The attended close may omit both sources. The
  headless mode is selected by `--headless` or the launcher's
  `CLAUDE_SEAT_UNATTENDED=1` environment variable.
- **Final stamp accounting:** run the close-records check above against the
  stage-1 stamp before delivery. No SoT commit window or `sot_commit` landing
  remains; this skill does not stage, commit or push a wave file.
- **Primary-clone clean (post-stamp):** `python3 ~/claude-toolkit/skills/session-handoff/primary_clean_rail.py --root <resolved-root>` — empty `git -C <primary> status --porcelain roadmaps/` or STOP, naming every stray path.
- **Handoff mirror (config `handoff_mirror_path`, default unset): per-session
  files + a regenerated union index (AJ12a).** `handoff_mirror_path` now names
  a **directory** (e.g. `~/Desktop/CLAUDE-NEXT/`), not a single file — this is
  the structural fix for the clobber class the old single-file design hit (a
  same-day double-write from two different sessions overwrote an ask that was
  still open). When set:
  - **Headless envelope:** use the `envelope-plan` report path under
    `SEAT_SCRATCH` for the wake-up report. Pass the usual `--report-dir`
    argument to `delivery.py`; it routes the local report and ledger to that
    same scratch directory and records the Desktop adapter skip. The three
    plan lines must already be in the canonical stamp. Do not try the
    configured report directory or Desktop even if either exists.
  - **Absent Desktop — skip and say so, never create it.** If `~/Desktop`
    does not exist (headless, remote, coworker machine), do not `mkdir` it
    and do not write the mirror or glance index. Stamp
    `mirror skipped (no ~/Desktop)` on the delivery line and continue —
    the ledger still lands. Run:
    ```
    python3 skills/session-handoff/delivery.py \
      --stage1 <stage1-file> --paste-block <kickoff-file> \
      --report-dir <config report_dir> \
      --wakeup-body <step 5b NEEDS-YOU banner (file or text)> \
      --date <YYYY-MM-DD> \
      --session <N> \
      [--scratch <this session's scratch dir>] \
      [--items <step 3b items.json>]
    ```
    `--stage1` is the validated, exclusively created pending stamp file;
    `--paste-block` is the optional saved kickoff. `--report-dir` is config
    `report_dir`; `--wakeup-body` is the step 5b banner; `--date` is today;
    `--session` is this close's `(session #N)`. The helper first validates that
    exactly one matching canonical stamp contains the bounded pending delivery
    region. It executes every selected adapter, derives the truthful
    `delivery: …` line from those outcomes, replaces only that pending line,
    and writes the resulting canonical stamp to the ledger report. It never
    appends a stamp or precomputes a success line. Structural mismatch is a
    refusal, not a fallback.
    `--scratch` is optional (DE9/DH13): the same scratch dir holding the launch
    ledgers and each persisted `*.result.json` review result. When given,
    `close()` lands `<date>-<sot_stem>-session<N>-mix.md` beside the ledger.
    The receipt routes and gates nothing; omitting `--scratch` closes exactly
    as before.
    With `--scratch`, `close()` also lands
    `<date>-<sot_stem>-session<N>-efficiency.md` and the CLI prints its first
    line, the one `efficiency:` line, right after the `delivery:` line
    (`efficiency_line.py`): lane launches and weighted tokens per merged row
    by the registry's exact-id family, observed families alphabetically with
    unknown ids under `other` last; rounds-to-APPROVE by the row's final builder
    family, the orchestrator's last recorded context and the
    pool meter first to last. `--items` is the step 3b per-item JSON
    (`item_id`/`outcome`/`pr_refs`, the same file `wave_card.py` takes); its
    `DONE` items are the merged rows and its `pr_refs` join a row to its review
    receipts. Without it the line counts every row `spawns.tsv` names and says
    the merged set was not verified. Absent session evidence prints `n/a`, never
    zero. The shared loader requires a valid registry baseline and pool
    configuration; an optional registry overlay replaces whole model records.
    Invalid configuration skips the receipt with
    `efficiency line skipped (EfficiencyFamilyRegistryError)`; a failed write
    names its exception the same way. Neither gates the close.
    Put the printed line in the close report unchanged.
    After the efficiency line, `close()` runs `scripts/waste-audit.py --scope
    seat --scratch <dir>` (`delivery.waste_block`), lands its block as
    `<date>-<sot_stem>-session<N>-waste.md` beside the ledger, and the CLI
    prints the block's first line, the one `waste:` line: per signal (W-A
    update-merge rounds beside their count by shape, W-B empty-commit rounds,
    W-C1/W-C2 merge-pr retries, W-E1 registered-flake reruns, W-F refused
    removals of clean merged trees, W-H grant lines on mechanical rounds, W-L
    forced update rounds with no workflow file) the waste count, with its
    unknowns beside it, or `n/a (log absent)`, then the unknowns and the
    exceptions applied. The audit finds each receipt's repository and local
    checkout from the scratch itself (the runner's `*.attribution.json` and
    the launcher's `lane-roots.tsv`); a repository with no checkout prints
    its round signals as unknown, never 0. It is a receipt
    like the efficiency line: it routes and gates nothing, makes no model
    call, and any failure prints one `waste: unavailable (<reason>)` line
    while the close goes on. Put the printed line in the close report
    unchanged.
    When `~/Desktop` *is* present, behaviour is unchanged (write the
    per-session file and regenerate the index as below).
  - **One kickoff source.** Delivery extracts every fenced block from the
    saved kickoff file, byte for byte, with no section lookup or re-render.
    Without `--paste-block`, the mirror contains only the wake-up body.
    An unreadable supplied kickoff refuses before any adapter or write.
    Ordering: stage-1 and kickoff creation → delivery → own per-session
    mirror → index regeneration. No SoT is opened on this path.
  - **Per-session file — this session's own, never another's.** At report
    time and again at `--write`, write **one file this session exclusively
    owns** into that directory, named
    `<YYYY-MM-DD>-<sot-stem>-session<N>.md` — today's date, the resolved
    SoT's filename stem (`wave-current`, or whatever path arg/override named
    the SoT this run — see Sources), and this close's own session-ledger
    `(session #N)` counter (never a newly invented id; two closes on the same
    SoT the same day already get different `N`, so the name never collides
    without new machinery — this is the tested/claimed scenario: two
    same-day closes from **different** SoTs/projects, which differ on the
    `sot-stem` half of the filename regardless of `N`. Two closes racing on
    the literal *same* SoT at the same instant, before either has appended
    its own ledger stamp, is a pre-existing property of the `(session #N)`
    counter this row reuses rather than a new risk AJ12a introduces — out of
    scope here the same way it is everywhere else this counter is already
    used). Its content is exactly what the old single file
    held: the close NEEDS-YOU banner, the kickoff block(s) — **pasted in
    verbatim as extracted above, never re-rendered here** — and a dated
    one-line pointer to the full report + wave-card. The banner and the
    pointer are this file's own; the paste-block is a copy, and the copy is
    the only part the assertion below binds. It is a visibility
    projection (a desktop can't-miss-it surface), never a second SoT — never
    parsed back, always regenerated whole, and now that "whole" is scoped to
    a file no other session ever writes, there is no shared file left for two
    sessions to race on.
  - **Union index (config `handoff_mirror_index_path`, default:
    `handoff_mirror_path` with its trailing slash stripped and `.md`
    appended — e.g. `~/Desktop/CLAUDE-NEXT.md` for a `~/Desktop/CLAUDE-NEXT/`
    mirror dir).** This derivation assumes `handoff_mirror_path` is already
    directory-shaped (ends in `/`, or is a resolved existing directory); it is
    never applied to a bare `handoff_mirror_path` that still ends in `.md`
    (the pre-AJ12a file shape) — that case is the migration check above, not
    a `.md`-on-`.md` string concatenation (`CLAUDE-NEXT.md.md`), which is
    never a valid target. Andrew's glance-path stays exactly where it was
    once migrated. Regenerate
    this file **whole, every close**, purely from a directory listing of
    `handoff_mirror_path` — never by reading or parsing any per-session
    file's content, and never by editing the index's own prior content. One
    row per file found, newest-first: date, SoT stem, session number, and a
    link to the file — all parsed from the **filename**, not the file body.
    A file whose name doesn't match the convention (hand-placed, or
    pre-migration) is still listed, as an unrecognized/legacy entry sorted
    last — never silently excluded. Because the index's only input is "what
    files currently exist in the directory," no session's regeneration can
    destroy another session's entry: the worst case on a same-instant race is
    a momentarily stale index, never lost content — the next regeneration
    (this close's own, or any later one) picks up every file that exists by
    then.
  - **If the directory can't be listed, or the index can't be written**, warn
    in the report and leave the last-good index file untouched — never
    overwrite Andrew's glance-path with a blank or broken one, and never let
    this failure block the SoT write-back (the mirror is a report surface, it
    never gates the primary write).
  - **Nothing here is ever deleted.** Per-session files accumulate; this
    skill never prunes them — the tradeoff accepted when this shape was
    elected (more files on the Desktop for a structural fix, AJ12a). Manual
    Desktop cleanup, if ever wanted, is Andrew's own action, never automatic.
  - **Migrating the pre-existing single file — checked automatically, never
    left to discipline (review-stage fix, AJ12a).** A `handoff_mirror_path`
    that used to point at a plain file (the old single-mirror shape) is never
    deleted by this skill. Relying on Andrew (or "the first post-AJ12a
    session, if he asks it to") to remember to migrate *before* the first
    close is exactly the discipline-dependent failure mode this row exists to
    kill structurally — an un-migrated first close would otherwise silently
    overwrite the live pre-existing glance-path file the moment the union
    index is regenerated whole, with no error and no warning, reproducing the
    same class of loss (a live NEEDS-YOU ask destroyed) that this row was
    chartered to fix. So this skill DOES check for it, every close, before
    doing anything else with the mirror: if `handoff_mirror_path` does not
    yet exist as a directory (first run against a config carried over from
    before AJ12a, or `handoff_mirror_path` resolves to an existing plain
    file), treat this as the pre-migration state and perform the migration
    itself, automatically, before the per-session write or index
    regeneration: create the new directory, then move the old file INTO it as
    a dated legacy entry, e.g.
    `mkdir -p ~/Desktop/CLAUDE-NEXT && mv ~/Desktop/CLAUDE-NEXT.md ~/Desktop/CLAUDE-NEXT/<file's-own-last-modified-date>-legacy-single-file.md`
    — using the file's own mtime for `<date>` since it predates the
    per-session/session-`N` convention. Only after this check (migrate if
    needed, otherwise no-op) does the normal per-session-file write and index
    regeneration proceed; the next index regeneration lists the legacy entry
    like any other file, and a fresh `CLAUDE-NEXT.md` is (re)created at the
    glance-path as the regenerated index. If `handoff_mirror_path` doesn't
    exist at all yet (a genuinely new config, nothing to migrate), skip the
    migration step and create the directory fresh — there is no legacy file
    to lose.
  - **Disk before chat — the #208/#209 double casualty (2026-08-27).** On
    `--write`, the user-facing close output — the close banner in chat, the
    "shipped/done" report text — follows the final stamp, own per-session
    mirror, index regeneration and equality assertion. No SoT landing is
    part of this sequence.
    close report at 15:54Z and died at 15:58:51Z mid-mirror-write — four
    minutes of looking finished while the record was still in flight, and the
    mirror was the casualty for the second consecutive close (#208 shipped
    its mirror malformed the same way: content authored after the session
    already read as done). A dying session must lose words, not records —
    never front-run the writes with the report. The dry-run path is
    unaffected: it stops at the shown diff by design.
  - **End-of-step equality assertion.** Re-read the own-session mirror and
    saved kickoff, extract their fenced blocks and compare bytes in order,
    tolerating only one trailing newline. Never read a SoT kickoff section
    or compare the variables that produced the files.
    On PASS report `mirror paste-block == saved kickoff (asserted)`.
    On FAIL print `mirror paste-block assertion FAILED: <what differs>`
    in the report and final message. Repair only by re-copying the saved
    kickoff, then reassert; never re-render from the drafting pass.
    The mirror is reporting only: failure never rolls back the stamp,
    suppresses the kickoff or changes delivery's exit code, but it does
    prevent claiming this close was clean. A later step-7 clean verdict
    does not retract this failure.
    With no mirror configured, say disabled. If mirror/index writing failed,
    say `not run — mirror write failed`, never PASS. If stamp creation
    refused, no adapter or mirror write runs and no assertion is claimed.
