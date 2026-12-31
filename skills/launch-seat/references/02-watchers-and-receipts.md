# Context watcher, session binding and unarmed paths

`CHART`, `ROLL`, `RETRO`, `CLOSE`, `DIRECTOR`, and `continuation` launches arm a detached context watcher by
default. For OMP, the launcher accepts only the new same-cwd transcript that
contains the launch's exact one-time pointer marker; a concurrent decoy or
absence fails closed, and two transcripts carrying the marker refuse
`launch_seat_session_ambiguous`. For Claude, the launcher mints a session uuid
for each watched launch and starts the seat with `--session-id <uuid>` (cmux's
Claude wrapper keeps an explicit id instead of injecting its own; a sandboxed
launch reuses its sandbox uuid). Readiness accepts only a new process whose
every `--session-id` is that uuid, and the watcher binds to
`<project>/<uuid>.jsonl`, so a seat launched at the same moment by another
launch is skipped rather than adopted. Two processes that both claim the uuid,
or one process that names it beside another id, refuse
`launch_seat_session_ambiguous` and print `SESSION-AMBIGUOUS workspace=<ws>
candidates=<pids>` for manual resolution; the workspace is left open. Before any watched launch can create a
workspace, it creates the fresh seat-private `<scratch>/watch-<name>/` and
copies `wait-reply.py`. It does not print `LAUNCHED` until the watcher has
completed one context
measurement against that exact UUID. The detached environment removes inherited
Claude transcript/session overrides, and the ready PID must match both
`watcher.pid` and the watcher command. The receipt names `watcher_pid` and
`watcher_scratch`; `seat-lifecycle.tsv` records the same PID, session UUID, and
exact scratch. The 12th `launch-ledger.tsv` column records a per-launch context
override, `design` for a `--design` seat, or `-`. The launcher sends that exact scratch for its context rails
and reply channel. `WRAP` and `STOP` are
file-only notices: the watcher writes the marker in that scratch and never
types a rail notice into the seat's pane. A `--design` watcher (ROLL only)
writes neither marker, on first arm or any re-arm. Use
`~/claude-toolkit/scripts/safe-send.sh workspace:<n> "<message>"` to send into
a supervised session; it applies the same fail-closed prompt checks. It refuses
before typing any message that contains an ASCII digit, contains a newline or
control character, ends in whitespace, or starts with `y`, `Y`, `n`, or `N`.
Dry-run creates no watcher scratch.

The watcher also delivers the early alarm for a context that fills fast.
`spawn_ledger.py` adds a `GROWTH-WARN` row to `context.tsv`, once per session
and trigger: `rise` is a peak 100,000 or more above an earlier reading from the
last 3 minutes, `young` is a peak of 232,000 or more within 15 minutes of the
first reading. Seats with no STOP threshold get these rows too. Each poll the
watcher copies this session's rows, the seat's own checks' included, to
`<watch-scratch>/GROWTH-WARN`; a `--design` watch records and copies none. The
watch pointer sent to a Claude seat carries the command that waits for them,
`python3 <watch-scratch>/wait-reply.py <watch-scratch> --growth-warn
<scratch>/handoff-<label>.txt`. The seat runs it in the background and again
after each warning; its end wakes the seat. It has no time limit and ends when
the watcher is gone, when the watch scratch holds `STOP` or `done.txt`, or when
the seat's handoff packet is a non-empty file. So a seat that drafts its packet
early and works on gets no growth warning after that; its WRAP and STOP rails
go on unchanged. The pointer also tells the seat to stop the wait before its
packet final, which covers a seat closed without a packet. `watcher.out` prints
`growth-warning wait running` or `not running` for a Claude seat each time that
changes, so a seat without one shows there.

If discovery, detachment, or watcher initialization fails after cmux creates a
workspace, the command records a launch lifecycle identity. When a live process
and growth in its identified session transcript are verified, it records
`watch_unarmed_seat_live`, leaves the workspace open, and prints a `RE-ARM:`
command. When the process is live but its session cannot be identified, it
records `watch_unarmed_unverified`, leaves the workspace open, and prints the
PID and workspace for manual session resolution. Otherwise it records
`watch_unarmed` and closes the exact workspace when it has no older launch
record. The identity remains valid successor evidence for predecessor
acknowledgement or retirement. A successful close prints
`WATCH-UNARMED workspace-closed`. If the close fails, or that workspace id has
an older launch record, it prints `WATCH-UNARMED workspace-leftover`, the exact
manual close command, and refuses with
`launch_seat_watch_unarmed_workspace_leftover`. A seat that dies after a
pointer failure is closed by its recorded workspace UUID even when earlier
launches used its short ref. These paths do not print
`LAUNCHED` or write `workspace.txt`.

