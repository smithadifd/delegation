#!/usr/bin/env python3
"""elicitation.py — Stage-2 elicitation semantics for the feedback broker.

WHAT THIS IS. `foundry/roadmaps/feedback-broker.md` § 11 stage 2: a
branch-declared interview (<= the § 10 Q3 depth of 2) whose answer decides what
a continuation does. Stage 1 (`continuation.py`, toolkit#215) proved that ONE
continuation may run for one answered ask. This module decides WHAT that
continuation is:

  * a binding TAP  -> the `claude --resume` argv for the branch that option
                      declared, built from the typed stage-1 registration;
  * free TEXT      -> a RE-PITCH of the same binding election, never an action
                      (§ 3.4, the predecessor rule that survives the machinery).

WHAT THIS IS NOT. It does not arm anything. No plist, no `launchctl`, no
install step, and `herald-watch-run.sh` is deliberately NOT wired to it — the
wrapper still calls stage 1's no-op payload. Arming is R7's six-condition gate
in the brief: Andrew's hand, one supervised sitting, explicitly out of scope
here. The CLI's `dispatch` is plan-only unless `--exec` is passed, so no path
through this file starts a model by default.

THE PUSH POLICY. `DENIED_TOOLS` below denies merges, arming and secret reads.
A headless ROLL's builders push their own branches, so a push is judged by the
separate rails: the client-side git-guard.sh hook, which gates a push to
`main`/`master`, and the repository's own branch rules. Keep both in place
before a headless ROLL runs.

THE THREE SEAMS.

  (1) The branch-declaration record   -> load_interview / Interview
      The declared tree lives in its own write-once record beside the stage-1
      registration, NOT inside it: the registration is already merged,
      write-once and hardened, and widening its schema would re-open a
      security-reviewed surface to add a field only stage 2 reads. Typed and
      fail-closed exactly like the registration — invalid, absent, or deeper
      than the Q3 limit is a Refusal, never a guess.

  (2) The tap-vs-text dispatch        -> classify_response / dispatch_once
      Two REAL adapters, which is what makes this a seam rather than a
      hypothetical one: the tap adapter reaches the argv builder, the text
      adapter provably cannot. A tap outranks a note (herald's own
      first-answer-wins, restated for the resume path).

  (3) The argv builder                -> build_resume_argv / resume_payload
      A pure function from (registration, interview, tapped option) to an argv
      LIST. It returns a value rather than running anything, so the interface
      and the test surface are the same thing. `resume_payload` is the third
      adapter at stage 1's existing payload seam (its D9 reserved this slot),
      and the process runner behind it is injected — the fixtures pass a
      recorder, so no test ever starts a real `claude`.

THE INVARIANT THIS FILE EXISTS TO HOLD. No byte of Andrew's free text ever
reaches an argv. Every word in a resume prompt was declared when the ask was
pitched, before any answer existed; the tap only SELECTS which declared branch
is used. Text is preserved verbatim as data on a re-pitch record, which is a
thing a human or a pitching session reads — never an operand.

EXIT CODES (stage 1's, extended; the wrapper's mapping is unchanged for 0-7):
    0  acted           the tap resumed the declared branch, exactly once
    2  usage/config    the caller is wrong; nothing was read or written
    3  refused         registration, interview, envelope or note failed  -> ALERT
    4  yielded         nothing to do, or another consumer owns the row
    5  parked          TTL lapsed; degrades to next-session pickup
    6  breaker         the chain cap tripped                             -> ALERT
    7  payload failed  the resume ran and came back non-zero             -> ALERT
    8  re-pitched      text landed; a binding election is owed, nothing acted
    9  planned         CLI plan-only mode: this is what WOULD have happened

ENV CONTRACT: stage 1's, unchanged (LK_CONTINUATION_DIR, HERALD_STATE_DIR,
HERALD_ANDREW_USER_ID, HERALD_CHANNEL_ID, LK_CONTINUATION_CHAIN_CAP,
LK_CONTINUATION_LEASE_SECS, LK_CONTINUATION_SKEW_SECS). There is deliberately
no clock override here either, for stage 1's reason.

USAGE:
    elicitation.py declare --ask-id ID --row-key K --from-file TREE.json
    elicitation.py argv    --ask-id ID --option-key KEY
    elicitation.py spawn-argv [--ask-id ID]
    elicitation.py dispatch --ask-id ID [--consumer watcher|session] [--exec]
"""

import argparse
import dataclasses
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid



# --- stage 1, loaded as a sibling ------------------------------------------- #
def _load_continuation():
    """`launchd-kit/` is a directory with a hyphen, so it is not a package and
    `import continuation` cannot work from an arbitrary cwd. Load the sibling by
    path — and reuse an already-loaded one, so a caller that loaded stage 1
    first (the suites do) shares its classes rather than getting a second,
    isinstance-incompatible copy."""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "continuation.py")
    existing = sys.modules.get("continuation")
    if existing is not None and getattr(existing, "__file__", None) == path:
        return existing
    spec = importlib.util.spec_from_file_location("continuation", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["continuation"] = module
    spec.loader.exec_module(module)
    return module


cont = _load_continuation()

Refusal = cont.Refusal
ContinuationError = cont.ContinuationError

# --- exit codes (stage 1's, extended) ---------------------------------------- #
EXIT_REPITCHED = 8
EXIT_PLANNED = 9

# --- policy constants -------------------------------------------------------- #
#: § 10 Q3, accepted as proposed 2026-08-30: "proposed limit 2 (a question and
#: its declared follow-ups); deeper routes to a live sharpen". Depth 1 is a bare
#: election; depth 2 adds the follow-ups declared per option. Depth 3 is not a
#: bigger number here, it is a different product — a live sharpen.
MAX_INTERVIEW_DEPTH = 2
#: The brief bounds DEPTH; it says nothing about breadth. These three bounds are
#: this module's own (see the PR's D3): an unbounded declared tree would let one
#: pitch turn into an arbitrarily large batch, and every one of these numbers is
#: a ceiling nobody should reach, not a target. 5 is Discord's own limit on
#: buttons in one action row, which is the real constraint on a pitched option
#: set; 3 follow-ups is well inside a phone-sized conversation.
MAX_BRANCHES = 5
MAX_FOLLOW_UPS = 3
MAX_FOLLOW_UP_OPTIONS = 5
#: A declared prompt is written by the pitching session, not by a phone. It is
#: still bounded, because "written by us" is a reason to check less carefully
#: exactly nowhere in this subsystem.
MAX_PROMPT_CHARS = 8000

#: herald's own option-key rule (`ask-record.ts`: lowercase, url-safe, <= 40).
OPTION_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

#: A Claude Code session id is a canonical uuid -- verified against the real
#: store, where `~/.claude/projects/<slug>/<session-id>.jsonl` filenames are
#: uuids (the shape of `00000000-0000-4000-8000-000000000000`), and against the CLI's
#: own `--session-id <uuid>`. This is an ALLOWLIST on the value that gets
#: spliced into an argv, and it is the fix for the option-injection finding
#: below: a non-empty string is not a session id, and "not empty" was never a
#: format check.
SESSION_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
                           r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
#: Model ids are an allowlisted SHAPE rather than an allowlisted SET: it must
#: start alphanumeric (so it can never be read as a flag) and may then hold only
#: [A-Za-z0-9._-] plus a bracketed variant suffix, which is what real ids look
#: like (`claude-sonnet-5`, `claude-sonnet-4-6`, `claude-opus-5[1m]`). A frozen
#: set of exact ids would rot on every model release and would make this
#: transport a place model names live; routing is the pitching session's
#: decision (model-routing.md), and this is the injection boundary, not the
#: policy. The never-Fable rule is enforced separately and still applies.
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,48}(?:\[[A-Za-z0-9]{1,8}\])?$")

#: D6 (CA4 codex-review fix #1, SEVERE): every real OMP model id is
#: provider-qualified with a slash -- `xai-oauth/grok-4.6`,
#: `openai-codex/gpt-5.6-sol`, `google-antigravity/claude-sonnet-4-6` (the
#: exact ids CA7's seat-table row cites) -- and `MODEL_RE` above has no `/` in
#: its character class, so it refuses every one of them. `MODEL_RE` is left
#: UNCHANGED and still governs every Claude Code path (`build_resume_argv`,
#: `_build_claude_spawn_argv`): this is a NEW, separate allowlist for the
#: OMP-only `provider/model-name` shape, not a loosening of the existing one.
#: Anchored the same way on both sides of the slash -- alphanumeric first
#: character, so neither half can ever be read as a flag once spliced into an
#: argv -- and the same optional bracketed-variant suffix as MODEL_RE.
OMP_MODEL_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_-]{0,48}/[A-Za-z0-9][A-Za-z0-9._-]{0,48}"
    r"(?:\[[A-Za-z0-9]{1,8}\])?$")

#: How far before the lease expires the child must already be dead. It is a
#: margin, not a guess: `finish()` still has to run and win the CAS while this
#: consumer provably holds the row, and a child killed at the exact boundary
#: would race the next consumer's claim.
LEASE_SAFETY_MARGIN_SECS = 30

#: The seat's write scope is stage 1's `ALLOWED_VERBS`, imported rather than
#: restated: two copies of a least-privilege list is one copy that goes stale.
ALLOWED_VERBS = cont.ALLOWED_VERBS

#: Flags that would hand the continuation seat more authority than § 3.5 gives
#: it. The builder never emits one, and a test asserts the absence — this
#: constant exists so that assertion has a list to iterate rather than a guess.
FORBIDDEN_ARGV_FLAGS = (
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--permission-mode",
    "--allowedTools",
    "--allowed-tools",
    "--add-dir",
    "--settings",
    "--mcp-config",
    "--agents",
)

#: Defense in depth, NOT the gate. The gate is the registration's verb
#: allowlist (checked before an argv exists) plus the absence of any
#: permission-elevating flag above — without one, a tool that needs approval in
#: a headless run does not get it. Each entry maps to a class § 3.5 names as
#: staying where the trust ladder has it.
DENIED_TOOLS = (
    "Bash(git merge:*)",    # merges: trust-ladder § 4
    "Bash(gh pr merge:*)",  # ditto, the GitHub half
    "Bash(launchctl:*)",    # arming: R7's gate, Andrew's hand
    "Bash(op:*)",           # secrets
    "Bash(security:*)",     # the keychain half of secrets
)

