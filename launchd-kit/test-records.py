#!/usr/bin/env python3
"""Fixture suite for records.py — the Stage-3 record writes.

Run with:  python3 launchd-kit/test-records.py
       or:  cd launchd-kit && python3 test-records.py

Stdlib unittest, no pytest, NO NETWORK, no launchctl, no `claude`, and — the one
new rail this stage needs — NO LIVE NOTION. The ticket client is injected in
every test; the production adapter is loaded lazily and is never constructed
here. Every test runs against a temp root, temp herald and temp ledger;
nothing reads or writes the real stores.

The completion and ticket boundaries keep their existing security fixtures.
LedgerMatrix covers R1-R25 (including R8b and R11b): current-spec contract
admission, one durable link, recovery, attribution and the fixed receipt shape.

The stage-1/2 fixtures (herald's ask/pitch/answer files, the temp root, the
identity policy, the registration) are reused rather than forked: they encode a
security-relevant on-disk shape, and a second divergent copy of that shape is
how a suite starts proving something the real store no longer does.
"""

import importlib.util
import shutil
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
import uuid
from unittest import mock
from types import SimpleNamespace

# --- load the modules under test --------------------------------------------- #
_HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_HERE, filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_load("continuation", "continuation.py")
_t1 = _load("test_continuation", "test-continuation.py")
_t2 = _load("test_elicitation", "test-elicitation.py")
sys.path.insert(0, str(Path(_HERE).parent / "skills" / "_lib"))
from ledger import open_ledger
from ledger.store import Ledger
from ledger.verbs.spec import set_spec
rec = _load("records", "records.py")

#: Stage 1's module AS THE MODULE UNDER TEST LOADED IT. Loading this file by
#: path three times over (once here, once inside each predecessor suite) can
#: produce more than one `continuation` module object, and two copies of a
#: frozen dataclass are not isinstance-compatible. Binding to `rec.cont` means
#: every `assertIsInstance(..., cont.Refusal)` below asks about the class
#: records.py actually returns rather than a look-alike.
cont = rec.cont
ContinuationError = rec.ContinuationError

ANDREW_USER_ID = _t1.ANDREW_USER_ID
CHANNEL_ID = _t1.CHANNEL_ID
_iso = _t1._iso
_strip_python_text = _t2._strip_python_text
_non_docstring_literals = _t2._non_docstring_literals

#: A made-up Notion page id, in the shape a config carries.
TICKET_PAGE_ID = "00000000-1111-4222-8333-444444444444"

#: One row of the SoT, in the exact shape `wave-current.md` carries: the row
#: marker, `contract: v3`, then SIX field lines and nothing else. The suite
#: asserts this shape survives every write.
SOT_FIXTURE = """# Wave SoT (fixture)

```
**BU12**
contract: v3
INTENT: MECHANICAL
ORIGIN: AI-inferred(from the registry delta)
GOAL: OBLIGATION — a seat standard that never says which id a seat resolves to
OUTCOME: the standard states the live id per interactive seat
QUESTIONS: Q1 (DEFAULTABLE): where the ids live — default a dated sub-table
DECISIONS: none yet

**BU13**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(sitting election) — R1 elected (a)
GOAL: GROWTH — an answer from his phone becomes a spec on the ticket
OUTCOME: after a Stage-2 continuation completes, the ticket carries the spec
QUESTIONS: Q1 (DEFAULTABLE): ticket write shape — default the existing client
DECISIONS: D1: chose X over Y because Z — reversibility: high

**BU14**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(sitting election) — the same lineage as BU13
GOAL: GROWTH — the tap that started a machine action shows him it finished
OUTCOME: an ask with an answer record AND a continuation receipt renders acted
QUESTIONS: Q1 (DEFAULTABLE): receipt discovery — default the receipts dir
DECISIONS: none yet
```
"""

GOOD = """**BU13**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(test fixture)
GOAL: GROWTH — record the completed elicitation
OUTCOME: the item links to the ticket
QUESTIONS: none yet
DECISIONS: none yet
Who: fixture
"""


class RecordsCase(_t1.ContinuationCase):
    """Stage-1's fixture root, plus a completion, ledger and injected client.

    `self.calls` is the ticket seam's whole observable surface: every entry is
    one (method, path, body) the module handed the client. A test that expects
    no ticket write asserts it is empty.
    """

    ROW_KEY = "BU13"
    USE_NOTION_FIXTURE = True

    def setUp(self):
        super().setUp()
        self.base = os.path.realpath(self.base)
        self.db = os.path.join(self.base, "items.db")
        environment = mock.patch.dict(os.environ, {"LEDGER_DB": self.db})
        environment.start()
        self.addCleanup(environment.stop)
        with open_ledger(self.db) as lg:
            lg.append(kind="item.created", item_id=self.ROW_KEY,
                      payload={"title": "Record fixture", "type": "ticket"},
                      idempotency_key="fixture:item")
            set_spec(lg, self.ROW_KEY, {"title": "Fixture", "body_md": GOOD},
                     harness="fixture")
        self.calls = []
        self.sot_path = os.path.join(self.base, "wave-current.md")
        with open(self.sot_path, "w") as handle:
            handle.write(SOT_FIXTURE)
        self.session_id = str(uuid.uuid4())
        if self.USE_NOTION_FIXTURE:
            # Exercise broker writes through its existing client-module seam.
            # Native chunking, URL formatting and API identity run beside Notion.
            self.enterContext(mock.patch.object(rec, "_notion_tasks", return_value=SimpleNamespace(
                chunk=lambda text: [text],
                page_url_from_id=lambda page: "https://example.test/tickets/" + page)))

    # --- fixtures ----------------------------------------------------------- #
    def register(self, **over):
        fields = {"session_id": self.session_id, "row_key": self.ROW_KEY,
                  "cwd": self.base,
                  "allowed_verbs": ["ticket-write", "sot-decision", "sot-question",
                                    "stamp-receipt"]}
        fields.update(over)
        return super().register(**fields)

    def complete(self, raw=None, mode=0o600, ask_id=None, **over):
        """Write the completion record the way the resumed session would."""
        ask_id = ask_id or self.ask_id
        if raw is None:
            completion = {
                "askId": ask_id,
                "optionKey": "now",
                "answerHash": "a" * 64,
                "ticketPageId": TICKET_PAGE_ID,
                "sotPath": self.sot_path,
                "sotField": "DECISIONS",
                "spec": {"title": "Stage 3 record writes",
                         "body": "The elicited spec, as drafted by the resumed seat."},
                "completedAt": _iso(self.now),
            }
            completion.update(over)
            raw = {"version": 1, "completion": completion}
        directory = os.path.join(self.root, "completions")
        os.makedirs(directory, mode=0o700, exist_ok=True)
        return self._write_0600(os.path.join(directory, ask_id + ".json"), raw, mode=mode)

    # --- the client at the ticket seam -------------------------------------- #
    def recording_client(self, replies=None):
        replies = list(replies or [])

        def client(method, path, body=None):
            self.calls.append({"method": method, "path": path, "body": body})
            if replies:
                return replies.pop(0)
            return {"id": "comment-%d" % len(self.calls), "object": "comment"}

        return client

    def failing_client(self, exc=None):
        def client(method, path, body=None):
            self.calls.append({"method": method, "path": path, "body": body})
            raise (exc or RuntimeError("HTTP 403: not shared with the integration"))

        return client

    # --- the calls under test ------------------------------------------------ #
    def write(self, **kw):
        kw.setdefault("root", self.root)
        kw.setdefault("ask_id", self.ask_id)
        kw.setdefault("now", self.now)
        kw.setdefault("ticket_client", self.recording_client())
        return rec.write_records(**kw)

    def plan(self, **kw):
        kw.setdefault("root", self.root)
        kw.setdefault("ask_id", self.ask_id)
        kw.setdefault("now", self.now)
        return rec.plan_records(**kw)

    def set_body(self, body):
        with open_ledger(self.db, create=False) as lg:
            set_spec(lg, self.ROW_KEY, {"title": "Fixture", "body_md": body},
                     harness="fixture")

    def links(self):
        with open_ledger(self.db, create=False) as lg:
            return lg.events(item_id=self.ROW_KEY, kind="item.linked")

    def prepared(self):
        self.register()
        self.complete()
        return rec.build_plan(self.root, self.ask_id, self.now)

    def assert_no_final_records(self):
        self.assertFalse(os.path.exists(os.path.join(self.root, "ledger")))
        self.assertFalse(os.path.exists(os.path.join(self.herald, "receipts")))

    def assert_row_refused(self, code):
        outcome = self.write()
        self.assertEqual(outcome.exit_code, 3, outcome.detail)
        self.assertEqual(outcome.refusal.code, code)
        self.assertEqual(self.calls, [], "probe must precede every ticket call")
        self.assertIn(code, [a["code"] for a in self.alerts()])
        self.assert_no_final_records()
        return outcome

    def sot_text(self):
        with open(self.sot_path) as handle:
            return handle.read()

    def alerts(self):
        directory = os.path.join(self.root, "alerts")
        if not os.path.isdir(directory):
            return []
        out = []
        for name in sorted(os.listdir(directory)):
            with open(os.path.join(directory, name)) as handle:
                out.append(json.load(handle))
        return out

    def receipt_body(self, ask_id=None):
        with open(os.path.join(self.herald, "receipts",
                               (ask_id or self.ask_id) + ".json")) as handle:
            return json.load(handle)


