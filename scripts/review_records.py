#!/usr/bin/env python3
"""review_records.py: the ledger shadow of the review receipt store.

    python3 -I scripts/review_records.py write --db <abs> --doc <abs> --sha256 <hex> [--item <ID>]
        [--runtime-context pythonpath]
    python3 -I scripts/review_records.py check-outputs [--runtime-context pythonpath]   (stdin JSON)
    python3 -I scripts/review_records.py export-guard-patterns
    python3 -I scripts/review_records.py recorded-slot --db <abs> --repo <owner/name> --pr <n>
        --lane <lane> --round <n> --head <sha> [--runtime-context pythonpath]
    python3 -I scripts/review_records.py lane-rounds --db <abs> --repo <owner/name> --pr <n>
        --lane <lane> [--runtime-context pythonpath]

`export-guard-patterns` prints the reader's effective version-1 policy as UTF-8
JSON. Only `write` honors REVIEW_GUARD_PATTERNS: an absolute path to a frozen
policy, or unset for the reader's policy. A bad selection refuses publication
as guard_file_unreadable or guard_file_malformed before any attachment.

What follows describes `write` unless a paragraph names another verb.

`scripts/review` runs this once per receipt or receipt sibling it publishes,
after that publish is complete, as a process of its own: review-gate keeps one
ledger per process, and an import or write failure here never reaches the
runner's process. The file store stays the authority for the receipt document.
The records reader reads the settlement turn outputs this writer attaches
(`role="other"` documents under `<db>.documents/settle-output/<sha256>`). No
`write` outcome changes a review command's receipt, index line, stdout or exit
code. A backfill is judged by that reader, not by this line alone.

It reads the published document once and refuses bytes whose sha256 is not
the one the runner published (`receipt_bytes_changed`). It then writes those
exact bytes to the ledger as one `review.receipt` event and its `doc.attached`
document, through review-gate's record writer
(`review_gate.receipt_writer.write_receipt`), loaded only through
skills/_lib/review_gate_loader.load_review_gate().

Standard output of `write` is exactly one line, and the exit status goes with it:

    ledger: written <event id> <relative>            exit 0
    ledger: already_recorded <event id> <relative>   exit 0
    ledger: skipped <name> <relative>                exit 3
    ledger: refused <name> <relative>                exit 3

<relative> is the document's folder and file name (`pr-12-sol-r1/review-run.json`),
<event id> the ledger's event id, <name> matches [a-z0-9_]+. `skipped` is decided
here before write_receipt is called; `refused` is a refusal review-gate or its
loader made, under its own name, a refused runtime context (below),
`settle_output_<why>` when a settlement output could not be attached, or
`record_failed` for any other exception (its class goes to standard error, never
a traceback). A usage error prints no line and exits 2.

A document with `settled_from` attaches each `lane_probe`, `lane_probe.second`
and `settle_open` output before write_receipt. The output is read from the path
the receipt reader's helpers name, never from the record's `output_path`
(inequality refuses, and that path is not opened), no-follow, at most the
by-path limit plus one byte. Before any file is placed, those bytes are scanned
with the scan `attach_document` uses (`ledger.credscan.scan`); a hit is refused
and is never written under the document root. The placed name is the digest
this writer computed. The attach connection is closed before write_receipt. An
attach failure does not stop the receipt write. If any attach failed, the line
is `refused settle_output_<why>` when write_receipt returns, and when it raises
a Refusal; any other exception from write_receipt propagates. Otherwise the
write's own line. `<why>` matches [a-z0-9_]+. Names this writer raises are
`mismatch`, `path`, `folder`, `missing`, `oversize`, `symlink`, `exists`,
`credential_shape`, `sha`, `malformed`, `unreadable` and `failed`. A ledger
code or exception name outside that list is passed through under the same
prefix. The writer never passes `allow_credential_shapes`. An output that
cannot be attached, and
a stale-head settlement that fails its slot check, each leave the pull request
unmergeable until a new one; a placed file that no longer hashes right is
removed by hand and the writer rerun. Judge a backfill by a reader run, not by
this line.

`check-outputs` keeps the two byte refusals, an output over the by-path limit
or holding a credential shape, from reaching a published settlement:
`scripts/review settle` runs it for a pull request before it publishes anything,
and refuses `review_settle_output_credential_shape`,
`review_settle_output_oversize`, `review_settle_receipt_credential_shape` or
`review_settle_receipt_oversize` on its answer (`review_settle_output_unjudged`
when the check cannot run and LEDGER_DB is set). Attach failures that come from
the environment (a symlink, an existing wrong file, a writer timeout) are not
foreseen by it. It reads one JSON object on standard input, exactly

    {"outputs": [{"path": <absolute>, "sha256": <64 lowercase hex>}],
     "receipts": [{"b64": <base64 text>}]}

loads the ledger as `write` does, opens no database, and judges every entry:
an output is at most schema.DOC_PATH_LIMIT bytes, hashes to its sha256 (read
no-follow, at most the limit plus one byte) and has no `credscan.scan` hit; a
receipt is at most schema.DOC_INLINE_LIMIT bytes and has no hit. Both limits and
the scan are the loaded plugin's. Standard output is exactly one line:

    prepublish: ok                                                       exit 0
    prepublish: refused <output|receipt> <index> <credential_shape|oversize>   exit 3
    prepublish: unjudged <name>                                          exit 3

<index> is the entry's place in its list, from 0. The first refused entry is
named, outputs before receipts, and a refusal wins over an unjudged entry.
<name> matches [a-z0-9_]+: `request_invalid`, `output_symlink`,
`output_unreadable`, `output_changed`, `receipt_unreadable`, `check_failed`, or
the skip or refusal name `write` would give the same ledger runtime. The matched
bytes are never printed, and nothing here passes `allow_credential_shapes`.

Skips, in the order they are decided:

    receipt_bytes_changed     the document's bytes hash to another sha256
    design_pass_unsupported   pr is null (a --diff review): neither review-gate
                              nor the ledger has the diff/row receipt form yet
    receipt_base_missing      the document carries no `base` (a receipt from
                              before the runner wrote one, or an unreadable
                              baseRefOid), nor do its siblings
    ledger_plugin_missing     no --runtime-context, and no `ledger` on PATH, or
                              its grandparent folder holds no
                              .claude-plugin/plugin.json
    item_unknown              --item names an item the ledger does not hold
    pr_item_ambiguous         two or more items link the pull request (rel pr)
    pr_item_missing           no --item, and no item links the pull request
    pr_item_conflict          --item, but another item links the pull request,
                              or --item is loop-managed and links nothing

The ledger runtime, without --runtime-context, is the ledger-hooks plugin the
`ledger` on PATH belongs to: its resolved path's grandparent folder. PYTHONPATH
in this process's own environment is set to exactly that one root, replacing any
inherited value, before the first review-gate call; review-gate's load_ledger
accepts or refuses it under its own names.

`--runtime-context pythonpath` (`write` and `check-outputs`; the one mode there
is) takes the
runtime from the caller instead: `scripts/review` passes it, with PYTHONPATH,
only when its own launch set REVIEW_LEDGER_RUNTIME_CONTEXT=pythonpath.
PYTHONPATH must then be one absolute entry, the plugin root itself; anything
else (unset, empty, relative, two or more entries) is `refused
ledger_plugin_invalid`. That root passes review-gate's directory checks
(StoreCheck.check_root: refused under the check's own name) before anything in
it is read, must hold .claude-plugin/plugin.json itself, never in a folder
below it (`refused ledger_plugin_missing`), and is then loaded by review-gate's
load_ledger, which refuses under its own names. A refused context is final:
PATH is not read. No other option, variable or file names another root. Grants
are not served here (the loop's own grant child takes them); this file holds
receipt publication only and loads nothing from the loop.

`recorded-slot` is read-only: it names the newest receipt document the
ledger records for one slot (the pull request, lane, round and reviewed head),
so a rerun of a failed attempt can tell whether the receipt it is about to
replace is the one the ledger holds. It loads the ledger as `write` does
(--runtime-context as there), admits the database folder with the same store
check, opens the database read-only, never creates it, and reads the receipt
events and their attached documents through review-gate's records port, which
verifies each document's bytes against its event. Standard output is exactly
one line, and the exit status goes with it:

    slot: recorded <sha256> <event id>   exit 0
    slot: unknown <name>                 exit 3

<sha256> is the newest event's document digest, recomputed from the verified
bytes; <event id> is that event's id. Anything else is `unknown`: no event in
the slot (`slot_empty`), no item or two items linking the pull request (the
ledger's own `pr_item_missing` or `pr_item_ambiguous`), a database that cannot
be read (`ledger_unreadable`), a refusal under review-gate's own name (a
damaged event or document anywhere on the item included), a runtime that
cannot be loaded (`write`'s skip and refusal names), or `lookup_failed` for any
other exception (its class goes to standard error). A usage error prints no
line and exits 2. Nothing here writes: the line only reports what is recorded,
and its caller treats anything but `recorded` as not recorded.

`lane-rounds` is read-only too. It lists every receipt the ledger holds for one
pull request and lane, at any round and head, so `scripts/review run` can refuse a
round that already has a verdict before it launches a model. For lane `sol` the
list holds the `codex` receipts as well: a `--lane sol` run records `codex` when it
falls back. It loads, admits and verifies as `recorded-slot` does. Standard output
is exactly one line, and the exit status goes with it:

    rounds: read <JSON list>       exit 0
    rounds: unknown <name>         exit 3

The list is in event order and may be empty. Each entry has exactly the keys
`round`, `head`, `lane`, `verdict`, `digest` (the document's sha256, recomputed from
the verified bytes), `event` (the event's id) and `scratch`: the review scratch the
document's own result or log path sits in, or null when it names none that reads as
this round's. `unknown` names are `recorded-slot`'s, less `slot_empty`.

Item: this writer never creates or links one. `review run` resolves admission
in a child process before launching any lane, including under --dry-run.
Here exactly one item must already link the PR, and --item must agree. The
lookup and write_receipt run under an exclusive review-records.lock; the
receipt writer also checks PR identity inside its own append transaction.
"""
from __future__ import annotations

