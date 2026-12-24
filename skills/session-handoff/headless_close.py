#!/usr/bin/env python3
"""Headless-close mode (BX8) — the close ritual's non-interactive execution
mode, and the mechanized half of `SKILL.md` § *Headless-close mode*.

Normative sources:
  `<roadmaps>/wave-current.md` § Queue BX, row BX8 (`contract: v3`) —
    "the close ritual detects a headless context (the same signal
    `git-guard.sh`'s `interactive_context()` uses) and, when
    headless: never calls `AskUserQuestion` at any of its elicitation sites …
    each takes its recommended arm, recorded in the stamp as
    `headless-default: <site> → <arm>`; `--write` is implied; the SoT and
    `needs-you.md` commit + push through the grant BX9 records and the scoped
    hook BX10 ships (until both merge, a headless run stops at the push with
    the diff on disk and says so — never a silent skip); the
    close-escalation-reviewer still runs; every rail (ORIGIN write · NUL ·
    registry · packet URL · PR-count · CI-sweep) still runs."
  `<roadmaps>/sharpen-headless-wave-2026-09-02.md` § Success criteria
    A1 (RATIFIED 2026-09-02) — a run ends only after deployment, with the
    SoT and ledger left clean.
  `<decisions>/0020-session-autonomy-recalibration.md` § Amendment —
    2026-09-02 (BX9, merged as <harness-repo>#114) — GRANT item 1 (commit + push the
    wave SoT and `needs-you.md`, **owner/repo only**, "through the scoped
    git-guard exception BX10 ships (`GIT_GUARD_ALLOW_PUSH_REPOS=owner/repo`)")
    and GRANT item 4 ("Every act above is conditional on BX10's scoped
    git-guard exception being merged; until it is, a headless session that
    reaches the push step stops there and reports rather than silently
    skipping").
  `git-guard.sh`'s `interactive_context()` — the detection rule shared through
    `skills/_lib/terminal_markers.py`. The declaration can only add interactive
    prefixes; it cannot remove the built-in signals. This is a convenience
    heuristic, not an authenticated identity.
  `<standards>/delegation-loop.md:132` — "both bookends commit + push
    the SoT", the existing behaviour headless mode extends.
  `<roadmaps>/wave-current.md` § Queue CQ, row CQ6 (`contract: v3`)
    — "A headless close reports SHIPPED and GATED separately and never marks
    a held row done (must-do 7). `skills/session-handoff/headless_close.py`
    render + `orchestrate/SKILL.md` § headless close: the report carries two
    named sections — `SHIPPED` (merged, with PR + commit) and `GATED` (one
    line per held item: the gate that holds it … and exactly what clears it,
    in NEEDS-YOU four-field shape); a row in GATED can never print as DONE;
    the notifier summary counts both (`shipped n · gated m`)." (paraphrased)
  `<roadmaps>/sharpen-harness-sync-2026-09-11.md` must-do 7 — a loop
    never marks rows done when a gate kept them from shipping.
  `<roadmaps>/wave-current.md` § Queue CT, row CT5 (`contract: v3`) —
    "a row whose ledger stamp is DONE with no PR (report-only-by-charter,
    or no-PR-by-design) renders under a third named section `DELIVERED`
    (one line: row id · what was delivered · the session-stamp pointer),
    never under `SHIPPED` … and never under `GATED`." The class definition:
    `<standards>/delegation-loop.md` § *Decision records* → *PR-less DONE
    rows* (ruled 2026-08-27) — keyed on one observable: the row's ledger
    stamp reads DONE and no PR exists.

The decision and report seams here are pure functions over injected state.
The SoT claim leg of ``push_gate`` delegates to ``sot_claim_rail`` only when
the caller supplies a claim's repository and session; that rail runs
read-only git. The CLI's other explicit I/O boundaries are the terminal-marker
declaration, ``_read_text``, the shared ``origin_person.read_origin_person`` for
cosmetic site text, and ONE read-only ``git -C <harness root> remote get-url --push
--all origin`` in ``_root_remote_identities``. No path here can push. The configured
person is read once at the ``sites`` command-line edge; a refusal renders "the owner"
without changing any rail or close decision.

Four seams, per this row's seam contract ((a)-(c) are BX8's; (d) is CQ6's own
addition, sharing this file because CQ6's row names it as "the render"):

  (a) `detect_context(env, prefixes)` — pure over an environment and the
      reader's effective prefix tuple; no configuration I/O inside.
  (b) `SITES` / `locate_sites` / `resolve_default_arm` / `check_site_registry`
      — the elicitation-site seam: the registry of every `AskUserQuestion`
      occurrence in `SKILL.md` plus the headless default arm each resolves to,
      bound to the live SKILL.md text by a lint so a later edit cannot add a
      site that silently has no default.
  (c) `push_gate` / `scoped_exception_present` / `adr_status` /
      `normalize_push_url` / `pin_covers` — the push-step stop-and-report
      gate, which asks whether BX10's scoped exception exists YET, whether
      ADR 0020's amendment is RATIFIED, and whether the push scope the
      environment carries (`GIT_GUARD_ALLOW_PUSH_REPOS`) covers the harness
      root's own push remote — the same host+owner/repo rule `git-guard.sh`
      applies at push time, ported verbatim so the gate can name the exact
      fix BEFORE a push is attempted. Fail-closed on all three bars.
  (d) `ReportRow` / `render_shipped_gated_report` / `summary_line` —
      the CQ6 report seam: rows in, SHIPPED/GATED/DELIVERED text out. A row's
      section is DERIVED from its own `raw_state` (never settable directly),
      so a HELD/PARKED row cannot be rendered under SHIPPED —
      `_render_shipped_line` refuses it — and a DONE (PR-less) row cannot be
      rendered under SHIPPED or GATED either, symmetrically enforced by
      `_render_delivered_line` (CT5). Independent of (a)-(c): this seam
      governs what the close's REPORT says, not what it asks or when it
      pushes.

--------------------------------------------------------------------------
A NOTE ON THE COUNT — read this before trusting "7 sites"
--------------------------------------------------------------------------
Row BX8's own probe was `grep -c AskUserQuestion skills/session-handoff/
SKILL.md` -> 7, recorded in the charter as "7 sites". Reading each of the
seven occurrences in context shows what the grep could not: **S2 and S3 are
the same step-3b(a) gate** (the close-escalation-reviewer's ELECTION-class
flag — S3 is that gate's classification/routing bullet, pointing back at S2
rather than making a second call). BX8 shipped them as the two LIVE call
sites; **CT11 (`skills/session-handoff/SKILL.md` step
3b(a), `close_ask_rail.py`'s marker being the reviewer's SPAWN, not its
return) retired that** — S2/S3 now resolve to `park` unconditionally, in
every mode, never posed live at all. They stay `kind=SITE_ELICITATION`
because they are still the two occurrences that carry an actual ask through
to the owner (via the banner, not a prompt), not because either can still be
called. The other five are a quotation of the brief's ask-temperature rule,
two `structured-election(AskUserQuestion)` grammar/precedent citations, and
two prohibitions that tell the close NEVER to pose something.

All seven are registered anyway, each with an explicit resolution, because:
the row's OUTCOME requires all seven logged; a reference occurrence that is
silently dropped from the registry is indistinguishable from one that was
never noticed; and the lint below only stays honest if its registry covers
every occurrence in the file. A reference site's "arm" is an explicit
`no-op (reference — no call site)`, which is a resolution, not a default that
could surprise anyone.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence


# ---------------------------------------------------------------------------
# (a) The headless-context detection seam
# ---------------------------------------------------------------------------

CONTEXT_INTERACTIVE = "interactive"
CONTEXT_HEADLESS = "headless"

# Load by path, like the sibling rails, so isolated CLI and runpy callers agree.
_marker_spec = importlib.util.spec_from_file_location(
    "session_handoff_terminal_markers",
    Path(__file__).resolve().parents[1] / "_lib" / "terminal_markers.py",
)
terminal_markers = importlib.util.module_from_spec(_marker_spec)
_marker_spec.loader.exec_module(terminal_markers)


@dataclass(frozen=True)
class ContextVerdict:
    """`context` is one of the two constants above; `signals` names every env
    var that made it interactive (empty iff headless), so a close can print
    WHY it decided what it decided rather than asserting it."""

    context: str
    signals: tuple[str, ...]

    def is_headless(self) -> bool:
        return self.context == CONTEXT_HEADLESS


def detect_context(
    env: Mapping[str, str],
    prefixes: tuple[str, ...] = terminal_markers.BUILTIN_PREFIXES,
) -> ContextVerdict:
    """Pure `interactive_context()` rule over injected inputs.

    Non-empty fixed-value signals and names starting with an effective prefix
    mean interactive. Prefix values may be empty. Defaults come from the shared
    reader without reading configuration; production boundaries load the tuple.
    """
    signals: list[str] = []
    for name in terminal_markers.INTERACTIVE_ENV_VARS:
        if env.get(name):  # non-empty, matching `[ -n ... ]`
            signals.append(name)
    for name in sorted(env):
        if name.startswith(prefixes):
            signals.append(name)
    context = CONTEXT_INTERACTIVE if signals else CONTEXT_HEADLESS
    return ContextVerdict(context=context, signals=tuple(signals))


TICK_LOG_DEFAULT_NAME = "tick.log"


def _tick_log_path(env: Mapping[str, str]) -> Path | None:
    """The watchdog tick-log path: explicit TICK_LOG, else SEAT_SCRATCH/tick.log."""
    if env.get("TICK_LOG"):
        return Path(env["TICK_LOG"])
    scratch = env.get("SEAT_SCRATCH")
    if scratch:
        return Path(scratch) / TICK_LOG_DEFAULT_NAME
    return None


# The writer emits `date '+%Y-%m-%d %H:%M %Z'`: ASCII digits only, a single space
# before an allow-listed zone abbreviation, then end-of-line or whitespace.
_TICK_STAMP_RE = re.compile(
    r"^([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}) (?:EST|EDT|CST|CDT|MST|MDT|PST|PDT|UTC|GMT|ET)(?=\s|$)"
)
_NO_STAMP = "(no stamp)"


def _leading_stamp(line: str) -> str:
    """Return the leading date-time(-zone) stamp of ``line``, else ``(no stamp)``."""
    m = _TICK_STAMP_RE.match(line)
    if not m:
        return _NO_STAMP
    try:
        datetime.strptime(m.group(1), "%Y-%m-%d %H:%M")
    except ValueError:
        return _NO_STAMP
    return m.group(0)


def _tick_log_summary(path: Path | None) -> str:
    """One line naming the tick-log path and the leading clock-read stamp of its
    first and last non-blank lines.

    Only the stamp is copied; a line without a leading stamp is rendered as
    ``(no stamp)`` and none of its text is kept. A missing, unreadable or empty log is
    recorded as ``tick-log: none``; the body is never copied into the close summary.
    """
    if path is None or not path.is_file():
        return "tick-log: none"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "tick-log: none"
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "tick-log: none"
    first, last = (_leading_stamp(lines[0]), _leading_stamp(lines[-1]))
    return f"tick-log: {path} ({first} \u00b7 {last})"


@dataclass(frozen=True)
class EnvelopeClosePlan:
    report_dir: Path
    report_path: Path
    stamp_lines: tuple[str, ...]


def envelope_close_plan(
    env: Mapping[str, str], date_s: str, sot_stem: str, session_n: int,
    *, prefixes: tuple[str, ...] = terminal_markers.BUILTIN_PREFIXES,
) -> EnvelopeClosePlan | None:
    """Use the launcher's scratch for a headless close inside its envelope."""
    if (
        detect_context(env, prefixes).context != CONTEXT_HEADLESS
        or env.get("CLAUDE_SEAT_UNATTENDED") != "1"
        or not env.get("SEAT_SCRATCH")
    ):
        return None
    scratch = Path(env["SEAT_SCRATCH"])
    if not scratch.is_absolute():
        raise ValueError("SEAT_SCRATCH must be absolute")
    report_path = scratch / f"{date_s}-{sot_stem}-session{session_n}-wakeup.md"
    tick_log = _tick_log_summary(_tick_log_path(env))
    return EnvelopeClosePlan(
        report_dir=scratch,
        report_path=report_path,
        stamp_lines=(
            "continuation: NO-OP (envelope)",
            f"report_dir: NO-OP (envelope); report: {report_path}",
            tick_log,
            "mirror: NO-OP (envelope)",
        ),
    )


