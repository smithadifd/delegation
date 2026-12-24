#!/usr/bin/env python3
"""The path tokens a row's text names, read by a closed grammar.

`design_block.py` (the `DESIGN:` block rule) calls `scan` on each source of
a row's text: the row-lines file, each SoT table cell, the `contract: v3`
block. Every piece of the text is a path token (parsed, then matched against
the trigger set), a URL, a word, or a refusal with one named cause. Nothing
is matched against the trigger set before it has parsed.

Lexer
-----

Logical lines: `str.splitlines`, each split again at `<br>`, `<br/>` or
`<br />` (any case), and stripped.

Pieces: maximal runs of characters outside the delimiter set (whitespace and
`` ` " ' “ ” ‘ ’ ( ) { } , ; | < > ``), plus an em or en dash unless it is
glued on both sides to a name character (`[A-Za-z0-9._*-]`), except that a
placeholder `<name>` (`<`, one or more of `[A-Za-z0-9_-]`, `>`) is kept
whole inside a piece. Square brackets are not delimiters. Then, per piece,
until nothing changes: trailing `.`, `:`, `!`, `?` and `…` are removed,
except a run holding a `.` that would leave the piece ending in `/`
(`scripts/..` stays whole); balanced markdown emphasis (`*x*`, `**x**`,
`_x_`, `~~x~~`) is removed; a run of two or three `*`, or `~~`, glued to a
character other than `/`, `*` or `~` at either end is removed. A piece of
only `*` is nothing. Nothing else is normalised: no `./` strip, no suffix
strip, no entity decoding.

Grammar
-------

    piece       = url | path-token | word
    url         = scheme "://" rest | user "@" host ":" rest
    path-token  = [assign] [root] segment *("/" segment) ["/"] [suffix]
    assign      = [A-Za-z_][A-Za-z0-9_]* "=" | "-" ["-"] [A-Za-z][A-Za-z0-9-]* "="
    root        = "~/" | 1*"/"
    segment     = "**" | variable | 1*(namechar | placeholder)  ; never "", ".", ".."
    variable    = "$" [A-Za-z_][A-Za-z0-9_]*                    ; first segment only
    placeholder = "<" 1*[A-Za-z0-9_-] ">"
    namechar    = [A-Za-z0-9._*-]
    suffix      = ":" DIGITS ["-" DIGITS] | 1*("::" 1*[A-Za-z0-9_-])
                | "#" (DIGITS | placeholder)                    ; one, at the end

A piece that is only `/` (or `~/`), or only issue references (`#894`,
`#894/#935`), is a word. A piece is suspect, and must parse as a path token,
when it holds a `/`, a `\\`, `&#` or a slash lookalike (U+FF0F, U+2215,
U+2044, U+29F8); or when it holds a `.` and either a `*` with no `[`, a
dotted trigger basename, a glob basename's literal pieces in order, or any
non-ASCII character. Every other piece is a word and names no file. A
suspect piece the grammar does not accept refuses with the first of these
causes, checked in this order over the whole piece: an empty path or an
empty segment; a `.` or `..` segment; a character outside `namechar`; a
suffix other than the one allowed; and, for a URL, a path that names a
trigger file.

Matching
--------

Both sides are casefolded. A placeholder or `$VAR` segment is read as `*`
(fail closed). A token with a `/`, a root or a trailing `/` triggers when a
trigger pattern, or the pattern under a `**/` prefix, overlaps it (`**` on
either side is zero or more whole segments, a literal equals, a glob
fnmatches a literal, two globs overlap), or when it has fewer segments than
the pattern and the pattern's last that many segments overlap it (unless
those are only `**`). A directory token (trailing `/`) is tried as itself,
then with a `**` below it. A pattern's own `**` never takes a literal token
segment that `excluded_for(pattern)` names; the added `**/` prefix is not
so limited. A bare token is compared with each pattern's last segment,
never with a pattern ending in `**`. The reported pattern is the first
found by a strict read, in which a placeholder or variable matches nothing,
root-anchored before `**/`-prefixed before trailing segments; only when the
strict read finds none does the wildcard read decide. A URL's path (after
the host, cut at `?` or `#`) is percent-decoded, loses one trailing `/` and
a `:N` or `:N-M` suffix; an empty, `.` or `..` segment then refuses, and a
path that matches as an absolute token refuses.
"""
from __future__ import annotations

import fnmatch
import re
import urllib.parse
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

# --- lexer -------------------------------------------------------------------

