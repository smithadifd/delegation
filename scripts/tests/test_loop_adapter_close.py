"""Link and close contracts on the real vendored ledger; GitHub is a PATH stub."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from test_loop_adapter import (ADAPTER, H1, H2, SEAMS, Rig, load_adapter, open_hand_off, run_in_process,
                               take_over)
from ledger import loop, receipts, schema, store

HEAD = "a" * 40
OTHER = "b" * 40
COMMIT = "c" * 40
TARGET = "https://github.com/owner/repo/pull/17"
KEY = f"merge:owner/repo#17:{HEAD}"


def prepared(tmp_path, *, handed=True):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    if handed:
        rig.hand_off("ROW-1")
    else:
        rig.take("ROW-1", H1)
    return rig


def test_lk1_link_and_exact_retry(tmp_path):
    rig = prepared(tmp_path)
    before = rig.events()
    result = rig.run("link-pr", "ROW-1", "owner/repo", "17")
    assert result.returncode == 0, result.stderr
    written = rig.events()[len(before):]
    assert len(written) == 1
    assert written[0].payload == {"rel": "pr", "target": TARGET}
    assert written[0].idempotency_key == f"loop:ROW-1:pr-link:{TARGET}"
    assert f"target={TARGET}" in result.stdout
    assert "created=true" in result.stdout
    before = rig.events()
    again = rig.run("link-pr", "ROW-1", "owner/repo", "17")
    assert again.returncode == 0, again.stderr
    assert "created=false" in again.stdout
    assert rig.events() == before


def link(rig):
    with rig.lib() as lg:
        loop.link_pull_request(lg, "ROW-1", H1, "owner/repo", 17)


def gh(rig, answer=None, *, status=0, missing=False, then=None):
    """Only the stub directory is searched; even the missing case cannot reach live gh.

    THEN: adapter arguments the stub runs first, in its own process with the
    caller's environment (so as the same pinned seat), while the close waits
    on GitHub; its exit code and output land in gh-then.
    """
    bin_dir = rig.base / "bin"
    bin_dir.mkdir(exist_ok=True)
    program = bin_dir / "gh"
    if program.exists():
        program.unlink()
    if not missing:
        payload = answer if answer is not None else {
            "state": "MERGED", "headRefOid": HEAD, "mergeCommit": {"oid": COMMIT}}
        text = payload if isinstance(payload, str) else json.dumps(payload)
        first = ""
        if then:
            first = (f"import subprocess\n"
                     f"done = subprocess.run(['bash', {str(ADAPTER)!r}, *{list(then)!r}], "
                     f"capture_output=True, text=True)\n"
                     f"open({str(rig.base / 'gh-then')!r}, 'w').write("
                     f"str(done.returncode) + '\\n' + done.stdout + done.stderr)\n")
        program.write_text(
            f"#!{sys.executable}\nimport sys\n{first}"
            f"open({str(rig.base / 'gh-calls')!r}, 'a').write(repr(sys.argv[1:]) + '\\n')\n"
            f"print({text!r})\nsys.exit({status})\n", encoding="utf-8")
        program.chmod(0o755)
    # The command wrapper also needs Python and dirname, but never the host gh.
    for name, path in (("python3", sys.executable), ("dirname", "/usr/bin/dirname"), ("bash", "/bin/bash")):
        dest = bin_dir / name
        if not dest.exists():
            dest.symlink_to(path)
    return rig.env(PATH=str(bin_dir))


def merged_rig(tmp_path, *, handed=True):
    rig = prepared(tmp_path, handed=handed)
    link(rig)
    return rig


def record(rig, state="finished", head=HEAD):
    fields = {"key": f"merge:owner/repo#17:{head}", "pr": TARGET, "head": head}
    with rig.lib() as lg:
        result = receipts.write_merge_intent(lg, "ROW-1", fields)
        if state == "finished":
            result = receipts.write_merge_done(lg, "ROW-1", fields)
    return result.event


def refuse(rig, result, before, name):
    assert result.returncode == 3, result.stdout + result.stderr
    assert result.stderr.startswith(name + " ROW-1"), result.stderr
    assert result.stdout == ""
    assert rig.events() == before, "refusal wrote events"


def test_cl1_close_order_target_keys_and_no_open_handoff(tmp_path):
    rig = merged_rig(tmp_path)
    before = rig.events()
    result = rig.run("close", "ROW-1", env=gh(rig))
    assert result.returncode == 0, result.stderr
    events = rig.events()[len(before):]
    assert [e.kind for e in events] == ["loop.done", "item.state", "loop.intent", "loop.done", "loop.closed"]
    build, stamp, intent, done, closed = events
    assert build.payload["operation"] == "build" and build.payload["outcome"] == "merged"
    assert stamp.payload["claim"] == H1 and stamp.payload["expires_at"]
    assert intent.payload == {"operation": "merge", "operation_id": f"merge-{HEAD}",
                              "target": TARGET, "head": HEAD}
    assert done.payload == {"operation": "merge", "operation_id": f"merge-{HEAD}",
                            "intent_event_id": intent.id, "target": TARGET, "head": HEAD,
                            "outcome": "merged", "source": "github"}
    assert closed.payload == {"merge_done_event_id": done.id}
    assert closed.idempotency_key == "loop:ROW-1:closed"
    assert rig.row("ROW-1")["status"] == "closed"
    assert open_hand_off(rig, "ROW-1") is None, "close stranded the open hand-off"
    assert f"head={HEAD} record=none" in result.stdout
    calls = (rig.base / "gh-calls").read_text().splitlines()
    assert len(calls) == 1
    assert TARGET in calls[0]


@pytest.mark.parametrize("state,head,expected", [
    ("finished", HEAD, "finished"), ("started", HEAD, "refuse"), ("started", OTHER, "absent")])
def test_cl2_to_cl4_merge_record_state_is_head_bound(tmp_path, state, head, expected):
    rig = merged_rig(tmp_path)
    event = record(rig, state, head)
    before = rig.events()
    result = rig.run("close", "ROW-1", env=gh(rig))
    if expected == "refuse":
        refuse(rig, result, before, "loop_adapter_merge_unreconciled")
        assert KEY in result.stderr and "review-gate recover" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        done = [e for e in rig.events() if e.kind == "loop.done" and e.payload["operation"] == "merge"][0]
        source = f"review.merge-done:{event.id}" if expected == "finished" else "github"
        assert done.payload["source"] == source
        assert f"record={event.id if expected == 'finished' else 'none'}" in result.stdout


BAD_GH = {
    "open": {"state": "OPEN", "headRefOid": HEAD, "mergeCommit": {"oid": COMMIT}},
    "closed": {"state": "CLOSED", "headRefOid": HEAD, "mergeCommit": {"oid": COMMIT}},
    "missing": None, "nonzero": None, "json": "{", "array": [],
    "no-commit": {"state": "MERGED", "headRefOid": HEAD, "mergeCommit": None},
    "bad-commit": {"state": "MERGED", "headRefOid": HEAD, "mergeCommit": {"oid": "x" * 40}},
    "bad-head": {"state": "MERGED", "headRefOid": "x" * 40, "mergeCommit": {"oid": COMMIT}},
}


@pytest.mark.parametrize("case", BAD_GH)
def test_cl5_unmerged_or_unreadable_writes_nothing(tmp_path, case):
    rig = merged_rig(tmp_path)
    before = rig.events()
    env = gh(rig, BAD_GH[case], status=7 if case == "nonzero" else 0, missing=case == "missing")
    refuse(rig, rig.run("close", "ROW-1", env=env), before, "loop_adapter_close_not_merged")


@pytest.mark.parametrize("proof", ["record", "note"])
def test_cl6_cl7_cached_proof_never_replaces_live_github(tmp_path, proof):
    rig = merged_rig(tmp_path)
    if proof == "record":
        record(rig)
    else:
        rig.append("item.note", {"text": f"closed: merged by merge-pr.sh at head {HEAD}"}, "ROW-1")
    before = rig.events()
    refuse(rig, rig.run("close", "ROW-1", env=gh(rig, BAD_GH["open"])), before,
           "loop_adapter_close_not_merged")


@pytest.mark.parametrize("case,name", [
    ("unmanaged", "loop_adapter_not_managed"), ("no-pr", "loop_adapter_close_no_pr"),
    ("foreign", "loop_adapter_handoff_open"), ("doubled", "loop_adapter_handoff_open"),
    ("noncanonical", "loop_adapter_close_pr_invalid"), ("multiple", "loop_adapter_close_pr_invalid"),
])
def test_cl8_admission_refuses_before_github(tmp_path, case, name):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    if case != "unmanaged":
        if case == "foreign":
            rig.foreign_hand_off("ROW-1", H1, controller="other")
        else:
            rig.hand_off("ROW-1")
    if case not in ("unmanaged", "no-pr"):
        link(rig)
    if case in ("doubled", "noncanonical", "multiple"):
        # Restore/import is a real corruption boundary; bypassing schema is confined to this fixture.
        with rig.lib() as lg:
            lg._conn.execute("DROP TRIGGER events_no_update")
            if case == "noncanonical":
                lg._conn.execute("UPDATE events SET payload = ? WHERE kind = 'item.linked' AND "
                                 "json_extract(payload, '$.rel') = 'pr'",
                                 (json.dumps({"rel": "pr", "target": "owner/repo#17"}),))
            else:
                kind = "loop.intent" if case == "doubled" else "item.linked"
                event = next(e for e in lg.events(item_id="ROW-1") if e.kind == kind and
                             (kind != "item.linked" or e.payload.get("rel") == "pr"))
                payload = dict(event.payload)
                if case == "doubled":
                    payload["operation_id"] = "build-second"
                lg._conn.execute(
                    "INSERT INTO events (kind,payload,payload_version,item_id,idempotency_key,recorded_at,prev_hash,hash) "
                    "SELECT kind,?,payload_version,item_id,?,recorded_at,prev_hash,'fixture:duplicate' FROM events WHERE id = ?",
                    (json.dumps(payload), "fixture:duplicate", event.id))
    before = rig.events()
    refuse(rig, rig.run("close", "ROW-1", env=gh(rig)), before, name)
    assert not (rig.base / "gh-calls").exists(), "admission failure called GitHub"


def test_cl9_lost_claim_writes_no_build_result(tmp_path):
    rig = merged_rig(tmp_path)
    take_over(rig, "ROW-1", H2)
    before = rig.events()
    refuse(rig, rig.run("close", "ROW-1", env=gh(rig)), before, "loop_adapter_claim_lost")


@pytest.mark.parametrize("site", ["build", "intent", "result", "close"])
def test_cl9_claim_raced_at_each_write(tmp_path, monkeypatch, capsys, site):
    rig = merged_rig(tmp_path, handed=site != "intent")
    env = gh(rig)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    name = {"build": "finish_operation", "intent": "claim_operation",
            "result": "finish_operation", "close": "close_item"}[site]
    original = getattr(loop, name)
    mark = []

    def raced(*args, **kwargs):
        operation = args[2] if name != "close_item" else "close"
        expected = {"build": "build", "intent": "merge", "result": "merge", "close": "close"}[site]
        if operation == expected:
            take_over(rig, "ROW-1", H2)
            mark.extend(rig.events())
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, name, raced)
    code = load_adapter().main(["close", "ROW-1"])
    out = capsys.readouterr()
    assert code == 3, "raced write accepted a lost claim: " + out.out + out.err
    assert out.err.startswith("loop_adapter_claim_lost ROW-1"), out.err
    assert mark and rig.events() == mark, "raced write appended after the claim moved"


@pytest.mark.parametrize("stop", ["build", "intent", "result", "close"])
def test_cl10_rerun_finishes_only_missing_writes(tmp_path, monkeypatch, capsys, stop):
    rig = merged_rig(tmp_path)
    for key, value in gh(rig).items():
        monkeypatch.setenv(key, value)
    name = {"build": "finish_operation", "intent": "claim_operation",
            "result": "finish_operation", "close": "close_item"}[stop]
    original = getattr(loop, name)

    class Stopped(BaseException):
        pass

    def stopped(*args, **kwargs):
        result = original(*args, **kwargs)
        operation = args[2] if name != "close_item" else "close"
        if operation == {"build": "build", "intent": "merge", "result": "merge", "close": "close"}[stop]:
            raise Stopped()
        return result

    monkeypatch.setattr(loop, name, stopped)
    with pytest.raises(Stopped):
        load_adapter().main(["close", "ROW-1"])
    monkeypatch.setattr(loop, name, original)
    stored = rig.events()
    # Source changes after the partial result; retry must not re-derive that stored payload.
    record(rig)
    assert load_adapter().main(["close", "ROW-1"]) == 0
    assert rig.events()[:len(stored)] == stored
    events = rig.events("ROW-1")
    assert len([e for e in events if e.kind == "loop.intent" and e.payload["operation"] == "merge"]) == 1
    assert len([e for e in events if e.kind == "loop.done" and e.payload["operation"] == "merge"]) == 1
    assert [e for e in events if e.kind == "loop.closed"][0].idempotency_key == "loop:ROW-1:closed"
    assert open_hand_off(rig, "ROW-1") is None
    before = rig.events()
    assert load_adapter().main(["close", "ROW-1"]) == 0
    assert rig.events() == before
    assert "no-op" in capsys.readouterr().out


def test_cl11_unpinned_holder_after_handback_no_build_result_or_pass_check(tmp_path):
    rig = merged_rig(tmp_path)
    assert rig.run("handback", "ROW-1", "handback").returncode == 0
    rig.claim("ROW-1", "person-pass")
    rig.pass_record("ROW-1", "abcd", holder="person-pass")
    before = rig.events()
    env = gh(rig)
    env.pop("CLEANUP_SEAT", None)
    env.pop("CLEANUP_ITEMS_REGISTRY", None)
    result = rig.run("close", "ROW-1", "--seat", "person-pass", env=env)
    assert result.returncode == 0, result.stderr
    assert not [e for e in rig.events()[len(before):] if e.kind == "loop.done" and
                e.payload["operation"] == "build"]


def test_cl12_foreign_open_merge_intent(tmp_path):
    rig = merged_rig(tmp_path)
    with rig.lib() as lg:
        loop.claim_operation(lg, "ROW-1", "merge", "merge-foreign", holder=H1)
    before = rig.events()
    refuse(rig, rig.run("close", "ROW-1", env=gh(rig)), before, "loop_adapter_merge_intent_foreign")


@pytest.mark.parametrize("args", [
    ["close", "ROW-1", TARGET], ["link-pr", "ROW-1", "owner/repo", "word"],
    ["link-pr", "ROW-1", "owner/repo", " 17"], ["close", "ROW-1", "--seat", "ticket-pass/abcd"],
    ["Close", "ROW-1"], ["close", "ROW-1", "--head", HEAD],
])
def test_cl13_usage_grammar(tmp_path, args):
    rig = merged_rig(tmp_path)
    before = rig.events()
    result = rig.run(*args)
    assert result.returncode == 2
    assert result.stderr.startswith("loop_adapter_usage")
    assert rig.events() == before


@pytest.mark.parametrize("case,reason", [
    ("uppercase", "bad-type:repo"), ("zero", "bad-type:pr"), ("large", "too-large:pr"),
    ("unmanaged", "loop-item-not-managed"), ("holder", "loop_adapter_claim_lost"),
    ("second", "loop-pr-link-already-exists"), ("elsewhere", "loop-pr-linked-elsewhere"),
])
def test_lk3_reserved_writer_refusals(tmp_path, case, reason):
    rig = prepared(tmp_path) if case != "unmanaged" else Rig(tmp_path)
    if case == "unmanaged":
        rig.file("ROW-1")
    if case == "holder":
        take_over(rig, "ROW-1", H2)
    if case == "second":
        with rig.lib() as lg:
            loop.link_pull_request(lg, "ROW-1", H1, "owner/repo", 18)
    if case == "elsewhere":
        rig.file("ROW-2")
        rig.append("item.linked", {"rel": "pr", "target": TARGET}, "ROW-2")
    before = rig.events()
    result = rig.run("link-pr", "ROW-1", "Owner/repo" if case == "uppercase" else "owner/repo",
                     "0" if case == "zero" else str(2**63) if case == "large" else "17")
    name = reason if case == "holder" else "loop_adapter_ledger_refused"
    refuse(rig, result, before, name)
    assert reason in result.stderr


def test_lk4_unpinned_holder_and_pinned_seat_conflict(tmp_path):
    rig = prepared(tmp_path)
    before = rig.events()
    refuse(rig, rig.run("link-pr", "ROW-1", "owner/repo", "17", "--seat", "other"), before,
           "loop_adapter_seat_conflict")
    take_over(rig, "ROW-1", "person-pass")
    result = rig.run("link-pr", "ROW-1", "owner/repo", "17", "--seat", "person-pass", seat=None)
    assert result.returncode == 0, result.stderr
    assert "holder=person-pass" in result.stdout


@pytest.mark.parametrize("damage", ["extra", "duplicate-intent", "done-first", "duplicate-done"])
def test_malformed_record_is_never_absent(tmp_path, damage):
    rig = merged_rig(tmp_path)
    event = record(rig)
    with rig.lib() as lg:
        lg._conn.execute("DROP TRIGGER events_no_update")
        lg._conn.execute("DROP TRIGGER events_no_delete")
        intent = next(e for e in lg.events(item_id="ROW-1") if e.kind == "review.merge-intent")
        if damage == "extra":
            lg._conn.execute("UPDATE events SET payload = ? WHERE id = ?",
                             (json.dumps(dict(intent.payload, extra="bad")), intent.id))
        elif damage == "done-first":
            lg._conn.execute("DELETE FROM events WHERE id = ?", (intent.id,))
        else:
            duplicate = intent if damage == "duplicate-intent" else event
            lg._conn.execute(
                "INSERT INTO events (kind,payload,payload_version,item_id,idempotency_key,recorded_at,prev_hash,hash) "
                "SELECT kind,payload,payload_version,item_id,?,recorded_at,prev_hash,'fixture:duplicate' FROM events WHERE id = ?",
                ("fixture:duplicate", duplicate.id))
    before = rig.events()
    refuse(rig, rig.run("close", "ROW-1", env=gh(rig)), before, "loop_adapter_merge_unreconciled")


def test_github_read_has_no_transaction_and_timeout_is_unreadable(tmp_path, monkeypatch, capsys):
    rig = merged_rig(tmp_path)
    original_open = store.open_ledger
    connections = []

    def opened(*args, **kwargs):
        lg = original_open(*args, **kwargs)
        connections.append(lg._conn)
        return lg

    def timeout(argv, **kwargs):
        assert argv[:3] == ["gh", "pr", "view"] and TARGET in argv
        assert all(not conn.in_transaction for conn in connections), "GitHub called inside ledger transaction"
        assert kwargs["timeout"] > 0 and not kwargs.get("shell", False)
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(store, "open_ledger", opened)
    monkeypatch.setattr(subprocess, "run", timeout)
    before = rig.events()
    code, out, err = run_in_process(rig, monkeypatch, capsys, "close", "ROW-1")
    assert code == 3 and err.startswith("loop_adapter_close_not_merged ROW-1"), out + err
    assert rig.events() == before


def test_g5_generic_close_stays_reserved_row_item_noop(tmp_path, monkeypatch):
    rig = merged_rig(tmp_path)
    record(rig)
    assert rig.run("close", "ROW-1", env=gh(rig)).returncode == 0
    before = rig.events()
    with pytest.raises(schema.ValidationError, match="reserved-transition:loop-close"):
        rig.state("ROW-1", "closed")
    result = rig.row_item_run("close", "ROW-1", "--why", "merged")
    assert result.returncode == 0, result.stderr
    assert rig.events() == before
    from review_gate_loader import load_review_gate
    rg = load_review_gate()
    recovery = rg.recovery
    GhTransport = rg.gh.GhTransport
    LedgerRecords = rg.ledger_records.LedgerRecords
    DatabasePaths = rg.records.DatabasePaths

    # The real records reader/writer, with only its store location injected.
    monkeypatch.syspath_prepend(str(ADAPTER.parent))
    from review_records import toolkit_guard_patterns
    records = LedgerRecords(str(rig.db), guard_patterns=toolkit_guard_patterns())
    paths = DatabasePaths(str(rig.db), str(rig.base / "documents"))
    monkeypatch.setattr(records, "database_paths", lambda: paths)
    monkeypatch.setattr(records, "_open", lambda write=False: rig.lib())
    answer = {"data": {"repository": {"pullRequest": {
        "state": "MERGED", "merged": True, "headRefOid": HEAD,
        "mergeCommit": {"oid": COMMIT, "message": "change (#12)\n\nbody"}}}}}
    gh(rig, answer)
    out, err = io.StringIO(), io.StringIO()
    check = SimpleNamespace(check=lambda given: given == paths)
    code = recovery.run(["recover", TARGET, HEAD, "--items", "ROW-1"], records=records,
                        gh=GhTransport(str(rig.base / "bin" / "gh")), store_check=check, out=out, err=err)
    assert code == 0, err.getvalue()
    assert out.getvalue().startswith("recovered " + TARGET)
    assert rig.events() == before


def test_foreign_close_key_refuses_before_any_write_or_github(tmp_path):
    rig = merged_rig(tmp_path)
    rig.append("item.note", {"text": "not a close"}, "ROW-1", key="loop:ROW-1:closed")
    before = rig.events()
    refuse(rig, rig.run("close", "ROW-1", env=gh(rig)), before, "loop_adapter_ledger_refused")
    assert not (rig.base / "gh-calls").exists()


# --- the close's admission, read again under each write's lock ------------------------------
# Each write's transaction first reads the same admission the pre-check read after the GitHub
# answer, on the writing connection. A race lands its write from another connection or process
# just before the writer runs; the refusal keeps the pre-check's name, exit 3, and nothing is
# written from that write on.

SITES = {"build": ("finish_operation", "build"), "intent": ("claim_operation", "merge"),
         "result": ("finish_operation", "merge"), "close": ("close_item", "close")}


def race(monkeypatch, rig, site, write, *, after=False):
    """Run WRITE once, just before SITE's writer (AFTER: just after it returns); returns (the sites
    entered, in order; the events after WRITE)."""
    entered, mark, busy = [], [], []
    sites = {value: key for key, value in SITES.items()}
    for name in ("finish_operation", "claim_operation", "close_item"):
        original = getattr(loop, name)

        def raced(*args, _name=name, _original=original, **kwargs):
            if busy:  # WRITE's own ledger calls
                return _original(*args, **kwargs)
            here = sites.get((_name, "close" if _name == "close_item" else args[2]))
            entered.append(here)
            if here != site or mark:
                return _original(*args, **kwargs)
            result = _original(*args, **kwargs) if after else None
            busy.append(True)
            try:
                write()
            finally:
                busy.clear()
            mark.extend(rig.events())
            return result if after else _original(*args, **kwargs)

        monkeypatch.setattr(loop, name, raced)
    return entered, mark


def close_in_process(rig, monkeypatch, capsys):
    """The adapter's close in this process, as the pinned roll-1 seat, with the merged GitHub stub."""
    for name in list(os.environ):
        if name.startswith("LEDGER_") or name in ("CLEANUP_SEAT", "CLEANUP_ITEMS_REGISTRY"):
            monkeypatch.delenv(name, raising=False)
    for name, value in gh(rig).items():
        monkeypatch.setenv(name, value)
    code = load_adapter().main(["close", "ROW-1"])
    out = capsys.readouterr()
    return code, out.out, out.err