def format_signals(verdict: ContextVerdict, *, limit: int = 3) -> str:
    """One printable line for a verdict's signals.

    An attended environment can export many matching names. The verdict keeps
    every signal; this only bounds the CLI's diagnostic output.
    """
    if not verdict.signals:
        return "none"
    head = ", ".join(verdict.signals[:limit])
    extra = len(verdict.signals) - limit
    return head + (f" (+{extra} more)" if extra > 0 else "")


# ---------------------------------------------------------------------------
# (b) The elicitation-site seam
# ---------------------------------------------------------------------------

SITE_ELICITATION = "elicitation"
SITE_REFERENCE = "reference"

ELICITATION_TOKEN = "AskUserQuestion"

#: Prose ABOUT headless mode necessarily names the tool it never calls. Any
#: `AskUserQuestion` occurrence between these two markers is excluded from the
#: registry lint, so § *Headless-close mode*'s own documentation cannot inflate
#: the count it documents.
REGISTRY_FENCE_BEGIN = "<!-- headless-close: registry begin -->"
REGISTRY_FENCE_END = "<!-- headless-close: registry end -->"

#: The conservative arm the two live sites take. Not invented for this row:
#: SKILL.md § 3b(a) already says "a flag the owner does not answer at close ships
#: as drafted with its question attached to the banner entry". Headless mode
#: is the unanswered case by construction, so it takes the branch the prose
#: already defines — park, not proceed.
PARK_ARM = "park (ship the flag as drafted; the banner entry keeps its question)"
NOOP_ARM = "no-op (reference — no call site)"


@dataclass(frozen=True)
class Site:
    """One `AskUserQuestion` occurrence in SKILL.md.

    `anchor` is a substring unique to the occurrence's OWN LINE — line numbers
    drift with every edit to a 4,500-line file (this row edits it), so the
    registry binds to text, not to positions.
    """

    id: str
    name: str
    kind: str
    anchor: str
    arm: str
    basis: str


SITES: tuple[Site, ...] = (
    Site(
        id="S2",
        name="step-3b(a)/escalation-reviewer-election",
        kind=SITE_ELICITATION,
        anchor="would have carried, rendered into the banner instead of",
        arm=PARK_ARM,
        basis=(
            "The close-escalation-reviewer's ELECTION-class flag — step "
            "3b(a) states it ships as a drafted structured-election banner "
            "entry, the same content an `AskUserQuestion` would have "
            "carried. No arm is marked '(Recommended)', so BX8 Q1's "
            "fallback would govern if this were still a live call site — but "
            "under the CT11 rule (`close_ask_rail.py`'s marker IS the "
            "close-escalation-reviewer's spawn, not its later return) it no "
            "longer is, in EITHER mode: the reviewer STILL runs, the flag "
            "STILL ships, the question STILL reaches {person} through the "
            "NEEDS-YOU banner — park is the only arm this site ever takes "
            "now, headless or interactive alike, never conditioned on "
            "whether {person} answered."
        ),
    ),
    Site(
        id="S3",
        name="step-3b(a)/ELECTION-class-routing",
        kind=SITE_ELICITATION,
        anchor="never a live `AskUserQuestion` once the reviewer has run",
        arm=PARK_ARM,
        basis=(
            "The ELECTION-vs-SHARPEN classification bullet of the SAME "
            "step-3b(a) gate as S2 — its ELECTION-class arm reads 'It ships "
            "as the drafted structured-election banner entry described "
            "above,' pointing back at S2 rather than making a second live "
            "call. Same gate, so the same arm (park, in both modes, per "
            "CT11); registered separately only because the row's "
            "enumeration is occurrence-keyed."
        ),
    ),
    Site(
        id="S6",
        name="safety-rails/SHARPEN-never-posed",
        kind=SITE_REFERENCE,
        anchor="is **never** posed as an",
        arm=NOOP_ARM,
        basis=(
            "A PROHIBITION — a SHARPEN-class ask is never posed as an "
            "election. Headless mode strengthens this rule and never relaxes "
            "it: with no human on the other end, an invented option list would "
            "be answered by the loop itself."
        ),
    ),
    Site(
        id="S7",
        name="gotchas/you-wrote-the-options",
        kind=SITE_REFERENCE,
        anchor="under time pressure reaches for an",
        arm=NOOP_ARM,
        basis=(
            "A diagnostic tell ('the tell for a SHARPEN-class ask is that YOU "
            "wrote the options'), not a call. Its warning applies with more "
            "force headless, for S6's reason."
        ),
    ),
)

_SITES_BY_ID: dict[str, Site] = {s.id: s for s in SITES}


def resolve_default_arm(site_id: str) -> str:
    """The headless default arm for one site. Raises `KeyError` on an unknown
    id rather than returning a permissive default — an unregistered site must
    be loud, never quietly proceed."""
    return _SITES_BY_ID[site_id].arm


def strip_registry_block(text: str) -> str:
    """Blank out every line between the fence markers (inclusive), keeping the
    line count stable so reported line numbers stay true."""
    out: list[str] = []
    inside = False
    for line in text.splitlines():
        if REGISTRY_FENCE_BEGIN in line:
            inside = True
            out.append("")
            continue
        if REGISTRY_FENCE_END in line:
            inside = False
            out.append("")
            continue
        out.append("" if inside else line)
    return "\n".join(out)


def find_elicitation_occurrences(text: str) -> list[tuple[int, str]]:
    """Every `(line_number, line)` outside the fence carrying the token. One
    entry per LINE, matching what `grep -c` counts — the row's own probe."""
    return [
        (i, line)
        for i, line in enumerate(strip_registry_block(text).splitlines(), start=1)
        if ELICITATION_TOKEN in line
    ]


