# Successor acknowledgement and retirement

After a successor receives `packet final`, it records the acknowledgement and retires the predecessor as separate bare calls:

```sh
~/claude-toolkit/scripts/launch-seat.sh acknowledge <predecessor-label> --successor <successor-label> --scratch <scratch>
~/claude-toolkit/scripts/launch-seat.sh retire <predecessor-label> --scratch <scratch>
```

`accept-handoff` performs those two operations together and keeps its one-line final summary.

When the successor launch row is not in `--scratch`, acknowledge and `accept-handoff` follow one launcher-recorded pointer: `--scratch/successor-scratch-<successor-label>`, a regular file holding a single absolute path `launch-seat.sh` wrote at launch (when `--scratch` was the canonical `watch-<name>` child of a parent that already held ledgers). Identity checks (harness, cwd, workspace, pid, `launched`, later than the predecessor) run against the followed rows. The caller never supplies a successor scratch; there is no glob or fuzzy match. A missing successor names the scratch searched (`launch_seat_retire_missing_successor`); a recorded pointer whose followed rows fail names both scratches (`launch_seat_retire_successor_scratch_mismatch`).

`retire` reads the 12-column `launch-ledger.tsv` and additive `seat-lifecycle.tsv`, then performs this fixed sequence:

1. Prove one exact launch identity: label, launch-ledger pid, watcher session, workspace (or the lifecycle row's recorded shared surface), transcript inode, later launch row, and acknowledgement or eligible `done.txt`; a self-contained kind (CHART, RETRO, CLOSE, DIRECTOR, and a design seat: a ROLL launch-ledger row whose column 12 is `design`) needs only its eligible `done.txt`, not a later launch row or acknowledgement. A ROLL or continuation target with no acknowledgement and no later launch row retires on its eligible `done.txt` only when the caller passes `--no-successor` (see *A lane that ends with no successor*, below); without the flag it refuses `launch_seat_retire_missing_successor`. The `done.txt` timestamp is compared with the transcript mtime captured before stopping the seat.
2. If the launch pid is alive, prove that it is the recorded process. The executable basename must be the launched harness (`claude` or `omp`), its `ps -o lstart=` birth time must be no later than the matching launch-ledger timestamp and at most 120 seconds earlier, and its argv must match: Claude carries the watcher row's exact `--session-id`; OMP has the exact `omp --cwd … --model … --thinking …` argv reconstructed from the launch row. Any missing or mismatched identity fails closed.
3. Address the seat by the cmux UUID recorded at launch. Launch stores the new workspace's UUID in the launch row (column 11; a shared row's surface UUID in column 12), read from `cmux --id-format both workspace list` on the one line that holds both the new ref and the launch name; anything else records `-`. A row without a UUID refuses with `launch_seat_retire_target_uuid_unrecorded` and the hand-run line; there is no fallback to the short ref, which cmux may reuse. The UUID must be listed on the same line as the recorded `workspace:N` (and, for a shared row, the surface UUID beside `surface:N`). From here on `/quit`, the close and any `--force` retry address only that UUID.
4. The recorded pid is checked with `ps -p <pid> -o pid=`: exit 0 is present, a silent exit 1 is gone, and anything else refuses with `launch_seat_retire_process_state_unknown`. Before typing, require Claude's captured pane to show an empty top-level input and no `esc to interrupt` busy status, then send `/quit` through `safe-send.sh --require-idle --cmux <the retire --cmux value> workspace-id:<uuid>` (or `surface-id:<uuid>`). A pane that is not idle is polled every 5 seconds for up to 40 seconds on the monotonic clock (at most 9 polls). Each poll first re-proves the process identity, that the UUID is still listed, that the transcript is the same file, and that the lifecycle, launch-ledger and acknowledgement evidence is unchanged; on the `done.txt` path it also re-proves `done.txt` itself, the later launch row that qualified it (on the `--no-successor` route, that there is still no acknowledgement and no later launch row), and that `done.txt` is no older than the transcript. Every command in a poll, including its sleep, runs under that deadline (`scripts/lib/bounded-run.py` kills the step's process group). A pane still busy at the bound, or any poll step past the deadline, refuses with `launch_seat_retire_idle_wait_timeout` and the hand-run line, with nothing typed; an identity mismatch refuses before any poll. OMP currently has no reviewed active-turn indicator, so OMP retirement fails closed with a hand-run line. A visible interactive prompt or any other safe-send failure refuses at once without retrying. safe-send exits 8 only for "not idle; nothing typed"; a failed `cmux send` exits 10 and a failed `send-key` exits 11, and neither is retried. safe-send re-checks the busy status after typing; a target that turns busy then refuses retirement with `/quit` typed but not submitted, and Enter is never pressed. Because `cmux send` returns before Claude Code draws the text, safe-send reads the pane again only while the typed text is not yet visible, for at most 3 seconds and 12 reads, and presses Enter once, only when a single read shows no prompt, no active turn and exactly `/quit` on the bottom-most input row; a prompt, a busy pane or a failed capture ends it at once, and a window that ends unconfirmed refuses as before with Enter not pressed. The idle check and the send are separate captures, so a turn that starts and ends between them is not seen.
5. Wait up to 60 seconds for the recorded launch pid to exit. An already-gone pid skips the send. Retirement never signals or kills the seat process. A timeout, or an unreadable `ps` result, warns that the typed `/quit` may be queued in the pane. A timeout while the pane shows Claude's exit-with-background-work dialog refuses with `launch_seat_retire_background_work` instead: retire never answers that dialog, and the printed close would stop the background work, so the refusal warns first and names the close command only after it; let the work finish, or stop it deliberately, before running the close. Right after `/quit` is typed and submitted (and on no path that refuses before it), the retire path appends a `quit-sent` row for the label to `seat-lifecycle.tsv`; the watcher stops pinging the owner for that seat once it reads that row, and an `ack` row alone does not stop it. If retire then refuses through its refusal paths (the exit wait, the background-work dialog, an unreadable `ps`, a settle or close-gate check), it appends a `quit-refused` row for the same label, carrying the refusal token, before the refusal returns; the watcher's latest row for the label wins, so the owner pings come back for a seat that is still live, and a retired seat (closed, receipt written) gets no such row. A failed workspace close after the seat has exited (`DENIED`, exit 3) is not one of those paths and writes no `quit-refused` row, so pings stay muted for a seat that is already gone. That append is best effort: if it fails the refusal is unchanged and still the only `launch_seat_` token on stderr. When the `quit-sent` append itself fails (`seat-lifecycle.tsv` is not a plain file), retire still waits out the exit and then refuses with `launch_seat_scratch_unsafe`, closing nothing and writing no receipt; it still tries the `quit-refused` append, which fails the same way in that case, so the single token on stderr is `launch_seat_scratch_unsafe`. A watcher that cannot read the ledger in full keeps pinging.
6. After verified exit, capture `transcript_activity_snapshot`, wait the fixed three-second settle interval, and require the parent plus every non-symlink sub-agent transcript to remain unchanged. A changing sub-agent keeps `launch_seat_retire_live_writing` and names its path.
7. Immediately before the plain close, and again before any `--force` retry, run the close gate under its own 15-second deadline: the UUID is still listed, the transcript is the same file, the evidence (and the `done.txt` predicate) is unchanged, no retirement receipt exists, and the recorded pid is provably gone. A failure refuses by its own name, or with `launch_seat_retire_gate_timeout` past the deadline, and never closes. Attempt the exact plain close by UUID. Only after this run proved the recorded process identity and then observed its exit, and only when one complete output line starts with cmux's namespaced `Error: confirmation_required:` diagnostic, retry the same UUID once with `--force`. Incidental `running process` text never enables force.
8. Write the retirement receipt in the exact watcher scratch and print `live predecessor seats: <N>`.

