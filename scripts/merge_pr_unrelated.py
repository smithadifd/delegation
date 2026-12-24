"""Entry-only exact-object proof over fresh authenticated ledger history.

The head and base come from the entry's one captured first state response.
Native candidate selection and receipt facts remain in review_receipts; ledger
approval, waiver, hardening-child and CI authority remain separate gates.
"""
from __future__ import annotations

import json
import os
import tempfile

from merge_pr_records import NativeProof, RG, carry_entries, carry_settled, load_reader


ALLOWED_PREFIX = "unrelated_update_refused: a open_bug_without_waiver: "


def exact_fallback(text, nearest_kind):
    """Only this native single-line spelling can reach the complete exact guard."""
    return (nearest_kind == "exact" and isinstance(text, str)
            and text.splitlines() == [text] and text.startswith(ALLOWED_PREFIX))


def _carry_locators(reader, gh, pr, state):
    """Only lower-round delegation needs waiver text; bind it to the proved state."""
    query = RG.github.STATE_QUERY.replace("changedFiles", "changedFiles body")
    doc = RG.gh.graphql(gh, query, pr.owner, pr.repo, pr.number, "pr_view_failed")
    if RG.github.parse_state(doc) != state:
        return set()
    body = doc["data"]["repository"]["pullRequest"].get("body")
    return reader.waiver_locators(body) if isinstance(body, str) else set()


def _blocks(doc):
    for finding in doc.get("findings") or ():
        if finding.get("cell") == "block":
            yield finding
    yield from doc.get("blocks_carried") or ()


def _delegable(reader, entry, carrier, approved, visible, applied_patch):
    """The top round can represent an earlier obligation, never erase it."""
    source, top = entry["doc"], carrier["doc"]
    if source["reviewed_head"] != approved:
        return False
    if source["round"] == top["round"]:
        return True
    if (applied_patch or not entry["lane_present"] or not carrier["lane_present"]
            or entry["lane"] != carrier["lane"] or top["reviewed_head"] != approved
            or source["round"] >= top["round"] or top["verdict"] != "approved"
            or source.get("round_order") != "enforced" or top.get("round_order") != "enforced"
            or not top["open_bugs"]):
        return False

    def key(block):
        return (block["file"], block["line"], block["description"], reader.root_of(block))

    represented = set()
    for block in top.get("blocks_carried") or ():
        if reader.carried_id(block) and block.get("cell", "block") == "block":
            represented.add(key(block))
    for block in top.get("findings") or ():
        if (block.get("cell") == "block" and block.get("residual_of")
                and block["residual_of"] == reader.carried_id(block)):
            represented.add(key(block))
    count = 0
    for block in _blocks(source):
        if (not reader.carried_id(block) or key(block) not in represented
                or f"{block['file']}:{block['line']}" not in visible):
            return False
        count += 1
    return count == source["open_bugs"] > 0


def _prove_waived_lines(reader, git_dir, trees, commits, entries):
    """Map approved coordinates through each actual update, never the net diff."""
    paths = {}
    for entry in entries:
        count = 0
        for block in _blocks(entry["doc"]):
            if not reader.carried_id(block):
                break
            paths.setdefault(block["file"], set()).add(block["line"])
            count += 1
        if count != entry["doc"]["open_bugs"]:
            reader.unrelated_refuse("a", "open_bug_without_waiver: " + entry["path"])

    def regular_blob(tree, path):
        raw = reader._git("a", "--literal-pathspecs", "ls-tree", "-z", tree, "--", path,
                          git_dir=git_dir)
        meta, _, name = raw.partition(b"\t")
        mode, kind, oid = meta.split()
        if (mode not in (b"100644", b"100755") or kind != b"blob"
                or name != path.encode() + b"\0"):
            raise ValueError
        return mode, oid.decode("ascii")

    for path, originals in sorted(paths.items()):
        tracked = {n: n for n in sorted(originals)}
        original = min(originals)
        try:
            old = trees[commits[0]]
            mode, blob = regular_blob(old, path)
            data = reader._git("a", "cat-file", "blob", blob, git_dir=git_dir)
            size = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
            if b"\0" in data or max(originals) > size:
                original = next((n for n in tracked if n > size), original)
                raise ValueError
            for commit in commits[1:]:
                new = trees[commit]
                if old == new:
                    continue
                original = min(originals)
                new_mode, new_blob = regular_blob(new, path)
                if new_mode != mode:
                    raise ValueError
                if new_blob != blob:
                    diff = reader._zero_context_diff(git_dir, old, new, path)
                    if b"\0" in diff:
                        raise ValueError
                    hunks = reader._parse_zero_context(path, diff)
                    for original, line in tracked.items():
                        shift = 0
                        for start, removed, _, added, _ in hunks:
                            if start <= line < start + removed:
                                raise ValueError
                            if start >= line:
                                break
                            shift += added - removed
                        tracked[original] = line + shift
                old, blob = new, new_blob
        except (reader.Refusal, ValueError, OSError):
            reader.unrelated_refuse("a", f"waiver_line_changed: {path}:{original}")


