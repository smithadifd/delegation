# Lanes

Lanes and delegation name the same thing: the repository is called
`delegation`, and this README calls it Lanes. The first part in the list under
[What this repository ships](#what-this-repository-ships) uses the name for the
lane launchers alone.

A lane is one coding-agent job: one task given to one agent engine and one
model, run in a sandbox that limits what it may write, and leaving a result
record. `scripts/lane-launch.sh` launches one lane on the agent engine named in
the engine declaration, and `scripts/claude-lane.sh` launches one Claude Code
lane. review-gate, described below, uses "lane" for something else: a
reviewer's name on a review record.

## Status

Alpha. Versions are `0.x` tags, and [CHANGELOG.md](CHANGELOG.md) lists what
each one brought.

## Quick start

These commands link the loop, and then the seats, into Claude Code in your
account. You need Git, Python 3 and network access. Unset `CLAUDE_CONFIG_DIR`
and `SKILLS_UPSTREAM_DIR`, and clone to a path of letters, digits, `.`, `_`,
`-` and `/` only.

```sh
git clone https://github.com/smithadifd/delegation.git
cd delegation
git checkout v0.9.0
python3 -B scripts/check-lanes-core.py
bash install.sh --loop
bash install.sh --seats
```

`v0.9.0` is a release tag, and the first with `install.sh --seats`. Keep the
checkout, because the code runs from there. [Install the loop](#install-the-loop)
says what the first install changes. Before you use it, read
[Before you use the loop](#before-you-use-the-loop). The seats also need
`claude` and `cmux` on `PATH`; see [Install the seats](#install-the-seats).

## What this repository ships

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
  helpers in `launchd-kit/`. The seats need cmux, the terminal program whose
  workspaces they run in. The supported version is cmux 0.65, the one
  `scripts/cmux-calls.sh` and `scripts/cmux_calls.py` are written for, and no
  script checks the installed version. `.loop-seats-manifest` lists this part's
  files: the skills, scripts and helpers with their tests and fixtures, and
  two guard data files, `guard-paths.d/.keep` and `guard-paths.d/seats.json`,
  because the release tool lists every new loop or seats file. The part's
  other guard data was in the package before that rule and is on no member
  list: `guard-paths.json`, `guard-path-examples.json`, and `seats.json` and
  `.keep` in `guard-path-examples.d/`. The part's files that the core pin
  names are on no member list either. `adapters.json` and `jobs.json` in
  `guard-paths.d/` belong to parts that have no member list.
  `.lanes-owned-manifest` lists every file this repository owns.
- **The review runner**: `scripts/review`, which runs one named review lane
  and records which model ran it, with the review policy and records modules
  beside it in `scripts/`. `.review-runner-manifest` lists this part's files
  with their tests and fixtures, and `.review-runner-executables` the ones
  with mode 100755. Its suites, in `scripts/tests/`, are `test_review_run.py`,
  `test_review_settle_bound.py`, `test_review_records.py` and
  `test_ledger_admission.py`. The last one tests `scripts/ledger-admission.py`,
  a tool to run by hand: it says whether review-gate accepts the ledger that
  `LEDGER_DB` and `PYTHONPATH` name, and writes nothing. No program here calls
  it. The receipt modules the runner uses, such as
  `scripts/review_receipts.py`, belong to the loop. The merge entry and the
  review records load a copy of review-gate, `skills/_lib/review_gate`,
  through `skills/_lib/review_gate_loader.py`; `review-gate-vendor.pin` pins
  that copy.
- **Support files**: checks of the pinned copies in `scripts/`, CI helpers in
  `scripts/ci/`, a telemetry adapter in `scripts/adapters/`, and helpers for
  unattended runs in `scripts/unattended/`.

The loop and seats skills are marked `kind: personal`: they were written for
the development setup they come from and name its paths and tools, so read
them as a worked example rather than a product. The prerequisites below are
those of the lanes tests; `.github/workflows/loop-seats.yml` also installs
`pytest-timeout`, `jq` and GNU coreutils for the loop and seats suites. The
test commands below that name a whole folder run the loop and seats suites in
that folder too, and `install.sh DEST` copies the whole tree.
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
  absolute `XDG_CONFIG_HOME` (otherwise `$HOME/.config`). For this release,
  each missing entry falls back to the older `claude-toolkit` folder beside
  it. Even a dangling link in `harness-core` takes precedence.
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
unreadable.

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
`templates/harness-core/close-paths-meter.json` is a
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

Seatless dispatch (`--claude-lane`) also needs a pin file that an administrator
creates. Nothing in this repository writes it. The file is
`/Library/Application Support/harness-core/toolkit.commit`. On Linux it sits at
the same macOS-style path, a known limitation. It holds one full 40-character
lowercase hexadecimal commit ID followed by a single LF. The file and every
folder above it must be owned by root, must not be a symlink, and must not be
writable by your account, its group or others. The commit must exist in the
checkout that `skills/orchestrate/managed_hook_prereq.py` runs from, and that
script and `scripts/managed_hook_policy.json` on disk must be byte for byte
what the commit holds. A missing or invalid pin stops dispatch with
`managed_hook_policy_unverified`; no builder starts. One file holds one commit,
so a checkout that lacks the pinned commit cannot use it. When an update changes
either file, ask the administrator to update the pin.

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

### Set up a new harness root

Run these three blocks in order in one shell from the release checkout.
Use an absolute, new or empty root. Stop on any error. Keep other writers
out of these folders during setup. The copy steps leave existing entries
alone, including links in either configuration folder. A retained entry
is not necessarily valid: the declaration readers require regular files,
not links. Inspect any partial copy after an interruption before retrying.

First install the three declarations and the close's own settings.
Initialization already needs the paths and meters; a written close also
needs the other two.

```sh
case ${XDG_CONFIG_HOME-} in
  /*) base=$XDG_CONFIG_HOME ;;
  *)  base=$HOME/.config ;;
esac
config=$base/harness-core
mkdir -p "$config"
copy_absent() {
  python3 -c '
from pathlib import Path
import sys
source, target, *older = map(Path, sys.argv[1:])
for path in [target, *older]:
    try:
        path.lstat()
    except FileNotFoundError:
        continue
    sys.exit(0)
data = source.read_bytes()
with target.open("xb") as out:
    out.write(data)
' "$@"
}
declare_absent() {
  copy_absent "templates/harness-core/$1" "$config/$1" "$base/claude-toolkit/$1"
}
declare_absent close-paths-meter.json
declare_absent close-evidence.json
declare_absent close-roots.json
mkdir -p "$HOME/.claude/skill-config"
copy_absent templates/harness-core/session-handoff.json "$HOME/.claude/skill-config/session-handoff.json"
mkdir -p "$HOME/delegation-example/reports"
```

The last three lines install `session-handoff.json` into the skill-config
folder, leaving an existing entry there alone, and create the report folder
it names. Its `report_dir` must agree with `report_dir` in
`close-paths-meter.json`, whose `mirror_dir` is only a fallback; this sample
does not redirect the optional mirror. With a `Desktop` folder in your home,
which these steps do not create, the documented close writes a copy under
`$HOME/Desktop/CLAUDE-NEXT/` and its index at `$HOME/Desktop/CLAUDE-NEXT.md`;
without one it skips the mirror.

Next initialize the root, once:

```sh
export HARNESS_ROOT="$HOME/harness-root"
python3 -B skills/session-handoff/harness_paths.py --init-root "$HARNESS_ROOT"
```

This makes `roadmaps/` (with empty wave and needs-you files), `decisions/`,
`topics/` and `standards/`. It refuses a nonempty root. If initialization
succeeded, don't repeat it to fill in missing files. Use the first and
last blocks with the same root exported. Finally, add the standards and
the pattern list that landing reads:

```sh
copy_absent() {
  python3 -c '
from pathlib import Path
import sys
source, target, *older = map(Path, sys.argv[1:])
for path in [target, *older]:
    try:
        path.lstat()
    except FileNotFoundError:
        continue
    sys.exit(0)
data = source.read_bytes()
with target.open("xb") as out:
    out.write(data)
' "$@"
}
copy_absent skills/orchestrate/references/contract-enums.md "$HARNESS_ROOT/standards/delegation-loop.md"
copy_absent templates/harness-root/standards/trust-grants.md "$HARNESS_ROOT/standards/trust-grants.md"
mkdir -p "$HARNESS_ROOT/scripts"
copy_absent templates/harness-root/scripts/public-optics-patterns.tsv "$HARNESS_ROOT/scripts/public-optics-patterns.tsv"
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
Without calibration the gauge is off. Keep the packaged standards in their
default location; no standards redirect or duplicate override is needed.

**In every new shell**, export the same absolute `HARNESS_ROOT` again.
`session-handoff.json` and `orchestrate.json` under
`$HOME/.claude/skill-config/` are separate overrides. Setting the former
does not configure landing. Initialization does not set up checkout
discovery (a `.harness-root` marker and matching `git_guard`).

### Local declarations and readings

These examples describe inputs, not proof of review, available models or
usage. Before real work, match them to your installation:

- In `close-evidence.json`, map the actual model identifiers to families.
  Check the reviewing family, lane and receipt filename pattern (including
  `row` and `round` captures), which harness writes each transcript, which
  uses the primary context table and which delegates window lookup. Set
  absolute scratch defaults or supply the actual private scratch directory
  explicitly. The spawn exemption is an exact label, not a substitute for
  a missing ledger.
- In `close-roots.json`, give both transcript directories as arrays of path
  components below your home, in the roles assigned above.
- In `close-paths-meter.json`, check the home-relative report directory and
  usage cache against your settings. Keep its `report_dir` equal to
  `report_dir` in `$HOME/.claude/skill-config/session-handoff.json`: an
  ordinary close passes that effective path, expanded, as `--report-dir`.
  Its `mirror_dir` is only a fallback and does not move the mirror. The
  cache is not a fresh reading. Keep all four roles and distinct keys. The
  example assumes no pools: `omp_usage`, `grok_build`, `codex_7d` and
  `anthropic_usage` are advisory. No reading is required with those
  settings. For each pool your installation requires, set its key and
  `required: true` before use.
  Get fresh readings from the corresponding pool tools at write time;
  for plan usage supply the provider's fresh JSON with `--usage-file` as
  above. Feed `skills/session-handoff/step9_meter_resample.py` a JSON object
  on stdin with `stamp` (claimed key/value pairs) and `step9` (fresh pairs).
  Include every required key in `step9` even if unstamped. Missing, blank or
  mismatched required readings stop the write. Omit unavailable advisory
  readings rather than guessing. With no claims and no required meters,
  the input is `{"stamp": {}, "step9": {}}`.

### Opening and landing

The optics list adds to the built-ins. Its five TAB-separated fields are
scope, category, flags, regular expression and hint. The example blocks
`EXAMPLE_OPTICS_PROBE`; add site-specific rules locally. A missing, unreadable
or malformed configured list stops review rendering even on a private repo.
Leave `PUBLIC_OPTICS_PATTERNS` unset to use the root copy.

For `scripts/roll-land.sh --open`, write `pr-body.md` under the item's
scratch directory, not in the worktree. For example, for a new export script:

```markdown
## Scope
Add `scripts/export.sh` to export the selected records as CSV.

## Evidence
Run `sh scripts/export.sh` on an empty selection and check for a header
with no data rows.
```

Describe the actual change and checks. Name every new entry point in Scope
and include any promised lists, tables or code blocks. Supply a title or an
unambiguous brief title. The review section is generated. PUBLIC also needs
a descriptive branch and a real local `$HARNESS_ROOT/scripts/check-public-posture.sh`.
The installer does not provide that Bash checker. It must accept the temporary
Git directory containing `pr-body.md` and exit zero before upload. PRIVATE
and INTERNAL omit this step, not optics.

Landing needs separate item and builder facts in the ledger, a matching PR
link, decision return and matching proposal, clean indexed reviews for the
head, and required CI triggered by `ready_for_review`. Check the certified
head and post-READY jobs. The printed merge command grants no approval.
See [Before you use the loop](#before-you-use-the-loop) for the ledger,
plugin and Python requirements. An optional `config.json` beside the ledger
can specify `review_second_family`; an invalid configuration refuses.

### An attended close

Without `session-launch.json` (or with a null `launcher`), use
`scripts/session-launch.sh close ITEM --harness claude --model MODEL --name NAME --brief BRIEF --scratch DIR --cwd PROJECT`
with a readable packet and absolute paths, or `--worktree REPO:FOLDER`
instead of `--cwd`. A worked item needs `LEDGER_DB`. Check the exit status:
the manual route prints a command and records `close-owed`; exit 3 means the
note failed even if a command printed. A configured launcher must be an
absolute executable and changes this to a real launch. Every install says
what a fresh close does with the file; only
`install.sh --seats --register-close-launcher` writes one
([Install the seats](#install-the-seats)).

Review the proposed stamp and report before writing. A written close needs
the session transcript and escalation-review marker, scratch `spawns.tsv`
unless exempt, matching review files, a candidate table with Row, PR and
nonblank CI cells, any context evidence bound to the session, and fresh
PR heads and meter checks. Check any prior single-family
docs log. Headless closes also need denial evidence. Validate the pending
stage-1 stamp against the records before delivery; check the final stamp
in the report directory. Neither printing a command nor delivering a stamp
completes the close. **The fresh Claude process, its unconditional reviewer,
`done.txt` and the subsequent `close-done` note remain for the attended walk.**

**Optional integrations.** The shipped handoff defaults use local delivery;
no Desktop means no mirror. An unattended envelope routes reports to scratch.
No question transport or reminder is needed (`question-socket.json` and
`notify.json`); terminal detection has built-ins without `terminal-markers.json`.
Set `origin_person` or `ORIGIN_PERSON` only for checks that need an actual
originator. Work-kind selection needs pool inventory and a local
`model-registry-defaults.json` baseline (`model-registry.json` is an optional
overlay); the efficiency report can be absent without blocking manual close.
None of this supplies the separate managed hook, verified second-family
engine or credentials described under Prerequisites. A preflight `NOTE` is
not close certification.

## Offline check and tests

Run these from a git checkout of this repository, with the virtual environment
above active. This repository ships no package test runner:
`scripts/ci/min-tests.sh`, described after the commands, only counts the passed
tests of one command. The two suite inventories here, `scripts/ci/suite-inventory.txt`
and `.github/skills-suite-inventory.txt`, list jobs and suites of
claude-toolkit's own workflows, not of the workflows in this repository.

What works today and what does not: the first command below,
`python3 -B scripts/check-lanes-core.py`, runs in a git checkout of this
repository. `install.sh --loop` is described under
[Install the loop](#install-the-loop). `install.sh DEST`, the copy into a
folder, does not work yet: it copies the files, then its own ownership check of
the installed folder fails with
`install: installed ownership verification failed`, because that check needs a
git checkout and an installed folder has none. It leaves an incomplete folder
and says so, so run the tests from the checkout, not from an installed folder.

On GitHub's hosted `ubuntu-24.04` and `macos-15` runners, every job of the
`Tests` and `Loop and seats` workflows passed on `main` at commit `9c2853f`.
Five of the commands below are not run there as written, so the hosted runs do
not check them in that form:

- `python3 -B scripts/check-lanes-core.py`: the hosted job adds
  `--records-since HEAD^1`.
- The four `pytest` commands for the folders `scripts/tests`,
  `scripts/lanes/tests`, `skills/_lib/tests` and `skills/orchestrate/tests`: the
  `Tests` job for each folder leaves some files out, and other commands in the
  hosted workflows run them.

The other six each run in a `Tests` job. Hosted jobs also prepare the runner
first. Beyond the prerequisites above, the `scripts-tests`,
`pool-sandbox-suite` and `pool-gate-suite` jobs install GNU coreutils on macOS,
the `lib-tests` job installs `pytest-timeout`, and on Ubuntu the `gitdir-suite`
job adds an AppArmor profile so that the `codex` sandbox can start there.
[Hosted workflows](#hosted-workflows) describes the five workflows.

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

The `Tests` workflow gives the byte check and each suite above a job of its
own, on both Ubuntu 24.04 and macOS 15. For each of the four folders, that job
leaves out by name the files that another job or step runs. It adds
`--records-since HEAD^1` to the first command: when neither
release record file (`lanes.manifest`, `delegation-source.pin`) differs from the
first parent, package files are not compared with the manifest. Between releases
the command as written above can therefore report `package` lines on main. The
workflow runs every test command through `scripts/ci/min-tests.sh`, which shows the command's output and fails
the job unless the command exits 0 and passes at least the number of tests the
job pins: for pytest, the last summary line must count at least that many
passed and no failed or error; for a shell suite, at least that many lines must
begin with `PASS: ` and one line must be exactly `ALL TESTS PASSED`. To apply
the same minimum locally, run a job's `Test` line from the workflow as it is;
the `scripts-tests` line also writes a report and runs two workers, so set
`RUNNER_TEMP` to a scratch folder and install `pytest-xdist==3.9.0` first. That
job pins one minimum for each system. On Ubuntu it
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
  opened, updated, reopened or marked ready, and on pushes to `main`. Its jobs
  run the byte check and the suites above on Ubuntu 24.04 and macOS 15.
  They are all skipped while the repository is private, and a skipped job is
  not a pass. It reads no repository secret. Its `scripts-tests` job also runs
  the loop and seats suites that `.github/workflows/loop-seats.yml` does not
  name, and saves an evidence artifact as described below.
- `.github/workflows/loop-seats.yml` (`Loop and seats`) runs on the same pull
  request events and on pushes to `main`. Its seven jobs run the loop and seats
  suites: `loop-roll` on Ubuntu 24.04, `seats-nested` on macOS 15, and the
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

## Install the loop

`install.sh --loop` makes the loop available to Claude Code in your account,
from a git checkout of a tagged release of this repository. It adds links and one
settings file; the code stays in the checkout and runs from there, so keep the
checkout while you use the loop.

You need Git, Python 3 and network access. Unset `CLAUDE_CONFIG_DIR` and
`SKILLS_UPSTREAM_DIR`: the install refuses while either is set. Put the checkout
at a path of letters, digits, `.`, `_`, `-` and `/` only, so without spaces, and
check out a release tag that has this mode (v0.4.0 and earlier do not):

```sh
git clone https://github.com/smithadifd/delegation.git
cd delegation
git checkout TAG
python3 -B scripts/check-lanes-core.py
bash install.sh --loop
```

Run the offline check before the install, as above. Afterwards it refuses,
because the install puts another git checkout inside this one.

The installer checks `CLAUDE_CONFIG_DIR` and `SKILLS_UPSTREAM_DIR`, then
creates the `.claude` folder if needed and locks it. Under the lock it checks
the release, checkout path, pin and link targets. A refusal names its reason
and adds no link or settings file. After those checks the installer:

- fetches the skills repository at the tag and commit `skills-upstream.pin`
  names, into `.skills-upstream` in the checkout. It checks that the commit
  contains both reviewer files before switching to it;
- links four skills (`chart-wave`, `orchestrate`, `work` and `session-handoff`)
  and three agents (`contract-lint`, `reviewer` and `close-escalation-reviewer`)
  into the `.claude` folder of your account;
- writes `lane-protected-paths.json` in the `harness-core` configuration folder
  to keep lanes from editing the checkout. If that folder or the older
  `claude-toolkit` folder beside it already has the file, the installer keeps
  it without checking it. Check that `deny_edit` includes the checkout path.

The installer records only links it creates in `.claude/.loop-install-links.json`.
That record is the only file it replaces in your account configuration.
It leaves matching links alone and refuses if a link path is occupied by
something else or the record is invalid. To update, check out the new tag
and run the same command again. If the pin changes, Git may replace tracked
files in `.skills-upstream` inside the checkout. If a write
fails, inspect the listed changes and resolve the error before retrying.

Removal takes the same lock. If another run holds it, the command stops immediately.
Don't change these files with other tools during
either command: a tool that ignores the lock can replace a link between the
check and deletion, and removal would delete the replacement, even a regular file.

The release check requires a tag at HEAD and checks only tracked files for
changes. The skill links expose whole folders, including untracked files.
Anyone can make a local tag, so the check does not verify the publisher.

Two things follow from the settings file:

- Keep the worktrees that lanes build in outside this checkout.
- To work on this repository itself, use another clone.

### Before you use the loop

The loop's skills still name files under `~/claude-toolkit`. Make a link of that
name to your own checkout, from inside the checkout and only if nothing has that
name yet. The installer never makes or removes it:

```sh
ln -s "$PWD" ~/claude-toolkit
```

The merge entry, `scripts/merge-pr.sh`, needs at least these, which the install does
not provide:

- **The ledger-hooks plugin, with its `ledger` command on `PATH`.** The merge entry
  finds the plugin through that command and refuses `ledger_plugin_missing`
  without it. The plugin's version must be one that `SUPPORTED_VERSIONS` in
  `skills/_lib/review_gate/ledger_runtime.py` lists; any other refuses
  `ledger_version_unsupported`.
- **`LEDGER_DB`**, an absolute path to an existing ledger database file outside
  git work trees and temporary folders. It must hold the review records.
- **PyYAML** importable by `python3 -I`. Install it in the active virtual
  environment, not with `pip --user`.

Before you run the merge entry on a pull request, link the pull request to its
ledger item, with your own names after `--harness` and `--agent`:

```sh
bash scripts/row-item.sh link-pr ITEM PULL_REQUEST_URL --harness NAME --agent NAME
```

### Dry-run the review runner

`scripts/review run` reviews the git work tree it is run from, and refuses with
`review_run_worktree_dirty` while that tree has a changed file, or an untracked
file that git does not ignore. The install leaves one such folder in the
checkout, `.skills-upstream`. This repository ships no `.gitignore`, because its
offline check refuses one, so tell git to ignore that folder in your checkout.
Do it once, after the install, from the top of the checkout:

```sh
echo '/.skills-upstream/' >> .git/info/exclude
```

Any other untracked or changed file still refuses the run.

The dry run below needs the install above, with the same `HOME`, and Claude Code's
`claude` command on `PATH`. It prints the `claude` command a real run would start,
then a line beginning `review-run:`, and exits 0. It does not start `claude`. Run
it from the top of the checkout too. The first two lines make a patch file to
review, one that adds `LICENSE`; the long id is git's name for an empty tree, so
this works in a shallow clone:

```sh
mkdir "$HOME/delegation-review"
git diff 4b825dc642cb6eb9a060e54bf8d69288fbee4904 HEAD -- LICENSE > "$HOME/delegation-review/example.patch"
python3 -B scripts/review run --lane claude-empirical --round 1 --diff "$HOME/delegation-review/example.patch" --scratch "$HOME/delegation-review/scratch" --dry-run
```

The scratch folder must be outside the checkout. Its path may hold only ASCII
letters, digits and `/ . _ - + @ , = :`. Without `--dry-run` the same command
starts a real review with your Claude login, and refuses a scratch folder under a
temporary folder.

To review a pull request, pass `--pr PULL_REQUEST_URL` in place of `--diff FILE`.
Run that form from a clean work tree of the pull request's repository, at the
pull request's head, and call `scripts/review` by its full path in this checkout.
Known limit: after a run in that form, Python cache folders (`__pycache__`) stay in
this checkout, and the next run from it is refused as dirty. Start the next run
from a fresh checkout, still calling `scripts/review` by its full path in this one;
the fresh checkout needs no install. The pull-request form needs more, and its dry
run does too:

- **`LEDGER_DB`**, the path of a ledger database that holds an item for the pull
  request: one already linked to it, or one you name with `--item`, which the
  runner then links, under `--dry-run` too. Without `LEDGER_DB` the run refuses
  `pr_item_lookup_failed`.
- **The ledger-hooks plugin, with its `ledger` command on `PATH`**, in a version the
  merge entry accepts (see [Before you use the loop](#before-you-use-the-loop)).
  A counted round past 3 needs it to read its grant. A real run needs it to
  record its receipt in the ledger, where the merge entry looks; without it the
  review still runs, and a line on standard error says that the ledger write was
  skipped.
- **The GitHub command `gh`**, signed in, to read the pull request.

### Remove the loop

```sh
bash install.sh --loop --remove
```

Removal deletes only recorded links that still point to this checkout exactly
as installed, and only settings that match this checkout's separate record.
It names entries it keeps. A missing or invalid link record leaves all links
in place. If installation stopped between creating a link or settings file and
recording it, a retry won't claim it and removal will keep it.

Limit: while the link record lists a link to this checkout, the next removal
deletes an identical link at that path, even one you deleted and made again.
Run `bash install.sh --loop` from the same checkout to restore it along with
the rest of the loop.

The settings file has the same limit, with or without a stopped removal.
While this checkout's record `lane-protected-paths.loop-install` is beside
it, removal deletes a `lane-protected-paths.json` in `harness-core` that
matches the record, even one you deleted and wrote again with the same
bytes. A removal that stops between deleting the settings file and deleting
the record leaves the record. The next removal from this checkout deletes the
record, and with it a matching settings file if one is there by then; a file
there that does not match is kept, with the record, and both are named. To
keep a file with those bytes, write it after a removal has deleted the record:
with no record there, install and removal leave it as it is.

Empty folders stay. Removal needs no network or tag. Your ledger and other
settings are not touched. Check any links it kept before deleting the checkout
and the `~/claude-toolkit` link you made by hand.

## Install the seats

`install.sh --seats` adds the seats skills to an account where
[the loop](#install-the-loop) is installed from the same checkout:

```sh
bash install.sh --loop
bash install.sh --seats
```

It links two skill folders, `launch-seat` and `seat-retro`, into
`.claude/skills` and lists the links it made in
`.claude/.seats-install-links.json`, the only file it replaces. The launcher,
the watcher and the ask helpers run from the checkout and are not linked. The
command uses no network and does not look at the pinned skills tree.

Seats need `claude` and `cmux` on `PATH`. The launcher is tested with cmux
0.65.2. The install prints what `cmux --version` answers and goes on without
it; launching a seat does not.

The install writes no permission rule, hook or notifier. Add these yourself:

- an allow rule for `scripts/launch-seat.sh`, by its full path in the checkout,
  in your Claude Code settings;
- if you want notifications, a `notify.json` in the `harness-core`
  configuration folder.

### What a fresh close runs

`scripts/session-launch.sh close` reads `session-launch.json` at every fresh
close, from the `harness-core` configuration folder, or from the older
`claude-toolkit` folder beside it when only that one has the file. With no file
it prints a command for you to run. With a launcher registered there, every
fresh close starts that launcher, whichever session asks for the close. A file
it cannot use makes every fresh close refuse.

The seats installer never writes, changes or removes a close registration unless
you give `--register-close-launcher`, or remove one its own record proves. It
makes no promise about a registration you wrote yourself. To register this
checkout's launcher:

```sh
bash install.sh --seats --register-close-launcher
```

That does what `--seats` does, then writes the record
`session-launch.seats-install` and `session-launch.json` in `harness-core`. If
either folder already has a `session-launch.json`, it is kept as it is, gets no
record, and nothing is registered. Every install names the file in force and says
what a fresh close does with it. It checks that the file is accepted, not that
the program starts.

Known limit: if you registered by hand a program whose path goes through the
seats' own links, closes refuse until `--seats` has made those links, and then
run that program. Removing the seats makes them refuse again.

### Update, move or remove the seats

To update, check out the new tag, run `--loop`, then `--seats`. A registration
stays in force. Before you go to an older tag, run `--seats --remove`: the older
installer may not know the seats.

```sh
bash install.sh --seats --remove
```

Removal deletes `session-launch.json` only when this checkout's record is beside
it and matches its bytes, and only recorded links that still point to this
checkout. It names what it keeps. It needs no tag, clean tree or network. Seats
that are running keep running.

`--loop --remove` refuses while the seats are installed. It names what is in the
way and one step: run `bash install.sh --seats --remove`, or, for a link that no
record lists, delete that link by hand and run `bash install.sh --loop --remove`
again. A link has no record when it was there before the install, or when the
install stopped between making the link and recording it.

The limits described for the loop hold here too. While the link record lists a
link, removal deletes an identical link you made again at that path. While
`session-launch.seats-install` is there, removal deletes a `session-launch.json`
with the bytes it names, even one you wrote. Other tools must not change these
files while a command runs.

No removal says that the checkout can be deleted, because an install under another
`XDG_CONFIG_HOME` cannot be seen. Each says where it looked; if you installed with
another `XDG_CONFIG_HOME`, run the removal with it first.

Before you move or delete the checkout, or install from another one, run
`--seats --remove` and then `--loop --remove` in the old one. When the old checkout
is already gone, or a removal kept something, only you can delete:

- `skills/launch-seat` and `skills/seat-retro` in `.claude`, and
  `.claude/.seats-install-links.json`;
- `session-launch.json` and `session-launch.seats-install` in `harness-core`. The
  record can also stay beside a different `session-launch.json` that appeared
  after a stopped install; delete the record then;
- temporary files of a killed run: `.session-launch.json.` or
  `.session-launch.seats-install.` in `harness-core`, and
  `..seats-install-links.json.` in `.claude`, each followed by 16 hexadecimal
  digits. Nothing reads them.

### Refusals of the seats commands

Each refusal exits 2 and installs or removes nothing. A write or delete that fails
part-way exits 1 and lists what was done; the same command run again goes on from
what the records prove.

| Refusal | Meaning |
|---|---|
| `install_usage` | the arguments are not one of the forms above |
| `install_config_dir_set` | `CLAUDE_CONFIG_DIR` is set; unset it |
| `install_lock_unavailable` | another run holds the lock on `.claude`, or the folder cannot be used |
| `install_not_a_release` | HEAD has no release tag, or the release lacks a seats folder or an executable `scripts/launch-seat.sh` |
| `install_checkout_modified` | a tracked file is changed |
| `install_checkout_path_unsafe` | the checkout's path has a character the loop's install does not allow either |
| `install_loop_absent` | a loop link is missing or differs; run `bash install.sh --loop` |
| `install_target_occupied` | something else is at a path the command would write, or a record is not in the installer's form |
| `install_launcher_outdated` | with `--register-close-launcher` only: this checkout registered an older form; run `--seats --remove`, then the command again |
| `install_seats_present` | from `--loop --remove`: the seats are still installed |

## Offline install and uninstall

`install.sh DEST` does not pass yet (see above); this is what it does. Set `DEST` to
a new absolute folder with an existing parent, outside temporary roots, in the
same shell: for example `DEST="$HOME/lanes-installed"`. The installer verifies
ownership before writing, creates the folder exclusively and preserves the
declared file bytes and modes. This mode creates no home links or scheduled jobs
and never fetches dependencies.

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
