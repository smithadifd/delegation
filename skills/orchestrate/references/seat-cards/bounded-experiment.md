# Bounded survey / experiment

Cited by path from a kickoff; not a `launch-seat.sh --kind`. Not a skill. Off-queue; output is INPUT to a later CHART, never the SoT.

## Identity
Read-only survey or tightly scoped experiment (Grok PRE-SURVEY, Actions-diet, similar). Open ritual: confirm the primary is current (`git -C ~/claude-toolkit fetch --dry-run` empty); a stale primary is a finding for the director, never a pull from this seat. Print the seat line first, naming the experiment. No sub-agents unless the brief says otherwise. No `omp -p` spawns from a read-only survey.

Immediately after the seat line, run `python3 ~/claude-toolkit/scripts/lanes/meter_board.py` and include its complete output exactly once in the opening receipt. The command samples the live Claude meter and `omp usage` once; healthy and unavailable readings stay explicit and non-blocking, while a tight primary pool emits a factual heads-up as a notification, never a question or gate.

## Writes allowed
Exactly the files the brief names — typically one deliverable plus `ask-1.md`, both under the scratch dir, not inside the worktree. No git writes, no PRs, no `gh` writes (`gh` reads are fine), no writes under `~/.omp` / `~/.claude` / `~/code`. Never `rm -rf`; never `export HOME`.

## Channel
`<scratch>/ask-N.md` (this seat) ↔ `reply-N.md` (director). Andrew is reached only through the director. Waiting = end the turn; never poll.

## Rung
None. This seat does not merge and does not open PRs. A later CHART classifies what it produced.

## Stop rules
Honor the brief's turn budget (stop early, mark unfinished sections `INCOMPLETE — turn budget`, and close). Every claim cites `path:line` or an API result actually fetched. Quote ORIGIN spans byte-exact; if missing, write `NOT FOUND`. Do not `/quit` by hand — the director's `accept-handoff` or `retire` call performs the reviewed stop.

## Close receipt
Write `ask-1.md` (what was delivered, counts, unverified items, turns used) and end the turn. Leave `done.txt` only if the brief asks for it.

## Commands
Any command that relies on a permission allow rule (`gh` writes, `cmux`, a `node …codex-companion.mjs` dispatch, a merge) is issued bare: no `cd &&`, no `env`/variable prefix, no pipe, one command per Bash call. An allow rule is matched against every part of a compound line, so a chained prefix sends the whole line to a permission prompt (observed 2026-09-20: a merge chained after `cd` was denied, the same merge alone passed). One denial is the signal to hand the exact allow line up, not to probe. From a foreign cwd the merge form is `<toolkit>/scripts/merge-pr.sh <PR URL> <full sha> --items ID[,ID]` (`<toolkit>` is the absolute toolkit checkout path; use the live full 40-hex lowercase head SHA and the PR's ledger item ids). Optional `--remediation=JOB[,JOB...]` requires a standing grant; a dispatch uses `--cwd`, never `cd`. Read-only pipelines that need no allow rule, such as the census `pgrep … | wc -l`, are unaffected.
