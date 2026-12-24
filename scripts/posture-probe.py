#!/usr/bin/env python3
"""Print the resolved sandbox layers per role. Read-only: never writes."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

SCOPES = ("user", "project", "local", "managed")
MANAGED_SETTINGS = Path("/Library/Application Support/ClaudeCode/managed-settings.json")
ENVELOPE = Path(__file__).resolve().parent / "lib" / "sandbox-envelope.sh"
OMP_RULES_REL = Path(".omp") / "agent" / "rules"
HOOKS_REL = Path(".claude") / "hooks"
HARNESS_RULE = "harness.md"
RAIL_COMMAND = re.compile(r"[^/\\]+\.(?:sh|mjs|py)$")

# Highest-precedence first. Managed is always first; user-false is special-cased
# only among user, project and local.
MERGE_ORDER = ("managed", "local", "project", "user")
USER_PROJECT_LOCAL = ("local", "project", "user")
ROOT_VARS = {
    "$sandbox_cwd": "the worktree",
    "$sandbox_common": "the git common dir",
    "$sandbox_slug_dir": "the per-cwd transcript dir",
    "$sandbox_env_dir": "the per-session env dir",
    "$sandbox_scratch": "the scratch",
}


def _abs(path: Path) -> Path:
    path = path.expanduser()
    return path if path.is_absolute() else Path.cwd() / path


def load_json(path: Path) -> tuple[str, dict | None]:
    """Return (ok, object), (absent, None) or (unreadable, None). Never raises."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "absent", None
    except OSError:
        return "unreadable", None
    except UnicodeError:
        return "unreadable", None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return "unreadable", None
    if not isinstance(data, dict):
        return "unreadable", None
    return "ok", data


def list_names(path: Path) -> tuple[str, list[str]]:
    try:
        names = sorted(
            p.name for p in path.iterdir() if p.is_file() or p.is_symlink()
        )
    except FileNotFoundError:
        return "absent", []
    except OSError:
        return "unreadable", []
    return "ok", names


