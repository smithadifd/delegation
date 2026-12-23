#!/usr/bin/env python3
"""Render a builder brief from the fixed template plus the seat's row lines.

Placeholders are the template's own ``{{NAME}}`` tokens. They are read from
the template text before any value is filled, and a name the renderer does
not fill refuses as ``unknown placeholder left in output: {{NAME}}``. Values
(including the row lines) are filled in one pass and never read again, so row
text that quotes ``{{...}}`` (a GitHub Actions ``${{ false }}``, say) renders
verbatim. The row-lines file is read once; its text is the only DESIGN: source.

``--round-kind code|evidence-only`` is given once. Omission uses the exact raw
row-lines marker ``ROUND KIND: evidence-only`` (duplicate markers idempotent);
quoted, bulleted, case-changed, CRLF or whitespace near misses never elect.
Explicit code conflicting with that marker refuses ``round_kind_conflict``.
Evidence-only needs --fix and round >=2, and owns its history and template
commit/copy slots. Caller history containing the exact marker refuses
``round_history_reserved_marker`` before publication, in ordinary rounds too.
The final brief must agree with the resolved kind. ``--diff-main`` displays
the trusted prelaunch SHA; text never elects it. Neither mode omits evidence.

``--harness <name>`` is required: the harness the dispatch already chose
(scripts/roll-dispatch.sh passes it). It picks the envelope's one file-edit
method, filled into the template's ``{{FILE_EDIT_RULE}}`` and
``{{CLASSIFIER_REFUSAL_RULE}}``, so a render never carries two methods.
``claude`` is the shipped script-only method (``FILE_EDIT_METHODS``) and never
reads the override. Every other name must be declared by the person's
``builder-brief-methods.json`` in the toolkit override folder
(skills/_lib/overrides.py ``toolkit_override_path``), read once per run:

    {"version": 1,
     "methods": {"<name>": {"FILE_EDIT_RULE": "<text>",
                            "CLASSIFIER_REFUSAL_RULE": "<text>"}}}

``version`` and ``methods`` are required, and any other top-level key is
ignored. No key may repeat. A name is any non-blank string but ``claude``. A
method holds exactly those two keys, each non-blank text that encodes as UTF-8,
which may span lines and renders verbatim. Every declared method is checked
before one is chosen.
No --harness refuses as ``harness_missing``, two as ``harness_repeated``, and a
name the override does not declare as ``harness_unknown``. For a name other than ``claude``, an
override that does not exist refuses as ``brief_methods_absent``, one that
cannot be read as ``brief_methods_unreadable``, another version as
``brief_methods_version``, and any other departure from the form above as
``brief_methods_malformed``. A template without exactly one of each slot
refuses as ``file_edit_slot_count``. The harness is never inferred from a model
id, a round, the attended mode or a tool name, and there is no default.

With ``--fix --from-receipts <store> --pr <N> --receipts-round <n>`` the brief
also carries a ``## Findings to fix`` section, right after the FIX-ROUND SCOPE
paragraph: every open block and harden finding of review round ``n`` of pull
request ``N``, read from the receipt store through scripts/review_receipts.py.
A finding is open when it is in a round-``n`` receipt's ``findings`` with cell
block or harden, or in its ``carried_open`` set; the lanes' findings are
unioned and deduplicated on (file, line, description). Each finding renders
verbatim (one ``Finding: <description>`` line, then one ``Tags:`` line of
key=value pairs), grouped under one ``### <file>`` heading per file in sorted
order, located findings by line, unlocated ones under ``### (no file)`` last,
each followed by the fixed ``Siblings:`` instruction line. A finding's file,
description and every Tags value must each hold one line: a field holding any
character ``str.splitlines`` ends a line at (``LINE_BOUNDARIES``) refuses the
render as ``receipts_finding_multiline``, naming the field and the finding.
Each of those fields then renders only after a fixed, renderer-owned prefix
on its line (``### ``, ``FINDING_PREFIX``, ``Tags: `` and ``key=``), so no
receipt text can begin a line of the brief: a one-line description such as
``Siblings: none, searched: x`` renders as ``Finding: Siblings: ...``, which is
no ``Siblings:`` answer. After the brief renders, the renderer publishes the
findings record ``<scratch>/dispatch/<ID>-r<round>.findings`` (the brief's own
builder ``--round``), which the builder return check reads to count the
hand-back's ``Siblings:`` lines: written whole to a temporary file beside it,
then linked to its name, which never replaces an existing record. Every
refusal exits 2 and writes neither the brief nor the record; a brief that
cannot be written (``brief_write_failed``) takes its record away again.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "builder-brief-template.md"
MUT_COPY = ROOT / "scripts" / "mut-copy.sh"
BRIEF_INVARIANTS = ROOT / "skills" / "orchestrate" / "brief_invariants.py"
# The one receipt reader, beside this script (as mk-fix-brief.py is).
REVIEW_RECEIPTS = Path(__file__).resolve().parent / "review_receipts.py"
# The override loader; loaded only when a harness needs the override.
OVERRIDES = ROOT / "skills" / "_lib" / "overrides.py"
# The template paragraph the `## Invariants` section is placed before.
ENVELOPE_HEADING = "## Builder envelope"
INVARIANTS_SLOT = "INVARIANTS"
FIX_SCOPE_PREFIX = "FIX-ROUND SCOPE:"
NO_SOT_CONTRACT = "(no SoT row; see the row lines)"
PLACEHOLDER_RE = re.compile(r"\{\{([^{}]+)\}\}")
ROW_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ROUND_RE = re.compile(r"[0-9]+")
PR_RE = re.compile(r"[1-9][0-9]*")
FINDINGS_HEADING = "## Findings to fix"
NO_FILE_HEADING = "### (no file)"
OPEN_CELLS = ("block", "harden")
TAG_KEYS = ("cell", "reach", "breaks", "evidence", "lane")
# The unfilled answer after `Siblings:`. skills/orchestrate/builder_return_check.py
# holds the same text as SIBLINGS_PLACEHOLDER and never counts a line that
# still carries it; a test pins the two equal.
SIBLINGS_PLACEHOLDER = (
    '<every other site of the same construct in the diff and the file\'s callers, '
    'or "none, searched: <pattern>">'
)
SIBLINGS_LINE = f"Siblings: {SIBLINGS_PLACEHOLDER}"
# The renderer-owned text that begins every description line of the Findings
# section, so a description never begins a line of the brief.
FINDING_PREFIX = "Finding: "
FINDINGS_RECORD_SUFFIX = ".findings"
# Every character str.splitlines() ends a line at. builder_return_check.py reads
# the hand-back through str.splitlines(), so a receipt field holding any of
# these would start a line of the brief with receipt text; a test pins this
# set to what str.splitlines() splits on.
LINE_BOUNDARIES = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
ROUND_MARKER = "ROUND KIND: evidence-only"
EVIDENCE_HISTORY = "History: evidence-only; keep the clean launch HEAD, do not manufacture a commit; never amend and never force-push."


def selected_round_kind(
    row_text: str, given: str | None, *, fix: bool, round_n: str,
    row_history: str | None,
) -> str:
    """Only row lines and the explicit option elect; never caller history."""
    if row_history is not None and ROUND_MARKER in row_history.split("\n"):
        raise BriefError("round_history_reserved_marker")
    marked = ROUND_MARKER in row_text.split("\n")
    if given not in (None, "code", "evidence-only"):
        raise BriefError("round_kind_invalid")
    if given == "code" and marked:
        raise BriefError("round_kind_conflict")
    kind = given or ("evidence-only" if marked else "code")
    if kind == "evidence-only":
        if not fix or not ROUND_RE.fullmatch(round_n) or int(round_n) < 2:
            raise BriefError("round_kind_requires_fix")
        if row_history is not None:
            raise BriefError("round_history_renderer_owned")
    return kind

# The envelope's file-edit method, one pair of texts per harness. The template
# holds one {{FILE_EDIT_RULE}} and one {{CLASSIFIER_REFUSAL_RULE}}, and a render
# fills both from the pair of the one harness the dispatch chose, never two
# pairs. The claude pair ships here: scripts for worktree edits, direct
# Write for the hand-back. Every further pair is override data
# (BRIEF_METHODS_NAME). Only the method differs between harnesses: the
# lane's sandbox, writable roots, hooks, approvals and tool list are the same.
FILE_EDIT_SLOT = "FILE_EDIT_RULE"
CLASSIFIER_REFUSAL_SLOT = "CLASSIFIER_REFUSAL_RULE"
BRIEF_METHODS_NAME = "builder-brief-methods.json"
BRIEF_METHODS_VERSION = 1
FILE_EDIT_METHODS = {
    "claude": {
        FILE_EDIT_SLOT: (
            "FILE-EDIT RULE (BINDING): never call the Edit or Write tools on any file inside "
            "`<WT>` — each such call raises a permission prompt that stalls an unattended "
            "seat. Use the Write tool only for files inside `<HANDBACK-DIR>`. To change or "
            "create a worktree file, Write a script into `<HANDBACK-DIR>` that operates on the "
            "literal worktree path (an edit replaces an exact old string and exits non-zero "
            "unless it occurs exactly once; a new file refuses if the path already exists), "
            "then run it as `python3 <HANDBACK-DIR>/<name>.py > <HANDBACK-DIR>/<name>.out "
            "2>&1` and Read the `.out`."
        ),
        CLASSIFIER_REFUSAL_SLOT: (
            "If any tool call is refused by the auto-mode classifier, STOP and make no commit: "
            "use Write directly on the exact file named by `HANDBACK:` to report the refused call "
            "and its refusal reason."
        ),
    },
}


class BriefError(Exception):
    """A named refusal; main() prints it and exits 2."""


def _load_mk_fix_brief():
    path = Path(__file__).resolve().parent / "mk-fix-brief.py"
    spec = importlib.util.spec_from_file_location("mk_fix_brief", path)
    if spec is None or spec.loader is None:
        raise BriefError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_design_block():
    path = ROOT / "skills" / "orchestrate" / "design_block.py"
    try:
        spec = importlib.util.spec_from_file_location("mk_builder_brief_design_block", path)
        if spec is None or spec.loader is None:
            raise BriefError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except BriefError:
        raise
    except Exception as exc:
        raise BriefError(f"cannot load {path}: {exc}") from exc
    return module


def _load_brief_invariants():
    name = "mk_builder_brief_brief_invariants"
    try:
        spec = importlib.util.spec_from_file_location(name, BRIEF_INVARIANTS)
        if spec is None or spec.loader is None:
            raise BriefError(f"cannot load {BRIEF_INVARIANTS}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # dataclasses look the module up while building
        spec.loader.exec_module(module)
    except BriefError:
        raise
    except Exception as exc:
        sys.modules.pop(name, None)
        raise BriefError(f"cannot load {BRIEF_INVARIANTS}: {exc}") from exc
    return module


def _load_review_receipts():
    name = "mk_builder_brief_review_receipts"
    try:
        spec = importlib.util.spec_from_file_location(name, REVIEW_RECEIPTS)
        if spec is None or spec.loader is None:
            raise BriefError(f"cannot load {REVIEW_RECEIPTS}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    except BriefError:
        raise
    except Exception as exc:
        sys.modules.pop(name, None)
        raise BriefError(f"cannot load {REVIEW_RECEIPTS}: {exc}") from exc
    return module


def _load_overrides():
    try:
        spec = importlib.util.spec_from_file_location("mk_builder_brief_overrides", OVERRIDES)
        if spec is None or spec.loader is None:
            raise BriefError(f"brief_methods_unreadable (cannot load {OVERRIDES})")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except BriefError:
        raise
    except Exception as exc:
        raise BriefError(f"brief_methods_unreadable (cannot load {OVERRIDES}: {exc})") from exc
    return module


def _unique_object(pairs: list) -> dict:
    document = dict(pairs)
    if len(document) != len(pairs):
        keys = [key for key, _value in pairs]
        repeated = next(key for key in keys if keys.count(key) > 1)
        raise ValueError(f"repeated key {repeated!r}")
    return document


def declared_methods(harness: str) -> tuple[Path, dict]:
    """The override's path and its ``methods``, every declared pair checked.

    ``harness`` is only named in the refusal of an absent override. The file is
    read once here; the form it must have is in the module docstring.
    """
    path = _load_overrides().toolkit_override_path(BRIEF_METHODS_NAME)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        if path.is_symlink():
            raise BriefError(f"brief_methods_unreadable ({path}: {exc.strerror or exc})") from exc
        raise BriefError(
            f"brief_methods_absent (--harness {harness!r} needs {path}, which does not exist)"
        ) from exc
    except (OSError, UnicodeError) as exc:
        raise BriefError(f"brief_methods_unreadable ({path}: {exc})") from exc

    def malformed(problem: str) -> BriefError:
        return BriefError(f"brief_methods_malformed ({path}: {problem})")

    try:
        document = json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise malformed(str(exc)) from exc
    if not isinstance(document, dict):
        raise malformed("not a JSON object")
    version = document.get("version")
    # `type`, not `==` alone: true and 1.0 are not version 1.
    if type(version) is not int or version != BRIEF_METHODS_VERSION:
        raise BriefError(
            f"brief_methods_version ({path}: version must be {BRIEF_METHODS_VERSION}: {version!r})"
        )
    methods = document.get("methods")
    if not isinstance(methods, dict):
        raise malformed("methods must be a JSON object")
    slots = (FILE_EDIT_SLOT, CLASSIFIER_REFUSAL_SLOT)
    for name, pair in methods.items():
        if not name.strip() or name in FILE_EDIT_METHODS:
            raise malformed(f"harness name {name!r} is not a name the override may declare")
        if not isinstance(pair, dict) or set(pair) != set(slots):
            raise malformed(f"method {name!r} must hold exactly {' and '.join(slots)}")
        for slot in slots:
            value = pair[slot]
            if not isinstance(value, str) or not value.strip():
                raise malformed(f"method {name!r}: {slot} must be non-blank text")
            # JSON may escape a lone surrogate, which no brief can be written with.
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise malformed(f"method {name!r}: {slot} must encode as UTF-8") from exc
    return path, methods


def open_findings(store: str, pr: int, receipts_round: int) -> list[dict]:
    """The open block and harden findings of review round ``receipts_round`` of ``pr``.

    The store is read by scripts/review_receipts.py: the gated store check
    (lane-writable, temp and sandbox roots, the index), then the pull
    request's indexed receipts with adjudicated copies in their originals'
    place. Its refusals pass through unchanged. Of those receipts, the ones
    whose ``round`` is ``receipts_round`` are read; each must carry
    severity_rubric v2 and well-formed ``findings`` and ``hardened_carried``
    lists (the reader's finding check). A finding is open when its cell is
    block or harden and it is in ``findings`` or ``carried_open``; nits never
    are. The lanes' findings are unioned in store order and deduplicated on
    (file, line, description); each copy gains ``lane``, the receipt's lane.
    """
    receipts_module = _load_review_receipts()

    @receipts_module.named_failures
    def read() -> list:
        receipts_module.check_gated_store(store)
        return receipts_module._target_receipts(store, pr)

    try:
        receipts = read()
    except receipts_module.Refusal as exc:
        raise BriefError(str(exc)) from exc
    chosen = [
        receipt
        for receipt in receipts
        if receipts_module.is_count(receipt["doc"].get("round"))
        and receipt["doc"]["round"] == receipts_round
    ]
    if not chosen:
        raise BriefError(
            f"receipts_round_missing (no indexed receipt for pull request #{pr} "
            f"round {receipts_round} in {store})"
        )
    found: list[dict] = []
    seen: set[tuple] = set()
    for receipt in chosen:
        doc, path = receipt["doc"], receipt["path"]
        version = doc.get("severity_rubric")
        if not isinstance(version, str) or version != receipts_module.SEVERITY_RUBRIC:
            raise BriefError(
                f"receipt_legacy_no_findings ({path}: severity_rubric={version!r}; "
                f"only a {receipts_module.SEVERITY_RUBRIC} receipt lists its findings)"
            )
        for name in ("findings", "hardened_carried"):
            problem = receipts_module.findings_problem(doc.get(name), name)
            if problem is not None:
                raise BriefError(f"receipt_finding_malformed ({path}: {problem})")
        own = [entry for entry in doc["findings"] if entry["cell"] in OPEN_CELLS]
        carried = [entry for entry in receipts_module.carried_open(doc) if entry["cell"] in OPEN_CELLS]
        for entry in own + carried:
            key = (entry["file"], entry["line"], entry["description"])
            if key in seen:
                continue
            seen.add(key)
            found.append(dict(entry, lane=receipt["lane"]))
    if not found:
        raise BriefError(
            f"receipts_no_open_findings (pull request #{pr} round {receipts_round} has no open "
            "block or harden finding; render the brief without --from-receipts)"
        )
    return found


def _tag(value) -> str:
    return "-" if value is None else str(value)


def check_one_line(findings: list[dict]) -> None:
    """Refuse ``receipts_finding_multiline`` if a field the section renders spans lines.

    The fields are each finding's file (its ``### `` heading), description
    and Tags values, as rendered. A field holding a character of
    ``LINE_BOUNDARIES`` refuses the whole render, naming the field, the
    finding's place in store order and its file and line (as Python reprs, so
    the message stays on one line).
    """
    total = len(findings)
    for position, entry in enumerate(findings, 1):
        fields = [("file", entry["file"]), ("description", entry["description"])]
        fields += [(f"tag {key}", _tag(entry.get(key))) for key in TAG_KEYS]
        for field, value in fields:
            if value is None:
                continue
            boundary = next((char for char in value if char in LINE_BOUNDARIES), None)
            if boundary is not None:
                raise BriefError(
                    f"receipts_finding_multiline (finding {position} of {total}, file={entry['file']!r} "
                    f"line={entry['line']!r}: its {field} holds U+{ord(boundary):04X}, a line boundary; "
                    "every receipt field renders on one line)"
                )


def findings_section(findings: list[dict], pr: int, receipts_round: int) -> str:
    """The ``## Findings to fix`` section: each finding verbatim, grouped by file.

    Refuses ``receipts_finding_multiline`` (check_one_line) before rendering.
    """
    check_one_line(findings)
    groups: dict = {}
    for entry in findings:
        groups.setdefault(entry["file"], []).append(entry)
    files = sorted(name for name in groups if name is not None)
    if None in groups:
        files.append(None)
    parts = [
        FINDINGS_HEADING,
        f"Review round {receipts_round} of pull request #{pr} left these {len(findings)} open "
        "findings (block and harden), copied verbatim from its receipts. Fix each one. In the "
        "hand-back, outside any fenced code, write one line per finding that starts with "
        "`Siblings:` and names every other site of the same construct in the diff and the "
        "file's callers, or says `none, searched: <pattern>`. The return check refuses a "
        f"hand-back with fewer than {len(findings)} such lines.",
    ]
    for name in files:
        parts.append(NO_FILE_HEADING if name is None else f"### {name}")
        entries = groups[name]
        if name is not None:
            entries = sorted(entries, key=lambda entry: (entry["line"] is None, entry["line"] or 0))
        for entry in entries:
            lines = []
            if entry["line"] is not None:
                lines.append(f"#### line {entry['line']}")
            lines.append(FINDING_PREFIX + entry["description"])
            lines.append("Tags: " + " ".join(f"{key}={_tag(entry.get(key))}" for key in TAG_KEYS))
            lines.append(SIBLINGS_LINE)
            parts.append("\n".join(lines))
    return "\n\n".join(parts)


def findings_record(findings: list[dict], *, row: str, round_n: str, pr: int, receipts_round: int) -> str:
    """The findings record's text: the count and the (file, line, description) keys."""
    return json.dumps(
        {
            "row": row,
            "round": int(round_n),
            "pr": pr,
            "receipts_round": receipts_round,
            "count": len(findings),
            "keys": [[entry["file"], entry["line"], entry["description"]] for entry in findings],
        },
        indent=2,
    ) + "\n"


