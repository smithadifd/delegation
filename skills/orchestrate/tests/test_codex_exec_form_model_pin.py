"""The literal Codex model-pin block lives only in codex-exec-form.md."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILLS = ROOT / "skills"
CANONICAL = SKILLS / "orchestrate" / "references" / "codex-exec-form.md"

# Concatenated so this test file does not itself contain the pin block.
PIN_RE = re.compile(
    "--strict-config -m " + r"\S+" + ' -c "model_reasoning_effort=<tier>"'
)


def _text_files_under_skills() -> list[Path]:
    files: list[Path] = []
    for path in SKILLS.rglob("*"):
        if not path.is_file():
            continue
        files.append(path)
    return files


def test_model_pin_block_appears_only_in_codex_exec_form() -> None:
    canonical = CANONICAL.read_text(encoding="utf-8")
    assert PIN_RE.search(canonical), (
        f"{CANONICAL.relative_to(ROOT)} is missing the literal model-pin block"
    )
    drifted: list[str] = []
    for path in _text_files_under_skills():
        if path.resolve() == CANONICAL.resolve():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if PIN_RE.search(text):
            drifted.append(str(path.relative_to(ROOT)))
    assert not drifted, (
        "literal model-pin block must appear only in "
        f"{CANONICAL.relative_to(ROOT)}; found in: " + ", ".join(sorted(drifted))
    )
