"""Shared toolkit policy and fresh, single-subject review-gate construction."""
from __future__ import annotations

import io
import os
from pathlib import Path
import re
import shutil

import merge_pr_unrelated
from merge_pr_records import LedgerSide, MergePrRecords, SettlingRecords, load_reader
from review_records import review_gate, toolkit_guard_patterns

RG = review_gate()

# Do not import row_item: its checkout-local ledger must not preempt the plugin loader.
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}")
ROUND_END_RE = re.compile(r"-r[0-9]+(fix|reviewfix|cifix)\Z", re.IGNORECASE)
ROUND_FIX_RE = re.compile(r"-fix-r[0-9]+", re.IGNORECASE)


def closable_item(item):
    return bool(LABEL_RE.fullmatch(item) and item[:3].lower() != "rm-"
                and not ROUND_END_RE.search(item) and not ROUND_FIX_RE.search(item))


def closable_items(items):
    for item in items:
        if not closable_item(item):
            RG.refusal.refuse("items_id_invalid", item)
    return items


def parse(argv):
    parser = RG.grammar.parse_check_args if argv[:1] == ["check"] else RG.grammar.parse_merge_args
    args = parser(argv)
    closable_items(args.items)
    return args


def plugin_root(environ):
    command = shutil.which("ledger", path=environ.get("PATH", ""))
    if command is None:
        return ""
    root = Path(command).resolve().parent.parent
    return str(root) if (root / ".claude-plugin/plugin.json").is_file() else ""


def read_files(gh, subject):
    pr = RG.grammar.parse_pr_url(subject.url)
    state = RG.github.read_state(gh, pr)
    if state["headRefOid"] != subject.head:
        raise ValueError("head moved while reading comparison files")
    result = gh.run(["api", "--jq", RG.github.COMPARE_FILES_JQ,
                     RG.github.compare_endpoint(pr, state)])
    if result.returncode != 0:
        raise RuntimeError("comparison files unreadable")
    return result.stdout, state["changedFiles"]


def train_veto(gh, pr):
    """A train carrier never merges, independently of the public flag refusal."""
    reader = load_reader()
    argv = ["api", "graphql", "-f", f"query={reader.PR_IDENTITY_QUERY}",
            "-f", f"owner={pr.owner}", "-f", f"name={pr.repo}", "-F", f"number={pr.number}"]
    try:
        result = gh.run(argv)
    except Exception as exc:
        RG.refusal.refuse("pr_identity_unreadable", f"gh api graphql failed: {type(exc).__name__}")
    if result.returncode != 0 or type(result.stdout) is not bytes:
        RG.refusal.refuse("pr_identity_unreadable", "gh api graphql failed")
    MergePrRecords._reader_call(reader, "identity_check", result.stdout)


def build(args, *, environ, gh, err, plugin_check=None, prover_factory=None, decisions_runner=None):
    environ["PYTHONPATH"] = plugin_root(environ)
    database = environ.get("LEDGER_DB")
    inner = (SettlingRecords(database, plugin_check=plugin_check, guard_patterns=toolkit_guard_patterns())
             if database else RG.records.UnfilledRecords())
    ledger = LedgerSide(inner)
    capture = None
    state_argv = ["api", "graphql", "-f", f"query={RG.github.STATE_QUERY}",
                  "-f", f"owner={args.pr.owner}", "-f", f"name={args.pr.repo}",
                  "-F", f"number={args.pr.number}"]

    class CapturingGh:
        def run(self, argv):
            nonlocal capture
            first_state = capture is None and argv == state_argv
            result = gh.run(argv)
            if first_state and result.returncode == 0:
                capture = result.stdout
            return result

    transport = CapturingGh()
    factory = prover_factory or merge_pr_unrelated.make_prover
    prover = factory(inner, ledger=ledger, gh=transport, initial_state=lambda: capture)
    records = MergePrRecords(inner, read_files=lambda s: read_files(transport, s),
                             prover=prover, ledger=ledger, err=err, items=args.items,
                             decisions_runner=decisions_runner,
                             harness=environ.get("LEDGER_HARNESS") or "merge-pr")
    train_veto(gh, args.pr)
    return records, transport


def admit(url, head, items):
    """Read through round cap and recheck the snapshot, not CI or merge intent."""
    argv = ["check", url, head, "--items", ",".join(items)]
    args = parse(argv)
    err = io.StringIO()
    records, transport = build(args, environ=os.environ, gh=RG.gh.GhTransport(shutil.which("gh")), err=err)
    admission = RG.gate.admit(argv, records=records, gh=transport,
                              store_check=RG.store.StoreCheck.shipped(), err=err)
    if admission is None:
        raise ValueError(err.getvalue().strip() or "ledger admission refused")
    key = RG.records.merge_key(args.pr.key, args.pr.number, head)
    decision = records.approval_decision(admission.item, key)
    if (admission.url != url or admission.head != head or admission.items != tuple(items)
            or decision.item != admission.item or decision.key != key
            or (decision.conditions is None and decision.approved_head != head)):
        RG.refusal.refuse("substitution_key_mismatch", key)
    return admission, decision
