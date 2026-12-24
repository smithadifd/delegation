"""Parse the `exempt`, `known-orphan` and `vendored` lines of a suite inventory.

Shared by check-suite-inventory.py (the workflow parity check) and
check-exec-proof.py (the runtime proof run-suite.sh --exec-proof calls), so
both read one grammar. Standard library only: the proof runs on hosts that
have no PyYAML.

  exempt<WS><path><WS><caller>  # reason
  known-orphan<WS><path>  # reason
  vendored<WS><path>  # reason

<path> and <caller> are normalized repo-relative POSIX paths. An exempt file is
one its caller runs internally; run-suite.sh --exec-proof <caller> proves it.
A vendored file runs in its upstream repository's CI instead of this one.
check-suite-inventory.py selects the pin by membership, never the reason,
and requires complete transfer and drift steps per pin across both inventories.
It refuses any local run. A path takes one kind at most once per inventory.
"""
import re
from collections import namedtuple

EXEMPT_LINE = re.compile(
    r"^exempt[ \t]+(\S+)[ \t]+([^\s#]\S*)[ \t]+#[ \t]*(\S.*?)[ \t]*$")
KNOWN_ORPHAN_LINE = re.compile(
    r"^known-orphan[ \t]+(\S+)[ \t]+#[ \t]*(\S.*?)[ \t]*$")
VENDORED_LINE = re.compile(
    r"^vendored[ \t]+(\S+)[ \t]+#[ \t]*(\S.*?)[ \t]*$")
LINES = {"exempt": EXEMPT_LINE, "known-orphan": KNOWN_ORPHAN_LINE,
         "vendored": VENDORED_LINE}
REL_COMPONENT = re.compile(r"[\w.+-]+")
Exemption = namedtuple("Exemption", "caller reason")
FORMS = {
    "exempt": "exempt<TAB><path><TAB><caller>  # reason",
    "known-orphan": "known-orphan<TAB><path>  # reason",
    "vendored": "vendored<TAB><path>  # reason",
}


def normalized_rel(path):
    """A nonempty repo-relative POSIX path with no `.`/`..`/empty component.

    Components are limited to word characters, `.`, `+` and `-`, so a value
    holding a quote, `$`, a space or a backslash is never a path here.
    """
    parts = path.split("/")
    return bool(path) and all(
        REL_COMPONENT.fullmatch(p) and p not in (".", "..") for p in parts)


def parse_exemptions(text):
    """Return (exempt, known, problems) parsed strictly.

    exempt maps path -> Exemption(caller, reason); known maps path -> reason.
    The problems include those of `vendored` lines (see parse_states).
    """
    exempt, known, _vendored, problems = parse_states(text)
    return exempt, known, problems


def parse_states(text):
    """Return (exempt, known, vendored, problems) parsed strictly.

    exempt maps path -> Exemption(caller, reason); known and vendored map
    path -> reason. A malformed line of any kind is BAD_EXEMPTION, and a path
    on a second line of any kind is DUPLICATE_EXEMPTION.
    """
    exempt, known, vendored, problems = {}, {}, {}, []
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        kind = stripped.split(None, 1)[0].split("#", 1)[0]
        if kind not in FORMS:
            continue
        m = LINES[kind].match(stripped)
        if not m:
            problems.append(
                f"BAD_EXEMPTION line {number}: expected `{FORMS[kind]}`, "
                f"got {stripped!r}")
            continue
        path = m.group(1)
        caller = m.group(2) if kind == "exempt" else None
        bad = [name for name, value in (("path", path), ("caller", caller))
               if value is not None and not normalized_rel(value)]
        if bad:
            problems.append(
                f"BAD_EXEMPTION line {number}: the {' and '.join(bad)} must "
                f"be a normalized repo-relative path, got {stripped!r}")
            continue
        if path in exempt or path in known or path in vendored:
            problems.append(f"DUPLICATE_EXEMPTION {path}: listed more than once")
            continue
        if kind == "exempt":
            exempt[path] = Exemption(caller, m.group(3))
        elif kind == "vendored":
            vendored[path] = m.group(2)
        else:
            known[path] = m.group(2)
    return exempt, known, vendored, problems
