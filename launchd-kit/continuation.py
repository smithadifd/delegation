#!/usr/bin/env python3
"""continuation.py — the Stage-1 continuation transport for the feedback broker.

WHAT THIS IS. `foundry/roadmaps/feedback-broker.md` § 3 (RATIFIED 2026-08-30)
elects "park-as-data + resume-on-answer": a session pitches an ask through
herald, stamps the parked row and CLOSES. When Andrew taps an option, herald
writes an answer envelope into `~/.herald/answers/`, a launchd `WatchPaths`
watcher fires, and a continuation picks the row back up. This module is the
deterministic half of that: it decides, for one ask, whether a continuation may
run — and it is the only thing that may say yes.

WHAT THIS IS NOT. It does not arm anything. There is no plist here, no
`launchctl` call, and nothing installs the watcher — arming is R7's supervised
gate and Andrew's hand alone (§ 3, § 8). The Stage-1 payload is a no-op that
stamps a receipt; it runs no model, no shell, no git. `herald-watch-run.sh` is
the wrapper a future supervised sitting would install, shipped inert.

THE FIVE CONSTRAINTS (§ 3, each build-blocking), and where each one lives:

  1. Typed continuation registration      -> load_registration / Registration
     Every ask that may auto-continue carries an immutable registration
     {ask id, row key, repo, cwd, session id, expiry, allowed verbs}. Invalid,
     stale or unbound -> PARK. There is no "resume whatever seems related", so
     there is no code path from an answer to a spawn that does not pass here.

  2. Validated answer envelope            -> validate_envelope / Envelope
     The watcher acts only on an envelope herald itself wrote: allowlisted
     Discord identity, the pending ask id, the interaction id (the nonce), and
     an option the ask actually pitched — read through O_NOFOLLOW with strict
     ownership and mode. A hand-forged file in `answers/` fails and ALERTS.
     The message id is additionally cross-checked against herald's own pitch
     receipt (`pitches/<ask-id>.json`, written at POST time, independent of
     the tap) — a forger who only copies the static, easily-learned allowlist
     ids still needs the real Discord message id to pass (codex high-effort
     review, 2026-08-30, finding 2).

  3. Exactly-once across racing consumers -> CasStore
     `WatchPaths` coalesces and duplicates, and a scheduled session can race the
     watcher. One durable compare-and-swap state machine per ask,
     pending -> claimed(answer_hash, continuation_id) -> acted, with a per-row
     lease, shared by EVERY consumer. The CAS is an `os.link` into a
     monotonically numbered revision file: link is atomic and fails EEXIST, so
     exactly one racer can advance revision N to N+1. The state read is
     O_NOFOLLOW and ownership/mode-checked, same as every other read here.

  4. Tap vs text                          -> validate_envelope body-kind check
     A binding tap may drive choice-dependent action. Free text may not. A
     `note` body found in `answers/` is refused, not read.

  5. Least-privilege continuation seat    -> ALLOWED_VERBS / FORBIDDEN_MODEL_MARKS
     Write scope is spec drafts, ticket writes, SoT QUESTIONS:/DECISIONS: lines
     and re-pitches. Merges, deploys, secrets and launchd stay exactly where the
     trust ladder has them, so a registration naming one of those verbs is
     invalid on its face. The seat is pinned and never Fable.

HARDENED 2026-08-30 (codex high-effort second review, § 12 of the PR — all
three fixed, regression-tested; see test-continuation.py's SeamDirFdToctou /
SeamEnvelope's pitch-receipt tests / SeamTtlPayloadRecheck):
  1. Parent-directory TOCTOU. A checked directory's fd used to be closed
     before the file inside it was opened BY PATHNAME a second time, so
     O_NOFOLLOW protected only the leaf, not a parent swapped for a symlink in
     the gap. Every directory check now hands its still-open fd to the child
     open via `dir_fd=`.
  2. Envelope forgery via untrusted nonce binding. See constraint 2 above.
  3. TTL sampled once at claim time, never rechecked before/during the
     payload. `run_once` now takes a `clock=` parameter (default `time.time`,
     separate from the claim-time `now=`) and rechecks it immediately before
     starting the payload; `command_payload`'s subprocess is additionally
     capped at the remaining TTL budget via `subprocess.call(timeout=...)`.

TRUST BOUNDARY. The files are the boundary, not the writers. Every check that
matters is on the READ side, because the threat is a planted file rather than a
buggy caller. Nothing here is signed: introducing key material would be new
secret handling this row is not authorised to invent, so integrity rests on
filesystem ownership, mode and symlink refusal — the same posture herald's own
store takes (it writes 0600 files into 0700 directories). A directory's fd is
never closed before a file inside it is resolved against that same fd (see
"HARDENED" above) — path strings are never re-walked between a check and a
read.

EXIT CODES (the interface the wrapper maps to Discord colors):
    0  acted           this consumer won the CAS and the payload succeeded
                       (`claim-ready`: this claimer won the rename)
    2  usage/config    the caller is wrong; nothing was read or written
    3  refused         registration or envelope failed validation  -> ALERT red
    4  yielded         nothing to do: no answer, another consumer holds the
                       lease, or the row is already acted (the normal case)
                       (`claim-ready --newest`: ready/ holds no kickoff at all)
    5  parked          TTL lapsed; degrades to next-session pickup, nothing lost
    6  breaker         the chain cap tripped                       -> ALERT yellow
    7  payload failed  claimed, ran, came back non-zero            -> ALERT yellow

ENV CONTRACT (all optional except the two allowlists):
    LK_CONTINUATION_DIR         state root. Default: $HOME/.claude/continuations
    HERALD_STATE_DIR            herald's store. Default: $HOME/.herald
    HERALD_ANDREW_USER_ID       the allowlisted Discord identity (required)
    HERALD_CHANNEL_ID           the one channel asks are pitched in (required)
    LK_CONTINUATION_CHAIN_CAP   resumes per ask per day. Default: 3 (§ 10 Q2)
    LK_CONTINUATION_LEASE_SECS  per-row lease. Default: 900
    LK_CONTINUATION_SKEW_SECS   tolerated clock skew on envelope times. Default: 300

There is deliberately NO env override for the clock. The TTL and the chain cap
are both clock-derived security decisions, and a settable `now` would be a way
to un-expire a stale registration from the environment. Tests inject a clock
through run_once's `now=` (claim-time) and `clock=` (payload-time recheck)
parameters instead; the CLI always reads the real one for both.

USAGE:
    continuation.py register --ask-id ID --row-key K --repo R --cwd D \\
                            --session-id S --expires-at ISO --verb V [--verb V] \\
                            --model M
    continuation.py kickoff --ask-id ID --row-key K --repo R --cwd D \\
                            --session-id S --expires-at ISO --verb V [--verb V] \\
                            --model M --kickoff-type ROLL|SWEEP \\
                            [--harness claude|omp]  # default claude (CA4)
    continuation.py ready --ask-id ID
                            # publish an ARMED kickoff into ready/. Fails
                            # closed (EXIT_USAGE) with no armed/<id>.json --
                            # the normal, expected shape for a CHART or
                            # MERGE close, whose own `kickoff` call above
                            # was refused and so never wrote one.
    continuation.py claim-ready (ASK_ID | --ask-id ID | --newest)
                            # claim ONE ready/ kickoff: rename it into
                            # claimed/, stamp the claim, print the kickoff
                            # argv as JSON. Exactly-once by rename; the
                            # second claimer exits 3. Starts nothing.
    continuation.py scan [--include-parked]
    continuation.py consume --ask-id ID [--consumer watcher|session] \\
                            [--payload-cmd CMD] [--start-at EPOCH]
    continuation.py state --ask-id ID
"""

