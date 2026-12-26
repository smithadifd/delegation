# Lanes

A lane is one coding-agent job: one task given to one agent engine and one
model, run in a sandbox that limits what it may write, and leaving a result
record. `scripts/lane-launch.sh` launches one lane on the agent engine named in
the engine declaration, and `scripts/claude-lane.sh` launches one Claude Code
lane. review-gate, described below, uses "lane" for something else: a
reviewer's name on a review record.

This repository ships these parts:

- **Lanes**: the lane launchers and their helpers, listed in
  `.lanes-manifest`, with their offline tests.
- **Copies of harness-core files**, the item ledger among them, pinned by
  `core-vendor.pin`.
- **The loop and seats**: the skills that run the delegation loop and open
  its seats, each a `SKILL.md` with its supporting files and tests:
  `skills/chart-wave`, `skills/launch-seat`, `skills/orchestrate`,
  `skills/seat-retro`, `skills/session-handoff` and `skills/work`. With them
  come the scripts they call under `scripts/` (among them
  `scripts/launch-seat.sh`, the `scripts/roll-*.sh` dispatch and landing
  steps, and the merge entry `scripts/merge-pr.sh`) and the ask and notify
  helpers in `launchd-kit/`. `.loop-seats-manifest` lists this part's
  files: the skills, scripts and helpers with their tests and fixtures, and
  two guard data files, `guard-paths.d/.keep` and `guard-paths.d/seats.json`,
  because the release tool lists every new loop or seats file. The part's
  other guard data was in the package before that rule and is on no member
  list: `guard-paths.json`, `guard-path-examples.json`, and `seats.json` and
  `.keep` in `guard-path-examples.d/`. The part's files that the core pin
  names are on no member list either. `adapters.json` and `jobs.json` in
  `guard-paths.d/` belong to parts that have no member list.
  `.lanes-owned-manifest` lists every file this repository owns.
- **The review runner, as it stands**: `scripts/review`, which runs one
  named review lane and records which model ran it, with the review policy and
  records modules beside it in `scripts/`. The receipt modules it uses, such as
  `scripts/review_receipts.py`, belong to the loop. It ships whole, not yet
  split into a part of its own. The merge entry and the review records load a
  copy of review-gate, `skills/_lib/review_gate`, through
  `skills/_lib/review_gate_loader.py`; `review-gate-vendor.pin` pins that
  copy.
- **Support files**: checks of the pinned copies in `scripts/`, CI helpers in
  `scripts/ci/`, a telemetry adapter in `scripts/adapters/`, and helpers for
  unattended runs in `scripts/unattended/`.