def _guard_exact(reader, state, receipts, approved, subject, paths, digest, *,
                 git_dir, repository, head_ref, base_ref, gh, pr, applied_patch=False):
    """Audit unsuperseded entries before delegating represented BUGs to the ledger."""
    approved_ref = reader._fetch_exact(git_dir, repository, approved, "approved")
    if applied_patch:
        walked = [subject.head]
        trees = {head: reader._tree_oid(git_dir, head) for head in (approved, subject.head)}
        # The applied proof already requires both families. Validate all receipt
        # facts below, delegating top-round BUGs only to the ledger waiver gate.
    else:
        walked, trees = reader.prove_unrelated_structure(
            git_dir, approved, subject.head, state["baseRefOid"], paths,
            approved_ref=approved_ref, head_ref=head_ref, base_ref=base_ref,
        )
    groups = reader._receipt_round_groups(receipts, approved)
    order = {commit: rank for rank, commit in enumerate([approved, *reversed(walked)])}
    facts = reader._receipt_guard_facts(
        receipts, approved, groups, order, set(trees.values()), paths, digest,
        git_dir=git_dir, repository=repository,
    )
    highest = {lane: max(group, key=lambda e: e["doc"]["round"])
               for lane, group in groups.items()}
    visible = set()
    if not applied_patch and any(
        entry["doc"]["reviewed_head"] == approved and entry["lane"] in highest
        and highest[entry["lane"]]["doc"]["open_bugs"]
        and entry["doc"]["round"] != highest[entry["lane"]]["doc"]["round"]
        for entry in facts.open_entries
    ):
        visible = _carry_locators(reader, gh, pr, state)
    uncovered = [entry for entry in facts.open_entries
                 if entry["lane"] not in highest or not _delegable(
                     reader, entry, highest[entry["lane"]], approved, visible, applied_patch)]
    if uncovered:
        reader.unrelated_refuse("a", "open_bug_without_waiver: "
                                + min(entry["path"] for entry in uncovered))
    reader._refuse_round_facts(facts)
    if not applied_patch and facts.open_entries:
        _prove_waived_lines(reader, git_dir, trees, list(order), facts.open_entries)
    return {row[0] for row in facts.counted}


def _applied_patch(reader, history, receipts, approved, head, git_dir, repository):
    entries = reader.top_patch_receipts([
        (entry["path"], entry["doc"]) for entry in receipts
        if entry["doc"]["reviewed_head"] == approved
    ])
    if {reader.family(doc.get("served_model")) for _, doc in entries} != {"claude", "gpt"}:
        return False
    digests = [doc.get("reviewed_patch_sha256") for _, doc in entries]
    if not digests or any(not isinstance(d, str) for d in digests):
        return False
    patch = dict(history.patches).get(digests[0])
    if patch is None:
        return False
    reader._fetch_exact(git_dir, repository, approved, "reviewed-patch")
    return reader.reviewed_patch_matches(git_dir, approved, head, patch, digests)



