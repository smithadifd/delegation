"""grant_writer.py: the grant child, one request on one admitted ledger.

    python3 -I -B skills/orchestrate/grant_writer.py grants      (stdin JSON)

grant_records.request() runs this in a fresh interpreter. Success is one JSON
object on standard output, exit 0; a refusal is one named line on standard
error, exit 3; any other command line is a usage line, exit 2.

The ledger runtime is always the ledger-hooks plugin the `ledger` on PATH
belongs to. Grants never take the publication writer's runtime context.

The helpers receipt publication also uses (the plugin lookup, the review-gate
loader, the guard patterns and the item grammar) come from
scripts/review_records.py of this checkout. That file loads nothing from here.
"""
from __future__ import annotations

from functools import lru_cache
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
RECORDS = HERE.parents[1] / "scripts" / "review_records.py"
EXIT_USAGE = 2


@lru_cache(maxsize=1)
def records_writer() -> Any:
    """scripts/review_records.py of this checkout, loaded by file location."""
    spec = importlib.util.spec_from_file_location("grant_review_records", RECORDS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def grant_request(request: dict, *, store_check=None, plugin_check=None) -> dict:
    """One child, one admitted ledger; no body text or caller-supplied election ids.

    The launch evaluates the merge's round_cap on a prospective counted receipt,
    not on the counted total or on past receipts. Only its event source differs:
    no receipt exists yet at launch. standing and round_cap remain vendored.
    """
    database = request.get("database")
    if not database:
        raise RuntimeError("records_unavailable: LEDGER_DB is unset or empty")
    shared = records_writer()
    plugin = shared.plugin_ledger()
    if plugin is None:
        raise RuntimeError("ledger_plugin_missing: ledger command or plugin manifest missing")
    os.environ["PYTHONPATH"] = str(plugin[1])
    rg = shared.review_gate()
    check = rg.store.StoreCheck.shipped() if store_check is None else store_check
    records = rg.ledger_records.LedgerRecords(
        database, plugin_check=plugin_check, guard_patterns=shared.toolkit_guard_patterns())
    check.check(records.database_paths())
    command = request.get("command")
    if command == "design":
        spec = importlib.util.spec_from_file_location(
            "grant_records", HERE / "grant_records.py"
        )
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        grant_id = helper.design_exception_grant_id(request["row"], request["digest"])
        try:
            proof = rg.records.ask_grant(records, grant_id, "design_exception_not_granted", request["row"])
        except rg.refusal.Refusal as exc:
            if exc.name == "grant_lookup_failed":
                rg.refusal.refuse("records_unavailable", exc.detail)
            raise
        return {"grant_id": proof.grant_id, "deciding_event_id": proof.deciding_event_id}
    if command == "audit":
        grants_module = rg.ledger_runtime.ledger_module("verbs.grants")
        with records._open() as lg:
            _revision, grants = grants_module.read_grants(lg)
            return {
                "cites": [{"event": e.id, **e.payload}
                          for e in lg.events(kind="review.grant-cite") if e.payload_version == 1],
                "grants": [{"grant_id": g.grant_id, "deciding_event_id": g.deciding_event_id}
                           for g in grants if g.grant_id.startswith("grant:review-round:")
                           and g.status == grants_module.STANDING],
            }
    pr = rg.grammar.parse_pr_url(request.get("url"))
    repo = f"{pr.owner}/{pr.repo}".casefold()
    number = request.get("round")
    if type(number) is not int or number < 1:
        rg.refusal.refuse("round_invalid", "round must be a positive integer")
    item = request.get("item")
    if not isinstance(item, str) or not shared.item_valid(item):
        rg.refusal.refuse("item_invalid", "item must be a valid ledger item")
    receipts = rg.ledger_runtime.ledger_module("receipts")
    if command == "round-cap":
        from types import SimpleNamespace

        class ProspectiveRound(rg.ledger_records.LedgerRecords):
            def _events(self, lg, subject, item, *, current=True):
                return [SimpleNamespace(
                    id=0, kind="prospective-review-round", payload_version=1,
                    payload={"round": number, "counts_toward_cap": True, "verdict": "approved"},
                )]

        proposed = ProspectiveRound(
            database, plugin_check=plugin_check, guard_patterns=shared.toolkit_guard_patterns())
        with records._open() as lg:
            receipts._require_pr_item(lg, item, repo, pr.number)
        subject = rg.records.Subject(pr.url, repo, pr.number, "", "", "", (item,))
        _events, evidence = proposed.round_cap(subject, item)
        proof = evidence[0][-1]
        return {"grant_id": proof.grant_id, "deciding_event_id": proof.deciding_event_id}
    if command == "cite":
        fields = dict(repo=repo, pr=pr.number, round=number, scope=request.get("scope"))
        if request.get("dry_run"):
            with records._open() as lg:
                receipts._require_pr_item(lg, item, repo, pr.number)
                grant = rg.ledger_runtime.ledger_module("verbs.grants").standing(
                    lg, rg.ledger_runtime.ledger_module("verbs.grants").REVIEW_ROUND_GRANT_ID
                )
                payload = dict(fields, grant_id=grant.grant_id, grant_event_id=grant.deciding_event_id)
                rg.ledger_runtime.ledger_module("schema").validate_payload("review.grant-cite", payload)
                receipts._refuse_credentials(payload, item, {})
            return {"dry_run": True}
        with rg.receipt_writer.admitted_writer(records, check) as lg:
            event = receipts.write_grant_cite(lg, item, **fields, harness="review")
        return {"event": event.id}
    rg.refusal.refuse("grant_command_invalid", "unknown grant operation")


def grant_main() -> int:
    try:
        result = grant_request(json.load(sys.stdin))
    except Exception as exc:
        name = getattr(exc, "name", getattr(exc, "code", None))
        if name is not None:
            detail = " ".join(str(getattr(exc, "detail", str(exc))).split())
            print(f"{name}: {detail}" if detail else name, file=sys.stderr)
        elif isinstance(exc, RuntimeError) and re.match(r"^[a-z_]+: ", str(exc)):
            print(str(exc), file=sys.stderr)
        else:
            print("records_unavailable: grant operation failed", file=sys.stderr)
        return 3
    print(json.dumps(result))
    return 0


def main(argv: list[str] | None = None) -> int:
    # The checkout may sit inside a reviewed worktree, which must stay clean.
    sys.dont_write_bytecode = True
    if (sys.argv[1:] if argv is None else argv) != ["grants"]:
        print("usage: grant_writer.py grants", file=sys.stderr)
        return EXIT_USAGE
    return grant_main()


if __name__ == "__main__":
    raise SystemExit(main())
