#!/usr/bin/env python3
"""Calibration-line write-rail check — sibling of `origin_write_rail.py`,
guarding the sixth defect class (BX18(m), § #256 input (m); § #255 input (i)).

Normative sources:
  `skills/session-handoff/SKILL.md:1570` and
    `references/ledger-formats.md` § *The `Calibration:` line (step 3)` — the
    fixed grammar every session-ledger stamp's `**Calibration:**` line must
    follow:
      **Calibration:** mode <MODE> (ratified <YYYY-MM-DD>, STALE <YYYY-MM-DD>)
        · growth-share <ratio> (<list>) · CAL-CHK: <TOKEN>[ · packet: <URL>]
    `<TOKEN>` is exactly one of nine forms (eight live + `UNVERIFIABLE`),
    written verbatim — "no synonyms, no prose variants, no two tokens on one
    line."
  This SKILL.md § Write-rail verification — the mechanized checks that run
    on every `--write` close, BEFORE the SoT lands, alongside the other
    rails this module is a sibling of.

Origin: #254 and #255 both stamped a `**Calibration:**` line carrying PROSE
in the `CAL-CHK:` token slot instead of one of the nine fixed forms — a
scheduling sentence ("we'll ratify at the next sitting") where the grammar
requires a token a later close's own re-derivation can parse mechanically.
Nothing caught either one; this rail is what would have.

This module is the pure-function core of that check. `validate_calibration_line`
is this row's own declared seam: given ONE `**Calibration:**` line's text, it
returns whether the line's four segments (mode / growth-share / CAL-CHK /
optional packet) match the canonical grammar, and — the specific defect this
row exists to catch — whether the `CAL-CHK:` segment holds one of the nine
fixed tokens rather than free prose. `find_calibration_line_hits` and
`check_calibration_line_write_rail` wire that seam into the same diff-driven
shape as the retained write rails, so this rail runs the identical way on
every `--write` close. None of these
functions call git or touch a file — the caller supplies the diff text (or,
for `validate_calibration_line` alone, a single line), the same object every
other rail in this file already takes.

Scope and deliberate simplifications (logged as this row's own material
decisions, PR body has the full `Dn:` records):
  - The `mode`/`growth-share` segments are checked for STRUCTURE only (the
    literal keywords, a parenthesized clause, an ISO date pair where dates
    appear) — not for semantic correctness of the ratio or the growth-row
    list's own content, which is `wave_card.py`'s job, not this rail's. The
    observed defect (#254/#255) was prose in the CAL-CHK slot specifically;
    this rail is strict there and lenient elsewhere, on purpose.
  - The `packet:` segment is REQUIRED when (and only when) the CAL-CHK token
    is a `MINTED` form; present-but-malformed OR present on a non-MINTED
    token is also a violation — the segment's very presence implies a
    claim, and an unwarranted claim is rejected one segment closer to the
    source.
  - `AWAITING-RATIFICATION <date>[ · CAL-CHK-<n>]`'s own token grammar
    embeds a ` · ` separator identical to this line's own segment
    separator. The parser below resolves this by taking the FIRST TWO
    ` · `-delimited segments as `mode`/`growth-share` and re-joining
    everything after them as the CAL-CHK segment (there is nothing this
    line's own grammar ever puts after the CAL-CHK segment except an
    optional `packet:` clause, split off first, from the end) — never a
    naive `line.split(" · ")` across the whole line, which would shear an
    `AWAITING-RATIFICATION` token's own embedded id in two.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

_PREFIX = "**Calibration:** "
_DATE = r"\d{4}-\d{2}-\d{2}"
_MODE_RE = re.compile(
    rf"^mode (?P<mode>[A-Z][A-Z0-9_-]*) \(ratified (?P<ratified>{_DATE}), "
    rf"STALE (?P<stale>{_DATE})\)$"
)
_GROWTH_RE = re.compile(r"^growth-share (?P<ratio>\S+) \((?P<list>.+)\)$")
_CAL_CHK_PREFIX_RE = re.compile(r"^CAL-CHK: (?P<token>.+)$")
_PACKET_RE = re.compile(r"^packet: (?P<url>.+)$")
# The nine fixed CAL-CHK tokens (eight live + the fail-closed ninth),
# `references/ledger-formats.md` § *The `Calibration:` line* — written
# verbatim, no synonyms.
_TOKEN_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^NONE$"),
    re.compile(rf"^(?P<id>CAL-CHK-\d+) MINTED {_DATE}$"),
    re.compile(rf"^CAL-CHK-\d+ REMINDED {_DATE}$"),
    re.compile(rf"^CAL-CHK-\d+ OPEN {_DATE}$"),
    re.compile(rf"^CAL-CHK-\d+ ANSWERED {_DATE}$"),
    re.compile(rf"^CAL-CHK-\d+ ESCALATED {_DATE}$"),
    re.compile(rf"^FULL-CALIBRATION REQUESTED {_DATE}$"),
    re.compile(rf"^AWAITING-RATIFICATION {_DATE}( · CAL-CHK-\d+)?$"),
    re.compile(r"^UNVERIFIABLE — .+$"),
]
_MINTED_RE = re.compile(rf"^CAL-CHK-\d+ MINTED {_DATE}$")
_ARTIFACT_URL_PREFIX = "https://claude.ai/code/artifact/"
_TOKEN_WRAP_CHARS = "<>()[]{}\"'.,;:"
_FILE_HEADER_RE = re.compile(r"^diff --git ")
_HUNK_HEADER_RE = re.compile(r"^@@ ")


def _is_known_token(token: str) -> bool:
    return any(p.match(token) for p in _TOKEN_PATTERNS)


def _is_minted_token(token: str) -> bool:
    return bool(_MINTED_RE.match(token))


def _has_genuine_artifact_url(text: str) -> bool:
    """The artifact-URL prefix must be the START of an actual
    whitespace-delimited token (wrapper punctuation stripped first), with
    a nonempty identifier after it — never merely a substring anywhere in
    the text."""
    for token in text.split():
        stripped = token.strip(_TOKEN_WRAP_CHARS)
        if stripped.startswith(_ARTIFACT_URL_PREFIX) and len(stripped) > len(
            _ARTIFACT_URL_PREFIX
        ):
            return True
    return False


def validate_calibration_line(text: str) -> tuple[bool, list[str]]:
    """This row's own declared seam. Validates ONE `**Calibration:**` line's
    text against the canonical grammar (`SKILL.md:1570`,
    `references/ledger-formats.md` § *The `Calibration:` line*). Returns
    `(passed, reasons)` — `reasons` is empty iff `passed`.

    The line under test is the line's own content, with or without a
    leading diff `+`/`-` sign already stripped by the caller — this
    function itself performs no diff parsing (see
    `find_calibration_line_hits` for that seam).
    """
    reasons: list[str] = []
    line = text.strip()

    if not line.startswith(_PREFIX):
        return False, [f"line does not start with {_PREFIX!r}: {line!r}"]

    body = line[len(_PREFIX):]

    # The packet clause, if present, is always the LAST clause on the line —
    # split it off from the end first, before touching the ` · ` separators
    # any earlier segment (the growth-row list, AWAITING-RATIFICATION's own
    # token) may itself embed.
    packet_match = re.search(r" · packet: .+$", body)
    if packet_match:
        packet_clause = body[packet_match.start() + len(" · "):]
        body = body[: packet_match.start()]
    else:
        packet_clause = None

    # ` · ` is not a safe uniform delimiter here: the growth-row list
    # (`growth-share <ratio> (BL 12/18 · BM 6/11 · ...)`) and the
    # `AWAITING-RATIFICATION <date> · CAL-CHK-<n>` token BOTH embed it
    # inside a single logical segment. Anchor on each segment's own fixed,
    # literal label instead of splitting blindly — `" · growth-share "` and
    # `" · CAL-CHK: "` (colon-space) are unambiguous even though
    # `"CAL-CHK-<n>"` (hyphen, no colon) can also appear mid-value.
    growth_idx = body.find(" · growth-share ")
    if growth_idx == -1:
        return False, [f"no ' · growth-share ' segment boundary found: {body!r}"]
    mode_seg = body[:growth_idx]
    rest = body[growth_idx + len(" · "):]

    cal_chk_idx = rest.find(" · CAL-CHK: ")
    if cal_chk_idx == -1:
        return False, [f"no ' · CAL-CHK: ' segment boundary found: {rest!r}"]
    growth_seg = rest[:cal_chk_idx]
    cal_chk_seg = rest[cal_chk_idx + len(" · "):]

    mode_match = _MODE_RE.match(mode_seg)
    if not mode_match:
        reasons.append(
            f"mode segment does not match 'mode <MODE> (ratified <date>, "
            f"STALE <date>)': {mode_seg!r}"
        )

    growth_match = _GROWTH_RE.match(growth_seg)
    if not growth_match:
        reasons.append(
            f"growth-share segment does not match 'growth-share <ratio> "
            f"(<list>)': {growth_seg!r}"
        )

    cal_chk_match = _CAL_CHK_PREFIX_RE.match(cal_chk_seg)
    token = None
    if not cal_chk_match:
        reasons.append(f"CAL-CHK segment missing the 'CAL-CHK: ' prefix: {cal_chk_seg!r}")
    else:
        token = cal_chk_match.group("token")
        if not _is_known_token(token):
            reasons.append(
                "CAL-CHK token slot does not hold one of the nine fixed forms "
                f"(prose or a malformed token instead): {token!r}"
            )

    if packet_clause is not None:
        packet_match2 = _PACKET_RE.match(packet_clause)
        if not packet_match2:
            reasons.append(f"packet clause does not match 'packet: <url>': {packet_clause!r}")
        else:
            url = packet_match2.group("url")
            if token is not None and not _is_minted_token(token):
                reasons.append(
                    f"packet clause present but CAL-CHK token is not a MINTED "
                    f"form (only MINTED carries a packet URL): {token!r}"
                )
            # The packet clause must be EXACTLY one bounded artifact URL —
            # never a URL plus trailing content (PR #246 review, finding 6:
            # `packet: <url> · unexpected: prose` passed uncaught because
            # `_has_genuine_artifact_url` only checks that SOME token in the
            # text is a genuine URL, not that the text contains NOTHING ELSE).
            url_tokens = url.split()
            if len(url_tokens) != 1:
                reasons.append(
                    f"packet clause must be exactly one bounded artifact URL "
                    f"with no trailing content: {url!r}"
                )
            elif not _has_genuine_artifact_url(url_tokens[0]):
                reasons.append(f"packet clause has no genuine artifact URL: {url!r}")
    elif token is not None and _is_minted_token(token):
        reasons.append(
            f"CAL-CHK token is a MINTED form but the line carries no 'packet: "
            f"<url>' clause: {token!r}"
        )

    return (len(reasons) == 0, reasons)


@dataclass(frozen=True)
class CalibrationLineHit:
    """One ADDED diff line whose content is a `**Calibration:**` line."""

    content: str


def find_calibration_line_hits(diff_text: str) -> list[CalibrationLineHit]:
    """Scan a unified diff for ADDED (`+`) lines that carry a
    `**Calibration:**` line, tracking real hunk state so the diff's own
    `+++ b/<file>` file header is excluded structurally rather than by
    pattern-matching leading characters."""
    hits: list[CalibrationLineHit] = []
    in_hunk = False
    for line in diff_text.splitlines():
        if _FILE_HEADER_RE.match(line):
            in_hunk = False
            continue
        if _HUNK_HEADER_RE.match(line):
            in_hunk = True
            continue
        if not in_hunk or not line.startswith("+"):
            continue
        content = line[1:]
        if content.strip().startswith(_PREFIX):
            hits.append(CalibrationLineHit(content=content))
    return hits


def check_calibration_line_write_rail(diff_text: str) -> tuple[bool, list[str]]:
    """The mechanical calibration-line write-rail check. Returns `(passed,
    violations)`; `violations` is empty iff `passed`. Every ADDED
    `**Calibration:**` line in the diff is validated with
    `validate_calibration_line`; a diff with no such line passes trivially —
    this rail has nothing to enforce against a close that stamps no new
    calibration line (a CHART close, most side closes)."""
    violations: list[str] = []
    for hit in find_calibration_line_hits(diff_text):
        passed, reasons = validate_calibration_line(hit.content)
        if not passed:
            for reason in reasons:
                violations.append(f"{hit.content!r}: {reason}")
    return (len(violations) == 0, violations)


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point, wired the same way as the retained diff-driven rails
    and invoked by the session-handoff close flow against the same diff.
    Reads a unified diff from stdin or a path argument, runs `check_calibration_line_write_rail`,
    and prints PASS/FAIL plus any violations. Exit code is 0 on pass, 1 on
    fail — a close should STOP on a nonzero exit exactly as it would on any
    other rail's.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="calibration_line_rail.py",
        description=(
            "Calibration-line write-rail check: pass/violate a wave-SoT "
            "diff against the rule that every added '**Calibration:**' "
            "line matches the canonical grammar and carries one of the "
            "nine fixed CAL-CHK tokens, never prose, in the token slot. "
            "See this module's docstring and SKILL.md's 'Write-rail "
            "verification' section for the normative rule."
        ),
    )
    parser.add_argument(
        "diff_file",
        nargs="?",
        default="-",
        help=(
            "Path to a unified diff file, or '-' (default) to read stdin — "
            "the same text `git diff HEAD -- <sot-file>` produces."
        ),
    )
    args = parser.parse_args(argv)

    diff_text = sys.stdin.read() if args.diff_file == "-" else Path(args.diff_file).read_text()

    passed, violations = check_calibration_line_write_rail(diff_text)
    print("PASS" if passed else "FAIL")
    for violation in violations:
        print(f"  {violation}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(_main())