import argparse
import dataclasses
import errno
import importlib.util as _importlib_util
import fcntl
import hashlib
import json
import os
import re
import stat as statmod
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone


def _load_question_socket():
    path = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "skills", "_lib",
                                         "question_socket.py"))
    for module in tuple(sys.modules.values()):
        existing = getattr(module, "__file__", None)
        if existing and os.path.realpath(existing) == path:
            return module
    spec = _importlib_util.spec_from_file_location("question_socket", path)
    module = _importlib_util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


_socket = _load_question_socket()

# --- exit codes -------------------------------------------------------------- #
EXIT_ACTED = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_YIELDED = 4
EXIT_PARKED = 5
EXIT_BREAKER = 6
EXIT_PAYLOAD_FAILED = 7

# --- policy constants -------------------------------------------------------- #
#: § 10 Q2, accepted as proposed 2026-08-30: "cap 3 resumes/ask/day".
DEFAULT_CHAIN_CAP = 3
#: How long one consumer may hold a row before another may take it over. A no-op
#: Stage-1 continuation finishes in milliseconds and a real headless session in
#: minutes, so 15m bounds a crashed holder's wedge without ever cutting a live
#: continuation off. It is deliberately shorter than any plausible TTL: the
#: lease protects an in-flight actor, the TTL protects against state drift.
DEFAULT_LEASE_SECS = 900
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
FORBIDDEN_MODEL_MARKS = _socket.FORBIDDEN_MODEL_MARKS

CONSUMERS = ("watcher", "session")
KICKOFF_TYPES = ("CHART", "ROLL", "SWEEP", "MERGE")
AUTO_FIRE_KICKOFF_TYPES = frozenset({"ROLL"})
REFUSED_KICKOFF_TYPES = frozenset({"CHART", "MERGE"})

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


# --- value objects ----------------------------------------------------------- #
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
class Envelope:
    """A validated herald answer. Only this shape may drive an action."""

    ask_id: str
    option_key: str
    recorded_at: str
    interaction_id: str
    user_id: str
    channel_id: str
    answer_hash: str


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


@dataclasses.dataclass(frozen=True)
class Outcome:
    exit_code: int
    kind: str
    detail: str = ""
    refusal: Refusal = None
    state: State = None
    continuation_id: str = ""


# --- small shared helpers ---------------------------------------------------- #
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


# --- registration store (seam a) --------------------------------------------- #
def registrations_dir(root):
    return os.path.join(root, "registrations")


def armed_dir(root):
    return os.path.join(root, "armed")


def ready_dir(root):
    return os.path.join(root, "ready")


def claimed_dir(root):
    """CO7 Q1 (DEFAULTABLE, taken as charted): the claimed lane lives BESIDE
    ``ready/`` under the same root, so a claim is one ``os.rename`` and
    exactly-once falls out of the filesystem rather than out of a state
    machine. It is deliberately NOT the ``state/`` CAS store: that store is
    the exactly-once machinery for herald ASKS (an answered ask, its answer
    hash, its lease and its chain cap), and a kickoff is not an ask -- there
    is no envelope, no answer and no consumer contention beyond "who renamed
    it first"."""
    return os.path.join(root, "claimed")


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


def kickoff(root, fields):
    """Write phase one of a close-time kickoff registration into ``armed/``.

    Only ROLL may be eligible for a later auto-fire. SWEEP is recorded but is
    permanently ineligible; CHART and MERGE fail closed at registration time.
    """
    refusal = validate_registration_fields(fields, forbidden_model_marks=FORBIDDEN_MODEL_MARKS)
    if refusal is not None:
        raise ContinuationError("%s: %s" % (refusal.code, refusal.message))
    kickoff_type = fields.get("kickoff_type")
    if kickoff_type in REFUSED_KICKOFF_TYPES:
        raise ContinuationError("kickoff_type_refused: %s kickoffs may not register" % kickoff_type)
    if kickoff_type not in KICKOFF_TYPES:
        raise ContinuationError("kickoff_type_invalid: kickoff_type is required")
    body = _registration_body(fields, phase="ARMED")
    _ensure_dir(ready_dir(root))
    path = os.path.join(_ensure_dir(armed_dir(root)), fields["ask_id"] + ".json")
    _atomic_write(path, json.dumps(body, indent=2) + "\n")
    return path


def ready_kickoff(root, ask_id):
    """Atomically publish one ARMED kickoff registration into ``ready/``.

    Raises ``ContinuationError`` -- never a bare ``OSError`` -- when there is
    no armed record for ``ask_id``. That is the ordinary, designed shape for
    a CHART or MERGE close: `kickoff()` fails closed for those types (see
    REFUSED_KICKOFF_TYPES) and so never writes an armed file for step 10 to
    promote. A caller (session-handoff's step 10) is expected to know, from
    its own step 0 outcome, whether an armed file exists before calling this;
    this function's job is only to make "called it anyway" fail loud and
    clean rather than crash on an unhandled FileNotFoundError.
    """
    if not ASK_ID_RE.match(ask_id or ""):
        raise ContinuationError("ask id %r is not a herald record id" % ask_id)
    # UNIQUENESS ACROSS BOTH LANES (fix-forward, review of #322). A kickoff id
    # is spent once it has been claimed. Publishing a SECOND record under an
    # id that already sits in `claimed/` is the only way a same-id record can
    # come to exist in `ready/` while a claim for it is outstanding -- and
    # that, not the claim itself, is what would re-open a spent id to a second
    # fire. Refused here, at the publication point, so the property does not
    # depend on how two claimers interleave.
    spent = os.path.join(claimed_dir(root), ask_id + ".json")
    if os.path.lexists(spent):
        raise ContinuationError(
            "ask %r is already claimed (%s); refusing to publish a second READY "
            "record for a spent kickoff id -- mint a new ask id instead"
            % (ask_id, spent))
    source = os.path.join(armed_dir(root), ask_id + ".json")
    target = os.path.join(_ensure_dir(ready_dir(root)), ask_id + ".json")
    try:
        os.rename(source, target)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise ContinuationError(
                "no armed kickoff registration for ask %r; nothing to publish "
                "(the close's own kickoff_type may have been refused -- CHART "
                "and MERGE never arm one -- or ready was already called)"
                % ask_id)
        raise
    return target