# --- (1) the completed-elicitation record ------------------------------------- #
class SeamCompletion(RecordsCase):
    """The record is the boundary, not the writer. Everything the four writes
    aim at is read back off disk and validated before any of them run."""

    def test_a_well_formed_record_loads_typed(self):
        self.register()
        self.complete()
        loaded = rec.load_completion(self.root, self.ask_id)
        self.assertIsInstance(loaded, rec.Completion)
        self.assertEqual(loaded.ask_id, self.ask_id)
        self.assertEqual(loaded.option_key, "now")
        self.assertEqual(loaded.ticket_page_id, TICKET_PAGE_ID)
        self.assertEqual(loaded.sot_field, "DECISIONS")
        self.assertEqual(loaded.spec_title, "Stage 3 record writes")

    def test_an_absent_record_is_a_refusal_not_a_guess(self):
        self.register()
        loaded = rec.load_completion(self.root, self.ask_id)
        self.assertIsInstance(loaded, cont.Refusal)
        self.assertEqual(loaded.code, "completion_unbound")

    def test_a_record_naming_another_ask_is_refused(self):
        self.register()
        self.complete(askId=str(uuid.uuid4()))
        loaded = rec.load_completion(self.root, self.ask_id)
        self.assertIsInstance(loaded, cont.Refusal)
        self.assertEqual(loaded.code, "completion_ask_mismatch")

    def test_an_unknown_key_is_refused_rather_than_ignored(self):
        # An unknown key in a record this module ACTS on is a field some future
        # reader might honour; stage 1 and stage 2 both refuse one, and a third
        # record that shrugged would be the weak link.
        self.register()
        self.complete(ticketDatabaseId="00000000-1111-4222-8333-555555555555")
        loaded = rec.load_completion(self.root, self.ask_id)
        self.assertIsInstance(loaded, cont.Refusal)
        self.assertEqual(loaded.code, "completion_malformed")

    def test_an_unknown_version_is_refused(self):
        self.register()
        self.complete(raw={"version": 2, "completion": {}})
        self.assertEqual(rec.load_completion(self.root, self.ask_id).code,
                         "completion_malformed")

    def test_a_group_readable_record_is_refused(self):
        # Same posture as every other read in this subsystem: a record anyone
        # else can write is a record anyone else can retarget.
        self.register()
        self.complete(mode=0o644)
        self.assertEqual(rec.load_completion(self.root, self.ask_id).code,
                         "completion_mode")

    def test_a_symlinked_record_is_refused(self):
        self.register()
        real = os.path.join(self.base, "planted.json")
        self._write_0600(real, {"version": 1, "completion": {}})
        directory = os.path.join(self.root, "completions")
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.symlink(real, os.path.join(directory, self.ask_id + ".json"))
        self.assertEqual(rec.load_completion(self.root, self.ask_id).code,
                         "completion_symlink")

    def test_a_bad_sot_field_is_refused_by_name(self):
        # Only the two fields continuation.py:51 declares. `GOAL` is a real
        # field of the same block and is still out of scope.
        self.register()
        self.complete(sotField="GOAL")
        loaded = rec.load_completion(self.root, self.ask_id)
        self.assertEqual(loaded.code, "sot_field_not_allowed")

    def test_a_malformed_ticket_page_id_is_refused(self):
        self.register()
        self.complete(ticketPageId="../../etc/passwd")
        self.assertEqual(rec.load_completion(self.root, self.ask_id).code,
                         "ticket_page_id_malformed")

    def test_an_empty_spec_body_is_refused(self):
        self.register()
        self.complete(spec={"title": "t", "body": "   "})
        self.assertEqual(rec.load_completion(self.root, self.ask_id).code,
                         "completion_malformed")

    def test_the_record_hash_is_content_addressed_not_time_addressed(self):
        # The idempotency key is (ask id, record hash), and "the same completed
        # elicitation" must hash the same however many times it is read. A
        # timestamp in the hash would make every run a new record.
        self.register()
        self.complete()
        first = rec.load_completion(self.root, self.ask_id)
        second = rec.load_completion(self.root, self.ask_id)
        self.assertEqual(first.record_hash(self.ROW_KEY),
                         second.record_hash(self.ROW_KEY))
        self.assertEqual(len(first.record_hash(self.ROW_KEY)), 64)

    def test_a_different_spec_is_a_different_record(self):
        self.register()
        self.complete()
        first = rec.load_completion(self.root, self.ask_id).record_hash(self.ROW_KEY)
        os.unlink(os.path.join(self.root, "completions", self.ask_id + ".json"))
        self.complete(spec={"title": "Stage 3 record writes", "body": "a different spec"})
        second = rec.load_completion(self.root, self.ask_id).record_hash(self.ROW_KEY)
        self.assertNotEqual(first, second)

    def test_the_row_key_participates_in_the_record_hash(self):
        self.register()
        self.complete()
        loaded = rec.load_completion(self.root, self.ask_id)
        self.assertNotEqual(loaded.record_hash("BU13"), loaded.record_hash("BU14"))




