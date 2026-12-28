#!/usr/bin/env bash
# scripts/roll-dispatch.sh — one call per dispatch: worktree, handback dir, brief, lane.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MK_BRIEF="$SCRIPT_DIR/mk-builder-brief.py"
ROLL_QUEUE="$SCRIPT_DIR/roll-queue.sh"
CLAUDE_LANE="$SCRIPT_DIR/claude-lane.sh"
LANE_PREREQ="$SCRIPT_DIR/../skills/orchestrate/managed_hook_prereq.py"
ROOTS_HELPER="$SCRIPT_DIR/lane_roots.py"
CLEANUP_HELPER="$SCRIPT_DIR/worktree-sweep.py"
HARDENING_HELPER="$SCRIPT_DIR/hardening_debt.py"
DESIGN_TIER="$SCRIPT_DIR/../skills/orchestrate/design_tier.py"
ROW_ITEM="$SCRIPT_DIR/row-item.sh"
LAUNCH_ROWS="$SCRIPT_DIR/../skills/launch-seat/launch_rows.py"
SEAT_HOLDER="$SCRIPT_DIR/seat_holder.py"

usage() {
  cat <<'EOF'
usage: roll-dispatch.sh --scratch DIR --row ID --round N --repo-path CLONE --branch NAME
                        --wt PATH (--row-lines FILE | --item ITEM)
                        [--fix] [--round-kind code|evidence-only] [--diff-main SHA]
                        [--unattended|--attended] [--row-history TEXT] [--size S|M|L]
                        [--from-receipts STORE --pr N --receipts-round N]
                        [--seat NAME] [--unclaimed REASON]
                        (--detached MODEL THINKING | --claude | --claude-lane MODEL)

ID must match [A-Za-z0-9][A-Za-z0-9._-]* (roll_dispatch_bad_row otherwise).
Creates the worktree from origin/main when PATH is absent (never forced), makes
DIR/handback/ID-rN/, renders the builder brief with scripts/mk-builder-brief.py
(given --scratch DIR, and the --harness value of the lane chosen, --claude or
--detached, which picks the brief's file-edit method; the brief's DESIGN: check
reads only the row lines, never the SoT cell), then either queues the build lane or prints
AGENT_BRIEF=<brief> WT=<wt> HANDBACK=<path> for the seat's Agent call (--claude),
or starts the builder itself as one sandboxed Claude lane (--claude-lane).

Before either launch, including reuse, check origin on GitHub. PUBLIC sets
the clone-local user.name and user.email to the signed-in account's display
name and GitHub noreply identity. PRIVATE and INTERNAL leave them alone.
Unknown visibility refuses (roll_dispatch_visibility_unknown) except for
the public vendor sources fetched anonymously by skills-ci.yml. An unreadable
account, failed write or override refuses (roll_dispatch_identity_failed).
Local settings are shared by linked worktrees and persist on a later stop;
a retry checks visibility again and reapplies both settings for public repos.

The repository is the one the fetch address of origin names, and the push
address must name the same one. One other push address is accepted, for a clone
whose push is blocked on purpose. It is, letter for letter,
  no-upload.invalid:blocked
and it must be the only push address git reports. The repository then comes
from the fetch address. Every other address is judged as before. The launcher
accepts the block; it does not require it or check that it is there.

Exactly one of --row-lines FILE and --item ITEM names the row lines
(roll_dispatch_row_source otherwise, both or neither, before anything is
created). --row-lines FILE is a file the seat wrote, as for a ticket still in
markdown. --item ITEM replaces it for a ticket filed in the ledger: before
the row lock is taken and before anything below is created, scripts/row-item.sh
row-lines ITEM renders the item's current spec (one read of the ledger
LEDGER_DB names) into a temporary file, whose first line names the item and
the spec version it rendered. Every row-lines reader below (the design gate,
the brief renderer, the hardening report, the Size: line) reads that render
unchanged. Once the hand-back dir exists the render is installed there as
DIR/handback/ID-rN/row-lines-rN.md, and the dispatch reads it from there; the
temporary file is removed on every exit. Refused, exit 2:
  roll_dispatch_row_source               both or neither of --row-lines and
                                         --item
  roll_dispatch_item_row_mismatch        --item names another id than --row (a
                                         round's lock, records and hand-back
                                         dir are keyed on --row, so the spec
                                         must be that row's own)
  roll_dispatch_item_refused             row-item refused the render (the line
                                         carries its refusal: an absent item,
                                         no spec, an unreadable ledger or
                                         spec, a revision still stale after
                                         its one re-read, LEDGER_DB unset), or
                                         the render's first line does not name
                                         the item and a spec version
  roll_dispatch_item_row_lines_unwritable the render could not be installed in
                                         the hand-back dir, or that dir is the
                                         ledger's own directory (compared by
                                         device and inode, as row-item compares
                                         --out); a later stop: the rollback
                                         below applies
An --item dispatch prints ROW_SPEC_VERSION=<N>, the version its first line
names, after its DISPATCH line. The render writes nothing to the ledger; the
claim below does.

The row claim. Every dispatch claims its row for the dispatching seat in the
ledger LEDGER_DB names, after the --item render and before the row lock and
anything else is created; a dispatch whose claim does not hold creates
nothing. The holder comes from launcher-pinned state only: CLEANUP_SEAT (the
seat's name, set by scripts/launch-seat.sh) and the session of that seat's
latest `watch` row after its latest `launch` row in L/seat-lifecycle.tsv,
where CLEANUP_ITEMS_REGISTRY must be exactly L/watch-<CLEANUP_SEAT>/cleanup-
items.tsv. The holder is <seat>@<session>, the label the seat's own launch
claims under, so a row the launch claimed is already this seat's (a fresh
lease is a no-op and writes no event). A pinned seat whose lifecycle has no
such `watch` row (launched --no-watch) claims under the bare seat name and
says so on stderr:
  roll_dispatch_holder_name_only SEAT