def refused_under_lock(rig, result, entered, mark, site, name):
    code, out, err = result
    assert mark, "the race never ran"
    assert code == 3, out + err
    assert err.startswith(name + " ROW-1"), err
    assert out == ""
    assert rig.events() == mark, "a write landed after the injection"
    assert entered[-1] == site, f"a later writer ran after the refusal: {entered}"


def foreign_merge(rig, op="merge-foreign", **fields):
    """A merge intent the close did not write, through the ledger library as the same holder."""
    with rig.lib() as lg:
        loop.claim_operation(lg, "ROW-1", "merge", op, holder=H1, **fields)


@pytest.mark.parametrize("case", ["harness", "target", "head"])
def test_a_matching_id_intent_this_adapter_did_not_write_is_never_adopted(tmp_path, case):
    rig = merged_rig(tmp_path)
    fields = {"target": TARGET, "head": HEAD, "harness": "loop-adapter"}
    if case == "harness":
        fields["harness"] = "other-writer"  # the adapter's exact payload, another writer
    elif case == "target":
        fields["target"] = "https://github.com/owner/repo/pull/18"
    else:
        fields["head"] = OTHER
    foreign_merge(rig, f"merge-{HEAD}", **fields)
    before = rig.events()
    result = rig.run("close", "ROW-1", env=gh(rig))
    refuse(rig, result, before, "loop_adapter_merge_intent_foreign")
    assert result.stderr.split()[2] == f"merge-{HEAD}", result.stderr
    assert not [e for e in rig.events("ROW-1") if e.kind == "loop.closed"]


