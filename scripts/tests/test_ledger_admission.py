"""Admission uses real StoreCheck policy with isolated, synthetic plugin roots.

Only the existing Python injection boundary substitutes the temp/sandbox lists:
pytest's fixture directory must not itself count as temp or a Git checkout.
The CLI has no such override. The plugin fixture implements only the path API;
these tests prove admission, not ledger schema health or receipt publication.
"""
from __future__ import annotations

import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ledger-admission.py"
spec = importlib.util.spec_from_file_location("ledger_admission", SCRIPT)
admission = importlib.util.module_from_spec(spec)
spec.loader.exec_module(admission)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    gate = admission.load_review_gate()
    # load_ledger deliberately binds one plugin per process. Each test restores
    # the prior module table, so another suite's plugin cannot leak in or out.
    for name in tuple(sys.modules):
        if name == "ledger" or name.startswith("ledger."):
            monkeypatch.delitem(sys.modules, name)
    before = set(sys.modules)
    plugin = tmp_path / "plugin"
    (plugin / ".claude-plugin").mkdir(parents=True, mode=0o700)
    (plugin / "ledger" / "verbs").mkdir(parents=True)
    (plugin / "ledger" / "__init__.py").write_text(
        'from pathlib import Path\n__version__ = "0.7.0"\n'
        'def resolve_db_path(value):\n    return Path(value).resolve()\n'
    )
    (plugin / "ledger" / "verbs" / "__init__.py").write_text("")
    (plugin / "ledger" / "verbs" / "doc.py").write_text(
        'from types import SimpleNamespace\n'
        'def document_root(db):\n    return SimpleNamespace(path=str(db) + ".documents")\n'
    )
    manifest = plugin / ".claude-plugin" / "plugin.json"
    manifest.write_text(json.dumps({"name": "ledger-hooks", "version": "0.7.0"}))
    store = tmp_path / "durable"
    store.mkdir(mode=0o700)
    database = store / "ledger.db"
    database.write_bytes(b"synthetic admission fixture; never opened as SQLite\n")
    database.chmod(0o600)
    Path(str(database) + ".documents").mkdir(mode=0o700)
    temp = tmp_path / "temporary"
    temp.mkdir()
    temp_list = tmp_path / "temp-roots.txt"
    temp_list.write_text(str(temp) + "\n")
    sandbox_list = tmp_path / "sandbox-roots.txt"
    sandbox_list.write_text("lane-sandbox\n")
    check = gate.store.StoreCheck(
        str(temp_list), str(sandbox_list),
        environ={"HOME": str(tmp_path), "PYTHONPATH": str(plugin)},
        gettempdir=lambda: str(temp),
    )
    yield gate, check, database, plugin, manifest
    for name in tuple(sys.modules):
        if name not in before and (name == "ledger" or name.startswith("ledger.")):
            sys.modules.pop(name)


