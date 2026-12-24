"""The close scripts read the wave SoT by section, never the file end to end.

The close seat and its sweep subagent page the SoT through
`skills/_lib/sot_rows.py section` (see SKILL.md and the merge-sweep seat card).
This lint holds the close scripts to the same rule: a close script that opens the
SoT whole (`read_text`, `read_bytes`, `readlines`, `open`, `read_sot_markdown`, or a
shell `cat`/`sed`/`grep`/`head`/`tail` over it) fails here, naming `file:line`.
The bounded readers in `sot_rows.py` (`read_queue_section`, `session_heading_line`,
the `section` / `grep` commands) are not reads of the whole file and are not flagged.

The check is static and name-based: a read counts as a read of the SoT when its
receiver or arguments mention a `sot` / `sot_path` / `wave-current` name, or a name
assigned from one (within the same function). It cannot follow a SoT path handed
through an unrelated parameter name, so a new close script that names its SoT
argument something else is covered by review, not by this test.

Two limits are closed on purpose. Each allowlisted whole read carries the number of reads
it permits, so a second read in an allowed function is reported, not hidden by the first.
A shell command held in a variable (`command = ["cat", str(sot_path)]`, then
`subprocess.run(command)`) is read as every literal assigned to that name earlier in the
same function, and the call is a finding when any one of them is a whole-file reader (a
reader in one branch is not hidden by a different literal in another). A same-module helper
that passes a parameter to a shell call (`def execute(command): subprocess.run(command)`) is
classified at each call site that binds a literal to that parameter, positionally or by
keyword; the finding names the helper call. One level of helper, same module only.

Grammar. The lint is a tripwire for accidental whole-file SoT reads in session-handoff code,
not a sound dataflow analysis. Shell reads are in grammar when:

  (a) a subprocess call (`run`, `call`, `check_output`, `Popen`, ...) has a command operand,
      meaning positional argument 0 or the `args=` keyword and nothing else, that is a literal
      list or string, or a name bound by an assignment anywhere in the same function. That
      includes an assignment later in an enclosing `for` / `while` body, which flows back on
      the next iteration; or
  (b) a call to a module-level helper function of the same module that passes the SoT path
      straight into such a command operand as a bare parameter.

Known limits (out of grammar: the lint is not required to catch these, and review covers
them): methods and nested functions used as helpers, helpers in another module, and `env=` /
`cwd=` and every other ancillary keyword (a dict holding "cat" and the SoT path is not a
command). A `bash -c` string or an alias of the SoT parameter inside a helper body is also
outside the stated grammar, but it is reported today (the helper parameter is seeded from its
caller) and a regression test keeps it reported: the lint must never stop catching what it
once caught.

A streaming reader (`iter_text_lines`) fails closed: a call to it is bounded ONLY in these two
forms, and every other use is reported (a materialization of the whole file is the default
reading, not a list to extend):

  (a) it is the iterable expression of a `for` / `async for` statement; or
  (b) it is the sole generator source of a generator expression that is itself directly the
      iterable of a `for` statement.

So a list, set or dict comprehension, a generator expression handed to a call, any call argument
(whatever the callee: `join`, `list`, `map`, `dict(enumerate(...))`, a custom method), a starred
display, a `return`, and an assignment to a name are all findings. A justified exception goes in
the allowlist with its reason, like any other whole read.
"""
from __future__ import annotations

import ast
import re
import textwrap
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
HANDOFF = ROOT / "skills" / "session-handoff"

SOT_IDENT = re.compile(
    r"^_*(?:sot(?:_(?:path|file|name|md|arg))?|wave_current(?:_path)?)$", re.IGNORECASE
)
SOT_LITERAL = re.compile(r"wave[-_]current", re.IGNORECASE)
READ_METHODS = {"read_text", "read_bytes", "readlines", "readline", "open"}
READ_FUNCS = {"open", "read_sot_markdown", "read_sot"}
SHELL_CALLS = {"run", "check_output", "check_call", "call", "Popen", "getoutput", "system", "popen"}
SHELL_READERS = {"cat", "sed", "grep", "egrep", "rg", "head", "tail", "awk", "less", "more"}
# Parts of a SoT path that name a neighbour or a fact, not the file: `sot.parent / "x"` is a sibling.
DERIVED_ATTRS = {"parent", "parents", "stem", "name", "suffix", "suffixes"}
DERIVED_CALLS = {"with_name", "with_stem", "with_suffix", "joinpath", "relative_to", "exists", "is_file", "stat", "samefile"}
# Calls that return a bounded slice; their result is not the whole file.
BOUNDED_READERS = {"read_queue_section", "session_heading_line", "iter_text_lines"}
# Readers that yield the file lazily: bounded only in the two streaming forms (module docstring).
STREAMING_READERS = {"iter_text_lines"}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    scope: str
    callee: str
    source: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.path, self.scope, self.callee)

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.callee} reads the SoT whole in {self.scope}: {self.source}"