#: The one binary this module ever names. It is a default, not an install: no
#: code path here places, schedules or wakes anything.
DEFAULT_CLAUDE_BIN = "claude"

#: BY10 contract Q1 (DEFAULTABLE): the fresh-spawn prompt text. A kickoff
#: registration (continuation.py's `armed`/`ready` lane) carries no declared
#: interview or branch -- unlike a resume ask, there is no pitched question and
#: no tapped option to render prose from, only the registration itself. The
#: row's contract literally prescribes `-p "<kickoff>"`; this builder reads
#: that placeholder as the registration's own sole allowed verb rather than
#: inventing free text. The REAL wave-boundary prompt (e.g. rendering the SoT's
#: own `## 6. Kickoff prompts` block into the child's first turn) is out of
#: this row's scope: `build_spawn_argv` proves the argv-building seam, it does
#: not decide what a fresh session is told to do -- that is the ARM sitting's
#: design, later, on top of this.
KICKOFF_SPAWN_PROMPT = "kickoff"

#: Default hook path for `omp_hook_path=` on the interactive launch-seat.sh
#: door. None omits `--hook`. The unattended door defaults to
#: `DEFAULT_UNATTENDED_OMP_HOOK` instead.
DEFAULT_OMP_HOOK_PATH = None
DEFAULT_UNATTENDED_OMP_HOOK = (
    "~/.claude/hooks/destructive-command-guard.omp-hook.mjs")

#: The one reviewed door for an OMP spawn. Bare name so a test can stub it on
#: PATH; production callers may pass the absolute scripts/launch-seat.sh path.
DEFAULT_LAUNCH_SEAT_BIN = "launch-seat.sh"
#: Thinking levels launch-seat.sh accepts for an OMP launch. `auto` is a
#: real OMP CLI level but not one of these, so it is refused here rather than
#: assembled and bounced later.
LAUNCH_SEAT_OMP_THINKING = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
LAUNCH_SEAT_FORBIDDEN_FLAGS = (
    "-p", "--print", "-r", "--resume",
    "--dangerously-skip-permissions", "--approval-mode",
)
LAUNCH_SEAT_OMP_UNATTENDED = "launch_seat_omp_unattended_unsupported"
LAUNCH_SEAT_OMP_HOOK_ABSENT = "launch_seat_omp_hook_absent"
LAUNCH_SEAT_OMP_PROFILE_ABSENT = "launch_seat_omp_profile_absent"
LAUNCH_SEAT_OMP_BINARY_ABSENT = "launch_seat_omp_binary_absent"
LAUNCH_SEAT_OMP_OVERLAY_ABSENT = "launch_seat_omp_overlay_absent"
LAUNCH_SEAT_OMP_TERMINAL_CODES = frozenset((
    LAUNCH_SEAT_OMP_UNATTENDED,
    LAUNCH_SEAT_OMP_HOOK_ABSENT,
    LAUNCH_SEAT_OMP_PROFILE_ABSENT,
    LAUNCH_SEAT_OMP_BINARY_ABSENT,
    LAUNCH_SEAT_OMP_OVERLAY_ABSENT,
    "launch_seat_thinking_required",
    "omp_thinking_malformed",
    "launch_seat_thinking_invalid",
))
#: Seatbelt profile the unattended OMP start line wraps `omp` in. Sibling of
#: `scripts/unattended/omp-shell.sh`.
_ELICITATION_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OMP_SANDBOX_PROFILE = os.path.normpath(os.path.join(
    _ELICITATION_DIR, os.pardir, "scripts", "unattended", "omp.sb"))
SANDBOX_EXEC_BIN = "/usr/bin/sandbox-exec"
ENV_BIN = "/usr/bin/env"
DEFAULT_OMP_MAX_TIME_SECS = 14400





def _launch_seat_forbidden_flag(argv):
    """Return the first forbidden flag token in argv, or None.

    Token-wise on the list. A value that merely contains the characters of a
    flag (a --brief path with `` -p `` in it) is not itself a flag.
    """
    for flag in LAUNCH_SEAT_FORBIDDEN_FLAGS:
        if flag in argv:
            return flag
    return None


def _finish_launch_seat_argv(argv, ask_id):
    flag = _launch_seat_forbidden_flag(argv)
    if flag is not None:
        return Refusal("launch_seat_forbidden_flag",
                       "argv would carry %r; unattended print-mode is refused" % flag,
                       ask_id)
    return argv


def omp_running_argv_json(argv):
    """JSON payload for `managed_hook_prereq.py --harness omp --running-argv-json`.

    The caller invokes that checker at spawn time; this module only builds
    the payload. `argv` must already be a list of strings (the spawn argv).
    """
    return json.dumps(list(argv))


def _build_unattended_omp_spawn_argv(registration, hook_path, thinking):
    """Unattended OMP start line: `sandbox-exec` wrapping `omp`, or a Refusal.

    Runs nothing. `--hook` is mandatory and must name an existing adapter
    file (defaulting to ``DEFAULT_UNATTENDED_OMP_HOOK`` when omitted).
    ``/usr/bin/sandbox-exec`` must be a file; its absence keeps the
    historical ``launch_seat_omp_unattended_unsupported`` token.
    """
    ask_id = registration.ask_id
    if hook_path is None:
        hook_path = os.path.abspath(os.path.expanduser(DEFAULT_UNATTENDED_OMP_HOOK))
    if (not isinstance(hook_path, str) or not hook_path.strip()
            or hook_path.startswith("-")):
        return Refusal("launch_seat_hook_invalid",
                       "%r is not a splice-safe hook path" % (hook_path,),
                       ask_id)
    if not os.path.isfile(hook_path):
        return Refusal(
            LAUNCH_SEAT_OMP_HOOK_ABSENT,
            "ask %s names hook %r, which is not a file; "
            "an unattended OMP start line requires the destructive-command "
            "adapter" % (ask_id, hook_path),
            ask_id)
    if not os.path.isfile(SANDBOX_EXEC_BIN):
        return Refusal(
            LAUNCH_SEAT_OMP_UNATTENDED,
            "sandbox-exec is not at /usr/bin/sandbox-exec; "
            "refusing an unattended OMP start line",
            ask_id)
    profile = os.path.realpath(DEFAULT_OMP_SANDBOX_PROFILE)
    if not os.path.isfile(profile):
        return Refusal(
            LAUNCH_SEAT_OMP_PROFILE_ABSENT,
            "Seatbelt profile %r is not a file; "
            "refusing an unattended OMP start line" % profile,
            ask_id)
    omp_bin = shutil.which("omp")
    if not omp_bin:
        return Refusal(
            LAUNCH_SEAT_OMP_BINARY_ABSENT,
            "omp is not on PATH; refusing an unattended OMP start line",
            ask_id)
    omp_bin = os.path.abspath(omp_bin)
    worktree = os.path.realpath(registration.cwd)
    tmp = os.path.realpath(os.environ.get("TMPDIR") or "/tmp")
    hook = os.path.abspath(hook_path)
    argv = [
        ENV_BIN,
        # USER=_unattended LOGNAME=_unattended set environment variables only — they do not change the OS user (cosmetic/precedent-matching, not a privilege drop).
        "USER=_unattended",
        "LOGNAME=_unattended",
        SANDBOX_EXEC_BIN,
        "-f", profile,
        "-D", "OMP_WORKTREE=%s" % worktree,
        "-D", "OMP_TMP=%s" % tmp,
        "-D", "OMP_HOOK=%s" % hook,
        omp_bin,
        "-p",
        "--model", registration.model,
        "--hook", hook,
        "--thinking", thinking,
        "--mode", "json",
        "--no-session",
        "--cwd", worktree,
        "--max-time", str(DEFAULT_OMP_MAX_TIME_SECS),
        KICKOFF_SPAWN_PROMPT,
    ]
    return argv





#: D8 (CA4 codex-review fix #3): a sentinel for `build_spawn_argv`'s harness
#: lookup below. `getattr(obj, "harness", _HARNESS_UNSET) or cont.
#: DEFAULT_HARNESS` used to treat any FALSY present value (`""`, `False`,
#: `0`) the same as a genuinely absent attribute, silently resolving it to
#: `"claude"` instead of refusing it — inconsistent with the "anything
#: outside the closed enum is refused, never defaulted" contract every other
#: harness-reading layer in this row holds. Comparing against this sentinel
#: (identity, never truthiness) distinguishes "the attribute does not exist
#: at all" (the real backward-compat case — a Registration built by code
#: that predates the `harness` field) from "the attribute exists and holds a
#: value that happens to be falsy" (which must be checked against the enum
#: like any other explicit value, and refused if it fails).
_HARNESS_UNSET = object()


# --- value objects ----------------------------------------------------------- #
@dataclasses.dataclass(frozen=True)
class FollowUpOption:
    key: str
    label: str


@dataclasses.dataclass(frozen=True)
class FollowUp:
    """One declared level-2 question. It may not declare children — that is the
    Q3 depth limit, enforced structurally rather than by counting."""

    question: str
    options: tuple


@dataclasses.dataclass(frozen=True)
class Branch:
    """What ONE tapped option resumes into."""

    option_key: str
    prompt: str
    verb: str
    follow_ups: tuple


@dataclasses.dataclass(frozen=True)
class Interview:
    """§ 3(D)'s branch-declared ask batch, as read back off disk and validated."""

    ask_id: str
    row_key: str
    depth: int
    branches: dict

    def branch_for(self, option_key):
        return self.branches.get(option_key)




@dataclasses.dataclass(frozen=True)
class RePitch:
    """What text earns: the same binding election, pitched again. The note rides
    along verbatim as DATA so a human sees their own words; nothing in here is an
    instruction to anything."""

    ask_id: str
    row_key: str
    repo: str
    question: str
    options: tuple
    note_text: str
    note_index: int
    note_hash: str
    note_recorded_at: str

    def to_json(self):
        return {
            "askId": self.ask_id,
            "rowKey": self.row_key,
            "repo": self.repo,
            "verb": "re-pitch",
            "question": self.question,
            "options": [{"key": o.key, "label": o.label} for o in self.options],
            "noteText": self.note_text,
            "noteIndex": self.note_index,
            "noteHash": self.note_hash,
            "noteRecordedAt": self.note_recorded_at,
            "plannedAt": cont.now_iso(time.time()),
        }


