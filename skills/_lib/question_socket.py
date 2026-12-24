"""Neutral continuation core as used by the question socket.

The broker in launchd-kit/continuation.py imports this core; the source drift
test pins its remaining standalone definitions until that migration finishes.
Callers supply the landed-answer predicate. Importing reads no configuration
and starts no work.

Version-one reports carry live QuestionRef ids and an explicit ISO-8601 clock.
Adapters re-read those records on every composition, skipping absent records as
``no-record``; render and report must share that composition path. Only open
mints. Render and status neither send nor retain state. Adapter status stamps
contain presence only, never credential values. Adapter home/environment context
is supplied at construction, not read from the process by these operations.
"""

import dataclasses
import errno
import fcntl
import json
import os
import re
import stat as statmod
import time
import uuid
from datetime import datetime, timezone
import importlib.util
import subprocess as _subprocess
import sys as _sys
from pathlib import Path

#: Refuse anything implausible as a herald record before parsing it.
MAX_RECORD_BYTES = 64 * 1024

#: § 3.5 — the continuation seat's whole write scope. `stamp-receipt` is Stage
#: 1's no-op payload. Everything absent from this list (merge, deploy, secrets,
#: launchd, push) is refused at READ time, so a planted registration cannot
#: widen the seat.
ALLOWED_VERBS = frozenset({
    "kickoff",
    "stamp-receipt",
    "spec-draft",
    "ticket-write",
    "sot-question",
    "sot-decision",
    "re-pitch",
})
#: model-routing § Session seats: never Fable headless. Substring match, so
#: `claude-fable-5[1m]` and any future variant are caught too.
FORBIDDEN_MODEL_MARKS = ("fable",)


KICKOFF_TYPES = ("CHART", "ROLL", "SWEEP", "MERGE")
AUTO_FIRE_KICKOFF_TYPES = frozenset({"ROLL"})


#: CA4 (`sharpen-bridge-and-omp-seats-2026-09-04.md` must-do 9 — "the bridge's
#: kickoff is harness-neutral"): the harness a ROLL kickoff's consumer should
#: exec. A closed enum on purpose: an unknown value is refused at
#: registration time (§3 seam 3 of this row's contract), never silently
#: defaulted. `claude` is every registration this module wrote before this
#: change, and every register/kickoff call that omits `--harness` today, so
#: adding this constant changes no existing behavior on its own.
HARNESSES = ("claude", "omp")
DEFAULT_HARNESS = "claude"
VALID_OMP_THINKING_LEVELS = ("auto", "minimal", "low", "medium", "high", "xhigh", "max", "off")

#: herald's own record-filename pattern (`src/ask-store.ts`). Every path this
#: module builds is derived from an id that matched it, so no caller-supplied
#: string ever reaches a path join.
ASK_ID_RE = re.compile(r"^[0-9a-f-]{36}$")

STATE_FILE_RE = re.compile(r"^([0-9a-f-]{36})\.v([0-9]+)\.json$")


class ContinuationError(Exception):
    """A caller/config error. Distinct from a Refusal, which is data."""


@dataclasses.dataclass(frozen=True)
class Refusal:
    """A validation failure, as data. `code` is the stable identifier: it is what
    the tests assert on, what the alert record carries, and what the wrapper puts
    in the Discord line."""

    code: str
    message: str
    ask_id: str = ""
    severity: str = "red"


@dataclasses.dataclass(frozen=True)
class Registration:
    """§ 3.1's typed registration, as read back off disk and validated."""

    ask_id: str
    row_key: str
    repo: str
    cwd: str
    session_id: str
    expires_at: float
    allowed_verbs: tuple
    model: str
    created_at: str
    kickoff_type: str = ""
    auto_fire_eligible: bool = False
    #: CA4: defaults to `claude` so a pre-existing registration written before
    #: this row (on disk with no `harness` key at all) reads back exactly as
    #: it always did — a missing field is backward-compat, not a refusal.
    harness: str = DEFAULT_HARNESS
    #: CD9: OMP thinking level passthrough (e.g. minimal, low, medium, high).
    thinking: str = None
    question_id: str = None

    def is_stale(self, now):
        return now >= self.expires_at


@dataclasses.dataclass(frozen=True)
class State:
    """One row of the CAS state machine, § 3.3.

    `revision` is the CAS token: a writer that read revision N may only create
    revision N+1, and the filesystem decides who gets to.

    `phase` is the ratified three-state progression plus one terminal-ish state
    the acceptance criteria require: `parked`. A TTL lapse and a tripped breaker
    are neither "claimed" nor "acted", and collapsing them into either would
    make a degraded row indistinguishable from a completed one. Parked is not a
    dead end — a scheduled session may still consume a TTL-parked row, which is
    exactly the "degrade to (A) park-and-carry" the brief asks for.
    """

    ask_id: str
    phase: str = "pending"
    revision: int = 0
    answer_hash: str = ""
    continuation_id: str = ""
    lease_expires_at: float = None
    attempts: dict = dataclasses.field(default_factory=dict)
    parked_reason: str = ""
    consumer: str = ""
    updated_at: str = ""

    def replace(self, **kw):
        if "attempts" not in kw:
            kw["attempts"] = dict(self.attempts)
        return dataclasses.replace(self, **kw)

    def attempts_on(self, now):
        return int(self.attempts.get(day_key(now), 0))

    def lease_is_live(self, now):
        return self.lease_expires_at is not None and now < self.lease_expires_at

    def to_json(self):
        return {
            "askId": self.ask_id,
            "phase": self.phase,
            "revision": self.revision,
            "answerHash": self.answer_hash,
            "continuationId": self.continuation_id,
            "leaseExpiresAt": self.lease_expires_at,
            "attempts": dict(self.attempts),
            "parkedReason": self.parked_reason,
            "consumer": self.consumer,
            "updatedAt": self.updated_at,
        }

    @classmethod
    def from_json(cls, body):
        return cls(
            ask_id=body["askId"],
            phase=body["phase"],
            revision=int(body["revision"]),
            answer_hash=body.get("answerHash", ""),
            continuation_id=body.get("continuationId", ""),
            lease_expires_at=body.get("leaseExpiresAt"),
            attempts=dict(body.get("attempts", {})),
            parked_reason=body.get("parkedReason", ""),
            consumer=body.get("consumer", ""),
            updated_at=body.get("updatedAt", ""),
        )


