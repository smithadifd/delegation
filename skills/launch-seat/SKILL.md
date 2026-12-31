---
name: launch-seat
kind: personal
version: 1.0.0
description: >
  Launch an interactive CHART, ROLL, MERGE, SWEEP, or continuation seat in a fresh
  cmux workspace with pinned identity and durable file-channel receipts. Use when a
  director needs the reviewed launcher for one interactive orchestration seat or its
  read-only census/watcher helpers. NOT for launching builders, detached execution,
  resuming sessions, or bypassing harness safety rails.
---

# Launch Seat

Use the single reviewed entry point at `~/claude-toolkit/scripts/launch-seat.sh`.
It launches an interactive seat; it never launches a builder itself and never runs
`managed_hook_prereq.py`. A launched orchestrator must still apply
`orchestrate`'s managed destructive-hook prerequisite immediately before each
builder dispatch, including its narrowly scoped attended-override rules.

## Invocation

Make one covered Bash call for one launch. Supply an existing non-empty brief and
an exact model. OMP also requires an explicit thinking level.

```sh
~/claude-toolkit/scripts/launch-seat.sh launch --kind CHART --harness omp --model <provider/model> --thinking high --cwd <worktree> --brief <brief> --scratch <scratch> --name <title> [--hook <path>] [--lint <cmd>]
~/claude-toolkit/scripts/launch-seat.sh launch --kind ROLL --harness omp --model <provider/model> --thinking high --cwd <worktree> --brief <brief> --scratch <scratch> --name <title> [--hook <path>] [--lint <cmd>]
~/claude-toolkit/scripts/launch-seat.sh launch --kind ROLL --harness claude --model 'claude-opus-5-5' [--effort <low|medium|high|xhigh|max>] [--wrap <tokens> | --design] --cwd <worktree> --brief <brief> --scratch <scratch> --name <title> [--lint <cmd>]
~/claude-toolkit/scripts/launch-seat.sh launch --kind MERGE --harness claude --model <claude-id> --cwd <worktree> --brief <brief> --scratch <scratch> --name <title> [--lint <cmd>]
~/claude-toolkit/scripts/launch-seat.sh launch --kind SWEEP --harness claude --model <claude-id> --cwd <worktree> --brief <brief> --scratch <scratch> --name <title> [--lint <cmd>]
~/claude-toolkit/scripts/launch-seat.sh launch --kind DIRECTOR --harness claude --model 'claude-opus-5-5' --mode unattended --mandate <mandate> --worktree <repo-checkout>:<path> --brief <brief> --scratch <scratch> --name <title>
~/claude-toolkit/scripts/launch-seat.sh launch --kind continuation --harness omp --model <provider/model> --thinking high [--wrap <tokens>] --cwd <worktree> --brief <scratch>/handoff-<prev>.txt --scratch <scratch> --name <title> [--hook <path>] [--lint <cmd>]
```

Other subcommands (flags only; the behaviour is in the chapters):

```sh
~/claude-toolkit/scripts/launch-seat.sh launch ... [--sandbox [--transcript-timeout <seconds>]] [--unattended] [--no-watch] [--work-kind <id> [--pool-config <file>]] [--worktree <repo-checkout>:<new-path>]
~/claude-toolkit/scripts/launch-seat.sh census --cwd <cwd> --scratch <scratch> [--harness omp|claude] [--cmux <bin>]
~/claude-toolkit/scripts/launch-seat.sh watch --scratch <scratch> [--timeout-min N] [--session-id <uuid> --label <row> [--model <pinned id>]]
~/claude-toolkit/scripts/launch-seat.sh extract --spec <scratch>/extract.tsv --scratch <scratch> [--force]
~/claude-toolkit/scripts/launch-seat.sh acknowledge <predecessor-label> --successor <successor-label> --scratch <scratch>
~/claude-toolkit/scripts/launch-seat.sh retire <label> --scratch <scratch> [--no-successor]
~/claude-toolkit/scripts/safe-send.sh workspace:<n> "<message>"
```

`CHART`, `ROLL`, `RETRO`, `CLOSE`, `DIRECTOR`, and `continuation` launches arm a detached
context watcher by default; `--no-watch` is the only bypass. `--dangerously-skip-permissions`
stays refused. Quote a `[1m]` model id. `--effort` is Claude-only. `--wrap` is
ROLL and continuation only.

## Attach the watcher after birth

For a seat started by hand:

```sh
mkdir -p <scratch> && cp ~/code/claude-toolkit/scripts/wait-reply.py <scratch>/ && ~/code/claude-toolkit/scripts/launch-seat.sh watch --scratch <scratch> --install-helpers --session-id <this session uuid> --label <seat label> --model '<pinned id, e.g. claude-opus-5-5>' --poll-interval 120 &
```

Uuid and helpers: `references/05-census-and-manual-watch.md`.

## Refusal codes

Every code is printed as `launch_seat_<name>`:

- Sandbox: `sandbox_untrusted_repo`, `sandbox_harness_invalid`, `sandbox_codex_missing`, `transcript_missing`.
- Unattended: `unattended_harness_invalid`, `unattended_watch_missing`, `unattended_mode_invalid`.
- Watcher: `session_ambiguous`, `watch_unarmed_workspace_leftover`, `transcript_unavailable`.
- Effort, wrap and design: `effort_harness_invalid`, `effort_invalid`, `design_roll_only`, `design_wrap_conflict`.
- Work kind and pool config: `pool_config_invalid`, `work_kind_undeclared`, `work_kind_no_drivable_model`, `work_kind_unqualified`, `work_kind_unresolved`, `pool_config_without_work_kind`; Gemini Pro refuses `gemini_pro_refused`.
- Extract: `extract_range_missing`, `extract_exists_differing`.

## Fallback

- If the harness classifier denies the launcher call itself, print exactly one
  line, `! ~/claude-toolkit/scripts/launch-seat.sh <the same args>`, and stop.
  Do not retry, switch launch paths, use socket RPC, or claim success.

## Read next

After `install.sh --seats` the whole skill folder is linked, so relative paths work; the rest of this paragraph is about the toolkit's own `install.sh`, which links this file alone.
`install.sh` links this file alone as `~/.claude/commands/launch-seat.md`, so relative
paths from the link fail: run
`readlink ~/.claude/commands/launch-seat.md`, take that target's directory, and
open `references/<name>` there. Load only the one the step needs.

- `references/01-sandbox-and-confinement.md`: before a `--sandbox` or `--unattended` launch.
- `references/02-watchers-and-receipts.md`: when a launch prints `WATCH-UNARMED`, `SESSION-AMBIGUOUS`, or `RE-ARM:`, or to read the receipts and rail notices.
- `references/03-acknowledge-and-retire.md`: after `packet final`, or for a lane with no successor.
- `references/04-start-line-models-and-worktree.md`: before choosing a model, effort, `--work-kind`, or `--worktree`.
- `references/05-census-and-manual-watch.md`: for `census`, the foreground `watch`, and the context rail defaults.
- `references/06-pre-extract.md`: before a launch that writes `extract.tsv`.
- `references/07-rails.md`: before any launch, for the standing rails and the durable fallback.
- `references/08-known-failures.md`: when a workspace vanishes under a live seat.
- `references/disk-floor.md`: on a `disk_floor*` refusal or to set the floor.
