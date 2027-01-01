# Changelog

Each version below is a tag of this repository, dated by the tagged commit.
There is no `v0.5.0` or `v0.5.1` tag.

## v0.9.0 - 2026-12-31

- `install.sh --seats` installs, uses and removes the seats from a release
  checkout.
- A seat is warned early when its context fills fast.
- The seats build their cmux calls in named calls files.
- The release records are written once, in the release pull request.
- The README says how to dry-run the review runner from a checkout.
- Fixed: the director and ROLL cards name home-relative toolkit paths, and
  record-only documents get both review families.
- Tests: the loop adapter fixtures no longer depend on the ledger source
  version.

## v0.8.0 - 2026-12-30

- Fixed: the review runner is checked before it is loaded.

## v0.7.0 - 2026-12-29

- Added the review runner's remaining files and its member lists.

## v0.6.0 - 2026-12-28

- The build launcher accepts one exact blocked push address.
- Fixed: the close takes its report folder from the printed settings.
- The builder dispatch forms have a file of their own.
- Tests: the seats cases moved into their own files.

## v0.5.3 - 2026-12-28

- The documented clean-home setup is enough for landing and close.
- Fixed: a merge train's marker is held through publication and rollback.

## v0.5.2 - 2026-12-27

- `install.sh --loop` installs and removes the loop from a checkout of a tagged
  release.
- Dispatch can start a sandboxed Claude builder lane.
- A fresh close can go through an optional launcher.
- A release can move the review-gate pin when it matches that repository.
- ledger-hooks 0.8.1 is accepted with review-gate v0.9.2.
- A refusal is final, and opening a seat leaves live checkouts alone.
- Fixed: each launch attempt keeps its own event stream.

## v0.4.0 - 2026-12-26

- Added a check of the loop's prerequisites, and root files for a new setup.
- The close escalation reviewer ships with the loop.
- Each part's guard patterns are in its own file.
- Fixed: the name of the lane-folders list comes from its reader, and the
  mirror-gap scan reads less.

## v0.3.0 - 2026-12-25

- Added `scripts/release-source.py`, which rebuilds the release records from a
  commit and checks them before a tag. The `Release source` workflow repeats
  the check on each `v*` tag.
- A release can add, remove, rename and re-mode package files, declared in
  `package-changes.txt`.
- The loop and seats code is on that part's member list.
- While a pull request is a draft, the hosted tests run on Ubuntu alone.
- Fixed: parallel dispatches can share a clone, and the main pin is asked for
  after a main merge.
- Fixed: a permission error when stopping a helper's process group is passed
  over.
- Tests: the design-lint scratch trees copy the whole guard folder.

## v0.2.0 - 2026-12-24

- Added the review and merge loop and the seat launcher beside the lanes, with
  their tests on hosted Linux and macOS runners.

## v0.1.0 - 2026-12-17

- First import of the lanes part, the ledger copy it needs and the repository
  files around them.
- Added the commit identity and no-person checks.
- Replaced the package test runner with the `ci.yml` workflow and
  `scripts/ci/min-tests.sh`.
- The hosted macOS job installs GNU coreutils.

## Initial extraction

- Extracted the package that `lanes.manifest` lists from source commit
  `5ba9baa0cf31e7aae0185a66bdfea9a537b8b703`.
- Added core ownership, checked by `scripts/check-lanes-core.py`; an
  offline folder installer, `install.sh`, that does not pass its own check of
  the installed folder yet; and a hosted Linux and macOS test workflow,
  `.github/workflows/ci.yml`, whose jobs run only while the repository is
  public.

This records the extraction, not a release tag or a claim that the hosted
workflow has run or passed.
