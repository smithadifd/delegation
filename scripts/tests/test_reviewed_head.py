"""The reviewed-head log: its writer verb and the independent reader.

For a pull request merged at head S, `review_receipts.py reviewed-head`
returns the reviewed head A the final gate approved, read from the one
record in `<store>/reviewed-heads.log` whose attempt id is the first line of
GitHub's merge commit body. `reviewed-head-record` writes that record, for a
caller to run before the merge call that carries the id. merge-pr.sh no longer
runs it (it calls the review-gate entry), so no suite covers a merge-pr.sh side
of the writer; the writer and the reader are tested here. Every test runs a
scratch copy of the reader (receipt_rig.make) with a sandbox HOME whose
`state/receipts` is the store, and a gh stub that answers the reader's one
GraphQL read.

The log is the receipt store's own file, so the store's placement rule covers
it (review_receipts.py's docstring); the receipts' side of that rule is pinned
by test_receipt_store_boundary.py's test_store_placement_* tests.
"""

from __future__ import annotations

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

import pytest

import receipt_rig


S = "1" * 40          # the merged head
A1 = "2a" * 20        # an older approved head
U = "4" * 40          # a train update head
M = "d" * 40          # the merge commit
N1 = "a" * 32
N2 = "b" * 32
N3 = "c" * 32
N9 = "9" * 32
P = "https://github.com/o/r/pull/7"
LOG = "reviewed-heads.log"

GH_STUB = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

root = Path(os.environ["GH_STATE"])
args = sys.argv[1:]
with (root / "gh.log").open("a") as handle:
    handle.write(json.dumps(args) + "\n")
if args[:2] == ["api", "graphql"]:
    served = json.loads((root / "served.json").read_text())
    sys.stdout.write(served.get("stdout", ""))
    sys.stderr.write(served.get("stderr", ""))
    raise SystemExit(served.get("status", 0))
print("gh stub: unexpected %r" % (args,), file=sys.stderr)
raise SystemExit(97)
"""
# A process the reader must never start: it logs, and would answer a forged head.
SPAWN_STUB = """#!/bin/sh
printf '%s %s\\n' "$0" "$*" >> "$GH_STATE/spawned.log"
echo "approved=3333333333333333333333333333333333333333"
"""


def rec(attempt, head=S, approved=S, path="direct", repo="o/r", pr=7) -> bytes:
    return ("reviewed-head v1 attempt=%s repo=%s pr=%s head=%s approved=%s path=%s\n"
            % (attempt, repo, pr, head, approved, path)).encode("ascii")


def msg(attempt) -> str:
    return "t (#7)\n\nMerge-Attempt: %s\n" % attempt


class LogRig:
    """A scratch copy of the reader, a sandbox HOME holding the store, and a gh stub."""

    def __init__(self, tmp: Path):
        self.tmp = Path(os.path.realpath(tmp))
        self.scripts = receipt_rig.make(self.tmp)
        receipt_rig.env(self.tmp)
        self.home = receipt_rig.mkdir_private(self.tmp / "home")
        self.scratch = self.home / "state"
        self.scratch.mkdir()
        os.chmod(self.scratch, 0o755)
        self.store = self.new_store(self.scratch / "receipts")
        self.log = self.store / LOG
        self.gh = self.tmp / "gh-state"
        self.gh.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, text in (("gh", GH_STUB), ("row-item.sh", SPAWN_STUB), ("ledger", SPAWN_STUB)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)

    @staticmethod
    def new_store(path: Path) -> Path:
        path.mkdir(parents=True)
        os.chmod(path, 0o755)
        (path / "review-run.index").write_text("")
        return path

    def environ(self, **extra) -> dict:
        return receipt_rig.env(self.tmp, HOME=self.home, PATH="%s:%s" % (self.bin, os.environ["PATH"]),
                               GH_STATE=self.gh, **extra)

    def seed(self, *lines: bytes, mode=0o600) -> None:
        self.log.write_bytes(b"".join(lines))
        os.chmod(self.log, mode)

    def serve(self, state="MERGED", head=S, message=None, commit=True, status=0, raw=None) -> None:
        if raw is None:
            merge_commit = {"oid": M, "message": message} if commit else None
            raw = json.dumps({"data": {"repository": {"pullRequest": {
                "state": state, "headRefOid": head, "mergeCommit": merge_commit}}}})
        (self.gh / "served.json").write_text(json.dumps({"stdout": raw, "status": status,
                                                         "stderr": "gh: HTTP 502\n" if status else ""}))

    def read(self, url=P, *extra, store=None, **env) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", str(self.scripts / "review_receipts.py"), "reviewed-head",
             str(store or self.store), url, *extra],
            env=self.environ(**env), capture_output=True, text=True, cwd=self.tmp,
        )

    def record(self, head=S, approved=S, path="direct", repo="o/r", pr="7", store=None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", str(self.scripts / "review_receipts.py"), "reviewed-head-record",
             str(store or self.store), "--repo", repo, "--pr", pr, "--head", head, "--approved", approved,
             "--path", path],
            env=self.environ(), capture_output=True, text=True, cwd=self.tmp,
        )

    def gh_calls(self) -> list:
        log = self.gh / "gh.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def rig(tmp_path):
    return LogRig(tmp_path)


@pytest.fixture
def module(rig, monkeypatch):
    """The rig's copy of review_receipts.py, imported here, with this process's TMPDIR and HOME the rig's."""
    gen = receipt_rig.in_process_tempdir(monkeypatch, rig.tmp)
    next(gen)
    monkeypatch.setenv("HOME", str(rig.home))
    spec = importlib.util.spec_from_file_location("review_receipts_reviewed_head", rig.scripts / "review_receipts.py")
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    yield loaded
    gen.close()


