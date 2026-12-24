"""The envelope a Claude builder's brief renders carries the binding file-edit rule.

The template fills the rule per harness (scripts/mk-builder-brief.py
--harness), so the file-edit points are read from a claude render;
scripts/tests/test_mk_builder_brief.py covers the omp render.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "builder-brief-template.md"
SCRIPT = ROOT / "scripts" / "mk-builder-brief.py"

# The first paragraph after the envelope that is not part of it.
ENVELOPE_END = "DESTRUCTIVE-COMMANDS:"

POINTS = {
    "no Edit/Write inside the worktree": "never call the Edit or Write tools on any file inside `<WT>`",
    "Write only inside the hand-back dir": "Use the Write tool only for files inside `<HANDBACK-DIR>`",
    "edit script needs exactly one old string": "unless it occurs exactly once",
    "new-file script refuses an existing path": "refuses if the path already exists",
    "no heredocs, pipes or chaining": "Never use heredocs, pipes, `$( )` or chained commands",
    "logic goes in a script run with redirected output": "`bash /abs/x.sh > /abs/x.out 2>&1`",
    "hand-back dir is defined once": "`<HANDBACK-DIR>` = the directory that holds the `HANDBACK:` file the brief names",
    "direct hand-back report": "use Write directly on the exact file named by `HANDBACK:` to report the refused call and its refusal reason",
    "refusal makes no commit": "STOP and make no commit",
    "no fallback diagnostic": "Never switch destinations or retry through another tool",
    "no workaround after a refusal": "Never work around the refused work itself",
    "impossible brief uses the same file": "report the impossible requirement in the exact file named by `HANDBACK:`",
}


def _claude_render(tmp_path: Path) -> str:
    """The brief the renderer writes for a Claude builder."""
    row_lines = tmp_path / "row_lines.txt"
    row_lines.write_text("Row lines.\n", encoding="utf-8")
    out = tmp_path / "brief.md"
    proc = subprocess.run(
        [
            sys.executable, str(SCRIPT), "--row", "L8", "--round", "1", "--repo", "owner/repo",
            "--wt", "/path/to/wt", "--branch", "feature-branch",
            "--handback", str(tmp_path / "handback" / "L8-r1" / "handback-L8.md"),
            "--scratch", str(tmp_path), "--row-lines", str(row_lines), "--harness", "claude",
            "--out", str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8")


def _envelope(text: str) -> str:
    lines = text.splitlines()
    heads = [i for i, line in enumerate(lines) if line == "## Builder envelope"]
    assert len(heads) == 1, "expected exactly one '## Builder envelope' heading"
    paragraphs: list[str] = []
    for line in lines[heads[0] + 1 :]:
        if not line.strip():
            continue
        if line.startswith(ENVELOPE_END) or line.startswith("#"):
            break
        paragraphs.append(line)
    assert paragraphs, "no envelope paragraph after the '## Builder envelope' heading"
    assert paragraphs[0].startswith("You are a builder working ONLY"), paragraphs[0][:60]
    return "\n".join(paragraphs)


def test_envelope_carries_every_file_edit_point(tmp_path: Path) -> None:
    envelope = _envelope(_claude_render(tmp_path))
    assert "FILE-EDIT RULE (BINDING)" in envelope
    for name, text in POINTS.items():
        assert text in envelope, f"envelope is missing the file-edit point: {name}"


def test_envelope_has_no_bare_handback_placeholder() -> None:
    envelope = _envelope(TEMPLATE.read_text(encoding="utf-8"))
    assert not re.search(r"<HANDBACK>", envelope), "envelope still uses the bare <HANDBACK> placeholder"
