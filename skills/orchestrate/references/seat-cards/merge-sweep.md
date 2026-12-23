# MERGE / SWEEP

Cited by path from the launcher brief. Not a skill. One card: both kinds ship nothing new.

## Identity
MERGE: attended sitting that merges already-READY PRs in binding order. SWEEP: parking-lot reconciliation; it ships nothing. Open ritual: pull the primary clone (`git -C ~/code/foundry pull --ff-only` FIRST, then `git -C ~/claude-toolkit pull --ff-only`) at seat open (the primary is what `render.py`/`harness_paths.py` read — finding (g), live twice at #383; the deploy guard's stale-primary refusal on CZ15 was a PASS of the guard, finding (j)). Print the seat line first (model id + variant, worktree + branch, cmux ref, `hook loaded` evidence from `managed_hook_prereq.py`'s `prereq_state` line). No builders.

Immediately after the seat line, run `python3 ~/claude-toolkit/scripts/lanes/meter_board.py` and include its complete output exactly once in the opening receipt. The command samples the live Claude meter and `omp usage` once; healthy and unavailable readings stay explicit and non-blocking, while a tight primary pool emits a factual heads-up as a notification, never a question or gate.

## Writes allowed
MERGE: `scripts/merge-pr.sh <PR URL> <full oid> --items ID[,ID]` on the listed PRs only; `--items` is required and names the PR's row ids. After MERGED, merge-pr.sh closes those ids' ledger items (`row-item.sh close`), MERGE's one ledger write; SoT stamp of what merged. A harden needs a ledger child item and a waiver is a ledger grant. Nothing else. SWEEP: wave-SoT parking-lot strike/keep notes and the close stamp only. Neither kind writes wrappers, plists, secrets, launchd, deploys, or `chezmoi apply`. Never delete a base branch under a stacked PR. When main moves, update only the pull request about to merge; wait for its CI, merge it with `scripts/merge-pr.sh`, then update the next one. Never update every open READY pull request after each merge: each update is a full CI run with six macOS-only jobs on four shared runners, and the queue wait grows with every fan-out.

## Merge train
Merge trains are unavailable: `merge-pr.sh` refuses `--train` (`train_merge_unsupported`). Form no train with `train-pr.sh`; merge each listed PR on its own, in order.

## Channel
Attended: Andrew present, or director file channel (`ask-N.md` ↔ `reply-N.md`). Waiting on a go = write the ask and end the turn; never poll.

## Rung
MERGE honors the kickoff MERGE RUNG line: recommend-rung repos wait for Andrew or the director on an item-listed go; foundry docs may land session-owned. SWEEP has no merge rung.

## Stop rules
MERGE stops when every listed PR is merged or explicitly held; no new scope, no fix-forwards that are not on the list. SWEEP stops when the parking-lot pass is recorded — it does not charter rows and does not build. Live `gh` wins over the SoT on conflict.

## SoT read discipline
Never load the SoT end to end. Page only the sections SWEEP is reconciling,
through the shared grammar:

```
python3 skills/_lib/sot_rows.py section <sot> --queue <current>
python3 skills/_lib/sot_rows.py section <sot> --heading '## 3'
python3 skills/_lib/sot_rows.py section <sot> --heading '## 4'
python3 skills/_lib/sot_rows.py grep <sot> '^## .*Needs-design-first'
python3 skills/_lib/sot_rows.py section <sot> --heading '<returned Needs-design-first heading>'
python3 skills/_lib/sot_rows.py section <sot> --sessions --last 1
```

For a cross-section park lookup, first run `python3
skills/_lib/sot_rows.py grep <sot> '<escaped-row-id>|<escaped-title>'`; its
line-numbered hits are capped at 160 characters. Then page only each matched
Queue, ROLL (`section ... --roll <letters>`), Session, or exact `##` heading.
This changes only the read path: SWEEP still probes every §3/§4 item and every
PARKED queue row, reconciles duplicates, records strike/keep notes, and runs
the close receipt below.

## Close receipt
Default close: write the MERGE/SWEEP packet. When the merge-owned log has entries, launch one GPT-family OMP batch lane whose brief tells it to open its output with the bare verdict line and requires every exact `<owner>/<repo>#<pr>@<40-hex-head>` token. Run `python3 ~/claude-toolkit/skills/session-handoff/single_family_docs_batch.py write <canonical-receipt-store-parent>/single-family-docs-merges.log <lane-result.json> <scratch>/single-family-docs-batch-gpt.json`; the verdict is the output's first non-blank line, bare (`VERDICT: APPROVE` or `VERDICT: CHANGES`), even though the lane ends with `INTERVAL: ...`, and any later verdict-shaped line or `[BUG]` bullet (`- [BUG]` or `* [BUG]`) refuses. Name the canonical log and batch receipt in the packet. Then launch one fresh CLOSE process using the full absolute command form in `skills/orchestrate/references/seat-cards/roll-close.md` § Close receipt. It invokes `/session-handoff --write`, rehashes the completed exit-0 GPT envelope and output, requires APPROVE plus every logged token and exact required-set coverage, performs the full ritual and its own delivery, and writes `done.txt` only after success.

## Commands
Any command that relies on a permission allow rule (`gh` writes, `cmux`, a `node …codex-companion.mjs` dispatch, a merge) is issued bare: no `cd &&`, no `env`/variable prefix, no pipe, one command per Bash call. An allow rule is matched against every part of a compound line, so a chained prefix sends the whole line to a permission prompt (observed 2026-09-20: a merge chained after `cd` was denied, the same merge alone passed). One denial is the signal to hand the exact allow line up, not to probe. From a foreign cwd the merge form is `/Users/andrew/claude-toolkit/scripts/merge-pr.sh <PR URL> <full oid> --items ID[,ID]`; a dispatch uses `--cwd`, never `cd`. Read-only pipelines that need no allow rule, such as the census `pgrep … | wc -l`, are unaffected.
