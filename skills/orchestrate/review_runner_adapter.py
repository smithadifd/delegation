"""The loop's review policy, as scripts/review asks for it (scripts/review_policy.py).

This is the one runner-facing caller of design_block, design_tier and
grant_records, and it holds the design-round grant grammar and the
`review grant` and `review cite-grant` commands. None of the three modules
loads at import: each loads inside the operation that needs it, so an ordinary
review round loads no policy module.

A design pass past the cap. A counted --diff round N above the round cap on a
design pass (--row and --row-lines) launches only when the receipt store holds
a grant record that `review grant` alone writes:

  <store>/grants/diff-<ROW>-<lane>-r<N>.grant  read through one descriptor
      (O_RDONLY|O_NOFOLLOW|O_NONBLOCK), a regular file with one link;
  <store>/review-grant.index  one line naming that file's sha256 and
      store-relative path, so only the current bytes count;
  the record grammar (grant_record_problem): kind review_round_grant,
      written_by `scripts/review grant`, version 1, row, lane, round,
      prior_receipt {receipt, sha256}, design_scope_sha256, line,
      line_round, by (director-<n>), at (YYYY-MM-DD, UTC), no other key;
  bound to the run's --row, --lane, round and scope digest; and
  chained: its prior_receipt equals the round N-1 receipt the run selected
      and verified (select_prior_receipt), so a grant recorded before
      round N-1's receipt changed no longer counts.

A grant line in the row lines carries no authority. The files end in .grant,
never .json, so the receipt reader's walk skips them. Threat model: this check
defends against a design round past the cap running on a grant that no
director recorded for the store's current state (a grant line in the row lines
or any lane-reachable file, a record written by any other command or by hand,
or a grant recorded before round N-1's receipt changed); it does not defend
against a process running as the operator's uid that runs
`scripts/review grant` itself or rewrites the store and both of its indexes,
which can already forge any receipt.

Every function that takes `services` uses the runner's own refusal, store
layout and safety checks (review_policy.RunnerServices).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

HERE = Path(__file__).parent

OPERATIONS = (
    "validate_design",
    "design_scope",
    "design_round_grant",
    "round_grant",
    "command",
)

GRANT_KIND = "review_round_grant"
GRANT_WRITER = "scripts/review grant"
GRANT_KEYS = frozenset(
    {
        "kind", "written_by", "version", "row", "lane", "round", "prior_receipt",
        "design_scope_sha256", "line", "line_round", "by", "at",
    }
)
GRANT_BY = re.compile(r"director-[0-9]+")
GRANT_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# The grantor words a recorded grant line may carry: the owner's grant, or the
# owner's standing grant. The director records it; the owner's words stay in
# the line.
GRANT_GRANTORS = ("owner", "owner standing grant")
DESIGN_LANES = ("sol", "claude-empirical")
DESIGN_ROW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# A design receipt path: the row-keyed `diff-<ROW>-<lane>-r<N>` a run with
# --row writes, or the legacy `diff-<lane>-r<N>`, with an optional sibling
# suffix. ROW is DESIGN_ROW_ID; the lane is anchored before `-r<N>`.
DESIGN_RECEIPT_PATH = re.compile(
    r"diff-(?:(?P<row>[A-Za-z0-9][A-Za-z0-9._-]*)-)?(?P<lane>sol|claude-empirical)-r(?P<round>[1-9][0-9]*)"
    r"(?:-settled|-adjudicated|-reparsed)?/review-run\.json"
)
SHA256_HEX = re.compile(r"[0-9a-f]{64}")


class Refused(Exception):
    """A policy refusal; its text is the whole answer."""


def validate_design(row: str, text: str) -> str | None:
    """design_block.design_refusal(row, text) for a design pass, else None.

    design_block is the check the brief renderer and the dispatch gate run on a
    row; a design pass runs it on the text the runner already read (the file is
    not opened again). Only the text is passed: a design pass has no SoT input,
    and a tier-2+ row carries its SoT block in its row lines. A load or a call
    that raises fails closed: the refusal is `unreadable <exception text>`.
    `review grant` does not run this check. No bytecode is written, for the
    load and for the call (the module loads row_paths.py and review_receipts.py
    at call time).
    """
    module_path = HERE / "design_block.py"
    name = "review_design_block"
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location(name, module_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {module_path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        refusal = module.design_refusal(row, text)
    except (Exception, SystemExit) as exc:  # any load or call failure refuses
        sys.modules.pop(name, None)
        detail = " ".join(str(exc).split()) or type(exc).__name__
        return f"unreadable {detail}"
    finally:
        sys.dont_write_bytecode = previous
    if refusal is not None and not isinstance(refusal, str):
        return f"unreadable design_refusal returned {refusal!r}"
    return refusal


def design_scope(text: str) -> str:
    """design_tier.scope_digest(text); a load or read failure refuses with its path."""
    module_path = HERE / "design_tier.py"
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("review_design_tier", module_path)
        if spec is None or spec.loader is None:
            raise ImportError("no loader")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module.scope_digest(text)
    except Exception as exc:  # any load or read failure refuses
        raise Refused(f"{module_path}: {exc}") from exc
    finally:
        sys.dont_write_bytecode = previous


def _grant_records() -> Any:
    """The shared child-process client, never a ledger imported into the runner."""
    path = HERE / "grant_records.py"
    spec = importlib.util.spec_from_file_location("review_grant_records", path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def round_grant(item: str, url: str, round_number: int) -> dict:
    """The ledger's standing grant for one pull request round, else Refused."""
    client = _grant_records()
    try:
        return client.request("round-cap", item=item, url=url, round=round_number)
    except client.Refused as exc:
        raise Refused(str(exc)) from exc


