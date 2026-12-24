"""Tests for skills/_lib/review_gate_loader.py.

Every load runs in a fresh ``python3 -I`` process (the shape merge-pr.sh
uses) on a scratch toolkit repository under tmp_path that holds copies of the
loader, the two check scripts, review-gate-vendor.pin and the vendored tree
it names, committed clean: the loader derives the repository from its own
location, so the copy is the only way in. One case reads this repository's
tracked files and changes nothing: no file outside the loader and the folder
imports review_gate.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import marshal
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPOSITORY = SCRIPTS.parent
LOADER = "skills/_lib/review_gate_loader.py"
VENDORED = "skills/_lib/review_gate"
PIN = "review-gate-vendor.pin"
COPIED = (
    "scripts/check-ledger-vendor.py",
    "scripts/check-review-gate-vendor.py",
    LOADER,
    PIN,
)

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}

# Runs in the child process: load the fixture's loader by file location, set
# up the scenario, call load_review_gate() and print one JSON line.
DRIVER = r'''
import importlib.abc
import importlib.util
import json
import sys
import types
from pathlib import Path

root = Path(sys.argv[1])
scenario = sys.argv[2]
spec = importlib.util.spec_from_file_location(
    "fixture_review_gate_loader", root / "skills/_lib/review_gate_loader.py"
)
loader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loader)

if scenario == "foreign":
    sys.path.insert(0, sys.argv[3])
    importlib.import_module("review_gate")
    sys.path.pop(0)
elif scenario == "folder-import":
    sys.path.insert(0, str(root / "skills/_lib"))
    importlib.import_module("review_gate")
    sys.path.pop(0)
elif scenario == "no-file":
    sys.modules["review_gate.phantom"] = types.ModuleType("review_gate.phantom")
elif scenario == "other-checkout":
    # The loader of another checkout loads its own copy first.
    other_spec = importlib.util.spec_from_file_location(
        "other_review_gate_loader", Path(sys.argv[3]) / "skills/_lib/review_gate_loader.py"
    )
    other = importlib.util.module_from_spec(other_spec)
    other_spec.loader.exec_module(other)
    other.load_review_gate()
elif scenario == "changed-between-calls":
    # Loaded once, then the folder and its pin move together (a bump).
    loader.load_review_gate()
    target = root / "skills/_lib/review_gate/receipt_writer.py"
    data = target.read_bytes() + b"\nBUMPED = True\n"
    target.write_bytes(data)
    pin = root / "review-gate-vendor.pin"
    text = pin.read_text(encoding="utf-8")
    old = loader._load_check().vendor_check().read_pin(root).manifest["receipt_writer.py"]
    new = loader._load_check().vendor_check().blob_id(data)
    pin.write_text(text.replace(old + " receipt_writer.py", new + " receipt_writer.py"), encoding="utf-8")
    manifest = root / "lanes.manifest"
    if manifest.exists():
        lines = manifest.read_text().splitlines()
        updates = {
            "skills/_lib/review_gate/receipt_writer.py": new,
            "review-gate-vendor.pin": loader._load_check().vendor_check().blob_id(pin.read_bytes()),
        }
        manifest.write_text("\n".join(
            f"{updates[line.split(' ', 1)[1]]} {line.split(' ', 1)[1]}"
            if line.split(' ', 1)[1] in updates else line for line in lines
        ) + "\n")
elif scenario == "normal-import":
    # The control: Python's own import of the folder, which reads __pycache__.
    sys.path.insert(0, str(root / "skills/_lib"))
    writer = importlib.import_module("review_gate.receipt_writer")
    print(json.dumps({"stale": getattr(writer, "STALE", False)}))
    sys.exit(0)
elif scenario == "race":
    # A writer changes a vendored module after the drift check passes.
    real = loader._load_check

    def patched(*args, **kwargs):
        check = real(*args, **kwargs)
        installed = (root / "lanes.manifest").exists()
        offline = check._installed_offline if installed else check.offline

        def raced(*args):
            warned = offline(*args)
            target = root / "skills/_lib/review_gate/receipt_writer.py"
            target.write_bytes(target.read_bytes() + b"\nRACED = True\n")
            return warned

        if installed:
            check._installed_offline = raced
        else:
            check.offline = raced
        return check

    loader._load_check = patched


restore = {}
if scenario == "selector-error":
    real_lstat = Path.lstat
    def lstat(path, *args, **kwargs):
        if path == root / ".git":
            raise PermissionError("selector denied")
        return real_lstat(path, *args, **kwargs)
    Path.lstat = lstat
elif scenario == "capture-race":
    real = loader._installed_bootstrap
    def captured():
        result = real()
        path = root / sys.argv[3]
        restore[path] = path.read_bytes()
        path.write_bytes(b"raise RuntimeError('UNVERIFIED SOURCE EXECUTED')\n")
        return result
    loader._installed_bootstrap = captured
elif scenario == "vendor-capture-race":
    real = loader._verified_sources
    def captured(*args, **kwargs):
        result = real(*args, **kwargs)
        path = root / "skills/_lib/review_gate/receipt_writer.py"
        restore[path] = path.read_bytes()
        path.write_bytes(b"raise RuntimeError('UNVERIFIED SOURCE EXECUTED')\n")
        return result
    loader._verified_sources = captured
elif scenario == "unlisted-finder":
    class PlantedFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "review_gate.unlisted":
                return importlib.util.spec_from_loader(fullname, self)
            return None

        def create_module(self, spec):
            return None

        def exec_module(self, module):
            Path(sys.argv[3]).touch()

    # load_review_gate inserts its verified finder ahead of this one.
    sys.meta_path.insert(0, PlantedFinder())
    real = loader._VerifiedSourceLoader.exec_module
    def importing(self, module):
        real(self, module)
        if module.__name__ == "review_gate":
            importlib.import_module("review_gate.unlisted")
    loader._VerifiedSourceLoader.exec_module = importing
elif scenario == "vendor-file-symlink-race":
    real = loader._verified_sources
    def captured(*args, **kwargs):
        path = root / "skills/_lib/review_gate/receipt_writer.py"
        copy = root / "captured-receipt-writer.py"
        copy.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(copy)
        try:
            return real(*args, **kwargs)
        finally:
            path.unlink()
            copy.rename(path)
    loader._verified_sources = captured
elif scenario == "vendor-parent-symlink-race":
    real = loader._verified_sources
    def captured(*args, **kwargs):
        path = root / "skills/_lib/review_gate"
        moved = path.with_name("captured-review-gate")
        path.rename(moved)
        path.symlink_to(moved, target_is_directory=True)
        try:
            return real(*args, **kwargs)
        finally:
            path.unlink()
            moved.rename(path)
    loader._verified_sources = captured
path_before = list(sys.path)
meta_before = list(sys.meta_path)
try:
    package = loader.load_review_gate()
except loader.ReviewGateRefusal as exc:
    print(json.dumps({"refused": exc.name, "detail": exc.detail}))
    sys.exit(3)
except ModuleNotFoundError as exc:
    print(json.dumps({"missing": exc.name, "detail": str(exc)}))
    sys.exit(4)
writer = sys.modules["review_gate.receipt_writer"]
for path, data in restore.items():
    path.write_bytes(data)
if scenario == "capture-race":
    loader._installed_bootstrap = real
elif scenario == "vendor-capture-race":
    loader._verified_sources = real
again = loader.load_review_gate()
print(json.dumps({
    "package_file": package.__file__,
    "writer_file": writer.__file__,
    "write_receipt": callable(getattr(writer, "write_receipt", None)),
    "attribute_is_module": getattr(package, "receipt_writer", None) is writer,
    "stale": getattr(writer, "STALE", False),
    "version": package.__version__,
    "same_on_second_call": again is package,
    "sys_path_unchanged": sys.path == path_before,
    "meta_path_unchanged": sys.meta_path == meta_before,
    "ledger_imported": any(n == "ledger" or n.startswith("ledger.") for n in sys.modules),
    "package_path": list(package.__path__),
    "main_loaded": "review_gate.__main__" in sys.modules,
}))
'''


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, text=True, check=True
    ).stdout


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def manifest_paths(pin_text: str) -> list[str]:
    return [
        match.group(1)
        for line in pin_text.split("\n")
        if (match := re.fullmatch(r"[0-9a-f]{40} (\S+)", line)) is not None
    ]


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The scratch toolkit, built once per module and copied per test."""
    repo = tmp_path_factory.mktemp("loader-template") / "toolkit"
    for relative in COPIED:
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPOSITORY / relative, target)
    for path in manifest_paths((REPOSITORY / PIN).read_text(encoding="utf-8")):
        target = repo / VENDORED / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPOSITORY / VENDORED / path, target)
        target.chmod(0o644)
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "fixture")
    return repo


