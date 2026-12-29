#!/usr/bin/env python3
"""Toolkit merge entry.

Usage: python3 -I scripts/merge_pr_gate.py URL SHA --items ID[,ID...]
       [--remediation=JOB[,JOB...]]
       python3 -I scripts/merge_pr_gate.py check URL SHA --items ID[,ID...]
       [--remediation=JOB[,JOB...]]

Only the vendored gate merges or writes records. Items remain open for the
caller to close. Refused admission returns 2 before any GitHub or ledger read;
only a confirmed gate result returns 0. Unknown gate outcomes return 4.

Before the gate runs, one separate identity read (the old reader's
PR_IDENTITY_QUERY) is judged by the old reader's identity_check: a merge
train's own pull request (head branch train/..., or label train) refuses
train_pr_never_merges, and an identity that cannot be read refuses
pr_identity_unreadable. The merge path's decisions guard runs in
MergePrRecords.write_intent, before the merge intent.

check is read-only: the same admission and identity veto, the gate's check
(stages 0 to 10, no write-ahead and no merge call), then the decisions guard.
It prints `would-merge URL head=SHA` and exits 0, or refuses with exit 2.

Runner admission comes first, in stdlib code above the first runner import:
the runner's files are held to review-runner-vendor.pin, or, in the delegation
repository itself, to its own release records (delegation-source.pin). Bytes
and modes are checked before anything runs, and the admitted bytes, never a
.pyc, are what the gate executes, at its first imports and again through
main(). Every refusal exits 2 with its name as the last stderr line.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import importlib.machinery
import importlib.util
from pathlib import Path
import sys
import io
import os
import re
import shutil

import stat
import subprocess


SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
SOURCE = "delegation-source.pin"
PIN = "review-runner-vendor.pin"
MANIFEST = ".review-runner-manifest"
EXECUTABLES = ".review-runner-executables"
RECORDS = "lanes.manifest"
REPO = "repo smithadifd/delegation"
DECIMAL = r"(?:0|[1-9][0-9]*)"
TAG = rf"tag v{DECIMAL}\.{DECIMAL}\.{DECIMAL}(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
# The gate's own runner import and the review-gate bootstrap. In either mode an
# absent one would load unchecked or fail unnamed, so each must be a member.
REQUIRED = ("review-gate-vendor.pin", "scripts/check-ledger-vendor.py",
            "scripts/check-review-gate-vendor.py", "scripts/review_records.py",
            "skills/_lib/review_gate_loader.py")


def _refuse(reason):
    print(reason, file=sys.stderr)
    raise SystemExit(2)


def _present(name, reason):
    try:
        (ROOT / name).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        _refuse(reason)
    return True


def _read(name, reason, mode=None):
    """Check the same descriptor we read, including each directory on the way."""
    try:
        fd = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY)
        try:
            *parents, leaf = name.split("/")
            for part in parents:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            file = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(file, "rb") as stream:
                info = os.fstat(file)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    _refuse(reason)
                if mode is not None and stat.S_IMODE(info.st_mode) != mode:
                    _refuse(reason)
                return stream.read()
        finally:
            os.close(fd)
    except OSError:
        _refuse(reason)


def _lines(data, reason):
    if not data.endswith(b"\n") or b"\r" in data or b"\0" in data:
        _refuse(reason)
    try:
        return data[:-1].decode("utf-8").split("\n")
    except UnicodeError:
        _refuse(reason)


def _paths(lines, reason, *, blobs=False, package=False):
    """Package records also cover non-runner files, including .github."""
    paths = {}
    seen = set()
    previous = ""
    for line in lines:
        if blobs:
            oid, _, name = line.partition(" ")
            if not re.fullmatch("[0-9a-f]{40}", oid):
                _refuse(reason)
        else:
            name, oid = line, None
        folded = name.casefold()
        if name <= previous or folded in seen:
            _refuse(reason)
        if not package:
            parts = folded.split("/")
            if (not re.fullmatch(r"[a-z0-9._-]+(?:/[a-z0-9._-]+)*", folded)
                    or not name.isascii() or folded.endswith(".pyc")
                    or any(p in (".", "..", "__pycache__", ".git") for p in parts)
                    or parts[0] == ".github" or parts[-1] in (".gitattributes", ".gitmodules", ".gitignore")
                    or folded in (MANIFEST, PIN)):
                _refuse(reason)
        elif not re.fullmatch(r"\S+", name):
            _refuse(reason)
        paths[name] = oid
        seen.add(folded)
        previous = name
    if not paths:
        _refuse(reason)
    return paths


def _source(declaration, reason):
    invalid = "runner_source_invalid"
    match = re.fullmatch(rb"repo smithadifd/delegation\nsha ([0-9a-f]{40})\n", declaration)
    if not match:
        _refuse(invalid)
    installed = "runner_source_installed_copy"
    if not _present(".git", installed):
        _refuse(installed)
    failure = f"{reason}: {MANIFEST}"
    names = _paths(_lines(_read(MANIFEST, failure), failure), failure)
    if EXECUTABLES not in names:
        _refuse(failure)
    failure = f"{reason}: {RECORDS}"
    head, *body = _lines(_read(RECORDS, failure), failure)
    if head != "sha " + match[1].decode("ascii"):
        _refuse(failure)
    records = _paths(body, failure, blobs=True, package=True)
    return {name: records.get(name) for name in names}


def _consumer():
    invalid = "review_runner_pin: invalid"
    if _present(MANIFEST, invalid):
        _refuse(invalid)
    lines = _lines(_read(PIN, invalid), invalid)
    # Blank and comment lines come only before the header: repo, tag and sha,
    # each once and in that order, then blob lines with nothing between.
    index = 0
    while index < len(lines) and (not lines[index] or lines[index].startswith("#")):
        index += 1
    header = lines[index:index + 3]
    if (len(header) != 3 or header[0] != REPO or not re.fullmatch(TAG, header[1])
            or not re.fullmatch("sha [0-9a-f]{40}", header[2])):
        _refuse(invalid)
    members = _paths(lines[index + 3:], invalid, blobs=True)
    if EXECUTABLES not in members:
        _refuse(invalid)
    return members


def _tracked(names, failure):
    # A missing, staged symlink or conflicted entry is not a regular tracked file.
    # Only this root's own index counts: no inherited Git location and no search
    # above the root, so an installed copy inside another repository refuses.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(ROOT.parent)
    try:
        raw = subprocess.check_output(
            ["git", "ls-files", "--stage", "-z", "--", *names], cwd=ROOT, env=env,
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        _refuse(failure)
    modes = {}
    for row in raw.split(b"\0"):
        if row:
            meta, _, path = row.partition(b"\t")
            if meta.endswith(b" 0"):
                modes[os.fsdecode(path)] = meta[:6]
    return modes


def _verified(name, expected, modes, executable, failure):
    if modes.get(name) != (b"100755" if executable else b"100644"):
        _refuse(failure)
    data = _read(name, failure, 0o755 if executable else 0o644)
    digest = hashlib.sha1(f"blob {len(data)}\0".encode())
    digest.update(data)
    if digest.hexdigest() != expected:
        _refuse(failure)
    return data


def _admit():
    source = _present(SOURCE, "runner_source_invalid")
    pinned = _present(PIN, "review_runner_pin: invalid")
    if source:
        if pinned:
            _refuse("runner_source_conflict")
        if _present("loop-seats-vendor.pin", "runner_source_in_consumer"):
            _refuse("runner_source_in_consumer")
        reason = "runner_source_unverified"
        members = _source(_read(SOURCE, "runner_source_invalid"), reason)
    else:
        if not pinned:
            _refuse("review_runner_pin: absent")
        reason = "review_runner_unverified"
        members = _consumer()

    for name in REQUIRED:
        if name not in members:
            _refuse(f"{reason}: {name}")
    failure = f"{reason}: {EXECUTABLES}"
    modes = _tracked(members, failure)
    # Only the source release has no blob record for the executable list.
    data = (_read(EXECUTABLES, failure) if source else
            _verified(EXECUTABLES, members[EXECUTABLES], modes, False, failure))
    executables = _paths(_lines(data, failure), failure)
    if EXECUTABLES in executables or not executables.keys() <= members.keys():
        _refuse(failure)
    sources = {}
    for name, oid in members.items():
        if name == EXECUTABLES:
            continue
        failure = f"{reason}: {name}"
        data = _verified(name, oid, modes, name in executables, failure)
        if name.endswith(".py") and not name.startswith("scripts/tests/"):
            sources[str(ROOT / name)] = data
    return sources, reason


def _siblings(sources, reason):
    """Map each sibling module the gate may import to its one file.

    scripts/ is never a search path, so no stdlib name resolves there. A
    package, extension or other copy that a search would find first refuses,
    as does a module this process already holds from another file. A module
    held from the same file is the importing process's own: the entry itself
    runs isolated and holds none.
    """
    local = {}
    for file in sources:
        path = Path(file)
        if path.parent == SCRIPTS and path.stem.isidentifier():
            local[path.stem] = path
    for name in ("context", "records", "runs", "decisions", "stage8", "unrelated"):
        local["merge_pr_" + name] = SCRIPTS / f"merge_pr_{name}.py"
    for name, path in local.items():
        spec = importlib.machinery.PathFinder.find_spec(name, [str(SCRIPTS)])
        held = getattr(sys.modules.get(name), "__spec__", None)
        if (spec is None or spec.origin != str(path)
                or (name in sys.modules and getattr(held, "origin", None) != str(path))):
            _refuse(f"{reason}: scripts/{path.name}")
    return local


_SOURCES, _REASON = _admit()
_SIBLINGS = _siblings(_SOURCES, _REASON)


class _Siblings:
    @staticmethod
    def find_spec(fullname, path=None, target=None):
        if fullname in _SIBLINGS:
            return importlib.util.spec_from_file_location(fullname, _SIBLINGS[fullname])
        return None


@contextmanager
def _admitted():
    """Serve the admitted snapshot, never a .pyc, while the gate runs.

    A meta-path finder alone misses spec_from_file_location. Both that loader
    and the checkers' source-only subclasses read through get_data, so the
    snapshot is supplied there: for the first imports, and again through
    main(), where the review-gate loader may be loaded by path once more.
    """
    loader = importlib.machinery.SourceFileLoader
    original = loader.get_data

    def admitted_data(self, path):
        if self.path in _SOURCES or self.path.startswith(str(SCRIPTS) + os.sep):
            if path != self.path:
                raise FileNotFoundError(path)
            if path in _SOURCES:
                return _SOURCES[path]
        return original(self, path)

    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    loader.get_data = admitted_data
    sys.meta_path.insert(0, _Siblings)
    try:
        yield
    finally:
        sys.meta_path.remove(_Siblings)
        loader.get_data = original
        sys.dont_write_bytecode = previous


with _admitted():
    import merge_pr_context as context
    import merge_pr_stage8

RG = context.RG


def safe_write(stream, text):
    try:
        stream.write(text)
    except Exception:
        # Reporting cannot turn an irreversible, confirmed merge into a refusal.
        pass


class ErrRelay:
    def __init__(self, stream):
        self.stream, self.pending, self.acceptance = stream, "", None

    def write(self, text):
        safe_write(self.stream, text)
        self.pending += text
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            if self.acceptance is None and line.startswith("unrelated_update_accepted: "):
                self.acceptance = line + "\n"
        return len(text)


def run(argv, *, environ, gh, store_check, out, err, plugin_check=None, prover_factory=None,
        decisions_runner=None):
    try:
        rest = list(argv)
        checking = rest[:1] == ["check"]
        if checking:
            rest = rest[1:]
        args = context.parse(["check" if checking else "merge", *rest])
        relay, buffer = ErrRelay(err), io.StringIO()
        records, transport = context.build(
            args, environ=environ, gh=gh, err=relay, plugin_check=plugin_check,
            prover_factory=prover_factory, decisions_runner=decisions_runner)
    except RG.refusal.Refusal as exc:
        safe_write(err, exc.line() + "\n")
        return 2
    except Exception as exc:
        safe_write(err, f"internal_error: {type(exc).__name__}: {exc}\n")
        return 2

    if checking:
        return check(args, rest, records=records, transport=transport, store_check=store_check,
                     out=out, err=err, relay=relay, buffer=buffer)

    # After entering the gate, an escaping exception is possibly merged.
    try:
        code = RG.gate.run(["merge", *rest], records=records, gh=transport, store_check=store_check,
                           out=buffer, err=relay, ci_stage=merge_pr_stage8.stage_ci)
    except Exception as exc:
        safe_write(err, f"merge-pr: finding: gate_exception {type(exc).__name__}: {exc}\n")
        return 4
    if code == 0:
        if relay.acceptance is not None:
            safe_write(out, relay.acceptance)
        safe_write(out, f"merge-pr: merged {args.url} head={args.sha} squash\n")
        line = buffer.getvalue()
        expected = rf"merged {re.escape(args.url)} head={args.sha} merge_commit=[0-9a-f]{{40}}\n"
        if re.fullmatch(expected, line):
            safe_write(err, "merge-pr: gate: " + line)
        else:
            safe_write(err, "merge-pr: finding: digest_line_unexpected\n")
        return 0
    if code in (2, 4):
        return code
    safe_write(err, f"merge-pr: finding: gate_exit_unexpected {code}\n")
    return 4


def check(args, rest, *, records, transport, store_check, out, err, relay, buffer):
    """Read-only: the gate's check, then the decisions guard; no write-ahead, no merge call."""
    expected = f"would-merge {args.url} head={args.sha}\n"
    try:
        code = RG.gate.check(["check", *rest], records=records, gh=transport,
                             store_check=store_check, out=buffer, err=relay,
                             ci_stage=merge_pr_stage8.stage_ci)
        if code != 0:
            if code != 2:
                safe_write(err, f"merge-pr: finding: gate_exit_unexpected {code}\n")
            return 2
        if buffer.getvalue() != expected:
            safe_write(err, "merge-pr: finding: check_line_unexpected\n")
            return 2
        records.bound_decisions(RG.records.merge_key(args.pr.key, args.pr.number, args.sha))
    except RG.refusal.Refusal as exc:
        safe_write(err, exc.line() + "\n")
        return 2
    except Exception as exc:
        safe_write(err, f"internal_error: {type(exc).__name__}: {exc}\n")
        return 2
    safe_write(out, expected)
    return 0


def main(argv=None):
    with _admitted():
        code = run(sys.argv[1:] if argv is None else argv, environ=os.environ,
                   gh=RG.gh.GhTransport(shutil.which("gh")), store_check=RG.store.StoreCheck.shipped(),
                   out=sys.stdout, err=sys.stderr)
    # Never let Python's shutdown flush change a confirmed exit to 120.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(code)


if __name__ == "__main__":
    main()