def _replace_json(path, body, mode=0o600):
    """Stage, fsync, then ``os.replace`` over an EXISTING file we already own.

    Deliberately not ``_atomic_write`` above: that one links and refuses
    EEXIST, because every record it writes is write-once. This one exists for
    the single case where a record we have ALREADY taken exclusive ownership
    of (by winning the claim rename) gets its claim stamp added. ``os.replace``
    swaps the name atomically, so a reader either sees the pre-stamp body or
    the stamped one, never a half-written file -- and it replaces the NAME, so
    a planted symlink at ``path`` is replaced rather than written through.
    """
    directory = os.path.dirname(path)
    staged = os.path.join(directory, ".%s.%s.tmp" % (os.path.basename(path), uuid.uuid4().hex))
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, path)
    except BaseException:
        try:
            os.unlink(staged)
        except OSError:
            pass
        raise
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass  # a durability downgrade across a power cut, not a lost write
    return path


@dataclasses.dataclass(frozen=True)
class ReadySnapshot:
    """The IDENTITY of the exact `ready/` object an argv was built from.

    `(dev, ino)` is the object; `digest` is its content. A republish under the
    same ask id is a different file at the same pathname, so it cannot match
    the inode -- which is what lets a claimer prove, after the move, that what
    it now holds is the record it read, and not one that replaced it in the
    window (fix-forward, review of #322).
    """
    ask_id: str
    dev: int
    ino: int
    digest: str

    def matches(self, other):
        return (self.dev, self.ino, self.digest) == (other.dev, other.ino, other.digest)


def _record_identity(path, ask_id, prefix, what):
    """(ReadySnapshot-shaped identity, raw bytes) for one record, read through
    ``O_NOFOLLOW`` with the module's usual ownership/mode checks.

    Raises ``ContinuationError`` -- never a bare ``OSError`` -- on anything the
    trust boundary refuses, INCLUDING a symlink. Callers use it before a move
    (so a symlinked record is refused while it is still in ``ready/``, rather
    than being followed, validated, moved, and only then rejected -- the
    lost-run class this closes) and again after one.
    """
    fd, refusal = _open_nofollow(path, prefix + "_symlink", prefix + "_unbound",
                                 ask_id, what)
    if refusal is not None:
        raise ContinuationError("%s: %s" % (refusal.code, refusal.message))
    try:
        info = os.fstat(fd)
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        try:
            os.close(fd)
        except OSError:
            pass
        raise ContinuationError("cannot read %s: %s" % (path, exc))
    return (ReadySnapshot(ask_id, info.st_dev, info.st_ino,
                          hashlib.sha256(raw).hexdigest()),
            raw)


def snapshot_ready(root, ask_id):
    """Identity of `ready/<ask_id>.json` right now, or a ``ContinuationError``.

    Take one BEFORE building an argv and hand it to ``claim_ready(expect=...)``:
    that is what binds the argv and the claimed record together as one object.
    """
    snapshot, _raw = read_ready(root, ask_id)
    return snapshot


def read_ready(root, ask_id):
    """(identity, raw bytes) of `ready/<ask_id>.json` from ONE open, or a
    ``ContinuationError``.

    The bytes are the bytes the identity's digest hashed. Build an argv from
    THESE, never from a second read of the pathname: a second read can land on
    a different object renamed in between, and then the argv describes one
    record while the snapshot vouches for another (EOR32).
    """
    path = os.path.join(ready_dir(root), ask_id + ".json")
    return _record_identity(path, ask_id, "ready", "READY kickoff registration")


def _claim_move(source, target):
    """Move ``source`` onto ``target`` WITHOUT ever replacing ``target``.

    NOT ``os.rename``. POSIX rename replaces its destination silently and
    macOS has no ``RENAME_NOREPLACE``, so a rename guarded by a separate
    "does the destination exist?" check is exactly-once only for as long as
    nothing interleaves between the check and the rename. ``os.link`` fails
    ``EEXIST`` atomically, in the kernel, so the refusal and the move are the
    SAME operation and the property holds by construction rather than by
    timing (fix-forward, review of #322 -- the same discipline `_atomic_write`
    already uses, and for the same reason).

    ``ENOENT`` (the source is gone: another claimer already took it) and
    ``EEXIST`` (the destination is occupied: this id is already claimed) are
    both refusals, and both mean the caller must not run anything.

    A crash between the link and the unlink leaves the record under BOTH
    names. That state is fail-CLOSED: the claim exists, so every later
    claimer is refused ``EEXIST`` and nothing can fire twice; the stale
    ``ready/`` copy is a wedge for a human to clear, never a second run.
    """
    try:
        os.link(source, target)
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise ContinuationError(
                "%s already exists; this kickoff id is already claimed and a "
                "claim record is never replaced" % target)
        if exc.errno == errno.ENOENT:
            raise ContinuationError(
                "nothing at %s to claim (another claimer already took it, or "
                "the close never published one)" % source)
        raise ContinuationError("cannot claim %s -> %s: %s" % (source, target, exc))
    try:
        os.unlink(source)
    except OSError as exc:
        raise ContinuationError(
            "the claim on %s SUCCEEDED but its ready/ name could not be "
            "removed (%s); the record is claimed and no second claimer can "
            "take it -- clear the stale ready/ copy by hand" % (target, exc))
    return target