--seat NAME names the seat only when nothing is pinned (neither variable
set), and the holder is then NAME. scripts/seat_holder.py beside this file
resolves the holder; scripts/loop_adapter.py runs the same resolver, so the
two name one holder for one pinned state. Every ledger event the claim
writes has the seat's bare name as its actor. The claim is `row-item.sh
claim ID --seat
HOLDER --ttl 43200`, run through skills/launch-seat/launch_rows.py run, which
bounds it (ROLL_DISPATCH_ROW_ITEM_TIMEOUT seconds, default 15) and reads its
verdict from row-item's status line. On a --row-lines dispatch an absent item
(row_item_not_found) is minted first (`row-item.sh ensure ID --title ID
--source row:ID`), then claimed, and stderr says so:
  roll_dispatch_item_minted ID
An --item dispatch never mints. Refused, exit 2, before anything is created:
  roll_dispatch_seat_conflict SEAT NAME  a pinned seat and a different --seat
  roll_dispatch_no_holder                nothing pinned and no --seat
  roll_dispatch_holder_unresolved SEAT REASON
                                         a pin that does not read: one of the
                                         two variables alone, a registry path
                                         that is not the canonical one, a
                                         lifecycle file that is not a regular
                                         UTF-8 file, a malformed row of the
                                         seat, or no `launch` row of the seat
  roll_dispatch_row_claimed ID HOLDER    another holder's live claim
  roll_dispatch_row_unconfirmed ID TOKEN the ledger did not answer: the call
                                         timed out (timeout, timeout_unreaped),
                                         row-item exited 2 with
                                         row_item_ledger_failed or
                                         row_item_read_failed, or LEDGER_DB is
                                         unset (ledger_unset)
  roll_dispatch_row_claim_refused ID TOKEN
                                         any other claim or mint refusal (a
                                         closed or blocked item, a stale
                                         revision, a usage token, unparsed)
A row this seat holds through an open loop hand-off (scripts/loop-adapter.sh
hand-off, run before the dispatch) answers the claim with the finding
row_item_loop_held: row-item exits 0, writes nothing, and gives that finding
only to the seat whose holder the row's claim names. That one verdict counts
as the claim holding, and the dispatch goes on with nothing written to the
ledger. Another holder's hand-off is still row_item_held, refused as
roll_dispatch_row_claimed; every other verdict keeps its meaning.
--unclaimed REASON (one non-empty line) is the break-glass for a ledger that
does not answer. The claim is still tried first, and the flag is honoured
only on the roll_dispatch_row_unconfirmed verdicts, never on a held claim or
any other refusal. Honoured, the dispatch goes on unclaimed, prints
  roll_dispatch_unclaimed ID TOKEN REASON
on stderr and writes DIR/handback/ID-rN/unclaimed.txt (holder=, token= and
reason= lines; a path there that cannot be written is
roll_dispatch_unclaimed_unrecorded, a later stop: the rollback below
applies). A claim the dispatch took stays when a later step stops it.

--detached queues the lane through scripts/roll-queue.sh (pool gate, unattended
fix-brief history admission) as ROLL_MODEL=MODEL ROLL_THINKING=THINKING with
--scratch DIR, the mode flag, --row-history, --size, ID, N and the rendered brief.
roll-queue.sh runs the lane in DIR/ID/worktree, so --detached refuses any other
PATH (roll_dispatch_omp_wt_not_queue_worktree) before creating anything.
roll-queue.sh returns once the lane is queued; the lane then runs detached. This
relays its QUEUED line and any LANE_WAIT_COMMAND= line, then prints
LANE_RESULT_PATH=DIR/ID/run-rN.json (the lane-result/v1 envelope roll-queue.sh
writes when the lane ends); on a refusal it prints roll-queue's exit code and
exits with it. Full roll-queue output goes to DIR/handback/ID-rN/roll-queue.out.

--claude-lane MODEL renders the brief as --claude does and then starts the
builder itself, one sandboxed lane through scripts/claude-lane.sh, with no seat
and no AGENT_BRIEF line. It stays in the FOREGROUND until the lane ends and exits
with the lane's own status: run it in the background, one call per row, and wait
with the LANE_WAIT_COMMAND= line it prints. LANE_RESULT_PATH= on stdout means the
launcher got past its refusals. MODEL is one full Claude model id, given once, as
claude-lane.sh judges it (claude_lane_model_unpinned otherwise). It excludes
--claude and --detached, and --round is a plain whole number (no r, no leading
zero). It never falls back to another mode, model or an unsandboxed claude.
Refused before the row is claimed or anything is created, exit 2:
  roll_dispatch_claude_missing           no claude on PATH
  roll_dispatch_lane_result_exists: PATH DIR/results/ID-build-rN.json exists; the
                                         round was run (checked again below)
Right after the row lock, before the worktree is made or checked, it takes the
worktree lock roll-queue.sh takes, DIR/locks/worktree-<24 hex>.lock, without
waiting, and holds it until the lane has ended or the rollback is done. Refused,
exit 2, with nothing created but the lock files:
  roll_dispatch_worktree_locked: WT      another lane or dispatch holds the lock,
                                         or the holder record beside it names a
                                         live process or does not read. A record
                                         that says gate=starting was left by a
                                         launcher killed while it started the
                                         builder, and never clears itself: check
                                         that no builder is working in WT, then
                                         remove the record by hand (stderr names it)
  roll_dispatch_worktree_lock_unavailable: LOCK
                                         the lock file cannot be opened or locked,
                                         or was replaced meanwhile
Then, exit 2 and rolled back:
  roll_dispatch_worktree_path_changed: LOCKED is now WT
                                         the worktree made is not at the locked
                                         path; the worktree stays, and the same
                                         command then locks its real path
  roll_dispatch_lane_round_recorded: PATH
                                         the round has a head record or a
                                         snapshot: start a new round
  roll_dispatch_lane_brief_exists: PATH  a brief this call did not make is there;
                                         it is left alone
  roll_dispatch_lane_brief_unpublished: PATH
                                         the rendered brief could not be linked
                                         to its place
Once the brief is final, in this order: claude-lane.sh --dry-run, the managed hook
check (managed_hook_prereq.py --harness claude, with no attended override, and
with --unattended when the dispatch has it, which also needs that check's
unattended evidence), the head record of round 2 or more, the check of both
locks, the launch. Exit 2:
  roll_dispatch_claude_lane_refused: ID  the dry run refused (its reason is above)
  roll_dispatch_claude_lane_prereq_refused: ID
                                         the hook check refused
  roll_dispatch_worktree_lock_lost: WT LOCK
                                         the file at LOCK is not this run's:
                                         nothing is started and nothing removed
Recovery. A call refused before the launch takes back the brief, the --from-receipts
findings record, the worktree and the round-1 design record it made, so the same
command can be run again; the claim, the branch, the base record and the hand-back
dir stay. When a later stop leaves the brief but no result: with a head record or a
snapshot, start a new round; with neither, check that no builder was started from
that brief, then move it (and the findings record) aside by hand. A lane that
started and died keeps its result: start a new round, and do not relaunch it with
claude-lane.sh, which runs no hook check and takes no worktree lock. The launcher
keeps the lock and the builder never gets it; when the launcher alone is killed,
its holder record keeps the worktree busy until the builder's process group is
gone. The lock and the record do not cover a builder started another way, a
dispatch from another DIR, or a process that left the builder's group, such as a
command in a session of its own: that one can still write in the worktree when
the next dispatch gets in.

--row-history TEXT is the row's own history instruction. It needs --fix and
cannot be used with --attended; it is passed to mk-builder-brief.py and, for
--detached, to roll-queue.sh.

--round-kind code|evidence-only elects the rendered/launch kind; evidence-only
requires --fix and numeric round >=2, including filed --item dispatches.
Exact raw row-lines markers still elect; history cannot contain the reserved
marker and evidence-only history is renderer-owned. Final appended information
must agree with the renderer's kind. Near misses do not elect.
--diff-main SHA pins independently observed upstream main for a numeric fix.
It is a full lowercase commit id, never derived from tracking refs, a merge
parent or prose. Both options occur at most once and are forwarded as trusted
launch inputs, including in the Claude launch contract. No verifier override.
For either kind of fix at numeric round >=2, shared history with local
origin/main after the recorded base requires --diff-main
(roll_dispatch_diff_main_required). Without a pin, missing, incomplete or
ambiguous history refuses roll_dispatch_main_history_unreadable. Both stop
before rendering, exit 2. The local ref can reveal overlap, not prove
freshness or supply the pin. Observe main independently before retrying.

--from-receipts STORE --pr N --receipts-round N go together or not at all,
and need --fix (roll_dispatch_from_receipts_args otherwise, before anything
is created). They are passed to mk-builder-brief.py, which renders review
round N of pull request N's open findings from the receipt store STORE into
the fix brief and writes the round's findings record under DIR/dispatch/.

--size S|M|L is passed to roll-queue.sh on --detached (pool-gate --deadline
1800|3600|5400). Absent, the first line of FILE matching Size: (S|M|L)
(optional leading whitespace, an optional - or * bullet, optional bold
markers around Size) supplies it, taking the larger letter of a trailing
range separated by -, /, or an en dash (Size: S-M → M). With neither,
roll-queue.sh gets no --size (gate default).
A value other than S, M, or L is refused by name before anything is created.
--claude and --claude-lane ignore --size and the Size: line.

Before anything is created but the row lock file below,
skills/orchestrate/design_tier.py gate checks the row's DESIGN-TIER: line in
FILE against the floor its paths compute. A
tier 2 or 3 row also needs one DESIGN-PASS: line in FILE naming a design-pass
receipt under DIR that the review runner wrote and indexed, approved with no
open BUG and bound to this row's current scope; the round-1 dispatch records
it in DIR/dispatch/ID.design, and later rounds read that record. When its own
gate reported creating that record, the dispatch says so on stderr once its
brief is written and its lock released:
  design record ROW: recorded PATH
and prints nothing of the kind at a later round, for a row below tier 2, or
when it stops.
In its place, never beside it, the owner's Design pass exception:
line carries an election to dispatch without an approved pass: it names this
row's current scope and the row's own design-pass receipts under DIR, which
the gate checks whatever their verdict, and the record keeps the line. For a
row first dispatched before the gate wrote that record, a
later round refuses design_record_missing until design_tier.py adopt records
the pass. A refusal is one named stderr line, exit 2. The grammar and every
refusal name are in design_tier.py.

A round-1 dispatch is all or nothing. Before it writes its round record,
the gate refuses a row whose DESIGN: block the brief renderer would refuse
(design_block_missing, design_block_incomplete, design_block_unknown_part,
...), so such a row stops before anything is created. From the gate's pass
until the brief is written, a dispatch that stops (any other render refusal,
a worktree or base-record refusal) takes back what it created: the worktree
it added (git worktree remove, never forced; a worktree that was there before
is never removed) and, at round 1, the round record its own gate created.
The gate runs with --report-record and names the record it created by its
device and inode, taken from the file it wrote; the record is removed only
while that path still holds that file. A record the gate did not report
creating (one another dispatch wrote, before or during this one) is never
removed, and no later round's record is ever removed. A record that is not
removed, or a gate report that does not read, leaves the record in place
with one warning line on stderr naming it, and the dispatch keeps its own
exit code. The branch, the hand-back dir, the base record below and the lane
registry rows stay, and a rerun reuses them, so a corrected re-dispatch needs
no hand removal.

Dispatches of one row never overlap. Before the gate runs, a dispatch takes
the row lock: an exclusive, non-blocking flock on the file DIR/dispatch/ID.lock
(beside the base record below), through a descriptor the dispatch keeps open
until its brief is written or its rollback has finished, so no dispatch of the
row can read a round record another dispatch of the row may still take back.
The kernel frees the lock when that descriptor is closed, or when the
dispatch and every process that inherited the descriptor have exited, so a
killed dispatch frees its own lock. The descriptor is closed before the lane
is queued: a lane never holds the lock. The lock file is never removed:
DIR/dispatch and ID.lock stay after every dispatch, as ID.base and ID.design
do, so a dispatch refused at the gate leaves DIR/dispatch/ID.lock behind,
unlocked. Once it holds the lock, the dispatch writes one holder record, the
whole content of the file:
  pid=<digits> host=<hostname, whitespace as _> started=<YYYY-MM-DDTHH:MM:SSZ>
the pid being roll-dispatch's own. A dispatch that finds the lock held reads
that record and refuses at once, exit 2, creating and removing nothing and
leaving the file as it is; it never waits, and no lock is ever broken:
  roll_dispatch_row_busy                 another dispatch of the row holds the
                                         lock (the line names its pid, host
                                         and start, or says holder unknown
                                         when the record does not read); the
                                         lock path is a directory or not a
                                         regular file; or the lock could not
                                         be taken
  roll_dispatch_lock_holder_gone         the lock is held, but its record names
                                         a pid on this host that is not
                                         running: something that dispatch
                                         started inherited the descriptor
On roll_dispatch_lock_holder_gone, find the holder with lsof on the lock path
and end that process; the kernel then frees the lock. A lock file is never
removed by hand: if its holder is dead, the kernel has already freed it. The
one removal a person makes here is a directory at the lock path, which a
dispatch from before the lock became a file left, and only after checking
that no dispatch of the row is running.
Every removal on the rollback first checks that the file at the lock path is
still the one this dispatch holds (a regular file with its descriptor's
device and inode). A dispatch that finds it is not (a person deleted or
replaced the lock file of a running dispatch) removes nothing at all: no
record and no worktree. It prints one stderr line, once per run:
  roll_dispatch_lock_lost: ROW LOCK      the row lock at LOCK is not this run's
On the rollback it keeps its own exit code. On the success path, checked once
the brief is written, it keeps the brief, the worktree and the records,
launches no lane (no AGENT_BRIEF line, no roll-queue.sh call) and exits 2. The
lock does not guard against that person: once the file at the path is not
the one a running dispatch holds, a second dispatch can take a new one and
overlap it. Never delete or rename a lock file. The
lock lies where the base record does, so a dispatch dir inside the worktree,
the git common dir or the hand-back dir refuses
roll_dispatch_base_record_unconfined before the lock is taken.

Dispatches of different rows on one clone take turns at the clone's shared
.git/config, whatever their seat or scratch dir. git worktree add -b writes the
new branch's tracking keys there and a public repository's identity is written
there, and git gives up at once when another process holds its own config lock.
So a dispatch takes the config lock, an exclusive flock on the file
roll-dispatch-config.lock in the clone's git common dir, twice and briefly:
around the branch check and the worktree add, and around the two identity
writes, never over the gh calls between them. The row lock is always taken
first. Each time it waits at most 60 seconds. The lock is held by the process
that runs git, which passes the descriptor to no child, so the kernel frees it
when that process exits, however it exits, and a hook left running cannot keep
it. The file is empty, is never read and stays after every dispatch: never
delete or rename it. Refused, exit 2, skipping the write it guards:
  roll_dispatch_config_busy: ROW LOCK    the wait ran out; the lock path is not
                                         a regular file, or was replaced
                                         meanwhile; the lock could not be
                                         opened or taken; or git names no
                                         common dir (LOCK is then -)
At the worktree add nothing has been created in the clone but the lock file; at
the identity writes the rollback above applies. A git command run outside this
script does not take this lock.

Before the brief is rendered, the gate's base is taken from the row's dispatch
record DIR/dispatch/ID.base: one line holding a full 40-hex commit id, then a
newline. It is resolved from a ref once per row and never again: the row's
first dispatch (--round 1, no record yet) writes the merge base of the
worktree's HEAD and refs/remotes/origin/main there, before any lane of the row
runs. Every dispatch that finds the record uses it, never a ref, for the base;
the id must name a commit that is an ancestor of the worktree's HEAD.
scripts/roll-verify.sh and scripts/lane-launch.sh read the same record as the
builder return check's --base. The record sits outside the worktree, its git
common dir and the hand-back dir, and the lane profiles keep DIR/dispatch
read-only, so a lane cannot rewrite it. Refused, exit 2:
  roll_dispatch_base_record_missing      a later round (N > 1) finds no record
  roll_dispatch_base_record_malformed    not a regular file holding exactly one
                                         40-hex id and a newline
  roll_dispatch_base_record_not_a_commit the id names no commit
  roll_dispatch_base_record_not_ancestor the id is not an ancestor of HEAD
  roll_dispatch_base_unresolved          the first dispatch's merge base does
                                         not resolve
  roll_dispatch_base_record_unconfined   the record would land inside one of
                                         those roots
  roll_dispatch_base_record_unwritable   the record could not be created (or
                                         appeared meanwhile)

After the brief is rendered, the open `-H` hardening tickets in the harness
roadmaps whose text names a file of the row's `Collision group:` line (in FILE)
of the repository (the clone's origin remote) are written under `## Hardening in scope`
to DIR/handback/ID-rN/hardening-in-scope.md, and appended to the brief when there is
anything to list (open tickets or `unparsed:` lines). It is a read-only report: a missing
harness root, an unreadable roadmaps directory or a failed read prints one warning on
stderr and never stops the dispatch. One line,
HARDENING_IN_SCOPE=<path>, names the file. The grammar is in scripts/hardening_debt.py.