# --- (3) the ticket client ----------------------------------------------------- #
class SeamTicket(RecordsCase):
    """`(method, path, body) -> dict` — exactly `notion_tasks.api`'s interface.
    Two real adapters (the skill's client, this suite's recorder), and a scope
    wrapper that makes anything but an additive comment on the declared page
    unreachable."""

    REFERENCE = "broker-record: ask 0d1e · record deadbeefdeadbeef"

    def completion(self, **over):
        self.register()
        self.complete(**over)
        return rec.load_completion(self.root, self.ask_id)

    def scoped(self, client=None, page_id=TICKET_PAGE_ID):
        return rec.scoped_ticket_client(client or self.recording_client(), page_id)

    # --- the write shape ----------------------------------------------------- #
    def test_the_spec_is_posted_as_a_comment_on_the_declared_page(self):
        written = rec.write_ticket(self.scoped(), self.completion(), self.REFERENCE)
        self.assertEqual([c["method"] for c in self.calls], ["POST"])
        self.assertEqual(self.calls[0]["path"], "/comments")
        self.assertEqual(self.calls[0]["body"]["parent"], {"page_id": TICKET_PAGE_ID})
        self.assertEqual(written["commentId"], "comment-1")
        self.assertEqual(written["pageId"], TICKET_PAGE_ID)

    def test_the_comment_carries_the_spec_and_the_record_reference(self):
        rec.write_ticket(self.scoped(), self.completion(), self.REFERENCE)
        posted = "".join(part["text"]["content"]
                         for part in self.calls[0]["body"]["rich_text"])
        self.assertIn("Stage 3 record writes", posted)
        self.assertIn("The elicited spec, as drafted by the resumed seat.", posted)
        self.assertIn(self.REFERENCE, posted)


    # --- the scope wrapper --------------------------------------------------- #
    def test_a_property_patch_is_unreachable_through_the_scoped_client(self):
        # The seat may ADD to a ticket. Patching its properties (status, labels,
        # relations) is a different authority and is not in the declared scope.
        scoped = self.scoped()
        with self.assertRaises(rec.ScopeViolation) as caught:
            scoped("PATCH", "/pages/%s" % TICKET_PAGE_ID, {"properties": {}})
        self.assertEqual(caught.exception.refusal.code, "ticket_write_out_of_scope")
        self.assertEqual(self.calls, [])

    def test_a_delete_is_unreachable_through_the_scoped_client(self):
        with self.assertRaises(rec.ScopeViolation):
            self.scoped()("DELETE", "/blocks/%s" % TICKET_PAGE_ID)
        self.assertEqual(self.calls, [])

    def test_a_database_query_is_unreachable_through_the_scoped_client(self):
        with self.assertRaises(rec.ScopeViolation):
            self.scoped()("POST", "/databases/%s/query" % TICKET_PAGE_ID, {})
        self.assertEqual(self.calls, [])

    def test_a_comment_on_a_different_page_is_unreachable(self):
        # The one value that could retarget the write is the parent page id, so
        # it is checked against the page the completion record declared.
        other = "00000000-1111-4222-8333-555555555555"
        with self.assertRaises(rec.ScopeViolation) as caught:
            self.scoped()("POST", "/comments",
                          {"parent": {"page_id": other}, "rich_text": []})
        self.assertEqual(caught.exception.refusal.code, "ticket_page_out_of_scope")
        self.assertEqual(self.calls, [])

    def test_a_comment_parented_to_a_block_or_a_database_is_unreachable(self):
        for parent in ({"block_id": TICKET_PAGE_ID}, {"database_id": TICKET_PAGE_ID}, {}):
            with self.assertRaises(rec.ScopeViolation):
                self.scoped()("POST", "/comments", {"parent": parent, "rich_text": []})
        self.assertEqual(self.calls, [])

    # --- the scope wrapper: the read half ------------------------------------ #
    def test_the_thread_read_is_confined_to_the_declared_page(self):
        other = "00000000-1111-4222-8333-555555555555"
        with self.assertRaises(rec.ScopeViolation) as caught:
            self.scoped()("GET", "/comments?block_id=%s&page_size=100" % other)
        self.assertEqual(caught.exception.refusal.code, "ticket_read_out_of_scope")
        self.assertEqual(self.calls, [])

    def test_no_other_read_is_reachable(self):
        for path in ("/users/me", "/pages/%s" % TICKET_PAGE_ID,
                     "/blocks/%s/children" % TICKET_PAGE_ID,
                     "/comments?block_id=%s" % TICKET_PAGE_ID,
                     "/comments?block_id=%s&page_size=1000" % TICKET_PAGE_ID):
            with self.assertRaises(rec.ScopeViolation, msg=path):
                self.scoped()("GET", path)
        self.assertEqual(self.calls, [])

    def test_a_read_may_not_smuggle_a_body(self):
        with self.assertRaises(rec.ScopeViolation):
            self.scoped()("GET", "/comments?block_id=%s&page_size=100" % TICKET_PAGE_ID,
                          {"filter": "x"})
        self.assertEqual(self.calls, [])

    def test_the_paginating_cursor_is_the_only_thing_a_read_may_add(self):
        scoped = self.scoped()
        scoped("GET", "/comments?block_id=%s&page_size=100&start_cursor=abc-123"
               % TICKET_PAGE_ID)
        self.assertEqual(len(self.calls), 1)
        with self.assertRaises(rec.ScopeViolation):
            scoped("GET", "/comments?block_id=%s&page_size=100&start_cursor=a/../b"
                   % TICKET_PAGE_ID)
        self.assertEqual(len(self.calls), 1)

    # --- the failure path ---------------------------------------------------- #
    def test_a_client_that_raises_becomes_a_refusal_not_a_traceback(self):
        written = rec.write_ticket(self.scoped(self.failing_client()),
                                   self.completion(), self.REFERENCE)
        self.assertIsInstance(written, cont.Refusal)
        self.assertEqual(written.code, "ticket_write_failed")

    def test_a_reply_without_an_id_still_records_the_write(self):
        # Notion always returns one, but a dry-run wrapper or a future API
        # version might not. An empty commentId is a documented value; a
        # traceback is not.
        written = rec.write_ticket(self.scoped(self.recording_client([{}])),
                                   self.completion(), self.REFERENCE)
        self.assertEqual(written["commentId"], "")


# --- (5) the create-once sink -------------------------------------------------- #
class SeamCreateOnce(RecordsCase):
    """`wx` semantics, shared by the ledger stamp and the herald receipt: create
    or refuse, never overwrite."""

    def path(self, name="stamp.json"):
        return os.path.join(self.base, "sink", name)

    def test_a_first_write_creates_the_file_and_its_directory(self):
        outcome = rec.create_once(self.path(), {"version": 1})
        self.assertEqual(outcome.kind, "created")
        self.assertTrue(os.path.exists(self.path()))
        self.assertEqual(os.stat(self.path()).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(self.path())).st_mode & 0o777, 0o700)

    def test_a_second_write_of_the_same_body_is_an_idempotent_no_op(self):
        rec.create_once(self.path(), {"version": 1, "n": 1})
        outcome = rec.create_once(self.path(), {"version": 1, "n": 1})
        self.assertEqual(outcome.kind, "exists")
        self.assertEqual(outcome.body, {"version": 1, "n": 1})

    def test_a_second_write_of_a_different_body_refuses_and_does_not_overwrite(self):
        rec.create_once(self.path(), {"version": 1, "n": 1})
        outcome = rec.create_once(self.path(), {"version": 1, "n": 2})
        self.assertEqual(outcome.kind, "conflict")
        with open(self.path()) as handle:
            self.assertEqual(json.load(handle)["n"], 1)

    def test_a_symlink_at_the_target_is_never_followed(self):
        # `wx` fails EEXIST on a symlink whether or not its target exists, which
        # is exactly the property wanted: a planted link cannot redirect a write
        # into someone else's file.
        os.makedirs(os.path.dirname(self.path()), mode=0o700)
        os.symlink(os.path.join(self.base, "elsewhere.json"), self.path())
        outcome = rec.create_once(self.path(), {"version": 1})
        self.assertEqual(outcome.kind, "conflict")
        self.assertFalse(os.path.exists(os.path.join(self.base, "elsewhere.json")))

    def test_the_existing_body_is_reported_so_the_caller_can_compare(self):
        rec.create_once(self.path(), {"version": 1, "recordHash": "abc"})
        outcome = rec.create_once(self.path(), {"version": 1, "recordHash": "def"})
        self.assertEqual(outcome.body["recordHash"], "abc")


