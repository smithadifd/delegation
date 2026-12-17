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

Offline tests require Python 3.12, Git, bash, sh, zsh, dash, pytest and
pytest-timeout. The confinement suite also requires a real `codex sandbox`
that works on this OS; it makes no model or credential call. `codex` is the
OpenAI Codex command-line tool; install it with npm
(`npm install --global @openai/codex`, which needs Node.js).

Create a virtual environment outside the checkout, then activate it:

```sh
python3.12 -m venv ../lanes-venv
. ../lanes-venv/bin/activate
python3 -m pip install pytest pytest-timeout
```

Running a real lane needs files the offline tests do not. Both go in the
`harness-core` configuration folder named above. `scripts/claude-lane.sh`
refuses every launch, `--dry-run` included, until `lane-protected-paths.json`
is there; the top of `scripts/claude_lane.py` describes its format.
`scripts/lane-launch.sh` refuses every launch, `--dry-run` included, until
`second-family-engine.json` declares an installed engine adapter that
verifies; `scripts/lane_engine.py` reads it. That adapter may also need its
provider's credentials. Those live integrations are separate from offline
package acceptance. No personal
settings, credential store, database or model service is required by the
offline inventory.

## Offline install, complete tests, uninstall

From the checkout, set `DEST` to a new absolute folder with an existing parent,
outside temporary roots, in the same shell: for example
`DEST="$HOME/lanes-installed"`. The installer verifies ownership before writing,
creates the folder exclusively and preserves the declared file bytes and modes.
It creates no home links or scheduled jobs and never fetches dependencies.

These steps do not run yet: scripts/check-lanes-core.py is not in this
repository yet, and both the first command below and `install.sh` call it, so
the first command fails and the install refuses with
`install: offline ownership verification failed`.

```sh
# Offline acceptance
python3 -B scripts/check-lanes-core.py
bash install.sh "$DEST"
python3 -B "$DEST/scripts/run-package-tests.py" --commands "$DEST/test-commands.json"
rm -r -- "$DEST"
```

The runner discovers test files independently, including ledger tests, before
executing the entire inventory. A missing owner, empty collection, skipped test,
missing completion event or ignored failing nested command makes acceptance
fail. Each command receives a fresh HOME/XDG environment; test diagnostics go to
stderr, command records and the final JSON summary to stdout.

Shell suites use `python3` with no prefix, `-B`, `-u`, `-B -u` or `-u -B`:

- `SCRIPT [ARGS...]` runs a package unittest file.
- `-m unittest` accepts native selectors, default discovery or `discover` arguments.
- `-m pytest` takes one package test file and supports `-q`, `-v`, `-s`,
  `-p no:cacheprovider` and `--timeout=300`.

Each declared file must run once and in full. Unittest loader cases must be
distinguishable by case ID, wrapped callable or doctest name within their file.
Both the loaded suite and finished cases must match independent collection.

Helpers run unchanged without test credit: `--version`, `-V`, `--help`, `-h`,
`-m json.tool --help`, `-c CODE [ARGS...]`, `- [ARGS...]` and ordinary
non-test scripts with arguments. Helpers may also use `-I`; each prefix flag
may appear once. Other forms, including other modules and isolated tests,
invalidate the suite even if the shell ignores the exit status. This checks
invocations reaching the wrapper, not what trusted helper code does internally.

Uninstall deletes only the installed folder. Inspect `DEST` before deletion.
A failed copy leaves an explicitly reported incomplete folder for inspection;
a rerun refuses that folder rather than overwriting it. Remove it deliberately
before retrying. Do not run acceptance concurrently with edits to the source or
installed tree. Concurrent installers at one destination have one exclusive
winner; neither installation writes outside that destination.

See [VENDORING.md](VENDORING.md) for provenance and ownership, and
[SECURITY.md](SECURITY.md) for reporting guidance.

## License

MIT. See [LICENSE](LICENSE).