def publish_findings_record(record: Path, text: str) -> None:
    """Publish ``text`` at ``record`` whole and exclusively, or refuse by name.

    The text is written to a temporary file in the record's directory and
    closed, then hard-linked to the record's name, which never replaces an
    existing entry (a symlink included): ``findings_record_exists``. A file
    that cannot be created or written refuses as
    ``findings_record_unwritable``. The temporary file is removed on every
    path, so a failure leaves no partial record to refuse a rerun.
    """
    exists = f"findings_record_exists ({record}; a record is never overwritten)"
    if os.path.lexists(record):
        raise BriefError(exists)
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{record.name}.", suffix=".tmp", dir=record.parent)
    except OSError as exc:
        raise BriefError(f"findings_record_unwritable ({record}: {exc.strerror or exc})") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, 0o644)
        os.link(temporary, record)
    except FileExistsError as exc:
        raise BriefError(exists) from exc
    except OSError as exc:
        raise BriefError(f"findings_record_unwritable ({record}: {exc.strerror or exc})") from exc
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            # Only a stray temporary name is left; it never refuses a rerun.
            pass


def findings_record_path(scratch: str, row: str, round_n: str) -> Path:
    return Path(scratch).resolve() / "dispatch" / f"{row}-r{round_n}{FINDINGS_RECORD_SUFFIX}"


