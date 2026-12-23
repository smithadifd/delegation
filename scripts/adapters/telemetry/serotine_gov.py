#!/usr/bin/env python3
"""Stdlib-only emitter for serotine.gov.v1 governance events — the step-4
producer helper for ADR 0016 (foundry decisions/0016-governance-events.md) /
foundry roadmaps/gov-v1.md § Envelope.

FLAG-OFF BY DEFAULT — nothing emits live. This module is dormant code: the
paper ledger (wave-SoT session ledger + this repo's git history + the breaker's
own alert log) stays authoritative until a separate, supervised arming. Two
conditions must BOTH hold before a single byte is written:

  1. SEROTINE_GOV_EMIT is truthy (1 | true | yes | on, case-insensitive) — the
     arming flag. Unset/anything-else = disarmed = a silent no-op (the default).
  2. SEROTINE_GOV_SPOOL_DIR names an explicit destination directory. There is
     NO default path — a hardcoded default is exactly what flag-off forbids.
     Armed-but-no-destination = warn to stderr + no-op (fail-safe).

Even when armed, this writes LOCAL spool files only, and there is deliberately
NO ingest/push path here. Note the two halves of that, because only one of them
is still about something unbuilt: the gov INGEST LANE (ADR 0016 adoption step
5a) and the read-only ledger UI (5b) have SHIPPED in serotine — the wire form
this module writes is one a live consumer already accepts — but nothing carries
a line there from here. The destination is SEROTINE_GOV_SPOOL_DIR and nothing
else (Dn-3, see _emit), so a governance line still never leaves the machine from
this module. Adding transport is the separate supervised step, not a code change
here. (Contrast serotine_spool.py, which pushes run/event lines.)

Sibling of telemetry/serotine_spool.py: same stdlib-only posture (no package
manager), same single-write(2)-on-O_APPEND spool append, same
never-fail-the-producer contract — the public emit_* entry points NEVER raise
on a write failure and never block. (Author-time MISUSE — a bare freeze, a
terminal stage with no decision id — raises ValueError so the caller learns; a
live producer path wraps the call, so misuse still cannot break it.)

The five governance-event kinds (gov-v1.md § Governance event kinds):

    breaker-trip   point-in-time · actor breaker    · subject e.g. {domain}
    breaker-reset  point-in-time · actor operator   · a human reset ack
    countersign    point-in-time · actor operator   · git-mirror, needs commit_sha
    adjudication   staged        · proposer/ratifier · needs stage
    freeze         staged        · proposer/ratifier · needs stage + partner id

OQ5 — bare-freeze legality (gov-v1.md § Open questions 5; settled here at the
emitter step as ADR 0016 § Consequences directs): a `freeze` may NOT stand
alone. ADR 0016 authorizes only the adjudication+freeze pair sharing one
serotine.gov.id, so this emitter refuses to mint a solo freeze: emit_freeze()
REQUIRES a caller-supplied partner `gov_id` (the id of its adjudication) and
build_freeze() raises ValueError on a falsy one. The canonical entry point is
emit_adjudication_freeze(), which co-emits the pair on one id. This is an
authoring-boundary rule, not a schema change — the frozen schema is silent on
the pairing, so nothing here amends it. Loosening it later (a real bare-hold
use case) is a future ADR/schema-step call; you can always un-restrict, never
un-emit.

Every namespace occurrence is the literal, grep-able `serotine.` / `SEROTINE_`
prefix on purpose (telemetry/README.md § Renaming checklist).

CLI (the invocable form the session-handoff skill + the countersign commit-hook
call — see telemetry/README.md § Emitters):

    python3 serotine_gov.py breaker-trip    --subject-type domain     --subject-ref ai-coding-tasks
    python3 serotine_gov.py breaker-reset   --subject-type domain     --subject-ref ai-coding-tasks
    python3 serotine_gov.py countersign     --subject-type act-class  --subject-ref A3 --commit-sha d092dec
    python3 serotine_gov.py adjudication    --subject-type merge-class --subject-ref MC-3 --stage proposed
    python3 serotine_gov.py freeze          --subject-type merge-class --subject-ref MC-3 --stage proposed --gov-id <id>
    python3 serotine_gov.py adjudication-freeze --subject-type merge-class --subject-ref MC-3 --stage proposed

Disarmed (the default) every subcommand prints a one-line stderr notice and
exits 0 having written nothing. Armed, it appends the line(s) and prints the
serotine.gov.id to stdout (so a SWEEP can pass it back to resolve the pair).
"""

