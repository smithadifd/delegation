# Reviewed patch for authority text

Some files are authority text: permission settings, rules files, guard code.
An unattended builder's edit to one is refused, and a per-file allow line for
each such file is a hand step. The reviewed patch replaces those per-file
allow lines with one fixed command.

Install the toolkit, then add this single Claude Code Bash permission allow
line. `<toolkit>` is the absolute path of the toolkit checkout, since an allow
rule matches the literal absolute path:

```
Bash(<toolkit>/scripts/apply-reviewed-patch.sh *)
```

## Builder

The brief names the authority files. The builder never edits them in the
worktree. A script in the hand-back directory reads the file, makes the change
in memory, and writes a unified diff with `a/` and `b/` paths relative to the
worktree root (the `git diff` shape) to `<HANDBACK-DIR>/<name>.patch`. The
hand-back names the patch path and its `shasum -a 256`. Everything else in
the row is committed as usual.

Once the row's commit is made and the worktree is clean, run the gate on the
finished patch as one bare command:

```
<toolkit>/scripts/check-patched-tree.sh <patch> <worktree> --scratch <HANDBACK-DIR>/gate
```

It builds the worktree's HEAD plus the patch in a scratch clone under
`--scratch` (the patch applied strictly, to the clone's index and worktree),
restores the gate's checkers from HEAD, and runs the text checks the patch's
paths select (`PATCH_GATE` in `scripts/review_receipts.py`: the layer check
always, and the core-standards names test, skill descriptions, agent
frontmatter and effort pins when the patch touches what they read). It
changes nothing in the worktree. On success it prints one line:

```
check-patched-tree: ok sha256=<digest> head=<head> checks=<name>,<name>,...
```

Paste that line into the hand-back beside the patch path and its sha256. The
builder return check treats every file directly in the hand-back directory
whose name ends in `.patch` as a reviewed patch, so keep no other `.patch`
file there. For a patch kept outside that directory, add a line
`REVIEWED-PATCH: <path>` to the hand-back (the path runs to the end of the
line; `~` is expanded and a relative path is read from the hand-back
directory). A `.patch` named anywhere else in the hand-back is not a reviewed
patch. The check refuses `return_check_patch_gate_missing` when a reviewed
patch is not a readable regular file or no `ok` line carries its sha256. A
refusal (`check-patched-tree: refused: <reason>` on stderr, exit 2) means the
patch is not ready: fix it and run the gate again before hand-back. A patch
that changes one of the gate's own checkers refuses
`patch_gate_touches_checker`; such a change is an ordinary commit on the pull
request, which CI runs, never a reviewed patch.

## Reviews

Run both lanes (one Claude, one GPT) with one `--scratch` as
`scripts/review run --lane <lane> --pr <PR URL> --patch <patch> --round N`.
Each reviews the pull request at its head plus a copy of the patch, and writes
`review-run.json` carrying `reviewed_patch_sha256`, the sha256 of the bytes it
reviewed, into `<scratch>/receipts`, whose index records each receipt's
sha256. Never copy receipts elsewhere.

Both reviews run with `LEDGER_DB` set to an absolute admitted ledger database
and the supported ledger-hooks plugin discoverable on `PATH`. The runner's
ledger write is best effort: it does not retry a skip or refusal logged in
`<scratch>/receipts/review-ledger.log`; apply then refuses absent authority.
The original bytes may be published later with the admitted writer:

```
python3 -I scripts/review_records.py write --db <abs> --doc <abs> --sha256 <hex>
```

Use the responsible admitted ledger workflow before rerunning apply; never
repair this by adding body lines or CLI tickets. No ask/create automation is
part of apply.

Before it reads the pull request, labels it, waits for CI or launches a lane,
the runner runs the same gate on the head plus the patch and refuses by name
(`review_run_patch_gate_failed: <check> (<summary>)`,
`review_run_patch_not_at_head`, `review_run_patch_gate_touches_checker`, and
the rest of the gate's refusals with the `review_run_` prefix). The gate's
scratch clone is the lane's mutation copy: it holds the head with the patch
applied in its index and worktree, so a round-one mutation and its
`git checkout -- <file>` restore land on the patched text. The receipt records
the checks that passed as `patch_gate`.

## Apply

Run as one bare command:

```
<toolkit>/scripts/apply-reviewed-patch.sh <patch> <worktree> --receipts <scratch>/receipts --pr <PR URL>
```

The indexed local store must bind both families to this repository, worktree
HEAD, exact patch sha256 and patch-path review tier. `--receipts` remains
required. Independently admitted records are mandatory even with no findings:
`LEDGER_DB` names the absolute database, `PATH` discovers the supported
ledger-hooks plugin, and shipped StoreCheck admits its root, database and
documents. There is no checkout-ledger fallback and no PR-body/metadata fetch.
The latest effective deciding documents per lane must match local original
receipt bytes one-for-one, including their reviewed file-union digest and
patch digest. Earlier same-head rounds remain validated history.

A store overlapping a lane-writable root the reader can name is refused:
hand-back directories, git trees/directories, `.omp`, registered or
settings-granted lane roots, temp roots and named sandbox write roots.
Pass the runner's `<scratch>/receipts`, never a copy or hand-built one.

Every still-open local block must be a located carried entry, with an integer
`raised_round` from 1 below its receipt round and an exact `open_bugs`
inventory. An own-round block is never lifted, including with a planted
earlier round or standing grant (`receipt_open_bug`). Eligible carries need
the port's STANDING exact-origin waiver proof. Hardens need document-derived
coverage by distinct children created with source
`<PR-item>:harden:<origin-finding-id>` and currently parented `child-of` to
the PR item. The PR item cannot cover itself; a granted block never excuses
an uncovered harden. Root identity, not locator alone, distinguishes findings.
Every local open block and harden must occur in port evidence. The port also
asks earlier same-head rounds, accepted only as a tail bound to the local
store: a carried block there needs a standing waiver grant at the head (else
`open_bug_unwaived`), a harden there a covered child (else `hardening_missing`).

For at least one tagged release after the cutover, body `Waiver:` lines and
all `--hardening VALUE` operands are ignored, not parsed as authority. Exactly
one static stderr `legacy_review_lines_ignored` warning follows successful
argument/store/URL validation, even without legacy input or on a later refusal:

```
apply-reviewed-patch: warning: legacy_review_lines_ignored: body Waiver: lines and --hardening values are ignored for this release; review records are authoritative
```

Order: argv, store, URL, warning, patch/clean worktree/origin/paths, indexed
receipt checks, local block eligibility, records admission/item/deciding
documents, open blocks, hardening, tracked paths, strict apply check, scratch
gate, fresh local/item/records recheck, final apply. Substantive refusals keep
their names. Valid but moved authority refuses `records_moved_before_apply`;
there is no retry or cached authority. The recheck narrows the window; it is
not a lock spanning filesystem mutation. Keep one caller per target worktree.

Port/loader refusals include `records_unavailable`, `ledger_db_relative`,
`ledger_plugin_missing`, admission/document/version/settlement errors,
`receipts_missing`, `receipt_not_approved`, `receipts_insufficient`,
`receipt_files_mismatch`, `guard_set_missing`, `ledger_version_unsupported`,
`open_bug_unwaived`, `grant_proof_invalid`, `grant_lookup_failed` and
`hardening_missing`. Adapter refusals are `records_token_unrecognized`,
`records_answer_invalid`, `apply_records_receipts_mismatch`,
`records_moved_before_apply` and `records_read_failed`.

Existing refusals remain: bad/unindexed/symlinked receipts or stores, wrong
patch/head/family/tier, dirty worktree, foreign `--pr` repository
(`pr_repo_mismatch`), missing/non-GitHub origin (`pr_repo_unknown`),
missing/foreign receipt repository (`receipt_repo_unknown`,
`receipt_repo_mismatch`), outside/untracked paths, guard-set renames, gate
failures and patches that do not apply at the stated lines with exact context
whitespace. Refusal exits 2, with empty stdout and one final single-line stderr
`apply-reviewed-patch: refused: <reason>[: <detail>]`, after the static warning
when applicable. Ignored values and private documents are never echoed.

Success exits 0 and prints exactly one newline-terminated stdout line:

```
apply-reviewed-patch: applied <patch> sha256=<64-lowercase-hex> to <canonical-worktree> at head=<40-lowercase-hex> hardening=<N>
```

`N` counts distinct authoritative covered harden roots, not CLI values or
repeated lane observations. The exact patch stays uncommitted, HEAD is
unchanged, and apply writes no ledger records, commits, pushes or merges.
A stop after the final apply leaves that uncommitted change; a rerun refuses
`worktree_dirty`.

## Commit and the next round

Commit the applied patch alone, as one commit on the reviewed head, and push.
The merge needs receipts on that new head, so run each lane's next round with
the reviewed head as `--base`, the same `--scratch` as the round before, and no
`--patch`:

```
scripts/review run --lane <lane> --pr <PR URL> --round N+1 --base <reviewed head> --scratch <scratch>
```

The runner allows it only when the new head's one parent is the reviewed head
and its tree is that head plus exactly the patch the previous round reviewed
(checked against the runner's own copy of the patch, by its sha256). Anything
more in the commit, a second commit, or a merge commit is refused by name;
review further changes in a later round, from the new head.

## When the applied head is red

The gate covers cheap text checks only; a code suite that the patch breaks
shows up in CI on the new head. A guard round waits for CI before any lane and
refuses `review_run_ci_red: <workflow>` when the head's run is red, so no
patch round can start from a red head. Recover by reverting:

1. `git revert` the applied commit alone, so the tree returns to the reviewed
   head, whose CI was green, and push.
2. Write one combined patch, the earlier patch plus its fix, against the
   revert head, and run the gate on it.
3. Review it from the revert head as a new `--patch` round with both lanes,
   then apply, commit and push it as above.