_DESIGN_GRANT_LINE = re.compile(
    r"^Review round grant: r([4-9]|[1-9][0-9]{1,2})\s+[—–-]?\s*"
    r"(?P<who>[A-Za-z][A-Za-z .'-]*?)\s+(?P<date>\d{4}-\d{2}-\d{2})\b[^<>]*$"
)


def grant_line_problem(line: object) -> tuple[int, str | None]:
    """The single-line file-store design grant grammar; no Markdown or owner body read."""
    if not isinstance(line, str):
        return 0, "not text"
    if len(line.splitlines()) != 1 or line != line.splitlines()[0]:
        return 0, "not a single line"
    match = _DESIGN_GRANT_LINE.match(line)
    if match is None:
        return 0, f"not a counting grant line: {line!r}"
    try:
        datetime.date.fromisoformat(match.group("date"))
    except ValueError:
        return 0, f"not a counting grant line: {line!r}"
    if match is None or match.group("who").strip() not in GRANT_GRANTORS:
        return 0, f"the grantor is not {' or '.join(GRANT_GRANTORS)}: {line!r}"
    return int(match.group(1)), None


def grant_record_problem(document: object, round_cap: int) -> str | None:
    """The first way `document` breaks the grant record grammar, or None."""
    if not isinstance(document, dict):
        return "not a JSON object"
    keys = set(document)
    if keys != GRANT_KEYS:
        return f"keys: extra {sorted(keys - GRANT_KEYS)}, missing {sorted(GRANT_KEYS - keys)}"
    if document["kind"] != GRANT_KIND:
        return f"kind {document['kind']!r}"
    if document["written_by"] != GRANT_WRITER:
        return f"written_by {document['written_by']!r}"
    if type(document["version"]) is not int or document["version"] != 1:
        return f"version {document['version']!r}"
    row = document["row"]
    if not isinstance(row, str) or DESIGN_ROW_ID.fullmatch(row) is None:
        return f"row {row!r}"
    lane = document["lane"]
    if lane not in DESIGN_LANES:
        return f"lane {lane!r}"
    round_number = document["round"]
    if type(round_number) is not int or round_number <= round_cap:
        return f"round {round_number!r}"
    prior = document["prior_receipt"]
    if not isinstance(prior, dict) or set(prior) != {"receipt", "sha256"}:
        return f"prior_receipt {prior!r}"
    named = prior["receipt"]
    match = DESIGN_RECEIPT_PATH.fullmatch(named) if isinstance(named, str) else None
    if match is None or match.group("lane") != lane or int(match.group("round")) != round_number - 1:
        return f"prior_receipt.receipt {named!r}"
    if not isinstance(prior["sha256"], str) or SHA256_HEX.fullmatch(prior["sha256"]) is None:
        return f"prior_receipt.sha256 {prior['sha256']!r}"
    scope = document["design_scope_sha256"]
    if not isinstance(scope, str) or SHA256_HEX.fullmatch(scope) is None:
        return f"design_scope_sha256 {scope!r}"
    covered, problem = grant_line_problem(document["line"])
    if problem is not None:
        return f"line: {problem}"
    if type(document["line_round"]) is not int or document["line_round"] != covered:
        return f"line_round {document['line_round']!r} (the line covers r{covered})"
    if covered < round_number:
        return f"line covers r{covered}, below round {round_number}"
    if not isinstance(document["by"], str) or GRANT_BY.fullmatch(document["by"]) is None:
        return f"by {document['by']!r}"
    at = document["at"]
    if not isinstance(at, str) or GRANT_AT.fullmatch(at) is None:
        return f"at {at!r}"
    try:
        datetime.date.fromisoformat(at)
    except ValueError:
        return f"at {at!r}"
    return None