--claude, numeric round 2 or more: before the AGENT_BRIEF line, the round's
head record DIR/dispatch/ID-rN.head is published through scripts/lane_result.py
--publish-round with the worktree's HEAD, the worktree, its git common dir and
the hand-back dir as roots, and the round kind and --diff-main this dispatch
resolved, as roll-queue.sh and lane-launch.sh publish it on their routes, so
roll-verify.sh finds it whichever way the seat starts the builder (the Agent
tool or claude-lane.sh). A complete record for the same inputs is reused;
round 1 publishes none. A publisher refusal launches nothing (no AGENT_BRIEF
line) and leaves the brief, the worktree and the records. Refused, exit 2:
  roll_dispatch_round_head_REASON: RECORD  REASON is the publisher's own
                                         (invalid, unconfined, malformed,
                                         conflict, snapshot_incomplete,
                                         snapshot_invalid, unwritable); a
                                         failure it does not name is invalid

--claude and --detached print at most six lines, seven with --item. --claude-lane
prints its DISPATCH lines and then what claude-lane.sh prints.
EOF
}

scratch="" row="" round="" repo_path="" branch="" wt="" row_lines="" item=""
fix=0 mode="" omp_model="" omp_thinking="" claude=0 row_history="" size=""
from_receipts="" pr="" receipts_round="" seat_flag="" unclaimed_reason="" unclaimed_set=0
round_kind="" diff_main="" lane_model="" detached_given=0
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --sot|--queue)
      echo "roll-dispatch: --sot and --queue are retired: the markdown queue is no longer a dispatch source; dispatch the row with --item <ID> (or --row-lines FILE)" >&2
      exit 2 ;;
    --scratch|--row|--round|--repo-path|--branch|--wt|--row-lines|--item)
      if [ $# -lt 2 ]; then echo "roll-dispatch: $1 needs a value" >&2; exit 2; fi
      case "$1" in
        --scratch) scratch="$2" ;;
        --row) row="$2" ;;
        --round) round="$2" ;;
        --repo-path) repo_path="$2" ;;
        --branch) branch="$2" ;;
        --wt) wt="$2" ;;
        --row-lines) row_lines="$2" ;;
        --item) item="$2" ;;
      esac
      shift 2 ;;
    --round-kind|--diff-main)
      option="$1"
      if [ $# -lt 2 ] || [ -z "$2" ]; then echo "roll-dispatch: $option needs a value" >&2; exit 2; fi
      if [ "$option" = --round-kind ]; then
        if [ -n "$round_kind" ]; then echo "roll-dispatch: repeated --round-kind" >&2; exit 2; fi
        round_kind="$2"
      else
        if [ -n "$diff_main" ]; then echo "roll-dispatch: repeated --diff-main" >&2; exit 2; fi
        diff_main="$2"
      fi
      shift 2 ;;
    --fix) fix=1; shift ;;
    --from-receipts|--pr|--receipts-round)
      if [ $# -lt 2 ] || [ -z "$2" ]; then echo "roll-dispatch: $1 needs a value" >&2; exit 2; fi
      case "$1" in
        --from-receipts) from_receipts="$2" ;;
        --pr) pr="$2" ;;
        --receipts-round) receipts_round="$2" ;;
      esac
      shift 2 ;;
    --row-history)
      if [ $# -lt 2 ] || [ -z "$2" ]; then echo "roll-dispatch: --row-history needs a value" >&2; exit 2; fi
      row_history="$2"; shift 2 ;;
    --seat)
      if [ $# -lt 2 ] || ! [[ "$2" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; then
        echo "roll-dispatch: --seat needs a seat name matching [A-Za-z0-9][A-Za-z0-9._-]{0,63}" >&2; exit 2
      fi
      seat_flag="$2"; shift 2 ;;
    --unclaimed)
      if [ $# -lt 2 ] || [ -z "${2//[[:space:]]/}" ] || [[ "$2" == *$'\n'* ]] || [[ "$2" == *$'\r'* ]]; then
        echo "roll-dispatch: --unclaimed needs a one-line, non-empty reason" >&2; exit 2
      fi
      unclaimed_reason="$2"; unclaimed_set=1; shift 2 ;;
    --size)
      if [ $# -lt 2 ] || [ -z "$2" ]; then echo "roll-dispatch: --size needs a value" >&2; exit 2; fi
      case "$2" in
        S|M|L) size="$2" ;;
        *) echo "roll-dispatch: --size must be S, M, or L" >&2; exit 2 ;;
      esac
      shift 2 ;;
    --unattended|--attended) mode="$1"; shift ;;
    --detached)
      if [ $# -lt 3 ]; then echo "roll-dispatch: --detached needs MODEL THINKING" >&2; exit 2; fi
      omp_model="$2"; omp_thinking="$3"; detached_given=1; shift 3 ;;
    --claude) claude=1; shift ;;
    --claude-lane)
      if [ -n "$lane_model" ]; then echo "roll-dispatch: repeated --claude-lane" >&2; exit 2; fi
      if [ $# -lt 2 ] || [ -z "$2" ] || [[ "$2" == -* ]]; then
        echo "roll-dispatch: --claude-lane needs a model id" >&2; exit 2
      fi
      lane_model="$2"; shift 2 ;;
    *) echo "roll-dispatch: unrecognized argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

for need in scratch row round repo_path branch wt; do
  if [ -z "${!need}" ]; then
    echo "roll-dispatch: --${need//_/-} is required" >&2
    exit 2
  fi
done
if [ -n "$row_lines" ] && [ -n "$item" ]; then
  echo "roll_dispatch_row_source: give exactly one of --row-lines FILE and --item ITEM (got both)" >&2
  exit 2
fi
if [ -z "$row_lines" ] && [ -z "$item" ]; then
  echo "roll_dispatch_row_source: give exactly one of --row-lines FILE and --item ITEM (got neither)" >&2
  exit 2
fi
# A round's lock, records and hand-back dir are keyed on --row, so the spec an
# --item dispatch builds from must be that row's: the two name one id.
if [ -n "$item" ] && [ "$item" != "$row" ]; then
  echo "roll_dispatch_item_row_mismatch: --item $item is not --row $row (a round builds from its own row's spec)" >&2
  exit 2
fi
# The row names paths (worktree, hand-back dir, roll-queue's job dir), so it is
# one plain path component: no '/', no leading dot. Same grammar as
# mk-builder-brief.py, checked here before anything is created.
if ! python3 -I -c 'import re, sys; sys.exit(0 if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", sys.argv[1]) else 1)' "$row"; then
  echo "roll_dispatch_bad_row: --row must match [A-Za-z0-9][A-Za-z0-9._-]* (got $row)" >&2
  exit 2
fi
# --claude-lane is --claude's brief and head record with its own launch step.
if [ -n "$lane_model" ]; then
  if [ "$claude" -eq 1 ] || [ "$detached_given" -eq 1 ]; then
    echo "roll-dispatch: --claude-lane excludes --claude and --detached" >&2
    exit 2
  fi
  if ! [[ "$round" =~ ^[1-9][0-9]*$ ]]; then
    echo "roll-dispatch: --claude-lane needs --round as a whole number with no prefix or leading zero (got $round)" >&2
    exit 2
  fi
  claude=1
fi
if [ -n "$omp_model" ] && [ "$claude" -eq 1 ]; then
  echo "roll-dispatch: --detached and --claude are exclusive" >&2
  exit 2
fi
if [ -z "$omp_model" ] && [ "$claude" -eq 0 ]; then
  echo "roll-dispatch: one of --detached MODEL THINKING or --claude is required" >&2
  exit 2
fi
# mk-builder-brief.py refuses --row-history without --fix, and roll-queue.sh
# refuses it with --attended; refuse both here before anything is created.
if [ -n "$row_history" ] && [ "$fix" -eq 0 ]; then
  echo "roll-dispatch: --row-history requires --fix" >&2
  exit 2
fi
if [ -n "$row_history" ] && [ "$mode" = "--attended" ]; then
  echo "roll-dispatch: --row-history cannot be used with --attended" >&2
  exit 2
fi
# Validate election syntax before claims, locks, directories or publication.
if [ -n "$round_kind" ] && [ "$round_kind" != code ] && [ "$round_kind" != evidence-only ]; then
  echo "roll-dispatch: --round-kind must be code or evidence-only" >&2; exit 2
fi
if [ -n "$diff_main" ] && ! [[ "$diff_main" =~ ^[0-9a-f]{40}$ ]]; then
  echo "roll-dispatch: --diff-main must be a full lowercase commit id" >&2; exit 2
