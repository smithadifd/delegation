"""Hold every test of a pytest run to a real timeout of at most 300 seconds.

skills-ci.yml's `test-2` job ("skills test suites (2)") loads this plugin on
the command line of every pytest step:

    python -m pytest -p scripts.ci.pytest_timeout_cap <suite> -q -ra

and scripts/ci/check-suite-inventory.py --profile skills refuses a test-2
step that does not (a plugin cannot report its own absence, so that check is
the half of the guard that makes sure this half runs).

pytest-timeout enforces the bound; this plugin makes sure the bound is there.
It never reads how a timeout was written (a flag, PYTEST_TIMEOUT, an ini
`timeout` key, `addopts`, PYTEST_ADDOPTS, a `timeout` marker, a conftest). It
reads the values pytest-timeout will act on, after every one of those has had
its say, and refuses by name anything that is not a timeout in (0, 300]
seconds. Shell quoting, `$VAR` expansion, `env -i` and `addopts` therefore
stop mattering: whatever spelling produced a value, the value is checked.

The cap is the constant CAP_SECONDS below. It is never read from an option,
an ini key, a marker or the environment, so nothing a run is configured with
can raise it; changing it is an edit to this file.

Refusals, each a line that starts with its name:

  At configure, as a usage error (pytest exit 4):
    timeout_cap_late_load: <module>               this plugin was loaded
        after the initial conftests (from a conftest's `pytest_plugins`,
        not `-p`), so the end-of-run check below was never armed
    timeout_cap_plugin_absent: pytest-timeout     not registered (not
        installed, `-p no:timeout`, plugin autoload disabled), or registered
        from a file outside the interpreter's site-packages
    timeout_cap_api_unknown: <name>               pytest-timeout no longer
        has a name this plugin reads (a rename upstream)
    timeout_cap_lifted: global timeout <v> from <source>
        the run-wide timeout is unset, zero, negative or above the cap;
        <source> is `command line` (argv, addopts and PYTEST_ADDOPTS),
        `PYTEST_TIMEOUT`, `config file`, `unset`, or `a conftest or plugin`
        when the value is not the one that source gives
    timeout_cap_method: <v>                       a timeout method other than
        `signal` or `thread` (pytest-timeout arms no timer for it)
    timeout_cap_func_only: global                 `timeout_func_only` is set,
        or set to anything but false

  After collection, every problem in one usage error (pytest exit 4):
    timeout_cap_marker: <nodeid> timeout=<v>      a test's resolved timeout
        (its `timeout` marker, else the run-wide value) is outside (0, 300]
    timeout_cap_marker: <nodeid> unreadable: <error>
    timeout_cap_method: <nodeid> method=<v>
    timeout_cap_func_only: <nodeid>
    timeout_cap_foreign_timer_hook: <hook> <plugin>
        a conftest or plugin other than pytest-timeout and this one
        implements pytest_timeout_set_timer or pytest_timeout_cancel_timer,
        which could replace the timer pytest-timeout arms

  Per test, as a failure of that test (pytest exit 1):
    timeout_cap_timer_not_armed: <nodeid> armed=None
    timeout_cap_timer_not_armed: <nodeid> timeout=<v> method=<m> func_only=<f>
        the test reached setup without pytest-timeout arming a timer in
        (0, 300] with a known method (a conftest changed the settings after
        collection, or zeroed them inside the test protocol)
    timeout_cap_overran: <nodeid> <s>s
        setup, call and teardown together took more than the cap plus
        OVERRUN_GRACE_SECONDS: the test's own code cancelled or replaced the
        alarm. Read at teardown, so it names the test but cannot stop it.

  At the end of a run that would exit 0, every problem in one usage error
  (pytest exit 4):
    timeout_cap_escaped: <module> not registered under its own name
        a conftest or plugin unregistered or blocked this plugin, or
        registered it again under another name
    timeout_cap_escaped: collection check did not run
    timeout_cap_escaped: <nodeid> setup check did not run
    timeout_cap_escaped: <nodeid> teardown check did not run
        this plugin's hook did not run for that phase (it was out of the
        run while the phase ran), so nothing proved the cap held there
    timeout_cap_escaped: session unreadable
        the run's session (its exit status) cannot be read

  The cap is in force only when this plugin is registered under its own
  module name at the end of the run and its collection check, and its
  setup and teardown checks for every item that collection check saw,
  all ran. Any other state is an escape. The collection check keeps its
  own copy of the item ids it judged, and the setup and teardown checks
  record each id they pass, all in this plugin's run state; the end of
  the run compares those, never the session's item list, which a
  conftest can rewrite. The check is armed in
  pytest_load_initial_conftests, which runs before any conftest is
  imported, as a config cleanup: it does not depend on this plugin still
  being registered, so a conftest that unregisters the plugin (in any
  hook, `tryfirst` or not) cannot switch it off by doing so. A run that
  already exits non-zero keeps its own exit code: the job fails either
  way. When an error is already propagating as the run ends (pytest
  failing before the run starts, from a conftest that does not import
  or an unknown option), its own error and exit status stand and this
  check adds nothing. An exit that asks for status 0 is not such an
  error: a `SystemExit` whose code is None or 0 (mod 256), raised from
  a conftest (from pytest_sessionfinish or pytest_unconfigure, say),
  would end the process with status 0, so the run is judged as one
  that exits 0, whatever the session's own status says; pytest's `Exit`
  with returncode None or 0 is judged the same way. `--help` and
  `--version` runs are not judged, and a `--collect-only` run is not
  asked for per-test checks, since neither runs a test. Collect-only counts only when it is still set at
  this plugin's configure check, after the conftests' own configure
  hooks, and still set at the end of the run.

Not covered: code a test or conftest executes can still defeat any
in-process check by reaching into private state (patching pytest-timeout
or this module, editing the config's cleanup stack, `os._exit`); that is
left to review. The job's own `timeout-minutes` bounds whatever is left.
"""
from __future__ import annotations