NAME_CHARS = "A-Za-z0-9._*-"
PLACEHOLDER = r"<[A-Za-z0-9_-]+>"
_BR_RE = re.compile(r"(?i)<br\s*/?>")
_DELIMS = "\\s`\"'“”‘’(){},;|<>"
_GLUED_DASH = rf"(?<=[{NAME_CHARS}])[—–](?=[{NAME_CHARS}])"
_PIECE_RE = re.compile(rf"(?:{PLACEHOLDER}|{_GLUED_DASH}|[^{_DELIMS}—–]+)+")
_EMPHASIS_RE = re.compile(r"^([*_]{1,3}|~~)(.+?)\1$", re.DOTALL)
_BOLD_LEAD_RE = re.compile(r"^(?:\*{2,3}|~~)(?=[^/*~])")
_BOLD_TAIL_RE = re.compile(r"(?<=[^/*~])(?:\*{2,3}|~~)$")
_TRAILING_PUNCT = ".:!?…"


def logical_lines(text: str) -> list[str]:
    """Each line of `text`, split again at every `<br>` form, stripped."""
    lines: list[str] = []
    for line in text.splitlines():
        lines.extend(part.strip() for part in _BR_RE.split(line))
    return lines


def _normalise(piece: str) -> str:
    """Strip trailing sentence punctuation and markdown emphasis to a fixed point."""
    while True:
        before = piece
        stripped = piece.rstrip(_TRAILING_PUNCT)
        if stripped.endswith("/") and "." in piece[len(stripped) :]:
            stripped = piece  # `scripts/..`: a terminal dot segment, refused by the grammar
        piece = stripped
        match = _EMPHASIS_RE.match(piece)
        if match:
            piece = match.group(2)
        piece = _BOLD_TAIL_RE.sub("", _BOLD_LEAD_RE.sub("", piece))
        if piece == before:
            return piece


def pieces(text: str) -> list[str]:
    """Every piece of `text`, in order, after the lexer's normalisation."""
    out: list[str] = []
    for line in logical_lines(text):
        for raw in _PIECE_RE.findall(line):
            piece = _normalise(raw)
            if piece.strip("*"):
                out.append(piece)
    return out


# --- grammar -----------------------------------------------------------------

_NAME_SET = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._*-")
_SUFFIX_RE = re.compile(rf"(?::\d+(?:-\d+)?|(?:::[A-Za-z0-9_-]+)+|#(?:\d+|{PLACEHOLDER}))$")
_ASSIGN_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*|-{1,2}[A-Za-z][A-Za-z0-9-]*)=")
_VARIABLE_RE = re.compile(r"^\$[A-Za-z_][A-Za-z0-9_]*$")
_SEGMENT_RE = re.compile(rf"^(?:\*\*|(?:[{NAME_CHARS}]|{PLACEHOLDER})+)$")
_PLACEHOLDER_RE = re.compile(PLACEHOLDER)
_URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_SCP_RE = re.compile(r"^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+:")
_URL_SUFFIX_RE = re.compile(r":\d+(?:-\d+)?$")
_SEPARATOR_RE = re.compile(r"^~?/+$")
_ISSUE_REFS_RE = re.compile(r"^#\d+(?:/#\d+)*$")
_SLASH_LOOKALIKES = "\uff0f\u2215\u2044\u29f8"

CAUSE_EMPTY_PATH = "empty path"
CAUSE_EMPTY_SEGMENT = "empty segment (//)"
CAUSE_DOT_SEGMENT = "`.` or `..` segment (write the path from the repo root)"
CAUSE_CHARACTER = "character {char!r} outside [" + NAME_CHARS + "] (a glob is * or ** only)"
CAUSE_SUFFIX = "suffix: only :N, :N-M, ::name or #N after the path"
CAUSE_URL = "URL names a trigger file ({pattern}); write the repo path beside it"


@dataclass(frozen=True)
class PathToken:
    text: str  # the piece as written
    segments: tuple[str, ...]  # as written; `**`, placeholders and $VAR kept
    directory: bool  # written with a trailing `/`
    absolute: bool  # written with a leading `/` or `~/`
    suffix: str  # ":N", ":N-M", "::name…", "#N", "#<name>" or ""


@dataclass(frozen=True)
class Refusal:
    piece: str
    reason: str


@dataclass(frozen=True)
class Url:
    text: str
    segments: tuple[str, ...]  # the decoded path after the host


@dataclass(frozen=True)
class Word:
    text: str


