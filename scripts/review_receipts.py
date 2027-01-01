#!/usr/bin/env python3
"""Read the review receipts in the review runner's receipt store.

This is the one receipt reader for the two commands the reviews gate:

  scripts/merge-pr.sh               merges a pull request at a pinned head
  scripts/apply-reviewed-patch.sh   applies a reviewed patch to a worktree

A third, read-only caller decides only whether a pull request may go READY:
`scripts/roll-land.sh` runs `review_receipts.py ready <sha> <store> <pr number>
--repo OWNER/REPO` on the head it read from GitHub just before the flip, with
the repository it read that head from, and flips only on exit 0
(`ready_check`).

Pass both commands the store `scripts/review run` wrote, `<scratch>/receipts`,
never a copy or a hand-built one. The runner writes each `review-run.json`
into that store and appends the sha256 of the receipt's exact bytes and its
path in the store to `<scratch>/receipts/review-run.index`.

The reader checks only what it can observe. It refuses a store that
overlaps, in either direction and compared by file identity, a
lane-writable root it can name: a hand-back directory, a git tree or git
directory, a lane's home folder, a root in a `lane-roots.tsv` or a write root in a
`*.settings.json` beside the store or beside any ancestor of it, or (for the
two gated commands) a temp root in `receipt-temp-roots.txt`, its own
`$TMPDIR` or `tempfile.gettempdir()`, or a write root Claude Code's sandbox
grants every Claude lane outside its settings files, listed home-relative in
`receipt-sandbox-roots.txt` under its own home directory. It refuses a store
that is a symlink, is owned by another user or is writable by others, a
receipt or index with a second link, and any receipt whose bytes the index
does not name. A filesystem or parse failure refuses by name; nothing is
skipped because it could not be read.

Keep the store in the runner's own scratch, out of every folder a lane may
write: a folder its effective Claude settings grant, its temp folder, its home
folder and its own scratch. Run a builder under filesystem confinement.

The store also holds `reviewed-heads.log`, the append-only log merge-pr.sh
writes before every merge call (`reviewed-head-record` below) and
`reviewed-head` reads. It is the store's own file, at the one path derived
from the store (its strict realpath joined with that basename), so the store
check above covers it, the review runner's lane deny on the store covers it
as it covers the receipts, and every walk of the store skips it as it skips
any file whose name does not end `.json`. The placement rule above holds for
the log as it holds for the receipts.

A lane that ran but gave no countable verdict leaves a receipt whose verdict
is `unparseable` (its output held no well-formed review block) or `crashed`
(it exited non-zero or left a result the runner could not read). On the
pinned head either refuses by name, `receipt_not_approved`, and no waiver
line lifts it. A seat may record its own reading of an `unparseable` receipt
with `scripts/review adjudicate`, which writes `<dir>-adjudicated/review-run.json`
beside it and leaves the original in place; `adjudications()` checks it
against the original's bytes, and it then counts as that lane's receipt in
the original's place. An adjudicated change request is refused like a
failed run, and a `crashed` receipt cannot be adjudicated.

A carried entry the fix delta settled is recorded in a settled sibling,
`<dir>-settled/review-run.json`, beside the original (and beside its
adjudication, when one exists). `settlements()` re-derives it against its
source's bytes, and every reader then reads it in the original's place. A
probed block's lane-probe record names two settle turns, its raising
family's and, as `second`, the other family's, each answering `Settle:
fixed` with red non-zero and green zero; a harden's names one turn. A
quoted block's quote record holds the raising family's answer and region;
the writer requires both confirmations, not replayed here. An open quote
aborts publication. A probed claim answered `Settle: open`, or a block the
other family's lane did not answer fixed (`disagree`), is recorded in the
sibling's `settle_open`, and its entry stays carried and counted. A store
with no sibling reads as before.

`divergence()` reads whether a pull request's review rounds diverged (rules
B, C and D over its indexed receipts). `scripts/review diverged` prints it,
and `scripts/review run` refuses a round past the cap on a diverged pull
request. A seat lifts rule D with `scripts/review waive-divergence`, which
writes `divergence/pr-<n>-waiver.json` in the store. Every receipt walk
skips a file at `divergence/pr-<digits>-waiver.json`, whichever pull request
it names, since one store holds many pull requests' waivers; any other name
under `divergence/` still refuses. Only `divergence()` reads a waiver, and
only the read pull request's own file. A pull request is its repository and
its number together: `divergence()` skips a receipt whose `pr_repo` names
another repository (compared case-folded), and refuses
`divergence_receipt_repo_unknown` on a receipt with its number whose
`pr_repo` is missing, empty or not a string: such a receipt cannot be
placed, and counting it could remove a block residual from rule B. A
waiver lifts D only when its `pr_repo`, `pr` and `round` all match. The
merge and apply gates never
read the verdict or the waiver.

The receipts are held to the same rules: two families (one Claude, one GPT)
on the pinned head, each receipt complete, with a known open BUG count. At
merge only, one family is enough when every changed path is docs-tier, every
path matches `RECORD_ONLY_DOC_PATTERNS` (or, in the foundry repository
only, `FOUNDRY_RECORD_ONLY_DOC_PATTERNS`), and every counted receipt has an
explicit tier; the apply path still requires both families. That sole
family must be Claude: one Claude-family review at merge, then one GPT-family
batch pass at session close over every logged one-family merge attempt.
The second one-family case is the Sol refusal pair (owner election of
2026-11-20, for pull requests whose Sol review the provider refuses under
its policy, until the owner changes it). When the store's Sol record for
the pinned head is two cyber_policy refusals, the original brief's run and
then the rephrased brief's run (one crashed receipt in a `pr-N-sol-rR`
directory whose refusal record passes `sol_refusal_problem`), there is no
GPT-family receipt on that head and every Claude-family receipt is tiered
and has no open BUG, the fresh-context Claude review is the whole gate:
`receipt_gate` returns `sol_refused`, and only when the pull request body
carries, on a visible line, exactly the line `sol_refused_line` derives
from that record. No waiver line is read for it. merge-pr.sh accepts it
on its direct path only; its unrelated-update fallback and --train refuse
it. Every other gate (CI on the head, the pinned head) is unchanged. The
merge path also has one
stale-head exception: one earlier head may supply both
families only when `unrelated_update_check` proves conditions (a)-(e), including
the same receipt, tier and waiver rules. Receipts carry from that approved head
A to the head H only when the reviewed change is unchanged and every commit
between them is mechanical. (A) Tree-equal: in condition (d)'s first-parent
walk from H to A, a commit with exactly one parent whose tree equals that
parent's tree (an empty commit, such as a READY marker) is accepted and the
walk goes on to that parent, so any chain of empty commits before or after
update merges carries; a single-parent commit whose tree differs, a root commit
or an octopus refuses. Every other commit is a two-parent update merge whose
second parent is an ancestor of the base and whose tree equals
`git merge-tree --write-tree` of its parents (a conflict, which merge-tree
reports by exiting 1, refuses). (B) Hunk-disjoint: a base update that
touches a PR path (condition (c)'s overlap) carries only when (b)'s verbatim
patch-id is equal, every update merge in the walk is conflict-free, and the
PR's change is the reviewed one on every PR path. A shared path is one in both
the PR's change merge-base(A)..A and the base's change
merge-base(A)..merge-base(H). On each shared path the three zero-context
diffs merge-base(A)..A (the PR's hunks), merge-base(A)..merge-base(H) (the
base's hunks) and merge-base(H)..H (the PR's hunks after the update), each
`git diff -U0 --no-renames --no-ext-diff --no-textconv` limited to that path,
must each be one in-place change of a regular text file (no added, deleted,
renamed or copied file, no mode change, no binary patch, no symlink or
submodule entry) whose hunk headers parse as `@@ -S[,N] +S[,N] @@` with
decimal S and N (git's function-context text after the closing `@@` is
ignored). No PR hunk may overlap a base hunk, touch it, or sit with zero
unchanged base lines between them; two insertions at one point, or an
insertion at an edge of the other's range, count as touching. The PR's hunks
before and after the update must pair one to one, in order, with equal
removed and added line counts and byte-equal removed and added lines (git's
no-newline marker included), and each hunk after the update must start where
the base's own hunks wholly before it moved it: its approved start plus their
net line delta. Every other PR path (old and new rename paths included) keeps
the byte comparison: the path-limited diffs merge-base(A)..A and
merge-base(H)..H over those paths (`git diff --binary --no-renames
--no-ext-diff --no-textconv`) are the same bytes, a text file's `index` line
compared by its mode only, since its blob ids change whenever the base changed
the file. Anything else refuses under (c), naming the overlap and the path and
rule that failed. (b)'s patch-id keeps git's default three lines of context,
so a base hunk within three lines of a PR hunk changes it and refuses under
(b) before (B) is read: an accepted, fail-closed limit. Only git objects
fetched by exact OID are read for (A) and (B); no receipt field or pull
request text widens them. Under (B), condition (e)'s CI is the gate for the
combined tree (accepted by the owner). Condition (e) reads every
run on the head, whenever it was created (owner decision 2026-11-23: one green
full-tier run on the exact head certifies it, and READY plays no part; only
the train certificate's L5 and L6 keep the created-after-READY window,
`ready_window`). Each run is certifying, neutral (a cheap-tier run: it
succeeded with a required job skipped, and neither certifies nor refuses), in
flight or red, as post_ready_runs_green states; every red or in-flight run
refuses, and every workflow with a run needs a certifying one. A run that a
later run of the same workflow on the head supersedes is named on stderr and
not judged. Two kinds of run are superseded: a cancelled
run that a later success supersedes (superseded_cancelled), and a completed
run that either succeeded with at least one job skipped and every other job
successful, or concluded skipped with at least one job and every job skipped,
which a later success with at least one job and every job successful supersedes
(superseded_skipped). A run with any job that failed, was cancelled or reached
any conclusion other than success or skipped is never superseded, and the superseding run is
itself judged unless a later run supersedes it in turn. In a chain (a
cancelled run C superseded by a success S with a skipped job, and S by a
later full success S2) C and S are dropped; the last run, S2, is always
judged. Supersession needs a binding: the caller names the pull
request's head branch and head_branch_problem proves that branch is this pull
request's alone; both runs are pull_request runs of that branch in this
repository, with the same workflow path and head, and the superseding run was
created after the run it supersedes (by created_at, then by run id within one
second). A cancelled run must also be its first
attempt, and its success created while it was alive. A caller with no binding
supersedes nothing. The unrelated-update fallback binds the head branch the
pull request's identity read (PR_IDENTITY_QUERY's headRefName) names; when
that read fails it binds nothing, says why (UNBOUND_NOTE) and never refuses
for it. The train path passes no binding. In a certifying run of a long-suite
workflow every job the review runner treats as required (long_suite_required_jobs,
read at the head, and the job LONG_SUITE_ADMISSION names, whose admitting step
succeeded too) succeeded while any other job succeeded or was skipped; a run
whose required jobs cannot be resolved needs every job to have succeeded; and
every workflow the pull request's own paths select at the head for its base
branch (`expected_workflows`: each workflow file's `on.pull_request` trigger,
selected when its `branches` / `branches-ignore` filter admits the base, its
`types` include an event that fires before merge, its `paths`, read with
pattern_match's grammar, no `paths` meaning every pull request, match a
changed path, and its `paths-ignore`, read with ignore_match's grammar, does
not match every path of a non-empty changed-path list, each rename's previous
name included) has such a run, or it refuses `e workflow <name> has no run on
<sha>`; a workflow file it cannot read exactly refuses
`workflow_paths_unreadable: <path>`, and so do `paths` and `paths-ignore`
together and a `paths-ignore` pattern outside _paths_ignore_readable's
grammar. `paths-ignore` drops a workflow only where GitHub certainly skips
it: a reading wider than GitHub's would stop demanding a run GitHub makes.
In a repository with no workflow file at the head (`.github/workflows`
absent from the fetched head's tree, or a directory holding no `*.yml` or
`*.yaml` file; owner decision 2026-11-03) there is no run to read, so
condition (e) is met instead by the pull request's current files having
the same tree entries (byte-identical blobs) at the approved head and the
head, and by a clean `git merge-tree --write-tree` of the head and the base
OID (`_no_workflow_ci_gate`); the accept line names it `e-noci`. A
repository with any workflow file keeps condition (e) as above.
The approved head may also be a single-family docs approval: the nearest
first-parent head whose receipts are all Claude-family, taken only when
the pull request's current files pass `single_family_docs` for its
repository, and held to `receipt_gate` at that head on those files (the
direct gate's own one-family exception) before (a)-(e) run unchanged; its
accept line ends ` single_family_docs`.
The approved head may also be a carry head H whose fix chain touched a
path the carried family reviewed, which the carry refuses as
`receipt_carry_forward_reviewed_file_touched` (LBR1). The delta carry
(REVIEW-GATE-DOCS-DELTA1, TOC1) lifts that one refusal, and only when every
clause holds: (1) the re-review at H is Claude-family and the carried
approval at A GPT-family, never the reverse; (2) that re-review is round 2
or later, round_order enforced, and A is strictly older than H; (3) A and
the re-review's previous-round head lie on the first-parent chain, older
than H; (4) the carried receipt is a clean approval at A's scope; (5) no
other GPT-family receipt of the pull request has a higher round than the
carried one, has no round, or reviewed a first-parent head newer than A;
(6) the pull request's own files are docs or code tier, never guard; (7)
over the union of every single-parent fix commit's name set in A..H
(`--no-renames`, old and new paths), either `diff_tier` of the union is
docs (`carry_delta=docs`), or every path passes test_only_path_problem and
no file at H but the module itself, of any type and in any folder (a
`tests` folder included, so a helper, conftest.py, __init__.py or another
test module naming it refuses), names the module's stem as a word
(`git grep -w -F`; `carry_delta=tests`); a mixed union refuses; (8)
every entry of H's tree and of the tree `git merge-tree --write-tree`
makes of H and the base OID this check's state read binds
has mode 100644 or 100755 (`git ls-tree -r -z`), so a symlink, a submodule
or any other mode refuses, and so does a conflicted or failed merge-tree;
(9) the re-review's previous-round Claude receipt is itself a clean
approval at A. Clauses 2 and 4 are the carry's own candidate checks. Any
read failure, unknown mode, grep error, missing receipt field or
classification refusal withholds the carry: the LBR1 refusal then stands,
followed by ` (carry_delta withheld: clause <N>: <why>)`. A base update
merge that touches a reviewed path keeps LBR1's own refusal. Conditions
(a)-(e) then run unchanged, and the accept line ends ` carry_delta=docs
carried=<A>` or ` carry_delta=tests carried=<A>`, never together with
` single_family_docs`. The merge-tree reads the base OID of the gate's last
state read; `diff_tier` counts every `*.md` file as docs, and the root file
named exactly `LICENSE` (DOCS_PATTERNS).
`post_ready_runs_green` is condition (e), shared with the train reader. The apply path has no exception and
adds one rule: every receipt on the head must name the patch's sha256 in
`reviewed_patch_sha256`.

A receipt that carries `severity_rubric` (v2) also lists its BUGs in
`findings`, each with the cell `cell()` gave it (block, harden or nit), the
earlier rounds' harden findings in `hardened_carried`, and the count of each
cell in `cells`; `open_bugs` is the block count. Every one of those fields is
shape-checked and every count is checked against the entries. A rubric
change request needs at least one finding: one whose findings are all nits
has `open_bugs` 0 and needs no line at merge, and one with no finding at
all is contradictory. A round 2 or
later receipt may also name, in `resolved_carried`, the carried findings its
lane confirmed fixed (`resolved_keys`); only a carried finding named there at
its exact file, line and description stops being carried, and a missing or
malformed list resolves nothing. A BUG the runner
could not read the tags of is a block entry with `cell_reason` `untagged` or
`tag_invalid` and null tag words: it is an open BUG like any other block, and
the open-BUG refusal names it. A Minor note is an entry too, with null tag
words: a nit with `cell_reason` `minor-note` (its weight null or well formed;
an exact weight group wrapped in one backtick pair ends the note as the bare
group does), or, when it carried a tag opener, a block `tag_invalid` entry
read like any
other. A receipt
without `severity_rubric` is a legacy receipt, read as before. At merge a
block finding needs a waiver line, and every distinct harden finding (this
round's and the carried ones not resolved, deduplicated across receipts) needs
its own `Hardening: <path>:<line> — <ticket>[ (alias <ALIAS>)]` line in the PR
body (the alias is checked for its shape only), whose ticket
is never the pull request being merged (`#<number>`, or `<owner>/<repo>#<number>`
naming its repository in any case); a waiver never
satisfies a harden finding and a Hardening line never lifts a block. The
apply path reads its Hardening lines from its `--hardening` arguments, each
`<path>:<line> — <ticket>`, as the Hardening lines of a body, by the same
refuse_self_hardening and refuse_unhardened, after its block check. That
block check reads the pull request's body only when every block entry of
every receipt with an open BUG was carried from an earlier round and names a
file and a line; each such block is lifted only by a visible owner Waiver line
naming its exact path and line (owner_waivers). A block raised on the round
under review is never lifted there, and waiver_line, the merge gate's reader,
is a separate reader.

Every counted receipt must also reach the review tier the change's own files
need (`diff_tier` over the pull request's file list at merge, over the
patch's paths at apply). A receipt with no `tier` is a legacy receipt and
reads as docs; a `tier` that is not one of the three words refuses. A tiered
receipt must come from its family's lane (`claude-empirical`, or `sol` or
the fallback lane), be served by the model its tier and lane name in `TIERS` and
`MODELS`, carry an effort (Claude) or thinking (GPT) word at least as high as
its tier's, and, at merge, name in `changed_files_sha256` the digest of the
very file list the gate read. That list and the runner's are one source,
GitHub's comparison of the pull request's base commit and head commit
(`COMPARE_FILES_JQ`), read with one canonicalisation (`pr_file_paths`, then
`files_digest`), so an unchanged pull request's receipt names the gate's
digest.

A tiered `sol` or fallback-lane receipt must also have been requested as its
lane's pin: `requested_model` exactly `MODELS[lane]`, the id the runner reads
from `MODELS` and writes there. The one exception is the lane's own previous
pin in `RETIRED_MODELS`: a receipt served by that pin and requested exactly as
it still counts while the gate's clock (`gate_now`, UTC) is strictly before
the entry's sunset, so a pull request reviewed before the switch stays
mergeable until then (`lane_model_refusal`). A lane's entry never counts a
receipt of another lane. Receipts carry no recording time, so the bound is the
sunset, never a receipt's age; a sunset that does not parse refuses.

A tiered Claude receipt goes through the same reader. It counts when served by
its tier's pin in `TIERS`. The one exception is that tier's own previous pin in
`RETIRED_CLAUDE_MODELS`: served by it, requested exactly as it, and read while
the gate's clock is strictly before the entry's sunset. A tier's entry never
counts a receipt of another tier. A Claude receipt with no `tier` that was
served by any previous pin in that table counts only before that entry's
sunset too, whatever it requested.

A reviewed patch is applied only one way, `STRICT_APPLY` below: the apply
command uses it on the worktree, and `scripts/review` uses it to check that a
committed head is its base plus exactly the patch a round reviewed.

Before the apply command changes the worktree, `patched_tree_gate` builds
the head plus the patch in a scratch clone (`materialise_tree`, the patch
applied with --index) and runs the `PATCH_GATE` text checks the patch's
paths select (`run_gate_rows`). Only the checkers pinned in the table run,
restored from the head, with `python3 -I`, pytest's conftest and ini files
off, git hooks off and an environment of PATH, LC_ALL, a scratch HOME and
PYTHONDONTWRITEBYTECODE; a patch that touches a pin refuses. Any failed
check, missing checker, scratch failure or check past its budget refuses
by name.

One store holds the receipts of every pull request the runner reviewed. A
receipt for another pull request is skipped, never counted as current or
stale, only when its `pr` is a pull request number and it sits in the
runner's own `pr-<that number>-<lane>-r<round>` directory. Any other `pr`
that is not the gated number refuses the store by name, so a mislabeled
receipt cannot hide. A design receipt `scripts/review run --diff` wrote is
skipped the same way, never counted, only when its `pr` is null and it sits
directly under the store in a `diff-<lane>-r<round>` or row-keyed
`diff-<row>-<lane>-r<round>` directory or that directory's `-adjudicated` or
`-reparsed` sibling (diff_receipt). Receipts
carry no repository field: a receipt with the same number from another
repository is bound off by `reviewed_head`, which must equal the pinned
commit to count.

The review tier a change needs comes from its own files. `diff_tier` turns a
file list into `docs`, `code` or `guard` (any path a `GUARD_PATTERNS` entry
covers makes it guard; any path no `DOCS_PATTERNS` entry covers makes it at
least code), and `TIERS` with `MODELS` name the model, effort and thinking
each tier and lane runs at. `scripts/review` reads both. `pr_file_paths` reads
GitHub's file list (fetched with `COMPARE_FILES_JQ`) and `numstat_paths` a patch's
forward and reverse `git apply --numstat`; both count a renamed file by its
old and new path, and both refuse a rename out of the guard set. A file list
is named by `files_digest`, the sha256 of its sorted, NUL-terminated paths.
`DOCS_PATTERNS` reads only a `*.md` file and the root file named exactly
`LICENSE` as docs; a `.txt` file of any name, `LICENSE.txt`, `LICENSE.py` and
a `LICENSE` below the root are at least code.
The records wrapper/helpers, merge entry, store-free prover and entire
`skills/_lib/review_gate/` tree, its loader, vendor checkers and review-gate pin
require guard-tier review too.

The guard inventory requires `guard-paths.json` and the folder `guard-paths.d`
at the root above this script's resolved location, independent of the working
directory. Each file is a UTF-8 JSON object with exactly `version` (integer 1,
not Boolean) and `patterns` (a nonempty list of nonempty, non-whitespace
relative path patterns). The folder must be a real directory. Names starting
with a dot are skipped; every other entry is a regular file named `<part>.json`
for a part in `_GUARD_PART_SIGNALS`. A part's file is required when anything
sits at one of that part's directories, and each of its patterns lies inside
one of them. Casefolded duplicates, across the static patterns, the root file
and the part files, refuse. The inventory is the static patterns, the root
file, then the part files in part-name order. It is loaded once at import; any
read or validation failure raises `Refusal`, or prints that named refusal and
exits 2 when run as a command.
`guard-path-examples.json` is independent test data, never a production input.

The merge gate reads the pull request's state through one GraphQL query,
`PR_STATE_QUERY` (default branch, head, base name and OID, state, draft flag,
body, changedFiles), twice. Read 1 comes first, then the file list the
receipts are checked against: the comparison `compare/<baseRefOid>...<headRefOid>`
of read 1's two OIDs (`compare_endpoint`), refused when it reaches
`COMPARE_FILES_CAP` (`compare_files_capped`) or lists other than changedFiles
files (`pr_files_count_mismatch`); the base must be the repository's default
branch. Then a second list of the same comparison, then read 2, the last read before the merge
call. Read 2 must equal read 1 on every field (`STATE_FIELDS`), the second
list must hash like the first, and the whole gate (state, receipts, waiver)
must pass again on read 2, the second list and a fresh read of the store.
GitHub's merge call takes an expected head and no expected base, so a base
retarget, a default-branch change, a main move or a body edit that lands
after read 2 and before GitHub merges is not seen: the final read narrows
that window but cannot close it.

The `store` command is the common first boundary for both gated commands. It takes no pull request input: it checks the store's place and permissions, the temp roots, the Claude sandbox write roots, the index, and every receipt file against the index (its link count and the sha256 of its bytes at its path). The head, pull request, tier, verdict and family rules remain in `merge` and `recheck`.

Run as:

  review_receipts.py store <store>
      Checks the common receipt-store boundary and prints `ok`.
  review_receipts.py compare <owner> <repo>
      stdin: read 1. Prints the comparison's endpoint,
      `repos/<owner>/<repo>/compare/<baseRefOid>...<headRefOid>`.
  review_receipts.py merge <sha> <store> <pr number> --files PATH \\
      --owner OWNER --repo REPO
      stdin: read 1 (the PR_STATE_QUERY response). PATH holds the
      `gh api --jq COMPARE_FILES_JQ <endpoint>` file list. Prints
      `ok base=<default branch> base_oid=<oid> files_sha256=<digest>`,
      followed by `single_family_docs` on the Claude-receipt docs
      exception, or by `sol_refused` on the Sol refusal pair.
  review_receipts.py recheck <sha> <store> <pr number> --files PATH \\
      --state1 PATH --files-sha256 HEX --owner OWNER --repo REPO
      stdin: read 2. --files is the second list, --state1 holds read 1's
      exact bytes and HEX is the digest `merge` printed. Prints `ok`, or
      `ok single_family_docs` or `ok sol_refused` on those exceptions.
  review_receipts.py sol-refused-line <sha> <store> <pr number> --repo OWNER/REPO
      Prints the pull request body line `sol_refused_line` derives from the
      store's Sol refusal pair on <sha>; roll-land.sh writes it into the
      body before its READY flip when `ready` ends ` sol_refused`. Refuses
      sol_refused_line_unavailable when no counted pair names <sha>.
  review_receipts.py unrelated <sha> <store> <pr number> --files PATH \
      --owner OWNER --repo REPO [--approved-head SHA] [--without-ci]
      stdin: the PR state. Checks stale-head conditions (a)-(e), with rule (A)
      (empty single-parent commits carry) in (d) and rule (B) (a base update
      touching a PR path carries when every update merge is conflict-free,
      on each shared path the PR's and the base's zero-context hunks neither
      overlap nor touch and the PR's hunks keep their lines at the places the
      base's own line shifts explain, and the diff over the PR's other paths
      is byte-identical; a base hunk within three lines of a PR hunk still
      refuses under (b), whose patch-id keeps git's default context) in (c);
      the optional approved head binds a recheck to the first check's
      selected receipt head.
      --without-ci checks (a)-(d) only and prints `conditions=a,b,c,d`, which
      merge-pr.sh never accepts: scripts/review asks it whether a round on an
      update-branch head is redundant before the head's CI has finished.
      --train MANIFEST also checks (a)-(d) only and prints
      `conditions=a,b,c,d,train`, which merge-pr.sh accepts only with --train,
      where `train` below proves the certificate that replaces (e).
      Otherwise it prints `conditions=a,b,c,d,e`, or `conditions=a,b,c,d,e-noci`
      when the head has no workflow file and (e) is read as unchanged pull
      request files and a clean merge-tree of the head and the base. The
      line ends ` single_family_docs` when the approved head is a
      single-family docs approval, or ` carry_delta=docs carried=<A>` or
      ` carry_delta=tests carried=<A>` when it is a delta carry of the GPT
      approval at A (never both). With --without-ci the pull request may
      still be a draft: that line is never a merge proof, and roll-land.sh
      reads it before its READY flip.
  review_receipts.py identity
      stdin: the PR_IDENTITY_QUERY response. Prints `ok`, or refuses
      train_pr_never_merges for a merge train's own pull request (head branch
      `train/...` or label `train`), or pr_identity_unreadable.
  review_receipts.py train <sha> <store> <pr number> --manifest PATH \
      --owner OWNER --repo REPO --approved SHA [--single-family-docs]
      stdin: the final state read. --approved is the head merge-pr.sh's
      final receipt gate approved (the merged head for a direct `ok`, else
      the approved head of its `ok unrelated` line), and
      --single-family-docs is given exactly when that gate's approval was
      single-family docs; without --approved, or with one that is not 40
      lowercase hex, it is a usage error. Proves one merge-train member's
      certificate, L1-L7 (`train_check`): the manifest, its place in the
      train scratch (the parent of its home store, which passes the store
      check; a record without the `receipts` keys is unreadable) and
      its lock, the store the manifest records for the member (the store
      given must be it), the member, head and turn; main where
      the previous landing left it; no failed run on a landed member; the
      head's tree and update shape; the train pull request open, ready, its
      head's tree the final tree, its head commit's `Train-Stores:` trailer
      binding the member to the store given and to the approval the
      manifest records for it, and its `Train-Home-Store:` trailer binding
      the manifest's home store; a member reviewed outside the
      home store that the gate approved single-family docs refuses, and so does an
      approval other than the one the train recorded; the train's
      post-READY runs green
      from every workflow the train's paths select; the member's own
      post-READY runs green the same way and none failed on its update head;
      MERGEABLE. Prints
      `ok train train_pr=<T> member=<i>/<N> reviewed=<A> head=<sha> tree=<E>`.
  review_receipts.py train-landing <sha> <store> <pr number> --manifest PATH
      Re-reads the manifest, the member's recorded store and its turn, and
      sets `state: landing`.
  review_receipts.py train-landed <sha> <store> <pr number> --manifest PATH \
      --owner OWNER --repo REPO
      After the merge (L8), on one read of the base tip: its tree must be
      the member's predicted tree and its one parent the tip the member
      landed on. Prints `ok landed=<tip> tree=<tree>` and records that same
      tip in the manifest and the train scratch's trains.log, or prints the
      halt reason, sets `state: halted` and exits 5.
  review_receipts.py train-unconfirmed <sha> <store> <pr number> \
      --manifest PATH --owner OWNER --repo REPO --stage STAGE
      After the merge call, when MERGED was not confirmed (STAGE is
      train_merge_call_failed, train_merge_unconfirmed,
      train_merge_not_merged or train_landed_interrupted): when GitHub reads
      the pull request MERGED, runs train-landed's L8 (one read of the base
      tip: the predicted tree and, as its one parent, the tip the member
      landed on) and prints its line; otherwise sets `state: halted` with
      `<STAGE> member=<i> pr=#<N>: <detail>` as halt_reason, appends one
      trains.log line, prints the reason and exits 5.

  review_receipts.py reviewed-head-record <store> --repo OWNER/REPO \\
      --pr N --head SHA --approved SHA --path direct|unrelated|train
      merge-pr.sh's writer, run before its merge call. Checks the record's
      grammar before anything is opened (reviewed_head_record_invalid:
      <field>; a `direct` record's approved head must be its head), runs the
      gated store check (its refusals pass through unchanged), and refuses
      a log that is a symlink, is not a regular file, has a second link, is
      not the caller's or is group or other writable
      (reviewed_head_log_unsafe: <check>). Then, holding an exclusive flock
      on the log, it appends one record under a fresh attempt id
      (secrets.token_hex(16)), after a newline when the log's last byte is
      not one, and fsyncs the log and then the store directory. Prints
      `ok attempt=<id>`, or refuses reviewed_head_log_unwritable: <why>.
      Nothing ever rewrites or removes a record.
  review_receipts.py reviewed-head <store> <PR URL>
      The reader. Runs the gated store check, reads the pull request's
      state, headRefOid and mergeCommit {oid message} from GitHub itself
      (REVIEWED_HEAD_QUERY) and needs it MERGED. The attempt id is the
      first line of the merge commit's body (the message after its first
      blank line; the subject before it is the pull request's title and is
      never read) when that line is exactly `Merge-Attempt: <32 hex>`. A
      first body line that starts `Merge-Attempt:` but is not exactly that
      refuses reviewed_head_attempt_malformed; any other first line, or no
      body, prints `reviewed_head_none: <merge commit> has no
      Merge-Attempt line` and exits 3. Then exactly one record in the log
      must carry the id, naming the URL's repository (compared exactly),
      its number and GitHub's headRefOid. A record is one whole line that
      its LF ends, so a last line with no LF is a torn tail; a line that
      does not parse is skipped unless it holds the id, and then refuses
      reviewed_head_record_malformed. Prints `ok reviewed_head
      repo=<o>/<n> pr=<N> head=<S> approved=<A> path=<p> attempt=<id>
      merge_commit=<oid>`. It takes no head, never infers the approved
      head from the merged one and writes nothing, so a rerun after any
      stop re-derives the same answer from GitHub and the log. The
      attempt id is the one the merge script wrote as the squash body;
      confirm by hand a merge made any other way than merge-pr.sh.

OWNER and REPO name the pull request's repository: a Hardening line whose
ticket is `OWNER/REPO#<pr number>` refuses like `#<pr number>`.

Each exits 0 on success, or prints one refusal reason and exits 2;
`train-landed` and `train-unconfirmed` exit 5 when the train halts, and
`reviewed-head` exits 3 when the merge commit names no attempt.
"""

from __future__ import annotations

import bisect
import collections
import errno
import fcntl
import functools
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.parse
from collections import namedtuple
from datetime import datetime, timezone


class Refusal(Exception):
    """A receipt (or the pull request) does not allow the gated command."""


def refuse(reason: str) -> None:
    raise Refusal(reason)


def named_failures(fn):
    """Refuse by name on any filesystem or parse error that escapes `fn`.

    The callers catch only `Refusal`, so nothing the reader raises can end a
    gated command with a traceback.
    """

    @functools.wraps(fn)
    def checked(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (OSError, ValueError, UnicodeError) as exc:
            refuse("receipt_reader_failed: %s: %s" % (type(exc).__name__, exc))

    return checked


CLAUDE_MODEL = re.compile(r"^(anthropic/)?claude-[a-z0-9.-]+$")
GPT_MODEL = re.compile(r"^(openai-codex/|openai/)?gpt-[a-z0-9.-]+$")
# The fallback lane's word, as stored receipts and their folder names spell it.
FALLBACK_LANE = "codex"
LANE_FAMILY = {"claude-empirical": "claude", "sol": "gpt", FALLBACK_LANE: "gpt"}
SHA256 = re.compile(r"[0-9a-f]{64}")
WAIVER = re.compile(r"^\s*waiver:\s+(\S+):([1-9][0-9]*)\s+—\s+\S.{18,}\S\s*$", re.IGNORECASE)
# A PR-body line that records the ticket for one harden finding. The ticket is
# a roadmap id (`EOR64`, `RV3`) or an issue or pull request (`#12`,
# `owner/repo#12`). One annotation may follow it, for a roadmap ticket headed
# under two ids: exactly one space, then `(alias <ALIAS>)` with one space after
# `alias` and the alias one token (a letter, then letters, digits or hyphens).
# Only whitespace may follow. The alias is checked for its shape and nothing
# else: group 3 is always the ticket, which is what every reader records.
HARDENING_TICKET = r"[A-Za-z][A-Za-z0-9-]*[0-9]+|(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#[1-9][0-9]*"
HARDENING_ALIAS = r"[A-Za-z][A-Za-z0-9-]*"
HARDENING = re.compile(
    r"^\s*hardening:\s+(\S+):([1-9][0-9]*)\s+—\s+(%s)(?: \(alias %s\))?\s*$"
    % (HARDENING_TICKET, HARDENING_ALIAS),
    re.IGNORECASE,
)
HARDENING_GRAMMAR = (
    "a hardening line reads: Hardening: <repo-relative-path>:<line> — <ticket>[ (alias <ALIAS>)]"
)
# Why a carried finding can need no line: a settle command of its lane named it
# in its receipt's `resolved_carried` (a verified settled sibling, settlements()).
# A blind round writes no settlement, so it confirms no fix.
HARDENING_RESOLVED = (
    "a carried finding needs none once a settle command of its lane names it fixed; "
    "a blind round confirms no fix"
)

# The review severity rubric. A BUG ends with the tags reach, breaks and
# evidence (scripts/review parses them); cell() turns them into the cell the
# receipt records. These tuples are the one home of the three vocabularies.
SEVERITY_RUBRIC = "v2"
REACH = ("lane", "concurrent", "user", "owner")
BREAKS = ("gate", "data", "avail", "docs", "evidence")
EVIDENCE = ("probed", "quoted", "read")
# Two optional clauses after evidence, in this order. fix says whether a block
# finding's fix is a missed branch or line under the row's stated rule (local)
# or a change of the extraction or decision rule (structural); weight is
# importance/effort/risk, each one of WEIGHT_WORDS. Neither changes the cell.
FIX = ("local", "structural")
WEIGHT_WORDS = ("h", "m", "l")
WEIGHT_KEYS = ("importance", "effort", "risk")
# How a round 2 or later finding was matched to its lane's previous receipt
# (reconcile): by its line shifted past the delta's earlier hunks
# (mapped-line), inside a hunk that rewrote the earlier finding's line
# (same-hunk), or inside another hunk of the same function (same-context).
MATCH_REASONS = ("mapped-line", "same-hunk", "same-context")
# The lines on each side of a hunk's range that still count as that hunk.
RECONCILE_WINDOW = 3
# Words left out of the description overlap that ranks two matches; text
# never matches on its own.
RECONCILE_STOPWORDS = frozenset(
    "the and that with this for from not are was its into has have any all one two when "
    "then than out over only line lines file files code round finding findings probe "
    "probed".split()
)
# A finding's id: `<path>:<line>@<16 hex of the sha256 of its description>`.
FINDING_ID = re.compile(r"\S+:[1-9][0-9]*@[0-9a-f]{16}")
CELLS = ("block", "harden", "nit")
# The reasons a BUG whose tags could not be read is recorded under, always in
# the block cell with null tag words (scripts/review tag_findings).
UNPARSEABLE_REASONS = ("untagged", "tag_invalid")
# The reason a Minor note read as a nit is recorded under: always the nit
# cell, null tag words and no fix (scripts/review read_minor_note).
MINOR_NOTE_REASON = "minor-note"
# The reason a block finding is recorded under in the cell of the earlier
# harden or nit entry it re-raises, when its lane's tool-free follow-up
# answered `Reconcile: same` (scripts/review reconcile_follow_ups). The merge
# gate re-derives it from the store (repeat_problem).
REPEAT_REASON = "repeat_untouched"
CELL_REASONS = (
    None, "guard-file", "unprobed", "unlocated", MINOR_NOTE_REASON, REPEAT_REASON,
) + UNPARSEABLE_REASONS
# Per round, a runner asks its lane at most RECONCILE_FOLLOW_UPS tool-free
# follow-ups (a block finding matched to an earlier harden or nit entry).
# Past the cap the finding stays a block.
RECONCILE_FOLLOW_UPS = 3
# The reach ranks the demotion compares (owner < lane < user = concurrent): a
# re-raise at a higher reach than its earlier entry is never demoted.
REACH_RANK = {"owner": 0, "lane": 1, "user": 2, "concurrent": 2}
# The one line a follow-up answers with, as its output's last non-blank line,
# written once: `Reconcile: same` or `Reconcile: worse — <how>`. Only
# trailing whitespace may follow. <how> is at least ANSWER_HOW_MIN characters
# and does not start with whitespace; only the second answer needs one. No
# other answer line exists: no runner turn settles a carried block.
RECONCILE_ANSWERS = ("same", "worse")
ANSWER_LINES = {
    "Reconcile": re.compile(r"Reconcile: (?:(?P<bare>same)|(?P<explained>worse) \u2014 (?P<how>.*))"),
}
ANSWER_HOW_MIN = 20
# A Minor note's terminal weight group, as scripts/review read_minor_note
# reads it: the suffix from the note's last `[`, and only the exact form is a
# weight; or the exact form wrapped in one backtick pair ending the note, with
# no backtick before the opening one (NOTE_WEIGHT_WRAPPED), read as the bare
# form. The merge gate re-reads a minor-note entry's weight with them.
NOTE_WEIGHT_CANDIDATE = re.compile(r"\[weight:[^\[\]]*\]")
NOTE_WEIGHT_EXACT = re.compile(r"\[weight: ([hml])/([hml])/([hml])\]")
NOTE_WEIGHT_WRAPPED = re.compile(r"(?<!`)`(\[weight: [hml]/[hml]/[hml]\])`\Z")
# reach x breaks, before cell()'s three adjustments.
CELL_TABLE = {
    "lane": {"gate": "block", "data": "block", "avail": "harden", "docs": "nit", "evidence": "harden"},
    "concurrent": {"gate": "block", "data": "block", "avail": "harden", "docs": "nit", "evidence": "harden"},
    "user": {"gate": "block", "data": "block", "avail": "harden", "docs": "nit", "evidence": "harden"},
    "owner": {"gate": "block", "data": "harden", "avail": "harden", "docs": "nit", "evidence": "harden"},
}
RECEIPT = "review-run.json"
INDEX = "review-run.index"
# The D waivers seats write beside the receipts (scripts/review
# waive-divergence). Every receipt walk skips a store-relative path that this
# pattern matches in full (fullmatch: anchored at both ends, ASCII digits only,
# exactly one directory level), whichever pull request it names: one store
# holds many pull requests' waivers. Every other file under `divergence/` is
# read as the walk reads any file. Only divergence() reads a waiver, and only
# the read pull request's own file (read_divergence_waiver).
DIVERGENCE_DIRECTORY = "divergence"
DIVERGENCE_WAIVER = re.compile(r"divergence/pr-[0-9]+-waiver\.json")
DIVERGENCE_WAIVER_KEYS = ("rule", "pr", "round", "reason", "by", "at")
# The waiver's repository, `pr_repo`: the case-folded `owner/repo` of the pull
# request it was written for. waive-divergence always writes it; a waiver
# without it is in the grammar but lifts nothing.
DIVERGENCE_WAIVER_REPO = re.compile(r"[a-z0-9_.-]+/[a-z0-9_.-]+")
DIVERGENCE_REASON_MIN = 20
DIVERGENCE_WAIVER_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
# Rule B fires at this many distinct roots among a round's block residuals.
DIVERGENCE_ROOTS = 2
# Rule D fires only at a block count of at least this (1 -> 1 does not fire).
DIVERGENCE_COUNT_FLOOR = 2
LANE_ROOTS = "lane-roots.tsv"
# lane_roots.py's registry header; a test holds the two equal.
LANE_ROOTS_HEADER = "path\trepo\tbranch\tcreated_at"
LANE_SETTINGS = ".settings.json"
# Beside this file: the platform temp roots a gated command refuses a store in.
TEMP_ROOTS_FILE = "receipt-temp-roots.txt"
# Beside this file: the write roots Claude Code's sandbox grants every Claude
# lane, relative to the home directory, that a gated command refuses a store in.
SANDBOX_ROOTS_FILE = "receipt-sandbox-roots.txt"
# Beside this file: unconditional lane-writable directory basenames. The file
# belongs to the adapters part; it may be missing only where that part is
# absent (_lane_folders).
LANE_FOLDERS_FILE = "receipt-lane-folders.txt"
# The two signals that the adapters part is present, read only when the
# lane-folders file is missing: an entry of this name beside this file, and a
# `parts` value of this word in the parts map at the tree root.
ADAPTERS_ENTRY = "adapters"
ADAPTERS_PART = "adapters"
LAYERS_MAP = "layers.json"
PR_NUMBER = re.compile(r"[1-9][0-9]*")
PR_DIRECTORY = re.compile(r"^pr-([1-9][0-9]*)-")
# A path that is not there; any other failure to read it refuses.
ABSENT = (errno.ENOENT, errno.ENOTDIR)

# The model, effort and thinking each review tier runs at, per lane. The Claude
# lane passes `claude` and `claude_effort`; the Sol lane passes its word as
# lane-launch's <thinking>; the fallback lane passes its word as
# `-c model_reasoning_effort=`. The GPT models are the same at every tier.
TIERS = {
    "docs": {"claude": "claude-sonnet-5-6", "claude_effort": "medium", "sol": "low", FALLBACK_LANE: "low"},
    "code": {"claude": "claude-sonnet-5-6", "claude_effort": "high", "sol": "high", FALLBACK_LANE: "high"},
    "guard": {"claude": "claude-opus-5-6", "claude_effort": "high", "sol": "xhigh", FALLBACK_LANE: "high"},
}
MODELS = {"sol": "openai-codex/gpt-6.1-sol", "codex": "gpt-6.1-sol"}
# Each GPT lane's previous pin and the UTC instant its receipts stop counting.
# An empty table is the steady state between pin moves. Until a sunset the
# tier check also counts a receipt of that lane a pre-switch runner wrote on
# the previous pin: served by it and requested exactly as it
# (lane_model_refusal). A lane reads only its own entry. Receipts carry no
# recording time, so the bound is the sunset against the gate's own clock
# (gate_now), never a receipt's age. Keep the table and its reader even when
# empty.
RETIRED_MODELS = {}
# The one UTC instant at which every previous Claude pin below stops counting.
# A past date on purpose: there is no transition window, so no receipt on a
# previous Claude pin counts.
CLAUDE_PREVIOUS_SUNSET = "2000-01-01T04:59:59Z"
# Each review tier's previous Claude pin and its sunset, read by the same
# lane_model_refusal under the same rule. It is keyed by tier because the
# Claude pin is. An entry past its sunset counts nothing. Keep it: a receipt
# with no `tier` is refused for its model only while the model has an entry
# here (refuse_below_tier), so deleting one counts those receipts again.
RETIRED_CLAUDE_MODELS = {
    "docs": ("claude-sonnet-5-5", CLAUDE_PREVIOUS_SUNSET),
    "code": ("claude-sonnet-5-5", CLAUDE_PREVIOUS_SUNSET),
    "guard": ("claude-opus-5-5", CLAUDE_PREVIOUS_SUNSET),
}
# The one form a sunset takes: an ISO-8601 UTC instant to the second, trailing Z.
SUNSET = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
TIER_RANK = {"docs": 0, "code": 1, "guard": 2}
# `auto` has no rank, so it never meets a tier's word.
THINKING_RANK = {"off": 0, "minimal": 1, "low": 2, "medium": 3, "high": 4, "xhigh": 5, "max": 6}

# A change touching any of these needs a guard-tier review. A pattern is matched
# segment by segment, casefolded (see pattern_match): `**` is zero or more whole
# segments, and any other segment is an fnmatch pattern for exactly one segment.
# The table lives in guard-paths.json and in one file per part under
# guard-paths.d, one pattern per line, and is joined after this code-side floor:
# the reader, its entry and authority data stay guard tier even when
# configurable patterns disappear.
_STATIC_GUARD_PATTERNS = (
    "scripts/review",
    "scripts/review_receipts.py",
    "scripts/receipt-lane-folders.txt",
    "guard-paths.json",
    "guard-path-examples.json",
    "guard-paths.d/**",
    "guard-path-examples.d/**",
)

# Each part that keeps its own patterns, and the directories that show the part
# is there. Every pattern in a part's file lies inside one of that part's
# directories, so a tree that has none of them holds no file those patterns
# could match, and the file may be left out only then.
_GUARD_PART_SIGNALS = {
    "adapters": ("integrations", "scripts/adapters", "scripts/unattended"),
    "jobs": ("jobs",),
    "seats": ("skills/launch-seat", "skills/orchestrate/references/seat-cards"),
}


def _read_guard_file(path: str, seen: dict) -> list:
    """One guard file's patterns; `seen` maps each casefolded pattern already taken to its place."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except FileNotFoundError as exc:
        refuse("guard_paths_missing: %s: %s" % (path, exc))
    except OSError as exc:
        refuse("guard_paths_unreadable: %s: %s" % (path, exc))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        refuse("guard_paths_not_utf8: %s: %s" % (path, exc))
    duplicate_keys = []

    def keep_pairs(pairs):
        keys = [key for key, _ in pairs]
        duplicate_keys.extend(key for index, key in enumerate(keys) if key in keys[:index])
        return dict(pairs)

    try:
        policy = json.loads(text, object_pairs_hook=keep_pairs)
    except ValueError as exc:
        refuse("guard_paths_not_json: %s: %s" % (path, exc))
    if duplicate_keys:
        refuse("guard_paths_type_invalid: %s: duplicate key %a" % (path, duplicate_keys[0]))
    if (not isinstance(policy, dict) or set(policy) != {"version", "patterns"}
            or not isinstance(policy["patterns"], list)):
        refuse("guard_paths_type_invalid: %s: expected exactly version and patterns, with a pattern list" % path)
    if type(policy["version"]) is not int or policy["version"] != 1:
        refuse("guard_paths_version_invalid: %s: expected integer version 1" % path)
    patterns = policy["patterns"]
    if not patterns:
        refuse("guard_paths_empty: %s: patterns must not be empty" % path)
    for index, pattern in enumerate(patterns):
        if not isinstance(pattern, str):
            refuse("guard_paths_pattern_type_invalid: %s: pattern %d is not a string" % (path, index))
        if not pattern.strip():
            refuse("guard_paths_pattern_empty: %s: pattern %d is empty or whitespace" % (path, index))
        # A pattern that can never match a repository path would narrow the
        # guard set without a word: ASCII only, no whitespace, no backslash, no
        # leading slash, and no empty, `.` or `..` segment (as path_problem).
        if (not pattern.isascii() or any(char.isspace() or char == "\\" for char in pattern)
                or pattern.startswith("/")
                or any(segment in ("", ".", "..") for segment in pattern.split("/"))):
            refuse("guard_paths_pattern_grammar: %s: pattern %d %a is not a relative ASCII path"
                   " pattern without whitespace, backslash, or empty, . or .. segment" % (path, index, pattern))
        folded = pattern.casefold()
        if folded in seen:
            refuse("guard_paths_duplicate: %s: pattern %d duplicates %r, held by %s"
                   % (path, index, pattern, seen[folded]))
        seen[folded] = "%s pattern %d" % (path, index)
    return patterns


def _guard_signal_present(root: str, signal: str) -> bool:
    """Whether anything sits at `signal` under `root`, names compared casefolded.

    A directory, a file or a symlink (dangling or not) counts. A level that
    cannot be listed for any reason but absence counts too: the refusing side.
    """
    levels = [root]
    for segment in signal.split("/"):
        wanted = segment.casefold()
        found = []
        for level in levels:
            try:
                names = os.listdir(level)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                return True
            found.extend(os.path.join(level, name) for name in names if name.casefold() == wanted)
        levels = found
    return bool(levels)


def _guard_pattern_inside(pattern: str, directories: tuple) -> bool:
    """Whether every path `pattern` can match lies in one of `directories`.

    Read from the segments before the first wildcard segment, casefolded as
    matching is.
    """
    literal = []
    for segment in pattern.split("/"):
        if any(char in segment for char in "*?["):
            break
        literal.append(segment.casefold())
    prefix = "/".join(literal)
    return any(
        prefix == directory.casefold() or prefix.startswith(directory.casefold() + "/")
        for directory in directories
    )


def _load_guard_patterns(parts: dict = _GUARD_PART_SIGNALS) -> tuple:
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    seen = {pattern.casefold(): "the code-held floor" for pattern in _STATIC_GUARD_PATTERNS}
    patterns = list(_read_guard_file(os.path.join(root, "guard-paths.json"), seen))
    folder = os.path.join(root, "guard-paths.d")
    try:
        mode = os.lstat(folder).st_mode
    except FileNotFoundError as exc:
        refuse("guard_paths_dir_missing: %s: %s" % (folder, exc))
    except OSError as exc:
        refuse("guard_paths_dir_unreadable: %s: %s" % (folder, exc))
    if not stat.S_ISDIR(mode):
        refuse("guard_paths_dir_invalid: %s: not a real directory" % folder)
    try:
        names = sorted(os.listdir(folder))
    except OSError as exc:
        refuse("guard_paths_dir_unreadable: %s: %s" % (folder, exc))
    known = {part + ".json": part for part in parts}
    held = {}
    for name in names:
        if name.startswith("."):
            continue
        if name not in known:
            refuse("guard_paths_entry_unknown: %s: not <part>.json for a known part, in %s"
                   % (name.encode("unicode_escape").decode("ascii"), folder))
        path = os.path.join(folder, name)
        try:
            entry_mode = os.lstat(path).st_mode
        except OSError as exc:
            refuse("guard_paths_unreadable: %s: %s" % (path, exc))
        if not stat.S_ISREG(entry_mode):
            refuse("guard_paths_entry_invalid: %s: not a regular file" % path)
        held[known[name]] = path
    for part in sorted(parts):
        if part not in held:
            for signal in parts[part]:
                if _guard_signal_present(root, signal):
                    refuse("guard_paths_fragment_missing: %s (%s exists)" % (part, signal))
            continue
        fragment = _read_guard_file(held[part], seen)
        for index, pattern in enumerate(fragment):
            if not _guard_pattern_inside(pattern, parts[part]):
                refuse("guard_paths_fragment_outside_part: %s pattern %d %s" % (part, index, pattern))
        patterns.extend(fragment)
    return tuple(patterns)


try:
    GUARD_PATTERNS = _STATIC_GUARD_PATTERNS + _load_guard_patterns()
except Refusal as refusal:
    if __name__ != "__main__":
        raise
    print(refusal)
    sys.exit(2)


# The reviewed-patch gate (materialise_tree, run_gate_rows, patched_tree_gate):
# the cheap text checks CI runs that a patch to authority text can trip, run
# on the reviewed head plus the patch in a scratch clone before any door lets
# the patch go further. One row per check: `selectors` are the patch paths
# that select it (pattern_match, casefolded; `**` selects every patch),
# `pins` the applicable files restored from the head after the apply (the
# only code that runs: a patch touching one refuses), `argv` the command run
# with cwd = the scratch tree (GATE_TREE is replaced by its path), and `suite` the path a CI
# step's command names for the same check. `strict_apply` has no program: the
# apply itself is the check. A change to this table is a reviewed guard change.
GATE_TREE = "{tree}"
GATE_ALWAYS = ("**",)
PATCH_GATE = (
    ("strict_apply", GATE_ALWAYS, (), None, None),
    (
        "layers",
        GATE_ALWAYS,
        ("scripts/check-layers.py",),
        ("python3", "-I", "scripts/check-layers.py", "--root", GATE_TREE),
        "scripts/check-layers.py",
    ),
    (
        "core_standards_names",
        ("skills/_lib/standards/**",),
        ("scripts/tests/test_core_standards_names.py",),
        (
            "python3", "-I", "-m", "pytest", "-q", "--noconftest", "-c", "/dev/null",
            "-p", "no:cacheprovider", "--import-mode=importlib",
            "scripts/tests/test_core_standards_names.py",
        ),
        "scripts/tests/test_core_standards_names.py",
    ),
    (
        "skill_descriptions",
        ("**/SKILL.md",),
        (".github/scripts/check_skill_descriptions.py",),
        ("python3", "-I", ".github/scripts/check_skill_descriptions.py"),
        ".github/scripts/check_skill_descriptions.py",
    ),
    (
        "agent_frontmatter",
        ("agents/**",),
        (".github/scripts/check_agent_frontmatter.py",),
        ("python3", "-I", ".github/scripts/check_agent_frontmatter.py", "agents"),
        ".github/scripts/check_agent_frontmatter.py",
    ),
    (
        "effort_pins",
        ("skills/**", "integrations/**", "jobs/**"),
        (".github/scripts/check_effort_pins.py",),
        (
            "python3", "-I", ".github/scripts/check_effort_pins.py",
            "skills", "integrations", "jobs", "--require-invocations",
        ),
        ".github/scripts/check_effort_pins.py",
    ),
)
# Each check's time budget, in seconds.
PATCH_GATE_TIMEOUT = 120
# A change whose every path one of these covers needs only a docs-tier review:
# a `*.md` file at any depth, or the root file named exactly `LICENSE`. They
# match case-sensitively. Every other path is at least code: a `.txt` file of
# any name (code reads them as test fixtures, suite inventories and exclusion
# lists), `LICENSE.txt`, `LICENSE.py`, `LICENSE-tool.sh` and a `LICENSE` below
# the root.
DOCS_PATTERNS = ("**/*.md", "LICENSE")
# The only docs eligible for one-family merge receipts. Foundry keeps its
# roadmap, status and wave records under roadmaps/, admitted in any repository
# as before. Owner decision 2026-11-03: foundry's topics/ (topic notes) and
# inventory/ (inventories) count as record-only; standards/, decisions/ and
# overviews/ stay two-family. Those two folders are admitted only when the pull
# request's repository is exactly FOUNDRY_REPOSITORY (single_family_docs); in
# every other repository they keep two families. Toolkit instruction and
# authority surfaces live elsewhere, so none are admitted by these allow-lists.
# Each pattern is anchored at the repository root and matches case-sensitively,
# so `a/topics/x.md` and `topicsx/x.md` are not admitted. The docs-tier check
# remains independent: a non-doc under these paths still needs both families.
RECORD_ONLY_DOC_PATTERNS = ("roadmaps/**",)
FOUNDRY_RECORD_ONLY_DOC_PATTERNS = ("topics/**", "inventory/**")
FOUNDRY_REPOSITORY = "smithadifd/foundry"
# The Sol refusal pair (owner election of 2026-11-20). scripts/review writes the
# refusal record into a twice-refused Sol run's crashed receipt as `refusal`:
# exactly {schema, code, attempts}, one attempt per SOL_REFUSAL_BRIEFS entry,
# in that order, each with exactly SOL_REFUSAL_ATTEMPT_KEYS. Its failure reason
# begins `<SOL_REFUSED_TWICE>: code=<code>`. sol_refusal_problem holds a
# receipt to that grammar, and SOL_REFUSED_LINE is the body line a merge on it
# needs (sol_refused_line).
SOL_REFUSAL_SCHEMA = "sol-refusal/v1"
SOL_REFUSAL_CODE = "cyber_policy"
SOL_REFUSED_TWICE = "review_run_sol_refused_twice"
SOL_REFUSAL_BRIEFS = ("original", "rephrased")
SOL_REFUSAL_ATTEMPT_KEYS = frozenset(
    {"brief", "brief_path", "brief_sha256", "events_path", "events_sha256"}
)
SOL_REFUSAL_ELECTION = "2026-11-20"
SOL_REFUSED_LINE = (
    "Sol review refused twice: the provider refused the Sol review of head %s with code %s "
    "on the original brief (events sha256 %s) and again on the rephrased brief "
    "(events sha256 %s), so under the owner election of %s the fresh-context Claude "
    "review is the whole gate for this pull request."
)
# `gh api --jq COMPARE_FILES_JQ repos/<owner>/<repo>/compare/<base>...<head>`
# prints one JSON `[filename, previous_filename]` line per changed file of the
# comparison of two commits named by sha. GitHub lists at most
# `COMPARE_FILES_CAP` files of a comparison and does not say when it stopped.
# The review runner and the merge gate both read a pull request's files this
# way, so a receipt's `changed_files_sha256` is the gate's digest.
COMPARE_FILES_JQ = ".files[] | [.filename, .previous_filename] | tojson"
COMPARE_FILES_CAP = 300
# The merge gate's one state read, made twice (see the module docstring).
PR_STATE_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
    "{defaultBranchRef{name} pullRequest(number:$number){headRefOid baseRefName baseRefOid "
    "state isDraft body changedFiles}}}"
)
# The merge gate's one read of what makes a pull request a merge train's own
# (its head branch and labels): such a pull request never merges.
PR_IDENTITY_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
    "{pullRequest(number:$number){headRefName labels(first:100){totalCount nodes{name}}}}}"
)
# A train member's mergeability, read once before it lands (L7).
PR_MERGEABLE_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
    "{pullRequest(number:$number){mergeable}}}"
)
# Read 2 must equal read 1 on every field pr_state returns, each with its own
# refusal; a field pr_state gains needs a row here.
STATE_FIELDS = (
    ("default", "repo_default_branch_moved_before_merge: %s -> %s"),
    ("headRefOid", "pr_head_moved_before_merge: headRefOid %s -> %s"),
    ("baseRefName", "pr_base_moved_before_merge: baseRefName %s -> %s"),
    ("baseRefOid", "pr_base_moved_before_merge: baseRefOid %s -> %s"),
    ("state", "pr_state_moved_before_merge: state %s -> %s"),
    ("isDraft", "pr_draft_moved_before_merge: isDraft %s -> %s"),
    ("body", "pr_body_moved_before_merge: body sha256 %s -> %s"),
    ("changedFiles", "pr_files_moved_before_merge: changedFiles %s -> %s"),
)
OID = re.compile(r"[0-9a-f]{40}")
REPOSITORY_PART = re.compile(r"[A-Za-z0-9_.-]+")


def family(model):
    if not isinstance(model, str):
        return None
    if CLAUDE_MODEL.fullmatch(model):
        return "claude"
    if GPT_MODEL.fullmatch(model):
        return "gpt"
    return None


def is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def is_pr(value, number: int) -> bool:
    """Whether a receipt's `pr` field is exactly the integer `number`."""
    return isinstance(value, int) and not isinstance(value, bool) and value == number


def other_pr(value, relative: str, number: int) -> bool:
    """Whether a receipt is another pull request's, filed where the runner files it.

    True only when `pr` is an integer or a decimal string, names a number
    other than `number`, and the receipt's directory, directly under the
    store, is `pr-<that same number>-...`.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        named = value
    elif isinstance(value, str) and PR_NUMBER.fullmatch(value):
        named = int(value)
    else:
        return False
    if named == number:
        return False
    parts = relative.split("/")
    if len(parts) != 2:
        return False
    shaped = PR_DIRECTORY.match(parts[0])
    return shaped is not None and int(shaped.group(1)) == named


# The directories `scripts/review run --diff` files a design receipt in,
# directly under the store: diff-<row>-<lane>-r<round> (a run with --row),
# the legacy diff-<lane>-r<round> (a run without --row, and every pass
# written before design receipts were keyed by row), review adjudicate's
# `-adjudicated` sibling, review reparse's `-reparsed` sibling, or review
# settle's `-settled` sibling. The row is
# `[A-Za-z0-9][A-Za-z0-9._-]*`, the lane anchored before `-r<round>`.
DIFF_DIRECTORY = re.compile(
    r"diff-(?:[A-Za-z0-9][A-Za-z0-9._-]*-)?(?:%s)-r[1-9][0-9]*(?:-adjudicated|-reparsed|-settled)?" % "|".join(
        re.escape(lane) for lane in sorted(LANE_FAMILY, key=len, reverse=True)
    )
)


def diff_receipt(value, relative: str) -> bool:
    """Whether a receipt is a `--diff` design receipt, filed where the runner files it.

    True only when `pr` is None (JSON null) and the receipt's directory,
    directly under the store, is DIFF_DIRECTORY's whole name: a design pass
    names no pull request, so a pull request's merge never counts it.
    """
    if value is not None:
        return False
    parts = relative.split("/")
    if len(parts) != 2:
        return False
    return DIFF_DIRECTORY.fullmatch(parts[0]) is not None


def word_rank(value):
    """The rank of a thinking or effort word, or None when it is not a ranked word.

    Never raises: a value that is not a string (a list, a dict, a number) is
    simply not a ranked word.
    """
    if isinstance(value, str) and value in THINKING_RANK:
        return THINKING_RANK[value]
    return None


def served_matches(requested, served) -> bool:
    """Whether `served` is the model `requested` names.

    The provider prefix of `requested` is dropped; `served` may carry its
    family's provider prefix and a `-YYYYMMDD` date, nothing else.
    """
    if not isinstance(requested, str) or not isinstance(served, str):
        return False
    core = requested.rsplit("/", 1)[-1]
    if core.startswith("claude-"):
        prefix = r"(?:anthropic/)?"
    elif core.startswith("gpt-"):
        prefix = r"(?:openai-codex/|openai/)?"
    else:
        return False
    return re.fullmatch(prefix + re.escape(core) + r"(?:-[0-9]{8})?", served) is not None


def gate_now() -> datetime:
    """The gate's clock, in UTC: the only time the tier check's transition reads."""
    return datetime.now(timezone.utc)


def sunset_instant(text):
    """A previous pin's sunset as an aware UTC datetime, or None when it does not parse.

    Only `SUNSET`'s form parses. None is never read as open: the caller refuses.
    """
    if not isinstance(text, str) or SUNSET.fullmatch(text) is None:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def lane_model_refusal(lane: str, tier: str, served, requested):
    """Why a tiered receipt's models do not count for `lane` at `tier`, or None when they do.

    A GPT receipt counts when it is served by the lane's pin (`MODELS`) and
    requested exactly that pin; a Claude receipt when it is served by the
    tier's pin (`TIERS`). Otherwise a receipt counts only when all hold: the
    lane (`RETIRED_MODELS`) or, for Claude, the tier (`RETIRED_CLAUDE_MODELS`)
    has an entry, the receipt is served by that previous pin and requested
    exactly it, and the gate's clock is strictly before the entry's sunset.
    Every other receipt gets the reason it does not count.
    """
    if lane == "claude-empirical":
        pin = TIERS[tier]["claude"]
        if served_matches(pin, served):
            return None
        retired = RETIRED_CLAUDE_MODELS.get(tier)
        if retired is None:
            return "needs %s" % pin
        needs = "needs %s served, or the previous pin %s requested and served before %s"
    else:
        pin = MODELS[lane]
        if served_matches(pin, served) and requested == pin:
            return None
        retired = RETIRED_MODELS.get(lane)
        if retired is None:
            return "requested_model=%r, needs %s requested and served" % (requested, pin)
        needs = "needs %s requested and served, or the previous pin %s before %s"
    previous, sunset_text = retired
    if not (served_matches(previous, served) and requested == previous):
        return "requested_model=%r, %s" % (requested, needs % (pin, previous, sunset_text))
    sunset = sunset_instant(sunset_text)
    if sunset is None:
        return "requested_model=%r, the previous pin %s has a sunset %r that does not parse" % (
            requested, previous, sunset_text,
        )
    if not gate_now() < sunset:
        return "requested_model=%r, the previous pin %s stopped counting at its sunset %s" % (
            requested, previous, sunset_text,
        )
    return None


def path_problem(path):
    """Why `path` is not a repo-relative POSIX path, or None when it is one.

    Paths are never normalized: `./a`, `a//b`, `a/../b` and `/a` are refused,
    not rewritten.
    """
    if not isinstance(path, str):
        return "not a string"
    if not path:
        return "empty"
    if path.startswith("/"):
        return "absolute"
    if "\0" in path:
        return "contains NUL"
    for segment in path.split("/"):
        if segment in ("", ".", ".."):
            return "has a %r segment" % segment
    try:
        path.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        return "not encodable"
    return None


def pattern_match(pattern: str, path: str) -> bool:
    """Whether `pattern` covers `path`, segment by segment.

    A `**` segment matches zero or more whole segments; any other segment is
    `fnmatch.fnmatchcase` against exactly one path segment, so `*` never
    crosses `/`.
    """
    parts = path.split("/")
    # reached[j]: the pattern segments read so far match exactly parts[:j].
    reached = [True] + [False] * len(parts)
    for segment in pattern.split("/"):
        if segment == "**":
            seen = False
            spread = []
            for value in reached:
                seen = seen or value
                spread.append(seen)
            reached = spread
        else:
            reached = [False] + [
                reached[j] and fnmatch.fnmatchcase(parts[j], segment) for j in range(len(parts))
            ]
    return reached[len(parts)]


def ignore_match(pattern: str, path: str) -> bool:
    """Whether a `paths-ignore` pattern covers `path`, never wider than GitHub's filter.

    pattern_match, except that a trailing `**` segment after a prefix matches
    one or more segments: `prefix/**` is read as `prefix/*/**`, since GitHub's
    `docs/**` does not match a file named `docs`. A pattern that is exactly
    `**` matches every path, and a leading `**/` or middle `/**/` still
    matches zero segments (`**/README.md` matches `README.md`), as on GitHub.
    """
    if pattern != "**" and pattern.endswith("/**"):
        pattern = pattern[: -len("/**")] + "/*/**"
    return pattern_match(pattern, path)


def _guard_normalize(path: str) -> str:
    """POSIX lexical normalization, with an empty relative result left empty."""
    root = ""
    if path.startswith("/"):
        root = "//" if path.startswith("//") and not path.startswith("///") else "/"
    parts = []
    for segment in path.split("/"):
        if not segment or segment == ".":
            continue
        if segment == "..":
            if parts and parts[-1] != "..":
                parts.pop()
                continue
            if root:
                continue
        parts.append(segment)
    return root + "/".join(parts)


def guard_match(path: str) -> list:
    """Table entries covering either spelling, preserving all written matches."""
    folded = path.casefold()
    normalized = _guard_normalize(folded)
    matches = []
    for pattern in GUARD_PATTERNS:
        written = pattern.casefold()
        # A globstar is not a filesystem segment: do not collapse it or its parents.
        canonical = written if "**" in written.split("/") else _guard_normalize(written) or written
        if (
            pattern_match(written, folded)
            or pattern_match(written, normalized)
            or pattern_match(canonical, folded)
            or pattern_match(canonical, normalized)
        ):
            matches.append(pattern)
    return matches


def cell(reach, breaks, evidence, located, guard) -> tuple:
    """The cell of one tagged BUG and why it left the table's cell, as (cell, reason).

    `located` is whether the finding names a file and a line; `guard` is
    whether its file is in the guard set (guard_match), false when unlocated.
    The table's cell is adjusted in this order: a `breaks: evidence` finding on
    a guard file blocks (`guard-file`: the missing test is the merge gate's
    own evidence); a block read with neither a probe nor a quoted fact is
    hardened (`unprobed`); a harden finding with no locator blocks
    (`unlocated`: a Hardening line needs a path and a line). A nit is never
    adjusted. An unknown word refuses.
    """
    for key, value, words in (("reach", reach, REACH), ("breaks", breaks, BREAKS), ("evidence", evidence, EVIDENCE)):
        if not isinstance(value, str) or value not in words:
            refuse("cell_word_unknown: %s=%r" % (key, value))
    result = CELL_TABLE[reach][breaks]
    reason = None
    if breaks == "evidence" and guard:
        result, reason = "block", "guard-file"
    if evidence == "read" and result == "block":
        result, reason = "harden", "unprobed"
    if not located and result == "harden":
        result, reason = "block", "unlocated"
    return result, reason


def description_hex(description: str) -> str:
    return hashlib.sha256(description.encode("utf-8")).hexdigest()[:16]


def carried_id(entry):
    """A finding's id, `<path>:<line>@<16 hex>`, or None when it has no locator.

    The hex is the first 16 of the sha256 of the description, so the id names
    the finding's whole (file, line, description) identity. The runner and the
    merge gate both call this one definition.
    """
    if not isinstance(entry, dict):
        return None
    file = entry.get("file")
    line = entry.get("line")
    description = entry.get("description")
    if not isinstance(file, str) or not file or not is_count(line) or line < 1:
        return None
    if not isinstance(description, str) or any(character.isspace() for character in file):
        return None
    return "%s:%d@%s" % (file, line, description_hex(description))


def root_of(entry):
    """The id of the first raise of `entry`: its recorded `residual_root`, else its own id."""
    root = entry.get("residual_root") if isinstance(entry, dict) else None
    if isinstance(root, str) and FINDING_ID.fullmatch(root):
        return root
    return carried_id(entry)


def id_locator(ident):
    """The (path, line) an id names, or None when it is not an id."""
    if not isinstance(ident, str) or FINDING_ID.fullmatch(ident) is None:
        return None
    located, _, _ = ident.rpartition("@")
    path, _, line = located.rpartition(":")
    return path, int(line)


# The hunk header of `git diff --unified=0`: `@@ -a[,n] +b[,m] @@[ <context>]`.
# The context is git's function-name line, and it is optional.
RECONCILE_HUNK = re.compile(r"@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(?: (.*))?")
# The lines git may write between `diff --git` and the first hunk of a file.
RECONCILE_HEADER_LINES = (
    "index ",
    "new file mode ",
    "deleted file mode ",
    "old mode ",
    "new mode ",
    "Binary files ",
)
RECONCILE_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def diff_path(spelled: str):
    """A path as git spells it in a diff header, or None when it does not read as one.

    git quotes a path with special characters C-style (`"a\\tb"`, octal for
    each byte outside ASCII); a plain path is taken as written.
    """
    if not spelled.startswith('"'):
        return spelled
    if len(spelled) < 2 or not spelled.endswith('"'):
        return None
    body = spelled[1:-1]
    out = bytearray()
    index = 0
    while index < len(body):
        character = body[index]
        if character != "\\":
            if character == '"':
                return None
            out.extend(character.encode("utf-8"))
            index += 1
            continue
        following = body[index + 1:index + 2]
        if following in RECONCILE_ESCAPES:
            out.append(RECONCILE_ESCAPES[following])
            index += 2
        elif re.fullmatch(r"[0-7]{3}", body[index + 1:index + 4]):
            out.append(int(body[index + 1:index + 4], 8))
            index += 4
        else:
            return None
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return None


def parse_hunks(text: str) -> dict:
    """The hunks of a `git diff --no-renames --unified=0` text, by file.

    Each hunk is `{"pre": (a, n), "post": (b, m), "context": <str>}` from its
    header `@@ -a[,n] +b[,m] @@[ <context>]` (a missing count is 1, a missing
    context ""). A file the diff changes with no hunk (a mode change, a binary
    file) maps to []. The text must follow the diff's grammar exactly: each
    file opens with `diff --git`, its header lines are git's own, each hunk
    has exactly the `-` and `+` lines its header counts (`-` before `+`),
    and `\\ No newline at end of file` may follow either. Anything else
    refuses `reconcile_diff_unparseable: <file>`, the file being the one the
    bad line sits in (`-` before any file).
    """
    files = {}
    current = None
    names = {}
    state = "none"  # none | header | hunk | after
    minus = plus = 0

    def unparseable():
        refuse("reconcile_diff_unparseable: %s" % ("-" if current is None else current))

    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        if state == "hunk":
            if line.startswith("-") and minus > 0 and plus == hunk_plus:
                minus -= 1
            elif line.startswith("+") and plus > 0 and minus == 0:
                plus -= 1
            elif line.startswith("\\ "):
                pass
            else:
                unparseable()
            if minus == 0 and plus == 0:
                state = "after"
            continue
        if line.startswith("diff --git "):
            spelled = line[len("diff --git "):]
            current = None
            half = (len(spelled) - len("a/ b/")) // 2
            if spelled.startswith("a/") and spelled == "a/%s b/%s" % (spelled[2:2 + half], spelled[2:2 + half]):
                current = spelled[2:2 + half]
            elif spelled.startswith('"'):
                end = spelled.find('" ', 1)
                while end != -1 and spelled[end - 1] == "\\":
                    end = spelled.find('" ', end + 1)
                if end != -1:
                    old = diff_path(spelled[:end + 1])
                    if old is not None and old.startswith("a/"):
                        current = old[2:]
            names = {}
            if current is not None:
                files.setdefault(current, [])
            state = "header"
            continue
        if state == "none":
            unparseable()
        if line.startswith("\\ ") and state == "after":
            continue
        if state == "header" and line.startswith(("--- ", "+++ ")):
            side, spelled = line[:3], diff_path(line[4:])
            if spelled is None:
                unparseable()
            if spelled != "/dev/null":
                prefix = "a/" if side == "---" else "b/"
                if not spelled.startswith(prefix):
                    unparseable()
                names[side] = spelled[2:]
                named = names.get("+++") or names.get("---")
                if named is not None and named != current:
                    if current is not None and not files.get(current):
                        files.pop(current, None)
                    current = named
                    files.setdefault(current, [])
            continue
        if state == "header" and line.startswith(RECONCILE_HEADER_LINES):
            continue
        if line.startswith("@@") and state in ("header", "after"):
            if current is None:
                unparseable()
            header = RECONCILE_HUNK.fullmatch(line)
            if header is None:
                unparseable()
            a, n, b, m, context = header.groups()
            n = 1 if n is None else int(n)
            m = 1 if m is None else int(m)
            files[current].append(
                {"pre": (int(a), n), "post": (int(b), m), "context": (context or "").strip()}
            )
            minus, plus, hunk_plus = n, m, m
            state = "hunk" if n or m else "after"
            continue
        unparseable()
    if state == "hunk":
        unparseable()
    return files


def _span(start: int, count: int) -> tuple:
    """A hunk side's lines; a zero-count side is its insertion point."""
    return start, start + max(count, 1) - 1


def touching_hunks(line, hunks: list) -> list:
    """The hunks whose pre-image, widened by RECONCILE_WINDOW, holds `line`."""
    found = []
    for hunk in hunks:
        low, high = _span(*hunk["pre"])
        if low - RECONCILE_WINDOW <= line <= high + RECONCILE_WINDOW:
            found.append(hunk)
    return found


def mapped_line(line: int, hunks: list) -> int:
    """`line` moved past every hunk whose pre-image ends before it."""
    shift = 0
    for hunk in hunks:
        if _span(*hunk["pre"])[1] < line:
            shift += hunk["post"][1] - hunk["pre"][1]
    return line + shift


def reconcile_match(prior: dict, finding: dict, hunks: dict):
    """How `finding` matches the earlier `prior` entry, as (reason, touched), or None.

    Same file, and either the earlier line is not touched by the delta and
    the finding sits within RECONCILE_WINDOW of where that line moved
    (`mapped-line`), or it is touched and the finding sits in the post-image
    of a touching hunk widened by RECONCILE_WINDOW (`same-hunk`) or in the
    post-image of another hunk whose non-empty function context equals a
    touching hunk's (`same-context`). Text never matches.
    """
    file, line = prior.get("file"), prior.get("line")
    if not isinstance(file, str) or not is_count(line) or line < 1 or carried_id(prior) is None:
        return None
    if finding.get("file") != file or not is_count(finding.get("line")) or finding["line"] < 1:
        return None
    target = finding["line"]
    in_file = hunks.get(file, [])
    touching = touching_hunks(line, in_file)
    if not touching:
        if abs(target - mapped_line(line, in_file)) <= RECONCILE_WINDOW:
            return "mapped-line", False
        return None
    for hunk in touching:
        low, high = _span(*hunk["post"])
        if low - RECONCILE_WINDOW <= target <= high + RECONCILE_WINDOW:
            return "same-hunk", True
    contexts = {hunk["context"] for hunk in touching if hunk["context"]}
    for hunk in in_file:
        if hunk["context"] and hunk["context"] in contexts:
            low, high = _span(*hunk["post"])
            if low <= target <= high:
                return "same-context", True
    return None


def description_tokens(description) -> set:
    """The words two descriptions are ranked by: the tag group and locators left out,
    lowercase, three or more characters, no RECONCILE_STOPWORDS."""
    text = description if isinstance(description, str) else ""
    text = re.sub(r"\[\s*(?:reach|weight)\s*:[^\]]*\]\s*\.?\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\S+:[0-9]+(?:-[0-9]+)?", " ", text)
    return {
        word
        for word in re.split(r"[^a-z0-9]+", text.lower())
        if len(word) >= 3 and word not in RECONCILE_STOPWORDS
    }


def jaccard(first, second) -> float:
    """The token overlap of two descriptions, 0 to 1; it ranks matches and never makes one."""
    a, b = description_tokens(first), description_tokens(second)
    return len(a & b) / len(a | b) if a | b else 0.0


def answer_how_problem(how):
    """Why an answer's explanation is not one, or None: text of at least
    ANSWER_HOW_MIN characters on one line, its first and last not whitespace."""
    if not isinstance(how, str) or not how:
        return "no explanation"
    if how[0].isspace() or how[-1].isspace():
        return "explanation starts or ends with whitespace"
    if len(how.splitlines()) != 1:
        return "explanation spans lines"
    if len(how) < ANSWER_HOW_MIN:
        return "explanation under %d characters" % ANSWER_HOW_MIN
    return None


def read_answer(text, word: str) -> tuple:
    """A follow-up's answer, as (answer, how, reason).

    `word` is `Reconcile`, the one key of ANSWER_LINES. The answer is the
    output's last non-blank line, less trailing whitespace, and no other line
    may name `<word>:` in any case. On success `reason` is None and `how` the
    explanation (None for the bare answer); otherwise the answer and `how` are
    None and `reason` names the near miss.
    """
    if not isinstance(text, str):
        return None, None, "no answer"
    lines = text.splitlines()
    nonblank = [line for line in lines if line.strip()]
    if not nonblank:
        return None, None, "no answer"
    marker = word.casefold() + ":"
    named = sum(1 for line in lines if marker in line.casefold())
    if named != 1:
        return None, None, "%d %s lines" % (named, word)
    last = nonblank[-1].rstrip()
    matched = ANSWER_LINES[word].fullmatch(last)
    if matched is None:
        return None, None, "last line is not the answer: %r" % last[:80]
    if matched.group("bare") is not None:
        return matched.group("bare"), None, None
    how = matched.group("how")
    problem = answer_how_problem(how)
    if problem is not None:
        return None, None, problem
    return matched.group("explained"), how, None


def minor_note_weight(description) -> tuple:
    """A Minor note's weight as scripts/review read_minor_note reads it, as
    (weight, problem): (None, None) when it ends with no weight candidate. A
    wrapped exact group (NOTE_WEIGHT_WRAPPED) reads as the bare group."""
    if not isinstance(description, str):
        return None, "description is not text"
    rstripped = description.rstrip()
    wrapped = NOTE_WEIGHT_WRAPPED.search(rstripped)
    if wrapped is not None:
        rstripped = rstripped[: wrapped.start()] + wrapped.group(1)
    if not rstripped.endswith("]"):
        return None, None
    start = rstripped.rfind("[")
    if start < 0 or NOTE_WEIGHT_CANDIDATE.fullmatch(rstripped, start) is None:
        return None, None
    exact = NOTE_WEIGHT_EXACT.fullmatch(rstripped, start)
    if exact is None:
        return None, "the weight group is not [weight: <h|m|l>/<h|m|l>/<h|m|l>]"
    return dict(zip(WEIGHT_KEYS, exact.groups())), None


def answer_record_problem(value, answers: tuple, *, prior: bool):
    """Why a finding's `reconcile` record (prior=True) is malformed, or None.

    {answer, prior?, how?, reason?, requested_model, served_model}: the answer
    is one of `answers` or null; `how` goes with the second answer (the one
    that is explained) and `reason` with null, each only there; the models are
    text or null (no call was made).
    """
    if not isinstance(value, dict):
        return "not an object"
    required = {"answer", "requested_model", "served_model"} | ({"prior"} if prior else set())
    unknown = set(value) - required - {"how", "reason"}
    if unknown:
        return "unknown key %s" % sorted(unknown)[0]
    if not required <= set(value):
        return "missing %s" % sorted(required - set(value))[0]
    answer = value["answer"]
    if answer is not None and (not isinstance(answer, str) or answer not in answers):
        return "answer=%r" % (answer,)
    if prior and (not isinstance(value["prior"], str) or FINDING_ID.fullmatch(value["prior"]) is None):
        return "prior=%r" % (value["prior"],)
    for key in ("requested_model", "served_model"):
        model = value[key]
        if model is not None and (not isinstance(model, str) or not model.strip()):
            return "%s=%r" % (key, model)
    explained = answer is not None and answer == answers[1]
    if explained != ("how" in value):
        return "how with answer=%r" % (answer,)
    if explained and answer_how_problem(value["how"]) is not None:
        return "how: %s" % answer_how_problem(value["how"])
    if (answer is None) != ("reason" in value):
        return "reason with answer=%r" % (answer,)
    if answer is None and (not isinstance(value["reason"], str) or not value["reason"].strip()):
        return "reason=%r" % (value["reason"],)
    return None


def without_harden_repeats(entries: list) -> list:
    """Keep one representative of each chain of lane-confirmed repeats.

    A parent can move, so link by root and description digest, not line.
    Start with non-repeats and orphans. A dropped repeat can itself be the
    parent of another repeat. When only cycles and their dependants remain,
    follow distinct parents to a cycle and keep its first member in input
    order, never a dependant on the way in. Preserve the input's match order.
    """
    links = {}
    for i, entry in enumerate(entries):
        if entry.get("cell") != "harden" or entry.get("cell_reason") != REPEAT_REASON:
            continue
        record = entry.get("reconcile")
        if record and record.get("answer") == "same":
            links[i] = (root_of(entry), record["prior"].rpartition("@")[2])
    if not links:
        return entries

    keys = {i: (root_of(entry), description_hex(entry["description"]))
            for i, entry in enumerate(entries) if entry.get("cell") == "harden"}
    parents = {}
    for i, key in keys.items():
        parents.setdefault(key, []).append(i)
    waiting = {}
    pending = set()
    for i, target in links.items():
        if target in parents and parents[target] != [i]:
            waiting.setdefault(target, []).append(i)
            pending.add(i)

    dropped = set()
    decided = [i for i in keys if i not in pending]
    seeds = iter(links)
    while pending:
        if not decided:
            # Every parent of a pending repeat is still pending: deciding
            # any one of them would already have dropped the repeat.
            node = next(i for i in seeds if i in pending)
            path = {}
            while node not in path:
                path[node] = len(path)
                node = next(p for p in parents[links[node]] if p != node)
            survivor = min(i for i, position in path.items() if position >= path[node])
            pending.remove(survivor)
            decided.append(survivor)
        while decided:
            parent = decided.pop()
            for child in waiting.pop(keys[parent], ()):
                if child in pending:
                    pending.remove(child)
                    dropped.add(child)
                    decided.append(child)
    return [entry for i, entry in enumerate(entries) if i not in dropped]


def harden_root_matches(finding: dict, root: str, holders: dict) -> bool:
    """Only exact text certifies a harden, even through a nit or block alias."""
    if finding.get("cell") != "harden":
        return True
    if root in holders:
        return all(e["description"] == finding["description"] for e in holders[root])
    return description_hex(finding["description"]) == root.rpartition("@")[2]


def reconcile(prior: list, findings: list, hunks: dict, *, rule: int = 2) -> list:
    """Every finding annotated with the earlier entry it repeats, by position in the diff.

    `prior` is the lane's previous receipt's `findings`, `hardened_carried`,
    `nits_carried` and `blocks_carried`, in that order; `hunks` is
    parse_hunks of `git diff --no-renames --unified=0 <base> <head>`. Each
    returned entry is a copy with `residual_of` (the matched entry's id, or
    None), `residual_root` (the id of that entry's first raise, or None),
    `match` (a MATCH_REASONS word or None) and `touched` (whether the delta
    touched the matched entry's line, or None). With several candidates the
    one whose description overlaps most is chosen (ties to the nearer line,
    then the earlier in `prior`), and the others are listed in
    `residual_ambiguous`. Rule 2 reserves each chosen root, including its
    aliases, for one finding. Block findings allocate first, preserving order
    within each group and in the returned list. Exhausted candidates leave a fresh raise with
    the lost candidates in `residual_ambiguous`. Fresh identities are reserved
    too, so an inherited root cannot collide with a later fresh raise.
    A harden must match every holder's text, or the original text digest
    on an unheld root. A fresh harden cannot reclaim a held identity.
    Duplicate findings refuse before any roots are allocated. Rule 1 keeps
    the historical many-to-one choice for unmarked stored receipts.
    A block finding matched to a block entry keeps an `if-minor` claim it
    carried as `if_minor_claimed`. Pure: no I/O.
    """
    if type(rule) is not int or rule not in (1, 2):
        refuse("receipt_findings_unparseable: reconcile_rule=%r" % (rule,))
    fresh_roots = {}
    holders = {}
    if rule == 2:
        seen = set()
        for finding in findings:
            description = finding.get("description")
            if not isinstance(description, str) or not description.strip():
                refuse("receipt_finding_description_blank: %r" % ((finding.get("file"), finding.get("line")),))
            key = (finding.get("file"), finding.get("line"), finding.get("description"))
            if key in seen:
                refuse("receipt_finding_duplicate: %r" % (key,))
            seen.add(key)
            fresh_roots[carried_id(finding)] = finding
        prior = without_harden_repeats(prior)
        for earlier in prior:
            if earlier.get("cell") == "harden":
                root = root_of(earlier)
                if root is not None:
                    holders.setdefault(root, []).append(earlier)
    used_roots = set()
    out = [dict(finding) for finding in findings]
    allocations = zip(findings, out)
    if rule == 2:
        allocations = sorted(allocations, key=lambda pair: pair[0].get("cell") != "block")
    for finding, entry in allocations:
        for key in ("residual_of", "residual_root", "residual_ambiguous", "match", "touched", "if_minor_claimed"):
            entry.pop(key, None)
        candidates = []
        for position, earlier in enumerate(prior):
            matched = reconcile_match(earlier, finding, hunks)
            if matched is None:
                continue
            reason, touched = matched
            place = earlier["line"] if touched else mapped_line(earlier["line"], hunks.get(earlier["file"], []))
            rank = (-jaccard(earlier.get("description"), finding.get("description")), abs(finding["line"] - place), position)
            candidates.append((rank, earlier, reason, touched, root_of(earlier)))
        candidates.sort(key=lambda candidate: candidate[0])
        available = next((
            candidate for candidate in candidates
            if rule == 1 or (
                candidate[4] not in used_roots
                and (candidate[4] not in fresh_roots or fresh_roots[candidate[4]] is finding)
                and harden_root_matches(finding, candidate[4], holders)
            )
        ), None)
        if available is None:
            if rule == 2 and finding.get("cell") == "harden":
                own = carried_id(finding)
                if own in holders:
                    refuse("receipt_harden_root_taken: %s held by %s; nothing was recorded; rerun the round"
                           % (own, carried_id(holders[own][0])))
            entry.update({"residual_of": None, "residual_root": None, "match": None, "touched": None})
            if candidates:
                entry["residual_ambiguous"] = [carried_id(candidate[1]) for candidate in candidates]
            continue
        _, chosen, reason, touched, root = available
        used_roots.add(root)
        entry.update(
            {
                "residual_of": carried_id(chosen),
                "residual_root": root,
                "match": reason,
                "touched": touched,
            }
        )
        if len(candidates) > 1:
            entry["residual_ambiguous"] = [
                carried_id(candidate[1]) for candidate in candidates if candidate is not available
            ]
        if finding.get("cell") == "block" and chosen.get("cell") == "block" and finding.get("if_minor_ignored"):
            entry["if_minor_claimed"] = True
    return out


# The per-round match fields a carried copy does not keep: they described the
# round that raised it, not the carry.
ROUND_MATCH_FIELDS = ("residual_of", "residual_ambiguous", "match", "touched", "if_minor_claimed")


def recoordinate(entry: dict, hunks: dict) -> dict:
    """A carried entry moved into the head's coordinates, its root kept.

    An untouched line moves to mapped_line; a touched one moves to the first
    line of its first touching hunk's post-image and records the old line as
    `line_moved_from`. `residual_root` keeps the id of the first raise. An
    entry with no locator is copied with its root (None).
    """
    carried = {key: value for key, value in entry.items() if key not in ROUND_MATCH_FIELDS}
    carried.pop("line_moved_from", None)
    carried["residual_root"] = root_of(entry)
    file, line = entry.get("file"), entry.get("line")
    if carried["residual_root"] is None or not isinstance(file, str) or not is_count(line) or line < 1:
        return carried
    in_file = hunks.get(file, [])
    touching = touching_hunks(line, in_file)
    if touching:
        carried["line"] = max(touching[0]["post"][0], 1)
        carried["line_moved_from"] = line
    else:
        carried["line"] = mapped_line(line, in_file)
    return carried


def carry_key(entry: dict):
    """What a carried list deduplicates on: the root, else (file, line, description)."""
    root = root_of(entry)
    if root is not None:
        return root
    return (entry.get("file"), entry.get("line"), entry.get("description"))


def carry_forward(previous: dict, hardened: list, findings: list, hunks: dict) -> dict:
    """The carried lists of a round 2 or later receipt.

    `previous` is the lane's previous receipt; `hardened` the harden findings
    that stay carried from it (scripts/review prior_hardened); `findings` this
    round's findings after reconcile(). Every carried entry is recoordinated.

    - `hardened_carried`: confirmed repeats collapse into their parent.
      After mapping, keep the first copy of each (root, file, line, text).
    - `blocks_carried`: every block entry of the previous receipt (its block
      findings and its own `blocks_carried`) that no block finding of this
      round names as `residual_of`, touched or not. Each is an open BUG of
      this receipt. Only a block-cell re-raise consumes a carried block: a
      nit or harden finding matched to it keeps its `residual_of` and root
      for the record, and the block stays carried.
    - `nits_carried`: the previous `nits_carried` and the previous round's nit
      findings, one entry per root, each with `repeats`, the number of rounds
      that raised its root (1 for a nit raised once). A nit of this round that
      repeats an earlier entry adds one to its root's count once per round,
      and keeps its weight when it gives one; a repeat of a root not yet
      carried starts at 2. A nit with no locator is carried under its
      description and never matched.

    Every carried entry records `raised_round`, the round that raised it: an
    entry taken from the previous receipt's `findings` gets that receipt's
    round; one taken from a previous carried list keeps its own; a legacy
    carried entry without one gets none. A nit of this round that starts a
    root's count keeps none either. A `hardened` entry counts as one of the
    previous findings only when it is that very object (prior_hardened passes
    them through), so an equal carried copy never takes the later round.
    """
    previous_round = previous.get("round")
    raised = previous_round if is_count(previous_round) and previous_round >= 1 else None
    previous_findings = previous.get("findings") or []

    def carry(entry: dict, own: bool) -> dict:
        carried = recoordinate(entry, hunks)
        if own:
            carried.pop("raised_round", None)
            if raised is not None:
                carried["raised_round"] = raised
        return carried

    hardened_carried = []
    seen_hardens = set()
    for entry in without_harden_repeats(hardened):
        carried = carry(entry, "raised_round" not in entry and any(entry is finding for finding in previous_findings))
        key = (carried["residual_root"], carried["file"], carried["line"], carried["description"])
        if key not in seen_hardens:
            seen_hardens.add(key)
            hardened_carried.append(carried)
    matched = {
        entry.get("residual_of")
        for entry in findings
        if entry.get("cell") == "block" and entry.get("residual_of")
    }
    blocks = []
    seen_blocks = set()
    for entry, own in [
        *((finding, True) for finding in previous_findings if finding.get("cell") == "block"),
        *((entry, False) for entry in previous.get("blocks_carried") or []),
    ]:
        ident = carried_id(entry)
        if ident is not None and ident in matched:
            continue
        key = carry_key(entry)
        if key in seen_blocks:
            continue
        seen_blocks.add(key)
        blocks.append(carry(entry, own))
    nits = {}
    for entry in previous.get("nits_carried") or []:
        carried = carry(entry, False)
        nits.setdefault(carry_key(entry), carried)
    for entry in previous_findings:
        if entry.get("cell") != "nit":
            continue
        key = carry_key(entry)
        if key not in nits:
            carried = carry(entry, True)
            carried["repeats"] = 1
            nits[key] = carried
    raised = set()
    for entry in findings:
        root = entry.get("residual_root")
        if entry.get("cell") != "nit" or not entry.get("residual_of") or root in raised:
            continue
        raised.add(root)
        if root in nits:
            nits[root]["repeats"] = nits[root].get("repeats", 1) + 1
            if entry.get("weight") is not None:
                nits[root]["weight"] = entry["weight"]
        else:
            carried = {key: value for key, value in entry.items() if key not in ROUND_MATCH_FIELDS}
            carried["residual_root"] = root
            carried["repeats"] = 2
            nits[root] = carried
    return {
        "hardened_carried": hardened_carried,
        "blocks_carried": blocks,
        "nits_carried": list(nits.values()),
    }


def weight_problem(weight):
    """Why a finding's `weight` is malformed, or None: null, or an object with
    exactly WEIGHT_KEYS, each one of WEIGHT_WORDS."""
    if weight is None:
        return None
    if not isinstance(weight, dict) or set(weight) != set(WEIGHT_KEYS):
        return "weight=%r" % (weight,)
    for key in WEIGHT_KEYS:
        if not isinstance(weight[key], str) or weight[key] not in WEIGHT_WORDS:
            return "weight=%r" % (weight,)
    return None


def finding_problem(entry):
    """Why one `findings` or `hardened_carried` entry is malformed, or None.

    `fix` is null or one of FIX and `weight` null or a well-formed triple
    (weight_problem); both are null on an unreadable BUG. A receipt written
    before the two clauses has neither key, which reads as null.
    """
    if not isinstance(entry, dict):
        return "entry is not an object"
    unparseable = entry.get("cell_reason") in UNPARSEABLE_REASONS
    if unparseable and entry.get("cell") != "block":
        return "cell=%r with cell_reason=%r" % (entry.get("cell"), entry.get("cell_reason"))
    note = entry.get("cell_reason") == MINOR_NOTE_REASON
    if note and entry.get("cell") != "nit":
        return "cell=%r with cell_reason=%r" % (entry.get("cell"), entry.get("cell_reason"))
    if note and any(entry.get(key) is not None for key in ("reach", "breaks", "evidence", "fix")):
        return "tag words with cell_reason=%r" % (entry.get("cell_reason"),)
    for key, words in (("cell", CELLS), ("reach", REACH), ("breaks", BREAKS), ("evidence", EVIDENCE)):
        value = entry.get(key)
        if (unparseable or note) and key != "cell" and value is None:
            continue
        if not isinstance(value, str) or value not in words:
            return "%s=%r" % (key, value)
    fix = entry.get("fix")
    if fix is not None and (not isinstance(fix, str) or fix not in FIX):
        return "fix=%r" % (fix,)
    problem = weight_problem(entry.get("weight"))
    if problem is not None:
        return problem
    if unparseable and (fix is not None or entry.get("weight") is not None):
        return "fix=%r weight=%r with cell_reason=%r" % (fix, entry.get("weight"), entry.get("cell_reason"))
    if "file" not in entry or not (entry["file"] is None or isinstance(entry["file"], str)):
        return "file=%r" % (entry.get("file"),)
    line = entry.get("line", 0)
    if not (line is None or (is_count(line) and line > 0)):
        return "line=%r" % (line,)
    if not isinstance(entry.get("description"), str):
        return "description=%r" % (entry.get("description"),)
    for key in ("residual_of", "residual_root"):
        value = entry.get(key)
        if value is not None and (not isinstance(value, str) or FINDING_ID.fullmatch(value) is None):
            return "%s=%r" % (key, value)
    if "residual_ambiguous" in entry:
        value = entry["residual_ambiguous"]
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(ident, str) and FINDING_ID.fullmatch(ident) for ident in value)
        ):
            return "residual_ambiguous=%r" % (value,)
    match = entry.get("match")
    if match is not None and match not in MATCH_REASONS:
        return "match=%r" % (match,)
    touched = entry.get("touched")
    if touched is not None and not isinstance(touched, bool):
        return "touched=%r" % (touched,)
    present = [entry.get("residual_of") is not None, match is not None, touched is not None]
    if any(present) and not all(present):
        return "residual_of=%r match=%r touched=%r" % (entry.get("residual_of"), match, touched)
    if entry.get("residual_of") is not None and entry.get("residual_root") is None:
        return "residual_of=%r with no residual_root" % (entry.get("residual_of"),)
    if "if_minor_claimed" in entry and entry["if_minor_claimed"] is not True:
        return "if_minor_claimed=%r" % (entry["if_minor_claimed"],)
    if "line_moved_from" in entry and not (is_count(entry["line_moved_from"]) and entry["line_moved_from"] > 0):
        return "line_moved_from=%r" % (entry["line_moved_from"],)
    for key, answers, prior in (("reconcile", RECONCILE_ANSWERS, True),):
        if key in entry:
            problem = answer_record_problem(entry[key], answers, prior=prior)
            if problem is not None:
                return "%s %s" % (key, problem)
    return None


def findings_problem(value, name: str):
    """Why a receipt's `findings` or carried list is malformed, or None.

    `nits_carried` entries are nit entries that also need `repeats`, the
    number of rounds that raised the root (a whole number of at least 1), and
    `residual_root`, the root's id (None only for an entry with no locator).
    `blocks_carried` entries are block entries.
    """
    if not isinstance(value, list):
        return "%s is not a list" % name
    for position, entry in enumerate(value):
        problem = finding_problem(entry)
        if problem is None and name == "nits_carried":
            repeats = entry.get("repeats")
            if not (is_count(repeats) and repeats >= 1):
                problem = "repeats=%r" % (repeats,)
            elif entry.get("cell") != "nit":
                problem = "cell=%r" % (entry.get("cell"),)
            elif entry.get("residual_root") is None and carried_id(entry) is not None:
                problem = "residual_root=None"
        if problem is None and name == "blocks_carried" and entry.get("cell") != "block":
            problem = "cell=%r" % (entry.get("cell"),)
        if problem is not None:
            return "%s[%d] %s" % (name, position, problem)
    return None


def resolved_keys(doc: dict) -> set:
    """The (file, line, description) of every carried finding `doc` confirms fixed.

    The runner writes `resolved_carried` on a round 2 or later receipt: a copy
    of each `hardened_carried` entry that round's lane named as fixed. A
    missing or malformed list, and any malformed entry in it, resolves
    nothing and never refuses: dropping nothing keeps every carried finding's
    Hardening line required. Matching is exact; an entry that names no
    carried finding drops nothing.
    """
    value = doc.get("resolved_carried")
    if not isinstance(value, list):
        return set()
    keys = set()
    for entry in value:
        if not isinstance(entry, dict):
            continue
        file, line, description = entry.get("file"), entry.get("line"), entry.get("description")
        if isinstance(file, str) and is_count(line) and line > 0 and isinstance(description, str):
            keys.add((file, line, description))
    return keys


def settlement_keys(doc: dict, name: str) -> set:
    """The (file, line, description) of every well-formed entry of `doc[name]`.

    `name` is `standing_carried` or `unsettled_carried`: records of how a round
    2 or later lane answered its carried findings. They never drop a finding
    and never refuse: a missing or malformed list, and any malformed entry in
    it, read as no settlement record for that finding.
    """
    value = doc.get(name)
    if not isinstance(value, list):
        return set()
    keys = set()
    for entry in value:
        if not isinstance(entry, dict):
            continue
        file, line, description = entry.get("file"), entry.get("line"), entry.get("description")
        if isinstance(file, str) and is_count(line) and line > 0 and isinstance(description, str):
            keys.add((file, line, description))
    return keys


def carried_open(doc: dict) -> list:
    """`doc`'s `hardened_carried` entries that its `resolved_carried` does not name."""
    resolved = resolved_keys(doc)
    return [
        entry
        for entry in doc["hardened_carried"]
        if (entry["file"], entry["line"], entry["description"]) not in resolved
    ]


def reconcile_fields_problem(doc: dict):
    """Why a receipt's reconcile record is malformed, or None.

    `reconcile_base` is the round's --base (40 hex), `reconcile_diff_sha256`
    the sha256 of the diff text the matches were computed over, and
    `blind_violated` the earlier outputs or receipts the lane's tool calls
    named (a list of strings). Each is optional; a receipt from before the
    reconcile has none.
    `reconcile_rule` is absent for the historical rule, or integer 1 or 2;
    no other value names a supported allocator.
    """
    rule = doc.get("reconcile_rule", 1)
    if type(rule) is not int or rule not in (1, 2):
        return "reconcile_rule=%r" % (rule,)
    base = doc.get("reconcile_base")
    if "reconcile_base" in doc and (not isinstance(base, str) or OID.fullmatch(base) is None):
        return "reconcile_base=%r" % (base,)
    digest = doc.get("reconcile_diff_sha256")
    if "reconcile_diff_sha256" in doc and (not isinstance(digest, str) or SHA256.fullmatch(digest) is None):
        return "reconcile_diff_sha256=%r" % (digest,)
    if ("reconcile_base" in doc) != ("reconcile_diff_sha256" in doc):
        return "reconcile_base and reconcile_diff_sha256 go together"
    violated = doc.get("blind_violated")
    if "blind_violated" in doc and (
        not isinstance(violated, list) or not all(isinstance(path, str) and path for path in violated)
    ):
        return "blind_violated=%r" % (violated,)
    return None


def rubric_harden(path: str, doc: dict, bugs: int):
    """A current receipt's harden entries, or None for a legacy receipt.

    A receipt with no `severity_rubric` is legacy: it may carry none of the
    rubric fields, and it is read as before. A rubric receipt must be v2, its
    `findings`, `cells` and `hardened_carried` well formed, every cell count
    equal to its entries and `cells.block` equal to `open_bugs`. Its harden
    entries are this round's harden findings, then the carried ones its lane
    did not confirm fixed (carried_open).

    Each entry is a copy annotated with where the merge refusal says it was
    seen: `seen_lane` and `seen_round` (this receipt's lane and round, the
    round None when it is not a positive count) and `seen_state`: `own` (this
    round's finding), `standing` (its lane named it still open), `unsettled`
    (its lane answered neither way) or `carried` (no settlement record: a
    receipt from before the runner wrote one, or a malformed list).
    """
    if "severity_rubric" not in doc:
        if any(key in doc for key in ("findings", "cells", "hardened_carried")):
            refuse("receipt_rubric_unknown: %s (findings without severity_rubric)" % path)
        return None
    version = doc["severity_rubric"]
    if not isinstance(version, str) or version != SEVERITY_RUBRIC:
        refuse("receipt_rubric_unknown: %s severity_rubric=%r" % (path, version))
    for name in ("findings", "hardened_carried"):
        problem = findings_problem(doc.get(name), name)
        if problem is not None:
            refuse("receipt_findings_unparseable: %s %s" % (path, problem))
    # A receipt written before the carries has neither list: both read as [].
    for name in ("nits_carried", "blocks_carried"):
        if name in doc:
            problem = findings_problem(doc[name], name)
            if problem is not None:
                refuse("receipt_findings_unparseable: %s %s" % (path, problem))
    problem = reconcile_fields_problem(doc)
    if problem is not None:
        refuse("receipt_findings_unparseable: %s %s" % (path, problem))
    cells = doc.get("cells")
    if not (isinstance(cells, dict) and set(cells) == set(CELLS) and all(is_count(cells[name]) for name in CELLS)):
        refuse("receipt_findings_unparseable: %s cells=%r" % (path, cells))
    findings = doc["findings"]
    # Every unmatched earlier block finding is carried as an open BUG of this
    # receipt: it counts in cells.block and open_bugs with this round's own.
    carried_blocks = len(doc.get("blocks_carried") or [])
    for name in CELLS:
        entries = sum(1 for entry in findings if entry["cell"] == name)
        if name == "block":
            entries += carried_blocks
        if cells[name] != entries:
            refuse("receipt_contradictory: %s (cells.%s %d, %d findings)" % (path, name, cells[name], entries))
    if cells["block"] != bugs:
        refuse("receipt_contradictory: %s (cells.block %d, open_bugs %d)" % (path, cells["block"], bugs))
    round_number = doc.get("round")
    seen_round = round_number if is_count(round_number) and round_number > 0 else None
    standing = settlement_keys(doc, "standing_carried")
    unsettled = settlement_keys(doc, "unsettled_carried")

    # A blind round (one that records its reconcile) writes no settlement, so
    # `carried` there is the normal state, not a receipt from before the records.
    blind = "reconcile_base" in doc

    def seen(entry: dict, state: str) -> dict:
        annotated = dict(entry)
        annotated.update({"seen_lane": doc.get("lane"), "seen_round": seen_round, "seen_state": state})
        if blind:
            annotated["seen_blind"] = True
        return annotated

    harden = [seen(entry, "own") for entry in findings if entry["cell"] == "harden"]
    for entry in carried_open(doc):
        key = (entry["file"], entry["line"], entry["description"])
        state = "unsettled" if key in unsettled else "standing" if key in standing else "carried"
        harden.append(seen(entry, state))
    return harden


def entry_locator(entry) -> str:
    """A receipt entry's `file:line`, with `-` for a missing part."""
    file = entry.get("file") if isinstance(entry, dict) else None
    line = entry.get("line") if isinstance(entry, dict) else None
    return "%s:%s" % ("-" if file is None else file, "-" if line is None else line)


def tag_cell(entry: dict) -> tuple:
    """The (cell, reason) cell() gives a tagged entry, located and guarded as
    scripts/review tag_findings computes them."""
    file, line = entry.get("file"), entry.get("line")
    located = file is not None and line is not None
    guard = located and bool(guard_match(file))
    return cell(entry.get("reach"), entry.get("breaks"), entry.get("evidence"), located, guard)


def guard_file_drift(entry: dict) -> bool:
    """Only a plain harden whose tags now compute a guard-file block."""
    return (
        entry.get("cell") == "harden"
        and entry.get("cell_reason") is None
        and tag_cell(entry) == ("block", "guard-file")
    )


def carry_guard_file_drift(doc: dict) -> dict:
    """Project only guard-list drift for the next round, without changing stored bytes."""
    projected = dict(doc)
    projected["findings"] = [
        {**entry, "cell": "block", "cell_reason": "guard-file"} if guard_file_drift(entry) else entry
        for entry in doc["findings"]
    ]
    projected["hardened_carried"] = [
        entry for entry in doc["hardened_carried"] if not guard_file_drift(entry)
    ]
    projected["blocks_carried"] = [
        *doc.get("blocks_carried", []),
        *(
            {**entry, "cell": "block", "cell_reason": "guard-file"}
            for entry in carried_open(doc) if guard_file_drift(entry)
        ),
    ]
    promoted = sum(guard_file_drift(entry) for entry in doc["findings"])
    added_blocks = promoted + len(projected["blocks_carried"]) - len(doc.get("blocks_carried", []))
    projected["cells"] = {
        **doc["cells"],
        "harden": doc["cells"]["harden"] - promoted,
        "block": doc["cells"]["block"] + added_blocks,
    }
    projected["open_bugs"] = doc["open_bugs"] + added_blocks
    return projected


def receipt_superseded(doc: dict, lane, peers: list, *, historical: bool = False) -> bool:
    """Gate/fallback: only a readable completed same-head successor counts.

    Only the runner's divergence history opts into the wider cross-head rule;
    that read must still start rounds over historical chains as before.
    """
    number, repository, round_number = doc.get("pr"), doc.get("pr_repo"), doc.get("round")
    if (
        not isinstance(lane, str)
        or not is_count(number) or number < 1
        or not isinstance(repository, str) or not repository
        or not is_count(round_number) or round_number < 1
    ):
        return False
    for peer_lane, peer in peers:
        if not (
            peer_lane == lane
            and isinstance(peer, dict)
            and is_pr(peer.get("pr"), number)
            and isinstance(peer.get("pr_repo"), str)
            and peer["pr_repo"].casefold() == repository.casefold()
            and is_count(peer.get("round"))
            and peer["round"] > round_number
        ):
            continue
        if historical:
            return True
        if (
            peer.get("reviewed_head") != doc.get("reviewed_head")
            or peer.get("verdict") not in ("approved", "changes_requested")
            or not is_count(peer.get("open_bugs"))
        ):
            continue
        try:
            # Fallback peers come from _target_receipts, before body validation.
            # A crashed or unreadable peer cannot relax another receipt's cells.
            rubric_harden("superseding receipt", peer, peer["open_bugs"])
        except Refusal:
            continue
        return True
    return False


def lane_receipt_before(doc: dict, lane, peers: list):
    """The one receipt of `lane` at `doc`'s round minus one whose reviewed head is
    `doc`'s reconcile_base, or None when there is not exactly one."""
    round_number, base = doc.get("round"), doc.get("reconcile_base")
    if not is_count(round_number) or round_number < 2 or not isinstance(base, str) or OID.fullmatch(base) is None:
        return None
    earlier = [
        prior
        for prior_lane, prior in peers
        if prior_lane == lane
        and isinstance(prior, dict)
        and prior.get("round") == round_number - 1
        and prior.get("reviewed_head") == base
    ]
    return earlier[0] if len(earlier) == 1 else None


def repeat_problem(entry: dict, name: str, doc: dict, lane, peers: list):
    """Why `entry`'s `repeat_untouched` cell is not re-derivable from the store, or None.

    `peers` is every receipt of the pull request in the store, as (lane,
    document). A finding of this round is verified against its lane's receipt
    at round N-1 whose reviewed head is this receipt's reconcile_base: its
    recorded answer is `same`, its tags compute block, its `reconcile.prior`
    is its `residual_of`, and that receipt holds an entry with that id in the
    stored demoted cell, not `unprobed`, with the same breaks and no lower
    reach. A carried entry was demoted in an earlier round: the lane's
    receipt at round N-1 must hold the same root with the same cell and
    answer, and that entry must verify the same way, back to its round.
    """
    record = entry.get("reconcile")
    if not isinstance(record, dict) or record.get("answer") != "same":
        return "repeat_untouched unverifiable (no recorded Reconcile: same answer)"
    if entry.get("cell") not in ("harden", "nit"):
        return "repeat_untouched unverifiable (cell %r is not harden or nit)" % (entry.get("cell"),)
    if tag_cell(entry)[0] != "block":
        return "repeat_untouched unverifiable (its tags give %s, not block)" % tag_cell(entry)[0]
    earlier = lane_receipt_before(doc, lane, peers)
    if earlier is None:
        return "repeat_untouched unverifiable (no round %s receipt of lane %s at reconcile_base %s)" % (
            doc.get("round") - 1 if is_count(doc.get("round")) else "N-1", lane, doc.get("reconcile_base"),
        )
    if name != "findings":
        root = root_of(entry)
        for earlier_name in ("findings", "hardened_carried"):
            for candidate in earlier.get(earlier_name) or []:
                if (
                    isinstance(candidate, dict)
                    and root is not None
                    and root_of(candidate) == root
                    and candidate.get("cell_reason") == REPEAT_REASON
                    and candidate.get("cell") == entry.get("cell")
                    and candidate.get("reconcile") == record
                    and repeat_problem(candidate, earlier_name, earlier, lane, peers) is None
                ):
                    return None
        return "repeat_untouched unverifiable (round %s of lane %s raised no verified entry with root %s)" % (
            earlier.get("round"), lane, root,
        )
    prior_id = record.get("prior")
    if entry.get("residual_of") != prior_id:
        return "repeat_untouched unverifiable (reconcile.prior %s is not residual_of %s)" % (
            prior_id, entry.get("residual_of"),
        )
    priors = [
        candidate
        for candidate in [
            *(earlier.get("findings") or []),
            *(earlier.get("hardened_carried") or []),
            *(earlier.get("nits_carried") or []),
        ]
        if isinstance(candidate, dict) and carried_id(candidate) == prior_id and candidate.get("cell") == entry["cell"]
    ]
    if not priors:
        return "repeat_untouched unverifiable (round %s of lane %s names no %s entry %s)" % (
            earlier.get("round"), lane, entry["cell"], prior_id,
        )
    prior = priors[0]
    if prior.get("cell_reason") == "unprobed":
        return "repeat_untouched unverifiable (prior %s is unprobed)" % prior_id
    if prior.get("breaks") != entry.get("breaks"):
        return "repeat_untouched unverifiable (breaks %s, prior %s)" % (entry.get("breaks"), prior.get("breaks"))
    rank, prior_rank = REACH_RANK.get(entry.get("reach")), REACH_RANK.get(prior.get("reach"))
    if rank is None or prior_rank is None or rank > prior_rank:
        return "repeat_untouched unverifiable (reach %s above prior %s)" % (entry.get("reach"), prior.get("reach"))
    return None


def cell_problem(entry: dict, name: str, doc: dict, lane, peers: list):
    """Why one stored entry's cell is not the one the gate re-derives, or None.

    An unreadable BUG (UNPARSEABLE_REASONS) has no tags to compute from. A
    Minor note (MINOR_NOTE_REASON) must have no tags, the nit cell and the
    weight its description gives (minor_note_weight). A tagged entry's
    (cell, cell_reason) must be cell()'s, except a `repeat_untouched` one,
    which repeat_problem verifies.
    """
    reason = entry.get("cell_reason")
    if reason in UNPARSEABLE_REASONS:
        return None
    if reason == MINOR_NOTE_REASON:
        if entry.get("cell") != "nit" or any(entry.get(key) is not None for key in ("reach", "breaks", "evidence")):
            return "minor-note cell=%r with tags" % (entry.get("cell"),)
        weight, problem = minor_note_weight(entry.get("description"))
        if problem is not None or weight != entry.get("weight"):
            return "minor-note weight %r, its description gives %r%s" % (
                entry.get("weight"), weight, "" if problem is None else " (%s)" % problem,
            )
        return None
    if reason == REPEAT_REASON:
        return repeat_problem(entry, name, doc, lane, peers)
    computed = tag_cell(entry)
    if (entry.get("cell"), reason) != computed:
        return "cell=%s cell_reason=%s, its tags give cell=%s cell_reason=%s" % (
            entry.get("cell"), reason, computed[0], computed[1],
        )
    return None


def refuse_cell_contradictions(
    path: str, doc: dict, lane, peers: list, settled: bool = False, *,
    historical: bool = False, superseding_peers: list | None = None,
) -> None:
    """Refuse a receipt whose stored cells the gate does not re-derive.

    No runner turn removes a carried block: one clears only by a block-cell
    re-raise, a waiver, or the settle command's settled sibling. So any
    receipt, rubric or legacy, that carries a `fixed_by_delta` entry refuses,
    whatever answer that entry records, unless `settled` says the caller read
    it as a settled sibling settlements() verified; each of that sibling's
    `fixed_by_delta` entries, its `settle` record set aside, must then be a
    well-formed block entry whose cell cell_problem re-derives. Every rubric
    receipt's `findings`, `hardened_carried` and `blocks_carried` entry goes
    through cell_problem. A carried entry's `raised_round`, when present, is a
    whole round from 1 below the receipt's own round. Refuses
    `receipt_contradictory`. The runner's `touched` is trusted: no diff is
    recomputed. A legacy receipt (no severity_rubric) has no cells to
    re-derive.
    """
    if not isinstance(doc, dict):
        return
    fixed = doc.get("fixed_by_delta")
    if settled:
        for entry in fixed or []:
            carried = strip_settle(entry)
            problem = findings_problem([carried], "blocks_carried")
            if problem is None:
                problem = cell_problem(carried, "blocks_carried", doc, lane, peers)
            if problem is not None:
                refuse("receipt_contradictory: %s fixed_by_delta %s %s" % (path, entry_locator(entry), problem))
    elif fixed is not None and fixed != []:
        entry = fixed[0] if isinstance(fixed, list) else fixed
        refuse(
            "receipt_contradictory: %s fixed_by_delta %s (no runner turn clears a carried block)"
            % (path, entry_locator(entry))
        )
    round_number = doc.get("round")
    for name in CARRIED_LISTS:
        value = doc.get(name)
        for entry in value if isinstance(value, list) else []:
            if not isinstance(entry, dict) or "raised_round" not in entry:
                continue
            raised = entry["raised_round"]
            if not (is_count(raised) and raised >= 1 and is_count(round_number) and raised < round_number):
                refuse(
                    "receipt_contradictory: %s %s %s raised_round=%r (not a round from 1 below round %r)"
                    % (path, name, entry_locator(entry), raised, round_number)
                )
    if "severity_rubric" not in doc:
        return
    # Gate and unrelated-update fallback use completed same-head successors.
    # Only _divergence_receipts opts into wider historical supersession.
    # The latest counted receipt stays strict; no other mismatch is accepted.
    superseded = receipt_superseded(
        doc, lane, peers if superseding_peers is None else superseding_peers,
        historical=historical,
    )
    for name in ("findings", "hardened_carried", "blocks_carried"):
        for entry in doc.get(name) or []:
            problem = cell_problem(entry, name, doc, lane, peers)
            if problem is not None and superseded and guard_file_drift(entry):
                continue
            if problem is not None:
                refuse("receipt_contradictory: %s %s %s %s" % (path, name, entry_locator(entry), problem))


# The lists whose entries a later round carried, and so may record `raised_round`.
CARRIED_LISTS = ("hardened_carried", "blocks_carried", "nits_carried", "fixed_by_delta", "resolved_carried")


def culprit_note(culprits: list) -> str:
    """The first three culprit paths, comma separated, with `, ...` when there are more."""
    return ", ".join(culprits[:3]) + (", ..." if len(culprits) > 3 else "")


def diff_tier(paths) -> tuple:
    """The review tier `paths` need, and the paths that set it.

    `guard` when a guard pattern covers any path (the culprits are those
    paths); else `code` when any path is not docs (the culprits are those);
    else `docs` with no culprits. A path is docs only when a DOCS_PATTERNS
    entry covers it: a `*.md` file, or the root file named exactly `LICENSE`.
    An empty list, or a path outside the path grammar, refuses.
    """
    ordered = sorted(dict.fromkeys(paths))
    if not ordered:
        refuse("changed_files_empty: no changed file")
    for path in ordered:
        problem = path_problem(path)
        if problem is not None:
            refuse("changed_files_path_invalid: %r (%s)" % (path, problem))
    guarded = [path for path in ordered if guard_match(path)]
    if guarded:
        return "guard", guarded
    code = [path for path in ordered if not any(pattern_match(p, path) for p in DOCS_PATTERNS)]
    if code:
        return "code", code
    return "docs", []


def single_family_docs(paths, repository) -> bool:
    """Whether every path is docs-tier and on the record-only allow-list.

    `repository` is the pull request's `owner/repo` as merge-pr.sh's pull
    request URL names it: the pull request it reads and merges. The foundry-only
    patterns apply only when it is exactly FOUNDRY_REPOSITORY, compared
    case-sensitively; any other value (another repository, a differently cased
    slug, an empty string or None) leaves RECORD_ONLY_DOC_PATTERNS alone.
    """
    tier, _ = diff_tier(paths)
    patterns = RECORD_ONLY_DOC_PATTERNS
    if isinstance(repository, str) and repository == FOUNDRY_REPOSITORY:
        patterns = patterns + FOUNDRY_RECORD_ONLY_DOC_PATTERNS
    return tier == "docs" and all(
        any(pattern_match(pattern, path) for pattern in patterns)
        for path in paths
    )


def files_digest(paths) -> str:
    """The sha256 of the sorted, de-duplicated paths, each NUL-terminated."""
    return hashlib.sha256(
        b"".join(path.encode("utf-8", "surrogateescape") + b"\0" for path in sorted(dict.fromkeys(paths)))
    ).hexdigest()


def guard_rename_problem(old: str, new: str):
    """The refusal for a rename out of the guard set, or None."""
    if old != new and guard_match(old) and not guard_match(new):
        return (
            "changed_files_guard_rename: %s -> %s (the old path needs guard review and no guard "
            "pattern covers the new one; land a guard pattern that covers %s first)" % (old, new, new)
        )
    return None


def pr_file_paths(data: bytes, changed_files) -> list:
    """The paths of GitHub's file list: each previous filename, then its filename.

    `data` is the `COMPARE_FILES_JQ` output, one `[filename, previous_filename]`
    JSON line per file. It must list exactly `changed_files` files, each
    once, every path inside the path grammar, and no rename out of the guard
    set. The paths keep gh's order, first occurrence only.
    """
    if not is_count(changed_files):
        refuse("pr_files_unresolved: changedFiles=%r is not a file count" % (changed_files,))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        refuse("pr_files_unresolved: the file list is not UTF-8")
    entries = []
    first = {}
    for number, line in enumerate(text.split("\n"), 1):
        if not line:
            continue
        try:
            pair = json.loads(line)
        except ValueError:
            refuse("pr_files_unresolved: line %d is not JSON" % number)
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not isinstance(pair[0], str)
            or not (pair[1] is None or isinstance(pair[1], str))
        ):
            refuse("pr_files_unresolved: line %d is not [filename, previous_filename]" % number)
        filename, previous = pair
        for path in (filename,) if previous is None else (previous, filename):
            problem = path_problem(path)
            if problem is not None:
                refuse("pr_files_unresolved: line %d path %r (%s)" % (number, path, problem))
        if filename in first:
            refuse(
                "pr_files_unresolved: line %d repeats filename %s (first on line %d)"
                % (number, filename, first[filename])
            )
        first[filename] = number
        if previous is not None:
            problem = guard_rename_problem(previous, filename)
            if problem is not None:
                refuse(problem)
        entries.append((filename, previous))
    if len(entries) != changed_files:
        refuse(
            "pr_files_count_mismatch: gh listed %d file(s), the pull request reports changedFiles=%d"
            % (len(entries), changed_files)
        )
    if not entries:
        refuse("pr_files_unresolved: the pull request lists no changed file")
    paths = []
    for filename, previous in entries:
        if previous is not None:
            paths.append(previous)
        paths.append(filename)
    return list(dict.fromkeys(paths))


def compare_file_paths(data: bytes, changed_files) -> list:
    """The paths of a comparison's file list, refused when it reaches the cap.

    GitHub stops a comparison's file list at `COMPARE_FILES_CAP` and says
    nothing, so a list that reaches it may be cut short and refuses, as the
    review runner refuses it. The rest is `pr_file_paths`.
    """
    entries = sum(1 for line in data.split(b"\n") if line)
    if entries >= COMPARE_FILES_CAP:
        refuse(
            "compare_files_capped: the comparison lists %d files, its cap of %d; the list may be "
            "truncated" % (entries, COMPARE_FILES_CAP)
        )
    return pr_file_paths(data, changed_files)


NUMSTAT_COUNT = re.compile(r"[0-9]+")


def numstat_entries(raw: bytes) -> list:
    """The (added, deleted, path) entries of one `git apply --numstat -z` output."""
    entries = []
    for token in raw.decode("utf-8", "surrogateescape").split("\0"):
        if not token:
            continue
        fields = token.split("\t", 2)
        if len(fields) != 3 or not fields[2]:
            refuse("patch_unparseable: numstat line %r" % token)
        added, deleted, path = fields
        both_binary = added == "-" and deleted == "-"
        both_counts = NUMSTAT_COUNT.fullmatch(added) is not None and NUMSTAT_COUNT.fullmatch(deleted) is not None
        if not (both_binary or both_counts):
            refuse("patch_unparseable: numstat line %r" % token)
        entries.append((added, deleted, path))
    return entries


def numstat_paths(forward: bytes, reverse: bytes) -> list:
    """The paths a patch touches: each entry's old path, then its new path.

    `forward` and `reverse` are the stdout of `git apply --numstat -z` over the
    patch and over the same bytes with `-R`. Git names only the new path of
    an entry, and `-R` lists the entries in reverse order with the old path,
    so entry i forward pairs with entry n-1-i reverse; their counts must
    agree, swapped. A rename out of the guard set refuses. The paths keep the
    forward order, first occurrence only.
    """
    ahead = numstat_entries(forward)
    back = numstat_entries(reverse)
    if len(ahead) != len(back):
        refuse("patch_unparseable: numstat lists %d file(s) forward and %d in reverse" % (len(ahead), len(back)))
    pairs = []
    for index, (added, deleted, new) in enumerate(ahead):
        back_added, back_deleted, old = back[len(back) - 1 - index]
        if (added, deleted) != (back_deleted, back_added):
            refuse(
                "patch_unparseable: numstat entry %d forward %s/%s %s and reverse %s/%s %s disagree"
                % (index, added, deleted, new, back_added, back_deleted, old)
            )
        pairs.append((old, new))
    for old, new in pairs:
        problem = guard_rename_problem(old, new)
        if problem is not None:
            refuse(problem)
    if not pairs:
        refuse("patch_empty: no file in the patch")
    paths = []
    for old, new in pairs:
        paths.extend((old, new))
    return list(dict.fromkeys(paths))


def tier_of_receipt(doc) -> tuple:
    """A receipt's tier and whether it is a legacy receipt with none.

    A receipt with no `tier` key reads as docs. A `tier` that is present but is
    not exactly one of the three words refuses, whatever its type.
    """
    if "tier" not in doc:
        return "docs", True
    tier = doc["tier"]
    if isinstance(tier, str) and tier in TIER_RANK:
        return tier, False
    refuse("receipt_tier_invalid: tier=%r" % (tier,))


def read_bytes(path: str, unreadable: str, single_link: bool = False) -> bytes:
    """The bytes of a regular file, opened without following a final symlink.

    The open never blocks, so a FIFO is refused as not a regular file rather
    than waiting for a writer. With `single_link`, a file with a second
    hardlink is refused: a lane holding the other name could rewrite these
    bytes without touching the store.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        refuse("%s: %s" % (unreadable, path))
    try:
        status = os.fstat(fd)
        if not stat.S_ISREG(status.st_mode):
            refuse("%s: %s (not a regular file)" % (unreadable, path))
        if single_link and status.st_nlink != 1:
            refuse(
                "receipt_hardlinked: %s (%d links; a lane could rewrite it through another name)"
                % (path, status.st_nlink)
            )
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError:
        refuse("%s: %s" % (unreadable, path))
    finally:
        os.close(fd)
    return b"".join(chunks)


# A reviewed patch applies only at the lines it states (an offset is refused by
# strict_apply_problem), with every whitespace byte of its context compared (a
# repository's apply.ignoreWhitespace is overridden), and with no added line
# rewritten. Git needs every context line unless -C is given, so it never fuzzes.
STRICT_APPLY = ("-c", "apply.ignoreWhitespace=no", "apply", "--verbose", "--whitespace=nowarn")
# strict_apply_problem reads the verbose lines, so their wording is pinned.
STRICT_APPLY_ENV = {"LC_ALL": "C"}
STRICT_APPLY_LINES = (
    re.compile(rb"Checking patch .+\.\.\."),
    re.compile(rb"Applied patch .+ cleanly\."),
)


def strict_apply_problem(stderr: bytes):
    """The first verbose apply line that is not a clean strict apply, or None.

    Only `Checking patch <path>...` and `Applied patch <path> cleanly.` are
    known. Any other line (an offset hunk, a warning, a line a later git adds)
    is a problem, and so is output with no `Checking patch` line at all.
    """
    lines = [line for line in stderr.split(b"\n") if line]
    for line in lines:
        if not any(known.fullmatch(line) for known in STRICT_APPLY_LINES):
            return line.decode("utf-8", "backslashreplace")
    if not any(STRICT_APPLY_LINES[0].fullmatch(line) for line in lines):
        return "no 'Checking patch' line"
    return None


def prove_reviewed_patch(
    worktree, base, head, patch_bytes, digest, copy="", previous=0, *, error_type=Refusal,
):
    """Authenticate original bytes, sole raw parent and the complete strict-applied tree.

    No worktree, ref or caller index is changed. Git replace refs, grafts and
    ambient repository/index routing cannot supply evidence.
    """
    # Callers retain their exception type without translating the named diagnostic.
    if (not isinstance(digest, str) or SHA256.fullmatch(digest) is None
            or type(patch_bytes) is not bytes
            or hashlib.sha256(patch_bytes).hexdigest() != digest):
        raise error_type("patch_sha256_mismatch: retained reviewed patch")
    env = _proof_git_environment()
    env.update(STRICT_APPLY_ENV, GIT_NO_REPLACE_OBJECTS="1")

    def error(raw):
        lines = raw.decode("utf-8", "backslashreplace").strip().splitlines()
        return next((line for line in lines if line.startswith(("error:", "fatal:"))),
                    lines[0] if lines else "no output")

    def run(step, args, run_env, data=b""):
        try:
            result = subprocess.run(
                ["git", "--no-replace-objects", *args], cwd=worktree,
                env=run_env, input=data, capture_output=True, check=False,
            )
        except OSError as exc:
            raise error_type(f"review_run_prior_round_patch_check_failed: {step}: {exc}")
        return result

    shown = run("cat-file", ["cat-file", "commit", head], env)
    if shown.returncode != 0:
        raise error_type(f"review_run_prior_round_patch_check_failed: cat-file: {error(shown.stderr)}")
    header, separator, _ = shown.stdout.partition(b"\n\n")
    lines = header.split(b"\n")
    tree = re.fullmatch(rb"tree ([0-9a-f]{40})", lines[0]) if separator else None
    if tree is None:
        raise error_type(f"review_run_prior_round_patch_check_failed: cat-file output: {shown.stdout[:120]!r} is not a commit header")
    parents = []
    for line in lines[1:]:
        if line.startswith(b"parent "):
            parent = re.fullmatch(rb"parent ([0-9a-f]{40})", line)
            if parent is None:
                raise error_type(f"review_run_prior_round_patch_check_failed: cat-file output: {line!r} is not a parent line")
            parents.append(parent.group(1).decode("ascii"))
    if parents != [base]:
        raise error_type(
            f"review_run_prior_round_patch_commit_not_child: head {head} has parent(s) "
            f"{', '.join(parents) or 'none'}, not exactly --base {base}; commit the "
            f"reviewed patch alone on {base}"
        )
    try:
        with tempfile.TemporaryDirectory(prefix="review-run-index-") as directory:
            indexed = {**env, "GIT_INDEX_FILE": os.path.join(directory, "index")}
            read = run("read-tree", ["read-tree", base], indexed)
            if read.returncode != 0:
                raise error_type(f"review_run_prior_round_patch_check_failed: read-tree: {error(read.stderr)}")
            applied = run("apply", [*STRICT_APPLY, "--cached", "-"], indexed, patch_bytes)
            if applied.returncode != 0:
                raise error_type(
                    f"review_run_prior_round_patch_not_at_base: {copy} (sha256 {digest}) does "
                    f"not apply strictly to --base {base}: {error(applied.stderr)}"
                )
            problem = strict_apply_problem(applied.stderr)
            if problem is not None:
                raise error_type(
                    f"review_run_prior_round_patch_not_strict: {copy} (sha256 {digest}) at "
                    f"--base {base}: {problem}"
                )
            compared = run(
                "diff-index",
                ["diff-index", "--cached", "--name-only", "-z", "--no-renames", "--ignore-submodules=none",
                 tree.group(1).decode("ascii"), "--"],
                indexed,
            )
    except OSError as exc:
        raise error_type(f"review_run_prior_round_patch_check_failed: temporary index: {exc}")
    if compared.returncode != 0:
        raise error_type(f"review_run_prior_round_patch_check_failed: diff-index: {error(compared.stderr)}")
    output = compared.stdout
    if not output:
        return
    entries = output.split(b"\0")
    if not output.endswith(b"\0") or b"" in entries[:-1]:
        raise error_type(f"review_run_prior_round_patch_check_failed: diff-index output: {output[:120]!r} is not NUL-terminated paths")
    paths = [entry.decode("utf-8", "backslashreplace") for entry in entries[:-1]]
    named = ", ".join(paths[:5]) + (", ..." if len(paths) > 5 else "")
    raise error_type(
        f"review_run_prior_round_patch_commit_mismatch: head {head} is not --base {base} "
        f"plus exactly the round {previous} patch (sha256 {digest}); differs at {named}"
    )


def reviewed_patch_matches(worktree, base, head, patch_bytes, digests):
    """Only one digest shared by every counted receipt can authenticate the proof."""
    if not digests or any(not isinstance(d, str) for d in digests) or len(set(digests)) != 1:
        return False
    try:
        prove_reviewed_patch(worktree, base, head, patch_bytes, digests[0])
    except (Refusal, OSError, ValueError):
        return False
    return True


def retained_reviewed_patch(repo, number, digest):
    """Read original bytes from the admitted ledger, never regenerate a diff."""
    if not os.environ.get("LEDGER_DB"):
        return None
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "review_records.py")
    spec = importlib.util.spec_from_file_location("_ready_review_records", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.retained_patch(repo, number, digest)


def top_patch_receipts(entries):
    """Select each family's top round, retaining ties for the normal receipt checks."""
    rounds = {}
    for _, doc in entries:
        lane, round_number = doc.get("lane"), doc.get("round")
        if not isinstance(lane, str) or lane not in LANE_FAMILY or not is_count(round_number):
            return []
        family_name = LANE_FAMILY[lane]
        rounds[family_name] = max(rounds.get(family_name, -1), round_number)
    return [(path, doc) for path, doc in entries
            if doc["round"] == rounds[LANE_FAMILY[doc["lane"]]]]


def applied_patch_receipts(found, sha, number, repo):
    """Prove with family-top patches; retain every receipt at the proven reviewed head."""
    if repo is None or any(
        isinstance(doc, dict) and is_pr(doc.get("pr"), number)
        and doc.get("reviewed_head") == sha for _, doc in found
    ):
        return set()
    groups = {}
    for path, doc in found:
        if not isinstance(doc, dict) or not is_pr(doc.get("pr"), number):
            continue
        head = doc.get("reviewed_head")
        if isinstance(head, str) and OID.fullmatch(head) and head != sha:
            groups.setdefault(head, []).append((path, doc))
    accepted = set()
    for head, entries in groups.items():
        # Repo fields are validated by current_receipts, not discarded as stale.
        matching = [(path, doc) for path, doc in entries
                    if isinstance(doc.get("pr_repo"), str)
                    and doc["pr_repo"].casefold() == repo.casefold()]
        top = top_patch_receipts(matching)
        if {family(doc.get("served_model")) for _, doc in top} != {"claude", "gpt"}:
            continue
        digests = [doc.get("reviewed_patch_sha256") for _, doc in top]
        if any(not isinstance(d, str) or SHA256.fullmatch(d) is None for d in digests):
            continue
        if len(set(digests)) != 1:
            continue
        try:
            patch = retained_reviewed_patch(repo, number, digests[0])
            if patch is None:
                continue
            with tempfile.TemporaryDirectory(prefix="ready-patch-proof-") as root:
                git_dir = os.path.join(root, "repository.git")
                template = os.path.join(root, "template")
                os.mkdir(template, 0o700)
                _git("b", "init", "--quiet", "--bare", f"--template={template}", git_dir)
                repository = f"https://github.com/{repo}.git"
                _fetch_exact(git_dir, repository, sha, "head")
                _fetch_exact(git_dir, repository, head, "reviewed")
                if reviewed_patch_matches(git_dir, head, sha, patch, digests):
                    accepted.update(path for path, _ in entries)
        except (Refusal, OSError):
            continue
    return accepted


# ---------------------------------------------------------------------------
# The reviewed-patch gate. Three functions over PATCH_GATE: materialise_tree
# builds a scratch clone at the head with the patch applied (index and
# worktree) and the pins restored, run_gate_rows runs rows in it, and
# patched_tree_gate composes the two for a patch. None of them writes the
# worktree, its index or its git directory: the clone borrows its objects
# read-only (--shared). Every failure refuses by name; only rows whose checker
# is not a regular file at either the start or construction head are skipped,
# with a named line.

GateResult = namedtuple("GateResult", "name passed summary")


def _worktree_git(top: str, args: list, data: bytes | None = None) -> subprocess.CompletedProcess:
    """A read-only git command in the caller's worktree.

    Git's own environment variables (GIT_DIR, GIT_WORK_TREE, ...) could point
    the command at another repository; the worktree argument alone decides.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(STRICT_APPLY_ENV)
    return subprocess.run(["git", "-C", top, *args], input=data, capture_output=True, env=env)


def _first_output_line(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace").strip()
    return text.splitlines()[0] if text else "no output"


def patch_paths(top: str, data: bytes) -> list:
    """Every path the patch touches: a renamed file by its old and its new path.

    Git's numstat names only an entry's new path, so the same bytes are read
    again with -R for the old ones; numstat_paths pairs them and refuses a
    rename out of the guard set.
    """
    listed = _worktree_git(top, ["apply", "--numstat", "-z", "-"], data)
    if listed.returncode != 0:
        refuse("patch_does_not_apply: %s" % _first_output_line(listed.stderr))
    reverse = _worktree_git(top, ["apply", "--numstat", "-z", "-R", "-"], data)
    if reverse.returncode != 0:
        refuse("patch_does_not_apply: %s" % _first_output_line(reverse.stderr))
    return numstat_paths(listed.stdout, reverse.stdout)


def refuse_outside(top: str, paths: list) -> None:
    """Refuse a path outside the worktree `top`, under .git, or through a symlinked directory."""
    for path in paths:
        parts = path.split("/")
        if not path or os.path.isabs(path) or ".." in parts or parts[0] == ".git" or "" in parts:
            refuse("patch_path_outside_worktree: %s" % path)
        parent = os.path.realpath(os.path.join(top, os.path.dirname(path)))
        if os.path.commonpath([top, parent]) != top:
            refuse("patch_path_outside_worktree: %s (resolves to %s)" % (path, parent))


def gate_pins() -> list:
    """Every pinned file of every PATCH_GATE row, selected or not, in table order."""
    return list(dict.fromkeys(pin for _, _, pins, _, _ in PATCH_GATE for pin in pins))


def _gate_protected() -> dict:
    """Casefolded path -> pin for every path a patch may not touch.

    The pins themselves, and an `__init__.py` in any directory above a pin:
    pytest imports a package's `__init__.py` before a test module inside it,
    so one the patch adds would run before review.
    """
    protected = {}
    for pin in gate_pins():
        protected[pin.casefold()] = pin
        parts = pin.split("/")[:-1]
        for depth in range(len(parts) + 1):
            package = "/".join(parts[:depth] + ["__init__.py"])
            protected.setdefault(package.casefold(), pin)
    return protected


def gate_selected(paths: list) -> list:
    """The PATCH_GATE rows `paths` select, in table order (a `**` row always runs)."""
    folded = [path.casefold() for path in paths]
    return [
        row
        for row in PATCH_GATE
        if row[1] == GATE_ALWAYS
        or any(pattern_match(pattern.casefold(), path) for pattern in row[1] for path in folded)
    ]


def _gate_applicable(worktree: str, head: str) -> tuple:
    """Regular checker blobs at the start OR the construction head apply.

    Resolve the start as HEAD's merge-base with origin's local default branch.
    A stale tracking ref cannot disable a checker the construction head carries.
    If the default branch or merge-base is unreadable, require every checker,
    as before applicability filtering. Unreadable trees or blobs still refuse.
    """
    default = _worktree_git(worktree, ["symbolic-ref", "refs/remotes/origin/HEAD"])
    ref = default.stdout.decode("utf-8", "surrogateescape").strip()
    if default.returncode != 0 or not ref.startswith("refs/remotes/origin/"):
        return None, set(gate_pins())
    base = _worktree_git(worktree, ["merge-base", "HEAD", ref])
    start = base.stdout.decode("ascii", "replace").strip()
    if base.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", start):
        return None, set(gate_pins())
    regular = set()
    for commit in dict.fromkeys((start, head)):
        listed = _worktree_git(worktree, ["ls-tree", "-z", commit, "--", *gate_pins()])
        if listed.returncode != 0:
            refuse("patch_gate_scratch_failed: %s" % _first_output_line(listed.stderr))
        for entry in listed.stdout.split(b"\0"):
            meta, _, path = entry.partition(b"\t")
            fields = meta.split(b" ")
            if fields[:2] not in ([b"100644", b"blob"], [b"100755", b"blob"]):
                continue
            checked = _worktree_git(worktree, ["cat-file", "blob", fields[2].decode("ascii")])
            if checked.returncode != 0:
                refuse("patch_gate_scratch_failed: %s" % _first_output_line(checked.stderr))
            regular.add(path.decode("utf-8", "surrogateescape"))
    return start, regular


def _gate_home(copy: str) -> str:
    """The empty HOME every gate subprocess gets, beside the scratch tree."""
    return copy.rstrip("/") + ".home"


def _gate_env(copy: str) -> dict:
    """The whole environment of a gate subprocess (no PYTHONPATH, no GIT_*)."""
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C",
        "HOME": _gate_home(copy),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    deny = os.environ.get("NO_PERSON_DENY")
    if deny:
        env["NO_PERSON_DENY"] = deny
    return env


def _copy_git(copy: str, cwd: str, args: list, data: bytes | None = None) -> subprocess.CompletedProcess:
    """A git command for the scratch tree `copy`, hooks off, in the gate's environment."""
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd,
        input=data,
        stdin=None if data is not None else subprocess.DEVNULL,
        capture_output=True,
        env=_gate_env(copy),
    )


def _clear_scratch(path: str) -> None:
    """Remove a directory the gate made earlier at `path`; refuse anything else there."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    except OSError as exc:
        refuse("patch_gate_scratch_failed: %s (%s)" % (path, exc))
    if stat.S_ISLNK(mode):
        refuse("patch_gate_scratch_failed: %s is a symlink (nothing is followed)" % path)
    if not stat.S_ISDIR(mode):
        refuse("patch_gate_scratch_failed: %s is not a directory" % path)
    try:
        shutil.rmtree(path)
    except OSError as exc:
        refuse("patch_gate_scratch_failed: %s (%s)" % (path, exc))


def remove_gate_tree(copy: str) -> None:
    """Remove the scratch tree and its HOME."""
    _clear_scratch(copy)
    _clear_scratch(_gate_home(copy))


def _gate_failures(fn):
    """A filesystem error inside the gate refuses as a scratch failure, by name."""

    @functools.wraps(fn)
    def checked(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except OSError as exc:
            refuse("patch_gate_scratch_failed: %s: %s" % (type(exc).__name__, exc))

    return checked


@_gate_failures
def materialise_tree(worktree: str, head: str, patch_bytes: bytes | None, copy: str) -> list:
    """Build the gate tree using checkers applicable at the start or construction head."""
    _, pins = _gate_applicable(worktree, head)
    return _materialise_tree(worktree, head, patch_bytes, copy, pins)


@_gate_failures
def _materialise_tree(worktree: str, head: str, patch_bytes: bytes | None, copy: str, applicable: set) -> list:
    """Build `copy`: `head` from the worktree's objects, plus the patch, with the pins restored.

    With bytes: the patch's paths are read and confined to the worktree
    (patch_paths, refuse_outside), and a path that is a pin, or an
    `__init__.py` above one, refuses `patch_gate_touches_checker` before any
    clone (deleting an applicable pin refuses `patch_gate_check_missing`).
    Then `copy` is a shared clone at `head` (an earlier copy there is removed
    first; a symlink there refuses), the patch is applied to its index and
    worktree with STRICT_APPLY plus --index (`patch_not_at_head` on any error
    or offset), and every applicable pin is checked out from `head` (one
    that is not a regular file there refuses `patch_gate_check_missing`).
    Without bytes, `copy` is the bare head with its pins restored. Returns
    the patch's paths (empty for a bare head).
    """
    if not re.fullmatch(r"[0-9a-f]{40}", head or ""):
        refuse("patch_gate_scratch_failed: head %r is not a commit id" % (head,))
    top = os.path.realpath(worktree)
    paths = []
    if patch_bytes is not None:
        paths = patch_paths(top, patch_bytes)
        refuse_outside(top, paths)
        protected = _gate_protected()
        summary = _worktree_git(top, ["apply", "--summary", "-"], patch_bytes)
        if summary.returncode != 0:
            refuse("patch_does_not_apply: %s" % _first_output_line(summary.stderr))
        deleted = set(summary.stdout.decode("utf-8", "surrogateescape").splitlines())
        for name, _, pins, _, _ in PATCH_GATE:
            for pin in pins:
                if pin in applicable and any(
                    " delete mode %s %s" % (mode, pin) in deleted for mode in ("100644", "100755")
                ):
                    refuse("patch_gate_check_missing: %s %s (deleted by the patch)" % (name, pin))
        for path in paths:
            if path.casefold() in protected:
                refuse(
                    "patch_gate_touches_checker: %s (a change to a gate checker is an ordinary "
                    "commit on the pull request, never a reviewed patch)" % path
                )
    copy = os.path.abspath(copy)
    remove_gate_tree(copy)
    os.makedirs(_gate_home(copy), mode=0o700)
    common = _worktree_git(top, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    if common.returncode != 0:
        refuse("patch_gate_scratch_failed: %s" % _first_output_line(common.stderr))
    common_dir = common.stdout.decode("utf-8", "surrogateescape").strip()
    cloned = _copy_git(
        copy, os.path.dirname(copy),
        ["clone", "--quiet", "--shared", "--no-checkout", common_dir, copy],
    )
    if cloned.returncode != 0:
        refuse("patch_gate_scratch_failed: %s" % _first_output_line(cloned.stderr))
    checked_out = _copy_git(copy, copy, ["checkout", "--quiet", "--detach", head])
    if checked_out.returncode != 0:
        refuse("patch_gate_scratch_failed: %s" % _first_output_line(checked_out.stderr))
    if patch_bytes is not None:
        for check in (("--check",), ()):
            applied = _copy_git(copy, copy, [*STRICT_APPLY, "--index", *check, "-"], patch_bytes)
            if applied.returncode != 0:
                lines = applied.stderr.decode("utf-8", "replace").strip().splitlines()
                errors = [line for line in lines if line.startswith(("error:", "fatal:"))]
                refuse("patch_not_at_head: %s" % (errors or lines or ["no output"])[0])
            problem = strict_apply_problem(applied.stderr)
            if problem is not None:
                refuse("patch_not_at_head: %s" % problem)
    rows = {pin: name for name, _, pins, _, _ in reversed(PATCH_GATE) for pin in pins}
    pins = [pin for pin in gate_pins() if pin in applicable]
    listed = _copy_git(copy, copy, ["ls-tree", "-z", head, "--", *pins])
    if listed.returncode != 0:
        refuse("patch_gate_scratch_failed: %s" % _first_output_line(listed.stderr))
    blobs = set()
    for entry in listed.stdout.split(b"\0"):
        meta, _, name = entry.partition(b"\t")
        if meta.split(b" ")[:2] in ([b"100644", b"blob"], [b"100755", b"blob"]):
            blobs.add(name.decode("utf-8", "surrogateescape"))
    for pin in pins:
        if pin not in blobs:
            refuse("patch_gate_check_missing: %s %s (not a regular file at %s)" % (rows[pin], pin, head))
    if pins:
        restored = _copy_git(copy, copy, ["checkout", head, "--", *pins])
        if restored.returncode != 0:
            refuse("patch_gate_scratch_failed: %s" % _first_output_line(restored.stderr))
    return paths


def _gate_summary(raw: bytes) -> str:
    """The last non-empty output line of a check, at most 200 characters."""
    lines = [line.strip() for line in raw.decode("utf-8", "replace").splitlines() if line.strip()]
    return (lines[-1] if lines else "no output")[:200]


@_gate_failures
def run_gate_rows(copy: str, rows, *, stop_on_failure: bool) -> list:
    """Run `rows` in `copy`, in order, and return a GateResult per row run.

    Each row's pins must be regular files in `copy` (`patch_gate_check_missing`
    otherwise); its argv runs with cwd `copy`, stdin closed, the gate's
    environment and PATCH_GATE_TIMEOUT seconds (`patch_gate_check_timeout`
    past it, its process group killed). The names row requires a nonempty
    NO_PERSON_DENY before launch; other rows pass on exit 0. A launched row's
    summary is its last output line. With `stop_on_failure` the run stops after the
    first failed row; without it every row runs and every result is kept.
    """
    copy = os.path.abspath(copy)
    results = []
    for name, _, pins, argv, _ in rows:
        if argv is None:
            refuse("patch_gate_check_missing: %s (no program to run)" % name)
        for pin in pins:
            try:
                mode = os.lstat(os.path.join(copy, pin)).st_mode
            except FileNotFoundError:
                mode = 0
            if not stat.S_ISREG(mode):
                refuse("patch_gate_check_missing: %s %s (not a regular file in the scratch tree)" % (name, pin))
        env = _gate_env(copy)
        if name == "core_standards_names" and not env.get("NO_PERSON_DENY"):
            results.append(GateResult(name, False, "NO_PERSON_DENY unset or empty"))
            if stop_on_failure:
                break
            continue
        command = [copy if word == GATE_TREE else word for word in argv]
        process = subprocess.Popen(
            command,
            cwd=copy,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,
        )
        try:
            output, _ = process.communicate(timeout=PATCH_GATE_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, 9)
            except OSError:
                pass
            process.communicate()
            refuse("patch_gate_check_timeout: %s (over %s s)" % (name, PATCH_GATE_TIMEOUT))
        passed = process.returncode == 0
        results.append(GateResult(name, passed, _gate_summary(output)))
        if stop_on_failure and not passed:
            break
    return results


def patched_tree_gate(worktree: str, head: str, patch_bytes: bytes, copy: str, *, keep: bool = False) -> list:
    """Refuse unless every check the patch's paths select passes on `head` plus the patch.

    materialise_tree with the bytes, then run_gate_rows over the selected
    rows, stopping at the first failure, which refuses
    `patch_gate_failed: <name> (<summary>)`. Returns a GateResult per row
    run, `strict_apply` first. `copy` and its HOME are removed when the gate
    ends, unless `keep` (then only the HOME is removed).
    """
    if not patch_bytes:
        refuse("patch_empty: the gate needs the patch's bytes")
    copy = os.path.abspath(copy)
    try:
        start, pins = _gate_applicable(worktree, head)
        paths = _materialise_tree(worktree, head, patch_bytes, copy, pins)
        rows = []
        for row in gate_selected(paths):
            missing = [pin for pin in row[2] if pin not in pins]
            if missing:
                for pin in missing:
                    print("check-patched-tree: skip %s %s (not a regular file at either start %s or construction head)" % (row[0], pin, start))
            else:
                rows.append(row)
        results = [GateResult("strict_apply", True, "applied at %s with --index" % head)]
        results += run_gate_rows(copy, [row for row in rows if row[3] is not None], stop_on_failure=True)
        for result in results:
            if not result.passed:
                refuse("patch_gate_failed: %s (%s)" % (result.name, result.summary))
        return results
    finally:
        if keep:
            _clear_scratch(_gate_home(copy))
        else:
            remove_gate_tree(copy)


def lane_write_roots(settings: str, store: str) -> list:
    """The write roots a lane settings file grants, as written; refuse what cannot be read."""
    unreadable = "receipt_store_lane_writable: %s (%s unreadable)" % (store, settings)
    try:
        doc = json.loads(read_bytes(settings, "lane_settings_unreadable").decode("utf-8"))
        roots = doc["sandbox"]["filesystem"].get("allowWrite", [])
    except (Refusal, UnicodeDecodeError, ValueError, KeyError, TypeError, AttributeError):
        refuse(unreadable)
    if not isinstance(roots, list) or not all(isinstance(root, str) and root.startswith("/") for root in roots):
        refuse("receipt_store_lane_writable: %s (%s names a write root that is not absolute)" % (store, settings))
    return ["/" + root.lstrip("/") for root in roots]


def unresolvable(store: str, path: str, error) -> None:
    refuse("receipt_store_unresolvable: %s (%s: %s)" % (store, path, getattr(error, "strerror", None) or error))


def _probe(path: str, store: str):
    """`os.lstat(path)`, or None when nothing is there; any other failure refuses."""
    try:
        return os.lstat(path)
    except OSError as exc:
        if exc.errno in ABSENT:
            return None
        unresolvable(store, path, exc)


def _identity(path: str, store: str):
    """(st_dev, st_ino) of `path`, symlinks followed, or None when it does not exist."""
    try:
        status = os.stat(path)
    except OSError as error:
        if error.errno in ABSENT:
            return None
        unresolvable(store, path, error)
    return status.st_dev, status.st_ino


def _lineage(path: str):
    """`path`, then each lexical ancestor of it, ending at the filesystem root."""
    while True:
        yield path
        parent = os.path.dirname(path)
        if parent == path:
            return
        path = parent


def _chain(path: str, store: str) -> list:
    """The identities of `path` and of each of its ancestors that exists."""
    found = (_identity(each, store) for each in _lineage(path))
    return [ident for ident in found if ident is not None]


def _store_identity(real: str, store: str) -> tuple:
    """The store's identity and the identity of every ancestor of it, nearest first."""
    chain = []
    for each in _lineage(real):
        ident = _identity(each, store)
        if ident is None:
            unresolvable(store, each, "it no longer exists")
        chain.append(ident)
    return chain[0], chain


def _overlap(root: str, real_id: tuple, real_chain: list, store: str):
    """"contains" when `root` is the store or an ancestor of it, "inside" when it lies within it.

    Compared by file identity, so a case, Unicode or symlink spelling of one
    directory is that directory. A root that does not exist yet is placed by
    its nearest existing ancestor. None when the two do not overlap.
    """
    resolved = os.path.realpath(root)
    ident = _identity(resolved, store)
    if ident is not None and ident in real_chain:
        return "contains"
    if real_id in _chain(resolved, store):
        return "inside"
    return None


def _registry_roots(registry: str, store: str) -> list:
    """The roots a `lane-roots.tsv` lists, read to lane_roots.py's exact format."""

    def unreadable(why: str) -> None:
        refuse("receipt_store_in_lane_root: %s (%s unreadable: %s)" % (store, registry, why))

    try:
        data = read_bytes(registry, "lane_roots_unreadable")
    except Refusal:
        unreadable("not a regular file that can be opened")
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        unreadable("not UTF-8")
    if not lines or lines[0] != LANE_ROOTS_HEADER:
        unreadable("the header is not %r" % LANE_ROOTS_HEADER)
    roots = []
    for number, line in enumerate(lines[1:], 2):
        fields = line.split("\t")
        if len(fields) != 4:
            unreadable("line %d has %d fields, not 4" % (number, len(fields)))
        if not fields[0].startswith("/"):
            unreadable("line %d names a path that is not absolute" % number)
        roots.append(fields[0])
    return roots


def _unique_pairs(pairs: list) -> dict:
    """A JSON object's pairs as a dict; a repeated key raises ValueError."""
    found = {}
    for key, value in pairs:
        if key in found:
            raise ValueError("repeated key %r" % key)
        found[key] = value
    return found


def _adapters_evidence(path: str):
    """The signal that shows the adapters part present, or None when the part is absent.

    Read only when the lane-folders file at `path` is missing. The part is
    present when either signal shows it: an entry of any kind at `adapters`
    beside this reader (`lstat`, so a dangling link counts), or a parts map
    (`layers.json` at the tree root) that assigns any path to the part
    `adapters`. It is absent only when nothing is at `adapters` and the map
    is either not there or valid with no path assigned to that part. Any
    doubt refuses: a signal path that cannot be checked, or a map that is a
    link or not a regular file, cannot be read, is not UTF-8 or not JSON, is
    nested past the parser's limit, repeats a key, or has no `parts` object
    mapping strings to strings.
    """
    here = os.path.dirname(os.path.realpath(__file__))

    def doubt(why) -> None:
        refuse(
            "receipt_lane_folders_unreadable: %s (missing, and the adapters part cannot be ruled out: %s)"
            % (path, why)
        )

    entry = os.path.join(here, ADAPTERS_ENTRY)
    try:
        os.lstat(entry)
    except OSError as exc:
        if exc.errno != errno.ENOENT:
            doubt("%s cannot be checked: %s" % (entry, exc.strerror or exc))
    else:
        return "%s exists" % entry
    layers = os.path.join(os.path.dirname(here), LAYERS_MAP)
    try:
        status = os.lstat(layers)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return None
        doubt("%s cannot be checked: %s" % (layers, exc.strerror or exc))
    if not stat.S_ISREG(status.st_mode):
        doubt("%s is not a regular file" % layers)
    try:
        raw = read_bytes(layers, "unreadable")
    except Refusal:
        doubt("%s cannot be read" % layers)
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except UnicodeDecodeError:
        doubt("%s is not UTF-8" % layers)
    except RecursionError:
        doubt("%s is nested past the parser's limit" % layers)
    except ValueError as exc:
        doubt("%s is not JSON with unique keys: %s" % (layers, exc))
    parts = document.get("parts") if isinstance(document, dict) else None
    if not isinstance(parts, dict) or not all(isinstance(value, str) for value in parts.values()):
        doubt("%s has no parts object mapping strings to strings" % layers)
    if ADAPTERS_PART in parts.values():
        return "%s assigns a path to the part %s" % (layers, ADAPTERS_PART)
    return None


def _lane_folders() -> frozenset:
    """Load the unconditional basename floor once per store check.

    A file that is there is always used, whatever the adapters part's state:
    UTF-8, regular and non-symlink beside this reader's realpath. Strip
    surrounding whitespace; skip blank lines and whole-line comments. Names
    are lowercase ASCII [a-z0-9._-]+, except . and ..; no duplicates or inline
    comments, and at least one name. Invalid or unavailable data never falls
    back to built-in names.

    The file is missing only when `lstat` finds no entry at its path
    (ENOENT), so a dangling symlink is read and refused. A missing file is the
    empty set only where the adapters part is absent (`_adapters_evidence`):
    the loop runs without that part, which owns the file. Where the part is
    present, or its presence is in doubt, a missing file refuses, so deleting
    the file never drops the floor in a tree that has the part. The path is
    checked again after the signals: a file published meanwhile refuses
    rather than being read as missing.
    """
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), LANE_FOLDERS_FILE)

    def unreadable(why) -> None:
        refuse("receipt_lane_folders_unreadable: %s (%s)" % (path, why))

    def missing() -> bool:
        try:
            os.lstat(path)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                return True
            unreadable("cannot be checked: %s" % (exc.strerror or exc))
        return False

    if missing():
        evidence = _adapters_evidence(path)
        if evidence is not None:
            unreadable("missing, and the adapters part is present: %s" % evidence)
        if missing():
            return frozenset()
        unreadable("appeared while the adapters part was checked")
    raw = read_bytes(path, "receipt_lane_folders_unreadable")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        unreadable("not UTF-8")
    names = set()
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not re.fullmatch(r"[a-z0-9._-]+", line) or line in (".", ".."):
            unreadable("line %d is not a lowercase ASCII basename: %r" % (number, line))
        if line in names:
            unreadable("line %d duplicates %r" % (number, line))
        names.add(line)
    if not names:
        unreadable("names no folder")
    return frozenset(names)


def _refuse_lane_root_at(
    ancestor: str, real_id: tuple, real_chain: list, store: str, lane_folders: frozenset
) -> None:
    """Refuse the store when `ancestor` (the store or a directory above it) is lane-writable."""
    name = os.path.basename(ancestor).casefold()
    if name.startswith("handback"):
        refuse("receipt_store_in_handback: %s (a lane may write its hand-back directory)" % store)
    if name in lane_folders:
        refuse("receipt_store_in_lane_root: %s (under %s)" % (store, name))
    if _probe(os.path.join(ancestor, ".git"), store) is not None:
        refuse("receipt_store_in_lane_root: %s (inside the git tree at %s)" % (store, ancestor))
    if (
        _probe(os.path.join(ancestor, "HEAD"), store) is not None
        and _probe(os.path.join(ancestor, "objects"), store) is not None
    ):
        refuse("receipt_store_in_lane_root: %s (inside the git directory at %s)" % (store, ancestor))
    registry = os.path.join(ancestor, LANE_ROOTS)
    if _probe(registry, store) is not None:
        for root in _registry_roots(registry, store):
            where = _overlap(root, real_id, real_chain, store)
            if where == "contains":
                refuse("receipt_store_in_lane_root: %s (under lane root %s)" % (store, root))
            if where == "inside":
                refuse("receipt_store_in_lane_root: %s (lane root %s lies inside the store)" % (store, root))
    # The runner renders each Claude lane's settings beside its store. A store
    # that overlaps any root such a file lets a lane write is not the runner's
    # alone, whatever the runner meant to grant.
    try:
        names = sorted(os.listdir(ancestor))
    except OSError:
        refuse("receipt_store_lane_writable: %s (%s unlistable)" % (store, ancestor))
    for entry in names:
        if not entry.endswith(LANE_SETTINGS):
            continue
        settings = os.path.join(ancestor, entry)
        for root in lane_write_roots(settings, store):
            where = _overlap(root, real_id, real_chain, store)
            if where == "contains":
                refuse("receipt_store_lane_writable: %s (%s lets a lane write %s)" % (store, settings, root))
            if where == "inside":
                refuse(
                    "receipt_store_lane_writable: %s (%s lets a lane write %s, inside the store)"
                    % (store, settings, root)
                )


def _refuse_lane_root_within(real: str, store: str, lane_folders: frozenset) -> None:
    """Refuse the store when a directory below it is a hand-back, lane home, or git directory or tree."""

    def unlistable(error):
        refuse("receipt_unreadable: %s" % getattr(error, "filename", None))

    for root, dirs, files in os.walk(real, followlinks=False, onerror=unlistable):
        if root == real:
            continue
        entries = set(dirs) | set(files)
        name = os.path.basename(root).casefold()
        if name.startswith("handback"):
            refuse("receipt_store_in_handback: %s (contains the hand-back directory %s)" % (store, root))
        if name in lane_folders or name == ".git":
            refuse("receipt_store_in_lane_root: %s (contains %s)" % (store, root))
        if ".git" in entries:
            refuse("receipt_store_in_lane_root: %s (contains the git tree at %s)" % (store, root))
        if "HEAD" in entries and "objects" in entries:
            refuse("receipt_store_in_lane_root: %s (contains the git directory at %s)" % (store, root))


def _without_terminal_dots(path: str) -> str:
    """`path` without the trailing `/` and `/.` components the kernel resolves through its final component.

    Nothing else changes: `..` is never collapsed and interior components stay
    as written, so the result names the entry the kernel reaches. It is never
    shortened to empty or below `/`.
    """
    while True:
        if len(path) > 1 and path.endswith("/"):
            path = path[:-1]
        elif len(path) > 2 and path.endswith("/."):
            path = path[:-2]
        else:
            return path


@named_failures
def check_store(store: str) -> str:
    """Refuse a store that overlaps a lane-writable root the reader can name; return its resolved path."""
    try:
        # Through a trailing `/` or `/.` lstat follows a final symlink, so both
        # are stripped; `..` stays, as an earlier symlink changes where it leads.
        status = os.lstat(_without_terminal_dots(store))
    except OSError as exc:
        if exc.errno in ABSENT:
            refuse("receipt_store_missing: %s" % store)
        unresolvable(store, store, exc)
    if stat.S_ISLNK(status.st_mode):
        refuse("receipt_store_symlink: %s" % store)
    if not stat.S_ISDIR(status.st_mode):
        refuse("receipt_store_missing: %s" % store)
    try:
        real = os.path.realpath(store, strict=True)
    except OSError as exc:
        unresolvable(store, store, exc)
    real_id, real_chain = _store_identity(real, store)
    lane_folders = _lane_folders()
    for ancestor in _lineage(real):
        _refuse_lane_root_at(ancestor, real_id, real_chain, store, lane_folders)
    _refuse_lane_root_within(real, store, lane_folders)
    status = os.stat(real)
    if status.st_uid != os.getuid() or status.st_mode & 0o022:
        refuse("receipt_store_permissions: %s (must be the caller's and not group or other writable)" % store)
    return real


def _root_lines(name: str, reason: str, absolute: bool) -> list:
    """The roots the data file `name` beside this file lists, one per line.

    Blank lines and `#` comments are skipped. With `absolute` every root must
    be an absolute path; without it, a home-relative path with no empty, `.`
    or `..` segment. A missing, symlinked, unreadable or malformed file, or
    one naming no root, refuses as `reason`.
    """
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), name)

    def unreadable(why) -> None:
        refuse("%s: %s (%s)" % (reason, path, why))

    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        unreadable(exc.strerror or exc)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            unreadable("not a regular file")
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError as exc:
        unreadable(exc.strerror or exc)
    finally:
        os.close(fd)
    try:
        text = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        unreadable("not UTF-8")
    roots = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if absolute and not line.startswith("/"):
            unreadable("%r is not an absolute path" % line)
        if not absolute and (line.startswith("/") or any(part in ("", ".", "..") for part in line.split("/"))):
            unreadable("%r is not a home-relative path" % line)
        roots.append(line)
    if not roots:
        unreadable("names no root")
    return roots


def _temp_roots() -> list:
    """The temp roots a gated command refuses: the data file's, then `$TMPDIR`, then gettempdir()."""
    roots = _root_lines(TEMP_ROOTS_FILE, "receipt_temp_roots_unreadable", absolute=True)
    own = os.environ.get("TMPDIR")
    if own:
        roots.append(os.path.abspath(own))
    roots.append(tempfile.gettempdir())
    return roots


def _sandbox_roots() -> list:
    """The Claude sandbox write roots a gated command refuses, under the reader's home directory.

    The home directory is `$HOME`, or the password database's entry when
    `HOME` is unset. It must be absolute, and once resolved it must not be the
    filesystem root, compared by file identity: an empty or all-slash `HOME`
    (which expanduser makes `/`), `/.`, `/tmp/..` or a symlink to `/` would
    place the roots under `/` and leave the reader's own home unchecked. The
    roots are joined onto the resolved home.
    """
    entries = _root_lines(SANDBOX_ROOTS_FILE, "receipt_sandbox_roots_unreadable", absolute=False)
    home = os.path.expanduser("~")
    if not home.startswith("/"):
        refuse("receipt_sandbox_roots_unreadable: no absolute home directory (%r)" % home)
    resolved = os.path.realpath(home)
    try:
        status = os.stat(resolved)
    except OSError as exc:
        if exc.errno not in ABSENT:
            refuse("receipt_sandbox_roots_unreadable: home directory %r (%s)" % (home, exc.strerror or exc))
        status = None
    root = os.stat("/")
    if status is not None and (status.st_dev, status.st_ino) == (root.st_dev, root.st_ino):
        refuse("receipt_sandbox_roots_unreadable: home directory is the filesystem root (%r)" % home)
    return [os.path.join(resolved, entry) for entry in entries]


def _refuse_in_roots(roots: list, real_id, real_chain: list, store: str, name: str, kind: str) -> None:
    """Refuse the store as `name` when it overlaps one of `roots`, compared by file identity."""
    for root in roots:
        where = _overlap(root, real_id, real_chain, store)
        if where == "contains":
            refuse("%s: %s (under %s %s)" % (name, store, kind, root))
        if where == "inside":
            refuse("%s: %s (%s %s lies inside the store)" % (name, store, kind, root))


@named_failures
def check_gated_store(store: str) -> str:
    """The store check both gated commands run first, with no pull request input.

    check_store, then the temp roots and the Claude sandbox write roots, then
    the index and every receipt file in the store against it, refused by the
    names `collect` uses.
    """
    real = check_store(store)
    real_id, real_chain = _store_identity(real, store)
    _refuse_in_roots(_temp_roots(), real_id, real_chain, store, "receipt_store_in_temp_root", "temp root")
    _refuse_in_roots(
        _sandbox_roots(), real_id, real_chain, store, "receipt_store_in_sandbox_root", "Claude sandbox write root"
    )
    indexed_receipts(real)
    return real


@named_failures
def check_store_in_temp_root(store: str) -> None:
    """Refuse a store, made yet or not, that a gated command would refuse as under a temp root.

    `scripts/review run` checks the store it is about to write with this, so a
    run whose receipts could never merge or apply refuses before any lane
    launches. The roots are the gated commands' own (`_temp_roots`). A store
    that does not exist yet is placed by its nearest existing ancestor.
    """
    resolved = os.path.realpath(store)
    _refuse_in_roots(
        _temp_roots(), _identity(resolved, store), _chain(resolved, store), store,
        "receipt_store_in_temp_root", "temp root",
    )


def read_index(store: str) -> set:
    """The (sha256, store-relative path) pairs the review runner recorded."""
    path = os.path.join(store, INDEX)
    if os.path.islink(path):
        refuse("receipt_index_symlink: %s" % path)
    if not os.path.lexists(path):
        refuse("receipt_index_missing: %s (the review runner writes it beside its receipts)" % path)
    try:
        text = read_bytes(path, "receipt_index_unreadable", single_link=True).decode("utf-8")
    except UnicodeDecodeError:
        refuse("receipt_index_unparseable: %s" % path)
    entries = set()
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.split("\t")
        if len(fields) != 7 or not SHA256.fullmatch(fields[0]) or not fields[1]:
            refuse("receipt_index_unparseable: %s line %d" % (path, number))
        entries.add((fields[0], fields[1]))
    return entries


def indexed_receipts(base: str) -> list:
    """Every receipt under the resolved store `base`, as (path, doc), each one the index names.

    A symlinked directory or *.json, or a path that resolves outside the
    store, is refused by name: skipping it would let a blocking receipt hide.
    """
    index = read_index(base)
    found = []

    def unlistable(error):
        refuse("receipt_unreadable: %s" % getattr(error, "filename", None))

    for root, dirs, files in os.walk(base, followlinks=False, onerror=unlistable):
        # Sorted in place so the walk descends in name order on every filesystem,
        # and the first refusal names the same receipt on Linux and macOS.
        dirs.sort()
        for name in dirs:
            path = os.path.join(root, name)
            if os.path.islink(path):
                refuse("receipt_symlink: %s" % path)
        for name in sorted(files):
            if not name.endswith(".json"):
                continue
            path = os.path.join(root, name)
            real = os.path.realpath(path)
            if os.path.islink(path) or os.path.commonpath([base, real]) != base:
                refuse("receipt_symlink: %s" % path)
            if DIVERGENCE_WAIVER.fullmatch(os.path.relpath(path, base).replace(os.sep, "/")):
                # A seat-written D waiver for any pull request, never a receipt;
                # divergence() reads only its own pull request's file.
                continue
            if name != RECEIPT:
                refuse("receipt_unrecognised: %s (only review-run.json written by scripts/review run counts)" % path)
            data = read_bytes(path, "receipt_unparseable", single_link=True)
            digest = hashlib.sha256(data).hexdigest()
            relative = os.path.relpath(path, base).replace(os.sep, "/")
            if (digest, relative) not in index:
                refuse(
                    "receipt_not_indexed: %s sha256=%s (the review runner's index names no receipt with these bytes here)"
                    % (path, digest)
                )
            try:
                doc = json.loads(data.decode("utf-8"))
            except ValueError:
                refuse("receipt_unparseable: %s" % path)
            found.append((path, doc))
    return found


# A run whose lane ran but gave no verdict the gate can count writes one of
# these verdicts. Neither ever counts; a waiver line does not lift them.
FAILED_VERDICTS = ("unparseable", "crashed")
ADJUDICATED_SUFFIX = "-adjudicated"


@named_failures
def adjudications(base: str, found: list) -> dict:
    """Each adjudicated receipt's path, mapped to its adjudication's path.

    `scripts/review adjudicate` writes a seat's reading of an `unparseable`
    receipt `<dir>/review-run.json` as `<dir>-adjudicated/review-run.json`, and
    the original stays. An adjudication counts in the original's place only
    when it names that receipt's path and the sha256 of its exact bytes, the
    original's verdict is `unparseable`, both carry the same lane, served
    model, pull request, reviewed head and round, it names who adjudicated it
    and why, and its verdict is approved or changes_requested. Anything else
    in an `-adjudicated` directory refuses the store by name. A settled
    sibling of an adjudication copies its `adjudicated_from`; it is
    settlements()'s to check, not an adjudication.
    """
    by_path = dict(found)
    superseded = {}
    for path, doc in found:
        relative = os.path.relpath(path, base).replace(os.sep, "/")
        parts = relative.split("/")
        if len(parts) == 2 and parts[0].endswith(SETTLED_SUFFIX):
            continue
        in_directory = len(parts) == 2 and parts[0].endswith(ADJUDICATED_SUFFIX)
        marked = isinstance(doc, dict) and "adjudicated_from" in doc
        if not in_directory and not marked:
            continue

        def invalid(detail, path=path):
            refuse("receipt_adjudication_invalid: %s %s" % (path, detail))

        if not in_directory:
            invalid("is not in a <receipt>%s directory" % ADJUDICATED_SUFFIX)
        if not marked:
            invalid("names no adjudicated_from")
        source = doc["adjudicated_from"]
        original_dir = parts[0][: -len(ADJUDICATED_SUFFIX)]
        expected = "%s/%s" % (original_dir, RECEIPT)
        if not isinstance(source, dict) or source.get("receipt") != expected:
            invalid("adjudicated_from.receipt must be %s" % expected)
        original = os.path.join(base, original_dir, RECEIPT)
        if original not in by_path:
            invalid("adjudicates %s, which is not an indexed receipt in the store" % expected)
        data = read_bytes(original, "receipt_unreadable", single_link=True)
        if hashlib.sha256(data).hexdigest() != source.get("sha256"):
            invalid("adjudicated_from.sha256 is not the sha256 of %s" % expected)
        prior = by_path[original]
        if not isinstance(prior, dict) or prior.get("verdict") != "unparseable":
            invalid(
                "adjudicates a receipt with verdict=%r; only an unparseable one can be adjudicated"
                % (prior.get("verdict") if isinstance(prior, dict) else None)
            )
        for key in ("lane", "served_model", "pr", "reviewed_head", "round"):
            if doc.get(key) != prior.get(key):
                invalid("%s=%r differs from the adjudicated receipt's %r" % (key, doc.get(key), prior.get(key)))
        if doc.get("verdict") not in ("approved", "changes_requested"):
            invalid("verdict=%r" % (doc.get("verdict"),))
        for key in ("adjudicated_by", "adjudication_reason"):
            if not isinstance(doc.get(key), str) or not doc[key].strip():
                invalid("%s is missing" % key)
        superseded[original] = path
    return superseded


SETTLED_SUFFIX = "-settled"
# The settlement forms each evidence tag allows: a probed entry settles on a
# run the runner made (probe-run) or on a settle turn the runner dispatched to a
# review lane of the pull request (lane-probe), a quoted or read one on a quote
# from the raising family. Any other tag, or none (an unparseable BUG, a Minor
# note), has no form.
SETTLE_FORMS = {"probed": ("probe-run", "lane-probe"), "quoted": ("quote",), "read": ("quote",)}
# The key each form nests its record under, beside SETTLE_KEYS.
SETTLE_FORM_KEYS = {"probe-run": "probe", "lane-probe": "lane_probe", "quote": "quote"}
# The one launch kind of each review lane's settle turn: the Claude empirical
# lane runs `claude -p` directly, the Sol lane goes through lane-launch.sh.
# scripts/review dispatches a settle turn by this table and a lane-probe record
# names the settling lane's kind, so a settle never comes from another harness.
SETTLE_LAUNCH_KINDS = {"claude-empirical": "claude-p", "sol": "lane-launch"}
# A lane-probe record's fields, every one required. A carried block's record
# also has `second`, the other family's settle turn, with exactly these fields;
# a harden's record has none (settle_lane_probe_problem). `fix_at` is where the
# claim said the fix landed: null for a bare `lane:<lane>` claim, else its
# suffix text, `fix:<path>` or `test:<path>::<name>` (settle_fix_at_problem).
# The lane-probe settle record carries it too, written once from the claim, and
# every turn record's must equal the record's. A lane-probe settlement written
# before fix_at existed has it on neither the record nor any turn
# (SETTLE_LANE_PROBE_LEGACY_KEYS) and reads as null.
SETTLE_LANE_PROBE_KEYS = (
    "lane", "launch_kind", "served_model", "command", "red", "green", "output_sha256", "output_path",
    "fix_at",
)
SETTLE_LANE_PROBE_LEGACY_KEYS = tuple(key for key in SETTLE_LANE_PROBE_KEYS if key != "fix_at")
SETTLE_PROBE_METHODS = ("reverse-apply", "raised-head+tests")
SETTLE_QUOTE_MIN = ANSWER_HOW_MIN
# A quote record's answer: the raising family's `Settle: fixed — <quote>` line.
SETTLE_ANSWER = re.compile(r"Settle: fixed — (\S.{%d,}?)\s*" % (SETTLE_QUOTE_MIN - 2))
# The keys every settle record carries, beside its one form key.
SETTLE_KEYS = ("kind", "prior", "root", "raised_head", "touched_hunks")
# The fields a settled sibling adds to its source's. `settle_open` is there
# only when a claim was answered open or disagree: a non-empty list, one entry
# per distinct prior, each with exactly SETTLE_OPEN_KEYS (settle_open_problem).
SETTLE_RECORD_FIELDS = ("settled_from", "settled_by", "settle_reason", "settled_at", "settle_open")
SETTLE_OPEN_KEYS = (
    "prior", "root", "answer", "lane", "launch_kind", "served_model", "why", "output_sha256", "output_path",
)
# The fields a settled sibling may hold differently from its source; each is
# re-derived (settlement_partition_problem, the cells check). Every other field
# is the source's, byte for byte.
SETTLE_CHANGED_FIELDS = (
    "fixed_by_delta", "resolved_carried", "blocks_carried", "hardened_carried", "cells", "open_bugs",
)


def canonical(value) -> str:
    """`value` as canonical JSON (sorted keys): how a settled sibling's fields and
    entries are compared with its source's, so 1, 1.0 and true never compare equal."""
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def strip_settle(entry):
    """A settled entry without its `settle` record: the carried entry it moved."""
    if not isinstance(entry, dict):
        return entry
    return {key: value for key, value in entry.items() if key != "settle"}


def settlement_partition_problem(doc: dict, source: dict):
    """Why a settled sibling's lists are not its source's lists re-partitioned, or None.

    With strip(e) the entry without its `settle` key and every entry compared as
    canonical JSON: (1) the source's blocks_carried is, as a multiset, the
    sibling's blocks_carried plus strip of each fixed_by_delta entry; (2) the
    sibling's hardened_carried is the source's exactly; (3) the sibling's
    resolved_carried is the source's (inherited, byte-equal) followed by new
    entries, each carrying `settle`, whose strip is a hardened_carried entry the
    list resolves once; (4) every fixed_by_delta entry carries `settle`.
    """
    lists = {}
    for owner, name in ((source, "blocks_carried"), (doc, "blocks_carried"), (doc, "fixed_by_delta"),
                        (source, "resolved_carried"), (doc, "resolved_carried"), (source, "hardened_carried")):
        value = owner.get(name, [])
        if not isinstance(value, list) or not all(isinstance(entry, dict) for entry in value):
            return "%s%s is not a list of entries" % ("source " if owner is source else "", name)
        lists[(owner is source, name)] = value
    fixed = lists[(False, "fixed_by_delta")]
    if any(not isinstance(entry.get("settle"), dict) for entry in fixed):
        return "a fixed_by_delta entry carries no settle record"
    moved = collections.Counter(canonical(strip_settle(entry)) for entry in fixed)
    kept = collections.Counter(canonical(entry) for entry in lists[(False, "blocks_carried")])
    if collections.Counter(canonical(entry) for entry in lists[(True, "blocks_carried")]) != kept + moved:
        return "blocks_carried is not the source's less the fixed_by_delta entries"
    if ("hardened_carried" in doc) != ("hardened_carried" in source) or canonical(
        doc.get("hardened_carried")
    ) != canonical(source.get("hardened_carried")):
        return "hardened_carried is not the source's"
    inherited = lists[(True, "resolved_carried")]
    resolved = lists[(False, "resolved_carried")]
    if canonical(resolved[: len(inherited)]) != canonical(inherited):
        return "resolved_carried does not start with the source's"
    available = collections.Counter(canonical(entry) for entry in lists[(True, "hardened_carried")])
    taken = collections.Counter(canonical(strip_settle(entry)) for entry in inherited)
    for entry in resolved[len(inherited):]:
        if not isinstance(entry.get("settle"), dict):
            return "a new resolved_carried entry carries no settle record"
        key = canonical(strip_settle(entry))
        taken[key] += 1
        if taken[key] > available[key]:
            return "a new resolved_carried entry is not a hardened_carried entry left to resolve"
    return None


def settle_record_problem(
    entry: dict, doc: dict, *, base: str, directory: str, block: bool, grouped: bool = False, group_evidence=None
):
    """Why one settled entry's `settle` record does not bind and parse, as (why, detail), or None.

    `unbound`: `prior` is not the entry's own id or `root` not its root.
    `form`: `kind` is not a form the entry's own evidence tag allows
    (SETTLE_FORMS), whatever the kind. `raised`: `raised_head` is not an oid.
    `hunks`: `touched_hunks` is not a non-empty list of [[a, n], [b, m]]
    pairs of whole numbers. `probe` and `quote`: the form's record is not
    well formed (shape only: the reader has no object database or region
    bytes to replay it against). Only a lane-probe record may carry
    `fix_at` beside SETTLE_KEYS and its form key; there it must be null or a
    suffix settle_fix_at_problem accepts for the entry's file (`lane_probe`
    otherwise). `lane_probe`: settle_lane_probe_problem,
    which reads the archived lane output under `base` (the store) in
    `directory` (the sibling's directory); `block` says the entry is a
    carried block (fixed_by_delta), which only the raising family's lane
    settles. `grouped` says the entry is a group parent whose group
    settlements has re-derived (settle_group_problem): its form is checked
    against the group's evidence tag (`group_evidence`) in place of its own,
    and its record carries `group` beside the keys above.
    """
    settle = entry["settle"]
    carried = strip_settle(entry)
    ident = carried_id(carried)
    if ident is None or settle.get("prior") != ident:
        return "unbound", "settle.prior %r is not the entry's id %r" % (settle.get("prior"), ident)
    if settle.get("root") != root_of(carried):
        return "unbound", "settle.root %r is not the entry's root %r" % (settle.get("root"), root_of(carried))
    evidence = group_evidence if grouped else carried.get("evidence")
    forms = SETTLE_FORMS.get(evidence) if isinstance(evidence, str) else None
    if forms is None or not any(settle.get("kind") == form for form in forms):
        return "form", "settle.kind %r, its evidence tag %r allows %s" % (
            settle.get("kind"), evidence, " or ".join(forms) if forms else "no settlement form",
        )
    form = settle["kind"]
    raised = settle.get("raised_head")
    if not isinstance(raised, str) or OID.fullmatch(raised) is None:
        return "raised", "settle.raised_head=%r" % (raised,)
    hunks = settle.get("touched_hunks")
    if not (
        isinstance(hunks, list)
        and hunks
        and all(
            isinstance(pair, list)
            and len(pair) == 2
            and all(isinstance(side, list) and len(side) == 2 and all(is_count(part) for part in side) for side in pair)
            for pair in hunks
        )
    ):
        return "hunks", "settle.touched_hunks=%r" % (hunks,)
    form_key = SETTLE_FORM_KEYS[form]
    located = {"fix_at"} if form == "lane-probe" and "fix_at" in settle else set()
    if set(settle) != set(SETTLE_KEYS) | {form_key} | located | ({"group"} if grouped else set()):
        return form_key, "settle keys %s" % sorted(settle)
    if located:
        problem = settle_fix_at_problem(settle["fix_at"], carried.get("file"))
        if problem is not None:
            return form_key, "settle.fix_at: %s" % problem
    if form == "probe-run":
        problem = settle_probe_problem(settle["probe"])
    elif form == "lane-probe":
        problem = settle_lane_probe_problem(settle["lane_probe"], settle, doc, base, directory, block)
    else:
        problem = settle_quote_problem(settle["quote"], carried, doc)
    return None if problem is None else (form_key, problem)


def settle_lane_output(directory: str, prior) -> str:
    """The store-relative path of a lane-probe record's archived lane output:
    `<directory>/settle-<16 hex>.raw`, the hex the start of the sha256 of the
    settled entry's id, so each settled entry has its own copy."""
    return "%s/settle-%s.raw" % (directory, hashlib.sha256(str(prior).encode("utf-8")).hexdigest()[:16])


def settle_lane_second_output(directory: str, prior) -> str:
    """The store-relative path of a block's `second` turn's archived output:
    `<directory>/settle-<16 hex>.second.raw`, beside settle_lane_output's."""
    return "%s/settle-%s.second.raw" % (directory, hashlib.sha256(str(prior).encode("utf-8")).hexdigest()[:16])


# A settle group. An earlier review adapter split one BUG bullet with indented
# sub-bullets into one finding per bullet: the located parent and one carried
# block per sub-bullet, most with no file or line. When the bullet's one tag
# group sat on a line after its sub-bullets, that adapter joined it onto the
# last sub-bullet, so the parent is untagged (evidence None). Such a parent has
# no settlement form of its own and its sub-bullets have no id, so no claim
# could settle any of them. A group settles whole under the parent's one
# claim: the parent's settle record carries `group` (SETTLE_GROUP_KEYS), naming
# the raising round's raw output that settle archived in the sibling's
# directory (settle_group_output) and that output's sha256, and each member
# moves to fixed_by_delta with a group-member record (SETTLE_GROUP_MEMBER_KEYS)
# naming the parent's id and root. No record is trusted for membership: the
# writer and the reader both derive the group with settle_group_members, from
# the archived bytes, which must hash to the raising receipt's result_sha256.
# A reader that predates groups refuses a member's record as `unbound` (it
# names no prior), which is the safe direction.
SETTLE_GROUP_MEMBER = "group-member"
SETTLE_GROUP_KEYS = ("raw_path", "raw_sha256")
SETTLE_GROUP_MEMBER_KEYS = ("kind", "parent", "root")
# A bullet line and a heading line of the raw output, as the review adapter
# reads them (skills/review/review_phase.py `_BULLET` and `_HEADING`; a test
# holds the heading's pattern to the pinned fixture copy). The bullet's first
# group is its indent, its second its text.
SETTLE_GROUP_BULLET = re.compile(r"^(\s*)(?:[-*]|\d+[.)])\s+(.*\S)\s*$")
SETTLE_GROUP_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*(\S(?:.*[^\s#]|.*#(?=\s+#))?|[^\S\n])(?:\s*#+)?"
    r"|\**(FINDINGS|ISSUES|MINOR NOTES|VERDICT|ANALYSIS|SUMMARY|NOTES|RECOMMENDATION)\**\s*:[^\n]*(?:\n\s*)?$"
    r"|\**(FINDINGS|ISSUES|MINOR NOTES|VERDICT|ANALYSIS|SUMMARY|NOTES|RECOMMENDATION)\**"
    r")\s*$",
    re.IGNORECASE,
)
# A tag group's opener and a whole tag group (scripts/review TAG_CANDIDATE),
# and the `[BUG]` or `[SECURITY]` tag a bullet's text may open with.
SETTLE_GROUP_TAG_OPENER = re.compile(r"\[\s*reach\s*:", re.IGNORECASE)
SETTLE_GROUP_TAG = re.compile(r"\[\s*reach\s*:[^\]]*\]", re.IGNORECASE)
SETTLE_GROUP_OPENING_TAG = re.compile(r"\[(BUG|SECURITY)\]\s*", re.IGNORECASE)


def settle_group_output(directory: str, prior) -> str:
    """The store-relative path of a group parent's archived raw output:
    `<directory>/settle-<16 hex>.group.raw`, beside settle_lane_output's."""
    return "%s/settle-%s.group.raw" % (directory, hashlib.sha256(str(prior).encode("utf-8")).hexdigest()[:16])


def settle_group_members(text: str, root, carried, raising_round):
    """The settle group of `root` in a raising round's raw output `text`, as
    (None, (parent, members, evidence)), or (why, None).

    `parent` and `members` index `carried` (the settled round's
    blocks_carried) and `evidence` is the group's evidence tag. Lines are
    `text.splitlines()`. A bullet line is SETTLE_GROUP_BULLET's and a heading
    SETTLE_GROUP_HEADING's; a bullet's text is joined as the adapter joined
    it, each later line that is neither a heading nor a bullet and starts with
    whitespace added after one space, stripped, up to the next heading or
    bullet. The parent is the one bullet whose text, past an opening `[BUG]`
    or `[SECURITY]` tag, opens with the root's `path:line` locator (optionally
    in backticks, then a dash or a colon) and whose description after it
    hashes to the root's hex. Its members are the bullets after it that
    come before the next bullet indented no deeper than it, the next heading
    or the end of the text: each indented deeper. The group's text, every line
    from the parent's to the last before that end, holds exactly one tag
    group, on a line that is no bullet's own line, indented no deeper than the
    shallowest member's marker, and part of a group bullet's joined text; the
    carried entry of that bullet holds the group's evidence. Indents are
    spaces only. Each member's joined text is byte-equal to the description of
    exactly one carried entry, no two members name one entry, none is the
    parent's, and each such entry's raised_round is `raising_round`; exactly
    one carried entry has `root` as its root (the parent's). Nothing else is
    read: not entry order, not description similarity.

    Each miss is one why, by name: root_unmatched, root_ambiguous,
    no_members, indent, sub_bullet_tagged, tag_count, tag_unclosed,
    tag_on_parent, tag_on_sub_bullet, tag_unjoined, tag_indent,
    parent_unmatched, member_unmatched, member_ambiguous, raised_round.
    """
    located = id_locator(root)
    if located is None:
        return "root_unmatched: %r is not an id" % (root,), None
    path, line = located
    digest = root.rpartition("@")[2]
    lines = text.splitlines()
    # Each bullet: [indent, joined text, its own line, every line joined into it].
    bullets: list = []
    headings: list = []
    current = None
    for number, raw in enumerate(lines):
        if SETTLE_GROUP_HEADING.match(raw):
            headings.append(number)
            current = None
            continue
        bullet = SETTLE_GROUP_BULLET.match(raw)
        if bullet:
            current = [bullet.group(1), bullet.group(2), number, [number]]
            bullets.append(current)
        elif current is not None and raw.startswith((" ", "\t")) and raw.strip():
            current[1] = current[1] + " " + raw.strip()
            current[3].append(number)
    locator = re.compile(r"`?%s:%d`?\s*(?:[—–-]|:)\s*" % (re.escape(path), line))
    parents = []
    for index, bullet in enumerate(bullets):
        opening = SETTLE_GROUP_OPENING_TAG.match(bullet[1])
        body = bullet[1][opening.end():] if opening else bullet[1]
        found = locator.match(body)
        if found is None:
            continue
        description = body[found.end():].strip() or body
        if hashlib.sha256(description.encode("utf-8")).hexdigest()[:16] == digest:
            parents.append(index)
    if not parents:
        return "root_unmatched: no bullet of the raw output is %s" % root, None
    if len(parents) > 1:
        return "root_ambiguous: %d bullets of the raw output are %s" % (len(parents), root), None
    at = parents[0]
    indent, _, first, _ = bullets[at]
    end = min(
        [number for number in headings if number > first]
        + [bullet[2] for bullet in bullets[at + 1:] if len(bullet[0]) <= len(indent)]
        + [len(lines)]
    )
    members = [index for index in range(at + 1, len(bullets)) if bullets[index][2] < end]
    if not members:
        return "no_members: the bullet of %s has no sub-bullet" % root, None
    for index in (at, *members):
        if set(bullets[index][0]) - {" "}:
            return "indent: line %d is indented with other than spaces" % (bullets[index][2] + 1), None
    for index in members:
        if SETTLE_GROUP_OPENING_TAG.match(bullets[index][1]):
            return (
                "sub_bullet_tagged: the sub-bullet at line %d opens with a BUG or SECURITY tag; "
                "an open bug is its own finding" % (bullets[index][2] + 1)
            ), None
    tagged = [number for number in range(first, end) if SETTLE_GROUP_TAG_OPENER.search(lines[number])]
    openers = sum(len(SETTLE_GROUP_TAG_OPENER.findall(lines[number])) for number in range(first, end))
    if openers != 1:
        return "tag_count: the group's text holds %d tag groups; a group has exactly one" % openers, None
    where = tagged[-1]
    if len(SETTLE_GROUP_TAG.findall(lines[where])) != 1:
        return "tag_unclosed: the tag group at line %d does not close on its line" % (where + 1), None
    if bullets[at][2] == where:
        return "tag_on_parent: the tag group at line %d sits on the parent's own line" % (where + 1), None
    if any(bullets[index][2] == where for index in members):
        return (
            "tag_on_sub_bullet: the tag group at line %d sits on a sub-bullet's own line; that "
            "sub-bullet is its own finding" % (where + 1)
        ), None
    holder = next((index for index in (at, *members) if where in bullets[index][3]), None)
    if holder is None:
        return "tag_unjoined: the tag group at line %d is no bullet's text" % (where + 1), None
    lead = lines[where][: len(lines[where]) - len(lines[where].lstrip())]
    if set(lead) - {" "}:
        return "indent: line %d is indented with other than spaces" % (where + 1), None
    shallowest = min(len(bullets[index][0]) for index in members)
    if len(lead) > shallowest:
        return (
            "tag_indent: the tag group at line %d is indented %d, deeper than the sub-bullets' "
            "markers (%d); it is a sub-bullet's own text" % (where + 1, len(lead), shallowest)
        ), None
    entries = carried if isinstance(carried, list) else []
    owners = [index for index, entry in enumerate(entries) if isinstance(entry, dict) and root_of(entry) == root]
    if len(owners) != 1:
        return "parent_unmatched: %d carried blocks have the root %s" % (len(owners), root), None
    chosen: list = []
    for index in members:
        hits = [
            number
            for number, entry in enumerate(entries)
            if isinstance(entry, dict) and entry.get("description") == bullets[index][1]
        ]
        if not hits:
            return (
                "member_unmatched: the sub-bullet at line %d is the description of no carried block"
                % (bullets[index][2] + 1)
            ), None
        if len(hits) > 1 or hits[0] in chosen or hits[0] == owners[0]:
            return (
                "member_ambiguous: the sub-bullet at line %d is the description of %s"
                % (bullets[index][2] + 1, "more than one carried block" if len(hits) > 1 else "a block another bullet names")
            ), None
        raised = entries[hits[0]].get("raised_round")
        if type(raised) is not int or type(raising_round) is not int or raised != raising_round:
            return (
                "raised_round: the member at line %d was raised in round %r, not the raising round %r"
                % (bullets[index][2] + 1, raised, raising_round)
            ), None
        chosen.append(hits[0])
    evidence = entries[owners[0] if holder == at else chosen[members.index(holder)]].get("evidence")
    return None, (owners[0], chosen, evidence)


def settle_group_problem(entry: dict, settle: dict, source: dict, base: str, directory: str, earlier: list):
    """A group parent's re-derived group, as (evidence, members), or why it does not hold.

    `members` is a Counter of the members' canonical entries; `evidence` the
    group's tag, for settle_record_problem's form check. The parent's own
    evidence is None (a tagged entry settles alone). `group` has exactly
    SETTLE_GROUP_KEYS; its raw_path is settle_group_output's of `directory`
    and the record's prior. The raising receipt is the earliest of `earlier`
    ((round, adjudicated, document) of the lane's row below this round) at
    the record's raised_head whose findings hold its root. Its result_sha256
    is the record's raw_sha256 and the sha256 of the archived bytes, which
    are UTF-8; settle_group_members over them, the root, the source's
    blocks_carried and the raising receipt's round gives the group, whose
    parent is this entry.
    """
    carried = strip_settle(entry)
    if carried.get("evidence") is not None:
        return "parent_tagged: evidence=%r; a tagged entry settles by its own form" % (carried.get("evidence"),)
    record = settle.get("group")
    if not isinstance(record, dict) or set(record) != set(SETTLE_GROUP_KEYS):
        return "group keys %r" % (sorted(record) if isinstance(record, dict) else record,)
    expected = settle_group_output(directory, settle.get("prior"))
    if record["raw_path"] != expected:
        return "group.raw_path=%r, the archived raw output is %s" % (record["raw_path"], expected)
    root = settle.get("root")
    raising = sorted(
        (
            (number, adjudicated, candidate)
            for number, adjudicated, candidate in earlier
            if candidate.get("reviewed_head") == settle.get("raised_head")
            and any(isinstance(finding, dict) and carried_id(finding) == root for finding in candidate.get("findings") or [])
        ),
        key=lambda item: item[:2],
    )
    if not raising:
        return "no earlier receipt of its row at raised_head %s holds root %s" % (settle.get("raised_head"), root)
    document = raising[0][2]
    digest = document.get("result_sha256")
    if not isinstance(digest, str) or SHA256.fullmatch(digest) is None or record["raw_sha256"] != digest:
        return "group.raw_sha256=%r is not the raising receipt's result_sha256 %r" % (record["raw_sha256"], digest)
    try:
        data = read_bytes(os.path.join(base, expected), "unreadable", single_link=True)
    except Refusal as refusal:
        return "group.raw_path %s (%s)" % (expected, refusal)
    if hashlib.sha256(data).hexdigest() != digest:
        return "the sha256 of %s is not the raising receipt's result_sha256" % expected
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "%s is not UTF-8" % expected
    blocks = source.get("blocks_carried")
    blocks = blocks if isinstance(blocks, list) else []
    problem, derived = settle_group_members(text, root, blocks, document.get("round"))
    if problem is not None:
        return problem
    parent, members, evidence = derived
    if canonical(blocks[parent]) != canonical(carried):
        return "the raw output's parent of %s is another carried block" % root
    return evidence, collections.Counter(canonical(blocks[index]) for index in members)


def settle_turn_problem(record: dict, name: str, base: str, directory: str, prior, output=settle_lane_output):
    """Why a settle turn's record does not name its lane, launch kind, served
    model and archived output, or None. `name` is the record's name in the
    detail (`lane_probe` or `settle_open`).

    The record names the review lane the settle turn ran on (`lane`), that
    lane's one launch kind (SETTLE_LAUNCH_KINDS; not the source receipt's
    lane: a harden the other family settled carries the other lane's kind),
    the model that served the turn (of the lane's family), and the sha256 of
    the lane's raw output with the store-relative path of its archived copy
    (`output`, settle_lane_output unless named, of the sibling's directory
    and `prior`), whose bytes must hash to it. The lane-probe, its `second`
    and the open checks all call this one.
    """
    lane = record["lane"]
    if not isinstance(lane, str) or lane not in SETTLE_LAUNCH_KINDS:
        return "%s.lane=%r is not a review lane" % (name, lane)
    if record["launch_kind"] != SETTLE_LAUNCH_KINDS[lane]:
        return "%s.launch_kind=%r is not lane %s's %s" % (
            name, record["launch_kind"], lane, SETTLE_LAUNCH_KINDS[lane],
        )
    if family(record["served_model"]) != LANE_FAMILY[lane]:
        return "%s.served_model=%r is not lane %s's family" % (name, record["served_model"], lane)
    digest = record["output_sha256"]
    if not isinstance(digest, str) or SHA256.fullmatch(digest) is None:
        return "%s.output_sha256=%r" % (name, digest)
    expected = output(directory, prior)
    if record["output_path"] != expected:
        return "%s.output_path=%r, the archived output is %s" % (name, record["output_path"], expected)
    try:
        data = read_bytes(os.path.join(base, expected), "unreadable", single_link=True)
    except Refusal as refusal:
        return "%s.output_path %s (%s)" % (name, expected, refusal)
    if hashlib.sha256(data).hexdigest() != digest:
        return "%s.output_sha256 is not the sha256 of %s" % (name, expected)
    return None


def settle_lane_probe_problem(lane_probe, settle: dict, doc: dict, base: str, directory: str, block: bool):
    """Why a lane-probe record does not hold, or None.

    The record names the probe command the lane's answer named with its RED
    (non-zero) and GREEN (zero) exits, and the settle turn's lane, launch
    kind, served model and archived output (settle_turn_problem). A carried
    block settles only on the lane of the family that raised it, the family
    of the receipt's lane; a harden settles on either lane. A block's record
    (`block`) has exactly SETTLE_LANE_PROBE_KEYS plus `second`, the other
    family's settle turn, checked as the record is: exactly
    SETTLE_LANE_PROBE_KEYS, its command and exits, its lane's launch kind and
    family, and its archive at settle_lane_second_output; its lane is of the
    family other than the record's. A harden's record has no `second`. A
    block record with no `second` (a single-lane record) does not hold.
    `fix_at` binds the record and every turn: with `fix_at` on the settle
    record, each turn has SETTLE_LANE_PROBE_KEYS and a fix_at equal to the
    settle record's; without it (a legacy settlement, read as null), each turn
    has SETTLE_LANE_PROBE_LEGACY_KEYS. A fix_at on one side only does not hold.
    """
    located = "fix_at" in settle
    turn_keys = set(SETTLE_LANE_PROBE_KEYS if located else SETTLE_LANE_PROBE_LEGACY_KEYS)
    keys = turn_keys | ({"second"} if block else set())
    if not isinstance(lane_probe, dict) or set(lane_probe) != keys:
        return "lane_probe keys %r" % (sorted(lane_probe) if isinstance(lane_probe, dict) else lane_probe,)
    if located and settle_fix_at_differs(lane_probe["fix_at"], settle["fix_at"]):
        return "lane_probe.fix_at=%r is not the settlement's fix_at %r" % (lane_probe["fix_at"], settle["fix_at"])
    problem = settle_lane_exits_problem(lane_probe, "lane_probe")
    if problem is not None:
        return problem
    problem = settle_turn_problem(lane_probe, "lane_probe", base, directory, settle.get("prior"))
    if problem is not None:
        return problem
    lane = lane_probe["lane"]
    raised_by = doc.get("lane")
    if block and LANE_FAMILY[lane] != (LANE_FAMILY.get(raised_by) if isinstance(raised_by, str) else None):
        return "lane_probe.lane=%s settles a block lane %r raised; a block settles only on its raising family's lane" % (
            lane, raised_by,
        )
    if not block:
        return None
    second = lane_probe["second"]
    if not isinstance(second, dict) or set(second) != turn_keys:
        return "lane_probe.second keys %r" % (sorted(second) if isinstance(second, dict) else second,)
    if located and settle_fix_at_differs(second["fix_at"], settle["fix_at"]):
        return "lane_probe.second.fix_at=%r is not the settlement's fix_at %r" % (second["fix_at"], settle["fix_at"])
    problem = settle_lane_exits_problem(second, "lane_probe.second")
    if problem is not None:
        return problem
    problem = settle_turn_problem(
        second, "lane_probe.second", base, directory, settle.get("prior"), output=settle_lane_second_output,
    )
    if problem is not None:
        return problem
    if LANE_FAMILY[second["lane"]] == LANE_FAMILY[lane]:
        return "lane_probe.second.lane=%s is of lane_probe.lane %s's family; a block's second turn is the other family's" % (
            second["lane"], lane,
        )
    return None


def settle_fix_at_differs(turn, settlement) -> bool:
    """Whether a turn record's fix_at is not its settle record's, compared by
    type and value (so no 0, False or "" stands in for null)."""
    return type(turn) is not type(settlement) or turn != settlement


def settle_lane_exits_problem(record: dict, name: str):
    """Why a lane-probe record's (or its `second`'s) command and exits do not
    hold, or None: a non-empty trimmed command on one line, `red` a non-zero
    int and `green` 0, neither a bool. `name` is the record's name in the detail."""
    command = record["command"]
    if not isinstance(command, str) or not command.strip() or command != command.strip() or "\n" in command or "\r" in command:
        return "%s.command=%r (a non-empty command on one line)" % (name, command)
    for key, ok in (("red", lambda code: code != 0), ("green", lambda code: code == 0)):
        code = record[key]
        if not isinstance(code, int) or isinstance(code, bool) or not ok(code):
            return "%s.%s=%r" % (name, key, code)
    return None


def settle_open_problem(doc: dict, base: str, directory: str, moved: set):
    """Why a settled sibling's `settle_open` does not hold, or None.

    Absent means no claim answered open (a T3c-era sibling reads as before).
    Present, it is a non-empty list, and each entry has exactly
    SETTLE_OPEN_KEYS, with `answer` "open" or "disagree", paired with its
    entry and lane: "open" on a carried block by a lane of the raising
    family (the sibling's lane's), "open" on a harden by either lane, and
    "disagree" only on a carried block, by a lane of the other family;
    `prior` the id of an entry the sibling still carries (in blocks_carried, or a hardened_carried entry
    resolved_carried does not resolve, counted as the writer counts) and
    `root` that entry's root; no prior listed twice, and none the sibling
    also moved (`moved`, the settled entries' priors); the turn's lane,
    launch kind, served model and archived output (settle_turn_problem); and
    `why` a non-empty reason on one line. `directory` is the sibling's.
    """
    if "settle_open" not in doc:
        return None
    entries = doc["settle_open"]
    if not isinstance(entries, list) or not entries:
        return "settle_open=%r (a non-empty list)" % (entries,)
    done = collections.Counter(canonical(strip_settle(entry)) for entry in doc.get("resolved_carried", []))
    carried = list(doc.get("blocks_carried", []))
    for entry in doc.get("hardened_carried", []):
        key = canonical(entry)
        if done[key] > 0:
            done[key] -= 1
            continue
        carried.append(entry)
    seen = []
    for record in entries:
        if not isinstance(record, dict) or set(record) != set(SETTLE_OPEN_KEYS):
            return "settle_open keys %r" % (sorted(record) if isinstance(record, dict) else record,)
        if record["answer"] not in ("open", "disagree"):
            return "settle_open.answer=%r" % (record["answer"],)
        prior = record["prior"]
        held = next((entry for entry in carried if carried_id(entry) == prior), None)
        if held is None:
            return "settle_open.prior=%r is not carried by the sibling" % (prior,)
        if record["root"] != root_of(held):
            return "settle_open.root=%r is not the entry's root %r" % (record["root"], root_of(held))
        if prior in seen:
            return "settle_open.prior=%r is listed twice" % (prior,)
        seen.append(prior)
        if prior in moved:
            return "settle_open.prior=%r is also settled" % (prior,)
        problem = settle_turn_problem(record, "settle_open", base, directory, prior)
        if problem is not None:
            return problem
        block = any(carried_id(entry) == prior for entry in doc.get("blocks_carried", []))
        raised_by = doc.get("lane")
        raising = LANE_FAMILY[record["lane"]] == (LANE_FAMILY.get(raised_by) if isinstance(raised_by, str) else None)
        if record["answer"] == "disagree" and not (block and not raising):
            return "settle_open.answer='disagree' on %s by lane %s; a disagreement is the other family's, on a block" % (
                "a block" if block else "a harden", record["lane"],
            )
        if record["answer"] == "open" and block and not raising:
            return "settle_open.answer='open' on a block by lane %s; a block's open answer is its raising family's" % (
                record["lane"],
            )
        why = record["why"]
        if not isinstance(why, str) or not why.strip() or "\n" in why or "\r" in why:
            return "settle_open.why=%r (a non-empty reason on one line)" % (why,)
    return None


def settle_selector_ok(selector) -> bool:
    """Whether `selector` is `test:<repo-relative path>[::<name>]` or
    `probe:<absolute path with a settle segment>`, with no whitespace."""
    if not isinstance(selector, str) or any(character.isspace() for character in selector):
        return False
    kind, _, rest = selector.partition(":")
    if kind == "test":
        path, separator, name = rest.partition("::")
        return path_problem(path) is None and (not separator or (bool(name) and "::" not in name))
    if kind == "probe":
        segments = rest.split("/")
        return rest.startswith("/") and "settle" in segments[1:-1] and ".." not in segments and "" not in segments[1:]
    return False


def settle_fix_at_problem(fix_at, file):
    """Why `fix_at` is not null or a `lane:` claim's one suffix for an entry of
    `file`, or None.

    The suffix is `fix:<path>` or `test:<path>::<name>`, nothing else: the path
    passes path_problem, and neither it nor the name holds whitespace or a
    comma (so a second suffix never parses); the name is non-empty with no
    second `::`; a fix: path is not `file`, the entry's own file.
    """
    if fix_at is None:
        return None
    shape = "%r is not fix:<repo-relative path> or test:<repo-relative path>::<name>" % (fix_at,)
    if not isinstance(fix_at, str):
        return "the suffix %r is not text" % (fix_at,)
    if any(character.isspace() for character in fix_at):
        return "the suffix %s, with no whitespace" % shape
    if "," in fix_at:
        return "the suffix %s: one suffix, with no comma" % shape
    kind, separator, rest = fix_at.partition(":")
    if not separator or kind not in ("fix", "test"):
        return "the suffix %s" % shape
    if kind == "fix":
        problem = path_problem(rest)
        if problem is not None:
            return "the suffix %s (its path is %s)" % (shape, problem)
        if rest == file:
            return "the suffix %r names the entry's own file; fix: names the other file the fix landed in" % (fix_at,)
        return None
    path, marker, name = rest.partition("::")
    problem = path_problem(path)
    if problem is not None:
        return "the suffix %s (its path is %s)" % (shape, problem)
    if not marker or not name or "::" in name:
        return "the suffix %s (a test: suffix names one test)" % shape
    return None


def settle_probe_problem(probe):
    """Why a probe-run record is not well formed, or None."""
    if not isinstance(probe, dict) or set(probe) != {"selector", "method", "unfixed_tree", "head_tree", "red", "green"}:
        return "probe keys %r" % (sorted(probe) if isinstance(probe, dict) else probe,)
    if not settle_selector_ok(probe["selector"]):
        return "probe.selector=%r" % (probe["selector"],)
    if probe["method"] not in SETTLE_PROBE_METHODS:
        return "probe.method=%r" % (probe["method"],)
    for key in ("unfixed_tree", "head_tree"):
        if not isinstance(probe[key], str) or OID.fullmatch(probe[key]) is None:
            return "probe.%s=%r" % (key, probe[key])
    for key, ok in (("red", lambda code: code != 0), ("green", lambda code: code == 0)):
        run = probe[key]
        if not isinstance(run, dict) or not {"exit", "output_sha256"} <= set(run) <= {"exit", "output_sha256", "head_of_output"}:
            return "probe.%s=%r" % (key, run)
        code = run["exit"]
        if not isinstance(code, int) or isinstance(code, bool) or not ok(code):
            return "probe.%s.exit=%r" % (key, code)
        if not isinstance(run["output_sha256"], str) or SHA256.fullmatch(run["output_sha256"]) is None:
            return "probe.%s.output_sha256=%r" % (key, run["output_sha256"])
        if "head_of_output" in run and not isinstance(run["head_of_output"], str):
            return "probe.%s.head_of_output=%r" % (key, run["head_of_output"])
    return None


def settle_quote_problem(quote, carried: dict, doc: dict):
    """Why a quote record is not well formed, or None."""
    keys = {"prompt_sha256", "region", "quote", "answer", "requested_model", "served_model"}
    if not isinstance(quote, dict) or set(quote) != keys:
        return "quote keys %r" % (sorted(quote) if isinstance(quote, dict) else quote,)
    if not isinstance(quote["prompt_sha256"], str) or SHA256.fullmatch(quote["prompt_sha256"]) is None:
        return "quote.prompt_sha256=%r" % (quote["prompt_sha256"],)
    region = quote["region"]
    if not (
        isinstance(region, dict)
        and set(region) == {"file", "first", "last", "sha256"}
        and region["file"] == carried.get("file")
        and is_count(region["first"])
        and region["first"] >= 1
        and is_count(region["last"])
        and region["last"] >= region["first"]
        and isinstance(region["sha256"], str)
        and SHA256.fullmatch(region["sha256"]) is not None
    ):
        return "quote.region=%r" % (region,)
    text = quote["quote"]
    if not isinstance(text, str) or len(text) < SETTLE_QUOTE_MIN or text[:1].isspace():
        return "quote.quote=%r (a quote of %d or more characters)" % (text, SETTLE_QUOTE_MIN)
    answer = quote["answer"]
    if not isinstance(answer, str) or SETTLE_ANSWER.fullmatch(answer) is None or text not in answer:
        return "quote.answer=%r (Settle: fixed — <the quote>)" % (answer,)
    if not isinstance(quote["requested_model"], str) or not quote["requested_model"]:
        return "quote.requested_model=%r" % (quote["requested_model"],)
    if family(quote["served_model"]) is None or family(quote["served_model"]) != family(doc.get("served_model")):
        return "quote.served_model=%r is not the lane's family" % (quote["served_model"],)
    return None


@named_failures
def settlements(base: str, found: list) -> dict:
    """Each settled receipt's path, mapped to its settled sibling's path.

    A settled sibling is `<dir>-settled/review-run.json` beside the receipt
    `<dir>/review-run.json`, one per receipt. Its source (`settled_from`) is
    that receipt, or its adjudication when one is in the store, never another
    settled sibling. It counts in the original's place only when every check
    below holds; anything else in a `-settled` directory, or marked
    `settled_from` anywhere, refuses the store `receipt_settlement_invalid:
    <path> <why>`, the why one of: `directory`, `unmarked`, `chained`,
    `source`, `unindexed`, `digest`, `not_blind` (the source recorded a blind
    violation or no reconcile_base), `record` (settled_by, settle_reason of 20
    or more characters, settled_at), `copied` (a field other than the
    SETTLE_CHANGED_FIELDS differs from the source's), `partition`
    (settlement_partition_problem), then per settled entry (the fixed_by_delta
    entries and the new resolved_carried ones) `unbound`, `form`, `raised`,
    `hunks`, `probe`, `quote`, `lane_probe` (settle_record_problem) and `raised` again when
    no receipt of the lane's row below this round, at `raised_head`, holds
    the root among its findings, a group parent's re-derived group first
    (`group`, settle_group_problem); then `group` for the members: each
    group-member record has exactly SETTLE_GROUP_MEMBER_KEYS and names a group
    parent this sibling settles, and each group's moved members are exactly
    the members its raw output nests, none outside it and none left carried;
    then `open` (settle_open_problem: a
    `settle_open` that is not a non-empty list of well-formed open records of
    entries the sibling still carries; absent reads as none); and last
    `cells` (cells.block and open_bugs not the own block findings plus the
    blocks still carried, or a harden or nit count changed).
    """
    by_path = dict(found)
    settled = {}
    for path, doc in found:
        relative = os.path.relpath(path, base).replace(os.sep, "/")
        parts = relative.split("/")
        in_directory = len(parts) == 2 and parts[0].endswith(SETTLED_SUFFIX)
        marked = isinstance(doc, dict) and "settled_from" in doc
        if not in_directory and not marked:
            continue

        def invalid(why, detail, path=path):
            refuse("receipt_settlement_invalid: %s %s (%s)" % (path, why, detail))

        if not in_directory:
            invalid("directory", "is not in a <receipt>%s directory" % SETTLED_SUFFIX)
        if not marked:
            invalid("unmarked", "names no settled_from")
        source = doc["settled_from"]
        original_dir = parts[0][: -len(SETTLED_SUFFIX)]
        named = source.get("receipt") if isinstance(source, dict) else None
        named_dir = named.split("/")[0] if isinstance(named, str) else ""
        if original_dir.endswith(SETTLED_SUFFIX) or named_dir.endswith(SETTLED_SUFFIX):
            invalid("chained", "settles a settled sibling; a receipt has one sibling, from its original or adjudication")
        if original_dir.endswith(ADJUDICATED_SUFFIX):
            invalid("source", "sits beside an adjudication; the sibling of <dir> is <dir>%s" % SETTLED_SUFFIX)
        if original_dir.endswith(REPARSED_SUFFIX):
            invalid("source", "sits beside a reparse; a reparsed receipt is never settled")
        original = "%s/%s" % (original_dir, RECEIPT)
        adjudicated = "%s%s/%s" % (original_dir, ADJUDICATED_SUFFIX, RECEIPT)
        expected = adjudicated if os.path.join(base, adjudicated) in by_path else original
        if not isinstance(source, dict) or set(source) != {"receipt", "sha256"} or named != expected:
            invalid("source", "settled_from must be {receipt: %s, sha256}" % expected)
        if os.path.join(base, original) not in by_path:
            invalid("unindexed", "settles %s, which is not an indexed receipt in the store" % original)
        source_path = os.path.join(base, expected)
        data = read_bytes(source_path, "receipt_unreadable", single_link=True)
        if hashlib.sha256(data).hexdigest() != source.get("sha256"):
            invalid("digest", "settled_from.sha256 is not the sha256 of %s" % expected)
        prior = by_path[source_path]
        if not isinstance(prior, dict):
            invalid("source", "%s is not a JSON object" % expected)
        fixed_before = prior.get("fixed_by_delta")
        if "settled_from" in prior or (fixed_before is not None and fixed_before != []):
            invalid("chained", "its source %s carries settled_from or fixed_by_delta" % expected)
        violated = prior.get("blind_violated")
        base_oid = prior.get("reconcile_base")
        if ("blind_violated" in prior and violated != []) or not isinstance(base_oid, str) or OID.fullmatch(base_oid) is None:
            invalid("not_blind", "its source recorded blind_violated=%r reconcile_base=%r" % (violated, base_oid))
        for key in ("settled_by", "settled_at"):
            if not isinstance(doc.get(key), str) or not doc[key].strip():
                invalid("record", "%s is missing" % key)
        reason = doc.get("settle_reason")
        if not isinstance(reason, str) or len(reason) < ANSWER_HOW_MIN or reason[:1].isspace():
            invalid("record", "settle_reason=%r (a reason of %d or more characters)" % (reason, ANSWER_HOW_MIN))
        for key in sorted((set(prior) | set(doc)) - set(SETTLE_RECORD_FIELDS) - set(SETTLE_CHANGED_FIELDS)):
            if (key in doc) != (key in prior) or canonical(doc.get(key)) != canonical(prior.get(key)):
                invalid("copied", "%s differs from %s" % (key, expected))
        problem = settlement_partition_problem(doc, prior)
        if problem is not None:
            invalid("partition", problem)
        inherited = len(prior.get("resolved_carried", []))
        # The lane's earlier receipts: its row's directories below this round.
        row = re.fullmatch(r"(.+)-r([1-9][0-9]*)", original_dir)
        earlier = []
        if row is not None:
            shape = re.compile(re.escape(row.group(1)) + r"-r([1-9][0-9]*)(%s)?" % re.escape(ADJUDICATED_SUFFIX))
            for candidate_path, candidate in found:
                name = os.path.relpath(candidate_path, base).replace(os.sep, "/").split("/")[0]
                match = shape.fullmatch(name)
                if match is not None and int(match.group(1)) < int(row.group(2)) and isinstance(candidate, dict):
                    earlier.append((int(match.group(1)), bool(match.group(2)), candidate))
        moved = [
            *((True, entry) for entry in doc.get("fixed_by_delta", [])),
            *((False, entry) for entry in doc.get("resolved_carried", [])[inherited:]),
        ]
        settled_priors = set()
        # Each group parent's id: its root and its re-derived members.
        groups = {}
        for block, entry in moved:
            settle = entry["settle"]
            if block and settle.get("kind") == SETTLE_GROUP_MEMBER:
                continue
            grouped = block and "group" in settle
            group_evidence = None
            if grouped:
                derived = settle_group_problem(entry, settle, prior, base, parts[0], earlier)
                if isinstance(derived, str):
                    invalid("group", "%s %s" % (entry_locator(entry), derived))
                group_evidence, members = derived
            problem = settle_record_problem(
                entry, doc, base=base, directory=parts[0], block=block, grouped=grouped, group_evidence=group_evidence
            )
            if problem is not None:
                invalid(problem[0], "%s %s" % (entry_locator(entry), problem[1]))
            settle = entry["settle"]
            settled_priors.add(settle["prior"])
            if grouped:
                groups[settle["prior"]] = (settle["root"], members)
            if not any(
                candidate.get("reviewed_head") == settle["raised_head"]
                and any(
                    isinstance(finding, dict) and carried_id(finding) == settle["root"]
                    for finding in candidate.get("findings") or []
                )
                for _, _, candidate in earlier
            ):
                invalid("raised", "%s no earlier receipt of its row at raised_head %s holds root %s" % (
                    entry_locator(entry), settle["raised_head"], settle["root"],
                ))
        # The members: each names a group parent settled here, and each group
        # moves exactly the members its raw output nests.
        moved_members = {parent: collections.Counter() for parent in groups}
        for entry in doc.get("fixed_by_delta", []):
            settle = entry["settle"]
            if settle.get("kind") != SETTLE_GROUP_MEMBER:
                continue
            if set(settle) != set(SETTLE_GROUP_MEMBER_KEYS):
                invalid("group", "%s group-member keys %s" % (entry_locator(entry), sorted(settle)))
            parent = settle.get("parent")
            if not isinstance(parent, str) or parent not in groups or groups[parent][0] != settle.get("root"):
                invalid("group", "%s moves as a member of %r, which no group parent of this sibling settles" % (
                    entry_locator(entry), parent,
                ))
            moved_members[parent][canonical(strip_settle(entry))] += 1
        for parent, (_, members) in groups.items():
            if moved_members[parent] - members:
                invalid("group", "the group of %s moves a block its raising round's raw output does not nest" % parent)
            if members - moved_members[parent]:
                invalid("group", "the group of %s leaves %d of its members carried; a group moves whole" % (
                    parent, sum((members - moved_members[parent]).values()),
                ))
        problem = settle_open_problem(doc, base, parts[0], settled_priors)
        if problem is not None:
            invalid("open", problem)
        cells, source_cells = doc.get("cells"), prior.get("cells")
        findings = doc.get("findings")
        if not (
            isinstance(cells, dict)
            and isinstance(source_cells, dict)
            and set(cells) == set(CELLS)
            and all(is_count(cells[name]) for name in CELLS)
            and isinstance(findings, list)
            and cells["block"] == sum(1 for entry in findings if isinstance(entry, dict) and entry.get("cell") == "block")
            + len(doc.get("blocks_carried", []))
            and all(canonical(cells[name]) == canonical(source_cells.get(name)) for name in CELLS if name != "block")
            and doc.get("open_bugs") == cells["block"]
            and is_count(doc.get("open_bugs"))
        ):
            invalid("cells", "cells=%r open_bugs=%r are not recomputed from the settled lists" % (
                cells, doc.get("open_bugs"),
            ))
        settled[os.path.join(base, original)] = path
    return settled


# `scripts/review reparse` re-reads a parsed receipt's verified raw output with
# the adapter pinned now and writes `<dir>-reparsed/review-run.json` beside
# `<dir>/review-run.json`; the original and its index line stay.
REPARSED_SUFFIX = "-reparsed"
# The fields a reparse rebuilds; every other field is its original's, byte for
# byte (canonical JSON).
REPARSE_CHANGED_FIELDS = (
    "verdict", "open_bugs", "findings", "cells", "hardened_carried", "nits_carried",
    "blocks_carried", "reconcile_diff_sha256", "prior_receipt",
)
# The fields a reparse adds: the receipt it re-read, and the adapter it read with
# (a record only).
REPARSE_ADDED_FIELDS = ("reparsed_from", "reparsed_adapter_sha256")
# A receipt directory the runner or a seat command writes: <target>-<lane>-r<N>,
# with at most one sibling suffix.
RECEIPT_DIRECTORY = re.compile(
    r"(?P<row>.+)-r(?P<round>[1-9][0-9]*)(?P<suffix>-adjudicated|-settled|-reparsed)?"
)


def parsed_receipt(doc) -> bool:
    """Whether `doc` is an original receipt whose lane's output the adapter parsed."""
    return (
        isinstance(doc, dict)
        and doc.get("verdict") in ("approved", "changes_requested")
        and not any(key in doc for key in ("failure", "adjudicated_from", "settled_from", "reparsed_from"))
    )


@named_failures
def reparsings(base: str, found: list) -> tuple:
    """Each reparsed receipt's path mapped to its reparse's path, and the reparses ignored.

    A reparse is `<dir>-reparsed/review-run.json` beside the receipt
    `<dir>/review-run.json`, marked `reparsed_from` {receipt, sha256}. When its
    `result_sha256` differs from the original's it re-read other bytes than
    the lane's output: it is ignored (the second set; every reader skips it)
    and the original stands. Otherwise it counts in the original's place only
    when every check below holds; anything else in a `-reparsed` directory, or
    marked `reparsed_from` anywhere, refuses the store `receipt_reparse_invalid:
    <path> <why> (<detail>)`, the why one of `directory`, `unmarked`, `chained`
    (it reparses a sibling), `source` (reparsed_from is not {receipt:
    <dir>/review-run.json, sha256}, the original is not a parsed receipt, or it
    also has an adjudicated or settled sibling), `unindexed`, `digest`,
    `copied` (a field outside REPARSE_CHANGED_FIELDS and REPARSE_ADDED_FIELDS
    differs from the original's) and `cells` (the cells are not its findings'
    counts plus its carried blocks, or open_bugs is not cells.block).
    """
    by_path = dict(found)
    superseded = {}
    ignored = set()
    for path, doc in found:
        relative = os.path.relpath(path, base).replace(os.sep, "/")
        parts = relative.split("/")
        in_directory = len(parts) == 2 and parts[0].endswith(REPARSED_SUFFIX)
        marked = isinstance(doc, dict) and "reparsed_from" in doc
        if not in_directory and not marked:
            continue

        def invalid(why, detail, path=path):
            refuse("receipt_reparse_invalid: %s %s (%s)" % (path, why, detail))

        if not in_directory:
            invalid("directory", "is not in a <receipt>%s directory" % REPARSED_SUFFIX)
        if not marked:
            invalid("unmarked", "names no reparsed_from")
        original_dir = parts[0][: -len(REPARSED_SUFFIX)]
        if original_dir.endswith((REPARSED_SUFFIX, ADJUDICATED_SUFFIX, SETTLED_SUFFIX)):
            invalid("chained", "reparses a sibling; only an original receipt is reparsed")
        source = doc["reparsed_from"]
        expected = "%s/%s" % (original_dir, RECEIPT)
        if not isinstance(source, dict) or set(source) != {"receipt", "sha256"} or source.get("receipt") != expected:
            invalid("source", "reparsed_from must be {receipt: %s, sha256}" % expected)
        original = os.path.join(base, original_dir, RECEIPT)
        if original not in by_path:
            invalid("unindexed", "reparses %s, which is not an indexed receipt in the store" % expected)
        prior = by_path[original]
        # Checked first: a reparse of other bytes than the lane's output is
        # never read in the original's place, and the original stands.
        recorded = prior.get("result_sha256") if isinstance(prior, dict) else None
        if not (isinstance(recorded, str) and SHA256.fullmatch(recorded) and doc.get("result_sha256") == recorded):
            ignored.add(path)
            continue
        data = read_bytes(original, "receipt_unreadable", single_link=True)
        if hashlib.sha256(data).hexdigest() != source.get("sha256"):
            invalid("digest", "reparsed_from.sha256 is not the sha256 of %s" % expected)
        if not parsed_receipt(prior):
            invalid("source", "%s is not a parsed receipt (verdict=%r)" % (expected, prior.get("verdict")))
        for suffix in (ADJUDICATED_SUFFIX, SETTLED_SUFFIX):
            if os.path.join(base, original_dir + suffix, RECEIPT) in by_path:
                invalid("source", "%s also has a %s sibling" % (expected, suffix))
        for key in sorted((set(prior) | set(doc)) - set(REPARSE_CHANGED_FIELDS) - set(REPARSE_ADDED_FIELDS)):
            if (key in doc) != (key in prior) or canonical(doc.get(key)) != canonical(prior.get(key)):
                invalid("copied", "%s differs from %s" % (key, expected))
        cells, findings, carried = doc.get("cells"), doc.get("findings"), doc.get("blocks_carried", [])
        counted = (
            isinstance(cells, dict)
            and set(cells) == set(CELLS)
            and all(is_count(cells[name]) for name in CELLS)
            and isinstance(findings, list)
            and isinstance(carried, list)
        )
        if counted:
            own = {
                name: sum(1 for entry in findings if isinstance(entry, dict) and entry.get("cell") == name)
                for name in CELLS
            }
            counted = (
                cells["block"] == own["block"] + len(carried)
                and cells["harden"] == own["harden"]
                and cells["nit"] == own["nit"]
                and is_count(doc.get("open_bugs"))
                and doc.get("open_bugs") == cells["block"]
                and doc.get("verdict") in ("approved", "changes_requested")
            )
        if not counted:
            invalid("cells", "cells=%r open_bugs=%r are not recomputed from its findings and carried blocks" % (
                cells, doc.get("open_bugs"),
            ))
        superseded[original] = path
    return superseded, ignored


def reparse_stale(base: str, found: list, skipped: set) -> set:
    """The read receipts carried from a reading a reparse replaced.

    Receipts are grouped by their directory's row (`<target>-<lane>`) and
    round. In a row whose lowest reparsed round is k, round M > k is fresh only
    when its read receipt's `prior_receipt` names the read receipt of round
    M-1, by store-relative path and sha256, and round M-1 is fresh; round k is
    fresh. Every other round above k is stale (one bound to the replaced
    original, one with no `prior_receipt`, one with no round below it).
    """
    rows = {}
    for path, doc in found:
        if path in skipped:
            continue
        parts = os.path.relpath(path, base).replace(os.sep, "/").split("/")
        if len(parts) != 2 or parts[1] != RECEIPT:
            continue
        match = RECEIPT_DIRECTORY.fullmatch(parts[0])
        if match is None:
            continue
        rounds = rows.setdefault(match.group("row"), {})
        rounds[int(match.group("round"))] = (path, doc, match.group("suffix") == REPARSED_SUFFIX)
    stale = set()
    for rounds in rows.values():
        reparsed = sorted(number for number, (_, _, is_reparse) in rounds.items() if is_reparse)
        if not reparsed:
            continue
        fresh = True
        for number in sorted(number for number in rounds if number > reparsed[0]):
            path, doc, _ = rounds[number]
            below = rounds.get(number - 1)
            if fresh and below is not None:
                binding = doc.get("prior_receipt") if isinstance(doc, dict) else None
                expected = {
                    "receipt": os.path.relpath(below[0], base).replace(os.sep, "/"),
                    "sha256": hashlib.sha256(read_bytes(below[0], "receipt_unreadable", single_link=True)).hexdigest(),
                }
                fresh = isinstance(binding, dict) and canonical(binding) == canonical(expected)
            else:
                fresh = False
            if not fresh:
                stale.add(path)
    return stale


def refuse_chain_stale(path: str, lane, doc) -> None:
    """Refuse a gate reader's own receipt that reparse_stale named."""
    refuse(
        "receipt_reparse_chain_stale: %s (lane %s round %s was carried from a replaced reading; reparse it)"
        % (path, lane, doc.get("round") if isinstance(doc, dict) else None)
    )


def read_in_place(base: str, found: list) -> tuple:
    """The receipts a reader skips, the settled siblings it reads and the stale ones,
    as (skipped, siblings, stale).

    An adjudicated receipt is read through its adjudication; a settled one,
    and the adjudication it settled, through its verified settled sibling;
    a reparsed one through its reparse when both hold the same result_sha256
    (adjudications, settlements, reparsings): each refuses the store on an
    invalid one. A reparse whose result_sha256 differs is skipped and its
    original read. `stale` holds the read receipts carried from a replaced
    reading (reparse_stale); a gate reader refuses its own target's.
    """
    superseded = adjudications(base, found)
    settled = settlements(base, found)
    reparsed, ignored = reparsings(base, found)
    skipped = set(superseded) | set(settled) | set(reparsed) | ignored
    for original in settled:
        if original in superseded:
            skipped.add(superseded[original])
    return skipped, set(settled.values()), reparse_stale(base, found, skipped)


@named_failures
def collect(store: str) -> list:
    """Every receipt in the store, as (path, doc), after the store and index checks."""
    found = indexed_receipts(check_store(store))
    if not found:
        refuse("receipt_missing: no receipt under %s" % store)
    return found


def refuse_below_tier(path: str, doc: dict, fam: str, required: str, culprits: list, pr_files_sha256) -> None:
    """Refuse a counted receipt that does not reach the tier the files need.

    A legacy receipt (no `tier`) reads as docs and gets the floor compare and
    one model check: served by a previous Claude pin (an entry of
    RETIRED_CLAUDE_MODELS, whatever its tier, as served_matches reads it), it
    counts only while the gate's clock is strictly before that entry's sunset,
    and a sunset that does not parse refuses. Its requested model is not read,
    and a legacy receipt served by any other model is not checked further. A
    tiered receipt must also name its family's lane, be served by its
    tier's and lane's model, carry a ranked effort (Claude) or thinking (GPT)
    word at least its tier's, and, at merge, name the gate's file digest. The
    served and requested models go through lane_model_refusal, which also
    counts the lane's own previous pin (for Claude, the tier's) until its
    sunset.
    """
    try:
        tier, legacy = tier_of_receipt(doc)
    except Refusal:
        refuse("receipt_tier_invalid: %s tier=%r" % (path, doc.get("tier")))
    if TIER_RANK[tier] < TIER_RANK[required]:
        missing = " (tier missing, read as docs)" if legacy else ""
        named = " (%s)" % culprit_note(culprits) if culprits else ""
        refuse(
            "receipt_tier_below_diff: %s tier=%s%s, the pull request's files need %s%s"
            % (path, tier, missing, required, named)
        )
    served = doc.get("served_model")
    if legacy:
        for previous, sunset_text in RETIRED_CLAUDE_MODELS.values():
            if not served_matches(previous, served):
                continue
            sunset = sunset_instant(sunset_text)
            if sunset is None:
                why = "has a sunset %r that does not parse" % (sunset_text,)
            elif not gate_now() < sunset:
                why = "stopped counting at its sunset %s" % sunset_text
            else:
                continue
            refuse(
                "receipt_tier_model_mismatch: %s tier=%s (tier missing, read as docs) served_model=%s, "
                "the previous pin %s %s" % (path, tier, served, previous, why)
            )
        return
    lane = doc.get("lane")
    if fam == "claude":
        if lane != "claude-empirical":
            refuse("receipt_tier_lane_invalid: %s tier=%s lane=%r, needs lane claude-empirical" % (path, tier, lane))
        value, need = doc.get("requested_effort"), TIERS[tier]["claude_effort"]
        below = "receipt_tier_effort_below: %s tier=%s requested_effort=%r%s, needs %s or higher"
    else:
        if lane not in ("sol", "codex"):
            refuse("receipt_tier_lane_invalid: %s tier=%s lane=%r, needs lane sol or codex" % (path, tier, lane))
        value, need = doc.get("requested_thinking"), TIERS[tier][lane]
        below = "receipt_tier_thinking_below: %s tier=%s lane=" + lane + " requested_thinking=%r%s, needs %s or higher"
    why = lane_model_refusal(lane, tier, served, doc.get("requested_model"))
    if why is not None:
        refuse(
            "receipt_tier_model_mismatch: %s tier=%s lane=%s served_model=%s, %s"
            % (path, tier, lane, served, why)
        )
    got = word_rank(value)
    if got is None:
        refuse(below % (path, tier, value, " (not a ranked word)", need))
    if got < THINKING_RANK[need]:
        refuse(below % (path, tier, value, "", need))
    if pr_files_sha256 is not None and doc.get("changed_files_sha256") != pr_files_sha256:
        refuse(
            "receipt_changed_files_mismatch: %s changed_files_sha256=%r, the pull request's files hash to %s"
            % (path, doc.get("changed_files_sha256"), pr_files_sha256)
        )


@named_failures
def sol_refusal_problem(path: str, store: str, number: int, doc: dict):
    """Why a failed receipt is not a counting Sol refusal record; None when it is.

    The caller has already held it to the pull request, its repository and
    the head. It counts only as the receipt `scripts/review run` writes for a
    Sol round the provider refused twice: the store path
    `pr-<number>-sol-r<R>/review-run.json` (no adjudicated, settled or
    reparsed suffix), lane `sol`, verdict `crashed`, served_model null, a
    `refusal` of exactly {schema, code, attempts} with schema
    SOL_REFUSAL_SCHEMA and code SOL_REFUSAL_CODE, a failure reason that is
    `<SOL_REFUSED_TWICE>: code=<code>` or begins with it and a space, and two
    attempts, the original brief's then the rephrased brief's, each with
    exactly SOL_REFUSAL_ATTEMPT_KEYS, non-empty paths and 64-hex digests, the
    two brief digests distinct and the two events digests distinct.
    """
    relative = os.path.relpath(path, os.path.realpath(store)).replace(os.sep, "/")
    if re.fullmatch(r"pr-%d-sol-r[1-9][0-9]*/%s" % (number, re.escape(RECEIPT)), relative) is None:
        return "directory"
    if doc.get("lane") != "sol" or doc.get("verdict") != "crashed" or doc.get("served_model") is not None:
        return "lane"
    refusal = doc.get("refusal")
    if (
        not isinstance(refusal, dict)
        or set(refusal) != {"schema", "code", "attempts"}
        or refusal["schema"] != SOL_REFUSAL_SCHEMA
    ):
        return "refusal"
    code = refusal["code"]
    if code != SOL_REFUSAL_CODE:
        return "code"
    failure = doc.get("failure")
    reason = failure.get("reason") if isinstance(failure, dict) else None
    prefix = "%s: code=%s" % (SOL_REFUSED_TWICE, code)
    if not isinstance(reason, str) or not (reason == prefix or reason.startswith(prefix + " ")):
        return "reason"
    attempts = refusal["attempts"]
    if not isinstance(attempts, list) or len(attempts) != len(SOL_REFUSAL_BRIEFS):
        return "attempts"
    for attempt, brief in zip(attempts, SOL_REFUSAL_BRIEFS):
        if (
            not isinstance(attempt, dict)
            or set(attempt) != SOL_REFUSAL_ATTEMPT_KEYS
            or attempt["brief"] != brief
        ):
            return "attempts"
        for key in ("brief_path", "events_path"):
            if not isinstance(attempt[key], str) or not attempt[key]:
                return "attempts"
        for key in ("brief_sha256", "events_sha256"):
            if not isinstance(attempt[key], str) or SHA256.fullmatch(attempt[key]) is None:
                return "digest"
    for key in ("brief_sha256", "events_sha256"):
        if len({attempt[key] for attempt in attempts}) != len(attempts):
            return "digest"
    return None


def sol_refused_line(refusals: list, sha: str) -> str:
    """The pull request body line a merge on the Sol refusal pair needs.

    `refusals` holds the (path, document) of each counted refusal record on
    `sha` (current_receipts' `sol_refused`); the latest round's record is
    read. The line names the head, the code, both runs' events digests and
    the election's date (SOL_REFUSED_LINE); it is derived, never typed.
    """
    def round_of(entry):
        return int(os.path.basename(os.path.dirname(entry[0])).rsplit("-r", 1)[1])

    _, doc = max(refusals, key=round_of)
    refusal = doc["refusal"]
    original, rephrased = refusal["attempts"]
    return SOL_REFUSED_LINE % (
        sha, refusal["code"], original["events_sha256"], rephrased["events_sha256"],
        SOL_REFUSAL_ELECTION,
    )


def _settled_carry_rounds(found: list, siblings: set, store: str, number: int) -> dict:
    """Latest verified settling directory round by (reviewed head, lane, id/root).

    `siblings` comes from read_in_place, which verifies the sibling and its
    entry bindings. Inherited resolutions have no new settlement evidence.
    An unreadable directory round or lane contributes no clearing authority.
    """
    by_path = dict(found)
    settled_rounds = {}
    for path, doc in found:
        if path not in siblings or not is_pr(doc.get("pr"), number):
            continue
        head = doc.get("reviewed_head")
        round_number = _receipt_directory_round(path, store)
        lane = _receipt_directory_lane(path, store, number, doc.get("lane"), family(doc.get("served_model")))
        if not isinstance(head, str) or OID.fullmatch(head) is None or round_number is None or lane not in LANE_FAMILY:
            continue
        source = by_path[os.path.join(os.path.realpath(store), doc["settled_from"]["receipt"])]
        inherited = len(source.get("resolved_carried", []))
        for entry in [*doc.get("fixed_by_delta", []), *doc.get("resolved_carried", [])[inherited:]]:
            for ident in (carried_id(entry), root_of(entry)):
                if ident is not None:
                    key = (head, lane, ident)
                    settled_rounds[key] = max(settled_rounds.get(key, 0), round_number)
    return settled_rounds


def _settled_carry_state(
    doc: dict, settled_rounds: dict, *, lane: str, round_number: int | None, harden: list,
) -> tuple:
    """Effective BUG count, open carries and hardens; never adjust the raw document.

    Validation must read the original receipt before this projection. Always
    recompute from its own open_bugs and blocks_carried, so repeated reads
    cannot subtract twice. Own findings and the settling round never clear.
    """
    head = doc.get("reviewed_head")

    def still_open(entry):
        settling_round = max(
            (settled_rounds.get((head, lane, ident), 0)
             for ident in (carried_id(entry), root_of(entry)) if ident is not None),
            default=0,
        )
        return not (is_count(round_number) and 0 < round_number < settling_round)

    carried_blocks = (doc.get("blocks_carried") or []) if "severity_rubric" in doc else []
    open_carried = [entry for entry in carried_blocks if still_open(entry)]
    bugs = doc["open_bugs"] - (len(carried_blocks) - len(open_carried))
    harden = [entry for entry in harden if entry["seen_state"] == "own" or still_open(entry)]
    return bugs, open_carried, harden


def current_receipts(
    store: str,
    sha: str,
    number: int,
    *,
    files: list | None = None,
    pr_files_sha256: str | None = None,
    patch_sha256: str | None = None,
    unparseable: list | None = None,
    unlocated: list | None = None,
    allow_single_family_docs: bool = False,
    pr_repo: str | None = None,
    repository: str | None = None,
    open_blocks: list | None = None,
    allow_sol_refused: bool = False,
    sol_refused: list | None = None,
    selected: list | None = None,
) -> list:
    """The receipts on `sha`, as (path, family, open_bugs, harden), after every check.

    A verified settled sibling of this lane on this head also clears matching
    carried entries in earlier directory rounds, by exact id or residual_root.
    Only fixed_by_delta and non-inherited resolved_carried entries clear them.
    Counts and selected display documents exclude cleared carries; own findings
    never clear this way. Validation and cell re-derivation still read the
    original receipts.

    `harden` lists a rubric receipt's harden entries (rubric_harden), and is
    empty for a legacy receipt. When `unparseable` is a list, it gains a
    (path, entry) pair for every current receipt's block finding whose tags
    the runner could not read (UNPARSEABLE_REASONS). When `unlocated` is a
    list, it gains a (path, entry) pair for every current rubric receipt's
    block finding with no file or no line (unlocated_blocks). When
    `open_blocks` is a list, it gains (path, round, open_bugs, entries) for
    every current receipt whose open_bugs is above 0: `round` is the
    receipt's `round` as recorded, and `entries` its block entries as
    (own, entry) pairs, a copy of each: this round's `findings` whose cell is
    block (own True), then its `blocks_carried` (own False, each with its
    `raised_round` when it records one). A legacy receipt (no
    severity_rubric) lists none. The apply's owner-waiver check reads it.

    Refuses unless receipts from both families name `sha`, except when the
    merge caller explicitly allows one Claude-family receipt and every changed
    path is docs-tier and on the record-only allow-list for `repository` (the
    pull request's `owner/repo`; single_family_docs). When `patch_sha256`
    is given, every
    receipt on `sha` must name exactly that patch digest.
    Every counted receipt must reach the tier `files` need (refuse_below_tier).
    The gated callers always provide `files`; omitting it retains the pre-tier
    receipt-only API and performs no tier check. `pr_files_sha256`, at merge,
    is the digest of the pull request's file list each tiered receipt must name.
    Another pull request's well-formed receipt (other_pr), or a `--diff`
    design receipt (diff_receipt: pr null in a diff-<lane>-r<round> or
    diff-<row>-<lane>-r<round> directory or its -adjudicated or -reparsed
    sibling), is skipped and never counted
    toward any family (see the module docstring); every check before the
    skip still runs on it. Any other receipt that names no pull request or
    another one refuses receipt_wrong_pr.

    When `pr_repo` is given (`owner/repo`: the apply's --pr URL, the READY
    gate's --repo, or the merge and recheck gates' slug through
    receipt_gate), every receipt on `sha` for `number` must carry a string
    `pr_repo` equal to it, compared casefolded: a missing, empty or
    non-string one refuses `receipt_repo_unknown`, another repository
    `receipt_repo_mismatch`. The default, None, reads no `pr_repo`: every
    gated caller passes it, so the default serves only the receipt-only API.

    When `allow_sol_refused` is set and `pr_repo` is given (receipt_gate,
    ready_check and the sol-refused-line command), a failed receipt on `sha`
    that passes sol_refusal_problem is set aside instead of refusing
    receipt_not_approved, and counts toward no family. Once every receipt
    is read it lifts the two-family rule only when a Claude-family receipt
    is on `sha`, no GPT-family one is, every counted receipt is tiered and
    none has an open BUG; then the receipts are returned at once (the
    single-family docs rule is not read) and `sol_refused`, when a list,
    gains each set-aside record's (path, document). Otherwise the first one
    refuses receipt_not_approved as any failed receipt does, naming why it
    did not count (sol_refused_not_counted=<why>).
    """
    if patch_sha256 is not None and not SHA256.fullmatch(patch_sha256):
        refuse("patch_sha256_invalid: %r" % patch_sha256)
    check_gated_store(store)
    if pr_files_sha256 is not None and not SHA256.fullmatch(pr_files_sha256):
        refuse("pr_files_sha256_invalid: %r" % pr_files_sha256)
    required, culprits = (None, []) if files is None else diff_tier(files)
    current = []
    # Counted Sol refusal records on `sha`, set aside until every receipt is read.
    refusals = []
    single_family_tiered = True
    stale = []
    target_entries = []
    # Each current receipt with its directory lane: its cells are re-derived
    # against the pull request's whole store once every receipt is read.
    recomputed = []
    skipped = 0
    found = collect(store)
    # An adjudicated receipt counts only through its adjudication, a settled
    # one only through its settled sibling, and a reparsed one through its
    # equal-digest reparse.
    superseded, siblings, chain_stale = read_in_place(os.path.realpath(store), found)
    settled_rounds = _settled_carry_rounds(found, siblings, store, number)
    applied = (applied_patch_receipts(
        [(path, doc) for path, doc in found if path not in superseded],
        sha, number, pr_repo,
    ) if patch_sha256 is None else set())
    # Display the proving rounds, but validate and count every accepted round.
    applied_display = {
        path for path, _ in top_patch_receipts(
            [(path, doc) for path, doc in found if path in applied]
        )
    } if selected is not None and applied else set()
    for path, doc in found:
        if path in superseded:
            continue
        if not isinstance(doc, dict):
            refuse("receipt_unparseable: %s (not a JSON object)" % path)
        reviewed = doc.get("reviewed_head")
        verdict = doc.get("verdict")
        bugs = doc.get("open_bugs")
        fam = family(doc.get("served_model"))
        complete = verdict in ("approved", "changes_requested")
        lane = doc.get("lane")
        if fam is None and verdict in FAILED_VERDICTS and doc.get("served_model") is None:
            # A lane that crashed before its served model was known: its
            # family is its lane's, so the receipt is refused by name below.
            fam = LANE_FAMILY.get(lane) if isinstance(lane, str) else None
        if lane is not None:
            if not isinstance(lane, str) or lane not in LANE_FAMILY:
                refuse("receipt_lane_unknown: %s lane=%r" % (path, lane))
            if fam is not None and fam != LANE_FAMILY[lane]:
                refuse(
                    "receipt_lane_family_mismatch: %s lane=%s served_model=%s"
                    % (path, lane, doc.get("served_model"))
                )
        if not isinstance(reviewed, str) or not re.fullmatch(r"[0-9a-f]{40}", reviewed):
            refuse("receipt_unparseable: %s (reviewed_head)" % path)
        for run_key in ("ci_run_id", "skills_ci_run_id"):
            run_id = doc.get(run_key)
            if run_id is not None and (
                not isinstance(run_id, int) or isinstance(run_id, bool) or run_id <= 0
            ):
                refuse("receipt_unparseable: %s (%s)" % (path, run_key))
        if "ci_workflows" in doc and (
            not isinstance(doc["ci_workflows"], list)
            or any(name not in ("CI", "Skills CI") for name in doc["ci_workflows"])
            or len(doc["ci_workflows"]) != len(set(doc["ci_workflows"]))
        ):
            refuse("receipt_unparseable: %s (ci_workflows)" % path)
        if "ci_first" in doc and not isinstance(doc["ci_first"], bool):
            refuse("receipt_unparseable: %s (ci_first)" % path)
        if fam is None:
            refuse("receipt_family_unrecognised: %s served_model=%r" % (path, doc.get("served_model")))
        if not is_pr(doc.get("pr"), number):
            relative = os.path.relpath(path, os.path.realpath(store)).replace(os.sep, "/")
            if not other_pr(doc.get("pr"), relative, number) and not (
                "pr" in doc and diff_receipt(doc["pr"], relative)
            ):
                refuse("receipt_wrong_pr: %s names pr=%r, not %d" % (path, doc.get("pr"), number))
            skipped += 1
            continue
        directory_lane = _receipt_directory_lane(path, store, number, lane, fam)
        if path in chain_stale:
            refuse_chain_stale(path, directory_lane, doc)
        target_entries.append((fam, directory_lane, doc))
        if reviewed != sha and path not in applied:
            stale.append(path)
            continue
        if pr_repo is not None:
            # A receipt lifts a gate only for the repository it was written for.
            recorded_repo = doc.get("pr_repo")
            if not isinstance(recorded_repo, str) or not recorded_repo:
                refuse("receipt_repo_unknown: %s" % path)
            if recorded_repo.casefold() != pr_repo.casefold():
                refuse("receipt_repo_mismatch: %s != %s" % (recorded_repo, pr_repo))
        if verdict in FAILED_VERDICTS:
            hint = (
                "adjudicate it with `scripts/review adjudicate`, or re-run the lane"
                if verdict == "unparseable"
                else "re-run the lane at the same --round"
            )
            if (
                allow_sol_refused
                and pr_repo is not None
                and sol_refusal_problem(path, store, number, doc) is None
            ):
                refusals.append((path, lane, verdict, hint, doc))
                continue
            refuse("receipt_not_approved: %s lane=%s verdict=%s (%s)" % (path, lane, verdict, hint))
        if "adjudicated_from" in doc and verdict != "approved":
            refuse(
                "receipt_not_approved: %s lane=%s verdict=%s (adjudicated; a change request "
                "carries no parsed findings: fix and re-run the lane)" % (path, lane, verdict)
            )
        if not complete:
            refuse("receipt_incomplete: %s" % path)
        if not is_count(bugs):
            refuse("receipt_open_bugs_unknown: %s" % path)
        # Only a current receipt's body is read: a stale one was skipped above.
        harden = rubric_harden(path, doc, bugs)
        if harden is None:
            if verdict == "changes_requested" and bugs == 0:
                refuse("receipt_contradictory: %s (changes_requested with open_bugs 0)" % path)
            harden = []
        elif verdict == "changes_requested" and doc["cells"]["block"] == 0 and doc["cells"]["harden"] == 0 and doc["cells"]["nit"] == 0:
            refuse("receipt_contradictory: %s (changes_requested with no block, harden or nit finding)" % path)
        if patch_sha256 is not None and doc.get("reviewed_patch_sha256") != patch_sha256:
            refuse(
                "patch_sha256_mismatch: %s names reviewed_patch_sha256=%r, the patch is %s"
                % (path, doc.get("reviewed_patch_sha256"), patch_sha256)
            )
        if required is not None:
            refuse_below_tier(path, doc, fam, required, culprits, pr_files_sha256)
        if "tier" not in doc:
            single_family_tiered = False
        bugs, open_carried, harden = _settled_carry_state(
            doc, settled_rounds, lane=directory_lane,
            round_number=_receipt_directory_round(path, store), harden=harden,
        )
        if unparseable is not None and "severity_rubric" in doc:
            unparseable.extend(
                (path, entry)
                for entry in [*doc["findings"], *open_carried]
                if entry.get("cell_reason") in UNPARSEABLE_REASONS
            )
        if unlocated is not None and "severity_rubric" in doc:
            unlocated.extend(
                (path, entry) for entry in unlocated_blocks({
                    "findings": doc["findings"], "blocks_carried": open_carried,
                })
            )
        if open_blocks is not None and bugs > 0:
            # rubric_harden has read both lists as well-formed entries; a
            # legacy receipt lists none, so its count never equals open_bugs.
            entries = []
            if "severity_rubric" in doc:
                entries.extend((True, dict(entry)) for entry in doc["findings"] if entry["cell"] == "block")
                entries.extend((False, dict(entry)) for entry in open_carried)
            open_blocks.append((path, doc.get("round"), bugs, entries))
        recomputed.append((path, directory_lane, doc))
        current.append((path, fam, bugs, harden))
        if selected is not None and (path not in applied or path in applied_display):
            display = doc
            if bugs != doc["open_bugs"]:
                display = {**doc, "open_bugs": bugs, "cells": {**doc["cells"], "block": bugs}}
            selected.append((fam, display))

    peers = [(prior_lane, prior) for _, prior_lane, prior in target_entries]
    counted_peers = [(prior_lane, prior) for _, prior_lane, prior in recomputed]
    for path, directory_lane, doc in recomputed:
        refuse_cell_contradictions(
            path, doc, directory_lane, peers, settled=path in siblings,
            superseding_peers=counted_peers,
        )

    families = set(fam for _, fam, _, _ in current)
    if refusals:
        # The Sol refusal pair (owner election of 2026-11-20): one Claude
        # family, no GPT-family receipt on `sha`, every counted receipt tiered
        # and none with an open BUG (no waiver is read for it). Anything else
        # refuses the record as any failed receipt.
        if "claude" not in families:
            why = "no_claude_receipt"
        elif "gpt" in families:
            why = "gpt_receipt_on_head"
        elif not single_family_tiered:
            why = "claude_receipt_untiered"
        elif any(bugs for _, _, bugs, _ in current):
            why = "claude_open_bug"
        else:
            why = None
        if why is not None:
            path, lane, verdict, hint, _ = refusals[0]
            refuse(
                "receipt_not_approved: %s lane=%s verdict=%s (%s) sol_refused_not_counted=%s"
                % (path, lane, verdict, hint, why)
            )
        if sol_refused is not None:
            sol_refused.extend((path, doc) for path, _, _, _, doc in refusals)
        return current
    others = " (skipped %d other-PR receipt(s))" % skipped if skipped else ""
    if not current and not stale:
        refuse("receipt_missing: no receipt for pr %d under %s%s" % (number, store, others))
    if not current and stale:
        refuse(
            "receipt_stale_head: %d receipt(s) name another commit, none name %s%s"
            % (len(stale), sha, others)
        )
    if "claude" not in families or "gpt" not in families:
        if not (
            allow_single_family_docs
            and families == {"claude"}
            and single_family_tiered
            and files is not None
            and single_family_docs(files, repository)
        ):
            carry_candidate = False
            for fam, lane, doc in target_entries:
                round_value = doc.get("round")
                if (
                    doc.get("reviewed_head") != sha
                    or not is_count(round_value)
                    or round_value < 2
                    or doc.get("round_order") != "enforced"
                ):
                    continue
                previous = [
                    prior for prior in target_entries
                    if prior[1] == lane
                    and prior[2].get("round") == round_value - 1
                    and prior[2].get("round_order") == "enforced"
                ]
                other = "gpt" if fam == "claude" else "claude"
                if len(previous) == 1 and any(
                    prior_family == other and prior_doc.get("reviewed_head") != sha
                    for prior_family, _, prior_doc in target_entries
                ):
                    carry_candidate = True
                    break
            have = ",".join(sorted(families)) or "none"
            hint = " carry_candidate=1" if carry_candidate else ""
            refuse(
                "receipt_one_family_only: have %s, need claude and gpt on %s (stale: %d)%s%s"
                % (have, sha, len(stale), others, hint)
            )
    return current


def body_digest(value) -> str:
    """The sha256 a body is compared by: `null` and `""` differ, and nothing raises."""
    return hashlib.sha256(json.dumps(value, ensure_ascii=True).encode("ascii")).hexdigest()


def pr_state(doc_bytes: bytes) -> dict:
    """The fields of one PR_STATE_QUERY response, each of its type, or a refusal."""
    try:
        doc = json.loads(doc_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        refuse("pr_view_unparseable: not JSON")
    if not isinstance(doc, dict) or "errors" in doc:
        refuse("pr_view_unparseable: %s" % ("errors" if isinstance(doc, dict) else "not an object"))
    try:
        repository = doc["data"]["repository"]
        pull = repository["pullRequest"]
        state = {
            "default": repository["defaultBranchRef"]["name"],
            "headRefOid": pull["headRefOid"],
            "baseRefName": pull["baseRefName"],
            "baseRefOid": pull["baseRefOid"],
            "state": pull["state"],
            "isDraft": pull["isDraft"],
            "body": pull["body"],
            "changedFiles": pull["changedFiles"],
        }
    except (KeyError, TypeError) as missing:
        refuse("pr_view_unparseable: %s" % missing)
    kinds = {
        "default": lambda v: isinstance(v, str),
        "headRefOid": lambda v: isinstance(v, str) and OID.fullmatch(v) is not None,
        "baseRefName": lambda v: isinstance(v, str),
        "baseRefOid": lambda v: isinstance(v, str) and OID.fullmatch(v) is not None,
        "state": lambda v: isinstance(v, str),
        "isDraft": lambda v: isinstance(v, bool),
        "body": lambda v: v is None or isinstance(v, str),
        "changedFiles": is_count,
    }
    for field, valid in kinds.items():
        if not valid(state[field]):
            refuse("pr_view_unparseable: %s" % field)
    default = state["default"]
    if not default or any(ord(character) <= 0x20 or ord(character) == 0x7F for character in default):
        refuse("repo_default_branch_unresolved: %r" % default)
    return state


def shown(field: str, value) -> str:
    """A state field as a refusal prints it."""
    if field == "isDraft":
        return "true" if value else "false"
    if field == "body":
        return body_digest(value)
    return str(value)


def state_gate(state: dict, sha: str, allow_draft: bool = False) -> None:
    """The pull request is at `sha`, open, ready, and based on the default branch.

    `allow_draft` drops only the ready rule, for `unrelated --without-ci`,
    whose line no gated command accepts as a merge proof.
    """
    if state["headRefOid"] != sha:
        refuse("head_mismatch: pr=%s given=%s" % (state["headRefOid"], sha))
    if state["state"] != "OPEN":
        refuse("pr_not_open: state=%s" % state["state"])
    if state["isDraft"] is not False and not (allow_draft and state["isDraft"] is True):
        refuse("pr_is_draft")
    if state["baseRefName"] != state["default"]:
        refuse(
            "pr_base_not_default: baseRefName=%s, the repository's default branch is %s; "
            "retarget the pull request to %s" % (state["baseRefName"], state["default"], state["default"])
        )


# A grant, waiver or hardening line counts only when it starts in the
# visible part of the PR body. The body is read as CommonMark lines: a line
# ends at CRLF, a lone CR or LF, and at no other character. Lines are read in
# order:
# - only a sure fence opener opens a fence (sure_fence_run, which
#   granted_round in scripts/review reads its openers through too): three or
#   more backticks or three or more tildes at column 0, with no space, tab,
#   list-item or block-quote marker or byte-order mark before them, and for
#   backticks no backtick after the run on the line. The fence closes on a
#   line of up to three spaces, then a run of the opener's character at
#   least as long as the opener's, then only spaces or tabs; its lines are
#   skipped, and a fence that never closes runs to the end of the body;
# - the stop line is the first line outside a fence that looks like a fence
#   line but is not a sure opener (FENCE_LIKE: any spaces or tabs, any
#   list-item or block-quote markers, then a run; on the first line, also
#   after a leading byte-order mark), or that is a link-reference line, or
#   that holds "<" followed by an ASCII letter, "/", "!" or "?", anywhere on
#   the line and in backticks or not. It and every line after it are hidden.
#   A renderer may pair an unsure fence line, or the fence it would open,
#   differently, so nothing after one is read. No other HTML is modelled, so
#   a comment, a <details> block, a processing instruction and a backticked
#   placeholder such as `<ID>` all stop the same way;
# - a link-reference line (link_reference_line) may begin or continue a link
#   reference definition, which renders nothing, its title lines included:
#   it holds "]:" anywhere, or, after any spaces or tabs and any list-item or
#   block-quote markers (on the first line, also after a leading byte-order
#   mark), it starts with "[" and holds no "]" without a backslash before it
#   (the first line of a label that goes on to the next line). A task-list
#   item such as "- [ ] x" and an inline link such as "[a](b)" each hold an
#   unescaped "]" and no "]:", so neither stops;
# - a line indented as code never counts: its CommonMark line starts with
#   four spaces or with up to three spaces then a tab, or (for a
#   str.splitlines() piece) the piece's own leading whitespace holds a tab or
#   is four or more characters long. Indentation hides only that line.
# A line counts when its first character lies outside every hidden span and
# it is not indented as code. Grant, waiver and hardening lines therefore go
# at the top of the body, above any "<", at the left margin; a reader names
# on stderr each line it would have counted but drops at or below the stop
# line, or as indented code. A line a fence hides is dropped quietly.
RAW_HTML = re.compile(r"<[A-Za-z/!?]")
FENCE_LIKE = re.compile(r"[ \t]*(?:(?:[-*+]|[0-9]{1,9}[.)]|>)[ \t]*)*(?:`{3,}|~{3,})")
# A line that may open a link reference label: any spaces or tabs, any
# list-item or block-quote markers, then "[".
LINK_REFERENCE_OPEN = re.compile(r"[ \t]*(?:(?:[-*+]|[0-9]{1,9}[.)]|>)[ \t]*)*\[")
# A "]" with no backslash before it.
UNESCAPED_CLOSE_BRACKET = re.compile(r"(?<!\\)\]")
SURE_FENCE_RUN = re.compile(r"`{3,}|~{3,}")
VISIBLE_FENCE_CLOSE = re.compile(r"^ {0,3}(?P<run>`{3,}|~{3,})[ \t]*$")
CODE_INDENT = re.compile(r" {4}| {0,3}\t")
LEADING_WHITESPACE = re.compile(r"\s*")
COMMONMARK_LINE_END = re.compile(r"\r\n|\r|\n")
HIDDEN_LINE_NOTE = (
    "%s: line %d is at or below line %d, where reading stops (raw HTML, a fence line "
    "that is not a sure opener, or a link reference definition, outside a fence); it "
    "does not count (put grant, waiver and hardening lines at the top of the body)\n"
)
INDENTED_LINE_NOTE = (
    "%s: line %d is indented as code (a tab, or four or more spaces, before it); it does "
    "not count (start grant, waiver and hardening lines at the left margin)\n"
)


def sure_fence_run(line: str):
    """The run of backticks or tildes a line opens a fence with, when it surely does; else None.

    A sure opener starts at column 0 with three or more backticks or three or
    more tildes, and for backticks no backtick follows the run on the line.
    granted_round (scripts/review) and the visible-line filter both read
    their fence openers through this one rule.
    """
    match = SURE_FENCE_RUN.match(line)
    if match is None:
        return None
    run = match.group(0)
    if run[0] == "`" and "`" in line[match.end():]:
        return None
    return run


def link_reference_line(line: str, first: bool) -> bool:
    """Whether a line outside a fence may begin or continue a link reference definition.

    It may when it holds "]:" anywhere, or when, after any spaces or tabs and
    any list-item or block-quote markers, it starts with "[" and holds no "]"
    without a backslash before it. `first` says it is the body's first line,
    which is also read after a leading byte-order mark.
    """
    if "]:" in line:
        return True
    opened = LINK_REFERENCE_OPEN.match(line[1:] if first and line.startswith("\ufeff") else line)
    return opened is not None and UNESCAPED_CLOSE_BRACKET.search(line) is None


def commonmark_line_starts(body: str) -> list:
    """The offset each CommonMark line of a str body starts at, in order."""
    return [0] + [match.end() for match in COMMONMARK_LINE_END.finditer(body)]


def _visibility(body: str) -> tuple:
    """(hidden spans, the stop line's 1-based number or None) for a str body.

    The spans are half-open character ranges in order: each fence above the
    stop line, from its opener line's start through its closing line, then
    one span from the stop line's start to past the end of the body (so the
    empty line after a final line end is hidden too). An unclosed fence runs
    past the end the same way.
    """
    starts = commonmark_line_starts(body)
    lines = COMMONMARK_LINE_END.split(body)
    past_end = len(body) + 1
    spans = []
    # The open fence's character, run length and opener line start, or None.
    fence = None
    for index, line in enumerate(lines):
        if fence is not None:
            close = VISIBLE_FENCE_CLOSE.match(line)
            if (
                close is not None
                and close.group("run")[0] == fence[0]
                and len(close.group("run")) >= fence[1]
            ):
                spans.append((fence[2], starts[index + 1] if index + 1 < len(starts) else past_end))
                fence = None
            continue
        run = sure_fence_run(line)
        if run is not None:
            fence = (run[0], len(run), starts[index])
            continue
        fence_like = FENCE_LIKE.match(line[1:] if index == 0 and line.startswith("\ufeff") else line)
        if (
            fence_like is not None
            or link_reference_line(line, index == 0)
            or RAW_HTML.search(line)
        ):
            spans.append((starts[index], past_end))
            return spans, index + 1
    if fence is not None:
        spans.append((fence[2], past_end))
    return spans, None


def raw_html_stop(body):
    """The stop line's 1-based CommonMark line number, or None (always for a non-str body)."""
    return _visibility(body)[1] if isinstance(body, str) else None


def hidden_spans(body) -> list:
    """The half-open character ranges the visible-line filter hides ([] for a non-str body)."""
    return _visibility(body)[0] if isinstance(body, str) else []


def _piece_indented(piece: str) -> bool:
    """Whether a str.splitlines() piece's own leading whitespace reads as indented code."""
    lead = LEADING_WHITESPACE.match(piece).group(0)
    return "\t" in lead or len(lead) >= 4


def screened_lines(body) -> tuple:
    """Each str.splitlines() piece of the body with where it stands, and the stop line.

    Returns ([(piece, state, number)], stop): the piece unchanged; state
    "visible" (it counts), "stopped" (it starts at or below the stop line),
    "fenced" (any other piece in a hidden span) or "indented" (it starts in
    no hidden span but is indented as code: its CommonMark line or the piece
    itself); number its CommonMark line, 1-based; stop as raw_html_stop. A
    non-str body yields ([], None).
    """
    if not isinstance(body, str):
        return [], None
    spans, stop = _visibility(body)
    starts = commonmark_line_starts(body)
    lines = COMMONMARK_LINE_END.split(body)
    stop_offset = None if stop is None else starts[stop - 1]
    screened = []
    offset = 0
    for piece in body.splitlines(keepends=True):
        text = piece.splitlines()[0]
        number = bisect.bisect_right(starts, offset)
        if any(start <= offset < end for start, end in spans):
            state = "stopped" if stop_offset is not None and offset >= stop_offset else "fenced"
        elif CODE_INDENT.match(lines[number - 1]) or _piece_indented(text):
            state = "indented"
        else:
            state = "visible"
        screened.append((text, state, number))
        offset += len(piece)
    return screened, stop


def visible_lines(body) -> list:
    """The str.splitlines() pieces of the body that count, in order and unchanged."""
    return [piece for piece, state, _ in screened_lines(body)[0] if state == "visible"]


def visible_line_flags(body) -> list:
    """Whether each CommonMark line (re.split on CRLF, CR, LF) counts; [] for a non-str body.

    A line counts when it starts in no hidden span and is not indented as code.
    """
    if not isinstance(body, str):
        return []
    spans = hidden_spans(body)
    return [
        not any(start <= offset < end for start, end in spans) and CODE_INDENT.match(line) is None
        for offset, line in zip(commonmark_line_starts(body), COMMONMARK_LINE_END.split(body))
    ]


def hidden_line_note(name: str, number: int, stop: int) -> None:
    """Name on stderr a line a reader dropped because it starts at or below the stop line."""
    sys.stderr.write(HIDDEN_LINE_NOTE % (name, number, stop))


def indented_line_note(name: str, number: int) -> None:
    """Name on stderr a line a reader dropped because it is indented as code."""
    sys.stderr.write(INDENTED_LINE_NOTE % (name, number))


def dropped_line_note(name: str, state: str, number: int, stop) -> None:
    """The note for a screened line a reader would have counted: none when a fence hid it."""
    if state == "stopped":
        hidden_line_note(name, number, stop)
    elif state == "indented":
        indented_line_note(name, number)


def hardening_lines(body) -> list:
    """The (path, line) of every well-formed visible Hardening line in the body, in order.

    A well-formed line at or below the stop line, or indented as code, does
    not count and is named on stderr (hardening_line_hidden); one inside a
    fence is dropped quietly.
    """
    found = []
    screened, stop = screened_lines(body)
    for line, state, number in screened:
        match = HARDENING.match(line)
        if match and path_problem(match.group(1)) is None:
            if state == "visible":
                found.append((match.group(1), int(match.group(2))))
            else:
                dropped_line_note("hardening_line_hidden", state, number, stop)
    return found


# The states rubric_harden gives a harden entry, least to most in need of
# the seat's attention; a finding several current receipts carry is named
# with its worst.
SEEN_RANK = {"own": 0, "standing": 1, "carried": 2, "unsettled": 3}


def seen_clause(entry: dict) -> str:
    """Where a harden entry was seen, as the merge refusal names it, or "" when unknown.

    Never raises: a lane that is not a string prints as `?`, a round that is
    not a positive count as `r?`.
    """
    state = entry.get("seen_state")
    if state not in SEEN_RANK:
        return ""
    lane = entry.get("seen_lane")
    lane = lane if isinstance(lane, str) else "?"
    round_number = entry.get("seen_round")
    seen_round = "r%d" % round_number if is_count(round_number) and round_number > 0 else "r?"
    if state == "own":
        return " [raised %s %s]" % (lane, seen_round)
    if state == "standing":
        return " [carried; %s %s confirmed standing]" % (lane, seen_round)
    if state == "unsettled":
        return " [carried; %s %s did not settle it: re-run the lane at %s or adjudicate]" % (
            lane,
            seen_round,
            seen_round,
        )
    if entry.get("seen_blind") is True:
        return " [carried into %s %s]" % (lane, seen_round)
    return " [carried into %s %s; no settlement record (receipt predates it)]" % (lane, seen_round)


def assign_hardening_lines(locators: list, available: dict):
    """The maximum matching of findings to hardening lines, as (missing, holders).

    `locators[i]` is the list of places finding i accepts a line at;
    `available[place]` is how many lines the text holds at that place. Each
    line goes to at most one finding, at exactly one of its places, by
    augmenting paths (Kuhn), so the order the findings are read in never
    decides a refusal. `missing` is the indices of the findings left without a
    line, in index order; `holders[place]` the findings holding a line there.
    """
    # holders[place]: the findings a line at `place` is assigned to, at most
    # available[place] of them.
    holders = {place: [] for place in available}

    def assign(index: int, tried: set) -> bool:
        # Kuhn's augmenting path: take a free line at one of the finding's
        # locators, or move a finding that holds one onto another free line.
        for place in locators[index]:
            if place in tried or place not in holders:
                continue
            tried.add(place)
            if len(holders[place]) < available[place]:
                holders[place].append(index)
                return True
            for other in list(holders[place]):
                if assign(other, tried):
                    holders[place].remove(other)
                    holders[place].append(index)
                    return True
        return False

    missing = [index for index in range(len(locators)) if not assign(index, set())]
    return missing, holders


def refuse_unhardened(body, current: list) -> None:
    """Every distinct harden finding needs its own Hardening line at its path and line.

    The harden entries of every current receipt are deduplicated on (file,
    line, description) only, so one finding both families report is one
    finding. A shared root (`residual_root`) never joins two findings: the
    reconcile matches by position alone, so a finding of this round with a
    carried entry's root may be a different finding, and a carried entry and
    a re-raise of it each need a line (the two may name one ticket). The
    body's lines are then assigned to the findings by a maximum matching
    (augmenting paths): each line goes to at most one finding, at exactly one
    of that finding's locators: its own path and line, and for a carried
    entry also its root's id (where its first raise's line sits). A finding is
    refused only when no assignment gives every finding a line, so the order
    the receipts and their entries are read in never decides a refusal. Two
    findings at one locator need two lines.

    Every finding the matching leaves without a line is refused at once: one
    missing line reads as a single refusal always has; two or more are
    counted on the first line and listed one per line in (path, line,
    receipt) order, so the PR body can gain every line in one edit. Each
    named finding ends with where it was seen (seen_clause): the worst state
    any current receipt gives it, with that receipt's lane and round.
    """
    entries = []
    positions = {}
    locators = []
    for path, _, _, harden in current:
        for entry in harden:
            key = (entry["file"], entry["line"], entry["description"])
            places = [(entry["file"], entry["line"])]
            if entry.get("seen_state") != "own":
                places.append(id_locator(root_of(entry)))
            position = positions.get(key)
            if position is None:
                position = positions[key] = len(entries)
                entries.append((path, entry, entry))
                locators.append([])
            else:
                first_path, first_entry, worst = entries[position]
                if SEEN_RANK.get(entry.get("seen_state"), -1) > SEEN_RANK.get(worst.get("seen_state"), -1):
                    entries[position] = (first_path, first_entry, entry)
            for place in places:
                if place is not None and place not in locators[position]:
                    locators[position].append(place)
    available = {}
    for locator in hardening_lines(body):
        available[locator] = available.get(locator, 0) + 1
    missing_indexes, _ = assign_hardening_lines(locators, available)
    missing = []
    worst_of = []
    for index in missing_indexes:
        path, entry, worst = entries[index]
        missing.append((path, entry))
        worst_of.append(worst)
    if not missing:
        return
    named = [
        "%s %s:%s — %s%s"
        % (
            path,
            "-" if entry["file"] is None else entry["file"],
            "-" if entry["line"] is None else entry["line"],
            entry["description"][:60],
            seen_clause(worst),
        )
        for (path, entry), worst in zip(missing, worst_of)
    ]
    if len(missing) == 1:
        refuse(
            "harden_without_hardening_line: %s (%s; %s)"
            % (named[0], HARDENING_GRAMMAR, HARDENING_RESOLVED)
        )
    order = sorted(
        range(len(missing)),
        key=lambda index: (
            (missing[index][1]["file"] is not None, missing[index][1]["file"] or ""),
            (missing[index][1]["line"] is not None, missing[index][1]["line"] or 0),
            missing[index][0],
            missing[index][1]["description"],
        ),
    )
    refuse(
        "harden_without_hardening_line: %d harden findings have no Hardening line; "
        "add all %d in one body edit (%s; %s):\n%s"
        % (
            len(missing),
            len(missing),
            HARDENING_GRAMMAR,
            HARDENING_RESOLVED,
            "\n".join("  " + named[index] for index in order),
        )
    )


def refuse_self_hardening(body, number: int, slug: str) -> None:
    """A Hardening line's ticket records follow-up work, never the pull request being merged.

    Any well-formed Hardening line whose ticket is `#<number>`, or
    `<slug>#<number>` with `slug` (the pull request's `owner/repo`) compared
    case-insensitively as GitHub compares repository names, refuses, whether
    or not it names a current finding. Another repository's `#<number>` passes.
    """
    own = "#%d" % number
    own_qualified = (slug + own).casefold()
    for line in body.splitlines() if isinstance(body, str) else []:
        match = HARDENING.match(line)
        if match and (match.group(3) == own or match.group(3).casefold() == own_qualified):
            refuse(
                "harden_self_referential_ticket: %s (the ticket is this pull request; "
                "name the follow-up that tracks the finding)" % line.strip()
            )


def _visible_waivers(body):
    """Yield every matching visible waiver in body order.

    Every line is read. Each waiver line at or below the stop line, or
    indented as code, is named on stderr (waiver_line_hidden) after the scan,
    in body order; one inside a fence is dropped quietly.
    """
    dropped = []
    screened, stop = screened_lines(body)
    for line, state, number in screened:
        match = WAIVER.match(line)
        if match and not match.group(1).startswith("/") and ".." not in match.group(1).split("/"):
            if state == "visible":
                yield match
            else:
                dropped.append((state, number))
    for state, number in dropped:
        dropped_line_note("waiver_line_hidden", state, number, stop)


def waiver_line(body) -> str | None:
    """Return the first line, exhausting the scan for hidden-line diagnostics."""
    found = None
    for match in _visible_waivers(body):
        if found is None:
            found = match.group(0)
    return found


def waiver_locators(body) -> set[str]:
    """Visible path:line strings, not authority to waive a finding."""
    return {f"{m.group(1)}:{m.group(2)}" for m in _visible_waivers(body)}


# The apply's owner waiver of one carried block (apply_reviewed_patch.py), one
# line per block, read by owner_waivers alone:
#   Waiver: <path>:<line> — owner <YYYY-MM-DD>; <reason>
#   Waiver: <path>:<line> — owner standing grant <YYYY-MM-DD>; <reason>
# `Waiver: ` at the left margin, that case and one space; a repo-relative path
# (path_problem) and a positive line with no sign or leading zero; one space,
# an em dash (U+2014), one space; the grantor `owner` or `owner standing
# grant`, that case, one space and a calendar date; `; ` and a reason of
# OWNER_WAIVER_REASON_MIN or more characters with no space at either end, to
# the end of the line. WAIVER and waiver_line, the merge gate's reader, are
# separate from this grammar and are unchanged by it.
OWNER_WAIVER_PREFIX = "Waiver: "
OWNER_WAIVER_SEPARATOR = " — "
OWNER_WAIVER_LOCATOR = re.compile(r"(\S+):([1-9][0-9]*)")
OWNER_WAIVER_GRANT = re.compile(r"(owner|owner standing grant) ([0-9]{4}-[0-9]{2}-[0-9]{2})")
OWNER_WAIVER_REASON_MIN = 20
OWNER_WAIVER_GRAMMAR = (
    "an owner waiver reads: Waiver: <repo-relative-path>:<line> — owner <YYYY-MM-DD>; "
    "<reason of 20+ characters> (or owner standing grant <YYYY-MM-DD>), at the left margin "
    "above any raw HTML, the separator an em dash"
)
# A line that reads as an attempt at one: any spaces or tabs and list-item or
# block-quote markers, then `waiver` in any case and a colon.
OWNER_WAIVER_LIKE = re.compile(r"[ \t]*(?:(?:[-*+]|[0-9]{1,9}[.)]|>)[ \t]*)*waiver[ \t]*:", re.IGNORECASE)


def owner_waiver_problem(line: str) -> tuple:
    """(None, (path, line)) for a line in the owner waiver grammar, else (problem, None).

    The problem names the first part that fails, read left to right.
    """
    if not line.startswith(OWNER_WAIVER_PREFIX):
        return "it does not start 'Waiver: ' at the left margin (that case, one space, no marker)", None
    locator, separator, tail = line[len(OWNER_WAIVER_PREFIX):].partition(OWNER_WAIVER_SEPARATOR)
    if not separator:
        return "no ' — ' (an em dash between single spaces) after the locator", None
    located = OWNER_WAIVER_LOCATOR.fullmatch(locator)
    if located is None:
        return "locator %r is not <path>:<line> with a positive line" % locator, None
    problem = path_problem(located.group(1))
    if problem is not None:
        return "path %r is not repo-relative (%s)" % (located.group(1), problem), None
    grant, separator, reason = tail.partition("; ")
    if not separator:
        return "no '; ' between the grant and the reason", None
    granted = OWNER_WAIVER_GRANT.fullmatch(grant)
    if granted is None:
        return "grant %r is not 'owner <YYYY-MM-DD>' or 'owner standing grant <YYYY-MM-DD>'" % grant, None
    try:
        datetime.strptime(granted.group(2), "%Y-%m-%d")
    except ValueError:
        return "date %r is not a calendar date" % granted.group(2), None
    if reason != reason.strip():
        return "the reason has a space at its start or end", None
    if len(reason) < OWNER_WAIVER_REASON_MIN:
        return "the reason is %d characters, under %d" % (len(reason), OWNER_WAIVER_REASON_MIN), None
    return None, (located.group(1), int(located.group(2)))


def owner_waivers(body) -> tuple:
    """The owner Waiver lines of a pull request body, as (waived, malformed).

    The body is read through the visible-line walker (screened_lines): only
    a visible line counts. `waived` maps each (path, line) a well-formed
    visible line names to the CommonMark line number (1-based) of the first
    line that names it. `malformed` lists (number, problem) for each visible
    line that reads as an attempt at one (OWNER_WAIVER_LIKE) but is not in
    the grammar (owner_waiver_problem): it lifts nothing, and the caller names
    it. An attempt at or below the stop line, or indented as code, is named
    on stderr (owner_waiver_hidden); one inside a fence is dropped quietly.
    A non-str body yields ({}, []).
    """
    waived = {}
    malformed = []
    screened, stop = screened_lines(body)
    for line, state, number in screened:
        if OWNER_WAIVER_LIKE.match(line) is None:
            continue
        if state != "visible":
            dropped_line_note("owner_waiver_hidden", state, number, stop)
            continue
        problem, locator = owner_waiver_problem(line)
        if problem is not None:
            malformed.append((number, problem))
        else:
            waived.setdefault(locator, number)
    return waived, malformed


# How long the apply's one pull request read may take before it refuses.
PR_BODY_TIMEOUT = 120


def pull_request_head_body(url: str, head: str) -> str:
    """The body of the pull request at `url`, read live with one `gh pr view`.

    The apply's owner-waiver check reads it (apply_reviewed_patch.py). Refuses
    pr_read_failed when gh cannot start, times out or exits non-zero,
    pr_read_malformed when its output is not a JSON object with a 40-hex
    headRefOid and a string body, and pr_head_mismatch when that head is not
    `head`, the worktree HEAD the receipts were checked against.
    """
    try:
        shown = subprocess.run(
            ["gh", "pr", "view", url, "--json", "headRefOid,body"],
            capture_output=True,
            timeout=PR_BODY_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        refuse("pr_read_failed: gh pr view %s: %s" % (url, type(exc).__name__))
    if shown.returncode != 0:
        refuse(
            "pr_read_failed: gh pr view %s exited %d: %s"
            % (url, shown.returncode, _first_output_line(shown.stderr))
        )
    try:
        doc = json.loads(shown.stdout)
    except ValueError:
        refuse("pr_read_malformed: gh pr view %s printed no JSON object" % url)
    if not isinstance(doc, dict):
        refuse("pr_read_malformed: gh pr view %s printed no JSON object" % url)
    oid = doc.get("headRefOid")
    if not isinstance(oid, str) or OID.fullmatch(oid) is None:
        refuse("pr_read_malformed: gh pr view %s headRefOid=%r" % (url, oid))
    body = doc.get("body")
    if not isinstance(body, str):
        refuse("pr_read_malformed: gh pr view %s body is %s, not a string" % (url, type(body).__name__))
    if oid != head:
        refuse(
            "pr_head_mismatch: %s is at %s, the worktree HEAD is %s (owner waivers are read "
            "only from the pull request at the head the receipts name)" % (url, oid, head)
        )
    return body


# How the open_bug_without_waiver refusal names a block finding with no file
# or no line: such a finding can never be settled, so a waiver is its only path.
UNLOCATED_REFUSAL = "-:- (unlocated: waiver only)"


def finding_unlocated(entry) -> bool:
    """Whether a finding names no file or no line that carried_id can key.

    A finding is located only when carried_id would key its `file` and `line`:
    a non-empty string with no whitespace and a positive count. A missing,
    null or empty file, a file holding whitespace, a missing or null line, and
    any locator that cannot be read count as unlocated, since such a finding
    has no id and so can never settle. The description is not part of the
    locator: carried_id is asked about the file and line alone.
    """
    if not isinstance(entry, dict):
        return True
    return carried_id({**entry, "description": ""}) is None


def unlocated_blocks(doc) -> list:
    """Every block finding of a receipt with no file or no line, in receipt order.

    The block findings are each `findings` entry whose cell is not harden or
    nit (an entry whose cell cannot be read counts as a block), then every
    `blocks_carried` entry, each an open BUG of the receipt.
    """
    if not isinstance(doc, dict):
        return []
    findings = doc.get("findings")
    carried = doc.get("blocks_carried")
    own = [
        entry
        for entry in (findings if isinstance(findings, list) else [])
        if not isinstance(entry, dict) or entry.get("cell") not in ("harden", "nit")
    ]
    blocks = [*own, *(carried if isinstance(carried, list) else [])]
    return [entry for entry in blocks if finding_unlocated(entry)]


def open_bug_named(open_receipts: list, unparseable: list, unlocated: list) -> str:
    """The receipts and findings the open_bug_without_waiver refusal names.

    The first BUG whose tags the runner could not read is named, as before,
    then every unlocated block finding of an open receipt not already named.
    A located finding prints `<path> <file>:<line>`, an unlocated one
    `<path> -:- (unlocated: waiver only)`; an unreadable one adds its
    `cell_reason`. With nothing to name, the first open receipt is named.
    """
    named = list(unparseable[:1])
    for path, entry in unlocated:
        if path in open_receipts and not any(entry is seen for _, seen in named):
            named.append((path, entry))
    if not named:
        return open_receipts[0]
    parts = []
    for path, entry in named:
        locator = (
            UNLOCATED_REFUSAL
            if finding_unlocated(entry)
            else "%s:%s" % (entry["file"], entry["line"])
        )
        reason = entry.get("cell_reason") if isinstance(entry, dict) else None
        suffix = " cell_reason=%s" % reason if reason in UNPARSEABLE_REASONS else ""
        parts.append("%s %s%s" % (path, locator, suffix))
    return "; ".join(parts)


def receipt_gate(
    state: dict, sha: str, store: str, number: int, paths: list, digest: str, slug: str
) -> str | None:
    """Validate receipts; return the kind of a one-family approval, else None.

    The kind is `single_family_docs` (one Claude-family receipt on
    record-only docs) or `sol_refused` (one Claude-family receipt and the
    store's Sol refusal pair on `sha`: current_receipts' allow_sol_refused).
    A `sol_refused` approval also needs the line sol_refused_line derives
    from that record, byte for byte, among the body's visible lines.
    """
    unparseable: list = []
    unlocated: list = []
    refusals: list = []
    current = current_receipts(
        store,
        sha,
        number,
        files=paths,
        pr_files_sha256=digest,
        unparseable=unparseable,
        unlocated=unlocated,
        allow_single_family_docs=True,
        pr_repo=slug,
        repository=slug,
        allow_sol_refused=True,
        sol_refused=refusals,
    )
    if refusals and sol_refused_line(refusals, sha) not in visible_lines(state["body"]):
        refuse(
            "receipt_sol_refused_line_missing: no visible line of the body is the line "
            "`review_receipts.py sol-refused-line` derives for %s" % sha
        )
    open_receipts = [path for path, _, bugs, _ in current if bugs > 0]
    if open_receipts and waiver_line(state["body"]) is None:
        # A BUG whose tags the runner could not read is named, so the reader
        # sees why a review with no tagged block still blocks; every unlocated
        # block finding is named too, since only a waiver can clear it.
        refuse(
            "open_bug_without_waiver: %s (a waiver line reads: Waiver: <repo-relative-path>:<line>"
            " — <reason of 20+ characters>, the separator an em dash)"
            % open_bug_named(open_receipts, unparseable, unlocated)
        )
    refuse_self_hardening(state["body"], number, slug)
    refuse_unhardened(state["body"], current)
    families = {family for _, family, _, _ in current}
    if refusals:
        return "sol_refused"
    return "single_family_docs" if len(families) == 1 else None


def unrelated_refuse(condition: str, reason: str) -> None:
    refuse("unrelated_update_refused: %s %s" % (condition, reason))


def _receipt_directory_round(path: str, store: str) -> int | None:
    """The runner directory's round; an unrecognized layout cannot clear carries."""
    parts = os.path.relpath(path, os.path.realpath(store)).replace(os.sep, "/").split("/")
    if len(parts) != 2 or parts[1] != RECEIPT:
        return None
    match = RECEIPT_DIRECTORY.fullmatch(parts[0])
    return int(match.group("round")) if match is not None else None


def _receipt_directory_lane(path: str, store: str, number: int, recorded_lane, fam: str) -> str:
    """The runner namespace that owns a receipt's round counter.

    A Sol run that falls back records the fallback lane, but it remains in the
    `pr-N-sol-rR` directory. The directory therefore wins when it has the
    runner's exact shape. Older hand-built layouts retain their recorded lane
    only for fail-closed ordering checks; lane-less receipts fall back to the
    family and can never use temporal supersession.
    """
    relative = os.path.relpath(path, os.path.realpath(store)).replace(os.sep, "/")
    parts = relative.split("/")
    if len(parts) == 2 and parts[1] == RECEIPT:
        pattern = r"^pr-%d-(.+)-r[1-9][0-9]*(?:%s|%s|%s)?$" % (
            number,
            re.escape(ADJUDICATED_SUFFIX),
            re.escape(SETTLED_SUFFIX),
            re.escape(REPARSED_SUFFIX),
        )
        match = re.fullmatch(pattern, parts[0])
        if match is not None and match.group(1) in LANE_FAMILY:
            return match.group(1)
    return recorded_lane if isinstance(recorded_lane, str) else fam


def _target_receipts(store: str, number: int, pr_repo: str | None = None) -> list:
    """Target-PR receipts after the ordinary identity and adjudication checks.

    When `pr_repo` is given (the pull request's `owner/repo`), every receipt
    for `number` must carry a string `pr_repo` equal to it, compared
    casefolded, as receipt_gate holds the head's receipts: a missing, empty
    or non-string one refuses `receipt_repo_unknown`, another repository
    `receipt_repo_mismatch`, so a store shared across repositories never
    lets another repository's pull request with this number lift the
    unrelated-update fallback. unrelated_update_check, the merge path,
    always passes the slug. The default, None, reads no `pr_repo`, the
    same contract as current_receipts: its only None caller is the brief
    renderer (scripts/mk-builder-brief.py), which reads findings to write
    a fix brief and is not a gate.
    """
    found = collect(store)
    superseded, siblings, chain_stale = read_in_place(os.path.realpath(store), found)
    settled_rounds = _settled_carry_rounds(found, siblings, store, number)
    target = []
    for path, doc in found:
        if path in superseded:
            continue
        if not isinstance(doc, dict):
            refuse("receipt_unparseable: %s (not a JSON object)" % path)
        reviewed = doc.get("reviewed_head")
        verdict = doc.get("verdict")
        lane = doc.get("lane")
        fam = family(doc.get("served_model"))
        if fam is None and verdict in FAILED_VERDICTS and doc.get("served_model") is None:
            fam = LANE_FAMILY.get(lane) if isinstance(lane, str) else None
        if lane is not None:
            if not isinstance(lane, str) or lane not in LANE_FAMILY:
                refuse("receipt_lane_unknown: %s lane=%r" % (path, lane))
            if fam is not None and fam != LANE_FAMILY[lane]:
                refuse(
                    "receipt_lane_family_mismatch: %s lane=%s served_model=%s"
                    % (path, lane, doc.get("served_model"))
                )
        if not isinstance(reviewed, str) or OID.fullmatch(reviewed) is None:
            refuse("receipt_unparseable: %s (reviewed_head)" % path)
        if fam is None:
            refuse("receipt_family_unrecognised: %s served_model=%r" % (path, doc.get("served_model")))
        if not is_pr(doc.get("pr"), number):
            relative = os.path.relpath(path, os.path.realpath(store)).replace(os.sep, "/")
            if not other_pr(doc.get("pr"), relative, number) and not (
                "pr" in doc and diff_receipt(doc["pr"], relative)
            ):
                refuse("receipt_wrong_pr: %s names pr=%r, not %d" % (path, doc.get("pr"), number))
            continue
        if pr_repo is not None:
            # A receipt lifts the fallback only for the repository it was written for.
            recorded_repo = doc.get("pr_repo")
            if not isinstance(recorded_repo, str) or not recorded_repo:
                refuse("receipt_repo_unknown: %s" % path)
            if recorded_repo.casefold() != pr_repo.casefold():
                refuse("receipt_repo_mismatch: %s != %s" % (recorded_repo, pr_repo))
        if path in chain_stale:
            refuse_chain_stale(path, _receipt_directory_lane(path, store, number, lane, fam), doc)
        target.append(
            {
                "path": path,
                "doc": doc,
                "family": fam,
                "lane": _receipt_directory_lane(path, store, number, lane, fam),
                "lane_present": isinstance(lane, str),
                "settled": path in siblings,
                "directory_round": _receipt_directory_round(path, store),
                "settled_rounds": settled_rounds,
            }
        )
    # Every entry's cells are re-derived against the pull request's whole store.
    peers = [(item["lane"], item["doc"]) for item in target]
    for item in target:
        item["peers"] = peers
    return target


def _unrelated_receipt(
    entry: dict,
    *,
    counted: bool,
    required: str,
    culprits: list,
    digest: str,
) -> tuple:
    """Validate the raw receipt, then project later same-head settlements onto carries."""
    path, doc, fam = entry["path"], entry["doc"], entry["family"]
    verdict = doc.get("verdict")
    bugs = doc.get("open_bugs")
    if verdict in FAILED_VERDICTS:
        unrelated_refuse("a", "receipt_not_approved: %s lane=%s verdict=%s" % (path, doc.get("lane"), verdict))
    if verdict not in ("approved", "changes_requested"):
        unrelated_refuse("a", "receipt_incomplete: %s" % path)
    if not is_count(bugs):
        unrelated_refuse("a", "receipt_open_bugs_unknown: %s" % path)
    try:
        harden = rubric_harden(path, doc, bugs)
        refuse_cell_contradictions(
            path, doc, entry.get("lane"), entry.get("peers") or [], settled=bool(entry.get("settled"))
        )
    except Refusal as refusal:
        unrelated_refuse("a", str(refusal))
    if harden is None:
        if verdict == "changes_requested" and bugs == 0:
            unrelated_refuse(
                "a", "receipt_contradictory: %s (changes_requested with open_bugs 0)" % path
            )
        harden = []
    elif verdict == "changes_requested" and doc["cells"]["block"] == 0 and doc["cells"]["harden"] == 0 and doc["cells"]["nit"] == 0:
        unrelated_refuse(
            "a", "receipt_contradictory: %s (changes_requested with no block, harden or nit finding)" % path
        )
    if counted:
        try:
            refuse_below_tier(path, doc, fam, required, culprits, digest)
        except Refusal as refusal:
            unrelated_refuse("a", str(refusal))
    bugs, _, harden = _settled_carry_state(
        doc, entry.get("settled_rounds", {}), lane=entry.get("lane"),
        round_number=entry.get("directory_round"), harden=harden,
    )
    return bugs, harden


def _first_parent_commits(git_dir: str, head_ref: str) -> list:
    raw = _git("a", "rev-list", "--first-parent", head_ref, git_dir=git_dir)
    try:
        commits = raw.decode("ascii", "strict").splitlines()
    except UnicodeDecodeError:
        unrelated_refuse("a", "first-parent history was not ASCII")
    if not commits or any(OID.fullmatch(commit) is None for commit in commits):
        unrelated_refuse("a", "first-parent history was missing or malformed")
    return commits


# Condition (a)'s refusal when no first-parent head offers any approval.
APPROVED_HEAD_MISSING = (
    "approved_head_missing: no first-parent head has both claude and gpt receipts, "
    "nor a single-family docs approval"
)


def _nearest_exact_receipts(receipts: list, first_parent: list) -> tuple:
    """The nearest first-parent commit with receipts from both families."""
    grouped = {}
    for entry in receipts:
        grouped.setdefault(entry["doc"]["reviewed_head"], []).append(entry)
    for commit in first_parent:
        candidate = grouped.get(commit, [])
        if {entry["family"] for entry in candidate} >= {"claude", "gpt"}:
            return commit, candidate
    return None, []


def _nearest_single_family_receipts(receipts: list, first_parent: list):
    """The nearest first-parent commit whose receipts are all Claude-family, or None.

    Only a candidate: `_prove_candidate` holds it to the merge gate's own
    single-family docs exception (`receipt_gate`) at that commit before it
    counts, and the caller offers it only when the pull request's current
    files pass `single_family_docs`.
    """
    grouped = {}
    for entry in receipts:
        grouped.setdefault(entry["doc"]["reviewed_head"], []).append(entry)
    for commit in first_parent:
        at_commit = grouped.get(commit, [])
        if at_commit and {entry["family"] for entry in at_commit} == {"claude"}:
            return commit
    return None


def _append_receipt_round(groups: dict, entry: dict) -> None:
    """Check and append one original entry at the caller's validation point."""
    if not is_count(entry["doc"].get("round")):
        unrelated_refuse("a", "receipt_round_unknown: %s" % entry["path"])
    groups.setdefault(entry["lane"], []).append(entry)


def _receipt_round_groups(receipts: list, head: str) -> dict:
    """Round groups for the named head, without selecting or judging receipts."""
    groups = {}
    for entry in receipts:
        if entry["doc"]["reviewed_head"] == head:
            _append_receipt_round(groups, entry)
    return groups


def unrelated_approved_head(
    state: dict,
    receipts: list,
    first_parent: list,
    paths: list,
    digest: str,
    *,
    honour_waiver: bool = True,
    hardening_paths: set | None = None,
) -> tuple:
    """Select nearest exact first-parent A, then validate every receipt at A."""
    approved, entries = _nearest_exact_receipts(receipts, first_parent)
    if approved is None:
        unrelated_refuse("a", APPROVED_HEAD_MISSING)

    required, culprits = diff_tier(paths)
    approved_rounds = {}
    validated = []
    open_receipts = []
    for entry in entries:
        path = entry["path"]
        _append_receipt_round(approved_rounds, entry)
        bugs, harden = _unrelated_receipt(
            entry, counted=True, required=required, culprits=culprits, digest=digest
        )
        validated.append((path, entry["family"], bugs, harden))
        if bugs > 0:
            open_receipts.append(path)
    if open_receipts and (not honour_waiver or waiver_line(state["body"]) is None):
        unrelated_refuse("a", "open_bug_without_waiver: %s" % sorted(open_receipts)[0])
    if hardening_paths is None:
        refuse_unhardened(state["body"], validated)
    else:
        hardening_paths.update(row[0] for row in validated)
    return approved, approved_rounds


def _fetch_receipt_head(
    git_dir: str,
    repository: str,
    entry: dict,
    fetched: dict,
) -> str:
    oid = entry["doc"]["reviewed_head"]
    if oid in fetched:
        return fetched[oid]
    label = "receipt-%d" % len(fetched)
    try:
        ref = _fetch_exact(git_dir, repository, oid, label)
    except Refusal:
        unrelated_refuse(
            "a", "receipt_head_unresolved: %s reviewed_head=%s" % (entry["path"], oid)
        )
    fetched[oid] = ref
    return ref


def _tree_oid(git_dir: str, commit: str, condition: str = "a") -> str:
    tree = _git_line(condition, "rev-parse", "%s^{tree}" % commit, git_dir=git_dir)
    if OID.fullmatch(tree) is None:
        unrelated_refuse(condition, "tree OID was malformed for %s" % commit)
    return tree


# Original entries and ordered metadata; consumers treat the contents as read-only.
ReceiptGuardFacts = namedtuple(
    "ReceiptGuardFacts",
    "open_entries counted unknown duplicates nonmonotonic superseded tree_by_head",
)


def _receipt_guard_facts(
    receipts: list,
    approved: str,
    approved_rounds: dict,
    chain_order: dict,
    chain_trees: set,
    paths: list,
    digest: str,
    *,
    git_dir: str,
    repository: str,
    scopes_by_head: dict | None = None,
    fetched: dict | None = None,
) -> ReceiptGuardFacts:
    """Collect complete receipt facts; fetch/raw failures return no partial result."""
    required, culprits = diff_tier(paths)
    scopes_by_head = scopes_by_head or {}
    by_lane_round = {}
    unknown = []
    for entry in receipts:
        round_value = entry["doc"].get("round")
        if not is_count(round_value):
            unknown.append(entry)
            continue
        by_lane_round.setdefault((entry["lane"], round_value), []).append(entry)

    duplicates = [
        (lane, round_value, sorted(entries, key=lambda item: item["path"]))
        for (lane, round_value), entries in by_lane_round.items()
        if len(entries) > 1
    ]
    duplicates.sort(key=lambda item: (item[0], item[1], [entry["path"] for entry in item[2]]))
    invalid_lanes = {lane for lane, _, _ in duplicates}

    nonmonotonic = []
    positioned = [entry for entry in receipts if entry["doc"]["reviewed_head"] in chain_order]
    for earlier in positioned:
        for later in positioned:
            if earlier["lane"] != later["lane"]:
                continue
            earlier_position = chain_order[earlier["doc"]["reviewed_head"]]
            later_position = chain_order[later["doc"]["reviewed_head"]]
            earlier_round = earlier["doc"].get("round")
            later_round = later["doc"].get("round")
            if (
                earlier_position < later_position
                and is_count(earlier_round)
                and is_count(later_round)
                and earlier_round >= later_round
            ):
                nonmonotonic.append((earlier, later))
                invalid_lanes.add(earlier["lane"])
    nonmonotonic.sort(key=lambda pair: (pair[0]["path"], pair[1]["path"]))

    highest_at_approved = {}
    for lane, entries in approved_rounds.items():
        highest_at_approved[lane] = max(entries, key=lambda entry: entry["doc"]["round"])

    superseded = set()
    for entry in receipts:
        doc, lane = entry["doc"], entry["lane"]
        if not entry["lane_present"]:
            continue
        round_value = doc.get("round")
        baseline = highest_at_approved.get(lane)
        # CI9: like the ordinary gate, a later clean same-lane round r+1 on the
        # chain clears a round-r BUG there (mutations M47, M65, M70 pin it).
        if doc["reviewed_head"] in chain_order:
            baseline = next(
                (
                    candidate
                    for candidate in receipts
                    if candidate["lane"] == lane
                    and candidate["lane_present"]
                    and is_count(round_value)
                    and candidate["doc"].get("round") == round_value + 1
                    and candidate["doc"].get("round_order") == "enforced"
                    and candidate["doc"].get("verdict") == "approved"
                    and candidate["doc"].get("open_bugs") == 0
                    and candidate["doc"]["reviewed_head"] in chain_order
                    and chain_order[doc["reviewed_head"]]
                    < chain_order[candidate["doc"]["reviewed_head"]]
                ),
                None,
            )
            if baseline is None:
                continue
        if (
            baseline is not None
            and is_count(round_value)
            and round_value < baseline["doc"]["round"]
            and lane not in invalid_lanes
            and doc.get("round_order") == "enforced"
            and baseline["doc"].get("round_order") == "enforced"
        ):
            superseded.add(entry["path"])

    fetched = {} if fetched is None else fetched
    tree_by_head = {}
    for entry in receipts:
        head = entry["doc"]["reviewed_head"]
        if entry["path"] in superseded or head in chain_order:
            continue
        ref = _fetch_receipt_head(git_dir, repository, entry, fetched)
        tree_by_head[head] = _tree_oid(git_dir, ref)

    open_entries = []
    counted = []
    for entry in receipts:
        if entry["path"] in superseded:
            continue
        head = entry["doc"]["reviewed_head"]
        code_relevant = head in chain_order or tree_by_head.get(head) in chain_trees
        _, receipt_digest = scopes_by_head.get(head, (paths, digest))
        bugs, harden = _unrelated_receipt(
            entry,
            counted=code_relevant,
            required=required,
            culprits=culprits,
            digest=receipt_digest if code_relevant else digest,
        )
        if code_relevant:
            counted.append((entry["path"], entry["family"], bugs, harden))
        if bugs > 0:
            open_entries.append(entry)

    return ReceiptGuardFacts(
        open_entries, counted, unknown, duplicates, nonmonotonic, superseded, tree_by_head,
    )


def _refuse_round_facts(facts: ReceiptGuardFacts) -> None:
    """Emit native round diagnostics in unknown, duplicate, nonmonotonic order."""
    unknown, duplicates, nonmonotonic = facts.unknown, facts.duplicates, facts.nonmonotonic
    if unknown:
        unrelated_refuse(
            "a", "receipt_round_unknown: %s" % sorted(entry["path"] for entry in unknown)[0]
        )
    if duplicates:
        lane, round_value, entries = duplicates[0]
        unrelated_refuse(
            "a",
            "receipt_round_duplicate: lane=%s round=%s paths=%s"
            % (lane, round_value, ",".join(entry["path"] for entry in entries)),
        )
    if nonmonotonic:
        earlier, later = nonmonotonic[0]
        unrelated_refuse(
            "a",
            "receipt_round_nonmonotonic: lane=%s earlier=%s:%s later=%s:%s"
            % (
                earlier["lane"],
                earlier["path"],
                earlier["doc"]["round"],
                later["path"],
                later["doc"]["round"],
            ),
        )


def _receipt_round_and_tree_gate(
    state: dict,
    receipts: list,
    approved: str,
    approved_rounds: dict,
    chain_order: dict,
    chain_trees: set,
    paths: list,
    digest: str,
    *,
    git_dir: str,
    repository: str,
    scopes_by_head: dict | None = None,
    fetched: dict | None = None,
    honour_waiver: bool = True,
    hardening_paths: set | None = None,
) -> None:
    """Condition (a): tree-bind code checks and veto every non-superseded BUG."""
    facts = _receipt_guard_facts(
        receipts, approved, approved_rounds, chain_order, chain_trees, paths, digest,
        git_dir=git_dir, repository=repository, scopes_by_head=scopes_by_head, fetched=fetched,
    )
    if facts.open_entries and (not honour_waiver or waiver_line(state["body"]) is None):
        unrelated_refuse(
            "a", "open_bug_without_waiver: %s"
            % sorted(entry["path"] for entry in facts.open_entries)[0],
        )
    if hardening_paths is None:
        refuse_unhardened(state["body"], facts.counted)
    else:
        hardening_paths.update(row[0] for row in facts.counted)
    _refuse_round_facts(facts)


def _command(
    condition: str, argv: list, *, data: bytes | None = None, env: dict | None = None
) -> bytes:
    """Run one fail-closed local git or gh read and attribute its failure."""
    try:
        result = subprocess.run(argv, input=data, capture_output=True, check=False, env=env)
    except OSError as exc:
        unrelated_refuse(condition, "%s could not start: %s" % (argv[0], exc))
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip() or "no error text"
        unrelated_refuse(condition, "%s exited %d: %s" % (" ".join(argv), result.returncode, detail))
    return result.stdout


def _proof_git_environment(*, github_credentials: bool = False) -> dict:
    """Git's proof reads see only the configuration this proof sets."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    if github_credentials:
        env.update({
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "credential.helper",
            "GIT_CONFIG_VALUE_0": "",
            "GIT_CONFIG_KEY_1": "credential.https://github.com.helper",
            "GIT_CONFIG_VALUE_1": "!gh auth git-credential",
        })
    return env


def _git(
    condition: str,
    *args: str,
    data: bytes | None = None,
    git_dir: str | None = None,
    github_credentials: bool = False,
) -> bytes:
    argv = ["git", "-c", "core.hooksPath=/dev/null"]
    if git_dir is not None:
        argv.extend(("--git-dir", git_dir))
    argv.extend(args)
    return _command(
        condition,
        argv,
        data=data,
        env=_proof_git_environment(github_credentials=github_credentials),
    )


def _git_line(condition: str, *args: str, git_dir: str | None = None) -> str:
    try:
        value = _git(condition, *args, git_dir=git_dir).decode("ascii", "strict").strip()
    except UnicodeDecodeError:
        unrelated_refuse(condition, "git %s returned non-ASCII output" % " ".join(args))
    if not value:
        unrelated_refuse(condition, "git %s returned no value" % " ".join(args))
    return value


def _git_is_ancestor(condition: str, older: str, newer: str, *, git_dir: str) -> bool:
    """Run git's ancestry predicate; only its documented false status is non-fatal."""
    argv = [
        "git", "-c", "core.hooksPath=/dev/null", "--git-dir", git_dir,
        "merge-base", "--is-ancestor", older, newer,
    ]
    try:
        result = subprocess.run(argv, capture_output=True, check=False, env=_proof_git_environment())
    except OSError as exc:
        unrelated_refuse(condition, "git could not start: %s" % exc)
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    detail = result.stderr.decode("utf-8", "replace").strip() or "no error text"
    unrelated_refuse(condition, "%s exited %d: %s" % (" ".join(argv), result.returncode, detail))


def _fetch_exact(git_dir: str, repository: str, oid: str, label: str) -> str:
    ref = "refs/merge-pr-proof/%s" % label
    _git(
        "b", "fetch", "--quiet", "--no-tags", repository, "+%s:%s" % (oid, ref),
        git_dir=git_dir,
        github_credentials=True,
    )
    fetched = _git_line("b", "rev-parse", "--verify", "%s^{commit}" % ref, git_dir=git_dir)
    if fetched != oid:
        unrelated_refuse("b", "fetched %s %s as %s" % (label, oid, fetched))
    return ref


def _patch_id(git_dir: str, base: str, head: str) -> str:
    patch = _git(
        "b", "diff", "--no-ext-diff", "--no-textconv", "--binary", base, head,
        git_dir=git_dir,
    )
    try:
        line = _git("b", "patch-id", "--verbatim", data=patch, git_dir=git_dir).decode(
            "ascii", "strict"
        ).strip()
    except UnicodeDecodeError:
        unrelated_refuse("b", "git patch-id --verbatim returned non-ASCII output")
    fields = line.split()
    if len(fields) != 2 or not re.fullmatch(r"[0-9a-f]{40,64}", fields[0]):
        unrelated_refuse("b", "verbatim patch-id was missing or malformed")
    return fields[0]


def _name_set(condition: str, git_dir: str, start: str, end: str) -> set:
    data = _git(
        condition, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z",
        start, end,
        git_dir=git_dir,
    )
    try:
        names = data.decode("utf-8").split("\0")
    except UnicodeDecodeError as exc:
        unrelated_refuse(condition, "git diff --name-only was not UTF-8: %s" % exc)
    return {name for name in names if name}


def _update_merge_problem(git_dir: str, actual: str, parents: list) -> str | None:
    """Why an update merge is not conflict-free, or None when its tree is merge-tree's."""
    argv = [
        "git", "-c", "core.hooksPath=/dev/null", "--git-dir", git_dir,
        "merge-tree", "--write-tree", parents[0], parents[1],
    ]
    try:
        result = subprocess.run(argv, capture_output=True, check=False, env=_proof_git_environment())
    except OSError as exc:
        unrelated_refuse("d", "git could not start: %s" % exc)
    # git merge-tree --write-tree exits 1 on a conflict and above 1 on an error.
    if result.returncode == 1:
        return "merge-tree reports a conflict"
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip() or "no error text"
        unrelated_refuse("d", "%s exited %d: %s" % (" ".join(argv), result.returncode, detail))
    lines = result.stdout.decode("ascii", "replace").splitlines()
    if not lines or OID.fullmatch(lines[0]) is None:
        unrelated_refuse("d", "git merge-tree returned a malformed tree for %s" % " ".join(parents))
    if actual != lines[0]:
        return "tree %s differs from merge-tree %s" % (actual, lines[0])
    return None


DIFF_INDEX_LINE = re.compile(rb"index [0-9a-f]+\.\.[0-9a-f]+(?P<mode> [0-7]{6})?")


def _pr_diff(
    git_dir: str, start: str, end: str, pr_paths: list, *, allow_empty: bool = False
) -> bytes:
    """Rule (B)'s bytes: the diff start..end over the PR's paths only.

    The `index` line of a text file names its blobs, which differ whenever the
    base changed that file, so its blob ids are dropped and its mode kept. A
    binary file keeps its `index` line: its patch is not context-checked.
    With `allow_empty` (the PR paths outside the shared ones, which may hold
    only a listed path neither side changed) an empty diff is the empty
    bytes; any other output that is not a diff still refuses.
    """
    data = _git(
        "c", "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--binary",
        "--no-renames", start, end, "--", *pr_paths,
        git_dir=git_dir,
    )
    if allow_empty and not data:
        return b""
    if not data.startswith(b"diff --git "):
        unrelated_refuse("c", "the PR's path-limited diff %s..%s was empty or malformed" % (start, end))
    sections = []
    for section in re.split(rb"(?m)^(?=diff --git )", data):
        lines = section.split(b"\n")
        if not any(line == b"GIT binary patch" or line.startswith(b"Binary files ") for line in lines):
            for number, line in enumerate(lines):
                match = DIFF_INDEX_LINE.fullmatch(line)
                if match is not None:
                    lines[number] = b"index" + (match.group("mode") or b"")
        sections.append(b"\n".join(lines))
    return b"".join(sections)


# Rule (B) on a shared path (MERGE-UPDATE-NONOVERLAP1): one `git diff -U0`
# section per diff, read by _parse_zero_context's grammar.
ZERO_CONTEXT_INDEX = re.compile(rb"index [0-9a-f]{4,64}\.\.[0-9a-f]{4,64} 100(?:644|755)")
ZERO_CONTEXT_HUNK = re.compile(
    rb"@@ -(0|[1-9][0-9]*)(?:,(0|[1-9][0-9]*))? \+(0|[1-9][0-9]*)(?:,(0|[1-9][0-9]*))? @@"
    rb"(?: [^\n]*)?"
)
NO_NEWLINE_MARKER = b"\\ No newline at end of file"


def _zero_context_diff(git_dir: str, start: str, end: str, path: str) -> bytes:
    """Rule (B)'s raw input: the zero-context diff start..end limited to one path."""
    return _git(
        "c", "-c", "core.quotePath=false", "--literal-pathspecs", "diff", "--no-ext-diff",
        "--no-textconv", "--no-renames", "--no-color", "--src-prefix=a/", "--dst-prefix=b/",
        "-U0", start, end, "--", path,
        git_dir=git_dir,
    )


def _parse_zero_context(path: str, data: bytes) -> list:
    """Rule (B)'s grammar: one shared path's `git diff -U0` section, as hunks.

    The accepted form is exactly one section: `diff --git a/<path> b/<path>`;
    `index <old>..<new> <mode>`, whose one mode (100644 or 100755) says the
    path is a regular file on both sides with its mode unchanged; `--- a/<path>`;
    `+++ b/<path>`; then one or more hunks in ascending, non-touching order.
    A hunk header is `@@ -S[,N] +S[,N] @@` with decimal S and N, no leading
    zero (a missing N is 1), and S is 0 only on a side with no lines; git's
    function-context text after one space past the closing `@@` is ignored. Its body is its N removed lines (`-`)
    followed by its N added lines (`+`); git's no-newline marker may follow
    the last line of either run. Every near miss raises ValueError naming its
    rule: an empty diff, a missing final newline, another header (a new,
    deleted, renamed or copied file, a mode change, a binary file, a symlink
    or submodule mode), a malformed hunk header, a line before the first
    hunk, a context or other line, a misplaced marker, counts that disagree
    with the body, a hunk that changes nothing, or hunks out of order. No
    message quotes file content. Returns (old start, old count, new start,
    new count, body) per hunk; body is the hunk's lines after its header, as
    bytes.
    """
    if not data:
        raise ValueError("has no change on the path")
    if not data.endswith(b"\n"):
        raise ValueError("does not end in a newline")
    name = path.encode("utf-8")
    lines = data[:-1].split(b"\n")
    if lines[0] != b"diff --git a/%s b/%s" % (name, name):
        raise ValueError("is not exactly one diff section for the path")
    if len(lines) < 2 or ZERO_CONTEXT_INDEX.fullmatch(lines[1]) is None:
        raise ValueError(
            "is not an in-place change of a regular text file (%s)"
            % (lines[1].decode("utf-8", "replace")[:80] if len(lines) > 1 else "no index line")
        )
    if len(lines) < 4 or lines[2] != b"--- a/" + name or lines[3] != b"+++ b/" + name:
        raise ValueError("is not an in-place text change (no ---/+++ pair for the path)")
    hunks = []
    for line in lines[4:]:
        if line.startswith(b"@@"):
            match = ZERO_CONTEXT_HUNK.fullmatch(line)
            if match is None:
                raise ValueError("has a malformed hunk header after hunk %d" % len(hunks))
            old_start, old_count, new_start, new_count = (
                int(match.group(1)), 1 if match.group(2) is None else int(match.group(2)),
                int(match.group(3)), 1 if match.group(4) is None else int(match.group(4)),
            )
            if (old_start == 0 < old_count) or (new_start == 0 < new_count):
                raise ValueError("has a malformed hunk header after hunk %d" % len(hunks))
            hunks.append((old_start, old_count, new_start, new_count, []))
            continue
        if not hunks:
            raise ValueError("has a line before its first hunk header")
        body = hunks[-1][4]
        if line == NO_NEWLINE_MARKER:
            if not body or body[-1] == NO_NEWLINE_MARKER:
                raise ValueError("hunk %d has a misplaced no-newline marker" % len(hunks))
        elif line[:1] == b"-":
            if any(previous[:1] == b"+" for previous in body):
                raise ValueError("hunk %d removes a line after adding one" % len(hunks))
        elif line[:1] != b"+":
            raise ValueError("hunk %d has a line that is neither removed nor added" % len(hunks))
        body.append(line)
    if not hunks:
        raise ValueError("has no hunk")
    parsed = []
    previous_end = None
    for number, (old_start, old_count, new_start, new_count, body) in enumerate(hunks, 1):
        removed = sum(1 for line in body if line[:1] == b"-")
        added = sum(1 for line in body if line[:1] == b"+")
        if (removed, added) != (old_count, new_count) or removed + added == 0:
            raise ValueError("hunk %d's header counts disagree with its lines" % number)
        low, high = _base_span(old_start, old_count)
        if previous_end is not None and low <= previous_end:
            raise ValueError("hunk %d is out of order" % number)
        previous_end = high
        parsed.append((old_start, old_count, new_start, new_count, b"\n".join(body)))
    return parsed


def _base_span(start: int, count: int) -> tuple:
    """A hunk's old-side lines as a half-open, 0-based interval.

    `-S,N` with N > 0 replaces lines S..S+N-1, the interval [S-1, S-1+N); a
    pure insertion (N = 0) is the point after line S, the empty interval
    [S, S).
    """
    return (start - 1, start - 1 + count) if count else (start, start)


def _shared_path_problem(before: list, main: list, after: list) -> str | None:
    """Rule (B)'s hunk proof on one shared path, or the rule that failed.

    `before` is the PR's hunks merge-base(A)..A, `main` the base's hunks
    merge-base(A)..merge-base(H), and `after` the PR's hunks
    merge-base(H)..H, each from _parse_zero_context. `before` and `main` share
    merge-base(A)'s line numbers. A PR hunk and a base hunk conflict when their
    intervals overlap, touch or have zero unchanged lines between them; two
    insertions at one point, or an insertion at an edge of the other's range,
    conflict. The PR's hunks then pair one to one, in order: equal counts,
    byte-equal bodies, and each after-update start equal to its approved start
    plus the net line delta (added minus removed) of the base hunks wholly
    before it.
    """
    for pr_hunk in before:
        low, high = _base_span(pr_hunk[0], pr_hunk[1])
        for main_hunk in main:
            main_low, main_high = _base_span(main_hunk[0], main_hunk[1])
            if high >= main_low and main_high >= low:
                return "the PR's hunk -%d,%d and main's hunk -%d,%d overlap or touch" % (
                    pr_hunk[0], pr_hunk[1], main_hunk[0], main_hunk[1],
                )
    if len(before) != len(after):
        return "the PR has %d hunk(s) before the update and %d after it" % (
            len(before), len(after),
        )
    for number, (old, new) in enumerate(zip(before, after), 1):
        if (old[1], old[3]) != (new[1], new[3]):
            return "the PR's hunk %d changes a different number of lines after the update" % number
        if old[4] != new[4]:
            return "the PR's hunk %d removes or adds different lines after the update" % number
        low = _base_span(old[0], old[1])[0]
        shift = sum(
            main_hunk[3] - main_hunk[1]
            for main_hunk in main
            if _base_span(main_hunk[0], main_hunk[1])[1] < low
        )
        if new[0] != old[0] + shift:
            return (
                "the PR's hunk %d starts at line %d after the update, not at line %d "
                "where main's earlier hunks moved it" % (number, new[0], old[0] + shift)
            )
    return None


def _scope_at(git_dir: str, commit: str, base_ref: str) -> tuple:
    """The PR paths and their digest at `commit`, relative to the final base lineage."""
    merge_base = _git_line("a", "merge-base", commit, base_ref, git_dir=git_dir)
    paths = sorted(_name_set("a", git_dir, merge_base, commit))
    return paths, files_digest(paths)


def _clean_approval(entry: dict, paths: list, digest: str) -> bool:
    """Whether one receipt is a clean approving receipt at the scope it reviewed."""
    if entry["doc"].get("verdict") != "approved" or entry["doc"].get("open_bugs") != 0:
        return False
    required, culprits = diff_tier(paths)
    try:
        bugs, _ = _unrelated_receipt(
            entry, counted=True, required=required, culprits=culprits, digest=digest
        )
    except Refusal:
        return False
    return bugs == 0


# The delta carry (REVIEW-GATE-DOCS-DELTA1, TOC1; module docstring): the one
# widening of the LBR1 refusal below. Its clauses are numbered as there.
CARRY_TOUCHED = "receipt_carry_forward_reviewed_file_touched: %s"
# The only tree entry modes the delta carry accepts: regular files. Every
# other mode, 120000 (a symlink), 160000 (a submodule) and any mode git may
# add later among them, withholds it.
CARRY_DELTA_MODES = (b"100644", b"100755")
# A collected pytest module's basename (clause 7's test_only_path).
TEST_MODULE_BASENAME = re.compile(r"test_[A-Za-z0-9_]+\.py")


class CarryWithheld(Exception):
    """One delta-carry clause failed: the LBR1 refusal stands and names it."""

    def __init__(self, clause: str, reason: str):
        super().__init__("clause %s: %s" % (clause, reason))
        self.clause = clause


def _carry_withheld(touched: str, withheld: CarryWithheld) -> None:
    refuse("%s (carry_delta withheld: %s)" % (CARRY_TOUCHED % touched, withheld))


def test_only_path_problem(path) -> str | None:
    """Why `path` is not a test-only path (clause 7), the caller check aside; None when it is.

    A path qualifies only when some segment is exactly `tests`, its basename
    fullmatches TEST_MODULE_BASENAME (a collected pytest module: never
    conftest.py, a helper such as receipt_rig.py, a fixture, data or a shell
    test), no GUARD_PATTERNS entry covers it and path_problem finds nothing.
    The caller check (_test_module_callers) is the last condition.
    """
    problem = path_problem(path)
    if problem is not None:
        return "%r is not a repository path (%s)" % (path, problem)
    segments = path.split("/")
    if "tests" not in segments:
        return "%s has no tests segment" % path
    if TEST_MODULE_BASENAME.fullmatch(segments[-1]) is None:
        return "%s is not a test module (test_<name>.py)" % path
    if guard_match(path):
        return "%s is a guard path" % path
    return None


def _test_module_callers(git_dir: str, head: str, module: str) -> list:
    """Every file at `head` other than `module` itself that names its stem as a word.

    `git grep -l -z -w -F` of the stem over every file of the tree at
    `head`, of any type (Python, shell, workflow YAML, config, docs) and in
    any folder, a `tests` folder included: a helper, conftest.py,
    __init__.py or another test module that names the stem is a caller, so
    the chains app -> tests/__init__.py -> module and app ->
    tests/support.py -> module refuse. Exit 1 is git grep's "nothing
    matched"; any other failure, or output it cannot read, refuses.
    """
    stem = module.rsplit("/", 1)[-1][: -len(".py")]
    argv = [
        "git", "-c", "core.hooksPath=/dev/null", "--git-dir", git_dir,
        "grep", "-l", "-z", "-w", "-F", "-e", stem, head,
    ]
    try:
        result = subprocess.run(argv, capture_output=True, check=False, env=_proof_git_environment())
    except OSError as exc:
        refuse("git grep could not start: %s" % exc)
    if result.returncode == 1 and not result.stdout:
        return []
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip() or "no error text"
        refuse("git grep exited %d: %s" % (result.returncode, detail))
    try:
        entries = result.stdout.decode("utf-8", "strict").split("\0")
    except UnicodeDecodeError:
        refuse("git grep named a path that is not UTF-8")
    if entries[-1] != "":
        refuse("git grep output was not NUL-terminated")
    callers = []
    for entry in entries[:-1]:
        prefix = head + ":"
        if not entry.startswith(prefix) or len(entry) == len(prefix):
            refuse("git grep named %r, not a path at %s" % (entry, head))
        path = entry[len(prefix):]
        if path != module:
            callers.append(path)
    return sorted(callers)


def carry_delta_mode_problem(listing: bytes) -> str | None:
    """Why a `git ls-tree -r -z` listing holds an entry the delta carry refuses, or None.

    Each entry is `<mode> SP <type> SP <oid> TAB <path>`, NUL-terminated.
    Only a blob whose mode is in CARRY_DELTA_MODES is accepted; any other
    mode, and any entry that does not parse, is the problem.
    """
    if listing and not listing.endswith(b"\0"):
        return "a tree listing that is not NUL-terminated"
    for entry in listing.split(b"\0")[:-1]:
        metadata, separator, name = entry.partition(b"\t")
        fields = metadata.split(b" ")
        if not separator or not name or len(fields) != 3:
            return "a malformed tree entry %r" % entry
        if fields[0] not in CARRY_DELTA_MODES or fields[1] != b"blob":
            return "mode %s at %s" % (
                fields[0].decode("ascii", "replace"), name.decode("utf-8", "replace"),
            )
    return None


def _carry_delta_tree_problem(git_dir: str, head: str, base_ref: str) -> str | None:
    """Clause 8: why H's tree or the merge tree of H and the base holds a non-regular entry."""
    problem = carry_delta_mode_problem(
        _git("a", "ls-tree", "-r", "-z", "--full-tree", head, git_dir=git_dir)
    )
    if problem is not None:
        return "H %s holds %s" % (head, problem)
    argv = [
        "git", "-c", "core.hooksPath=/dev/null", "--git-dir", git_dir,
        "merge-tree", "--write-tree", head, base_ref,
    ]
    try:
        result = subprocess.run(argv, capture_output=True, check=False, env=_proof_git_environment())
    except OSError as exc:
        return "git merge-tree could not start: %s" % exc
    # git merge-tree --write-tree exits 1 on a conflict and above 1 on an error.
    if result.returncode == 1:
        return "the merge of H %s and the base conflicts" % head
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip() or "no error text"
        return "git merge-tree exited %d: %s" % (result.returncode, detail)
    lines = result.stdout.decode("ascii", "replace").splitlines()
    if not lines or OID.fullmatch(lines[0]) is None:
        return "git merge-tree returned no tree"
    problem = carry_delta_mode_problem(
        _git("a", "ls-tree", "-r", "-z", "--full-tree", lines[0], git_dir=git_dir)
    )
    if problem is not None:
        return "the merge of H %s and the base holds %s" % (head, problem)
    return None


def carry_delta_receipt_check(
    current: dict,
    qualifying: dict,
    qualifying_scope: tuple,
    receipts: list,
    first_parent: list,
    rereviewed: str,
    paths: list,
) -> None:
    """Clauses 1, 3, 5, 6 and 9 of the delta carry, from the receipts alone.

    `current` is the re-review at H (`rereviewed`), `qualifying` the carried
    approval at A and `qualifying_scope` A's (paths, digest); `paths` are the
    pull request's current files. Raises CarryWithheld naming the first
    clause that fails.
    """
    if current["family"] != "claude" or qualifying["family"] != "gpt":
        raise CarryWithheld(
            "1", "the re-review at H is %s and the carried approval %s; only a claude "
            "re-review carries a gpt approval" % (current["family"], qualifying["family"]),
        )
    approved = qualifying["doc"].get("reviewed_head")
    current_round = current["doc"].get("round")
    position = {commit: rank for rank, commit in enumerate(first_parent)}
    previous = [
        entry for entry in receipts
        if entry["lane"] == current["lane"]
        and is_count(current_round)
        and entry["doc"].get("round") == current_round - 1
        and entry["doc"].get("round_order") == "enforced"
    ]
    previous_head = previous[0]["doc"].get("reviewed_head") if len(previous) == 1 else None
    if (
        len(previous) != 1
        or rereviewed not in position
        or approved not in position
        or previous_head not in position
        or not position[rereviewed] < position[approved]
        or not position[rereviewed] < position[previous_head]
    ):
        raise CarryWithheld(
            "3", "A %s and the previous-round head %s are not both older than H %s on its "
            "first-parent chain" % (approved, previous_head, rereviewed),
        )
    carried_round = qualifying["doc"].get("round")
    if not is_count(carried_round):
        raise CarryWithheld("5", "the carried receipt %s has no round" % qualifying["path"])
    for entry in receipts:
        if entry["family"] != qualifying["family"] or entry["path"] == qualifying["path"]:
            continue
        round_value = entry["doc"].get("round")
        if not is_count(round_value):
            raise CarryWithheld("5", "%s has no round" % entry["path"])
        if round_value > carried_round:
            raise CarryWithheld(
                "5", "%s is round %d, later than the carried round %d"
                % (entry["path"], round_value, carried_round),
            )
        head = entry["doc"].get("reviewed_head")
        if approved in position and head in position and position[head] < position[approved]:
            raise CarryWithheld(
                "5", "%s reviewed %s, newer than the carried approval at %s"
                % (entry["path"], head, approved),
            )
    try:
        tier, _ = diff_tier(paths)
    except Refusal as refusal:
        raise CarryWithheld("6", str(refusal))
    if tier not in ("docs", "code"):
        raise CarryWithheld("6", "the pull request's files are %s tier" % tier)
    if previous_head != approved or not _clean_approval(previous[0], *qualifying_scope):
        raise CarryWithheld(
            "9", "the previous-round claude receipt %s is not a clean approval at A %s"
            % (previous[0]["path"], approved),
        )


def carry_delta_chain_kind(git_dir: str, rereviewed: str, base_ref: str, fix_names: set) -> str:
    """Clauses 7 and 8 of the delta carry: `docs` or `tests`, or CarryWithheld.

    `fix_names` is the union of every single-parent fix commit's name set in
    A..H, `rereviewed` is H and `base_ref` the base OID the state read bound.
    """
    union = sorted(fix_names)
    if not union:
        raise CarryWithheld("7", "the fix commits change no path")
    try:
        tier, _ = diff_tier(union)
    except Refusal as refusal:
        raise CarryWithheld("7", str(refusal))
    if tier == "docs":
        kind = "docs"
    else:
        problems = [problem for problem in map(test_only_path_problem, union) if problem]
        if problems:
            raise CarryWithheld(
                "7", "the fix delta is neither docs-only nor test-only: %s" % problems[0]
            )
        for path in union:
            try:
                callers = _test_module_callers(git_dir, rereviewed, path)
            except Refusal as refusal:
                raise CarryWithheld("7", str(refusal))
            if callers:
                raise CarryWithheld("7", "test module %s is named by %s" % (path, callers[0]))
        kind = "tests"
    try:
        problem = _carry_delta_tree_problem(git_dir, rereviewed, base_ref)
    except Refusal as refusal:
        problem = str(refusal)
    if problem is not None:
        raise CarryWithheld("8", problem)
    return kind


def _carry_chain_step(git_dir: str, current: str, base_ref: str, reviewed_paths: set) -> tuple:
    """One commit of A..H: (its parents, a fix commit's name set or None, the reviewed overlap)."""
    _reject_custom_merge_attributes(git_dir, current)
    parents = _git_line(
        "d", "show", "--no-ext-diff", "--no-textconv", "-s", "--format=%P", current,
        git_dir=git_dir,
    ).split()
    if len(parents) == 1:
        names = _name_set("a", git_dir, parents[0], current)
        return parents, names, sorted(reviewed_paths & names)
    if len(parents) == 2:
        if not _git_is_ancestor("d", parents[1], base_ref, git_dir=git_dir):
            unrelated_refuse(
                "d", "%s second parent %s is not an ancestor of the pull request base"
                % (current, parents[1]),
            )
        actual = _tree_oid(git_dir, current, "d")
        expected = _git_line(
            "d", "merge-tree", "--write-tree", parents[0], parents[1], git_dir=git_dir
        ).splitlines()[0]
        if actual != expected:
            unrelated_refuse(
                "d", "%s tree %s differs from merge-tree %s" % (current, actual, expected)
            )
        merge_base = _git_line("c", "merge-base", parents[0], parents[1], git_dir=git_dir)
        return parents, None, sorted(reviewed_paths & _name_set("c", git_dir, merge_base, parents[1]))
    unrelated_refuse(
        "d", "%s has %d parent(s), not one fix parent or two merge parents"
        % (current, len(parents)),
    )


def _carry_fix_chain(
    git_dir: str, approved: str, rereviewed: str, base_ref: str, reviewed_paths: set,
    delta: tuple | None = None,
) -> tuple:
    """Prove A..H is fixes plus CI9-clean base merges; return (that first-parent chain, delta kind).

    A commit in A..H that touches a path F reviewed refuses
    receipt_carry_forward_reviewed_file_touched (LBR1), naming the first such
    path from H, and a base update merge always does. A single-parent fix's
    touch is lifted only by the delta carry: `delta` is (receipt check,
    chain check), the first run at that first touch and the second, given
    the union of every fix commit's name set, once the whole chain is
    walked; each raises CarryWithheld, which leaves the LBR1 refusal naming
    the clause, as does any failure to read the rest of the chain. The kind
    is None when no fix touched a reviewed path.
    """
    current = rereviewed
    newest_first = [current]
    touched = None
    fix_names = set()
    while current != approved:
        try:
            parents, names, overlap = _carry_chain_step(git_dir, current, base_ref, reviewed_paths)
        except Refusal as refusal:
            if touched is None:
                raise
            _carry_withheld(touched, CarryWithheld("7", "the fix chain did not read: %s" % refusal))
        if overlap and names is None:
            # A base update merge keeps LBR1's own refusal.
            if touched is None:
                refuse(CARRY_TOUCHED % overlap[0])
            _carry_withheld(
                touched, CarryWithheld("7", "base merge %s touches %s" % (current, overlap[0]))
            )
        if overlap and touched is None:
            touched = overlap[0]
            if delta is None:
                refuse(CARRY_TOUCHED % touched)
            try:
                delta[0]()
            except CarryWithheld as withheld:
                _carry_withheld(touched, withheld)
        if names is not None:
            fix_names |= names
        current = parents[0]
        newest_first.append(current)
    chain = list(reversed(newest_first))
    if touched is None:
        return chain, None
    try:
        return chain, delta[1](fix_names)
    except CarryWithheld as withheld:
        _carry_withheld(touched, withheld)


def carry_forward_candidates(
    receipts: list,
    first_parent: list,
    paths: list,
    digest: str,
    *,
    git_dir: str,
    base_ref: str,
):
    """Yield every carry candidate H where G approved a delta from/after clean F approval A.

    Each yield is (H, G's receipt at H, F's approval at A, F's scope at A), nearest
    H first. A is F's nearest clean approval at or older than G's previous head;
    no older approval of F is substituted. The fix chain A..H is proved per
    candidate by `_prove_candidate`, not here.
    """
    grouped = {}
    for entry in receipts:
        grouped.setdefault(entry["doc"]["reviewed_head"], []).append(entry)
    position = {commit: rank for rank, commit in enumerate(first_parent)}

    for rereviewed in first_parent:
        rereviewed_position = position[rereviewed]
        for current in grouped.get(rereviewed, []):
            current_round = current["doc"].get("round")
            if (
                not is_count(current_round)
                or current_round < 2
                or current["doc"].get("round_order") != "enforced"
                or not _clean_approval(current, paths, digest)
            ):
                continue
            previous = [
                entry for entry in receipts
                if entry["lane"] == current["lane"]
                and entry["doc"].get("round") == current_round - 1
                and entry["doc"].get("round_order") == "enforced"
            ]
            if len(previous) != 1:
                continue
            delta_base = previous[0]["doc"]["reviewed_head"]
            base_position = position.get(delta_base)
            if base_position is None or base_position <= rereviewed_position:
                continue

            other_family = "gpt" if current["family"] == "claude" else "claude"
            qualifying = None
            qualifying_scope = None
            for approved in first_parent[base_position:]:
                family_candidates = [
                    entry for entry in grouped.get(approved, [])
                    if entry["family"] == other_family
                ]
                if not family_candidates:
                    continue
                approved_paths, approved_digest = _scope_at(git_dir, approved, base_ref)
                candidates = [
                    entry for entry in family_candidates
                    if _clean_approval(entry, approved_paths, approved_digest)
                ]
                if candidates:
                    qualifying = candidates[0]
                    qualifying_scope = (approved_paths, approved_digest)
                    break
            if qualifying is None:
                continue
            yield rereviewed, current, qualifying, qualifying_scope


def _reject_custom_merge_attributes(git_dir: str, commit: str) -> None:
    """Condition (d): custom merge attributes never reach `git merge-tree`."""
    entries = _git("d", "ls-tree", "-rz", "--full-tree", commit, git_dir=git_dir)
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        metadata, separator, name = entry.partition(b"\t")
        fields = metadata.split()
        if not separator or len(fields) != 3:
            unrelated_refuse("d", "git ls-tree returned a malformed entry at %s" % commit)
        if name.rsplit(b"/", 1)[-1] != b".gitattributes":
            continue
        if fields[1] != b"blob":
            unrelated_refuse("d", ".gitattributes is not a blob at %s" % commit)
        contents = _git("d", "cat-file", "blob", fields[2].decode("ascii"), git_dir=git_dir)
        for line in contents.splitlines():
            if not line or line.startswith(b"#"):
                continue
            for attribute in line.split()[1:]:
                if not attribute.startswith(b"merge="):
                    continue
                driver = attribute.removeprefix(b"merge=")
                if driver not in {b"text", b"binary", b"union"}:
                    shown_driver = driver.decode("utf-8", "backslashreplace")
                    shown_name = name.decode("utf-8", "backslashreplace")
                    unrelated_refuse(
                        "d", "custom merge attribute %s in %s at %s"
                        % (shown_driver, shown_name, commit),
                    )


def _json_pages(condition: str, endpoint: str) -> list:
    raw = _command(condition, ["gh", "api", "--paginate", "--slurp", endpoint])
    try:
        pages = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        unrelated_refuse(condition, "gh api %s returned unparseable JSON: %s" % (endpoint, exc))
    if not isinstance(pages, list):
        unrelated_refuse(condition, "gh api %s returned no page list" % endpoint)
    return pages


def _time(condition: str, value, field: str) -> datetime:
    if not isinstance(value, str):
        unrelated_refuse(condition, "%s is missing" % field)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        unrelated_refuse(condition, "%s is not an ISO timestamp: %r" % (field, value))
    if parsed.tzinfo is None:
        unrelated_refuse(condition, "%s has no timezone: %r" % (field, value))
    return parsed.astimezone(timezone.utc)


# The workflows whose long tier the review runner proves before a guard- or
# code-class review, and the inventory that marks each one's long jobs. This is
# the one home of the list: scripts/review reads it from here, and condition
# (e) reads the same required jobs through long_suite_required_jobs and
# LONG_SUITE_ADMISSION.
LONG_SUITE_WORKFLOWS = (
    ("CI", ".github/workflows/ci.yml"),
    ("Skills CI", ".github/workflows/skills-ci.yml"),
)
LONG_SUITE_INVENTORIES = {
    "CI": "scripts/ci/suite-inventory.txt",
    "Skills CI": ".github/skills-suite-inventory.txt",
}
# The job whose step admits a run to the long tier, and that step, for each
# workflow that has one. The review runner's completed_run_proof reads a
# Skills CI run only when this job ran and this step succeeded; condition (e)
# requires the same job, and its step, to have succeeded.
LONG_SUITE_ADMISSION = {
    "Skills CI": ("skills lints", "Long tier: gate reads this head"),
}


class RequiredJobsUnresolved(Exception):
    """A workflow's required job names could not be read."""


def long_suite_required_jobs(checker, inventory_text: str, workflow_text: str) -> set:
    """The GitHub display names of a workflow's long-tier jobs, the jobs a run must pass.

    `checker` is scripts/ci/check-suite-inventory.py, loaded by the caller from
    its own checkout, never from the reviewed head. A parse failure, a long
    job the workflow lacks, a job with no usable name, or two long jobs with
    one name raises RequiredJobsUnresolved.
    """
    try:
        _entries, long_jobs = checker.inventory_entries(inventory_text)
        parsed_jobs = dict(checker._parse_jobs_from_yaml(workflow_text))
    except (Exception, SystemExit) as exc:
        raise RequiredJobsUnresolved(str(exc)) from exc
    names = set()
    for job_id in long_jobs:
        job = parsed_jobs.get(job_id)
        if not isinstance(job, dict):
            raise RequiredJobsUnresolved("long job %s is not in the workflow" % job_id)
        name = job.get("name", job_id)
        if not isinstance(name, str) or not name:
            raise RequiredJobsUnresolved("long job %s has no name" % job_id)
        names.add(name)
    if len(names) != len(long_jobs):
        raise RequiredJobsUnresolved("two long jobs share a name")
    return names


def _suite_inventory_checker():
    """scripts/ci/check-suite-inventory.py from beside this reader, loaded without bytecode."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ci", "check-suite-inventory.py")
    spec = importlib.util.spec_from_file_location("review_receipts_suite_inventory", path)
    if spec is None or spec.loader is None:
        raise RequiredJobsUnresolved("inventory checker missing: %s" % path)
    module = importlib.util.module_from_spec(spec)
    previous_bytecode = sys.dont_write_bytecode
    previous_path = sys.path[:]
    sys.dont_write_bytecode = True
    sys.path.insert(0, os.path.dirname(path))
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit) as exc:
        raise RequiredJobsUnresolved("inventory checker did not load: %s" % exc) from exc
    finally:
        sys.path[:] = previous_path
        sys.dont_write_bytecode = previous_bytecode
    return module


def _blob_text(git_dir: str, commit: str, path: str):
    """`path` at `commit` as UTF-8 text, or None when git cannot show it."""
    argv = [
        "git", "-c", "core.hooksPath=/dev/null", "--git-dir", git_dir,
        "cat-file", "blob", "%s:%s" % (commit, path),
    ]
    try:
        result = subprocess.run(argv, capture_output=True, check=False, env=_proof_git_environment())
    except OSError:
        return None
    if result.returncode != 0:
        return None
    try:
        return result.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _required_jobs_at(git_dir: str, commit: str) -> dict:
    """Condition (e)'s required jobs for each long-suite workflow path, read at `commit`.

    Each maps a required job name to the step of it that must also succeed
    (the admitting step LONG_SUITE_ADMISSION names), or None: the long jobs
    and the admission job, the jobs the review runner's proof requires.
    A workflow whose names cannot be resolved (its inventory or workflow file
    missing at the commit, a parse failure, an empty long tier) maps to None,
    and every job of its runs must then succeed, as for any workflow outside
    the list.
    """
    try:
        checker = _suite_inventory_checker()
    except RequiredJobsUnresolved:
        checker = None
    required = {}
    for workflow, workflow_path in LONG_SUITE_WORKFLOWS:
        names = None
        inventory_text = _blob_text(git_dir, commit, LONG_SUITE_INVENTORIES[workflow])
        workflow_text = _blob_text(git_dir, commit, workflow_path)
        if checker is not None and inventory_text is not None and workflow_text is not None:
            try:
                long_jobs = long_suite_required_jobs(checker, inventory_text, workflow_text)
            except RequiredJobsUnresolved:
                long_jobs = set()
            if long_jobs:
                names = dict.fromkeys(long_jobs)
                admission = LONG_SUITE_ADMISSION.get(workflow)
                if admission is not None:
                    names[admission[0]] = admission[1]
        required[workflow_path] = names
    return required


def _admission_step_gate(run_id, jobs: list, job_name: str, step_name: str) -> None:
    """The one job named `job_name` in the run has exactly one step `step_name`, and it succeeded."""
    matched = [job for job in jobs if job.get("name") == job_name]
    if len(matched) != 1:
        unrelated_refuse(
            "e", "workflow run %s has %d jobs named %s" % (run_id, len(matched), job_name)
        )
    steps = matched[0].get("steps")
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        unrelated_refuse("e", "workflow run %s job %s step list is malformed" % (run_id, job_name))
    conclusions = [step.get("conclusion") for step in steps if step.get("name") == step_name]
    if len(conclusions) != 1:
        unrelated_refuse(
            "e", "workflow run %s job %s has %d steps named %r"
            % (run_id, job_name, len(conclusions), step_name)
        )
    if conclusions[0] != "success":
        unrelated_refuse(
            "e", "workflow run %s job %s step %r conclusion=%r"
            % (run_id, job_name, step_name, conclusions[0])
        )


def _transition_ready_time(slug: str, number: int) -> datetime | None:
    """One complete read of the timeline's draft-flag transitions.

    Returns the latest ready_for_review time when there is one and no
    convert_to_draft event is at or after it; refuses (stale) when the newest
    convert_to_draft event is at or after the newest ready_for_review event,
    both truncated to the whole second as train_pr.py's ready_second compares
    them (GitHub's timeline can lag a re-flip to ready, so the visible ready
    event is the previous cycle's); refuses when there is a convert_to_draft
    event and no ready_for_review event; and returns None when the timeline has
    neither. A convert_to_draft created_at is parsed only when a
    ready_for_review event exists, and a missing or malformed one refuses.
    """
    pages = _json_pages("e", "repos/%s/issues/%d/timeline?per_page=100" % (slug, number))
    ready = []
    converted = []
    for page in pages:
        if not isinstance(page, list):
            unrelated_refuse("e", "timeline page is not a list")
        for event in page:
            if not isinstance(event, dict):
                continue
            kind = event.get("event")
            if kind == "ready_for_review":
                text = event.get("created_at")
                ready.append((_time("e", text, "ready_for_review.created_at"), text))
            elif kind == "convert_to_draft":
                converted.append(event.get("created_at"))
    if ready:
        ready_at, ready_text = max(ready, key=lambda pair: pair[0])
        if converted:
            converted_at, converted_text = max(
                ((_time("e", text, "convert_to_draft.created_at"), text) for text in converted),
                key=lambda pair: pair[0],
            )
            if converted_at.replace(microsecond=0) >= ready_at.replace(microsecond=0):
                unrelated_refuse(
                    "e", "latest ready_for_review event is stale: the pull request was converted "
                    "to draft at %s, not before its newest ready_for_review at %s"
                    % (converted_text, ready_text)
                )
        return ready_at
    if converted:
        unrelated_refuse(
            "e", "latest ready_for_review event is missing: the pull request was converted to draft"
        )
    return None


def _ready_time(slug: str, number: int) -> datetime:
    """The READY time condition (e) counts workflow runs from, or a refusal.

    (a) One or more ready_for_review events: the latest one.
    (b) None, and the pull request provably was opened non-draft: its creation
        time. GitHub records every change of a pull request's draft flag as a
        ready_for_review or convert_to_draft timeline event, so a timeline with
        neither means the flag has not moved since creation; the pull request's
        own record then reading `draft: false` shows it was opened non-draft.
        Two complete timeline reads bracket the record read: a draft-to-ready
        cycle that lands between the first timeline read and the record read
        leaves `draft: false` behind, and the second timeline read sees its
        events, so the creation time counts only when both reads have none.
    (c) Anything else refuses, as does any read that fails or is malformed.
    """
    ready_at = _transition_ready_time(slug, number)
    if ready_at is not None:
        return ready_at
    endpoint = "repos/%s/pulls/%d" % (slug, number)
    raw = _command("e", ["gh", "api", endpoint])
    try:
        pull = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        unrelated_refuse("e", "gh api %s returned unparseable JSON: %s" % (endpoint, exc))
    if not isinstance(pull, dict) or pull.get("number") != number:
        unrelated_refuse("e", "gh api %s did not return pull request %d" % (endpoint, number))
    draft = pull.get("draft")
    if not isinstance(draft, bool):
        unrelated_refuse("e", "pull request draft flag is missing")
    if draft is not False:
        unrelated_refuse(
            "e", "latest ready_for_review event is missing: the pull request was opened as a draft"
        )
    created_at = _time("e", pull.get("created_at"), "pull_request.created_at")
    # The second timeline read: any transition since the first one wins.
    ready_at = _transition_ready_time(slug, number)
    if ready_at is not None:
        return ready_at
    return created_at


# Where GitHub reads a repository's workflow files from, and their suffixes.
WORKFLOW_DIRECTORY = ".github/workflows"
WORKFLOW_SUFFIXES = (".yml", ".yaml")


def _workflow_unreadable(path: str, why: str) -> None:
    refuse("workflow_paths_unreadable: %s (%s)" % (path, why))


def _path_filter_readable(pattern: str) -> bool:
    """Whether a `paths` pattern means the same under pattern_match as in GitHub's filter.

    The shared grammar: `/`-separated segments, none empty, `.` or `..`; a
    `**` segment is zero or more whole segments; any other segment is an
    fnmatch pattern for one segment (`*` never crosses `/`). A `!` negation,
    a `**` inside a segment, a `+` or a backslash is outside it.
    """
    if not pattern or pattern.startswith("!") or "\\" in pattern or "+" in pattern:
        return False
    for segment in pattern.split("/"):
        if segment in ("", ".", ".."):
            return False
        if "**" in segment and segment != "**":
            return False
    return True


# Characters a `paths-ignore` pattern may not carry, whitespace too: GitHub
# gives `?` and `[]` other meanings than fnmatch does, and `{}` have no
# settled meaning. A wider reading on the ignore side drops a workflow GitHub
# runs, so these are refused, never read.
PATHS_IGNORE_OUTSIDE = frozenset("?[]{}")


def _paths_ignore_readable(pattern: str) -> bool:
    """Whether a `paths-ignore` pattern is inside the grammar ignore_match reads exactly.

    The shared grammar (_path_filter_readable), and none of
    PATHS_IGNORE_OUTSIDE or whitespace.
    """
    return _path_filter_readable(pattern) and not any(
        char in PATHS_IGNORE_OUTSIDE or char.isspace() for char in pattern
    )


# GitHub's `pull_request` activity types; the default when `types` is absent;
# and the types that fire on a pull request's head before it merges, READY
# included (a run from any of them can certify the head).
PULL_REQUEST_TYPES = frozenset((
    "assigned", "unassigned", "labeled", "unlabeled", "opened", "edited", "closed", "reopened",
    "synchronize", "converted_to_draft", "locked", "unlocked", "enqueued", "dequeued", "milestoned",
    "demilestoned", "ready_for_review", "review_requested", "review_request_removed",
    "auto_merge_enabled", "auto_merge_disabled",
))
PULL_REQUEST_DEFAULT_TYPES = ("opened", "synchronize", "reopened")
PULL_REQUEST_PRE_MERGE_TYPES = frozenset(("opened", "synchronize", "reopened", "ready_for_review"))
# Characters a branch filter pattern may not carry: GitHub gives each a
# meaning (`?` and `+` repeat the preceding character, `[]` is a class, `!`
# negates, `\` escapes) the reader does not implement; `{}` are refused too.
BRANCH_FILTER_OUTSIDE = frozenset("?+[]!\\{}")


def _branch_filter_regex(pattern: str):
    """The exact regular expression of a GitHub branch filter pattern, or None.

    The grammar, read as GitHub's filter pattern cheat sheet ("Workflow
    syntax for GitHub Actions", "Filter pattern cheat sheet") documents it,
    matched against the whole branch name, case-sensitively:
    - a literal character matches itself;
    - `*` is zero or more characters other than `/` (`feature/*` matches
      `feature/my-branch`, not `feature/a/b`);
    - `**` is zero or more of any character (`feature/**` matches
      `feature/beta-a/my-branch`; `releases/**-alpha` matches
      `releases/beta/3-alpha`);
    - a `**` that is a whole `/`-segment with another segment after it, a
      leading `**/` or a middle `/**/`, also matches zero segments together
      with the `/` after it, as the sheet's `**/README.md` matches
      `README.md` and `docs/**/*.md` matches `docs/README.md`: `**/main`
      matches `main` and `release/**/stable` matches `release/stable`;
    - a trailing `/**` keeps its `/`, as the definition reads and no example
      of the sheet says otherwise: `release/**` does not match `release`.
    A form whose meaning the sheet leaves open is outside the grammar, so
    its workflow is refused, never dropped: an empty pattern, an empty
    segment (a leading or trailing `/`, or `//`), whitespace, `***`, and any
    BRANCH_FILTER_OUTSIDE character.
    """
    if (
        not pattern
        or "***" in pattern
        or any(char in BRANCH_FILTER_OUTSIDE or char.isspace() for char in pattern)
    ):
        return None
    segments = pattern.split("/")
    if "" in segments:
        return None
    parts = []
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment == "**" and not last:
            # Zero or more whole segments, each with its `/`.
            parts.append("(?:.*/)?")
            continue
        parts.append(".*".join(
            "[^/]*".join(re.escape(literal) for literal in piece.split("*")) for piece in segment.split("**")
        ))
        if not last:
            parts.append("/")
    return re.compile("".join(parts))


def _filter_list(path: str, trigger: dict, key: str) -> list:
    """`on.pull_request.<key>` as a non-empty list of strings, or a refusal."""
    values = trigger[key]
    if not isinstance(values, list) or not values or not all(isinstance(value, str) for value in values):
        _workflow_unreadable(path, "`on.pull_request.%s` is not a non-empty list of strings" % key)
    return values


def _branch_filter_admits(path: str, trigger: dict, key: str, base: str) -> bool:
    """Whether a pattern of `on.pull_request.<key>` matches `base`; every pattern must be readable."""
    matched = False
    for pattern in _filter_list(path, trigger, key):
        regex = _branch_filter_regex(pattern)
        if regex is None:
            _workflow_unreadable(path, "branch pattern %r is outside the branch filter grammar" % (pattern,))
        matched = matched or regex.fullmatch(base) is not None
    return matched


def _pull_request_filter(path: str, doc, base: str) -> tuple:
    """(whether the workflow runs on a pull request into `base`, its `paths` list or None for every
    one, its `paths-ignore` list or None for none).

    Every filter is read, and refused when unreadable, before any of them
    decides: an unreadable filter never drops a workflow. `paths-ignore` is a
    non-empty list of strings, each inside _paths_ignore_readable's grammar,
    and never together with `paths` (GitHub forbids the pair).
    """
    if not isinstance(doc, dict):
        _workflow_unreadable(path, "the workflow is not a mapping")
    # YAML 1.1, which PyYAML reads, loads an unquoted `on` key as True.
    keys = [key for key in doc if key == "on" or key is True]
    if len(keys) != 1:
        _workflow_unreadable(path, "the workflow has no single `on` key")
    on = doc[keys[0]]
    if isinstance(on, str):
        return on == "pull_request", None, None
    if isinstance(on, list):
        if not all(isinstance(event, str) for event in on):
            _workflow_unreadable(path, "`on` lists an event that is not a name")
        return "pull_request" in on, None, None
    if not isinstance(on, dict):
        _workflow_unreadable(path, "`on` is not an event, a list or a mapping")
    if "pull_request" not in on:
        return False, None, None
    trigger = on["pull_request"]
    if trigger is None:
        return True, None, None
    if not isinstance(trigger, dict):
        _workflow_unreadable(path, "`on.pull_request` is not a mapping")
    if "paths" in trigger and "paths-ignore" in trigger:
        _workflow_unreadable(path, "`on.pull_request` has both `paths` and `paths-ignore`")
    if "branches" in trigger and "branches-ignore" in trigger:
        _workflow_unreadable(path, "`on.pull_request` has both `branches` and `branches-ignore`")
    runs = True
    types = PULL_REQUEST_DEFAULT_TYPES
    if "types" in trigger:
        types = _filter_list(path, trigger, "types")
        for kind in types:
            if kind not in PULL_REQUEST_TYPES:
                _workflow_unreadable(path, "`on.pull_request.types` names an unknown type %r" % (kind,))
    if not PULL_REQUEST_PRE_MERGE_TYPES.intersection(types):
        runs = False
    if "branches" in trigger and not _branch_filter_admits(path, trigger, "branches", base):
        runs = False
    if "branches-ignore" in trigger and _branch_filter_admits(path, trigger, "branches-ignore", base):
        runs = False
    if "paths-ignore" in trigger:
        ignore = _filter_list(path, trigger, "paths-ignore")
        for pattern in ignore:
            if not _paths_ignore_readable(pattern):
                _workflow_unreadable(
                    path, "paths-ignore pattern %r is outside the paths-ignore grammar" % (pattern,)
                )
        return runs, None, ignore
    if "paths" not in trigger:
        return runs, None, None
    patterns = trigger["paths"]
    if not isinstance(patterns, list) or not patterns:
        _workflow_unreadable(path, "`on.pull_request.paths` is not a non-empty list")
    for pattern in patterns:
        if not isinstance(pattern, str) or not _path_filter_readable(pattern):
            _workflow_unreadable(path, "path pattern %r is outside the shared glob grammar" % (pattern,))
    return runs, patterns, None


def _workflow_paths(git_dir: str, head: str) -> list:
    """Every `*.yml` and `*.yaml` file directly under WORKFLOW_DIRECTORY at `head`, as GitHub reads them.

    A subdirectory is not GitHub's, and a file of another suffix is not a
    workflow. A workflow path that is not a regular file refuses
    `workflow_paths_unreadable`; a listing git cannot give refuses under (e).
    """
    listing = _git("e", "ls-tree", "-z", head, "--", WORKFLOW_DIRECTORY + "/", git_dir=git_dir)
    entries = []
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        metadata, separator, raw_name = entry.partition(b"\t")
        fields = metadata.split()
        if not separator or len(fields) != 3:
            unrelated_refuse("e", "git ls-tree returned a malformed workflow entry at %s" % head)
        try:
            workflow_path = raw_name.decode("utf-8")
        except UnicodeDecodeError:
            unrelated_refuse("e", "a workflow path at %s is not UTF-8" % head)
        if not workflow_path.endswith(WORKFLOW_SUFFIXES):
            continue
        if fields[1] != b"blob" or fields[0] not in (b"100644", b"100755"):
            _workflow_unreadable(workflow_path, "not a regular file")
        entries.append(workflow_path)
    return entries


def _no_workflow_files(git_dir: str, head: str) -> bool:
    """Whether `head` has no workflow file GitHub reads, read from its fetched tree.

    True only when WORKFLOW_DIRECTORY is absent at `head`, or is a
    directory holding no `*.yml` or `*.yaml` file (_workflow_paths). The
    answer comes from the head's tree, never from the repository's name. A
    WORKFLOW_DIRECTORY that is not a directory, or a tree git cannot list,
    refuses under (e).
    """
    listing = _git("e", "ls-tree", "-z", head, "--", WORKFLOW_DIRECTORY, git_dir=git_dir)
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        metadata, separator, raw_name = entry.partition(b"\t")
        fields = metadata.split()
        if not separator or len(fields) != 3:
            unrelated_refuse("e", "git ls-tree returned a malformed entry at %s" % head)
        if raw_name != WORKFLOW_DIRECTORY.encode("ascii") or fields[1] != b"tree":
            unrelated_refuse("e", "%s at the head is not a directory" % WORKFLOW_DIRECTORY)
    try:
        return not _workflow_paths(git_dir, head)
    except Refusal as refusal:
        text = str(refusal)
        if text.startswith("unrelated_update_refused: "):
            raise
        unrelated_refuse("e", text)


def _no_workflow_ci_gate(
    git_dir: str, approved: str, head_ref: str, base_ref: str, paths: list, base_oid: str
) -> None:
    """Condition (e) at a head with no workflow file (owner decision 2026-11-03).

    There is no CI run to read, so (e) holds only when (1) every path of the
    pull request's current file list has the same tree entry (mode, type and
    blob id, so byte-identical content) at the approved head and at the head,
    or is absent at both, and (2) `git merge-tree --write-tree` of the head
    and the base reports no conflict. Both read only objects fetched by exact
    OID. A repository with any workflow file never reaches this check:
    post_ready_runs_green is its condition (e).
    """
    def entries(commit: str) -> bytes:
        return _git(
            "e", "--literal-pathspecs", "ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths,
            git_dir=git_dir,
        )

    if entries(approved) != entries(head_ref):
        unrelated_refuse(
            "e", "no workflow at the head, and the pull request's files changed between the "
            "approved head %s and the head" % approved,
        )
    argv = [
        "git", "-c", "core.hooksPath=/dev/null", "--git-dir", git_dir,
        "merge-tree", "--write-tree", head_ref, base_ref,
    ]
    try:
        result = subprocess.run(argv, capture_output=True, check=False, env=_proof_git_environment())
    except OSError as exc:
        unrelated_refuse("e", "git could not start: %s" % exc)
    # git merge-tree --write-tree exits 1 on a conflict and above 1 on an error.
    if result.returncode == 1:
        unrelated_refuse(
            "e", "no workflow at the head, and merge-tree of the head and the base %s reports a "
            "conflict" % base_oid,
        )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip() or "no error text"
        unrelated_refuse("e", "%s exited %d: %s" % (" ".join(argv), result.returncode, detail))
    lines = result.stdout.decode("ascii", "replace").splitlines()
    if not lines or OID.fullmatch(lines[0]) is None:
        unrelated_refuse("e", "git merge-tree returned a malformed tree for the head and the base")


def expected_workflows(git_dir: str, head: str, paths, base: str) -> dict:
    """The workflows a pull request into `base` changing `paths` runs, read at `head`: {path: name}.

    `base` is the pull request's base branch name, read live by the caller;
    a missing or empty one refuses `workflow_base_unresolved`, never a
    default. Every `.github/workflows/*.yml` and `*.yaml` file at `head` (a
    subdirectory is not GitHub's) is parsed with the suite-inventory
    checker's strict YAML loader, the parser condition (e)'s required jobs
    come from. A workflow is selected when its `on` names `pull_request` and
    all of these hold for that trigger:
    - `branches` is absent or one of its patterns matches `base`, and
      `branches-ignore` is absent or none of its patterns matches `base`
      (_branch_filter_regex: literal characters, `*` within a `/`-segment,
      `**` across them, a leading `**/` or middle `/**/` also matching zero
      segments, matched against the whole name, case-sensitively);
    - `types` (absent meaning GitHub's default opened, synchronize,
      reopened) includes at least one of opened, synchronize, reopened and
      ready_for_review, the events that fire on a head before it merges;
    - `paths` is absent (it runs on every pull request) or one of its
      patterns matches an entry of `paths` under pattern_match's grammar,
      case-sensitively as GitHub matches;
    - `paths-ignore` is absent, or `paths` is empty, or some entry of
      `paths` (which holds each rename's previous name) matches none of its
      patterns under ignore_match. So a workflow is dropped by
      `paths-ignore` only when the pull request changes at least one path
      and GitHub certainly ignores every one of them.
    An `on` that is an event name or a list of them carries no filter. A
    workflow whose `on` has no `pull_request` trigger never runs on a pull
    request and is not selected. Its name is its `name`, or its path when it
    has none, as GitHub names a run. Anything the reader cannot read exactly
    refuses `workflow_paths_unreadable: <path>`: a file git cannot show as
    UTF-8 text, YAML the loader refuses, an `on` or `pull_request` of another
    shape, a `types`, `branches`, `branches-ignore` or `paths-ignore`
    value that is not a non-empty list of strings, an unknown type name,
    `branches` and `branches-ignore` together or `paths` and `paths-ignore`
    together (GitHub forbids both pairs), a branch pattern outside
    _branch_filter_regex's grammar, a path pattern outside the shared
    grammar (_path_filter_readable), and a `paths-ignore` pattern outside
    _paths_ignore_readable's grammar. A refusal never drops a workflow.
    """
    if not isinstance(base, str) or not base:
        refuse("workflow_base_unresolved: the pull request's base branch is %r" % (base,))
    entries = _workflow_paths(git_dir, head)
    if not entries:
        return {}
    try:
        checker = _suite_inventory_checker()
    except RequiredJobsUnresolved as exc:
        _workflow_unreadable(sorted(entries)[0], "no YAML reader: %s" % exc)
    selected = {}
    for workflow_path in sorted(entries):
        text = _blob_text(git_dir, head, workflow_path)
        if text is None:
            _workflow_unreadable(workflow_path, "git cannot show it as UTF-8 text")
        try:
            doc = checker.yaml.load(text, Loader=checker._StrictUniqueKeyLoader)
        except Exception as exc:  # any loader failure is an unreadable workflow
            lines = str(exc).splitlines()
            _workflow_unreadable(
                workflow_path, "not YAML the reader parses: %s" % (lines[0] if lines else type(exc).__name__)
            )
        runs, patterns, ignore = _pull_request_filter(workflow_path, doc, base)
        if not runs:
            continue
        if patterns is not None and not any(
            pattern_match(pattern, changed) for pattern in patterns for changed in paths
        ):
            continue
        if ignore is not None and paths and all(
            any(ignore_match(pattern, changed) for pattern in ignore) for changed in paths
        ):
            continue
        title = doc.get("name")
        selected[workflow_path] = title if isinstance(title, str) and title else workflow_path
    return selected


def _expected_workflows_e(git_dir: str, head: str, paths, base: str) -> dict:
    """expected_workflows, its refusal under condition (e)."""
    try:
        return expected_workflows(git_dir, head, paths, base)
    except Refusal as refusal:
        text = str(refusal)
        if text.startswith("unrelated_update_refused: "):
            raise
        unrelated_refuse("e", text)


# The stderr line naming a run superseded_cancelled drops: its id, the id of
# the success that supersedes it, the workflow path and the head.
SUPERSEDED_NOTE = (
    "superseded: workflow run %d (cancelled) is not judged: run %d, a later success "
    "of %s on %s, supersedes it\n"
)
# The stderr line when superseded_cancelled or superseded_skipped named a run
# but head_branch_problem did not prove the binding: the head branch and why.
# Nothing is dropped then, neither a cancelled run nor a run with skipped
# jobs, though the line's own wording names only cancelled runs.
UNPROVED_NOTE = "supersession unproved: head branch %s: %s; every cancelled run is judged\n"
# The stderr line naming a run superseded_skipped drops: its id, the id of the
# later full success that supersedes it, the workflow path and the head.
SKIPPED_SUPERSEDED_NOTE = (
    "superseded: workflow run %d (skipped jobs) is not judged: run %d, a later full success "
    "of %s on %s, supersedes it\n"
)
# The stderr line when the unrelated-update fallback could not read the pull
# request's head branch: why; it passes no binding, so nothing is superseded.
UNBOUND_NOTE = "supersession unbound: head branch unreadable: %s; no run is superseded\n"
# head_branch_problem's anchor text when the anchor is the created_at of the
# oldest run on the head (condition (e) without the READY window, and the
# direct path's verdict).
OLDEST_RUN_ANCHOR = "at or after the oldest run on its head"
# Condition (e)'s in-flight labels; it refuses every non-completed status.
# Only merge_pr_runs.py's direct-path verdict waits: still_pending adds
# waiting, requested and pending to RUN_IN_FLIGHT inline. No other status
# itself counts as a wait.
RUN_IN_FLIGHT = ("queued", "in_progress")


def head_branch_problem(
    slug: str, number: int, branch: str, head_repository: str, anchor, anchor_name: str = "after READY",
) -> str | None:
    """Why head branch `branch` is not pull request `number`'s alone, or None.

    One read, `repos/SLUG/pulls?head=OWNER:BRANCH&state=all&per_page=100`,
    the head value percent-encoded whole and OWNER the owner of
    `head_repository`: the list must name `number` with head ref `branch`,
    and no other pull request on the branch may be open, have another state,
    or have closed at or after `anchor`, a datetime. `anchor_name` says what
    the anchor is in the refusal: the train passes READY (the default text),
    while merge_pr_runs.py and post_ready_runs_green pass the created_at of
    the oldest run on the head they read, OLDEST_RUN_ANCHOR, since a sibling
    closed before any counted run existed cannot have started one.
    merge_pr_runs.py reads it for every head on the direct path;
    post_ready_runs_green reads it only before it drops a run
    superseded_cancelled or superseded_skipped named, and train_pr.py's
    certify only before it drops a run superseded_cancelled named. A read
    that fails refuses (`_json_pages`, `_time`).
    """
    head = "%s:%s" % (head_repository.split("/", 1)[0], branch)
    endpoint = "repos/%s/pulls?head=%s&state=all&per_page=100" % (
        slug, urllib.parse.quote(head, safe=""),
    )
    pages = _json_pages("e", endpoint)
    listed_self = False
    for page in pages:
        if not isinstance(page, list):
            return "pull request list for head %s is malformed" % head
        for pull in page:
            if not isinstance(pull, dict) or not isinstance(pull.get("number"), int):
                return "pull request list for head %s has a malformed entry" % head
            other = pull["number"]
            if other == number:
                head_ref = pull.get("head")
                if isinstance(head_ref, dict) and head_ref.get("ref") == branch:
                    listed_self = True
                continue
            state = pull.get("state")
            if state == "open":
                return "pull request #%d also open on head branch %s" % (other, branch)
            if state != "closed":
                return "pull request #%d on head branch %s has state %r" % (other, branch, state)
            closed = _time("e", pull.get("closed_at"), "pull request #%d closed_at" % other)
            if closed >= anchor:
                return "pull request #%d on head branch %s closed %s (%s)" % (
                    other, branch, anchor_name, pull.get("closed_at"),
                )
    if not listed_self:
        return "pull request list for head %s does not list #%d" % (head, number)
    return None


def _supersession_time(value):
    """A run timestamp in UTC, or None when it is not an ISO timestamp with a timezone."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _bound_repository(value, slug: str) -> bool:
    """Whether a run's repository object names `slug` (case-insensitive, as GitHub names it)."""
    name = value.get("full_name") if isinstance(value, dict) else None
    return isinstance(name, str) and name.casefold() == slug.casefold()


def _supersession_key(run, binding: tuple):
    """((path, head), created, id) of a run supersession may read under `binding`, or None.

    `binding` is (branch, slug). None unless the run is a `pull_request` run
    (rule 2) of head branch `branch` exactly whose `head_repository` and
    `repository` both name `slug` (rule 3), with a non-empty workflow `path`
    and `head_sha` (rule 4), a created_at with a timezone and a positive id.
    Such a run is never superseded and never supersedes another. The run's
    `pull_requests` list is never read: GitHub fills it at read time from
    the open pull requests on the head, not from the trigger.
    """
    if not isinstance(run, dict):
        return None
    branch, slug = binding
    path, head = run.get("path"), run.get("head_sha")
    if not isinstance(path, str) or not path or not isinstance(head, str) or not head:
        return None
    if run.get("event") != "pull_request":
        return None
    if run.get("head_branch") != branch:
        return None
    if not _bound_repository(run.get("head_repository"), slug) or not _bound_repository(run.get("repository"), slug):
        return None
    run_id = run.get("id")
    if not is_count(run_id) or run_id == 0:
        return None
    created = _supersession_time(run.get("created_at"))
    if created is None:
        return None
    return (path, head), created, run_id


def superseded_cancelled(runs, binding) -> list:
    """The cancelled runs a later same-workflow success supersedes, as (run, by) pairs.

    `runs` are the counted runs of one head, each already checked for its id
    and head. `binding` is (branch, slug), the head branch and repository of
    the one pull request the caller judges, or None; with no binding (or one
    whose parts are not non-empty strings) nothing is superseded (rule 1).
    The caller proves the binding (head_branch_problem) before it drops a
    run this returns. A run C is superseded by a run S only when:
    both are `pull_request` runs (rule 2) of head branch `branch`, with
    `head_repository` and `repository` both `slug` (rule 3); both name the
    same non-empty workflow `path` and `head_sha` (rule 4); C is completed
    with conclusion cancelled and is its run's first attempt, `run_attempt`
    exactly 1 (rule 5: a re-run keeps created_at, so a later attempt's
    cancellation is never hidden by an older success); S is completed with
    conclusion success and was created while C was alive,
    C.created_at < S.created_at <= C.updated_at, where two runs created in
    the same second order by run id, so (C.created_at, C.id) <
    (S.created_at, S.id) (rule 6). `by` is the
    earliest such S (created_at, then id). Every other run is judged: a
    failure, timed_out or any other conclusion whatever follows it, and a
    cancelled run whose later run has not completed, did not succeed, or
    fails any rule above. A run's `pull_requests` list is never read.
    This is the run a workflow's concurrency group cancels when a re-fire
    of the same pull request (a label such as ci:full) starts a newer run of
    the same workflow on the same head.
    """
    if (
        not isinstance(binding, tuple) or len(binding) != 2
        or not all(isinstance(part, str) and part for part in binding)
    ):
        return []
    keyed = [(run, _supersession_key(run, binding)) for run in runs]
    pairs = []
    for run, key in keyed:
        if key is None or run.get("status") != "completed" or run.get("conclusion") != "cancelled":
            continue
        attempt = run.get("run_attempt")
        if not is_count(attempt) or attempt != 1:
            continue
        alive = _supersession_time(run.get("updated_at"))
        if alive is None:
            continue
        best = None
        for other, other_key in keyed:
            if other_key is None or other.get("status") != "completed" or other.get("conclusion") != "success":
                continue
            if other_key[0] != key[0]:
                continue
            # Rule 6: S created after C, a same-second pair by run id, and
            # while C was alive.
            if not (key[1:] < other_key[1:] and other_key[1] <= alive):
                continue
            if best is None or other_key[1:] < best[1][1:]:
                best = (other, other_key)
        if best is not None:
            pairs.append((run, best[0]))
    return pairs


def superseded_skipped(runs, binding, slug: str) -> list:
    """The runs with skipped jobs a later full same-workflow success supersedes, as (run, by) pairs.

    `runs` are the counted runs of one head, each already checked for its id
    and head; `slug` is the repository whose jobs endpoint is read. `binding`
    is (branch, slug), as for superseded_cancelled; with no binding (or one
    whose parts are not non-empty strings) nothing is superseded and no job
    list is read (clause 1). The caller proves the binding
    (head_branch_problem) before it drops a run this returns. A run K is
    superseded by a run S only when: both have a _supersession_key under the
    binding, with the same workflow path and head (clause 2); K is completed and
    either its conclusion is success, every job concluded success or skipped,
    and at least one is skipped, or its conclusion is skipped, it has at least
    one job, and every job concluded skipped (clause 3); S is completed with
    conclusion success, has at least one job, and every one of its jobs
    concluded success (clause 4); and K.created_at < S.created_at, two runs
    created in the same second ordered by run id (clause 5).
    `by` is the earliest such S (created_at, then id; clause 6). K's job list
    is read only when a later same-workflow success exists, and an S's only
    when K qualifies; each read is the judging loop's jobs endpoint, and an
    unreadable or malformed page refuses under (e) by name (_run_jobs). S is
    never dropped as the superseding run of a pair: the caller still judges
    it, unless S is itself named here as superseded by a later full success.
    That is a chain: a cancelled C that S supersedes (superseded_cancelled),
    then S, which skipped a job, superseded by S2. C and S are dropped and
    S2, the last run of the chain, is judged.
    """
    if (
        not isinstance(binding, tuple) or len(binding) != 2
        or not all(isinstance(part, str) and part for part in binding)
    ):
        return []
    keyed = []
    for run in runs:
        key = _supersession_key(run, binding)
        if key is not None:
            keyed.append((run, key))
    read = {}

    def conclusions(run) -> list:
        if run["id"] not in read:
            read[run["id"]] = [job.get("conclusion") for job in _run_jobs(slug, run["id"])]
        return read[run["id"]]

    pairs = []
    for run, key in keyed:
        # Clause 3: K's run is completed with conclusion success or skipped.
        if run.get("status") != "completed" or run.get("conclusion") not in ("success", "skipped"):
            continue
        # Clauses 2, 4 (S's run) and 5: completed successes of the same path
        # and head created after K, earliest first (clause 6).
        later = sorted(
            (
                (other, other_key) for other, other_key in keyed
                if other.get("status") == "completed" and other.get("conclusion") == "success"
                and other_key[0] == key[0]
                and key[1:] < other_key[1:]
            ),
            key=lambda item: item[1][1:],
        )
        if not later:
            continue
        # Clause 3: a skipped K has jobs and all skipped; a successful K
        # has at least one skipped job and every other job succeeded.
        own = conclusions(run)
        if run.get("conclusion") == "skipped":
            if not own or any(conclusion != "skipped" for conclusion in own):
                continue
        elif "skipped" not in own or any(conclusion not in ("success", "skipped") for conclusion in own):
            continue
        # Clause 4: S has a job, and every one of its jobs succeeded.
        for other, _ in later:
            full = conclusions(other)
            if full and all(conclusion == "success" for conclusion in full):
                pairs.append((run, other))
                break
    return pairs


def post_ready_runs_green(
    slug: str, number: int, sha: str, required_jobs: dict, expected: dict, *,
    head_branch: str | None = None, ready_window: bool = False,
) -> dict:
    """Condition (e): the workflow runs on `sha` certify it, or a refusal.

    Every run GitHub lists for `sha` is counted, whenever it was created
    (owner decision 2026-11-23: one green full-tier run on the exact head
    certifies it, and when a run was created relative to READY plays no
    part). Only with `ready_window`, which the train certificate's L5 and L6
    pass, is a run counted only when it was created after pull request
    `number`'s READY (`_ready_time`). Every run must have a readable
    created_at, and every counted run must name a run id and head `sha`.
    Then, only when the caller passes `head_branch` (the pull request's head
    branch, in `slug`), two kinds of run are dropped under the binding
    (head_branch, slug): a cancelled run superseded_cancelled names
    (SUPERSEDED_NOTE), and a run that succeeded with skipped jobs that
    superseded_skipped names, a later success of its workflow on the head
    whose every job succeeded (SKIPPED_SUPERSEDED_NOTE). Each is named on
    stderr and not judged, once head_branch_problem proves the branch is
    pull request `number`'s alone, anchored on the created_at of the oldest
    counted run (READY with `ready_window`): a sibling pull request closed at
    or after it refuses the proof. When the proof fails, UNPROVED_NOTE names
    why and nothing is dropped. The proof is read only when a run would be
    dropped, and the superseding run is judged like any other unless it is
    itself superseded: in a chain (a cancelled run C superseded by a success
    S with a skipped job, and S by a later full success S2) C and S are
    dropped and S2 is judged, so the last run of a chain always is. A caller
    with no head_branch supersedes nothing.

    Every other counted run is exactly one of four classes. The required
    jobs of a run are the set `required_jobs` maps its workflow `path` to
    (read at the head by `_required_jobs_at`); for any other workflow, and
    for one whose set is unresolved (None), every job is required.
    In flight: status queued or in_progress (RUN_IN_FLIGHT); the reader
    refuses every incomplete run. Only merge_pr_runs.py's direct-path verdict
    waits on queued, in_progress, waiting, requested or pending; still_pending
    builds that set inline rather than extending RUN_IN_FLIGHT.
    Red: any other status but completed, any conclusion but success, no job,
    a malformed job, a required job missing, a job concluded other than
    success or skipped, or an admitting step LONG_SUITE_ADMISSION names that
    did not succeed in a run that would otherwise certify; it refuses by
    name, so a cancelled run no bound success supersedes still refuses.
    Neutral: completed, conclusion success, every job success or skipped,
    and at least one required job skipped: a cheap-tier run, which neither
    certifies nor refuses. With `ready_window` there is no neutral class, and
    such a run refuses on its first skipped required job, as before the
    decision.
    Certifying: completed, conclusion success, every required job present
    and success (the admitting step included), every other job success or
    skipped.
    Runs are judged in list order and the first red or in-flight run
    refuses; one certifying run never stops the judging. Then every workflow
    with a neutral run needs a certifying run of its own `path`, or it
    refuses on its first neutral run's first skipped required job, `workflow
    run <id> job <name> conclusion='skipped'`; a run whose `path` is not a
    string certifies no workflow. Then every workflow in `expected`
    ({path: name}, from expected_workflows) must have a certifying run,
    matched by the run's workflow `path`, or it refuses `workflow <name> has
    no run on <sha>` (`... after READY` with `ready_window`).
    GitHub's run list reports each run's latest attempt and its job list
    that attempt's jobs, so a run re-run after a failure is read as its last
    attempt concluded; a re-run is not refused for being one.

    Returns {path: [certifying runs, in list order]}.
    """
    ready_at = _ready_time(slug, number) if ready_window else None

    run_pages = _json_pages("e", "repos/%s/actions/runs?head_sha=%s&per_page=100" % (slug, sha))
    runs = []
    created = []
    for page in run_pages:
        if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
            unrelated_refuse("e", "workflow-runs page is malformed")
        for run in page["workflow_runs"]:
            if not isinstance(run, dict):
                unrelated_refuse("e", "workflow run is malformed")
            run_created = _time("e", run.get("created_at"), "workflow_run.created_at")
            if ready_at is None or run_created > ready_at:
                runs.append(run)
                created.append(run_created)
    if not runs:
        if ready_window:
            unrelated_refuse("e", "no workflow run on %s was created after READY" % sha)
        unrelated_refuse("e", "no workflow run on %s" % sha)
    for run in runs:
        if not is_count(run.get("id")) or run.get("id") == 0:
            unrelated_refuse("e", "workflow run id is missing")
        if run.get("head_sha") != sha:
            unrelated_refuse("e", "workflow run %s names head %r" % (run["id"], run.get("head_sha")))
    # Only after every run's id and head passed, and only under a binding the
    # caller named and head_branch_problem proves: a cancelled run a bound
    # later success supersedes, and a run with skipped jobs a bound later full
    # success supersedes, are dropped; every other run is judged. A
    # superseding run is judged unless it is itself dropped as superseded (a
    # chain: C cancelled and superseded by S, S superseded by S2), so the last
    # run of a chain always is.
    binding = (head_branch, slug) if head_branch is not None else None
    superseded = superseded_cancelled(runs, binding)
    skipped = superseded_skipped(runs, binding, slug)
    if superseded or skipped:
        # The sibling anchor: the oldest counted run, which every dropped run
        # is at or after; READY in the train's window.
        if ready_window:
            problem = head_branch_problem(slug, number, head_branch, slug, ready_at)
        else:
            problem = head_branch_problem(slug, number, head_branch, slug, min(created), OLDEST_RUN_ANCHOR)
        if problem is not None:
            sys.stderr.write(UNPROVED_NOTE % (head_branch, problem))
            superseded = []
            skipped = []
    for run, by in superseded:
        sys.stderr.write(SUPERSEDED_NOTE % (run["id"], by["id"], run["path"], sha))
    for run, by in skipped:
        sys.stderr.write(SKIPPED_SUPERSEDED_NOTE % (run["id"], by["id"], run["path"], sha))
    dropped = superseded + skipped
    runs = [run for run in runs if not any(run is gone for gone, _ in dropped)]
    certifying = {}
    neutral = []
    for run in runs:
        run_id = run.get("id")
        # In flight (RUN_IN_FLIGHT) and red alike refuse here by status.
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            unrelated_refuse(
                "e", "workflow run %s status=%r conclusion=%r"
                % (run_id, run.get("status"), run.get("conclusion"))
            )
        job_pages = _json_pages("e", "repos/%s/actions/runs/%s/jobs?per_page=100" % (slug, run_id))
        jobs = []
        for page in job_pages:
            if not isinstance(page, dict) or not isinstance(page.get("jobs"), list):
                unrelated_refuse("e", "workflow run %s jobs page is malformed" % run_id)
            jobs.extend(page["jobs"])
        if not jobs:
            unrelated_refuse("e", "workflow run %s has no jobs" % run_id)
        for job in jobs:
            if not isinstance(job, dict):
                unrelated_refuse("e", "workflow run %s has a malformed job" % run_id)
        # The review runner's required jobs for this run's workflow, or None:
        # then every job is required, as for a workflow outside the list.
        path = run.get("path")
        required = required_jobs.get(path) if isinstance(path, str) else None
        if required is not None:
            names = [job.get("name") for job in jobs]
            for required_name in sorted(required):
                if required_name not in names:
                    unrelated_refuse(
                        "e", "workflow run %s required job %s is missing" % (run_id, required_name)
                    )
        skipped_required = None
        for job in jobs:
            job_name = job.get("name")
            if required is None or not isinstance(job_name, str) or job_name in required:
                allowed = ("success",)
            else:
                allowed = ("success", "skipped")
            if job.get("conclusion") in allowed:
                continue
            if job.get("conclusion") == "skipped" and not ready_window:
                # A required job skipped: a cheap-tier run, neutral. It is
                # still read to its last job, so a red job refuses it.
                if skipped_required is None:
                    skipped_required = job
                continue
            unrelated_refuse(
                "e", "workflow run %s job %s conclusion=%r"
                % (run_id, job.get("name", "<unnamed>"), job.get("conclusion"))
            )
        if skipped_required is not None:
            neutral.append((run, skipped_required))
            continue
        for required_name, step_name in sorted((required or {}).items()):
            if step_name is not None:
                _admission_step_gate(run_id, jobs, required_name, step_name)
        if isinstance(path, str):
            certifying.setdefault(path, []).append(run)
    # A workflow whose runs are all neutral has no full-tier run: it refuses
    # on its first neutral run's skipped required job.
    for run, job in neutral:
        path = run.get("path")
        if not isinstance(path, str) or path not in certifying:
            unrelated_refuse(
                "e", "workflow run %s job %s conclusion=%r"
                % (run.get("id"), job.get("name", "<unnamed>"), job.get("conclusion"))
            )
    for workflow_path, workflow_name in sorted(expected.items()):
        if workflow_path not in certifying:
            if ready_window:
                unrelated_refuse("e", "workflow %s has no run on %s after READY" % (workflow_name, sha))
            unrelated_refuse("e", "workflow %s has no run on %s" % (workflow_name, sha))
    return certifying


def prove_unrelated_structure(
    git_dir: str, approved: str, sha: str, base_oid: str, paths: list, *,
    approved_ref: str, head_ref: str, base_ref: str,
) -> tuple:
    """Conditions (b), (c), (d), without receipt, store or CI policy."""
    approved_base = _git_line(
        "b", "merge-base", approved_ref, base_ref, git_dir=git_dir
    )
    head_base = _git_line("b", "merge-base", head_ref, base_ref, git_dir=git_dir)
    old_patch = _patch_id(git_dir, approved_base, approved_ref)
    new_patch = _patch_id(git_dir, head_base, head_ref)
    if old_patch != new_patch:
        unrelated_refuse(
            "b", "verbatim patch-id differs: approved=%s head=%s" % (old_patch, new_patch)
        )

    approved_paths = _name_set("c", git_dir, approved_base, approved_ref)
    overlap = sorted(_name_set("c", git_dir, approved_base, head_base) & approved_paths)
    # Condition (c), rule (B): an overlap no longer refuses on its own. It
    # carries only when every update merge below is conflict-free, every
    # shared path passes the hunk proof, and the PR's path-limited diff over
    # its other paths is byte-identical after the walk.
    touched = "base update touches PR path(s): %s" % ", ".join(overlap)

    current = sha
    walked = []
    chain_tree_by_commit = {}
    while True:
        _reject_custom_merge_attributes(git_dir, current)
        actual = _tree_oid(git_dir, current, "d")
        chain_tree_by_commit[current] = actual
        if current == approved:
            break
        walked.append(current)
        parents = _git_line(
            "d", "show", "--no-ext-diff", "--no-textconv", "-s", "--format=%P", current,
            git_dir=git_dir,
        ).split()
        # Condition (d), rule (A): a single-parent commit whose tree equals its
        # parent's tree (an empty commit) is mechanical; the walk goes on.
        if len(parents) == 1 and actual == _tree_oid(git_dir, parents[0], "d"):
            current = parents[0]
            continue
        if len(parents) != 2:
            unrelated_refuse("d", "%s has %d parent(s), not two" % (current, len(parents)))
        if not _git_is_ancestor("d", parents[1], base_ref, git_dir=git_dir):
            unrelated_refuse(
                "d", "%s second parent %s is not an ancestor of base %s"
                % (current, parents[1], base_oid),
            )
        problem = _update_merge_problem(git_dir, actual, parents)
        if problem is not None:
            if overlap:
                unrelated_refuse(
                    "c", "%s; update merge %s is not conflict-free: %s" % (touched, current, problem)
                )
            unrelated_refuse("d", "%s %s" % (current, problem))
        current = parents[0]
    if overlap:
        pr_paths = sorted(
            set(paths) | approved_paths | _name_set("c", git_dir, head_base, head_ref)
        )
        for path in overlap:
            sides = []
            for label, start, end in (
                ("the PR's diff before the update", approved_base, approved_ref),
                ("main's diff", approved_base, head_base),
                ("the PR's diff after the update", head_base, head_ref),
            ):
                data = _zero_context_diff(git_dir, start, end, path)
                try:
                    sides.append(_parse_zero_context(path, data))
                except ValueError as exc:
                    unrelated_refuse("c", "%s; shared path %s: %s %s" % (touched, path, label, exc))
            problem = _shared_path_problem(*sides)
            if problem is not None:
                unrelated_refuse("c", "%s; shared path %s: %s" % (touched, path, problem))
        others = [path for path in pr_paths if path not in overlap]
        if others and _pr_diff(
            git_dir, approved_base, approved_ref, others, allow_empty=True
        ) != _pr_diff(git_dir, head_base, head_ref, others, allow_empty=True):
            unrelated_refuse("c", "%s; the PR's path-limited diff differs" % touched)
    return walked, chain_tree_by_commit


def _prove_candidate(
    kind: str,
    anchor: str,
    carried,
    state: dict,
    receipts: list,
    first_parent: list,
    sha: str,
    paths: list,
    digest: str,
    *,
    git_dir: str,
    repository: str,
    head_ref: str,
    base_ref: str,
    fetched: dict,
    store: str,
    number: int,
    slug: str,
    carry_delta: dict | None = None,
    honour_waiver: bool = True,
    hardening_paths: set | None = None,
) -> str:
    """Prove one candidate approved head; return it, or raise that candidate's refusal.

    A carry candidate first proves its fix chain A..H; an exact candidate
    validates every receipt at its head; a single-family docs candidate must
    pass the merge gate's own `receipt_gate` at its head on the pull
    request's current files and `slug` (the one-family exception, never a
    copy of its checks). Each then runs conditions (b), (c), (d) and (a)
    from the candidate to the merge head.

    Receipts carry from the approved head to the merge head only when the
    reviewed change is unchanged and every commit between them is mechanical:
    (A) in the (d) walk, a single-parent commit whose tree equals its parent's
    tree is accepted and the walk goes on to that parent; any other
    single-parent commit, a root commit or an octopus refuses. (B) a base
    update that touches a PR path refuses under (c) unless every update merge
    in the walk is conflict-free and the PR's change is unchanged: on each
    shared path (changed by both the PR at A and the base between the two
    merge-bases) the zero-context hunks pass `_shared_path_problem` (no PR
    hunk overlaps or touches a base hunk; the PR's hunks pair one to one with
    equal counts and bytes, each moved only by the base's earlier hunks), and
    the PR's path-limited diff over every other PR path (old and new rename
    paths included, `--no-renames --binary`) is the same bytes at both heads,
    blob ids on a text file's `index` line aside. (b) runs first with git's
    default three context lines, so a base hunk within three lines of a PR
    hunk refuses there: an accepted, fail-closed limit. Under
    (B), condition (e)'s CI is the gate for the combined tree (accepted by the
    owner).

    A carry whose fix chain touched a reviewed path proves the delta carry
    too (clauses 1-9, module docstring); `carry_delta`, when given, then
    gains its `kind` and the `carried` head A.
    """
    if kind == "carry":
        current, qualifying, qualifying_scope = carried
        prefix, delta_kind = _carry_fix_chain(
            git_dir, qualifying["doc"]["reviewed_head"], anchor, base_ref,
            set(qualifying_scope[0]),
            delta=(
                lambda: carry_delta_receipt_check(
                    current, qualifying, qualifying_scope, receipts, first_parent, anchor, paths
                ),
                lambda fix_names: carry_delta_chain_kind(git_dir, anchor, base_ref, fix_names),
            ),
        )
        scopes = {commit: _scope_at(git_dir, commit, base_ref) for commit in prefix}
        rounds = {
            qualifying["lane"]: [qualifying],
            current["lane"]: [current],
        }
        approved, approved_rounds, carry_prefix, scopes_by_head = anchor, rounds, prefix, scopes
    elif kind == "single_family_docs":
        try:
            sole = receipt_gate(state, anchor, store, number, paths, digest, slug)
        except Refusal as refusal:
            unrelated_refuse("a", str(refusal))
        if sole != "single_family_docs":
            unrelated_refuse(
                "a", "single_family_docs_unproved: %s does not pass the one-family docs exception"
                % anchor,
            )
        approved_rounds = _receipt_round_groups(receipts, anchor)
        approved, carry_prefix, scopes_by_head = anchor, [anchor], {}
    else:
        approved, approved_rounds = unrelated_approved_head(
            state, receipts, first_parent, paths, digest, honour_waiver=honour_waiver,
            hardening_paths=hardening_paths,
        )
        carry_prefix = [approved]
        scopes_by_head = {}
    approved_ref = _fetch_exact(git_dir, repository, approved, "approved")

    walked, chain_tree_by_commit = prove_unrelated_structure(
        git_dir, approved, sha, state["baseRefOid"], paths,
        approved_ref=approved_ref, head_ref=head_ref, base_ref=base_ref,
    )
    # Reaching `approved` proves first-parent ancestry. A
    # carried approval also contributes its already-proved A..approved prefix.
    for commit in carry_prefix[:-1]:
        chain_tree_by_commit[commit] = _tree_oid(git_dir, commit)
    ordered_chain = carry_prefix + list(reversed(walked))
    chain_order = {commit: rank for rank, commit in enumerate(ordered_chain)}
    _receipt_round_and_tree_gate(
        state,
        receipts,
        approved,
        approved_rounds,
        chain_order,
        set(chain_tree_by_commit.values()),
        paths,
        digest,
        git_dir=git_dir,
        repository=repository,
        scopes_by_head=scopes_by_head,
        fetched=fetched,
        honour_waiver=honour_waiver,
        hardening_paths=hardening_paths,
    )
    if kind == "carry" and delta_kind is not None and carry_delta is not None:
        carry_delta.update(kind=delta_kind, carried=qualifying["doc"]["reviewed_head"])
    return approved


def select_approved_head(
    state, receipts, first_parent, sha, paths, digest, *,
    git_dir, repository, head_ref, base_ref, store, number, slug,
    honour_waiver=True, stop_at_single_family=False, outcome=None,
    hardening_paths=None,
):
    """Native candidate order and proofs, without CI or file-store discovery.

    `outcome` exposes the nearest kind even on refusal; it grants no authority.
    The ledger caller stops before any single-family file-store proof.
    With hardening_paths, defer coverage to the ledger for exactly the
    winning candidate's validated receipts. Failed candidates publish nothing.
    """
    position = {commit: rank for rank, commit in enumerate(first_parent)}
    nearest, _ = _nearest_exact_receipts(receipts, first_parent)
    candidates = []
    if nearest is not None:
        candidates.append((position[nearest], 0, "", "exact", nearest, None))
    for rereviewed, current, qualifying, qualifying_scope in carry_forward_candidates(
        receipts, first_parent, paths, digest, git_dir=git_dir, base_ref=base_ref
    ):
        candidates.append((
            position[rereviewed], 1, current["lane"], "carry", rereviewed,
            (current, qualifying, qualifying_scope),
        ))
    try:
        docs_only = single_family_docs(paths, slug)
    except Refusal:
        docs_only = False
    single = _nearest_single_family_receipts(receipts, first_parent) if docs_only else None
    if single is not None:
        candidates.append((position[single], 2, "", "single_family_docs", single, None))
    candidates.sort(key=lambda candidate: (candidate[0], candidate[1], candidate[2]))
    if outcome is not None:
        outcome["nearest_kind"] = candidates[0][3] if candidates else None
    fetched = {}
    first_failure = None
    for _, _, _, kind, anchor, carried in candidates:
        if kind == "single_family_docs" and stop_at_single_family:
            unrelated_refuse("a", "single_family_docs_unproved_in_port")
        carry_delta = {}
        selected = set() if hardening_paths is not None else None
        try:
            approved = _prove_candidate(
                kind, anchor, carried, state, receipts, first_parent, sha, paths, digest,
                git_dir=git_dir, repository=repository, head_ref=head_ref,
                base_ref=base_ref, fetched=fetched, store=store, number=number,
                slug=slug, carry_delta=carry_delta, honour_waiver=honour_waiver,
                hardening_paths=selected,
            )
        except Refusal as refusal:
            first_failure = first_failure or refusal
            continue
        if hardening_paths is not None:
            hardening_paths.update(selected)
        return approved, kind, carry_delta, carried
    if not candidates:
        unrelated_refuse("a", APPROVED_HEAD_MISSING)
    raise first_failure


def _fallback_head_branch(owner: str, name: str, number: int) -> str | None:
    """Pull request `number`'s head branch for the fallback's binding, or None.

    One read, PR_IDENTITY_QUERY (the query merge-pr's identity read makes),
    for its headRefName. A read that fails, a response that is not that
    document, a response with `errors`, or a headRefName that is not a
    non-empty string binds nothing: UNBOUND_NOTE names why on stderr and
    None is returned. It never refuses, so a pull request whose condition
    (e) holds with no binding still passes.
    """
    try:
        raw = _graphql(owner, name, number, PR_IDENTITY_QUERY)
    except Refusal as refusal:
        sys.stderr.write(UNBOUND_NOTE % ("the identity read failed: %s" % refusal))
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        sys.stderr.write(UNBOUND_NOTE % "the identity read is not JSON")
        return None
    if isinstance(doc, dict) and "errors" in doc:
        sys.stderr.write(UNBOUND_NOTE % "the identity read returned errors")
        return None
    try:
        branch = doc["data"]["repository"]["pullRequest"]["headRefName"]
    except (KeyError, TypeError, IndexError):
        sys.stderr.write(UNBOUND_NOTE % "the identity read names no headRefName")
        return None
    if not isinstance(branch, str) or not branch:
        sys.stderr.write(UNBOUND_NOTE % ("headRefName is %r" % (branch,)))
        return None
    return branch


def unrelated_update_check(
    state_bytes: bytes, sha: str, store: str, number: int, files_path: str, owner: str, name: str,
    required_head: str | None = None,
    check_ci: bool = True,
    outcome: dict | None = None,
    allow_draft: bool = False,
) -> tuple:
    """Accept stale receipts only when conditions (a)-(e) prove an unrelated base update.

    With `check_ci` false, condition (e) is not read: the review runner asks
    whether only CI stands between the head and the fallback (`--without-ci`).
    `allow_draft` (`--without-ci` only) reads a draft pull request too.
    When `outcome` is a dict it gains `single_family_docs` (whether the
    accepted approved head is a single-family docs approval), `carry_delta`
    (None, or the delta carry's (kind, carried head A)) and `e` (`e`,
    `e-noci` for a head with no workflow file, or None without CI).
    """
    if not REPOSITORY_PART.fullmatch(owner) or not REPOSITORY_PART.fullmatch(name):
        unrelated_refuse("e", "repository name is invalid")
    state = pr_state(state_bytes)
    state_gate(state, sha, allow_draft=allow_draft)
    paths = compare_file_paths(read_bytes(files_path, "pr_files_unresolved"), state["changedFiles"])
    digest = files_digest(paths)
    try:
        check_gated_store(store)
        receipts = _target_receipts(store, number, "%s/%s" % (owner, name))
        refuse_self_hardening(state["body"], number, "%s/%s" % (owner, name))
    except Refusal as refusal:
        unrelated_refuse("a", str(refusal))

    base = state["baseRefName"]
    repository = "https://github.com/%s/%s.git" % (owner, name)
    with tempfile.TemporaryDirectory(prefix="merge-pr-proof-") as proof_root:
        git_dir = os.path.join(proof_root, "repository.git")
        template = os.path.join(proof_root, "template")
        os.mkdir(template, 0o700)
        _git("b", "init", "--quiet", "--bare", "--template=%s" % template, git_dir)
        head_ref = _fetch_exact(git_dir, repository, sha, "head")
        # A head with no workflow file has no CI run to read: condition (e)
        # is then read from git objects below (_no_workflow_ci_gate).
        no_workflows = check_ci and _no_workflow_files(git_dir, head_ref)
        reads_runs = check_ci and not no_workflows
        # Condition (e)'s required jobs, read at the head the runs are on,
        # and the workflows the pull request's own paths select there.
        required_jobs = _required_jobs_at(git_dir, head_ref) if reads_runs else {}
        expected = _expected_workflows_e(git_dir, head_ref, paths, base) if reads_runs else {}
        first_parent = _first_parent_commits(git_dir, head_ref)
        base_ref = _fetch_exact(git_dir, repository, state["baseRefOid"], "base")
        approved, approved_kind, carry_delta, carried = select_approved_head(
            state, receipts, first_parent, sha, paths, digest,
            git_dir=git_dir, repository=repository, head_ref=head_ref, base_ref=base_ref,
            store=store, number=number, slug="%s/%s" % (owner, name),
        )
        if required_head is not None and approved != required_head:
            unrelated_refuse(
                "a", "approved_head_moved: expected=%s selected=%s" % (required_head, approved)
            )
        if no_workflows:
            _no_workflow_ci_gate(
                git_dir, approved, head_ref, base_ref, paths, state["baseRefOid"]
            )

    if outcome is not None:
        outcome["single_family_docs"] = approved_kind == "single_family_docs"
        outcome["carry_delta"] = (
            (carry_delta["kind"], carry_delta["carried"])
            if approved_kind == "carry" and carry_delta else None
        )
        if approved_kind == "carry" and carry_delta:
            outcome["review_receipts"] = [
                (entry["family"], entry["doc"]) for entry in carried[:2]
            ]
        outcome["e"] = None if not check_ci else ("e-noci" if no_workflows else "e")
    if not reads_runs:
        return approved, base, state["baseRefOid"], digest
    # The pull request's head branch, read here with the identity query, binds
    # supersession; post_ready_runs_green proves it (head_branch_problem)
    # before any run is dropped. An unreadable branch binds nothing.
    head_branch = _fallback_head_branch(owner, name, number)
    post_ready_runs_green(
        "%s/%s" % (owner, name), number, sha, required_jobs, expected, head_branch=head_branch
    )
    return approved, base, state["baseRefOid"], digest


def divergence_waiver_path(store: str, number: int) -> str:
    """Where `scripts/review waive-divergence` writes pull request `number`'s D waiver."""
    return os.path.join(store, DIVERGENCE_DIRECTORY, "pr-%d-waiver.json" % number)


def divergence_waiver_problem(doc):
    """Why a D waiver document is not the waiver grammar, or None.

    The grammar is exactly {rule, pr, round, reason, by, at}, plus an optional
    pr_repo: rule "D" (a waiver lifts rule D only), pr and round positive
    whole numbers, reason a string of at least DIVERGENCE_REASON_MIN
    characters once stripped, by a non-blank string, at a UTC time
    `YYYY-MM-DDTHH:MM:SSZ`, and pr_repo, when present, a case-folded
    `owner/repo` (DIVERGENCE_WAIVER_REPO). A waiver without pr_repo lifts
    nothing (divergence).
    """
    if not isinstance(doc, dict):
        return "not a JSON object"
    if set(doc) - {"pr_repo"} != set(DIVERGENCE_WAIVER_KEYS):
        return "keys %s, not %s and an optional pr_repo" % (
            ",".join(sorted(doc)), ",".join(DIVERGENCE_WAIVER_KEYS),
        )
    if doc["rule"] != "D":
        return "rule=%r (a waiver lifts rule D only)" % (doc["rule"],)
    for key in ("pr", "round"):
        if not is_count(doc[key]) or doc[key] < 1:
            return "%s=%r" % (key, doc[key])
    reason = doc["reason"]
    if not isinstance(reason, str) or len(reason.strip()) < DIVERGENCE_REASON_MIN:
        return "reason needs at least %d characters" % DIVERGENCE_REASON_MIN
    if not isinstance(doc["by"], str) or not doc["by"].strip():
        return "by=%r" % (doc["by"],)
    at = doc["at"]
    if not isinstance(at, str) or DIVERGENCE_WAIVER_AT.fullmatch(at) is None:
        return "at=%r" % (at,)
    try:
        datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return "at=%r" % (at,)
    if "pr_repo" in doc and (
        not isinstance(doc["pr_repo"], str) or DIVERGENCE_WAIVER_REPO.fullmatch(doc["pr_repo"]) is None
    ):
        return "pr_repo=%r (a case-folded owner/repo)" % (doc["pr_repo"],)
    return None


def read_divergence_waiver(base: str, number: int):
    """Pull request `number`'s D waiver in the resolved store `base`, or None when there is none.

    A waiver that is a symlink, not a regular file, unreadable, not JSON, or
    not the grammar (divergence_waiver_problem) refuses
    `divergence_waiver_invalid`.
    """
    directory = os.path.join(base, DIVERGENCE_DIRECTORY)
    path = divergence_waiver_path(base, number)
    for candidate in (directory, path):
        try:
            status = os.lstat(candidate)
        except OSError as exc:
            if exc.errno in ABSENT:
                return None
            refuse("divergence_waiver_invalid: %s (%s)" % (candidate, exc))
        wanted = stat.S_ISDIR if candidate == directory else stat.S_ISREG
        if not wanted(status.st_mode):
            refuse("divergence_waiver_invalid: %s (not a %s)" % (
                candidate, "directory" if candidate == directory else "regular file",
            ))
    data = read_bytes(path, "divergence_waiver_invalid", single_link=True)
    try:
        doc = json.loads(data.decode("utf-8"))
    except ValueError:
        refuse("divergence_waiver_invalid: %s (not JSON)" % path)
    problem = divergence_waiver_problem(doc)
    if problem is not None:
        refuse("divergence_waiver_invalid: %s %s" % (path, problem))
    return doc


def _divergence_receipts(store: str, number: int, pr_repo: str, *, carry_from: dict | None = None) -> tuple:
    """The resolved store and the countable receipts of pull request `number` of
    repository `pr_repo` (a case-folded `owner/repo`) as (lane, round, doc).

    Every receipt is read as the gate reads one (collect, adjudications and
    settlements, the lane, family, head and pull request checks); each of the pull request's
    receipts with a review verdict must also have a known open BUG count, a
    whole round, well-formed rubric fields and cells the gate re-derives. A
    receipt whose lane gave no verdict (FAILED_VERDICTS) counts nothing. The
    lane is the runner's directory namespace (a Sol run that fell back
    stays `sol`). A receipt with this number whose `pr_repo` names
    another repository (a non-empty string whose case-fold differs) is not
    this pull request's receipt: it counts nothing. A receipt with this
    number whose `pr_repo` is missing, empty or not a string (one written
    before the runner recorded it) cannot be placed, and refuses
    `divergence_receipt_repo_unknown`: it is never counted, since an entry
    of it that matches a block residual would remove that residual from B,
    and never skipped, since it may be one of this pull request's rounds.
    """
    found = collect(store)
    base = os.path.realpath(store)
    superseded, siblings, chain_stale = read_in_place(base, found)
    entries = []
    for path, doc in found:
        if path in superseded:
            continue
        if not isinstance(doc, dict):
            refuse("receipt_unparseable: %s (not a JSON object)" % path)
        verdict = doc.get("verdict")
        lane = doc.get("lane")
        fam = family(doc.get("served_model"))
        if fam is None and verdict in FAILED_VERDICTS and doc.get("served_model") is None:
            fam = LANE_FAMILY.get(lane) if isinstance(lane, str) else None
        if lane is not None:
            if not isinstance(lane, str) or lane not in LANE_FAMILY:
                refuse("receipt_lane_unknown: %s lane=%r" % (path, lane))
            if fam is not None and fam != LANE_FAMILY[lane]:
                refuse(
                    "receipt_lane_family_mismatch: %s lane=%s served_model=%s"
                    % (path, lane, doc.get("served_model"))
                )
        reviewed = doc.get("reviewed_head")
        if not isinstance(reviewed, str) or OID.fullmatch(reviewed) is None:
            refuse("receipt_unparseable: %s (reviewed_head)" % path)
        if fam is None:
            refuse("receipt_family_unrecognised: %s served_model=%r" % (path, doc.get("served_model")))
        if not is_pr(doc.get("pr"), number):
            relative = os.path.relpath(path, base).replace(os.sep, "/")
            if not other_pr(doc.get("pr"), relative, number) and not (
                "pr" in doc and diff_receipt(doc["pr"], relative)
            ):
                refuse("receipt_wrong_pr: %s names pr=%r, not %d" % (path, doc.get("pr"), number))
            continue
        recorded_repo = doc.get("pr_repo")
        if not isinstance(recorded_repo, str) or not recorded_repo:
            # A receipt with this number that names no repository cannot be
            # placed: counting it can suppress B, skipping it can drop a round.
            refuse("divergence_receipt_repo_unknown: %s pr_repo=%s" % (
                path, repr(recorded_repo) if "pr_repo" in doc else "missing",
            ))
        if recorded_repo.casefold() != pr_repo:
            # Another repository's pull request with this number: not this
            # pull request's round.
            continue
        if path in chain_stale:
            refuse_chain_stale(path, _receipt_directory_lane(path, store, number, lane, fam), doc)
        round_number = doc.get("round")
        if not is_count(round_number) or round_number < 1:
            refuse("receipt_unparseable: %s (round)" % path)
        entries.append((path, _receipt_directory_lane(path, store, number, lane, fam), doc))
    peers = [(lane, doc) for _, lane, doc in entries]
    counted = []
    carry_read = carry_from is None
    for path, lane, doc in entries:
        verdict = doc.get("verdict")
        if verdict in FAILED_VERDICTS:
            continue
        if verdict not in ("approved", "changes_requested"):
            refuse("receipt_incomplete: %s" % path)
        bugs = doc.get("open_bugs")
        if not is_count(bugs):
            refuse("receipt_open_bugs_unknown: %s" % path)
        rubric_harden(path, doc, bugs)
        if carry_from is not None and os.path.relpath(path, base).replace(os.sep, "/") == carry_from["receipt"]:
            # A runner about to carry its selected prior round analyses that
            # round's normalized cells, bound to the exact bytes it selected.
            # This does not admit a stale latest receipt to the merge gate.
            if hashlib.sha256(read_bytes(path, "receipt_unreadable", single_link=True)).hexdigest() != carry_from["sha256"]:
                refuse("receipt_contradictory: %s (carry source bytes changed)" % path)
            carry_read = True
            if "severity_rubric" in doc:
                doc = carry_guard_file_drift(doc)
        # Unlike both merge paths, divergence reads history across heads so the
        # runner starts over the same prior chains as before guard-list drift.
        refuse_cell_contradictions(path, doc, lane, peers, settled=path in siblings, historical=True)
        counted.append((lane, doc["round"], doc))
    if not carry_read:
        refuse("receipt_contradictory: carry source is not an active receipt")
    return base, counted


@named_failures
def divergence(store: str, number: int, round_number: int, pr_repo: str, *, carry_from: dict | None = None) -> dict:
    """Whether pull request `number` of repository `pr_repo` diverged at round `round_number`.

    A pull request is its repository (`owner/repo`, compared case-folded) and
    its number together: a receipt counts only when its `pr` is `number` and
    its `pr_repo` names `pr_repo`; one with this number whose `pr_repo` is
    missing, empty or not a string refuses `divergence_receipt_repo_unknown`.

    Pure over the store: every indexed receipt of the pull request at rounds
    up to N is read as the gate reads it (_divergence_receipts), with the D
    waiver (read_divergence_waiver); nothing is cached or written. Rules are
    evaluated in the order B, C, D, and the first that fires is the verdict.
    With one lane's receipt at a round the rules evaluate over it alone.

    - B, residual chain: among the block findings of the round-N receipts
      that name a `residual_of` and carry no `if_minor_claimed`, a block
      residual is one whose matched entry in the same lane's round N-1
      receipt is a block entry (an id no such receipt holds counts as a block
      residual: it cannot be shown not to be one). B fires at
      DIVERGENCE_ROOTS distinct `residual_root`s, or when a block residual's
      matched entry is itself a residual (a depth-2 chain).
    - C, structural fix: a block finding with `fix: structural` in two
      receipts, both lanes at N or one lane at N-1 and at N. Any receipt at
      N-1 or N with such a finding, when C does not fire, owes the director's
      call: `call_owed` names its first finding, the latest round's first.
    - D, count backstop: a lane's new blocks at round N (the entries of a
      receipt's `findings` whose cell is block; carried `blocks_carried`
      entries never count, so `open_bugs`, which cannot fall under the
      carry, is not read) number at least its new blocks at round N-1 and
      at least DIVERGENCE_COUNT_FLOOR: the most over its round-N receipts
      against the fewest over its round N-1 receipts. A receipt from before
      the severity rubric has no findings and no carry: its open BUG count
      is its own new blocks. A waiver lifts D only, and only when its
      pr_repo, pr and round all name this pull request and this round; one
      without pr_repo lifts nothing.

    Returns {"verdict": "B"|"C"|"D"|None, "detail": str, "call_owed":
    None|{"rule": "C", "finding": id}}. `detail` names what fired; with no
    verdict it lists the lanes with a receipt at round N (`none` when there
    is none). Refuses what the gate refuses, `divergence_receipt_repo_unknown`
    and `divergence_waiver_invalid`.
    """
    repo = pr_repo.casefold()
    base, counted = _divergence_receipts(store, number, repo, carry_from=carry_from)
    waiver = read_divergence_waiver(base, number)
    at = {}
    for lane, receipt_round, doc in counted:
        if receipt_round <= round_number:
            at.setdefault((lane, receipt_round), []).append(doc)
    current = sorted(lane for lane, receipt_round in at if receipt_round == round_number)
    previous_round = round_number - 1

    def priors(lane: str, ident: str) -> list:
        return [
            entry
            for doc in at.get((lane, previous_round), [])
            for name in ("findings", "hardened_carried", "nits_carried", "blocks_carried")
            for entry in doc.get(name) or []
            if carried_id(entry) == ident
        ]

    # B: residual chains.
    roots = set()
    chains = []
    for lane in current:
        for doc in at[(lane, round_number)]:
            for entry in doc.get("findings") or []:
                ident = entry.get("residual_of")
                if entry.get("cell") != "block" or ident is None or entry.get("if_minor_claimed"):
                    continue
                matched = priors(lane, ident)
                blocks = [prior for prior in matched if prior.get("cell") == "block"]
                if matched and not blocks:
                    continue
                roots.add(entry.get("residual_root") or ident)
                for prior in blocks:
                    if prior.get("residual_of") is not None:
                        chains.append("%s <- %s <- %s" % (carried_id(entry), ident, prior["residual_of"]))
    result = {"verdict": None, "detail": None, "call_owed": None}
    if len(roots) >= DIVERGENCE_ROOTS:
        result.update(verdict="B", detail="%d roots: %s" % (len(roots), " ".join(sorted(roots))))
    elif chains:
        result.update(verdict="B", detail="depth 2: %s" % "; ".join(chains))

    # C: structural block bullets, by receipt.
    structural = []
    for receipt_round in (round_number, previous_round):
        for lane in sorted(lane for lane, at_round in at if at_round == receipt_round):
            for doc in at[(lane, receipt_round)]:
                ids = [
                    carried_id(entry) or entry_locator(entry)
                    for entry in doc.get("findings") or []
                    if entry.get("cell") == "block" and entry.get("fix") == "structural"
                ]
                if ids:
                    structural.append((lane, receipt_round, ids))
    lanes_at_n = {lane for lane, receipt_round, _ in structural if receipt_round == round_number}
    lanes_at_both = lanes_at_n & {lane for lane, receipt_round, _ in structural if receipt_round == previous_round}
    c_fires = len(lanes_at_n) >= 2 or bool(lanes_at_both)
    if c_fires and result["verdict"] is None:
        result.update(verdict="C", detail="structural %s" % "; ".join(
            "%s r%d %s" % (lane, receipt_round, " ".join(ids)) for lane, receipt_round, ids in structural
        ))
    if not c_fires and structural:
        result["call_owed"] = {"rule": "C", "finding": structural[0][2][0]}

    # D: the count backstop, over each receipt's own new blocks.
    def new_blocks(doc: dict) -> int:
        if "severity_rubric" not in doc:
            # Before the rubric a receipt had no findings and no carry: its
            # open BUG count is what that round found.
            return doc["open_bugs"]
        return sum(1 for entry in doc.get("findings") or [] if entry.get("cell") == "block")

    counts = []
    for lane in current:
        if (lane, previous_round) not in at:
            continue
        now = max(new_blocks(doc) for doc in at[(lane, round_number)])
        before = min(new_blocks(doc) for doc in at[(lane, previous_round)])
        if now >= before and now >= DIVERGENCE_COUNT_FLOOR:
            counts.append("%s r%d %d -> r%d %d" % (lane, previous_round, before, round_number, now))
    waived = (
        waiver is not None
        and waiver.get("pr_repo") == repo
        and waiver["pr"] == number
        and waiver["round"] == round_number
    )
    if counts and not waived and result["verdict"] is None:
        result.update(verdict="D", detail="new blocks %s" % "; ".join(counts))
    if result["verdict"] is None:
        result["detail"] = ", ".join(current) or "none"
    return result


def divergence_line(result: dict) -> str:
    """The one line `scripts/review diverged` and `scripts/review run` print for a divergence() result."""
    if result["verdict"] is not None:
        return "diverged: %s %s" % (result["verdict"], result["detail"])
    if result["call_owed"] is not None:
        return "divergence_call_owed: C %s" % result["call_owed"]["finding"]
    return "converging: %s" % result["detail"]


@named_failures
def compare_endpoint(state_bytes: bytes, owner: str, name: str) -> str:
    """The comparison the gate's file lists come from: read 1's base OID to its head OID.

    Both ends are named by sha, the same comparison the review runner tiers
    the reviewed head by, so its answer cannot change between the two lists.
    """
    if not REPOSITORY_PART.fullmatch(owner) or not REPOSITORY_PART.fullmatch(name):
        refuse("compare_argument_invalid: %r/%r" % (owner, name))
    state = pr_state(state_bytes)
    return "repos/%s/%s/compare/%s...%s" % (owner, name, state["baseRefOid"], state["headRefOid"])


@named_failures
def merge_check(
    state_bytes: bytes, sha: str, store: str, number: int, files_path: str, slug: str
) -> tuple:
    """Return base state, file digest and the sole receipt family, when applicable."""
    state = pr_state(state_bytes)
    state_gate(state, sha)
    paths = compare_file_paths(read_bytes(files_path, "pr_files_unresolved"), state["changedFiles"])
    digest = files_digest(paths)
    single_family = receipt_gate(state, sha, store, number, paths, digest, slug)
    return state["default"], state["baseRefOid"], digest, single_family


@named_failures
def recheck_check(
    state_bytes: bytes,
    sha: str,
    store: str,
    number: int,
    files_path: str,
    state1_path: str,
    files_sha256: str,
    slug: str,
) -> bool:
    """The last check before the merge call, on read 2 and the second file list.

    Read 2 must equal read 1 (the bytes merge_check decided on) on every
    field, the second list must hash like the first, and the whole gate must
    pass again on read 2, the second list and the store read again.
    """
    first = pr_state(read_bytes(state1_path, "recheck_argument_invalid: --state1"))
    final = pr_state(state_bytes)
    for field, moved in STATE_FIELDS:
        if first[field] != final[field]:
            refuse(moved % (shown(field, first[field]), shown(field, final[field])))
    state_gate(final, sha)
    paths = compare_file_paths(read_bytes(files_path, "pr_files_unresolved"), final["changedFiles"])
    digest = files_digest(paths)
    if digest != files_sha256:
        refuse("pr_files_moved_before_merge: files_sha256 %s -> %s" % (files_sha256, digest))
    return receipt_gate(final, sha, store, number, paths, files_sha256, slug)


@named_failures
def ready_check(sha: str, store: str, number: int, repo: str, selection: dict | None = None) -> tuple:
    """The READY gate: whether `sha` holds a clean two-family receipt pair for `repo`.

    scripts/roll-land.sh runs it, as `ready <sha> <store> <pr number> --repo
    OWNER/REPO`, on the pull request head it read from GitHub just before
    `gh pr ready`, with the repository it read that head from, and flips
    only when it passes. Besides current-head receipts, it accepts a two-family
    pair whose original ledger-retained patch proves the sole-parent and complete
    tree equality in prove_reviewed_patch. Missing evidence retains the stale-head
    refusal. The store
    is held to the gated commands' checks (check_gated_store, through
    current_receipts) and the receipts on `sha` to the merge check's
    per-head predicate (current_receipts): a receipt from each family, every
    one complete, with a known open BUG count. The repository is bound
    (current_receipts' `pr_repo`): every receipt on `sha` for this pull
    request number must name `repo` as its `pr_repo`, compared casefolded,
    so a store shared across repositories never lets another repository's
    pull request with the same number and head lift this gate; a missing,
    empty or non-string one refuses receipt_repo_unknown, another
    repository receipt_repo_mismatch. `repo` itself must be OWNER/REPO, two
    REPOSITORY_PART names around one slash, else ready_argument_invalid.
    Both families are
    required, so the merge check's single-family docs allowance does not
    apply, and with no file list there is no tier check. The one exception
    is the Sol refusal pair (current_receipts' allow_sol_refused): one
    Claude family on a head whose store records two Sol refusals, which
    returns sol_refused True so that roll-land.sh writes the line
    sol_refused_line derives into the body before it flips. Any open BUG on
    `sha` then refuses ready_open_bug naming each such receipt and its
    family: no waiver line is read here, since a waiver lives in the pull
    request body, which only the merge check reads. A changes_requested
    receipt with no open BUG (hardens only) passes, as it does at merge.
    Returns the families, sorted, and whether the Sol refusal pair was used.
    """
    if OID.fullmatch(sha) is None:
        refuse("ready_argument_invalid: <sha> %r" % sha)
    owner, slash, name = repo.partition("/")
    if not slash or not REPOSITORY_PART.fullmatch(owner) or not REPOSITORY_PART.fullmatch(name):
        refuse("ready_argument_invalid: --repo %r" % repo)
    refusals: list = []
    selected = []
    current = current_receipts(
        store, sha, number, pr_repo=repo, allow_sol_refused=True, sol_refused=refusals,
        selected=selected,
    )
    open_receipts = [(path, fam, bugs) for path, fam, bugs, _ in current if bugs > 0]
    if open_receipts:
        refuse(
            "ready_open_bug: %s"
            % "; ".join(
                "%s family=%s open_bugs=%d" % (path, fam, bugs) for path, fam, bugs in open_receipts
            )
        )
    if selection is not None:
        selection["receipts"] = selected
        selection["sol_line"] = sol_refused_line(refusals, sha) if refusals else ""
    return sorted({fam for _, fam, _, _ in current}), bool(refusals)


@named_failures
def sol_refused_line_check(sha: str, store: str, number: int, repo: str) -> str:
    """The `sol-refused-line` command: the body line for `sha`'s Sol refusal pair.

    It reads the store as `ready` does (current_receipts with
    allow_sol_refused, the repository bound) and prints sol_refused_line.
    Refuses sol_refused_line_unavailable when no counted pair names `sha`,
    and sol_refused_line_argument_invalid on a malformed head or --repo.
    """
    if OID.fullmatch(sha) is None:
        refuse("sol_refused_line_argument_invalid: <sha> %r" % sha)
    owner, slash, name = repo.partition("/")
    if not slash or not REPOSITORY_PART.fullmatch(owner) or not REPOSITORY_PART.fullmatch(name):
        refuse("sol_refused_line_argument_invalid: --repo %r" % repo)
    refusals: list = []
    current_receipts(store, sha, number, pr_repo=repo, allow_sol_refused=True, sol_refused=refusals)
    if not refusals:
        refuse("sol_refused_line_unavailable: no counted pair of Sol refusals names %s" % sha)
    return sol_refused_line(refusals, sha)


# The one sentence printed for a minor note whose displayed sentence fails the
# public-optics scan. Plain ASCII, none of the characters the prose escaper
# touches, and no tool, person, path or id, so the printed bytes equal this
# constant.
MINOR_NOTE_PLACEHOLDER = "This note was withheld from the public text."


def render_review(receipts: list, sol_line: str = "") -> str:
    """Deterministic Markdown from the gate's selected (family, document) pairs.

    Printed grammar (no implicit defaults): tier docs|code|guard; round and
    located line positive JSON integers (not bool); family claude|gpt; lane
    claude-empirical|sol|<fallback lane>, agreeing with family; served_model a 1..128
    ASCII token [A-Za-z0-9][A-Za-z0-9._/-]* agreeing with family; reviewed_head
    40 lowercase hex (displayed as eight); verdict approved|changes_requested;
    open_bugs and optional cells.{block,harden,nit} nonnegative JSON integers.
    Issues is the sum of cells when present, otherwise open_bugs.

    Optional findings/nits_carried/fixed_by_delta are lists of objects.
    Minor notes are cell_reason=minor-note entries: description 1..4096
    characters on one line, displayed through its first sentence (a .!? at
    end or before whitespace); file a 1..512 character string, optionally with
    a positive line, or both explicitly null for 'unlocated'. Minor note files
    may name non-repo paths and render as escaped text. A line without a file
    refuses. Fixed blocks require a repo-relative POSIX path and print that
    locator and settle.kind, one of probe-run, lane-probe, quote, group-member.
    Every string printed refuses any is_flagged character, including controls
    and Unicode line separators. Those checks run before the scan, so a
    malformed description refuses and is never replaced. Validated display
    values and composed entry lines pass public optics before Markdown
    escaping. A minor note's displayed sentence that fails that scan is not
    printed. Its line is two spaces, a dash, a space, Minor, a space, the
    locator, a colon, a space, and MINOR_NOTE_PLACEHOLDER. That constant is
    one plain ASCII sentence, and its printed bytes equal the constant. Only
    that sentence's own hit withholds. A hit in the locator file or line, any
    header field, a settled block, the Sol refusal line, or a list that fails
    to load refuses under its existing name and writes nothing. The line with
    the placeholder in place is scanned again with the raw locator before
    escaping, just like an ordinary entry; a hit there refuses under the
    composed-line name. After the render succeeds, one stderr line per list
    that withheld at least one sentence reads
    "review_render_withheld: <list> <count>", where <list> is findings or
    nits_carried and <count> is a positive decimal integer. That line carries
    no receipt text and is never written to stdout. Inline code uses paired
    maximal backtick runs of equal length; its contents pass through verbatim.
    Outside code, Markdown structure is escaped before HTML so entities stay
    intact. An unmatched run makes the whole value a literal code span,
    with a delimiter longer
    than every run and padding when a boundary backtick would join it.
    sol_line is only the line derived by sol_refused_line from certified
    refusal records, not caller narrative; it is validated here and prepended
    visibly by roll-land, not repeated in the block. Order: round, lane, full
    head, then rendered bytes; findings retain receipt order. One trailing newline.
    """
    import html
    spec = importlib.util.spec_from_file_location(
        "review_render_boundary", os.path.join(os.path.dirname(__file__), "roll_land_required.py")
    )
    boundary = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(boundary)
    is_flagged = boundary.is_flagged
    spec = importlib.util.spec_from_file_location(
        "review_render_optics", os.path.join(os.path.dirname(__file__), "check-pr-optics.py")
    )
    optics = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = optics
    spec.loader.exec_module(optics)
    rules = optics.parse_rows(optics.BUILTIN_ROWS, "built-in")
    try:
        list_path, source = optics.resolve_list(None)
        if list_path is not None:
            rules.extend(optics.load_list(list_path, source))
    except optics.OpticsError as error:
        refuse("review_render_public_optics: " + str(error))

    def optics_hit(value):
        return any(rule.pattern.search(value) for rule in rules)

    def public_optics(value, name):
        if optics_hit(value):
            refuse("review_render_public_optics: " + name)

    def invalid(name):
        refuse("review_render_field_invalid: " + name)

    def text(value, name, bound):
        if not isinstance(value, str) or not 1 <= len(value) <= bound:
            invalid(name)
        if any(is_flagged(char) for char in value):
            refuse("review_render_control_character: " + name)
        return value

    def word(value, name, choices):
        value = text(value, name, 128)
        if value not in choices:
            invalid(name)
        public_optics(value, name)
        return value

    def count(value, name, positive=False):
        if not is_count(value) or (positive and value == 0):
            invalid(name)
        public_optics(str(value), name)
        return value

    def escaped(value, name):
        public_optics(value, name)

        def prose(part):
            return html.escape(re.sub(
                r"[\\`*_{}\[\]()|#+~]|!(?=\[)", lambda match: "\\" + match.group(),
                part,
            ), quote=True)

        runs = list(re.finditer(r"`+", value))
        parts = []
        start = index = 0
        while index < len(runs):
            opening = runs[index]
            closing_index = next(
                (other for other in range(index + 1, len(runs))
                 if runs[other].group() == opening.group()), None,
            )
            if closing_index is None:
                delimiter = "`" * (max(len(run.group()) for run in runs) + 1)
                padding = " " if (
                    value.startswith("`") or value.endswith("`")
                    or (value.startswith(" ") and value.endswith(" "))
                ) else ""
                return delimiter + padding + value + padding + delimiter
            closing = runs[closing_index]
            parts.append(prose(value[start:opening.start()]))
            parts.append(value[opening.start():closing.end()])
            start = closing.end()
            index = closing_index + 1
        parts.append(prose(value[start:]))
        return "".join(parts)

    def locator(entry, name, minor_note=False):
        file, line = entry.get("file"), entry.get("line")
        if "file" not in entry or "line" not in entry:
            invalid(name + ".location")
        if file is None and line is None:
            return "unlocated"
        file = text(file, name + ".file", 512)
        if not minor_note and path_problem(file) is not None:
            invalid(name + ".file")
        public_optics(file, name + ".file")
        if line is None:
            return file
        count(line, name + ".line", True)
        return file + ":" + str(line)

    def entry_line(entry, name, label, detail):
        location = locator(entry, name, minor_note=label == "Minor")
        public_optics(detail, name + ".description")
        public_optics("  - %s %s: %s" % (label, location, detail), name)
        return "  - %s %s: %s" % (
            label, escaped(location, name + ".file"), escaped(detail, name + ".description")
        )

    withheld = {"findings": 0, "nits_carried": 0}
    rows = []
    for fam, doc in receipts:
        fam = word(fam, "family", ("claude", "gpt"))
        tier = word(doc.get("tier"), "tier", TIER_RANK)
        round_number = count(doc.get("round"), "round", True)
        lane = word(doc.get("lane"), "lane", LANE_FAMILY)
        model = text(doc.get("served_model"), "served_model", 128)
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", model) is None or family(model) != fam or LANE_FAMILY[lane] != fam:
            invalid("served_model")
        public_optics(model, "served_model")
        head = text(doc.get("reviewed_head"), "reviewed_head", 40)
        if OID.fullmatch(head) is None:
            invalid("reviewed_head")
        public_optics(head[:8], "reviewed_head")
        verdict = word(doc.get("verdict"), "verdict", ("approved", "changes_requested"))
        issues = count(doc.get("open_bugs"), "open_bugs")
        if "cells" in doc:
            cells = doc["cells"]
            if not isinstance(cells, dict):
                invalid("cells")
            issues = sum(count(cells.get(key), "cells." + key) for key in CELLS)
        lines = [
            "- Round %d; lane %s; family %s; model %s; tier %s; head %s; verdict %s; issues %d."
            % (round_number, lane, fam, model, tier, head[:8], verdict, issues)
        ]
        for name in ("fixed_by_delta", "findings", "nits_carried"):
            entries = doc.get(name, [])
            if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
                invalid(name)
            for entry in entries:
                if name == "fixed_by_delta":
                    settle = entry.get("settle")
                    if not isinstance(settle, dict):
                        invalid(name + ".settle")
                    kind = word(settle.get("kind"), name + ".settle.kind", ("probe-run", "lane-probe", "quote", "group-member"))
                    lines.append(entry_line(entry, name, "Settled block", kind + "."))
                elif entry.get("cell_reason") == MINOR_NOTE_REASON:
                    note = text(entry.get("description"), name + ".description", 4096)
                    first = re.split(r"(?<=[.!?])\s+", note, maxsplit=1)[0]
                    if optics_hit(first):
                        location = locator(entry, name, minor_note=True)
                        public_optics("  - Minor %s: %s" % (location, MINOR_NOTE_PLACEHOLDER), name)
                        lines.append("  - Minor %s: %s" % (
                            escaped(location, name + ".file"), MINOR_NOTE_PLACEHOLDER,
                        ))
                        withheld[name] += 1
                    else:
                        lines.append(entry_line(entry, name, "Minor", first))
        rows.append((round_number, lane, head, "\n".join(lines)))
    if not rows:
        invalid("receipts")
    output = "## Review\n\n" + "\n".join(row[3] for row in sorted(rows)) + "\n"
    if sol_line:
        public_optics(text(sol_line, "sol_refusal", 4096), "sol_refusal")
    for list_name in ("findings", "nits_carried"):
        withheld_count = withheld[list_name]
        if withheld_count:
            sys.stderr.write("review_render_withheld: %s %d\n" % (list_name, withheld_count))
    return output


def write_review_render(directory: str, receipts: list, sol_line: str = "") -> None:
    """Write only after validation, into roll-land's private mktemp directory.

    Gate reads and rendering share documents in memory: another receipt writer
    cannot substitute bytes between certification and display. Exclusive files
    refuse a competing writer; roll-land removes its private files on exit.
    Body-edit/READY failures keep the existing draft/reflip recovery contract.
    """
    block = render_review(receipts, sol_line)
    try:
        for name, value in (("review.md", block), ("sol-line", sol_line)):
            with open(os.path.join(directory, name), "x", encoding="utf-8") as handle:
                handle.write(value)
    except OSError:
        refuse("review_render_unwritable: rendered review")


# The merge train. scripts/train-pr.sh forms a train: its manifest
# `<train scratch>/trains/<id>/train.json` and its marker `trains/open.json`, in
# the merging seat's scratch, the parent of the train's home receipt store
# (the manifest's top-level `receipts`). A member's reviews may live in
# another seat's store: the manifest records each member's store as its
# `receipts`, and the train head commit binds each one by digest, with the
# member's recorded approval, in its `Train-Stores:` trailer, and the home
# store by digest in its `Train-Home-Store:` trailer. A merge acts on the
# approval and the single-family decision of merge-pr.sh's own final receipt
# gate, passed to `train`; it never recomputes them. Every record carries
# the `receipts` keys, and one without them is unreadable
# (`train_manifest_unreadable`): the author can rewrite both a copied
# manifest and the train head's message, so nothing proves a record older
# than the stores, and none is read as one.
# merge-pr.sh --train lands one member at a time through
# `train`, `train-landing` and `train-landed` below and appends one line per
# landed member, and one per halt, to `<train scratch>/trains.log`. The
# manifest only names which train, which order and which store; every claim
# the reader acts on is re-read from git objects fetched by exact OID and
# from GitHub.
TRAIN_DIRECTORY = "trains"
TRAIN_LOCK = "open.json"
TRAIN_MANIFEST = "train.json"
TRAIN_LOG = "trains.log"
# The train head commit's binding of each member to its store and its
# recorded approval: one line, `Train-Stores: #N=<sha256 of the store's
# resolved path>:<approved head> ...`, in member order; and of the home store:
# one line, `Train-Home-Store: <sha256 of its resolved path>`.
TRAIN_STORES = "Train-Stores:"
TRAIN_STORE_TOKEN = re.compile(r"#([1-9][0-9]*)=([0-9a-f]{64}):([0-9a-f]{40})")
TRAIN_HOME_STORE = "Train-Home-Store:"
TRAIN_HOME_LINE = re.compile(r"Train-Home-Store: ([0-9a-f]{64})")


@functools.lru_cache(maxsize=1)
def train_locks():
    """Only train verbs need this sibling; the receipt reader also ships standalone."""
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "train_lock.py")
    spec = importlib.util.spec_from_file_location("train_lock", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except OSError as exc:
        refuse("train_manifest_lock_unavailable: %s" % exc)
    return module


TRAIN_OPEN_STATES = ("formed", "landing")
TRAIN_BRANCH_PREFIX = "train/"
TRAIN_LABEL = "train"
# A completed job (or run) with one of these conclusions is an observed
# failure. `cancelled` is not one: the train cancels its update runs.
TRAIN_RED = ("failure", "timed_out", "startup_failure", "action_required")
# _observed_red's kind for a ci.yml push run on main that skipped a job no
# valid main tree proof covers (scripts/ci/main_tree_proof.py). It is never
# read as red; the train readers refuse it by its own name.
TRAIN_SKIP_UNPROVEN = "skip_unproven"
# merge-pr.sh's exit code when a member merged and the train then halted.
TRAIN_HALTED = 5


@named_failures
def identity_check(doc_bytes: bytes) -> None:
    """Refuse a merge train's own pull request: head branch `train/...` or label `train`."""
    try:
        doc = json.loads(doc_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        refuse("pr_identity_unreadable: not JSON")
    if not isinstance(doc, dict) or "errors" in doc:
        refuse("pr_identity_unreadable: %s" % ("errors" if isinstance(doc, dict) else "not an object"))
    try:
        pull = doc["data"]["repository"]["pullRequest"]
        branch = pull["headRefName"]
        total = pull["labels"]["totalCount"]
        nodes = pull["labels"]["nodes"]
    except (KeyError, TypeError) as missing:
        refuse("pr_identity_unreadable: %s" % missing)
    if not isinstance(branch, str) or not branch:
        refuse("pr_identity_unreadable: headRefName")
    if not is_count(total) or not isinstance(nodes, list) or len(nodes) != total:
        refuse("pr_identity_unreadable: labels (a list of every label)")
    labels = []
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("name"), str):
            refuse("pr_identity_unreadable: a label has no name")
        labels.append(node["name"])
    if branch.casefold().startswith(TRAIN_BRANCH_PREFIX):
        refuse("train_pr_never_merges: head branch %s is a merge train's" % branch)
    if any(label.casefold() == TRAIN_LABEL for label in labels):
        refuse("train_pr_never_merges: label %s marks a merge train's pull request" % TRAIN_LABEL)


def _train_reread(prefix: str, fn, *args, **kwargs):
    """A shared helper's refusal behind the train's `prefix`, its condition prefix dropped."""
    try:
        return fn(*args, **kwargs)
    except Refusal as refusal:
        text = str(refusal)
        if text.startswith("unrelated_update_refused: "):
            text = text[len("unrelated_update_refused: "):]
        refuse(prefix + text)


def train_store_recorded(value) -> bool:
    """A manifest `receipts` value: a nonempty absolute path, as `form` records a resolved store."""
    return isinstance(value, str) and value.startswith("/")


def train_store_digest(real: str) -> str:
    """A store's `Train-Stores:` token: sha256 of its resolved path, 64 lowercase hex."""
    return hashlib.sha256(real.encode("utf-8")).hexdigest()


def train_store_tokens(message: str) -> tuple:
    """The train head's `Train-Stores:` trailer as ([(number, digest, approval), ...], None), or (None, why).

    The grammar is exactly one line `Train-Stores: #N=<64 lowercase
    hex>:<40 lowercase hex>`, further tokens each after one space, no number
    twice. No such line is
    `missing`; a second line in any case, another spacing, a bullet, a
    token of another shape or a repeated number is `malformed`.
    """
    lines = [line for line in message.splitlines() if line.strip().casefold().startswith(TRAIN_STORES.casefold()[:-1])]
    if not lines:
        return None, "missing"
    if len(lines) != 1 or not lines[0].startswith(TRAIN_STORES + " "):
        return None, "malformed"
    tokens = []
    for word in lines[0][len(TRAIN_STORES) + 1:].split(" "):
        match = TRAIN_STORE_TOKEN.fullmatch(word)
        if match is None:
            return None, "malformed"
        tokens.append((int(match.group(1)), match.group(2), match.group(3)))
    numbers = [number for number, _, _ in tokens]
    if len(set(numbers)) != len(numbers):
        return None, "malformed"
    return tokens, None


def train_store_bound(doc: dict, number: int, real: str, message: str) -> None:
    """Refuse unless the train head's `Train-Stores:` trailer binds member `number` to the store `real`.

    The trailer names every member, in manifest order, once; member
    `number`'s token must be `train_store_digest(real)`.
    """
    recorded = train_store_digest(real)
    tokens, why = train_store_tokens(message)
    if tokens is not None and [token for token, _, _ in tokens] != [member["pr"] for member in doc["members"]]:
        tokens, why = None, "malformed"
    if tokens is None:
        refuse("train_manifest_store_unbound: #%d recorded=%s trailer=%s" % (number, recorded, why))
    trailer = {token: digest for token, digest, _ in tokens}[number]
    if trailer != recorded:
        refuse("train_manifest_store_unbound: #%d recorded=%s trailer=%s" % (number, recorded, trailer))


def train_recorded_approval(doc: dict, number: int) -> str:
    """The approval the manifest records for member `number`: its `approved_head`, else its reviewed head."""
    member = next(item for item in doc["members"] if item["pr"] == number)
    return member.get("approved_head", member["head"])


def train_bound_approval(doc: dict, number: int, message: str) -> tuple:
    """The approval member `number`'s `Train-Stores:` token binds, as (approval, None), or (None, why).

    `why` is `missing` or `malformed`, as for the store binding: the trailer
    must name every member once, in member order.
    """
    tokens, why = train_store_tokens(message)
    if tokens is not None and [token for token, _, _ in tokens] != [member["pr"] for member in doc["members"]]:
        tokens, why = None, "malformed"
    if tokens is None:
        return None, why
    return {token: approval for token, _, approval in tokens}[number], None


def train_approval_bound(doc: dict, number: int, message: str) -> None:
    """Refuse unless member `number`'s recorded approval is the one its `Train-Stores:` token binds."""
    recorded = train_recorded_approval(doc, number)
    trailer, why = train_bound_approval(doc, number, message)
    if trailer != recorded:
        refuse("train_manifest_approval_unbound: #%d recorded=%s trailer=%s" % (number, recorded, trailer or why))


def train_home_token(message: str) -> tuple:
    """The train head's `Train-Home-Store:` trailer as (digest, None), or (None, why).

    The grammar is exactly one line `Train-Home-Store: <64 lowercase hex>`.
    No such line is `missing`; a second line in any case, another spacing,
    a token of another shape or anything after it is `malformed`.
    """
    lines = [
        line for line in message.splitlines()
        if line.strip().casefold().startswith(TRAIN_HOME_STORE.casefold()[:-1])
    ]
    if not lines:
        return None, "missing"
    if len(lines) != 1:
        return None, "malformed"
    match = TRAIN_HOME_LINE.fullmatch(lines[0])
    if match is None:
        return None, "malformed"
    return match.group(1), None


def train_home_bound(doc: dict, message: str) -> None:
    """Refuse unless the train head's `Train-Home-Store:` trailer binds the manifest's home store."""
    recorded = train_store_digest(os.path.realpath(doc["receipts"]))
    trailer, why = train_home_token(message)
    if trailer is None:
        refuse("train_manifest_home_unbound: recorded=%s trailer=%s" % (recorded, why))
    if trailer != recorded:
        refuse("train_manifest_home_unbound: recorded=%s trailer=%s" % (recorded, trailer))


def _manifest_problem(doc) -> str | None:
    """What is wrong with a manifest's shape, or None."""
    if not isinstance(doc, dict):
        return "not an object"
    if doc.get("version") != 1:
        return "version is not 1"
    if not isinstance(doc.get("id"), str) or train_locks().TRAIN_ID.fullmatch(doc["id"]) is None:
        return "id"
    for field in ("repo", "base", "state"):
        if not isinstance(doc.get(field), str) or not doc[field]:
            return field
    for field in ("main", "final_tree"):
        if not isinstance(doc.get(field), str) or OID.fullmatch(doc[field]) is None:
            return field
    if not is_count(doc.get("train_pr")) or doc["train_pr"] == 0:
        return "train_pr"
    union = doc.get("union")
    if not isinstance(union, list) or any(path_problem(path) is not None for path in union):
        return "union"
    if "halt_reason" in doc and not isinstance(doc["halt_reason"], str):
        return "halt_reason"
    if not train_store_recorded(doc.get("receipts")):
        return "receipts"
    members = doc.get("members")
    if not isinstance(members, list) or not members:
        return "members"
    numbers = set()
    for position, member in enumerate(members, 1):
        if not isinstance(member, dict):
            return "member %d" % position
        if not is_count(member.get("pr")) or member["pr"] == 0 or member["pr"] in numbers:
            return "member %d pr" % position
        numbers.add(member["pr"])
        if not isinstance(member.get("url"), str):
            return "member %d url" % position
        # Every member records its store: a record without them is unreadable.
        if not train_store_recorded(member.get("receipts")):
            return "member %d receipts" % position
        for field in ("head", "expected_tree"):
            if not isinstance(member.get(field), str) or OID.fullmatch(member[field]) is None:
                return "member %d %s" % (position, field)
        for field in ("update_head", "landed"):
            if field in member and (not isinstance(member[field], str) or OID.fullmatch(member[field]) is None):
                return "member %d %s" % (position, field)
        if "left" in member and (not isinstance(member["left"], str) or not member["left"]):
            return "member %d left" % position
        if "landed" in member and "left" in member:
            return "member %d is both landed and left" % position
        files = member.get("files")
        if not isinstance(files, list) or any(path_problem(path) is not None for path in files):
            return "member %d files" % position
    # The train run tests the final tree; the last member's landing must reach it.
    if members[-1]["expected_tree"] != doc["final_tree"]:
        return "the last member's expected_tree is not final_tree"
    return None


def _read_regular(path: str, reason: str, *, dir_fd=None) -> bytes:
    """A single-link regular file's bytes, never through a symlink, or a refusal."""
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
    return b"".join(chunks)


def _train_manifest(guard, store: str, number: int) -> tuple:
    """The manifest at `path` and its resolved path, when it is an open train `store` may land from.

    `store` is the checked `--receipts`. The trains directory T is taken from
    the manifest's own resolved path, `<T>/<id>/train.json`, and the lock is
    `<T>/open.json`. dirname(T), the train scratch, must be the parent of
    its home store (the top-level `receipts`, which `_manifest_problem`
    requires), which must pass the store check, and member `number`'s
    recorded store must be `store` (`train_manifest_store_mismatch`).
    """
    path = guard.path
    data = _read_regular(path, "train_manifest_unreadable", dir_fd=guard.check(path))
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        refuse("train_manifest_unreadable: %s is not JSON" % path)
    problem = _manifest_problem(doc)
    if problem is not None:
        refuse("train_manifest_unreadable: %s: %s" % (path, problem))
    real = path
    trains = os.path.dirname(os.path.dirname(real))
    if (
        os.path.basename(real) != TRAIN_MANIFEST
        or os.path.basename(os.path.dirname(real)) != doc["id"]
        or os.path.basename(trains) != TRAIN_DIRECTORY
    ):
        refuse(
            "train_manifest_unreadable: %s is not train %s's manifest in a %s directory (<scratch>/%s/%s/%s)"
            % (path, doc["id"], TRAIN_DIRECTORY, TRAIN_DIRECTORY, doc["id"], TRAIN_MANIFEST)
        )
    scratch = os.path.dirname(trains)
    home = doc["receipts"]
    if os.path.dirname(home) != scratch:
        refuse(
            "train_manifest_unreadable: %s: its home store %s is not in the train scratch %s"
            % (path, home, scratch)
        )
    if check_gated_store(home) != home:
        refuse("train_manifest_unreadable: %s: its home store %s does not resolve to itself" % (path, home))
    member = next((item for item in doc["members"] if item["pr"] == number), None)
    if member is not None and member["receipts"] != store:
        refuse(
            "train_manifest_store_mismatch: #%d given=%s recorded=%s" % (number, store, member["receipts"])
        )
    lock = os.path.join(trains, TRAIN_LOCK)
    try:
        named = json.loads(_read_regular(lock, "train_not_open").decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        refuse("train_not_open: %s is not JSON" % lock)
    if not isinstance(named, dict) or named.get("id") != doc["id"]:
        refuse("train_not_open: %s (%s does not name it)" % (doc["id"], lock))
    return doc, real


def _train_open(doc: dict) -> None:
    if doc["state"] not in TRAIN_OPEN_STATES:
        refuse("train_halted: %s" % (doc.get("halt_reason") or "state=%s" % doc["state"]))


def _train_member(doc: dict, number: int) -> tuple:
    for index, member in enumerate(doc["members"]):
        if member["pr"] == number:
            return index, member
    refuse("train_manifest_member_missing: #%d is not a member of train %s" % (number, doc["id"]))


def _train_position(doc: dict, number: int, sha: str) -> tuple:
    """L1: the member, its head, and its place; returns (index, member, the tip it lands on)."""
    index, member = _train_member(doc, number)
    expected_head = member.get("update_head", member["head"])
    if sha != expected_head:
        refuse("train_manifest_head_mismatch: #%d given=%s expected=%s" % (number, sha, expected_head))
    if "landed" in member:
        refuse("train_member_order: #%d already landed as %s" % (number, member["landed"]))
    if "left" in member:
        refuse("train_member_order: #%d left the train: %s" % (number, member["left"]))
    tip = doc["main"]
    for earlier in doc["members"][:index]:
        if "landed" in earlier:
            tip = earlier["landed"]
        elif "left" not in earlier:
            refuse(
                "train_member_order: #%d lands after #%d, which has not landed"
                % (number, earlier["pr"])
            )
    return index, member, tip


def _write_manifest(guard, doc: dict) -> None:
    """Replace the manifest whole: a new 0600 single-link file renamed over it."""
    data = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    directory = guard.check(guard.path)
    temporary = ".%s.%s" % (TRAIN_MANIFEST, os.urandom(6).hex())
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=directory)
    try:
        try:
            done = 0
            while done < len(data):
                written = os.write(handle, data[done:])
                if written <= 0:
                    raise OSError("short write")
                done += written
            os.fsync(handle)
        finally:
            os.close(handle)
        guard.check(guard.path)
        os.replace(temporary, TRAIN_MANIFEST, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        try:
            os.unlink(temporary, dir_fd=directory)
        except OSError:
            pass
        raise


def _append_train_log(path: str, line: str) -> None:
    handle = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise OSError("not a regular file")
        fcntl.flock(handle, fcntl.LOCK_EX)
        data = (line + "\n").encode("utf-8")
        done = 0
        while done < len(data):
            written = os.write(handle, data[done:])
            if written <= 0:
                raise OSError("short write")
            done += written
    finally:
        os.close(handle)


def _train_main_tip(slug: str, base: str) -> str:
    """The base branch's tip, as GitHub names it now."""
    endpoint = "repos/%s/git/ref/heads/%s" % (slug, base)
    raw = _command("e", ["gh", "api", endpoint])
    try:
        target = json.loads(raw.decode("utf-8"))["object"]
        oid, kind = target["sha"], target["type"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        unrelated_refuse("e", "gh api %s did not return a ref object" % endpoint)
    if kind != "commit" or not isinstance(oid, str) or OID.fullmatch(oid) is None:
        unrelated_refuse("e", "gh api %s names %r %r" % (endpoint, kind, oid))
    return oid


def _graphql(owner: str, name: str, number: int, query: str) -> bytes:
    return _command("e", [
        "gh", "api", "graphql", "-f", "query=%s" % query, "-f", "owner=%s" % owner,
        "-f", "name=%s" % name, "-F", "number=%d" % number,
    ])


def _run_jobs(slug: str, run_id) -> list:
    jobs = []
    for page in _json_pages("e", "repos/%s/actions/runs/%s/jobs?per_page=100" % (slug, run_id)):
        if not isinstance(page, dict) or not isinstance(page.get("jobs"), list):
            unrelated_refuse("e", "workflow run %s jobs page is malformed" % run_id)
        jobs.extend(page["jobs"])
    for job in jobs:
        if not isinstance(job, dict):
            unrelated_refuse("e", "workflow run %s has a malformed job" % run_id)
    return jobs


def _main_tree_proof():
    """scripts/ci/main_tree_proof.py from beside this reader, loaded without bytecode."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ci", "main_tree_proof.py")
    spec = importlib.util.spec_from_file_location("review_receipts_main_tree_proof", path)
    if spec is None or spec.loader is None:
        unrelated_refuse("e", "main tree proof reader missing: %s" % path)
    module = importlib.util.module_from_spec(spec)
    previous_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit) as exc:
        unrelated_refuse("e", "main tree proof reader did not load: %s" % exc)
    finally:
        sys.dont_write_bytecode = previous_bytecode
    return module


def _observed_red(slug: str, sha: str):
    """(run id, job name, kind) of the first completed run on `sha` that failed, or None.

    A run in progress, queued or cancelled is not a failure; a completed run
    fails when one of its jobs, or the run itself, concluded in TRAIN_RED
    (kind `red`). A completed ci.yml push run that skipped a job fails with
    kind TRAIN_SKIP_UNPROVEN, naming the first skipped job, unless a valid
    main tree proof marker covers the skip (main_tree_proof.unproven_skips):
    a skip is never read as red. pull_request runs and other workflows' runs
    are read as before.
    """
    for page in _json_pages("e", "repos/%s/actions/runs?head_sha=%s&per_page=100" % (slug, sha)):
        if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
            unrelated_refuse("e", "workflow-runs page is malformed")
        for run in page["workflow_runs"]:
            if not isinstance(run, dict):
                unrelated_refuse("e", "workflow run is malformed")
            run_id = run.get("id")
            if not is_count(run_id) or run_id == 0:
                unrelated_refuse("e", "workflow run id is missing")
            if run.get("head_sha") != sha:
                unrelated_refuse("e", "workflow run %s names head %r" % (run_id, run.get("head_sha")))
            if run.get("status") != "completed" or run.get("conclusion") == "cancelled":
                continue
            jobs = _run_jobs(slug, run_id)
            for job in jobs:
                if job.get("conclusion") in TRAIN_RED:
                    return run_id, job.get("name", "<unnamed>"), "red"
            if run.get("conclusion") in TRAIN_RED:
                return run_id, "-", "red"
            if run.get("event") == "push":
                proof = _main_tree_proof()
                if run.get("path") == proof.CI_WORKFLOW_PATH:
                    unproven = proof.unproven_skips(jobs)
                    if unproven:
                        return run_id, unproven[0], TRAIN_SKIP_UNPROVEN
    return None


def _proof_clone(root: str) -> str:
    git_dir = os.path.join(root, "repository.git")
    template = os.path.join(root, "template")
    os.mkdir(template, 0o700)
    _train_reread(
        "train_proof_failed: ", _git, "e", "init", "--quiet", "--bare", "--template=%s" % template, git_dir
    )
    return git_dir


def _train_log(real: str) -> str:
    """`<train scratch>/trains.log`, from the manifest's resolved path `<scratch>/trains/<id>/train.json`."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(real))), TRAIN_LOG)


def _commit_message(git_dir: str, ref: str) -> str:
    """The message of the commit `ref`, from its raw object."""
    raw = _train_reread("train_proof_failed: ", _git, "e", "cat-file", "commit", ref, git_dir=git_dir)
    _, _, message = raw.partition(b"\n\n")
    return message.decode("utf-8", "replace")


@named_failures
def train_check(
    state_bytes: bytes, sha: str, store: str, number: int, manifest_path: str, owner: str, name: str,
    approved: str, single_family_docs: bool,
) -> str:
    """The train certificate for one member at merge time, L1-L7, or a refusal by name.

    stdin's state is the member's final state read. L1 the manifest names
    this member at this head in its turn; L2 main is where the previous
    landing left it; L3 no landed member's run has failed; L4 the head's tree
    is the predicted tree and an update head's parents are (reviewed head,
    tip); L5 the train pull request is open, ready, on the default branch, its
    head's tree is the final tree and its post-READY runs are green from every
    workflow the train's paths select; L6 the member's own post-READY runs
    on its reviewed head are green the same way, and no run on its update
    head has failed (L5 and L6 pass post_ready_runs_green no head branch,
    so neither supersedes a cancelled run, and `ready_window`, so both still
    count only runs created after READY: the owner decision of 2026-11-23
    that dropped that window from condition (e) left the train as it was);
    L7 GitHub reads it MERGEABLE. L1 also binds the store: the
    manifest must record `store` for this member, and a record without the
    `receipts` keys is unreadable (`train_manifest_unreadable`);
    L5 also reads the train head commit's trailers: this member's
    `Train-Stores:` token must be the digest of `store`
    (`train_manifest_store_unbound`) and the approval the manifest records
    for it (`train_manifest_approval_unbound`), and `Train-Home-Store:` the
    digest of the manifest's home store (`train_manifest_home_unbound`).

    `approved` and `single_family_docs` are merge-pr.sh's final receipt
    gate's own result, the values its intent-log write and merge call act
    on; this check never recomputes them. A member whose store is not the
    home store refuses when that gate approved it single-family docs
    (`train_member_single_family_cross_store`), since its intent line would
    land beside another seat's store; and `approved` must be the approval
    the train recorded (`train_member_approval_changed`), the one its
    `Train-Stores:` token binds.
    """
    state = pr_state(state_bytes)
    state_gate(state, sha)
    store = check_gated_store(store)
    # L1: the manifest, this member's store, its head and its turn.
    with train_locks().operation(manifest_path, refuse) as guard:
        return _train_check_locked(guard, state, sha, store, number, owner, name, approved, single_family_docs)


def _train_check_locked(guard, state, sha, store, number, owner, name, approved, single_family_docs):
    slug = "%s/%s" % (owner, name)
    doc, _ = _train_manifest(guard, store, number)
    if doc["repo"].casefold() != slug.casefold():
        refuse("train_manifest_unreadable: train %s is for %s, not %s" % (doc["id"], doc["repo"], slug))
    if doc["base"] != state["default"]:
        refuse(
            "train_manifest_unreadable: train %s lands on %s; the default branch is %s"
            % (doc["id"], doc["base"], state["default"])
        )
    if doc["train_pr"] == number:
        refuse("train_pr_never_merges: #%d is train %s's own pull request" % (number, doc["id"]))
    _train_open(doc)
    index, member, expected_tip = _train_position(doc, number, sha)
    if member["url"] != "https://github.com/%s/pull/%d" % (slug, number):
        refuse("train_manifest_unreadable: member #%d url %s" % (number, member["url"]))
    reviewed = member["head"]
    # L2: main moved only by this train's own landings.
    tip = _train_reread("train_main_unreadable: ", _train_main_tip, slug, doc["base"])
    if tip != expected_tip:
        refuse("train_main_moved: %s is at %s, expected %s" % (doc["base"], tip, expected_tip))
    # L3: no observed failure on a landed member's main run.
    for position, earlier in enumerate(doc["members"][:index], 1):
        if "landed" not in earlier:
            continue
        red = _train_reread("train_prefix_run_unreadable: ", _observed_red, slug, earlier["landed"])
        if red is not None and red[2] == TRAIN_SKIP_UNPROVEN:
            refuse("train_prefix_run_skip_unproven: member=%d run=%s job=%s" % (position, red[0], red[1]))
        if red is not None:
            refuse("train_prefix_run_red: member=%d run=%s job=%s" % (position, red[0], red[1]))

    repository = "https://github.com/%s.git" % slug
    with tempfile.TemporaryDirectory(prefix="merge-pr-train-") as proof_root:
        git_dir = _proof_clone(proof_root)

        def fetch(oid, label):
            return _train_reread("train_proof_failed: ", _fetch_exact, git_dir, repository, oid, label)

        def line(*args):
            return _train_reread("train_proof_failed: ", _git_line, "e", *args, git_dir=git_dir)

        # L4: the head's tree is the predicted tree; an update has GitHub's shape.
        head_ref = fetch(sha, "head")
        tree = line("rev-parse", "%s^{tree}" % head_ref)
        if tree != member["expected_tree"]:
            refuse(
                "train_member_tree_mismatch: #%d tree=%s expected=%s" % (number, tree, member["expected_tree"])
            )
        if sha != reviewed:
            parents = line("show", "--no-ext-diff", "--no-textconv", "-s", "--format=%P", head_ref).split()
            if parents != [reviewed, tip]:
                refuse(
                    "train_update_shape: #%d parents=%s expected=%s,%s"
                    % (number, ",".join(parents), reviewed, tip)
                )
        # L5: the train pull request and its head's tree.
        train_number = doc["train_pr"]
        train_raw = _train_reread(
            "train_pr_unreadable: ", _graphql, owner, name, train_number, PR_STATE_QUERY
        )
        train_state = _train_reread("train_pr_unreadable: #%d " % train_number, pr_state, train_raw)
        if train_state["state"] != "OPEN":
            refuse("train_pr_not_open: #%d state=%s" % (train_number, train_state["state"]))
        if train_state["isDraft"] is not False:
            refuse("train_pr_draft: #%d" % train_number)
        if train_state["baseRefName"] != train_state["default"] or train_state["default"] != doc["base"]:
            refuse(
                "train_pr_not_open: #%d is based on %s; the train lands on %s"
                % (train_number, train_state["baseRefName"], doc["base"])
            )
        train_head = train_state["headRefOid"]
        train_ref = fetch(train_head, "train")
        train_tree = line("rev-parse", "%s^{tree}" % train_ref)
        if train_tree != doc["final_tree"]:
            refuse(
                "train_head_tree_mismatch: #%d head=%s tree=%s expected=%s"
                % (train_number, train_head, train_tree, doc["final_tree"])
            )
        # The pushed train head binds this member to its store and its
        # approval, and the train to its home store.
        message = _commit_message(git_dir, train_ref)
        train_store_bound(doc, number, store, message)
        train_approval_bound(doc, number, message)
        train_home_bound(doc, message)
        recorded, _ = train_bound_approval(doc, number, message)
        # The final gate's own decision (merge-pr.sh's arguments): a
        # single-family docs approval stays in the home store, since
        # merge-pr.sh writes its intent line beside the store it is given; and
        # the approval the merge consumes is the one the train recorded.
        if single_family_docs and store != doc["receipts"]:
            refuse("train_member_single_family_cross_store: #%d" % number)
        if approved != recorded:
            refuse("train_member_approval_changed: #%d approved=%s, the train recorded %s"
                   % (number, approved, recorded))
        main_ref = fetch(doc["main"], "main")
        union = set(doc["union"]) | _train_reread(
            "train_proof_failed: ", _name_set, "e", git_dir, main_ref, train_ref
        )
        train_required = _required_jobs_at(git_dir, train_ref)
        train_expected = _train_reread(
            "train_ci_refused: ", _expected_workflows_e, git_dir, train_ref, sorted(union),
            train_state["baseRefName"],
        )
        # L6 reads: the member's reviewed head, its paths and its workflows.
        reviewed_ref = head_ref if sha == reviewed else fetch(reviewed, "reviewed")
        member_base = line("merge-base", reviewed_ref, main_ref)
        member_paths = set(member["files"]) | _train_reread(
            "train_proof_failed: ", _name_set, "e", git_dir, member_base, reviewed_ref
        )
        member_required = _required_jobs_at(git_dir, reviewed_ref)
        member_expected = _train_reread(
            "train_member_ci_refused: ", _expected_workflows_e, git_dir, reviewed_ref, sorted(member_paths),
            state["baseRefName"],
        )
    # L5: the train run is the certificate for the final tree. No head_branch
    # is passed, so L5 supersedes nothing: a cancelled train run refuses here
    # until it is re-run, even where train_pr.py's certify (bound to the
    # train's own branch) passed over it.
    _train_reread(
        "train_ci_refused: ", post_ready_runs_green, slug, train_number, train_head,
        train_required, train_expected, ready_window=True,
    )
    # L6: the member's own READY runs, then no failure on its update head.
    # No head_branch: the member's head branch is not read here (merge-pr.sh
    # holds it and does not pass it), so L6 supersedes nothing.
    _train_reread(
        "train_member_ci_refused: ", post_ready_runs_green, slug, number, reviewed,
        member_required, member_expected, ready_window=True,
    )
    if sha != reviewed:
        red = _train_reread("train_member_update_run_unreadable: ", _observed_red, slug, sha)
        if red is not None and red[2] == TRAIN_SKIP_UNPROVEN:
            refuse("train_member_update_run_skip_unproven: run=%s job=%s" % red[:2])
        if red is not None:
            refuse("train_member_update_run_red: run=%s job=%s" % red[:2])
    # L7: GitHub's own mergeability, read once.
    raw = _train_reread("train_member_mergeability_unreadable: ", _graphql, owner, name, number, PR_MERGEABLE_QUERY)
    try:
        mergeable = json.loads(raw.decode("utf-8"))["data"]["repository"]["pullRequest"]["mergeable"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        refuse("train_member_mergeability_unreadable: #%d" % number)
    if mergeable == "UNKNOWN":
        refuse("train_member_mergeability_unknown: #%d (GitHub is still computing it; run the same call again)" % number)
    if mergeable != "MERGEABLE":
        refuse("train_member_not_mergeable: #%d mergeable=%r" % (number, mergeable))
    return "ok train train_pr=%d member=%d/%d reviewed=%s head=%s tree=%s" % (
        train_number, index + 1, len(doc["members"]), reviewed, sha, member["expected_tree"]
    )


@named_failures
def train_landing(sha: str, store: str, number: int, manifest_path: str) -> None:
    """Just before the merge call: the member is still next, and the train is `landing`."""
    store = check_gated_store(store)
    with train_locks().operation(manifest_path, refuse) as guard:
        doc, _ = _train_manifest(guard, store, number)
        _train_open(doc)
        _train_position(doc, number, sha)
        if doc["state"] == "formed":
            doc["state"] = "landing"
            _write_manifest(guard, doc)


def _train_halt(guard, doc: dict, index: int, sha: str, reason: str, log_path: str) -> tuple:
    """Set `state: halted` and its `halt_reason`, then append one trains.log line (best-effort)."""
    member = doc["members"][index]
    doc["state"] = "halted"
    doc["halt_reason"] = reason
    try:
        _write_manifest(guard, doc)
    except OSError as exc:
        return TRAIN_HALTED, "%s; train_manifest_unwritable: %s: %s" % (reason, guard.path, exc)
    guard.check(guard.path)
    try:
        _append_train_log(
            log_path,
            "merge-pr: train #%d halted at member %d/%d %s head=%s reason=%s"
            % (doc["train_pr"], index + 1, len(doc["members"]), member["url"], sha, reason),
        )
    except OSError:
        pass
    return TRAIN_HALTED, reason


def _train_land(
    slug: str, doc: dict, guard, index: int, sha: str, expected_tip: str, log_path: str,
    read_prefix: str, fail,
) -> tuple:
    """L8 on one read of the base branch: (exit code, line).

    The tip is read once and fetched. That one commit's tree must be the
    member's predicted tree and its parents exactly `expected_tip`, the tip
    the member landed on; that same oid is the one recorded as `landed`, in
    trains.log and in the manifest. A failed read returns
    `fail("unreadable", <read_prefix><detail>)`, a mismatch `fail("tree" or
    "parents", <detail>)`; an unwritable log halts the train.
    """
    member = doc["members"][index]
    try:
        tip = _train_reread(read_prefix, _train_main_tip, slug, doc["base"])
        with tempfile.TemporaryDirectory(prefix="merge-pr-train-") as proof_root:
            git_dir = _proof_clone(proof_root)
            ref = _train_reread(
                read_prefix, _fetch_exact, git_dir, "https://github.com/%s.git" % slug, tip, "landed"
            )
            tree = _train_reread(read_prefix, _tree_oid, git_dir, ref, "e")
            parents = _train_reread(
                read_prefix, _git_line, "e", "show", "--no-ext-diff", "--no-textconv", "-s",
                "--format=%P", ref, git_dir=git_dir,
            ).split()
    except (Refusal, OSError, ValueError, UnicodeError) as exc:
        return fail("unreadable", str(exc))
    if tree != member["expected_tree"]:
        return fail("tree", "landed_tree=%s expected=%s" % (tree, member["expected_tree"]))
    if parents != [expected_tip]:
        return fail("parents", "landed_parents=%s expected=%s" % (",".join(parents), expected_tip))
    member["landed"] = tip
    guard.check(guard.path)
    try:
        _append_train_log(
            log_path,
            "merge-pr: train #%d member %d/%d %s head=%s landed=%s tree=%s"
            % (doc["train_pr"], index + 1, len(doc["members"]), member["url"], sha, tip, tree),
        )
    except OSError as exc:
        return _train_halt(
            guard, doc, index, sha, "train_log_unwritable: %s: %s" % (log_path, exc.strerror or exc), log_path
        )
    try:
        _write_manifest(guard, doc)
    except OSError as exc:
        return TRAIN_HALTED, "train_manifest_unwritable: %s: %s" % (guard.path, exc)
    return 0, "ok landed=%s tree=%s" % (tip, tree)


def train_landed(sha: str, store: str, number: int, manifest_path: str, owner: str, name: str) -> tuple:
    """L8, after the merge: (exit code, line). 0 records the landing; TRAIN_HALTED halts.

    The base branch's tip is read once and fetched (`_train_land`); its tree
    must be the member's predicted tree and its one parent the tip the member
    landed on (the manifest's main, or the previous member's landing). That
    same tip is recorded in the manifest and one line appended to trains.log.
    A mismatch, a failed read or an unwritable log sets `state: halted` with
    its `halt_reason`; the merge stands.
    """
    try:
        store = check_gated_store(store)
        with train_locks().operation(manifest_path, refuse) as guard:
            doc, real = _train_manifest(guard, store, number)
            index, _ = _train_member(doc, number)
            return _landed_locked(guard, "%s/%s" % (owner, name), doc, index, number, sha, _train_log(real))
    except (Refusal, OSError, ValueError, UnicodeError) as exc:
        return TRAIN_HALTED, "train_landed_unrecorded: %s" % exc


def _landed_locked(guard, slug, doc, index, number, sha, log_path):

    def fail(kind: str, detail: str) -> tuple:
        if kind == "tree":
            detail = "train_landed_tree_mismatch member=%d %s" % (index + 1, detail)
        elif kind == "parents":
            detail = "train_landed_parent_mismatch member=%d %s" % (index + 1, detail)
        elif kind == "position":
            detail = "train_landed_position member=%d %s" % (index + 1, detail)
        return _train_halt(guard, doc, index, sha, detail, log_path)

    try:
        _, _, expected_tip = _train_position(doc, number, sha)
    except Refusal as exc:
        return fail("position", str(exc))
    return _train_land(slug, doc, guard, index, sha, expected_tip, log_path, "train_landed_unreadable: ", fail)


# The ways a run ends after the merge call without GitHub's MERGED confirmation.
TRAIN_UNCONFIRMED_STAGES = (
    "train_merge_call_failed",
    "train_merge_unconfirmed",
    "train_merge_not_merged",
    "train_landed_interrupted",
)


def train_unconfirmed(
    sha: str, store: str, number: int, manifest_path: str, owner: str, name: str, stage: str, *, borrow=None
) -> tuple:
    """After the merge call, without MERGED confirmed: reconcile through L8, or halt.

    The landing is reconciled only when GitHub reads the pull request MERGED;
    then L8 (`_train_land`, the same function `train_landed` runs) reads the
    base branch's tip once, checks that it has the member's predicted tree
    and exactly one parent, the tip the member landed on, and records that
    same tip. Anything else, a failed read included, sets `state: halted`
    with a halt_reason naming `stage`, member and pull request, and appends
    one trains.log line; the merge, if there was one, stands. A member
    already landed, or a train already halted, is left as it is.
    """
    try:
        gated = check_gated_store(store)
        with train_locks().operation(manifest_path, refuse, borrow=borrow) as guard:
            doc, _ = _train_manifest(guard, gated, number)
            return _unconfirmed_locked(guard, doc, number, owner, name, sha, stage)
    except (Refusal, OSError, ValueError, UnicodeError) as exc:
        return TRAIN_HALTED, "train_landed_unrecorded: %s: %s" % (stage, exc)


def _unconfirmed_locked(guard, doc, number, owner, name, sha, stage):
    slug = "%s/%s" % (owner, name)
    index, member = _train_member(doc, number)
    if "landed" in member:
        return 0, "ok landed=%s tree=%s" % (member["landed"], member["expected_tree"])
    if doc["state"] not in TRAIN_OPEN_STATES:
        return TRAIN_HALTED, doc.get("halt_reason") or "state=%s" % doc["state"]
    log_path = _train_log(guard.path)

    def fail(kind: str, detail: str) -> tuple:
        reason = " ".join(("%s member=%d pr=#%d: %s" % (stage, index + 1, number, detail)).split())
        return _train_halt(guard, doc, index, sha, reason, log_path)

    try:
        _, _, expected_tip = _train_position(doc, number, sha)
        try:
            state = pr_state(_graphql(owner, name, number, PR_STATE_QUERY))
        except Refusal:
            refuse("pr_state_unreadable: gh api graphql failed or did not parse")
        if state["state"] != "MERGED":
            refuse("pr_not_merged: state=%s" % state["state"])
    except (Refusal, OSError, ValueError, UnicodeError) as exc:
        return fail("state", str(exc))
    return _train_land(slug, doc, guard, index, sha, expected_tip, log_path, "main_unreadable: ", fail)


# The reviewed-head log: merge-pr.sh's record, written before each merge call,
# of the head that call's final gate approved (module docstring,
# `reviewed-head-record` and `reviewed-head`). It is the store's own file.
REVIEWED_HEAD_LOG = "reviewed-heads.log"
REVIEWED_HEAD_PATHS = ("direct", "unrelated", "train")
REVIEWED_HEAD_RECORD = re.compile(
    rb"reviewed-head v1 attempt=([0-9a-f]{32}) repo=([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+) pr=([1-9][0-9]*)"
    rb" head=([0-9a-f]{40}) approved=([0-9a-f]{40}) path=(direct|unrelated|train)"
)
# The merge commit body's first line merge-pr.sh's `--body` sets.
REVIEWED_HEAD_TRAILER = re.compile(r"Merge-Attempt: ([0-9a-f]{32})")
REVIEWED_HEAD_TRAILER_KEY = "Merge-Attempt:"
# merge-pr.sh's PR URL grammar.
REVIEWED_HEAD_PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)")
REVIEWED_HEAD_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
    "{pullRequest(number:$number){state headRefOid mergeCommit{oid message}}}}"
)
# `reviewed-head`'s exit code when the merge commit names no attempt.
REVIEWED_HEAD_NONE = 3


def _reviewed_log(store: str) -> tuple:
    """The resolved store, after the gated store check, and the log's one path in it."""
    real = check_gated_store(store)
    return real, os.path.join(real, REVIEWED_HEAD_LOG)


def _refuse_unsafe_log(status) -> None:
    """Refuse a log another writer could reach: by lstat before the open, by fstat after it."""
    if stat.S_ISLNK(status.st_mode):
        refuse("reviewed_head_log_unsafe: symlink")
    if not stat.S_ISREG(status.st_mode):
        refuse("reviewed_head_log_unsafe: not a regular file")
    if status.st_nlink != 1:
        refuse("reviewed_head_log_unsafe: links=%d" % status.st_nlink)
    if status.st_uid != os.geteuid():
        refuse("reviewed_head_log_unsafe: owner")
    if status.st_mode & 0o022:
        refuse("reviewed_head_log_unsafe: mode")


def _log_status(log: str, absent: str, failed: str):
    """`os.lstat(log)`; a log that is not there refuses as `absent` (None when that is empty)."""
    try:
        return os.lstat(log)
    except OSError as exc:
        if exc.errno in ABSENT:
            if absent:
                refuse("%s: %s" % (absent, log))
            return None
        refuse("%s: lstat: %s" % (failed, exc.strerror or exc))


def record_reviewed_head(store: str, repo: str, pr: str, head: str, approved: str, path: str) -> str:
    """Append one reviewed-head record to the store's log, durably, and return its fresh attempt id."""
    parts = repo.split("/")
    if len(parts) != 2 or not all(REPOSITORY_PART.fullmatch(part) for part in parts):
        refuse("reviewed_head_record_invalid: repo")
    if not PR_NUMBER.fullmatch(pr):
        refuse("reviewed_head_record_invalid: pr")
    if not OID.fullmatch(head):
        refuse("reviewed_head_record_invalid: head")
    if not OID.fullmatch(approved):
        refuse("reviewed_head_record_invalid: approved")
    if path not in REVIEWED_HEAD_PATHS:
        refuse("reviewed_head_record_invalid: path")
    if path == "direct" and approved != head:
        refuse("reviewed_head_record_invalid: direct approved != head")
    real, log = _reviewed_log(store)
    status = _log_status(log, "", "reviewed_head_log_unwritable")
    if status is not None:
        _refuse_unsafe_log(status)
    attempt = secrets.token_hex(16)
    record = ("reviewed-head v1 attempt=%s repo=%s pr=%s head=%s approved=%s path=%s\n"
              % (attempt, repo, pr, head, approved, path)).encode("ascii")
    try:
        fd = os.open(log, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            refuse("reviewed_head_log_unsafe: symlink")
        refuse("reviewed_head_log_unwritable: open: %s" % (exc.strerror or exc))
    try:
        _refuse_unsafe_log(os.fstat(fd))
        # One writer at a time, from the tail check through both fsyncs. The
        # kernel drops the lock when its holder dies, and the next writer then
        # repairs the fragment it left.
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as exc:
            refuse("reviewed_head_log_unwritable: lock: %s" % (exc.strerror or exc))
        data = record
        try:
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":
                data = b"\n" + record
        except OSError as exc:
            refuse("reviewed_head_log_unwritable: read: %s" % (exc.strerror or exc))
        try:
            written = os.write(fd, data)
        except OSError as exc:
            refuse("reviewed_head_log_unwritable: write: %s" % (exc.strerror or exc))
        if written != len(data):
            refuse("reviewed_head_log_unwritable: short write")
        try:
            os.fsync(fd)
        except OSError as exc:
            refuse("reviewed_head_log_unwritable: fsync: %s" % (exc.strerror or exc))
        # The store directory too, after every append: a writer that created
        # the log and died before this fsync leaves an entry the next writer
        # makes durable before its own `ok`.
        try:
            directory = os.open(real, os.O_RDONLY | os.O_CLOEXEC)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError as exc:
            refuse("reviewed_head_log_unwritable: fsync: %s: %s" % (real, exc.strerror or exc))
    finally:
        os.close(fd)
    return attempt


def _reviewed_head_pull(owner: str, name: str, number: int) -> dict:
    """The pull request's state, headRefOid and mergeCommit, read from GitHub by this process."""
    argv = ["gh", "api", "graphql", "-f", "query=%s" % REVIEWED_HEAD_QUERY, "-f", "owner=%s" % owner,
            "-f", "name=%s" % name, "-F", "number=%d" % number]
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, check=False)
    except OSError as exc:
        refuse("reviewed_head_pr_unreadable: gh could not start: %s" % (exc.strerror or exc))
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip() or "no error text"
        refuse("reviewed_head_pr_unreadable: gh exited %d: %s" % (result.returncode, detail))
    try:
        doc = json.loads(result.stdout.decode("utf-8"))
        if doc.get("errors"):
            raise ValueError("errors")
        pull = doc["data"]["repository"]["pullRequest"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError, AttributeError):
        refuse("reviewed_head_pr_unreadable: gh api graphql did not return the pull request")
    if not isinstance(pull, dict):
        refuse("reviewed_head_pr_unreadable: gh api graphql did not return the pull request")
    return pull


def merge_attempt(message: str):
    """The attempt id the merge commit body's first line names, or None.

    The subject (everything before the first blank line) is the pull
    request's title and is never read, and nor is any body line after the
    first.
    """
    _, blank, body = message.partition("\n\n")
    if not blank:
        return None
    first = body.split("\n", 1)[0]
    match = REVIEWED_HEAD_TRAILER.fullmatch(first)
    if match is not None:
        return match.group(1)
    if first.startswith(REVIEWED_HEAD_TRAILER_KEY):
        refuse("reviewed_head_attempt_malformed: %r" % first[:120])
    return None


def _reviewed_head_entry(log: str, attempt: str) -> tuple:
    """The one record in the log that carries `attempt`, as (repo, pr, head, approved, path)."""
    _refuse_unsafe_log(_log_status(log, "reviewed_head_log_missing", "reviewed_head_log_unreadable"))
    try:
        fd = os.open(log, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            refuse("reviewed_head_log_unsafe: symlink")
        refuse("reviewed_head_log_unreadable: %s" % (exc.strerror or exc))
    try:
        _refuse_unsafe_log(os.fstat(fd))
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError as exc:
        refuse("reviewed_head_log_unreadable: %s" % (exc.strerror or exc))
    finally:
        os.close(fd)
    target = attempt.encode("ascii")
    lines = b"".join(chunks).split(b"\n")
    found = []
    # Only a line its LF ends is a record; the last piece is a torn tail or empty.
    for number, line in enumerate(lines):
        match = REVIEWED_HEAD_RECORD.fullmatch(line) if number < len(lines) - 1 else None
        if match is None:
            if target in line:
                refuse("reviewed_head_record_malformed: %s" % attempt)
            continue
        if match.group(1) == target:
            found.append(match)
    if not found:
        refuse("reviewed_head_record_missing: %s" % attempt)
    if len(found) > 1:
        refuse("reviewed_head_record_duplicate: %s" % attempt)
    return tuple(part.decode("ascii") for part in found[0].groups()[1:])


def read_reviewed_head(store: str, url: str) -> tuple:
    """(exit code, line): the reviewed head the final gate approved for a merged pull request."""
    match = REVIEWED_HEAD_PR_URL.fullmatch(url)
    if match is None:
        refuse("reviewed_head_pr_url_invalid: %s" % url)
    owner, name, number = match.groups()
    _, log = _reviewed_log(store)
    pull = _reviewed_head_pull(owner, name, int(number))
    state = pull.get("state")
    if state != "MERGED":
        refuse("reviewed_head_not_merged: state=%s" % state)
    head = pull.get("headRefOid")
    if not isinstance(head, str) or not OID.fullmatch(head):
        refuse("reviewed_head_pr_unreadable: headRefOid %r" % (head,))
    commit = pull.get("mergeCommit")
    if (
        not isinstance(commit, dict)
        or not isinstance(commit.get("oid"), str)
        or not OID.fullmatch(commit["oid"])
        or not isinstance(commit.get("message"), str)
    ):
        refuse("reviewed_head_merge_commit_missing")
    oid = commit["oid"]
    attempt = merge_attempt(commit["message"])
    if attempt is None:
        return REVIEWED_HEAD_NONE, "reviewed_head_none: %s has no Merge-Attempt line" % oid
    repo, pr, recorded_head, approved, path = _reviewed_head_entry(log, attempt)
    if repo != "%s/%s" % (owner, name):
        refuse("reviewed_head_record_mismatch: repo")
    if pr != number:
        refuse("reviewed_head_record_mismatch: pr")
    if recorded_head != head:
        refuse("reviewed_head_record_mismatch: head")
    return 0, "ok reviewed_head repo=%s/%s pr=%s head=%s approved=%s path=%s attempt=%s merge_commit=%s" % (
        owner, name, number, head, approved, path, attempt, oid)


def _reviewed_head_main(argv: list) -> int:
    """`reviewed-head-record` and `reviewed-head`; see USAGE."""
    record = (
        argv[0] == "reviewed-head-record"
        and len(argv) == 12
        and [argv[index] for index in (2, 4, 6, 8, 10)] == ["--repo", "--pr", "--head", "--approved", "--path"]
    )
    read = argv[0] == "reviewed-head" and len(argv) == 3
    if not (record or read):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        if record:
            print("ok attempt=%s" % record_reviewed_head(argv[1], argv[3], argv[5], argv[7], argv[9], argv[11]))
            return 0
        code, line = read_reviewed_head(argv[1], argv[2])
    except Refusal as refusal:
        print(refusal)
        return 2
    print(line)
    return code


USAGE = (
    "usage: review_receipts.py merge <sha> <receipt store> <pr number> --files PATH"
    " --owner OWNER --repo REPO\n"
    "       review_receipts.py recheck <sha> <receipt store> <pr number> --files PATH"
    " --state1 PATH --files-sha256 HEX --owner OWNER --repo REPO\n"
    "       review_receipts.py unrelated <sha> <receipt store> <pr number> --files PATH"
    " --owner OWNER --repo REPO [--approved-head SHA] [--without-ci | --train MANIFEST] [--render DIR]\n"
    "       review_receipts.py compare <owner> <repo>\n"
    "       review_receipts.py store <receipt store>\n"
    "       review_receipts.py ready <sha> <receipt store> <pr number> --repo OWNER/REPO [--render DIR]\n"
    "       review_receipts.py sol-refused-line <sha> <receipt store> <pr number> --repo OWNER/REPO\n"
    "       review_receipts.py identity\n"
    "       review_receipts.py train <sha> <receipt store> <pr number> --manifest PATH"
    " --owner OWNER --repo REPO --approved SHA [--single-family-docs]\n"
    "       review_receipts.py train-landing <sha> <receipt store> <pr number> --manifest PATH\n"
    "       review_receipts.py train-landed <sha> <receipt store> <pr number> --manifest PATH"
    " --owner OWNER --repo REPO\n"
    "       review_receipts.py train-unconfirmed <sha> <receipt store> <pr number> --manifest PATH"
    " --owner OWNER --repo REPO --stage STAGE\n"
    "       review_receipts.py reviewed-head-record <receipt store> --repo OWNER/REPO --pr N --head SHA"
    " --approved SHA --path direct|unrelated|train\n"
    "       review_receipts.py reviewed-head <receipt store> <PR URL>"
)


def main(argv: list) -> int:
    render_directory = None
    if len(argv) >= 3 and argv[-2] == "--render":
        render_directory = argv[-1]
        argv = argv[:-2]
    if len(argv) == 2 and argv[0] == "store":
        try:
            check_gated_store(argv[1])
        except Refusal as refusal:
            print(refusal)
            return 2
        print("ok")
        return 0
    if len(argv) == 6 and argv[0] == "ready" and argv[4] == "--repo":
        try:
            if not PR_NUMBER.fullmatch(argv[3]):
                refuse("ready_argument_invalid: <pr number> %r" % argv[3])
            selection = {}
            families, sol_refused = ready_check(argv[1], argv[2], int(argv[3]), argv[5], selection)
            if render_directory is not None:
                write_review_render(render_directory, selection["receipts"], selection["sol_line"])
        except Refusal as refusal:
            print(refusal)
            return 2
        print(
            "ok ready head=%s families=%s%s"
            % (argv[1], ",".join(families), " sol_refused" if sol_refused else "")
        )
        return 0
    if len(argv) == 6 and argv[0] == "sol-refused-line" and argv[4] == "--repo":
        try:
            if not PR_NUMBER.fullmatch(argv[3]):
                refuse("sol_refused_line_argument_invalid: <pr number> %r" % argv[3])
            line = sol_refused_line_check(argv[1], argv[2], int(argv[3]), argv[5])
        except Refusal as refusal:
            print(refusal)
            return 2
        print(line)
        return 0
    if len(argv) == 3 and argv[0] == "compare":
        try:
            endpoint = compare_endpoint(sys.stdin.buffer.read(), argv[1], argv[2])
        except Refusal as refusal:
            print(refusal)
            return 2
        print(endpoint)
        return 0
    if len(argv) == 1 and argv[0] == "identity":
        try:
            identity_check(sys.stdin.buffer.read())
        except Refusal as refusal:
            print(refusal)
            return 2
        print("ok")
        return 0
    if argv[:1] in (["train"], ["train-landing"], ["train-landed"], ["train-unconfirmed"]):
        return _train_main(argv)
    if argv[:1] in (["reviewed-head-record"], ["reviewed-head"]):
        return _reviewed_head_main(argv)
    merge = (
        len(argv) == 10
        and argv[0] == "merge"
        and argv[4] == "--files"
        and argv[6] == "--owner"
        and argv[8] == "--repo"
    )
    recheck = (
        len(argv) == 14
        and argv[0] == "recheck"
        and argv[4] == "--files"
        and argv[6] == "--state1"
        and argv[8] == "--files-sha256"
        and argv[10] == "--owner"
        and argv[12] == "--repo"
    )
    check_ci = True
    train_mode = False
    if len(argv) in (11, 13) and argv[0] == "unrelated" and argv[-1] == "--without-ci":
        argv = argv[:-1]
        check_ci = False
    elif len(argv) in (12, 14) and argv[0] == "unrelated" and argv[-2] == "--train" and argv[-1]:
        # Conditions (a)-(d) only: merge-pr.sh --train accepts this line only
        # with --train, and lands nothing until `train` proves the certificate.
        argv = argv[:-2]
        check_ci = False
        train_mode = True
    unrelated = (
        len(argv) in (10, 12)
        and argv[0] == "unrelated"
        and argv[4] == "--files"
        and argv[6] == "--owner"
        and argv[8] == "--repo"
        and (len(argv) == 10 or argv[10] == "--approved-head")
    )
    if not (merge or recheck or unrelated):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        if unrelated:
            if not PR_NUMBER.fullmatch(argv[3]):
                unrelated_refuse("a", "pull request number is invalid")
            required_head = argv[11] if len(argv) == 12 else None
            if required_head is not None and OID.fullmatch(required_head) is None:
                unrelated_refuse("a", "approved head is invalid")
            outcome = {}
            approved, base, base_oid, digest = unrelated_update_check(
                sys.stdin.buffer.read(), argv[1], argv[2], int(argv[3]), argv[5], argv[7], argv[9],
                required_head, check_ci, outcome=outcome,
                allow_draft=not check_ci and not train_mode,
            )
            if render_directory is not None:
                if approved != argv[1] or not outcome["carry_delta"]:
                    refuse("review_render_field_invalid: carry_selection")
                write_review_render(render_directory, outcome["review_receipts"])
            if check_ci:
                conditions = "a,b,c,d," + outcome["e"]
            else:
                conditions = "a,b,c,d,train" if train_mode else "a,b,c,d"
            suffix = " single_family_docs" if outcome["single_family_docs"] else ""
            if outcome["carry_delta"] is not None:
                suffix = " carry_delta=%s carried=%s" % outcome["carry_delta"]
            print(
                "ok unrelated approved=%s head=%s conditions=%s base=%s base_oid=%s files_sha256=%s%s"
                % (approved, argv[1], conditions, base, base_oid, digest, suffix)
            )
            return 0
        if merge:
            if (
                not PR_NUMBER.fullmatch(argv[3])
                or not REPOSITORY_PART.fullmatch(argv[7])
                or not REPOSITORY_PART.fullmatch(argv[9])
            ):
                print(USAGE, file=sys.stderr)
                return 2
            default, base_oid, digest, single_family = merge_check(
                sys.stdin.buffer.read(), argv[1], argv[2], int(argv[3]), argv[5],
                "%s/%s" % (argv[7], argv[9]),
            )
            suffix = " %s" % single_family if single_family else ""
            print("ok base=%s base_oid=%s files_sha256=%s%s" % (default, base_oid, digest, suffix))
            return 0
        if not PR_NUMBER.fullmatch(argv[3]):
            refuse("recheck_argument_invalid: <pr number>")
        if not SHA256.fullmatch(argv[9]):
            refuse("recheck_argument_invalid: --files-sha256")
        if not REPOSITORY_PART.fullmatch(argv[11]) or not REPOSITORY_PART.fullmatch(argv[13]):
            refuse("recheck_argument_invalid: --owner/--repo")
        single_family = recheck_check(
            sys.stdin.buffer.read(), argv[1], argv[2], int(argv[3]), argv[5], argv[7], argv[9],
            "%s/%s" % (argv[11], argv[13]),
        )
        if single_family:
            print("ok %s" % single_family)
            return 0
    except Refusal as refusal:
        print(refusal)
        return 2
    print("ok")
    return 0


def _train_main(argv: list) -> int:
    """`train`, `train-landing`, `train-landed` and `train-unconfirmed`; see USAGE."""
    command = argv[0]
    # `train` takes the final gate's approval, and its single-family flag last.
    single_family_docs = command == "train" and argv[12:] == ["--single-family-docs"]
    if single_family_docs:
        argv = argv[:12]
    lengths = {"train": 12, "train-landing": 6, "train-landed": 10, "train-unconfirmed": 12}
    shaped = (
        len(argv) == lengths[command]
        and argv[4] == "--manifest"
        and (command == "train-landing" or (argv[6] == "--owner" and argv[8] == "--repo"))
        and (command != "train" or (argv[10] == "--approved" and OID.fullmatch(argv[11]) is not None))
    )
    if (
        not shaped
        or OID.fullmatch(argv[1]) is None
        or not PR_NUMBER.fullmatch(argv[3])
        or not argv[5]
        or (command != "train-landing" and (
            not REPOSITORY_PART.fullmatch(argv[7]) or not REPOSITORY_PART.fullmatch(argv[9])
        ))
        or (command == "train-unconfirmed" and (
            argv[10] != "--stage" or argv[11] not in TRAIN_UNCONFIRMED_STAGES
        ))
    ):
        print(USAGE, file=sys.stderr)
        return 2
    sha, store, number, manifest = argv[1], argv[2], int(argv[3]), argv[5]
    if command == "train-unconfirmed":
        code, line = train_unconfirmed(sha, store, number, manifest, argv[7], argv[9], argv[11])
        print(line)
        return code
    if command == "train-landed":
        code, line = train_landed(sha, store, number, manifest, argv[7], argv[9])
        print(line)
        return code
    try:
        if command == "train":
            print(train_check(sys.stdin.buffer.read(), sha, store, number, manifest, argv[7], argv[9],
                              argv[11], single_family_docs))
            return 0
        train_landing(sha, store, number, manifest)
    except Refusal as refusal:
        print(refusal)
        return 2
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
