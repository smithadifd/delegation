#!/usr/bin/env python3
"""Complete package accounting; trusted tests, not a process security sandbox.

Inventory v1 has exactly version/commands; commands have id/path/kind/nested;
nested entries have path/kind. Paths are normalized relative regular files.
JSONL lifecycle records are private to each invocation and checked against an
independent collection, never treated as proof solely because an exit was zero.
"""
from __future__ import annotations

import argparse
from collections import Counter
import doctest
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import shutil
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid

CACHE = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
FIXTURES = {"fixtures", "fixture", "testdata"}
PATTERN = re.compile(r"test[_-].+\.(py|sh)\Z")


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def regular(root, text):
    if not isinstance(text, str) or not text or "{{" in text or "\\" in text:
        raise ValueError("invalid relative path")
    path = PurePosixPath(text)
    if path.is_absolute() or path.as_posix() != text or any(p in {".", ".."} for p in path.parts):
        raise ValueError("invalid relative path: " + text)
    target = root
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError("symlink path: " + text)
    if not target.is_file():
        raise ValueError("missing regular file: " + text)
    return text


def discover(root):
    found = set()
    for folder, directories, files in os.walk(root, followlinks=False):
        directories[:] = [d for d in directories if d not in CACHE | FIXTURES]
        for name in directories:
            if (Path(folder) / name).is_symlink():
                raise ValueError("symlink directory: " + str(Path(folder) / name))
        for name in files:
            if PATTERN.fullmatch(name):
                text = (Path(folder) / name).relative_to(root).as_posix()
                regular(root, text)
                found.add(text)
    return found


def declared_tests(root):
    owned = (root / ".lanes-owned-manifest").read_text().splitlines()
    if owned != sorted(set(owned)) or not owned:
        raise ValueError("invalid lanes ownership paths")
    pin = (root / "core-vendor.pin").read_text().splitlines()
    if len(pin) < 3 or not (pin[0].startswith("repo ") and pin[1].startswith("tag ")
                            and re.fullmatch(r"sha [0-9a-f]{40}", pin[2])):
        raise ValueError("invalid core pin header")
    core = []
    for line in pin[3:]:
        if line.startswith("tree "):
            continue
        match = re.fullmatch(r"[0-9a-f]{40} (.+)", line)
        if not match:
            raise ValueError("invalid core pin member")
        core.append(match[1])
    if len(set(core)) != len(core) or set(core) & set(owned):
        raise ValueError("ambiguous payload ownership")
    candidates = set()
    for text in [*owned, *core]:
        regular(root, text)
        path = PurePosixPath(text)
        if PATTERN.fullmatch(path.name) and not set(path.parts) & (CACHE | FIXTURES):
            candidates.add(text)
    return candidates


def load_inventory(root, path):
    raw = path.read_text(encoding="utf-8")
    if "{{" in raw or "}}" in raw:
        raise ValueError("unresolved token")
    data = json.loads(raw, object_pairs_hook=pairs)
    if not isinstance(data, dict) or set(data) != {"version", "commands"} or type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("invalid inventory header")
    commands = data["commands"]
    if not isinstance(commands, list):
        raise ValueError("commands must be an array")
    ids, owned = set(), set()
    for command in commands:
        if not isinstance(command, dict) or set(command) != {"id", "path", "kind", "nested"}:
            raise ValueError("invalid command keys")
        ident = command["id"]
        if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", ident) or ident in ids:
            raise ValueError("invalid or duplicate command id")
        ids.add(ident)
        path = regular(root, command["path"])
        if path in owned:
            raise ValueError("duplicate direct owner: " + path)
        owned.add(path)
        kind = command["kind"]
        if kind not in {"pytest", "bash"} or not path.endswith(".py" if kind == "pytest" else ".sh"):
            raise ValueError("unsupported command kind: " + path)
        nested = command["nested"]
        if not isinstance(nested, list) or (kind != "bash" and nested):
            raise ValueError("invalid nested declarations: " + path)
        seen = set()
        for child in nested:
            if not isinstance(child, dict) or set(child) != {"path", "kind"} or child["kind"] not in {"pytest", "unittest"}:
                raise ValueError("invalid nested entry: " + path)
            child_path = regular(root, child["path"])
            if not child_path.endswith(".py") or child_path in seen:
                raise ValueError("duplicate or invalid nested path: " + child_path)
            seen.add(child_path)
    actual = discover(root)
    declared = declared_tests(root)
    if declared != actual:
        raise ValueError("declared payload test coverage mismatch")
    if actual != owned:
        raise ValueError("inventory coverage: unowned=" + repr(sorted(actual - owned)) + " stale=" + repr(sorted(owned - actual)))
    for command in commands:
        for child in command["nested"]:
            if child["path"] not in owned:
                raise ValueError("nested path has no direct owner: " + child["path"])
    if not commands:
        raise ValueError("empty inventory")
    return commands


