"""Consumer proof for the supplied close-evidence declaration."""
from __future__ import annotations

import importlib.util
import json
import hashlib
import os
import re
from pathlib import Path
import shutil
import runpy
from types import SimpleNamespace
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / "skills/session-handoff"


@pytest.mark.parametrize("path", (
    "skills/session-handoff/close_evidence_contract.py",
))
def test_close_evidence_sources_require_guard_tier(path):
    spec = importlib.util.spec_from_file_location(
        "close_evidence_review_receipts", ROOT / "scripts/review_receipts.py")
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    assert (reader.guard_match(path), reader.diff_tier([path])) == (
        [path], ("guard", [path]))


@pytest.fixture
def owed_lane_tmp(monkeypatch, tmp_path):
    from test_owed_design_passes import receipt_rig
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    yield from receipt_rig.in_process_tempdir(monkeypatch, Path(os.path.realpath(tmp_path)))


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """Copy source dependencies; no declaration reads may escape this tree."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("LEDGER_DB", raising=False)
    (tmp_path / "home").mkdir()
    skill = tmp_path / "tree/skills/session-handoff"
    skill.mkdir(parents=True)
    for name in ("single_family_docs_batch.py", "close_records_rail.py", "owed_design_passes.py",
                 "inseat_build_rail.py", "close_evidence_contract.py"):
        shutil.copy2(SKILL / name, skill / name)
    for name in ("scripts/lanes/spawn_ledger.py", "scripts/lane_engine_identity.py",
                 "scripts/lane_engine.py", "skills/_lib/overrides.py",
                 "skills/_lib/sot_rows.py", "skills/_lib/contract_grammar.py"):
        target = skill.parents[1] / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    config = tmp_path / "config" / "harness-core"
    config.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts/lanes/tests/fixtures/close-config/close-evidence.json", config / "close-evidence.json")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    return skill


def source(skill, leaf="close-evidence.json"):
    return Path(os.environ["XDG_CONFIG_HOME"]) / "harness-core" / leaf if leaf.endswith(".json") else skill / leaf


def cli(skill, script, *args):
    env = {"HOME": str(skill.parents[2] / "home"), "PATH": os.defpath,
           "XDG_CONFIG_HOME": os.environ["XDG_CONFIG_HOME"],
           "LC_ALL": "C", "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-B", "-I", str(skill / script), *map(str, args)],
                          cwd=skill.parents[2], env=env, capture_output=True, timeout=10)


def test_batch_corrupt_source_beats_empty_merge_success(tree):
    source(tree).write_text("[]", encoding="utf-8")
    result = cli(tree, "single_family_docs_batch.py", "check", tree / "absent-log", tree / "absent-receipt")
    assert_source_failure(result, "check")


def load(skill, name):
    spec = importlib.util.spec_from_file_location("profile_" + name, skill / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module




def evidence(skill, model="gpt-6.1-sol"):
    output = skill / "review.txt"
    output.write_text("VERDICT: APPROVE\nexample/repo#7@" + "a" * 40 + "\n", encoding="utf-8")
    envelope = skill / "envelope.json"
    envelope.write_text(json.dumps({
        "schema": "lane-result/v1", "completion_state": "completed", "exit_status": 0,
        "served_model": model, "requested_model": "claude-opus-5-5", "output_path": str(output),
    }), encoding="utf-8")
    return envelope, skill / "receipt.json"


LOG = "merge-pr: single_family_docs https://github.com/example/repo/pull/7 head=" + "a" * 40
ENTRIES = ("records", "write", "check", "owed")


def entry(skill, kind, *extra):
    if kind == "records":
        return cli(skill, "close_records_rail.py", skill / "absent-stamp", *extra)
    if kind == "write":
        return cli(skill, "single_family_docs_batch.py", "write", skill / "absent-log",
                   skill / "absent-envelope", skill / "receipt.json", *extra)
    if kind == "check":
        return cli(skill, "single_family_docs_batch.py", "check", skill / "absent-log",
                   skill / "absent-receipt", *extra)
    return cli(skill, "owed_design_passes.py", "--scratch", skill, *extra)


def assert_source_failure(result, kind):
    expected = {
        "records": (2, b"", b"ERROR: invalid close-evidence declaration\n"),
        "write": (1, b"REFUSE: single_family_docs_batch_declaration_invalid\n", b""),
        "check": (1, b"REFUSE: single_family_docs_batch_declaration_invalid\n", b""),
        "owed": (0, b"NEEDS-YOU: design passes not checked: invalid close-evidence declaration\n", b""),
    }
    def normalize(output):
        output = re.sub(rb" \((?:missing|provenance|unreadable|encoding|json|schema)\): [^\n]+", b"", output)
        return output.replace(b"single_family_docs_batch_declaration_invalid: invalid close-evidence declaration",
                              b"single_family_docs_batch_declaration_invalid")
    assert (result.returncode, normalize(result.stdout), normalize(result.stderr)) == expected[kind], (
        "invalid source must stop the real consumer before input I/O", kind, result)


def invalid_documents():
    cases = [
        ("top-list", [], ()), ("top-null", None, ()), ("top-scalar", 4, ()),
        ("model-map-list", [], ("model_families",)),
        ("model-map-empty", {}, ("model_families",)),
        ("model-key-empty", {"": "gpt"}, ("model_families",)),
        ("family-empty", {"model": ""}, ("model_families",)),
        ("reviewing-empty", "", ("reviewing_family",)),
        ("reviewing-unbound", "unregistered", ("reviewing_family",)),
        ("lane-empty", "", ("owed_lane",)), ("lane-token", "-sol", ("owed_lane",)),
        ("pattern-empty", "", ("owed_receipt_pattern",)),
        ("pattern-syntax", "[", ("owed_receipt_pattern",)),
        ("pattern-groups", "(?P<row>.*)", ("owed_receipt_pattern",)),
        ("pattern-extra", "(?P<row>.*)(?P<round>.*)()", ("owed_receipt_pattern",)),
        ("pattern-renamed", "(?P<row>.*)(?P<count>.*)", ("owed_receipt_pattern",)),
        ("transcripts-empty", {}, ("transcript_roles",)),
        ("transcripts-list", [], ("transcript_roles",)),
        ("transcripts-key-empty", {"": "primary_session", "other": "secondary_session"}, ("transcript_roles",)),
        ("transcripts-one", {"one": "primary_session"}, ("transcript_roles",)),
        ("transcripts-three", {"one": "primary_session", "two": "secondary_session", "three": "primary_session"}, ("transcript_roles",)),
        ("transcripts-duplicate-role", {"one": "primary_session", "two": "primary_session"}, ("transcript_roles",)),
        ("transcripts-unknown-role", {"one": "primary_session", "two": "unknown"}, ("transcript_roles",)),
        ("context-table-role", "unknown", ("context_window_roles", "table_role")),
        ("context-other-role", "unknown", ("context_window_roles", "otherwise_role")),
        ("table-harness-empty", "", ("context_window_roles", "table_harness")),
        ("scratch-relative", "tmp", ("scratch_defaults", "preferred")),
        ("scratch-nul", "/tmp/\0", ("scratch_defaults", "preferred")),
        ("scratch-backslash", "/tmp/\\x", ("scratch_defaults", "preferred")),
        ("scratch-tilde", "/tmp/~x", ("scratch_defaults", "preferred")),
        ("scratch-dollar", "/tmp/$x", ("scratch_defaults", "preferred")),
        ("scratch-dot", "/tmp/.", ("scratch_defaults", "preferred")),
        ("scratch-dotdot", "/tmp/..", ("scratch_defaults", "fallback")),
        ("scratch-empty", "", ("scratch_defaults", "fallback")),
        ("exemption-empty", "", ("spawn_exemption_literal",)),
        ("exemption-newline", "seat\nother", ("spawn_exemption_literal",)),
        ("exemption-trailing-newline", "seat\n", ("spawn_exemption_literal",)),
        ("exemption-nul", "seat\0", ("spawn_exemption_literal",)),
    ]
    strings = (("reviewing_family",), ("owed_lane",), ("owed_receipt_pattern",),
               ("context_window_roles", "table_harness"), ("scratch_defaults", "preferred"),
               ("spawn_exemption_literal",), ("model_families", "gpt-6.1-sol"),
               ("transcript_roles", "omp"))
    for path in strings:
        for index, value in enumerate((None, False, 1, [], {}, float("nan"), float("inf"), -float("inf"))):
            cases.append(("-".join(path) + "-type-" + str(index), value, path))
    return [pytest.param(value, path, id=name) for name, value, path in cases]


@pytest.mark.parametrize("value,path", invalid_documents())
def test_whole_family_invalid_values_stop_every_entry(tree, value, path):
    document = json.loads(source(tree).read_bytes())
    if not path:
        document = value
    else:
        node = document
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
    source(tree).write_text(json.dumps(document), encoding="utf-8")
    for kind in ENTRIES:
        assert_source_failure(entry(tree, kind), kind)


@pytest.mark.parametrize("node", ("top", "context_window_roles", "scratch_defaults"))
@pytest.mark.parametrize("operation", ("missing", "extra", "wrong-container"))
def test_closed_object_fields_stop_all_consumers(tree, node, operation):
    document = json.loads(source(tree).read_bytes())
    target = document if node == "top" else document[node]
    if operation == "missing":
        target.pop(next(iter(target)))
    elif operation == "extra":
        target["unexpected"] = "value"
    elif node == "top":
        document = "bad"
    else:
        document[node] = "bad"
    source(tree).write_text(json.dumps(document), encoding="utf-8")
    for kind in ENTRIES:
        assert_source_failure(entry(tree, kind), kind)


@pytest.mark.parametrize("node", ("top", "model_families", "transcript_roles",
                                     "context_window_roles", "scratch_defaults"))
@pytest.mark.parametrize("conflicting", (False, True))
def test_duplicate_keys_are_not_last_value_authority(tree, node, conflicting):
    path = source(tree)
    document = json.loads(path.read_bytes())
    target = document if node == "top" else document[node]
    key = next(iter(target))
    pair = json.dumps(key) + ": " + json.dumps(target[key])
    duplicate = json.dumps(key) + ": " + json.dumps("conflict" if conflicting else target[key])
    raw = json.dumps(document).replace(pair, duplicate + ", " + pair, 1)
    path.write_text(raw, encoding="utf-8")
    for kind in ENTRIES:
        assert_source_failure(entry(tree, kind), kind)


@pytest.mark.parametrize("leaf", ("close-evidence.json", "close_evidence_contract.py"))
@pytest.mark.parametrize("fault", ("missing", "symlink", "directory"))
def test_source_leaf_provenance_is_not_a_selector(tree, leaf, fault):
    path = source(tree, leaf)
    retained = tree / (leaf + ".retained")
    path.rename(retained)
    if fault == "symlink":
        path.symlink_to(retained)
    elif fault == "directory":
        path.mkdir()
    for kind in ENTRIES:
        assert_source_failure(entry(tree, kind), kind)


@pytest.mark.parametrize("fault", ("syntax", "encoding"))
def test_json_and_utf8_errors_keep_entry_protocol(tree, fault):
    path = source(tree)
    raw = b"{" if fault == "syntax" else path.read_bytes().replace(b"n/a (", b"n/a (\xff")
    path.write_bytes(raw)
    for kind in ENTRIES:
        assert_source_failure(entry(tree, kind), kind)


@pytest.mark.parametrize("kind", ENTRIES)
def test_corrupt_source_keeps_parser_precedence(tree, kind):
    source(tree).write_text("[]", encoding="utf-8")
    help_result = entry(tree, kind, "--help")
    assert help_result.returncode == 0 and help_result.stderr == b""
    if kind == "records":
        compact = b"".join(help_result.stdout.split())
        assert b"(defaultunavailable:invalidclose-evidencedeclaration(schema):" in compact
        assert b"/private/tmp/omp-roll-ce" not in help_result.stdout
    bad = entry(tree, kind, "--not-an-option")
    assert bad.returncode == 2 and b"unrecognized arguments:" in bad.stderr
    assert bad.stdout == b""


def test_owed_scratch_error_precedes_source_error(tree):
    source(tree).write_text("[]", encoding="utf-8")
    scratch = tree / "absent"
    result = cli(tree, "owed_design_passes.py", "--scratch", scratch)
    assert (result.returncode, result.stdout, result.stderr) == (
        2, b"", f"owed_design_passes: {scratch} is not a directory\n".encode())


@pytest.mark.parametrize("consumer", ("single_family_docs_batch", "close_records_rail", "owed_design_passes"))
@pytest.mark.parametrize("entrance", ("spec", "runpy", "bare"))
def test_invalid_import_cannot_publish_values_or_produce_evidence(tree, monkeypatch, consumer, entrance):
    source(tree).write_text("[]", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tree))
    monkeypatch.delitem(sys.modules, consumer, raising=False)
    with pytest.raises(OSError, match="^invalid close-evidence declaration \\(schema\\): "):
        if entrance == "runpy":
            module = runpy.run_path(str(tree / (consumer + ".py")))
            module["main"]([])
        elif entrance == "bare":
            module = __import__(consumer)
            module.main([])
        else:
            module = load(tree, consumer)
            module.main([])
    assert not (tree / "receipt.json").exists()


@pytest.mark.parametrize("consumer", ("single_family_docs_batch", "close_records_rail", "owed_design_passes"))
@pytest.mark.parametrize("leaf", ("close-evidence.json", "close_evidence_contract.py"))
def test_unreadable_source_is_narrow_but_implementation_errors_propagate(tree, monkeypatch, consumer, leaf):
    original_read, original_open = Path.read_bytes, os.open
    def denied(path, *args, **kwargs):
        if path == source(tree, leaf):
            raise PermissionError("synthetic source denial")
        return original_open(path, *args, **kwargs)
    def denied_helper(path):
        if path == source(tree, leaf):
            raise PermissionError("synthetic source denial")
        return original_read(path)
    monkeypatch.setattr(os, "open", denied)
    monkeypatch.setattr(Path, "read_bytes", denied_helper)
    with pytest.raises(OSError, match="^invalid close-evidence declaration") as caught:
        module = load(tree, consumer)
        module.main([])
    assert caught.value.reason == "unreadable"


@pytest.mark.parametrize("consumer", ("single_family_docs_batch", "close_records_rail", "owed_design_passes"))
@pytest.mark.parametrize("fault", ("syntax", "implementation-oserror"))
def test_helper_implementation_defects_are_not_declaration_data(tree, consumer, fault):
    helper = tree / "close_evidence_contract.py"
    helper.write_text("bad syntax !\n" if fault == "syntax" else "raise OSError('implementation defect')\n")
    error = SyntaxError if fault == "syntax" else OSError
    with pytest.raises(error) as caught:
        load(tree, consumer)
    assert str(caught.value) != "invalid close-evidence declaration"


def test_post_anchor_helper_parent_substitution_refuses(tree, monkeypatch):
    original = Path.lstat
    seen = 0
    def substituted(path, *args, **kwargs):
        nonlocal seen
        if path == tree:
            seen += 1
            if seen == 1:
                retained = tree.with_name("retained-skill")
                tree.rename(retained)
                tree.symlink_to(retained, target_is_directory=True)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "lstat", substituted)
    with pytest.raises(OSError, match="^invalid close-evidence declaration"):
        batch = load(tree, "single_family_docs_batch")
        batch.write_receipt(LOG, *evidence(tree))


@pytest.mark.parametrize("model,accepted", [
    ("claude-sonnet-5-5", False), ("anthropic/claude-sonnet-5-5", False),
    ("claude-opus-5-5", False), ("anthropic/claude-opus-5-5", False),
    ("gpt-5.6-sol", True), ("openai-codex/gpt-5.6-sol", True),
    ("gpt-6-sol", True), ("openai-codex/gpt-6-sol", True),
    ("gpt-6.1-sol", True), ("openai-codex/gpt-6.1-sol", True),
    ("gpt-6.1-sol-extra", False), ("openai/gpt-6.1-sol", False), ("codex", False),
])
def test_exact_served_identity_controls_writer_and_checker(tree, model, accepted):
    batch = load(tree, "single_family_docs_batch")
    envelope, receipt = evidence(tree, model)
    if accepted:
        batch.write_receipt(LOG, envelope, receipt)
        assert batch.check_close(LOG, [receipt.read_text()]).passed
    else:
        family_refusal = model in (
            "claude-sonnet-5-5", "anthropic/claude-sonnet-5-5",
            "claude-opus-5-5", "anthropic/claude-opus-5-5",
        )
        reason = ("single_family_docs_batch_reviewing_family_not_gpt" if family_refusal
                  else f"single_family_docs_batch_model_unknown: {model!r}")
        with pytest.raises(batch.Refusal, match="^" + re.escape(reason) + "$"):
            batch.write_receipt(LOG, envelope, receipt)
        document = {
            "schema": batch.SCHEMA, "verdict": "APPROVE",
            "envelope_path": str(envelope), "envelope_sha256": hashlib.sha256(envelope.read_bytes()).hexdigest(),
            "output_path": str(tree / "review.txt"),
            "output_sha256": hashlib.sha256((tree / "review.txt").read_bytes()).hexdigest(),
            "entries": [{"repo": "example/repo", "pr": 7, "head": "a" * 40}],
        }
        assert batch.check_close(LOG, [json.dumps(document)]).reasons == (reason,)


def test_public_model_dict_is_live_and_import_snapshot_survives_source_loss(tree):
    batch = load(tree, "single_family_docs_batch")
    assert type(batch.MODEL_FAMILIES) is dict
    batch.MODEL_FAMILIES["fixture-model"] = "gpt"
    source(tree).rename(tree / "retained-declaration.json")
    envelope, receipt = evidence(tree, "fixture-model")
    batch.write_receipt(LOG, envelope, receipt)
    assert batch.check_close(LOG, [receipt.read_text()]).passed


@pytest.mark.parametrize("alias", ("skill", "checkout"))
def test_whole_entrance_alias_and_ambient_decoys_do_not_select_authority(tree, tmp_path, monkeypatch, alias):
    decoy = SimpleNamespace(_load=lambda: (_ for _ in ()).throw(AssertionError("ambient selected")))
    for name in ("close_evidence_contract", "_batch_close_evidence", "_owed_close_evidence", "_records_close_evidence"):
        monkeypatch.setitem(sys.modules, name, decoy)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "close-evidence.json").write_text("[]")
    link = tmp_path / "alias"
    target = tree if alias == "skill" else tree.parents[1]
    link.symlink_to(target, target_is_directory=True)
    skill = link if alias == "skill" else link / "skills/session-handoff"
    batch = load(skill, "single_family_docs_batch")
    envelope, receipt = evidence(tree)
    batch.write_receipt(LOG, envelope, receipt)
    assert batch.check_close(LOG, [receipt.read_text()]).passed


@pytest.mark.parametrize("harness,which", (("omp", 0), ("claude", 1), ("unknown", None)))
def test_transcript_roles_resolve_at_call_time_and_close_primary(tree, monkeypatch, harness, which):
    records = load(tree, "close_records_rail")
    paths = [tree / "secondary.jsonl", tree / "primary.jsonl"]
    for i, path in enumerate(paths):
        path.write_text(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"toolu_{i}", "is_error": True,
             "content": "Permission denied"}]}}) + "\n")
    closed = []
    monkeypatch.setattr(records.spawn_ledger, "resolve_omp_transcript", lambda sid: paths[0])
    monkeypatch.setattr(records.spawn_ledger, "resolve_claude_transcript", lambda **kw: SimpleNamespace(
        path=paths[1], close=lambda: closed.append(True)))
    # Successful initialization survives later corrupt source.
    source(tree).write_text("[]")
    binding = records.LaunchBinding("row", "ROLL", harness, "model", "w", "1", "s", "/synthetic", str(tree))
    ledger = records.ContextLedger(True, 1, False, (), (), None, [])
    selected = records._resolve_transcript_path(tree, ledger, None, binding)
    messages = records.check_permission_denials("", tree, selected, headless=True)
    if which is None:
        assert selected is None and messages
    else:
        assert selected == paths[which] and any(f"toolu_{which}" in message for message in messages)
    assert closed == ([True] if harness == "claude" else [])


@pytest.mark.parametrize("harness,limit", (("claude", 300000), ("omp", 150000)))
def test_context_role_keeps_table_and_all_other_delegated_windows(tree, monkeypatch, harness, limit):
    records = load(tree, "close_records_rail")
    monkeypatch.setattr(records.spawn_ledger, "lookup_claude_table_window", lambda model: 1000000)
    monkeypatch.setattr(records.spawn_ledger, "resolve_context_window", lambda model, harness: 150000)
    assert records._context_limit("fixture-model", harness) == limit


@pytest.mark.parametrize("model", ("openai-codex/gpt-5.6-sol", "fixture-model"))
def test_context_role_refuses_an_unknown_harness_value(tree, monkeypatch, model):
    """An unknown value is refused by the window resolver and never gets a STOP number.

    default_stop_tokens reads any validated non-Claude value as the secondary
    harness, so the refusal must come from resolve_context_window, unpatched.
    """
    records = load(tree, "close_records_rail")
    monkeypatch.setattr(records.spawn_ledger, "lookup_claude_table_window", lambda model: 1000000)
    with pytest.raises(records._WindowUnresolved) as caught:
        records._context_limit(model, "unknown")
    assert caught.value.cause == "the window resolver refused the model"


@pytest.mark.parametrize("present,expected", ((True, "/private/tmp/omp-roll-ce"), (False, "/tmp")))
def test_default_scratch_drives_real_check_not_a_shadow_default(tree, monkeypatch, present, expected):
    records = load(tree, "close_records_rail")
    original = Path.is_dir
    def is_dir(path):
        return present if path == Path("/private/tmp/omp-roll-ce") else original(path)
    monkeypatch.setattr(Path, "is_dir", is_dir)
    selected = records.default_scratch_dir()
    (tree / "spawns.tsv").write_text("synthetic launch\n")
    original_file, original_read = Path.is_file, Path.read_text
    def mapped(path):
        assert path == Path(expected) / "spawns.tsv", "wrong scratch selected"
        return tree / "spawns.tsv"
    monkeypatch.setattr(Path, "is_file", lambda path: original_file(mapped(path)))
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: original_read(mapped(path), **kw))
    assert records.check_spawn_ledger("spawn ledger: total: 1\n", selected) == []


def test_exact_exemption_near_miss_keeps_total_obligation(tree):
    records = load(tree, "close_records_rail")
    assert records.check_spawn_ledger("spawn ledger: n/a (Claude Code seat)\n", tree) == []
    assert records.check_spawn_ledger("spawn ledger: n/a (Claude Code seat) extra\n", tree) == [
        f"FAIL: spawn ledger: spawns.tsv absent in {tree} "
        "(unverifiable — a missing ledger file is not a zero-spawn ledger)"]


@pytest.mark.parametrize("name", ("inseat_build_rail",))
def test_neutral_candidate_rail_ignores_broken_evidence_and_propagates_ledger_error(tree, monkeypatch, name):
    source(tree).write_text("[]")
    rail = load(tree, name)
    stamp = "## Session #1 — 2026-09-29 12:00Z\nfix-forward ledger:\n"
    candidates = [{"branch": "fixture", "commits": [
        {"oid": "c" * 40, "committedDate": "2026-09-29T12:01:00Z", "parents": 1}]}]
    assert not rail.check_inseat_build_rail(stamp, candidates)[0]
    assert rail.check_inseat_build_rail(stamp + "c" * 40 + " · builder · log\n", candidates)[0]
    def ledger_error(*args):
        raise OSError("injected ledger read failure")
    monkeypatch.setattr(rail, "extract_fix_forward_shas", ledger_error)
    with pytest.raises(OSError, match="injected ledger read failure"):
        rail.check_inseat_build_rail(stamp, candidates)


def test_headless_import_refuses_before_any_staged_or_commit_work(tree, monkeypatch):
    import headless_close
    source(tree).write_text("[]")
    monkeypatch.syspath_prepend(str(tree))
    monkeypatch.delitem(sys.modules, "close_records_rail", raising=False)
    def forbidden(*args, **kwargs):
        raise AssertionError("staged/commit work reached before declaration refusal")
    monkeypatch.setattr(headless_close.subprocess, "run", forbidden)
    with pytest.raises(OSError, match="^invalid close-evidence declaration \\(schema\\): "):
        headless_close.commit_close(tree / "absent", tree, None, tree, tree / "message")


@pytest.mark.parametrize("directory,lane,cleared", (
    ("diff-sol-r2", "sol", True), ("diff-R1-sol-r2", "sol", True),
    ("diff-codex-r2", "codex", False), ("diff-R1-codex-r2", "codex", False),
    ("diff-sol-r0", "sol", False), ("diff-sol-r02", "sol", False),
    ("diff--R1-sol-r2", "sol", False),
))
def test_owed_candidate_contract_uses_real_store_and_generic_gate(tmp_path, owed_lane_tmp, directory, lane, cleared):
    from test_owed_design_passes import Rig, DIGEST
    rig = Rig(tmp_path)
    rig.owed_record()
    path = rig.receipt(directory, lane=lane)
    reporter = load(rig.tree / "skills/session-handoff", "owed_design_passes")
    dt = reporter.load_design_tier()
    if lane == "codex":
        relative = path.relative_to(rig.scratch).as_posix()
        candidate = dt.pass_line("R1", f"DESIGN-PASS: {relative}")
        assert dt.check_receipt("R1", rig.scratch, candidate, DIGEST, 2, False, "").lane == "codex"
    lines = reporter.report(rig.scratch)
    assert (lines == []) is cleared, "the narrow owed candidate grammar must not become generic GPT admission"


def test_owed_snapshot_retains_compiled_candidate_pattern_and_lane(tmp_path, owed_lane_tmp, monkeypatch):
    from test_owed_design_passes import Rig
    import re
    rig = Rig(tmp_path)
    rig.owed_record()
    rig.receipt("diff-sol-r2")
    skill = rig.tree / "skills/session-handoff"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(rig.config.parent))
    reporter = load(skill, "owed_design_passes")
    assert isinstance(reporter.SOL_RECEIPT_RE, re.Pattern)
    source(skill).write_text("[]")
    assert reporter.report(rig.scratch) == []


@pytest.mark.parametrize("consumer", ("single_family_docs_batch", "close_records_rail", "owed_design_passes"))
def test_unavailable_helper_loader_is_controlled(tree, monkeypatch, consumer):
    original = importlib.util.spec_from_file_location
    def absent_spec(name, location, *args, **kwargs):
        if Path(location).name == "close_evidence_contract.py":
            return None
        return original(name, location, *args, **kwargs)
    monkeypatch.setattr(importlib.util, "spec_from_file_location", absent_spec)
    with pytest.raises(OSError, match="^invalid close-evidence declaration") as caught:
        module = load(tree, consumer)
        module.main([])
    assert caught.value.reason == "loader"


@pytest.mark.parametrize("consumer", ("single_family_docs_batch", "close_records_rail", "owed_design_passes"))
@pytest.mark.parametrize("leaf", ("close_evidence_contract.py",))
def test_nonregular_source_is_refused_without_reading(tree, monkeypatch, consumer, leaf):
    import stat
    original_stat, original_read = Path.lstat, Path.read_bytes
    def metadata(path, *args, **kwargs):
        return SimpleNamespace(st_mode=stat.S_IFIFO) if path == tree / leaf else original_stat(path, *args, **kwargs)
    def guarded_read(path):
        if path == tree / leaf:
            raise AssertionError("nonregular source was opened")
        return original_read(path)
    monkeypatch.setattr(Path, "lstat", metadata)
    monkeypatch.setattr(Path, "read_bytes", guarded_read)
    with pytest.raises(OSError, match="^invalid close-evidence declaration"):
        module = load(tree, consumer)
        module.main([])


def test_independent_concurrent_consumers_publish_complete_snapshots(tree):
    from concurrent.futures import ThreadPoolExecutor
    envelope, receipt = evidence(tree)
    def write(index):
        batch = load(tree, "single_family_docs_batch")
        destination = receipt.with_name(f"receipt-{index}.json")
        batch.write_receipt(LOG, envelope, destination)
        return batch.check_close(LOG, [destination.read_text()]).passed
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(write, (1, 2))) == [True, True]


@pytest.mark.parametrize("node,key", [
    *(("top", key) for key in ("model_families", "reviewing_family", "owed_lane",
      "owed_receipt_pattern", "transcript_roles", "context_window_roles",
      "scratch_defaults", "spawn_exemption_literal")),
    *(("context_window_roles", key) for key in ("table_harness", "table_role", "otherwise_role")),
    *(("scratch_defaults", key) for key in ("preferred", "fallback")),
])
def test_each_required_field_stops_even_an_unrelated_consumer(tree, node, key):
    path = source(tree)
    document = json.loads(path.read_bytes())
    (document if node == "top" else document[node]).pop(key)
    path.write_text(json.dumps(document), encoding="utf-8")
    for kind in ENTRIES:
        assert_source_failure(entry(tree, kind), kind)
