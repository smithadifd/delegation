#!/usr/bin/env python3
"""Check PR text for public optics before a PR is marked ready.

PR text should read cleanly to an outside reader in every repository, private
or public. This check scans the PR body, every commit message on the PR, and
the PR comments written by the authenticated `gh` user, line by line, against
two pattern sets:

* a small built-in generic set (quotes, loop internals, home paths, personal
  context) that carries no private data and always applies; and
* an optional configurable list in the shared five-field TSV format, whose
  `pr` and `both` rows apply in addition to the built-ins.

The list is found from `--patterns FILE`, else `$PUBLIC_OPTICS_PATTERNS`,
else `<harness root>/scripts/public-optics-patterns.tsv`, with the harness
root resolved by `skills/_lib/harness_root.py` the same way the orchestrate
skill resolves it. When none of those sources is configured the built-ins
still run, a WARN line says so, and the check exits 3 (partial). When a source
is configured but its list is missing, unreadable or malformed, the check
refuses with exit 2.

Home paths (`path` rows, built-in and listed alike) inside fenced code blocks
and inline code spans of the body and comments are not flagged, so a code
sample may show one. Every other category is scanned everywhere, code
included. Commit messages are plain text and are scanned whole. The
required attribution lines are exempt by their exact shape: the
`Claude-Session:` and `Co-Authored-By:` commit trailers, and a body or comment
line that is only a `https://claude.ai/code/session_...` URL or the
`Generated with [Claude Code](...)` line.

A commit subject (the first line of a commit message) may end in one
parenthesised ticket id, the title convention ledger rows carry:
`fix(ledger): ... (SL44)`, `(LSH2-H1)`, `(CDA1c)`. That single trailing
suffix (one to four capital letters, one to four digits, then optionally
`-H<digit>` or one lowercase letter) is blanked before the subject is matched.
The same id anywhere else (earlier in the subject, in the commit body, the PR
body or a comment) is scanned as before.

Exit codes:
  0  no hit in the body or commits (`clean`, or `WARN` lines for comment hits)
  1  a hit in the PR body or a commit message
  2  usage, pattern-list or `gh` error (never reported as clean)
  3  no hit in the body or commits, but no pattern list is configured

CLI:
  check-pr-optics.py --repo OWNER/NAME --pr N [--gh PATH] [--patterns FILE]
  check-pr-optics.py --body FILE [--commits FILE] [--comments FILE] [--patterns FILE]

In the offline form, a commits or comments file holds entries separated by a
line that is exactly `---`; entries are labelled by their 1-based position.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLKIT_ROOT = HERE.parent
LIB_DIR = TOOLKIT_ROOT / "skills" / "_lib"
ORCHESTRATE_CONFIG = TOOLKIT_ROOT / "skills" / "orchestrate" / "config.json"
LIST_RELATIVE = Path("scripts") / "public-optics-patterns.tsv"
ENV_VAR = "PUBLIC_OPTICS_PATTERNS"

SCOPES = ("files", "pr", "both")
CATEGORIES = ("quote", "internals", "path", "host", "personal", "vocabulary", "model")
FLAGS = ("i", "-")
APPLIES = ("pr", "both")

EXIT_CLEAN = 0
EXIT_HIT = 1
EXIT_ERROR = 2
EXIT_PARTIAL = 3

# Generic built-in rows, in the shared list format (scope, category, flags,
# regex, hint). They carry no names, hosts or other private data; a
# configured list adds the specific ones.
BUILTIN_ROWS = "\n".join(
    "\t".join(row)
    for row in (
        ("pr", "quote", "i", "(^|[^A-Za-z0-9_])typed:",
         "state the decision in your own words instead of quoting what was typed"),
        ("pr", "quote", "i", "[A-Za-z]['’]s words",
         "paraphrase the decision instead of quoting someone's words"),
        ("pr", "quote", "-", "^ *ORIGIN:",
         "drop the origin line; state the decision and its reason"),
        ("pr", "quote", "-",
         "(^|[^A-Za-z0-9_])[A-Z][a-z]+ (said|typed|wrote|elected)[ ,:]*[\"“][^\"”]+[\"”]",
         "paraphrase the decision; a person may be named but not quoted"),
        ("pr", "internals", "i", "(^|[^A-Za-z0-9_])DIRECTOR-[0-9]+",
         "drop the coordinator id; describe the decision itself"),
        ("pr", "internals", "i", "(^|[^A-Za-z0-9_])granted by([^A-Za-z0-9_]|$)",
         "state the grant neutrally: Review round grant: <round> - owner standing grant <date>; scope: <scope>"),
        ("pr", "internals", "-", "session_[A-Za-z0-9]{10,}",
         "drop the session id"),
        ("pr", "internals", "-",
         "(^|[^A-Za-z0-9_-])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}([^A-Za-z0-9_-]|$)",
         "drop the internal id"),
        ("pr", "path", "-", "/Users/[A-Za-z0-9._-]+/",
         "use a repository-relative path"),
        ("pr", "path", "-", "/home/[A-Za-z0-9._-]+/",
         "use a repository-relative path"),
        ("pr", "path", "-", "(^|[^A-Za-z0-9_.~/-])~/",
         "use a repository-relative path"),
        ("pr", "personal", "i",
         "(^|[^A-Za-z0-9_])(bought|purchased|paid for) (a|an|the|my|our|another) ",
         "leave purchases out of PR text; state the technical reason"),
        ("pr", "personal", "i",
         "(^|[^A-Za-z0-9_])(billing (cycle|date|period)|subscription (renewal|renews)|credit card|card on file|(upgraded|downgraded) (to |my |our )?(the )?[A-Za-z]+ (plan|subscription))",
         "leave plans and billing out of PR text; state the technical reason"),
        ("pr", "personal", "i",
         "(^|[^A-Za-z0-9_])(my|his|her|our) (wife|husband|kids?|children|son|daughter|mom|dad|mother|father|baby)([^A-Za-z0-9_]|$)",
         "leave family out of PR text"),
        ("pr", "personal", "i",
         "(^|[^A-Za-z0-9_])(going to bed|went to bed|off to bed|on vacation|on holiday|out of office|day off|back from (vacation|holiday|leave))([^A-Za-z0-9_]|$)",
         "leave schedules out of PR text"),
        ("pr", "personal", "i",
         "(^|[^A-Za-z0-9_])((feeling|felt|was|been|got) (sick|ill|unwell)|(doctor|dentist|hospital|medical) appointment|(my|his|her) (surgery|medication|illness|health))([^A-Za-z0-9_]|$)",
         "leave health out of PR text"),
        ("pr", "personal", "i",
         "(^|[^A-Za-z0-9_])((running|ran|run) (low|out) (on|of) (quota|credits|tokens|budget|usage)|(quota|usage|budget) (is |was )?(tight|anxiety|worr(y|ies))|(worried|worry|worries) about (the |my |our )?(quota|usage|credits|budget|bill))",
         "leave quota and budget worries out of PR text"),
    )
)

FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")

# Only a home path may sit inside a code sample. Rows of every other category
# are matched against the whole line, inside fenced blocks and code spans too.
CODE_EXEMPT_CATEGORIES = ("path",)

# Required attribution lines are never hits. They are exempt by their exact
# line shape, so the same text anywhere else in a line is still scanned.
COMMIT_EXEMPT = (
    re.compile(r"^Claude-Session: https://claude\.ai/code/session_[A-Za-z0-9]+ *$"),
    re.compile(
        r"^Co-Authored-By: Claude( (Opus|Sonnet|Haiku|Fable) [0-9]+(\.[0-9]+)?)?"
        r" <noreply@anthropic\.com> *$"
    ),
)
MARKDOWN_EXEMPT = (
    re.compile(r"^ *https://claude\.ai/code/session_[A-Za-z0-9]+ *$"),
    re.compile(
        r"^ *(\U0001F916 )?Generated with \[Claude Code\]\(https://claude\.(com|ai)/claude-code\) *$"
    ),
)


# The single trailing ticket id a commit subject may carry; see the module
# docstring. Anchored at the end of the line and preceded by a space.
SUBJECT_TICKET_SUFFIX = re.compile(r" \([A-Z]{1,4}[0-9]{1,4}(?:-H[0-9]|[a-z])?\) *$")


def blank_subject_ticket_suffix(line: str) -> str:
    """Blank a commit subject's one trailing ticket id; leave the rest as is."""
    match = SUBJECT_TICKET_SUFFIX.search(line)
    if match is None:
        return line
    return line[: match.start()] + " " * (match.end() - match.start())


