#!/usr/bin/env python3
"""loop-adapter: the loop's hand-off, handback, pull request link and managed close.

Usage (``scripts/loop-adapter.sh`` execs this file):

    loop-adapter.sh hand-off <ITEM> [--seat NAME]
    loop-adapter.sh handback <ITEM> <OUTCOME> [--seat NAME]
    loop-adapter.sh link-pr <ITEM> <owner/repo> <N> [--seat NAME]
    loop-adapter.sh close <ITEM> [--seat NAME]

DESIGN (hand-off and handback). A hand-off, a ``loop.intent`` of payload version 2,
is on an item only when this adapter wrote it, as the dispatching seat's
holder resolved from launcher-pinned state, on an item that was open, had a
spec with acceptance criteria, had no pull request link unless the loop wrote
it, and had no other open hand-off; it names the one controller token and the
three loop seam names this file is built with. The adapter ends a hand-off only as the holder
of the item's live claim, only while no ticket pass can be live on the item,
and then releases the row unless the outcome is ``seat-lost``. Those two verbs
never write a pass record, a spec, a go, a link, a close or a ``child-of`` link,
never change a stored hand-off, and make no ``gh`` call. No verb launches a
lane, merges, runs a pass, or writes a generic close.

Inputs. The holder comes from launcher-pinned state through the shared
resolver ``scripts/seat_holder.py`` (``CLEANUP_SEAT``,
``CLEANUP_ITEMS_REGISTRY`` and the seat's lifecycle file), the same file
``scripts/roll-dispatch.sh`` runs; ``--seat NAME`` names it only when nothing
is pinned, and a pinned seat with a different ``--seat`` is a conflict. The
item's events and its row are read in process, from the vendored ledger
(``skills/_lib/ledger``), in the database ``LEDGER_DB`` names. Nothing else is
an input to hand-off or handback: no controller, seam or holder from an argument,
the environment or the item; never ``LEDGER_AGENT`` or the ledger actor; never
a link, GitHub, or a pass's card beyond the live-pass test below. Hand-off reads
the current spec's version and acceptance, not its body.
Every option but ``--seat`` is a usage refusal.

Grammar.

- ``<ITEM>``: the row id grammar ``scripts/row_item.py`` and ``merge-pr.sh
  --items`` share: ``[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}``, not starting
  ``rm-`` in any case, and no round suffix (``-r<N>fix``, ``-r<N>reviewfix``,
  ``-r<N>cifix``, ``-fix-r<N>``, any case). The item is the id as given.
- ``--seat NAME``: ``[A-Za-z0-9][A-Za-z0-9._-]{0,63}``, at most once.
- ``<OUTCOME>``: exactly ``handback``, ``seat-roll`` or ``seat-lost``, checked
  before anything is read.
- ``LEDGER_DB``: an absolute path to an existing regular file.
- The ledger: the vendored package's ``__version__`` is three decimal
  integers, compared as integers with 0.7.0, and ``ledger.loop`` has
  ``open_hand_off`` and ``link_pull_request``.
- Acceptance: the current spec's ``acceptance`` field is a non-empty,
  non-whitespace string. Missing, empty, non-string or unreadable acceptance,
  an unreadable spec, or a spec version differing from the row's is refused.
- Controller: the constant ``director``. Seams: the constants build
  ``roll-dispatch``, review ``review-run``, outward ``roll-land``.
- Manage key: ``loop:<ITEM>:managed`` on every take. Claim key: unique per
  take.
- Operation id: ``build-<N>``, N the id of the item's newest ``loop.done`` of
  operation ``build``, else of the item's (first) ``loop.managed`` event. The
  same on a retry; two hand-offs never share one.
- This adapter's hand-off: the item's one open hand-off (``open_hand_off``)
  whose operation is ``build``, whose controller and seams equal the
  constants, and whose item's live claim the caller holds.
- Live pass: a pass record with no end record. A pass record is an
  ``item.note`` keyed ``ticket-pass/<ITEM>/<id>/record`` whose text starts
  ``ticket-pass:v2 ``, or a ``session.opened`` keyed
  ``ticket-pass/<ITEM>/<id>/claimed`` (the old shape), ``<id>`` lowercase hex.
  Its end is a ``session.closed`` keyed ``ticket-pass/<ITEM>/<id>/released``.
  Any other ``item.note`` whose key starts ``ticket-pass/`` or whose text starts
  ``ticket-pass:`` (another version, another key) cannot be read and counts as
  live; when its key names no pass id it can never end.

``hand-off``. Refusals, in this order (each writes nothing):
``loop_adapter_no_holder``, ``loop_adapter_holder_unresolved``,
``loop_adapter_seat_conflict`` (H1); ``loop_adapter_no_ledger`` (H2);
``loop_adapter_ledger_too_old`` (H3); ``loop_adapter_item_missing`` (H4);
``loop_adapter_item_closed``, ``loop_adapter_item_blocked`` (H5);
``loop_adapter_item_no_spec`` (H6); ``loop_adapter_item_no_acceptance`` (H6a);
``loop_adapter_item_has_pr`` (H7, a row
with a pull request link that is not loop-managed); then, when a hand-off is
open: this adapter's hand-off is ``no-op`` (nothing written, not even a take),
any other is ``loop_adapter_handoff_open <operation id>`` (H9, never adopted
or replaced; two open hand-offs answer ``ambiguous``); then
``loop_adapter_row_held <holder>`` (H8, another holder's live claim). The
writes: ``ledger.loop.take_item`` (manage key, a fresh claim key), then
``ledger.loop.claim_operation`` for ``build`` with ``hand_off``, the holder,
the controller and the seams: two transactions. The same admission (H4 to H7
and H9) is read again under each one's write lock, before that writer reads
or writes anything (``Admitted``), so a close, a block, a spec without acceptance,
a link or a hand-off another writer commits after the pre-check is refused by
the same name and never overwritten. A refusal before the take writes nothing;
one after the take leaves that committed take but writes no intent. A rerun
refuses until the spec is repaired, then resumes under the same operation id.
This adapter's hand-off found open under the take's lock
is ``no-op`` with nothing written (H10); under the intent's lock it is
``loop_adapter_handoff_open``. H8 under those locks is the ledger's own claim
check (``take_item``'s lease guard, ``claim_operation``'s ``check_holder``).
A rerun after the take writes the intent under the same operation id; a
rerun after the intent is ``no-op``.

``handback``. Refusals, in this order (each writes nothing): the usage
refusal for an outcome outside the set (B1, before any read); H1 to H4;
``loop_adapter_handoff_open <operation id>`` for an open hand-off that is
not this adapter's shape; ``loop_adapter_no_handoff`` (B2, no open hand-off
and no release left to finish for this outcome); ``loop_adapter_pass_live
<pass id>`` (B3); ``loop_adapter_claim_lost`` (B4, the caller does not hold
the item's live claim). The writes: ``ledger.loop.finish_operation`` for the
open hand-off's operation with the outcome and the holder (its own claim
check runs in its transaction and stamps the handed-off claim again); then,
for ``handback`` and ``seat-roll`` only, one ``item.state`` with status
``open`` keyed ``loop:<ITEM>:build:<operation id>:release``, whose
precondition (in its transaction) binds it to the completed operation.
The live-pass admission is read again on the writing connection, first in
the finish transaction (``Admitted``), and first in the release precondition.
Either refuses ``loop_adapter_pass_live <pass id>`` with that write and every
later write unwritten. At the release the detail says whether this call
wrote the build result; the row stays claimed until a rerun after the pass
ends writes only the release.
Next, the item's status is still the one the operation leaves, claimed and
naming a holder: any other status (a person's ``ledger state --status
blocked`` or ``open``, at any time after the hand-off, a bare ``claimed``
naming nobody) refuses ``loop_adapter_item_moved <status>``, exit 3, and
writes nothing; the line's detail says whether this call wrote the build
result first. A rerun refuses the same way while that status stands, so a
held row is never reopened. (A ``loop.closed`` item is refused by the ledger
itself, ``reserved-transition:loop-close``, as
``loop_adapter_ledger_refused``.) Then: the caller passes
``ledger.loop.check_holder``, live; the item's latest claim-bearing event is
still the operation's claim generation, the one the ``loop.done``'s own
transaction left (its restamp ``loop:<ITEM>:build:<operation id>:restamp``
at the next event id, else the latest one before the ``loop.done``); and no
newer hand-off is open. When any of these three fails (another holder's
claim, or the same holder's next take or hand-off, landed between the two),
no release is written and the line says ``release=skipped:<holder>``, the
holder the row names now. A rerun after the ``loop.done`` writes only the
release; after the release, or after a ``seat-lost`` ``loop.done``, it is
``no-op``. An occupied release key is always validated by the ledger writer:
an identical release is ``no-op`` (preserving its original actor); a foreign
event refuses ``loop_adapter_ledger_refused`` and leaves the row claimed.

``link-pr``. The same holder and seat grammar, plus a repo passed unfolded to
``ledger.loop.link_pull_request`` and a decimal number parsed as an integer.
The ledger requires a lowercase owner/repo and a number from 1 to 2^63-1.
Its reserved writer owns the canonical URL and key; the adapter prints the
stored target and created flag. An exact retry is no-op, not proof of the claim.

``close`` DESIGN. Only the holder of the live claim writes ``loop.closed``,
after one live GitHub read proves the item's one linked PR MERGED with a
40-hex head and merge commit. The merge command owns its write-ahead; this
adapter never writes an intent before the merge. Its loop merge pair is only
the closing record required by ``close_item`` and is written back to back.
Inputs: the item's loop, PR-link and review merge events, plus that one GitHub
read, outside a ledger transaction, without a shell and with a 30s timeout.
A caller-supplied PR, generic note or merge command exit code is never proof.
No live-pass check: a pass may call close.

Close refusals, in order: H1 to H3; ``loop_adapter_not_managed``;
already ``loop.closed`` is no-op; a foreign event at the close key is
``loop_adapter_ledger_refused``; ``loop_adapter_close_no_pr``;
``loop_adapter_close_pr_invalid`` for multiple links or a noncanonical target
(exactly https://github.com/<lowercase owner/repo>/pull/<positive decimal>);
``loop_adapter_handoff_open`` for a foreign or ambiguous open hand-off;
``loop_adapter_close_not_merged <state|unreadable>`` for any failed, unreadable
or unmerged GitHub answer; then the close's admission, read after the GitHub
answer: ``loop_adapter_handoff_open`` again; ``loop_adapter_merge_unreconciled
<key>`` for a started or malformed merge record at
``merge:<owner/repo>#<N>:<head>``; ``loop_adapter_merge_intent_foreign <id>``
for another unfinished merge operation, or an intent at ``merge-<head>`` that
this adapter did not write with exactly its operation, id, target and head;
``loop_adapter_claim_lost`` from each write's own in-transaction holder check.

The admission asserts absences (no other open hand-off, no foreign merge
intent, no started or new review merge record), and an absence holds only in
the transaction that read it. So the same function (``close_admission``) is
read again on the writing connection, as the first reads inside the
transaction of each of the four writes (``Admitted``; ``close_item`` opens no
transaction, so for it the check runs in its one append's transaction, before
the append's key lookup), and refuses under the pre-check's own name. Under a
lock, anything not positively read as allowed refuses, exit 3, with that write
and every later one unwritten. Under write 1's lock the open hand-off must be
the one the admission after the GitHub answer returned; under writes 2 to 4
none may be open, of any shape (``loop_adapter_handoff_open <operation id>``).
Under write 3's lock the review merge record must be the one its source was
built from (``loop_adapter_merge_unreconciled <key>``). A refusal raised inside
a writer's transaction leaves under its own name. The holder check stays the
writer's own.

Writes, each holder-checked in its own transaction (the ledger refuses nesting):
1. Finish the open build hand-off the admission after the GitHub answer
   returned (never an earlier read's), outcome merged, and restamp.
2. Claim merge-<head>, target the stored URL verbatim, head the merged head.
3. Finish that merge, outcome merged; source review.merge-done:<event id>
   for the exact finished record, else github. Source belongs only here.
4. close_item on the stored merge result's event id, key loop:<ITEM>:closed.
   It is always called: the reserved writer writes an empty key, returns the
   identical stored close, and refuses anything else at the key
   (``loop_adapter_ledger_refused``). The adapter never reads the key to skip it.
Every stored operation is read and skipped, never retried with a re-derived
payload. After a stop, a rerun writes what is still missing, in order 1 to 4,
so a build result may follow a merge intent. After 4 it is no-op without
GitHub. A successor must first hold the claim; a moved or expired claim
refuses at the next missing write. Concurrent keyed retries cannot duplicate
an event. No remote branch is deleted.

Link/close output keeps the ``loop-adapter <verb> <ITEM>: <written=...|no-op>``
head and ``holder=``. Link adds ``target=`` and ``created=true|false``;
close adds ``head=`` and ``record=<event id|none>``: the id after
``review.merge-done:`` in the stored merge result's source, else ``none``, on
both the written and the no-op line.

Hand-off/handback output. One stdout line per call:

    loop-adapter <verb> <ITEM>: <written=...|no-op> operation=<id> holder=<h>
        controller=director seams=build=roll-dispatch,review=review-run,outward=roll-land
        [outcome=<o>] [release=skipped:<holder>] [db=<LEDGER_DB> cli=<scripts/ledger>]

(one line; ``db=`` and ``cli=`` on ``hand-off``: the database and the CLI the
pass must be given). A refusal is one stderr line, ``<name> <ITEM> [<words>]``
(a usage refusal ``loop_adapter_usage -- <detail>``), exit 2 for usage and
grammar, 3 for every other refusal. A pinned seat with no watch row adds the
stderr line ``loop_adapter_holder_name_only <seat>``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LIB_DIR = str(ROOT / "skills" / "_lib")
SEAT_HOLDER = HERE / "seat_holder.py"
LEDGER_CLI = HERE / "ledger"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3

CONTROLLER = "director"
SEAMS = (("build", "roll-dispatch"), ("review", "review-run"), ("outward", "roll-land"))
OUTCOMES = ("handback", "seat-roll", "seat-lost")
RELEASING = ("handback", "seat-roll")
MIN_LEDGER = (0, 7, 0)
HARNESS = "loop-adapter"
VERBS = ("hand-off", "handback", "link-pr", "close")

# The row id grammar: scripts/row_item.py's LABEL_RE, ROUND_END_RE, ROUND_FIX_RE
# and its check_row_id rm- rule, as merge-pr.sh --items copies them; a parity
# test holds the copies equal.
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")
ROUND_END_RE = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ROUND_FIX_RE = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)
SEAT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
VERSION_RE = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)")
PASS_ID_RE = r"([0-9a-f]+)"
PASS_V2_PREFIX = "ticket-pass:v2 "


class Refusal(Exception):
    """One named stderr line and an exit code."""

    def __init__(self, code: int, name: str, *words: Any, detail: str | None = None):
        super().__init__(name)
        self.code = code
        self.name = name
        self.words = [" ".join(str(word).split()) or "-" for word in words]
        self.detail = detail

    def line(self) -> str:
        text = " ".join([self.name, *self.words])
        if self.detail:
            text += " -- " + " ".join(str(self.detail).split())
        return text


def usage(detail: str) -> Refusal:
    return Refusal(EXIT_USAGE, "loop_adapter_usage", detail=detail)


def seams() -> dict[str, str]:
    return dict(SEAMS)


def seams_text() -> str:
    return ",".join(f"{seam}={name}" for seam, name in SEAMS)


# --- arguments ----------------------------------------------------------------


def check_item(value: str) -> str:
    if (not LABEL_RE.fullmatch(value) or value[:3].lower() == "rm-"
            or ROUND_END_RE.search(value) or ROUND_FIX_RE.search(value)):
        raise Refusal(EXIT_USAGE, "loop_adapter_bad_item", value)
    return value


def parse_args(argv: list[str]) -> tuple[str, str, str | tuple[str, int] | None, str]:
    """(verb, item, outcome or (repo, number) or None, the given seat name or '')."""
    if not argv or argv[0] not in VERBS:
        raise usage("a verb is required: " + " | ".join(VERBS))
    verb, rest = argv[0], argv[1:]
    positional: list[str] = []
    seat: str | None = None
    index = 0
    while index < len(rest):
        word = rest[index]
        if word == "--seat" or word.startswith("--seat="):
            if seat is not None:
                raise usage("--seat is given once")
            if word == "--seat":
                if index + 1 >= len(rest):
                    raise usage("--seat needs a seat name")
                value = rest[index + 1]
                index += 2
            else:
                value = word[len("--seat="):]
                index += 1
            if not SEAT_RE.fullmatch(value):
                raise usage("--seat needs a seat name matching [A-Za-z0-9][A-Za-z0-9._-]{0,63}")
            seat = value
            continue
        if word.startswith("-"):
            raise usage(f"unknown option {word!r}: the only option is --seat NAME")
        positional.append(word)
        index += 1
    wanted = {"hand-off": 1, "handback": 2, "link-pr": 3, "close": 1}[verb]
    if len(positional) != wanted:
        raise usage("hand-off <ITEM> | handback <ITEM> <OUTCOME> | link-pr <ITEM> <owner/repo> <N> | close <ITEM>")
    outcome: str | tuple[str, int] | None = None
    if verb == "handback":
        outcome = positional[1]
        if outcome not in OUTCOMES:
            raise usage("the outcome is exactly one of " + ", ".join(OUTCOMES))
    elif verb == "link-pr":
        if not re.fullmatch(r"[0-9]+", positional[2]):
            raise usage("the pull request number must be decimal digits")
        outcome = (positional[1], int(positional[2]))
    return verb, check_item(positional[0]), outcome, seat or ""


# --- the holder, the database and the ledger ----------------------------------


def load_seat_holder() -> Any:
    spec = importlib.util.spec_from_file_location("toolkit_seat_holder", SEAT_HOLDER)
    if spec is None or spec.loader is None:
        raise ImportError(str(SEAT_HOLDER))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def resolve_holder(item: str, given: str) -> tuple[str, str]:
    """(holder, the seat's bare name) from launcher-pinned state, through the shared resolver."""
    try:
        resolver = load_seat_holder()
        code, words = resolver.resolve(
            os.environ.get("CLEANUP_SEAT", ""), os.environ.get("CLEANUP_ITEMS_REGISTRY", ""), given)
    except Exception:  # noqa: BLE001 - a resolver that does not load or answer is unresolved
        raise Refusal(EXIT_REFUSED, "loop_adapter_holder_unresolved", item, "-", "internal") from None
    if code == 0 and len(words) == 3 and words[0] and words[1]:
        holder, agent, name_only = words
        if name_only == "1":
            sys.stderr.write(f"loop_adapter_holder_name_only {agent}\n")
        return holder, agent
    if code == 3:
        raise Refusal(EXIT_REFUSED, "loop_adapter_seat_conflict", item, *words)
    if code == 4:
        raise Refusal(EXIT_REFUSED, "loop_adapter_no_holder", item)
    if code == 5:
        raise Refusal(EXIT_REFUSED, "loop_adapter_holder_unresolved", item, *words)
    raise Refusal(EXIT_REFUSED, "loop_adapter_holder_unresolved", item, "-", "internal")


def ledger_db(item: str) -> str:
    value = os.environ.get("LEDGER_DB", "")
    if not value or not os.path.isabs(value) or not os.path.isfile(value):
        raise Refusal(EXIT_REFUSED, "loop_adapter_no_ledger", item)
    return value


def version_ok(version: Any, loop_module: Any) -> bool:
    """The vendored ledger is at least 0.7.0 (three integers) and has both loop writers."""
    match = VERSION_RE.fullmatch(version) if type(version) is str else None
    if match is None:
        return False
    if tuple(int(part) for part in match.groups()) < MIN_LEDGER:
        return False
    return all(callable(getattr(loop_module, name, None))
               for name in ("open_hand_off", "link_pull_request"))


class Ledger:
    """The vendored ledger's modules, imported in process."""

    def __init__(self, item: str):
        if sys.path[:1] != [LIB_DIR]:
            sys.path.insert(0, LIB_DIR)
        try:
            import ledger
            from ledger import lease, loop, schema, store
        except Exception:  # noqa: BLE001 - an unreadable ledger is too old
            raise Refusal(EXIT_REFUSED, "loop_adapter_ledger_too_old", item, "unreadable") from None
        version = getattr(ledger, "__version__", None)
        if not version_ok(version, loop):
            raise Refusal(EXIT_REFUSED, "loop_adapter_ledger_too_old", item, version or "unreadable")
        self.version = version
        self.lease = lease
        self.loop = loop
        self.schema = schema
        self.store = store


@contextmanager
def snapshot(lg: Any) -> Iterator[None]:
    """One read transaction, so every read of the pre-check sees one state."""
    conn = lg._conn
    conn.execute("BEGIN")
    try:
        yield
    finally:
        conn.execute("ROLLBACK")


class Admitted:
    """The ledger LG, with CHECK run first inside each write transaction a loop writer opens on it.

    ``ledger.loop.take_item``, ``claim_operation`` and ``finish_operation``
    each do every read and write inside one ``Ledger.transaction()``, under
    its ``BEGIN IMMEDIATE`` write lock. Handed this wrapper in place of the
    ledger, they open that transaction through it, and CHECK reads the item
    on the same connection, under the same lock, before the writer reads or
    writes anything: a state another writer committed after the pre-check is
    seen, and a refusal rolls the whole transaction back, so nothing is
    written. ``ledger.loop.close_item`` opens no transaction: its one append
    goes through ``_append_loop_event``, which this wrapper runs in a
    transaction of its own with CHECK first, before the append's key lookup.
    Inside a transaction this wrapper opened, that door is the ledger's own,
    so CHECK runs once per write transaction, not once per append. Every
    other attribute is the ledger's own.
    """

    def __init__(self, lg: Any, check: Any):
        self._lg = lg
        self._check = check
        self._open = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._lg, name)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lg.transaction():
            self._open = True
            try:
                self._check()
                yield
            finally:
                self._open = False

    def _append_loop_event(self, capability: Any, **kwargs: Any) -> Any:
        if self._open:
            return self._lg._append_loop_event(capability, **kwargs)
        with self.transaction():
            return self._lg._append_loop_event(capability, **kwargs)


