"""Isolated source-declaration failures and historic-root consumer behavior."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
import re
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import types

import pytest

ROOT = Path(__file__).resolve().parents[3]
MESSAGE = "invalid session-root declaration"
NATIVE = json.dumps({"message": {"content": [{"type": "tool_use", "name": "Agent", "input": {"subagent_type": "close-escalation-reviewer"}}]}}) + "\n"
HOST = json.dumps({"type": "message", "timestamp": "2026-09-22T10:00:00Z", "message": {"role": "assistant", "content": [{"type": "toolCall", "name": "task", "arguments": {"tasks": [{"agent": "reviewer", "name": "close-escalation-reviewer"}]}}]}}) + "\n"
LEDGER = "2026-09-22T09:00:00Z\tclose-escalation-reviewer\tunused\treviewer\tagent://close-escalation-reviewer\n"


def declaration():
    # Independent historic fixtures, not values read from the new source.
    return {"primary_session": [".claude", "projects"], "secondary_session": [".omp", "agent", "sessions"]}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    skill = checkout / "skills/session-handoff"
    lanes = checkout / "scripts/lanes"
    skill.mkdir(parents=True)
    lanes.mkdir(parents=True)
    shutil.copyfile(ROOT / "skills/session-handoff/close_ask_rail.py", skill / "close_ask_rail.py")
    for pattern in ("close_roots_contract.py",):
        for path in (ROOT / "skills/session-handoff").glob(pattern):
            shutil.copyfile(path, skill / path.name)
    shutil.copyfile(ROOT / "scripts/lanes/spawn_fields.py", lanes / "spawn_fields.py")
    overrides = checkout / "skills/_lib/overrides.py"
    overrides.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "skills/_lib/overrides.py", overrides)
    config = tmp_path / "config/harness-core"
    config.mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/lanes/tests/fixtures/close-config/close-roots.json", config / "close-roots.json")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(cwd)
    return skill, home, cwd


def source(skill, leaf="close-roots.json"):
    return Path(os.environ["XDG_CONFIG_HOME"]) / "harness-core" / leaf if leaf.endswith(".json") else skill / leaf


def payload(home, secondary=False, host=False):
    root = home / (".omp/agent/sessions" if secondary else ".claude/projects")
    root.mkdir(parents=True, exist_ok=True)
    transcript = root / "session.jsonl"
    transcript.write_text(HOST if host else NATIVE)
    ledger = root / "spawns.tsv"
    ledger.write_text(LEDGER)
    return transcript, ledger


def cli(skill, *args):
    return subprocess.run([sys.executable, "-I", str(skill / "close_ask_rail.py"), *map(str, args)], capture_output=True, timeout=10, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})


def refused(result):
    detail = re.sub(rb" \((?:missing|provenance|unreadable|encoding|json|schema)\): [^\n]+", b"", result.stderr)
    assert (result.returncode, result.stdout, detail) == (2, b"REFUSE\n", b"  invalid session-root declaration\n"), (result.returncode, result.stdout, result.stderr)


def passed(result):
    assert (result.returncode, result.stdout, result.stderr) == (0, b"PASS\n", b""), (result.returncode, result.stdout, result.stderr)


def load(skill):
    spec = importlib.util.spec_from_file_location("_roots_profile_rail", skill / "close_ask_rail.py")
    module = importlib.util.module_from_spec(spec)
    # The unchanged rail's dataclass requires its own registration, not the helper's.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


def test_malformed_source_precedes_input_and_flag(rig):
    skill, home, _ = rig
    transcript, ledger = payload(home, host=True)
    source(skill).write_text("{")
    refused(cli(skill, transcript, "--spawn-ledger", ledger))
    refused(cli(skill, transcript, "--allow-path"))
    refused(cli(skill, "missing-input", "--spawn-ledger", "missing-ledger"))


@pytest.mark.parametrize("primary", [True, False])
@pytest.mark.parametrize("secondary", [True, False])
@pytest.mark.parametrize("host", [True, False])
def test_historic_union(rig, primary, secondary, host):
    skill, home, _ = rig
    transcript, _ = payload(home, secondary=not primary, host=host)
    _, ledger = payload(home, secondary=secondary)
    # Keep transcript content when both fixtures share a root.
    transcript.write_text(HOST if host else NATIVE)
    passed(cli(skill, transcript, "--spawn-ledger", ledger))


@pytest.mark.parametrize("secondary", [False, True])
def test_no_broadening(rig, secondary):
    skill, home, _ = rig
    parent = home / (".omp/agent" if secondary else ".claude")
    outside = parent / "sibling/session.jsonl"
    outside.parent.mkdir(parents=True)
    outside.write_text(NATIVE)
    result = cli(skill, outside)
    assert result.returncode == 2 and result.stdout == b"REFUSE\n" and b"refusing non-session-file input:" in result.stderr, result


def invalid_sources():
    yield "encoding", b'{"primary_session":[".claude","projects"],"secondary_session":[".omp","agent","sessions"]}\xff'
    yield "json", b"{"
    for value in ([], None, True, 7, "text"):
        yield "top-" + repr(value), json.dumps(value).encode()
    data = declaration()
    yield "extra", json.dumps({**data, "extra": []}).encode()
    for role in data:
        yield "missing-" + role, json.dumps({k: v for k, v in data.items() if k != role}).encode()
        for value in ([], "string", {}, None, False, 3):
            yield role + "-array-" + repr(value), json.dumps({**data, role: value}).encode()
        for part in ("", ".", "..", "/absolute", "a/b", "a\\b", "~", "a~b", "$HOME", "a$b", "\0", None, True, 2, {}, [], float("nan"), float("inf"), -float("inf")):
            yield role + "-part-" + repr(part), json.dumps({**data, role: [part]}).encode()
        original = json.dumps(data)
        field = json.dumps(role) + ":" + json.dumps(data[role])
        yield role + "-duplicate-equal", (original[:-1] + "," + field + "}").encode()
        yield role + "-duplicate-conflict", (original[:-1] + "," + json.dumps(role) + ':["other"]}').encode()
    yield "nested-duplicate", b'{"primary_session":[{"x":1,"x":1}],"secondary_session":[".omp","agent","sessions"]}'


@pytest.mark.parametrize("name,raw", list(invalid_sources()), ids=[name for name, _ in invalid_sources()])
def test_whole_source_validation(rig, name, raw):
    skill, home, _ = rig
    transcript, _ = payload(home)
    source(skill).write_bytes(raw)
    refused(cli(skill, transcript))
    with pytest.raises(OSError, match="^invalid session-root declaration \\(") as error:
        load(skill)
    expected = "encoding" if name == "encoding" else "json" if name == "json" or "duplicate" in name else "schema"
    assert error.value.reason == expected


@pytest.mark.parametrize("leaf", ["close-roots.json", "close_roots_contract.py"])
@pytest.mark.parametrize("kind", ["missing", "symlink", "directory"])
def test_source_leaf_provenance(rig, leaf, kind):
    skill, home, cwd = rig
    transcript, _ = payload(home)
    path = source(skill, leaf)
    # Preserve the original source by rename; never follow a leaf selector.
    target = cwd / leaf
    path.rename(target)
    if kind == "symlink":
        path.symlink_to(target)
    elif kind == "directory":
        path.mkdir()
    refused(cli(skill, transcript))
    with pytest.raises(OSError, match="^invalid session-root declaration") as error:
        load(skill)
    assert error.value.reason == ("missing" if kind == "missing" else "provenance")


@pytest.mark.parametrize("entrance", ["spec", "runpy", "bare"])
def test_import_failure_publishes_no_fallback(rig, entrance):
    skill, home, _ = rig
    transcript, _ = payload(home)
    source(skill).write_text("{}")
    program = "import sys,runpy,importlib.util; from pathlib import Path; p=Path(sys.argv[1]); "
    action = {"spec": "s=importlib.util.spec_from_file_location('rail',p); m=importlib.util.module_from_spec(s); sys.modules[s.name]=m; s.loader.exec_module(m)", "runpy": "runpy.run_path(str(p),run_name='not_main')", "bare": "sys.path.insert(0,str(p.parent)); import close_ask_rail"}[entrance]
    # Unhandled narrow import errors retain the natural importer traceback boundary.
    result = subprocess.run([sys.executable, "-I", "-c", program + action, str(skill / "close_ask_rail.py")], capture_output=True, timeout=10)
    assert result.returncode != 0 and result.stdout == b"", result
    assert result.stderr.rstrip().endswith(f"_DeclarationError: invalid session-root declaration (schema): {source(skill)}".encode()), result.stderr
    with pytest.raises(OSError, match="^invalid session-root declaration \\(schema\\): "):
        module = load(skill)
        module._resolve_session_path(str(transcript), False)


def test_parser_precedes_source_failure(rig):
    skill, _, _ = rig
    source(skill).write_text("{}")
    help_result = cli(skill, "--help")
    assert help_result.returncode == 0 and help_result.stdout.startswith(b"usage:") and help_result.stderr == b"", help_result
    invalid = cli(skill, "--unknown")
    assert invalid.returncode == 2 and invalid.stdout == b"" and b"usage:" in invalid.stderr and MESSAGE.encode() not in invalid.stderr, invalid


def test_helper_implementation_failure_is_not_declaration_data(rig):
    skill, _, _ = rig
    (skill / "close_roots_contract.py").write_text("invalid syntax !")
    result = cli(skill, "missing")
    assert result.returncode == 1 and result.stdout == b"" and b"SyntaxError" in result.stderr, result


@pytest.mark.parametrize("leaf", ["close-roots.json", "close_roots_contract.py"])
def test_unreadable_source_maps_narrowly(rig, monkeypatch, leaf):
    skill, _, _ = rig
    original_read, original_open = Path.read_bytes, os.open
    def denied(path, *args, **kwargs):
        if path == source(skill, leaf):
            raise PermissionError("synthetic source denial")
        return original_open(path, *args, **kwargs)
    def denied_helper(path):
        if path == source(skill, leaf):
            raise PermissionError("synthetic source denial")
        return original_read(path)
    monkeypatch.setattr(os, "open", denied)
    monkeypatch.setattr(Path, "read_bytes", denied_helper)
    with pytest.raises(OSError, match="^invalid session-root declaration") as error:
        load(skill)
    assert error.value.reason == "unreadable"


@pytest.mark.parametrize("leaf", ["close_roots_contract.py"])
def test_source_metadata_errors_map_narrowly(rig, monkeypatch, leaf):
    skill, _, _ = rig
    original = Path.lstat
    def denied(path, *args, **kwargs):
        if path == skill / leaf:
            raise PermissionError("synthetic metadata denial")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "lstat", denied)
    with pytest.raises(OSError, match="^invalid session-root declaration") as error:
        load(skill)
    assert error.value.reason == "unreadable"




@pytest.mark.parametrize("alias", ["skill", "checkout"])
def test_supported_alias_and_decoys(rig, monkeypatch, alias):
    skill, home, cwd = rig
    transcript, ledger = payload(home, host=True)
    # Opposing cwd, ambient-module, old-location and live-profile decoys.
    decoy = {"primary_session": ["decoy"], "secondary_session": ["decoy-secondary"]}
    (cwd / "close-roots.json").write_text(json.dumps(decoy))
    (cwd / "close_roots_contract.py").write_text("raise RuntimeError('ambient helper executed')")
    retired = skill.parents[1] / "integrations/session-close"
    retired.mkdir(parents=True)
    (retired / "ask-roots.json").write_text(json.dumps(decoy))
    (home / "settings.json").write_text(json.dumps(decoy))
    monkeypatch.setenv("CLOSE_ROOTS_PROFILE", str(cwd / "close-roots.json"))
    monkeypatch.setitem(sys.modules, "close_roots_contract", types.ModuleType("close_roots_contract"))
    monkeypatch.syspath_prepend(str(cwd))
    link = cwd / "entrance"
    target = skill if alias == "skill" else skill.parents[1]
    link.symlink_to(target, target_is_directory=True)
    entrance = link if alias == "skill" else link / "skills/session-handoff"
    module = load(entrance)
    assert module._resolve_session_path(str(transcript), False) == (transcript.resolve(), None)
    passed(cli(entrance, transcript, "--spawn-ledger", ledger))
    outsider = home / "decoy/session.jsonl"
    outsider.parent.mkdir()
    outsider.write_text(NATIVE)
    assert module._resolve_session_path(str(outsider), False)[0] is None


def test_snapshot_current_home_and_public_tuples(rig, monkeypatch):
    skill, home, cwd = rig
    first, first_ledger = payload(home, host=True)
    module = load(skill)
    assert type(module.SESSIONS_ROOT_PARTS) is tuple and type(module.OMP_SESSIONS_ROOT_PARTS) is tuple
    # Changes after initialization cannot change either input's authority.
    source(skill).write_text("{}")
    (skill / "close_roots_contract.py").rename(cwd / "retired-helper.py")
    assert module._main([str(first), "--spawn-ledger", str(first_ledger)]) == 0
    other_home = cwd / "next-home"
    monkeypatch.setenv("HOME", str(other_home))
    for secondary in (False, True):
        transcript, ledger = payload(other_home, secondary=secondary, host=True)
        assert module._sessions_root() == other_home / ".claude/projects"
        assert module._main([str(transcript), "--spawn-ledger", str(ledger)]) == 0
    # Existing mutable public tuple bindings remain the actual inputs to containment.
    module.SESSIONS_ROOT_PARTS = ("custom-primary",)
    module.OMP_SESSIONS_ROOT_PARTS = ("custom-secondary",)
    for name in ("custom-primary", "custom-secondary"):
        root = other_home / name
        root.mkdir()
        transcript = root / "session.jsonl"
        transcript.write_text(NATIVE)
        assert module._main([str(transcript)]) == 0


def test_independent_initializations(rig):
    skill, home, _ = rig
    transcript, ledger = payload(home, host=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: cli(skill, transcript, "--spawn-ledger", ledger), range(2)))
    for result in results:
        passed(result)


@pytest.mark.parametrize("ancestor", [False, True])
def test_loader_parent_provenance(rig, monkeypatch, ancestor):
    skill, _, cwd = rig
    original = Path.lstat
    target = skill.parent if ancestor else skill
    substitute = cwd / "substitute"
    shutil.copytree(target, substitute)
    substituted_helper = substitute / ("session-handoff/close_roots_contract.py" if ancestor else "close_roots_contract.py")
    substituted_helper.write_text("raise RuntimeError('substituted helper executed')")
    moved = target.with_name("original-parent")
    swapped = False
    def swap(path, *args, **kwargs):
        nonlocal swapped
        metadata = original(path, *args, **kwargs)
        if path == skill and not swapped:
            target.rename(moved)
            target.symlink_to(substitute, target_is_directory=True)
            swapped = True
        return metadata
    monkeypatch.setattr(Path, "lstat", swap)
    with pytest.raises(OSError, match="^invalid session-root declaration") as error:
        load(skill)
    assert error.value.reason == "provenance"


def test_single_snapshot_before_publication(rig, monkeypatch):
    skill, home, _ = rig
    transcript, ledger = payload(home, host=True)
    original = os.open
    reads = []
    def replace_after_open(path, *args, **kwargs):
        descriptor = original(path, *args, **kwargs)
        if path == source(skill):
            reads.append(path)
            path.rename(path.with_suffix(".retained"))
            path.write_text("{}")
        return descriptor
    monkeypatch.setattr(os, "open", replace_after_open)
    module = load(skill)
    assert module._main([str(transcript), "--spawn-ledger", str(ledger)]) == 0
    assert len(reads) == 1


@pytest.mark.parametrize("leaf", ["close_roots_contract.py"])
@pytest.mark.parametrize("mode", [stat.S_IFDIR, stat.S_IFIFO])
def test_nonregular_source_metadata(rig, monkeypatch, leaf, mode):
    skill, _, _ = rig
    original_stat = Path.lstat
    original_read = Path.read_bytes
    def nonregular(path, *args, **kwargs):
        metadata = original_stat(path, *args, **kwargs)
        if path == skill / leaf:
            fields = list(metadata)
            fields[0] = mode
            return os.stat_result(fields)
        return metadata
    def never_read(path):
        assert path != skill / leaf, "nonregular source was opened"
        return original_read(path)
    monkeypatch.setattr(Path, "lstat", nonregular)
    monkeypatch.setattr(Path, "read_bytes", never_read)
    with pytest.raises(OSError, match="^invalid session-root declaration") as error:
        load(skill)
    assert error.value.reason == "provenance"


def test_parser_recursion_boundary(rig, monkeypatch, capsys):
    skill, home, _ = rig
    transcript, _ = payload(home)
    def parser_limit(*args, **kwargs):
        raise RecursionError("synthetic JSON parser nesting limit")
    monkeypatch.setattr(json, "loads", parser_limit)
    monkeypatch.setattr(sys, "argv", [str(skill / "close_ask_rail.py"), str(transcript)])
    with pytest.raises(SystemExit) as exit_status:
        runpy.run_path(str(skill / "close_ask_rail.py"), run_name="__main__")
    output = capsys.readouterr()
    assert (exit_status.value.code, output.out, output.err) == (2, "REFUSE\n", f"  invalid session-root declaration (json): {source(skill)}\n")
