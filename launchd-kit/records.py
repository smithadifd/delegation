#!/usr/bin/env python3
"""records.py — Stage-3 record writes for the feedback broker.

This hand-run stage records a completed elicitation in four destinations:

  1. the ticket: an additive comment through the existing Notion client;
  2. the ledger item: one item.linked event naming the ticket's page URL;
  3. the local stamp: a create-once file under <root>/ledger/;
  4. the herald receipt: written last, because it means all writes landed.

Before any ticket call, the registered row must name an item whose current
spec has exactly one contract: v3 block bound to that row and accepted by the
shared contract grammar. LEDGER_DB is required and is never created here.

WHAT THIS IS NOT. It does not arm anything: no plist, no `launchctl`, no install
step, and `herald-watch-run.sh` is deliberately NOT wired to it (a test asserts
the wrapper never names this file). It is not a payload at stage 1's payload
seam either — stage 2 already holds that slot, and this module runs AFTER a
resume completes, on the record that resume left. It never touches herald's
`answers/` or `notes/` directories: those are the transport's inputs, this is
the transport's output, and the only path it may create under `~/.herald` is
`receipts/<askId>.json`. The CLI is plan-only unless `--exec` (stage 2's D12
precedent), so a stray invocation writes nothing anywhere.

THE SEAMS.

  (1) The completed-elicitation record  -> load_completion / Completion
      The module's input. A write-once record beside stage 1's registration and
      stage 2's interview, holding what the resumed seat produced: the elicited
      spec, the ticket page, the SoT file and field. Typed and fail-closed with
      the same trust posture as its two predecessors — O_NOFOLLOW, ownership and
      mode on the fd, size-capped, closed key sets, unknown keys refused. The
      file is the boundary, not the writer.

  (2) The write scope                   -> WriteScope (INTERNAL seam)
      The one place a destination is judged in or out of `continuation.py:51`'s
      scope, and the only thing that may say yes. Declared internal rather than
      external on purpose (codebase-design.md: one adapter is a hypothetical
      seam): nothing varies across it, it exists so the refusal path has a
      single location and the suite has one surface to aim negative fixtures at.

  (3) The ticket client                 -> ticket_client (EXTERNAL seam)
      `(method, path, body) -> dict`, which is exactly `notion_tasks.api`'s
      interface. Two real adapters: the lazily-loaded skill client in
      production, a recorder in the suite. Every call is additionally wrapped by
      `scoped_ticket_client`, which refuses any (method, path) other than a
      comment POST on the declared page and a read of that same page's thread —
      so a mis-wired call site cannot reach `PATCH /pages/<id>` or a database,
      and the refusal is provable without a network.

  (4) The ledger item                   -> _probe_row / ensure_link
      Admission reads the current spec read-only. The write compares any stored
      event under the content-addressed key before appending one item.linked.
      Conflicts refuse; attribution is fixed rather than session-dependent.

  (5) The create-once sink              -> create_once
      `wx` semantics — O_CREAT|O_EXCL, 0600, fsynced — shared by the ledger
      stamp and the herald receipt. It REFUSES rather than overwrites, and an
      existing file carrying the same record hash is reported as an idempotent
      no-op rather than an error.

IDEMPOTENCY. Every write is keyed on (ask id, record hash), where the record
hash is the sha256 of the canonical (ask, row, option, answer hash, ticket page,
SoT path, SoT field, spec) — content-addressed, never time-addressed, so the
same completed elicitation is the same record forever. Three destinations are
checked against themselves: the link event, local stamp and herald receipt.
Notion is the one destination that cannot be re-read offline, so it alone is
journaled:
a `begin` marker before the call and a `done` marker after. A `begin` with no
`done` means a run died between the request and the record, and the comment may
or may not exist; rather than risk a duplicate OR hand the operator a manual
step, the next run READS that page's own comment thread for the reference and
decides. Only a thread that cannot be read at all refuses.

TRUST BOUNDARY / RESIDUAL. The item id comes from the registration, never the
completion. The completion's sotPath remains required, absolute and hashed,
but is never opened. The herald path is computed, never read from a record.
The ticket page id, by contrast, can only come from the completion
record: herald's ask record carries no ticket pointer, so there is no
independently-written state to cross-check it against, and a page id inside the
same Notion workspace cannot be distinguished offline. The mitigations are named
rather than assumed: the completion record is write-once and ask-bound, the only
write shape reachable from here is an ADDITIVE comment (never a property patch,
never a delete, never a database write), and the page id must be a canonical
Notion uuid so it can never be read as a path or a flag.

EXIT CODES (stages 1 and 2's, unchanged; this stage adds none):
    0  recorded        the record landed, or was already there (a no-op)
    2  usage/config    the caller is wrong; nothing was read or written
    3  refused         a record or a destination failed validation  -> ALERT
    4  yielded         nothing to do
    9  planned         CLI plan-only mode: this is what WOULD be written

ENV CONTRACT: LK_CONTINUATION_DIR, HERALD_STATE_DIR and LEDGER_DB.
No clock override, for stage 1's reason.

USAGE:
    records.py complete --ask-id ID --from-file COMPLETION.json
    records.py plan     --ask-id ID
    records.py record   --ask-id ID [--consumer watcher|session] [--exec]
"""

import argparse
import dataclasses
import errno
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import stat as statmod
import sys
from pathlib import Path
import time


