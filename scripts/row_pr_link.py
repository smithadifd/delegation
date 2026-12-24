#!/usr/bin/env python3
"""Isolated PR admission using the pinned review-gate lookup and vendored ledger.

Each invocation opens one ledger only. The advisory lookup never authorizes a
write: append's precondition repeats it under BEGIN IMMEDIATE, serializing with
review-gate item and other link-pr writers. A stopped append rolls back; a retry
of a committed link writes nothing, including equivalent short-form links.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

LIB = Path(__file__).resolve().parents[1] / "skills" / "_lib"
sys.path.insert(0, str(LIB))
from review_gate_loader import load_review_gate  # noqa: E402
from ledger.store import open_ledger, open_ledger_readonly  # noqa: E402
from ledger.verbs import CliError, compose_actor  # noqa: E402
from ledger.session_model import resolve_model  # noqa: E402


class AlreadyLinked(Exception):
    pass


def link(lg, rg, item, url, key, harness, agent):
    actor = compose_actor(os.environ.get("LEDGER_OPERATOR") or None, agent or None)
    session = os.environ.get("LEDGER_SESSION") or None
    model = resolve_model(lg.path, session, os.environ.get("LEDGER_MODEL") or None)

    def unlinked(conn):
        linked = rg.pr_item._lookup(lg, url)
        if linked is not None and linked != item:
            rg.refusal.refuse("pr_item_link_conflict", "another item links this pull request")
        if linked == item:
            raise AlreadyLinked
        if lg.is_loop_managed(item):
            rg.refusal.refuse("row_item_loop_managed", "the loop owns this item's pull request link")

    try:
        with lg.transaction():
            # append returns an existing key before its precondition. Check
            # repeats here too, under the same write lock, to report no-op.
            unlinked(None)
            event = lg.append(kind="item.linked", item_id=item,
                              payload={"rel": "pr", "target": url}, idempotency_key=key,
                              harness=harness, actor=actor, session=session, model=model,
                              precondition=unlinked)
            return {"written": 1, "rev": event.id}
    except AlreadyLinked:
        return {"written": 0, "rev": max(e.id for e in lg.events(item_id=item))}


def resolve(database, url, item=None, *, harness="review", agent=None):
    rg = load_review_gate()
    with open_ledger_readonly(database) as lg:
        if item is not None and lg.item(item) is None:
            rg.refusal.refuse("item_unknown", "the requested item does not exist")
        linked = rg.pr_item._lookup(lg, url)
        if linked is not None:
            if item is not None and linked != item:
                rg.refusal.refuse("pr_item_conflict", "another item links this pull request")
            return linked
        if item is None:
            rg.refusal.refuse("pr_item_missing", "no item links this pull request; pass --item or run review-gate item")
        if lg.is_loop_managed(item):
            rg.refusal.refuse("pr_item_conflict", "the loop owns this item's pull request link")
    key = "review:pr-link:" + hashlib.sha256((item + "\n" + url).encode()).hexdigest()
    try:
        with open_ledger(database) as lg:
            link(lg, rg, item, url, key, harness, agent)
    except rg.refusal.Refusal as exc:
        if exc.name in ("pr_item_link_conflict", "row_item_loop_managed"):
            rg.refusal.refuse("pr_item_conflict", "another writer changed pull request admission")
        raise
    return item


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("verb", choices=("lookup", "link", "resolve"))
    parser.add_argument("--db", required=True)
    parser.add_argument("--pr", required=True)
    parser.add_argument("--item")
    parser.add_argument("--key")
    parser.add_argument("--harness", default="review")
    parser.add_argument("--agent", default=os.environ.get("LEDGER_AGENT"))
    args = parser.parse_args()
    try:
        rg = load_review_gate()
        if args.verb == "resolve":
            print(resolve(args.db, args.pr, args.item, harness=args.harness, agent=args.agent))
        elif args.verb == "lookup":
            with open_ledger_readonly(args.db) as lg:
                print(rg.pr_item._lookup(lg, args.pr) or "")
        else:
            if not args.item or not args.key:
                parser.error("link needs --item and --key")
            with open_ledger(args.db) as lg:
                print(json.dumps(link(lg, rg, args.item, args.pr, args.key, args.harness, args.agent)))
        return 0
    except CliError as exc:
        print(exc.code, file=sys.stderr)
        return 3
    except Exception as exc:
        print(getattr(exc, "name", "pr_item_lookup_failed"), file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