def check_site_registry(text: str) -> tuple[bool, list[str]]:
    """The lint: the registry and the live SKILL.md must agree exactly.

    Fails on an occurrence no site claims (`unregistered`), a site that matches
    no occurrence, or a site whose anchor matches more than one — each of which
    would mean some elicitation point has no documented headless default. BX12
    lands in this same file; this is what makes an 8th site a red test rather
    than a silent gap.
    """
    occurrences = find_elicitation_occurrences(text)
    violations: list[str] = []
    claimed: dict[int, str] = {}

    for site in SITES:
        hits = [ln for ln, line in occurrences if site.anchor in line]
        if not hits:
            violations.append(
                f"{site.id} ({site.name}): anchor {site.anchor!r} matches no "
                f"{ELICITATION_TOKEN} occurrence — the site moved or its prose "
                "was rewritten; re-anchor it and re-confirm its default arm"
            )
            continue
        if len(hits) > 1:
            violations.append(
                f"{site.id} ({site.name}): anchor {site.anchor!r} matches "
                f"{len(hits)} occurrences (lines {hits}) — anchors must be unique"
            )
            continue
        line_no = hits[0]
        if line_no in claimed:
            violations.append(
                f"{site.id} and {claimed[line_no]} both claim line {line_no}"
            )
            continue
        claimed[line_no] = site.id

    for line_no, line in occurrences:
        if line_no not in claimed:
            violations.append(
                f"line {line_no}: unregistered {ELICITATION_TOKEN} occurrence — "
                "every elicitation site needs a headless default arm in "
                f"headless_close.SITES (or the fence markers around it if it is "
                f"prose about the mode itself). Line: {line.strip()!r}"
            )

    return (len(violations) == 0, violations)


def locate_sites(text: str) -> dict[str, int]:
    """`{site_id: line_number}` for the given SKILL.md text. Raises
    `ValueError` carrying every lint violation when the registry and the text
    disagree — callers get a located map or a loud failure, never a partial."""
    passed, violations = check_site_registry(text)
    if not passed:
        raise ValueError("site registry does not match the text:\n" + "\n".join(violations))
    occurrences = find_elicitation_occurrences(text)
    return {
        site.id: next(ln for ln, line in occurrences if site.anchor in line)
        for site in SITES
    }


# ---------------------------------------------------------------------------
# (c) The push-step stop-and-report gate
# ---------------------------------------------------------------------------

PUSH_INTERACTIVE_DRY_RUN = "interactive-dry-run-first"
PUSH_STOP_AND_REPORT = "STOP-AND-REPORT"
PUSH_PUSH = "push"

#: Exactly three actions. `skip` is deliberately absent: BX8's charter says a
#: headless run "stops at the push with the diff on disk and says so — never a
#: silent skip", so there is no representable verdict for skipping quietly.
PUSH_ACTIONS: tuple[str, ...] = (
    PUSH_INTERACTIVE_DRY_RUN,
    PUSH_STOP_AND_REPORT,
    PUSH_PUSH,
)

#: The exact token ADR 0020 § Amendment — 2026-09-02, GRANT item 1 names as
#: BX10's deliverable: "the scoped git-guard exception BX10 ships
#: (`GIT_GUARD_ALLOW_PUSH_REPOS=owner/repo`)". The example is a placeholder:
#: the actual scope derives from the harness root's own origin push identity.
#: Probing for the token keeps the gate falsifiable while BX10 is HELD/unmerged.
BX10_EXCEPTION_TOKEN = "GIT_GUARD_ALLOW_PUSH_REPOS"

ADR_AMENDMENT_NAME = "ADR 0020 § Amendment — 2026-09-02"
_ADR_STATUS_RE = re.compile(r"STATUS:\s*([A-Z]+)")

#: The only host `git-guard.sh`'s `normalize_push_url` accepts. Same-looking
#: owner/repo paths on any other host never match a scope entry there, so
#: they never match here either.
APPROVED_PUSH_HOSTS: tuple[str, ...] = ("github.com",)

#: The remote the close pushes (`git push origin main`), and therefore the
#: one whose push url(s) the scope must cover — `git-guard.sh` keys its
#: check on the remote NAMED in the push command, never on a cwd basename.
PUSH_REMOTE = "origin"


def normalize_push_url(url: str | None) -> str | None:
    """ONE push url → canonical `host/owner/repo`, or None when the guard would
    not recognise it either. A verbatim port of `git-guard.sh`'s
    `normalize_push_url`: trailing slash(es) stripped BEFORE the `.git`
    suffix; `https://`, `http://`, `ssh://git@` and `git@host:` forms only;
    an approved host only; a path that is empty or was never split off (a
    malformed url) fails closed. Pure — the caller reads the remote.
    """
    if not url:
        return None
    url = re.sub(r"/+$", "", url)
    url = re.sub(r"\.git$", "", url)
    if url.startswith(("https://", "http://")):
        rest = url.split("://", 1)[1]
        host, _, path = rest.partition("/")
    elif url.startswith("ssh://git@"):
        rest = url[len("ssh://git@"):]
        host, _, path = rest.partition("/")
    elif url.startswith("git@"):
        rest = url[len("git@"):]
        host, _, path = rest.partition(":")
    else:
        return None
    if host not in APPROVED_PUSH_HOSTS:
        return None
    if not path or path == rest:
        return None
    return f"{host}/{path}"


def pin_covers(scope: str | None, identities: Sequence[str]) -> bool:
    """True iff `scope` (the `GIT_GUARD_ALLOW_PUSH_REPOS` value: a comma list
    of `host/owner/repo` entries, whitespace around entries ignored) carries
    an exact entry for EVERY identity — `git-guard.sh` pushes to every
    pushurl a remote has and requires each to be in scope. Fail-closed by
    construction: an unset/empty scope or an empty identity list is False.
    """
    if not scope or not identities:
        return False
    entries = {entry.strip() for entry in scope.split(",")}
    entries.discard("")
    return all(identity in entries for identity in identities)


@dataclass(frozen=True)
class PushGateVerdict:
    action: str
    reason: str
    blockers: tuple[str, ...] = ()
    diff_on_disk: str | None = None
    claim_refusal: str | None = None


def scoped_exception_present(guard_source: str | None) -> bool:
    """True iff BX10's scoped exception token appears in the git-guard source.

    Fail-closed by construction: `None` (unreadable) and `""` (absent) both
    return False. The caller reads the file; this stays pure.
    """
    if not guard_source:
        return False
    return BX10_EXCEPTION_TOKEN in guard_source


def adr_status(adr_source: str | None) -> str | None:
    """The first `STATUS: <WORD>` in the ADR text, or None if there is none.

    As of 2026-09-02 the merged text (<harness-repo>#114) still reads
    `STATUS: PROPOSED`; the owner ratified BX9 live and the merge IS the
    ratification act per BX9's own OUTCOME, so a docs edit flipping that line
    to `RATIFIED 2026-09-02` is owed. This function reports what the file
    ACTUALLY says — it never assumes the flip has happened.
    """
    if not adr_source:
        return None
    m = _ADR_STATUS_RE.search(adr_source)
    return m.group(1) if m else None