def grant_index_entries(data: bytes) -> set[tuple[str, str]] | None:
    """The (sha256, store-relative path) pairs of review-grant.index, or None when malformed."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    entries = set()
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 7 or SHA256_HEX.fullmatch(fields[0]) is None or not fields[1]:
            return None
        entries.add((fields[0], fields[1]))
    return entries


def design_round_grant(context: Any, services: Any) -> dict[str, Any]:
    """The round_grant a counted design round past the cap runs on (R1), else refuse.

    Every refusal comes before any lane launches and before anything is
    created; --dry-run runs it too.
    """
    refuse = services.refuse
    row = context.row
    lane = context.lane
    round_number = context.round_number
    store_dir = context.store_dir
    prior_binding = context.prior_binding
    recorded_row = context.prior_design_row
    if recorded_row != row:
        named = "none" if recorded_row is None else repr(recorded_row)
        refuse(
            f"review_run_design_row_mismatch: round {round_number} binds row {row} but the "
            f"previous receipt names design_row {named}"
        )
    relative = services.grant_relative(row, lane, round_number)
    if os.path.islink(store_dir / services.GRANT_DIRECTORY):
        refuse(f"review_run_grant_unreadable: {relative} ({services.GRANT_DIRECTORY} is a symlink)")
    data, why = services.read_one_link(store_dir / relative)
    if data is None and why == "missing":
        # Hint only: this one-line matcher grants no authority.
        if any(_DESIGN_GRANT_LINE.match(line) for line in (context.design_text or "").splitlines()):
            refuse(
                f"review_run_design_grant_row_lines_only: round {round_number} on design row "
                f"{row}: a grant line in the row lines carries no authority; record it with "
                "scripts/review grant"
            )
        refuse(
            f"review_run_design_round_cap: round {round_number} on design row {row} is past "
            f"round {services.ROUND_CAP}; no grant record {relative}"
        )
    if data is None:
        refuse(f"review_run_grant_unreadable: {relative} ({why})")
    digest = hashlib.sha256(data).hexdigest()
    index_name = services.GRANT_INDEX
    index_data, index_why = services.read_one_link(store_dir / index_name)
    if index_data is None:
        detail = (
            f"{index_name} is missing"
            if index_why == "missing"
            else f"{index_name} is unreadable: {index_why}"
        )
        refuse(f"review_run_grant_not_indexed: {relative} sha256={digest} ({detail})")
    entries = grant_index_entries(index_data)
    if entries is None:
        refuse(f"review_run_grant_not_indexed: {relative} sha256={digest} ({index_name} is malformed)")
    if (digest, relative) not in entries:
        detail = (
            f"{index_name} names other bytes there"
            if any(path == relative for _, path in entries)
            else f"{index_name} names no grant there"
        )
        refuse(f"review_run_grant_not_indexed: {relative} sha256={digest} ({detail})")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        refuse(f"review_run_grant_record_invalid: {relative} is not JSON")
    problem = grant_record_problem(document, services.ROUND_CAP)
    if problem is not None:
        refuse(f"review_run_grant_record_invalid: {relative}: {problem}")
    for field, expected in (
        ("row", row), ("lane", lane), ("round", round_number), ("design_scope_sha256", context.scope),
    ):
        if document[field] != expected:
            refuse(f"review_run_grant_binding_mismatch: {field} {document[field]} != {expected}")
    chained = document["prior_receipt"]
    if prior_binding is None or chained != prior_binding:
        current = "none" if prior_binding is None else f"{prior_binding['receipt']}@{prior_binding['sha256']}"
        refuse(
            f"review_run_grant_chain_broken: {relative} names prior "
            f"{chained['receipt']}@{chained['sha256']}, the store's round {round_number - 1} "
            f"is {current}"
        )
    return {
        "record": relative,
        "sha256": digest,
        "round": document["round"],
        "line": document["line"],
        "by": document["by"],
        "at": document["at"],
        "prior_receipt": chained,
    }


def _cite_grant(argv: list[str], services: Any) -> int:
    """Cite a standing owner grant; this command cannot ask or elect one."""
    parser = argparse.ArgumentParser(prog="review cite-grant", allow_abbrev=False)
    parser.add_argument("--item", required=True)
    parser.add_argument("--pr", required=True)
    parser.add_argument("--round", required=True, type=int)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    client = _grant_records()
    try:
        answer = client.request("cite", item=args.item, url=args.pr, round=args.round,
                                scope=args.scope, dry_run=args.dry_run)
    except client.Refused as exc:
        services.refuse(str(exc))
    print("review-grant-cite: dry-run" if args.dry_run
          else f"review-grant-cite: event={answer['event']}")
    return 0


def _row_lines_scope(value: str, services: Any) -> str:
    """The scope digest of `review grant`'s row lines, read once through one descriptor."""
    path = services.absolute_path(value)
    try:
        text = services.read_no_follow(str(path)).decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise services.ReviewRunError(f"review_grant_row_lines_unreadable: {path}") from exc
    try:
        return design_scope(text)
    except Refused as exc:
        raise services.ReviewRunError(f"review_grant_row_lines_unreadable: {exc}") from exc