A launch is complete only when cmux acknowledged the launcher's own send of
the pointer text and its Enter, each on the first try. The launcher never
retries the pointer: cmux can answer `Socket closed before reply` after it has
typed the text, and such a send can still land after any pane read. A failed
text send is followed by no Enter, a failed Enter is not repeated, and nothing
more is typed into the pane, the watch pointer included. A dead seat keeps the
`DENIED` path: `launch_refused`, and its workspace is closed. A live seat
records `pointer_unsent` and prints `DENIED at <step>`, `POINTER-TEXT: <the
exact pointer>`, `INSPECT-PANE: workspace_uuid=<uuid>` only when the failed
send's error was `Socket closed before reply` or the failed step was the Enter
after an acknowledged text (read the pane first; the full pointer may sit
typed but unsubmitted in the input line; if the pane cannot show it was
submitted, treat it as unsent and submit or resend it, never send nothing),
and no line that is a runnable send. From then on every
cmux action of the launch targets the recorded workspace UUID, never the short
ref, which a concurrent retire can reassign. A Claude seat also prints
`SENDMESSAGE: <label>` (deliver the pointer by SendMessage), arms its watcher
with the usual arguments and `--workspace <uuid>` when that UUID still names
the launch's workspace, prints `WATCH-POINTER: <the watch pointer line>` in
place of sending it, and exits 3 with `launch_seat_launch_incomplete`. When the
UUID is unrecorded, unresolved or moved, or the arm fails, the seat is
recorded unarmed as above (`watch_unarmed_seat_live` or
`watch_unarmed_unverified`), the `RE-ARM:` line carries `--workspace <uuid>`,
no `WATCH-POINTER:` line is printed, and the launch still ends
`launch_seat_launch_incomplete`. An OMP seat is found by the pointer marker in
its session, which an unsent pointer never writes, so it stays unarmed: it
prints the re-arm instruction, `POINTER-TEXT:` and any `INSPECT-PANE:` line,
and exits 3 with `launch_seat_launch_incomplete`. `pointer_unsent` keeps the
launch row effective, so continuation and retire resolve the seat.

`launch-seat.sh watch --workspace` takes a short ref (`workspace:<n>`) or a
workspace UUID. A watcher armed by UUID keys its pane state by the UUID, and
its lineage scan reads that UUID in place of the original launch, which it
leaves out by launch identity, not by short ref (the label's own launch rows,
and any launch row that recorded the UUID); every other lineage member, such
as a successor, is still scanned by its short ref, also when a retire handed
it the original launch's short ref. A seat that dies after a pointer failure
is closed by its recorded UUID, whatever earlier launches used its short ref.

The lineage scan retries an unreadable `seat-lifecycle.tsv` or
`launch-ledger.tsv` up to four times, one second apart (five reads total per
file), so an in-progress launcher append can finish. Each attempt requires
UTF-8, a final newline unless empty, and every row's minimum field count.
If a file stays unreadable, the scan still records `lineage_unreadable`, holds
the idle FYI, and sends the existing one-per-episode incomplete-lineage ping.

`--no-watch` is the only bypass for these three kinds. It prints `NO-WATCH
EXPLICIT BYPASS` on stderr and records a `watch-bypass` lifecycle event. Use it
only when the caller has an external watcher with equivalent evidence.

A `ROWS:` launch's claimed ids are recorded by the item ledger, not by a file. Every claim event carries the holder label `<name>@<session>`, which is the `watch` row's field 3, `@`, field 7 in `seat-lifecycle.tsv`. Query it with `SELECT item_id FROM v_leases WHERE holder = :label` (current holds), or with the `item.state` events whose status is `claimed` and whose owner or claim equals the label (every id ever claimed, released ones included). No `launch-items` file exists.