def push_gate(
    *,
    context: str,
    guard_source: str | None = None,
    adr_source: str | None = None,
    diff_path: str | None = None,
    pin_scope: str | None = None,
    root_identities: Sequence[str] = (),
    sot_repo: str | Path | None = None,
    session: str | None = None,
    checkpoint_remote: str = "origin",
) -> PushGateVerdict:
    """Decide what the close's push step does.

    Interactive is UNTOUCHED by this row: report-first, show the diff, stop and
    let the owner read it (SKILL.md § 6). It consults neither BX10 nor ADR 0020
    nor the push scope — an interactive close's behaviour must not move at all.

    Headless consults three bars and fails closed on any:
      * BX10's scoped exception absent from (or unreadable in) the git-guard
        source -> STOP-AND-REPORT.
      * ADR 0020's amendment STATUS not `RATIFIED` -> STOP-AND-REPORT.
      * `pin_scope` (the environment's `GIT_GUARD_ALLOW_PUSH_REPOS`) does not
        cover `root_identities` (the harness root's `origin` push remote(s),
        normalised as the guard normalises them; empty = could not be
        resolved) -> STOP-AND-REPORT, the blocker naming the exact
        `GIT_GUARD_ALLOW_PUSH_REPOS=<identity>` that would clear it. This is
        the guard's own check run early, with the answer derived from the
        root: a close against a relocated root stops here with the fix in
        hand instead of being refused mid-push.
    Nothing here performs a push; the caller owns that, and only on `push`.

    When ``sot_repo`` or ``session`` identifies a pending SoT-write claim,
    both must be present and ``sot_claim_rail`` must verify the clean,
    current remote checkpoint before the existing push bars are considered.
    """
    if context != CONTEXT_HEADLESS:
        return PushGateVerdict(
            action=PUSH_INTERACTIVE_DRY_RUN,
            reason="dry-run first — the SoT diff is shown and nothing is written",
            blockers=(),
            diff_on_disk=diff_path,
        )

    if sot_repo is not None or session is not None:
        claim_rail = _sot_claim_rail_module()
        if sot_repo is None or session is None:
            line = claim_rail.unverifiable_refusal(
                "--sot-repo and --session must be provided together"
            )
            return PushGateVerdict(
                action=PUSH_STOP_AND_REPORT,
                reason=line,
                blockers=(line,),
                diff_on_disk=diff_path,
                claim_refusal=line,
            )
        claim_rc, claim_lines = claim_rail.check_sot_claim(
            Path(sot_repo), session, checkpoint_remote
        )
        if claim_rc != 0:
            line = claim_lines[0]
            return PushGateVerdict(
                action=PUSH_STOP_AND_REPORT,
                reason=line,
                blockers=tuple(claim_lines),
                diff_on_disk=diff_path,
                claim_refusal=line,
            )

    blockers: list[str] = []
    if guard_source is None:
        blockers.append(
            f"the git-guard source could not be read, so BX10's scoped "
            f"exception ({BX10_EXCEPTION_TOKEN}) cannot be confirmed"
        )
    elif not scoped_exception_present(guard_source):
        blockers.append(
            f"BX10's scoped git-guard exception ({BX10_EXCEPTION_TOKEN}) is "
            f"absent from the git-guard source"
        )

    status = adr_status(adr_source)
    if status != "RATIFIED":
        blockers.append(
            f"{ADR_AMENDMENT_NAME} reads STATUS: {status or 'UNREADABLE'}, "
            "not RATIFIED"
        )

    identities = tuple(root_identities)
    if not identities:
        blockers.append(
            f"the harness root's {PUSH_REMOTE} push remote could not be "
            f"resolved to a {APPROVED_PUSH_HOSTS[0]} owner/repo, so the push "
            "scope cannot be checked"
        )
    elif not pin_covers(pin_scope, identities):
        wanted = ",".join(identities)
        have = (
            f"{BX10_EXCEPTION_TOKEN} is unset"
            if not pin_scope
            else f"{BX10_EXCEPTION_TOKEN}={pin_scope} does not cover"
        )
        blockers.append(
            f"{have} the harness root's push remote {wanted} "
            f"— set {BX10_EXCEPTION_TOKEN}={wanted}"
        )

    if blockers:
        where = diff_path or "<no diff path given>"
        return PushGateVerdict(
            action=PUSH_STOP_AND_REPORT,
            reason=(
                "; ".join(blockers)
                + f". Diff left on disk at {where} — nothing pushed, nothing "
                "silently skipped."
            ),
            blockers=tuple(blockers),
            diff_on_disk=diff_path,
        )

    return PushGateVerdict(
        action=PUSH_PUSH,
        reason=(
            f"all three bars clear — {ADR_AMENDMENT_NAME} GRANT item 1 (the "
            f"wave SoT and needs-you.md), BX10's scoped "
            f"{BX10_EXCEPTION_TOKEN} exception, and the push scope covers "
            f"the harness root's remote {','.join(identities)}"
        ),
        blockers=(),
        diff_on_disk=diff_path,
    )


# ---------------------------------------------------------------------------
# The composed dry path
# ---------------------------------------------------------------------------

#: The three rails BX8 names, in the order the close runs them. Headless mode
#: changes ONLY the elicitation sites and the push step — every rail below runs
#: identically in both contexts, and a missing one raises rather than skips.
RAILS: tuple[str, ...] = (
    "origin-write",
    "registry-write",
    "pr-count",
)

WRITE_IMPLIED_LINE = f"headless-implied: --write ({ADR_AMENDMENT_NAME}, GRANT item 1)"


@dataclass(frozen=True)
class CloseDryRunLog:
    lines: tuple[str, ...]
    context: str
    rails_run: tuple[str, ...]
    escalation_reviewer_ran: bool
    elicitations_posed: tuple[str, ...]
    headless_defaults: tuple[tuple[str, str], ...]
    write_implied: bool
    push: PushGateVerdict

    def render(self) -> str:
        return "\n".join(self.lines) + "\n"


def run_close_dry_path(
    *,
    env: Mapping[str, str],
    rails: Mapping[str, Callable[[], object]],
    escalation_reviewer: Callable[[], object],
    elicit: Callable[[Site], object],
    guard_source: str | None = None,
    adr_source: str | None = None,
    diff_path: str | None = None,
    sites_reached: Sequence[str] | None = None,
    pin_scope: str | None = None,
    root_identities: Sequence[str] = (),
    prefixes: tuple[str, ...] = terminal_markers.BUILTIN_PREFIXES,
) -> CloseDryRunLog:
    """Run the close's dry path and return its log.

    Every collaborator is injected (rails, the close-escalation-reviewer, the
    elicitation callback, both source texts) — this function performs no I/O
    and mutates nothing, so the interactive/headless difference is observable
    entirely at this interface.

    `elicit` is retained only for call-site signature compatibility. Under
    the CT11 rule (`SKILL.md` step 3b(a); `close_ask_rail.py`'s marker is the
    close-escalation-reviewer's SPAWN, not its return), this function never
    invokes it, in EITHER mode: S2/S3 — the two `SITE_ELICITATION` sites,
    the reviewer's own ELECTION-class flag and its classification/routing
    bullet — always resolve to `park` now, because anything the reviewer
    hands back is definitionally after its own spawn. A future caller that
    still passes a live `elicit` callback gets it silently unused rather than
    a signature break; a real re-introduction of a live post-spawn ask would
    need a new seam, not this one reactivated.

    `sites_reached` names which SITE_ELICITATION sites this close's log
    covers (default: all of them — S2, S3). It scopes ONLY the interactive
    branch's logged defaults, the same way headless always logs all seven —
    it no longer scopes what gets posed, because nothing does.
    """
    missing = [r for r in RAILS if r not in rails]
    if missing:
        raise ValueError(
            "every rail still runs in headless mode — missing: " + ", ".join(missing)
        )

    verdict = detect_context(env, prefixes)
    headless = verdict.is_headless()
    lines: list[str] = []

    if headless:
        lines.append(
            "context: headless — no interactive markers (git-guard.sh interactive_context)"
        )

    ran: list[str] = []
    for name in RAILS:
        rails[name]()
        ran.append(name)
        lines.append(f"rail: {name} → ran")

    escalation_reviewer()
    lines.append("close-escalation-reviewer → ran")

    #: Always empty: CT11 retired the only two sites (S2, S3) this could ever
    #: hold an id for. Kept as a field (never removed) so a transcript-shaped
    #: log always carries the same keys; `test_*_never_elicits_*` pins it.
    posed: list[str] = []
    defaults: list[tuple[str, str]] = []

    if headless:
        for site in SITES:
            defaults.append((site.id, site.arm))
            lines.append(f"headless-default: {site.id} {site.name} → {site.arm}")
        lines.append(WRITE_IMPLIED_LINE)
    else:
        reached = (
            list(sites_reached)
            if sites_reached is not None
            else [s.id for s in SITES if s.kind == SITE_ELICITATION]
        )
        for site_id in reached:
            site = _SITES_BY_ID[site_id]
            defaults.append((site.id, site.arm))
            lines.append(f"default: {site.id} {site.name} → {site.arm}")

    push = push_gate(
        context=verdict.context,
        guard_source=guard_source,
        adr_source=adr_source,
        diff_path=diff_path,
        pin_scope=pin_scope,
        root_identities=root_identities,
    )
    if headless:
        lines.append(f"push: {push.action} — {push.reason}")
    else:
        lines.append("write-back: dry-run first — SoT diff shown, nothing written")

    return CloseDryRunLog(
        lines=tuple(lines),
        context=verdict.context,
        rails_run=tuple(ran),
        escalation_reviewer_ran=True,
        elicitations_posed=tuple(posed),
        headless_defaults=tuple(defaults),
        write_implied=headless,
        push=push,
    )


# ---------------------------------------------------------------------------
# (d) The SHIPPED/GATED/DELIVERED report seam (CQ6, extended by CT5)
# ---------------------------------------------------------------------------
#
# Independent of (a)-(c) above: those govern the close's ASK step (does it
# call AskUserQuestion, does the push proceed). This seam governs the close's
# REPORT step — what a headless run tells the owner happened — per
#   `<roadmaps>/wave-current.md` § Queue CQ, row CQ6 (`contract: v3`)
#   `<roadmaps>/sharpen-harness-sync-2026-09-11.md` must-do 7,
#     a loop never marks rows done when a gate kept them from shipping.
#   `<roadmaps>/wave-current.md` § Queue CT, row CT5 (`contract: v3`) — a
#     third named section, DELIVERED, for the PR-less DONE class
#     `<standards>/delegation-loop.md` § *Decision records* → *PR-less DONE
#     rows* already defines.
#
# The report carries three named sections: SHIPPED (merged, with PR +
# commit), GATED (one line per held item — the gate that holds it, and
# exactly what clears it, in the NEEDS-YOU four-field shape
# `orchestrate/SKILL.md` § 1 already defines: ask, effort, unblocks, default),
# and DELIVERED (one line per PR-less DONE row — row id, what was delivered,
# the session-stamp pointer `<sot-file> § Session #<N>`). A row's SECTION is
# DERIVED from its observed `raw_state` through `RAW_STATE_SECTION`, a total
# mapping onto exactly three values — there is no field on `ReportRow` a
# caller can set to place a HELD/PARKED/DONE row under SHIPPED, or a
# MERGED/DONE row under GATED, or a MERGED/HELD/PARKED row under DELIVERED;
# `_render_shipped_line` / `_render_gated_lines` / `_render_delivered_line`
# are the three enforcement points that refuse to render a row whose derived
# section does not match.
#
# A raw_state of "DONE" carrying a pr_url/commit_sha is NOT the PR-less
# class this section renders — that is a MERGED-class row mislabelled, and
# `ReportRow.__post_init__` refuses to construct it (D2) rather than either
# silently promoting it to SHIPPED or silently accepting it into DELIVERED.