# --- (1) the branch-declaration record --------------------------------------- #
def interviews_dir(root):
    return os.path.join(root, "interviews")


def _branch_refusal(ask_id, why):
    return Refusal("interview_malformed", why, ask_id)


def _parse_follow_up(ask_id, raw, where):
    if not isinstance(raw, dict):
        return _branch_refusal(ask_id, "%s must be an object" % where)
    # The depth limit is structural: a follow-up that declares children is a
    # level-3 question, and it is refused for BEING one rather than for a count
    # that could be miscomputed. Anything unknown is refused too — an unknown
    # key in a declared tree is a field some future reader might honour.
    unknown = set(raw) - {"question", "options"}
    if unknown & {"followUps", "branches", "children"}:
        return Refusal("interview_too_deep",
                       "%s declares its own follow-ups; the § 10 Q3 limit is depth %d, "
                       "and deeper routes to a live sharpen" % (where, MAX_INTERVIEW_DEPTH),
                       ask_id)
    if unknown:
        return _branch_refusal(ask_id, "%s has unknown keys %r" % (where, sorted(unknown)))
    question = raw.get("question")
    if not isinstance(question, str) or not question.strip() or len(question) > MAX_PROMPT_CHARS:
        return _branch_refusal(ask_id, "%s.question must be a non-empty bounded string" % where)
    options = raw.get("options")
    if not isinstance(options, list) or not options:
        return _branch_refusal(ask_id, "%s.options must be a non-empty list" % where)
    if len(options) > MAX_FOLLOW_UP_OPTIONS:
        return Refusal("interview_too_wide",
                       "%s declares %d options; the ceiling is %d" % (
                           where, len(options), MAX_FOLLOW_UP_OPTIONS), ask_id)
    parsed = []
    for index, option in enumerate(options):
        at = "%s.options[%d]" % (where, index)
        if not isinstance(option, dict):
            return _branch_refusal(ask_id, "%s must be an object" % at)
        extra = set(option) - {"key", "label"}
        if extra & {"followUps", "branches", "children"}:
            return Refusal("interview_too_deep",
                           "%s declares its own follow-ups; the § 10 Q3 limit is depth %d" % (
                               at, MAX_INTERVIEW_DEPTH), ask_id)
        if extra:
            return _branch_refusal(ask_id, "%s has unknown keys %r" % (at, sorted(extra)))
        key = option.get("key")
        label = option.get("label")
        if not isinstance(key, str) or not OPTION_KEY_RE.match(key):
            return _branch_refusal(ask_id, "%s.key %r is not a herald option key" % (at, key))
        if not isinstance(label, str) or not label.strip():
            return _branch_refusal(ask_id, "%s.label must be a non-empty string" % at)
        parsed.append(FollowUpOption(key=key, label=label))
    return FollowUp(question=question, options=tuple(parsed))


def _parse_branch(ask_id, option_key, raw):
    if not OPTION_KEY_RE.match(option_key or ""):
        return _branch_refusal(ask_id, "branch key %r is not a herald option key" % option_key)
    if not isinstance(raw, dict):
        return _branch_refusal(ask_id, "branch %r must be an object" % option_key)
    unknown = set(raw) - {"prompt", "verb", "followUps"}
    if unknown:
        return _branch_refusal(ask_id, "branch %r has unknown keys %r" % (
            option_key, sorted(unknown)))
    prompt = raw.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return _branch_refusal(ask_id, "branch %r must declare a prompt" % option_key)
    if len(prompt) > MAX_PROMPT_CHARS:
        return _branch_refusal(ask_id, "branch %r declares a prompt of %d chars; the ceiling is %d"
                               % (option_key, len(prompt), MAX_PROMPT_CHARS))
    verb = raw.get("verb")
    if not isinstance(verb, str) or verb not in ALLOWED_VERBS:
        return Refusal("verb_not_allowed",
                       "branch %r declares verb %r, which is outside the least-privilege seat %r"
                       % (option_key, verb, sorted(ALLOWED_VERBS)), ask_id)
    raw_follow_ups = raw.get("followUps", [])
    if not isinstance(raw_follow_ups, list):
        return _branch_refusal(ask_id, "branch %r followUps must be a list" % option_key)
    if len(raw_follow_ups) > MAX_FOLLOW_UPS:
        return Refusal("interview_too_wide",
                       "branch %r declares %d follow-ups; the ceiling is %d" % (
                           option_key, len(raw_follow_ups), MAX_FOLLOW_UPS), ask_id)
    follow_ups = []
    for index, raw_follow_up in enumerate(raw_follow_ups):
        parsed = _parse_follow_up(ask_id, raw_follow_up,
                                  "branch %r followUps[%d]" % (option_key, index))
        if isinstance(parsed, Refusal):
            return parsed
        follow_ups.append(parsed)
    return Branch(option_key=option_key, prompt=prompt, verb=verb,
                  follow_ups=tuple(follow_ups))


def _parse_interview(ask_id, body):
    """The one place a declared tree is turned into an Interview. Shared by the
    reader (the enforcement point — a planted file went through no writer) and
    by the CLI's front door, so the writer can never mint a tree the reader
    would refuse."""
    if body.get("version") != 1:
        return _branch_refusal(ask_id, "unknown interview version %r" % body.get("version"))
    record = body.get("interview")
    if not isinstance(record, dict):
        return _branch_refusal(ask_id, "no interview body")
    unknown = set(record) - {"askId", "rowKey", "depth", "branches"}
    if unknown:
        return _branch_refusal(ask_id, "interview has unknown keys %r" % sorted(unknown))
    if record.get("askId") != ask_id:
        return Refusal("interview_ask_mismatch",
                       "the declared interview names ask %r" % record.get("askId"), ask_id)
    row_key = record.get("rowKey")
    if not isinstance(row_key, str) or not row_key.strip():
        return _branch_refusal(ask_id, "rowKey must be a non-empty string")
    depth = record.get("depth")
    if not isinstance(depth, int) or isinstance(depth, bool) or depth < 1:
        return _branch_refusal(ask_id, "depth must be a positive integer")
    if depth > MAX_INTERVIEW_DEPTH:
        return Refusal("interview_too_deep",
                       "the declared depth is %d; the § 10 Q3 limit is %d and deeper routes "
                       "to a live sharpen" % (depth, MAX_INTERVIEW_DEPTH), ask_id)
    branches = record.get("branches")
    if not isinstance(branches, dict) or not branches:
        return _branch_refusal(ask_id, "branches must be a non-empty object")
    if len(branches) > MAX_BRANCHES:
        return Refusal("interview_too_wide",
                       "%d branches are declared; the ceiling is %d" % (
                           len(branches), MAX_BRANCHES), ask_id)
    parsed = {}
    for option_key in sorted(branches):
        branch = _parse_branch(ask_id, option_key, branches[option_key])
        if isinstance(branch, Refusal):
            return branch
        parsed[option_key] = branch
    # The declared depth must match the declared tree. A record that SAYS 1 and
    # SHOWS 2 is not a rounding error: it is a tree whose reader and writer
    # disagree about what was pitched, which is the whole failure mode the Q3
    # limit exists to keep out.
    actual = 2 if any(b.follow_ups for b in parsed.values()) else 1
    if actual != depth:
        return Refusal("interview_depth_mismatch",
                       "the record declares depth %d but the tree is depth %d" % (depth, actual),
                       ask_id)
    return Interview(ask_id=ask_id, row_key=row_key, depth=depth, branches=parsed)


def load_interview(root, ask_id):
    """Read one branch declaration back. Returns an Interview or a Refusal.

    Same trust posture as stage 1's `load_registration`, and for the same
    reason: the file is the boundary, not the writer. The directory fd is held
    open and the child is resolved against it, so a parent swapped for a symlink
    between the check and the read cannot redirect it.
    """
    if not cont.ASK_ID_RE.match(ask_id or ""):
        return Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, "")
    directory = interviews_dir(root)
    if not os.path.isdir(directory):
        return Refusal("interview_unbound", "no interview store at %s" % directory, ask_id)
    dir_fd, refusal = cont._open_dir_nofollow(
        directory, "interviews_dir_mode", ask_id, "interviews")
    if refusal is not None:
        return refusal
    try:
        leaf = ask_id + ".json"
        body, refusal = cont._read_json_nofollow(
            os.path.join(directory, leaf), "interview_symlink", "interview_unbound",
            "interview_malformed", ask_id, "interview", dir_fd=dir_fd, leaf=leaf)
    finally:
        os.close(dir_fd)
    if refusal is not None:
        return refusal
    return _parse_interview(ask_id, body)


def validate_interview_fields(fields):
    """The front door: refuse a tree BEFORE writing it, by running the reader's
    own parser over exactly the body the writer would emit. Returns a Refusal or
    None."""
    ask_id = fields.get("ask_id", "")
    if not cont.ASK_ID_RE.match(ask_id or ""):
        return Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, "")
    parsed = _parse_interview(ask_id, _interview_body(fields))
    return parsed if isinstance(parsed, Refusal) else None


def _interview_body(fields):
    return {
        "version": 1,
        "interview": {
            "askId": fields.get("ask_id", ""),
            "rowKey": fields.get("row_key", ""),
            "depth": fields.get("depth"),
            "branches": fields.get("branches") or {},
        },
    }


def write_interview(root, fields):
    """Write the immutable branch declaration for one ask. Write-once: a second
    call raises, so a landed answer can never be re-interpreted against a tree
    that changed after it was pitched."""
    refusal = validate_interview_fields(fields)
    if refusal is not None:
        raise ContinuationError("%s: %s" % (refusal.code, refusal.message))
    ask_id = fields["ask_id"]
    directory = cont._ensure_dir(interviews_dir(root))
    path = os.path.join(directory, ask_id + ".json")
    cont._atomic_write(path, json.dumps(_interview_body(fields), indent=2) + "\n")
    return path


# --- (2) the tap-vs-text dispatch -------------------------------------------- #
_NOTE_VALUE = {
    "ask_id": "id", "index": int, "text": "text", "recorded_at": "timestamp",
    "interaction_id": "id", "user_id": "id", "channel_id": "id", "note_hash": "id",
}


def _response_kind(root, ask_id):
    return cont.codec_call(root, ask_id, "response_kind", {}, {}, ("enum", "tap", "text", "none"))