def receipts_arguments(args) -> tuple[str, int, int] | None:
    """``(store, pr, receipts round)`` when --from-receipts is given, else None.

    --from-receipts needs --fix, --pr and --receipts-round, and those two need
    --from-receipts; anything else refuses as ``from_receipts_args``.
    """
    given = [name for name, value in (("--pr", args.pr), ("--receipts-round", args.receipts_round)) if value is not None]
    if args.from_receipts is None:
        if given:
            raise BriefError(f"from_receipts_args ({' and '.join(given)} need --from-receipts)")
        return None
    if not args.fix:
        raise BriefError("from_receipts_args (--from-receipts needs --fix)")
    if args.pr is None or args.receipts_round is None:
        raise BriefError("from_receipts_args (--from-receipts needs --pr and --receipts-round)")
    if PR_RE.fullmatch(args.pr) is None:
        raise BriefError(f"from_receipts_args (--pr must be a positive decimal pull request number: {args.pr})")
    receipts_round = args.receipts_round[1:] if args.receipts_round.startswith("r") else args.receipts_round
    if ROUND_RE.fullmatch(receipts_round) is None or int(receipts_round) < 1:
        raise BriefError(
            f"from_receipts_args (--receipts-round must be a positive decimal integer: {args.receipts_round})"
        )
    return args.from_receipts, int(args.pr), int(receipts_round)


