"""Pinned snapshots, policy closure and strictly layered identity inputs."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
# The lanes-owned engine the tests pin: engine, manifest, model policy and pool
# baseline. The identity fixtures read nothing outside the lanes part.
ENGINE_FIXTURE = ROOT / "scripts/tests/fixtures/lanes-engine"
POLICY = ENGINE_FIXTURE / "model-policy.json"
CLI = ROOT / "scripts/lane_engine_identity.py"
# Fixed policy bytes keep synthetic engines independent of adapter installation.
# The adapter integration tests bind the shipped policy to the facade's anchor.
FIXTURE_POLICY = (
    b'{"version":1,"rules":[{"kind":"retired","patterns":["opencode-go","opencode-go/*"],'
    b'"refusal":"pool_config_retired_pool"},{"kind":"forbidden","patterns":'
    b'["google-antigravity/gemini-*-pro*","gemini-*-pro*"],"refusal":"gemini_pro_refused"}]}\n'
)


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def facade():
    return load_module(CLI, "_identity_test_facade")


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    # Imports and subprocesses must see the same supplied close documents after
    # this fixture replaces the configure-time XDG root.
    import runpy
    runpy.run_path(str(ROOT / "scripts/lanes/tests/close_config.py"))["install"](tmp_path / "xdg")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True, timeout=10).stdout.strip()


def contract():
    entries = {key: {} for key in "ACGUPQMRX"}
    entries["M"] = {"version": 1, "implementation": "engine.py",
                    "operations": ["surfaces", "selector", "identity", "catalog", "catalog_decode"]}
    entries["Q"] = {"version": 1, "implementation": "engine.py",
                    "operations": ["target", "pattern", "wrapper"]}
    entries["X"] = {"version": 1, "implementation": "engine.py", "operations": ["roots"]}
    return {"version": 1, "entries": entries, "dependencies": ["engine.py", "model-policy.json"]}


FIXTURE_ENGINE = '''
import json

def call(entry, operation, request):
    if operation == "roots":
        return {"roots": ["/engine/state", "/engine/sessions"]}
    if operation == "surfaces":
        return {"surfaces": ["quartz"], "driving_surface": "quartz"}
    if operation == "selector":
        pin = request["selector"]
        if pin.startswith("forge::"):
            return {"drivable": True, "provider": "google-antigravity", "model": pin[7:]}
        return {"drivable": False, "provider": None, "model": None}
    if operation == "identity":
        return {"family": "mineral", "provider": "forge"}
    if operation == "target":
        return {"pool": "ore"}
    if operation == "pattern":
        return {"pool": request["pool"], "pattern": "quartz-run --pin forge::"}
    if operation == "wrapper":
        return {"is_wrapper": request["command"].startswith("quartz-wrap -- ")}
    if operation in ("catalog", "catalog_decode"):
        return {"models": [{"selector": "gemini-3-pro", "context_window": 100}]}
    raise ValueError("unowned operation")
'''


class EngineRepo:
    def __init__(self, path, source=FIXTURE_ENGINE, manifest=None, policy=None, config_home=None):
        self.path = path.resolve()
        self.path.mkdir()
        git(path, "init", "-q")
        git(path, "config", "user.name", "Identity Test")
        git(path, "config", "user.email", "identity@example.invalid")
        self.source = source
        self.manifest = contract() if manifest is None else manifest
        self.policy = FIXTURE_POLICY if policy is None else policy
        self.declaration = Path(config_home or os.environ["XDG_CONFIG_HOME"]) / "harness-core/second-family-engine.json"
        self.declaration.parent.mkdir(parents=True, exist_ok=True)
        self.pin()

    def pin(self):
        (self.path / "engine.py").write_text(self.source)
        (self.path / "model-policy.json").write_bytes(self.policy)
        adapter = self.path / "adapter.json"
        adapter.write_text(json.dumps(self.manifest))
        git(self.path, "add", ".")
        git(self.path, "commit", "-qm", "Pin identity fixture", "--allow-empty")
        self.revision = git(self.path, "rev-parse", "HEAD")
        self.declaration.write_text(json.dumps({"schema": "second-family-engine/v1",
            "adapter": str(adapter), "revision": self.revision,
            "sha256": hashlib.sha256(adapter.read_bytes()).hexdigest()}))


GUARD_MODULE = ".claude/hooks/destructive-command-guard.omp-hook.mjs"
GUARD_POLICY = ".claude/hooks/destructive-command-guard.sh"


def install_scratch_guard(home):
    module = Path(home) / GUARD_MODULE
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_bytes(b"// fixture\n")
    policy = Path(home) / GUARD_POLICY
    policy.write_bytes(b"#!/bin/sh\nexit 1\n")
    policy.chmod(0o755)
    return module


def scratch_guard(home):
    module = install_scratch_guard(home)
    return {"version": 1, "hooks": {"destructive-command-guard": {
        "module": "~/" + GUARD_MODULE,
        "module_sha256": hashlib.sha256(module.read_bytes()).hexdigest(),
        "policy_engine": "~/" + GUARD_POLICY,
        "policy_engine_sha256": hashlib.sha256((Path(home) / GUARD_POLICY).read_bytes()).hexdigest(),
        "load_proof": {"kind": "argv-flag", "flag": "--hook"},
    }}}


def pin_scratch_guard(folder, home):
    adapter = Path(folder) / "adapter.json"
    document = json.loads(adapter.read_text())
    document["entries"]["G"] = scratch_guard(home)
    adapter.write_text(json.dumps(document))


def declare_scratch_engine(folder, config_home, *, guard_home=None):
    """Pin the engine fixture in a new scratch repository and declare it.

    The shared declaration fixture for launcher tests: `config_home` is the
    XDG_CONFIG_HOME of the process under test. Git runs with no user or system
    configuration. It never creates an OMP sessions folder: a launch that
    needs one creates it, so the absent-folder path stays exercised.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def pinned_git(*args):
        return subprocess.run(["git", "-C", str(folder), *args], env=env, check=True,
                              capture_output=True, text=True, timeout=30).stdout.strip()

    folder = Path(folder)
    folder.mkdir(parents=True)
    folder = folder.resolve()
    manifest = ENGINE_FIXTURE / "adapter.json"
    for name in ["adapter.json", *json.loads(manifest.read_text(encoding="utf-8"))["dependencies"]]:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes((ENGINE_FIXTURE / name).read_bytes())
    if guard_home is not None:
        pin_scratch_guard(folder, guard_home)
    pinned_git("init", "-q")
    pinned_git("add", ".")
    pinned_git("-c", "user.name=Scratch Engine", "-c", "user.email=engine@example.invalid",
               "commit", "-qm", "Pin the scratch adapter")
    adapter = folder / "adapter.json"
    declaration = Path(config_home) / "harness-core" / "second-family-engine.json"
    declaration.parent.mkdir(parents=True, exist_ok=True)
    declaration.write_text(json.dumps({
        "schema": "second-family-engine/v1", "adapter": str(adapter),
        "revision": pinned_git("rev-parse", "HEAD"),
        "sha256": hashlib.sha256(adapter.read_bytes()).hexdigest(),
    }), encoding="utf-8")
    return declaration