def _latest_note(root, ask_id, now, skew=None):
    value = cont.codec_call(
        root, ask_id, "read_note", {"now": float(now), "skew": None if skew is None else float(skew)},
        {"now": float, "skew": ("nullable", float)}, ("nullable", _NOTE_VALUE))
    if isinstance(value, dict) and value["ask_id"] != ask_id:
        return Refusal("read_note.ask_id", "note binding differs", ask_id)
    return value




# --- the re-pitch (what text earns, instead of an action) -------------------- #
def repitches_dir(root):
    return os.path.join(root, "repitches")


def plan_repitch(root, registration, note):
    """Text -> a RE-PITCH of the ask's own declared election. Returns a RePitch
    or a Refusal.

    Nothing here reads, parses or acts on the note's content: the question and
    the options come from herald's own ask record — the same election, pitched
    again — and the text rides along verbatim as data. That is § 3.4's "may only
    inform a draft or produce a re-pitched binding election" with the
    interpretation step deliberately absent, because interpretation is a
    session's job and this is a transport.
    """
    if "re-pitch" not in registration.allowed_verbs:
        return Refusal("verb_not_allowed",
                       "the continuation seat for ask %s does not hold the `re-pitch` verb" % (
                           registration.ask_id), registration.ask_id)
    ask_id = registration.ask_id
    election = cont.codec_call(
        root, ask_id, "election", {}, {},
        {"question": "text", "options": ("array", {"key": "id", "label": "text"})})
    if isinstance(election, Refusal):
        return election
    return RePitch(
        ask_id=ask_id, row_key=registration.row_key, repo=registration.repo,
        question=election["question"],
        options=tuple(FollowUpOption(**option) for option in election["options"]),
        note_text=note["text"], note_index=note["index"], note_hash=note["note_hash"],
        note_recorded_at=note["recorded_at"])


def record_repitch(root, repitch):
    """Write the re-pitch record. Returns (path, created).

    Keyed by (ask, note hash) and written write-once, which is the text path's
    whole exactly-once story: `WatchPaths` coalesces and refires, and a re-pitch
    posted once per wake would be the same question arriving five times. It is
    deliberately NOT the ask's CAS row — a note must not consume the ask, or a
    tap that arrives afterwards would find the row already acted and the binding
    election would be the one thing text had managed to destroy.
    """
    directory = cont._ensure_dir(repitches_dir(root))
    path = os.path.join(directory, "%s.%s.json" % (repitch.ask_id, repitch.note_hash[:16]))
    body = json.dumps({"version": 1, "repitch": repitch.to_json()}, indent=2) + "\n"
    try:
        cont._atomic_write(path, body)
    except ContinuationError:
        return path, False
    return path, True


# --- (3) the argv builder ---------------------------------------------------- #
def render_prompt(registration, interview, branch, option_key):
    """The resumed session's prompt, rendered from DECLARED text only.

    Every line below was either written by this module or declared by the
    pitching session before the ask went out. The tapped option key is the only
    thing that came back from the phone, and it is a member of a closed set
    stage 1 already checked against herald's own ask record. No note, no free
    text, no interpolation of anything a modal could contain.
    """
    lines = [
        "Continuation for row %s (%s) - feedback broker, branch-declared interview." % (
            registration.row_key, registration.repo),
        "",
        "Andrew answered ask %s by TAPPING the declared option `%s`. A tap is binding" % (
            registration.ask_id, option_key),
        "(feedback-broker.md 3.4), and everything below was declared when the ask was",
        "pitched, before any answer existed. Free text he may also have typed is NOT in",
        "this prompt and never will be: a note only ever earns a re-pitched election.",
        "",
        "DECLARED CONTINUATION FOR THIS BRANCH:",
        branch.prompt,
        "",
    ]
    if branch.follow_ups:
        lines.append(
            "DECLARED FOLLOW-UPS (depth %d of %d, the 10 Q3 limit). Pitch these as binding" % (
                interview.depth, MAX_INTERVIEW_DEPTH))
        lines.append("elections; do not invent questions and do not branch deeper - deeper")
        lines.append("routes to a live sharpen:")
        for position, follow_up in enumerate(branch.follow_ups, 1):
            lines.append("  %d. %s" % (position, follow_up.question))
            for option in follow_up.options:
                lines.append("     - %s: %s" % (option.key, option.label))
        lines.append("")
    lines.extend([
        "SEAT: verb `%s`, model %s, cwd %s." % (branch.verb, registration.model,
                                                registration.cwd),
        "The least-privilege continuation seat is spec drafts, ticket writes, SoT",
        "QUESTIONS:/DECISIONS: lines and re-pitches. Merges, deploys, secrets and launchd",
        "stay exactly where the trust ladder has them. Re-verify live state (git/gh)",
        "before acting: this row was parked and the world moved while it waited.",
    ])
    return "\n".join(lines)


def build_resume_argv(registration, interview, option_key, claude_bin=DEFAULT_CLAUDE_BIN):
    """(typed registration + declared tree + tapped option) -> a `claude
    --resume` argv LIST, or a Refusal. Runs nothing.

    EVERY INTERPOLATED VALUE IS FORMAT-VALIDATED FIRST (codex second review of
    PR #227, finding 1 -- BLOCKING, confirmed). The first cut checked
    `session_id` for `isinstance(str) and .strip()` and `model` only against the
    Fable denylist: neither is a format check, so a registration whose
    `sessionId` rendered as `--dangerously-skip-permissions` would have been
    spliced straight into the argv, where `-r, --resume [value]`'s OPTIONAL
    value makes "is this a value or the next flag?" the CLI's judgement call
    rather than ours. `FORBIDDEN_ARGV_FLAGS` and `--disallowedTools` could never
    have caught it: they inspect the positions this function builds, not what a
    field's CONTENT can masquerade as once emitted. Now `SESSION_ID_RE` and
    `MODEL_RE` are allowlists, both anchored on an alphanumeric first character,
    so no interpolated value can begin with `-` at all.

    ATTACHED VALUES, as defense in depth. Every option is emitted as
    `--flag=value`, so there is no free-standing value token anywhere in the
    argv: nothing can be split-parsed as a flag, and `--disallowedTools
    <tools...>`'s VARIADIC appetite cannot reach the prompt. Verified against
    the installed CLI rather than assumed -- `--output-format=NOTAFORMAT` and
    `--output-format NOTAFORMAT` both produce commander's identical
    "argument ... is invalid" rejection, which only happens if the attached form
    is really parsed. The resulting invariant is checked below and pinned by a
    test: every element between the binary and the prompt starts with `-`, and
    the prompt is always last.

    THE SEAT IS CHECKED BEFORE AN ARGV EXISTS. A Fable model, a verb the
    registration does not hold, an option with no declared branch: each is a
    Refusal here, so there is no argv to accidentally run.
    """
    if not isinstance(registration.session_id, str) or not SESSION_ID_RE.match(
            registration.session_id):
        return Refusal("session_id_malformed",
                       "ask %s names session %r, which is not a canonical session id; "
                       "refusing to splice it into an argv" % (
                           registration.ask_id, registration.session_id),
                       registration.ask_id)
    if not isinstance(registration.model, str) or not MODEL_RE.match(registration.model):
        return Refusal("model_malformed",
                       "ask %s pins model %r, which is not a well-formed model id; "
                       "refusing to splice it into an argv" % (
                           registration.ask_id, registration.model),
                       registration.ask_id)
    if any(mark in registration.model.lower() for mark in cont.FORBIDDEN_MODEL_MARKS):
        return Refusal("model_forbidden",
                       "%s is a Fable seat; headless continuations are never Fable" % (
                           registration.model), registration.ask_id)
    if not isinstance(claude_bin, str) or claude_bin.startswith("-") or not claude_bin.strip():
        return Refusal("claude_bin_malformed",
                       "%r is not a runnable binary name" % claude_bin, registration.ask_id)
    if interview.ask_id != registration.ask_id:
        return Refusal("interview_ask_mismatch",
                       "the declared interview names ask %s, the registration names %s" % (
                           interview.ask_id, registration.ask_id), registration.ask_id)
    if interview.row_key != registration.row_key:
        # The two records are written by the same pitching session about the
        # same row. If they disagree, one of them is stale or planted, and
        # "prefer whichever I happened to read second" is not a resolution -- it
        # is the resume-whatever-seems-related shape § 3.1 forbids.
        return Refusal("interview_row_mismatch",
                       "the declared interview is for row %r but the registration is for %r" % (
                           interview.row_key, registration.row_key), registration.ask_id)
    branch = interview.branch_for(option_key)
    if branch is None:
        return Refusal("branch_not_declared",
                       "option %r has no declared branch in the interview for ask %s "
                       "(declared: %r); there is no resume-whatever-seems-related here" % (
                           option_key, registration.ask_id, sorted(interview.branches)),
                       registration.ask_id)
    if branch.verb not in registration.allowed_verbs:
        return Refusal("verb_not_allowed",
                       "branch %r wants verb %r; the registered seat holds %r" % (
                           option_key, branch.verb, sorted(registration.allowed_verbs)),
                       registration.ask_id)
    prompt = render_prompt(registration, interview, branch, option_key)
    if prompt.startswith("-"):
        # The prompt is the one POSITIONAL argument. A leading dash would make
        # it an option too. `render_prompt` cannot currently produce one, which
        # is exactly why this is checked rather than assumed -- the day it can,
        # this refuses instead of silently changing what runs.
        return Refusal("prompt_malformed",
                       "the rendered prompt for ask %s begins with '-' and would parse "
                       "as an option" % registration.ask_id, registration.ask_id)
    argv = [
        claude_bin,
        "--resume=%s" % registration.session_id,
        "--model=%s" % registration.model,
        "--disallowedTools=%s" % ",".join(DENIED_TOOLS),
        "--output-format=json",
        "--print",
        prompt,
    ]
    # Enforced, not merely tested: no free-standing value token may exist
    # between the binary and the prompt, and no emitted option may be one the
    # seat is not allowed to hand itself.
    for part in argv[1:-1]:
        if not part.startswith("-"):
            return Refusal("argv_shape",
                           "argv element %r is a bare value; every option must carry its "
                           "value attached" % part, registration.ask_id)
        for flag in FORBIDDEN_ARGV_FLAGS:
            if part == flag or part.startswith(flag + "="):
                return Refusal("argv_forbidden_flag",
                               "argv would carry %r, which is outside the continuation "
                               "seat" % part, registration.ask_id)
    return argv


