#!/usr/bin/env python3
"""row-item: the one helper every ledger-sync write goes through.

Usage (``scripts/row-item.sh`` execs this file):

    row-item.sh ensure <ID> --title T --source <rel>#<ID>|row:<ID> [--parent P] [--initiative I] [--check]
    row-item.sh file <ID> --title T --body-file F --size S|M|L --merge-class MC-n [--new] [--acceptance A] [--parent P] [--initiative I]
    row-item.sh claim <ID> --seat LABEL [--ttl S] [--check]
    row-item.sh renew <ID> --seat LABEL [--ttl S]
    row-item.sh release <ID> --from LABEL --to LABEL
    row-item.sh link-pr <ID> <url>
    row-item.sh link-branch <ID> <branch>
    row-item.sh link-session <ID> <uuid>
    row-item.sh note <ID> --key K <text>
    row-item.sh decisions <ID> --value V [--check]
    row-item.sh close <ID> [--pr URL] --why TEXT
    row-item.sh block <ID> --by ID-or-ask [--why TEXT]
    row-item.sh unblock <ID> --by VALUE
    row-item.sh row-lines <ID> --out FILE
    row-item.sh builder <ID> --round N (--envelope PATH | --built-by MODEL --harness-label H)
    row-item.sh decisions-none <ID>
    row-item.sh facts <ID> --pr URL

Every verb also takes ``--harness H --agent A`` (both required) and
``--db PATH`` (else a non-empty ``LEDGER_DB``). Options take ``--name value``
or ``--name=value``; ``--`` ends the options.

What it does. Each verb resolves ``<ID>`` to its item (``rm-<ID>`` when that
legacy item exists, else ``<ID>``), reads the item, decides in Python on the
parsed JSON, and writes. Reads and ordinary writes use the ledger CLI
(``scripts/ledger``) in a subprocess, with an argv list and attribution in
that subprocess's environment only. PR admission alone uses row_pr_link.py
in an isolated child: its pinned review-gate lookup and append precondition
share the ledger transaction; another item refuses pr_item_link_conflict.

Primitives. Mint with ``ledger new``; write everything else as
``ledger append-many`` batches. The helper never calls ``ledger claim``,
``state``, ``note`` or ``link``. Reads are ``query --item`` (status,
holder, revision), ``export-item`` (every event with its payload and
idempotency key, unbounded) and ``card`` (only for the footer it prints).

The read. ``query --item``, then ``export-item``, then ``query --item``
again; the export is used only when both revisions agree (ephemeral events
decay out of the export, so its newest id is never compared with the
revision). Unequal twice is ``row_item_stale_revision`` (exit 4).

Safe to repeat. Every write carries an idempotency key. Before sending,
each wanted event whose key the export already holds with the same kind and
payload is dropped, whatever its attribution; a stored key with other
content is ``row_item_key_conflict`` (exit 3). A repeat therefore writes
zero events. Every write that depends on the read carries
``--expect-revision``; a stale refusal or a ``conflict`` is re-decided once
from a fresh read, then refused (exit 4 or 3). Loop management is
recognised only from the read (a ``loop.managed`` event), never from a
refusal message.

``unblock --by VALUE`` matches any nonempty UTF-8 string. An empty or
invalid value refuses ``row_item_bad_label by`` before reading (2). A closed
item refuses ``row_item_closed`` (3). A loop-held item reports
``row_item_loop_held <item>``, any other managed item
``row_item_loop_managed <item> loop-unblock``. Otherwise a non-blocked
item is a plain no-op; a blocked item missing VALUE reports
``row_item_not_a_blocker <item>``. None of these paths writes.

Remove every exact match (no normalization or wildcards), preserving
order and any current owner and claim. Like ``block``, inherit the last
explicit list across bare blocked states. A non-blocked state without a
list resets it. Write the remaining list, staying blocked while nonempty.
An empty list opens the item unless this blocked run began without a list
(including creation as blocked): then stay blocked and report
``row_item_hold_kept <item>``. Findings exit 0. Inbound ``blocks`` links
are independent and can still keep an open item unready.

``--check`` (``claim``, ``ensure`` and ``decisions`` only; a bare flag, refused
by name on any other verb). The verb runs its read and its decision exactly as
without the flag (the same decide function: ``decide_lease``,
``decide_decisions``), prints the same refusal or finding line
and token, exits with the same code, and writes nothing: it never sends
``new`` or ``append-many``, never runs the test hook, and opens the ledger
through its read-only open (``open_ledger_readonly``), so an absent database
is never created (``claim`` and ``decisions`` report ``row_item_not_found``;
``ensure`` would mint). The read-only open is the only open: when it fails the verb refuses
``row_item_read_failed``, and nothing falls back to a writable open. SQLite
may leave its own empty ``-wal`` and ``-shm`` files beside a WAL database it
was asked to read; the database bytes and the ledger's events never change.
On exit 0 stdout is one line, ``row-item <verb> <item>: check would-write=<N>``
(the writes the real verb would send, a mint counting one) or
``row-item <verb> <item>: check no-op``; a finding is still its one stderr
line. There is no card footer. A database that still needs a schema
migration is ``row_item_read_failed`` under ``--check`` (the real verb
would migrate it), and a source another item already holds is not seen
(``ensure`` reports the mint it would try).

Source locator. ``ensure --source`` is the ``also at`` note's locator, and the
roadmap importer matches that note by exact text. So it takes two forms only.
The first is ``<rel>#<ID>``, cut at the last ``#``: ``<rel>`` a relative POSIX path ending
in ``.md``, as the importer writes it (for example ``roadmaps/f.md``; no
leading ``/``, no empty, ``.`` or ``..`` segment, no colon, no leading
whitespace, no control character; interior whitespace, a backslash and a ``#``
in a file name are kept) and ``<ID>`` the
same id as the positional one. The second is ``row:<ID>``, the literal text
``row``, one colon and the positional id, with nothing before or after: the
form ``scripts/launch-seat.sh`` passes. For it a new item is minted with ledger
source ``row:<ID>`` (kept in its ``item.created``), and no ``also at`` note is
written, on a new or an existing item: the importer adopts a ``row:``-minted
item for its roadmap ticket only while it has no ``also at`` note or one names
that ticket's ``<rel>#<ID>``, so an ``also at row:<ID>`` note would make a
launch-minted row read as not its own ticket. A ``<rel>#<ID>`` source writes its
``also at`` note once. The
grammar is ``skills/_lib/ledger_import/locator.py``, shared with the importer.
Anything else, another id, a ``ROW:`` or other-case prefix or a ``rel:line@sha``
spec locator included, is ``row_item_bad_label source`` (exit 2, nothing read
or written); nothing is normalized.

Filing. ``file`` is how a new ticket is born in the ledger. One call runs
``ensure <ID> --source row:<ID>`` (its refusals, ``rm-<ID>`` reuse, the mint,
the ``--parent`` and ``--initiative`` links and the parent's ``sub-row``
note; a ``row:`` source writes no ``also at`` note), then the spec. Grammar,
all checked before any read: the id as ``ensure`` takes it; ``--title`` and
``--acceptance`` one line of text; ``--size`` exactly ``S``, ``M`` or ``L``;
``--merge-class`` exactly ``MC-0`` to ``MC-3``; ``--body-file`` a regular
file opened with ``O_NOFOLLOW`` (a symlink as its last component is
refused), 1 to ``MAX_BODY`` bytes of strict UTF-8, no NUL, not only
whitespace, read once and kept byte for byte. The title, the body and the
acceptance must also pass the ledger's item-text rule for ``item.spec``
(``item_text_control_character``): no code point it refuses, a CR included,
so a body file with CRLF line endings is refused. A bad value is
``row_item_bad_label <field>`` (exit 2), a missing option ``row_item_usage``,
a missing parent or initiative ``row_item_parent_missing`` (exit 3), an id
whose item (``rm-<ID>``, else ``<ID>``) is closed ``row_item_closed`` (exit 3,
read before ``ensure`` runs: a follow-up takes a new id); none
writes anything. After ``ensure`` the item is read again, and that read is the
spec decision's only input. A closed status in it is ``row_item_closed``
(exit 3: a close that landed after the first read), before any spec write.
The spec is compared field by field (title, body, acceptance, size, merge
class) with the item's current ``item.spec`` in that read: equal writes
nothing, whichever source wrote it. Otherwise ``ledger spec set`` (the one
writer of ``item.spec``) writes the next version with ``--source=row:<ID>``
and ``--expect-revision`` set to that read's revision, the body passed as an
argument so no newline is translated. ``spec set`` checks the revision inside
its write transaction, before its own unchanged compare, so any event that
landed on the item after the read (an import of the same content from another
source, a close, another ``file``) is refused as ``stale_revision`` and
nothing is written. A stale refusal is re-decided once from a fresh read
(closed status, field compare, new revision); the old revision is never sent
again. A second stale refusal is ``row_item_stale_revision`` (exit 4), and
the spec step has written nothing. So two concurrent calls with one body
write one version (the second call's fresh read finds it equal and reports
that read's revision), and two different bodies write one version each. Any
other ``spec set`` failure after the mint is ``row_item_ledger_failed``
(exit 2, nothing on stdout), never success; a rerun finishes the call, since
every earlier step is then a no-op, and it reads the revision afresh.

Row lines. ``row-lines`` renders the row-lines file ``scripts/roll-dispatch.sh
--item`` dispatches from, out of the item's current spec. It writes nothing to
the ledger: it opens it through ``--check``'s read-only open, at the path
``ledger.paths.resolve_db_path`` gives (an absent database is
``row_item_not_found`` and is never created), resolves the id as
every verb does (an absent item is ``row_item_not_found``), and runs the read
above. The current spec is the newest ``item.spec`` event in that export, the
one ``file`` compares with. None is ``row_item_no_spec`` (exit 3). A spec the
file cannot carry is ``row_item_spec_unreadable <item> <field>`` (exit 3):
``version`` not an integer of at least 1; ``title`` not one non-blank line;
``body_md`` blank or not text; ``acceptance`` present but blank or not text;
``size`` not ``S``, ``M`` or ``L``; ``merge_class`` not ``MC-0`` to ``MC-4``.
``--out`` is checked before any read: empty, a last component that is empty,
``.`` or ``..``, an existing path that is not a regular file (a symlink, a
directory, a FIFO; never followed), or any file in the ledger's directory is
``row_item_bad_label out``. The ledger's directory is the parent of the
database path as the ledger resolves it (``resolve_db_path``, the same path
the read then opens; a warning it raises is not printed). Directories are
compared, never names: ``--out``'s directory, exactly as given (never
normalised, so the system walks it as the write does), is opened and its
device and inode compared with the ledger directory's. So the database, its
side files, any other file there and a name not created yet are all refused,
whatever the spelling. A directory that cannot be opened is
``row_item_out_unwritable``. A database path the resolver refuses, or whose
directory is absent, leaves the refusal to the read, by its own name. The
file is written whole, through the directory opened and checked again at the
write: a new file in it, then a rename over ``--out``'s name, both by that
descriptor, so a reader sees the old file or the new one and a directory
swapped in after the check is never written. With no ledger directory to
compare at the write, it is ``row_item_bad_label out`` and nothing is
written. A write or rename that fails is ``row_item_out_unwritable`` (exit 2)
and leaves no file. Its grammar, UTF-8, nothing added beyond this and nothing
rewritten::

    Ledger item <item> spec version <N>
    <blank>
    <title>
    <blank>
    Size: <size>
    Merge class: <merge_class>
    <blank>
    <body_md, byte for byte, then one newline when it does not end in one>
    [<blank>
     Acceptance: <acceptance, then one newline when it does not end in one>]

``<item>`` is the resolved item (``rm-<ID>`` for a legacy one) and ``<N>`` the
rendered spec's version; the acceptance part is there only when the spec has
one. On exit 0 stdout is one line, ``row-item row-lines <item>: spec version
<N>``, and there is no card footer. It takes no ``--check``.

Decisions. The ledger, never a markdown decision line, holds proposals and
receipts. ``decisions-propose <ID> --value V --head H`` writes
``item.note {"text": "DECISIONS: " + V}`` under
``row-item:decisions-proposed:<enc(item)>:<H>``. H is exactly 40 lowercase hex.
A proposal is write-once per item/head: agreeing retries are no-ops; any other
value is ``row_item_decisions_proposal_terminal`` (exit 3). It takes ``--check``.

``decisions <ID> --value V --pr owner/repo#N --receipts DIR --head S`` writes
the receipt under ``row-item:decisions:<enc(item)>``. With no stored receipt,
it runs the fixed adjacent ``review_receipts.py reviewed-head`` reader itself,
checks its merged head against S and PR identity against ``--pr``, and copies
the proposal at its approved head verbatim, never V. Reader none is
``row_item_decisions_unbound`` (exit 3); other failures, timeouts or malformed
answers are ``row_item_decisions_reviewed_head_failed`` (exit 2). Only that
none answer falls through to the ledger: the merge entry's pending note on the
pull request's item plus its matching ``review.merge-done`` record give the
approved head (the key's head for a direct merge, the note's ``approved=`` for
an unrelated-update or carry merge). No note, a bad note or a missing or
mismatched merge-done record stay ``row_item_decisions_unbound``; a ledger
read that fails is ``row_item_decisions_ledger_reader_failed`` (exit 2).
Missing, malformed or disagreeing proposals refuse; no latest/merged-head/
markdown fallback exists. A stale-revision retry reuses the one reader answer.

V is one line, at most 100000 UTF-8 bytes (``DECISIONS_MAX_BYTES``), with
nothing normalized. Proposals and PR-bound receipts take these two forms::

    D<n>: <text> — <text>[ · D<n>: <text> — <text>]... — <owner>/<repo>#<n>
    none — no material decision this build (builder-attested, transcribed YYYY-MM-DD)

An R-PR value's final pointer must equal ``--pr`` byte for byte. R-PR or
builder-empty needs all three PR/store/head options; partial sets refuse
``row_item_decisions_needs_pr`` (exit 2), before any read.
In the first, each record is one the writeback's ``decision_value`` keeps:
``D[0-9]+: .+ — .+``, or its ``because`` reshape, which keeps the whitespace the
builder wrote around the dash (any whitespace character, a tab or a no-break
space included), so the record shape checked is ``D<n>: <text><ws>—<ws><text>``
with ``<ws>`` one whitespace character (``DECISION_RECORD_RE``). Records are
joined by `` · ``,
and the value's final pointer is `` — <owner>/<repo>#<n>``: owner and repository in GitHub's
characters, ``<n>`` a positive integer with no leading zero. The records are
not split apart: a record's own text may hold `` · `` (``decision_value`` keeps
``D1: chose A · B — reversible`` as one record), and every `` · ``-joined run
of records is itself one string of the record shape, so the part before the
pointer is checked as one match of it. That is exactly the set of record
parts ``decision_value`` can build. The byte bound is the one the
writeback applies before it calls this verb (it owes a longer value by name
instead), and it keeps ``--value=V`` inside one argv string on Linux (128 KiB);
the ledger's ``item.note`` text has no bound of its own. The attested form is
exact, its date a real calendar date in ASCII digits. Anything else (another
case, a leading or trailing space, a bullet, a fence, a missing part, a
``repo#<n>`` pointer with no owner) is ``row_item_bad_label value`` (exit 2),
before any read. Against the receipt the item already holds: none is a write;
the same ``V`` is a no-op; two attested-empty values that differ only in their
date are a no-op that keeps the stored date; any other difference, a stored
payload of another shape included, is ``row_item_decisions_terminal <item>``
(exit 3) and writes nothing. A receipt is never replaced. A write that meets a
stale revision or a conflict is re-decided once from a fresh read, so a second
writer that landed first is judged as the stored receipt. It takes
``--check``.

Bare ``decisions <ID> --value V`` with none of those three options takes only
PR-less session records or orchestrator-empty::

    D<n>: <text> — <text>[ · D<n>: <text> — <text>]... — <sot-file>.md § Session #<N>
    none — no material decision this execution (orchestrator-attested at the #<N> stamp, transcribed YYYY-MM-DD)

The file name has no slash; N is ``[1-9][0-9]{0,5}``. Record text before the
final pointer is free, including earlier pointer-shaped text. A PR-linked item
refuses ``row_item_decisions_pr_bound`` (exit 3) when no receipt exists.
Orchestrator-empty retries agree only on date-only changes at the same stamp.

``decisions-show <ID> [--head H]`` opens the ledger read-only, takes no value
or ``--check``, and prints exactly ``DECISIONS: <value>`` plus newline, no
footer. With H it reads only that proposal; without H only the receipt.
Absent receipt/proposal is exit 1 ``row_item_decisions_none`` /
``row_item_decisions_unreviewed``; an absent receipt with a row-local
``decisions-waiver`` note is ``row_item_decisions_waived`` (exit 1).
Malformed payloads are ``row_item_decisions_malformed`` (exit 3); unreadable
ledgers are ``row_item_read_failed`` (exit 2). All verbs resolve rm-ID first.
Proposals written after merge are never a repair for missing review binding.

Shape facts. A row's builder identity and its decision facts live on its
item, never in a pull request body; ``scripts/roll-land.sh`` reads them with
``facts`` before it flips a pull request ready. They carry no authority: anyone
who can run the ledger CLI can write a note under any key, so they are
presence and shape only, and nothing decides on the model or source they name.

``builder <ID> --round N (--envelope PATH | --built-by MODEL --harness-label H)``
writes one ``item.note`` under the key
``row-item:builder:<enc(item)>:r<N>:<enc(model)>`` with the text::

    built-by: harness=<H> model=<M> requested=<R> source=<S> round=<N>

``N`` is a positive integer with no leading zero (at most nine digits). With
``--envelope`` the file must be a ``lane-result/v1`` envelope
(``scripts/lane_result.py``); ``M`` is its ``served_model`` and ``R`` its
``requested_model``, both verbatim, ``H`` is the canonical envelope-source
harness label and ``S`` is ``envelope``. Without it the seat passes ``--built-by M`` and
``--harness-label H``; ``R`` is ``-`` and ``S`` is ``seat``. A model id is
``[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,199}`` and ``H`` is a label. The two forms
do not mix (``row_item_usage``). An envelope that cannot be read as one JSON
object of at most 1000000 bytes from a regular file is
``row_item_envelope_unreadable``; one whose ``schema`` is not
``lane-result/v1`` is ``row_item_envelope_not_lane_result``; one with no
non-empty string ``served_model`` is ``row_item_envelope_no_served_model``;
a ``served_model`` or ``requested_model`` outside the model grammar is
``row_item_bad_label served_model`` or ``requested_model`` (all exit 2, before
any read). The key carries the model, so a round redone with another model is
a second fact and a round redone with the same model and text writes nothing;
the same key with other text is ``row_item_key_conflict``.

``decisions-none <ID>`` writes one ``item.note`` under the key
``row-item:decisions-none:<enc(item)>`` whose text is the attested-empty form
of ``decisions`` (``none — no material decision this build (builder-attested,
transcribed YYYY-MM-DD)``, today's UTC date). A stored note under that key in
the attested-empty form, of any date, is the same fact (``decisions_agree``),
so a repeat on a later day writes nothing; any other stored note under the key
is ``row_item_key_conflict``.

``facts <ID> --pr URL`` reads and never writes: it opens the ledger through
``--check``'s read-only open, resolves the id as every verb does, reads the item
(R) and prints one line on stdout, with no card footer::

    facts item=<item> builder=<n> builder_malformed=<n> decided=<n> decisions_none=<0|1> pr_links=<n> pr_match=<0|1>

``builder`` counts the item's notes under a key ``row-item:builder:<enc(item)>:``
followed by ``r<N>:<model part>`` whose text is the grammar above with ``N``
equal to the key's and ``enc(M)`` equal to its model part; any other event
under that key prefix counts in ``builder_malformed``. ``decided`` counts the
item's notes whose text, after leading whitespace, starts exactly
``decided:`` (the ledger's ``search.decided_note_text`` rule), whoever wrote
them and under any key. ``decisions_none`` is 1 when the item holds a note
under its ``decisions-none`` key whose text is the attested-empty form.
``pr_links`` counts the distinct targets of the item's ``item.linked`` events
of rel ``pr``, and ``pr_match`` uses the pinned ledger's ``pr_item`` identity:
URL or ``owner/repo#N`` targets, owner/repository casefolded, same number.
Other forms match nothing. Notes on any other item never count. Every ``facts``
refusal exits 2: ``row_item_not_found`` (no item, or no database),
``row_item_read_failed``, ``row_item_stale_revision`` and the grammar
refusals; it takes no ``--check``.

Ordering gate. No live caller may run ``ensure`` against a
live database unless the importer mints from the same ``row:<ID>`` source
and writes the same ``also at`` key: otherwise a legacy-sourced importer
mint of ``rm-<ID>`` and ensure's mint of ``<ID>`` do not conflict and would
leave two items for one row. The importer does both (creation key
``item.created:row:<ID>``, notes under ``row-item:also-at:``); the live
callers are ``scripts/launch-seat.sh`` (``ensure``) and ``file``.

Case-only ids. When neither ``rm-<ID>`` nor ``<ID>`` exists, ``ensure`` (and
so ``file``), with or without ``--check``, reads every item once (``query
--all``, any status) before it would mint. An item whose id is not ``<ID>``
but casefolds to ``<ID>`` or to ``rm-<ID>`` (``JH1c`` when ``<ID>`` is
``JH1C``) is ``row_item_case_collision <ID> <EXISTING>`` (exit 3), and
nothing is written: it never adopts the other spelling, since the row id keys
a dispatch's lock, hand-back folder and records. An item that is exactly
``<ID>`` is never a match. A reply of ``empty`` or ``missing_db`` holds no
item. Any other failure, an
unparsable reply, or a ``truncated`` value other than false cannot answer
the question and is ``row_item_read_failed`` (exit 2); nothing is minted.
The read and the mint are not one transaction, the same window the
resolution has.

Exit codes. 0 success, no-op or finding (including ``unblock`` findings);
1 ``row_item_not_found``; 2 usage,
grammar, ``row_item_read_failed``, ``row_item_ledger_failed``; 3
``row_item_source_taken``, ``row_item_case_collision``,
``row_item_parent_missing``, ``row_item_held``, ``row_item_not_holder``, ``row_item_not_claimable``, ``row_item_closed``,
``row_item_key_conflict``, ``row_item_no_spec``, ``row_item_spec_unreadable``,
``row_item_decisions_terminal``;
4 ``row_item_stale_revision``. ``row_item_out_unwritable``, ``row_item_envelope_unreadable``,
``row_item_envelope_not_lane_result`` and ``row_item_envelope_no_served_model`` are
exit 2, and every ``facts`` refusal is exit 2. Every refusal or
finding is exactly one stderr line that starts with its name; a ledger
message, when there is one, follows on that line after `` -- `` and is
never parsed. On exit 0 stdout is two lines: the status line, then the
card footer (``data.footer`` of ``ledger --json card``).

Test seam (test-only). When ``ROW_ITEM_TEST_HOOK`` names a file, the helper
runs ``bash <file>`` after a read and its decision and before that
attempt's first write (once per attempt; ``ensure`` runs it once per call,
before ``new`` when the item is absent). A non-zero hook exit aborts with
exit 2. It exists only so the tests can interleave a second writer at an
exact point; it adds no permission and bypasses no check.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import uuid
import warnings
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    from row_close_key import close_key, enc, sha12
finally:
    sys.path.pop(0)
LEDGER = ROOT / "scripts" / "ledger"
REVIEWED_HEAD_READER = ROOT / "scripts" / "review_receipts.py"
# Prepend, not append: a same-named package earlier on the path (the working
# directory, PYTHONPATH, site-packages) must not shadow the repository's own lib.
# Once: re-running this module body (the tests load it repeatedly) adds no copy.
_LIB_DIR = str(ROOT / "skills" / "_lib")
if sys.path[:1] != [_LIB_DIR]:
    sys.path.insert(0, _LIB_DIR)
from ledger_import.locator import LABEL_RE, parse_ensure_source  # noqa: E402
from ledger.paths import resolve_db_path  # noqa: E402
from ledger.search import DECIDED_PREFIX  # noqa: E402
from ledger.schema import (  # noqa: E402
    SPEC_CONTENT_FIELDS,
    SPEC_KIND,
    SPEC_MERGE_CLASSES,
    display_text_problem,
    item_text_control_character,
)
from ledger.receipts import _pull_request  # noqa: E402

EXIT_OK = 0
EXIT_NOT_FOUND = 1
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_STALE = 4

# LABEL_RE: one label grammar, shared with the locator parser (imported above).
ROUND_END_RE = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ROUND_FIX_RE = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)
PR_RE = re.compile(
    r"https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}/pull/[1-9][0-9]{0,9}"
)
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TTL_RE = re.compile(r"[0-9]{1,8}")
OPTION_RE = re.compile(r"--[a-z][a-z0-9-]*(=|\Z)")
MAX_TTL = 30 * 24 * 60 * 60  # the ledger's MAX_TTL_SECONDS
DEFAULT_TTL = 43200
FRESH_MARGIN = 300  # cap of the freshness margin, in seconds; see fresh_margin()
MAX_TEXT = 2000
# A whole text value that is one bracketed token (<reason>) is a placeholder, not text:
# the hints ledger-drift prints use them, and they must stay refused until replaced.
PLACEHOLDER_RE = re.compile(r"<[^<>\s]+>")
MAX_BRANCH = 200
# The body travels as one argv string to ``ledger spec set``; Linux caps one at 128 KiB.
MAX_BODY = 100_000
FILE_SIZES = frozenset({"S", "M", "L"})
FILE_MERGE_CLASSES = frozenset({"MC-0", "MC-1", "MC-2", "MC-3"})
# decisions: PR-bound proposals and receipts, or direct session receipts.
DECISIONS_PREFIX = "DECISIONS: "
# In UTF-8 bytes. skills/session-handoff/row_state_writeback.py holds the same bound
# and owes a longer value before it calls the verb; a test pins the two equal.
DECISIONS_MAX_BYTES = 100_000
# decision_value's record shapes: "D<n>: x — y", and its `because` reshape, which keeps
# the builder's whitespace around the dash.
DECISION_RECORD_RE = re.compile(r"D[0-9]+: .+\s—\s.+")
DECISION_POINTER_RE = re.compile(
    r" — [A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,9}\Z"
)
ATTESTED_EMPTY_RE = re.compile(
    r"none — no material decision this build \(builder-attested, transcribed "
    r"([0-9]{4}-[0-9]{2}-[0-9]{2})\)"
)
HEAD_RE = re.compile(r"[0-9a-f]{40}")
PR_POINTER_RE = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,9}")
DECISION_SESSION_POINTER_RE = re.compile(
    r" — [A-Za-z0-9._-]{1,100}\.md § Session #[1-9][0-9]{0,5}\Z"
)
ATTESTED_ORCH_RE = re.compile(
    r"none — no material decision this execution \(orchestrator-attested at the "
    r"#([1-9][0-9]{0,5}) stamp, transcribed ([0-9]{4}-[0-9]{2}-[0-9]{2})\)"
)
REVIEWED_HEAD_OK_RE = re.compile(
    r"ok reviewed_head repo=([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}) "
    r"pr=([1-9][0-9]{0,9}) head=([0-9a-f]{40}) approved=([0-9a-f]{40}) "
    r"path=(direct|unrelated|train) attempt=([0-9a-f]{32}) merge_commit=([0-9a-f]{40})"
)
LEDGER_TIMEOUT = 120
# builder, decisions-none and facts: the row's shape facts (see the docstring).
ROUND_RE = re.compile(r"[1-9][0-9]{0,8}")
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,199}")
LANE_RESULT_SCHEMA = "lane-result/v1"
ENVELOPE_HARNESS_LABEL = "omp"
MAX_ENVELOPE = 1_000_000
BUILT_BY_RE = re.compile(
    r"built-by: harness=(\S+) model=(\S+) requested=(\S+) source=(envelope|seat) "
    r"round=([1-9][0-9]{0,8})"
)
BUILDER_KEY_REST_RE = re.compile(r"r([1-9][0-9]{0,8}):([A-Za-z0-9._@+%-]+)")
ATTESTED_EMPTY_TEXT = (
    "none — no material decision this build (builder-attested, transcribed {date})"
)

COMMON_OPTIONS = {"db": False, "harness": True, "agent": True}
VERBS: dict[str, tuple[tuple[str, ...], dict[str, bool]]] = {
    "ensure": (("id",), {"title": True, "source": True, "parent": False, "initiative": False}),
    "file": (
        ("id",),
        {
            "title": True,
            "body-file": True,
            "size": True,
            "merge-class": True,
            "acceptance": False,
            "parent": False,
            "initiative": False,
        },
    ),
    "claim": (("id",), {"seat": True, "ttl": False}),
    "renew": (("id",), {"seat": True, "ttl": False}),
    "release": (("id",), {"from": True, "to": True}),
    "link-pr": (("id", "url"), {}),
    "link-branch": (("id", "branch"), {}),
    "link-session": (("id", "session"), {}),
    "note": (("id", "text"), {"key": True}),
    "decisions": (("id",), {"value": True, "pr": False, "receipts": False, "head": False}),
    "decisions-propose": (("id",), {"value": True, "head": True}),
    "decisions-show": (("id",), {"head": False}),
    "close": (("id",), {"pr": False, "why": True}),
    "block": (("id",), {"by": True, "why": False}),
    "unblock": (("id",), {"by": True}),
    "row-lines": (("id",), {"out": True}),
    "builder": (
        ("id",),
        {"round": True, "envelope": False, "built-by": False, "harness-label": False},
    ),
    "decisions-none": (("id",), {}),
    "facts": (("id",), {"pr": True}),
}
# Bare boolean flags, per verb. Anywhere else the name is an unknown option.
BOOLEAN_FLAGS: dict[str, frozenset[str]] = {
    "ensure": frozenset({"check"}),
    "file": frozenset({"new"}),
    "claim": frozenset({"check"}),
    "decisions": frozenset({"check"}),
    "decisions-propose": frozenset({"check"}),
}


class Refusal(Exception):
    """One named stderr line and an exit code."""

    def __init__(self, code: int, name: str, *args: Any, message: str | None = None):
        self.code = code
        self.name = name
        self.args_ = [str(a) for a in args]
        self.message = message
        super().__init__(name)

    def line(self) -> str:
        return one_line(self.name, *self.args_, message=self.message)


def one_line(name: str, *args: Any, message: str | None = None) -> str:
    """The refusal or finding as exactly one line; a ledger message follows ` -- `."""
    parts = [name, *(" ".join(str(a).split()) or "-" for a in args)]
    text = " ".join(parts)
    if message:
        text += " -- " + " ".join(str(message).split())
    return text


def usage(detail: str) -> Refusal:
    return Refusal(EXIT_USAGE, "row_item_usage", message=detail)


def bad_label(field_name: str) -> Refusal:
    return Refusal(EXIT_USAGE, "row_item_bad_label", field_name)


# --- argument parsing and grammar -------------------------------------------


def parse_args(argv: list[str]) -> tuple[str, list[str], dict[str, str]]:
    if not argv:
        raise usage("a verb is required: " + ", ".join(VERBS))
    verb, rest = argv[0], argv[1:]
    if verb not in VERBS:
        raise usage(f"unknown verb {verb!r}; verbs: " + ", ".join(VERBS))
    names, verb_options = VERBS[verb]
    allowed = {**COMMON_OPTIONS, **verb_options}
    flags = BOOLEAN_FLAGS.get(verb, frozenset())
    options: dict[str, str] = {}
    positionals: list[str] = []
    index = 0
    only_positionals = False
    while index < len(rest):
        token = rest[index]
        index += 1
        if token == "--" and not only_positionals:
            only_positionals = True
            continue
        # An option is --name or --name=value with a lower-case name; any other
        # token (a branch "-x", a would-be session "--------") is a positional
        # and meets its own grammar.
        if only_positionals or not OPTION_RE.match(token):
            positionals.append(token)
            continue
        name, eq, value = token[2:].partition("=")
        if name in flags:
            if eq:
                raise usage(f"--{name} takes no value")
            if name in options:
                raise usage(f"--{name} given twice")
            options[name] = ""
            continue
        if name not in allowed:
            raise usage(f"{verb} takes no option --{name}")
        if name in options:
            raise usage(f"--{name} given twice")
        if not eq:
            if index >= len(rest):
                raise usage(f"--{name} needs a value")
            value = rest[index]
            index += 1
        options[name] = value
    if len(positionals) != len(names):
        raise usage(f"{verb} takes {len(names)} positional argument(s): " + " ".join(names))
    for name, required in allowed.items():
        if required and name not in options:
            raise usage(f"{verb} needs --{name}")
    return verb, positionals, options


def check_label(field_name: str, value: str) -> str:
    if not LABEL_RE.fullmatch(value):
        raise bad_label(field_name)
    return value


def check_row_id(field_name: str, value: str) -> str:
    check_label(field_name, value)
    # rm- is the legacy storage name resolution adds; it never names a row.
    if value[:3].lower() == "rm-":
        raise bad_label(field_name)
    return value


def check_text(field_name: str, value: str) -> str:
    if not value.strip() or len(value) > MAX_TEXT or value.splitlines() != [value]:
        raise bad_label(field_name)
    if PLACEHOLDER_RE.fullmatch(value):
        raise bad_label(field_name)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise bad_label(field_name) from None
    return value


def decisions_form(value: Any) -> str | None:
    """One of records, attested, session or orchestrator; no trimming or normalization."""
    if type(value) is not str or not value:
        return None
    if value.splitlines() != [value]:
        return None
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    if len(encoded) > DECISIONS_MAX_BYTES:
        return None
    attested = ATTESTED_EMPTY_RE.fullmatch(value)
    orchestrator = ATTESTED_ORCH_RE.fullmatch(value)
    if attested is not None or orchestrator is not None:
        date = attested[1] if attested is not None else orchestrator[2]
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            return None
        return "attested" if attested is not None else "orchestrator"
    pointer = DECISION_POINTER_RE.search(value)
    form = "records"
    if pointer is None:
        pointer = DECISION_SESSION_POINTER_RE.search(value)
        form = "session"
    if pointer is None:
        return None
    # Not split on " · ": a record's text may hold it, and any " · "-joined run of
    # records is itself one record-shaped string (see the docstring).
    if DECISION_RECORD_RE.fullmatch(value[: pointer.start()]):
        return form
    return None


def decisions_agree(stored: str, value: str) -> bool:
    """Exact records, or attestations that differ in their date only."""
    if stored == value:
        return True
    form = decisions_form(stored)
    if form == "attested":
        return decisions_form(value) == "attested"
    if form == "orchestrator" and decisions_form(value) == "orchestrator":
        return ATTESTED_ORCH_RE.fullmatch(stored)[1] == ATTESTED_ORCH_RE.fullmatch(value)[1]
    return False


def check_source(value: str, row_id: str) -> str:
    """``--source`` is the importer's ``also at`` locator or ``row:<ID>``, for this row, or nothing.

    The shared parser owns the grammar, so the generic line-splitting guard of ``check_text`` is
    not applied here. The ledger's write-time rule is applied after it: the ledger refuses an
    ``item.note`` whose text holds a display control character (a C0 control other than LF and
    TAB, DEL, a C1 control such as U+0085, U+2028, U+2029, or a bidirectional control), so a
    locator holding one is refused here as ``row_item_bad_label source``, before any read,
    instead of failing at the ``also at`` note's write. The length cap and the UTF-8 check stay.
    """
    if len(value) > MAX_TEXT:
        raise bad_label("source")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise bad_label("source") from None
    parsed = parse_ensure_source(value)
    if parsed is None or parsed[1] != row_id:
        raise bad_label("source")
    if item_text_control_character("item.note", {"text": value}) is not None:
        raise bad_label("source")
    return value


def check_pr_url(field_name: str, value: str) -> str:
    if not PR_RE.fullmatch(value):
        raise bad_label(field_name)
    return value


def check_branch(value: str) -> str:
    if (
        not value
        or len(value) > MAX_BRANCH
        or value.startswith("-")
        or any(ch.isspace() or not ch.isprintable() for ch in value)
    ):
        raise bad_label("branch")
    try:
        proc = subprocess.run(
            ["git", "check-ref-format", "--branch", value],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise bad_label("branch") from None
    # --branch expands @{-N}; only a name that comes back unchanged is a branch name.
    if proc.returncode != 0 or proc.stdout.strip() != value:
        raise bad_label("branch")
    return value


def check_ttl(value: str | None) -> int:
    if value is None:
        return DEFAULT_TTL
    if not TTL_RE.fullmatch(value):
        raise bad_label("ttl")
    ttl = int(value)
    if not 1 <= ttl <= MAX_TTL:
        raise bad_label("ttl")
    return ttl


def read_body(path: str) -> str:
    """``file --body-file``: a regular file, never through a final symlink, read once.

    ``O_NONBLOCK`` keeps a FIFO from blocking the open; it is then refused as
    not a regular file. The bytes are kept verbatim: strict UTF-8, no NUL (an
    argument cannot carry one), 1 to ``MAX_BODY`` bytes, not only whitespace.
    """
    if not path:
        raise bad_label("body-file")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise bad_label("body-file") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise bad_label("body-file")
        chunks: list[bytes] = []
        size = 0
        while size <= MAX_BODY:
            chunk = os.read(fd, MAX_BODY + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError:
        raise bad_label("body-file") from None
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if len(data) > MAX_BODY or b"\0" in data:
        raise bad_label("body-file")
    try:
        body = data.decode("utf-8")
    except UnicodeDecodeError:
        raise bad_label("body-file") from None
    if not body.strip():
        raise bad_label("body-file")
    return body


# The option each ``item.spec`` text field comes from, for the refusal's name.
SPEC_TEXT_OPTIONS = {"title": "title", "body_md": "body-file", "acceptance": "acceptance"}


def check_spec_text(title: str, body: str, acceptance: str | None) -> None:
    """``file``'s spec text against the ledger's write-time item-text rule, before any read.

    The ledger refuses an ``item.spec`` (and an ``item.created`` title) holding a code
    point ``item_text_control_character`` names; ``file`` would otherwise mint the item
    and only then have its spec refused. The first such field is
    ``row_item_bad_label <option>``.
    """
    found = item_text_control_character(
        SPEC_KIND, {"title": title, "body_md": body, "acceptance": acceptance}
    )
    if found is not None:
        raise bad_label(SPEC_TEXT_OPTIONS[found[0]])


def resolved_db(db: str) -> Path | None:
    """The database path as the ledger resolves it (``resolve_db_path``: ``~``, then
    ``abspath``, then the parent's symlinks), or None when the resolver refuses it. A
    warning it raises (a possibly synced folder) is the ledger's own to give, not ours."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return resolve_db_path(db)
    except (OSError, ValueError, RuntimeError):
        return None


def ledger_dir_id(db: str) -> tuple[int, int] | None:
    """Device and inode of the ledger's directory, ``resolve_db_path(db).parent``;
    None when the resolver refuses ``db`` or that directory cannot be read."""
    resolved = resolved_db(db)
    if resolved is None:
        return None
    try:
        st = os.stat(resolved.parent)
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino)