class HandedOff(Exception):
    """Under the take's lock: this adapter's hand-off is already open (H10), so nothing is written."""

    def __init__(self, op: str):
        super().__init__(op)
        self.op = op


class ReleaseUnbound(Exception):
    """The release's precondition: the claim is no longer the completed operation's, or a newer hand-off is open."""


class ReleaseHeld(Exception):
    """The release's precondition: the item's status is not the operation's (claimed, naming a holder)."""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


# --- reads --------------------------------------------------------------------


def manage_key(item: str) -> str:
    return f"loop:{item}:managed"


def release_key(item: str, operation_id: str) -> str:
    return f"loop:{item}:build:{operation_id}:release"


def restamp_key(item: str, operation_id: str) -> str:
    """The key of the restamp ``ledger.loop.finish_operation`` writes in the build result's own transaction."""
    return f"loop:{item}:build:{operation_id}:restamp"


# The holder of a claim-bearing event, as ledger.loop reads it (its owner, else its claim).
CLAIM_HOLDER_SQL = ("COALESCE(NULLIF(json_extract(payload, '$.owner'), ''), "
                    "NULLIF(json_extract(payload, '$.claim'), ''))")


def latest_claim_id(conn: Any, item: str, upto: int | None = None) -> int | None:
    """The id of the item's latest claim-bearing event, at or before UPTO when given, else None.

    A claim-bearing event is an ``item.state`` that names a holder: the event
    ``ledger.loop.check_holder`` reads the claim's holder from. Its id is the
    claim's generation: every take, takeover, hand-off and restamp writes a new one.
    """
    sql = f"SELECT id FROM events WHERE item_id = ? AND kind = 'item.state' AND {CLAIM_HOLDER_SQL} IS NOT NULL"
    params: list[Any] = [item]
    if upto is not None:
        sql += " AND id <= ?"
        params.append(upto)
    row = conn.execute(sql + " ORDER BY id DESC LIMIT 1", params).fetchone()
    return None if row is None else int(row[0])