def _build_claude_spawn_argv(registration, claude_bin=DEFAULT_CLAUDE_BIN, new_session_id=None):
    """(typed kickoff registration) -> a FRESH `claude --session-id` argv
    LIST, or a Refusal. Runs nothing.

    CA4: this is the `harness == "claude"` (or harness-absent) half of
    `build_spawn_argv`'s dispatch, below — moved under this name UNCHANGED so
    that half's output stays byte-identical to what `build_spawn_argv` itself
    returned before this row (test-elicitation.py's
    `SeamSpawnArgvHarnessDispatch.test_the_claude_path_is_byte_identical_to_the_pre_ca4_snapshot`
    is the regression proof). Nothing in this function's BODY changed for
    CA4; only its name and who calls it did.

    THE FRESH-SPAWN SIBLING OF `build_resume_argv` (:798). A kickoff
    registration (continuation.py's `kickoff`/`ready_kickoff`, `armed/` then
    `ready/`) is close-time continuity ACROSS a wave boundary, not a resume of
    the session that wrote it -- there is no prior turn to reattach to, so the
    launch verb here is a brand-new conversation with a PRE-MINTED
    `--session-id`, and `--resume` never appears in this function's output
    (BY10 contract seam 1).

    CONFIRMED BUG, FIXED (codex second-review, post-rebase pass):
    `registration.session_id` is NOT a spare id waiting to be reused -- per
    BY9's own `session-handoff/SKILL.md` step 0 text, it is "this session's
    own id", i.e. the CLOSING session that wrote the registration. Splicing
    that value into the NEW spawn's `--session-id` would hand the fresh
    process an id that already has a transcript -- exactly the case spike S1
    (below) proved gets refused. `registration.session_id` is kept and
    format-checked below purely as an audit trail (which session registered
    this ask); the spawn gets a SEPARATE, freshly minted id, generated by
    this function unless a caller supplies one via `new_session_id` (tests
    pin a specific value this way; real callers never pass it).

    SPIKE S1 (run live for this row, recorded in the PR body): a second
    `claude --session-id <uuid>` call against an id that already has a
    transcript -- whether that transcript finished cleanly or is still live --
    is refused immediately with `Error: Session ID <uuid> is already in use.`
    on stderr and exit 1. It is a clean, synchronous error, never a silent
    attach and never observed to touch the existing transcript. That is why
    this builder does no COLLISION-RETRY logic of its own beyond minting a
    fresh id: freshness is enforced by generating a new uuid4 per call, and
    if some future caller ever mints one that theory says can't collide but
    somehow does anyway, the CLI's own fail-closed refusal is still there as
    a backstop (Q2's "error" branch, not "attach").

    ONLY ROLL MAY AUTO-FIRE. `continuation.py`'s own writer (`kickoff()`)
    already refuses to register a CHART or MERGE kickoff at all, but this
    builder does not lean on that refusal alone -- the check below reads
    `registration.auto_fire_eligible`, which this module's own
    `load_ready_registration` (below) recomputes and cross-validates from the
    stored record on every read. A hand-planted or corrupted `ready/` file
    that bypassed `kickoff()` entirely (or a SWEEP registration, which is
    validly ARMED but permanently `auto_fire_eligible: False` per BY9) still
    cannot produce a runnable argv here. This is "the seat is checked before
    an argv exists" (:826), same as the resume builder.

    Same defenses as `build_resume_argv`, minus the interview/branch machinery
    an interview-less kickoff registration has no use for: `session_id` and
    `model` are format-checked allowlists before either is spliced into the
    argv, `claude_bin` cannot be a flag in disguise, and every emitted element
    between the binary and the prompt starts with `-` and carries its value
    ATTACHED -- no free-standing token exists for anything to split-parse.
    """
    if not registration.auto_fire_eligible or registration.kickoff_type != "ROLL":
        return Refusal("kickoff_not_auto_fire_eligible",
                       "ask %s names kickoff_type %r; only an auto-fire-eligible ROLL "
                       "kickoff may produce a spawn argv, never a human-gated one" % (
                           registration.ask_id, registration.kickoff_type),
                       registration.ask_id)
    if not isinstance(registration.session_id, str) or not SESSION_ID_RE.match(
            registration.session_id):
        return Refusal("session_id_malformed",
                       "ask %s names session %r, which is not a canonical session id; "
                       "refusing to splice it into an argv" % (
                           registration.ask_id, registration.session_id),
                       registration.ask_id)
    if not isinstance(registration.model, str) or not MODEL_RE.match(registration.model):
        return Refusal("model_malformed",
                       "ask %s pins model %r, which is not a well-formed model id; "
                       "refusing to splice it into an argv" % (
                           registration.ask_id, registration.model),
                       registration.ask_id)
    if any(mark in registration.model.lower() for mark in cont.FORBIDDEN_MODEL_MARKS):
        return Refusal("model_forbidden",
                       "%s is a Fable seat; headless continuations are never Fable" % (
                           registration.model), registration.ask_id)
    if not isinstance(claude_bin, str) or claude_bin.startswith("-") or not claude_bin.strip():
        return Refusal("claude_bin_malformed",
                       "%r is not a runnable binary name" % claude_bin, registration.ask_id)
    if "kickoff" not in registration.allowed_verbs:
        return Refusal("verb_not_allowed",
                       "ask %s's registered seat holds %r, not the `kickoff` verb a "
                       "fresh-spawn kickoff registration requires" % (
                           registration.ask_id, sorted(registration.allowed_verbs)),
                       registration.ask_id)
    prompt = KICKOFF_SPAWN_PROMPT
    if prompt.startswith("-"):
        # Mirrors build_resume_argv's own check (:875): the prompt is the one
        # positional argument, and a leading dash would make it parse as an
        # option instead. KICKOFF_SPAWN_PROMPT is a fixed module constant, so
        # this can never actually trip -- checked rather than assumed, same as
        # the sibling function, so the day it stops being fixed this refuses
        # instead of silently changing what runs.
        return Refusal("prompt_malformed",
                       "the fresh-spawn prompt for ask %s begins with '-' and would "
                       "parse as an option" % registration.ask_id, registration.ask_id)
    spawn_id = new_session_id if new_session_id is not None else str(uuid.uuid4())
    if not isinstance(spawn_id, str) or not SESSION_ID_RE.match(spawn_id):
        return Refusal("new_session_id_malformed",
                       "minted spawn id %r is not a canonical session id; refusing to "
                       "splice it into an argv" % (spawn_id,), registration.ask_id)
    argv = [
        claude_bin,
        "--session-id=%s" % spawn_id,
        "--model=%s" % registration.model,
        "--disallowedTools=%s" % ",".join(DENIED_TOOLS),
        "--output-format=json",
        "--print",
        prompt,
    ]
    for part in argv[1:-1]:
        if not part.startswith("-"):
            return Refusal("argv_shape",
                           "argv element %r is a bare value; every option must carry its "
                           "value attached" % part, registration.ask_id)
        for flag in FORBIDDEN_ARGV_FLAGS:
            if part == flag or part.startswith(flag + "="):
                return Refusal("argv_forbidden_flag",
                               "argv would carry %r, which is outside the continuation "
                               "seat" % part, registration.ask_id)
        if part == "--resume" or part.startswith("--resume="):
            # Defense in depth (seam 1's own binding requirement): a fresh
            # spawn must NEVER carry --resume, even though nothing above
            # currently emits it. Enforced, not merely tested.
            return Refusal("argv_forbidden_flag",
                           "argv would carry %r; a fresh spawn may never resume" % part,
                           registration.ask_id)
    return argv


def _build_omp_spawn_argv(registration, hook_path=DEFAULT_OMP_HOOK_PATH,
                          thinking=None, launch_seat_bin=DEFAULT_LAUNCH_SEAT_BIN,
                          launch_brief=None, launch_scratch=None, launch_name=None):
    """(typed kickoff registration) -> a spawn argv LIST, or a Refusal.
    Runs nothing.

    Two doors. The default call (`launch_brief`/`launch_scratch`/`launch_name`
    all absent) is the unattended OMP start form: `sandbox-exec` wrapping
    `omp` with a mandatory `--hook`. `/usr/bin/sandbox-exec` missing
    keeps `launch_seat_omp_unattended_unsupported`; a hook path that is not
    a file is `launch_seat_omp_hook_absent`. Thinking is validated on both
    doors. The accepted interactive form is the launch-seat.sh invocation
    with pinned `--model` and `--thinking`; `--hook` is passed through when
    given.
    """
    if not registration.auto_fire_eligible or registration.kickoff_type != "ROLL":
        return Refusal("kickoff_not_auto_fire_eligible",
                       "ask %s names kickoff_type %r; only an auto-fire-eligible ROLL "
                       "kickoff may produce a spawn argv, never a human-gated one" % (
                           registration.ask_id, registration.kickoff_type),
                       registration.ask_id)
    if not isinstance(registration.model, str) or not OMP_MODEL_RE.match(registration.model):
        return Refusal("model_malformed",
                       "ask %s pins model %r, which is not a well-formed "
                       "`provider/model-name` OMP model id; refusing to splice it "
                       "into an argv" % (registration.ask_id, registration.model),
                       registration.ask_id)
    if any(mark in registration.model.lower() for mark in cont.FORBIDDEN_MODEL_MARKS):
        return Refusal("model_forbidden",
                       "%s is a Fable seat; headless continuations are never Fable" % (
                           registration.model), registration.ask_id)
    if "kickoff" not in registration.allowed_verbs:
        return Refusal("verb_not_allowed",
                       "ask %s's registered seat holds %r, not the `kickoff` verb a "
                       "fresh-spawn kickoff registration requires" % (
                           registration.ask_id, sorted(registration.allowed_verbs)),
                       registration.ask_id)
    if (not isinstance(registration.cwd, str) or not registration.cwd.strip()
            or registration.cwd.startswith("-")):
        return Refusal("cwd_malformed",
                       "ask %s names cwd %r, which is not a splice-safe path" % (
                           registration.ask_id, registration.cwd), registration.ask_id)
    if thinking is None and getattr(registration, "thinking", None) is not None:
        thinking = registration.thinking
    if thinking is None:
        return Refusal("launch_seat_thinking_required",
                       "ask %s would spawn OMP without --thinking; "
                       "launch-seat.sh requires a pinned level" % registration.ask_id,
                       registration.ask_id)
    if not isinstance(thinking, str) or thinking not in cont.VALID_OMP_THINKING_LEVELS:
        return Refusal("omp_thinking_malformed",
                       "%r is not a valid OMP thinking level" % (thinking,),
                       registration.ask_id)
    if thinking not in LAUNCH_SEAT_OMP_THINKING:
        return Refusal("launch_seat_thinking_invalid",
                       "%r is not a thinking level launch-seat.sh accepts" % (thinking,),
                       registration.ask_id)
    if launch_brief is None and launch_scratch is None and launch_name is None:
        return _build_unattended_omp_spawn_argv(registration, hook_path, thinking)
    if (not isinstance(launch_seat_bin, str) or not launch_seat_bin.strip()
            or launch_seat_bin.startswith("-")):
        return Refusal("launch_seat_argument_invalid",
                       "%r is not a runnable launch-seat.sh path" % (launch_seat_bin,),
                       registration.ask_id)
    if hook_path is not None:
        if (not isinstance(hook_path, str) or not hook_path.strip()
                or hook_path.startswith("-")):
            return Refusal("launch_seat_hook_invalid",
                           "%r is not a splice-safe hook path" % (hook_path,),
                           registration.ask_id)

    if (not isinstance(launch_brief, str) or not launch_brief.strip()
            or launch_brief.startswith("-")):
        return Refusal("launch_seat_brief_missing",
                       "ask %s has no splice-safe --brief path" % registration.ask_id,
                       registration.ask_id)
    if (not isinstance(launch_scratch, str) or not launch_scratch.strip()
            or launch_scratch.startswith("-")):
        return Refusal("launch_seat_scratch_missing",
                       "ask %s has no splice-safe --scratch path" % registration.ask_id,
                       registration.ask_id)
    if not isinstance(launch_name, str) or not launch_name.strip():
        return Refusal("launch_seat_name_missing",
                       "ask %s has no --name" % registration.ask_id, registration.ask_id)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", launch_name):
        return Refusal("launch_seat_name_invalid",
                       "%r is not a valid launch-seat.sh --name" % (launch_name,),
                       registration.ask_id)
    argv = [
        launch_seat_bin,
        "--kind", "ROLL",
        "--harness", "omp",
        "--model", registration.model,
        "--thinking", thinking,
        "--cwd", registration.cwd,
        "--brief", launch_brief,
        "--scratch", launch_scratch,
        "--name", launch_name,
    ]
    if hook_path is not None:
        argv.extend(["--hook", hook_path])
    return _finish_launch_seat_argv(argv, registration.ask_id)




