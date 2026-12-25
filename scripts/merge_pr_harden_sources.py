#!/usr/bin/env python3
"""Predict the inner records hardening stage before preparing a merge.

Usage: merge_pr_harden_sources.py PR_URL FULL_HEAD_SHA --items ID[,ID...]
       merge_pr_harden_sources.py open-records PR_URL FULL_HEAD_SHA --items ID[,ID...]
--items is required and names exactly the items the intended merge closes,
using the merge gate's grammar and exclusions. LEDGER_DB is required.

Each effective current-head document harden prints:
    harden: <PR item>:harden:<resolved origin id> child=<ids or missing>
For each distinct missing source, print (but never execute) a recipe:
    ledger new --type ticket --source '<PR item>:harden:<resolved origin id>' --title '<title>'
    ledger link '<the id ledger new prints>' --rel child-of --target '<PR item>'
    <one sentence: when the next command may be run>
    <this folder>/row-item.sh close '<the id ledger new prints>' --why 'fixed at reviewed head <sha>' ...
Replace the quoted id placeholder with the id ledger new prints. If that exact
source already belongs to an item, name it in a ledger link --move command
instead, followed by the same sentence and close command; never recreate it or
change its title. If --items closes that item, explain that coverage requires
removing it from --items or deferring the merge, and print no close command.
The close command is for a carried finding whose fix is in this head. A closed
record still covers its finding, and the command adds no pull request link,
which would stop it covering. row-item.sh names an rm-<ID> item as <ID>; an id
it cannot name gets no close command. It has no exact-id form: given <ID> it
takes rm-<ID> whenever that item exists. A record <ID> beside an rm-<ID> would
get the wrong item closed, so one line replaces the sentence and the command:
    close_target_mismatch: no close command for finding record <ID>: row-item.sh would close rm-<ID> instead
Every argument is shell-quoted independently; source prefixes must not be
shortened. Any number of qualifying children covers a source; children closed
by --items do not count.

A covering-child answer predicts only the inner hardening stage, not the whole
shadow verdict: unrelated-head substitution and the other records stages are
separate. A merge whose port-shape child is missing records a disagree in the
shadow. Only diagnosed retry classes with a fix on toolkit origin/main may be
replayed; missing evidence still disagrees, and errors/exclusions retain its
streak breaker until an actual agree. This helper remains advisory. Rerun after
any receipt, head or items change, including concurrent writes. It has no irreversible step:
all ledger and GitHub operations are reads, and reruns only recompute answers.
The pinned read-only SQLite reader may create database-named -wal and -shm
coordination files; no application files or ledger events are written, and
database bytes remain unchanged. Do not force immutable reads: a concurrent
writer's WAL must remain visible.
Exit 0: covered (or no hardens); 1: missing children; 2: cannot decide, no recipes.

open-records is what merge-pr.sh runs after a confirmed merge. It reads only the
ledger, never GitHub, and prints one line for each finding record that is not
closed, in creation order:
    merge-pr: open finding record: <record id> of ticket <ticket id>
A finding record of ticket T is an item whose creation source is T, then
`:harden:`, then a non-empty id; no link is needed. The tickets are those in
--items and the one linked to the pull request. When that one cannot be looked
up, the --items tickets are still read and a last line says so:
    merge-pr: open finding records could not be listed for the ticket linked to
    this pull request: <reason>
(one line). Exit 0: read; 2: nothing could be read, nothing on stdout.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shlex
import shutil
import sys
from types import SimpleNamespace

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import merge_pr_context as context
from merge_pr_records import SettlingRecords
from review_records import toolkit_guard_patterns

RG = context.RG

NEW_ID = "<the id ledger new prints>"
CLOSE_RULE = ("Run the next command only for a finding carried from an earlier round whose fix you have "
              "checked in this head; leave the record of a finding first raised at this head open.")


def admitted(argv, environ, store_check, plugin_check):
    """The parsed arguments and the checked read-only records reader."""
    args = context.parse(["merge", *argv])
    database = environ.get("LEDGER_DB")
    if not database:
        RG.refusal.refuse("records_unavailable", "LEDGER_DB is required")
    environ["PYTHONPATH"] = context.plugin_root(environ)
    records = SettlingRecords(database, plugin_check=plugin_check, guard_patterns=toolkit_guard_patterns())
    store_check.check(records.database_paths())
    return args, records


def new_record_id(source):
    """The id `ledger new` derives from a source when it is given no --id."""
    return "it-" + hashlib.sha256(f"item.created:{source}".encode()).hexdigest()[:12]


def close_recipe(record, head, items, placeholder=None):
    """The rule sentence and the row tool's close command for exactly this record.

    Nothing for an id that tool cannot name, and one refusal line when it would
    close another of the ledger's items. A placeholder is printed for the id.
    """
    # row-item.sh refuses an rm- id; given <ID> it takes rm-<ID> when that exists, else <ID>.
    name = record.removeprefix("rm-")
    if not context.closable_item(name):
        return ()
    target = f"rm-{name}" if f"rm-{name}" in items else name
    if target != record:
        return (f"close_target_mismatch: no close command for finding record {record}: "
                f"row-item.sh would close {target} instead",)
    command = (str(Path(__file__).resolve().with_name("row-item.sh")), "close", placeholder or name,
               "--why", f"fixed at reviewed head {head}", "--harness", "seat", "--agent", "harden-recipe")
    return CLOSE_RULE, shlex.join(command)


def open_records(argv, *, environ, store_check, out, err, plugin_check=None):
    try:
        args, records = admitted(argv, environ, store_check, plugin_check)
        tickets, unlisted = list(args.items), None
        with records._open() as lg:
            try:
                linked = RG.ledger_runtime.ledger_module("receipts").pr_item(lg, args.url)
            except RG.ledger_runtime.ledger_module("verbs").CliError as exc:
                unlisted = exc.code
            else:
                if linked not in tickets:
                    tickets.append(linked)
            created = lg.events(kind="item.created")
            closed = {row["item_id"] for row in lg.items() if row["status"] == "closed"}
    except RG.refusal.Refusal as exc:
        err.write(exc.line() + "\n")
        return 2
    except Exception as exc:
        err.write(f"internal_error: {type(exc).__name__}: {exc}\n")
        return 2
    for event in created:
        source = event.payload.get("source")
        if not isinstance(source, str) or event.item_id in closed:
            continue
        for ticket in tickets:
            prefix = f"{ticket}:harden:"
            if source.startswith(prefix) and source != prefix:
                out.write(f"merge-pr: open finding record: {event.item_id} of ticket {ticket}\n")
    if unlisted is not None:
        out.write("merge-pr: open finding records could not be listed for the ticket linked to "
                  f"this pull request: {unlisted}\n")
    return 0


def run(argv, *, environ, gh, store_check, out, err, plugin_check=None):
    try:
        args, records = admitted(argv, environ, store_check, plugin_check)
        # The same state gate, file reader, digest and Subject construction as
        # the merge entry's sequencer; no duplicate GitHub/subject convention.
        state = SimpleNamespace(args=args, gh=gh)
        RG.gate.stage_state_read(state)
        item = records.item(state.subject)
        entries = records.hardening_sources(state.subject, item)
        with records._open() as lg:
            items = {row["item_id"] for row in lg.items()}
    except RG.refusal.Refusal as exc:
        err.write(exc.line() + "\n")
        return 2
    except Exception as exc:
        err.write(f"internal_error: {type(exc).__name__}: {exc}\n")
        return 2

    # Complete all verification before emitting any actionable recipe.
    missing = set()
    for entry in entries:
        source, children = entry["source"], entry["children"]
        out.write(f"harden: {source} child={','.join(children) if children else 'missing'}\n")
        if children or source in missing:
            continue
        missing.add(source)
        existing = entry["existing_item"]
        if existing in state.subject.items:
            out.write(f"source {source} cannot be covered while {existing} is in the items set; "
                      f"remove {existing} from --items or defer this merge.\n")
            continue
        if existing is not None:
            command = ("ledger", "link", existing, "--rel", "child-of", "--target", item, "--move")
            out.write(" ".join(shlex.quote(arg) for arg in command) + "\n")
            for line in close_recipe(existing, args.sha, items):
                out.write(line + "\n")
            continue
        title = f"Harden {entry['finding_id']}"
        for command in (
            ("ledger", "new", "--type", "ticket", "--source", source, "--title", title),
            ("ledger", "link", NEW_ID, "--rel", "child-of", "--target", item),
        ):
            out.write(" ".join(shlex.quote(arg) for arg in command) + "\n")
        for line in close_recipe(new_record_id(source), args.sha, items, NEW_ID):
            out.write(line + "\n")
    return int(bool(missing))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["open-records"]:
        return open_records(argv[1:], environ=os.environ, store_check=RG.store.StoreCheck.shipped(),
                            out=sys.stdout, err=sys.stderr)
    return run(argv, environ=os.environ,
               gh=RG.gh.GhTransport(shutil.which("gh")), store_check=RG.store.StoreCheck.shipped(),
               out=sys.stdout, err=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