fi
numeric_fix=0
if [ "$fix" -eq 1 ] && [[ "${round#r}" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
  numeric_fix=1
fi
if [ "$round_kind" = evidence-only ] || [ -n "$diff_main" ]; then
  if [ "$numeric_fix" -eq 0 ]; then
    echo "roll-dispatch: evidence-only and --diff-main require --fix and numeric round >=2" >&2; exit 2
  fi
fi
if [ -n "$row_history" ] && { [ "$round_kind" = evidence-only ] || printf '%s\n' "$row_history" | grep -Fxq 'ROUND KIND: evidence-only'; }; then
  echo "roll-dispatch: reserved or renderer-owned round history" >&2; exit 2
fi
# The receipt store, its pull request and its review round reach
# mk-builder-brief.py together, for a fix round only; it refuses any other
# set, so refuse it here before anything is created.
receipt_args=0
for value in "$from_receipts" "$pr" "$receipts_round"; do
  [ -z "$value" ] || receipt_args=$((receipt_args + 1))
done
if [ "$receipt_args" -ne 0 ] && [ "$receipt_args" -ne 3 ]; then
  echo "roll_dispatch_from_receipts_args: --from-receipts, --pr and --receipts-round go together (got $receipt_args of 3)" >&2
  exit 2
fi
if [ "$receipt_args" -eq 3 ] && [ "$fix" -eq 0 ]; then
  echo "roll_dispatch_from_receipts_args: --from-receipts needs --fix" >&2
  exit 2
fi

if [ -n "$omp_model" ]; then
  # roll-queue.sh runs the lane in <scratch>/<id>/worktree and takes no worktree
  # argument, so a dispatch that names a model must name that path. realpath of the full
  # <scratch>/<row>/worktree path (and of --wt) sees through a worktree symlink.
  queue_wt="$(python3 -I -c 'import os, sys; print(os.path.realpath(os.path.join(sys.argv[1], sys.argv[2], "worktree")))' "$scratch" "$row")"
  given_wt="$(python3 -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$wt")"
  if [ "$given_wt" != "$queue_wt" ]; then
    echo "roll_dispatch_omp_wt_not_queue_worktree: --detached needs --wt $scratch/$row/worktree (resolves to $queue_wt; got $wt resolving to $given_wt)" >&2
    exit 2
  fi
else
  wt_name="$(python3 -I -c 'import os, sys; print(os.path.basename(os.path.normpath(sys.argv[1])))' "$wt")"
  if [ "$wt_name" != "$row" ]; then
    echo "roll_dispatch_wt_row_mismatch" >&2
    exit 2
  fi
fi

# --claude-lane: what can be known before the claim. claude_lane.py is the one
# judge of a model id, and it finds claude the way this check does.
refuse_lane_result() {
  if [ -e "$1" ] || [ -L "$1" ]; then
    echo "roll_dispatch_lane_result_exists: $1" >&2
    exit 2
  fi
}
if [ -n "$lane_model" ]; then
  "$CLAUDE_LANE" --check-model "$lane_model" || exit 2
  if ! python3 -I -c 'import shutil, sys; sys.exit(0 if shutil.which("claude") else 1)'; then
    echo "roll_dispatch_claude_missing" >&2
    exit 2
  fi
  refuse_lane_result "$scratch/results/${row}-build-r${round}.json"
fi

# The design tier, before anything is created. The round record it writes
# for a tier 2 or 3 row must lie outside the worktree, the git common dir and
# the hand-back dir, as the base record below.
if [ ! -f "$DESIGN_TIER" ]; then
  echo "roll_dispatch_design_gate_missing: $DESIGN_TIER" >&2
  exit 2
fi

# The holder, from launcher-pinned state only (see the usage text), through
# the shared resolver scripts/seat_holder.py. Prints `HOLDER AGENT NAME_ONLY`
# on exit 0; exit 3 `PINNED GIVEN` (a conflict), 4 (nothing pinned, no
# --seat), 5 `SEAT REASON` (a pin that does not read). Any other exit (a
# resolver that does not run) is refused below as internal.
claim_holder="" claim_agent="" holder_rc=0
holder_out="$(python3 -I "$SEAT_HOLDER" "${CLEANUP_SEAT:-}" "${CLEANUP_ITEMS_REGISTRY:-}" "$seat_flag")" || holder_rc=$?
case "$holder_rc" in
  0)
    read -r claim_holder claim_agent holder_name_only <<<"$holder_out"
    if [ -z "$claim_holder" ] || [ -z "$claim_agent" ]; then
      echo "roll_dispatch_holder_unresolved - internal" >&2
      exit 2
    fi
    [ "$holder_name_only" != 1 ] || printf 'roll_dispatch_holder_name_only %s\n' "$claim_agent" >&2
    ;;
  3) printf 'roll_dispatch_seat_conflict %s\n' "$holder_out" >&2; exit 2 ;;
  4) echo "roll_dispatch_no_holder" >&2; exit 2 ;;
  5) printf 'roll_dispatch_holder_unresolved %s\n' "$holder_out" >&2; exit 2 ;;
  *) echo "roll_dispatch_holder_unresolved - internal" >&2; exit 2 ;;
esac

# --item: the row lines are the item's current spec, read once, here, before
# the row lock and before anything is created. The render goes to a temporary
# dir outside DIR, removed on every exit, so a refusal leaves nothing behind;
# once the hand-back dir exists it is installed there and read from there.
# Its first line names the item and the spec version; that version is the
# one ROW_SPEC_VERSION= prints.
render_dir=""
spec_version=""
drop_render() {
  [ -n "$render_dir" ] || return 0
  rm -f "$render_dir/row-lines.md" "$render_dir/row-item.err" 2>/dev/null || :
  rmdir "$render_dir" 2>/dev/null || :
  render_dir=""
}
if [ -n "$item" ]; then
  render_dir="$(mktemp -d "${TMPDIR:-/tmp}/roll-dispatch-item.XXXXXX")" || {
    echo "roll_dispatch_item_refused: $item (no temporary dir for the render)" >&2
    exit 2
  }
  trap drop_render EXIT
  item_rc=0
  bash "$ROW_ITEM" row-lines --out "$render_dir/row-lines.md" --harness roll-dispatch \
    --agent roll-dispatch -- "$item" > /dev/null 2> "$render_dir/row-item.err" || item_rc=$?
  if [ "$item_rc" -ne 0 ]; then
    printf 'roll_dispatch_item_refused: %s (row-item exited %s: %s)\n' "$item" "$item_rc" \
      "$(head -n 1 "$render_dir/row-item.err" 2>/dev/null)" >&2
    exit 2
  fi
  spec_version="$(python3 -I -c '
import re, sys
path, item = sys.argv[1], sys.argv[2]
try:
    with open(path, "rb") as handle:
        first = handle.readline().decode("utf-8")
except (OSError, UnicodeDecodeError):
    raise SystemExit(1)
m = re.fullmatch(r"Ledger item (\S+) spec version ([1-9][0-9]*)\n", first)
if not m or m.group(1) not in (item, "rm-" + item):
    raise SystemExit(1)
print(m.group(2))
' "$render_dir/row-lines.md" "$item")" || spec_version=""
  if [ -z "$spec_version" ]; then
    echo "roll_dispatch_item_refused: $item (the rendered row lines do not name the item and a spec version on their first line)" >&2
    exit 2
  fi
  row_lines="$render_dir/row-lines.md"
fi

# The row claim: after the --item render, before the row lock and before
# anything is created (see the usage text). ri_* hold one bounded row-item
# call's verdict: ok|fail, row-item's exit code (- when the runner never saw
# one), the item or the failure token, and the holder a row_item_held names.
row_item_timeout="${ROLL_DISPATCH_ROW_ITEM_TIMEOUT:-15}"
row_item_run() {
  local verdict="" rc=0
  ri_verdict=fail; ri_rc=-; ri_token=unparsed; ri_holder=-
  verdict="$(python3 -I "$LAUNCH_ROWS" run --detail --timeout "$row_item_timeout" \
    --helper "$ROW_ITEM" -- "$@" --harness roll-dispatch --agent "$claim_agent" 2>/dev/null)" || rc=$?
  [ "$rc" -eq 0 ] || return 0
  if [[ "$verdict" =~ ^ok\ ([0-9]{1,9})\ ([A-Za-z0-9_.-]+)$ ]]; then
    ri_verdict=ok; ri_rc="${BASH_REMATCH[1]}"; ri_token="${BASH_REMATCH[2]}"
  elif [[ "$verdict" =~ ^fail\ ([0-9]{1,9}|-)\ (row_item_held)\ ([A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}|-)$ ]]; then
    ri_rc="${BASH_REMATCH[1]}"; ri_token="${BASH_REMATCH[2]}"; ri_holder="${BASH_REMATCH[3]}"
  elif [[ "$verdict" =~ ^fail\ ([0-9]{1,9}|-)\ ([A-Za-z0-9_.-]+)$ ]]; then
    ri_rc="${BASH_REMATCH[1]}"; ri_token="${BASH_REMATCH[2]}"
  fi
  return 0
}
# The ledger did not answer: the only verdicts --unclaimed may pass.
claim_unavailable() {
  case "$ri_token" in
    timeout|timeout_unreaped) [ "$ri_rc" = - ] ;;
    row_item_ledger_failed|row_item_read_failed) [ "$ri_rc" = 2 ] ;;
    ledger_unset) return 0 ;;
    *) return 1 ;;
  esac
}
unclaimed_token=""
if [ -z "${LEDGER_DB:-}" ]; then
  ri_verdict=fail; ri_rc=-; ri_token=ledger_unset; ri_holder=-
else
  row_item_run claim "$row" --seat "$claim_holder" --ttl 43200
  if [ -z "$item" ] && [ "$ri_verdict" = fail ] && [ "$ri_rc" = 1 ] && [ "$ri_token" = row_item_not_found ]; then
    row_item_run ensure "$row" --title "$row" --source "row:$row"
    if [ "$ri_verdict" = ok ]; then
      printf 'roll_dispatch_item_minted %s\n' "$row" >&2
      row_item_run claim "$row" --seat "$claim_holder" --ttl 43200
    fi
  fi
fi
# The seat's own handed-off row: row-item answers the holding seat's claim on a
# row it holds through an open loop hand-off with the finding
# row_item_loop_held, exit 0, nothing written (another holder's is
# row_item_held). That one verdict is the claim holding.
if [ "$ri_verdict" = fail ] && [ "$ri_rc" = 0 ] && [ "$ri_token" = row_item_loop_held ]; then
  ri_verdict=ok
fi
if [ "$ri_verdict" != ok ]; then
  if [ "$ri_token" = row_item_held ]; then
    printf 'roll_dispatch_row_claimed %s %s\n' "$row" "$ri_holder" >&2
    exit 2
  elif claim_unavailable; then
    if [ "$unclaimed_set" -eq 1 ]; then
      printf 'roll_dispatch_unclaimed %s %s %s\n' "$row" "$ri_token" "$unclaimed_reason" >&2
      unclaimed_token="$ri_token"
    else
      printf 'roll_dispatch_row_unconfirmed %s %s\n' "$row" "$ri_token" >&2
      exit 2
    fi
  else
    printf 'roll_dispatch_row_claim_refused %s %s\n' "$row" "$ri_token" >&2
    exit 2
  fi
fi

# The paths this dispatch may take back if it stops below: the round record
# at the resolved scratch dir (where design_tier.py writes it) and the
# worktree path as it resolves before it exists.
scratch_real="$(python3 -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$scratch")"
wt_planned="$(python3 -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$wt")"
gate_common="$(git -C "$repo_path" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
gate_args=(gate --report-record --row "$row" --row-lines "$row_lines" --scratch "$scratch" --round "$round"
  --root "$wt" --root "${gate_common:-$repo_path}" --root "$scratch/handback/${row}-r${round}")
design_record="$scratch_real/dispatch/${row}.design"

# One dispatch of the row at a time, from before the gate until the brief is
# written or the rollback below has finished: a second dispatch of the row
# could otherwise read the round record this one's gate created and complete
# on it, and this one's rollback would then take that record back. The lock is
# an exclusive flock on fd 9, opened on DIR/dispatch/ID.lock, a file beside the
# base record that no dispatch ever removes. The kernel holds it while this
# process, or any process that inherited fd 9, lives, and frees it at the close
# or the exit, so a killed dispatch leaves no lock for a person to clear and
# release has nothing to compare or remove. A dispatch that finds it held
# refuses at once, never waits, never breaks it, and touches nothing. A lock
# file that is no longer the file fd 9 holds (a person deleted or replaced it)
# removes nothing at all, on the rollback and on the success path; the success
# path then launches no lane and exits 2. This does not close the race against
# that person: once the path holds another file, a second dispatch can take it
# while this one runs. It closes it against every other schedule, since no
# second dispatch can take the lock while this process lives.
# It lies where the base record lies, so a dispatch dir inside the planned
# worktree, the git common dir or the hand-back dir is refused before the lock
# would create anything there, as the base record is refused below.
row_lock="$scratch_real/dispatch/${row}.lock"
if ! python3 -I -c '
import os, sys
scratch, paths, roots = sys.argv[1], sys.argv[2:4], sys.argv[4:]
for path in paths:
    real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
    if os.path.dirname(real) != os.path.join(os.path.realpath(scratch), "dispatch"):
        raise SystemExit(1)
    for root in roots:
        root = os.path.realpath(root)
        if os.path.commonpath([real, root]) == root:
            raise SystemExit(1)
