# Start line, model variants, work kind and worktree

The composed start line the launcher sends (and waits for as an exact
process) is the interactive form only — OMP:
`omp --cwd <cwd> --model <provider/model> --thinking <level> [--hook <path>]`;
Claude Code: `claude --model <claude-id> --name <label> --effort <level> [--session-id <uuid>]` (the cwd comes from the cmux
workspace, not a flag; `--session-id` is the launcher-minted uuid on watched and
sandboxed launches; a dry run shows it only for `--sandbox`, because a watched
launch mints its uuid only when it really starts). Claude seats are named after their label. No `--no-session`: every interactive kind (CHART,
ROLL, RETRO, CLOSE, MERGE, SWEEP, DIRECTOR, continuation) owns its own transcript so
`spawn_ledger.py`, `close_ask_rail.py` and `omp_error_ledger.py` bind to it
(`--no-session` is only for the separate `-p`/print forms elsewhere, e.g.
`orchestrate`'s confirm-seat probe). Nothing else is ever spliced into it.

Model variants and effort: `continuation`, `ROLL`, `CHART`, `RETRO`, and
`CLOSE` accept the exact trailing `[1m]` variant. The three self-contained
kinds also accept plain model ids whose shared model-window table entry is at
least one million tokens. `MERGE` and `SWEEP` refuse the suffix.
Quote the id — `[1m]` is a glob to the shell. `--effort` is Claude-only and
takes the CLI's own set (`low|medium|high|xhigh|max`); an OMP launch with it
refuses `launch_seat_effort_harness_invalid`, an unknown level refuses
`launch_seat_effort_invalid`, and an absent flag launches with `medium`.
An explicit value wins. The ledger's fifth column carries the effective effort
for a Claude seat where an OMP seat carries its `--thinking` level.

Unattended directors accept only exact model ids from the launcher's installed `skills/launch-seat/config.json` key `unattended_director_models`, which defaults to `["claude-opus-5-5"]`. Callers cannot redirect this policy file through the environment or command line.

Work kind: `--work-kind <id>` (a work kind declared in the pool configuration:
the seed's work-kind ids, filled by the installed pool baseline
`pool-defaults.json`, with `--pool-config <file>` merged over it when given) lets a launch omit `--model`. The launcher takes the first
eligible model for that work kind that its harness can drive — a `claude-*` id
for `--harness claude`, a `provider/model` selector for `--harness omp` — and
prints `MODEL <id> reason=pool-config work_kind=<id> rank=<n>/<m> harness=<h>
config=<shipped-defaults|override> skipped=<ids|->` before the start line. When
that first model sits in a pool declared `billing: api` (dollars, no quota), the
launcher instead takes the cheapest model the work kind lists in that pool at or
under the pool's `ceiling` by the model's dated `price` (a tie keeps the declared
order), and the receipt ends `policy=none billing=api price=<n> ceiling=<n|->`;
a pool whose every drivable model is over its ceiling refuses
`launch_seat_work_kind_no_drivable_model` by name. A `quota` pool is unchanged.
An explicit `--model` still wins and is printed as `reason=caller-pinned`. A
pool configuration that does not load or validate refuses
`launch_seat_pool_config_invalid`, an undeclared work kind
`launch_seat_work_kind_undeclared`, no drivable eligible model
`launch_seat_work_kind_no_drivable_model`, a registry that qualifies none of the
eligible models for the work kind `launch_seat_work_kind_unqualified`, and a
resolver that cannot run
`launch_seat_work_kind_unresolved`; `--pool-config` without `--work-kind`
refuses `launch_seat_pool_config_without_work_kind`. Nothing falls back to a
model. The chosen id then passes every check an explicit one does, so a
resolved Gemini Pro still refuses `gemini_pro_refused`. Without `--work-kind`
the output is unchanged.

To create a worktree deliberately, replace `--cwd` with
`--worktree <repo-checkout>:<new-path>`. When freshness matters, the director
first runs `git -C <repo> fetch origin` as its own one-command Bash call. The
launcher verifies the local `origin/main` read-only, prints its resolved SHA,
derives the new branch name from `<new-path>`'s basename, and creates the
worktree from that ref. It never creates a worktree without that flag.
