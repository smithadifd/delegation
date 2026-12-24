#!/usr/bin/env python3
"""scripts/roll_land_required.py: the workflows roll-land waits for on a pull request, and its verdict.

usage: roll_land_required.py <owner/repo> <pr number> <head sha> <worktree>
       roll_land_required.py --revalidate <waited set JSON> <owner/repo> <pr number> <head sha> <worktree>
       roll_land_required.py --pin-identity <owner/repo> <pr number> <identity file>
       roll_land_required.py --runs-verdict <waited set JSON> <owner/repo> <pr number> <head sha> <worktree> --pinned <identity file>

roll-land requires exactly the workflows merge-pr.sh requires for the same
head and base, so it never waits for a run that a path filter keeps from
starting. This reads what merge-pr.sh reads and decides with the same code,
review_receipts.py beside this file, loaded and never re-implemented:

1. The pull request's state: `gh api graphql` with PR_STATE_QUERY, parsed by
   review_receipts.pr_state. A failed read refuses pr_view_failed. The state's
   headRefOid must be <head sha>, the head roll-land read before the flip;
   any other head refuses roll_land_required_head_moved. Its baseRefName must
   be the repository's default branch, as merge-pr.sh's state_gate requires;
   any other base refuses pr_base_not_default (a stacked pull request is
   retargeted to the default branch before roll-land flips it ready).
2. Its changed files: `gh api --jq COMPARE_FILES_JQ` on the comparison of that
   read's baseRefOid and headRefOid (review_receipts.compare_endpoint), first
   page only, as merge-pr.sh reads them. A failed read refuses
   `pr_files_unresolved: compare_unreadable`. review_receipts.compare_file_paths
   refuses a list that reaches COMPARE_FILES_CAP (compare_files_capped), one
   that does not list changedFiles files (pr_files_count_mismatch) and any
   other list it cannot read (pr_files_unresolved); a renamed file counts
   under its old and its new name.
3. The required set: review_receipts.expected_workflows over the row
   worktree's object store at <head sha>, with those paths and the base
   branch name baseRefName. A workflow file it cannot read exactly, a
   `paths-ignore` pattern outside the reader's grammar among them, refuses
   workflow_paths_unreadable. A
   worktree whose git directory git cannot name refuses
   roll_land_required_git_dir_unreadable. A selection with no workflow in
   it has no run roll-land can certify, so it refuses: in merge-pr.sh's
   words, `no workflow file at SHA`, when the head has no workflow file, and
   roll_land_no_required_workflow when every workflow file at the head is
   skipped by its trigger or its paths filter. Before the flip that refuses
   with nothing posted; after it, an empty recompute refuses the same way.
4. The READY trigger, in the first call only: the flip starts a run of a
   required workflow only when that workflow runs on the ready_for_review
   type of pull_request. Each required path, in sorted order, is read again
   at <head sha> with the loader skipped_lines uses, and its
   on.pull_request.types read (ready_trigger_types): an `on` that is an
   event name or a list of them, a null `pull_request`, or a `pull_request`
   mapping with no `types` uses GitHub's default types (opened,
   synchronize, reopened); a `types` list is read as written. The first
   required workflow whose types lack ready_for_review refuses
   roll_land_ready_not_triggered, naming it and its types: the flip would
   start no run of it, and roll-land would wait out its bound. This runs
   before anything is posted, so the pull request stays a draft. A workflow
   that cannot be read refuses workflow_paths_unreadable, never read as
   running on READY; a workflow outside the required set is not read,
   since roll-land does not wait for it. --revalidate and --runs-verdict
   do not repeat the check: they read the head roll-land flipped, and a
   head that moved refuses roll_land_required_head_moved.

On success it prints one line on stdout, the JSON list of the required
workflow paths, sorted, and one `roll-land: skipped: ...` line on stderr for
each workflow file at the head that is not required, naming why.

--revalidate makes the same three reads and the same selection again, after
the flip, and prints no skipped lines. <waited set JSON> is the list the
first call printed, the set roll-land waits on and certifies. The new set
must equal it as a sorted path list, or the call refuses
roll_land_required_set_moved, naming both sets. Only the set is compared:
inputs that moved (a new baseRefOid, a new changedFiles count) but select the
same workflows pass. A recompute that cannot be made refuses by its reader's
name, as the first call does, and never falls back to the waited set. A
<waited set JSON> that is not a JSON list of strings refuses
roll_land_required_usage, and an empty one, a set with no run to certify,
refuses roll_land_no_required_workflow once the recompute is made.

--pin-identity reads merge-pr.sh's identity query
(merge_pr_runs.DIRECT_PATH_IDENTITY_QUERY: the head branch, labels, head
repository and head OID) once, right after the flip's read-back, checks that
merge_pr_runs.identity can read it, and writes the response to <identity
file>, a new file it creates (never one that exists). It prints nothing on
success. A failed read refuses roll_land_identity_unreadable, one that
cannot be read its reason, and a file it cannot create
roll_land_identity_pin_unwritable.

--runs-verdict is roll-land's one run judgment, made at every poll of the
wait and once more after the final head read. It certifies exactly when
merge-pr.sh's direct path accepts, because it calls the same function:
scripts/merge_pr_runs.py beside this file is loaded, review_receipts.py is
loaded once through its load_reader, and that one reader is used for
everything below, so one call is one process and one judge. In order:
the --revalidate reads and set check, unchanged; `no workflow file at SHA`
when the head has no workflow file (merge-pr.sh's words); the required jobs
at the head (the reader's _required_jobs_at); the identity query read again
and merge_pr_runs.bound_identity on the pinned read and this one (one
branch, one head repository, both naming <head sha>, the head repository the
base repository); then merge_pr_runs.bound_runs_verdict, the direct path's
run judgment. Green exits 0 and prints one `<run id>TAB<workflow>` row per
required workflow: the run the verdict names for it, its id a positive
integer and its workflow name the one expected_workflows gives its path. A
required workflow whose name holds a flagged character refuses
roll_land_workflow_control_character before any row prints, and one with no
run named refuses roll_land_verdict_runs_incomplete. not_yet (a required
workflow has no bound run after READY yet, or such a run has not completed)
exits 75 and prints the verdict's reason. Anything else exits 2 with one
refusal line: a refusal of the verdict, of the reads before it, or an
exception. Text the reader writes to stderr while it judges (a superseded
run's note among it) is captured and printed again, one line per write,
through refusal_line, never raw.

Workflow paths and names are the pull request's own text. A character is
flagged (is_flagged) when its Unicode category is a control, format,
surrogate, private-use or unassigned one (any category starting with C), a
line or paragraph separator (Zl, Zp), or one str.splitlines breaks a line
on: such a character can hide or forge a roll-land line on a terminal or
in a reader that splits lines. Every workflow path at the head is checked
before any workflow file is read or parsed, and a skipped workflow's name
before its skip line is made; either one holding a flagged character
refuses roll_land_workflow_control_character and no skip line is printed.

On a refusal it prints the refusal as one line on stdout and exits 2. That
line is rendered by refusal_line: each flagged character becomes the escape
Python's ascii() gives it, and runs of whitespace fold to one space, so a
refusal raised here or inside review_receipts.py never puts a raw control
or line-break character on the operator's screen. Malformed arguments
refuse roll_land_required_usage. Any other exception (a YAML load or a
reader that cannot be loaded among them) prints one line,
`roll_land_required_failed: <type>: <text>`, through refusal_line on stdout
and exits 2, never a traceback. Every line this program prints goes through
refusal_line.

is_flagged and refusal_line are also the predicate and the renderer
roll-land.sh uses at every print boundary (its render_lines and
cleanup.log), so roll-land has one rule for what may reach the screen.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import unicodedata

PR_NUMBER = re.compile(r"[1-9][0-9]*")
HEAD = re.compile(r"[0-9a-f]{40}")
USAGE = "roll_land_required.py <owner/repo> <pr number> <head sha> <worktree>"
REVALIDATE = "--revalidate"
REVALIDATE_USAGE = (
    "roll_land_required.py --revalidate <waited set JSON> <owner/repo> <pr number> "
    "<head sha> <worktree>"
)
PIN_IDENTITY = "--pin-identity"
PIN_IDENTITY_USAGE = "roll_land_required.py --pin-identity <owner/repo> <pr number> <identity file>"
RUNS_VERDICT = "--runs-verdict"
RUNS_VERDICT_USAGE = (
    "roll_land_required.py --runs-verdict <waited set JSON> <owner/repo> <pr number> "
    "<head sha> <worktree> --pinned <identity file>"
)
# --runs-verdict's exit status when the verdict is not_yet: roll-land.sh's
# CI_PENDING_RC.
NOT_YET_RC = 75


class Refused(Exception):
    """A refusal made before the reader is loaded; args[0] is its line."""


class Answer(Exception):
    """A mode's outcome other than a refusal: (exit status, stdout lines)."""

    def __init__(self, status: int, lines: list):
        super().__init__(status, lines)
        self.status = status
        self.lines = lines