import argparse
import json
import os
import re
import socket
import sys
import time
from datetime import datetime

SCHEMA = "serotine.gov.v1"

FLAG_ENV = "SEROTINE_GOV_EMIT"          # arming flag; default unset = dormant
DEST_ENV = "SEROTINE_GOV_SPOOL_DIR"     # explicit destination dir; NO default

_TRUTHY = {"1", "true", "yes", "on"}

# json.dumps separators — match serotine_spool.py / serotine_usage.py build-line
# so a gov line reads byte-for-byte like its run/event siblings on the spool.
_SEPARATORS = (", ", ": ")

_KINDS = {"freeze", "breaker-trip", "breaker-reset", "countersign", "adjudication"}
_SUBJECT_TYPES = {"judge", "act-class", "merge-class", "domain"}
_STAGES = {"proposed", "ratified", "overturned"}
_STAGED_KINDS = {"adjudication", "freeze"}

# id lead char class, mirroring the schema's serotine.gov.id pattern lead.
_SLUG_BAD = re.compile(r"[^A-Za-z0-9._-]+")

# Schema patterns for the caller-supplied fields (serotine-gov-v1.schema.json,
# transcribed verbatim). Validated at build time so a hand-typed CLI id/time
# (e.g. `--gov-id nope`, `--time nope`) is rejected as author-time misuse BEFORE
# a schema-invalid line can reach the spool — the contract is that every emitted
# shape validates. Author misuse raises ValueError (the CLI turns it into a
# non-zero exit + message and writes nothing); a live producer wraps the call so
# it still cannot break the producer.
_ID_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*/[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}-[0-9a-f]{4}$")
_EVENT_ID_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*/"
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}-[0-9a-f]{4}$")
_TIME_RE = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(\.[0-9]+)?([+-][0-9]{2}:[0-9]{2}|Z)$")


def _check(field, value, rx):
    """Raise ValueError if a supplied value does not match its schema pattern.
    None passes (the field is absent/minted-valid). Author-time misuse only —
    keeps a malformed hand-typed id/time out of the spool."""
    if value is not None and not rx.match(str(value)):
        raise ValueError("serotine.%s %r does not match the schema pattern %s"
                         % (field, value, rx.pattern))


def flag_on():
    """True iff the arming flag SEROTINE_GOV_EMIT is set truthy."""
    return os.environ.get(FLAG_ENV, "").strip().lower() in _TRUTHY


def _dest_spool():
    """The gov spool file under the explicit SEROTINE_GOV_SPOOL_DIR, or None.
    No default path — the fail-safe when unset lives in _emit."""
    d = (os.environ.get(DEST_ENV) or "").strip()
    if not d:
        return None
    return os.path.join(os.path.expanduser(d), "spool.jsonl")


def _rfc3339():
    """RFC 3339 with explicit colon offset, seconds precision — the same shape
    serotine_spool._rfc3339 / lib.sh _lk_rfc3339 emit (2026-07-24T14:03:12-04:00)."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _stamp():
    """launchd-kit's YYYY-MM-DD_HHMMSS run stamp (LK_STAMP when exported)."""
    return os.environ.get("LK_STAMP") or time.strftime("%Y-%m-%d_%H%M%S")


def _rand4():
    return os.urandom(2).hex()


