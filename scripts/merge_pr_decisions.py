"""Read bound decisions proposals; return values in process, old guard lines on CLI.

The caller owns item admission and the shell's no-items skip. Each read uses the
approved head, then the carried head when present, in supplied item order. The
outer envelope deliberately does not reinterpret the ledger's decision grammar.
"""
from __future__ import annotations

import base64
import datetime as dt
import fcntl
from functools import partial
import json
import os
import re
import signal
import stat
import subprocess
import sys
from typing import NamedTuple


class Result(NamedTuple):
    status: str
    item: str = ""
    head: str = ""
    detail: str = ""
    carried: str = ""


def _run(argv, *, timeout):
    """One bounded reader session; kill and drain its entire group on failure."""
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def check_decisions(helper, items, approved, carried, harness, runner, *, capture=None):
    """Return ok, unreviewed or guard_failed; never print, exit or raise.

    Bind the live reader's per-call timeout once, before any child starts.
    Other runners (including replay) supply a CompletedProcess from argv alone.
    A carried-read refusal is guard_failed with carried set, preserving the
    shell's distinct carry-mismatch line without adding an API outcome.
    """
    if not items:
        return Result("guard_failed", head=approved, detail="empty item list")
    if runner is _run:
        # Loaded reads took 32–35 seconds. Bound significant digits before int().
        raw = os.environ.get("MERGE_PR_DECISIONS_READ_TIMEOUT", "120").lstrip("0")
        timeout = int(raw) if re.fullmatch(r"[0-9]{1,3}", raw) else 0
        if not 5 <= timeout <= 600:
            return Result("guard_failed", items[0], approved, "merge_pr_decisions_read_timeout_invalid")
        runner = partial(_run, timeout=timeout)

    def show(item, head):
        argv = ["bash", helper, "decisions-show", item, "--head", head,
                "--harness", harness, "--agent", "merge-pr"]
        try:
            proc = runner(argv)
            if capture is not None:
                capture(argv, proc)
            lines = proc.stdout.decode("utf-8", "replace").splitlines()
            errors = proc.stderr.decode("utf-8", "replace").splitlines()
            detail = (errors[0] if errors else "off-grammar proposal answer")[:300]
            if proc.returncode != 0:
                return proc.returncode, "", detail
            if len(lines) != 1 or not lines[0].startswith("DECISIONS: ") or not lines[0][11:]:
                return 2, "", detail
            return 0, lines[0], ""
        except BaseException as exc:
            return 2, "", type(exc).__name__

    for item in items:
        if item == "":
            return Result("guard_failed", item, approved, "empty item")
        status, line, detail = show(item, approved)
        if status == 1:
            return Result("unreviewed", item, approved, detail)
        if status != 0:
            return Result("guard_failed", item, approved, detail)
        if carried:
            status, other, detail = show(item, carried)
            if status != 0 or other != line:
                return Result("guard_failed", item, approved, detail, carried)
    return Result("ok")


CAPTURE_LIMIT = 131072
OBSERVATION_ID = re.compile(r"[0-9a-f]{32}")
HEAD = re.compile(r"[0-9a-f]{40}")
URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")
ROUND_END = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ROUND_FIX = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
COMMON_FIELDS = {"v", "kind", "id", "time", "url", "head"}
OBSERVE_FIELDS = COMMON_FIELDS | {"items", "approved", "carried", "reads"}
READ_FIELDS = {"item", "head", "rc", "stdout_b64"}


def log_path():
    """No account-database fallback; relative overrides retain the caller's cwd."""
    override = os.environ.get("MERGE_PR_DECISIONS_LOG")
    if override:
        return override
    home = os.environ.get("HOME")
    return os.path.join(home, ".local/state/merge-pr/decisions-shadow-v2.jsonl") if home else None


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid_item(value):
    return (matches(LABEL, value) and value[:3].lower() != "rm-"
            and not ROUND_END.search(value) and not ROUND_FIX.search(value))


