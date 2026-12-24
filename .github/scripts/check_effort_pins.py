#!/usr/bin/env python3
"""Fail when a skill ships a `codex exec`, `claude -p`, `omp -p`, or `grok -p`
template that does not pin its model (and, for codex, its reasoning effort).

WHY THIS EXISTS
---------------
`<standards>/model-routing.md` binds every headless caller to pin its
model explicitly, and binds `codex exec` to pin BOTH levers:

    codex exec --strict-config -m gpt-6.1-sol -c model_reasoning_effort=medium

`--strict-config` is the load-bearing third: without it a mistyped config *key*
is accepted silently and the request falls back to `model_reasoning_effort=none`
— the exact default the binding removes, at ~2.5x the tokens, with a run banner
that still reports what the flags asked for rather than what the server applied.
Two of the three levers is therefore not a partial pass; it is a silent miss.

That binding lived only in prose (chart-wave, orchestrate, session-handoff each
restate it) and in the habits of whoever last edited a skill. Prose drifts. Its
drift is invisible: an unpinned template keeps working, just slower, dearer and
on whatever model the account happens to resolve. This file is the assertion.

It mechanizes `<standards>/model-routing.md` — that document is the
normative source, this script is its enforcement point in claude-toolkit. A rule
change there has a findable consumer here.

The five rules this file implements:

  * All three flags are mandatory for `codex exec`: `--strict-config`, an
    explicit `-m`/`--model`, and `-c model_reasoning_effort=...`. Two-of-three
    does not pass.
  * A `claude -p` (non-interactive) invocation needs an explicit `--model`.
  * Compliance is judged PER INVOCATION, never per block. A compliant sibling
    in the same fence never masks a red one.
  * PRESENCE-ONLY. The *value* of `-m` or of `model_reasoning_effort=` is never
    inspected: `-m banana` passes. A mistyped effort value already 400s loudly
    at runtime, and validating values here would couple this lane to the live
    tier table another repository keeps. What IS required is that the flag
    carries an argument at all: a bare `--model` with nothing after it pins
    nothing.
  * Binary: red or silent. No warn tier, and NO EXEMPTION MECHANISM — no
    lint-ignore comment, no allowlist. Two structural consequences follow and
    are accepted as requirements: deliberately-unpinned examples must never
    appear in a fenced block under skills/ (show anti-patterns in prose), and
    every fixture for this checker lives OUTSIDE the scanned tree, in
    .github/scripts/fixtures/effort-pins/, so a deliberately-red fixture can
    never hold CI permanently red.

  The same presence-only rule covers `omp -p ... --model <id>` and
  `grok -p ... -m <id>`: any non-empty `--model`/`-m` value passes, including
  OMP's `grok-build` alias. Pin *presence* is the invariant this checker
  enforces; whether an id actually resolves (`-m grok-build` is *not* a valid
  Grok Build CLI model, it is OMP's alias for the same proxy route) is the
  registry's job, not this lint's.

SCOPE
-----
`skills/**`, `integrations/**`, and `jobs/**` only — `*.md` fenced blocks plus `*.sh` scripts, those two
extensions and no others, symlinks not followed. skills-archive/** is outside.
Nothing outside skills/, integrations/, and jobs/ is governed: fleet-wide headless-job enforcement stays
with the job inventory and the job monitor. The two live wrapper scripts homed under skills/
(portfolio-health/*.sh) are deliberately in scope.

THE DETECTION GRAMMAR
---------------------
The rules leave the exact grammar open and name the fixture set as its
spec (see .github/scripts/test_check_effort_pins.py, whose table IS the matrix).
What they settle is the principle: detection is STRUCTURAL, not textual. A
markdown file contributes only its fenced code blocks, and only lines where the
command sits in COMMAND POSITION. An inline-prose mention — `codex exec` in a
sentence, in backticks, mid-bullet — is out of scope BY CONSTRUCTION rather than
by exemption, which matters because there is no exemption to fall back on.

Concretely:

  markdown  A fenced block opened by ``` / ~~~ (3+, any indent, inside a list
            item or a blockquote) whose info string is shell-ish or absent:
            '', bash, sh, shell, zsh, console, shell-session, text, txt. A
            `json`, `diff`, `mermaid`, `xml` or `markdown` fence is skipped
            whole. Each block is parsed independently, so an unterminated quote
            can never bleed from one block into the next.
  shell     The whole file, from the shebang down.

Within a block the lines are assembled into LOGICAL lines: a trailing backslash
continues, and so does an unterminated quote — the first real offender it caught
(new-automation/SKILL.md:95) is one invocation spread over four physical lines
by both mechanisms at once, and a physical-line scanner reads its
`--dangerously-skip-permissions` as a separate command and its missing
`--model` as nothing at all. Heredoc bodies are skipped (`<<EOF`, `<<-'EOF'`;
`<<<` is a herestring, not a heredoc), as are markdown table rows that sit
inside a fence — a line that both starts and ends with `|` is shell-invalid and
its cell text would otherwise read as a pipeline stage. Comments are stripped — a `#`-prefixed
line is not an invocation, and treating one as a command would re-import the
prose false positives the structural rule exists to prevent.

The logical line is then tokenized with quote awareness and walked for command
positions: the start of the line, or after `;` `|` `||` `&&` `&` `(` `)` `{`
`}` `$(`, past any `VAR=value` assignment prefix, past a transparent
wrapper (`env`, `nohup`, `exec`, `sudo`, `command`, `time`, ...), past a `$ `
or `% ` transcript prompt, and after the `--` of a runner that takes one
(`op run --env-file=... -- claude -p ...`, the shape of the second real
offender at new-automation/SKILL.md:216). The command's own name is taken by
basename, so `/usr/local/bin/codex exec` and `~/bin/claude -p` both count.

An invocation is `codex` whose first argument is `exec`, or `claude` carrying
`-p`/`--print` anywhere in its arguments (so `claude --model X -p` counts, and
a genuinely interactive `claude` does not). `omp` carrying `-p` anywhere in
its arguments, or `grok` carrying `-p` anywhere in its arguments, are judged
the same way — presence of `-p` is itself what makes each "look like a
command", so neither needs `_looks_like_a_command`'s extra guard (only
`codex exec` does; see below). Only the long `--print`/`--print=` spellings
are recognised for `claude`; `omp`/`grok` are scoped to the bare `-p` form —
a `--single`/`--print`-style long form for either,
if one exists, is an undisclosed gap, not a claimed detection.

`codex exec` additionally has to
LOOK like a command — at least one flag or one quoted span among its arguments
— because a fenced block can hold prose (the kickoff prompts do), and a
semicolon in an English sentence is a command separator to any shell grammar.
See `_looks_like_a_command`.

THE FAILURE PROFILE, IN BOTH DIRECTIONS
---------------------------------------
An earlier revision of this file claimed "under-detection, never
over-detection". That was FALSE, and it was the most load-bearing sentence in
the file: the whole safety argument for shipping a lint with no exemption
mechanism rested on it, and a maintainer who reads a clean one-directional
guarantee stops looking. Seven false-positive shapes were found against that
revision by review. The trade-offs below are still the right ones; the claim
was not. This is the honest version.

OVER-DETECTION — a false red on prose that is not an invocation.
ONE mechanism produces every known case: an eligible fence can hold PROSE (the
kickoff-prompt blocks chart-wave and session-handoff emit are exactly that),
and English punctuation is shell punctuation. A sentence trips this checker when
both halves line up — the command lands in command position (line start, or
after `;` `|` `&&` `(`), AND its argument run holds any `-`-leading token or any
quoted span, which is what `_looks_like_a_command` reads as "this is a command".
Every one of these was reproduced against a real run:

  * a changelog/incident line in a ```text fence: "reviewer lane changed; codex
    exec now uses --strict-config only"
  * a pipe-delimited log line in a ```console fence whose message is quoted
  * a kickoff-prompt constraint reflowed onto ONE physical line, so the `;`
    before "codex exec as a free second reviewer" is followed, later in the same
    sentence, by something starting with `-`
  * a `$ claude -p --help` transcript and its usage output
  * an anti-pattern deliberately shown in a ```text fence: `codex exec "just run
    it"` — never do this
  * a sentence that merely names a flag: "codex exec and/or claude -p are both
    headless entry points"
  * (FIXED, not merely known) an invocation whose pins are expanded from an
    array or `"$@"` is genuinely pinned and cannot be SEEN to be. Those are now
    skipped rather than judged — see ARRAY_EXPANSION_RE. skills/ homes live
    wrapper scripts, so a false red there lands on a live surface, which is the
    expensive kind.

`negative_prose.md` in the fixture set is the regression guard for the shapes
that ARE handled (N1-N14). The list above is the residue that is not, recorded
here rather than left to be rediscovered.

THE CONSEQUENCE, STATED PLAINLY: because there is no exemption mechanism, a
false red cannot be annotated away. It is cleared by rewording the sentence,
moving it out of a fenced block, or amending this checker — friction that lands
on whoever wrote the prose. That is a real cost of the no-exemption
design, and it must be advertised rather than promised away. The tree is clean
today (4 invocations, all pinned), so the cost is currently zero and the guard
against it is the negative fixture set, not a guarantee.

The FP lever is nameable: `text`, `txt`, `console` and `shell-session` in
SHELL_INFO_STRINGS are what turn a prose fence into scanned shell, and four of
the six residual shapes above sit inside one of them. They are kept because
transcript fences are also where real invocations get written. Narrowing
SHELL_INFO_STRINGS to `''`/`bash`/`sh`/`zsh` would delete most of the FP surface
and some of the detection surface with it; that is a live, cheap, reversible
lever if the FP cost ever becomes real.

UNDER-DETECTION — a miss. Deliberate, and the cheaper direction, because a miss
leaves the status quo ante while a false red blocks someone else's prose:

  * `codex exec review.md` — a BARE positional with no flag and no quoting is
    not detected, even though it violates all three rules. `_looks_like_a_command`
    is what rejects it, and that same guard is what keeps "run codex exec, then
    diff -u the two outputs" silent. Loosening it (counting a path-shaped
    positional, say) buys this one case and costs a new FP class — "codex exec
    and/or claude -p ..." already trips on the `-p`, and `and/or` is
    path-shaped. Given six live FP shapes and zero real bare-positional
    invocations in the tree, the guard stays and the gap is disclosed instead.
  * `timeout 30 codex exec ...` and other wrappers whose next word is not the
    command; `bash -c '...'` strings; shell aliases.
  * a backtick command substitution is not a command position (see
    COMMAND_BOUNDARY_OPS for why).
  * a nested `markdown`/`json`/`diff` fence hides whatever is inside it.
  * a line with two or more ` | ` separators is treated as a table/log row and
    dropped, so a two-stage pipeline containing an invocation is missed
    (TABLE_ROW_RE / PIPE_ROW_RE).
  * an invocation whose args come from an array or `"$@"` is skipped, so an
    UNPINNED one hiding there is missed too. The report prints the skip count
    rather than staying silent about it.
  * THREE SWALLOW MODES, each of which consumes the rest of a block: a bare
    apostrophe in prose ("this attempt's"), an unterminated heredoc, and a
    malformed fence pair (opened with ````, "closed" with ```). Measured on the
    tree today: FOUR apostrophe swallows already exist — chart-wave/SKILL.md
    109-112, 218-226 and 388-398, dependabot-sweep/SKILL.md 332-337 — swallowing
    up to 11 lines each. None hides an invocation today; each one could.

It does not check `claude --effort`. The Claude CLI does expose one
(`--effort <level>`), but `--model` presence is the requirement today. Requiring
`--effort` would be a new rule, not the mechanization of a bound one, so it is
left for a future contract.

USAGE
-----
    python .github/scripts/check_effort_pins.py [PATH ...]
    python .github/scripts/check_effort_pins.py skills integrations --require-invocations

Exit 0 = every invocation is pinned (or there were none). Exit 1 = at least one
is not, one line per violation. `--require-invocations` additionally fails when
the scan examined ZERO invocations — the "green because it silently scanned
nothing" failure mode, which for the real tree is a broken scanner rather than a
clean one. The workflow passes it; the fixture self-test asserts counts instead.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Sequence

# --------------------------------------------------------------------------
# Grammar constants
# --------------------------------------------------------------------------

#: Fence info strings whose blocks are scanned. Absent info counts.
#:
#: `text`, `txt`, `console` and `shell-session` are THE false-positive lever of
#: this whole checker — they are what turns a prose fence into scanned shell,
#: and most of the residual over-detection shapes in the module docstring live
#: in one of them. They are kept because transcript-style fences are also where
#: real invocations get written. Dropping the four is the cheap, reversible way
#: to trade detection for quiet if the FP cost ever stops being hypothetical.
SHELL_INFO_STRINGS = frozenset(
    {"", "bash", "sh", "shell", "zsh", "console", "shell-session", "shellsession", "text", "txt"}
)

FENCE_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
BLOCKQUOTE_RE = re.compile(r"^(?:[ \t]*>)+[ \t]?")
PROMPT_RE = re.compile(r"^[ \t]*[$%][ \t]+")
#: A markdown table row that happens to sit inside a fence. Shell-invalid (a
#: line cannot start with `|`), and the cell text after a `|` would otherwise
#: read as a pipeline stage — which is how the registry-row table in
#: portfolio-health/SETUP.md:128 ("... | claude -p headless: read-only ...")
#: looked like an unpinned invocation on the first run of this checker. Prose,
#: not a command. Both ends are required so a real pipeline continuation line
#: (`  | codex exec ...`) is never dropped.
TABLE_ROW_RE = re.compile(r"^[ \t]*\|.*\|[ \t]*$")
#: A pipe-delimited log or table line with NO outer pipes — "12:00 | wave BB |
#: codex exec failed: "400" | escalated". Two or more ` | ` separators is the
#: tell; one is an ordinary shell pipeline. The cost is disclosed in the module
#: docstring: a genuine TWO-STAGE pipeline containing an invocation is dropped
#: along with it. No such pipeline exists under skills/ today.
PIPE_ROW_RE = re.compile(r"(?:[^|\n]+\s\|\s){2,}")

#: `"${CLAUDE_ARGS[@]}"`, `"$@"` — the pins may well be in there, and cannot be
#: seen from here. Such an invocation is SKIPPED, not judged: skills/ homes two
#: live wrapper scripts, and a false red on a live surface is the expensive
#: kind. The skip is counted and printed, never silent.
ARRAY_EXPANSION_RE = re.compile(r"\[[@*]\]|^\$@$")

#: Redirect operators. Their operand is a FILENAME, not an argument to the
#: command — `codex exec "x" > --strict-config` writes a file called
#: `--strict-config`; it pins nothing.
REDIRECT_OPS = frozenset({"<", ">", ">>", "<<", "<<-", "<<<"})
ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
HEREDOC_DELIM_RE = re.compile(r"^['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?$")

#: A doc placeholder like `<cap>` or `<model-id>` — an unquoted `<`, an
#: identifier-ish body with NO internal whitespace, immediately closed by `>`
#: with no gap. Matched as ONE word token instead of two REDIRECT_OPS
#: (`<` ... `>` ...), which otherwise treats the placeholder as an input
#: redirect and then treats the very next word — often a required flag, e.g.
#: `--max-time <cap> --model x` — as the operand of a phantom output
#: redirect, silently dropping it from the argument list. Genuine redirects
#: in this codebase's fixtures and real invocations always carry a space
#: (`< /dev/null`) or are single-sided (`> --strict-config`); none pair a
#: bare `<` with an immediately-closing `>` around a single bare word, so
#: this narrow pattern does not narrow real redirect detection — see the
#: exhaustive repo grep recorded in the PR description.
#:
#: The match ALONE is not sufficient: `claude -p prompt <in>--model fake` is
#: two GENUINE chained redirects (`<in`, then `>--model` immediately glued on
#: with no gap) that happens to fit this shape, and would misread as a
#: placeholder followed by a bare `--model` flag — hiding a `--model` that
#: was never actually passed (it became a redirect target). A real doc
#: placeholder is always its own token: whitespace or end-of-line on both
#: sides. The caller additionally requires whitespace or end-of-string
#: immediately after the closing `>` before treating a match as a
#: placeholder; see the boundary check at the call site.
PLACEHOLDER_RE = re.compile(r"<[A-Za-z0-9_][A-Za-z0-9_.\-]*>")

#: Operators after which a new command begins. Every OTHER operator (`>`, `>>`,
#: `<`, and the backtick) ends any command position instead of opening one.
#:
#: THE BACKTICK IS DELIBERATELY NOT HERE, and it is the one interesting
#: omission. In shell a backtick opens a command substitution, so `codex exec`
#: inside one is genuinely in command position. But inside a fenced block in
#: this repository a backtick is almost always MARKDOWN INLINE CODE quoting an
#: example — the kickoff-prompt blocks chart-wave and session-handoff emit are
#: prose in a fence, and they quote the prescribed `codex exec ...` form
#: mid-sentence. Treating those as invocations would red the lane on prose, in a
#: checker that has no exemption mechanism to escape with. Legacy backtick
#: substitution is therefore a documented miss; `$(...)` is detected normally.
COMMAND_BOUNDARY_OPS = frozenset({";", ";;", "|", "||", "&", "&&", "(", ")", "{", "}", "$("})

#: Commands that are transparent prefixes — the next word is still a command.
#: `npx` is here because `npx codex exec ...` / `npx claude -p ...` run the
#: named tool as a child process; the escape was that `npx` was an opaque
#: base name the walk gave up on, so the whole invocation was never seen.
#: `npx` is NOT in DASHDASH_RUNNERS below — unlike `op run ... --`, npx's own
#: leading flags (`--yes`, `--`, ...) are skipped inline right here in the
#: walk (see NPX_LEADING_FLAG below), because the DASHDASH_RUNNERS path only
#: engages once a word has already fallen through to `current_base = base`,
#: which a TRANSPARENT_PREFIXES word never does — an `npx` entry there would
#: be unreachable dead configuration.
TRANSPARENT_PREFIXES = frozenset(
    {"env", "nohup", "exec", "command", "builtin", "sudo", "doas", "time", "setsid", "then",
     "do", "else", "elif", "!", "eval", "npx"}
)

#: Any token starting with `-` immediately after `npx` is npx's OWN option
#: (`--yes`, `-y`, `--package=x`, or a bare `--`), not the wrapped command —
#: real npx invocations never resolve a package name starting with `-`. Skip
#: as many as appear before looking for the wrapped tool.
NPX_LEADING_FLAG_RE = re.compile(r"^-")

#: `npm help exec` (npx is `npm exec`'s alias): these carry their value as a
#: SEPARATE next token — `-p foo` / `--package foo` / `-c cmd` / `--call cmd`
#: / `-w name` / `--workspace name` — not just `--package=foo`, which is
#: already one whole token and needs no extra skip. A review
#: demonstrated `npx -p foo codex exec ...`: without
#: this, the leading-flag skip consumes `-p` and then misreads `foo` (the
#: option's VALUE, not a flag) as the wrapped tool, and `codex exec` is
#: never looked at.
NPX_VALUE_FLAGS = frozenset({"-p", "--package", "-c", "--call", "-w", "--workspace"})

#: Runners whose `--` introduces the real command (`op run ... -- claude -p`).
DASHDASH_RUNNERS = frozenset(
    {"op", "env", "xargs", "sudo", "doas", "timeout", "flock", "nohup", "stdbuf", "systemd-run", "script"}
)

#: The rule, as reported. These are the source of truth for the labels: the
#: checks below name them and the self-test builds its expectations from them,
#: so they cannot drift into being decorative.
CODEX_REQUIRED = ("--strict-config", "-m/--model", "-c model_reasoning_effort=")
CLAUDE_REQUIRED = ("--model",)
#: `omp -p` / `grok -p` — the second-harness lanes. Same presence-only rule as codex/claude; only the flag
#: spelling differs (OMP takes the long `--model`, Grok Build CLI takes `-m`).
OMP_REQUIRED = ("--model",)
GROK_REQUIRED = ("-m",)
CODEX_STRICT, CODEX_MODEL, CODEX_EFFORT = CODEX_REQUIRED
(CLAUDE_MODEL,) = CLAUDE_REQUIRED
(OMP_MODEL,) = OMP_REQUIRED
(GROK_MODEL,) = GROK_REQUIRED


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Token:
    kind: str      # "word" | "op"
    text: str      # unquoted for words, literal for ops
    pos: int       # offset into the logical line
    quoted: bool = False  # the word carried a quoted span in the source


@dataclass(frozen=True)
class Invocation:
    path: str
    line: int          # physical line the command name sits on
    tool: str          # "codex exec" | "claude -p" | "omp -p" | "grok -p"
    text: str          # the logical line, whitespace-collapsed, for the report
    missing: tuple[str, ...]
    skipped: bool = False  # args come from an array/"$@" — not judgeable

    @property
    def ok(self) -> bool:
        return self.skipped or not self.missing


@dataclass
class ScanResult:
    invocations: list[Invocation] = field(default_factory=list)
    md_files: int = 0
    sh_files: int = 0
    blocks: int = 0

    @property
    def judged(self) -> list[Invocation]:
        return [i for i in self.invocations if not i.skipped]

    @property
    def skipped(self) -> list[Invocation]:
        return [i for i in self.invocations if i.skipped]

    @property
    def violations(self) -> list[Invocation]:
        return [i for i in self.invocations if not i.skipped and not i.ok]

    def counts_by_tool(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for inv in self.judged:
            out[inv.tool] = out.get(inv.tool, 0) + 1
        return out


# --------------------------------------------------------------------------
# Markdown → shell blocks
# --------------------------------------------------------------------------


def markdown_blocks(text: str) -> Iterator[list[tuple[int, str]]]:
    """Yield each eligible fenced block as a list of (physical line no, line)."""
    open_fence: str | None = None
    eligible = False
    block: list[tuple[int, str]] = []

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = BLOCKQUOTE_RE.sub("", raw) if raw.lstrip().startswith(">") else raw
        m = FENCE_RE.match(line)
        if open_fence is not None:
            if (
                m
                and m.group("fence")[0] == open_fence[0]
                and len(m.group("fence")) >= len(open_fence)
                and not m.group("info").strip()
            ):
                if eligible and block:
                    yield block
                open_fence, eligible, block = None, False, []
                continue
            if eligible and not TABLE_ROW_RE.match(line) and not PIPE_ROW_RE.search(line):
                block.append((lineno, PROMPT_RE.sub("", line)))
            continue
        if m:
            open_fence = m.group("fence")
            info = m.group("info").strip().lstrip("{").rstrip("}")
            first = info.split()[0].lower() if info.split() else ""
            eligible = first in SHELL_INFO_STRINGS
            block = []

    if open_fence is not None and eligible and block:
        # An unterminated fence still gets scanned rather than silently dropped.
        yield block


# --------------------------------------------------------------------------
# Physical lines → logical lines
# --------------------------------------------------------------------------


def _open_state(text: str) -> tuple[bool, bool, bool]:
    """Return (in_single_quote, in_double_quote, ends_with_continuation)."""
    i, n = 0, len(text)
    sq = dq = False
    cont = False
    while i < n:
        c = text[i]
        if sq:
            if c == "'":
                sq = False
            i += 1
            continue
        if dq:
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if c == "\\" and i + 1 == n:
                cont = True
                i += 1
                continue
            if c == '"':
                dq = False
            i += 1
            continue
        if c == "\\":
            if i + 1 < n:
                i += 2
            else:
                cont = True
                i += 1
            continue
        if c == "#" and (i == 0 or text[i - 1] in " \t\n;|&("):
            nl = text.find("\n", i)
            if nl == -1:
                break
            i = nl
            continue
        if c == "'":
            sq = True
        elif c == '"':
            dq = True
        i += 1
    if sq or dq:
        cont = False
    return sq, dq, cont


def logical_lines(block: Sequence[tuple[int, str]]) -> Iterator[tuple[str, list[tuple[int, int]]]]:
    """Assemble physical lines into logical ones.

    Yields (logical text, offset map), where the offset map is a list of
    (offset in the logical text, physical line number) in ascending order.
    Heredoc bodies are consumed and never yielded.
    """
    idx = 0
    n = len(block)
    while idx < n:
        cur = ""
        omap: list[tuple[int, int]] = []
        cont = False
        while idx < n:
            lineno, text = block[idx]
            idx += 1
            if not cur:
                omap.append((0, lineno))
                cur = text
            else:
                if cont:
                    cur = cur[:-1]
                    sep = " "
                else:
                    sep = "\n"
                omap.append((len(cur) + len(sep), lineno))
                cur = cur + sep + text
            sq, dq, cont = _open_state(cur)
            if not (sq or dq or cont):
                break
        if not cur.strip():
            continue
        yield cur, omap
        for delim in _heredoc_delimiters(cur):
            while idx < n:
                lineno, text = block[idx]
                idx += 1
                if text.strip() == delim:
                    break


def _heredoc_delimiters(logical: str) -> list[str]:
    """Delimiters opened by this logical line (`<<EOF`, `<<-'EOF'`; not `<<<`)."""
    out: list[str] = []
    toks = tokenize(logical)
    for i, tok in enumerate(toks):
        if tok.kind == "op" and tok.text in ("<<", "<<-") and i + 1 < len(toks):
            nxt = toks[i + 1]
            if nxt.kind == "word":
                m = HEREDOC_DELIM_RE.match(nxt.text.strip())
                if m:
                    out.append(m.group(1))
    return out


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------


def tokenize(text: str) -> list[Token]:
    """Quote-aware tokenizer. Words carry their unquoted value; a comment ends
    the token stream."""
    toks: list[Token] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\n":
            i += 1
            continue
        if c == "#" and (i == 0 or text[i - 1] in " \t\n;|&("):
            nl = text.find("\n", i)
            if nl == -1:
                break
            i = nl
            continue
        if text.startswith("<<<", i):
            toks.append(Token("op", "<<<", i))
            i += 3
            continue
        if text.startswith("<<-", i):
            toks.append(Token("op", "<<-", i))
            i += 3
            continue
        two = text[i : i + 2]
        if two in ("&&", "||", ";;", ">>", "<<", "$("):
            toks.append(Token("op", two, i))
            i += 2
            continue
        if c == "<":
            m = PLACEHOLDER_RE.match(text, i)
            # Boundary-gated: `<in>--model` is NOT a placeholder — the next
            # char after `>` must be whitespace or end-of-string, or this is
            # two genuine glued redirects (`<in`, `>--model`) and must fall
            # through to the normal op-by-op path below so `--model` is
            # correctly excluded as a redirect operand, not read as a flag.
            if m and (m.end() == n or text[m.end()] in " \t\n"):
                toks.append(Token("word", m.group(0), i))
                i = m.end()
                continue
        if c in ";|&()<>`{}":
            toks.append(Token("op", c, i))
            i += 1
            continue
        start = i
        buf: list[str] = []
        quoted = False
        while i < n:
            c = text[i]
            if c in " \t\n" or c in ";|&()<>`":
                break
            if c in "{}" and not buf:
                break
            if c == "'":
                quoted = True
                i += 1
                while i < n and text[i] != "'":
                    buf.append(text[i])
                    i += 1
                i += 1
                continue
            if c == '"':
                quoted = True
                i += 1
                while i < n and text[i] != '"':
                    if text[i] == "\\" and i + 1 < n:
                        buf.append(text[i + 1])
                        i += 2
                        continue
                    buf.append(text[i])
                    i += 1
                i += 1
                continue
            if c == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            buf.append(c)
            i += 1
        toks.append(Token("word", "".join(buf), start, quoted))
    return toks


# --------------------------------------------------------------------------
# Command-position walk
# --------------------------------------------------------------------------


def _args_until_boundary(toks: Sequence[Token], start: int) -> list[Token]:
    """The command's own arguments — redirect OPERANDS excluded.

    `codex exec "review" > --strict-config > --model=banana` pins nothing: those
    are filenames. Counting them as flags was a real false negative, and the
    cheapest one to hit by accident.
    """
    out: list[Token] = []
    j = start
    while j < len(toks):
        t = toks[j]
        if t.kind == "op" and t.text in COMMAND_BOUNDARY_OPS:
            break
        if t.kind == "op" and t.text in REDIRECT_OPS:
            j += 1
            if j < len(toks) and toks[j].kind == "word":
                j += 1  # the operand is a filename, not an argument
            continue
        out.append(t)
        j += 1
    return out


def _flag_with_argument(args: Sequence[Token], names: Sequence[str]) -> bool:
    """True when one of `names` is present AND carries a non-empty argument.

    Presence-only on the VALUE — `-m banana` passes. What is checked is that an
    argument exists at all, in either the separated (`-m X`) or attached
    (`--model=X`) form.
    """
    for i, tok in enumerate(args):
        if tok.kind != "word":
            continue
        for name in names:
            if tok.text == name:
                nxt = args[i + 1] if i + 1 < len(args) else None
                if nxt is not None and nxt.kind == "word" and nxt.text and not nxt.text.startswith("-"):
                    return True
            elif tok.text.startswith(name + "=") and len(tok.text) > len(name) + 1:
                return True
    return False


def _has_effort_config(args: Sequence[Token]) -> bool:
    """True for `-c model_reasoning_effort=<non-empty>` in any spelling."""
    key = "model_reasoning_effort="
    for i, tok in enumerate(args):
        if tok.kind != "word":
            continue
        if tok.text in ("-c", "--config"):
            nxt = args[i + 1] if i + 1 < len(args) else None
            if nxt is not None and nxt.kind == "word" and nxt.text.startswith(key) and len(nxt.text) > len(key):
                return True
        for prefix in ("-c", "--config="):
            if tok.text.startswith(prefix):
                rest = tok.text[len(prefix) :]
                if rest.startswith(key) and len(rest) > len(key):
                    return True
    return False


def _looks_like_a_command(args: Sequence[Token]) -> bool:
    """True when `codex exec`'s arguments look like an invocation rather than a
    sentence — at least one flag or one quoted span.

    This is the second half of "inline prose is out of scope by construction".
    The first half is the fence + command-position rule, and it is not enough on
    its own: a fenced block can hold PROSE, which is exactly what the kickoff
    prompts chart-wave and session-handoff emit, and a semicolon in an English
    sentence ("... trust grants; codex exec as a free second reviewer on each
    brief") is a command separator to any shell grammar. Every real invocation
    carries a prompt or a flag; that sentence carries neither.

    `claude` does not need this test — the rule only applies to `claude` that
    already carries `-p`/`--print`, which is itself a flag.

    The cost is a documented miss: `codex exec review.md`, with no flag and no
    quoting, is not detected. Under-detection is the direction this checker
    errs in on purpose, since it ships with no exemption mechanism.
    """
    return any(t.kind == "word" and (t.text.startswith("-") or t.quoted) for t in args)


def _missing_for(tool: str, args: Sequence[Token]) -> tuple[str, ...]:
    if tool == "codex exec":
        missing = []
        if not any(t.kind == "word" and t.text == "--strict-config" for t in args):
            missing.append(CODEX_STRICT)
        if not _flag_with_argument(args, ("-m", "--model")):
            missing.append(CODEX_MODEL)
        if not _has_effort_config(args):
            missing.append(CODEX_EFFORT)
        return tuple(missing)
    if tool == "grok -p":
        if not _flag_with_argument(args, ("-m",)):
            return (GROK_MODEL,)
        return ()
    # "claude -p" and "omp -p" both require --model, presence-only.
    if not _flag_with_argument(args, ("--model",)):
        return (OMP_MODEL if tool == "omp -p" else CLAUDE_MODEL,)
    return ()


def _lineno_for(offset: int, omap: Sequence[tuple[int, int]]) -> int:
    lineno = omap[0][1]
    for off, ln in omap:
        if off <= offset:
            lineno = ln
        else:
            break
    return lineno


def scan_logical_line(
    path: str, logical: str, omap: Sequence[tuple[int, int]]
) -> list[Invocation]:
    """Find every invocation in ONE logical line. Per-invocation by construction:
    each command position is judged on its own arguments."""
    toks = tokenize(logical)
    found: list[Invocation] = []
    at_cmd = True
    current_base = ""
    i = 0
    while i < len(toks):
        tok = toks[i]
        if tok.kind == "op":
            at_cmd = tok.text in COMMAND_BOUNDARY_OPS
            current_base = ""
            i += 1
            continue
        if not at_cmd:
            if tok.text == "--" and current_base in DASHDASH_RUNNERS:
                at_cmd = True
                current_base = ""
            i += 1
            continue
        word = tok.text
        if ASSIGNMENT_RE.match(word):
            i += 1
            continue
        base = os.path.basename(word)
        if base in TRANSPARENT_PREFIXES:
            i += 1
            if base == "npx":
                # `npx -- codex exec ...` / `npx --yes codex exec ...`: skip
                # npx's own leading options so the wrapped tool is still the
                # very next word examined, however many precede it. Without
                # this, `--`/`--yes` themselves would fall through to
                # `current_base`, at_cmd would flip False, and the wrapped
                # tool would never be looked at (at_cmd only flips back True
                # on a command-boundary op, which none of these are).
                while i < len(toks) and toks[i].kind == "word" and NPX_LEADING_FLAG_RE.match(toks[i].text):
                    flag_text = toks[i].text
                    i += 1
                    # `-p foo` / `--package foo` / `-c cmd` / `--call cmd` /
                    # `-w name` / `--workspace name`: the value is a SEPARATE
                    # token and must be skipped too, or it gets misread as
                    # the wrapped tool. The attached `--package=foo` form
                    # needs no extra skip — it's already one whole token, and
                    # `flag_text` (the exact bare flag) won't match it.
                    if flag_text in NPX_VALUE_FLAGS and i < len(toks) and toks[i].kind == "word":
                        i += 1
            continue
        args = _args_until_boundary(toks, i + 1)
        tool = ""
        rest: Sequence[Token] = ()
        # Case-folded ONLY for the tool-name compares below — a shell binary
        # invoked as `CODEX exec ...` (case-insensitive filesystem, a typo, an
        # aliased wrapper) is still `codex exec` to this lint. TRANSPARENT_PREFIXES
        # / DASHDASH_RUNNERS above stay exact-case: real prefix commands
        # (`env`, `sudo`, ...) are not known to vary in case in this codebase,
        # and folding them was out of this fix's scope.
        base_cf = base.lower()
        if (
            base_cf == "codex"
            and args
            and args[0].kind == "word"
            and args[0].text == "exec"
            and _looks_like_a_command(args[1:])
        ):
            tool, rest = "codex exec", args[1:]
        elif base_cf == "claude" and any(
            a.kind == "word" and (a.text in ("-p", "--print") or a.text.startswith("--print="))
            for a in args
        ):
            tool, rest = "claude -p", args
        elif base_cf == "omp" and any(a.kind == "word" and a.text == "-p" for a in args):
            tool, rest = "omp -p", args
        elif base_cf == "grok" and any(a.kind == "word" and a.text == "-p" for a in args):
            tool, rest = "grok -p", args
        if tool:
            # An invocation whose arguments are expanded from an array or "$@"
            # may well be pinned inside that array; it is recorded and counted,
            # but never judged. See ARRAY_EXPANSION_RE.
            hidden = any(
                t.kind == "word" and ARRAY_EXPANSION_RE.search(t.text) for t in rest
            )
            found.append(
                Invocation(
                    path=path,
                    line=_lineno_for(tok.pos, omap),
                    tool=tool,
                    text=" ".join(logical.split()),
                    missing=() if hidden else _missing_for(tool, rest),
                    skipped=hidden,
                )
            )
        current_base = base
        at_cmd = False
        i += 1
    return found


# --------------------------------------------------------------------------
# File / tree scanning
# --------------------------------------------------------------------------


def scan_file(path: Path, display: str | None = None) -> tuple[list[Invocation], int]:
    """Return (invocations, number of blocks scanned) for one file."""
    name = display if display is not None else str(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".md":
        blocks = list(markdown_blocks(text))
    elif path.suffix == ".sh":
        blocks = [list(enumerate(text.splitlines(), start=1))]
    else:
        return [], 0
    out: list[Invocation] = []
    for block in blocks:
        for logical, omap in logical_lines(block):
            out.extend(scan_logical_line(name, logical, omap))
    return out, len(blocks)


def scan_paths(roots: Iterable[Path], base: Path | None = None) -> ScanResult:
    result = ScanResult()
    seen: set[Path] = set()
    files: list[Path] = []
    for root in roots:
        if root.is_file():
            files.append(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not Path(dirpath, d).is_symlink())
            for fname in sorted(filenames):
                fpath = Path(dirpath, fname)
                if fpath.is_symlink():
                    continue  # symlinks are not followed (ratified scope)
                if fpath.suffix in (".md", ".sh"):
                    files.append(fpath)
    for fpath in files:
        resolved = fpath.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        display = str(fpath)
        if base is not None:
            try:
                display = str(fpath.relative_to(base))
            except ValueError:
                pass
        invs, blocks = scan_file(fpath, display)
        result.invocations.extend(invs)
        result.blocks += blocks
        if fpath.suffix == ".md":
            result.md_files += 1
        else:
            result.sh_files += 1
    result.invocations.sort(key=lambda i: (i.path, i.line, i.tool))
    return result


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def format_report(result: ScanResult) -> str:
    lines: list[str] = []
    by_tool = result.counts_by_tool()
    tools = ", ".join(f"{n} {t}" for t, n in sorted(by_tool.items())) or "none"
    lines.append(
        f"scanned {result.md_files} markdown file(s) + {result.sh_files} shell script(s), "
        f"{result.blocks} shell block(s)"
    )
    lines.append(f"checked {len(result.judged)} invocation(s): {tools}")
    if result.skipped:
        lines.append(
            f"skipped {len(result.skipped)} invocation(s) whose arguments expand from an "
            'array or "$@" — the pins may be in there and are not visible from here'
        )
    for inv in result.invocations:
        if inv.skipped:
            mark, detail = "skip", 'not judged: array/"$@" expansion'
        elif inv.ok:
            mark, detail = "ok  ", "pinned"
        else:
            mark, detail = "RED ", "missing " + ", ".join(inv.missing)
        lines.append(f"  {mark} {inv.path}:{inv.line}  {inv.tool}  [{detail}]")
    if result.violations:
        lines.append("")
        lines.append(f"{len(result.violations)} unpinned invocation(s):")
        for inv in result.violations:
            snippet = inv.text if len(inv.text) <= 140 else inv.text[:137] + "..."
            lines.append(f"  {inv.path}:{inv.line}: {inv.tool} missing {', '.join(inv.missing)}")
            lines.append(f"      {snippet}")
        lines.append("")
        lines.append(
            "Every `codex exec` needs --strict-config AND -m/--model AND "
            "-c model_reasoning_effort=<tier>; every `claude -p` needs --model; "
            "every `omp -p` needs --model; every `grok -p` needs -m. "
            "There is no exemption mechanism: fix the invocation. "
            "See <standards>/model-routing.md."
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", default=["skills", "integrations", "jobs"], help="files or directories to scan")
    parser.add_argument(
        "--require-invocations",
        action="store_true",
        help="fail when the scan examined zero invocations (a scanner that found nothing)",
    )
    parser.add_argument("--base", default=None, help="report paths relative to this directory")
    args = parser.parse_args(argv)

    raw_roots = [Path(p) for p in (args.paths or ["skills", "integrations", "jobs"])]
    roots = [r for r in raw_roots if r.exists() or r != Path("jobs")]
    missing = [str(r) for r in roots if not r.exists()]
    if missing:
        print(f"effort-pin lint: no such path: {', '.join(missing)}", file=sys.stderr)
        return 2
    roots = [r for r in roots if r.exists()]
    base = Path(args.base) if args.base else None
    result = scan_paths(roots, base=base)
    print("effort-pin lint (mechanizes model-routing.md's explicit-pin binding)")
    print(format_report(result))
    if result.violations:
        return 1
    if args.require_invocations and not result.judged:
        print(
            "\neffort-pin lint: examined ZERO invocations. A green verdict here would "
            "mean the scanner found nothing to check, not that the tree is clean.",
            file=sys.stderr,
        )
        return 1
    print("\neffort-pin lint: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