def _default_host():
    return os.environ.get("SEROTINE_HOST") \
        or socket.gethostname().split(".", 1)[0]


def _slug(subject_type, subject_ref):
    """<type>-<sanitized ref> — the serotine.gov.id lead. Sanitize any char
    outside [A-Za-z0-9._-] (notably '/' in a judge ref and whitespace) to '-',
    then trim leading/trailing separators. Matches gov-v1.md's illustrative
    leads (domain-ai-coding-tasks, act-class-A3) and always yields a
    schema-valid lead."""
    raw = "%s-%s" % (subject_type, subject_ref)
    slug = _SLUG_BAD.sub("-", raw).strip("-._") or "gov"
    return slug


def new_gov_id(subject_type, subject_ref, stamp=None):
    """<slug>/<YYYY-MM-DD_HHMMSS>-<4 hex> — the serotine.gov.id shape, the
    mechanical sibling of serotine.run.id / serotine.act.id."""
    return "%s/%s-%s" % (_slug(subject_type, subject_ref), stamp or _stamp(),
                         _rand4())


def _subject(subject_type, subject_ref):
    if subject_type not in _SUBJECT_TYPES:
        raise ValueError("serotine.subject.type must be one of %s, got %r"
                         % (sorted(_SUBJECT_TYPES), subject_type))
    if not subject_ref:
        raise ValueError("serotine.subject.ref is required (minLength 1)")
    return {"serotine.subject.type": subject_type,
            "serotine.subject.ref": str(subject_ref)}


def _base(kind, actor, subject_type, subject_ref, *, gov_id=None, time_=None,
          host=None, cause=None, report=None, act_id=None, event_id=None,
          run_id=None, job_label=None):
    """The base-required envelope + shared optionals, in the sibling key order
    (schema-discriminator first, then id/kind/actor/subject/time/host)."""
    if kind not in _KINDS:
        raise ValueError("serotine.gov.kind must be one of %s, got %r"
                         % (sorted(_KINDS), kind))
    subject = _subject(subject_type, subject_ref)
    line = {
        "serotine.schema": SCHEMA,
        "serotine.gov.id": gov_id or new_gov_id(subject_type, subject_ref),
        "serotine.gov.kind": kind,
        "serotine.gov.actor": actor,
        "serotine.gov.subject": subject,
        "serotine.gov.time": time_ or _rfc3339(),
        "host.name": host or _default_host(),
    }
    # Optionals — included only when supplied (each kept optional so a stripped
    # push line would still validate; see gov-v1.md § Free-text posture).
    if job_label or os.environ.get("SEROTINE_JOB_LABEL"):
        line["serotine.job.label"] = job_label or os.environ["SEROTINE_JOB_LABEL"]
    if cause:
        line["serotine.gov.cause"] = str(cause)
    if event_id:
        line["serotine.event.id"] = str(event_id)
    if act_id:
        line["serotine.act.id"] = str(act_id)
    if run_id:
        line["serotine.run.id"] = str(run_id)
    if report:
        line["serotine.gov.report"] = str(report)
    # Reject a malformed caller-supplied id/time/cross-link before it can reach
    # the spool (minted ids/default time always pass their pattern).
    _check("gov.id", line["serotine.gov.id"], _ID_RE)
    _check("gov.time", line["serotine.gov.time"], _TIME_RE)
    if "serotine.event.id" in line:
        _check("event.id", line["serotine.event.id"], _EVENT_ID_RE)
    if "serotine.act.id" in line:
        _check("act.id", line["serotine.act.id"], _ID_RE)
    if "serotine.run.id" in line:
        _check("run.id", line["serotine.run.id"], _ID_RE)
    return line


def _stage_actor(stage):
    """gov-v1.md § Lifecycle stage table: proposed⇒proposer, terminal⇒ratifier."""
    if stage not in _STAGES:
        raise ValueError("serotine.gov.stage must be one of %s, got %r"
                         % (sorted(_STAGES), stage))
    return "proposer" if stage == "proposed" else "ratifier"


