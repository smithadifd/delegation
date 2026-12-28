### 5. Emit the NEXT-SESSION kickoff prompt (the headline deliverable)
A clean fenced block Andrew pastes verbatim to boot the next session. It MUST
state:
- The **recommended orchestration model** + a one-line justification (see the
  heuristic below).
- **Which queue/blocks** to run (and which are still gated, with the gate).
- The **binding constraints restated**: PR-only items never touch live systems;
  GATED items wait for their gate; **pin every sub-agent's model** (an unpinned
  Agent call inherits the session model); sub-agents/runners never inherit
  Andrew's trust grants; codex exec as a free second reviewer on each brief/PR,
  **using the second-review form at
  `~/claude-toolkit/skills/orchestrate/references/codex-exec-form.md`
  (`medium` routine, `high`/`xhigh` risky/adversarial only)**;
  **skip §3 (supervised) and §4 (Andrew-only) entirely**; **the MODEL line
  spells the resolved id WITH its exact context variant, every time (seam fix
  b)** — the seat runs on the **standard (≤200k) context window** by default,
  never a `[1m]`/long-context variant unless Andrew elected it for that wave,
  but the kickoff never leaves that as an implied default: it names the
  literal id either way, e.g. `` `claude-opus-5` — STANDARD (≤200k) context
  `` on the common path, or, when 1M was elected, the model's id plus the
  election it cites — a model that is natively 1M (e.g. `claude-opus-5-5`,
  `claude-sonnet-5-5`, or `claude-sonnet-5`) is
  always named bare, never with a `[1m]` suffix, and its MODEL line states its
  1M window, while the `[1m]` suffix applies only to a model that ships a
  separate long-context variant (e.g. `` `claude-fable-5[1m]` ``). The kickoff
  also
  instructs the next session to **confirm this at open, as its own first
  printed line, before any work** (`orchestrate` § *Seat context posture*
  carries the matching print shape every ROLL/CHART open uses) — the #209
  posture is why: 1M mode billed nearly every request at the long-context
  premium and still ended in a compact-interrupted close.
- The **orientation preamble first** (`standards/prompting.md` § kickoff
  preamble): the block opens by verifying cwd/SoT/`git log`, then reading its
  cited ledger page with `python3 ~/claude-toolkit/skills/_lib/sot_rows.py
  section <resolved-sot> --heading '## Session #<N>'`, and re-verifying any
  probe staler than 48h — before any queue work.
- **The worktree every named seat runs in (NY-145 / CX5).** For any
  CHART/ROLL/MERGE/SWEEP/continuation seat the kickoff hands off into a
  SoT-bearing repo (default `foundry`), the emitted seat line names
  `--worktree <repo>:</absolute/cwd>` — the path after the colon starts
  with `/` and is not inside `<repo>` — never a relative `<branch-dir>`,
  and never a bare `--cwd` at that repo's shared primary clone.
  The emitted `SEAT:` line is **ONE bare
  `scripts/launch-seat.sh launch … --worktree <repo>:<abs>` call**. It is
  never prefixed by `git worktree add`: the launcher creates the worktree or
  adopts an existing eligible one.
  `scripts/launch-seat.sh` refuses a primary-clone `--cwd`
  (`launch_seat_shared_clone_refused`), a relative worktree cwd
  (`launch_seat_worktree_relative`), and a repo-internal worktree cwd
  (`launch_seat_worktree_in_repo`); the kickoff states the absolute
  worktree up front so the next session never hits those refusals cold.
  The kickoff is derived from the durable scratchpad and this close's ledger,
  not from an external answer record.