def _last_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _dotted(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return f"{_dotted(func.value)}.{func.attr}"
    return ""


def _mentions_sot(node: ast.AST, tainted: set[str], *, commands: bool = False) -> bool:
    """Whether an expression names the SoT: an identifier, a tainted alias or a path literal.

    A literal with whitespace is shell command text; it counts only when ``commands`` is set
    (the shell check), so prose such as a CLI description never taints a variable.
    """
    pending = [node]
    while pending:
        child = pending.pop()
        if _derives_something_else(child):
            continue
        if isinstance(child, ast.Name) and (child.id in tainted or SOT_IDENT.match(child.id)):
            return True
        if isinstance(child, ast.Attribute) and SOT_IDENT.match(child.attr):
            return True
        if (
            isinstance(child, ast.Constant)
            and isinstance(child.value, str)
            and SOT_LITERAL.search(child.value)
            and (commands or not re.search(r"\s", child.value))
        ):
            return True
        if isinstance(child, ast.arg) and SOT_IDENT.match(child.arg):
            return True
        pending.extend(ast.iter_child_nodes(child))
    return False


def _derives_something_else(node: ast.AST) -> bool:
    """A value taken from the SoT's path that is not the file: its directory, stem, a sibling, a flag."""
    if isinstance(node, ast.Attribute):
        return node.attr in DERIVED_ATTRS
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in DERIVED_CALLS
    )


def _strings(node: ast.AST) -> list[str]:
    return [
        child.value
        for child in ast.walk(node)
        if isinstance(child, ast.Constant) and isinstance(child.value, str)
    ]


def _own_nodes(scope: ast.AST) -> list[ast.AST]:
    """The scope's nodes, not descending into nested functions, lambdas or classes."""
    nodes: list[ast.AST] = []
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        nodes.append(node)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(node))
    return nodes


def _taint(scope: ast.AST, inherited: set[str], seeds: frozenset[str] | set[str] = frozenset()) -> set[str]:
    """Names assigned, directly or through earlier assignments, from a SoT expression.

    Only the scope's own statements count, so a helper's alias never taints another function.
    ``seeds`` are parameters a caller in the same module passes a SoT expression to.
    """
    tainted = set(inherited) | set(seeds)
    arguments = getattr(scope, "args", None)
    if arguments is not None:
        for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
            if SOT_IDENT.match(arg.arg):
                tainted.add(arg.arg)
    assigns = [
        node
        for node in _own_nodes(scope)
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and getattr(node, "value", None) is not None
    ]
    changed = True
    while changed:
        changed = False
        for node in assigns:
            value = node.value
            while isinstance(value, (ast.Subscript, ast.Attribute)):
                value = value.value
            if isinstance(value, ast.Call) and _last_name(value.func) in BOUNDED_READERS:
                continue
            value = node.value
            if not _mentions_sot(value, tainted):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for name in ast.walk(target):
                    if isinstance(name, ast.Name) and name.id not in tainted:
                        tainted.add(name.id)
                        changed = True
    return tainted


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _function_taints(tree: ast.Module) -> dict[int, set[str]]:
    """Per-function tainted names, following a SoT argument into a same-module helper's parameter.

    A helper that takes the SoT under a generic name (`path`) is still a SoT reader when its
    caller passes it the SoT, so call sites seed the parameter they bind. One module at a time:
    a SoT handed to another module's function is covered by that module's own scan.
    """
    helpers = {node.name: node for node in tree.body if isinstance(node, _FUNCTIONS)}
    seeds: dict[int, set[str]] = {id(node): set() for node in ast.walk(tree) if isinstance(node, _FUNCTIONS)}
    while True:
        taints: dict[int, set[str]] = {}
        grew = False

        def flow(call: ast.Call, tainted: set[str]) -> bool:
            helper = helpers.get(call.func.id) if isinstance(call.func, ast.Name) else None
            if helper is None:
                return False
            names = [arg.arg for arg in [*helper.args.posonlyargs, *helper.args.args, *helper.args.kwonlyargs]]
            bound = [(names[i], arg) for i, arg in enumerate(call.args) if i < len(names)]
            bound += [(kw.arg, kw.value) for kw in call.keywords if kw.arg in names]
            added = False
            for name, expression in bound:
                if name not in seeds[id(helper)] and _mentions_sot(expression, tainted):
                    seeds[id(helper)].add(name)
                    added = True
            return added

        def solve(node: ast.AST, inherited: set[str]) -> None:
            nonlocal grew
            for child in ast.iter_child_nodes(node):
                if isinstance(child, _FUNCTIONS):
                    taint = _taint(child, inherited, seeds[id(child)])
                    taints[id(child)] = taint
                    for inner in _own_nodes(child):
                        if isinstance(inner, ast.Call):
                            grew = flow(inner, taint) or grew
                    solve(child, taint)
                else:
                    solve(child, inherited)

        module_taint = _taint(tree, set())
        taints[id(tree)] = module_taint
        for inner in _own_nodes(tree):
            if isinstance(inner, ast.Call):
                grew = flow(inner, module_taint) or grew
        solve(tree, module_taint)
        if not grew:
            return taints


_Held = tuple[tuple[int, int], tuple[int, int], str, ast.expr, tuple[int, ...]]


def _annotate_loops(node: ast.AST, loops: tuple[int, ...] = ()) -> None:
    """Tag every node with the ids of the for / while bodies that enclose it within its own function."""
    node._loops = loops  # type: ignore[attr-defined]
    inherited: tuple[int, ...] = () if isinstance(node, (*_FUNCTIONS, ast.Lambda, ast.ClassDef)) else loops
    body = {id(stmt) for stmt in node.body} if isinstance(node, (ast.For, ast.AsyncFor, ast.While)) else set()
    for child in ast.iter_child_nodes(node):
        _annotate_loops(child, (*inherited, id(node)) if id(child) in body else inherited)


