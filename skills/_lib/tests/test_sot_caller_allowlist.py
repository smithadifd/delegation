"""Keep markdown-SoT retirement monotonic: later slices must shrink this list.

A caller is a tracked .py or .sh file containing a whole module-name word,
excluding the modules themselves and test/fixture paths. Comments count too.
"""
#
# Registrations are tracked files named sot-caller-allowlist.txt, not a way to
# hide paths from check-layers.py. Each line is a repository-relative .py/.sh
# path, optionally followed by a # comment; surrounding spaces/tabs, comment
# lines and blank lines are allowed. Components use ASCII letters, digits,
# underscores, dots and hyphens, but cannot be "." or "..".

import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[3]
MODULE_NAMES = re.compile(
    r"\b(?:sot_rows|sot_events|sot_stamp_lint|sot_write_guard|ledger_import)\b"
)
OWN_FILES = {
    "skills/_lib/sot_rows.py",
    "skills/_lib/sot_write_guard.py",
}
OWN_DIRECTORIES = ("skills/_lib/sot_events/", "skills/_lib/ledger_import/")
ALLOWLIST = [
    "scripts/check-layers.py",  # keep-entry path string, not a caller
    "scripts/ledger-drift.py",  # Not in census: locator grammar comment.
    "scripts/roadmap-status-probe.py",  # Not in census: roadmap importer.
    "scripts/row_item.py",  # Not in census: shared locator grammar.
    "skills/_lib/ledger_plugins.py",  # C7
    "skills/launch-seat/launch_rows.py",  # Not in census: locator grammar comment.
    "skills/orchestrate/design_block.py",  # R1: parser path string.
    "skills/session-handoff/close_ledger.py",  # C14
    "skills/session-handoff/close_records_rail.py",  # C15
    "skills/session-handoff/inseat_build_rail.py",  # C17
    "skills/session-handoff/needs_you_ledger_sync.py",  # C18
    "skills/session-handoff/readiness_gate.py",  # C20
    "skills/session-handoff/row_merge_probe.py",  # C21
    "skills/session-handoff/row_state_writeback.py",  # C22
    "skills/session-handoff/stamp_first_rail.py",  # C23
]
LIST_NAME = "sot-caller-allowlist.txt"
CALLER_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.(?:py|sh)")


def _registered_allowlist(tracked):
    # Read the live map on every census; missing/malformed input must fail.
    parts = json.loads((ROOT / "layers.json").read_text(encoding="utf-8"))["parts"]
    assert isinstance(parts, dict) and parts, "invalid layer part map"
    assert all(
        isinstance(key, str) and key and not key.startswith("/")
        and all(component not in {"", ".", ".."} for component in key.split("/"))
        and part in {
            "mirror", "lanes", "review-runner", "loop", "seats",
            "adapters", "jobs", "plumbing",
        }
        for key, part in parts.items()
    ), "invalid layer part map"

    def owner(name):
        matches = [key for key in parts if name == key or name.startswith(key + "/")]
        assert matches, f"unassigned allowlist path: {name}"
        return parts[max(matches, key=len)]

    allowed = set()
    for name in ALLOWLIST:
        assert name not in allowed, f"duplicate allowlist entry: {name}"
        assert owner(name) not in {"jobs", "adapters"}, (
            f"forbidden inline allowlist owner: {name}"
        )
        allowed.add(name)
    for registration in tracked:
        if Path(registration).name != LIST_NAME:
            continue
        part = owner(registration)
        for number, line in enumerate(
            (ROOT / registration).read_text(encoding="utf-8").split("\n"), 1
        ):
            name = line.partition("#")[0].strip(" \t")
            if not name:
                continue
            assert CALLER_PATH.fullmatch(name) and not (
                {".", ".."} & set(name.split("/"))
            ), f"malformed allowlist line: {registration}:{number}"
            assert name not in allowed, f"duplicate allowlist entry: {name}"
            assert owner(name) == part, (
                f"allowlist ownership mismatch: {registration}:{number}: {name}"
            )
            allowed.add(name)
    return allowed