def claim_ready(root, ask_id, claimant=None, kickoff_argv=None, now=None, expect=None,
                refusal_code=None):

    """Claim one READY kickoff registration: atomically rename
    ``ready/<ask_id>.json`` -> ``claimed/<ask_id>.json``, then stamp the claim
    into the moved file. Returns the claimed path; raises ``ContinuationError``
    when there is nothing to claim.

    THE ELECTION THIS IMPLEMENTS (§ Session #329, structured election): the
    claim is consumed and written BEFORE spawning; a crash loses that one run,
    which re-minting recovers, and nothing ever fires twice. So the claim is a
    rename, and it happens FIRST:

      * EXACTLY-ONCE BY CONSTRUCTION. The move is ``os.link`` + ``os.unlink``
        (see ``_claim_move``), not ``os.rename``: link is atomic AND
        non-replacing, so the refusal and the move are one kernel operation
        and no interleaving can slip between "is the destination free?" and
        "take it". Two racing claimers both call it; one wins, the other gets
        ``ENOENT`` (the source is already gone) or ``EEXIST`` (the destination
        is already taken) -> ``ContinuationError`` -> exit 3 at the CLI. No
        lock, no lease, no CAS revision.
      * A CRASH AFTER THE CLAIM LOSES THAT ONE RUN. The record sits in
        ``claimed/`` and no second claimer can pick it up. That is the elected
        trade: re-minting recovers the run, and a double-fire is impossible.
      * NO HERALD ENVELOPE IS INVOLVED. A kickoff is not an ask (see
        ``claimed_dir`` above). Nothing here reads ``~/.herald``, writes the
        ``state/`` CAS store, or records an ``alerts/`` entry.

    EEXIST-safe IN THE KERNEL: an existing ``claimed/<ask_id>.json`` is
    refused by the link itself, not by a check that a differently-timed racer
    could step around (fix-forward, review of #322). Publication is guarded
    from the other side too -- ``ready_kickoff`` refuses to publish a record
    whose id already sits in ``claimed/`` -- so a same-id record cannot come
    to exist in ``ready/`` while a claim for it is outstanding.

    ``expect`` binds this claim to a specific ``ReadySnapshot`` (take one with
    ``snapshot_ready`` BEFORE building the argv). The identity is verified
    before the move -- so a record swapped in that window is refused with
    nothing moved -- and again after it, so the record this call claims is
    provably the record the argv describes. Called without one, the claim
    snapshots for itself and still gets the symlink refusal and the post-move
    check.

    ``claimant`` (the argv of the process doing the claiming) and
    ``kickoff_argv`` (the argv it was handed to exec) are stamped alongside
    ``claimedAt`` under a top-level ``claim`` key, OUTSIDE the ``registration``
    body: the registration is a write-once, security-reviewed record that two
    independent readers parse field by field, and widening its schema to carry
    audit data neither reader wants is how a reviewed surface rots. Every
    existing reader ignores unknown top-level keys, so a claimed record still
    loads exactly as it did in ``ready/``.
    """
    if not ASK_ID_RE.match(ask_id or ""):
        raise ContinuationError("ask id %r is not a herald record id" % ask_id)
    source = os.path.join(ready_dir(root), ask_id + ".json")
    # BEFORE ANYTHING MOVES: the record must be a real, owned, non-symlinked
    # file, and it must still be the object the caller's argv was built from.
    # Both refusals happen while the record is still in `ready/`, so a refused
    # claim spends nothing.
    current = snapshot_ready(root, ask_id)
    if expect is None:
        expect = current
    if expect.ask_id != ask_id:
        raise ContinuationError(
            "the snapshot handed to claim_ready names ask %r, not %r"
            % (expect.ask_id, ask_id))
    if not expect.matches(current):
        raise ContinuationError(
            "claim_ready_record_changed: "
            "the READY record for ask %s changed between the read its argv was "
            "built from and this claim; refusing rather than consuming one "
            "registration while launching another (nothing moved -- re-read "
            "and re-claim)" % ask_id)
    target = os.path.join(_ensure_dir(claimed_dir(root)), ask_id + ".json")
    if os.path.lexists(target):
        # A courtesy, not the guard: `_claim_move` refuses an occupied
        # destination in the kernel, whatever this check saw a moment ago.
        raise ContinuationError(
            "ask %s is already claimed (%s exists); refusing to clobber a claim "
            "record" % (ask_id, target))
    _claim_move(source, target)
    # AFTER THE MOVE: what we now hold must be, by inode and by content, the
    # object the argv was built from. `os.link` preserves the inode, so this
    # can only fail if something replaced the destination -- which the link
    # itself already forbids. Checked anyway: this is the assertion that makes
    # "the claimed record IS the argv's record" a proven property rather than
    # a comment.
    held, raw = _record_identity(target, ask_id, "claim", "claimed kickoff registration")
    if not expect.matches(held):
        raise ContinuationError(
            "the record claimed for ask %s is not the one its argv was built "
            "from; ask %s IS claimed and nothing may be launched from it "
            "(re-mint to recover)" % (ask_id, ask_id))
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise ContinuationError(
            "claim_malformed: %s (ask %s IS claimed -- the record moved -- but "
            "could not be stamped; re-mint rather than re-claiming it)"
            % (exc, ask_id))
    if not isinstance(body, dict):
        raise ContinuationError(
            "claim_malformed: %s is not a JSON object (ask %s IS claimed)"
            % (target, ask_id))
    body["claim"] = {
        "claimedAt": now_iso(time.time() if now is None else now),
        "claimantArgv": list(claimant) if claimant is not None else [],
        "kickoffArgv": list(kickoff_argv) if kickoff_argv is not None else [],
    }
    if refusal_code is not None:
        body["claim"]["refusalCode"] = refusal_code
    _replace_json(target, json.dumps(body, indent=2) + "\n")
    return target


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


# --- envelope validation (seam b) -------------------------------------------- #
def read_answer(root, ask_id, consumer, *, now, skew=None):
    """Check the adapter's plain evidence before the state machine sees it."""
    try:
        adapter = _socket.load_adapter(continuation_root=root, transport_id=ask_id)
        raw = (adapter.read(ask_id, None, consumer) if isinstance(adapter, _socket.EmptyAdapter)
               else adapter.read(ask_id, None, consumer, now=now, skew=skew))
        answer = _socket.check_answer(raw)
        if answer["question_id"] != ask_id:
            raise _socket.SocketError("Answer.question_id", "question binding differs")
        if answer["transport_id"] not in (None, ask_id):
            raise _socket.SocketError("Answer.transport_id", "transport binding differs")
        if answer["disposition"] == "REFUSED":
            problem = answer["problems"][0]
            return Refusal(problem["code"], problem["message"], ask_id)
        if answer["problems"]:
            raise _socket.SocketError("Answer.problems", "non-refusal carries problems")
        if answer["disposition"] == "NO_ANSWER":
            for name in ("recorded_at", "nonce", "user_id", "channel_id", "answer_hash"):
                if answer[name] is not None:
                    raise _socket.SocketError("Answer." + name, "absence carries tap evidence")
            return None
        if answer["disposition"] != "BIND":
            raise _socket.SocketError("Answer.disposition", "broker requires BIND, REFUSED or NO_ANSWER")
        for name in ("transport_id", "recorded_at", "nonce", "user_id", "channel_id", "answer_hash"):
            if answer[name] is None:
                raise _socket.SocketError("Answer." + name, "binding requires complete evidence")
        return Envelope(
            ask_id=ask_id, option_key=answer["option_key"], recorded_at=answer["recorded_at"],
            interaction_id=answer["nonce"], user_id=answer["user_id"],
            channel_id=answer["channel_id"], answer_hash=answer["answer_hash"])
    except Exception as exc:
        return Refusal(getattr(exc, "field", "read"), str(exc), ask_id)


