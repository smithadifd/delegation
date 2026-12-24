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
workflow, that part's list of test files and fixtures, and the list of those
with mode 100755. Four more shell files were added here and are in no export:
delegation-source.pin, scripts/release-source.py,
scripts/tests/test_release_source.py and .github/workflows/release-source.yml.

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

1. In the pull request, commit the edit, then rebuild the records from that
   commit and commit them too:

   ```sh
   python3 -B scripts/release-source.py refresh --previous TAG
   git add lanes.manifest delegation-source.pin
   ```

   `check-lanes-core.py` fails on an edit without this step and passes after it.
   Review and merge.
2. If the merge was a squash, S is no longer on main. Open a release pull request
   that runs `refresh` again at the merged main commit and commits only the two
   records. After a merge commit, S is still on main and this step is not needed.
3. Fetch `origin` with its tags, then check the exact main commit to be released:

   ```sh
   python3 -B scripts/release-source.py check --previous TAG COMMIT
   ```

   Only when it exits 0, tag that commit and push the tag. A published tag is not
   withdrawn. The `Release source` workflow repeats the check on the tag.
4. claude-toolkit moves its pin to the new tag and copies the files from it.

Between releases, the `sha` line on main may name a commit that a squash merge
dropped. Only a commit that passed `check` is certified.

Both commands refuse, naming each path:

- a package path that was added, removed or renamed, or whose mode changed;
- a change to `core-vendor.pin`, `review-gate-vendor.pin` or
  `job-host-vendor.pin`, or to a file that one of them names at TAG: those files
  change in their own repository first;
- a change to `.lanes-manifest`, `.loop-seats-manifest` or either list of
  executables;
- a changed package file that is neither a lanes or loop-seats member at TAG nor
  named by the new commit's `.lanes-owned-manifest`.

`check` also refuses any other added or changed file that the new commit's
`.lanes-owned-manifest` does not name.

The `adapters` and `jobs` files in the package, as the `parts` map in
`layers.json` names them, are still edited in claude-toolkit, and both reviews of
a release check its diff for them because neither command refuses them.
Every release change gets two independent reviews, by two different AI model
families, neither of which wrote the change.