GIT_READ_FORMS = ("rev-parse --show-toplevel", "cat-file blob", "cat-file -t")


def write_git_read_shim(path, real_git):
    """A `git` stand-in that logs every call to `$CALL_MARKER` and forwards only the
    three read forms the engine verification makes (`-C <dir> rev-parse
    --show-toplevel`, `-C <dir> cat-file blob <rev>:<path>`, `-C <dir> cat-file
    -t <rev>`) to the real git. Any other git argv exits 91.
    """
    Path(path).write_text(
        "#!/bin/sh\n"
        'printf "git %s\\n" "$*" >> "$CALL_MARKER"\n'
        'if [ "$1" = -C ]; then\n'
        '  case "$3 $4" in\n'
        '    "rev-parse --show-toplevel"|"cat-file blob"|"cat-file -t") exec "' + str(real_git) + '" "$@" ;;\n'
        "  esac\n"
        "fi\n"
        "exit 91\n"
    )
    Path(path).chmod(0o755)


def only_git_read_forms(marker_text):
    """True when every logged call is one of the three git read forms."""
    for line in marker_text.splitlines():
        words = line.split()
        if words[:2] != ["git", "-C"] or " ".join(words[3:5]) not in GIT_READ_FORMS:
            return False
    return True


POOL_BASELINE_EXAMPLE = ENGINE_FIXTURE / "pool-defaults.json"


def install_pool_baseline(config_home, example=POOL_BASELINE_EXAMPLE):
    """Install the example pool baseline as a regular file under `config_home`.

    The sibling of `declare_scratch_engine` for tests that load a pool
    configuration: every configured pool load needs the baseline and a
    declaration. It copies the example's bytes to
    `<config_home>/harness-core/pool-defaults.json`, the file the person's own
    baseline install leaves, and never reads the real config folder.
    """
    destination = Path(config_home) / "harness-core" / "pool-defaults.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(example.read_bytes())
    return destination


@pytest.fixture
def engine(tmp_path):
    return EngineRepo(tmp_path / "adapter")


@pytest.fixture
def real_engine(tmp_path, isolated_environment):
    """The engine fixture, pinned and declared under the sandbox config home. The
    example pool baseline is installed beside the declaration: a configured pool
    load needs both."""
    repo = EngineRepo(tmp_path / "adapter", source=(ENGINE_FIXTURE / "engine.py").read_text(),
                      manifest=json.loads((ENGINE_FIXTURE / "adapter.json").read_text()),
                      policy=POLICY.read_bytes())
    install_pool_baseline(os.environ["XDG_CONFIG_HOME"])
    return repo


def request(selector="forge::gemini-3-flash"):
    return {"surface": "quartz", "selector": selector}


def refused(facade, token, entry, operation, data):
    with pytest.raises(facade.Refusal) as caught:
        facade.engine_call(entry, operation, data)
    assert caught.value.token == token, str(caught.value)
    return caught.value