def codec_call(root, ask_id, operation, request, request_schema, value_schema):
    """Keep supplementary transport records plain and closed in both directions."""
    try:
        _socket._check(request, request_schema, operation + ".request")
        adapter = _socket.load_adapter(continuation_root=root, transport_id=ask_id)
        reply = getattr(adapter, operation)(request)
        _socket._check(reply, {
            "version": ("literal", 1), "value": ("nullable", value_schema),
            "problems": ("array", _socket._PROBLEM),
        }, operation)
        if reply["problems"]:
            problem = reply["problems"][0]
            return Refusal(problem["code"], problem["message"], ask_id)
        _socket._check(reply["value"], value_schema, operation + ".value")
        return reply["value"]
    except Exception as exc:
        return Refusal(getattr(exc, "field", operation), str(exc), ask_id)




# --- the CAS state machine + per-row lease (seams c, d, e) -------------------- #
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


# --- the payload seam -------------------------------------------------------- #
def stamp_receipt_payload(context):
    """Stage 1's no-op continuation: it stamps a receipt and does nothing else.

    Deliberately not a model call. § 11 stage 1 is "a real tap resumes a session
    that does nothing but stamp receipt" — the transport is what is on trial
    here, so the payload is the smallest observable thing that proves a
    continuation ran exactly once.
    """
    if "stamp-receipt" not in context["allowedVerbs"]:
        sys.stderr.write("continuation: registration does not allow stamp-receipt\n")
        return 1
    directory = _ensure_dir(os.path.join(context["_root"], "receipts"))
    body = {
        "askId": context["askId"],
        "rowKey": context["rowKey"],
        "repo": context["repo"],
        "optionKey": context["optionKey"],
        "sessionId": context["sessionId"],
        "model": context["model"],
        "verb": context["verb"],
        "consumer": context["consumer"],
        "continuationId": context["continuationId"],
        "attempt": context["attempt"],
        "answerHash": context["answerHash"],
        "stampedAt": now_iso(time.time()),
    }
    try:
        _atomic_write(os.path.join(directory, context["askId"] + ".json"),
                      json.dumps(body, indent=2) + "\n")
    except ContinuationError as exc:
        sys.stderr.write("continuation: %s\n" % exc)
        return 1
    return 0


def command_payload(command):
    """The other adapter at the payload seam: run an external command with the
    continuation context in the environment, in the registered cwd.

    This is where Stage 2 plugs in `claude --resume` under the pinned seat. It
    is not wired to anything today, and nothing in this repo installs a wrapper
    that would call it.
    """

    def run(context):
        env = dict(os.environ)
        env.update({
            "LKC_ASK_ID": context["askId"],
            "LKC_ROW_KEY": context["rowKey"],
            "LKC_REPO": context["repo"],
            "LKC_SESSION_ID": context["sessionId"],
            "LKC_MODEL": context["model"],
            "LKC_OPTION_KEY": context["optionKey"],
            "LKC_ALLOWED_VERBS": " ".join(context["allowedVerbs"]),
            "LKC_CONTINUATION_ID": context["continuationId"],
            "LKC_ATTEMPT": str(context["attempt"]),
            "LKC_ANSWER_HASH": context["answerHash"],
            "LKC_CONSUMER": context["consumer"],
        })
        # codex high-effort review, 2026-08-30, finding 3 (the "during
        # execution" half): `_deadlineSecs` is the remaining TTL budget
        # computed once, immediately before this call, by `run_once`. `None`
        # (a session, or nothing to bound by) means no timeout, matching
        # `subprocess.call`'s own default -- the TTL is a security boundary
        # here, not a hint, so a real payload that outruns it gets killed
        # rather than left to keep running past the point this transport was
        # allowed to let it start.
        deadline = context.get("_deadlineSecs")
        try:
            return subprocess.call(command, shell=True, cwd=context["cwd"], env=env,
                                   timeout=deadline)
        except subprocess.TimeoutExpired:
            sys.stderr.write(
                "continuation: payload for %s exceeded its remaining TTL budget (%.3fs) and "
                "was killed\n" % (context["askId"], deadline))
            return 1

    return run


# --- alerting ---------------------------------------------------------------- #
def record_alert(root, refusal, consumer):
    """Durable first, like everything else here: the alert is a file, and the
    wrapper turns it into a Discord line. A refusal that only ever existed as a
    log line would be a forged answer nobody heard about."""
    directory = _ensure_dir(os.path.join(root, "alerts"))
    body = {
        "code": refusal.code,
        "message": refusal.message,
        "askId": refusal.ask_id,
        "consumer": consumer,
        "severity": refusal.severity,
        "at": now_iso(time.time()),
    }
    name = "%d-%s-%s.json" % (time.time_ns(), refusal.code, uuid.uuid4().hex[:8])
    _atomic_write(os.path.join(directory, name), json.dumps(body, indent=2) + "\n")
    sys.stderr.write("continuation: ALERT %s (%s): %s\n" % (
        refusal.code, refusal.severity, refusal.message))
    return body