def parse_path(piece: str) -> PathToken | Refusal:
    """The path-token production. Anything it does not accept refuses with
    the first cause in order: empty, dot segment, character, suffix."""
    body = piece
    assign = _ASSIGN_RE.match(body)
    if assign:
        body = body[assign.end() :]
    suffix = ""
    match = _SUFFIX_RE.search(body)
    if match:
        suffix = match.group(0)
        body = body[: match.start()]
    absolute = False
    if body.startswith("~/"):
        absolute, body = True, body[2:]
    elif body.startswith("/"):
        absolute, body = True, body.lstrip("/")
    directory = body.endswith("/")
    if directory:
        body = body[:-1]
    if not body:
        return Refusal(piece, CAUSE_EMPTY_PATH)
    segments = body.split("/")
    if "" in segments:
        return Refusal(piece, CAUSE_EMPTY_SEGMENT)
    if any(segment in (".", "..") for segment in segments):
        return Refusal(piece, CAUSE_DOT_SEGMENT)
    for index, segment in enumerate(segments):
        if index == 0 and _VARIABLE_RE.match(segment):
            continue
        for char in _PLACEHOLDER_RE.sub("", segment):
            if char not in _NAME_SET and char != ":":
                return Refusal(piece, CAUSE_CHARACTER.format(char=char))
    if ":" in body:
        return Refusal(piece, CAUSE_SUFFIX)
    for index, segment in enumerate(segments):
        if not (index == 0 and _VARIABLE_RE.match(segment)) and not _SEGMENT_RE.match(segment):
            return Refusal(piece, "segment outside the grammar")  # not reached: the checks above
    return PathToken(piece, tuple(segments), directory, absolute, suffix)


def _url(piece: str) -> Url | None:
    scheme = _URL_RE.match(piece)
    scp = None if scheme else _SCP_RE.match(piece)
    if not scheme and not scp:
        return None
    rest = piece[(scheme or scp).end() :]
    if scheme:
        path = rest.split("/", 1)[1] if "/" in rest else ""
    else:
        path = rest
    path = urllib.parse.unquote(re.split(r"[?#]", path, maxsplit=1)[0])
    if path.endswith("/"):
        path = path[:-1]
    path = _URL_SUFFIX_RE.sub("", path)
    return Url(piece, tuple(path.split("/")) if path else ())


def classify(piece: str, basenames: "Basenames") -> PathToken | Refusal | Url | Word:
    """One piece as a URL, a word, or (when suspect) a parsed path or a refusal."""
    url = _url(piece)
    if url is not None:
        return url
    if _SEPARATOR_RE.match(piece) or _ISSUE_REFS_RE.match(piece):
        return Word(piece)
    if "/" in piece or basenames.suspect(piece):
        return parse_path(piece)
    return Word(piece)


# --- the suspect rule ----------------------------------------------------------


class Basenames:
    """The last segments of the trigger patterns, for the suspect rule.

    A piece with no `/` is suspect when it holds a `\\`, `&#` or a slash
    lookalike, or when it holds a `.` and either a `*` with no `[`, a dotted
    literal basename, a glob basename's literal pieces in order, or any
    non-ASCII character. Dotless literal basenames (`review`, `CODEOWNERS`)
    are named only by a `/` path.
    """

    def __init__(self, patterns: tuple[str, ...]) -> None:
        dotted: set[str] = set()
        globs: list[tuple[str, ...]] = []
        for pattern in patterns:
            last = pattern.casefold().split("/")[-1]
            if last == "**":
                continue
            if any(char in last for char in "*?["):
                globs.append(tuple(part for part in re.split(r"[*?\[\]]+", last) if part))
            elif "." in last:
                dotted.add(last)
        self.dotted = frozenset(dotted)
        self.globs = tuple(globs)

    def suspect(self, piece: str) -> bool:
        fold = piece.casefold()
        if "\\" in fold or "&#" in fold or any(char in fold for char in _SLASH_LOOKALIKES):
            return True
        if "." not in fold:
            return False
        if "*" in fold and "[" not in fold:  # a bare regex such as [A-Za-z0-9._-]* is prose
            return True
        if not fold.isascii() or any(name in fold for name in self.dotted):
            return True
        for parts in self.globs:
            at = 0
            for part in parts:
                at = fold.find(part, at)
                if at < 0:
                    break
                at += len(part)
            else:
                return True
        return False


@lru_cache(maxsize=8)
def _basenames(patterns: tuple[str, ...]) -> Basenames:
    return Basenames(patterns)


# --- matching ------------------------------------------------------------------

_NOTHING = "\x00"  # a segment that matches no pattern segment (the strict read)


def _is_glob(segment: str) -> bool:
    return "*" in segment


def _wild(segment: str, strict: bool) -> str:
    """The segment with a placeholder or variable read as `*`, or, in the
    strict read that only picks the reported pattern, as matching nothing."""
    if _VARIABLE_RE.match(segment) or (strict and _PLACEHOLDER_RE.search(segment)):
        return _NOTHING if strict else "*"
    return _PLACEHOLDER_RE.sub("*", segment)


def _segment_overlap(pattern: str, token: str) -> bool:
    if token == _NOTHING:
        return False
    if _is_glob(pattern) and _is_glob(token):
        return True
    if _is_glob(pattern):
        return fnmatch.fnmatchcase(token, pattern)
    if _is_glob(token):
        return fnmatch.fnmatchcase(pattern, token)
    return pattern == token


