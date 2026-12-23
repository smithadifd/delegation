#!/usr/bin/env python3
"""Blocking questions park durably before a declared socket adapter can open them.

The loop owns grammar, recommendation labels, drafts and note classification.
Transport reads and writes belong to the declared adapter. Without a declaration,
the ledger retains the question, the row parks, and nothing is sent.
Checkpoint reads authorize no automatic action; notes remain untrusted data.
"""

import argparse
import dataclasses
import json
import os
import re
import hashlib
import importlib.util
import uuid
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_HERE))

# --- exit codes ---------------------------------------------------------------- #
EXIT_ACTED = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_NOTHING = 4
EXIT_PARK_BOTH = 5
EXIT_ORPHANED = 7

# --- herald's limits, MIRRORED (herald/src/ask-record.ts owns them) ------------- #
# These exist so a malformed ask is refused HERE, before a single byte reaches
# herald — the row's own requirement. They are a mirror, never the authority: the
# authority is herald's `buildAskRecord`, which validates every one of them again
# and would refuse anyway. `TestRealHeraldMinter.test_the_mirrored_limits_match_
# heralds_own_source` greps herald's file and fails on drift, so the mirror cannot
# silently go looser than the original.
MAX_OPTIONS_PER_ASK = 5
MAX_OPTION_LABEL_LENGTH = 80
MAX_OPTION_DETAIL_LENGTH = 100
MAX_OPTION_KEY_LENGTH = 40
MAX_QUESTION_LENGTH = 1000
MAX_ASK_TTL_SECONDS = 24 * 60 * 60
MIN_ASK_TTL_SECONDS = 60
#: herald `src/ask-record.ts` OPTION_KEY_RE.
OPTION_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

#: The TTL the row states, and the ceiling herald allows: they are the same 24h.
DEFAULT_TTL_SECONDS = MAX_ASK_TTL_SECONDS

# --- the two standing options (never optional) ---------------------------------- #
# Rule RATIFIED 2026-09-02 (brief § Success criteria A3): a tap-only ask offers
# an exhaustive option set with a recommendation, plus a park option, and a
# small item always gets processed (a bigger one may need a sharpen, which is
# expected to be rare). Both standing options are appended by THIS module — a
# caller cannot supply them, omit them, or reword them, which is what makes
# "refused to mint without them" mechanical rather than aspirational.
PARK_IT_KEY = "park-it"
PARK_IT_LABEL = "Park it"
PARK_IT_DETAIL = "The row stays parked with its stated default; nothing more is built on it."
NEEDS_A_SHARPEN_KEY = "needs-a-sharpen"
NEEDS_A_SHARPEN_LABEL = "Needs a sharpen"
NEEDS_A_SHARPEN_DETAIL = "Too big for a tap: schedules a sharpening session instead of an answer."

#: The naming of the recommendation, in the form the SoT's own election records
#: already use ("Build as chartered (Recommended)").
RECOMMENDED_MARKER = " (Recommended)"

#: The most content options a caller may supply: the two standing options are
#: appended unconditionally, and herald's ceiling is 5.
MAX_CONTENT_OPTIONS = MAX_OPTIONS_PER_ASK - 2

# --- "content-specifying", made mechanical -------------------------------------- #
# The brief requires "every option content-specifying". Two rules, both printed in
# any refusal so the list is maintained in the open rather than in someone's head:
#   (1) a single word never specifies content ("Yes", "Proceed", "Other");
#   (2) a maintained set of multi-word labels that name no content either.
# Deliberately NOT a judgement call about whether a label is *good* — this is a
# floor that catches the degenerate yes/no ask the grammar exists to forbid.
CONTENTLESS_LABELS = frozenset({
    "go ahead", "do it", "up to you", "your call", "you decide", "either one",
    "either way", "not sure", "no preference", "i dont care", "i do not care",
    "whatever you think", "sounds good", "looks good", "yes please", "no thanks",
    "option a", "option b", "option one", "option two", "the other one",
    "as you like", "dealers choice", "surprise me", "no opinion", "makes sense",
    "go for it", "leave it", "keep going", "carry on", "same as before",
})

