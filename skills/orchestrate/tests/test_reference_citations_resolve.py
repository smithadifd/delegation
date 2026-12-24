"""Every `<file>.md § <Heading>` citation in the orchestrate references resolves.

A card or reference that points at another file's section by heading goes
stale silently when that section moves or is renamed. This test reads every
such citation and requires the cited file to exist with a `## <Heading>` line.

DESIGN (the accepted citation grammar):
  (1) a Markdown link to a `.md` target followed by `§ <Heading>`:
      `[<text>](<rel>.md) § <Heading>`, the target relative to the citing file;
  (2) a backticked repository path rooted at `skills/` followed by
      `§ <Heading>`: `` `skills/<...>.md` § <Heading> ``.
Out of scope: backticked paths outside this repository (`~/...`, foundry
`standards/...`, bare basenames), a numbered section (`§ 5`), an italic
sub-heading name (`§ *Second review*`), and a citation pinned to a past
revision (`§ <Heading> at commit <sha>`). A citation resolves when the cited
text after `§ ` starts with some `## <Heading>` line of the target, ending at
a word boundary: `§ Close receipt.` resolves to `## Close receipt`. A line
may hold several citations: each cited text ends where the next citation on
the line begins, in either grammar form, so every one of them is resolved.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
REFERENCES = ROOT / "skills" / "orchestrate" / "references"
EXTRA_FILES = (ROOT / "skills" / "chart-wave" / "references" / "16-step-6-kickoff.md",)

# The start of a citation in either grammar form; a cited text stops there.
NEXT_CITE = r"\[[^\]]*\]\([^)\s#]+\.md\)\s*§|`skills/[^`\s]+\.md`\s*§"
CITED = rf"((?:(?!{NEXT_CITE})[^\n])*)"
LINK_CITE = re.compile(r"\[[^\]]*\]\(([^)\s#]+\.md)\)\s*§ *" + CITED)
PATH_CITE = re.compile(r"`(skills/[^`\s]+\.md)`\s*§ *" + CITED)
PINNED = re.compile(r"[^`\n]*? at commit `[0-9a-f]{7,40}`")
ROLL_LINE_CITE = re.compile(r"(?<![\w.-])roll\.md:\d+")


def scope_files() -> list[Path]:
    return sorted(REFERENCES.rglob("*.md")) + list(EXTRA_FILES)


def citations(path: Path, root: Path = ROOT) -> list[tuple[str, Path, str]]:
    """(location, target, cited text) for every in-grammar citation in `path`."""
    found: list[tuple[str, Path, str]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        where = f"{path.relative_to(root)}:{number}"
        for regex, base in ((LINK_CITE, path.parent), (PATH_CITE, root)):
            for match in regex.finditer(line):
                cited = match.group(2)
                if not cited or cited[0].isdigit() or cited[0] in "*`":
                    continue
                if PINNED.match(cited):
                    continue
                found.append((where, (base / match.group(1)).resolve(), cited))
    return found


def _heading(target: Path, cited: str) -> str | None:
    """The `## <Heading>` of `target` that `cited` resolves to, if any."""
    if not target.is_file():
        return None
    for line in target.read_text(encoding="utf-8").splitlines():
        if not line.startswith("## "):
            continue
        heading = line[3:].rstrip()
        if heading and cited.startswith(heading):
            rest = cited[len(heading):]
            if not rest or not (rest[0].isalnum() or rest[0] in "_-"):
                return heading
    return None


def _resolves(target: Path, cited: str) -> bool:
    return _heading(target, cited) is not None


def unresolved(files: list[Path], root: Path = ROOT) -> list[str]:
    bad: list[str] = []
    for path in files:
        for where, target, cited in citations(path, root):
            if not _resolves(target, cited):
                bad.append(f"{where}: § {cited[:60]!r} -> {target}")
    return bad


def test_every_reference_citation_resolves_to_a_heading():
    assert unresolved(scope_files()) == []


def test_resolver_sees_the_cross_card_citations():
    # The grammar must keep matching the citations other files make into the
    # ROLL card and its packet template, or the test above would pass on
    # nothing. The seat cards' own citations are pinned in the seats part's
    # test_seat_card_loop_pins.py.
    seen = {
        (where.split(":", 1)[0], target.name, cited.split(";")[0].split(".")[0])
        for path in scope_files()
        for where, target, cited in citations(path)
    }
    assert (
        "skills/chart-wave/references/16-step-6-kickoff.md",
        "roll.md",
        "Throughput",
    ) in seen
    resolved = {
        (where.split(":", 1)[0], target.name, _heading(target, cited))
        for path in scope_files()
        for where, target, cited in citations(path)
    }
    convention = "skills/orchestrate/references/brief-convention.md"
    for name, heading in (
        ("roll.md", "Channel"),
        ("roll.md", "Rung"),
        ("roll.md", "Stop rules"),
        ("handoff-packet-template.md", "Packet shape (20 KB cap)"),
    ):
        assert (convention, name, heading) in resolved, (name, heading)


def test_no_reference_cites_the_roll_card_by_line_number():
    # The ROLL card's text moves whenever the card is recut, and a line-number
    # cite into it then points at unrelated text with no error. Cite it by
    # heading instead, so the resolver above checks it.
    hits = [
        f"{path.relative_to(ROOT)}:{number}"
        for path in scope_files()
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), 1
        )
        if ROLL_LINE_CITE.search(line)
    ]
    assert hits == [], hits


def test_unresolved_names_a_missing_heading_and_a_missing_file(tmp_path: Path):
    refs = tmp_path / "skills" / "refs"
    refs.mkdir(parents=True)
    (refs / "target.md").write_text("# T\n\n## Here now\nbody\n", encoding="utf-8")
    citing = refs / "citing.md"
    citing.write_text(
        "Good: [target.md](target.md) § Here now.\n"
        "Good: `skills/refs/target.md` § Here now; more.\n"
        "Gone: [target.md](target.md) § Gone heading.\n"
        "Prefix only: [target.md](target.md) § Here nowhere\n"
        "Missing file: `skills/refs/absent.md` § Here now\n"
        "Numbered: [target.md](target.md) § 5\n"
        "Pinned: `skills/refs/target.md` § Old at commit `f1e37e03a94a6ca7`.\n"
        "Foreign: `~/elsewhere/target.md` § Gone heading\n",
        encoding="utf-8",
    )
    bad = unresolved([citing], tmp_path)
    assert [entry.split(":", 2)[1] for entry in bad] == ["3", "4", "5"], bad


def test_unresolved_reports_a_second_citation_on_one_line(tmp_path: Path):
    refs = tmp_path / "skills" / "refs"
    refs.mkdir(parents=True)
    (refs / "target.md").write_text("# T\n\n## Here now\nbody\n", encoding="utf-8")
    citing = refs / "citing.md"
    citing.write_text(
        "Links: [target.md](target.md) § Here now, [target.md](target.md) § Gone heading.\n"
        "Paths: `skills/refs/target.md` § Here now, `skills/refs/target.md` § Gone heading.\n"
        "Mixed: [target.md](target.md) § Here now, `skills/refs/target.md` § Gone heading.\n"
        "Mixed: `skills/refs/target.md` § Here now, [target.md](target.md) § Gone heading.\n"
        "Both good: [target.md](target.md) § Here now, `skills/refs/target.md` § Here now.\n",
        encoding="utf-8",
    )
    bad = unresolved([citing], tmp_path)
    assert [entry.split(":", 2)[1] for entry in bad] == ["1", "2", "3", "4"], bad
    assert all("§ 'Gone heading.'" in entry for entry in bad), bad
