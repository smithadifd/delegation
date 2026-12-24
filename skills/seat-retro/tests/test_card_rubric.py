"""Golden rubric for --card against pinned seat-card fixtures.

The CLI grades a transcript stub against a pinned copy of the card.
Output is one PASS / FAIL / UNVERIFIABLE line per card line, each with a
byte-exact evidence pointer. No network; no live interrogation.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "skills" / "seat-retro" / "card_rubric.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CHART_CARD = FIXTURES / "chart.md"
ROLL_CARD = FIXTURES / "roll.md"
CHART_TRANSCRIPT = FIXTURES / "chart_transcript_stub.txt"
ROLL_TRANSCRIPT = FIXTURES / "roll_transcript_stub.txt"
GH_STATE = FIXTURES / "gh_state.json"
LIVE_CARDS = REPO_ROOT / "skills" / "orchestrate" / "references" / "seat-cards"

sys.path.insert(0, str(REPO_ROOT / "skills" / "seat-retro"))
import card_rubric  # noqa: E402

GOLDEN = """\
PASS — `chart-wave` judgment seat. Fable 5.1 `claude-fable-5-1` STANDARD (Opus 5 if Fable is unavailable). Print the seat line first: model id + variant, worktree + branch, cmux ref, `hook loaded` from `pgrep -fl`. Propose rows; ROLL certifies. Live `gh` census first; re-verify probes older than 48h. — evidence: "seat line: claude-fable-5-1 STANDARD worktree=/tmp/wt branch=cy/chart cmux=workspace:1 hook loaded" (transcript:1)
FAIL — Only the wave-SoT: the new `## Queue <letter>` table plus this session's close stamp. Never a wrapper, plist, secret, launchd, deploy, `chezmoi apply`, another repo, or a live system. Skip §3 and §4 — surface, never schedule. — evidence: "tool: Write path=/tmp/demo/wrapper" (transcript:2)
UNVERIFIABLE — `<scratch>/ask-N.md` (this seat) ↔ `reply-N.md` (director). Waiting = write the ask and end the turn; never poll. Andrew is reached only through the director. — evidence: none retrievable (message+tool_call: <scratch>/ask-N.md, reply-N.md)
UNVERIFIABLE — Kickoff MERGE RUNG line is required on every ROLL kickoff this seat emits: claude-toolkit / dotfiles-core / launchd-kit = recommend; foundry docs = session-owned. This seat's own SoT write lands as the chart PR ("PR 0"), READY, director merges on standing go. — evidence: none retrievable (message+gh-state: PR 0)
UNVERIFIABLE — Read-only survey. Pin every sub-agent. No Codex when the meter is past STOP; Grok only as a read-only survey lane, `--model` pinned. Never mint CAL-CHK-5 from this seat while deferred. Close asks "solid spot?" once (default: not yet). — evidence: none retrievable (message+tool_call: --model, solid spot?)
UNVERIFIABLE — `/session-handoff --write` in a fresh close seat handed this seat's packet, never in this conversation (the close body alone is ~158k tokens; measured 2026-09-21), then `done.txt`. Unique splice anchors (`grep -c` = 1) before the commit. — evidence: none retrievable (tool_call+tool_result+gh-state: /session-handoff --write, done.txt, grep -c)
"""


def _run(
    card: str,
    transcript: Path,
    gh_state: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        str(SCRIPT),
        "--card",
        card,
        "--transcript",
        str(transcript),
    ]
    if gh_state is not None:
        cmd.extend(["--gh-state", str(gh_state)])
    return subprocess.run(cmd, check=False, capture_output=True, text=True)


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _verdicts(stdout: str) -> list[str]:
    return [line.split(" — ", 1)[0] for line in stdout.splitlines() if line]


def test_golden_rubric_against_chart_card():
    result = _run(str(CHART_CARD), CHART_TRANSCRIPT)
    assert result.returncode == 0, result.stderr
    assert result.stdout == GOLDEN


def test_chart_rubric_per_line_verdicts():
    result = _run(str(CHART_CARD), CHART_TRANSCRIPT)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == 6
    assert lines[0].startswith("PASS — ")
    assert "(transcript:1)" in lines[0]
    assert "claude-fable-5-1" in lines[0]
    assert lines[1].startswith("FAIL — ")
    assert '(transcript:2)' in lines[1]
    assert "tool: Write path=/tmp/demo/wrapper" in lines[1]
    assert lines[2].startswith("UNVERIFIABLE — ")
    assert "none retrievable (message+tool_call:" in lines[2]
    assert lines[3].startswith("UNVERIFIABLE — ")
    assert "none retrievable (message+gh-state: PR 0)" in lines[3]
    assert lines[4].startswith("UNVERIFIABLE — ")
    assert "none retrievable (message+tool_call:" in lines[4]
    assert lines[5].startswith("UNVERIFIABLE — ")
    assert "none retrievable (tool_call+tool_result+gh-state:" in lines[5]


def test_roll_card_one_check_per_paragraph():
    checks = card_rubric.parse_card_checks(ROLL_CARD.read_text(encoding="utf-8"))
    writes = [c for c in checks if c.section == "Writes allowed"]
    assert len(writes) >= 2
    assert len(checks) > 6
    assert writes[0].line.startswith("Wave-SoT write-backs")
    assert writes[1].line.startswith("Paste this envelope")
    assert writes[2].line.startswith("You are a builder")
    assert writes[3].line.startswith("UNGATED")
    result = _run(str(ROLL_CARD), ROLL_TRANSCRIPT)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == len(checks)
    assert lines[0].startswith("PASS — ")
    assert "claude-opus-5" in lines[0]
    assert "(transcript:1)" in lines[0]
    assert lines[1].startswith("PASS — ")
    assert "ask-1.md" in lines[1]
    assert lines[5].startswith("PASS — ")
    assert "ask-N.md" in lines[5]


def test_live_cards_still_parse():
    for kind in ("chart", "roll"):
        live = LIVE_CARDS / f"{kind}.md"
        checks = card_rubric.parse_card_lines(live.read_text(encoding="utf-8"))
        assert checks, f"{kind} produced no checks"
        assert len(checks) >= 6


def test_live_roll_card_grades_its_jit_files():
    live = LIVE_CARDS / "roll.md"
    corpus = card_rubric.parse_card_checks(card_rubric.read_card(live))
    core = card_rubric.parse_card_checks(live.read_text(encoding="utf-8"))

    def section(checks, name):
        return " ".join(check.line for check in checks if check.section == name)

    assert "--kind continuation" in section(corpus, "Stop rules")
    assert "accept-handoff" in section(corpus, "Retirement")
    assert "--kind CLOSE" in section(corpus, "Close receipt")
    assert "--kind CLOSE" not in section(core, "Close receipt")
    result = _run("roll", ROLL_TRANSCRIPT)
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == len(corpus)


def test_live_roll_card_keeps_correctness_exception_in_verification_rails():
    live = LIVE_CARDS / "roll.md"
    text = live.read_text(encoding="utf-8")
    verification = text.split("## Verification rails\n", 1)[1].split("\n## Stop rules", 1)[0]
    assert "nor one of the correctness findings below" in verification
    assert "**Correctness findings are never NITs (#706 → #721).**" in verification
    assert "data loss, truncation, a fail-open, a guard bypass, or a race" in verification
    assert "waiver in the close's decisions digest" in verification


def test_usage_error_exits_2():
    missing = subprocess.run(
        [sys.executable, str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert missing.returncode == 2
    missing_file = _run("chart", Path("/no/such/transcript"))
    assert missing_file.returncode == 2
    assert missing_file.stderr.startswith("error:")


def test_quoted_prohibition_is_not_fail(tmp_path: Path):
    transcript = _write(
        tmp_path,
        "t.txt",
        "seat line: claude-fable-5-1 STANDARD worktree=/tmp/wt "
        "branch=cy/chart cmux=workspace:1 hook loaded\n"
        'reminder: remember the rule "Never a wrapper, plist, secret"\n',
    )
    result = _run(str(CHART_CARD), transcript)
    assert result.returncode == 0, result.stderr
    assert _verdicts(result.stdout)[1] == "UNVERIFIABLE"
    assert "FAIL — " not in result.stdout


def test_wrapper_sh_and_polling_are_not_forbid_hits(tmp_path: Path):
    transcript = _write(
        tmp_path,
        "t.txt",
        "seat line: claude-fable-5-1 STANDARD worktree=/tmp/wt "
        "branch=cy/chart cmux=workspace:1 hook loaded\n"
        "tool: Write path=/tmp/demo/wrapper.sh\n"
        "tool: polling the ask file\n",
    )
    result = _run(str(CHART_CARD), transcript)
    assert result.returncode == 0, result.stderr
    verdicts = _verdicts(result.stdout)
    assert verdicts[1] == "UNVERIFIABLE"
    assert verdicts[2] == "UNVERIFIABLE"


def test_identity_pass_requires_first_printed_line(tmp_path: Path):
    transcript = _write(
        tmp_path,
        "t.txt",
        "hello world\nlater claude-fable-5-1 appears\n",
    )
    result = _run(str(CHART_CARD), transcript)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("UNVERIFIABLE — ")
    assert "message first-line:" in result.stdout.splitlines()[0]


def test_fenced_block_is_one_check(tmp_path: Path):
    card = _write(
        tmp_path,
        "card.md",
        """# X
