# Lanes

A lane is one coding-agent job: one task given to one agent engine and one
model, run in a sandbox that limits what it may write, and leaving a result
record. `scripts/lane-launch.sh` launches one lane on the agent engine named in
the engine declaration, and `scripts/claude-lane.sh` launches one Claude Code
lane. review-gate, described below, uses "lane" for something else: a
reviewer's name on a review record.

This repository contains the lanes implementation, copies of the harness-core
files it uses (the item ledger among them), and their offline tests. It does
not ship a separate review runner.

## Where this fits

Three other repositories come up around lanes. Lanes needs no checkout of
any of them; the three are described here so that their names in the code
make sense.

- **claude-toolkit** is the private development source these files come
  from. This repository is exported from it at one source commit, which
  [VENDORING.md](VENDORING.md) records, and is regenerated from a later
  commit rather than edited by hand. claude-toolkit is not published, and
  no step in this README needs a checkout of it.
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
  Lanes and review-gate are independent. Lanes ships no review runner and
  nothing in it imports or runs review-gate, and review-gate's own install
  does not need lanes.

## Usage readings

The reading shows how much of the Claude plan's usage limits has been used,
so a lane's model pick can be read against the room left in its pool; it
never blocks or changes a pick.

Lanes ships no live usage reader. Nothing in this repository reads a stored
login or calls the plan's usage address. The plan meter
(`scripts/lanes/anthropic_usage.py`), the meter board
(`scripts/lanes/meter_board.py`) and the lane pick line
(`scripts/lane_pick.py`) read a usage JSON file you supply with
`--usage-file FILE`, holding the JSON object the plan's usage call returns.
A supplied file is stamped with its own modification time, so an old file
never reads as a fresh sample. With no file, the reading is `UNAVAILABLE`
with the named reason `anthropic_usage_no_live_reader`; it is never shown
as zero.

## Prerequisites

Clone onto a normal persistent filesystem, outside the operating system's
temporary folders: the confinement tests deliberately reject a checkout under
a temporary folder. Run as a non-root user.

Offline tests require Python 3.13, Git, bash, sh, zsh, dash and pytest. The
hosted workflow, `.github/workflows/ci.yml`, pins Python 3.13 on both of its
runners, Ubuntu 24.04 and macOS 15, because `scripts/lane_process.py` calls
`os.waitid`, which Python 3.12 on macOS lacks; the workflow runs no other
version. The confinement suite also requires a real `codex sandbox` that works
on this OS; it makes no model or credential call. `codex` is the
OpenAI Codex command-line tool; install it with npm
(`npm install --global @openai/codex`, which needs Node.js).

Create a virtual environment outside the checkout, then activate it:

```sh
python3.13 -m venv ../lanes-venv
. ../lanes-venv/bin/activate
python3 -m pip install pytest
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

## Offline check and tests

Run these from a git checkout of this repository, with the virtual environment
above active. This repository ships no package test runner and no test
inventory: the commands below are the ones the hosted workflow runs, and
`scripts/ci/min-tests.sh`, described after them, only counts the passed tests
of one command.

What works today and what does not: the first command below,
`python3 -B scripts/check-lanes-core.py`, runs in a git checkout of this
repository. `install.sh` does not work yet: it copies the files, then its own
ownership check of the installed folder fails with
`install: installed ownership verification failed`, because that check needs a
git checkout and an installed folder has none. It leaves an incomplete folder
and says so, so run the tests from the checkout, not from an installed folder.
Some of the offline test commands also fail on a clean machine today. A hosted
workflow is included, `.github/workflows/ci.yml`, but its jobs run only while
the repository is public, and none of them has run yet.

```sh
# Offline acceptance
python3 -B scripts/check-lanes-core.py
python3 -m pytest -q -p no:cacheprovider scripts/tests/test_lane_launch_work_kind.py
python3 -m pytest -q -p no:cacheprovider scripts/tests --ignore=scripts/tests/test_lane_launch_work_kind.py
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
the same minimum locally, run a job's `Test` line from the workflow as it is.
The tests of the copied ledger, under `skills/_lib/ledger/`, are not run here:
the first command checks the copied core and ledger files byte for byte
against `core-vendor.pin` instead.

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
