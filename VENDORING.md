# Provenance and ownership

Extraction source commit: `5ba9baa0cf31e7aae0185a66bdfea9a537b8b703`.

That is the claude-toolkit commit the files were first exported from. It is kept
as history and is never the source of later bytes: package files are now edited
here first, as [Changing a package file](#changing-a-package-file) says.

At that commit, P is the package. It always holds the lanes part, the ledger
mirror restricted to `skills/_lib/ledger`, and three support files:
`skills/_lib/harness_root.py`,
`scripts/tests/fixtures/work_kind_parity/base-table.json` and
`skills/orchestrate/builder_return_check.py`. The lanes part includes
`scripts/lanes/tests/close_config.py` and the three JSON declarations in
`scripts/lanes/tests/fixtures/close-config/`. The source's validated
longest-prefix parts map says which files are the lanes part, not recursive
import guessing. A joint export's P also holds the loop and seats part, the
review runner, the files those need and every other file the core pin names.

R is the repository shell: README.md, VENDORING.md, SECURITY.md, CHANGELOG.md,
LICENSE, install.sh, conftest.py, .github/workflows/ci.yml,
scripts/ci/min-tests.sh, scripts/check-lanes-core.py, core-vendor.pin, this
repository's own checks (.github/workflows/commit-identity.yml,
.github/workflows/no-person.yml, scripts/ci/check-commit-identity.sh,
scripts/check-no-person.py, scripts/no-person-allowance.tsv and
scripts/no-person-baseline.tsv),
.lanes-owned-manifest, .lanes-manifest, which lists the lanes members (the
lanes part's files in P that the core pin does not own, and
.lanes-executables), and .lanes-executables, which lists the members with
mode 100755, each one sorted path per line. The exact export is P union R
plus lanes.manifest. In a joint export R also holds the loop and seats
workflow, that part's member list, and the list of the members with mode
100755. The export's member list named only test files and fixtures; the part's
code, skills and cards joined it here. Twelve more shell files were added here
and are in no export: the review runner's two lists, .review-runner-manifest and
.review-runner-executables, delegation-source.pin, package-changes.txt,
scripts/check-loop-prereqs.py, scripts/release-source.py,
scripts/tests/test_check_loop_prereqs.py,
scripts/tests/test_draft_round_required_jobs.py,
scripts/tests/test_install_loop.py,
scripts/tests/test_release_source.py, .github/workflows/release-source.yml and
templates/harness-root/standards/trust-grants.md.

`skills-upstream.pin` is a package file that was added here too. It names the
repository, tag and commit of the skills tree that `install.sh --loop` fetches
and `scripts/review` reads. When it moves, move
`scripts/tests/fixtures/review-adapter-pinned/PIN_SHA` with it; a test keeps the
two commits equal.

`core-vendor.pin` owns only the core set C within P, not the complete
upstream core repository. Core-owned bytes change upstream first, then arrive
through a verified pin update. `.lanes-owned-manifest` is sorted paths only:
it owns (P minus C) union R plus lanes.manifest, including the generated
manifests themselves. The two owners are disjoint and their union is the
complete exported file set. Runtime Git metadata and documented Python/test
caches are not payload.

`lanes.manifest` has `sha S` followed by sorted `blob path` lines. S is the
commit of this repository that P's bytes were recorded from, and
`delegation-source.pin` names this repository and the same S. The two record P's
source provenance only. `lanes.manifest` is not an ownership list, does not
hash R, and must not be used to claim that a modified installed tree is intact.

Verify offline from a git checkout. Verifying an installed folder, which has no
Git metadata, does not work yet:

```sh
python3 -B scripts/check-lanes-core.py
```

That holds at a release tag. Between releases a package file may differ from its
recorded blob, or be gone, and the command names each one as `package PATH`. To
check a commit whose two record files are the ones of REV, for example
`origin/main`, allow that and nothing else:

```sh
python3 -B scripts/check-lanes-core.py --records-since REV
```

When either record file differs between REV and HEAD, or REV cannot be read, the
option changes nothing.

Additionally verify the selected upstream core membership, tag, commit and
main ancestry against an existing core checkout:

```sh
python3 -B scripts/check-lanes-core.py --source "$CORE_SOURCE"
```

Exit 0 means verified, 1 means findings, and 2 means refused or unverifiable.
Do not interpret an unavailable source or missing prerequisite as success.

## Changing a package file

A package file is edited and reviewed here first, then released under a new tag,
and claude-toolkit takes it from that tag. `scripts/release-source.py` rebuilds
the records from committed objects and refuses a release whose records, recorded
commit and package bytes disagree. TAG below is the last release that passed
`check`. It cannot be v0.1.0, which has no review-gate or job-host pin.
The first previous release is v0.2.0.