class OpticsError(Exception):
    """A usage, pattern-list or gh failure: the check exits 2."""


@dataclass(frozen=True)
class Rule:
    category: str
    pattern: re.Pattern[str]
    hint: str


@dataclass(frozen=True)
class Hit:
    source: str
    line: int
    category: str
    matched: str
    hint: str

    def render(self) -> str:
        return f"{self.source}:{self.line}: {self.category}: {self.matched} -> {self.hint}"


def parse_rows(text: str, origin: str) -> list[Rule]:
    """Parse the shared list format; return the rules that apply to PR text."""
    rules: list[Rule] = []
    for lineno, raw in enumerate(text.split("\n"), 1):
        line = raw[:-1] if raw.endswith("\r") else raw
        if not line.strip() or line.startswith("#"):
            continue

        def bad(reason: str) -> OpticsError:
            return OpticsError(f"malformed pattern list {origin}:{lineno}: {reason}")

        fields = line.split("\t")
        if len(fields) != 5:
            raise bad(f"expected 5 TAB-separated fields, found {len(fields)}")
        scope, category, flags, regex, hint = fields
        if scope not in SCOPES:
            raise bad(f"unknown scope {scope!r}")
        if category not in CATEGORIES:
            raise bad(f"unknown category {category!r}")
        if flags not in FLAGS:
            raise bad(f"unknown flags {flags!r}")
        if not regex:
            raise bad("empty regex")
        try:
            pattern = re.compile(regex, re.IGNORECASE if flags == "i" else 0)
        except re.error as exc:
            raise bad(f"regex does not compile: {exc}") from exc
        if not hint:
            raise bad("empty hint")
        if hint == "-" and scope != "files":
            raise bad("hint '-' is allowed only on files-only rows")
        if scope in APPLIES:
            rules.append(Rule(category, pattern, hint))
    return rules