import argparse
import base64
import errno
import fcntl
import hashlib
from functools import lru_cache
import importlib.util
import json
import os
import re
import shutil
import stat
import sqlite3
import sys
from pathlib import Path
from typing import Any, NamedTuple

# The toolkit checkout this file belongs to: this file's own resolved location.
REPO_ROOT = Path(__file__).resolve().parents[1]
LOADER = REPO_ROOT / "skills" / "_lib" / "review_gate_loader.py"
LOCK_NAME = "review-records.lock"
PLUGIN_MANIFEST = Path(".claude-plugin") / "plugin.json"
NAME = re.compile(r"[a-z0-9_]+")
DIGEST = re.compile(r"[0-9a-f]{64}")
# recorded-slot's arguments: a repository and a lane as the receipt documents
# hold them, and a reviewed head.
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
LANE_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
HEAD_RE = re.compile(r"[0-9a-f]{40}")
# A --item value: scripts/merge-pr.sh's --items element grammar (scripts/row_item.py's
# LABEL_RE, with its `rm-` and round-suffix rules).
ITEM_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")
ROUND_END_RE = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ROUND_FIX_RE = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)
# lane-rounds: the lane a `--lane sol` run records when it falls back, and the
# characters scripts/review allows in a scratch path.
FALLBACK_LANES = {"sol": ("sol", "codex")}
SCRATCH_PATH_RE = re.compile(r"/[A-Za-z0-9/._+@,=:-]+")
EXIT_WRITTEN = 0
EXIT_USAGE = 2
EXIT_NOT_WRITTEN = 3
PREPUBLISH_OK = "prepublish: ok"


class Outcome(NamedTuple):
    """One writer outcome: the state word and the event id or the name."""

    state: str
    value: str

    def line(self, relative: str) -> str:
        return f"ledger: {self.state} {self.value} {relative}"

    def exit_code(self) -> int:
        return EXIT_WRITTEN if self.state in ("written", "already_recorded") else EXIT_NOT_WRITTEN


def skipped(name: str) -> Outcome:
    return Outcome("skipped", name)


def refused(name: str) -> Outcome:
    return Outcome("refused", name if NAME.fullmatch(str(name)) else "record_failed")