def _loops_of(node: ast.AST) -> tuple[int, ...]:
    return getattr(node, "_loops", ())


def _command_operands(call: ast.Call) -> list[ast.expr]:
    """The command operand of a subprocess-style call: positional argument 0 or `args=`, nothing else."""
    operands = list(call.args[:1])
    operands += [keyword.value for keyword in call.keywords if keyword.arg == "args"]
    return [operand for operand in operands if not isinstance(operand, ast.Starred)]


def _is_command_literal(node: ast.expr) -> bool:
    return isinstance(node, (ast.List, ast.Tuple, ast.JoinedStr)) or (
        isinstance(node, ast.Constant) and isinstance(node.value, str)
    )


def _held_commands(owner: ast.AST) -> list[_Held]:
    """List, tuple and string literals the scope assigns to a plain name: (end, start, name, value)."""
    held: list[_Held] = []
    for node in _own_nodes(owner):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        if not _is_command_literal(node.value):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                held.append(
                    (
                        (node.end_lineno, node.end_col_offset),
                        (node.lineno, node.col_offset),
                        target.id,
                        node.value,
                        _loops_of(node),
                    )
                )
    return held


def _resolve_held(operand: ast.expr, call: ast.Call, held: Sequence[_Held]) -> list[ast.expr]:
    """Every literal assigned to a Name operand before this call in source order, or inside a loop around it.

    An assignment later in a loop body that also holds the call reaches the call on the next iteration.
    """
    if not isinstance(operand, ast.Name):
        return []
    around = set(_loops_of(call))
    return [
        entry[3]
        for entry in held
        if entry[2] == operand.id
        and (entry[0] <= (call.lineno, call.col_offset) or around.intersection(entry[4]))
    ]


def _command_variants(operands: Sequence[ast.expr], call: ast.Call, held: Sequence[_Held]) -> list[list[ast.expr]]:
    """The operand list as written, then once per literal a Name operand may hold, in the Name's place.

    Each variant is judged alone, so a reader in one branch and the SoT in another do not combine,
    and the Name's own taint (it may be assigned from the SoT in another branch) does not leak in.
    """
    variants = [list(operands)]
    for index, operand in enumerate(operands):
        for literal in _resolve_held(operand, call, held):
            variants.append([*operands[:index], literal, *operands[index + 1 :]])
    return variants


def _shell_label(shell_operands: Sequence[ast.expr], tainted: set[str]) -> str | None:
    """The label of a shell command that reads the SoT whole, or None."""
    if not any(_mentions_sot(operand, tainted, commands=True) for operand in shell_operands):
        return None
    words = {
        word
        for text in (s for operand in shell_operands for s in _strings(operand))
        for word in re.split(r"[\s|;&()]+", text)
    }
    if words & SHELL_READERS and not any("sot_rows" in s for operand in shell_operands for s in _strings(operand)):
        return "shell:" + "/".join(sorted(words & SHELL_READERS))
    return None


_Helpers = dict[str, tuple[list[str], set[str]]]


def _shell_helpers(tree: ast.Module) -> _Helpers:
    """Module-level functions that hand a parameter to a shell call's command operand.

    name -> (positional names, those parameters). Methods and nested functions are not indexed, so
    one that shares a module helper's name cannot hide it.
    """
    helpers: _Helpers = {}
    for func in tree.body:
        if not isinstance(func, _FUNCTIONS):
            continue
        positional = [arg.arg for arg in [*func.args.posonlyargs, *func.args.args]]
        parameters = {*positional, *(arg.arg for arg in func.args.kwonlyargs)}
        shelled = {
            operand.id
            for node in _own_nodes(func)
            if isinstance(node, ast.Call) and _last_name(node.func) in SHELL_CALLS
            for operand in _command_operands(node)
            if isinstance(operand, ast.Name) and operand.id in parameters
        }
        if shelled:
            helpers[func.name] = (positional, shelled)
    return helpers


def _helper_label(call: ast.Call, tainted: set[str], held: Sequence[_Held], helpers: _Helpers) -> str | None:
    """A call to a same-module shell helper, classified as the shell call its bound command would make."""
    if not isinstance(call.func, ast.Name) or call.func.id not in helpers:
        return None
    positional, shelled = helpers[call.func.id]
    bound = [(positional[i], arg) for i, arg in enumerate(call.args) if i < len(positional)]
    bound += [(keyword.arg, keyword.value) for keyword in call.keywords if keyword.arg is not None]
    for name, expression in bound:
        if name not in shelled:
            continue
        for variant in _command_variants([expression], call, held):
            label = _shell_label(variant, tainted)
            if label is not None:
                return label
    return None


def _classify(
    call: ast.Call, tainted: set[str], held: Sequence[_Held] = (), helpers: _Helpers | None = None
) -> str | None:
    """The label of a whole-file read of the SoT, or None when the call is not one."""
    last = _last_name(call.func)
    if last is None:
        return None
    operands = [*call.args, *(keyword.value for keyword in call.keywords)]
    if isinstance(call.func, ast.Attribute) and last in READ_METHODS:
        if _mentions_sot(call.func.value, tainted):
            return last
    if (last in READ_FUNCS or _dotted(call.func).startswith("fileinput.")) and any(
        _mentions_sot(operand, tainted) for operand in operands
    ):
        return last
    if last in SHELL_CALLS:
        for variant in _command_variants(_command_operands(call), call, held):
            label = _shell_label(variant, tainted)
            if label is not None:
                return label
    return _helper_label(call, tainted, held, helpers or {})