# --- stage 1, loaded as a sibling ------------------------------------------- #
def _load_continuation():
    """`launchd-kit/` is a directory with a hyphen, so it is not a package and
    `import continuation` cannot work from an arbitrary cwd. Load the sibling by
    path — and reuse an already-loaded one, so a caller that loaded stage 1
    first (the suites do) shares its classes rather than getting a second,
    isinstance-incompatible copy. Same helper stage 2 uses, same reason."""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "continuation.py")
    existing = sys.modules.get("continuation")
    if existing is not None and getattr(existing, "__file__", None) == path:
        return existing
    spec = importlib.util.spec_from_file_location("continuation", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["continuation"] = module
    spec.loader.exec_module(module)
    return module


cont = _load_continuation()

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "_lib"))
from contract_grammar import (
    CONTRACT_MARKER, CONTRACT_FIELDS, ContractShapeError, ROW_ID_PATTERN,
    contract_heading_id, parse_contract_fields,
)
from ledger import IdempotencyConflict, LedgerError, open_ledger
from ledger.store import open_ledger_readonly
from ledger.verbs.spec import current_spec

Refusal = cont.Refusal
ContinuationError = cont.ContinuationError

# --- exit codes (stages 1 and 2's, reused rather than restated) -------------- #
EXIT_RECORDED = cont.EXIT_ACTED
EXIT_PLANNED = 9

# --- policy constants -------------------------------------------------------- #
#: § 3.5 / `continuation.py:51`, mapped to destinations. This module invents no
#: verb: every entry is a member of stage 1's `ALLOWED_VERBS`, imported rather
#: than restated, and a destination whose verb the REGISTRATION does not hold is
#: refused before the write is attempted.
ALLOWED_VERBS = cont.ALLOWED_VERBS
TICKET_VERB = "ticket-write"
LEDGER_VERB = "stamp-receipt"
SOT_VERBS = {"QUESTIONS": "sot-question", "DECISIONS": "sot-decision"}

#: The field's existing verb still scopes the reference, not a markdown edit.
SOT_FIELDS = tuple(sorted(SOT_VERBS))


#: A Notion page id: a canonical uuid, dashed or bare. An ALLOWLIST on a value
#: that is spliced into a REST path, so it can never be read as a traversal, a
#: query string or a flag.
PAGE_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}"
                        r"-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}$")
#: The shared contract grammar, checked with fullmatch at admission.
ROW_KEY_RE = re.compile(ROW_ID_PATTERN)
#: sha256 hex, the grain stage 1's `answerHash` already uses.
HASH_RE = re.compile(r"^[0-9a-f]{64}$")

#: Bounds on the elicited spec. A declared prompt is written by a session rather
#: than a phone, and it is still bounded — "written by us" is a reason to check
#: less carefully exactly nowhere in this subsystem. The body ceiling is the
#: skill's own `NOTION_MAX_BODY_CHARS` default.
MAX_SPEC_TITLE_CHARS = 200
MAX_SPEC_BODY_CHARS = 20000
#: How many pages of a comment thread a recovery read will walk before giving
#: up. The same ceiling the skill puts on its own paginated fetches, restated
#: rather than imported so a read-only path never has to load the skill.
MAX_THREAD_PAGES = 50
#: How much of the record hash rides in filenames and the link key. The full
#: hash remains in the local stamp and herald receipt.
HASH_PREFIX = 16