def item_valid(item: str) -> bool:
    """True for a syntactically valid item id (the merge-pr.sh --items element grammar)."""
    return (
        ITEM_RE.fullmatch(item) is not None
        and item[:3].lower() != "rm-"
        and ROUND_END_RE.search(item) is None
        and ROUND_FIX_RE.search(item) is None
    )


def relative_name(doc: str) -> str:
    path = Path(doc)
    return f"{path.parent.name}/{path.name}"


def review_gate_loader() -> Any:
    """skills/_lib/review_gate_loader.py of this checkout, loaded by file location."""
    spec = importlib.util.spec_from_file_location("review_gate_loader", LOADER)
    if spec is None or spec.loader is None:
        raise ImportError(f"no module spec for {LOADER}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def review_gate(loader: Any = None) -> Any:
    """The vendored review_gate package, through load_review_gate() only."""
    return (review_gate_loader() if loader is None else loader).load_review_gate()



@lru_cache(maxsize=1)
def toolkit_reader_module():
    """The receipt reader module toolkit_guard_patterns loads, including its path helpers."""
    path = REPO_ROOT / "scripts" / "review_receipts.py"
    spec = importlib.util.spec_from_file_location("toolkit_guard_reader", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lru_cache(maxsize=1)
def toolkit_guard_patterns() -> tuple[str, ...]:
    """The receipt reader's guard policy, including its code-side floor."""
    return toolkit_reader_module().GUARD_PATTERNS


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate guard policy key")
    return obj


def publication_guard_patterns(rg) -> tuple[str, ...]:
    filename = os.environ.get("REVIEW_GUARD_PATTERNS")
    if filename is None:
        return toolkit_guard_patterns()
    if not os.path.isabs(filename):
        rg.refusal.refuse("guard_file_malformed", "expected an absolute guard policy path")
    try:
        policy = json.loads(Path(filename).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except OSError:
        rg.refusal.refuse("guard_file_unreadable", "cannot read guard policy")
    except (ValueError, RecursionError):
        rg.refusal.refuse("guard_file_malformed", "expected UTF-8 JSON with unique keys")
    if (not isinstance(policy, dict) or policy.keys() != {"version", "patterns"}
            or type(policy["version"]) is not int or policy["version"] != 1
            or not isinstance(policy["patterns"], list) or not policy["patterns"]
            or not all(isinstance(p, str) and p.strip() for p in policy["patterns"])):
        rg.refusal.refuse("guard_file_malformed", "expected version 1 and nonblank patterns")
    return tuple(policy["patterns"])


def read_once(doc: str) -> bytes:
    """The document's bytes, read once, never through a final symlink."""
    fd = os.open(doc, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(fd)
    return b"".join(chunks)


def plugin_ledger() -> tuple[str, Path] | None:
    """(the `ledger` command's resolved path, its plugin root), or None.

    The root is the resolved command's grandparent folder; it counts only when
    it holds .claude-plugin/plugin.json. What the manifest says, and whether
    the root may be loaded, is review-gate's load_ledger to decide.
    """
    found = shutil.which("ledger", path=os.environ.get("PATH", ""))
    if found is None:
        return None
    command = os.path.realpath(found)
    root = Path(command).parent.parent
    if not (root / PLUGIN_MANIFEST).is_file():
        return None
    return command, root




def resolve_item(rg: Any, records: Any, url: str, item: str | None) -> tuple[str, str]:
    """("skip", name) or ("use", item); receipt publication never adds a link."""
    ledger_module = rg.ledger_runtime.ledger_module
    with records._open() as lg:
        if item is not None and lg.item(item) is None:
            return "skip", "item_unknown"
        try:
            linked = ledger_module("receipts").pr_item(lg, url)
        except ledger_module("verbs").CliError as exc:
            if exc.code == "pr_item_ambiguous":
                return "skip", "pr_item_ambiguous"
            if exc.code != "pr_item_missing":
                raise
            linked = None
        if item is None:
            return ("skip", "pr_item_missing") if linked is None else ("use", linked)
        if linked == item:
            return "use", item
        if linked is not None or lg.is_loop_managed(item):
            return "skip", "pr_item_conflict"
        return "skip", "pr_item_missing"


def context_shape_valid(context: str) -> bool:
    """True for one absolute PYTHONPATH entry: the runtime context's only shape."""
    if os.pathsep in context:
        return False
    if not os.path.isabs(context):
        return False
    return True


def admit_context_root(rg: Any, context: str, plugin_check: Any) -> Outcome | None:
    """Admit the runtime context's plugin root, or the outcome that refuses it.

    The directory checks run before anything in the root is read; the manifest
    must be the root's own; load_ledger then loads it under its own checks. A
    review-gate refusal propagates as rg.refusal.Refusal.
    """
    check = rg.store.StoreCheck.shipped() if plugin_check is None else plugin_check
    root = check.check_root(context)
    if not (Path(root) / PLUGIN_MANIFEST).is_file():
        return refused("ledger_plugin_missing")
    # The one ledger-hooks root review-gate may load, set before its first load.
    os.environ["PYTHONPATH"] = root
    rg.ledger_runtime.load_ledger(check)
    return None


class _SettleOutputError(Exception):
    """One settlement-output attach failure. `why` is the outcome suffix."""

    def __init__(self, why: str) -> None:
        self.why = why
        super().__init__(why)


def _nofollow() -> int:
    """The no-follow open flag. A zero flag would follow a symlink."""
    return os.O_NOFOLLOW


def _remember(first, exc):
    if exc is None or first is not None:
        return first
    return exc


def _settle_why(exc: BaseException) -> str:
    why = getattr(exc, "why", None)
    if isinstance(exc, _SettleOutputError) and isinstance(why, str) and why.startswith("settle_output_"):
        short = why[len("settle_output_"):]
        if NAME.fullmatch(short):
            return short
    if isinstance(exc, _SettleOutputError) and isinstance(why, str) and NAME.fullmatch(why):
        return why
    code = getattr(exc, "code", None)
    if code == "doc_credential_shape":
        return "credential_shape"
    if code == "usage":
        return "oversize"
    if isinstance(exc, FileNotFoundError):
        return "missing"
    if isinstance(exc, OSError) and exc.errno in (errno.ELOOP, errno.EMLINK):
        return "symlink"
    if isinstance(exc, OSError):
        return "unreadable"
    if isinstance(code, str):
        cleaned = re.sub(r"[^a-z0-9_]+", "_", code.lower()).strip("_")
        if NAME.fullmatch(cleaned):
            return cleaned
    name = getattr(exc, "name", None)
    if isinstance(name, str) and NAME.fullmatch(name):
        return name
    return "failed"


def _settle_outcome(why: str) -> Outcome:
    """One attach failure's refusal. A ledger code outside the closed set stays prefixed."""
    if why == "mismatch":
        return refused("settle_output_mismatch")
    if why == "path":
        return refused("settle_output_path")
    if why == "folder":
        return refused("settle_output_folder")
    if why == "missing":
        return refused("settle_output_missing")
    if why == "oversize":
        return refused("settle_output_oversize")
    if why == "symlink":
        return refused("settle_output_symlink")
    if why == "exists":
        return refused("settle_output_exists")
    if why == "credential_shape":
        return refused("settle_output_credential_shape")
    if why == "sha":
        return refused("settle_output_sha")
    if why == "malformed":
        return refused("settle_output_malformed")
    if why == "unreadable":
        return refused("settle_output_unreadable")
    if why == "failed":
        return refused("settle_output_failed")
    return refused("settle_output_" + why if why else "settle_output_failed")


def _is_symlink(name: str, dir_fd: int | None) -> bool:
    try:
        mode = os.lstat(name).st_mode if dir_fd is None else os.lstat(name, dir_fd=dir_fd).st_mode
    except OSError:
        return False
    return stat.S_ISLNK(mode)


def _open_nofollow(name: str, flags: int, dir_fd: int | None = None) -> int:
    try:
        if dir_fd is None:
            return os.open(name, flags | _nofollow() | os.O_CLOEXEC)
        return os.open(name, flags | _nofollow() | os.O_CLOEXEC, dir_fd=dir_fd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        if _is_symlink(name, dir_fd):
            raise _SettleOutputError("settle_output_symlink") from exc
        raise


def _read_capped(fd: int, limit: int) -> bytes:
    chunks = []
    remaining = limit
    while remaining > 0:
        chunk = os.read(fd, min(1 << 16, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("settle_output_unreadable")
        view = view[written:]


def _ensure_dir(dir_fd: int, name: str) -> int:
    try:
        return _open_nofollow(name, os.O_RDONLY | os.O_DIRECTORY, dir_fd)
    except FileNotFoundError:
        os.mkdir(name, 0o700, dir_fd=dir_fd)
        os.chmod(name, 0o700, dir_fd=dir_fd, follow_symlinks=False)
        return _open_nofollow(name, os.O_RDONLY | os.O_DIRECTORY, dir_fd)


def _place_settled(dir_fd: int, digest: str, data: bytes, limit: int) -> None:
    try:
        existing = _open_nofollow(digest, os.O_RDONLY, dir_fd)
    except FileNotFoundError:
        existing = None
    if existing is not None:
        try:
            found = _read_capped(existing, limit + 1)
        finally:
            os.close(existing)
        if hashlib.sha256(found).hexdigest() != digest:
            raise _SettleOutputError("settle_output_exists")
        return
    tmp = f".{digest}.{os.getpid()}.tmp"
    created = os.open(
        tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _nofollow() | os.O_CLOEXEC, 0o600, dir_fd=dir_fd,
    )
    try:
        _write_all(created, data)
        os.fsync(created)
    finally:
        os.close(created)
    try:
        try:
            os.link(tmp, digest, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except FileExistsError:
            held = _open_nofollow(digest, os.O_RDONLY, dir_fd)
            try:
                found = _read_capped(held, limit + 1)
            finally:
                os.close(held)
            if hashlib.sha256(found).hexdigest() != digest:
                raise _SettleOutputError("settle_output_exists")
        os.fsync(dir_fd)
    finally:
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except FileNotFoundError:
            pass


def _output_leaf(directory: str, expected: str) -> str:
    prefix = directory + "/"
    if not isinstance(expected, str) or not expected.startswith(prefix):
        raise _SettleOutputError("settle_output_path")
    leaf = expected[len(prefix):]
    if not leaf or "/" in leaf or leaf in (".", ".."):
        raise _SettleOutputError("settle_output_path")
    return leaf


def _read_output(doc_path: str, leaf: str, limit: int) -> bytes:
    parent = os.path.dirname(doc_path)
    dir_fd = _open_nofollow(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fd = _open_nofollow(leaf, os.O_RDONLY, dir_fd)
        try:
            data = _read_capped(fd, limit + 1)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)
    if len(data) > limit:
        raise _SettleOutputError("settle_output_oversize")
    return data


def _settled_directory(document: dict, doc_path: str) -> str:
    pr, lane, round_ = document.get("pr"), document.get("lane"), document.get("round")
    if type(pr) is not int or type(lane) is not str or type(round_) is not int:
        raise _SettleOutputError("settle_output_malformed")
    expected = f"pr-{pr}-{lane}-r{round_}-settled"
    if Path(doc_path).parent.name != expected:
        raise _SettleOutputError("settle_output_folder")
    return expected


def _settle_turns(rg, document):
    reader = toolkit_reader_module()
    turns = []
    first = None

    def take(record, prior, helper):
        nonlocal first
        if not isinstance(record, dict) or not isinstance(prior, str):
            first = _remember(first, _SettleOutputError("malformed"))
            return
        turns.append((record, prior, helper))

    for key in rg.settlement.LISTS:
        entries = document.get(key, [])
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            first = _remember(first, _SettleOutputError("malformed"))
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                first = _remember(first, _SettleOutputError("malformed"))
                continue
            settle = entry.get("settle")
            if not isinstance(settle, dict) or settle.get("kind") != "lane-probe":
                continue
            prior = settle.get("prior")
            probe = settle.get("lane_probe")
            take(probe, prior, reader.settle_lane_output)
            if isinstance(probe, dict) and "second" in probe:
                take(probe.get("second"), prior, reader.settle_lane_second_output)
    opens = document.get("settle_open", [])
    if opens is None:
        opens = []
    if not isinstance(opens, list):
        first = _remember(first, _SettleOutputError("malformed"))
    else:
        for record in opens:
            prior = record.get("prior") if isinstance(record, dict) else None
            take(record, prior, reader.settle_lane_output)
    return turns, first


def _place_ready(root, ready, limit, directory="settle-output"):
    home = _open_nofollow(root.home, os.O_RDONLY | os.O_DIRECTORY)
    try:
        documents = _ensure_dir(home, root.name)
        try:
            out = _ensure_dir(documents, directory)
            try:
                first = None
                placed = []
                for digest, data, record_sha in ready:
                    try:
                        _place_settled(out, digest, data, limit)
                        placed.append((digest, record_sha))
                    except Exception as exc:
                        first = _remember(first, exc)
                return placed, first
            finally:
                os.close(out)
        finally:
            os.close(documents)
    finally:
        os.close(home)


def _attach_settled(rg, records, check, document, doc_path, item) -> None:
    """Attach every settle-turn output, then raise the first failure if any.

    A credential shape is refused by the scan attach_document uses, before
    any file is placed, so the refused bytes are never written under the
    document root.
    """
    turns, first = _settle_turns(rg, document)
    if not turns and first is None:
        return
    if not turns:
        raise first
    directory = _settled_directory(document, doc_path)
    limit = rg.ledger_runtime.ledger_module("schema").DOC_PATH_LIMIT
    ready = []
    for record, prior, helper in turns:
        try:
            expected = helper(directory, prior)
            if record.get("output_path") != expected:
                raise _SettleOutputError("settle_output_path")
            data = _read_output(doc_path, _output_leaf(directory, expected), limit)
            digest = hashlib.sha256(data).hexdigest()
            record_sha = record.get("output_sha256")
            if not isinstance(record_sha, str) or DIGEST.fullmatch(record_sha) is None:
                raise _SettleOutputError("settle_output_malformed")
            if digest != record_sha:
                raise _SettleOutputError("settle_output_mismatch")
            ready.append((digest, data, record_sha))
        except Exception as exc:
            first = _remember(first, exc)
    placed = []
    placeable = []
    if ready:
        # Same scan attach_document uses, before any durable placement, so a
        # credential_shape refusal never leaves the bytes under the document root.
        scan = rg.ledger_runtime.ledger_module("credscan").scan
        for digest, data, record_sha in ready:
            try:
                if scan(data):
                    raise _SettleOutputError("settle_output_credential_shape")
                placeable.append((digest, data, record_sha))
            except Exception as exc:
                first = _remember(first, exc)
    if placeable:
        placed, place_failure = _place_ready(records.root, placeable, limit)
        first = _remember(first, place_failure)
    if placed:
        # admitted_writer flocks the database directory; close it before write_receipt.
        doc_mod = rg.ledger_runtime.ledger_module("verbs.doc")
        with rg.receipt_writer.admitted_writer(records, check) as lg:
            for digest, record_sha in placed:
                name = os.path.join(records.root.path, "settle-output", digest)
                try:
                    event, _created = doc_mod.attach_document(
                        lg, item, name, role="other", by_path=True, harness="review-gate",
                    )
                    if event.payload.get("sha256") != record_sha:
                        raise _SettleOutputError("settle_output_sha")
                except Exception as exc:
                    first = _remember(first, exc)
    if first is not None:
        raise first


def patch_document(rg, lg, item, root, digest):
    """Authenticated original patch bytes; missing or damaged evidence grants nothing."""
    doc = rg.ledger_runtime.ledger_module("verbs.doc")
    matches = [e for e in doc.item_documents(lg, item)
               if e.payload.get("role") == "other"
               and e.payload.get("sha256") == digest
               and not e.payload.get("credential_override")]
    if len(matches) != 1:
        return None
    try:
        data = doc.verified_content(matches[0], root)
    except rg.ledger_runtime.ledger_module("verbs").CliError:
        return None
    return data if hashlib.sha256(data).hexdigest() == digest else None


def recorded_slot(
    database: str,
    repo: str,
    pr: int,
    lane: str,
    round_number: int,
    head: str,
    runtime_context: str | None = None,
    *,
    store_check: Any = None,
    plugin_check: Any = None,
) -> Outcome:
    """The newest receipt document the ledger records for one slot, read only.

    Outcome("recorded", "<sha256> <event id>"), or another state whose value is
    the name of why the slot cannot be read as recorded (module docstring).
    `store_check` and `plugin_check` are as write()'s.
    """
    return with_ledger_runtime(
        runtime_context, plugin_check,
        lambda rg: _recorded_slot(rg, database, repo, pr, lane, round_number, head,
                                  store_check, plugin_check),
    )


def _receipt_events(rg, database, repo, pr, head, store_check, plugin_check):
    """(events, verified documents) of every receipt on the pull request's item, or a skip."""
    check = rg.store.StoreCheck.shipped() if store_check is None else store_check
    key = rg.grammar.parse_pr_url(f"https://github.com/{repo}/pull/{pr}").key
    url = f"https://github.com/{key}/pull/{pr}"
    records = rg.ledger_records.LedgerRecords(database, plugin_check=plugin_check)
    # Admission of the database folder, as write() admits it; nothing is created.
    check.check(records.database_paths())
    verbs = rg.ledger_runtime.ledger_module("verbs")
    documents: dict[int, bytes] = {}
    try:
        with records._open() as lg:
            try:
                item = rg.ledger_runtime.ledger_module("receipts").pr_item(lg, url)
            except verbs.CliError as exc:
                return skipped(exc.code if NAME.fullmatch(str(exc.code)) else "pr_item_unreadable")
            subject = rg.records.Subject(url, key, pr, head, "", "", (item,))
            # Every receipt event on the item, each document verified against its event.
            events = records._events(lg, subject, item, current=False, verified_documents=documents)
    except sqlite3.Error:
        return skipped("ledger_unreadable")
    return events, documents


def _recorded_slot(rg, database, repo, pr, lane, round_number, head, store_check, plugin_check) -> Outcome:
    read = _receipt_events(rg, database, repo, pr, head, store_check, plugin_check)
    if isinstance(read, Outcome):
        return read
    events, documents = read
    slot = [event for event in events
            if (event.payload["lane"], event.payload["round"], event.payload["head"]) == (lane, round_number, head)]
    if not slot:
        return skipped("slot_empty")
    newest = max(slot, key=lambda event: event.id)
    data = documents.get(newest.id)
    if data is None or hashlib.sha256(data).hexdigest() != newest.payload["doc_sha256"]:
        return skipped("receipt_doc_altered")
    return Outcome("recorded", f"{newest.payload['doc_sha256']} {newest.id}")


def slot_line(outcome: Outcome) -> tuple[str, int]:
    """recorded-slot's one stdout line and its exit status."""
    if outcome.state == "recorded":
        return f"slot: recorded {outcome.value}", EXIT_WRITTEN
    name = outcome.value if NAME.fullmatch(str(outcome.value)) else "lookup_failed"
    return f"slot: unknown {name}", EXIT_NOT_WRITTEN


def lane_rounds(
    database: str,
    repo: str,
    pr: int,
    lane: str,
    runtime_context: str | None = None,
    *,
    store_check: Any = None,
    plugin_check: Any = None,
) -> Outcome:
    """Every receipt the ledger records for one pull request and lane, read only.

    Outcome("read", "<JSON list>"), or another state whose value is the name of
    why the rounds cannot be read (module docstring).
    """
    return with_ledger_runtime(
        runtime_context, plugin_check,
        lambda rg: _lane_rounds(rg, database, repo, pr, lane, store_check, plugin_check),
    )


def _lane_rounds(rg, database, repo, pr, lane, store_check, plugin_check) -> Outcome:
    read = _receipt_events(rg, database, repo, pr, "", store_check, plugin_check)
    if isinstance(read, Outcome):
        return read
    events, documents = read
    rounds = []
    for event in sorted(events, key=lambda event: event.id):
        payload = event.payload
        if payload["lane"] not in FALLBACK_LANES.get(lane, (lane,)):
            continue
        data = documents.get(event.id)
        if data is None or hashlib.sha256(data).hexdigest() != payload["doc_sha256"]:
            return skipped("receipt_doc_altered")
        rounds.append({
            "round": payload["round"], "head": payload["head"], "lane": payload["lane"],
            "verdict": payload["verdict"], "digest": payload["doc_sha256"], "event": event.id,
            "scratch": receipt_scratch(data, pr, payload["round"]),
        })
    return Outcome("read", json.dumps(rounds, separators=(",", ":")))


def receipt_scratch(data: bytes, pr: int, round_number: int) -> str | None:
    """The review scratch a receipt's own paths sit in, or None.

    A run's lane files are `<scratch>/pr-<n>-<lane>-r<round>.<...>`; a path of any
    other shape names no scratch.
    """
    document = json.loads(data.decode("utf-8"))
    failure = document.get("failure")
    failure = failure if isinstance(failure, dict) else {}
    for value in (document.get("result_path"), failure.get("raw_output_path"), failure.get("log_path")):
        if not isinstance(value, str) or SCRATCH_PATH_RE.fullmatch(value) is None:
            continue
        folder, name = os.path.split(value)
        if os.path.normpath(value) == value and re.match(
            rf"pr-{pr}-(?:sol|claude-empirical)-r{round_number}\.", name
        ):
            return folder
    return None


def rounds_line(outcome: Outcome) -> tuple[str, int]:
    """lane-rounds's one stdout line and its exit status."""
    if outcome.state == "read":
        return f"rounds: read {outcome.value}", EXIT_WRITTEN
    name = outcome.value if NAME.fullmatch(str(outcome.value)) else "lookup_failed"
    return f"rounds: unknown {name}", EXIT_NOT_WRITTEN


def retained_patch(repo, number, digest):
    """READY's read-only patch lookup, using the same admitted publication runtime."""
    database = os.environ.get("LEDGER_DB")
    if not database or not isinstance(digest, str) or DIGEST.fullmatch(digest) is None:
        return None

    def read(rg):
        records = rg.ledger_records.LedgerRecords(
            database, guard_patterns=toolkit_guard_patterns())
        rg.store.StoreCheck.shipped().check(records.database_paths())
        try:
            with records._open() as lg:
                item = rg.ledger_runtime.ledger_module("receipts").pr_item(
                    lg, f"https://github.com/{repo}/pull/{number}")
                return patch_document(rg, lg, item, records.root, digest)
        except sqlite3.Error:
            return None

    result = with_ledger_runtime(None, None, read)
    return result if type(result) is bytes else None


def _attach_reviewed_patch(rg, records, check, document, doc_path, item):
    """Retain the runner's original copy before the receipt event.

    The existing publication lock serializes reruns and concurrent publishers.
    Placement and attachment are content addressed: a stop after either step is
    safe to rerun, and a receipt never claims patch bytes supplied by a diff.
    """
    digest = document.get("reviewed_patch_sha256")
    if digest is None:
        return
    if not isinstance(digest, str) or DIGEST.fullmatch(digest) is None:
        rg.refusal.refuse("patch_sha256_mismatch", "reviewed patch digest")
    reader = toolkit_reader_module()
    directory = reader.RECEIPT_DIRECTORY.fullmatch(Path(doc_path).parent.name)
    lanes = (document["lane"], "sol") if document["lane"] == reader.FALLBACK_LANE else (document["lane"],)
    # The runner keeps its requested-lane namespace even when Sol falls back.
    # Siblings share that original stem; never search another lane's copies.
    if (directory is None or int(directory["round"]) != document["round"]
            or directory["row"] not in {f"pr-{document['pr']}-{lane}" for lane in lanes}):
        rg.refusal.refuse("receipt_doc_missing", "original reviewed patch directory")
    path = Path(doc_path).parents[2] / f"{directory['row']}-r{directory['round']}.patch"
    try:
        data = read_once(str(path))
    except OSError:
        rg.refusal.refuse("receipt_doc_missing", "original reviewed patch")
    if hashlib.sha256(data).hexdigest() != digest:
        rg.refusal.refuse("patch_sha256_mismatch", "original reviewed patch")
    if rg.ledger_runtime.ledger_module("credscan").scan(data):
        rg.refusal.refuse("doc_credential_shape", "reviewed patch")
    limit = rg.ledger_runtime.ledger_module("schema").DOC_PATH_LIMIT
    placed, failure = _place_ready(
        records.root, [(digest, data, digest)], limit, directory="reviewed-patch")
    if failure is not None:
        raise failure
    doc = rg.ledger_runtime.ledger_module("verbs.doc")
    with rg.receipt_writer.admitted_writer(records, check) as lg:
        for sha, _ in placed:
            event, _created = doc.attach_document(
                lg, item, os.path.join(records.root.path, "reviewed-patch", sha),
                role="other", by_path=True, harness="review-gate",
            )
            if event.payload.get("sha256") != digest:
                rg.refusal.refuse("patch_sha256_mismatch", "retained reviewed patch")


def write(
    database: str,
    doc: str,
    digest: str,
    item: str | None = None,
    runtime_context: str | None = None,
    *,
    store_check: Any = None,
    plugin_check: Any = None,
) -> Outcome:
    """Write the published document at `doc` to the ledger at `database`.

    `runtime_context` is None (the plugin from PATH) or "pythonpath" (the
    caller's PYTHONPATH names the plugin root; see the module docstring).
    `store_check` and `plugin_check` are review-gate StoreCheck objects; None
    is the shipped one (StoreCheck.shipped()). The command line never sets
    them: a test passes its own, built from Python, as review-gate's own
    tests do.
    """
    data = read_once(doc)
    if hashlib.sha256(data).hexdigest() != digest:
        return skipped("receipt_bytes_changed")
    try:
        shape = json.loads(data.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        shape = None
    if type(shape) is dict:
        if "pr" in shape and shape["pr"] is None:
            return skipped("design_pass_unsupported")
        if "base" not in shape:
            return skipped("receipt_base_missing")
    return with_ledger_runtime(
        runtime_context, plugin_check,
        lambda rg: _write(rg, database, data, item, store_check, plugin_check, doc),
    )


def with_ledger_runtime(runtime_context: str | None, plugin_check: Any, run: Any) -> Any:
    """`run(rg)` with the ledger runtime `write` and `check-outputs` share.

    Returns what `run` returns, or the Outcome that skips or refuses the
    runtime (see the module docstring); a review-gate refusal raised inside
    `run` is that refusal's Outcome too.
    """
    context = None
    if runtime_context is None:
        plugin = plugin_ledger()
        if plugin is None:
            return skipped("ledger_plugin_missing")
        _, root = plugin
        # The one ledger-hooks root review-gate may load, set before its first call.
        os.environ["PYTHONPATH"] = str(root)
    else:
        context = os.environ.get("PYTHONPATH", "")
        if not context_shape_valid(context):
            return refused("ledger_plugin_invalid")
    module = review_gate_loader()
    try:
        rg = review_gate(module)
    except module.ReviewGateRefusal as exc:
        return refused(exc.name)
    try:
        if context is not None:
            refusal = admit_context_root(rg, context, plugin_check)
            if refusal is not None:
                return refusal
        return run(rg)
    except rg.refusal.Refusal as exc:
        return refused(exc.name)


def _write(rg, database, data, item, store_check, plugin_check, doc) -> Outcome:
    patterns = publication_guard_patterns(rg)
    check = rg.store.StoreCheck.shipped() if store_check is None else store_check
    derived = rg.receipt_document.project_document(data, guard_patterns=patterns)
    url = f"https://github.com/{derived.fields['repo']}/pull/{derived.fields['pr']}"
    records = rg.ledger_records.LedgerRecords(
        database, plugin_check=plugin_check, guard_patterns=patterns)
    # Admission of the database folder before this writer creates its lock there.
    store = check.check(records.database_paths())
    descriptor = os.open(
        os.path.join(store, LOCK_NAME),
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        decision, value = resolve_item(rg, records, url, item)
        if decision == "skip":
            return skipped(value)
        _attach_reviewed_patch(rg, records, check, derived.document, doc, value)
        failure = None
        if "settled_from" in derived.document:
            try:
                _attach_settled(rg, records, check, derived.document, doc, value)
            except Exception as exc:
                why = _settle_why(exc)
                print(f"review_records: settle_output_{why}: {type(exc).__name__}", file=sys.stderr)
                failure = why
        try:
            written = rg.receipt_writer.write_receipt(data, records=records, store_check=check)
        except rg.refusal.Refusal as exc:
            if failure is not None:
                return _settle_outcome(failure)
            return refused(exc.name if isinstance(exc.name, str) else "record_failed")
        if failure is not None:
            return _settle_outcome(failure)
        state = "written" if written.appended else "already_recorded"
        return Outcome(state, str(written.event.id))
    finally:
        os.close(descriptor)



def _prepublish_request_valid(request: Any) -> bool:
    """True for exactly the request shape the module docstring states."""
    if type(request) is not dict or set(request) != {"outputs", "receipts"}:
        return False
    outputs, receipts = request["outputs"], request["receipts"]
    if type(outputs) is not list or type(receipts) is not list:
        return False
    for entry in outputs:
        if type(entry) is not dict or set(entry) != {"path", "sha256"}:
            return False
        path, digest = entry["path"], entry["sha256"]
        if type(path) is not str or not os.path.isabs(path):
            return False
        if type(digest) is not str or DIGEST.fullmatch(digest) is None:
            return False
    return all(
        type(entry) is dict and set(entry) == {"b64"} and type(entry["b64"]) is str
        for entry in receipts
    )


def _judge_output(entry: dict, limit: int, scan: Any) -> tuple[str, str] | None:
    """None when the output passes, else ("refused", why) or ("unjudged", name)."""
    try:
        fd = _open_nofollow(entry["path"], os.O_RDONLY)
        try:
            data = _read_capped(fd, limit + 1)
        finally:
            os.close(fd)
    except _SettleOutputError:
        return "unjudged", "output_symlink"
    except OSError:
        return "unjudged", "output_unreadable"
    # Before the digest: a capped read of a longer file never hashes to it.
    if len(data) > limit:
        return "refused", "oversize"
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        return "unjudged", "output_changed"
    if scan(data):
        return "refused", "credential_shape"
    return None


def _judge_receipt(entry: dict, limit: int, scan: Any) -> tuple[str, str] | None:
    try:
        data = base64.b64decode(entry["b64"], validate=True)
    except ValueError:
        return "unjudged", "receipt_unreadable"
    if len(data) > limit:
        return "refused", "oversize"
    if scan(data):
        return "refused", "credential_shape"
    return None


def _judge_request(rg: Any, request: dict, plugin_check: Any) -> str:
    """The one line for a valid request, judged by the admitted plugin's own rules."""
    check = rg.store.StoreCheck.shipped() if plugin_check is None else plugin_check
    rg.ledger_runtime.load_ledger(check)
    schema = rg.ledger_runtime.ledger_module("schema")
    scan = rg.ledger_runtime.ledger_module("credscan").scan
    refusal = unjudged = None
    for kind, judge, limit in (
        ("output", _judge_output, schema.DOC_PATH_LIMIT),
        ("receipt", _judge_receipt, schema.DOC_INLINE_LIMIT),
    ):
        for index, entry in enumerate(request[kind + "s"]):
            try:
                verdict = judge(entry, limit, scan)
            except Exception as exc:  # noqa: BLE001 - an entry not judged is never ok
                print(f"review_records: check_failed: {type(exc).__name__}", file=sys.stderr)
                verdict = "unjudged", "check_failed"
            if verdict is None:
                continue
            state, value = verdict
            if state == "refused":
                refusal = refusal or f"prepublish: refused {kind} {index} {value}"
            else:
                unjudged = unjudged or f"prepublish: unjudged {value}"
    return refusal or unjudged or PREPUBLISH_OK


def check_outputs(request: Any, runtime_context: str | None = None, *, plugin_check: Any = None) -> str:
    """The `check-outputs` line for `request`; `plugin_check` is as write()'s."""
    if not _prepublish_request_valid(request):
        return "prepublish: unjudged request_invalid"
    result = with_ledger_runtime(
        runtime_context, plugin_check, lambda rg: _judge_request(rg, request, plugin_check)
    )
    if isinstance(result, Outcome):
        return f"prepublish: unjudged {result.value}"
    return result


def check_main(runtime_context: str | None) -> int:
    try:
        request = json.load(sys.stdin)
    except (ValueError, RecursionError):
        request = None
    try:
        line = check_outputs(request, runtime_context)
    except Exception as exc:  # noqa: BLE001 - every other failure is check_failed
        print(f"review_records: check_failed: {type(exc).__name__}", file=sys.stderr)
        line = "prepublish: unjudged check_failed"
    print(line)
    return EXIT_WRITTEN if line == PREPUBLISH_OK else EXIT_NOT_WRITTEN


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="review_records.py", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("export-guard-patterns", allow_abbrev=False)
    command = commands.add_parser("write", allow_abbrev=False)
    command.add_argument("--db", required=True)
    command.add_argument("--doc", required=True)
    command.add_argument("--sha256", required=True)
    command.add_argument("--item")
    prepublish = commands.add_parser("check-outputs", allow_abbrev=False)
    slot = commands.add_parser("recorded-slot", allow_abbrev=False)
    for name in ("--db", "--repo", "--pr", "--lane", "--round", "--head"):
        slot.add_argument(name, required=True)
    rounds = commands.add_parser("lane-rounds", allow_abbrev=False)
    for name in ("--db", "--repo", "--pr", "--lane"):
        rounds.add_argument(name, required=True)
    for verb in (command, prepublish, slot, rounds):
        verb.add_argument(
            "--runtime-context", choices=["pythonpath"],
            help="take the ledger-hooks plugin root from this process's PYTHONPATH, not PATH",
        )
    args = parser.parse_args(argv)
    if args.command in ("recorded-slot", "lane-rounds"):
        if not os.path.isabs(args.db):
            parser.error("--db must be an absolute path")
        if REPO_RE.fullmatch(args.repo) is None:
            parser.error("--repo must be owner/name")
        for name in ("pr", "round") if args.command == "recorded-slot" else ("pr",):
            if re.fullmatch(r"[1-9][0-9]{0,8}", getattr(args, name)) is None:
                parser.error(f"--{name} must be a positive integer")
            setattr(args, name, int(getattr(args, name)))
        if LANE_RE.fullmatch(args.lane) is None:
            parser.error("--lane is not a lane name")
        if args.command == "recorded-slot" and HEAD_RE.fullmatch(args.head) is None:
            parser.error("--head must be 40 lowercase hex digits")
        return args
    if args.command != "write":
        return args
    if not os.path.isabs(args.doc):
        parser.error("--doc must be an absolute path")
    if DIGEST.fullmatch(args.sha256) is None:
        parser.error("--sha256 must be 64 lowercase hex digits")
    if args.item is not None and not item_valid(args.item):
        parser.error(f"--item is not a valid item id: {args.item!r}")
    return args


def main(argv: list[str] | None = None) -> int:
    # The checkout may sit inside a reviewed worktree, which must stay clean.
    sys.dont_write_bytecode = True
    args = parse(sys.argv[1:] if argv is None else argv)
    if args.command == "export-guard-patterns":
        try:
            policy = {"version": 1, "patterns": toolkit_guard_patterns()}
            text = json.dumps(policy, ensure_ascii=False, separators=(",", ":"))
        except (ImportError, OSError, ValueError) as exc:
            print(f"review_records: cannot export guard policy: {exc}", file=sys.stderr)
            return EXIT_NOT_WRITTEN
        sys.stdout.buffer.write(text.encode("utf-8") + b"\n")
        return EXIT_WRITTEN
    if args.command == "check-outputs":
        return check_main(args.runtime_context)
    if args.command == "recorded-slot":
        try:
            outcome = recorded_slot(args.db, args.repo, args.pr, args.lane, args.round, args.head,
                                    args.runtime_context)
        except Exception as exc:  # noqa: BLE001 - every other failure is lookup_failed
            print(f"review_records: lookup_failed: {type(exc).__name__}", file=sys.stderr)
            outcome = skipped("lookup_failed")
        line, code = slot_line(outcome)
        print(line)
        return code
    if args.command == "lane-rounds":
        try:
            outcome = lane_rounds(args.db, args.repo, args.pr, args.lane, args.runtime_context)
        except Exception as exc:  # noqa: BLE001 - every other failure is lookup_failed
            print(f"review_records: lookup_failed: {type(exc).__name__}", file=sys.stderr)
            outcome = skipped("lookup_failed")
        line, code = rounds_line(outcome)
        print(line)
        return code
    relative = relative_name(args.doc)
    try:
        outcome = write(args.db, args.doc, args.sha256, args.item, args.runtime_context)
    except Exception as exc:  # noqa: BLE001 - every other failure is record_failed
        print(f"review_records: record_failed: {type(exc).__name__}", file=sys.stderr)
        outcome = refused("record_failed")
    print(outcome.line(relative))
    return outcome.exit_code()


if __name__ == "__main__":
    raise SystemExit(main())
