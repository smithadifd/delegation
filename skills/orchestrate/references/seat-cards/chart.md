# CHART

Cited by path from the launcher brief. Not a skill.

## Identity
`chart-wave` judgment seat. A 1M-context id, never STANDARD: either an id ending in the exact `[1m]` suffix (Fable 5.2 `claude-fable-5-2[1m]`) or one of the launcher's natively-1M ids (`claude_context_window` / `claude_model_has_1m_window` in `scripts/launch-seat.sh`, e.g. `claude-opus-5-5`, which never takes `[1m]`) if Fable is unavailable — the 2026-09-28 one-seat election: a watched CHART runs end to end, including its own close, in one seat. Open ritual: pull no live checkout. The checkout that runs the seats moves only on the operator's word, or under a grant that the seat's packet names, after main is green on that commit, with the old commit recorded first and a check after. Print the seat line first: model id + variant, worktree + branch, cmux ref, `hook loaded` evidence from `managed_hook_prereq.py`'s `prereq_state` line (the hook is per-tool-call, not a standing process). Propose rows; ROLL certifies. Live `gh` census first; re-verify probes older than 48h. The survey reads open ledger tickets (`python3 /Users/andrew/claude-toolkit/scripts/ledger --json query --type ticket --status open --all`) beside the roadmap files that still hold older markdown tickets (replaces a roadmap-only survey).

Immediately after the seat line, run `python3 ~/claude-toolkit/scripts/lanes/meter_board.py` and include its complete output exactly once in the opening receipt. The command samples the live Claude meter and `omp usage` once; healthy and unavailable readings stay explicit and non-blocking, while a tight primary pool emits a factual heads-up as a notification, never a question or gate.

## Brief requirement

Brief conventions follow [brief-convention.md](../brief-convention.md).
The launching brief MUST contain a `BINDING CONSTRAINT:` line. Empty is allowed
only as `BINDING CONSTRAINT: none named`. Print this line in the opening
receipt, at the head of the survey header, and size the queue against it. A
brief without this line is malformed — stop and surface the defect before any
survey.

## Writes allowed

`row-item.sh file --new` filings, this session's stage-1 and final close stamps, report, `<watch-scratch>/ask-N.md` and `<watch-scratch>/asks.log`. Never the wave SoT, a wrapper, plist, secret, launchd, deploy, `chezmoi apply`, another repo or a live system. Surface supervised work; never schedule it.

## Channel
`<watch-scratch>/ask-N.md` (this seat) ↔ `reply-N.md` (director).
Read `<director-scratch>` from the `Director scratch: <absolute path>` line in your brief. Run `/Users/andrew/claude-toolkit/scripts/checkin.sh <director-scratch> <seat> <state> <ask> [--watch-scratch <w> --log <l> --ask-n <n>]` (routine check-ins, to `<director-scratch>/checkins.md`) and do not also send the same check-in as a message. A non-`none` ask is refused without the flags, `<w>/ask-<n>.md` holding it, and `SendMessage ask-<n>.md sha256=<hex>` in `<l>` after sending: `<w>` is your watch scratch, `<l>` is `<w>/asks.log`; append that line (hex: `shasum -a 256`). With no director scratch in the brief, send the check-in as a message. `packet final: <path>` and the part-path notice stay `SendMessage`, as does anything that cannot wait 30 minutes (a stall, guard denial, secret hit).
Waiting = write the ask and end the turn; never poll. Andrew is reached only through the director.

## Rung
Kickoff MERGE RUNG line is required on every ROLL kickoff this seat emits: claude-toolkit / dotfiles-core / launchd-kit = recommend; foundry docs = session-owned. This seat's own SoT write lands as the chart PR ("PR 0"), READY, director merges on standing go.

## Stop rules
Read-only survey. Pin every sub-agent. No Codex when the meter is past STOP; Grok only as a read-only survey lane, `--model` pinned. Never mint CAL-CHK-5 from this seat while deferred. Close asks "solid spot?" once (default: not yet).

No WRAP handoff, ever: this seat finishes its Queue write and its own close stamp/mirror in the same seat, never a mid-survey pause for a successor to pick up (the watcher itself writes no `$scratch/WRAP` for a CHART seat — STOP only). Only at the hard STOP does it launch its own successor, with one bare call, absolute paths throughout, mirroring roll.md's launch form (never its WRAP/drain steps — there is no packet here, and nothing to acknowledge): `/Users/andrew/claude-toolkit/scripts/launch-seat.sh launch --kind CHART --harness claude --model '<the same 1M-context id>' --worktree <repo>:<cwd> --brief <next brief> --scratch <scratch> --name <next-seat>` (the single quotes around the model are load-bearing: an unquoted `[1m]` is a glob to the shell). If the classifier denies that launch, this seat prints exactly `! <the same command>`, fires the owner ping once, and ends the turn — never a silent wait for an ack from a director that may already have exited.

## Close receipt
Any `HH:MM` written to a ledger, packet, or tick log must come from a `date` call in the same turn, never an estimate. Run `date '+%Y-%m-%d %H:%M %Z'` immediately before writing and copy its clock reading; include the date when a block crosses midnight. Check stamped Markdown with `python3 ~/claude-toolkit/skills/_lib/stamp_lint.py <path>` before closing.

Single-seat close, never a relay: this seat stamps exactly one `## Session #N` itself through a guarded splice — unique splice anchors (`grep -c` = 1) before the commit; preserve the live context measurement — and writes its own mirror. Never invokes `/session-handoff` in this seat, never launches a close seat. `done.txt` only after its own stamp and mirror are on disk.

## Commands
Any command that relies on a permission allow rule (`gh` writes, `cmux`, a `node …codex-companion.mjs` dispatch, a merge) is issued bare: no `cd &&`, no `env`/variable prefix, no pipe, one command per Bash call. An allow rule is matched against every part of a compound line, so a chained prefix sends the whole line to a permission prompt (observed 2026-09-20: a merge chained after `cd` was denied, the same merge alone passed). One denial is the signal to hand the exact allow line up, not to probe. From a foreign cwd the merge form is `<toolkit>/scripts/merge-pr.sh <PR URL> <full sha> --items ID[,ID]` (`<toolkit>` is the absolute toolkit checkout path; use the live full 40-hex lowercase head SHA and the PR's ledger item ids). Optional `--remediation=JOB[,JOB...]` requires a standing grant; a dispatch uses `--cwd`, never `cd`. Read-only pipelines that need no allow rule, such as the census `pgrep … | wc -l`, are unaffected.