# --- (2) the write scope -------------------------------------------------------- #
class SeamScope(RecordsCase):
    """`continuation.py:51` declares the seat's whole write scope. Everything
    here is a write aimed OUTSIDE it: each must refuse, alert, and leave all
    four destinations untouched — including the three that were in scope."""

    def assert_refused(self, outcome, code):
        self.assertEqual(outcome.exit_code, cont.EXIT_REFUSED, outcome.detail)
        self.assertEqual(outcome.refusal.code, code, outcome.detail)
        self.assertIn(code, [alert["code"] for alert in self.alerts()],
                      "the refusal left no durable alert record")

    def assert_nothing_written(self):
        self.assertEqual(self.calls, [], "a ticket write escaped a refused scope")
        self.assertEqual(self.sot_text(), SOT_FIXTURE, "the SoT was edited anyway")
        self.assertFalse(os.path.exists(os.path.join(self.herald, "receipts")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "ledger")))

    # --- the verb half ------------------------------------------------------- #
    def test_a_seat_without_the_ticket_write_verb_refuses(self):
        self.register(allowed_verbs=["sot-decision", "stamp-receipt"])
        self.complete()
        self.assert_refused(self.write(), "verb_not_allowed")
        self.assert_nothing_written()

    def test_a_seat_without_the_sot_decision_verb_refuses_before_the_ticket_write(self):
        # The scope is judged WHOLLY up front. A seat that could write the
        # ticket but not the SoT must not post the comment and then discover it
        # cannot finish — a partial record is the one outcome with no owner.
        self.register(allowed_verbs=["ticket-write", "stamp-receipt", "sot-question"])
        self.complete(sotField="DECISIONS")
        self.assert_refused(self.write(), "verb_not_allowed")
        self.assert_nothing_written()

    def test_a_seat_without_the_stamp_receipt_verb_refuses(self):
        self.register(allowed_verbs=["ticket-write", "sot-decision"])
        self.complete()
        self.assert_refused(self.write(), "verb_not_allowed")
        self.assert_nothing_written()

    def test_the_questions_field_needs_its_own_verb(self):
        self.register(allowed_verbs=["ticket-write", "stamp-receipt", "sot-decision"])
        self.complete(sotField="QUESTIONS")
        self.assert_refused(self.write(), "verb_not_allowed")
        self.assert_nothing_written()

    def test_no_verb_outside_stage_ones_allowlist_is_ever_required(self):
        # The seat this module needs must be a SUBSET of what stage 1 already
        # declared. A stage-3 destination that needed a new verb would be a
        # widening of the trust boundary wearing a feature's clothes.
        used = {rec.TICKET_VERB, rec.LEDGER_VERB} | set(rec.SOT_VERBS.values())
        self.assertLessEqual(used, cont.ALLOWED_VERBS)

    def test_a_row_the_document_does_not_carry_refuses_before_any_write(self):
        # The row comes from the REGISTRATION, so it cannot be retargeted by the
        # completion record — but it can be stale, and a stale pointer must not
        # cost a ticket comment.
        self.register(row_key="ZZ99")
        self.complete()
        self.assert_refused(self.write(), "row_not_in_ledger")
        self.assert_nothing_written()

    # --- herald's other two sinks -------------------------------------------- #
    def test_heralds_answer_and_note_sinks_are_never_touched(self):
        # `answers/` and `notes/` are the transport's INPUTS and belong to a
        # different loop. This stage may create exactly one path under
        # ~/.herald, and it is `receipts/<askId>.json`.
        self.register()
        self.complete()
        self.write_ask()
        self.write_answer()
        before = {name: os.stat(os.path.join(self.herald, name, entry)).st_mtime_ns
                  for name in ("answers", "notes")
                  for entry in os.listdir(os.path.join(self.herald, name))}
        listing = {name: sorted(os.listdir(os.path.join(self.herald, name)))
                   for name in ("answers", "notes", "asks", "pitches")}
        self.write()
        self.assertEqual({name: sorted(os.listdir(os.path.join(self.herald, name)))
                          for name in ("answers", "notes", "asks", "pitches")}, listing)
        self.assertEqual({name: os.stat(os.path.join(self.herald, name, entry)).st_mtime_ns
                          for name in ("answers", "notes")
                          for entry in os.listdir(os.path.join(self.herald, name))},
                         before)
        self.assertEqual(sorted(os.listdir(self.herald)),
                         ["answers", "asks", "notes", "pitches", "receipts"])

    def test_the_module_never_names_heralds_answer_or_note_directories(self):
        source = _strip_python_text(open(os.path.join(_HERE, "records.py")).read())
        for literal in _non_docstring_literals(
                open(os.path.join(_HERE, "records.py")).read()):
            self.assertNotIn("answers", literal)
            self.assertNotIn("notes", literal)
        self.assertNotIn("answer_path", source)

    def test_the_receipt_path_is_computed_from_the_ask_id_alone(self):
        self.register()
        self.complete()
        self.assertEqual(rec.build_plan(self.root, self.ask_id, self.now).receipt_path,
                         os.path.join(self.herald, "receipts", self.ask_id + ".json"))

    def test_a_completion_record_may_not_declare_a_receipt_path(self):
        # There is no receipt-path field in the record BY CONSTRUCTION, and the
        # closed key set is what keeps it that way: adding one would be the only
        # way to redirect this write, so a record that tries is refused whole.
        self.register()
        self.complete(receiptPath=os.path.join(self.herald, "somewhere", "x.json"))
        self.assertEqual(rec.load_completion(self.root, self.ask_id).code,
                         "completion_malformed")