# ---- builders (may raise ValueError on misuse; never touch the disk) --------

def build_breaker_trip(subject_type, subject_ref, **kw):
    """A domain/class circuit-breaker fires. Point-in-time, actor `breaker`,
    no stage (gov-v1.md § Lifecycle)."""
    return _base("breaker-trip", "breaker", subject_type, subject_ref, **kw)


def build_breaker_reset(subject_type, subject_ref, **kw):
    """A tripped breaker re-armed by a human ack (trust-ladder § 1). Point-in-
    time, actor `operator`, no stage. `cause` (the reset ack cause) is optional
    even here — the recorded copy lives in the spool/paper log; the field stays
    optional so a stripped push line still validates (gov-v1.md § Free-text)."""
    return _base("breaker-reset", "operator", subject_type, subject_ref, **kw)


def build_countersign(subject_type, subject_ref, commit_sha, **kw):
    """A machine-readable MIRROR of a signed trust-ladder grant commit — git
    stays authoritative, this is a regenerable pointer (gov-v1.md § Countersign).
    Point-in-time, actor `operator`, carries the required serotine.gov.commit_sha."""
    if not commit_sha or len(str(commit_sha)) < 7:
        raise ValueError("countersign requires serotine.gov.commit_sha (minLength 7)")
    line = _base("countersign", "operator", subject_type, subject_ref, **kw)
    line["serotine.gov.commit_sha"] = str(commit_sha)
    return line


def build_adjudication(subject_type, subject_ref, stage, *, gov_id=None, **kw):
    """An orchestrator-proposed / Andrew-ratified call. Staged; the actor is
    derived from the stage. A terminal stage (ratified|overturned) MUST carry
    the existing decision's gov_id — only `proposed` mints a fresh id."""
    actor = _stage_actor(stage)
    if gov_id is None:
        if stage != "proposed":
            raise ValueError("adjudication stage %r must reference the existing "
                             "decision's serotine.gov.id (only 'proposed' mints "
                             "a new one)" % stage)
        gov_id = new_gov_id(subject_type, subject_ref)
    line = _base("adjudication", actor, subject_type, subject_ref,
                 gov_id=gov_id, **kw)
    line["serotine.gov.stage"] = stage
    return line


def build_freeze(subject_type, subject_ref, stage, *, gov_id, **kw):
    """The hold that partners an adjudication. OQ5: NO bare freeze — gov_id is
    required (it is the partner adjudication's id, shared per gov-v1.md
    § Lifecycle). A falsy gov_id is a misuse, not a fresh decision."""
    if not gov_id:
        raise ValueError(
            "OQ5: a bare/standalone freeze is not authorized — emit_freeze "
            "requires the partner adjudication's serotine.gov.id (ADR 0016 "
            "authorizes only the adjudication+freeze pair sharing one id)")
    actor = _stage_actor(stage)
    line = _base("freeze", actor, subject_type, subject_ref, gov_id=gov_id, **kw)
    line["serotine.gov.stage"] = stage
    return line


# ---- the flag-gated writer (never raises on a write failure) ----------------