def emit(path, event):
    # Each record is one append; concurrent children do not share buffered writers.
    encoded = (json.dumps(event, separators=(",", ":")) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        if os.write(fd, encoded) != len(encoded):
            raise OSError("short event write")
    finally:
        os.close(fd)


def pytest_target(options):
    files = []
    index = 2
    while index < len(options):
        arg = options[index]
        if options[index:index + 2] == ["-p", "no:cacheprovider"]:
            index += 2
            continue
        if not arg.startswith("-"):
            files.append(arg)
        elif arg not in {"-q", "-v", "-s", "--timeout=300"}:
            return None
        index += 1
    return files[0] if len(files) == 1 else None


def nested_pytest(real, args, channel, path):
    # Reserve before imports, even if pytest never reaches the root conftest.
    session = uuid.uuid4().hex
    emit(channel, dict(event="reserved", kind="pytest", session=session, path=path))
    private = channel + "." + session
    status = subprocess.call([real, *args], env=dict(os.environ, LANES_TEST_EVENTS=private))
    groups = sessions(events(Path(private)))
    if len(groups) == 1 and status == 0:
        for record in groups[0]:
            emit(channel, dict(record, session=session))
    sys.exit(status)


def python_child():
    args = sys.argv[1:]
    real = os.environ["LANES_REAL_PYTHON"]
    root = Path(os.environ["LANES_PACKAGE_ROOT"])
    channel = os.environ["LANES_TEST_EVENTS"]
    flags = set()
    for arg in args:
        if arg not in {"-B", "-u", "-I"} or arg in flags:
            break
        flags.add(arg)
    options = args[len(flags):]
    cli = options[:2] == ["-m", "unittest"]
    pytest_cli = options[:2] == ["-m", "pytest"]
    name = pytest_target(options) if pytest_cli else (
        options[0] if options and not options[0].startswith("-") else None)
    script = Path(name) if name else None
    regular_script = script and script.is_file() and not script.is_symlink()
    test_script = regular_script and PATTERN.fullmatch(script.name)
    helper = (options in (["--version"], ["-V"], ["--help"], ["-h"], ["-m", "json.tool", "--help"])
              or options[:1] == ["-"] or (options[:1] == ["-c"] and len(options) >= 2)
              or (not pytest_cli and regular_script and not test_script))
    if helper:
        os.execv(real, [real, *args])
    if ("-I" in flags or not (cli or (test_script and script.suffix == ".py"
                                      and script.resolve().is_relative_to(root)))):
        emit(channel, dict(event="invalid", kind="python", session=uuid.uuid4().hex))
        sys.exit("unsupported nested Python invocation")
    if pytest_cli:
        nested_pytest(real, args, channel, script.resolve().relative_to(root).as_posix())

    # Reserve the first group before imports: even os._exit(0) during discovery
    # must leave evidence. Native discovery binds its paths only after loading.
    paths = {}
    def event(session, stage, **values):
        emit(channel, dict(event=stage, session=session, kind="unittest", **values))

    first = uuid.uuid4().hex
    event(first, "start")

    # Module loaders own their returned leaves, not the framework defining
    # FunctionTestCase or DocTestCase. Class/method selectors bypass this hook.
    if cli:
        load_module = unittest.TestLoader.loadTestsFromModule

        def load(loader, module, *args, **kwargs):
            suite = load_module(loader, module, *args, **kwargs)
            for leaf in leaves(suite):
                origin = getattr(leaf, "_lanes_origin", None)
                if origin is not None and origin is not module:
                    raise ValueError("ambiguous unittest owner")
                leaf._lanes_origin = module
            return suite

        unittest.TestLoader.loadTestsFromModule = load

    def identify(test):
        if cli:
            module = getattr(test, "_lanes_origin", None) or sys.modules[type(test).__module__]
            path, alias = Path(module.__file__), module.__name__
        else:
            path, alias = script, "__main__"
        return path.resolve().relative_to(root).as_posix(), unittest_identity(test, alias)

    completed = Counter()
    completed_ids = {}
    stop_test = unittest.TextTestResult.stopTest
    def stop(result, test):
        stop_test(result, test)
        path, identity = identify(test)
        completed[path] += 1
        completed_ids.setdefault(path, []).append(identity)

    unittest.TextTestResult.stopTest = stop
    original = unittest.TextTestRunner.run
    def observed(runner, suite):
        identities = {}
        for test in leaves(suite):
            path, identity = identify(test)
            identities.setdefault(path, []).append(identity)
        counts = {path: len(ids) for path, ids in identities.items()}
        for path in identities:
            session = uuid.uuid4().hex if paths else first
            paths[session] = path
            if session != first:
                event(session, "start")
        completed.clear()
        completed_ids.clear()
        result = original(runner, suite)
        outcomes = dict(
              bad=len(result.failures) + len(result.errors) + len(result.skipped)
              + len(result.expectedFailures) + len(result.unexpectedSuccesses))
        for session, path in paths.items():
            event(session, "result", collected=counts[path], tests=completed[path],
                  ids=identities[path], completed_ids=completed_ids.get(path, []), **outcomes)
        return result
    unittest.TextTestRunner.run = observed
    code = 0
    try:
        if cli:
            sys.argv = options[1:]
            sys.path[0] = os.getcwd()
            unittest.main(module=None)
        else:
            sys.argv = options
            sys.path[0] = str(script.parent)
            runpy.run_path(str(script), run_name="__main__")
    except SystemExit as error:
        code = error.code if isinstance(error.code, int) else (0 if error.code is None else 1)
        raise
    except BaseException:
        code = 1
        raise
    finally:
        for session, path in paths.items():
            event(session, "finish", path=path, returncode=code)


def leaves(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from leaves(test)
        else:
            yield test


def unittest_identity(test, alias):
    if isinstance(test, unittest.FunctionTestCase):
        function = test._testFunc
        kind, name = "function", function.__module__ + "." + function.__qualname__
    elif isinstance(test, doctest.DocTestCase):
        kind, name = "doctest", test.id()
    else:
        kind, name = "case", test.id()
    if not isinstance(name, str) or not name:
        raise ValueError("missing unittest identity")
    if name.startswith(alias + "."):
        name = "<owner>" + name[len(alias):]
    return kind + ":" + name


def collect_unittest(path):
    # Match module selectors, including namespace packages, while keeping
    # sibling imports available for tests normally launched as scripts.
    # Same-named helper modules in root and tests/ are unsupported;
    # the runner does not detect them.
    root = Path.cwd()
    name = ".".join(path.relative_to(root).with_suffix("").parts)
    sys.path[:1] = [str(root), str(path.parent)]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    suite = unittest.defaultTestLoader.loadTestsFromModule(module)
    ids = sorted(unittest_identity(test, module.__name__) for test in leaves(suite))
    print(json.dumps({"tests": ids}))


def tool_bins():
    bins = [str(Path(sys.executable).parent), str(Path(sys.base_prefix) / "bin"),
            "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    # Keep the installed sandbox runtime reachable without inheriting arbitrary
    # PATH entries. Executables/dependencies selected by the operator are trusted.
    for name in ("codex", "node"):
        tool = shutil.which(name)
        if tool:
            bins.append(str(Path(tool).parent))
    return list(dict.fromkeys(bins))


def missing_tools(commands):
    tools = {"bash", "git", "sh"}
    if any(c["path"].startswith("skills/_lib/ledger/") for c in commands):
        tools.update(("zsh", "dash"))
    if any("sandbox" in c["path"] or "gitdir-envelope" in c["path"] for c in commands):
        tools.add("codex")
    path = os.pathsep.join(tool_bins())
    return sorted(tool for tool in tools if shutil.which(tool, path=path) is None)


def environment(work, root):
    wrapper = work / "bin"
    wrapper.mkdir()
    runner = Path(__file__).resolve()
    bootstrap = 'import runpy, sys; runpy.run_path(sys.argv.pop(1))["python_child"]()'
    text = ('#!/bin/sh\ncase "$1 $2" in\n'
            '  "-B -u"|"-u -B") flags="-B -u" ;;\n'
            '  "-B "*) flags=-B ;; "-u "*) flags=-u ;; *) flags= ;; esac\n'
            f'exec "$LANES_REAL_PYTHON" $flags -c {shlex.quote(bootstrap)} {shlex.quote(str(runner))} "$@"\n')
    for name in {"python", "python3", "python" + str(sys.version_info.major) + "." + str(sys.version_info.minor)}:
        target = wrapper / name
        target.write_text(text)
        target.chmod(0o755)
    env = {"PATH": os.pathsep.join([str(wrapper), *tool_bins()]),
           "LANG": "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8",
           "PYTEST_ADDOPTS": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_PLUGINS": "pytest_timeout",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "LANES_REAL_PYTHON": sys.executable, "LANES_PACKAGE_ROOT": str(root)}
    for name, directory in {"HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
                            "XDG_CACHE_HOME": "cache", "XDG_STATE_HOME": "state", "TMPDIR": "tmp"}.items():
        target = work / directory
        target.mkdir()
        env[name] = str(target)
    return env


def execute(argv, root, env, limit=1800):
    marker = False
    prohibited = False
    with subprocess.Popen(argv, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace", start_new_session=True) as process:
        def kill():
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        timer = threading.Timer(limit, kill)
        timer.start()
        try:
            for line in process.stdout:
                sys.stderr.write(line)
                marker |= line.rstrip("\r\n") == "ALL TESTS PASSED"
                prohibited |= bool(re.match(r"\s*(SKIP|XFAIL|XPASS)(?:\b|:)", line, re.I))
            returncode = process.wait()
        finally:
            timer.cancel()
    return returncode, marker, prohibited


def events(path):
    if not path.exists():
        return []
    return [json.loads(line, object_pairs_hook=pairs) for line in path.read_text().splitlines()]


def sessions(records):
    grouped = {}
    for record in records:
        grouped.setdefault(record["session"], []).append(record)
    return list(grouped.values())


def pytest_result(group, path, baseline=None, collection=False):
    start = [e for e in group if e["event"] == "start"]
    collected = [e for e in group if e["event"] == "collected"]
    finish = [e for e in group if e["event"] == "finish"]
    good = (len(start) == len(collected) == len(finish) == 1
            and start[0].get("path") == path and finish[0].get("returncode") == 0)
    ids = collected[0]["ids"] if len(collected) == 1 else []
    good = good and bool(ids) and len(set(ids)) == len(ids)
    if baseline is not None:
        good = good and ids == baseline
    reports = [e for e in group if e["event"] == "report"]
    expected = Counter((node, phase) for node in ids for phase in ("setup", "call", "teardown"))
    completed = [e["id"] for e in reports if e["phase"] == "teardown" and e["outcome"] == "passed"]
    if not collection:
        good = (good and Counter((e["id"], e["phase"]) for e in reports) == expected
                and all(e["outcome"] == "passed" and not e.get("wasxfail") for e in reports))
    good = good and not any(e["event"] in {"deselected", "collection_error"} for e in group)
    return bool(good), ids, completed


def collect(root, command, env, work):
    path, kind = command["path"], command["kind"]
    if kind == "unittest":
        argv = [sys.executable, "-B", str(Path(__file__).resolve()), "--collect-unittest", str(root / path)]
        result = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True, timeout=300)
        sys.stderr.write(result.stderr)
        data = json.loads(result.stdout) if result.returncode == 0 and result.stdout else {}
        ids = data.get("tests", [])
        return ids if result.returncode == 0 and ids and len(ids) == len(set(ids)) else None
    channel = work / (uuid.uuid4().hex + ".jsonl")
    collect_env = dict(env, LANES_TEST_EVENTS=str(channel))
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--timeout=300", "--collect-only", path]
    status, _, _ = execute(argv, root, collect_env, 300)
    groups = sessions(events(channel))
    if status != 0 or len(groups) != 1:
        return None
    good, ids, _ = pytest_result(groups[0], path, collection=True)
    return ids if good else None


def run_command(root, command, work):
    env = environment(work, root)
    baseline = {}
    targets = ([command] if command["kind"] == "pytest" else []) + command["nested"]
    for target in targets:
        baseline[target["path"]] = collect(root, target, env, work)
    argv = ([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--timeout=300", command["path"]]
            if command["kind"] == "pytest" else ["bash", command["path"]])
    result = dict(event="command", id=command["id"], argv=argv, returncode=1, collected=[], completed=[], nested=[])
    if any(value is None for value in baseline.values()):
        print("incomplete collection: " + command["path"], file=sys.stderr)
        return result
    channel = work / "execution.jsonl"
    env["LANES_TEST_EVENTS"] = str(channel)
    status, marker, prohibited = execute(argv, root, env)
    good = status == 0 and not prohibited
    groups = sessions(events(channel))
    expected = {e["path"]: e["kind"] for e in targets}
    observed = set()
    for group in groups:
        path, kind = group[0].get("path"), group[0].get("kind")
        if kind == "unittest":
            path = group[-1].get("path")
        valid = path in expected and expected[path] == kind and path not in observed
        observed.add(path)
        ids, completed = [], []
        count = 0
        if valid and kind == "pytest":
            valid, ids, completed = pytest_result(group, path, baseline[path])
            if command["kind"] == "bash":
                valid = valid and group[0]["event"] == "reserved"
            count = len(completed)
        elif valid:
            starts = [e for e in group if e["event"] == "start"]
            finishes = [e for e in group if e["event"] == "finish"]
            results = [e for e in group if e["event"] == "result"]
            valid = len(starts) == len(finishes) == len(results) == 1
            if valid:
                count = results[0]["tests"]
                valid = (finishes[0]["returncode"] == 0 and results[0]["bad"] == 0
                         and count == results[0]["collected"] == len(baseline[path]) and count > 0
                         and sorted(results[0]["ids"]) == baseline[path]
                         and sorted(results[0]["completed_ids"]) == baseline[path])
        good = good and valid
        if path == command["path"] and command["kind"] == "pytest":
            result["collected"], result["completed"] = ids, completed
        else:
            result["nested"].append(dict(path=path, returncode=0 if valid else 1, tests=count))
    good = good and observed == set(expected)
    if command["kind"] == "bash":
        good = good and marker
    result["returncode"] = status if status else (0 if good else 1)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commands", required=True, type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        commands = load_inventory(root, args.commands)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print("invalid inventory: " + str(error), file=sys.stderr)
        return 2
    if any(importlib.util.find_spec(name) is None for name in ("pytest", "pytest_timeout")):
        print("missing prerequisites: pytest and pytest-timeout required", file=sys.stderr)
        return 2
    missing = missing_tools(commands)
    if missing:
        print("missing prerequisites: " + ", ".join(missing), file=sys.stderr)
        return 2
    failed, completed = 0, 0
    with tempfile.TemporaryDirectory(prefix="lanes-tests-") as temporary:
        for index, command in enumerate(commands):
            work = Path(temporary) / str(index)
            work.mkdir()
            try:
                result = run_command(root, command, work)
            except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
                print("incomplete command: " + command["id"] + ": " + str(error), file=sys.stderr)
                result = dict(event="command", id=command["id"], argv=[], returncode=1,
                              collected=[], completed=[], nested=[])
            failed += result["returncode"] != 0
            completed += 1
            print(json.dumps(result), flush=True)
    good = completed == len(commands) and failed == 0
    print(json.dumps(dict(event="summary", planned=len(commands), completed=completed, failed=failed, ok=good)), flush=True)
    return 0 if good else 1


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--collect-unittest":
        collect_unittest(Path(sys.argv[2]))
    else:
        sys.exit(main())