# --- (6) the whole record, end to end ------------------------------------------ #
class EndToEnd(RecordsCase):
    """One observable: a completed continuation leaves its record — spec on the
    ticket, reference line in the SoT, ledger receipt, herald receipt — from one
    write step. And leaves it exactly once."""

    def setUp(self):
        super().setUp()
        self.register()
        self.complete()
        self.completion = rec.load_completion(self.root, self.ask_id)
        self.record_hash = self.completion.record_hash(self.ROW_KEY)

    def test_one_step_writes_all_four_destinations(self):
        outcome = self.write()
        self.assertEqual(outcome.exit_code, cont.EXIT_ACTED, outcome.detail)
        self.assertEqual(outcome.kind, "recorded")
        # 1. the ticket
        self.assertEqual([(c["method"], c["path"]) for c in self.calls],
                         [("POST", "/comments")])
        # 2. the durable ledger link
        self.assertEqual(self.links()[0].idempotency_key,
                         "records:%s:%s" % (self.ask_id, self.record_hash[:16]))
        # 3. the ledger
        ledger = os.path.join(self.root, "ledger", "%s.%s.json" % (
            self.ask_id, self.record_hash[:rec.HASH_PREFIX]))
        self.assertTrue(os.path.exists(ledger))
        # 4. the herald receipt
        self.assertTrue(os.path.exists(
            os.path.join(self.herald, "receipts", self.ask_id + ".json")))


    def test_the_ledger_stamp_carries_what_a_close_transcribes(self):
        self.write()
        with open(os.path.join(self.root, "ledger", "%s.%s.json" % (
                self.ask_id, self.record_hash[:rec.HASH_PREFIX]))) as handle:
            body = json.load(handle)
        self.assertEqual(body["version"], 1)
        ledger = body["ledger"]
        self.assertEqual(ledger["askId"], self.ask_id)
        self.assertEqual(ledger["rowKey"], self.ROW_KEY)
        self.assertEqual(ledger["sessionId"], self.session_id)
        self.assertEqual(ledger["recordHash"], self.record_hash)
        self.assertEqual(ledger["verbs"],
                         sorted({rec.TICKET_VERB, rec.LEDGER_VERB, "sot-decision"}))
        self.assertEqual(ledger["ticket"]["commentId"], "comment-1")
        self.assertEqual(ledger["sot"]["event"], self.links()[0].id)
        self.assertNotIn("line", ledger["sot"])

    # --- idempotency --------------------------------------------------------- #
    def test_a_second_run_on_the_same_completed_elicitation_is_a_no_op(self):
        first = self.write()
        before = self.sot_text()
        stamps = {p: os.stat(p).st_mtime_ns for p in self.record_files()}
        second = self.write()
        self.assertEqual(second.exit_code, cont.EXIT_ACTED, second.detail)
        self.assertEqual(second.kind, "already_recorded")
        self.assertEqual(len(self.calls), 1, "a second ticket comment was posted")
        self.assertEqual(self.sot_text(), before)
        self.assertEqual({p: os.stat(p).st_mtime_ns for p in self.record_files()}, stamps)
        self.assertEqual(first.detail.split(" ")[0], second.detail.split(" ")[0])

    def test_a_third_run_is_still_a_no_op(self):
        self.write()
        self.write()
        self.assertEqual(self.write().kind, "already_recorded")
        self.assertEqual(len(self.calls), 1)

    def test_the_link_carries_exactly_one_reference_after_two_runs(self):
        self.write()
        self.write()
        self.assertEqual(len(self.links()), 1)
        self.assertEqual(self.links()[0].payload["source"].count("broker-record:"), 1)

    def test_a_changed_current_spec_is_caught_before_the_ticket_is_written(self):
        self.set_body(GOOD.replace("**BU13**", "**BU13-moved**"))
        self.assertEqual(self.write().refusal.code, "row_contract_malformed")
        self.assertEqual(self.calls, [], "a stale row cost a ticket comment")
        self.set_body(GOOD)
        self.assertEqual(self.write().kind, "recorded")
        self.assertEqual(len(self.calls), 1)

    def test_a_partial_record_is_completed_by_the_next_run_without_a_second_comment(self):
        # The ticket and the SoT landed, then the run died before the receipt.
        # Re-running must finish the record and must NOT post a second comment:
        # the ticket's `done` marker is what makes that true.
        self.write()
        os.unlink(os.path.join(self.herald, "receipts", self.ask_id + ".json"))
        os.unlink(os.path.join(self.root, "ledger", "%s.%s.json" % (
            self.ask_id, self.record_hash[:rec.HASH_PREFIX])))
        outcome = self.write()
        self.assertEqual(outcome.kind, "recorded", outcome.detail)
        self.assertEqual(len(self.calls), 1, "the resumed run posted a second comment")
        self.assertEqual(self.receipt_body()["receipt"]["recordHash"], self.record_hash)
        self.assertEqual(len(self.links()), 1)

    def test_an_interrupted_ticket_write_is_resolved_by_reading_the_thread(self):
        # The one destination that cannot be re-read from local state is Notion,
        # so it is journaled. A `begin` with no `done` means the process died
        # between the request and the record: the comment may or may not exist.
        # Rather than risk a duplicate OR demand a human, the next run READS the
        # page's own thread for the record reference.
        journal = os.path.join(self.root, "records", "%s.%s" % (
            self.ask_id, self.record_hash[:rec.HASH_PREFIX]))
        os.makedirs(journal, mode=0o700)
        rec.create_once(os.path.join(journal, "ticket.begin.json"), {"version": 1})
        reference = rec.build_reference(self.ask_id, self.record_hash, TICKET_PAGE_ID)
        client = self.recording_client([
            {"results": [{"rich_text": [{"plain_text": "…\n— feedback broker, stage 3 · %s"
                                                       % reference}]}],
             "has_more": False}])
        outcome = self.write(ticket_client=client)
        self.assertEqual(outcome.kind, "recorded", outcome.detail)
        self.assertEqual([c["method"] for c in self.calls], ["GET"],
                         "the thread already carried the record; nothing should be posted")
        self.assertTrue(os.path.exists(
            os.path.join(self.herald, "receipts", self.ask_id + ".json")))

    def test_an_interrupted_ticket_write_that_never_landed_is_posted_once(self):
        journal = os.path.join(self.root, "records", "%s.%s" % (
            self.ask_id, self.record_hash[:rec.HASH_PREFIX]))
        os.makedirs(journal, mode=0o700)
        rec.create_once(os.path.join(journal, "ticket.begin.json"), {"version": 1})
        client = self.recording_client([{"results": [], "has_more": False},
                                        {"id": "comment-recovered"}])
        outcome = self.write(ticket_client=client)
        self.assertEqual(outcome.kind, "recorded", outcome.detail)
        self.assertEqual([c["method"] for c in self.calls], ["GET", "POST"])
        self.assertEqual(self.receipt_body()["receipt"]["ticket"]["commentId"],
                         "comment-recovered")

    def test_an_unreadable_thread_refuses_rather_than_risking_a_duplicate(self):
        journal = os.path.join(self.root, "records", "%s.%s" % (
            self.ask_id, self.record_hash[:rec.HASH_PREFIX]))
        os.makedirs(journal, mode=0o700)
        rec.create_once(os.path.join(journal, "ticket.begin.json"), {"version": 1})
        outcome = self.write(ticket_client=self.failing_client())
        self.assertEqual(outcome.refusal.code, "ticket_write_indeterminate")
        self.assertEqual([c["method"] for c in self.calls], ["GET"])

    def test_a_receipt_from_a_different_record_refuses_rather_than_overwriting(self):
        # Create-once means create-once. A receipt already on disk for a
        # DIFFERENT record is a state a human has to look at.
        rec.create_once(os.path.join(self.herald, "receipts", self.ask_id + ".json"),
                        {"version": 1, "receipt": {"recordHash": "b" * 64}})
        outcome = self.write()
        self.assertEqual(outcome.refusal.code, "receipt_conflict")
        self.assertEqual(self.receipt_body()["receipt"]["recordHash"], "b" * 64)

    # --- the failure path ---------------------------------------------------- #
    def test_a_failed_ticket_write_leaves_no_receipt_and_alerts(self):
        outcome = self.write(ticket_client=self.failing_client())
        self.assertEqual(outcome.refusal.code, "ticket_write_failed")
        self.assertIn("ticket_write_failed", [a["code"] for a in self.alerts()])
        self.assertEqual(self.sot_text(), SOT_FIXTURE)
        self.assertFalse(os.path.exists(os.path.join(self.herald, "receipts")))

    def test_the_receipt_is_written_last_because_it_means_everything_landed(self):
        # BU14 renders "answered-and-acted" off this file alone. If it could
        # exist before the SoT line did, the channel would claim a record the
        # SoT does not carry.
        receipt = Path(self.herald) / "receipts" / (self.ask_id + ".json")
        real_ledger = rec.ensure_ledger

        def ledger(plan, ticket, sot, now):
            self.assertFalse(receipt.exists(), "receipt preceded the ledger")
            self.assertIn(plan.reference, self.links()[0].payload["source"],
                          "receipt preceded the link")
            return real_ledger(plan, ticket, sot, now)

        with unittest.mock.patch.object(rec, "ensure_ledger", ledger):
            outcome = self.write()
        self.assertEqual(outcome.exit_code, cont.EXIT_ACTED, outcome.detail)
        body = self.receipt_body()["receipt"]
        self.assertTrue(Path(body["ledgerPath"]).is_file())
        self.assertIn(body["sot"]["reference"], self.links()[0].payload["source"])

    def test_an_unregistered_ask_refuses(self):
        other = str(uuid.uuid4())
        self.complete(ask_id=other)
        outcome = self.write(ask_id=other)
        self.assertEqual(outcome.refusal.code, "registration_unbound")

    def test_a_completion_that_never_landed_refuses(self):
        os.unlink(os.path.join(self.root, "completions", self.ask_id + ".json"))
        self.assertEqual(self.write().refusal.code, "completion_unbound")

    def record_files(self):
        out = []
        for root, _dirs, names in os.walk(self.base):
            for name in names:
                if name.endswith(".json") and "alerts" not in root:
                    out.append(os.path.join(root, name))
        return sorted(out)