The loop and seats skills are marked `kind: personal`: they were written for
the development setup they come from and name its paths and tools, so read
them as a worked example rather than a product. The prerequisites below are
those of the lanes tests; `.github/workflows/loop-seats.yml` also installs
`pytest-timeout`, `jq` and GNU coreutils for the loop and seats suites. The
test commands below that name a whole folder run the loop and seats suites in
that folder too, and the installer copies the whole tree.
[Hosted workflows](#hosted-workflows) says where the loop and seats suites
run.

## Where this fits

Three other repositories come up around lanes. Lanes needs no checkout of
any of them; the three are described here so that their names in the code
make sense.

- **claude-toolkit** is the private development source these files come
  from. This repository was first exported from it, at the commit
  [VENDORING.md](VENDORING.md) keeps as history. A package file is now edited
  and reviewed here first, released here under a new tag, and then copied into
  claude-toolkit at that tag; VENDORING.md has the steps and names the files
  that change in another repository instead. The `adapters` and `jobs` files
  in the package, as the `parts` map in `layers.json` names them, are still
  edited in claude-toolkit, except the ones a pin names. The guard pattern
  files and their examples are the exception: `guard-paths.json`,
  `guard-path-examples.json` and the two folders beside them change here
  first, whatever part owns them. Both reviews of a
  release check its diff for the others because no command here refuses new
  bytes in them. Adding, removing or
  renaming a package file, or changing its mode, takes a line in
  `package-changes.txt`, which VENDORING.md describes; the commands there then
  rebuild the lists. Every release change gets two
  independent reviews, by two different AI model families, neither of which
  wrote the change. claude-toolkit is not published,
  and no step in this README needs a checkout of it.
- **[harness-core](https://github.com/smithadifd/harness-core)** is the
  public default tier of the harness. Here the harness is the working setup
  around Claude Code sessions and the agents they start: rules, guard hooks
  and scripts such as the ones in this repository. harness-core is a Claude
  Code plugin marketplace
  (setup, a rules default and the `rails` guard hooks) plus shared files
  that other repositories copy, byte for byte, at a pinned tag. Those shared
  files include small Python modules that find the harness and read its
  configuration, and a copy of the item ledger. Lanes is one such consumer:
  `core-vendor.pin` names the harness-core tag and commit and records one
  blob id for each copied file, among them `skills/_lib/harness_root.py`
  and the files under `skills/_lib/ledger/`. Those files change in
  harness-core first and reach lanes through a pin update; do not edit
  them here. Lanes also reads its configuration, such as the engine
  declaration and pool defaults, from the `harness-core` folder under
  `${XDG_CONFIG_HOME:-$HOME/.config}`. For this release, a file missing
  there is also looked for in the older `claude-toolkit` folder beside it;
  a file in `harness-core` always wins.
  The offline tests below do not need harness-core installed.
- **[review-gate](https://github.com/smithadifd/review-gate)** is a public,
  head-pinned merge library with companion commands for GitHub pull
  requests: it merges only at the exact head it is given, and only when
  every one of its stages passes on review records and live GitHub reads.
  Nothing in the lanes part imports or runs review-gate, and review-gate's
  own install does not need lanes. The loop does use it: the merge entry,
  and the review runner through its records writer
  `scripts/review_records.py`, load the pinned copy of review-gate this
  repository carries.

## Usage readings

The reading shows how much of the Claude plan's usage limits has been used,
so a lane's model pick can be read against the room left in its pool; it
never blocks or changes a pick.

This repository ships no live usage reader. The plan meter reads no stored
login and opens no network connection itself. It loads one optional reader
file, `scripts/anthropic_usage_live.py`, only when that file is present, and
this repository does not include it; its `--token-command` and `--timeout`
options are handed to that reader and do nothing without it. `scripts/review
order` looks for the same file and, without it, reports the meter as
unreadable. The entry for the plan meter in
`skills/session-handoff/references/93-files.md` says that the meter reads
Claude Code's stored login and calls the plan's usage address. Those two steps
belong to the live reader file, so the meter in this repository does neither.

Other parts do use credentials, among them:

- `scripts/claude-lane.sh` and `scripts/review` start `claude`, and
  `scripts/review` can also start `codex`. Each of those tools signs in with
  its own login.
- `scripts/unattended/sandbox-envelope.sh` defines a function that copies
  Codex's stored login file, `$HOME/.codex/auth.json`, into a private folder
  for a sandboxed run. No script in this repository calls that function.
- `launchd-kit/notify-owner.sh` can take its webhook as a 1Password `op://`
  reference. It hands the reference to a separate notifier script,
  which this repository does not include, to be resolved.

The plan meter
(`scripts/lanes/anthropic_usage.py`), the meter board
(`scripts/lanes/meter_board.py`) and the lane pick line
(`scripts/lane_pick.py`) read a usage JSON file you supply with
`--usage-file FILE`, holding the JSON object the plan's usage call returns.
A supplied file is stamped with its own modification time, so an old file
never reads as a fresh sample.

All three also need `close-paths-meter.json` in the `harness-core`
configuration folder named above, with or without a usage file.
`scripts/lanes/close_paths_meter_contract.py` checks its format, and
`scripts/lanes/tests/fixtures/close-config/close-paths-meter.json` is a
complete example. The plan meter reads no other configuration file. To run it
from a checkout without a usage file:

```sh
python3 scripts/lanes/anthropic_usage.py
```

With no `close-paths-meter.json` it exits 1 and prints this, naming the file
it looked for:

```text
UNAVAILABLE (last cached reading: unknown) — close_paths_meter_declaration_invalid: invalid close-paths-meter declaration (missing): <configuration folder>/harness-core/close-paths-meter.json
```

With that file in place and no earlier cached reading, it exits 1 and prints:

```text
UNAVAILABLE (last cached reading: unknown) — anthropic_usage_no_live_reader: no usage file was supplied and this install has no live reader
```

With that file in place and `--usage-file FILE`, it prints the reading and
exits 0. A reading it cannot get is `UNAVAILABLE` with a named reason; it is
never shown as zero.

The meter board and the lane pick line need more:

- Without `close-paths-meter.json` both stop with a Python traceback that ends
  in the same `missing` message, and exit 1. A lane launch carries on:
  `scripts/lane-launch.sh` then prints a pick line saying that the pick helper
  did not run.
- The meter board exits 2 when it finds no harness root and no
  `--pool-config FILE` is given. `HARNESS_ROOT`, or `harness_root.root` in
  `$HOME/.claude/skill-config/session-handoff.json`, names a root. The board
  also reads `pool-config.json` and `pool-manual.json` in that root, when they
  are there and no option names another file.
- The pick line reads `pool-config.json` in the `harness-core` folder, or the
  file `--pool-config` names.
- Both read `pool-defaults.json` in the `harness-core` folder, when it is
  there. With no pool configuration they report it, or the pool reading, as
  `UNAVAILABLE`. A pool configuration loads only with the engine declaration,
  `second-family-engine.json`, described under Prerequisites.

## Prerequisites

Clone onto a normal persistent filesystem, outside the operating system's
temporary folders: the confinement tests deliberately reject a checkout under
a temporary folder. Run as a non-root user.

Offline tests require Python 3.13, Git, bash, sh, zsh, dash, pytest and
PyYAML. The hosted workflow, `.github/workflows/ci.yml`, pins Python 3.13 on
both of its runners, Ubuntu 24.04 and macOS 15, because
`scripts/lane_process.py` calls `os.waitid`, which Python 3.12 on macOS lacks;
the workflow runs no other version. The confinement suite also requires a real `codex sandbox` that works
on this OS; it makes no model or credential call. `codex` is the
OpenAI Codex command-line tool; install it with npm
(`npm install --global @openai/codex`, which needs Node.js).

Create a virtual environment outside the checkout, then activate it:

```sh
python3.13 -m venv ../lanes-venv
. ../lanes-venv/bin/activate
python3 -m pip install pytest==9.1.1 pyyaml
```

Running a real lane needs files the offline tests do not. Both go in the
`harness-core` configuration folder named above. `scripts/claude-lane.sh`
refuses every launch, `--dry-run` included, until `lane-protected-paths.json`
is there; the top of `scripts/claude_lane.py` describes its format.
`scripts/lane-launch.sh` refuses every launch, `--dry-run` included, until
`second-family-engine.json` declares an installed engine adapter that
verifies; `scripts/lane_engine.py` reads it. That adapter may also need its
provider's credentials. Those live integrations are separate from the offline
tests. No personal settings, credential store, database or model service is
required by the offline tests.

To see which prerequisites of the loop an account has, run
`python3 -B scripts/check-loop-prereqs.py --github-account NAME --target-repo OWNER/NAME`
from a checkout. Python's temporary-directory check creates and removes a
short-lived probe file, leaving no file behind. The command prints one line
per check, which begins
`PASS`, `GAP`, `NOTE` or `NOT CHECKED`. It exits 0 with no `GAP`, 1 with any, and
2 on bad arguments. It does not check the launcher config files described above,
and its one `NOT CHECKED` line says so; the engine declaration is the exception:
the script that the second-family line runs reads it.

A `PASS` says no more than its line does:

- The GitHub line says that the account can write to the target repository. The
  token's own scope is not checked.
- The hook line says that `skills/orchestrate/managed_hook_prereq.py` exited 0
  for a Claude driver in this checkout. Whether the hook fires, another
  project's settings and unattended runs are not checked.
- The second-family line says that `scripts/lane_engine.py check` exited 0 and
  printed one `lane_engine=ok` line. No engine is started: its version, its
  login, the further checks that a launch makes and whether a review works are
  not checked.
- The harness root line runs `skills/session-handoff/harness_paths.py`, which
  refuses without a root (`HARNESS_ROOT`, or `harness_root.root` in
  `$HOME/.claude/skill-config/session-handoff.json`), both trust standards and
  `close-paths-meter.json` in the `harness-core` configuration folder. The line
  is a `GAP` when a file or folder that script resolves is not there, except for
  five optional files: the wave file (`sot_path`), the calibration file
  (`calibration_sot`), the needs-you file (`needs_you_path`), the autonomy
  decision record (`autonomy_adr`) and the model-routing file
  (`model_routing_standard`). Without one of those the line is a `NOTE`
  that names it. A close that counts as headless stops at its push when the
  autonomy decision record is absent; this check is for an attended run, so it
  treats the record as optional. Seats are told to read the model-routing file,
  and without it `scripts/seat-open.sh` reports that step as failed and exits 1.
  A key set to `null` in that same `session-handoff.json` leaves its file out of
  the check, but not the two trust standards: with `trust_ladder_standard` or
  `trust_grants_standard` set to `null` the line is a `GAP`. The memory index,
  the close's report folder and what the files hold are not checked.

The loop's text names the fixed folder `~/claude-toolkit`, so `~/claude-toolkit`
must be a symbolic link to the checkout you run this from; anything else there,
or nothing, is a `GAP`.

To make a new harness root, first put `close-paths-meter.json` in the
`harness-core` configuration folder, as [Usage readings](#usage-readings) says:
the first command below refuses without it. Then run both steps from a checkout,
in one shell, with the folder you want in place of `$HOME/harness-root`:

```sh
export HARNESS_ROOT="$HOME/harness-root"
python3 -B skills/session-handoff/harness_paths.py --init-root "$HARNESS_ROOT"
```

That makes the folders, an empty wave file and an empty needs-you file, and
refuses a folder that already holds anything. It writes no standards. The loop
refuses to run without two of them, so copy those from this checkout:

```sh
copy_absent() { [ -e "$2" ] || [ -L "$2" ] || cp "$1" "$2"; }
copy_absent skills/orchestrate/references/contract-enums.md "$HARNESS_ROOT/standards/delegation-loop.md"
copy_absent templates/harness-root/standards/trust-grants.md "$HARNESS_ROOT/standards/trust-grants.md"
```

A file that is already there is left as it is, and that is not an error.
`delegation-loop.md` is a copy of the loop's own reference, because the loop
compares one section of the two before it starts a builder. When an update of the
checkout changes that section, the loop refuses until you replace the copy; the
step above does not replace it. `trust-grants.md` says that nothing is granted: a
person merges every pull request, and a step that needs a grant stops and asks.
The trust-ladder standard comes with this repository and is not copied. The
model-routing file, the calibration file and the autonomy decision record have no
template, so the harness root line stays a `NOTE` that names them.
A later shell needs `HARNESS_ROOT` set again, unless `harness_root.root` names the
root as described above.

## Offline check and tests

Run these from a git checkout of this repository, with the virtual environment
above active. This repository ships no package test runner: the commands below
are the ones the `Tests` workflow, `.github/workflows/ci.yml`, runs, and
`scripts/ci/min-tests.sh`, described after them, only counts the passed tests
of one command. The two suite inventories here, `scripts/ci/suite-inventory.txt`
and `.github/skills-suite-inventory.txt`, list jobs and suites of
claude-toolkit's own workflows, not of the workflows in this repository.

What works today and what does not: the first command below,
`python3 -B scripts/check-lanes-core.py`, runs in a git checkout of this
repository. `install.sh` does not work yet: it copies the files, then its own
ownership check of the installed folder fails with
`install: installed ownership verification failed`, because that check needs a
git checkout and an installed folder has none. It leaves an incomplete folder
and says so, so run the tests from the checkout, not from an installed folder.
Some of the offline test commands also fail on a clean machine today. A hosted
test workflow is included, `.github/workflows/ci.yml`, but its jobs run only
while the repository is public; this README makes no claim that any of them has
run or passed. [Hosted workflows](#hosted-workflows) describes it and the
four workflows beside it.

```sh
# Offline acceptance
python3 -B scripts/check-lanes-core.py
python3 -m pytest -q -p no:cacheprovider scripts/tests/test_lane_launch_work_kind.py
python3 -m pytest -q -p no:cacheprovider scripts/tests --ignore=scripts/tests/test_lane_launch_work_kind.py --ignore=scripts/tests/test_review_records.py --ignore=scripts/tests/test_roll_land_post_ready.py
python3 -m pytest -q -p no:cacheprovider scripts/lanes/tests
python3 -m pytest -q -p no:cacheprovider skills/_lib/tests
python3 -m pytest -q -p no:cacheprovider skills/orchestrate/tests
bash scripts/tests/test-lane-launch.sh
bash scripts/tests/test-lane-gitdir-envelope.sh
bash scripts/tests/test-sandbox-envelope.sh
bash scripts/tests/test-pool-gate-sandbox-tree.sh
bash test-pool-gate.sh
```

The workflow runs each of these commands as one job, on both Ubuntu 24.04 and
macOS 15. It runs the first command as it is. It runs every test command
through `scripts/ci/min-tests.sh`, which shows the command's output and fails
the job unless the command exits 0 and passes at least the number of tests the
job pins: for pytest, the last summary line must count at least that many
passed and no failed or error; for a shell suite, at least that many lines must
begin with `PASS: ` and one line must be exactly `ALL TESTS PASSED`. To apply
the same minimum locally, run a job's `Test` line from the workflow as it is;
the `scripts-tests` line also writes a report, so set `RUNNER_TEMP` to a
scratch folder first. That job pins one minimum for each system. On Ubuntu it
leaves out `scripts/tests/test_receipt_store_aliases_macos.py`, which needs a
file system that folds case and Unicode normalization
([issue 12](https://github.com/smithadifd/delegation/issues/12)),
and `scripts/tests/test_merge_pr.py`, which the
`loop-merge` job of `.github/workflows/loop-seats.yml` runs; the macOS job runs
both. For the same command and minimum in a local run on Linux, set
`RUNNER_OS=Linux` too. `scripts/tests/test_review_records.py` is left out of
that job too: the `launch-kind` job runs it on both systems, in a step before
its `Test` step and with a minimum of its own. That step leaves out 32 of the
file's 207 cases, each by its full id, because they import two claude-toolkit
files this repository does not carry: the module `merge_pr_shadow` in its
`scripts/` folder (26 cases) and the test module `test_merge_pr_records` in its
`scripts/tests/` folder (6 cases)
([issue 11](https://github.com/smithadifd/delegation/issues/11)).
`scripts/tests/test_roll_land_post_ready.py` is left out too: the
`loop-post-ready` job of `.github/workflows/loop-seats.yml` runs it on both
systems, in one process.
The tests of the copied ledger, under `skills/_lib/ledger/tests/`, are not among
these commands: the `seats-shared` job of `.github/workflows/loop-seats.yml` runs
them on both systems, 4443 cases on Linux and 4447 on macOS. Three tests run once
for each error number in a set, and `ENOTSUP` and `EOPNOTSUPP` are two numbers on
macOS (45 and 102) and one on Linux (95), which stands for both. So Linux lacks
these four cases
([issue 13](https://github.com/smithadifd/delegation/issues/13)):

- `skills/_lib/ledger/tests/test_backup_refuses_existing.py::test_without_hard_links_an_absent_target_is_refused_and_stays_absent[102]`
- `skills/_lib/ledger/tests/test_backup_refuses_existing.py::test_without_hard_links_a_present_target_is_refused_and_left_byte_identical[102]`
- `skills/_lib/ledger/tests/test_backup_refuses_existing.py::test_without_hard_links_overwrite_publishes_a_valid_database_by_rename[102-absent]`
- `skills/_lib/ledger/tests/test_backup_refuses_existing.py::test_without_hard_links_overwrite_publishes_a_valid_database_by_rename[102-present]`

The first command checks the copied core and ledger files byte for byte against
`core-vendor.pin`.

## Hosted workflows

This repository has five GitHub Actions workflows.

- `.github/workflows/ci.yml` (`Tests`) runs on pull requests, when one is
  opened, updated, reopened or marked ready, on pushes to `main`, and when
  started by hand. Its jobs run the byte check and the test commands above on
  Ubuntu 24.04 and macOS 15. They are all skipped while the repository is
  private, and a skipped job is not a pass. It reads no repository secret. Its `scripts-tests` job also runs
  the loop and seats suites that `.github/workflows/loop-seats.yml` does not
  name, and saves an evidence artifact as described below.
- `.github/workflows/loop-seats.yml` (`Loop and seats`) runs on the same pull
  request events, on pushes to `main`, and when started by hand. Its seven jobs
  run the loop and seats suites: `loop-roll` on Ubuntu 24.04, `seats-nested` on macOS 15, and the
  other five on both, so six jobs run on each system. The three suites of
  `loop-roll`, `scripts/tests/test-roll-post-fix.sh`,
  `scripts/tests/test-roll-post-fix-reviewed-base.sh` and
  `scripts/tests/test-roll-queue.sh`, run on Ubuntu only, and
  `scripts/roll-post-fix.sh` does not run on macOS's own bash yet (tickets
  `it-6d811065d4c9` for the script, `it-b15cc1ecac8a` for the suites). In the
  hosted trial on macOS those suites passed 80, 135 and 881 checks and failed 4,
  24 and 10, in that order
  ([issue 8](https://github.com/smithadifd/delegation/issues/8)).
  `seats-nested` runs on macOS only, because both of its suites failed on Ubuntu
  in the hosted trial: `test-launch-seat.sh --nested-probe-only` passed 1 check
  and failed 2, and `skills/launch-seat/tests/launch-rows-cases.sh` passed 983
  and failed 2 (ticket `it-b8e6168b489c`,
  [issue 9](https://github.com/smithadifd/delegation/issues/9)).
  Every suite step pins the number of checks its run must pass, one number for
  each system where the two differ. The jobs are all skipped while the
  repository is private. It reads no repository secret.
- `.github/workflows/release-source.yml` (`Release source`) runs when a tag
  whose name starts with `v` is pushed. On Ubuntu 24.04 it runs
  `scripts/release-source.py check` on the tagged commit against the release
  before it. It is the public record of that check, not the refusal: the same
  command runs before the tag is made ([VENDORING.md](VENDORING.md)). It is
  skipped while the repository is private and reads no repository secret.
- `.github/workflows/no-person.yml` (`No person`) runs on the same pull request
  events and on pushes to `main`, while the repository is private too. It runs
  `scripts/check-no-person.py` over every tracked file and path name, which
  fails on a home folder path, a private-network host name, a decision number,
  a private schema name, a token or a private key, or a match of the deny list
  in the repository secret `NO_PERSON_DENY`, apart from the exceptions the top
  of that script states. With that secret unset or empty the job fails.
- `.github/workflows/commit-identity.yml` (`Commit identity`) runs on the same
  pull request events, drafts included, and not on pushes, while the repository
  is private too. It runs `scripts/ci/check-commit-identity.sh`, which fails
  when a commit in the pull request has an author or committer name or email
  that is on the comma-separated list in the repository secret
  `BLOCKED_COMMIT_IDENTITY`, compared whole and ignoring case. It prints the
  commit and the field, never the value. With that secret unset or empty the
  job warns and passes.

The last two run on the `ubuntu-latest` runner, or on the runner the
repository variable `CORE_CI_RUNNER` names.

A push to `main` does not run the first two workflows again on a tree that
already passed both in full on its pull request. Each of them starts with a short
job, `main tree proof`, and every other job waits for it. When the proof holds,
all the other jobs of both workflows are skipped, `full tier` included, and the
proof job has a step that names the pull request's head and the run that passed.
Green on `main` then means that the same tree passed on the pull request, not
that it ran again here. The proof holds only when all of this is true:

- The push is one squash commit on top of the previous `main`, its tree is the
  tree of the pull request's head, and that head already held the previous `main`.
- On that head each workflow had a round with every job on each of its systems,
  all green, and every other run of the two workflows on it ended green too. Only
  first attempts count, so a head with a re-run never proves anything.
- The pull request changes nothing under `.github/` or `scripts/ci/`.

In every other case the push runs every job: an error while reading any of this,
a re-run on `main`, or a cancelled run on the head.
`scripts/ci/hosted_tree_proof.py` states the whole rule.

A run started by hand is always a full run. A release commit gets one of each
workflow, while it is still the tip of `main`:

```sh
gh workflow run ci.yml --ref main
gh workflow run loop-seats.yml --ref main
```

If `main` has moved on, give the release tag to `--ref` instead.

Some test files run twice on each system, once in each of the first two
workflows: a `Tests` job runs a whole folder on both systems, and a
`Loop and seats` job, also on both, runs chosen files from it again, each step
with its own minimum. They are exactly the files under the folder in each row
below that a pytest command of that row's `Loop and seats` job names: 98 on
Ubuntu and 99 on macOS. The one that differs is
`scripts/tests/test_merge_pr.py`, which `scripts-tests` leaves out on Ubuntu.
Ticket `it-f86f3582da25`
([issue 10](https://github.com/smithadifd/delegation/issues/10)) tracks
these second runs.

| Folder | `Tests` job | `Loop and seats` job | Files on Ubuntu | Files on macOS |
|---|---|---|---|---|
| `skills/_lib/tests/` | `lib-tests` | `loop-seats-skills` | 30 | 30 |
| `skills/orchestrate/tests/` | `orchestrate-tests` | `loop-seats-skills` | 47 | 47 |
| `scripts/tests/` | `scripts-tests` | `loop-state` | 19 | 19 |
| `scripts/tests/` | `scripts-tests` | `loop-merge` | 1 | 2 |
| `scripts/lanes/tests/` | `lanes-tests` | `loop-post-ready` | 1 | 1 |

Three shell suites also run twice, on macOS only, both times in the
`Loop and seats` workflow. `test-watcher-process-matches.sh` and
`test-quote-word.sh` run as steps of `seats-shared` and again inside the nested
pass of `seats-nested` (`test-launch-seat.sh --nested-probe-only`).
`skills/launch-seat/tests/launch-rows-cases.sh` runs inside that nested pass and
again as its own step of `seats-nested`, because the nested pass does not show
that suite's result. Ticket `it-f32349c7bf40`
([issue 10](https://github.com/smithadifd/delegation/issues/10)) tracks
these second runs.

Each `Loop and seats` job and each `scripts-tests` job uploads one evidence
artifact, named for its job, operating system, run and attempt. It holds a
JUnit report for each pytest command and each shell suite the job ran, and
`identity.json`, which records the repository, the commits, the run and the
job. Failure messages, expected-failure reasons, captured output, the host name
and the time stamps are removed first. The reason a test gives to `pytest.skip`
stays, with the workspace path written as `$WORKSPACE` and the home folder as
`$HOME`. The job fails, and uploads nothing, when a shell
suite left no record or a file still holds the runner's host name, home folder
or workspace path. An uploaded artifact does not mean a passing job: after a
suite fails, the job still runs the suites that follow, uploads their reports
and ends as failed. Read the job's own result as well.

## Offline install and uninstall

`install.sh` does not pass yet (see above); this is what it does. Set `DEST` to
a new absolute folder with an existing parent, outside temporary roots, in the
same shell: for example `DEST="$HOME/lanes-installed"`. The installer verifies
ownership before writing, creates the folder exclusively and preserves the
declared file bytes and modes. It creates no home links or scheduled jobs and
never fetches dependencies.

```sh
bash install.sh "$DEST"
rm -r -- "$DEST"
```

Uninstall deletes only the installed folder. Inspect `DEST` before deletion.
A failed copy leaves an explicitly reported incomplete folder for inspection;
a rerun refuses that folder rather than overwriting it. Remove it deliberately
before retrying. Do not run the installer concurrently with edits to the
checkout. Concurrent installers at one destination have one exclusive winner;
neither installation writes outside that destination.

See [VENDORING.md](VENDORING.md) for provenance and ownership, and
[SECURITY.md](SECURITY.md) for reporting guidance.

## License

MIT. See [LICENSE](LICENSE).
