#!/usr/bin/env python3
"""Derive the PR comment's shared/unique split from two review verdict files.

USAGE:
    python3 review_split.py <verdict-file-a> <verdict-file-b>

Reads FINDINGS bullets under a `FINDINGS` heading in plain-text review
verdict shapes, then prints:

    shared:
    - <bullet verbatim>   (or none)
    unique to <filename_a>:
    - <bullet verbatim>   (or none)
    unique to <filename_b>:
    - <bullet verbatim>   (or none)

Matching is on a normalized form (strip backticks, leading `- `/`* `,
whitespace, lowercase). Bullets that still differ only by punctuation are
the same finding. Shared bullets are printed in file A's verbatim wording.

EXIT:
    0  split printed
    2  usage, empty file, or a file with no FINDINGS section
"""

from __future__ import annotations

import os
import re
import string
import sys

EXIT_OK = 0
EXIT_USAGE = 2

_FINDINGS_HEADING = re.compile(
    r"^(?:#{1,6}\s+)?(?:\*{1,2}|_{1,2})?FINDINGS(?:\*{1,2}|_{1,2})?"
    r"(?:\s*[:\-–—].*)?\s*$"
)
_SECTION_HEADING = re.compile(
    r"^(?:#{1,6}\s+)?(?:\*{1,2}|_{1,2})?[A-Z][A-Z0-9][A-Z0-9 /_-]*"
    r"(?:\*{1,2}|_{1,2})?(?:\s*[:\-–—].*)?\s*$"
)
_BULLET = re.compile(r"^(\s*)([-*])\s+(.*)$")
_PLACEHOLDER = re.compile(r"^<[^>]+>$")
_NONE_SENTINEL = re.compile(r"^`?none`?\.?$", re.IGNORECASE)
_LEADING_MARK = re.compile(r"^[-*]\s+")


def _is_none_sentinel(text: str) -> bool:
    return bool(_NONE_SENTINEL.match(text.strip()))


def _is_findings_heading(line: str) -> bool:
    return bool(_FINDINGS_HEADING.match(line.strip()))


def _is_section_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if _BULLET.match(stripped):
        return False
    return bool(_SECTION_HEADING.match(stripped))


def _is_placeholder(text: str) -> bool:
    return bool(_PLACEHOLDER.match(text.strip()))


def extract_findings(text: str) -> list[str] | None:
    """Bullets under the last real FINDINGS heading, or None if none exists.

    Captured review logs repeat the output schema in the prompt (`FINDINGS:` then
    `- <finding or "none">`). Placeholder-only sections are skipped so the
    real trailing verdict is what gets compared. A heading with no real
    bullets still counts as a FINDINGS section (empty list).
    """
    lines = text.splitlines()
    last_real: list[str] | None = None
    last_any: list[str] | None = None
    i = 0
    while i < len(lines):
        if not _is_findings_heading(lines[i]):
            i += 1
            continue
        bullets: list[str] = []
        i += 1
        while i < len(lines):
            raw = lines[i]
            if not raw.strip():
                i += 1
                continue
            if _is_section_heading(raw) and not _BULLET.match(raw.strip()):
                break
            matched = _BULLET.match(raw)
            if not matched:
                break
            content = matched.group(3).rstrip()
            i += 1
            while i < len(lines):
                nxt = lines[i]
                if not nxt.strip():
                    break
                if _BULLET.match(nxt) or (
                    _is_section_heading(nxt) and not _BULLET.match(nxt.strip())
                ):
                    break
                if nxt.startswith((" ", "\t")):
                    content = content + " " + nxt.strip()
                    i += 1
                    continue
                break
            bullets.append(content)
        last_any = bullets
        real = [b for b in bullets if not (_is_placeholder(b) or _is_none_sentinel(b))]
        if real:
            last_real = real
        elif bullets and all(_is_none_sentinel(b) or _is_placeholder(b) for b in bullets):
            last_real = []
    if last_real is not None:
        return last_real
    if last_any is not None:
        return []
    return None


def normalize(bullet: str) -> str:
    """Comparison key: no backticks, no list marker, folded whitespace, lower."""
    text = bullet.replace("`", "")
    text = _LEADING_MARK.sub("", text.strip())
    return " ".join(text.split()).lower()


def close_key(bullet: str) -> str:
    """Looser key: normalize, then drop punctuation."""
    text = normalize(bullet)
    text = "".join(ch for ch in text if ch not in string.punctuation)
    return " ".join(text.split())


def findings_match(a: str, b: str) -> bool:
    if normalize(a) == normalize(b):
        return True
    ka, kb = close_key(a), close_key(b)
    return bool(ka) and ka == kb


def split_findings(
    findings_a: list[str], findings_b: list[str]
) -> tuple[list[str], list[str], list[str]]:
    """Return (shared_in_a_wording, unique_a, unique_b), 1:1 greedy match."""
    used_b: set[int] = set()
    shared: list[str] = []
    unique_a: list[str] = []
    for a in findings_a:
        match_idx = None
        for i, b in enumerate(findings_b):
            if i in used_b:
                continue
            if findings_match(a, b):
                match_idx = i
                break
        if match_idx is None:
            unique_a.append(a)
        else:
            used_b.add(match_idx)
            shared.append(a)
    unique_b = [b for i, b in enumerate(findings_b) if i not in used_b]
    return shared, unique_a, unique_b


def _format_block(title: str, items: list[str]) -> str:
    if not items:
        return f"{title}\nnone"
    body = "\n".join(f"- {item}" for item in items)
    return f"{title}\n{body}"


def render_split(
    name_a: str, name_b: str, findings_a: list[str], findings_b: list[str]
) -> str:
    shared, unique_a, unique_b = split_findings(findings_a, findings_b)
    return "\n".join(
        [
            _format_block("shared:", shared),
            _format_block(f"unique to {name_a}:", unique_a),
            _format_block(f"unique to {name_b}:", unique_b),
        ]
    ) + "\n"


def _fail(message: str) -> int:
    sys.stderr.write(message if message.endswith("\n") else message + "\n")
    return EXIT_USAGE


def _read_verdict(path: str) -> tuple[str, int] | int:
    """Return (text, size) or an exit code."""
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        return _fail(f"review_split: cannot stat {path}: {exc}")
    if size == 0:
        return _fail(f"review_split: empty file: {path}")
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return _fail(f"review_split: cannot read {path}: {exc}")
    if not text:
        return _fail(f"review_split: empty file: {path}")
    return text, size


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        return _fail(
            "usage: review_split.py <verdict-file-a> <verdict-file-b>"
        )
    path_a, path_b = args
    loaded_a = _read_verdict(path_a)
    if isinstance(loaded_a, int):
        return loaded_a
    loaded_b = _read_verdict(path_b)
    if isinstance(loaded_b, int):
        return loaded_b
    text_a, _size_a = loaded_a
    text_b, _size_b = loaded_b
    findings_a = extract_findings(text_a)
    if findings_a is None:
        return _fail(f"review_split: no FINDINGS section: {path_a}")
    findings_b = extract_findings(text_b)
    if findings_b is None:
        return _fail(f"review_split: no FINDINGS section: {path_b}")
    sys.stdout.write(
        render_split(
            os.path.basename(path_a),
            os.path.basename(path_b),
            findings_a,
            findings_b,
        )
    )
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
