"""Consumer-visible resolution and fail-closed declaration admission."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("adapter_registry", ROOT / "scripts/adapter_registry.py")
registry = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(registry)


@pytest.fixture
def declaration(tmp_path):
    # macOS temporary roots can themselves contain a system symlink.
    path = tmp_path.resolve() / "roles.json"
    path.write_text('{"notify-owner":"custom/not-installed.sh"}', encoding="utf-8")
    return path


def test_resolution_uses_only_the_declared_path(declaration):
    roles = registry.load_registry(declaration)
    assert roles.required("notify-owner") == "custom/not-installed.sh"
    assert roles.optional("notify-owner") == "custom/not-installed.sh"
    assert roles.optional("absent") is None
    with pytest.raises(registry.RegistryError, match="adapter_registry_missing_role"):
        roles.required("absent")


def test_empty_registry_is_explicitly_unconfigured(declaration):
    declaration.write_text("{}", encoding="utf-8")
    roles = registry.load_registry(declaration)
    assert roles.optional("notify-owner") is None
    with pytest.raises(registry.RegistryError, match="adapter_registry_missing_role"):
        roles.required("notify-owner")


def test_registry_is_a_loaded_snapshot_not_a_search(declaration):
    roles = registry.load_registry(declaration)
    declaration.write_text('{"notify-owner":"changed.sh"}', encoding="utf-8")
    assert roles.required("notify-owner") == "custom/not-installed.sh"
    assert registry.load_registry(declaration).required("notify-owner") == "changed.sh"


@pytest.mark.parametrize("raw", [b"{", b"\xff", b'{"ok":"a"} trailing', b'\xef\xbb\xbf{}'])
def test_malformed_json_or_encoding_refuses(declaration, raw):
    declaration.write_bytes(raw)
    with pytest.raises(registry.RegistryError, match="adapter_registry_malformed"):
        registry.load_registry(declaration)


@pytest.mark.parametrize("raw", ["[]", "null", "1", '"text"', "true"])
def test_only_an_object_is_a_declaration(declaration, raw):
    declaration.write_text(raw, encoding="utf-8")
    with pytest.raises(registry.RegistryError, match="adapter_registry_invalid_declaration"):
        registry.load_registry(declaration)


@pytest.mark.parametrize("second", ["a", "b"])
def test_duplicate_roles_refuse_even_if_values_agree(declaration, second):
    declaration.write_text('{"ok":"a","ok":"' + second + '"}', encoding="utf-8")
    with pytest.raises(registry.RegistryError, match="adapter_registry_duplicate_role"):
        registry.load_registry(declaration)


@pytest.mark.parametrize("role", ["", "Notify", "../ok", "has space", "ok_foo", "a--b", "a-", "é", "a\n"])
def test_invalid_declared_roles_refuse(declaration, role):
    declaration.write_text(json.dumps({role: "a"}), encoding="utf-8")
    with pytest.raises(registry.RegistryError, match="adapter_registry_invalid_role"):
        registry.load_registry(declaration)


@pytest.mark.parametrize("role", ["", "Notify", None, 3, ["ok"]])
@pytest.mark.parametrize("method", ["required", "optional"])
def test_invalid_lookup_roles_refuse(declaration, role, method):
    roles = registry.load_registry(declaration)
    with pytest.raises(registry.RegistryError, match="adapter_registry_invalid_role"):
        getattr(roles, method)(role)


@pytest.mark.parametrize("path", [
    "", "/absolute", "//host/path", "../outside", "dir/../outside", "dir/..", ".",
    "./file", "dir/./file", "dir//file", "dir/", "C:/file", "dir\\file", "a b",
    "a\n", "a\x00b", "é", None, 1, [], {}, True,
])
def test_invalid_paths_refuse_whole_declaration_even_for_optional(declaration, path):
    declaration.write_text(json.dumps({"good": "good.sh", "bad": path}), encoding="utf-8")
    with pytest.raises(registry.RegistryError, match="adapter_registry_invalid_path"):
        registry.load_registry(declaration).optional("not-present")


def test_normalized_paths_are_returned_without_rewriting(declaration):
    paths = {"root": ".config-file", "nested": "Folder_1/sub-dir/file.ext", "alias": ".config-file"}
    declaration.write_text(json.dumps(paths), encoding="utf-8")
    roles = registry.load_registry(declaration)
    assert {role: roles.required(role) for role in paths} == paths


def test_missing_declaration_refuses(declaration):
    with pytest.raises(registry.RegistryError, match="adapter_registry_unreadable"):
        registry.load_registry(declaration.parent / "missing.json")


def test_os_read_denial_is_not_an_empty_registry(declaration, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("fixture read denied")
    monkeypatch.setattr(registry.os, "open", denied)
    with pytest.raises(registry.RegistryError, match="adapter_registry_unreadable"):
        registry.load_registry(declaration)


def test_non_regular_directory_refuses(declaration):
    with pytest.raises(registry.RegistryError, match="adapter_registry_not_regular"):
        registry.load_registry(declaration.parent)


def test_fifo_refuses_without_waiting_for_a_writer(declaration):
    fifo = declaration.parent / "fifo"
    os.mkfifo(fifo)
    result = subprocess.run(
        [sys.executable, "-I", "-c",
         "import runpy,sys; m=runpy.run_path(sys.argv[1]); m['load_registry'](sys.argv[2])",
         str(ROOT / "scripts/adapter_registry.py"), str(fifo)],
        capture_output=True, text=True, timeout=3,
    )
    assert result.returncode != 0 and "adapter_registry_not_regular" in result.stderr, result.stderr


def test_symlink_declaration_refuses(declaration):
    link = declaration.parent / "link.json"
    link.symlink_to(declaration)
    with pytest.raises(registry.RegistryError, match="adapter_registry_unreadable"):
        registry.load_registry(link)


def test_symlink_parent_refuses(declaration):
    real = declaration.parent / "real"
    real.mkdir()
    (real / "roles.json").write_text("{}", encoding="utf-8")
    link = declaration.parent / "linked"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(registry.RegistryError, match="adapter_registry_unreadable"):
        registry.load_registry(link / "roles.json")


def test_relative_declaration_is_an_explicit_input(declaration, monkeypatch):
    monkeypatch.chdir(declaration.parent)
    assert registry.load_registry(Path("roles.json")).required("notify-owner") == "custom/not-installed.sh"


def test_reader_works_without_the_loop(declaration, tmp_path):
    # Load only this source in an isolated interpreter, with no repository on sys.path.
    result = subprocess.run(
        [sys.executable, "-I", "-c",
         "import runpy,sys; m=runpy.run_path(sys.argv[1]); "
         "print(m['load_registry'](sys.argv[2]).required('notify-owner'))",
         str(ROOT / "scripts/adapter_registry.py"), str(declaration)],
        cwd=tmp_path, capture_output=True, text=True, timeout=3,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "custom/not-installed.sh\n"


def test_shipped_declaration_resolves_adapter_owned_members():
    roles = registry.load_registry(ROOT / "scripts/adapters/roles.json")
    assert roles.required("notify-owner") == "launchd-kit/notify-owner.sh"
    assert roles.required("notify-sink") == "scripts/notify-sink"
    assert roles.required("receipt-lane-folders") == "scripts/receipt-lane-folders.txt"


def test_every_shipped_role_names_an_adapters_file():
    # The adapters part fills this registry. A helper another part owns is
    # called by path from that part (safe-send.sh from seats, roll-post-fix.sh
    # from the loop), so it has no role here.
    declaration = ROOT / "scripts/adapters/roles.json"
    roles = registry.load_registry(declaration)
    names = json.loads(declaration.read_text(encoding="utf-8"))
    parts = json.loads((ROOT / "layers.json").read_text(encoding="utf-8"))["parts"]
    assert names, "the shipped declaration names no role"
    owners = {}
    for role in names:
        path = roles.required(role)
        keys = [key for key in parts if path == key or path.startswith(key + "/")]
        owners[role] = (path, parts[max(keys, key=len)] if keys else "unassigned")
    elsewhere = {role: owner for role, owner in owners.items() if owner[1] != "adapters"}
    assert elsewhere == {}, "a role names a file the adapters part does not own"