def _annotate_parents(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            child._parent = node  # type: ignore[attr-defined]


def _is_streamed(call: ast.Call) -> bool:
    """Whether a streaming reader call is consumed in one of the two bounded forms.

    (a) the iterable of a `for` / `async for`; (b) the sole generator source of a generator
    expression that is directly the iterable of a `for`. Anything else is not bounded.
    """
    parent = getattr(call, "_parent", None)
    if isinstance(parent, (ast.For, ast.AsyncFor)):
        return parent.iter is call
    if isinstance(parent, ast.comprehension) and parent.iter is call:
        genexp = getattr(parent, "_parent", None)
        if isinstance(genexp, ast.GeneratorExp) and len(genexp.generators) == 1:
            outer = getattr(genexp, "_parent", None)
            return isinstance(outer, (ast.For, ast.AsyncFor)) and outer.iter is genexp
    return False


def scan_source(source: str, rel: str) -> list[Finding]:
    tree = ast.parse(source)
    lines = source.splitlines()
    findings: list[Finding] = []
    _annotate_loops(tree)
    _annotate_parents(tree)
    taints = _function_taints(tree)
    helpers = _shell_helpers(tree)

    def visit(node: ast.AST, scope: list[str], tainted: set[str], held: list[_Held]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = scope + [child.name]
                inner_taint = tainted if isinstance(child, ast.ClassDef) else taints[id(child)]
                visit(child, inner, inner_taint, _held_commands(child))
                continue
            if isinstance(child, ast.Call):
                label = _classify(child, tainted, held, helpers)
                if label is None and _last_name(child.func) in STREAMING_READERS:
                    operands = [*child.args, *(kw.value for kw in child.keywords)]
                    if any(_mentions_sot(op, tainted) for op in operands) and not _is_streamed(child):
                        label = "materialized:" + str(_last_name(child.func))
                if label is not None:
                    findings.append(
                        Finding(rel, child.lineno, ".".join(scope) or "<module>", label, lines[child.lineno - 1].strip())
                    )
            visit(child, scope, tainted, held)

    visit(tree, [], taints[id(tree)], _held_commands(tree))
    return sorted(findings, key=lambda f: (f.path, f.line, f.callee))


def close_scripts() -> list[Path]:
    return sorted(path for path in HANDOFF.glob("*.py") if path.is_file())


def scan_close_scripts() -> list[Finding]:
    findings: list[Finding] = []
    for path in close_scripts():
        findings.extend(scan_source(path.read_text(encoding="utf-8"), path.relative_to(ROOT).as_posix()))
    return findings


# Whole-file reads of the SoT that stay: how many reads each (path, function, callee) permits,
# and the reason a section read cannot stand in for them. A new entry, or a higher count, needs
# the same: a reason a reviewer accepts.
ALLOWED_WHOLE_READS: dict[tuple[str, str, str], tuple[int, str]] = {
    ("skills/session-handoff/delivery.py", "ensure_stamp_writable", "read_bytes"): (
        1,
        "Compares the existing final stamp for exclusive idempotent delivery, not the SoT.",
    ),
    ("skills/session-handoff/delivery.py", "_write_desktop", "read_bytes"): (
        1,
        "Compares this session's Desktop mirror before replacement, not the SoT.",
    ),
    ("skills/session-handoff/row_state_lint.py", "main", "read_bytes"): (
        1,
        "candidate registrations and merged evidence are scanned across the whole file by contract "
        "(module docstring); the bytes stay in the process and only finding lines are printed",
    ),
}


def unexpected_reads(
    findings: list[Finding], allowed: dict[tuple[str, str, str], tuple[int, str]]
) -> list[Finding]:
    """Findings no allowance covers: an unlisted key, or a read past the count its entry permits.

    The first reads of a key, in line order, use the allowance; every later one is returned.
    """
    used: Counter[tuple[str, str, str]] = Counter()
    unexpected: list[Finding] = []
    for finding in sorted(findings, key=lambda f: (f.path, f.line, f.callee)):
        permitted = allowed[finding.key][0] if finding.key in allowed else 0
        used[finding.key] += 1
        if used[finding.key] > permitted:
            unexpected.append(finding)
    return unexpected


def stale_allowances(
    findings: list[Finding], allowed: dict[tuple[str, str, str], tuple[int, str]]
) -> list[tuple[tuple[str, str, str], int, int]]:
    """Entries whose permitted count is not the count present: (key, permitted, found)."""
    found = Counter(f.key for f in findings)
    return sorted((key, count, found[key]) for key, (count, _reason) in allowed.items() if found[key] < count)


def test_close_scripts_do_not_read_the_sot_whole() -> None:
    assert close_scripts(), "no close scripts found to scan"
    unexpected = unexpected_reads(scan_close_scripts(), ALLOWED_WHOLE_READS)
    assert not unexpected, (
        "a close script reads the SoT end to end; page it with "
        "`python3 skills/_lib/sot_rows.py section <sot> ...` or a sot_rows bounded reader instead:\n"
        + "\n".join(str(f) for f in unexpected)
    )


def test_every_allowed_whole_read_is_still_present_and_has_a_reason() -> None:
    stale = stale_allowances(scan_close_scripts(), ALLOWED_WHOLE_READS)
    assert not stale, (
        "allowlist entries permit more whole-file reads than the scan finds, "
        f"lower or drop them (key, permitted, found): {stale}"
    )
    assert all(count >= 1 and len(reason.split()) >= 8 for count, reason in ALLOWED_WHOLE_READS.values())


_TWO_CLOSE_READS = (
    "def close(sot_path):\n"
    "    first = _sot_guard.read_sot_markdown(sot_path)\n"
    "    second = _sot_guard.read_sot_markdown(sot_path)\n"
    "    return first, second\n"
)
_DELIVERY = "skills/session-handoff/delivery.py"
_SYNTHETIC_CLOSE_ALLOWANCE = {
    (_DELIVERY, "close", "read_sot_markdown"): (1, "synthetic scanner input only"),
}


def test_one_read_in_an_allowed_scope_is_expected() -> None:
    findings = scan_source(_TWO_CLOSE_READS.replace("    second = _sot_guard.read_sot_markdown(sot_path)\n", ""), _DELIVERY)
    assert [f.key for f in findings] == [(_DELIVERY, "close", "read_sot_markdown")]
    assert unexpected_reads(findings, _SYNTHETIC_CLOSE_ALLOWANCE) == []


def test_a_second_whole_read_in_an_allowed_scope_is_unexpected_and_named() -> None:
    findings = scan_source(_TWO_CLOSE_READS, _DELIVERY)
    assert [f.key for f in findings] == [(_DELIVERY, "close", "read_sot_markdown")] * 2
    extra = unexpected_reads(findings, _SYNTHETIC_CLOSE_ALLOWANCE)
    assert [f.line for f in extra] == [3]
    assert str(extra[0]).startswith(f"{_DELIVERY}:3: read_sot_markdown reads the SoT whole in close")


def test_an_allowance_larger_than_the_reads_present_is_stale() -> None:
    findings = scan_source(_TWO_CLOSE_READS, _DELIVERY)
    key = (_DELIVERY, "close", "read_sot_markdown")
    allowed = {key: (3, "a reason with at least eight words in it")}
    assert unexpected_reads(findings, allowed) == []
    assert stale_allowances(findings, allowed) == [(key, 3, 2)]
    assert stale_allowances(findings, {key: (2, "a reason with at least eight words in it")}) == []
    assert stale_allowances([], allowed) == [(key, 3, 0)]


def _flagged(snippet: str) -> list[tuple[int, str]]:
    return [(f.line, f.callee) for f in scan_source(textwrap.dedent(snippet), "scratch.py")]


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        ("from pathlib import Path\ndef f(sot_path):\n    return Path(sot_path).read_text()\n", [(3, "read_text")]),
        ("def f(args):\n    return args.sot_path.read_bytes()\n", [(2, "read_bytes")]),
        ("def f(sot):\n    return sot.read_text(encoding='utf-8').splitlines()\n", [(2, "read_text")]),
        ("from pathlib import Path\ndef f(sot_path):\n    p = Path(sot_path)\n    return p.read_text()\n", [(4, "read_text")]),
        ("from pathlib import Path\ndef f(sot_path):\n    q = Path(sot_path)\n    p = q.resolve()\n    return p.readlines()\n", [(5, "readlines")]),
        ("def f(sot_path):\n    with open(sot_path) as handle:\n        return handle.read()\n", [(2, "open")]),
        ("def f(sot_path):\n    with sot_path.open() as handle:\n        return handle.read()\n", [(2, "open")]),
        ("def f(sot_path):\n    return _guard.read_sot_markdown(sot_path)\n", [(2, "read_sot_markdown")]),
        ("from pathlib import Path\ndef f():\n    return Path('roadmaps/wave-current.md').read_text()\n", [(3, "read_text")]),
        ("import subprocess\ndef f(sot_path):\n    return subprocess.run(['cat', str(sot_path)])\n", [(3, "shell:cat")]),
        ("import subprocess\ndef f(sot):\n    return subprocess.check_output(f'grep -n x {sot}', shell=True)\n", [(3, "shell:grep")]),
        ("import subprocess\ndef f():\n    return subprocess.run('sed -n 1,9p wave-current.md', shell=True)\n", [(3, "shell:sed")]),
        ("class K:\n    def m(self, sot_path):\n        return sot_path.read_text()\n", [(3, "read_text")]),
        # a command held in a variable, assigned earlier in the same function, is the direct form
        ("import subprocess\ndef f(sot_path):\n    command = ['cat', str(sot_path)]\n    return subprocess.run(command)\n", [(4, "shell:cat")]),
        ("import subprocess\ndef f(sot_path):\n    command = ('tail', '-n', '5', str(sot_path))\n    return subprocess.check_output(command)\n", [(4, "shell:tail")]),
        ("import subprocess\ndef f(sot_path):\n    command = ['cat', str(sot_path)]\n    return subprocess.run(args=command)\n", [(4, "shell:cat")]),
        ("import subprocess\ndef f():\n    command = 'sed -n 1,9p wave-current.md'\n    return subprocess.run(command, shell=True)\n", [(4, "shell:sed")]),
        ("import subprocess\ndef f(sot):\n    command = f'grep -n x {sot}'\n    return subprocess.check_output(command, shell=True)\n", [(4, "shell:grep")]),
        ("import subprocess\ndef f(sot_path):\n    command = ['ls']\n    command = ['cat', str(sot_path)]\n    return subprocess.run(command)\n", [(5, "shell:cat")]),
        # a helper that takes the SoT under a generic parameter name, positionally or by keyword
        ("def helper(path):\n    return path.read_text()\ndef main(sot_path):\n    return helper(sot_path)\n", [(2, "read_text")]),
        ("def helper(path):\n    return path.read_bytes()\ndef main(args):\n    return helper(path=args.sot_path)\n", [(2, "read_bytes")]),
    ],
)
def test_lint_flags_each_whole_read_shape(snippet: str, expected: list[tuple[int, str]]) -> None:
    assert _flagged(snippet) == expected