def _grant(argv: list[str], services: Any) -> int:
    """Record a director's round grant for a design pass past the cap in the receipt store.

    Appends one line to <scratch>/receipts/review-grant.index, then writes
    <scratch>/receipts/grants/diff-<ROW>-<lane>-r<N>.grant (atomic, 0600), under
    the row's lane round lock (the lock `review run --row ROW` takes), after
    every check passes; nothing is written on a refusal.
    """
    refuse = services.refuse
    round_cap = services.ROUND_CAP
    parser = argparse.ArgumentParser(
        prog="review grant",
        description=(
            "Record the owner's round grant for design pass round N (past 3) of design "
            "row ROW on one lane, in <scratch>/receipts: grants/diff-<ROW>-<lane>-r<N>.grant and "
            "a line of review-grant.index. The record binds the row, lane, round, the row "
            "lines' scope digest (design_tier.scope_digest) and the round N-1 receipt "
            "(its path and sha256, the chain link); `review run` honours it only while "
            "all of these still hold. --line is the grant line, one line written "
            "'Review round grant: r<N> — owner <YYYY-MM-DD>; scope: <delta or reason>' (or owner "
            "standing grant), covering N. --by (default $LEDGER_AGENT) must be a "
            "director-<n> seat."
        ),
    )
    parser.add_argument("--scratch", required=True)
    parser.add_argument("--row", required=True)
    parser.add_argument("--lane", required=True)
    parser.add_argument("--round", required=True)
    parser.add_argument("--row-lines", required=True)
    parser.add_argument("--line", required=True)
    parser.add_argument("--by")
    args = parser.parse_args(argv)
    if DESIGN_ROW_ID.fullmatch(args.row) is None:
        refuse(f"review_grant_argument_invalid: --row {args.row!r}")
    if args.lane not in DESIGN_LANES:
        refuse(f"review_grant_argument_invalid: --lane {args.lane!r} (sol or claude-empirical)")
    if not re.fullmatch(r"[0-9]+", args.round):
        refuse(f"review_grant_argument_invalid: --round {args.round!r}")
    round_number = int(args.round)
    if round_number <= round_cap:
        refuse(
            f"review_grant_round_not_past_cap: --round {round_number}; a grant covers a design "
            f"round past {round_cap}"
        )
    services.refuse_unsafe_spelling(args.scratch)
    scratch = services.absolute_path(args.scratch)
    services.refuse_unsafe_path(scratch)
    by = (args.by if args.by is not None else os.environ.get("LEDGER_AGENT", "")).strip()
    if GRANT_BY.fullmatch(by) is None:
        refuse(f"review_grant_by_invalid: {by!r} (a director-<n> seat records a grant)")
    line_round, problem = grant_line_problem(args.line)
    if problem is not None:
        refuse(f"review_grant_line_invalid: {problem}")
    if line_round < round_number:
        refuse(f"review_grant_line_below_round: the line covers r{line_round}, not r{round_number}")
    scope = _row_lines_scope(args.row_lines, services)
    reader = services.receipt_reader()
    store_dir = scratch / "receipts"
    try:
        reader.check_store(str(store_dir))
    except reader.Refusal as refusal:
        raise services.ReviewRunError(str(refusal)) from refusal
    slug = services.design_target_slug(args.row)
    lock = services.acquire_round_lock(store_dir, slug, args.lane)
    try:
        previous = round_number - 1
        plain = f"{slug}-{args.lane}-r{previous}/review-run.json"
        try:
            _, document, selected, _, _ = services.select_prior_receipt(
                reader, store_dir, f"{slug}-{args.lane}", previous
            )
        except services.ReviewRunError as error:
            raise services.ReviewRunError(f"review_grant_prior_missing: {plain} ({error})") from error
        accepted = services.SOL_RECEIPT_LANES if args.lane == "sol" else frozenset({args.lane})
        if document.get("lane") not in accepted or document.get("round") != previous:
            refuse(
                f"review_grant_prior_missing: {plain} (it names lane {document.get('lane')!r} "
                f"round {document.get('round')!r})"
            )
        if document.get("design_row") != args.row:
            refuse(
                f"review_grant_row_mismatch: {selected['receipt']} names design_row "
                f"{document.get('design_row')!r}, not {args.row}"
            )
        relative = services.grant_relative(args.row, args.lane, round_number)
        record = {
            "kind": GRANT_KIND,
            "written_by": GRANT_WRITER,
            "version": 1,
            "row": args.row,
            "lane": args.lane,
            "round": round_number,
            "prior_receipt": selected,
            "design_scope_sha256": scope,
            "line": args.line,
            "line_round": line_round,
            "by": by,
            "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
        }
        text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        path = store_dir / relative
        services.make_directory(path.parent)
        # The index line first, then the record. A failed append leaves the
        # current record and its own index line in place, so the grant it
        # carries still counts; an index line whose record never lands names
        # bytes no grant file holds and clears nothing. The lane's round lock,
        # held here and by a run, keeps a run from reading between the two.
        services.append_receipt(
            store_dir / services.GRANT_INDEX,
            "\t".join(
                [digest, relative, args.row, args.lane, str(round_number), selected["sha256"], by]
            ),
        )
        services.atomic_write(path, text)
    finally:
        services.release_round_lock(lock)
    print(
        f"review-grant: row={args.row} lane={args.lane} round={round_number} by={by} "
        f"record={relative} sha256={digest} prior={selected['receipt']}@{selected['sha256']}"
    )
    return 0


def command(name: str, argv: list[str], services: Any) -> int:
    """`review grant` or `review cite-grant`, by name."""
    handlers = {"grant": _grant, "cite-grant": _cite_grant}
    return handlers[name](argv, services)
