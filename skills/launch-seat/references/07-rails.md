# Rails

- Never use `omp -r`, `--resume`, print mode, yolo/bypass flags, a prompt
  argument, or detached execution. The launcher uses cmux CLI only. Its socket
  RPC is not an MCP and is not a permission bypass.
- The launcher sends the start line first, waits for that exact process, then
  sends the brief pointer. After watcher arming it sends the exact
  `<scratch>/watch-<name>/` path; that directory remains the seat's
  `done.txt` / `ask-<n>.md` / `reply-<n>.md` / `WRAP` / `STOP` channel. The
  automatic watcher also surfaces each regular `ask-<n>.md` at the wave
  scratch root or in one direct non-`watch-*` subdirectory, once across watcher
  restarts. Its matching reply stays beside that ask as `reply-<n>.md`; deeper
  paths and other watchers' `watch-*` directories are not scanned. The brief
  remains outside scratch. Receipts are `workspace.txt`, the
  12-column `launch-ledger.tsv`, the additive `seat-lifecycle.tsv`,
  the `gh-state/` census, the burn-override snapshot (`gh-state/burn-directive`
  plus `gh-state/burn-directive.meta`), and the installed wait helpers. The
  snapshot is one authored, expiring override from a configurable directives
  directory (default relative `roadmaps/directives`, override
  `LAUNCH_SEAT_DIRECTIVES_DIR`); missing or expired files resolve to the token
  `none`, two concurrently-active files refuse, and the snapshot does not
  change routing or spend. A context watcher
  records the resolved session's device/inode identity and exits with a printed
  `retired` reason after the successful close writes
  `retired-<label>.txt` into that exact recorded watcher scratch.
- **Durable fallback:** if the cmux workspace `launch-seat.sh` created for a
  seat disappears from `cmux workspace list` while that seat's process (the
  pid recorded in `launch-ledger.tsv`) stays alive, `read-screen`/`send`
  cannot reach it any more — there is no cmux channel left. The durable
  fallback is peer `SendMessage`, addressed by the name `ListAgents` reports
  for that seat (e.g. `chart-dc-89`); run `ListAgents` to find the current
  name, then relay the same pointer content over `SendMessage` instead of
  `send`. See 08-known-failures.md for the recorded incident; root cause OPEN.

- Andrew may add
  `Bash(/Users/andrew/claude-toolkit/scripts/launch-seat.sh:*)` to
  `permissions.allow` by his own hand. That is his gate. Never write or grant
  this permission from the skill or script.
- `--lint <cmd>` is the CW14 attachment seam and runs before launch when
  supplied. Its absence is currently allowed; the manual in-seat lint remains
  required until CW14 supplies the command.