def is_adapter_shape(event: Any) -> bool:
    """A hand-off this adapter writes: version 2, build, the constant controller and seams."""
    payload = event.payload
    return (event.kind == "loop.intent" and event.payload_version == 2
            and payload.get("operation") == "build"
            and payload.get("controller") == CONTROLLER
            and payload.get("seams") == seams())


def live_pass(item: str, events: list[Any]) -> str | None:
    """The id of a ticket pass that may be live on the item, else None."""
    key = re.escape(item)
    record_re = re.compile(rf"ticket-pass/{key}/{PASS_ID_RE}/record")
    claimed_re = re.compile(rf"ticket-pass/{key}/{PASS_ID_RE}/claimed")
    released_re = re.compile(rf"ticket-pass/{key}/{PASS_ID_RE}/released")
    any_pass_re = re.compile(rf"ticket-pass/{key}/{PASS_ID_RE}/[^/]+")
    live: dict[str, None] = {}
    for event in events:
        ikey = event.idempotency_key or ""
        if event.kind == "item.note":
            text = event.payload.get("text")
            text = text if type(text) is str else ""
            if not (ikey.startswith("ticket-pass/") or text.startswith("ticket-pass:")):
                continue
            record = record_re.fullmatch(ikey)
            if record and text.startswith(PASS_V2_PREFIX):
                live[record[1]] = None
                continue
            named = any_pass_re.fullmatch(ikey)
            # A pass record that does not read: live, and with no pass id it never ends.
            live[named[1] if named else f"event-{event.id}"] = None
        elif event.kind == "session.opened":
            claimed = claimed_re.fullmatch(ikey)
            if claimed:
                live[claimed[1]] = None
        elif event.kind == "session.closed":
            released = released_re.fullmatch(ikey)
            if released:
                live.pop(released[1], None)
    return next(iter(live), None)