@dataclasses.dataclass(frozen=True)
class ClaimOutcome:
    kind: str
    state: State = None
    refusal: Refusal = None


def day_key(now):
    """The chain cap is per ask per DAY (§ 10 Q2), in the wrapper's pinned local
    timezone — the same calendar day a human means when they read the alert."""
    return time.strftime("%Y-%m-%d", time.localtime(now))


def now_iso(now):
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") \
        + "%03dZ" % (int(now * 1000) % 1000)


def parse_iso(raw):
    """ISO-8601 -> epoch seconds, or None. Timezone-aware only: herald always
    writes `Z`, and guessing a zone for a naive stamp would silently move an
    expiry by hours."""
    if not isinstance(raw, str) or not raw:
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.timestamp()


def _open_nofollow(path, symlink_code, missing_code, ask_id, what, dir_fd=None, leaf=None):
    """Open a file the way a trust boundary demands: no symlink traversal, a
    regular file, owned by us, and unreadable/unwritable to anyone else.

    Returns (fd, None) or (None, Refusal). Ownership and mode are checked on the
    FD (fstat), not the path, so nothing can be swapped between the check and
    the read.

    If `dir_fd` is given (from `_open_dir_nofollow`, still open), `leaf` is
    opened relative to THAT fd instead of `path` being re-walked as a string.
    O_NOFOLLOW on the leaf alone only refuses a symlinked leaf; it says
    nothing about a PARENT directory swapped for a symlink between the
    parent's own check and this open -- resolving against the already-verified
    fd is what closes that window (codex high-effort review, 2026-08-30,
    finding 1). `path` is kept only for the refusal messages.

    The open is O_NONBLOCK: a blocking open of a FIFO waits for a writer that
    may never come, so a FIFO planted at the path would hang the caller before
    the regular-file refusal below could run (EOR32). The flag is cleared again
    once the fd is known to be a regular file, so callers read it as before.
    """
    target = leaf if dir_fd is not None else path
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            return None, Refusal(symlink_code, "%s is a symlink: %s" % (what, path), ask_id)
        if exc.errno == errno.ENOENT:
            return None, Refusal(missing_code, "no %s at %s" % (what, path), ask_id)
        return None, Refusal(missing_code, "cannot open %s: %s" % (path, exc), ask_id)
    info = os.fstat(fd)
    prefix = symlink_code.rsplit("_", 1)[0]
    if not statmod.S_ISREG(info.st_mode):
        os.close(fd)
        return None, Refusal(prefix + "_not_regular", "%s is not a regular file" % what, ask_id)
    if info.st_uid != os.geteuid():
        os.close(fd)
        return None, Refusal(prefix + "_owner",
                             "%s is owned by uid %d, not %d" % (what, info.st_uid, os.geteuid()),
                             ask_id)
    if info.st_mode & 0o077:
        os.close(fd)
        return None, Refusal(prefix + "_mode",
                             "%s is mode %s; group/other access is refused" % (
                                 what, oct(info.st_mode & 0o777)), ask_id)
    if info.st_size > MAX_RECORD_BYTES:
        os.close(fd)
        return None, Refusal(prefix + "_too_large",
                             "%s is %d bytes; refusing to parse" % (what, info.st_size), ask_id)
    try:
        fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) & ~os.O_NONBLOCK)
    except OSError:
        os.close(fd)
        raise
    return fd, None


def _read_json_nofollow(path, symlink_code, missing_code, malformed_code, ask_id, what,
                        dir_fd=None, leaf=None):
    fd, refusal = _open_nofollow(path, symlink_code, missing_code, ask_id, what,
                                 dir_fd=dir_fd, leaf=leaf)
    if refusal is not None:
        return None, refusal
    try:
        with os.fdopen(fd, "r") as handle:
            raw = handle.read()
    except OSError as exc:
        return None, Refusal(malformed_code, "cannot read %s: %s" % (path, exc), ask_id)
    try:
        body = json.loads(raw)
    except ValueError as exc:
        return None, Refusal(malformed_code, "%s is not JSON: %s" % (what, exc), ask_id)
    if not isinstance(body, dict):
        return None, Refusal(malformed_code, "%s is not a JSON object" % what, ask_id)
    return body, None