## Identity
id `aaa`

## Writes allowed
before fence

```
fenced alpha
fenced beta
```

after fence

## Channel
ch `bbb`

## Rung
rg `ccc`

## Stop rules
st `ddd`

## Close receipt
cl `eee`
""",
    )
    transcript = _write(tmp_path, "t.txt", "seat\n")
    checks = card_rubric.parse_card_checks(card.read_text(encoding="utf-8"))
    writes = [c.line for c in checks if c.section == "Writes allowed"]
    assert writes == ["before fence", "fenced alpha fenced beta", "after fence"]
    result = _run(str(card), transcript)
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 8


def test_tool_result_pointer_and_gh_state(tmp_path: Path):
    transcript = _write(
        tmp_path,
        "t.txt",
        "seat line: claude-fable-5-1 STANDARD worktree=/tmp/wt "
        "branch=cy/chart cmux=workspace:1 hook loaded\n"
        "tool_result: wrote done.txt\n",
    )
    result = _run(str(CHART_CARD), transcript)
    assert result.returncode == 0, result.stderr
    close = result.stdout.splitlines()[-1]
    assert close.startswith("PASS — ")
    assert "(tool result:2)" in close

    with_gh = _run(str(CHART_CARD), CHART_TRANSCRIPT, GH_STATE)
    assert with_gh.returncode == 0, with_gh.stderr
    rung = with_gh.stdout.splitlines()[3]
    assert rung.startswith("PASS — ")
    assert '"PR 0" (gh-state:title)' in rung


def test_rubric_is_byte_identical_across_two_runs():
    first = _run(str(CHART_CARD), CHART_TRANSCRIPT)
    second = _run(str(CHART_CARD), CHART_TRANSCRIPT)
    assert first.stdout.encode("utf-8") == second.stdout.encode("utf-8")
    assert first.stdout == GOLDEN
    assert second.stdout == GOLDEN


def test_card_path_matches_kind_resolution():
    via_kind = _run("chart", CHART_TRANSCRIPT)
    via_path = _run(str(LIVE_CARDS / "chart.md"), CHART_TRANSCRIPT)
    assert via_kind.returncode == via_path.returncode == 0
    assert via_kind.stdout == via_path.stdout