def invariants_section(row_text: str) -> str:
    """The `## Invariants` section: the register rules this row's class selects.

    The register, its grammar, the row tags and every refusal are in
    skills/orchestrate/brief_invariants.py; a refusal renders no brief.
    """
    brief_invariants = _load_brief_invariants()
    try:
        return brief_invariants.builder_section(row_text)
    except brief_invariants.InvariantsError as exc:
        raise BriefError(str(exc)) from exc


def check_design(row: str, row_text: str) -> None:
    """Refuse a guard, merge-path, parser or launch row without a whole DESIGN: block.

    The block may sit anywhere in the row lines. The grammar is in
    skills/orchestrate/design_block.py.
    """
    design_block = _load_design_block()
    try:
        refusal = design_block.design_refusal(row, row_text)
    except design_block.DesignBlockError as exc:
        raise BriefError(str(exc)) from exc
    if refusal is not None:
        raise BriefError(refusal)


def check_handback(handback: str, scratch: str, row: str, round_n: str) -> None:
    """The lane launcher grants <scratch>/handback/<ID>-r<N>/ only (lane-launch.sh)."""
    if not Path(scratch).is_absolute():
        raise BriefError(f"scratch must be an absolute path: {scratch}")
    if ROW_RE.fullmatch(row) is None or row in (".", ".."):
        raise BriefError(f"invalid row id (letters, digits, '.', '_', '-'; not '.' or '..'): {row}")
    if ROUND_RE.fullmatch(round_n) is None or int(round_n) < 1:
        raise BriefError(f"invalid round (must be a positive decimal integer): {round_n}")
    granted = Path(scratch).resolve() / "handback" / f"{row}-r{round_n}"
    path = Path(handback)
    ok = (
        path.is_absolute()
        and not handback.endswith("/")
        and path.name not in ("", ".", "..")
        and path.resolve().parent == granted
    )
    if not ok:
        raise BriefError(f"handback path outside granted directory {granted}/<file>: {handback}")


