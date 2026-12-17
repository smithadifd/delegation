"""Socket grammar and immutable-byte admission, with no host configuration."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import venv

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lane_engine  # noqa: E402
from test_lane_engine_identity import scratch_guard

CLI = Path(lane_engine.__file__)
DECLARATION_INVALID = "lane_engine_declaration_invalid"
UNVERIFIED = "lane_engine_adapter_unverified"
CONTRACT_INVALID = "lane_engine_contract_invalid"


def git(repo, *args):
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, timeout=10,
    ).stdout.strip()


def manifest():
    return {"version": 1, "entries": {key: {} for key in "ACGUPQMRX"},
            "dependencies": ["engine.py"]}


@pytest.fixture
def socket(tmp_path, monkeypatch):
    # Each test owns both configuration roots and all Git state it reads.
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Socket Test")
    git(repo, "config", "user.email", "socket@example.invalid")
    adapter = repo / "adapter.json"
    adapter.write_text(json.dumps(manifest()), encoding="utf-8")
    (repo / "engine.py").write_text("# pinned dependency\n", encoding="utf-8")
    git(repo, "add", "adapter.json", "engine.py")
    git(repo, "commit", "-qm", "Pin adapter")
    revision = git(repo, "rev-parse", "HEAD")
    declaration = tmp_path / "xdg" / "claude-toolkit" / "second-family-engine.json"
    declaration.parent.mkdir(parents=True)
    return repo, adapter, revision, declaration


def declare(socket, **changes):
    _, adapter, revision, path = socket
    document = {"schema": "second-family-engine/v1", "adapter": str(adapter),
                "revision": revision, "sha256": hashlib.sha256(adapter.read_bytes()).hexdigest()}
    document.update(changes)
    path.write_text(json.dumps(document), encoding="utf-8")
    return document


def cli():
    return subprocess.run([sys.executable, str(CLI), "check"],
                          capture_output=True, text=True, timeout=10)


def refused(token):
    with pytest.raises(lane_engine.Refusal) as caught:
        lane_engine.require_second_family()
    assert caught.value.token == token, str(caught.value)
    return caught.value


def commit_manifest(socket, document):
    repo, adapter, _, declaration = socket
    adapter.write_text(json.dumps(document), encoding="utf-8")
    git(repo, "add", "adapter.json")
    git(repo, "commit", "-qm", "Change contract")
    updated = repo, adapter, git(repo, "rev-parse", "HEAD"), declaration
    declare(updated)
    return updated


def test_unplugged(socket):
    refused("lane_engine_unconfigured")
    result = cli()
    assert result.returncode == 2, result
    assert "lane_engine_unconfigured" in result.stderr
    assert len(result.stderr.splitlines()) == 1
    assert result.stdout == ""


def test_claude_only_never_reads_declaration(socket):
    # An unreadable declaration must not matter, even for a privileged test runner.
    socket[3].mkdir()
    with patch.object(Path, "open", side_effect=AssertionError("Claude read declaration")), \
         patch.object(lane_engine, "read_declaration",
                      side_effect=AssertionError("Claude read declaration")):
        assert lane_engine.allow_claude_only() is None


DECLARATION_CASES = [
    "extra-key", "missing-key", "duplicate-key", "null", "empty", "relative",
    "directory", "symlink", "revision-short", "revision-uppercase", "hash-short",
    "hash-long", "hash-uppercase", "schema-v2", "array", "malformed", "wrong-type",
]


@pytest.mark.parametrize("case", DECLARATION_CASES)
def test_declaration_near_miss(socket, case):
    _, adapter, _, path = socket
    document = declare(socket)
    if case == "extra-key":
        document["extra"] = "no"
    elif case == "missing-key":
        del document["sha256"]
    elif case == "duplicate-key":
        path.write_text(json.dumps(document)[:-1] + ', "schema": "second-family-engine/v1"}')
    elif case == "null":
        document["adapter"] = None
    elif case == "empty":
        document["adapter"] = ""
    elif case == "relative":
        document["adapter"] = "adapter.json"
    elif case == "directory":
        document["adapter"] = str(adapter.parent)
    elif case == "symlink":
        link = adapter.with_name("linked.json")
        link.symlink_to(adapter)
        document["adapter"] = str(link)
    elif case == "revision-short":
        document["revision"] = "a" * 39
    elif case == "revision-uppercase":
        document["revision"] = "A" * 40
    elif case == "hash-short":
        document["sha256"] = "a" * 63
    elif case == "hash-long":
        document["sha256"] = "a" * 65
    elif case == "hash-uppercase":
        document["sha256"] = "A" * 64
    elif case == "schema-v2":
        document["schema"] = "second-family-engine/v2"
    elif case == "array":
        document = []
    elif case == "malformed":
        path.write_text("{not JSON", encoding="utf-8")
    elif case == "wrong-type":
        document["revision"] = 42
    if case not in {"duplicate-key", "malformed"}:
        path.write_text(json.dumps(document), encoding="utf-8")
    refused(DECLARATION_INVALID)


def test_good_adapter(socket):
    _, adapter, revision, _ = socket
    declare(socket)
    selected = lane_engine.require_second_family()
    assert selected.adapter == adapter
    assert selected.revision == revision
    assert selected.entries == manifest()["entries"]
    assert selected.dependencies == (adapter.parent / "engine.py",)


def test_good_install(socket):
    document = manifest()
    document["entries"]["G"] = scratch_guard(Path.home())
    _, adapter, revision, _ = commit_manifest(socket, document)
    result = cli()
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"lane_engine=ok adapter={adapter} revision={revision}\n"
    assert result.stderr == ""


@pytest.mark.parametrize("case", ["missing", "unreadable", "syntax", "import"])
def test_guard_verifier_load_refused(socket, tmp_path, monkeypatch, case):
    document = manifest()
    document["entries"]["G"] = scratch_guard(Path.home())
    commit_manifest(socket, document)

    source = Path(lane_engine.__file__).resolve().parents[1]
    toolkit = tmp_path / "toolkit"
    for relative in ("scripts/lane_engine.py", "skills/_lib/overrides.py"):
        destination = toolkit / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((source / relative).read_bytes())
    monkeypatch.setattr(sys.modules[__name__], "CLI", toolkit / "scripts/lane_engine.py")
    checker = toolkit / "skills/orchestrate/managed_hook_prereq.py"
    checker.parent.mkdir(parents=True)
    if case == "unreadable":
        checker.mkdir()
    elif case == "syntax":
        checker.write_text("def (\n", encoding="utf-8")
    elif case == "import":
        checker.write_text('raise ImportError("checker dependency unavailable")\n',
                           encoding="utf-8")

    result = cli()
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith(
        "lane_engine: lane_engine_guard_unverified: cannot load guard verifier: "
    )
    assert result.stderr.count("\n") == 1


@pytest.mark.parametrize("field,change,reason", [
    ("module", "move", "omp_adapter_file_absent"),
    ("policy_engine", "move", "absent"),
    ("module", "edit", "omp_adapter_drift"),
    ("policy_engine", "edit", "drift"),
    ("module", "digest", "omp_adapter_drift"),
    ("policy_engine", "digest", "drift"),
    ("module", "path", "omp_adapter_file_absent"),
    ("policy_engine", "path", "omp_engine_mismatch"),
    ("policy_engine", "mode", "not_executable"),
    ("module", "symlink", "omp_adapter_file_symlink"),
    ("module", "directory", "omp_adapter_file_not_regular"),
    ("module", "extra-hook", "omp_guard_invalid"),
    ("module", "extra-key", "omp_guard_invalid"),
    ("module", "missing-hook", "omp_guard_invalid"),
    ("module", "proof", "omp_guard_invalid"),
    ("module", "flag", "omp_guard_invalid"),
])
def test_guard_install(socket, field, change, reason):
    document = manifest()
    guard = document["entries"]["G"] = scratch_guard(Path.home())
    hook = guard["hooks"]["destructive-command-guard"]
    path = Path(hook[field]).expanduser()
    if change in {"move", "symlink", "directory"}:
        moved = path.rename(path.with_suffix(".other"))
        if change == "symlink":
            path.symlink_to(moved)
        elif change == "directory":
            path.mkdir()
    elif change == "edit":
        path.write_bytes(b"changed")
    elif change == "mode":
        path.chmod(0o644)
    elif change == "digest":
        hook[field + "_sha256"] = "0" * 64
    elif change == "path":
        hook[field] += ".other"
        if field == "policy_engine":
            path.rename(Path(hook[field]).expanduser())
    elif change == "extra-hook":
        guard["hooks"]["extra"] = hook
    elif change == "extra-key":
        hook["extra"] = True
    elif change == "missing-hook":
        guard["hooks"].clear()
    elif change == "proof":
        hook["load_proof"]["kind"] = "argv"
    elif change == "flag":
        hook["load_proof"]["flag"] = "--other"
    commit_manifest(socket, document)
    result = cli()
    assert result.returncode == 2, result.stdout
    assert result.stderr == f"lane_engine: lane_engine_guard_unverified: managed_hook_{reason}\n"
    assert not result.stdout


@pytest.mark.parametrize("case", [
    "edited-old-digest", "edited-new-digest", "noncommit", "unknown-revision",
    "path-absent", "outside-git", "dependency-edited", "dependency-missing", "adapter-missing",
])
def test_unverified(socket, tmp_path, case):
    repo, adapter, revision, path = socket
    declare(socket)
    if case.startswith("edited-"):
        adapter.write_bytes(adapter.read_bytes() + b"\n")
        if case == "edited-new-digest":
            declare(socket)
    elif case == "noncommit":
        declare(socket, revision=git(repo, "rev-parse", f"{revision}:adapter.json"))
    elif case == "unknown-revision":
        declare(socket, revision="0" * 40)
    elif case == "path-absent":
        other = repo / "uncommitted.json"
        other.write_bytes(adapter.read_bytes())
        declare(socket, adapter=str(other))
    elif case == "outside-git":
        other = tmp_path / "outside.json"
        other.write_bytes(adapter.read_bytes())
        declare(socket, adapter=str(other))
    elif case == "dependency-edited":
        (repo / "engine.py").write_text("# changed after pin\n")
    elif case == "dependency-missing":
        (repo / "engine.py").unlink()
    elif case == "adapter-missing":
        adapter.unlink()
    refused(UNVERIFIED)


def test_stale_readiness_marker_does_not_admit_adapter(socket):
    repo, adapter, _, _ = socket
    (repo / ".lane-engine-ready").write_text("ready\n")
    adapter.write_bytes(adapter.read_bytes() + b"\n")
    declare(socket)  # Digest matches the edited bytes, but the pinned blob does not.
    refused(UNVERIFIED)


CONTRACT_CASES = [
    "version-bool", "version-string", "version-float", "version-two", "missing-X",
    "extra-entry", "list-entry", "escape", "absolute", "duplicate", "extra-key",
    "missing-key", "not-object", "dependencies-object", "dependency-number",
    "dependency-empty", "dependency-symlink", "normalised-duplicate",
]


@pytest.mark.parametrize("case", CONTRACT_CASES)
def test_contract_near_miss(socket, tmp_path, case):
    repo, _, _, _ = socket
    document = manifest()
    if case.startswith("version-"):
        document["version"] = {"version-bool": True, "version-string": "1",
                               "version-float": 1.0, "version-two": 2}[case]
    elif case == "missing-X":
        del document["entries"]["X"]
    elif case == "extra-entry":
        document["entries"]["Z"] = {}
    elif case == "list-entry":
        document["entries"]["A"] = []
    elif case == "escape":
        document["dependencies"] = ["../escape.py"]
    elif case == "absolute":
        document["dependencies"] = [str(tmp_path / "outside.py")]
    elif case == "duplicate":
        document["dependencies"] = ["engine.py", "engine.py"]
    elif case == "extra-key":
        document["extra"] = {}
    elif case == "missing-key":
        del document["dependencies"]
    elif case == "not-object":
        document = []
    elif case == "dependencies-object":
        document["dependencies"] = {}
    elif case == "dependency-number":
        document["dependencies"] = [42]
    elif case == "dependency-empty":
        document["dependencies"] = [""]
    elif case == "dependency-symlink":
        (repo / "linked").symlink_to(repo, target_is_directory=True)
        document["dependencies"] = ["linked/engine.py"]
    elif case == "normalised-duplicate":
        document["dependencies"] = ["engine.py", "./engine.py"]
    commit_manifest(socket, document)
    refused(CONTRACT_INVALID)


def test_empty_dependencies(socket):
    document = manifest()
    document["dependencies"] = []
    commit_manifest(socket, document)
    assert lane_engine.require_second_family().dependencies == ()


def test_dependency_parent_inside_worktree(socket):
    repo, adapter, _, declaration = socket
    nested = repo / "nested"
    nested.mkdir()
    new_adapter = nested / "adapter.json"
    document = manifest()
    document["dependencies"] = ["../engine.py"]
    new_adapter.write_text(json.dumps(document))
    git(repo, "add", "nested/adapter.json")
    git(repo, "commit", "-qm", "Nested manifest")
    declare((repo, new_adapter, git(repo, "rev-parse", "HEAD"), declaration))
    assert lane_engine.require_second_family().dependencies == (repo / "engine.py",)


def test_broken_not_unplugged(socket):
    declare(socket, schema="broken")
    refusal = refused(DECLARATION_INVALID)
    assert refusal.token != "lane_engine_unconfigured"
    result = cli()
    assert result.returncode == 2
    assert DECLARATION_INVALID in result.stderr
    assert "lane_engine_unconfigured" not in result.stderr


def test_unreadable_declaration(socket):
    socket[3].mkdir()
    refused(DECLARATION_INVALID)


def test_dangling_declaration_is_broken(socket):
    socket[3].symlink_to(socket[3].with_name("absent.json"))
    refused(DECLARATION_INVALID)


def test_dangling_current_declaration_rejects_valid_previous(socket, monkeypatch):
    declare(socket)
    previous = socket[3].parent
    current = previous.with_name("harness-core")
    current.mkdir()
    (current / socket[3].name).symlink_to(current / "absent.json")
    # Exercise both public folders even with the older, single-folder reader.
    monkeypatch.setattr(lane_engine._overrides, "toolkit_config_dir", lambda: current)
    monkeypatch.setattr(lane_engine._overrides, "previous_toolkit_config_dir",
                        lambda: previous, raising=False)
    refused(DECLARATION_INVALID)


def test_dangling_previous_declaration_rejects_valid_current(socket, monkeypatch):
    previous = socket[3].parent
    current = previous.with_name("harness-core")
    current.mkdir()
    declare((*socket[:3], current / socket[3].name))
    socket[3].symlink_to(previous / "absent.json")
    # Exercise both public folders even with the older, single-folder reader.
    monkeypatch.setattr(lane_engine._overrides, "toolkit_config_dir", lambda: current)
    monkeypatch.setattr(lane_engine._overrides, "previous_toolkit_config_dir",
                        lambda: previous, raising=False)
    refused(DECLARATION_INVALID)


def test_rechecks_after_dependency_update(socket):
    declare(socket)
    assert lane_engine.require_second_family().revision == socket[2]
    (socket[0] / "engine.py").write_text("# concurrent update\n")
    refused(UNVERIFIED)


def test_git_environment_cannot_redirect_repository(socket, tmp_path, monkeypatch):
    declare(socket)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "absent.git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    assert lane_engine.require_second_family().revision == socket[2]


def test_wrong_digest_with_matching_pinned_blob(socket):
    # Unlike edited-byte cases, blob verification succeeds before the digest check.
    declare(socket, sha256="0" * 64)
    refusal = refused(UNVERIFIED)
    assert refusal.detail == "adapter sha256 does not match declaration"


@pytest.mark.parametrize("kind", ["tree", "tag"])
def test_revision_must_be_commit_not_tree_or_tag(socket, kind):
    repo, _, revision, _ = socket
    if kind == "tree":
        revision = git(repo, "rev-parse", f"{revision}^{{tree}}")
    else:
        git(repo, "tag", "-a", "pinned", "-m", "Annotated pin", revision)
        revision = git(repo, "rev-parse", "refs/tags/pinned")
    # Both objects support revision:path lookup; only the commit-type guard refuses.
    assert git(repo, "cat-file", "-t", revision) == kind
    declare(socket, revision=revision)
    refusal = refused(UNVERIFIED)
    assert refusal.detail == "revision does not name a commit object"


def test_replaced_blob_cannot_admit_edited_adapter(socket):
    repo, adapter, revision, _ = socket
    original = git(repo, "rev-parse", f"{revision}:adapter.json")
    adapter.write_bytes(adapter.read_bytes() + b"\n")
    replacement = git(repo, "hash-object", "-w", str(adapter))
    git(repo, "replace", original, replacement)
    declare(socket)  # The digest matches the replacement, not the immutable blob.
    refusal = refused(UNVERIFIED)
    assert "working-tree bytes differ from pinned blob" in refusal.detail


def test_partial_clone_does_not_fetch_missing_adapter_blob(socket, tmp_path):
    repo, _, revision, declaration = socket
    git(repo, "config", "uploadpack.allowFilter", "true")
    clone = (tmp_path / "partial").resolve()
    git(tmp_path, "clone", "--filter=blob:none", "--no-checkout",
        repo.as_uri(), str(clone))
    blob = git(repo, "rev-parse", f"{revision}:adapter.json")
    # Populate working files without checkout, which would fetch the missing blobs.
    for name in ("adapter.json", "engine.py"):
        (clone / name).write_bytes((repo / name).read_bytes())

    def blob_present():
        result = subprocess.run(
            ["git", "--no-lazy-fetch", "-C", str(clone), "cat-file", "-e", blob],
            capture_output=True, timeout=10,
        )
        return result.returncode == 0

    assert not blob_present(), "partial clone must start without the pinned blob"
    declare((clone, clone / "adapter.json", revision, declaration))
    refused(UNVERIFIED)
    assert not blob_present(), "adapter verification fetched the missing pinned blob"


@pytest.fixture
def runtime_probes(monkeypatch):
    outputs = {
        ("python3", "--version"): "Python 3.10.0\n",
        ("omp", "--version"): "omp/19.4.5\n",
        ("codex", "--version"): "codex-cli 0.153.0\n",
        ("python3", "-I", "-B", "-c", "import pytest; print('importable')"): "importable\n",
        ("python3", "-I", "-B", "-c", "import yaml; print('importable')"): "importable\n",
    }
    calls = []

    def probe(argv, **kwargs):
        timeout = kwargs.get("timeout")
        assert timeout is not None and 0 < timeout <= 5, (
            "runtime probes require a timeout in (0, 5] seconds"
        )
        calls.append(tuple(argv))
        answer = outputs[tuple(argv)]  # Any launch, install or network call fails.
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, subprocess.CompletedProcess):
            if kwargs.get("check") and answer.returncode:
                raise subprocess.CalledProcessError(answer.returncode, argv, output=answer.stdout)
            return answer
        return subprocess.CompletedProcess(argv, 0, answer, "")

    monkeypatch.setattr(lane_engine.subprocess, "run", probe)
    monkeypatch.setattr(lane_engine, "read_declaration",
                        lambda: pytest.fail("runtime check must not read adapter configuration"))
    monkeypatch.setattr(sys, "argv", [str(CLI), "runtime-check"])
    return outputs, calls


def test_runtime_all_satisfied(runtime_probes, capsys):
    outputs, calls = runtime_probes
    assert lane_engine.main() == 0, "satisfied runtime pins must exit 0"
    result = capsys.readouterr()
    assert result.out == (
        'PASS python observed="Python 3.10.0\\n" required=">=3.10.0"\n'
        'PASS omp observed="omp/19.4.5\\n" required=">=19.4.5"\n'
        'PASS codex observed="codex-cli 0.153.0\\n" required=">=0.153.0"\n'
        'PASS pytest observed="importable\\n" required="importable"\n'
        'PASS pyyaml observed="importable\\n" required="importable"\n'
    ), "report must name each pin, observation and requirement exactly once"
    assert result.err == ""
    assert calls == list(outputs), "only fixed version and bytecode-free import probes may run"


@pytest.mark.parametrize("name,below,at,above,prefix", [
    ("python", "3.9.9999", "3.10.0", "3.10.1", "Python "),
    ("omp", "19.4.4", "19.4.5", "19.4.6", "omp/"),
    ("codex", "0.152.9999", "0.153.0", "0.153.1", "codex-cli "),
])
@pytest.mark.parametrize("boundary", ["below", "at", "above"])
def test_runtime_boundary(runtime_probes, capsys, name, below, at, above, prefix, boundary):
    outputs, _ = runtime_probes
    version = {"below": below, "at": at, "above": above}[boundary]
    outputs[("python3" if name == "python" else name, "--version")] = prefix + version + "\n"
    expected_status = "GAP" if boundary == "below" else "PASS"
    assert lane_engine.main() == int(boundary == "below"), (
        f"{name} {boundary} floor must be {expected_status}"
    )
    report = capsys.readouterr().out
    assert f'{expected_status} {name} observed={json.dumps(prefix + version + chr(10))} ' in report


@pytest.mark.parametrize("name,prefix,version", [
    ("python", "Python ", "3.10.0"),
    ("omp", "omp/", "19.4.5"),
    ("codex", "codex-cli ", "0.153.0"),
])
@pytest.mark.parametrize("near_miss", [
    "case", "extra-space", "bullet", "fence", "missing-part", "suffix",
    "extra-line", "empty", "unicode-digit", "oversized-part",
])
def test_runtime_version_grammar(runtime_probes, capsys, name, prefix, version, near_miss):
    valid = prefix + version
    malformed = {
        "case": valid.upper(), "extra-space": valid + " ", "bullet": "- " + valid,
        "fence": "```\n" + valid + "\n```", "missing-part": prefix + version.rsplit(".", 1)[0],
        "suffix": valid + "-rc.1", "extra-line": valid + "\nPASS omp",
        "empty": "", "unicode-digit": valid.replace("0", "０").replace("5", "５"),
        "oversized-part": prefix + "10000.0.0",
    }[near_miss]
    outputs, _ = runtime_probes
    outputs[("python3" if name == "python" else name, "--version")] = malformed
    assert lane_engine.main() == 1, f"unparsable {name} version must be GAP"
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 5, "probe output must not inject report lines"
    assert any(line.startswith(f"GAP {name} observed={json.dumps(malformed)} ") for line in lines)


@pytest.mark.parametrize("observed", ["19.4.5", "omp/19.4.5", "omp 19.4.5\n"])
def test_runtime_omp_version_forms(observed):
    assert lane_engine.check_runtime_version("omp", observed).passed, "documented OMP version form must pass"


@pytest.mark.parametrize("tool,name", [("python3", "python"), ("omp", "omp"), ("codex", "codex")])
def test_runtime_missing_tool(runtime_probes, capsys, tool, name):
    outputs, _ = runtime_probes
    outputs[(tool, "--version")] = FileNotFoundError(tool)
    assert lane_engine.main() == 1, f"missing {name} must be GAP"
    assert f'GAP {name} observed="missing" required=' in capsys.readouterr().out


@pytest.mark.parametrize("module,name", [("pytest", "pytest"), ("yaml", "pyyaml")])
def test_runtime_missing_module(runtime_probes, capsys, module, name):
    outputs, _ = runtime_probes
    argv = ("python3", "-I", "-B", "-c", f"import {module}; print('importable')")
    outputs[argv] = subprocess.CalledProcessError(1, argv, stderr=f"No module named {module}")
    assert lane_engine.main() == 1, f"missing {name} module must be GAP"
    assert f'GAP {name} observed="probe-failed" required="importable"' in capsys.readouterr().out


@pytest.mark.parametrize("tool,name,valid", [
    ("python3", "python", "Python 3.10.0\n"),
    ("omp", "omp", "omp/19.4.5\n"),
    ("codex", "codex", "codex-cli 0.153.0\n"),
])
def test_runtime_failed_version_probe(runtime_probes, capsys, tool, name, valid):
    outputs, _ = runtime_probes
    outputs[(tool, "--version")] = subprocess.CompletedProcess([tool, "--version"], 1, valid, "error")
    assert lane_engine.main() == 1, f"failed {name} probe must be GAP even with valid stdout"
    assert f'GAP {name} observed="probe-failed" ' in capsys.readouterr().out


@pytest.mark.parametrize("error", [
    PermissionError("not executable"),
    UnicodeError("unreadable output"),
])
def test_runtime_unreadable_probe(runtime_probes, capsys, error):
    runtime_probes[0][("omp", "--version")] = error
    assert lane_engine.main() == 1, "unreadable runtime probe must be GAP"
    assert 'GAP omp observed="probe-failed" ' in capsys.readouterr().out


def test_runtime_probe_timeout(runtime_probes, capsys):
    runtime_probes[0][("omp", "--version")] = subprocess.TimeoutExpired(["omp", "--version"], 5)
    assert lane_engine.main() == 1, "timed-out runtime probe must be GAP"
    assert 'GAP omp observed="probe-failed" ' in capsys.readouterr().out


def test_runtime_rechecks_live_versions(runtime_probes, capsys):
    outputs, calls = runtime_probes
    assert lane_engine.main() == 0
    capsys.readouterr()
    outputs[("omp", "--version")] = "omp/19.4.4\n"
    assert lane_engine.main() == 1, "a stale passing observation must not admit a changed runtime"
    assert 'GAP omp observed="omp/19.4.4\\n" ' in capsys.readouterr().out
    assert calls.count(("omp", "--version")) == 2, "each invocation must read the current tool"


@pytest.mark.parametrize("module,name", [("pytest", "pytest"), ("yaml", "pyyaml")])
@pytest.mark.parametrize("observed", ["", "importable", "importable \n", "importable\nbanner\n"])
def test_runtime_malformed_module_probe(runtime_probes, capsys, module, name, observed):
    outputs, _ = runtime_probes
    outputs[("python3", "-I", "-B", "-c", f"import {module}; print('importable')")] = observed
    assert lane_engine.main() == 1, f"unconfirmed {name} import must be GAP"
    assert f'GAP {name} observed={json.dumps(observed)} required="importable"' in capsys.readouterr().out


@pytest.mark.parametrize("module,name", [("pytest", "pytest"), ("yaml", "pyyaml")])
@pytest.mark.parametrize("source", ["cwd", "PYTHONPATH"])
def test_runtime_module_probe_isolated(tmp_path, monkeypatch, capsys, module, name, source):
    # A pip-free venv makes missing modules deterministic, independent of the host.
    environment = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False).create(environment)
    interpreter = environment / "bin" / "python"
    shadow = tmp_path / "shadow"
    shadow.mkdir()
    marker = tmp_path / "module-executed"
    (shadow / f"{module}.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8",
    )
    monkeypatch.chdir(shadow if source == "cwd" else tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(shadow) if source == "PYTHONPATH" else "")
    run = subprocess.run
    versions = {
        "python3": "Python 3.10.0\n", "omp": "omp/19.4.5\n", "codex": "codex-cli 0.153.0\n",
    }

    def probe(argv, **kwargs):
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, versions[argv[0]], "")
        return run([str(interpreter), *argv[1:]], **kwargs)

    monkeypatch.setattr(lane_engine.subprocess, "run", probe)
    assert lane_engine.runtime_check() == 1, "absent venv modules must leave a runtime gap"
    assert not marker.exists(), f"{source} {module} shadow module must not execute"
    assert f'GAP {name} observed="probe-failed" required="importable"' in capsys.readouterr().out


@pytest.mark.parametrize("case", ["satisfied", "below", "missing-tool", "missing-module", "malformed"])
def test_runtime_cli_stubbed_tools(tmp_path, case):
    # Exercise the real CLI/exit status with only inert executables on PATH.
    binaries = tmp_path / "bin"
    binaries.mkdir()
    outputs = {
        "python3": "Python 3.10.0\n", "omp": "omp/19.4.5\n", "codex": "codex-cli 0.153.0\n",
    }
    gap = {"below": "omp", "missing-tool": "codex", "missing-module": "pyyaml", "malformed": "omp"}.get(case)
    if case == "below":
        outputs["omp"] = "omp/19.4.4\n"
    elif case == "malformed":
        outputs["omp"] = "not a version\n"
    for name, observed in outputs.items():
        if case == "missing-tool" and name == "codex":
            continue
        executable = binaries / name
        executable.write_text(
            f"#!{sys.executable}\nimport sys\n"
            f"if sys.argv[1:] == ['--version']:\n    sys.stdout.write({observed!r})\n"
            "elif sys.argv[1:4] == ['-I', '-B', '-c']:\n"
            f"    if {case == 'missing-module'!r} and 'import yaml;' in sys.argv[4]:\n"
            "        sys.exit(1)\n"
            "    print('importable')\n"
            "else:\n    sys.exit(99)\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)
    result = subprocess.run(
        [sys.executable, "-B", str(CLI), "runtime-check"],
        env={**os.environ, "PATH": str(binaries), "HOME": str(tmp_path),
             "XDG_CONFIG_HOME": str(tmp_path / "config")},
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == int(gap is not None), f"{case} runtime CLI exit status: {result}"
    assert result.stderr == "", result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == 5, "CLI must report all five pins even after a gap"
    assert [line.split()[1] for line in lines if line.startswith("GAP ")] == ([] if gap is None else [gap])