# --- value objects ----------------------------------------------------------- #
@dataclasses.dataclass(frozen=True)
class Completion:
    """One completed elicitation, as read back off disk and validated.

    Everything the four writes aim at is here, and every field was validated
    before this object existed. `record_hash` is the idempotency key: content
    addressed, so the same completed elicitation is the same record however many
    times it is read, and a different spec is a different record.
    """

    ask_id: str
    option_key: str
    answer_hash: str
    ticket_page_id: str
    sot_path: str
    sot_field: str
    spec_title: str
    spec_body: str
    completed_at: str

    def record_hash(self, row_key):
        canonical = json.dumps({
            "askId": self.ask_id,
            "rowKey": row_key,
            "optionKey": self.option_key,
            "answerHash": self.answer_hash,
            "ticketPageId": self.ticket_page_id,
            "sotPath": self.sot_path,
            "sotField": self.sot_field,
            "spec": {"title": self.spec_title, "body": self.spec_body},
        }, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --- (1) the completed-elicitation record ------------------------------------ #
def completions_dir(root):
    return os.path.join(root, "completions")


def _completion_body(fields):
    return {"version": 1, "completion": dict(fields)}


def _parse_completion(ask_id, body):
    """The one place a completion record is turned into a Completion. Shared by
    the reader (the enforcement point — a planted file went through no writer)
    and by the CLI's front door, so the writer can never mint a record the
    reader would refuse."""

    def malformed(why):
        return Refusal("completion_malformed", "completion for %s: %s" % (ask_id, why), ask_id)

    if body.get("version") != 1:
        return malformed("unknown version %r" % body.get("version"))
    record = body.get("completion")
    if not isinstance(record, dict):
        return malformed("no completion body")
    known = {"askId", "optionKey", "answerHash", "ticketPageId", "sotPath", "sotField",
             "spec", "completedAt"}
    unknown = set(record) - known
    if unknown:
        return malformed("unknown keys %r" % sorted(unknown))
    for name in sorted(known):
        if name == "spec":
            continue
        if not isinstance(record.get(name), str) or not record[name].strip():
            return malformed("field %r must be a non-empty string" % name)
    if record["askId"] != ask_id:
        return Refusal("completion_ask_mismatch",
                       "the completion record names ask %r" % record["askId"], ask_id)
    if not cont.ASK_ID_RE.match(record["askId"]):
        return malformed("askId is not a herald record id")
    if not HASH_RE.match(record["answerHash"]):
        return malformed("answerHash %r is not a sha256 digest" % record["answerHash"])
    if not PAGE_ID_RE.match(record["ticketPageId"]):
        return Refusal("ticket_page_id_malformed",
                       "%r is not a canonical Notion page id; refusing to splice it into "
                       "a request path" % record["ticketPageId"], ask_id)
    if record["sotField"] not in SOT_FIELDS:
        return Refusal("sot_field_not_allowed",
                       "field %r is outside the continuation seat's write scope; it holds "
                       "%r and nothing else" % (record["sotField"], list(SOT_FIELDS)), ask_id)
    if not os.path.isabs(record["sotPath"]):
        return malformed("sotPath must be absolute")
    if cont.parse_iso(record["completedAt"]) is None:
        return malformed("completedAt %r is not a timezone-aware ISO-8601 stamp"
                         % record["completedAt"])
    spec = record.get("spec")
    if not isinstance(spec, dict):
        return malformed("spec must be an object")
    if set(spec) - {"title", "body"}:
        return malformed("spec has unknown keys %r" % sorted(set(spec) - {"title", "body"}))
    for name, ceiling in (("title", MAX_SPEC_TITLE_CHARS), ("body", MAX_SPEC_BODY_CHARS)):
        value = spec.get(name)
        if not isinstance(value, str) or not value.strip():
            return malformed("spec.%s must be a non-empty string" % name)
        if len(value) > ceiling:
            return malformed("spec.%s is %d chars; the ceiling is %d" % (
                name, len(value), ceiling))
    return Completion(
        ask_id=ask_id, option_key=record["optionKey"], answer_hash=record["answerHash"],
        ticket_page_id=record["ticketPageId"], sot_path=record["sotPath"],
        sot_field=record["sotField"], spec_title=spec["title"], spec_body=spec["body"],
        completed_at=record["completedAt"])


def load_completion(root, ask_id):
    """Read one completed elicitation back. Returns a Completion or a Refusal.

    Same trust posture as stage 1's `load_registration` and stage 2's
    `load_interview`, and for the same reason: the directory fd is held open and
    the child is resolved against it, so a parent swapped for a symlink between
    the check and the read cannot redirect it.
    """
    if not cont.ASK_ID_RE.match(ask_id or ""):
        return Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, "")
    directory = completions_dir(root)
    if not os.path.isdir(directory):
        return Refusal("completion_unbound", "no completion store at %s" % directory, ask_id)
    dir_fd, refusal = cont._open_dir_nofollow(
        directory, "completions_dir_mode", ask_id, "completions")
    if refusal is not None:
        return refusal
    try:
        leaf = ask_id + ".json"
        body, refusal = cont._read_json_nofollow(
            os.path.join(directory, leaf), "completion_symlink", "completion_unbound",
            "completion_malformed", ask_id, "completion", dir_fd=dir_fd, leaf=leaf)
    finally:
        os.close(dir_fd)
    if refusal is not None:
        return refusal
    return _parse_completion(ask_id, body)


def validate_completion_fields(ask_id, record):
    """The front door: refuse a record BEFORE writing it, by running the
    reader's own parser over exactly the body the writer would emit. Returns a
    Refusal or None."""
    if not cont.ASK_ID_RE.match(ask_id or ""):
        return Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, "")
    parsed = _parse_completion(ask_id, _completion_body(record))
    return parsed if isinstance(parsed, Refusal) else None


def write_completion(root, ask_id, record):
    """Write the completed elicitation for one ask. Write-once: a second call
    raises, so the record the four writes aim at cannot be retargeted after the
    fact."""
    refusal = validate_completion_fields(ask_id, record)
    if refusal is not None:
        raise ContinuationError("%s: %s" % (refusal.code, refusal.message))
    directory = cont._ensure_dir(completions_dir(root))
    path = os.path.join(directory, ask_id + ".json")
    cont._atomic_write(path, json.dumps(_completion_body(record), indent=2) + "\n")
    return path


# --- (4) the ledger item ----------------------------------------------------- #
def _probe_row(db, row_key):
    """Prove the registered item and its current contract before a ticket call."""
    if not ROW_KEY_RE.fullmatch(row_key):
        return Refusal("row_key_invalid", "%r is not a contract row id" % row_key, "")
    if not db:
        return Refusal("ledger_not_configured", "LEDGER_DB must name an existing ledger", "")
    try:
        with open_ledger_readonly(db) as lg:
            if lg.item(row_key) is None:
                return Refusal("row_not_in_ledger", "no ledger item %s" % row_key, "")
            spec = current_spec(lg, row_key)
            if spec is None:
                return Refusal("row_spec_missing", "item %s has no current spec" % row_key, "")
            lines = spec.payload["body_md"].splitlines()
            markers = [i for i, line in enumerate(lines)
                       if line.rstrip() == CONTRACT_MARKER]
            if len(markers) != 1:
                return Refusal("row_contract_malformed",
                               "item %s needs exactly one %s block" %
                               (row_key, CONTRACT_MARKER), "")
            marker = markers[0]
            if contract_heading_id(lines, marker) != row_key:
                return Refusal("row_contract_malformed",
                               "item %s contract is not bound to its row" % row_key, "")
            try:
                parse_contract_fields(lines, marker)
            except ContractShapeError as exc:
                return Refusal("row_contract_malformed",
                               "item %s requires %s: %s" %
                               (row_key, ", ".join(CONTRACT_FIELDS), exc), "")
    except (LedgerError, sqlite3.Error, OSError, ValueError) as exc:
        return Refusal("ledger_unreadable", "cannot read ledger %s: %s" % (db, exc), "")
    return None