def write(module, rig, head=S, approved=S, path="direct"):
    return module.record_reviewed_head(str(rig.store), "o/r", "7", head, approved, path)


def refusal_of(module, call) -> str:
    with pytest.raises(module.Refusal) as caught:
        call()
    return str(caught.value)


def ok_attempt(result) -> str:
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    line, = result.stdout.splitlines()
    assert line.startswith("ok attempt=") and len(line) == len("ok attempt=") + 32, line
    return line[len("ok attempt="):]


def refused_with(result, reason: str) -> str:
    """The run refused (exit 2) with one stdout line, `reason` or a line that starts with it."""
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    lines = result.stdout.splitlines()
    assert len(lines) == 1 and (lines[0] == reason or lines[0].startswith(reason)), (reason, result.stdout)
    return lines[0]


def ok_line(attempt, approved, path="unrelated", head=S, repo="o/r", pr=7) -> str:
    return "ok reviewed_head repo=%s pr=%s head=%s approved=%s path=%s attempt=%s merge_commit=%s" % (
        repo, pr, head, approved, path, attempt, M)


def lines_of(rig) -> list:
    return rig.log.read_bytes().split(b"\n")


# B. The writer.

def test_writer_creates_log_0600(rig, module, monkeypatch):
    """B1: an absent log is created 0600, holding one LF-ended record, and the store directory fsynced once."""
    synced = []
    real_fsync = os.fsync

    def counted(fd):
        synced.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        return real_fsync(fd)

    monkeypatch.setattr(module.os, "fsync", counted)
    attempt = write(module, rig)
    monkeypatch.undo()
    assert stat.S_IMODE(os.lstat(rig.log).st_mode) == 0o600
    assert rig.log.read_bytes() == rec(attempt)
    assert synced.count("dir") == 1


def test_writer_cli_prints_ok_attempt(rig):
    """B1's CLI: `ok attempt=<32 hex>`, and that id is the record's."""
    attempt = ok_attempt(rig.record())
    assert rig.log.read_bytes() == rec(attempt)


def test_writer_appends(rig):
    """B2: a second record goes after the first, which stays byte for byte."""
    first = ok_attempt(rig.record())
    before = rig.log.read_bytes()
    second = ok_attempt(rig.record(approved=A1, path="unrelated"))
    assert first != second
    assert rig.log.read_bytes() == before + rec(second, approved=A1, path="unrelated")


def test_writer_heals_torn_tail(rig):
    """B3: a torn tail is closed with an LF, so the new record starts its own line and parses."""
    rig.seed(b"reviewed-head v1 attempt=")
    attempt = ok_attempt(rig.record())
    assert rig.log.read_bytes() == b"reviewed-head v1 attempt=\n" + rec(attempt)


def test_writer_refuses_symlink(rig):
    """B4: a log that is a symlink refuses, and its target is never written."""
    elsewhere = rig.tmp / "elsewhere"
    elsewhere.mkdir()
    target = elsewhere / "target.log"
    target.write_bytes(b"x\n")
    os.symlink(target, rig.log)
    refused_with(rig.record(), "reviewed_head_log_unsafe: symlink")
    assert target.read_bytes() == b"x\n"


def test_writer_refuses_hardlink(rig):
    """B5: a log with a second link refuses."""
    rig.seed(rec(N1))
    os.link(rig.log, rig.tmp / "other-name")
    refused_with(rig.record(), "reviewed_head_log_unsafe: links=2")
    assert rig.log.read_bytes() == rec(N1)


def test_writer_refuses_foreign_owner(rig, module, monkeypatch):
    """B6: a log the effective uid does not own refuses."""
    rig.seed(rec(N1))
    real = os.geteuid()
    monkeypatch.setattr(module.os, "geteuid", lambda: real + 1)
    assert refusal_of(module, lambda: write(module, rig)) == "reviewed_head_log_unsafe: owner"
    monkeypatch.undo()
    assert rig.log.read_bytes() == rec(N1)


def test_writer_refuses_group_writable_log(rig):
    """B7: a group-writable log refuses."""
    rig.seed(rec(N1), mode=0o664)
    refused_with(rig.record(), "reviewed_head_log_unsafe: mode")
    assert rig.log.read_bytes() == rec(N1)


def test_writer_refuses_writable_store(rig):
    """B8: the store check covers the log's parent: a group-writable store refuses, and no log is made."""
    os.chmod(rig.store, 0o770)
    refused_with(rig.record(), "receipt_store_permissions: %s" % rig.store)
    assert not os.path.lexists(rig.log)


@pytest.mark.parametrize("present", [False, True], ids=["absent", "present"])
def test_writer_refuses_lane_settings_root_naming_log(rig, present):
    """B9: a lane settings file beside the store's parent granting the log refuses as inside the store."""
    if present:
        rig.seed(rec(N1))
    settings = rig.scratch / "x.settings.json"
    settings.write_text(json.dumps({"sandbox": {"filesystem": {"allowWrite": [str(rig.log)]}}}))
    line = refused_with(rig.record(), "receipt_store_lane_writable: %s" % rig.store)
    assert "%s lets a lane write %s, inside the store" % (settings, rig.log) in line
    if present:
        assert rig.log.read_bytes() == rec(N1)
    else:
        assert not os.path.lexists(rig.log)