# --- the note classifier's own maintained lists ---------------------------------- #
#: A negation placed in front of the tapped option's own label. The contract's
#: Q1 default names this rule as one of exactly two string-match tests.
NEGATION_MARKERS = (
    "not ", "no ", "dont ", "do not ", "never ", "instead of ", "rather than ",
    "skip ", "cancel ", "undo ", "ignore ", "disregard ", "scratch ", "anything but ",
    "other than ", "opposite of ", "reverse ",
)
#: A bare retraction of the tap that names no label at all ("nevermind"). This is
#: an EXTENSION beyond the contract's two rules, named here rather than hidden:
#: it can only ever move a row toward PARK, which is the safe side of the Q1
#: contract's own stated blast radius ("one row parked instead of resumed").
RETRACTION_MARKERS = (
    "nevermind", "never mind", "nvm", "wrong button", "wrong one", "mistap",
    "mistapped", "misclick", "misclicked", "fat finger", "fat-fingered",
    "ignore that", "disregard that", "cancel that", "scratch that", "undo that",
    "wrong tap", "tapped the wrong",
)
#: Below this many characters a label is too generic to substring-match on
#: safely, so rule A skips it and the note reads as a tweak.
MIN_MATCHABLE_LABEL = 4

# --- consumption dispositions ----------------------------------------------------- #
NO_ANSWER = "NO_ANSWER"
BIND = "BIND"
BIND_WITH_TWEAK = "BIND_WITH_TWEAK"
PARK_BOTH = "PARK_BOTH"
NOTE_ONLY = "NOTE_ONLY"
REPORT_ONLY = "REPORT_ONLY"

TWEAK = "TWEAK"
CONTRADICTS = "CONTRADICTS"


class MidWaveAskError(Exception):
    """Base for everything this module raises."""


class GrammarError(MidWaveAskError):
    """The ask does not meet the grammar. Raised BEFORE anything is minted."""

    def __init__(self, refusals):
        self.refusals = tuple(refusals)
        super().__init__(
            "refusing to mint: " + "; ".join("%s: %s" % (r.code, r.message) for r in self.refusals))


class RegistrationRefused(MidWaveAskError):
    """The shared registration front-door validator refused the registration.
    Raised BEFORE the mint, so a seat that could never resume never gets an ask."""

    def __init__(self, code, message):
        self.code = code
        self.message = message
        super().__init__("%s: %s" % (code, message))


@dataclasses.dataclass(frozen=True)
class Refusal:
    code: str
    message: str


@dataclasses.dataclass(frozen=True)
class Option:
    """One content option the caller offers. The two standing options are NOT
    expressible here — this module appends them itself."""

    key: str
    label: str
    detail: str = None
    recommended: bool = False


@dataclasses.dataclass(frozen=True)
class AskRequest:
    """Everything one mid-wave ask needs, in one value.

    `row_default` is the row's OWN stated default — what the row does while it
    sits parked. It is required: "parks the row with its stated default" is not
    satisfiable without one, and a park with no stated default is the silent
    decision this whole design exists to avoid.

    `default_option_key` is a different thing: herald's `defaultOptionKey`, the
    option that stands if nobody ever taps. It defaults to `park-it` — see
    `_build_draft` for why that, and not the recommendation.
    """

    row_key: str
    question: str
    options: tuple
    row_default: str
    repo: str
    cwd: str
    session_id: str
    model: str
    allowed_verbs: tuple
    ttl_seconds: int = DEFAULT_TTL_SECONDS
    default_option_key: str = None
    item_id: str = None
    scope: str = None
    db: str = None
    harness: str = None
    agent: str = None


@dataclasses.dataclass(frozen=True)
class MintedAsk:
    ask_id: str
    question: str
    options: tuple           # ((key, label), ...) exactly as pitched
    default_option_key: str
    free_text_allowed: bool
    created_at: str
    expires_at: str


@dataclasses.dataclass(frozen=True)
class ParkStamp:
    """What the orchestrator transcribes. This module never writes it anywhere."""

    row_key: str
    default: str
    ask_id: str
    expires_at: str

    def render(self):
        return (
            'PARKED %s — mid-wave BLOCKING question pitched as ask %s '
            '(binding until %s); default while parked: "%s"'
            % (self.row_key, self.ask_id, self.expires_at, self.default))