# --- (7) nothing is armed, nothing loads --------------------------------------- #
class NothingArmed(RecordsCase):
    """The row's own rail: this build is code-only. Arming is R7's six-condition
    gate, one supervised sitting, Andrew's hand — untouched here. Stage 3 adds
    one rail of its own: no live Notion, ever, from a test."""

    SOURCE = os.path.join(_HERE, "records.py")

    def source(self):
        with open(self.SOURCE) as handle:
            return handle.read()


    def test_nothing_in_the_kit_loads_this_module(self):
        # "Nothing loads, nothing arms." No EXECUTABLE file in the kit may name
        # records.py except records.py itself and its own suite. Documentation
        # is excluded deliberately — README.md describes this module at length,
        # and prose that names a file is not a caller that loads one.
        named = []
        for name in sorted(os.listdir(_HERE)):
            path = os.path.join(_HERE, name)
            if not os.path.isfile(path) or not name.endswith((".py", ".sh")):
                continue
            if name in ("records.py", "test-records.py"):
                continue
            with open(path, encoding="utf-8", errors="replace") as handle:
                if "records.py" in handle.read():
                    named.append(name)
        self.assertEqual(named, [])


    def test_no_subprocess_and_no_shell_is_reachable_from_this_module(self):
        # Stage 3 writes records; it does not run anything. There is no argv
        # here, so there is nothing for a shell to reinterpret.
        stripped = _strip_python_text(self.source())
        for forbidden in ("subprocess", "shell=True", "os.system", "os.exec", "popen"):
            self.assertNotIn(forbidden, stripped)

    def test_no_plist_ships_beside_this_module(self):
        self.assertEqual([n for n in os.listdir(_HERE) if n.endswith(".plist")], [])

    # --- no live Notion ------------------------------------------------------ #
    def test_the_module_never_names_a_notion_host_or_a_token(self):
        # The client, the auth and the base URL are the skill's. A host or a
        # token literal here would mean a second integration had started.
        for value in _non_docstring_literals(self.source()):
            self.assertNotIn("api.notion.com", value)
            self.assertNotIn("NOTION_TOKEN", value)
            self.assertNotIn("Authorization", value)
        stripped = _strip_python_text(self.source())
        for forbidden in ("urllib", "http.client", "requests", "socket"):
            self.assertNotIn(forbidden, stripped)

    def test_no_path_through_a_full_record_write_opens_a_socket(self):
        # The tripwire the static checks cannot give: the whole end-to-end write
        # runs with socket creation booby-trapped. An injected client is the
        # only thing between this module and the network, and this proves it.
        import socket

        self.register()
        self.complete()
        real = socket.socket

        def trap(*a, **kw):
            raise AssertionError("a record write opened a socket")

        socket.socket = trap
        try:
            outcome = self.write()
            planned = self.plan()
        finally:
            socket.socket = real
        self.assertEqual(outcome.kind, "recorded", outcome.detail)
        self.assertEqual(planned["wouldWrite"][0]["status"], "done")

    def test_planning_never_reaches_for_the_production_client(self):
        self.register()
        self.complete()
        real = rec.default_ticket_client

        def trap():
            raise AssertionError("plan-only mode built a live Notion client")

        rec.default_ticket_client = trap
        try:
            planned = self.plan()
        finally:
            rec.default_ticket_client = real
        self.assertEqual([d["status"] for d in planned["wouldWrite"]],
                         ["pending"] * 4)

    # --- the --exec gate ----------------------------------------------------- #
    def cli_env(self):
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald,
                    "HERALD_ANDREW_USER_ID": ANDREW_USER_ID,
                    "HERALD_CHANNEL_ID": CHANNEL_ID})
        # Belt and braces for a developer machine that has one exported: the
        # CLI paths this test exercises must not be able to authenticate even
        # if they somehow tried to.
        env.pop("NOTION_TOKEN", None)
        return env

    def cli(self, *args):
        return subprocess.run([sys.executable, self.SOURCE] + list(args),
                              capture_output=True, text=True, env=self.cli_env())


    def test_the_exec_flag_exists_and_is_off_by_default(self):
        # The gate itself, read off the parser rather than inferred from a run:
        # `--exec` is `store_true`, so its default is False and there is no
        # environment variable that can flip it.
        out = self.cli("record", "--help")
        normalized = " ".join(out.stdout.split())
        self.assertIn("--exec", normalized)
        self.assertIn("Off by default", normalized)

    def test_the_cli_front_door_refuses_a_record_the_reader_would_refuse(self):
        self.register()
        path = os.path.join(self.base, "completion.json")
        with open(path, "w") as handle:
            json.dump({"optionKey": "now", "answerHash": "a" * 64,
                       "ticketPageId": "not-a-page-id", "sotPath": self.sot_path,
                       "sotField": "DECISIONS", "spec": {"title": "t", "body": "b"},
                       "completedAt": _iso(self.now)}, handle)
        out = self.cli("complete", "--ask-id", self.ask_id, "--from-file", path)
        self.assertEqual(out.returncode, cont.EXIT_USAGE, out.stdout)
        self.assertIn("ticket_page_id_malformed", out.stderr)
        self.assertFalse(os.path.exists(
            os.path.join(self.root, "completions", self.ask_id + ".json")))

    def test_the_cli_writes_a_completion_record_the_reader_accepts(self):
        self.register()
        path = os.path.join(self.base, "completion.json")
        with open(path, "w") as handle:
            json.dump({"optionKey": "now", "answerHash": "a" * 64,
                       "ticketPageId": TICKET_PAGE_ID, "sotPath": self.sot_path,
                       "sotField": "DECISIONS", "spec": {"title": "t", "body": "b"},
                       "completedAt": _iso(self.now)}, handle)
        out = self.cli("complete", "--ask-id", self.ask_id, "--from-file", path)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIsInstance(rec.load_completion(self.root, self.ask_id), rec.Completion)

    def test_a_completion_record_is_write_once(self):
        self.register()
        self.complete()
        with self.assertRaises(ContinuationError):
            rec.write_completion(self.root, self.ask_id, {
                "askId": self.ask_id, "optionKey": "later", "answerHash": "b" * 64,
                "ticketPageId": TICKET_PAGE_ID, "sotPath": self.sot_path,
                "sotField": "DECISIONS", "spec": {"title": "t", "body": "b"},
                "completedAt": _iso(self.now)})



