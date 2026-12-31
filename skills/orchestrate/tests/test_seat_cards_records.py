import pytest
import os
import re
import subprocess
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
CHECKIN_ABS = "/Users/andrew/claude-toolkit/scripts/checkin.sh"
TOOLKIT_ABS = CHECKIN_ABS.removesuffix("/scripts/checkin.sh")
# The ROLL and director cards name the checkout home-relative; CHART and MERGE do not.
CHECKIN_HOME = "~/claude-toolkit/scripts/checkin.sh"
CHART_QUEUE = ROOT / "skills" / "chart-wave" / "references" / "14-step-4-write-queue.md"
CHART_CEREMONY = (
    ROOT / "skills" / "chart-wave" / "references" / "00-ceremony-and-merge-class.md"
)
ROLL_CARD = Path(
    os.environ.get(
        "ROLL_CARD_PATH",
        str(ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "roll.md"),
    )
)
ORCHESTRATE_SKILL = ROOT / "skills" / "orchestrate" / "SKILL.md"
CHART_CARD = Path(
    os.environ.get(
        "CHART_CARD_PATH",
        str(ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "chart.md"),
    )
)
DIRECTOR_CARD = Path(
    os.environ.get(
        "DIRECTOR_CARD_PATH",
        str(ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "director.md"),
    )
)
DIRECTOR_SEAT = ROOT / "skills" / "orchestrate" / "references" / "director-seat.md"
BRIEF_CONVENTION = ROOT / "skills" / "orchestrate" / "references" / "brief-convention.md"