def _append(spool, obj):
    """Append one JSONL line: a single write(2) on an O_APPEND fd (family
    posture, matches serotine_spool._append) so concurrent writers interleave
    whole-line. Makes the destination dir. Asserts the write completed — a short
    write (never observed for a small line, but write(2) may return < len) is
    raised so _emit surfaces it on the warn-and-continue path rather than
    leaving a truncated record silently."""
    data = (json.dumps(obj, separators=_SEPARATORS) + "\n").encode("utf-8")
    spool_dir = os.path.dirname(spool)
    if spool_dir:
        os.makedirs(spool_dir, exist_ok=True)
    fd = os.open(spool, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        n = os.write(fd, data)
        if n != len(data):
            raise IOError("short spool write (%d of %d bytes)" % (n, len(data)))
    finally:
        os.close(fd)


def _emit(line):
    """The single gate every emitter passes through. Returns the line dict when
    it was written, else None. NEVER raises.

      - disarmed (flag off, the default) → silent no-op, return None.
      - armed but SEROTINE_GOV_SPOOL_DIR unset → warn + no-op (fail-safe: no
        hardcoded default path), return None.
      - write failure → warn-and-continue (Dn: the paper ledger is
        authoritative, so a lost dormant mirror line is non-fatal), return None.

    The destination is SEROTINE_GOV_SPOOL_DIR ONLY (Dn-3) — there is no
    caller-supplied path override, so emission requires BOTH the flag AND the
    explicit env destination, with no other way to select where a byte lands.
    """
    if not flag_on():
        return None
    dest = _dest_spool()
    if not dest:
        sys.stderr.write(
            "serotine_gov: %s is armed but %s is unset — refusing to emit "
            "(fail-safe; no default spool path).\n" % (FLAG_ENV, DEST_ENV))
        return None
    try:
        _append(dest, line)
        return line
    except Exception as e:  # noqa: BLE001 — never fail the producer
        sys.stderr.write("serotine_gov: gov spool write failed (%s) — "
                         "continuing; paper ledger stays authoritative.\n" % e)
        return None


# ---- emitters (build + flag-gated write) ------------------------------------

def emit_breaker_trip(subject_type, subject_ref, **kw):
    """Emit a breaker-trip. NEVER raises (a live breaker fronts this)."""
    try:
        return _emit(build_breaker_trip(subject_type, subject_ref, **kw))
    except Exception:  # noqa: BLE001
        return None


def emit_breaker_reset(subject_type, subject_ref, **kw):
    """Emit a breaker-reset (a human reset ack).

    Intended future call site (documented, NOT wired into breaker logic per the
    AB4 brief): the SUPERVISED arming step wires this to the operator's
    reset-ack — the moment Andrew re-arms a tripped ai-coding-tasks breaker with
    the cause recorded (trust-ladder § 1). usage_guard.py has no reset path
    today and none is invented here."""
    try:
        return _emit(build_breaker_reset(subject_type, subject_ref, **kw))
    except Exception:  # noqa: BLE001
        return None


def emit_countersign(subject_type, subject_ref, commit_sha, **kw):
    """Emit a countersign mirror. Misuse (short/empty sha) raises for the
    caller; a write failure does not."""
    return _emit(build_countersign(subject_type, subject_ref, commit_sha, **kw))


def emit_adjudication(subject_type, subject_ref, stage, *, gov_id=None, **kw):
    """Emit one adjudication stage line. Returns (gov_id, line-or-None)."""
    line = build_adjudication(subject_type, subject_ref, stage,
                              gov_id=gov_id, **kw)
    return line["serotine.gov.id"], _emit(line)


def emit_freeze(subject_type, subject_ref, stage, *, gov_id, **kw):
    """Emit one freeze stage line — gov_id REQUIRED (OQ5, see build_freeze)."""
    return _emit(build_freeze(subject_type, subject_ref, stage, gov_id=gov_id,
                              **kw))


def emit_adjudication_freeze(subject_type, subject_ref, stage, *, gov_id=None,
                             **kw):
    """The canonical pair (gov-v1.md § Lifecycle): an adjudication and the
    freeze that holds its subject, BOTH sharing one serotine.gov.id.

    `proposed` opens a decision (mints the shared id unless one is passed);
    `ratified`/`overturned` resolves the SAME decision (gov_id REQUIRED) and the
    freeze thaws by riding that terminal stage (not a separate kind). Returns
    (gov_id, [adjudication_line, freeze_line]) — either line may be None if the
    write was a no-op, but both share the id."""
    adj = build_adjudication(subject_type, subject_ref, stage, gov_id=gov_id,
                             **kw)
    shared_id = adj["serotine.gov.id"]
    frz = build_freeze(subject_type, subject_ref, stage, gov_id=shared_id, **kw)
    return shared_id, [_emit(adj), _emit(frz)]


# ---- CLI --------------------------------------------------------------------

_OPTIONAL_ARGS = ("cause", "report", "act_id", "event_id", "run_id",
                  "job_label", "gov_id", "time")


def _kw_from_args(args):
    kw = {}
    for name in _OPTIONAL_ARGS:
        val = getattr(args, name, None)
        if val:
            kw["time_" if name == "time" else name] = val
    return kw


def _disarmed_notice(cmd):
    sys.stderr.write(
        "serotine_gov: %s unset — governance emit is DISARMED (flag-off, the "
        "default). '%s' wrote nothing; the paper ledger stays authoritative. "
        "Arm with %s=1 and %s=<dir> in a supervised step.\n"
        % (FLAG_ENV, cmd, FLAG_ENV, DEST_ENV))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(
        prog="serotine_gov.py",
        description="Emit one serotine.gov.v1 governance line (flag-off by "
                    "default — nothing writes unless armed).")
    sub = ap.add_subparsers(dest="kind", required=True)

    def common(p, *, stage=False, commit=False, gov_id=False):
        p.add_argument("--subject-type", required=True, choices=sorted(_SUBJECT_TYPES))
        p.add_argument("--subject-ref", required=True)
        if stage:
            p.add_argument("--stage", required=True, choices=sorted(_STAGES))
        if commit:
            p.add_argument("--commit-sha", required=True)
        p.add_argument("--gov-id", required=gov_id, default=None,
                       help="existing decision id (required for a freeze and "
                            "for a terminal adjudication stage)")
        p.add_argument("--cause")
        p.add_argument("--report")
        p.add_argument("--act-id")
        p.add_argument("--event-id")
        p.add_argument("--run-id")
        p.add_argument("--job-label")
        p.add_argument("--time")

    common(sub.add_parser("breaker-trip"))
    common(sub.add_parser("breaker-reset"))
    common(sub.add_parser("countersign", ), commit=True)
    common(sub.add_parser("adjudication"), stage=True)
    common(sub.add_parser("freeze"), stage=True, gov_id=True)
    common(sub.add_parser("adjudication-freeze"), stage=True)

    args = ap.parse_args(argv)
    kw = _kw_from_args(args)

    # Fail-safe DISARMED short-circuit — exit 0 having written nothing.
    if not flag_on():
        _disarmed_notice(args.kind)
        return 0

    try:
        if args.kind == "breaker-trip":
            line = emit_breaker_trip(args.subject_type, args.subject_ref, **kw)
            ids = [line["serotine.gov.id"]] if line else []
        elif args.kind == "breaker-reset":
            line = emit_breaker_reset(args.subject_type, args.subject_ref, **kw)
            ids = [line["serotine.gov.id"]] if line else []
        elif args.kind == "countersign":
            line = emit_countersign(args.subject_type, args.subject_ref,
                                    args.commit_sha, **kw)
            ids = [line["serotine.gov.id"]] if line else []
        elif args.kind == "adjudication":
            gid, line = emit_adjudication(args.subject_type, args.subject_ref,
                                          args.stage, **kw)
            ids = [gid]
        elif args.kind == "freeze":
            line = emit_freeze(args.subject_type, args.subject_ref, args.stage,
                               **kw)
            ids = [args.gov_id]
        elif args.kind == "adjudication-freeze":
            gid, lines = emit_adjudication_freeze(args.subject_type,
                                                  args.subject_ref, args.stage,
                                                  **kw)
            ids = [gid]
        else:  # pragma: no cover — argparse guards this
            ap.error("unknown kind %r" % args.kind)
            return 2
    except ValueError as e:
        # Author-time misuse (bare freeze, terminal stage w/o id, bad enum).
        sys.stderr.write("serotine_gov: %s\n" % e)
        return 2

    for gid in ids:
        print(gid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