@pytest.mark.parametrize(
    "snippet",
    [
        # the converted reads: a bounded section, a heading line, the shared CLI
        "def f(sot_path, queue):\n    return _sot_rows.read_queue_section(sot_path, queue, boundary='queue')\n",
        "def f(sot_path, n):\n    import sot_rows\n    return sot_rows.session_heading_line(sot_path, n) or 1\n",
        "def f(sot_path, n):\n    text = _sot_rows.read_queue_section(sot_path)[1]\n    return text.splitlines()\n",
        "import subprocess\ndef f(sot_path):\n    return subprocess.run(['python3', 'skills/_lib/sot_rows.py', 'section', str(sot_path), '--queue', 'DH'])\n",
        "import subprocess\ndef f(sot_path):\n    return subprocess.run(f'python3 sot_rows.py grep {sot_path} x | head -5', shell=True)\n",
        # reads of files that are not the SoT
        "from pathlib import Path\ndef f(stamp_file):\n    return Path(stamp_file).read_text()\n",
        "import sys\ndef f():\n    return sys.stdin.read()\n",
        "def f(path):\n    with open(path) as handle:\n        return handle.read()\n",
        "from pathlib import Path\ndef f(sot_path):\n    return Path(sot_path).stat().st_mode\n",
        "from pathlib import Path\ndef f(sot_path, data):\n    Path(sot_path).write_bytes(data)\n",
        # a neighbour of the SoT, and a helper no SoT is ever passed to
        "def f(sot_path):\n    stamp = sot_path.parent / 'x.md'\n    return stamp.read_text()\n",
        "def f(sot_path):\n    return sot_path.with_suffix('.tmp').read_text()\n",
        "def helper(path):\n    return path.read_text()\ndef main(stamp_file):\n    return helper(stamp_file)\n",
        # a command held in a variable that is assigned only after the call is not that call's command
        "import subprocess\ndef f(sot_path):\n    subprocess.run(command)\n    command = ['cat', str(sot_path)]\n",
        # a name never assigned a literal stays unresolved
        "import subprocess\ndef f(sot_path, command):\n    return subprocess.run(command)\n",
        "import subprocess\ndef f(sot_path):\n    command = build(sot_path)\n    return subprocess.run(command)\n",
        # a held command that is bounded, or reads another file
        "import subprocess\ndef f(sot_path):\n    command = ['python3', 'skills/_lib/sot_rows.py', 'section', str(sot_path)]\n    return subprocess.run(command)\n",
        "import subprocess\ndef f(sot_path):\n    command = ['cat', 'notes.md']\n    return subprocess.run(command)\n",
    ],
)
def test_lint_does_not_flag_bounded_or_unrelated_reads(snippet: str) -> None:
    assert _flagged(snippet) == []