def validate_record(row):
    """Closed v2 wire grammar, independent of replay's read-count/order checks."""
    if not isinstance(row, dict):
        raise ValueError("invalid decisions record")
    kind = row.get("kind")
    fields = OBSERVE_FIELDS if kind == "observe" else COMMON_FIELDS
    if (kind not in ("observe", "confirm") or set(row) != fields
            or type(row["v"]) is not int or row["v"] != 2
            or not matches(OBSERVATION_ID, row["id"])
            or not matches(URL, row["url"]) or not matches(HEAD, row["head"])):
        raise ValueError("invalid decisions identity")
    stamp = row["time"]
    if (not matches(STAMP, stamp)
            or dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%dT%H:%M:%SZ") != stamp):
        raise ValueError("invalid decisions time")
    if kind == "confirm":
        return row
    items = row["items"]
    if (not isinstance(items, list) or not items or not all(valid_item(item) for item in items)
            or len(set(items)) != len(items) or not matches(HEAD, row["approved"])
            or (row["carried"] is not None and not matches(HEAD, row["carried"]))
            or not isinstance(row["reads"], list)):
        raise ValueError("invalid decisions observation")
    for answer in row["reads"]:
        if (not isinstance(answer, dict) or set(answer) != READ_FIELDS
                or not valid_item(answer["item"]) or not matches(HEAD, answer["head"])
                or type(answer["rc"]) is not int or not isinstance(answer["stdout_b64"], str)):
            raise ValueError("invalid decisions read")
        raw = base64.b64decode(answer["stdout_b64"], validate=True)
        if len(raw) > CAPTURE_LIMIT:
            raise ValueError("oversized decisions read")
    return row


def write_record(kind, identifier, url, head, *, items=None, approved=None, carried=None, reads=()):
    """Optional evidence only. Never read history, truncate, or mask BaseException."""
    try:
        path = log_path()
        if path is None:
            return
        if (not matches(OBSERVATION_ID, identifier) or not matches(URL, url)
                or not matches(HEAD, head)):
            return
        row = dict(v=2, kind=kind, id=identifier,
                   time=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   url=url, head=head)
        if kind == "observe":
            answers = []
            for item, read_head, rc, stdout in reads:
                if len(stdout) > CAPTURE_LIMIT:
                    return
                answers.append(dict(item=item, head=read_head, rc=rc,
                                    stdout_b64=base64.b64encode(stdout).decode("ascii")))
            row.update(items=items, approved=approved, carried=carried or None, reads=answers)
        data = (json.dumps(validate_record(row), sort_keys=True) + "\n").encode("utf-8")
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        handle = os.open(path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                raise OSError("not a regular file")
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            size = os.fstat(handle).st_size
            if size and os.pread(handle, 1, size - 1) != b"\n":
                data = b"\n" + data
            done = 0
            while done < len(data):
                written = os.write(handle, memoryview(data)[done:])
                if written <= 0:
                    raise OSError("short write")
                done += written
        finally:
            os.close(handle)
    except Exception:
        pass


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "--confirm":
        if len(argv) == 4:
            write_record("confirm", *argv[1:])
        return 0
    helper, items, approved, carried, harness = argv
    captured = []
    capture_ok = True

    def capture(args, proc):
        nonlocal capture_ok
        try:
            captured.append((args[3], args[5], proc.returncode, proc.stdout))
        except Exception:
            capture_ok = False

    result = check_decisions(helper, items.split(","), approved, carried, harness, _run, capture=capture)
    if result.status == "ok":
        print("ok")
        if capture_ok:
            write_record("observe", os.environ.get("MERGE_PR_DECISIONS_ID"),
                         os.environ.get("MERGE_PR_DECISIONS_URL"),
                         os.environ.get("MERGE_PR_DECISIONS_HEAD"),
                         items=items.split(","), approved=approved, carried=carried, reads=captured)
        return 0
    if result.carried:
        print(f"merge_pr_decisions_carry_mismatch {result.item} approved={result.head} carried={result.carried}")
    elif result.status == "unreviewed":
        print(f"merge_pr_decisions_unreviewed {result.item} head={result.head}: {result.detail}")
    else:
        print(f"merge_pr_decisions_guard_failed {result.item}: {result.detail}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