import collections
import math
import os
import site
import sys
import sysconfig

import pytest

CAP_SECONDS = 300.0
OVERRUN_GRACE_SECONDS = 10.0
METHODS = ("signal", "thread")
TIMER_HOOKS = ("pytest_timeout_set_timer", "pytest_timeout_cancel_timer")
# The names this plugin reads from pytest-timeout. A rename refuses by name.
TIMEOUT_MODULE = "pytest_timeout"
ITEM_SETTINGS = "_get_item_settings"
CONFIG_ATTRS = ("_env_timeout", "_env_timeout_method", "_env_timeout_func_only")

_ARMED = pytest.StashKey[object]()
_SPENT = pytest.StashKey[float]()
_NOT_ARMED = object()
_THIS = sys.modules[__name__]
_NAME = __name__


class _RunState:
    """What this plugin's own hooks have proved so far in one run."""

    def __init__(self):
        self.collected = False
        # The item ids the collection check judged, in order.
        self.item_ids = ()
        # How many times the setup and teardown checks passed, per id.
        self.setup_checked = collections.Counter()
        self.teardown_checked = collections.Counter()
        # collect-only as the configure check read it; None until it runs.
        self.collectonly_at_configure = None


_STATE = pytest.StashKey[_RunState]()


def _out_of_cap(value):
    """True unless value is a number in (0, CAP_SECONDS]; NaN is out."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return True
    return not 0 < value <= CAP_SECONDS


def _site_dirs():
    dirs = set()
    try:
        dirs.update(site.getsitepackages())
    except AttributeError:
        pass
    try:
        dirs.add(site.getusersitepackages())
    except AttributeError:
        pass
    paths = sysconfig.get_paths()
    dirs.update(p for p in (paths.get("purelib"), paths.get("platlib")) if p)
    return {os.path.realpath(d) for d in dirs if d}


def _installed(module):
    """True when module was loaded from a file under a site-packages dir."""
    path = getattr(module, "__file__", None)
    if not path:
        return False
    real = os.path.realpath(path)
    return any(real.startswith(d + os.sep) for d in _site_dirs())


def _timeout_module(config):
    module = config.pluginmanager.get_plugin("timeout")
    if module is None or getattr(module, "__name__", None) != TIMEOUT_MODULE:
        return None
    return module


def _has_spec(config, name):
    """True when pytest-timeout's hookspec `name` is registered."""
    caller = getattr(config.pluginmanager.hook, name, None)
    has_spec = getattr(caller, "has_spec", None)
    return callable(has_spec) and bool(has_spec())


def _global_source(config, value):
    """Where pytest-timeout read the run-wide timeout from, in its order."""
    raw = config.getvalue("timeout")
    source = "command line"
    if raw is None:
        raw = os.environ.get("PYTEST_TIMEOUT")
        source = "PYTEST_TIMEOUT"
    if raw is None:
        raw = config.getini("timeout") or None
        source = "config file"
    if raw is None:
        return "unset" if value is None else "a conftest or plugin"
    try:
        expected = float(raw)
    except (TypeError, ValueError):
        return "a conftest or plugin"
    if value == expected or (math.isnan(expected) and isinstance(value, float)
                             and math.isnan(value)):
        return source
    return "a conftest or plugin"