def holds_live_claim(ledger: Ledger, lg: Any, item: str, holder: str) -> bool:
    try:
        ledger.loop.check_holder(lg._conn, item, holder, "nothing written", live=True)
    except (ledger.lease.ClaimRefused, ledger.schema.ValidationError):
        return False
    return True


def other_live_holder(ledger: Ledger, lg: Any, row: dict[str, Any], item: str, holder: str) -> str | None:
    """Another holder's live claim on the row (an expired one can be taken over), else None."""
    if row["status"] != "claimed":
        return None
    current = row.get("owner") or row.get("claim")
    if not current or current == holder:
        return None
    held = ledger.lease.current_lease(lg._conn, item)
    if held is not None and ledger.lease.is_expired(held["expires_at"]):
        return None
    return current


def open_hand_off(ledger: Ledger, lg: Any, item: str) -> Any:
    try:
        return ledger.loop.open_hand_off(lg, item)
    except ledger.schema.ValidationError:
        raise Refusal(EXIT_REFUSED, "loop_adapter_handoff_open", item, "ambiguous") from None


def operation_id(lg: Any, item: str) -> str | None:
    """build-<N>: the newest build loop.done's id, else the item's (first) loop.managed event's id."""
    done = [event for event in lg.events(item_id=item, kind="loop.done")
            if event.payload.get("operation") == "build"]
    if done:
        return f"build-{done[-1].id}"
    managed = lg.events(item_id=item, kind="loop.managed", limit=1)
    return f"build-{managed[0].id}" if managed else None