# --- (3) the ticket client --------------------------------------------------- #
class ScopeViolation(ContinuationError):
    """A write aimed outside the declared scope. It RAISES rather than returning
    a Refusal, because the scope wrapper sits where a caller expects a client:
    a return value could be ignored by a mis-wired call site, an exception
    cannot be. The orchestration catches it and turns it back into the durable
    Refusal + alert every other refusal in this subsystem produces."""

    def __init__(self, refusal):
        self.refusal = refusal
        super().__init__(refusal.message)


def _notion_tasks():
    """The `ai-coding-tasks` skill's client module, loaded lazily BY PATH.

    Lazily on purpose: importing it reads the skill's `config.json`, and a
    module that pulled a sibling skill in at import time would make this file
    unloadable wherever that skill is not installed — including in a suite that
    injects a fake and never wants the real one. Nothing here calls the network;
    `notion_tasks.token()` is only reached from inside a real request.
    """
    existing = sys.modules.get("notion_tasks")
    if existing is not None:
        return existing
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, os.pardir, "integrations", "notion", "notion_tasks.py")
    if not os.path.isfile(path):
        raise ContinuationError(
            "the ai-coding-tasks skill is not installed at %s; this stage reuses its "
            "Notion client rather than building a second one" % os.path.abspath(path))
    spec = importlib.util.spec_from_file_location("notion_tasks", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["notion_tasks"] = module
    spec.loader.exec_module(module)
    return module


def default_ticket_client():
    """The production adapter at the ticket seam: the skill's own `api`, with
    its own auth, its own `Notion-Version`, and its own 429/5xx backoff. This
    module adds none of those and must never grow its own."""
    return _notion_tasks().api


def scoped_ticket_client(client, page_id):
    """Wrap a ticket client so the ONLY requests that can leave this module are
    an additive comment on the page the completion record declared, and a read
    of that same page's comment thread.

    § 3.5 gives the continuation seat "ticket writes"; it does not give it the
    ticket's state. A comment is additive and reversible by a human in one
    click. `PATCH /pages/<id>` (status, labels, relations), `DELETE`, and any
    database call are outside that, and they are unreachable from here rather
    than merely unused — the difference between a boundary and a habit.

    The READ is here for one reason: it is how an interrupted ticket write is
    resolved without either risking a duplicate comment or demanding a human
    (see `_thread_carries`). Its path is matched against a pattern built from
    the declared page id, so it cannot be pointed at another page either.
    """
    query = re.compile(r"^/comments\?block_id=%s&page_size=100"
                       r"(?:&start_cursor=[A-Za-z0-9._~=-]{1,256})?$" % re.escape(page_id))

    def scoped(method, path, body=None):
        if method == "GET":
            if body is not None or not query.match(path):
                raise ScopeViolation(Refusal(
                    "ticket_read_out_of_scope",
                    "GET %s is outside the continuation seat's ticket scope; the seat may "
                    "only read the declared page's own comment thread" % path))
            return client(method, path)
        if method != "POST" or path != "/comments":
            raise ScopeViolation(Refusal(
                "ticket_write_out_of_scope",
                "%s %s is outside the continuation seat's ticket-write scope; the seat may "
                "only POST /comments" % (method, path)))
        parent = (body or {}).get("parent")
        if not isinstance(parent, dict) or set(parent) != {"page_id"}:
            raise ScopeViolation(Refusal(
                "ticket_page_out_of_scope",
                "a comment must be parented to a page_id and nothing else; got %r"
                % (parent,)))
        if parent["page_id"] != page_id:
            raise ScopeViolation(Refusal(
                "ticket_page_out_of_scope",
                "the completion record declared page %s; refusing to comment on %s"
                % (page_id, parent["page_id"])))
        return client(method, path, body)

    return scoped


def render_spec_comment(completion, reference):
    """The comment text: the elicited spec, plus the reference that makes the
    ticket, the SoT line, the ledger stamp and the receipt all name the same
    record. Declared content only — nothing here is read back as an operand."""
    return "\n".join([
        "**%s**" % completion.spec_title,
        "",
        completion.spec_body,
        "",
        "— feedback broker, stage 3 · %s" % reference,
    ])


def write_ticket(client, completion, reference):
    """Post the elicited spec to the ticket. Returns a dict or a Refusal.

    `client` is already scope-wrapped by the caller; a ScopeViolation from it is
    a bug in this module, not a bad record, and it is surfaced as a Refusal
    rather than a traceback so the wrapper's exit-code contract still holds.
    """
    notion = _notion_tasks()
    text = render_spec_comment(completion, reference)
    body = {"parent": {"page_id": completion.ticket_page_id},
            "rich_text": [{"type": "text", "text": {"content": c}}
                          for c in notion.chunk(text)]}
    try:
        reply = client("POST", "/comments", body)
    except ScopeViolation as exc:
        return exc.refusal
    except Exception as exc:  # a client that raises is a write that did not land
        return Refusal("ticket_write_failed",
                       "the ticket write for ask %s failed: %s" % (completion.ask_id, exc),
                       completion.ask_id)
    comment_id = (reply or {}).get("id")
    return {"pageId": completion.ticket_page_id,
            "commentId": comment_id if isinstance(comment_id, str) else "",
            "url": notion.page_url_from_id(completion.ticket_page_id)}


# --- (5) the create-once sink ------------------------------------------------- #
@dataclasses.dataclass(frozen=True)
class CreateOutcome:
    """`created` | `exists` (same body — an idempotent no-op) | `conflict` (a
    different body, or something already in the way). `body` is what is on disk
    now, so the caller can decide which of the last two it is looking at."""

    kind: str
    path: str
    body: dict = None


def create_once(path, body):
    """Write one JSON record with `wx` semantics: create, or refuse.

    O_CREAT|O_EXCL at 0600 inside a 0700 directory, fsynced, with the directory
    fsynced after. It deliberately does NOT reuse stage 1's `_atomic_write`,
    which stages a temp file inside the target directory: one of this function's
    two call sites writes into `~/.herald/receipts/`, another process's store,
    and leaving `.tmp` droppings in someone else's directory on every failed
    write is a side effect a create-once sink should not have. O_EXCL is also
    the more literal reading of the answer-record convention this row inherits.

    A symlink at `path` fails EEXIST whether or not its target exists, so a
    planted link cannot redirect the write.
    """
    directory = os.path.dirname(path)
    cont._ensure_dir(directory)
    raw = json.dumps(body, indent=2) + "\n"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        if exc.errno != errno.EEXIST:
            raise ContinuationError("cannot create %s: %s" % (path, exc))
        existing = _read_existing(path)
        if existing is not None and existing == body:
            return CreateOutcome("exists", path, existing)
        return CreateOutcome("conflict", path, existing)
    with os.fdopen(fd, "w") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass  # a durability downgrade across a power cut, not a lost write
    return CreateOutcome("created", path, body)


def _read_existing(path):
    """Read back a record that is already there, through the same O_NOFOLLOW /
    ownership / mode discipline as every other read in this subsystem. `None`
    means it could not be read as our own JSON — which is a conflict, never an
    invitation to overwrite."""
    body, refusal = cont._read_json_nofollow(
        path, "receipt_symlink", "receipt_missing", "receipt_malformed", "", "record")
    return None if refusal is not None else body


# --- (2) the write scope ------------------------------------------------------ #


def ledger_path(root, ask_id, record_hash):
    return os.path.join(root, "ledger", "%s.%s.json" % (ask_id, record_hash[:HASH_PREFIX]))


def journal_dir(root, ask_id, record_hash):
    return os.path.join(root, "records", "%s.%s" % (ask_id, record_hash[:HASH_PREFIX]))


def build_reference(ask_id, record_hash, ticket_page_id):
    """The one string that makes all four destinations name the same record.

    § 10 Q2's default grain — the ask id and the record hash — plus the ticket
    it points at, so a person reading the SoT line can reach the spec without
    opening a second file. It rides ONE physical line on an existing field: no
    new key, no new line, no new block.
    """
    return "broker-record: ask %s · record %s · ticket %s" % (
        ask_id, record_hash[:HASH_PREFIX], ticket_page_id)


@dataclasses.dataclass(frozen=True)
class WriteScope:
    """The one place a destination is judged in or out of `continuation.py:51`'s
    write scope. An INTERNAL seam: nothing varies across it, and it exists so
    the refusal path has a single location rather than four.

    The whole scope is judged BEFORE any destination is written. A seat that
    could post the comment but not write the SoT must not discover that after
    the comment is posted — a partial record is the one outcome with no owner.
    """

    ask_id: str
    row_key: str
    cwd: str
    allowed_verbs: frozenset

    def verbs_for(self, sot_field):
        return sorted({TICKET_VERB, LEDGER_VERB, SOT_VERBS[sot_field]})

    def check_verbs(self, sot_field):
        for verb in self.verbs_for(sot_field):
            if verb not in self.allowed_verbs:
                return Refusal("verb_not_allowed",
                               "the continuation seat for ask %s does not hold the `%s` verb "
                               "(it holds %r); this record needs %r" % (
                                   self.ask_id, verb, sorted(self.allowed_verbs),
                                   self.verbs_for(sot_field)), self.ask_id)
        return None



# --- (6) the orchestration ---------------------------------------------------- #
@dataclasses.dataclass(frozen=True)
class RecordPlan:
    """Everything the four writes need, resolved and scope-checked, before any
    of them runs. Building one reads; it never writes."""

    ask_id: str
    row_key: str
    repo: str
    session_id: str
    model: str
    completion: Completion
    scope: WriteScope
    record_hash: str
    reference: str
    root: str
    receipt_path: str
    ledger_db: str

    @property
    def link_key(self):
        return "records:%s:%s" % (self.ask_id, self.record_hash[:HASH_PREFIX])

    @property
    def ledger_path(self):
        return ledger_path(self.root, self.ask_id, self.record_hash)


    @property
    def journal_dir(self):
        return journal_dir(self.root, self.ask_id, self.record_hash)


def build_plan(root, ask_id, now):
    """Registration -> completion -> scope, for exactly one ask. Returns a
    RecordPlan or a Refusal. READ ONLY: nothing on disk changes here.

    The TTL is deliberately NOT a gate at this stage. Stage 1 applies it twice
    before a continuation may start, and by the time a completion record exists
    the work it describes has already been done; refusing to RECORD it because
    the clock moved would lose the one artefact the whole loop exists to
    produce. Expiry gates whether a session may run, not whether its output may
    be written down.
    """
    if not cont.ASK_ID_RE.match(ask_id or ""):
        return Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, "")
    registration = cont.load_registration(root, ask_id, now)
    if isinstance(registration, Refusal):
        return registration
    completion = load_completion(root, ask_id)
    if isinstance(completion, Refusal):
        return completion

    scope = WriteScope(ask_id=ask_id, row_key=registration.row_key,
                       cwd=registration.cwd,
                       allowed_verbs=frozenset(registration.allowed_verbs))
    refusal = scope.check_verbs(completion.sot_field)
    if refusal is not None:
        return refusal

    record_hash = completion.record_hash(registration.row_key)
    reference = build_reference(ask_id, record_hash, completion.ticket_page_id)
    db = os.environ.get("LEDGER_DB")
    probe = _probe_row(db, registration.row_key)
    if isinstance(probe, Refusal):
        return dataclasses.replace(probe, ask_id=ask_id)
    db = os.path.abspath(os.path.expanduser(db))
    target = cont.codec_call(root, ask_id, "receipt_target", {}, {}, "id")
    if isinstance(target, Refusal):
        return target
    return RecordPlan(ask_id=ask_id, row_key=registration.row_key, repo=registration.repo,
                      session_id=registration.session_id, model=registration.model,
                      completion=completion, scope=scope, record_hash=record_hash,
                      reference=reference, root=root, receipt_path=target, ledger_db=db)


