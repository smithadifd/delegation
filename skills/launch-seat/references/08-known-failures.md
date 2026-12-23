# Known failures

- **cmux workspace vanished under a live seat (2026-09-18).** A launcher
  created `workspace:7` for a Claude seat; about 7 minutes later that
  workspace was gone from `cmux workspace list` while the seat's process
  (PID 7619) stayed alive and working. The director lost `read-screen` and
  `send` entirely — no cmux channel remained to a live seat it had launched.
  It recovered only by reaching the seat over peer `SendMessage`, addressed
  by the name `ListAgents` reported for it (e.g. `chart-dc-89`). Evidence,
  cited per fact: the vanishing and the `SendMessage` recovery are recorded
  in `<scratch>/director-note-2.md` § Row (13) AMENDED;
  PID 7619 is attested in `<scratch>/director-note-1.md`
  (bounded PID diagnostic `ps -p 7619` or bounded count `pgrep -c -f claude`); `<scratch>/launch-ledger.tsv`'s
  `workspace:7` row confirms the launch record itself (its pid field reads
  `-` — the ledger does not carry the pid). **Root cause: OPEN** — do
  not diagnose or "harden" the workspace lifecycle from a guess; this entry
  only records the failure and the fallback that worked. `census`'s
  `workspace_gone <ws> pid_alive <pid>` line (see 05-census-and-manual-watch.md) makes a
  recurrence visible instead of silent; it does not fix or explain the
  disappearance.
