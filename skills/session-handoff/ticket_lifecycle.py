#!/usr/bin/env python3
"""Ticket lifecycle write-back at close (BY3, `<roadmaps>/wave-current.md`
row BY3 — a re-entry of BX4, itself citing brief must-do 6).

Normative sources:
  `<roadmaps>/sharpen-headless-wave-2026-09-02.md` § Success
    criteria A7 — one ticket board, tickets as intent, this skill maps rows
    onto it. Must-do 6 is the seam this module implements: a ticket split
    by triage stays one ticket with several rows behind it; it closes when
    its last row is terminal, and its outcome is written back as a comment.
  `skills/session-handoff/SKILL.md` step 6b (this module's wiring point —
    read it for how the close assembles this module's input and where the
    step sits relative to steps 6/6a/7).
  `skills/_lib/ticket_source.py` — the ticket-source protocol. This module
    loads that protocol and asks the declared board role to select a
    source through it. Board writes go through that selected source. This
    module never names a board client and never calls a board API itself.

Seam (declared before implementation, per the row's contract § 4): at
close, every row whose contract `ORIGIN` cites `ticket: <id>` gets its
outcome posted as a comment on that ticket, and when EVERY row
citing a given ticket is terminal, the ticket's `Lane` flips — `Done` if
every terminal row reads DONE/MERGED, `Review` if any of them is a
(final) PARKED row. A ticket with any non-terminal citing row is left
alone entirely — it "stays In-wave" per the row's own OUTCOME clause,
meaning no write at all, not a redundant re-set to a lane it should
already be sitting in.

This module is the pure-function core (`plan_ticket_lifecycle`) plus a
thin execution layer (`apply_plan`) and CLI, the same three-layer shape
`origin_write_rail.py` uses: a network-free planning function fully
covered by fixtures, and a separate, thin I/O boundary the tests exercise
only through a stub.

**Idempotency is the CALLER's discipline, not this module's tracked
state.** A naive "re-scan every row citing every ticket, every close"
design would re-post a row's outcome comment on every later close too —
this module never does that, but only because it trusts `new_this_session`
rather than because it detects a repeat itself. Callers pass EVERY row
that cites a given ticket only for the purpose of deciding whether the
ticket's Lane should flip (the read-only "is every citing row terminal
yet" question), separately from `new_this_session`, which callers set
`True` ONLY for a row THIS close's own ledger stamp (SKILL.md step 3) is
writing an outcome for the FIRST time ever — the close's own act. A row is
written to the wave-SoT's session ledger exactly once (`SKILL.md` step 3
stamps "the queue the session worked", never a row a prior session already
stamped), so a CORRECT caller never sets `new_this_session=True` twice for
the same row. But this module has no memory of its own: given the exact
same `rows.json` fed to `--apply` twice (an operator re-running it, a crash
recovery replaying the same input), it cannot tell the difference from a
genuinely new close and would re-post every comment. The guarantee is
SKILL.md's own discipline ("never chain plan→apply twice") and step 3's
stamp-once invariant, not a property this module enforces against a
misused or repeated invocation.

**Fail-safe terminality.** `is_terminal_outcome` is a whitelist
(DONE / MERGED / PARKED-FINAL / MOOT), never a blacklist — an outcome
string this module doesn't recognize (a typo, a future outcome label, a
missing field) is always treated as NOT terminal, so a ticket can never
be flipped to Done/Review on an ambiguous read. The two failure directions
are not symmetric: a live ticket wrongly left `In-wave` costs a glance:
Andrew notices it never closed and looks; a ticket wrongly flipped to
`Done` while a row is still working hides an incomplete ticket behind a
closed-looking lane — worse, and silent. This module is built to make
only the cheaper mistake.

**Fail-forward on an individual write (brief A10 — "no retries but fail
forward best we can").** `apply_plan` never aborts the rest of the plan
because one ticket's comment or lane-flip call failed; each failure is
collected and returned, and every remaining action still runs. This is a
close-time write-back step, not a close-blocking gate — it earns no
special exemption from A10's own general rule. A non-empty `failed` list
is the CLI's own signal (nonzero exit) for the close to report, never to
retry and never to stop the close over.

What this module never does: resolve a board credential itself, read a
dry-run flag itself, or make an HTTP call of its own. All of that lives
behind the ticket-source protocol, reached only through the board adapter
the protocol's selection returns. The live write is the close's own act,
not something this module's test suite ever performs.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Pure core
# ---------------------------------------------------------------------------

#: `ticket: <id>` inside a row's contract ORIGIN text (BX4/BY3's own form).
#: Case-insensitive on the label; the id is captured up to the next
#: whitespace/comma/close-paren and any trailing `.,)` is stripped — the
#: same "don't validate the shape client-side" posture the board client
#: already uses (a bad id is the board's own 404 to raise, not
#: this module's to pre-judge).
_TICKET_RE = re.compile(r"\bticket:\s*([^\s,)]+)", re.IGNORECASE)

#: Terminal outcomes, verbatim from the row's own OUTCOME/seam text
#: (BX4/BY3): a row citing a ticket that lands in one of these five states
#: counts toward "every row citing this ticket is terminal." Anything
#: else — the five ledger outcomes DEFERRED/BLOCKED/ROUTED/HELD, a
#: `PARKED (until)` (not yet final), or an unrecognized string — is NOT
#: terminal, by the whitelist design in the module docstring above.
#:
#: `DONE-ALREADY` (CP3, G6): the PR-less "already shipped elsewhere, no
#: build needed" ledger stamp — CN1's own outcome token (§ Session #329,
#: `**DONE-ALREADY — no-op, no PR opened**`) — reads no differently from a
#: PR-backed `DONE` here: the row's work IS finished either way, and a row
#: that finished work is a row that finished work, PR or not. Before this
#: token joined the whitelist, a ticket whose only citing row read
#: `DONE-ALREADY` could never satisfy `all(is_terminal_outcome(...))` and so
#: could never flip Lane on its own — TK-1's own stuck `In-wave` (`SoT ref`
#: empty) was exactly this, and needed an orchestrator-direct repair rather
#: than the loop closing it. Maps to `Done`, never `Review` — `DONE-ALREADY`
#: is not one of `_PARKED_OUTCOMES` below.
TERMINAL_OUTCOMES = {"DONE", "DONE-ALREADY", "MERGED", "PARKED-FINAL", "MOOT"}

#: Which of the terminal outcomes routes the flip to `Review` instead of
#: `Done` — "Review if any parked" (row's own seam text, § 4). Accepts the
#: bare `PARKED` token too, defensively, in case a caller normalizes a
#: `PARKED (final) · expires: ...` disposition line down to just the
#: kind-word rather than the full `PARKED-FINAL` outcome token.
_PARKED_OUTCOMES = {"PARKED-FINAL", "PARKED"}


def extract_ticket_id(origin_text: str) -> str | None:
    """Return the `ticket: <id>` citation inside a row's ORIGIN field text,
    or None when it cites none. A row's ORIGIN cites at most one ticket by
    construction (BX4/BY3's own form), so only the first match is used."""
    m = _TICKET_RE.search(origin_text or "")
    if not m:
        return None
    return m.group(1).rstrip(".,)")


def is_terminal_outcome(outcome) -> bool:
    """Whitelist, not a blacklist — see module docstring § Fail-safe
    terminality. `None`, an empty string, and whitespace-only all read as
    not terminal, the same as any other unrecognized value."""
    if not outcome or not str(outcome).strip():
        return False
    return str(outcome).strip().upper() in TERMINAL_OUTCOMES


def _is_parked(outcome) -> bool:
    return bool(outcome) and str(outcome).strip().upper() in _PARKED_OUTCOMES


def plan_ticket_lifecycle(rows: list[dict]) -> dict:
    """The row's own declared seam, as a pure function.

    `rows`: every row citing a ticket that the caller currently knows
    about, each a dict:
      - `row_id` (str)       the Queue row's own id (e.g. "BY3").
      - `ticket_id` (str)    the ticket id `extract_ticket_id` found
                              in that row's ORIGIN.
      - `outcome` (str)      the row's current outcome token (DONE,
                              MERGED, PARKED-FINAL, MOOT, or any of the
                              five ledger outcomes / a `PARKED (until)`
                              disposition — anything not in
                              TERMINAL_OUTCOMES reads as still-live).
      - `new_this_session` (bool)  True only for a row THIS close's own
                              ledger stamp is writing for the first time
                              (see module docstring § Idempotency).
      - `comment_text` (str)  the row's already-assembled outcome text to
                              post as a comment. REQUIRED when
                              `new_this_session` is True; ignored
                              otherwise (a row from a prior session is
                              never re-commented, so its text — even if
                              the caller still carries it — is never used).

    A row missing `ticket_id`/`outcome`, or a `new_this_session=True` row
    missing `comment_text`, is a caller bug — this raises `ValueError`
    rather than silently skipping the row or posting an empty comment.

    Returns `{"comments": [(row_id, ticket_id, comment_text), ...],
              "lane_flips": [(ticket_id, "Done"|"Review"), ...],
              "ref_writes": [(ticket_id, "row_id[, row_id...]"), ...]}`,
    all three in a stable, deterministic order (`comments` in input order;
    `lane_flips` and `ref_writes` both sorted by `ticket_id`) so a caller —
    and a test — can assert on the exact list.

    A ticket appears in `lane_flips` only when BOTH: (a) at least one of
    its citing rows is `new_this_session` (nothing about that ticket
    changed this close otherwise — re-deciding it would be a wasted read
    and a wasted write, and would re-flip a ticket a PRIOR close already
    correctly flipped); AND (b) every row citing that ticket — not only
    the new ones — is terminal. A ticket with a live citing row is never
    touched: it "stays In-wave" (the row's own OUTCOME clause), which
    this module reads as "no write", since the lane is presumed already
    In-wave from whatever put the ticket there in the first place.

    A ticket appears in `ref_writes` exactly when it appears in
    `lane_flips` — `SoT ref` and Lane flip together, once a ticket's whole
    citing set is terminal (CP3, G6: "SoT ref written at mint and at
    close, Done/Review flipped for every terminal row"). The value is
    every DISTINCT `row_id` citing that ticket (not only the new ones,
    same set `lane_flips` reasons over — a triage-split ticket can carry
    several), in first-seen order, joined `", "` (e.g. `"CN1"` or
    `"CN1, CN2"`). Whether that text actually reaches the board — i.e.
    whether the live `SoT ref` is currently empty — is `apply_plan`'s
    underlying `set-ref` verb's own concern (the board client's empty-only
    mutation seam, the same shape `set-type` already uses for `Type`):
    this function always proposes the write; a populated `SoT ref` makes
    that write a no-op skip, never a caller-side branch here.
    """
    comments: list[tuple[str, str, str]] = []
    by_ticket: dict[str, list[dict]] = {}
    touched_tickets: set[str] = set()

    for row in rows:
        row_id = row.get("row_id")
        ticket_id = row.get("ticket_id")
        outcome = row.get("outcome")
        if not row_id or not ticket_id:
            raise ValueError(f"row missing row_id/ticket_id: {row!r}")
        by_ticket.setdefault(ticket_id, []).append(row)
        if row.get("new_this_session"):
            touched_tickets.add(ticket_id)
            text = row.get("comment_text")
            if not text or not str(text).strip():
                raise ValueError(
                    f"row {row_id!r} is new_this_session but carries no "
                    f"comment_text"
                )
            comments.append((row_id, ticket_id, text))

    lane_flips: list[tuple[str, str]] = []
    ref_writes: list[tuple[str, str]] = []
    for ticket_id in sorted(touched_tickets):
        citing = by_ticket[ticket_id]
        if not all(is_terminal_outcome(r.get("outcome")) for r in citing):
            continue  # a live row remains — stays In-wave, no write
        new_lane = "Review" if any(_is_parked(r.get("outcome")) for r in citing) else "Done"
        lane_flips.append((ticket_id, new_lane))
        citing_row_ids: list[str] = []
        for r in citing:
            rid = r.get("row_id")
            if rid and rid not in citing_row_ids:
                citing_row_ids.append(rid)
        ref_writes.append((ticket_id, ", ".join(citing_row_ids)))

    return {"comments": comments, "lane_flips": lane_flips, "ref_writes": ref_writes}


# ---------------------------------------------------------------------------
# Execution layer — the only I/O boundary in this module
# ---------------------------------------------------------------------------


_PROTOCOL_PATH = Path(__file__).resolve().parents[2] / "skills" / "_lib" / "ticket_source.py"
_REGISTRY_PATH = Path(__file__).resolve().parents[2] / "scripts" / "adapter_registry.py"
_DECLARATION = Path(__file__).resolve().parents[2] / "scripts" / "adapters" / "roles.json"
_PROTOCOL = None
_BOARD = None


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise OSError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_protocol():
    """The ticket-source protocol, loaded by path so this file does not
    depend on the caller's import path."""
    global _PROTOCOL
    if _PROTOCOL is None:
        _PROTOCOL = _load_module(_PROTOCOL_PATH, "lifecycle_ticket_source")
    return _PROTOCOL


def _resolve_board_path() -> Path:
    registry = _load_module(_REGISTRY_PATH, "lifecycle_adapter_registry")
    try:
        loaded = registry.load_registry(_DECLARATION)
    except registry.RegistryError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            raise OSError("ticket_source_unset") from exc
        raise OSError(str(exc)) from exc
    relative = loaded.optional("board")
    if relative is None:
        raise OSError("ticket_source_unset")
    path = Path(__file__).resolve().parents[2] / relative
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def _load_board():
    global _BOARD
    if _BOARD is None:
        try:
            _BOARD = _load_module(_resolve_board_path(), "lifecycle_ticket_board")
        except FileNotFoundError as exc:
            raise OSError("ticket_source_unset") from exc
    return _BOARD


def _open_port(env=None):
    """Select a board source through the protocol and return its effects."""
    selected = os.environ if env is None else env
    return _load_board().open_port(_load_protocol(), selected)


def _board_call(*args: str) -> subprocess.CompletedProcess:
    """One board effect. Never raises on a nonzero exit — the caller
    (`apply_plan`) decides fail-forward, per A10. An OSError (the adapter
    or interpreter is missing) still propagates so the caller can record it."""
    return _open_port().call(*args)


#: A GitHub PR URL in a row's outcome text (exact `https://github.com/` host,
#: starting at a whitespace or bracket boundary).
_PR_URL_RE = re.compile(
    r"(?:^|(?<=[\s(<\[\"'`]))https://github\.com/[^/\s)]+/[^/\s)]+/pull/\d+(?=\W|$)"
)


def _announce_review_head(ticket_id: str, pr_url: str) -> None:
    """Best effort: post the `REVIEW HEAD: <pr> @ <sha> -> <base>` comment that tells the
    owner which head a "merge ok" reply would approve. Logged to stderr, never
    raised, never part of the close's `failed` list: a missing announcement only
    means a later grant check reports INVALID until the announcement is run
    by hand."""
    try:
        proc = _board_call("announce", ticket_id, pr_url)
        if proc.returncode != 0:
            print(f"ticket_lifecycle: announce failed for {ticket_id} {pr_url}: "
                  f"{(proc.stderr or proc.stdout).strip()}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - best effort by design
        print(f"ticket_lifecycle: announce error for {ticket_id} {pr_url}: "
              f"{type(exc).__name__}: {exc}", file=sys.stderr)


def apply_plan(plan: dict) -> dict:
    """Execute a `plan_ticket_lifecycle()` plan for real. Comments post
    before their ticket's own lane flip is even ATTEMPTED — and a ticket
    whose own comment failed this run has its lane-flip SKIPPED, not just
    ordered-after, so a ticket's Lane genuinely never reads Done/Review
    while its outcome commentary is still missing. This is a per-ticket
    gate, not a global one: ticket A's comment failing never blocks ticket
    B's flip (fail-forward, module docstring § Fail-forward, still holds
    across tickets — it just does not extend to overriding a single
    ticket's own missing commentary).

    A skipped flip is recorded in `failed` (action `"set-state"`, a
    descriptive error) rather than silently dropped, so the close's report
    surfaces it. There is no automatic retry: per brief A10 (no retries,
    fail forward) and this module's own idempotency note,
    a row already stamped `new_this_session=True` once never becomes
    eligible for that flag again in a later close — a stuck ticket here
    needs a human to notice the `failed` entry and act (re-run `--apply`
    by hand, or fix whatever made the comment call fail), not an automatic
    re-drive.

    Fail-forward covers a raised exception from `_board_call` (e.g. the
    binary is missing, an OS-level failure starting the subprocess) the
    same way it covers a nonzero exit code — caught, recorded in `failed`,
    and the rest of the batch keeps going. Neither failure shape aborts
    the loop.

    `SoT ref` (CP3, G6) is written ALONGSIDE the lane flip, gated by the
    SAME comment-success check the flip itself uses — a ticket whose
    comment failed gets neither its ref written nor its lane flipped, for
    the identical reason (module docstring § Fail-forward covers this the
    same way). Unlike the comment→flip relationship, the ref write and the
    lane flip do NOT gate each other: each is its own independent
    fail-forward action once the comment gate is cleared, because neither
    one's success is a precondition the other's own correctness depends on
    (a flipped Lane with a not-yet-filled ref is still an honest, useful
    state — better than a ticket stuck `In-wave` over an unrelated ref-write
    hiccup). `set-ref` is the board client's own empty-only verb (the
    `set-type` shape) — a populated `SoT ref` makes this call a no-op
    skip, still counted in `ref_set` (`_board_call` succeeded; whether it
    wrote or skipped is that verb's own concern, invisible at this
    subprocess-exit-code layer).

    Returns `{"posted": [(row_id, ticket_id), ...],
              "flipped": [(ticket_id, lane), ...],
              "ref_set": [(ticket_id, ref_text), ...],
              "failed": [{"action", "target", "row_id"?, "error"}, ...]}`.
    """
    posted: list[tuple[str, str]] = []
    flipped: list[tuple[str, str]] = []
    ref_set: list[tuple[str, str]] = []
    failed: list[dict] = []
    comment_failed_tickets: set[str] = set()

    for row_id, ticket_id, text in plan["comments"]:
        try:
            proc = _board_call("comment", ticket_id, text)
        except OSError as exc:
            failed.append({
                "action": "comment", "target": ticket_id, "row_id": row_id,
                "error": f"{type(exc).__name__}: {exc}",
            })
            comment_failed_tickets.add(ticket_id)
            continue
        if proc.returncode != 0:
            failed.append({
                "action": "comment", "target": ticket_id, "row_id": row_id,
                "error": proc.stderr.strip() or proc.stdout.strip(),
            })
            comment_failed_tickets.add(ticket_id)
        else:
            posted.append((row_id, ticket_id))

    ref_by_ticket = dict(plan.get("ref_writes", []))
    pr_urls_by_ticket: dict[str, list[str]] = {}
    for _row_id, _ticket_id, _text in plan["comments"]:
        for url in _PR_URL_RE.findall(str(_text)):
            if url not in pr_urls_by_ticket.setdefault(_ticket_id, []):
                pr_urls_by_ticket[_ticket_id].append(url)

    for ticket_id, lane in plan["lane_flips"]:
        if ticket_id in comment_failed_tickets:
            failed.append({
                "action": "set-state", "target": ticket_id,
                "error": (
                    "skipped: this ticket's own outcome comment failed to "
                    "post this run, so the lane-flip was not attempted — "
                    "the ticket stays in its current lane rather than "
                    "reading Done/Review with missing commentary"
                ),
            })
            if ticket_id in ref_by_ticket:
                failed.append({
                    "action": "set-ref", "target": ticket_id,
                    "error": (
                        "skipped: this ticket's own outcome comment failed "
                        "to post this run, so the SoT ref write was not "
                        "attempted"
                    ),
                })
            continue
        if ticket_id in ref_by_ticket:
            ref_text = ref_by_ticket[ticket_id]
            try:
                proc = _board_call("set-ref", ticket_id, "--ref", ref_text)
            except OSError as exc:
                failed.append({
                    "action": "set-ref", "target": ticket_id,
                    "error": f"{type(exc).__name__}: {exc}",
                })
            else:
                if proc.returncode != 0:
                    failed.append({
                        "action": "set-ref", "target": ticket_id,
                        "error": proc.stderr.strip() or proc.stdout.strip(),
                    })
                else:
                    ref_set.append((ticket_id, ref_text))
        try:
            proc = _board_call("set-state", ticket_id, "--status", lane)
        except OSError as exc:
            failed.append({
                "action": "set-state", "target": ticket_id,
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        if proc.returncode != 0:
            failed.append({
                "action": "set-state", "target": ticket_id,
                "error": proc.stderr.strip() or proc.stdout.strip(),
            })
        else:
            try:
                result = json.loads(proc.stdout)
            except (ValueError, TypeError):
                result = {}
            if result.get("skipped"):
                failed.append({"action": "set-state", "target": ticket_id,
                               "error": f"skipped: {result['skipped']}"})
                continue
            flipped.append((ticket_id, lane))
            if lane == "Review":
                for url in pr_urls_by_ticket.get(ticket_id, []):
                    _announce_review_head(ticket_id, url)

    return {"posted": posted, "flipped": flipped, "ref_set": ref_set, "failed": failed}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_rows(path_arg: str) -> list[dict]:
    text = sys.stdin.read() if path_arg == "-" else Path(path_arg).read_text()
    data = json.loads(text)
    rows = data["rows"] if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("expected a JSON array of rows, or {'rows': [...]}")
    return rows


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point. Default mode (no `--apply`) is plan-only and makes
    NO subprocess call at all — the same report-first discipline every
    other close-time write in this skill uses (SKILL.md step 6's "never
    chain report→write in one breath"). `--apply` executes the plan for
    real through the ticket-source protocol and exits nonzero when `failed` is non-empty
    (a signal for the close to report — never a reason to retry or to
    treat the close itself as blocked; see module docstring § Fail-forward)."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="ticket_lifecycle.py",
        description=(
            "Ticket lifecycle write-back at close: post each newly-closed "
            "row's outcome as a comment on the ticket it cites, and "
            "flip a ticket's Lane to Done/Review once every row citing it "
            "is terminal. See this module's docstring and SKILL.md step 6b."
        ),
    )
    parser.add_argument(
        "rows_file", nargs="?", default="-",
        help="Path to a JSON {'rows': [...]} file (see plan_ticket_lifecycle's "
             "docstring for the row shape), or '-' (default) to read stdin.",
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="Execute the plan through the ticket-source protocol. Default is "
             "plan-only: prints the plan, makes no subprocess call.",
    )
    args = parser.parse_args(argv)

    rows = _load_rows(args.rows_file)
    plan = plan_ticket_lifecycle(rows)

    if not args.apply:
        print(json.dumps({
            "comments": plan["comments"],
            "lane_flips": plan["lane_flips"],
            "ref_writes": plan["ref_writes"],
        }, indent=2))
        return 0

    report = apply_plan(plan)
    print(json.dumps(report, indent=2))
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(_main())