def test_markdown_sot_callers_match_allowlist():
    tracked = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.split("\0")
    allowed = _registered_allowlist(tracked)
    callers = set()
    for name in tracked:
        if not name:
            continue
        path = Path(name)
        if path.suffix not in {".py", ".sh"}:
            continue
        if name in OWN_FILES or name.startswith(OWN_DIRECTORIES):
            continue
        if {"tests", "test", "fixtures"}.intersection(path.parts[:-1]):
            continue
        if path.suffix == ".py" and path.name.startswith(("test_", "test-")):
            continue
        if MODULE_NAMES.search((ROOT / path).read_text(encoding="utf-8")):
            callers.add(name)

    unexpected = sorted(callers - allowed)
    stale = sorted(allowed - callers)
    assert not unexpected and not stale, (
        f"unallowlisted markdown-SoT callers: {unexpected}\n"
        f"stale markdown-SoT allowlist entries: {stale}"
    )


def _registration_tree(root, monkeypatch, parts, lists, inline=()):
    """Give every loop iteration its own tree, independent of real callers."""
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setitem(globals(), "ROOT", root)
    monkeypatch.setitem(globals(), "ALLOWLIST", list(inline))
    (root / "layers.json").write_text(
        json.dumps({"parts": parts}), encoding="utf-8"
    )
    for name, content in lists.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
    return list(lists)


def _assert_raises(exception_type, first_line, function, *args):
    try:
        function(*args)
    except Exception as error:
        assert type(error) is exception_type, (
            f"expected {exception_type.__name__}, got {type(error).__name__}: {error}"
        )
        assert str(error).split("\n", 1)[0] == first_line
        return error
    raise AssertionError(f"DID NOT RAISE {exception_type.__name__}")


def test_census_loads_without_site_packages():
    child = subprocess.run(
        [sys.executable, "-I", "-S", "-c",
         "import runpy, sys; runpy.run_path(sys.argv[1])", str(Path(__file__).resolve())],
        capture_output=True, text=True,
    )
    assert child.returncode == 0, child.stdout + child.stderr


def test_registration_accepts_owned_paths(tmp_path, monkeypatch):
    for index, newline in enumerate(["\n", "\r\n"]):
        tracked = _registration_tree(
            tmp_path / str(index), monkeypatch,
            {"census-fixture-alpha": "loop", "census-fixture-beta": "jobs"},
            {f"census-fixture-beta/{LIST_NAME}": newline.join([
                "# comment", "", " \tcensus-fixture-beta/first.py # caller",
                "census-fixture-beta/second.sh\t", "",
            ])},
            ["census-fixture-alpha/inline.py"],
        )
        assert _registered_allowlist(tracked) == {
            "census-fixture-alpha/inline.py",
            "census-fixture-beta/first.py",
            "census-fixture-beta/second.sh",
        }


def test_registration_rejects_wrong_list_owner(tmp_path, monkeypatch):
    tracked = _registration_tree(
        tmp_path, monkeypatch,
        {"census-fixture-alpha": "loop", "census-fixture-beta": "jobs"},
        {f"census-fixture-beta/{LIST_NAME}": "census-fixture-alpha/caller.py\n"},
    )
    _assert_raises(
        AssertionError,
        f"allowlist ownership mismatch: census-fixture-beta/{LIST_NAME}:1: "
        "census-fixture-alpha/caller.py",
        _registered_allowlist, tracked,
    )


def test_registration_rejects_inline_owner(tmp_path, monkeypatch):
    for index, part in enumerate(["jobs", "adapters"]):
        tracked = _registration_tree(
            tmp_path / str(index), monkeypatch,
            {"census-fixture-alpha": part},
            {f"census-fixture-alpha/{LIST_NAME}": ""},
            ["census-fixture-alpha/caller.py"],
        )
        _assert_raises(
            AssertionError,
            "forbidden inline allowlist owner: census-fixture-alpha/caller.py",
            _registered_allowlist, tracked,
        )


def test_registration_rejects_duplicate(tmp_path, monkeypatch):
    for source in ["lists", "inline-list", "same-list", "inline"]:
        caller = "census-fixture-alpha/caller.py"
        lists = {f"census-fixture-alpha/{LIST_NAME}": caller + "\n"}
        inline = []
        if source == "lists":
            lists[f"census-fixture-alpha/nested/{LIST_NAME}"] = caller + "\n"
        elif source == "inline-list":
            inline = [caller]
        elif source == "same-list":
            lists[f"census-fixture-alpha/{LIST_NAME}"] += caller + "\n"
        else:
            inline = [caller, caller]
            lists[f"census-fixture-alpha/{LIST_NAME}"] = ""
        tracked = _registration_tree(
            tmp_path / source, monkeypatch,
            {"census-fixture-alpha": "loop"}, lists, inline,
        )
        _assert_raises(
            AssertionError, f"duplicate allowlist entry: {caller}",
            _registered_allowlist, tracked,
        )


