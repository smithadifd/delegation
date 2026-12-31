# Census and the manual watch form

Use `~/claude-toolkit/scripts/launch-seat.sh census --cwd <cwd> --scratch <scratch> [--harness omp|claude] [--cmux <bin>]`
for the read-only census alone. When `<scratch>/workspace.txt` names a
workspace launched into that scratch, the census also checks its presence in
`cmux workspace list`; if the workspace is absent there and the pid recorded
for it in `launch-ledger.tsv` is still alive (checked read-only via `ps`, never
`kill`), it prints exactly `workspace_gone <ws> pid_alive <pid>` instead of
staying silent. Use
`~/claude-toolkit/scripts/launch-seat.sh watch --scratch <scratch> [--timeout-min N]`
in the foreground only for a seat started outside the launcher's automatic
path. It waits for `done.txt` or the next `ask-<n>.md`; answer an ask by writing
the corresponding `reply-<n>.md` yourself. With `--session-id <uuid> --label
<row> [--model <pinned id>]` the same watch also measures the seat's context
between polls and writes `<scratch>/WRAP` and `<scratch>/STOP`, and
`<scratch>/GROWTH-WARN` for a context that fills fast. The `--growth-warn` wait
(`02-watchers-and-receipts.md`) needs `<scratch>/watcher.pid`, which only the
launcher's detached watcher writes, so it ends at once beside a foreground
watch; read `GROWTH-WARN` there instead. The defaults
come from the shared `skills/_lib/model-windows.tsv` table: standard Claude
models use STOP 200000 and WRAP 150000; ROLL and `--kind continuation` launches
on one-million-token models use STOP 360000 and WRAP 300000; the launcher checks
only the kind and the window, not the predecessor's kind, so every
one-million-token continuation gets these rails. Other watched work on those
models uses WRAP 240000.
Self-contained work records context without either directive (growth warnings
still apply). `--wrap N` applies
to ROLL and continuation launches; it overrides WRAP and sets STOP to
`N + 60000`. The launcher refuses
an override whose STOP would exceed the model window.
Context watch allows up to 180 seconds for the transcript to appear before
starting the 90-second initial-measurement grace. A missing transcript then
refuses as `launch_seat_transcript_unavailable`; overrides above 600 seconds
are invalid. On the next `ask-<n>.md`, the foreground manual form waits for a
detached successor to report ready, then prints its PID and a command labelled
for use only if that successor dies. Only the first ask wakes the supervising
terminal; later asks are reported in `<scratch>/watcher.out`, which the
supervisor reads (or re-arms in the foreground) to keep receiving wake-ups.
The automatically armed form continues monitoring in the same process after
an ask.
A Claude `watch` with neither `--cwd` nor a matching launch row looks the
transcript up by session id (`~/.claude/projects/*/<id>.jsonl`); no single
match refuses at once as `launch_seat_watch_cwd_required`, naming `--cwd`.
A manually started process gets the same watcher after birth: run this
`watch` form against its transcript UUID from any shell, and tell the process
the `<scratch>` path so it polls `WRAP`/`STOP`. Pass `--model` so the shared
table can select the correct window. `LAUNCH_SEAT_STOP_TOKENS` and
`LAUNCH_SEAT_DRAIN_TOKENS` override either default; empty means default.
The uuid is the seat transcript's basename under `~/.claude/projects/<slug>/`.
`--install-helpers` also installs `log.sh`, `ping.sh` and `notify-owner.path`
into `<scratch>`, as a launch does for a DIRECTOR or ROLL seat.
