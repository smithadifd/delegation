# Free-disk floor

`launch-seat.sh launch` refuses to start a seat when the volume that will hold
its scratch directory is short of free space. It creates nothing when free
space is below the floor, or when free space cannot be read, unless the floor
is explicitly 0.

## Setting the floor

- `--disk-floor <gb>` on the launch line wins, even when empty (an empty
  value is refused, never read as absent).
- Otherwise the `LAUNCH_SEAT_DISK_FLOOR_GB` environment variable.
- Otherwise 30 GB.

The floor is a non-negative whole number of GB. `0` turns the check off and
reads no disk at all.

## What is measured

The launcher makes `--scratch` absolute (a relative path is read against the
directory the launch runs from), walks up to its nearest existing ancestor and
runs `df -k` on it. With `--worktree` it checks the worktree path the same way
too, so both volumes the seat writes must clear the floor. Free GB is the
`Available` column of the second line (the 1K-block count) divided by 1048576,
rounded down. The launch row in `seat-lifecycle.tsv` records the floor that was
applied in its last field.

The check runs after the scratch guard and before the scratch directory, any
receipt, any worktree, its branch or cleanup row, or any cmux workspace is
created, so a refusal leaves nothing behind. It runs on `--dry-run` too.

## Refusals

- `launch_seat_disk_floor_invalid`: the floor is empty, negative or not a
  whole number.
- `launch_seat_disk_floor_unreadable`: no existing ancestor, `df` failed, or
  its second line has no numeric `Available` column.
- `launch_seat_disk_floor`: free space is below the floor. stderr first
  prints `launch_seat_disk_floor: free=<n>GB floor=<n>GB (ancestor=<path>)`.
  When the work-audit report exists
  (`$XDG_STATE_HOME/claude-toolkit/work-audit/latest.txt`, or the path in
  `LAUNCH_SEAT_DISK_AUDIT_REPORT`), up to three of its root lines follow, to
  show what is taking the space.

## Recovering

Free space on that volume (old worktrees and scratch under `~/work` are the
usual cause) and launch again. Set the floor lower, or to 0, only when you
know the seat needs little disk.