def load_reader():
    """review_receipts.py from beside this file, loaded without bytecode."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "review_receipts.py")
    spec = importlib.util.spec_from_file_location("roll_land_required_reader", path)
    if spec is None or spec.loader is None:
        raise ImportError("review_receipts.py missing: %s" % path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def load_direct_path():
    """scripts/merge_pr_runs.py from beside this file, merge-pr.sh's direct path, without bytecode."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "merge_pr_runs.py")
    spec = importlib.util.spec_from_file_location("roll_land_merge_pr_runs", path)
    if spec is None or spec.loader is None:
        raise ImportError("merge_pr_runs.py missing: %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def gh_read(argv: list):
    """One gh read: (exit status, stdout bytes, first stderr line)."""
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, check=False)
    except OSError as exc:
        return None, b"", str(exc)
    detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
    return result.returncode, result.stdout, detail[0] if detail else "no error text"


def git_dir_of(reader, worktree: str) -> str:
    """The absolute git directory of the row worktree, under the reader's git environment."""
    argv = [
        "git", "-c", "core.hooksPath=/dev/null", "-C", worktree, "rev-parse", "--absolute-git-dir",
    ]
    try:
        result = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            env=reader._proof_git_environment(),
        )
    except OSError as exc:
        reader.refuse("roll_land_required_git_dir_unreadable: git could not start: %s" % exc)
    lines = result.stdout.decode("utf-8", "replace").splitlines()
    if result.returncode != 0 or len(lines) != 1 or not os.path.isabs(lines[0]):
        reader.refuse(
            "roll_land_required_git_dir_unreadable: git rev-parse --absolute-git-dir in %s exited %d"
            % (worktree, result.returncode)
        )
    return lines[0]