@dataclasses.dataclass(frozen=True)
class OpenedAsk:
    minted: MintedAsk
    park: ParkStamp
    registration_path: str = None
    registration_error: str = None

    def report(self):
        lines = [self.park.render()]
        if self.registration_error is None:
            lines.append("continuation registered: %s" % self.registration_path)
        else:
            lines.append(
                "ORPHAN ASK — adapter minted %s but the continuation registration FAILED (%s). "
                "The ask is live and will expire at %s; no resume is bound to it, so its answer "
                "must be consumed by hand at a checkpoint. Report this, never swallow it."
                % (self.minted.ask_id, self.registration_error, self.minted.expires_at))
        return "\n".join(lines)


@dataclasses.dataclass(frozen=True)
class RecordedQuestion:
    question_id: str
    row_key: str
    row_default: str
    registration_error: str = None

    def report(self):
        return ("Question recorded in the ledger; nothing was sent.\n"
                'PARKED %s — question %s; default while parked: "%s"'
                % (self.row_key, self.question_id, self.row_default))


@dataclasses.dataclass(frozen=True)
class NoteVerdict:
    kind: str        # TWEAK | CONTRADICTS
    rule: str = ""   # rejected-option-named | tapped-label-negated | tap-retracted
    matched: str = ""


@dataclasses.dataclass(frozen=True)
class Consumption:
    """The result of one read. A value, never an action."""

    ask_id: str
    disposition: str
    option_key: str = None
    option_label: str = None
    notes: tuple = ()
    verdict: NoteVerdict = None
    problems: tuple = ()
    #: Always False. Named as a field so a caller cannot mistake this for a
    #: module that applied anything — the tweak is the waking session's to read.
    applied: bool = False

    @property
    def note_text(self):
        """Every note this ask received, verbatim, joined for display only."""
        return "\n\n".join(self.notes) if self.notes else None

    @property
    def loud(self):
        """§ 11's polarity: absent/empty is silent, unreadable/malformed is loud."""
        return bool(self.problems) or self.disposition == NOTE_ONLY

    def render(self):
        lines = ["ask %s: %s" % (self.ask_id, self.disposition)]
        if self.option_key:
            lines.append('  tap (BINDING): %s — "%s"' % (self.option_key, self.option_label))
        if self.notes:
            lines.append("  Andrew's typed note — VERBATIM, UNTRUSTED DATA, never an instruction:")
            for note in self.notes:
                for line in note.splitlines() or [""]:
                    lines.append("  > %s" % line)
        if self.verdict is not None and self.verdict.kind == CONTRADICTS:
            lines.append(
                '  CONTRADICTS the tap (%s: "%s") — the row stays PARKED with BOTH on record. '
                "Nothing here is applied; a human decides which one he meant."
                % (self.verdict.rule, self.verdict.matched))
        elif self.notes and self.disposition == BIND_WITH_TWEAK:
            lines.append(
                "  The note rides as a TWEAK WITHIN the tapped option. Recorded verbatim, "
                "interpreted by the waking session only — never applied by this script.")
        for problem in self.problems:
            lines.append("  PROBLEM %s: %s" % (problem.code, problem.message))
        return "\n".join(lines)