# --- destination 1: the ticket ------------------------------------------------ #
def _thread_carries(client, page_id, reference):
    """Does the ticket's own comment thread already carry this record?

    The one destination whose state cannot be read back from local files, so
    when the journal says a write may have been interrupted this asks Notion
    instead of guessing. It is a READ through the same scoped client — the seat
    may look at a ticket it may write to — and it is what turns "a human must
    check" into "the next run checks". Returns True/False, or a Refusal if the
    thread cannot be read (in which case a duplicate is still not risked).
    """
    cursor = None
    pages = 0
    while True:
        path = "/comments?block_id=%s&page_size=100" % page_id
        if cursor:
            path += "&start_cursor=%s" % cursor
        try:
            reply = client("GET", path)
        except ScopeViolation as exc:
            return exc.refusal
        except Exception as exc:
            return Refusal("ticket_write_indeterminate",
                           "a previous run may have posted the spec to %s and the thread "
                           "cannot be read to find out (%s); refusing to risk a second "
                           "comment" % (page_id, exc), "", severity="yellow")
        for comment in (reply or {}).get("results", []):
            for part in comment.get("rich_text", []):
                text = part.get("plain_text") or (part.get("text") or {}).get("content") or ""
                if reference in text:
                    return True
        pages += 1
        if not (reply or {}).get("has_more") or pages >= MAX_THREAD_PAGES:
            return False
        cursor = reply.get("next_cursor")


