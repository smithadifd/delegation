#!/usr/bin/env python3
"""Fail when a workflow and its suite-inventory file disagree.

Two profiles, selected with --profile (default: derived from the workflow
file name — `skills-ci.yml` means the skills profile, anything else ci):

  ci      .github/workflows/ci.yml against scripts/ci/suite-inventory.txt.
          A job named `<job>/nested` lists the suites
          launchd-kit/test-lib.sh runs internally, and the check command
          must appear verbatim as an enabled step in the `test-portable`
          job. Suite paths are files except `test-portable scripts/tests`.
  skills  .github/workflows/skills-ci.yml against
          .github/skills-suite-inventory.txt. Suite paths may be pytest
          directories (a `tests` directory) as well as files, and the check
          command must appear as an enabled step in the `lint` job.

The inventory lists, one per line as `<job><whitespace><path> [long]`, every
suite path a job invokes. The optional third column has only the value `long`.

The ci row `test-portable scripts/tests` automatically registers tracked test
files recursively below that directory, excluding fixtures components and
validated explicit owners/exemptions in either profile. Its single dispatch
step runs in the cheap test-portable job on every push, including drafts.
--run-discovered test-portable validates both profiles before running sorted
per-file argv from the repository root through run-suite.sh: Python under this
interpreter's pytest environment with at least one passing test and no reported
deselection; shell under bash with the exact ALL TESTS PASSED marker. Child
output streams to the job log with replacement decoding. Different dependencies,
launchers or platforms require explicit registration, including macOS-only tests
because the cheap job may run on Linux. Nonempty PYTEST_ADDOPTS, PYTEST_PLUGINS
and PYTEST_DISABLE_PLUGIN_AUTOLOAD and ancestor pytest configuration are refused.
Present ancestor conftests require path-keyed sha256 byte pins and imports of
only standard-library modules or pytest; absent conftests remain allowed. New,
changed, unreadable or import-closure-breaking bytes require reviewed repinning.
The pinned configure/unconfigure hooks and autouse fixtures remain supported.
The hosting job may not have a strategy or other execution-context overrides.
Later suites still run after failures; an empty plan reports zero suites, not
passing tests. Existing explicit passes and long tiers are unchanged.

Dispatch admission compares decoded YAML scalars byte for byte: exactly one
DISCOVERY_COMMAND, keys name/if/run, DISCOVERY_IF, hosted in test-portable; the
two exact plain parity commands at their existing hosts are the only other
checker-name exceptions. Every other run string is scanned, including disabled
steps: delete quotes, backslashes, dollar signs and str.isspace characters, then
refuse the case-sensitive substring check-suite-inventory. This is a lexical
check, not shell decoding. Pin updates must also retain the absence of dynamic
imports and secondary plugin registration; repo-local import closure requires a
new reviewed design.

Exit 2, with a `suite inventory: ERROR:` line on stderr, when the check
cannot verify the workflow at all: PyYAML is not installed, the workflow is
not valid YAML, it repeats a mapping key, or it has no `jobs:` mapping. There
is no fallback parser, so none of these can turn into a green.

Exit 0 when they agree. Exit 1 and print one line per problem when a suite is
  MISSING   listed in the inventory but not invoked by that job
  UNLISTED  invoked by a job but absent from the inventory
  DUPLICATE invoked twice by one job, run by the same command in two or more
            jobs (a step copied into a second job when a job is split), or
            listed twice in the inventory
  ABSENT    listed but the path does not exist in the repository
  MISSING_CHECK  the inventory check itself is not an enabled step in the
                 job that owns it (test-portable for ci, lint for skills)
  NEUTERED  a listed-looking suite, or the parity step, cannot fail the job:
            `|| true` swallows it, pytest `-k` filters it (`-k nothing` is
            the named case), its step or job `if:` is never true, or
            `continue-on-error` is set. These are refused, not annotated —
            an annotation would let a neutered suite stay inventory-green.
  ORPHAN    a tracked test-shaped file (`test_*.py`, `Test_*.py`,
            `*_test.py`, `test-*.sh`, `test_*.sh`, `test-*.py`,
            `run-tests.sh`, outside any `fixtures` directory)
            anywhere in the repository that no listed suite runs: it is not
            listed, not under a listed pytest directory, not invoked by the
            workflow, and not exempted. Coverage is read from BOTH
            inventories (ci and skills), so a file one workflow runs is not
            an orphan of the other; an orphan is reported by whichever
            profile runs.
  BAD_EXEMPTION, DUPLICATE_EXEMPTION, ABSENT_EXEMPTION, STALE_EXEMPTION,
  STALE_KNOWN_ORPHAN
            an exemption line that is malformed, repeated, names a missing
            file, or names a file a listed suite already runs.
  CALLER_NOT_PROVED
            an exempt line whose caller no enabled step proves: no step of a
            job that lists the caller runs exactly
            `bash scripts/ci/run-suite.sh (--marker M | --min-tests N)
            --exec-proof <caller> -- bash <caller>` on one line, with no
            `if:` on the step (whatever its value), no `if:` on its job
            other than LONG_JOB_IF (any other value refuses it), no
            `needs:` on its job (whatever its value) except exactly the
            string `main-tree-proof` beside LONG_JOB_IF, no `shell:` or
            `working-directory:` override, and nothing that lets it fail
            without failing the job.

The inventory's `long` tier is the one owner of job admission. In the ci
profile every long job must carry LONG_JOB_IF byte for byte and `needs:`
exactly the string `main-tree-proof`; CI1's retired draft expression is
refused anywhere, and a cheap job may carry no draft, ready_for_review or
ci:full condition. The `main-tree-proof` job (the main tree proof,
scripts/ci/main_tree_proof.py) may carry no `if:`, `needs:` or
continue-on-error at all, must be named `main tree proof` with outputs
exactly `skip_long: ${{ steps.decide.outputs.skip_long }}`, and must have
exactly one marker step (a step whose name starts `Main tree proof:`),
whose `if:` is exactly `${{ steps.decide.outputs.skip_long == 'true' }}`.
Its last two steps are the tested base record, each pinned whole (every
key and value, RECORD_STEP and TESTED_BASE_STEP): the `record` step (id
`record`, `if:` the pull_request event, step-level continue-on-error, run
`python3 scripts/ci/main_tree_proof.py --record`), then exactly one step
whose name starts `Main tree proof tested base ` (its name template from the
record step's outputs, its `if:` that all three outputs are set, a fixed
`echo`, no continue-on-error).
In the skills profile every long job
must carry SKILLS_LONG_JOB_IF byte for byte. The checker reads the job `if:`,
not the skills scope step. The ci profile also pins which jobs read the
repository variable SKILLS_CI_HEAVY_RUNNER, and
where in the chain: every job named in HEAVY_SHARD_JOBS that the workflow
has must have a `runs-on` whose expression inside `${{ }}`, with the
surrounding whitespace trimmed, is exactly HEAVY_SHARD_EXPR,
`fromJSON(vars.SKILLS_CI_RUNNER || vars.SKILLS_CI_HEAVY_RUNNER ||
vars.SKILLS_CI_LINUX_RUNNER || '["self-hosted","macos","studio"]')`
(SKILLS_CI_RUNNER first, so the one-edit flip to a GitHub-hosted runner
still moves the heavy shards; a prefix match is not enough), and no other
job's `runs-on` text (a string or a list, in any form) may contain
`skills_ci_heavy_runner` in any letter case, so `vars.skills_ci_heavy_runner`,
`vars['SKILLS_CI_HEAVY_RUNNER']` and a reference in any position are all
refused. Both are compared as text. Finally, no job's `runs-on` text (heavy
shards included) may index `vars` with anything but one quoted literal name:
`vars['NAME']` is accepted, while `vars[format(...)]`, `vars[env.X]` or an
unquoted key is refused, because a constructed name could read the heavy
variable without ever spelling it.
Last, and as the rule the others back up, every job's complete `runs-on` is
pinned to one of three values by an allowlist keyed by job (RUNS_ON_ALLOWLIST):
the heavy chain (HEAVY_SHARD_EXPR) on the six Linux shards,
`test-portable` and `test-portable-2` to `test-portable-6` (1/5 joined
because it timed out on the self-hosted Linux box), the
shared chain (SHARED_CHAIN_EXPR) on `layers` and `main-tree-proof`, and the
literal list MACOS_RUNS_ON, `[self-hosted, macos, studio]`, on `test`,
`test-review-2`, `test-review-3`, `test-2`, `test-launch-seat`,
`test-launch-seat-2`, `test-launch-seat-3` and `test-launch-seat-nested`. An expression value must be the string `${{ <expr> }}`
with `<expr>` trimmed equal to the pinned expression; a list must equal
MACOS_RUNS_ON exactly, same items in the same order; a mapping, a different
list or a missing key is refused. A job absent from the allowlist is refused,
so a new job means editing the map. The values are compared on text and
structure, never evaluated, so no expression-language indirection (a
`format()` or `fromJSON(toJSON(vars))` index, a matrix-expanded value) can
reach the heavy variable.
The skills profile applies the same four routing rules to skills-ci.yml
with its own lists: SKILLS_HEAVY_SHARD_JOBS is `test-2` ("skills test
suites (2)"), which must carry HEAVY_SHARD_EXPR exactly, and
SKILLS_RUNS_ON_ALLOWLIST pins every skills-ci.yml job: the heavy chain on
`test-2`, the shared chain on `lint`, `skills-upstream`, `test` and
`test-3`, EPHEMERAL_RUNS_ON `[self-hosted, linux, ephemeral]` on
`clean-account` and MACOS_RUNS_ON on `install-export-smokes`.
Each violation exits 1 with one line naming the job (a job can print several):
  long job <job> has no gate condition
  long job <job> has a job if other than the gate condition
  job <job> carries the retired draft condition
  cheap job <job> carries a job condition
  long job <job> does not need main-tree-proof
  main-tree-proof job carries a job if
  main-tree-proof job carries needs
  main-tree-proof job carries continue-on-error
  main-tree-proof job is not named 'main tree proof'
  main-tree-proof job outputs are not exactly skip_long from the decide step
  main-tree-proof job has <n> marker steps, expected 1
  main-tree-proof marker step has an if other than the skip_long test
  main-tree-proof job has <n> record steps, expected 1
  main-tree-proof job has <n> tested base steps, expected 1
  main-tree-proof record step is off its pin
  main-tree-proof tested base step is off its pin
  main-tree-proof job does not end with the record step and then the tested base step
  heavy shard <job> is not routed through SKILLS_CI_HEAVY_RUNNER after SKILLS_CI_RUNNER
  job <job> is routed through SKILLS_CI_HEAVY_RUNNER but is not a heavy shard
  job <job> indexes vars dynamically in runs-on
  job <job> is not in the runs-on allowlist
  job <job> has a runs-on other than its pinned value

Inventory lines of the second kind, `exempt<TAB><path><TAB><caller>  # reason`
(run internally by <caller>) and `known-orphan<TAB><path>  # reason` (no
caller anywhere; printed as `WARN known-orphan` on every run, never fails
the check, but is a problem once the file gains a caller or disappears), are
parsed strictly (scripts/ci/suite_exemptions.py): a missing path, caller or
reason, a path or caller that is not a normalized repo-relative path, a
duplicate, a path that does not exist, or an exemption for a file a listed
suite already runs is a problem. Whether the caller really starts the file is
not read from its text: the proving step's run-suite.sh records every file
the caller's run starts and refuses the exemptions it did not start
(scripts/ci/check-exec-proof.py). This check only makes sure that step is
wired.

The skills profile also holds the per-test timeout of `test-2` ("skills test
suites (2)"): every test it runs is bounded by pytest-timeout at 300 seconds.
The runtime half, scripts/ci/pytest_timeout_cap.py, refuses any effective
timeout outside (0, 300] whatever produced it (argv, environment, addopts,
ini files, markers, conftest hooks). A plugin cannot report its own absence,
so this check makes sure every pytest process the job starts loads it. It is
an allowlist, never a shell reader: each `test-2` step must be either
  * a pytest step: keys among `name`, `if`, `run`; an `if`, when present,
    exactly `${{ !cancelled() }}` (a context-dependent condition could skip
    the step while the rules above read it as enabled), except on the
    vendored ledger's own suite: the step whose `run` is exactly
    TEST2_LEDGER_SUITE_RUN may carry exactly TEST2_LEDGER_SUITE_IF instead,
    which runs it unless the pinned `ledger-scope` step wrote exactly
    `skip` (scripts/ci/ledger_scope.py), so an unset output still runs it;
    and a one-line `run`
    matching TEST2_PYTEST_RUN: `python -m pytest` or `python3 -m pytest`,
    then `-p scripts.ci.pytest_timeout_cap`, then one or more of `-q`, `-ra`
    or a token of letters, digits, `_`, `.`, `/` and `-` that does not start
    with `-`. No quote, `$`, `=`, `;`, `&`, `|`, `<`, `>`, backquote,
    backslash, glob character or `:` can appear, so the text runs as written;
  * or a step equal, apart from its `name`, to an entry of TEST2_FIXED_STEPS
    (the venv, install, two verify, verb registry, ledger scope,
    resume-guard and rollup steps, text for text) or TEST2_PINNED_USES (the
    two checkouts and setup-python). Values compare on type as well as
    value, so YAML `0` is not `false`.
The seven setup steps are pinned by position as well, in TEST2_SETUP_STEPS
order: the repository checkout is step 1, then the llm-judge checkout, the
venv, setup-python, the install and the two verify steps, each once. The
runner keeps its workspace between jobs, so a step before the repository
checkout would run against whatever an earlier job left there.
The job and the plugin's import path are pinned too. Each violation exits 1
with one line, <step> being `step <n>` (from 1) and the step's name, quoted:
  test2_workflow_scope_refused <key>    skills-ci.yml has a top-level `env:`
                                        or `defaults:`
  test2_job_missing                     no `test-2` job mapping
  test2_job_key_refused <key>           a job key other than `name`,
                                        `needs`, `if`, `runs-on`,
                                        `timeout-minutes`, `env`, `steps`, or
                                        `steps` that is not a list
  test2_job_needs_unpinned              `needs` is not exactly `lint`
  test2_job_env_unpinned                `env` is not exactly
                                        `PYTEST_TIMEOUT: "300"`
  test2_job_timeout_unpinned            `timeout-minutes` is not the integer 30
  test2_step_key_refused <step> <key>   a key outside the step's kind (pytest
                                        steps: name, if, run; uses steps:
                                        name, if, uses, with)
  test2_step_uses_refused <step>        a `uses` step other than the three
                                        pinned ones
  test2_step_if_refused <step>          a pytest step's `if` other than
                                        `${{ !cancelled() }}` (or, on the
                                        vendored ledger's suite alone,
                                        TEST2_LEDGER_SUITE_IF)
  test2_step_run_refused <step>         a step that is neither the pytest
                                        form nor a pinned step
  test2_setup_step_unpinned <step>      step k, for k from 1 to 7, is not
                                        setup step k: missing (then only
                                        `step <k>`), moved, or another step
                                        in its place
  test2_setup_step_extra <step>         a setup step after step 7, moved or
                                        repeated there
  test2_plugin_file_missing <path>      scripts/ci/pytest_timeout_cap.py is
                                        not tracked
  test2_plugin_shadowable <path>        a tracked path Python could import as
                                        `scripts`, `scripts.ci` or the plugin
                                        instead of that file: `scripts.*`,
                                        `scripts/__init__.*`, `scripts/ci.*`,
                                        `scripts/ci/__init__.*`, any other
                                        `scripts/ci/pytest_timeout_cap.*`, or
                                        anything under
                                        `scripts/ci/pytest_timeout_cap/`; or
                                        one Python could import as `pytest`,
                                        `_pytest` or `pluggy` instead of the
                                        installed one (`python -m` puts the
                                        checkout first on sys.path, so the
                                        plugin would never be read): a
                                        top-level entry of that name, or of
                                        that name with an importable suffix
                                        (`.py`, `.pyw`, `.pyc`, `.pyd`, `.so`
                                        or a tagged `.so` or `.pyd`), or
                                        anything under a top-level directory
                                        of that name. All matched ignoring
                                        letter case (a macOS checkout folds
                                        `Scripts/` into `scripts/`), read
                                        from `git ls-files`
The steps' `run` text is never interpreted; any timeout-related input this
grammar cannot vouch for is refused by name rather than read.

The ci profile also holds the partition of the review dispatcher tests
(scripts/tests/test_review_run_loop.py) across three macOS jobs. The jobs are
seeded from constants, never read from the workflow: SHARD_JOBS is `test`
(1/3), `test-review-2` (2/3) and `test-review-3` (3/3), SHARD_N is 3, and
changing either is a reviewed edit here. scripts/ci/pytest_shard.py runs the
shard; this check makes sure every shard job runs it, on the one command
grammar
  bash scripts/ci/run-suite.sh --min-tests <F> -- python3 -m pytest -q
    -p no:cacheprovider -p scripts.ci.pytest_shard --ci-shard <I>/3
    --ci-shard-floor <F> scripts/tests/test_review_run_loop.py
(one line, single spaces) with the two F values equal. For each seeded job,
in order, the first failing rule prints its line and the job's other
command rules are skipped:
  SHARD_MISSING <job> <I>/3      the job is absent, or no enabled step of it
                                 runs scripts/tests/test_review_run_loop.py
  SHARD_SPEC_COUNT <job>         the suite step has not exactly one
                                 `--ci-shard` token and one
                                 `--ci-shard-floor` token, or has any other
                                 token containing `--ci-shard`
                                 (`--ci-shard=1/3`, `--ci-shard-capture`)
  SHARD_BAD_SPEC <job>           the spec is not <I>/3 for that job
  SHARD_COMMAND_GRAMMAR <job>    the command is not the grammar, token for
                                 token (an env prefix, a redirect, `&&`, a
                                 selector such as `-k`, a second line)
  SHARD_FLOOR_MISMATCH <job>     --min-tests differs from --ci-shard-floor
Floors may differ between jobs. Then, whatever the command:
  SHARD_JOB_KEYS <job>           a job key other than name, runs-on, needs,
                                 if, timeout-minutes and steps, or one of
                                 those missing (env, defaults, container,
                                 services, strategy, outputs,
                                 continue-on-error and permissions are all
                                 refused; the gate rule pins `needs`)
  SHARD_STEPS <job>              the steps are not exactly SHARD_SETUP_STEPS
                                 (checkout, host python3), compared on keys
                                 and values, then the suite step with exactly
                                 the keys name, if and run, its name
                                 SHARD_SUITE_STEP_NAME and its if
                                 SHARD_SUITE_STEP_IF; an extra, missing,
                                 reordered or changed step is refused, so no
                                 earlier step can replace the launcher
  SHARD_ALSO_UNSHARDED <job>     any other step, in any job, runs the suite
  SHARD_ENV <key>                the workflow has a top-level env or
                                 defaults, which would reach the shard jobs
  SHARD_INVENTORY                the inventory does not list the suite under
                                 exactly the three seeded jobs
  shard_plugin_file_missing <path>   scripts/ci/pytest_shard.py is not tracked
  shard_plugin_shadowable <path>     a tracked path Python could import as
                                     `scripts`, `scripts.ci` or the plugin
                                     instead of that file (the same rule as
                                     test2_plugin_shadowable, for this
                                     plugin's name)
  shard_launcher_shadowable <path>   a tracked top-level `pytest`, `_pytest`
                                     or `pluggy` module or package, which
                                     `python3 -m pytest` would import from
                                     the checkout instead of the installed one
  shard_pytest_config <path>         a tracked pytest config file
                                     (PYTEST_CONFIG_NAMES: pytest.toml,
                                     .pytest.toml, pytest.ini, .pytest.ini,
                                     pyproject.toml, tox.ini, setup.cfg; any
                                     letter case) in a directory pytest
                                     searches for the suite or for
                                     scripts/tests/test_pytest_shard.py (the
                                     root, scripts/, scripts/tests/); a
                                     config file narrows collection with no
                                     flag on the command, and the plugin's
                                     own tests run without the plugin
The two shadowing rules and the config rule read `git ls-files`. The `test` job keeps its id and
name, so no required check is renamed. scripts/tests/test_pytest_shard.py
(R6) proves at run time that the three shards, as these rules pin them, are
disjoint and together equal the suite's baseline collection.

The suites run in numbered shards are a closed list, SHARDED_SUITES, each
with its shard count: scripts/tests/test_review_run_loop.py (3),
scripts/tests/test_merge_pr.py (2) and scripts/tests/test_roll_land_post_ready.py
(2). A suite not on it runs unsharded and keeps the DUPLICATE rules above.
R6 keeps its own copy of the list, R6_SUITES, and one of its tests holds the
two equal. For each listed suite with count N, every step of
every job that mentions the suite's path in any key or value (a disabled
step included) is one of its shard steps, and:
  PARTITION_COUNT <suite>            not exactly N such steps (a shard step
                                     deleted, or an unsharded run kept beside
                                     the shards)
  PARTITION_STEP_KEYS <suite> <job> step <n>
                                     the step's keys are not exactly name, if
                                     and run (env, shell, working-directory,
                                     continue-on-error, timeout-minutes, id
                                     and uses are all refused)
  PARTITION_STEP_IF <suite> <job> step <n>
                                     its `if` is not exactly
                                     `${{ !cancelled() }}` (a condition that
                                     holds only on a push would skip a shard
                                     on every pull request while its job
                                     stays green)
  PARTITION_COMMAND_GRAMMAR <suite> <job> step <n>
                                     its `run` is not, token for token on
                                     single spaces, the review grammar above
                                     with this suite and an I/N spec (an
                                     `exit 0` line, `|| true`, `-k`,
                                     `--ci-shard=I/N`, a dropped floor)
  PARTITION_BAD_SPEC <suite> <job> step <n>
                                     the spec's N is not the suite's count,
                                     or I is outside 1 to N
  PARTITION_FLOOR_MISMATCH <suite> <job> step <n>
                                     --min-tests differs from --ci-shard-floor
  PARTITION_MISSING <suite> <I>/<N>  no grammatical step runs shard I
  PARTITION_REPEATED <suite> <I>/<N> two or more steps run shard I
  PARTITION_TIER <suite> <job>       a job holding a shard is not `long` in
                                     the inventory (a shard in the cheap
                                     test-portable job, or in an unlisted job)
  PARTITION_JOB_KEYS <suite> <job>   a job holding a shard has a key other
                                     than name, runs-on, needs, if,
                                     timeout-minutes and steps
  PARTITION_INVENTORY <suite>        the inventory does not list the suite
                                     under exactly the jobs holding its shards
The review suite keeps the SHARD_* rules above as well. The inventory line
grammar does not change: a shard's job is marked by `long` on its rows, so a
checker on main still resolves the required jobs from a head's inventory.
For these suites the steps before the shard step and the job's other keys
are not pinned the way the review jobs' are; pytest_shard.py still refuses
PYTEST_ADDOPTS, PYTEST_PLUGINS and pytest config files at run time.

Vendored suites. A third inventory line kind, `vendored<TAB><path>  # reason`,
marks a pin member whose suite runs upstream instead of here. The descriptor
and suite record, not the reason, select the pin and execution home.
Transfer requires both drift steps for that pin. The line
grammar is scripts/ci/suite_exemptions.py's (a malformed or repeated line is
BAD_EXEMPTION or DUPLICATE_EXEMPTION). Discovery (--run-discovered), the lanes
ownership and recipe rules and the two skills directory runs all read one set,
the union of both inventories' vendored rows, and no job may run a vendored
file: the lanes job leaves it out and its ownership count is zero, discovery
skips it, and a recipe directory run names it with `--ignore=`. Without
--no-orphans each of these is a line:
  VENDORED_CROSS_INVENTORY <path>    vendored in both inventories
  VENDORED_CONFLICT <path>           vendored and also a suite row, or an
                                     exempt or known-orphan line in the other
                                     inventory
  VENDORED_PIN                       missing or refused pin or part controls
  VENDORED_STATE                     suite state disagrees with the rows
  VENDORED_ABSENT <path>             not a tracked regular file
  VENDORED_NOT_PINNED <path>         not a member of any active pin
  VENDORED_NOT_A_TEST <path>         a pin member that is not test-shaped
  VENDORED_PINNED_EXEMPTION <path>   a known-orphan or exempt line on a
                                     pin member; the exempt lines
                                     scripts/tests/test-lane-launch.sh proves
                                     today (PINNED_EXEMPT_BEFORE_CUTOVER) stand
                                     only on lanes before its transfer
and for each transfer separately, across both inventories:
  VENDORED_DRIFT_STEP                skills-ci.yml job `lint` does not carry
                                     each of the part's drift steps exactly
                                     once and exactly as pinned apart from
                                     its name, the job has a key outside
                                     DRIFT_JOB_KEYS (an `if`,
                                     `continue-on-error`, `needs`, `strategy`,
                                     `env`, `defaults`), or the workflow has a
                                     top-level `env` or `defaults`. Read from
                                     the parsed YAML: structure only, never
                                     proof that the steps passed.
  VENDORED_SET <path>                a pinned test that is not vendored: the
                                     vendored set is every test of that pin or none,
                                     so a partial transfer is refused
  VENDORED_RUN <path>                a step of either workflow (a disabled one
                                     included) may still run it: a key or
                                     value of the step names the path; a word
                                     of a run line names it (also as `./path`,
                                     under an expanded prefix, by a tail a
                                     `cd` could make relative, as a dotted
                                     module set apart from its `-m`, by a
                                     glob as Python's fnmatch reads it, or by
                                     a `{...}` group); a listed pytest form is
                                     given the root (as `.`, or behind `..`
                                     or an expansion), a folder above it, the
                                     file or a node id in it; a runner is
                                     named off the listed forms (below); a
                                     recipe directory run lacks its
                                     `--ignore=`; or test-lib.sh runs it
The VENDORED_RUN claim is narrow: it is a guard against accidental runs.
While a vendored row exists, it is
written to refuse any line in ci.yml or skills-ci.yml that names a test
runner and is not one of the listed forms, and any listed form whose paths
cover a vendored file. A key or string names a test runner
when, lowercased and with backslash-newline, `'`, `"` and `\\` deleted, it
holds pytest, py.test or unittest anywhere, with no word boundary (so
pytest_shard and pytest.skip count). The checker walks the
parsed YAML of both workflows: top-level `env` and `defaults`, and
everything under `jobs`, keys included. A key or string
that names a runner may stand only as a job or step `name`, as the
PYTEST_TIMEOUT key of the job env of ci.yml `lanes` or skills-ci.yml
`test-2`, or in a step's `run`; anywhere else it is a VENDORED_RUN line for
every vendored file. A step whose run names a runner may not set `shell`,
`container` or `defaults`, nor may its job, nor may its workflow set
`defaults`. A comment line ends at its newline even when it ends in a
backslash. Other lines join across backslash-newline pairs. Leading and
trailing spaces and tabs are stripped. Each line that names a runner must fully
match one form of RUNNER_LINES, on its raw text, or it is a VENDORED_RUN
line for every vendored file. The forms are today's and no more:
  bash scripts/ci/run-suite.sh --min-tests N -- python3 -m pytest -q
      -p no:cacheprovider [-p scripts.ci.pytest_shard --ci-shard I/N
      --ci-shard-floor F] PATH...
  python|python3 [-B] -m pytest [-q -p no:cacheprovider
      | -p scripts.ci.pytest_timeout_cap [-q]] PATH... [-q] [-ra], where a
      PATH may also start with the literal `.github/`
  "$RUNNER_TEMP/lanes-ci-venv/bin/python" -m pytest
      -p scripts.ci.pytest_timeout_cap PATH... -q -ra
  INTERPRETER -m pip install PKG... [-r PATH], with INTERPRETER one of the
      literals in PIP_INTERPRETERS
  one of the three literal lines in RUNNER_LITERALS, or a line starting
      with `#` (taken as a comment)
N, I and F are digits, a PATH is [A-Za-z0-9_][A-Za-z0-9_./-]* and a PKG
[A-Za-z0-9_][A-Za-z0-9_.-]*: no shell metacharacter, so the match itself
parses nothing.
Each PATH of a pytest form goes through the coverage rule above,
and a pytest form needs at least one. Every run line that does not start
with `#` is also split into words (`'`, `"` and `\\` deleted, each `{...}`
group replaced by `*`, then split on whitespace and `;|&()<>=,`), and a word
that names a vendored file, or a dotted word with no `/` read as a module's
file, is a VENDORED_RUN line.
The two directory runs are a closed list, DIRECTORY_RUNS: skills-ci.yml
`test-2` running skills/_lib/tests under the timeout cap, and `test` running
skills/orchestrate/tests. When the skills inventory lists one of these
directories, under any job:
  DIRECTORY_RUN_GRAMMAR              it is listed under a job other than its
                                     recipe's, the job is missing, not exactly
                                     one step of the job names the directory,
                                     that step's keys are not exactly name, if
                                     (`${{ !cancelled() }}`) and run, or its
                                     run is not `<prefix> <directory>
                                     [--ignore=<file>]... -q -ra` on single
                                     spaces, each file a normalized pytest
                                     file under the directory, once
  DIRECTORY_RUN_EXCLUSIONS           the --ignore= files are not exactly the
                                     vendored files under the directory
  DIRECTORY_RUN_NARROWED             a workflow or job `env` (test-2's pinned
                                     PYTEST_TIMEOUT aside) or `defaults`; a
                                     tracked pytest config file where pytest
                                     looks for one; or a tracked conftest.py at,
                                     above or below the directory whose text
                                     names a collection hook or option
                                     (COLLECTION_HOOK_WORDS: a lexical
                                     tripwire, so code a conftest loads at run
                                     time stays a review boundary)
and the `test` job holds test-2's closed step grammar with its own install
step (TEST_SETUP_STEPS, no timeout plugin): test_job_key_refused,
test_setup_step_unpinned, test_setup_step_extra, test_step_key_refused,
test_step_if_refused and test_step_run_refused, read as their test2_ twins.
The test-2 grammar admits its recipe step's `--ignore=` form and nothing else
new. One named exception stands outside the checker's sight:
scripts/tests/test_install_lanes.py runs two pinned tests against an installed
export, not this tree, and the vendored set does not leave them out.
With --no-orphans only the profile's own vendored rows are read, and no
VENDORED_ line is checked.

Exit 2 also when `git ls-files` fails, since orphan detection and the shard
plugin's shadowing rules cannot run.

Scope. The checker reads tracked files, as CI checks them out. A cross-job
DUPLICATE is one identical command in two jobs, since a different command can
be a different pass (test-launch-seat.sh --nested-probe-only). VENDORED_RUN
reads the text of ci.yml and skills-ci.yml. Review reads what a new or changed
workflow line, conftest, wrapper script or test does when it runs.

Usage: check-suite-inventory.py [--profile ci|skills] [--workflow FILE]
                                [--inventory FILE] [--root DIR]
"""
import argparse
import ast
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import runpy
import shlex
import subprocess
import sys
from collections import Counter, namedtuple
from pathlib import Path

