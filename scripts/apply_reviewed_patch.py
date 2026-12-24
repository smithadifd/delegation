#!/usr/bin/env python3
"""Apply exact indexed patch bytes using independently admitted review records.

Local receipts bind the patch and retain the apply-specific carried-only BUG
rule. The records port supplies deciding documents, standing exact-root grants
and document-derived hardening children. No body or CLI prose grants authority.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from review_receipts import (  # noqa: E402
    STRICT_APPLY,
    STRICT_APPLY_ENV,
    Refusal,
    check_gated_store,
    diff_tier,
    family,
    current_receipts,
    entry_locator,
    finding_unlocated,
    is_count,
    patch_paths,
    patched_tree_gate,
    refuse,
    read_index,
    refuse_below_tier,
    refuse_outside,
    strict_apply_problem,
)

USAGE = (
    "usage: apply-reviewed-patch.sh <patch> <worktree> --receipts DIR --pr <PR URL> "
    "[--hardening VALUE]..."
)
PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)")
# The worktree's origin remote, in the three forms GitHub gives a clone URL.
ORIGIN_URL = re.compile(
    r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?"
)
# An own-round or malformed block cannot reach a records waiver lookup.
NO_WAIVER = "an open BUG blocks the apply; no waiver lifts it here"
LEGACY_WARNING = (
    "apply-reviewed-patch: warning: legacy_review_lines_ignored: body Waiver: lines and "
    "--hardening values are ignored for this release; review records are authoritative"
)
DIGEST = re.compile(r"[0-9a-f]{64}")
FINDING = re.compile(r"[^\s#]+:[1-9][0-9]*#[^\s#]+")


def parse_args(argv: list) -> tuple:
    positional = []
    options = {"--receipts": None, "--pr": None}
    hardening = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--hardening":
            if index + 1 >= len(argv):
                refuse(USAGE)
            hardening.append(argv[index + 1])
            index += 2
        elif arg in options:
            if index + 1 >= len(argv) or options[arg] is not None:
                refuse(USAGE)
            options[arg] = argv[index + 1]
            index += 2
        elif arg.startswith("-"):
            refuse(USAGE)
        else:
            positional.append(arg)
            index += 1
    if len(positional) != 2 or None in options.values():
        refuse(USAGE)
    return positional[0], positional[1], options["--receipts"], options["--pr"], hardening


def git(worktree: str, args: list, data: bytes | None = None) -> subprocess.CompletedProcess:
    # Git's own environment variables (GIT_DIR, GIT_WORK_TREE, ...) could point
    # the command at another repository; the worktree argument alone decides.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(STRICT_APPLY_ENV)
    return subprocess.run(
        ["git", "-C", worktree, *args],
        input=data,
        capture_output=True,
        env=env,
    )


def first_line(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace").strip()
    return text.splitlines()[0] if text else "no output"


def first_error(raw: bytes) -> str:
    """The first `error:` line of a verbose git apply, else its first line."""
    lines = raw.decode("utf-8", "replace").strip().splitlines()
    errors = [line for line in lines if line.startswith(("error:", "fatal:"))]
    return (errors or lines or ["no output"])[0]


def refuse_not_strict(raw: bytes) -> None:
    problem = strict_apply_problem(raw)
    if problem is not None:
        refuse("patch_not_strict: %s (the patch must apply at its stated lines, whitespace exact)" % problem)


def read_patch(path: str) -> bytes:
    if os.path.islink(path):
        refuse("patch_symlink: %s" % path)
    if not os.path.isfile(path):
        refuse("patch_missing: %s" % path)
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        refuse("patch_unreadable: %s" % path)
    if not data.strip():
        refuse("patch_empty: %s" % path)
    return data


def worktree_top(path: str) -> str:
    if not os.path.isdir(path):
        refuse("worktree_missing: %s" % path)
    shown = git(path, ["rev-parse", "--show-toplevel"])
    if shown.returncode != 0:
        refuse("worktree_not_git: %s" % path)
    top = shown.stdout.decode("utf-8", "replace").strip()
    if os.path.realpath(top) != os.path.realpath(path):
        refuse("worktree_not_toplevel: %s (top is %s)" % (path, top))
    status = git(
        path,
        ["--no-optional-locks", "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"],
    )
    if status.returncode != 0:
        refuse("worktree_unreadable: %s" % first_line(status.stderr))
    if status.stdout.strip():
        refuse("worktree_dirty: %s (%s)" % (path, first_line(status.stdout)))
    return os.path.realpath(path)


def repository_slug(top: str, worktree: str, slug: str) -> str:
    """The `owner/repo` the patch is applied to, which must be the --pr URL's `slug`.

    The URL's repository is bound to the worktree's origin remote before
    anything reads it, and each receipt the apply counts must also name it
    (current_receipts' `pr_repo`), since the caller can rewrite origin. Owner
    and repository compare case-insensitively, as GitHub compares them. An
    origin that is missing or in any other form refuses.
    """
    shown = git(top, ["remote", "get-url", "origin"])
    url = shown.stdout.decode("utf-8", "replace")
    match = ORIGIN_URL.fullmatch(url[:-1] if url.endswith("\n") else url)
    if shown.returncode != 0 or match is None:
        refuse("pr_repo_unknown: %s" % worktree)
    origin = "%s/%s" % (match.group(1), match.group(2))
    if origin.casefold() != slug.casefold():
        refuse("pr_repo_mismatch: %s != %s" % (slug, origin))
    return origin


def refuse_untracked(top: str, paths: list) -> None:
    # The clean check cannot see an ignored file, so a patch could edit or
    # create one unseen. Every path the patch names must be a file git tracks.
    listed = git(top, ["--literal-pathspecs", "ls-files", "-z", "--", *paths])
    if listed.returncode != 0:
        refuse("worktree_unreadable: %s" % first_line(listed.stderr))
    tracked = set(listed.stdout.decode("utf-8", "surrogateescape").split("\0"))
    for path in paths:
        if path not in tracked:
            refuse("patch_target_untracked: %s (the patch may change only files tracked at HEAD)" % path)


def gate(top: str, head: str, data: bytes) -> None:
    """The patched-tree gate: head plus the patch, built in a scratch clone under
    the temp directory, must pass every text check its paths select."""
    try:
        with tempfile.TemporaryDirectory(prefix="apply-reviewed-patch-", ignore_cleanup_errors=True) as scratch:
            patched_tree_gate(top, head, data, os.path.join(scratch, "patched"))
    except OSError as exc:
        refuse("patch_gate_scratch_failed: %s: %s" % (type(exc).__name__, exc))
    except Refusal as refusal:
        # The worktree's own strict check passed just before, so the scratch
        # clone should take the bytes too; if it does not, the apply keeps
        # its own name for a patch the head cannot take.
        if str(refusal).startswith("patch_not_at_head: "):
            refuse("patch_does_not_apply: %s" % str(refusal)[len("patch_not_at_head: "):])
        raise


def unwaivable(own: bool, entry: dict, round_number) -> str | None:
    """Why this block cannot reach a standing-grant lookup, or None.

    Only a carried entry (`blocks_carried`) whose `raised_round` is a whole
    round from 1 below the receipt's own `round`, and which names a file and a
    line, can be lifted.
    """
    if own:
        return "raised on round %r, the round under review" % (round_number,)
    if "raised_round" not in entry:
        return "carried with no raised_round"
    raised = entry["raised_round"]
    if not (is_count(raised) and raised >= 1 and is_count(round_number) and raised < round_number):
        return "raised_round %r is not a round from 1 below round %r" % (raised, round_number)
    if finding_unlocated(entry):
        return "unlocated (no file or no line)"
    return None


def eligible_blocks(current: list, open_blocks: list) -> list:
    """Validate the complete local inventory before loading any records dependency."""
    open_receipts = [path for path, _, bugs, _ in current if bugs > 0]
    if open_receipts != [path for path, _, _, _ in open_blocks]:
        # Defensive: current_receipts lists both in one pass, so they agree.
        refuse("receipt_open_bug: %s (its block entries could not be listed; %s)" % (open_receipts[0], NO_WAIVER))
    candidates = []
    for path, round_number, bugs, entries in open_blocks:
        if len(entries) != bugs:
            refuse(
                "receipt_open_bug: %s (open_bugs %d, %d block entries listed; %s)"
                % (path, bugs, len(entries), NO_WAIVER)
            )
        for own, entry in entries:
            why = unwaivable(own, entry, round_number)
            if why is not None:
                refuse("receipt_open_bug: %s %s %s (%s)" % (path, entry_locator(entry), why, NO_WAIVER))
            candidates.append((path, round_number, entry))
    return candidates


def records_read(stage, call):
    """Translate distinct reader, loader and port exceptions without leaking inputs."""
    try:
        return call()
    except Refusal:
        raise
    except Exception as exc:
        if type(exc).__name__ in ("Refusal", "ReviewGateRefusal"):
            name = getattr(exc, "name", None)
            if type(name) is str and re.fullmatch(r"[a-z0-9_]+", name):
                detail = getattr(exc, "detail", "")
                refuse(name + (": " + " ".join(str(detail).splitlines()) if detail else ""))
            # The reader loaded by SettlingRecords has its own Refusal class.
            if type(exc).__name__ == "Refusal":
                refuse(" ".join(str(exc).splitlines()))
        refuse("records_read_failed: %s: %s" % (stage, type(exc).__name__))


def records_context(*, store_check, plugin_check):
    # check_patched_tree imports this module without any records installation.
    sys.dont_write_bytecode = True
    import review_records

    rg = records_read("loader", review_records.review_gate)
    from merge_pr_records import LedgerSide, MergePrRecords, SettlingRecords

    plugin = records_read("plugin", review_records.plugin_ledger)
    os.environ["PYTHONPATH"] = str(plugin[1]) if plugin else ""
    database = os.environ.get("LEDGER_DB")
    records = (SettlingRecords(database, plugin_check=plugin_check,
                              guard_patterns=review_records.toolkit_guard_patterns())
               if database else rg.records.UnfilledRecords())
    paths = rg.records.port_call(records, "database_paths")
    check = rg.store.StoreCheck.shipped() if store_check is None else store_check
    check.check(paths)
    return rg, review_records, records, LedgerSide(records), MergePrRecords._identities


def local_decision(store, head, number, paths, digest, repository):
    open_blocks = []
    current = current_receipts(
        store, head, number, files=paths, pr_files_sha256=None,
        patch_sha256=digest, pr_repo=repository, open_blocks=open_blocks,
    )
    return current, eligible_blocks(current, open_blocks)


def local_documents(context, store, current, paths):
    rg, helper, _, _, _ = context
    base = os.path.realpath(store)
    index = read_index(base)
    latest, snapshot, history = {}, [], {}
    for path, _, _, _ in current:
        data = helper.read_once(path)
        sha = hashlib.sha256(data).hexdigest()
        relative = os.path.relpath(path, base).replace(os.sep, "/")
        if (sha, relative) not in index:
            refuse("receipt_not_indexed: %s sha256=%s" % (path, sha))
        doc = rg.receipt_document.parse_document(data)
        lane, round_ = doc.get("lane"), doc.get("round")
        if (type(lane) is not str or not lane or type(round_) is not int or round_ < 1):
            refuse("records_answer_invalid: local deciding identity")
        snapshot.append((path, sha))
        history[(lane, round_, doc.get("reviewed_head"), sha)] = doc
        previous = latest.get(lane)
        if previous is not None and previous[1]["round"] == round_:
            refuse("apply_records_receipts_mismatch: ambiguous local deciding slot")
        if previous is None or previous[1]["round"] < round_:
            latest[lane] = (sha, doc, path)
    file_digests = [doc.get("changed_files_sha256") for _, doc, _ in latest.values()]
    if (not file_digests or any(type(value) is not str or DIGEST.fullmatch(value) is None
                                for value in file_digests) or len(set(file_digests)) != 1):
        refuse("records_answer_invalid: missing or inconsistent changed_files_sha256")
    required, culprits = diff_tier(paths)
    families = set()
    deciding = {}
    for sha, doc, path in latest.values():
        fam = family(doc.get("served_model"))
        refuse_below_tier(path, doc, fam, required, culprits, None)
        families.add(fam)
        deciding[(doc["lane"], doc["round"], doc.get("reviewed_head"), sha)] = doc
    if not {"claude", "gpt"} <= families:
        refuse("receipt_one_family_only: latest deciding documents need claude and gpt")
    return file_digests[0], deciding, tuple(sorted(snapshot)), history


def checked_item(context, url):
    rg, helper, records, _, _ = context
    result = helper.resolve_item(rg, records, url, None)
    if (type(result) is not tuple or len(result) != 2
            or type(result[1]) is not str or not result[1]):
        refuse("records_answer_invalid: item lookup")
    decision, value = result
    if decision != "use":
        if decision == "skip" and value in ("pr_item_missing", "pr_item_ambiguous"):
            refuse(value)
        refuse("records_answer_invalid: item lookup")
    if not helper.item_valid(value):
        refuse("records_answer_invalid: item binding")
    return value


def finding_roots(entries):
    roots = set()
    for entry in entries:
        if type(entry) is not tuple or len(entry) != 3:
            refuse("records_answer_invalid: finding evidence")
        origin, history, proof = entry
        if (type(origin) is not str or FINDING.fullmatch(origin) is None
                or type(history) is not tuple):
            refuse("records_answer_invalid: finding origin")
        roots.add(origin.split("#", 1)[1])
    return roots


def tail_receipts(context, subject, item, tail, counted, history):
    """The other current-head winners the port asks: earlier rounds the local reader holds."""
    rg, _, _, ledger, identities = context
    if not tail:
        return ()
    entries = identities((tail, None, None))
    ids = [event_id for event_id, _ in counted] + [event_id for event_id, _ in entries]
    if len(set(ids)) != len(ids):
        refuse("records_answer_invalid: open_bugs identities or shape")
    counted_rounds = {payload.get("lane"): payload.get("round") for _, payload in counted}
    for event_id, payload in entries:
        lane, round_, head, sha = (payload.get(key) for key in ("lane", "round", "head", "doc_sha256"))
        if (event_id < 1 or type(lane) is not str or type(round_) is not int or round_ < 1
                or type(head) is not str):
            refuse("records_answer_invalid: open_bugs identities or shape")
        slot = (lane, round_, head, sha)
        if head != subject.head or slot not in history:
            refuse("apply_records_receipts_mismatch: tail receipt not in the local store")
        if lane not in counted_rounds or round_ >= counted_rounds[lane]:
            refuse("apply_records_receipts_mismatch: tail receipt is not an earlier round of a counted lane")
        data = ledger.document(item, sha)
        if type(data) is not bytes or hashlib.sha256(data).hexdigest() != sha:
            refuse("apply_records_receipts_mismatch: tail document bytes differ")
        if rg.receipt_document.parse_document(data) != history[slot]:
            refuse("apply_records_receipts_mismatch: tail document differs")
    return entries


def records_decision(context, subject, item, deciding, current, blocks, digest, history):
    rg, _, records, ledger, identities = context
    bound = rg.records.port_call(records, "item", subject)
    if type(bound) is not str or bound != item:
        refuse("records_answer_invalid: item verification")
    receipts = rg.records.port_call(records, "receipts", subject, item)
    counted = identities(receipts)
    if (receipts[1] not in (None, "anthropic", "openai", "google")
            or (receipts[2] is not None and not isinstance(receipts[2], rg.records.GrantProof))):
        refuse("records_answer_invalid: receipts")
    slots = set()
    for event_id, payload in counted:
        lane, round_, head, sha = (payload.get(key) for key in ("lane", "round", "head", "doc_sha256"))
        if (event_id < 1 or type(lane) is not str or type(round_) is not int or round_ < 1
                or type(head) is not str):
            refuse("records_answer_invalid: deciding identity")
        slot = (lane, round_, head, sha)
        if slot in slots or slot not in deciding:
            refuse("apply_records_receipts_mismatch: deciding slot or document differs")
        slots.add(slot)
        data = ledger.document(item, sha)
        if type(data) is not bytes or hashlib.sha256(data).hexdigest() != sha:
            refuse("apply_records_receipts_mismatch: authoritative document bytes differ")
        doc = rg.receipt_document.parse_document(data)
        if (doc != deciding[slot] or doc.get("reviewed_patch_sha256") != digest
                or doc.get("changed_files_sha256") != subject.files_sha256):
            refuse("apply_records_receipts_mismatch: exact patch or document binding differs")
    if slots != deciding.keys():
        refuse("apply_records_receipts_mismatch: local and records deciding sets differ")
    counted_count = len(receipts[0])
    bugs = rg.records.port_call(records, "open_bugs", subject, item)
    if (type(bugs) is not tuple or len(bugs) != 2 or type(bugs[0]) is not tuple
            or bugs[0][:counted_count] != receipts[0] or type(bugs[1]) is not tuple):
        refuse("records_answer_invalid: open_bugs identities or shape")
    tail = bugs[0][counted_count:]
    asked = counted + list(tail_receipts(context, subject, item, tail, counted, history))
    block_roots = finding_roots(bugs[1])
    for origin, _, proof in bugs[1]:
        if (not isinstance(proof, rg.records.GrantProof)
                or proof.grant_id != rg.records.waiver_grant_id(subject.repo, subject.number, origin)
                or type(proof.deciding_event_id) is not int or proof.deciding_event_id < 1):
            refuse("records_answer_invalid: open_bugs proof")
    for path, _, entry in blocks:
        ident = rg.receipt_document.finding_id(entry)
        if ident.split("#", 1)[1] not in block_roots:
            refuse("receipt_open_bug: %s %s: no deciding record; move the PR head and re-review there (%s)"
                   % (path, ident, NO_WAIVER))
    hardening = rg.records.port_call(records, "hardening", subject, item)
    if (type(hardening) is not tuple or len(hardening) != 3 or type(hardening[0]) is not tuple
            or hardening[0][:counted_count] != receipts[0] or hardening[0][counted_count:] != tail
            or type(hardening[1]) is not tuple or type(hardening[2]) is not tuple):
        refuse("records_answer_invalid: hardening identities or shape")
    harden_roots = finding_roots(hardening[1])
    for _, _, children in hardening[1]:
        if (type(children) is not tuple or not children
                or any(type(child) is not tuple or len(child) != 2
                       or type(child[0]) is not str or not child[0] or child[0] in subject.items
                       or type(child[1]) is not tuple or not child[1] for child in children)):
            refuse("records_answer_invalid: hardening children")
    documents = hardening[2]
    if (any(type(entry) is not tuple or len(entry) != 2 or type(entry[0]) is not int
            or type(entry[1]) is not tuple
            or any(type(ident) is not str or FINDING.fullmatch(ident) is None for ident in entry[1])
            for entry in documents)
            or len(documents) != len(asked)
            or {entry[0] for entry in documents} != {event_id for event_id, _ in asked}):
        refuse("records_answer_invalid: hardening document identities")
    for _, _, _, entries in current:
        for entry in entries:
            ident = rg.receipt_document.finding_id(entry)
            if ident.split("#", 1)[1] not in harden_roots:
                refuse("hardening_missing: %s: no deciding record; move the PR head and re-review there" % ident)
    return receipts, bugs, hardening, len(harden_roots)


def apply(argv: list, *, store_check=None, plugin_check=None) -> str:
    patch, worktree, store, url, _ = parse_args(argv)
    # The same store check merge-pr.sh runs first, so a bad store gets the
    # same reason from both commands, whatever else is wrong.
    check_gated_store(store)
    match = PR_URL.fullmatch(url)
    if match is None:
        refuse("pr_url_invalid: %s" % url)
    slug = "%s/%s" % (match.group(1), match.group(2))
    number = int(match.group(3))
    print(LEGACY_WARNING, file=sys.stderr)
    data = read_patch(patch)
    digest = hashlib.sha256(data).hexdigest()
    top = worktree_top(worktree)
    head_run = git(top, ["rev-parse", "--verify", "HEAD^{commit}"])
    head = head_run.stdout.decode("utf-8", "replace").strip()
    if head_run.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", head):
        refuse("worktree_head_unreadable: %s" % worktree)
    # Origin and indexed receipts independently bind the URL's repository.
    repository = repository_slug(top, worktree, slug)

    # The patch's own paths set the tier its receipts must reach, so they are
    # read and confined to the worktree first.
    paths = patch_paths(top, data)
    refuse_outside(top, paths)
    # Each receipt on the head must name the --pr URL's repository, written
    # into it by the review run: origin alone is the caller's to rewrite.
    current, blocks = local_decision(store, head, number, paths, digest, repository)
    context = records_read("admission", lambda: records_context(
        store_check=store_check, plugin_check=plugin_check))
    rg = context[0]
    files_digest, deciding, local_snapshot, history = records_read(
        "local documents", lambda: local_documents(context, store, current, paths))
    canonical_url = "https://github.com/%s/pull/%d" % (repository.casefold(), number)
    item = records_read("item", lambda: checked_item(context, canonical_url))
    subject = rg.records.Subject(canonical_url, repository.casefold(), number, head, "",
                                 files_digest, (item,))
    accepted = records_read("decision", lambda: records_decision(
        context, subject, item, deciding, current, blocks, digest, history))

    refuse_untracked(top, paths)
    checked = git(top, [*STRICT_APPLY, "--check", "-"], data)
    if checked.returncode != 0:
        refuse("patch_does_not_apply: %s" % first_error(checked.stderr))
    refuse_not_strict(checked.stderr)
    gate(top, head, data)
    # Read fresh local evidence and all authority after the scratch gate. A named
    # substantive refusal wins; a valid but different decision never retries.
    check_gated_store(store)
    current, blocks = local_decision(store, head, number, paths, digest, repository)
    rechecked_files, deciding, rechecked_local, history = records_read(
        "local recheck", lambda: local_documents(context, store, current, paths))
    rechecked_item = records_read("item recheck", lambda: checked_item(context, canonical_url))
    if rechecked_item != item or rechecked_files != files_digest:
        refuse("records_moved_before_apply: item or reviewed files changed")
    rechecked = records_read("decision recheck", lambda: records_decision(
        context, subject, item, deciding, current, blocks, digest, history))
    if rechecked != accepted or rechecked_local != local_snapshot:
        refuse("records_moved_before_apply: local evidence or records decision changed")
    applied = git(top, [*STRICT_APPLY, "-"], data)
    if applied.returncode != 0:
        refuse("patch_does_not_apply: %s" % first_error(applied.stderr))
    refuse_not_strict(applied.stderr)
    return "apply-reviewed-patch: applied %s sha256=%s to %s at head=%s hardening=%d" % (
        patch, digest, top, head, accepted[3]
    )


def main() -> int:
    try:
        print(apply(sys.argv[1:]))
    except Refusal as refusal:
        print("apply-reviewed-patch: refused: %s" % refusal, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
