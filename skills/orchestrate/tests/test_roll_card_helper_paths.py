"""Lint the ROLL and director cards' helper paths and the continuation-brief basename contract.

Both tests read the card with its JIT files (`_seat_card.corpus_from`).
Override inputs with ROLL_CARD_LINT_CARD / ROLL_CARD_LINT_LAUNCH_SEAT.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _seat_card import corpus_from  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
ROLL_CARD = ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "roll.md"
DIRECTOR_CARD = ROLL_CARD.with_name("director.md")
LAUNCH_SEAT = ROOT / "scripts" / "launch-seat.sh"

# An absolute path is read at the start or after one of these characters.
ABS_HELPER_RE = re.compile(
    r"""(?:^|[\s`"(*=])(/[^\s`]+\.(?:py|sh))(?!\.?[\w-])"""
)
# A "~/" path is read wherever it starts, whatever stands before it. The match
# is a lookahead so that every "~/" is tried, and a path stops before the next.
HOME_HELPER_RE = re.compile(
    r"""(?=(~/(?:(?!~/)[^\s`])+\.(?:py|sh))(?!\.?[\w-]))"""
)
PLACEHOLDER_PREFIX = "/abs/"
LAUNCHER_CASE_RE = re.compile(
    r'case "\$\{brief##\*/\}" in ([^)]+)\)\s*;;\s*\*\)\s*refuse '
    r'"launch_seat_continuation_brief_invalid"'
)
CARD_CONTRACT_RE = re.compile(
    r"continuation-brief basename contract is `([^`]+)`"
)


def _card_path() -> Path:
    raw = os.environ.get("ROLL_CARD_LINT_CARD")
    return Path(raw) if raw else ROLL_CARD


def _launch_seat_path() -> Path:
    raw = os.environ.get("ROLL_CARD_LINT_LAUNCH_SEAT")
    return Path(raw) if raw else LAUNCH_SEAT


def absolute_helper_paths(text: str) -> list[str]:
    seen: list[str] = []
    for path in ABS_HELPER_RE.findall(text) + HOME_HELPER_RE.findall(text):
        # Card prose may show a generic, normalised example path.
        if path.startswith(PLACEHOLDER_PREFIX) and not any(
            segment in {".", ".."} for segment in path.split("/")
        ):
            continue
        if path not in seen:
            seen.append(path)
    return seen


def test_placeholder_abs_paths_are_not_helper_paths() -> None:
    text = (
        "Probes are script files: Write at a literal absolute path, run exactly "
        "`bash /abs/x.sh > /abs/out.txt 2>&1`, Read the output.\n"
        "Real helper: /Users/nobody/missing-helper.sh\n"
        "Traversal: /abs/../Users/nobody/missing-helper.sh\n"
        "Nested traversal: /abs/./../Users/nobody/x.sh\n"
        "Current directory segment: /abs/./x.sh\n"
        "Lookalike: /absolute/missing-helper.sh\n"
        "Home form: `~/claude-toolkit/scripts/checkin.sh`\n"
        "`python3 ~/claude-toolkit/skills/_lib/sot_rows.py`\n"
    )
    paths = absolute_helper_paths(text)
    for example in ("/abs/x.sh", "/abs/out.txt"):
        assert example not in paths, f"{example} must remain an exempt example path"
    for helper in (
        "/Users/nobody/missing-helper.sh",
        "/abs/../Users/nobody/missing-helper.sh",
        "/abs/./../Users/nobody/x.sh",
        "/abs/./x.sh",
        "/absolute/missing-helper.sh",
        "~/claude-toolkit/scripts/checkin.sh",
        "~/claude-toolkit/skills/_lib/sot_rows.py",
    ):
        assert helper in paths, f"{helper} must remain subject to the helper-path lint"


# The director card writes this checkout root, for the two helpers in its
# reply-watch command.
DIRECTOR_CARD_ROOT = "~/code/claude-toolkit/"
# The home-relative checkout roots a card may write.
CHECKOUT_ROOTS = ("~/claude-toolkit/", DIRECTOR_CARD_ROOT)


def _is_under(path: Path, root: Path) -> bool:
    """True when an existing ancestor of the path is the checkout folder itself.

    The folders are compared by identity: a symlinked alias, a doubled slash, a
    ".." part or another letter case spells the same checkout differently.
    """
    for folder in path.parents:
        try:
            if folder.samefile(root):
                return True
        except OSError:  # This ancestor does not exist.
            continue
    return False


def _is_file_inside(candidate: Path, root: Path) -> bool:
    """True for a file whose resolved target lies inside the checkout."""
    return candidate.is_file() and _is_under(candidate.resolve(), root)


def _names_file_or_link(candidate: Path) -> bool:
    """True for a file or any symlink, a dangling one included."""
    return candidate.is_symlink() or candidate.is_file()


def resolve_helper(abs_path: str, root: Path = ROOT) -> Path | None:
    # A path starting "~/" resolves only when it starts with a root in
    # CHECKOUT_ROOTS and what follows that root neither starts with "/" nor
    # holds a ".." part: that rest is joined to `root` and must be a file
    # inside the checkout. There is no suffix search for it, and every other
    # "~/" path resolves to None.
    # Any other path is tried as written, then as each suffix joined to `root`,
    # longest first. The first one that names a file or a symlink decides: under
    # `root` it must be a file inside the checkout, else the path resolves to
    # None. A shorter namesake never stands in for a link that leads outside.
    # A file written outside the checkout is returned as it is.
    if abs_path.startswith("~/"):
        for checkout in CHECKOUT_ROOTS:
            if abs_path.startswith(checkout):
                rest = abs_path.removeprefix(checkout)
                if rest.startswith("/") or ".." in rest.split("/"):
                    return None
                candidate = root / rest
                return candidate if _is_file_inside(candidate, root) else None
        return None
    candidate = Path(abs_path)
    if _names_file_or_link(candidate):
        if _is_under(candidate, root):
            return candidate if _is_file_inside(candidate, root) else None
        return candidate if candidate.is_file() else None
    parts = Path(abs_path).parts
    for i in range(1, len(parts)):
        cand = root.joinpath(*parts[i:])
        if _names_file_or_link(cand):
            return cand if _is_file_inside(cand, root) else None
    return None


def test_home_relative_helper_requires_its_full_checkout_path(tmp_path: Path) -> None:
    helper = tmp_path / "scripts" / "checkin.sh"
    helper.parent.mkdir()
    helper.write_text("#!/bin/sh\n", encoding="utf-8")

    assert resolve_helper("~/claude-toolkit/scripts/checkin.sh", tmp_path) == helper
    assert resolve_helper("~/claude-toolkit/nowhere/scripts/checkin.sh", tmp_path) is None, (
        "a shorter existing suffix must not resolve a missing home-relative helper"
    )


def _checkout_with_helpers(root: Path) -> Path:
    scripts = root / "scripts"
    scripts.mkdir()
    for name in ("checkin.sh", "wait-reply.py"):
        (scripts / name).write_text("", encoding="utf-8")
    return scripts


def test_home_relative_helper_refuses_another_checkout_name(tmp_path: Path) -> None:
    scripts = _checkout_with_helpers(tmp_path)

    assert resolve_helper("~/claude-toolkit/scripts/checkin.sh", tmp_path) == (
        scripts / "checkin.sh"
    )
    assert resolve_helper("~/claude-toolkit-old/scripts/checkin.sh", tmp_path) is None
    assert resolve_helper("~/code/missing/scripts/wait-reply.py", tmp_path) is None


def test_home_relative_helper_resolves_the_listed_root(tmp_path: Path) -> None:
    scripts = _checkout_with_helpers(tmp_path)

    assert resolve_helper(DIRECTOR_CARD_ROOT + "scripts/wait-reply.py", tmp_path) == (
        scripts / "wait-reply.py"
    )
    assert (
        resolve_helper(DIRECTOR_CARD_ROOT + "missing/scripts/wait-reply.py", tmp_path)
        is None
    ), "a listed root must not fall back to a shorter existing suffix"


def test_home_relative_helper_stays_inside_the_checkout(tmp_path: Path) -> None:
    root, other = tmp_path / "checkout", tmp_path / "other"
    for folder in (root, other):
        folder.mkdir()
        _checkout_with_helpers(folder)
    outside = other / "scripts" / "checkin.sh"

    assert resolve_helper("~/claude-toolkit/../other/scripts/checkin.sh", root) is None
    assert resolve_helper(f"~/claude-toolkit/{outside}", root) is None


def test_helper_symlinked_out_of_the_checkout_does_not_resolve(tmp_path: Path) -> None:
    root, outside = tmp_path / "checkout", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    scripts = _checkout_with_helpers(root)
    (outside / "tool.sh").write_text("", encoding="utf-8")
    (scripts / "tool.sh").symlink_to(outside / "tool.sh")
    (root / "linked").symlink_to(outside, target_is_directory=True)

    for rest in ("scripts/tool.sh", "linked/tool.sh"):
        assert (root / rest).is_file(), rest
        assert resolve_helper(f"~/claude-toolkit/{rest}", root) is None, rest
        assert resolve_helper(str(root / rest), root) is None, rest
        # Written elsewhere and missing there, so only the suffix search applies.
        assert resolve_helper(str(tmp_path / "missing" / rest), root) is None, rest

    # A path written outside the checkout is not held to the rule.
    assert resolve_helper(str(outside / "tool.sh"), root) == outside / "tool.sh"


def test_helper_symlinked_inside_the_checkout_resolves(tmp_path: Path) -> None:
    root, alias = tmp_path / "checkout", tmp_path / "alias"
    root.mkdir()
    scripts = _checkout_with_helpers(root)
    (scripts / "linked.sh").symlink_to(scripts / "checkin.sh")
    alias.symlink_to(root, target_is_directory=True)

    # The second checkout path is itself a symlink to the first.
    for checkout in (root, alias):
        link = checkout / "scripts" / "linked.sh"
        assert resolve_helper("~/claude-toolkit/scripts/linked.sh", checkout) == link
        assert resolve_helper(str(link), checkout) == link
        missing = tmp_path / "missing" / "scripts" / "linked.sh"
        assert resolve_helper(str(missing), checkout) == link


FILE_LINK = "skills/x/scripts/run.sh"
FOLDER_LINK = "skills/y/scripts/run.sh"


def _checkout_with_out_links(tmp_path: Path) -> Path:
    """A checkout with two links that lead outside and a real scripts/run.sh.

    The real file is the shorter namesake that must not stand in for a link.
    """
    root, outside = tmp_path / "checkout", tmp_path / "outside"
    for folder in (root / "scripts", root / "skills/x/scripts", root / "skills/y", outside):
        folder.mkdir(parents=True)
    for helper in (root / "scripts" / "run.sh", outside / "run.sh"):
        helper.write_text("", encoding="utf-8")
    (root / FILE_LINK).symlink_to(outside / "run.sh")
    (root / "skills/y/scripts").symlink_to(outside, target_is_directory=True)
    for rest in (FILE_LINK, FOLDER_LINK):
        assert (root / rest).samefile(outside / "run.sh"), rest
    return root


def test_file_link_out_does_not_yield_to_a_shorter_namesake(tmp_path: Path) -> None:
    root = _checkout_with_out_links(tmp_path)
    assert resolve_helper(str(root / FILE_LINK), root) is None


def test_folder_link_out_does_not_yield_to_a_shorter_namesake(tmp_path: Path) -> None:
    root = _checkout_with_out_links(tmp_path)
    assert resolve_helper(str(root / FOLDER_LINK), root) is None


def test_link_out_under_a_missing_prefix_does_not_yield(tmp_path: Path) -> None:
    root = _checkout_with_out_links(tmp_path)
    missing = tmp_path / "missing"
    for rest in (FILE_LINK, FOLDER_LINK):
        assert resolve_helper(str(missing / rest), root) is None, rest
    # The suffix search itself still finds a real file.
    assert resolve_helper(str(missing / "scripts/run.sh"), root) == root / "scripts/run.sh"


def test_dangling_link_does_not_yield_to_a_shorter_namesake(tmp_path: Path) -> None:
    root = _checkout_with_out_links(tmp_path)
    rest = "skills/z/scripts/run.sh"
    # The first link stands outside, while the checkout has no such link yet.
    for base in (tmp_path / "elsewhere", root):
        link = base / rest
        link.parent.mkdir(parents=True)
        link.symlink_to(tmp_path / "gone.sh")
        assert resolve_helper(str(link), root) is None, link
    assert resolve_helper(str(tmp_path / "missing" / rest), root) is None


def test_link_out_as_written_does_not_yield_to_a_nested_namesake(tmp_path: Path) -> None:
    root = _checkout_with_out_links(tmp_path)
    for rest in (FILE_LINK, FOLDER_LINK):
        # The suffix search would meet this real file before the link itself.
        nested = root / root.name / rest
        nested.parent.mkdir(parents=True)
        nested.write_text("", encoding="utf-8")
        assert resolve_helper(str(root / rest), root) is None, rest


def _assert_same_rule_when_spelled(checkout: str, root: Path) -> None:
    for rest in (FILE_LINK, FOLDER_LINK):
        assert resolve_helper(f"{checkout}/{rest}", root) is None, rest
    helper = resolve_helper(f"{checkout}/scripts/run.sh", root)
    assert helper is not None and helper.samefile(root / "scripts/run.sh")


def test_link_out_is_refused_through_an_alias_of_the_checkout(tmp_path: Path) -> None:
    root, alias = _checkout_with_out_links(tmp_path), tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    _assert_same_rule_when_spelled(str(alias), root)


def test_link_out_is_refused_after_a_double_slash(tmp_path: Path) -> None:
    root = _checkout_with_out_links(tmp_path)
    _assert_same_rule_when_spelled(f"/{root}", root)


def test_link_out_is_refused_through_a_parent_step(tmp_path: Path) -> None:
    root = _checkout_with_out_links(tmp_path)
    _assert_same_rule_when_spelled(f"{tmp_path}/outside/../checkout", root)


def test_link_out_is_refused_in_another_letter_case(tmp_path: Path) -> None:
    # Where letter case matters, this spelling names nothing and the suffix
    # search gives the same answers.
    root = _checkout_with_out_links(tmp_path)
    _assert_same_rule_when_spelled(f"{tmp_path}/CHECKOUT", root)


def test_home_relative_helper_is_read_after_any_character() -> None:
    for text in (
        "~/other/a.sh",
        '"~/other/a.sh"',
        "(~/other/a.sh)",
        "**~/other/a.sh**",
        "X=~/other/a.sh",
        "'~/other/a.sh'",
        "[~/other/a.sh]",
        "<~/other/a.sh>",
        "x~/other/a.sh",
        "/abs/x.sh:~/other/a.sh",
    ):
        assert absolute_helper_paths(text) == ["~/other/a.sh"], text
    assert absolute_helper_paths("~/other/a.sh,~/other/b.py") == [
        "~/other/a.sh",
        "~/other/b.py",
    ]


def test_absolute_helper_is_read_after_punctuation() -> None:
    for text in (
        '"/other/a.sh"',
        "(/other/a.sh)",
        "**/other/a.sh**",
        "X=/other/a.sh",
    ):
        assert absolute_helper_paths(text) == ["/other/a.sh"], text


def test_longer_file_name_is_not_read_as_a_helper() -> None:
    for text in (
        "~/other/checkin.sh.bak",
        "~/other/checkin.sh-old",
        "/other/checkin.sh.bak",
        "/other/checkin.sh-old",
    ):
        assert absolute_helper_paths(text) == [], text
    assert absolute_helper_paths("Run ~/other/checkin.sh.") == ["~/other/checkin.sh"]


def card_basename_set(text: str) -> set[str]:
    match = CARD_CONTRACT_RE.search(text)
    if match is None:
        raise AssertionError(
            "ROLL card does not state the continuation-brief basename contract"
        )
    return {part for part in match.group(1).split("|") if part}


def launcher_basename_set(text: str) -> set[str]:
    match = LAUNCHER_CASE_RE.search(text)
    if match is None:
        raise AssertionError(
            "launch-seat.sh continuation brief case pattern not found"
        )
    return {part for part in match.group(1).split("|") if part}


def test_roll_card_absolute_helper_paths_exist() -> None:
    text = corpus_from(_card_path())
    paths = absolute_helper_paths(text)
    assert paths, "ROLL card cites no cwd-independent .py/.sh helper paths"
    missing: list[str] = []
    for path in paths:
        resolved = resolve_helper(path)
        if resolved is None:
            print(f"MISSING {path}")
            missing.append(path)
        else:
            print(f"OK {path} -> {resolved}")
    assert missing == [], f"cwd-independent helper paths missing: {missing}"


def test_director_card_home_relative_helper_paths_exist():
    paths = [
        path
        for path in absolute_helper_paths(corpus_from(DIRECTOR_CARD))
        if path.startswith("~/")
    ]
    assert paths, "director card cites no home-relative .py/.sh helper paths"
    missing = [path for path in paths if resolve_helper(path) is None]
    assert missing == [], f"director card helper paths missing: {missing}"


def test_roll_card_continuation_basenames_match_launch_seat() -> None:
    card_set = card_basename_set(corpus_from(_card_path()))
    launcher_set = launcher_basename_set(
        _launch_seat_path().read_text(encoding="utf-8")
    )
    print(f"card={sorted(card_set)} launcher={sorted(launcher_set)}")
    assert card_set == launcher_set, (
        "continuation-brief basename sets differ: "
        f"card={sorted(card_set)} launcher={sorted(launcher_set)}"
    )
