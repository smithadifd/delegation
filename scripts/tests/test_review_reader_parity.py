"""Synthetic stores only. The comparison is diagnostic, never merge authority."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "review_reader_parity.py"
spec = importlib.util.spec_from_file_location("reader_parity", SCRIPT)
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def encoded(doc):
    return (json.dumps(doc, indent=2) + "\n").encode()


def doc(number=1, **fields):
    result = dict(lane="sol", served_model="gpt-6-sol", requested_model="gpt-6-sol",
                  pr_repo="example/repo", pr=7, reviewed_head=str(number) * 40,
                  round=number, verdict="approved", open_bugs=0, severity_rubric="v2",
                  findings=[], cells=dict(block=0, harden=0, nit=0), hardened_carried=[],
                  blocks_carried=[], nits_carried=[], resolved_carried=[], standing_carried=[],
                  unsettled_carried=[], counts_toward_cap=True, tier="code", base="a" * 40,
                  changed_files_sha256="b" * 64, result_path="/dev/null")
    if number > 1:
        result.update(reconcile_base="1" * 40, reconcile_diff_sha256="c" * 64, blind_violated=[])
    result.update(fields)
    return result


def finding():
    return dict(file="lib/p.py", line=7, description="the unchecked path reads the wrong field",
                severity="bug", reach="owner", breaks="gate", evidence="probed", cell="block",
                cell_reason=None, weight=None, fix=None)


def corpus():
    first = doc(findings=[finding()], cells=dict(block=1, harden=0, nit=0), open_bugs=1,
                verdict="changes_requested")
    root = "lib/p.py:7@" + hashlib.sha256(finding()["description"].encode()).hexdigest()[:16]
    carried = dict(finding(), raised_round=1, residual_root=root)
    second = doc(2, lane="codex", blocks_carried=[carried], cells=dict(block=1, harden=0, nit=0), open_bugs=1)
    settled = copy.deepcopy(second)
    settled.update(blocks_carried=[], cells=dict(block=0, harden=0, nit=0), open_bugs=0,
                   settled_by="fixture", settled_at="2026-12-15T00:00:00Z",
                   settle_reason="the synthetic probe is red before the fix and green after",
                   settled_from=dict(receipt="pr-7-sol-r2/review-run.json", sha256=hashlib.sha256(encoded(second)).hexdigest()))
    settle = dict(kind="probe-run", prior=root, root=root, raised_head="1" * 40,
                  touched_hunks=[[[7, 1], [7, 2]]],
                  probe=dict(selector="test:scripts/tests/test_p.py::test_guard", method="reverse-apply",
                             unfixed_tree="d" * 40, head_tree="e" * 40,
                             red=dict(exit=1, output_sha256="3" * 64), green=dict(exit=0, output_sha256="4" * 64)))
    settled["fixed_by_delta"] = [dict(carried, settle=settle)]
    raw = doc(lane="claude-empirical", served_model="claude-sonnet-5-5", requested_model="claude-sonnet-5-5",
              verdict="unparseable")
    adjudicated = dict(raw, verdict="approved", adjudicated_by="fixture", adjudication_reason="a synthetic adjudication",
                        adjudicated_from=dict(receipt="pr-7-claude-empirical-r1/review-run.json",
                                              sha256=hashlib.sha256(encoded(raw)).hexdigest(), verdict="unparseable"))
    return {"pr-7-sol-r1": first, "pr-7-sol-r2": second, "pr-7-sol-r2-settled": settled,
            "pr-7-claude-empirical-r1": raw, "pr-7-claude-empirical-r1-adjudicated": adjudicated}


def store(tmp_path, documents=None):
    base = tmp_path / "receipts"
    base.mkdir(mode=0o700)
    (base / p.MARKER).write_bytes(p.MARKER_BYTES)
    documents = corpus() if documents is None else documents
    lines = []
    for name, document in documents.items():
        directory = base / name
        directory.mkdir()
        data = encoded(document)
        (directory / "review-run.json").write_bytes(data)
        lines.append("\t".join([hashlib.sha256(data).hexdigest(), name + "/review-run.json",
                                document["reviewed_head"], document["lane"], str(document["round"]), "7", "-"]))
    (base / "review-run.index").write_text("".join(line + "\n" for line in lines))
    return base


def path_result(report, suffix, reader="candidate"):
    return report["readers"][reader]["paths"][suffix + "/review-run.json"]


def test_real_readers_compare_full_fixture_and_exact_bindings(tmp_path):
    base = store(tmp_path)
    report = p.compare(base)
    assert report["clean"], json.dumps(report, indent=2)
    assert report["differences"] == []
    assert list(report)[1:3] == ["legacy_adjudications", "fallback_lane_settlements"]
    candidate = report["readers"]["candidate"]
    assert candidate["boundaries"]["adjudications"]["value"] == {
        "pr-7-claude-empirical-r1/review-run.json": "pr-7-claude-empirical-r1-adjudicated/review-run.json"}
    assert candidate["boundaries"]["settlements"]["value"] == {
        "pr-7-sol-r2/review-run.json": "pr-7-sol-r2-settled/review-run.json"}
    assert candidate["boundaries"]["read_in_place"]["value"][0] == [
        "pr-7-claude-empirical-r1/review-run.json", "pr-7-sol-r2/review-run.json"]
    assert report == p.compare(base), "reports must be deterministic"
    result = subprocess.run([sys.executable, str(SCRIPT), str(base)], text=True, capture_output=True)
    assert result.returncode == 0, result.stderr + result.stdout
    assert json.loads(result.stdout) == report


def test_unmarked_store_reads_no_contents_and_loads_no_readers(tmp_path, monkeypatch):
    base = tmp_path / "unmarked"
    base.mkdir()
    (base / "review-run.index").write_text("must not be opened")
    monkeypatch.setattr(p, "load_readers", lambda: pytest.fail("unmarked store loaded readers"))
    monkeypatch.setattr(p.os, "scandir", lambda *a, **k: pytest.fail("unmarked store was enumerated"))
    with pytest.raises(p.ParityError, match="fixture_store_required"):
        p.compare(base)


@pytest.mark.parametrize("marker", [b"", b"Review-reader-parity-fixture-v1\n", b" review-reader-parity-fixture-v1\n",
                                    b"- review-reader-parity-fixture-v1\n", b"```\nreview-reader-parity-fixture-v1\n```\n"])
def test_fixture_marker_grammar(tmp_path, marker):
    base = store(tmp_path, {})
    (base / p.MARKER).write_bytes(marker)
    with pytest.raises(p.ParityError, match="fixture_store_required"):
        p.compare(base)


@pytest.mark.parametrize("kind", ["root-link", "marker-link", "file-link", "hardlink", "fifo"])
def test_ambiguous_store_is_not_traversed(tmp_path, kind):
    base = store(tmp_path)
    if kind == "root-link":
        link = tmp_path / "link"
        link.symlink_to(base, target_is_directory=True)
        base = link
    elif kind == "marker-link":
        other = tmp_path / "marker"
        other.write_bytes(p.MARKER_BYTES)
        (base / p.MARKER).unlink()
        (base / p.MARKER).symlink_to(other)
    elif kind == "file-link":
        (base / "outside").symlink_to(tmp_path / "absent")
    elif kind == "hardlink":
        os.link(base / "review-run.index", base / "alias")
    else:
        os.mkfifo(base / "fifo")
    with pytest.raises(p.ParityError, match="fixture_store_(ambiguous|required)"):
        p.compare(base)


def test_candidate_acceptance_broadening_fails_even_with_catalogue():
    legacy = dict(status="refused", refusal="receipt_contradictory", detail="bad binding")
    candidate = dict(status="accepted", value=None)
    delta = p.difference("validation", "receipt/review-run.json", legacy, candidate, "f" * 64)
    entry = {key: delta[key] for key in p.CATALOGUE_KEYS}
    entry["election_reference"] = "owner:2026-12-15:fixture"
    result = p.classify(delta, [entry])
    assert result["classification"] == "forbidden_broadening", "acceptance broadening must always fail"


def test_unknown_stricter_refusal_blocks_completion():
    delta = p.difference("validation", "receipt/review-run.json", dict(status="accepted", value=None),
                         dict(status="refused", refusal="receipt_contradictory", detail="bad binding"), "f" * 64)
    assert p.classify(delta, [])["classification"] == "unknown", "uncatalogued refusal must stay unknown"
    entry = {key: delta[key] for key in p.CATALOGUE_KEYS}
    entry["election_reference"] = "owner:2026-12-15:fixture"
    assert p.classify(delta, [entry])["classification"] == "elected"
    changed = dict(delta, predicate=delta["predicate"] + "0")
    assert p.classify(changed, [entry])["classification"] == "unknown", "catalogue must bind the exact predicate"


@pytest.mark.parametrize("bad", ["{}", "[{", '[{"predicate":"*"}]',
                                '[{"predicate":"x","predicate":"y"}]',
                                '[{"predicate":"validation:*","direction":"candidate_refuses","refusal":"receipt_contradictory","election_reference":"owner:x"}]'])
def test_catalogue_grammar_refuses_near_misses(tmp_path, bad):
    path = tmp_path / "catalogue"
    path.write_text(bad)
    with pytest.raises(p.ParityError, match="parity_catalogue_invalid"):
        p.read_catalogue(path)


def test_catalogue_accepts_only_exact_four_fields(tmp_path):
    delta = p.difference("validation", "x/review-run.json", dict(status="accepted", value=None),
                         dict(status="refused", refusal="receipt_contradictory", detail="x"), "f" * 64)
    entry = {key: delta[key] for key in p.CATALOGUE_KEYS}
    entry["election_reference"] = "owner:2026-12-15:fixture"
    path = tmp_path / "catalogue"
    path.write_text(json.dumps([entry]))
    assert p.read_catalogue(path) == [entry]
    path.write_text(json.dumps([dict(entry, allowance="all")]))
    with pytest.raises(p.ParityError, match="parity_catalogue_invalid"):
        p.read_catalogue(path)


def test_incomplete_coverage_never_certifies_parity(tmp_path):
    report = p.compare(store(tmp_path, {"pr-7-sol-r1": doc()}))
    assert report["legacy_adjudications"]["count"] is None, "missing adjudication coverage is not zero"
    assert report["fallback_lane_settlements"]["count"] is None, "missing fallback coverage is not zero"
    assert not report["clean"], "missing populations must prevent a clean result"


def test_elected_omissions_cannot_supply_coverage(tmp_path, monkeypatch):
    base = store(tmp_path)
    observe = p.observe

    def omit_siblings(reader, base, patterns):
        result = observe(reader, base, patterns)
        if reader.candidate:
            documents = result["boundaries"]["collect"]["value"]
            for name in ("pr-7-claude-empirical-r1-adjudicated", "pr-7-sol-r2-settled"):
                path = name + "/review-run.json"
                del documents[path]
                del result["paths"][path]
        return result

    monkeypatch.setattr(p, "observe", omit_siblings)
    catalogue = tmp_path / "catalogue"
    entries = [{key: delta[key] for key in p.CATALOGUE_KEYS} for delta in p.compare(base)["differences"]]
    catalogue.write_text(json.dumps([dict(entry, election_reference="owner:2026-12-15:fixture") for entry in entries]))
    report = p.compare(base, catalogue)
    assert report["differences"] and all(d["classification"] == "elected" for d in report["differences"])
    assert report["legacy_adjudications"]["candidate"] == {"not covered": 1}
    assert report["fallback_lane_settlements"]["candidate"] == {"not covered": 1}
    assert not report["clean"], "elected omissions cannot supply missing path coverage"
    assert not report["coverage"]["complete"]
    assert report["coverage"]["not_covered"] == [
        dict(reader="candidate", boundary="paths", path=name + "/review-run.json", status="not covered")
        for name in ("pr-7-claude-empirical-r1-adjudicated", "pr-7-sol-r2-settled")]


def test_matching_path_refusals_leave_later_checks_uncovered(tmp_path):
    documents = corpus()
    documents["pr-7-sol-r3"] = doc(3, findings=[dict(finding(), cell="nit")],
                                  cells=dict(block=0, harden=0, nit=1))
    report = p.compare(store(tmp_path, documents))
    assert report["differences"] == []
    for reader in ("legacy", "candidate"):
        outcome = path_result(report, "pr-7-sol-r3", reader)
        assert outcome["refusal"] == "receipt_contradictory"
        assert outcome["later_checks"] == "not covered"
    assert not report["clean"], "matching refusals leave later checks uncovered"
    assert not report["coverage"]["complete"]
    assert report["coverage"]["not_covered"] == [
        dict(reader=reader, boundary="paths", path="pr-7-sol-r3/review-run.json", status="not covered")
        for reader in ("legacy", "candidate")]


def test_legacy_adjudication_deltas_are_counted(tmp_path):
    documents = corpus()
    adjudicated = documents["pr-7-claude-empirical-r1-adjudicated"]
    adjudicated.update(verdict="changes_requested", base="f" * 40, resolved_carried=[finding()])
    report = p.compare(store(tmp_path, documents))
    census = report["legacy_adjudications"]
    assert census["count"] == 1
    assert census["non_approved"] == 1, "non-approved legacy adjudications must not disappear"
    assert census["copied_field_deltas"] == {"base": 1}, "copied identity deltas must be counted"
    assert census["carried_list_deltas"] == {"resolved_carried": 1}, "changed carries must be counted"
    assert not report["clean"]


def test_first_refusal_counts_and_later_checks_are_not_covered(tmp_path):
    documents = corpus()
    sibling = documents["pr-7-claude-empirical-r1-adjudicated"]
    sibling.update(verdict="changes_requested", base="f" * 40)
    report = p.compare(store(tmp_path, documents))
    outcome = path_result(report, "pr-7-claude-empirical-r1-adjudicated")
    assert outcome["refusal"] == "receipt_adjudication_invalid"
    assert "verdict" in outcome["detail"]
    assert outcome.get("later_checks") == "not covered", "later refusals on the same path must be marked not covered"
    assert report["additional_candidate_refusals"]["count"] == 1, "only the first named refusal per path is counted"
    assert report["additional_candidate_refusals"]["by_classification"] == {"unknown": 1}
    assert not report["clean"], "an unassessed tail cannot certify parity"


def test_census_does_not_fabricate_coverage_after_store_refusal(tmp_path):
    documents = corpus()
    documents["pr-7-claude-empirical-r1-adjudicated"]["verdict"] = "changes_requested"
    report = p.compare(store(tmp_path, documents))
    outcome = path_result(report, "pr-7-sol-r2-settled")
    assert outcome["status"] == "not covered", "later slots are not independently audited by a fail-fast API"
    assert report["fallback_lane_settlements"]["candidate"] == {"not covered": 1}


@pytest.mark.parametrize("case", ["missing-indexed", "changed-index", "between-readers"])
def test_missing_or_changed_store_refuses(tmp_path, monkeypatch, case):
    base = store(tmp_path)
    if case == "missing-indexed":
        (base / "pr-7-sol-r1" / "review-run.json").unlink()
        report = p.compare(base)
        assert report["readers"]["candidate"]["boundaries"]["collect"]["refusal"] == "receipt_indexed_file_missing"
        assert not report["clean"]
        return
    if case == "changed-index":
        with (base / "review-run.index").open("a") as handle:
            handle.write("invalid\n")
        report = p.compare(base)
        assert report["readers"]["candidate"]["boundaries"]["collect"]["refusal"] == "receipt_index_unparseable"
        assert not report["clean"]
        return
    original = p.observe
    def changing(*args):
        result = original(*args)
        with (base / "review-run.index").open("a") as handle:
            handle.write("changed\n")
        return result
    monkeypatch.setattr(p, "observe", changing)
    with pytest.raises(p.ParityError, match="fixture_store_changed"):
        p.compare(base)


@pytest.mark.parametrize("case", ["round3", "wrong-family", "adjudication"])
def test_fallback_scope_boundaries(tmp_path, case):
    documents = corpus()
    source = documents["pr-7-sol-r2"]
    sibling = documents["pr-7-sol-r2-settled"]
    if case == "round3":
        source["round"] = sibling["round"] = 3
    elif case == "wrong-family":
        source["served_model"] = sibling["served_model"] = "claude-sonnet-5-5"
    else:
        adjudicated = copy.deepcopy(source)
        source["verdict"] = "unparseable"
        adjudicated.update(adjudicated_by="fixture", adjudication_reason="synthetic intermediate record",
                           adjudicated_from=dict(receipt="pr-7-sol-r2/review-run.json",
                               sha256=hashlib.sha256(encoded(source)).hexdigest(), verdict="unparseable"))
        documents["pr-7-sol-r2-adjudicated"] = adjudicated
        sibling["settled_from"] = dict(receipt="pr-7-sol-r2-adjudicated/review-run.json",
                                      sha256=hashlib.sha256(encoded(adjudicated)).hexdigest())
    if case != "adjudication":
        sibling["settled_from"]["sha256"] = hashlib.sha256(encoded(source)).hexdigest()
    report = p.compare(store(tmp_path, documents))
    assert path_result(report, "pr-7-sol-r2-settled")["status"] == "refused", "fallback exception must not widen"
    assert not report["clean"]


def test_exact_document_order_and_types_are_not_canonicalized():
    left = dict(status="accepted", value={"findings": [{"id": 1}, {"id": 2}], "head": "a" * 40})
    for changed in ({"findings": [{"id": 2}, {"id": 1}], "head": "a" * 40},
                    {"findings": [{"id": True}, {"id": 2}], "head": "a" * 40},
                    {"findings": [{"id": 1}, {"id": 2}], "head": "b" * 40}):
        assert p.difference("collect", "*", left, dict(status="accepted", value=changed), "f" * 64) is not None
    assert p.canonical({"b", "a"}) == ["a", "b"]


def test_same_policy_and_complete_peers_reach_both_readers(tmp_path, monkeypatch):
    base = store(tmp_path)
    legacy, candidate, patterns, provenance = p.load_readers()
    seen = []
    for reader in (legacy, candidate):
        original = reader.rules.refuse_cell_contradictions
        def recording(path, document, lane, peers, *args, _original=original, **kwargs):
            seen.append((path, len(peers), kwargs.get("guard_patterns", patterns)))
            return _original(path, document, lane, peers, *args, **kwargs)
        monkeypatch.setattr(reader.rules, "refuse_cell_contradictions", recording)
    monkeypatch.setattr(p, "load_readers", lambda: (legacy, candidate, patterns, provenance))
    report = p.compare(base)
    assert report["clean"], report
    assert len(seen) == 10 and all(count == 5 and policy == patterns for _, count, policy in seen), "peer context or guard policy was dropped"


@pytest.mark.parametrize("patterns,refusal", [(None, "guard_set_missing"), ([], "guard_set_missing"),
                                                (["scripts/./**"], "guard_pattern_unnormalized")])
def test_reader_policy_refusals_are_preserved(tmp_path, monkeypatch, patterns, refusal):
    base = store(tmp_path)
    legacy, candidate, _, provenance = p.load_readers()
    monkeypatch.setattr(p, "load_readers", lambda: (legacy, candidate, patterns, provenance))
    report = p.compare(base)
    assert report["readers"]["candidate"]["boundaries"]["read_in_place"]["refusal"] == refusal
    assert not report["clean"]


def test_reader_load_failure_has_no_clean_summary(tmp_path, monkeypatch, capsys):
    base = store(tmp_path)
    def broken():
        raise ImportError("synthetic load failure")
    monkeypatch.setattr(p, "load_readers", broken)
    assert p.main([str(base)]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["error"] == "parity_reader_unavailable" and "clean" not in output


@pytest.mark.parametrize("binding", ["path", "digest"])
def test_settlement_archive_binding(tmp_path, binding):
    documents = corpus()
    sibling = documents["pr-7-sol-r2-settled"]
    settle = sibling["fixed_by_delta"][0]["settle"]
    prior = settle["prior"]
    stem = hashlib.sha256(prior.encode()).hexdigest()[:16]
    archive = f"pr-7-sol-r2-settled/settle-{stem}"
    data = b"synthetic archived lane answer\n"
    output_digest = hashlib.sha256(data).hexdigest()
    def turn(lane, model, kind, suffix):
        return dict(lane=lane, served_model=model, launch_kind=kind, command="python test_p.py",
                    red=1, green=0, output_path=archive + suffix, output_sha256=output_digest)
    settle.pop("probe")
    settle.update(kind="lane-probe", lane_probe=turn("sol", "gpt-6-sol", "lane-launch", ".raw"))
    settle["lane_probe"]["second"] = turn("claude-empirical", "claude-sonnet-5-5", "claude-p", ".second.raw")
    if binding == "path":
        settle["lane_probe"]["output_path"] = "elsewhere.raw"
    else:
        settle["lane_probe"]["output_sha256"] = "0" * 64
    base = store(tmp_path, documents)
    for suffix in (".raw", ".second.raw"):
        (base / (archive + suffix)).write_bytes(data)
    report = p.compare(base)
    outcome = path_result(report, "pr-7-sol-r2-settled")
    assert outcome["status"] == "refused" and outcome["refusal"] == "receipt_settlement_invalid"
    assert ("output_path" if binding == "path" else "output_sha256") in outcome["detail"]
    assert not report["clean"], "archive binding refusal must survive comparison"


@pytest.mark.parametrize("change", ["document", "mapping", "replacement", "finding", "carry"])
def test_each_boundary_difference_blocks_clean_result(tmp_path, monkeypatch, change):
    base = store(tmp_path)
    legacy, candidate, patterns, provenance = p.load_readers()
    if change == "document":
        original = candidate.store.collect
        def changed(*args):
            found = copy.deepcopy(original(*args))
            found[0][1]["reviewed_head"] = "f" * 40
            return found
        monkeypatch.setattr(candidate.store, "collect", changed)
    elif change == "mapping":
        monkeypatch.setattr(candidate.store, "adjudications", lambda *a, **k: {})
    elif change == "replacement":
        original = candidate.store.read_in_place
        def changed(*a, **k):
            _, settled, reparsed = original(*a, **k)
            return set(), settled, reparsed
        monkeypatch.setattr(candidate.store, "read_in_place", changed)
    else:
        original = candidate.rules.rubric_harden
        def changed(path, document, bugs):
            value = original(path, document, bugs)
            return [dict(binding="changed", kind=change), *(value or [])]
        monkeypatch.setattr(candidate.rules, "rubric_harden", changed)
    monkeypatch.setattr(p, "load_readers", lambda: (legacy, candidate, patterns, provenance))
    report = p.compare(base)
    assert report["differences"], "the changed public boundary must be compared"
    assert not report["clean"], "uncatalogued document, mapping, replacement or validation differences must fail"


@pytest.mark.parametrize("case", ["finding", "carry"])
def test_validation_refusals_are_preserved(tmp_path, case):
    document = doc(2)
    if case == "finding":
        document["findings"] = [dict(finding(), cell="nit")]
        document["cells"]["nit"] = 1
    else:
        document["blocks_carried"] = [dict(finding(), raised_round=2)]
        document["cells"]["block"] = document["open_bugs"] = 1
    report = p.compare(store(tmp_path, {"pr-7-sol-r2": document}))
    result = path_result(report, "pr-7-sol-r2")
    if case == "finding":
        assert "cell=nit cell_reason=None, its tags give cell=block" in result.get("detail", ""), \
            "finding-cell re-derivation must refuse the tag/cell mismatch"
    assert result["status"] == "refused" and result["refusal"] == "receipt_contradictory", "finding/carry validation must execute"
    assert not report["clean"]


@pytest.mark.parametrize("text", ["Receipt_bad: detail", "receipt_bad:detail", "- receipt_bad: detail",
                                 " receipt_bad: detail", "```\nreceipt_bad: detail\n```", "detail only"])
def test_named_refusal_grammar(text):
    with pytest.raises(p.ParityError, match="parity_reader_unavailable"):
        p.refused(RuntimeError(text), Path("/fixture"))


def test_legacy_named_refusal_preserves_evidence():
    result = p.refused(RuntimeError("receipt_contradictory: /fixture/x/review-run.json head=" + "a" * 40), Path("/fixture"))
    assert result["refusal"] == "receipt_contradictory"
    assert result["detail"] == "x/review-run.json head=" + "a" * 40


def test_symlink_marker_target_is_never_read(tmp_path, monkeypatch):
    base = store(tmp_path)
    target = tmp_path / "not-a-fixture-marker"
    target.write_bytes(p.MARKER_BYTES)
    (base / p.MARKER).unlink()
    (base / p.MARKER).symlink_to(target)
    identity = target.stat().st_ino
    original = p.os.read
    def read(fd, size):
        assert os.fstat(fd).st_ino != identity, "symlink marker target must never be read"
        return original(fd, size)
    monkeypatch.setattr(p.os, "read", read)
    with pytest.raises(p.ParityError, match="fixture_store_required"):
        p.compare(base)


def test_only_unordered_sets_are_canonicalized():
    value = {"findings": [{"id": 2, "head": "b" * 40}, {"id": 1, "head": "a" * 40}]}
    assert p.canonical(value) == value, "document arrays and exact evidence must retain their order"
    assert p.canonical({"second", "first"}) == ["first", "second"]