def test_the_same_seats_hand_off_during_the_github_read_is_the_one_write_1_finishes(tmp_path):
    rig = merged_rig(tmp_path)
    assert rig.run("handback", "ROW-1", "handback").returncode == 0
    assert open_hand_off(rig, "ROW-1") is None
    before = rig.events()
    result = rig.run("close", "ROW-1", env=gh(rig, then=["hand-off", "ROW-1"]))
    landed = (rig.base / "gh-then").read_text()
    assert landed.startswith("0\n") and "written=take,hand-off" in landed, landed
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == (f"loop-adapter close ROW-1: written=build,merge-intent,merge-result,closed "
                             f"holder={H1} head={HEAD} record=none\n")
    events = rig.events()[len(before):]
    handed = [e for e in events if e.kind == "loop.intent" and e.payload_version == 2]
    assert len(handed) == 1
    build = [e for e in events if e.kind == "loop.done" and e.payload["operation"] == "build"]
    merge = [e for e in events if e.kind == "loop.intent" and e.payload["operation"] == "merge"]
    assert len(build) == 1 and len(merge) == 1
    assert build[0].payload["operation_id"] == handed[0].payload["operation_id"]
    assert build[0].payload["outcome"] == "merged" and build[0].id < merge[0].id
    assert open_hand_off(rig, "ROW-1") is None, "close stranded the hand-off opened during the GitHub read"
    assert rig.row("ROW-1")["status"] == "closed"