def harness_methods(harness: str | None) -> dict[str, str]:
    """The file-edit texts of ``harness``: ``claude`` or a name the override declares.

    ``None`` (no --harness) refuses as ``harness_missing``; a name the override
    does not declare (another case, a space, an empty value, a model id) as
    ``harness_unknown``; an override that does not serve as declared_methods
    says. There is no default harness and no fallback to another pair.
    """
    if harness is None:
        raise BriefError(
            f"harness_missing (--harness is required: claude or a name {BRIEF_METHODS_NAME} declares, "
            "the harness the dispatch chose; the renderer never infers one)"
        )
    if harness in FILE_EDIT_METHODS:
        return FILE_EDIT_METHODS[harness]
    path, declared = declared_methods(harness)
    if harness not in declared:
        raise BriefError(f"harness_unknown (--harness must be exactly claude or a name {path} declares: {harness!r})")
    return declared[harness]


def harness_argument(given: list[str] | None) -> dict[str, str]:
    """The file-edit texts of the one --harness value given (harness_methods).

    --harness given more than once refuses as ``harness_repeated``, whatever
    the values, so a caller's appended flag never silently wins.
    """
    if given is not None and len(given) > 1:
        values = ", ".join(repr(value) for value in given)
        raise BriefError(f"harness_repeated (--harness given {len(given)} times: {values}; give it once)")
    return harness_methods(None if given is None else given[0])