For the final count, a *live predecessor* is a lifecycle `launch` row other than the retired target and the newest launch row (the current head) whose recorded workspace still appears as an exact whole field in `cmux workspace list`; a `shared` row instead requires its recorded surface as an exact whole field in that workspace's surface list. Every matching row counts once. A failed list after a successful close prints `live predecessor seats: unknown` and does not undo the retirement.

All evidence, executable/birth identity, and target-idleness checks finish before `/quit` is typed, and are re-proven on every idle poll and at every close gate. There is no fuzzy lookup, group close, process signal, or bypass flag: `--no-successor` skips no identity, idleness, `done.txt`, settle or close-gate check, and replaces only the later-launch requirement. A stop, wait, or close denial prints the one exact hand-run close command. The watcher consumes `retired-<label>.txt` and prints `retired`.

## Cleanup rows after retire

When a caller retires another seat, the retired seat's open worktree cleanup rows are copied to
the caller's registry, wherever their paths lie; the retired seat's registry is unchanged. Caller identity is the
`CLEANUP_SEAT` and `CLEANUP_ITEMS_REGISTRY` pair the launcher pinned in the caller's session.
After a successful transfer, the printed plan covers only rows this retire carried, checked
under that caller identity. An invalid or missing caller registry skips transfer and warns
that the fallback plan was checked for the retired seat, not the caller. So does a transfer
that is not complete, and the warning says which: exit 1 is
`cleanup rows only partly transferred` (committed with conflicts; each conflicting row stays
with the retired seat), exit 2 is `cleanup transfer ... incomplete`, another exit is
`cleanup transfer ... failed`, and an exit 0 whose output is outside the helper's grammar is
`cleanup transfer ... not confirmed`.

