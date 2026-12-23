"""The toolkit's ``scripts/ledger`` passes ``ledger_plugins.MODULES`` in.

Each case copies the wrapper and ``skills/_lib`` into a scratch toolkit and
writes its own ``ledger_plugins.py`` there (the toolkit's registry with the
case's fixture plugins appended), so the toolkit's real plugin registry is
never edited. Only ``--help`` and a database-free fixture verb run; no case
opens a ledger.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WRAPPER = ROOT / "scripts" / "ledger"
LIB = ROOT / "skills" / "_lib"

FIXTURE_VERB = (
    "from ledger.verbs import Result, Verb\n"
    "\n"
    "VERB = Verb(\n"
    "    name={name!r},\n"
    "    help='fixture plugin verb {name}',\n"
    "    add_arguments=lambda parser: None,\n"
    "    run=lambda args, ctx: Result(data={{}}, text='plugin ran'),\n"
    ")\n"
)


def toolkit(tmp_path: Path, plugins: dict[str, str]) -> Path:
    """A scratch toolkit whose plugin registry lists ``plugins`` (module -> verb name)."""
    root = tmp_path / "toolkit"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(WRAPPER, root / "scripts" / "ledger")
    lib = root / "skills" / "_lib"
    shutil.copytree(
        LIB,
        lib,
        ignore=shutil.ignore_patterns("__pycache__", "tests", "ledger_plugins.py"),
    )
    for module, verb in plugins.items():
        (lib / f"{module}.py").write_text(FIXTURE_VERB.format(name=verb), encoding="utf-8")
    imports = "".join(f"import {module}\n" for module in plugins)
    listed = "".join(f"    {module},\n" for module in plugins)
    (lib / "ledger_plugins.py").write_text(
        (LIB / "ledger_plugins.py").read_text(encoding="utf-8")
        + f"\n{imports}\nMODULES = MODULES + (\n{listed})\n",
        encoding="utf-8",
    )
    return root


def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "PYTHONPATH" and not key.startswith("LEDGER_")
    }
    return subprocess.run(
        [sys.executable, str(root / "scripts" / "ledger"), *args],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_the_toolkit_plugin_registry_lists_import_and_recall() -> None:
    sys.path.insert(0, str(LIB))
    try:
        import ledger_plugins
    finally:
        sys.path.remove(str(LIB))
    assert [module.__name__ for module in ledger_plugins.MODULES] == [
        "ledger_import.import_cli",
        "recall.ledger_verb",
    ]


def _help_verbs(stdout: str) -> set[str]:
    match = re.search(r"\{([a-z,-]+)\}", stdout)
    assert match, stdout
    return set(match.group(1).split(","))


def test_the_real_wrapper_adds_import_and_recall_to_the_leaf_verbs() -> None:
    sys.path.insert(0, str(LIB))
    try:
        from ledger.verbs import discover_verbs
    finally:
        sys.path.remove(str(LIB))
    leaf = set(discover_verbs())
    assert not {"import", "recall"} & leaf
    result = run(ROOT, "--help")
    assert result.returncode == 0, result.stderr
    assert _help_verbs(result.stdout) == leaf | {"import", "recall"}


def test_wrapper_shows_a_plugin_verb_in_help(tmp_path: Path) -> None:
    root = toolkit(tmp_path, {"fixture_hello": "zz-hello"})
    result = run(root, "--help")
    assert result.returncode == 0, result.stderr
    assert "zz-hello" in result.stdout
    assert {"import", "recall", "zz-hello"} <= _help_verbs(result.stdout)


def test_wrapper_runs_a_plugin_verb(tmp_path: Path) -> None:
    root = toolkit(tmp_path, {"fixture_hello": "zz-hello"})
    result = run(root, "--db", str(tmp_path / "ledger.db"), "zz-hello")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "plugin ran\n"


def test_wrapper_refuses_a_plugin_that_shadows_a_leaf_verb(tmp_path: Path) -> None:
    root = toolkit(tmp_path, {"fixture_shadow": "note"})
    result = run(root, "--help")
    assert result.returncode == 3, result.stdout + result.stderr
    assert "fixture_shadow cannot add verb 'note'" in result.stderr
    assert "Traceback" not in result.stderr


def test_wrapper_with_no_extra_plugins_matches_the_real_wrapper_help(tmp_path: Path) -> None:
    root = toolkit(tmp_path, {})
    scratch = run(root, "--help")
    real = run(ROOT, "--help")
    assert scratch.returncode == 0 and real.returncode == 0, scratch.stderr + real.stderr
    assert scratch.stdout == real.stdout
