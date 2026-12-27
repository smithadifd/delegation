#!/usr/bin/env python3
"""Form, land and close a merge train: one CI run on the predicted final tree of 2 to 6 pull requests.

    train_pr.py form  --receipts DIR --scratch DIR [--member-receipts <PR URL>=<DIR>]...
                      --member-items <PR URL>=<ID[,ID]> ...
                      <PR URL> <sha> [<PR URL> <sha>]...
    train_pr.py land  --receipts DIR --scratch DIR <train id>
    train_pr.py close --receipts DIR --scratch DIR <train id>
    train_pr.py abort --receipts DIR --scratch DIR <train id> --reason <token>
    train_pr.py ready --receipts DIR --scratch DIR <train id>

`scripts/train-pr.sh` is the command; it runs this file with `python3 -I`.
Every refusal is printed by name, as `train-pr: refused: <reason>` on stderr.
DIR is the train's home receipt store; `--scratch` must be its parent
directory, the train scratch, where the train's lock `trains/open.json`,
manifest `trains/<id>/train.json` and `trains.log` live
(`train_scratch_not_store_parent`). The store is checked first, as
`merge-pr.sh` checks it. Every verb takes the home store: it locates the
train and is what every printed `train-pr.sh` line carries.

Member stores
-------------
Every seat keeps its own receipt store, so a member's reviews may live in
another seat's store. `form` takes it per member as `--member-receipts <PR
URL>=<DIR>`, repeatable: the value is split at its first `=`; the URL must be
one of the members' URLs exactly as given (`train_member_receipts_unknown:
<url>`), named at most once (`train_member_receipts_duplicate: <url>`), and DIR
nonempty (a value with no `=` or an empty DIR is a usage error, exit 2). A
member that names none is reviewed in the home store. Before the lock and any
GitHub read, each member store other than the home store is checked as
`merge-pr.sh` checks a store, in member order; a refusal is
`train_member_store_refused: #N <reason>; next: drop #N from the members (it
takes the per-PR path) or fix its store, then run form again`. Stores provide
structural provenance only. Ledger admission is mandatory even for docs.

Member items
------------
A member's row ids reach merge-pr.sh's `--items` only through the train.
`form` takes them per member as `--member-items <PR URL>=<ID[,ID]>`,
repeatable: the value is split at its first `=`, and a value with no `=` is a
usage error (exit 2). The URL must be one of the members' URLs exactly as
given (`train_member_items_unknown: <url>`), named exactly once
(`train_member_items_duplicate`, `train_member_items_missing`). IDs must pass
review-gate's item grammar and toolkit closability exclusions, without
trimming (`train_member_items_invalid: #N <reason>`). These checks run after
store validation and before the lock or any GitHub read. Each admission uses
the same ordered array recorded as `items`; no trailer or body names it.

The manifest records the home store's resolved path as its top-level
`receipts` and each member's store's resolved path as the member's
`receipts` (the home store's when it names none), for every train. The train
head commit carries a `Train-Stores:` trailer beside `Train-Members:`, `#N=<sha256
of the member store's resolved path>:<the member's recorded approval>` per
member in member order, the approval being the `approved_head` the manifest
records for the member, else its reviewed head; and a `Train-Home-Store:
<sha256 of the home store's resolved path>` trailer. The pushed commit, not
the manifest, binds a member to its store and its approval, and the train to
its home store. Every record `form` writes carries the `receipts` keys. A
strict reader refuses one without them (`train_manifest_unreadable`): the
author can rewrite both a copied manifest and the train head's message, so
nothing proves a record older than the stores. `abort` alone may read a
record whose top-level and every member's `receipts` keys are all absent, so
it can release an old train; mixed presence and malformed values still
refuse. `abort` is an availability path and never merges a member.

`land` repeats ledger admission before acting and prints a preparatory
command. Public train execution remains suspended.

form
----
A train is formed only when every check below passes, before anything is
pushed:

1. Shape. 2 to TRAIN_MAX members, each a literal pull request URL and a full
   40-hex sha, all in one repository, no pull request twice
   (`train_member_count`, `pr_url_invalid`, `sha_invalid`,
   `train_repo_mixed`, `train_member_duplicate`).
2. One train at a time. `<scratch>/trains/open.json` is created with
   O_EXCL, mode 0600, before any read; an existing one refuses
   `train_already_open: <id>`. A failed formation removes it (the
   rollback, below).
3. Main. The first member's state read names the default branch; M is that
   branch's tip (`train_base_unreadable`).
4. Each member's live head is the sha given (`train_member_head_moved: #N`).
   Ledger admission checks the ordinary stages through round cap and rechecks
   state and files. It does not run CI, check decisions or merge.
   Any refusal is `train_member_refused: #N <reason>; next:
   drop #N from the members (it takes the per-PR path) or fix it, then run
   form again`. No train exists yet, so the refusal names no `abort`.
   Every member records its normalized approved head. A carry also records
   kind, carried head and evidence digest. The marker grants nothing.
5. Disjointness and size. The members' file lists (renames at both paths)
   are pairwise disjoint (`train_members_overlap: #a #b <path>`), their union
   holds fewer than COMPARE_FILES_CAP paths (`train_files_capped`), no member
   touches a TRAIN_SOLO_PATTERNS path (`train_member_solo_path: #N <path>`),
   and main since each member's merge-base with M touches none of its paths
   (`train_main_touches_member: #N <path>`).
6. The candidate trees, in a bare clone fetched exactly at M and every head:
   E_i is `git merge-tree --write-tree` of the previous candidate and A_i
   (`train_candidate_conflict: #N <line>`; `train_git_too_old` below git
   2.38). `git diff E_{i-1} E_i` names exactly the member's paths
   (`train_member_tree_paths: #N <path>`) and has the verbatim patch-id of
   `merge-base(A_i, M)..A_i` (`train_member_patch_id: #N`).
7. Expected workflows. `review_receipts.expected_workflows` of the train
   head and the members' union names the workflows a pull request with
   those paths runs, read from the workflow files at the train head (the
   reader's own function; there is no second implementation here). An
   unreadable workflow file refuses `train_workflows_unreadable: <reason>`;
   an empty set refuses `train_no_expected_workflows`, because nothing
   could certify the train. The manifest records the set as
   `expected_workflows`, {workflow path: name}.

Then, in this order:

8. The pending record. `trains/<id>/train.json` is written in a directory
   this call makes: the whole manifest except `train_pr` and `train_url`,
   with `state: pending` and `pending_at`, as a new 0600 single-link file
   renamed into place (`train_manifest_unwritable`). It names the branch,
   `train/<id>`, before anything is pushed.
9. The push. The train head (tree E_N, one parent M, the `Train-Members:`,
   `Train-Stores:` and `Train-Home-Store:` trailers) is pushed to `train/<id>` with
   `--force-with-lease=refs/heads/train/<id>:`, so a ref that already
   exists refuses (`train_branch_push_failed`).
10. The pull request. A draft pull request labelled `train` is opened for
   the branch; gh's output must hold exactly one URL of a pull request in
   the repository (`train_pr_create_failed`).
11. The formed record. The record is rewritten whole the same way, with
   `train_pr`, `train_url`, `state: formed` and `formed_at`, when it is
   still the file step 8 wrote (`train_manifest_changed`).

Lock liveness: the non-inheritable descriptor that created `open.json` stays
open through publication or rollback, so its inode cannot be recycled. Before
step 8, the push, the pull request and the formed write, lstat of the path
must match fstat of that descriptor. A missing, replaced or unverifiable
marker refuses `train_lock_lost: <path> no longer names this formation`.
Once lost, the marker is not removed by this formation.

A failed formation is an abort. Before step 8 nothing is on GitHub and
nothing is recorded, so the rollback only removes the lock, when it is
still the one this call created. A missing marker is already released:
the formation refuses `train_lock_lost` with exit 2, not a rollback
failure; a lock that names another file is left in place. From step 8 on,
the record is read again
and, while it is pending, the rollback runs the formation abort (under
`abort`, below) with the refusal's name as the reason, whichever step
failed: a push or a create can succeed on GitHub and still exit nonzero, so
the pull request lookup and `ls-remote` always run. The record ends `state:
aborted` with `abort_reason`, and its directory is kept. A rollback step
that fails stops the rollback: the lock and the pending record stay, the
failure is printed as `train-pr: rollback_failed: <step>: <detail>`, the
exit is 3, and `abort <id>` retries the steps. A crash after step 8
(SIGKILL, power loss) leaves the lock and the pending record; `land`,
`close` and `ready` refuse it by name and `abort <id>` ends it.

Once the push has returned (success or failure), the rollback then reads
the live remote whatever the record's state: one `ls-remote` of
`refs/heads/train/<id>`, after the steps above. If listed, the rollback
deletes it only when the record, read again from disk, names it (`branch`
is exactly `train/<id>`) and reads `aborted`. This cleanup adds no
log line. Otherwise the branch is kept and one line is
printed for the owner, `train-pr: rollback_branch_kept: refs/heads/train/<id>:
<why>; not deleted` (the record names another branch, reads another state,
or cannot be read); that line is not a rollback failure. A failed
`ls-remote`, or a delete that fails while `ls-remote` still lists the
branch, is a rollback failure (`train_branch_delete_failed:
refs/heads/train/<id>: <detail>; <next step>`, exit 3). The next step names
only what can run at that site. The formation abort's delete leaves the
record pending and the lock held, so its next step is the hand-run delete,
then `abort`: `git push <repository> --delete refs/heads/train/<id> then run
abort: <toolkit>/scripts/train-pr.sh abort --receipts <DIR> --scratch
<scratch> <id> --reason <reason>`, where `<repository>` is the one the push
used and `<reason>` the formation's refusal name. This check's own delete runs
only on a record that reads aborted, which no verb deletes again, so its next
step is the same delete line alone, followed by `(the record reads aborted,
so no train-pr.sh verb deletes this branch)`. A failed `ls-remote` is a read
failure, not a refused delete, and its next step names no delete: `check
that <repository> is reachable, then run abort: <command>` after the
formation abort's read, and `check that <repository> is reachable, then read
the branch: git ls-remote <repository> refs/heads/train/<id>` after this
check's read. Two deletes of the same branch
(this rollback and a concurrent abort) are idempotent: a delete that fails
is not a failure when `ls-remote`, read again, no longer lists the branch.
Two aborts of one record (two `abort` calls, or an `abort` and this
rollback) leave exactly one log line, whichever of them deletes the branch:
see "One abort, one log line" below.

On success one line is printed,
`TRAIN formed: train#<T> head=<sha> tree=<tree> members=#a,#b
workflows=<name>,<name>` (the names in workflow path order), then one
`train_related_warning: #a #b <dir>/` line for each two members with files in
the same directory; the warning never refuses.

land, close, abort
------------------
Each reads the train first: `<id>` is a train id as `form` makes them
(`train_id_invalid`); `trains/open.json` must name it (`train_not_open`); the
manifest must be a single-link regular file of the shape `form` writes
(`train_manifest_unreadable`). The manifest is rewritten whole (a new 0600
file renamed over it), and only when the file is still the one read
(`train_manifest_changed`, `train_manifest_unwritable`).

The strict record grammar, as `manifest_problem` reads it: `state` is
exactly one of `pending`, `formed`, `landing`, `halted`, `closed`, `aborted`;
the top-level `receipts` and every member's `receipts` are each present and
a nonempty absolute path. `abort_manifest_problem` accepts exactly that
grammar plus a record where the top-level and every member's `receipts` keys
are all absent; mixed presence and malformed values still refuse;
`pending_at` and `formed_at`, when present, are nonempty strings; `train_pr`
(a positive integer) and `train_url` (exactly
`https://github.com/<repo>/pull/<train_pr>`) are present together, and absent
together only on a record whose formation did not finish: `state: pending`,
or `state: aborted` with `pending_at` and no `formed_at` (a formation abort
that found no pull request). Any other record, or a file that is not a
single-link regular JSON file, refuses `train_manifest_unreadable` and the
lock stays. A member's `update_head` and `landed`, when present, are each
exactly 40 lowercase hex (an object id); any other value, `null` included,
refuses `train_manifest_unreadable`. Each member requires an `approved_head`
object id and a nonempty `items` array passing formation grammar.
`carry_delta`, when present, has exactly `kind` (`none`, `docs` or `tests`),
`carried` (an object id) and `evidence_sha256` (64 lowercase hex);
any other value (`null`, a list, an empty object,
an extra key, another kind or case, a short or upper-case id) or a marker
with no `approved_head` refuses `train_manifest_unreadable` under every
verb, `abort` included. A member's
`update_requested`, when present, is exactly an object with two keys: `tip`,
an object id, and `at`, the UTC second the request was recorded, as `YYYY-MM-DDTHH:MM:SSZ` (a real
date and time, a capital `T` and `Z`, no fraction, no offset). A bare object
id (the earlier form), a missing or extra key, an offset such as `+00:00`, or
any other shape refuses `train_manifest_unreadable`. `land`, `close` and
`ready` refuse a pending record before any GitHub read: `train_pending: <id>
formation did not finish; run <toolkit>/scripts/train-pr.sh abort --receipts
<DIR> --scratch <scratch> <id> --reason formation_interrupted`.

The commands printed for the seat to run (the `train_pending`,
`train_pr_draft`, `land`'s `train_member_refused` and a closed train's
`train_not_open` refusals', and the abort hint after a member leaves)
start with the absolute path of the `train-pr.sh` beside this file,
resolved from this file's own real path (as the `merge-pr.sh` of `land`'s
line is) and never from PATH, and carry the call's own `--receipts`,
`--scratch` and id, so they run as printed. `roll-land.sh --train`, which
takes no `--receipts`, prints `<scratch>/receipts`, where `scripts/review
run` writes the store. `train_complete` and `train_update_pending` name
the next verb (`run close`, `run land again`, `abort`), not a command
line. The usage text and this description keep the bare name.

`land` prepares the next member in manifest order and prints
`<toolkit>/scripts/merge-pr.sh <url> <head> --items <ids> --train <manifest>`.
The command still refuses `train_merge_unsupported`. Its
first word is the absolute path of the `merge-pr.sh` beside this file, resolved from this file's own real path and never from PATH;
`land` checks it is an executable regular file before any GitHub read
(`train_merge_gate_missing: <path>`). The manifest path is absolute too.
`land` writes to GitHub only after the first three checks and
the train pull request read pass:

P1. The train is `formed` or `landing` (`train_halted: <reason>`). A
    record that reads `closed` is a finished train whose lock is still
    held: it refuses `train_not_open: <id> is closed (the train
    finished); its lock is still held: run <toolkit>/scripts/train-pr.sh
    abort --receipts <DIR> --scratch <scratch> <id> --reason release to
    release it` (abort of a finished record only releases the lock).
    `halted` and `aborted` keep `train_halted: <reason>`. The next
    member is the first that has not landed, and no member after it has
    landed (`train_member_order`); none left to land is `train_complete`.
    An open train has no member that left: a leave halts the train.
P2. The base branch's tip is where the train left it: M for the first
    landing, else the last landed member's landed commit, by object id
    (`train_main_moved`, `train_main_unreadable`). When the tip moved, the
    member's state is read once. When GitHub reads it MERGED, merge-pr.sh
    merged it and could not record the landing: a SIGKILL or power loss
    between its merge call and L8 runs no EXIT trap. `land` then calls the
    reader's own `review_receipts.train_unconfirmed` with stage
    `train_landed_interrupted`, and that function writes the record (L8 on
    main's tip: the member's expected tree, one parent, the expected tip).
    On success `land` prints `train-pr: #<N>'s landing was recorded after an
    interrupted merge: ok landed=<sha> tree=<tree>; run land again` on
    stderr, nothing on stdout, and exits 0; when the reader halts the train,
    it refuses `train_halted: <reason>`; any other read is
    `train_main_moved` as before. This reconciles only while main's tip is
    still that squash: after a later foreign merge the tip has another tree
    or parent, the reader halts the train, and the next step is `abort`.
P3. No completed run on a landed member's commit has a failed job, read job
    by job (`train_prefix_run_red: member=<j> run=<id> job=<name>`). A run in
    progress, queued, cancelled or absent does not refuse.
P3a. The train pull request is read before P4, so before any
    `update-branch`: its head branch must be the train's
    (`train_branch_not_ours`), its state `OPEN` (`train_pr_not_open`), and
    `isDraft` exactly `false`. A draft refuses `train_pr_draft: #<T> is
    still a draft; run <toolkit>/scripts/train-pr.sh ready --receipts <DIR>
    --scratch <scratch> <id> first`; a read that fails, is not
    JSON or has no boolean `isDraft` refuses `train_pr_unreadable`. Each of
    these refuses with no `update-branch` call: an update cannot be undone,
    and a member updated for a train that is not ready needs a new
    draft-to-READY cycle on its own path. The read also names the train
    pull request's head commit, for R9 below.
P4. The member is open, ready and on the default branch
    (`train_member_refused: #N <reason>; next: fix #N and run land
    again, or abort the train: <toolkit>/scripts/train-pr.sh abort
    --receipts <DIR> --scratch <scratch> <id> --reason member_refused`;
    the train is open, so `abort` is a way out). When its head is the
    reviewed head A and GitHub's comparison of the tip and A reads
    `behind_by` 0, the
    landing head H is A. When A is behind, `gh pr update-branch` runs at
    most once for that tip within the settle time (`TRAIN_UPDATE_SETTLE`,
    120 seconds): before the call, the member's manifest entry records
    `update_requested: {tip: <tip>, at: <now>}` (a whole-manifest write, so a
    write that fails refuses with no call). While the member's head still
    reads as A, a `land` that finds a request for the same tip made less than
    the settle time ago makes no second call and refuses
    `train_update_pending: #N still reads head A; update-branch was already
    requested at <tip> at <at>; run land again after <at + settle>, or
    abort`. GitHub serving the reviewed head on a stale read seconds after a
    call that reached it is consistency lag, not a missing update; a second
    call would merge onto the first update, and the shape check would then
    halt the train. Once the settle time has passed and the head still reads
    A, the request is taken as one that never reached GitHub (a transient
    failure, a network drop, or a kill between the record and the call):
    `land` makes exactly one new call and records the request again with the
    new time, so a rerun after the settle time is the way out, with no
    manifest editing. After the call, H is the head the next state read
    names. A failed call (nonzero exit) keeps the record, since it may have
    reached GitHub, and refuses `train_update_failed: #N: <detail>; the
    request stays recorded, since it may have reached GitHub; run land again
    after <time>, or abort`; a head that has not moved yet refuses
    `train_update_pending: #N still reads head A; run land again after
    <time>, or abort`. <time> is the new record's `at` plus the settle time.
    A head that is neither A nor just updated is checked the same way. Then,
    in a bare
    clone fetched exactly: an H other than A must have exactly the parents
    (A, tip) (`train_update_shape`), and H's tree must be the member's
    expected tree (`train_member_tree_mismatch`). On either refusal the
    member leaves the train and the train halts, in one manifest write:
    the member records `left: update_shape` or `left: tree_mismatch`, and
    the train `state: halted` with `halt_reason: member_left #N`. Every
    later member's expected tree holds the change of the member that left,
    so none of them could match; no later member is prepared, and every
    later `land` refuses `train_halted: member_left #N`. The next step is
    `abort`, then a new train formed from the members that did not land.
R4. The re-gate, at the head the line prints. The member's recorded
    approval E is the one its `Train-Stores:` token binds (R9); for a
    trailer that binds nothing, the manifest's `approved_head`. With P4's
    member read and before any `update-branch`, the member's recorded store
    is checked, and, when the live head is A, ledger admission runs on A and the
    head it approves must be E. When H is not A (an
    update this call made, a recorded `update_head`, or an update GitHub
    serves that a crash kept from being recorded), after the shape and tree
    checks and before anything else is written, the gate passes on H
    through its stale-head path, and the head it approves
    must be E (`train_member_refused: #N
    approved=<x>, the train recorded <expected>`). A refusal is
    `train_member_refused: #N <reason>; next: fix #N and run land again, or
    abort the train: <command>`. At either point the gate's delta carry must
    equal the member's recorded `carry_delta`: both absent, or the same
    kind, carried head and evidence digest;
    otherwise `train_member_carry_changed: #N recorded=<kind>:<A>:<digest>|absent
    gate=<kind>:<A>:<digest>|absent; next: <as above>`, at A before any
    `update-branch`, and at H before P5, P6 and the line. The marker is never
    proof: a seat can write the manifest, so it only has to agree with the
    live gate. A missing marker when the gate finds a carry refuses with
    `recorded=absent`; the next step is `abort` and a new train.
R9. Before R4's first half: the train pull request's head commit, as
    P3a read it, is fetched by that object id.
    After R4's first half and before any `update-branch`: its
    `Train-Stores:` trailer must name every member once, in member order,
    the member's token being the sha256 of its recorded store's resolved
    path (`train_manifest_store_unbound: #N recorded=<digest>
    trailer=<digest|missing|malformed>`) and, after a colon, the approval
    the manifest records for it (`train_manifest_approval_unbound: #N
    recorded=<sha> trailer=<sha|missing|malformed>`); and its one
    `Train-Home-Store:` trailer must be the sha256 of the manifest's home
    store's resolved path (`train_manifest_home_unbound:
    recorded=<digest> trailer=<digest|missing|malformed>`). A manifest
    edited to point a member at another store or approval, or to another
    home store, or a train head replaced by a commit with no or other
    trailers, refuses here.
P5. When H is not A, every run on H that has not completed is cancelled
    (`gh run cancel`): the update's own runs are not the certificate.
    Runs on any other head are never touched.
P6. The manifest records `update_head` = H when H is not A, and the line is
    printed. When H is A, `update_head` is absent. A member that lands on a
    delta carry first gets one stderr line, `train-pr: #N lands on a delta
    carry: carry_delta=<kind> carried=<A>`; stdout stays the one line.

A manifest with a member that left is readable only in the states a leave
leads to: `halted`, then `aborted` (or `closed`). In any other state it is
unreadable (`train_manifest_unreadable`). After a member leaves, the only
GitHub write for the train is `abort`'s close of the train pull request and
deletion of its branch; a second `abort` of the aborted train refuses
`train_not_open`, as its lock is gone.

`close` requires every member landed (`train_incomplete: #N`; a train a
member left is halted, and `close` refuses it), the
last landed member's landed commit to have that member's expected tree
(`train_final_tree_mismatch`) and to be in the base branch's history
(`train_final_not_on_main`). Then it closes the train pull request with the
landed table as its comment, deletes the train branch, sets `state: closed`
and removes `open.json`, and prints `TRAIN closed: train#<T> landed=#a,#b
tree=<tree>`, followed by ` carried=#N:<kind>[,#M:<kind>]` only when a
member records `carry_delta`. The train pull request body's member table and
the landed table each have a `carry` column: kind, carried head and evidence
digest, or `-`. A train pull request that was merged refuses
`train_pr_merged`.

`abort` requires `open.json` to name `<id>` (`train_not_open` otherwise) and
then acts on what the record reads. Its first read and `abort_record`'s
lock-protected re-read both use the lenient grammar above; `form`'s rollback
re-reads stay strict. The lenient read cannot land a member: `abort` prints no
merge line and writes no merge intent log, and a record it writes keeps the
`receipts` keys it was read with (none are added or invented):

- No record (`trains/<id>` absent, or a directory without `train.json`):
  the lock is removed, no GitHub call is made, nothing is logged, and
  `TRAIN released: <id> (no record)` is printed. This is a crash before the
  pending record: SIGKILL or power loss in the proof phase, a signal that
  lands before `form` installs its handlers, or a second signal during its
  rollback. Nothing on GitHub can be the train's: the record precedes every
  GitHub write.
- A finished record, `aborted` or `closed`: the same, printing `TRAIN
  released: <id> (<state>)`. This is a crash after the finished write and
  before the lock removal, or a finished train whose lock removal failed.
- A pending record: the formation abort, below.
- `formed`, `landing` or `halted`: the train pull request is closed with
  the reason (one merged by hand reads MERGED and is not closed; the log
  line then ends ` train_pr=merged`), the branch is deleted, one line is
  appended to `<scratch>/trains.log`, `state: aborted`, `abort_reason` and
  `aborted_at` are written, and `open.json` is removed. Landed members stay
  landed. A halted train can only be aborted.

The formation abort, for a pending record and for `form`'s rollback, in
this order: the train pull request is closed when the record holds
`train_pr` (or `form` parsed it from gh's output); otherwise one `gh pr list
--repo <repo> --head train/<id> --state open --json
number,url,headRepositoryOwner,headRepository` runs and every pull request
it lists whose head repository is `<repo>` is closed. Its output must be a
JSON list of objects with exactly those keys: `number`, a positive integer;
`url`, exactly `https://github.com/<repo>/pull/<number>`;
`headRepositoryOwner`, an object with a string `login`, or null; and
`headRepository`, an object with a string `name`, or null. Anything else
refuses `train_pr_lookup_failed`. A pull request whose head owner and name
are not `<repo>`'s (compared case-insensitively), or are null, is a fork's
branch of the same name and is not the train's: it is not closed. A single
pull request found is recorded as `train_pr`. Then the branch is deleted
when the record names it and `ls-remote` lists it, the log line is
appended, `state: aborted`, `abort_reason` and `aborted_at` are written,
and the lock is removed.

The removable open marker is not the mutex. Each operation owns the
persistent 0600 `trains/<id>/.lock` from before reading the manifest
through remote calls, rollback and marker release. `form` makes the private
directory and takes this lock before publishing the marker. Contention
refuses immediately (`train_manifest_busy`); retry explicitly after the
active operation ends. Unsafe ownership refuses `train_manifest_lock_unavailable`.
Never remove the sidecar or directory to retry. Abort takes the log lock
second: it appends its log line and writes its record while
holding an exclusive `flock` on `<scratch>/trains.log`, from a re-read of
the record through the record write. The re-read is from disk and uses the same
strict or lenient grammar as the call's first read. When the record is no
longer the file this call read and now reads `aborted`,
another call finished the abort: this call appends nothing, writes nothing,
leaves the lock to that call, and `abort` prints `TRAIN already aborted:
<id>` and exits 0 (`form`'s rollback adds nothing to its own refusal). A
record replaced with any other state refuses `train_manifest_changed`
before the log line. A crash between append and replacement can leave
a line without its record; remote completion after local death is uncertain.

What `abort` prints is exactly `TRAIN released: <id> (<state>|no record)`,
`TRAIN already aborted: <id>`, or `TRAIN aborted: train#<T>
reason=<reason> landed=<#a,#b|none>`; the log line is exactly `train-pr:
train #<T> <id> aborted reason=<reason> landed=<i>/<N>`, followed by
` train_pr=merged` after a hand merge. `<T>` is 0 when no train pull
request is recorded.

Branch deletion. The only remote deletes are in `close`, `abort` and the
formation abort, each of the branch the train's own record names, which
must be `train/<id>` (`train_branch_not_ours`), each only when `ls-remote`
lists it at delete time, and each only as the train closes (every member
landed) or aborts. The formation rollback's check after its push is the
formation abort's: it deletes `train/<id>` only when the record names it
and reads aborted. A `train/` branch no record names is never deleted.

After each irreversible step. Running the same command again skips what is
already done (a closed pull request reads CLOSED, a deleted branch is not
listed) and finishes the rest. A pull request close or branch delete that
fails refuses by name (`train_pr_close_failed`,
`train_branch_delete_failed`) with the record and the lock unchanged. A
branch delete that fails under `close` or `abort` refuses
`train_branch_delete_failed: refs/heads/train/<id>: <detail>; git push
<repository> --delete refs/heads/train/<id> then run <verb> again:
<toolkit>/scripts/train-pr.sh <verb> --receipts <DIR> --scratch <scratch>
<id>` (and `--reason <reason>` for `abort`): the hand-run delete names the
repository and ref the tool used, shell-quoted (the record's repository URL,
never a remote name such as `origin`), and the `train-pr.sh` is the one
beside this file, by absolute path. Run again, the verb finds the branch gone
and the pull request closed and finishes the rest. A failed `ls-remote`
there is a read failure: `train_branch_delete_failed: refs/heads/train/<id>:
<detail>; check that <repository> is reachable, then run <verb> again:
<command>`, with no delete, since the branch's state is unknown. The prefix
up to `<detail>` and the exit code (2) are the same as before. A log
append that fails refuses `train_log_unwritable` before the record is
written. A record write that fails refuses before the lock is removed; a
re-run then appends a second log line. A lock removal that fails
(`train_lock_remove_failed`) leaves the finished record and the lock, which
the next `abort` releases. `close` and `abort` never touch a member pull
request.

ready
-----
`ready` reads the train as `land` does: a pending record refuses
`train_pending`, any other state that is not `formed` or `landing`
`train_halted: <reason>` (a `closed` one `train_not_open`, as under P1).
It then runs
`roll-land.sh --scratch <parent> --repo <repo> --train <id>` and relays its
output and exit code unchanged. roll-land flips the train pull request
ready when it is a draft (no commit is pushed), reading its head before
and after the flip, writes `trains/<id>/ready-baseline.json`, and then
certifies CI on the train head through `roll_land_train` below:

- at every read, the train pull request is open, on the train's branch and
  base, and its head's tree is the manifest's `final_tree`
  (`train_head_tree_mismatch`); a head with that tree passes whatever its
  sha, so a marker commit on the formed head still certifies;
- the workflows that head selects for the union equal the manifest's
  `expected_workflows` (`train_expected_workflows_mismatch`);
- READY is the newest `ready_for_review` event in the train pull request's
  timeline, which must be after its newest `convert_to_draft`
  (`train_ready_event_stale`, a refusal). No `ready_for_review` event
  at all is `train_ready_event_missing`, which is pending, not refused:
  GitHub's timeline can lag the flip by seconds, so it exits 75, with
  `pending: train_ready_event_missing: ...; run ready again` on stderr.
  A run counts
  only when it is on the head and was created after READY's second;
- a cancelled counting run that a later success of the same workflow
  path on the head supersedes (`superseded_cancelled`, under the binding
  of the train's own branch `train/<id>`: both pull_request runs of that
  branch in this repository, the cancelled run its first attempt, the
  success created while it ran), once `head_branch_problem` proves the
  branch is the train pull request's alone, is named on a `roll-land:
  superseded:` line on stderr and not judged. `merge-pr.sh --train`'s
  L5 passes no binding, so the same cancelled run refuses there until it
  is re-run;
- every other counting run that has completed is judged job by job, as
  `merge-pr.sh --train` judges the train run at L5: a workflow with
  required jobs (`_required_jobs_at`) needs each of them present and
  `success`, its admitting step included, and its other jobs `success` or
  `skipped`; any other workflow needs every job `success`. The run's own
  conclusion must also be `success`, as L5 reads it: a run whose jobs pass
  and whose conclusion does not is red as `(run conclusion <conclusion>)`.

The outcome is printed on stdout. `TRAIN-RED: train#<T> run=<id>
jobs=<names>` for each counting run with a failed, skipped-when-required
or missing job (exit 7); otherwise `train_ci_pending: train#<T> head=<sha>
<what is missing>` while an expected workflow has no counting run or a
counting run has not completed (exit 75); otherwise, after the pull request
is read once more (open, not a draft, the same head),
`TRAIN-ASK: <repo> train#<T> head=<sha> tree=<tree> run=<id> (<workflow>)`
for each expected workflow, its newest counting run (exit 0). A refusal is
exit 2. There is no wait: the seat waits for CI and runs `ready` again.

Each run is read as GitHub lists it, at its latest attempt. So `gh run
rerun --failed` on a red train run certifies the train once the latest
attempt is green, and a train pull request that is already ready is
certified without a new flip, against its latest READY event: the tree is
pinned at every read, so which head held READY does not matter. This holds
for the train pull request only; a member pull request keeps roll-land's
rule that only the run that flips it ready certifies, so a rerun never
certifies a member. roll-land never writes the manifest; it is written by
train-pr.sh and merge-pr.sh only.

Exit 0 done; 2 refused; 3 (form only) refused and a rollback step failed
(each named on a `train-pr: rollback_failed:` line). `ready` exits with
roll-land's code: 0 certified, 2 refused, 7 red, 75 pending (CI not
finished, or `train_ready_event_missing`).
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import datetime
from dataclasses import asdict
import fcntl
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from review_receipts import (  # noqa: E402
    COMPARE_FILES_CAP,
    COMPARE_FILES_JQ,
    OID,
    PR_STATE_QUERY,
    Refusal,
    SUPERSEDED_NOTE,
    TRAIN_HALTED,
    UNPROVED_NOTE,
    _admission_step_gate,
    _fetch_exact,
    _name_set,
    _patch_id,
    _proof_git_environment,
    _required_jobs_at,
    _time,
    check_gated_store,
    compare_file_paths,
    expected_workflows,
    files_digest,
    head_branch_problem,
    is_count,
    pattern_match,
    pr_state,
    refuse,
    state_gate,
    superseded_cancelled,
    train_approval_bound,
    train_bound_approval,
    train_home_bound,
    train_locks,
    train_store_bound,
    train_store_digest,
    train_store_recorded,
    train_unconfirmed,
)

TRAIN_MAX = 6
# Seconds a recorded update-branch request blocks a second call for the same
# tip while GitHub still serves the reviewed head (P4). After it, the request
# is taken as one that never reached GitHub, and land calls once more.
TRAIN_UPDATE_SETTLE = 120
# `update_requested.at`: a UTC second, exactly as _now() writes it.
REQUEST_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
# A member touching one of these rides alone: these files are the merge path
# and the definition of the certificate a train relies on, so the first merge
# after a change to one exercises it alone and a revert is one commit.
# The certificate is CI, so every path that defines how it succeeds is here:
# `.github/**` holds the workflows, any local action or script they use and
# the skills suite inventory; `scripts/ci/**` holds the suite runner every
# CI step runs through (run-suite.sh), the suite inventory, its parser
# (check-suite-inventory.py) and the parser's import (suite_exemptions.py),
# which expected_workflows and the required jobs are read through.
# Matched as GUARD_PATTERNS are (pattern_match, casefolded).
TRAIN_SOLO_PATTERNS = (
    "scripts/merge-pr.sh",
    "scripts/merge_pr_decisions.py",
    "scripts/review_receipts.py",
    "scripts/receipt-lane-folders.txt",
    "guard-paths.json",
    "guard-paths.d/**",
    "scripts/base_in_head.py",
    "scripts/train-pr.sh",
    "scripts/train_pr.py",
    "scripts/train_lock.py",
    "scripts/roll-land.sh",
    ".github/**",
    "scripts/ci/**",
)
# `git merge-tree --write-tree` first shipped in git 2.38.
MERGE_TREE_MIN = (2, 38)
PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)")
SHA = re.compile(r"[0-9a-f]{40}")
TRAIN_LABEL = "train"
NEVER_MERGED = "This pull request is never merged. It carries one CI run for its members."
# The train head's author and committer: the commit is the tool's, not a person's.
IDENTITY = {
    "GIT_AUTHOR_NAME": "train-pr",
    "GIT_AUTHOR_EMAIL": "train-pr@users.noreply.github.com",
    "GIT_COMMITTER_NAME": "train-pr",
    "GIT_COMMITTER_EMAIL": "train-pr@users.noreply.github.com",
}
# A train id as `form` makes it: UTC stamp, then 6 hex.
TRAIN_ID = train_locks().TRAIN_ID
REPO_SLUG = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
BRANCH_NAME = re.compile(r"[A-Za-z0-9._/-]+")
ABORT_REASON = re.compile(r"[a-z][a-z0-9_]{0,63}")
# The kinds of delta carry the receipt gate names (its `carry_delta` outcome).
CARRY_KINDS = ("none", "docs", "tests")
# A member's refusal, as every admission and P4 check prints it.
MEMBER_REFUSED = re.compile(r"train_member_refused: #([1-9][0-9]*) ")
OPEN_STATES = ("formed", "landing")
# The states a train reaches after `halted`: a member that left stays listed.
FINISHED_STATES = ("aborted", "closed")
# A formation that has written its record and not yet its pull request.
PENDING = "pending"
# Every state a train record can hold.
RECORD_STATES = (PENDING,) + OPEN_STATES + ("halted",) + FINISHED_STATES
WORKFLOW_PREFIX = ".github/workflows/"
# roll-land.sh --train's exit codes for a red train run and for CI still pending.
READY_RED = 7
READY_PENDING = 75
# A completed run or job with one of these conclusions is an observed failure.
# `cancelled` is not one: `land` cancels the update's own runs.
RED_CONCLUSIONS = ("failure", "timed_out", "startup_failure", "action_required")
TRAINS_LOG = "trains.log"
TRAIN_PR_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
    "{pullRequest(number:$number){state headRefName headRefOid}}}"
)
# `land` reads whether the train pull request is still a draft before any update-branch.
TRAIN_PR_DRAFT_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
    "{pullRequest(number:$number){state isDraft headRefName headRefOid}}}"
)
# The receipt gate `land`'s printed line runs, beside this file.
MERGE_GATE = "merge-pr.sh"
TRAIN_COMMAND = "train-pr.sh"
# `form`'s repeatable flags: a member's own receipt store, `<PR URL>=<DIR>`,
# and a member's row ids for merge-pr.sh's --items, `<PR URL>=<ID[,ID]>`.
MEMBER_RECEIPTS = "--member-receipts"
MEMBER_ITEMS = "--member-items"
# roll-land.sh checks ordinary merge lines against merge-pr.sh's --items
# grammar. Train members use the narrower ledger grammar in parse_items.
ITEMS_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")
ITEMS_ROUND_END_RE = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ITEMS_ROUND_FIX_RE = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)
USAGE = (
    "usage: train-pr.sh form --receipts DIR --scratch DIR [--member-receipts <PR URL>=<DIR>]... "
    "--member-items <PR URL>=<ID[,ID]> ... <PR URL> <sha> [<PR URL> <sha>]...\n"
    "       train-pr.sh land --receipts DIR --scratch DIR <train id>\n"
    "       train-pr.sh close --receipts DIR --scratch DIR <train id>\n"
    "       train-pr.sh abort --receipts DIR --scratch DIR <train id> --reason <token>\n"
    "       train-pr.sh ready --receipts DIR --scratch DIR <train id>"
)


class Interrupted(Exception):
    """A signal arrived during formation; whatever was made is undone."""


def _interrupt(signum, _frame):
    raise Interrupted("signal %d" % signum)


def _managed(argv, guard, **options):
    """Keep a mutator's ownership even if this process dies; reap before rollback."""
    with subprocess.Popen(argv, pass_fds=guard.inherit(), **options) as child:
        try:
            out, err = child.communicate()
        except BaseException:
            child.kill()
            child.wait()
            raise
        return subprocess.CompletedProcess(argv, child.returncode, out, err)