def test_a_foreign_merge_started_before_the_build_result_refuses_under_its_lock(tmp_path, monkeypatch, capsys):
    rig = merged_rig(tmp_path)
    entered, mark = race(monkeypatch, rig, "build", lambda: foreign_merge(rig))
    refused_under_lock(rig, close_in_process(rig, monkeypatch, capsys), entered, mark, "build",
                       "loop_adapter_merge_intent_foreign")
    assert open_hand_off(rig, "ROW-1") is not None, "the build result was written"


@pytest.mark.parametrize("case", ["other-id", "other-harness"])
def test_a_foreign_merge_before_the_merge_intent_refuses_under_its_lock(tmp_path, monkeypatch, capsys, case):
    rig = merged_rig(tmp_path)
    if case == "other-id":
        entered, mark = race(monkeypatch, rig, "intent", lambda: foreign_merge(rig))
    else:
        # The exact payload at merge-<head> from another writer: the intent writer alone would adopt it.
        entered, mark = race(monkeypatch, rig, "intent", lambda: foreign_merge(
            rig, f"merge-{HEAD}", target=TARGET, head=HEAD, harness="other-writer"))
    refused_under_lock(rig, close_in_process(rig, monkeypatch, capsys), entered, mark, "intent",
                       "loop_adapter_merge_intent_foreign")