_HELPER = "import subprocess\ndef execute(command, **kw):\n    return subprocess.run(command, **kw)\n"


@pytest.mark.parametrize(
    "snippet",
    [
        # a reader in one branch is not hidden by a different literal assigned in another
        "import subprocess\ndef f(sot_path, x):\n    if x:\n        command = ['cat', str(sot_path)]\n    else:\n        command = ['ls']\n    return subprocess.run(command)\n",
        "import subprocess\ndef f(sot_path, x):\n    if x:\n        command = ['ls']\n    else:\n        command = ['cat', str(sot_path)]\n    return subprocess.run(command)\n",
        "import subprocess\ndef f(sot_path):\n    command = ['cat', str(sot_path)]\n    command = ['ls']\n    return subprocess.run(command)\n",
    ],
)
def test_a_reader_in_any_earlier_assignment_is_flagged(snippet: str) -> None:
    assert [callee for _line, callee in _flagged(snippet)] == ["shell:cat"]


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ("    return execute(['cat', str(sot_path)])\n", [(5, 'shell:cat')]),
        ("    return execute(command=['cat', str(sot_path)])\n", [(5, 'shell:cat')]),
        ("    return execute(command=['cat', str(sot_path)], shell=False)\n", [(5, 'shell:cat')]),
        ("    command = ['tail', str(sot_path)]\n    return execute(command)\n", [(6, 'shell:tail')]),
        ("    command = ['cat', str(sot_path)]\n    return execute(command=command)\n", [(6, 'shell:cat')]),
        ("    command = ['cat', str(sot_path)]\n    command = ['ls']\n    return execute(command)\n", [(7, 'shell:cat')]),
        ("    return execute(f'grep -n x {sot_path}', shell=True)\n", [(5, 'shell:grep')]),
    ],
)
def test_a_same_module_helper_that_runs_its_parameter_is_classified_at_its_call(
    call: str, expected: list[tuple[int, str]]
) -> None:
    assert _flagged(_HELPER + "def main(sot_path):\n" + call) == expected