def _run(argv: list, *, data: bytes | None = None, env: dict | None = None, guard=None) -> subprocess.CompletedProcess:
    try:
        if guard is not None:
            return _managed(argv, guard, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        return subprocess.run(argv, input=data, capture_output=True, check=False, env=env)
    except OSError as exc:
        refuse("train_proof_failed: %s could not start: %s" % (argv[0], exc))


def _detail(result: subprocess.CompletedProcess) -> str:
    """The last line of a failed command's stderr."""
    lines = result.stderr.decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else "no error text"


def _git(git_dir: str, *args: str, data: bytes | None = None, identity: bool = False,
         credentials: bool = False, allowed=(0,), guard=None) -> subprocess.CompletedProcess:
    """One git command in the proof clone, with only the configuration the proof sets."""
    env = _proof_git_environment(github_credentials=credentials)
    if identity:
        env.update(IDENTITY)
    argv = ["git", "-c", "core.hooksPath=/dev/null", "--git-dir", git_dir, *args]
    result = _run(argv, data=data, env=env, guard=guard)
    if result.returncode not in allowed:
        refuse("train_proof_failed: git %s exited %d: %s" % (args[0], result.returncode, _detail(result)))
    return result


def _git_oid(git_dir: str, *args: str, identity: bool = False) -> str:
    value = _git(git_dir, *args, identity=identity).stdout.decode("ascii", "replace").strip()
    if OID.fullmatch(value) is None:
        refuse("train_proof_failed: git %s returned %r, not an object id" % (args[0], value))
    return value


def _gh(*args: str, guard=None) -> subprocess.CompletedProcess:
    return _run(["gh", *args], guard=guard)


def _reread(prefix: str, fn, *args):
    """A review_receipts helper, its refusal behind the train's `prefix`."""
    try:
        return fn(*args)
    except Refusal as refusal:
        refuse("%s%s" % (prefix, refusal))


def member_next_step(refusal: Refusal, next_step) -> None:
    """Raise `refusal` again; a `train_member_refused: #N <reason>` gains `; next: <step>`.

    `next_step(N)` is the step: at `form` no train exists, so it is to drop
    or fix the member and form again; at `land` the train is open, so it
    names `abort` as the way out. Any other refusal is raised unchanged.
    """
    text = str(refusal)
    match = MEMBER_REFUSED.match(text)
    if match is None:
        raise refusal
    refuse("%s; next: %s" % (text, next_step(int(match.group(1)))))


def form_again(number: int) -> str:
    """A member refused at `form`: no train was formed, so there is nothing to end."""
    return "drop #%d from the members (it takes the per-PR path) or fix it, then run form again" % number


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock() -> datetime.datetime:
    """The current UTC time, to the second: the time P4's settle check reads."""
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def _stamp(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime(STAMP)


def requested_at(request) -> datetime.datetime | None:
    """The time of a well-formed `update_requested` record, or None for any other value.

    The record is exactly `{"tip": <object id>, "at": "YYYY-MM-DDTHH:MM:SSZ"}`,
    a real UTC date and time.
    """
    if not isinstance(request, dict) or set(request) != {"tip", "at"}:
        return None
    tip, at = request["tip"], request["at"]
    if not isinstance(tip, str) or OID.fullmatch(tip) is None:
        return None
    if not isinstance(at, str) or REQUEST_AT.fullmatch(at) is None:
        return None
    try:
        return datetime.datetime.strptime(at, STAMP).replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def parse_arguments(argv: list, flags: tuple = ("--receipts", "--scratch"), repeatable: tuple = ()) -> tuple | None:
    """The flags' values (each given once, nonempty) and the positional words, or None.

    A `repeatable` flag may be given any number of times; its value is the
    list of what was given, in order.
    """
    values = {flag: [] for flag in repeatable}
    positional = []
    index = 0
    while index < len(argv):
        word = argv[index]
        if word in repeatable:
            if index + 1 >= len(argv):
                return None
            values[word].append(argv[index + 1])
            index += 2
            continue
        if word in flags:
            if index + 1 >= len(argv) or word in values:
                return None
            values[word] = argv[index + 1]
            index += 2
            continue
        if word.startswith("-"):
            return None
        positional.append(word)
        index += 1
    if any(not values.get(flag) for flag in flags):
        return None
    return values, positional


def gated_scratch(receipts: str, scratch: str) -> tuple:
    """The checked receipt store and its parent, which `--scratch` must be."""
    try:
        store = check_gated_store(receipts)
    except Refusal as refusal:
        refuse(str(refusal))
    except OSError as exc:
        refuse("receipt_reader_failed: %s: %s" % (type(exc).__name__, exc))
    parent = os.path.dirname(store)
    try:
        scratch_real = os.path.realpath(scratch, strict=True)
    except OSError:
        scratch_real = None
    if scratch_real != parent:
        refuse("train_scratch_not_store_parent: --scratch %s is not %s, the receipt store's parent"
               % (scratch, parent))
    return store, parent


def member_receipts(given: list) -> list | None:
    """`--member-receipts` values as (url, dir), split at the first `=`; None when one has no `=` or no dir."""
    named = []
    for value in given:
        url, separator, directory = value.partition("=")
        if not separator or not directory:
            return None
        named.append((url, directory))
    return named


def member_items(given: list) -> list | None:
    """`--member-items` values as (url, value), split at the first `=`; None when one has no `=`.

    An empty value is a member item refusal, not a usage error.
    """
    named = []
    for value in given:
        url, separator, items = value.partition("=")
        if not separator:
            return None
        named.append((url, items))
    return named


def items_problem(value: str) -> str | None:
    """merge-pr.sh's --items refusal reason for `value`, or None when it accepts it.

    The loop of merge-pr.sh's ITEMS_GRAMMAR_PY: split on `,`, each element
    in order, nothing trimmed, the first failure wins. Pure: no I/O.
    """
    seen = set()
    for position, element in enumerate(value.split(","), 1):
        if element == "":
            return "items_element_empty: %d" % position
        if (not ITEMS_LABEL_RE.fullmatch(element) or element[:3].lower() == "rm-"
                or ITEMS_ROUND_END_RE.search(element) or ITEMS_ROUND_FIX_RE.search(element)):
            return "items_id_invalid: " + element
        if element in seen:
            return "items_id_duplicate: " + element
        seen.add(element)
    return None


def parse_items(value: str) -> tuple:
    # Keep the standalone path classifier independent of ledger construction.
    import merge_pr_context as context
    try:
        return context.closable_items(context.RG.grammar.parse_items(value))
    except context.RG.refusal.Refusal as exc:
        raise ValueError(exc.line()) from exc


def store_next(number: int) -> str:
    """A member store refused at `form`: no train was formed, so there is nothing to end."""
    return "drop #%d from the members (it takes the per-PR path) or fix its store, then run form again" % number


def member_stores(members: list, named: list, home: str) -> list:
    """Each member's checked store, in member order: its `--member-receipts` DIR, else the home store.

    Every URL named must be a member's, exactly as given, and named once.
    Each distinct DIR is checked as merge-pr.sh checks a store, in member
    order, before the lock and any GitHub read.
    """
    urls = [member[0] for member in members]
    chosen = {}
    for url, directory in named:
        if url not in urls:
            refuse("train_member_receipts_unknown: %s" % url)
        if url in chosen:
            refuse("train_member_receipts_duplicate: %s" % url)
        chosen[url] = directory
    checked = {}
    stores = []
    for url, _, _, number, _ in members:
        directory = chosen.get(url)
        if directory is None:
            stores.append(home)
            continue
        if directory not in checked:
            try:
                checked[directory] = check_gated_store(directory)
            except Refusal as refusal:
                refuse("train_member_store_refused: #%d %s; next: %s" % (number, refusal, store_next(number)))
            except OSError as exc:
                refuse("train_member_store_refused: #%d receipt_reader_failed: %s: %s; next: %s"
                       % (number, type(exc).__name__, exc, store_next(number)))
        stores.append(checked[directory])
    return stores


def member_item_values(members: list, named: list) -> list:
    """One ordered ID tuple per member, after store checks and before locking."""
    urls = [member[0] for member in members]
    chosen = {}
    for url, value in named:
        if url not in urls:
            refuse("train_member_items_unknown: %s" % url)
        if url in chosen:
            refuse("train_member_items_duplicate: %s" % url)
        chosen[url] = value
    values = []
    for url, _, _, number, _ in members:
        if url not in chosen:
            refuse("train_member_items_missing: %s" % url)
        try:
            values.append(parse_items(chosen[url]))
        except ValueError as exc:
            refuse("train_member_items_invalid: #%d %s" % (number, exc))
    return values


def member_shape(pairs: list) -> list:
    """The members as (url, owner, repo, number, sha), or the shape refusal (F1)."""
    if not 2 <= len(pairs) <= TRAIN_MAX:
        refuse("train_member_count: %d member(s), a train holds 2 to %d" % (len(pairs), TRAIN_MAX))
    members = []
    for url, sha in pairs:
        match = PR_URL.fullmatch(url)
        if match is None:
            refuse("pr_url_invalid: %s" % url)
        if SHA.fullmatch(sha) is None:
            refuse("sha_invalid: %s (pass the full 40-hex commit)" % sha)
        members.append((url, match.group(1), match.group(2), int(match.group(3)), sha))
    slugs = []
    for _, owner, name, _, _ in members:
        slug = "%s/%s" % (owner, name)
        if slug.casefold() not in [seen.casefold() for seen in slugs]:
            slugs.append(slug)
    if len(slugs) != 1:
        refuse("train_repo_mixed: %s" % " ".join(slugs))
    seen = set()
    for _, _, _, number, _ in members:
        if number in seen:
            refuse("train_member_duplicate: #%d" % number)
        seen.add(number)
    return members


def lock_path(trains: str) -> str:
    return os.path.join(trains, "open.json")


def trains_directory(scratch: str) -> str:
    trains = os.path.join(scratch, "trains")
    try:
        os.mkdir(trains, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        refuse("train_lock_unavailable: %s: %s" % (trains, exc))
    status = os.lstat(trains)
    if not stat.S_ISDIR(status.st_mode):
        refuse("train_lock_unavailable: %s is not a directory" % trains)
    return trains


def open_train_id(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            doc = json.loads(handle.read(65536).decode("utf-8"))
        value = doc.get("id") if isinstance(doc, dict) else None
        return value if isinstance(value, str) and value else "<unreadable>"
    except (OSError, ValueError):
        return "<unreadable>"


@contextmanager
def write_exclusive(path: str, data: bytes, *, dir_fd=None):
    """Create a 0600 single-link file and pin it for the caller's scope."""
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=dir_fd)
    try:
        os.fchmod(handle, 0o600)
        done = 0
        while done < len(data):
            written = os.write(handle, data[done:])
            if written <= 0:
                raise OSError("short write")
            done += written
        os.fsync(handle)
        status = os.fstat(handle)
        if status.st_nlink != 1 or not stat.S_ISREG(status.st_mode):
            raise OSError("%s is not a single-link regular file" % path)
        yield handle, status
    finally:
        os.close(handle)


def remove_if_ours(path: str, identity: tuple) -> None:
    """Remove `path` when it is still the file `identity` names.

    A path that is already gone is already released (another session's
    `abort` released it), not a failure. A path naming another file is left
    in place: it is not this call's to remove.
    """
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return
    if (status.st_dev, status.st_ino) == identity:
        try:
            os.unlink(path)
        except FileNotFoundError:
            return


def read_state(owner: str, name: str, number: int) -> bytes:
    result = _gh("api", "graphql", "-f", "query=%s" % PR_STATE_QUERY, "-f", "owner=%s" % owner,
                 "-f", "name=%s" % name, "-F", "number=%d" % number)
    if result.returncode != 0:
        refuse("train_member_refused: #%d pr_view_failed: %s" % (number, _detail(result)))
    return result.stdout


def read_main(owner: str, name: str, default: str, reason: str = "train_base_unreadable") -> str:
    result = _gh("api", "repos/%s/%s/git/ref/heads/%s" % (owner, name, default))
    if result.returncode != 0:
        refuse("%s: %s: %s" % (reason, default, _detail(result)))
    try:
        doc = json.loads(result.stdout.decode("utf-8"))
        target = doc["object"]
        oid, kind = target["sha"], target["type"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        refuse("%s: %s: the ref read is not a ref object" % (reason, default))
    if kind != "commit" or not isinstance(oid, str) or OID.fullmatch(oid) is None:
        refuse("%s: %s: ref names %r %r" % (reason, default, kind, oid))
    return oid


def member_paths(data: bytes, changed_files) -> list:
    """A member's paths as the receipt gate reads them: renames at both paths."""
    return compare_file_paths(data, changed_files)


def admit_member(url: str, number: int, sha: str, state_bytes: bytes, items) -> dict:
    """Fresh ledger authority, bound to the member and the comparison used for tree proof."""
    import merge_pr_context as context
    state = _reread("train_member_refused: #%d " % number, pr_state, state_bytes)
    if state["headRefOid"] != sha:
        refuse("train_member_head_moved: #%d pr=%s given=%s" % (number, state["headRefOid"], sha))
    try:
        admission, decision = context.admit(url, sha, items)
    except context.RG.refusal.Refusal as exc:
        refuse("train_member_refused: #%d %s" % (number, exc.line()))
    except Exception as exc:
        refuse("train_member_refused: #%d %s" % (number, " ".join(str(exc).splitlines()) or type(exc).__name__))
    if admission.base != state["default"]:
        refuse("train_member_refused: #%d pr_base_moved_before_merge" % number)
    slug = context.RG.grammar.parse_pr_url(url).slug
    endpoint = "repos/%s/compare/%s...%s" % (slug, state["baseRefOid"], sha)
    listed = _gh("api", "--jq", COMPARE_FILES_JQ, endpoint)
    if listed.returncode != 0:
        refuse("train_member_refused: #%d pr_files_unresolved: compare_unreadable: gh api %s failed"
               % (number, endpoint))
    paths = _reread("train_member_refused: #%d " % number, member_paths, listed.stdout, state["changedFiles"])
    digest = admission.files_sha256
    if files_digest(paths) != digest:
        refuse("train_member_refused: #%d evaluator_failed: files digest %s, the gate read %s"
               % (number, files_digest(paths), digest))
    carry = asdict(decision.carry) if decision.carry is not None else None
    if carry is not None and not valid_carry(carry):
        refuse("train_member_refused: #%d evaluator_failed: carry_delta %r" % (number, carry))
    if not isinstance(decision.approved_head, str) or not OID.fullmatch(decision.approved_head):
        refuse("train_member_refused: #%d evaluator_failed: approved_head" % number)
    return {"state": state, "paths": paths, "files_sha256": digest,
            "approved": decision.approved_head, "carry_delta": carry}


def valid_carry(value) -> bool:
    return (
        isinstance(value, dict) and set(value) == {"kind", "carried", "evidence_sha256"}
        and isinstance(value["kind"], str) and value["kind"] in CARRY_KINDS
        and isinstance(value["carried"], str) and OID.fullmatch(value["carried"]) is not None
        and isinstance(value["evidence_sha256"], str)
        and re.fullmatch("[0-9a-f]{64}", value["evidence_sha256"]) is not None
    )


def carry_text(carry) -> str:
    """A recorded or gate carry as `train_member_carry_changed` names it."""
    return "absent" if carry is None else "{kind}:{carried}:{evidence_sha256}".format(**carry)


def carry_cell(member: dict) -> str:
    """The `carry` column of the train pull request's tables."""
    carry = member.get("carry_delta")
    return "-" if carry is None else "{kind} from `{carried}` evidence `{evidence_sha256}`".format(**carry)


def overlap_problem(admitted: list) -> None:
    for i, (number_a, entry_a) in enumerate(admitted):
        for number_b, entry_b in admitted[i + 1:]:
            shared = sorted(set(entry_a["paths"]) & set(entry_b["paths"]))
            if shared:
                refuse("train_members_overlap: #%d #%d %s" % (number_a, number_b, shared[0]))


def union_paths(admitted: list) -> list:
    union = set()
    for _, entry in admitted:
        union.update(entry["paths"])
    if len(union) >= COMPARE_FILES_CAP:
        refuse("train_files_capped: the members change %d paths together, the cap is fewer than %d"
               % (len(union), COMPARE_FILES_CAP))
    return sorted(union)


def solo_problem(admitted: list) -> None:
    for number, entry in admitted:
        for path in entry["paths"]:
            folded = path.casefold()
            if any(pattern_match(pattern.casefold(), folded) for pattern in TRAIN_SOLO_PATTERNS):
                refuse("train_member_solo_path: #%d %s" % (number, path))


def related_warnings(admitted: list) -> list:
    """Two members with files in one directory below the root: a decision aid only."""
    lines = []
    for i, (number_a, entry_a) in enumerate(admitted):
        directories_a = {os.path.dirname(path) for path in entry_a["paths"]} - {""}
        for number_b, entry_b in admitted[i + 1:]:
            directories_b = {os.path.dirname(path) for path in entry_b["paths"]} - {""}
            for directory in sorted(directories_a & directories_b):
                lines.append("train_related_warning: #%d #%d %s/" % (number_a, number_b, directory))
    return lines


def git_version_problem(git_dir: str) -> None:
    text = _git(git_dir, "version").stdout.decode("ascii", "replace")
    match = re.search(r"git version ([0-9]+)\.([0-9]+)", text)
    if match is None:
        refuse("train_git_too_old: cannot read %r" % text.strip())
    if (int(match.group(1)), int(match.group(2))) < MERGE_TREE_MIN:
        refuse("train_git_too_old: %s.%s, merge-tree --write-tree needs 2.38"
               % (match.group(1), match.group(2)))


def merge_tree(git_dir: str, number: int, ours: str, theirs: str) -> str:
    result = _git(git_dir, "merge-tree", "--write-tree", ours, theirs, allowed=(0, 1, 129))
    lines = result.stdout.decode("utf-8", "replace").splitlines()
    if result.returncode == 129:
        refuse("train_git_too_old: git merge-tree --write-tree is not supported: %s" % _detail(result))
    if result.returncode == 1:
        conflict = next((line for line in lines if line.startswith("CONFLICT")), None)
        if conflict is None:
            conflict = lines[1] if len(lines) > 1 else "conflict"
        refuse("train_candidate_conflict: #%d %s" % (number, conflict))
    if not lines or OID.fullmatch(lines[0]) is None:
        refuse("train_proof_failed: git merge-tree returned no tree for #%d" % number)
    return lines[0]


def candidate_trees(git_dir: str, main: str, heads: list, admitted: list) -> list:
    """E_1..E_N with each member's two proofs (F7); each entry is (tree, patch_id)."""
    trees = []
    previous_commit = main
    previous_tree = _git_oid(git_dir, "rev-parse", "%s^{tree}" % main)
    for (number, entry), head in zip(admitted, heads):
        tree = merge_tree(git_dir, number, previous_commit, head)
        changed = _reread("train_proof_failed: ", _name_set, "train", git_dir, previous_tree, tree)
        expected = set(entry["paths"])
        if changed != expected:
            refuse("train_member_tree_paths: #%d %s" % (number, sorted(changed ^ expected)[0]))
        base = _git_oid(git_dir, "merge-base", head, main)
        reviewed = _reread("train_proof_failed: ", _patch_id, git_dir, base, head)
        landed = _reread("train_proof_failed: ", _patch_id, git_dir, previous_tree, tree)
        if reviewed != landed:
            refuse("train_member_patch_id: #%d reviewed=%s candidate=%s" % (number, reviewed, landed))
        # A throwaway commit, so the next merge-base is still merge-base(M, A_{i+1}).
        previous_commit = _git_oid(
            git_dir, "commit-tree", tree, "-p", previous_commit, "-m", "train candidate #%d" % number,
            identity=True,
        )
        previous_tree = tree
        trees.append((tree, reviewed))
    return trees


def main_touches_problem(git_dir: str, main: str, heads: list, admitted: list) -> None:
    for (number, entry), head in zip(admitted, heads):
        base = _git_oid(git_dir, "merge-base", head, main)
        touched = _reread("train_proof_failed: ", _name_set, "train", git_dir, base, main)
        shared = sorted(touched & set(entry["paths"]))
        if shared:
            refuse("train_main_touches_member: #%d %s" % (number, shared[0]))


def render_body(manifest: dict) -> str:
    lines = [
        "Merge train `%s`: %d members, formed on `%s` at `%s`."
        % (manifest["id"], len(manifest["members"]), manifest["base"], manifest["main"]),
        "",
        "| # | pull request | reviewed head | files | patch-id | expected tree | carry |",
        "|---|---|---|---|---|---|---|",
    ]
    for position, member in enumerate(manifest["members"], 1):
        lines.append("| %d | %s | `%s` | %d (`%s`) | `%s` | `%s` | %s |" % (
            position, member["url"], member["head"], len(member["files"]),
            member["files_sha256"], member["patch_id"], member["expected_tree"], carry_cell(member),
        ))
    lines += [
        "",
        "Final tree `%s`; %d paths in all, sha256 `%s`."
        % (manifest["final_tree"], len(manifest["union"]), manifest["union_sha256"]),
        "",
        NEVER_MERGED,
    ]
    return "\n".join(lines) + "\n"


def proof_clone(root: str) -> str:
    """An empty bare repository under `root`, with an empty template, for exact fetches."""
    git_dir = os.path.join(root, "repository.git")
    template = os.path.join(root, "template")
    os.mkdir(template, 0o700)
    initialised = _run(["git", "-c", "core.hooksPath=/dev/null", "init", "--quiet", "--bare",
                        "--template=%s" % template, git_dir], env=_proof_git_environment())
    if initialised.returncode != 0:
        refuse("train_proof_failed: git init exited %d: %s" % (initialised.returncode, _detail(initialised)))
    return git_dir


def record_bytes(doc: dict) -> bytes:
    return (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")


def replace_record(guard, data: bytes, identity) -> tuple:
    """Write `data` as a new 0600 single-link file renamed over `path`; its (device, inode).

    `identity` is the (device, inode) `path` must still have, or None when
    `path` must not exist yet; anything else refuses `train_manifest_changed`.
    """
    path = guard.path
    directory = guard.check(path)
    try:
        status = os.lstat("train.json", dir_fd=directory)
        current = (status.st_dev, status.st_ino)
    except FileNotFoundError as exc:
        if identity is not None:
            refuse("train_manifest_unwritable: %s: %s" % (path, exc.strerror or exc))
        current = None
    except OSError as exc:
        refuse("train_manifest_unwritable: %s: %s" % (path, exc.strerror or exc))
    if current != identity:
        refuse("train_manifest_changed: %s was replaced since this call read it" % path)
    temporary = ".train.json.%s" % os.urandom(6).hex()
    try:
        with write_exclusive(temporary, data, dir_fd=directory) as (_, status):
            written = (status.st_dev, status.st_ino)
    except FileExistsError as exc:
        refuse("train_manifest_unwritable: %s: %s" % (temporary, exc))
    except OSError as exc:
        try:
            os.unlink(temporary, dir_fd=directory)
        except OSError:
            pass
        refuse("train_manifest_unwritable: %s: %s" % (path, exc))
    try:
        guard.check(path)
        os.replace(temporary, "train.json", src_dir_fd=directory, dst_dir_fd=directory)
    except OSError as exc:
        try:
            os.unlink(temporary, dir_fd=directory)
        except OSError:
            pass
        refuse("train_manifest_unwritable: %s: %s" % (path, exc))
    return written


def lock_problem(formation) -> None:
    """Refuse when `open.json` is no longer the file this formation created."""
    formation.guard.check(formation.guard.path)
    path, handle = formation.lock
    try:
        owned = os.path.samestat(os.fstat(handle), os.lstat(path))
    except OSError:
        owned = False
    if not owned:
        formation.lock = None
        refuse("train_lock_lost: %s no longer names this formation" % path)


def refusal_name(exc: BaseException) -> str:
    """The reason a failed formation's abort records: its refusal's name."""
    if isinstance(exc, Refusal):
        name = str(exc).split(":", 1)[0]
        if ABORT_REASON.fullmatch(name):
            return name
    if isinstance(exc, Interrupted):
        return "train_interrupted"
    return "train_internal_error"


class Formation:
    """What formation has made so far; after the pending record, a failure is an abort."""

    def __init__(self, parent: str, train_id: str, repository: str, store: str, guard):
        self.guard = guard
        self.parent = parent
        self.id = train_id
        self.repository = repository
        self.store = store
        self.lock = None  # (path, creating descriptor) while ownership is known
        self.record = None  # (path, identity) of the record this call last wrote
        self.pr_number = None  # the train pull request gh's output named
        self.pushed = False  # True once the push of train/<id> has been started

    def release(self) -> None:
        """Remove the lock, when it is still the file this call created; a lock already gone is released."""
        self.guard.check(self.guard.path)
        if self.lock is None:
            return
        path, handle = self.lock
        try:
            status = os.fstat(handle)
            remove_if_ours(path, (status.st_dev, status.st_ino))
        except OSError as exc:
            refuse("train_lock_remove_failed: %s: %s" % (path, exc))

    def rollback(self, reason: str) -> list:
        """Undo a failed formation; the failures, each `<step>: <detail>`.

        Before the pending record only the lock is removed. After it the
        record is read again from disk: a pending (or formed) record gets the
        formation abort with `reason`; a record another call already
        finished needs only the lock removed. The first failing step stops
        those steps, and the lock and the record stay for `abort <id>`. Once
        the push has started, the live remote is then read whatever the
        record's state (`pushed_branch`).
        """
        failures = []
        try:
            aborted_here = False
            if self.record is not None:
                train = Train(self.parent, self.id, self.guard, lock_required=False)
                if train.doc["state"] in (PENDING, "formed"):
                    # The record is still pending and the lock held: `abort` retries the steps.
                    then = "then run abort: %s" % train_command(
                        self.store, self.parent, self.id, "abort", "--reason", reason)
                    abort_formation(train, reason, self.pr_number, self.release, then)
                    aborted_here = True
            if not aborted_here:
                self.release()
        except Refusal as refusal:
            failures.append(str(refusal))
        except Exception as exc:  # an unexpected failure keeps the lock, never a pass
            failures.append("train_internal_error: %s: %s" % (type(exc).__name__, exc))
        if self.pushed:
            failures.extend(self.pushed_branch())
        return failures

    def pushed_branch(self) -> list:
        """After the push returned: delete a live train/<id> the record names and reads aborted.

        One `ls-remote` of origin for `refs/heads/train/<id>`, whatever the
        record says: a failed push can still create the branch. The record is read again from disk;
        the branch is deleted only when the record's `branch` is exactly
        `train/<id>` and its state is `aborted`. Otherwise it is printed for
        the owner and kept. A failed `ls-remote` or delete is a failure,
        never a silent pass.
        """
        branch = "train/%s" % self.id
        ref = "refs/heads/%s" % branch
        try:
            train = Train(self.parent, self.id, self.guard, lock_required=False)
            unreadable = None
        except Refusal as refusal:
            train, unreadable = None, str(refusal)
        except Exception as exc:
            train, unreadable = None, "train_internal_error: %s: %s" % (type(exc).__name__, exc)
        # A record that reads aborted is past every verb: the read names no
        # verb, and the delete is the owner's by hand.
        unreachable = "check that %s is reachable, then read the branch: %s" % (
            self.repository, " ".join(shlex.quote(word) for word in ("git", "ls-remote", self.repository, ref)))
        try:
            with tempfile.TemporaryDirectory(prefix="train-pr-branch-") as root:
                git_dir = proof_clone(root)
                if not branch_listed(git_dir, self.repository, ref, unreachable):
                    return []
                if train is None:
                    why = "the record cannot be read (%s)" % unreadable
                elif train.doc["branch"] != branch:
                    why = "the record names %s, not %s" % (train.doc["branch"], branch)
                elif train.doc["state"] != "aborted":
                    why = "the record reads %s, not aborted" % train.doc["state"]
                else:
                    delete_listed(git_dir, self.repository, ref, unreachable, "%s (the record reads aborted, "
                                  "so no train-pr.sh verb deletes this branch)" % push_delete(self.repository, ref),
                                  guard=self.guard)
                    return []
        except Refusal as refusal:
            return [str(refusal)]
        except Exception as exc:  # an unexpected failure is reported, never a pass
            return ["train_internal_error: %s: %s: %s" % (ref, type(exc).__name__, exc)]
        print("train-pr: rollback_branch_kept: %s: %s; not deleted" % (ref, why), file=sys.stderr)
        return []


def form(argv: list) -> int:
    parsed = parse_arguments(argv, repeatable=(MEMBER_RECEIPTS, MEMBER_ITEMS))
    named = member_receipts(parsed[0][MEMBER_RECEIPTS]) if parsed is not None else None
    named_items = member_items(parsed[0][MEMBER_ITEMS]) if parsed is not None else None
    if parsed is None or len(parsed[1]) % 2 or named is None or named_items is None:
        print(USAGE, file=sys.stderr)
        return 2
    values, positional = parsed
    pairs = [(positional[i], positional[i + 1]) for i in range(0, len(positional), 2)]
    # The store first, before any argument is read, as merge-pr.sh checks it.
    store, parent = gated_scratch(values["--receipts"], values["--scratch"])
    members = member_shape(pairs)
    # Each member's store, checked before the lock and any GitHub read (R1, R2).
    stores = member_stores(members, named, store)
    # Each member's row ids, after the stores, before the lock and any GitHub read.
    item_values = member_item_values(members, named_items)
    owner, name = members[0][1], members[0][2]
    repository = "https://github.com/%s/%s.git" % (owner, name)

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    train_id = "%s-%s" % (stamp, os.urandom(3).hex())
    trains = trains_directory(parent)
    path = os.path.join(trains, train_id, "train.json")
    with train_locks().operation(path, refuse, provision="new") as guard, ExitStack() as stack:
        formation = Formation(parent, train_id, repository, store, guard)
        lock = lock_path(trains)
        data = (json.dumps({"id": train_id, "manifest": guard.path}, sort_keys=True) + "\n").encode("utf-8")
        try:
            handle, _ = stack.enter_context(write_exclusive(lock, data))
        except FileExistsError:
            refuse("train_already_open: %s" % open_train_id(lock))
        except OSError as exc:
            refuse("train_lock_unavailable: %s: %s" % (lock, exc))
        formation.lock = (lock, handle)
        return _publish(formation, stores, item_values, members, owner, name)


def _publish(formation, stores, item_values, members, owner, name):
    train_id, manifest_path = formation.id, formation.guard.path
    try:
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(signum, _interrupt)
        return _form_locked(formation, formation.store, stores, item_values, members, owner, name,
                            formation.repository, train_id, manifest_path)
    except BaseException as exc:
        failures = formation.rollback(refusal_name(exc))
        for failure in failures:
            print("train-pr: rollback_failed: %s" % failure, file=sys.stderr)
        if isinstance(exc, Refusal):
            print("train-pr: refused: %s" % exc, file=sys.stderr)
        elif isinstance(exc, (SystemExit,)):
            raise
        else:
            print("train-pr: refused: train_internal_error: %s: %s" % (type(exc).__name__, exc),
                  file=sys.stderr)
        return 3 if failures else 2


def _form_locked(formation, store, stores, item_values, members, owner, name, repository, train_id,
                 manifest_path) -> int:
    # Main (F3): the first member's state read names the default branch.
    # A member refused here names the form-again step, never `abort`: no
    # train exists yet (form_again).
    states = {}
    first_url, _, _, first_number, _ = members[0]
    try:
        states[first_number] = read_state(owner, name, first_number)
        default = _reread("train_base_unreadable: ", pr_state, states[first_number])["default"]
        main = read_main(owner, name, default)

        # Admit each member against its own live snapshot and ledger history.
        admitted = []
        for (url, _, _, number, sha), member_store, member_value in zip(members, stores, item_values):
            if number not in states:
                states[number] = read_state(owner, name, number)
            entry = admit_member(url, number, sha, states[number], member_value)
            if entry["state"]["default"] != default:
                refuse("train_base_unreadable: the default branch read %s, then %s"
                       % (default, entry["state"]["default"]))
            entry.update({"url": url, "head": sha, "receipts": member_store, "items": member_value})
            admitted.append((number, entry))
    except Refusal as refusal:
        member_next_step(refusal, form_again)

    # Disjointness, size and solo paths (F5, F6).
    overlap_problem(admitted)
    union = union_paths(admitted)
    solo_problem(admitted)
    warnings = related_warnings(admitted)

    heads = [entry["head"] for _, entry in admitted]
    with tempfile.TemporaryDirectory(prefix="train-pr-proof-") as proof_root:
        git_dir = proof_clone(proof_root)
        git_version_problem(git_dir)
        _reread("train_fetch_failed: ", _fetch_exact, git_dir, repository, main, "main")
        for position, head in enumerate(heads, 1):
            _reread("train_fetch_failed: ", _fetch_exact, git_dir, repository, head, "member-%d" % position)
        main_touches_problem(git_dir, main, heads, admitted)
        trees = candidate_trees(git_dir, main, heads, admitted)
        final_tree = trees[-1][0]

        # The train head (F8): tree E_N, one parent, M.
        numbers = " ".join("#%d" % number for number, _ in admitted)
        title = "train: %s" % numbers
        # Each member's store and recorded approval, and the home store, by
        # digest: the pushed commit binds them (R9).
        trailer = "Train-Members: %s\nTrain-Stores: %s\nTrain-Home-Store: %s" % (
            " ".join("%s %s" % (entry["url"], entry["head"]) for _, entry in admitted),
            " ".join("#%d=%s:%s" % (number, train_store_digest(entry["receipts"]), entry["approved"])
                     for number, entry in admitted),
            train_store_digest(store),
        )
        train_head = _git_oid(git_dir, "commit-tree", final_tree, "-p", main, "-m", title, "-m", trailer,
                              identity=True)
        # The workflows a pull request with the union's paths runs (F9, F24),
        # read by the reader's own function at the train head.
        workflows = _reread("train_workflows_unreadable: ", expected_workflows, git_dir, train_head, union, default)
        if not workflows:
            refuse("train_no_expected_workflows: no workflow at the train head runs on the members' paths")
        manifest = {
            "version": 1,
            "id": train_id,
            "repo": "%s/%s" % (owner, name),
            "base": default,
            "main": main,
            "branch": "train/%s" % train_id,
            "head": train_head,
            "final_tree": final_tree,
            "union": union,
            "union_sha256": files_digest(union),
            "expected_workflows": workflows,
            "receipts": store,
            "members": [
                {
                    "pr": number,
                    "url": entry["url"],
                    "head": entry["head"],
                    "receipts": entry["receipts"],
                    "files": entry["paths"],
                    "files_sha256": entry["files_sha256"],
                    "patch_id": patch_id,
                    "expected_tree": tree,
                    "approved_head": entry["approved"],
                    # The delta carry the gate admitted the member on; land checks it, it grants nothing.
                    **({"carry_delta": entry["carry_delta"]} if entry["carry_delta"] is not None else {}),
                    # The ids exactly as form accepted them; no trailer or body names them.
                    "items": entry["items"],
                }
                for (number, entry), (tree, patch_id) in zip(admitted, trees)
            ],
            "state": PENDING,
            "pending_at": _now(),
        }

        # Side effects, in order: the pending record, the push, the pull
        # request, the formed record; the lock is checked before each.
        lock_problem(formation)
        formation.record = (manifest_path, replace_record(formation.guard, record_bytes(manifest), None))

        lock_problem(formation)
        ref = "refs/heads/train/%s" % train_id
        formation.pushed = True
        pushed = _git(git_dir, "push", "--quiet", "--force-with-lease=%s:" % ref, repository,
                      "%s:%s" % (train_head, ref), credentials=True, allowed=range(0, 256), guard=formation.guard)
        if pushed.returncode != 0:
            refuse("train_branch_push_failed: %s: %s" % (ref, _detail(pushed)))

        lock_problem(formation)
        created = _run(["gh", "pr", "create", "--repo", "%s/%s" % (owner, name), "--draft",
                        "--base", default, "--head", "train/%s" % train_id, "--title", title,
                        "--label", TRAIN_LABEL, "--body", render_body(manifest)], guard=formation.guard)
        if created.returncode != 0:
            refuse("train_pr_create_failed: %s" % _detail(created))
        urls = re.findall(r"https://github\.com/%s/%s/pull/([1-9][0-9]*)" % (re.escape(owner), re.escape(name)),
                          created.stdout.decode("utf-8", "replace"))
        if len(urls) != 1:
            refuse("train_pr_create_failed: gh printed no single pull request URL")
        train_number = int(urls[0])
        formation.pr_number = train_number
        manifest["train_pr"] = train_number
        manifest["train_url"] = "https://github.com/%s/%s/pull/%d" % (owner, name, train_number)
        manifest["state"] = "formed"
        manifest["formed_at"] = _now()

        lock_problem(formation)
        formation.record = (manifest_path, replace_record(formation.guard, record_bytes(manifest),
                                                          formation.record[1]))

    print("TRAIN formed: train#%d head=%s tree=%s members=%s workflows=%s"
          % (train_number, train_head, final_tree, ",".join("#%d" % number for number, _ in admitted),
             workflow_names(workflows)))
    for line in warnings:
        print(line)
    return 0


def workflow_names(workflows: dict) -> str:
    """The workflow names, in workflow path order."""
    return ",".join(workflows[path] for path in sorted(workflows))


# The open train: read, checked, rewritten whole.


def read_regular(path: str, reason: str, *, dir_fd=None) -> tuple:
    """A single-link regular file's bytes and (device, inode), never through a symlink."""
    try:
        handle = os.open(path if dir_fd is None else os.path.basename(path),
                         os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError as exc:
        refuse("%s: %s: %s" % (reason, path, exc.strerror or exc))
    try:
        status = os.fstat(handle)
        if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1:
            refuse("%s: %s is not a single-link regular file" % (reason, path))
        chunks = []
        while True:
            chunk = os.read(handle, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(handle)
    return b"".join(chunks), (status.st_dev, status.st_ino)


def manifest_problem(doc, train_id: str) -> str | None:
    """What is wrong with a manifest's shape for the train `train_id`, or None."""
    if not isinstance(doc, dict):
        return "not an object"
    if doc.get("version") != 1:
        return "version is not 1"
    if doc.get("id") != train_id:
        return "id is not %s" % train_id
    if not isinstance(doc.get("repo"), str) or REPO_SLUG.fullmatch(doc["repo"]) is None:
        return "repo"
    for field in ("base", "branch"):
        if not isinstance(doc.get(field), str) or BRANCH_NAME.fullmatch(doc[field]) is None:
            return field
    if doc.get("state") not in RECORD_STATES:
        return "state"
    for field in ("pending_at", "formed_at"):
        if field in doc and (not isinstance(doc[field], str) or not doc[field]):
            return field
    for field in ("main", "head", "final_tree"):
        if not isinstance(doc.get(field), str) or OID.fullmatch(doc[field]) is None:
            return field
    # The train pull request: present, or absent only while formation has not finished.
    if "train_pr" in doc or "train_url" in doc:
        if not is_count(doc.get("train_pr")) or doc["train_pr"] == 0:
            return "train_pr"
        if doc.get("train_url") != "https://github.com/%s/pull/%d" % (doc["repo"], doc["train_pr"]):
            return "train_url"
    elif not (doc["state"] == PENDING
              or (doc["state"] == "aborted" and "pending_at" in doc and "formed_at" not in doc)):
        return "train_pr"
    if "halt_reason" in doc and not isinstance(doc["halt_reason"], str):
        return "halt_reason"
    if not train_store_recorded(doc.get("receipts")):
        return "receipts"
    workflows = doc.get("expected_workflows")
    if not isinstance(workflows, dict) or not workflows or any(
        not isinstance(path, str) or not path.startswith(WORKFLOW_PREFIX)
        or not isinstance(name, str) or not name
        for path, name in workflows.items()
    ):
        return "expected_workflows"
    members = doc.get("members")
    if not isinstance(members, list) or not 1 <= len(members) <= TRAIN_MAX:
        return "members"
    numbers = set()
    for position, member in enumerate(members, 1):
        if not isinstance(member, dict):
            return "member %d" % position
        if not is_count(member.get("pr")) or member["pr"] == 0 or member["pr"] in numbers:
            return "member %d pr" % position
        numbers.add(member["pr"])
        if member.get("url") != "https://github.com/%s/pull/%d" % (doc["repo"], member["pr"]):
            return "member %d url" % position
        # Every member records its store: a record without them is unreadable.
        if not train_store_recorded(member.get("receipts")):
            return "member %d receipts" % position
        for field in ("head", "expected_tree", "approved_head"):
            if not isinstance(member.get(field), str) or OID.fullmatch(member[field]) is None:
                return "member %d %s" % (position, field)
        for field in ("update_head", "landed"):
            if field in member and (not isinstance(member[field], str) or OID.fullmatch(member[field]) is None):
                return "member %d %s" % (position, field)
        if "update_requested" in member and requested_at(member["update_requested"]) is None:
            return "member %d update_requested" % position
        if "left" in member and (not isinstance(member["left"], str) or not member["left"]):
            return "member %d left" % position
        items = member.get("items")
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            return "member %d items" % position
        try:
            if parse_items(",".join(items)) != tuple(items):
                return "member %d items" % position
        except ValueError:
            return "member %d items" % position
        if "carry_delta" in member and not valid_carry(member["carry_delta"]):
            return "member %d carry_delta" % position
        if "landed" in member and "left" in member:
            return "member %d is both landed and left" % position
    # A leave halts the train in the same write; abort, or close, may follow.
    if doc["state"] not in ("halted",) + FINISHED_STATES and any("left" in member for member in members):
        return "a member left but the state is %s, not halted, aborted or closed" % doc["state"]
    if members[-1]["expected_tree"] != doc["final_tree"]:
        return "the last member's expected_tree is not final_tree"
    return None


def abort_manifest_problem(doc, train_id: str) -> str | None:
    """The strict grammar, plus records with every `receipts` key absent."""
    problem = manifest_problem(doc, train_id)
    if problem != "receipts" or not isinstance(doc, dict) or "receipts" in doc:
        return problem
    members = doc.get("members")
    if (not isinstance(members, list)
            or any(not isinstance(member, dict) or "receipts" in member for member in members)):
        return problem
    checked = dict(doc)
    checked["receipts"] = "/"
    checked["members"] = [dict(member, receipts="/") for member in members]
    return manifest_problem(checked, train_id)


def trains_of(parent: str) -> str:
    """`<parent>/trains`, which must be a directory."""
    trains = os.path.join(parent, "trains")
    try:
        status = os.lstat(trains)
    except OSError as exc:
        refuse("train_not_open: %s: %s" % (trains, exc.strerror or exc))
    if not stat.S_ISDIR(status.st_mode):
        refuse("train_manifest_unreadable: %s is not a directory" % trains)
    return trains


def lock_names(trains: str, train_id: str) -> str:
    """The lock's path, when `open.json` is a single-link regular file naming `train_id`."""
    lock = lock_path(trains)
    data, _ = read_regular(lock, "train_not_open")
    try:
        named = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        refuse("train_not_open: %s is not JSON" % lock)
    if not isinstance(named, dict) or named.get("id") != train_id:
        refuse("train_not_open: %s (%s names %s)" % (train_id, lock, open_train_id(lock)))
    return lock


def release_lock(lock: str, train_id: str) -> None:
    """Remove `open.json`, when it still names `train_id`."""
    data, identity = read_regular(lock, "train_lock_remove_failed")
    try:
        named = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        named = None
    if not isinstance(named, dict) or named.get("id") != train_id:
        refuse("train_lock_remove_failed: %s no longer names %s" % (lock, train_id))
    try:
        remove_if_ours(lock, identity)
    except OSError as exc:
        refuse("train_lock_remove_failed: %s: %s" % (lock, exc))


def operation(parent, train_id, **options):
    if TRAIN_ID.fullmatch(train_id) is None:
        refuse("train_id_invalid: %r" % train_id)
    path = os.path.join(trains_of(parent), train_id, "train.json")
    return train_locks().operation(path, refuse, **options)


def record_absent(guard) -> bool:
    try:
        os.lstat("train.json", dir_fd=guard.check(guard.path))
    except FileNotFoundError:
        return True
    except OSError as exc:
        refuse("train_manifest_unreadable: %s: %s" % (guard.path, exc))
    return False


class Train:
    """One train, as read: its record, the file's identity, its lock.

    `lock_required` is False only for a lock-protected re-read or `form`'s own
    rollback. `receipts_required` is False only on `abort`'s first read and
    its lock-protected re-read; `form`'s rollback remains strict.
    """

    def __init__(self, parent: str, train_id: str, guard, lock_required: bool = True,
                 receipts_required: bool = True):
        self.guard = guard
        self.id = train_id
        self.parent = parent
        trains = trains_of(parent)
        self.lock = lock_path(trains)
        if lock_required:
            lock_names(trains, train_id)
        self.path = os.path.join(trains, train_id, "train.json")
        data, self.identity = read_regular(self.path, "train_manifest_unreadable", dir_fd=guard.check(self.path))
        try:
            doc = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            refuse("train_manifest_unreadable: %s is not JSON" % self.path)
        problem = (manifest_problem if receipts_required else abort_manifest_problem)(doc, train_id)
        if problem is not None:
            refuse("train_manifest_unreadable: %s: %s" % (self.path, problem))
        self.receipts_required = receipts_required
        self.doc = doc
        self.owner, self.name = doc["repo"].split("/")
        self.slug = doc["repo"]
        self.repository = "https://github.com/%s.git" % self.slug
        self.members = doc["members"]

    def write(self) -> None:
        """Replace the manifest whole, when it is still the file that was read."""
        self.identity = replace_record(self.guard, record_bytes(self.doc), self.identity)

    def release(self) -> None:
        """Remove `open.json`, when it still names this train."""
        self.guard.check(self.path)
        release_lock(self.lock, self.id)

    def pending_problem(self, store: str) -> None:
        """A formation that did not finish: only `abort` acts on it."""
        if self.doc["state"] == PENDING:
            refuse("train_pending: %s formation did not finish; run %s" % (
                self.id, train_command(store, self.parent, self.id, "abort", "--reason", "formation_interrupted")))

    def halted_problem(self, store: str) -> None:
        """P1: the train is open. A closed record is a finished train whose lock is still held."""
        if self.doc["state"] == "closed":
            refuse("train_not_open: %s is closed (the train finished); its lock is still held: run %s "
                   "to release it" % (self.id, train_command(store, self.parent, self.id, "abort",
                                                            "--reason", "release")))
        if self.doc["state"] not in OPEN_STATES:
            refuse("train_halted: %s" % (self.doc.get("halt_reason") or "state=%s" % self.doc["state"]))

    def own_branch(self) -> str:
        """The train's own branch, `train/<id>`; any other name refuses."""
        branch = self.doc["branch"]
        if branch != "train/%s" % self.id:
            refuse("train_branch_not_ours: %s is not train/%s" % (branch, self.id))
        return branch


def gh_json(reason: str, *args: str):
    result = _gh(*args)
    if result.returncode != 0:
        refuse("%s: gh %s: %s" % (reason, " ".join(args), _detail(result)))
    try:
        return json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        refuse("%s: gh %s did not return JSON" % (reason, " ".join(args)))


def paged(reason: str, endpoint: str, key: str) -> list:
    """Every item under `key` across the pages of one REST listing."""
    pages = gh_json(reason, "api", "--paginate", "--slurp", endpoint)
    if not isinstance(pages, list):
        refuse("%s: %s returned no page list" % (reason, endpoint))
    items = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get(key), list):
            refuse("%s: %s has a page with no %s list" % (reason, endpoint, key))
        for item in page[key]:
            if not isinstance(item, dict):
                refuse("%s: %s has a malformed entry" % (reason, endpoint))
            items.append(item)
    return items


def runs_on(slug: str, sha: str, reason: str) -> list:
    """Every workflow run GitHub lists on `sha`; a run naming another head refuses."""
    runs = paged(reason, "repos/%s/actions/runs?head_sha=%s&per_page=100" % (slug, sha), "workflow_runs")
    for run in runs:
        if not is_count(run.get("id")) or run["id"] == 0:
            refuse("%s: a workflow run on %s has no id" % (reason, sha))
        if run.get("head_sha") != sha:
            refuse("%s: workflow run %d is on %r, not %s" % (reason, run["id"], run.get("head_sha"), sha))
        if not isinstance(run.get("status"), str):
            refuse("%s: workflow run %d has no status" % (reason, run["id"]))
    return runs


def observed_red(slug: str, sha: str, reason: str):
    """(run id, job name) of the first completed run on `sha` with a failed job, or None.

    Jobs are read one by one: a run's own conclusion can read success with a
    failed job in it. A run in progress, queued or cancelled is no failure.
    """
    for run in runs_on(slug, sha, reason):
        if run["status"] != "completed" or run.get("conclusion") == "cancelled":
            continue
        jobs = paged(reason, "repos/%s/actions/runs/%d/jobs?per_page=100" % (slug, run["id"]), "jobs")
        for job in jobs:
            if job.get("conclusion") in RED_CONCLUSIONS:
                name = job.get("name")
                return run["id"], name if isinstance(name, str) and name else "<unnamed>"
        if run.get("conclusion") in RED_CONCLUSIONS:
            return run["id"], "-"
    return None


def behind_by(slug: str, base: str, head: str) -> int:
    """GitHub's count of commits on `base` that `head` does not contain."""
    doc = gh_json("train_compare_unreadable", "api", "repos/%s/compare/%s...%s" % (slug, base, head))
    value = doc.get("behind_by") if isinstance(doc, dict) else None
    if not is_count(value):
        refuse("train_compare_unreadable: compare %s...%s has no behind_by" % (base, head))
    return value


def land_again(train: Train, store: str):
    """The next step of a member refused at `land`: the train is open, so `abort` is a way out."""
    return lambda refused: "fix #%d and run land again, or abort the train: %s" % (
        refused, train_command(store, train.parent, train.id, "abort", "--reason", "member_refused"))


def member_state(train: Train, number: int, store: str) -> tuple:
    """The member's state, which must be open, ready and on the train's base branch, and its raw read.

    The train is open, so a refusal names the way out: fix the member and
    run land again, or abort the train, a command that runs as printed.
    """
    try:
        raw = read_state(train.owner, train.name, number)
        state = _reread("train_member_refused: #%d " % number, pr_state, raw)
        _reread("train_member_refused: #%d " % number, state_gate, state, state["headRefOid"])
        if state["default"] != train.doc["base"]:
            refuse("train_member_refused: #%d the default branch is %s; the train lands on %s"
                   % (number, state["default"], train.doc["base"]))
    except Refusal as refusal:
        member_next_step(refusal, land_again(train, store))
    return state, raw


def member_store(train: Train, member: dict, store: str) -> None:
    """R4: the member's recorded store, checked."""
    recorded = member["receipts"]
    try:
        check_gated_store(recorded)
    except Refusal as refusal:
        member_next_step(Refusal("train_member_refused: #%d %s" % (member["pr"], refusal)), land_again(train, store))
    except OSError as exc:
        member_next_step(Refusal("train_member_refused: #%d receipt_reader_failed: %s: %s"
                                 % (member["pr"], type(exc).__name__, exc)), land_again(train, store))


def regate(train: Train, member: dict, sha: str, state_bytes: bytes, store: str,
           recorded: str) -> dict | None:
    """Compare approval and complete carry, not subject-specific substitution fields."""
    number = member["pr"]
    try:
        entry = admit_member(member["url"], number, sha, state_bytes, member["items"])
        if entry["approved"] != recorded:
            refuse("train_member_refused: #%d approved=%s, the train recorded %s"
                   % (number, entry["approved"], recorded))
    except Refusal as refusal:
        member_next_step(refusal, land_again(train, store))
    if entry["carry_delta"] != member.get("carry_delta"):
        refuse("train_member_carry_changed: #%d recorded=%s gate=%s; next: %s" % (
            number, carry_text(member.get("carry_delta")), carry_text(entry["carry_delta"]),
            land_again(train, store)(number)))
    return entry["carry_delta"]


def train_message(train: Train, head) -> str:
    """R9: the message of the train pull request's head commit, fetched by the object id P3a read."""
    if not isinstance(head, str) or OID.fullmatch(head) is None:
        refuse("train_pr_unreadable: #%d headRefOid=%r" % (train.doc["train_pr"], head))
    with tempfile.TemporaryDirectory(prefix="train-pr-bound-") as root:
        git_dir = proof_clone(root)
        ref = _reread("train_fetch_failed: ", _fetch_exact, git_dir, train.repository, head, "train")
        raw = _git(git_dir, "cat-file", "commit", ref).stdout
    return raw.partition(b"\n\n")[2].decode("utf-8", "replace")


def bound_problem(train: Train, member: dict, message: str) -> None:
    """R9: the train head's `Train-Stores:` trailer binds the member to its recorded store."""
    train_store_bound(train.doc, member["pr"], os.path.realpath(member["receipts"]), message)


def next_member(members: list):
    """The index of the first member that has not landed, or None."""
    for index, member in enumerate(members):
        if "landed" not in member:
            return index
    return None


def leave(train: Train, member: dict, reason: str, store: str) -> None:
    """The member leaves the train and the train halts, in one manifest write.

    Every later member's expected tree holds this member's change, so the
    train cannot go on at the same tip: no later member is prepared.
    """
    member["left"] = reason
    train.doc["state"] = "halted"
    train.doc["halt_reason"] = "member_left #%d" % member["pr"]
    train.write()
    print("train-pr: #%d left train %s (%s); the train is halted (member_left #%d) and no later member "
          "is prepared. Next: %s, then form a new train from the members that did not land; #%d takes "
          "the per-PR path" % (
              member["pr"], train.id, reason, member["pr"],
              train_command(store, train.parent, train.id, "abort", "--reason", "member_left"),
              member["pr"],
          ), file=sys.stderr)


def cancel_update_runs(train: Train, sha: str) -> list:
    """Cancel every unfinished run on the update head `sha`, and no other."""
    cancelled = []
    for run in runs_on(train.slug, sha, "train_update_runs_unreadable"):
        if run["status"] == "completed":
            continue
        result = _gh("run", "cancel", str(run["id"]), "--repo", train.slug, guard=train.guard)
        if result.returncode != 0:
            refuse("train_update_run_cancel_failed: run=%d: %s" % (run["id"], _detail(result)))
        cancelled.append(run["id"])
        print("train-pr: cancelled run %d on the update head %s" % (run["id"], sha), file=sys.stderr)
    return cancelled


def reconcile_landing(train: Train, member: dict, store: str, tip: str, expected_tip: str) -> int:
    """P2 when the tip moved: record a landing merge-pr.sh made and could not record.

    merge-pr.sh records a landing at L8, after its merge call. A SIGKILL or
    power loss between the two runs no EXIT trap, so the member reads MERGED
    on GitHub and main's tip is its squash while the manifest has no
    `landed`. The member's state is read once; only when it reads MERGED
    does the reader's own `train_unconfirmed` run (stage
    `train_landed_interrupted`), and that function writes the record or
    halts the train. It reconciles only while main's tip is still that
    squash; after a later foreign merge the reader halts the train, and the
    next step is `abort`. Any other read is `train_main_moved`, as before.
    """
    number = member["pr"]
    moved = "train_main_moved: %s is at %s, expected %s" % (train.doc["base"], tip, expected_tip)
    try:
        state = pr_state(read_state(train.owner, train.name, number))
    except Refusal:
        refuse(moved)
    if state["state"] != "MERGED":
        refuse(moved)
    code, line = train_unconfirmed(member.get("update_head", member["head"]), member["receipts"],
                                   number, train.path, train.owner, train.name, "train_landed_interrupted",
                                   borrow=train.guard)
    if code == 0 and line.startswith("ok landed="):
        print("train-pr: #%d's landing was recorded after an interrupted merge: %s; run land again"
              % (number, line), file=sys.stderr)
        return 0
    if code == TRAIN_HALTED:
        refuse("train_halted: %s" % line)
    refuse(moved)


def beside(name: str) -> str:
    """The absolute path of the script `name` beside this file, from its own real path, never PATH."""
    return os.path.join(os.path.dirname(os.path.realpath(__file__)), name)


def train_command(store: str, parent: str, train_id: str, command: str, *extra: str) -> str:
    """A train-pr.sh command line that runs as printed: the train-pr.sh beside this file, by absolute path."""
    return " ".join(shlex.quote(word) for word in (
        beside(TRAIN_COMMAND), command, "--receipts", store, "--scratch", parent, train_id, *extra,
    ))


def merge_gate() -> str:
    """The absolute path of the merge-pr.sh beside this file, from its own real path, never PATH."""
    path = beside(MERGE_GATE)
    if not os.path.isfile(path) or not os.access(path, os.X_OK):
        refuse("train_merge_gate_missing: %s is not an executable file" % path)
    return path


def land_draft_problem(train: Train, store: str):
    """P3a: the train pull request, read before any update-branch, must be open and not a draft.

    A read that fails or cannot be parsed refuses: an update-branch cannot be
    undone, so an unknown draft state never lets one run. Returns the head
    commit the read names, as GitHub served it (R9 checks it).
    """
    number = train.doc["train_pr"]
    branch = train.own_branch()
    result = _gh("api", "graphql", "-f", "query=%s" % TRAIN_PR_DRAFT_QUERY, "-f", "owner=%s" % train.owner,
                 "-f", "name=%s" % train.name, "-F", "number=%d" % number)
    if result.returncode != 0:
        refuse("train_pr_unreadable: #%d: %s" % (number, _detail(result)))
    try:
        doc = json.loads(result.stdout.decode("utf-8"))
        pull = doc["data"]["repository"]["pullRequest"]
        state, draft, head_branch = pull["state"], pull["isDraft"], pull["headRefName"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        refuse("train_pr_unreadable: #%d: not a pull request read" % number)
    if head_branch != branch:
        refuse("train_branch_not_ours: #%d has head branch %r; the train's branch is %s"
               % (number, head_branch, branch))
    if state != "OPEN":
        refuse("train_pr_not_open: #%d state=%r" % (number, state))
    if not isinstance(draft, bool):
        refuse("train_pr_unreadable: #%d isDraft=%r" % (number, draft))
    if draft:
        refuse("train_pr_draft: #%d is still a draft; run %s first"
               % (number, train_command(store, train.parent, train.id, "ready")))
    return pull.get("headRefOid")


def land(argv: list) -> int:
    parsed = parse_arguments(argv)
    if parsed is None or len(parsed[1]) != 1:
        print(USAGE, file=sys.stderr)
        return 2
    values, positional = parsed
    store, parent = gated_scratch(values["--receipts"], values["--scratch"])
    gate = merge_gate()
    with operation(parent, positional[0]) as guard:
        return _land(Train(parent, positional[0], guard), store, gate)


def _land(train, store, gate):
    train.pending_problem(store)
    doc, members = train.doc, train.members

    # P1: the train is open and this is the next member in manifest order. An
    # open train has no member that left: a leave halts it (manifest_problem).
    train.halted_problem(store)
    index = next_member(members)
    if index is None:
        refuse("train_complete: every member of train %s landed; run close" % train.id)
    member = members[index]
    number, reviewed = member["pr"], member["head"]
    for later in members[index + 1:]:
        if "landed" in later:
            refuse("train_member_order: #%d landed before #%d, which has not landed"
                   % (later["pr"], number))

    # P2: the base branch is where the train left it, by object id: main for
    # the first member, else the previous member's landing.
    expected_tip = members[index - 1]["landed"] if index else doc["main"]
    tip = read_main(train.owner, train.name, doc["base"], "train_main_unreadable")
    if tip != expected_tip:
        return reconcile_landing(train, member, store, tip, expected_tip)

    # P3: no observed failure on a landed member's own main run.
    for position, earlier in enumerate(members[:index], 1):
        red = observed_red(train.slug, earlier["landed"], "train_prefix_run_unreadable")
        if red is not None:
            refuse("train_prefix_run_red: member=%d run=%d job=%s" % (position, red[0], red[1]))

    # P3a: the train pull request is open and no longer a draft, before any update-branch.
    train_head = land_draft_problem(train, store)

    # P4 and R4: live state, structural store provenance, then ledger admission.
    state, state_bytes = member_state(train, number, store)
    head = state["headRefOid"]
    member_store(train, member, store)
    # R9's read: the pushed train head, whose `Train-Stores:` token for the
    # member binds the approval E both re-gates expect (R4, R10d).
    message = train_message(train, train_head)
    expected = train_bound_approval(train.doc, number, message)[0] or member["approved_head"]
    carry = None
    if head == reviewed:
        carry = regate(train, member, reviewed, state_bytes, store, expected)
    # R9: the pushed train head binds the member to that store and that
    # approval, and the train to its home store.
    bound_problem(train, member, message)
    train_approval_bound(train.doc, number, message)
    train_home_bound(train.doc, message)

    # P4: the landing head, GitHub's update only when the reviewed head is behind,
    # and at most once per tip within the settle time: the request is recorded
    # before the call; past the settle time it is taken as never reaching GitHub.
    if head == reviewed and behind_by(train.slug, tip, reviewed) > 0:
        now = _clock()
        settle = datetime.timedelta(seconds=TRAIN_UPDATE_SETTLE)
        request = member.get("update_requested")
        if request is not None and request["tip"] == tip:
            settles = requested_at(request) + settle
            if now < settles:
                refuse("train_update_pending: #%d still reads head %s; update-branch was already requested at "
                       "%s at %s; run land again after %s, or abort"
                       % (number, reviewed, tip, request["at"], _stamp(settles)))
        member["update_requested"] = {"tip": tip, "at": _stamp(now)}
        train.write()
        updated = _gh("pr", "update-branch", str(number), "--repo", train.slug, guard=train.guard)
        if updated.returncode != 0:
            refuse("train_update_failed: #%d: %s; the request stays recorded, since it may have reached GitHub; "
                   "run land again after %s, or abort" % (number, _detail(updated), _stamp(now + settle)))
        state, state_bytes = member_state(train, number, store)
        head = state["headRefOid"]
        if head == reviewed:
            refuse("train_update_pending: #%d still reads head %s; run land again after %s, or abort"
                   % (number, reviewed, _stamp(now + settle)))
    with tempfile.TemporaryDirectory(prefix="train-pr-land-") as root:
        git_dir = proof_clone(root)
        ref = _reread("train_fetch_failed: ", _fetch_exact, git_dir, train.repository, head, "head")
        if head != reviewed:
            parents = _git(git_dir, "show", "--no-ext-diff", "--no-textconv", "-s", "--format=%P",
                           ref).stdout.decode("ascii", "replace").split()
            if parents != [reviewed, tip]:
                leave(train, member, "update_shape", store)
                refuse("train_update_shape: #%d head=%s parents=%s expected=%s,%s"
                       % (number, head, ",".join(parents) or "none", reviewed, tip))
        tree = _git_oid(git_dir, "rev-parse", "%s^{tree}" % ref)
        if tree != member["expected_tree"]:
            leave(train, member, "tree_mismatch", store)
            refuse("train_member_tree_mismatch: #%d head=%s tree=%s expected=%s"
                   % (number, head, tree, member["expected_tree"]))

    # R4 at the update head, before cancellation or recording the new head.
    if head != reviewed:
        carry = regate(train, member, head, state_bytes, store, expected)

    # P5 and P6: the update's own runs cancelled, the landing head recorded.
    if head != reviewed:
        cancel_update_runs(train, head)
    if member.get("update_head") != (head if head != reviewed else None):
        if head != reviewed:
            member["update_head"] = head
        else:
            member.pop("update_head", None)
        train.write()
    if carry is not None:
        print("train-pr: #%d lands on a delta carry: carry_delta=%s carried=%s evidence_sha256=%s"
              % (number, carry["kind"], carry["carried"], carry["evidence_sha256"]), file=sys.stderr)
    print(shlex.join([gate, member["url"], head, "--items", ",".join(member["items"]), "--train", train.path]))
    return 0


def read_train_pr(train: Train, branch: str, merged_ok: bool = False) -> str:
    """The train pull request's state, OPEN or CLOSED; its head branch must be the train's.

    MERGED refuses `train_pr_merged`, except for `abort` (`merged_ok`),
    which records the hand merge and goes on.
    """
    number = train.doc["train_pr"]
    result = _gh("api", "graphql", "-f", "query=%s" % TRAIN_PR_QUERY, "-f", "owner=%s" % train.owner,
                 "-f", "name=%s" % train.name, "-F", "number=%d" % number)
    if result.returncode != 0:
        refuse("train_pr_unreadable: #%d: %s" % (number, _detail(result)))
    try:
        doc = json.loads(result.stdout.decode("utf-8"))
        pull = doc["data"]["repository"]["pullRequest"]
        state, head_branch = pull["state"], pull["headRefName"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        refuse("train_pr_unreadable: #%d: not a pull request read" % number)
    if head_branch != branch:
        refuse("train_branch_not_ours: #%d has head branch %r; the train's branch is %s"
               % (number, head_branch, branch))
    if state == "MERGED":
        if merged_ok:
            return state
        refuse("train_pr_merged: #%d was merged; a train pull request never merges" % number)
    if state not in ("OPEN", "CLOSED"):
        refuse("train_pr_unreadable: #%d state=%r" % (number, state))
    return state


def close_pr(guard, pr_url: str, comment: str) -> None:
    result = _gh("pr", "close", pr_url, "--comment", comment, guard=guard)
    if result.returncode != 0:
        refuse("train_pr_close_failed: %s: %s" % (pr_url, _detail(result)))


def close_train_pr(train: Train, comment: str) -> None:
    close_pr(train.guard, train.doc["train_url"], comment)


def push_delete(repository: str, ref: str) -> str:
    """The hand-run delete of `ref`, shell-quoted: the repository and ref the tool's own delete used."""
    return " ".join(shlex.quote(word) for word in ("git", "push", repository, "--delete", ref))


def delete_failed(ref: str, result, step) -> str:
    """`train_branch_delete_failed: <ref>: <detail>`, then `; <step>` when the site names one."""
    line = "train_branch_delete_failed: %s: %s" % (ref, _detail(result))
    return line if step is None else "%s; %s" % (line, step)


def branch_listed(git_dir: str, repository: str, ref: str, unreachable=None) -> bool:
    """Whether the live remote lists `ref` now; a failed `ls-remote` refuses, naming it.

    `unreachable` is the next step the refusal names: a read failure leaves
    the branch's state unknown, so it never names a delete.
    """
    listed = _git(git_dir, "ls-remote", repository, ref, credentials=True, allowed=range(0, 256))
    if listed.returncode != 0:
        refuse(delete_failed(ref, listed, unreachable))
    names = [line.split("\t", 1)[-1] for line in listed.stdout.decode("utf-8", "replace").splitlines()]
    return ref in names


def delete_listed(git_dir: str, repository: str, ref: str, unreachable=None, refused=None, *, guard) -> bool:
    """Delete `ref`, which `ls-remote` listed; False when another call deleted it first.

    A delete that fails is no failure only when `ls-remote`, read again,
    confirms the ref is gone. A delete that fails while the
    ref is still listed refuses with `refused` as its next step; a failed
    re-read refuses with `unreachable`.
    """
    pushed = _git(git_dir, "push", "--quiet", repository, "--delete", ref, credentials=True,
                  allowed=range(0, 256), guard=guard)
    if pushed.returncode == 0:
        return True
    if not branch_listed(git_dir, repository, ref, unreachable):
        return False
    refuse(delete_failed(ref, pushed, refused))


def delete_branch(train: Train, branch: str, then: str) -> bool:
    """Delete the train's own branch; False when an earlier call already did.

    `then` is the verb to run next, `then run <verb> ...: <command>`. A
    refused delete names the hand-run delete before it; a failed
    `ls-remote` names only a reachability check before it.
    """
    ref = "refs/heads/%s" % branch
    unreachable = "check that %s is reachable, %s" % (train.repository, then)
    refused = "%s %s" % (push_delete(train.repository, ref), then)
    with tempfile.TemporaryDirectory(prefix="train-pr-branch-") as root:
        git_dir = proof_clone(root)
        if not branch_listed(git_dir, train.repository, ref, unreachable):
            return False
        return delete_listed(git_dir, train.repository, ref, unreachable, refused, guard=train.guard)


def write_all(handle: int, data: bytes) -> None:
    done = 0
    while done < len(data):
        written = os.write(handle, data[done:])
        if written <= 0:
            raise OSError("short write")
        done += written


def numbers_text(members: list) -> str:
    return ",".join("#%d" % member["pr"] for member in members) or "none"


def closing_comment(train: Train) -> str:
    """The landed table; `close` runs only when every member landed."""
    lines = [
        "Merge train `%s` is closed: %d of %d members landed."
        % (train.id, len(train.members), len(train.members)),
        "",
        "| # | pull request | reviewed head | merged head | landed | tree | carry |",
        "|---|---|---|---|---|---|---|",
    ]
    for position, member in enumerate(train.members, 1):
        lines.append("| %d | %s | `%s` | `%s` | `%s` | `%s` | %s |" % (
            position, member["url"], member["head"], member.get("update_head", member["head"]),
            member["landed"], member["expected_tree"], carry_cell(member),
        ))
    lines += ["", "The base branch reached the train's final tree `%s`." % train.doc["final_tree"],
              "", NEVER_MERGED]
    return "\n".join(lines) + "\n"


def close(argv: list) -> int:
    parsed = parse_arguments(argv)
    if parsed is None or len(parsed[1]) != 1:
        print(USAGE, file=sys.stderr)
        return 2
    values, positional = parsed
    store, parent = gated_scratch(values["--receipts"], values["--scratch"])
    with operation(parent, positional[0]) as guard:
        return _close(Train(parent, positional[0], guard), store)


def _close(train, store):
    parent = train.parent
    train.pending_problem(store)
    train.halted_problem(store)
    branch = train.own_branch()
    incomplete = [member for member in train.members if "landed" not in member]
    if incomplete:
        refuse("train_incomplete: %s" % " ".join("#%d" % member["pr"] for member in incomplete))

    # Every member landed: the last one's landed commit has its predicted tree
    # and is on the base branch.
    position, last = len(train.members), train.members[-1]
    tip = read_main(train.owner, train.name, train.doc["base"], "train_main_unreadable")
    with tempfile.TemporaryDirectory(prefix="train-pr-close-") as root:
        git_dir = proof_clone(root)
        landed_ref = _reread("train_fetch_failed: ", _fetch_exact, git_dir, train.repository,
                             last["landed"], "landed")
        tip_ref = _reread("train_fetch_failed: ", _fetch_exact, git_dir, train.repository, tip, "tip")
        final_tree = _git_oid(git_dir, "rev-parse", "%s^{tree}" % landed_ref)
        if final_tree != last["expected_tree"]:
            refuse("train_final_tree_mismatch: member=%d landed=%s tree=%s expected=%s"
                   % (position, last["landed"], final_tree, last["expected_tree"]))
        on_base = _git(git_dir, "merge-base", "--is-ancestor", landed_ref, tip_ref, allowed=(0, 1))
        if on_base.returncode != 0:
            refuse("train_final_not_on_main: member=%d landed=%s is not in %s at %s"
                   % (position, last["landed"], train.doc["base"], tip))

    if read_train_pr(train, branch) == "OPEN":
        close_train_pr(train, closing_comment(train))
    delete_branch(train, branch, "then run close again: %s" % train_command(store, parent, train.id, "close"))
    train.doc["state"] = "closed"
    train.doc["closed_at"] = _now()
    train.write()
    train.release()
    carried = [member for member in train.members if "carry_delta" in member]
    print("TRAIN closed: train#%d landed=%s tree=%s%s" % (
        train.doc["train_pr"], numbers_text(train.members), final_tree,
        " carried=%s" % ",".join("#%d:%s" % (member["pr"], member["carry_delta"]["kind"]) for member in carried)
        if carried else "",
    ))
    return 0


def abort(argv: list) -> int:
    parsed = parse_arguments(argv, ("--receipts", "--scratch", "--reason"))
    if parsed is None or len(parsed[1]) != 1:
        print(USAGE, file=sys.stderr)
        return 2
    values, positional = parsed
    reason = values["--reason"]
    if ABORT_REASON.fullmatch(reason) is None:
        refuse("train_abort_reason_invalid: %r (a lower-case token, such as ci_red)" % reason)
    store, parent = gated_scratch(values["--receipts"], values["--scratch"])
    train_id = positional[0]
    if TRAIN_ID.fullmatch(train_id) is None:
        refuse("train_id_invalid: %r" % train_id)
    trains = trains_of(parent)
    lock_names(trains, train_id)
    with operation(parent, train_id, provision="recover") as guard:
        return _abort(parent, store, train_id, reason, guard)


def _abort(parent, store, train_id, reason, guard):
    lock = lock_names(trains_of(parent), train_id)
    if record_absent(guard):
        # A crash before the pending record: nothing on GitHub is the train's.
        release_lock(lock, train_id)
        print("TRAIN released: %s (no record)" % train_id)
        return 0
    train = Train(parent, train_id, guard, receipts_required=False)
    state = train.doc["state"]
    if state in FINISHED_STATES:
        # A crash after the finished write, or a release that failed.
        train.release()
        print("TRAIN released: %s (%s)" % (train.id, state))
        return 0
    again = "then run abort again: %s" % train_command(store, parent, train.id, "abort", "--reason", reason)
    if state == PENDING:
        number = abort_formation(train, reason, None, train.release, again)
        if number is None:
            print(ALREADY_ABORTED % train.id)
            return 0
        print("TRAIN aborted: train#%d reason=%s landed=none" % (number, reason))
        return 0

    branch = train.own_branch()
    landed = [member for member in train.members if "landed" in member]
    pull = read_train_pr(train, branch, merged_ok=True)
    if pull == "OPEN":
        close_train_pr(train, abort_comment(train, reason, landed))
    delete_branch(train, branch, again)
    train.doc["state"] = "aborted"
    train.doc["abort_reason"] = reason
    train.doc["aborted_at"] = _now()
    if not abort_record(train, train.doc["train_pr"], reason, len(landed), merged=pull == "MERGED"):
        print(ALREADY_ABORTED % train.id)
        return 0
    train.release()
    print("TRAIN aborted: train#%d reason=%s landed=%s" % (train.doc["train_pr"], reason, numbers_text(landed)))
    return 0


def abort_comment(train: Train, reason: str, landed: list) -> str:
    return "\n".join([
        "Merge train `%s` is aborted: %s." % (train.id, reason),
        "",
        "Landed members stay landed: %s. The others take the per-PR path." % numbers_text(landed),
        "",
        NEVER_MERGED,
    ]) + "\n"


ALREADY_ABORTED = "TRAIN already aborted: %s"


def abort_record(train: Train, number: int, reason: str, landed: int, merged: bool = False) -> bool:
    """Append the abort's one trains.log line and write its record; False when another call finished it.

    Under one exclusive flock on trains.log, held from a re-read of the
    record through the record write. `train.doc` already holds the aborted record. The record is
    read again from disk: when it is no longer the file this call read and
    reads `aborted`, nothing is appended or written and the result is False.
    Any other replacement refuses `train_manifest_changed` before the log
    line. A log append that fails refuses `train_log_unwritable` before the
    record is written.
    """
    train.guard.check(train.path)
    log_path = os.path.join(train.parent, TRAINS_LOG)
    line = "train-pr: train #%d %s aborted reason=%s landed=%d/%d" % (
        number, train.id, reason, landed, len(train.members))
    if merged:
        line += " train_pr=merged"
    try:
        handle = os.open(log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        refuse("train_log_unwritable: %s: %s" % (log_path, exc.strerror or exc))
    try:
        try:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                raise OSError("%s is not a regular file" % log_path)
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError as exc:
            refuse("train_log_unwritable: %s: %s" % (log_path, exc.strerror or exc))
        current = Train(train.parent, train.id, train.guard, lock_required=False,
                        receipts_required=train.receipts_required)
        if current.identity != train.identity:
            if current.doc["state"] == "aborted":
                return False
            refuse("train_manifest_changed: %s was replaced since this call read it" % train.path)
        try:
            write_all(handle, (line + "\n").encode("utf-8"))
        except OSError as exc:
            refuse("train_log_unwritable: %s: %s" % (log_path, exc.strerror or exc))
        train.write()
        return True
    finally:
        os.close(handle)  # releases the flock


LOOKUP_FIELDS = ("number", "url", "headRepositoryOwner", "headRepository")


def lookup_train_prs(train: Train, branch: str) -> list:
    """The open pull requests from this repository whose head is the train's branch, in gh's grammar.

    One `gh pr list --repo <repo> --head <branch> --state open --json
    number,url,headRepositoryOwner,headRepository`; its output must be a
    JSON list of objects with exactly those keys: `number` (a positive
    integer), `url` (`https://github.com/<repo>/pull/<number>`),
    `headRepositoryOwner` (an object with a string `login`, or null) and
    `headRepository` (an object with a string `name`, or null). Anything
    else refuses `train_pr_lookup_failed`. Only a pull request whose head
    repository is `<repo>` (owner and name, case-insensitive) is returned:
    `--head` matches a branch name, and a fork's branch can have the same
    name.
    """
    result = _gh("pr", "list", "--repo", train.slug, "--head", branch, "--state", "open",
                 "--json", ",".join(LOOKUP_FIELDS))
    if result.returncode != 0:
        refuse("train_pr_lookup_failed: gh pr list: %s" % _detail(result))
    try:
        listed = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        refuse("train_pr_lookup_failed: gh pr list did not return JSON")
    if not isinstance(listed, list):
        refuse("train_pr_lookup_failed: gh pr list returned no list")
    numbers = []
    for item in listed:
        number = item.get("number") if isinstance(item, dict) else None
        if (not isinstance(item, dict) or set(item) != set(LOOKUP_FIELDS) or not is_count(number)
                or number == 0 or item["url"] != "https://github.com/%s/pull/%d" % (train.slug, number)):
            refuse("train_pr_lookup_failed: gh pr list returned %r" % (item,))
        owner, repository = item["headRepositoryOwner"], item["headRepository"]
        if ((owner is not None and not (isinstance(owner, dict) and isinstance(owner.get("login"), str)))
                or (repository is not None
                    and not (isinstance(repository, dict) and isinstance(repository.get("name"), str)))):
            refuse("train_pr_lookup_failed: gh pr list returned %r" % (item,))
        if (owner is None or repository is None or owner["login"].casefold() != train.owner.casefold()
                or repository["name"].casefold() != train.name.casefold()):
            # A fork's branch of the same name: not the train's.
            continue
        numbers.append(number)
    return numbers


def abort_formation(train: Train, reason: str, known, release, then: str) -> int | None:
    """The formation abort (module docstring); the train pull request recorded, or 0.

    `known` is the pull request number `form` parsed from gh's output, or
    None. `then` is the caller's next step for a failed branch delete: `run
    abort again` for `abort`, `run abort` for `form`'s rollback (the record
    is still pending and the lock held either way). Each step refuses by
    name and stops; the lock and the record stay.
    None when another call finished the abort first (`abort_record`): this
    call then logs, writes and releases nothing.
    """
    branch = train.own_branch()
    merged = False
    if "train_pr" in train.doc:
        numbers = [train.doc["train_pr"]]
        pull = read_train_pr(train, branch, merged_ok=True)
        merged = pull == "MERGED"
        closing = numbers if pull == "OPEN" else []
    else:
        # The lookup runs whatever step failed: a create can succeed on
        # GitHub and still exit nonzero or print no URL.
        numbers = sorted(set(lookup_train_prs(train, branch)) | ({known} if known else set()))
        closing = numbers
    for number in closing:
        close_pr(train.guard, "https://github.com/%s/pull/%d" % (train.slug, number), abort_comment(train, reason, []))
    delete_branch(train, branch, then)
    recorded = numbers[0] if len(numbers) == 1 else 0
    if recorded and "train_pr" not in train.doc:
        train.doc["train_pr"] = recorded
        train.doc["train_url"] = "https://github.com/%s/pull/%d" % (train.slug, recorded)
    train.doc["state"] = "aborted"
    train.doc["abort_reason"] = reason
    train.doc["aborted_at"] = _now()
    if not abort_record(train, recorded, reason, 0, merged=merged):
        return None
    release()
    return recorded


# ready: the READY flip and CI certification run in roll-land.sh --train,
# whose two reads of the train are `roll_land_train` below.


def ready(argv: list) -> int:
    parsed = parse_arguments(argv)
    if parsed is None or len(parsed[1]) != 1:
        print(USAGE, file=sys.stderr)
        return 2
    values, positional = parsed
    store, parent = gated_scratch(values["--receipts"], values["--scratch"])
    with operation(parent, positional[0]) as guard:
        train = Train(parent, positional[0], guard)
        return supervise_ready(train, store, train.slug)


def supervise_ready(train, store, repo):
    train.pending_problem(store)
    train.halted_problem(store)
    roll_land = beside("roll-land.sh")
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        # Its output and exit code are relayed as they are.
        result = _managed(["bash", roll_land, "--scratch", train.parent, "--repo", repo,
                           "--train", train.id, "--train-supervised", train.guard.handoff()], train.guard)
    except OSError as exc:
        refuse("train_ready_failed: %s could not start: %s" % (roll_land, exc))
    return result.returncode


def ready_parent(scratch):
    try:
        return os.path.realpath(scratch, strict=True)
    except OSError as exc:
        refuse("train_not_open: --scratch %s: %s" % (scratch, exc.strerror or exc))


def open_train(parent, train_id, repo, guard):
    train = Train(parent, train_id, guard)
    # roll-land.sh --train takes no --receipts: the store `scripts/review run` writes.
    train.pending_problem(os.path.join(parent, "receipts"))
    train.halted_problem(os.path.join(parent, "receipts"))
    if repo.casefold() != train.slug.casefold():
        refuse("train_repo_mismatch: --repo %s; train %s is for %s" % (repo, train.id, train.slug))
    return train


def head_tree(train: Train, git_dir: str, head: str) -> str:
    """`head` fetched exactly; its tree must be the train's final tree. Returns its ref."""
    ref = _reread("train_fetch_failed: ", _fetch_exact, git_dir, train.repository, head, "head")
    tree = _git_oid(git_dir, "rev-parse", "%s^{tree}" % ref)
    if tree != train.doc["final_tree"]:
        refuse("train_head_tree_mismatch: #%d head=%s tree=%s expected=%s"
               % (train.doc["train_pr"], head, tree, train.doc["final_tree"]))
    return ref


def ready_view(train: Train) -> tuple:
    """(draft, head) of the train pull request, read now.

    It must be open, on the train's own branch and base, and its head's tree
    must be the final tree; any head with that tree passes.
    """
    number = train.doc["train_pr"]
    view = gh_json("train_pr_unreadable", "pr", "view", str(number), "--repo", train.slug,
                   "--json", "state,isDraft,headRefOid,headRefName,baseRefName")
    if not isinstance(view, dict):
        refuse("train_pr_unreadable: #%d: not a pull request view" % number)
    if view.get("state") != "OPEN":
        refuse("train_pr_not_open: #%d state=%r" % (number, view.get("state")))
    branch = train.own_branch()
    if view.get("headRefName") != branch:
        refuse("train_branch_not_ours: #%d has head branch %r; the train's branch is %s"
               % (number, view.get("headRefName"), branch))
    if view.get("baseRefName") != train.doc["base"]:
        refuse("train_pr_not_open: #%d is based on %r; the train lands on %s"
               % (number, view.get("baseRefName"), train.doc["base"]))
    draft, head = view.get("isDraft"), view.get("headRefOid")
    if not isinstance(draft, bool) or not isinstance(head, str) or SHA.fullmatch(head) is None:
        refuse("train_pr_unreadable: #%d isDraft=%r headRefOid=%r" % (number, draft, head))
    with tempfile.TemporaryDirectory(prefix="train-pr-ready-") as root:
        head_tree(train, proof_clone(root), head)
    return draft, head


def ready_second(slug: str, number: int) -> tuple:
    """(time, text) of the newest ready_for_review event, to the second.

    It must be after the newest convert_to_draft event, also to the second.
    """
    endpoint = "repos/%s/issues/%d/timeline?per_page=100" % (slug, number)
    pages = gh_json("train_ready_event_unreadable", "api", "--paginate", "--slurp", endpoint)
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        refuse("train_ready_event_unreadable: %s returned no page list" % endpoint)
    newest = {}
    for page in pages:
        for event in page:
            kind = event.get("event") if isinstance(event, dict) else None
            if kind not in ("ready_for_review", "convert_to_draft"):
                continue
            text = event.get("created_at")
            stamp = _reread("train_ready_event_unreadable: ", _time, "e", text,
                            "%s.created_at" % kind).replace(microsecond=0)
            if kind not in newest or stamp > newest[kind][0]:
                newest[kind] = (stamp, text)
    if "ready_for_review" not in newest:
        refuse("train_ready_event_missing: #%d has no ready_for_review event" % number)
    if "convert_to_draft" in newest and not newest["ready_for_review"][0] > newest["convert_to_draft"][0]:
        refuse("train_ready_event_stale: #%d was converted to draft at %s, not before its newest "
               "ready_for_review at %s" % (number, newest["convert_to_draft"][1], newest["ready_for_review"][1]))
    return newest["ready_for_review"]


def judged_failures(slug: str, run: dict, required: dict) -> list:
    """The jobs that keep a completed run from certifying, each by name.

    The jobs are read one by one, as `merge-pr.sh --train` reads the train run
    at L5 (`post_ready_runs_green`): for a workflow `required` maps to a job
    set, each of those jobs must be present and `success` (its admitting step
    too) and any other job `success` or `skipped`; for any other workflow
    every job must be `success`. The run's own conclusion must also be
    `success` (L5 reads it too); when no job explains a run that concluded
    otherwise, it is named as `(run conclusion <conclusion>)`.
    """
    jobs = paged("train_runs_unreadable", "repos/%s/actions/runs/%d/jobs?per_page=100" % (slug, run["id"]),
                 "jobs")
    if not jobs:
        return ["(no jobs)"]
    path = run.get("path")
    names = required.get(path) if isinstance(path, str) else None
    listed = [job.get("name") for job in jobs]
    failed = ["%s (missing)" % name for name in sorted(names or {}) if name not in listed]
    for job in jobs:
        name = job.get("name")
        if names is None or not isinstance(name, str) or name in names:
            allowed = ("success",)
        else:
            allowed = ("success", "skipped")
        if job.get("conclusion") not in allowed:
            failed.append(name if isinstance(name, str) and name else "<unnamed>")
    for name, step in sorted((names or {}).items()):
        if step is not None and name in listed:
            try:
                _admission_step_gate(run["id"], jobs, name, step)
            except Refusal:
                failed.append("%s (step %s)" % (name, step))
    if not failed and run.get("conclusion") != "success":
        failed.append("(run conclusion %s)" % run.get("conclusion"))
    return failed


def certify(train: Train, head: str) -> int:
    """The train certificate on `head`: TRAIN-ASK, TRAIN-RED or train_ci_pending on stdout.

    Before the red pass, a cancelled counting run that a later success of the
    same workflow path on `head` supersedes (superseded_cancelled, after
    runs_on checked every run's id and head, under the binding of the
    train's own branch and repository) is named on a `roll-land:
    superseded:` line on stderr and dropped, once head_branch_problem proves
    the branch is the train pull request's alone (read only then; when it
    is not, a `roll-land: supersession unproved:` line names why and nothing
    is dropped). Every other counting run is judged as before, so a
    cancelled run no bound success supersedes is still TRAIN-RED.
    """
    doc = train.doc
    number = doc["train_pr"]
    with tempfile.TemporaryDirectory(prefix="train-pr-ready-") as root:
        git_dir = proof_clone(root)
        ref = head_tree(train, git_dir, head)
        main_ref = _reread("train_fetch_failed: ", _fetch_exact, git_dir, train.repository, doc["main"], "main")
        union = set(doc["union"]) | _reread("train_proof_failed: ", _name_set, "train", git_dir, main_ref, ref)
        expected = _reread("train_workflows_unreadable: ", expected_workflows, git_dir, ref, sorted(union), doc["base"])
        required = _required_jobs_at(git_dir, ref)
    if not expected:
        refuse("train_no_expected_workflows: no workflow at %s runs on the train's paths" % head)
    if expected != doc["expected_workflows"]:
        refuse("train_expected_workflows_mismatch: %s selects %s; the manifest records %s"
               % (head, workflow_names(expected), workflow_names(doc["expected_workflows"])))
    ready_at, ready_text = ready_second(train.slug, number)

    counting, not_counted = [], []
    for run in runs_on(train.slug, head, "train_runs_unreadable"):
        created = _reread("train_runs_unreadable: ", _time, "e", run.get("created_at"),
                          "run %d created_at" % run["id"])
        # A run counts only when created after READY's second: a run in that
        # second may have started before the flip.
        if created.replace(microsecond=0) <= ready_at:
            not_counted.append(str(run["id"]))
            continue
        counting.append((created, run))
    counting.sort(key=lambda item: item[0], reverse=True)
    if not_counted:
        print("roll-land: not counted: run %s on %s, created at or before READY %s"
              % (", ".join(not_counted), head, ready_text), file=sys.stderr)
    branch = train.own_branch()
    superseded = superseded_cancelled([run for _, run in counting], (branch, train.slug))
    if superseded:
        problem = _reread("train_runs_unreadable: ", head_branch_problem, train.slug, number, branch,
                          train.slug, ready_at)
        if problem is not None:
            sys.stderr.write("roll-land: " + UNPROVED_NOTE % (branch, problem))
            superseded = []
    for run, by in superseded:
        sys.stderr.write("roll-land: " + SUPERSEDED_NOTE % (run["id"], by["id"], run["path"], head))
    counting = [(created, run) for created, run in counting if not any(run is gone for gone, _ in superseded)]

    red = []
    for _, run in counting:
        if run["status"] == "completed":
            failed = judged_failures(train.slug, run, required)
            if failed:
                red.append((run["id"], failed))
    if red:
        for run_id, failed in red:
            print("TRAIN-RED: train#%d run=%d jobs=%s" % (number, run_id, ",".join(failed)))
        return READY_RED

    newest = {}
    for _, run in counting:
        newest.setdefault(run.get("path"), run)
    missing = [doc["expected_workflows"][path] for path in sorted(expected) if path not in newest]
    running = ["%s (run %d)" % (run.get("name") or run.get("path") or "<unnamed>", run["id"])
               for _, run in counting if run["status"] != "completed"]
    if missing or running:
        parts = []
        if missing:
            parts.append("no run created after READY %s for %s" % (ready_text, ", ".join(missing)))
        if running:
            parts.append("not finished: %s" % ", ".join(running))
        print("train_ci_pending: train#%d head=%s %s" % (number, head, "; ".join(parts)))
        return READY_PENDING

    # The last read before the ask: still open, ready, at the certified head.
    draft, final_head = ready_view(train)
    if draft:
        refuse("train_pr_draft: #%d was converted to draft during certification" % number)
    if final_head != head:
        refuse("train_head_changed: #%d is at %s, not %s, the head certified" % (number, final_head, head))
    for path in sorted(expected):
        print("TRAIN-ASK: %s train#%d head=%s tree=%s run=%d (%s)"
              % (train.slug, number, head, doc["final_tree"], newest[path]["id"], expected[path]))
    return 0


def roll_land_train(argv: list) -> int:
    """roll-land.sh --train's reads of the train, `view` and `certify`.

        supervise <scratch> <train id> <repo>
        view <scratch> <train id> <repo> <handoff>
        flip <scratch> <train id> <repo> <handoff> <train pr>
        certify <scratch> <train id> <repo> <handoff> <head>

    `view` prints the draft flag (true or false), the head and the train pull
    request's number, tab-separated.

    A refusal is `refuse: <reason>` on stderr, exit 2, except
    `train_ready_event_missing`: GitHub's timeline can lag the READY flip
    by seconds, so it is pending, `pending: <reason>; ...; run ready
    again` on stderr, exit 75 (READY_PENDING).
    """
    try:
        if len(argv) == 4 and argv[0] == "supervise":
            parent = ready_parent(argv[1])
            with operation(parent, argv[2]) as guard:
                train = open_train(parent, argv[2], argv[3], guard)
                return supervise_ready(train, os.path.join(parent, "receipts"), argv[3])
        if len(argv) >= 4 and argv[0] in ("view", "flip", "certify"):
            parent = ready_parent(argv[1])
            with operation(parent, argv[2], inherited=argv[4] if len(argv) > 4 else "") as guard:
                train = open_train(parent, argv[2], argv[3], guard)
                if len(argv) == 5 and argv[0] == "view":
                    draft, head = ready_view(train)
                    print("%s\t%s\t%d" % ("true" if draft else "false", head, train.doc["train_pr"]))
                    return 0
                if len(argv) == 6 and argv[0] == "flip" and argv[5] == str(train.doc["train_pr"]):
                    result = _managed(["gh", "pr", "ready", argv[5], "--repo", argv[3]], guard)
                    return 7 if result.returncode else 0
                if len(argv) == 6 and argv[0] == "certify" and SHA.fullmatch(argv[5]):
                    return certify(train, argv[5])
        refuse("roll_land_train_usage: supervise|view|flip|certify <scratch> <train id> <repo> [handoff ...]")
    except Refusal as refusal:
        if str(refusal).startswith("train_ready_event_missing:"):
            print("pending: %s; GitHub's timeline can lag the READY flip: run ready again" % refusal,
                  file=sys.stderr)
            return READY_PENDING
        print("refuse: %s" % refusal, file=sys.stderr)
    except Exception as exc:  # an unexpected failure is a refusal, never a pass
        print("refuse: train_internal_error: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
    return 2


COMMANDS = {"form": form, "land": land, "close": close, "abort": abort, "ready": ready}


def main(argv: list) -> int:
    if not argv or argv[0] not in COMMANDS:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        return COMMANDS[argv[0]](argv[1:])
    except Refusal as refusal:
        print("train-pr: refused: %s" % refusal, file=sys.stderr)
        return 2
    except Exception as exc:  # an unexpected failure is a refusal, never a pass
        print("train-pr: refused: train_internal_error: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