' "$scratch_real" "$scratch_real/dispatch/${row}.base" "$row_lock" \
  "$wt_planned" "${gate_common:-$repo_path}" "$scratch_real/handback/${row}-r${round}"; then
  echo "roll_dispatch_base_record_unconfined: $scratch_real/dispatch/${row}.base is not a dispatch record outside the worktree, git common dir and hand-back dir" >&2
  exit 2
fi
# fd 9 is the row lock. The path is checked before the open: a directory (a
# lock from before the lock became a file) is left for a person to remove,
# and a symlink or anything else that is not a regular file is never opened.
# The open appends, so a refusal never truncates the holder's record.
lock_rc=0
if ! mkdir -p "$scratch_real/dispatch" 2>/dev/null; then
  lock_rc=1
elif [ -L "$row_lock" ]; then
  lock_rc=1
elif [ -d "$row_lock" ]; then
  echo "roll_dispatch_row_busy: $row (the lock $row_lock is a directory, left by a dispatch from before the lock became a file; if no dispatch of $row is running, remove it by hand)" >&2
  exit 2
elif [ -e "$row_lock" ] && [ ! -f "$row_lock" ]; then
  lock_rc=1
else
  { exec 9>>"$row_lock"; } 2>/dev/null || lock_rc=1
fi
# Exit 0: this dispatch holds the flock on fd 9, fd 9 and the path are the
# same regular file, and the holder record is written. Exit 3: the lock is
# held; the refusal line is printed. Anything else: no lock. A held lock's
# record is only read, never written.
if [ "$lock_rc" -eq 0 ]; then
  python3 -I -c '
import fcntl, os, re, socket, stat, sys, time
row, lock, pid = sys.argv[1:4]
host = re.sub(r"\s", "_", socket.gethostname()) or "unknown"
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    data = b""
    try:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                data = os.read(fd, 4096)
        finally:
            os.close(fd)
    except OSError:
        pass
    try:
        record = data.decode("utf-8")
    except UnicodeDecodeError:
        record = ""
    m = re.fullmatch(r"pid=([0-9]+) host=(\S+) started=([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)\n", record)
    who = "holder unknown"
    if m:
        holder_pid, holder_host, started = m.groups()
        who = "pid %s on host %s since %s" % (holder_pid, holder_host, started)
        if holder_host == host:
            try:
                os.kill(int(holder_pid), 0)
            except ProcessLookupError:
                sys.stderr.write(
                    "roll_dispatch_lock_holder_gone: %s %s (%s is not running; something it started still "
                    "holds the lock; it is never broken: find the holder with lsof %s)\n" % (row, lock, who, lock))
                raise SystemExit(3)
            except (OSError, OverflowError, ValueError):
                pass
    sys.stderr.write("roll_dispatch_row_busy: %s (the dispatch of %s at %s holds the lock %s; it is never "
                     "broken: wait for it)\n" % (row, row, who, lock))
    raise SystemExit(3)
except OSError:
    raise SystemExit(1)
try:
    held, at = os.fstat(9), os.lstat(lock)
except OSError:
    raise SystemExit(1)
if not stat.S_ISREG(at.st_mode) or (held.st_dev, held.st_ino) != (at.st_dev, at.st_ino):
    raise SystemExit(1)
record = ("pid=%s host=%s started=%s\n" % (pid, host, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))).encode("utf-8")
try:
    os.ftruncate(9, 0)
    if os.write(9, record) != len(record):
        raise SystemExit(1)
except OSError:
    raise SystemExit(1)
' "$row" "$row_lock" "$$" || lock_rc=$?
fi
if [ "$lock_rc" -ne 0 ]; then
  exec 9>&-
  if [ "$lock_rc" -ne 3 ]; then
    echo "roll_dispatch_row_busy: $row (could not take the lock $row_lock)" >&2
  fi
  exit 2
fi
# lock_held only keeps the release from running twice; it is not ownership.
lock_held=1
# The one check that the file at the lock path is the one this run holds on
# fd 9 (lstat: a regular file, the device and inode of fstat(9)), run in the
# same process as the step it guards. `owned LOCK` is the check alone;
# `drop-record LOCK RECORD MADE` then unlinks RECORD only while it is still the
# file MADE names. Exit 0: done. Exit 4: the lock is not this run's (gone, or
# another file), and nothing was touched. Exit 1: it is, but the step failed.
row_lock_py='
import os, stat, sys
def owned(lock):
    try:
        held, at = os.fstat(9), os.lstat(lock)
    except OSError:
        return False
    return stat.S_ISREG(at.st_mode) and (held.st_dev, held.st_ino) == (at.st_dev, at.st_ino)
verb, lock, rest = sys.argv[1], sys.argv[2], sys.argv[3:]
if verb not in ("owned", "drop-record"):
    raise SystemExit(1)
if not owned(lock):
    raise SystemExit(4)
if verb == "drop-record":
    path, made = rest
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise SystemExit(0)
    except OSError:
        raise SystemExit(1)
    if "%d:%d" % (st.st_dev, st.st_ino) != made:
        raise SystemExit(1)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        raise SystemExit(1)
'
# The release: the owned check, then the close of fd 9, which frees the lock.
# The lock file stays. Returns 1, after one roll_dispatch_lock_lost line, when
# the check fails (or cannot run): the lock was not this run's any more.
release_row_lock() {
  [ "$lock_held" -eq 1 ] || return 0
  lock_held=0
  local owned_rc=0
  python3 -I -c "$row_lock_py" owned "$row_lock" || owned_rc=$?
  exec 9>&-
  if [ "$owned_rc" -ne 0 ]; then
    printf 'roll_dispatch_lock_lost: %s %s\n' "$row" "$row_lock" >&2
    return 1
  fi
  return 0
}

# The worktree lock, --claude-lane only: the file roll-queue.sh locks for a
# detached lane, held here on fd 8. `take LOCK HOLDER` is the non-blocking flock,
# the check that LOCK still names the file on fd 8, and a read of the holder
# record a detached lane leaves, since its gate can outlive its waiter. Exit 0:
# held. Exit 3: the worktree is busy. Exit 4: busy by the holder record. Exit 1:
# no lock. `owned LOCK` is the check alone, exit 0 or 4.
wt_lock_py='
import fcntl, os, re, stat, sys
def owned(lock):
    try:
        held, at = os.fstat(8), os.lstat(lock)
    except OSError:
        return False
    return stat.S_ISREG(at.st_mode) and (held.st_dev, held.st_ino) == (at.st_dev, at.st_ino)
def busy(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return True
        data = os.read(fd, 65537)
    except OSError:
        return True
    finally:
        os.close(fd)
    pid = rb"([1-9][0-9]{0,9})"
    m = re.fullmatch(rb"roll-queue-holder/v1\nwaiter=" + pid + rb"\n(?:gate=-\npgid=-|gate=" + pid + rb"\npgid=" + pid
                     + rb")\nrow=[^\r\n]*\nround=[^\r\n]*\nresult=[^\r\n]*\n", data)
    if m is None or len(data) > 65536:
        return True
    for probe, number in ((os.kill, m[1]), (os.kill, m[2]), (os.killpg, m[3])):
        if number is None:
            continue
        try:
            probe(int(number), 0)
        except ProcessLookupError:
            continue
        except (OSError, OverflowError):
            pass
        return True
    return False
verb, lock = sys.argv[1], sys.argv[2]
if verb == "take":
    try:
        fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit(3)
    except OSError:
        raise SystemExit(1)
    if not owned(lock):
        raise SystemExit(1)
    raise SystemExit(4 if busy(sys.argv[3]) else 0)
raise SystemExit(0 if verb == "owned" and owned(lock) else 4)
'
wt_locked="" wt_lock="" wt_lock_held=0
# Returns 1 after one line when the file at the lock path is not the one on fd 8.
worktree_lock_owned() {
  python3 -I -c "$wt_lock_py" owned "$wt_lock" && return 0
  printf 'roll_dispatch_worktree_lock_lost: %s %s\n' "$wt_locked" "$wt_lock" >&2
  return 1
}

# What --claude-lane's rollback also takes back: the brief and the findings
# record, each while its path still holds the file this call made there
# (device:inode, as record_made below), and the private folder of the render.
brief="" brief_made="" findings_record="" findings_made="" private_dir=""
drop_private() {
  [ -n "$private_dir" ] || return 0
  rm -f "$private_dir/brief.md" 2>/dev/null || :
  rmdir "$private_dir" 2>/dev/null || :
  private_dir=""
}
drop_made() {
  local path="$1" made="$2" rc=0
  [ -n "$made" ] && [ "$lock_held" -eq 1 ] || return 0
  python3 -I -c "$row_lock_py" drop-record "$row_lock" "$path" "$made" || rc=$?
  if [ "$rc" -eq 4 ]; then
    printf 'roll_dispatch_lock_lost: %s %s\n' "$row" "$row_lock" >&2
    lock_held=0
  elif [ "$rc" -ne 0 ]; then
    printf 'warning: roll-dispatch left a file in place (not the one it made, or not removable): %s\n' "$path" >&2
  fi
}

# All or nothing until the brief is written. The round record is this
# dispatch's only when its own gate call reports creating it: the gate prints
# `design record <ROW>: created <dev>:<ino>` on stdout, the identity of the
# file it wrote, and nothing when it wrote none. A record found at the path is
# never taken as this dispatch's: a concurrent dispatch of the row may have
# written it before or while this gate ran. The record is removed on the way
# out only while that path still holds the reported file; every writer creates
# the record exclusively and this is its only remover, so a file at the path
# with another identity is another writer's and stays. A gate report that does
# not read removes nothing. Before it removes anything the rollback checks
# that the file at the lock path is still the one this run holds on fd 9 (same
# device and inode), and the record's removal and the release check it again
# in their own process: a lock file replaced or gone meanwhile means the
# exclusion that makes a removal safe is gone (another dispatch of the row may
# be using the worktree and the record), so nothing at all is removed (record,
# worktree) and one line,
# `roll_dispatch_lock_lost: <ROW> <lock path>`, says so, once per run. A
# worktree is removed only when this dispatch added it, never forced. No
# later round's record is ever removed.
# With --claude-lane the rollback stays in force until the lane starts, needs
# the worktree lock as well as the row lock, and holds both until its last
# removal; `git worktree remove` inherits fd 8, so the lock outlives a killed
# dispatch until git has finished.
record_made=""
record_report_bad=0
worktree_created=0
wt_abs=""
undo_dispatch() {
  local rc=$?
  trap - EXIT
  drop_render
  local owned_rc=0
  python3 -I -c "$row_lock_py" owned "$row_lock" || owned_rc=$?
  if [ "$owned_rc" -ne 0 ]; then
    printf 'roll_dispatch_lock_lost: %s %s\n' "$row" "$row_lock" >&2
    lock_held=0
    exit "$rc"
  fi
  if [ "$wt_lock_held" -eq 1 ] && ! worktree_lock_owned; then
    release_row_lock || :
    exit "$rc"
  fi
  if [ "$worktree_created" -eq 1 ] && [ "$wt_lock_held" -eq 1 ] \
    && [ "$(cd "$wt" 2>/dev/null && pwd -P)" != "$wt_locked" ]; then
    printf 'warning: roll-dispatch left the worktree in place (it is not at the locked path %s): %s\n' "$wt_locked" "$wt" >&2
  elif [ "$worktree_created" -eq 1 ]; then
    git -C "$repo_path" worktree remove "${wt_abs:-$wt_planned}" >/dev/null 2>&1 \
      || printf 'warning: roll-dispatch could not remove the worktree it created: %s\n' "${wt_abs:-$wt_planned}" >&2
  fi
  drop_private
  drop_made "$brief" "$brief_made"
  drop_made "$findings_record" "$findings_made"
  local record_kept=0 record_rc=0
  if [ "$lock_held" -eq 0 ]; then
    :
  elif [ -n "$record_made" ]; then
    python3 -I -c "$row_lock_py" drop-record "$row_lock" "$design_record" "$record_made" \
      || record_rc=$?
    if [ "$record_rc" -eq 4 ]; then
      printf 'roll_dispatch_lock_lost: %s %s\n' "$row" "$row_lock" >&2
      lock_held=0
    elif [ "$record_rc" -ne 0 ]; then
      record_kept=1
    fi
  elif [ "$record_report_bad" -eq 1 ] && { [ -e "$design_record" ] || [ -L "$design_record" ]; }; then
    record_kept=1
  fi
  [ "$record_kept" -eq 0 ] \
    || printf 'warning: roll-dispatch left the design record in place (not the file its gate created, or not removable): %s\n' "$design_record" >&2
  [ "$wt_lock_held" -eq 0 ] || exec 8>&-
  release_row_lock || :
  exit "$rc"
}
trap undo_dispatch EXIT

# --claude-lane: the worktree lock, before the worktree exists. roll-queue.sh
# takes no row lock, so a lock taken after the add could find a queued lane
# already in the new worktree, which the rollback would then remove. A lane
# reads the path as roll-queue.sh does (cd, pwd -P); a worktree that is not
# there yet is locked at the path it is planned for, and checked once made.
if [ -n "$lane_model" ]; then
  wt_locked="$wt_planned"
  [ ! -d "$wt" ] || wt_locked="$(cd "$wt" && pwd -P)" || wt_locked="$wt_planned"
  wt_tag="$(python3 -I -c 'import hashlib, os, sys; print(hashlib.sha256(os.fsencode(sys.argv[1])).hexdigest()[:24])' "$wt_locked")"
  wt_lock="$scratch_real/locks/worktree-$wt_tag.lock"
  wt_holder="$scratch_real/locks/worktree-$wt_tag.holder"
  wt_lock_rc=0
  # Checked before the open: a FIFO would block it and a link would be followed.
  if ! mkdir -p "$scratch_real/locks" 2>/dev/null || [ -L "$wt_lock" ] \
    || { [ -e "$wt_lock" ] && [ ! -f "$wt_lock" ]; }; then
    wt_lock_rc=1
  else
    { exec 8>>"$wt_lock"; } 2>/dev/null || wt_lock_rc=1
  fi
  [ "$wt_lock_rc" -ne 0 ] || python3 -I -c "$wt_lock_py" take "$wt_lock" "$wt_holder" || wt_lock_rc=$?
  if [ "$wt_lock_rc" -ne 0 ]; then
    exec 8>&-
    case "$wt_lock_rc" in
      3|4)
        echo "roll_dispatch_worktree_locked: $wt_locked (lock $wt_lock; find the holder with lsof $wt_lock)" >&2
        [ "$wt_lock_rc" -eq 3 ] || echo "  the lock is free, but the holder record $wt_holder names a process that is not gone, or does not read" >&2
        # Words only: the refusal is made. A FIFO or a link is not opened.
        if [ "$wt_lock_rc" -eq 4 ] && [ ! -L "$wt_holder" ] && [ -f "$wt_holder" ] \
          && grep -q -x 'gate=starting' "$wt_holder"; then
          echo "  its launcher was killed while it started the builder, so nothing says whether one runs, and the record never clears itself" >&2
          echo "  check that no builder is working in $wt_locked, then remove that record by hand: $wt_holder" >&2
        fi ;;
      *) echo "roll_dispatch_worktree_lock_unavailable: $wt_lock" >&2 ;;
    esac
    exit 2
  fi
  wt_lock_held=1