try:
    import yaml
except ImportError:
    # No fallback parser: the old line-based reader missed job keys written
    # after `steps:` and folded `run: >` blocks, so falling back would reopen
    # those bypasses. Refuse instead, with a name a CI log reader can act on.
    sys.stderr.write(
        "suite inventory: ERROR: PyYAML is required to parse the workflow "
        "(python -m pip install pyyaml); refusing to check without it\n")
    sys.exit(2)

from suite_exemptions import normalized_rel, parse_exemptions, parse_states

SUITE = re.compile(r"(?<![\w./-])((?:[\w.-]+/)*test[-_][\w.-]*\.(?:sh|py))(?![\w.-])")
DISABLED = re.compile(r"^(?:false|\$\{\{\s*false\s*\}\})$")
CHECK_COMMAND = "python3 scripts/ci/check-suite-inventory.py"
SKILLS_CHECK_COMMAND = "python3 scripts/ci/check-suite-inventory.py --profile skills"
SKILLS_WORKFLOW = ".github/workflows/skills-ci.yml"
SKILLS_INVENTORY = ".github/skills-suite-inventory.txt"
# The one job-level gate every long ci.yml job carries, compared byte for
# byte. The inventory owns which jobs are long; runner labels do not. Each
# long job also carries `needs: main-tree-proof` (PROOF_JOB): the gate skips
# it on a push to main only when that job proved the pushed tree already
# passed the long tier (skip_long 'true'), and still runs it when that job
# failed (`!cancelled()`) or wrote nothing (`!= 'true'`).
LONG_JOB_IF = ("${{ !cancelled() && needs.main-tree-proof.outputs.skip_long != 'true' && "
               "(github.event_name == 'push' || github.event.action == 'ready_for_review' || "
               "contains(github.event.pull_request.labels.*.name, 'ci:full')) }}")
RETIRED_DRAFT_IF = "${{ github.event_name == 'push' || github.event.pull_request.draft == false }}"
SKILLS_LONG_JOB_IF = "${{ !cancelled() && needs.lint.outputs.run_tests != 'false' }}"
SKILLS_INSTALL_JOB_IF = "${{ !cancelled() && (needs.lint.outputs.run_tests != 'false' || (needs.lint.outputs.admitted == 'true' && needs.lint.outputs.install_surface != 'false')) }}"
# ci.yml's main tree proof job (scripts/ci/main_tree_proof.py): the one
# `needs` a long job carries, the job's display name and outputs, and its
# marker step's name prefix and `if:`, each compared exactly.
PROOF_JOB = "main-tree-proof"
PROOF_JOB_NAME = "main tree proof"
PROOF_JOB_OUTPUTS = {"skip_long": "${{ steps.decide.outputs.skip_long }}"}
MARKER_STEP_PREFIX = "Main tree proof:"
MARKER_STEP_IF = "${{ steps.decide.outputs.skip_long == 'true' }}"
# The tested base record (scripts/ci/main_tree_proof.py --record), pinned
# whole and as the job's last two steps, record first. On a pull_request run
# `record` writes the test merge commit's base, head and pr, or nothing, and
# the next step's name carries them; the main tree proof of a later push
# reads that name from the same run's job list.
RECORD_STEP = {
    "name": "Record the tested merge commit (pull request only)",
    "id": "record",
    "if": "${{ github.event_name == 'pull_request' }}",
    "continue-on-error": True,
    "run": "python3 scripts/ci/main_tree_proof.py --record",
}
TESTED_BASE_STEP_PREFIX = "Main tree proof tested base "
TESTED_BASE_STEP = {
    "name": ("Main tree proof tested base ${{ steps.record.outputs.base }} "
             "head ${{ steps.record.outputs.head }} pr ${{ steps.record.outputs.pr }}"),
    "if": ("${{ steps.record.outputs.base != '' && steps.record.outputs.head != '' "
           "&& steps.record.outputs.pr != '' }}"),
    "run": ("echo \"This step's name records the tested merge commit's base and head "
            "and the pull request number.\""),
}
# The heavy portable shards of ci.yml: the only jobs whose `runs-on` reads
# the repository variable SKILLS_CI_HEAVY_RUNNER, between SKILLS_CI_RUNNER
# and SKILLS_CI_LINUX_RUNNER of the shared chain every other routed job uses.
HEAVY_SHARD_JOBS = ("test-portable", "test-portable-2", "test-portable-3",
                    "test-portable-4", "test-portable-5", "test-portable-6")
# The one `runs-on` expression (inside `${{ }}`, surrounding whitespace
# trimmed) a heavy shard may have, byte for byte.
HEAVY_SHARD_EXPR = ("fromJSON(vars.SKILLS_CI_RUNNER || vars.SKILLS_CI_HEAVY_RUNNER"
                    " || vars.SKILLS_CI_LINUX_RUNNER || "
                    "'[\"self-hosted\",\"macos\",\"studio\"]')")
# The shared chain `layers` routes through: the exact text
# of their `runs-on` expression (inside `${{ }}`, whitespace trimmed).
SHARED_CHAIN_EXPR = ("fromJSON(vars.SKILLS_CI_RUNNER || "
                     "vars.SKILLS_CI_LINUX_RUNNER || "
                     "'[\"self-hosted\",\"macos\",\"studio\"]')")
# The literal label list every macOS job has, items and order exact.
MACOS_RUNS_ON = ["self-hosted", "macos", "studio"]
# The runs-on allowlist: every ci.yml job id mapped to the one `runs-on`
# value it may have. The three values are the heavy chain, the shared chain
# and the macOS list; a job absent from the map is refused, so a new job
# means editing this map. Compared on text and structure, never evaluated.
RUNS_ON_ALLOWLIST = {
    "main-tree-proof": SHARED_CHAIN_EXPR,
    "layers": SHARED_CHAIN_EXPR,
    "test-portable": HEAVY_SHARD_EXPR,
    "test-portable-2": HEAVY_SHARD_EXPR,
    "test-portable-3": HEAVY_SHARD_EXPR,
    "test-portable-4": HEAVY_SHARD_EXPR,
    "test-portable-5": HEAVY_SHARD_EXPR,
    "test-portable-6": HEAVY_SHARD_EXPR,
    "test": MACOS_RUNS_ON,
    "lanes": MACOS_RUNS_ON,
    "test-review-2": MACOS_RUNS_ON,
    "test-review-3": MACOS_RUNS_ON,
    "test-2": MACOS_RUNS_ON,
    "test-launch-seat": MACOS_RUNS_ON,
    "test-launch-seat-2": MACOS_RUNS_ON,
    "test-launch-seat-3": MACOS_RUNS_ON,
    "test-launch-seat-nested": MACOS_RUNS_ON,
}
# skills-ci.yml's heavy shard: "skills test suites (2)" reads
# SKILLS_CI_HEAVY_RUNNER on the same chain as ci.yml's heavy shards, and no
# other skills-ci.yml job may.
SKILLS_HEAVY_SHARD_JOBS = ("test-2",)
# The fixed ephemeral-container labels `clean-account` uses, items and order
# exact.
EPHEMERAL_RUNS_ON = ["self-hosted", "linux", "ephemeral"]
# The runs-on allowlist for skills-ci.yml, same rules as RUNS_ON_ALLOWLIST.
SKILLS_RUNS_ON_ALLOWLIST = {
    "lint": SHARED_CHAIN_EXPR,
    "skills-upstream": SHARED_CHAIN_EXPR,
    "clean-account": EPHEMERAL_RUNS_ON,
    "install-export-smokes": MACOS_RUNS_ON,
    "test": SHARED_CHAIN_EXPR,
    "test-2": HEAVY_SHARD_EXPR,
    "test-3": SHARED_CHAIN_EXPR,
}
# Every `vars[` in a `runs-on`, and the one shape of index that is accepted:
# a single quoted literal name. Anything else (a function call, a context, a
# concatenation, an unquoted token) could build the heavy variable's name.
VARS_INDEX = re.compile(r"vars\s*\[", re.IGNORECASE)
VARS_LITERAL_INDEX = re.compile(
    r'vars\s*\[\s*(["\'])[A-Za-z_][A-Za-z0-9_]*\1\s*\]', re.IGNORECASE)
NESTED = re.compile(r'python3 "\$HERE/(test-[\w.-]+\.py)"')
NESTED_HOST = "launchd-kit/test-lib.sh"
NESTED_DIR = "launchd-kit"
# Standalone executable guards with their own assertions, counted as suites so
# a lane cannot drop one without the inventory going red. No workflow runs
# one today.
GUARD_SCRIPTS: set[str] = set()
# Every tracked file shaped like a test is a suite candidate (git pathspec
# globs; `**/` also matches the repository root).
TEST_PATHSPECS = (
    ":(glob)**/test_*.py",
    ":(glob)**/Test_*.py",
    ":(glob)**/*_test.py",
    ":(glob)**/test-*.sh",
    ":(glob)**/test_*.sh",
    ":(glob)**/test-*.py",
    ":(glob)**/run-tests.sh",
)
# What pytest collects when a listed directory is run.
PYTEST_FILE = re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$")
RUN_SUITE = ["bash", "scripts/ci/run-suite.sh"]
OTHER_INVENTORY = {
    "ci": "scripts/ci/suite-inventory.txt",
    "skills": ".github/skills-suite-inventory.txt",
}
ENV_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
REDIRECT = re.compile(r"^[0-9]*[<>]")

Step = namedtuple(
    "Step",
    "job enabled command step_if job_if continue_on_error job_continue_on_error")

# A GitHub expression value this checker cannot fold to a constant.
class _Unknown:
    def __repr__(self):
        return "UNKNOWN"


UNKNOWN = _Unknown()


class _KnownTruth:
    """An unresolved value whose truthiness alone is known.

    `x && false` is falsy and `x || true` is truthy whatever `x` holds, but
    the value itself could be `x`. Comparing such a value stays UNKNOWN.
    """

    def __init__(self, truth):
        self.truth = truth

    def __repr__(self):
        return f"KnownTruth({self.truth})"


def strip_yaml_value(raw):
    """Drop a trailing unquoted YAML comment and one layer of matching quotes."""
    if raw is None:
        return ""
    text = raw.strip()
    if " #" in text:
        text = text.split(" #", 1)[0].rstrip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1].strip()
    return text


