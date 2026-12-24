"""Confirmed decision writes bind to proposals and leave markdown unchanged."""
import os
from pathlib import Path
import subprocess
import sys

import shutil
import pytest


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills" / "_lib"))
from ledger.store import open_ledger, open_ledger_readonly  # noqa: E402
sys.path.insert(0, str(ROOT / "scripts" / "tests"))
from test_reviewed_head import LogRig, rec, N1
import row_state_writeback as writer

HEAD = "a" * 40
MERGED = "b" * 40
RECORD = "D1: chose indexed records — reversible by restoring the prior format"
RECEIPT_KEY = "row-item:decisions:DE2"


def ledger_of(context):
    return context[0].parent / "ledger.db"


def receipt_event(context):
    db = ledger_of(context)
    lg = open_ledger_readonly(db)
    try:
        return lg.event_by_key(RECEIPT_KEY)
    finally:
        lg.close()


def plant_receipt(context, text):
    with open_ledger(ledger_of(context)) as lg:
        lg.append(kind="item.note", item_id="DE2", payload={"text": text},
                  idempotency_key=RECEIPT_KEY, harness="fixture")


@pytest.fixture
def context(tmp_path):
    sot = tmp_path / "wave.md"
    sot.write_text("| DE2 | Title | builder | M | source | tag |\n\n**DE2**\ncontract: v3\n"
                   "INTENT: MECHANICAL\nORIGIN: requested\nGOAL: records\nOUTCOME: written\n"
                   "QUESTIONS: none\nDECISIONS: none yet\n")
    (tmp_path / "reader").mkdir()
    rig = LogRig(tmp_path / "reader")
    rig.seed(rec(N1, head=HEAD, approved="c" * 40, path="unrelated", repo="owner/repo", pr=42))
    for path in (ROOT / "scripts").iterdir():
        if not (rig.scripts / path.name).exists():
            if path.name in ("row-item.sh", "row_item.py", "row_close_key.py", "ledger", "roll-land.sh"):
                shutil.copy2(path, rig.scripts / path.name)
            else:
                (rig.scripts / path.name).symlink_to(path, target_is_directory=path.is_dir())
    (rig.tmp / "skills" / "session-handoff").mkdir(parents=True)
    (rig.tmp / "skills" / "_lib").symlink_to(ROOT / "skills" / "_lib", target_is_directory=True)
    shutil.copy2(ROOT / "skills" / "session-handoff" / "row_state_writeback.py",
                 rig.tmp / "skills" / "session-handoff" / "row_state_writeback.py")
    shutil.copy2(ROOT / "skills" / "session-handoff" / "close_ledger.py",
                 rig.tmp / "skills" / "session-handoff" / "close_ledger.py")
    decision_return = tmp_path / "return.md"
    packet = tmp_path / "packet.md"
    job = rig.scratch / "DE2"
    job.mkdir(parents=True)
    (job / "pr-number.txt").write_text("42\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text('''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["api", "graphql"]:
    message = "t" if os.environ.get("UNBOUND") else "t\\n\\nMerge-Attempt: ''' + N1 + '''"
    if os.environ.get("UNBOUND") == "gated":
        message = "t\\n\\nGated-Merge: gated-merge"
    print(json.dumps({"data": {"repository": {"pullRequest": {
        "state": "MERGED", "headRefOid": "''' + HEAD + '''",
        "mergeCommit": {"oid": "''' + MERGED + '''", "message": message}}}}}))
    raise SystemExit(0)
if args[:2] == ["pr", "view"]:
    field = args[args.index("--json") + 1]
    if field == "headRefOid":
        print(json.dumps({"headRefOid": "''' + "c" * 40 + '''"}))
        raise SystemExit(0)
    if field == "mergedAt,mergeCommit,headRefOid":
        print(json.dumps({"mergedAt": os.environ.get("MERGED_AT"),
                          "mergeCommit": {"oid": "''' + MERGED + '''"},
                          "headRefOid": "''' + HEAD + '''"}))
    else:
        sys.exit("unexpected view " + field)
else:
    sys.exit("unexpected gh " + str(args))
''')
    gh.chmod(0o755)
    # The row's ledger item, as the launch's ensure leaves it.
    with open_ledger(tmp_path / "ledger.db") as lg:
        lg.append(kind="item.created", item_id="DE2",
                  payload={"type": "ticket", "title": "seeded DE2", "status": "open"},
                  idempotency_key="seed:DE2", harness="fixture")
    return sot, decision_return, packet, job.parent, bin_dir


def invoke(context, *, present=True, merge=True, ledger=True, unbound=False, harness=None):
    sot, decision_return, packet, scratch, bin_dir = context
    if present:
        decision_return.write_text("## Decisions\n" + RECORD + "\n")
    value = writer.decision_value(decision_return, "owner/repo#42")
    if ledger and value is not None and len(value.encode()) <= 100_000:
        with open_ledger(ledger_of(context)) as lg:
            key = "row-item:decisions-proposed:DE2:" + "c" * 40
            if lg.event_by_key(key) is None:
                lg.append(kind="item.note", item_id="DE2", payload={"text": "DECISIONS: " + value},
                          idempotency_key=key, harness="fixture")
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEDGER_")}
    env.update(PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
               MERGED_AT="2026-10-02T12:00:00Z" if merge else "")
    root = sot.parent / "reader"
    env.update(HOME=str(root / "home"), TMPDIR=str(root / "lane-tmp"))
    if harness is not None:
        env["LEDGER_HARNESS"] = harness
    if unbound:
        env["UNBOUND"] = str(unbound)
    if ledger:
        env["LEDGER_DB"] = str(ledger_of(context))
    cmd = ["bash", str(root / "scripts/roll-land.sh"), "--scratch", str(scratch),
           "--repo", "owner/repo", "--confirm-merge",
           "--decision-return", str(decision_return), "--packet", str(packet), "DE2"]
    return subprocess.run(cmd, text=True, capture_output=True, env=env)


def test_confirmed_merge_records_pointer_grain(context):
    before = context[0].read_bytes()
    result = invoke(context)
    assert result.returncode == 0, result.stderr
    assert context[0].read_bytes() == before
    assert not context[2].exists()
    event = receipt_event(context)
    assert event.payload == {"text": "DECISIONS: " + RECORD + " — owner/repo#42"}
    assert event.item_id == "DE2"
    assert event.harness == "roll-land"


def test_missing_return_is_owed_in_stderr_and_packet(context):
    result = invoke(context, present=False)
    assert result.returncode == 0, result.stderr
    assert "DECISIONS: none yet" in context[0].read_text()
    assert "DECISIONS owed: DE2" in result.stderr
    assert context[2].read_text() == "DECISIONS owed: DE2\n"
    assert receipt_event(context) is None, "an owed decision writes neither store"


def test_non_merge_writes_nothing(context):
    result = invoke(context, merge=False)
    assert "DECISIONS: none yet" in context[0].read_text()
    assert not context[2].exists()
    assert result.returncode != 0


def test_rationale_stays_in_return(context):
    context[1].write_text("## Decisions\n- D1: chose indexed records because the digest needs a compact index — reversible by restoring the prior format\n")
    result = invoke(context, present=False)
    assert result.returncode == 0, result.stderr
    assert receipt_event(context).payload["text"] == "DECISIONS: D1: chose indexed records — reversible by restoring the prior format — owner/repo#42"


def test_explicit_empty_attestation(context):
    context[1].write_text("## Decisions\nDECISIONS: none — no material decision this build\n")
    result = invoke(context, present=False)
    assert result.returncode == 0, result.stderr
    assert receipt_event(context).payload["text"].startswith("DECISIONS: none — no material decision this build (builder-attested, transcribed ")
    assert "DECISIONS: none yet" in context[0].read_text()
    assert not context[2].exists()


def test_omitted_return_reports_owed_after_confirmed_merge(context):
    sot, _, packet, scratch, bin_dir = context
    env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
               MERGED_AT="2026-10-02T12:00:00Z")
    cmd = ["bash", str(ROOT / "scripts/roll-land.sh"), "--scratch", str(scratch),
           "--repo", "owner/repo", "--confirm-merge",
           "--packet", str(packet), "DE2"]
    result = subprocess.run(cmd, text=True, capture_output=True, env=env)
    assert result.returncode == 0, result.stderr
    assert "DECISIONS: none yet" in sot.read_text()
    assert "DECISIONS owed: DE2" in result.stderr
    assert packet.read_text() == "DECISIONS owed: DE2\n"


def test_land_rejects_writeback_options_without_confirmation(context):
    sot, _, _, scratch, bin_dir = context
    result = subprocess.run(["bash", str(ROOT / "scripts/roll-land.sh"),
                             "--scratch", str(scratch), "--repo", "owner/repo",
                             "--sot", str(sot), "DE2"], text=True, capture_output=True,
                            env=dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"]))
    assert result.returncode == 2, result.stderr
    assert "writeback options require --confirm-merge" in result.stderr


def test_confirmed_merge_requires_packet_before_merge(context):
    sot, _, _, scratch, bin_dir = context
    env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
               MERGED_AT="2026-10-02T12:00:00Z")
    cmd = ["bash", str(ROOT / "scripts/roll-land.sh"), "--scratch", str(scratch),
           "--repo", "owner/repo", "--confirm-merge", "--sot", str(sot), "DE2"]
    result = subprocess.run(cmd, text=True, capture_output=True, env=env)
    assert result.returncode == 2, result.stderr
    assert "--packet" in result.stderr
    assert "DECISIONS: none yet" in sot.read_text()


def test_land_present_decision_ignores_invalid_markdown(context):
    context[0].write_text("invalid source\n")
    result = invoke(context)
    assert result.returncode == 0, result.stderr
    assert receipt_event(context) is not None
    assert not context[2].exists()


@pytest.mark.parametrize("cause", ["terminal", "no-ledger"])
def test_a_refused_ledger_write_fails_the_merge_path_as_today(context, cause):
    """A failed write after merge returns 2 and records the failure once."""
    if cause == "terminal":
        plant_receipt(context, "DECISIONS: D1: an earlier record — reversible — owner/repo#42")
    for attempt in range(2):
        result = invoke(context, ledger=cause != "no-ledger")
        assert result.returncode == 2, result.stderr
        assert "DECISIONS writeback failed: DE2" in result.stderr
        assert "row_state_decisions_ledger_refused DE2" in result.stderr
    assert "DECISIONS: none yet" in context[0].read_text()
    assert context[2].read_text() == "DECISIONS writeback failed: DE2\n"
    if cause == "terminal":
        assert "row_item_decisions_terminal DE2" in result.stderr
        assert receipt_event(context).payload["text"].startswith("DECISIONS: D1: an earlier record")
    else:
        assert "row_item_usage" in result.stderr
        assert receipt_event(context) is None


def test_a_record_holding_the_separator_lands_in_ledger(context):
    """A separator in record text is preserved in the receipt, not copied into markdown."""
    record = "D1: preserve alpha · beta ordering — reversible"
    context[1].write_text("## Decisions\n" + record + "\n")
    result = invoke(context, present=False)
    assert result.returncode == 0, result.stderr
    value = record + " — owner/repo#42"
    assert "DECISIONS: none yet\n" in context[0].read_text()
    assert receipt_event(context).payload == {"text": "DECISIONS: " + value}
    assert not context[2].exists()


def test_an_over_cap_decision_is_owed_by_name_after_the_merge(context):
    """A value past the verb's byte bound is owed (exit 0, packet once), never a failure."""
    tail = " — reversible — owner/repo#42"
    record = "D1: " + "x" * (100_001 - len(("D1: " + tail).encode())) + " — reversible"
    context[1].write_text("## Decisions\n" + record + "\n")
    for _attempt in range(2):
        result = invoke(context, present=False)
        assert result.returncode == 0, result.stderr
        assert "row_state_decisions_over_cap DE2 bytes=100001 max=100000" in result.stderr
        assert "DECISIONS owed: DE2" in result.stderr
        assert "DECISIONS writeback failed" not in result.stderr
    assert "DECISIONS: none yet" in context[0].read_text()
    assert context[2].read_text() == "DECISIONS owed: DE2\n"
    assert receipt_event(context) is None


def test_the_ledger_harness_label_follows_explicit_label(context):
    result = invoke(context, harness="seat-harness")
    assert result.returncode == 0, result.stderr
    assert receipt_event(context).harness == "seat-harness"


@pytest.mark.parametrize("body", ["hand", "gated"])
def test_land_unbound_merge_writes_no_receipt(context, body):
    result = invoke(context, unbound=body)
    assert result.returncode == 2, result.stderr
    assert "row_item_decisions_unbound DE2" in result.stderr
    assert receipt_event(context) is None
    assert context[2].read_text() == "DECISIONS writeback failed: DE2\n"


@pytest.mark.parametrize("bound", [True, False], ids=["J3-approved-copy", "J4-hand-merge"])
@pytest.mark.parametrize("inherited", [False, True])
def test_proposal_merge_writeback_show_lint_chain(tmp_path, bound, monkeypatch, inherited):
    """Real proposal/record/reader/receipt chain through merge-pr.sh; GitHub and the entry are stubs.

    The stub entry binds the approved head with the reader's own record verb and
    merges, as a bound merge did before the swap.
    """
    import test_merge_pr as merge

    isolation = merge.receipt_rig.decisions_home(monkeypatch, tmp_path, inherited)
    rig = merge.Rig(tmp_path)
    repo, approved, head = merge.unrelated_history(rig)
    assert approved != head
    scripts = rig.script.parent
    # The ledger reader (a merge the entry made) imports the entry's records module.
    for name in ("row-item.sh", "row_item.py", "row_close_key.py", "ledger", *('row_pr_link.py', 'merge_pr_records.py', 'review_records.py', 'merge_pr_decisions.py', 'merge_pr_runs.py')):
        shutil.copy2(ROOT / "scripts" / name, scripts / name)
    skills = tmp_path / "skills"
    skills.mkdir()
    (skills / "_lib").symlink_to(ROOT / "skills/_lib", target_is_directory=True)
    shutil.copytree(ROOT / "skills/session-handoff", skills / "session-handoff",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    _, env = rig.command(extra_env={"MERGE_TEST_REPOSITORY": str(tmp_path / "origin.git")})
    (scripts / "merge_pr_gate.py").write_text(f"""import os, subprocess, sys
here = os.path.dirname(os.path.abspath(__file__))
url, head = sys.argv[1:3]
record = subprocess.run(
    [sys.executable, "-I", os.path.join(here, "review_receipts.py"), "reviewed-head-record",
     {str(rig.store)!r}, "--repo", "example/repo", "--pr", "7", "--head", head,
     "--approved", {approved!r}, "--path", "unrelated"], capture_output=True, text=True, check=True)
attempt = record.stdout.strip().rsplit("=", 1)[1]
subprocess.run(["gh", "pr", "merge", url, "--squash", "--match-head-commit", head,
                "--body", "Merge-Attempt: " + attempt], capture_output=True, check=True)
print("merge-pr: merged " + url + " head=" + head + " squash")
""")
    db = Path(env["LEDGER_DB"])
    with open_ledger(db) as lg:
        lg.append(kind="item.created", item_id="DE2",
                  payload={"type": "ticket", "title": "chain", "status": "open"},
                  idempotency_key="seed:DE2", harness="fixture")

    def run(*args):
        return subprocess.run(args, cwd=repo, env=env, text=True, capture_output=True, timeout=60)

    def row(verb, *args):
        return run("bash", str(scripts / "row-item.sh"), verb, "DE2", *args,
                   "--db", str(db), "--harness", "chain", "--agent", "chain")

    decision_return = tmp_path / "return.md"
    decision_return.write_text("## Decisions\n" + RECORD + "\n")
    writer_path = skills / "session-handoff/row_state_writeback.py"
    derived = run("python3", str(writer_path), "--derive-only", "--row", "DE2",
                  "--pr", "example/repo#7", "--decision-return", str(decision_return))
    assert derived.returncode == 0, derived.stderr
    value = derived.stdout.rstrip("\n")
    proposal = row("decisions-propose", "--value", value, "--head", approved)
    assert proposal.returncode == 0, proposal.stderr
    rig.items = "DE2"
    landed = merge.run_unrelated(rig, repo, approved, head)
    assert landed.returncode == 0, landed.stderr
    assert merge.records(rig.store)[-1][3:5] == (head, approved)
    assert len(rig.merges()) == 1
    merge.receipt_rig.assert_decisions_home(isolation)
    if not bound:
        # GitHub reports a hand-merge body, with no Merge-Attempt binding.
        (tmp_path / "merge-message").write_text("t")

    sot = tmp_path / "wave.md"
    sot.write_text("| DE2 | Title | builder | M | source | tag |\n\n**DE2**\ncontract: v3\n"
                   "INTENT: MECHANICAL\nORIGIN: requested\nGOAL: records\nOUTCOME: written\n"
                   "QUESTIONS: none\nDECISIONS: none yet\n\nDE2 merged " + "d" * 40 + "\n")
    before = sot.read_bytes()
    written = run("python3", str(writer_path), "--row", "DE2",
                  "--pr", "example/repo#7", "--head", head, "--merged", "d" * 40,
                  "--decision-return", str(decision_return), "--receipts", str(rig.store),
                  "--db", str(db), "--harness", "chain", "--agent", "chain")
    assert sot.read_bytes() == before

    def lint():
        return run("python3", str(skills / "session-handoff/row_state_lint.py"),
                   str(sot), "--rows", "DE2", "--db", str(db))

    if bound:
        assert written.returncode == 0, written.stderr
        with open_ledger_readonly(db) as lg:
            stored = lg.event_by_key(RECEIPT_KEY)
            proposed = lg.event_by_key("row-item:decisions-proposed:DE2:" + approved)
            assert stored.payload == proposed.payload
        shown = row("decisions-show")
        assert shown.returncode == 0, shown.stderr
        assert shown.stdout == "DECISIONS: " + value + "\n"
        checked = lint()
        assert checked.returncode == 0, checked.stderr
    else:
        assert written.returncode == 2, written.stderr
        assert "row_item_decisions_unbound DE2" in written.stderr
        with open_ledger_readonly(db) as lg:
            assert lg.event_by_key(RECEIPT_KEY) is None
        checked = lint()
        assert checked.returncode == 1, checked.stderr
        assert "merged_without_receipt DE2" in checked.stdout
        waived = row("note", "hand merge lacks reviewed-head binding", "--key", "decisions-waiver")
        assert waived.returncode == 0, waived.stderr
        checked = lint()
        assert checked.returncode == 0, checked.stderr
        assert "row_state_lint: decisions_waived DE2 hand merge lacks reviewed-head binding" in checked.stderr
        shown = row("decisions-show")
        assert shown.returncode == 1
        assert shown.stderr == "row_item_decisions_waived DE2\n"


@pytest.mark.parametrize("empty", [False, True])
def test_prepared_candidate_agrees_with_confirm_merge(context, empty):
    """No hand-written proposal; prepare and confirm share the return parser."""
    _, decision_return, _, _, bin_dir = context
    decision_return.write_text(
        "## Decisions\n" + ("none — no material decision this build" if empty else RECORD) + "\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith("LEDGER_")}
    env.update(HOME=str(context[0].parent / "reader" / "home"),
               PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
               LEDGER_DB=str(ledger_of(context)))
    prepared = subprocess.run(
        [sys.executable, str(ROOT / "scripts/roll-prepare-decisions.py"),
         "DE2", str(decision_return), "c" * 40, "--pr", "owner/repo#42"],
        env=env, text=True, capture_output=True, timeout=10)
    assert prepared.returncode == 0, prepared.stderr
    result = invoke(context, present=False)
    assert result.returncode == 0, result.stderr
    event = receipt_event(context)
    assert event is not None, "prepared proposal did not become a merge receipt"
    candidate = decision_return.with_name(decision_return.name + ".decisions-" + "c" * 40 + ".txt")
    assert event.payload["text"] == "DECISIONS: " + candidate.read_text().rstrip("\n"), "row_item_decisions_mismatch"