def is_flagged(char: str) -> bool:
    """Whether one character could hide or forge a line of roll-land's output.

    True for a Unicode control, format, surrogate, private-use or unassigned
    character (a category starting with C: Cc, Cf, Cs, Co, Cn), a line or
    paragraph separator (Zl, Zp), and any character str.splitlines breaks a
    line on.
    """
    category = unicodedata.category(char)
    return (
        category.startswith("C")
        or category in ("Zl", "Zp")
        or len(("a" + char + "a").splitlines()) != 1
    )


def has_control_character(text: str) -> bool:
    """Whether `text` holds a flagged character (is_flagged)."""
    return any(is_flagged(char) for char in text)


def refusal_line(text: str) -> str:
    """`text` as one printable line: each flagged character as ascii() escapes it, whitespace folded."""
    escaped = "".join(ascii(char)[1:-1] if is_flagged(char) else char for char in text)
    return " ".join(escaped.split())


def refuse_flagged_workflow_paths(reader, git_dir: str, head: str) -> None:
    """Refuse when any workflow path at the head holds a flagged character.

    This runs before any workflow file is read or parsed, so a path that
    could hide or forge a line refuses by this name, never by a reader
    refusal that would quote the path.
    """
    for path in sorted(reader._workflow_paths(git_dir, head)):
        if has_control_character(path):
            reader.refuse(
                "roll_land_workflow_control_character: the workflow file %s at %s has a path "
                "that contains a control or line-break character" % (ascii(path), head)
            )


def refuse_no_required(reader, git_dir: str, head: str) -> None:
    """Refuse a selection with no required workflow: there is no run roll-land can certify.

    A head with no workflow file refuses in merge-pr.sh's words (`no workflow
    file at SHA`, as merge_pr_runs.py refuses it); any other empty selection,
    every workflow file at the head skipped by its trigger or its paths
    filter, refuses roll_land_no_required_workflow.
    """
    if reader._no_workflow_files(git_dir, head):
        reader.refuse("no workflow file at %s" % head)
    reader.refuse(
        "roll_land_no_required_workflow: merge-pr requires no workflow for this pull request "
        "at %s (every workflow file at the head is skipped by its pull_request trigger or its "
        "paths filter), so roll-land has no run to certify" % head
    )


