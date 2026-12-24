"""Closed-schema validation for immutable version-1 event records."""
from __future__ import annotations

import argparse
import base64
import binascii
from datetime import datetime, timezone
from fractions import Fraction
import json
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any, Callable
from urllib.parse import unquote

MAX_FILE_SIZE = 262_144

ENVELOPE_KEYS = {
    "schema_version", "event_id", "kind", "recorded_at", "effective_at",
    "producer", "actor", "source_refs", "subject", "payload", "supersedes",
    "caused_by",
}
KINDS = {
    "queue.opened", "row.chartered", "row.decision", "row.outcome",
    "evidence.review", "evidence.ci", "evidence.merge", "election.recorded",
    "session.opened", "session.closed", "sot.archive_pointer",
    "sot.prose_span", "authority.cutover",
}
TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\Z")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
ULID_RE = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}\Z")
SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[45][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
ROW_RE = re.compile(r"[A-Z][A-Z0-9-]*[0-9][a-z]?\Z")
REPO_PR_RE = re.compile(r"[a-z0-9_.-]+/[a-z0-9_.-]+#[1-9][0-9]*\Z")
SESSION_RE = re.compile(r"session:[a-z0-9._:-]+\Z")
CANONICAL_SESSION_RE = re.compile(r"session:n:[1-9][0-9]*\Z")
SEGMENT_RE = re.compile(r"seg:[a-z0-9][a-z0-9._:-]{0,127}\Z")
POSITION_RE = re.compile(r"pos:(0|-?[1-9][0-9]*)/([1-9][0-9]*)\Z")
KEY_FORBIDDEN_RE = re.compile(
    r"(?:token|password|secret|authorization|api[_-]?key|private[_-]?key|transcript)", re.I
)
VALUE_FORBIDDEN_RES = tuple(re.compile(pattern, re.I) for pattern in (
    r"(?:proxy-)?authorization\s*:",
    r"\b(?:bearer|basic)\s+\S+",
    r"(?:op|onepassword)://",
    r"\b(?:gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]+)",
    r"\b(?:api[ _-]?key|password|private[ _-]?key)\s*[:=]",
    r"(?:~|\$HOME)/\.(?:omp|claude)(?:/|\b)",
    r"\$\{HOME\}/",
    r"/Users/[^/]+/\.(?:omp|claude)(?:/|\b)",
    r"\bKeychain\b",
    r"(?:^|[\s\"'=])/(?!/)\S+",
    r"\S+\.jsonl(?:\b|$)",
    r"\.omp/agent/sessions|\.claude/projects|history://|agent://",
    r"\b(?:assistant|system|user|tool)\s*:\s*(?:to=|recipient=|tool_call)",
))


class EventInvalid(ValueError):
    """An event violates one named rule in the closed contract."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def _fail(reason: str) -> None:
    raise EventInvalid(reason)


def _closed(obj: Any, keys: set[str]) -> dict[str, Any]:
    if type(obj) is not dict:
        _fail("bad-type")
    actual = set(obj)
    if actual - keys:
        _fail("unknown-key")
    if keys - actual:
        _fail("missing-key")
    return obj


def _string(value: Any, *, nullable: bool = False, pattern: re.Pattern[str] | None = None) -> None:
    if value is None and nullable:
        return
    if type(value) is not str or not value or (pattern is not None and pattern.fullmatch(value) is None):
        _fail("bad-type")


def _integer(value: Any, minimum: int = 1, *, nullable: bool = False) -> None:
    if value is None and nullable:
        return
    if type(value) is not int or value < minimum:
        _fail("bad-type")


def _enum(value: Any, choices: set[str], *, nullable: bool = False) -> None:
    if value is None and nullable:
        return
    if type(value) is not str or value not in choices:
        _fail("bad-type")


def _array(value: Any, item: Callable[[Any], None], *, nonempty: bool = False) -> None:
    if type(value) is not list or (nonempty and not value):
        _fail("bad-type")
    seen: set[str] = set()
    for entry in value:
        item(entry)
        marker = json.dumps(entry, sort_keys=True, separators=(",", ":"))
        if marker in seen:
            _fail("bad-type")
        seen.add(marker)


def _timestamp(value: Any, *, nullable: bool = False) -> None:
    if value is None and nullable:
        return
    _string(value, pattern=TIMESTAMP_RE)
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        _fail("bad-type")


def _date(value: Any, *, nullable: bool = False) -> None:
    if value is None and nullable:
        return
    _string(value, pattern=DATE_RE)
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        _fail("bad-type")


def _scan(value: Any) -> None:
    if type(value) is dict:
        for key, child in value.items():
            if KEY_FORBIDDEN_RE.search(key) and key != "provenance":
                _fail("forbidden-credential")
            _scan(key)
            _scan(child)
    elif type(value) is list:
        for child in value:
            _scan(child)
    elif type(value) is str:
        decoded = unquote(value)
        if any(pattern.search(candidate) for candidate in (value, decoded) for pattern in VALUE_FORBIDDEN_RES):
            _fail("forbidden-credential")


def _ulid_timestamp(event_id: str) -> str:
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    millis = 0
    for char in event_id[:10]:
        millis = millis * 32 + alphabet.index(char)
    try:
        stamp = datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        _fail("invalid-ulid")
    return stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _source_path(value: str) -> bool:
    path = PurePosixPath(value)
    if value.startswith(("/", "~")) or "\\" in value or any(part in {"", ".", ".."} for part in path.parts):
        return False
    parts = path.parts
    return (
        len(parts) == 2 and parts[0] in {"roadmaps", "topics", "decisions", "standards"} and parts[1].endswith(".md")
    ) or (
        len(parts) == 3 and parts[0:2] == ("roadmaps", "wave-archive") and parts[2].endswith(".md")
    )


def _validate_source_ref(value: Any) -> None:
    ref = _closed(value, {"git_sha", "path", "start_line", "end_line", "start_byte", "end_byte", "pr"})
    if ref["git_sha"] is not None and (type(ref["git_sha"]) is not str or SHA_RE.fullmatch(ref["git_sha"]) is None):
        _fail("invalid-source-ref")
    if ref["path"] is not None and (type(ref["path"]) is not str or not _source_path(ref["path"])):
        _fail("invalid-source-ref")
    for start, end, minimum in (("start_line", "end_line", 1), ("start_byte", "end_byte", 0)):
        left, right = ref[start], ref[end]
        if (left is None) != (right is None):
            _fail("invalid-source-ref")
        if left is not None and (type(left) is not int or type(right) is not int or left < minimum or right < left):
            _fail("invalid-source-ref")
    if ref["pr"] is not None and (type(ref["pr"]) is not str or REPO_PR_RE.fullmatch(ref["pr"]) is None):
        _fail("invalid-source-ref")


def _validate_segment(value: Any) -> bytes:
    segment = _closed(value, {"segment_key", "position_key", "role", "utf8_base64"})
    if type(segment["segment_key"]) is not str or SEGMENT_RE.fullmatch(segment["segment_key"]) is None:
        _fail("invalid-render-segment")
    match = POSITION_RE.fullmatch(segment["position_key"]) if type(segment["position_key"]) is str else None
    if match is None or Fraction(int(match.group(1)), int(match.group(2))).denominator != int(match.group(2)):
        _fail("invalid-render-segment")
    if type(segment["role"]) is not str or segment["role"] not in {"primary", "queue_table_row", "contract", "evidence", "session", "pointer", "prose", "separator"}:
        _fail("invalid-render-segment")
    try:
        decoded = base64.b64decode(segment["utf8_base64"], validate=True)
        if base64.b64encode(decoded).decode("ascii") != segment["utf8_base64"]:
            _fail("invalid-render-segment")
        decoded.decode("utf-8")
    except EventInvalid:
        raise
    except (TypeError, ValueError, UnicodeDecodeError, binascii.Error):
        _fail("invalid-render-segment")
    _scan(decoded.decode("utf-8"))
    return decoded


FIELD_KEYS: dict[str, set[str]] = {
    "queue.opened": {"queue", "heading_raw", "opened_on"},
    "row.chartered": {"queue", "row_id", "title", "intent_raw", "intent", "origin_raw", "goal_raw", "goal_class", "outcome_raw", "questions_raw", "decisions_raw", "placement", "who", "size", "source", "constraints_raw", "ceremony", "merge_class", "tag", "tag_why", "carried_from"},
    "row.decision": {"receipt_id", "row_id", "queue", "pr", "reviewed_head", "outcome", "merge_sha", "decisions_line"},
    "row.outcome": {"session_key", "session_n", "row_id", "outcome", "pr", "ci_raw"},
    "evidence.review": {"evidence_id", "session_key", "session_n", "row_id", "verdict", "reviewer", "round", "source_type", "source_ref"},
    "evidence.ci": {"evidence_id", "pr", "run_id", "head_sha", "conclusion", "jobs"},
    "evidence.merge": {"evidence_id", "repo", "sha", "pr", "row_id", "method"},
    "election.recorded": {"election_id", "row_id", "instrument", "elected_label", "elected_description", "question", "date", "rejected_labels"},
    "session.opened": {"session_key", "session_n", "heading_raw", "date", "session_kind", "queue"},
    "session.closed": {"session_key", "session_n", "heading_raw", "calibration_raw", "spawn_total", "spawn_exempt"},
    "sot.archive_pointer": {"pointer_id", "pass_id", "wave", "part", "of_parts", "archive_path", "body_sha256", "begin_comment", "pointer_markdown", "end_comment"},
    "sot.prose_span": {"span_id", "role"},
    "authority.cutover": {"source_git_sha", "source_body_sha256", "pre_cutover_manifest_sha256", "projection_body_sha256", "coverage_report_sha256", "consumer_inventory_sha256", "toolkit_release_sha", "target_path", "authority_effective_at", "q1_election_id", "q_cutover_election_id"},
}


def _validate_fields(kind: str, value: Any) -> str:
    fields = _closed(value, FIELD_KEYS[kind])
    def string(name: str, **kwargs: Any) -> None: _string(fields[name], **kwargs)
    def enum(name: str, choices: set[str], **kwargs: Any) -> None: _enum(fields[name], choices, **kwargs)
    def integer(name: str, minimum: int = 1, **kwargs: Any) -> None: _integer(fields[name], minimum, **kwargs)
    if kind == "queue.opened":
        string("queue", pattern=re.compile(r"[A-Z]+\Z")); string("heading_raw"); _date(fields["opened_on"], nullable=True)
        return f"queue:{fields['queue']}"
    if kind == "row.chartered":
        string("queue", pattern=re.compile(r"[A-Z]+\Z")); string("row_id", pattern=ROW_RE)
        for name in ("title", "intent_raw", "origin_raw", "goal_raw", "outcome_raw", "questions_raw", "decisions_raw"): string(name)
        enum("intent", {"CONFIRMED", "MECHANICAL", "BOUNDED_EXPERIMENT", "UNRESOLVED"}, nullable=True)
        enum("goal_class", {"GROWTH", "RELIABILITY", "OBLIGATION", "PERSONAL"}, nullable=True)
        enum("placement", {"queue", "session_stamp"})
        for name in ("who", "source", "constraints_raw", "ceremony", "merge_class", "tag", "tag_why"): string(name, nullable=True)
        enum("size", {"S", "M", "L"}, nullable=True)
        carried = fields["carried_from"]
        if carried is not None:
            carried = _closed(carried, {"queue", "row_id"}); _string(carried["queue"], pattern=re.compile(r"[A-Z]+\Z")); _string(carried["row_id"], pattern=ROW_RE)
        return f"charter:{fields['queue']}:{fields['row_id']}:{fields['placement']}"
    if kind == "row.decision":
        string("receipt_id", pattern=UUID_RE); string("row_id", pattern=ROW_RE); string("queue", nullable=True, pattern=re.compile(r"[A-Z]+\Z")); string("pr", nullable=True, pattern=REPO_PR_RE); string("reviewed_head", nullable=True, pattern=SHA_RE); enum("outcome", {"MERGED", "DRAFT", "READY", "RECEIPT", "CLOSED", "DECLINED"}); string("merge_sha", nullable=True, pattern=SHA_RE); string("decisions_line")
        return f"decision:{fields['receipt_id']}"
    if kind == "row.outcome":
        _validate_session_fields(fields); string("row_id", pattern=ROW_RE); enum("outcome", {"DONE", "DEFERRED", "BLOCKED", "ROUTED", "HELD"}); string("pr", nullable=True, pattern=REPO_PR_RE); string("ci_raw")
        return f"outcome:{fields['session_key']}:{fields['row_id']}"
    if kind == "evidence.review":
        string("evidence_id", pattern=UUID_RE); _validate_session_fields(fields); string("row_id", pattern=ROW_RE); enum("verdict", {"APPROVE", "APPROVE_WITH_FINDINGS", "REQUEST_CHANGES"}); string("reviewer"); integer("round"); enum("source_type", {"file", "pr"}); string("source_ref")
        if fields["source_type"] == "file" and not _source_path(fields["source_ref"]): _fail("invalid-fields")
        if fields["source_type"] == "pr" and REPO_PR_RE.fullmatch(fields["source_ref"]) is None: _fail("invalid-fields")
        return f"review:{fields['evidence_id']}"
    if kind == "evidence.ci":
        string("evidence_id", pattern=UUID_RE); string("pr", pattern=REPO_PR_RE); integer("run_id"); string("head_sha", pattern=SHA_RE); enum("conclusion", {"success", "failure", "skipped", "cancelled"})
        def job(item: Any) -> None:
            item = _closed(item, {"name", "conclusion"}); _string(item["name"]); _enum(item["conclusion"], {"success", "failure", "skipped", "cancelled"})
        _array(fields["jobs"], job)
        if fields["conclusion"] == "success" and not fields["jobs"]: _fail("invalid-fields")
        if len({job["name"] for job in fields["jobs"]}) != len(fields["jobs"]): _fail("invalid-fields")
        return f"ci:{fields['evidence_id']}"
    if kind == "evidence.merge":
        string("evidence_id", pattern=UUID_RE); string("repo", pattern=re.compile(r"[a-z0-9_.-]+/[a-z0-9_.-]+\Z")); string("sha", pattern=SHA_RE); string("pr", nullable=True, pattern=REPO_PR_RE); string("row_id", pattern=ROW_RE); enum("method", {"squash", "merge", "cherry-pick", "direct-main"})
        return f"merge:{fields['evidence_id']}"
    if kind == "election.recorded":
        string("election_id", pattern=UUID_RE); string("row_id", pattern=ROW_RE)
        for name in ("instrument", "elected_label", "elected_description", "question"): string(name)
        _date(fields["date"]); _array(fields["rejected_labels"], _string, nonempty=True)
        return f"election:{fields['election_id']}"
    if kind in {"session.opened", "session.closed"}:
        _validate_session_fields(fields); string("heading_raw")
        if kind == "session.opened":
            _date(fields["date"], nullable=True); enum("session_kind", {"ROLL", "CHART", "SWEEP", "MERGE", "CUTS", "SEAT", "UNKNOWN"}); string("queue", nullable=True, pattern=re.compile(r"[A-Z]+\Z"))
            match = re.fullmatch(r"## Session #([1-9][0-9]*)", fields["heading_raw"])
            if match and (fields["session_n"] != int(match.group(1)) or fields["session_key"] != f"session:n:{match.group(1)}"): _fail("invalid-session")
        else:
            string("calibration_raw", nullable=True); integer("spawn_total", 0, nullable=True); string("spawn_exempt", nullable=True)
        prefix = "session-open" if kind == "session.opened" else "session-close"
        return f"{prefix}:{fields['session_key']}"
    if kind == "sot.archive_pointer":
        if not ((type(fields["pointer_id"]) is str and UUID_RE.fullmatch(fields["pointer_id"])) or (type(fields["pointer_id"]) is str and re.fullmatch(r"import-[0-9]{6}", fields["pointer_id"]))): _fail("bad-type")
        string("pass_id", pattern=re.compile(r"[A-Z]+[0-9]+\Z")); string("wave", pattern=re.compile(r"[A-Z]+\Z")); integer("part"); integer("of_parts")
        if fields["part"] > fields["of_parts"]: _fail("invalid-fields")
        string("archive_path", pattern=re.compile(r"roadmaps/wave-archive/queue-[a-z]+\.md\Z")); string("body_sha256", nullable=True, pattern=SHA256_RE)
        for name in ("begin_comment", "pointer_markdown", "end_comment"): string(name)
        return f"archive:{fields['pointer_id']}"
    if kind == "sot.prose_span":
        if not ((type(fields["span_id"]) is str and UUID_RE.fullmatch(fields["span_id"])) or (type(fields["span_id"]) is str and re.fullmatch(r"import-[0-9]{6}", fields["span_id"]))): _fail("bad-type")
        enum("role", {"title", "state", "standing-0", "standing-3", "standing-4", "standing-4-prior", "standing-5", "standing-6", "queue-preamble", "session-narrative", "separator", "other"})
        return f"prose:{fields['span_id']}"
    for name in ("source_git_sha", "toolkit_release_sha"): string(name, pattern=SHA_RE)
    for name in ("source_body_sha256", "pre_cutover_manifest_sha256", "projection_body_sha256", "coverage_report_sha256", "consumer_inventory_sha256"): string(name, pattern=SHA256_RE)
    if fields["target_path"] != "roadmaps/wave-current.md": _fail("invalid-fields")
    _timestamp(fields["authority_effective_at"]); string("q1_election_id", pattern=UUID_RE); string("q_cutover_election_id", pattern=UUID_RE)
    return "authority:wave-current"


def _validate_session_fields(fields: dict[str, Any]) -> None:
    _string(fields["session_key"], pattern=SESSION_RE); _integer(fields["session_n"], nullable=True)
    key = fields["session_key"]
    if fields["session_n"] is None:
        if CANONICAL_SESSION_RE.fullmatch(key): _fail("invalid-session")
    elif key != f"session:n:{fields['session_n']}":
        _fail("invalid-session")


def _validate_provenance(value: Any, source_refs: list[Any], actor: dict[str, Any], kind: str, fields: Any) -> None:
    keys = {"type", "quote", "reference", "instrument", "elected_label", "elected_description", "question", "date", "rejected_labels", "source_event_ids"}
    provenance = _closed(value, keys)
    ptype = provenance["type"]
    _enum(ptype, {"git_import", "andrew_quote", "structured_election", "sharpen_transcript", "mechanical"})
    for name in ("quote", "reference", "instrument", "elected_label", "elected_description", "question"): _string(provenance[name], nullable=True)
    _date(provenance["date"], nullable=True); _array(provenance["rejected_labels"], _string); _array(provenance["source_event_ids"], lambda value: _string(value, pattern=ULID_RE))
    required: dict[str, tuple[str, ...]] = {
        "git_import": ("reference",), "andrew_quote": ("quote", "reference"),
        "structured_election": ("instrument", "elected_label", "elected_description", "question", "date"),
        "sharpen_transcript": ("quote", "reference", "question", "date", "elected_description"),
        "mechanical": ("reference",),
    }
    arrays = {"rejected_labels", "source_event_ids"}
    permitted = set(required[ptype]) | ({"rejected_labels"} if ptype == "structured_election" else set()) | ({"source_event_ids"} if ptype == "mechanical" else set())
    if any(provenance[name] is None for name in required[ptype]) or (ptype == "structured_election" and not provenance["rejected_labels"]): _fail("invalid-provenance")
    if any(provenance[name] is not None for name in keys - {"type"} - arrays - permitted): _fail("invalid-provenance")
    if any(provenance[name] for name in arrays - permitted): _fail("invalid-provenance")
    andrew_types = {"andrew_quote", "structured_election", "sharpen_transcript"}
    if (actor["authority"] == "andrew") != (ptype in andrew_types): _fail("invalid-provenance")
    complete_ref = any(ref["git_sha"] is not None and ref["path"] is not None and ref["start_line"] is not None and ref["start_byte"] is not None for ref in source_refs)
    if ptype == "git_import" and (
        not source_refs
        or any(
            ref["git_sha"] is None
            or ref["path"] is None
            or ref["start_line"] is None
            or ref["start_byte"] is None
            for ref in source_refs
        )
    ):
        _fail("invalid-provenance")
    if ptype in andrew_types and not complete_ref: _fail("invalid-provenance")
    if kind == "row.chartered" and fields is not None and fields["intent"] == "CONFIRMED" and ptype not in andrew_types: _fail("invalid-provenance")
    if kind == "election.recorded" and fields is not None:
        if ptype != "structured_election" or any(fields[name] != provenance[name] for name in ("instrument", "elected_label", "elected_description", "question", "date", "rejected_labels")): _fail("invalid-provenance")


def validate_event(obj: Any) -> None:
    """Validate one parsed event object, raising ``EventInvalid`` on refusal."""
    event = _closed(obj, ENVELOPE_KEYS)
    _scan(event)
    if event["schema_version"] != 1 or type(event["schema_version"]) is not int:
        _fail("unknown-version")
    if type(event["kind"]) is not str or event["kind"] not in KINDS:
        _fail("unknown-kind")
    event_id = event["event_id"]
    if type(event_id) is not str or ULID_RE.fullmatch(event_id) is None:
        _fail("invalid-ulid")
    _timestamp(event["recorded_at"])
    if event["recorded_at"] != _ulid_timestamp(event_id):
        _fail("recorded-at-mismatch")
    _timestamp(event["effective_at"], nullable=True)
    producer = _closed(event["producer"], {"tool", "version"}); _string(producer["tool"]); _string(producer["version"])
    actor = _closed(event["actor"], {"authority", "session_n", "label"}); _enum(actor["authority"], {"andrew", "session", "tool", "lane"}); _integer(actor["session_n"], nullable=True); _string(actor["label"])
    _array(event["source_refs"], _validate_source_ref)
    subject = _closed(event["subject"], {"identity_key", "document_key"}); _string(subject["identity_key"])
    if subject["document_key"] != "wave-current": _fail("invalid-identity")
    _array(event["supersedes"], lambda value: _string(value, pattern=ULID_RE)); _array(event["caused_by"], lambda value: _string(value, pattern=ULID_RE))
    payload = _closed(event["payload"], {"fields", "render_segments", "render_owner_identity", "extracted_ok", "provenance", "backdated_reason", "future_effective_reason", "correction_reason", "tombstone", "reason"})
    if type(payload["extracted_ok"]) is not bool or type(payload["tombstone"]) is not bool: _fail("bad-type")
    for name in ("render_owner_identity", "backdated_reason", "future_effective_reason", "correction_reason", "reason"): _string(payload[name], nullable=True)
    _array(payload["render_segments"], _validate_segment)
    segment_keys = [item["segment_key"] for item in payload["render_segments"]]
    positions = [item["position_key"] for item in payload["render_segments"]]
    if len(segment_keys) != len(set(segment_keys)) or len(positions) != len(set(positions)): _fail("invalid-render-segment")
    fields = None if payload["tombstone"] else payload["fields"]
    if payload["tombstone"]:
        if payload["fields"] is not None or not payload["extracted_ok"] or payload["reason"] is None or payload["correction_reason"] is not None or payload["render_segments"]: _fail("invalid-supersession")
    else:
        if fields is None: _fail("invalid-supersession")
        expected_identity = _validate_fields(event["kind"], fields)
        if subject["identity_key"] != expected_identity: _fail("invalid-identity")
        if event["supersedes"]:
            if payload["correction_reason"] is None or payload["reason"] is not None: _fail("invalid-supersession")
            if payload["render_owner_identity"] is None and any(
                not base64.b64decode(segment["utf8_base64"])
                for segment in payload["render_segments"]
            ):
                _fail("invalid-supersession")
        elif payload["correction_reason"] is not None or payload["reason"] is not None: _fail("invalid-supersession")
        ordinary_render = bool(payload["render_segments"]) and payload["render_owner_identity"] is None
        semantic_render = not payload["render_segments"] and payload["render_owner_identity"] is not None
        cutover_render = event["kind"] == "authority.cutover" and not payload["render_segments"] and payload["render_owner_identity"] is None
        if not (ordinary_render or semantic_render or cutover_render): _fail("invalid-fields")
    earlier = event["effective_at"] is not None and event["effective_at"] < event["recorded_at"]
    later = event["effective_at"] is not None and event["effective_at"] > event["recorded_at"]
    expected_backdated = payload["backdated_reason"] is not None
    expected_future = payload["future_effective_reason"] is not None
    if expected_backdated != earlier or expected_future != later: _fail("invalid-temporal")
    if event["kind"] == "authority.cutover":
        if not payload["extracted_ok"] or payload["tombstone"] or event["supersedes"] or payload["render_segments"] or payload["render_owner_identity"] is not None or event["effective_at"] != fields["authority_effective_at"] or actor["authority"] != "andrew" or payload["provenance"]["type"] != "structured_election": _fail("invalid-fields")
    _validate_provenance(payload["provenance"], event["source_refs"], actor, event["kind"], fields)
    if event["kind"] == "row.chartered" and fields is not None and payload["extracted_ok"] and (fields["intent"] is None or fields["goal_class"] is None): _fail("invalid-fields")

def validate_history(events: list[Any]) -> None:
    """Validate supersession and render ownership across a complete event set."""
    if type(events) is not list:
        _fail("bad-type")
    by_id: dict[str, dict[str, Any]] = {}
    for event in events:
        validate_event(event)
        event_id = event["event_id"]
        if event_id in by_id:
            _fail("duplicate-event-id")
        by_id[event_id] = event

    successors: dict[str, set[str]] = {event_id: set() for event_id in by_id}
    for event_id, event in by_id.items():
        for target_id in event["supersedes"]:
            target = by_id.get(target_id)
            if target is None:
                _fail("missing-supersedes-target")
            if (
                event["kind"] != target["kind"]
                or event["subject"] != target["subject"]
                or (
                    not event["payload"]["tombstone"]
                    and (
                        event["payload"]["render_owner_identity"]
                        != target["payload"]["render_owner_identity"]
                        or _coordinates(event) != _coordinates(target)
                    )
                )
            ):
                _fail("supersession-mismatch")
            successors[target_id].add(event_id)

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(event_id: str) -> None:
        if event_id in visiting:
            _fail("supersession-cycle")
        if event_id in visited:
            return
        visiting.add(event_id)
        for target_id in by_id[event_id]["supersedes"]:
            visit(target_id)
        visiting.remove(event_id)
        visited.add(event_id)

    for event_id in by_id:
        visit(event_id)

    identities: dict[str, list[str]] = {}
    for event_id, event in by_id.items():
        identities.setdefault(event["subject"]["identity_key"], []).append(event_id)
    for event_ids in identities.values():
        terminals = [event_id for event_id in event_ids if not successors[event_id]]
        if len(terminals) != 1:
            _fail("terminal-count")

    for event in by_id.values():
        owner = event["payload"]["render_owner_identity"]
        if owner is None:
            continue
        owner_ids = identities.get(owner, [])
        owner_terminals = [by_id[event_id] for event_id in owner_ids if not successors[event_id]]
        if (
            owner == event["subject"]["identity_key"]
            or len(owner_terminals) != 1
            or owner_terminals[0]["payload"]["tombstone"]
            or owner_terminals[0]["payload"]["render_owner_identity"] is not None
            or not owner_terminals[0]["payload"]["render_segments"]
        ):
            _fail("render-owner-invalid")


def _coordinates(event: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [
        (segment["segment_key"], segment["position_key"], segment["role"])
        for segment in event["payload"]["render_segments"]
    ]


def _load(path: Path) -> Any:
    data = path.read_bytes()
    if len(data) > MAX_FILE_SIZE:
        _fail("file-too-large")
    try:
        text = data.decode("utf-8-sig")
        if data.startswith(b"\xef\xbb\xbf"):
            _fail("invalid-json")
        return json.loads(text, object_pairs_hook=_no_duplicates)
    except (UnicodeDecodeError, json.JSONDecodeError):
        _fail("invalid-json")


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            _fail("unknown-key")
        obj[key] = value
    return obj


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="validator.py")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args(argv)
    if not args.files:
        parser.print_usage(sys.stderr)
        return 2
    invalid = False
    for name in args.files:
        try:
            validate_event(_load(Path(name)))
        except (EventInvalid, OSError) as exc:
            reason = exc.reason if isinstance(exc, EventInvalid) else "unreadable-file"
            print(f"{name}: {reason}", file=sys.stderr)
            invalid = True
        except Exception:
            print(f"{name}: internal-error", file=sys.stderr)
            invalid = True
    return int(invalid)


if __name__ == "__main__":
    raise SystemExit(main())
