"""Checkout paths stay physical; tracked callers cannot retain removed locations.

Static grammar: literal slash paths and constant Python slash-joins, including
shell-relative ../skills paths. Concrete lanes filenames must be tracked;
directory and glob references are not filenames. Only named frozen history and
the generated harness-map site are exempt from both scans. The lanes-reference
scan also exempts launchd-kit/serotine_usage.py, a vendored job-host mirror.
Cards themselves move separately; executable command literals in their tests
deliberately remain visible here.
"""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
LANES = ROOT / "scripts" / "lanes"
MODULES = ("spawn_ledger", "spawn_fields", "meter_board", "anthropic_usage")
# Vendored job-host mirror; fix its stale comment upstream with a follow-up pin bump.
LANES_REFERENCE_EXEMPT = {"launchd-kit/serotine_usage.py"}


def tracked_files():
    return set(subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=ROOT, text=True,
    ).split("\0")) - {""}


def probe(tmp_path, directory, program):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    result = subprocess.run(
        [sys.executable, "-I", "-c", "import sys; from pathlib import Path; "
         "sys.path.insert(0, sys.argv[1]); " + program, str(directory), str(ROOT)],
        cwd=tmp_path, env={**os.environ, "HOME": str(home), "PYTHONPATH": ""},
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


@pytest.mark.parametrize("name", MODULES)
def test_move_unique_modules(name):
    paths = tracked_files()
    expected = f"scripts/lanes/{name}.py"
    assert {p for p in paths if Path(p).name == f"{name}.py"} == {expected}
    module = importlib.import_module(name)
    assert Path(module.__file__).resolve() == ROOT / expected
    assert module.ROOT == ROOT
    assert (ROOT / expected).is_file()


def test_move_window_table():
    import spawn_ledger as sl
    assert sl.MODEL_WINDOW_TABLE == ROOT / "skills" / "_lib" / "model-windows.tsv"
    assert sl.MODEL_WINDOW_TABLE.is_file()
    assert sl.MODEL_WINDOW_TABLE.relative_to(ROOT).as_posix() in tracked_files()
    kinds = set()
    for row in sl.MODEL_WINDOW_TABLE.read_text().splitlines():
        if not row or row.startswith("#"):
            continue
        kind, key, window = row.split("\t")
        assert kind in {"model", "suffix"}, row
        # A suffix is not a model id. Probe it on an id with no row of its own,
        # so that only the suffix row can answer.
        model = key if kind == "model" else f"claude-unlisted{key}"
        assert sl.lookup_claude_table_window(model) == int(window), row
        kinds.add(kind)
    assert kinds == {"model", "suffix"}


def test_window_table_has_no_person_tool_hit():
    table = "skills/_lib/model-windows.tsv"
    # The scan only reads some parts; outside them it would report nothing.
    assert json.loads((ROOT / "layers.json").read_text())["parts"][table] == "lanes"
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check-layers.py"), "--report"],
        cwd=ROOT, text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    rows = [line.split("\t") for line in result.stdout.splitlines()]
    assert ["person-tools"] in rows
    hits = [row for row in rows
            if row[0].startswith("person-tool") and row[1:2] == [json.dumps(table)]]
    assert hits == []


def test_move_model_selection():
    import meter_board as mb
    assert mb.MODEL_SELECTION_PATH == ROOT / "scripts" / "model-selection.sh"
    assert mb.MODEL_SELECTION_PATH.is_file()


@pytest.mark.parametrize("name", ["pool_config", "harness_root", "overrides"])
def test_move_lib_loader(name):
    import meter_board as mb
    path = ROOT / "skills" / "_lib" / f"{name}.py"
    assert Path(getattr(mb, name).__file__) == path
    assert path.is_file()


def test_move_declared_windows():
    # The windows come from the loaded configuration, not from a file the module names.
    import meter_board as mb
    from types import SimpleNamespace

    sys.path.insert(0, str(ROOT / "scripts" / "tests"))
    from test_lane_engine_identity import POOL_BASELINE_EXAMPLE

    assert not hasattr(mb, "POOL_DEFAULTS_PATH")
    assert not hasattr(mb, "DECLARED_WINDOWS")
    document = json.loads(POOL_BASELINE_EXAMPLE.read_text())
    config = SimpleNamespace(pools=tuple(
        SimpleNamespace(id=p["id"], windows=tuple(p.get("windows", ()))) for p in document["pools"]
    ))
    assert {(s.pool_id, s.label) for s in mb.declared_windows(config)} == {
        (p["id"], w) for p in document["pools"] for w in p.get("windows", ())
    }
    assert mb.declared_windows(None) == ()


def test_move_guidance_fresh_interpreter(tmp_path):
    probe(tmp_path, LANES,
          "import meter_board as mb; import anthropic_usage as au; "
          "assert mb.anthropic_usage is au; "
          "g = mb._guidance_modules(); "
          "expected = Path(sys.argv[2]) / 'skills' / '_lib'; "
          "assert sys.path[0] == str(expected), sys.path; "
          "assert expected.is_dir(); "
          "assert Path(g.__file__).resolve() == expected / 'ledger' / 'guidance.py'")


@pytest.mark.parametrize("name", ["mix_report", "efficiency_line", "close_records_rail", "close_ask_rail"])
def test_move_skill_symlink_importer(tmp_path, name):
    alias = tmp_path / "skill-alias"
    alias.symlink_to(ROOT / "skills" / "session-handoff", target_is_directory=True)
    # Observe this importer's own insert, before a sibling can mask a wrong one.
    probe(tmp_path, alias,
          "inserts = []; original = sys.path; "
          "Spy = type('Spy', (list,), {'insert': lambda self, i, p: "
          "(inserts.append(p), list.insert(self, i, p))[-1]}); "
          "sys.path = Spy(original); "
          f"import {name} as rail; "
          "expected = str(Path(sys.argv[2]) / 'scripts' / 'lanes'); "
          "assert inserts[0] == expected, inserts; "
          "import spawn_fields; "
          "assert Path(spawn_fields.__file__).resolve() == Path(expected) / 'spawn_fields.py'; "
          + ("import spawn_ledger; assert rail.spawn_ledger is spawn_ledger; "
             "spawn_ledger.SESSIONS_DIR = Path('/synthetic-transcripts'); "
             "assert rail.spawn_ledger.SESSIONS_DIR == Path('/synthetic-transcripts')"
             if name != "close_ask_rail" else
             "assert rail.split_trailing_attribution is spawn_fields.split_trailing_attribution"))


@pytest.mark.parametrize("name", MODULES)
def test_move_checkout_symlink(tmp_path, name):
    alias = tmp_path / "checkout"
    alias.symlink_to(ROOT, target_is_directory=True)
    probe(tmp_path, alias / "scripts" / "lanes",
          f"import {name} as m; assert m.ROOT == Path(sys.argv[2]), m.ROOT")


def test_move_layers_keys():
    parts = json.loads((ROOT / "layers.json").read_text())["parts"]
    for name in MODULES:
        assert parts[f"scripts/lanes/{name}.py"] == "lanes"
        assert "/".join(("skills", "session-handoff", f"{name}.py")) not in parts
    for path in (
        "tests/fixtures/spawn_ledger",
        "skills/_lib/tests/fixtures/pool_config_toolkit",
        "scripts/lanes/tests/fixtures/spawn_ledger",
        "scripts/lanes/tests/fixtures/meter_board_runway.json",
        "scripts/lanes/tests/fixtures/omp_usage_sample_2026-09-28.txt",
        *(f"scripts/lanes/tests/test_{n}.py" for n in ("spawn_ledger", "meter_board", "meter_board_guidance", "anthropic_usage")),
    ):
        assert parts[path] == "lanes"
        assert (ROOT / path).exists()


def code_inventory():
    for path in sorted(tracked_files()):
        if path == "skills/_lib/tests/fixtures/sot_events/live-wave-current-slice.md" or path.startswith("docs/harness-map/site/"):
            continue
        p = Path(path)
        code = p.suffix in {".py", ".sh", ".js", ".mjs", ".ts"}
        code |= path.startswith("scripts/") and not p.suffix
        code |= path.startswith(".github/")
        code |= "/tests/" in path or path.startswith("tests/")
        if not code or not (ROOT / path).is_file():
            continue
        try:
            yield path, (ROOT / path).read_text()
        except UnicodeDecodeError:
            continue


def test_move_no_old_code_path():
    join = r"(?:/|['\"]\s*/\s*['\"])"
    pattern = re.compile("session-handoff" + join + "(?:" + "|".join(MODULES) + r")\.py\b")
    failures = []
    for path, text in code_inventory():
        for match in pattern.finditer(text):
            failures.append(f"{path}:{text[:match.start()].count(chr(10)) + 1}: {match.group()}")
    assert not failures, "old module paths:\n" + "\n".join(failures)


def test_move_lanes_reference_exists():
    paths = tracked_files()
    prefix = "/".join(("scripts", "lanes", ""))
    join = r"(?:/|['\"]\s*/\s*['\"])"
    pattern = re.compile("scripts" + join + "lanes" + join + r"([\w.-]+\.(?:py|sh|json|tsv))\b")
    failures = []
    for path, text in code_inventory():
        if path in LANES_REFERENCE_EXEMPT:
            continue
        for match in pattern.finditer(text):
            target = prefix + match.group(1)
            if target not in paths:
                failures.append(f"{path}: untracked lanes target {target}")
    assert not failures, "\n".join(failures)
