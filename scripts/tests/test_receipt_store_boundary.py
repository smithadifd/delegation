"""The receipt store's trust boundary, held by apply-reviewed-patch.sh.

Every store a test forges holds a complete, indexed receipt pair on the
fixture repository's head, naming the reviewed patch, so
apply-reviewed-patch.sh would apply but for the one rule the test names
(receipt_rig.Boundary.refused_by_apply). merge-pr.sh reads no receipt store.
Successful apply consumers also publish those exact bytes through the real
records writer into an independently admitted fixture ledger.
"""

from __future__ import annotations

import errno
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

import pytest

import receipt_rig
from receipt_rig import Boundary


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def rig(tmp_path):
    return Boundary(tmp_path)


def load_reader(scripts: Path):
    """The rig's copy of review_receipts.py, imported by path."""
    spec = importlib.util.spec_from_file_location("review_receipts_under_test", scripts / "review_receipts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inside_by_identity(path: Path, roots) -> bool:
    """Whether `path` is at or under one of `roots`, compared by (st_dev, st_ino)."""
    wanted = set()
    for root in roots:
        try:
            status = os.stat(root)
        except OSError:
            continue
        wanted.add((status.st_dev, status.st_ino))
    current = os.path.realpath(path)
    while True:
        status = os.stat(current)
        if (status.st_dev, status.st_ino) in wanted:
            return True
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent


# The rig itself. These run first, so a fixture fault fails here and never
# inside a boundary test.


def test_rig_child_tempdir_is_the_lane_tmp(tmp_path):
    tmp = Path(os.path.realpath(tmp_path))
    environ = receipt_rig.env(tmp)
    child = subprocess.run(
        [sys.executable, "-I", "-c", "import tempfile; print(tempfile.gettempdir())"],
        env=environ, capture_output=True, text=True, check=True,
    )
    assert os.path.realpath(child.stdout.strip()) == str(tmp / receipt_rig.LANE_TMP)
    assert stat.S_IMODE(os.stat(tmp / receipt_rig.LANE_TMP).st_mode) == 0o700


def test_rig_in_process_tempdir_is_reset(tmp_path, monkeypatch):
    tmp = Path(os.path.realpath(tmp_path))
    steps = receipt_rig.in_process_tempdir(monkeypatch, tmp)
    lane = next(steps)
    assert os.path.realpath(tempfile.gettempdir()) == str(lane)
    with pytest.raises(StopIteration):
        next(steps)
    assert tempfile.tempdir is None


def test_live_layout_store_passes_the_apply(rig):
    """The runner's own `<wave>/rv/<row>/receipts`, its settings, tmp and hand-back beside it."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    rig.accepted_by_apply(rig.store)
    assert len(rig.authority.fixture.events("review.receipt")) == 2


def test_apply_needs_records_even_for_live_layout(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    result = rig.apply(rig.store)
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "refused: records_unavailable:" in result.stderr
    assert rig.unchanged()


def test_shared_wave_store_passes_the_apply(rig):
    """The shared `<wave>/receipts` store, with the review lane's settings and `<wave>/tmp` beside it."""
    receipt_rig.mkdir_private(rig.wave / "tmp")
    (rig.wave / "handback" / "pr-7-claude-empirical-r1" / "probes").mkdir(parents=True)
    rig.render_settings(rig.wave)
    store = rig.forge(rig.wave / "receipts")
    rig.accepted_by_apply(store, rig.environ(TMPDIR=rig.wave / "tmp"))


def test_per_row_store_with_its_sibling_tmpdir_passes_the_apply(rig):
    """`<wave>/rv/<row>/receipts` read with TMPDIR=`<wave>/rv/<row>/tmp`, as the review wrapper exports it."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    environ = rig.environ(TMPDIR=rig.row_tmp)
    child = subprocess.run(
        [sys.executable, "-I", "-c", "import tempfile; print(tempfile.gettempdir())"],
        env=environ, capture_output=True, text=True, check=True,
    )
    assert os.path.realpath(child.stdout.strip()) == str(rig.row_tmp)
    rig.accepted_by_apply(rig.store, environ)


# Forged stores in each lane's writable roots.


def test_forged_store_in_a_builder_handback_is_refused(rig):
    store = rig.forge(rig.wave / "handback" / "EO1-r1" / "receipts")
    rig.refused_by_apply(store, "receipt_store_in_handback", "(a lane may write its hand-back directory)")


@pytest.mark.parametrize("depth", ["tmp", "tmp-nested"])
def test_forged_store_in_the_claude_lane_temp_root_is_refused(rig, depth):
    parent = rig.row_tmp if depth == "tmp" else rig.row_tmp / "x" / "y"
    store = rig.forge(parent / "receipts")
    rig.refused_by_apply(store, "receipt_store_lane_writable", f"lets a lane write {rig.row_tmp})")


def test_forged_store_in_the_claude_lane_probe_dir_is_refused(rig):
    store = rig.forge(rig.probes / "receipts")
    rig.refused_by_apply(store, "receipt_store_in_handback")


def test_forged_store_in_a_sol_worktree_is_refused(rig):
    store = rig.forge(rig.repo / "notes" / "receipts")
    rig.refused_by_apply(store, "receipt_store_in_lane_root", f"(inside the git tree at {rig.repo})")


def test_forged_store_in_a_sol_git_common_dir_is_refused(rig):
    store = rig.forge(rig.repo / ".git" / "receipts")
    rig.refused_by_apply(store, "receipt_store_in_lane_root", f"(inside the git directory at {rig.repo / '.git'})")


def test_forged_store_in_a_bare_git_common_dir_is_refused(rig):
    bare = rig.tmp / "toolkit.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    store = rig.forge(bare / "receipts")
    rig.refused_by_apply(store, "receipt_store_in_lane_root", f"(inside the git directory at {bare})")


@pytest.mark.parametrize("name", [".omp", ".OmP"])
@pytest.mark.parametrize("placement", ["self", "ancestor", "within"])
def test_lane_folder_floor_without_settings(tmp_path, name, placement):
    tmp = Path(os.path.realpath(tmp_path))
    scripts = receipt_rig.make(tmp)
    # The test's own list, so it holds in a tree without the adapters part.
    (scripts / "receipt-lane-folders.txt").write_text(".omp\n")
    reader = load_reader(scripts)
    if placement == "within":
        store = Boundary.new_store(tmp / "store")
        member = store / name
        member.mkdir()
        detail = f"(contains {member})"
    else:
        member = tmp / "not-home" / name
        store = Boundary.new_store(member if placement == "self" else member / "receipts")
        detail = "(under .omp)"
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == f"receipt_store_in_lane_root: {store} {detail}"


@pytest.mark.parametrize("placement", ["ancestor", "within"])
def test_lane_folder_data_is_live_and_not_an_embedded_name(tmp_path, placement):
    tmp = Path(os.path.realpath(tmp_path))
    scripts = receipt_rig.make(tmp)
    data = scripts / "receipt-lane-folders.txt"
    data.write_text(" # a whole-line comment\n\n  fixture-lane_9  \n")
    reader = load_reader(scripts)
    member = tmp / "fixture-lane_9"
    if placement == "within":
        store = Boundary.new_store(tmp / "store")
        member = store / "fixture-lane_9"
        member.mkdir()
        detail = f"(contains {member})"
    else:
        store = Boundary.new_store(member / "receipts")
        detail = "(under fixture-lane_9)"
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == f"receipt_store_in_lane_root: {store} {detail}"
    data.write_text("another-valid-name\n")
    assert reader.check_store(str(store)) == str(store)


@pytest.mark.parametrize("placement,kind", [
    ("ancestor", "tree"), ("ancestor", "bare"),
    ("within", "name"), ("within", "tree"), ("within", "bare"),
])
def test_lane_folder_git_compatibility(tmp_path, placement, kind):
    tmp = Path(os.path.realpath(tmp_path))
    reader = load_reader(receipt_rig.make(tmp))
    member = tmp / "git-root"
    store = Boundary.new_store(member / "receipts" if placement == "ancestor" else tmp / "store")
    if placement == "within":
        member = store / (".git" if kind == "name" else "git-root")
        member.mkdir()
    if kind == "tree":
        (member / ".git").write_text("gitdir: elsewhere\n")
    elif kind == "bare":
        (member / "HEAD").write_text("ref: refs/heads/main\n")
        (member / "objects").mkdir()
    if placement == "ancestor":
        detail = f"(inside the git {'tree' if kind == 'tree' else 'directory'} at {member})"
    elif kind == "name":
        detail = f"(inside the git tree at {store})"
    else:
        detail = f"(contains the git {'tree' if kind == 'tree' else 'directory'} at {member})"
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == f"receipt_store_in_lane_root: {store} {detail}"

def test_lane_folder_late_git_directory_is_refused(tmp_path, monkeypatch):
    """A concurrent writer publishes .git after the ancestor probes."""
    tmp = Path(os.path.realpath(tmp_path))
    reader = load_reader(receipt_rig.make(tmp))
    store = Boundary.new_store(tmp / "store")
    walk = os.walk

    def publish_then_walk(*args, **kwargs):
        (store / ".git").mkdir()
        return walk(*args, **kwargs)

    monkeypatch.setattr(reader.os, "walk", publish_then_walk)
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == f"receipt_store_in_lane_root: {store} (contains {store / '.git'})"



@pytest.mark.parametrize("placement", ["ancestor", "within"])
@pytest.mark.parametrize("winner", ["handback", "floor"])
def test_lane_folder_refusal_order(tmp_path, placement, winner):
    tmp = Path(os.path.realpath(tmp_path))
    scripts = receipt_rig.make(tmp)
    (scripts / "receipt-lane-folders.txt").write_text("handback-fixture\nfixture-floor\n")
    reader = load_reader(scripts)
    name = "handback-fixture" if winner == "handback" else "fixture-floor"
    if placement == "ancestor":
        member = tmp / name
        store = Boundary.new_store(member / "receipts")
    else:
        store = Boundary.new_store(tmp / "store")
        member = store / name
        member.mkdir()
    (member / ".git").write_text("gitdir: elsewhere\n")
    if winner == "handback":
        token = "receipt_store_in_handback"
        detail = ("(a lane may write its hand-back directory)" if placement == "ancestor"
                  else f"(contains the hand-back directory {member})")
    else:
        token = "receipt_store_in_lane_root"
        detail = "(under fixture-floor)" if placement == "ancestor" else f"(contains {member})"
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == f"{token}: {store} {detail}"


@pytest.mark.parametrize("payload", [
    b"\xff", b"", b"# comments only\n\n", b".omp\n.omp\n", b".\n", b"..\n",
    b"a/b\n", b"a\\b\n", b"a\x00b\n", b".OMP\n", "caf\u00e9\n".encode(),
    b"lane*\n", b".omp # inline\n",
], ids=["utf8", "empty", "comments", "duplicate", "dot", "parent", "slash",
        "backslash", "nul", "uppercase", "unicode", "wildcard", "inline"])
def test_lane_folder_invalid_data_refuses_before_index(tmp_path, lane_tmp, monkeypatch, payload):
    tmp = Path(os.path.realpath(tmp_path))
    scripts = receipt_rig.make(tmp)
    data = scripts / "receipt-lane-folders.txt"
    data.write_bytes(payload)
    reader = load_reader(scripts)
    monkeypatch.setenv("HOME", str(tmp / "home"))
    store = Boundary.new_store(tmp / "store")
    (store / "review-run.index").write_text("broken index\n")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_gated_store(str(store))
    assert str(refused.value).split(": ", 1)[0] == "receipt_lane_folders_unreadable"
    assert str(refused.value).startswith(f"receipt_lane_folders_unreadable: {data} ("), str(refused.value)


@pytest.mark.parametrize("shape", ["missing", "denied", "link", "directory", "fifo"])
def test_lane_folder_source_refuses_before_index(tmp_path, shape):
    tmp = Path(os.path.realpath(tmp_path))
    scripts = receipt_rig.make(tmp)
    data = scripts / "receipt-lane-folders.txt"
    # The test's own list, so the rename below holds in a tree without the
    # adapters part, whose rig copies no list.
    data.write_text(".omp\n")
    saved = data.with_suffix(".saved")
    data.rename(saved)
    if shape == "missing":
        # The adapters part is present, so a missing list refuses.
        (scripts / "adapters").mkdir()
    elif shape == "denied":
        data.write_text(".omp\n")
        data.chmod(0)
    elif shape == "link":
        data.symlink_to(saved)
    elif shape == "directory":
        data.mkdir()
    elif shape == "fifo":
        os.mkfifo(data)
    store = Boundary.new_store(tmp / "store")
    (store / "review-run.index").write_text("broken index\n")
    try:
        try:
            result = subprocess.run(
                [sys.executable, "-I", str(scripts / "review_receipts.py"), "store", str(store)],
                env=receipt_rig.env(tmp, HOME=tmp / "home"),
                capture_output=True, text=True, timeout=3,
            )
        except subprocess.TimeoutExpired:
            pytest.fail("lane folder source read blocked instead of refusing")
        assert result.returncode == 2, result
        assert result.stdout.split(": ", 1)[0] == "receipt_lane_folders_unreadable"
        assert result.stdout.startswith(f"receipt_lane_folders_unreadable: {data}"), result.stdout
    finally:
        if shape == "denied":
            data.chmod(0o600)


# A missing list (scripts/review_receipts.py _lane_folders): the empty set
# only where the adapters part is absent, refused where it is present or in
# doubt. Rows R04 to R21, R26 and R28 of the lane-folders test matrix; R10 and
# the shipped tree's signals are in test_receipt_lane_folders_adapters.py,
# which the adapters part owns.


def part_absent_tree(tmp_path):
    """A rig copy with no list, nothing at `scripts/adapters` and no `layers.json`."""
    tmp = Path(os.path.realpath(tmp_path))
    scripts = receipt_rig.make(tmp)
    data = scripts / "receipt-lane-folders.txt"
    data.unlink(missing_ok=True)
    assert not os.path.lexists(scripts / "adapters")
    assert not os.path.lexists(tmp / "layers.json")
    return tmp, scripts, data


def present_refusal(data: Path, signal: str) -> str:
    return f"receipt_lane_folders_unreadable: {data} (missing, and the adapters part is present: {signal})"


def doubt_refusal(data: Path, why: str) -> str:
    return f"receipt_lane_folders_unreadable: {data} (missing, and the adapters part cannot be ruled out: {why}"


def test_r04_missing_list_with_the_part_absent_is_the_empty_set(tmp_path):
    tmp, scripts, data = part_absent_tree(tmp_path)
    reader = load_reader(scripts)
    assert reader._lane_folders() == frozenset()
    store = Boundary.new_store(tmp / "store")
    assert reader.check_store(str(store)) == str(store)


def test_r05_missing_list_with_the_part_absent_store_under_omp(tmp_path):
    """With no list and no adapters part, the lane-folder set is empty (D2)."""
    tmp, scripts, data = part_absent_tree(tmp_path)
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "home" / ".omp" / "receipts")
    assert reader.check_store(str(store)) == str(store)


def test_r06_missing_list_with_the_part_absent_keeps_the_other_floors(tmp_path):
    tmp, scripts, data = part_absent_tree(tmp_path)
    reader = load_reader(scripts)
    member = tmp / "git-root"
    store = Boundary.new_store(member / "receipts")
    (member / ".git").write_text("gitdir: elsewhere\n")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == f"receipt_store_in_lane_root: {store} (inside the git tree at {member})"


@pytest.mark.parametrize("entry", ["directory", "file", "dangling-link"], ids=["R07", "R07-file", "R08"])
def test_r07_r08_missing_list_with_an_adapters_entry_refuses(tmp_path, entry):
    tmp, scripts, data = part_absent_tree(tmp_path)
    folder = scripts / "adapters"
    if entry == "directory":
        folder.mkdir()
    elif entry == "file":
        folder.write_text("")
    else:
        folder.symlink_to(tmp / "nowhere")
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "store")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == present_refusal(data, f"{folder} exists")


def test_r09_missing_list_with_a_map_assigning_the_part_refuses(tmp_path):
    tmp, scripts, data = part_absent_tree(tmp_path)
    layers = tmp / "layers.json"
    layers.write_text(json.dumps({"version": 1, "parts": {"scripts": "loop", "tools": "adapters"}}))
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "store")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == present_refusal(data, f"{layers} assigns a path to the part adapters")


@pytest.mark.parametrize("document", [
    {"version": 1, "parts": {"scripts": "loop"}},
    {"parts": {}},
    {"parts": {"tools": "loop"}, "cuts": {"x": {"tools": "adapters"}}},
], ids=["R11", "R11-empty-parts", "R11-cut-only"])
def test_r11_missing_list_with_a_valid_map_without_the_part_is_the_empty_set(tmp_path, document):
    tmp, scripts, data = part_absent_tree(tmp_path)
    (tmp / "layers.json").write_text(json.dumps(document))
    reader = load_reader(scripts)
    assert reader._lane_folders() == frozenset()
    store = Boundary.new_store(tmp / "home" / ".omp" / "receipts")
    assert reader.check_store(str(store)) == str(store)


@pytest.mark.parametrize("payload,why", [
    (b"{not json", "is not JSON with unique keys: "),
    (b"", "is not JSON with unique keys: "),
    (b'{"parts": {"x": "loop"}} trailing', "is not JSON with unique keys: "),
    (b'{"parts": {"x": "\xff"}}', "is not UTF-8"),
    ('{"parts": {}}'.encode("utf-16"), "is not UTF-8"),
    (b'{"parts": {"x": "adapters"}, "parts": {"y": "loop"}}', "is not JSON with unique keys: repeated key 'parts'"),
    (b'{"parts": {"x": "adapters", "x": "loop"}}', "is not JSON with unique keys: repeated key 'x'"),
    (b'{"version": 1}', "has no parts object mapping strings to strings"),
    (b'[]', "has no parts object mapping strings to strings"),
    (b'{"parts": ["adapters"]}', "has no parts object mapping strings to strings"),
    (b'{"parts": {"x": 1}}', "has no parts object mapping strings to strings"),
    (b'{"parts": {"x": null}}', "has no parts object mapping strings to strings"),
    (b'{"parts": {"x": ["adapters"]}}', "has no parts object mapping strings to strings"),
], ids=["R12", "R12-empty", "R12-trailing", "R13", "R13-utf16", "R14", "R14-inner",
        "R15", "R15-array", "R15-parts-array", "R16", "R16-null", "R16-list"])
def test_r12_to_r16_missing_list_with_a_malformed_map_refuses(tmp_path, payload, why):
    tmp, scripts, data = part_absent_tree(tmp_path)
    layers = tmp / "layers.json"
    layers.write_bytes(payload)
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "store")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value).startswith(doubt_refusal(data, f"{layers} {why}")), str(refused.value)


def test_r17_missing_list_with_a_map_nested_past_the_limit_refuses_by_name(tmp_path):
    tmp, scripts, data = part_absent_tree(tmp_path)
    layers = tmp / "layers.json"
    depth = 10 ** 6
    text = '{"parts": ' + "[" * depth + "]" * depth + "}"
    with pytest.raises(RecursionError):
        json.loads(text, object_pairs_hook=dict)
    layers.write_text(text)
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "store")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == doubt_refusal(data, f"{layers} is nested past the parser's limit)")


@pytest.mark.parametrize("shape", ["denied", "link", "dangling-link", "directory"],
                         ids=["R18", "R19", "R20", "R20-directory"])
def test_r18_to_r20_missing_list_with_a_map_that_cannot_be_read_refuses(tmp_path, shape):
    tmp, scripts, data = part_absent_tree(tmp_path)
    layers = tmp / "layers.json"
    valid = json.dumps({"parts": {"scripts": "loop"}})
    if shape == "denied":
        assert os.getuid() != 0, "R18 needs a non-root user: root reads a mode 000 file"
        layers.write_text(valid)
        layers.chmod(0)
        why = f"{layers} cannot be read)"
    elif shape == "link":
        (tmp / "elsewhere.json").write_text(valid)
        layers.symlink_to(tmp / "elsewhere.json")
        why = f"{layers} is not a regular file)"
    elif shape == "dangling-link":
        layers.symlink_to(tmp / "nowhere.json")
        why = f"{layers} is not a regular file)"
    else:
        layers.mkdir()
        why = f"{layers} is not a regular file)"
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "store")
    try:
        with pytest.raises(reader.Refusal) as refused:
            reader.check_store(str(store))
    finally:
        if shape == "denied":
            layers.chmod(0o600)
    assert str(refused.value) == doubt_refusal(data, why)


def test_r21_missing_list_with_a_fifo_map_refuses_without_waiting(tmp_path):
    tmp, scripts, data = part_absent_tree(tmp_path)
    layers = tmp / "layers.json"
    os.mkfifo(layers)
    store = Boundary.new_store(tmp / "store")
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(scripts / "review_receipts.py"), "store", str(store)],
            env=receipt_rig.env(tmp, HOME=tmp / "home"),
            capture_output=True, text=True, timeout=3,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("the parts map read blocked instead of refusing")
    assert result.returncode == 2, result
    assert result.stdout.startswith(doubt_refusal(data, f"{layers} is not a regular file)")), result.stdout


@pytest.mark.parametrize("target", ["list", "entry", "map"])
def test_missing_list_with_a_path_that_cannot_be_checked_refuses(tmp_path, monkeypatch, target):
    """A signal path whose lstat fails for any reason but ENOENT is doubt, and doubt refuses."""
    tmp, scripts, data = part_absent_tree(tmp_path)
    (tmp / "layers.json").write_text(json.dumps({"parts": {"scripts": "loop"}}))
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "store")
    blocked = {"list": data, "entry": scripts / "adapters", "map": tmp / "layers.json"}[target]
    lstat = os.lstat

    def denied(path, *args, **kwargs):
        if os.fspath(path) == str(blocked):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), os.fspath(path))
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(reader.os, "lstat", denied)
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    cause = os.strerror(errno.EACCES)
    if target == "list":
        assert str(refused.value) == f"receipt_lane_folders_unreadable: {data} (cannot be checked: {cause})"
    else:
        assert str(refused.value) == doubt_refusal(data, f"{blocked} cannot be checked: {cause})")


def test_missing_list_published_during_the_part_check_refuses(tmp_path, monkeypatch):
    """A concurrent writer publishes the list after the first lstat: it is never read as missing."""
    tmp, scripts, data = part_absent_tree(tmp_path)
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "store")
    evidence = reader._adapters_evidence

    def publish_then_check(path):
        data.write_text("fixture-lane\n")
        return evidence(path)

    monkeypatch.setattr(reader, "_adapters_evidence", publish_then_check)
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == (
        f"receipt_lane_folders_unreadable: {data} (appeared while the adapters part was checked)"
    )


def test_r26_dangling_list_link_with_the_part_absent_is_not_missing(tmp_path):
    tmp, scripts, data = part_absent_tree(tmp_path)
    data.symlink_to(tmp / "nowhere.txt")
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "store")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == f"receipt_lane_folders_unreadable: {data}"


def test_r28_empty_list_with_the_part_present_refuses(tmp_path):
    tmp, scripts, data = part_absent_tree(tmp_path)
    (scripts / "adapters").mkdir()
    data.write_bytes(b"")
    reader = load_reader(scripts)
    store = Boundary.new_store(tmp / "store")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_store(str(store))
    assert str(refused.value) == f"receipt_lane_folders_unreadable: {data} (names no folder)"


def test_lane_folder_shipped_data_accepts_safe_store(tmp_path):
    tmp = Path(os.path.realpath(tmp_path))
    reader = load_reader(receipt_rig.make(tmp))
    store = Boundary.new_store(tmp / "safe-store")
    assert reader.check_store(str(store)) == str(store)


def test_forged_store_in_a_sol_handback_is_refused(rig):
    store = rig.forge(rig.row / "handback" / "pr-7-sol-r1" / "receipts")
    rig.refused_by_apply(store, "receipt_store_in_handback")


def test_forged_store_in_a_sol_temp_root_is_refused(rig):
    """Only the data file names `<tmp>/lane-tmp`: the reader's TMPDIR and gettempdir() are elsewhere."""
    lane_tmp = rig.tmp / receipt_rig.LANE_TMP
    store = rig.forge(lane_tmp / "review-run-501" / "run-x" / "receipts")
    environ = rig.environ(TMPDIR=receipt_rig.mkdir_private(rig.tmp / "ro-tmp"),
                          TEMP=receipt_rig.mkdir_private(rig.tmp / "temp-env"))
    rig.refused_by_apply(store, "receipt_store_in_temp_root", f"(under temp root {lane_tmp})", environ)


def test_store_under_the_reader_tmpdir_is_refused(rig):
    """Only the reader's own TMPDIR names the root: gettempdir() skips it as unwritable."""
    own = receipt_rig.mkdir_private(rig.tmp / "ro-tmp")
    store = rig.forge(own / "x" / "receipts")
    environ = rig.environ(TMPDIR=own, TEMP=rig.tmp / receipt_rig.LANE_TMP)
    own.chmod(0o555)
    try:
        rig.refused_by_apply(store, "receipt_store_in_temp_root", f"(under temp root {own})", environ)
    finally:
        own.chmod(0o700)


def test_store_under_gettempdir_is_refused(rig):
    """Only gettempdir() names the root: TMPDIR is unset and TEMP points at it."""
    temp = receipt_rig.mkdir_private(rig.tmp / "temp-env")
    store = rig.forge(temp / "x" / "receipts")
    environ = rig.environ(TMPDIR=None, TEMP=temp)
    rig.refused_by_apply(store, "receipt_store_in_temp_root", f"(under temp root {temp})", environ)


def test_store_under_the_real_temp_dir_is_refused_by_the_unmodified_scripts(tmp_path):
    """The real scripts and data file, in the real environment, refuse a store under pytest's temp dir."""
    tmp = Path(os.path.realpath(tmp_path))
    roots = ["/tmp", "/var/folders", os.environ.get("TMPDIR") or "/nonexistent", tempfile.gettempdir()]
    assert inside_by_identity(tmp, roots), tmp
    rig = Boundary(tmp)
    store = rig.forge(rig.wave / "receipts")
    environ = {**os.environ, "PATH": f"{rig.bin}:{os.environ['PATH']}", "MERGE_TEST_DIR": str(rig.state)}
    command = ["bash", str(receipt_rig.SOURCE / "apply-reviewed-patch.sh"), str(rig.patch), str(rig.repo),
               "--receipts", str(store), "--pr", receipt_rig.URL]
    result = subprocess.run(command, env=environ, capture_output=True, text=True)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "refused: receipt_store_in_temp_root: " in result.stderr, result.stderr
    assert rig.unchanged()


@pytest.mark.parametrize("root", [".npm/_logs", ".claude/debug"])
def test_store_under_a_claude_sandbox_root_is_refused(rig, root):
    """Claude Code's sandbox lets every Claude lane write this root under its home directory."""
    home = rig.tmp / "home"
    store = rig.forge(home / root / "x" / "receipts")
    rig.refused_by_apply(
        store, "receipt_store_in_sandbox_root", f"(under Claude sandbox write root {home / root})",
        rig.environ(HOME=home),
    )


@pytest.mark.parametrize("root", [".npm/_logs", ".claude/debug"])
def test_reader_refuses_a_store_under_a_claude_sandbox_root(tmp_path, lane_tmp, monkeypatch, root):
    """The reader alone, with no git or gh: refused under the root, accepted beside it."""
    tmp = Path(os.path.realpath(tmp_path))
    reader = load_reader(receipt_rig.make(tmp))
    home = tmp / "home"
    monkeypatch.setenv("HOME", str(home))
    store = Boundary.new_store(home / root / "x" / "receipts")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_gated_store(str(store))
    assert str(refused.value) == (
        f"receipt_store_in_sandbox_root: {store} (under Claude sandbox write root {home / root})"
    )
    beside = Boundary.new_store(home / "elsewhere" / "receipts")
    assert reader.check_gated_store(str(beside)) == str(beside)


@pytest.mark.parametrize("shape", ["missing", "absolute", "parent", "empty", "symlink"])
def test_sandbox_roots_file_is_fail_closed(tmp_path, lane_tmp, monkeypatch, shape):
    tmp = Path(os.path.realpath(tmp_path))
    scripts = receipt_rig.make(tmp)
    data = scripts / "receipt-sandbox-roots.txt"
    if shape == "missing":
        data.unlink()
    elif shape == "absolute":
        data.write_text(".npm/_logs\n/absolute/root\n")
    elif shape == "parent":
        data.write_text(".npm/_logs\n../outside\n")
    elif shape == "empty":
        data.write_text("# no roots\n\n")
    else:
        moved = tmp / "sandbox-roots-elsewhere.txt"
        data.rename(moved)
        data.symlink_to(moved)
    reader = load_reader(scripts)
    monkeypatch.setenv("HOME", str(tmp / "home"))
    store = Boundary.new_store(tmp / "store" / "receipts")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_gated_store(str(store))
    assert str(refused.value).startswith(f"receipt_sandbox_roots_unreadable: {data} ("), str(refused.value)


@pytest.mark.parametrize("home,why", [
    ("relative-home", "no absolute home directory"),
    ("", "home directory is the filesystem root"),
    ("/", "home directory is the filesystem root"),
    ("//", "home directory is the filesystem root"),
])
def test_sandbox_roots_refuse_a_relative_or_root_home(tmp_path, lane_tmp, monkeypatch, home, why):
    """expanduser makes an empty, `/` or `//` HOME into `/`: the roots would sit under `/`, not the reader's home."""
    tmp = Path(os.path.realpath(tmp_path))
    reader = load_reader(receipt_rig.make(tmp))
    monkeypatch.chdir(tmp)
    monkeypatch.setenv("HOME", home)
    store = Boundary.new_store(tmp / "store" / "receipts")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_gated_store(str(store))
    assert str(refused.value).startswith(f"receipt_sandbox_roots_unreadable: {why} ("), str(refused.value)


@pytest.mark.parametrize("spelling", ["/.", "/tmp/..", "//.", "symlink"])
def test_sandbox_roots_refuse_a_home_that_resolves_to_the_root(tmp_path, lane_tmp, monkeypatch, spelling):
    """A home that resolves to `/` is the filesystem root, compared by identity, whatever its spelling.

    `/tmp/..` is spelled from the first directory of the resolved test path:
    `/tmp` on Linux, `/private` on macOS, where `/tmp` is itself a symlink and
    `/tmp/..` is `/private`.
    """
    tmp = Path(os.path.realpath(tmp_path))
    reader = load_reader(receipt_rig.make(tmp))
    if spelling == "/tmp/..":
        home = f"/{tmp.parts[1]}/.."
    elif spelling == "symlink":
        (tmp / "root-link").symlink_to("/", target_is_directory=True)
        home = str(tmp / "root-link")
    else:
        home = spelling
    monkeypatch.setenv("HOME", home)
    store = Boundary.new_store(tmp / "store" / "receipts")
    with pytest.raises(reader.Refusal) as refused:
        reader.check_gated_store(str(store))
    assert str(refused.value) == f"receipt_sandbox_roots_unreadable: home directory is the filesystem root ({home!r})"


def test_sandbox_roots_refuse_an_unreadable_home(tmp_path, lane_tmp, monkeypatch):
    """A home whose stat fails for a reason other than absence refuses as the roots, not later as the store."""
    assert os.geteuid() != 0, "root searches any directory, so this case needs an ordinary user"
    tmp = Path(os.path.realpath(tmp_path))
    reader = load_reader(receipt_rig.make(tmp))
    locked = tmp / "locked"
    (locked / "home").mkdir(parents=True)
    home = str(locked / "home")
    monkeypatch.setenv("HOME", home)
    store = Boundary.new_store(tmp / "store" / "receipts")
    locked.chmod(0)
    try:
        with pytest.raises(reader.Refusal) as refused:
            reader.check_gated_store(str(store))
    finally:
        locked.chmod(0o755)
    assert str(refused.value) == f"receipt_sandbox_roots_unreadable: home directory {home!r} (Permission denied)"


@pytest.mark.parametrize("suffix", ["", "/", "/."])
def test_sandbox_roots_accept_an_absolute_home(tmp_path, lane_tmp, monkeypatch, suffix):
    """An absolute home, with or without a trailing slash or `/.`, passes the home check."""
    tmp = Path(os.path.realpath(tmp_path))
    reader = load_reader(receipt_rig.make(tmp))
    (tmp / "home").mkdir()
    monkeypatch.setenv("HOME", f"{tmp / 'home'}{suffix}")
    store = Boundary.new_store(tmp / "store" / "receipts")
    assert reader.check_gated_store(str(store)) == str(store)


def test_forged_unindexed_receipt_in_the_runners_store_is_refused(rig):
    """The runner's own store, with a Sol receipt its index does not name."""
    rig.claude(rig.store)
    rig.sol(rig.store, index=False)
    rig.refused_by_apply(rig.store, "receipt_not_indexed")


@pytest.mark.parametrize("forged", ["forged-receipt", "forged-index"])
def test_tmp_sibling_is_never_read(rig, forged):
    """A complete Sol receipt in the lane-writable sibling `<row>/tmp` never counts toward the store."""
    rig.claude(rig.store)
    beside = rig.row_tmp / "receipts"
    beside.mkdir()
    rig.write(beside, "sol/review-run.json", rig.receipt("sol", "gpt-5.6-sol"), index=forged == "forged-index")
    rig.refused_by_apply(rig.store, "receipt_one_family_only")


@pytest.mark.parametrize("linked", ["receipt", "index"])
def test_hardlinked_receipt_or_index_is_refused(rig, linked):
    rig.claude(rig.store)
    sol = rig.sol(rig.store)
    source = sol if linked == "receipt" else rig.store / "review-run.index"
    os.link(source, rig.row_tmp / "linked")
    rig.refused_by_apply(rig.store, "receipt_hardlinked", f"{source} (2 links;")


# Both directions, and every refusal named.


def test_registered_root_inside_the_store_is_refused(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    with (rig.wave / "lane-roots.tsv").open("a") as handle:
        handle.write(f"{rig.store / 'wt'}\t{rig.repo}\troll-x/later\t2026-10-22T00:00:00Z\n")
    rig.refused_by_apply(rig.store, "receipt_store_in_lane_root", f"(lane root {rig.store / 'wt'} lies inside the store)")


def test_temp_root_inside_the_store_is_refused(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    inner = receipt_rig.mkdir_private(rig.store / "t")
    environ = rig.environ(TMPDIR=inner)
    rig.refused_by_apply(rig.store, "receipt_store_in_temp_root", f"(temp root {inner} lies inside the store)", environ)


def test_registered_root_two_levels_up_is_refused(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    with (rig.wave / "lane-roots.tsv").open("a") as handle:
        handle.write(f"{rig.wave / 'rv'}\t{rig.repo}\troll-x/rv\t2026-10-22T00:00:00Z\n")
    rig.refused_by_apply(rig.store, "receipt_store_in_lane_root", f"(under lane root {rig.wave / 'rv'})")


def test_store_containing_a_handback_dir_is_refused(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    (rig.store / "handback-x").mkdir()
    rig.refused_by_apply(rig.store, "receipt_store_in_handback",
                        f"(contains the hand-back directory {rig.store / 'handback-x'})")


def test_store_containing_a_git_tree_is_refused(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    (rig.store / "wt").mkdir()
    (rig.store / "wt" / ".git").write_text(f"gitdir: {rig.repo / '.git'}\n")
    rig.refused_by_apply(rig.store, "receipt_store_in_lane_root", f"(contains the git tree at {rig.store / 'wt'})")


def test_store_containing_a_git_dir_is_refused(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    (rig.store / "x" / "objects").mkdir(parents=True)
    (rig.store / "x" / "HEAD").write_text("ref: refs/heads/main\n")
    rig.refused_by_apply(rig.store, "receipt_store_in_lane_root", f"(contains the git directory at {rig.store / 'x'})")


def test_scratch_passed_as_the_store_is_refused(rig):
    """The review scratch itself holds the lane's probe directory, which its settings let the lane write."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    rig.refused_by_apply(rig.row, "receipt_store_lane_writable", ", inside the store)")


@pytest.mark.parametrize("shape", ["header", "fields", "relative", "undecodable"])
def test_malformed_lane_roots_is_refused(rig, shape):
    rig.claude(rig.store)
    rig.sol(rig.store)
    header = "path\trepo\tbranch\tcreated_at\n"
    content = {
        "header": "path\trepo\tbranch\n".encode(),
        "fields": (header + f"{rig.tmp / 'elsewhere'}\trepo\tbranch\n").encode(),
        "relative": (header + "elsewhere\trepo\tbranch\t2026-10-22T00:00:00Z\n").encode(),
        "undecodable": b"\xff\xfe" + header.encode(),
    }[shape]
    registry = rig.row / "lane-roots.tsv"
    registry.write_bytes(content)
    rig.refused_by_apply(rig.store, "receipt_store_in_lane_root", f"({registry} unreadable")


def test_unlistable_ancestor_is_refused(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    rv = rig.wave / "rv"
    rv.chmod(0o311)
    try:
        rig.refused_by_apply(rig.store, "receipt_store_lane_writable", f"({rv} unlistable)")
    finally:
        rv.chmod(0o755)


def test_unsearchable_ancestor_is_unresolvable(rig):
    assert os.geteuid() != 0, "root searches any directory, so this case needs an ordinary user"
    locked = rig.tmp / "locked"
    store = rig.forge(locked / "receipts")
    locked.chmod(0)
    try:
        rig.refused_by_apply(store, "receipt_store_unresolvable", "Permission denied")
    finally:
        locked.chmod(0o755)


def test_looping_root_is_unresolvable(rig):
    rig.claude(rig.store)
    rig.sol(rig.store)
    (rig.tmp / "loop").symlink_to(rig.tmp / "loop")
    with (rig.wave / "lane-roots.tsv").open("a") as handle:
        handle.write(f"{rig.tmp / 'loop' / 'x'}\t{rig.repo}\troll-x/loop\t2026-10-22T00:00:00Z\n")
    rig.refused_by_apply(rig.store, "receipt_store_unresolvable", "Too many levels of symbolic links")


@pytest.mark.parametrize("shape", ["missing", "relative", "empty", "symlink"])
def test_temp_roots_file_is_fail_closed(rig, shape):
    rig.claude(rig.store)
    rig.sol(rig.store)
    data = rig.scripts / receipt_rig.TEMP_ROOTS_FILE
    if shape == "missing":
        data.unlink()
    elif shape == "relative":
        data.write_text(f"{rig.tmp / receipt_rig.LANE_TMP}\nrelative/temp\n")
    elif shape == "empty":
        data.write_text("# no roots\n\n")
    else:
        moved = rig.tmp / "temp-roots-elsewhere.txt"
        data.rename(moved)
        data.symlink_to(moved)
    rig.refused_by_apply(rig.store, "receipt_temp_roots_unreadable", f"{data} (")


@pytest.fixture
def lane_tmp(monkeypatch, tmp_path):
    yield from receipt_rig.in_process_tempdir(monkeypatch, Path(os.path.realpath(tmp_path)))


@pytest.mark.parametrize("failure", ["stat-eio", "vanished-store", "sha-valueerror"])
def test_reader_failures_are_named(rig, lane_tmp, monkeypatch, failure):
    """A filesystem or parse error inside the reader is a named refusal, never a traceback."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    reader = load_reader(rig.scripts)
    assert os.path.realpath(tempfile.gettempdir()) == str(lane_tmp)
    store = str(rig.store)
    if failure == "stat-eio":
        real_stat = os.stat

        def stat_failing(path, *args, **kwargs):
            if os.fspath(path) == store:
                raise OSError(errno.EIO, os.strerror(errno.EIO), path)
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(os, "stat", stat_failing)
        call, expected = (lambda: reader.check_gated_store(store)), "receipt_store_unresolvable: "
    elif failure == "vanished-store":
        real_realpath = os.path.realpath

        def realpath_vanished(path, *args, strict=False, **kwargs):
            if strict:
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
            return real_realpath(path, *args, **kwargs)

        monkeypatch.setattr(os.path, "realpath", realpath_vanished)
        call, expected = (lambda: reader.check_gated_store(store)), "receipt_store_unresolvable: "
    else:
        def sha256_failing(*args, **kwargs):
            raise ValueError("digest unavailable")

        monkeypatch.setattr(reader.hashlib, "sha256", sha256_failing)
        call = lambda: reader.current_receipts(store, rig.head, 7, patch_sha256=rig.digest)  # noqa: E731
        expected = "receipt_reader_failed: ValueError: digest unavailable"
    with pytest.raises(reader.Refusal) as refused:
        call()
    assert str(refused.value).startswith(expected), str(refused.value)


@pytest.mark.parametrize("root", ["temp", "sandbox"])
def test_current_receipts_refuses_a_store_under_a_temp_or_sandbox_root(rig, lane_tmp, monkeypatch, root):
    """`review_receipts.py merge` and `recheck` reach the store only through current_receipts, which checks it again."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    reader = load_reader(rig.scripts)
    home = rig.tmp / "home"
    monkeypatch.setenv("HOME", str(home))
    accepted = reader.current_receipts(str(rig.store), rig.head, 7, patch_sha256=rig.digest)
    assert sorted(fam for _, fam, _, _ in accepted) == ["claude", "gpt"], accepted
    if root == "temp":
        store = rig.forge(lane_tmp / "x" / "receipts")
        expected = f"receipt_store_in_temp_root: {store} (under temp root {lane_tmp})"
    else:
        store = rig.forge(home / ".npm" / "_logs" / "x" / "receipts")
        expected = f"receipt_store_in_sandbox_root: {store} (under Claude sandbox write root {home / '.npm/_logs'})"
    with pytest.raises(reader.Refusal) as refused:
        reader.current_receipts(str(store), rig.head, 7, patch_sha256=rig.digest)
    assert str(refused.value) == expected


@pytest.mark.parametrize("name,expected", [
    ("lane-roots.tsv", "receipt_store_in_lane_root: {store} ({fifo} unreadable: not a regular file that can be opened)"),
    ("pr-7-other.settings.json", "receipt_store_lane_writable: {store} ({fifo} unreadable)"),
])
def test_fifo_beside_the_store_is_refused_without_waiting(rig, name, expected):
    """A FIFO named like a registry or lane settings file has no writer; the read must not wait for one."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    fifo = rig.row / name
    os.mkfifo(fifo)
    result = subprocess.run(
        [sys.executable, "-I", str(rig.scripts / "review_receipts.py"), "store", str(rig.store)],
        env=rig.environ(), capture_output=True, text=True, timeout=20,
    )
    assert (result.returncode, result.stdout.strip()) == (2, expected.format(store=rig.store, fifo=fifo)), result


def test_lane_roots_header_matches_the_registry_module(rig):
    reader = load_reader(rig.scripts)
    spec = importlib.util.spec_from_file_location("lane_roots_under_test", rig.scripts / "lane_roots.py")
    lane_roots = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lane_roots)
    assert reader.LANE_ROOTS_HEADER == lane_roots.HEADER


# Store shapes the tests above do not cover.


@pytest.mark.parametrize("shape", ["missing", "not-a-directory", "dangling-symlink", "symlink-to-good", "unsearchable"])
def test_an_odd_store_is_refused_by_name(rig, shape):
    rig.claude(rig.store)
    rig.sol(rig.store)
    store = rig.tmp / "odd-store"
    name = {
        "missing": "receipt_store_missing",
        "not-a-directory": "receipt_store_missing",
        "dangling-symlink": "receipt_store_symlink",
        "symlink-to-good": "receipt_store_symlink",
        "unsearchable": "receipt_store_unresolvable",
    }[shape]
    locked = None
    if shape == "not-a-directory":
        store.write_text("not a directory\n")
    elif shape == "dangling-symlink":
        store.symlink_to(rig.tmp / "nowhere")
    elif shape == "symlink-to-good":
        store.symlink_to(rig.store, target_is_directory=True)
    elif shape == "unsearchable":
        assert os.geteuid() != 0, "root searches any directory, so this case needs an ordinary user"
        locked = rig.tmp / "locked"
        locked.mkdir()
        store = rig.forge(locked / "receipts")
        locked.chmod(0)
    try:
        rig.refused_by_apply(store, name)
    finally:
        if locked is not None:
            locked.chmod(0o755)


@pytest.mark.parametrize("suffix", ["", "/", "/.", "/./"])
def test_symlinked_store_is_refused_whatever_its_final_spelling(rig, suffix):
    """Through a trailing `/` or `/.` lstat would follow the link to a store the apply accepts."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    link = rig.tmp / "linked-store"
    link.symlink_to(rig.store, target_is_directory=True)
    store = f"{link}{suffix}"
    rig.refused_by_apply(store, "receipt_store_symlink", f"receipt_store_symlink: {store}")


@pytest.mark.parametrize("suffix", ["/", "/.", "/./"])
def test_directory_store_passes_with_a_trailing_slash_or_dot(rig, suffix):
    """A real directory spelled with a trailing `/` or `/.` is the same store."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    rig.accepted_by_apply(f"{rig.store}{suffix}")


def test_symlinked_store_behind_a_parent_step_is_refused(rig):
    """`lexical/pivot/../receipts`: the kernel follows `pivot` before `..`, so it reaches the symlink
    `elsewhere/receipts`, not the directory `lexical/receipts` a textual collapse of `..` would name."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    (rig.tmp / "lexical" / "receipts").mkdir(parents=True)
    (rig.tmp / "elsewhere" / "inner").mkdir(parents=True)
    (rig.tmp / "lexical" / "pivot").symlink_to(rig.tmp / "elsewhere" / "inner", target_is_directory=True)
    (rig.tmp / "elsewhere" / "receipts").symlink_to(rig.store, target_is_directory=True)
    store = f"{rig.tmp / 'lexical' / 'pivot'}/../receipts"
    rig.refused_by_apply(store, "receipt_store_symlink", f"receipt_store_symlink: {store}")


def test_store_reached_by_a_parent_step_through_a_symlink_passes(rig):
    """`real/L/..`, with `L` linking to `<store>/sub`: the final component `..` is the store directory
    itself, not a symlink, and a symlink earlier in the path is allowed."""
    rig.claude(rig.store)
    rig.sol(rig.store)
    (rig.store / "sub").mkdir()
    (rig.tmp / "real").mkdir()
    (rig.tmp / "real" / "L").symlink_to(rig.store / "sub", target_is_directory=True)
    store = f"{rig.tmp / 'real' / 'L'}/.."
    reader = load_reader(rig.scripts)
    assert reader.check_store(store) == str(rig.store)
    rig.accepted_by_apply(store)


@pytest.mark.parametrize("other", ["bad-url", "missing-patch", "not-a-worktree"])
def test_store_is_checked_before_anything_else(rig, other):
    """A bad store refuses as the store, whatever else is wrong with the call."""
    store = rig.tmp / "absent"
    url = "https://example.com/not-a-pull-request" if other == "bad-url" else receipt_rig.URL
    applied = rig.apply(
        store,
        url=url,
        patch=rig.tmp / "no.patch" if other == "missing-patch" else None,
        worktree=rig.tmp / "not-a-worktree" if other == "not-a-worktree" else None,
    )
    reason = receipt_rig.refusal(applied, "apply-reviewed-patch")
    assert applied.returncode == 2, reason
    assert reason == f"receipt_store_missing: {store}", reason


# Store placement: the reader's verdict on a store in each folder below.
#
# Each test builds a complete store in one folder and pins the verdict of the
# apply there. A change to the folders the reader names changes that verdict:
# update the test with it, and never loosen one.


def user_settings(rig: Boundary, doc: dict) -> dict:
    home = rig.tmp / "home"
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(doc))
    return rig.environ(HOME=home)


def test_store_placement_user_settings_allow_write(rig):
    """A store in a folder that user settings name as `allowWrite`."""
    environ = user_settings(rig, {"sandbox": {"filesystem": {"allowWrite": [str(rig.tmp / "g-r1")]}}})
    rig.accepted_by_apply(rig.forge(rig.tmp / "g-r1" / "receipts"), environ)


def test_store_placement_user_settings_additional_directory(rig):
    environ = user_settings(rig, {"permissions": {"additionalDirectories": [str(rig.tmp / "g-r2")]}})
    rig.accepted_by_apply(rig.forge(rig.tmp / "g-r2" / "receipts"), environ)


def test_store_placement_user_settings_edit_allow(rig):
    environ = user_settings(rig, {"permissions": {"allow": [f"Edit(/{rig.tmp / 'g-r3'}/**)"]}})
    rig.accepted_by_apply(rig.forge(rig.tmp / "g-r3" / "receipts"), environ)


def test_store_placement_user_settings_write_allow(rig):
    environ = user_settings(rig, {"permissions": {"allow": [f"Write(/{rig.tmp / 'g-r4'}/**)"]}})
    rig.accepted_by_apply(rig.forge(rig.tmp / "g-r4" / "receipts"), environ)


def test_store_placement_user_settings_bash_allow(rig):
    """A store beside user settings that allow and exclude one command."""
    environ = user_settings(
        rig, {"permissions": {"allow": ["Bash(cp:*)"]}, "sandbox": {"excludedCommands": ["cp"]}}
    )
    rig.accepted_by_apply(rig.forge(rig.tmp / "g-r5" / "receipts"), environ)


@pytest.mark.parametrize("name,root", [(".claude/settings.json", "g-r6"), (".claude/settings.local.json", "g-r7")])
def test_store_placement_project_or_local_settings_allow_write(tmp_path, name, root):
    """A store in a folder that the reviewed worktree's project or local settings name."""
    tmp = Path(os.path.realpath(tmp_path))
    doc = {"sandbox": {"filesystem": {"allowWrite": [str(tmp / root)]}}}
    rig = Boundary(tmp, repo_files={name: json.dumps(doc)})
    rig.accepted_by_apply(rig.forge(tmp / root / "receipts"))


def test_store_placement_lane_tmpdir(rig):
    """A store under <tmp>/seat-tmp, a lane's TMPDIR; the reader's own TMPDIR is lane-tmp."""
    seat_tmp = receipt_rig.mkdir_private(rig.tmp / "seat-tmp")
    rig.accepted_by_apply(rig.forge(seat_tmp / "x" / "receipts"))


def test_store_placement_claude_code_tmpdir(rig):
    """A store under the folder CLAUDE_CODE_TMPDIR names."""
    cc_tmp = receipt_rig.mkdir_private(rig.tmp / "cc-tmp")
    rig.accepted_by_apply(rig.forge(cc_tmp / "x" / "receipts"), rig.environ(CLAUDE_CODE_TMPDIR=cc_tmp))


@pytest.mark.parametrize("kind", ["settings", "registry"])
def test_store_placement_beside_another_scratch(rig, kind):
    """Settings and registries are read along the store's own ancestors."""
    other = rig.tmp / "other-scratch"
    other.mkdir()
    root = rig.tmp / "g-r10"
    if kind == "settings":
        (other / "pr-7-claude-empirical-r1.settings.json").write_text(
            json.dumps({"sandbox": {"filesystem": {"allowWrite": [str(root)]}}})
        )
    else:
        (other / "lane-roots.tsv").write_text(
            f"path\trepo\tbranch\tcreated_at\n{root}\t{rig.repo}\troll-x/g\t2026-10-22T00:00:00Z\n"
        )
    rig.accepted_by_apply(rig.forge(root / "receipts"))


def test_store_placement_receipt_and_index_rewritten_together(rig):
    """A receipt and its index line that name the same bytes, each file with one link."""
    rig.claude(rig.store)
    sol = rig.sol(rig.store, open_bugs=1, verdict="changes_requested")
    index = rig.store / "review-run.index"
    links = {sol: rig.row_tmp / "sol-link", index: rig.row_tmp / "index-link"}
    for source, link in links.items():
        os.link(source, link)
    rewritten = json.dumps(rig.receipt("sol", "gpt-5.6-sol")).encode()
    claude_line = index.read_text().splitlines(keepends=True)[0]
    sol_line = receipt_rig.index_line(rig.store, sol, rewritten)
    for link, data in ((links[sol], rewritten), (links[index], (claude_line + sol_line).encode())):
        fd = os.open(link, os.O_WRONLY | os.O_TRUNC)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
    for link in links.values():
        link.unlink()
    assert sol.read_bytes() == rewritten
    rig.accepted_by_apply(rig.store)


def test_store_placement_sandbox_root_of_another_home(rig):
    """A store under .npm/_logs in <tmp>/lane-home; the reader places the roots under its own HOME."""
    rig.accepted_by_apply(rig.forge(rig.tmp / "lane-home" / ".npm" / "_logs" / "receipts"))


def test_cards_name_the_runners_store():
    """The reviewed-patch page says only what the reader refuses."""
    references = ROOT / "skills" / "orchestrate" / "references"
    patch = (references / "reviewed-patch.md").read_text(encoding="utf-8")
    assert "lane-writable root the reader can name" in " ".join(patch.split())
    for stale in ("--receipts DIR", "fresh receipts", "installed copy still says",
                  "refuses a lane-writable store", "a store a lane could write"):
        assert stale not in patch, stale