def open_out_dir(path: str, db: str, *, need_ledger: bool) -> int:
    """Open ``path``'s directory as written (never normalised: the system walks it as
    the write does) and return the descriptor. Refused ``row_item_bad_label out`` when
    it is the ledger's directory (same device and inode), or, with ``need_ledger``,
    when the ledger's directory cannot be identified."""
    directory = os.path.dirname(path) or "."
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0))
    except (OSError, ValueError) as exc:
        raise Refusal(EXIT_USAGE, "row_item_out_unwritable", path, message=str(exc)) from None
    try:
        st = os.fstat(fd)
        ledger_dir = ledger_dir_id(db)
        if ledger_dir is None and need_ledger:
            raise bad_label("out")
        if ledger_dir == (st.st_dev, st.st_ino):
            raise bad_label("out")
    except BaseException:
        os.close(fd)
        raise
    return fd


def check_out(path: str, db: str) -> str:
    """``row-lines --out``: absent, or a regular file; the last component is never
    followed; never a file in the ledger's directory (``open_out_dir``)."""
    if not path or "\0" in path:
        raise bad_label("out")
    if os.path.basename(path) in ("", ".", ".."):
        raise bad_label("out")
    try:
        st: os.stat_result | None = os.lstat(path)
    except FileNotFoundError:
        st = None
    except OSError:
        raise bad_label("out") from None
    if st is not None and not stat.S_ISREG(st.st_mode):
        raise bad_label("out")
    # No ledger directory yet (an absent folder, a path the resolver refuses): the
    # read refuses by its own name, and the write checks again.
    os.close(open_out_dir(path, db, need_ledger=False))
    return path