def required_workflows(reader, git_dir: str, head: str, paths, base: str) -> dict:
    """The workflows merge-pr.sh requires for these paths and this base: {path: name}.

    This is review_receipts.expected_workflows' result, whole: roll-land and
    merge-pr.sh agree for the same head and base.
    """
    return dict(reader.expected_workflows(git_dir, head, paths, base))


def required_paths(reader, git_dir: str, head: str, paths, base: str) -> list:
    """The paths of the workflows merge-pr.sh requires for these paths and this base, sorted."""
    return sorted(required_workflows(reader, git_dir, head, paths, base))


def skipped_lines(reader, git_dir: str, head: str, base: str, required: list) -> list:
    """One stderr line per workflow file at the head that is not required, naming why.

    expected_workflows has already read every one of these files exactly, so
    the reads here repeat its reads and only choose the words: a workflow
    whose trigger runs on this pull request but whose `paths` filter matches
    none of its files is skipped by its path filter; one whose `paths-ignore`
    filter matches every one of its files is skipped by that filter; any
    other is not run by its pull_request trigger. The paths were checked before any parse
    (refuse_flagged_workflow_paths); the name comes from the pull request's
    head, so one that holds a flagged character, which could hide or forge
    a roll-land line, refuses by name and nothing is printed.
    """
    checker = None
    lines = []
    for path in sorted(reader._workflow_paths(git_dir, head)):
        if path in required:
            continue
        if checker is None:
            checker = reader._suite_inventory_checker()
        doc = checker.yaml.load(reader._blob_text(git_dir, head, path), Loader=checker._StrictUniqueKeyLoader)
        runs, patterns, ignore = reader._pull_request_filter(path, doc, base)
        title = doc.get("name")
        name = title if isinstance(title, str) and title else path
        if has_control_character(name):
            reader.refuse(
                "roll_land_workflow_control_character: the workflow file %s at %s, "
                "which merge-pr does not require, has a name that contains a control or "
                "line-break character" % (ascii(path), head)
            )
        if runs and patterns is not None:
            why = "its paths filter matches no file this pull request changes"
        elif runs and ignore is not None:
            why = "its paths-ignore filter matches every file this pull request changes"
        else:
            why = "its pull_request trigger does not run on this pull request"
        lines.append(
            "roll-land: skipped: workflow %s (%s): %s, so merge-pr does not require it and "
            "roll-land does not wait for it" % (name, path, why)
        )
    return lines


# The pull_request type the READY flip fires.
READY_FOR_REVIEW = "ready_for_review"


def ready_trigger_types(reader, path: str, doc) -> tuple:
    """(the on.pull_request types of a required workflow, whether they are GitHub's default).

    `doc` is the workflow expected_workflows has already accepted. Its single
    `on` key is `on`, or True as PyYAML loads an unquoted `on`. An `on` that
    is an event name or a list of them, a null `pull_request`, and a
    `pull_request` mapping with no `types` key all use GitHub's default types
    (reader.PULL_REQUEST_DEFAULT_TYPES). A `types` key must be a non-empty
    list of known type names and is read as written. Any other shape refuses
    workflow_paths_unreadable by the reader's _workflow_unreadable, so a
    workflow this cannot read is never taken as running on READY.
    """
    if not isinstance(doc, dict):
        reader._workflow_unreadable(path, "the workflow is not a mapping")
    keys = [key for key in doc if key == "on" or key is True]
    if len(keys) != 1:
        reader._workflow_unreadable(path, "the workflow has no single `on` key")
    on = doc[keys[0]]
    if isinstance(on, (str, list)):
        return list(reader.PULL_REQUEST_DEFAULT_TYPES), True
    if not isinstance(on, dict) or "pull_request" not in on:
        reader._workflow_unreadable(path, "`on` names no `pull_request` trigger")
    trigger = on["pull_request"]
    if trigger is None:
        return list(reader.PULL_REQUEST_DEFAULT_TYPES), True
    if not isinstance(trigger, dict):
        reader._workflow_unreadable(path, "`on.pull_request` is not a mapping")
    if "types" not in trigger:
        return list(reader.PULL_REQUEST_DEFAULT_TYPES), True
    types = trigger["types"]
    if (
        not isinstance(types, list)
        or not types
        or not all(isinstance(kind, str) and kind in reader.PULL_REQUEST_TYPES for kind in types)
    ):
        reader._workflow_unreadable(path, "`on.pull_request.types` is not a list of known type names")
    return list(types), False