@pytest.mark.parametrize(
    "call",
    [
        # a helper given a command that is not a whole read, or reads another file
        "    return execute(['ls'])\n",
        "    return execute(command=['ls'])\n",
        "    return execute(['ls', str(sot_path)])\n",
        "    return execute(['cat', 'notes.md'])\n",
        "    return execute(['python3', 'skills/_lib/sot_rows.py', 'section', str(sot_path)])\n",
        "    command = ['ls']\n    return execute(command)\n",
        "    command = build(sot_path)\n    return execute(command)\n",
        # a reader in one branch and the SoT in another are two commands, not one
        "    if sot_path:\n        command = ['cat', 'notes.md']\n    else:\n        command = ['ls', str(sot_path)]\n    return execute(command)\n",
        # a command assigned only after the helper call is not its command
        "    execute(command)\n    command = ['cat', str(sot_path)]\n",
        # a function that is not defined in this module is not followed
        "    return elsewhere(['cat', str(sot_path)])\n",
    ],
)
def test_a_same_module_helper_given_a_bounded_or_unrelated_command_is_not_flagged(call: str) -> None:
    assert _flagged(_HELPER + "def main(sot_path):\n" + call) == []


def test_only_the_helper_parameter_that_reaches_the_shell_call_is_classified() -> None:
    helper = "import subprocess\ndef execute(command, label):\n    return subprocess.run(command)\n"
    kept = "def main(sot_path):\n    return execute(['ls'], ['cat', str(sot_path)])\n"
    run = "def main(sot_path):\n    return execute(['cat', str(sot_path)], 'x')\n"
    assert _flagged(helper + kept) == []
    assert _flagged(helper + run) == [(5, 'shell:cat')]


def test_a_call_to_a_function_that_never_runs_its_parameter_is_not_a_shell_call() -> None:
    snippet = "def show(command):\n    return command\ndef main(sot_path):\n    return show(['cat', str(sot_path)])\n"
    assert _flagged(snippet) == []


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        ("def f(sot_path):\n    return ''.join(iter_text_lines(sot_path))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return '\\n'.join(_rows.iter_text_lines(sot_path))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return list(iter_text_lines(sot_path))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return tuple(iter_text_lines(sot_path))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return sorted(iter_text_lines(sot_path))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return set(iter_text_lines(sot_path))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return [*iter_text_lines(sot_path)]\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return ''.join(x for x in iter_text_lines(sot_path))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return [line for line in iter_text_lines(sot_path)]\n", [(2, "materialized:iter_text_lines")]),
        ("def f(p, sot_path):\n    return {l for l in iter_text_lines(sot_path)}\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return {l: 1 for l in iter_text_lines(sot_path)}\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path, obj):\n    return obj.join(iter_text_lines(sot_path))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return ''.join(map(str, iter_text_lines(sot_path)))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return dict(enumerate(iter_text_lines(sot_path)))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    print(*iter_text_lines(sot_path))\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    return next(iter_text_lines(sot_path), '')\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    stream = iter_text_lines(sot_path)\n    for line in stream:\n        print(line)\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    for n in [len(x) for x in iter_text_lines(sot_path)]:\n        print(n)\n", [(2, "materialized:iter_text_lines")]),
        ("def f(sot_path):\n    for n in (len(x) for x in iter_text_lines(sot_path) for y in 'ab'):\n        print(n)\n", [(2, "materialized:iter_text_lines")]),
        (
            "def f(sot_path):\n    lines = [x for x in iter_text_lines(sot_path)]\n    return ''.join(lines)\n",
            [(2, "materialized:iter_text_lines")],
        ),
        (
            "def f(sot_path):\n    stream = iter_text_lines(sot_path)\n    return list(stream)\n",
            [(2, "materialized:iter_text_lines")],
        ),
    ],
)
def test_a_streaming_reader_that_is_materialized_is_a_whole_read(snippet: str, expected: list[tuple[int, str]]) -> None:
    assert _flagged(snippet) == expected


@pytest.mark.parametrize(
    "snippet",
    [
        "def f(sot_path):\n    for line in iter_text_lines(sot_path):\n        print(line)\n",
        "def f(sot_path):\n    for line in _rows.iter_text_lines(sot_path):\n        print(line)\n",
        "def f(sot_path):\n    for n in (len(x) for x in iter_text_lines(sot_path)):\n        print(n)\n",
        "def f(sot_path):\n    for x in (g(l) for l in iter_text_lines(sot_path)):\n        print(x)\n",
        "async def f(sot_path):\n    async for line in iter_text_lines(sot_path):\n        print(line)\n",
        # a materialized stream of a file that is not the SoT
        "def f(stamp_file):\n    return ''.join(iter_text_lines(stamp_file))\n",
    ],
)
def test_a_streaming_reader_consumed_by_iteration_is_bounded(snippet: str) -> None:
    assert _flagged(snippet) == []