def invoke(runtime, database=None):
    _, check, default, _, _ = runtime
    out, err = StringIO(), StringIO()
    code = admission.run(str(default) if database is None else database,
                         check=check, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def refused(result, reason):
    code, out, err = result
    assert code == 1, f"expected refusal {reason}; got {result!r}"
    assert out == "", f"refusal printed success: {result!r}"
    assert err.split(":", 1)[0] == reason, f"expected {reason}; got {err!r}"


@pytest.mark.parametrize("version", ["0.6.1", "0.6.2", "0.6.3", "0.7.0"])
def test_admitted_versions_are_read_only(runtime, version):
    _, _, database, plugin, manifest = runtime
    manifest.write_text(json.dumps({"name": "ledger-hooks", "version": version}))
    (plugin / "ledger" / "__init__.py").write_text(
        f'from pathlib import Path\n__version__ = {version!r}\n'
        'def resolve_db_path(value):\n    return Path(value).resolve()\n'
    )
    roots = (database.parent, plugin)

    def snapshot():
        return {str(p): (p.read_bytes() if p.is_file() else None,
                         p.stat().st_mode, p.stat().st_mtime_ns)
                for root in roots for p in (root, *root.rglob("*"))}

    before = snapshot()
    assert invoke(runtime) == (0, "PASS\n", "")
    assert invoke(runtime) == (0, "PASS\n", "")
    assert snapshot() == before, "admission changed the database, documents or plugin"


@pytest.mark.parametrize("kind,reason", [
    ("git", "receipt_store_in_lane_root"),
    ("temp", "receipt_store_in_temp_root"),
    ("lane", "receipt_store_lane_writable"),
])
@pytest.mark.parametrize("target", ["store", "plugin"])
def test_root_refusals(runtime, tmp_path, kind, reason, target):
    _, check, database, plugin, _ = runtime
    root = database.parent if target == "store" else plugin
    if kind == "git":
        subprocess.run(["git", "init", "-q", str(root)], check=True)
    elif kind == "temp":
        Path(check.temp_roots_file).write_text(str(root) + "\n")
    else:
        (tmp_path / "lane.settings.json").write_text(json.dumps({
            "sandbox": {"filesystem": {"allowWrite": [str(root)]}}
        }))
    refused(invoke(runtime), reason)


@pytest.mark.parametrize("version", ["0.6.0", "0.7.1", "0.7.0 ", "v0.7.0", 7, None])
def test_unsupported_version(runtime, version):
    runtime[4].write_text(json.dumps({"name": "ledger-hooks", "version": version}))
    refused(invoke(runtime), "ledger_version_unsupported")


def test_unreadable_version(runtime):
    runtime[4].write_text("{")
    refused(invoke(runtime), "ledger_plugin_invalid")


def test_manifest_is_live_not_cached(runtime):
    assert invoke(runtime) == (0, "PASS\n", "")
    runtime[4].write_text(json.dumps({"name": "ledger-hooks", "version": "9.9.9"}))
    refused(invoke(runtime), "ledger_version_unsupported")


def test_store_policy_is_live_not_cached(runtime, tmp_path):
    assert invoke(runtime) == (0, "PASS\n", "")
    (tmp_path / "lane.settings.json").write_text(json.dumps({
        "sandbox": {"filesystem": {"allowWrite": [str(runtime[2].parent)]}}
    }))
    refused(invoke(runtime), "receipt_store_lane_writable")


@pytest.mark.parametrize("value", [None, "", "relative/ledger.db", "~/ledger.db", " /ledger.db"])
def test_nonabsolute_database(runtime, value):
    # None is deliberately passed straight through rather than invoke's default.
    out, err = StringIO(), StringIO()
    code = admission.run(value, check=runtime[1], out=out, err=err)
    refused((code, out.getvalue(), err.getvalue()), "ledger_db_relative")


def test_missing_database(runtime):
    refused(invoke(runtime, str(runtime[2].parent / "missing.db")),
            "receipt_store_database_missing")


def test_unclassifiable_root_refuses(runtime):
    Path(runtime[1].temp_roots_file).write_text("relative\n")
    refused(invoke(runtime), "receipt_temp_roots_unreadable")


def test_cli_refuses_relative_database(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("LEDGER_DB", "PYTHONPATH")}
    env["LEDGER_DB"] = "relative.db"
    result = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env,
                            capture_output=True, text=True)
    refused((result.returncode, result.stdout, result.stderr), "ledger_db_relative")


def test_unclassifiable_manifest_refuses(runtime):
    runtime[4].write_text("[]")
    refused(invoke(runtime), "ledger_plugin_invalid")


def test_package_version_must_match_manifest(runtime):
    (runtime[3] / "ledger" / "__init__.py").write_text('__version__ = "9.9.9"\n')
    refused(invoke(runtime), "ledger_version_unsupported")


def test_cli_rejects_arguments():
    result = subprocess.run([sys.executable, "-I", str(SCRIPT), "--help"],
                            capture_output=True, text=True)
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr.startswith("usage: ledger-admission.py ")


def test_provision_with_real_plugin(runtime, tmp_path):
    # Reuse the writer suite's complete plugin fixture and its actual ledger
    # CLI, rather than treating the tiny path-only fixture as a real database.
    from test_review_records import make_plugin

    plugin = make_plugin(tmp_path / "real-plugin")
    store = tmp_path / "real-store"
    store.mkdir(mode=0o700)
    database = store / "ledger.db"
    Path(str(database) + ".documents").mkdir(mode=0o700)
    env = {**os.environ, "HOME": str(tmp_path), "PYTHONPATH": str(plugin),
           "LEDGER_HARNESS": "walk", "PYTHONDONTWRITEBYTECODE": "1"}
    for verb in (["claim-system", "walk"], ["claim-system", "walk"], ["doctor"]):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "ledger", "--db", str(database), *verb],
            cwd=tmp_path, env=env, capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    runtime[1].environ["PYTHONPATH"] = str(plugin)
    before = {str(p): (p.read_bytes() if p.is_file() else None, p.stat().st_mtime_ns)
              for root in (store, plugin) for p in (root, *root.rglob("*"))}
    assert invoke(runtime, str(database)) == (0, "PASS\n", "")
    assert invoke(runtime, str(database)) == (0, "PASS\n", "")
    after = {str(p): (p.read_bytes() if p.is_file() else None, p.stat().st_mtime_ns)
             for root in (store, plugin) for p in (root, *root.rglob("*"))}
    assert after == before, "admission wrote to the provisioned ledger or plugin"