def overlap(
    pattern: list[str], token: list[str], excluded: frozenset[str] = frozenset(), prefix: int = 0
) -> bool:
    """Whether some path matches both segment lists.

    `**` on either side is zero or more whole segments. A pattern `**` at an
    index of `prefix` or more never takes a literal token segment in
    `excluded`. Read left to right over the token, keeping the set of pattern
    indices reached: no recursion, time len(token) x len(pattern).
    """
    size = len(pattern)

    def closed(states: set[int]) -> set[int]:
        out: set[int] = set()
        for index in states:
            out.add(index)
            while index < size and pattern[index] == "**":
                index += 1
                out.add(index)
        return out

    states = closed({0})
    for segment in token:
        if segment == "**":
            states = set(range(min(states), size + 1))
            continue
        new: set[int] = set()
        for index in states:
            if index >= size:
                continue
            if pattern[index] == "**":
                if index < prefix or not (segment in excluded and not _is_glob(segment)):
                    new.add(index)
            elif _segment_overlap(pattern[index], segment):
                new.add(index + 1)
        states = closed(new)
        if not states:
            return False
    return size in states


def _no_exclusion(pattern: str) -> frozenset[str]:
    return frozenset()


def token_triggers(
    token: PathToken,
    patterns: tuple[str, ...],
    excluded_for: Callable[[str], frozenset[str]] = _no_exclusion,
) -> str | None:
    """The first trigger pattern a parsed token could name, or None."""
    wild = any(
        _VARIABLE_RE.match(segment) or _PLACEHOLDER_RE.search(segment) for segment in token.segments
    )
    for strict in (True, False) if wild else (True,):
        folded = [_wild(segment, strict).casefold() for segment in token.segments]
        if len(folded) == 1 and not token.directory and not token.absolute:
            for pattern in patterns:
                last = pattern.casefold().split("/")[-1]
                if last != "**" and _segment_overlap(last, folded[0]):
                    return pattern
            continue
        forms = [folded, folded + ["**"]] if token.directory else [folded]
        split = [(pattern, pattern.casefold().split("/")) for pattern in patterns]
        for prefix in ([], ["**"]):  # root-anchored first, so the reported pattern is the closest
            for form in forms:
                for pattern, segments in split:
                    if overlap(prefix + segments, form, excluded_for(pattern), len(prefix)):
                        return pattern
        for form in forms:  # a token that drops leading directories
            for pattern, segments in split:
                if len(segments) <= len(form):
                    continue
                tail = segments[-len(form) :]
                if all(segment == "**" for segment in tail):
                    continue
                if overlap(tail, form, excluded_for(pattern)):
                    return pattern
    return None


def url_refusal(
    url: Url,
    patterns: tuple[str, ...],
    excluded_for: Callable[[str], frozenset[str]] = _no_exclusion,
) -> Refusal | None:
    """A URL names no repo file; one whose decoded path names a trigger file refuses,
    whatever its number of segments. An empty path (a bare host) names nothing."""
    if not url.segments:
        return None
    if "" in url.segments:
        return Refusal(url.text, CAUSE_EMPTY_SEGMENT)
    if any(segment in (".", "..") for segment in url.segments):
        return Refusal(url.text, CAUSE_DOT_SEGMENT)
    token = PathToken(url.text, url.segments, False, True, "")
    pattern = token_triggers(token, patterns, excluded_for)
    if pattern is not None:
        return Refusal(url.text, CAUSE_URL.format(pattern=pattern))
    return None


# --- the one entry point ---------------------------------------------------------


@dataclass(frozen=True)
class Scan:
    triggers: list[tuple[str, str]]  # (piece, pattern), one per triggering piece
    refusals: list[Refusal]  # in text order
    paths: list[PathToken]  # every parsed path token, trigger or not


def scan(
    text: str,
    patterns: tuple[str, ...],
    excluded_for: Callable[[str], frozenset[str]] = _no_exclusion,
) -> Scan:
    """Every trigger, refusal and parsed path in `text`."""
    basenames = _basenames(tuple(patterns))
    triggers: list[tuple[str, str]] = []
    refusals: list[Refusal] = []
    paths: list[PathToken] = []
    for piece in pieces(text):
        token = classify(piece, basenames)
        if isinstance(token, Refusal):
            refusals.append(token)
        elif isinstance(token, Url):
            refusal = url_refusal(token, patterns, excluded_for)
            if refusal is not None:
                refusals.append(refusal)
        elif isinstance(token, PathToken):
            paths.append(token)
            pattern = token_triggers(token, patterns, excluded_for)
            if pattern is not None:
                triggers.append((piece, pattern))
    return Scan(triggers, refusals, paths)