def test_finding_names_file_and_line() -> None:
    (finding,) = scan_source("def f(sot_path):\n    return sot_path.read_text()\n", "skills/session-handoff/x.py")
    assert str(finding).startswith("skills/session-handoff/x.py:2: read_text reads the SoT whole in f")


# Round 4: the lint's grammar is bounded (module docstring, "Grammar" and "Known limits").


@pytest.mark.parametrize(
    "snippet",
    [
        # only positional 0 or args= is the command; env= and cwd= are not
        "import subprocess\ndef f(sot_path):\n    return subprocess.run(['ls'], env={'cat': str(sot_path)})\n",
        "import subprocess\ndef f(sot_path):\n    return subprocess.run(['ls'], cwd=str(sot_path), env={'cat': 'x'})\n",
        # a helper that forwards an env dict holding "cat" and the SoT path is not a reader
        "import subprocess\ndef execute(command, env):\n    return subprocess.run(command, env=env)\n"
        "def main(sot_path):\n    return execute(['ls'], {'cat': str(sot_path)})\n",
        "import subprocess\ndef execute(command, env):\n    return subprocess.run(command, env=env)\n"
        "def main(sot_path):\n    return execute(['ls'], env={'cat': str(sot_path)})\n",
    ],
)
def test_only_the_command_operand_counts_not_env_or_other_keywords(snippet: str) -> None:
    assert _flagged(snippet) == []


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        # the assignment sits after the call in the text but flows back on the next iteration
        (
            "import subprocess\ndef f(sot_path, items):\n    command = ['ls']\n    for item in items:\n"
            "        subprocess.run(command)\n        command = ['cat', str(sot_path)]\n",
            [(5, "shell:cat")],
        ),
        (
            "import subprocess\ndef f(sot_path, items):\n    command = ['ls']\n    while items:\n"
            "        subprocess.run(command)\n        command = ['cat', str(sot_path)]\n",
            [(5, "shell:cat")],
        ),
        (
            "import subprocess\ndef execute(command):\n    return subprocess.run(command)\n"
            "def main(sot_path, items):\n    command = ['ls']\n    for item in items:\n"
            "        execute(command)\n        command = ['cat', str(sot_path)]\n",
            [(7, "shell:cat")],
        ),
    ],
)
def test_an_assignment_later_in_an_enclosing_loop_body_reaches_the_call(
    snippet: str, expected: list[tuple[int, str]]
) -> None:
    assert _flagged(snippet) == expected


@pytest.mark.parametrize(
    "snippet",
    [
        # a loop that does not enclose the call does not carry its assignment back to it
        "import subprocess\ndef f(sot_path, items):\n    subprocess.run(command)\n    for item in items:\n"
        "        command = ['cat', str(sot_path)]\n",
        # two separate loops: the assignment is not in a loop around the call
        "import subprocess\ndef f(sot_path, items):\n    for item in items:\n        subprocess.run(command)\n"
        "    for item in items:\n        command = ['cat', str(sot_path)]\n",
    ],
)
def test_an_assignment_in_a_loop_that_does_not_enclose_the_call_is_not_its_command(snippet: str) -> None:
    assert _flagged(snippet) == []


def test_a_method_or_nested_def_with_a_module_helpers_name_does_not_hide_it() -> None:
    shell = (
        "import subprocess\ndef execute(command):\n    return subprocess.run(command)\n"
        "class K:\n    def execute(self, other):\n        return subprocess.run(other)\n"
        "def main(sot_path):\n    return execute(['cat', str(sot_path)])\n"
    )
    assert _flagged(shell) == [(8, "shell:cat")]
    read = (
        "def helper(path):\n    return path.read_text()\n"
        "class K:\n    def helper(self, other):\n        return other\n"
        "def main(sot_path):\n    return helper(sot_path)\n"
    )
    assert _flagged(read) == [(2, "read_text")]
    nested = (
        "import subprocess\ndef execute(command):\n    return subprocess.run(command)\n"
        "def other(sot_path):\n    def execute(command):\n        return subprocess.run(command)\n    return 1\n"
        "def main(sot_path):\n    return execute(['cat', str(sot_path)])\n"
    )
    assert _flagged(nested) == [(9, "shell:cat")]


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        # Regression guard, not a promise: these helper-body forms sit outside the stated grammar
        # (module docstring, "Known limits") but the lint reported them before this round, so it
        # must keep reporting them. The helper parameter is seeded from its caller's SoT argument.
        (
            "import subprocess\ndef run_it(path):\n    command = ['bash', '-c', f'cat {path}']\n"
            "    return subprocess.run(command)\ndef main(sot_path):\n    return run_it(sot_path)\n",
            [(4, "shell:cat")],
        ),
        (
            "import subprocess\ndef run_it(path):\n    return subprocess.run(f'cat {path}', shell=True)\n"
            "def main(sot_path):\n    return run_it(sot_path)\n",
            [(3, "shell:cat")],
        ),
        (
            "import subprocess\ndef run_it(path):\n    target = path\n    return subprocess.run(['cat', target])\n"
            "def main(sot_path):\n    return run_it(sot_path)\n",
            [(4, "shell:cat")],
        ),
    ],
)
def test_bash_c_and_alias_forms_inside_a_helper_are_still_reported(
    snippet: str, expected: list[tuple[int, str]]
) -> None:
    assert _flagged(snippet) == expected