# --- the orchestration (the module's one deep entry point) -------------------- #
def run_once(*, root, ask_id, consumer="watcher", payload=None,
             now=None, cap=None, lease_secs=None, skew=None, clock=None):
    """Registration -> envelope -> CAS -> payload, for exactly one ask.

    Every consumer calls this — the watcher wrapper and a scheduled session
    alike — which is what makes exactly-once a property of the row rather than
    of any one caller.

    `clock` (default `time.time`) is a SEPARATE injection point from `now`:
    `now` anchors the claim-time decision (staleness, the chain cap's day
    bucket) exactly as before, but `clock()` is read again, fresh, immediately
    before the payload is allowed to start (codex high-effort review,
    2026-08-30, finding 3) -- a single frozen `now` for the whole call cannot
    see a TTL boundary crossed by the claim's own work (a CAS write's fsync,
    disk contention, a slow scheduler), let alone a watcher that won the CAS a
    moment before the boundary. Tests inject a fake `clock`; the CLI never
    does, same posture as `now` (see the module docstring's ENV CONTRACT).
    """
    now = time.time() if now is None else float(now)
    clock = time.time if clock is None else clock
    payload = stamp_receipt_payload if payload is None else payload
    cap = DEFAULT_CHAIN_CAP if cap is None else int(cap)
    lease_secs = DEFAULT_LEASE_SECS if lease_secs is None else float(lease_secs)
    if consumer not in CONSUMERS:
        raise ContinuationError("consumer must be one of %r" % (CONSUMERS,))

    def refuse(refusal):
        record_alert(root, refusal, consumer)
        return Outcome(EXIT_REFUSED, "refused", refusal.message, refusal)

    if not ASK_ID_RE.match(ask_id or ""):
        return refuse(Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, ""))

    registration = load_registration(root, ask_id, now)
    if isinstance(registration, Refusal):
        return refuse(registration)

    envelope = read_answer(root, ask_id, consumer, now=now, skew=skew)
    if isinstance(envelope, Refusal):
        return refuse(envelope)
    if envelope is None:
        return Outcome(EXIT_YIELDED, "no_answer", "no answer has landed for %s" % ask_id)

    store = CasStore(root)
    claim = store.claim(registration=registration, envelope=envelope, consumer=consumer,
                        now=now, cap=cap, lease_secs=lease_secs)

    if claim.kind == "refused":
        return refuse(claim.refusal)
    if claim.kind in ("already_acted", "held_by_other", "lost_race"):
        return Outcome(EXIT_YIELDED, claim.kind,
                       "another consumer owns ask %s (%s)" % (ask_id, claim.kind),
                       state=claim.state)
    if claim.kind in ("parked_ttl", "parked"):
        # The designed degrade, not a fault: no alert, nothing consumed, the
        # next scheduled session picks the row up with everything intact.
        return Outcome(EXIT_PARKED, "parked",
                       "ask %s is parked (%s); next scheduled session picks it up" % (
                           ask_id, claim.state.parked_reason or "parked"),
                       state=claim.state)
    if claim.kind == "breaker":
        refusal = Refusal("chain_cap",
                          "ask %s hit the chain cap of %d continuations for %s; parked" % (
                              ask_id, cap, day_key(now)),
                          ask_id, severity="yellow")
        record_alert(root, refusal, consumer)
        return Outcome(EXIT_BREAKER, "breaker", refusal.message, refusal, claim.state)

    claimed = claim.state

    # codex high-effort review, 2026-08-30, finding 3: the claim above is the
    # only place `is_stale` was ever checked, against the `now` frozen at the
    # top of this call. Recheck on a fresh clock read immediately before the
    # one thing this row exists to gate, so a watcher that won the CAS a
    # moment before the TTL boundary does not go on to run the payload after
    # it. A scheduled session is exempt, same as at claim time -- this is the
    # auto-continue half's boundary, not the row's.
    deadline_secs = None
    if consumer == "watcher":
        payload_now = clock()
        if registration.is_stale(payload_now):
            if not store.finish(claimed, "parked", parked_reason="ttl_lapsed"):
                refusal = Refusal(
                    "lease_lost",
                    "ask %s: the TTL lapsed just before the payload started, and by then the "
                    "lease had already been taken over; the row may have run twice" % ask_id,
                    ask_id, severity="yellow")
                record_alert(root, refusal, consumer)
                return Outcome(EXIT_YIELDED, "lease_lost", refusal.message, refusal)
            # Same posture as the claim-time TTL park: a designed degrade, not
            # a fault, so no alert -- handed back exactly the way CasStore's
            # own ttl_lapsed branch would have, had the check landed a moment
            # earlier.
            return Outcome(EXIT_PARKED, "parked",
                           "ask %s: TTL lapsed between claim and payload start; parked for the "
                           "next scheduled session, nothing run" % ask_id,
                           state=store.read(ask_id))
        deadline_secs = max(registration.expires_at - payload_now, 0.001)

    context = {
        "askId": ask_id,
        "rowKey": registration.row_key,
        "repo": registration.repo,
        "cwd": registration.cwd,
        "sessionId": registration.session_id,
        "model": registration.model,
        "allowedVerbs": registration.allowed_verbs,
        "optionKey": envelope.option_key,
        "recordedAt": envelope.recorded_at,
        "answerHash": envelope.answer_hash,
        "continuationId": claimed.continuation_id,
        "attempt": claimed.attempts_on(now),
        "consumer": consumer,
        "verb": "stamp-receipt",
        "_root": root,
        # Stage 2's real payload (`command_payload`) is a subprocess that CAN
        # run long; capping it at the remaining TTL budget is the "during
        # execution" half of finding 3. `None` (a session, or nothing to
        # bound by) means no timeout, matching `subprocess.call`'s default.
        "_deadlineSecs": deadline_secs,
    }
    try:
        code = int(payload(context))
    except Exception as exc:  # a payload that throws is a payload that failed
        code = 1
        sys.stderr.write("continuation: payload raised: %s\n" % exc)

    if code == 0:
        if not store.finish(claimed, "acted"):
            refusal = Refusal("lease_lost",
                              "ask %s finished but the lease had been taken over; "
                              "the row may have run twice" % ask_id, ask_id, severity="yellow")
            record_alert(root, refusal, consumer)
            return Outcome(EXIT_YIELDED, "lease_lost", refusal.message, refusal)
        return Outcome(EXIT_ACTED, "acted", "ask %s continued once" % ask_id,
                       state=store.read(ask_id), continuation_id=claimed.continuation_id)

    store.finish(claimed, "pending")
    refusal = Refusal("payload_failed",
                      "the continuation payload for ask %s exited %d (attempt %d of %d)" % (
                          ask_id, code, context["attempt"], cap),
                      ask_id, severity="yellow")
    record_alert(root, refusal, consumer)
    return Outcome(EXIT_PAYLOAD_FAILED, "payload_failed", refusal.message, refusal,
                   store.read(ask_id))


def pending_asks(root, include_parked=False):
    """List landed answers through the declared adapter; state remains local."""
    adapter = _socket.load_adapter(continuation_root=root)
    landed = _socket._check(
        adapter.pending(include_parked=True) if include_parked else adapter.pending(),
        ("array", _socket._ID), "pending")
    return _socket.pending_asks(root, set(landed).__contains__, include_parked=include_parked)