def _assert_malformed_line(root, monkeypatch, line):
    tracked = _registration_tree(
        root, monkeypatch, {"census-fixture-alpha": "loop"},
        {f"census-fixture-alpha/{LIST_NAME}": "# header\n" + line + "\n"},
    )
    _assert_raises(
        AssertionError,
        f"malformed allowlist line: census-fixture-alpha/{LIST_NAME}:2",
        _registered_allowlist, tracked,
    )


def test_registration_rejects_malformed_line(tmp_path, monkeypatch):
    for index, line in enumerate([
        "/census-fixture-alpha/caller.py",
        "census-fixture-alpha/../caller.py",
        "census-fixture-alpha/caller.txt",
        "census-fixture-alpha/call er.py",
    ]):
        _assert_malformed_line(tmp_path / str(index), monkeypatch, line)


def test_registration_rejects_trailing_text(tmp_path, monkeypatch):
    _assert_malformed_line(
        tmp_path, monkeypatch, "census-fixture-alpha/caller.py extra"
    )


def test_registration_rejects_single_dot(tmp_path, monkeypatch):
    _assert_malformed_line(
        tmp_path, monkeypatch, "census-fixture-alpha/./caller.py"
    )


def test_registration_rejects_leading_form_feed(tmp_path, monkeypatch):
    _assert_malformed_line(
        tmp_path, monkeypatch, "\fcensus-fixture-alpha/caller.py"
    )


def test_registration_rejects_unassigned_path(tmp_path, monkeypatch):
    for entry in ["list", "inline", "registration"]:
        lists = {f"census-fixture-alpha/{LIST_NAME}": ""}
        inline = []
        name = "census-fixture-unassigned/caller.py"
        if entry == "list":
            lists[f"census-fixture-alpha/{LIST_NAME}"] = name + "\n"
        elif entry == "inline":
            inline = [name]
        else:
            name = f"census-fixture-unassigned/{LIST_NAME}"
            lists[name] = ""
        tracked = _registration_tree(
            tmp_path / entry, monkeypatch,
            {"census-fixture-alpha": "loop"}, lists, inline,
        )
        _assert_raises(
            AssertionError, f"unassigned allowlist path: {name}",
            _registered_allowlist, tracked,
        )


def test_registration_rejects_part_key_prefix(tmp_path, monkeypatch):
    name = "census-fixture-alphabet/caller.py"
    tracked = _registration_tree(
        tmp_path, monkeypatch, {"census-fixture-alpha": "loop"},
        {f"census-fixture-alpha/{LIST_NAME}": name + "\n"},
    )
    _assert_raises(
        AssertionError, f"unassigned allowlist path: {name}",
        _registered_allowlist, tracked,
    )


def test_registration_rejects_invalid_part_map(tmp_path, monkeypatch):
    for index, parts in enumerate([
        [], {}, {"census-fixture-alpha": "unknown-part"},
        {"/census-fixture-alpha": "loop"},
        {"census-fixture-alpha/../child": "loop"},
    ]):
        tracked = _registration_tree(
            tmp_path / str(index), monkeypatch,
            parts, {f"census-fixture-alpha/{LIST_NAME}": ""},
        )
        _assert_raises(
            AssertionError, "invalid layer part map",
            _registered_allowlist, tracked,
        )


def test_registration_rejects_absent_layer_map(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    monkeypatch.setitem(globals(), "ALLOWLIST", [])
    registration = f"census-fixture-alpha/{LIST_NAME}"
    path = tmp_path / registration
    path.parent.mkdir()
    path.write_text("", encoding="utf-8")
    missing = tmp_path / "layers.json"
    error = _assert_raises(
        FileNotFoundError, f"[Errno 2] No such file or directory: '{missing}'",
        _registered_allowlist, [registration],
    )
    assert error.filename == str(missing)


def test_registration_comment_does_not_register_path(tmp_path, monkeypatch):
    for index, separator in enumerate(["\f", "\u2028"]):
        tracked = _registration_tree(
            tmp_path / str(index), monkeypatch, {"census-fixture-alpha": "loop"},
            {f"census-fixture-alpha/{LIST_NAME}": (
                "# comment" + separator + "census-fixture-alpha/hidden.py\n"
                "census-fixture-alpha/visible.py\n"
            )},
        )
        assert _registered_allowlist(tracked) == {"census-fixture-alpha/visible.py"}
