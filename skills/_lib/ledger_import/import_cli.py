"""Selective import verb: ``ledger import --plan`` / ``--apply``.

The import verb reads personal markdown roadmaps, so it lives outside the
ledger. It is a ledger plugin verb module: ``ledger_plugins.MODULES`` lists
it, and the ``scripts/ledger`` launcher passes that list to the shared CLI.
``main`` here is the shared CLI with only this verb added.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from ledger import cli
from ledger_import.importer import (
    ALSO_AT_KEY_PREFIX, DEFAULT_ROADMAP_EXCLUDES, ImportSelectionError, RoadmapParserUnsetError,
    also_at_locators, apply_data, apply_plan, attach_initiative_links, build_plan,
    format_apply, format_plan, parse_only_ids, plan_data,
    select_only,
)
from ledger.verbs import (
    EXIT_NOT_FOUND,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_USAGE,
    CliError,
    Context,
    Result,
    Verb,
    actor_kwargs,
    open_db,
)
from ledger.store import _recorded_versions, _refuse_unknown_versions, load_migrations

# ``--apply`` ran to the end and reported a non-empty ``errors`` list, and
# the output names each error. An ``also at`` note conflict refuses the
# whole apply before it writes anything; otherwise what it could write is
# written. Ambiguous items are listed, not errors, and exit 0. The vendored
# ledger's shared codes stop at 5 (EXIT_STALE).
EXIT_APPLY_ERRORS = 6
APPLY_ERRORS_CODE = "apply_errors"

EXIT_STATUS_HELP = (
    "exit status: 0 when the run completes; ambiguous items alone exit 0 "
    f"(they are listed, not failures). {EXIT_APPLY_ERRORS} ({APPLY_ERRORS_CODE}) "
    "when --apply completes but reports a non-empty errors list (the "
    "'# errors' section, JSON 'errors'). An also-at note conflict refuses "
    "the whole apply, which writes nothing; otherwise what it could write "
    "is written. 1 not found, 2 usage, "
    "3 refused, as for every ledger verb."
)


def add_arguments(parser) -> None:
    parser.epilog = EXIT_STATUS_HELP
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="print mapping; write nothing")
    mode.add_argument(
        "--apply", action="store_true",
        help=f"append imported events and emit stubs; exit {EXIT_APPLY_ERRORS} on apply errors",
    )
    parser.add_argument("--needs-you", dest="needs_you", help="open/held asks path")
    parser.add_argument("--memory", help="standing-election shard file or directory")
    parser.add_argument("--topics", help="topics directory")
    parser.add_argument("--roadmaps", help="curated roadmap markdown directory; tickets require heading or table IDs")
    parser.add_argument("--roadmaps-exclude", action="append", default=[], metavar="GLOB",
                        help="exclude roadmap filename glob; repeatable")
    parser.add_argument("--roadmaps-no-default-excludes", action="store_true",
                        help="override the default roadmap filename exclusions")
    parser.add_argument(
        "--only", action="append", default=None, metavar="ID",
        help="import only these plan ids (comma-separated or repeatable)",
    )
    parser.add_argument(
        "--link", metavar="INITIATIVE",
        help="link each imported item to this initiative (rel=item)",
    )


def _existing_file(value: str | None, *, label: str) -> Path | None:
    if value is None:
        return None
    path = Path(value)
    if not path.is_file():
        raise CliError(f"{label} not found: {path}", code="not_found", exit_code=EXIT_NOT_FOUND)
    return path


def _existing_dir(value: str | None, *, label: str) -> Path | None:
    if value is None:
        return None
    path = Path(value)
    if not path.is_dir():
        raise CliError(f"{label} not found: {path}", code="not_found", exit_code=EXIT_NOT_FOUND)
    return path


def _memory_path(value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value)
    if path.is_dir():
        shard = path / "MEMORY.decisions.md"
        if not shard.is_file():
            raise CliError(
                f"memory shard not found: {shard}",
                code="not_found",
                exit_code=EXIT_NOT_FOUND,
            )
        return shard
    if not path.is_file():
        raise CliError(f"memory shard not found: {path}", code="not_found", exit_code=EXIT_NOT_FOUND)
    return path


def run(args, ctx: Context) -> Result:
    # Let argparse reject unknown options before reporting a missing mode.
    if not (args.plan or args.apply):
        raise CliError(
            "one of the arguments --plan --apply is required",
            code="usage",
            exit_code=EXIT_USAGE,
        )
    only_ids: list[str] = []
    if args.only:
        only_ids = parse_only_ids(args.only)
        if not only_ids:
            raise CliError(
                "empty --only selector",
                code="usage",
                exit_code=EXIT_USAGE,
            )
    needs_you = _existing_file(args.needs_you, label="needs-you")
    memory = _memory_path(args.memory)
    topics = _existing_dir(args.topics, label="topics")
    roadmaps = _existing_dir(args.roadmaps, label="roadmaps")
    existing_items = _existing_items(ctx) if Path(ctx.db).exists() else {}
    # Stored events let the plan seed missing asks and repair item state:
    # held entries, and standing elections an earlier import left open.
    wants_events = needs_you is not None or memory is not None
    existing_events = _existing_events(ctx) if wants_events and Path(ctx.db).exists() else {}
    # Current spec hashes let the plan say whether apply writes a version.
    existing_specs = (
        _existing_specs(ctx) if roadmaps is not None and Path(ctx.db).exists() else {}
    )
    # Import-made Depends-on links let the plan say which are already written.
    existing_depends = (
        _existing_depends(ctx) if roadmaps is not None and Path(ctx.db).exists() else {}
    )
    try:
        plan = build_plan(
            needs_you=needs_you,
            memory=memory,
            topics=topics,
            roadmaps=roadmaps,
            existing_items=existing_items,
            existing_events=existing_events,
            roadmaps_exclude=(
                () if args.roadmaps_no_default_excludes else DEFAULT_ROADMAP_EXCLUDES
            ) + tuple(args.roadmaps_exclude),
            roadmap_parser_path=ctx.roadmap_parser,
            existing_specs=existing_specs,
            existing_depends=existing_depends,
        )
    except RoadmapParserUnsetError as exc:
        raise CliError(
            str(exc), code="roadmap_parser_unset", exit_code=EXIT_REFUSED,
        ) from None
    if args.link:
        identity = existing_items.get(args.link)
        if identity is None or identity.get("type") != "initiative":
            raise CliError(
                f"initiative not found: {args.link}",
                code="not_found",
                exit_code=EXIT_NOT_FOUND,
            )
    if only_ids:
        try:
            select_only(
                plan, only_ids,
                existing_ids=existing_items,
                existing_events=existing_events,
            )
        except ImportSelectionError as exc:
            raise CliError(str(exc), code="not_found", exit_code=EXIT_NOT_FOUND) from None
    if args.link:
        attach_initiative_links(plan, args.link)
    if args.plan:
        return Result(data=plan_data(plan), text=format_plan(plan))
    if not ctx.harness:
        raise CliError(
            "LEDGER_HARNESS is required for writes",
            code="missing_harness",
            exit_code=EXIT_REFUSED,
        )
    lg = open_db(ctx, write=True)
    try:
        result = apply_plan(lg, plan, actor_kwargs(ctx))
    finally:
        lg.close()
    return Result(
        data=apply_data(plan, result), text=format_apply(plan, result),
        exit_code=EXIT_APPLY_ERRORS if result.errors else EXIT_OK,
    )


def _existing_items(ctx: Context) -> dict[str, dict[str, Any]]:
    """Read created item identities without invoking store migrations or WAL setup."""
    path = Path(ctx.db).resolve()
    conn: sqlite3.Connection | None = None
    try:
        sidecars_exist = any(path.with_name(path.name + suffix).exists()
                             for suffix in ("-wal", "-shm"))
        mode = "?mode=ro" if sidecars_exist else "?mode=ro&immutable=1"
        conn = sqlite3.connect(path.as_uri() + mode, uri=True, isolation_level=None)
        # One read transaction: the version check and the reads it guards
        # see the same snapshot, so a newer migration committed between
        # them is never read.
        conn.execute("BEGIN")
        _refuse_unknown_versions(_recorded_versions(conn), load_migrations())
        rows = conn.execute(
            "SELECT item_id, kind, payload, channel, provenance_class, idempotency_key "
            "FROM events WHERE kind IN ('item.created', 'item.note') ORDER BY id"
        )
        items: dict[str, dict[str, Any]] = {}
        for item_id, kind, raw_payload, channel, provenance_class, key in rows:
            payload = json.loads(raw_payload)
            if kind == "item.created" and item_id and item_id not in items:
                items[item_id] = {
                    "title": payload.get("title") or "",
                    "source": payload.get("source") or "",
                    "type": payload.get("type") or "",
                    "channel": channel or "",
                    "provenance_class": provenance_class or "",
                    # A roadmap spec goes only onto the item whose created
                    # key is the one that ticket's own import appends.
                    "created_key": key or "",
                }
            elif kind == "item.note" and item_id in items:
                note = payload.get("text") or ""
                # R-IDENTITY-FILE: a row-source mint is this ticket only for
                # the file its ``also at`` notes name (or while it has none).
                items[item_id].setdefault("also_at", []).extend(
                    also_at_locators([(key or "", note)]))
                # The plan lists a ticket's locator note unless its key
                # already holds the text apply would write on this item.
                if (key or "").startswith(ALSO_AT_KEY_PREFIX):
                    items[item_id].setdefault("locator_notes", {})[key] = note
        return items
    except (sqlite3.DatabaseError, ValueError, TypeError) as exc:
        raise CliError(f"cannot read existing ledger for plan: {exc}",
                       code="invalid_db", exit_code=EXIT_REFUSED) from exc
    finally:
        if conn is not None:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            conn.close()


def _existing_events(ctx: Context) -> dict[str, dict]:
    """Read event keys and ids for import planning without opening the ledger for writes."""
    path = Path(ctx.db).resolve()
    conn: sqlite3.Connection | None = None
    try:
        sidecars_exist = any(path.with_name(path.name + suffix).exists()
                             for suffix in ("-wal", "-shm"))
        mode = "?mode=ro" if sidecars_exist else "?mode=ro&immutable=1"
        conn = sqlite3.connect(path.as_uri() + mode, uri=True, isolation_level=None)
        # Same single snapshot as ``_existing_items``.
        conn.execute("BEGIN")
        _refuse_unknown_versions(_recorded_versions(conn), load_migrations())
        return {
            key: {"id": event_id, "kind": kind, "item_id": item_id,
                  "payload": json.loads(payload)}
            for event_id, key, kind, item_id, payload in conn.execute(
                "SELECT id, idempotency_key, kind, item_id, payload FROM events "
                "WHERE idempotency_key IS NOT NULL"
            )
        }
    except (sqlite3.DatabaseError, ValueError, TypeError) as exc:
        raise CliError(f"cannot read existing ledger for plan: {exc}",
                       code="invalid_db", exit_code=EXIT_REFUSED) from exc
    finally:
        if conn is not None:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            conn.close()


def _existing_specs(ctx: Context) -> dict[str, dict]:
    """Read each item's current spec version, content hash and ``source`` for
    the plan, through the same read-only snapshot open as ``_existing_items``.
    A spec event without a ``source`` loads ``None``, which the plan never
    treats as equal to a stable source."""
    path = Path(ctx.db).resolve()
    conn: sqlite3.Connection | None = None
    try:
        sidecars_exist = any(path.with_name(path.name + suffix).exists()
                             for suffix in ("-wal", "-shm"))
        mode = "?mode=ro" if sidecars_exist else "?mode=ro&immutable=1"
        conn = sqlite3.connect(path.as_uri() + mode, uri=True, isolation_level=None)
        conn.execute("BEGIN")
        _refuse_unknown_versions(_recorded_versions(conn), load_migrations())
        specs: dict[str, dict] = {}
        # Oldest first, so each item keeps its latest (current) spec.
        for item_id, raw_payload in conn.execute(
            "SELECT item_id, payload FROM events WHERE kind = 'item.spec' ORDER BY id"
        ):
            payload = json.loads(raw_payload)
            specs[item_id] = {
                "version": payload["version"],
                "content_hash": payload["content_hash"],
                "source": payload.get("source"),
            }
        return specs
    except (sqlite3.DatabaseError, ValueError, TypeError, KeyError) as exc:
        raise CliError(f"cannot read existing ledger for plan: {exc}",
                       code="invalid_db", exit_code=EXIT_REFUSED) from exc
    finally:
        if conn is not None:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            conn.close()


def _existing_depends(ctx: Context) -> dict[str, dict[str, str]]:
    """Read the import-made ``blocks`` links for the plan, through the same
    read-only snapshot open as ``_existing_items``: gated item id -> {gate item
    id: idempotency key}. A link lives on its gate item and names the gated
    item as its ``target``."""
    path = Path(ctx.db).resolve()
    conn: sqlite3.Connection | None = None
    try:
        sidecars_exist = any(path.with_name(path.name + suffix).exists()
                             for suffix in ("-wal", "-shm"))
        mode = "?mode=ro" if sidecars_exist else "?mode=ro&immutable=1"
        conn = sqlite3.connect(path.as_uri() + mode, uri=True, isolation_level=None)
        conn.execute("BEGIN")
        _refuse_unknown_versions(_recorded_versions(conn), load_migrations())
        links: dict[str, dict[str, str]] = {}
        for gate, key, raw_payload in conn.execute(
            "SELECT item_id, idempotency_key, payload FROM events "
            "WHERE kind = 'item.linked' AND idempotency_key LIKE 'import:depends:%' "
            "ORDER BY id"
        ):
            payload = json.loads(raw_payload)
            target = payload.get("target")
            if gate and target and payload.get("rel") == "blocks":
                links.setdefault(target, {})[gate] = key
        return links
    except (sqlite3.DatabaseError, ValueError, TypeError) as exc:
        raise CliError(f"cannot read existing ledger for plan: {exc}",
                       code="invalid_db", exit_code=EXIT_REFUSED) from exc
    finally:
        if conn is not None:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            conn.close()


# ``writes`` is False: ``--plan`` is a pure read against live files and must
# run without ``LEDGER_HARNESS``; ``--apply`` enforces the harness itself
# above. The shared dispatcher therefore sees a non-writing verb and never
# raises the harness error for ``--plan``. ``--db`` is still required because
# the shared dispatcher insists on it before dispatch. An existing DB is
# opened through SQLite's read-only URI, with immutable mode when no WAL
# sidecars exist, and without store migrations.
VERB = Verb(
    name="import",
    help="import selected markdown items (plan writes nothing)",
    add_arguments=add_arguments,
    run=run,
    writes=False,
)


def main(
    argv: list[str] | None = None,
    *,
    roadmap_parser: Path | None = None,
    search_fallback_root=None,
) -> int:
    """Run the shared ledger CLI with the import verb added."""
    return cli.main(
        argv,
        roadmap_parser=roadmap_parser,
        extra_verbs={VERB.name: VERB},
        search_fallback_root=search_fallback_root,
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