- **A `MERGE RUNG:` line is a REQUIRED field of every emitted ROLL kickoff**
  (residue 15, CX13(5) — the canonical statement; `chart-wave` Flow step 6
  points here rather than restating it): it names the rung the wave's PRs
  land at and who merges — `claude-toolkit` / `dotfiles-core` / `launchd-kit`
  = recommend (MC-3), Andrew merges, or the director on his item-listed go;
  `foundry` records rows = session-owned landing (ADR 0020). A kickoff that
  omitted this line let a seat merge two PRs itself with no go
  (claude-toolkit#370/#371), ratified post-hoc as a breach.

**Every emitted CHART kickoff carries a `BINDING CONSTRAINT: <named limit>` line**
(`chart-wave/references/08-chart-brief.md`): the limit the queue is sized
against, filled with the real constraint, or the literal
`BINDING CONSTRAINT: none named` when there is none. A placeholder
(`<...>`), an empty value, or a missing line is malformed; check the emitted
block with `python3 ~/claude-toolkit/skills/chart-wave/chart_brief_lint.py`.

Every emitted ROLL block also carries these literal lines (the first is item
26 RULING clause (4), byte-exact; its historical identifier is not edited).
Under-1M seats only (apply from the seat's MODEL/context line): include the
READ-BUDGET line. A 1M seat's kickoff carries no read-budget percentage:

```text
the orchestrator does no source reads; builders/lint/reviews/reads are sub-agents or bare codex exec; pre-seat lint (CW12, reply-1); a STOP if the orchestrator passes 60% before its first build;
(annotation: the clause's historical "CW12" is the final CW14 in Queue CW, E1)
Under-1M seats only: READ-BUDGET before-first-build: <tokens or %> of window; STOP if >60% before the first build.
READS: follow skills/orchestrate/references/seat-read-delegation.md; run `omp models` / inspect the Claude roster at each dispatch, pin the exact ID, and STOP if unavailable—never guess or substitute.
MERGE RUNG: <rung — claude-toolkit/dotfiles-core/launchd-kit: recommend (MC-3), Andrew merges; foundry: session-owned landing (ADR 0020)>.
METER BOARD: run `python3 ~/claude-toolkit/scripts/lanes/meter_board.py` at open and paste its complete output exactly once — it samples the live Claude plan meter and every `omp usage` pool once, states healthy/UNAVAILABLE/unsampled readings explicitly and non-blockingly, and emits a notification-only heads-up when remaining quota share is less than remaining window share; never project burn or ask a question.
POOLS: The POOLS and Builders guidance routes by quota-left ÷ time-to-reset, never a fixed pool order.
```

Model it on the existing `## 6` kickoff blocks — same imperative register,
same "Constraints column is binding" framing. **Kickoffs name CHART, ROLL, or
SWEEP** (`standards/delegation-loop.md` v2 — the self-feeding grammar is
three-way, not two). Emit the block(s) the next session actually needs: an Opus
`/orchestrate` ROLL block, an Opus `chart-wave` CHART block, a **SWEEP block**
(shape below), a Fable judgment block, or more than one when they run in
parallel.

**Every ROLL kickoff carries the mandatory default closing instruction**
(`orchestrate` § 9's matching BINDING clause). State that the final act is to
write `handoff-<seat>.txt` and launch one fresh process through
`scripts/session-launch.sh close <ITEM>`, using the first worked row in the
packet. Pass `--harness claude --model <model> --name <name>`, optional
`--effort <effort>`, and absolute paths for
`--brief <packet> --scratch <shared scratch> --worktree <repo>:<dir>`.
With no launcher registered, the command records the close as owed in
`LEDGER_DB` (an absolute path to the existing ledger) and prints a line for
the person to run. With no worked rows use
`scripts/session-launch.sh close --no-worked-rows` with the same options:
the close still launches or prints, with no item to record or clear.
That process invokes `/session-handoff --write`,
reads each chapter only when its step is reached, runs the complete ritual,
writes exactly one canonical stamp, performs its own delivery, and writes
`done.txt` only after success. It does not use WRAP/STOP succession.


**The OMP manual-paste form — additive, harness-gated (CA9,
`<roadmaps>/sharpen-bridge-and-omp-seats-2026-09-04.md` must-do 4,
L13, RATIFIED 2026-09-04: the CHART close emits a kickoff block for an
interactive OMP session, and the first runs are manual).** When the wave's next ROLL
will run on harness `omp` rather than the default `claude`
(`launchd-kit/continuation.py`'s `--harness` field, CA4) — never guessed,
only when that election is on record — this step emits a SECOND,
OMP-shaped kickoff block, in addition to the Claude form above, never in
its place. The Claude form's own content and shape are **unchanged** when
the harness is `claude` (the default and today's only case): this is an
addition gated on a value that does not yet exist for any wave charted
before CA4 lands. The OMP block carries:

- **A first-line seat-confirmation print in OMP's own terms** — the same
  discipline as the Claude form's "confirm this at open, as its own first
  printed line" rule above, restated in the invocation that seat actually
  runs: an `omp -p …` line naming the resolved model and the `--cwd
  <worktree-path>` it launched into (`omp` itself has no `--worktree` flag
  — that flag belongs to the launcher, `launch-seat.sh --worktree
  <repo>:</absolute/cwd>`, which is what created the worktree named in this
  seat's own `--cwd`, per NY-145 / CX5), not the Claude `Seat: <model id>`
  shape.
- **The harness and pinned model**, read from the seat table's row for the
  ROLL-orchestrator seat (**CA7**, a forthcoming sibling row — cite it for
  the id; never invent one or a placeholder ahead of it landing).
- **The exported skills/agents directory** the OMP session should be
  pointed at (**CA2/CA3**, forthcoming sibling rows — cite the export, never
  invent its path or shape ahead of them landing).
- **The seat contract to read before pasting the block** —
  `~/claude-toolkit/skills/orchestrate/references/second-harness-seat-form.md`
  § *ROLL orchestrator seat (OMP)* (CA4).
- **The same content the Claude form carries, OMP-adapted**: which
  queue/blocks to run (QUEUE), the orientation preamble ordering cwd/SoT/
  git-log verification before any work (ORDER), the codex-second-review
  setup unchanged (REVIEW), the binding constraints restated — PR-only,
  GATED waits, pin every sub-agent's model, skip §3/§4 (RAILS), the
  context-variant/seat-posture confirmation (CALIBRATION), and the
  mandatory closing instruction that the session's own last act is still to
  close itself, stated in OMP's own terms (CLOSE).
- **The fourteen records rules in the OMP manual-paste form (CF10, INPUTs (cc) (dd) (ii) (kk) (ll) (mm) (q) (v) (u); (aa)'s naming; (bb)'s writer side; plus § Session #298 finding)**, each with its evidence line (`§ Session #29N finding (k)`):
  1. **first-text STOP rail** — the seat's first ASSISTANT TEXT is the seat line; `hook loaded` is confirmed from the running process, never from the hook file's existence on disk (finding from #295 finding 1, #294 finding 5; INPUTs (cc) (ll); evidence line: § Session #295 finding (1), § Session #294 finding (5)). The PID named on the seat line is taken from `$PPID`'s OMP ancestor (walk the process tree matching each ancestor's own **executable name**, via `ps -o comm=`, never a substring of its full argv) or, when no OMP ancestor is found (a detached seat, or `omp -r`), from the seat's own session JSONL record (`~/.omp/agent/sessions/<cwd-slug>/<timestamp>_<id>.jsonl`) — **never** `pgrep -fl omp` name-matching, which is not self-identifying when two `omp --model` processes are running and has mis-attributed the PID twice: the #358 seat-2 slip (PID 84460 named for real PID 54351) and the #316 finding-4 class (evidence line: § Session #358 seat-2 PID slip; § Session #316 finding (4)). One-line ancestor-walk form, verified in a plain shell against the real `omp` binary (a naive argv-substring glob such as `*omp*--model*` false-positives: it matches any process whose full argv happens to contain "omp" and "--model" as neighbors, e.g. a Claude Code hook's `UserPromptSubmit` string — which contains "omp" — followed later by that seat's own `--model` flag; matching on the **executable name only**, `ps -o comm=`, has no such false positive):

     ```
     p=$PPID; while [ "$p" -gt 1 ]; do c=$(ps -o comm= -p "$p" 2>/dev/null); case "$(basename -- "$c" 2>/dev/null)" in omp) echo "OMP ancestor PID: $p ($c)"; break;; esac; n=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' '); [ -z "$n" ] && break; [ "$n" = "$p" ] && break; p=$n; done
     ```
  2. **a 0-byte verdict is LOST only when `hub jobs` shows its job not running** (INPUT (dd); finding from #294 finding 1; evidence line: § Session #294 finding (1)).
  3. **rails by path** — `git diff HEAD -- roadmaps/wave-current.md > <diff>` once, and every write rail is executed by path on that file, never on stdin (INPUT (ii); finding from #295 finding 4; evidence line: § Session #295 finding (4)).
  4. **attended rule** — if Andrew writes mid-session, the seat's very next output must be TEXT answering him before any tool call; the todo list advances per row or is not initialized at all (INPUT (kk); finding from #295 finding 2; evidence line: § Session #295 finding (2)).
  5. **`omp usage` freshness** — at open, re-run `omp usage` until the header reads `fetched <10s ago` (or quote the fetched … header beside every meter); never start on a cached reading (INPUT (mm); finding from #295 finding 7; evidence line: § Session #295 finding (7)).
  6. **pool-cap STOP** — a 1M-context seat (Gemini, or a Claude `[1m]` seat) at ≥ 80% of its 5h pool writes the stamp draft to `<scratch>/stamp-draft.md` and PAUSES for the reset; never attempt to close on the last 12% (INPUT (v); finding from #293 addendum, #295 finding 8; evidence line: § Session #293 addendum, § Session #295 finding (8)).
  7. **pre-spawn lint park banner** — every pre-spawn lint park is a NEEDS-YOU line in the mirror banner, never only a table row (INPUT (q); finding from #293 finding 3; evidence line: § Session #293 finding (3)).
  8. **spawn ledger tsv** — every `grok -p` / `claude -p` / `codex exec` / `omp -p` launch appends one line to `<scratch>/spawns.tsv` in the SAME bash call, and the close prints the tally against the kickoff's budget line (INPUT (bb); finding from #294 finding 4; evidence line: § Session #294 finding (4)). In the SAME bash call, `python3 scripts/lanes/spawn_ledger.py --scratch <watch-scratch> --seat-id <uuid> --label <row>` records that seat's own turn count and context peak in `<watch-scratch>/context.tsv`; `--seat-id` wins, otherwise field 2 of `<watch-scratch>/watcher.ready` supplies the launcher's recorded seat identity, and absence of both is a named refusal. Identity never comes from cwd. Once the peak crosses 120,000 it writes a `DIET-WARN` line (exit 0) and once it crosses 200,000 it writes a `STOP-AND-HAND-OFF` line and exits 3, so a chained `spawn_ledger.py … && <launch>` stops instead of spawning another row on a context it owes a hand-off on, and `close_records_rail.py` (check 4) refuses to certify a close whose `context.tsv` shows the 200k crossing without that `STOP-AND-HAND-OFF` line (CO3 / CM8; the prose >200k rail was breached silently at #318, #324, #326).
  9. **review rounds ledger** — `<row> · <reviewer> · r<n> · <verdict> · <file>` for EVERY verdict on disk, including any REQUEST_CHANGES round; review files are named per round and never overwritten (INPUT (aa); finding from #294 finding 2; evidence line: § Session #294 finding (2)).
  10. **CI cell rail** — every candidate row in the stamp table carries a non-blank CI cell (`none (path filter)` and `none (docs repo)` allowed, blank fails) (INPUT (u); finding from #294 finding 5, #295 finding 8; evidence line: § Session #294 finding (5), § Session #295 finding (8)).
  11. **context diet & script citations** — never `cat` or `read` a verdict file, a build log or a `gh pr diff` into context; `review_summary.py` (CF8) extraction is the REQUIRED read path for every verdict (≤40-line spawn returns, `--stat` for diffs, 12-line verdict extracts), stated as a rail with its evidence line (§ Session #358 — ~210k on 21 spawns); cite the five retained CF scripts by name: `close_records_rail.py` (CF3), `review_split.py` (CF4), `candidates_from_stamp.py` (CF6), `omp_error_ledger.py` (CF7), and `review_summary.py` (CF8) (CF8 / context diet; finding from #294 finding 1, context diet; evidence line: § Session #358 — ~210k on 21 spawns).
  12. **never poll** — OMP posts `Background job bg_N has completed` notices into the transcript; wait with `hub wait` on the specific job ids and a long timeout (tools.maxTimeout is 0 = unlimited), never `hub jobs` for status, never a `sleep N; ls/pgrep` loop (the #298 seat ran 21 sleep-polls and 11 `hub jobs` calls that returned 10–40k chars each) (evidence line: § Session #298 finding).
  13. **re-read the Google meter** — `omp usage invalidate && omp usage -p google-antigravity` before every review round and at least every 60 turns; the ≥80% pool-cap rail can only fire if the seat reads the meter (the #298 seat's only mid-run reads were `-p xai-oauth`) (evidence line: § Session #298 finding).
  14. **budget the seat by turns × context, not spawns** — ≈2.3M transcript tokens per Google 5h percentage point at thinking high; ≈150M seat tokens is the ceiling for one fresh pool with builders off-Gemini; split a wave over ~12 rows into two seats (evidence line: § Session #298 finding).

- **The CLOSE block in the OMP manual-paste form**: The session's own last act is to close itself, stated in OMP's own terms (`CLOSE`). The CLOSE block carries:
  - **A context-rail hand-off is not the CLOSE ceremony below.** When item 8's `STOP-AND-HAND-OFF` fires (`spawn_ledger.py` exit 3) mid-tranche, the seat does NOT run any of the CLOSE block's rails, does NOT stamp, does NOT touch `wave-current.md` — it writes `<scratch>/handoff-<n>.txt` (`n` = 1, 2, 3…, one per hand-off in the tranche, never overwritten) naming five fields:
    - **completed rows** — every row DONE/MERGED, with its PR and commit/squash sha.
    - **owed rows** — every row still IN FLIGHT, BUILT/READY, or PARKED, with its PR head and what is left to do on it.
    - **ORDER position** — the exact Remaining Queue sequence and the concrete next action for the continuation seat.
    - **known defects** — anything broken that is not the continuation seat's to fix, carried forward so it is not re-discovered.
    - **newest ledger pointers** — the live paths of `spawns.tsv` and `context.tsv` (by path; never re-derive).

    Worked example (§ Session #322, #358): `handoff-1.txt` (seat 1, rail hit at 205,855) lists CW4 done/merged and CW8 in-flight under Current Progress (completed/owed rows), its Remaining Queue and Next Action lines give the ORDER position, and it points at the shared `spawns.tsv`/`context.tsv` (newest ledger pointers); `ask-1.md` is the seat's own one-line notice that `handoff-1.txt` is written and it is ready for the continuation launch; `reply-1.md` is the director's acknowledgement plus the known-defects field's worked instance — "`bound=unverified` on `context.tsv` is a `spawn_ledger.py` defect (OMP now writes a `title` event before the `session` event; the resolver reads line 1 only)... Recorded by the director" — and it directs the handing-off seat to append anything unrecoverable from disk, then end cleanly, naming that the fresh continuation seat (reading `handoff-1.txt`) owns the eventual close for every seat in the tranche. The `handoff-<n>.txt` → `ask-<n>.md` → `reply-<n>.md` → fresh continuation-seat shape repeats per hand-off until the tranche's last seat runs the single CLOSE below, covering every seat.

    **Manual fallback**: until CV13 (auto-continuation on the `spawn_ledger.py` `STOP-AND-HAND-OFF` exit) is live, the director manually relaunches the continuation seat from `handoff-<n>.txt` + `kickoff.md`, watching — there is no unattended relaunch yet.
  - Write `git diff HEAD -- roadmaps/wave-current.md > <scratch>/close-<session>.diff` ONCE and execute every retained diff-driven write rail by path on that file, never on stdin (**rails by path**, INPUT (ii); evidence line: § Session #295 finding (4)): `registry_write_rail.py`, `calibration_line_rail.py`, `inseat_build_rail.py`, `stamp_first_rail.py` (§ Session #339 externally-caught error (2) — see § *Write-back*, step 6, for the write-order rule and full rail description), and `close_ask_rail.py` (CS10 — run against THIS session's own transcript path, not the wave-current.md diff; see below and § *Write-back*, step 6) — every verdict pasted verbatim. ORIGIN diff admission is retired; chart contract values are checked against the newest ledger spec before filing/dispatch, not against this close diff.
  - Run `inseat_build_rail.py` requiring `--candidates <json>` built from candidate PRs (via `candidates_from_stamp.py` / `gh pr view --json commits`) or `--no-candidates-expected` (**inseat candidates**, INPUT (hh); evidence line: § Session #295 finding (5)).
  - Run `close_ask_rail.py <this session's own transcript path>` — reads THIS session's own JSONL (never `--candidates` or the SoT diff); FAILs on any elicitation call found after the close-escalation-reviewer spawn (the escalation-review marker), REFUSEs (exit 2) a path that does not resolve under `~/.claude/projects/` (or `--allow-path` for a fixture) (**close-ask rail**, CS10; evidence line: § Session #339 externally-caught error (1)).
  - Scan the session transcript via `omp_error_ledger.py` to generate the error ledger (**error ledger scan**, INPUT (jj); evidence line: § Session #295 finding (3)), pasting its output and classifying non-zero tool exits.
  - Write the `review rounds:` block (`<row> · <reviewer> · r<n> · <verdict> · <file>`) for EVERY verdict file on disk, including any REQUEST_CHANGES round (**review rounds ledger**, INPUT (aa); evidence line: § Session #294 finding (2)).
  - Write the `spawn ledger:` block totaling lines from `<scratch>/spawns.tsv` appended during every launch, and the close prints the tally against the kickoff's budget line (**spawn ledger tsv**, INPUT (bb); evidence line: § Session #294 finding (4)). `<watch-scratch>/context.tsv` is a SEPARATE ledger and is never totaled into that block — `spawns.tsv` is one line per launch, `context.tsv` is the context reading `spawn_ledger.py` took at each of them (CO3 / CM8). Both OMP and Claude seats pass `--seat-id <uuid>`, or omit it only when the watch scratch contains the launcher's `watcher.ready` identity receipt.
  - Ensure every candidate row in the stamp table carries a non-blank CI cell (`none (path filter)` is allowed, blank fails) (**CI cell rail**, INPUT (u); evidence line: § Session #294 finding (5)).
  - Context diet: never `cat` or `read` a verdict file, a build log or a `gh pr diff` into context; `review_summary.py` extraction is the REQUIRED read path for every verdict (≤40-line spawn returns, `--stat` for diffs, 12-line verdict extracts) (**review_summary / required read path**, CF8 / context diet; evidence line: § Session #358 — ~210k on 21 spawns).

**Findings folded in from the #316 Astra CHART retro (2026-09-08):**
- **Seat identity.** The seat line names the OMP SESSION ID (the
  `~/.omp/agent/sessions/<cwd-slug>/<timestamp>_<id>.jsonl` file the seat is
  writing, or the id `omp -r` would take), the cmux surface ref, and the
  worktree it is running in (NY-145 / CX5) — never a `pgrep -fl omp` match,
  which is not self-identifying (the #316 seat printed PID 37934 while its
  live process was 36707).
- **Reading order.** Run the live gh census FIRST and cap SoT history reads
  through `sot_rows.py`; the #316 brief's reading list compacted a 272K context
  at ~10 minutes (peak turn 273,468 tokens), after which the seat's opening
  claims rested on the archived summary.
- **Disclose file access outside the `edit` tool.** OMP's `read` omits the
  snapshot tag `edit` requires on large files (reported upstream), so a seat
  may rebuild the file in Python with a read-equals-baseline assert then
  `write_text` — a check-then-write, acceptable ONLY in a single-writer
  worktree. Every READ for that operation still comes from `python3
  ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --heading
  '<exact ## heading prefix>'` (for this chapter's §6 write-back:
  `--heading '## 6. Kickoff prompts'`); the unavoidable whole-file write must
  be disclosed in the PR body. The #316 seat disclosed neither.
- **Commit.** Use `git commit -F <msg-file>` with the subject, blank line,
  body, and `Co-Authored-By` trailer inside the file.
  `~/.claude/hooks/git-guard.sh` checks the conventional prefix on EVERY
  `-m` value; `-F`/`--file` messages are exempt from that check.

This form exists because the first one to three OMP runs are manual, Andrew
watching — it is the thing he pastes by hand into that interactive session.
Nothing here widens what the Claude form emits or when: a wave whose harness
election is `claude`, absent, or unreadable gets the Claude form only, byte
for byte as it reads today.

**A scheduled sharpening session rides the existing grammar — never a fourth
type.** When step 3b(a) scheduled one, it is an **Andrew-present judgment
sitting**, so: name it in the road-ahead as a **precondition** of whatever it
seeds ("the sharpening session before the next CHART, whose ratified brief is
that CHART's `ORIGIN` material"), and — only when it is genuinely the next
session — emit it as the **Fable judgment block** already in the list above,
naming `/sharpen <topic>`, the one topic it covers, and where the brief will be
written. It never becomes a `SHARPEN` kickoff keyword: `delegation-loop.md`
defines three session types and § *Elicitation demarcation* adds no fourth, so
minting one here would be an operator doc asserting authority its normative
source lacks. A CHART kickoff that depends on a brief states that dependency
plainly, including what the CHART does if the sitting has not happened yet —
those rows stay `UNRESOLVED`, and nothing is charted from invented options.

**The SWEEP kickoff block shape** (emit for a ride-along SWEEP subagent
spawned per § *Ride-along SWEEP spawn*, above, or for a standalone SWEEP
Andrew explicitly calls; step 4's trigger is informational only and never
gates this block). A SWEEP reconciles the parking lots and **ships
nothing** — no builds, no merges; its only writes are the wave-SoT + other
foundry docs. The block states:
- **MODEL: Sonnet** by default (mechanical reconciliation with ≤30s probes);
  **Opus only if the parks need real judgment** (contested re-decisions, a heavy
  Andrew packet) — justify the pick in one line, exactly as CHART/ROLL do.
- **The five SWEEP steps** (delegation-loop § SWEEP), pointed at, not
  re-derived: (1) probe every §3/§4 item **and every PARKED queue row** (≤30s
  each; dead → ledger-stamped closed, not deleted; surviving legacy →
  `git blame`-**backdated** `(added: ≤YYYY-MM-DD, backdated at SWEEP #N)`, never
  age-reset); (2) re-decide expired parks (two-renewal max); (3) bundle §4 into
  ONE leverage-ordered Andrew packet (ask · minutes · unblocks); (4) compress §0
  (state-notes whose telemetry shipped die); (5) stamp the SWEEP ledger + emit
  the next kickoff.
- **Binding constraints**: read-only probes (fan-out sub-agents, **model
  pinned**); §3/§4/parks are surfaced and reconciled, never *executed*; no push,
  no merge; writes are docs only.

**The supervised-sitting kickoff block shape** (emit when the look-ahead lands
on branch 3/4 and the next session is an Andrew-present merge/decision sitting).
Same register as the others; the parts that are specific to a sitting:
- **MODEL: Fable 5, Andrew present** (`model-routing.md` § Session seats —
  supervised sittings and adjudication/ratification calls are the Fable seat;
  fallback Opus, **never** Sonnet for a judgment seat).
- **The PR list in binding merge order**, each with its repo, row id, MC, and
  any ordering constraint plus the reason the constraint exists. Pre-merge
  re-verification of every head/CI state minutes before merging (the #92
  discipline).
- **The merge-cap line — cite the ruling; do not re-ask it.** The #92 per-run-cap
  ruling, exactly what it covers and what it does not, and the executor-per-rung
  mapping it turns on are in
  `~/claude-toolkit/skills/session-handoff/references/merge-classes.md`
  ([in-repo](references/merge-classes.md)) § *The merge-cap
  ruling (#92)* — read it before emitting a supervised-sitting kickoff, and cite
  it there rather than spending an election re-asking a question the standard
  already answered.
- **Binding constraints**: nothing here is delegated. The merges are **Andrew's
  own, at the recommend rung** (§4: "recommend = PR opened, Andrew merges").
  State *why* each PR is at that rung, and state it accurately — the three
  routes are different and §4 keeps them apart — each one, and the reason a
  given PR sits at it, is set out in
  `~/claude-toolkit/skills/session-handoff/references/merge-classes.md`
  ([in-repo](references/merge-classes.md)) § *Which rung a PR sits at, and why*.
  The app-deploy lane is the **root interactive orchestrator
  seat's** and is never inherited by a sub-agent or an unattended runner
  (granted in the trust-grants standard; rules in trust-ladder §4 Deploy lane);
  sub-agents may return read-only GO/NO-GO
  evidence but never merge, migrate, deploy, roll back, or report for the lane.
  Supervised §3 work is **one per sitting**, Andrew present; no force-push, no
  history rewrite; every merge stamped `pending (matures mergedAt + 7d)` not
  at merge time — at this sitting's own closing handoff. **This skill itself
  never merges at any rung** — it emits the kickoff, it does not execute it
  (see Safety rails).
- **The sitting checkpoints as it goes; its own close is still the last
  act — binding, not optional.** All-or-nothing is exactly the failure this
  row exists to close, so checkpointing cannot itself wait for the end: the
  moment each PR on the list merges or Andrew declines it, append that
  outcome to this skill's own report log (step 6's always-on
  `<report_dir>/<date>.md` write, made with no flag
  required) before moving to the next PR — a durable, disk-persisted record
  that survives the sitting stopping early, so a sitting cut short after its
  third merge leaves three outcomes already on disk, not zero.
  No `report_dir` in the `harness_paths.py` print means stop and show its stderr reason, never the default folder.
  Then, as its
  **last act** — once every PR on the list has merged, been declined, or the
  sitting is otherwise ending — it consolidates those checkpoints into the
  one real close, exactly as any other session does: (1) stamp this sitting's
  own session-ledger entry (step 3), drawing the merge-class outcome for
  every PR from the checkpoints just recorded, never re-derived from memory —
  on a **primary close** this includes updating its own episode row in the
  Active-waves registry (step 3's (a) *Primary close* path); on a **side/
  project close** the registry itself stays untouched and it emits the
  prescribed registry delta instead (step 3's (b) *Side/project close* path —
  a merge sitting closing a project SoT cannot satisfy both, so it follows
  whichever path the resolved SoT actually is); (2) write this sitting's own
  handoff mirror file (step 6, when `handoff_mirror_path` is configured); (3)
  land the SoT commit (step 6, `sot_commit` config) — directly when
  `sot_commit` is true, or handed to Andrew to land immediately when false,
  but never left unlanded past the sitting's own end. **A merge sitting that
  ends without its SoT commit is un-closed.**

  The motivating incident is subtler than "forgot to close," which is exactly
  why binding all three artifacts together earns its keep: one merge sitting
  *did* write its mirror — both paste-ready kickoffs landed there verbatim,
  matching what actually shipped — but never landed the corresponding
  `foundry` commit. It was reconstructed the same day, at the very next
  SWEEP, and corroborated against its own mirror rather than pure `gh`/`git`
  forensics from nothing. The sitting wrote its close artifact to one of the
  two required places and dropped the other; treating the ledger stamp, the
  mirror, and the SoT commit as one binding act is what catches a *partial*
  close like that one, not only a fully skipped one.

  This is not a new obligation: the self-feeding grammar (every session ends
  by emitting the next kickoff — see What this skill is) and the `sot_commit`
  write-back posture (step 6) already bind every session, this one
  included — this bullet mechanizes both at the one session type that has now
  proven it can land one required artifact and still call itself done.

  If the SoT commit cannot land — no write access at all, or a rejected push
  — the sitting cannot stamp that failure into the SoT; by definition, the
  SoT is the one place it just failed to write. Instead: preserve whatever
  exists (a local commit that landed but didn't push keeps its SHA; no write
  access at all means there is no commit to preserve), surface the exact
  failure through the same fallback surfaces step 6 already uses for a failed
  close-time write-back — the report log and the final message, explicitly,
  never silently — and hand Andrew one concrete action that lands it. The
  sitting stays **explicitly unclosed**, never reported otherwise, until that
  commit actually reaches the shared SoT.