def _collect_only(config):
    """True only when the config's collect-only option reads True."""
    return getattr(getattr(config, "option", None), "collectonly",
                   False) is True


def _exits_zero(exc):
    """True when exc, left to propagate, ends the process with status 0.

    A SystemExit whose code is None, or an int that is 0 modulo 256 (the
    status a POSIX process keeps), and pytest's Exit whose returncode is
    None or 0. Anything else is an error that fails the run by itself.
    """
    if isinstance(exc, SystemExit):
        code = exc.code
    elif isinstance(exc, pytest.exit.Exception):
        code = exc.returncode
    else:
        return False
    if code is None:
        return True
    return isinstance(code, int) and code % 256 == 0


def _check_run(config, state, judged):
    """The end-of-run check: refuse a run that would exit 0 without the cap.

    A config cleanup, so pytest calls it from Config._ensure_unconfigure
    whether or not this plugin is still registered. A UsageError raised
    here reaches pytest's main, which prints it after `ERROR:` and exits 4.
    """
    if not judged:
        return
    in_flight = sys.exc_info()[1]
    exits_zero = in_flight is not None and _exits_zero(in_flight)
    if in_flight is not None and not exits_zero:
        # pytest is already failing with its own error (a conftest that
        # does not import, an unknown option); raising here would replace
        # that error's message. It goes on to fail the run itself.
        return
    session = config.pluginmanager.get_plugin("session")
    status = getattr(session, "exitstatus", None)
    if session is None or status is None:
        raise pytest.UsageError("timeout_cap_escaped: session unreadable")
    if status != pytest.ExitCode.OK and not exits_zero:
        return
    problems = []
    if config.pluginmanager.get_plugin(_NAME) is not _THIS:
        problems.append(
            f"timeout_cap_escaped: {_NAME} not registered under its own name")
    if not state.collected:
        problems.append("timeout_cap_escaped: collection check did not run")
    per_test = not (state.collectonly_at_configure is True
                    and _collect_only(config))
    if per_test:
        ids = state.item_ids
        wanted = collections.Counter(ids)
        for nodeid in dict.fromkeys(ids):
            if state.setup_checked[nodeid] < wanted[nodeid]:
                problems.append(
                    f"timeout_cap_escaped: {nodeid} setup check did not run")
            if state.teardown_checked[nodeid] < wanted[nodeid]:
                problems.append(
                    f"timeout_cap_escaped: {nodeid} teardown check "
                    "did not run")
    if problems:
        raise pytest.UsageError("\n".join(problems))


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config, parser, args):
    """Arm the end-of-run check before any conftest is imported.

    pytest calls this hook only on plugins registered before the initial
    conftests load (`-p`, entry points, PYTEST_PLUGINS); conftests never
    get it. The cleanup closes over its own state and the argv-only
    help and version flags, so a conftest that later replaces the run
    state on the config does not change what it judges.
    """
    known = early_config.known_args_namespace
    judged = not (getattr(known, "help", False)
                  or getattr(known, "version", False))
    state = _RunState()
    early_config.stash[_STATE] = state
    early_config.add_cleanup(
        lambda: _check_run(early_config, state, judged))


def _state(config):
    state = config.stash.get(_STATE, None)
    if not isinstance(state, _RunState):
        raise pytest.UsageError(f"timeout_cap_late_load: {_NAME}")
    return state