# --- writes -------------------------------------------------------------------


def ledger_refusal(ledger: Ledger, item: str, exc: BaseException) -> Refusal:
    """A ledger write's own refusal, by name; nothing was written by that write."""
    if isinstance(exc, ledger.lease.ClaimRefused) and exc.code == "claim_lost":
        return Refusal(EXIT_REFUSED, "loop_adapter_claim_lost", item, detail=str(exc))
    if isinstance(exc, ledger.schema.ValidationError) and str(exc).startswith("loop-hand-off-open:"):
        return Refusal(EXIT_REFUSED, "loop_adapter_handoff_open", item, str(exc).split(":", 1)[1])
    if isinstance(exc, (ledger.lease.ClaimRefused, ledger.schema.ValidationError,
                        ledger.store.IdempotencyConflict)):
        return Refusal(EXIT_REFUSED, "loop_adapter_ledger_refused", item, detail=str(exc))
    return Refusal(EXIT_REFUSED, "loop_adapter_ledger_failed", item, type(exc).__name__, detail=str(exc))


def report(verb: str, item: str, what: str, op: str, holder: str, *extra: str) -> None:
    words = [f"loop-adapter {verb} {item}:", what, f"operation={op}", f"holder={holder}",
             f"controller={CONTROLLER}", f"seams={seams_text()}", *extra]
    sys.stdout.write(" ".join(words) + "\n")


def admit(ledger: Ledger, lg: Any, item: str, holder: str, *, held: bool) -> Any:
    """The hand-off's admission, read on LG's connection in whatever transaction is open there.

    H4 to H7 and H9 refuse by name, and H8 too when HELD. Returns this
    adapter's open hand-off (H10), else None. ``hand_off`` reads it in the
    pre-check's read transaction, and again under the write lock of the take
    and of the intent (``Admitted``).
    """
    row = lg.item(item)
    if row is None:
        raise Refusal(EXIT_REFUSED, "loop_adapter_item_missing", item)
    if row["status"] == "closed":
        raise Refusal(EXIT_REFUSED, "loop_adapter_item_closed", item)
    if row["status"] == "blocked":
        raise Refusal(EXIT_REFUSED, "loop_adapter_item_blocked", item)
    if row.get("spec_version") is None:
        raise Refusal(EXIT_REFUSED, "loop_adapter_item_no_spec", item)
    try:
        events = lg.events(item_id=item)
        spec = next(event for event in reversed(events) if event.kind == "item.spec")
        acceptance = (spec.payload.get("acceptance")
                      if spec.payload.get("version") == row["spec_version"] else None)
    except Exception:  # noqa: BLE001 - unreadable spec or acceptance fails closed
        acceptance = None
    if not isinstance(acceptance, str) or not acceptance.strip():
        raise Refusal(EXIT_REFUSED, "loop_adapter_item_no_acceptance", item)
    managed = any(event.kind == "loop.managed" for event in events)
    has_pr = any(event.kind == "item.linked" and event.payload.get("rel") == "pr"
                 for event in events)
    if has_pr and not managed:
        raise Refusal(EXIT_REFUSED, "loop_adapter_item_has_pr", item)
    current = open_hand_off(ledger, lg, item)
    if current is not None:
        if is_adapter_shape(current) and holds_live_claim(ledger, lg, item, holder):
            return current
        raise Refusal(EXIT_REFUSED, "loop_adapter_handoff_open", item, current.payload.get("operation_id", "-"))
    if held:
        other = other_live_holder(ledger, lg, row, item, holder)
        if other is not None:
            raise Refusal(EXIT_REFUSED, "loop_adapter_row_held", item, other)
    return None