STATE_SHIPPED = "SHIPPED"
STATE_GATED = "GATED"
STATE_DELIVERED = "DELIVERED"

#: Every raw state a close observes for one row, mapped onto exactly one
#: report section. Total only over these four keys — an unrecognized or
#: missing raw_state is a KeyError inside `ReportRow.section()`, converted
#: there to a loud `ValueError` rather than defaulting either row-into a
#: section: "a row with no state" is a malformed case (fail loud), not a
#: silent SHIPPED. `"DONE"` (CT5) is the ledger-stamp's own outcome word for
#: a PR-less row (`<standards>/delegation-loop.md`'s MOOT-row ruling names
#: the same vocabulary: DONE · DEFERRED · BLOCKED · ROUTED · HELD) — chosen
#: over a `raw_state` literally spelled `"DELIVERED"` so the raw state a
#: close observed and the section name a reader sees stay distinct, the
#: same pattern MERGED->SHIPPED and HELD/PARKED->GATED already use (D1).
RAW_STATE_SECTION: dict[str, str] = {
    "MERGED": STATE_SHIPPED,
    "HELD": STATE_GATED,
    "PARKED": STATE_GATED,
    "DONE": STATE_DELIVERED,
}

#: The four gate kinds CQ6's own OUTCOME names, verbatim, as the closed
#: vocabulary a GATED row's `gate_kind` must be drawn from.
GATE_PRE_SPAWN_LINT_PARK = "pre-spawn-lint park"
GATE_PR_AT_RECOMMEND = "PR at recommend"
GATE_REVIEWER_FLAG = "reviewer flag"
GATE_BUDGET = "budget"

GATE_KINDS: tuple[str, ...] = (
    GATE_PRE_SPAWN_LINT_PARK,
    GATE_PR_AT_RECOMMEND,
    GATE_REVIEWER_FLAG,
    GATE_BUDGET,
)


@dataclass(frozen=True)
class NeedsYouFields:
    """The four mandatory NEEDS-YOU fields, in the shape `orchestrate/SKILL.md`
    § 1 defines: the ask, the effort to answer it, what answering unblocks,
    and the default if it goes unanswered. That section's own rule — "An
    entry with no unblock-impact and no default-consequence is not a valid
    NEEDS-YOU entry" — is enforced here at construction: all four fields are
    required and non-blank, so a GATED line can never ship half-built.
    """

    ask: str
    effort: str
    unblocks: str
    default: str

    def __post_init__(self) -> None:
        for field_name in ("ask", "effort", "unblocks", "default"):
            if not getattr(self, field_name).strip():
                raise ValueError(
                    f"NeedsYouFields.{field_name} must not be blank — a GATED "
                    "line needs all four NEEDS-YOU fields present"
                )


@dataclass(frozen=True)
class ReportRow:
    """One item in a close's SHIPPED/GATED/DELIVERED report.

    `raw_state` is what the close actually observed for this row (`MERGED`,
    `HELD`, `PARKED`, `DONE`) — never the section name itself. `section()`
    derives the section through `RAW_STATE_SECTION`; it is the ONLY function
    that decides where a row prints, and it is not overridable by any other
    field on this class. Construction itself validates the state-dependent
    fields (SHIPPED needs `pr_url` + `commit_sha`; GATED needs a registered
    `gate_kind` and a complete `clears`; DELIVERED needs a `stamp_pointer`
    and must NOT carry `pr_url`/`commit_sha` — CT5, D2), so an invalid
    `ReportRow` cannot be built in the first place — the render functions
    below trust an instance that exists.
    """

    id: str
    title: str
    raw_state: str
    pr_url: str | None = None
    commit_sha: str | None = None
    gate_kind: str | None = None
    clears: NeedsYouFields | None = None
    stamp_pointer: str | None = None

    def section(self) -> str:
        if not self.raw_state:
            raise ValueError(f"{self.id}: row has no state (raw_state is empty)")
        try:
            return RAW_STATE_SECTION[self.raw_state]
        except KeyError as exc:
            raise ValueError(
                f"{self.id}: unknown raw_state {self.raw_state!r} — every row "
                f"must be one of {sorted(RAW_STATE_SECTION)}"
            ) from exc

    def __post_init__(self) -> None:
        section = self.section()  # raises on a missing/unknown raw_state
        if section == STATE_SHIPPED:
            if not self.pr_url or not self.commit_sha:
                raise ValueError(
                    f"{self.id}: a SHIPPED row needs both pr_url and commit_sha"
                )
        elif section == STATE_GATED:
            if self.gate_kind not in GATE_KINDS:
                raise ValueError(
                    f"{self.id}: a GATED row needs gate_kind in {GATE_KINDS}, "
                    f"got {self.gate_kind!r}"
                )
            if self.clears is None:
                raise ValueError(
                    f"{self.id}: a GATED row needs `clears` (the NEEDS-YOU "
                    "four-field shape naming what clears the gate)"
                )
        else:  # STATE_DELIVERED
            if self.pr_url or self.commit_sha:
                raise ValueError(
                    f"{self.id}: a DONE row carrying pr_url/commit_sha is not "
                    "PR-less — it is a MERGED row mislabelled; use "
                    "raw_state='MERGED' (with pr_url/commit_sha) instead of "
                    "'DONE' (D2)"
                )
            if not self.stamp_pointer or not self.stamp_pointer.strip():
                raise ValueError(
                    f"{self.id}: a DELIVERED row needs `stamp_pointer` (the "
                    "session-stamp pointer, `<sot-file> § Session #<N>`, per "
                    "`<standards>/delegation-loop.md`'s PR-less DONE-row rule)"
                )


def _render_shipped_line(row: ReportRow) -> str:
    """Render one row's SHIPPED line. Refuses any row whose derived section is
    not SHIPPED — there is no path through this function that lets a
    HELD/PARKED row render as done; that refusal is CQ6's own OUTCOME
    ("a row in GATED can never print as DONE"), and the negative test calls
    this function directly to prove it."""
    if row.section() != STATE_SHIPPED:
        raise ValueError(
            f"{row.id}: raw_state {row.raw_state!r} resolves to {row.section()}, "
            "not SHIPPED — a non-SHIPPED row can never render under SHIPPED"
        )
    return f"- {row.id} — {row.title} (PR {row.pr_url}, commit {row.commit_sha})"


def _render_gated_lines(row: ReportRow) -> list[str]:
    """Render one row's GATED block: the gate that holds it, then its
    NEEDS-YOU four fields. Refuses any row whose derived section is not
    GATED, symmetrically with `_render_shipped_line`."""
    if row.section() != STATE_GATED:
        raise ValueError(
            f"{row.id}: raw_state {row.raw_state!r} resolves to {row.section()}, "
            "not GATED"
        )
    assert row.clears is not None  # guaranteed by ReportRow.__post_init__
    clears = row.clears
    return [
        f"- {row.id} — {row.title} — gate: {row.gate_kind}",
        f"    ask: {clears.ask} — effort: {clears.effort}",
        f"    unblocks: {clears.unblocks}",
        f"    default:  {clears.default}",
    ]


def _render_delivered_line(row: ReportRow) -> str:
    """Render one row's DELIVERED line (CT5): row id, what was delivered
    (`title`), and the session-stamp pointer. Refuses any row whose derived
    section is not DELIVERED, symmetrically with `_render_shipped_line` and
    `_render_gated_lines` — a MERGED or HELD/PARKED row can never render
    here, same as a DONE row can never render under SHIPPED or GATED."""
    if row.section() != STATE_DELIVERED:
        raise ValueError(
            f"{row.id}: raw_state {row.raw_state!r} resolves to {row.section()}, "
            "not DELIVERED"
        )
    return f"- {row.id} — {row.title} (stamp: {row.stamp_pointer})"