def read_envelope(path: str) -> tuple[str, str]:
    """``builder --envelope``: ``(requested_model, served_model)`` of a lane-result/v1 file.

    A regular file of at most ``MAX_ENVELOPE`` bytes, read once, one JSON object
    whose ``schema`` is ``lane-result/v1``; both ids verbatim, each in the model
    grammar. ``O_NONBLOCK`` keeps a FIFO from blocking the open; it is then refused
    as not a regular file.
    """

    def unreadable(why: str) -> Refusal:
        return Refusal(EXIT_USAGE, "row_item_envelope_unreadable", path or "-", message=why)

    if not path or "\0" in path:
        raise unreadable("no path")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except (OSError, ValueError) as exc:
        raise unreadable(str(exc)) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise unreadable("not a regular file")
        chunks: list[bytes] = []
        size = 0
        while size <= MAX_ENVELOPE:
            chunk = os.read(fd, MAX_ENVELOPE + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError as exc:
        raise unreadable(str(exc)) from None
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if len(data) > MAX_ENVELOPE:
        raise unreadable(f"larger than {MAX_ENVELOPE} bytes")
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise unreadable("not one JSON document") from None
    if type(doc) is not dict or doc.get("schema") != LANE_RESULT_SCHEMA:
        raise Refusal(EXIT_USAGE, "row_item_envelope_not_lane_result", path)
    served = doc.get("served_model")
    if type(served) is not str or not served:
        raise Refusal(EXIT_USAGE, "row_item_envelope_no_served_model", path)
    if not MODEL_RE.fullmatch(served):
        raise bad_label("served_model")
    requested = doc.get("requested_model")
    if type(requested) is not str or not MODEL_RE.fullmatch(requested):
        raise bad_label("requested_model")
    return requested, served


def builder_fact(options: dict[str, str]) -> tuple[str, str]:
    """``builder``'s fact: ``(text, model)``, every check before any read."""
    round_text = options["round"]
    if not ROUND_RE.fullmatch(round_text):
        raise bad_label("round")
    seat = [name for name in ("built-by", "harness-label") if name in options]
    if "envelope" in options:
        if seat:
            raise usage("builder takes --envelope, or --built-by with --harness-label, not both")
        requested, model = read_envelope(options["envelope"])
        harness, source = ENVELOPE_HARNESS_LABEL, "envelope"
    else:
        if len(seat) != 2:
            raise usage("builder needs --envelope, or --built-by and --harness-label")
        model = options["built-by"]
        if not MODEL_RE.fullmatch(model):
            raise bad_label("built-by")
        harness = check_label("harness-label", options["harness-label"])
        requested, source = "-", "seat"
    text = (
        f"built-by: harness={harness} model={model} requested={requested} "
        f"source={source} round={round_text}"
    )
    return text, model


@dataclass
class Call:
    verb: str
    row_id: str
    db: str
    harness: str
    agent: str
    options: dict[str, str]
    target: str | None = None
    ttl: int = DEFAULT_TTL
    check: bool = False
    body: str | None = None
    model: str | None = None


def validate(verb: str, positionals: list[str], options: dict[str, str]) -> Call:
    """Every grammar check, before any ledger call."""
    if "db" in options:
        db = options["db"]
        # An empty --db would make the CLI fall back to LEDGER_DB.
        if not db.strip():
            raise bad_label("db")
    else:
        db = os.environ.get("LEDGER_DB", "")
        if not db.strip():
            raise usage("pass --db or set LEDGER_DB")
    harness = check_label("harness", options["harness"])
    agent = check_label("agent", options["agent"])
    row_id = check_row_id("id", positionals[0])
    if ROUND_END_RE.search(row_id) or ROUND_FIX_RE.search(row_id):
        raise Refusal(EXIT_USAGE, "row_item_round_not_a_row", row_id)
    call = Call(
        verb=verb,
        row_id=row_id,
        db=db,
        harness=harness,
        agent=agent,
        options=options,
        check="check" in options,
    )
    if verb == "ensure":
        check_text("title", options["title"])
        check_source(options["source"], row_id)
        if "parent" in options:
            check_row_id("parent", options["parent"])
        if "initiative" in options:
            check_row_id("initiative", options["initiative"])
    elif verb == "file":
        check_text("title", options["title"])
        if options["size"] not in FILE_SIZES:
            raise bad_label("size")
        if options["merge-class"] not in FILE_MERGE_CLASSES:
            raise bad_label("merge-class")
        if "acceptance" in options:
            check_text("acceptance", options["acceptance"])
        if "parent" in options:
            check_row_id("parent", options["parent"])
        if "initiative" in options:
            check_row_id("initiative", options["initiative"])
        call.body = read_body(options["body-file"])
        check_spec_text(options["title"], call.body, options.get("acceptance"))
    elif verb in ("claim", "renew"):
        check_label("seat", options["seat"])
        call.ttl = check_ttl(options.get("ttl"))
    elif verb == "release":
        check_label("from", options["from"])
        check_label("to", options["to"])
    elif verb == "link-pr":
        call.target = check_pr_url("url", positionals[1])
    elif verb == "link-branch":
        call.target = check_branch(positionals[1])
    elif verb == "link-session":
        if not UUID_RE.fullmatch(positionals[1]):
            raise bad_label("session")
        call.target = positionals[1]
    elif verb == "note":
        check_label("key", options["key"])
        call.target = check_text("text", positionals[1])
    elif verb in ("decisions", "decisions-propose", "decisions-show"):
        if "head" in options and not HEAD_RE.fullmatch(options["head"]):
            raise bad_label("head")
        if verb != "decisions-show":
            value = options["value"]
            form = decisions_form(value)
            if form is None:
                raise bad_label("value")
            if verb == "decisions-propose":
                if form not in ("records", "attested"):
                    raise bad_label("value")
            else:
                bound = any(name in options for name in ("pr", "receipts", "head"))
                if form in ("records", "attested"):
                    if not all(options.get(name) for name in ("pr", "receipts", "head")):
                        raise Refusal(EXIT_USAGE, "row_item_decisions_needs_pr")
                    if not PR_POINTER_RE.fullmatch(options["pr"]):
                        raise bad_label("pr")
                    if form == "records" and value.rsplit(" — ", 1)[1] != options["pr"]:
                        raise Refusal(EXIT_USAGE, "row_item_decisions_pointer_mismatch")
                elif bound:
                    raise bad_label("value")
            call.target = value
    elif verb == "close":
        if "pr" in options:
            check_pr_url("pr", options["pr"])
        check_text("why", options["why"])
    elif verb == "block":
        check_label("by", options["by"])
        if "why" in options:
            check_text("why", options["why"])
            if display_text_problem(options["why"]) is not None:
                raise bad_label("why")
    elif verb == "unblock":
        if not options["by"]:
            raise bad_label("by")
        try:
            options["by"].encode("utf-8")
        except UnicodeEncodeError:
            raise bad_label("by") from None
    elif verb == "row-lines":
        check_out(options["out"], db)
    elif verb == "builder":
        call.target, call.model = builder_fact(options)
    elif verb == "facts":
        call.target = check_pr_url("pr", options["pr"])
    return call


# --- keys ---------------------------------------------------------------------


def fixed(component: Any) -> str:
    """A fixed key component (event id, digest, uuid): never empty, never a colon."""
    if isinstance(component, bool) or not isinstance(component, (int, str)):
        raise RuntimeError(f"bad key component {component!r}")
    text = str(component)
    if not text or ":" in text:
        raise RuntimeError(f"bad key component {component!r}")
    return text


def key(scheme: str, *parts: str) -> str:
    return ":".join(["row-item", scheme, *parts])


def canon(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# --- the ledger CLI -----------------------------------------------------------


@dataclass
class Reply:
    rc: int
    ok: bool
    data: Any
    code: str | None
    message: str | None
    parsed: bool


class Ledger:
    read_only = False

    def __init__(self, db: str, harness: str, agent: str):
        self.db = db
        self.harness = harness
        self.agent = agent

    def call(self, args: list[str], stdin: str | None = None) -> Reply:
        env = dict(os.environ)
        env["LEDGER_HARNESS"] = self.harness
        env["LEDGER_AGENT"] = self.agent
        argv = self.command(args)
        try:
            proc = subprocess.run(
                argv,
                input=stdin,
                capture_output=True,
                text=True,
                env=env,
                timeout=LEDGER_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return Reply(-1, False, None, None, str(exc), False)
        try:
            envelope = json.loads(proc.stdout)
        except ValueError:
            return Reply(proc.returncode, False, None, None, proc.stderr.strip(), False)
        if type(envelope) is not dict or type(envelope.get("ok")) is not bool:
            return Reply(proc.returncode, False, None, None, None, False)
        error = envelope.get("error") if type(envelope.get("error")) is dict else {}
        ok = envelope["ok"] and proc.returncode == 0
        return Reply(
            proc.returncode,
            ok,
            envelope.get("data"),
            error.get("code") if not ok else None,
            error.get("message") if not ok else None,
            True,
        )

    def command(self, args: list[str]) -> list[str]:
        return [sys.executable, str(LEDGER), "--json", "--db", self.db, *args]

    def query(self, item: str) -> Reply:
        return self.call(["query", f"--item={item}"])

    def export(self, item: str) -> Reply:
        return self.call(["export-item", item])

    def card(self, item: str) -> Reply:
        return self.call(["card", item])

    def new(self, row_id: str, title: str) -> Reply:
        return self.call(
            [
                "new",
                "--type=ticket",
                f"--id={row_id}",
                f"--title={title}",
                f"--source=row:{row_id}",
            ]
        )

    def append_many(self, item: str, batch: list[dict[str, Any]], expect: int | None) -> Reply:
        args = ["append-many"]
        if expect is not None:
            args.append(f"--expect-revision={expect}")
        args.append(item)
        return self.call(args, stdin=json.dumps(batch))

    def spec_set(self, item: str, content: dict[str, Any], source: str, expect: int) -> Reply:
        args = [
            "spec",
            "set",
            f"--title={content['title']}",
            f"--body={content['body_md']}",
            f"--size={content['size']}",
            f"--merge-class={content['merge_class']}",
        ]
        if content["acceptance"] is not None:
            args.append(f"--acceptance={content['acceptance']}")
        args += [f"--source={source}", f"--expect-revision={expect}", item]
        return self.call(args)


# The ``--check`` runner: the same ledger CLI, with every verb module's
# ``open_db`` replaced by the ledger's read-only open before the verb runs. It
# is the CLI's own read path (same query, same export, same envelope); only
# the open differs, so nothing here can create, migrate or write the database.
READ_ONLY_BOOT = '''\
import runpy, sys
script = sys.argv[1]
sys.argv = [script, *sys.argv[2:]]
main = runpy.run_path(script, run_name="ledger_script")["main"]
from ledger import verbs
from ledger.store import open_ledger_readonly
original = verbs.open_db
def open_db(ctx, *, write):
    if write:
        raise RuntimeError("row-item --check opens the ledger read-only")
    return open_ledger_readonly(ctx.db)
verbs.open_db = open_db
import ledger.verbs._registry
for name, module in list(sys.modules.items()):
    if name.startswith("ledger.verbs.") and getattr(module, "open_db", None) is original:
        module.open_db = open_db
for name in ("query", "export_item"):
    if sys.modules["ledger.verbs." + name].open_db is not open_db:
        sys.exit("a ledger verb kept the writable open")
raise SystemExit(main())
'''
CHECK_VERBS = frozenset({"query", "export-item"})


class ReadOnlyLedger(Ledger):
    """The ledger as ``--check`` sees it: reads only, through the read-only open."""

    read_only = True

    def command(self, args: list[str]) -> list[str]:
        return [
            sys.executable,
            "-I",
            "-c",
            READ_ONLY_BOOT,
            str(LEDGER),
            "--json",
            "--db",
            self.db,
            *args,
        ]

    def call(self, args: list[str], stdin: str | None = None) -> Reply:
        if args[:1] and args[0] not in CHECK_VERBS:
            raise RuntimeError(f"--check never runs ledger {args[0]}")
        return super().call(args, stdin)


# --- resolution, read and projection -----------------------------------------

FOUND, ABSENT, MISSING_DB = "found", "absent", "missing_db"
# The ledger's error code for a query that matched no item.
ABSENT_CODE = "empty"


def query_row(lg: Ledger, item: str) -> tuple[str, dict[str, Any] | None]:
    reply = lg.query(item)
    if reply.ok:
        items = reply.data.get("items") if type(reply.data) is dict else None
        if type(items) is list and len(items) == 1 and type(items[0]) is dict:
            row = items[0]
            if row.get("item_id") == item and type(row.get("revision")) is int:
                return FOUND, row
        raise Refusal(EXIT_USAGE, "row_item_read_failed", item)
    if reply.parsed and reply.rc == 1 and reply.code == "empty":
        return ABSENT, None
    if reply.parsed and reply.rc == 1 and reply.code == "missing_db":
        return MISSING_DB, None
    raise Refusal(EXIT_USAGE, "row_item_read_failed", item, message=reply.message)


def resolve(lg: Ledger, row_id: str, *, for_ensure: bool) -> str | None:
    """RES: rm-<ID> when it exists, else <ID>, else None."""
    for candidate in (f"rm-{row_id}", row_id):
        status, _row = query_row(lg, candidate)
        if status == FOUND:
            return candidate
        if status == ABSENT:
            continue
        if status == MISSING_DB and not for_ensure:
            # No database: nothing to act on, and nothing is created.
            raise Refusal(EXIT_NOT_FOUND, "row_item_not_found", row_id)
        if status == MISSING_DB and for_ensure:
            # ensure's `new` creates the database.
            return None
        raise Refusal(EXIT_USAGE, "row_item_read_failed", candidate)
    return None


def refuse_case_collision(lg: Ledger, row_id: str) -> None:
    """CASE: refuse a mint of ``row_id`` beside an item that differs only in case.

    One ``query --all`` read, every item of any status (``query`` is a check
    verb, so ``--check`` runs it too). A match is an item whose id is not
    ``row_id`` and casefolds to the casefold of ``row_id`` or of
    ``rm-<row_id>``: ``row_item_case_collision ID EXISTING``, exit 3.
    ``empty`` and ``missing_db`` hold no item. Any other failure, an item
    list that is not a list of ids, or a ``truncated`` that is not false
    cannot answer the question: ``row_item_read_failed``, never a mint.
    """
    wanted = {row_id.casefold(), f"rm-{row_id}".casefold()}
    reply = lg.call(["query", "--all"])
    if reply.ok:
        data = reply.data if type(reply.data) is dict else {}
        items = data.get("items")
        if data.get("truncated") is not False or type(items) is not list:
            raise Refusal(EXIT_USAGE, "row_item_read_failed", row_id)
        for row in items:
            item_id = row.get("item_id") if type(row) is dict else None
            if type(item_id) is not str:
                raise Refusal(EXIT_USAGE, "row_item_read_failed", row_id)
            if item_id != row_id and item_id.casefold() in wanted:
                raise Refusal(EXIT_REFUSED, "row_item_case_collision", row_id, item_id)
        return
    if reply.parsed and reply.rc == 1 and reply.code in (ABSENT_CODE, MISSING_DB):
        return
    raise Refusal(EXIT_USAGE, "row_item_read_failed", row_id, message=reply.message)


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_stamp(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def holder_of(payload: dict[str, Any]) -> str | None:
    return payload.get("owner") or payload.get("claim") or None


@dataclass
class Projection:
    item: str
    rev: int
    status: str
    owner: str | None
    claim: str | None
    holder: str | None
    state_event_id: int | None
    created_event_id: int | None
    state_payload: dict[str, Any]
    loop_managed: bool
    stamped: bool
    loop_held: bool
    legacy_unstamped: bool
    expires_at: str | None
    expired: bool
    remaining: float | None
    blocked_by: list[str]
    listless_hold: bool
    spec_version: int | None
    keys: dict[str, tuple[str, str]]
    events: list[dict[str, Any]] = field(repr=False)


def blocker_history(events: list[dict[str, Any]], state_event_id: int | None) -> tuple[list[str], bool]:
    """Replay the card's list and, independently, how this blocked run began."""
    blockers: list[str] = []
    listless_hold: bool | None = None  # None outside a blocked run
    # export-item is oldest first. Creation can itself start a hold.
    for event in events:
        payload = event["payload"]
        if event["kind"] == "item.created":
            if payload.get("status") == "blocked":
                listless_hold = True
            continue
        if event["kind"] != "item.state":
            continue
        if state_event_id is None or event["id"] > state_event_id:
            break
        blocked = payload["status"] == "blocked"
        if "blocked_by" in payload:
            blockers = payload["blocked_by"]
        elif not blocked:
            blockers = []
        if not blocked:
            listless_hold = None
        elif listless_hold is None:
            listless_hold = "blocked_by" not in payload
    return blockers, bool(listless_hold)


def project(item: str, row: dict[str, Any], events: list[dict[str, Any]], now: datetime) -> Projection:
    """P: every decision input, from the query row and the unbounded export."""
    for event in events:
        if (
            type(event) is not dict
            or type(event.get("id")) is not int
            or type(event.get("kind")) is not str
            or type(event.get("payload")) is not dict
            or type(event.get("idempotency_key")) is not str
        ):
            raise ValueError("malformed export event")
    # The status the events record. The ledger's query shows a claim whose
    # lease expired as ``open`` and keeps the recorded ``claimed`` in
    # ``recorded_status``; every decision here is a write guard, and reads the
    # expiry itself (``expired`` below), so it takes the recorded status. A row
    # without the field is one whose ``status`` was always the recorded one.
    status = row.get("recorded_status", row["status"])
    owner = row.get("owner")
    claim = row.get("claim")
    holder = owner or claim or None
    state_event_id = row.get("state_event_id")
    state_payload: dict[str, Any] = {}
    if state_event_id is not None:
        state_event = next((e for e in events if e["id"] == state_event_id), None)
        if state_event is None:
            raise ValueError("state event missing from export")
        if state_event["kind"] == "item.state":
            state_payload = state_event["payload"]
    loop_managed = any(e["kind"] == "loop.managed" for e in events)
    stamped = "expires_at" in state_payload
    loop_held = status == "claimed" and loop_managed and not stamped
    legacy_unstamped = status == "claimed" and not loop_managed and not stamped
    expires_at = None
    if stamped:
        stamps = [state_payload["expires_at"]]
        stamps += [
            e["payload"]["expires_at"]
            for e in events
            if e["kind"] == "item.progress"
            and e["id"] > state_event_id
            and e["payload"].get("expires_at") is not None
        ]
        expires_at = max(stamps)
    remaining = None
    expired = False
    if expires_at is not None:
        remaining = (parse_stamp(expires_at) - now).total_seconds()
        expired = expires_at <= stamp(now)
    blocked_by: list[str] = []
    listless_hold = False
    if status == "blocked":
        blocked_by, listless_hold = blocker_history(events, state_event_id)
    spec_version = None
    specs = [e for e in events if e["kind"] == "item.spec"]
    if specs:
        spec_version = max(specs, key=lambda e: e["id"])["payload"].get("version")
    keys = {e["idempotency_key"]: (e["kind"], canon(e["payload"])) for e in events}
    return Projection(
        item=item,
        rev=row["revision"],
        status=status,
        owner=owner,
        claim=claim,
        holder=holder,
        state_event_id=state_event_id,
        created_event_id=row.get("created_event_id"),
        state_payload=state_payload,
        loop_managed=loop_managed,
        stamped=stamped,
        loop_held=loop_held,
        legacy_unstamped=legacy_unstamped,
        expires_at=expires_at,
        expired=expired,
        remaining=remaining,
        blocked_by=blocked_by,
        listless_hold=listless_hold,
        spec_version=spec_version,
        keys=keys,
        events=events,
    )


def read(lg: Ledger, item: str) -> Projection:
    """R: query, export, query; the export counts only when both revisions agree."""
    for _attempt in range(2):
        status, row1 = query_row(lg, item)
        if status != FOUND:
            raise Refusal(EXIT_USAGE, "row_item_read_failed", item)
        exported = lg.export(item)
        if not exported.ok or type(exported.data) is not dict:
            raise Refusal(EXIT_USAGE, "row_item_read_failed", item, message=exported.message)
        events = exported.data.get("events")
        if type(events) is not list:
            raise Refusal(EXIT_USAGE, "row_item_read_failed", item)
        status, row2 = query_row(lg, item)
        if status != FOUND:
            raise Refusal(EXIT_USAGE, "row_item_read_failed", item)
        if row1["revision"] == row2["revision"]:
            try:
                return project(item, row1, events, datetime.now(UTC))
            except (ValueError, TypeError, KeyError):
                raise Refusal(EXIT_USAGE, "row_item_read_failed", item) from None
    raise Refusal(EXIT_STALE, "row_item_stale_revision", item)


# --- writing --------------------------------------------------------------------


@dataclass
class Want:
    key: str
    kind: str
    payload: dict[str, Any]


@dataclass
class Decision:
    wants: list[Want] = field(default_factory=list)
    finding: list[str] | None = None


@dataclass
class Outcome:
    item: str
    written: int
    rev: int
    finding: list[str] | None = None


class Hook:
    """The test seam: ROW_ITEM_TEST_HOOK, run before an attempt's first write."""

    def __init__(self, once: bool):
        self.path = os.environ.get("ROW_ITEM_TEST_HOOK") or None
        self.once = once
        self.ran = False

    def run(self) -> None:
        if self.path is None or (self.once and self.ran):
            return
        self.ran = True
        proc = subprocess.run(["bash", self.path], capture_output=True, check=False)
        if proc.returncode != 0:
            raise Refusal(EXIT_USAGE, "row_item_test_hook_failed", proc.returncode)


def pending(p: Projection, wants: list[Want]) -> list[Want]:
    """W: drop what the export already holds under its key; another payload is a conflict."""
    todo = []
    for want in wants:
        stored = p.keys.get(want.key)
        if stored is None:
            todo.append(want)
        elif stored != (want.kind, canon(want.payload)):
            raise Refusal(EXIT_REFUSED, "row_item_key_conflict", want.key)
    return todo


def write(
    lg: Ledger,
    item: str,
    decide: Callable[[Projection], Decision],
    hook: Hook,
    *,
    cas: bool = True,
) -> Outcome:
    """Read, decide, drop what is written, send; re-decide once on stale or conflict."""
    last: tuple[Reply, list[Want]] | None = None
    for _attempt in range(2):
        p = read(lg, item)
        decision = decide(p)
        todo = pending(p, decision.wants)
        if not todo:
            return Outcome(item, 0, p.rev, decision.finding)
        if lg.read_only:
            # --check: the decision is made; what it would send is only counted.
            return Outcome(item, len(todo), p.rev, decision.finding)
        hook.run()
        batch = [
            {"kind": w.kind, "payload": w.payload, "idempotency_key": w.key} for w in todo
        ]
        reply = lg.append_many(item, batch, p.rev if cas else None)
        if reply.ok:
            ids = [
                e.get("id")
                for e in (reply.data or {}).get("events", [])
                if type(e) is dict and type(e.get("id")) is int
            ]
            return Outcome(item, len(todo), max(ids, default=p.rev), decision.finding)
        if reply.parsed and reply.code in ("stale_revision", "conflict"):
            last = (reply, todo)
            continue
        if reply.parsed and reply.code == "not_found":
            raise Refusal(EXIT_USAGE, "row_item_read_failed", item, message=reply.message)
        raise Refusal(
            EXIT_USAGE,
            "row_item_ledger_failed",
            reply.code or "unparsable",
            message=reply.message,
        )
    assert last is not None
    reply, todo = last
    if reply.code == "stale_revision":
        raise Refusal(EXIT_STALE, "row_item_stale_revision", item, message=reply.message)
    raise Refusal(
        EXIT_REFUSED,
        "row_item_key_conflict",
        ",".join(w.key for w in todo),
        message=reply.message,
    )


# --- verbs ------------------------------------------------------------------------


def now_utc() -> datetime:
    return datetime.now(UTC)


def lease_payload(p: Projection, seat: str, ttl: int, prior: str | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "claimed",
        "owner": seat,
        "claim": seat,
        "expires_at": stamp(now_utc() + timedelta(seconds=ttl)),
    }
    if prior:
        payload["prior_holder"] = prior
    if p.spec_version is not None:
        payload["spec_version"] = p.spec_version
    return payload


def fresh_margin(ttl: int) -> float:
    """The freshness margin for a requested TTL, in seconds: min(300, ttl / 2).

    A same-holder lease with ``remaining > ttl - margin`` is fresh (no write).
    For every accepted ttl (1..MAX_TTL) the margin is above 0 and at most
    ttl / 2, so a write always happens once the lease is inside the margin and
    the new expiry is at least ``margin`` seconds later. Real division: ``//``
    would give 0 at ttl 1.
    """
    return min(FRESH_MARGIN, ttl / 2)


def decide_lease(p: Projection, seat: str, ttl: int, *, renew: bool) -> Decision:
    if renew:
        if not (p.status == "claimed" and p.holder == seat):
            raise Refusal(EXIT_REFUSED, "row_item_not_holder", p.status, p.holder or "-")
    else:
        if p.status == "closed":
            raise Refusal(EXIT_REFUSED, "row_item_not_claimable", "closed")
        if p.status == "blocked":
            raise Refusal(EXIT_REFUSED, "row_item_not_claimable", "blocked")
    prior = None
    if p.status == "claimed" and p.holder is not None:
        if p.holder == seat:
            if p.loop_held:
                return Decision(finding=["row_item_loop_held", p.item])
            if (
                p.stamped
                and not p.expired
                and p.remaining is not None
                and p.remaining > ttl - fresh_margin(ttl)
            ):
                return Decision()
        else:
            if p.loop_held or p.legacy_unstamped or not p.expired:
                raise Refusal(EXIT_REFUSED, "row_item_held", p.holder)
            prior = p.holder
    scheme = "renew" if renew else "claim"
    return Decision(
        wants=[
            Want(
                key(scheme, enc(p.item), fixed(uuid.uuid4().hex)),
                "item.state",
                lease_payload(p, seat, ttl, prior),
            )
        ]
    )


def decide_release(p: Projection, frm: str, to: str) -> Decision:
    text = f"released from {frm} for {to}"
    if p.status == "claimed" and p.holder == frm:
        if p.loop_held:
            return Decision(finding=["row_item_loop_held", p.item])
        cycle = fixed(p.state_event_id)
        return Decision(
            wants=[
                Want(key("release", enc(p.item), cycle, "state"), "item.state", {"status": "open"}),
                Want(key("release", enc(p.item), cycle, "note"), "item.note", {"text": text}),
            ]
        )
    # A retry: the helper's own keyed release of A's newest claim event is the proof.
    claims = [
        e
        for e in p.events
        if e["kind"] == "item.state"
        and e["payload"].get("status") == "claimed"
        and holder_of(e["payload"]) == frm
    ]
    if claims:
        last = max(claims, key=lambda e: e["id"])
        state_key = key("release", enc(p.item), fixed(last["id"]), "state")
        note_key = key("release", enc(p.item), fixed(last["id"]), "note")
        if p.keys.get(state_key) == ("item.state", canon({"status": "open"})):
            if p.keys.get(note_key) == ("item.note", canon({"text": text})):
                return Decision()
    raise Refusal(EXIT_REFUSED, "row_item_not_holder", p.status, p.holder or "-")


def link_want(item: str, rel: str, target: str) -> Want:
    tail = fixed(target) if rel == "session" else fixed(sha12(target))
    return Want(
        key("link", enc(item), enc(rel), tail), "item.linked", {"rel": rel, "target": target}
    )


def decide_link(p: Projection, rel: str, target: str) -> Decision:
    if rel == "pr" and p.loop_managed:
        return Decision(finding=["row_item_loop_managed", p.item, "loop-pr"])
    return Decision(wants=[link_want(p.item, rel, target)])


def decide_note(p: Projection, note_key: str, text: str) -> Decision:
    return Decision(
        wants=[Want(key("note", enc(p.item), enc(note_key)), "item.note", {"text": text})]
    )


def decisions_key(item: str) -> str:
    return key("decisions", enc(item))


def decisions_proposed_key(item: str, head: str) -> str:
    return key("decisions-proposed", enc(item), head)


def decisions_event(p: Projection, event_key: str) -> dict[str, Any] | None:
    return next((e for e in p.events if e["idempotency_key"] == event_key), None)


def decisions_text(event: dict[str, Any]) -> str | None:
    text = event["payload"].get("text") if event["kind"] == "item.note" else None
    if type(text) is str and text.startswith(DECISIONS_PREFIX):
        value = text[len(DECISIONS_PREFIX):]
        if decisions_form(value) is not None:
            return value
    return None


def decide_decisions_propose(p: Projection, value: str, head: str) -> Decision:
    proposal_key = decisions_proposed_key(p.item, head)
    stored = decisions_event(p, proposal_key)
    if stored is None:
        return Decision(wants=[Want(proposal_key, "item.note", {"text": DECISIONS_PREFIX + value})])
    prior = decisions_text(stored)
    if prior is not None and decisions_agree(prior, value):
        return Decision()
    raise Refusal(EXIT_REFUSED, "row_item_decisions_proposal_terminal", p.item, f"head={head}")


LEDGER_NOTE_MODES = ("direct", "unrelated", "carry")
LEDGER_MERGE_KINDS = ("review.merge-intent", "review.merge-done")


def load_merge_records() -> Any:
    """The entry's own records module, imported only when the ledger reader runs.

    Importing it runs the pinned-vendor drift check and loads the review gate, so
    a module-top import would charge every row-item verb for it and hand every
    verb its failures.
    """
    scripts = str(ROOT / "scripts")
    sys.path.insert(0, scripts)
    try:
        import merge_pr_records  # noqa: PLC0415
    finally:
        sys.path.remove(scripts)
    return merge_pr_records


def ledger_reviewed_head(lg: Ledger, call: Call, item: str, none_line: str) -> str:
    """The approved head of a merge the entry made, read from the ledger.

    Runs only after the old reader's own ``reviewed_head_none`` answer. The key
    comes from ``--pr`` and ``--head`` through the entry's ``merge_key``. The
    binding is to repository, pull request and head, not to the merge commit:
    ``review.merge-done`` stores no commit, and a direct merge writes no
    confirmation note. A merge confirmed by hand has no pending note and stays
    unbound; the approved head is never defaulted to the head. A read that
    fails is a failure (exit 2), never ``unbound``.
    """
    repo, number = call.options["pr"].rsplit("#", 1)
    head = call.options["head"]

    def unbound(why: str) -> Refusal:
        return Refusal(EXIT_REFUSED, "row_item_decisions_unbound", item,
                       message=f"{none_line}; ledger: {why}")

    def failed(why: str) -> Refusal:
        return Refusal(EXIT_USAGE, "row_item_decisions_ledger_reader_failed", item, message=why)

    try:
        records = load_merge_records()
    except Exception as exc:
        name = getattr(exc, "name", None)
        raise failed(name if type(name) is str else type(exc).__name__) from None
    try:
        key = records.RG.records.merge_key(repo, int(number), head)
    except ValueError:
        raise unbound("no merge key for this pull request and head") from None
    try:
        linked = pr_child(lg, "lookup", f"https://github.com/{repo}/pull/{number}")
    except Refusal as exc:
        if exc.name == "pr_item_ambiguous":
            raise unbound("more than one item links the pull request") from None
        raise failed(exc.name) from None
    if not linked:
        raise unbound("no item links the pull request")
    if re.fullmatch(r"\S+", linked) is None:
        raise failed("pr_item_lookup_failed")
    p = read(lg, linked)
    pending_key = records.note_key("pending", key)
    notes = [e for e in p.events if e["idempotency_key"] == pending_key]
    if len(notes) != 1:
        raise unbound("no pending merge note")
    try:
        context = records.pending_context(SimpleNamespace(**notes[0]), linked, key)
    except records.Refusal as exc:
        raise unbound(f"pending merge note refused: {exc.name}") from None
    if context.mode not in LEDGER_NOTE_MODES:
        raise unbound("pending merge note has an unknown mode")
    approved = head if context.mode == "direct" else context.approved
    if approved is None:
        raise unbound("pending merge note names no approved head")
    try:
        receipts = records.RG.ledger_records.ledger_module("receipts")
        target, _ = key[len("merge:"):].rsplit(":", 1)
        key_repo, key_number = target.rsplit("#", 1)
        fields = {"key": key, "pr": receipts.pr_url(key_repo, int(key_number)), "head": head}
    except Exception as exc:
        raise failed(type(exc).__name__) from None
    # What the entry calls finished: one intent, then one done, each exactly
    # key, pull request URL and head.
    state = "absent"
    for event in p.events:
        if event["kind"] not in LEDGER_MERGE_KINDS or event["payload"].get("key") != key:
            continue
        if event.get("payload_version") != 1 or event["payload"] != fields:
            raise unbound("merge record does not match the key")
        if event["kind"] == "review.merge-intent" and state == "absent":
            state = "started"
        elif event["kind"] == "review.merge-done" and state == "started":
            state = "finished"
        else:
            raise unbound("merge records out of order")
    if state != "finished":
        raise unbound("no finished merge record")
    return approved


def reviewed_head(lg: Ledger, call: Call, item: str) -> str:
    """Resolve approval once per call; retries reuse this immutable merge's answer."""
    repo, number = call.options["pr"].rsplit("#", 1)
    url = f"https://github.com/{repo}/pull/{number}"
    try:
        proc = subprocess.run(
            ["python3", "-I", str(REVIEWED_HEAD_READER), "reviewed-head",
             call.options["receipts"], url],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=LEDGER_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise Refusal(EXIT_USAGE, "row_item_decisions_reviewed_head_failed", item,
                      message=type(exc).__name__) from None
    lines = proc.stdout.splitlines()
    line = lines[0] if len(lines) == 1 else ""
    if proc.returncode == 3 and line.startswith("reviewed_head_none: "):
        return ledger_reviewed_head(lg, call, item, line)
    match = REVIEWED_HEAD_OK_RE.fullmatch(line) if proc.returncode == 0 else None
    if match is None or match[1] != repo or match[2] != number:
        raise Refusal(EXIT_USAGE, "row_item_decisions_reviewed_head_failed", item,
                      message=proc.stdout or proc.stderr or "off-grammar reader answer")
    if match[3] != call.options["head"]:
        raise Refusal(EXIT_REFUSED, "row_item_decisions_head_mismatch", item)
    return match[4]


def run_decisions_show(lg: Ledger, call: Call) -> str:
    item = need_item(lg, call.row_id)
    p = read(lg, item)
    head = call.options.get("head")
    event_key = decisions_proposed_key(item, head) if head else decisions_key(item)
    event = decisions_event(p, event_key)
    if event is None:
        if head:
            raise Refusal(EXIT_NOT_FOUND, "row_item_decisions_unreviewed", item, f"head={head}")
        if decisions_event(p, key("note", enc(item), "decisions-waiver")) is not None:
            raise Refusal(EXIT_NOT_FOUND, "row_item_decisions_waived", item)
        raise Refusal(EXIT_NOT_FOUND, "row_item_decisions_none", item)
    value = decisions_text(event)
    if value is None:
        raise Refusal(EXIT_REFUSED, "row_item_decisions_malformed", item)
    return DECISIONS_PREFIX + value


def decide_decisions(p: Projection, value: str, approved: Callable[[], str] | None = None) -> Decision:
    """Receipt first; absent PR receipts copy the approved proposal, never the caller's value."""
    receipt_key = decisions_key(p.item)
    stored = decisions_event(p, receipt_key)
    if stored is not None:
        prior = decisions_text(stored)
        if prior is not None and decisions_agree(prior, value):
            return Decision()
        raise Refusal(EXIT_REFUSED, "row_item_decisions_terminal", p.item)
    if approved is None:
        if any(e["kind"] == "item.linked" and e["payload"].get("rel") == "pr" for e in p.events):
            raise Refusal(EXIT_REFUSED, "row_item_decisions_pr_bound", p.item)
        text = DECISIONS_PREFIX + value
    else:
        head = approved()
        proposal = decisions_event(p, decisions_proposed_key(p.item, head))
        if proposal is None:
            raise Refusal(EXIT_REFUSED, "row_item_decisions_unreviewed", p.item, f"head={head}")
        prior = decisions_text(proposal)
        if prior is None or decisions_form(prior) not in ("records", "attested"):
            raise Refusal(EXIT_REFUSED, "row_item_decisions_malformed", p.item)
        if not decisions_agree(prior, value):
            raise Refusal(EXIT_REFUSED, "row_item_decisions_mismatch", p.item)
        text = proposal["payload"]["text"]
    return Decision(wants=[Want(receipt_key, "item.note", {"text": text})])


def decide_close(p: Projection, url: str | None, why: str) -> Decision:
    if p.status == "closed":
        return Decision()
    cycle = fixed(p.state_event_id if p.state_event_id is not None else p.created_event_id)
    binding = close_key(p.item, cycle, url, why)
    wants = []
    wants.append(
        Want(binding + ":note", "item.note", {"text": "closed: " + why})
    )
    if p.loop_managed:
        return Decision(wants=wants, finding=["row_item_loop_managed", p.item, "loop-close"])
    wants.append(
        Want(binding + ":state", "item.state", {"status": "closed"})
    )
    return Decision(wants=wants)


def decide_block(p: Projection, by: str, why: str | None = None) -> Decision:
    if p.status == "closed":
        raise Refusal(EXIT_REFUSED, "row_item_closed", p.item)
    wants = []
    if why is not None:
        wants.append(Want(key("block", enc(p.item), enc(by), "note"),
                          "item.note", {"text": why}))
    if p.loop_held:
        return Decision(wants=wants, finding=["row_item_loop_held", p.item])
    if p.loop_managed:
        return Decision(wants=wants, finding=["row_item_loop_managed", p.item, "loop-block"])
    if by not in p.blocked_by:
        wants.insert(0, Want(
            key("block", enc(p.item), fixed(uuid.uuid4().hex)),
            "item.state", {"status": "blocked", "blocked_by": [*p.blocked_by, by]},
        ))
    return Decision(wants=wants)


def decide_unblock(p: Projection, by: str) -> Decision:
    if p.status == "closed":
        raise Refusal(EXIT_REFUSED, "row_item_closed", p.item)
    if p.loop_held:
        return Decision(finding=["row_item_loop_held", p.item])
    if p.loop_managed:
        return Decision(finding=["row_item_loop_managed", p.item, "loop-unblock"])
    if p.status != "blocked":
        return Decision()
    if by not in p.blocked_by:
        return Decision(finding=["row_item_not_a_blocker", p.item])

    remaining = [x for x in p.blocked_by if x != by]
    status = "blocked" if remaining or p.listless_hold else "open"
    payload = {"status": status, "blocked_by": remaining}
    for field_name in ("owner", "claim"):
        if field_name in p.state_payload:
            payload[field_name] = p.state_payload[field_name]
    want = Want(key("unblock", enc(p.item), fixed(uuid.uuid4().hex)), "item.state", payload)
    finding = ["row_item_hold_kept", p.item] if not remaining and p.listless_hold else None
    return Decision(wants=[want], finding=finding)


def builder_key(item: str, round_text: str, model: str) -> str:
    return key("builder", enc(item), "r" + round_text, enc(model))


def decide_builder(p: Projection, round_text: str, model: str, text: str) -> Decision:
    """One fact per round and model: the same key and text is a no-op (W), other text a conflict."""
    return Decision(
        wants=[Want(builder_key(p.item, round_text, model), "item.note", {"text": text})]
    )


def decisions_none_key(item: str) -> str:
    return key("decisions-none", enc(item))


def decide_decisions_none(p: Projection, today: str) -> Decision:
    """The attested-empty note, once; a stored attested-empty note of any date is the same fact."""
    note_key = decisions_none_key(p.item)
    text = ATTESTED_EMPTY_TEXT.format(date=today)
    stored = next((e for e in p.events if e["idempotency_key"] == note_key), None)
    if stored is None:
        return Decision(wants=[Want(note_key, "item.note", {"text": text})])
    stored_text = stored["payload"].get("text") if stored["kind"] == "item.note" else None
    if type(stored_text) is str and decisions_agree(stored_text, text):
        return Decision()
    raise Refusal(EXIT_REFUSED, "row_item_key_conflict", note_key)


def builder_fact_valid(key_rest: str, kind: str, text: Any) -> bool:
    """A note under ``row-item:builder:<enc(item)>:`` + ``key_rest`` is a valid builder fact."""
    if kind != "item.note" or type(text) is not str:
        return False
    in_key = BUILDER_KEY_REST_RE.fullmatch(key_rest)
    in_text = BUILT_BY_RE.fullmatch(text)
    if in_key is None or in_text is None:
        return False
    harness, model, requested, _source, round_text = in_text.groups()
    return bool(
        LABEL_RE.fullmatch(harness)
        and MODEL_RE.fullmatch(model)
        and (requested == "-" or MODEL_RE.fullmatch(requested))
        and round_text == in_key[1]
        and enc(model) == in_key[2]
    )


def pr_urls_match(query: str, target: str) -> bool:
    """The same identity comparison as the pinned ledger's pr_item lookup."""
    wanted = _pull_request(query)
    return wanted is not None and wanted == _pull_request(target)


def item_facts(p: Projection, url: str) -> str:
    """``facts``'s one line, from the item's own events (the docstring's counts)."""
    prefix = key("builder", enc(p.item)) + ":"
    none_key = decisions_none_key(p.item)
    builder = malformed = decided = 0
    decisions_none = 0
    targets: set[str] = set()
    for event in p.events:
        kind = event["kind"]
        payload = event["payload"]
        event_key = event["idempotency_key"]
        text = payload.get("text") if kind == "item.note" else None
        if event_key.startswith(prefix):
            if builder_fact_valid(event_key[len(prefix):], kind, text):
                builder += 1
            else:
                malformed += 1
        if type(text) is str and text.lstrip().startswith(DECIDED_PREFIX):
            decided += 1
        if event_key == none_key and type(text) is str and decisions_form(text) == "attested":
            decisions_none = 1
        if kind == "item.linked" and payload.get("rel") == "pr" and type(payload.get("target")) is str:
            targets.add(payload["target"])
    return (
        f"facts item={p.item} builder={builder} builder_malformed={malformed} "
        f"decided={decided} decisions_none={decisions_none} pr_links={len(targets)} "
        f"pr_match={1 if any(pr_urls_match(url, t) for t in targets) else 0}"
    )


def run_facts(lg: Ledger, call: Call) -> str:
    """Resolve, read the item once (R), count its shape facts; never a write."""
    item = need_item(lg, call.row_id)
    return item_facts(read(lg, item), call.target)


def need_item(lg: Ledger, row_id: str) -> str:
    item = resolve(lg, row_id, for_ensure=False)
    if item is None:
        raise Refusal(EXIT_NOT_FOUND, "row_item_not_found", row_id)
    return item


def run_ensure(lg: Ledger, call: Call) -> Outcome:
    """Mint ``call.row_id`` when neither ``rm-<ID>`` nor ``<ID>`` exists, then
    write its notes and links once.

    A ``<rel>#<ID>`` source writes the ``also at <rel>#<ID>`` note, the key the
    roadmap importer matches a row item to its ticket by. A ``row:<ID>`` source
    (``parse_ensure_source`` gives no rel) writes no ``also at`` note: it names
    no roadmap file, and its note would make the importer read the item as
    another file's. The mint still records it as the ``item.created`` source.
    Links to ``--parent`` and ``--initiative``, and the parent's ``sub-row``
    note, are written for either form.
    """
    opts = call.options
    locator = opts["source"]
    parsed_source = parse_ensure_source(locator)
    row_source = parsed_source is not None and parsed_source[0] is None
    hook = Hook(once=True)
    parent_item = initiative_item = None
    if "parent" in opts:
        parent_item = resolve(lg, opts["parent"], for_ensure=True)
        if parent_item is None:
            raise Refusal(EXIT_REFUSED, "row_item_parent_missing", opts["parent"])
    if "initiative" in opts:
        initiative_item = resolve(lg, opts["initiative"], for_ensure=True)
        if initiative_item is None:
            raise Refusal(EXIT_REFUSED, "row_item_parent_missing", opts["initiative"])
    written = 0
    item = resolve(lg, call.row_id, for_ensure=True)
    if item is None:
        # No mint beside an item whose id differs from the row's only in case.
        refuse_case_collision(lg, call.row_id)
    would_mint = item is None and lg.read_only
    if would_mint:
        # --check: the mint is counted, not sent; a new item holds no key yet.
        item = call.row_id
        written += 1
    elif item is None:
        hook.run()
        reply = lg.new(call.row_id, opts["title"])
        if reply.ok and type(reply.data) is dict and reply.data.get("item_id") == call.row_id:
            item = call.row_id
            written += 1
        elif reply.parsed and reply.code == "conflict":
            item = resolve(lg, call.row_id, for_ensure=True)
            if item is None:
                raise Refusal(
                    EXIT_REFUSED,
                    "row_item_source_taken",
                    f"row:{call.row_id}",
                    message=reply.message,
                )
        else:
            raise Refusal(
                EXIT_USAGE,
                "row_item_ledger_failed",
                reply.code or ("unexpected_reply" if reply.parsed else "unparsable"),
                message=reply.message,
            )

    def item_wants(_p: Projection | None) -> Decision:
        wants: list[Want] = []
        if not row_source:
            wants.append(
                Want(
                    key("also-at", enc(item), fixed(sha12(locator))),
                    "item.note",
                    {"text": f"also at {locator}"},
                )
            )
        if parent_item is not None:
            wants.append(
                Want(
                    key("parent", enc(item), enc(parent_item)),
                    "item.linked",
                    {"rel": "item", "target": parent_item},
                )
            )
        if initiative_item is not None:
            wants.append(
                Want(
                    key("initiative", enc(item), enc(initiative_item)),
                    "item.linked",
                    {"rel": "item", "target": initiative_item},
                )
            )
        return Decision(wants=wants)

    if would_mint:
        outcome = Outcome(item, len(item_wants(None).wants), 0)
    else:
        outcome = write(lg, item, item_wants, hook, cas=False)
    written += outcome.written
    if parent_item is not None:

        def parent_wants(_p: Projection) -> Decision:
            return Decision(
                wants=[
                    Want(
                        key("child", enc(parent_item), enc(item), fixed(sha12(locator))),
                        "item.note",
                        {"text": f"sub-row {item} at {locator}"},
                    )
                ]
            )

        written += write(lg, parent_item, parent_wants, hook, cas=False).written
    return Outcome(item, written, outcome.rev)


def stored_relationships(p: Projection, relation: str) -> set[str]:
    prefix = key(relation, enc(p.item)) + ":"
    return {
        event["payload"]["target"] for event in p.events
        if event["idempotency_key"].startswith(prefix)
        and event["kind"] == "item.linked" and event["payload"].get("rel") == "item"
    }


def relationships_exact(p: Projection, intent: dict[str, Any]) -> bool:
    return all(stored_relationships(p, rel) == ({intent[rel]} if intent[rel] else set())
               for rel in ("parent", "initiative"))


def relationships_compatible(p: Projection, intent: dict[str, Any]) -> bool:
    return all(not stored_relationships(p, rel)
               or stored_relationships(p, rel) == ({intent[rel]} if intent[rel] else set())
               for rel in ("parent", "initiative"))


def run_file_new(lg: Ledger, call: Call) -> Outcome:
    """Own the complete filing intent by CAS before writing a spec or parent note.

    A loser can leave only its bare mint. Every stale send re-decides from a
    fresh read; an interrupted owner resumes from its immutable marker.
    """
    opts = call.options
    source = f"row:{call.row_id}"
    item = resolve(lg, call.row_id, for_ensure=True)
    if item is not None and read(lg, item).status == "closed":
        raise Refusal(EXIT_REFUSED, "row_item_closed", item)
    content = {
        "title": opts["title"], "body_md": call.body, "acceptance": opts.get("acceptance"),
        "size": opts["size"], "merge_class": opts["merge-class"],
    }
    intent = dict(content)
    for relation in ("parent", "initiative"):
        target = resolve(lg, opts[relation], for_ensure=True) if relation in opts else None
        if relation in opts and target is None:
            raise Refusal(EXIT_REFUSED, "row_item_parent_missing", opts[relation])
        intent[relation] = target
    written = 0
    hook = Hook(once=False)
    if item is None:
        refuse_case_collision(lg, call.row_id)
        hook.run()
        reply = lg.new(call.row_id, opts["title"])
        if reply.ok and type(reply.data) is dict and reply.data.get("item_id") == call.row_id:
            item = call.row_id
            written += 1
        elif reply.parsed and reply.code == "conflict":
            item = resolve(lg, call.row_id, for_ensure=True)
            if item is None:
                raise Refusal(EXIT_REFUSED, "row_item_source_taken", source, message=reply.message)
        else:
            raise Refusal(EXIT_USAGE, "row_item_ledger_failed",
                          reply.code or "unparsable", message=reply.message)
    marker_key = key("file-new", enc(item))
    marker_payload = {"text": "filed --new " + sha12(canon(intent))}
    marker_value = ("item.note", canon(marker_payload))
    marker_attempts = spec_attempts = 0
    while True:
        p = read(lg, item)
        if p.status == "closed":
            raise Refusal(EXIT_REFUSED, "row_item_closed", item)
        specs = [e for e in p.events if e["kind"] == SPEC_KIND]
        current = max(specs, key=lambda e: e["id"])["payload"] if specs else None
        equal = current is not None and all(
            current.get(name) == content.get(name) for name in SPEC_CONTENT_FIELDS)
        marker = p.keys.get(marker_key)
        if marker is not None and marker != marker_value:
            raise Refusal(EXIT_REFUSED, "row_item_spec_exists", item)
        if marker is None and current is not None:
            if not equal or not relationships_exact(p, intent):
                raise Refusal(EXIT_REFUSED, "row_item_spec_exists", item)
            break
        if marker is None:
            if not relationships_compatible(p, intent):
                raise Refusal(EXIT_REFUSED, "row_item_spec_exists", item)
            if marker_attempts >= 2:
                raise Refusal(EXIT_STALE, "row_item_stale_revision", item)
            wants = [Want(marker_key, "item.note", marker_payload)]
            for relation in ("parent", "initiative"):
                target = intent[relation]
                if target is not None:
                    wants.append(Want(key(relation, enc(item), enc(target)),
                                      "item.linked", {"rel": "item", "target": target}))
            todo = pending(p, wants)
            hook.run()
            marker_attempts += 1
            reply = lg.append_many(item, [
                {"kind": w.kind, "payload": w.payload, "idempotency_key": w.key} for w in todo
            ], p.rev)
            if reply.ok:
                written += len(todo)
                continue
        else:
            if current is not None:
                if not equal:
                    raise Refusal(EXIT_REFUSED, "row_item_spec_exists", item)
                break
            if spec_attempts >= 2:
                raise Refusal(EXIT_STALE, "row_item_stale_revision", item)
            hook.run()
            spec_attempts += 1
            reply = lg.spec_set(item, content, source, p.rev)
            if reply.ok and type(reply.data) is dict and reply.data.get("item_id") == item:
                written += int(not reply.data.get("unchanged"))
                continue
        if reply.parsed and reply.code in ("stale_revision", "conflict"):
            continue
        raise Refusal(EXIT_USAGE, "row_item_ledger_failed",
                      reply.code or "unparsable", message=reply.message)
    parent = intent["parent"]
    if parent is not None:
        note = Want(key("child", enc(parent), enc(item), fixed(sha12(source))),
                    "item.note", {"text": f"sub-row {item} at {source}"})
        written += write(lg, parent, lambda _p: Decision(wants=[note]), hook, cas=False).written
    return Outcome(item, written, p.rev)


def run_file(lg: Ledger, call: Call) -> Outcome:
    """``ensure <ID> --source row:<ID>``, then the spec: equal writes nothing, else ``spec set``.

    The spec step is a compare-and-set on the read it decided on: ``spec set``
    carries that read's revision, so an event that landed after the read
    refuses the send. Each attempt reads afresh; a second stale refusal is
    ``row_item_stale_revision``.
    """
    opts = call.options
    source = f"row:{call.row_id}"
    existing = resolve(lg, call.row_id, for_ensure=True)
    row = query_row(lg, existing)[1] if existing is not None else None
    if row is not None and row.get("status") == "closed":
        # A closed ticket keeps its id; a follow-up is filed under a new one.
        raise Refusal(EXIT_REFUSED, "row_item_closed", existing)
    ensured = run_ensure(lg, replace(call, options={**opts, "source": source}))
    item = ensured.item
    content: dict[str, Any] = {
        "title": opts["title"],
        "body_md": call.body,
        "acceptance": opts.get("acceptance"),
        "size": opts["size"],
        "merge_class": opts["merge-class"],
    }
    stale: Reply | None = None
    for _attempt in range(2):
        # Every attempt reads afresh: the send carries this read's revision, never an
        # earlier attempt's, and a close that landed after the preflight read refuses here.
        p = read(lg, item)
        if p.status == "closed":
            raise Refusal(EXIT_REFUSED, "row_item_closed", item)
        specs = [e for e in p.events if e["kind"] == "item.spec"]
        current = max(specs, key=lambda e: e["id"])["payload"] if specs else None
        if current is not None and all(
            current.get(name) == content.get(name) for name in SPEC_CONTENT_FIELDS
        ):
            return Outcome(item, ensured.written, p.rev)
        reply = lg.spec_set(item, content, source, p.rev)
        if reply.parsed and reply.code == "stale_revision":
            # An event landed after the read (an import, a close, another file): nothing
            # was written; re-decide once from a fresh read.
            stale = reply
            continue
        data = reply.data if reply.ok and type(reply.data) is dict else None
        if data is None or data.get("item_id") != item or type(data.get("unchanged")) is not bool:
            raise Refusal(
                EXIT_USAGE,
                "row_item_ledger_failed",
                reply.code or ("unexpected_reply" if reply.parsed else "unparsable"),
                message=reply.message,
            )
        event = data.get("event")
        rev = event.get("id") if type(event) is dict and type(event.get("id")) is int else p.rev
        if data["unchanged"]:
            # The revision matched, so the current spec is the one this read compared.
            return Outcome(item, ensured.written, rev)
        return Outcome(item, ensured.written + 1, rev)
    assert stale is not None
    raise Refusal(EXIT_STALE, "row_item_stale_revision", item, message=stale.message)


def current_spec(p: Projection) -> dict[str, Any]:
    """The newest ``item.spec`` in the read, checked field by field for the row-lines file."""
    specs = [e for e in p.events if e["kind"] == "item.spec"]
    if not specs:
        raise Refusal(EXIT_REFUSED, "row_item_no_spec", p.item)
    payload = max(specs, key=lambda e: e["id"])["payload"]

    def unreadable(name: str) -> Refusal:
        return Refusal(EXIT_REFUSED, "row_item_spec_unreadable", p.item, name)

    def text(name: str, *, one_line: bool) -> str:
        value = payload.get(name)
        if type(value) is not str or not value.strip():
            raise unreadable(name)
        if one_line and value.splitlines() != [value]:
            raise unreadable(name)
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise unreadable(name) from None
        return value

    version = payload.get("version")
    if type(version) is not int or version < 1:
        raise unreadable("version")
    spec = {
        "version": version,
        "title": text("title", one_line=True),
        "body_md": text("body_md", one_line=False),
        "acceptance": None,
    }
    if payload.get("acceptance") is not None:
        spec["acceptance"] = text("acceptance", one_line=False)
    for name, allowed in (("size", FILE_SIZES), ("merge_class", SPEC_MERGE_CLASSES)):
        if payload.get(name) not in allowed:
            raise unreadable(name)
        spec[name] = payload[name]
    return spec


def render_row_lines(item: str, spec: dict[str, Any]) -> str:
    """The row-lines file: the docstring's grammar, the body byte for byte."""
    text = (
        f"Ledger item {item} spec version {spec['version']}\n\n{spec['title']}\n\n"
        f"Size: {spec['size']}\nMerge class: {spec['merge_class']}\n\n"
    ) + spec["body_md"]
    if not text.endswith("\n"):
        text += "\n"
    if spec["acceptance"] is not None:
        text += "\nAcceptance: " + spec["acceptance"]
        if not text.endswith("\n"):
            text += "\n"
    return text


def write_out(path: str, text: str, db: str) -> None:
    """Write ``path`` whole, never into the ledger's directory: its directory is opened
    and checked (``open_out_dir``), then a new file and a rename over ``path``'s name,
    both through that descriptor, so the directory checked is the one written."""
    data = text.encode("utf-8")
    name = os.path.basename(path)
    dir_fd = open_out_dir(path, db, need_ledger=True)
    try:
        tmp = f".{name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(tmp, flags, 0o644, dir_fd=dir_fd)
        except OSError as exc:
            raise Refusal(EXIT_USAGE, "row_item_out_unwritable", path, message=str(exc)) from None
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except OSError as exc:
            try:
                os.unlink(tmp, dir_fd=dir_fd)
            except OSError:
                pass
            raise Refusal(EXIT_USAGE, "row_item_out_unwritable", path, message=str(exc)) from None
    finally:
        os.close(dir_fd)


def run_row_lines(lg: Ledger, call: Call) -> tuple[str, int]:
    """Read the item once (R), render its current spec, write ``--out``."""
    item = need_item(lg, call.row_id)
    spec = current_spec(read(lg, item))
    write_out(call.options["out"], render_row_lines(item, spec), call.db)
    return item, spec["version"]


def pr_child(lg: Ledger, verb: str, url: str, *args: str) -> str:
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(ROOT / "scripts" / "row_pr_link.py"), verb,
             "--db", lg.db, "--pr", url, *args],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=LEDGER_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        raise Refusal(EXIT_REFUSED, "pr_item_lookup_failed") from None
    if proc.returncode:
        name = proc.stderr.strip()
        raise Refusal(EXIT_REFUSED, name if re.fullmatch(r"[a-z_]+", name) else "pr_item_lookup_failed")
    return proc.stdout.strip()


def run_pr_link(lg: Ledger, item: str, url: str, hook: Hook) -> Outcome:
    # Advisory only. The child repeats this lookup inside append's transaction.
    pr_child(lg, "lookup", url)
    p = read(lg, item)
    decision = decide_link(p, "pr", url)
    if decision.finding:
        return Outcome(item, 0, p.rev, decision.finding)
    hook.run()
    try:
        data = json.loads(pr_child(
            lg, "link", url, "--item", item, "--key", link_want(item, "pr", url).key,
            "--harness", lg.harness, "--agent", lg.agent,
        ))
    except Refusal as exc:
        if exc.name == "row_item_loop_managed":
            return Outcome(item, 0, p.rev, ["row_item_loop_managed", item, "loop-pr"])
        raise
    return Outcome(item, data["written"], data["rev"])


def run_verb(lg: Ledger, call: Call) -> Outcome:
    if call.verb == "ensure":
        return run_ensure(lg, call)
    if call.verb == "file":
        if "new" in call.options:
            return run_file_new(lg, call)
        return run_file(lg, call)
    item = need_item(lg, call.row_id)
    opts = call.options
    hook = Hook(once=False)
    if call.verb in ("claim", "renew"):
        renew = call.verb == "renew"
        return write(lg, item, lambda p: decide_lease(p, opts["seat"], call.ttl, renew=renew), hook)
    if call.verb == "release":
        return write(lg, item, lambda p: decide_release(p, opts["from"], opts["to"]), hook)
    if call.verb == "link-pr":
        return run_pr_link(lg, item, call.target, hook)
    if call.verb == "link-branch":
        return write(lg, item, lambda p: decide_link(p, "branch", call.target), hook)
    if call.verb == "link-session":
        return write(lg, item, lambda p: decide_link(p, "session", call.target), hook)
    if call.verb == "note":
        return write(lg, item, lambda p: decide_note(p, opts["key"], call.target), hook)
    if call.verb == "decisions-propose":
        return write(lg, item, lambda p: decide_decisions_propose(p, call.target, opts["head"]), hook)
    if call.verb == "decisions":
        approved = None
        if "pr" in opts:
            answer: str | None = None

            def approved() -> str:
                nonlocal answer
                if answer is None:
                    answer = reviewed_head(lg, call, item)
                return answer

        return write(lg, item, lambda p: decide_decisions(p, call.target, approved), hook)
    if call.verb == "close":
        return write(lg, item, lambda p: decide_close(p, opts.get("pr"), opts["why"]), hook)
    if call.verb == "block":
        return write(lg, item, lambda p: decide_block(p, opts["by"], opts.get("why")), hook)
    if call.verb == "unblock":
        return write(lg, item, lambda p: decide_unblock(p, opts["by"]), hook)
    if call.verb == "builder":
        return write(
            lg,
            item,
            lambda p: decide_builder(p, opts["round"], call.model, call.target),
            hook,
            cas=False,
        )
    if call.verb == "decisions-none":
        today = now_utc().strftime("%Y-%m-%d")
        return write(lg, item, lambda p: decide_decisions_none(p, today), hook, cas=False)
    raise usage(f"unknown verb {call.verb!r}")


def report(lg: Ledger, verb: str, outcome: Outcome) -> None:
    """The status line, then the card footer; a finding is one stderr line."""
    if lg.read_only:
        if outcome.finding:
            print(one_line(*outcome.finding), file=sys.stderr)
        status = f"check would-write={outcome.written}" if outcome.written else "check no-op"
        sys.stdout.write(f"row-item {verb} {outcome.item}: {status}\n")
        return
    card = lg.card(outcome.item)
    footer = card.data.get("footer") if card.ok and type(card.data) is dict else None
    if type(footer) is not str or not footer or footer.splitlines() != [footer]:
        raise Refusal(EXIT_USAGE, "row_item_read_failed", outcome.item, message=card.message)
    if outcome.finding:
        print(one_line(*outcome.finding), file=sys.stderr)
        status = f"finding {outcome.finding[0]}"
    elif outcome.written:
        status = f"written={outcome.written} revision={outcome.rev}"
    else:
        status = f"no-op revision={outcome.rev}"
    sys.stdout.write(f"row-item {verb} {outcome.item}: {status}\n{footer}\n")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] in (["-h"], ["--help"]):
        sys.stdout.write(__doc__.split("\n\n")[1] + "\n")
        return EXIT_OK
    try:
        verb, positionals, options = parse_args(argv)
        call = validate(verb, positionals, options)
        if verb == "row-lines":
            # A read only: the read-only open, never a write, no card footer. The read
            # and --out's guard use one path, the database as the ledger resolves it.
            resolved = resolved_db(call.db)
            if resolved is not None:
                call = replace(call, db=str(resolved))
            item, version = run_row_lines(ReadOnlyLedger(call.db, call.harness, call.agent), call)
            sys.stdout.write(f"row-item row-lines {item}: spec version {version}\n")
            return EXIT_OK
        if verb == "facts":
            # A read only, through the read-only open; one line, no card footer.
            line = run_facts(ReadOnlyLedger(call.db, call.harness, call.agent), call)
            sys.stdout.write(line + "\n")
            return EXIT_OK
        if verb == "decisions-show":
            line = run_decisions_show(ReadOnlyLedger(call.db, call.harness, call.agent), call)
            sys.stdout.write(line + "\n")
            return EXIT_OK
        lg = (ReadOnlyLedger if call.check else Ledger)(call.db, call.harness, call.agent)
        outcome = run_verb(lg, call)
        report(lg, verb, outcome)
        return EXIT_OK
    except Refusal as refusal:
        print(refusal.line(), file=sys.stderr)
        # facts refuses with exit 2 whatever the reason, so a caller tells a read
        # that answered (exit 0) from one that did not by the status alone.
        return EXIT_USAGE if argv[:1] == ["facts"] else refusal.code
    except Exception as exc:  # fail closed, still one line
        print(one_line("row_item_internal", type(exc).__name__, message=str(exc)), file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