def build_spawn_argv(registration, claude_bin=DEFAULT_CLAUDE_BIN, new_session_id=None,
                     omp_hook_path=DEFAULT_OMP_HOOK_PATH, omp_thinking=None,
                     launch_seat_bin=DEFAULT_LAUNCH_SEAT_BIN,
                     launch_brief=None, launch_scratch=None, launch_name=None):
    """(typed kickoff registration) -> a FRESH spawn argv LIST for whichever
    harness the registration names, or a Refusal. Runs nothing.

    CA4 (`sharpen-bridge-and-omp-seats-2026-09-04.md` must-do 9 — "the
    bridge's kickoff is harness-neutral"): this is now a thin dispatcher over
    `registration.harness`. `"claude"` (or a registration with no `harness`
    attribute at all — e.g. a `Registration` built by code from before this
    row, or the resume-path's `_registration_from_context`, which never sets
    one) goes to `_build_claude_spawn_argv`, UNCHANGED, byte-for-byte, from
    what this function itself returned before CA4 (seam 2's regression
    proof). `"omp"` goes to `_build_omp_spawn_argv`. Anything else is refused
    here rather than guessed — `continuation.py`'s own `HARNESSES` enum is
    the single source of truth this checks against, and both
    `validate_registration_fields` (write side) and `load_registration` /
    `load_ready_registration` (read side, below) already refuse an unknown
    value long before a registration reaches this function; this check is
    defense in depth, not the only gate.

    D8 (codex-review fix #3): the attribute lookup below uses `_HARNESS_UNSET`
    as the `getattr` default, and defaults to `claude` ONLY on an identity
    match against that sentinel — never on truthiness. A registration whose
    `harness` attribute genuinely does not exist defaults; a registration
    whose `harness` attribute exists and is `""`, `False`, `0`, or `None` is
    a PRESENT value outside the enum, and is refused exactly like `"grok"`
    would be, never silently coerced to `claude`.
    """
    harness = getattr(registration, "harness", _HARNESS_UNSET)
    if harness is _HARNESS_UNSET:
        harness = cont.DEFAULT_HARNESS
    if harness not in cont.HARNESSES:
        return Refusal("harness_invalid",
                       "ask %s names harness %r, which is not one of %r" % (
                           registration.ask_id, harness, list(cont.HARNESSES)),
                       registration.ask_id)
    if harness == "omp":
        return _build_omp_spawn_argv(registration,
                                     hook_path=omp_hook_path,
                                     thinking=omp_thinking,
                                     launch_seat_bin=launch_seat_bin,
                                     launch_brief=launch_brief,
                                     launch_scratch=launch_scratch,
                                     launch_name=launch_name)
    return _build_claude_spawn_argv(registration, claude_bin=claude_bin,
                                    new_session_id=new_session_id)


# --- the `ready/` reader (this module's own, BY10) --------------------------- #
# continuation.py (BY9, toolkit#215/#255) is not this row's file to modify --
# it ships `kickoff()`/`ready_kickoff()` (the ARMED-then-READY writer) but no
# read side for `ready/` yet. `loop-chain-run.sh --dry-run` still needs one, so
# it lives here instead: a second, deliberately independent reader over the
# SAME `ready/` files `load_registration` (continuation.py:670) reads for
# `registrations/`, re-validating every field this module already treats as
# untrusted at its other seams (SESSION_ID_RE, MODEL_RE, the kickoff-type/
# auto-fire cross-check) rather than trusting continuation.py's write-time
# checks alone. It intentionally does NOT replicate `load_registration`'s
# O_NOFOLLOW/dir-fd TOCTOU hardening: this reader only ever feeds a
# `--dry-run` PRINT (nothing here execs, nothing here arms), and duplicating
# that hardening a second time outside the file that owns it is exactly the
# "two copies that go stale" anti-pattern this codebase avoids elsewhere
# (see ALLOWED_VERBS, imported rather than restated, just above). A proper
# `load_ready_kickoff` belongs in continuation.py as a fast-follow; this is
# the INERT row's own honest stand-in, not a claim to have built that.
def _peek_ready_created_at(path):
    """Best-effort `createdAt` read for RANKING only -- never a validation
    result. Returns None on any parse failure, including a body that parses
    but carries no usable timestamp."""
    try:
        with open(path) as handle:
            body = json.load(handle)
    except (OSError, ValueError):
        return None
    record = body.get("registration") if isinstance(body, dict) else None
    if not isinstance(record, dict):
        return None
    return cont.parse_iso(record.get("createdAt", ""))


def load_ready_registration(root, ask_id, now=None):
    """Read one `ready/<ask_id>.json` kickoff record back as a
    `continuation.Registration`, or a Refusal. Every field is re-checked
    against this module's own allowlists (SESSION_ID_RE, MODEL_RE) and
    against `continuation.py`'s kickoff-type/auto-fire invariant -- a
    hand-planted or corrupted file is refused here exactly as a planted
    resume registration is refused elsewhere in this file, even though
    `kickoff()`/`ready_kickoff()` already validated this record once, on the
    write side, before it ever reached `ready/`.

    CONFIRMED BUG, FIXED (codex second-review): `expiresAt` was parsed and
    format-checked but never actually compared against the current time --
    a stale READY registration (its 24h TTL long past) still produced a
    runnable spawn argv. Refused now. `now=` lets a caller (tests) pin the
    comparison instant explicitly; real callers never pass it and get
    `time.time()`.
    """
    if not cont.ASK_ID_RE.match(ask_id or ""):
        return Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, "")
    directory = cont.ready_dir(root)
    path = os.path.join(directory, ask_id + ".json")
    if not os.path.isfile(path):
        return Refusal("kickoff_unbound", "no ready kickoff at %s" % path, ask_id)
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        return Refusal("registration_malformed", "%s: %s" % (path, exc), ask_id)
    return ready_registration_from_bytes(root, ask_id, raw, now=now)