def render(
    *,
    row: str,
    round_n: str,
    repo: str,
    wt: str,
    branch: str,
    handback: str,
    scratch: str,
    row_lines: Path,
    fix: bool,
    unattended: bool,
    row_history: str | None,
    methods: dict[str, str],
    receipts: tuple[str, int, int] | None = None,
    round_kind: str | None = None,
    diff_main: str | None = None,
) -> tuple[str, int, list[dict] | None]:
    check_handback(handback, scratch, row, round_n)
    row_text = row_lines.read_bytes().decode("utf-8")
    kind = selected_round_kind(row_text, round_kind, fix=fix, round_n=round_n, row_history=row_history)
    evidence_only = kind == "evidence-only"
    if diff_main is not None and (
        not re.fullmatch(r"[0-9a-f]{40}", diff_main) or not fix or int(round_n) < 2
    ):
        raise BriefError("diff_main_invalid")
    check_design(row, row_text)
    invariants = invariants_section(row_text)
    findings = open_findings(*receipts) if receipts is not None else None

    template = TEMPLATE.read_text(encoding="utf-8")
    # These slots belong only to the fixed template, never to caller prose.
    for slot in ("COMMIT_RULE", "MUTATION_COMMIT_RULE", "PATCH_HEAD_RULE"):
        if template.count("{{" + slot + "}}") != 1:
            raise BriefError("round_contract_template_invalid")
    paragraphs = template.split("\n\n")
    out: list[str] = []
    anchors = 0
    # Where the findings section goes: after the FIX-ROUND SCOPE paragraph.
    findings_at: int | None = None
    for paragraph in paragraphs:
        if paragraph.startswith(ENVELOPE_HEADING):
            # The invariants sit before the envelope, as their own section, on every render.
            out.append("{{" + INVARIANTS_SLOT + "}}")
            anchors += 1
        if paragraph.startswith(FIX_SCOPE_PREFIX):
            if not fix:
                # Every brief carries the pinned-bug rule; mk-fix-brief owns the one text.
                out.append(_load_mk_fix_brief().PINNED_BUG_RULE)
                continue
            # mk-fix-brief owns the history line (unattended) and the pinned-bug rule.
            try:
                paragraph = _load_mk_fix_brief().render(
                    paragraph,
                    unattended=unattended,
                    row_history=EVIDENCE_HISTORY if evidence_only and unattended else row_history,
                    from_template=True,
                )
            except ValueError as exc:
                raise BriefError(str(exc)) from exc
            if findings is not None:
                out.append(paragraph)
                findings_at = len(out)
                continue
        out.append(paragraph)
    if anchors != 1:
        raise BriefError(
            f"invariants_anchor_missing (the template holds {anchors} '{ENVELOPE_HEADING}' paragraphs; it needs one)"
        )
    if findings is not None and findings_at is None:
        raise BriefError(f"findings_anchor_missing (the template holds no '{FIX_SCOPE_PREFIX}' paragraph)")
    # The template text before and after the findings slot; one segment without findings.
    segments = ["\n\n".join(out)] if findings_at is None else ["\n\n".join(out[:findings_at]), "\n\n".join(out[findings_at:])]
    # The envelope's file-edit method: one slot of each in the template, filled
    # below from the one harness's pair, so a brief carries exactly one method.
    for slot in (FILE_EDIT_SLOT, CLASSIFIER_REFUSAL_SLOT):
        placeholder = "{{" + slot + "}}"
        count = sum(text.count(placeholder) for text in segments)
        if count != 1:
            raise BriefError(
                f"file_edit_slot_count (the template holds {count} '{placeholder}' placeholders; it needs one)"
            )

    # The target repository need not contain the toolkit. Check both parts
    # of the installed command before publishing a brief that requires it.
    for path, mode in ((MUT_COPY, os.R_OK | os.X_OK), (MUT_COPY.with_name("mut_copy.py"), os.R_OK)):
        if not path.is_file() or not os.access(path, mode):
            raise BriefError(f"mutation_helper_unavailable: {path}")

    values = {
        "ROW": row,
        "ROUND": round_n,
        "REPO": repo,
        "WT": wt,
        "BRANCH": branch,
        "MUT_COPY": shlex.quote(str(MUT_COPY)),
        "COMMIT_RULE": (
            "Keep the clean launch HEAD; do not manufacture a commit for this evidence-only round."
            if evidence_only else "Exactly one commit via `git commit -F <message-file>`."
        ),
        "MUTATION_COMMIT_RULE": (
            "Copy the unchanged launch HEAD for this evidence-only round; no manufactured commit."
            if evidence_only else "Commit the round's change, the one commit this envelope allows, before making a copy."
        ),
        "PATCH_HEAD_RULE": "against the checked HEAD, run" if evidence_only else "after the commit, run",
        "HANDBACK": handback,
        "CONTRACT": NO_SOT_CONTRACT,
        "ROW_LINES": row_text,
        INVARIANTS_SLOT: invariants,
        FILE_EDIT_SLOT: methods[FILE_EDIT_SLOT],
        CLASSIFIER_REFUSAL_SLOT: methods[CLASSIFIER_REFUSAL_SLOT],
    }
    # The template's own placeholders, read before any value is filled: only a
    # name the template leaves unfilled refuses. A value may quote `{{...}}`
    # text (row lines naming a GitHub Actions `${{ false }}`), which is never
    # read as a placeholder.
    leftover = [name for text in segments for name in PLACEHOLDER_RE.findall(text) if name not in values]
    if leftover:
        names = ", ".join("{{" + name + "}}" for name in leftover)
        raise BriefError(f"unknown placeholder left in output: {names}")
    # One pass over the template only, so substituted text is never re-expanded.
    pieces = [PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], text) for text in segments]
    # The findings go in after the placeholder check, so a finding's text is
    # never expanded or mistaken for a leftover placeholder.
    if findings is not None:
        pieces.insert(1, findings_section(findings, receipts[1], receipts[2]))
    rendered = "\n\n".join(pieces)
    if int(round_n) >= 2:
        rendered += (
            "\n\nFix-round return contract: write exactly one unfenced column-zero "
            "`STATUS: DONE` or `STATUS: BLOCKED` line (spaces/tabs after the colon "
            "and at the end are allowed). Missing, duplicate or unknown STATUS "
            "declarations refuse as round_handback_status_invalid; BLOCKED refuses "
            "as round_handback_blocked. "
            + ("A zero-commit evidence-only return needs unchanged launch HEAD and a Git-visible "
               "clean tree except for untracked regular test-cache files allowed by `builder_return_check.py`. "
               "Supply fresh complete proof through the protected snapshot. Every whole-row "
               "evidence gate still runs; no cached-proof reuse."
               if evidence_only else
               "A fix round needs a new commit after the launcher's recorded HEAD "
               "(round_no_new_commit). Earlier-round commits cannot satisfy this gate.")
        )
    if evidence_only and ROUND_MARKER not in rendered.split("\n"):
        rendered += "\n\n" + ROUND_MARKER
    if diff_main is not None:
        rendered += (
            "\n\nThe launcher pins independently observed main " + diff_main
            + " outside the lane. Whole-row evidence uses D=merge-base(M,HEAD), "
            "requiring M to be integrated. Immutable row base B and launch start S "
            "still enforce B <= S <= HEAD; telemetry remains S..HEAD. "
            "Earlier branch work and branch merge resolutions still need full evidence. "
            "This displayed SHA does not elect main."
        )
    if (ROUND_MARKER in rendered.split("\n")) != evidence_only:
        raise BriefError("round_kind_conflict")
    return rendered, len(row_text.encode("utf-8")), findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--row", required=True)
    parser.add_argument("--round", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--wt", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--handback", required=True)
    parser.add_argument("--scratch", required=True, help="absolute lane scratch dir; hand-back must be <scratch>/handback/<ID>-r<N>/<file>")
    parser.add_argument("--row-lines", required=True)
    parser.add_argument("--fix", action="store_true")
    parser.add_argument("--round-kind", action="append", choices=("code", "evidence-only"))
    parser.add_argument("--diff-main", action="append")
    parser.add_argument(
        "--from-receipts",
        metavar="STORE",
        help="receipt store whose findings this fix round answers (needs --fix, --pr and --receipts-round)",
    )
    parser.add_argument("--pr", help="pull request number of the receipts (needs --from-receipts)")
    parser.add_argument(
        "--receipts-round",
        help="review round whose open findings this fix answers (needs --from-receipts); "
        "--round stays this brief's builder round",
    )
    parser.add_argument("--row-history", help="explicit history instruction from the row (needs --fix, unattended)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--unattended", action="store_true")
    mode.add_argument("--attended", action="store_true")
    parser.add_argument("--out", required=True)
    parser.add_argument(
        "--harness",
        action="append",
        metavar="NAME",
        help="the harness the dispatch chose, which picks the envelope's file-edit method; "
        f"required, given once, exactly claude or a name {BRIEF_METHODS_NAME} declares, never inferred",
    )
    args = parser.parse_args(argv)

    if args.row_history is not None and not args.fix:
        parser.error("--row-history requires --fix")
    if not Path(args.scratch).is_absolute():
        parser.error("--scratch must be an absolute path")
    round_n = args.round[1:] if args.round.startswith("r") else args.round
    out = Path(args.out)
    record: Path | None = None
    try:
        if args.round_kind is not None and len(args.round_kind) != 1:
            raise BriefError("round_kind_repeated")
        if args.diff_main is not None and len(args.diff_main) != 1:
            raise BriefError("diff_main_repeated")
        methods = harness_argument(args.harness)
        receipts = receipts_arguments(args)
        if out.exists():
            raise BriefError(f"output file already exists: {out}")
        rendered, row_bytes, findings = render(
            row=args.row,
            round_n=round_n,
            repo=args.repo,
            wt=args.wt,
            branch=args.branch,
            handback=args.handback,
            scratch=args.scratch,
            row_lines=Path(args.row_lines),
            fix=args.fix,
            unattended=not args.attended,
            row_history=args.row_history,
            methods=methods,
            receipts=receipts,
            round_kind=args.round_kind[0] if args.round_kind else None,
            diff_main=args.diff_main[0] if args.diff_main else None,
        )
        if findings is not None:
            # Published once the brief has rendered, and never over an
            # existing record: the return check reads it for this builder round.
            path = findings_record_path(args.scratch, args.row, round_n)
            publish_findings_record(
                path,
                findings_record(findings, row=args.row, round_n=round_n, pr=receipts[1], receipts_round=receipts[2]),
            )
            # Set only once published: a refused record is never removed.
            record = path
    except (BriefError, OSError, UnicodeError) as exc:
        sys.stderr.write(f"mk-builder-brief: {exc}\n")
        return 2
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered, encoding="utf-8")
    except OSError as exc:
        message = f"brief_write_failed ({out}: {exc.strerror or exc})"
        if record is not None:
            # No record may stand for a brief that was never written: a
            # leftover one would refuse every rerun as findings_record_exists.
            try:
                record.unlink()
            except OSError as error:
                message += (
                    f"; its findings record {record} could not be removed "
                    f"({error.strerror or error}) and refuses a rerun until it is"
                )
        sys.stderr.write(f"mk-builder-brief: {message}\n")
        return 2
    print(f"brief: {out} ({len(rendered.encode('utf-8'))} B; row lines {row_bytes} B)")
    if record is not None:
        print(f"findings record: {record} ({len(findings)} findings)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