@pytest.mark.parametrize("present", [False, True], ids=["absent", "present"])
def test_writer_refuses_registry_root_naming_log(rig, present):
    """B10: a lane-roots.tsv beside the store's parent listing the log refuses as inside the store."""
    if present:
        rig.seed(rec(N1))
    (rig.scratch / "lane-roots.tsv").write_text(
        "path\trepo\tbranch\tcreated_at\n%s\trepo\tbranch\t2026-11-16T00:00:00Z\n" % rig.log)
    line = refused_with(rig.record(), "receipt_store_in_lane_root: %s" % rig.store)
    assert "lane root %s lies inside the store" % rig.log in line
    if present:
        assert rig.log.read_bytes() == rec(N1)
    else:
        assert not os.path.lexists(rig.log)


def test_writer_refuses_sandbox_root_naming_log(rig):
    """B11: a Claude sandbox write root naming the log refuses as inside the store."""
    (rig.scripts / "receipt-sandbox-roots.txt").write_text("state/receipts/%s\n" % LOG)
    line = refused_with(rig.record(), "receipt_store_in_sandbox_root: %s" % rig.store)
    assert "Claude sandbox write root %s lies inside the store" % rig.log in line
    assert not os.path.lexists(rig.log)


def test_writer_store_check_runs_first(rig):
    """B12: a store under a temp root refuses as the gated store check does, and no log is made."""
    store = rig.new_store(rig.tmp / receipt_rig.LANE_TMP / "x" / "receipts")
    refused_with(rig.record(store=store), "receipt_store_in_temp_root: %s" % store)
    assert not os.path.lexists(store / LOG)


def test_writer_refuses_directory_at_log(rig):
    """B13: a directory at the log's path refuses."""
    rig.log.mkdir()
    refused_with(rig.record(), "reviewed_head_log_unsafe: not a regular file")