def ready_registration_from_bytes(root, ask_id, raw, now=None):
    """`load_ready_registration`'s validation over bytes the caller already
    read -- for `continuation.py claim-ready`, which must build its argv from
    the same bytes its identity snapshot hashed rather than from a second read
    of the pathname (EOR32). Every check is the loader's own; only the read is
    the caller's. `root` names the `ready/` path in refusal messages."""
    now = time.time() if now is None else now
    if not cont.ASK_ID_RE.match(ask_id or ""):
        return Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, "")
    path = os.path.join(cont.ready_dir(root), ask_id + ".json")
    try:
        body = json.loads(raw)
    except ValueError as exc:
        return Refusal("registration_malformed", "%s: %s" % (path, exc), ask_id)

    def malformed(why):
        return Refusal("registration_malformed", "%s: %s" % (path, why), ask_id)

    if not isinstance(body, dict) or body.get("version") != 1:
        return malformed("unknown version %r" % (body.get("version") if isinstance(body, dict) else body))
    record = body.get("registration")
    if not isinstance(record, dict):
        return malformed("missing registration body")
    for name in ("askId", "rowKey", "repo", "cwd", "sessionId", "expiresAt",
                 "allowedVerbs", "model"):
        if name not in record:
            return malformed("missing field %r" % name)
    if record["askId"] != ask_id:
        return malformed("names askId %r, not this file's own %r" % (record["askId"], ask_id))
    if record.get("phase") != "ARMED":
        # ready_kickoff() only ever renames an ARMED file into ready/ verbatim
        # -- a file in ready/ that does not say ARMED never went through the
        # real writer.
        return malformed("phase %r is not the ARMED-then-published shape "
                         "ready_kickoff() writes" % record.get("phase"))
    verbs = record["allowedVerbs"]
    if not isinstance(verbs, list) or not all(isinstance(v, str) for v in verbs):
        return malformed("allowedVerbs must be a list of strings")
    session_id = record["sessionId"]
    if not isinstance(session_id, str) or not SESSION_ID_RE.match(session_id):
        return Refusal("session_id_malformed",
                       "%s names session %r, which is not a canonical session id" % (
                           path, session_id), ask_id)
    # CA4 seam 1/3: this reader's own echo of the harness the write side
    # (continuation.py's `kickoff()`) stamped in. A missing key is every
    # `ready/` record `kickoff()` wrote before this row -- backward compat,
    # defaults to `claude` -- but a NAMED value outside the closed enum is
    # refused here exactly like an unknown kickoffType is below, same
    # "re-validate rather than trust the writer" posture this reader already
    # takes for every other field. Read BEFORE the model check immediately
    # below: which model-id shape is well-formed depends on the harness (D6 —
    # codex-review fix #1), so the harness must be known first.
    harness = record.get("harness", cont.DEFAULT_HARNESS)
    if not isinstance(harness, str) or harness not in cont.HARNESSES:
        return Refusal("harness_invalid",
                       "%s names unknown harness %r" % (path, harness), ask_id)
    model = record["model"]
    model_re = OMP_MODEL_RE if harness == "omp" else MODEL_RE
    if not isinstance(model, str) or not model_re.match(model):
        return Refusal("model_malformed",
                       "%s pins model %r, which is not a well-formed model id "
                       "for harness %r" % (path, model, harness), ask_id)
    if any(mark in model.lower() for mark in cont.FORBIDDEN_MODEL_MARKS):
        return Refusal("model_forbidden",
                       "%s pins %s; headless continuations are never Fable" % (
                           path, model), ask_id)
    kickoff_type = record.get("kickoffType", "")
    if kickoff_type and kickoff_type not in cont.KICKOFF_TYPES:
        return Refusal("kickoff_type_invalid",
                       "%s names unknown kickoff type %r" % (path, kickoff_type), ask_id)
    auto_fire_eligible = record.get("autoFireEligible", False)
    if not isinstance(auto_fire_eligible, bool):
        return malformed("autoFireEligible must be a boolean")
    if auto_fire_eligible != (kickoff_type in cont.AUTO_FIRE_KICKOFF_TYPES):
        return Refusal("kickoff_auto_fire_invalid",
                       "%s has an invalid auto-fire policy for %r" % (path, kickoff_type), ask_id)
    expires_at = record["expiresAt"]
    if not isinstance(expires_at, str) or cont.parse_iso(expires_at) is None:
        return malformed("expiresAt %r is not a timezone-aware ISO-8601 stamp" % expires_at)
    expires_at_epoch = cont.parse_iso(expires_at)
    if expires_at_epoch <= now:
        return Refusal("registration_expired",
                       "%s expired at %s (now %.0f seconds later); refusing to spawn "
                       "against a stale kickoff" % (path, expires_at, now - expires_at_epoch),
                       ask_id)
    if not isinstance(record["cwd"], str) or not os.path.isdir(record["cwd"]):
        return Refusal("registration_cwd_missing",
                       "registered cwd %r no longer exists" % record.get("cwd"), ask_id)
    return cont.Registration(
        ask_id=ask_id, row_key=record["rowKey"], repo=record["repo"], cwd=record["cwd"],
        session_id=session_id, expires_at=cont.parse_iso(expires_at), allowed_verbs=tuple(verbs),
        model=model, created_at=record.get("createdAt", ""), kickoff_type=kickoff_type,
        auto_fire_eligible=auto_fire_eligible, harness=harness,
        thinking=record.get("thinking"))


def newest_ready_registration(root, now=None):
    """(ask_id, Registration-or-Refusal) for the newest file in
    continuation.py's `ready/` lane, ranked by the record's own `createdAt`
    (a file too malformed to parse falls back to its mtime for ranking, so a
    corrupted-but-genuinely-newest file still wins the slot and is SURFACED
    by `load_ready_registration` as a Refusal, rather than silently shadowed
    by an older, valid one). Returns None when `ready/` holds no candidate
    file at all -- a state distinct from every record being refused.
    `now=` passes through to `load_ready_registration`'s expiry check.
    """
    best_id = newest_ready_id(root)
    if best_id is None:
        return None
    return best_id, load_ready_registration(root, best_id, now=now)


def newest_ready_id(root):
    """The ask id `newest_ready_registration` would load, ranked the same way,
    or None when `ready/` holds no candidate file. Resolves the id only; it
    reads no record for anything but ranking."""
    directory = cont.ready_dir(root)
    if not os.path.isdir(directory):
        return None
    best_id, best_key = None, None
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        candidate = name[:-len(".json")]
        if not cont.ASK_ID_RE.match(candidate):
            continue
        path = os.path.join(directory, name)
        created = _peek_ready_created_at(path)
        try:
            key = created if created is not None else os.stat(path).st_mtime
        except OSError:
            continue
        if best_key is None or key > best_key:
            best_id, best_key = candidate, key
    return best_id


def _registration_from_context(context):
    """Rebuild the typed registration from the payload context stage 1 handed
    us, rather than reading the file a second time: that read is the one stage 1
    validated, and a second read is a second chance to disagree with it.
    `expires_at` is not in the context and the builder never reads it — the TTL
    is stage 1's gate and it has already been applied twice by the time a
    payload runs (at claim, and again on a fresh clock immediately before)."""
    return cont.Registration(
        ask_id=context["askId"], row_key=context["rowKey"], repo=context["repo"],
        cwd=context["cwd"], session_id=context["sessionId"], expires_at=0.0,
        allowed_verbs=tuple(context["allowedVerbs"]), model=context["model"],
        created_at="")