def refuse_not_ready_triggered(reader, git_dir: str, head: str, required: list) -> None:
    """Refuse when a required workflow does not run on the ready_for_review type of pull_request.

    Only the required paths are read, in sorted order, at `head`, with the
    loader skipped_lines uses; the first whose types lack ready_for_review
    refuses roll_land_ready_not_triggered. A file git cannot show refuses
    workflow_paths_unreadable.
    """
    checker = None
    for path in sorted(required):
        if checker is None:
            checker = reader._suite_inventory_checker()
        text = reader._blob_text(git_dir, head, path)
        if text is None:
            reader._workflow_unreadable(path, "git cannot show it as UTF-8 text")
        doc = checker.yaml.load(text, Loader=checker._StrictUniqueKeyLoader)
        types, default = ready_trigger_types(reader, path, doc)
        if READY_FOR_REVIEW in types:
            continue
        named = ",".join(types) + (" (default)" if default else "")
        reader.refuse(
            "roll_land_ready_not_triggered: workflow %s runs on pull_request types %s, which "
            "lack ready_for_review, so the READY flip starts no run of it and roll-land would "
            "wait out its bound; add ready_for_review to its on.pull_request.types, then rerun "
            "roll-land" % (path, named)
        )


def read_required(reader, argv: list, usage: str) -> tuple:
    """(required workflow paths, git dir, head, base name, {path: name}) from live reads, or a refusal."""
    if len(argv) != 4:
        reader.refuse("roll_land_required_usage: %s" % usage)
    repo, number, head, worktree = argv
    owner, slash, name = repo.partition("/")
    if (
        not slash
        or not PR_NUMBER.fullmatch(number)
        or not HEAD.fullmatch(head)
        or not os.path.isdir(worktree)
    ):
        reader.refuse("roll_land_required_usage: %s" % usage)
    rc, state_bytes, detail = gh_read([
        "gh", "api", "graphql",
        "-f", "query=%s" % reader.PR_STATE_QUERY,
        "-f", "owner=%s" % owner,
        "-f", "name=%s" % name,
        "-F", "number=%s" % number,
    ])
    if rc != 0:
        reader.refuse("pr_view_failed: gh api graphql exited %s: %s" % (rc, detail))
    state = reader.pr_state(state_bytes)
    if state["headRefOid"] != head:
        reader.refuse(
            "roll_land_required_head_moved: the pull request's head is %s, not the head %s "
            "roll-land read before the flip" % (state["headRefOid"], head)
        )
    if state["baseRefName"] != state["default"]:
        reader.refuse(
            "pr_base_not_default: baseRefName=%s, the repository's default branch is %s; "
            "retarget the pull request to %s"
            % (state["baseRefName"], state["default"], state["default"])
        )
    endpoint = reader.compare_endpoint(state_bytes, owner, name)
    rc, files, detail = gh_read(["gh", "api", "--jq", reader.COMPARE_FILES_JQ, endpoint])
    if rc != 0:
        reader.refuse("pr_files_unresolved: compare_unreadable: gh api %s failed" % endpoint)
    paths = reader.compare_file_paths(files, state["changedFiles"])
    git_dir = git_dir_of(reader, worktree)
    refuse_flagged_workflow_paths(reader, git_dir, head)
    expected = required_workflows(reader, git_dir, head, paths, state["baseRefName"])
    if not expected:
        refuse_no_required(reader, git_dir, head)
    return sorted(expected), git_dir, head, state["baseRefName"], expected


def waited_set(reader, text: str, usage: str = REVALIDATE_USAGE) -> list:
    """The set roll-land waits on, from its JSON list of workflow paths, sorted, or a refusal."""
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if not isinstance(value, list) or not all(isinstance(path, str) for path in value):
        reader.refuse("roll_land_required_usage: %s" % usage)
    return sorted(value)