def render_shipped_gated_report(rows: Sequence[ReportRow]) -> str:
    """The close report's three named sections: `SHIPPED` (merged, with PR +
    commit), `GATED` (one line per held item, the gate that holds it, and
    exactly what clears it in NEEDS-YOU four-field shape), and `DELIVERED`
    (CT5 — one line per PR-less DONE row: row id, what was delivered, the
    session-stamp pointer).

    Zero rows renders all three sections explicitly as `(none)` rather than
    omitting them — an omitted section reads as "not computed"; an explicit
    empty section reads as "computed, and empty", which is the honest claim
    a close with nothing to report is actually making. The function name is
    unchanged from CQ6 (kept as the seam's public name; DELIVERED extends
    the same render, it does not replace it).
    """
    shipped = [r for r in rows if r.section() == STATE_SHIPPED]
    gated = [r for r in rows if r.section() == STATE_GATED]
    delivered = [r for r in rows if r.section() == STATE_DELIVERED]

    lines: list[str] = [f"SHIPPED ({len(shipped)})"]
    if shipped:
        lines.extend(_render_shipped_line(r) for r in shipped)
    else:
        lines.append("(none)")

    lines.append("")
    lines.append(f"GATED ({len(gated)})")
    if gated:
        for r in gated:
            lines.extend(_render_gated_lines(r))
    else:
        lines.append("(none)")

    lines.append("")
    lines.append(f"DELIVERED ({len(delivered)})")
    if delivered:
        lines.extend(_render_delivered_line(r) for r in delivered)
    else:
        lines.append("(none)")

    return "\n".join(lines) + "\n"


def summary_line(rows: Sequence[ReportRow]) -> str:
    """The one summary line a close emits, counting ALL THREE sections —
    `shipped n · gated m · delivered k` — so a held row is visible in the
    notification even though it never renders as done in either section's
    body, and a PR-less DONE cycle never reads as `shipped 0` with nothing
    else to show for it (CT5). Zero rows still renders
    `shipped 0 · gated 0 · delivered 0`, never a blank or omitted line."""
    shipped = sum(1 for r in rows if r.section() == STATE_SHIPPED)
    gated = sum(1 for r in rows if r.section() == STATE_GATED)
    delivered = sum(1 for r in rows if r.section() == STATE_DELIVERED)
    return f"shipped {shipped} · gated {gated} · delivered {delivered}"


def _string_field(
    d: Mapping[str, object], field_name: str, *, row_label: object, required: bool
) -> str | None:
    """Fetch `field_name` from `d`, requiring it to be a string when present.
    `null` and an absent key both mean "not provided": `required=True`
    raises (the field is mandatory), `required=False` returns `None` — the
    existing state-dependent checks downstream (`ReportRow.__post_init__`,
    `NeedsYouFields.__post_init__`) already treat an absent optional field as
    falsy, so `None` and an omitted key stay equivalent (D5). A PRESENT
    non-string value (a number, a bool, a list, an object) always raises
    here, regardless of `required`: every consumer of these fields either
    renders them as text or calls `.strip()` (`NeedsYouFields.__post_init__`),
    and a non-string value must fail loud at this JSON boundary rather than
    crash deep inside a render or a `.strip()` call (fix-forward #1, PR
    #350)."""
    value = d.get(field_name)
    if value is None:
        if required:
            raise ValueError(f"{row_label}: `{field_name}` is required")
        return None
    if not isinstance(value, str):
        raise ValueError(
            f"{row_label}: `{field_name}` must be a string, got "
            f"{type(value).__name__}"
        )
    return value


def _report_row_from_dict(d: Mapping[str, object]) -> ReportRow:
    """One JSON row object -> one `ReportRow`. Every field this module reads
    off the JSON object is validated as a string first (`_string_field`) —
    the fail-loud JSON boundary fix-forward #1 (PR #350) added, so a
    numeric/list/object-shaped field (a `stamp_pointer: 5`, a numeric `id`,
    a numeric NEEDS-YOU field) raises a one-line `ValueError` here instead of
    an `AttributeError` crashing inside `.strip()` or a render f-string.
    Beyond that, reuses `ReportRow`'s own `__post_init__` validation rather
    than re-checking anything else — a malformed row (unknown state,
    unregistered gate kind, a DONE row carrying a pr_url/commit_sha) raises
    the SAME `ValueError` a direct caller would get, so `report`'s CLI
    surfaces exactly the fail-loud behaviour the pure seam already has
    (D1)."""
    row_label = d.get("id", "?")

    row_id = _string_field(d, "id", row_label=row_label, required=True)
    title = _string_field(d, "title", row_label=row_id, required=True)
    raw_state = (
        _string_field(d, "raw_state", row_label=row_id, required=False) or ""
    )
    pr_url = _string_field(d, "pr_url", row_label=row_id, required=False)
    commit_sha = _string_field(d, "commit_sha", row_label=row_id, required=False)
    gate_kind = _string_field(d, "gate_kind", row_label=row_id, required=False)
    stamp_pointer = _string_field(
        d, "stamp_pointer", row_label=row_id, required=False
    )

    clears_raw = d.get("clears")
    clears: NeedsYouFields | None = None
    if clears_raw is not None:
        if not isinstance(clears_raw, Mapping):
            raise ValueError(f"{row_id}: `clears` must be an object")
        clears = NeedsYouFields(
            ask=_string_field(clears_raw, "ask", row_label=row_id, required=True),
            effort=_string_field(
                clears_raw, "effort", row_label=row_id, required=True
            ),
            unblocks=_string_field(
                clears_raw, "unblocks", row_label=row_id, required=True
            ),
            default=_string_field(
                clears_raw, "default", row_label=row_id, required=True
            ),
        )

    return ReportRow(
        id=row_id,
        title=title,
        raw_state=raw_state,
        pr_url=pr_url,
        commit_sha=commit_sha,
        gate_kind=gate_kind,
        clears=clears,
        stamp_pointer=stamp_pointer,
    )