def hand_off(ledger: Ledger, db: str, item: str, holder: str, agent: str) -> int:
    tail = (f"db={db}", f"cli={LEDGER_CLI}")
    with ledger.store.open_ledger(db, create=False) as lg:
        with snapshot(lg):
            current = admit(ledger, lg, item, holder, held=True)
        if current is not None:
            report("hand-off", item, "no-op", current.payload.get("operation_id", "-"), holder, *tail)
            return EXIT_OK

        def at_take() -> None:
            again = admit(ledger, lg, item, holder, held=False)
            if again is not None:
                raise HandedOff(again.payload.get("operation_id", "-"))

        try:
            ledger.loop.take_item(Admitted(lg, at_take), item, holder, idempotency_key=manage_key(item),
                                  claim_key=f"loop:{item}:take:{uuid.uuid4().hex}",
                                  actor=agent, harness=HARNESS)
        except HandedOff as already:
            report("hand-off", item, "no-op", already.op, holder, *tail)
            return EXIT_OK
        except Refusal:
            raise
        except Exception as exc:  # noqa: BLE001 - every ledger refusal is named
            raise ledger_refusal(ledger, item, exc) from None
        op = operation_id(lg, item)
        if op is None:
            raise Refusal(EXIT_REFUSED, "loop_adapter_ledger_refused", item,
                          detail="no loop.managed event after the take")

        def at_intent() -> None:
            again = admit(ledger, lg, item, holder, held=False)
            if again is not None:
                raise Refusal(EXIT_REFUSED, "loop_adapter_handoff_open", item,
                              again.payload.get("operation_id", "-"))

        try:
            ledger.loop.claim_operation(Admitted(lg, at_intent), item, "build", op, holder=holder, hand_off=True,
                                        controller=CONTROLLER, seams=seams(),
                                        actor=agent, harness=HARNESS)
        except Refusal:
            raise
        except Exception as exc:  # noqa: BLE001 - every ledger refusal is named
            raise ledger_refusal(ledger, item, exc) from None
    report("hand-off", item, "written=take,hand-off", op, holder, *tail)
    return EXIT_OK


def admit_no_pass(lg: Any, item: str) -> None:
    """Read live-pass admission on the writing connection, in its current transaction."""
    pass_id = live_pass(item, lg.events(item_id=item))
    if pass_id is not None:
        raise Refusal(EXIT_REFUSED, "loop_adapter_pass_live", item, pass_id)


def write_release(ledger: Ledger, lg: Any, item: str, op: str, done_id: int, holder: str,
                  agent: str | None) -> str | None:
    """The release, bound to the completed operation; the holder the row names when it is not written, else None.

    DONE_ID is the operation's build ``loop.done``. In the release's own
    precondition, first no ticket pass is live; then the item's status is
    still the one the operation leaves,
    claimed and naming a holder (else ``ReleaseHeld``, which the caller refuses
    by name); the caller holds the item's live claim; that claim is still
    the generation the ``loop.done``'s transaction left (its restamp, at the
    next event id, else the latest claim before the ``loop.done``), so no
    claim of anyone's has landed since; and no newer hand-off is open.
    """

    def bound_to_operation(conn: Any) -> None:
        admit_no_pass(lg, item)
        restamp = conn.execute("SELECT id FROM events WHERE idempotency_key = ?",
                               (restamp_key(item, op),)).fetchone()
        upto = done_id + 1 if restamp is not None and int(restamp[0]) == done_id + 1 else done_id
        row = conn.execute("SELECT status, owner, claim FROM v_items WHERE item_id = ?", (item,)).fetchone()
        if row is None or row["status"] != "claimed" or not (row["owner"] or row["claim"]):
            raise ReleaseHeld(str(row["status"]) if row is not None else "-")
        ledger.loop.check_holder(conn, item, holder, "release not written", live=True)
        if latest_claim_id(conn, item) != latest_claim_id(conn, item, upto):
            raise ReleaseUnbound("the claim moved after the operation finished")
        if ledger.loop.open_hand_off(lg, item) is not None:
            raise ReleaseUnbound("a newer hand-off is open")

    try:
        lg.append(kind="item.state", payload={"status": "open"}, item_id=item,
                  idempotency_key=release_key(item, op), precondition=bound_to_operation,
                  actor=agent, harness=HARNESS)
    except (ledger.lease.ClaimRefused, ReleaseUnbound):
        row = lg.item(item) or {}
        return row.get("owner") or row.get("claim") or "-"
    return None


