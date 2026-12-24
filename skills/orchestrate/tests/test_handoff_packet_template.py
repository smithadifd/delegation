"""The handoff packet template is the oracle for the headings the tools parse.

`packet_writer.py` reads and writes a packet's § 3, and `scripts/launch-seat.sh`
carries a packet's § 0 and Open elections inline into a continuation kickoff.
Seats lay packets out per references/handoff-packet-template.md, so these
tests feed that layout to the tools themselves: a heading renamed in the
template, or a parse changed in a tool, turns them red.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from skills.orchestrate import packet_writer

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "skills" / "orchestrate" / "references" / "handoff-packet-template.md"
LAUNCH_SEAT = ROOT / "scripts" / "launch-seat.sh"
OPEN_PR = {
    "number": 901,
    "title": "fix: template oracle",
    "headRefName": "roll-zz/zz1",
    "url": "https://github.com/example/repo/pull/901",
    "repo": "example/repo",
}


def _layout() -> str:
    text = TEMPLATE.read_text(encoding="utf-8")
    # The layout's own `## ` lines sit inside the fence, so the section is not
    # cut at the next `## ` line here.
    heading = "\n## Packet shape (20 KB cap)\n"
    assert text.count(heading) == 1, (
        "handoff-packet-template.md has no `## Packet shape (20 KB cap)` section"
    )
    section = text.split(heading, 1)[1]
    assert "\n### Handoff packet template\n" in section, (
        "the packet layout must sit under `### Handoff packet template`"
    )
    fence = re.search(
        r"```markdown\n(.*?)```", section.split("### Handoff packet template", 1)[1], re.S
    )
    assert fence, "the packet layout must be one ```markdown fence"
    return fence.group(1)


def _heading(layout: str, role: str, wanted) -> str:
    found = [line for line in layout.splitlines() if line.startswith("## ") and wanted(line)]
    assert len(found) == 1, f"template layout must have exactly one {role} heading, found {found}"
    return found[0]


def _section(layout: str, heading: str) -> str:
    """The heading line plus its body, up to the next `## ` line."""
    match = re.search(rf"^{re.escape(heading)}\n(.*?)(?=^## |\Z)", layout, re.S | re.M)
    assert match, heading
    return heading + "\n" + match.group(1)


def test_packet_writer_reads_and_writes_the_template_section_3():
    layout = _layout()
    body = packet_writer.extract_section_3(layout)
    assert body.strip(), "packet_writer.py finds no § 3 in the template layout"
    heading = _heading(layout, "§ 3", lambda line: line.startswith("## § 3"))
    without = layout.replace(heading + "\n" + body, "")
    assert packet_writer.extract_section_3(without) == ""
    updated, missing = packet_writer.reconcile_packet_section_3(without, [OPEN_PR])
    assert len(missing) == 1
    assert heading in updated.splitlines(), (
        f"packet_writer.py writes a § 3 heading other than the template's `{heading}`"
    )


def _flat_like_the_launcher(section: str) -> str:
    # launch-seat.sh joins the section's lines with spaces and squeezes runs.
    return re.sub(r" +", " ", section.replace("\n", " ").replace("\t", " "))


def test_launcher_carries_the_template_section_0_and_open_elections(tmp_path: Path):
    layout = _layout()
    rules = _heading(layout, "§ 0", lambda line: re.match(r"## § 0(\D|$)", line))
    elections = _heading(layout, "Open elections", lambda line: "Open elections" in line)
    lanes = _heading(layout, "§ 3", lambda line: line.startswith("## § 3"))

    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (home / ".claude.json").write_text(
        '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' % cwd.resolve(),
        encoding="utf-8",
    )
    fake = tmp_path / "fake-tool"
    fake.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    fake.chmod(0o755)
    # A continuation is told the card of the seat its packet names, so the
    # ROLL seat `template` is recorded in the scratch as its launch wrote it,
    # and its packet is that seat's own, in the launch scratch.
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    brief = scratch / "handoff-template.txt"
    brief.write_text(layout, encoding="utf-8")
    (scratch / "seat-lifecycle.tsv").write_text(
        "\t".join(["2026-11-02T00:00:00Z", "launch", "template", "claude", str(cwd),
                   "workspace:7001", "-", "7001", "workspace", "-", "-", "-", "-"]) + "\n",
        encoding="utf-8",
    )
    (scratch / "launch-ledger.tsv").write_text(
        "\t".join(["2026-11-02T00:00:00Z", "ROLL", "claude", "claude-fable-5-1", "high",
                   str(cwd), str(tmp_path / "roll-brief.md"), "workspace:7001", "7001",
                   "launched", "-", "-"]) + "\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        [
            str(LAUNCH_SEAT), "launch", "--kind", "continuation", "--harness", "claude",
            "--model", "claude-fable-5-1", "--cwd", str(cwd), "--brief", str(brief),
            "--scratch", str(tmp_path / "scratch"), "--name", "pkt",
            "--cmux", str(fake), "--pgrep", str(fake),
            "--dry-run", "--no-census", "--no-watch",
        ],
        env=os.environ | {"HOME": str(home), "HARNESS_ROOT": "/nonexistent/foundry"},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    out = (done.stdout + done.stderr).replace("\\", "")
    inline = (
        "Its § 0 and Open elections follow inline: "
        f"[{_flat_like_the_launcher(_section(layout, rules))}] "
        f"[{_flat_like_the_launcher(_section(layout, elections))}]"
    )
    assert inline in out, (
        "launch-seat.sh does not carry the template's § 0 and Open elections inline"
    )
    lane_line = _section(layout, lanes).splitlines()[1]
    assert lane_line not in out, "launch-seat.sh inlines the template's § 3"