def ensure_ticket(plan, client):
    """The spec on the ticket, exactly once. Returns a dict or a Refusal.

    Notion is journaled because it is the only destination that cannot be
    re-read from local state for free: a `done` marker means the comment landed,
    a `begin` with no `done` means a run died between the request and the
    record. The other three destinations are checked against THEMSELVES, which
    is stronger than any journal — a journal can disagree with reality.
    """
    directory = plan.journal_dir
    begun = os.path.join(directory, "ticket.begin.json")
    done = os.path.join(directory, "ticket.done.json")
    existing = _read_existing(done)
    if existing is not None:
        written = existing.get("ticket")
        if not isinstance(written, dict) or set(written) != {"pageId", "commentId", "url"}:
            return Refusal("ticket_write_indeterminate",
                           "the ticket journal at %s is not a record this module wrote; "
                           "refusing to guess whether the spec was posted" % done,
                           plan.ask_id, severity="yellow")
        return dict(written, already=True)

    if os.path.lexists(begun):
        carried = _thread_carries(client, plan.completion.ticket_page_id, plan.reference)
        if isinstance(carried, Refusal):
            return dataclasses.replace(carried, ask_id=plan.ask_id)
        if carried:
            # It landed; the interrupted run simply never got to say so. The
            # comment id is unrecoverable from the thread read, and an empty one
            # is the documented value for "posted, id unknown".
            written = {"pageId": plan.completion.ticket_page_id, "commentId": "",
                       "url": _notion_tasks().page_url_from_id(
                           plan.completion.ticket_page_id)}
            create_once(done, {"version": 1, "ticket": written,
                               "recordHash": plan.record_hash})
            return dict(written, already=True)
    else:
        outcome = create_once(begun, {"version": 1, "recordHash": plan.record_hash})
        if outcome.kind == "conflict":
            return Refusal("ticket_write_indeterminate",
                           "the ticket journal for ask %s is in a state this module did not "
                           "write" % plan.ask_id, plan.ask_id, severity="yellow")

    written = write_ticket(client, plan.completion, plan.reference)
    if isinstance(written, Refusal):
        return written
    create_once(done, {"version": 1, "ticket": written, "recordHash": plan.record_hash})
    return dict(written, already=False)