The two record files, `lanes.manifest` and `delegation-source.pin`, are written by
the release pull request, and by a pull request that changes, adds or lists a
review-runner member. The members are the files that `.review-runner-manifest`
names, `review-gate-vendor.pin` included. The merge gate holds them to the records,
as [What the merge gate runs](#what-the-merge-gate-runs) says, so their records
cannot wait for the release. Two such pull requests conflict in the record files.
Any other pull request leaves both files alone, so two of those never conflict
there.

1. In an ordinary pull request, commit the edit, with a
   [declaration](#declaring-a-change-of-files) when it is more than new bytes in
   existing files. With a declaration, then rebuild the lists from that commit and
   commit them too:

   ```sh
   python3 -B scripts/release-source.py refresh --lists-only --previous TAG
   git add -A -- ':(glob).*-manifest' ':(glob).*-executables'
   ```

   `--lists-only` writes neither record file. The `ownership` job runs
   `check-lanes-core.py --records-since HEAD^1`, which lets the package differ from
   records that the pull request did not touch, and then
   `refresh --trial --previous TAG`, which writes nothing and names everything
   that would make `refresh` refuse, and each list that is not the rebuilt one as
   `list-stale NAME`.

   When the pull request changes, adds or lists a review-runner member, run
   `refresh` without `--lists-only` after committing the edit, with or without a
   declaration, also where [Moving the review-gate pin](#moving-the-review-gate-pin)
   says `--lists-only`. It writes the lists and both record files: commit them with
   the `git add` command of step 2. The `ownership` job then compares every package
   file with the records. So each time main is brought in, run `refresh` again and
   commit what it writes, even when nothing conflicted.

   Review and merge.
2. For a release, make a branch from current main and run `refresh` before any other
   commit, so that S is a commit of main. Commit what it writes:

   ```sh
   python3 -B scripts/release-source.py refresh --previous TAG
   git add -A -- lanes.manifest delegation-source.pin ':(glob).*-manifest' ':(glob).*-executables'
   ```

   The lists come out the same, and only the two records change. The `ownership`
   job compares every package file with them, because this pull request touches
   them. If main moves before it lands, make the branch again from the new main and
   run `refresh` again. Review and merge.
3. Fetch `origin` with its tags, then check the exact main commit to be released:

   ```sh
   python3 -B scripts/release-source.py check --previous TAG COMMIT
   ```

   Only when it exits 0, tag that commit and push the tag. A published tag is not
   withdrawn. The `Release source` workflow repeats the check on the tag.
4. claude-toolkit moves its pin to the new tag and copies the files from it.

Between releases, main carries the records of the last pull request that wrote
them, and its package files may differ from them, except the review-runner members:
those always match, and the merge gate refuses a commit where one does not. Only
`.review-runner-executables` has no record to match. `install.sh DEST` refuses from
a commit where any package file differs; `install.sh --loop` does not read the
records. Only a commit that passed `check` is certified.

Both commands refuse, naming each path:

- a package path that was added, removed or renamed, or whose mode changed, and
  any other new file, unless the declaration says so;
- a line of the declaration that is not carried out;
- a change to `core-vendor.pin`, `review-gate-vendor.pin` or
  `job-host-vendor.pin`, or to a file that one of them names at TAG: those files
  change in their own repository first, and no declaration frees them. Only
  [a review-gate pin that matches its repository](#moving-the-review-gate-pin)
  passes;
- a member, executables or ownership list that differs from the rebuilt one
  (`refresh` lets a list lack changes that are declared, because it writes them);
- a changed package file that is neither on a member list at TAG nor
  named by the new commit's `.lanes-owned-manifest`.

`check` also refuses any other added or changed file that the new commit's
`.lanes-owned-manifest` does not name.

The `adapters` and `jobs` files in the package, as the `parts` map in
`layers.json` names them, are still edited in claude-toolkit, except the ones a
pin names, which change in their own repository. The guard pattern files and their
examples are the exception: `guard-paths.json`, `guard-path-examples.json` and the
two folders beside them change here first, whatever part owns them. Both reviews of
a release check its diff for the others because neither command refuses new bytes in
them. Adding or removing one takes a declaration, like any other package file.
Every release change gets two independent reviews, by two different AI model
families, neither of which wrote the change.

### Moving the review-gate pin

`review-gate-vendor.pin` and the files under `skills/_lib/review_gate/` move
together, to a release tag of the review-gate repository. NEW below is that tag.
The other two pins cannot move yet.

1. Clone the review-gate repository into a new empty folder. First make sure that
   `env` shows no variable whose name starts with `GIT_`, so that nothing but this
   command decides where the clone comes from:

   ```sh
   GATE_SOURCE=$(mktemp -d)
   GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 git clone --template= https://github.com/smithadifd/review-gate.git "$GATE_SOURCE"
   ```

2. Replace the whole folder with that tag's, and rewrite the pin's `tag` line, its
   `sha` line and its list of files:

   ```sh
   git rm -rq skills/_lib/review_gate
   git -C "$GATE_SOURCE" archive --prefix=skills/_lib/ NEW review_gate | tar -xf -
   git -C "$GATE_SOURCE" rev-parse 'NEW^{commit}'
   git -C "$GATE_SOURCE" ls-tree -r --format='%(objectname) %(path)' NEW:review_gate
   ```

   The third command prints the commit for the `sha` line and the fourth the list.
   Give none of these files a line in `package-changes.txt`: the pin declares them.
   Commit the pin and the files.
3. Go on with the steps of [Changing a package file](#changing-a-package-file),
   with `--gate-source "$GATE_SOURCE"` added to each `refresh`. When the new tag adds
   or removes a file, run `refresh --lists-only` although no declaration names it.
   A new file enters the ownership list and, at the release, `lanes.manifest`, and
   no member list.
4. For the `check` before the tag, make another new clone with the first step's
   commands, into another new empty folder, and pass that one:

   ```sh
   python3 -B scripts/release-source.py check --previous TAG --gate-source "$GATE_SOURCE" COMMIT
   ```

   Never pass a working checkout. The script fetches nothing and cannot tell
   where a checkout's objects came from, so only a new clone of that address ties
   the release to the published repository. The `Release source` workflow makes
   its own clone.

Both commands compare the pin, the committed files and the clone in every path,
blob and mode. They refuse a tag that is not the pinned commit, a commit that is
not on the clone's `origin/main` or does not descend from the one pinned before,
and a `__version__` that differs from the tag, so also a pre-release tag. Without
`--gate-source` a changed pin is refused. While the pin is unchanged,
`--gate-source` is not read.

### Declaring a change of files

`package-changes.txt` says how the files differ from TAG's. Its lines end in LF.
The first is `previous TAG`; the rest are sorted and unique, each one of:

| Line | Meaning |
|---|---|
| `add PATH PART` | a new package file; PART must be what the `parts` map in `layers.json` gives it |
| `remove PATH` | a package file that is gone |
| `rename OLD NEW` | a package file that moved; it keeps its mode, and its bytes may change |
| `mode PATH 100644 100755` | a package file that became executable; the modes the other way round for the reverse |
| `member PATH` | a file already in the package that joins the member list of its part |
| `shell PATH` | a new file that is not in the package |

For example, a new loop file in a release after v0.2.0:

```text
previous v0.2.0
add scripts/example.py loop
shell package-changes.txt
```

- A path is on one line only, but `mode` may also name the NEW path of a
  `rename`. The same bytes under `remove` and `add` are refused: use `rename`.
- Every file that is new since TAG needs a line. That includes the declaration
  itself, a new list and `delegation-source.pin` in the first release that has
  them. A file outside the package may be changed or removed without a line.
- The part is that of the longest key in `parts` that is the path or a folder
  above it. When no key gives the right part, edit `layers.json` in the same
  commit.
- A declaration that names another tag declares nothing. Replace its whole text
  for the next release.
- If you declare a new file, run `refresh --lists-only`, commit, and later drop
  both the file and its line, `refresh` refuses and cannot recover by itself.
  Restore the member lists, the executables lists and `.lanes-owned-manifest` from
  TAG by hand and commit them, then run `refresh --lists-only` again.

| Part | Member list | Its list of executables |
|---|---|---|
| `lanes` | `.lanes-manifest` | `.lanes-executables` |
| `loop`, `seats` | `.loop-seats-manifest` | `.loop-seats-executables` |
| `review-runner` | `.review-runner-manifest` | `.review-runner-executables` |

A file of any other part is on no member list. It is in `lanes.manifest`, and on
the ownership list if it is new or that list named it at TAG. A
renamed file goes on the list of its new path's part, and both commands print a
move between lists. The second and third pair of lists may be absent; this
repository has all three. A pair exists only while it has a member and an
executable, both files or neither, and no file is on two member lists. The
`review-runner` member list names `review-gate-vendor.pin` and both checks of
the copies, `scripts/check-review-gate-vendor.py` and `scripts/check-ledger-vendor.py`;
only the copy of review-gate under `skills/_lib/review_gate/`, which that pin
names file by file, is on neither of its lists. When a list changes a row that
`scripts/no-person-baseline.tsv` records, update that file by hand.

## What the merge gate runs

`scripts/merge_pr_gate.py` checks the review runner's bytes and modes before it
imports any of them: against `review-runner-vendor.pin` in a repository that
vendors the runner, and against this repository's own records here. A merge
requires a Git checkout, and a plugin install or any other copy without its
`.git` refuses.

While the gate runs, every other file under the repository root that Python
loads is a runner member, executed from the bytes the gate admitted, or one of
nine files trusted by name and read from disk: `scripts/merge_pr_context.py`,
`scripts/merge_pr_records.py`, `scripts/merge_pr_runs.py`,
`scripts/merge_pr_decisions.py`, `scripts/merge_pr_stage8.py`,
`scripts/merge_pr_unrelated.py`, `scripts/review_receipts.py`,
`scripts/ci/check-suite-inventory.py` and `scripts/ci/suite_exemptions.py`. Any
other file refuses by name, so an import from a virtual environment inside the
checkout refuses as unlisted: there is no exception for one, and it belongs
outside the checkout. The copy of review-gate is held to its pin by its own
loader. A listed file that reads bytes and executes them itself, outside
Python's import system, is outside this guard.