# --- CLI --------------------------------------------------------------------- #
def _load_elicitation():
    """Load the sibling ``elicitation.py`` LAZILY, by path, for the one thing
    stage 1 cannot do for itself: turn a kickoff registration into the argv a
    consumer would exec.

    WHY LAZY, AND WHY AT ALL. ``elicitation.py`` imports THIS module at import
    time (stage 2 is built on stage 1), so a module-level import here would be
    circular. It is called from exactly one place -- the ``claim-ready`` CLI
    verb -- and only when that verb runs, so importing this module costs
    nothing extra and every other verb's behaviour is untouched. The
    alternative was a second copy of ``_build_claude_spawn_argv`` /
    ``_build_omp_spawn_argv`` here, which is the "two copies that go stale"
    anti-pattern this codebase avoids on purpose (see elicitation.py's own
    ``ALLOWED_VERBS = cont.ALLOWED_VERBS``).

    ``launchd-kit/`` has a hyphen in it, so it is not a package and a plain
    ``import elicitation`` cannot work from an arbitrary cwd -- same reason
    elicitation.py loads THIS file by path. The ``sys.modules`` alias below
    lets its ``_load_continuation`` reuse the already-loaded stage 1 instead
    of executing a second copy; if the alias does not take (a caller with a
    relative ``__file__``), the only consequence is a second, harmless copy of
    this module's constants, which is why every ``isinstance`` check at the
    call site is written against ``elicitation``'s OWN ``Refusal`` class
    rather than this module's.
    """
    import importlib.util

    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "elicitation.py")
    existing = sys.modules.get("elicitation")
    if existing is not None and getattr(existing, "__file__", None) == path:
        return existing
    if not os.path.isfile(path):
        raise ContinuationError("no elicitation.py beside %s; cannot build a "
                                "kickoff argv" % os.path.abspath(__file__))
    if sys.modules.get("continuation") is None:
        this = sys.modules.get(__name__)
        this_file = getattr(this, "__file__", None)
        if this is not None and this_file and os.path.abspath(this_file) == os.path.join(
                here, "continuation.py"):
            sys.modules["continuation"] = this
    spec = importlib.util.spec_from_file_location("elicitation", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["elicitation"] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 -- see below
        # A stage-2 file that raises ANYTHING at import must not leave this
        # CLI's documented exit alphabet (0/2/3/4) as a raw traceback at exit
        # 1 (fix-forward, review of #322). Re-raised as the module's own typed
        # error, which `main()` maps to EXIT_USAGE -- a broken helper beside
        # us is a config fault, not a refused record, and nothing has been
        # read or moved by the time this can fire.
        sys.modules.pop("elicitation", None)
        raise ContinuationError("elicitation.py at %s could not be imported: %r"
                                % (path, exc))
    return module


def _cli_claim_ready(root, args):
    """The ``claim-ready`` verb: refuse-then-claim-then-print.

    ORDER IS THE CONTRACT. The record is validated and its argv is BUILT
    first, and only then is the claim taken. A SWEEP kickoff, an expired
    registration or a hand-planted record is therefore refused with the file
    still sitting in ``ready/`` -- nothing ran, so nothing is spent. The
    unattended OMP refusals in ``elicitation.LAUNCH_SEAT_OMP_TERMINAL_CODES``
    (missing sandbox-exec, hook, profile, overlay, omp binary, or thinking
    level) cannot become runnable later, so the record is moved to
    ``claimed/`` with the refusal code stamped, then still returned as exit 3.
    Building an argv is a pure function that returns a list; it starts no
    process, so "claim before exec" is still exactly what happens on the
    accepted path.


    """
    target = args.ask_id_flag or args.ask_id_positional
    if args.newest and target:
        sys.stderr.write("continuation: claim-ready takes an ask id OR --newest, not both\n")
        return EXIT_USAGE
    if not args.newest and not target:
        sys.stderr.write("continuation: claim-ready needs an ask id (positionally or "
                         "--ask-id) or --newest\n")
        return EXIT_USAGE

    # OUTSIDE the handler below on purpose: a stage-2 file that will not import
    # is a config fault about THIS installation, not a refused record, and
    # `main()` maps its ContinuationError to EXIT_USAGE. Nothing has been read
    # or moved by the time it can fire.
    elic = _load_elicitation()

    # Everything past here touches the record lanes, so nothing past here may
    # leave the documented exit alphabet (0/2/3/4) as a traceback: a refusal
    # this module raised is exit 3, and a filesystem fault underneath it is a
    # clean exit 3 too (nothing was claimed either way), while a fault before
    # any lane is touched -- an unusable root -- is a config exit 2
    # (fix-forward, review of #322).
    try:
        return _claim_ready_resolved(root, args, elic, target)
    except ContinuationError as exc:
        sys.stderr.write("continuation: claim_refused: %s\n" % exc)
        return EXIT_REFUSED
    except OSError as exc:
        sys.stderr.write("continuation: claim_environment: %s\n" % exc)
        return EXIT_USAGE


def _claim_ready_resolved(root, args, elic, target):
    """The body of the verb, once the arguments and the sibling are settled."""
    if args.newest:
        # Only the id is resolved here; the record itself is read once, below.
        ask_id = elic.newest_ready_id(root)
        if ask_id is None:
            sys.stderr.write("continuation: no READY kickoff registration in %s\n"
                             % ready_dir(root))
            return EXIT_YIELDED
    else:
        ask_id = target
        if not ASK_ID_RE.match(ask_id or ""):
            sys.stderr.write("continuation: %r is not a herald record id\n" % ask_id)
            return EXIT_USAGE

    # ONE READ. The identity of the exact object the argv is about to be built
    # from is taken FIRST, and the registration is parsed from the very bytes
    # that identity hashed -- never from a second read of the pathname, which
    # a same-id record renamed into `ready/` in between would answer with
    # different bytes than the snapshot vouches for (EOR32). The identity is
    # re-checked at the claim, so the record that gets consumed is provably
    # the record that was read; and a symlinked `ready/` record is refused
    # here, with the record still in the lane, rather than being followed,
    # moved, and only then rejected.
    snapshot, raw = read_ready(root, ask_id)
    registration = elic.ready_registration_from_bytes(root, ask_id, raw)
    if isinstance(registration, elic.Refusal):
        sys.stderr.write("continuation: %s: %s\n" % (registration.code, registration.message))
        return EXIT_REFUSED

    argv = elic.build_spawn_argv(registration)
    if isinstance(argv, elic.Refusal):
        sys.stderr.write("continuation: %s: %s\n" % (argv.code, argv.message))
        terminal = getattr(elic, "LAUNCH_SEAT_OMP_TERMINAL_CODES", frozenset((
            getattr(elic, "LAUNCH_SEAT_OMP_UNATTENDED",
                    "launch_seat_omp_unattended_unsupported"),
        )))
        if argv.code in terminal:
            claim_ready(root, ask_id, claimant=list(sys.argv), kickoff_argv=None,
                        expect=snapshot, refusal_code=argv.code)

        return EXIT_REFUSED


    # The same start barrier `consume` carries, and for the same reason: a
    # race between claimers is only proven if they can be made to arrive
    # together. Placed immediately before the rename, which is the thing that
    # races.
    if args.start_at is not None:
        while time.time() < args.start_at:
            time.sleep(0.001)

    claimed = claim_ready(root, ask_id, claimant=list(sys.argv), kickoff_argv=argv,
                          expect=snapshot)

    print(json.dumps({
        "askId": ask_id,
        "harness": getattr(registration, "harness", DEFAULT_HARNESS),
        "cwd": registration.cwd,
        "claimedPath": claimed,
        "argv": argv,
    }, indent=2))
    return 0


def _default_root(env=None):
    env = os.environ if env is None else env
    return env.get("LK_CONTINUATION_DIR") or os.path.join(
        env.get("HOME", os.path.expanduser("~")), ".claude", "continuations")




def _env_float(name, fallback):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return fallback
    try:
        return float(raw)
    except ValueError:
        raise ContinuationError("%s=%r is not a number" % (name, raw))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        prog="continuation.py", description="Stage-1 continuation transport (nothing armed).")
    sub = parser.add_subparsers(dest="command", required=True)

    reg = sub.add_parser("register", help="write the immutable registration for one ask")
    reg.add_argument("--ask-id", required=True)
    reg.add_argument("--row-key", required=True)
    reg.add_argument("--repo", required=True)
    reg.add_argument("--cwd", required=True)
    reg.add_argument("--session-id", required=True)
    reg.add_argument("--expires-at", required=True, help="ISO-8601 with a timezone")
    reg.add_argument("--verb", action="append", default=[], required=True)
    reg.add_argument("--model", required=True)

    kick = sub.add_parser("kickoff", help="write an ARMED close-time kickoff registration")
    kick.add_argument("--ask-id", required=True)
    kick.add_argument("--row-key", required=True)
    kick.add_argument("--repo", required=True)
    kick.add_argument("--cwd", required=True)
    kick.add_argument("--session-id", required=True)
    kick.add_argument("--expires-at", required=True, help="ISO-8601 with a timezone")
    kick.add_argument("--verb", action="append", default=[], required=True)
    kick.add_argument("--model", required=True)
    kick.add_argument("--kickoff-type", choices=KICKOFF_TYPES, required=True)
    kick.add_argument("--harness", choices=HARNESSES, default=DEFAULT_HARNESS,
                      help="which harness the eventual consumer should exec "
                           "(CA4: sharpen-bridge-and-omp-seats-2026-09-04.md must-do 9)")
    kick.add_argument("--thinking", choices=VALID_OMP_THINKING_LEVELS, default=None,
                      help="OMP thinking level passthrough (CD9)")

    ready = sub.add_parser("ready", help="publish one ARMED kickoff registration into ready/")
    ready.add_argument("--ask-id", required=True)

    claim = sub.add_parser(
        "claim-ready",
        help="claim one READY kickoff registration (ready/ -> claimed/) and print its argv")
    claim.add_argument("ask_id_positional", metavar="ASK_ID", nargs="?", default=None,
                       help="the ask id to claim; --ask-id is accepted for it too")
    claim.add_argument("--ask-id", dest="ask_id_flag", default=None,
                       help="the same ask id, named the way every other verb here names it")
    claim.add_argument("--newest", action="store_true",
                       help="claim the newest READY kickoff instead of a named one")
    claim.add_argument("--start-at", type=float, default=None,
                       help="wall-clock epoch to take the claim at; a start barrier so a "
                            "race between claimers can be exercised for real")

    scan = sub.add_parser("scan", help="list asks with a registration and a landed answer")
    scan.add_argument("--include-parked", action="store_true")

    consume = sub.add_parser("consume", help="run at most one continuation for one ask")
    consume.add_argument("--ask-id", required=True)
    consume.add_argument("--consumer", choices=CONSUMERS, default="watcher")
    consume.add_argument("--payload-cmd", default=None,
                         help="run this instead of the built-in stamp-receipt no-op")
    consume.add_argument("--start-at", type=float, default=None,
                         help="wall-clock epoch to begin at; a start barrier so a "
                              "race between consumers can be exercised for real")

    show = sub.add_parser("state", help="print one ask's CAS state as JSON")
    show.add_argument("--ask-id", required=True)

    args = parser.parse_args(argv)
    root = _default_root()

    try:
        if args.command in ("register", "kickoff"):
            fields = {
                "ask_id": args.ask_id, "row_key": args.row_key, "repo": args.repo,
                "cwd": args.cwd, "session_id": args.session_id,
                "expires_at": args.expires_at, "allowed_verbs": args.verb,
                "model": args.model,
            }
            if args.command == "kickoff":
                fields["kickoff_type"] = args.kickoff_type
                fields["harness"] = args.harness
                fields["thinking"] = args.thinking
            refusal = validate_registration_fields(
                fields, forbidden_model_marks=FORBIDDEN_MODEL_MARKS)
            if refusal is not None:
                sys.stderr.write("continuation: %s: %s\n" % (refusal.code, refusal.message))
                return EXIT_USAGE
            if parse_iso(args.expires_at) is None:
                sys.stderr.write("continuation: --expires-at must be a timezone-aware ISO-8601 stamp\n")
                return EXIT_USAGE
            print(kickoff(root, fields) if args.command == "kickoff"
                  else write_registration(root, fields))
            return 0

        if args.command == "ready":
            print(ready_kickoff(root, args.ask_id))
            return 0

        if args.command == "claim-ready":
            return _cli_claim_ready(root, args)

        if args.command == "scan":
            for ask_id in pending_asks(root, include_parked=args.include_parked):
                print(ask_id)
            return 0

        if args.command == "state":
            print(json.dumps(CasStore(root).read(args.ask_id).to_json(), indent=2))
            return 0

        if args.start_at is not None:
            while time.time() < args.start_at:
                time.sleep(0.001)
        outcome = run_once(
            root=root, ask_id=args.ask_id, consumer=args.consumer,
            payload=command_payload(args.payload_cmd) if args.payload_cmd else None,
            now=time.time(),
            cap=_env_float("LK_CONTINUATION_CHAIN_CAP", DEFAULT_CHAIN_CAP),
            lease_secs=_env_float("LK_CONTINUATION_LEASE_SECS", DEFAULT_LEASE_SECS),
            skew=_env_float("LK_CONTINUATION_SKEW_SECS", None),
        )
    except ContinuationError as exc:
        sys.stderr.write("continuation: %s\n" % exc)
        return EXIT_USAGE
    sys.stderr.write("continuation: %s [%s] %s\n" % (args.ask_id, outcome.kind, outcome.detail))
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