@pytest.mark.parametrize("state", ["started", "finished"])
def test_a_review_merge_record_landing_before_the_merge_result_refuses_under_its_lock(tmp_path, monkeypatch,
                                                                                      capsys, state):
    rig = merged_rig(tmp_path)
    entered, mark = race(monkeypatch, rig, "result", lambda: record(rig, state))
    result = close_in_process(rig, monkeypatch, capsys)
    refused_under_lock(rig, result, entered, mark, "result", "loop_adapter_merge_unreconciled")
    assert result[2].split()[2] == KEY, result[2]


@pytest.mark.parametrize("case,name", [
    ("hand-off", "loop_adapter_handoff_open"), ("foreign-hand-off", "loop_adapter_handoff_open"),
    ("merge", "loop_adapter_merge_intent_foreign")])
def test_a_hand_off_or_merge_opened_before_the_close_refuses_under_its_lock(tmp_path, monkeypatch, capsys,
                                                                            case, name):
    rig = merged_rig(tmp_path)

    def write():
        if case == "merge":
            foreign_merge(rig)
            return
        with rig.lib() as lg:
            loop.claim_operation(lg, "ROW-1", "build", "build-next", holder=H1, hand_off=True,
                                 controller="director" if case == "hand-off" else "other", seams=dict(SEAMS))

    entered, mark = race(monkeypatch, rig, "close", write)
    refused_under_lock(rig, close_in_process(rig, monkeypatch, capsys), entered, mark, "close", name)
    assert not [e for e in rig.events("ROW-1") if e.kind == "loop.closed"]
    assert rig.row("ROW-1")["status"] == "claimed"


