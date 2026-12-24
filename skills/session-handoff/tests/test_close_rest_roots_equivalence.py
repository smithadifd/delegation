"""Replay the supplied-root migration's parent with synthetic, fixed-clock inputs.

cases.json describes HOME-relative root tuples, JSONL tool records, five-column
spawn rows and symlinks. No live session/configuration is read. expected.json
records _main(argv)'s status/stdout/stderr, both path resolvers, and the returned
native/host decision at the immutable parent named below. Only the temporary
sandbox prefix is normalized; messages, ordering and decisions compare exactly.

The historical recorder uses the same observer against an archived parent tree;
its sibling declaration receives the same profile the current rail gets via XDG.
Each child imports a fresh rail, so root snapshots cannot leak between profiles.
"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests/fixtures/close-rest/roots"
BEFORE = "9cc62b5b187f0dde401bd709cea349be38f250d2"
MIGRATION = "a9e348419c619f91ee76baddebaa9309b4bbddc7"


def fixture_document():
    return json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))


def materialize(base, case, document):
    """Build only fixture-owned HOME, XDG, root and scratch paths."""
    profile = document["profiles"][case.get("profile", "historic")]
    home = base / "home"
    config = base / "xdg" / "harness-core"
    scratch = base / "scratch"
    for directory in (home, config, scratch):
        directory.mkdir(parents=True)
    (config / "close-roots.json").write_text(json.dumps(profile), encoding="utf-8")
    paths = {"home": str(home), "scratch": str(scratch)}
    for role, key in (("primary", "primary_session"), ("secondary", "secondary_session")):
        root = home.joinpath(*profile[key])
        paths[role] = str(root)
        paths[role + "_parent"] = str(root.parent)
        if case.get("root_alias") == role:
            target = scratch / role
            target.mkdir()
            root.parent.mkdir(parents=True, exist_ok=True)
            root.symlink_to(target, target_is_directory=True)
    text = "".join(json.dumps(record) + "\n" for record in document["transcripts"][case["text"]])
    inputs = {}
    for kind, content in (("session", text), ("ledger", document["ledgers"][case.get("ledger_kind", "marker")])):
        if kind not in case:
            continue
        target = Path(case[kind].format(**paths))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        if kind + "_link" in case:
            link = Path(case[kind + "_link"].format(**paths))
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
            target = link
        inputs[kind] = str(target)
    return inputs


def observe(rail_path, base, inputs):
    """Run in an isolated child with no inherited configuration or ledger."""
    environment = {
        "HOME": str(base / "home"),
        "XDG_CONFIG_HOME": str(base / "xdg"),
        "TMPDIR": str(base / "scratch"),
        "LC_ALL": "C",
    }
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(rail_path)],
        input=json.dumps(inputs), text=True, capture_output=True, cwd=base / "scratch",
        env=environment, timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    # Darwin's temporary directory alias is resolved by the caller before use.
    return json.loads(result.stdout.replace(str(base), "$SANDBOX"))


def _observe_child(rail_path, inputs):
    spec = importlib.util.spec_from_file_location("_close_rest_roots_observed", rail_path)
    rail = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = rail
    spec.loader.exec_module(rail)
    session = inputs["session"]
    argv = [session]
    ledger = inputs.get("ledger")
    if ledger is not None:
        argv += ["--spawn-ledger", ledger]
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = rail._main(argv)
    text = Path(session).read_text(encoding="utf-8")
    if ledger is None:
        decision = rail.check_close_ask_rail(rail.iter_tool_uses(text))
    else:
        marker, agents, error = rail._ledger_marker(Path(ledger).read_text(encoding="utf-8"))
        assert error is None, error
        decision = rail.check_omp_close_ask_rail(text, marker, agents)
    session_path, session_reason = rail._resolve_session_path(session, False)
    ledger_path, ledger_reason = rail._resolve_spawn_ledger_path(ledger, False) if ledger else (None, None)
    return {
        "status": status, "stdout": out.getvalue(), "stderr": err.getvalue(),
        "decision": decision,
        "session_resolution": [str(session_path) if session_path else None, session_reason],
        "ledger_resolution": [str(ledger_path) if ledger_path else None, ledger_reason],
        "roots": [rail.SESSIONS_ROOT_PARTS, rail.OMP_SESSIONS_ROOT_PARTS],
    }


if __name__ == "__main__":
    print(json.dumps(_observe_child(Path(sys.argv[1]), json.load(sys.stdin))))
else:
    import pytest

    DOCUMENT = fixture_document()
    EXPECTED = json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))
    CASE_IDS = [case["id"] for case in DOCUMENT["cases"]]
    if not CASE_IDS:
        raise ValueError("close-root cases must not be empty")
    if len(set(CASE_IDS)) != len(CASE_IDS):
        raise ValueError("close-root case ids must be unique")
    if set(CASE_IDS) != set(EXPECTED["cases"]):
        raise ValueError("close-root case ids must match expected.json")

    @pytest.mark.parametrize("case", DOCUMENT["cases"], ids=lambda case: case["id"])
    def test_close_rest_roots_equivalence(tmp_path, case):
        assert EXPECTED["before_commit"] == BEFORE
        assert EXPECTED["migration_commit"] == MIGRATION
        base = tmp_path.resolve()
        inputs = materialize(base, case, DOCUMENT)
        actual = observe(ROOT / "skills/session-handoff/close_ask_rail.py", base, inputs)
        assert actual == EXPECTED["cases"][case["id"]], f"historical close-rail mismatch: {case['id']}"
