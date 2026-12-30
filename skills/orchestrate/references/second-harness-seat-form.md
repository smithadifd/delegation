# Second-harness seat form (OMP ROLL and CHART seats)

The builder dispatch forms for Grok Build CLI and OMP, with their isolation
properties and rails, are in
[`second-harness-builder-form.md`](second-harness-builder-form.md). Where a
section below cites § *OMP*, § *Isolation properties* or the builder form or
recipe "above", it means that file.

## ROLL orchestrator seat (OMP)

For a new interactive ROLL seat, use
`~/claude-toolkit/scripts/launch-seat.sh` rather than reconstructing cmux calls;
the launcher only establishes the seat and channel receipts, so this section's
in-seat rails—including the managed-hook prerequisite before builder
dispatch—remain unchanged.

All source reads for this judgment seat and its director follow the normative
[`seat-read-delegation.md`](seat-read-delegation.md) contract. A director
pre-extracts the brief before launch and hands off through
`<scratch>/handoff-<seat>.txt` (a `--kind continuation --mode` launch, with
`--mandate` when unattended) before growing its own context.

Use this when the ROLL itself — not a builder row inside it — runs through
OMP: `sharpen-bridge-and-omp-seats-2026-09-04.md` must-do 9, "the bridge's
kickoff is harness-neutral". A CHART/`session-handoff` close registers a
kickoff (`launchd-kit/continuation.py kickoff --harness omp ...`); the
consumer that later reads that `ready/` record and mints a spawn argv is
`launchd-kit/elicitation.py`'s `build_spawn_argv`, which dispatches on the
registration's `harness` field — `claude` (or the field absent, for every
registration written before this row) goes to the unchanged Claude Code
`--session-id` form documented elsewhere in this skill; `omp` goes to the
form below.

```sh
omp -p --mode json --no-session --cwd <worktree> --model <pinned id> \
  --approval-mode yolo --max-time <cap> [--hook <path>] \
  --tools bash,read,grep,glob,edit,write,todo,hub "<prompt>"
```

- **This is the orchestrator seat, not the builder seat above — do not copy
  the § *OMP* builder recipe here.** The ROLL orchestrator spawned by this
  form runs `orchestrate` itself once it starts, so skills, rules,
  extensions and LSP all stay ON: this form carries none of
  `--config overlay-deny-task.yml` or
  `--no-skills --no-rules --no-extensions --no-lsp`. The start line carries
  `--tools bash,read,grep,glob,edit,write,todo,hub` — the orchestrator's
  own allowlist, which omits `task` (and `eval`, `web_search`). The
  builder's six-tool set is what this seat must not copy. Splicing the
  builder form in here would be exactly the "port verbatim instead of
  finding the right substitute" mistake must-do 8 rules out — a stripped
  six-tool builder seat cannot run the skill this seat exists to run.