def handback(ledger: Ledger, db: str, item: str, outcome: str, holder: str, agent: str) -> int:
    with ledger.store.open_ledger(db, create=False) as lg:
        with snapshot(lg):
            if lg.item(item) is None:
                raise Refusal(EXIT_REFUSED, "loop_adapter_item_missing", item)
            events = lg.events(item_id=item)
            current = open_hand_off(ledger, lg, item)
            release = None
            if current is not None:
                op = current.payload.get("operation_id", "-")
                if not is_adapter_shape(current):
                    raise Refusal(EXIT_REFUSED, "loop_adapter_handoff_open", item, op)
                finish = True
                done_id = 0
            else:
                done = [event for event in events if event.kind == "loop.done"
                        and event.payload.get("operation") == "build"]
                last = done[-1] if done else None
                intent = None
                if last is not None:
                    intent = next((event for event in events
                                   if event.id == last.payload.get("intent_event_id")), None)
                if (last is None or intent is None or not is_adapter_shape(intent)
                        or intent.payload.get("operation_id") != last.payload.get("operation_id")
                        or last.payload.get("outcome") != outcome):
                    raise Refusal(EXIT_REFUSED, "loop_adapter_no_handoff", item)
                op = last.payload["operation_id"]
                if outcome not in RELEASING:
                    report("handback", item, "no-op", op, holder, f"outcome={outcome}")
                    return EXIT_OK
                finish = False
                done_id = last.id
                release = lg.event_by_key(release_key(item, op))
            # A stored key bypasses admission only: the writer must still validate it.
            if release is None:
                admit_no_pass(lg, item)
                if not holds_live_claim(ledger, lg, item, holder):
                    raise Refusal(EXIT_REFUSED, "loop_adapter_claim_lost", item)
        written = []
        if finish:
            try:
                finished = ledger.loop.finish_operation(Admitted(lg, lambda: admit_no_pass(lg, item)),
                                                        item, "build", op, outcome=outcome, holder=holder,
                                                        actor=agent, harness=HARNESS)
            except Refusal:
                raise
            except Exception as exc:  # noqa: BLE001 - every ledger refusal is named
                raise ledger_refusal(ledger, item, exc) from None
            done_id = finished.id
            written.append("done")
        extra = [f"outcome={outcome}"]
        if outcome in RELEASING:
            try:
                # Preserve the original actor on an immutable retry, including a successor's no-op.
                moved = write_release(ledger, lg, item, op, done_id, holder,
                                      release.actor if release is not None else agent)
            except ReleaseHeld as held:
                done = f"written={','.join(written)}; " if written else ""
                raise Refusal(EXIT_REFUSED, "loop_adapter_item_moved", item, held.status,
                              detail=done + "release not written") from None
            except Refusal as refusal:
                done = f"written={','.join(written)}; " if written else ""
                refusal.detail = done + "release not written"
                raise
            except Exception as exc:  # noqa: BLE001 - every ledger refusal is named
                raise ledger_refusal(ledger, item, exc) from None
            if moved is None:
                if release is None:
                    written.append("release")
            else:
                extra.append(f"release=skipped:{moved}")
    report("handback", item, "written=" + ",".join(written) if written else "no-op", op, holder, *extra)
    return EXIT_OK


def link_pr(ledger: Ledger, db: str, item: str, repo: str, number: int, holder: str, agent: str) -> int:
    with ledger.store.open_ledger(db, create=False) as lg:
        try:
            linked = ledger.loop.link_pull_request(lg, item, holder, repo, number, actor=agent, harness=HARNESS)
        except Exception as exc:
            raise ledger_refusal(ledger, item, exc) from None
    what = "written=pr-link" if linked.created else "no-op"
    print(f"loop-adapter link-pr {item}: {what} holder={holder} "
          f"target={linked.event.payload['target']} created={str(linked.created).lower()}")
    return EXIT_OK


# The reserved link writer's canonical URL, not a short PR name or caller input.
PR_URL_RE = re.compile(r"https://github\.com/([a-z0-9_.-]+/[a-z0-9_.-]+)/pull/([1-9][0-9]*)")
SHA_RE = re.compile(r"[0-9a-fA-F]{40}")


def merged_head(item: str, target: str) -> str:
    """One live read, outside every ledger transaction; unreadable always refuses."""
    state = "unreadable"
    try:
        answer = subprocess.run(
            ["gh", "pr", "view", target, "--json", "state,headRefOid,mergeCommit"],
            capture_output=True, text=True, timeout=30, check=False)
        if answer.returncode == 0:
            value = json.loads(answer.stdout)
            if isinstance(value, dict):
                state = value.get("state", "unreadable")
                head = value.get("headRefOid")
                commit = value.get("mergeCommit")
                if (state == "MERGED" and isinstance(head, str) and SHA_RE.fullmatch(head)
                        and isinstance(commit, dict) and isinstance(commit.get("oid"), str)
                        and SHA_RE.fullmatch(commit["oid"])):
                    return head
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    raise Refusal(EXIT_REFUSED, "loop_adapter_close_not_merged", item, state)


def merge_record(item: str, events: list[Any], key: str, target: str, head: str) -> Any:
    """Read the merge command's exact ordered pair; malformed is never absent."""
    fields = {"key": key, "pr": target, "head": head}
    state = "absent"
    done = None
    for event in events:
        if (event.kind not in ("review.merge-intent", "review.merge-done")
                or event.payload.get("key") != key):
            continue
        if event.payload_version != 1 or event.payload != fields:
            state = "invalid"
            break
        if event.kind == "review.merge-intent" and state == "absent":
            state = "started"
        elif event.kind == "review.merge-done" and state == "started":
            state, done = "finished", event
        else:
            state = "invalid"
            break
    if state not in ("absent", "finished"):
        raise Refusal(EXIT_REFUSED, "loop_adapter_merge_unreconciled", item, key,
                      detail="run review-gate recover")
    return done


def record_word(done: Any) -> str:
    """``record=``: the id after ``review.merge-done:`` in the stored merge result's source, else ``none``."""
    source = done.payload.get("source")
    if isinstance(source, str) and source.startswith("review.merge-done:"):
        return source.removeprefix("review.merge-done:")
    return "none"


def close_admission(ledger: Ledger, lg: Any, item: str, target: str, head: str, key: str) -> tuple[Any, Any, Any]:
    """The close's admission, read on LG's connection in whatever transaction is open there.

    Returns the open hand-off (this adapter's shape, else None), the finished
    review merge record at KEY (else None) and the state of ``merge-<HEAD>``.
    Refuses ``loop_adapter_handoff_open`` for an open hand-off of another
    shape, or two; ``loop_adapter_merge_unreconciled`` for a started or
    malformed record; ``loop_adapter_merge_intent_foreign`` for another
    unfinished merge operation, or an intent at ``merge-<HEAD>`` this adapter
    did not write with exactly its payload. ``close`` reads it once after the
    GitHub answer, then again first inside each of its four writes'
    transactions (``Admitted``).
    """
    op = f"merge-{head}"
    events = lg.events(item_id=item)
    current = open_hand_off(ledger, lg, item)
    if current is not None and not is_adapter_shape(current):
        raise Refusal(EXIT_REFUSED, "loop_adapter_handoff_open", item,
                      current.payload.get("operation_id", "-"))
    record = merge_record(item, events, key, target, head)
    finished_ids = {event.payload["operation_id"] for event in events
                    if event.kind == "loop.done" and event.payload.get("operation") == "merge"}
    for event in events:
        if (event.kind == "loop.intent" and event.payload.get("operation") == "merge"
                and event.payload["operation_id"] != op
                and event.payload["operation_id"] not in finished_ids):
            raise Refusal(EXIT_REFUSED, "loop_adapter_merge_intent_foreign", item,
                          event.payload["operation_id"])
    operation = ledger.loop.operation_state(lg, item, "merge", op)
    # A matching id alone must not adopt another writer's payload.
    if (operation.intent is not None and
            (operation.intent.harness != HARNESS or operation.intent.payload !=
             {"operation": "merge", "operation_id": op, "target": target, "head": head})):
        raise Refusal(EXIT_REFUSED, "loop_adapter_merge_intent_foreign", item, op)
    return current, record, operation