# --- destination 2: the ledger link ----------------------------------------- #
def ensure_link(plan, ticket):
    """Append one link, or settle an existing key by kind, item and payload."""
    payload = {"rel": "url", "target": ticket["url"],
               "source": plan.reference + " · field " + plan.completion.sot_field}
    try:
        with open_ledger(plan.ledger_db, create=False) as lg:
            event = lg.event_by_key(plan.link_key)
            already = event is not None
            if event is not None:
                if (event.kind != "item.linked" or event.item_id != plan.row_key
                        or event.payload != payload):
                    return Refusal("ledger_link_conflict",
                                   "link key %s holds different content" % plan.link_key,
                                   plan.ask_id)
            else:
                event = lg.append(kind="item.linked", item_id=plan.row_key,
                                  payload=payload, idempotency_key=plan.link_key,
                                  actor="records", harness="feedback-broker")
            path = str(lg.path or os.path.abspath(os.path.expanduser(plan.ledger_db)))
    except IdempotencyConflict as exc:
        return Refusal("ledger_link_conflict", str(exc), plan.ask_id)
    except (LedgerError, sqlite3.Error, OSError, ValueError) as exc:
        return Refusal("ledger_write_failed", str(exc), plan.ask_id)
    return {"path": path, "rowKey": plan.row_key,
            "field": plan.completion.sot_field, "reference": plan.reference,
            "event": event.id, "already": already}


# --- destinations 3 and 4: the ledger stamp and the herald receipt ------------ #
def _ledger_body(plan, ticket, sot, now):
    return {"version": 1, "ledger": {
        "askId": plan.ask_id,
        "rowKey": plan.row_key,
        "repo": plan.repo,
        "sessionId": plan.session_id,
        "model": plan.model,
        "optionKey": plan.completion.option_key,
        "answerHash": plan.completion.answer_hash,
        "recordHash": plan.record_hash,
        "verbs": plan.scope.verbs_for(plan.completion.sot_field),
        "reference": plan.reference,
        "ticket": {k: ticket[k] for k in ("pageId", "commentId", "url")},
        "sot": {k: sot[k] for k in ("path", "rowKey", "field", "reference", "event")},
        "stampedAt": cont.now_iso(now),
    }}




def _ensure_record_file(path, body, key, record_hash, code, ask_id):
    """Create-once, keyed on the record hash rather than on byte equality: both
    the ledger stamp and the receipt carry a timestamp, so a second run of the
    same record produces a different body for the same record. Same record ->
    an idempotent no-op. Different record -> a refusal, never an overwrite."""
    outcome = create_once(path, body)
    if outcome.kind == "created":
        return {"path": path, "already": False}
    existing = (outcome.body or {}).get(key) or {}
    if existing.get("recordHash") == record_hash:
        return {"path": path, "already": True}
    return Refusal(code,
                   "%s already exists for record %r; this run carries %r. Create-once "
                   "means create-once: refusing to overwrite it" % (
                       path, existing.get("recordHash"), record_hash), ask_id)


def ensure_ledger(plan, ticket, sot, now):
    return _ensure_record_file(plan.ledger_path, _ledger_body(plan, ticket, sot, now),
                               "ledger", plan.record_hash, "ledger_conflict", plan.ask_id)


def ensure_receipt(plan, ticket, sot, now):
    value = {
        "ask_id": plan.ask_id, "row_key": plan.row_key, "repo": plan.repo,
        "option_key": plan.completion.option_key, "answer_hash": plan.completion.answer_hash,
        "record_hash": plan.record_hash,
        "ticket": {k: ticket[k] for k in ("pageId", "commentId", "url")},
        "sot": {k: sot[k] for k in ("path", "rowKey", "field", "reference")},
        "ledger_path": plan.ledger_path, "acted_at": cont.now_iso(now),
    }
    schema = {
        "ask_id": "id", "row_key": "text", "repo": "text", "option_key": "id",
        "answer_hash": "id", "record_hash": "id",
        "ticket": {"pageId": "text", "commentId": "text", "url": "text"},
        "sot": {"path": "text", "rowKey": "text", "field": "text", "reference": "text"},
        "ledger_path": "id", "acted_at": "timestamp",
    }
    return cont.codec_call(plan.root, plan.ask_id, "receipt_write", value, schema,
                           {"path": "id", "already": bool})


# --- the module's one deep entry point ---------------------------------------- #
def write_records(*, root, ask_id, consumer="session", ticket_client=None,
                  now=None):
    """The completed elicitation -> ticket, link, local stamp, receipt.

    ORDER IS PART OF THE CONTRACT. Admission probes before any ticket call.
    The ticket lands first, then the link, then the local stamp, and the herald
    receipt last: it must never claim a link that has not landed.

    Every write is keyed on (ask id, record hash), so running twice on the same
    completed elicitation is a no-op the second time. A refusal stops the run
    where it stands: the destinations already written are idempotent, so the fix
    is to repair the cause and run again, not to unwind anything.
    """
    now = time.time() if now is None else float(now)
    if consumer not in cont.CONSUMERS:
        raise ContinuationError("consumer must be one of %r" % (cont.CONSUMERS,))

    def refuse(refusal):
        cont.record_alert(root, refusal, consumer)
        return cont.Outcome(cont.EXIT_REFUSED, "refused", refusal.message, refusal)

    plan = build_plan(root, ask_id, now)
    if isinstance(plan, Refusal):
        return refuse(plan)

    client = scoped_ticket_client(
        default_ticket_client() if ticket_client is None else ticket_client,
        plan.completion.ticket_page_id)

    ticket = ensure_ticket(plan, client)
    if isinstance(ticket, Refusal):
        return refuse(ticket)
    sot = ensure_link(plan, ticket)
    if isinstance(sot, Refusal):
        return refuse(sot)
    ledger = ensure_ledger(plan, ticket, sot, now)
    if isinstance(ledger, Refusal):
        return refuse(ledger)
    receipt = ensure_receipt(plan, ticket, sot, now)
    if isinstance(receipt, Refusal):
        return refuse(receipt)

    already = all(part["already"] for part in (ticket, sot, ledger, receipt))
    return cont.Outcome(
        EXIT_RECORDED, "already_recorded" if already else "recorded",
        "%s ticket=%s sot=%s ledger=%s receipt=%s" % (
            plan.reference, ticket["url"], sot["event"], ledger["path"],
            receipt["path"]))