def _open_dir_nofollow(path, code, ask_id, what):
    """Open a directory O_NOFOLLOW and verify ownership/mode on the FD -- the
    same discipline as every file read below. Returns (fd, None), and THE
    CALLER MUST CLOSE THE FD, or (None, Refusal).

    Handing the fd back (instead of checking-then-closing) is what lets a
    caller resolve a child file with `dir_fd=`, so the child open resolves
    against the fd that was just verified rather than re-walking the path as
    a string. A directory that anyone may write to is a directory anyone may
    plant a file in, which would defeat every per-file check below it -- and a
    parent directory swapped for a symlink in the gap between "checked" and
    "opened by path a second time" is exactly the TOCTOU window closing that
    gap prevents (codex high-effort review, 2026-08-30, finding 1).
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    except OSError as exc:
        return None, Refusal(code, "cannot open %s directory %s: %s" % (what, path, exc), ask_id)
    info = os.fstat(fd)
    if info.st_uid != os.geteuid():
        os.close(fd)
        return None, Refusal(code, "%s directory is owned by uid %d" % (what, info.st_uid), ask_id)
    if info.st_mode & 0o022:
        os.close(fd)
        return None, Refusal(code, "%s directory is mode %s; group/other-writable" % (
            what, oct(info.st_mode & 0o777)), ask_id)
    return fd, None


def _atomic_write(path, body, mode=0o600, exclusive=True):
    """Stage, fsync, then link into place. `link` (not `rename`) because it
    fails EEXIST instead of clobbering — write-once is the point, and it is also
    what makes the CAS a CAS."""
    directory = os.path.dirname(path)
    staged = os.path.join(directory, ".%s.%s.tmp" % (os.path.basename(path), uuid.uuid4().hex))
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(staged, path)
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                if exclusive:
                    raise ContinuationError("refusing to overwrite %s: written once" % path)
                return False
            raise
    finally:
        try:
            os.unlink(staged)
        except OSError:
            pass
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass  # a durability downgrade across a power cut, not a lost write
    return True


def _ensure_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def registrations_dir(root):
    return os.path.join(root, "registrations")


def validate_registration_fields(fields, *, forbidden_model_marks):
    """Policy validation, for the front door. Returns a Refusal or None.

    Kept separate from `write_registration` on purpose: the writer does shape
    checks only, because the enforcement point is the READ side (a planted file
    never went through any writer). This function exists so the CLI can refuse a
    bad registration before it is written rather than at consume time.
    """
    verbs = fields.get("allowed_verbs") or []
    if not verbs or not set(verbs) <= ALLOWED_VERBS:
        return Refusal("verb_not_allowed",
                       "allowed_verbs %r is not within the least-privilege seat %r" % (
                           sorted(verbs), sorted(ALLOWED_VERBS)),
                       fields.get("ask_id", ""))
    model = (fields.get("model") or "").strip()
    if not model:
        return Refusal("model_forbidden", "the continuation seat must be pinned",
                       fields.get("ask_id", ""))
    if any(mark in model.lower() for mark in forbidden_model_marks):
        return Refusal("model_forbidden",
                       "%s is a Fable seat; headless continuations are never Fable" % model,
                       fields.get("ask_id", ""))
    kickoff_type = fields.get("kickoff_type")
    if kickoff_type is not None and kickoff_type not in KICKOFF_TYPES:
        return Refusal("kickoff_type_invalid",
                       "kickoff_type %r is not one of %r" % (
                           kickoff_type, list(KICKOFF_TYPES)),
                       fields.get("ask_id", ""))
    # CA4 seam 3: an unknown harness is refused here, at the front door,
    # rather than silently coerced to the default — `fields.get("harness")`
    # is None only when the caller never named one at all (register's CLI
    # carries no --harness flag, and neither did any kickoff call before this
    # row), which is the one case that legitimately falls through to
    # DEFAULT_HARNESS in `_registration_body` below.
    harness = fields.get("harness")
    if harness is not None and harness not in HARNESSES:
        return Refusal("harness_invalid",
                       "harness %r is not one of %r; refusing rather than "
                       "silently defaulting" % (harness, list(HARNESSES)),
                       fields.get("ask_id", ""))
    thinking = fields.get("thinking")
    if thinking is not None and thinking not in VALID_OMP_THINKING_LEVELS:
        return Refusal("thinking_invalid",
                       "thinking %r is not one of %r" % (
                           thinking, list(VALID_OMP_THINKING_LEVELS)),
                       fields.get("ask_id", ""))
    return None


def _registration_body(fields, phase=None):
    ask_id = fields.get("ask_id", "")
    if not ASK_ID_RE.match(ask_id or ""):
        raise ContinuationError("ask id %r is not a herald record id" % ask_id)
    required = ("row_key", "repo", "cwd", "session_id", "expires_at", "model")
    for name in required:
        if not str(fields.get(name, "")).strip():
            raise ContinuationError("registration field %r is required" % name)
    if not isinstance(fields.get("allowed_verbs"), (list, tuple)):
        raise ContinuationError("allowed_verbs must be a list")
    registration = {
        "askId": ask_id,
        "rowKey": fields["row_key"],
        "repo": fields["repo"],
        "cwd": fields["cwd"],
        "sessionId": fields["session_id"],
        "expiresAt": fields["expires_at"],
        "allowedVerbs": list(fields["allowed_verbs"]),
        "model": fields["model"],
        "createdAt": fields.get("created_at") or now_iso(time.time()),
        # CA4: always stored, on register AND kickoff records alike, so every
        # reader (this module's own `load_registration`, and elicitation.py's
        # independent `load_ready_registration`) can echo it back without a
        # second code path for "the field is just absent". Validated already,
        # at the front door (`validate_registration_fields`), by the time this
        # runs — an unrecognized value never reaches this line.
        #
        # D8 (codex-review fix #3, applied here too for the same reason):
        # `fields.get("harness") or DEFAULT_HARNESS` would treat an explicit
        # falsy value (`""`, `False`, `0`) the same as a genuinely absent key.
        # `validate_registration_fields`'s own `is not None` check (not `or`)
        # already refuses a falsy-but-present value before this function ever
        # runs, so this is not independently reachable through the public
        # API today -- fixed anyway, so this line cannot become the same bug
        # again the day something calls `_registration_body` a different way.
        "harness": fields["harness"] if fields.get("harness") is not None else DEFAULT_HARNESS,
    }
    kickoff_type = fields.get("kickoff_type")
    if kickoff_type is not None:
        registration["kickoffType"] = kickoff_type
        registration["autoFireEligible"] = kickoff_type in AUTO_FIRE_KICKOFF_TYPES
    if phase is not None:
        registration["phase"] = phase
    if fields.get("thinking"):
        registration["thinking"] = fields["thinking"]
    if "question_id" in fields:
        if type(fields["question_id"]) is not str or not fields["question_id"]:
            raise ContinuationError("question_id must be a nonempty string")
        registration["questionId"] = fields["question_id"]
    return {
        "version": 1,
        "registration": registration,
    }


def write_registration(root, fields):
    """Write the immutable registration for one ask. Shape checks only (see
    validate_registration_fields). Write-once: a second call raises."""
    body = _registration_body(fields)
    ask_id = fields["ask_id"]
    path = os.path.join(_ensure_dir(registrations_dir(root)), ask_id + ".json")
    _atomic_write(path, json.dumps(body, indent=2) + "\n")
    return path


def load_registration(root, ask_id, now):
    """Read one registration back. Returns a Registration or a Refusal.

    Staleness is NOT a refusal here: expiry is the TTL clock, and what a lapsed
    TTL means depends on who is asking (the watcher parks; a scheduled session
    is the degrade path). The caller decides — see CasStore.claim.
    """
    if not ASK_ID_RE.match(ask_id or ""):
        return Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, "")
    directory = registrations_dir(root)
    if not os.path.isdir(directory):
        return Refusal("registration_unbound", "no registration store at %s" % directory, ask_id)
    dir_fd, refusal = _open_dir_nofollow(directory, "registrations_dir_mode", ask_id, "registrations")
    if refusal is not None:
        return refusal
    try:
        leaf = ask_id + ".json"
        path = os.path.join(directory, leaf)
        body, refusal = _read_json_nofollow(
            path, "registration_symlink", "registration_unbound", "registration_malformed",
            ask_id, "registration", dir_fd=dir_fd, leaf=leaf)
    finally:
        os.close(dir_fd)
    if refusal is not None:
        return refusal

    def malformed(why):
        return Refusal("registration_malformed", "%s: %s" % (path, why), ask_id)

    if body.get("version") != 1:
        return malformed("unknown version %r" % body.get("version"))
    record = body.get("registration")
    if not isinstance(record, dict):
        return malformed("no registration body")
    text_fields = ("askId", "rowKey", "repo", "cwd", "sessionId", "expiresAt", "model")
    for name in text_fields:
        if not isinstance(record.get(name), str) or not record[name].strip():
            return malformed("field %r must be a non-empty string" % name)
    if record["askId"] != ask_id:
        return malformed("registration names ask %s" % record["askId"])
    verbs = record.get("allowedVerbs")
    if not isinstance(verbs, list) or not all(isinstance(v, str) for v in verbs):
        return malformed("allowedVerbs must be a list of strings")
    expires = parse_iso(record["expiresAt"])
    if expires is None:
        return malformed("expiresAt %r is not a timezone-aware ISO-8601 stamp" % record["expiresAt"])
    if not verbs or not set(verbs) <= ALLOWED_VERBS:
        return Refusal("verb_not_allowed",
                       "%s claims verbs %r outside the least-privilege seat" % (path, sorted(verbs)),
                       ask_id)
    if any(mark in record["model"].lower() for mark in FORBIDDEN_MODEL_MARKS):
        return Refusal("model_forbidden",
                       "%s pins %s; headless continuations are never Fable" % (path, record["model"]),
                       ask_id)
    kickoff_type = record.get("kickoffType", "")
    if kickoff_type and kickoff_type not in KICKOFF_TYPES:
        return Refusal("kickoff_type_invalid",
                       "%s names unknown kickoff type %r" % (path, kickoff_type), ask_id)
    auto_fire_eligible = record.get("autoFireEligible", False)
    if not isinstance(auto_fire_eligible, bool):
        return malformed("autoFireEligible must be a boolean")
    if auto_fire_eligible != (kickoff_type in AUTO_FIRE_KICKOFF_TYPES):
        return Refusal("kickoff_auto_fire_invalid",
                       "%s has an invalid auto-fire policy for %r" % (path, kickoff_type), ask_id)
    # CA4 seam 3 (read side): a record with no `harness` key at all is every
    # registration this module wrote before this row — that is backward
    # compat, not a refusal, so it defaults. A record that NAMES a value
    # outside the closed enum (hand-planted, or written by some future,
    # unreviewed caller) is refused here exactly like an unknown kickoffType
    # is above, never coerced.
    harness = record.get("harness", DEFAULT_HARNESS)
    if not isinstance(harness, str) or harness not in HARNESSES:
        return Refusal("harness_invalid",
                       "%s pins harness %r, which is not one of %r" % (
                           path, harness, list(HARNESSES)), ask_id)
    if not os.path.isdir(record["cwd"]):
        return Refusal("registration_cwd_missing",
                       "registered cwd %s no longer exists" % record["cwd"], ask_id)
    question_id = record.get("questionId", ask_id)
    if type(question_id) is not str or not question_id:
        return malformed("questionId must be a nonempty string")
    return Registration(
        ask_id=ask_id,
        row_key=record["rowKey"],
        repo=record["repo"],
        cwd=record["cwd"],
        session_id=record["sessionId"],
        expires_at=expires,
        allowed_verbs=tuple(verbs),
        model=record["model"],
        created_at=record.get("createdAt", ""),
        kickoff_type=kickoff_type,
        auto_fire_eligible=auto_fire_eligible,
        harness=harness,
        thinking=record.get("thinking"),
        question_id=question_id,
    )


class CasStore:
    """§ 3.3. One durable compare-and-swap machine per ask, shared by EVERY
    consumer — the watcher, a scheduled session, and any future one.

    The CAS is a linked revision file: a writer holding revision N stages its
    successor and `os.link`s it to `<ask>.v<N+1>.json`. `link` is atomic and
    fails EEXIST, so of any number of racers exactly one advances the row, and
    it does so without a lock daemon, a database, or a heartbeat. Old revisions
    are kept: they are the row's audit trail and cost bytes.
    """

    def __init__(self, root):
        self.root = root
        self.dir = os.path.join(root, "state")

    def read(self, ask_id):
        if not os.path.isdir(self.dir):
            return State(ask_id=ask_id)
        # This directory is the module's own -- never externally written --
        # but it is also the exact state the exactly-once guarantee rests on,
        # so it gets the SAME O_NOFOLLOW + ownership/mode discipline as every
        # other read in this file, not an exemption (found in independent
        # review, 2026-08-30, distinct from codex's three findings; a bare
        # `open()` here was the one file-read in the module that skipped it).
        dir_fd, refusal = _open_dir_nofollow(self.dir, "state_dir_mode", ask_id, "state")
        if refusal is not None:
            raise ContinuationError(refusal.message)
        try:
            best = None
            for name in os.listdir(self.dir):
                match = STATE_FILE_RE.match(name)
                if match is None or match.group(1) != ask_id:
                    continue
                revision = int(match.group(2))
                if best is None or revision > best:
                    best = revision
            if best is None:
                return State(ask_id=ask_id)
            leaf = "%s.v%d.json" % (ask_id, best)
            body, refusal = _read_json_nofollow(
                os.path.join(self.dir, leaf), "state_symlink", "state_missing", "state_malformed",
                ask_id, "state revision", dir_fd=dir_fd, leaf=leaf)
        finally:
            os.close(dir_fd)
        if refusal is not None:
            raise ContinuationError(refusal.message)
        return State.from_json(body["state"])

    def cas_write(self, expected, new):
        """Advance `expected.revision` -> +1. False means another consumer got
        there first; the caller must re-read rather than retry blindly."""
        _ensure_dir(self.dir)
        revision = expected.revision + 1
        committed = new.replace(revision=revision, updated_at=now_iso(time.time()))
        path = os.path.join(self.dir, "%s.v%d.json" % (expected.ask_id, revision))
        body = json.dumps({"version": 1, "state": committed.to_json()}, indent=2) + "\n"
        return _atomic_write(path, body, exclusive=False)

    # --- the transition rules ------------------------------------------------ #
    def claim(self, registration, envelope, consumer, now, cap, lease_secs):
        state = self.read(registration.ask_id)

        if state.phase == "acted":
            if state.answer_hash == envelope.answer_hash:
                return ClaimOutcome("already_acted", state)
            return ClaimOutcome("refused", state, Refusal(
                "acted_hash_mismatch",
                "ask %s was already acted on a different answer; refusing to act twice" % (
                    registration.ask_id),
                registration.ask_id))

        if (state.phase == "parked" and state.parked_reason == "chain_cap"
                and state.attempts_on(now) >= cap):
            # Still tripped. The cap is per DAY (§ 10 Q2), so a breaker-parked
            # row recovers on its own when the day rolls — deliberately the only
            # automatic recovery there is: a breaker a consumer can reset is not
            # a breaker.
            return ClaimOutcome("breaker", state)

        # Every other parked row falls through to the TTL and cap gates below,
        # which decide afresh. That is what makes `parked` a degrade rather than
        # a dead end: a TTL-parked row stays parked for the watcher (the gate
        # re-fires) and is exactly what a scheduled session picks up (§ 3,
        # option A), still through the CAS, so exactly-once survives the handover.

        if state.phase == "claimed" and state.lease_is_live(now):
            return ClaimOutcome("held_by_other", state)

        # TTL: inside it the watcher may auto-continue; past it the row degrades
        # to next-session pickup. The registration and the answer are left
        # exactly as they are — nothing is consumed and nothing is lost.
        if consumer == "watcher" and registration.is_stale(now):
            if state.phase != "parked":
                self.cas_write(state, state.replace(
                    phase="parked", parked_reason="ttl_lapsed", consumer=consumer,
                    lease_expires_at=None))
            return ClaimOutcome("parked_ttl", self.read(registration.ask_id))

        if state.attempts_on(now) >= cap:
            if state.phase != "parked":
                self.cas_write(state, state.replace(
                    phase="parked", parked_reason="chain_cap", consumer=consumer,
                    lease_expires_at=None))
            return ClaimOutcome("breaker", self.read(registration.ask_id))

        attempts = dict(state.attempts)
        attempts[day_key(now)] = state.attempts_on(now) + 1
        claimed = state.replace(
            phase="claimed",
            answer_hash=envelope.answer_hash,
            continuation_id=uuid.uuid4().hex,
            lease_expires_at=now + lease_secs,
            attempts=attempts,
            parked_reason="",
            consumer=consumer,
        )
        if not self.cas_write(state, claimed):
            return ClaimOutcome("lost_race", self.read(registration.ask_id))
        return ClaimOutcome("claimed", claimed.replace(revision=state.revision + 1))

    def finish(self, claimed, phase, parked_reason=""):
        """Move a row we hold out of `claimed`. False means the lease was taken
        from us mid-payload (only possible past the lease), which the caller
        must treat as a possible double-act and alert on."""
        current = self.read(claimed.ask_id)
        if current.continuation_id != claimed.continuation_id:
            return False
        return self.cas_write(current, current.replace(
            phase=phase,
            parked_reason=parked_reason,
            lease_expires_at=None if phase != "claimed" else current.lease_expires_at,
        ))


def pending_asks(root, landed_answer, include_parked=False):
    """Every ask that has BOTH a registration and a landed answer, and has not
    been acted. The watcher loops over this; so does a scheduled session."""
    directory = registrations_dir(root)
    if not os.path.isdir(directory):
        return []
    store = CasStore(root)
    out = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        ask_id = name[:-len(".json")]
        if not ASK_ID_RE.match(ask_id):
            continue
        if not landed_answer(ask_id):
            continue
        state = store.read(ask_id)
        if state.phase == "acted":
            continue
        if state.phase == "parked" and not include_parked:
            continue
        out.append(ask_id)
    return out


# Version-one socket values contain only JSON objects, arrays and scalars.
# Optional fields are explicit nulls; these schemas never fill missing fields.
_TEXT = "text"
_ID = "id"
_TIME = "timestamp"
_OPTION = {"key": _ID, "label": _TEXT, "detail": ("nullable", _TEXT),
           "recommended": bool}
_PROBLEM = {"code": _ID, "message": _TEXT}
_QUESTION = {
    "version": ("literal", 1), "question_id": _ID, "item_id": _ID,
    "row_key": _ID, "question": _TEXT, "scope": _TEXT,
    "options": ("array", _OPTION), "row_default": _TEXT, "repo": _ID,
    "cwd": _ID, "session_id": _ID, "model": _ID,
    "allowed_verbs": ("array", _ID), "ttl_seconds": int, "default_option_key": _ID,
}
_OPENED = {
    "version": ("literal", 1), "question_id": _ID, "transport_id": _ID,
    "question": _TEXT, "options": ("array", _OPTION), "default_option_key": _ID,
    "free_text_allowed": bool, "created_at": _TIME, "expires_at": _TIME,
}
_ANSWER = {
    "version": ("literal", 1), "question_id": _ID,
    "transport_id": ("nullable", _ID), "option_key": ("nullable", _ID),
    "option_label": ("nullable", _TEXT), "notes": ("array", _TEXT),
    "recorded_at": ("nullable", _TIME), "nonce": ("nullable", _ID),
    "user_id": ("nullable", _ID), "channel_id": ("nullable", _ID),
    "answer_hash": ("nullable", _ID),
    "disposition": ("enum", "NO_ANSWER", "BIND", "BIND_WITH_TWEAK", "PARK_BOTH",
                    "NOTE_ONLY", "REPORT_ONLY", "TIMED_OUT", "REFUSED"),
    "problems": ("array", _PROBLEM), "applied": ("literal", False),
}
_QUESTION_REF = {"question_id": _ID, "transport_id": _ID}
_REPORT = {"version": ("literal", 1), "banner": _TEXT, "summary": _TEXT,
           "full_close": _TEXT, "now": _TIME, "questions": ("array", _QUESTION_REF)}
_DELIVERY = {
    "version": ("literal", 1),
    "kind": ("enum", "delivered", "refused", "unknown", "unconfigured"),
    "ok": bool, "attempts": int, "message_id": ("nullable", _ID),
    "error": ("nullable", _TEXT), "elisions": ("array", _TEXT),
    "skipped": ("array", {"question_id": _ID, "reason": _ID}),
    "log": ("array", _TEXT),
    "fails_close": ("literal", False),
}
_RENDERED = {
    "version": ("literal", 1), "kind": ("enum", "rendered", "refused"),
    "content": ("nullable", _TEXT), "attached": ("array", _QUESTION_REF),
    "elisions": ("array", _TEXT),
    "skipped": ("array", {"question_id": _ID, "reason": _ID}),
    "problems": ("array", _PROBLEM),
}
_DELIVERY_STATUS = {
    "version": ("literal", 1), "kind": ("enum", "ready", "unconfigured", "refused"),
    "channels": ("array", {"channel": _ID, "present": bool, "part": _TEXT}),
    "problems": ("array", _PROBLEM),
}
_CHECKPOINT = {"version": ("literal", 1), "answer": _ANSWER,
               "pitched": ("array", {"key": _ID, "label": _TEXT})}


class SocketError(ContinuationError):
    """A named field or step could not be established; never a default."""

    def __init__(self, field, message):
        self.field = field
        super().__init__("%s: %s" % (field, message))


class MintFailed(ContinuationError):
    def __init__(self, message, *, unknown=False):
        self.unknown = unknown
        super().__init__(message)


def _check(value, schema, field):
    if isinstance(schema, dict):
        if type(value) is not dict:
            raise SocketError(field, "expected an object")
        for key in value:
            if key not in schema:
                raise SocketError(field + "." + str(key), "unknown field")
        for key, rule in schema.items():
            if key not in value:
                raise SocketError(field + "." + key, "missing field")
            _check(value[key], rule, field + "." + key)
    elif isinstance(schema, tuple):
        tag, *args = schema
        if tag == "nullable":
            if value is not None:
                _check(value, args[0], field)
        elif tag == "array":
            if type(value) is not list:
                raise SocketError(field, "expected an array")
            for index, entry in enumerate(value):
                _check(entry, args[0], "%s[%d]" % (field, index))
        elif tag == "literal":
            if type(value) is not type(args[0]) or value != args[0]:
                raise SocketError(field, "expected %r" % args[0])
        elif type(value) is not str or value not in args:
            raise SocketError(field, "unknown tag %r" % value)
    elif schema in (_TEXT, _ID, _TIME):
        if type(value) is not str:
            raise SocketError(field, "expected a string")
        if schema == _ID and not value:
            raise SocketError(field, "expected a nonempty id")
        if schema == _TIME and parse_iso(value) is None:
            raise SocketError(field, "expected a timezone-aware ISO-8601 timestamp")
    elif type(value) is not schema:
        raise SocketError(field, "expected %s" % schema.__name__)
    return value


def check_question(value):
    return _check(value, _QUESTION, "Question")


def check_opened(value):
    return _check(value, _OPENED, "Opened")


def check_answer(value):
    _check(value, _ANSWER, "Answer")
    if value["disposition"] in ("BIND", "BIND_WITH_TWEAK"):
        for key in ("option_key", "option_label"):
            if value[key] is None:
                raise SocketError("Answer." + key, "binding requires tap evidence")
    if value["disposition"] in ("NO_ANSWER", "NOTE_ONLY"):
        for key in ("option_key", "option_label"):
            if value[key] is not None:
                raise SocketError("Answer." + key, "no tap may be fabricated")
    if value["disposition"] == "REFUSED" and not value["problems"]:
        raise SocketError("Answer.problems", "refusal requires a named problem")
    return value


def check_checkpoint(value):
    _check(value, _CHECKPOINT, "Checkpoint")
    answer = check_answer(value["answer"])
    if answer["disposition"] not in (
            "NO_ANSWER", "BIND", "NOTE_ONLY", "REPORT_ONLY", "REFUSED"):
        raise SocketError("Answer.disposition", "not an adapter checkpoint disposition")
    return value


def check_read_request(question_id, opened, consumer):
    _check(question_id, _ID, "read.question_id")
    _check(opened, ("nullable", _OPENED), "read.opened")
    _check(consumer, ("enum", "checkpoint", "session", "watcher"), "read.consumer")


def check_report(value):
    return _check(value, _REPORT, "Report")


def check_delivery(value):
    _check(value, _DELIVERY, "Delivery")
    if value["attempts"] < 0:
        raise SocketError("Delivery.attempts", "must be nonnegative")
    return value


def check_rendered(value):
    _check(value, _RENDERED, "Rendered")
    rendered = value["kind"] == "rendered"
    if rendered == (value["content"] is None):
        raise SocketError("Rendered.content", "rendered requires content; refused requires null")
    if rendered == bool(value["problems"]):
        raise SocketError("Rendered.problems", "rendered forbids problems; refused requires a problem")
    return value


def check_delivery_status(value):
    return _check(value, _DELIVERY_STATUS, "DeliveryStatus")


def check_open_result(value):
    if type(value) is not dict or "kind" not in value:
        raise SocketError("OpenResult.kind", "missing outcome tag")
    if value["kind"] == "opened":
        _check(value, {"version": ("literal", 1), "kind": ("literal", "opened"),
                       "opened": _OPENED}, "OpenResult")
    else:
        _check(value, {"version": ("literal", 1),
                       "kind": ("enum", "parked", "refused", "unknown"),
                       "question_id": _ID, "problems": ("array", _PROBLEM)}, "OpenResult")
        if value["kind"] in ("refused", "unknown") and not value["problems"]:
            raise SocketError("OpenResult.problems", "failure requires a named problem")
    return value


def answer_record(question_id, **fields):
    record = dict(version=1, question_id=question_id, transport_id=None,
                  option_key=None, option_label=None, notes=[], recorded_at=None,
                  nonce=None, user_id=None, channel_id=None, answer_hash=None,
                  disposition="NO_ANSWER", problems=[], applied=False)
    record.update(fields)
    return check_answer(record)


def _load_file(path, name):
    path = os.path.realpath(path)
    for module in tuple(_sys.modules.values()):
        existing = getattr(module, "__file__", None)
        if existing and os.path.realpath(existing) == path:
            return module
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    _sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        _sys.modules.pop(name, None)
        raise
    return module


class EmptyAdapter:
    """No transport identity, no registration, no send and no invented answer."""

    def open(self, question):
        check_question(question)
        return {"version": 1, "kind": "parked",
                "question_id": question["question_id"], "problems": []}

    def read(self, question_id, opened, consumer):
        check_read_request(question_id, opened, consumer)
        answer = answer_record(
            question_id, disposition="REFUSED",
            problems=[dict(code="no_transport_declared", message="No question transport is declared.")])
        if consumer == "checkpoint":
            return {"version": 1, "answer": answer, "pitched": []}
        return answer

    def pending(self):
        raise SocketError("no_transport_declared", "No question transport is declared.")

    def report(self, report):
        check_report(report)
        return dict(version=1, kind="refused", ok=False, attempts=0,
                    message_id=None, error="no_transport_declared",
                    elisions=[], skipped=[], log=[], fails_close=False)

    def render(self, report):
        check_report(report)
        return dict(version=1, kind="refused", content=None, attached=[], elisions=[],
                    skipped=[], problems=[dict(
                        code="no_transport_declared",
                        message="question transport skipped (no_transport_declared)")])

    def status(self):
        return dict(version=1, kind="refused", channels=[], problems=[dict(
            code="no_transport_declared",
            message="question transport skipped (no_transport_declared)")])


def load_adapter(*, continuation_root, transport_id=None, home=None, environment=None):
    """Read the existing override carrier on every call, never on import."""
    overrides = _load_file(Path(__file__).with_name("overrides.py"), "_question_overrides")
    try:
        declaration = overrides.load_toolkit_overrides("question-socket.json", {"adapter": None})
    except overrides.OverrideError as exc:
        raise SocketError("question-socket.json", str(exc)) from exc
    _check(declaration, {"adapter": ("nullable", _TEXT)}, "question-socket.json")
    path = declaration["adapter"]
    if path is None:
        return EmptyAdapter()
    if not os.path.isabs(path):
        raise SocketError("question-socket.json.adapter", "expected an absolute file path")
    if not os.path.isfile(path):
        raise SocketError("question-socket.json.adapter", "not a regular file: %s" % path)
    try:
        module = _load_file(path, "_declared_question_adapter")
        adapter = getattr(module, "Adapter", None)
        if adapter is None:
            raise SocketError("question-socket.json.adapter.Adapter", "missing Adapter")
        context = {"continuation_root": continuation_root,
                   "home": os.path.expanduser("~") if home is None else home,
                   "environment": dict(os.environ) if environment is None else environment}
        if transport_id is not None:
            context["transport_id"] = transport_id
        instance = adapter(**context)
        for method in ("open", "read", "pending", "report", "render", "status"):
            if not callable(getattr(instance, method, None)):
                raise SocketError("question-socket.json.adapter.Adapter." + method,
                                  "missing method")
    except SocketError:
        raise
    except Exception as exc:
        raise SocketError("question-socket.json.adapter.Adapter", str(exc)) from exc
    return instance


def retain_question(root, question):
    """Create once; racing identical writers succeed, conflicting writers refuse."""
    check_question(question)
    question_id = question["question_id"]
    if not ASK_ID_RE.fullmatch(question_id):
        raise SocketError("Question.question_id", "not a UUID-shaped record id")
    directory = _ensure_dir(os.path.join(root, "questions"))
    path = os.path.join(directory, question_id + ".json")
    body = json.dumps(question, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(path, body, exclusive=False)
    existing, refusal = _read_json_nofollow(
        path, "question_symlink", "question_missing", "question_malformed",
        question_id, "Question")
    if refusal:
        raise SocketError(refusal.code, refusal.message)
    if existing != question:
        raise SocketError("Question.question_id", "different record already retained")
    return path


def park_question(question, *, db, harness, agent):
    """Existing argv writers own the event and block; no direct state writes."""
    check_question(question)
    root = Path(__file__).resolve().parents[2]
    row_item = _load_file(root / "scripts" / "row_item.py", "_question_row_item")
    try:
        row_item.check_row_id("item-id", question["item_id"])
        ledger = row_item.Ledger(db, harness, agent)
        item_id = row_item.resolve(ledger, question["item_id"], for_ensure=False)
        if item_id is None:
            raise SocketError("park", "row_item_not_found " + question["item_id"])
        options = []
        for option in question["options"]:
            entry = {"label": option["label"]}
            if option["detail"] is not None:
                entry["description"] = option["detail"]
            options.append(entry)
        payload = dict(question=question["question"], question_id=question["question_id"],
                       options=options, default=question["row_default"], scope=question["scope"])
        recommendation = next((o["label"] for o in question["options"] if o["recommended"]), None)
        if recommendation is not None:
            payload["recommendation"] = recommendation
        reply = ledger.call([
            "append", "--kind=decision.asked", "--item=" + item_id,
            "--idempotency-key=question-socket:asked:" + question["question_id"],
            "--payload=" + json.dumps(payload, ensure_ascii=False),
        ])
        if not reply.ok:
            raise SocketError("park", "%s: %s" % (reply.code, reply.message))
        result = _subprocess.run(
            [_sys.executable, str(root / "scripts/row_item.py"), "block",
             question["item_id"], "--by", question["question_id"],
             "--db", db, "--harness", harness, "--agent", agent],
            capture_output=True, text=True, timeout=120, check=False)
        if result.returncode or "row_item_loop_held" in result.stderr:
            raise SocketError("park", (result.stderr or result.stdout).strip())
    except SocketError:
        raise
    except Exception as exc:
        raise SocketError("park", str(exc)) from exc


def report(value, *, continuation_root, adapter=None, home=None, environment=None):
    """Close-safe delivery boundary; zero-attempt defaults never retry."""
    check_report(value)
    adapter = adapter if adapter is not None else load_adapter(
        continuation_root=continuation_root, home=home, environment=environment)
    result = check_delivery(adapter.report(value))
    if not result["ok"] and result["attempts"]:
        retry = check_delivery(adapter.report(value))
        result = dict(retry, attempts=result["attempts"] + retry["attempts"],
                      elisions=result["elisions"] + retry["elisions"],
                      skipped=result["skipped"] + retry["skipped"],
                      log=result["log"] + ["retry 1 of 1"] + retry["log"])
    return check_delivery(result)


def render(value, *, continuation_root, adapter=None, home=None, environment=None):
    """Compose from live references without sending, minting or retaining."""
    check_report(value)
    adapter = adapter if adapter is not None else load_adapter(
        continuation_root=continuation_root, home=home, environment=environment)
    return check_rendered(adapter.render(value))


def status(*, continuation_root, adapter=None, home=None, environment=None):
    """Return adapter-owned presence stamps, never credential values."""
    adapter = adapter if adapter is not None else load_adapter(
        continuation_root=continuation_root, home=home, environment=environment)
    return check_delivery_status(adapter.status())


def checkpoint_question_id(root, transport_id):
    """An optional alias, not a new checkpoint registration-admission gate.

    The checkpoint historically reads orphans and asks with unusable registrations.
    Broker registration refusals remain broker-only; an absent valid alias uses
    the existing store id without fabricating new question state.
    """
    path = os.path.join(registrations_dir(root), transport_id + ".json")
    body, refusal = _read_json_nofollow(
        path, "registration_symlink", "registration_unbound", "registration_malformed",
        transport_id, "registration alias")
    if refusal is not None or body.get("version") != 1:
        return transport_id
    registration = body.get("registration")
    if not isinstance(registration, dict) or "questionId" not in registration:
        return transport_id
    return _check(registration["questionId"], _ID, "registration.questionId")