def _fmt(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    if value is None:
        return "null"
    return str(value)


def _sandbox(data: dict) -> dict | None:
    block = data.get("sandbox")
    return block if isinstance(block, dict) else None


def sandbox_key(data: dict, key: str) -> object:
    block = _sandbox(data)
    if block is None or key not in block:
        return None
    return block[key]


def has_sandbox_key(data: dict, key: str) -> bool:
    block = _sandbox(data)
    return block is not None and key in block


def flatten_sandbox(scope: str, data: dict) -> list[str]:
    block = _sandbox(data)
    if block is None:
        if "sandbox" in data:
            return [f"sandbox.{scope}: (not an object)"]
        return [f"sandbox.{scope}: (no sandbox key)"]
    if not block:
        return [f"sandbox.{scope}: {{}}"]
    lines: list[str] = []

    def walk(prefix: str, obj: object) -> None:
        if isinstance(obj, dict):
            if not obj:
                lines.append(f"{prefix}: {{}}")
                return
            for name, value in sorted(obj.items()):
                walk(f"{prefix}.{name}", value)
            return
        lines.append(f"{prefix}: {_fmt(obj)}")

    walk(f"sandbox.{scope}", block)
    return lines


def hook_names(data: dict) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def walk(obj: object) -> None:
        if isinstance(obj, dict):
            command = obj.get("command")
            if isinstance(command, str):
                name = Path(command.strip()).name
                if name and name not in seen and RAIL_COMMAND.search(name):
                    seen.add(name)
                    found.append(name)
            for value in obj.values():
                walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    hooks = data.get("hooks")
    if isinstance(hooks, dict) or isinstance(hooks, list):
        walk(hooks)
    return found


def _lookup(data: dict, key: str) -> tuple[bool, object]:
    permissions = data.get("permissions")
    if isinstance(permissions, dict) and key in permissions:
        return True, permissions[key]
    if key in data:
        return True, data[key]
    return False, None


def first_present(
    scopes: dict[str, tuple[str, dict | None]],
    paths: dict[str, Path],
    key: str,
) -> tuple[str, str | None, object]:
    for name in MERGE_ORDER:
        kind, data = scopes[name]
        if kind == "unreadable":
            return "unknown", str(paths[name]), None
        if kind != "ok" or data is None:
            continue
        present, value = _lookup(data, key)
        if present:
            return "value", name, value
    return "none", None, None


def sandbox_key_winner(
    scopes: dict[str, tuple[str, dict | None]],
    paths: dict[str, Path],
    key: str,
) -> tuple[str, str | None, object]:
    """Managed wins outright. User false holds only over project and local."""
    kind, data = scopes["managed"]
    if kind == "unreadable":
        return "unknown", str(paths["managed"]), None
    if kind == "ok" and data is not None and has_sandbox_key(data, key):
        return "value", "managed", sandbox_key(data, key)

    kind, data = scopes["user"]
    if kind == "unreadable":
        return "unknown", str(paths["user"]), None
    if kind == "ok" and data is not None and has_sandbox_key(data, key):
        if sandbox_key(data, key) is False:
            return "value", "user", False

    for name in USER_PROJECT_LOCAL:
        kind, data = scopes[name]
        if kind == "unreadable":
            return "unknown", str(paths[name]), None
        if kind != "ok" or data is None:
            continue
        if has_sandbox_key(data, key):
            return "value", name, sandbox_key(data, key)
    return "none", None, None


def _active_text(text: str) -> str:
    lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append(line)
    return "\n".join(lines)


def _english_list(items: list[str]) -> str:
    if not items:
        return "unknown"
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def describe_envelope(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [f"envelope: absent {path}"]
    except (OSError, UnicodeError):
        return [f"envelope: unreadable {path}"]
    try:
        rel = path.resolve().relative_to(Path(__file__).resolve().parent.parent)
        source = rel.as_posix()
    except ValueError:
        source = str(path)
    active = _active_text(text)
    mode = re.search(r'sandbox_mode="([^"]+)"', active)
    network = re.search(
        r"sandbox_workspace_write\.network_access=(true|false)", active
    )
    roots_m = re.search(r"sandbox_roots=\(([^)]*)\)", active)
    roots_txt = "unknown"
    if roots_m:
        tokens = re.findall(r'"([^"]+)"', roots_m.group(1))
        labels: list[str] = []
        for tok in tokens:
            label = ROOT_VARS.get(tok)
            if label is None:
                labels = []
                break
            labels.append(label)
        if labels:
            roots_txt = _english_list(labels)
    lines = [
        f"envelope.source: {source}",
        "envelope.tool: codex sandbox",
        f"envelope.mode: {mode.group(1) if mode else 'unknown'}",
        (
            "envelope.network_access: "
            + (network.group(1) if network else "unknown")
        ),
        f"envelope.writable_roots: {roots_txt}",
    ]
    if re.search(r'sandbox_roots\+=\("\$sandbox_cwd_gitdir"\)', active):
        lines.append("envelope.writable_roots.linked: that worktree's own git dir")
    return lines


def _join(names: list[str]) -> str:
    return ", ".join(names) if names else "(none)"


def _winner_line(
    label: str, status: str, detail: str | None, value: object
) -> str:
    if status == "none":
        return f"{label}.winner: (no key)"
    if status == "unknown":
        return f"{label}.winner: unknown (unreadable {detail})"
    return f"{label}.winner: {detail} {_fmt(value)}"


def collect_rails(
    scopes: dict[str, tuple[str, dict | None]],
    paths: dict[str, Path],
) -> tuple[str, str | None, list[str]]:
    for name in MERGE_ORDER:
        kind, _data = scopes[name]
        if kind == "unreadable":
            return "unknown", str(paths[name]), []
    found: list[str] = []
    seen: set[str] = set()
    for name in SCOPES:
        kind, data = scopes[name]
        if kind != "ok" or data is None:
            continue
        for hook in hook_names(data):
            if hook not in seen:
                seen.add(hook)
                found.append(hook)
    return "ok", None, found


def print_scopes(
    scopes: dict[str, tuple[str, dict | None]], paths: dict[str, Path]
) -> None:
    for name in SCOPES:
        kind, data = scopes[name]
        path = paths[name]
        print(f"scope {name}: {kind} {path}")
        if kind != "ok" or data is None:
            print(f"sandbox.{name}: {kind}")
            print(f"rails.{name}: {kind}")
            continue
        for line in flatten_sandbox(name, data):
            print(line)
        print(f"rails.{name}: {_join(hook_names(data))}")
        for key in ("defaultMode", "additionalDirectories", "deny", "allowWrite"):
            present, value = _lookup(data, key)
            print(f"{key}.{name}: {_fmt(value) if present else '(no key)'}")


def print_resolved(
    scopes: dict[str, tuple[str, dict | None]],
    paths: dict[str, Path],
) -> None:
    status, detail, value = sandbox_key_winner(scopes, paths, "enabled")
    print(_winner_line("sandbox.enabled", status, detail, value))
    status, detail, value = sandbox_key_winner(
        scopes, paths, "allowUnsandboxedCommands"
    )
    print(_winner_line("sandbox.allowUnsandboxedCommands", status, detail, value))
    status, detail, rails = collect_rails(scopes, paths)
    if status == "unknown":
        print(f"rails: unknown (unreadable {detail})")
    else:
        print(f"rails: {_join(rails)}")
    for key in ("defaultMode", "additionalDirectories", "deny", "allowWrite"):
        status, detail, value = first_present(scopes, paths, key)
        print(_winner_line(key, status, detail, value))


def print_omp(home: Path) -> None:
    rules_dir = home / OMP_RULES_REL
    kind, names = list_names(rules_dir)
    print(f"omp.rules.path: {rules_dir}")
    if kind != "ok":
        print(f"omp.rules: {kind}")
        print("omp.rules.files: (none)")
    else:
        rendered = "rendered" if HARNESS_RULE in names else "not-rendered"
        print(f"omp.rules: {rendered}")
        print(f"omp.rules.files: {_join(names)}")
    hooks_dir = home / HOOKS_REL
    kind, names = list_names(hooks_dir)
    print(f"omp.rails.path: {hooks_dir}")
    if kind != "ok":
        print(f"omp.rails: {kind}")
        return
    rails = [name for name in names if name.endswith(".omp-hook.mjs")]
    print(f"omp.rails: {_join(rails)}")


def report(home: Path, project: Path, managed: Path, envelope: Path) -> int:
    paths = {
        "user": home / ".claude" / "settings.json",
        "project": project / ".claude" / "settings.json",
        "local": project / ".claude" / "settings.local.json",
        "managed": managed,
    }
    scopes = {name: load_json(path) for name, path in paths.items()}
    print(f"home: {home}")
    print(f"project: {project}")
    print()
    print_scopes(scopes, paths)
    print()
    print("role: main-thread")
    print_resolved(scopes, paths)
    print()
    print("role: downstream-lane")
    print_resolved(scopes, paths)
    print("lane.sandbox: on (codex workspace-write envelope)")
    print("lane.allowUnsandboxedCommands: false")
    for line in describe_envelope(envelope):
        print(line)
    print()
    print("role: omp-driver")
    print_resolved(scopes, paths)
    print_omp(home)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--home",
        default=os.environ.get("HOME") or str(Path.home()),
        help="settings home (user scope, OMP rules, hooks); default $HOME",
    )
    parser.add_argument(
        "--project",
        default=None,
        help="project root (project and local scopes); default cwd",
    )
    parser.add_argument(
        "--managed",
        default=str(MANAGED_SETTINGS),
        help="managed-settings.json path; default the host managed-settings path",
    )
    parser.add_argument(
        "--envelope",
        default=str(ENVELOPE),
        help="sandbox envelope library the launcher sources; default scripts/lib/sandbox-envelope.sh",
    )
    args = parser.parse_args(argv)
    home = _abs(Path(args.home))
    project = _abs(Path(args.project) if args.project else Path.cwd())
    managed = _abs(Path(args.managed))
    envelope = _abs(Path(args.envelope))
    return report(home, project, managed, envelope)


if __name__ == "__main__":
    raise SystemExit(main())