def make_prover(inner, *, ledger, gh, initial_state):
    """Build without I/O; every invocation authenticates a fresh full history."""
    def prove(subject):
        reader = load_reader()
        try:
            pr = RG.grammar.parse_pr_url(subject.url)
            try:
                state = RG.github.parse_state(json.loads(initial_state()))
                RG.github.state_gate(state, pr, subject.head)
            except (RG.refusal.Refusal, ValueError, TypeError, KeyError, RecursionError):
                return "a unrelated_proof_unbound"
            if (pr.key != subject.repo or pr.number != subject.number
                    or state["baseRefName"] != subject.base):
                return "a unrelated_proof_unbound"
            history = inner.carry_history(subject, inner.item(subject))
            receipts = carry_entries(history)
            if not history.receipts:
                return "a unrelated_candidate_missing"
            approved = max(history.receipts, key=lambda entry: entry.event.id).event.payload["head"]
            base_oid = state["baseRefOid"]
            endpoint = f"repos/{pr.slug}/compare/{base_oid}...{subject.head}"
            result = gh.run(["api", "--jq", reader.COMPARE_FILES_JQ, endpoint])
            if result.returncode != 0:
                return "pr_files_unresolved"
            paths = reader.compare_file_paths(result.stdout, state["changedFiles"])
            digest = RG.github.files_digest(paths)
            if digest != subject.files_sha256:
                return "a unrelated_proof_unbound"

            repository = f"https://github.com/{pr.slug}.git"
            suffix = ""
            with tempfile.TemporaryDirectory(prefix="merge-pr-proof-") as root:
                git_dir = os.path.join(root, "repository.git")
                template = os.path.join(root, "template")
                os.mkdir(template, 0o700)
                reader._git("b", "init", "--quiet", "--bare", f"--template={template}", git_dir)
                head_ref = reader._fetch_exact(git_dir, repository, subject.head, "head")
                base_ref = reader._fetch_exact(git_dir, repository, base_oid, "base")
                first_parent = reader._first_parent_commits(git_dir, head_ref)
                selection = {}
                hardening_paths = set()
                applied_patch = _applied_patch(
                    reader, history, receipts, approved, subject.head, git_dir, repository)
                if applied_patch:
                    kind = "exact"
                else:
                    try:
                        chosen, kind, delta, carried = reader.select_approved_head(
                            state, receipts, first_parent, subject.head, paths, digest,
                            git_dir=git_dir, repository=repository, head_ref=head_ref, base_ref=base_ref,
                            store="", number=pr.number, slug=pr.slug,
                            honour_waiver=False, stop_at_single_family=True, outcome=selection,
                            hardening_paths=hardening_paths,
                        )
                    except reader.Refusal as exc:
                        if not exact_fallback(str(exc), selection.get("nearest_kind")):
                            raise
                        kind = "exact"
                if kind == "carry":
                    if carry_settled(history):
                        return "a carry_settlement_unsupported"
                    approved = chosen
                    carried_head = carried[1]["doc"]["reviewed_head"]
                    suffix = f" carry_delta={delta.get('kind', 'none')} carried={carried_head}"
                else:
                    if approved == subject.head:
                        return "a unrelated_candidate_invalid"
                    hardening_paths.update(_guard_exact(
                        reader, state, receipts, approved, subject, paths, digest,
                        git_dir=git_dir, repository=repository, head_ref=head_ref, base_ref=base_ref,
                        gh=gh, pr=pr, applied_patch=applied_patch,
                    ))
                    # A slower review at V cannot hide a newer reviewed chain head.
                    for evidence in history.receipts:
                        head = evidence.event.payload["head"]
                        if head == approved:
                            continue
                        kind_at_head = reader._git(
                            "a", "cat-file", "--batch-check=%(objecttype)",
                            data=(head + "\n").encode("ascii"), git_dir=git_dir,
                        ).strip()
                        if kind_at_head != b"commit":
                            continue
                        if (reader._git_is_ancestor("a", approved, head, git_dir=git_dir)
                                and reader._git_is_ancestor("a", head, subject.head, git_dir=git_dir)):
                            return "a unrelated_candidate_invalid"
            line = (f"ok unrelated approved={approved} head={subject.head} conditions=a,b,c,d,e "
                    f"base={subject.base} base_oid={base_oid} files_sha256={digest}{suffix}")
            identities = {e.label: e.identity for e in history.effective}
            return NativeProof(line, history.identity,
                               frozenset(identities[path] for path in hardening_paths))
        except reader.Refusal as exc:
            return str(exc).removeprefix("unrelated_update_refused: ")
        except RG.refusal.Refusal as exc:
            return exc.line()
    return prove