A predecessor's rows go to at most one successor. When `seat-lifecycle.tsv` records an `ack`
that hands the retired seat to a seat other than the caller, retire transfers nothing and the
warning names that successor, who already holds the rows (or takes them through
`accept-handoff`). The recorded successor, or any caller when no `ack` row names the retired
seat, gets the rows as above. Retire reads the lifecycle when it offers the rows, at the end
of the run; a lifecycle that cannot be read (not a regular file, a symlink, a read error), more than
one `ack` row for the seat, or an `ack` row outside the 13-field form `acknowledge` writes also
transfers nothing and says which. None of this changes retirement's outcome.

`accept-handoff` moves the predecessor's rows to the successor once the acknowledgement is
recorded, whether or not the retire in the same run succeeds. The sweep helper re-reads that
`ack` row (`worktree-sweep.py transfer --accepted`) before it opens either registry, and
refuses when no row, or more than one, hands the predecessor to that successor. A denied retire
keeps its exit status and refusal, writes no receipt and prints no removal plan; its last line
names the refusal and says the rows were still offered to the successor. A rerun carries
nothing twice.

The transfer carries every worktree row the predecessor holds, wherever its path lies, so a
lane worktree dispatched under a lane scratch other than the predecessor's lifecycle scratch
moves too. No lane-scratch record is needed for that, and `roll-dispatch.sh` writes none.

The helper prints one `cleanup_transfer_result:` JSON line per row, then one
`cleanup_transfer: <N> rows from <predecessor> to <successor>` line. Only an exit 0 with output
in exactly that form is reported as done, on stdout. Any other result is named on stderr in the
words above (`only partly transferred`, `incomplete`, `failed` or `not confirmed`) and never
changes the retirement outcome.

## A lane that ends with no successor

A ROLL or continuation lane that finishes without handing off writes `done.txt` in its watcher scratch as its last action and says nothing after; a later transcript write makes `done.txt` stale. The supervising seat then retires it:

```sh
~/claude-toolkit/scripts/launch-seat.sh retire <lane-label> --scratch <lane scratch> --no-successor
```

A supervising seat is not a successor: `acknowledge <lane-label> --successor <supervisor-label>` still refuses `launch_seat_retire_missing_successor`, and so does `retire` without the flag. `acknowledge` and `accept-handoff` do not take the flag. `retire` accepts it only when the lane's launch-ledger kind is ROLL (column 12 not `design`) or `continuation`, no `ack` row names the lane, and no later `launched` row that did not end refused follows it in the same launch ledger. Otherwise it refuses `launch_seat_retire_no_successor_inapplicable` before `done.txt` is read and before anything is typed, names which of the three causes fired, and the remedy is to rerun without the flag. A missing `done.txt` still refuses `launch_seat_retire_no_ack`, a stale one `launch_seat_retire_stale_identity`, and an acknowledgement or later launch row that appears during the idle wait refuses `launch_seat_retire_stale_identity`. Nothing new is recorded: the `quit-sent` row, with no `ack` row and no later launch row for the lane, is the durable record of this route.