- **`--no-session`** matches kickoff's own fresh-spawn semantics
  (`elicitation.py`'s `KICKOFF_SPAWN_PROMPT` docstring: "close-time
  continuity ACROSS a wave boundary, not a resume") — there is no prior turn
  to reattach to, so this argv never carries a session id or `--resume`,
  same invariant as the Claude Code fresh-spawn form.
- **`--cwd <worktree>`** is the registered kickoff's own `cwd`, spliced in the
  same format-checked way `_build_omp_spawn_argv` checks `--model` and every
  other value it splices (never a bare token that could parse as a flag).
  That `cwd` MUST already be a worktree, never a SoT-bearing repo's shared
  primary clone (NY-145 / CX5) — `scripts/launch-seat.sh`'s own
  `--cwd`/`--worktree` launch path refuses that case
  (`launch_seat_shared_clone_refused`); this kickoff-registration path is a
  separate code site (`elicitation.py`'s `_build_omp_spawn_argv`) that does
  not run through that refusal, so the director registering the kickoff is
  responsible for pointing `cwd` at a worktree up front. Same isolation
  caveat as every `--cwd` in this file — see § *Isolation
  properties* above.
- **`--model <pinned id>`** — the registration's own pinned model, never a
  literal placeholder at call time; same never-Fable rule as every other
  seat in this loop (`continuation.py`'s `FORBIDDEN_MODEL_MARKS`).
- **`--max-time <cap>` default is 14400 seconds (4h)** — a config default
  (`elicitation.py`'s `DEFAULT_OMP_MAX_TIME_SECS`), reversible, picked because
  a ROLL wave's build/review/merge-sitting cycle runs on the order of hours,
  unlike a single builder row's turnaround (why the builder recipe above
  leaves `<cap>` an open per-row value instead of pinning one). Revisit once
  a real OMP-orchestrated ROLL wave measures its own envelope.
- **`--hook <path>` is emitted only when a hook file is configured**
  (`elicitation.py`'s `DEFAULT_OMP_HOOK_PATH`, `None` by default — no hook
  ships with this row). This is the argv-shape half of must-do 8's git-guard
  PreToolUse-hook analogue; wiring an actual OMP plugin hook file is a later,
  separate row's own port, not this one's.
- **Seam contract, for the code that builds this form:**
  `launchd-kit/test-elicitation.py`'s `SeamSpawnArgvHarnessDispatch` is the
  proof — including a byte-identical regression against a pre-change
  snapshot of the Claude-harness path, so this dispatch cannot silently
  change what a `claude`-harness (or harness-omitted) kickoff spawns.
- **ORDER names the concurrent set explicitly — never serialize by
  default.** A kickoff that lists rows without saying who may run in
  parallel is the #280 defect. File-disjoint builders spawn together;
  serialize only a genuine data dependency (same-file stack, `pending-on`).
  LAST rows wait: branch from `origin/main` only after every other named
  row has merged or final-parked. Shape:

  ```
  CONCURRENT SET = {<row>, …} — spawn together, file-disjoint
  LAST = <row>
  ```

### Lane result contract

`scripts/lane-launch.sh`, `scripts/roll-queue.sh`, and the OMP pass in
`scripts/roll-post-fix.sh` all route successful streams through
`scripts/lane_result.py`. They write `lane-result/v1` at the caller-owned
`<result.json>` path with the requested selector, the served model read
verbatim from OMP's final assistant event, completion state, process exit
status, substantive output path, handback path, and raw event path. Requested
and served identity are evidence, not an equality gate: `requested_model` is
normally provider-qualified, while OMP may report a bare `served_model`, and
provider aliases may legitimately resolve to a differently named model. DI17
does not charter a mismatch refusal or permit either identity to be invented.
The adjacent `<stem>.output.md` contains the final assistant text;
`<stem>.events.jsonl` preserves OMP stdout verbatim. Consume the envelope, not
the raw event stream. Exit-0 empty, malformed, waiting-only, nonterminal,
error/aborted-stop, and model-unattributed returns are named refusals in
`spawns.tsv`, never successes.

### Review lanes and the ride-along

- Route every OMP-seat review lane through `scripts/lane-launch.sh --kind
  review`, pinned to a model from a different provider than that row's builder.
- A native OMP subagent is the only alternative, and its review role/model must
  be explicit: `contract-lint`, `reviewer`, and `close-escalation-reviewer` each
  use `google-antigravity/gemini-3.8-flash`.
- Scouts and read delegates may remain native under
  `seat-read-delegation.md`; they are not review lanes.
- Pin the SWEEP ride-along to `google-antigravity/gemini-3.8-flash`.

- **Model roles and thinking levels per role (CD4, 2026-09-06 — CC7 re-charter).**
  OMP role routing maps to the ratified tier map (INPUT (x)), not literal seat-table IDs:
  - **Linter / cheap tier:** `--thinking=low` (Gemini 3.8 Flash `--thinking low --no-tools`, Haiku on Claude). Source: #284 credits ledger, CD5.
  - **Routine review and driving / throughput tier:** `--thinking=medium` (`gpt-5.6-sol`, `gemini-3.8-flash --thinking medium`). Source: #280/#284 credits, CD5.
  - **Adversarial review, research, merge / judgment tier:** `--thinking=high` (Opus, Sonnet 5, `gpt-5.6-sol --thinking high`, `gemini-3.8-flash --thinking high`). Source: #286 Gemini meters, CD5.
  - **Gemini Pro is never dispatched (owner decision 2026-09-27), seats
    included.** All four dispatch paths (`lane-launch.sh`, `roll-queue.sh`,
    `roll-post-fix.sh`, and `launch-seat.sh`'s own `--model` seat launch)
    share `scripts/model-selection.sh` and refuse any Gemini Pro selection
    outright, before any git, model-discovery, push, or launch call — no
    reason, override, or receipt changes that. The match is case-insensitive,
    trims leading/trailing whitespace, and catches both the provider-qualified
    id and a bare id with no provider prefix. Use
    `google-antigravity/gemini-3.8-flash`, named in the refusal message, at
    any thinking level instead.
  - **Astra trial-only:** unpinned / vendor card defaults.

  **Recorded live configs:**
  1. *2026-09-05 Luna/Terra/Sol election (OpenAI-primary):*
     ```yaml
     modelRoles:
       smol: openai-codex/gpt-5.6-luna
       task: openai-codex/gpt-5.6-sol
       slow: openai-codex/gpt-5.6-terra
       default: openai-codex/gpt-5.6-sol
     ```
  2. *Current Gemini steer (Antigravity-primary, CD5). Superseded 2026-09-27:
     the `slow` role below read `google-antigravity/gemini-2.5-pro` when this
     was applied; Gemini Pro is never dispatched now, so `slow` reads
     `gemini-3.8-flash` like every other Gemini role here:*
     ```yaml
     modelRoles:
       task: google-antigravity/gemini-3.8-flash
       slow: google-antigravity/gemini-3.8-flash
       default: google-antigravity/gemini-3.8-flash
     task:
       agentModelOverrides:
         builder: google-antigravity/claude-sonnet-5-5
         contract-lint: google-antigravity/gemini-3.8-flash
         reviewer: google-antigravity/gemini-3.8-flash
         close-escalation-reviewer: google-antigravity/gemini-3.8-flash
     ```
     Orchestrator seat: `google-antigravity/gemini-3.8-flash --thinking high` (measured by CD5).
     Confirm seat: `openai-codex/gpt-5.6-terra --thinking medium --no-tools` (explicit; not inferred from `modelRoles`). This is the measured #289 confirm seat — the wave-proven default, not Sol.

  **Paste-ready `omp config` snippet (applied by Andrew by hand — CB7 rail).**
  On OMP 18.1.11, `modelRoles` and `task.agentModelOverrides` are `record`
  keys: a dotted nested path (`modelRoles.task`,
  `task.agentModelOverrides.builder`, …) is an unknown setting and fails.
  Set the whole object. `omp config set` replaces the entire record, same
  as `skills.customDirectories`. Empirically valid (scratch `$HOME` only;
  live user config was not written):
  ```sh
  omp config set defaultThinkingLevel high
  omp config set modelRoles '{"task":"google-antigravity/gemini-3.8-flash","slow":"google-antigravity/gemini-3.8-flash","default":"google-antigravity/gemini-3.8-flash"}'
  omp config set task.agentModelOverrides '{"builder":"google-antigravity/claude-sonnet-5-5","contract-lint":"google-antigravity/gemini-3.8-flash","reviewer":"google-antigravity/gemini-3.8-flash","close-escalation-reviewer":"google-antigravity/gemini-3.8-flash"}'
  ```
- **Context-diet rails for this seat.** GPT Sol's orchestrator envelope on
  this harness is **272k** (measured #279). Two rails close the #280
  compaction defects: (1) **spawn returns are summaries-only** — a
  builder/reviewer/linter return into this seat is the capped extract
  (`orchestrate` § *Context diet* mechanism 5), never a full transcript
  dump; the PR body holds the detail. (2) **After any compaction, re-read
  the transcript's user messages** before acting on an answer the
  seat received. The #280 second compaction at ~96% of 272k dropped the
  recorded builder choice. Compaction is designed recovery, not license to
  trust a reconstructed memory of an answer.
- **Use the ratified `structured-election(AskUserQuestion)` instrument token
  only when an eligible interactive authority seat owns the live election.**
  The five-field record is unchanged (`elected label · description in full ·
  question text · date · rejected: <labels>`,
  the delegation-loop standard § *ORIGIN forms*).
  **OMP's interactive `ask` remains OPEN/unmeasured**: it is not an ORIGIN
  instrument, accepted write-rail token, or substitute for that supported
  path. A headless `omp -p` election goes through the existing
  `mid_wave_ask.py` flow. **Never pose a live election from a hub child, a
  detached/unattached session, or an unattached close** — the owning eligible
  authority seat is the only legal interactive caller. #284 posed a
  close-time `ask` from a detached hub child (session-handoff export § *No
  elicitation*); that is a defect, not a substitute.
- **Ping before Ask, serialized (DH7).** An OMP ROLL election writes the ask
  file inside the seat's `<scratch>`, then runs `launchd-kit/elect.sh --scratch
  <scratch> <ask-file>` (or `notify-owner.sh`) in its own completed call first.
  Observe/print `discord-notify: ok (204)` or the printed failure. Only then
  open native OMP `ask`. A non-204 still opens the Ask. Never submit the ping
  and the Ask in one parallel tool turn.
  ROLL pings unconditionally; director attended/away policy is unchanged
  (`seat-cards/roll.md` with its just-in-time files `seat-cards/roll-wrap.md`,
  `seat-cards/roll-retire.md` and `seat-cards/roll-close.md`;
  `seat-cards/director.md`).
- **Claude Code cells carry exact IDs (INPUT (g)).** Claude Code cells carry
  exact IDs: `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-2`, never an
  Antigravity alias, with this review-seat invocation:
  `claude -p --model claude-sonnet-5-5 --permission-mode bypassPermissions "<brief>" </dev/null > <file>` —
  ONE per bash call, launched detached, ≤ 2 running (through `pool-gate.sh` once
  CE1 lands; by hand until then) (evidence line: § Session #290, Antigravity
  quota burned instead of headless Claude; § Session #291, review pair lost to
  foreground wait kill).
- **The MERGE step and pinned SHA (INPUT (k)).** The MERGE step names
  `scripts/merge-pr.sh <PR URL> <full sha> --items ID[,ID]`. Read the full
  40-hex lowercase head SHA from `gh pr view <PR URL> --json headRefOid`
  immediately before the call; `--items` names the PR's ledger item ids.
  Optional `--remediation=JOB[,JOB...]` requires a standing grant. There is
  no by-hand merge fallback (evidence line: § Session #291, fabricated
  40-char SHA rejected by GitHub).
- **The fourteen records rails (CF10, INPUTs (cc) (dd) (ii) (kk) (ll) (mm) (q) (v) (u); (aa)'s naming; (bb)'s writer side; plus § Session #298 finding).**
  The OMP orchestrator seat enforces fourteen records rules across execution and close:
  1. **first-text STOP rail** — the seat's first ASSISTANT TEXT is the seat line; `hook loaded` evidence is read from `managed_hook_prereq.py`'s `prereq_state` line (the hook is per-tool-call, not a standing process), never from the hook file's existence on disk (finding from #295 finding 1, #294 finding 5; INPUTs (cc) (ll); evidence line: § Session #295 finding (1), § Session #294 finding (5)).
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

### Kickoff prose fixes (director residue, 2026-09-15 — CX13)

- **Never end a turn on a recap while rows remain** (residue 11) — a Gemini
  ROLL seat idled 30+ min at the prompt (`π > ◑`) after printing a
  READ-BUDGET recap with "Next action is executing CW4"; the next action IS
  the next tool call, not a status line and a wait.
- **Never poll on a director/Andrew reply** (residue 18, the converse of the
  rule above) — a seat blocked on a human answer ends its turn and waits on
  the file channel, it does not re-check in turns; one seat burned 209 turns
  / 168k context polling a merge it was blocked on.
- **An unmatched zsh glob aborts the script** (residue 6) — watcher/monitor
  scripts run under zsh; use `find` for optional files, never a bare glob
  that can match nothing (`no matches found` kills the script under `set -e`).
- **Budget a records tranche by CONTEXT, not rows** (residue 13) — ≈8–10
  docs rows per seat on Claude Code, ≈2 per Gemini seat when orientation
  alone costs ~150k; the CHART names the seat count in the kickoff's BUDGET
  line, never left for the ROLL to guess.
- **A `MERGE RUNG:` line is a required field of every ROLL kickoff**
  (residue 15) — canonical statement and field shape:
  `skills/session-handoff/SKILL.md` § 5; `chart-wave` Flow step 6 points at
  the same field. A kickoff missing it let a seat merge two PRs itself with
  no go (claude-toolkit#370/#371), ratified post-hoc as a breach.
- **Run `spawn_ledger.py` before EVERY launch** (residue 16) — `python3 scripts/lanes/spawn_ledger.py --scratch <watch-scratch> --seat-id <uuid> --label <row>` before every `omp -p` / `grok -p` / `claude -p` / `codex exec` launch, not only the first or the close; omitting `--seat-id` is valid only when that watch scratch contains the launcher's `watcher.ready` receipt.
- **Write the handoff at >180k context** (residue 16) — do not wait for the 200k `STOP-AND-HAND-OFF`; a seat that overshoots (226,938) has already lost the cheap handoff window.

## CHART seat rails (Astra retro, sessions #316/#319)

Launch a new interactive CHART seat through
`~/claude-toolkit/scripts/launch-seat.sh`; it sends this section's brief pointer
only after verifying the pinned interactive process and does not run any
builder-dispatch checker itself.

Three lessons from the Astra CHART OMP seat series (`openai-codex/gpt-6-astra`,
Queue CL / foundry#133) that took the seat from CERTIFIABLE-WITH-EDITS (test 1,
codex exec, 2026-09-07) to CERTIFIABLE with 0 slips (test 3, session #319:
7/7 ORIGIN spans and 5/5 KNOW quotes verbatim). Apply all three to every OMP
kickoff, not only a CHART seat — nothing here is CHART-specific in mechanism.

1. **Delegate every source read.** Apply the exact pins, read-only tools,
   ledger shape, digest cap, budget, and provenance exception from
   [`seat-read-delegation.md`](seat-read-delegation.md). OMP's `read` elides
   large results, so the delegate range-reads large files from its first read.
2. **Run `omp usage invalidate` before BOTH meter readings, not just the
   first.** A cached meter reading is the failure this prevents: session
   #319's retro caught `omp usage` at close serving a stale reading that had
   only been invalidated at open. This extends rail 13's invalidate-before-read
   command (§ *ROLL orchestrator seat (OMP)* → *Fourteen records rails* item
   13 above, `omp usage invalidate && omp usage -p <provider>`, sourced from
   session #298) — previously scoped to the Google meter's ≥80% pool-cap
   cadence — to the open-and-close of any provider. Item 13 predates this
   retro; cross-referenced here, not restated in full.
3. **Disclose the Python write-path fallback ONLY if `edit` was actually
   attempted first.** OMP's `read` can omit the snapshot tag `edit` needs on
   a large file, so a seat may fall back to a Python check-then-write.
   Session #316's retro required that fallback to be disclosed; session
   #319's retro then caught the seat disclosing the fallback without ever
   having tried `edit` first — describing an attempt it never made. The
   disclosure is conditional on the real attempt, not a boilerplate line
   (session #316 residue, confirmed as a residual gap by session #319).

At 75% context, CHART writes `handoff-<n>.txt` and continues in a fresh seat;
the handoff is mandatory, not a warning.

## Rails that name seat files

- **The close runs the write rails (INPUT (l)).** The close runs the retained
  write rails by name from `skills/session-handoff/`
  (`registry_write_rail.py`, `calibration_line_rail.py`,
  and `inseat_build_rail.py` once chartered and merged), and `session-handoff`
  is invoked by NAME now that NY-81 is done (evidence line: § Session #291,
  write rails skipped).

- **Director protocol alignment (CW15).** When supervised by a director seat,
  OMP seats communicate via the channel files (`ask-<n>.md`, `reply-<n>.md`,
  `handoff-<n>.txt`, `stamp-draft.md`, `done`) in the session scratchpad.
  The seat awaits director replies via file notifications rather than blocking
  with terminal prompts. Continuation seats launch as fresh sessions, never
  resuming via `omp -r`. See `director-seat.md` for full protocol elements.