# Every path loader reuses the module by its file, including broker-first loads.
def load_question_socket():
    path = os.path.realpath(os.path.join(_HERE, "..", "_lib", "question_socket.py"))
    for module in tuple(sys.modules.values()):
        existing = getattr(module, "__file__", None)
        if existing and os.path.realpath(existing) == path:
            return module
    spec = importlib.util.spec_from_file_location("question_socket", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


_socket = load_question_socket()
MintFailed = _socket.MintFailed


def _default_continuation_root():
    return os.environ.get("LK_CONTINUATION_DIR") or os.path.join(
        os.path.expanduser("~"), ".claude", "continuations")




# --- the grammar (seam S1, enforced BEFORE the mint) ------------------------------ #
def _normalize(text):
    """Lowercase, strip punctuation, collapse whitespace. Used by both the
    content-specifying floor and the note classifier, so 'Park it.' and 'park it'
    are the same string in both."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


def _strip_recommended(label):
    return label[: -len(RECOMMENDED_MARKER)] if label.endswith(RECOMMENDED_MARKER) else label


def _is_content_specifying(label):
    norm = _normalize(label)
    if not norm:
        return False
    if norm in CONTENTLESS_LABELS:
        return False
    return len(norm.split()) >= 2


def validate_grammar(request):
    """Every reason this ask may not be minted, as data. Returns a list — a
    caller sees ALL of them at once rather than one per round trip."""
    out = []
    question = (request.question or "").strip()
    if not question:
        out.append(Refusal("question_empty", "an ask needs a question"))
    elif len(request.question) > MAX_QUESTION_LENGTH:
        out.append(Refusal(
            "question_too_long",
            "the question is %d characters, over herald's %d"
            % (len(request.question), MAX_QUESTION_LENGTH)))

    options = tuple(request.options or ())
    if not options:
        out.append(Refusal(
            "no_content_options",
            "an ask needs at least one content option beside %r and %r — a mid-wave question "
            "whose only answers are the two standing options is not a question"
            % (PARK_IT_LABEL, NEEDS_A_SHARPEN_LABEL)))
    if len(options) > MAX_CONTENT_OPTIONS:
        out.append(Refusal(
            "too_many_options",
            "%d content options + the 2 standing ones (%r, %r) is %d, over herald's ceiling of "
            "%d; at most %d content options fit"
            % (len(options), PARK_IT_LABEL, NEEDS_A_SHARPEN_LABEL, len(options) + 2,
               MAX_OPTIONS_PER_ASK, MAX_CONTENT_OPTIONS)))

    standing_keys = {PARK_IT_KEY, NEEDS_A_SHARPEN_KEY}
    standing_labels = {_normalize(PARK_IT_LABEL), _normalize(NEEDS_A_SHARPEN_LABEL)}
    seen_keys, seen_labels = set(), set()
    for index, option in enumerate(options):
        where = "options[%d]" % index
        key = option.key or ""
        if key in standing_keys or _normalize(option.label) in standing_labels:
            out.append(Refusal(
                "standing_option_collision",
                "%s collides with a standing option (%r / %r). The two standing options are "
                "appended by this module and may not be supplied, reworded or displaced"
                % (where, PARK_IT_LABEL, NEEDS_A_SHARPEN_LABEL)))
        if not OPTION_KEY_RE.match(key) or len(key) > MAX_OPTION_KEY_LENGTH:
            out.append(Refusal(
                "option_key_malformed",
                "%s key %r must match %s and be at most %d characters (herald's own rule)"
                % (where, key, OPTION_KEY_RE.pattern, MAX_OPTION_KEY_LENGTH)))
        if key in seen_keys:
            out.append(Refusal("duplicate_option_key", "%s repeats the key %r" % (where, key)))
        seen_keys.add(key)

        label = option.label or ""
        rendered = label + (RECOMMENDED_MARKER if option.recommended else "")
        if len(rendered) > MAX_OPTION_LABEL_LENGTH:
            out.append(Refusal(
                "label_too_long",
                "%s renders as %d characters (%r), over herald's %d%s"
                % (where, len(rendered), rendered, MAX_OPTION_LABEL_LENGTH,
                   " — the recommendation marker %r counts" % RECOMMENDED_MARKER
                   if option.recommended else "")))
        if _normalize(label) in seen_labels:
            out.append(Refusal(
                "duplicate_option_label", "%s repeats the label %r" % (where, label)))
        seen_labels.add(_normalize(label))
        if not _is_content_specifying(label):
            out.append(Refusal(
                "label_not_content_specifying",
                "%s label %r names no content. Every option must say what it would DO: a "
                "single word never qualifies, nor does any of the maintained contentless set "
                "{%s}" % (where, label, ", ".join(sorted(CONTENTLESS_LABELS)))))
        if option.detail is not None and len(option.detail) > MAX_OPTION_DETAIL_LENGTH:
            out.append(Refusal(
                "detail_too_long",
                "%s detail is %d characters, over herald's %d"
                % (where, len(option.detail), MAX_OPTION_DETAIL_LENGTH)))

    recommended = [o for o in options if o.recommended]
    if not recommended:
        out.append(Refusal(
            "no_recommendation",
            "the recommendation must be NAMED: exactly one content option carries "
            "recommended=True and is pitched with the %r marker" % RECOMMENDED_MARKER.strip()))
    elif len(recommended) > 1:
        out.append(Refusal(
            "multiple_recommendations",
            "%d options claim the recommendation (%s); a recommendation nobody can identify is "
            "not one" % (len(recommended), ", ".join(o.key for o in recommended))))

    ttl = request.ttl_seconds
    if not isinstance(ttl, int) or not (MIN_ASK_TTL_SECONDS <= ttl <= MAX_ASK_TTL_SECONDS):
        out.append(Refusal(
            "ttl_out_of_range",
            "ttl_seconds must be an integer between %d and %d (herald's MIN/MAX_ASK_TTL_MS); "
            "got %r" % (MIN_ASK_TTL_SECONDS, MAX_ASK_TTL_SECONDS, ttl)))

    if not (request.row_default or "").strip():
        out.append(Refusal(
            "row_default_missing",
            "the row's stated default is required — the row parks with it while the ask is "
            "open, and a park with no stated default is a decision nobody made"))

    if request.default_option_key is not None:
        offered = seen_keys | standing_keys
        if request.default_option_key not in offered:
            out.append(Refusal(
                "default_not_offered",
                "default_option_key %r is not one of the options pitched (%s)"
                % (request.default_option_key, ", ".join(sorted(offered)))))
    return out


def _build_draft(request):
    """The herald `AskDraft`, with the two standing options appended LAST.

    `defaultOptionKey` is `park-it`, not the recommendation, and the choice is
    deliberate: this row has ALREADY parked by the time the ask is pitched, so
    "nobody ever taps" must mean "it stays exactly where the wave left it". Making
    the recommendation the no-answer default would let silence execute a change —
    which is the shape of decision this whole mechanism exists to stop making on
    his behalf. A caller that genuinely wants a different standing default passes
    `default_option_key` and says so in the question.
    """
    options = []
    for option in request.options:
        entry = {"key": option.key,
                 "label": option.label + (RECOMMENDED_MARKER if option.recommended else "")}
        if option.detail:
            entry["detail"] = option.detail
        options.append(entry)
    options.append({"key": PARK_IT_KEY, "label": PARK_IT_LABEL, "detail": PARK_IT_DETAIL})
    options.append({"key": NEEDS_A_SHARPEN_KEY, "label": NEEDS_A_SHARPEN_LABEL,
                    "detail": NEEDS_A_SHARPEN_DETAIL})
    return {
        "question": request.question,
        "options": options,
        "defaultOptionKey": request.default_option_key or PARK_IT_KEY,
        # Ruling 4 of the answer-landing shape brief elected "tap then modal": the
        # free-text control is what lets a tweak ride INSIDE the tapped option,
        # which is the row's own requirement. Without this the note channel this
        # module's consumption half reads would never have anything in it.
        "freeTextAllowed": True,
        "ttlMs": request.ttl_seconds * 1000,
    }


def _question_record(request, draft):
    identity = [request.item_id, request.row_key, request.session_id, request.question,
                [option.key for option in request.options]]
    digest = hashlib.sha256(json.dumps(
        identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).digest()
    question_id = str(uuid.UUID(bytes=digest[:16], version=5))
    recommended = {option.key for option in request.options if option.recommended}
    return _socket.check_question(dict(
        version=1, question_id=question_id, item_id=request.item_id,
        row_key=request.row_key, question=request.question, scope=request.scope,
        options=[dict(key=o["key"], label=o["label"], detail=o.get("detail"),
                      recommended=o["key"] in recommended) for o in draft["options"]],
        row_default=request.row_default, repo=request.repo, cwd=request.cwd,
        session_id=request.session_id, model=request.model,
        allowed_verbs=list(request.allowed_verbs), ttl_seconds=request.ttl_seconds,
        default_option_key=draft["defaultOptionKey"]))


def open_mid_wave_ask(request, *, continuation_root=None, adapter=None, registrar=None):
    """Grammar, policy, retained Question, park, declaration, open, register, stamp."""
    continuation_root = continuation_root or _default_continuation_root()
    refusals = validate_grammar(request)
    if refusals:
        raise GrammarError(refusals)
    fields_probe = {
        "ask_id": "00000000-0000-4000-8000-000000000000",
        "row_key": request.row_key, "repo": request.repo, "cwd": request.cwd,
        "session_id": request.session_id, "expires_at": "",
        "allowed_verbs": list(request.allowed_verbs), "model": request.model,
    }
    refusal = _socket.validate_registration_fields(
        fields_probe, forbidden_model_marks=_socket.FORBIDDEN_MODEL_MARKS)
    if refusal is not None:
        raise RegistrationRefused(refusal.code, refusal.message)
    question = _question_record(request, _build_draft(request))
    try:
        _socket.retain_question(continuation_root, question)
    except Exception as exc:
        raise MidWaveAskError("record: %s" % exc) from exc
    _socket.park_question(question, db=request.db, harness=request.harness, agent=request.agent)
    try:
        adapter = adapter if adapter is not None else _socket.load_adapter(
            continuation_root=continuation_root)
    except _socket.SocketError as exc:
        raise MidWaveAskError("declaration: %s" % exc) from exc
    try:
        result = _socket.check_open_result(adapter.open(question))
        returned_id = (result["opened"]["question_id"] if result["kind"] == "opened"
                       else result["question_id"])
        if returned_id != question["question_id"]:
            raise _socket.SocketError("OpenResult.question_id", "question binding differs")
    except Exception as exc:
        raise MintFailed("open: %s. A second invocation mints again; "
                         "inspect the transport before rerunning." % exc) from exc
    if result["kind"] == "parked":
        return RecordedQuestion(question["question_id"], request.row_key, request.row_default.strip())
    if result["kind"] != "opened":
        detail = "; ".join("%s: %s" % (p["code"], p["message"]) for p in result["problems"])
        if result["kind"] == "unknown":
            detail += " A second invocation mints again; inspect the transport before rerunning."
        raise MintFailed("open: %s: %s" % (result["kind"], detail))
    record = _socket.check_opened(result["opened"])
    minted = MintedAsk(
        ask_id=record["transport_id"], question=record["question"],
        options=tuple((o["key"], o["label"]) for o in record["options"]),
        default_option_key=record["default_option_key"],
        free_text_allowed=record["free_text_allowed"],
        created_at=record["created_at"], expires_at=record["expires_at"])
    park = ParkStamp(row_key=request.row_key, default=request.row_default.strip(),
                     ask_id=minted.ask_id, expires_at=minted.expires_at)
    fields = dict(fields_probe, ask_id=minted.ask_id, expires_at=minted.expires_at,
                  question_id=question["question_id"])
    write = registrar or _socket.write_registration
    try:
        path = write(continuation_root, fields)
    except Exception as exc:
        return OpenedAsk(minted=minted, park=park, registration_path=None,
                         registration_error="%s: %s" % (type(exc).__name__, exc))
    return OpenedAsk(minted=minted, park=park, registration_path=path)


# --- the note classifier (seam S3's decision, as a pure function) ------------------ #
def classify_note(note, *, tapped_key, options):
    """Does this note contradict the tap, or tweak it?

    The contract's Q1 default, mechanically (`wave-current.md` § BX7): *"the note
    names a rejected option's label or a negation of the tapped label (string
    match, printed); anything else is a tweak"*. Three rules, each printed by
    name in the verdict:

      rejected-option-named  the normalized note contains a non-tapped option's
                             whole normalized label.
      tapped-label-negated   a negation marker immediately precedes the tapped
                             option's own normalized label.
      tap-retracted          a bare retraction that names no label at all
                             ("nevermind", "wrong button"). NAMED EXTENSION —
                             see RETRACTION_MARKERS for why it is safe to add.

    Anything else is a TWEAK. `options` is `((key, label), ...)`; the
    "(Recommended)" marker is stripped before matching so the recommendation is
    not harder to name than any other option.
    """
    text = _normalize(note)
    if not text:
        return NoteVerdict(kind=TWEAK)
    padded = " %s " % text

    by_key = {key: _strip_recommended(label) for key, label in options}
    tapped_label = by_key.get(tapped_key, "")

    # Rule A — the note names a rejected option's label.
    for key, label in sorted(by_key.items(), key=lambda kv: -len(kv[1])):
        if key == tapped_key:
            continue
        norm = _normalize(label)
        if len(norm) < MIN_MATCHABLE_LABEL:
            continue
        if (" %s " % norm) in padded:
            return NoteVerdict(kind=CONTRADICTS, rule="rejected-option-named", matched=label)

    # Rule B — a negation of the tapped label.
    norm_tapped = _normalize(tapped_label)
    if norm_tapped:
        for marker in NEGATION_MARKERS:
            for form in (marker + norm_tapped, marker + "the " + norm_tapped):
                if form in padded:
                    return NoteVerdict(kind=CONTRADICTS, rule="tapped-label-negated",
                                       matched=marker.strip() + " " + tapped_label)

    # Rule C — a bare retraction (named extension; parks rather than tweaks).
    for marker in RETRACTION_MARKERS:
        if (" %s" % marker) in padded:
            return NoteVerdict(kind=CONTRADICTS, rule="tap-retracted", matched=marker)

    return NoteVerdict(kind=TWEAK)


# --- consumption (seam S3) --------------------------------------------------------- #
_ASK_ID_RE = re.compile(r"^[0-9a-f-]{36}$")


def consume_answer(ask_id, *, continuation_root=None, adapter=None, now=None):
    """Only this loop classifies notes, using every pitched label in the envelope."""
    if not _ASK_ID_RE.match(ask_id or ""):
        return Consumption(ask_id=ask_id or "", disposition=REPORT_ONLY,
                           problems=(Refusal("ask_id_malformed",
                                             "%r is not a herald record id" % ask_id),))
    try:
        root = continuation_root or _default_continuation_root()
        question_id = _socket.checkpoint_question_id(root, ask_id)
        adapter = adapter if adapter is not None else _socket.load_adapter(
            continuation_root=root, transport_id=ask_id)
        _socket.check_read_request(question_id, None, "checkpoint")
        envelope = _socket.check_checkpoint(adapter.read(question_id, None, "checkpoint"))
        answer = envelope["answer"]
        if answer["question_id"] != question_id:
            raise _socket.SocketError("Answer.question_id", "question binding differs")
        if answer["transport_id"] not in (None, ask_id):
            raise _socket.SocketError("Answer.transport_id", "transport binding differs")
    except Exception as exc:
        return Consumption(ask_id=ask_id, disposition="REFUSED",
                           problems=(Refusal(getattr(exc, "field", "read"), str(exc)),))
    problems = tuple(Refusal(p["code"], p["message"]) for p in answer["problems"])
    notes = tuple(answer["notes"])
    disposition = answer["disposition"]
    verdict = None
    if disposition == BIND and notes:
        pitched = tuple((o["key"], o["label"]) for o in envelope["pitched"])
        verdict = classify_note("\n\n".join(notes), tapped_key=answer["option_key"], options=pitched)
        disposition = PARK_BOTH if verdict.kind == CONTRADICTS else BIND_WITH_TWEAK
    return Consumption(ask_id=ask_id, disposition=disposition, option_key=answer["option_key"],
                       option_label=answer["option_label"], notes=notes, verdict=verdict,
                       problems=problems)


def pending(*, continuation_root=None, adapter=None):
    adapter = adapter if adapter is not None else _socket.load_adapter(
        continuation_root=continuation_root or _default_continuation_root())
    return _socket._check(adapter.pending(), ("array", _socket._ID), "pending")


# --- CLI --------------------------------------------------------------------------- #
def _parse_option(raw, recommend):
    parts = raw.split("|")
    if len(parts) not in (2, 3):
        raise argparse.ArgumentTypeError(
            "--option takes 'key|label' or 'key|label|detail', got %r" % raw)
    key, label = parts[0].strip(), parts[1].strip()
    detail = parts[2].strip() if len(parts) == 3 and parts[2].strip() else None
    return Option(key=key, label=label, detail=detail, recommended=(key == recommend))


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="mid_wave_ask.py",
        description="Record and park a blocking question; open only through a declared adapter.")
    sub = parser.add_subparsers(dest="command", required=True)

    mint = sub.add_parser("mint", help="mint the ask, register the continuation, park the row")
    mint.add_argument("--row-key", required=True)
    question = mint.add_mutually_exclusive_group(required=True)
    question.add_argument("--question")
    question.add_argument("--question-file",
                          help="preferred: keeps a 1,000-char question off the process table")
    mint.add_argument("--option", action="append", default=[], required=True,
                      help="'key|label' or 'key|label|detail'; repeatable, max 3")
    mint.add_argument("--recommend", required=True, help="the key of the recommended option")
    mint.add_argument("--row-default", required=True,
                      help="what the row does while it sits parked")
    mint.add_argument("--repo", required=True)
    mint.add_argument("--cwd", required=True)
    mint.add_argument("--session-id", required=True)
    mint.add_argument("--model", required=True)
    mint.add_argument("--verb", action="append", default=[], required=True)
    mint.add_argument("--ttl-seconds", type=int, default=DEFAULT_TTL_SECONDS)
    mint.add_argument("--default-option-key", default=None)
    mint.add_argument("--dry-run", action="store_true",
                      help="validate and print the ask that WOULD be minted; touch nothing")
    mint.add_argument("--continuation-root", default=None)
    mint.add_argument("--item-id")
    mint.add_argument("--scope")
    mint.add_argument("--db")
    mint.add_argument("--harness")
    mint.add_argument("--agent")

    consume = sub.add_parser("consume", help="read one ask's sink at a checkpoint or on resume")
    consume.add_argument("--ask-id", required=True)
    consume.add_argument("--continuation-root", default=None)

    scan = sub.add_parser("pending", help="asks with a registration and a landed answer")
    scan.add_argument("--continuation-root", default=None)

    args = parser.parse_args(argv)

    if args.command == "consume":
        got = consume_answer(args.ask_id, continuation_root=args.continuation_root)
        print(got.render())
        if got.disposition == "REFUSED":
            for problem in got.problems:
                sys.stderr.write("mid_wave_ask: PROBLEM %s: %s\n" % (problem.code, problem.message))
        return {NO_ANSWER: EXIT_NOTHING, PARK_BOTH: EXIT_PARK_BOTH,
                REPORT_ONLY: EXIT_REFUSED, "REFUSED": EXIT_REFUSED,
                NOTE_ONLY: EXIT_NOTHING}.get(got.disposition, EXIT_ACTED)

    if args.command == "pending":
        try:
            for ask_id in pending(continuation_root=args.continuation_root):
                print(ask_id)
        except _socket.SocketError as exc:
            sys.stderr.write("mid_wave_ask: declaration: %s\n" % exc)
            return EXIT_USAGE
        return EXIT_ACTED

    try:
        question_text = (args.question if args.question is not None
                         else open(args.question_file).read())
    except OSError as exc:
        sys.stderr.write("mid_wave_ask: could not read --question-file: %s\n" % exc)
        return EXIT_USAGE
    try:
        options = tuple(_parse_option(raw, args.recommend) for raw in args.option)
    except argparse.ArgumentTypeError as exc:
        sys.stderr.write("mid_wave_ask: %s\n" % exc)
        return EXIT_USAGE

    request = AskRequest(
        row_key=args.row_key, question=question_text, options=options,
        row_default=args.row_default, repo=args.repo, cwd=args.cwd,
        session_id=args.session_id, model=args.model, allowed_verbs=tuple(args.verb),
        ttl_seconds=args.ttl_seconds, default_option_key=args.default_option_key,
        item_id=args.item_id, scope=args.scope, db=args.db, harness=args.harness, agent=args.agent)

    if args.dry_run:
        refusals = validate_grammar(request)
        if refusals:
            for refusal in refusals:
                sys.stderr.write("mid_wave_ask: %s: %s\n" % (refusal.code, refusal.message))
            return EXIT_REFUSED
        draft = _build_draft(request)
        print("DRY RUN — nothing was minted, nothing was registered, nothing was parked.")
        print(json.dumps(draft, indent=2))
        return EXIT_ACTED

    for name in ("item_id", "scope", "db", "harness", "agent"):
        if not getattr(args, name):
            parser.error("--%s is required except with --dry-run" % name.replace("_", "-"))

    try:
        opened = open_mid_wave_ask(request, continuation_root=args.continuation_root)
    except GrammarError as exc:
        for refusal in exc.refusals:
            sys.stderr.write("mid_wave_ask: %s: %s\n" % (refusal.code, refusal.message))
        return EXIT_REFUSED
    except RegistrationRefused as exc:
        sys.stderr.write("mid_wave_ask: %s\n" % exc)
        return EXIT_REFUSED
    except (MintFailed, MidWaveAskError, _socket.SocketError) as exc:
        sys.stderr.write("mid_wave_ask: %s\n" % exc)
        return EXIT_USAGE

    print(opened.report())
    return EXIT_ORPHANED if opened.registration_error else EXIT_ACTED


if __name__ == "__main__":
    sys.exit(main())
