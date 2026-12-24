"""Check the rendered history instruction in fix briefs."""

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
GENERATOR = ROOT / "scripts" / "mk-fix-brief.py"
DISPATCHER = Path(os.environ.get("ROLL_QUEUE_SCRIPT", ROOT / "scripts" / "roll-queue.sh"))


def make_brief(tmp_path: Path, *options: str) -> str:
    draft = tmp_path / "draft.md"
    output = tmp_path / "brief.md"
    draft.write_text("# Fix\n\nApply the named change.\n", encoding="utf-8")
    subprocess.run(
        [sys.executable, str(GENERATOR), str(draft), str(output), *options],
        check=True,
    )
    return output.read_text(encoding="utf-8")


def test_generated_unattended_fix_brief_requires_new_commit_and_plain_push(tmp_path):
    brief = make_brief(tmp_path, "--unattended")
    assert brief.splitlines()[0] == "History: make a new commit; never amend and never force-push. The orchestrator lands it with a plain push."
    assert brief.endswith("# Fix\n\nApply the named change.\n")


def test_dispatch_without_mode_refuses_fix_brief_missing_history(tmp_path):
    scratch = tmp_path / "scratch"
    job = scratch / "FIX"
    job.mkdir(parents=True)
    (job / "brief-2.md").write_text("# Fix\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", str(DISPATCHER), "--dry-run", "--scratch", str(scratch), "FIX", "2"],
        capture_output=True, text=True,
    )
    assert result.returncode == 2, result.stderr
    assert "unattended fix brief missing history instruction" in result.stderr
    assert result.stdout == ""


def test_explicit_row_history_overrides_default(tmp_path):
    brief = make_brief(tmp_path, "--unattended", "--row-history", "Follow the row's approved history rule")
    assert brief.splitlines()[0] == "Follow the row's approved history rule"
    assert "History: make a new commit; never amend and never force-push. The orchestrator lands it with a plain push." not in brief


def test_attended_fix_brief_has_no_inserted_history_instruction(tmp_path):
    brief = make_brief(tmp_path)
    assert not brief.startswith("History:")
    assert "For a tests-only task" in brief
    assert brief.endswith("# Fix\n\nApply the named change.\n")


def test_rendered_fix_brief_contains_handback_shape_example(tmp_path):
    brief = make_brief(tmp_path, "--unattended")
    assert "The return check wants this exact hand-back shape" in brief
    assert "never inside a fence" in brief
    assert "`1 failed in 0.03s` — AssertionError: expected observed RED" in brief
    assert brief.endswith("# Fix\n\nApply the named change.\n")


def test_override_requires_unattended_and_cannot_be_empty(tmp_path):
    draft = tmp_path / "draft.md"
    output = tmp_path / "brief.md"
    draft.write_text("# Fix\n", encoding="utf-8")
    for options, message in (
        (["--row-history", "custom"], "a row history override requires --unattended"),
        (["--unattended", "--row-history", ""], "row history override must not be empty"),
    ):
        result = subprocess.run(
            [sys.executable, str(GENERATOR), str(draft), str(output), *options],
            capture_output=True, text=True,
        )
        assert result.returncode == 2
        assert message in result.stderr
        assert not output.exists()


SCOPE_FIRST_DRAFT = (
    "FIX-ROUND SCOPE: Change nothing beyond what this brief names. "
    "If you conclude a further change is required, STOP and make no commit: "
    "report the change and why in the exact file named by `HANDBACK:` instead of making it.\n"
    "\n"
    "Named finding: restore the hand-back shape on standalone drafts.\n"
)
HANDBACK_SHAPE_PROSE = (
    "The return check wants this exact hand-back shape: an unfenced mutation table"
)


def test_standalone_scope_first_fix_brief_contains_handback_shape_once(tmp_path):
    draft = tmp_path / "draft.md"
    output = tmp_path / "brief.md"
    draft.write_text(SCOPE_FIRST_DRAFT, encoding="utf-8")
    subprocess.run(
        [sys.executable, str(GENERATOR), str(draft), str(output), "--unattended"],
        check=True,
    )
    brief = output.read_text(encoding="utf-8")
    assert HANDBACK_SHAPE_PROSE in brief
    assert brief.count(HANDBACK_SHAPE_PROSE) == 1
    assert brief.endswith(SCOPE_FIRST_DRAFT)
