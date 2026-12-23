"""Run one shard of a pytest suite, chosen by a hash of each test's node id.

ci.yml runs scripts/tests/test_review_run_loop.py as three macOS jobs (`test`,
`test-review-2`, `test-review-3`), each with this plugin on the command line:

    bash scripts/ci/run-suite.sh --min-tests F -- python3 -m pytest -q \
        -p no:cacheprovider -p scripts.ci.pytest_shard \
        --ci-shard I/3 --ci-shard-floor F scripts/tests/test_review_run_loop.py

scripts/ci/check-suite-inventory.py pins that command, the three jobs and
their steps (a plugin cannot report its own absence, so that check is the
half of the guard that makes sure this half runs).

The partition. A test belongs to shard I of N when

    int.from_bytes(sha256(nodeid.encode("utf-8", "surrogatepass"))
                   .digest()[:8], "big") % N == I - 1

a pure function of the node id: the same on every machine, under every
PYTHONHASHSEED and in every collection order, so a new test lands in exactly
one shard and the N shards together run every collected test once. The spec
is one digit each side: I from 1 to N, N from 2 to 9.

What this plugin guarantees, and what it only detects. The partition is the
guarantee: every node id collected before any other collection hook runs is
selected by exactly one shard. A `tryfirst` hookwrapper on
pytest_collection_modifyitems (pytest's new-style `wrapper=True`, so a
refusal raised after the yield is a plain error, not a teardown warning)
records the ids as collected, lets every other implementation run, then requires the same ids back (a reorder is fine, a
drop or an addition is refused), applies the shard filter itself and freezes
the selection. The other checks are drift detection: they catch an
accidental narrowing, a test that never ran, a pass count that fell, or a
conftest that grew a collection, report or test-call hook. Test and conftest
code in the change under review is for review to read, as it is for an
unsharded job.

A `pytest_pyfunc_call` hook that returns True without calling the test
function makes every test "pass" without running its body. One in a conftest
or plugin is refused before any test runs
(`ci_shard_foreign_hook: pytest_pyfunc_call conftest`).

Options (the plugin does nothing at all without --ci-shard):

  --ci-shard I/N            the shard to run; exactly once
  --ci-shard-floor F        the least number of passing tests (F matches
                            ^[1-9][0-9]*$); exactly once in a normal run
  --ci-shard-capture PATH   capture mode: write the collected ids, T, the
                            selection and each id's parametrize values
                            (params_of) as JSON to PATH and exit 0 after
                            collection without running a test. The floor
                            and missing-report checks apply only to a run,
                            so --ci-shard-floor is not required here (when
                            given it must still be well formed). Every
                            collection refusal below still applies.

Refusals, each a line that starts with its name:

  At configure, as a usage error (pytest exit 4):
    ci_shard_usage: <detail>          --ci-shard missing, repeated or not
        I/N; --ci-shard-floor missing (normal run), repeated or not a
        positive integer; --ci-shard-capture repeated; --ci-shard-floor or
        --ci-shard-capture given without --ci-shard
    ci_shard_filter: <source>         something that narrows or stops the
        run is set beside --ci-shard: PYTEST_ADDOPTS, PYTEST_PLUGINS, the
        ini `addopts`, a pytest config file, -o/--override-ini,
        --deselect, -m, -k, --ignore, --ignore-glob, --lf, --sw, -x or
        --maxfail. A config file is refused whatever it holds, even when
        empty: python_files, python_classes, python_functions, testpaths,
        norecursedirs and other keys narrow collection before any hook
        runs, so the ids this plugin records would already be narrowed.
        scripts/ci/check-suite-inventory.py refuses a tracked one where
        pytest would find it for the suite or for this plugin's own tests
        (shard_pytest_config), which those tests' command needs because
        it does not load this plugin.

  At collection, as a usage error (pytest exit 4):
    ci_shard_foreign_hook: <hook> <module>   a collection, report or
        test-call hook in FOREIGN_HOOKS implemented outside pytest itself and
        this plugin (a drift tripwire, not a complete denylist)
    ci_shard_narrowed: dropped <ids>; added <ids>   another
        pytest_collection_modifyitems implementation changed which ids run
    ci_shard_empty: shard I/N selects none of T collected tests

  At the end of a normal run, as a failed run (pytest exit 1; a run already
  failing keeps its own status, and a foreign hook found only now exits 4):
    ci-shard I/N FAIL: <reasons>      passed P below floor F; K selected
        test(s) with no terminal report (no call report, and no setup-phase
        skip or xfail); the session stopped early; the collection check did
        not run; a foreign hook
  and on success one line:
    ci-shard I/N: selected S of T, passed P, floor F

The verdict reads only this plugin's own per-item reports and the session's
stop flags: ordinary output, a `deselected` count or a test's prints never
change it. run-suite.sh's `--min-tests` scrape stays as a second check that
can only add a failure.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections import Counter

import pytest

SPEC = re.compile(r"([1-9])/([2-9])")
FLOOR = re.compile(r"[1-9][0-9]*")
# Collection, report and test-call hooks only pytest itself and this plugin
# may implement while a shard runs. A drift tripwire, not a complete denylist.
FOREIGN_HOOKS = (
    "pytest_collection_modifyitems",
    "pytest_collection",
    "pytest_ignore_collect",
    "pytest_collect_file",
    "pytest_deselected",
    "pytest_pyfunc_call",
    "pytest_runtest_logreport",
    "pytest_runtest_makereport",
    "pytest_report_teststatus",
    "pytest_sessionfinish",
)
# Environment variables that inject arguments or plugins into every run.
FILTER_ENV = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS")
# Command-line options (by dest) that narrow or stop a run, with their names.
FILTER_OPTIONS = (
    ("deselect", "--deselect"),
    ("markexpr", "-m"),
    ("keyword", "-k"),
    ("ignore", "--ignore"),
    ("ignore_glob", "--ignore-glob"),
    ("lf", "--lf"),
    ("stepwise", "--sw"),
    ("stepwise_skip", "--sw-skip"),
    ("maxfail", "-x/--maxfail"),
)
_NAME = __name__


def keep(nodeid, index, count):
    """True when `nodeid` belongs to shard `index` (1-based) of `count`."""
    digest = hashlib.sha256(nodeid.encode("utf-8", "surrogatepass")).digest()
    return int.from_bytes(digest[:8], "big") % count == index - 1


def narrowed(before, after):
    """The refusal lines when `after` is not `before` reordered: a dropped,
    added or repeated id is refused, a new order alone is not."""
    if Counter(after) == Counter(before):
        return []
    dropped = sorted((Counter(before) - Counter(after)).elements())
    added = sorted((Counter(after) - Counter(before)).elements())
    return ["ci_shard_narrowed: another hook changed the collected tests: "
            f"dropped {dropped}; added {added}"]


# A memory address in a repr (`<function f at 0x10a3>`) differs between
# processes without the value differing.
_ADDRESS = re.compile(r" at 0x[0-9a-fA-F]+")


def params_of(item):
    """A process-independent text of a test's parametrize values, or "".

    Capture mode records it beside each id, so a check across processes can
    see a parametrize over an unordered iterable, whose positional ids map
    to different values under different PYTHONHASHSEEDs.
    """
    callspec = getattr(item, "callspec", None)
    params = getattr(callspec, "params", None)
    if not params:
        return ""
    return _ADDRESS.sub("", repr(sorted(params.items())))


class _Shard:
    """One run's shard: its spec and what this plugin's hooks have seen."""

    def __init__(self, index, count, floor, capture):
        self.index = index
        self.count = count
        self.floor = floor
        self.capture = capture
        self.collected = False
        self.total = 0
        self.before = ()
        self.selected = ()
        self.selected_set = frozenset()
        self.terminal = set()
        self.passed = set()

    @property
    def spec(self):
        return f"{self.index}/{self.count}"


# The shard of the run in progress; None when --ci-shard is not given.
_SHARD = None


def pytest_addoption(parser):
    group = parser.getgroup("ci-shard", "run one hash shard of the suite")
    group.addoption("--ci-shard", action="append", dest="ci_shard",
                    default=None, metavar="I/N",
                    help="run shard I of N (sha256 of each node id, mod N)")
    group.addoption("--ci-shard-floor", action="append",
                    dest="ci_shard_floor", default=None, metavar="F",
                    help="fail the run when fewer than F tests pass")
    group.addoption("--ci-shard-capture", action="append",
                    dest="ci_shard_capture", default=None, metavar="PATH",
                    help="write the collection as JSON to PATH and run no test")


def _one(values, flag, required):
    """The single value of an append option, or a usage error."""
    values = values or []
    if len(values) > 1:
        raise pytest.UsageError(
            f"ci_shard_usage: {flag} given {len(values)} times, expected once")
    if not values:
        if required:
            raise pytest.UsageError(f"ci_shard_usage: {flag} missing")
        return None
    return values[0]


def _filters(config):
    """The names of every narrowing or stopping input set on this run."""
    found = [name for name in FILTER_ENV if os.environ.get(name, "").strip()]
    try:
        addopts = config.getini("addopts")
    except (ValueError, KeyError):
        addopts = None
    if addopts:
        found.append("ini addopts")
    # Any config file pytest found for this run (pytest.toml, .pytest.toml,
    # pytest.ini, .pytest.ini, pyproject.toml, tox.ini, setup.cfg, or one
    # named by -c), whatever its keys: several of them narrow collection
    # with no filter option on the command line.
    if config.inipath is not None:
        found.append(f"pytest config file {config.inipath}")
    option = config.option
    if getattr(option, "override_ini", None):
        found.append("-o/--override-ini")
    for dest, name in FILTER_OPTIONS:
        value = getattr(option, dest, None)
        if value:
            found.append(name)
    return found


def pytest_configure(config):
    global _SHARD
    _SHARD = None
    option = config.option
    spec = getattr(option, "ci_shard", None)
    if not spec:
        for dest, flag in (("ci_shard_floor", "--ci-shard-floor"),
                           ("ci_shard_capture", "--ci-shard-capture")):
            if getattr(option, dest, None):
                raise pytest.UsageError(
                    f"ci_shard_usage: {flag} given without --ci-shard")
        return
    spec = _one(spec, "--ci-shard", required=True)
    match = SPEC.fullmatch(spec)
    if match is None or int(match.group(1)) > int(match.group(2)):
        raise pytest.UsageError(
            f"ci_shard_usage: --ci-shard {spec!r} is not I/N "
            "(I from 1 to N, N from 2 to 9)")
    capture = _one(getattr(option, "ci_shard_capture", None),
                   "--ci-shard-capture", required=False)
    floor = _one(getattr(option, "ci_shard_floor", None), "--ci-shard-floor",
                 required=capture is None)
    if floor is not None and FLOOR.fullmatch(floor) is None:
        raise pytest.UsageError(
            f"ci_shard_usage: --ci-shard-floor {floor!r} is not a positive "
            "integer")
    filters = _filters(config)
    if filters:
        raise pytest.UsageError(
            "ci_shard_filter: " + ", ".join(filters)
            + " set beside --ci-shard")
    _SHARD = _Shard(int(match.group(1)), int(match.group(2)),
                    int(floor) if floor is not None else None, capture)


def pytest_unconfigure(config):
    global _SHARD
    _SHARD = None


def _own(impl):
    module = getattr(getattr(impl, "function", None), "__module__", "") or ""
    return module == _NAME or module == "_pytest" or module.startswith("_pytest.")


def _foreign_hooks(config):
    found = []
    for name in FOREIGN_HOOKS:
        caller = getattr(config.pluginmanager.hook, name, None)
        if caller is None:
            continue
        for impl in caller.get_hookimpls():
            if not _own(impl):
                module = getattr(impl.function, "__module__", None)
                found.append(f"{name} {module or impl.plugin_name}")
    return found


def _write(config, line):
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        # The -q progress line has no newline of its own yet.
        if getattr(getattr(reporter, "_tw", None), "width_of_current_line", 0):
            reporter.write("\n")
        reporter.write_line(line)
    else:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_modifyitems(session, config, items):
    shard = _SHARD
    if shard is None:
        return (yield)
    before = [item.nodeid for item in items]
    yield
    after = [item.nodeid for item in items]
    problems = narrowed(before, after)
    problems.extend(
        f"ci_shard_foreign_hook: {line}" for line in _foreign_hooks(config))
    if problems:
        raise pytest.UsageError("\n".join(problems))
    selected = [item for item in items
                if keep(item.nodeid, shard.index, shard.count)]
    deselected = [item for item in items
                  if not keep(item.nodeid, shard.index, shard.count)]
    if not selected:
        raise pytest.UsageError(
            f"ci_shard_empty: shard {shard.spec} selects none of "
            f"{len(before)} collected tests")
    collected = list(items)
    items[:] = selected
    if deselected:
        config.hook.pytest_deselected(items=deselected)
    shard.total = len(before)
    shard.before = tuple(before)
    shard.selected = tuple(item.nodeid for item in selected)
    shard.selected_set = frozenset(shard.selected)
    shard.collected = True
    if shard.capture is not None:
        with open(shard.capture, "w", encoding="utf-8") as handle:
            json.dump({"spec": shard.spec, "total": shard.total,
                       "before": list(shard.before),
                       "selected": list(shard.selected),
                       "params": {item.nodeid: params_of(item)
                                  for item in collected}}, handle)
    return None


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session):
    """In capture mode, run no test: collection is all a capture needs."""
    shard = _SHARD
    if shard is not None and shard.capture is not None:
        return True
    return None


def pytest_runtest_logreport(report):
    shard = _SHARD
    if shard is None or report.nodeid not in shard.selected_set:
        return
    if report.when == "call":
        shard.terminal.add(report.nodeid)
        if report.passed and not hasattr(report, "wasxfail"):
            shard.passed.add(report.nodeid)
    elif report.when == "setup" and report.skipped:
        shard.terminal.add(report.nodeid)


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    shard = _SHARD
    if shard is None:
        return
    config = session.config
    foreign = _foreign_hooks(config)
    problems = [f"foreign hook {line}" for line in foreign]
    if shard.capture is not None:
        if problems:
            _write(config, f"ci-shard {shard.spec} FAIL: " + "; ".join(problems))
            session.exitstatus = pytest.ExitCode.USAGE_ERROR
        return
    if not shard.collected:
        problems.append("the collection check did not run")
    missing = [nodeid for nodeid in shard.selected
               if nodeid not in shard.terminal]
    if missing:
        problems.append(
            f"{len(missing)} selected test(s) with no terminal report: "
            + ", ".join(missing[:5]) + (" ..." if len(missing) > 5 else ""))
    if session.shouldstop or session.shouldfail:
        problems.append(
            f"the session stopped early ({session.shouldstop or session.shouldfail})")
    passed = len(shard.passed)
    if passed < shard.floor:
        problems.append(f"passed {passed} below floor {shard.floor}")
    if problems:
        _write(config, f"ci-shard {shard.spec} FAIL: " + "; ".join(problems))
        if foreign:
            session.exitstatus = pytest.ExitCode.USAGE_ERROR
        elif session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        return
    _write(config, f"ci-shard {shard.spec}: selected {len(shard.selected)} of "
                   f"{shard.total}, passed {passed}, floor {shard.floor}")