BOUNDED_EXPERIMENT_CARD = (
    ROOT
    / "skills"
    / "orchestrate"
    / "references"
    / "seat-cards"
    / "bounded-experiment.md"
)
MERGE_SWEEP_CARD = (
    ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "merge-sweep.md"
)
SECOND_HARNESS_FORM = Path(
    os.environ.get(
        "SECOND_HARNESS_FORM_PATH",
        str(ROOT / "skills" / "orchestrate" / "references" / "second-harness-builder-form.md"),
    )
)
SECOND_HARNESS_SEAT_FORM = (
    ROOT / "skills" / "orchestrate" / "references" / "second-harness-seat-form.md"
)
LAUNCH_SEAT_SKILL = Path(
    os.environ.get(
        "LAUNCH_SEAT_SKILL_PATH",
        str(ROOT / "skills" / "launch-seat" / "SKILL.md"),
    )
)
PROBE_AS_SCRIPT_RULE = "Probes are script files: Write at a literal absolute path, run exactly `bash /abs/x.sh > /abs/out.txt 2>&1`, Read the output."
BUILDER_BRIEF_TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "builder-brief-template.md"
HANDOFF_PACKET_TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "handoff-packet-template.md"
MEMBERSHIP_RULE = (
    "This file and the files its JIT: lines name are the whole ROLL card. Text it "
    "cites by `<file>.md § <Heading>` is a tool's artifact, owned and tested by that "
    "tool; no second policy file exists."
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _seat_card import corpus_from, jit_lines, jit_targets  # noqa: E402
from _seat_card import section as card_section  # noqa: E402


def _roll() -> str:
    """The ROLL card as one text: the core plus the JIT files it names."""
    return corpus_from(ROLL_CARD)


def _roll_jit(name: str) -> str:
    return (ROLL_CARD.parent / name).read_text(encoding="utf-8")


# The core's three JIT lines, each with the section that must hold it.
ROLL_JIT_LINES = (
    (
        "Stop rules",
        "JIT: at WRAP (the watcher's <scratch>/WRAP, or your spawn_ledger.py read at "
        "or past the WRAP line) read [roll-wrap.md](roll-wrap.md) § Stop rules in "
        "full before any other action; it is the rest of this section.",
    ),
    (
        "Stop rules",
        "JIT: when \"packet final: <path>\" arrives over SendMessage, read "
        "[roll-retire.md](roll-retire.md) § Retirement before any other action.",
    ),
    (
        "Close receipt",
        "JIT: when you observe the wave complete (its last row lands, or a handoff "
        "you adopt is already complete), read [roll-close.md](roll-close.md) "
        "§ Close receipt before writing handoff-<seat>.txt.",
    ),
)
# Text only a JIT file may carry: the continuation launch (WRAP), the
# retirement call (packet final) and the CLOSE launch (wave close).
JIT_ONLY_FORMS = ("--kind continuation", "accept-handoff", "--kind CLOSE")
SIZE_PINS = ROOT / "scripts" / "ci" / "size-pins.tsv"
ROLL_CARD_FILES = ("roll.md", "roll-wrap.md", "roll-retire.md", "roll-close.md")
# The 2026-10-30 baseline predates RCB1 and SD1; the ticket's required text measures 549 bytes; review-round fixes add 118 bytes.
# The update from main combined both changes to roll.md and added 59 bytes (owner election, 2026-12-12).
ROLL_SPLIT_CAP = 33_649 + 550 + 118 + 59



def _flat(text: str) -> str:
    return " ".join(text.split())


# A paragraph is a run of lines up to a blank line, a heading or the next list
# item, with whitespace folded.
LIST_ITEM_RE = re.compile(r"(?:[-*+]|\d+[a-z]?[.)])\s")
HEADING_RE = re.compile(r"#{1,6}\s")


def _paragraphs(text: str) -> list[str]:
    found: list[str] = []
    is_open = False
    for line in text.splitlines():
        line = _flat(line)
        if not line or HEADING_RE.match(line):
            is_open = False
        elif is_open and not LIST_ITEM_RE.match(line):
            found[-1] += " " + line
        else:
            found.append(line)
            is_open = True
    return found


def assert_paragraph(path: Path, paragraph: str, why: str) -> None:
    """The file holds this exact paragraph, so any sentence added to it,
    removed from it or changed in it fails."""
    count = _paragraphs(path.read_text(encoding="utf-8")).count(paragraph)
    assert count == 1, f"{path.name}: {why} (exact paragraph found {count} times)"


# The text every statement of the refusal rule shares: what counts as a refusal
# and what to do when a block's kind is unclear, once in each file, and the only
# exception, beside each statement.
REFUSAL_LAYERS = (
    "A denial is a refusal whatever layer enforces it, a sandbox included. Only a block "
    "that says nothing about permission, such as a path or a network address outside the "
    "sandbox's envelope, may be widened, and only by the thread that delegated the work."
)
REFUSAL_KIND = (
    "When the delegating session cannot tell which kind a block is, it treats it as a refusal."
)
REFUSAL_EXCEPTION = (
    "The only exception is one specific command or form that the refusal's own text gives as "
    "the way to proceed, and never a `!` command, a sandbox override, or a settings, permission "
    "or allowlist change; a command or form it names only to forbid, and general advice to use "
    "other tools, are no exception."
)

# The paragraphs that hold the refusal, live checkout and refused probe rules.
ROLL_OPENING = (
    "`/orchestrate` driver. Throughput seat: Opus 5.5 `claude-opus-5-5`; it is "
    "natively 1M and never takes a `[1m]` suffix. Launch and watch with the same quoted "
    "id. Open ritual: pull no live checkout; it moves only on the operator's word or a "
    "grant the packet names, after green main, old commit recorded, then checked. Print "
    "the seat line first: model id + variant, worktree + branch, cmux ref, `hook loaded` evidence "
    "from `managed_hook_prereq.py`'s `prereq_state` line. Writes briefs, launches "
    "builders (`launch-seat.sh` is interactive-only — an unattended caller "
    "never routes through it), runs review lanes, opens draft PRs, ledgers everything. "
    "Never builds in-context. Cleanup: after `merge-pr.sh` succeeds, run the "
    "`roll-land.sh` plan's non-force `git worktree remove` lines for the row's roots in "
    "`<scratch>/lane-roots.tsv` (the only source; never a glob), one per call with the "
    "literal path, skipping and naming any root that is dirty or has an open PR."
)
CHART_OPENING = (
    "`chart-wave` judgment seat. A 1M-context id, never STANDARD: either an id ending in "
    "the exact `[1m]` suffix (Fable 5.2 `claude-fable-5-2[1m]`) or one of the launcher's "
    "natively-1M ids (`claude_context_window` / `claude_model_has_1m_window` in "
    "`scripts/launch-seat.sh`, e.g. `claude-opus-5-5`, which never takes `[1m]`) if Fable "
    "is unavailable — the 2026-09-28 one-seat election: a watched CHART runs end to end, "
    "including its own close, in one seat. Open ritual: pull no live checkout. The "
    "checkout that runs the seats moves only on the operator's word, or under a grant "
    "that the seat's packet names, after main is green on that commit, with the old "
    "commit recorded first and a check after. Print the seat line first: model id + variant, worktree + branch, cmux ref, `hook "
    "loaded` evidence from `managed_hook_prereq.py`'s `prereq_state` line (the hook is "
    "per-tool-call, not a standing process). Propose rows; ROLL certifies. Live `gh` "
    "census first; re-verify probes older than 48h. The survey reads open ledger tickets "
    f"(`python3 {TOOLKIT_ABS}/scripts/ledger --json query --type ticket "
    "--status open --all`) beside the roadmap files that still hold older markdown "
    "tickets (replaces a roadmap-only survey)."
)
DIRECTOR_OPENING = (
    "Interactive supervisory seat over CHART / ROLL / SWEEP / MERGE drivers. Does not "
    "build, does not review, does not substitute for a driver's own delegations. Pinned "
    "high-tier model (Opus 5 / Sol / Grok 4.6). Open ritual: pull no live checkout. The "
    "checkout that runs the seats moves only on the operator's word, or under a grant "
    "that the seat's packet names, after main is green on that commit, with the old "
    "commit recorded first and a check after. Print the seat line first: model id + "
    "variant, worktree + branch, cmux ref, `hook loaded` evidence from "
    "`managed_hook_prereq.py`'s `prereq_state` line (the hook is per-tool-call, not a "
    "standing process). Count live OMP builders with `pgrep -f 'omp -p' | wc -l` (never "
    "print process args, which leak prompts). Never `pkill -f 'omp -p'` / `killall` — "
    "sibling lanes share the command shape; kill only a pid you created."
)
MERGE_SWEEP_OPENING = (
    "MERGE: attended sitting that merges already-READY PRs in binding order. SWEEP: "
    "parking-lot reconciliation; it ships nothing. Open ritual: pull no live checkout. "
    "The checkout that runs the seats moves only on the operator's word, or under a "
    "grant that the seat's packet names, after main is green on that commit, with the old "
    "commit recorded first and a check after. Print the seat line first (model id + variant, worktree + branch, cmux ref, "
    "`hook loaded` evidence from `managed_hook_prereq.py`'s `prereq_state` line). No "
    "builders."
)
DIRECTOR_SEAT_OPENING = (
    "- At seat open, pull no live checkout. The checkout that runs the seats moves only "
    "on the operator's word, or under a grant that the seat's packet names, after main is "
    "green on that commit, with the old commit recorded first and a check after."
)
REFUSED_BRIEF_WRITE = (
    "- **Refused writes:** A brief write refused by a guard, classifier or permission "
    "rule is final: do not write it again in other words, in parts or with another tool, "
    f"session or subagent. {REFUSAL_EXCEPTION} Report it and go "
    "on with the rest. A permission prompt a person can still answer is not a refusal; "
    f"their no is. {REFUSAL_LAYERS} {REFUSAL_KIND}"
)
ROLL_REFUSED_PROBE = (
    "A builder's mutation table stands in for a refused reviewer probe only when all "
    "hold: a seat that did not build the change ran it red then green at the exact head, "
    "before the refusal; the reviewer ran the covering tests; both families approve with "
    "no open bug; CI is green; the director reads the table and agrees; PR body and merge "
    "notice name the gap. Never for guard, closure, merge-path or review-tool code, or "
    "live reach."
)
ROLL_EXECUTED_REVIEW = (
    "**Executed-review floor.** The first round of every code row requires at least one "
    "review that ran the suite covering the touched files and verified at least one "
    "targeted mutation. Reviewer mutations MUST use a scratch copy. A Claude empirical "
    "reviewer or a Codex lane with exec and workspace-write on a scratch copy can provide "
    "that review; a read-only Codex review cannot. If the cross-family reviewer cannot "
    "execute the suite, keep the Claude empirical review in the first round. Outside the "
    "exception above do not merge a code row without a review that ran the suite and "
    "verified a targeted mutation, including after review convergence or a correctness "
    "waiver."
)
ROLL_REFUSAL = (
    "**A guard, classifier or permission refusal is final**, reads too: no rerun as a "
    f"script, reworded, split or by another tool, session or subagent. {REFUSAL_EXCEPTION} "
    "Report it and go on. A prompt a person can still answer is not a "
    f"refusal; their no is. {REFUSAL_LAYERS} {REFUSAL_KIND} Guards deny COMPOUND lines: one command per call. Probe "
    "backups: session scratchpad, not `/tmp`."
)
ROLL_POST_MERGE = (
    "After a merge exits 0 under `--match-head-commit`, run the confirming `gh pr view` "
    "as a bare call. If the confirm is denied, still launch CLOSE; the successful merge "
    "is authoritative and the denied read does not block close."
)
DIRECTOR_OWED_LOG = (
    "2. Read each supervised seat's `<watch scratch>/owed.log` (the `watcher_scratch=` "
    "its launch printed): an unattended seat's guard asks land there as denials, one line "
    "each (time, reason, command). Keep a per-seat line count in "
    "`<scratch>/owed-seen.tsv` (seat label, lines read); for each line past it, tell that "
    "seat (`SendMessage`) that the denied step is final: it is not rerun as a script, "
    "reworded, split or done with another tool, session or subagent, and the seat "
    f"reports it and goes on with the rest. {REFUSAL_EXCEPTION} A "
    f"permission prompt a person can still answer is not a refusal; their no is. {REFUSAL_LAYERS} {REFUSAL_KIND} Then "
    "update the count. Name each nudge in this tick's log line. Then read each watched "
    "seat's `<watch scratch>/pane-episodes.log`, attended or not: the launcher's watcher "
    "writes it, and `owed.log` never holds its lines. Each line's second field is "
    "`pane_blocked`, `pane_unknown` or `pane_clear`, and its third field is the "
    "workspace, the reason name, a prompt key and a detail. A line whose workspace field "
    "is `lineage` or `watcher` names the watcher's lineage scan (a successor pane may be "
    "unscanned) or the watcher itself (it cannot read its own pane status), and is read "
    "like a pane. The last such line per workspace is that pane's state: after "
    "`pane_blocked` (a dialog waits on a human) or `pane_unknown` (the pane cannot be "
    "read) the tick counts the seat as blocked, not idle, names it with the reason in "
    "this tick's log line, and does not relaunch it. In unattended mode a `pane_blocked` "
    "line whose reason is `permission_dialog` is answered in the same tick, never left "
    "open. A `permission_auto_deny` line is never answered by key: its countdown can "
    "expire between `read-screen` and `send-key`, and a key sent after that lands in the "
    "seat's input, not the dialog, so the tick lets the countdown deny it, names it in "
    "this tick's log line, and handles its `pane_clear` line as below. A keystroke goes "
    "only to the surface the seat's launch recorded, addressed by UUID, never by a short "
    "ref: cmux reuses short refs, so a stale record could otherwise answer another seat's "
    "dialog. On any missing or mismatched identity at any step below, send nothing and "
    "log it."
)
DIRECTOR_DECLINE = (
    "- **Revalidate, then send.** Immediately before the keystroke, rerun the resolve "
    "step's listings and check they give the same workspace UUID and surface UUID; if "
    "anything changed, send nothing and log it. Accept a narrow in-scope command with "
    "`cmux send-key --force --surface <surface UUID> 1`, never option 2 (\"don't ask "
    "again\" saves a standing allow rule). Decline anything destructive, out of scope or "
    "guard-bypassing with `cmux send-key --force --surface <surface UUID> escape`, then "
    "tell the seat that the call is refused: it is not rerun as a script, reworded, split "
    f"or done with another tool, session or subagent. {REFUSAL_EXCEPTION} "
    "A permission prompt a person can still answer is not a refusal; their no "
    "is. A borderline call is declined, never held. Read the pane back and log the "
    "command and the answer. `--force` is required, since cmux refuses to send into an "
    "open dialog without it."
)
DIRECTOR_PANE_CLEAR = (
    "Other reasons (`trust_dialog`, `ask_user_question`) are not answered by key: name "
    "them in the log line and follow Stop rules. A `pane_clear` line means the dialog was "
    "answered or went away. When it follows a `permission_auto_deny` line, or a dialog "
    "that was declined, the denial is final: tell the seat that the step is not done in "
    f"any form, to report it and to go on with other work. {REFUSAL_EXCEPTION} "
    "When no denial came before and the seat has not moved since, nudge it to go on. "
    "Never ask a seat to rerun a step for these lines. A line whose final tab-separated "
    "field is `torn_line` is a write that was cut short, wherever the cut fell: skip it, "
    "whatever its other fields say."
)
DIRECTOR_COMMANDS = (
    "Any command that relies on a permission allow rule (`gh` writes, `cmux`, a `node "
    "…codex-companion.mjs` dispatch, a merge) is issued bare: no `cd &&`, no "
    "`env`/variable prefix, no pipe, one command per Bash call. An allow rule is matched "
    "against every part of a compound line, so a chained prefix sends the whole line to a "
    "permission prompt (observed 2026-09-20: a merge chained after `cd` was denied, the "
    "same merge alone passed). One denial is the signal to hand the exact allow line up, "
    "not to probe. Follow every declined seat prompt with a message to that seat: the "
    "step is refused, so it is not rerun as a script, reworded, split or done with "
    "another tool, session or subagent; the "
    f"seat reports it and goes on with the rest. {REFUSAL_EXCEPTION} A permission prompt a person can still "
    "answer is not a refusal; their no is. From a foreign cwd the merge form is "
    "`~/claude-toolkit/scripts/merge-pr.sh <PR URL> <full sha> --items ID[,ID]` (use the "
    "absolute toolkit checkout path; use the live full 40-hex lowercase head SHA and the "
    "PR's ledger item ids). Optional `--remediation=JOB[,JOB...]` requires a standing "
    "grant; a dispatch uses `--cwd`, never `cd`. Read-only pipelines that need no allow "
    "rule, such as the census `pgrep … | wc -l`, are unaffected."
)


def test_roll_card_and_second_harness_form_carry_probe_as_script_rule():
    for path in (ROLL_CARD, SECOND_HARNESS_FORM):
        text = path.read_text(encoding="utf-8")
        assert any(PROBE_AS_SCRIPT_RULE in line for line in text.splitlines()), (
            f"{path} must carry the probe-as-script rule on one physical line"
        )
        assert text.count(PROBE_AS_SCRIPT_RULE) == 1, (
            f"{path} must carry the probe-as-script rule exactly once"
        )
    assert PROBE_AS_SCRIPT_RULE not in SECOND_HARNESS_SEAT_FORM.read_text(encoding="utf-8"), (
        "the second-harness forms must carry the probe-as-script rule once between them"
    )



def test_every_seat_card_requires_one_opening_pool_snapshot():
    cards = (
        ROLL_CARD,
        CHART_CARD,
        DIRECTOR_CARD,
        MERGE_SWEEP_CARD,
        BOUNDED_EXPERIMENT_CARD,
    )
    command = "python3 ~/claude-toolkit/scripts/lanes/meter_board.py"
    for card in cards:
        text = card.read_text(encoding="utf-8")
        assert text.count(command) == 1, (
            f"{card.name} must require exactly one opening pool snapshot"
        )
        assert "complete output exactly once in the opening receipt" in text, (
            f"{card.name} must carry the pool snapshot in its opening receipt"
        )
        assert "never a question or gate" in text, (
            f"{card.name} must keep the tight-runway heads-up non-blocking"
        )

@pytest.mark.parametrize(
    ("path", "paragraph"),
    [
        pytest.param(ROLL_CARD, ROLL_OPENING, id="roll"),
        pytest.param(CHART_CARD, CHART_OPENING, id="chart"),
        pytest.param(DIRECTOR_CARD, DIRECTOR_OPENING, id="director"),
        pytest.param(MERGE_SWEEP_CARD, MERGE_SWEEP_OPENING, id="merge-sweep"),
        pytest.param(DIRECTOR_SEAT, DIRECTOR_SEAT_OPENING, id="director-seat"),
    ],
)
def test_seat_open_leaves_live_checkout_alone(path, paragraph):
    assert_paragraph(path, paragraph, "the opening must pull no live checkout")


def test_refused_brief_write_is_final():
    assert_paragraph(
        BRIEF_CONVENTION,
        REFUSED_BRIEF_WRITE,
        "a refused brief write must not be retried in another form",
    )


def test_gemini_concurrency_limit_recorded():
    flat = _flat(_roll())
    assert "Gemini ≤ 4 concurrent on a 5h pool" in flat
    assert "QUOTA_EXHAUSTED" in flat


def test_parallel_dispatch_rules_and_current_pins_recorded():
    roll = _flat(_roll())
    chart = _flat(CHART_CEREMONY.read_text(encoding="utf-8"))
    chart_queue = _flat(CHART_QUEUE.read_text(encoding="utf-8"))

    for required in (
        "`claude-opus-5-5`",
        "at least three independent lanes in flight whenever at least three rows are unblocked",
        "green and both reviews approve",
        "never hold approved PRs for a batch",
        "charter and land the seam PR first",
        "Every Claude harness seat launch MUST pass `--effort` explicitly",
        "a fresh ROLL seat's default 1M rails are WRAP 300k / STOP 360k",
        "a continuation seat on a 1M window gets the same WRAP 300k / STOP 360k, whatever its predecessor's kind",
        "a STANDARD seat keeps its 150k WRAP",
        "`--wrap <tokens>` applies to ROLL and continuation launches",
    ):
        assert required in roll, f"missing dispatch rule: {required}"
    assert "claude-opus-5[1m]" not in roll
    assert "`--effort` is optional" not in roll
    assert "the single quotes are load-bearing" not in roll
    assert "--model 'claude-opus-5-5' --effort <level> --worktree" in roll

    for required in (
        "Decompose every Size `L` row at charter",
        "`SPLIT:` is the machine-checkable decomposition note",
        "Charter the seam first for a hotspot",
    ):
        assert required in chart, f"missing charter rule: {required}"
    assert "an explicit target for concurrent lanes" in chart_queue


def test_roll_card_preserves_complete_continuation_and_close_commands():
    core_stop = card_section(ROLL_CARD.read_text(encoding="utf-8"), "Stop rules")
    stop_rules = card_section(_roll_jit("roll-wrap.md"), "Stop rules")
    close_receipt = card_section(_roll_jit("roll-close.md"), "Close receipt")
    assert "--model 'claude-opus-5-5' --effort <level> --worktree" in stop_rules, (
        "ROLL stop rules must retain the full continuation model/effort/worktree form"
    )

    assert "The § 3 lanes belong to" in stop_rules, (
        "ROLL stop rules must retain the continuation ownership sentence"
    )
    assert "LAUNCH DENIED — Andrew runs the printed line" in stop_rules, (
        "ROLL stop rules must retain the classifier-denial fallback"
    )
    assert "…" not in stop_rules and "…" not in core_stop, (
        "ROLL stop rules must contain the complete paragraph, not an ellipsis"
    )
    assert (
        "~/claude-toolkit/scripts/launch-seat.sh launch "
        "--kind CLOSE --harness claude --model 'claude-opus-5-5' "
        "--effort <level> --worktree <foundry-primary>:<close-worktree> "
        "--brief <handoff-path> --scratch <wave-scratch> --name <close-seat>"
        in _flat(close_receipt)
    ), "ROLL close receipt must retain the full CLOSE launch command"
    assert "builder_return_check.py" in core_stop, (
        "the ROLL core's stop rules must retain the builder-return gate"
    )
    assert "restate the WHOLE form" in stop_rules, (
        "ROLL WRAP stop rules must retain the whole-command restatement rule"
    )
    assert (
        "Never invoke `/session-handoff` in this conversation — its body cost "
        "158,297 tokens in one call on 2026-09-21 and DE-7 and DE-8 both blew "
        "their STOP on it."
        in close_receipt
    ), "ROLL close receipt must forbid in-conversation session-handoff"



def test_fix_forward_brief_canonical_form_pointer_recorded():
    # The FIX-ROUND SCOPE line is the builder-brief template's text; the card
    # keeps the pointer rule and the render command.
    for path in (BUILDER_BRIEF_TEMPLATE, SECOND_HARNESS_FORM):
        flat = _flat(path.read_text(encoding="utf-8"))
        assert (
            "FIX-ROUND SCOPE: Change nothing beyond what this brief names."
            in flat
        )
        assert (
            "If you conclude a further change is required, STOP and make no commit: "
            "report the change and why in the exact file named by `HANDBACK:` instead of making it."
            in flat
        )
    for path in (ROLL_CARD, SECOND_HARNESS_FORM):
        flat = _flat(path.read_text(encoding="utf-8"))
        assert (
            "points at the canonical form file and names the seat, never re-types an argv"
            in flat
        )
        assert "finding (l)" in flat
        assert "CZ14 r2/r3" in flat
        assert "python3 ~/claude-toolkit/scripts/mk-fix-brief.py <draft> <brief> --unattended" in flat
        assert "History: make a new commit; never amend and never force-push. The orchestrator lands it with a plain push." in flat
    assert (
        "The generated brief then says `History: make a new commit; never amend and never force-push. The orchestrator lands it with a plain push.`"
        in _roll()
    )


def test_mutation_evidence_rule_recorded():
    flat = _flat(_roll())
    assert (
        "Every test used as evidence must be observed RED under an independently "
        "targeted production mutation and GREEN after restoration, per condition "
        "or branch" in flat
    )


def test_roll_card_records_narrow_review_convergence():
    flat = _flat(_roll())
    assert "**Review convergence (CONFIRMED — NY-209, 2026-09-29).**" in flat
    assert (
        "From round 3 on, a finding that is neither a regression nor something "
        "that defeats the contract OUTCOME nor one of the correctness findings "
        "below becomes a follow-up NIT" in flat
    )
    assert "A regression introduced by a fix stays a BUG" in flat
    assert "A regression check still runs every round" in flat
    assert (
        "From review round 3, run the blind (no-tools) review lane only if round "
        "2 changed files outside the round-2 findings' own paths" in flat
    )
    rule = (
        "A `NOT-COUNTED` blind verdict (exit code 5) is re-run once; if it "
        "remains `NOT-COUNTED`, proceed on the other two reviews."
    )
    assert rule in flat
    assert rule in _flat(ORCHESTRATE_SKILL.read_text(encoding="utf-8"))


def test_roll_card_requires_executed_review_for_each_code_row():
    card = _roll()
    verification = card.split("## Verification rails\n", 1)[1].split("\n## Stop rules", 1)[0]
    flat = _flat(verification)
    assert "**Executed-review floor.**" in flat
    assert "The first round of every code row requires at least one review" in flat
    assert "review that ran the suite covering the touched files" in flat
    assert "verified at least one targeted mutation" in flat
    assert (
        "A Claude empirical reviewer or a Codex lane with exec and "
        "workspace-write on a scratch copy can provide that review; a read-only "
        "Codex review cannot" in flat
    )
    assert "If the cross-family reviewer cannot execute the suite" in flat
    assert "keep the Claude empirical review in the first round" in flat
    assert_paragraph(
        ROLL_CARD,
        ROLL_EXECUTED_REVIEW,
        "only the refused-probe exception can qualify the executed-review floor",
    )


def test_roll_card_limits_substitution_for_a_refused_probe():
    assert_paragraph(
        ROLL_CARD,
        ROLL_REFUSED_PROBE,
        "the refused-probe exception must retain all prerequisites and exclusions",
    )


def assert_correctness_finding_rule(card_text: str) -> None:
    flat = _flat(card_text)
    assert "**Correctness findings are never NITs (#706 → #721).**" in flat
    assert (
        "At any review round, the orchestrator cannot rule a reviewer finding "
        "of data loss, truncation, a fail-open, a guard bypass, or a race a NIT"
        in flat
    )
    assert (
        "Give it a fix round, or write a waiver citing why the path is "
        "unreachable and include that waiver in the close's decisions digest"
        in flat
    )
    assert "This exception also governs the round-3 convergence rule above" in flat


def test_roll_card_never_demotes_correctness_findings():
    assert_correctness_finding_rule(_roll())


def test_roll_card_routes_builders_by_row_class():
    flat = _flat(_roll())
    assert "Route builders by row class." in flat
    assert (
        "Docs, records and MECHANICAL rows go to the Claude Sonnet 5.5 Agent "
        "builder with `Agent(subagent_type: builder, model: sonnet)`" in flat
    )
    assert "the return must name `claude-sonnet-5-5`" in flat
    assert "Ordinary code at merge class two goes to Sonnet or Grok" in flat
    assert (
        "Guard, closure and merge-path rows go to Opus where the row names it, "
        "else Sol" in flat
    )
    assert "builds only where a row names it" in flat
    assert (
        "When the confined Sol lane cannot nest `sandbox-exec`, the row goes to "
        "Grok or Sonnet before Opus" in flat
    )
    assert (
        "Cap concurrent Claude builders at three per 5h window by default, the "
        "window read from `meter_board.py`" in flat
    )
    assert "standards/model-routing.md` § Builder ladder" in flat
    assert "(log in packet § 7)" in flat


def test_roll_card_builders_scout_their_own_code():
    flat = _flat(_roll())
    assert (
        "A build brief is the ticket text, the row's collision-group file list "
        "and the rails; the builder reads the code itself. The seat scouts on "
        "its own thread only when it must decide routing for a file it has "
        "never seen, and then through a researcher subagent." in flat
    )


def test_roll_and_merge_cards_forbid_update_branch_fan_out():
    rule = (
        "When main moves, update only the pull request about to merge; wait for "
        "its CI, merge it with `scripts/merge-pr.sh`, then update the next one. "
        "Never update every open READY pull request after each merge: each "
        "update is a full CI run with six macOS-only jobs on four shared "
        "runners, and the queue wait grows with every fan-out."
    )
    for card in (ROLL_CARD, MERGE_SWEEP_CARD):
        assert rule in _flat(card.read_text(encoding="utf-8")), card.name


MERGE_PR_SH = ROOT / "scripts" / "merge-pr.sh"


def _usage_line(script: Path, prefix: str) -> str:
    lines = [
        line.strip()
        for line in script.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith(f'echo "usage: {prefix}')
    ]
    assert len(lines) == 1, f"{script.name} must print one `usage: {prefix}` line, found {len(lines)}"
    return lines[0]


def test_merge_card_gives_row_ids_to_a_merge_and_forms_no_train():
    # --items is required, so the card's merge forms always carry it, and the
    # ledger closes those items at landing. Trains are refused by the script.
    text = MERGE_SWEEP_CARD.read_text(encoding="utf-8")
    train = _flat(card_section(text, "Merge train"))
    writes = _flat(card_section(text, "Writes allowed"))
    commands = _flat(card_section(text, "Commands"))
    assert (
        "Merge trains are unavailable: `merge-pr.sh` refuses `--train` "
        "(`train_merge_unsupported`). Form no train with `train-pr.sh`" in train
    ), "the card must say no train can be formed or landed"
    assert (
        "`scripts/merge-pr.sh <PR URL> <full oid> --items ID[,ID]` on the listed PRs only; "
        "`--items` is required and names the PR's row ids" in writes
    ), "a merge must pass --items with the PR's row ids"
    assert (
        "After MERGED, merge-pr.sh closes those ids' ledger items (`row-item.sh close`), "
        "MERGE's one ledger write" in writes
    ), "Writes allowed must enumerate the ledger write --items makes"
    assert (
        "the merge form is `/Users/andrew/claude-toolkit/scripts/merge-pr.sh "
        "<PR URL> <full oid> --items ID[,ID]`" in commands
    ), "the foreign-cwd merge form must carry --items"


def test_merge_card_item_flags_are_the_scripts_own_spellings():
    # The flag spelling on the card is the one the script's usage line prints.
    flat = _flat(MERGE_SWEEP_CARD.read_text(encoding="utf-8"))
    merge = _usage_line(MERGE_PR_SH, "merge-pr.sh ")
    assert " --items ID[,ID] " in merge and "[--items" not in merge, merge
    assert flat.count("<full oid> --items ID[,ID]`") == 2, (
        "the merge form in Writes allowed and in Commands must both require --items ID[,ID]"
    )


def test_roll_card_runs_the_item_bound_line_roll_land_printed():
    flat = _flat(_roll())
    assert (
        "Merge in one bare call: run the line `roll-land.sh` printed after "
        "`MERGE-ASK`" in flat
    )
    assert (
        "~/claude-toolkit/scripts/merge-pr.sh <PR URL> <full sha> "
        "--items <row id>" in flat
    )
    assert "after a branch update replace only its SHA" in flat


def test_roll_card_refusals_are_final_even_for_reads():
    assert_paragraph(
        ROLL_CARD,
        ROLL_REFUSAL,
        "ROLL must distinguish final refusals from answerable prompts",
    )


def test_roll_card_records_bare_post_merge_steps():
    assert_paragraph(
        ROLL_CARD,
        ROLL_POST_MERGE,
        "ROLL must confirm the merge without pulling the checkout",
    )


def test_roll_card_records_election_wait_protocol():
    flat = _flat(_roll())
    assert "Waiting = write the ask and end the turn." in flat
    assert "never poll." not in flat, "the old poll-ban sentence is replaced by the wait-pr rule"
    assert (
        "Every other wait is one background `scripts/wait-pr --repo <o/r> --pr <N>"
        in flat
    )
    assert "No seat polls or re-runs a status script in a loop." in flat
    assert (
        "A notification or hand-back body is one line; the same task id is "
        "acted on once." in flat
    )


def test_roll_card_records_verdict_only_handbacks():
    flat = _flat(_roll())
    assert (
        "a lane returns one line (verdict, BUG count, receipt or hand-back path)"
        in flat
    )
    assert "only its `### Issues` section" in flat
    assert "Never Read a spilled `tool-results/` file" in flat


def test_roll_card_decides_review_by_row_class_not_builder():
    flat = _flat(_roll())
    assert "Sol is the second-family reviewer on every row" not in flat
    assert "Review is decided by ROW CLASS, never by builder" in flat
    assert "never by builder, Gemini included: code rows" in flat
    assert (
        "code rows (MC-2/MC-3, guard, merge path) get Sol plus a fresh Claude "
        "review whoever built them, Gemini included" in flat
    )
    assert (
        "docs and card rows (MC-0/MC-1) get one fresh Claude pass plus the "
        "batch's single second-family pass" in flat
    )
    assert "`merge-pr.sh`'s two-family receipt check is unchanged" in flat
    assert (
        "On this card the family is chosen by row class (§ Throughput), never "
        "against the builder." in flat
    )


def test_roll_card_records_review_round_cap_order_and_delta():
    flat = _flat(_roll())
    assert "The 3-round cap counts REVIEW rounds, not builder iterations." in flat
    assert "a standing ledger round grant" in flat
    assert "a current `review cite-grant` citation for that PR and round" in flat
    assert "`scripts/review run` refuses `review_run_round_cap` without one" in flat
    assert "PR-body text has no authority." in flat
    assert "Code rows: Sol runs first" not in flat, (
        "clause (a) still orders every code row Sol-first, which the review order replaced"
    )
    assert "docs rows stay Claude-first" not in flat
    # `scripts/review run` refuses a lane's round N without that lane's own
    # round N-1 receipt, so a lane whose first run comes at a later row round
    # (Claude on the round Sol approves) still starts at its own round 1.
    assert "A lane's first run is its round 1, no `--base`" in flat, (
        "clause (b) must say a lane's first run is its own round 1 with no --base"
    )
    assert "then `--base <its prior reviewed head>`" in flat, (
        "clause (b) must start --base at the lane's own round 2, on that lane's prior head"
    )
    assert "Round 2+ runs `scripts/review run --round N --base" not in flat, (
        "clause (b) still numbers every round 2+ run with --base, which the runner refuses "
        "for a lane's first run"
    )
    assert "out-of-delta findings are NITs except correctness" in flat
    assert "The cap counts row rounds." in flat, (
        "clause (b) must say the three-round cap counts row rounds, not a lane's runs"
    )
    assert "On `guard` rows only, the seat waits on `scripts/wait-pr --ci --expect-checks <N>`" in flat
    assert (
        "(d) Guard, certification, lint, parser and merge-path rows carry a `DESIGN:` line"
        in flat
    ), "clause (d) row set must match the chart chapter's guard/certification/lint/parser/merge-path set"
    assert "carry a `DESIGN:` line that bounds the accepted input grammar" in flat
    assert "a Sol finding outside that stated grammar is a NIT" in flat
    assert "A Claude-lane mutation that stays green means REQUEST CHANGES" in flat
    assert "`review_run_sol_busy`" in flat
    assert "`turn_rate_limit_exceeded`) run 2-wide" in flat


def _review_order_paragraph() -> str:
    paragraphs = [
        _flat(block)
        for block in _roll().split("\n\n")
        if block.startswith("**Review order and delta.**")
    ]
    assert len(paragraphs) == 1, "the ROLL card has exactly one Review order paragraph"
    return paragraphs[0]


@pytest.mark.parametrize(
    "refusal", ("receipt_round_restart", "receipt_prior_mismatch")
)
def test_roll_core_records_fresh_scratch_restart_refusals_once(refusal: str):
    core = ROLL_CARD.read_text(encoding="utf-8")
    assert core.count(refusal) == 1, (
        f"ROLL core must name {refusal} exactly once in the fresh-scratch restart rule"
    )


def test_roll_core_fresh_scratch_restart_forbids_held_restart():
    core = ROLL_CARD.read_text(encoding="utf-8")
    assert "if held, do not restart there" in core, (
        "ROLL core must forbid restarting in a fresh store when receipts are held"
    )


def test_roll_core_fresh_scratch_restart_fails_closed():
    core = ROLL_CARD.read_text(encoding="utf-8")
    assert "if unreadable, treat as held and ask the director." in core, (
        "ROLL core must treat an unreadable ledger as held and ask the director"
    )


def test_roll_card_review_order_names_the_class_split_and_the_70_line():
    paragraph = _review_order_paragraph()
    # Review order: guard rows always parallel; docs and code rows parallel
    # while the pools allow it, Sol first past the line; unreadable is parallel.
    assert (
        "(a) Both families review a round in parallel (different models find "
        "different bugs) unless `scripts/review order --class <docs|code|guard>` "
        "prints `REVIEW_ORDER=sol-first` (a `docs` or `code` row past 70% Claude "
        "weekly; `guard` rows and an unreadable meter print `parallel`): then Sol "
        "runs first and Claude runs on the round Sol approves."
    ) in paragraph
    assert "or the meter unreadable): then Sol runs first" not in paragraph
    # The fix-round rider, held to the merge gate's both-families-on-head rule.
    assert (
        "After a fix round the family that requested changes re-reviews the delta; "
        "the approving family re-reviews the fix head too, since `merge-pr.sh` needs "
        "both families on the merge head."
    ) in paragraph
    assert "Every PR still gets both before merge." in paragraph
    # CI order: every class reviews on the draft, and READY follows a clean
    # two-family pair; guard rows wait on the draft tier before a round.
    assert (
        "Reviews run on the draft; `roll-land.sh` flips READY only on a clean "
        "two-family pair. On `guard` rows only, the seat waits on `scripts/wait-pr --ci "
        "--expect-checks <N>` for the draft tier before a round."
    ) in paragraph
    # The old rule (review at READY; a guard PR READY first) is gone.
    assert "start reviews at READY" not in paragraph
    assert "Mark a guard PR READY first" not in paragraph
    # One green full-tier run on the exact head certifies it, whenever it was
    # created (owner decision 2026-11-23); the READY-anchored sentence is gone.
    assert "Every class merges only on a green full-tier run of the exact head." in paragraph
    assert "on a run created after READY" not in paragraph


def test_roll_card_review_order_class_words_are_the_runners():
    paragraph = _review_order_paragraph()
    review = (ROOT / "scripts" / "review").read_text(encoding="utf-8")
    receipts = (ROOT / "scripts" / "review_receipts.py").read_text(encoding="utf-8")
    assert 'TIER_RANK = {"docs": 0, "code": 1, "guard": 2}' in receipts
    assert 'CI_FIRST_CLASSES = frozenset({"guard"})' in review
    assert "ORDER_LINE = 70" in review
    assert 'ALWAYS_PARALLEL_CLASSES = frozenset({"guard"})' in review
    for word in ("`docs`", "`code`", "`guard`"):
        assert word in paragraph


def test_roll_card_records_one_call_per_row_phase_and_seat_attribution():
    card = _roll()
    flat = _flat(card)
    assert "Each row phase is one call:" in flat
    for tool in (
        "`scripts/roll-dispatch.sh`",
        "`scripts/roll-verify.sh`",
        "`scripts/row-state.py --scratch <dir>`",
    ):
        assert tool in flat, f"missing row-phase tool: {tool}"
    core_stop = card_section(ROLL_CARD.read_text(encoding="utf-8"), "Stop rules")
    assert (
        "`scripts/roll-verify.sh --row <ID> --wt <worktree> --handback <handback-path>`"
        in core_stop
    ), "the roll-verify DONE gate is read at birth, in the core's Stop rules"
    close_receipt = card_section(_roll_jit("roll-close.md"), "Close receipt")
    assert "`scripts/seat_attrib.py <seat transcript.jsonl>`" in close_receipt
    assert "report growth per merged row and seat minutes" in close_receipt


def test_roll_card_renders_builder_briefs_and_marks_evidence_only_rounds():
    flat = _flat(_roll())
    assert (
        "Render every builder brief, initial and fix round, with "
        "`scripts/mk-builder-brief.py` from a row-lines file" in flat
    )
    assert "never paste the envelope by hand" in flat
    assert "Paste this envelope" not in flat


def test_roll_card_states_it_is_the_whole_card():
    card = ROLL_CARD.read_text(encoding="utf-8")
    verification = card.split("## Verification rails\n", 1)[1].split("\n## Stop rules", 1)[0]
    assert MEMBERSHIP_RULE in _flat(verification), (
        "the ROLL card's Verification rails must state that it is the whole card"
    )
    named = jit_targets(card)
    assert named == ["roll-wrap.md", "roll-retire.md", "roll-close.md"], named
    assert sorted(path.name for path in ROLL_CARD.parent.glob("roll*")) == sorted(
        ["roll.md", *named]
    ), "roll.md and the files its JIT: lines name are the only ROLL card files"


def test_roll_core_carries_three_jit_pointers():
    core = ROLL_CARD.read_text(encoding="utf-8")
    assert jit_lines(core) == [line for _, line in ROLL_JIT_LINES], (
        "the ROLL core must carry exactly the three JIT lines, in order"
    )
    for heading, line in ROLL_JIT_LINES:
        assert core.splitlines().count(line) == 1, f"JIT line not once: {line}"
        assert line in card_section(core, heading).splitlines(), (
            f"JIT line outside § {heading}: {line}"
        )
    # A successor can adopt a wave its predecessor already finished while
    # draining, after the last row landed, so the close trigger must also
    # fire on a wave observed complete, including on adoption.
    close = card_section(core, "Close receipt")
    assert "when you observe the wave complete" in close, (
        "the close trigger must fire whenever the wave is observed complete"
    )
    assert "or a handoff you adopt is already complete" in close, (
        "the close trigger must cover a handoff adopted after the wave completed"
    )


def test_jit_files_are_not_read_at_birth():
    core = ROLL_CARD.read_text(encoding="utf-8")
    at_birth = [form for form in JIT_ONLY_FORMS if form in core]
    assert at_birth == [], f"the ROLL core carries JIT-only text read at birth: {at_birth}"
    corpus = _roll()
    for form in JIT_ONLY_FORMS:
        assert form in corpus, f"no ROLL JIT file carries {form}"


def test_roll_card_pins_sum_within_the_pre_split_size():
    pins: dict[str, int] = {}
    for line in SIZE_PINS.read_text(encoding="utf-8").splitlines()[1:]:
        path, pin = line.split("\t")
        pins[path] = int(pin)
    rels = [f"skills/orchestrate/references/seat-cards/{name}" for name in ROLL_CARD_FILES]
    assert [rel for rel in rels if rel not in pins] == [], "a ROLL card file has no size pin"
    total = sum(pins[rel] for rel in rels)
    assert total <= ROLL_SPLIT_CAP, (
        f"the four ROLL card pins sum to {total} bytes, past the {ROLL_SPLIT_CAP} cap"
    )


CITED_REFUSAL_RE = re.compile(r"`((?:review_run_|launch_seat_|elect_)[A-Za-z0-9_]+)`")
REFUSAL_RUNNERS = (
    ("review_run_", ROOT / "scripts" / "review"),
    ("launch_seat_", ROOT / "scripts" / "launch-seat.sh"),
    ("elect_", ROOT / "launchd-kit" / "elect.sh"),
)


def test_roll_card_cited_refusals_exist_in_their_runner():
    # The card states a rule once and cites the runner's refusal by name; a
    # runner that renames or drops that refusal turns this red.
    cited = sorted(set(CITED_REFUSAL_RE.findall(_roll())))
    assert cited, "the ROLL card cites no runner refusal by name"
    missing = []
    for name in cited:
        runner = next(path for prefix, path in REFUSAL_RUNNERS if name.startswith(prefix))
        source = runner.read_text(encoding="utf-8")
        if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", source):
            missing.append(f"{name} (not in {runner.relative_to(ROOT)})")
    assert missing == [], f"the ROLL card cites refusals its runner does not raise: {missing}"


def test_roll_card_records_only_supported_lane_wait_form():
    flat = _flat(_roll())
    assert (
        "For a LANE, `scripts/wait-lane`, run in the background with its "
        "deadline, is the only wait form" in flat
    )
    assert (
        "Never use `sleep`, `until`, or `pgrep` loops for either a LANE or an "
        "election" in flat
    )


def test_notify_owner_script_is_executable():
    entry = subprocess.run(
        ["git", "ls-files", "-s", "launchd-kit/notify-owner.sh"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert entry.startswith("100755 "), (
        "launchd-kit/notify-owner.sh must be tracked as mode 100755"
    )


def test_open_election_handoff_record_recorded():
    flat = _flat(_roll())
    assert (
        "every open election as `row, question id, ask path, reply present y/n`"
        in flat
    )
    assert "elect.sh --inherit" in flat


SOT_ROWS = ROOT / "skills" / "_lib" / "sot_rows.py"
BANNED_SOT_RECIPES = (
    "grep -n '^## Queue'",
    "awk 'NR>=",
    'printf "%.160s',
)


def _card_sot_rows_commands(text: str) -> list[str]:
    return re.findall(r"sot_rows\.py\s+(\S+)", text)


def _sot_rows_argparse_commands() -> frozenset[str]:
    completed = subprocess.run(
        [sys.executable, str(SOT_ROWS), "-h"],
        check=True,
        capture_output=True,
        text=True,
    )
    match = re.search(r"\{([\w,]+)\}", completed.stdout)
    assert match is not None
    return frozenset(
        part.strip() for part in match.group(1).split(",") if part.strip()
    )


def test_roll_card_has_no_adhoc_sot_grep_recipes():
    text = _roll()
    present = [recipe for recipe in BANNED_SOT_RECIPES if recipe in text]
    assert present == []


def test_roll_card_named_sot_rows_commands_exist_in_argparse():
    text = _roll()
    named = _card_sot_rows_commands(text)
    known = _sot_rows_argparse_commands()
    unknown = sorted({cmd for cmd in named if cmd not in known})
    assert unknown == []


KICKOFF_REFERENCE = (
    ROOT
    / "skills"
    / "session-handoff"
    / "references"
    / "23-step-05-next-session-kickoff.md"
)


def test_kickoff_model_line_names_bare_id_for_natively_1m_models():
    flat = _flat(KICKOFF_REFERENCE.read_text(encoding="utf-8"))
    assert "### 5. Emit the NEXT-SESSION kickoff prompt" in KICKOFF_REFERENCE.read_text(
        encoding="utf-8"
    )
    assert "a model that is natively 1M (e.g. `claude-opus-5-5`, `claude-sonnet-5-5`, or `claude-sonnet-5`) is always named bare" in flat, (
        "kickoff §5 must teach that a natively-1M model is named bare, never [1m]"
    )
    assert "the `[1m]` suffix applies only to a model that ships a separate long-context variant" in flat, (
        "kickoff §5 must scope the [1m] suffix to separate long-context variants"
    )


def test_director_seat_pins_current_throughput_id():
    flat = _flat(DIRECTOR_SEAT.read_text(encoding="utf-8"))
    assert "Claude Opus (`claude-opus-5-5`)" in flat, (
        "director card must pin the current throughput Opus id"
    )


def test_director_card_watcher_model_pin():
    text = DIRECTOR_CARD.read_text(encoding="utf-8")
    lines = [
        line for line in text.splitlines()
        if "launch-seat.sh watch" in line and "--model" in line
    ]
    assert len(lines) == 1, (
        f"director card must carry exactly one launch-seat.sh watch line with --model, found {len(lines)}"
    )
    match = re.search(r"--model\s+'([^']+)'", lines[0])
    assert match is not None, "director card watch line must carry a quoted --model value"
    raw_model = match.group(1)
    if "e.g." in raw_model:
        model_id = re.search(r"e\.g\.\s*([^>'\s]+)", raw_model).group(1)
    else:
        model_id = raw_model
    assert model_id == "claude-opus-5-5", (
        f"director card watcher model id must be exactly 'claude-opus-5-5', got {model_id!r}"
    )
    assert "claude-opus-5[1m]" not in text, "director card must not reference claude-opus-5[1m]"


def test_launch_seat_skill_roll_example_model_pin():
    text = LAUNCH_SEAT_SKILL.read_text(encoding="utf-8")
    lines = [
        line for line in text.splitlines()
        if "launch-seat.sh launch" in line and "--kind ROLL" in line and "--harness claude" in line
    ]
    assert len(lines) == 1, (
        f"launch-seat SKILL.md must have exactly one Claude ROLL launch example, found {len(lines)}"
    )
    match = re.search(r"--model\s+['\"]?([^'\"\s]+)['\"]?", lines[0])
    assert match is not None, "launch example must specify --model"
    model_id = match.group(1).strip()
    assert model_id == "claude-opus-5-5", (
        f"launch-seat SKILL.md launch example model must be exactly 'claude-opus-5-5', got {model_id!r}"
    )
    assert "claude-opus-5[1m]" not in text, "launch-seat SKILL.md must not reference claude-opus-5[1m]"


def _director_section(heading: str) -> str:
    text = DIRECTOR_CARD.read_text(encoding="utf-8")
    marker = f"\n## {heading}\n"
    assert marker in text, f"director card must have a '## {heading}' section"
    body = text.split(marker, 1)[1]
    return re.split(r"\n## ", body, maxsplit=1)[0]


def test_director_card_names_both_modes():
    modes = _flat(_director_section("Modes"))
    assert "**Attended (director).**" in modes, (
        "director card Modes must name the attended mode"
    )
    assert "**Unattended (watchdog).**" in modes, (
        "director card Modes must name the unattended watchdog mode"
    )
    assert "No mandate block, no unattended mode" in modes, (
        "director card Modes must make the mandate block the switch to unattended"
    )
    assert "Andrew's return" in modes and "switches back to attended" in modes, (
        "director card Modes must name the switch back to attended"
    )


def test_director_card_marks_unanswered_defaults_as_elections():
    modes = _flat(_director_section("Modes"))
    for election in (
        "**Election — watchdog coverage:**",
        "**Election — watchdog model:**",
        "**Election — CHART-launch authority:**",
    ):
        assert election in modes, f"director card must mark the default as an election: {election}"
    assert "longer than about 2h" in modes
    assert "Default: Opus." in modes
    assert "Default: per mandate." in modes


def test_director_card_mandate_block_has_every_heading():
    mandate = _director_section("Mandate block")
    for heading in (
        "### Stop condition",
        "### Pools and floors",
        "### Freezes",
        "### Escalation",
        "### Contingencies",
    ):
        assert heading in mandate, f"director card mandate block must carry '{heading}'"
    assert "Write 3–5 contingencies." in mandate, (
        "director card mandate block must require 3-5 pre-answered contingencies"
    )
    assert "safe default (HOLD / park / OWED)" in mandate, (
        "director card must give unanswered situations the safe default"
    )
    assert "skills/orchestrate/references/mandate-template.md" in mandate, (
        "director card mandate block must point to mandate-template.md"
    )


def test_director_card_tick_protocol_reads_the_clock_and_rolls_over():
    tick = _flat(_director_section("Tick protocol"))
    assert "Read new check-ins since the last tick:" in tick
    assert "Check liveness" in tick
    assert "Check pool meters" in tick
    assert "copied from a `date` call in this tick, never estimated" in tick, (
        "director card tick log must use clock-read timestamps"
    )
    assert "Roll over past the WRAP at 300k tokens (stop at STOP, 360k)" in tick, (
        "director card tick protocol must roll over at WRAP 300k and stop at STOP 360k"
    )

def test_director_card_tick_reads_each_seats_owed_log():
    tick = _flat(_director_section("Tick protocol"))
    assert "Read each supervised seat's `<watch scratch>/owed.log`" in tick, (
        "director tick must read each supervised seat's owed.log"
    )
    assert "`<scratch>/owed-seen.tsv` (seat label, lines read)" in tick, (
        "director tick must name how new owed.log lines are tracked"
    )
    assert_paragraph(
        DIRECTOR_CARD,
        DIRECTOR_OWED_LOG,
        "the director must report owed denials as final, not order a retry",
    )
    assert "Name each nudge in this tick's log line." in tick, (
        "director tick must note each nudge in the tick-log line"
    )


# Each pin is a whole clause of the card's pane-record and dialog-answer rules,
# so a change to any condition inside a clause fails its own case.
DIRECTOR_PANE_CLAUSES = [
    pytest.param(
        "Then read each watched seat's `<watch scratch>/pane-episodes.log`, attended or not: "
        "the launcher's watcher writes it, and `owed.log` never holds its lines.",
        id="reads-pane-episodes-not-owed-log",
    ),
    pytest.param(
        "Each line's second field is `pane_blocked`, `pane_unknown` or `pane_clear`, and its third "
        "field is the workspace, the reason name, a prompt key and a detail.",
        id="names-the-record-fields",
    ),
    pytest.param(
        "The last such line per workspace is that pane's state: after `pane_blocked` (a dialog waits "
        "on a human) or `pane_unknown` (the pane cannot be read) the tick counts the seat as blocked, "
        "not idle, names it with the reason in this tick's log line, and does not relaunch it.",
        id="blocked-not-idle-no-relaunch",
    ),
    pytest.param(
        "In unattended mode a `pane_blocked` line whose reason is `permission_dialog` is answered in "
        "the same tick, never left open.",
        id="unattended-answers-permission-dialog",
    ),
    pytest.param(
        "A `permission_auto_deny` line is never answered by key: its countdown can expire between "
        "`read-screen` and `send-key`, and a key sent after that lands in the seat's input, not the "
        "dialog, so the tick lets the countdown deny it, names it in this tick's log line, and "
        "handles its `pane_clear` line as below.",
        id="auto-deny-never-answered-by-key",
    ),
    pytest.param(
        "A keystroke goes only to the surface the seat's launch recorded, addressed by UUID, never by "
        "a short ref: cmux reuses short refs, so a stale record could otherwise answer another seat's "
        "dialog.",
        id="keystroke-addressed-by-recorded-uuid",
    ),
    pytest.param(
        "On any missing or mismatched identity at any step below, send nothing and log it.",
        id="identity-mismatch-sends-nothing",
    ),
    pytest.param(
        "**Bind the record to its launch.** In the seat's launch scratch (the directory that holds "
        "its watch scratch), take the one `launch` row of `seat-lifecycle.tsv` whose sixth field is "
        "the record's workspace, and read its workspace UUID (eleventh field) and, on a `shared` row, "
        "its surface ref and UUID (tenth and twelfth fields).",
        id="binds-record-to-one-launch-row",
    ),
    pytest.param(
        "With no such row or several, `-` where a UUID belongs, or a `lineage` or `watcher` record, "
        "answer nothing and log it.",
        id="unbound-or-lineage-watcher-record-answers-nothing",
    ),
    pytest.param(
        "**Resolve the surface by UUID.** `cmux --id-format both workspace list` must show exactly one "
        "line holding both the record's workspace and the recorded workspace UUID.",
        id="workspace-ref-paired-with-recorded-uuid",
    ),
    pytest.param(
        "List the panes with `cmux --id-format both list-panes --workspace <workspace UUID>` and each "
        "pane's surfaces with `cmux --id-format both list-pane-surfaces --workspace <workspace UUID> "
        "--pane <pane>`, since without `--pane` it lists only the focused pane.",
        id="lists-every-pane-not-only-focused",
    ),
    pytest.param(
        "A `workspace` row's surface is the one surface those lists hold; a `shared` row's is its "
        "recorded surface, which must be listed on one line with both its ref and its UUID. "
        "With none or several, answer nothing and log it.",
        id="one-surface-or-recorded-shared-surface",
    ),
    pytest.param(
        "**Read the pane.** Read it with `cmux read-screen --surface <surface UUID> --lines 60` and "
        "check it shows the same question.",
        id="reads-pane-and-checks-same-question",
    ),
    pytest.param(
        "**Revalidate, then send.** Immediately before the keystroke, rerun the resolve step's "
        "listings and check they give the same workspace UUID and surface UUID; if anything changed, "
        "send nothing and log it.",
        id="revalidates-identity-before-sending",
    ),
    pytest.param(
        "Accept a narrow in-scope command with `cmux send-key --force --surface <surface UUID> 1`, "
        "never option 2 (\"don't ask again\" saves a standing allow rule).",
        id="accept-by-uuid-never-option-2",
    ),
    pytest.param(
        "Decline anything destructive, out of scope or guard-bypassing with "
        "`cmux send-key --force --surface <surface UUID> escape`, then tell the seat that the "
        "call is refused: it is not rerun as a script, reworded, split or done with another tool, "
        f"session or subagent. {REFUSAL_EXCEPTION}",
        id="decline-by-uuid-then-report-refusal",
    ),
    pytest.param(
        "A borderline call is declined, never held.",
        id="borderline-declined",
    ),
    pytest.param(
        "Read the pane back and log the command and the answer.",
        id="reads-back-and-logs",
    ),
    pytest.param(
        "`--force` is required, since cmux refuses to send into an open dialog without it.",
        id="force-required",
    ),
    pytest.param(
        "Other reasons (`trust_dialog`, `ask_user_question`) are not answered by key: name them in the "
        "log line and follow Stop rules.",
        id="other-reasons-not-answered-by-key",
    ),
    pytest.param(
        "When no denial came before and the seat has not moved since, nudge it to go on.",
        id="pane-clear-nudges-unmoved-seat",
    ),
]


@pytest.mark.parametrize("clause", DIRECTOR_PANE_CLAUSES)
def test_director_card_tick_pane_clause(clause):
    tick = _flat(_director_section("Tick protocol"))
    assert clause in tick, f"director tick must carry the whole clause: {clause}"


def test_director_card_declined_dialog_is_final():
    assert_paragraph(
        DIRECTOR_CARD,
        DIRECTOR_DECLINE,
        "the director must tell the seat that a declined call is final",
    )


def test_director_card_pane_clear_after_a_denial_is_final():
    assert_paragraph(
        DIRECTOR_CARD,
        DIRECTOR_PANE_CLEAR,
        "a cleared dialog must not turn a denial into a nudge to go on",
    )


def test_director_card_tick_never_addresses_a_dialog_by_short_ref():
    tick = _flat(_director_section("Tick protocol"))
    for stale in (
        "`cmux list-pane-surfaces --workspace <workspace>`",
        "--surface <surface> ",
        "--surface <surface>`",
    ):
        assert stale not in tick, (
            f"director tick must not resolve or address a dialog by short ref: {stale}"
        )
    assert set(re.findall(r"--surface <[^>]*>", tick)) <= {"--surface <surface UUID>"}


def test_director_card_tick_reads_lineage_and_watcher_records():
    tick = _flat(_director_section("Tick protocol"))
    assert "A line whose workspace field is `lineage` or `watcher`" in tick, (
        "director tick must name the lineage and watcher keys of pane-episodes.log"
    )
    assert "is read like a pane" in tick, (
        "director tick must read a lineage or watcher line like a pane's"
    )
    assert "Never ask a seat to rerun a step for these lines." in tick, (
        "director tick must never order a rerun for a pane record"
    )
    assert "A line whose final tab-separated field is `torn_line` is a write that was cut short" in tick, (
        "director tick must skip any line whose final field is torn_line"
    )


def assert_supervised_seat_card_documents_checkin_protocol(
    card: Path | str, checkin: str = CHECKIN_ABS
) -> None:
    if isinstance(card, Path):
        text = card.read_text(encoding="utf-8")
        card_name = card.name
    else:
        text = str(card)
        card_name = "card"

    marker = "\n## Channel\n"
    assert marker in text, f"{card_name} must have a '## Channel' section"
    channel = _flat(text.split(marker, 1)[1].split("\n## ", 1)[0])

    assert "<director-scratch>/checkins.md" in channel, (
        f"{card_name} must document the <director-scratch>/checkins.md path"
    )
    assert (
        "With no director scratch in the brief, send the check-in as a message."
    ) in channel, (
        f"{card_name} must state the message fallback when the brief names no director scratch"
    )
    assert "do not also send the same check-in as a message" in channel, (
        f"{card_name} must forbid sending a duplicate message for a check-in written to the file"
    )
    assert (
        "`packet final: <path>` and the part-path notice stay `SendMessage`" in channel
    ), (
        f"{card_name} must keep packet final and the part-path notice as SendMessage"
    )
    assert f"`{checkin} <director-scratch> <seat> <state> <ask> [" in channel, (
        f"{card_name} must specify the check-in line format (time from `date`, seat id, state, one-line ask)"
    )
    assert (
        "--watch-scratch <w>" in channel
        and "--log <l>" in channel
        and "--ask-n <n>" in channel
    ), (
        f"{card_name} must name --watch-scratch, --log and --ask-n in the check-in command"
    )
    assert (
        "`<w>/ask-<n>.md` holding it" in channel
        and "`SendMessage ask-<n>.md sha256=<hex>` in `<l>`" in channel
    ), (
        f"{card_name} must bind a blocking ask to its ask file content and send record"
    )
    assert "cannot wait 30 minutes" in channel or "can't wait 30 minutes" in channel, (
        f"{card_name} must specify that direct messages stay for things that cannot wait 30 minutes"
    )
    assert (
        "stall" in channel
        and "guard denial" in channel
        and "secret hit" in channel
    ), (
        f"{card_name} must name stall, guard denial, and secret hit as urgent message triggers"
    )


def test_roll_card_documents_checkin_protocol():
    assert_supervised_seat_card_documents_checkin_protocol(ROLL_CARD, CHECKIN_HOME)


def test_chart_card_documents_checkin_protocol():
    assert_supervised_seat_card_documents_checkin_protocol(CHART_CARD)


def test_roll_and_chart_cards_name_the_blocking_ask_arguments():
    for card in (ROLL_CARD, CHART_CARD):
        text = _flat(card.read_text(encoding="utf-8"))
        for flag in ("--watch-scratch", "--log", "--ask-n"):
            assert flag in text, f"{card.name} check-in command must name {flag}"


def test_roll_card_checkin_command_is_accepted_for_a_blocking_ask(tmp_path: Path):
    import hashlib

    text = _flat(_roll())
    match = re.search(r"`(" + re.escape(CHECKIN_HOME) + r" [^`]+)`", text)
    assert match, "roll card must show the home-relative checkin.sh command"
    tokens = match.group(1).replace("[", "").replace("]", "").split()
    director = tmp_path / "director"
    watch = tmp_path / "watch"
    director.mkdir()
    watch.mkdir()
    channel = _flat(text.split("## Channel", 1)[1].split("\n## ", 1)[0])
    ask_loc = re.match(r"`(<[a-z-]+>)/ask-N\.md`", channel)
    assert ask_loc and ask_loc.group(1) == "<watch-scratch>", (
        "roll card Channel must place ask-N.md in <watch-scratch>, the <w> the check-in command reads"
    )
    log = watch / "asks.log"
    ask_file = watch / "ask-1.md"
    ask_file.write_text("which base should row 9 use?\n", encoding="utf-8")
    log.write_text(
        "2026-10-19T10:00:00 SendMessage ask-1.md sha256="
        + hashlib.sha256(ask_file.read_bytes()).hexdigest()
        + "\n",
        encoding="utf-8",
    )
    fill = {
        "<director-scratch>": str(director),
        "<seat>": "roll-1",
        "<state>": "parked on row 9",
        "<ask>": "which base should row 9 use?",
        "<w>": str(watch),
        "<l>": str(log),
        "<n>": "1",
    }
    argv = [fill.get(tok, tok) for tok in tokens[1:]]
    assert not [a for a in argv if a.startswith("<")], f"unfilled placeholder in {argv}"
    done = subprocess.run(
        ["bash", str(ROOT / "scripts" / "checkin.sh"), *argv], text=True, capture_output=True, timeout=30
    )
    assert done.returncode == 0, done.stdout + done.stderr
    written = (director / "checkins.md").read_text(encoding="utf-8").splitlines()
    assert len(written) == 1 and written[0].endswith("| ask: which base should row 9 use?"), written


def test_director_card_documents_checkin_protocol():
    tick = _flat(_director_section("Tick protocol"))
    assert "Read new check-ins since the last tick:" in tick
    assert "<director-scratch>/checkins.md" in tick, (
        "director card tick protocol must name <director-scratch>/checkins.md"
    )
    assert (
        f"`bash {CHECKIN_HOME} --tick <director-scratch>`" in tick
        and "relay each `ASK <seat>: <ask>` line it prints by `SendMessage`" in tick
        and f"`bash {CHECKIN_HOME} --ack <director-scratch> <cursor>`" in tick
        and "`CURSOR`" in tick
        and "`UNPARSED:`" in tick
    ), (
        "director card tick protocol must name the check-in format"
    )
    assert "cannot wait 30 minutes" in tick or "can't wait 30 minutes" in tick, (
        "director card tick protocol must specify that messages stay for things that cannot wait 30 minutes"
    )
    assert "stall" in tick and "guard denial" in tick and "secret hit" in tick, (
        "director card tick protocol must name stall, guard denial, and secret hit"
    )

    channel = _flat(_director_section("Channel"))
    assert "<director-scratch>/checkins.md" in channel, (
        "director card Channel must name <director-scratch>/checkins.md"
    )
    assert f"supervised seats write them with `{CHECKIN_HOME}`" in channel, (
        "director card Channel must state supervised seats write check-ins with scripts/checkin.sh"
    )
    assert "tick step 0 runs its `--tick` mode, relays, then `--ack`" in channel, (
        "director card Channel must state tick step 0 runs the tick, relays, then acks"
    )


@pytest.mark.parametrize(
    "omission,expected_error",
    [
        (
            "no_channel",
            "must have a '## Channel' section",
        ),
        (
            "no_path",
            "must document the <director-scratch>/checkins.md path",
        ),
        (
            "no_fallback",
            "must state the message fallback when the brief names no director scratch",
        ),
        (
            "duplicate_message",
            "must forbid sending a duplicate message for a check-in written to the file",
        ),
        (
            "packet_final_moved",
            "must keep packet final and the part-path notice as SendMessage",
        ),
        (
            "no_format",
            "must specify the check-in line format (time from `date`, seat id, state, one-line ask)",
        ),
        (
            "no_binding",
            "must bind a blocking ask to its ask file content and send record",
        ),
        (
            "no_args",
            "must name --watch-scratch, --log and --ask-n in the check-in command",
        ),
        (
            "no_urgent_wait",
            "must specify that direct messages stay for things that cannot wait 30 minutes",
        ),
        (
            "no_triggers",
            "must name stall, guard denial, and secret hit as urgent message triggers",
        ),
    ],
)
def test_card_without_checkin_instruction_fails(
    tmp_path: Path, omission: str, expected_error: str
):
    base_channel = (
        f"Run `{CHECKIN_ABS} <director-scratch> <seat> <state> <ask> "
        "[--watch-scratch <w> --log <l> --ask-n <n>]` (routine check-ins, to `<director-scratch>/checkins.md`) "
        "and do not also send the same check-in as a message. "
        "A non-`none` ask is refused without the flags, `<w>/ask-<n>.md` holding it, and "
        "`SendMessage ask-<n>.md sha256=<hex>` in `<l>` after sending. "
        "With no director scratch in the brief, send the check-in as a message. "
        "`packet final: <path>` and the part-path notice stay `SendMessage`, as does anything "
        "that cannot wait 30 minutes (a stall, guard denial, secret hit).\n"
        "Waiting = write the ask and end the turn; never poll.\n"
    )
    if omission == "no_channel":
        content = "# TEST\n\n## Writes allowed\nNone.\n"
    elif omission == "no_path":
        content = "# TEST\n\n## Channel\n" + base_channel.replace("<director-scratch>/checkins.md", "")
    elif omission == "no_fallback":
        content = "# TEST\n\n## Channel\n" + base_channel.replace("send the check-in as a message.", "wait.")
    elif omission == "duplicate_message":
        content = "# TEST\n\n## Channel\n" + base_channel.replace("do not also send the same check-in as a message", "send the same check-in by message")
    elif omission == "packet_final_moved":
        content = "# TEST\n\n## Channel\n" + base_channel.replace("stay `SendMessage`", "move to the file")
    elif omission == "no_format":
        content = "# TEST\n\n## Channel\n" + base_channel.replace(f"{CHECKIN_ABS} <director-scratch> <seat> <state> <ask>", "freeform notes")
    elif omission == "no_args":
        content = "# TEST\n\n## Channel\n" + base_channel.replace(" --ask-n <n>", "")
    elif omission == "no_binding":
        content = "# TEST\n\n## Channel\n" + base_channel.replace(" sha256=<hex>", "")
    elif omission == "no_urgent_wait":
        content = "# TEST\n\n## Channel\n" + base_channel.replace("cannot wait 30 minutes", "are urgent")
    elif omission == "no_triggers":
        content = "# TEST\n\n## Channel\n" + base_channel.replace("(a stall, guard denial, secret hit)", "(emergencies)")
    else:
        raise ValueError(f"unknown omission: {omission}")

    fixture_card = tmp_path / f"fixture_{omission}.md"
    fixture_card.write_text(content, encoding="utf-8")
    with pytest.raises(AssertionError) as exc_info:
        assert_supervised_seat_card_documents_checkin_protocol(fixture_card)
    assert expected_error in str(exc_info.value)


def test_roll_card_keeps_packet_final_and_part_path_over_sendmessage():
    text = _flat(_roll())
    assert 'until you receive "packet final: <this packet\'s path>" over SendMessage' in text, (
        "roll card must keep the 'packet final' wait rule over SendMessage"
    )
    assert "send `packet final: <path>` once over `SendMessage` to the label it prints (its `ListAgents` name)" in text, (
        "roll card must route `packet final: <path>` over `SendMessage`"
    )
    packet = _flat(HANDOFF_PACKET_TEMPLATE.read_text(encoding="utf-8"))
    assert "send the new part's absolute path to the successor over `SendMessage`" in packet, (
        "the packet template must route the part-path notice over `SendMessage`"
    )


def test_director_card_requires_director_scratch_line_in_supervised_briefs():
    text = _flat(DIRECTOR_CARD.read_text(encoding="utf-8"))
    assert (
        "the brief MUST include one line of exactly the form "
        "`Director scratch: <absolute path>`"
    ) in text
    assert "MUST create `<director-scratch>/checkins.md` before that seat launches" in text


def test_roll_handoff_template_carries_director_scratch_line():
    text = HANDOFF_PACKET_TEMPLATE.read_text(encoding="utf-8")
    template = text.split("### Handoff packet template", 1)[1]
    assert "\nDirector scratch: <absolute path" in template.split("## § 1 Rows", 1)[0]
    assert "Carry the `Director scratch:` line forward verbatim into every `handoff-<seat>.txt` § 0" in _flat(text)
    flat = _flat(_roll())
    assert "Read `<director-scratch>` from the `Director scratch: <absolute path>` line in your brief." in flat
    assert "Read `<director-scratch>` from the `Director scratch: <absolute path>` line in your brief." in _flat(
        CHART_CARD.read_text(encoding="utf-8")
    )


def test_roll_handoff_template_defines_builder_record_section():
    text = HANDOFF_PACKET_TEMPLATE.read_text(encoding="utf-8")
    template = text.split("### Handoff packet template", 1)[1].split("```", 2)[1]
    assert "\n## § 7 Builder record\n" in template, "handoff template must define § 7"
    section = template.split("## § 7 Builder record\n", 1)[1]
    assert "outcome" in section, "§ 7 must hold row outcomes"
    assert "<counts>" in section, "§ 7 must hold the close counts"
    assert (
        "rounds-to-APPROVE, BUG classes per builder per row class" in section
    ), "§ 7 must hold rounds-to-APPROVE and BUG classes per builder per row class"


def test_director_card_keeps_packet_final_and_part_path_as_sendmessage():
    channel = _flat(_director_section("Channel"))
    assert "`packet final` and the part-path notice stay `SendMessage`" in channel


def test_roll_card_forbids_test_only_policy_seam():
    # Every brief renders from the builder-brief template, which owns this text.
    flat = _flat(BUILDER_BRIEF_TEMPLATE.read_text(encoding="utf-8"))
    assert (
        'no "test-only" env/CLI/cwd seam in guard or policy code' in flat
    ), "builder brief template must forbid test-only policy seams in guard or policy code"
    assert (
        'Builder briefs must forbid "test-only" policy seams in guard or policy code'
        in flat
    ), "builder brief template must require briefs to forbid test-only policy seams"
    assert (
        "tests must use scratch copies of scripts/configs or real injection boundaries"
        in flat
    ), "builder brief template must require scratch copies or real injection boundaries for tests"


def _is_allowed_process_exit_arg(arg: str) -> bool:
    arg = arg.strip()
    if arg in {"0", "1"}:
        return True
    if re.match(r"^.+\?\s*0\s*:\s*1$", arg):
        return True
    return False


def _collect_brief_templates(references_dir: Path | None = None) -> list[Path]:
    if references_dir is None:
        references_dir = ROOT / "skills" / "orchestrate" / "references"
    templates: list[Path] = list(references_dir.rglob("*.md"))
    review_briefs = references_dir / "review-briefs"
    if review_briefs.is_dir():
        for script in sorted(review_briefs.iterdir()):
            if script.is_file() and script.suffix in {".sh", ".bash"} and script not in templates:
                templates.append(script)
    return sorted(templates)


def _check_brief_templates_process_exit(references_dir: Path | None = None) -> None:
    templates = _collect_brief_templates(references_dir)
    for template_path in templates:
        content = template_path.read_text(encoding="utf-8")
        for m in re.finditer(r"process\.exit\(([^)]*)\)", content):
            arg = m.group(1).strip()
            assert _is_allowed_process_exit_arg(
                arg
            ), f"{template_path.name}: disallowed process.exit({arg}); only numeric literals 0, 1 and numeric ternary process.exit(cond ? 0 : 1) are allowed"


def test_brief_templates_reject_boolean_process_exit():
    _check_brief_templates_process_exit()

    template_text = BUILDER_BRIEF_TEMPLATE.read_text(encoding="utf-8")
    assert (
        "Dependency-style version guards use a numeric `process.exit(cond ? 0 : 1)`."
        in template_text
    ), "builder brief template must require numeric exit in version guard"


def test_brief_templates_guard_catches_boolean_exit_in_scratch_template(tmp_path: Path):
    scratch_refs = tmp_path / "references"
    scratch_refs.mkdir()
    target_md = scratch_refs / "codex-exec-form.md"
    target_md.write_text("process.exit(cond);\n", encoding="utf-8")
    with pytest.raises(AssertionError, match=r"codex-exec-form\.md: disallowed process\.exit\(cond\)"):
        _check_brief_templates_process_exit(scratch_refs)

    scratch_review = scratch_refs / "review-briefs"
    scratch_review.mkdir()
    target_md.write_text("process.exit(0);\n", encoding="utf-8")
    target_sh = scratch_review / "delta-review.sh"
    target_sh.write_text("process.exit(cond);\n", encoding="utf-8")
    with pytest.raises(AssertionError, match=r"delta-review\.sh: disallowed process\.exit\(cond\)"):
        _check_brief_templates_process_exit(scratch_refs)


def test_brief_templates_process_exit_allowed_and_disallowed_arguments(tmp_path: Path):
    scratch_refs = tmp_path / "references"
    scratch_refs.mkdir()
    scratch_file = scratch_refs / "sample.md"

    for allowed in [
        "process.exit(0)",
        "process.exit(1)",
        "process.exit(cond ? 0 : 1)",
        "process.exit(x > 0 ? 0 : 1)",
        "process.exit(version >= 18 ? 0 : 1)",
    ]:
        scratch_file.write_text(f"{allowed}\n", encoding="utf-8")
        _check_brief_templates_process_exit(scratch_refs)

    for disallowed in [
        "process.exit(cond)",
        "process.exit(true)",
        "process.exit(false)",
        "process.exit(2)",
        "process.exit(cond ? 1 : 0)",
        "process.exit()",
    ]:
        scratch_file.write_text(f"{disallowed}\n", encoding="utf-8")
        with pytest.raises(AssertionError, match="disallowed process\\.exit"):
            _check_brief_templates_process_exit(scratch_refs)


def test_roll_card_mutation_matrix_builders_run_concurrently():
    flat = _flat(BUILDER_BRIEF_TEMPLATE.read_text(encoding="utf-8"))
    assert (
        "Mutation-matrix builders run independent mutations concurrently and write the hand-back incrementally."
        in flat
    ), "roll card brief template must instruct mutation-matrix builders to run independent mutations concurrently and write hand-back incrementally"


def test_director_card_enforces_reply_number_matching():
    flat = _flat(DIRECTOR_CARD.read_text(encoding="utf-8"))
    assert (
        "Every driver ask (`ask-N.md`) must be answered strictly by `reply-N.md` matching the same index N"
        in flat
    ), "director card must require reply-N.md to match ask-N.md index"
    assert (
        "Never advance or desynchronize reply indices, which masks future asks from ask-watch"
        in flat
    ), "director card must forbid advancing or desynchronizing reply indices"


def test_director_card_reports_declined_seat_prompt_as_final():
    assert_paragraph(
        DIRECTOR_CARD,
        DIRECTOR_COMMANDS,
        "the director must tell the seat to report the refusal and continue",
    )


def test_roll_card_requires_deduplicated_launch_count_in_checkins_and_packets():
    flat = _flat(_roll())
    assert (
        "Every check-in and packet prints the deduplicated launch count against the budget."
        in flat
    ), "roll card must require deduplicated launch count in check-ins and packets"


CHART_SYNTHESIZE = (
    ROOT / "skills" / "chart-wave" / "references" / "13-step-3-synthesize.md"
)
PARK_CAUSES = ["spec", "design", "builder", "reviewer-disagreement"]


def test_park_shape_names_cause_with_exactly_the_four_values():
    flat = _flat(ORCHESTRATE_SKILL.read_text(encoding="utf-8"))
    match = re.search(
        r"`PARKED \(final\|until\) · expires: YYYY-MM-DD · cause: <([^>]*)> · <reason>`",
        flat,
    )
    assert match, "SKILL.md park shape must read `PARKED (final|until) · expires: YYYY-MM-DD · cause: <...> · <reason>`"
    assert match.group(1).split("|") == PARK_CAUSES, (
        "SKILL.md park shape must list exactly the cause values "
        "spec|design|builder|reviewer-disagreement in that order"
    )
    assert "**`cause:` is required**" in flat, "SKILL.md must say `cause:` is required"


def test_roll_card_cap_paragraph_names_cause():
    card = _roll()
    paragraph = next(
        (
            block
            for block in card.split("\n\n")
            if block.startswith("**Review convergence")
        ),
        None,
    )
    assert paragraph is not None, "roll card must keep its Review convergence paragraph"
    assert "`cause:`" in _flat(paragraph), (
        "roll card review-convergence paragraph must name that a cap park carries `cause:`"
    )


def test_chart_synthesize_remints_a_parked_row_by_each_cause():
    flat = _flat(CHART_SYNTHESIZE.read_text(encoding="utf-8"))
    routes = {
        "spec": "`spec` → rewrite the row (an election if it changes intent)",
        "design": "`design` → a short design spike by a judgment model (Opus or Sol) before any build row",
        "builder": "`builder` → re-mint with a bigger builder named in the row",
        "reviewer-disagreement": "`reviewer-disagreement` → goes to Andrew",
    }
    assert list(routes) == PARK_CAUSES
    for cause, route in routes.items():
        assert route in flat, f"chart-wave step 3 must carry the re-mint route for cause {cause}"
    assert "A park with no `cause:` (an older park) → CHART assigns one from the park's reason before re-minting" in flat, (
        "chart-wave step 3 must tell CHART to assign a cause to an older park before re-minting"
    )


CHART_INTENT_CONTRACTS = (
    ROOT / "skills" / "chart-wave" / "references" / "01-intent-contracts.md"
)


def test_chart_intent_contracts_park_shape_carries_cause_with_the_four_values():
    flat = _flat(CHART_INTENT_CONTRACTS.read_text(encoding="utf-8"))
    match = re.search(
        r"`PARKED \(final\|until\) · expires: YYYY-MM-DD · cause: <([^>]*)> · <reason>`",
        flat,
    )
    assert match, "chart-wave intent-contracts park shape must read `PARKED (final|until) · expires: YYYY-MM-DD · cause: <...> · <reason>`"
    assert match.group(1).split("|") == PARK_CAUSES, (
        "chart-wave intent-contracts park shape must list exactly the cause values "
        "spec|design|builder|reviewer-disagreement in that order"
    )
    assert "`orchestrate/SKILL.md` § 7" in flat, (
        "chart-wave intent-contracts must keep pointing at SKILL.md § 7 as the home of the park shape"
    )


SUPERVISED_CARDS = (
    (ROLL_CARD, CHECKIN_HOME),
    (CHART_CARD, CHECKIN_ABS),
    (DIRECTOR_CARD, CHECKIN_HOME),
)


def test_supervised_cards_invoke_checkin_by_cwd_independent_path():
    # A seat can start in any --cwd, so a repo-relative scripts/checkin.sh exits 127 there.
    for card, checkin in SUPERVISED_CARDS:
        text = card.read_text(encoding="utf-8")
        assert checkin in text, f"{card.name} must invoke checkin.sh as {checkin}"
        bare = re.findall(r"(?<![/\w])scripts/checkin\.sh", text)
        assert not bare, f"{card.name} must not use the repo-relative scripts/checkin.sh ({len(bare)} found)"


def test_roll_and_chart_cards_bind_the_ask_log_to_a_seat_owned_path():
    for card in (ROLL_CARD, CHART_CARD):
        text = card.read_text(encoding="utf-8")
        flat = _flat(text)
        assert (
            "`<w>` is your watch scratch, `<l>` is `<w>/asks.log`; append that line" in flat
        ), f"{card.name} must bind <l> to <w>/asks.log and tell the seat to append the record"
        writes = _flat(text.split("## Writes allowed", 1)[1].split("\n## ", 1)[0])
        assert "`<watch-scratch>/asks.log`" in writes, (
            f"{card.name} Writes allowed must cover <watch-scratch>/asks.log"
        )



def test_chart_writes_allowed_names_the_ask_file():
    text = CHART_CARD.read_text(encoding="utf-8")
    writes = _flat(text.split("## Writes allowed", 1)[1].split("\n## ", 1)[0])
    assert "`<watch-scratch>/ask-N.md`" in writes, (
        "chart.md Writes allowed must cover <watch-scratch>/ask-N.md"
    )



def test_ask_location_is_one_path_across_blocking_ask_form_channel_and_writes_allowed():
    for card in (ROLL_CARD, CHART_CARD):
        text = card.read_text(encoding="utf-8")
        flat = _flat(text)
        channel = _flat(text.split("## Channel", 1)[1].split("\n## ", 1)[0])
        assert channel.startswith("`<watch-scratch>/ask-N.md`"), (
            f"{card.name} Channel must place ask-N.md in <watch-scratch>"
        )
        assert "`<w>` is your watch scratch" in flat and "`<w>/ask-<n>.md` holding it" in flat, (
            f"{card.name} blocking-ask form must read the ask from <w>, the watch scratch"
        )
        assert "`<scratch>/ask-N.md`" not in flat, (
            f"{card.name} must not name a second ask location `<scratch>/ask-N.md`"
        )
    roll = _roll()
    writes = _flat(roll.split("## Writes allowed", 1)[1].split("\n## ", 1)[0])
    assert "`<watch-scratch>/ask-N.md`" in writes, "roll Writes allowed must place ask-N.md in <watch-scratch>"


def test_review_and_merge_text_points_at_the_installed_harness_rules():
    """EO46b: the two formerly stale orchestrate restatements are gone and the
    replacing text names the installed harness rule file."""
    orch = " ".join(ORCHESTRATE_SKILL.read_text(encoding="utf-8").split())
    assert "The reviewer **merges" not in orch, "stale merge restatement is back"
    assert "Post-fix verification is one scoped check" not in orch, (
        "stale post-fix restatement is back"
    )
    assert "`~/.claude/rules/harness.md` § Merge" in orch
    assert "`~/.claude/rules/harness.md` § Review and evidence" in orch


def test_merge_classes_section_names_no_executor():
    """EO46b r3: the *Merge classes* section computes the rung and points at
    the installed merge rule; it never names an executor of its own."""
    text = ORCHESTRATE_SKILL.read_text(encoding="utf-8")
    start = text.index("## Merge classes: ceremony lanes and who merges")
    end = text.index("\n## ", start + 1)
    section = " ".join(text[start:end].split())
    for stale in (
        "**the user merges**",
        "the user merges,",
        "the interactive ROLL merges it itself",
        "recommend-rung PR for the user",
        "set the executor",
    ):
        assert stale not in section, f"Merge classes names an executor again: {stale}"
    assert "`~/.claude/rules/harness.md` § Merge" in section


def test_merge_rule_pointer_call_sites_are_exactly_the_named_ones():
    """EO46H2, widened by OAT1: every place SKILL.md states who merges points
    at the installed merge rule, and nowhere else does. Five call sites: the
    Flow review step, the Flow answer-consumer recommend bullet, the Merge
    classes *Which rung?* bullet, Merge classes step 4, and the codex-built
    merge-right cap. An exact count catches both a corrupted pointer and a
    stray extra one."""
    pointer = "`~/.claude/rules/harness.md` § Merge"
    text = ORCHESTRATE_SKILL.read_text(encoding="utf-8")
    flat = " ".join(text.split())
    assert flat.count(pointer) == 5, (
        f"expected exactly 5 merge-rule pointers, found {flat.count(pointer)}"
    )

    flow_start = text.index("\n## Flow")
    flow = " ".join(text[flow_start:text.index("\n## ", flow_start + 1)].split())
    flow_site = "Who merges, and when CI and head pinning are required, is the installed merge rule: " + pointer
    assert flow_site in flow, "Flow review step lost its merge-rule pointer"

    start = text.index("## Merge classes: ceremony lanes and who merges")
    section = " ".join(text[start:text.index("\n## ", start + 1)].split())
    rung_site = "The rung is an input; who runs the merge is the installed merge rule, " + pointer
    assert rung_site in section, "Merge classes *Which rung?* lost its merge-rule pointer"
    step4_site = (
        "**The resolved rung is an input, not the executor.** Who runs the merge is "
        "the installed merge rule: " + pointer
    )
    assert step4_site in section, "Merge classes step 4 lost its merge-rule pointer"
    assert section.count(pointer) == 2, "Merge classes must hold exactly 2 pointers"


def test_ready_pr_lines_state_the_rung_and_point_at_the_merge_rule():
    """OAT1: the recommend-rung lines state the rung (recommend: landing is not
    session-owned) and leave who merges to the installed merge rule. None may
    state "stops at a ready PR" as a merge rule, which would stop a seat that
    holds an applicable standing merge grant."""
    pointer = "`~/.claude/rules/harness.md` § Merge"
    text = ORCHESTRATE_SKILL.read_text(encoding="utf-8")
    flat = " ".join(text.split())
    for line_no, line in enumerate(text.splitlines(), 1):
        assert "stops at a ready PR" not in line, (
            f"SKILL.md:{line_no} states 'stops at a ready PR' as a merge rule again"
        )
    for stale in ("stops at a ready PR", "stop at a ready PR", "stays a ready PR"):
        assert stale not in flat, f"SKILL.md states '{stale}' as a merge rule again"

    answer_site = (
        "A recommend-rung PR stays at recommend (§ *Merge classes*; who merges is "
        + pointer + "); an answer can say *land it next*"
    )
    assert answer_site in flat, "answer-consumer recommend bullet lost its merge-rule pointer"

    start = text.index("## Merge classes: ceremony lanes and who merges")
    section = " ".join(text[start:text.index("\n## ", start + 1)].split())
    step4 = section[section.index("**The resolved rung is an input, not the executor.**"):]
    step4 = step4[:step4.index("- **gated-apply** →")]
    assert pointer in step4, "Merge classes step 4 lost its merge-rule pointer"
    assert (
        pointer + " (on home machines also `~/.claude/rules/harness-local.md`)."
    ) in step4, "Merge classes step 4 lost its machine-override clause (harness-local.md)"
    assert (
        "- **recommend** → open the PR (draft→ready) and attach the evidence; "
        "landing is not session-owned."
    ) in step4, "step 4 recommend bullet no longer states the rung"
    assert (
        "is still a **recommend-rung PR**, whose landing is not session-owned (step 4)."
    ) in section, "light-tag paragraph no longer defers to step 4"

    cap_site = (
        "It is therefore capped at **recommend** regardless of the rung its maximum MC "
        "would otherwise resolve; who merges is " + pointer + "."
    )
    assert cap_site in flat, "codex-built merge-right cap lost its merge-rule pointer"


def test_roll_card_seat_removes_its_own_merged_worktrees():
    flat = _flat(_roll())
    assert (
        "Cleanup: after `merge-pr.sh` succeeds, run the `roll-land.sh` plan's non-force"
        " `git worktree remove` lines for the row's roots in `<scratch>/lane-roots.tsv`"
        " (the only source; never a glob), one per call with the literal path, skipping and"
        " naming any root that is dirty or has an open PR."
    ) in flat
    assert "Until the removal guard is applied" not in flat
    assert "hand the lines up once at close" not in flat


ROLL_WRAP_DRAIN_CLAUSES = [
    pytest.param(
        "finish only each in-flight row's current round (no new round starts in the draining seat)",
        id="current-round-only-drain",
    ),
    pytest.param(
        "a row whose next step is already in flight may finish that one step up to STOP + 30k tokens, then the seat stops hard",
        id="bounded-overrun",
    ),
    pytest.param(
        "append-only from here (step (4)'s `<fill>` values are the one in-place edit)",
        id="fill-is-the-one-in-place-edit",
    ),
    pytest.param(
        "helper-added rows carry `<fill>` values to replace in place before `--check`",
        id="fill-replaced-in-place",
    ),
    pytest.param(
        "its brief's `HANDBACK:` path on the row's `hand-back and result paths:` line",
        id="handback-path-on-ledger-label",
    ),
]


@pytest.mark.parametrize("clause", ROLL_WRAP_DRAIN_CLAUSES)
def test_roll_card_pins_wrap_drain_and_bounded_overrun(clause):
    stop = _flat(card_section(_roll(), "Stop rules"))
    assert clause in stop, f"ROLL Stop rules must carry the whole clause: {clause}"


DESIGN_SEAT_BRIEF = ROOT / "skills" / "orchestrate" / "references" / "design-seat-brief.md"


def test_director_card_filing_step_names_the_batch_form():
    filing = _flat(_director_section("Filing fallout"))
    assert "foundry `standards/delegation-loop.md`" in filing, (
        "director card filing step must cite foundry standards/delegation-loop.md as the rule's home"
    )
    assert "file as one row per file area" in filing, (
        "director card filing step must name the batch form: one row per file area"
    )
    assert (
        "one ticket, one batched PR, one fresh Claude review, "
        "one second-family pass over the batch"
    ) in filing, "director card filing step must spell out what one batched row carries"
    assert "Never one ticket per finding." in filing, (
        "director card filing step must refuse one ticket per finding"
    )


def test_director_card_filing_step_exempts_a_same_pr_fix_from_a_ticket():
    filing = _flat(_director_section("Filing fallout"))
    assert "A finding fixed inside the same PR files no ticket;" in filing, (
        "director card filing step must say a same-PR fix files no ticket"
    )
    assert "clear it with `scripts/review settle`." in filing, (
        "director card filing step must clear a same-PR fix with scripts/review settle"
    )
    assert (
        "Where settle cannot clear it, today's Hardening line with a ticket stands "
        "until the gate accepts a ticketless fixed form (HARDENING-FIXED-FORM1)."
    ) in filing, (
        "director card filing step must keep the ticketed Hardening line until HARDENING-FIXED-FORM1"
    )


def test_director_card_filing_step_keeps_a_bug_as_its_own_row():
    filing = _flat(_director_section("Filing fallout"))
    assert "A BUG still files its own row." in filing, (
        "director card filing step must keep a BUG as its own row"
    )


def test_director_card_records_the_dl2_interim_by_hand():
    filing = _flat(_director_section("Filing fallout"))
    assert (
        "from 2026-11-09 the director applies DL2 (a guard row at the review cap "
        "goes to a design lane, not a granted round) by hand until DL2 builds."
    ) in filing, "director card must record the DL2 interim applied by hand from 2026-11-09"


def test_brief_templates_ticket_a_harden_as_the_batch_form_and_keep_the_hardening_grammar():
    design = _flat(DESIGN_SEAT_BRIEF.read_text(encoding="utf-8"))
    builder = _flat(BUILDER_BRIEF_TEMPLATE.read_text(encoding="utf-8"))
    assert "or ticket it (one batched row per file area)" in design, (
        "design seat brief must name the batch form where it says to ticket a harden"
    )
    assert "or ticketed in one batched row per file area)" in builder, (
        "builder brief template must name the batch form where it says a harden is ticketed"
    )
    # A parser reads the Design hardening lines: their grammar stays byte-identical.
    for form in (
        "`Design hardening: <repo-relative-path>:<line> — folded in <commit>` "
        "(7 to 40 lowercase hex, the design commit)",
        "`Design hardening: <repo-relative-path>:<line> — ticket <ID>`",
    ):
        assert form in design, f"design seat brief must keep the grammar form: {form}"
    assert "`Design hardening: <path>:<line> — folded in <commit>`" in builder, (
        "builder brief template must keep the Design hardening folded-in form"
    )


# The design seat's never-hand-off paragraph and its Design hardening grammar
# line, byte for byte as they stood when the done.txt step was added (QX18).
DESIGN_SEAT_NEVER_HANDS_OFF = '**A design seat never hands off.** No packet, no successor, no WRAP stop, whatever a status line or a `WRAP` file says (rule set 2026-10-24). Finish the design in this seat; if it truly cannot finish, tell `<SUPERVISOR>`, who splits the row. Never a handoff.'
DESIGN_SEAT_HARDENING_LINE = "   If the pass returns `changes_requested` with no open BUG (hardens and nits only), do not park the row: fold each harden into the design, or ticket it (one batched row per file area), and add one line per harden to the row lines, in the form `Design hardening: <repo-relative-path>:<line> — folded in <commit>` (7 to 40 lowercase hex, the design commit) or `Design hardening: <repo-relative-path>:<line> — ticket <ID>`, using the receipt's own `file:line`. Two hardens at one locator need two lines; nits need none. A BUG still parks the row. The dispatch gate (`design_tier.py gate`) prints each matched line, and the build brief's `Review checks:` line carries each folded one."
DESIGN_SEAT_DONE_STEP = (
    "5. `done.txt` last: after the supervisor has READY.md's path, or after a park, "
    "write `done.txt` in the `watcher_scratch=` path the launcher printed as your last action and say nothing more. "
    "That `done.txt` is what `launch-seat.sh retire` closes a design seat on; "
    "a design seat has no successor."
)


def test_design_seat_brief_ends_with_done_txt_and_keeps_its_never_hand_off_rules():
    text = DESIGN_SEAT_BRIEF.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert DESIGN_SEAT_DONE_STEP in lines, (
        "design seat brief must end the seat with done.txt as its last action, after READY or a park"
    )
    ready = next(i for i, line in enumerate(lines) if line.startswith("4. Write `<design-root>/<ROW>/READY.md`"))
    assert lines[ready + 1] == DESIGN_SEAT_DONE_STEP, "the done.txt step must follow the READY.md step"
    assert DESIGN_SEAT_NEVER_HANDS_OFF in lines, "the never-hand-off paragraph must stay byte-identical"

    assert DESIGN_SEAT_HARDENING_LINE in lines, "the Design hardening grammar line must stay byte-identical"


def test_design_seat_brief_tells_the_seat_to_write_done_txt_in_the_printed_watcher_scratch():
    # DESIGN-SEAT-RETIRE1 (a): retire reads done.txt in the nested watcher
    # scratch the launcher prints as watcher_scratch=. A supervisor-filled
    # <watch-scratch> is the launch --scratch, one level up.
    lines = DESIGN_SEAT_BRIEF.read_text(encoding="utf-8").splitlines()
    done = next(line for line in lines if line.startswith("5. `done.txt`"))
    assert "watcher_scratch=" in done, done
    assert "<watch-scratch>" not in done, done


# This instruction corpus has no historical merge-command examples. Keep
# implementation calls and historical fixtures outside this documentation check.
MERGE_INSTRUCTION_PATHS = (
    "skills/orchestrate/SKILL.md",
    "skills/orchestrate/references/second-harness-builder-form.md",
    "skills/orchestrate/references/second-harness-seat-form.md",
    "skills/orchestrate/references/seat-cards/roll.md",
    "skills/orchestrate/references/seat-cards/chart.md",
    "skills/orchestrate/references/seat-cards/bounded-experiment.md",
    "skills/orchestrate/references/seat-cards/director.md",
    "scripts/roll-land.sh",
    "scripts/ci/main_tree_proof.py",
)


@pytest.mark.parametrize("path", MERGE_INSTRUCTION_PATHS)
def test_merge_instruction_does_not_name_retired_entry(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    assert "gated-merge.sh" not in text, f"{path} names a retired merge entry"


RETIRED_ENTRY_NAMES = ("gated-merge", "gated_merge", "test-gated-merge")
# Counts are matching lines per name, in the order above (including overlaps).
# No deleted execution is allowed. The self-entry classifies the assertion,
# search vocabulary and negative seed below; no source lines are excluded.
RETIRED_ENTRY_INVENTORY = {
    ("scripts/tests/test_reviewed_head.py", "retained historical data"): (1, 0, 0),
    ("scripts/tests/test_row_item.py", "retained historical data"): (1, 0, 0),
    ("skills/session-handoff/tests/test_merge_decision_paths.py", "retained historical data"): (1, 0, 0),
    ("skills/session-handoff/tests/test_row_state.py", "retained historical data"): (1, 0, 0),
    ("skills/orchestrate/tests/test_seat_cards_records.py", "explicit retirement history"): (3, 1, 1),
    ("docs/test-coverage-audit.md", "explicit retirement history"): (1, 0, 1),
}


# The one row whose file an export does not carry.
TOOLKIT_ONLY_INVENTORY = ("docs/test-coverage-audit.md", "explicit retirement history")


def _expected_retired_inventory(root: Path) -> dict:
    """Every row, less the toolkit-only one in an export that does not list its file.

    Only an export has a package manifest at its root: ``sha <commit>``, then one
    ``<blob> <path>`` line per file. Without one the row is always expected, so
    deleting the document is caught. In an export the file is still caught if it
    is there, as a hit no row explains.
    """
    manifest = root / "lanes.manifest"
    if not manifest.exists():
        return RETIRED_ENTRY_INVENTORY
    head, *rows = manifest.read_text(encoding="utf-8").splitlines()
    assert head.startswith("sha ") and rows, "lanes.manifest is not a package manifest"
    if TOOLKIT_ONLY_INVENTORY[0] in {row.partition(" ")[2] for row in rows}:
        return RETIRED_ENTRY_INVENTORY
    return {key: counts for key, counts in RETIRED_ENTRY_INVENTORY.items()
            if key != TOOLKIT_ONLY_INVENTORY}


def _assert_retired_entry_inventory(root: Path, inventory: dict) -> None:
    classes = {
        "deleted execution", "retained historical data", "explicit retirement history",
    }
    expected = {}
    for (path, classification), counts in inventory.items():
        assert classification in classes, f"unknown inventory classification: {classification}"
        assert classification != "deleted execution", f"retired execution remains: {path}"
        assert path not in expected, f"duplicate inventory path: {path}"
        expected[path] = counts
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True,
    ).stdout.decode("utf-8").split("\0")
    observed = {}
    for path in filter(None, tracked):
        content = (root / path).read_bytes()
        if b"\0" in content:
            continue
        try:
            lines = content.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        counts = tuple(sum(name in line for line in lines) for name in RETIRED_ENTRY_NAMES)
        if any(counts):
            assert path in expected, f"unclassified retired-entry hit: {path}: {counts}"
            observed[path] = counts
    assert observed == expected, (
        f"retired-entry inventory count mismatch: observed={observed}, expected={expected}"
    )


def test_retired_entry_repository_importer_inventory():
    _assert_retired_entry_inventory(ROOT, _expected_retired_inventory(ROOT))


def _inventory_tree(root: Path, manifest: str | None, *left_out: str) -> Path:
    """A tracked tree holding each inventory row's hits, less the files named."""
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    dashed, underscored, prefixed = RETIRED_ENTRY_NAMES
    for (path, _), (total, other, long) in RETIRED_ENTRY_INVENTORY.items():
        if path in left_out:
            continue
        lines = [prefixed] * long + [dashed] * (total - long) + [underscored] * other
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    if manifest is not None:
        (root / "lanes.manifest").write_text(manifest, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    return root


def test_retired_entry_inventory_wants_the_audit_document_in_the_toolkit(tmp_path: Path):
    whole = _inventory_tree(tmp_path / "whole", None)
    _assert_retired_entry_inventory(whole, _expected_retired_inventory(whole))
    short = _inventory_tree(tmp_path / "short", None, TOOLKIT_ONLY_INVENTORY[0])
    with pytest.raises(AssertionError, match="retired-entry inventory count mismatch"):
        _assert_retired_entry_inventory(short, _expected_retired_inventory(short))


def test_retired_entry_inventory_in_an_export_leaves_the_audit_document_out(tmp_path: Path):
    listing = "sha " + "a" * 40 + "\n" + "b" * 40 + " scripts/tests/test_row_item.py\n"
    export = _inventory_tree(tmp_path / "export", listing, TOOLKIT_ONLY_INVENTORY[0])
    _assert_retired_entry_inventory(export, _expected_retired_inventory(export))
    # Present although unlisted: no row explains it.
    extra = _inventory_tree(tmp_path / "extra", listing)
    with pytest.raises(AssertionError, match="unclassified retired-entry hit: docs/"):
        _assert_retired_entry_inventory(extra, _expected_retired_inventory(extra))
    # Listed but absent: the row is expected again.
    listed = _inventory_tree(
        tmp_path / "listed", listing + "c" * 40 + f" {TOOLKIT_ONLY_INVENTORY[0]}\n",
        TOOLKIT_ONLY_INVENTORY[0],
    )
    with pytest.raises(AssertionError, match="retired-entry inventory count mismatch"):
        _assert_retired_entry_inventory(listed, _expected_retired_inventory(listed))
    # Any other missing file is caught in an export too.
    other = _inventory_tree(
        tmp_path / "other", listing, TOOLKIT_ONLY_INVENTORY[0], "scripts/tests/test_row_item.py")
    with pytest.raises(AssertionError, match="retired-entry inventory count mismatch"):
        _assert_retired_entry_inventory(other, _expected_retired_inventory(other))


def test_retired_entry_importer_inventory_rejects_legacy_invocation(tmp_path: Path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    seed = tmp_path / "legacy.sh"
    seed.write_text("bash scripts/gated-merge.sh o/r 7\n", encoding="utf-8")
    subprocess.run(["git", "add", "legacy.sh"], cwd=tmp_path, check=True)
    with pytest.raises(AssertionError, match="unclassified retired-entry hit: legacy.sh"):
        _assert_retired_entry_inventory(tmp_path, {})


@pytest.mark.parametrize("path", MERGE_INSTRUCTION_PATHS)
def test_merge_instruction_does_not_teach_raw_merge(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    assert re.search(r"gh\s+pr\s+merge\b", text) is None, (
        f"{path} teaches a raw merge instead of scripts/merge-pr.sh"
    )


# Each count is the number of places the document names the checkout command.
HOME_FORM_COUNTS = {
    "skills/orchestrate/references/seat-cards/roll.md": {
        "~/claude-toolkit/scripts/checkin.sh": 1,
        "~/claude-toolkit/skills/_lib/sot_rows.py": 1,
        "~/claude-toolkit/launchd-kit/notify-owner.sh": 1,
        "~/claude-toolkit/scripts/merge-pr.sh": 1,
        "~/claude-toolkit/scripts/lanes/spawn_ledger.py": 2,
    },
    "skills/orchestrate/references/seat-cards/director.md": {
        "~/claude-toolkit/scripts/checkin.sh": 4,
        "~/claude-toolkit/scripts/ledger-drift.py": 1,
        "~/claude-toolkit/scripts/launch-seat.sh": 1,
        "~/claude-toolkit/scripts/row-item.sh": 1,
    },
    "skills/orchestrate/references/seat-cards/roll-wrap.md": {
        "~/claude-toolkit/scripts/launch-seat.sh": 1,
        "~/claude-toolkit/skills/orchestrate/packet_writer.py": 1,
        "~/claude-toolkit/skills/orchestrate/packet_final_target.py": 1,
    },
    "skills/orchestrate/references/seat-cards/roll-close.md": {
        "~/claude-toolkit/scripts/launch-seat.sh": 1,
    },
    "skills/orchestrate/references/seat-cards/roll-retire.md": {
        "~/claude-toolkit/scripts/launch-seat.sh": 1,
    },
    "skills/launch-seat/references/07-rails.md": {
        "`Bash(~/claude-toolkit/scripts/launch-seat.sh:*)`": 1,
    },
}


@pytest.mark.parametrize("rel", sorted(HOME_FORM_COUNTS))
def test_walk_seat_documents_name_the_checkout_home_relative(rel: str):
    text = (ROOT / rel).read_text(encoding="utf-8")
    assert f"{TOOLKIT_ABS}/" not in text, f"{rel} still names the checkout by a full home path"
    expected = HOME_FORM_COUNTS[rel]
    found = {fragment: text.count(fragment) for fragment in expected}
    assert found == expected, f"{rel} home-relative command counts differ"


# No record-only exception, so neither card may allow one.
RECORD_ONLY_DOCS_LAST_SENTENCE = (
    "Record-only docs need both families too: no record-only exception, "
    "whatever the cited section says."
)
TRUST_LADDER_CITE = (
    "`skills/_lib/standards/trust-ladder.md` § 4. Instantiation III — /orchestrate merge classes"
)


def test_roll_card_record_only_docs_need_both_families():
    line = (
        f"Ceremony cuts: {TRUST_LADDER_CITE}. Pinned merges replace receipt-only update rounds. "
        f"{RECORD_ONLY_DOCS_LAST_SENTENCE}"
    )
    assert line in ROLL_CARD.read_text(encoding="utf-8").splitlines(), (
        "the ROLL card must say record-only docs need both families"
    )


def test_director_card_record_only_docs_need_both_families():
    line = (
        f"{TRUST_LADDER_CITE}; pinned merges replace receipt-only update rounds. "
        f"{RECORD_ONLY_DOCS_LAST_SENTENCE}"
    )
    assert line in DIRECTOR_CARD.read_text(encoding="utf-8").splitlines(), (
        "the director card must say record-only docs need both families"
    )