def _load_lib(name: str):
    path = LIB_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"check_pr_optics_{name}", path)
    if spec is None or spec.loader is None:
        raise OpticsError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _harness_root() -> Path | None:
    """Return the harness root from the orchestrate settings, or None when unset."""
    resolver = _load_lib("harness_root")
    overrides = _load_lib("overrides")
    try:
        defaults = json.loads(ORCHESTRATE_CONFIG.read_text(encoding="utf-8"))
        config = overrides.load_skill_overrides("orchestrate", defaults)
    except (OSError, ValueError) as exc:
        raise OpticsError(f"cannot read the harness-root settings: {exc}") from exc
    try:
        return Path(resolver.resolve(config).root)
    except resolver.HarnessRootAbsent:
        return None


def resolve_list(cli_path: str | None) -> tuple[Path | None, str]:
    """Return (list path or None, description of the source)."""
    if cli_path is not None:
        if not cli_path:
            raise OpticsError("--patterns needs a file path")
        return Path(cli_path), "--patterns"
    env_path = os.environ.get(ENV_VAR)
    if env_path:
        return Path(env_path), f"${ENV_VAR}"
    root = _harness_root()
    if root is None:
        return None, f"no --patterns, ${ENV_VAR} unset, no harness root configured"
    return root / LIST_RELATIVE, "harness root"


def load_list(path: Path, source: str) -> list[Rule]:
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        raise OpticsError(f"pattern list missing: {path} (from {source})") from exc
    except OSError as exc:
        raise OpticsError(
            f"pattern list unreadable: {path} (from {source}): {exc.strerror or exc}"
        ) from exc
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise OpticsError(f"pattern list is not UTF-8: {path}: {exc}") from exc
    return parse_rows(text, str(path))


def _split_lines(text: str) -> list[str]:
    return [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]


def strip_code_spans(line: str) -> str:
    """Blank out inline code spans; unmatched backticks stay literal."""
    out: list[str] = []
    i = 0
    size = len(line)
    while i < size:
        char = line[i]
        if char == "\\" and i + 1 < size:
            out.append(line[i:i + 2])
            i += 2
            continue
        if char != "`":
            out.append(char)
            i += 1
            continue
        run_end = i
        while run_end < size and line[run_end] == "`":
            run_end += 1
        run = run_end - i
        close = -1
        k = run_end
        while k < size:
            if line[k] != "`":
                k += 1
                continue
            m = k
            while m < size and line[m] == "`":
                m += 1
            if m - k == run:
                close = k
                break
            k = m
        if close < 0:
            out.append(line[i:run_end])
            i = run_end
            continue
        out.append(" " * (close + run - i))
        i = close + run
    return "".join(out)