def revalidated(reader, argv: list, usage: str) -> tuple:
    """(set, git dir, head, {path: name}) recomputed from fresh reads, equal to the waited set, or a refusal."""
    if len(argv) != 6:
        reader.refuse("roll_land_required_usage: %s" % usage)
    waited = waited_set(reader, argv[1], usage)
    selected, git_dir, head, _base, expected = read_required(reader, argv[2:], usage)
    if not waited:
        reader.refuse(
            "roll_land_no_required_workflow: the set roll-land waited for is empty, so it has "
            "no run to certify; merge-pr requires %s for this pull request" % json.dumps(selected)
        )
    if selected != waited:
        reader.refuse(
            "roll_land_required_set_moved: the workflows merge-pr requires for this pull "
            "request are now %s, not the %s roll-land waited for; nothing is certified"
            % (json.dumps(selected), json.dumps(waited))
        )
    return selected, git_dir, head, expected


def identity_read(direct, repo: str, number: str) -> tuple:
    """(exit status, response bytes, first stderr line) of one direct-path identity query read."""
    owner, _slash, name = repo.partition("/")
    return gh_read([
        "gh", "api", "graphql",
        "-f", "query=%s" % direct.DIRECT_PATH_IDENTITY_QUERY,
        "-f", "owner=%s" % owner,
        "-f", "name=%s" % name,
        "-F", "number=%s" % number,
    ])


def pin_identity(argv: list) -> None:
    """--pin-identity: write one identity read to a new file, or refuse."""
    if len(argv) != 4:
        raise Refused("roll_land_required_usage: %s" % PIN_IDENTITY_USAGE)
    _mode, repo, number, pin = argv
    if "/" not in repo or not PR_NUMBER.fullmatch(number) or not pin:
        raise Refused("roll_land_required_usage: %s" % PIN_IDENTITY_USAGE)
    direct = load_direct_path()
    rc, raw, detail = identity_read(direct, repo, number)
    if rc != 0:
        raise Refused("roll_land_identity_unreadable: gh api graphql exited %s: %s" % (rc, detail))
    try:
        text = raw.decode("utf-8")
        direct.identity(text, "the pinned identity read")
    except UnicodeDecodeError:
        raise Refused("roll_land_identity_unreadable: the identity read is not UTF-8") from None
    except direct.Unchecked as stop:
        raise Refused("roll_land_identity_unreadable: %s" % stop.args[0]) from None
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        handle = os.open(pin, flags, 0o600)
        try:
            os.write(handle, raw)
        finally:
            os.close(handle)
    except OSError as error:
        raise Refused("roll_land_identity_pin_unwritable: %s: %s" % (pin, error)) from None
    raise Answer(0, [])


class CapturedStderr:
    """sys.stderr while the reader judges: each write is kept as one line, printed later."""

    def __init__(self):
        self.writes = []

    def write(self, text) -> int:
        self.writes.append(str(text))
        return len(str(text))

    def flush(self) -> None:
        pass

    def lines(self) -> list:
        """One line per write, a write's own final newline dropped; a bare newline write is none."""
        found = []
        for text in self.writes:
            if text == "\n":
                continue
            found.append(text[:-1] if text.endswith("\n") else text)
        return found


def rows_of(direct, verdict, expected: dict, head: str) -> list:
    """The (run id, workflow name) rows of a green verdict, every one checked before any prints."""
    named = {}
    for entry in verdict.runs:
        path, run_id, _name = entry
        named.setdefault(path, []).append(run_id)
    rows = []
    for path in sorted(expected):
        name = expected[path]
        if not isinstance(name, str) or not name or has_control_character(name):
            raise Refused(
                "roll_land_workflow_control_character: the workflow file %s at %s, which "
                "merge-pr requires, has a name that contains a control or line-break character"
                % (ascii(path), head)
            )
        ids = named.get(path, [])
        if len(ids) != 1 or isinstance(ids[0], bool) or not isinstance(ids[0], int) or ids[0] <= 0:
            raise Refused(
                "roll_land_verdict_runs_incomplete: the verdict names no single run with a "
                "positive id for the workflow %s that merge-pr requires; nothing is certified"
                % ascii(path)
            )
        rows.append((ids[0], name))
    return rows


