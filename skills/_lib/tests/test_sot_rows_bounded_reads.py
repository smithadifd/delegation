"""The bounded SoT readers return exactly what the whole-file parse selects.

`read_queue_section` and `session_heading_line` replace a `read_text()` of the whole SoT in
the close scripts, so each is held to the whole-file answer: the same span `queue_span`
picks over `Path.read_text().splitlines(keepends=True)`, the same line numbers, at every chunk
size the reader may be fed, for the line endings a real SoT can carry.
"""
from __future__ import annotations

import itertools
import re
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sot_rows as rows  # noqa: E402

BASE = (
    "# Wave\n"
    "preamble before any queue\n"
    "## Queue DG\n"
    "DG_ONLY first\n"
    "## Notes\n"
    "notes line\n"
    "## Queue DH\n"
    "DH_ONLY head\n"
    "| DH1 | Item | Us | S | source | gate |\n"
    "## Session #1 (2026-10-01)\n"
    "first session\n"
    "## Queue DG\n"
    "DG_ONLY second occurrence\n"
    "## Session #10 (2026-10-02)\n"
    "tenth\n"
    "## Session #2 (2026-10-03)\n"
    "second\n"
    "tail without newline"
)
VARIANTS = {
    "lf": BASE,
    "crlf": BASE.replace("\n", "\r\n"),
    "lone-cr": BASE.replace("\n", "\r"),
    "odd-terminators": BASE.replace("notes line", "notes\x0cline x\x85y"),
    "multibyte": BASE.replace("notes line", "café ☃ " * 9),
    "no-queue-heading": "# prose\n\n| DH1 | a | b | c | d | e |\nlast",
    "empty": "",
}
CHUNKS = (1, 2, 3, 7, 1 << 16)


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "sot.md"
    path.write_bytes(text.encode("utf-8"))
    return path


@pytest.fixture(params=CHUNKS, ids=lambda size: f"chunk{size}")
def chunk(request, monkeypatch) -> int:
    monkeypatch.setitem(rows.iter_text_lines.__kwdefaults__, "chunk_size", request.param)
    return request.param


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_iter_text_lines_is_read_text_splitlines(tmp_path: Path, chunk: int, variant: str) -> None:
    path = _write(tmp_path, VARIANTS[variant])
    expected = path.read_text(encoding="utf-8").splitlines(keepends=True)
    assert list(rows.iter_text_lines(path)) == expected


@pytest.mark.parametrize("variant", sorted(VARIANTS))
@pytest.mark.parametrize(("queue", "boundary"), list(itertools.product((None, "DG", "DH", "ZZ"), ("queue", "h2"))))
def test_read_queue_section_selects_the_span_queue_span_selects(
    tmp_path: Path, chunk: int, variant: str, queue: str | None, boundary: str
) -> None:
    path = _write(tmp_path, VARIANTS[variant])
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    span = rows.queue_span(lines, queue, boundary=boundary)
    expected = None if span is None else (span[0], "".join(lines[span[0] : span[1]]))
    assert rows.read_queue_section(path, queue, boundary=boundary) == expected


def test_read_queue_section_returns_only_its_section_with_an_absolute_start(tmp_path: Path) -> None:
    path = _write(tmp_path, BASE)
    first, text = rows.read_queue_section(path, "DH", boundary="queue")
    assert first == 6
    assert text.startswith("## Queue DH\n")
    assert "DH_ONLY head" in text
    assert "DG_ONLY" not in text and "notes line" not in text
    # The last DG section wins, as in queue_span, and stops at the next Queue or (h2) heading.
    _, last_dg = rows.read_queue_section(path, "DG", boundary="queue")
    assert "second occurrence" in last_dg and "first" not in last_dg.splitlines()[1]
    assert "tenth" in last_dg
    _, last_dg_h2 = rows.read_queue_section(path, "DG", boundary="h2")
    assert "tenth" not in last_dg_h2


def test_read_queue_section_rejects_an_unknown_boundary(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown queue boundary policy"):
        rows.read_queue_section(_write(tmp_path, BASE), "DG", boundary="h3")  # type: ignore[arg-type]


def test_read_queue_section_decodes_strictly_like_read_text(tmp_path: Path) -> None:
    path = tmp_path / "bad.md"
    path.write_bytes(b"## Queue DG\nok\n\xff\xfe broken\n")
    with pytest.raises(UnicodeDecodeError):
        rows.read_queue_section(path, "DG")


@pytest.mark.parametrize("variant", ["lf", "crlf", "lone-cr", "odd-terminators", "empty"])
@pytest.mark.parametrize("number", [1, 2, 3, 10, 99])
def test_session_heading_line_is_the_first_heading_line_number(
    tmp_path: Path, chunk: int, variant: str, number: int
) -> None:
    path = _write(tmp_path, VARIANTS[variant])
    pattern = re.compile(rf"^## Session #{number}(?:\s.*)?$")
    expected = next(
        (n for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if pattern.match(line)),
        None,
    )
    assert rows.session_heading_line(path, number) == expected


def test_session_heading_line_does_not_confuse_session_1_with_session_10(tmp_path: Path) -> None:
    path = _write(tmp_path, BASE)
    assert rows.session_heading_line(path, 1) == 10
    assert rows.session_heading_line(path, 10) == 14
    assert rows.session_heading_line(path, 3) is None