def markdown_lines(text: str) -> list[tuple[int, str, str]]:
    """Every line as (line number, whole line, text outside code).

    The text outside code is the line with inline code spans blanked, or empty
    for a line of a fenced code block (fence lines included). A fence that
    never closes is not treated as a fence, so its lines count as prose.
    """
    lines = _split_lines(text)
    result: list[tuple[int, str, str]] = []
    i = 0
    while i < len(lines):
        opened = FENCE_OPEN.match(lines[i])
        if opened and not (opened.group(1)[0] == "`" and "`" in opened.group(2)):
            marker = opened.group(1)
            closer = re.compile(
                r"^ {0,3}" + re.escape(marker[0]) + "{" + str(len(marker)) + r",} *$"
            )
            close = next(
                (j for j in range(i + 1, len(lines)) if closer.match(lines[j])), None
            )
            if close is not None:
                result.extend((j + 1, lines[j], "") for j in range(i, close + 1))
                i = close + 1
                continue
        result.append((i + 1, lines[i], strip_code_spans(lines[i])))
        i += 1
    return result


def scan(source: str, text: str, markdown: bool, rules: list[Rule]) -> list[Hit]:
    if markdown:
        lines = markdown_lines(text)
        exempt = MARKDOWN_EXEMPT
    else:
        lines = [(lineno, line, line) for lineno, line in enumerate(_split_lines(text), 1)]
        exempt = COMMIT_EXEMPT
    hits: list[Hit] = []
    for lineno, line, prose in lines:
        if any(shape.match(line) for shape in exempt):
            continue
        if not markdown and lineno == 1:
            line = prose = blank_subject_ticket_suffix(line)
        for rule in rules:
            target = prose if rule.category in CODE_EXEMPT_CATEGORIES else line
            for match in rule.pattern.finditer(target):
                matched = match.group(0).strip()
                if matched:
                    hits.append(Hit(source, lineno, rule.category, matched, rule.hint))
    return hits