def _tokenize_gha(expr):
    tokens = []
    i, n = 0, len(expr)
    ops = ("==", "!=", "<=", ">=", "&&", "||")
    while i < n:
        c = expr[i]
        if c.isspace():
            i += 1
            continue
        if c in "'\"":
            quote = c
            i += 1
            buf = []
            while i < n and expr[i] != quote:
                if expr[i] == "\\" and i + 1 < n:
                    buf.append(expr[i + 1])
                    i += 2
                    continue
                buf.append(expr[i])
                i += 1
            if i >= n:
                raise ValueError("unterminated string")
            i += 1
            tokens.append(("str", "".join(buf)))
            continue
        matched = False
        for op in ops:
            if expr.startswith(op, i):
                tokens.append(("op", op))
                i += len(op)
                matched = True
                break
        if matched:
            continue
        if c in "!().,<>":
            tokens.append(("op", c))
            i += 1
            continue
        if c.isdigit() or (c == "-" and i + 1 < n and expr[i + 1].isdigit()):
            j = i + 1
            while j < n and (expr[j].isdigit() or expr[j] == "."):
                j += 1
            tokens.append(("num", expr[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (expr[j].isalnum() or expr[j] in "_-"):
                j += 1
            tokens.append(("word", expr[i:j]))
            i = j
            continue
        raise ValueError(f"unexpected {c!r}")
    tokens.append(("eof", None))
    return tokens


def _truthy(value):
    """GitHub expression truthiness of a folded value: True, False, or UNKNOWN.

    `false`, `0`, `-0`, `''`, `null` and `NaN` are falsy; every other
    constant is truthy. A value this checker could not fold stays UNKNOWN.
    """
    if value is UNKNOWN:
        return UNKNOWN
    if isinstance(value, _KnownTruth):
        return value.truth
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return not (value == 0 or value != value)
    if isinstance(value, str):
        return value != ""
    return UNKNOWN


def _fold_and(left, right):
    # `&&` yields the first falsy operand, else the last one.
    left_truth = _truthy(left)
    if left_truth is False:
        return left
    if left_truth is True:
        return right
    if _truthy(right) is False:
        # Either the unknown left is falsy or the result is `right`: falsy.
        return _KnownTruth(False)
    return UNKNOWN


def _fold_or(left, right):
    # `||` yields the first truthy operand, else the last one.
    left_truth = _truthy(left)
    if left_truth is True:
        return left
    if left_truth is False:
        return right
    if _truthy(right) is True:
        # Either the unknown left is truthy or the result is `right`: truthy.
        return _KnownTruth(True)
    return UNKNOWN


def _fold_not(value):
    truth = _truthy(value)
    if truth is UNKNOWN:
        return UNKNOWN
    return not truth


def _is_literal(value):
    return value is None or isinstance(value, (bool, int, float, str))


_JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_NUMBER_WORDS = {"infinity", "+infinity", "-infinity", "nan"}


def _to_number(value):
    """Coerce a literal to a number for a mixed-type comparison, or UNKNOWN."""
    if value is None or value is False:
        return 0
    if value is True:
        return 1
    if isinstance(value, (int, float)):
        return value
    if value == "":
        return 0
    if _JSON_NUMBER.fullmatch(value):
        return float(value)
    if value.strip() == "" or value.strip().lower() in _NUMBER_WORDS:
        # Whitespace and the IEEE words: the runner's parser may read these
        # as numbers, so leave them unresolved.
        return UNKNOWN
    if any(ch.isdigit() for ch in value):
        # Digits outside strict JSON form (`+1`, `0x10`, ` 1`, `1,000`) may
        # still parse; leave them unresolved.
        return UNKNOWN
    return float("nan")


def _fold_case(text):
    """Fold case for a string comparison the way GitHub Actions does.

    Actions ignores case per character by ordinal, so a character whose
    uppercase is longer than one character stays itself. Python's full case
    mapping instead folds 'ß' to 'SS', which would make 'ß' == 'ss' true.
    """
    return "".join(
        c.upper() if len(c.upper()) == 1 else c for c in text)


def _fold_cmp(op, left, right):
    """Fold a comparison of two literals the way GitHub Actions evaluates it.

    Rules from GitHub Docs, "Evaluate expressions in workflows and actions",
    section Operators:

    - Equality is loose. When the operand types differ, both operands are
      coerced to numbers:

          null            -> 0
          true / false    -> 1 / 0
          number          -> itself
          ''              -> 0
          string          -> parsed as a JSON number, otherwise NaN

    - NaN is unequal to everything, itself included, and is neither greater
      nor less than anything.
    - Strings compare case-insensitively per character (`'A' == 'a'`, but
      'ß' == 'ss' is false, since 'ß' stays itself).
    - Booleans order `false < true`; `null == null`, but `null < null` is false.
    - `!=` is the negation of `==`; `<=` and `>=` are `==` or the strict form.

    An operand that is not a literal (a context lookup, an unresolved call,
    an object or array) leaves the result UNKNOWN, as does a string whose
    numeric reading is uncertain.
    """
    if not (_is_literal(left) and _is_literal(right)):
        return UNKNOWN
    if op not in {"==", "!=", "<", ">", "<=", ">="}:
        return UNKNOWN
    if isinstance(left, str) and isinstance(right, str):
        left, right = _fold_case(left), _fold_case(right)
    elif isinstance(left, bool) and isinstance(right, bool):
        left, right = int(left), int(right)
    elif left is None and right is None:
        left, right = 0, 0
    else:
        left, right = _to_number(left), _to_number(right)
        if left is UNKNOWN or right is UNKNOWN:
            return UNKNOWN
    equal = left == right  # NaN == NaN is False, as in Actions
    if op == "==":
        return equal
    if op == "!=":
        return not equal
    less = left < right
    greater = left > right
    if op == "<":
        return less
    if op == ">":
        return greater
    if op == "<=":
        return equal or less
    return equal or greater


def _eval_call(name, args):
    if name == "always" and not args:
        return True
    if name in {"success", "failure", "cancelled", "hashFiles"}:
        return UNKNOWN
    if name == "fromJSON" and len(args) == 1 and isinstance(args[0], str):
        try:
            val = json.loads(args[0])
        except json.JSONDecodeError:
            return UNKNOWN
        if val is None or isinstance(val, (bool, int, float, str)):
            return val
        return UNKNOWN
    if name == "contains" and len(args) == 2 and isinstance(args[0], str) and isinstance(args[1], str):
        return args[1] in args[0]
    if name == "startsWith" and len(args) == 2 and isinstance(args[0], str) and isinstance(args[1], str):
        return args[0].startswith(args[1])
    if name == "endsWith" and len(args) == 2 and isinstance(args[0], str) and isinstance(args[1], str):
        return args[0].endswith(args[1])
    if name == "format" and args and isinstance(args[0], str) and all(_is_literal(a) for a in args):
        out = args[0]
        for i, arg in enumerate(args[1:]):
            if arg is True:
                repl = "true"
            elif arg is False:
                repl = "false"
            elif arg is None:
                repl = "null"
            else:
                repl = str(arg)
            out = out.replace("{" + str(i) + "}", repl)
        return out
    return UNKNOWN


class _GhaParser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def pop(self):
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def parse(self):
        value = self._or()
        if self.peek()[0] != "eof":
            raise ValueError("trailing input")
        return value

    def _or(self):
        value = self._and()
        while self.peek() == ("op", "||"):
            self.pop()
            value = _fold_or(value, self._and())
        return value

    def _and(self):
        value = self._cmp()
        while self.peek() == ("op", "&&"):
            self.pop()
            value = _fold_and(value, self._cmp())
        return value

    # Actions precedence, loosest to tightest: `||`, `&&`, the comparison
    # operators, unary `!`, then primaries. `!` binds tighter than a
    # comparison, so `!1 == 2` is `(!1) == 2`, which is `false == 2`, which
    # is never true. Comparisons stay non-chaining: a second operator is
    # trailing input.
    def _not(self):
        if self.peek() == ("op", "!"):
            self.pop()
            return _fold_not(self._not())
        return self._primary()

    def _cmp(self):
        value = self._not()
        op = self.peek()
        if op[0] == "op" and op[1] in {"==", "!=", "<", ">", "<=", ">="}:
            self.pop()
            return _fold_cmp(op[1], value, self._not())
        return value

    def _primary(self):
        kind, value = self.peek()
        if kind == "op" and value == "(":
            self.pop()
            inner = self._or()
            if self.peek() != ("op", ")"):
                raise ValueError("expected )")
            self.pop()
            return inner
        if kind == "str":
            self.pop()
            return value
        if kind == "num":
            self.pop()
            return float(value) if "." in value else int(value)
        if kind == "word":
            self.pop()
            if value == "true":
                return True
            if value == "false":
                return False
            if value == "null":
                return None
            while self.peek() == ("op", "."):
                self.pop()
                if self.peek()[0] != "word":
                    raise ValueError("expected property")
                self.pop()
                value = None  # a context path is not a constant
            if self.peek() == ("op", "("):
                self.pop()
                args = []
                if self.peek() != ("op", ")"):
                    args.append(self._or())
                    while self.peek() == ("op", ","):
                        self.pop()
                        args.append(self._or())
                if self.peek() != ("op", ")"):
                    raise ValueError("expected )")
                self.pop()
                if value is None:
                    return UNKNOWN
                return _eval_call(value, args)
            return UNKNOWN
        raise ValueError("expected expression")


def eval_gha(expr):
    """Fold a GitHub Actions expression to True, False, or UNKNOWN."""
    return _GhaParser(_tokenize_gha(expr)).parse()


def if_never_true(raw):
    """True when an `if:` value is constantly false, so the step or job never runs.

    Treats GitHub-expression falsy constants (`false`, `0`, `''`, `null`) as
    never true, in both `${{ ... }}` and bare forms. A bare non-expression
    value that is `''` or `0` is the same: GitHub skips the step or job.
    """
    if raw is None:
        return False
    text = strip_yaml_value(raw)
    if not text:
        # Bare `if:` (no value) or `if: ''` → GitHub evaluates the empty
        # expression to false and skips the step or job.
        return True
    if DISABLED.fullmatch(text):
        return True
    if text == "true":
        return False
    expr = text
    if text.startswith("${{") and text.endswith("}}"):
        expr = text[3:-2].strip()
    elif "${{" in text:
        return False
    elif not any(ch in text for ch in "()!=&|"):
        # Bare scalar without operators: `0`, `''`, `null` are all falsy in
        # GitHub expressions and skip the step or job; anything else (a
        # context lookup, a function call written without parens because we
        # already filtered them) is left to the parser.
        if text in {"null"} or text == "0" or text == "":
            return True
        return False
    try:
        value = eval_gha(expr)
    except ValueError:
        return False
    return _truthy(value) is False


def continue_on_error_neuters(raw):
    """A present continue-on-error neuters unless it is constantly false."""
    if raw is None:
        return False
    text = strip_yaml_value(raw)
    if text.lower() == "false" or if_never_true(text):
        return False
    return True


def _yaml_value_to_text(value):
    """Coerce a YAML scalar (bool/int/None/str) into the text form GitHub sees.

    Returns None when the YAML key is missing, so the caller can distinguish
    "no `if:` was set" (step always runs) from an explicit empty value
    (`if: ''`, which GitHub evaluates to false and skips the step).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return str(value)


class _StrictUniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that raises on duplicate keys.

    PyYAML's default mapping constructor silently overwrites a duplicate key
    with the last value, which would hide one of two `run:` lines on a step
    or one of two job `if:` values. The check refuses such a workflow.
    """


def _construct_unique_mapping(loader, node):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key: {key!r}", key_node.start_mark)
        mapping[key] = loader.construct_object(value_node)
    return mapping


_StrictUniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)


class WorkflowError(Exception):
    """The workflow cannot be read, so the check cannot vouch for it."""


def _parse_jobs_from_yaml(text):
    """Return [(job_name, job_dict), ...] from the workflow's `jobs:` block.

    Raises WorkflowError when the YAML is unparseable, repeats a key, or has
    no `jobs:` mapping. There is deliberately no fallback parser: any reader
    that sees less than PyYAML does reopens the bypasses this check refuses.
    """
    try:
        data = yaml.load(text, Loader=_StrictUniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise WorkflowError(f"workflow is not valid YAML: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        raise WorkflowError("workflow has no `jobs:` mapping")
    return list(data["jobs"].items())


def workflow_steps(text):
    """Yield Step for each named workflow step.

    Parses the workflow as YAML so job-level keys (`if:`,
    `continue-on-error:`) are seen regardless of where they sit relative to
    `steps:`, and so a folded `run: >` block is read as the single command
    Actions executes (a literal `run: |` block keeps its newline-separated
    lines). A step is disabled when its own `if:` or its job's `if:` is never
    true, including a non-literal expression such as `${{ 1 == 0 }}` and a
    job-level `if: ${{ false }}`. `continue-on-error` is recorded and does not
    disable the step: the command still runs, it just cannot fail the job.
    """
    parsed = _parse_jobs_from_yaml(text)
    emitted = []
    for job_name, job in parsed:
        if not isinstance(job, dict):
            continue
        job_if = _yaml_value_to_text(job.get("if"))
        job_coe = _yaml_value_to_text(job.get("continue-on-error"))
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            step_if = _yaml_value_to_text(step.get("if"))
            step_coe = _yaml_value_to_text(step.get("continue-on-error"))
            run = step.get("run")
            command = run if isinstance(run, str) else ""
            emitted.append(Step(
                job_name,
                not if_never_true(job_if) and not if_never_true(step_if),
                command,
                step_if,
                job_if,
                step_coe,
                job_coe,
            ))
    return emitted


def shell_segments(line):
    """Split one shell line into (operator, argv) segments.

    The operator is the separator that preceded the segment (`||`, `|`, ...),
    or None for the first segment. An empty line yields one empty segment.
    """
    lexer = shlex.shlex(line, posix=True, punctuation_chars="|&;")
    lexer.whitespace_split = True
    lexer.commenters = "#"
    segments, parts, op = [], [], None
    for token in lexer:
        if token in {"|", "||", "&", "&&", ";"}:
            segments.append((op, parts))
            parts, op = [], token
        else:
            parts.append(token)
    segments.append((op, parts))
    return segments


def _strip_shell_comment(line):
    """The line with a trailing shell comment removed.

    A `#` that begins a token starts a comment, unless it sits inside quotes.
    """
    quote = None
    for i, ch in enumerate(line):
        if quote is not None:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def logical_shell_lines(command):
    """Shell lines of a run block, joining backslash continuations.

    A YAML block-scalar marker captured off `run: |` is not a shell line.
    A line ending in `||` or `&&` (outside a comment) also continues onto
    the next line: bash reads the newline as part of the unfinished list,
    so `suite ||` followed by `true` is one command that cannot fail.
    """
    lines, buf = [], None
    for raw in command.splitlines():
        stripped = raw.strip()
        if buf is not None and buf.endswith("\\"):
            buf = buf[:-1].rstrip() + " " + stripped
            continue
        if buf is not None:
            head = _strip_shell_comment(buf).rstrip()
            if head.endswith(("||", "&&")):
                buf = head + " " + stripped
                continue
            lines.append(buf)
        buf = None if stripped in {"|", "|-", ">", ">-", ""} else stripped
    if buf is not None:
        lines.append(buf)
    return lines


def iter_shell_commands(command):
    """Yield (segment_argvs, follower) for each `||` / `&&` / `;` command.

    `follower` is the `(op, argv)` of the next command, or None. `|` stays
    inside the command so `suite | tee || true` is one swallowed pipeline.
    """
    for line in logical_shell_lines(command):
        segments = shell_segments(line)
        i = 0
        while i < len(segments):
            group = []
            j = i
            while j < len(segments):
                op, parts = segments[j]
                if j > i and op in {"||", "&&", ";"}:
                    break
                group.append(parts)
                j += 1
            follower = segments[j] if j < len(segments) else None
            yield group, follower
            i = j if j > i else i + 1


def is_suite_target(arg: str) -> bool:
    """A suite path: a test[-_]….{sh,py} file, or a pytest directory.

    skills-ci points pytest at whole `tests` directories
    (`python -m pytest skills/orchestrate/tests -q -ra`), which the file-name
    regex cannot see, so a directory named `tests` counts too.
    """
    if SUITE.fullmatch(arg):
        return True
    return bool(re.fullmatch(r"(?:[\w.-]+/)*tests", arg))


def strip_leading_assignments(parts):
    """Drop shell environment assignments, including `VAR=$(cmd args)`."""
    parts = list(parts)
    while parts and ENV_ASSIGN.match(parts[0]):
        token = parts.pop(0)
        depth = token.count("$(") - token.count(")")
        while depth > 0 and parts:
            token = parts.pop(0)
            depth += token.count("$(") - token.count(")")
    return parts


def unwrap_runner(parts):
    """Drop a `run-suite.sh --` wrapper so the inner command is visible."""
    if parts[:2] == ["bash", "scripts/ci/run-suite.sh"]:
        if "--" not in parts:
            return []
        return parts[parts.index("--") + 1:]
    return parts


def is_pytest(parts):
    runner = parts[0] if parts else None
    if runner not in {"python3", "python", LANES_INTERPRETER} or "-m" not in parts:
        return False
    at = parts.index("-m")
    return parts[at + 1:at + 2] == ["pytest"]


def invoked_suites(parts, root=None):
    """Find suite paths passed to a runner, including through run-suite.sh.

    For `python`/`python3 -m pytest`, the arguments after `pytest` are the
    pytest targets (flags and their values never match a suite path). For a
    bare interpreter run, the argument after the interpreter is the script.
    """
    parts = unwrap_runner(strip_leading_assignments(parts))
    if not parts:
        return []
    runner = parts[0]
    if runner not in {"python3", "python", LANES_INTERPRETER, "bash", "sh", "node"}:
        return []
    if is_pytest(parts):
        return [arg for arg in parts[parts.index("-m") + 2:]
                if not arg.startswith("-") and (
                    is_suite_target(arg) or root is not None and
                    (root / arg).is_dir())]
    return [arg for arg in parts[1:]
            if SUITE.fullmatch(arg) or arg in GUARD_SCRIPTS]


def command_suites(command):
    found = []
    for line in logical_shell_lines(command):
        for _op, parts in shell_segments(line):
            found.extend(invoked_suites(parts))
    return found


def is_true_command(parts):
    """The shell command `true`, ignoring leading assignments and redirects."""
    rest = [part for part in strip_leading_assignments(parts)
            if not REDIRECT.match(part)]
    return rest == ["true"]


def or_true_suites(command):
    """Suite paths whose command is followed by `|| true`."""
    found = []
    for group, follower in iter_shell_commands(command):
        if follower and follower[0] == "||" and is_true_command(follower[1]):
            for parts in group:
                found.extend(invoked_suites(parts))
    return found


def pytest_k_expression(parts):
    """The last pytest `-k` expression on this command, or None."""
    parts = unwrap_runner(parts)
    if not is_pytest(parts):
        return None
    args = parts[parts.index("-m") + 2:]
    expr = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "-k" and i + 1 < len(args):
            expr = args[i + 1]
            i += 2
            continue
        if arg.startswith("-k=") and len(arg) > 3:
            expr = arg[3:]
        i += 1
    return expr


def k_filtered_suites(command):
    """Suite paths invoked under a pytest `-k` filter.

    `-k nothing` is the named neutering; any other `-k` is the same filter
    and is refused too, so a different keyword cannot slip past.
    """
    found = []
    for group, _follower in iter_shell_commands(command):
        for parts in group:
            expr = pytest_k_expression(parts)
            if expr is not None:
                found.extend((path, expr) for path in invoked_suites(parts))
    return found


def neutering_problems(text, check_job, check_command):
    """Problems for suites that still look present but cannot fail the job."""
    problems = []
    steps = workflow_steps(text)
    reported_jobs = set()
    for step in steps:
        if step.job in reported_jobs or not if_never_true(step.job_if):
            continue
        job_steps = [item for item in steps if item.job == step.job]
        has_suite = any(command_suites(item.command) for item in job_steps)
        if has_suite or step.job == check_job:
            problems.append(f"NEUTERED {step.job}: job if is never true")
            reported_jobs.add(step.job)
    for step in steps:
        suites = command_suites(step.command)
        is_parity = (
            step.job == check_job and step.command.strip() == check_command)
        for path in dict.fromkeys(or_true_suites(step.command)):
            problems.append(
                f"NEUTERED {step.job} {path}: || true swallows the suite")
        for path, expr in dict.fromkeys(k_filtered_suites(step.command)):
            problems.append(
                f"NEUTERED {step.job} {path}: pytest -k {expr}")
        if continue_on_error_neuters(step.continue_on_error):
            for path in dict.fromkeys(suites):
                problems.append(
                    f"NEUTERED {step.job} {path}: continue-on-error")
            if is_parity:
                problems.append(
                    f"NEUTERED {step.job} suite inventory parity: continue-on-error")
        if if_never_true(step.step_if) and not if_never_true(step.job_if):
            for path in dict.fromkeys(suites):
                problems.append(
                    f"NEUTERED {step.job} {path}: step if is never true")
            if is_parity:
                problems.append(
                    f"NEUTERED {step.job} suite inventory parity: step if is never true")
    # A job-level continue-on-error covers EVERY step in the job, whichever
    # step comes first (in real jobs that is a checkout, which runs no suite).
    # So it is judged over the whole job, once per (job, suite) pair.
    for job in dict.fromkeys(step.job for step in steps):
        job_steps = [step for step in steps if step.job == job]
        if not continue_on_error_neuters(job_steps[0].job_continue_on_error):
            continue
        for path in dict.fromkeys(
                path for step in job_steps
                for path in command_suites(step.command)):
            problems.append(f"NEUTERED {job} {path}: continue-on-error")
        if any(job == check_job and step.command.strip() == check_command
               for step in job_steps):
            problems.append(
                f"NEUTERED {job} suite inventory parity: continue-on-error")
    return list(dict.fromkeys(problems))


def workflow_suites(text):
    """Return {job: [suite path, ...]} from enabled run commands only."""
    jobs = {}
    for step in workflow_steps(text):
        jobs.setdefault(step.job, [])
        if step.enabled:
            jobs[step.job].extend(command_suites(step.command))
    return jobs


def cross_job_duplicates(text):
    """{path: [job, ...]} for suites one command runs in more than one job.

    The per-job count cannot see a step copied into a second job, and listing
    the suite under both jobs would keep the inventory green while the suite
    runs twice. The same suite under a different command is a different pass
    (test-launch-seat.sh --nested-probe-only), not a copy.
    """
    jobs_by_command = {}
    for step in workflow_steps(text):
        if not step.enabled:
            continue
        for path in command_suites(step.command):
            jobs_by_command.setdefault(
                (path, step.command.strip()), set()).add(step.job)
    found = {}
    for (path, _command), jobs in jobs_by_command.items():
        if len(jobs) > 1:
            found.setdefault(path, set()).update(jobs)
    return {path: sorted(jobs) for path, jobs in found.items()}


class InventoryError(Exception):
    """An inventory suite line is outside the two-or-three-column grammar."""


def inventory_entries(text):
    entries = []
    long_jobs = set()
    tiers_by_job = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if parts[0] in ("exempt", "known-orphan", "vendored"):
            continue
        if len(parts) not in (2, 3):
            raise InventoryError(
                f"BAD_INVENTORY line {number}: expected <job> <path> [long]")
        job, path = parts[:2]
        tier = parts[2] if len(parts) == 3 else None
        if tier not in (None, "long"):
            raise InventoryError(
                f"BAD_INVENTORY line {number}: third column must be long")
        entries.append((job, path))
        tiers_by_job.setdefault(job, set()).add(tier)
        if tier == "long":
            long_jobs.add(job)
    mixed = sorted(job for job, tiers in tiers_by_job.items() if len(tiers) > 1)
    if mixed:
        raise InventoryError(
            "BAD_INVENTORY long tier is missing from some suite lines for job "
            + ", ".join(mixed))
    return entries, long_jobs


def inventory_exemptions(text):
    """Return (exempt, known_orphan, problems) parsed strictly.

    exempt maps path -> Exemption(caller, reason); known_orphan maps
    path -> reason.
    """
    return parse_exemptions(text)


def proof_caller(command):
    """The caller a step's run value proves, or None.

    The value must be one shell line, one command, exactly
    `bash scripts/ci/run-suite.sh (--marker M | --min-tests N)
    --exec-proof C -- bash C` with C a normalized repo-relative path.
    run-suite.sh refuses any other command shape under --exec-proof, so this
    only has to recognise the one spelling, never to read shell.
    """
    lines = logical_shell_lines(command)
    if len(lines) != 1:
        return None
    segments = shell_segments(lines[0])
    if len(segments) != 1:
        return None
    argv = segments[0][1]
    if len(argv) != 9 or argv[:2] != RUN_SUITE:
        return None
    if argv[2] not in ("--marker", "--min-tests") or argv[4] != "--exec-proof":
        return None
    caller = argv[5]
    if argv[6] != "--" or argv[7] != "bash" or argv[8] != caller:
        return None
    return caller if normalized_rel(caller) else None


def _run_overrides(mapping):
    """True when a `defaults: run:` mapping sets a shell or working directory."""
    if not isinstance(mapping, dict):
        return False
    run = mapping.get("run")
    return isinstance(run, dict) and bool(
        {"shell", "working-directory"} & set(run))


def proof_pairs(text):
    """{(job, caller)} for steps that wire run-suite.sh --exec-proof.

    Each step is judged on its own before anything is projected: a step that
    has an `if:` proves nothing whatever the value, and neither does a step
    whose job has an `if:` other than LONG_JOB_IF, because a condition that
    only the run's context makes false skips the step and leaves the job
    green with no proof run. LONG_JOB_IF is the one exception: it admits only
    gate heads, whose runs are the proof a merge relies on. It is
    matched as exact text, so no other spelling passes. A step whose job
    declares `needs` (string, list or empty) proves nothing either: when a
    needed job is skipped, GitHub skips this job too and reports it
    successful. The one exception is `needs` exactly the string PROOF_JOB
    on a job whose `if:` is exactly LONG_JOB_IF: that job has no `if:` of
    its own, so it is never skipped; LONG_JOB_IF still runs this job when
    it failed, and skips it only on a push to main whose tree a bound
    pull_request run already passed (scripts/ci/main_tree_proof.py). A
    proving job has no `needs` but that one and no `if:` but LONG_JOB_IF.
    A step
    that is continue-on-error at step or job level, or whose shell or working
    directory is overridden (on the step, the job's `defaults`, or the
    workflow's `defaults`), proves nothing either.
    """
    data = yaml.load(text, Loader=_StrictUniqueKeyLoader)
    if _run_overrides(data.get("defaults")):
        return set()
    pairs = set()
    for job_name, job in data["jobs"].items():
        if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
            continue
        job_coe = _yaml_value_to_text(job.get("continue-on-error"))
        job_if = _yaml_value_to_text(job.get("if"))
        needs_proof_only = "needs" not in job or (
            isinstance(job.get("needs"), str) and job["needs"] == PROOF_JOB
            and job_if == LONG_JOB_IF)
        if (("if" in job and job_if != LONG_JOB_IF) or not needs_proof_only
                or continue_on_error_neuters(job_coe)
                or _run_overrides(job.get("defaults"))):
            continue
        for step in job["steps"]:
            if not isinstance(step, dict) or not isinstance(step.get("run"), str):
                continue
            caller = proof_caller(step["run"])
            if caller is None:
                continue
            if "shell" in step or "working-directory" in step:
                continue
            if "if" in step:
                continue
            if continue_on_error_neuters(
                    _yaml_value_to_text(step.get("continue-on-error"))):
                continue
            pairs.add((job_name, caller))
    return pairs


def unproved_exemptions(exempt, listed, workflow_text):
    """CALLER_NOT_PROVED lines: an exempt caller no listed step proves that
    is unconditional, with no `needs` on its job.

    The proving pairs are filtered by this profile's listed (job, path) pairs
    first and projected to callers last, so a proving step in a job that does
    not list the caller proves nothing.
    """
    proved = {caller for job, caller in proof_pairs(workflow_text)
              if (job, caller) in set(listed)}
    return [
        f"CALLER_NOT_PROVED {path}: no unconditional step of a job that lists "
        f"{ex.caller}, with no `needs`, runs "
        f"`bash scripts/ci/run-suite.sh <mode> <value> "
        f"--exec-proof {ex.caller} -- bash {ex.caller}`"
        for path, ex in sorted(exempt.items()) if ex.caller not in proved]


def proof_job_problems(job):
    """The lines for ci.yml's main tree proof job (see the module doc)."""
    problems = [f"{PROOF_JOB} job carries {what}"
                for key, what in (("if", "a job if"), ("needs", "needs"),
                                  ("continue-on-error", "continue-on-error"))
                if key in job]
    if not _same(job.get("name"), PROOF_JOB_NAME):
        problems.append(f"{PROOF_JOB} job is not named {PROOF_JOB_NAME!r}")
    if not _same(job.get("outputs"), PROOF_JOB_OUTPUTS):
        problems.append(f"{PROOF_JOB} job outputs are not exactly skip_long "
                        "from the decide step")
    steps = job.get("steps") if isinstance(job.get("steps"), list) else []
    markers = [step for step in steps if isinstance(step, dict)
               and isinstance(step.get("name"), str)
               and step["name"].startswith(MARKER_STEP_PREFIX)]
    if len(markers) != 1:
        problems.append(
            f"{PROOF_JOB} job has {len(markers)} marker steps, expected 1")
    for step in markers:
        if not _same(step.get("if"), MARKER_STEP_IF):
            problems.append(f"{PROOF_JOB} marker step has an if other than "
                            "the skip_long test")
    problems.extend(record_step_problems(steps))
    return problems


def record_step_problems(steps):
    """The lines for the proof job's two tested base record steps: exactly
    one `record` step and exactly one step named TESTED_BASE_STEP_PREFIX...,
    each equal to its pin whole, and the job's last two steps in that order."""
    problems = []
    records = [index for index, step in enumerate(steps)
               if isinstance(step, dict) and step.get("id") == RECORD_STEP["id"]]
    named = [index for index, step in enumerate(steps)
             if isinstance(step, dict) and isinstance(step.get("name"), str)
             and step["name"].startswith(TESTED_BASE_STEP_PREFIX)]
    if len(records) != 1:
        problems.append(f"{PROOF_JOB} job has {len(records)} record steps, expected 1")
    if len(named) != 1:
        problems.append(f"{PROOF_JOB} job has {len(named)} tested base steps, expected 1")
    if any(not _same(steps[index], RECORD_STEP) for index in records):
        problems.append(f"{PROOF_JOB} record step is off its pin")
    if any(not _same(steps[index], TESTED_BASE_STEP) for index in named):
        problems.append(f"{PROOF_JOB} tested base step is off its pin")
    if records + named != [len(steps) - 2, len(steps) - 1]:
        problems.append(f"{PROOF_JOB} job does not end with the record step "
                        "and then the tested base step")
    return problems


def gate_condition_problems(text, long_jobs, profile):
    """One line per job whose inventory tier and exact job gate disagree.

    In the ci profile, also one line per long job whose `needs` is not
    exactly the string PROOF_JOB, and per way the PROOF_JOB job is off its
    pin (proof_job_problems)."""
    expected = LONG_JOB_IF if profile == "ci" else SKILLS_LONG_JOB_IF
    problems = []
    for job_name, job in _parse_jobs_from_yaml(text):
        if not isinstance(job, dict):
            continue
        job_if = _yaml_value_to_text(job.get("if"))
        if profile == "ci" and job_if == RETIRED_DRAFT_IF:
            problems.append(f"job {job_name} carries the retired draft condition")
            continue
        if profile == "ci" and job_name == PROOF_JOB:
            problems.extend(proof_job_problems(job))
            continue
        if job_name in long_jobs:
            job_expected = (
                SKILLS_INSTALL_JOB_IF
                if profile == "skills" and job_name == "install-export-smokes"
                else expected
            )
            if job_if is None:
                problems.append(f"long job {job_name} has no gate condition")
            elif job_if != job_expected:
                problems.append(
                    f"long job {job_name} has a job if other than the gate condition")
            if profile == "ci" and not (isinstance(job.get("needs"), str)
                                        and job["needs"] == PROOF_JOB):
                problems.append(f"long job {job_name} does not need {PROOF_JOB}")
        elif profile == "ci" and job_if is not None:
            problems.append(f"cheap job {job_name} carries a job condition")
    return problems

def _runs_on_text(value):
    """The whole `runs-on` value as text.

    A string as is; a list (GitHub's label list) or a mapping (its
    `group:` / `labels:` form) as every key and scalar in it, so a
    reference hidden in any element is still seen; a missing key as "".
    """
    if isinstance(value, dict):
        return "\n".join(f"{_runs_on_text(k)}\n{_runs_on_text(v)}"
                         for k, v in value.items())
    if isinstance(value, list):
        return "\n".join(_runs_on_text(v) for v in value)
    return "" if value is None else str(value)


def _runs_on_is_pinned(runs_on, pinned):
    """Whether `runs-on` is exactly the pinned value, on text and structure.

    A list pin (MACOS_RUNS_ON) needs a list of the same items in the same
    order. An expression pin needs a string that is `${{ <expr> }}` once
    its surrounding whitespace is trimmed, with `<expr>` trimmed equal to
    the pin. Any other type (a mapping, a number, a missing key) is not.
    """
    if isinstance(pinned, list):
        return isinstance(runs_on, list) and runs_on == pinned
    if not isinstance(runs_on, str):
        return False
    outer = runs_on.strip()
    return (outer.startswith("${{") and outer.endswith("}}")
            and outer[3:-2].strip() == pinned)


def heavy_shard_problems(text, allowlist=RUNS_ON_ALLOWLIST,
                         heavy_jobs=HEAVY_SHARD_JOBS):
    """One line per job that breaks the heavy-shard routing rule.

    The defaults are ci.yml's lists; the skills profile passes
    SKILLS_RUNS_ON_ALLOWLIST and SKILLS_HEAVY_SHARD_JOBS, and the rules below
    are the same for both.

    The heavy portable shards named in HEAVY_SHARD_JOBS read the repository
    variable SKILLS_CI_HEAVY_RUNNER between SKILLS_CI_RUNNER and
    SKILLS_CI_LINUX_RUNNER of the shared chain: SKILLS_CI_RUNNER stays
    first, so the one-edit flip of every routed job to a GitHub-hosted
    runner still covers them, and the heavy variable wins over
    SKILLS_CI_LINUX_RUNNER, so the owner can send them to a labelled runner
    without moving any other job; with it unset the chain routes them
    exactly as before. Every heavy shard the workflow has must have a
    `runs-on` whose expression inside `${{ }}`, surrounding whitespace
    trimmed, is exactly HEAVY_SHARD_EXPR (a prefix match would let
    `vars.SKILLS_CI_LINUX_RUNNER_X` through), and no other job's `runs-on`
    text, a string or a list in any form, may contain the variable's name
    in any letter case (a prefix match would let a second-position,
    lowercase, bracketed or spaced reference through). No job at all, heavy
    shards included, may index `vars` in its `runs-on` text with anything
    but one quoted literal name (`vars['NAME']`): a constructed key such as
    `vars[format('{0}{1}', 'SKILLS_CI_HEAVY_', 'RUNNER')]` could read the
    heavy variable without spelling it. As with the draft rule, the
    comparison is on the text, never on what the expression means.

    The rule these back up is an allowlist keyed by job. Every job of the
    workflow must be a key of RUNS_ON_ALLOWLIST (a new job means editing the
    map) and its complete `runs-on` must equal the one pinned value: the
    heavy chain HEAVY_SHARD_EXPR on all three portable shards (1/3 joined
    because it timed out on the self-hosted Linux box), the shared chain
    SHARED_CHAIN_EXPR on `layers`, MACOS_RUNS_ON on the
    eight macOS jobs. An expression value is pinned when it is the string
    `${{ <expr> }}` with `<expr>` trimmed equal to the pinned expression; a
    list value when it equals MACOS_RUNS_ON exactly (same items, same
    order). A mapping, a different list, a scalar label or a missing key is
    refused. Nothing is evaluated, so no indirection through the expression
    language can reach the heavy variable.
    """
    problems = []
    for job_name, job in _parse_jobs_from_yaml(text):
        runs_on = job.get("runs-on") if isinstance(job, dict) else None
        if job_name not in allowlist:
            problems.append(
                f"job {job_name} is not in the runs-on allowlist")
        elif not _runs_on_is_pinned(runs_on, allowlist[job_name]):
            problems.append(
                f"job {job_name} has a runs-on other than its pinned value")
        runs_on_text = _runs_on_text(runs_on)
        if any(not VARS_LITERAL_INDEX.match(runs_on_text, m.start())
               for m in VARS_INDEX.finditer(runs_on_text)):
            problems.append(
                f"job {job_name} indexes vars dynamically in runs-on")
        if job_name in heavy_jobs:
            expr = None
            if isinstance(runs_on, str):
                outer = runs_on.strip()
                if outer.startswith("${{") and outer.endswith("}}"):
                    expr = outer[3:-2].strip()
            if expr != HEAVY_SHARD_EXPR:
                problems.append(
                    f"heavy shard {job_name} is not routed through "
                    "SKILLS_CI_HEAVY_RUNNER after SKILLS_CI_RUNNER")
        elif "skills_ci_heavy_runner" in runs_on_text.lower():
            problems.append(
                f"job {job_name} is routed through SKILLS_CI_HEAVY_RUNNER "
                "but is not a heavy shard")
    return problems


# ---- test-2's per-test timeout (CI-SUITES2B) ----
# The job whose pytest processes must all load the cap plugin, and the plugin.
TEST2_JOB = "test-2"
TEST2_PLUGIN_FILE = "scripts/ci/pytest_timeout_cap.py"
TEST2_JOB_KEYS = frozenset(
    {"name", "needs", "if", "runs-on", "timeout-minutes", "env", "steps"})
TEST2_JOB_NEEDS = "lint"
TEST2_JOB_ENV = {"PYTEST_TIMEOUT": "300"}
TEST2_JOB_TIMEOUT_MINUTES = 30
TEST2_PYTEST_KEYS = frozenset({"name", "if", "run"})
TEST2_USES_KEYS = frozenset({"name", "if", "uses", "with"})
TEST2_PYTEST_IF = "${{ !cancelled() }}"
# The one pytest step that may carry another condition: the vendored
# ledger's own suite, which runs unless the pinned `ledger-scope` step (in
# TEST2_FIXED_STEPS) wrote exactly `skip`. An unset output, a skipped scope
# step or any other value runs it. Only this exact command may carry it.
TEST2_LEDGER_SUITE_RUN = ("python -m pytest -p scripts.ci.pytest_timeout_cap "
                          "skills/_lib/ledger/tests -q -ra")
TEST2_LEDGER_SUITE_IF = ("${{ !cancelled() && "
                         "steps.ledger-scope.outputs.vendored_ledger != 'skip' }}")
# The one pytest command form: the plugin on the command line, then only
# quiet/report flags and plain path tokens. The token charset has no shell
# metacharacter, so the text needs no interpretation.
TEST2_PYTEST_RUN = re.compile(
    r"python3? -m pytest -p scripts\.ci\.pytest_timeout_cap"
    r"(?: (?:-q|-ra|[A-Za-z0-9_][A-Za-z0-9_./-]*))+")
# Every other test-2 step, apart from its `name`, text for text. Editing one
# of these steps in the workflow means editing its entry here: a reviewed
# change to this guard, which is the point.
TEST2_FIXED_STEPS = (
    # Host python3.13+ via an ephemeral venv (self-hosted only — see lint job's comment)
    {
        'if': "${{ runner.environment == 'self-hosted' }}",
        'run': (
            'python3 --version\n'
            'which python3\n'
            'python3 -m venv "$RUNNER_TEMP/skills-ci-venv"\n'
            'echo "$RUNNER_TEMP/skills-ci-venv/bin" >> "$GITHUB_PATH"\n'
        ),
    },
    # Install pytest, PyYAML and llm-judge
    {
        'run': (
            'python -m pip install --upgrade pip\n'
            'python -m pip install pytest pytest-timeout pyyaml\n'
            'python -m pip install -e ./.llm-judge\n'
        ),
    },
    # Verify llm_judge is importable (fail loudly, never skip silently)
    {
        'run': (
            "python - <<'PY'\n"
            'import sys\n'
            'try:\n'
            '    import llm_judge\n'
            'except Exception as exc:\n'
            '    sys.exit(\n'
            '        f"llm_judge is not importable: {exc!r}\\n"\n'
            '        "The private checkout or the editable install failed, and the "\n'
            '        "judge-backed tests would have skipped silently."\n'
            '    )\n'
            'print(f"llm_judge {llm_judge.__version__} is importable")\n'
            'PY\n'
        ),
    },
    # Verify validate_serotine_eval.py is present and loadable (fail loudly, never skip silently)
    {
        'run': (
            "python - <<'PY'\n"
            'import importlib.util\n'
            'import os\n'
            'import sys\n'
            '\n'
            'path = os.path.join("launchd-kit", "telemetry", "validate_serotine_eval.py")\n'
            'if not os.path.exists(path):\n'
            '    sys.exit(\n'
            '        f"{path} is missing.\\n"\n'
            '        "integrations/policy-tuner/tests/test_panel_executor.py gates seven "\n'
            '        "tests on this file via pytest.skip, and they would have "\n'
            '        "skipped silently instead of running."\n'
            '    )\n'
            'spec = importlib.util.spec_from_file_location("validate_serotine_eval", path)\n'
            'mod = importlib.util.module_from_spec(spec)\n'
            'try:\n'
            '    spec.loader.exec_module(mod)\n'
            'except Exception as exc:\n'
            '    sys.exit(f"{path} exists but failed to load: {exc!r}")\n'
            'if not hasattr(mod, "validate") or not hasattr(mod, "SCHEMA_PATH"):\n'
            '    sys.exit(\n'
            '        f"{path} loaded but is missing validate()/SCHEMA_PATH — "\n'
            '        "the module\'s shape has changed under the tests that depend on it."\n'
            '    )\n'
            'if not os.path.exists(mod.SCHEMA_PATH):\n'
            '    sys.exit(f"{path} loaded but its SCHEMA_PATH {mod.SCHEMA_PATH!r} does not exist")\n'
            'print(f"{path} is present and loadable (validate, SCHEMA_PATH found)")\n'
            'PY\n'
        ),
    },
    # ledger verb registry is current
    {
        'if': '${{ !cancelled() }}',
        'working-directory': 'skills/_lib',
        'run': 'python3 -m ledger.gen_verb_registry --check',
    },
    # Scope — does this change touch the vendored ledger? (the condition of
    # the ledger store suite, TEST2_LEDGER_SUITE_IF; scripts/ci/ledger_scope.py)
    {
        'id': 'ledger-scope',
        'if': '${{ !cancelled() }}',
        'env': {
            'EVENT_NAME': '${{ github.event_name }}',
            'EVENT_REF': '${{ github.ref }}',
            'BASE_SHA': '${{ github.event.pull_request.base.sha }}',
            'HEAD_SHA': '${{ github.event.pull_request.head.sha }}',
            'BEFORE_SHA': '${{ github.event.before }}',
            'AFTER_SHA': '${{ github.sha }}',
        },
        'run': (
            'set -uo pipefail\n'
            'decision=run\n'
            'if out="$(python3 scripts/ci/ledger_scope.py --event "${EVENT_NAME:-}" '
            '--ref "${EVENT_REF:-}" --base "${BASE_SHA:-}" --head "${HEAD_SHA:-}" '
            '--before "${BEFORE_SHA:-}" --after "${AFTER_SHA:-}" && printf \'.\')" '
            '&& [ "$out" = $\'skip\\n.\' ]; then\n'
            '  decision=skip\n'
            'fi\n'
            'echo "vendored_ledger=${decision}" >> "$GITHUB_OUTPUT"\n'
            'echo "vendored ledger tests: ${decision}"\n'
        ),
    },
    # ai-coding-tasks resume-guard script (standalone, not pytest)
    {
        'if': '${{ !cancelled() }}',
        'run': 'python jobs/ai-coding-tasks/test_resume_guard.py',
    },
    # ai-coding-tasks rollup smoke tests
    {
        'if': '${{ !cancelled() }}',
        'run': 'bash jobs/ai-coding-tasks/test-rollup.sh',
    },
)
TEST2_PINNED_USES = (
    # Check out the repository
    {
        'uses': 'actions/checkout@v7',
        'with': {
            'fetch-depth': 0,
            'persist-credentials': False,
        },
    },
    # Check out llm-judge (private, read-only deploy key)
    {
        'uses': 'actions/checkout@v7',
        'with': {
            'repository': '${{ github.repository_owner }}/llm-judge',
            'ssh-key': '${{ secrets.LLM_JUDGE_DEPLOY_KEY }}',
            'path': '.llm-judge',
            'persist-credentials': False,
        },
    },
    # Set up Python (GitHub-hosted only)
    {
        'if': "${{ runner.environment != 'self-hosted' }}",
        'uses': 'actions/setup-python@v7',
        'with': {
            'python-version': '3.13',
        },
    },
)

# test-2's setup steps, in the order the job must run them from step 1. The
# repository checkout comes first, so no step that runs code starts before
# the workspace holds the commit under test: the heavy runner is persistent,
# and a step ahead of the checkout would run against whatever an earlier job
# left in the workspace. No setup step may appear again after these.
TEST2_SETUP_STEPS = (
    TEST2_PINNED_USES[0],  # Check out the repository
    TEST2_PINNED_USES[1],  # Check out llm-judge
    TEST2_FIXED_STEPS[0],  # Host python3.13+ via an ephemeral venv
    TEST2_PINNED_USES[2],  # Set up Python (GitHub-hosted only)
    TEST2_FIXED_STEPS[1],  # Install pytest, PyYAML and llm-judge
    TEST2_FIXED_STEPS[2],  # Verify llm_judge is importable
    TEST2_FIXED_STEPS[3],  # Verify validate_serotine_eval.py
)
# The modules `python -m pytest` imports before it reads any `-p` plugin:
# pytest, its implementation package and its plugin manager. `-m` puts the
# working directory, the checkout, first on sys.path, so a tracked top-level
# module or package of one of these names is imported in place of the
# installed one and the cap plugin is never loaded.
TEST2_LAUNCHER_MODULES = ("pytest", "_pytest", "pluggy")
# Suffixes after a module name's first dot that Python's path finder imports
# on some platform: source, bytecode and extension modules. A tagged
# extension (`.cpython-313-darwin.so`, `.cp313-win_amd64.pyd`) counts too.
TEST2_IMPORTABLE_SUFFIXES = ("py", "pyw", "pyc", "pyd", "so")


def _same(left, right):
    """Equal in value and in type at every level (YAML `0` is not `false`)."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return (left.keys() == right.keys()
                and all(_same(left[key], right[key]) for key in left))
    if isinstance(left, list):
        return (len(left) == len(right)
                and all(_same(a, b) for a, b in zip(left, right)))
    return left == right


def _test2_step_label(index, step):
    label = f"step {index + 1}"
    name = step.get("name") if isinstance(step, dict) else None
    if isinstance(name, str):
        label += " " + json.dumps(name, ensure_ascii=False)
    return label


def _test2_step_problems(index, step):
    """The refusals for one test-2 step; none when it is in the grammar."""
    label = _test2_step_label(index, step)
    if not isinstance(step, dict):
        return [f"test2_step_run_refused {label}"]
    body = {key: value for key, value in step.items() if key != "name"}
    if any(_same(body, pinned)
           for pinned in TEST2_FIXED_STEPS + TEST2_PINNED_USES):
        return []
    allowed = TEST2_USES_KEYS if "uses" in step else TEST2_PYTEST_KEYS
    problems = [f"test2_step_key_refused {label} {key}"
                for key in step if key not in allowed]
    if "uses" in step:
        problems.append(f"test2_step_uses_refused {label}")
        return problems
    run = step.get("run")
    if isinstance(run, str) and run.endswith("\n"):
        run = run[:-1]
    if "if" in step and not (
            _same(step["if"], TEST2_PYTEST_IF)
            or (_same(step["if"], TEST2_LEDGER_SUITE_IF)
                and _same(run, TEST2_LEDGER_SUITE_RUN))):
        problems.append(f"test2_step_if_refused {label}")
    if not (isinstance(run, str) and (
            TEST2_PYTEST_RUN.fullmatch(run)
            or directory_run_ignores(run, TEST2_JOB) is not None)):
        problems.append(f"test2_step_run_refused {label}")
    return problems


def _test2_job_problems(job):
    problems = [f"test2_job_key_refused {key}"
                for key in job if key not in TEST2_JOB_KEYS]
    needs = job.get("needs")
    if not (_same(needs, TEST2_JOB_NEEDS) or _same(needs, [TEST2_JOB_NEEDS])):
        problems.append("test2_job_needs_unpinned")
    if not _same(job.get("env"), TEST2_JOB_ENV):
        problems.append("test2_job_env_unpinned")
    if not _same(job.get("timeout-minutes"), TEST2_JOB_TIMEOUT_MINUTES):
        problems.append("test2_job_timeout_unpinned")
    steps = job.get("steps")
    if not isinstance(steps, list):
        problems.append("test2_job_key_refused steps")
        return problems
    for index, step in enumerate(steps):
        problems.extend(_test2_step_problems(index, step))
    problems.extend(_test2_setup_problems(steps))
    return problems


def _test2_step_body(step):
    """A step without its `name`; None for a step that is not a mapping."""
    if not isinstance(step, dict):
        return None
    return {key: value for key, value in step.items() if key != "name"}


def _test2_setup_problems(steps):
    """The refusals for test-2's setup sequence: setup step k is step k for
    every k, and no setup step comes after them."""
    problems = []
    for index, pinned in enumerate(TEST2_SETUP_STEPS):
        if index >= len(steps):
            problems.append(f"test2_setup_step_unpinned step {index + 1}")
        elif not _same(_test2_step_body(steps[index]), pinned):
            problems.append("test2_setup_step_unpinned "
                            + _test2_step_label(index, steps[index]))
    for index in range(len(TEST2_SETUP_STEPS), len(steps)):
        body = _test2_step_body(steps[index])
        if any(_same(body, pinned) for pinned in TEST2_SETUP_STEPS):
            problems.append("test2_setup_step_extra "
                            + _test2_step_label(index, steps[index]))
    return problems


def _import_name(component):
    """The module name a file or directory name imports as: up to the first dot."""
    return component.split(".", 1)[0]


def in_plugin_import_chain(path, plugin="pytest_timeout_cap"):
    """True when a tracked path could be imported as `scripts`, `scripts.ci`
    or `scripts.ci.<plugin>` in place of the plugin file.

    Compared ignoring letter case, since a case-insensitive checkout puts
    `Scripts/__init__.py` inside `scripts/`.
    """
    parts = [part.casefold() for part in path.split("/")]
    if len(parts) == 1:
        return _import_name(parts[0]) == "scripts"
    if parts[0] != "scripts":
        return False
    if len(parts) == 2:
        return _import_name(parts[1]) in ("__init__", "ci")
    if parts[1] != "ci":
        return False
    if len(parts) == 3:
        return _import_name(parts[2]) in ("__init__", plugin)
    return parts[2] == plugin


def in_launcher_import_chain(path):
    """True when a tracked path could be imported from the checkout's root
    as `pytest`, `_pytest` or `pluggy` in place of the installed module.

    That is a top-level entry of that name (a package directory, a symlink
    or a submodule), a top-level file of that name with an importable
    suffix, or anything under a top-level directory of that name. Compared
    ignoring letter case, as in_plugin_import_chain is. A top-level
    `pytest.ini` or `pytest.toml` is configuration, not a module: what it
    sets is read by the cap plugin at run time.
    """
    parts = [part.casefold() for part in path.split("/")]
    if len(parts) > 1:
        return parts[0] in TEST2_LAUNCHER_MODULES
    name, dot, suffix = parts[0].partition(".")
    if name not in TEST2_LAUNCHER_MODULES:
        return False
    if not dot:
        return True
    return (suffix in TEST2_IMPORTABLE_SUFFIXES
            or suffix.endswith(".so") or suffix.endswith(".pyd"))


def tracked_files(root: Path) -> list[str]:
    """Every tracked path; RuntimeError when git cannot list them."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, check=True)
    except (subprocess.SubprocessError, OSError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", "replace")
        raise RuntimeError(
            f"git ls-files failed in {root}: "
            f"{' '.join(str(detail).split())}") from exc
    text = proc.stdout.decode("utf-8", "surrogateescape")
    return [path for path in text.split("\0") if path]


def test2_plugin_problems(root: Path) -> list[str]:
    paths = tracked_files(root)
    problems = []
    if TEST2_PLUGIN_FILE not in paths:
        problems.append(f"test2_plugin_file_missing {TEST2_PLUGIN_FILE}")
    problems.extend(
        f"test2_plugin_shadowable {path}" for path in sorted(paths)
        if path != TEST2_PLUGIN_FILE and (in_plugin_import_chain(path)
                                          or in_launcher_import_chain(path)))
    return problems


def test2_timeout_problems(text, root: Path) -> list[str]:
    """One line per break of test-2's timeout grammar (see the module doc).

    Raises RuntimeError when `git ls-files` fails.
    """
    data = yaml.load(text, Loader=_StrictUniqueKeyLoader)
    problems = [f"test2_workflow_scope_refused {key}"
                for key in ("env", "defaults") if key in data]
    job = data["jobs"].get(TEST2_JOB)
    if isinstance(job, dict):
        problems.extend(_test2_job_problems(job))
    else:
        problems.append("test2_job_missing")
    problems.extend(test2_plugin_problems(root))
    return problems


# Dedicated offline lanes execution. This closed recipe transfers ownership,
# not path exclusivity: the three admitted CI trigger exceptions can also run
# other cheap/full-tier jobs. The real plugin bounds each phase to (0, 300],
# with its documented teardown grace; the 30-minute job is the backstop, not
# a sandbox against hostile tests. test-2's separate grammar stays unchanged.
LANES_ROOT = "scripts/lanes/tests"
LANES_INTERPRETER = "$RUNNER_TEMP/lanes-ci-venv/bin/python"
LANES_PREFIX = ('"$RUNNER_TEMP/lanes-ci-venv/bin/python" -m pytest '
                '-p scripts.ci.pytest_timeout_cap ')
LANES_SETUP_STEPS = (
    {"uses": "actions/checkout@v7", "with": {"persist-credentials": False}},
    {"run": 'python3 --version\nwhich python3\n'
            'python3 -m venv "$RUNNER_TEMP/lanes-ci-venv"\n'},
    {"run": '"$RUNNER_TEMP/lanes-ci-venv/bin/python" -m pip install pytest pytest-timeout\n'},
)
LANES_CONFTEST = LANES_ROOT + "/conftest.py"
LANES_CONFTEST_SHA256 = "0428e290d97921e07e4313840da6fa6aad160e3217bfcedef9f9cb891c38eb13"


def lanes_candidates(root):
    """Tracked pytest files only; never import tests to discover ownership."""
    return sorted(path for path in tracked_files(root)
                  if path.startswith(LANES_ROOT + "/") and PYTEST_FILE.search(path)
                  and "fixtures" not in Path(path).parts)


def lanes_recipe_problems(text, root, vendored=frozenset()):
    """Closed four-step grammar, using the same structural pins as test-2.

    The capped step runs every tracked lanes pytest file exactly once except
    the vendored ones, which it may not run at all.
    """
    data = yaml.load(text, Loader=_StrictUniqueKeyLoader)
    problems = []
    job = data["jobs"].get("lanes")
    if not isinstance(job, dict):
        return ["LANES_JOB missing dedicated job"]
    if (set(job) != TEST2_JOB_KEYS or job.get("name") != "lanes test suite"
            or not _same(job.get("env"), TEST2_JOB_ENV)
            or not _same(job.get("timeout-minutes"), 30)
            or not _same(job.get("needs"), PROOF_JOB)
            or job.get("if") != LONG_JOB_IF
            or not _same(job.get("runs-on"), MACOS_RUNS_ON)
            or any(key in data for key in ("env", "defaults"))):
        problems.append("LANES_JOB dedicated job is off its pin")
    steps = job.get("steps")
    if not isinstance(steps, list) or len(steps) != 4:
        problems.append("LANES_RECIPE expected checkout, host venv, install, capped pytest")
    else:
        for index, pinned in enumerate(LANES_SETUP_STEPS):
            if not _same(_test2_step_body(steps[index]), pinned):
                problems.append(f"LANES_RECIPE setup step {index + 1} is off its pin")
        body = _test2_step_body(steps[3])
        if (not isinstance(body, dict) or set(body) != {"if", "run"}
                or body.get("if") != TEST2_PYTEST_IF):
            problems.append("LANES_RECIPE capped step is off its pin")
        command = body.get("run") if isinstance(body, dict) else None
        targets = []
        if isinstance(command, str) and command.startswith(LANES_PREFIX):
            tail = command[len(LANES_PREFIX):].removesuffix("\n")
            if tail.endswith(" -q -ra"):
                targets = tail[:-len(" -q -ra")].split(" ")
        candidates = [path for path in lanes_candidates(root) if path not in vendored]
        if (not candidates or not targets or Counter(targets) != Counter(candidates)
                or any(not normalized_rel(path) or not SUITE.fullmatch(path)
                       or not (root / path).is_file() for path in targets)):
            problems.append("LANES_TARGETS expected every tracked lanes pytest file but "
                            "the vendored ones exactly once with the cap")
    problems.extend("LANES_IMPORT " + problem for problem in test2_plugin_problems(root))
    if not (root / TEST2_PLUGIN_FILE).is_file():
        problems.append(f"LANES_IMPORT missing plugin file {TEST2_PLUGIN_FILE}")
    paths = tracked_files(root)
    config_dirs = pytest_config_dirs(lanes_candidates(root) + [LANES_ROOT + "/test_candidate.py"])
    for path in paths:
        if in_pytest_config_search(path, config_dirs):
            problems.append(f"LANES_COLLECTION unsupported pytest config {path}")
        parent, _, name = path.lower().rpartition("/")
        if name == "conftest.py" and parent in config_dirs:
            if (path != LANES_CONFTEST or not (root / path).is_file()
                    or hashlib.sha256((root / path).read_bytes()).hexdigest() != LANES_CONFTEST_SHA256):
                problems.append(f"LANES_COLLECTION unpinned conftest {path}")
    if LANES_CONFTEST not in paths:
        problems.append("LANES_COLLECTION missing lanes conftest")
    for path in lanes_candidates(root):
        if not normalized_rel(path) or not SUITE.fullmatch(path) or not (root / path).is_file():
            problems.append(f"LANES_COLLECTION unsupported candidate {path}")
    return problems


def lanes_ownership_problems(root, sources, vendored=frozenset()):
    """Independent declared/runtime multiplicities, qualified by workflow/job.

    A vendored lanes file stays in the accounting with zero runs expected.

    Directory operands (including parents such as scripts) expand against the
    tracked lanes set. Command spelling never defines ownership identity.
    Intentional repeated executions elsewhere keep their existing exceptions.
    """
    candidates = lanes_candidates(root)
    declared = {path: Counter() for path in candidates}
    runtime = {path: Counter() for path in candidates}

    def count(counter, owner, target):
        target = os.path.normpath(target.split("::", 1)[0])
        for path in candidates:
            if target == path or (root / target).is_dir() and (
                    target == "." or path.startswith(target + "/")):
                counter[path][owner] += 1

    for profile, (text, inventory) in sources.items():
        entries, _ = inventory_entries(inventory)
        for job, target in entries:
            count(declared, (profile, job), target)
        for step in workflow_steps(text):
            if step.enabled:
                for line in logical_shell_lines(step.command):
                    for _, parts in shell_segments(line):
                        for target in invoked_suites(parts, root):
                            count(runtime, (profile, step.job), target)
    owned = Counter({("ci", "lanes"): 1})
    return [f"LANES_OWNERSHIP {path}: inventory={dict(declared[path])} runtime={dict(runtime[path])}"
            for path in candidates
            for expected in [Counter() if path in vendored else owned]
            if declared[path] != expected or runtime[path] != expected]

# ---- vendored suites (lanes pin members whose suites left this CI) ----
# The lanes pin and its real reader: the one scripts/check-layers.py loads,
# from beside this checkout's scripts/ folder, never a copy.
LANES_PIN = "lanes-vendor.pin"
LANES_PIN_READER = Path(__file__).resolve().parents[1] / "check-lanes-vendor.py"
# skills-ci.yml's drift steps for the lanes copy (#2070), each pinned whole
# apart from its `name`, and the keys their job may carry. A `vendored` row
# is accepted only while both stand unweakened.
DRIFT_WORKFLOW = "skills"
DRIFT_JOB = "lint"
DRIFT_JOB_KEYS = frozenset({"name", "runs-on", "timeout-minutes", "outputs", "steps"})
DRIFT_IF = "${{ !cancelled() }}"
DRIFT_STEPS = {
    "lanes-vendor-offline": {
        "id": "lanes-vendor-offline",
        "if": DRIFT_IF,
        "run": "python3 -B scripts/check-lanes-vendor.py",
    },
    "lanes-vendor-source": {
        "id": "lanes-vendor-source",
        "if": DRIFT_IF,
        "env": {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
        },
        "run": (
            'set -euo pipefail\n'
            'url=https://github.com/smithadifd/delegation.git\n'
            'repo="$(awk \'$1 == "repo" { print $2 }\' lanes-vendor.pin)"\n'
            'sha="$(awk \'$1 == "sha" { print $2 }\' lanes-vendor.pin)"\n'
            'tag="$(awk \'$1 == "tag" { print $2 }\' lanes-vendor.pin)"\n'
            'if [ "$repo" != "smithadifd/delegation" ]; then\n'
            '  echo "lanes-vendor.pin names repo \'$repo\'; this step fetches only '
            'smithadifd/delegation" >&2\n'
            '  exit 1\n'
            'fi\n'
            'if ! printf \'%s\' "$sha" | grep -Eqx \'^[0-9a-f]{40}$\'; then\n'
            '  echo "lanes-vendor.pin has no single 40-hex sha line" >&2\n'
            '  exit 1\n'
            'fi\n'
            'if ! printf \'%s\' "$tag" | grep -Eqx \'v(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)'
            '\\.(0|[1-9][0-9]*)(-[0-9A-Za-z-]+(\\.[0-9A-Za-z-]+)*)?\'; then\n'
            '  echo "lanes-vendor.pin has no single well-formed tag line" >&2\n'
            '  exit 1\n'
            'fi\n'
            'src="$(mktemp -d "$RUNNER_TEMP/lanes-at-pin.XXXXXX")"\n'
            'git init -q "$src"\n'
            'git -C "$src" fetch --no-tags "$url" "refs/heads/main:refs/remotes/origin/main"\n'
            'git -C "$src" fetch --no-tags "$url" "refs/tags/$tag:refs/tags/$tag"\n'
            'git -C "$src" fetch --no-tags "$url" "$sha"\n'
            'python3 -B scripts/check-lanes-vendor.py --source "$src"\n'
        ),
    },
}
# The exempt lines on lanes pin members that stand before the cutover: the
# three suites scripts/tests/test-lane-launch.sh (itself a pin member) runs
# and its --exec-proof step proves. Any other exempt or known-orphan line on
# a pin member is refused, and these are too once a vendored row exists.
PINNED_EXEMPT_BEFORE_CUTOVER = frozenset({
    "scripts/tests/test_lane_roots.py",
    "scripts/tests/test_lane_stop.py",
    "scripts/tests/test_model_selection.py",
})
# The two skills-ci.yml directory runs that may leave a vendored file out,
# each as (job, directory, command prefix). Their one step runs
# `<prefix> <directory> [--ignore=<vendored file>]... -q -ra`.
DIRECTORY_RUNS = (
    ("test-2", "skills/_lib/tests",
     ("python", "-m", "pytest", "-p", "scripts.ci.pytest_timeout_cap")),
    ("test", "skills/orchestrate/tests", ("python", "-m", "pytest")),
)
DIRECTORY_RUN_IF = "${{ !cancelled() }}"
DIRECTORY_RUN_TAIL = ("-q", "-ra")
DIRECTORY_RUN_IGNORE = "--ignore="
# Text that marks a conftest.py able to narrow what a directory run
# collects: collection hooks, ignore lists, plugin loading and the parsed
# options. A lexical tripwire, not a reader of Python.
COLLECTION_HOOK_WORDS = (
    "collect_ignore", "pytest_ignore_collect", "pytest_collection",
    "pytest_collect_", "pytest_pycollect_", "pytest_deselected",
    "pytest_plugins", "pytest_load_initial_conftests", "pytest_cmdline_",
    "pluginmanager", "addopts", "config.option", "config.args",
    "known_args_namespace",
)
# The `test` job's closed step grammar: test-2's, with its own install step
# and no timeout plugin. Setup step k is step k for k from 1 to 7.
TEST_JOB = "test"
TEST_JOB_KEYS = frozenset({"name", "needs", "if", "runs-on", "timeout-minutes", "steps"})
TEST_INSTALL_STEP = {
    "run": (
        "python -m pip install --upgrade pip\n"
        "python -m pip install pytest pyyaml\n"
        "python -m pip install -e ./.llm-judge\n"
    ),
}
TEST_SETUP_STEPS = (
    TEST2_PINNED_USES[0],  # Check out the repository
    TEST2_PINNED_USES[1],  # Check out llm-judge
    TEST2_FIXED_STEPS[0],  # Host python3.13+ via an ephemeral venv
    TEST2_PINNED_USES[2],  # Set up Python (GitHub-hosted only)
    TEST_INSTALL_STEP,     # Install pytest, PyYAML and llm-judge
    TEST2_FIXED_STEPS[2],  # Verify llm_judge is importable
    TEST2_FIXED_STEPS[3],  # Verify validate_serotine_eval.py
)
TEST_PYTEST_RUN = re.compile(
    r"python3? -m pytest(?: (?:-q|-ra|[A-Za-z0-9_][A-Za-z0-9_./-]*))+")
# The VENDORED_RUN rule (see the module doc): a guard against accidental
# runs. While a vendored row
# exists, a key or string of either workflow that names a test runner stands
# only in a job or step `name`, a recipe job's PYTEST_TIMEOUT env key or a
# step's `run`, and every run line that names one fully matches a
# RUNNER_LINES form. The forms are matched on the raw line and admit no shell
# metacharacter, so the match itself parses nothing.
RUNNER_NAMES = ("pytest", "py.test", "unittest")
RUNNER_QUOTES = ("'", '"', "\\")
RUNNER_WALK_KEYS = ("env", "defaults", "jobs")
RUNNER_ENV_KEY = "PYTEST_TIMEOUT"
RUNNER_ENV_JOBS = frozenset({("ci", "lanes"), ("skills", "test-2")})
RUNNER_SCOPE_KEYS = ("shell", "container", "defaults")
RUNNER_PATH = r"[A-Za-z0-9_][A-Za-z0-9_./-]*"
RUNNER_PKG = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
# The interpreters today's pip lines use, each a literal.
PIP_INTERPRETERS = ("python", "python3", '"$RUNNER_TEMP/ci-venv/bin/python"',
                    '"$RUNNER_TEMP/grant-venv/bin/python"', f'"{LANES_INTERPRETER}"')
RUNNER_LITERALS = (
    "if python3 -c 'import pytest, yaml, pytest_timeout' 2>/dev/null; then",
    'echo "host python3 already has pytest, pytest-timeout and PyYAML"',
    '"tests on this file via pytest.skip, and they would have "',
)
RUNNER_LINES = (
    ("run-suite", re.compile(
        r"bash scripts/ci/run-suite\.sh --min-tests [0-9]+ -- python3 -m pytest -q "
        r"-p no:cacheprovider(?: -p scripts\.ci\.pytest_shard --ci-shard [0-9]+/[0-9]+ "
        r"--ci-shard-floor [0-9]+)?(?P<paths>(?: " + RUNNER_PATH + r")+)")),
    ("pytest", re.compile(
        r"python3? (?:-B )?-m pytest(?: -q -p no:cacheprovider"
        r"| -p scripts\.ci\.pytest_timeout_cap(?: -q)?)?"
        r"(?P<paths>(?: (?:\.github/)?" + RUNNER_PATH + r")+)(?: -q)?(?: -ra)?")),
    ("lanes", re.compile(
        re.escape(LANES_PREFIX.rstrip(" ")) + r"(?P<paths>(?: " + RUNNER_PATH + r")+) -q -ra")),
    ("pip", re.compile(
        "(?:" + "|".join(re.escape(name) for name in PIP_INTERPRETERS) + ")"
        r" -m pip install(?: " + RUNNER_PKG + r")+(?: -r " + RUNNER_PATH + r")?")),
    ("literal", re.compile("|".join(re.escape(line) for line in RUNNER_LITERALS))),
    ("comment", re.compile(r"#.*", re.S)),
)
# A run line's words, for the name check: split on whitespace and shell
# punctuation, after quote characters go and each `{...}` group becomes `*`.
RUN_WORD = re.compile(r"[^\s;|&()<>=,]+")
BRACE_GROUP = re.compile(r"\{[^{}\s]*\}")
GLOB_CHARS = "*?["


def directory_run_ignores(run, job_id):
    """The --ignore= files when `run` is job `job_id`'s directory recipe
    command, read on single spaces; None otherwise (or for another job)."""
    recipe = next(((directory, prefix) for job, directory, prefix in DIRECTORY_RUNS
                   if job == job_id), None)
    if recipe is None or not isinstance(run, str):
        return None
    directory, prefix = recipe
    tokens = run.removesuffix("\n").split(" ")
    head = list(prefix) + [directory]
    if (len(tokens) < len(head) + len(DIRECTORY_RUN_TAIL)
            or tokens[:len(head)] != head
            or tokens[len(tokens) - len(DIRECTORY_RUN_TAIL):] != list(DIRECTORY_RUN_TAIL)):
        return None
    ignores = []
    for token in tokens[len(head):len(tokens) - len(DIRECTORY_RUN_TAIL)]:
        if not token.startswith(DIRECTORY_RUN_IGNORE):
            return None
        path = token[len(DIRECTORY_RUN_IGNORE):]
        if (not normalized_rel(path) or not path.startswith(directory + "/")
                or not PYTEST_FILE.search(path) or path in ignores):
            return None
        ignores.append(path)
    return tuple(ignores)


def _directory_token(directory):
    """The directory as a path token, alone or with a path under it."""
    return re.compile(r"(?<![\w./-])" + re.escape(directory) + r"(?![\w.-])")


def skills_test_job_problems(job):
    """The refusals for skills-ci.yml's `test` job grammar (see the module
    doc); test-2's rules with TEST_SETUP_STEPS and TEST_PYTEST_RUN."""
    problems = [f"test_job_key_refused {key}" for key in job if key not in TEST_JOB_KEYS]
    steps = job.get("steps")
    if not isinstance(steps, list):
        return problems + ["test_job_key_refused steps"]
    for index, step in enumerate(steps):
        label = _test2_step_label(index, step)
        body = _test2_step_body(step)
        if index < len(TEST_SETUP_STEPS):
            if not _same(body, TEST_SETUP_STEPS[index]):
                problems.append(f"test_setup_step_unpinned {label}")
            continue
        if body is None:
            problems.append(f"test_step_run_refused {label}")
            continue
        if any(_same(body, pinned) for pinned in TEST_SETUP_STEPS):
            problems.append(f"test_setup_step_extra {label}")
            continue
        problems.extend(f"test_step_key_refused {label} {key}"
                        for key in step if key not in TEST2_PYTEST_KEYS)
        run = step.get("run")
        if isinstance(run, str) and run.endswith("\n"):
            run = run[:-1]
        if "if" in step and not _same(step["if"], TEST2_PYTEST_IF):
            problems.append(f"test_step_if_refused {label}")
        if not (isinstance(run, str) and (
                TEST_PYTEST_RUN.fullmatch(run)
                or directory_run_ignores(run, TEST_JOB) is not None)):
            problems.append(f"test_step_run_refused {label}")
    problems.extend(f"test_setup_step_unpinned step {index + 1}"
                    for index in range(len(steps), len(TEST_SETUP_STEPS)))
    return problems


def _narrowing_problems(label, data, job_id, job, directory, root):
    """DIRECTORY_RUN_NARROWED lines: environment, configuration or a
    collection hook that could change what the directory run collects."""
    problems = [f"DIRECTORY_RUN_NARROWED {label}: workflow-level {key}"
                for key in ("env", "defaults") if key in data]
    if "defaults" in job:
        problems.append(f"DIRECTORY_RUN_NARROWED {label}: job defaults")
    allowed_env = TEST2_JOB_ENV if job_id == TEST2_JOB else None
    if "env" in job and not _same(job.get("env"), allowed_env):
        problems.append(f"DIRECTORY_RUN_NARROWED {label}: job env")
    config_dirs = pytest_config_dirs([directory + "/conftest.py"])
    below = directory.lower() + "/"
    for path in tracked_files(root):
        if in_pytest_config_search(path, config_dirs):
            problems.append(f"DIRECTORY_RUN_NARROWED {label}: pytest config {path}")
        parent, _sep, name = path.lower().rpartition("/")
        if name != "conftest.py" or not (parent in config_dirs or parent.startswith(below)):
            continue
        try:
            text = (root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            problems.append(f"DIRECTORY_RUN_NARROWED {label}: cannot read {path}: {exc}")
            continue
        words = [word for word in COLLECTION_HOOK_WORDS if word in text]
        if words:
            problems.append(f"DIRECTORY_RUN_NARROWED {label}: {path} names {', '.join(words)}")
    return problems


def directory_run_problems(text, root, vendored, listed):
    """DIRECTORY_RUN_* lines, and the `test` job grammar, for the recipe
    directories the skills inventory lists (`listed`: its (job, path) rows)."""
    data = yaml.load(text, Loader=_StrictUniqueKeyLoader)
    jobs = data["jobs"]
    problems = []
    for job_id, directory, prefix in DIRECTORY_RUNS:
        holders = sorted(job for job, path in listed if path == directory)
        if not holders:
            continue
        label = f"{job_id} {directory}"
        if holders != [job_id]:
            problems.append(f"DIRECTORY_RUN_GRAMMAR {label}: listed under "
                            f"{', '.join(holders)}; only job {job_id} may run it")
        job = jobs.get(job_id)
        if not isinstance(job, dict):
            problems.append(f"DIRECTORY_RUN_GRAMMAR {label}: job {job_id} is missing")
            continue
        token = _directory_token(directory)
        steps = job.get("steps") if isinstance(job.get("steps"), list) else []
        found = [(index, step) for index, step in enumerate(steps)
                 if any(token.search(piece) for piece in _step_texts(step))]
        if len(found) != 1:
            problems.append(f"DIRECTORY_RUN_GRAMMAR {label}: {len(found)} steps "
                            "name the directory; expected 1")
        want = sorted(path for path in vendored if path.startswith(directory + "/"))
        for index, step in found:
            where = f"{label} step {index + 1}"
            if (not isinstance(step, dict) or set(step) != {"name", "if", "run"}
                    or not _same(step.get("if"), DIRECTORY_RUN_IF)):
                problems.append(f"DIRECTORY_RUN_GRAMMAR {where}: keys are not exactly "
                                f"name, if and run with if {DIRECTORY_RUN_IF}")
            run = step.get("run") if isinstance(step, dict) else None
            ignores = directory_run_ignores(run, job_id)
            if ignores is None:
                problems.append(
                    f"DIRECTORY_RUN_GRAMMAR {where}: the run is not `{' '.join(prefix)} "
                    f"{directory} [{DIRECTORY_RUN_IGNORE}<vendored file>]... "
                    f"{' '.join(DIRECTORY_RUN_TAIL)}`")
            elif sorted(ignores) != want:
                problems.append(f"DIRECTORY_RUN_EXCLUSIONS {where}: {DIRECTORY_RUN_IGNORE} "
                                f"names {sorted(ignores)}; the vendored files under "
                                f"{directory} are {want}")
        problems.extend(_narrowing_problems(label, data, job_id, job, directory, root))
        if job_id == TEST_JOB:
            problems.extend(skills_test_job_problems(job))
    return problems


def lanes_pin_members(root):
    """The lanes pin's member paths, read by the real reader; None when there
    is no pin. ValueError when the pin is there but the reader refuses it."""
    try:
        os.lstat(root / LANES_PIN)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(f"unreadable: {exc}") from exc
    try:
        spec = importlib.util.spec_from_file_location(
            "suite_inventory_lanes_pin", LANES_PIN_READER)
        if spec is None:
            raise ImportError(f"cannot load {LANES_PIN_READER}")
        entry = importlib.util.module_from_spec(spec)
        exec(compile(LANES_PIN_READER.read_bytes(), str(LANES_PIN_READER), "exec"),
             entry.__dict__)
        return frozenset(entry.vendor_check().read_pin(root).manifest)
    except Exception as exc:
        raise ValueError(str(exc) or type(exc).__name__) from exc


def drift_step_problems(data, steps_by_id):
    """Check one pin's complete offline and source contracts."""
    problems = [f"VENDORED_DRIFT_STEP workflow-level {key} reaches job {DRIFT_JOB}"
                for key in ("env", "defaults") if key in data]
    job = data["jobs"].get(DRIFT_JOB)
    if not isinstance(job, dict):
        return problems + [f"VENDORED_DRIFT_STEP job {DRIFT_JOB} is missing"]
    problems.extend(f"VENDORED_DRIFT_STEP job {DRIFT_JOB} carries {key}"
                    for key in job if key not in DRIFT_JOB_KEYS)
    steps = job.get("steps") if isinstance(job.get("steps"), list) else []
    for step_id, pinned in steps_by_id.items():
        found = [step for step in steps
                 if isinstance(step, dict) and step.get("id") == step_id]
        if len(found) != 1:
            problems.append(f"VENDORED_DRIFT_STEP {step_id}: {len(found)} steps of job "
                            f"{DRIFT_JOB} carry the id; expected 1")
            continue
        body = {key: value for key, value in found[0].items() if key != "name"}
        if not _same(body, pinned):
            problems.append(f"VENDORED_DRIFT_STEP {step_id}: the step is off its pin "
                            "(id, if, env and run, compared whole)")
    return problems


def _relative_tail(token):
    """A command token as the path it could name from some folder: the part
    before a node id, normalized, with any leading component up to the last
    expansion (`$VAR`, `~`) or `..` dropped. None for an option."""
    token = token.split("::", 1)[0]
    if not token or token.startswith("-"):
        return None
    parts = [part for part in os.path.normpath(token).split("/") if part not in ("", ".")]
    for index in range(len(parts) - 1, -1, -1):
        if "$" in parts[index] or parts[index].startswith("~") or parts[index] == "..":
            parts = parts[index + 1:]
            break
    return "/".join(parts)


def _glob_hits(tail, path, folders):
    targets = [path] + (_folders_above(path) if folders else [])
    return any(fnmatch.fnmatchcase(target, tail) or fnmatch.fnmatchcase(target, "*/" + tail)
               for target in targets)


def _folders_above(path):
    parts = path.split("/")[:-1]
    return ["/".join(parts[:end]) for end in range(1, len(parts) + 1)]


def _names_file(token, path):
    """True when a command token could name the file `path`. A glob counts
    when it holds a letter or digit: a bare pattern such as `*//*` in a shell
    test is not a path."""
    tail = _relative_tail(token)
    if not tail:
        return False
    if any(char in tail for char in GLOB_CHARS):
        return (any(char.isalnum() for char in tail)
                and _glob_hits(tail, path, folders=False))
    return ("/" + path).endswith("/" + tail)


def _pytest_covers(token, path):
    """True when a pytest operand could collect `path`: the root, a folder
    above it, the file, or a node id in it, from any folder."""
    tail = _relative_tail(token)
    if tail is None:
        return False
    if tail == "":
        return True
    if any(char in tail for char in GLOB_CHARS):
        return _glob_hits(tail, path, folders=True)
    return ("/" + tail + "/") in ("/" + path + "/")


def _names_runner(text):
    """True when `text`, lowercased and with backslash-newline, quotes and
    backslashes deleted, holds pytest, py.test or unittest. No word
    boundary: pytest_shard and pytest.skip name a runner too."""
    text = str(text).lower().replace("\\\n", "")
    for char in RUNNER_QUOTES:
        text = text.replace(char, "")
    return any(name in text for name in RUNNER_NAMES)


def _runner_mentions(value, where):
    """(where, kind) for each key ("key") or scalar ("value") under `value`
    that names a runner; `where` is its path of keys and list indices."""
    if isinstance(value, dict):
        for key, item in value.items():
            if _names_runner(key):
                yield where + (key,), "key"
            yield from _runner_mentions(item, where + (key,))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _runner_mentions(item, where + (index,))
    elif value is not None and _names_runner(value):
        yield where, "value"


def _runner_place(profile, jobs, where, kind):
    """Where a runner is named: "name" for a job or step name, "env" for a
    recipe job's PYTEST_TIMEOUT key, "run" for a step's run, or None for any
    other place."""
    if len(where) < 3 or where[0] != "jobs" or not isinstance(jobs, dict):
        return None
    job = jobs.get(where[1])
    if not isinstance(job, dict):
        return None
    rest = where[2:]
    if kind == "value" and rest == ("name",):
        return "name"
    if (kind == "key" and rest == ("env", RUNNER_ENV_KEY)
            and (profile, where[1]) in RUNNER_ENV_JOBS):
        return "env"
    steps = job.get("steps")
    if (kind == "value" and len(rest) == 3 and rest[0] == "steps"
            and isinstance(steps, list) and isinstance(rest[1], int)
            and rest[2] in ("name", "run") and isinstance(steps[rest[1]], dict)):
        return rest[2]
    return None


def runner_place_problems(profile, data):
    """(where, how) for each place one workflow names a runner outside the
    VENDORED_RUN rule, and for each step whose run names one under a
    `shell`, `container` or `defaults` (see the module doc)."""
    jobs = data.get("jobs")
    found, run_steps = [], []
    for top in RUNNER_WALK_KEYS:
        if top not in data:
            continue
        for where, kind in _runner_mentions(data[top], (top,)):
            place = _runner_place(profile, jobs, where, kind)
            if place == "run":
                run_steps.append((where[1], where[3]))
            elif place is None:
                found.append((f"at {'/'.join(str(part) for part in where)}",
                               f"names a runner in a {kind} outside a job or step name, "
                               f"a step run and a recipe job's {RUNNER_ENV_KEY} key"))
    for job_id, index in dict.fromkeys(run_steps):
        job = jobs[job_id]
        label = f"{job_id} step {index + 1}"
        for key in RUNNER_SCOPE_KEYS:
            if key in job["steps"][index]:
                found.append((label, f"names a runner in a step that sets {key}"))
            if key in job:
                found.append((label, f"names a runner in a job that sets {key}"))
        if "defaults" in data:
            found.append((label, "names a runner in a workflow that sets defaults"))
    return found


def _run_lines(run):
    """Join backslash continuations except on comment lines."""
    lines = []
    pending = ""
    parts = run.split("\n")
    for i, part in enumerate(parts):
        line = pending + part
        if i + 1 < len(parts) and line.endswith("\\") and not line.lstrip(" \t").startswith("#"):
            pending = line[:-1]
        else:
            lines.append(line.strip(" \t"))
            pending = ""
    return lines


def _runner_form(line):
    """The pytest paths of the RUNNER_LINES form `line` fully matches (empty
    for a form that runs no pytest), or None when it matches none."""
    for _name, form in RUNNER_LINES:
        match = form.fullmatch(line)
        if match:
            paths = match.groupdict().get("paths")
            return tuple(paths.split()) if paths else ()
    return None


def _run_words(line):
    """The words of a run line that may name a file: quote characters
    deleted, each `{...}` group replaced by `*`, then split on whitespace and
    shell punctuation; a dotted word is also read as a module's file."""
    for char in RUNNER_QUOTES:
        line = line.replace(char, "")
    braced = BRACE_GROUP.sub("*", line)
    while braced != line:
        line, braced = braced, BRACE_GROUP.sub("*", braced)
    words = RUN_WORD.findall(line)
    return words + [word.replace(".", "/") + ".py" for word in words
                    if "." in word and "/" not in word]


def _step_vendored_runs(profile, job_id, step, vendored):
    """[(path, how)] for each vendored file one step could run: a key or
    value naming it, a recipe directory run without its --ignore=, a runner
    line off the listed forms, a word naming it, or a pytest form path
    covering it."""
    if not isinstance(step, dict):
        return []
    found = []
    run = step.get("run")
    ignores = (directory_run_ignores(run, job_id)
               if profile == DRIFT_WORKFLOW and isinstance(run, str) else None)
    texts = list(_step_texts({key: value for key, value in step.items() if key != "run"}))
    if isinstance(run, str):
        texts.append(run if ignores is None else " ".join(
            token for token in run.split(" ")
            if not token.startswith(DIRECTORY_RUN_IGNORE)))
    for path in sorted(vendored):
        if any(path in piece for piece in texts):
            found.append((path, "names it"))
    if ignores is not None:
        directory = next(d for job, d, _prefix in DIRECTORY_RUNS if job == job_id)
        found.extend((path, f"runs {directory} without {DIRECTORY_RUN_IGNORE}{path}")
                     for path in sorted(vendored)
                     if path.startswith(directory + "/") and path not in ignores)
        return found
    if not isinstance(run, str):
        return found
    for line in _run_lines(run):
        paths = _runner_form(line) if _names_runner(line) else ()
        if paths is None:
            found.extend((path, f"names a runner on a line that is not a listed form: `{line}`")
                         for path in sorted(vendored))
            continue
        if line.startswith("#"):
            continue
        words = _run_words(line)
        for path in sorted(vendored):
            if any(_names_file(word, path) for word in words):
                found.append((path, f"names it in `{line}`"))
                continue
            token = next((token for token in paths if _pytest_covers(token, path)), None)
            if token is not None:
                found.append((path, f"runs pytest on {token}"))
    return found


def vendored_run_problems(sources, vendored, actual):
    """VENDORED_RUN lines: every way a step of either workflow, or the
    nested test-lib.sh run, could still run a vendored file."""
    problems = []
    for profile, (text, _inventory) in sorted(sources.items()):
        data = yaml.load(text, Loader=_StrictUniqueKeyLoader)
        for where, how in runner_place_problems(profile, data):
            problems.extend(f"VENDORED_RUN {path}: {profile} {where} {how}"
                            for path in sorted(vendored))
        for job_id, job in data["jobs"].items():
            job = job if isinstance(job, dict) else {}
            steps = job.get("steps") if isinstance(job.get("steps"), list) else []
            for index, step in enumerate(steps):
                for path, how in _step_vendored_runs(profile, job_id, step, vendored):
                    problems.append(f"VENDORED_RUN {path}: {profile} {job_id} "
                                    f"step {index + 1} {how}")
        for path in sorted(set(actual.get(profile, {}).get("test/nested", [])) & vendored):
            problems.append(f"VENDORED_RUN {path}: {NESTED_HOST} runs it")
    return list(dict.fromkeys(problems))


def inventory_pins(root, tracked):
    """Map each pin to (members, suite record, drift steps).

    Standalone inventories predate the descriptor and executable list. Once
    any control is present, a missing authority must not restore that mode.
    """
    controls = ("vendor-parts.json", "scripts/ci/part-suite-state.json",
                "scripts/part_resolver.py", ".lanes-executables", "loop-seats-vendor.pin",
                ".loop-seats-manifest", ".loop-seats-executables")
    if not any(p in tracked or os.path.lexists(root / p) for p in controls):
        try:
            pinned = lanes_pin_members(root)
        except ValueError as exc:
            raise ValueError(f"{LANES_PIN}: the lanes pin reader refuses it: {exc}") from exc
        return {} if pinned is None else {"lanes": (pinned, None, DRIFT_STEPS)}
    try:
        loader = runpy.run_path(str(LANES_PIN_READER))["load_private"]
        resolver = loader("_inventory_parts", LANES_PIN_READER.with_name("part_resolver.py"))
    except (OSError, ImportError, SyntaxError, KeyError, AttributeError) as exc:
        raise ValueError(f"resolver_missing: {exc}") from exc
    result = resolver.resolve(resolver.IndexView(root))
    pins = {}
    for name, pin in result.pins.items():
        drift = result.parts[name]["drift"]
        steps = {step["id"]: step for step in (drift["offline"], drift["source"])}
        # The resolver pins the joint command literally. Anchor lanes here
        # so co-editing its descriptor and YAML cannot weaken its fetch.
        if name == resolver.LANES and not _same(steps, DRIFT_STEPS):
            raise ValueError("VENDORED_DRIFT_STEP lanes: descriptor off its pin")
        pins[name] = (pin.manifest.keys(), result.records[name], steps)
    return pins


def vendored_problems(root, sources, rows, states, candidates):
    """Every VENDORED_ line but the grammar's (see the module doc).

    `rows` maps each profile to its inventory's vendored rows, `states` to
    registration_problems' result, and `candidates` lists the tracked
    test-shaped files."""
    vendored = frozenset().union(*rows.values())
    problems = []
    for path in sorted(vendored):
        holders = sorted(profile for profile in rows if path in rows[profile])
        if len(holders) > 1:
            problems.append(f"VENDORED_CROSS_INVENTORY {path}: vendored in the "
                            f"{' and '.join(holders)} inventories")
    for profile, state in sorted(states.items()):
        explicit, _actual, exempt, known = state[:4]
        listed = {path: sorted(job for job, row in explicit if row == path)
                  for _job, path in explicit}
        for path in sorted(vendored):
            if path in exempt or path in known:
                kind = "exempt" if path in exempt else "known-orphan"
                problems.append(f"VENDORED_CONFLICT {path}: also {kind} in the "
                                f"{profile} inventory")
            if path in listed:
                problems.append(f"VENDORED_CONFLICT {path}: also a suite of {profile} "
                                f"job {', '.join(listed[path])}")
    if vendored:
        problems.extend(vendored_run_problems(
            sources, vendored, {profile: state[1] for profile, state in states.items()}))
    tracked = set(tracked_files(root))
    try:
        pins = inventory_pins(root, tracked)
    except (OSError, ValueError, RuntimeError) as exc:
        return problems + [f"VENDORED_PIN {exc}"]
    if not pins and vendored:
        problems.append(f"VENDORED_PIN {LANES_PIN}: absent while {len(vendored)} vendored row(s) exist")
    owners = {path: name for name, (members, _, _) in pins.items() for path in members}
    tests = set(candidates)
    for path in sorted(vendored):
        if path not in tracked or not (root / path).is_file() or (root / path).is_symlink():
            problems.append(f"VENDORED_ABSENT {path}: not a tracked regular file")
        elif path not in owners:
            problems.append(f"VENDORED_NOT_PINNED {path}: not a member of any active pin")
        elif path not in tests:
            problems.append(f"VENDORED_NOT_A_TEST {path}: a {owners[path]} member that "
                            "is not a test-shaped file")
    workflow = None
    for name, (members, record, steps) in pins.items():
        transferred = members & vendored
        suites = members & tests if record is None else {m["path"] for m in record["members"]}
        public = bool(transferred) if record is None else record["state"] == "vendored"
        if record is not None and transferred != (suites if public else set()):
            problems.append(f"VENDORED_STATE {name}: {record['state']} disagrees with vendored rows")
        for profile, state in sorted(states.items()):
            exempt, known = state[2:4]
            for path in sorted(members & known.keys()):
                problems.append(f"VENDORED_PINNED_EXEMPTION {path}: known-orphan on a "
                                f"{name} member ({profile} inventory)")
            for path in sorted(members & exempt.keys()):
                if name == "lanes" and not public and not transferred and path in PINNED_EXEMPT_BEFORE_CUTOVER:
                    continue
                problems.append(f"VENDORED_PINNED_EXEMPTION {path}: exempt on a "
                                f"{name} member ({profile} inventory)")
        if not transferred and not (public and suites):
            continue
        if workflow is None:
            workflow = yaml.load(sources[DRIFT_WORKFLOW][0], Loader=_StrictUniqueKeyLoader)
        problems.extend(drift_step_problems(workflow, steps))
        problems.extend(f"VENDORED_SET {path}: a pinned test that is not vendored; "
                        f"transfer every {name} test or none" for path in sorted(suites - transferred))
    return problems


# ---- the suites run in numbered shards ----
# The closed list of suites split into numbered shards, each with its shard
# count. The partition rule (partition_problems) reads it. The run-time proof
# in scripts/tests/test_pytest_shard.py (R6) keeps its own copy, R6_SUITES,
# and test_r6_proves_exactly_the_checkers_list holds the two equal, so a
# suite joins, leaves or changes its count by a reviewed edit of both.
SHARDED_SUITES = (
    ("scripts/tests/test_review_run_loop.py", 3),
    ("scripts/tests/test_merge_pr.py", 2),
    ("scripts/tests/test_roll_land_post_ready.py", 2),
)

# ---- the review dispatcher shards (CI52) ----
# The suite split across macOS jobs, the shard count, and the jobs with the
# shard each one runs: seeded here, never read from the workflow, so a
# workflow that drops a shard job or its spec is refused rather than read as
# a smaller partition. Changing any of these is a reviewed edit.
SHARD_SUITE = "scripts/tests/test_review_run_loop.py"
SHARD_N = dict(SHARDED_SUITES)[SHARD_SUITE]
SHARD_JOBS = (("test", 1), ("test-review-2", 2), ("test-review-3", 3))
SHARD_PLUGIN_FILE = "scripts/ci/pytest_shard.py"
SHARD_PLUGIN_NAME = "pytest_shard"
# The names pytest reads its configuration from, in its own search order.
# One in the directory of a path argument or any parent can narrow what
# collects (python_files, python_functions, testpaths, ...) with no flag on
# the command, so none may be tracked where pytest looks for the shard suite
# or for the shard plugin's own tests, which run without the plugin.
PYTEST_CONFIG_NAMES = ("pytest.toml", ".pytest.toml", "pytest.ini",
                       ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")
SHARD_CONFIG_GUARDED = (tuple(suite for suite, _count in SHARDED_SUITES)
                        + ("scripts/tests/test_pytest_shard.py",))
SHARD_JOB_KEYS = ("name", "runs-on", "needs", "if", "timeout-minutes", "steps")
# The two steps before the suite step, key for key. An actions/checkout bump
# edits the first one here in the same change.
SHARD_SETUP_STEPS = (
    {"name": "Check out the repository", "uses": "actions/checkout@v7"},
    {"name": "Host python3 (no setup-python on self-hosted macOS — see comment)",
     "run": "python3 --version && which python3"},
)
SHARD_SUITE_STEP_KEYS = ("name", "if", "run")
SHARD_SUITE_STEP_NAME = "Run review dispatcher tests"
SHARD_SUITE_STEP_IF = "${{ !cancelled() }}"
SHARD_FLOOR = re.compile(r"[1-9][0-9]*")
# The suite step's command, token by token: None is a floor (F), "<spec>" is
# the job's own I/3.
SHARD_GRAMMAR = (
    "bash", "scripts/ci/run-suite.sh", "--min-tests", None, "--",
    "python3", "-m", "pytest", "-q", "-p", "no:cacheprovider",
    "-p", "scripts.ci.pytest_shard", "--ci-shard", "<spec>",
    "--ci-shard-floor", None, SHARD_SUITE,
)


def _shard_grammar_floors(command, spec):
    """(min-tests, floor) when `command` is SHARD_GRAMMAR for `spec`, split
    on single spaces; None otherwise."""
    tokens = command.split(" ")
    if len(tokens) != len(SHARD_GRAMMAR):
        return None
    floors = []
    for token, want in zip(tokens, SHARD_GRAMMAR):
        if want is None:
            if not SHARD_FLOOR.fullmatch(token):
                return None
            floors.append(token)
        elif token != (spec if want == "<spec>" else want):
            return None
    return tuple(floors)


def _runs_shard_suite(step):
    run = step.get("run") if isinstance(step, dict) else None
    return isinstance(run, str) and SHARD_SUITE in command_suites(run)


def _shard_command_problem(job_id, spec, command):
    """The first refusal for one shard job's suite step, or None."""
    tokens = command.split()
    specs = tokens.count("--ci-shard")
    floors = tokens.count("--ci-shard-floor")
    other = [token for token in tokens if "--ci-shard" in token
             and token not in ("--ci-shard", "--ci-shard-floor")]
    if specs != 1 or floors != 1 or other:
        return (f"SHARD_SPEC_COUNT {job_id}: the suite step has {specs} "
                f"--ci-shard and {floors} --ci-shard-floor, other "
                f"{other}; expected exactly one of each")
    got = tokens[tokens.index("--ci-shard") + 1] if (
        tokens.index("--ci-shard") + 1 < len(tokens)) else ""
    if got != spec:
        return f"SHARD_BAD_SPEC {job_id}: --ci-shard {got}, expected {spec}"
    found = _shard_grammar_floors(command, spec)
    if found is None:
        return (f"SHARD_COMMAND_GRAMMAR {job_id}: the suite step is not "
                f"`{' '.join('<F>' if t is None else spec if t == '<spec>' else t for t in SHARD_GRAMMAR)}`")
    min_tests, floor = found
    if min_tests != floor:
        return (f"SHARD_FLOOR_MISMATCH {job_id}: --min-tests {min_tests} "
                f"!= --ci-shard-floor {floor}")
    return None


def _shard_job_shape(job_id, job):
    """SHARD_JOB_KEYS and SHARD_STEPS lines for one present shard job."""
    problems = [f"SHARD_JOB_KEYS {job_id}: key {key} is not allowed"
                for key in job if key not in SHARD_JOB_KEYS]
    problems.extend(f"SHARD_JOB_KEYS {job_id}: key {key} is missing"
                    for key in SHARD_JOB_KEYS if key not in job)
    steps = job.get("steps")
    if not isinstance(steps, list):
        problems.append(f"SHARD_STEPS {job_id}: steps is not a list")
        return problems
    if len(steps) != len(SHARD_SETUP_STEPS) + 1:
        problems.append(f"SHARD_STEPS {job_id}: {len(steps)} steps, expected "
                        f"{len(SHARD_SETUP_STEPS) + 1}")
    for index, pinned in enumerate(SHARD_SETUP_STEPS):
        if index < len(steps) and not _same(steps[index], pinned):
            problems.append(f"SHARD_STEPS {job_id}: step {index + 1} is not "
                            f"the pinned {json.dumps(pinned['name'], ensure_ascii=False)} step")
    at = len(SHARD_SETUP_STEPS)
    if at < len(steps):
        step = steps[at]
        if not (isinstance(step, dict)
                and set(step) == set(SHARD_SUITE_STEP_KEYS)
                and _same(step.get("name"), SHARD_SUITE_STEP_NAME)
                and _same(step.get("if"), SHARD_SUITE_STEP_IF)
                and isinstance(step.get("run"), str)):
            problems.append(
                f"SHARD_STEPS {job_id}: step {at + 1} is not the pinned suite "
                f"step (keys name, if, run; name {SHARD_SUITE_STEP_NAME!r}; "
                f"if {SHARD_SUITE_STEP_IF!r})")
    return problems


def shard_workflow_problems(text, listed):
    """Every SHARD_* line for the workflow `text` and the inventory's
    (job, path) pairs `listed` (see the module doc)."""
    data = yaml.load(text, Loader=_StrictUniqueKeyLoader)
    jobs = data["jobs"]
    problems = [f"SHARD_ENV {key}: a workflow-level {key} reaches the "
                "review shard jobs" for key in ("env", "defaults") if key in data]
    seeded = dict(SHARD_JOBS)
    for job_id, index in SHARD_JOBS:
        spec = f"{index}/{SHARD_N}"
        job = jobs.get(job_id)
        job_map = job if isinstance(job, dict) else {}
        steps = job_map.get("steps")
        steps = steps if isinstance(steps, list) else []
        job_if = _yaml_value_to_text(job_map.get("if"))
        suite_steps = [
            step for step in steps
            if _runs_shard_suite(step) and not if_never_true(job_if)
            and not if_never_true(_yaml_value_to_text(step.get("if")))]
        if not isinstance(job, dict) or not suite_steps:
            problems.append(f"SHARD_MISSING {job_id} {spec}: no enabled step "
                            f"runs {SHARD_SUITE}")
        for step in suite_steps:
            problem = _shard_command_problem(job_id, spec, step["run"])
            if problem is not None:
                problems.append(problem)
        if isinstance(job, dict):
            problems.extend(_shard_job_shape(job_id, job))
    suite_at = len(SHARD_SETUP_STEPS)
    for job_id, job in jobs.items():
        steps = job.get("steps") if isinstance(job, dict) else None
        for index, step in enumerate(steps if isinstance(steps, list) else []):
            if not _runs_shard_suite(step):
                continue
            if job_id in seeded and index == suite_at:
                continue
            problems.append(
                f"SHARD_ALSO_UNSHARDED {job_id}: step {index + 1} runs "
                f"{SHARD_SUITE} outside the pinned shard step")
    listing = sorted(job for job, path in listed if path == SHARD_SUITE)
    if listing != sorted(seeded):
        problems.append(
            f"SHARD_INVENTORY: {SHARD_SUITE} is listed under "
            f"{', '.join(listing) or 'no job'}; expected exactly "
            f"{', '.join(job for job, _index in SHARD_JOBS)}")
    return problems


# The one shape a shard step of a SHARDED_SUITES suite may have: these keys,
# this `if`, and SHARD_GRAMMAR with the suite in the last place and any I/N
# spec, which partition_problems then holds to the suite's count.
PARTITION_STEP_KEYS = SHARD_SUITE_STEP_KEYS
PARTITION_STEP_IF = SHARD_SUITE_STEP_IF
PARTITION_SPEC = re.compile(r"([1-9])/([1-9])")


def _partition_grammar(suite):
    return SHARD_GRAMMAR[:-1] + (suite,)


def _partition_grammar_text(suite):
    return " ".join("<F>" if token is None else "<I>/<N>" if token == "<spec>"
                    else token for token in _partition_grammar(suite))


def _partition_command(command, suite):
    """(spec, min-tests, floor) when `command`, split on single spaces, is
    the shard grammar for `suite` with some I/N spec; None otherwise."""
    grammar = _partition_grammar(suite)
    tokens = command.split(" ")
    if len(tokens) != len(grammar):
        return None
    spec, floors = None, []
    for token, want in zip(tokens, grammar):
        if want is None:
            if not SHARD_FLOOR.fullmatch(token):
                return None
            floors.append(token)
        elif want == "<spec>":
            if not PARTITION_SPEC.fullmatch(token):
                return None
            spec = token
        elif token != want:
            return None
    return spec, floors[0], floors[1]


def _step_texts(value):
    """Every key and scalar in a step, as text, so a mention anywhere in it
    (run, if, env, with) is seen."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _step_texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _step_texts(item)
    elif value is not None:
        yield str(value)


def partition_problems(text, listed, long_jobs):
    """Every PARTITION_* line for the workflow `text`, the inventory's
    (job, path) pairs `listed` and its long jobs (see the module doc)."""
    data = yaml.load(text, Loader=_StrictUniqueKeyLoader)
    jobs = data["jobs"]
    problems = []
    for suite, count in SHARDED_SUITES:
        found = []
        for job_id, job in jobs.items():
            steps = job.get("steps") if isinstance(job, dict) else None
            for index, step in enumerate(steps if isinstance(steps, list) else []):
                if any(suite in piece for piece in _step_texts(step)):
                    found.append((str(job_id), index + 1, step))
        if len(found) != count:
            where = ", ".join(f"{job_id} step {number}"
                              for job_id, number, _step in found) or "none"
            problems.append(f"PARTITION_COUNT {suite}: {len(found)} step(s) "
                            f"run it ({where}); expected {count}")
        shards = {}
        for job_id, number, step in found:
            where = f"{suite} {job_id} step {number}"
            if not isinstance(step, dict) or set(step) != set(PARTITION_STEP_KEYS):
                keys = (sorted(str(key) for key in step) if isinstance(step, dict)
                        else type(step).__name__)
                problems.append(f"PARTITION_STEP_KEYS {where}: keys {keys}; "
                                "expected exactly name, if, run")
                continue
            if not _same(step.get("if"), PARTITION_STEP_IF):
                problems.append(f"PARTITION_STEP_IF {where}: if "
                                f"{step.get('if')!r} is not {PARTITION_STEP_IF!r}")
            run = step.get("run")
            parsed = _partition_command(run, suite) if isinstance(run, str) else None
            if parsed is None:
                problems.append(f"PARTITION_COMMAND_GRAMMAR {where}: the step is "
                                f"not `{_partition_grammar_text(suite)}`")
                continue
            spec, min_tests, floor = parsed
            index, of = (int(part) for part in spec.split("/"))
            if of != count or not 1 <= index <= count:
                problems.append(f"PARTITION_BAD_SPEC {where}: --ci-shard {spec}, "
                                f"expected I/{count} with I from 1 to {count}")
                continue
            if min_tests != floor:
                problems.append(f"PARTITION_FLOOR_MISMATCH {where}: --min-tests "
                                f"{min_tests} != --ci-shard-floor {floor}")
            shards.setdefault(index, []).append(job_id)
        for index in range(1, count + 1):
            holders = shards.get(index, [])
            if not holders:
                problems.append(f"PARTITION_MISSING {suite} {index}/{count}: "
                                "no shard step runs it")
            elif len(holders) > 1:
                problems.append(f"PARTITION_REPEATED {suite} {index}/{count}: "
                                f"run in {', '.join(holders)}")
        holding = sorted({job_id for job_id, _number, _step in found})
        for job_id in holding:
            if job_id not in long_jobs:
                problems.append(f"PARTITION_TIER {suite} {job_id}: a job holding "
                                "a shard is not long in the inventory")
            job = jobs.get(job_id)
            problems.extend(
                f"PARTITION_JOB_KEYS {suite} {job_id}: key {key} is not allowed"
                for key in (job if isinstance(job, dict) else {})
                if key not in SHARD_JOB_KEYS)
        listing = sorted(job for job, path in listed if path == suite)
        if listing != holding:
            problems.append(
                f"PARTITION_INVENTORY {suite}: listed under "
                f"{', '.join(listing) or 'no job'}; its shard steps are in "
                f"{', '.join(holding) or 'no job'}")
    return problems


def pytest_config_dirs(paths=SHARD_CONFIG_GUARDED):
    """Every directory pytest searches for a config file for `paths`, in
    lower case, "" being the repository root."""
    dirs = set()
    for path in paths:
        parts = path.lower().split("/")[:-1]
        for end in range(len(parts) + 1):
            dirs.add("/".join(parts[:end]))
    return dirs


def in_pytest_config_search(path, dirs):
    """True when the tracked `path` is a pytest config file in one of
    `dirs`, compared ignoring letter case (a case-insensitive checkout finds
    `PyTest.ini` as `pytest.ini`)."""
    head, _sep, name = path.lower().rpartition("/")
    return name in PYTEST_CONFIG_NAMES and head in dirs


def shard_plugin_problems(root: Path) -> list[str]:
    """The shard plugin's tracked-file rules. Raises RuntimeError when
    `git ls-files` fails."""
    paths = tracked_files(root)
    problems = []
    if SHARD_PLUGIN_FILE not in paths:
        problems.append(f"shard_plugin_file_missing {SHARD_PLUGIN_FILE}")
    problems.extend(
        f"shard_plugin_shadowable {path}" for path in sorted(paths)
        if path != SHARD_PLUGIN_FILE
        and in_plugin_import_chain(path, SHARD_PLUGIN_NAME))
    problems.extend(
        f"shard_launcher_shadowable {path}" for path in sorted(paths)
        if in_launcher_import_chain(path))
    dirs = pytest_config_dirs()
    problems.extend(
        f"shard_pytest_config {path}" for path in sorted(paths)
        if in_pytest_config_search(path, dirs))
    return problems


def tracked_test_files(root: Path) -> list[str]:
    """Every tracked test-shaped file outside a `fixtures` directory.

    Raises RuntimeError when git cannot list the files: orphan detection
    must never quietly see an empty repository.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--", *TEST_PATHSPECS],
            capture_output=True, text=True, check=True)
    except (subprocess.SubprocessError, OSError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise RuntimeError(
            f"git ls-files failed in {root}: "
            f"{' '.join(str(detail).split())}") from exc
    found = []
    for line in proc.stdout.splitlines():
        path = line.strip()
        if path and "fixtures" not in Path(path).parts:
            found.append(path)
    return sorted(dict.fromkeys(found))


def is_covered(path: str, listed_paths: set, listed_dirs: set) -> bool:
    if path in listed_paths:
        return True
    return bool(PYTEST_FILE.search(path)) and any(
        path.startswith(f"{d}/") for d in listed_dirs)


def orphan_suites(root: Path, covered_paths: set, covered_dirs: set,
                  accepted: set) -> list[str]:
    return sorted(
        path for path in tracked_test_files(root)
        if path not in accepted
        and not is_covered(path, covered_paths, covered_dirs))


def exemption_problems(root, exempt, known, covered_paths, covered_dirs):
    problems = []
    for path in sorted(exempt):
        if not (root / path).is_file():
            problems.append(f"ABSENT_EXEMPTION {path}: the file does not exist")
        elif is_covered(path, covered_paths, covered_dirs):
            problems.append(
                f"STALE_EXEMPTION {path}: a listed suite already runs it")
    for path in sorted(known):
        if not (root / path).is_file():
            problems.append(
                f"STALE_KNOWN_ORPHAN {path}: the file no longer exists")
        elif is_covered(path, covered_paths, covered_dirs):
            problems.append(
                f"STALE_KNOWN_ORPHAN {path}: it now has a caller; "
                "drop the known-orphan line")
    return problems


DISCOVERY_ROOT = "scripts/tests"
DISCOVERY_JOB = "test-portable"
DISCOVERY_IF = "${{ !cancelled() }}"
DISCOVERY_COMMAND = "python3 scripts/ci/check-suite-inventory.py --run-discovered test-portable"
# Complete file bytes, not a collection-hook recognizer. Updating a pin requires
# reviewing import closure and dynamic/plugin-loading mechanisms as well.
DISCOVERY_CONFTEST_SHA256 = {
    "scripts/tests/conftest.py": "87596032abfccf8743e634b92662c8e9b460bcf7ea213f5beaa76c4ae8006b90",
}


def directory_registration_problems(root, listed, long_jobs):
    directories = [(job, path) for job, path in listed
                   if path == DISCOVERY_ROOT or (root / path).is_dir()]
    if directories != [(DISCOVERY_JOB, DISCOVERY_ROOT)]:
        return [f"DISCOVERY_DIRECTORY expected test-portable scripts/tests; got {directories!r}"]
    if DISCOVERY_JOB in long_jobs:
        return ["DISCOVERY_DIRECTORY test-portable scripts/tests cannot be long"]
    return []


def discovery_context_problems(job_id, job):
    problems = []
    for key in ("env", "if", "needs", "continue-on-error", "strategy"):
        if key in job:
            problems.append(f"DISCOVERY_CONTEXT {job_id}: hosting-job {key} override")
    if _run_overrides(job.get("defaults")):
        problems.append(f"DISCOVERY_CONTEXT {job_id}: defaults.run override")
    return problems


def names_checker(command):
    """Conservative lexical tripwire; deliberately not a shell interpreter."""
    visible = "".join(c for c in command if c not in "'\"\\$" and not c.isspace())
    return "check-suite-inventory" in visible


def discovery_workflow_problems(text, profile):
    """Admit raw step scalars before enabled-step filtering or shell parsing."""
    jobs = _parse_jobs_from_yaml(text)
    data = yaml.load(text, Loader=_StrictUniqueKeyLoader)
    problems = []
    if profile == "ci":
        if _run_overrides(data.get("defaults")):
            problems.append("DISCOVERY_CONTEXT workflow: defaults.run override")
        if "env" in data:
            problems.append("DISCOVERY_CONTEXT workflow: env override")
    dispatches, parities = [], []
    parity_job = DISCOVERY_JOB if profile == "ci" else "lint"
    parity_command = CHECK_COMMAND if profile == "ci" else SKILLS_CHECK_COMMAND
    for job_id, job in jobs:
        if not isinstance(job, dict):
            continue
        if profile == "ci" and job_id == DISCOVERY_JOB:
            problems.extend(discovery_context_problems(job_id, job))
        steps = job.get("steps")
        for index, step in enumerate(steps if isinstance(steps, list) else []):
            if not isinstance(step, dict):
                continue
            command = step.get("run")
            if not isinstance(command, str):
                continue
            label = f"{profile} {job_id} {step.get('name', f'step {index + 1}')}"
            if command == DISCOVERY_COMMAND:
                dispatches.append(job_id)
                if job_id != DISCOVERY_JOB:
                    problems.append(f"DISCOVERY_HOST host {job_id}: expected {DISCOVERY_JOB}")
                if set(step) != {"name", "if", "run"}:
                    problems.append(f"DISCOVERY_STEP {label}: keys {sorted(step)}")
                if step.get("if") != DISCOVERY_IF:
                    problems.append(f"DISCOVERY_CONDITION {label}: expected {DISCOVERY_IF}")
            elif command == parity_command and job_id == parity_job:
                parities.append(job_id)
            elif names_checker(command):
                problems.append(f"DISCOVERY_COMMAND {label}: noncanonical checker text {command!r}")
    expected = 1 if profile == "ci" else 0
    if len(dispatches) != expected:
        problems.append(f"DISCOVERY_COUNT {DISCOVERY_JOB}: expected {expected} dispatch, got {len(dispatches)} in {profile}; hosts {dispatches!r}")
    if len(parities) != 1:
        problems.append(f"DISCOVERY_PARITY {profile} {parity_job}: expected 1 exact parity, got {len(parities)}")
    return problems


def registration_problems(root, profile, text, inventory_text, *, validate_files=True,
                          vendored=frozenset()):
    """Validate explicit evidence before it can remove an automatic candidate."""
    listed, long_jobs = inventory_entries(inventory_text)
    exempt, known, problems = inventory_exemptions(inventory_text)
    problems.extend(discovery_workflow_problems(text, profile))
    actual = workflow_suites(text)
    check_job = DISCOVERY_JOB if profile == "ci" else "lint"
    check_command = CHECK_COMMAND if profile == "ci" else SKILLS_CHECK_COMMAND
    if profile == "ci":
        actual["test/nested"] = [
            f"{NESTED_DIR}/{n}" for n in NESTED.findall((root / NESTED_HOST).read_text())]
        problems.extend(directory_registration_problems(root, listed, long_jobs))
    if not any(step.job == check_job and step.enabled and
               step.command == check_command for step in workflow_steps(text)):
        problems.append(f"MISSING_CHECK {check_job} suite inventory parity")
    explicit = [(job, path) for job, path in listed
                if not (profile == "ci" and path == DISCOVERY_ROOT)]
    seen = Counter(explicit)
    for (job, path), n in sorted(seen.items()):
        if n > 1:
            problems.append(f"DUPLICATE {job} {path}: listed {n} times in the inventory")
    for job, paths in actual.items():
        for path, n in Counter(paths).items():
            if n > 1:
                problems.append(f"DUPLICATE {job} {path}: invoked {n} times")
        for path in sorted(set(paths)):
            if (job, path) not in seen:
                problems.append(f"UNLISTED {job} {path}")
    for path, jobs in sorted(cross_job_duplicates(text).items()):
        problems.append(
            f"DUPLICATE {path}: the same command runs it in jobs {', '.join(jobs)}")
    for job, path in sorted(seen):
        if path not in actual.get(job, []):
            problems.append(f"MISSING {job} {path}")
        exists = (root / path).is_file() or (
            profile == "skills" and (root / path).is_dir())
        if not exists:
            problems.append(f"ABSENT {job} {path}")
    problems.extend(neutering_problems(text, check_job, check_command))
    problems.extend(unproved_exemptions(exempt, listed, text))
    problems.extend(gate_condition_problems(text, long_jobs, profile))
    if profile == "ci":
        problems.extend(heavy_shard_problems(text))
        problems.extend(shard_workflow_problems(text, listed))
        problems.extend(partition_problems(text, listed, long_jobs))
        problems.extend(lanes_recipe_problems(text, root, vendored))
        if validate_files:
            problems.extend(shard_plugin_problems(root))
    else:
        problems.extend(heavy_shard_problems(
            text, SKILLS_RUNS_ON_ALLOWLIST, SKILLS_HEAVY_SHARD_JOBS))
        problems.extend(test2_timeout_problems(text, root))
        problems.extend(directory_run_problems(text, root, vendored, explicit))
    return explicit, actual, exempt, known, problems


def automatic_plan(candidates, covered_paths, covered_dirs, accepted):
    return sorted(path for path in candidates if path.startswith(DISCOVERY_ROOT + "/")
                  and not is_covered(path, covered_paths, covered_dirs)
                  and path not in accepted)


def pinned_import_problems(label, data):
    """Audit imports of the exact admitted bytes without executing them."""
    problems = []
    try:
        tree = ast.parse(data, filename=label)
    except (SyntaxError, ValueError, UnicodeError) as exc:
        return [f"DISCOVERY_CONFTEST {label}: import-policy cannot parse: {exc}"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports = [(alias.name, False) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imports = [(node.module or "", bool(node.level))]
        else:
            continue
        for name, relative in imports:
            if relative or name.split(".")[0] not in sys.stdlib_module_names | {"pytest"}:
                problems.append(f"DISCOVERY_CONFTEST {label}: import-policy {'.' if relative else ''}{name}")
    return problems


def automatic_file_problems(root, plan, present=False):
    problems = []
    for path in plan:
        if not (root / path).is_file():
            problems.append(f"DISCOVERY_ABSENT {path}: tracked suite is missing")
    dirs = pytest_config_dirs(path for path in plan if path.endswith(".py"))
    paths = tracked_files(root)
    search = {parent for path in plan if path.endswith(".py")
              for parent in (root / path).parents if parent.is_relative_to(root)}
    for directory in sorted(search):
        conftest = directory / "conftest.py"
        label = conftest.relative_to(root).as_posix()
        try:
            # lstat distinguishes genuine absence from a dangling symlink and
            # propagates stat errors instead of treating them as absence.
            try:
                conftest.lstat()
            except FileNotFoundError:
                continue
            data = conftest.read_bytes()
        except OSError as exc:
            problems.append(f"DISCOVERY_CONFTEST {label}: cannot read: {exc}")
            continue
        digest = DISCOVERY_CONFTEST_SHA256.get(label)
        if digest is None:
            problems.append(f"DISCOVERY_CONFTEST {label}: missing pin")
        elif hashlib.sha256(data).hexdigest() != digest:
            problems.append(f"DISCOVERY_CONFTEST {label}: digest mismatch")
        else:
            problems.extend(pinned_import_problems(label, data))
    if present:
        # Preserve case-insensitive matching even on a case-sensitive runner.
        for directory in sorted(search):
            paths.extend(item.relative_to(root).as_posix() for item in directory.iterdir())
    problems.extend(f"DISCOVERY_CONFIG {path}" for path in sorted(set(paths))
                    if in_pytest_config_search(path, dirs))
    return problems


def execution_inputs():
    return [f"DISCOVERY_ENV {name}: nonempty pytest input"
            for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD")
            if os.environ.get(name)]


def run_files(root, plan):
    print(f"discovered suites: {len(plan)}", flush=True)
    failed = False
    for path in plan:
        if path.endswith(".py"):
            command = RUN_SUITE + ["--min-tests", "1", "--", sys.executable,
                                   "-m", "pytest", "-q", "-p", "no:cacheprovider", path]
        else:
            command = RUN_SUITE + ["--marker", "ALL TESTS PASSED", "--", "bash", path]
        print(f"discovered suite: {path}", flush=True)
        try:
            output = []
            with subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, errors="replace",
                                  bufsize=1) as child:
                for line in child.stdout:
                    print(line, end="", flush=True)
                    if path.endswith(".py"):
                        output.append(line)
                status = child.wait()
            # Independent second layer for reported collection narrowing.
            if path.endswith(".py") and re.search(
                    r"(?m)^(?:=+ )?\d+ [^\n]*\bdeselected\b[^\n]* in \d+(?:\.\d+)?s",
                    "".join(output)):
                print(f"DISCOVERY_DESELECTED {path}: pytest reported deselected tests", flush=True)
                status = 1
        except OSError as exc:
            print(f"DISCOVERY_SPAWN {path}: {exc}", flush=True)
            status = 1
        if status != 0:
            failed = True
    return int(failed)


def main(argv=None):
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--profile", choices=("ci", "skills"), default=None,
                    help="ci: ci.yml + suite-inventory.txt (the default when "
                         "the workflow file is not skills-ci.yml); "
                         "skills: skills-ci.yml + skills-suite-inventory.txt")
    ap.add_argument("--workflow", default=None)
    ap.add_argument("--inventory", default=None)
    ap.add_argument("--root", default=".")
    ap.add_argument("--no-orphans", action="store_true", default=False,
                    help="skip orphan test file detection; for local use only, CI must not pass it")
    ap.add_argument("--run-discovered", metavar="JOB")
    a = ap.parse_args(argv)
    profile = a.profile or (
        "skills" if a.workflow and Path(a.workflow).name == "skills-ci.yml" else "ci")
    if a.run_discovered is not None and (
            a.run_discovered != DISCOVERY_JOB or profile != "ci" or a.no_orphans):
        ap.error("--run-discovered requires test-portable in the ci profile with orphan checking")
    root = Path(a.root).resolve()
    defaults = {"ci": ".github/workflows/ci.yml", "skills": SKILLS_WORKFLOW}
    profiles = [profile] if a.no_orphans else [profile, "ci" if profile == "skills" else "skills"]
    states, sources, problems = {}, {}, []
    try:
        for current in profiles:
            workflow = Path(a.workflow) if current == profile and a.workflow else root / defaults[current]
            inventory = Path(a.inventory) if current == profile and a.inventory else root / OTHER_INVENTORY[current]
            try:
                text = workflow.read_text()
            except (OSError, UnicodeError) as exc:
                raise WorkflowError(f"cannot read {current} workflow {workflow}: {exc}") from exc
            try:
                _parse_jobs_from_yaml(text)
            except WorkflowError as exc:
                raise WorkflowError(f"{current} workflow {workflow}: {exc}") from exc
            inventory_text = inventory.read_text()
            sources[current] = (text, inventory_text)
        # One vendored set, the union of the inventories read, for every rule.
        rows = {current: parse_states(inventory_text)[2]
                for current, (_text, inventory_text) in sources.items()}
        vendored = frozenset().union(*rows.values())
        for current, (text, inventory_text) in sources.items():
            states[current] = registration_problems(
                root, current, text, inventory_text, validate_files=current == profile,
                vendored=vendored)
            problems.extend(states[current][4])
        plan = []
        if not a.no_orphans:
            problems.extend(lanes_ownership_problems(root, sources, vendored))
            covered_paths = {path for state in states.values() for _, path in state[0]}
            covered_paths |= {path for state in states.values()
                              for paths in state[1].values() for path in paths}
            covered_dirs = {path for state in states.values() for _, path in state[0]
                            if (root / path).is_dir()}
            accepted = set()
            for state in states.values():
                exempt, known = state[2:4]
                problems.extend(exemption_problems(root, exempt, known, covered_paths, covered_dirs))
                accepted.update(exempt)
                accepted.update(known)
            accepted.update(vendored)
            candidates = tracked_test_files(root)
            plan = automatic_plan(candidates, covered_paths, covered_dirs, accepted)
            problems.extend(automatic_file_problems(root, plan))
            expanded = covered_paths | set(plan)
            for path in candidates:
                if path not in accepted and not is_covered(path, expanded, covered_dirs):
                    problems.append(f"ORPHAN {path}")
            problems.extend(vendored_problems(root, sources, rows, states, candidates))
            for path, reason in sorted(states[profile][3].items()):
                print(f"WARN known-orphan {path}: {reason}")
        if a.run_discovered is not None:
            problems.extend(execution_inputs())
            problems.extend(automatic_file_problems(root, plan, present=True))
    except (OSError, UnicodeError, RuntimeError, InventoryError, WorkflowError) as exc:
        sys.stderr.write(f"suite inventory: ERROR: {exc}\n")
        return 2
    if problems:
        print("\n".join(problems))
        print(f"suite inventory: {len(problems)} problem(s)")
        return 1
    actual = states[profile][1]
    total = sum(len(set(v)) for v in actual.values())
    print(f"suite inventory: OK ({total} suites across {len(actual)} job groups)")
    if a.run_discovered is not None:
        return run_files(root, plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
