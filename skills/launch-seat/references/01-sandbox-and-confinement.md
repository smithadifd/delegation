# Sandbox and confinement

`--sandbox` (Claude harness only, opt-in) starts the seat as
`codex sandbox -c sandbox_mode="workspace-write" -c sandbox_workspace_write.network_access=true -c sandbox_workspace_write.writable_roots=[...] -- claude --model <id> --name <label> --effort <level> --session-id <uuid>`
and prefixes `CLAUDE_SEAT_UNATTENDED=1 SEAT_SCRATCH=<scratch>` so the child sees
both. The five writable roots are the worktree, the absolute git common dir,
`~/.claude/projects/<cwd-slug>/`, `~/.claude/session-env/<uuid>/`, and the
scratch; `~/.claude` as a whole, `~/.claude.json` and the memory dir are never
roots. The launcher mints the uuid and creates the two `~/.claude` dirs before
the seat starts (a root cannot cover a directory that does not exist yet, and a
missing transcript dir loses the session silently). It refuses
`launch_seat_sandbox_untrusted_repo` unless `~/.claude.json` records
`hasTrustDialogAccepted: true` for the main repo root (the parent of the git
common dir), `launch_seat_sandbox_harness_invalid` for a non-Claude harness, and
`launch_seat_sandbox_codex_missing` when `codex` is not on PATH. After process
readiness, sandboxed launches require the pinned transcript to exist and
increase in size within 90 seconds. `--transcript-timeout <seconds>` overrides
that window. Failure sends one `notify-owner.sh` notification, closes the exact
workspace through the normal refusal path, and reports
`launch_seat_transcript_missing`. Non-sandbox launches do not perform this
check. `--dangerously-skip-permissions` stays refused. The readiness pattern
accepts either the `codex sandbox ... -- claude ...` parent or the `claude`
child.

## Unattended seats

`--unattended` (Claude harness only) prefixes
`CLAUDE_SEAT_UNATTENDED=1 SEAT_SCRATCH=<watch scratch>` to the start line, where
the watch scratch is the absolute `<scratch>/watch-<label>` directory the
watcher uses, and lays that directory out before the start line is typed. The
Claude guard hook then answers an ask with a denial instead of a prompt nobody
is there to answer, and appends one line to `<watch scratch>/owed.log` (UTC
time, the ask's reason and the first 200 bytes of the command, tab-separated).
The director's tick reads that file and nudges the seat to rerun the step.
Every watched seat's pane state, attended or not, is recorded separately, in
`<watch scratch>/pane-episodes.log`, as `pane_blocked`, `pane_unknown` and
`pane_clear` lines; `owed.log` holds denials only, so `owed-flush.sh` never
counts or rotates pane records. A
DIRECTOR `--mode unattended` launch gets the same two variables without the
flag. Under `--sandbox` the watch scratch replaces the sandbox's
`SEAT_SCRATCH`; it sits inside the scratch root, so it stays writable.
`--dry-run` prints the start line with both variables. Refusals, each before
anything launches: `launch_seat_unattended_harness_invalid` for OMP (its guard
hook does not read the variable), `launch_seat_unattended_watch_missing` with
`--no-watch` or a kind that has no watcher (MERGE, SWEEP), and
`launch_seat_unattended_mode_invalid` with DIRECTOR `--mode attended`.