def _gh_json(gh: str, args: list[str]) -> object:
    env = dict(os.environ, NO_COLOR="1", GH_PROMPT_DISABLED="1")
    label = "gh " + " ".join(args)
    try:
        proc = subprocess.run(
            [gh, *args], capture_output=True, text=True, encoding="utf-8", env=env
        )
    except (OSError, ValueError) as exc:
        raise OpticsError(f"{label} could not run: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise OpticsError(f"{label} failed (exit {proc.returncode}): {detail}")
    try:
        return json.loads(proc.stdout)
    except ValueError as exc:
        raise OpticsError(f"{label} returned unparseable JSON") from exc


def _gh_items(gh: str, path: str) -> list[dict]:
    pages = _gh_json(gh, ["api", "--paginate", "--slurp", path])
    if not isinstance(pages, list):
        raise OpticsError(f"gh api {path} returned an unexpected shape")
    items: list[dict] = []
    for page in pages:
        if not isinstance(page, list) or not all(isinstance(item, dict) for item in page):
            raise OpticsError(f"gh api {path} returned an unexpected shape")
        items.extend(page)
    return items


def _text_field(value: object, label: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise OpticsError(f"{label} is not text")
    return value


def collect_live(gh: str, repo: str, pr: str) -> tuple[str, list[tuple[str, str]], list[tuple[str, str]]]:
    view = _gh_json(gh, ["pr", "view", pr, "--repo", repo, "--json", "body"])
    if not isinstance(view, dict) or "body" not in view:
        raise OpticsError("gh pr view returned no body field")
    body = _text_field(view["body"], "PR body")

    commits: list[tuple[str, str]] = []
    for item in _gh_items(gh, f"repos/{repo}/pulls/{pr}/commits"):
        sha = item.get("sha")
        commit = item.get("commit")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{7,64}", sha):
            raise OpticsError("gh api commits returned an entry without a commit sha")
        if not isinstance(commit, dict):
            raise OpticsError(f"gh api commits returned no message for {sha[:7]}")
        commits.append((f"commit {sha[:7]}", _text_field(commit.get("message"), f"commit {sha[:7]} message")))

    user = _gh_json(gh, ["api", "user"])
    login = user.get("login") if isinstance(user, dict) else None
    if not isinstance(login, str) or not login:
        raise OpticsError("gh api user returned no login")

    comments: list[tuple[str, str]] = []
    for path in (f"repos/{repo}/issues/{pr}/comments", f"repos/{repo}/pulls/{pr}/comments"):
        for item in _gh_items(gh, path):
            author = item.get("user")
            author_login = author.get("login") if isinstance(author, dict) else None
            if not isinstance(author_login, str) or author_login.casefold() != login.casefold():
                continue
            comment_id = item.get("id")
            if not isinstance(comment_id, int) or isinstance(comment_id, bool):
                raise OpticsError(f"gh api {path} returned a comment without an id")
            comments.append((f"comment {comment_id}", _text_field(item.get("body"), f"comment {comment_id} body")))
    return body, commits, comments


def _read_file(path: str, label: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise OpticsError(f"cannot read {label} file {path}: {exc}") from exc


def split_entries(text: str) -> list[str]:
    entries: list[list[str]] = [[]]
    for line in _split_lines(text):
        if line == "---":
            entries.append([])
        else:
            entries[-1].append(line)
    return ["\n".join(entry) for entry in entries]


def collect_offline(args: argparse.Namespace) -> tuple[str, list[tuple[str, str]], list[tuple[str, str]]]:
    body = _read_file(args.body, "--body")
    commits: list[tuple[str, str]] = []
    comments: list[tuple[str, str]] = []
    if args.commits:
        for index, entry in enumerate(split_entries(_read_file(args.commits, "--commits")), 1):
            if entry.strip():
                commits.append((f"commit {index}", entry))
    if args.comments:
        for index, entry in enumerate(split_entries(_read_file(args.comments, "--comments")), 1):
            if entry.strip():
                comments.append((f"comment {index}", entry))
    return body, commits, comments


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check a PR body, commit messages and own comments for public optics."
    )
    parser.add_argument("--repo", help="OWNER/NAME (live form)")
    parser.add_argument("--pr", help="pull request number (live form)")
    parser.add_argument("--gh", default="gh", help="gh executable (default: gh on PATH)")
    parser.add_argument("--body", help="PR body file (offline form)")
    parser.add_argument("--commits", help="commit messages file, entries separated by a --- line")
    parser.add_argument("--comments", help="comments file, entries separated by a --- line")
    parser.add_argument("--patterns", help="pattern list file (shared five-field TSV)")
    return parser


def run(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    live = args.repo is not None or args.pr is not None
    offline = args.body is not None or args.commits is not None or args.comments is not None
    if live == offline:
        raise OpticsError("give either --repo and --pr, or --body [--commits] [--comments]")
    if live:
        if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
            raise OpticsError("--repo must be OWNER/NAME")
        if not args.pr or not re.fullmatch(r"[1-9][0-9]*", args.pr):
            raise OpticsError("--pr must be a pull request number")
    elif args.body is None:
        raise OpticsError("the offline form needs --body")

    rules = parse_rows(BUILTIN_ROWS, "built-in")
    list_path, source = resolve_list(args.patterns)
    partial = list_path is None
    if list_path is not None:
        rules.extend(load_list(list_path, source))

    if live:
        body, commits, comments = collect_live(args.gh, args.repo, args.pr)
    else:
        body, commits, comments = collect_offline(args)

    failing = scan("body", body, True, rules)
    for label, message in commits:
        failing.extend(scan(label, message, False, rules))
    warning: list[Hit] = []
    for label, text in comments:
        warning.extend(scan(label, text, True, rules))

    if partial:
        line = f"WARN: no public-optics pattern list ({source}); generic categories only"
        print(line, file=sys.stderr)
        print(line)
    for hit in failing:
        print(hit.render())
    for hit in warning:
        print("WARN " + hit.render())
    if failing:
        print(f"refuse: {len(failing)} public-optics hit(s) in the PR body or commit messages")
        return EXIT_HIT
    if partial:
        print("partial")
        return EXIT_PARTIAL
    if not warning:
        print("clean")
    return EXIT_CLEAN


def main(argv: list[str] | None = None) -> int:
    try:
        return run(argv)
    except OpticsError as exc:
        print(f"check-pr-optics: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