def _record(config):
    """The run state for a per-test record, or None when it is gone.

    A missing state needs no refusal here: the end-of-run check holds its
    own reference and finds the record missing.
    """
    state = config.stash.get(_STATE, None)
    return state if isinstance(state, _RunState) else None


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    state = _state(config)
    # Read here, after the conftests' own pytest_configure hooks, not from
    # argv before they loaded: a conftest that turns collect-only off then
    # runs the tests, and they get the per-test check.
    state.collectonly_at_configure = _collect_only(config)
    module = _timeout_module(config)
    if module is None:
        raise pytest.UsageError("timeout_cap_plugin_absent: pytest-timeout")
    if not _installed(module):
        raise pytest.UsageError(
            "timeout_cap_plugin_absent: pytest-timeout (pytest_timeout loaded "
            f"from {getattr(module, '__file__', None)}, outside site-packages)")
    problems = []
    if not callable(getattr(module, ITEM_SETTINGS, None)):
        problems.append(f"timeout_cap_api_unknown: {TIMEOUT_MODULE}.{ITEM_SETTINGS}")
    for name in CONFIG_ATTRS:
        if not hasattr(config, name):
            problems.append(f"timeout_cap_api_unknown: config.{name}")
    for name in TIMER_HOOKS:
        if not _has_spec(config, name):
            problems.append(f"timeout_cap_api_unknown: hook {name}")
    if problems:
        raise pytest.UsageError("\n".join(problems))
    timeout = config._env_timeout
    if _out_of_cap(timeout):
        problems.append(
            f"timeout_cap_lifted: global timeout {timeout} from "
            f"{_global_source(config, timeout)}")
    if config._env_timeout_method not in METHODS:
        problems.append(f"timeout_cap_method: {config._env_timeout_method}")
    if config._env_timeout_func_only is not False:
        problems.append("timeout_cap_func_only: global")
    if problems:
        raise pytest.UsageError("\n".join(problems))


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session, config, items):
    state = _state(config)
    module = _timeout_module(config)
    if module is None:
        raise pytest.UsageError("timeout_cap_plugin_absent: pytest-timeout")
    item_settings = getattr(module, ITEM_SETTINGS, None)
    if not callable(item_settings):
        raise pytest.UsageError(
            f"timeout_cap_api_unknown: {TIMEOUT_MODULE}.{ITEM_SETTINGS}")
    problems = []
    for name in TIMER_HOOKS:
        if not _has_spec(config, name):
            problems.append(f"timeout_cap_api_unknown: hook {name}")
            continue
        caller = getattr(config.pluginmanager.hook, name)
        for impl in caller.get_hookimpls():
            if impl.plugin is not module and impl.plugin is not _THIS:
                problems.append(
                    f"timeout_cap_foreign_timer_hook: {name} {impl.plugin_name}")
    for item in items:
        try:
            settings = item_settings(item)
            timeout = settings.timeout
            method = settings.method
            func_only = settings.func_only
        except Exception as exc:  # any failure to read is a refusal
            problems.append(
                f"timeout_cap_marker: {item.nodeid} unreadable: {exc!r}")
            continue
        if _out_of_cap(timeout):
            problems.append(f"timeout_cap_marker: {item.nodeid} timeout={timeout}")
        if method not in METHODS:
            problems.append(f"timeout_cap_method: {item.nodeid} method={method!r}")
        if func_only is not False:
            problems.append(f"timeout_cap_func_only: {item.nodeid}")
    if problems:
        raise pytest.UsageError("\n".join(dict.fromkeys(problems)))
    state.item_ids = tuple(item.nodeid for item in items)
    state.collected = True


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_timeout_set_timer(item, settings):
    """Record what pytest-timeout is about to arm; arm nothing ourselves.

    Returns None, so the firstresult call goes on to pytest-timeout's own
    `trylast` implementation, which arms the timer.
    """
    item.stash[_ARMED] = (
        getattr(settings, "timeout", None),
        getattr(settings, "method", None),
        getattr(settings, "func_only", None),
    )
    return None


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    armed = item.stash.get(_ARMED, _NOT_ARMED)
    if armed is _NOT_ARMED:
        pytest.fail(
            f"timeout_cap_timer_not_armed: {item.nodeid} armed=None",
            pytrace=False)
    timeout, method, func_only = armed
    if _out_of_cap(timeout) or method not in METHODS or func_only is not False:
        pytest.fail(
            f"timeout_cap_timer_not_armed: {item.nodeid} timeout={timeout} "
            f"method={method!r} func_only={func_only}",
            pytrace=False)
    state = _record(item.config)
    if state is not None:
        state.setup_checked[item.nodeid] += 1


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    spent = (0.0 if call.when == "setup" else item.stash.get(_SPENT, 0.0))
    spent += call.duration
    item.stash[_SPENT] = spent
    if call.when == "teardown":
        state = _record(item.config)
        if state is not None:
            state.teardown_checked[item.nodeid] += 1
        if spent > CAP_SECONDS + OVERRUN_GRACE_SECONDS:
            report.outcome = "failed"
            report.longrepr = (
                f"timeout_cap_overran: {item.nodeid} {spent:.1f}s "
                f"(cap {CAP_SECONDS:.0f}s)")
    return report