def plan_records(*, root, ask_id, now=None):
    """What `write_records` WOULD write, computed without writing any of it. The
    CLI's default, and the reason a stray invocation of this file is not a
    record-writing event. Returns a dict, or a Refusal."""
    now = time.time() if now is None else float(now)
    plan = build_plan(root, ask_id, now)
    if isinstance(plan, Refusal):
        return plan
    try:
        with open_ledger_readonly(plan.ledger_db) as lg:
            event = lg.event_by_key(plan.link_key)
            payload = {
                "rel": "url",
                "target": _notion_tasks().page_url_from_id(plan.completion.ticket_page_id),
                "source": plan.reference + " · field " + plan.completion.sot_field,
            }
            sot_done = (event is not None and event.kind == "item.linked"
                        and event.item_id == plan.row_key and event.payload == payload)
            db_path = str(lg.path or plan.ledger_db)
    except (LedgerError, sqlite3.Error, OSError, ValueError) as exc:
        return Refusal("ledger_unreadable", str(exc), plan.ask_id)
    ticket_done = os.path.lexists(os.path.join(plan.journal_dir, "ticket.done.json"))
    return {
        "askId": plan.ask_id,
        "rowKey": plan.row_key,
        "recordHash": plan.record_hash,
        "reference": plan.reference,
        "verbs": plan.scope.verbs_for(plan.completion.sot_field),
        "armed": False,
        "wouldWrite": [
            {"destination": "ticket", "target": plan.completion.ticket_page_id,
             "status": "done" if ticket_done else "pending"},
            {"destination": "sot",
             "target": "%s :: %s :: url %s" % (
                 db_path, plan.row_key,
                 _notion_tasks().page_url_from_id(plan.completion.ticket_page_id)),
             "status": "done" if sot_done else "pending"},
            {"destination": "ledger", "target": plan.ledger_path,
             "status": "done" if os.path.lexists(plan.ledger_path) else "pending"},
            {"destination": "receipt", "target": plan.receipt_path,
             "status": "done" if os.path.lexists(plan.receipt_path) else "pending"},
        ],
    }


# --- CLI ---------------------------------------------------------------------- #
def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        prog="records.py",
        description="Stage-3 record writes (nothing armed; plan-only by default).")
    sub = parser.add_subparsers(dest="command", required=True)

    complete = sub.add_parser("complete", help="write the completed-elicitation record")
    complete.add_argument("--ask-id", required=True)
    complete.add_argument("--from-file", required=True,
                          help="JSON: the `completion` body (see the module docstring)")

    show = sub.add_parser("plan", help="print what would be written, writing nothing")
    show.add_argument("--ask-id", required=True)

    run = sub.add_parser("record", help="write the record (plan-only unless --exec)")
    run.add_argument("--ask-id", required=True)
    run.add_argument("--consumer", choices=cont.CONSUMERS, default="session")
    run.add_argument("--exec", dest="do_exec", action="store_true",
                     help="actually write the record. Off by default: this file "
                          "arms nothing, and a write is opt-in per invocation.")

    args = parser.parse_args(argv)
    root = cont._default_root()

    try:
        if args.command == "complete":
            with open(args.from_file) as handle:
                record = json.load(handle)
            if not isinstance(record, dict):
                sys.stderr.write("records: --from-file must hold a JSON object\n")
                return cont.EXIT_USAGE
            record.setdefault("askId", args.ask_id)
            refusal = validate_completion_fields(args.ask_id, record)
            if refusal is not None:
                sys.stderr.write("records: %s: %s\n" % (refusal.code, refusal.message))
                return cont.EXIT_USAGE
            print(write_completion(root, args.ask_id, record))
            return 0

        if args.command == "plan" or not args.do_exec:
            planned = plan_records(root=root, ask_id=args.ask_id,
                                   now=time.time())
            if isinstance(planned, Refusal):
                sys.stderr.write("records: %s: %s\n" % (planned.code, planned.message))
                return cont.EXIT_USAGE
            print(json.dumps(planned, indent=2))
            if args.command != "plan":
                sys.stderr.write("records: plan-only; pass --exec to write the record\n")
            return EXIT_PLANNED

        outcome = write_records(root=root, ask_id=args.ask_id,
                                consumer=args.consumer, now=time.time())
    except ContinuationError as exc:
        sys.stderr.write("records: %s\n" % exc)
        return cont.EXIT_USAGE
    except (OSError, ValueError) as exc:
        sys.stderr.write("records: %s\n" % exc)
        return cont.EXIT_USAGE
    sys.stderr.write("records: %s [%s] %s\n" % (args.ask_id, outcome.kind, outcome.detail))
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