class LedgerMatrix(RecordsCase):
    """The design matrix; each case observes admission or durable destinations."""

    def test_R1_record_links_ticket(self):
        plan = self.prepared()
        outcome = self.write()
        self.assertEqual((outcome.exit_code, outcome.kind), (0, "recorded"))
        self.assertEqual(len(self.calls), 1)
        links = self.links()
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].item_id, self.ROW_KEY)
        self.assertEqual(links[0].idempotency_key,
                         "records:%s:%s" % (self.ask_id, plan.record_hash[:16]))
        self.assertEqual(links[0].payload["rel"], "url")
        self.assertEqual(links[0].payload["target"],
                         rec._notion_tasks().page_url_from_id(TICKET_PAGE_ID))
        self.assertEqual(self.receipt_body()["receipt"]["recordHash"], plan.record_hash)
        self.assertTrue(os.path.isfile(plan.ledger_path))

    def test_R2_missing_item(self):
        self.register(row_key="BU1")
        self.complete()
        self.assert_row_refused("row_not_in_ledger")

    def test_R3_missing_spec(self):
        with open_ledger(self.db, create=False) as lg:
            lg.append(kind="item.created", item_id="BU1",
                      payload={"title": "No spec", "type": "ticket"},
                      idempotency_key="no-spec")
        self.register(row_key="BU1")
        self.complete()
        self.assert_row_refused("row_spec_missing")

    def test_R4_missing_contract(self):
        self.set_body("plain text")
        self.register()
        self.complete()
        self.assert_row_refused("row_contract_malformed")

    def test_R5_wrong_heading(self):
        self.set_body(GOOD.replace("**BU13**", "**BU2**"))
        self.register()
        self.complete()
        self.assert_row_refused("row_contract_malformed")

    def test_R6_malformed_fields(self):
        self.set_body(GOOD.replace("GOAL: GROWTH — record the completed elicitation\n", ""))
        self.register()
        self.complete()
        outcome = self.assert_row_refused("row_contract_malformed")
        self.assertIn("GOAL", outcome.detail)

    def test_R7_unconfigured_database(self):
        self.register()
        self.complete()
        with mock.patch.dict(os.environ):
            os.environ.pop("LEDGER_DB", None)
            self.assert_row_refused("ledger_not_configured")
            self.assertEqual(self.plan().code, "ledger_not_configured")
            cli = subprocess.run(
                [sys.executable, rec.__file__, "plan", "--ask-id", self.ask_id],
                capture_output=True, text=True, env=NothingArmed.cli_env(self))
            self.assertEqual(cli.returncode, 2, cli.stderr)
            self.assertIn("ledger_not_configured", cli.stderr)

    def test_R8_unreadable_database(self):
        self.register()
        self.complete()
        missing = os.path.join(self.base, "missing.db")
        text = os.path.join(self.base, "text.db")
        Path(text).write_text("not a database")
        for db in (missing, text):
            with self.subTest(db=db), mock.patch.dict(os.environ, {"LEDGER_DB": db}):
                self.assert_row_refused("ledger_unreadable")
                self.assertFalse(os.path.exists(missing))

    def symlink_database(self):
        target = self.db + ".real"
        os.rename(self.db, target)
        os.symlink(target, self.db)

    def test_R8c_probe_refuses_symlinked_database(self):
        self.prepared()
        self.symlink_database()
        try:
            self.assert_row_refused("ledger_unreadable")
        except ValueError:
            self.fail("probe leaked unsafe ledger path")

    def test_R8d_plan_refuses_symlinked_database_after_probe(self):
        self.prepared()
        real_build = rec.build_plan

        def probe_then_symlink(*args):
            plan = real_build(*args)
            self.symlink_database()
            return plan

        with mock.patch.object(rec, "build_plan", probe_then_symlink):
            try:
                result = self.plan()
            except ValueError:
                self.fail("plan leaked unsafe ledger path")
        self.assertIsInstance(result, rec.Refusal)
        self.assertEqual(result.code, "ledger_unreadable")
        self.assertEqual(self.calls, [])
        self.assert_no_final_records()

    def test_R8e_writer_refuses_symlinked_database_after_ticket(self):
        self.prepared()
        real_ticket = rec.ensure_ticket

        def ticket_then_symlink(plan, client):
            ticket = real_ticket(plan, client)
            self.symlink_database()
            return ticket

        with mock.patch.object(rec, "ensure_ticket", ticket_then_symlink):
            try:
                result = self.write()
            except ValueError:
                self.fail("writer leaked unsafe ledger path")
        self.assertEqual(result.exit_code, 3)
        self.assertEqual(result.refusal.code, "ledger_write_failed")
        self.assertEqual(len(self.calls), 1)
        self.assert_no_final_records()

    def test_R8b_writer_never_creates_database(self):
        plan = self.prepared()
        os.unlink(self.db)
        result = rec.ensure_link(plan, {"url": "https://example.test/ticket"})
        self.assertIsInstance(result, rec.Refusal)
        self.assertEqual(result.code, "ledger_write_failed")
        self.assertFalse(os.path.exists(self.db), "writer created a missing ledger")

    def test_R9_repeated_record(self):
        self.prepared()
        self.assertEqual(self.write().kind, "recorded")
        self.assertEqual(self.write().kind, "already_recorded")
        self.assertEqual(len(self.links()), 1)
        self.assertEqual(len(self.calls), 1)

    def test_R10_changed_record(self):
        self.prepared()
        self.write()
        first = self.links()[0]
        os.unlink(os.path.join(self.root, "completions", self.ask_id + ".json"))
        self.complete(spec={"title": "Changed", "body": "A different elicitation."})
        self.write()
        links = self.links()
        self.assertEqual(len(links), 2)
        self.assertNotEqual(first.idempotency_key, links[-1].idempotency_key)

    def plant_conflict(self, key, *, kind="item.linked", item_id=None, payload=None):
        with open_ledger(self.db, create=False) as lg:
            return lg.append(kind=kind, item_id=item_id or self.ROW_KEY,
                             payload=payload or {"rel": "url", "target": "https://wrong.test"},
                             idempotency_key=key)

    def test_R11_stored_link_conflict(self):
        plan = self.prepared()
        self.plant_conflict("records:%s:%s" % (self.ask_id, plan.record_hash[:16]))
        outcome = self.write()
        self.assertEqual(outcome.exit_code, 3, outcome.detail)
        self.assertEqual(outcome.refusal.code, "ledger_link_conflict")
        self.assert_no_final_records()
        stored = self.links()[0]
        ticket = {"url": rec._notion_tasks().page_url_from_id(TICKET_PAGE_ID)}
        payload = {"rel": "url", "target": ticket["url"],
                   "source": plan.reference + " · field DECISIONS"}
        for change in ({"kind": "item.state"}, {"item_id": "other-item"},
                       {"payload": dict(payload, source="different source")}):
            with self.subTest(change=change):
                event = rec.dataclasses.replace(
                    rec.dataclasses.replace(stored, payload=payload), **change)
                with mock.patch.object(Ledger, "event_by_key", return_value=event):
                    refusal = rec.ensure_link(plan, ticket)
                self.assertIsInstance(refusal, rec.Refusal)
                self.assertEqual(refusal.code, "ledger_link_conflict")
                self.assert_no_final_records()

    def test_R11b_racing_link_conflict(self):
        plan = self.prepared()
        real = Ledger.event_by_key
        raced = []

        def lookup(lg, key):
            if not raced:
                raced.append(True)
                self.plant_conflict(key)
                return None
            return real(lg, key)

        with mock.patch.object(Ledger, "event_by_key", lookup):
            outcome = self.write()
        self.assertEqual(outcome.exit_code, 3, outcome.detail)
        self.assertEqual(outcome.refusal.code, "ledger_link_conflict")
        self.assert_no_final_records()
        self.assertEqual(len(self.links()), 1)


    def test_R13_questions_verb(self):
        self.register(allowed_verbs=["ticket-write", "stamp-receipt", "sot-decision"])
        self.complete(sotField="QUESTIONS")
        self.assert_row_refused("verb_not_allowed")

    def test_R14_ticket_failure_precedes_link(self):
        self.prepared()
        outcome = self.write(ticket_client=self.failing_client())
        self.assertEqual(outcome.refusal.code, "ticket_write_failed")
        self.assertEqual(self.links(), [])
        self.assert_no_final_records()

    def test_R15_link_failure_recovers_without_second_comment(self):
        self.prepared()
        real_ticket = rec.ensure_ticket

        def ticket_then_readonly(plan, client):
            result = real_ticket(plan, client)
            os.chmod(self.db, 0o400)
            return result

        with mock.patch.object(rec, "ensure_ticket", ticket_then_readonly):
            outcome = self.write()
        self.assertEqual(outcome.exit_code, 3)
        self.assertEqual(outcome.refusal.code, "ledger_write_failed")
        self.assert_no_final_records()
        os.chmod(self.db, 0o600)
        self.assertEqual(self.links(), [])
        self.assertEqual(self.write().exit_code, 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.links()), 1)

    def test_R16_plan_reads_live_link(self):
        plan = self.prepared()
        # A forged stamp cannot stand in for the event.
        rec.create_once(plan.ledger_path, {"version": 1,
                                         "ledger": {"recordHash": plan.record_hash}})
        before = self.plan()["wouldWrite"][1]
        self.assertEqual(before["status"], "pending")
        self.assertEqual(before["destination"], "sot")
        self.assertEqual(before["target"], "%s :: %s :: url %s" % (
            self.db, self.ROW_KEY, rec._notion_tasks().page_url_from_id(TICKET_PAGE_ID)))
        self.write()
        self.assertEqual(self.plan()["wouldWrite"][1]["status"], "done")
        event = self.links()[0]
        for change in ({"kind": "item.state"}, {"item_id": "other-item"}):
            with mock.patch.object(Ledger, "event_by_key",
                                   return_value=rec.dataclasses.replace(event, **change)):
                self.assertEqual(self.plan()["wouldWrite"][1]["status"], "pending")

    def test_R16b_plan_keeps_conflicting_payload_pending(self):
        plan = self.prepared()
        payload = {
            "rel": "url",
            "target": rec._notion_tasks().page_url_from_id(TICKET_PAGE_ID),
            "source": plan.reference + " · field DECISIONS",
        }
        stored = self.plant_conflict(plan.link_key, payload=payload)
        for change in ({"rel": "related"}, {"target": "https://wrong.test"},
                       {"source": "different source"}):
            with self.subTest(change=change):
                event = rec.dataclasses.replace(stored, payload=dict(payload, **change))
                with mock.patch.object(Ledger, "event_by_key", return_value=event):
                    result = self.plan()
                self.assertEqual(result["wouldWrite"][1]["status"], "pending",
                                 "conflicting link payload must stay pending")
        self.assertEqual(self.calls, [])
        self.assert_no_final_records()

    def test_R17_sot_path_is_not_read(self):
        self.register()
        self.complete(sotPath=os.path.join(self.base, "absent.md"))
        self.assertEqual(self.write().exit_code, 0)
        self.assertFalse(os.path.exists(os.path.join(self.base, "absent.md")))
        link = os.path.join(self.base, "linked.md")
        os.symlink(self.sot_path, link)
        for path in (self.base, link):
            # Even a directory or symlink is only hashed, never opened.
            os.unlink(os.path.join(self.root, "completions", self.ask_id + ".json"))
            self.complete(sotPath=path)
            self.assertNotIsInstance(rec.build_plan(self.root, self.ask_id, self.now),
                                     rec.Refusal)

    def test_R18_import_without_retired_modules(self):
        root = Path(self.base) / "without-markdown"
        source = Path(_HERE).parent
        for name in ("launchd-kit", "skills/_lib", "tests/fixtures"):
            shutil.copytree(source / name, root / name,
                            ignore=shutil.ignore_patterns(
                                "__pycache__", "sot_rows.py", "sot_write_guard.py",
                                "sot_events"))
        child = subprocess.run(
            [sys.executable, str(root / "launchd-kit/test-records.py"),
             "LedgerMatrix.test_R1_record_links_ticket"],
            capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        self.assertIn("Ran 1 test", child.stderr)

    def test_R19_caller_allowlist(self):
        import runpy
        namespace = runpy.run_path(str(
            Path(_HERE).parent / "skills/_lib/tests/test_sot_caller_allowlist.py"))
        namespace["test_markdown_sot_callers_match_allowlist"]()

    def test_R20_fixed_attribution_across_sessions(self):
        self.prepared()
        with mock.patch.dict(os.environ, {
                "LEDGER_OPERATOR": "operator", "LEDGER_AGENT": "agent",
                "LEDGER_HARNESS": "other", "LEDGER_MODEL": "other",
                "LEDGER_SESSION": "s1"}):
            self.assertEqual(self.write().exit_code, 0)
        event = self.links()[0]
        self.assertEqual((event.actor, event.harness, event.model, event.session),
                         ("records", "feedback-broker", None, None))
        with mock.patch.dict(os.environ, {"LEDGER_SESSION": "s2"}):
            self.assertEqual(self.write().kind, "already_recorded")
        # Stored content wins even if another writer supplied attribution.
        plan = rec.build_plan(self.root, self.ask_id, self.now)
        prior = rec.dataclasses.replace(event, actor="prior", session="s0")
        with mock.patch.object(Ledger, "event_by_key", return_value=prior):
            self.assertTrue(rec.ensure_link(plan, {"url": event.payload["target"]})["already"])

    def test_R21_source_includes_field(self):
        plan = self.prepared()
        self.write()
        self.assertEqual(self.links()[0].payload["source"],
                         plan.reference + " · field DECISIONS")

    def test_R22_closed_item(self):
        self.prepared()
        with open_ledger(self.db, create=False) as lg:
            lg.append(kind="item.state", item_id=self.ROW_KEY,
                      payload={"status": "closed"}, idempotency_key="closed")
        self.assertEqual(self.write().exit_code, 0)
        self.assertEqual(len(self.links()), 1)

    def test_R23_ledger_born_ids(self):
        for row in ("TAL-MQ-X1", "it-deadbeef", "twa1"):
            with self.subTest(row=row):
                with open_ledger(self.db, create=False) as lg:
                    lg.append(kind="item.created", item_id=row,
                              payload={"title": row, "type": "ticket"},
                              idempotency_key="fixture:" + row)
                    set_spec(lg, row, {"title": row, "body_md": GOOD.replace("BU13", row)})
                self.assertIsNone(rec._probe_row(self.db, row))
        self.register(row_key="TAL-MQ-X1")
        self.complete()
        self.assertEqual(self.write().exit_code, 0)

    def test_R24_invalid_row_keys(self):
        self.register()
        self.complete()
        registration = cont.load_registration(self.root, self.ask_id, self.now)
        for row in ("a b", "BU1\n", ""):
            with self.subTest(row=row), mock.patch.object(
                    cont, "load_registration",
                    return_value=rec.dataclasses.replace(registration, row_key=row)):
                self.assert_row_refused("row_key_invalid")

    def test_R25_two_contract_blocks(self):
        self.set_body(GOOD + "\n" + GOOD)
        self.register()
        self.complete()
        self.assert_row_refused("row_contract_malformed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