def cli(entry, operation, data):
    return subprocess.run([sys.executable, "-I", str(CLI), "engine", entry, operation,
                           "--request-json", data if isinstance(data, str) else json.dumps(data)],
                          capture_output=True, text=True, timeout=10)


@pytest.mark.parametrize("version", [True, 2, 1.0])
def test_entry_version(facade, engine, version):
    engine.manifest["entries"]["M"]["version"] = version
    engine.pin()
    refused(facade, "lane_engine_contract_invalid", "M", "surfaces", {})


def test_entry_operations(facade, engine):
    engine.manifest["entries"]["M"]["operations"].pop()
    engine.pin()
    refused(facade, "lane_engine_contract_invalid", "M", "surfaces", {})


def test_snapshot_race(facade, engine, monkeypatch):
    socket = facade._socket()
    require = socket.require_second_family
    def swap_after_verification():
        selected = require()
        (engine.path / "engine.py").write_text("raise RuntimeError('mutable code executed')")
        return selected
    monkeypatch.setattr(socket, "require_second_family", swap_after_verification)
    assert facade.engine_call("Q", "pattern", {"pool": "ore"}) == {
        "pool": "ore", "pattern": "quartz-run --pin forge::"}
    monkeypatch.setattr(socket, "require_second_family", require)
    refused(facade, "lane_engine_adapter_unverified", "Q", "pattern", {"pool": "ore"})


def test_stale_pin_in_one_process(facade, engine):
    assert facade.engine_call("M", "surfaces", {})["driving_surface"] == "quartz"
    engine.source = engine.source.replace('["quartz"]', '["opal"]').replace('"driving_surface": "quartz"', '"driving_surface": "opal"')
    engine.pin()
    assert facade.engine_call("M", "surfaces", {})["driving_surface"] == "opal"


def test_public_driving_surface_reverifies(facade, engine):
    assert facade.driving_surface() == "quartz"
    engine.source = engine.source.replace("quartz", "opal")
    engine.pin()
    assert facade.driving_surface() == "opal", "a repinned declaration must be read again"
    (engine.path / "engine.py").write_text("uncommitted adapter bytes")
    with pytest.raises(facade.Refusal) as caught:
        facade.driving_surface()
    assert caught.value.token == "lane_engine_adapter_unverified"


@pytest.mark.parametrize("surface", ["Quartz", "quartz_name", "quartz.name", "quartz space",
                                     "quartz\n", "-quartz", ""])