def close(ledger: Ledger, db: str, item: str, holder: str, agent: str) -> int:
    with ledger.store.open_ledger(db, create=False) as lg:
        with snapshot(lg):
            events = lg.events(item_id=item)
            if not any(event.kind == "loop.managed" for event in events):
                raise Refusal(EXIT_REFUSED, "loop_adapter_not_managed", item)
            closed = next((event for event in events if event.kind == "loop.closed"), None)
            if closed is not None:
                done = next(event for event in events if event.id == closed.payload["merge_done_event_id"])
                print(f"loop-adapter close {item}: no-op holder={holder} "
                      f"head={done.payload.get('head', '-')} record={record_word(done)}")
                return EXIT_OK
            keyed_close = lg.event_by_key(f"loop:{item}:closed")
            if keyed_close is not None:
                raise Refusal(EXIT_REFUSED, "loop_adapter_ledger_refused", item,
                              detail="close key holds a foreign event")
            links = [event for event in events
                     if event.kind == "item.linked" and event.payload.get("rel") == "pr"]
            if not links:
                raise Refusal(EXIT_REFUSED, "loop_adapter_close_no_pr", item)
            target = links[0].payload.get("target")
            match = PR_URL_RE.fullmatch(target) if isinstance(target, str) else None
            if (len(links) != 1 or match is None or len(match[1]) > 200
                    or int(match[2]) > 2**63 - 1):
                raise Refusal(EXIT_REFUSED, "loop_adapter_close_pr_invalid", item)
            # Early refusal only: the hand-off write 1 finishes is the one read after the GitHub answer.
            early = open_hand_off(ledger, lg, item)
            if early is not None and not is_adapter_shape(early):
                raise Refusal(EXIT_REFUSED, "loop_adapter_handoff_open", item,
                              early.payload.get("operation_id", "-"))
        # Never wrap this call in snapshot: GitHub is the proof, not a write-ahead.
        head = merged_head(item, target)
        op = f"merge-{head}"
        key = f"merge:{match[1]}#{match[2]}:{head}"
        with snapshot(lg):
            current, record, operation = close_admission(ledger, lg, item, target, head, key)

        def admitted(hand_off: Any, *, bind_record: bool = False) -> Admitted:
            """LG with the close's admission read again first inside the write's own transaction."""

            def check() -> None:
                found, now, _ = close_admission(ledger, lg, item, target, head, key)
                if (found.id if found is not None else None) != (hand_off.id if hand_off is not None else None):
                    named = found if found is not None else hand_off
                    raise Refusal(EXIT_REFUSED, "loop_adapter_handoff_open", item,
                                  named.payload.get("operation_id", "-"),
                                  detail="the open hand-off changed after the pre-check; rerun close")
                if bind_record and (now.id if now is not None else None) != (record.id if record is not None else None):
                    raise Refusal(EXIT_REFUSED, "loop_adapter_merge_unreconciled", item, key,
                                  detail="the review merge record changed after the pre-check; rerun close")

            return Admitted(lg, check)

        written = []
        try:
            if current is not None:
                ledger.loop.finish_operation(
                    admitted(current), item, "build", current.payload["operation_id"], outcome="merged",
                    holder=holder, actor=agent, harness=HARNESS)
                written.append("build")
            if operation.state == "absent":
                ledger.loop.claim_operation(
                    admitted(None), item, "merge", op, target=target, head=head,
                    holder=holder, actor=agent, harness=HARNESS)
                written.append("merge-intent")
            if operation.done is None:
                source = f"review.merge-done:{record.id}" if record is not None else "github"
                done = ledger.loop.finish_operation(
                    admitted(None, bind_record=True), item, "merge", op, target=target, head=head,
                    outcome="merged", source=source, holder=holder, actor=agent, harness=HARNESS)
                written.append("merge-result")
            else:
                done = operation.done
            # Always the reserved writer: it writes an empty key, returns the identical close and refuses the rest.
            ledger.loop.close_item(
                admitted(None), item, done.id, idempotency_key=f"loop:{item}:closed",
                holder=holder, actor=agent, harness=HARNESS)
            written.append("closed")
        except Refusal:
            raise
        except Exception as exc:  # noqa: BLE001 - every ledger refusal is named
            raise ledger_refusal(ledger, item, exc) from None
    print(f"loop-adapter close {item}: written={','.join(written)} holder={holder} head={head} "
          f"record={record_word(done)}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        verb, item, outcome, given = parse_args(args)
        holder, agent = resolve_holder(item, given)
        db = ledger_db(item)
        ledger = Ledger(item)
        try:
            if verb == "hand-off":
                return hand_off(ledger, db, item, holder, agent)
            if verb == "link-pr":
                repo, number = outcome
                return link_pr(ledger, db, item, repo, number, holder, agent)
            if verb == "close":
                return close(ledger, db, item, holder, agent)
            return handback(ledger, db, item, str(outcome), holder, agent)
        except Refusal:
            raise
        except Exception as exc:  # noqa: BLE001 - a ledger that cannot be opened or read
            raise Refusal(EXIT_REFUSED, "loop_adapter_ledger_failed", item, type(exc).__name__,
                          detail=str(exc)) from None
    except Refusal as refusal:
        sys.stderr.write(refusal.line() + "\n")
        return refusal.code


if __name__ == "__main__":
    raise SystemExit(main())