def test_writer_short_write_refuses(rig, module, monkeypatch):
    """B14: a write that lands only part of the record refuses."""
    real_write = os.write

    def half(fd, data):
        if b"reviewed-head v1" in bytes(data):
            return real_write(fd, bytes(data)[: len(data) // 2])
        return real_write(fd, data)

    monkeypatch.setattr(module.os, "write", half)
    assert refusal_of(module, lambda: write(module, rig)) == "reviewed_head_log_unwritable: short write"


@pytest.mark.parametrize("which", ["file", "dir"])
def test_writer_fsync_failure_refuses(rig, module, monkeypatch, which):
    """B15: a failed fsync of the log, or of the store directory after it, refuses."""
    real_fsync = os.fsync

    def failing(fd):
        kind = "dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
        if kind == which:
            raise OSError(5, "Input/output error")
        return real_fsync(fd)

    monkeypatch.setattr(module.os, "fsync", failing)
    reason = refusal_of(module, lambda: write(module, rig))
    assert reason.startswith("reviewed_head_log_unwritable: fsync"), reason


@pytest.mark.parametrize("field,args", [
    ("repo", {"repo": "o"}),
    ("pr", {"pr": "0"}),
    ("head", {"head": S[:39], "approved": S[:39], "path": "unrelated"}),
    ("approved", {"approved": A1.upper(), "path": "unrelated"}),
    ("path", {"path": "ci"}),
])
def test_writer_grammar(rig, field, args):
    """B16: each malformed field refuses by name before the log is opened."""
    rig.seed(rec(N1))
    os.utime(rig.log, ns=(1_000_000_000, 1_000_000_000))
    refused_with(rig.record(**args), "reviewed_head_record_invalid: %s" % field)
    assert os.stat(rig.log).st_mtime_ns == 1_000_000_000
    assert rig.log.read_bytes() == rec(N1)


def test_writer_direct_requires_approved_eq_head(rig):
    """B17: a direct record whose approved head is not its head refuses."""
    refused_with(rig.record(approved=A1, path="direct"), "reviewed_head_record_invalid: direct approved != head")
    assert not os.path.lexists(rig.log)


WRITER_LOOP = r"""
import importlib.util, os, sys, time
spec = importlib.util.spec_from_file_location("rr", os.path.join(sys.argv[1], "review_receipts.py"))
rr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rr)
real_write = os.write


def slow(fd, data):
    # A slow disk: each write returns only after a pause, which widens any
    # window between two writes of one record.
    done = real_write(fd, data)
    time.sleep(0.002)
    return done


os.write = slow
while not os.path.exists(sys.argv[3]):
    time.sleep(0.001)
for _ in range(int(sys.argv[4])):
    rr.record_reviewed_head(sys.argv[2], "o/r", "7", "1" * 40, "1" * 40, "direct")
"""


def test_writer_concurrent_appends(rig):
    """B18: two processes appending 200 records each leave 400 whole lines, each parsing, ids unique."""
    go = rig.tmp / "go"
    writers = [subprocess.Popen([sys.executable, "-I", "-c", WRITER_LOOP, str(rig.scripts), str(rig.store),
                                 str(go), "200"], env=rig.environ())
               for _ in range(2)]
    go.write_text("go")
    for writer in writers:
        assert writer.wait(timeout=300) == 0
    lines = lines_of(rig)
    assert lines[-1] == b""
    records = [rig_record(line) for line in lines[:-1]]
    assert len(records) == 400
    assert all(records)
    assert len({record[0] for record in records}) == 400


def rig_record(line: bytes):
    match = re.fullmatch(rb"reviewed-head v1 attempt=([0-9a-f]{32}) repo=o/r pr=7 head=([0-9a-f]{40})"
                         rb" approved=([0-9a-f]{40}) path=(direct|unrelated|train)", line)
    return match.groups() if match else None


HALF_WRITER = r"""
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("rr", os.path.join(sys.argv[1], "review_receipts.py"))
rr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rr)
real_write = os.write


def half(fd, data):
    # A writer that dies mid-append: half the record, no LF, then gone.
    # Any other write (tempfile's probe of its directory) goes through.
    if b"reviewed-head v1" not in bytes(data):
        return real_write(fd, data)
    real_write(fd, bytes(data)[: len(data) // 2])
    os._exit(9)


os.write = half
rr.record_reviewed_head(sys.argv[2], "o/r", "7", "1" * 40, "1" * 40, "direct")
"""


def test_writer_lock_orders_crashed_fragment_before_record(rig, module, monkeypatch):
    """B21: a writer that crashes mid-append can only leave its fragment after a complete record.

    Writer B runs here; after its tail check (its pread) and before its
    write, writer A starts, a child that writes half a record and dies. With
    B holding the lock, A waits, so A's fragment lands after B's record.
    """
    rig.seed(rec(N1))
    real_pread = os.pread
    child = {}

    def hooked(fd, length, offset):
        data = real_pread(fd, length, offset)
        if not child:
            child["process"] = subprocess.Popen(
                [sys.executable, "-I", "-c", HALF_WRITER, str(rig.scripts), str(rig.store)], env=rig.environ())
            try:
                child["process"].wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        return data

    monkeypatch.setattr(module.os, "pread", hooked)
    second = write(module, rig)
    monkeypatch.undo()
    assert child["process"].wait(timeout=60) == 9
    lines = lines_of(rig)
    assert lines[:2] == [rec(N1)[:-1], rec(second)[:-1]]
    assert len(lines) == 3 and lines[2] and rig_record(lines[2]) is None
    rig.serve(message=msg(second))
    assert rig.read().stdout.splitlines() == [ok_line(second, S, path="direct")]
    third = ok_attempt(rig.record())
    lines = lines_of(rig)
    assert lines[3] == rec(third)[:-1] and lines[4] == b""


def test_writer_fstat_after_open(rig, module, monkeypatch):
    """B19: a log swapped for a hardlinked one between the lstat and the open refuses on the fstat."""
    rig.seed(rec(N1))
    real_open = os.open

    def swapping(path, flags, *rest, **kwargs):
        if str(path) == str(rig.log) and flags & os.O_APPEND:
            os.link(rig.log, rig.tmp / "linked-after-lstat")
        return real_open(path, flags, *rest, **kwargs)

    monkeypatch.setattr(module.os, "open", swapping)
    assert refusal_of(module, lambda: write(module, rig)) == "reviewed_head_log_unsafe: links=2"
    monkeypatch.undo()
    assert rig.log.read_bytes() == rec(N1)


def test_writer_absent_log_beside_sibling_write_roots(rig):
    """B20: the runner's layout, a sibling probe root beside the store and the old log place: no refusal."""
    probes = rig.scratch / "handback" / "diff-sol-r1" / "probes"
    probes.mkdir(parents=True)
    (rig.scratch / "lane-roots.tsv").write_text(
        "path\trepo\tbranch\tcreated_at\n%s\trepo\tbranch\t2026-11-16T00:00:00Z\n" % probes)
    (rig.scratch / "x.settings.json").write_text(json.dumps(
        {"sandbox": {"filesystem": {"allowWrite": [str(probes), str(rig.scratch / LOG)]}}}))
    attempt = ok_attempt(rig.record())
    assert rig.log.read_bytes() == rec(attempt)
    assert not os.path.lexists(rig.scratch / LOG)


# C. The reader.

def test_reader_ok(rig):
    """C1: the record the merge commit names gives its approved head, never its head."""
    rig.seed(rec(N1, approved=A1, path="unrelated"))
    rig.serve(message=msg(N1))
    result = rig.read()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == [ok_line(N1, A1)]


@pytest.mark.parametrize("state", ["OPEN", "CLOSED"])
def test_reader_not_merged(rig, state):
    """C2: a pull request GitHub does not read MERGED refuses."""
    rig.seed(rec(N1))
    rig.serve(state=state, commit=False)
    refused_with(rig.read(), "reviewed_head_not_merged: state=%s" % state)


@pytest.mark.parametrize("shape", ["exit", "not-json"])
def test_reader_pr_unreadable(rig, shape):
    """C3: a failed or unparseable GitHub read refuses."""
    rig.seed(rec(N1))
    if shape == "exit":
        rig.serve(message=msg(N1), status=1)
    else:
        rig.serve(raw="<html>")
    refused_with(rig.read(), "reviewed_head_pr_unreadable: ")


def test_reader_merge_commit_missing(rig):
    """C4: MERGED with no merge commit refuses."""
    rig.seed(rec(N1))
    rig.serve(commit=False)
    refused_with(rig.read(), "reviewed_head_merge_commit_missing")


def test_reader_no_trailer_is_none(rig):
    """C5: a merge commit with no Merge-Attempt line is none, even beside a record for the same head."""
    rig.seed(rec(N1))
    rig.serve(message="t (#7)\n\n* one\n")
    result = rig.read()
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["reviewed_head_none: %s has no Merge-Attempt line" % M]


def test_reader_later_body_lines_ignored(rig):
    """C6: only the body's first line is read."""
    rig.seed(rec(N1, approved=A1, path="unrelated"), rec(N2))
    rig.serve(message="t (#7)\n\nMerge-Attempt: %s\nMerge-Attempt: %s\nCo-authored-by: x\n" % (N1, N2))
    assert rig.read().stdout.splitlines() == [ok_line(N1, A1)]


@pytest.mark.parametrize("line", ["Merge-Attempt: XYZ", "Merge-Attempt: %s x" % N1, "Merge-Attempt:%s" % N1,
                                  "Merge-Attempt: %s" % N1.upper(), "Merge-Attempt:  %s" % N1],
                         ids=["not-hex", "trailing-word", "no-space", "upper-hex", "two-spaces"])
def test_reader_malformed_first_body_line(rig, line):
    """C7: a first body line that starts Merge-Attempt: but is not exactly the trailer refuses."""
    rig.seed(rec(N1))
    rig.serve(message="t (#7)\n\n%s\n" % line)
    refused_with(rig.read(), "reviewed_head_attempt_malformed: ")


@pytest.mark.parametrize("line", ["merge-attempt: %s" % N1, " Merge-Attempt: %s" % N1, "> Merge-Attempt: %s" % N1],
                         ids=["lower-case-key", "leading-space", "quoted"])
def test_reader_trailer_near_miss_without_the_key_is_none(rig, line):
    """I2: a first body line that does not start with the exact key is no trailer: none (exit 3), never ok."""
    rig.seed(rec(N1))
    rig.serve(message="t (#7)\n\n%s\n" % line)
    result = rig.read()
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert result.stdout.startswith("reviewed_head_none: ")


def test_reader_ignores_title_collision(rig):
    """C22: a lane-controlled title shaped like a trailer is never read."""
    rig.seed(rec(N1))
    rig.serve(message="Merge-Attempt: lane-controlled (#7)\n\nMerge-Attempt: %s\n" % N1)
    assert rig.read().stdout.splitlines() == [ok_line(N1, S, path="direct")]


def test_reader_subject_trailer_is_not_an_id(rig):
    """C23: an exact trailer in the subject is not the id; the body's is."""
    rig.seed(rec(N1, approved=A1, path="unrelated"), rec(N2))
    rig.serve(message="Merge-Attempt: %s\n\nMerge-Attempt: %s\n" % (N2, N1))
    assert rig.read().stdout.splitlines() == [ok_line(N1, A1)]


def test_reader_subject_only_trailer_is_none(rig):
    """C24: a trailer in a message with no body is none."""
    rig.seed(rec(N1))
    rig.serve(message="Merge-Attempt: %s" % N1)
    result = rig.read()
    assert result.returncode == 3, (result.stdout, result.stderr)


def test_reader_default_body_bullet_is_none(rig):
    """C25: GitHub's default body, a bulleted commit list, is none even when a bullet carries an id."""
    rig.seed(rec(N1))
    rig.serve(message="t (#7)\n\n* Merge-Attempt: %s\n" % N1)
    result = rig.read()
    assert result.returncode == 3, (result.stdout, result.stderr)


def test_reader_log_missing_with_trailer(rig):
    """C8: a trailer and no log refuses as missing."""
    rig.serve(message=msg(N1))
    refused_with(rig.read(), "reviewed_head_log_missing: %s" % rig.log)


def test_reader_record_missing(rig):
    """C9: a trailer no record carries refuses."""
    rig.seed(rec(N1))
    rig.serve(message=msg(N2))
    refused_with(rig.read(), "reviewed_head_record_missing: %s" % N2)


def test_reader_record_duplicate(rig):
    """C10: two records with the id refuse, even when they agree."""
    rig.seed(rec(N1), rec(N1))
    rig.serve(message=msg(N1))
    refused_with(rig.read(), "reviewed_head_record_duplicate: %s" % N1)


def test_reader_head_mismatch(rig):
    """C11: a record for another head than GitHub's refuses."""
    rig.seed(rec(N1, head=A1, approved=A1))
    rig.serve(message=msg(N1))
    refused_with(rig.read(), "reviewed_head_record_mismatch: head")


def test_reader_pr_mismatch(rig):
    """C12: a record for another pull request refuses."""
    rig.seed(rec(N1, pr=8))
    rig.serve(message=msg(N1))
    refused_with(rig.read(), "reviewed_head_record_mismatch: pr")


@pytest.mark.parametrize("record_repo,url", [("o/other", P), ("o/r", "https://github.com/O/r/pull/7")],
                         ids=["other-repo", "case-folded-url"])
def test_reader_repo_mismatch(rig, record_repo, url):
    """C13: a record for another repository refuses, compared exactly (Q4)."""
    rig.seed(rec(N1, repo=record_repo))
    rig.serve(message=msg(N1))
    refused_with(rig.read(url), "reviewed_head_record_mismatch: repo")


def test_reader_record_malformed_with_id(rig):
    """C14: an unparseable line holding the id refuses."""
    rig.seed(("reviewed-head v1 attempt=%s repo=o/r pr=7 head=%s\n" % (N1, S)).encode())
    rig.serve(message=msg(N1))
    refused_with(rig.read(), "reviewed_head_record_malformed: %s" % N1)


@pytest.mark.parametrize("line", [
    "Reviewed-head v1 attempt=%s repo=o/r pr=7 head=%s approved=%s path=direct" % (N1, S, S),
    "reviewed-head v1 attempt=%s  repo=o/r pr=7 head=%s approved=%s path=direct" % (N1, S, S),
    "- reviewed-head v1 attempt=%s repo=o/r pr=7 head=%s approved=%s path=direct" % (N1, S, S),
    "reviewed-head v1 attempt=%s repo=o/r pr=7 head=%s approved=%s path=direct " % (N1, S, S),
    "reviewed-head v2 attempt=%s repo=o/r pr=7 head=%s approved=%s path=direct" % (N1, S, S),
    "reviewed-head v1 attempt=%s repo=o/r pr=07 head=%s approved=%s path=direct" % (N1, S, S),
    "reviewed-head v1 attempt=%s repo=o/r pr=7 head=%s approved=%s path=Direct" % (N1, S, S),
], ids=["upper-case", "extra-space", "bullet", "trailing-space", "version", "leading-zero", "path-case"])
def test_reader_record_near_miss_holding_the_id_refuses(rig, line):
    """I2: each near miss of the record grammar that holds the id refuses as malformed."""
    rig.seed((line + "\n").encode())
    rig.serve(message=msg(N1))
    refused_with(rig.read(), "reviewed_head_record_malformed: %s" % N1)


def test_reader_unterminated_record_holding_the_id_refuses(rig):
    """I2: a record with no LF (a torn tail) is no record, even when its text is whole."""
    rig.seed(rec(N1)[:-1])
    rig.serve(message=msg(N1))
    refused_with(rig.read(), "reviewed_head_record_malformed: %s" % N1)


def test_reader_skips_torn_unrelated_line(rig):
    """C15: a torn line that does not hold the id is skipped."""
    rig.seed(b"reviewed-head v1 attempt=\n", rec(N1))
    rig.serve(message=msg(N1))
    assert rig.read().stdout.splitlines() == [ok_line(N1, S, path="direct")]


@pytest.mark.parametrize("kind", ["symlink", "links", "mode", "settings"])
def test_reader_refuses_unsafe_log(rig, kind):
    """C16: the reader holds the log to the writer's checks and the store check."""
    rig.serve(message=msg(N1))
    if kind == "symlink":
        target = rig.tmp / "elsewhere.log"
        target.write_bytes(rec(N1))
        os.chmod(target, 0o600)
        os.symlink(target, rig.log)
        refused_with(rig.read(), "reviewed_head_log_unsafe: symlink")
    elif kind == "links":
        rig.seed(rec(N1))
        os.link(rig.log, rig.tmp / "other-name")
        refused_with(rig.read(), "reviewed_head_log_unsafe: links=2")
    elif kind == "mode":
        rig.seed(rec(N1), mode=0o666)
        refused_with(rig.read(), "reviewed_head_log_unsafe: mode")
    else:
        rig.seed(rec(N1))
        (rig.scratch / "x.settings.json").write_text(
            json.dumps({"sandbox": {"filesystem": {"allowWrite": [str(rig.log)]}}}))
        refused_with(rig.read(), "receipt_store_lane_writable: %s" % rig.store)


def test_reader_store_check_names_pass_through(rig):
    """C17: a valid store under the temp root refuses with the gated store check's own name."""
    store = rig.new_store(rig.tmp / receipt_rig.LANE_TMP / "x" / "receipts")
    (store / LOG).write_bytes(rec(N1))
    os.chmod(store / LOG, 0o600)
    rig.serve(message=msg(N1))
    refused_with(rig.read(store=store), "receipt_store_in_temp_root: %s" % store)


def test_reader_never_writes(rig):
    """C18: the reader leaves the log's bytes and mtime alone and starts no ledger process."""
    rig.seed(rec(N1, approved=A1, path="unrelated"))
    os.utime(rig.log, ns=(1_000_000_000, 1_000_000_000))
    rig.serve(message=msg(N1))
    result = rig.read(LEDGER_DB=rig.tmp / "ledger.db")
    assert result.stdout.splitlines() == [ok_line(N1, A1)]
    assert rig.log.read_bytes() == rec(N1, approved=A1, path="unrelated")
    assert os.stat(rig.log).st_mtime_ns == 1_000_000_000
    assert len(rig.gh_calls()) == 1
    assert not (rig.gh / "spawned.log").exists()


@pytest.mark.parametrize("url", ["https://github.com/o/r/pull/07", "https://github.com/o/r/pulls/7"],
                         ids=["leading-zero", "pulls"])
def test_reader_url_invalid(rig, url):
    """C19: a URL outside merge-pr.sh's grammar refuses before any read."""
    refused_with(rig.read(url), "reviewed_head_pr_url_invalid: %s" % url)
    assert rig.gh_calls() == []


def test_reader_takes_no_head(rig):
    """C20: the reader takes no head from its caller."""
    rig.seed(rec(N1))
    rig.serve(message=msg(N1))
    result = rig.read(P, "--head", S)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout == ""
    assert "usage: review_receipts.py" in result.stderr


def test_reader_path_field_echoed(rig):
    """C21: the record's path is echoed."""
    rig.seed(rec(N1, head=U, approved=A1, path="train"))
    rig.serve(head=U, message=msg(N1))
    assert rig.read().stdout.splitlines() == [ok_line(N1, A1, path="train", head=U)]


def test_reader_log_unreadable(rig):
    """C26: a log the reader cannot open refuses by name, never reads as empty."""
    rig.seed(rec(N1), mode=0o000)
    rig.serve(message=msg(N1))
    try:
        refused_with(rig.read(), "reviewed_head_log_unreadable: ")
    finally:
        os.chmod(rig.log, 0o600)


# D. Attempts and forgery, at the reader.

def test_reader_failed_fallback_then_exact_head_retry_names_the_merged_attempt(rig):
    """D2 (reader side): N1 (A1, a failed fallback) and N2 (S, the retry) for S; the merge commit names N2."""
    rig.seed(rec(N1, approved=A1, path="unrelated"), rec(N2))
    rig.serve(message=msg(N2))
    assert rig.read().stdout.splitlines() == [ok_line(N2, S, path="direct")]


def test_reader_named_attempt_wins_over_a_later_orphan(rig):
    """D3 (reader side): the call that merged named N1; an orphan N0 for the same head after it never counts."""
    rig.seed(rec(N1, approved=A1, path="unrelated"), rec(N3))
    rig.serve(message=msg(N1))
    assert rig.read().stdout.splitlines() == [ok_line(N1, A1)]


def test_failed_attempt_then_ui_merge_is_none(rig):
    """D4: a failed attempt's record, then a UI merge with GitHub's default body: none, never A1 or S."""
    rig.seed(rec(N1, approved=A1, path="unrelated"))
    rig.serve(message="t (#7)\n\n* reviewed change\n* fix\n")
    result = rig.read()
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["reviewed_head_none: %s has no Merge-Attempt line" % M]


def test_record_after_merge_is_never_used(rig):
    """D5: a record appended after the merge (a stale-read run) has an id no merge commit names."""
    rig.seed(rec(N2), rec(N3, approved=A1, path="unrelated"))
    rig.serve(message=msg(N2))
    assert rig.read().stdout.splitlines() == [ok_line(N2, S, path="direct")]


def test_forged_record_in_lane_writable_log(rig):
    """D6: a lane whose settings grant the log appends a forged record; the store check refuses the read."""
    (rig.scratch / "x.settings.json").write_text(
        json.dumps({"sandbox": {"filesystem": {"allowWrite": [str(rig.log)]}}}))
    rig.seed(rec(N9, approved=A1, path="unrelated"))
    rig.serve(message=msg(N9))
    line = refused_with(rig.read(), "receipt_store_lane_writable: %s" % rig.store)
    assert "inside the store" in line


def test_ledger_bind_and_seal_are_ignored(rig):
    """D7: a ledger holding a forged proposal, bind and seal is never read; the log's record decides."""
    ledger = rig.tmp / "ledger.db"
    ledger.write_text("forged proposal, bind and seal at 3333333333333333333333333333333333333333\n")
    rig.seed(rec(N1))
    rig.serve(message=msg(N1))
    result = rig.read(LEDGER_DB=ledger)
    assert result.stdout.splitlines() == [ok_line(N1, S, path="direct")]
    assert not (rig.gh / "spawned.log").exists()


def test_trailer_naming_other_pr_record(rig):
    """D8: a trailer naming another pull request's record refuses."""
    rig.seed(rec(N1, pr=8))
    rig.serve(message=msg(N1))
    refused_with(rig.read(), "reviewed_head_record_mismatch: pr")


def test_trailer_naming_orphan_of_same_pr_head(rig):
    """D9: a trailer naming this pull request's record at this head reads ok with that record's
    approved head."""
    rig.seed(rec(N1, approved=A1, path="unrelated"))
    rig.serve(message=msg(N1))
    assert rig.read().stdout.splitlines() == [ok_line(N1, A1)]


def test_concurrent_attempts_github_decides(rig):
    """D10: two runs at S wrote N2 (S) and N1 (A1); GitHub merged N1's call, so N1 counts."""
    rig.seed(rec(N2), rec(N1, approved=A1, path="unrelated"))
    rig.serve(message=msg(N1))
    assert rig.read().stdout.splitlines() == [ok_line(N1, A1)]


# E. Crash points and durability.

def test_crash_after_merged_before_items(rig):
    """E6: MERGED with N1 and nothing after it ran: the reader alone answers, and nothing needs repair."""
    rig.seed(rec(N1, approved=A1, path="unrelated"))
    rig.serve(message=msg(N1))
    assert rig.read().stdout.splitlines() == [ok_line(N1, A1)]
    assert rig.read().stdout.splitlines() == [ok_line(N1, A1)]
    assert rig.log.read_bytes() == rec(N1, approved=A1, path="unrelated")


def fsync_events(module, monkeypatch):
    events = []
    real_fsync = os.fsync

    def counted(fd):
        events.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        return real_fsync(fd)

    monkeypatch.setattr(module.os, "fsync", counted)
    monkeypatch.setattr(module, "print", lambda *args, **kwargs: events.append(("print", args)), raising=False)
    return events


def run_writer_main(module, rig):
    return module.main(["reviewed-head-record", str(rig.store), "--repo", "o/r", "--pr", "7", "--head", S,
                        "--approved", S, "--path", "direct"])


def test_writer_fsyncs_before_ok(rig, module, monkeypatch):
    """E7: the log is fsynced before `ok` is printed."""
    events = fsync_events(module, monkeypatch)
    assert run_writer_main(module, rig) == 0
    printed = [index for index, event in enumerate(events) if isinstance(event, tuple)]
    assert len(printed) == 1 and events[printed[0]][1][0].startswith("ok attempt=")
    assert "file" in events[:printed[0]]


@pytest.mark.parametrize("leg", ["created", "existing"])
def test_writer_fsyncs_store_dir_on_every_append(rig, module, monkeypatch, leg):
    """E9: the store directory is fsynced after the log and before `ok`, whether or not this writer made the log."""
    if leg == "existing":
        write(module, rig)
    events = fsync_events(module, monkeypatch)
    assert run_writer_main(module, rig) == 0
    assert [event if isinstance(event, str) else "ok" for event in events] == ["file", "dir", "ok"]


# F. Merges before the cutover, and other routes.

def test_precutover_merge_is_none(rig):
    """F1: a pre-cutover merge (GitHub's default commit list, no log at all) reads none; the log is not consulted."""
    rig.serve(message="t (#7)\n\n* first commit\n\n* second commit\n")
    result = rig.read()
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["reviewed_head_none: %s has no Merge-Attempt line" % M]


def test_precutover_with_matching_record_still_none(rig):
    """F3: a record for (P, S) does not make a trailer-less merge commit attributable."""
    rig.seed(rec(N1))
    rig.serve(message="t (#7)\n\n* commit\n")
    assert rig.read().returncode == 3


def test_hand_gh_merge_is_none_exit3(rig):
    """F4: a hand `gh pr merge --squash` with GitHub's default body: exit 3, one stdout line, never ok."""
    rig.seed(rec(N1))
    rig.serve(message="t (#7)\n\n* change\n")
    result = rig.read()
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["reviewed_head_none: %s has no Merge-Attempt line" % M]
    assert result.stderr == ""


def test_historical_unbound_merge_is_none(rig):
    """An orphan record cannot bind an already-landed merge without an attempt."""
    rig.seed(rec(N1, approved=A1, path="unrelated"))
    rig.serve(message="t (#7)\n\nGated-Merge: gated-merge")
    read = rig.read()
    assert read.returncode == 3, (read.stdout, read.stderr)
    assert read.stdout.splitlines() == ["reviewed_head_none: %s has no Merge-Attempt line" % M]


# G. Docs.

def test_review_receipts_docstring_lists_commands(rig, module):
    """G4: both subcommands are documented, with their exit codes."""
    doc = module.__doc__
    assert "review_receipts.py reviewed-head-record <store> --repo OWNER/REPO" in doc
    assert "review_receipts.py reviewed-head <store> <PR URL>" in doc
    assert "`reviewed-head` exits 3 when the merge commit names no attempt" in doc
    assert "Keep the store in the runner's own scratch" in doc and "The placement rule above holds for" in doc
    assert "confirm by hand a merge made any other way than merge-pr.sh" in doc


# H. The log is under the store's deny.

def review_runner(rig) -> dict:
    """The review runner's functions, from a copy of scripts/review (as receipt_rig.Boundary loads it)."""
    copy = rig.tmp / "review-copy"
    copy.mkdir(exist_ok=True)
    shutil.copy2(receipt_rig.SOURCE / "review", copy / "review")
    return runpy.run_path(str(copy / "review"))


def rendered_settings(rig, store: Path) -> dict:
    scratch = store.parent
    return review_runner(rig)["settings_document"](
        rig.tmp / "worktree",
        scratch / "handback" / "pr-7-claude-empirical-r1" / "probes",
        scratch / "handback" / "pr-7-claude-empirical-r1" / "mutate",
        scratch / "tmp",
        store,
        scratch / "neutral",
    )


def covers(entry: str, path: str) -> bool:
    entry = entry.rstrip("/") or "/"
    return path == entry or path.startswith(entry + "/")


def assert_log_denied(rig, module, given_store: Path):
    real_store, log = module._reviewed_log(str(given_store))
    real_scratch = os.path.realpath(given_store.parent)
    spellings = {log, os.path.join(str(given_store.parent), os.path.relpath(log, real_scratch))}
    filesystem = rendered_settings(rig, given_store)["sandbox"]["filesystem"]
    for spelling in spellings:
        assert any(covers(entry, spelling) for entry in filesystem["denyWrite"]), (spelling, filesystem)
        assert not any(covers(entry, spelling) for entry in filesystem["allowWrite"]), (spelling, filesystem)
    return log


@pytest.mark.parametrize("spelling", ["direct", "symlinked-scratch"])
def test_review_lane_deny_covers_log(rig, module, spelling):
    """H1: every spelling of the log is under a rendered denyWrite entry and under no allowWrite entry."""
    given = rig.store
    if spelling == "symlinked-scratch":
        link = rig.tmp / "scratch-link"
        os.symlink(rig.scratch, link)
        given = link / "receipts"
    log = assert_log_denied(rig, module, given)
    assert log == str(rig.log)


def test_effective_parent_grant_does_not_reach_log(rig, module):
    """H2: with a user-settings grant on the store's parent, the rendered deny still covers the log,
    and the writer still writes it."""
    settings = rig.home / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"sandbox": {"filesystem": {"allowWrite": [str(rig.scratch)]}}}))
    assert module.check_gated_store(str(rig.store)) == str(rig.store)
    assert_log_denied(rig, module, rig.store)
    attempt = ok_attempt(rig.record())
    assert rig.log.read_bytes() == rec(attempt)


def test_store_holding_log_passes_every_walker(rig, module):
    """H5: a store holding indexed receipts and the log, with a torn tail, passes every store walk."""
    for name in ("pr-7-claude-empirical-r1", "pr-7-sol-r1"):
        path = rig.store / name / "review-run.json"
        path.parent.mkdir()
        data = json.dumps({"lane": name.split("-")[2], "pr": 7, "reviewed_head": S, "round": 1}).encode()
        path.write_bytes(data)
        with (rig.store / "review-run.index").open("a") as handle:
            handle.write(receipt_rig.index_line(rig.store, path, data))
    ok_attempt(rig.record())
    with open(rig.log, "ab") as handle:
        handle.write(b"reviewed-head v1 attempt=")
    assert sorted(os.listdir(rig.store)) == sorted([LOG, "pr-7-claude-empirical-r1", "pr-7-sol-r1", "review-run.index"])
    assert module.check_gated_store(str(rig.store)) == str(rig.store)
    assert len(module.collect(str(rig.store))) == 2
    review_runner(rig)["refuse_regressed_round"](rig.store, "pr-7", "sol", 2)