@pytest.fixture
def toolkit(template: Path, tmp_path: Path) -> Path:
    repo = tmp_path / "toolkit"
    shutil.copytree(template, repo, symlinks=True)
    return repo


@pytest.fixture
def driver(tmp_path: Path) -> Path:
    path = tmp_path / "driver.py"
    path.write_text(DRIVER, encoding="utf-8")
    return path


def load(
    toolkit: Path, driver: Path, scenario: str = "plain", *extra: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(driver), str(toolkit), scenario, *extra],
        env=env or GIT_ENV,
        capture_output=True,
        text=True,
        check=False,
    )


def payload(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.strip().splitlines()
    assert lines, result.stdout + result.stderr
    return json.loads(lines[-1])


def refused(result: subprocess.CompletedProcess[str], name: str) -> str:
    assert result.returncode == 3, result.stdout + result.stderr
    data = payload(result)
    assert data["refused"] == name, data
    return data["detail"]


def rewrite_with_manifest(repo: Path, relative: str, data: bytes) -> None:
    """Change a vendored file and its manifest line together, so the drift
    check passes and the next check in order is the one under test."""
    (repo / VENDORED / relative).write_bytes(data)
    pin = repo / PIN
    lines = pin.read_text(encoding="utf-8").split("\n")
    hits = [
        index
        for index, line in enumerate(lines)
        if re.fullmatch(r"[0-9a-f]{40} " + re.escape(relative), line)
    ]
    assert len(hits) == 1
    lines[hits[0]] = f"{blob_id(data)} {relative}"
    pin.write_text("\n".join(lines), encoding="utf-8")


def plant_marker(repo: Path, marker: Path) -> None:
    """Make receipt_writer.py (and its manifest line) create ``marker`` when
    executed, so a test can see whether any vendored code ran."""
    target = repo / VENDORED / "receipt_writer.py"
    line = f"\nopen({str(marker)!r}, 'w').close()\n".encode("utf-8")
    rewrite_with_manifest(repo, "receipt_writer.py", target.read_bytes() + line)


# --- the pinned fixture loads -------------------------------------------------------


def test_pinned_fixture_loads_review_gate_from_the_folder(toolkit: Path, driver: Path) -> None:
    result = load(toolkit, driver)

    assert result.returncode == 0, result.stdout + result.stderr
    data = payload(result)
    folder = (toolkit / VENDORED).resolve()
    assert Path(data["package_file"]).resolve() == folder / "__init__.py"
    assert Path(data["writer_file"]).resolve() == folder / "receipt_writer.py"
    assert data["write_receipt"] is True
    assert data["attribute_is_module"] is True
    tag = re.search(r"^tag v(\S+)$", (toolkit / PIN).read_text(encoding="utf-8"), re.M)
    assert tag is not None and data["version"] == tag.group(1)
    assert data["same_on_second_call"] is True
    assert data["sys_path_unchanged"] is True
    assert data["meta_path_unchanged"] is True
    assert data["ledger_imported"] is False
    assert data["package_path"] == []
    assert data["main_loaded"] is False
    assert not (toolkit / VENDORED / "__pycache__").exists()


def test_planted_stale_bytecode_is_never_run(toolkit: Path, driver: Path) -> None:
    target = toolkit / VENDORED / "receipt_writer.py"
    source = target.read_bytes()
    status = target.stat()
    stale = compile(source + b"\nSTALE = True\n", str(target), "exec", dont_inherit=True)
    cache = Path(importlib.util.cache_from_source(str(target)))
    cache.parent.mkdir(exist_ok=True)
    cache.write_bytes(
        importlib.util.MAGIC_NUMBER
        + (0).to_bytes(4, "little")
        + (int(status.st_mtime) & 0xFFFFFFFF).to_bytes(4, "little")
        + (status.st_size & 0xFFFFFFFF).to_bytes(4, "little")
        + marshal.dumps(stale)
    )

    control = load(toolkit, driver, "normal-import")
    result = load(toolkit, driver)

    # Python's own import runs the planted bytecode; the loader does not.
    assert control.returncode == 0, control.stdout + control.stderr
    assert payload(control)["stale"] is True
    assert result.returncode == 0, result.stdout + result.stderr
    assert payload(result)["stale"] is False
    assert payload(result)["write_receipt"] is True


# --- each named refusal ---------------------------------------------------------------


def test_no_pin_refuses(toolkit: Path, driver: Path) -> None:
    (toolkit / PIN).unlink()

    refused(load(toolkit, driver), "review_gate_pin_missing")


def test_malformed_pin_refuses(toolkit: Path, driver: Path) -> None:
    pin = toolkit / PIN
    pin.write_text(pin.read_text(encoding="utf-8") + "# a comment inside the manifest\n", encoding="utf-8")

    detail = refused(load(toolkit, driver), "review_gate_pin_invalid")
    assert "comment or empty line inside the manifest" in detail


def test_wrong_repo_line_refuses(toolkit: Path, driver: Path) -> None:
    pin = toolkit / PIN
    pin.write_text(
        pin.read_text(encoding="utf-8").replace(
            "repo smithadifd/review-gate\n", "repo smithadifd/review-gate-fork\n"
        ),
        encoding="utf-8",
    )

    detail = refused(load(toolkit, driver), "review_gate_pin_invalid")
    assert "names repo smithadifd/review-gate-fork, not smithadifd/review-gate" in detail


def test_one_changed_byte_refuses_and_runs_nothing(toolkit: Path, driver: Path, tmp_path: Path) -> None:
    marker = tmp_path / "executed"
    target = toolkit / VENDORED / "receipt_writer.py"
    target.write_bytes(target.read_bytes() + f"\nopen({str(marker)!r}, 'w').close()\n".encode())

    refused(load(toolkit, driver), "review_gate_vendor_drift")
    assert not marker.exists()


def test_one_extra_file_refuses(toolkit: Path, driver: Path) -> None:
    (toolkit / VENDORED / "extra.py").write_text("X = 1\n", encoding="utf-8")
    git(toolkit, "add", f"{VENDORED}/extra.py")

    refused(load(toolkit, driver), "review_gate_vendor_drift")


def test_one_missing_file_refuses(toolkit: Path, driver: Path) -> None:
    (toolkit / VENDORED / "grammar.py").unlink()

    refused(load(toolkit, driver), "review_gate_vendor_drift")


def test_a_mode_change_refuses(toolkit: Path, driver: Path) -> None:
    (toolkit / VENDORED / "cli.py").chmod(0o755)

    refused(load(toolkit, driver), "review_gate_vendor_drift")


def test_an_untracked_file_refuses(toolkit: Path, driver: Path) -> None:
    (toolkit / VENDORED / "stray.py").write_text("X = 1\n", encoding="utf-8")

    refused(load(toolkit, driver), "review_gate_vendor_drift")


def test_a_module_changed_after_the_drift_check_refuses(toolkit: Path, driver: Path) -> None:
    detail = refused(load(toolkit, driver, "race"), "review_gate_vendor_drift")
    assert "receipt_writer.py no longer matches its manifest line" in detail


def test_unlisted_module_cannot_fall_through_to_another_finder(
    toolkit: Path, driver: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "unlisted-executed"
    result = load(toolkit, driver, "unlisted-finder", str(marker))

    assert not marker.exists(), "the trailing finder's unlisted module executed"
    assert result.returncode == 4, result.stdout + result.stderr
    data = payload(result)
    assert data["missing"] == "review_gate.unlisted"
    assert "review_gate.unlisted is not a vendored review-gate module" in data["detail"]


def test_byte_identical_symlink_after_drift_refuses_and_runs_nothing(
    toolkit: Path, driver: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "executed"
    plant_marker(toolkit, marker)

    detail = refused(load(toolkit, driver, "vendor-file-symlink-race"), "review_gate_vendor_drift")

    assert detail == "skills/_lib/review_gate/receipt_writer.py is a symlink"
    assert not marker.exists()


@pytest.mark.parametrize(
    "content",
    [
        b'"""No version line."""\n',
        b'__version__ = "0.2.0"\n__version__ = "0.2.0"\n',
        b'__version__ = "9.9.9"\n',
    ],
    ids=["no-version-line", "two-version-lines", "not-the-tag"],
)
def test_version_other_than_the_tag_refuses_and_runs_nothing(
    toolkit: Path, driver: Path, tmp_path: Path, content: bytes
) -> None:
    marker = tmp_path / "executed"
    rewrite_with_manifest(
        toolkit, "__init__.py", content + f"open({str(marker)!r}, 'w').close()\n".encode()
    )

    refused(load(toolkit, driver), "review_gate_version_mismatch")
    assert not marker.exists()


def test_review_gate_imported_from_another_path_refuses(
    toolkit: Path, driver: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "executed"
    plant_marker(toolkit, marker)
    other = tmp_path / "elsewhere"
    (other / "review_gate").mkdir(parents=True)
    (other / "review_gate" / "__init__.py").write_text('__version__ = "0.2.0"\n', encoding="utf-8")

    detail = refused(load(toolkit, driver, "foreign", str(other)), "review_gate_origin_invalid")
    assert "review_gate is already imported from" in detail
    assert not marker.exists()


def test_review_gate_entry_with_no_file_refuses(toolkit: Path, driver: Path) -> None:
    detail = refused(load(toolkit, driver, "no-file"), "review_gate_origin_invalid")
    assert "review_gate.phantom is already imported with no __file__" in detail


def test_review_gate_loaded_from_another_checkout_refuses(
    toolkit: Path, driver: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other-checkout"
    shutil.copytree(toolkit, other, symlinks=True)

    detail = refused(load(toolkit, driver, "other-checkout", str(other)), "review_gate_origin_invalid")
    assert f"review_gate is already imported from {other.resolve()}/" in detail
    assert "not from the vendored skills/_lib/review_gate" in detail


def test_package_loaded_before_the_folder_changed_refuses(toolkit: Path, driver: Path) -> None:
    detail = refused(load(toolkit, driver, "changed-between-calls"), "review_gate_origin_invalid")
    assert "loaded from bytes that no longer match" in detail


def test_review_gate_imported_from_the_folder_by_python_refuses(toolkit: Path, driver: Path) -> None:
    detail = refused(load(toolkit, driver, "folder-import"), "review_gate_origin_invalid")
    assert "by another loader, not load_review_gate" in detail


def test_git_unavailable_refuses(toolkit: Path, driver: Path, tmp_path: Path) -> None:
    empty = tmp_path / "no-git-here"
    empty.mkdir()

    detail = refused(
        load(toolkit, driver, env={**GIT_ENV, "PATH": str(empty)}), "review_gate_check_unavailable"
    )
    assert "git is not available" in detail


def test_check_script_absent_refuses(toolkit: Path, driver: Path) -> None:
    (toolkit / "scripts" / "check-review-gate-vendor.py").unlink()

    detail = refused(load(toolkit, driver), "review_gate_check_unavailable")
    assert "check-review-gate-vendor.py is absent" in detail


# --- installed roots: the writable manifest, not Git, is the trust root ---------


def install_manifest(root: Path) -> None:
    paths = [*COPIED, *(f"{VENDORED}/{path}" for path in
                       manifest_paths((root / PIN).read_text(encoding="utf-8")))]
    (root / "lanes.manifest").write_text(
        "sha " + "a" * 40 + "\n" + "".join(
            f"{blob_id((root / path).read_bytes())} {path}\n" for path in sorted(paths)
        ), encoding="utf-8",
    )


@pytest.fixture
def installed(template: Path, tmp_path: Path) -> Path:
    root = tmp_path / "installed"
    shutil.copytree(template, root, ignore=shutil.ignore_patterns(".git"))
    install_manifest(root)
    return root


def test_installed_loads_without_git(installed: Path, driver: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty-path"
    empty.mkdir()
    result = load(installed, driver, env={**GIT_ENV, "PATH": str(empty)})
    assert result.returncode == 0, result.stdout + result.stderr
    data = payload(result)
    assert data["write_receipt"] and data["same_on_second_call"]
    assert data["sys_path_unchanged"] and data["meta_path_unchanged"]
    assert data["package_path"] == [] and not data["main_loaded"]
    assert Path(data["package_file"]) == installed / VENDORED / "__init__.py"
    assert not (installed / VENDORED / "__pycache__").exists()


def test_installed_nested_in_checkout(installed: Path, driver: Path) -> None:
    git(installed.parent, "init", "-q")
    assert load(installed, driver).returncode == 0


@pytest.mark.parametrize("entry", ["directory", "file", "broken-symlink", "symlink", "fifo"])
def test_git_entry_never_selects_installed(installed: Path, driver: Path, entry: str) -> None:
    path = installed / ".git"
    if entry == "directory":
        path.mkdir()
    elif entry == "file":
        path.write_text("not git metadata\n")
    elif entry == "fifo":
        os.mkfifo(path)
    else:
        path.symlink_to("lanes.manifest" if entry == "symlink" else "absent")
    detail = refused(load(installed, driver, env={**GIT_ENV, "PATH": ""}),
                     "review_gate_check_unavailable")
    assert "git is not available" in detail


def test_git_inspection_error_refuses(installed: Path, driver: Path) -> None:
    detail = refused(load(installed, driver, "selector-error"), "review_gate_install_invalid")
    assert "cannot inspect .git" in detail


@pytest.mark.parametrize("path", COPIED)
@pytest.mark.parametrize("problem", ["changed", "missing", "unlisted", "symlink", "directory", "fifo"])
def test_installed_bootstrap_integrity(
    installed: Path, driver: Path, tmp_path: Path, path: str, problem: str,
) -> None:
    marker = tmp_path / "executed"
    plant_marker(installed, marker)
    install_manifest(installed)
    target = installed / path
    if path == LOADER and problem not in ("changed", "unlisted"):
        spec = importlib.util.spec_from_file_location("type_admission", target)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    if problem == "changed":
        addition = (f"\nopen({str(marker)!r}, 'w').close()\n".encode()
                    if path.startswith("scripts/") else b"\n# drift\n")
        target.write_bytes(target.read_bytes() + addition)
    elif problem == "unlisted":
        manifest = installed / "lanes.manifest"
        manifest.write_text("".join(
            line for line in manifest.read_text().splitlines(keepends=True)
            if not line.endswith(f" {path}\n")
        ))
    else:
        data = target.read_bytes()
        target.unlink()
        if problem == "symlink":
            other = installed / "source"
            other.write_bytes(data)
            target.symlink_to(other)
        elif problem == "directory":
            target.mkdir()
        elif problem == "fifo":
            os.mkfifo(target)
    if path == LOADER and problem not in ("changed", "unlisted"):
        with pytest.raises(module.ReviewGateRefusal) as exc:
            module.load_review_gate()
        assert exc.value.name == "review_gate_install_invalid"
        detail = exc.value.detail
    else:
        detail = refused(load(installed, driver), "review_gate_install_invalid")
    if problem == "fifo":
        assert f"{path} is not a regular file" in detail
    assert not marker.exists()


@pytest.mark.parametrize("problem", [
    "missing", "empty", "crlf", "utf8", "header-case", "header-length",
    "blob-case", "blob-length", "duplicate", "unsorted", "absolute", "parent",
    "dot", "empty-component", "space", "tab", "extra-space", "blank", "no-lf",
    "symlink", "directory", "fifo",
])
def test_installed_manifest_grammar(installed: Path, driver: Path, problem: str) -> None:
    path = installed / "lanes.manifest"
    data = path.read_bytes()
    lines = data.splitlines(keepends=True)
    if problem in ("missing", "symlink", "directory", "fifo"):
        path.unlink()
        if problem == "symlink":
            (installed / "other-manifest").write_bytes(data)
            path.symlink_to("other-manifest")
        elif problem == "directory":
            path.mkdir()
        elif problem == "fifo":
            os.mkfifo(path)
    else:
        changes = {
            "empty": b"", "crlf": data.replace(b"\n", b"\r\n"),
            "utf8": data + b"b" * 40 + b" z\xff\n",
            "header-case": data.replace(b"sha ", b"SHA ", 1),
            "header-length": data.replace(b"sha a", b"sha ", 1),
            "blob-case": data + b"A" * 40 + b" z\n",
            "blob-length": data + b"b" * 39 + b" z\n",
            "duplicate": lines[0] + lines[1] + b"".join(lines[1:]),
            "unsorted": lines[0] + b"".join(reversed(lines[1:])),
            "blank": data + b"\n", "no-lf": data[:-1],
        }
        bad_paths = {
            "absolute": "/etc/file", "parent": "../file", "dot": "./file",
            "empty-component": "skills//file", "space": "a b", "tab": "a\tb",
            "extra-space": " file",
        }
        if problem in bad_paths:
            record = b"b" * 40 + b" " + bad_paths[problem].encode() + b"\n"
            data = lines[0] + b"".join(sorted(
                [*lines[1:], record], key=lambda line: line.split(b" ", 1)[1]
            ))
        else:
            data = changes[problem]
        path.write_bytes(data)
    detail = refused(load(installed, driver), "review_gate_install_invalid")
    if problem == "fifo":
        assert "lanes.manifest is not a regular file" in detail
    elif problem == "crlf":
        assert detail == "lanes.manifest requires LF-terminated UTF-8 records"


def test_installed_manifest_accepts_installer_path_alphabet(installed: Path, driver: Path) -> None:
    path = installed / "lanes.manifest"
    path.write_bytes(path.read_bytes() + b"b" * 40 + b" z+@=,~-/file\n")
    assert load(installed, driver).returncode == 0


@pytest.mark.parametrize("parent", ["scripts", "skills"])
def test_installed_bootstrap_parent_symlink(installed: Path, driver: Path, parent: str) -> None:
    target = installed / parent
    other = installed / (parent + "-actual")
    target.rename(other)
    target.symlink_to(other, target_is_directory=True)
    refused(load(installed, driver), "review_gate_install_invalid")


@pytest.mark.parametrize("change", ["coherent-rewrite", "missing-record", "extra-record"])
def test_installed_vendor_manifest_binding(installed: Path, driver: Path, change: str) -> None:
    path = installed / "lanes.manifest"
    lines = path.read_text().splitlines()
    if change == "coherent-rewrite":
        rewrite_with_manifest(installed, "receipt_writer.py", b"raise RuntimeError('executed')\n")
        lines = [f"{blob_id((installed / PIN).read_bytes())} {PIN}"
                 if line.endswith(" " + PIN) else line for line in lines]
    elif change == "missing-record":
        lines = [line for line in lines if not line.endswith("/receipt_writer.py")]
    else:
        lines.append("b" * 40 + f" {VENDORED}/zz-extra.py")
        lines[1:] = sorted(lines[1:], key=lambda line: line.split(" ", 1)[1])
    path.write_text("\n".join(lines) + "\n")
    refused(load(installed, driver), "review_gate_install_invalid")


@pytest.mark.parametrize("kind", ["changed", "missing", "extra", "mode", "symlink", "fifo", "folder-symlink"])
def test_installed_vendor_drift(installed: Path, driver: Path, kind: str) -> None:
    target = installed / VENDORED / (
        "data/temp-roots.txt" if kind in ("changed", "missing", "fifo") else "receipt_writer.py"
    )
    if kind == "changed":
        target.write_bytes(b"raise RuntimeError('executed')\n")
    elif kind == "extra":
        (target.parent / "extra.py").write_bytes(b"raise RuntimeError('executed')\n")
    elif kind == "mode":
        target.chmod(0o755)
    elif kind == "folder-symlink":
        folder = installed / VENDORED
        other = folder.with_name("elsewhere")
        folder.rename(other)
        folder.symlink_to(other, target_is_directory=True)
    else:
        target.unlink()
        if kind == "symlink":
            target.symlink_to("__init__.py")
        elif kind == "fifo":
            os.mkfifo(target)
    refused(load(installed, driver), "review_gate_vendor_drift")


def test_installed_cache_warning_policy(installed: Path, driver: Path) -> None:
    folder = installed / VENDORED
    (folder / ".DS_Store").write_bytes(b"cache")
    (folder / ".pytest_cache").mkdir()
    (folder / ".pytest_cache" / "cache").write_bytes(b"cache")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "junk.pyc").write_bytes(b"cache")
    result = load(installed, driver)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "warning: untracked" in result.stderr and ".DS_Store" in result.stderr
    assert ".pytest_cache" in result.stderr and "__pycache__" not in result.stderr


@pytest.mark.parametrize("scenario", ["foreign", "no-file", "folder-import", "other-checkout"])
def test_installed_origin_checks(installed: Path, driver: Path, tmp_path: Path, scenario: str) -> None:
    other = tmp_path / "other"
    shutil.copytree(installed, other)
    refused(load(installed, driver, scenario, str(other / "skills/_lib") if scenario == "foreign"
                 else str(other)), "review_gate_origin_invalid")


def test_installed_ignores_bytecode(installed: Path, driver: Path) -> None:
    test_planted_stale_bytecode_is_never_run(installed, driver)


@pytest.mark.parametrize("path", [PIN, "scripts/check-review-gate-vendor.py", "scripts/check-ledger-vendor.py"])
def test_installed_bootstrap_executes_captured_bytes(installed: Path, driver: Path, path: str) -> None:
    result = load(installed, driver, "capture-race", path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert payload(result)["write_receipt"]


def test_installed_vendor_executes_captured_bytes(installed: Path, driver: Path) -> None:
    result = load(installed, driver, "vendor-capture-race")
    assert result.returncode == 0, result.stdout + result.stderr
    assert payload(result)["write_receipt"]


def test_installed_vendor_parent_symlink_after_drift_refuses(installed: Path, driver: Path) -> None:
    detail = refused(
        load(installed, driver, "vendor-parent-symlink-race"), "review_gate_check_unavailable",
    )
    assert "cannot read skills/_lib/review_gate/" in detail


def test_installed_version_validation(installed: Path, driver: Path) -> None:
    rewrite_with_manifest(installed, "__init__.py", b'__version__ = "9.9.9"\n')
    install_manifest(installed)
    refused(load(installed, driver), "review_gate_version_mismatch")


def test_installed_loaded_stale_bytes_refuse(installed: Path, driver: Path) -> None:
    test_package_loaded_before_the_folder_changed_refuses(installed, driver)


def test_installed_changed_after_drift_refuses(installed: Path, driver: Path) -> None:
    test_a_module_changed_after_the_drift_check_refuses(installed, driver)


@pytest.mark.parametrize("invalid", [b"malformed pin\n", b"repo wrong/repository\n"])
def test_installed_invalid_pin_refuses(installed: Path, driver: Path, invalid: bytes) -> None:
    (installed / PIN).write_bytes(invalid)
    path = installed / "lanes.manifest"
    lines = path.read_text().splitlines()
    path.write_text("\n".join(f"{blob_id(invalid)} {PIN}" if line.endswith(" " + PIN)
                              else line for line in lines) + "\n")
    refused(load(installed, driver), "review_gate_pin_invalid")


def test_checkout_ignores_install_manifest(toolkit: Path, driver: Path) -> None:
    (toolkit / "lanes.manifest").write_bytes(b"not an installed manifest\n")
    target = toolkit / "scripts/check-review-gate-vendor.py"
    target.write_bytes(target.read_bytes() + b"\n# checkout bootstrap is not manifest-backed\n")
    assert load(toolkit, driver).returncode == 0


@pytest.mark.parametrize("path", ["lanes.manifest", *COPIED])
def test_installed_unreadable_bootstrap(
    installed: Path, path: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = importlib.util.spec_from_file_location("unreadable_admission", installed / LOADER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    real_open = os.open
    def unreadable(name, *args, **kwargs):
        if name == Path(path).name:
            raise PermissionError("unreadable bootstrap")
        return real_open(name, *args, **kwargs)
    monkeypatch.setattr(os, "open", unreadable)
    with pytest.raises(module.ReviewGateRefusal) as exc:
        module.load_review_gate()
    assert exc.value.name == "review_gate_install_invalid"
    assert "unreadable bootstrap" in exc.value.detail


# --- nothing else imports review_gate ---------------------------------------------------

_IMPORT_TEXT = re.compile(r"^\s*(?:from|import)\s+review_gate\b", re.M)
_DASH_M = re.compile(r"-m\s+review_gate\b")
_LOADING_CALLS = {"import_module", "__import__", "spec_from_file_location", "find_spec"}


def _names_review_gate(name: object) -> bool:
    return isinstance(name, str) and (name == "review_gate" or name.startswith("review_gate."))


def _python_imports(text: str) -> list[int]:
    """Line numbers where Python source imports review_gate."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return [text.count("\n", 0, match.start()) + 1 for match in _IMPORT_TEXT.finditer(text)]
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(_names_review_gate(alias.name) for alias in node.names):
                lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and _names_review_gate(node.module):
                lines.append(node.lineno)
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            first = node.args[0]
            if called in _LOADING_CALLS and isinstance(first, ast.Constant) and _names_review_gate(first.value):
                lines.append(node.lineno)
    return lines


def test_no_tracked_file_outside_the_loader_and_the_folder_imports_review_gate() -> None:
    listing = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPOSITORY, env=GIT_ENV, capture_output=True, check=True
    ).stdout
    offenders = []
    for relative in sorted(os.fsdecode(name) for name in listing.split(b"\0") if name):
        if relative == LOADER or relative.startswith(VENDORED + "/"):
            continue
        path = REPOSITORY / relative
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if b"review_gate" not in data:
            continue
        text = data.decode("utf-8", "replace")
        first_line = text.split("\n", 1)[0]
        if relative.endswith(".py") or (first_line.startswith("#!") and "python" in first_line):
            offenders += [f"{relative}:{line}: imports review_gate" for line in _python_imports(text)]
        offenders += [
            f"{relative}:{text.count(chr(10), 0, match.start()) + 1}: runs review_gate as a module"
            for match in _DASH_M.finditer(text)
        ]

    assert offenders == []