def runs_verdict(argv: list) -> None:
    """--runs-verdict: merge-pr.sh's direct-path verdict on <head sha>, as roll-land asks for it."""
    if len(argv) != 8 or argv[6] != "--pinned" or not argv[7]:
        raise Refused("roll_land_required_usage: %s" % RUNS_VERDICT_USAGE)
    direct = load_direct_path()
    try:
        reader = direct.load_reader()
    except direct.Unchecked as stop:
        raise Refused(stop.args[0]) from None
    try:
        _selected, git_dir, head, expected = revalidated(reader, argv[:6], RUNS_VERDICT_USAGE)
        repo, number = argv[2], int(argv[3])
        if reader._no_workflow_files(git_dir, head):
            raise Refused("no workflow file at %s" % head)
        required_jobs = reader._required_jobs_at(git_dir, head)
    except reader.Refusal as refusal:
        raise Refused(str(refusal)) from None
    try:
        with open(argv[7], "rb") as handle:
            pinned = handle.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise Refused("roll_land_identity_unreadable: the pinned identity read: %s" % error) from None
    rc, again, detail = identity_read(direct, repo, argv[3])
    if rc != 0:
        raise Refused("roll_land_identity_unreadable: gh api graphql exited %s: %s" % (rc, detail))
    try:
        branch, head_repository = direct.bound_identity(pinned, again.decode("utf-8", "replace"), head, repo)
    except direct.Unchecked as stop:
        raise Refused(stop.args[0]) from None
    captured = CapturedStderr()
    real = sys.stderr
    sys.stderr = captured
    try:
        verdict = direct.bound_runs_verdict(
            reader, repo, number, head, branch, head_repository, required_jobs, expected
        )
    finally:
        sys.stderr = real
        for line in captured.lines():
            print(refusal_line(line), file=real)
    if verdict.state == "green":
        raise Answer(0, rows_of(direct, verdict, expected, head))
    if verdict.state == "not_yet":
        raise Answer(NOT_YET_RC, [verdict.reason])
    raise Refused(verdict.reason)


def required(reader, argv: list) -> tuple:
    """(required workflow paths, skipped lines) for the arguments, or a refusal.

    The first call selects the set, refuses roll_land_ready_not_triggered
    when a required workflow does not run on ready_for_review, and names
    each workflow it skips. A --revalidate call recomputes the set from
    fresh reads, prints no skipped lines, and refuses
    roll_land_required_set_moved unless the set equals the waited set as a
    sorted path list.
    """
    if argv[:1] == [REVALIDATE]:
        selected, _git_dir, _head, _expected = revalidated(reader, argv, REVALIDATE_USAGE)
        return selected, []
    selected, git_dir, head, base, _expected = read_required(reader, argv, USAGE)
    refuse_not_ready_triggered(reader, git_dir, head, selected)
    return selected, skipped_lines(reader, git_dir, head, base, selected)


def answered(status: int, lines: list) -> int:
    """Print each line through refusal_line; a row's fields each through it, joined by a tab."""
    for line in lines:
        if isinstance(line, tuple):
            print("\t".join(refusal_line(str(field)) for field in line))
        else:
            print(refusal_line(line))
    return status


def main(argv: list) -> int:
    try:
        if argv[:1] == [PIN_IDENTITY]:
            pin_identity(argv)
        if argv[:1] == [RUNS_VERDICT]:
            runs_verdict(argv)
        reader = load_reader()
        try:
            paths, skipped = required(reader, argv)
        except reader.Refusal as refusal:
            print(refusal_line(str(refusal)))
            return 2
    except Answer as answer:
        return answered(answer.status, answer.lines)
    except Refused as refused:
        return answered(2, [refused.args[0]])
    except Exception as error:
        # Catch-all: an uncaught exception, such as a YAML load that fails,
        # prints one rendered line and refuses, never a raw traceback; in
        # --runs-verdict it is a refusal, never green.
        print(refusal_line("roll_land_required_failed: %s: %s" % (type(error).__name__, error)))
        return 2
    for line in skipped:
        print(refusal_line(line), file=sys.stderr)
    print(json.dumps(paths))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