def _subprocess_runner(argv, cwd=None, env=None, timeout=None):
    """The production adapter behind the argv seam. A LIST and no shell: a
    declared prompt is a prompt, and there is no interpreter between here and
    exec that could read it as anything else."""
    try:
        return subprocess.call(argv, cwd=cwd, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        sys.stderr.write("elicitation: resume for %s exceeded its remaining TTL budget (%ss) "
                         "and was killed\n" % (cwd, timeout))
        return 1
    except OSError as exc:
        sys.stderr.write("elicitation: cannot exec %r: %s\n" % (argv[0], exc))
        return 1


def resume_env(context, branch, interview):
    """The resumed session's environment: stage 1's `LKC_*` convention, plus what
    the declared tree adds. Values only, no instructions."""
    env = dict(os.environ)
    env.update({
        "LKC_ASK_ID": context["askId"],
        "LKC_ROW_KEY": context["rowKey"],
        "LKC_REPO": context["repo"],
        "LKC_SESSION_ID": context["sessionId"],
        "LKC_MODEL": context["model"],
        "LKC_OPTION_KEY": context["optionKey"],
        "LKC_ALLOWED_VERBS": " ".join(context["allowedVerbs"]),
        "LKC_CONTINUATION_ID": context["continuationId"],
        "LKC_ATTEMPT": str(context["attempt"]),
        "LKC_ANSWER_HASH": context["answerHash"],
        "LKC_CONSUMER": context["consumer"],
        "LKC_VERB": branch.verb,
        "LKC_INTERVIEW_DEPTH": str(interview.depth),
        "LKC_FOLLOWUP_COUNT": str(len(branch.follow_ups)),
    })
    return env


def lease_budget(context, margin=None, clock=None):
    """How long the resumed child may live: whatever is left of the lease THIS
    consumer holds, less a safety margin, and never more than stage 1's TTL
    budget. Returns seconds, or a Refusal.

    THE HOLE THIS CLOSES (codex second review of PR #227, finding 2 --
    BLOCKING, reproduced before fixing; see the PR body for the run). Stage 1
    sized its lease for a payload that finishes in MILLISECONDS: `stamp-receipt`
    writes one file. It bounded the child by the TTL (hours) for a watcher and
    by nothing at all for a scheduled session, because with that payload the
    lease could not lapse mid-flight. Stage 2 introduces a payload that is a
    whole headless model session, and the same arithmetic stops holding: a
    resume running longer than `LK_CONTINUATION_LEASE_SECS` lets the lease
    expire underneath it, `CasStore.claim` then hands the row to the next
    consumer, and TWO live `claude --resume` processes exist for one ask.
    `finish()` catches it afterwards (`lease_lost`, yellow) -- but detecting a
    double-act is not the guarantee this row is contracted to provide.

    So the child is bounded by the LEASE, not the TTL. The consequence is named
    rather than buried: a continuation cannot outlive its lease, so work needing
    longer needs a longer `LK_CONTINUATION_LEASE_SECS` (or lease renewal, which
    is real machinery and is not this row's) -- and until then it is killed,
    which is the failure this subsystem is allowed to have. Running two is not.
    """
    margin = LEASE_SAFETY_MARGIN_SECS if margin is None else float(margin)
    now = (time.time if clock is None else clock)()
    ask_id = context["askId"]
    try:
        state = cont.CasStore(context["_root"]).read(ask_id)
    except ContinuationError as exc:
        return Refusal("lease_unreadable",
                       "cannot read the lease for ask %s: %s" % (ask_id, exc),
                       ask_id, severity="yellow")
    # A pre-flight double-act guard that costs one read: if the row we are about
    # to run for is no longer the row we claimed, someone already took it.
    if state.continuation_id != context["continuationId"]:
        return Refusal("lease_lost",
                       "ask %s was claimed by another consumer before this payload "
                       "started; refusing to run a second resume" % ask_id,
                       ask_id, severity="yellow")
    if state.lease_expires_at is None:
        return Refusal("lease_missing",
                       "ask %s holds no lease; refusing to start an unbounded resume" % ask_id,
                       ask_id, severity="yellow")
    budget = state.lease_expires_at - margin - now
    ttl_budget = context.get("_deadlineSecs")
    if ttl_budget is not None:
        budget = min(budget, float(ttl_budget))
    if budget <= 0:
        return Refusal("lease_budget_exhausted",
                       "ask %s has %.3fs of lease left after a %.0fs safety margin; a resume "
                       "started now could outlive the lease and be raced" % (
                           ask_id, state.lease_expires_at - now, margin),
                       ask_id, severity="yellow")
    return budget


def resume_payload(interview, runner=None, claude_bin=DEFAULT_CLAUDE_BIN, lease_margin=None,
                   clock=None):
    """The third adapter at stage 1's payload seam (its D9 reserved this slot
    for exactly this). Returns the callable `run_once` invokes once it has won
    the CAS — so exactly-once is stage 1's property, unchanged, and this module
    inherits it rather than re-implementing it.

    `runner` is injected. The default execs; the fixtures record. That is what
    makes the argv provable without a live model.
    """
    runner = _subprocess_runner if runner is None else runner

    def run(context):
        registration = _registration_from_context(context)
        argv = build_resume_argv(registration, interview, context["optionKey"],
                                 claude_bin=claude_bin)
        if isinstance(argv, Refusal):
            # Fails CLOSED: nothing is spawned, the refusal is durable under its
            # own code, and stage 1 will additionally book this as a payload
            # failure (which costs one of the ask's chain attempts). See the
            # PR's D5 — the tapped option is only known AFTER stage 1 validates
            # the envelope, so an undeclared branch cannot be a pre-claim
            # refusal without validating the envelope twice.
            cont.record_alert(context["_root"], argv, context["consumer"])
            return 1
        # The child is bounded by the LEASE, not by stage 1's TTL budget alone.
        # See `lease_budget` for the race this closes.
        budget = lease_budget(context, margin=lease_margin, clock=clock)
        if isinstance(budget, Refusal):
            cont.record_alert(context["_root"], budget, context["consumer"])
            return 1
        branch = interview.branches[context["optionKey"]]
        return int(runner(argv, cwd=context["cwd"],
                          env=resume_env(context, branch, interview),
                          timeout=budget))

    return run


# --- the orchestration ------------------------------------------------------- #
def dispatch_once(*, root, ask_id, consumer="watcher", runner=None,
                  claude_bin=DEFAULT_CLAUDE_BIN, now=None, clock=None, cap=None,
                  lease_secs=None, skew=None, lease_margin=None):
    """Registration -> declared tree -> tap-or-text -> resume-or-re-pitch, for
    exactly one ask. Every consumer calls this; the tap half is stage 1's
    `run_once` with the resume payload plugged in, so the CAS, the lease, the
    chain breaker and the TTL are the same ones, not a second copy."""
    now = time.time() if now is None else float(now)
    if consumer not in cont.CONSUMERS:
        raise ContinuationError("consumer must be one of %r" % (cont.CONSUMERS,))

    def refuse(refusal):
        cont.record_alert(root, refusal, consumer)
        return cont.Outcome(cont.EXIT_REFUSED, "refused", refusal.message, refusal)

    if not cont.ASK_ID_RE.match(ask_id or ""):
        return refuse(Refusal("ask_id_malformed", "%r is not a herald record id" % ask_id, ""))

    # Both halves need the typed registration, and both fail closed without one:
    # § 3.1's "invalid, stale or unbound -> park, never a generic spawn" is the
    # first gate on either path, before anything looks at what landed.
    registration = cont.load_registration(root, ask_id, now)
    if isinstance(registration, Refusal):
        return refuse(registration)
    interview = load_interview(root, ask_id)
    if isinstance(interview, Refusal):
        return refuse(interview)

    kind = _response_kind(root, ask_id)
    if isinstance(kind, Refusal):
        return refuse(kind)

    if kind == "tap":
        return cont.run_once(
            root=root, ask_id=ask_id, consumer=consumer,
            payload=resume_payload(
                interview, runner=runner, claude_bin=claude_bin,
                lease_margin=lease_margin, clock=clock),
            now=now, clock=clock, cap=cap, lease_secs=lease_secs, skew=skew)

    if kind == "text":
        note = _latest_note(root, ask_id, now=now, skew=skew)
        if isinstance(note, Refusal):
            return refuse(note)
        if note is None:
            return cont.Outcome(cont.EXIT_YIELDED, "no_response",
                                "nothing has landed for %s" % ask_id)
        repitch = plan_repitch(root, registration, note)
        if isinstance(repitch, Refusal):
            return refuse(repitch)
        _, created = record_repitch(root, repitch)
        if not created:
            return cont.Outcome(cont.EXIT_YIELDED, "already_repitched",
                                "the re-pitch for note %d of ask %s is already recorded" % (
                                    note["index"], ask_id))
        return cont.Outcome(EXIT_REPITCHED, "re_pitched",
                            "ask %s got text, not a tap; a binding election is owed and "
                            "nothing was acted on" % ask_id)

    return cont.Outcome(cont.EXIT_YIELDED, "no_response", "nothing has landed for %s" % ask_id)


def plan(root, ask_id, now=None, claude_bin=DEFAULT_CLAUDE_BIN):
    """What `dispatch_once` WOULD do, computed without doing any of it. The CLI's
    default, and the reason a stray invocation of this file is not an arming
    event. Returns a dict, or a Refusal."""
    now = time.time() if now is None else float(now)
    registration = cont.load_registration(root, ask_id, now)
    if isinstance(registration, Refusal):
        return registration
    interview = load_interview(root, ask_id)
    if isinstance(interview, Refusal):
        return interview
    kind = _response_kind(root, ask_id)
    if isinstance(kind, Refusal):
        return kind
    out = {"askId": ask_id, "rowKey": registration.row_key, "response": kind,
           "wouldAct": False, "armed": False}
    if kind == "text":
        note = _latest_note(root, ask_id, now=now)
        if isinstance(note, Refusal):
            return note
        out["wouldRePitch"] = True
        out["noteIndex"] = None if note is None else note["index"]
    elif kind == "tap":
        out["note"] = ("the argv is only built after stage 1 validates the envelope; "
                       "run `argv --option-key <key>` to see one")
    return out


# --- CLI --------------------------------------------------------------------- #
def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        prog="elicitation.py",
        description="Stage-2 elicitation semantics (nothing armed; plan-only by default).")
    sub = parser.add_subparsers(dest="command", required=True)

    declare = sub.add_parser("declare", help="write the branch declaration for one ask")
    declare.add_argument("--ask-id", required=True)
    declare.add_argument("--row-key", required=True)
    declare.add_argument("--from-file", required=True,
                         help='JSON: {"depth": 2, "branches": {"<key>": {...}}}')

    show = sub.add_parser("argv", help="print the resume argv for one option, without running it")
    show.add_argument("--ask-id", required=True)
    show.add_argument("--option-key", required=True)

    show_spawn = sub.add_parser(
        "spawn-argv",
        help="print the fresh-spawn argv for a READY kickoff registration, without running it")
    show_spawn.add_argument(
        "--ask-id", default=None,
        help="operate on this ask id's ready/ record instead of the newest one")

    run = sub.add_parser("dispatch", help="dispatch one ask (plan-only unless --exec)")
    run.add_argument("--ask-id", required=True)
    run.add_argument("--consumer", choices=cont.CONSUMERS, default="watcher")
    run.add_argument("--exec", dest="do_exec", action="store_true",
                     help="actually run the continuation. Off by default: this file "
                          "arms nothing, and running a model is opt-in per invocation.")

    args = parser.parse_args(argv)
    root = cont._default_root()

    try:
        if args.command == "declare":
            with open(args.from_file) as handle:
                tree = json.load(handle)
            if not isinstance(tree, dict):
                sys.stderr.write("elicitation: --from-file must hold a JSON object\n")
                return cont.EXIT_USAGE
            fields = {"ask_id": args.ask_id, "row_key": args.row_key,
                      "depth": tree.get("depth"), "branches": tree.get("branches")}
            refusal = validate_interview_fields(fields)
            if refusal is not None:
                sys.stderr.write("elicitation: %s: %s\n" % (refusal.code, refusal.message))
                return cont.EXIT_USAGE
            print(write_interview(root, fields))
            return 0

        if args.command == "argv":
            registration = cont.load_registration(root, args.ask_id, time.time())
            if isinstance(registration, Refusal):
                sys.stderr.write("elicitation: %s: %s\n" % (
                    registration.code, registration.message))
                return cont.EXIT_USAGE
            interview = load_interview(root, args.ask_id)
            if isinstance(interview, Refusal):
                sys.stderr.write("elicitation: %s: %s\n" % (interview.code, interview.message))
                return cont.EXIT_USAGE
            built = build_resume_argv(registration, interview, args.option_key)
            if isinstance(built, Refusal):
                sys.stderr.write("elicitation: %s: %s\n" % (built.code, built.message))
                return cont.EXIT_USAGE
            print(json.dumps(built, indent=2))
            return 0

        if args.command == "spawn-argv":
            if args.ask_id:
                registration = load_ready_registration(root, args.ask_id)
            else:
                found = newest_ready_registration(root)
                if found is None:
                    sys.stderr.write(
                        "elicitation: no READY kickoff registration in %s\n" %
                        cont.ready_dir(root))
                    return cont.EXIT_USAGE
                _, registration = found
            if isinstance(registration, Refusal):
                sys.stderr.write("elicitation: %s: %s\n" % (
                    registration.code, registration.message))
                return cont.EXIT_USAGE
            built = build_spawn_argv(registration)
            if isinstance(built, Refusal):
                sys.stderr.write("elicitation: %s: %s\n" % (built.code, built.message))
                return cont.EXIT_USAGE
            print(json.dumps(built, indent=2))
            return 0

        if not args.do_exec:
            planned = plan(root, args.ask_id)
            if isinstance(planned, Refusal):
                sys.stderr.write("elicitation: %s: %s\n" % (planned.code, planned.message))
                return cont.EXIT_USAGE
            print(json.dumps(planned, indent=2))
            sys.stderr.write("elicitation: plan-only; pass --exec to run the continuation\n")
            return EXIT_PLANNED

        outcome = dispatch_once(
            root=root, ask_id=args.ask_id, consumer=args.consumer, now=time.time(),
            cap=cont._env_float("LK_CONTINUATION_CHAIN_CAP", cont.DEFAULT_CHAIN_CAP),
            lease_secs=cont._env_float("LK_CONTINUATION_LEASE_SECS", cont.DEFAULT_LEASE_SECS),
            skew=cont._env_float("LK_CONTINUATION_SKEW_SECS", None))
    except ContinuationError as exc:
        sys.stderr.write("elicitation: %s\n" % exc)
        return cont.EXIT_USAGE
    except (OSError, ValueError) as exc:
        sys.stderr.write("elicitation: %s\n" % exc)
        return cont.EXIT_USAGE
    sys.stderr.write("elicitation: %s [%s] %s\n" % (args.ask_id, outcome.kind, outcome.detail))
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