def test_a_note_at_the_close_key_before_the_close_is_refused_by_the_reserved_writer(tmp_path, monkeypatch,
                                                                                   capsys):
    rig = merged_rig(tmp_path)
    # Right after the merge result commits: nothing of the close has run yet, not even a read of its key.
    entered, mark = race(monkeypatch, rig, "result", lambda: rig.cli(
        "note", "ROW-1", "--text", "not a close", "--idempotency-key", "loop:ROW-1:closed"), after=True)
    result = close_in_process(rig, monkeypatch, capsys)
    refused_under_lock(rig, result, entered, mark, "close", "loop_adapter_ledger_refused")
    assert "loop:ROW-1:closed" in result[2], result[2]
    assert not [e for e in rig.events("ROW-1") if e.kind == "loop.closed"]
    assert rig.row("ROW-1")["status"] == "claimed"
    refuse(rig, rig.run("close", "ROW-1", env=gh(rig)), mark, "loop_adapter_ledger_refused")


@pytest.mark.parametrize("stored", ["github", "record"])
def test_record_comes_from_the_stored_merge_result_on_both_lines(tmp_path, monkeypatch, capsys, stored):
    rig = merged_rig(tmp_path)
    first = record(rig) if stored == "record" else None
    original = loop.finish_operation

    class Stopped(BaseException):
        pass

    def stopped(*args, **kwargs):
        result = original(*args, **kwargs)
        if args[2] == "merge":
            raise Stopped()
        return result

    monkeypatch.setattr(loop, "finish_operation", stopped)
    with pytest.raises(Stopped):
        close_in_process(rig, monkeypatch, capsys)
    monkeypatch.setattr(loop, "finish_operation", original)
    capsys.readouterr()
    if stored == "github":
        record(rig)  # a finished review record lands after the stored result named github
    want = "none" if stored == "github" else str(first.id)
    done = [e for e in rig.events("ROW-1") if e.kind == "loop.done" and e.payload["operation"] == "merge"]
    assert done[0].payload["source"] == ("github" if stored == "github" else f"review.merge-done:{first.id}")
    code, out, err = close_in_process(rig, monkeypatch, capsys)
    assert code == 0, out + err
    assert out == f"loop-adapter close ROW-1: written=closed holder={H1} head={HEAD} record={want}\n"
    code, out, err = close_in_process(rig, monkeypatch, capsys)
    assert code == 0, out + err
    assert out == f"loop-adapter close ROW-1: no-op holder={H1} head={HEAD} record={want}\n"