fi

gate_rc=0
gate_out="$(python3 -I "$DESIGN_TIER" "${gate_args[@]}")" || gate_rc=$?
if [ "$gate_rc" -ne 0 ]; then
  [ "$gate_rc" -eq 2 ] || echo "roll_dispatch_design_gate_failed: design_tier.py exited $gate_rc" >&2
  exit 2
fi
if [ -n "$gate_out" ]; then
  # One line, at round 1 only: anything else names no file this dispatch may remove.
  record_report_rest="${gate_out#"design record ${row}: created "}"
  if [ "$round" = 1 ] && [ "$record_report_rest" != "$gate_out" ] \
    && [[ "$record_report_rest" =~ ^[0-9]+:[0-9]+$ ]]; then
    record_made="$record_report_rest"
  else
    record_report_bad=1
  fi
fi

# The config lock (see the usage text): one flock per clone around each step
# that writes the clone's shared .git/config. The Python process that runs git
# holds it, through a descriptor no child inherits, and its exit frees it. If
# this shell is killed, that process and the lock last until git has finished.
# There is no unlocked fallback: anything but the lock refuses.
config_lock_wait=60
config_lock_py='
import fcntl, os, stat, sys, time

def take_config_lock(row, common, seconds):
    lock = os.path.join(common, "roll-dispatch-config.lock") if os.path.isabs(common) else "-"
    try:
        if lock == "-":
            raise OSError("no git common dir")
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
        deadline = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        held, at = os.fstat(fd), os.lstat(lock)
        if (held.st_dev, held.st_ino) != (at.st_dev, at.st_ino):
            raise OSError("replaced")
        return fd
    except OSError:
        print("roll_dispatch_config_busy: %s %s" % (row, lock), file=sys.stderr)
        sys.exit(2)
'

if [ -e "$wt" ]; then
  # An existing path is reused only when it is this clone's worktree on this branch.
  wt_top="$(git -C "$wt" rev-parse --show-toplevel 2>/dev/null || true)"
  if [ -z "$wt_top" ] || [ "$(cd "$wt_top" && pwd -P)" != "$(cd "$wt" && pwd -P)" ]; then
    echo "roll_dispatch_wt_not_toplevel" >&2
    exit 2
  fi
  wt_common="$(git -C "$wt" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  repo_common="$(git -C "$repo_path" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  if [ -z "$wt_common" ] || [ -z "$repo_common" ] \
    || [ "$(cd "$wt_common" && pwd -P)" != "$(cd "$repo_common" && pwd -P)" ]; then
    echo "roll_dispatch_wt_wrong_repo" >&2
    exit 2
  fi
  if [ "$(git -C "$wt" rev-parse --abbrev-ref HEAD 2>/dev/null || true)" != "$branch" ]; then
    echo "roll_dispatch_wt_wrong_branch" >&2
    exit 2
  fi
else
  # The checkout runs the clone's hooks, which may leave a process running past
  # this dispatch; none of them gets the row lock (fd 9).
  # The branch check and the add run under the config lock. Ctrl-C during the
  # check stops the dispatch there. During the add it reaches git too: this
  # process then waits for it, so git can clean up before the lock is freed.
  python3 -I -c "$config_lock_py"'
import signal, subprocess
repo, branch, wt = sys.argv[4:7]
take_config_lock(sys.argv[1], sys.argv[2], int(sys.argv[3]))
git = ["git", "-C", repo]
exists = subprocess.call(git + ["show-ref", "--verify", "--quiet", "refs/heads/" + branch]) == 0
if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
    signal.signal(signal.SIGINT, lambda *_: None)
if exists:
    rc = subprocess.call(git + ["worktree", "add", "-q", wt, branch])
else:
    rc = subprocess.call(git + ["worktree", "add", "-q", "-b", branch, wt, "origin/main"])
sys.exit(rc if rc >= 0 else 128 - rc)
' "$row" "$gate_common" "$config_lock_wait" "$repo_path" "$branch" "$wt" >&2 9>&-
  worktree_created=1
fi
wt_abs="$(cd "$wt" && pwd -P)"
if [ "$wt_lock_held" -eq 1 ] && [ "$wt_abs" != "$wt_locked" ]; then
  echo "roll_dispatch_worktree_path_changed: $wt_locked is now $wt_abs" >&2
  exit 2
fi
repo_abs="$(cd "$repo_path" && pwd -P)"
scratch_abs="$(mkdir -p "$scratch" && cd "$scratch" && pwd -P)"
if [ -n "$omp_model" ]; then
  # The same rule, re-checked on the created path as roll-queue.sh resolves it.
  queue_wt_abs="$(python3 -I -c 'import os, sys; print(os.path.realpath(os.path.join(sys.argv[1], sys.argv[2], "worktree")))' "$scratch_abs" "$row")"
  if [ "$wt_abs" != "$queue_wt_abs" ]; then
    echo "roll_dispatch_omp_wt_not_queue_worktree: --detached needs --wt $scratch_abs/$row/worktree (resolves to $queue_wt_abs; got $wt resolving to $wt_abs)" >&2
    exit 2
  fi
  # Through a symlink the registered root is the target, and row-state.py names
  # such a root by its basename, so the target must carry the row id.
  if [ "$wt_abs" != "$scratch_abs/$row/worktree" ] && [ "$(basename "$wt_abs")" != "$row" ]; then
    echo "roll_dispatch_wt_row_mismatch: --detached queue worktree resolves to $wt_abs, whose name is not the row id $row" >&2
    exit 2
  fi
# The lexical check above runs before a worktree add; this one sees through a
# symlink, since lane_roots.py registers the canonical path and row-state.py
# finds a row by that path's basename.
elif [ "$(basename "$wt_abs")" != "$row" ]; then
  echo "roll_dispatch_wt_row_mismatch" >&2
  exit 2
fi
# Both launch modes, before publishing a brief. Keep account data and command
# diagnostics out of the dispatch log, including on a failed config write.
python3 -I -c "$config_lock_py"'
import json, re, subprocess

def run(*args):
    try:
        result = subprocess.run(args, cwd=sys.argv[1], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=15, encoding="utf-8")
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    return result.stdout.removesuffix("\n") if result.returncode == 0 else None

def refuse(reason):
    print(reason, file=sys.stderr)
    sys.exit(2)

def origin(*flags):
    url = run("git", "remote", "get-url", "--all", *flags, "origin")
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                         r"([a-z0-9][a-z0-9-]*/[a-z0-9_.-]+?)(?:\.git)?/?", (url or "").lower())
    if not match or match[1].split("/")[1] in (".", ".."):
        refuse("roll_dispatch_visibility_unknown")
    return match[1]

# The one blocked push address accepted (see the usage text).
BLOCKED_PUSH = b"no-upload.invalid:blocked"

