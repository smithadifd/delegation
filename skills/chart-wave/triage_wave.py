#!/usr/bin/env python3
r"""Triage-wave bridge (Queue CA row CA1, superseding the parked BZ15) — the
mechanical stage between the Notion **Ready** lane and a wave's Queue rows.

THE ONE RULE THIS MODULE EXISTS TO HONOUR
-----------------------------------------
`<roadmaps>/sharpen-bridge-and-omp-seats-2026-09-04.md` must-do 1
(RATIFIED 2026-09-04), verbatim:

    "The bridge is a transcription, not a judgment. A Ready ticket that
    passes the mechanical readiness gate becomes exactly one Queue row whose
    ORIGIN is the configured person's own ticket text (verbatim, ticket: <page id>); no
    model reads the ticket at the mint. The triage seat is where the
    judgment was spent."

So: **there is no LLM call anywhere in this file, and there must never be
one.** Every decision here is a parse, a set-membership test, a dict lookup
or a call into an already-reviewed pure module. The judgment was spent in the
triage seat (`skills/triage-ticket/`), which is what wrote the ticket's
`TRIAGE SPECIFICATION:` comment and flipped it to Ready. This module copies
that specification into the wave SoT and rewrites exactly three things: the
row id, the `ORIGIN` (so it cites the ticket), and the `TAG` (so it follows
the ticket's declared `Type`). Everything else is transcribed byte-for-byte.

The mint also files every row in the existing database at LEDGER_DB before
the SoT append or any Notion write. Dry runs require the same readonly ledger
preflight. Keys advance past both ledger queue values and SoT headings.
The parent, rows and child-of links land atomically; specs use set_spec after
that transaction. Filing failure stops the mint (exit 6); run() documents
the partial-spec, Notion and push residues and their repair.

Normative sources (read before changing anything here):
  `sharpen-bridge-and-omp-seats-2026-09-04.md` must-dos 1, 4, 9 — the mint is
    a transcription; both handoffs exist from day one; the kickoff the bridge
    registers is harness-neutral (names a harness + a model; the consumer may
    exec either `claude` or `omp`).
  `sharpen-headless-wave-2026-09-02.md` must-dos 1, 2, 3, 8 — a headless wave
    runs to a clean SoT; per-row readiness is mechanical; waves batch; the
    authority envelope names an attended list a row may not touch.
  `<standards>/delegation-loop.md` § *The item intent contract* — the
    six required keys and optional structured origin pair emitted per row.
  `skills/chart-wave/SKILL.md` § Flow (the declared-start paragraph) — "a
    cadenced triage wave working the § 4 board's Ready column, which is
    mechanical by construction and needs no kickoff interview at all". This
    module IS that cadenced triage wave's mint step.
  `skills/session-handoff/readiness_gate.py` (BX1) — the gate. Loaded and
    called, never reimplemented.
  `jobs/ai-coding-tasks/triage_taxonomy.py` (BZ17) — the `Type` -> TAG map.
    Loaded and called, never reimplemented.
  `skills/session-handoff/headless_close.py` (BX8) — `push_gate`, the BX9
    authority envelope. Reused verbatim for the SoT commit+push decision; no
    new envelope check is invented here.
  `launchd-kit/continuation.py` (BY9) — the `kickoff` verb. Invoked through a
    pure argv builder plus an injected runner, so a test never spawns it.

SEAMS (declared before any implementation code was written)
-----------------------------------------------------------
Every seam below is crossed DIRECTLY by at least one test in
`tests/test_triage_wave.py` — the declared list and the tested list are the
same list, which is the only thing that makes declaring one worth anything.
(S7/S8 were promoted from "helpers" to declared seams on the PR #267 review
round, which found them directly tested but undeclared — the list was
corrected to match the tests rather than the tests thinned to match the list.)

  S1 `evaluate_ticket(ticket, ...) -> TicketVerdict`
     THE per-ticket decision. Pure: one Ready-lane ticket dict in, exactly
     one MINT-or-REFUSE verdict out, with every refusal reason named. No I/O,
     no network, no model.
  S2 `render_queue_section(verdicts, ...) -> str`
     THE transcription. Pure: the minted verdicts -> the exact markdown a
     `--write` appends to the SoT (a fresh `## Queue <letter>` heading, the
     six-column table, one `contract: v3` block per row, the kickoff block).
  S3 `run(options, effects) -> RunResult`
     THE orchestration seam. Every side effect — reading the Ready lane,
     writing the SoT, flipping a Notion lane, posting a comment, registering
     the continuation, committing, sending priority notifications (CQ5) — arrives as an
     injected `Effects` adapter, and `null_effects` / `live_effects` are
     that seam's two shipped adapters. `--dry-run` (the default) injects
     `null_effects`, whose every mutation RAISES, which is why a dry run
     *cannot* touch Notion, the SoT, or the notifier even if this file had a bug.
     `only` (CQ5, brief must-do 6) is this same seam's mint-SCOPE parameter:
     see `run()`'s own docstring § Mint scope.
  S1b `order_priority_first(tickets) -> list[dict]`
     THE ordering seam (CQ5). Pure: a stable sort moving every
     Priority-labeled ticket ahead of the rest, applied in `run()` before S1
     evaluates anything — it decides row-id/mutation ORDER, never the
     mint-or-refuse verdict itself (still S1 alone).
  S4 `build_kickoff_argv(...) -> list[str]`
     THE harness-neutral registration argv (`--kickoff-type ROLL`,
     `--harness <claude|omp>`). Pure; the runner that executes it is injected.
  S5 `next_wave_key(sot_letters, ledger_keys) -> str`
     THE fresh wave key: bijective-base-26 successor over both sources.
  S6 `default_commit_gate(...) -> (action, reason)`
     THE `--write` envelope: `headless_close.push_gate`, called, not cloned.
  S7 `find_spec_comment(ticket)` + `discover_spec_row_id(spec_text)`
     THE ticket -> specification seam. Everything the mint transcribes comes
     through these two, so which comment wins (the last) and how many rows a
     specification may name (exactly one) are contract, not implementation.
  S8 `_main(argv)` + `resolve_model(cli, config)`
     THE CLI seam — the surface BZ16's `triage-wave-run.sh` wrapper actually
     crosses (it invokes `triage_wave.py --write` with no other argv), plus
     the model-pin resolution order that decides whether such a run may start
     at all.
  S9 `check_ticket_doneness(ticket, gh_runner=...) -> (bool, list[str])`
     THE doneness probe (CP2, Queue CP). `run()` applies it to every
     would-mint verdict: scans the ticket's body + comments for
     `github.com/.../pull/<n>` links (`extract_pr_urls`, pure) and, for each
     DISTINCT one, calls the injected `gh_runner` with `pr_view_argv(url)`
     (`_run_gh` is the live adapter — the same injected-runner shape
     `_run_notion` gives S3). All-linked-merged flips that verdict's
     disposition to `done-already` instead of `mint`; the ticket is never
     minted, its Lane is never touched (only a MINT verdict calls
     `set_lane`), and `--write` posts one comment naming the merged PRs. A
     `gh_runner` failure (raised, empty, or unparseable) counts as NOT
     merged, never as merged, so a `gh` outage mints rather than silently
     suppressing the row.
  S10 `resolve_mint_origin(ticket, spec_origin, *, mint_date) -> (origin,
      error, warning)`
     CS8's copy-vs-fallback decision (the CR4 repair). Pure, no I/O. A
     spec ORIGIN whose `ticket:` span names a page other than the ticket
     being evaluated is refused by name (both ids) before either branch.
     `split_child_origin` writes the split child's own `ticket:` span with
     `split from <parent>` as a prose tail, never the parent's id; that
     corrected form mints. Otherwise a spec's own configured-person verbatim ORIGIN
     is copied byte-for-byte with the ticket id appended in
     `build_origin`'s CA1 ref form; any other spec ORIGIN falls back to
     `build_origin`'s title/description form, silently unless the spec's
     own form is `AI-inferred(...)` / `AI-invented`, in which case
     `warning` is set. `render_report`'s `WARN` line (crossed directly by
     `TestMintReportPrintsAWarnLineForAnAnomalousSpecOrigin`) is this
     seam's second half — a minted verdict's `origin_warning` rendering
     into the mint's own printed report.

WHAT `--write` DOES AND DOES NOT DO
-----------------------------------
`--dry-run` is the default and touches nothing. `--write` (a) appends the
minted section to the resolved SoT (in a temporary git worktree cut from
`origin/main`, never as an edit in the checkout itself; see `MintWorktree`), (b) flips each minted ticket
`Ready -> In-wave` via `notion_tasks.py set-state`, (c) posts one comment on
each refused ticket saying why it stayed in Ready, (d) registers exactly ONE
ROLL continuation via `continuation.py kickoff`, (e) asks BX9's own
`push_gate` whether the SoT commit+push may proceed, and (f) — ONLY when
`--only` or `--priority-only` scoped this run (CQ5) and a Priority-labeled
ticket minted — calls the notifier once per such ticket. Live delivery requires
`NOTIFY_SCRIPT`; unset, empty or whitespace-only values post nothing and log
`notify-skipped: <page_id> notifier-unset` on stderr. A configured notifier's
failure is nonfatal (F1, reported as `notify-failed`). It never spawns a ROLL,
never merges, never deploys, and never fires `omp`.

**READ THIS BEFORE THE FIRST LIVE `--write` — THE PUSH IS GATED BY
`push_gate`.** Three facts (the third was found on the PR #267 review round):

  1. BOTH of `push_gate`'s bars now read clear — BX10's
     `GIT_GUARD_ALLOW_PUSH_REPOS` token is present in the live git-guard
     source and ADR 0020's amendment reads `STATUS: RATIFIED` — so a
     HEADLESS `--write` receives `push` and this module WILL commit and push
     the wave SoT. That is the charter's own wording ("`--write` commits the
     SoT under BX9's envelope") and the envelope is BX9's to open, not this
     module's to second-guess. It is recorded here because the envelope was
     still closed when the sibling row that built `push_gate` was written, so
     that row's own docstring implies the opposite.
  2. `scoped_exception_present()` greps for the token in the guard's SOURCE:
     it reports that the scoping MECHANISM exists. The variable's VALUE is a
     further bar: a headless `--write` gets `push` only when it names the
     harness root's `origin` push remote. Before a live run, set it to the
     value `headless_close.py guard-pin` prints; otherwise `push_gate` stops
     and its report names the value to set.
  3. `push_gate`'s Python-level verdict is the gate on a real `git push` from
     this module. Per row CA1's own gate the first live `--write` is the next
     CHART's BOUNDED_EXPERIMENT and never a builder's run — and whoever runs
     it reads `default_commit_gate` below before the push step.

`--harness` DEPENDS ON CA4 AND FAILS LOUDLY UNTIL IT LANDS
----------------------------------------------------------
CA4 adds `--harness {claude,omp}` to `continuation.py`'s `kickoff` verb. This
module builds against that stated CLI and always passes the flag (default
`claude`), because a kickoff that silently drops the harness it names is
exactly the harness-neutrality must-do 9 exists to prevent. Until CA4 merges,
a real `--write` run's registration step exits non-zero with continuation.py's
own argparse error naming `--harness` — a loud, correct failure, not a silent
success. Tests fixture-mock the runner entirely and never spawn it.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

HERE = Path(__file__).resolve().parent
SKILLS_DIR = HERE.parent
REPO_ROOT = SKILLS_DIR.parent
CONFIG_PATH = HERE / "config.json"

#: Sibling modules, resolved from THIS file's location the same way
#: `triage_ticket.py` resolves the readiness gate and `ticket_lifecycle.py`
#: resolves `notion_tasks.py` — never from `sys.path`, never from `$PWD`.
NOTION_TASKS = REPO_ROOT / "integrations" / "notion" / "notion_tasks.py"
READINESS_GATE = SKILLS_DIR / "session-handoff" / "readiness_gate.py"
TRIAGE_TAXONOMY = REPO_ROOT / "jobs" / "ai-coding-tasks" / "triage_taxonomy.py"
HEADLESS_CLOSE = SKILLS_DIR / "session-handoff" / "headless_close.py"
CONTINUATION = SKILLS_DIR.parent / "launchd-kit" / "continuation.py"
#: CS2 fix-forward (F1/S8): the shared harness_root resolver — this file's
#: OWN `sot_path` config value is swept (CS2, D1) and must resolve through
#: it the same way every other loop skill's config now does.
HARNESS_ROOT_LIB = SKILLS_DIR / "_lib" / "harness_root.py"
OVERRIDES_LIB = SKILLS_DIR / "_lib" / "overrides.py"

_sot_rows_spec = importlib.util.spec_from_file_location(
    "chart_wave_sot_rows", SKILLS_DIR / "_lib" / "sot_rows.py"
)
_sot_rows = importlib.util.module_from_spec(_sot_rows_spec)
sys.modules[_sot_rows_spec.name] = _sot_rows
_sot_rows_spec.loader.exec_module(_sot_rows)

_grammar_spec = importlib.util.spec_from_file_location(
    "chart_wave_contract_grammar", SKILLS_DIR / "_lib" / "contract_grammar.py"
)
_grammar = importlib.util.module_from_spec(_grammar_spec)
sys.modules[_grammar_spec.name] = _grammar
_grammar_spec.loader.exec_module(_grammar)

_sot_guard_spec = importlib.util.spec_from_file_location(
    "chart_wave_sot_write_guard", SKILLS_DIR / "_lib" / "sot_write_guard.py"
)
_sot_guard = importlib.util.module_from_spec(_sot_guard_spec)
sys.modules[_sot_guard_spec.name] = _sot_guard
_sot_guard_spec.loader.exec_module(_sot_guard)

_origin_person = sys.modules.get("origin_person")
if _origin_person is None:
    _person_spec = importlib.util.spec_from_file_location(
        "origin_person", SKILLS_DIR / "_lib" / "origin_person.py"
    )
    _origin_person = importlib.util.module_from_spec(_person_spec)
    sys.modules[_person_spec.name] = _origin_person
    _person_spec.loader.exec_module(_origin_person)
_ORIGIN_PERSON, _ORIGIN_PERSON_REFUSAL = _origin_person.read_origin_person()

#: `skills/triage-ticket/triage_ticket.py`'s `SPEC_MARKER`, duplicated as a
#: constant rather than imported: that module is another row's file this row
#: must not touch, and a one-token constant is cheaper to keep honest than a
#: cross-skill import. The lint that keeps them equal is the fixture below —
#: the fixtures' comments are written in the exact shape triage_ticket's
#: `write_spec()` posts (`f"{SPEC_MARKER}\n\n{spec}"`).
SPEC_MARKER = "TRIAGE SPECIFICATION:"

#: `integrations/notion/config.json`'s `ai_labels.priority` value, duplicated as
#: a constant for the same reason SPEC_MARKER is above: that config lives in
#: another row's file, a one-token constant is cheaper to keep honest than a
#: cross-skill config load, and the fixtures below are the lint that keeps
#: the two equal (CQ5, brief must-do 6). `ticket.get("ai_labels")` is the
#: FLATTENED list `notion_tasks.page_to_dict` emits (this module's tickets
#: are that shape, never a raw Notion page — see S1's docstring), so this is
#: a plain membership test, not a `properties`/`multi_select` read.
PRIORITY_LABEL = "Priority"

#: `launchd-kit/elicitation.py`'s `SESSION_ID_RE`, duplicated for the same
#: reason SPEC_MARKER and PRIORITY_LABEL are above: this module reaches
#: `launchd-kit/continuation.py` only as a subprocess argv (`CONTINUATION`,
#: above — never a Python import), so there is no existing import seam to
#: reuse for `elicitation.py` either, and dynamically loading that whole
#: module (which itself dynamically loads `continuation.py` at import time)
#: for one regex would be a heavier, more fragile cross-skill coupling than
#: a one-token constant. The shape is BY10's allowlist on the value spliced
#: into a spawn argv (`build_spawn_argv`, Refusal code `session_id_malformed`)
#: — a canonical uuid, matching both `~/.claude/projects/<slug>/<uuid>.jsonl`
#: filenames and the CLI's own `--session-id <uuid>`. Registering a mint's
#: ROLL kickoff with anything else is exactly the defect this constant
#: guards against (CR cycle 0: `triage-wave-<mint_date>` reached `ready/`
#: and was refused three steps later, headless, with the wave never
#: running) — checked here, at mint time, loudly (`TriageWaveError`), rather
#: than left to fail at that later, harder-to-diagnose seam. Keep this in
#: sync with the source by hand; there is no cross-file equality test for
#: it, same as SPEC_MARKER/PRIORITY_LABEL above.
_SESSION_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
                            r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

READY_LANE = "Ready"
IN_WAVE_LANE = "In-wave"

DISPOSITION_MINT = "mint"
DISPOSITION_REFUSED = "refused"
#: CP2 (Queue CP) — a would-mint ticket whose linked PR(s) all read MERGED.
#: Distinct from DISPOSITION_REFUSED: the reason is not a gate failure, the
#: comment text differs, and `run()`'s report line differs (`DONE-ALREADY?`,
#: not `REFUSE`). `.minted` is False for both, which is what keeps the Lane
#: untouched for a DONE-ALREADY hit exactly the way it already is for a
#: REFUSED one — only `evaluate_ticket`'s own MINT path calls `set_lane`.
DISPOSITION_DONE_ALREADY = "done-already"

HARNESS_CLAUDE = "claude"
HARNESS_OMP = "omp"
HARNESSES = (HARNESS_CLAUDE, HARNESS_OMP)

KICKOFF_TYPE_ROLL = "ROLL"
KICKOFF_VERB = "kickoff"

#: A `TAG:` clause at a clause boundary. The mint OWNS the TAG (row CA1: "TAG
#: from the ticket's Type through triage_taxonomy") so an existing one in the
#: transcribed Constraints/gate cell is replaced, not duplicated. The LAST
#: match wins because the TAG is the cell's tail by chart-wave convention
#: (`SKILL.md` § Row tags).
_TAG_CLAUSE_RE = re.compile(r"(?:(?<=^)|(?<=\s))TAG:\s")

# ---------------------------------------------------------------------------
# Module loading — sibling skills, by path, never by sys.path
# ---------------------------------------------------------------------------


class TriageWaveError(RuntimeError):
    """A precondition this module refuses to guess past."""


def load_module(path: Path, name: str):
    """Load a sibling skill module from an explicit path.

    Same mechanism `triage_ticket.py::_load_readiness_gate` uses. Kept as a
    named function so a caller (or a test) can substitute a module object
    instead, without this file ever importing across skill directories at
    import time.
    """
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise TriageWaveError(f"could not load module {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_config(path: Path = CONFIG_PATH) -> dict:
    """Load shipped settings with the optional per-skill override."""
    try:
        defaults = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        defaults = {}
    overrides = load_module(OVERRIDES_LIB, "chart_wave_overrides")
    return overrides.load_skill_overrides("chart-wave", defaults)


def resolve_sot_path(config: dict) -> str:
    """CS2 fix-forward (F1/S8) — the one LIVE consumer of this skill's own
    swept `sot_path` config key. CS2 (D1) changed `config.json`'s `sot_path`
    from an absolute literal to a bare, resolver-relative filename
    (`"wave-current.md"`); this function is what actually resolves it, using
    the same load-by-explicit-path mechanism `load_module` above already
    uses for every other sibling-skill import (never `sys.path`, never
    `$PWD`). `launchd-kit/triage-wave-run.sh` invokes this module with no
    `--sot` flag, so this is the default path the armed 4h triage job reads
    every fire — an unresolved raw config value here is a silent outage,
    not a cosmetic drift.

    A missing/unreadable `config.json` (`config == {}`) still resolves the
    bare filename (it falls back to `"wave-current.md"`, the same name CS2's
    sweep gave the config key) — so this function never needs the pre-CS2
    hardcoded absolute literal as a second fallback. The root itself has no
    default: with none configured the resolver raises `HarnessRootAbsent`
    (a `LookupError` carrying the one-line fix), and `_main` reports it.
    """
    harness_root = load_module(HARNESS_ROOT_LIB, "chart_wave_harness_root")
    paths = harness_root.resolve(config)
    raw = config.get("sot_path") or "wave-current.md"
    return str(harness_root.resolve_relative(paths, "roadmaps", raw))


# ---------------------------------------------------------------------------
# S5 — the fresh `## Queue <letter>` seam
# ---------------------------------------------------------------------------


def _letters_to_index(letters: str) -> int:
    """Bijective base-26: A=1 … Z=26, AA=27, AZ=52, BA=53 … CA=79."""
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - ord("A") + 1)
    return n


def _index_to_letters(index: int) -> str:
    letters = ""
    while index > 0:
        index, rem = divmod(index - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def existing_queue_letters(sot_text: str) -> list[str]:
    """Every recognized Queue heading in the SoT, in file order."""
    return [
        letter
        for line in sot_text.splitlines()
        if (letter := _sot_rows.queue_heading_id(line)) is not None
    ]


def next_wave_key(sot_letters: Sequence[str], ledger_keys: Sequence[str]) -> str:
    """Successor of the maximum uppercase key in either numbering source."""
    letters = [x for x in (*sot_letters, *ledger_keys) if re.fullmatch(r"[A-Z]+", x)]
    if not letters:
        return "A"
    return _index_to_letters(max(_letters_to_index(x) for x in letters) + 1)


# ---------------------------------------------------------------------------
# Transcription helpers — pure text
# ---------------------------------------------------------------------------


def collapse_whitespace(text: Optional[str]) -> str:
    """Newlines and runs of whitespace -> one space, then strip.

    A `contract: v3` block is LINE-ORIENTED (`readiness_gate.
    _parse_contract_block_at` reads `ORIGIN: <rest of line>`), so a ticket
    description containing a newline cannot be pasted in raw. This is the only
    normalization applied to the ticket's own words — nothing is truncated,
    re-cased, re-punctuated, or paraphrased, and an embedded `"` is left
    exactly as the configured person typed it.
    """
    return re.sub(r"\s+", " ", text or "").strip()


def escape_table_cell(text: str) -> str:
    r"""Emit `text` so every `|` in it is preceded by an ODD run of
    backslashes, which is precisely `readiness_gate._split_table_row`'s
    definition of "escaped, not a column separator".

    The invariant this protects is the 8-cell one: a `|` that reads as a real
    separator shifts every later column one position right, and the gate then
    refuses the whole row (its D6 exact-8 check). Getting that wrong means the
    mint writes rows the gate can no longer re-parse.

    D20 (PR #267, codex second-review round). The first cut used
    `re.sub(r"(?<!\\)\|", r"\\|", text)`, which inspects only the SINGLE
    character before the pipe and therefore gets every multi-backslash run
    wrong. Reproduced: a spec cell parsed as `a\\|b` (two backslashes, then a
    literal pipe — what a three-backslash source line yields after the gate's
    own unescape) was emitted unchanged, leaving an EVEN run of two before the
    pipe, i.e. a real separator, i.e. a broken row. This version counts the
    complete preceding run and adds one backslash only when the run is even,
    which is the same parity rule the parser applies — so the two can no
    longer disagree no matter how long the run is.

    Note what is deliberately NOT attempted: perfect content round-tripping of
    arbitrary backslash runs. The gate's own unescape is a blunt
    `.replace("\\|", "|")`, so some pathological inputs cannot survive it
    byte-for-byte through ANY encoder. Structure is the invariant; a
    lossy backslash is the gate's lossiness, not this module's, and matching
    it beats inventing a second, divergent grammar.
    """
    out: list[str] = []
    run = 0
    for ch in text:
        if ch == "|":
            if run % 2 == 0:
                out.append("\\")
            out.append(ch)
            run = 0
            continue
        out.append(ch)
        run = run + 1 if ch == "\\" else 0
    return "".join(out)


def replace_tag_clause(constraints_cell: str, tag_clause: str) -> str:
    """Swap the Constraints/gate cell's own `TAG: …` tail for `tag_clause`.

    The mint owns the TAG (row CA1: it comes from the ticket's `Type`), so an
    existing TAG in the transcribed cell is REPLACED rather than duplicated;
    a cell with no TAG at all gets one appended. Only the Constraints/gate
    cell is touched — that is the TAG's position by chart-wave convention
    (`SKILL.md` § Row tags), and rewriting prose elsewhere in a transcription
    would be exactly the judgment must-do 1 forbids.
    """
    cell = constraints_cell.rstrip()
    matches = list(_TAG_CLAUSE_RE.finditer(cell))
    if matches:
        cell = cell[: matches[-1].start()].rstrip()
    if not cell:
        return tag_clause
    if not cell.endswith((".", "·", ";")):
        cell += "."
    return f"{cell} {tag_clause}"


def find_spec_comment(ticket: Mapping[str, Any]) -> Optional[str]:
    """The ticket's LAST `TRIAGE SPECIFICATION:` comment body, or None.

    Last, not first: a triage conversation legitimately posts a spec, reads a
    NOT-READY verdict, and posts a corrected one — the ticket only reached
    Ready on the strength of the most recent. `notion_tasks.get_comments`
    returns the thread oldest-first, which is what makes "last" well-defined.

    The author is deliberately NOT checked. Requiring `is_bot` would refuse a
    specification the configured person pasted, and the readiness gate — not this
    module — is what decides whether the spec is any good.
    """
    body = None
    for comment in ticket.get("comments") or []:
        text = str(comment.get("text", ""))
        if text.lstrip().startswith(SPEC_MARKER):
            body = text.lstrip()[len(SPEC_MARKER):].strip()
    return body


def discover_spec_row_id(spec_text: str) -> tuple[Optional[str], Optional[str]]:
    """`(row_id, error)` for the single row the spec text specifies.

    A candidate is a `**<id>**` marker line immediately followed by
    `contract: v3` — the same two-line shape the gate's own
    `find_contract_block` requires. Zero candidates or more than one is an
    error, never a guess: a spec naming two rows is a triage defect this
    module cannot resolve by parsing, exactly as `readiness_gate`'s D9 refuses
    to pick between two same-id rows.
    """
    lines = spec_text.splitlines()
    ids: list[str] = []
    for i, line in enumerate(lines):
        row_id = _grammar.row_heading_id(line)
        if row_id is None:
            continue
        if (
            i + 1 < len(lines)
            and lines[i + 1].strip() == _grammar.CONTRACT_MARKER
        ):
            ids.append(row_id)
    unique = sorted(set(ids))
    if not unique:
        return None, (
            "no '**<row-id>**' marker immediately followed by 'contract: v3' "
            "found in the TRIAGE SPECIFICATION comment"
        )
    if len(unique) > 1:
        return None, (
            f"the TRIAGE SPECIFICATION comment specifies {len(unique)} rows "
            f"({', '.join(unique)}) — a mint transcribes exactly one row per "
            f"ticket and will not choose between them"
        )
    return unique[0], None


def ticket_type_value(ticket: Mapping[str, Any], type_prop: str = "Type") -> Optional[str]:
    """The ticket's declared `Type`, or None when it is unset.

    The live producer is `notion_tasks.py::page_to_dict`, which emits a
    flat `type` key sourced from the Type select (None when unset). A
    `Type: topic` ticket therefore reaches this function and is refused
    rather than minted as BAU. The characterization suite
    `TestLiveProducerShape` pins that readback against `page_to_dict`'s
    REAL output, one fixture per taxonomy value plus empty.

    Two shapes are accepted, in order: a flat `type` key and a raw Notion
    `properties.<Type>.select.name` (the shape
    `triage_taxonomy.resolve_ticket_type` already reads). Absent, blank, or
    Notion's `{"select": null}` all read as None.

    Nothing here INFERS a type. `triage_taxonomy.infer_type_from_text` exists
    and is deliberately not called: inference is a judgment, and must-do 1
    spends the judgment at the triage seat, not at the mint.
    """
    flat = ticket.get("type")
    if isinstance(flat, str) and flat.strip():
        return flat.strip()
    prop = (ticket.get("properties") or {}).get(type_prop) or {}
    sel = prop.get("select")
    if isinstance(sel, dict) and (sel.get("name") or "").strip():
        return sel["name"].strip()
    return None


#: The TAG a ticket with no declared `Type` mints as, with its reason stated
#: in the cell (row CA1: "BAU with the reason stated when Type is unset").
UNSET_TYPE_TAG = "BAU"
UNSET_TYPE_TAG_CLAUSE = (
    "TAG: BAU — the ticket's Type field was unset at the mint, so no "
    "ticket-declared class exists; BAU is the stated default and the mint "
    "reads no model, so it never infers one (bridge brief must-do 1). The "
    "ROLL pre-spawn lint re-derives every row's TAG."
)


#: The human-readable destination per non-`tag` classification kind, for the
#: refusal comment `build_tag_clause` writes back onto the ticket. Keyed on
#: `triage_taxonomy.Classification.kind`; an unknown kind falls back to a
#: neutral phrase rather than naming the wrong destination.
_NON_TAG_ROUTE_PHRASES: dict[str, str] = {
    "route_to_topic": "a /topic sitting",
    "route_to_direct": (
        "the `quick` direct lane (jobs/ai-coding-tasks/direct_lane.py)"
    ),
}


def build_tag_clause(type_value: Optional[str], taxonomy) -> tuple[str, Optional[str]]:
    """`(tag_clause, error)` for one ticket's declared `Type`.

    * unset -> the stated BAU default above, never an inference.
    * bug/growth/docs -> `triage_taxonomy.classify_type_value`'s own
      `cell_text` verbatim (the module's real function name; the charter's
      shorthand "classify" names this function).
    * topic -> an ERROR. `triage_taxonomy` routes `topic` to a `/topic`
      sitting and its own docstring says such a ticket is "NEVER charted as a
      wave row" — so the bridge refuses it rather than minting one.
    * anything else -> the `UnknownTicketType` message, fail-closed.
    """
    if type_value is None:
        return UNSET_TYPE_TAG_CLAUSE, None
    try:
        classification = taxonomy.classify_type_value(type_value)
    except taxonomy.UnknownTicketType as exc:
        return "", str(exc)
    if classification.kind != "tag":
        # The route NAMED here must be the one the taxonomy actually chose.
        # This message is read by a human, on the ticket, as a Notion comment:
        # a `quick` ticket told to go to a /topic sitting is sent to the wrong
        # place entirely. The REFUSAL is kind-agnostic and unchanged — every
        # non-`tag` kind is still refused, including a kind added after this
        # line was written, which gets the neutral fallback.
        route = _NON_TAG_ROUTE_PHRASES.get(
            classification.kind, "a route outside the wave"
        )
        return "", (
            f"ticket Type is {classification.type_value!r}, which "
            f"triage_taxonomy routes to {route} and never charts as "
            f"a wave row ({classification.cell_text})"
        )
    return classification.cell_text, None


#: The goal class a minted row's `GOAL:` leads with, keyed on the TAG that the
#: ticket's declared `Type` produced (the same field, through the same
#: taxonomy, that drives the row's `TAG:` clause). Fixed table, no inference:
#: a ticket with no `Type` mints TAG BAU and so reads RELIABILITY here too.
_TAG_TO_GOAL_CLASS: dict[str, str] = {
    "BAU": "RELIABILITY",
    "GROWTH": "GROWTH",
    "RECORDS": "OBLIGATION",
}

#: The exact pattern the importer anchors a GOAL's class on (`re.match` at the
#: start of the text, a word boundary after the class, no separator needed;
#: CAPABILITY is its legacy spelling of GROWTH). A transcribed GOAL that
#: matches already carries its stated class and is kept verbatim; anything
#: else (including a class word only mid-prose) gets the typed class prefixed.
_LEADING_GOAL_CLASS_RE = re.compile(
    r"(GROWTH|RELIABILITY|OBLIGATION|PERSONAL|CAPABILITY)\b"
)


def build_goal(goal: str, type_value: Optional[str], taxonomy) -> str:
    """The minted row's `GOAL:` led by a goal class. A GOAL that already leads
    with a class in the importer's own shape keeps it untouched (GOAL and TAG
    are separate judgments). Otherwise the class comes only from the ticket's
    declared `Type` (unset -> BAU -> RELIABILITY); an empty GOAL mints the bare
    class. Called after `build_tag_clause` accepted the Type, so the
    classification is a `tag` kind."""
    goal = goal.strip()
    if _LEADING_GOAL_CLASS_RE.match(goal):
        return goal
    if type_value is None:
        tag = UNSET_TYPE_TAG
    else:
        tag = taxonomy.classify_type_value(type_value).tag
    goal_class = _TAG_TO_GOAL_CLASS[tag]
    return f"{goal_class} — {goal}" if goal else goal_class


#: A LOCAL MIRROR of `ticket_lifecycle._TICKET_RE` — the regex the real
#: downstream consumer uses to recover a row's ticket id from its ORIGIN
#: (`skills/session-handoff/ticket_lifecycle.py`, "only the first match is
#: used"). Mirrored rather than imported so `build_origin` can verify its own
#: output through the consumer's grammar without this module taking a hard
#: dependency on another skill at mint time; `test_the_local_citation_regex_
#: matches_ticket_lifecycles` pins the two together so they cannot drift.
_TICKET_CITATION_RE = re.compile(r"\bticket:\s*([^\s,)]+)", re.IGNORECASE)

#: Characters and tokens a ticket's own text may not contain if it is going to
#: be transcribed into an `ORIGIN`. See `build_origin`'s D19 note.
_ORIGIN_FORBIDDEN_QUOTE = '"'
_ORIGIN_FORBIDDEN_TOKEN_RE = re.compile(r"ticket:", re.IGNORECASE)


def build_origin(ticket: Mapping[str, Any], *, mint_date: str) -> tuple[str, Optional[str]]:
    r"""`(origin, error)` — the minted row's `ORIGIN`, per row CA1's own form
    `verbatim-<configured person> "<ticket text>" (ticket: <page id>)`.

    D19 (PR #267, codex second-review round) — THE CITATION IS UNFORGEABLE, IN
    THREE LAYERS. The first cut interpolated the ticket's title and
    description into `"…"` spans placed BEFORE the `(ticket: …)` ref, with no
    escaping. Reproduced: a title reading `legit" (ticket: attacker-page)
    "tail` produced a gate-READY block whose `ticket_lifecycle.
    extract_ticket_id()` returned `attacker-page` — the SoT would have cited,
    and the close would have written back to, the wrong Notion page. Three
    independent layers now prevent that, any one of which would be enough:

      1. **The ref comes FIRST**, immediately after the configured person's verbatim
         token and before any ticket-derived text. The consumer takes the
         FIRST `ticket:` match, so the structurally-first citation is
         necessarily the real one. (`readiness_gate`'s own
         `_LEADING_VERBATIM_RE` ends at a word boundary, so leading
         with the ref keeps the origin form valid.)
      2. **Ticket text carrying a `"` or a literal `ticket:` token is
         REFUSED**, with a reason the triage seat can act on. A `"` cannot
         appear inside a `"…"` span without either breaking the gate's own
         quote grammar (`"[^"]+"`) or silently mutating the configured person's words, and
         `ticket:` is the forgery token itself. Refusing costs a restatement;
         minting a corrupted citation costs a wrong write-back. This is the
         one behaviour here with an ergonomic price, and it is paid
         deliberately.
      3. **The finished string is verified through the consumer's own
         grammar** (`_TICKET_CITATION_RE`, mirroring
         `ticket_lifecycle._TICKET_RE`): if parsing the emitted ORIGIN does
         not return exactly this ticket's page id, the mint is refused. This
         layer needs no enumeration of attack shapes — it checks the artifact,
         not the input.

    A spec ORIGIN that already carries a `ticket:` span naming a page
    other than the ticket being evaluated is refused by
    `resolve_mint_origin` before the copy path and before the title-form
    fallback. The refusal names both ids — the cited page and the page
    under evaluation — rather than layer 3's generic "does not parse
    back" message. It is a per-ticket refusal; the rest of the pass still
    mints.

    The split path is `split_child_origin`. It writes the child's own
    `ticket:` span and puts `split from <parent>` as a prose tail, never
    the parent's id inside a `ticket:` span. That corrected form mints.
    A split child still carrying the parent's span takes the foreign-span
    refusal above; the split path does not rewrite one into a mint.

    The ticket's title and description are quoted as SEPARATE spans rather
    than glued together, so no word this module invented ever sits inside a
    quotation of the configured person's own text.

    The ref carries a real calendar date. Row CA1's shorthand shows only
    `(ticket: <page id>)`, but `readiness_gate.check_origin` requires a
    verbatim origin to carry "a ref naming a RATIFIED brief or a
    dated source from the configured person" — a dateless mint would produce rows that can never
    read READY, which defeats the whole bridge. The ticket's own
    `created_time` is used when the listing carries one (it is the ticket's
    date, not the run's); otherwise the mint date is used and SAYS it is the
    mint date rather than implying authorship.
    """
    if _ORIGIN_PERSON_REFUSAL:
        return "", _ORIGIN_PERSON_REFUSAL
    page_id = str(ticket.get("id", "")).strip()
    if not page_id:
        return "", "ticket carries no page id"
    if _TICKET_CITATION_RE.search(page_id) or any(c.isspace() for c in page_id):
        return "", (
            f"ticket page id {page_id!r} is not citation-safe (it contains "
            f"whitespace or a 'ticket:' token) — refusing to mint a row whose "
            f"own citation cannot be parsed back unambiguously"
        )

    title = collapse_whitespace(ticket.get("title"))
    description = collapse_whitespace(ticket.get("description"))
    for label, value in (("title", title), ("description", description)):
        if _ORIGIN_FORBIDDEN_QUOTE in value:
            return "", (
                f"ticket {label} contains a double-quote character, which "
                f"cannot be transcribed into the configured person's verbatim ORIGIN's "
                f'"..." span without either breaking the readiness gate\'s '
                f"quote grammar or altering the configured person's words — restate the "
                f"{label} without it and the next triage wave will mint it"
            )
        if _ORIGIN_FORBIDDEN_TOKEN_RE.search(value):
            return "", (
                f"ticket {label} contains a literal 'ticket:' token, which "
                f"would forge a second citation inside this row's own ORIGIN "
                f"— restate the {label} without it"
            )

    spans = [s for s in (title, description) if s]
    if not spans:
        return "", (
            "ticket carries neither a title nor a description, so there are "
            "no words of the configured person's to quote — a verbatim ORIGIN cannot "
            "be minted from it"
        )

    created = str(ticket.get("created_time") or "")[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", created):
        ref = f"(ticket: {page_id}, ticket created {created})"
    else:
        ref = f"(ticket: {page_id}, minted {mint_date})"
    quoted = " — ".join(f'"{s}"' for s in spans)
    origin = f"verbatim-{_ORIGIN_PERSON} {ref} — {quoted}"

    # Layer 3: verify the artifact through the consumer's own grammar.
    recovered = _TICKET_CITATION_RE.search(origin)
    recovered_id = recovered.group(1).rstrip(".,)") if recovered else None
    if recovered_id != page_id:
        return "", (
            f"the minted ORIGIN does not parse back to this ticket's own page "
            f"id (consumer grammar recovered {recovered_id!r}, expected "
            f"{page_id!r}) — refusing rather than citing the wrong ticket"
        )
    return origin, None


#: The same leading form and word boundary as the readiness gate. The
#: configured token contains only word characters, never a hyphen.
_SPEC_ORIGIN_VERBATIM_RE = re.compile(rf"^verbatim-{re.escape(_ORIGIN_PERSON)}\b") if _ORIGIN_PERSON else None
_SPEC_ORIGIN_QUOTE_SPAN_RE = re.compile(r'"[^"]+"')

#: CS8 — the two `readiness_gate.check_origin` leading forms that fail its
#: condition 1 unconditionally. A spec ORIGIN in one of these shape should
#: never reach Ready (the gate refuses it upstream), so this branch is
#: unreachable through the real ticket -> gate -> mint pipeline today;
#: `resolve_mint_origin` still names the anomaly with a WARN rather than
#: silently falling back, in case a future gate relaxation or a
#: hand-edited spec ever lets one through.
_SPEC_ORIGIN_AI_INFERRED_RE = re.compile(r"^AI-inferred\(")
_SPEC_ORIGIN_AI_INVENTED_RE = re.compile(r"^AI-invented\b")


def _cited_ticket_ids(text: str) -> list[str]:
    """Every `ticket:` id in `text`, trailing `.,)` stripped, consumer order."""
    return [
        match.group(1).rstrip(".,)")
        for match in _TICKET_CITATION_RE.finditer(text or "")
    ]


def foreign_ticket_span(spec_origin: str, page_id: str) -> Optional[str]:
    """The first `ticket:` span in `spec_origin` that does not name `page_id`.

    Compared in canonical page-id form, so a dashed and a dashless spelling
    of the same Notion id are the same page, not a foreign citation. A
    non-UUID token is compared literally. The returned token is the cited
    spelling with trailing `.,)` stripped, the same way the consumer reads
    it, or None when every span names this ticket.
    """
    own = canonical_page_id(page_id)
    for cited in _cited_ticket_ids(spec_origin):
        if canonical_page_id(cited) != own:
            return cited
    return None


def foreign_ticket_refusal(cited: str, page_id: str) -> str:
    """Named refusal for a spec ORIGIN that cites a different page.

    Names both ids. Distinct from layer 3's generic "does not parse back"
    refusal, which remains the backstop for any other mismatch.
    """
    return (
        f"spec ORIGIN cites a foreign ticket span ticket: {cited}, "
        f"not this ticket {page_id} — refusing by name rather than "
        f"minting a row the close would write back to the wrong page"
    )


def split_child_origin(spec_origin: str, *, child_id: str, parent_id: str) -> str:
    """The split path: a child's spec ORIGIN, never a copy of the parent's citation.

    Writes the child's own `ticket:` span and puts `split from <parent>` as
    a prose tail. A parenthetical that only existed to cite the parent is
    dropped, and a bare `ticket: <parent>` token is dropped, so the parent's
    id is never reintroduced as a `ticket:` span. The corrected form mints
    through `resolve_mint_origin`. A child whose spec still carries the
    parent's span is the foreign-span refusal, not a silent rewrite here.
    """
    child = str(child_id).strip()
    parent = str(parent_id).strip()
    if not child:
        raise TriageWaveError("split child carries no page id")
    if not parent:
        raise TriageWaveError("split parent carries no page id")
    if _ORIGIN_FORBIDDEN_TOKEN_RE.search(child) or _ORIGIN_FORBIDDEN_TOKEN_RE.search(parent):
        raise TriageWaveError(
            "split ids must not contain a 'ticket:' token — the tail would "
            "reintroduce a citation"
        )
    if canonical_page_id(child) == canonical_page_id(parent):
        raise TriageWaveError(
            f"split child page id {child} is the parent's — refusing to "
            f"write a ticket span that cites the parent"
        )
    parent_canon = canonical_page_id(parent)

    def _drop_parent_paren(match: re.Match) -> str:
        cited = _cited_ticket_ids(match.group(1))
        if cited and all(canonical_page_id(c) == parent_canon for c in cited):
            return ""
        return match.group(0)

    text = re.sub(r"\s*\(([^()]*)\)", _drop_parent_paren, spec_origin.strip())
    text = _TICKET_CITATION_RE.sub(
        lambda match: (
            ""
            if canonical_page_id(match.group(1).rstrip(".,)")) == parent_canon
            else match.group(0)
        ),
        text,
    )
    text = re.sub(r"[ \t]{2,}", " ", text).strip().rstrip(" ,;")
    return f"{text} (ticket: {child}) split from {parent}"


def resolve_mint_origin(
    ticket: Mapping[str, Any], spec_origin: str, *, mint_date: str
) -> tuple[str, Optional[str], Optional[str]]:
    """`(origin, error, warning)` — seam S10, CS8's copy-vs-fallback decision
    (the CR4 repair).

    A spec ORIGIN carrying a `ticket:` span that names a page other than
    the ticket being evaluated is refused first, by
    `foreign_ticket_refusal`, which names both ids, rather than falling
    through to layer 3's generic parse-back refusal. `split_child_origin`
    is the split path that writes the corrected form — the child's own
    `ticket:` span, `split from <parent>` as a prose tail, never the
    parent's id. That form takes the copy path below and mints.

    When the spec's own `contract: v3` block carries the configured person's verbatim
    "…"` ORIGIN — the form `readiness_gate.check_origin` already required
    to pass before this ticket could reach Ready — the minted ORIGIN is
    THAT LINE copied byte-for-byte, with the ticket id appended in
    `build_origin`'s own CA1 ref form. Still "no model reads the ticket at
    this mint" (must-do 1): this is a string copy plus a citation suffix,
    never a judgment. Layer 3 of `build_origin`'s own forgery defense
    (D19) is re-applied here too — the finished string must parse back to
    this ticket's own page id through the consumer's grammar, or the mint
    is refused rather than citing the wrong ticket; this is what makes the
    ref's TRAILING position (after the spec's own quote, unlike
    `build_origin`'s ref-first form) still safe: whatever the spec's own
    prose contains, only the LAST-verified `ticket:` span can ever match
    this ticket's real id.

    Any other spec ORIGIN form falls back to `build_origin`'s title/
    description form, exactly as every mint did before CS8 — Q1's default:
    `_ORIGIN_FORBIDDEN_QUOTE` stays narrowed to that title path by
    construction, since this branch never calls it on the spec's own
    (already-quoted) text. When the spec's own form is `AI-inferred(...)`
    / `AI-invented` specifically, `warning` names the anomaly so the
    mint's own printed report surfaces it for a human to see; every other
    non-verbatim form (a `structured-election(...)` spec, or one that
    simply never used the quote-and-ref grammar) falls back silently,
    which is the ordinary, unremarkable case.
    """
    if _ORIGIN_PERSON_REFUSAL:
        return "", _ORIGIN_PERSON_REFUSAL, None
    value = spec_origin.strip()
    if value.startswith("verbatim-") and not _SPEC_ORIGIN_VERBATIM_RE.match(value):
        return "", "ORIGIN does not name the configured person", None
    page_id = str(ticket.get("id", "")).strip()
    if page_id:
        foreign = foreign_ticket_span(value, page_id)
        if foreign is not None:
            return "", foreign_ticket_refusal(foreign, page_id), None
    if _SPEC_ORIGIN_VERBATIM_RE.match(value) and _SPEC_ORIGIN_QUOTE_SPAN_RE.search(value):
        page_id = str(ticket.get("id", "")).strip()
        if not page_id:
            return "", "ticket carries no page id", None
        if _TICKET_CITATION_RE.search(page_id) or any(c.isspace() for c in page_id):
            return "", (
                f"ticket page id {page_id!r} is not citation-safe (it "
                f"contains whitespace or a 'ticket:' token) — refusing to "
                f"mint a row whose own citation cannot be parsed back "
                f"unambiguously"
            ), None
        created = str(ticket.get("created_time") or "")[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", created):
            ref = f"(ticket: {page_id}, ticket created {created})"
        else:
            ref = f"(ticket: {page_id}, minted {mint_date})"
        origin = f"{value} {ref}"
        recovered = _TICKET_CITATION_RE.search(origin)
        recovered_id = recovered.group(1).rstrip(".,)") if recovered else None
        if recovered_id != page_id:
            return "", (
                f"the minted ORIGIN does not parse back to this ticket's "
                f"own page id (consumer grammar recovered {recovered_id!r}, "
                f"expected {page_id!r}) — refusing rather than citing the "
                f"wrong ticket"
            ), None
        return origin, None, None

    origin, error = build_origin(ticket, mint_date=mint_date)
    if error is not None:
        return "", error, None
    warning = None
    if _SPEC_ORIGIN_AI_INFERRED_RE.match(value) or _SPEC_ORIGIN_AI_INVENTED_RE.match(value):
        warning = (
            f"spec ORIGIN for ticket {ticket.get('id')!r} reads {value!r}, "
            f"not verbatim for the configured person — the mint fell back to the ticket's own "
            f"title/description form"
        )
    return origin, None, warning


# ---------------------------------------------------------------------------
# S1 — the per-ticket decision seam
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TicketVerdict:
    """Exactly one outcome per Ready-lane ticket.

    `disposition` is `mint` or `refused`; `reasons` names every cause of a
    refusal (empty on a mint). The transcribed cells and contract values are
    populated only on a mint. `row_id` is filled in later by the renderer,
    which is what assigns the wave's own ids.
    """

    page_id: str
    title: str
    disposition: str
    reasons: tuple[str, ...] = ()
    spec_row_id: Optional[str] = None
    item_cell: str = ""
    who_cell: str = ""
    size_cell: str = ""
    source_cell: str = ""
    constraints_cell: str = ""
    contract: Mapping[str, str] = field(default_factory=dict)
    tag_clause: str = ""
    #: CP2 — the distinct `github.com/.../pull/<n>` URLs the doneness probe
    #: found (`check_ticket_doneness`, seam S9). Empty except on a
    #: DISPOSITION_DONE_ALREADY verdict, where it is what the report line
    #: and `doneness_comment` name.
    pr_urls: tuple[str, ...] = ()
    #: CS8 — set only when `resolve_mint_origin` fell back to the title
    #: form because the spec's own ORIGIN read `AI-inferred(...)` /
    #: `AI-invented` (an anomaly the readiness gate should already have
    #: refused upstream). `render_report` prints it as a `WARN` line
    #: directly beneath the row's `MINT` line; `None` on every ordinary
    #: mint and on every refusal.
    origin_warning: Optional[str] = None

    @property
    def minted(self) -> bool:
        return self.disposition == DISPOSITION_MINT


def _refused(ticket: Mapping[str, Any], *reasons: str) -> TicketVerdict:
    return TicketVerdict(
        page_id=str(ticket.get("id", "")).strip(),
        title=collapse_whitespace(ticket.get("title")),
        disposition=DISPOSITION_REFUSED,
        reasons=tuple(reasons),
    )


#: A 32-hex-digit Notion page id, with or without the four dashes and in any
#: case. Notion's own API accepts both spellings and its listings return the
#: dashed one, so the two must compare equal here.
_UUID_HEX_RE = re.compile(r"\A[0-9a-fA-F]{32}\Z")


def canonical_page_id(value: str) -> str:
    """One canonical spelling for a Notion page id: lower-case and dashless
    when the value really is a 32-hex-digit id, otherwise the stripped string
    unchanged.

    D22 (PR #267, codex second-review round). The attended list was compared
    with a bare `page_id in set(attended)`. Reproduced: the SAME id written
    without dashes in the config does not string-match the dashed id a Notion
    listing returns, so a ticket that must never be minted headless was minted
    anyway — the must-do 8 supervised-surface guard silently off by a
    formatting difference Notion itself treats as irrelevant.

    Non-UUID values fall through unchanged rather than being coerced: an
    operator who puts a title or a typo on the attended list should get a
    literal comparison that visibly fails to match, not a normalization that
    invents a match.
    """
    stripped = (value or "").strip()
    bare = stripped.replace("-", "")
    if _UUID_HEX_RE.match(bare):
        return bare.lower()
    return stripped


_NT_MODULE = None


def _is_attended(ticket: Mapping[str, Any]) -> bool:
    """Seat=attended via notion_tasks' own `is_attended` (strip + casefold),
    the one definition every unattended-path reader shares. Loaded lazily
    from the sibling skill, never at import time."""
    global _NT_MODULE
    if _NT_MODULE is None:
        _NT_MODULE = load_module(NOTION_TASKS, "triage_wave_notion_tasks")
    return bool(_NT_MODULE.is_attended(ticket))


def _ticket_is_priority(ticket: Mapping[str, Any]) -> bool:
    """True when the ticket's own `ai_labels` (the flattened list
    `notion_tasks.page_to_dict` emits) carries PRIORITY_LABEL. Pure dict
    lookup, same shape S1 already reads for `ai_labels` elsewhere; a ticket
    with no `ai_labels` key at all reads as not-priority, never raises."""
    return PRIORITY_LABEL in (ticket.get("ai_labels") or [])


def order_priority_first(tickets: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Ordering seam (CQ5, brief must-do 6) — the triage seat's own
    documented ordering (`jobs/ai-coding-tasks/SKILL.md` § Phase 1 step 4:
    "Order: `Priority`-labeled tickets first, then re-engagements, then the
    rest") made mechanical for the mint bridge: every Priority-labeled
    ticket sorts ahead of the rest, a STABLE sort so relative order is
    otherwise unchanged (Python's `sorted` guarantees this). `run()` calls
    this on the ticket list BEFORE evaluating it, so it is what decides
    row-id assignment order and Notion-mutation order for a batch that mints
    more than one row — it never touches the mint-or-refuse VERDICT itself,
    which stays S1's job alone (a Priority label does not make an otherwise
    ineligible ticket eligible; see `_ticket_is_priority` used only here).

    A no-op on every ticket batch that carries no Priority label at all
    (config.json's `ai_labels.priority`, today unread by any `.py` before
    this row) — in particular the existing `ready_tickets.json` fixture,
    whose five tickets all carry `ai_labels: []`, so this row changes
    nothing about the CA1 suite's existing minted-order assertions.
    """
    return sorted(tickets, key=lambda t: 0 if _ticket_is_priority(t) else 1)


def evaluate_ticket(
    ticket: Mapping[str, Any],
    *,
    gate,
    taxonomy,
    attended: Sequence[str] = (),
    mint_date: str,
    required_lane: str = READY_LANE,
) -> TicketVerdict:
    """Seam S1 — one Ready ticket in, one MINT-or-REFUSE verdict out.

    Pure by construction: `gate` and `taxonomy` are the two already-reviewed
    modules this decision leans on (`readiness_gate`, `triage_taxonomy`),
    both of which are themselves pure. Nothing here reads a file, opens a
    socket, or calls a model.

    The refusal ladder, in order (first hit wins, so a refusal always names
    the most specific cause it could):
      1. the ticket's own `status` is not `required_lane` — a mint only ever
         acts on a ticket the data says is still in Ready (D23);
      2. the page id is on the attended list, compared in canonical form
         (headless brief must-do 8) — a row touching the supervised surface
         parks to a sitting;
      3. the ticket carries no `TRIAGE SPECIFICATION:` comment;
      4. that specification does not name exactly one row;
      5. the readiness gate returns NOT-READY (its full verdict is the
         reason text, so the comment posted back says precisely what failed);
      6. the specification's own Queue row or contract block will not parse;
      7. the ticket's `Type` is `topic` or unrecognized;
      8. the ticket's text cannot be transcribed into a safe `ORIGIN`
         (no quotable words, text that would forge the citation, or a
         spec ORIGIN whose `ticket:` span names a different page).
    """
    page_id = str(ticket.get("id", "")).strip()

    lane = str(ticket.get("status") or "").strip()
    if lane != required_lane:
        return _refused(
            ticket,
            f"the ticket's own lane reads {lane or '(absent)'!r}, not "
            f"{required_lane!r} — a mint only ever acts on a ticket the data "
            f"in hand still says is Ready, whatever supplied that data",
        )

    if page_id and canonical_page_id(page_id) in {canonical_page_id(a) for a in attended}:
        return _refused(
            ticket,
            f"page id {page_id} is on the attended list — a row touching the "
            f"supervised surface parks to a sitting and is never minted "
            f"headless (sharpen-headless-wave-2026-09-02.md must-do 8)",
        )

    spec_text = find_spec_comment(ticket)
    if spec_text is None:
        return _refused(
            ticket,
            f"no {SPEC_MARKER} comment on the ticket — the triage seat has "
            f"not written a specification for it",
        )

    spec_row_id, err = discover_spec_row_id(spec_text)
    if err is not None:
        return _refused(ticket, err)

    verdict = gate.check(spec_text, spec_row_id)
    if not verdict.ready:
        return _refused(
            ticket,
            f"readiness gate NOT-READY for spec row {spec_row_id}: "
            + " | ".join(verdict.reasons),
        )

    # READY implies both parses already succeeded inside `check()`; re-running
    # them here is how the transcription gets the actual cell text, and the
    # try/except keeps this function total rather than trusting that
    # implication forever.
    try:
        item_cell, constraints_cell = gate.find_row_cells(spec_text, spec_row_id)
        block = gate.find_contract_block(spec_text, spec_row_id)
    except Exception as exc:  # gate.SotParseError and anything else it raises
        return _refused(ticket, f"could not transcribe spec row {spec_row_id}: {exc}")

    who_cell, size_cell, source_cell = _row_tail_cells(spec_text, spec_row_id)

    tag_clause, tag_err = build_tag_clause(ticket_type_value(ticket), taxonomy)
    if tag_err is not None:
        return _refused(ticket, tag_err)

    origin, origin_err, origin_warning = resolve_mint_origin(
        ticket, block["ORIGIN"], mint_date=mint_date
    )
    if origin_err is not None:
        return _refused(ticket, origin_err)

    contract = dict(block)
    contract["INTENT"] = "CONFIRMED"
    contract["ORIGIN"] = origin
    contract["GOAL"] = build_goal(
        contract.get("GOAL", ""), ticket_type_value(ticket), taxonomy
    )

    return TicketVerdict(
        page_id=page_id,
        title=collapse_whitespace(ticket.get("title")),
        disposition=DISPOSITION_MINT,
        spec_row_id=spec_row_id,
        item_cell=item_cell,
        who_cell=who_cell,
        size_cell=size_cell,
        source_cell=source_cell,
        constraints_cell=replace_tag_clause(constraints_cell, tag_clause),
        contract=contract,
        tag_clause=tag_clause,
        origin_warning=origin_warning,
    )


# ---------------------------------------------------------------------------
# S9 — the doneness probe (CP2, Queue CP): a would-mint ticket whose linked
# PR(s) already merged is refused at mint instead. Split pure/impure the same
# way S1 (`evaluate_ticket`, no I/O) and S3 (`run`, all I/O injected) are:
# `extract_pr_urls` and `pr_view_argv` are pure text-in/text-out;
# `check_ticket_doneness` is the one place that calls the injected
# `gh_runner`, the same shape `_run_notion` gives S3's Notion effects.
# ---------------------------------------------------------------------------

#: `github.com/<owner>/<repo>/pull/<n>`, with or without a scheme/`www.`,
#: embedded anywhere in prose (markdown links, bare pastes, parenthesized),
#: case-insensitive on the host (`GITHUB.COM` matches; canonicalized to
#: lowercase `github.com` by the hardcoded f-string below, never by the
#: match itself). Review finding (PR #324, both lanes): the ORIGINAL pattern
#: had no hostname boundary, so it matched the `github.com` SUBSTRING inside
#: a lookalike host like `notgithub.com` and rewrote it into a real
#: `github.com` URL — wrongly refusing unrelated work. The leading
#: `(?<![\w.-])` requires whatever precedes the optional scheme/`www.` to be
#: a real boundary (start of string, whitespace, `(`, etc.), never another
#: domain-label character, so `notgithub.com`, `mygithub.com`, and
#: `sub.github.com` all correctly fail to match. The trailing `(?=\W|$)`
#: (after an optional `/files`, GitHub's diff-view suffix) requires a
#: non-word character or end-of-string right after the PR number, so
#: `/pull/123abc` can never yield PR `123`.
_PR_URL_RE = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:www\.)?github\.com/"
    r"([^/\s)]+)/([^/\s)]+)/pull/(\d+)(?:/files)?(?=\W|$)",
    re.IGNORECASE,
)


def extract_pr_urls(ticket: Mapping[str, Any]) -> list[str]:
    """Every DISTINCT `github.com/<owner>/<repo>/pull/<n>` URL in the
    ticket's `body` + `comments` (`page_to_dict`, `notion_tasks.py:608`),
    canonicalized to `https://github.com/<owner>/<repo>/pull/<n>` (lowercase
    host; owner/repo/number case preserved from the source text), in
    first-seen order. Pure: a regex scan over already-fetched text, no I/O —
    a missing `body` key degrades to comments-only rather than raising (D5,
    PR #324: the live reader now always fetches `body`, so this only fires
    for a caller that deliberately omits it, e.g. a future `--no-body` use).
    """
    texts = [str(ticket.get("body") or "")]
    texts += [str(c.get("text", "")) for c in (ticket.get("comments") or [])]
    urls: list[str] = []
    for text in texts:
        for owner, repo, num in _PR_URL_RE.findall(text):
            url = f"https://github.com/{owner}/{repo}/pull/{num}"
            if url not in urls:
                urls.append(url)
    return urls


def pr_view_argv(pr_url: str) -> list[str]:
    """The exact `gh pr view` argv for one PR URL. Pure string construction
    — the injected runner (`_run_gh` live) receives exactly this."""
    return ["gh", "pr", "view", pr_url, "--json", "state,mergeCommit"]


def check_ticket_doneness(
    ticket: Mapping[str, Any], *, gh_runner: Callable[[Sequence[str]], str]
) -> tuple[bool, list[str]]:
    """`(all_merged, pr_urls)` for one would-mint ticket.

    `all_merged` is True only when `pr_urls` is non-empty AND every one of
    them parses to `state == "MERGED"`. `gh_runner` is called once per
    DISTINCT URL (never short-circuited, so the full merged-PR list is
    always available for the comment) with `pr_view_argv(url)`. D6 (PR #324
    review): the call itself is wrapped, not just the JSON parse — `_run_gh`
    is expected to catch its own subprocess errors, but an ARBITRARY
    injected `gh_runner` (a test double, or a future adapter) might not, and
    a raise escaping here would abort the WHOLE triage pass over one
    ticket's probe. A raise, empty output, unparseable text, or a missing
    `state` key are all treated identically — NOT merged. This is the CP2
    default named in the brief: a `gh` outage must mint the ticket, never
    silently suppress it, and must never take the run down with it.
    """
    pr_urls = extract_pr_urls(ticket)
    if not pr_urls:
        return False, []
    all_merged = True
    for url in pr_urls:
        try:
            raw = gh_runner(pr_view_argv(url))
            state = json.loads(raw).get("state")
        except Exception:
            state = None
        if state != "MERGED":
            all_merged = False
    return all_merged, pr_urls


def _apply_doneness(
    verdict: TicketVerdict,
    ticket: Mapping[str, Any],
    *,
    gh_runner: Callable[[Sequence[str]], str],
) -> TicketVerdict:
    """A would-mint verdict, doneness-checked. Only ever called on a
    `.minted` verdict (`run()`'s call site); a refused verdict is never
    reconsidered, matching the brief's "before minting" wording."""
    all_merged, pr_urls = check_ticket_doneness(ticket, gh_runner=gh_runner)
    if not all_merged:
        return verdict
    return replace(verdict, disposition=DISPOSITION_DONE_ALREADY, pr_urls=tuple(pr_urls))


def _row_tail_cells(spec_text: str, row_id: str) -> tuple[str, str, str]:
    """`(who, size, source)` — the three columns `find_row_cells` does not
    return. Located by the same 8-cell split the gate uses, and only on a line
    the gate has already accepted, so this can never disagree with it about
    which line is the row. Empty strings if the line cannot be re-found (the
    caller has already proven it exists; this is belt-and-braces, not a
    second parser)."""
    for line in spec_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = _split_cells(stripped)
        if len(cells) == 8 and cells[1] == row_id:
            return cells[3], cells[4], cells[5]
    return "", "", ""


def _split_cells(line: str) -> list[str]:
    """Markdown table split with backslash-escape parity, matching
    `readiness_gate._split_table_row`'s contract exactly (an odd run of
    backslashes escapes the pipe; an even run does not)."""
    cells: list[str] = []
    current: list[str] = []
    run = 0
    for ch in line:
        if ch == "|":
            if run % 2 == 1:
                current.append(ch)
            else:
                cells.append("".join(current))
                current = []
            run = 0
            continue
        current.append(ch)
        run = run + 1 if ch == "\\" else 0
    cells.append("".join(current))
    return [c.strip().replace("\\|", "|") for c in cells]


# ---------------------------------------------------------------------------
# S2 — the transcription seam
# ---------------------------------------------------------------------------


def build_kickoff_block(
    *,
    queue_letter: str,
    row_ids: Sequence[str],
    harness: str,
    model: str,
    sot_path: str,
) -> str:
    """The ROLL kickoff block, harness-neutral by construction (bridge brief
    must-do 9: it "names a harness and a model, and the consumer can exec
    either `claude` or `omp`").

    Deliberately NOT a shell command line. Naming the harness and the model as
    data is what lets a `claude` consumer and an OMP consumer read the same
    block; CA9 adds the OMP manual-paste form beside it. Emitting a literal
    invocation here would also bake one harness's argv into a bridge whose
    whole point is that it has none.
    """
    rows = ", ".join(row_ids)
    return "\n".join(
        [
            f"### Kickoff — ROLL for Queue {queue_letter} (registered, not spawned)",
            "",
            "```",
            f"kickoff-type: {KICKOFF_TYPE_ROLL}",
            f"harness: {harness}",
            f"model: {model}",
            f"queue: {queue_letter}",
            f"rows: {rows}",
            f"sot: {sot_path}",
            "minted-by: skills/chart-wave/triage_wave.py (triage-wave bridge)",
            "note: transcription mint — no model read any ticket at this mint",
            "      (sharpen-bridge-and-omp-seats-2026-09-04.md must-do 1).",
            "      The consumer execs its own harness; this block names one",
            "      and pins a model, it does not invoke either.",
            "```",
        ]
    )


def render_queue_section(
    verdicts: Sequence[TicketVerdict],
    *,
    queue_letter: str,
    mint_date: str,
    harness: str,
    model: str,
    sot_path: str,
) -> str:
    """Seam S2 — the exact markdown a `--write` appends to the SoT.

    Pure. One `## Queue <letter>` heading, the six-column table (header +
    separator recognized by `skills/_lib/sot_rows.py`, so a minted row is
    findable by the same grammar the readiness gate imports), one
    `contract: v3` block per row, then the kickoff block.
    """
    minted = [v for v in verdicts if v.minted]
    row_ids = [f"{queue_letter}{i}" for i, _ in enumerate(minted, start=1)]

    lines = [
        f"## Queue {queue_letter} — minted {mint_date} by "
        f"`skills/chart-wave/triage_wave.py` (the triage-wave bridge): "
        f"{len(minted)} row(s) transcribed from the Notion Ready lane. "
        f"Each row's ORIGIN is its own ticket's text; **no model read a "
        f"ticket at this mint** (`sharpen-bridge-and-omp-seats-2026-09-04.md` "
        f"must-do 1, RATIFIED 2026-09-04).",
        "",
        _sot_rows.QUEUE_TABLE_HEADER,
        _sot_rows.QUEUE_TABLE_SEPARATOR,
    ]
    for row_id, v in zip(row_ids, minted):
        lines.append(
            "| "
            + " | ".join(
                [
                    row_id,
                    escape_table_cell(v.item_cell),
                    escape_table_cell(v.who_cell),
                    escape_table_cell(v.size_cell),
                    escape_table_cell(v.source_cell),
                    escape_table_cell(v.constraints_cell),
                ]
            )
            + " |"
        )
    lines.append("")

    for row_id, v in zip(row_ids, minted):
        lines.append(f"**{row_id}**")
        lines.append(_grammar.CONTRACT_MARKER)
        for key in _grammar.CONTRACT_FIELDS:
            lines.append(f"{key}: {v.contract.get(key, '')}")
            if key == "ORIGIN":
                for optional in ("adr", "follow_up"):
                    if optional in v.contract:
                        lines.append(f"{optional}: {v.contract[optional]}")
        lines.append("")

    lines.append(
        build_kickoff_block(
            queue_letter=queue_letter,
            row_ids=row_ids,
            harness=harness,
            model=model,
            sot_path=sot_path,
        )
    )
    lines.append("")
    return "\n".join(lines)


# Ledger planning is pure; only read_ledger and file_wave open the database.
TARGET_REPO_RE = re.compile(r"(?i)\btarget repo\b\s*[:=]\s*`?([^\s`,;)|]+)")
_PLAIN_REPO_RE = re.compile(r"(?!\.{1,2}\Z)[A-Za-z0-9._-]+")


class LedgerConfigurationError(TriageWaveError):
    """An existing ledger is required, in dry runs as well as writes."""


class LedgerFileError(TriageWaveError):
    """Filing refused or failed; no SoT append or Notion call may follow."""


@dataclass(frozen=True)
class LedgerView:
    keys: frozenset[str]
    ids: frozenset[str]
    holders: Mapping[str, tuple[tuple[str, str], ...]]


@dataclass(frozen=True)
class PlannedEvent:
    kind: str
    item_id: str
    payload: Mapping[str, Any]
    idempotency_key: str


@dataclass(frozen=True)
class PlannedRow:
    item_id: str
    source: str
    content: Mapping[str, str]
    target_repo: Optional[str]


@dataclass(frozen=True)
class WavePlan:
    key: str
    events: tuple[PlannedEvent, ...]
    rows: tuple[PlannedRow, ...]


def _ledger_modules():
    lib = str(SKILLS_DIR / "_lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    from ledger import store
    from ledger.verbs import spec
    return store, spec


def _ledger_path() -> str:
    db = os.environ.get("LEDGER_DB", "").strip()
    if not db:
        raise LedgerConfigurationError("triage_wave_ledger_not_configured")
    return db


def _ledger_view(lg) -> LedgerView:
    # The readonly reader and the transaction recheck use the same projection.
    # A read transaction keeps item status and creation payloads on one snapshot.
    items = {item["item_id"]: item["status"] for item in lg.items()}
    keys: set[str] = set()
    holders: dict[str, list[tuple[str, str]]] = {}
    for event in lg.events(kind="item.created"):
        if "queue" in event.payload:
            keys.add(event.payload["queue"])
        source = event.payload.get("source")
        if source:
            holders.setdefault(source, []).append((event.item_id, items[event.item_id]))
    return LedgerView(frozenset(keys), frozenset(items),
                      {source: tuple(values) for source, values in holders.items()})


def read_ledger() -> LedgerView:
    db = _ledger_path()
    try:
        store, _ = _ledger_modules()
        with store.open_ledger_readonly(db) as lg:
            lg._conn.execute("BEGIN")
            return _ledger_view(lg)
    except Exception as exc:
        # Includes the vendored LedgerError, SyncPathError and sqlite3.Error,
        # even if loading the vendored library itself failed.
        raise LedgerConfigurationError(
            f"triage_wave_ledger_unreadable: {collapse_whitespace(str(exc))}") from exc


def ticket_source(verdict: TicketVerdict) -> str:
    return f"https://www.notion.so/{canonical_page_id(verdict.page_id)}"


def target_repos(verdict: TicketVerdict) -> list[str]:
    cells = (verdict.item_cell, verdict.who_cell, verdict.size_cell,
             verdict.source_cell, verdict.constraints_cell, *verdict.contract.values())
    return sorted({match.rstrip(".") for cell in cells
                   for match in TARGET_REPO_RE.findall(cell)})


def render_row_spec(row_id: str, verdict: TicketVerdict) -> str:
    """One bound contract-v3 block, followed by the transcribed table cells."""
    lines = [f"**{row_id}**", _grammar.CONTRACT_MARKER]
    for key in _grammar.CONTRACT_FIELDS:
        lines.append(f"{key}: {verdict.contract.get(key, '')}")
        if key == "ORIGIN":
            for optional in ("adr", "follow_up"):
                if optional in verdict.contract:
                    lines.append(f"{optional}: {verdict.contract[optional]}")
    lines.extend(["", f"Who: {verdict.who_cell}", f"Size: {verdict.size_cell}",
                  f"Source: {verdict.source_cell}",
                  f"Constraints / gate: {verdict.constraints_cell}"])
    return "\n".join(lines) + "\n"


def plan_wave(minted: Sequence[TicketVerdict], key: str, mint_date: str,
              harness: str, model: str) -> WavePlan:
    parent = f"triage-wave-{key}"
    prefix = f"triage-wave:{key}"
    row_ids = [f"{key}{i}" for i in range(1, len(minted) + 1)]
    note = "\n".join([
        f"kickoff-type: {KICKOFF_TYPE_ROLL}", f"harness: {harness}", f"model: {model}",
        f"queue: {key}", f"rows: {', '.join(row_ids)}",
        "minted-by: skills/chart-wave/triage_wave.py",
    ])
    events = [
        PlannedEvent("item.created", parent, {
            "type": "initiative", "title": f"Triage wave {key} ({mint_date})",
            "source": prefix}, f"{prefix}:created"),
        PlannedEvent("item.note", parent, {"text": note}, f"{prefix}:note"),
    ]
    rows = []
    for row_id, verdict in zip(row_ids, minted):
        source = ticket_source(verdict)
        title = collapse_whitespace(verdict.item_cell) or verdict.title
        payload = {"type": "ticket", "title": title, "source": source, "queue": key}
        repos = target_repos(verdict)
        target = repos[0] if repos else None
        if target is not None:
            payload["target_repo"] = target
        content = {"title": title, "body_md": render_row_spec(row_id, verdict)}
        if verdict.size_cell in ("S", "M", "L"):
            content["size"] = verdict.size_cell
        events.extend([
            PlannedEvent("item.created", row_id, payload, f"{prefix}:{row_id}:created"),
            PlannedEvent("item.linked", row_id, {"rel": "child-of", "target": parent},
                         f"{prefix}:{row_id}:link"),
        ])
        rows.append(PlannedRow(row_id, source, content, target))
    return WavePlan(key, tuple(events), tuple(rows))


def file_wave(plan: WavePlan) -> None:
    """Phase 1 is atomic. Phase 2 uses the reserved spec writer, never nested.

    On phase-2 failure the parent, rows and links remain, possibly with only
    some specs. No caller may append or flip. Close those items and clear
    ticket refs before re-minting; a rerun otherwise refuses their sources.
    Concurrent writers serialize at BEGIN IMMEDIATE and recheck live state.
    """
    try:
        store, spec = _ledger_modules()
        operator = os.environ.get("LEDGER_OPERATOR", "").strip()
        actor = f"{operator}/triage_wave" if operator else "triage_wave"
        stamps = {"actor": actor, "harness": "triage-wave"}
        with store.open_ledger(_ledger_path(), create=False) as lg:
            with lg.transaction():
                view = _ledger_view(lg)
                if plan.key in view.keys:
                    raise LedgerFileError(f"triage_wave_ledger_key_taken: {plan.key}")
                for event in plan.events:
                    if event.kind == "item.created" and event.item_id in view.ids:
                        raise LedgerFileError(f"triage_wave_ledger_id_taken: {event.item_id}")
                for row in plan.rows:
                    for holder, status in view.holders.get(row.source, ()):
                        if status != "closed":
                            raise LedgerFileError(
                                f"triage_wave_ledger_source_held: {holder} ({status})")
                for event in plan.events:
                    lg.append(kind=event.kind, item_id=event.item_id,
                              payload=event.payload, idempotency_key=event.idempotency_key,
                              **stamps)
            for row in plan.rows:
                spec.set_spec(lg, row.item_id, row.content, source=row.source, **stamps)
    except LedgerFileError:
        raise
    except Exception as exc:
        raise LedgerFileError(
            f"triage_wave_ledger_file_failed: {collapse_whitespace(str(exc))}") from exc


def refusal_comment(verdict: TicketVerdict) -> str:
    """The comment `--write` posts on a refused ticket. It stays in Ready."""
    reasons = "\n".join(f"- {r}" for r in verdict.reasons)
    return (
        "TRIAGE WAVE: not minted — this ticket stays in the Ready lane.\n\n"
        f"{reasons}\n\n"
        "No Queue row was created and no lane was changed. Fix the cause "
        "above (usually: re-run the triage seat so it writes a passing "
        f"{SPEC_MARKER} comment) and the next triage wave will pick it up."
    )


def doneness_comment(verdict: TicketVerdict) -> str:
    """The one comment `--write` posts on a DONE-ALREADY ticket (CP2). Lane
    is deliberately not mentioned as changed — CP3 owns lane moves, this
    module never calls `set_lane` for a non-minted verdict."""
    prs = "\n".join(f"- {u}" for u in verdict.pr_urls)
    return (
        "TRIAGE WAVE: not minted — every linked PR is already merged.\n\n"
        f"{prs}\n\n"
        "No Queue row was created. This ticket's lane was left as-is."
    )


# ---------------------------------------------------------------------------
# S4 — the harness-neutral continuation registration seam
# ---------------------------------------------------------------------------


def build_kickoff_argv(
    *,
    continuation_path: str,
    ask_id: str,
    row_key: str,
    repo: str,
    cwd: str,
    session_id: str,
    expires_at: str,
    model: str,
    harness: str = HARNESS_CLAUDE,
    python_bin: Optional[str] = None,
    verbs: Sequence[str] = (KICKOFF_VERB,),
) -> list[str]:
    """Seam S4 — the exact argv that registers this wave's ROLL continuation.

    `--harness` is ALWAYS passed (default `claude`) and is simply forwarded
    when a caller asks for `omp`: this module implements no OMP support, it
    just refuses to hardcode `claude` where a parameter belongs (bridge brief
    must-do 9). See the module docstring for why passing it unconditionally —
    and therefore failing loudly until CA4 lands the flag — is the right
    failure mode.
    """
    if harness not in HARNESSES:
        raise TriageWaveError(
            f"unknown harness {harness!r} — expected one of {list(HARNESSES)}"
        )
    argv = [python_bin or sys.executable, continuation_path, KICKOFF_VERB,
            "--ask-id", ask_id,
            "--row-key", row_key,
            "--repo", repo,
            "--cwd", cwd,
            "--session-id", session_id,
            "--expires-at", expires_at,
            "--model", model,
            "--kickoff-type", KICKOFF_TYPE_ROLL,
            "--harness", harness]
    for verb in verbs:
        argv += ["--verb", verb]
    return argv


# ---------------------------------------------------------------------------
# S3 — the orchestration seam and its injected effects
# ---------------------------------------------------------------------------


@dataclass
class Effects:
    """Every side effect this module can perform, injected.

    A dry run gets an instance whose callables all record and return; that is
    what makes "`--dry-run` touches nothing" a structural property rather than
    a promise. `read_ready_tickets` is here too: a dry run against fixtures
    must be able to avoid the network entirely.
    """

    read_ready_tickets: Callable[[], list[dict]]
    read_ledger: Callable[[], LedgerView]
    file_wave: Callable[[WavePlan], None]
    set_lane: Callable[[str, str], str | None]
    set_ref: Callable[[str, str], str | None]
    post_comment: Callable[[str, str], None]
    append_sot: Callable[[str], None]
    register_kickoff: Callable[[list[str]], None]
    commit_sot: Callable[[str], None]
    #: CQ5 Q1's DEFAULTABLE default — `(page_id, title, row_id)` in, no
    #: return value. Called once per minted ticket, ONLY on a `--only`-scoped
    #: run (the priority path — see `run()`'s § Mutation ordering addendum
    #: below), never on the ordinary full-batch pass. `null_effects` makes it
    #: raise like every other mutation; `live_effects` wires it to the
    #: declared `NOTIFY_SCRIPT` socket, with no default delivery path.
    notify_priority: Callable[[str, str, str], None]
    #: Called once under `--write`, before the kickoff is registered and only
    #: when a section was minted: cut the temporary worktree the append lands
    #: in, so a fetch or worktree failure refuses the mint with nothing
    #: registered, written or flipped. A no-op by default.
    prepare_sot: Callable[[], None] = lambda: None
    #: Called by `_main` after `run()` returns or raises: removes the
    #: temporary worktree (or reports it by name when it cannot be removed)
    #: and returns a one-line note, or None. A no-op by default.
    finish_sot: Callable[[], Optional[str]] = lambda: None


@dataclass
class RunResult:
    verdicts: list[TicketVerdict]
    queue_letter: Optional[str]
    section: str
    row_ids: list[str]
    kickoff_argv: list[str]
    commit_action: str
    commit_reason: str
    report: str
    #: Ready tickets skipped because Seat=attended (not minted, not refused).
    seat_attended_ids: list[str] = field(default_factory=list)
    #: A kept live ref parks the SoT mint; the wrapper must not publish READY.
    exit_code: int = 0

    @property
    def minted(self) -> list[TicketVerdict]:
        return [v for v in self.verdicts if v.minted]

    @property
    def refused(self) -> list[TicketVerdict]:
        return [v for v in self.verdicts if not v.minted]


def _type_source_line(typeless: int, total: int) -> str:
    """One line, printed EVERY run including the zero case, naming how many
    tickets carried no readable `Type` field.

    `notion_tasks.py::page_to_dict` emits `type` from the Type select, so a
    batch of live tickets can carry a readable Type and the `/topic`
    refusal can fire. A run that printed nothing here would be
    indistinguishable from one where every ticket had a Type, the same
    rule the calibration and registry prints already carry in
    `chart-wave/SKILL.md` § Safety rails.
    """
    if total and typeless == total:
        return (
            f"type-source: {typeless} of {total} tickets carried NO readable "
            f"Type field — every row tagged BAU by the stated default (see "
            f"ticket_type_value's docstring: the mint never infers a Type)"
        )
    return (
        f"type-source: {total - typeless} of {total} tickets carried a "
        f"readable Type field; {typeless} defaulted to BAU with the reason "
        f"stated"
    )


def render_report(
    *,
    verdicts: Sequence[TicketVerdict],
    row_ids: Sequence[str],
    write: bool,
    sot_path: str,
    queue_letter: Optional[str],
    section: str,
    kickoff_argv: Sequence[str],
    commit_action: str,
    commit_reason: str,
    typeless: int = 0,
    total_read: Optional[int] = None,
    only: Sequence[str] = (),
    priority_only: bool = False,
    only_not_priority: Sequence[str] = (),
    notify_failures: Sequence[tuple[str, str]] = (),
    human_edit_skips: Sequence[tuple[str, str]] = (),
    lane_refusals: Sequence[tuple[str, str]] = (),
    seat_attended_ids: Sequence[str] = (),
    kept_refs: Sequence[tuple[str, str]] = (),
) -> str:
    """The run's whole stdout. Every disposition is printed, including the
    zero cases — a run that prints nothing is indistinguishable from a run
    that never read the lane (`chart-wave/SKILL.md` § Safety rails' own
    "silence is not a legal third option").

    `only`/`priority_only`/`only_not_priority`/`notify_failures` are CQ5
    fix-forward additions (F1/F3/F4): four dedicated, greppable lines a
    wrapper or operator can key an alert on —
    `only-no-match`/`priority-no-match` (F3, a scoped run that minted
    nothing), `only-not-priority` (F4, an `--only` id minted without the
    notification because it does not carry the label), and
    `notify-failed` (F1, a priority post that raised but did not abort the
    run). All four default to "not applicable" (empty/False), so an
    unscoped call — every pre-CQ5 test in this suite — renders byte-for-byte
    what it always has.
    """
    mode = "WRITE" if write else "DRY RUN (nothing written)"
    minted = [v for v in verdicts if v.minted]
    refused = [v for v in verdicts if not v.minted]
    lines = [
        f"triage-wave bridge — {mode}",
        f"sot: {sot_path}",
        f"ready tickets read: {len(verdicts)}",
        f"minted: {len(minted)} · refused: {len(refused)}",
        f"queue letter: {queue_letter or '(none — nothing to mint)'}",
        _type_source_line(typeless, len(verdicts) if total_read is None else total_read),
        f"seat-attended-skipped: {len(seat_attended_ids)}"
        + (f" ({', '.join(seat_attended_ids)})" if seat_attended_ids else ""),
        "",
    ]
    ids = list(row_ids)
    for v in verdicts:
        if v.minted:
            row_id = ids.pop(0) if ids else "?"
            lines.append(
                f"MINT   {row_id}  ticket {v.page_id}  (spec row "
                f"{v.spec_row_id})  {v.tag_clause.splitlines()[0]}"
            )
            # CS8 — an anomalous spec ORIGIN (`AI-inferred(...)` /
            # `AI-invented`) still minted on the title-form fallback, but
            # the anomaly is named here for a human to see.
            if v.origin_warning:
                lines.append(f"WARN   {row_id}  ORIGIN: {v.origin_warning}")
        elif v.disposition == DISPOSITION_DONE_ALREADY:
            lines.append(f"DONE-ALREADY? {v.page_id} — {', '.join(v.pr_urls)}")
        else:
            lines.append(f"REFUSE       ticket {v.page_id}  — {v.reasons[0]}")
            for extra in v.reasons[1:]:
                lines.append(f"             — {extra}")
    lines.append("")
    if section:
        lines.append(f"--- proposed SoT append ({len(minted)} row(s)) ---")
        lines.append(section.rstrip())
        lines.append("--- end of proposed SoT append ---")
        lines.append("")
    if kickoff_argv:
        verb = "registered" if write else "NOT registered (dry run)"
        lines.append(f"ROLL continuation {verb}: {' '.join(kickoff_argv)}")
    else:
        lines.append("ROLL continuation: none — no row minted, nothing to kick off")
    lines.append(f"SoT commit+push: {commit_action} — {commit_reason}")
    # F3 (review, loud-failure amendment to D6): a scoped run that minted
    # nothing gets a dedicated, greppable line — NOT the generic
    # "queue letter: (none — nothing to mint)" line above, which also fires
    # on an ordinary unscoped zero-mint run and is deliberately left quiet.
    if only and not minted:
        lines.append(
            "only-no-match: none of the --only id(s) matched a mintable "
            "Ready ticket"
        )
    if priority_only and not minted:
        lines.append("priority-no-match: 0 Ready tickets carry Priority")
    # F4: an --only id that minted without carrying the Priority label —
    # still minted (the operator's own scope choice), but no notification.
    for pid in only_not_priority:
        lines.append(f"only-not-priority: {pid}")
    # F1: a priority post that raised — reported, never fatal.
    for pid, reason in notify_failures:
        lines.append(f"notify-failed: {pid} {reason}")
    for pid, field_name in human_edit_skips:
        lines.append(f"human-edit-since-last-write {pid} {field_name}")
    for pid, reason in lane_refusals:
        lines.append(f"lane-write-refused {pid} {reason}")
    for pid, ref in kept_refs:
        lines.append(f"sot-ref-kept {pid} {ref}")
    return "\n".join(lines)


def run(
    *,
    effects: Effects,
    sot_text: str,
    sot_path: str,
    model: str,
    write: bool = False,
    attended: Sequence[str] = (),
    only: Sequence[str] = (),
    priority_only: bool = False,
    harness: str = HARNESS_CLAUDE,
    gate=None,
    taxonomy=None,
    commit_gate: Optional[Callable[[], tuple[str, str]]] = None,
    mint_date: Optional[str] = None,
    ask_id: Optional[str] = None,
    session_id: Optional[str] = None,
    repo: str = "foundry",
    cwd: Optional[str] = None,
    expires_at: Optional[str] = None,
    continuation_path: str = str(CONTINUATION),
    gh_runner: Optional[Callable[[Sequence[str]], str]] = None,
    config: Optional[dict] = None,
) -> RunResult:
    """Seam S3 — the whole run, with every effect injected.

    § Mutation ordering and recovery
    ---------------------------------------------------------------------
    All reads and refusals precede mutation. Under --write: prepare the
    temporary SoT worktree, register an armed/inert kickoff, file the ledger
    wave (one transaction, then each spec), append the SoT, write each
    ticket's ref then lane, comment, commit/push, notify Priority last.

    Phase-1 failure rolls back the wave. Phase-2 failure leaves its items
    and any earlier specs, but no SoT append or Notion write. A rerun refuses
    their open sources; close the wave and rows before re-minting. After a
    Notion failure, finish_sot parks the append: complete that wave manually
    or close its items, clear refs and return tickets to Ready. A push
    failure likewise parks the append; repair it before the next CHART.
    Concurrent ledger writers are checked again under the filing transaction.
    A later ref writer is caught by set-ref's live kept-ref result.

    § The doneness probe (CP2, seam S9)
    ------------------------------------
    Applied here, BEFORE the mutation section, to every would-mint verdict:
    `gh_runner=None` (the default) skips it entirely — a caller that never
    passes one gets today's behaviour unchanged. `_main` always passes the
    live `_run_gh`.

    § Mint scope — `only` and `priority_only` (CQ5, brief must-do 6, the
    urgent path; `priority_only` added on fix-forward review, F2)
    ------------------------------------------------------------------------
    `only=()` and `priority_only=False` (the defaults) are a no-op: every
    eligible Ready ticket is considered, unchanged from before this row.
    These two are MUTUALLY EXCLUSIVE — passing both raises `TriageWaveError`
    (the CLI refuses the combination with an argparse-level usage error
    before this function is ever called; this function guards it too, for
    every other caller).

    `only` (the OPERATOR's id-scope tool) narrows the tickets this run even
    EVALUATES to those whose id (compared canonically, the same
    `canonical_page_id` the attended list already uses) is named — every
    other Ready ticket is invisible to this run: not evaluated, not refused,
    not commented on, not touched in any way. A named id that is not, in
    fact, a currently-Ready ticket simply never matches anything in
    `effects.read_ready_tickets()`'s output. A named id that IS Ready but
    fails the readiness gate (or lacks a specification, or is on the
    attended list, etc.) is refused with the SAME reason it would get in an
    unscoped run — `only` changes which tickets are considered, never the
    eligibility rule that decides each one's verdict (S1, `evaluate_ticket`,
    is untouched by this row). `only` does NOT require the named ticket(s)
    to carry the Priority label — an id that does not is still minted (it is
    the operator's own scope choice), but is reported `only-not-priority:
    <id>` and gets no notification (F4 — see § The priority notification below).

    `priority_only` (the SELF-SELECTING mode, F2/the orchestrator's ruling
    on the contested "minted alone" reading) is this module choosing its
    OWN scope: every currently-Ready ticket carrying AI Label `Priority`
    (`_ticket_is_priority`, the same label this module's `order_priority_
    first` already reads — no ids from the caller at all). Every ticket it
    selects DOES carry the label by construction, so every one of them also
    calls the priority notifier.

    F3 (review, loud-failure amendment to D6): a zero-mint run under EITHER
    `only` or `priority_only` is no longer a quiet no-op. The report carries
    a dedicated greppable line (`only-no-match` / `priority-no-match: 0
    Ready tickets carry Priority`) and `_main` exits 3 (see its own
    docstring's EXIT CODES note) so an operator/wrapper can alert on it —
    an ordinary unscoped run minting zero rows is unaffected (that was
    never loud and still isn't; `queue letter: (none — nothing to mint)`
    already said so).

    Ordering: whatever scope selects (or the full batch, when neither `only`
    nor `priority_only` is set) is passed through `order_priority_first`
    before evaluation, so a Priority-labeled ticket always becomes the
    lowest row id among whatever mints in this run
    (`jobs/ai-coding-tasks/SKILL.md` § Phase 1 step 4) — this applies to
    EVERY run, not only a scoped one (D7 in the PR body).

    § The priority notification — `notify_priority` (CQ5 Q1)
    ------------------------------------------------------------------------
    Only ever attempted when `only` or `priority_only` scoped this run AND
    `write` is True, and only for a minted ticket that actually carries the
    Priority label (always true under `priority_only`; conditional under
    `only` — see F4 above) — the ordinary full-batch pass never gains this
    side effect; its behaviour stays byte-for-byte what it was before this
    row. One call per qualifying minted ticket, placed LAST in the mutation
    section (after the commit/push decision) — see
    `make_priority_notifier`'s own docstring for why.

    F1 (review, BLOCKER): each call is wrapped in its own try/except —
    `Exception` broadly, since `notify_priority` is an arbitrary injected
    callable. A failure is recorded as one `notify-failed: <page_id>
    <reason>` report line and NEVER re-raised and NEVER changes `_main`'s
    exit code: every Notion mutation and the SoT commit+push have already
    landed by the time this runs (see `make_priority_notifier`'s own
    docstring), so a notifier hiccup must never look like the whole run
    failed — the wrapper still reaches `continuation.py ready`.
    """
    if only and priority_only:
        raise TriageWaveError(
            "run(): `only` and `priority_only` are mutually exclusive — "
            "`only` is the operator's own id list, `priority_only` selects "
            "every Priority-labeled Ready ticket itself; pass at most one"
        )

    gate = gate or load_module(READINESS_GATE, "triage_wave_readiness_gate")
    taxonomy = taxonomy or load_module(TRIAGE_TAXONOMY, "triage_wave_taxonomy")
    mint_date = mint_date or _dt.date.today().isoformat()

    ledger = effects.read_ledger()
    tickets = effects.read_ready_tickets()
    #: Seat=attended tickets are never built by the unattended wave: drop
    #: them BEFORE any verdict, so they are neither minted nor refused and
    #: get no refusal comment (a daily comment on a ticket that is waiting
    #: for the owner would be spam). Surfaced in the report instead.
    seat_attended_ids = [
        str(t.get("id", "")).strip() for t in tickets if _is_attended(t)
    ]
    tickets = [t for t in tickets if not _is_attended(t)]
    if only:
        only_canon = {canonical_page_id(o) for o in only}
        tickets = [
            t for t in tickets
            if canonical_page_id(str(t.get("id", ""))) in only_canon
        ]
    elif priority_only:
        tickets = [t for t in tickets if _ticket_is_priority(t)]
    tickets = order_priority_first(tickets)
    #: page_id -> carries Priority, computed once over the (already scoped)
    #: ticket list this run actually evaluates — F4's per-ticket notification
    #: gate under `only` reads this rather than re-deriving it from a
    #: TicketVerdict, which does not carry `ai_labels` at all.
    priority_by_page = {
        str(t.get("id", "")).strip(): _ticket_is_priority(t) for t in tickets
    }
    verdicts = [
        evaluate_ticket(
            t, gate=gate, taxonomy=taxonomy, attended=attended, mint_date=mint_date
        )
        for t in tickets
    ]
    if gh_runner is not None:
        verdicts = [
            _apply_doneness(v, t, gh_runner=gh_runner) if v.minted else v
            for v, t in zip(verdicts, tickets)
        ]
    typeless = sum(1 for t in tickets if ticket_type_value(t) is None)
    candidate = next_wave_key(existing_queue_letters(sot_text), ledger.keys)
    reused_sources: list[tuple[str, str]] = []
    selected: list[TicketVerdict] = []
    count = 0
    for verdict, ticket in zip(verdicts, tickets):
        if verdict.minted:
            holders = ledger.holders.get(ticket_source(verdict), ())
            held = next(((item, status) for item, status in holders if status != "closed"), None)
            repos = target_repos(verdict)
            planned_id = f"{candidate}{count + 1}"
            ref = str(ticket.get("sot_ref") or "").strip()
            if held:
                verdict = _refused(ticket, f"already filed in the ledger as {held[0]} ({held[1]})")
            elif len(repos) > 1:
                verdict = _refused(ticket, f"target repo ambiguous: {', '.join(repos)}")
            elif repos and not _PLAIN_REPO_RE.fullmatch(repos[0]):
                verdict = _refused(ticket, f"target repo not a plain name: {repos[0]}")
            elif ref and ref != planned_id:
                verdict = _refused(ticket, f"SoT ref already names {ref}; clear it before re-minting")
            else:
                count += 1
                reused_sources.extend((verdict.page_id, item) for item, _ in holders)
        selected.append(verdict)
    verdicts = selected
    minted = [v for v in verdicts if v.minted]
    queue_letter = candidate if minted else None
    row_ids = [f"{queue_letter}{i}" for i in range(1, len(minted) + 1)]
    for row_id in (*row_ids, f"triage-wave-{queue_letter}") if minted else ():
        if row_id in ledger.ids:
            raise LedgerFileError(f"triage_wave_ledger_id_taken: {row_id}")
    plan = plan_wave(minted, queue_letter, mint_date, harness, model) if minted else None
    section = (
        render_queue_section(
            verdicts,
            queue_letter=queue_letter,
            mint_date=mint_date,
            harness=harness,
            model=model,
            sot_path=sot_path,
        )
        if minted
        else ""
    )

    kickoff_argv: list[str] = []
    if minted:
        # CR cycle 0: the registration's session id is a fresh identity for
        # the CONSUMING spawn, not a human-readable label for this mint —
        # `build_spawn_argv` (launchd-kit/elicitation.py, BY10) refuses
        # anything that is not a canonical uuid, and it did so three steps
        # downstream of this one, headless, after the SoT append and lane
        # flips had already happened (`session_id_malformed`, observed live
        # 2026-09-11 on the old `f"triage-wave-{mint_date}"` default). An
        # explicit `session_id` (a caller-supplied override; there is no CLI
        # flag for it today) is format-checked against the SAME allowlist
        # HERE, at mint time, so a malformed value fails loudly with a
        # `TriageWaveError` instead of silently reaching `ready/` and dying
        # at claim time.
        if session_id is not None and not _SESSION_ID_RE.match(session_id):
            raise TriageWaveError(
                f"session_id {session_id!r} is not a canonical uuid — "
                "build_spawn_argv (launchd-kit/elicitation.py, SESSION_ID_RE) "
                "would refuse it at claim time as session_id_malformed; "
                "leave session_id unset to mint a fresh uuid4"
            )
        kickoff_argv = build_kickoff_argv(
            continuation_path=continuation_path,
            ask_id=ask_id or str(uuid.uuid4()),
            row_key=queue_letter,
            repo=repo,
            cwd=cwd or str(Path(sot_path).expanduser().resolve().parent.parent),
            session_id=session_id or str(uuid.uuid4()),
            expires_at=expires_at or _default_expiry(),
            model=model,
            harness=harness,
        )

    commit_action, commit_reason = ("not-attempted", "dry run — nothing written")
    #: F1/F4 (review) — populated only under `--write` with `only`/
    #: `priority_only` scoping this run; always empty otherwise. Read by
    #: `render_report` below to emit the `notify-failed:`/`only-not-
    #: priority:` lines.
    notify_failures: list[tuple[str, str]] = []
    human_edit_skips: list[tuple[str, str]] = []
    lane_refusals: list[tuple[str, str]] = []
    kept_refs: list[tuple[str, str]] = []
    only_not_priority: list[str] = []
    if write:
        # The kickoff stays armed/inert if filing fails; nothing is flipped.
        if section:
            effects.prepare_sot()
        if kickoff_argv:
            effects.register_kickoff(kickoff_argv)
        if plan is not None:
            effects.file_wave(plan)
        if section:
            effects.append_sot(section)
        # `row_id_by_page` — each minted verdict's own SoT row id (S2's
        # `row_ids`, positionally zipped against `minted` the same way
        # `render_queue_section` derives the table's own row ids), so the
        # `SoT ref` write below cites the exact row this ticket became,
        # not merely "some row minted this run" (CP3, G6: a ticket whose
        # minted row reaches a terminal state must be findable back from
        # the ticket, and `SoT ref` is that pointer, filled at mint time).
        #
        # Ref before lane keeps a failed ticket discoverable in Ready.
        # An empty-only set-ref may keep a concurrent writer's other id;
        # that stops this ticket's flip and holds the SoT commit.
        row_id_by_page = dict(zip((v.page_id for v in minted), row_ids))
        for v in verdicts:
            if v.minted:
                ref_result = effects.set_ref(v.page_id, row_id_by_page[v.page_id])
                if ref_result == "human-edit-since-last-write":
                    human_edit_skips.append((v.page_id, "SoT ref"))
                    continue
                if ref_result and ref_result.startswith("ref-kept:"):
                    kept_refs.append((v.page_id, ref_result.removeprefix("ref-kept:")))
                    continue
                lane_result = effects.set_lane(v.page_id, IN_WAVE_LANE)
                if lane_result == "human-edit-since-last-write":
                    human_edit_skips.append((v.page_id, "Lane"))
                elif lane_result and lane_result.startswith("guard-refused:"):
                    lane_refusals.append((v.page_id, lane_result.removeprefix("guard-refused:").strip()))
        for v in verdicts:
            if v.disposition == DISPOSITION_DONE_ALREADY:
                effects.post_comment(v.page_id, doneness_comment(v))
            elif not v.minted:
                effects.post_comment(v.page_id, refusal_comment(v))
        if section and (human_edit_skips or lane_refusals or kept_refs):
            commit_action, commit_reason = (
                "not-attempted", "ticket write skipped or refused; inspect local changes"
            )
        elif section:
            commit_action, commit_reason = (
                commit_gate()
                if commit_gate
                else default_commit_gate(sot_path=sot_path, config=config)
            )
            if commit_action == "push":
                effects.commit_sot(
                    f"docs(wave): mint Queue {queue_letter} from the Notion "
                    f"Ready lane (triage-wave bridge)"
                )
        else:
            commit_action, commit_reason = ("not-attempted", "no row minted — SoT unchanged")

        # CQ5 Q1 — the urgent path's priority notification. Gated on `only`/
        # `priority_only` so the ordinary full-batch pass never gains this
        # side effect; see § The priority notification above. Placed LAST,
        # after the commit/push decision, so a notifier hiccup can never undo
        # or block the ticket's own state change. F4: under `only`, a minted
        # ticket without the label gets no notification and is reported
        # `only-not-priority` instead. F1: a raising notifier is caught,
        # reported `notify-failed`, and never changes the exit code.
        if only or priority_only:
            for v in minted:
                if priority_by_page.get(v.page_id, False):
                    try:
                        effects.notify_priority(
                            v.page_id, v.title, row_id_by_page[v.page_id]
                        )
                    except Exception as exc:  # noqa: BLE001 — F1: never re-raise
                        notify_failures.append((v.page_id, str(exc)))
                else:
                    only_not_priority.append(v.page_id)

    report = render_report(
        verdicts=verdicts,
        row_ids=row_ids,
        write=write,
        sot_path=sot_path,
        queue_letter=queue_letter,
        section=section,
        kickoff_argv=kickoff_argv,
        commit_action=commit_action,
        commit_reason=commit_reason,
        typeless=typeless,
        total_read=len(tickets),
        seat_attended_ids=seat_attended_ids,
        only=only,
        priority_only=priority_only,
        only_not_priority=only_not_priority,
        notify_failures=notify_failures,
        human_edit_skips=human_edit_skips,
        lane_refusals=lane_refusals,
        kept_refs=kept_refs,
    )
    report += f"\nledger: {os.environ.get('LEDGER_DB', '')} keys={len(ledger.keys)} ids={len(ledger.ids)}"
    for page, old_id in reused_sources:
        report += f"\nledger-source-reused {page} {old_id}"
    if plan is not None:
        report += f"\nFILE triage-wave-{plan.key}"
        for row in plan.rows:
            report += (f"\nFILE {row.item_id} ticket {row.source} queue {plan.key}"
                       f" target_repo {row.target_repo or '-'}")
    return RunResult(
        verdicts=verdicts,
        queue_letter=queue_letter,
        section=section,
        row_ids=row_ids,
        kickoff_argv=kickoff_argv,
        commit_action=commit_action,
        commit_reason=commit_reason,
        report=report,
        seat_attended_ids=seat_attended_ids,
        exit_code=6 if human_edit_skips or lane_refusals or kept_refs else 0,
    )


def _default_expiry(hours: int = 24) -> str:
    return (
        _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=hours)
    ).isoformat(timespec="seconds")


def default_commit_gate(
    *,
    sot_path: str,
    guard_path: Optional[str] = None,
    adr_path: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    headless_close=None,
    config: Optional[dict] = None,
) -> tuple[str, str]:
    """Seam S6 — the `--write` commit+push envelope, which is BX9's own.

    `headless_close.push_gate` is CALLED, not cloned: BX8/BX9/BX10 all key on
    one signal and one pair of bars, and a second implementation of "may this
    push?" is exactly the drift those rows exist to prevent. Everything here
    is plumbing — read the two sources, hand them to `push_gate`, return its
    action and reason. Unreadable sources become `None`, which `push_gate`
    already treats as fail-closed.

    F1 (fix-forward r2): `push_gate` grew a third, always-on bar — the push
    scope must cover the harness root's own `origin` remote — and this
    function used to call it without ever supplying that pair, so the bar
    could never clear for a live headless mint (`root_identities` defaults
    to `()`, which `push_gate` treats as "could not be resolved" and stops
    on, unconditionally). The fix: resolve the harness root the same way
    `resolve_sot_path` above does (`harness_root.resolve(config)`, the
    shape `resolve_sot_path` uses), then hand its `origin` identities to
    `headless_close.root_identities_for` — the SAME shared helper
    `headless_close.py`'s own `guard-pin`/`push-gate` CLI calls, so the pin
    is derived identically everywhere `push_gate` is reached. `pin_scope`
    comes from `env`'s
    `GIT_GUARD_ALLOW_PUSH_REPOS`, matching the CLI's own default. The loaded
    chart-wave settings must be passed as `config` so a configured root reaches
    both the identity check and the root-relative ADR read.
    """
    hc = headless_close or load_module(HEADLESS_CLOSE, "triage_wave_headless_close")
    env = dict(env if env is not None else os.environ)
    try:
        prefixes = hc.terminal_markers.effective_prefixes()
    except hc.terminal_markers.TerminalMarkersError as exc:
        return hc.PUSH_STOP_AND_REPORT, str(exc)
    guard = _read_text_or_none(guard_path or "~/.claude/hooks/git-guard.sh")
    harness_root = load_module(HARNESS_ROOT_LIB, "chart_wave_harness_root")
    default_adr_path = None
    root_absent_fix = None
    try:
        paths = harness_root.resolve(config if config is not None else {})
        root_identities = hc.root_identities_for(paths.root)
        default_adr_path = str(
            paths.decisions / "0020-session-autonomy-recalibration.md"
        )
    except LookupError as exc:
        # No configured root means there is no identity or policy source; the
        # refusal carries the resolver's one-line fix, never a guessed path.
        root_identities = ()
        root_absent_fix = str(exc)
    adr_source_path = adr_path or default_adr_path
    adr = _read_text_or_none(adr_source_path) if adr_source_path else None
    pin_scope = env.get(hc.BX10_EXCEPTION_TOKEN)
    verdict = hc.push_gate(
        context=hc.detect_context(env, prefixes).context,
        guard_source=guard,
        adr_source=adr,
        diff_path=sot_path,
        pin_scope=pin_scope,
        root_identities=root_identities,
    )
    if root_absent_fix:
        return verdict.action, f"{verdict.reason} {root_absent_fix}"
    return verdict.action, verdict.reason


def _read_text_or_none(path: str) -> Optional[str]:
    try:
        return Path(path).expanduser().read_text()
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Real-world effect adapters (only ever constructed by the CLI)
# ---------------------------------------------------------------------------


_NOTION_FAIL_LOG_LIMIT = 4000


def _format_notion_failure(
    subcommand: str,
    returncode: int,
    stderr: str | None,
    stdout: str | None = None,
) -> str:
    """One failure record for a notion_tasks.py child.

    Grammar (I2):
      `triage_wave: notion_tasks <subcommand> failed (exit <N>): <body>`
    `<subcommand>` is the first argv token after the script (no spaces).
    `<N>` is the integer exit status. `<body>` is the child's stderr
    stripped, or `(no stderr)` if empty. Further stderr lines (and any
    stdout) are kept, each prefixed with two spaces. If the record is
    longer than 4000 characters it is cut to 4000 and `[truncated]` is
    appended.
    """
    stripped = (stderr or "").strip()
    body = stripped if stripped else "(no stderr)"
    lines = body.splitlines()
    parts = [
        f"triage_wave: notion_tasks {subcommand} failed "
        f"(exit {returncode}): {lines[0]}"
    ]
    for line in lines[1:]:
        parts.append(f"  {line}")
    extra = (stdout or "").strip()
    if extra:
        for line in extra.splitlines():
            parts.append(f"  {line}")
    text = "\n".join(parts)
    if len(text) > _NOTION_FAIL_LOG_LIMIT:
        return text[:_NOTION_FAIL_LOG_LIMIT] + "[truncated]"
    return text


def _emit_notion_failure(
    subcommand: str, exc: subprocess.CalledProcessError
) -> None:
    print(
        _format_notion_failure(
            subcommand, exc.returncode, exc.stderr, exc.stdout
        ),
        file=sys.stderr,
    )


def _run_notion_checked(
    *args: str, log_failure: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run notion_tasks.py with stdout/stderr captured.

    Non-zero: emit one failure record on this process's stderr, then
    re-raise the same CalledProcessError. Success prints nothing.
    `_set_notion_lane` passes log_failure=False so a guard refusal can
    return `guard-refused:` without printing.
    """
    try:
        return subprocess.run(
            [sys.executable, str(NOTION_TASKS), *args],
            check=True,
            text=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        if log_failure:
            _emit_notion_failure(args[0] if args else "?", exc)
        raise


def _run_notion(*args: str) -> None:
    subprocess.run([sys.executable, str(NOTION_TASKS), *args], check=True, text=True)


def _set_notion_ref(page_id: str, ref: str) -> str | None:
    proc = _run_notion_checked("set-ref", page_id, "--ref", ref)
    result = json.loads(proc.stdout)
    if result.get("skipped") == "human-edit-since-last-write":
        return result["skipped"]
    if result.get("skipped") and result.get("sot_ref") != ref:
        return f"ref-kept:{result.get('sot_ref', '')}"
    return None


def _set_notion_lane(page_id: str, lane: str) -> str | None:
    try:
        proc = _run_notion_checked(
            "set-state", page_id, "--status", lane, log_failure=False
        )
    except subprocess.CalledProcessError as exc:
        message = (exc.stderr or "").strip()
        reason = message.removeprefix("notion_tasks: ")
        if reason.startswith(("refusing to set human-owned Lane ",
                              "refusing Ready move from ",
                              "refusing to move out of human-owned Lane ",
                              "refusing to claim ")):
            return f"guard-refused: {reason}"
        _emit_notion_failure("set-state", exc)
        raise
    result = json.loads(proc.stdout)
    if result.get("skipped") == "human-edit-since-last-write":
        return result["skipped"]
    return None


def _read_ready_tickets_from_notion(lane: str = READY_LANE) -> list[dict]:
    """D5 (PR #324): NO `--no-body` here, on purpose. The doneness probe
    (S9) scans `body` + `comments` for PR links; the Ready lane is few
    tickets at a time, so the extra body fetch is cheap, and dropping the
    flag is what lets a live `--write`/`--dry-run` run actually meet the
    row's own OUTCOME ("a Ready ticket whose body/comments link only MERGED
    PRs is refused at mint") instead of only the fixture-driven tests."""
    proc = _run_notion_checked(
        "list", "--lane", lane, "--include-attended"
    )
    return json.loads(proc.stdout)


def _run_gh(argv: Sequence[str]) -> str:
    """CP2's live `gh_runner`. Read-only (`gh pr view`); any failure —
    non-zero exit, `gh` missing, anything `subprocess` can raise — returns
    `""` rather than propagating, which is what makes a `gh` outage mint the
    ticket (`check_ticket_doneness`'s NOT-merged default) instead of taking
    down the whole run."""
    try:
        proc = subprocess.run(list(argv), check=True, text=True, capture_output=True)
    except (subprocess.CalledProcessError, OSError):
        return ""
    return proc.stdout


class SotPullError(TriageWaveError):
    """`triage_wave_sot_pull_failed` — the SoT checkout could not be brought
    up to date (dirty tree, diverged history, no upstream, git failure).
    Raised before anything is read, appended, committed or flipped."""


#: Bound on each git call of the pre-mint pull; a hung remote or a credential
#: prompt must refuse the mint, never stall an unattended run.
_SOT_GIT_TIMEOUT_S = 120


def _require_tracks_origin_main(path: str) -> None:
    """Refuse by name, before anything in the checkout changes, unless the
    checkout holding the SoT tracks `origin/main`. Run before the pre-mint
    pull so a checkout on another branch is never pulled and then refused."""
    repo_dir = str(Path(path).expanduser().resolve().parent)
    try:
        done = _mint_git(
            repo_dir, "rev-parse", "--abbrev-ref", "--symbolic-full-name",
            "@{upstream}")
    except MintWorktreeError as exc:
        raise SotPullError(f"triage_wave_sot_pull_failed: {exc}")
    tracked = done.stdout.strip() if done.returncode == 0 else None
    if tracked != "origin/main":
        raise SotPullError(
            f"triage_wave_sot_pull_failed: the checkout at {repo_dir} tracks "
            f"{tracked or 'no upstream'}, not origin/main; refusing to mint "
            f"(nothing written, nothing pulled)")


def _pull_sot_repo(path: str) -> None:
    """Fast-forward the checkout holding the SoT before a mint writes to it.

    The mint appends to the SoT and pushes; on a checkout that is behind
    its upstream that push is rejected after the append and the commit
    already happened. Pulling first (`--ff-only`, never a rebase or merge)
    means the append lands on the current main. A dirty write target or a
    diverged history is refused by name with nothing written. Dirty tracked
    files outside the mint's write set are left for `git pull --ff-only` to
    accept or reject based on whether the upstream update overlaps them.
    """
    repo_dir = str(Path(path).expanduser().resolve().parent)

    def _git(*args: str) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(["git", "-C", repo_dir, *args],
                                  text=True, capture_output=True,
                                  env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                                  timeout=_SOT_GIT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise SotPullError(
                f"triage_wave_sot_pull_failed: `git {args[0]}` timed out after "
                f"{_SOT_GIT_TIMEOUT_S}s in {repo_dir}; refusing to mint (nothing written)")
        except OSError as exc:
            raise SotPullError(f"triage_wave_sot_pull_failed: cannot run git in {repo_dir}: {exc}")

    write_targets = (str(Path(path).expanduser().resolve()),)
    status = _git(
        "status", "--porcelain", "--untracked-files=no", "--", *write_targets
    )
    if status.returncode != 0:
        raise SotPullError(
            f"triage_wave_sot_pull_failed: git status failed in {repo_dir}: "
            f"{status.stderr.strip()}")
    dirty_paths = [line[3:] for line in status.stdout.splitlines() if line.strip()]
    if dirty_paths:
        formatted_paths = ", ".join(dirty_paths)
        raise SotPullError(
            f"triage_wave_sot_pull_failed: the checkout at {repo_dir} has "
            f"dirty mint write target(s): {formatted_paths}; refusing to mint "
            f"(nothing written)")
    pull = _git("pull", "--ff-only")
    if pull.returncode != 0:
        raise SotPullError(
            f"triage_wave_sot_pull_failed: `git pull --ff-only` failed in "
            f"{repo_dir} (diverged or unreachable upstream); refusing to mint "
            f"(nothing written): {(pull.stderr or pull.stdout).strip()}")


def _append_sot(path: str, section: str) -> None:
    p = Path(path).expanduser()
    # Bytes, not read_text(): the shadow read decodes the raw bytes as UTF-8,
    # so the append must read and write exactly those bytes (no locale
    # encoding, no newline translation of an existing CRLF line).
    existing = p.read_bytes().decode("utf-8")
    sep = "" if existing.endswith("\n\n") else ("\n" if existing.endswith("\n") else "\n\n")
    # Last point before the write: once an authority.cutover receipt is
    # effective the event log is the authority and this Markdown must not be
    # appended to. With no receipt this returns and the write is unchanged.
    _sot_guard.refuse_if_cut_over(
        p, repo=_sot_guard.repo_for(p), caller="triage_wave")
    p.write_bytes((existing + sep + section).encode("utf-8"))


class MintWorktreeError(TriageWaveError):
    """`triage_wave_mint_worktree_failed` — the temporary worktree the mint
    writes in could not be cut, or a git step inside it failed."""


class MintPushError(MintWorktreeError):
    """`triage_wave_mint_push_failed` — the mint commit exists but the push
    to `origin/main` failed. The error names the worktree and the local
    branch that still hold the commit."""


def _mint_git(cwd, *args: str) -> subprocess.CompletedProcess:
    """One bounded, non-interactive git call; never raises on a non-zero
    exit, only on a timeout or a missing git."""
    try:
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            text=True, capture_output=True,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            timeout=_SOT_GIT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise MintWorktreeError(
            f"triage_wave_mint_worktree_failed: `git {args[0]}` timed out "
            f"after {_SOT_GIT_TIMEOUT_S}s in {cwd}")
    except OSError as exc:
        raise MintWorktreeError(
            f"triage_wave_mint_worktree_failed: cannot run git in {cwd}: {exc}")


def _mint_git_ok(cwd, *args: str) -> str:
    done = _mint_git(cwd, *args)
    if done.returncode != 0:
        raise MintWorktreeError(
            f"triage_wave_mint_worktree_failed: `git {' '.join(args)}` failed "
            f"in {cwd}: {(done.stderr or done.stdout).strip()}")
    return done.stdout


class MintWorktree:
    """Lands the mint the way every other SoT write lands: in a temporary git
    worktree cut from `origin/main`, committed there and pushed from there.
    The checkout holding `sot_path` is never written to, so a mint can no
    longer leave an uncommitted edit behind for the next reader of that
    checkout.

    Lifecycle, driven by `live_effects`: `prepare()` (fetch, cut the
    worktree, check it holds the same SoT bytes the run numbered its Queue
    letter from), `append()`, then `commit_and_push()` only when
    `default_commit_gate` said push, then `finish()`.

    `finish()` removes the worktree with a plain `git worktree remove`; it
    never forces. A worktree that cannot be removed, or whose mint cannot be
    committed, is reported by path and left in place. A mint the gate held
    back is committed to a local `triage-mint-<timestamp>` branch (not
    pushed) before the worktree is removed, so it is never lost and never
    sits in the primary checkout. A failed push keeps the worktree and the
    branch and raises `MintPushError` naming both.

    **The push gate** — see the module docstring's numbered note:
    `default_commit_gate`'s verdict decides whether `commit_and_push` makes a
    real push.
    """

    def __init__(self, sot_path: str) -> None:
        # Resolution only; nothing touches git or the disk until prepare().
        self._sot = Path(sot_path).expanduser().resolve()
        self._top: Optional[Path] = None
        self._rel: Optional[Path] = None
        self.path: Optional[Path] = None
        self._written = False
        self._pushed = False
        self._push_failed = False
        self._branch: Optional[str] = None

    def prepare(self) -> None:
        if self.path is not None:
            return
        top = Path(_mint_git_ok(
            self._sot.parent, "rev-parse", "--show-toplevel").strip()).resolve()
        rel = self._sot.relative_to(top)
        upstream = _mint_git(
            top, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
        tracked = upstream.stdout.strip() if upstream.returncode == 0 else None
        if tracked != "origin/main":
            raise MintWorktreeError(
                f"triage_wave_mint_worktree_failed: the checkout at {top} tracks "
                f"{tracked or 'no upstream'}, not origin/main; refusing to mint "
                f"(nothing written)")
        _mint_git_ok(top, "fetch", "origin")
        tmp = Path(tempfile.mkdtemp(prefix="triage-mint-")).resolve()
        try:
            _mint_git_ok(top, "worktree", "add", "--detach", str(tmp), "origin/main")
        except MintWorktreeError:
            try:
                tmp.rmdir()
            except OSError:
                pass
            raise
        self._top, self._rel, self.path = top, rel, tmp
        try:
            same = (tmp / rel).read_bytes() == self._sot.read_bytes()
        except OSError as exc:
            self._remove()
            raise MintWorktreeError(
                f"triage_wave_mint_worktree_failed: origin/main has no readable "
                f"{rel} ({exc}); nothing written")
        if not same:
            self._remove()
            raise MintWorktreeError(
                f"triage_wave_mint_worktree_failed: {rel} on origin/main differs "
                f"from the checkout at {top}, which the Queue letter was numbered "
                f"from; refusing to mint (nothing written)")

    def append(self, section: str) -> None:
        self.prepare()
        _append_sot(str(self.path / self._rel), section)
        self._written = True

    def commit_and_push(self, message: str) -> None:
        self.prepare()
        rel = str(self._rel)
        _mint_git_ok(self.path, "add", "--", rel)
        _mint_git_ok(self.path, "commit", "-m", message, "--", rel)
        try:
            done = _mint_git(self.path, "push", "origin", "HEAD:refs/heads/main")
            failure = (None if done.returncode == 0
                       else (done.stderr or done.stdout).strip())
        except MintWorktreeError as exc:
            failure = str(exc)
        if failure is not None:
            self._push_failed = True
            try:
                self._branch = self._park()
            except MintWorktreeError:
                self._branch = None
            where = f" on local branch {self._branch}" if self._branch else ""
            raise MintPushError(
                f"triage_wave_mint_push_failed: the mint is committed in the "
                f"worktree {self.path}{where} but `git push origin "
                f"HEAD:refs/heads/main` failed: "
                f"{failure}. The checkout at "
                f"{self._top} was not modified.")
        self._pushed = True

    def _park(self) -> str:
        """Move the worktree's work onto a named local branch, committing
        anything still uncommitted, and return the branch name."""
        branch = "triage-mint-" + _dt.datetime.now(_dt.timezone.utc).strftime(
            "%Y%m%dT%H%M%SZ")
        _mint_git_ok(self.path, "switch", "-c", branch)
        rel = str(self._rel)
        if _mint_git_ok(self.path, "status", "--porcelain", "--", rel).strip():
            _mint_git_ok(self.path, "add", "--", rel)
            _mint_git_ok(
                self.path, "commit", "-m",
                "docs(wave): triage-wave mint held back, not pushed", "--", rel)
        return branch

    def _remove(self) -> Optional[str]:
        """Plain `git worktree remove`; returns a note naming the worktree
        when it could not be removed."""
        if self.path is None:
            return None
        try:
            _mint_git_ok(self._top, "worktree", "remove", str(self.path))
        except MintWorktreeError as exc:
            return f"worktree {self.path} was not removed: {exc}"
        self.path = None
        return None

    def finish(self) -> Optional[str]:
        if self.path is None:
            return None
        if self._push_failed:
            return (f"push failed; the mint is kept in worktree {self.path}"
                    + (f" on local branch {self._branch}" if self._branch else ""))
        notes: list[str] = []
        if self._pushed:
            try:
                pulled = _mint_git(self._top, "pull", "--ff-only", "origin", "main")
                pull_failure = (None if pulled.returncode == 0
                                else (pulled.stderr or pulled.stdout).strip())
            except MintWorktreeError as exc:
                pull_failure = str(exc)
            if pull_failure is not None:
                notes.append(
                    f"mint pushed to origin/main, but the checkout at {self._top} "
                    f"could not be fast-forwarded: {pull_failure}")
            else:
                notes.append("mint pushed to origin/main")
        elif self._written:
            try:
                branch = self._park()
            except MintWorktreeError as exc:
                return (f"mint not pushed and could not be committed; it is "
                        f"left in worktree {self.path}: {exc}")
            notes.append(
                f"mint not pushed; committed to local branch {branch}")
        removal = self._remove()
        if removal:
            notes.append(removal)
        return "; ".join(notes) or None


#: The priority post's orange color, decimal; cosmetic, never routing.
_URGENT_COLOR = "15105570"

#: Bound the caller-overridable notifier's direct child call.
_PRIORITY_NOTIFY_TIMEOUT_S = 300


def make_priority_notifier(
    script: Optional[str],
    *,
    log: Callable[[str], None] = lambda message: print(message, file=sys.stderr),
) -> Callable[[str, str, str], None]:
    """Bind the priority post to one declared script, with no fallback.

    None, empty and whitespace-only values deliver nothing and log exactly
    `notify-skipped: <page_id> notifier-unset`. Otherwise the path is used
    verbatim as bash's script operand after `--`; title and color are fixed,
    and ticket id/title/row id travel only on stdin, never argv or logs.
    No ticket description, body or comments enter this adapter.

    Validate the readable regular file at delivery time. The direct child call
    has a fixed 300-second timeout; process creation latency and descendants
    are not bounded here. Missing, failed or timed-out scripts raise to `run()`,
    which reports `notify-failed` without undoing the already-completed mint
    or changing its exit code. A timeout does not prove the post was not sent.
    No rollback or retry here; reruns retain the mint's existing eligibility
    checks. No notifier configuration or delivery record is written.
    """
    configured = script is not None and bool(script.strip())

    def notify(page_id: str, title: str, row_id: str) -> None:
        if not configured:
            log(f"notify-skipped: {page_id} notifier-unset")
            return
        if not Path(script).is_file() or not os.access(script, os.R_OK):
            raise OSError(f"notifier script is not a readable regular file: {script}")
        body = (
            f"Priority ticket minted as urgent-ready row {row_id}: {title} "
            f"(ticket: {page_id}). The serialized runner (TK-6) does not exist "
            f"yet, so this kickoff waits in launchd-kit's ready/ queue rather "
            f"than auto-running."
        )
        subprocess.run(
            ["bash", "--", script, "Triage wave: urgent-ready", _URGENT_COLOR],
            input=body, check=True, text=True,
            timeout=_PRIORITY_NOTIFY_TIMEOUT_S,
        )

    return notify


def live_effects(*, sot_path: str) -> Effects:
    """The adapters a real `--write` run uses. Construction only binds
    callables and resolves the SoT path; mutations happen when called.
    The priority notifier captures `NOTIFY_SCRIPT` once at construction.

    There is deliberately no `tickets_path` parameter (D23): a live-mutating
    adapter set never reads its tickets from a file. `--tickets-json` is
    refused alongside `--write` at the CLI, and this signature is what makes
    that refusal structural rather than a check someone can forget.

    The SoT write goes through one `MintWorktree`: the checkout holding
    `sot_path` is only read.
    """
    mint = MintWorktree(sot_path)
    return Effects(
        read_ready_tickets=_read_ready_tickets_from_notion,
        read_ledger=read_ledger,
        file_wave=file_wave,
        set_lane=_set_notion_lane,
        set_ref=_set_notion_ref,
        post_comment=lambda page_id, text: _run_notion("comment", page_id, text),
        append_sot=mint.append,
        register_kickoff=lambda argv: subprocess.run(argv, check=True, text=True),
        commit_sot=mint.commit_and_push,
        notify_priority=make_priority_notifier(os.environ.get("NOTIFY_SCRIPT")),
        prepare_sot=mint.prepare,
        finish_sot=mint.finish,
    )


def null_effects(reader: Callable[[], list[dict]]) -> Effects:
    """A dry run's adapters: read, then refuse to do anything else. Each
    mutation raises rather than no-ops — a dry run must never REACH one, and
    a silent no-op would hide the day it does."""

    def _forbidden(*_args, **_kwargs):
        raise TriageWaveError("a dry run performed no mutation — this is a bug")

    return Effects(
        read_ready_tickets=reader,
        read_ledger=read_ledger,
        file_wave=_forbidden,
        set_lane=_forbidden,
        set_ref=_forbidden,
        post_comment=_forbidden,
        append_sot=_forbidden,
        register_kickoff=_forbidden,
        commit_sot=_forbidden,
        notify_priority=_forbidden,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def resolve_model(cli_model: Optional[str], config: Mapping[str, Any]) -> tuple[Optional[str], str]:
    """`(model, note)`. Order: `--model`, then `triage_wave.kickoff_model` in
    `chart-wave/config.json`, then NOTHING.

    There is deliberately no built-in default. Model ids come from
    `standards/model-routing.md`, read live — `config.json`'s own `_notes`
    says so ("never hardcode model names; read the standard live"), and a
    plausible-looking id frozen into this file is exactly how a pin goes
    stale silently.
    """
    if cli_model:
        return cli_model, "model from --model"
    cfg = (config.get("triage_wave") or {}).get("kickoff_model")
    if cfg:
        return cfg, "model from config triage_wave.kickoff_model"
    return None, (
        "no model pinned: pass --model <id> or set triage_wave.kickoff_model "
        "in skills/chart-wave/config.json (ids come from "
        "standards/model-routing.md — never hardcoded here)"
    )


EXIT_SOT_PULL_FAILED = 4
EXIT_MINT_WORKTREE_FAILED = 5

#: EXIT CODES (CQ5 fix-forward, F3) — `_main` forwards run()'s held-mint
#: outcome and decides the CLI-only failures below:
#:   0  success — includes an ordinary (unscoped) run that minted zero rows;
#:      that case was never loud and this row does not change it.
#:   2  usage error (bad flag combination, unreadable SoT, no model pin) —
#:      refused before any read.
#:   3  a `--only` or `--priority-only` run minted NOTHING — the urgent
#:      path's own zero-mint case, which must be loud rather than a quiet
#:      success. The report carries the matching `only-no-match` /
#:      `priority-no-match` line; CQ4's wrapper alerts on this code.
#:   4  `--write` refused before any read or mutation because the SoT
#:      checkout was dirty or could not be fast-forwarded
#:      (`triage_wave_sot_pull_failed`); the wrapper surfaces it as its
#:      step-3 failure.
#:   5  `--write` could not cut its temporary worktree from `origin/main`
#:      (`triage_wave_mint_worktree_failed`, refused before anything was
#:      registered or flipped), or the mint was committed but could not be
#:      pushed (`triage_wave_mint_push_failed`; the error names the worktree
#:      and local branch that hold it).
#:   6  ledger planning/filing refused or failed; no subsequent SoT append
#:      or Notion call. Phase-2 failures leave phase-1 items for repair.
#:      Also a held mint after a live SoT ref was kept: the ledger is filed,
#:      the SoT branch is parked, and the kickoff must stay ARMED for repair.
def _finish_mint(effects) -> None:
    """Run the effects' worktree cleanup and print its note, if any."""
    finish = getattr(effects, "finish_sot", None)
    note = finish() if finish else None
    if note:
        sys.stderr.write(f"triage_wave: {note}\n")


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="triage_wave.py",
        description=(
            "Mint Queue rows from the Notion Ready lane by transcription. No "
            "model reads a ticket here (sharpen-bridge-and-omp-seats-"
            "2026-09-04.md must-do 1). --dry-run is the default."
        ),
    )
    parser.add_argument("--write", action="store_true",
                        help="apply the mint: append the SoT, flip lanes, comment, register.")
    parser.add_argument("--dry-run", action="store_true",
                        help="the default; print what would be minted and touch nothing.")
    parser.add_argument("--sot", default=None,
                        help="wave-SoT path (default: config.json's sot_path).")
    parser.add_argument("--model", default=None,
                        help="model id the registered ROLL kickoff pins.")
    parser.add_argument("--harness", choices=HARNESSES, default=None,
                        help="harness the kickoff names (default: claude).")
    parser.add_argument("--attended", action="append", default=[], metavar="PAGE_ID",
                        help="repeatable; a ticket on this list is never minted.")
    parser.add_argument("--only", action="append", default=[], metavar="PAGE_ID",
                        help=("repeatable; scope this run to ONLY these Ready ticket "
                              "id(s) — the OPERATOR's own id-scope tool (CQ5). Default: "
                              "empty — every eligible Ready ticket is considered, "
                              "unchanged. A minted id that carries AI Label Priority "
                              "also calls the urgent-ready notifier; one "
                              "that does not is still minted but reported "
                              "only-not-priority instead. Mutually exclusive with "
                              "--priority-only."))
    parser.add_argument("--priority-only", action="store_true",
                        help=("select every currently-Ready ticket carrying AI Label "
                              "Priority YOURSELF — no ids from the caller — mint each "
                              "as its own one-row Queue, and call the urgent-ready "
                              "notifier per minted ticket (CQ5 F2, the "
                              "self-selecting urgent path CQ4's triage-wave-run.sh "
                              "dispatches to on a FIRE(priority) verdict). Mutually "
                              "exclusive with --only. A run that finds zero such "
                              "tickets reports priority-no-match and exits 3 — see "
                              "the EXIT CODES note above _main's own definition."))
    parser.add_argument("--tickets-json", default=None,
                        help=("read the Ready lane from this JSON file instead of Notion. "
                              "FIXTURE/DRY-RUN ONLY — refused with --write."))
    parser.add_argument("--ask-id", default=None, help="continuation ask id (default: a fresh uuid4).")
    parser.add_argument("--repo", default=None, help="continuation repo field.")
    parser.add_argument("--cwd", default=None, help="continuation cwd field.")
    args = parser.parse_args(argv)

    if args.write and args.dry_run:
        sys.stderr.write("triage_wave: --write and --dry-run are mutually exclusive\n")
        return 2

    # F2 (review) — `--only` (the operator's id list) and `--priority-only`
    # (this module selecting every Priority-labeled Ready ticket itself)
    # answer the same question two different ways; a caller passing both
    # is a usage error, refused before any read.
    if args.only and args.priority_only:
        sys.stderr.write(
            "triage_wave: --only and --priority-only are mutually exclusive "
            "— --only names the ticket id(s) yourself, --priority-only "
            "selects every Priority-labeled Ready ticket for you\n"
        )
        return 2

    # D23 (PR #267, codex second-review round). `--tickets-json` is a FIXTURE
    # input: arbitrary, hand-written or stale JSON. Combined with `--write` it
    # would drive REAL Notion mutations — a lane flip and a comment on a live
    # page — from ticket data nothing verified, including a page that left the
    # Ready lane hours ago or was never in it. The combination is refused
    # outright rather than patched with a re-fetch, because a re-fetch would
    # make `--tickets-json` a live input in every respect but its name, and a
    # fixture flag that can mutate production is a trap however careful the
    # check. BZ16's wrapper invokes `--write` with no other argv, so nothing
    # real loses a capability. The per-ticket lane assertion in
    # `evaluate_ticket` (refuse anything whose own `status` is not `Ready`) is
    # the second, source-independent half of this.
    if args.write and args.tickets_json:
        sys.stderr.write(
            "triage_wave: --tickets-json is fixture/dry-run only and may not "
            "be combined with --write — a real --write reads the Ready lane "
            "from Notion itself, so the tickets it mutates are the tickets it "
            "actually read\n"
        )
        return 2

    config = load_config()
    tw = config.get("triage_wave") or {}
    # CS2 fix-forward (F1/S8): resolved through skills/_lib/harness_root.py,
    # not read raw — see resolve_sot_path's own docstring.
    try:
        sot_path = args.sot or resolve_sot_path(config)
    except LookupError as exc:
        sys.stderr.write(f"triage_wave: {exc}\n")
        return 2
    harness = args.harness or tw.get("kickoff_harness") or HARNESS_CLAUDE
    attended = list(tw.get("attended_page_ids") or []) + list(args.attended)

    model, note = resolve_model(args.model, config)
    if model is None:
        # Resolved BEFORE any mutation on purpose: a write that discovers its
        # missing pin after appending the SoT would leave a minted wave with
        # no registered kickoff.
        sys.stderr.write(f"triage_wave: {note}\n")
        return 2
    try:
        ledger_view = read_ledger()
    except LedgerConfigurationError as exc:
        sys.stderr.write(f"triage_wave: {exc}\n")
        return 2

    if args.write:
        # Before the SoT is read: the section is numbered from this text, and
        # nothing may be registered, appended or flipped on a stale checkout.
        try:
            _require_tracks_origin_main(sot_path)
            _pull_sot_repo(sot_path)
        except SotPullError as exc:
            sys.stderr.write(f"triage_wave: {exc}\n")
            return EXIT_SOT_PULL_FAILED

    try:
        sot_text = _sot_guard.read_sot_markdown(
            Path(sot_path).expanduser()).decode("utf-8")
    except FileNotFoundError:
        # No headings is no key floor (including a first dry-run mint).
        sot_text = ""
    except (OSError, UnicodeError) as exc:
        sys.stderr.write(f"triage_wave: cannot read the SoT at {sot_path}: {exc}\n")
        return 2
    except _sot_guard.ShadowParityError as exc:
        sys.stderr.write(
            f"triage_wave: the SoT at {sot_path} does not match its event "
            f"import ({exc}); nothing written\n")
        return 2

    if args.write:
        # Before anything is registered: a cut-over SoT must not leave a
        # registered kickoff behind a refused append.
        # Residual window: a receipt published AFTER this check but before the
        # append is still refused at the append, but run() registers the
        # kickoff first, so that one kickoff stays registered with no row
        # appended. This matches the known window on the sibling writers.
        try:
            _sot_guard.refuse_if_cut_over(
                Path(sot_path).expanduser(),
                repo=_sot_guard.repo_for(Path(sot_path).expanduser()),
                caller="triage_wave")
        except _sot_guard.SotWriteRefused as exc:
            sys.stderr.write(f"triage_wave: {exc}\n")
            return 2

    if args.write:
        effects = live_effects(sot_path=sot_path)
    elif args.tickets_json:
        effects = null_effects(
            lambda: json.loads(Path(args.tickets_json).expanduser().read_text())
        )
    else:
        effects = null_effects(_read_ready_tickets_from_notion)
    effects = replace(effects, read_ledger=lambda: ledger_view)

    try:
        result = run(
            effects=effects,
            sot_text=sot_text,
            sot_path=sot_path,
            model=model,
            write=args.write,
            attended=attended,
            only=args.only,
            priority_only=args.priority_only,
            harness=harness,
            ask_id=args.ask_id,
            repo=args.repo or tw.get("kickoff_repo") or "foundry",
            cwd=args.cwd or tw.get("kickoff_cwd"),
            gh_runner=_run_gh,
            config=config,
        )
    except LedgerFileError as exc:
        sys.stderr.write(f"triage_wave: {exc}\n")
        _finish_mint(effects)
        return 6
    except _sot_guard.SotWriteRefused as exc:
        sys.stderr.write(f"triage_wave: {exc}\n")
        _finish_mint(effects)
        return 2
    except MintWorktreeError as exc:
        sys.stderr.write(f"triage_wave: {exc}\n")
        _finish_mint(effects)
        return EXIT_MINT_WORKTREE_FAILED
    except BaseException:
        _finish_mint(effects)
        raise
    _finish_mint(effects)
    print(result.report)
    # F3 (review, loud-failure amendment to D6) — see the EXIT CODES note
    # above this function's own definition: a scoped (--only or
    # --priority-only) run that minted nothing is reported LOUDLY, exit 3,
    # so an operator/wrapper can alert on it. An ordinary unscoped run
    # minting zero rows is unaffected — that was never loud and still
    # isn't.
    if (args.only or args.priority_only) and not result.minted:
        return 3
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(_main())