def test_public_driving_surface_grammar(facade, engine, surface):
    engine.source = engine.source.replace(
        '{"surfaces": ["quartz"], "driving_surface": "quartz"}',
        repr({"surfaces": [surface], "driving_surface": surface}))
    engine.pin()
    with pytest.raises(facade.Refusal) as caught:
        facade.driving_surface()
    assert caught.value.token == "lane_engine_response_invalid"
    result = subprocess.run([sys.executable, "-I", str(CLI), "guard", "driving-surface"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 2 and result.stdout == "", result
    assert result.stderr.startswith("lane_engine: lane_engine_response_invalid: ")


def test_driving_surface_guard_unconfigured():
    result = subprocess.run([sys.executable, "-I", str(CLI), "guard", "driving-surface"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 2 and result.stdout == "", result
    assert result.stderr.startswith("lane_engine: lane_engine_unconfigured: ")


def test_driving_surface_guard(engine):
    result = subprocess.run([sys.executable, "-I", str(CLI), "guard", "driving-surface"],
                            capture_output=True, text=True, check=False)
    assert (result.returncode, result.stdout, result.stderr) == (0, "quartz\n", "")
    for args, token in [
        (["extra"], "lane_engine_request_invalid"),
        ([], "lane_engine_adapter_unverified"),
    ]:
        (engine.path / "engine.py").write_text("edited after success")
        result = subprocess.run(
            [sys.executable, "-I", str(CLI), "guard", "driving-surface", *args],
            capture_output=True, text=True, check=False)
        assert result.returncode == 2 and result.stdout == "", result
        assert result.stderr.startswith(f"lane_engine: {token}: ")
        assert len(result.stderr.splitlines()) == 1


def test_driving_surface_must_be_listed(facade, engine):
    response = {"surfaces": ["quartz"], "driving_surface": "quartz"}
    assert facade.engine_call("M", "surfaces", {}) == response
    result = cli("M", "surfaces", {})
    assert result.returncode == 0 and result.stderr == ""
    assert json.loads(result.stdout) == response

    engine.source = engine.source.replace('"driving_surface": "quartz"', '"driving_surface": "opal"')
    engine.pin()
    error = refused(facade, "lane_engine_response_invalid", "M", "surfaces", {})
    assert error.detail == "driving_surface must be a listed surface"
    result = cli("M", "surfaces", {})
    assert result.returncode == 2, result.stderr
    assert result.stdout == "", "a refusal cannot leak partial success"
    assert result.stderr == "lane_engine: lane_engine_response_invalid: driving_surface must be a listed surface\n"


@pytest.mark.parametrize("selector", ["GEMINI-3-PRO", "google-antigravity/Gemini-3-Pro-preview", "gemini-3-PRO"])
def test_forbidden_request(facade, engine, selector):
    refused(facade, "gemini_pro_refused", "M", "selector", request(selector))


def test_forbidden_response(facade, engine):
    refused(facade, "gemini_pro_refused", "M", "selector", request("forge::gemini-3-pro"))
    assert facade.engine_call("M", "selector", request())["drivable"] is True


def test_retired_request_never_calls_engine(facade, engine, tmp_path):
    marker = tmp_path / "called"
    engine.source = f'def call(*args):\n    open({str(marker)!r}, "w").write("called")\n    return {{"pool":"ore","pattern":"x"}}\n'
    engine.pin()
    refused(facade, "pool_config_retired_pool", "Q", "pattern", {"pool": "OpenCode-Go"})
    assert not marker.exists(), "retired request reached the implementation"


def test_retired_response(facade, engine):
    engine.source = engine.source.replace('return {"pool": "ore"}', 'return {"pool": "opencode-go"}')
    engine.pin()
    refused(facade, "pool_config_retired_pool", "Q", "target", request())


def test_target_closure_one_snapshot(facade, engine, monkeypatch):
    socket = facade._socket()
    require = socket.require_second_family
    verifications = []
    def record():
        verifications.append(1)
        return require()
    monkeypatch.setattr(socket, "require_second_family", record)
    refused(facade, "gemini_pro_refused", "Q", "target", request("forge::gemini-3-pro"))
    assert verifications == [1], "target gate must use one verified snapshot"
    verifications.clear()
    assert facade.engine_call("Q", "target", request()) == {"pool": "ore"}
    assert verifications == [1]


@pytest.mark.parametrize("response", [
    {"drivable": False, "provider": "google-antigravity", "model": "gemini-3-flash"},
    {"drivable": False, "provider": None, "model": None},
    {"drivable": True, "provider": None, "model": "gemini-3-flash"},
])
def test_target_nondrivable(facade, engine, response):
    engine.source = engine.source.replace('return {"drivable": True, "provider": "google-antigravity", "model": pin[7:]}', f'return {response!r}')
    engine.pin()
    refused(facade, "lane_engine_response_invalid", "Q", "target", request())


@pytest.mark.parametrize("provider,model", [(None, None), (None, "flash"), ("gateway", None), ("gateway", 7)])
def test_null_canonical(facade, engine, provider, model):
    engine.source = engine.source.replace('return {"drivable": True, "provider": "google-antigravity", "model": pin[7:]}', f'return {{"drivable": True, "provider": {provider!r}, "model": {model!r}}}')
    engine.pin()
    refused(facade, "lane_engine_response_invalid", "M", "selector", request())


@pytest.mark.parametrize("pool", ["other", "Ore"])
def test_pattern_echo(facade, engine, pool):
    engine.source = engine.source.replace('"pool": request["pool"]', f'"pool": {pool!r}')
    engine.pin()
    refused(facade, "lane_engine_response_invalid", "Q", "pattern", {"pool": "ore"})


def test_surfaces_policy(facade, engine):
    engine.source = engine.source.replace('["quartz"]', '["quartz", "opencode-go"]')
    engine.pin()
    refused(facade, "pool_config_retired_pool", "M", "surfaces", {})


EXPECTED_FIELDS = {
    ("A", "launch"): (
        {"form": "value", "model": "identity", "thinking": "text", "cwd": "text",
         "wrapper_cwd": "text", "roots": "container", "config_path": "text",
         "background_threshold_ms": "value", "hook_path": "text", "output_schema": "text", "result_path": "text"},
        {"wrapper": "container", "agent": "container", "config_text": "text", "hook_path": "text",
         "model": "identity", "requires": "container", "thinking": "text", "pool": "text", "pool_cap": "text",
         "label": "text", "harness": "text", "retry_match": "text"}),
    ("M", "surfaces"): ({}, {"surfaces": "identity", "driving_surface": "identity"}),
    ("M", "selector"): ({"surface": "identity", "selector": "identity"}, {"drivable": "value", "provider": "identity", "model": "identity"}),
    ("M", "identity"): ({"model": "identity"}, {"family": "identity", "provider": "identity"}),
    ("M", "catalog"): ({"surface": "identity"}, {"models": "container", "models[].selector": "identity", "models[].context_window": "value"}),
    ("M", "catalog_decode"): ({"surface": "identity", "raw": "text"}, {"models": "container", "models[].selector": "identity", "models[].context_window": "value"}),
    ("Q", "target"): ({"surface": "identity", "selector": "identity"}, {"pool": "identity"}),
    ("Q", "pattern"): ({"pool": "identity"}, {"pool": "identity", "pattern": "text"}),
    ("Q", "wrapper"): ({"command": "text"}, {"is_wrapper": "value"}),
    ("X", "roots"): ({}, {"roots": "container", "roots[]": "text"}),
}


def test_wire_before_table(facade, engine, monkeypatch):
    classes = copy.deepcopy(facade.FIELD_CLASSES)
    del classes[("M", "selector")][0]["surface"]
    monkeypatch.setattr(facade, "FIELD_CLASSES", classes)
    refused(facade, "lane_engine_request_invalid", "M", "selector", {**request(), "extra": 1})
    refused(facade, "lane_engine_contract_invalid", "M", "selector", request())
    classes = copy.deepcopy(EXPECTED_FIELDS)
    del classes[("Q", "pattern")][1]["pattern"]
    monkeypatch.setattr(facade, "FIELD_CLASSES", classes)
    engine.source = engine.source.replace('"pattern": "quartz-run --pin forge::"', '"pattern": "x", "extra": 1')
    engine.pin()
    refused(facade, "lane_engine_response_invalid", "Q", "pattern", {"pool": "ore"})
    engine.source = engine.source.replace(', "extra": 1', '')
    engine.pin()
    refused(facade, "lane_engine_contract_invalid", "Q", "pattern", {"pool": "ore"})


def test_stated_exceptions(facade, engine):
    assert facade.engine_call("M", "identity", {"model": "gemini-3-pro"})["family"] == "mineral"
    models = facade.engine_call("M", "catalog_decode", {"surface": "quartz", "raw": "catalog"})["models"]
    assert models == [{"selector": "gemini-3-pro", "context_window": 100}]
    for item in models:
        refused(facade, "gemini_pro_refused", "M", "selector", request(item["selector"]))


def test_socket_extra_key(facade, engine):
    data = json.loads(engine.declaration.read_text())
    data["extra"] = "unknown"
    engine.declaration.write_text(json.dumps(data))
    refused(facade, "lane_engine_declaration_invalid", "M", "surfaces", {})


def test_socket_byte_drift(facade, engine):
    (engine.path / "engine.py").write_text(engine.source + "\n# changed\n")
    refused(facade, "lane_engine_adapter_unverified", "M", "surfaces", {})


def record(model="anthropic/model-a", **changes):
    data = {"id": model, "provider": "anthropic", "family": "mineral", "billing": "quota",
        "data_use": {"decision": None, "source": "unscreened", "as_of": "2026-10-23"},
        "jobs": {"review": {"status": "qualified", "as_of": "2026-10-23", "card": None}}, "cards": []}
    data.update(changes)
    return data


def registry_files(tmp_path):
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps({"version": 1, "gating_jobs": ["review"], "models": []}))
    folder = Path(os.environ["XDG_CONFIG_HOME"]) / "harness-core"
    folder.mkdir(parents=True, exist_ok=True)
    return seed, folder / "model-registry-defaults.json", folder / "model-registry.json"


def test_registry_layering(facade, tmp_path, monkeypatch):
    seed, baseline, overlay = registry_files(tmp_path)
    monkeypatch.setattr(facade, "_registry_seed", lambda: seed)
    x = record(line="mineral", iteration=[8], surfaces=["omp"])
    z = record("anthropic/model-z")
    baseline.write_text(json.dumps({"version": 1, "models": [x, z]}))
    replacement = record(billing="api", jobs={})
    y = record("anthropic/model-y")
    overlay.write_text(json.dumps({"version": 1, "models": [replacement, y]}))
    loaded = facade.load_registry(job_ids=["review"])
    assert [r.id for r in loaded.registry.records] == [x["id"], z["id"], y["id"]]
    got = loaded.registry.records[0]
    assert got.billing == "api" and got.line is None and got.jobs == {}, "overlay must replace the entire record"
    assert [s.state for s in loaded.sources] == ["present", "present", "present"]
    assert loaded.sources[1].sha256 == hashlib.sha256(baseline.read_bytes()).hexdigest()
    baseline_only = facade.load_registry(None, job_ids=["review"])
    assert baseline_only.registry.records[0].line == "mineral"
    assert len(baseline_only.registry.records) == 2
    explicit = facade.load_registry(overlay, defaults_path=seed, job_ids=["review"])
    assert [r.id for r in explicit.registry.records] == [x["id"], y["id"]]


def test_overlay_policy_positions(facade, tmp_path, monkeypatch):
    seed, baseline, _ = registry_files(tmp_path)
    monkeypatch.setattr(facade, "_registry_seed", lambda: seed)
    baseline.write_text(json.dumps({"version": 1, "models": [record()]}))
    assert len(facade.load_registry(None, job_ids=["review"]).registry.records) == 1, "clean baseline must load with seed gating policy"
    baseline.write_text(json.dumps({"version": 1, "gating_jobs": ["docs"], "models": [record()]}))
    with pytest.raises(ValueError, match="non-overridable"):
        facade.load_registry(None, job_ids=["review", "docs"])


def test_direct_registry_contract(facade):
    registry = facade._registry()
    seed = {"version": 1, "gating_jobs": ["review"], "models": []}
    baseline = {"version": 1, "gating_jobs": ["docs"], "models": []}
    with pytest.raises(registry.ModelRegistryError, match="non-overridable"):
        registry.merge_documents(seed, baseline)
    clean = registry.merge_documents(seed, {"models": [record()]})
    assert registry.validate_document(clean, job_ids=["review"], model_pools={}).gating_jobs == ("review",)
    with pytest.raises(registry.ModelRegistryError, match="contradicts its id"):
        registry.validate_document({**clean, "models": [record(provider="wrong")]}, job_ids=["review"], model_pools={})


@pytest.mark.parametrize("mapping", [None, {}, {"anthropic/model-a": ("ore", "api")}])
def test_provider_billing_always_checked(facade, tmp_path, mapping):
    seed, _, _ = registry_files(tmp_path)
    seed.write_text(json.dumps({"version": 1, "gating_jobs": ["review"],
        "models": [record(provider="wrong") if not mapping else record()]}))
    with pytest.raises(ValueError, match="contradicts"):
        facade.load_registry(None, defaults_path=seed, job_ids=["review"], model_pools=mapping)


def test_alternate_baseline_literal_validation(facade, tmp_path):
    seed, _, _ = registry_files(tmp_path)
    # No slash means anthropic under the unchanged literal registry API.
    # Engine-specific provider validation is deferred to the consumer cutover.
    baseline = record("forge::anvil.8")
    document = {"version": 1, "gating_jobs": ["review"], "models": [baseline]}
    seed.write_text(json.dumps(document))
    assert facade.load_registry(None, defaults_path=seed, job_ids=["review"]).registry.records[0].id == "forge::anvil.8"
    baseline["provider"] = "forge"
    seed.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="contradicts its id"):
        facade.load_registry(None, defaults_path=seed, job_ids=["review"])


@pytest.mark.parametrize("bad", ['null', '{', '{"version":1,"version":1}', '{"models":[],"models":[]}'])
def test_bad_present_registry(facade, tmp_path, monkeypatch, bad):
    seed, baseline, _ = registry_files(tmp_path)
    monkeypatch.setattr(facade, "_registry_seed", lambda: seed)
    baseline.write_text(bad)
    with pytest.raises(ValueError, match="lane_model_registry_invalid"):
        facade.load_registry(None, job_ids=["review"])


def test_registry_absence_and_unreadable(facade, tmp_path, monkeypatch):
    seed, baseline, _ = registry_files(tmp_path)
    monkeypatch.setattr(facade, "_registry_seed", lambda: seed)
    loaded = facade.load_registry(job_ids=["review"])
    assert loaded.registry.records == () and loaded.sources[1].state == "absent"
    baseline.mkdir()
    with pytest.raises(ValueError, match="lane_model_registry_invalid"):
        facade.load_registry(None, job_ids=["review"])


@pytest.mark.parametrize("document", [
    {"defaults": None}, {"defaults": {"roll-queue": None}},
    {"defaults": {"roll-queue": {"surface": "quartz", "model": ""}}},
    {"defaults": {"roll-queue": {"surface": "quartz", "model": None}}},
    {"defaults": {"roll-queue": {"surface": "claude", "model": "opus"}}},
    {"version": True}, {"defaults": {"unknown": {"surface": "quartz", "model": "forge::anvil.8"}}},
    {"fallbacks": {"native-builder": {"surface": "quartz", "model": "forge::anvil.8", "on": "capacity"}}},
])
def test_empty_choices_invalid(facade, engine, document):
    with pytest.raises(facade.Refusal) as caught:
        facade.validate_choices(document)
    assert caught.value.token == "lane_model_choices_invalid"


def test_choices_missing_and_exact_consumer(facade, engine):
    assert facade.validate_choices({}) == {}
    with pytest.raises(facade.Refusal) as caught:
        facade.model_choice({}, "defaults", "roll-queue")
    assert caught.value.token == "lane_model_choice_missing"
    document = {"defaults": {"roll-queue": {"surface": "quartz", "model": "forge::anvil.8"}}}
    choices = facade.validate_choices(document)
    assert facade.model_choice(choices, "defaults", "roll-queue")["model"] == "forge::anvil.8"
    with pytest.raises(facade.Refusal) as caught:
        facade.model_choice(choices, "defaults", "roll-post-fix")
    assert caught.value.token == "lane_model_choice_missing"



def test_normal_seed_never_restores_inventory(facade, tmp_path, monkeypatch):
    seed, _, _ = registry_files(tmp_path)
    seed.write_text(json.dumps({"version": 1, "gating_jobs": ["review"], "models": [record()]}))
    monkeypatch.setattr(facade, "_registry_seed", lambda: seed)
    assert facade.load_registry(None, job_ids=["review"]).registry.records == (), "missing instance baseline must not restore shipped inventory"


def test_family_response_safe_token(facade, engine):
    assert facade.engine_call("M", "identity", {"model": "anvil"})["family"] == "mineral"
    engine.source = engine.source.replace('"family": "mineral"', '"family": "Mineral/X"')
    engine.pin()
    error = refused(facade, "lane_engine_response_invalid", "M", "identity", {"model": "anvil"})
    assert error.detail == "family must be a safe family token"


def test_retired_request_never_executes_module(facade, engine, tmp_path):
    marker = tmp_path / "module-executed"
    engine.source = f'with open({str(marker)!r}, "w") as stream:\n    stream.write("executed")\n' + engine.source
    engine.pin()
    refused(facade, "pool_config_retired_pool", "Q", "pattern", {"pool": "opencode-go"})
    assert not marker.exists(), "retired request executed pinned module-level code"
    assert facade.engine_call("Q", "pattern", {"pool": "ore"})["pool"] == "ore"
    assert marker.read_text() == "executed"


def test_dangling_registry_baseline_refuses(facade, tmp_path, monkeypatch):
    seed, baseline, _ = registry_files(tmp_path)
    monkeypatch.setattr(facade, "_registry_seed", lambda: seed)
    loaded = facade.load_registry(None, job_ids=["review"])
    assert loaded.sources[1].path == baseline and loaded.sources[1].state == "absent"
    baseline.symlink_to(tmp_path / "missing-baseline.json")
    with pytest.raises(facade._registry().ModelRegistryError) as caught:
        facade.load_registry(None, job_ids=["review"])
    assert str(caught.value).split(":", 1)[0] == "lane_model_registry_invalid"


def test_engine_imports_only_stdlib(facade, engine):
    assert facade.engine_call("M", "surfaces", {})["surfaces"] == ["quartz"]
    engine.source = "import pytest\n" + engine.source
    engine.pin()
    error = refused(facade, "lane_engine_operation_failed", "M", "surfaces", {})
    assert error.detail == "engine imports must be absolute standard-library imports"


@pytest.mark.parametrize("alias", ["latest", "auto", "default"])
@pytest.mark.parametrize("separator", ["/", ":", "::", "/route::", "::route/"])
def test_choices_refuse_model_aliases(facade, engine, alias, separator):
    prefix = f"forge{separator}"
    engine.source = engine.source.replace('pin.startswith("forge::")', f'pin.startswith({prefix!r})').replace(
        'pin[7:]', f'pin[{len(prefix)}:]')
    engine.pin()
    clean = {"defaults": {"roll-queue": {"surface": "quartz", "model": f"{prefix}gemini-3-flash"}}}
    assert facade.validate_choices(clean) == clean
    document = {"defaults": {"roll-queue": {"surface": "quartz", "model": f"{prefix}{alias}"}}}
    with pytest.raises(facade.Refusal) as caught:
        facade.validate_choices(document)
    assert caught.value.token == "lane_model_choices_invalid"


@pytest.mark.parametrize("prefix,alias", [
    ("xai-oauth/", "Latest"), ("xai-oauth/", "LATEST"),
    ("xai-oauth/", "Default"), ("xai-oauth/", "Auto"), ("x:", "Latest"),
])
def test_choices_refuse_case_insensitive_aliases(facade, engine, prefix, alias):
    engine.source = engine.source.replace('pin.startswith("forge::")', f'pin.startswith({prefix!r})').replace(
        'pin[7:]', f'pin[{len(prefix)}:]')
    engine.pin()
    clean = {"defaults": {"roll-queue": {"surface": "quartz", "model": f"{prefix}gemini-3-flash"}}}
    assert facade.validate_choices(clean) == clean
    document = {"defaults": {"roll-queue": {"surface": "quartz", "model": f"{prefix}{alias}"}}}
    with pytest.raises(facade.Refusal) as caught:
        facade.validate_choices(document)
    assert caught.value.token == "lane_model_choices_invalid"


@pytest.mark.parametrize("model", [
    "claude-3-5-sonnet-latest[1m]",
    "claude-x-default[1m]",
    "claude-x-LATEST[1m]",
])
def test_choices_refuse_context_suffixed_aliases(facade, model):
    document = {"defaults": {"roll-queue": {"surface": "claude", "model": model}}}
    with pytest.raises(facade.Refusal) as caught:
        facade.validate_choices(document)
    assert caught.value.token == "lane_model_choices_invalid"
    assert caught.value.detail == "invalid defaults entry for roll-queue"


@pytest.mark.parametrize("value", ["nan", "inf"])
def test_catalog_response_finite_json(facade, engine, value):
    data = {"surface": "quartz", "raw": "{}"}
    assert facade.engine_call("M", "catalog_decode", data)["models"][0]["context_window"] == 100
    engine.source = engine.source.replace('"context_window": 100', f'"context_window": float({value!r})')
    engine.pin()
    result = cli("M", "catalog_decode", data)
    assert result.returncode == 2, result.stderr
    assert result.stdout == "", "nonfinite response cannot leak partial JSON"
    assert result.stderr == "lane_engine: lane_engine_response_invalid: response must contain finite JSON values\n"
    error = refused(facade, "lane_engine_response_invalid", "M", "catalog_decode", data)
    assert error.detail == "response must contain finite JSON values"


def test_surface_response_unique(facade, engine):
    assert facade.engine_call("M", "surfaces", {})["surfaces"] == ["quartz"]
    engine.source = engine.source.replace('["quartz"]', '["quartz", "quartz"]')
    engine.pin()
    error = refused(facade, "lane_engine_response_invalid", "M", "surfaces", {})
    assert error.detail == "surfaces must be unique receipt tokens"


def test_roots_verified(facade, engine):
    assert facade.engine_call("X", "roots", {}) == {"roots": ["/engine/state", "/engine/sessions"]}
    (engine.path / "engine.py").write_text(engine.source + "\n# drift")
    refused(facade, "lane_engine_adapter_unverified", "X", "roots", {})


@pytest.mark.parametrize("response", [
    {}, {"roots": []}, {"roots": None}, {"roots": [None]}, {"roots": "/state"},
    {"roots": ["/state"], "extra": 1}, {"roots": ["/a", "/a"]},
    *[{"roots": [path]} for path in ["~/state", "/", "/a/", "/a//b", "/a/../b", "/./a", "/a b", "/a*", "/é", "/a\n"]],
])
def test_roots_response_invalid(facade, engine, response):
    engine.source = "def call(*args):\n    return " + repr(response) + "\n"
    engine.pin()
    refused(facade, "lane_engine_response_invalid", "X", "roots", {})


@pytest.mark.parametrize("payload", [None, {"extra": 1}])
def test_roots_request_invalid(facade, engine, payload):
    refused(facade, "lane_engine_request_invalid", "X", "roots", payload)


@pytest.mark.parametrize("version", [True, 1.0, 2])
def test_roots_version_invalid(facade, engine, version):
    engine.manifest["entries"]["X"]["version"] = version
    engine.pin()
    refused(facade, "lane_engine_contract_invalid", "X", "roots", {})


@pytest.mark.parametrize("operations", [[], ["roots", "extra"], ["Roots"]])
def test_roots_operations_invalid(facade, engine, operations):
    engine.manifest["entries"]["X"]["operations"] = operations
    engine.pin()
    refused(facade, "lane_engine_contract_invalid", "X", "roots", {})


@pytest.mark.parametrize("raw", ['{"extra":1}', '{"a":1,"a":1}', 'null', '{"a":NaN}', '{} {}'])
def test_roots_transport_invalid(engine, raw):
    result = cli("X", "roots", raw)
    assert result.returncode == 2, result.stderr
    assert "lane_engine_request_invalid" in result.stderr
    assert result.stdout == ""


# Runs in its own interpreter: an audit hook cannot be removed once added. It
# records every file opened, folder listed and search started inside the
# repository while the shared identity fixtures load and run. A search is named
# as well as its listings: a glob for one literal name lists nothing.
FIXTURE_READS_PROBE = """
import os, pathlib, sys
root, scratch = sys.argv[1:]
seen = []

def record(event, args):
    watched = ("open", "os.scandir", "os.listdir", "os.walk", "glob.glob", "pathlib.Path.glob", "pathlib.Path.rglob")
    if event in watched and args and isinstance(args[0], (str, bytes, os.PathLike)):
        path = os.path.abspath(os.fsdecode(args[0]))
        if path == root or path.startswith(root + os.sep):
            seen.append(event + " " + pathlib.PurePath(path).relative_to(root).as_posix())

sys.path.insert(0, os.path.join(root, "scripts", "tests"))
import pytest
sys.addaudithook(record)
import test_lane_engine_identity as identity
scratch = pathlib.Path(scratch)
identity.declare_scratch_engine(scratch / "declared", os.environ["XDG_CONFIG_HOME"])
identity.install_pool_baseline(os.environ["XDG_CONFIG_HOME"])
identity.real_engine.__wrapped__(scratch, None)
print(chr(10).join(seen))
"""


def test_identity_fixtures_read_only_the_lanes_engine(tmp_path):
    root = str(ROOT)
    result = subprocess.run([sys.executable, "-B", "-c", FIXTURE_READS_PROBE, root, str(tmp_path)],
                            capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    seen = result.stdout.splitlines()
    assert "open scripts/tests/fixtures/lanes-engine/engine.py" in seen, "the hook recorded no fixture read"

    def allowed(line):
        event, path = line.split(" ", 1)
        if event != "open":
            # The import system lists the test folder; anything else is a search.
            return event in ("os.listdir", "os.scandir") and path == "scripts/tests"
        return (path.startswith(("scripts/tests/fixtures/lanes-engine/", "scripts/tests/__pycache__/"))
                or path == "scripts/tests/test_lane_engine_identity.py")

    outside = [line for line in seen if not allowed(line)]
    assert outside == [], f"identity fixtures reached outside the lanes engine: {outside}"


# The layer report's second-family occurrence patterns (scripts/check-layers.py).
SECOND_FAMILY_WORDS = re.compile(r"\b(?:omp|codex|gemini|grok|antigravity|openai)\b")


def test_pool_gate_names_no_second_runtime():
    source = (ROOT / "scripts/pool-gate.sh").read_text()
    assert "is_sandbox_wrapper_argv" not in source, "pool-gate asks the engine's Q wrapper, not a local recognizer"
    hits = [line for line in source.splitlines() if SECOND_FAMILY_WORDS.search(line)]
    assert hits == [], f"pool-gate names a second runtime: {hits}"
