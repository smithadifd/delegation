"""The builder return check's reviewed-patch rule: every reviewed patch needs its gate line.

The reviewed patches are the `.patch` entries directly in the hand-back's
directory and the paths `REVIEWED-PATCH:` lines declare; a `.patch` named in
free text is not one.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(
    os.environ.get(
        "BUILDER_RETURN_CHECK",
        Path(__file__).resolve().parents[1] / "builder_return_check.py",
    )
)
HEAD = "a" * 40
PATCH = (
    "diff --git a/rules.md b/rules.md\n--- a/rules.md\n+++ b/rules.md\n"
    "@@ -1 +1,2 @@\n rule\n+another rule\n"
)
TRACKED_FIXTURE = "scripts/tests/fixtures/apply_reviewed_patch/harness-home.patch"


def git(worktree: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
            "-c", "core.hooksPath=/dev/null", *args,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def worktree(tmp_path: Path) -> Path:
    """A clean one-commit repository: the branch diff from its own head is empty."""
    tree = tmp_path / "worktree"
    tree.mkdir(parents=True)
    git(tree, "init", "-q")
    (tree / "rules.md").write_text("rule\n", encoding="utf-8")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "fixture")
    return tree


def write_patch(path: Path, patch_text: str = PATCH) -> str:
    """Write a patch file; returns the sha256 of its bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(patch_text, encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def handback_dir(tmp_path: Path, patch_text: str = PATCH) -> tuple[Path, Path, str]:
    """A hand-back directory holding the patch; returns it, the patch and its sha256."""
    hand = tmp_path / "handback"
    hand.mkdir()
    patch = hand / "rules.patch"
    return hand, patch, write_patch(patch, patch_text)


def empty_handback_dir(tmp_path: Path) -> Path:
    hand = tmp_path / "handback"
    hand.mkdir()
    return hand


def ok_line(digest: str) -> str:
    return f"check-patched-tree: ok sha256={digest} head={HEAD} checks=strict_apply,layers"


def check(
    tmp_path: Path, hand: Path, text: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    tree = worktree(tmp_path)
    note = hand / "handback-ROW.md"
    note.write_text(text, encoding="utf-8")
    base = git(tree, "rev-parse", "HEAD").strip()
    return subprocess.run(
        [sys.executable, str(CHECK), str(tree), "--base", base, "--handback", str(note)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def refused(result: subprocess.CompletedProcess[str]) -> list[str]:
    assert result.returncode == 2, (result.stdout, result.stderr)
    lines = result.stderr.splitlines()
    assert lines, result.stderr
    for line in lines:
        assert line.startswith("refuse_builder_return: return_check_patch_gate_missing ("), line
    return lines


def accepted(result: subprocess.CompletedProcess[str]) -> None:
    assert (result.returncode, result.stderr) == (0, "")


def test_named_patch_without_the_gate_line_refuses(tmp_path):
    """R1: a hand-back naming a patch and its sha256, with no ok line, is refused."""
    hand, patch, digest = handback_dir(tmp_path)
    result = check(tmp_path, hand, f"Patch: {patch}\nsha256: {digest}\n")
    [line] = refused(result)
    assert f"({patch} sha256={digest}: no `check-patched-tree: ok sha256=` line" in line


def test_gate_line_for_other_bytes_refuses(tmp_path):
    """R2: an ok line whose digest is not the patch's is no gate line for it."""
    hand, patch, digest = handback_dir(tmp_path)
    other = hashlib.sha256(b"another patch\n").hexdigest()
    result = check(tmp_path, hand, f"Patch: {patch}\nsha256: {digest}\n{ok_line(other)}\n")
    [line] = refused(result)
    assert f"({patch} sha256={digest}: " in line


def test_gate_line_for_the_patch_bytes_is_accepted(tmp_path):
    """M6: a covered patch (an ok line carrying its digest) passes."""
    hand, patch, digest = handback_dir(tmp_path)
    accepted(check(tmp_path, hand, f"Patch: {patch}\nsha256: {digest}\n`{ok_line(digest)}`\n"))


def test_patch_in_the_handback_directory_needs_its_line_unnamed(tmp_path):
    """A patch in the hand-back directory is reviewed whether or not the text names it."""
    hand, patch, digest = handback_dir(tmp_path)
    [line] = refused(check(tmp_path, hand, "No patch this row.\n"))
    assert f"({patch} sha256={digest}: " in line


def test_patch_name_with_whitespace_in_the_handback_directory_refuses(tmp_path):
    """M2: `authority .patch` in the hand-back directory, with no ok line, is refused."""
    hand = empty_handback_dir(tmp_path)
    patch = hand / "authority .patch"
    digest = write_patch(patch)
    [line] = refused(check(tmp_path, hand, "Patch: authority .patch\n"))
    assert f"({patch} sha256={digest}: no `check-patched-tree: ok sha256=` line" in line
    accepted(check(tmp_path / "gated", hand, f"Patch: authority .patch\n{ok_line(digest)}\n"))


def test_every_listed_patch_needs_its_own_line(tmp_path):
    hand, patch, digest = handback_dir(tmp_path)
    second = hand / "second.patch"
    second_digest = write_patch(second, PATCH.replace("another rule", "a third rule"))
    text = f"Patches: {patch} and {second}.\n{ok_line(digest)}\n"
    [line] = refused(check(tmp_path, hand, text))
    assert f"({second} sha256={second_digest}: " in line
    accepted(check(tmp_path / "both", hand, text + ok_line(second_digest) + "\n"))


def test_declared_patch_outside_the_handback_directory_needs_its_line(tmp_path):
    """M4: a `REVIEWED-PATCH:` path outside the hand-back directory, with no ok line, refuses."""
    hand = empty_handback_dir(tmp_path)
    patch = tmp_path / "kept patches" / "x.patch"
    digest = write_patch(patch)
    [line] = refused(check(tmp_path, hand, f"REVIEWED-PATCH: {patch}\n"))
    assert f"({patch} sha256={digest}: no `check-patched-tree: ok sha256=` line" in line
    accepted(check(tmp_path / "gated", hand, f"REVIEWED-PATCH: {patch}\n{ok_line(digest)}\n"))


def test_relative_declaration_is_read_from_the_handback_directory(tmp_path):
    hand = empty_handback_dir(tmp_path)
    digest = write_patch(tmp_path / "kept" / "x.patch")
    accepted(check(tmp_path, hand, f"REVIEWED-PATCH: ../kept/x.patch  \n{ok_line(digest)}\n"))
    other = hashlib.sha256(b"x").hexdigest()
    [line] = refused(
        check(tmp_path / "again", hand, f"REVIEWED-PATCH: ../kept/x.patch\n{ok_line(other)}\n")
    )
    assert f"(../kept/x.patch sha256={digest}: " in line


def test_tilde_declaration_is_read_from_home(tmp_path):
    hand = empty_handback_dir(tmp_path)
    home = tmp_path / "home"
    digest = write_patch(home / "x.patch")
    env = {**os.environ, "HOME": str(home)}
    [line] = refused(check(tmp_path, hand, "REVIEWED-PATCH: ~/x.patch\n", env=env))
    assert f"(~/x.patch sha256={digest}: " in line
    accepted(check(tmp_path / "gated", hand, f"REVIEWED-PATCH: ~/x.patch\n{ok_line(digest)}\n", env=env))


def test_a_patch_both_listed_and_declared_is_checked_once(tmp_path):
    hand, patch, digest = handback_dir(tmp_path)
    text = "REVIEWED-PATCH: rules.patch\nREVIEWED-PATCH: rules.patch\n"
    [line] = refused(check(tmp_path, hand, text))
    assert f"sha256={digest}: " in line


def test_symlink_in_the_handback_directory_refuses(tmp_path):
    """M5: a symlink named `x.patch` refuses, even to a gated patch outside the directory."""
    hand = empty_handback_dir(tmp_path)
    target = tmp_path / "kept" / "target.patch"
    digest = write_patch(target)
    link = hand / "x.patch"
    link.symlink_to(target)
    [line] = refused(check(tmp_path, hand, f"{ok_line(digest)}\n"))
    assert f"({link}: not a readable regular file at {link}" in line


@pytest.mark.parametrize("kind", ["missing", "directory", "fifo", "unreadable"])
def test_patch_that_is_not_a_readable_regular_file_refuses(tmp_path, kind):
    hand, patch, digest = handback_dir(tmp_path)
    named = hand / f"{kind}.patch"
    text = f"{ok_line(digest)}\n"
    if kind == "missing":
        text = f"REVIEWED-PATCH: {named}\n" + text
    elif kind == "directory":
        named.mkdir()
    elif kind == "fifo":
        os.mkfifo(named)
    else:
        write_patch(named)
        named.chmod(0)
    try:
        [line] = refused(check(tmp_path, hand, text))
    finally:
        if kind == "unreadable":
            named.chmod(0o600)
    assert f"({named}: not a readable regular file at {named}" in line


def test_unreadable_handback_directory_refuses(tmp_path):
    hand = empty_handback_dir(tmp_path)
    note = hand / "handback-ROW.md"
    note.write_text("No patch this row.\n", encoding="utf-8")
    hand.chmod(0o300)
    try:
        [line] = refused(check(tmp_path, hand, "No patch this row.\n"))
    finally:
        hand.chmod(0o700)
    assert f"(hand-back directory {hand}: cannot be listed (" in line


@pytest.mark.parametrize(
    "text",
    [
        "The builder writes a `.patch` file when the brief names authority text.\n",
        "Unified diffs go to <HANDBACK-DIR>/<name>.patch.\n",
        "No *.patch file this row.\n",
        "A file named notes.patch.orig is not a patch path.\n",
        f"The gate's fixture {TRACKED_FIXTURE} shows the shape.\n",
        "A name with a space, authority .patch, in prose.\n",
    ],
    ids=["extension", "template", "glob", "longer-name", "tracked-fixture", "whitespace"],
)
def test_prose_that_mentions_a_patch_needs_no_gate_line(tmp_path, text):
    """M3: with no patch in its directory, a hand-back's prose `.patch` mentions name no patch."""
    hand = empty_handback_dir(tmp_path)
    accepted(check(tmp_path, hand, text))


def test_prose_naming_an_existing_patch_elsewhere_is_not_a_declaration(tmp_path):
    hand = empty_handback_dir(tmp_path)
    patch = tmp_path / "kept" / "x.patch"
    write_patch(patch)
    accepted(check(tmp_path, hand, f"An earlier round wrote {patch}.\n"))


def test_malformed_gate_line_does_not_count(tmp_path):
    hand, patch, digest = handback_dir(tmp_path)
    text = f"Patch: {patch}\ncheck-patched-tree: ok sha256={digest} checks=strict_apply\n"
    refused(check(tmp_path, hand, text))


BASE = "b" * 40


def test_gate_line_with_base_is_accepted(tmp_path):
    """A gate run with --base prints base=<commit> between head= and checks=; that line counts."""
    hand, patch, digest = handback_dir(tmp_path)
    line = f"check-patched-tree: ok sha256={digest} head={HEAD} base={BASE} checks=strict_apply,layers"
    accepted(check(tmp_path, hand, f"Patch: {patch}\n`{line}`\n"))


@pytest.mark.parametrize("base_field", [
    "base=" + BASE[:12],
    "base=" + BASE.upper(),
    "base=",
    "base=" + BASE + "b",
    "base=HEAD",
    "base=" + BASE + " base=" + BASE,
    "base " + BASE,
])
def test_malformed_base_field_does_not_count(tmp_path, base_field):
    """Any base= form other than one full 40-hex lowercase id leaves the patch uncovered."""
    hand, patch, digest = handback_dir(tmp_path)
    line = f"check-patched-tree: ok sha256={digest} head={HEAD} {base_field} checks=strict_apply,layers"
    refused(check(tmp_path, hand, f"Patch: {patch}\n{line}\n"))


BASE_LINE = "check-patched-tree: ok sha256={digest} head=" + HEAD + " base=" + BASE + " checks=strict_apply,layers"
PLAIN_LINE = "check-patched-tree: ok sha256={digest} head=" + HEAD + " checks=strict_apply,layers"


@pytest.mark.parametrize("line", [PLAIN_LINE, BASE_LINE], ids=["no-base", "base"])
@pytest.mark.parametrize(
    "wrap",
    ["{}", "`{}`", "- {}", "- `{}`", "* {}", "* `{}`", "{} \t", "`{}`  "],
    ids=["bare", "backticks", "dash", "dash-backticks", "star", "star-backticks",
         "trailing-blanks", "backticks-trailing-blanks"],
)
def test_each_documented_wrapper_is_accepted(tmp_path, line, wrap):
    """The ok line counts bare or in one pair of backticks, either after a `- ` or `* ` marker."""
    hand, patch, digest = handback_dir(tmp_path)
    pasted = wrap.format(line.format(digest=digest))
    accepted(check(tmp_path, hand, f"Patch: {patch}\n{pasted}\nmore text\n"))


@pytest.mark.parametrize(
    "build",
    [
        lambda d: PLAIN_LINE.format(digest=d) + " base=HEAD",
        lambda d: BASE_LINE.format(digest=d) + " base=HEAD",
        lambda d: PLAIN_LINE.format(digest=d) + " base=" + BASE,
        lambda d: f"check-patched-tree: ok sha256={d} base={BASE} head={HEAD} checks=strict_apply,layers",
        lambda d: f"check-patched-tree: ok sha256={d} head={HEAD} base={BASE[:12]} checks=strict_apply,layers",
        lambda d: BASE_LINE.format(digest=d).replace(" checks=", f" base={BASE} checks="),
        lambda d: PLAIN_LINE.format(digest=d) + " extra",
        lambda d: PLAIN_LINE.format(digest=d) + ",",
        lambda d: "Gate: " + PLAIN_LINE.format(digest=d),
        lambda d: "Gate: `" + PLAIN_LINE.format(digest=d) + "`",
        lambda d: "  " + PLAIN_LINE.format(digest=d),
        lambda d: "> " + PLAIN_LINE.format(digest=d),
        lambda d: "| " + PLAIN_LINE.format(digest=d) + " |",
        lambda d: "+ " + PLAIN_LINE.format(digest=d),
        lambda d: "`" + PLAIN_LINE.format(digest=d),
        lambda d: PLAIN_LINE.format(digest=d) + "`",
        lambda d: "``" + PLAIN_LINE.format(digest=d) + "``",
        lambda d: "`" + PLAIN_LINE.format(digest=d) + "` extra",
    ],
    ids=[
        "trailing-base-HEAD", "base-then-trailing-base-HEAD", "trailing-base-hex",
        "base-before-head", "short-base", "second-base", "trailing-word", "trailing-comma",
        "leading-prose", "leading-prose-backticks", "indented", "blockquote", "table-cell",
        "plus-marker", "open-backtick-only", "close-backtick-only", "double-backticks",
        "backticks-then-text",
    ],
)
def test_ok_line_near_miss_does_not_count(tmp_path, build):
    """Anything on the line beyond the documented forms leaves the patch uncovered."""
    hand, patch, digest = handback_dir(tmp_path)
    refused(check(tmp_path, hand, f"Patch: {patch}\n{build(digest)}\n"))


ORDINARY_REASON = (
    "Ordinary commit: scripts/check-layers.py is protected gate-checker "
    "implementation, not authority text; the patch gate requires an ordinary "
    "PR commit, never a reviewed patch. Review and approval are still required.\n"
)


def committed_checker(tmp_path: Path) -> tuple[Path, str, str]:
    """Commit a stand-in checker at the protected checker path after the recorded base."""
    tree = worktree(tmp_path)
    checker = tree / "scripts" / "check-layers.py"
    checker.parent.mkdir()
    source = (
        Path(__file__).resolve().parent / "fixtures" / "stand_in_checker.py"
    ).read_text(encoding="utf-8")
    checker.write_text(source, encoding="utf-8")
    git(tree, "add", "scripts/check-layers.py")
    git(tree, "commit", "-q", "-m", "seed protected checker")
    base = git(tree, "rev-parse", "HEAD").strip()
    original = "raise SystemExit(main())"
    checker.write_text(source.replace(original, "raise SystemExit(int(main()))"), encoding="utf-8")
    git(tree, "add", "scripts/check-layers.py")
    git(tree, "commit", "-q", "-m", "change checker implementation")
    assert git(tree, "diff", "--name-only", base, "HEAD").splitlines() == [
        "scripts/check-layers.py"
    ]
    assert git(tree, "status", "--porcelain") == ""
    return tree, base, git(tree, "diff", base, "HEAD")


def roll_verify(
    tree: Path, base: str, hand: Path, text: str
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Use the real entry point and return its persisted checker diagnostics too."""
    note = hand / "handback-ROW.md"
    note.write_text("DONE\n" + ORDINARY_REASON + text, encoding="utf-8")
    result = subprocess.run(
        [
            "bash", str(CHECK.resolve().parents[2] / "scripts" / "roll-verify.sh"),
            "--row", "ROW", "--wt", str(tree), "--base", base, "--handback", str(note),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return result, (hand / "return-check-ROW.out").read_text(encoding="utf-8")


def test_roll_verify_committed_checker_without_reviewed_patch_accepts(tmp_path):
    """Ordinary checker commits return without a patch, gate line or hand override."""
    tree, base, _ = committed_checker(tmp_path)
    hand = empty_handback_dir(tmp_path)
    result, output = roll_verify(tree, base, hand, "")
    accepted(result)
    assert result.stdout.startswith("ROW return_check rc=0 commits=1 files=1 ")
    assert "refuse_builder_return:" not in output


@pytest.mark.parametrize("kind", ["checker", "authority", "mixed"])
@pytest.mark.parametrize("submission", ["immediate", "declared"])
@pytest.mark.parametrize("evidence", ["missing", "other-bytes", "malformed"])
def test_roll_verify_submitted_patch_still_needs_exact_digest(
    tmp_path, kind, submission, evidence
):
    """Neither a checker filename nor the ordinary-commit reason exempts a patch."""
    tree, base, checker_patch = committed_checker(tmp_path)
    hand = empty_handback_dir(tmp_path)
    patch_text = {"checker": checker_patch, "authority": PATCH, "mixed": checker_patch + PATCH}[kind]
    patch = (hand if submission == "immediate" else tmp_path / "declared") / f"{kind}.patch"
    digest = write_patch(patch, patch_text)
    text = f"REVIEWED-PATCH: {patch}\n" if submission == "declared" else ""
    if evidence == "other-bytes":
        text += ok_line(hashlib.sha256(b"not the submitted patch\n").hexdigest()) + "\n"
    elif evidence == "malformed":
        text += f"check-patched-tree: ok sha256={digest} checks=strict_apply,layers\n"
    result, output = roll_verify(tree, base, hand, text)
    assert result.returncode == 2, (result.stdout, result.stderr, output)
    assert result.stdout.startswith("ROW return_check rc=2 commits=1 files=1 ")
    assert "roll_verify_reason: refuse_builder_return: return_check_patch_gate_missing (" in result.stderr
    assert (
        f"{patch} sha256={digest}: no `check-patched-tree: ok sha256=` line carries this digest"
    ) in output


def test_roll_verify_checker_digest_does_not_cover_authority_patch(tmp_path):
    """Even a syntactically covered checker artifact grants no branch-wide exemption."""
    tree, base, checker_patch = committed_checker(tmp_path)
    hand = empty_handback_dir(tmp_path)
    checker_digest = write_patch(hand / "checker.patch", checker_patch)
    authority = hand / "authority.patch"
    authority_digest = write_patch(authority)
    result, output = roll_verify(tree, base, hand, ok_line(checker_digest) + "\n")
    assert result.returncode == 2, (result.stdout, result.stderr, output)
    assert (
        f"{authority} sha256={authority_digest}: no `check-patched-tree: ok sha256=` line carries this digest"
    ) in output
    assert f"checker.patch sha256={checker_digest}:" not in output