def push_blocked():
    # Raw bytes: the text mode of run() turns CR LF into LF, so an address that
    # ends in a CR would pass as the blocked one.
    try:
        result = subprocess.run(("git", "remote", "get-url", "--all", "--push", "origin"), cwd=sys.argv[1],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout == BLOCKED_PUSH + b"\n"

slug = origin()
if not push_blocked() and origin("--push") != slug:
    refuse("roll_dispatch_visibility_unknown")
visibility = run("gh", "repo", "view", "github.com/" + slug, "--json", "visibility", "--jq", ".visibility")
if visibility in ("PRIVATE", "INTERNAL"):
    sys.exit(0)
# The four vendor sources fetched without credentials in skills-ci.yml.
if visibility != "PUBLIC" and slug not in {
    "smithadifd/delegation", "smithadifd/harness-core", "smithadifd/job-host", "smithadifd/review-gate",
}:
    refuse("roll_dispatch_visibility_unknown")

try:
    user = json.loads(run("gh", "api", "--hostname", "github.com", "user", "--jq", "{id,login,name}") or "")
    uid, login, name = user["id"], user["login"], user["name"]
except (ValueError, TypeError, KeyError):
    refuse("roll_dispatch_identity_failed")
if (type(uid) is not int or uid <= 0 or not isinstance(login, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", login)
        or not isinstance(name, str) or not name.strip() or not name.isprintable() or re.search(r"[<>]", name)):
    refuse("roll_dispatch_identity_failed")
email = f"{uid}+{login}@users.noreply.github.com"
config_lock = take_config_lock(sys.argv[2], sys.argv[3], int(sys.argv[4]))
if run("git", "config", "--local", "--replace-all", "user.email", email) is None:
    refuse("roll_dispatch_identity_failed")
if run("git", "config", "--local", "--replace-all", "user.name", name) is None:
    refuse("roll_dispatch_identity_failed")
os.close(config_lock)
# Environment, includes and worktree settings can outrank local config.
for kind in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
    if not (run("git", "var", kind) or "").startswith(f"{name} <{email}> "):
        refuse("roll_dispatch_identity_failed")
' "$wt_abs" "$row" "$gate_common" "$config_lock_wait"

# Register once for both launch modes; lane_roots.py adds no row for a path it has.
python3 -I "$ROOTS_HELPER" register --scratch "$scratch_abs" --path "$wt_abs" --branch "$branch" > /dev/null
if [ "$worktree_created" -eq 1 ] && [ -n "${CLEANUP_ITEMS_REGISTRY:-}" ] && [ -n "${CLEANUP_SEAT:-}" ]; then
  if ! python3 -I "$CLEANUP_HELPER" register --registry "$CLEANUP_ITEMS_REGISTRY" \
    --repo "$repo_abs" --path "$wt_abs" --kind worktree --seat "$CLEANUP_SEAT" --row "$row" >/dev/null; then
    printf 'warning: cleanup item not registered: %s\n' "$wt_abs" >&2
  fi
fi

hb_dir="$scratch_abs/handback/${row}-r${round}"
mkdir -p "$hb_dir"
# --unclaimed, honoured above: the record beside the hand-back, written whole
# to a new file and renamed over the name through the folder's descriptor, so
# whatever sits at the name (a symlink, a FIFO, an old record) is replaced and
# never opened. A directory at the name refuses.
if [ -n "$unclaimed_token" ]; then
  if ! python3 -I -c '
import os, secrets, sys
path, holder, token, reason = sys.argv[1:5]
data = ("holder=%s\ntoken=%s\nreason=%s\n" % (holder, token, reason)).encode("utf-8")
folder, name = os.path.split(path)
dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
try:
    temp = ".%s.%s.tmp" % (name, secrets.token_hex(8))
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(temp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        try:
            os.unlink(temp, dir_fd=dfd)
        except OSError:
            pass
        raise
finally:
    os.close(dfd)
' "$hb_dir/unclaimed.txt" "$claim_holder" "$unclaimed_token" "$unclaimed_reason" 2>/dev/null; then
    echo "roll_dispatch_unclaimed_unrecorded: $hb_dir/unclaimed.txt" >&2
    exit 2
  fi
fi
# --item: install the render in the hand-back dir through row_item.py's own
# --out writer, against the LEDGER_DB the render read: the dir is opened and
# refused when it is the ledger's directory, then a new file and a rename over
# any earlier render, both through that dir's descriptor (a symlink at the
# name is replaced, never followed). The dispatch reads it from there.
if [ -n "$item" ]; then
  item_row_lines="$hb_dir/row-lines-r${round}.md"
  if ! python3 -I -c '
import os, sys
sys.path.insert(0, sys.argv[1])
import row_item
src, dst, db = sys.argv[2], sys.argv[3], sys.argv[4]
if not db.strip():
    raise SystemExit(1)
with open(src, "rb") as handle:
    text = handle.read().decode("utf-8")
row_item.write_out(dst, text, db)
' "$SCRIPT_DIR" "$row_lines" "$item_row_lines" "${LEDGER_DB:-}" 2>/dev/null; then
    echo "roll_dispatch_item_row_lines_unwritable: $item_row_lines" >&2
    exit 2
  fi
  row_lines="$item_row_lines"
  drop_render
fi
handback="$hb_dir/handback-${row}.md"
brief="$hb_dir/brief-r${round}.md"
# --claude-lane, under both locks and before the render: a round that was run,
# recorded or briefed is not dispatched again.
lane_result="$scratch_abs/results/${row}-build-r${round}.json"
if [ -n "$lane_model" ]; then
  refuse_lane_result "$lane_result"
  for path in "$scratch_abs/dispatch/${row}-r${round}.head" "$scratch_abs/dispatch/${row}-r${round}.snapshot.json"; do
    if [ -e "$path" ] || [ -L "$path" ]; then
      echo "roll_dispatch_lane_round_recorded: $path" >&2
      exit 2
    fi
  done
  if [ -e "$brief" ] || [ -L "$brief" ]; then
    echo "roll_dispatch_lane_brief_exists: $brief" >&2
    exit 2
  fi
fi

# The gate's base: one record per row, resolved from a ref exactly once, at the
# row's first dispatch and before any lane of the row runs. A lane can write
# the git common dir and move origin/main, so every later dispatch of the row
# reads the base only from the record, as do roll-verify.sh and lane-launch.sh.
base_record="$scratch_abs/dispatch/${row}.base"
git_common="$(git -C "$wt_abs" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
if [ -z "$git_common" ] || ! python3 -I -c '
import os, sys
record, scratch, roots = sys.argv[1], sys.argv[2], sys.argv[3:]
# The directory is resolved, the record itself is not: the reader refuses a
# symlink there, and none is followed to decide where the record is.
real = os.path.join(os.path.realpath(os.path.dirname(record)), os.path.basename(record))
if os.path.dirname(real) != os.path.join(os.path.realpath(scratch), "dispatch"):
    raise SystemExit(1)
for root in roots:
    root = os.path.realpath(root)
    if os.path.commonpath([real, root]) == root:
        raise SystemExit(1)
' "$base_record" "$scratch_abs" "$wt_abs" "$git_common" "$hb_dir"; then
  echo "roll_dispatch_base_record_unconfined: $base_record is not a dispatch record outside the worktree, git common dir and hand-back dir" >&2
  exit 2
fi
if [ -e "$base_record" ] || [ -L "$base_record" ]; then
  base_rc=0
  base_oid=$(python3 -I -c '
import os, re, stat, sys
try:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except OSError:
    raise SystemExit(1)
with os.fdopen(fd, "rb") as handle:
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        raise SystemExit(1)
    data = handle.read(42)
if not re.fullmatch(rb"[0-9a-f]{40}\n", data):
    raise SystemExit(1)
sys.stdout.write(data.decode("ascii").strip())
' "$base_record") || base_rc=$?
  if [ "$base_rc" -ne 0 ]; then
    echo "roll_dispatch_base_record_malformed: $base_record must be a regular file holding one full 40-hex commit id and a newline" >&2
    exit 2
  fi
  if [ "$(git -C "$wt_abs" cat-file -t "$base_oid" 2>/dev/null || true)" != commit ]; then
    echo "roll_dispatch_base_record_not_a_commit: $base_record holds $base_oid, which names no commit in $wt_abs" >&2
    exit 2
  fi
  if ! git -C "$wt_abs" merge-base --is-ancestor "$base_oid" HEAD 2>/dev/null; then
    echo "roll_dispatch_base_record_not_ancestor: $base_record holds $base_oid, which is not an ancestor of HEAD in $wt_abs" >&2
    exit 2
  fi
elif [ "$round" = 1 ]; then
  base_oid="$(git -C "$wt_abs" merge-base HEAD refs/remotes/origin/main 2>/dev/null || true)"
  if ! [[ "$base_oid" =~ ^[0-9a-f]{40}$ ]]; then
    echo "roll_dispatch_base_unresolved: no merge base of HEAD and refs/remotes/origin/main in $wt_abs" >&2
    exit 2
  fi
  # Created exclusively: a record that appeared in the meantime is refused,
  # never replaced.
  if ! mkdir -p "$scratch_abs/dispatch" || ! python3 -I -c '
import os, sys
record, oid = sys.argv[1], sys.argv[2]
tmp = "%s.tmp.%d" % (record, os.getpid())
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
try:
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(oid + "\n")
    os.link(tmp, record)
finally:
    os.unlink(tmp)
' "$base_record" "$base_oid" 2>/dev/null; then
    echo "roll_dispatch_base_record_unwritable: could not create $base_record" >&2
    exit 2
  fi
else
  echo "roll_dispatch_base_record_missing: round $round of $row has no dispatch record $base_record; only round 1 records the base" >&2
  exit 2
fi

# A tracking ref can signal overlap but cannot elect the trusted pin. Compare
# both captured tips to the row base, not to the previous round (which may
# already contain the import). Keep the row lock through this decision.
if [ "$numeric_fix" -eq 1 ] && [ -z "$diff_main" ]; then
  python3 -I -c '
import os, re, subprocess, sys

wt, base = sys.argv[1:]
# Read parents as written, like builder_return_check._run_git. Never fetch
# missing objects from a promisor remote during admission.
absent = os.path.join(os.devnull, "absent")
env = dict(os.environ, GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=absent,
           GIT_SHALLOW_FILE=absent, GIT_TEST_COMMIT_GRAPH="0", GIT_NO_LAZY_FETCH="1")

def git(*args, output=subprocess.PIPE):
    return subprocess.run(
        ["git", "-C", wt, "-c", "core.commitGraph=false", *args],
        env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
        check=True, timeout=5,
    ).stdout

def oid(data):
    if not re.fullmatch(rb"[0-9a-f]{40}\n", data):
        raise ValueError
    return data[:-1].decode("ascii")

def commit(ref):
    tip = oid(git("rev-parse", "--verify", ref))
    if git("cat-file", "-t", tip) != b"commit\n":
        raise ValueError
    return tip

try:
    head = commit("HEAD")
    origin = commit("refs/remotes/origin/main")
    git("merge-base", "--is-ancestor", base, head)
    git("merge-base", "--is-ancestor", base, origin)
    # An ancestry query can finish without walking a broken side history.
    git("rev-list", "--parents", head, origin, "^" + base, output=subprocess.DEVNULL)
    common = oid(git("merge-base", "--all", head, origin))
except (OSError, subprocess.SubprocessError, ValueError):
    sys.exit(2)

if common != base:
    sys.exit(3)
' "$wt_abs" "$base_oid" || {
    if [ "$?" -eq 3 ]; then
      echo "roll_dispatch_diff_main_required: fix round $round incorporates upstream history after the recorded row base; pass --diff-main <full lowercase 40-hex independently observed upstream-main commit already integrated into HEAD>" >&2
    else
      echo "roll_dispatch_main_history_unreadable: cannot establish shared history with origin/main" >&2
    fi
    exit 2
  }
fi

# The renderer checks that its --out is absent and writes it later, over a file
# that appeared meanwhile. So --claude-lane renders to a private name and links
# the result to the brief path, which never replaces anything.
brief_out="$brief"
if [ -n "$lane_model" ]; then
  private_dir="$(mktemp -d "$scratch_abs/dispatch/.${row}-r${round}.brief.XXXXXX")" || {
    echo "roll_dispatch_lane_brief_unpublished: $brief" >&2
    exit 2
  }
  brief_out="$private_dir/brief.md"
fi
brief_args=(--row "$row" --round "$round" --repo "$repo_path" --wt "$wt_abs"
  --branch "$branch" --handback "$handback" --scratch "$scratch_abs"
  --row-lines "$row_lines" --out "$brief_out")
[ "$fix" -eq 0 ] || brief_args+=(--fix)
[ -z "$row_history" ] || brief_args+=(--row-history "$row_history")
[ -z "$round_kind" ] || brief_args+=(--round-kind "$round_kind")
[ -z "$diff_main" ] || brief_args+=(--diff-main "$diff_main")
[ -z "$from_receipts" ] || brief_args+=(--from-receipts "$from_receipts" --pr "$pr" --receipts-round "$receipts_round")
[ -z "$mode" ] || brief_args+=("$mode")
# The harness this dispatch already chose picks the brief's file-edit method:
# --claude renders the claude method, the model flag the other one. With neither (the
# checks above refuse that) no --harness goes, and the renderer refuses.
if [ "$claude" -eq 1 ]; then
  brief_args+=(--harness claude)
elif [ -n "$omp_model" ]; then
  brief_args+=(--harness omp)
fi
python3 "$MK_BRIEF" "${brief_args[@]}" > "$hb_dir/mk-builder-brief.out" 2>&1 || {
  rc=$?
  echo "roll-dispatch: mk-builder-brief failed rc=$rc (see $hb_dir/mk-builder-brief.out)" >&2
  exit "$rc"
}
if [ -n "$lane_model" ]; then
  file_id_py='
import os, stat, sys
st = os.lstat(sys.argv[1])
if not stat.S_ISREG(st.st_mode):
    raise SystemExit(1)
print("%d:%d" % (st.st_dev, st.st_ino))
'
  # The renderer creates the findings record exclusively, so its exit 0 proves
  # the record there now is this call's.
  if [ -n "$from_receipts" ]; then
    findings_record="$scratch_abs/dispatch/${row}-r${round}.findings"
    findings_made="$(python3 -I -c "$file_id_py" "$findings_record" 2>/dev/null)" || findings_made=""
  fi
  link_rc=0
  brief_made="$(python3 -I -c "$file_id_py" "$brief_out" 2>/dev/null)" || link_rc=1
  [ "$link_rc" -ne 0 ] || python3 -I -c '
import os, sys
try:
    os.link(sys.argv[1], sys.argv[2])
except FileExistsError:
    raise SystemExit(3)
except OSError:
    raise SystemExit(1)
' "$brief_out" "$brief" || link_rc=$?
  if [ "$link_rc" -ne 0 ]; then
    brief_made=""
    if [ "$link_rc" -eq 3 ]; then
      echo "roll_dispatch_lane_brief_exists: $brief" >&2
    else
      echo "roll_dispatch_lane_brief_unpublished: $brief" >&2
    fi
    exit 2
  fi
  drop_private
fi
selected_kind=$(python3 -I "$SCRIPT_DIR/lane_result.py" --brief-kind "$brief") || exit 2
if [ -n "$round_kind" ] && [ "$round_kind" != "$selected_kind" ]; then
  echo "roll_dispatch_round_kind_conflict" >&2; exit 2
fi
# The brief is written: the dispatch holds everything it created from here on,
# and the next dispatch of the row may run. fd 9 is closed here, before the
# hardening report and the queue call, so no lane inherits the lock. A lock
# lost meanwhile launches nothing: the brief, the worktree and the records
# stay, and the dispatch exits 2. --claude-lane keeps the lock and the rollback
# until its launch step below.
finish_dispatch() {
  trap - EXIT
  if [ "$wt_lock_held" -eq 1 ] && ! worktree_lock_owned; then
    release_row_lock || :
    exit 2
  fi
  if ! release_row_lock; then
    exit 2
  fi
  # Round 1 only: the round record this dispatch's own gate reported creating.
  if [ -n "$record_made" ]; then
    printf 'design record %s: recorded %s\n' "$row" "$design_record" >&2
  fi
}
[ -n "$lane_model" ] || finish_dispatch

# Hardening in scope: a read-only report, never a reason to stop the dispatch.
hardening="$hb_dir/hardening-in-scope.md"
if python3 -I "$HARDENING_HELPER" scope --row-lines "$row_lines" --repo-path "$repo_path" --out "$hardening" 2>"$hb_dir/hardening-in-scope.err"; then
  if grep -q -E '^(- |unparsed: |unreadable: )' "$hardening"; then
    { printf '\n'; cat "$hardening"; } >> "$brief"
  fi
else
  printf 'warning: hardening in scope not written (see %s)\n' "$hb_dir/hardening-in-scope.err" >&2
fi
[ ! -s "$hb_dir/hardening-in-scope.err" ] || cat "$hb_dir/hardening-in-scope.err" >&2
# Informational appendices have no election authority.
python3 -I "$SCRIPT_DIR/lane_result.py" --brief-kind "$brief" --round-kind "$selected_kind" >/dev/null || exit 2

# --claude-lane, before the round is recorded and while a refusal can still be
# taken back: the launcher's own checks, then the managed-hook check every
# builder launch needs.
lane_args=(--lock-fd 8 "$wt_abs" "$hb_dir" "$brief" "$lane_model" "$lane_result")
if [ -n "$lane_model" ]; then
  "$CLAUDE_LANE" --dry-run "${lane_args[@]}" > /dev/null || {
    echo "roll_dispatch_claude_lane_refused: $row" >&2
    exit 2
  }
  # Only an unattended dispatch asks for the unattended evidence: a public
  # install has none of those files, so any other mode must not need them.
  prereq_args=(--harness claude --project-dir "$wt_abs")
  [ "$mode" != "--unattended" ] || prereq_args+=(--unattended)
  python3 -I "$LANE_PREREQ" "${prereq_args[@]}" >&2 || {
    echo "roll_dispatch_claude_lane_prereq_refused: $row" >&2
    exit 2
  }
fi

# A Claude fix round (numeric round 2 or more) publishes its head record here,
# before the seat starts the builder, as roll-queue.sh and lane-launch.sh do on
# theirs. Here and not in claude-lane.sh: a builder the seat starts with the
# Agent tool never passes through claude-lane.sh. The publisher serializes the
# routes, reuses a complete record for the same inputs and never repairs one.
# It knows only its two callers' prefixes, so its refusal is named again here
# under this script's own; the reason is the publisher's. Round 1 publishes none.
if [ "$claude" -eq 1 ] && [[ "$round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
  round_head_record="$scratch_abs/dispatch/${row}-r${round}.head"
  round_head="$(git -C "$wt_abs" rev-parse HEAD 2>/dev/null || true)"
  publish_rc=0
  publish_err="$(python3 -I "$SCRIPT_DIR/lane_result.py" --publish-round "$round_head_record" \
    --head "$round_head" --scratch "$scratch_abs" --roots "$wt_abs" "$git_common" "$hb_dir" \
    --round-kind "$selected_kind" --diff-main "$diff_main" --prefix roll_queue 2>&1 >/dev/null)" \
    || publish_rc=$?
  if [ "$publish_rc" -ne 0 ]; then
    publish_named='^roll_queue_round_head_([a-z_]+): '
    if [[ "$publish_err" =~ $publish_named ]]; then
      echo "roll_dispatch_round_head_${BASH_REMATCH[1]}: $round_head_record" >&2
    else
      echo "roll_dispatch_round_head_invalid: $round_head_record (the publisher exited $publish_rc without a reason)" >&2
    fi
    exit 2
  fi
fi

# Both locks are still this run's, or nothing starts. The row lock ends here; the
# launcher gets the worktree lock and holds it until the lane has ended.
[ -z "$lane_model" ] || finish_dispatch

printf 'DISPATCH %s r%s wt=%s brief=%s\n' "$row" "$round" "$wt_abs" "$brief"
[ -z "$item" ] || printf 'ROW_SPEC_VERSION=%s\n' "$spec_version"
[ ! -f "$hardening" ] || printf 'HARDENING_IN_SCOPE=%s\n' "$hardening"
if [ -n "$lane_model" ]; then
  exec "$CLAUDE_LANE" "${lane_args[@]}"
fi
if [ "$claude" -eq 1 ]; then
  launch_election=""
  if [ "$selected_kind" = evidence-only ] || [ -n "$round_kind" ] || [ -n "$diff_main" ]; then
    launch_election=" ROUND_KIND=$selected_kind DIFF_MAIN=${diff_main:--}"
  fi
  printf 'AGENT_BRIEF=%s WT=%s HANDBACK=%s%s\n' "$brief" "$wt_abs" "$handback" "$launch_election"
  exit 0
fi

# roll-queue.sh writes its lane-result/v1 envelope at <scratch>/<id>/run-r<N>.json.
result="$scratch_abs/$row/run-r${round}.json"
queue_out="$hb_dir/roll-queue.out"
queue_args=(--scratch "$scratch_abs")
[ -z "$mode" ] || queue_args+=("$mode")
[ -z "$row_history" ] || queue_args+=(--row-history "$row_history")
if [ "$selected_kind" = evidence-only ] || [ -n "$round_kind" ]; then queue_args+=(--round-kind "$selected_kind"); fi
[ -z "$diff_main" ] || queue_args+=(--diff-main "$diff_main")
if [ -z "$size" ] && [ -f "$row_lines" ]; then
  size="$(python3 -I -c '
import re, sys
rank = {"S": 0, "M": 1, "L": 2}
with open(sys.argv[1], encoding="utf-8") as fh:
    for line in fh:
        m = re.match(r"^\s*(?:[-*]\s+)?(?:\*\*)?Size(?:\*\*)?:(?:\*\*)? (S|M|L)(?:[-/–](S|M|L))?(?:\b|$)", line)
        if not m:
            continue
        a, b = m.group(1), m.group(2)
        print(a if b is None or rank[a] >= rank[b] else b)
        break
' "$row_lines")"
fi
[ -z "$size" ] || queue_args+=(--size "$size")
queue_args+=("$row" "$round" "$brief")
queue_rc=0
ROLL_MODEL="$omp_model" ROLL_THINKING="$omp_thinking" "$ROLL_QUEUE" "${queue_args[@]}" \
  > "$queue_out" 2>&1 || queue_rc=$?
# Relay at most three lines, so the whole print stays within six, seven with --item.
relayed=0
while IFS= read -r line; do
  case "$line" in
    QUEUED\ *|LANE_WAIT_COMMAND=*)
      if [ "$relayed" -lt 3 ]; then
        printf '%s\n' "$line"
        relayed=$((relayed + 1))
      fi ;;
  esac
done < "$queue_out"
if [ "$queue_rc" -ne 0 ]; then
  printf 'roll-dispatch: roll-queue rc=%s (output: %s)\n' "$queue_rc" "$queue_out"
  exit "$queue_rc"
fi
printf 'LANE_RESULT_PATH=%s\n' "$result"
exit 0