def rows_from_json(text: str) -> list[ReportRow]:
    """Parse a JSON array of row objects into `ReportRow`s. Pure over the
    given text — no file read happens here; the CLI's `report` subcommand
    owns that I/O boundary, same division of labour as `_read_text`. Raises
    `ValueError` on invalid JSON, a non-list top level, a list item that is
    not itself a JSON object (fix-forward #1 — a bare `null`/number/string
    sitting in the array), or any row that fails `_report_row_from_dict` —
    never a partial result."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise ValueError("rows JSON must be a list of row objects")
    rows: list[ReportRow] = []
    for index, row in enumerate(data):
        if not isinstance(row, Mapping):
            raise ValueError(
                f"row {index}: expected an object, got {type(row).__name__}"
            )
        rows.append(_report_row_from_dict(row))
    return rows


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


_HARNESS_PATHS_MODULE = None
_SOT_CLAIM_RAIL_MODULE = None


def _origin_person_module():
    """Reuse the shared reader without reading cosmetic configuration on import."""
    import importlib.util
    import sys

    module = sys.modules.get("origin_person")
    if module is None:
        spec = importlib.util.spec_from_file_location(
            "origin_person", Path(__file__).resolve().parent.parent / "_lib" / "origin_person.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return module


def _sot_claim_rail_module():
    """Load the sibling rail by path so runpy callers need no sys.path setup."""
    global _SOT_CLAIM_RAIL_MODULE
    if _SOT_CLAIM_RAIL_MODULE is None:
        import importlib.util
        import sys

        spec = importlib.util.spec_from_file_location(
            "session_handoff_sot_claim_rail",
            Path(__file__).resolve().parent / "sot_claim_rail.py",
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _SOT_CLAIM_RAIL_MODULE = module
    return _SOT_CLAIM_RAIL_MODULE




def _harness_paths_module():
    """The sibling `harness_paths.py`, loaded by explicit path exactly once
    and cached (the CS2 D2 shape; lazily, so importing this module for its
    pure seams never touches the resolver). Caching matters here in a way it
    did not before this fix (fix-forward r2, F3):
    `harness_paths.resolve_paths(require_root=True)` can raise
    `harness_root.HarnessRootAbsent`, and a caller that wants to catch that
    class needs the SAME class object the raise site used — re-loading the
    module on every call (the pre-fix-forward shape) would `importlib`-load
    a fresh module, and therefore a fresh, unequal `HarnessRootAbsent`
    class, every time, so `except module.harness_root.HarnessRootAbsent`
    from a later call would never match an exception raised by an earlier
    one (F3).
    """
    global _HARNESS_PATHS_MODULE
    if _HARNESS_PATHS_MODULE is None:
        import importlib.util
        import sys

        spec = importlib.util.spec_from_file_location(
            "session_handoff_harness_paths", Path(__file__).resolve().parent / "harness_paths.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _HARNESS_PATHS_MODULE = module
    return _HARNESS_PATHS_MODULE


def _resolved_paths(*, require_root: bool = False) -> Mapping[str, Path]:
    """The sibling `harness_paths.py`'s resolved set — the ONE place this
    CLI learns any root-scoped path from — ADR 0020's and the root's own.

    With no root named anywhere the resolver raises
    `harness_root.HarnessRootAbsent`; a cwd checkout is adopted only when it
    carries the root marker and matches the config's `git_guard` pin
    (matching `origin` host/owner/repo identity); any other checkout is
    refused, never guessed. `require_root=True` is passed through and changes
    nothing; both CLI callers still pass it.
    """
    return _harness_paths_module().resolve_paths(require_root=require_root)


def _default_adr_path() -> str | None:
    """ADR 0020's path when `--adr-source` is omitted: `config.json`'s
    `autonomy_adr` joined onto `harness_root`'s `decisions` subkey (CS4, D1),
    resolved through `_resolved_paths`. An explicit `--adr-source` /
    `--adr-source-text` still wins. Returns None when the key is unset.
    Raises `HarnessRootAbsent` when no root is named (there is no default);
    the CLI carries that fix into the STOP reason rather than UNREADABLE.
    """
    resolved = _resolved_paths(require_root=True).get("autonomy_adr")
    return str(resolved) if resolved is not None else None


def root_identities_for(root: str | Path) -> tuple[str, ...]:
    """The push identities (`host/owner/repo`, normalised the way
    `git-guard.sh` normalises them) for `root`'s `origin` push remote(s) —
    the ONE subprocess BOTH this module's own CLI (`guard-pin`, `push-gate`)
    and `chart-wave/triage_wave.py`'s `default_commit_gate` call, so the pin
    a headless push needs is derived identically everywhere `push_gate` is
    reached rather than re-implemented at a second call site (F1, fix-
    forward r2 — `default_commit_gate` called `push_gate` without ever
    deriving this, so the third bar it added could never clear). A
    read-only `git -C <root> remote get-url --push --all origin` (every
    pushurl, since git pushes to all of them and the guard checks all of
    them). Any failure — not a git repo, no `origin`, a url the guard would
    not recognise — returns `()`, which `push_gate` treats as "cannot be
    checked" and stops on. Pure with respect to `root`: the caller supplies
    an already-resolved root, this function never resolves one itself.
    """
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "remote", "get-url", "--push", "--all", PUSH_REMOTE],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ()
    if proc.returncode != 0:
        return ()
    identities: list[str] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        identity = normalize_push_url(line.strip())
        if identity is None:
            return ()
        identities.append(identity)
    return tuple(dict.fromkeys(identities))


def _root_remote_identities(*, require_root: bool = False) -> tuple[str, ...]:
    """This CLI's own root: resolved through `_resolved_paths`, then handed
    to `root_identities_for`. `HarnessRootAbsent` propagates to the caller
    (there is no default root) — `guard-pin`
    and `push-gate` both pass it, and both catch the exception once at the CLI
    boundary (the same shape `harness_paths.py --require-root` already uses).
    A root that DOES resolve but has no usable remote still returns `()`
    (unchanged) — that is a different, softer failure the gate's own
    "could not be resolved" blocker already names.
    """
    root = _resolved_paths(require_root=require_root).get("harness_root")
    if root is None:
        return ()
    return root_identities_for(root)


#: A body chapter of the split skill: `references/NN-<slug>.md`, NN two digits.
#: The table of contents (`SKILL.md`) is read first, then the chapters in name
#: order — `00-`…`04-` before the flow, `10-`…`31-` the steps, `90-`…`93-` the
#: appendices — which is the reading order the split fixed (2026-09-21).
BODY_CHAPTER_GLOB = "[0-9][0-9]-*.md"


def read_skill_corpus(path: str) -> "str | None":
    """The lint's input: one skill's prose as ONE text.

    A directory is read as `SKILL.md` + `references/NN-*.md` in name order,
    joined with a newline; a file is read as itself. Returns None when any
    part cannot be read OR when the directory has no chapters at all, so a
    half-read corpus — including a table of contents with nothing behind it —
    can never lint PASS."""
    p = Path(path)
    if not p.is_dir():
        return _read_text(str(p))
    chapters = sorted((p / "references").glob(BODY_CHAPTER_GLOB))
    if not chapters:
        return None
    parts = []
    for f in [p / "SKILL.md", *chapters]:
        t = _read_text(str(f))
        if t is None:
            return None
        parts.append(t)
    return "\n".join(parts)


def _read_text(path: str | None) -> str | None:
    """The module's ONE I/O boundary, at the CLI only. Returns None on any read
    failure so the gate above stays fail-closed instead of crashing."""
    if not path:
        return None
    try:
        return Path(path).expanduser().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def commit_close(
    stamp: Path, scratch: Path, transcript: Path | None,
    repo: Path, message_file: Path,
) -> int:
    """Check the close and re-read denials directly before committing staged files."""
    import close_records_rail as rail

    if transcript is None:
        print("FAIL: live transcript is required for a headless commit")
        return 1
    try:
        stamp_path = stamp.resolve().relative_to(repo.resolve())
    except ValueError:
        print(f"FAIL: close stamp {stamp} is outside repository {repo}")
        return 1
    staged = subprocess.run(
        ["git", "-C", str(repo), "show", f":{stamp_path.as_posix()}"],
        capture_output=True, check=False,
    )
    if staged.returncode:
        print(f"FAIL: close stamp {stamp} is not staged in {repo}")
        return 1
    try:
        stamp_text = staged.stdout.decode("utf-8")
    except UnicodeError as exc:
        print(f"FAIL: cannot decode staged close stamp {stamp}: {exc}")
        return 1
    match = re.search(r"(?:^|/)close-(\d+)(?:\.[^/]*)?$", str(stamp))
    session_number = int(match.group(1)) if match else None
    passed, messages = rail.check_close_records_rail(
        stamp_text, scratch, session_number=session_number,
        transcript=transcript, headless=True,
    )
    if not passed:
        print("\n".join(messages))
        return 1
    body = rail.extract_stamp_body(stamp_text, session_number)
    reasons = rail.check_permission_denials(body, scratch, transcript, headless=True)
    if reasons:
        print("\n".join(reasons))
        return 1
    return subprocess.run(
        ["git", "-C", str(repo), "commit", "-F", str(message_file)],
        check=False,
    ).returncode


def _main(argv: list[str] | None = None) -> int:
    """CLI, wired the same way as `origin_write_rail.py`'s siblings.

      sites                 print the seven-site resolution table
      lint <SKILL.md>       PASS/FAIL the registry against the live file
      detect                print the context verdict for an env
      push-gate             print the push verdict (exit 2 when it stops)
      guard-pin             print the harness root's push identity as ONE
                             comma-joined line (F2, fix-forward r2 — a
                             multi-pushurl origin is a comma list, the exact
                             shape `export GIT_GUARD_ALLOW_PUSH_REPOS=$(…
                             guard-pin)` needs) — the value
                             GIT_GUARD_ALLOW_PUSH_REPOS must carry for a
                             headless push against this root (exit 2 when
                             no root is named, or when the root's remote
                             cannot be resolved)
      report [rows.json]    render the SHIPPED/GATED/DELIVERED close report
                             (CQ6, extended by CT5) — reads a JSON array of
                             rows from the given path, or from stdin when
                             the path is omitted or `-`; `--summary-line`
                             prints ONLY the `shipped n · gated m ·
                             delivered k` summary line instead of the block.
      close                 headless close: refuse when the SoT file is
                             absent; the explicit
                             --report-only-if-sot-absent degraded mode writes
                             a printout instead (no stamp, no mirror, no
                             continuation).

    `push-gate` exits 2 rather than 1 on a stop, so a wrapper can tell "the
    gate stopped me" from "the tool failed" — a stop is a correct, expected
    outcome today, not an error. `report` exits 1 on a malformed row (bad
    JSON, an unknown/missing state, an unregistered gate kind, an
    incomplete `clears`) with a one-line `FAIL: <reason>` — the same
    fail-loud `ValueError` the pure seam already raises, surfaced at the
    documented headless-close entry point instead of staying reachable only
    by Python import (review finding F1, PR #330).
    """
    import argparse
    import os
    import sys

    parser = argparse.ArgumentParser(
        prog="headless_close.py",
        description=(
            "Headless-close mode (BX8): context detection, the seven "
            "elicitation sites' default arms, and the push-step "
            "stop-and-report gate. See this module's docstring and SKILL.md "
            "§ Headless-close mode for the normative rules."
        ),
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sites", help="print the seven-site resolution table")
    p_envelope = sub.add_parser(
        "envelope-plan", help="print the scratch report path and close stamp no-ops"
    )
    p_envelope.add_argument("--date", required=True)
    p_envelope.add_argument("--sot-stem", required=True)
    p_envelope.add_argument("--session", type=int, required=True)
    sub.add_parser(
        "guard-pin",
        help=(
            "print the harness root's origin push identity (host/owner/repo), "
            "the value GIT_GUARD_ALLOW_PUSH_REPOS must carry"
        ),
    )
    p_close = sub.add_parser(
        "close",
        help="refuse when the live root has no SoT; optional degraded printout",
        description=(
            "refuse when the live root has no SoT; "
            "--report-only-if-sot-absent writes a degraded printout"
        ),
    )
    p_close.add_argument(
        "--report-only-if-sot-absent",
        action="store_true",
        help="write the printout report instead of refusing when the SoT is absent",
    )
    p_close.add_argument(
        "--report-dir",
        default=None,
        help="directory for the printout report (default: config report_dir)",
    )


    p_lint = sub.add_parser("lint", help="check the registry against SKILL.md")
    p_lint.add_argument(
        "skill_md",
        help=(
            "the skill DIRECTORY (SKILL.md + references/NN-*.md, read in order) "
            "or one markdown file"
        ),
    )

    p_report = sub.add_parser(
        "report",
        help=(
            "render the SHIPPED/GATED/DELIVERED close report (CQ6, extended "
            "by CT5) from a JSON rows file or stdin"
        ),
    )
    p_report.add_argument(
        "rows_json",
        nargs="?",
        default=None,
        help=(
            "path to a JSON array of row objects (ReportRow/NeedsYouFields "
            "fields); reads stdin when omitted or '-'"
        ),
    )

    p_commit = sub.add_parser(
        "commit", help="re-check close records and commit already staged files"
    )
    for name in ("stamp", "scratch", "repo", "message-file"):
        p_commit.add_argument(f"--{name}", type=Path, required=True)
    p_commit.add_argument("--transcript", type=Path, required=True)
    p_report.add_argument(
        "--summary-line",
        action="store_true",
        help=(
            "print ONLY the `shipped n · gated m · delivered k` summary "
            "line, not the block"
        ),
    )

    for name, helptext in (
        ("detect", "print the context verdict"),
        ("push-gate", "print the push-step verdict"),
    ):
        p = sub.add_parser(name, help=helptext)
        p.add_argument(
            "--env-json",
            default=None,
            help="JSON object to use as the environment (default: os.environ)",
        )
        if name == "push-gate":
            p.add_argument("--guard-source", default=None, help="path to git-guard.sh")
            p.add_argument("--guard-source-text", default=None)
            p.add_argument(
                "--adr-source",
                default=None,
                help=(
                    "path to ADR 0020 (default: config.json's `autonomy_adr`, "
                    "resolved through harness_root — see harness_paths.py)"
                ),
            )
            p.add_argument("--adr-source-text", default=None)
            p.add_argument("--diff-path", default=None)
            p.add_argument(
                "--pin-scope",
                default=None,
                help=(
                    "the GIT_GUARD_ALLOW_PUSH_REPOS value to check (default: "
                    "that variable in the same environment the context is "
                    "detected from)"
                ),
            )
            p.add_argument(
                "--sot-repo",
                default=None,
                help="SoT repository whose write is about to be claimed",
            )
            p.add_argument(
                "--session",
                default=None,
                help="session id used by sot_checkpoint.py",
            )
            p.add_argument(
                "--remote",
                default="origin",
                help="checkpoint remote (default: origin)",
            )

    args = parser.parse_args(argv)

    if args.cmd in {"detect", "push-gate", "envelope-plan"}:
        try:
            prefixes = terminal_markers.effective_prefixes()
        except terminal_markers.TerminalMarkersError as exc:
            print(exc, file=sys.stderr)
            return 2

    if args.cmd == "envelope-plan":
        plan = envelope_close_plan(
            os.environ, args.date, args.sot_stem, args.session, prefixes=prefixes
        )
        if plan is None:
            print("headless_close: envelope context required", file=sys.stderr)
            return 2
        print("\n".join(plan.stamp_lines))
        return 0

    if args.cmd == "commit":
        return commit_close(
            args.stamp, args.scratch, args.transcript, args.repo, args.message_file
        )

    if args.cmd == "sites":
        person, refusal = _origin_person_module().read_origin_person()
        if refusal is not None:
            person = "the owner"
        for site in SITES:
            print(f"headless-default: {site.id} {site.name} → {site.arm}")
            print(f"    kind: {site.kind}")
            print(f"    basis: {site.basis.format(person=person)}")
        return 0

    if args.cmd == "lint":
        text = read_skill_corpus(args.skill_md)
        if text is None:
            print(f"FAIL\n  could not read {args.skill_md}")
            return 1
        passed, violations = check_site_registry(text)
        print("PASS" if passed else "FAIL")
        for v in violations:
            print(f"  {v}")
        return 0 if passed else 1

    if args.cmd == "guard-pin":
        try:
            identities = _root_remote_identities(require_root=True)
        except _harness_paths_module().harness_root.HarnessRootAbsent as exc:
            print(f"guard-pin: {exc}", file=sys.stderr)
            return 2
        if not identities:
            print(
                f"guard-pin: the harness root's {PUSH_REMOTE} push remote could "
                f"not be resolved to a {APPROVED_PUSH_HOSTS[0]} owner/repo",
                file=sys.stderr,
            )
            return 2
        # F2: ONE comma-joined line, not one identity per line — the pin a
        # multi-pushurl origin needs is itself a comma list, and a wrapper's
        # `export GIT_GUARD_ALLOW_PUSH_REPOS="$(… guard-pin)"` can only ever
        # capture stdout as a single value.
        print(",".join(identities))
        return 0

    if args.cmd == "report":
        if args.rows_json and args.rows_json != "-":
            text = _read_text(args.rows_json)
            if text is None:
                print(f"FAIL: could not read {args.rows_json}")
                return 1
        else:
            text = sys.stdin.read()
        try:
            rows = rows_from_json(text)
        except ValueError as exc:
            print(f"FAIL: {exc}")
            return 1
        if args.summary_line:
            print(summary_line(rows))
        else:
            print(render_shipped_gated_report(rows), end="")
        return 0
    if args.cmd == "close":
        hp = _harness_paths_module()
        try:
            resolved = hp.resolve_paths(require_root=True)
        except hp.harness_root.HarnessRootAbsent as exc:
            print(f"headless_close: {exc}", file=sys.stderr)
            return 2
        sot = resolved.get("sot_path")
        if sot is None or not Path(sot).is_file():
            if not args.report_only_if_sot_absent:
                sot_display = str(sot) if sot is not None else "(unset)"
                print(f"headless_close_sot_absent: {sot_display}", file=sys.stderr)
                return 3
            return hp._printout(
                resolved,
                config_path_or_dict=None,
                report_dir=args.report_dir,
            )
        print(
            f"not a printout: SoT present at {sot} — "
            "the close runs through session-handoff --write",
            file=sys.stderr,
        )
        return 3


    env = json.loads(args.env_json) if args.env_json else dict(os.environ)
    verdict = detect_context(env, prefixes)

    if args.cmd == "detect":
        print(f"context: {verdict.context} (signals: {format_signals(verdict)})")
        return 0

    # F3 (fix-forward r2): the root-identity derivation refuses an unnamed
    # root — a cwd checkout is adopted only when it carries the root marker
    # and matches the config's `git_guard` pin; any other unnamed root is
    # refused rather than guessed —
    # but `push_gate`'s own blocker composition is what still reports the
    # outcome: an absent root degrades to `root_identities = ()`, EXACTLY the
    # value an absent remote already produced, so it joins the gate's
    # existing "could not be resolved" blocker alongside whatever else the
    # BX10/ADR bars find,
    # rather than a second, differently-shaped refusal short-circuiting the
    # whole command before those are even read. `guard-pin`'s ENTIRE job is
    # this identity, so IT surfaces `HarnessRootAbsent` as its own refusal
    # (exit 2, stderr, nothing on stdout) — see that branch above. Only the
    # headless path ever consults root_identities (push_gate's own contract,
    # unchanged); interactive stays exactly as free of this as before.
    root_identities: tuple[str, ...] = ()
    if verdict.context == CONTEXT_HEADLESS:
        try:
            root_identities = _root_remote_identities(require_root=True)
        except _harness_paths_module().harness_root.HarnessRootAbsent:
            root_identities = ()

    guard = (
        args.guard_source_text
        if args.guard_source_text is not None
        else _read_text(args.guard_source)
    )
    root_absent_fix: str | None = None
    try:
        default_adr = (
            None
            if args.adr_source is not None or args.adr_source_text is not None
            else _default_adr_path()
        )
    except _harness_paths_module().harness_root.HarnessRootAbsent:
        default_adr = None
        root_absent_fix = (
            "no harness root named: set HARNESS_ROOT=<path> or config harness_root.root"
        )
    adr = (
        args.adr_source_text
        if args.adr_source_text is not None
        else _read_text(args.adr_source or default_adr)
    )
    pin_scope = args.pin_scope if args.pin_scope is not None else env.get(BX10_EXCEPTION_TOKEN)
    v = push_gate(
        context=verdict.context,
        guard_source=guard,
        adr_source=adr,
        diff_path=args.diff_path,
        pin_scope=pin_scope,
        root_identities=root_identities,
        sot_repo=args.sot_repo,
        session=args.session,
        checkpoint_remote=args.remote,
    )
    reason = v.reason
    if root_absent_fix and verdict.context == CONTEXT_HEADLESS:
        unread = f"{ADR_AMENDMENT_NAME} reads STATUS: UNREADABLE, not RATIFIED"
        if unread in reason:
            reason = reason.replace(unread, root_absent_fix)
        elif root_absent_fix not in reason:
            reason = root_absent_fix + "; " + reason
    if v.claim_refusal is not None:
        sys.stderr.write(f"{v.claim_refusal}\n")
        return 2
    print(f"push: {v.action} — {reason}")
    return 2 if v.action == PUSH_STOP_AND_REPORT else 0


if __name__ == "__main__":
    raise SystemExit(_main())
