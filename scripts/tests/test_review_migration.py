"""Offline migration scenarios; every store, remote and ledger is a fixture."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
CLI = SCRIPTS / "review_migration.py"
HEAD = "a" * 40
SCOPE = "b" * 64
PRIOR = "c" * 64
REPO = "example/toolkit"


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(*args):
    return subprocess.run([sys.executable, str(CLI), *map(str, args)], capture_output=True, text=True)


def snapshot(tmp_path, *, body="Review round grant: r4 — owner 2026-11-24; scope: fix", state="OPEN"):
    payload = {
        "schema_version": 1, "manifest": {"schema_version": 1, "roots": [], "repositories": [REPO],
            "scope_evidence": [], "drain_evidence": []},
        "files": [], "pull_requests": [{"repository": REPO, "pr": 12,
            "url": f"https://github.com/{REPO}/pull/12", "head": HEAD,
            "body": body, "state": state, "merge_commit": None}],
        "errors": [],
    }
    return save_snapshot(tmp_path, payload)


def save_snapshot(tmp_path, payload):
    payload = {k: v for k, v in payload.items() if k != "snapshot_id"}
    payload["snapshot_id"] = digest(canonical(payload))
    path = tmp_path / "snapshot.json"
    path.write_bytes(canonical(payload))
    return path


def outputs(path):
    return tuple((path.parent / name).read_bytes() for name in ("census.json", "owner-asks.json"))


def test_deterministic_census(tmp_path):
    path = snapshot(tmp_path)
    first = run("census", "--snapshot", path)
    assert first.returncode == 0, first.stderr
    before = outputs(path)
    second = run("census", "--snapshot", path)
    assert second.returncode == 0, second.stderr
    assert before == outputs(path), "same snapshot must yield byte-identical census and asks"
    rows, asks = map(json.loads, before)
    assert rows[0]["disposition"] == "asked"
    assert asks[0]["status"] == "parked" and asks[0]["elected_event_id"] is None


def load_module():
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("migration_under_test", CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def file_entry(path, data):
    return {"locator": str(path), "sha256": digest(data), "bytes_b64": base64.b64encode(data).decode()}


def add_receipt(payload, store, *, repo=REPO, pr=12, row=None, round=1, findings=None, name=None, head=HEAD):
    name = name or f"pr-{pr}-sol-r{round}/review-run.json"
    doc = {"pr_repo": repo, "pr": pr, "design_row": row, "reviewed_head": head,
           "lane": "sol", "round": round, "design_scope_sha256": SCOPE,
           "findings": findings or [], "verdict": "approved"}
    data = canonical(doc)
    payload["files"].append(file_entry(store / name, data))
    index = store / "review-run.index"
    line = f"{digest(data)}\t{name}\t{head}\tsol\t{round}\t{pr or '-'}\t-\n".encode()
    existing = next((f for f in payload["files"] if f["locator"] == str(index)), None)
    if existing:
        previous = base64.b64decode(existing["bytes_b64"])
        payload["files"].remove(existing)
        line = previous + line
    payload["files"].append(file_entry(index, line))
    return doc, digest(data), name


def grant_payload(payload, tmp_path):
    store = tmp_path / "receipts"
    _, prior, name = add_receipt(payload, store, pr=None, row="ROW1", round=3,
                                name="diff-ROW1-sol-r3/review-run.json")
    grant = {"kind": "review_round_grant", "written_by": "scripts/review grant", "version": 1,
             "row": "ROW1", "lane": "sol", "round": 4, "prior_receipt": {"receipt": name, "sha256": prior},
             "design_scope_sha256": SCOPE, "line": "Review round grant: r4 — owner 2026-11-24; scope: fix",
             "line_round": 4, "by": "director-1", "at": "2026-11-24"}
    data = canonical(grant)
    location = store / "grants/diff-ROW1-sol-r4.grant"
    payload["files"].append(file_entry(location, data))
    index = f"{digest(data)}\tgrants/{location.name}\tROW1\tsol\t4\t{prior}\tdirector-1\n".encode()
    payload["files"].append(file_entry(store / "review-grant.index", index))
    return location, data, prior


def test_content_identity_and_repository_pr_join(tmp_path):
    path = snapshot(tmp_path)
    payload = json.loads(path.read_bytes())
    add_receipt(payload, tmp_path / "wrong-folder-name")
    other = dict(payload["pull_requests"][0], repository="example/other",
                 url="https://github.com/example/other/pull/12", body="Hardening: b.py:2 — T2", head="e" * 40)
    payload["pull_requests"].append(other)
    add_receipt(payload, tmp_path / "shared", repo="example/other", head="e" * 40)
    path = save_snapshot(tmp_path, payload)
    assert run("census", "--snapshot", path).returncode == 0
    rows = json.loads(outputs(path)[0])
    receipts = [r for r in rows if r["kind"] == "indexed_receipt"]
    assert {r["repository"] for r in receipts} == {REPO, "example/other"}, "identity must come from receipt contents"
    assert {r["repository"]: r["observed_head"] for r in receipts} == {REPO: HEAD, "example/other": "e" * 40}, \
        "PR joins require repository and number"
    assert {r["disposition"] for r in receipts} == {"pending"}
    result = run("verify", "--snapshot", path)
    assert result.returncode == 2
    assert "pending indexed_receipt: 2" in result.stdout and "pending hardening_line: 1" in result.stdout


def test_capture_pagination_and_discovered_repositories(tmp_path, monkeypatch):
    mod = load_module()
    root = tmp_path / "scratch"
    store = root / "misleading-name"
    store.mkdir(parents=True)
    doc = {"pr_repo": "example/discovered", "pr": 12, "reviewed_head": HEAD, "lane": "sol", "round": 1}
    data = canonical(doc)
    (store / "receipt").mkdir()
    (store / "receipt/review-run.json").write_bytes(data)
    (store / "review-run.index").write_text(f"{digest(data)}\treceipt/review-run.json\t{HEAD}\tsol\t1\t12\t-\n")
    for name in ("fixtures", "worktree", "handback", "pytest-123"):
        ignored = root / name
        ignored.mkdir()
        (ignored / "review-run.index").write_text("must not be parsed")
    manifest = {"schema_version": 1, "roots": [str(root)], "repositories": [REPO],
                "scope_evidence": [], "drain_evidence": []}
    manifest_path = tmp_path / "roots.json"
    manifest_path.write_bytes(canonical(manifest))
    calls = []

    def remote(endpoint):
        calls.append(endpoint)
        repo = endpoint.removeprefix("repos/").split("/pulls")[0]
        page = int(endpoint.rsplit("=", 1)[1])
        numbers = range(1, 101) if page == 1 else [101] if page == 2 else []
        return [{"number": n, "html_url": f"https://github.com/{repo}/pull/{n}",
                 "head": {"sha": HEAD}, "body": "Review round grant: r4 — owner 2026-11-24; scope: fix",
                 "state": "open", "merged_at": None, "merge_commit_sha": None} for n in numbers]

    monkeypatch.setattr(mod, "gh_api", remote)
    payload = mod.capture(manifest_path, tmp_path / "capture")
    assert len(payload["pull_requests"]) == 202, "capture must complete every repository's pagination"
    assert len(calls) == 4 and all("page=2" in c for c in calls[1::2])
    rows, asks = mod.census(*mod.load_snapshot(tmp_path / "capture/snapshot.json"))
    assert len([r for r in rows if r["kind"] == "body_grant_line"]) == 202
    assert len(asks) == 202
    assert not payload["errors"]
    assert len(payload["files"]) == 2, "fixtures, worktrees and handbacks must be excluded"


@pytest.mark.parametrize("kind", ["body_grant_line", "waiver_line", "divergence_waiver_file",
                                 "design_round", "exception", "substitution"])
@pytest.mark.parametrize("state", ["unknown", "live", "closed", "superseded"])
def test_authority_live_history_matrix(tmp_path, kind, state):
    path = snapshot(tmp_path, body="")
    payload = json.loads(path.read_bytes())
    if kind == "body_grant_line":
        payload["pull_requests"] = []  # A missing captured target cannot prove closure.
        raw = "Review round grant: r4 — owner 2026-11-24; scope: fix".encode()
        artifact = {"kind": kind, "scope": load_module().legacy.empty_scope()}
        artifact["scope"].update(head=HEAD, round=4)
        artifact["source_locator"] = "https://github.com/example/toolkit/pull/12#body:1"
    elif kind == "waiver_line":
        artifact = {"kind": kind, "scope": load_module().legacy.empty_scope()}
        artifact["scope"].update(head=HEAD, path="a.py", line=2, finding_ids=["a.py:2#root"])
        artifact["source_locator"] = "https://github.com/example/toolkit/pull/12#body:1"
        raw = "Waiver: a.py:2 — owner 2026-11-24; unreachable under this binding".encode()
    elif kind == "divergence_waiver_file":
        artifact = {"kind": kind, "scope": load_module().legacy.empty_scope()}
        artifact["scope"].update(round=4, reason="unresolved divergence at this round")
        artifact["source_locator"] = str(tmp_path / "divergence/pr-12-waiver.json")
        raw = canonical({"rule": "D", "pr": 12, "pr_repo": REPO, "round": 4,
                         "reason": artifact["scope"]["reason"], "by": "owner", "at": "2026-11-24T00:00:00Z"})
    else:
        artifact = {"kind": "design_pass_grant_file", "scope": load_module().legacy.empty_scope()}
        artifact["scope"].update(lane="sol", round=4, design_scope_sha256=SCOPE, prior_receipt_sha256=PRIOR)
        artifact["source_locator"] = str(tmp_path / "grants/design.grant")
        raw = b"exact design source"
    artifact["source_sha256"] = digest(raw)
    mod = load_module()
    refs = [str(tmp_path / "director-outcome.json")]
    evidence = {**{k: artifact[k] for k in ("source_locator", "source_sha256", "scope")},
                "state": state, "reason": "exact covered scope outcome"}
    files = {refs[0]: canonical({"schema_version": 1, "kind": "migration_scope_outcome", **evidence})}
    if state != "unknown":
        payload["manifest"]["scope_evidence"] = [{**evidence, "evidence_refs": refs}]
    disposition, reason, _ = mod.classify_scope(artifact, None, payload, files)
    assert disposition == ("refused" if state == "unknown" else "asked" if state == "live" else "history"), \
        "missing positive closure evidence must refuse; live authority must remain parked"
    if state == "unknown":
        assert reason == "migration_history_unproven"


def test_waiver_per_finding_questions_preserve_scope(tmp_path):
    path = snapshot(tmp_path, body="Waiver: a.py:2 — owner 2026-11-24; unreachable under the exact binding")
    payload = json.loads(path.read_bytes())
    findings = [{"path": "a.py", "line": 2, "id": f"a.py:2#{r}", "cell": "block"} for r in ("root1", "root2")]
    findings.append({"path": "b.py", "line": 99, "id": "b.py:99#unrelated", "cell": "block"})
    add_receipt(payload, tmp_path / "receipts", findings=findings)
    path = save_snapshot(tmp_path, payload)
    result = run("census", "--snapshot", path)
    assert result.returncode == 0, result.stderr
    asks = json.loads(outputs(path)[1])
    assert len(asks) == 1
    ask = asks[0]
    assert ask["scope"]["finding_ids"] == ["a.py:2#root1", "a.py:2#root2"], "waiver must never widen to PR-wide"
    assert [q["question_id"] for q in ask["questions"]] == [
        f"grant:waiver:{REPO}#12:a.py:2#root1", f"grant:waiver:{REPO}#12:a.py:2#root2"]
    assert ask["scope"]["path"] == "a.py" and ask["scope"]["line"] == 2
    assert ask["scope"]["head"] == HEAD


def test_design_round_full_binding(tmp_path):
    path = snapshot(tmp_path, body="")
    payload = json.loads(path.read_bytes())
    _, _, prior = grant_payload(payload, tmp_path)
    path = save_snapshot(tmp_path, payload)
    result = run("census", "--snapshot", path)
    assert result.returncode == 0, result.stderr
    rows, asks = map(json.loads, outputs(path))
    row = next(r for r in rows if r["kind"] == "design_pass_grant_file")
    assert row["reason"] == "migration_history_unproven", "valid indexed grant must reach applicability classification"
    assert row["repository"] == REPO and row["pr"] is None and row["design_row"] == "ROW1"
    ask = asks[0]
    assert ask["scope"]["prior_receipt_sha256"] == prior, "design-round ask must retain prior-receipt digest"
    assert ask["scope"]["design_scope_sha256"] == SCOPE
    assert (ask["scope"]["lane"], ask["scope"]["round"]) == ("sol", 4)
    assert ask["status"] == "parked" and ask["elected_event_id"] is None


def test_ready_is_not_drained(tmp_path):
    path = snapshot(tmp_path)
    payload = json.loads(path.read_bytes())
    proof = tmp_path / "director-merge.json"
    payload["files"].append(file_entry(proof, b"READY; not a GitHub merge"))
    payload["manifest"]["drain_evidence"] = [{"repository": REPO, "pr": 12, "head": HEAD,
        "merge_commit": "d" * 40, "evidence_refs": [str(proof)]}]
    path = save_snapshot(tmp_path, payload)
    assert run("census", "--snapshot", path).returncode == 0
    row = json.loads(outputs(path)[0])[0]
    assert row["disposition"] == "refused" and row["reason"] == "migration_drain_unverified", "READY is not drained"
    assert row["result_refs"][0].startswith("drain_candidate:")
    assert run("verify", "--snapshot", path).returncode == 2


def test_unknown_snapshot_field_refused(tmp_path):
    path = snapshot(tmp_path)
    payload = json.loads(path.read_bytes())
    payload["unexpected"] = True
    path = save_snapshot(tmp_path, payload)
    result = run("census", "--snapshot", path)
    assert result.returncode == 2 and "migration_snapshot_invalid" in result.stderr, "unknown snapshot fields must refuse"


def test_no_authority_writers_and_inputs_unchanged(tmp_path, monkeypatch):
    mod = load_module()
    imported = set()
    import builtins
    original = builtins.__import__

    def watch(name, *args, **kwargs):
        imported.add(name)
        assert not name.startswith(("ledger", "review_records", "review_receipts", "review_gate")), "authority reader/writer import"
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", watch)
    mod = load_module()
    ledger = tmp_path / "ledger.db"
    ledger.write_bytes(b"immutable fixture ledger")
    monkeypatch.setenv("LEDGER_DB", str(ledger))
    path = snapshot(tmp_path)
    store = tmp_path / "receipts"
    store.mkdir()
    index = store / "review-run.index"
    index.write_bytes(b"")
    manifest = tmp_path / "roots.json"
    manifest.write_bytes(canonical({"schema_version": 1, "roots": [str(store)], "repositories": [],
                                    "scope_evidence": [], "drain_evidence": []}))
    before = {p: p.read_bytes() for p in (path, ledger, index, manifest)}
    calls = []
    monkeypatch.setattr(mod.subprocess, "run", lambda *args, **kwargs: calls.append(args) or pytest.fail("unexpected subprocess"))
    mod.capture(manifest, tmp_path / "capture")
    assert mod.main(["census", "--snapshot", str(path)]) == 0
    assert mod.main(["verify", "--snapshot", str(path)]) == 0
    assert {p: p.read_bytes() for p in before} == before, "migration must leave stores and ledger byte-unchanged"
    assert not calls
    assert not imported.intersection({"review_records", "review_receipts", "ledger", "review_gate"})


def test_index_duplicates_reused_paths_and_missing_bytes(tmp_path):
    path = snapshot(tmp_path, body="")
    payload = json.loads(path.read_bytes())
    add_receipt(payload, tmp_path / "receipts")
    index = next(f for f in payload["files"] if f["locator"].endswith("review-run.index"))
    line = base64.b64decode(index["bytes_b64"])
    old = line.replace(line.split(b"\t", 1)[0], b"0" * 64, 1)
    index.update(file_entry(Path(index["locator"]), line + line + old))
    path = save_snapshot(tmp_path, payload)
    assert run("census", "--snapshot", path).returncode == 0
    rows = json.loads(outputs(path)[0])
    assert len(rows) == 2, "identical index entries coalesce but lost historical bytes stay accounted"
    assert any(r["disposition"] == "refused" for r in rows), "migration_index_history_unresolved must retain lost index bytes"
    good = next(r for r in rows if r["disposition"] == "pending")
    bad = next(r for r in rows if r["disposition"] == "refused")
    assert len(good["evidence_refs"]) == 2
    assert bad["reason"] == "migration_index_history_unresolved", "never refresh a reused path's digest"


@pytest.mark.parametrize("line", [
    "- Review round grant: r4 — owner 2026-11-24; scope: fix",
    "review round grant: r4 — owner 2026-11-24; scope: fix",
    "Review round grant: r0 — owner 2026-11-24; scope: fix",
    "Waiver: a.py:0 — owner 2026-11-24; unreachable under this binding",
    "- Waiver: a.py:2 — owner 2026-11-24; unreachable under this binding",
    "Hardening: a.py:2 — T2 trailing",
])
def test_near_miss_authority_is_retained_and_refused(tmp_path, line):
    path = snapshot(tmp_path, body=f"```\n{line}\n```")
    assert run("census", "--snapshot", path).returncode == 0
    rows, asks = map(json.loads, outputs(path))
    assert len(rows) == 1 and rows[0]["reason"] == "migration_artifact_invalid", "malformed hidden authority must not disappear"
    assert rows[0]["disposition"] == "refused"
    if rows[0]["kind"] != "hardening_line":
        assert len(asks) == 1 and asks[0]["source"]["verbatim"] == line


def test_unknown_applicability_retains_every_ask(tmp_path):
    path = snapshot(tmp_path, body="Waiver: a.py:2 — owner 2026-11-24; unreachable under this binding")
    payload = json.loads(path.read_bytes())
    grant_payload(payload, tmp_path)
    waiver = {"rule": "D", "pr": 12, "pr_repo": REPO, "round": 4,
              "reason": "unresolved divergence at this round", "by": "owner", "at": "2026-11-24T00:00:00Z"}
    payload["files"].append(file_entry(tmp_path / "divergence/pr-12-waiver.json", canonical(waiver)))
    path = save_snapshot(tmp_path, payload)
    assert run("census", "--snapshot", path).returncode == 0
    rows, asks = map(json.loads, outputs(path))
    authority = [r for r in rows if r["kind"] != "indexed_receipt"]
    assert len(authority) == len(asks) == 3, "unresolved authority must keep its parked scope-resolution ask"
    assert all(r["disposition"] == "refused" for r in authority)
    assert {r["artifact_id"] for r in authority} == {a["artifact_id"] for a in asks}


def test_atomic_publication_restart_and_concurrent_writers(tmp_path, monkeypatch):
    mod = load_module()
    target = tmp_path / "output.json"
    data = b"same immutable output\n"
    real_link = mod.os.link

    def stop(*args):
        raise OSError("stopped before publication")

    monkeypatch.setattr(mod.os, "link", stop)
    with pytest.raises(OSError, match="stopped"):
        mod.publish(target, data)
    assert not target.exists() and not list(tmp_path.glob(".migration-*"))
    monkeypatch.setattr(mod.os, "link", real_link)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: mod.publish(target, data), range(2)))
    mod.publish(target, data)
    assert target.read_bytes() == data
    with pytest.raises(mod.Refusal, match="migration_source_changed"):
        mod.publish(target, b"different capture")
    assert target.read_bytes() == data and not list(tmp_path.glob(".migration-*"))


def test_capture_detects_source_race(tmp_path, monkeypatch):
    mod = load_module()
    root = tmp_path / "scratch"
    root.mkdir()
    index = root / "review-run.index"
    index.write_bytes(b"")
    manifest = {"schema_version": 1, "roots": [str(root)], "repositories": [REPO],
                "scope_evidence": [], "drain_evidence": []}
    path = tmp_path / "roots.json"
    path.write_bytes(canonical(manifest))

    def remote(endpoint):
        index.write_bytes(b"concurrent writer changed the source")
        return []

    monkeypatch.setattr(mod, "gh_api", remote)
    with pytest.raises(mod.Refusal, match="migration_source_changed"):
        mod.capture(path, tmp_path / "capture")
    assert not (tmp_path / "capture/snapshot.json").exists()


def test_verify_reconciles_parked_output(tmp_path):
    path = snapshot(tmp_path)
    assert run("census", "--snapshot", path).returncode == 0
    asks = path.parent / "owner-asks.json"
    altered = json.loads(asks.read_bytes())
    altered[0]["status"] = "granted"
    asks.write_bytes(canonical(altered))
    result = run("verify", "--snapshot", path)
    assert result.returncode == 2 and "migration_readback_mismatch" in result.stderr, "parked is never granted"


def test_history_requires_bound_outcome_not_an_arbitrary_file(tmp_path):
    mod = load_module()
    artifact = {"kind": "design_pass_grant_file", "scope": mod.legacy.empty_scope(),
                "source_locator": str(tmp_path / "grant.grant"), "source_sha256": SCOPE}
    ref = str(tmp_path / "outcome.json")
    evidence = {**artifact, "state": "closed", "reason": "the bound round closed", "evidence_refs": [ref]}
    evidence.pop("kind")
    payload = {"manifest": {"scope_evidence": [evidence]}}
    disposition, reason, _ = mod.classify_scope(artifact, None, payload, {ref: b"READY"})
    assert (disposition, reason) == ("refused", "migration_history_unproven"), "a marker is not proof of scope closure"


def test_historical_waiver_root_is_not_widened_or_dropped(tmp_path):
    mod = load_module()
    root = "a.py:2@" + digest(b"original finding")[:16]
    path = snapshot(tmp_path, body="Waiver: a.py:2 — owner 2026-11-24; unreachable under this binding")
    payload = json.loads(path.read_bytes())
    add_receipt(payload, tmp_path / "receipts", findings=[
        {"file": "moved.py", "line": 99, "description": "still open", "residual_root": root, "cell": "block"}])
    path = save_snapshot(tmp_path, payload)
    assert run("census", "--snapshot", path).returncode == 0
    rows, asks = map(json.loads, outputs(path))
    waiver = next(r for r in rows if r["kind"] == "waiver_line")
    assert waiver["scope"]["finding_ids"] == [root], "moved finding roots must retain their original exact scope"
    assert len(asks) == 1 and len(asks[0]["questions"]) == 1


def test_orphaned_grant_index_entry_is_not_lost(tmp_path):
    path = snapshot(tmp_path, body="")
    payload = json.loads(path.read_bytes())
    grant_payload(payload, tmp_path)
    payload["files"] = [f for f in payload["files"] if not f["locator"].endswith(".grant")]
    path = save_snapshot(tmp_path, payload)
    assert run("census", "--snapshot", path).returncode == 0
    rows = json.loads(outputs(path)[0])
    missing = [r for r in rows if r["kind"] == "design_pass_grant_file"]
    assert len(missing) == 1 and missing[0]["disposition"] == "refused", "indexed grants without source bytes must remain accounted"


def test_recapture_retains_disappeared_body_authority(tmp_path, monkeypatch):
    mod = load_module()
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    old = snapshot(old_dir)
    manifest = {"schema_version": 1, "roots": [], "repositories": [],
                "scope_evidence": [], "drain_evidence": [], "previous_snapshots": [str(old)]}
    path = tmp_path / "roots.json"
    path.write_bytes(canonical(manifest))
    calls = []

    def remote(endpoint):
        calls.append(endpoint)
        if "?" in endpoint:
            return []
        return {"number": 12, "html_url": f"https://github.com/{REPO}/pull/12", "state": "closed",
                "head": {"sha": HEAD}, "body": "", "merged": False, "merged_at": None}

    monkeypatch.setattr(mod, "gh_api", remote)
    mod.capture(path, tmp_path / "new")
    rows, asks = mod.census(*mod.load_snapshot(tmp_path / "new/snapshot.json"))
    assert len(rows) == 1 and rows[0]["disposition"] == "history", "closed targets retain previous source rows"
    assert not asks and any(c.endswith("/pulls/12") for c in calls)


def test_stale_finding_is_not_proof_of_live_waiver_scope(tmp_path):
    path = snapshot(tmp_path, body="Waiver: a.py:2 — owner 2026-11-24; unreachable under this binding")
    payload = json.loads(path.read_bytes())
    add_receipt(payload, tmp_path / "receipts", head="d" * 40,
                findings=[{"file": "a.py", "line": 2, "description": "old BUG", "cell": "block"}])
    path = save_snapshot(tmp_path, payload)
    assert run("census", "--snapshot", path).returncode == 0
    rows, asks = map(json.loads, outputs(path))
    row = next(r for r in rows if r["kind"] == "waiver_line")
    assert (row["disposition"], row["reason"]) == ("refused", "migration_history_unproven"), \
        "stale findings cannot establish live scope or closure"
    assert len(asks) == 1 and asks[0]["scope"]["finding_ids"]


def test_malformed_receipt_identity_stays_accounted(tmp_path):
    path = snapshot(tmp_path, body="")
    payload = json.loads(path.read_bytes())
    add_receipt(payload, tmp_path / "receipts", repo={"bad": "identity"})
    path = save_snapshot(tmp_path, payload)
    result = run("census", "--snapshot", path)
    assert result.returncode == 0, "malformed legacy identity must be a refused row, not a crash: " + result.stderr
    rows = json.loads(outputs(path)[0])
    assert len(rows) == 1 and rows[0]["disposition"] == "refused"
    assert rows[0]["reason"] == "migration_repository_unresolved"


@pytest.mark.parametrize("mode", ["exception", "substitution"])
def test_dispatch_authority_keeps_design_scope(tmp_path, mode):
    path = snapshot(tmp_path, body="")
    payload = json.loads(path.read_bytes())
    _, _, receipt = add_receipt(payload, tmp_path / "receipts", pr=None, row="ROW1", round=1,
                                name="diff-ROW1-sol-r1/review-run.json")
    named = "receipts/" + receipt
    line = f"Design pass {mode}: owner 2026-11-24; scope: ROW1, exact exception reason; design {SCOPE[:12]}"
    if mode == "exception":
        line += f"; receipts {named}"
    field = "owner-exception" if mode == "exception" else "sol-design-pass-owed"
    record = f"{named}\t{SCOPE}\ttier\t2\t{field}\t{line}\n".encode()
    payload["files"].append(file_entry(tmp_path / "dispatch/ROW1.design", record))
    path = save_snapshot(tmp_path, payload)
    assert run("census", "--snapshot", path).returncode == 0
    rows, asks = map(json.loads, outputs(path))
    row = next(r for r in rows if r["kind"] == "design_pass_grant_file")
    assert row["subtype"] == mode and row["reason"] == "migration_history_unproven", "dispatch authority is not a mere receipt"
    assert row["design_row"] == "ROW1" and row["pr"] is None and row["repository"] == REPO
    assert asks[0]["scope"]["design_scope_sha256"] == SCOPE
    assert asks[0]["source"]["verbatim"] == record.decode()


def test_gh_boundary_is_read_only_get(tmp_path, monkeypatch):
    mod = load_module()
    calls = []

    def transport(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(mod.subprocess, "run", transport)
    assert mod.gh_api(f"repos/{REPO}/pulls?state=open&per_page=100&page=1") == []
    assert calls == [["gh", "api", "--method", "GET", f"repos/{REPO}/pulls?state=open&per_page=100&page=1"]], \
        "capture may reach only GitHub API GET, never an authority writer"


def census_payload(payload):
    mod = load_module()
    return mod.census(payload, {f["locator"]: base64.b64decode(f["bytes_b64"]) for f in payload["files"]})


def capture_manifest(tmp_path, root):
    path = tmp_path / "roots.json"
    path.write_bytes(canonical({"schema_version": 1, "roots": [str(root)], "repositories": [REPO],
                                "scope_evidence": [], "drain_evidence": []}))
    return path


@pytest.mark.parametrize("git_marker", ["directory", "file"])
def test_discovery_excludes_git_checkouts(tmp_path, git_marker):
    mod = load_module()
    root = tmp_path / "scratch"
    checkout = root / "ordinary-name"
    checkout.mkdir(parents=True)
    marker = checkout / ".git"
    if git_marker == "directory":
        marker.mkdir()
    else:
        marker.write_text("gitdir: elsewhere\n")
    (checkout / "review-run.index").write_text("copied checkout must not enter inventory")
    (root / "review-run.index").write_bytes(b"")
    assert mod.discover([str(root)]) == {str(root / "review-run.index")}, \
        "both .git directory and worktree .git file must exclude their entire checkout"


def test_read_source_refuses_symlinked_ancestor(tmp_path):
    mod = load_module()
    real = tmp_path / "real"
    real.mkdir()
    (real / "source").write_bytes(b"receipt")
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    with pytest.raises(mod.Refusal, match="migration_source_unreadable: symlink"):
        mod.read_source(alias / "source")


def test_read_source_detects_concurrent_writer(tmp_path, monkeypatch):
    mod = load_module()
    path = tmp_path / "source"
    path.write_bytes(b"original")
    real_fstat = mod.os.fstat
    calls = 0

    def changed(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            path.write_bytes(b"concurrent writer changed size")
        return real_fstat(fd)

    monkeypatch.setattr(mod.os, "fstat", changed)
    with pytest.raises(mod.Refusal, match="migration_source_changed"):
        mod.read_source(path)


def test_capture_detects_discovered_path_race(tmp_path, monkeypatch):
    mod = load_module()
    root = tmp_path / "scratch"
    root.mkdir()
    manifest = capture_manifest(tmp_path, root)

    def remote(endpoint):
        (root / "review-run.index").write_bytes(b"")
        return []

    monkeypatch.setattr(mod, "gh_api", remote)
    with pytest.raises(mod.Refusal, match="migration_source_changed"):
        mod.capture(manifest, tmp_path / "capture")
    assert not (tmp_path / "capture/snapshot.json").exists()


def test_scope_outcome_requires_exact_scope(tmp_path):
    path = snapshot(tmp_path, state="CLOSED")
    payload = json.loads(path.read_bytes())
    rows, _ = census_payload(payload)
    row = rows[0]
    different_scope = dict(row["scope"], round=5)
    outcome = {"schema_version": 1, "kind": "migration_scope_outcome",
               "source_locator": row["source_locator"], "source_sha256": row["source_sha256"],
               "scope": different_scope, "state": "closed", "reason": "different round closed"}
    ref = tmp_path / "outcome.json"
    payload["files"].append(file_entry(ref, canonical(outcome)))
    payload["manifest"]["scope_evidence"] = [
        {k: v for k, v in outcome.items() if k not in ("schema_version", "kind")} | {"evidence_refs": [str(ref)]}]
    rows, asks = census_payload(payload)
    assert (rows[0]["disposition"], rows[0]["reason"]) == ("refused", "migration_scope_conflict"), \
        "same source digest cannot close a different scope"
    assert len(asks) == 1 and asks[0]["scope"] == row["scope"], "scope conflicts must retain the original owner question"


@pytest.mark.parametrize("stale", ["old_head", "superseded_round"])
def test_waiver_requires_every_root_in_latest_live_scope(tmp_path, stale):
    payload = json.loads(snapshot(tmp_path, body="Waiver: a.py:2 — owner 2026-11-24; unreachable under this binding").read_bytes())
    store = tmp_path / "receipts"
    first = {"path": "a.py", "line": 2, "id": "a.py:2#stale", "cell": "block"}
    second = dict(first, id="a.py:2#live")
    add_receipt(payload, store, round=1, head="d" * 40 if stale == "old_head" else HEAD, findings=[first])
    add_receipt(payload, store, round=2, findings=[second])
    rows, asks = census_payload(payload)
    waiver = next(r for r in rows if r["kind"] == "waiver_line")
    assert (waiver["disposition"], waiver["reason"]) == ("refused", "migration_history_unproven"), \
        "one live root cannot prove all roots; superseded rounds cannot prove current applicability"
    assert asks[0]["scope"]["finding_ids"] == ["a.py:2#live", "a.py:2#stale"]


@pytest.mark.parametrize("dependency", [[], {}, None, 123])
def test_invalid_grant_dependency_is_accounted_without_traversal(tmp_path, dependency):
    payload = json.loads(snapshot(tmp_path, body="").read_bytes())
    location, raw, _ = grant_payload(payload, tmp_path)
    grant = json.loads(raw)
    grant["prior_receipt"]["receipt"] = dependency
    data = canonical(grant)
    for entry in payload["files"]:
        if entry["locator"] == str(location):
            entry.update(file_entry(location, data))
        elif entry["locator"].endswith("review-grant.index"):
            index = base64.b64decode(entry["bytes_b64"]).replace(digest(raw).encode(), digest(data).encode())
            entry.update(file_entry(Path(entry["locator"]), index))
    path = save_snapshot(tmp_path, payload)
    result = run("census", "--snapshot", path)
    assert result.returncode == 0, "invalid dependency must be inventoried, not crash: " + result.stderr
    rows, asks = map(json.loads, outputs(path))
    row = next(r for r in rows if r["kind"] == "design_pass_grant_file")
    assert (row["disposition"], row["reason"]) == ("refused", "migration_artifact_invalid")
    assert len(asks) == 1, "invalid grants still need a scope-resolution question"


@pytest.mark.parametrize("target", ["grants/round.json", "dispatch/round.design"])
def test_indexed_unsupported_target_cannot_disappear(tmp_path, target):
    payload = json.loads(snapshot(tmp_path, body="").read_bytes())
    store = tmp_path / "receipts"
    raw = b"{}" if target.endswith(".json") else f"receipts/diff-ROW1-sol-r3/review-run.json\t{SCOPE}\n".encode()
    payload["files"].extend([
        file_entry(store / target, raw),
        file_entry(store / "review-grant.index",
                   f"{digest(raw)}\t{target}\tROW1\tsol\t4\t{PRIOR}\tdirector-1\n".encode())])
    path = save_snapshot(tmp_path, payload)
    result = run("census", "--snapshot", path)
    assert result.returncode == 0, result.stderr
    rows, asks = map(json.loads, outputs(path))
    assert len(rows) == len(asks) == 1, "matching indexed bytes require a corresponding artifact row"
    assert (rows[0]["disposition"], rows[0]["reason"]) == ("refused", "migration_artifact_invalid")
    assert run("verify", "--snapshot", path).returncode == 2, "unsupported index targets must block completion"


@pytest.mark.parametrize("case", ["nonmerged", "wrong_commit", "verified"])
def test_drain_checks_are_independent(tmp_path, case):
    payload = json.loads(snapshot(tmp_path).read_bytes())
    commit = "d" * 40
    # Exercise census's defensive state check independently of snapshot grammar:
    # a cached nonmerged state must not qualify even when the commit agrees.
    payload["pull_requests"][0].update(state="CLOSED" if case == "nonmerged" else "MERGED",
                                      merge_commit="e" * 40 if case == "wrong_commit" else commit)
    ref = tmp_path / "director-merge.json"
    payload["files"].append(file_entry(ref, b"director merge evidence"))
    payload["manifest"]["drain_evidence"] = [{"repository": REPO, "pr": 12, "head": HEAD,
                                            "merge_commit": commit, "evidence_refs": [str(ref)]}]
    rows, _ = census_payload(payload)
    row = rows[0]
    if case == "verified":
        assert row["disposition"] == "history", "verified candidates retain scope disposition, never drained"
    else:
        assert (row["disposition"], row["reason"]) == ("refused", "migration_drain_unverified"), \
            "drain requires both MERGED state and the exact merge commit"
    assert len(row["result_refs"]) == 1 and row["result_refs"][0].startswith("drain_candidate:")


@pytest.mark.parametrize("state", ["OPEN", "CLOSED"])
def test_recapture_preserves_intrinsic_refusals(tmp_path, state):
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    malformed = "review round grant: r4 - owner 2026-11-24; scope: fix"
    old = snapshot(old_dir, body=malformed)
    payload = json.loads(snapshot(tmp_path, body="", state=state).read_bytes())
    payload["manifest"]["previous_snapshots"] = [str(old)]
    payload["files"].append(file_entry(old, old.read_bytes()))
    path = save_snapshot(tmp_path, payload)
    result = run("census", "--snapshot", path)
    assert result.returncode == 0, result.stderr
    rows, asks = map(json.loads, outputs(path))
    assert (rows[0]["disposition"], rows[0]["reason"]) == ("refused", "migration_artifact_invalid"), \
        "recapture cannot erase source-integrity or grammar refusals"
    assert len(asks) == 1 and asks[0]["source"]["verbatim"] == malformed
    assert asks[0]["questions"][0]["options"] == ["scope resolved", "declined"]
    assert run("verify", "--snapshot", path).returncode == 2


@pytest.mark.parametrize("field,value", [
    ("reviewed_head", "d" * 40), ("lane", "claude-empirical"), ("round", 2),
    ("pr", 13), ("reviewed_patch_sha256", "e" * 64),
])
def test_receipt_index_identity_must_match_bytes(tmp_path, field, value):
    payload = json.loads(snapshot(tmp_path, body="").read_bytes())
    _, old_digest, name = add_receipt(payload, tmp_path / "receipts")
    entry = next(f for f in payload["files"] if f["locator"].endswith(name))
    doc = json.loads(base64.b64decode(entry["bytes_b64"]))
    doc[field] = value
    data = canonical(doc)
    entry.update(file_entry(Path(entry["locator"]), data))
    index = next(f for f in payload["files"] if f["locator"].endswith(".index"))
    index.update(file_entry(Path(index["locator"]),
                            base64.b64decode(index["bytes_b64"]).replace(old_digest.encode(), digest(data).encode())))
    rows, _ = census_payload(payload)
    assert (rows[0]["disposition"], rows[0]["reason"]) == ("refused", "import_index_identity_mismatch"), \
        "matching digest cannot hide an index/receipt identity mismatch"


@pytest.mark.parametrize("column,value", [
    (0, "0" * 64), (1, "grants/other.grant"), (2, "OTHER"), (3, "claude-empirical"),
    (4, "5"), (5, "d" * 64),
])
def test_grant_index_binding_must_match_artifact(tmp_path, column, value):
    payload = json.loads(snapshot(tmp_path, body="").read_bytes())
    grant_payload(payload, tmp_path)
    index = next(f for f in payload["files"] if f["locator"].endswith("review-grant.index"))
    fields = base64.b64decode(index["bytes_b64"]).decode().rstrip("\n").split("\t")
    fields[column] = value
    index.update(file_entry(Path(index["locator"]), ("\t".join(fields) + "\n").encode()))
    rows, asks = census_payload(payload)
    row = next(r for r in rows if r["subtype"] == "design_round")
    expected = "migration_artifact_invalid" if column < 2 else "migration_scope_conflict"
    assert (row["disposition"], row["reason"]) == ("refused", expected), \
        "grant index must bind digest, path, row, lane, round and prior receipt"
    assert any(a["artifact_id"] == row["artifact_id"] for a in asks)


@pytest.mark.parametrize("case", ["duplicate", "nonopen"])
def test_capture_refuses_invalid_pagination(tmp_path, monkeypatch, case):
    mod = load_module()
    root = tmp_path / "scratch"
    root.mkdir()
    manifest = capture_manifest(tmp_path, root)
    doc = {"number": 12, "html_url": f"https://github.com/{REPO}/pull/12",
           "head": {"sha": HEAD}, "body": "", "state": "closed" if case == "nonopen" else "open"}
    monkeypatch.setattr(mod, "gh_api", lambda endpoint: [doc, doc] if case == "duplicate" else [doc])
    with pytest.raises(mod.Refusal, match="migration_inventory_incomplete: duplicate/nonopen pagination"):
        mod.capture(manifest, tmp_path / "capture")
    assert not (tmp_path / "capture/snapshot.json").exists()


@pytest.mark.parametrize("relationship", ["equal", "inside", "ancestor"])
def test_capture_refuses_output_input_overlap(tmp_path, monkeypatch, relationship):
    mod = load_module()
    root = tmp_path / "scratch"
    root.mkdir()
    manifest = capture_manifest(tmp_path, root)
    destination = root if relationship == "equal" else root / "capture" if relationship == "inside" else tmp_path
    monkeypatch.setattr(mod, "gh_api", lambda endpoint: [])
    with pytest.raises(mod.Refusal, match="migration_argument_invalid: output overlaps an input root"):
        mod.capture(manifest, destination)
    assert not (destination / "snapshot.json").exists()


@pytest.mark.parametrize("binding", ["waiver_cannot_discharge_indexed_grant", "row", "lane", "round", "prior"])
def test_grant_index_requires_matching_artifact_binding(tmp_path, binding):
    payload = json.loads(snapshot(tmp_path, body="").read_bytes())
    store = tmp_path / "receipts"
    if binding == "waiver_cannot_discharge_indexed_grant":
        location = store / "divergence/pr-12-waiver.json"
        raw = canonical({"rule": "D", "pr": 12, "pr_repo": REPO, "round": 4,
                         "reason": "unresolved divergence at this round", "by": "owner",
                         "at": "2026-11-24T00:00:00Z"})
        payload["files"].append(file_entry(location, raw))
        payload["files"].append(file_entry(store / "review-grant.index",
            f"{digest(raw)}\tdivergence/{location.name}\tROW1\tsol\t4\t{PRIOR}\tdirector-1\n".encode()))
    else:
        location, _, _ = grant_payload(payload, tmp_path)
        entry = next(f for f in payload["files"] if f["locator"].endswith("review-grant.index"))
        fields = base64.b64decode(entry["bytes_b64"]).decode().rstrip("\n").split("\t")
        column, value = {"row": (2, "OTHER"), "lane": (3, "claude-empirical"),
                         "round": (4, "5"), "prior": (5, "d" * 64)}[binding]
        fields[column] = value
        entry.update(file_entry(Path(entry["locator"]), ("\t".join(fields) + "\n").encode()))
    rows, _ = census_payload(payload)
    parsed = next(r for r in rows if r["source_locator"] == str(location) and r["subtype"] != "lost_index_entry")
    outcome = {"schema_version": 1, "kind": "migration_scope_outcome",
               "source_locator": parsed["source_locator"], "source_sha256": parsed["source_sha256"],
               "scope": parsed["scope"], "state": "closed", "reason": "covered source scope closed"}
    ref = tmp_path / "outcome.json"
    payload["files"].append(file_entry(ref, canonical(outcome)))
    payload["manifest"]["scope_evidence"] = [
        {k: v for k, v in outcome.items() if k not in ("schema_version", "kind")} | {"evidence_refs": [str(ref)]}]
    rows, asks = census_payload(payload)
    indexed = [r for r in rows if r["subtype"] == "lost_index_entry"]
    assert len(indexed) == 1, "a waiver, or a grant with another binding, cannot account for an indexed design grant"
    assert (indexed[0]["disposition"], indexed[0]["reason"]) == ("refused", "migration_artifact_invalid")
    assert any(a["artifact_id"] == indexed[0]["artifact_id"] for a in asks)
    path = save_snapshot(tmp_path, payload)
    assert run("verify", "--snapshot", path).returncode == 2, "closing another artifact must not discharge an indexed grant"


@pytest.mark.parametrize("conflict", ["scope", "duplicate", "source"])
def test_recapture_reevaluates_evidence_not_source_failures(tmp_path, conflict):
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    payload = json.loads(snapshot(old_dir, body="" if conflict == "source" else
        "Review round grant: r4 — owner 2026-11-24; scope: fix").read_bytes())
    if conflict == "source":
        grant_payload(payload, old_dir)
        index = next(f for f in payload["files"] if f["locator"].endswith("review-grant.index"))
        data = base64.b64decode(index["bytes_b64"]).replace(b"\tsol\t4\t", b"\tsol\t5\t")
        index.update(file_entry(Path(index["locator"]), data))
    rows, _ = census_payload(payload)
    original = next(r for r in rows if r["subtype"] == ("design_round" if conflict == "source" else "legacy"))
    outcome = {"schema_version": 1, "kind": "migration_scope_outcome",
               "source_locator": original["source_locator"], "source_sha256": original["source_sha256"],
               "scope": original["scope"], "state": "closed", "reason": "exact covered scope closed"}
    evidence = {k: v for k, v in outcome.items() if k not in ("schema_version", "kind")}
    if conflict != "source":
        wrong = dict(evidence, scope=dict(original["scope"], round=5))
        payload["manifest"]["scope_evidence"] = [
            dict(wrong, evidence_refs=[str(old_dir / "wrong.json")])] * (2 if conflict == "duplicate" else 1)
    old = save_snapshot(old_dir, payload)
    rows, _ = census_payload(json.loads(old.read_bytes()))
    assert next(r for r in rows if r["artifact_id"] == original["artifact_id"])["reason"] == "migration_scope_conflict"
    # Retain through two captures: intrinsic provenance must not be lost at a hop.
    for generation in range(2):
        current = tmp_path / f"capture-{generation}"
        current.mkdir()
        payload = json.loads(snapshot(current, body="").read_bytes())
        ref = current / "corrected.json"
        payload["files"].extend([file_entry(old, old.read_bytes()), file_entry(ref, canonical(outcome))])
        payload["manifest"].update(previous_snapshots=[str(old)],
            scope_evidence=[dict(evidence, evidence_refs=[str(ref)])])
        old = save_snapshot(current, payload)
        result = run("census", "--snapshot", old)
        assert result.returncode == 0, result.stderr
        rows, asks = map(json.loads, outputs(old))
        row = next(r for r in rows if r["artifact_id"] == original["artifact_id"])
        if conflict == "source":
            assert (row["disposition"], row["reason"]) == ("refused", "migration_scope_conflict"), \
                "corrected applicability cannot repair intrinsic source-binding failures"
            assert any(a["artifact_id"] == row["artifact_id"] for a in asks)
        else:
            assert row["disposition"] == "history", "corrected exact evidence must clear earlier applicability conflicts"
            assert not asks, "closed exact scope must no longer need an owner question"
            assert run("verify", "--snapshot", old).returncode == 0


GRANT_LINE = "Review round grant: r4 — owner 2026-11-24; scope: fix"
PARITY = {
    "merged_drain_unverified": ("refused", "migration_drain_unverified"),
    "open_drain_unverified": ("refused", "migration_drain_unverified"),
    "target_absent_closed_evidence": ("refused", "migration_inventory_incomplete"),
    "verified_drain": ("history", "captured GitHub target is closed"),
}


@pytest.mark.parametrize("case", list(PARITY))
def test_carried_row_disposition_matches_fresh_row(tmp_path, case):
    """Recapture re-derives a carried row exactly as a fresh row on the current evidence."""
    good, bad = "d" * 40, "e" * 40
    divergence = case == "target_absent_closed_evidence"
    state = "OPEN" if case in ("open_drain_unverified", "target_absent_closed_evidence") else "MERGED"
    merge = None if state == "OPEN" else good if case == "verified_drain" else bad
    waiver_path = tmp_path / "store/divergence/pr-12-waiver.json"
    waiver = canonical({"rule": "D", "pr": 12, "pr_repo": REPO, "round": 4,
                        "reason": "unresolved divergence at this round", "by": "owner",
                        "at": "2026-11-24T00:00:00Z"})
    proof = tmp_path / "director-merge.json"
    drain = {"repository": REPO, "pr": 12, "head": HEAD, "merge_commit": good, "evidence_refs": [str(proof)]}
    outcome_ref = tmp_path / "outcome.json"

    def capture(name, *, with_source, present=True, drains=True):
        directory = tmp_path / name
        directory.mkdir()
        payload = json.loads(snapshot(directory, body=GRANT_LINE if with_source and not divergence else "",
                                      state=state).read_bytes())
        payload["pull_requests"][0]["merge_commit"] = merge
        if not present:
            payload["pull_requests"] = []  # Hand-built: a real capture fetches retained targets.
        if with_source and divergence:
            payload["files"].append(file_entry(waiver_path, waiver))
        if drains and not divergence:
            payload["files"].append(file_entry(proof, b"director merge evidence"))
            payload["manifest"]["drain_evidence"] = [drain]
        return payload

    old = capture("old", with_source=True, drains=case != "open_drain_unverified")
    old_path = save_snapshot(tmp_path / "old", old)
    old_rows, _ = census_payload(json.loads(old_path.read_bytes()))
    source = next(r for r in old_rows if r["kind"] in ("body_grant_line", "divergence_waiver_file"))
    if case == "open_drain_unverified":
        assert (source["disposition"], source["result_refs"]) == ("asked", []), "never refused before recapture"

    def current(name, *, with_source):
        payload = capture(name, with_source=with_source, present=not divergence)
        if divergence:
            outcome = {"schema_version": 1, "kind": "migration_scope_outcome",
                       **{k: source[k] for k in ("source_locator", "source_sha256", "scope")},
                       "state": "closed", "reason": "exact covered scope closed"}
            payload["files"].append(file_entry(outcome_ref, canonical(outcome)))
            payload["manifest"]["scope_evidence"] = [
                {k: v for k, v in outcome.items() if k not in ("schema_version", "kind")}
                | {"evidence_refs": [str(outcome_ref)]}]
        if not with_source:
            payload["files"].append(file_entry(old_path, old_path.read_bytes()))
            payload["manifest"]["previous_snapshots"] = [str(old_path)]
        path = save_snapshot(tmp_path / name, payload)
        return census_payload(json.loads(path.read_bytes()))

    fresh_rows, _ = current("fresh", with_source=True)
    carried_rows, carried_asks = current("carried", with_source=False)
    fresh = next(r for r in fresh_rows if r["artifact_id"] == source["artifact_id"])
    carried = next(r for r in carried_rows if r["artifact_id"] == source["artifact_id"])
    assert str(old_path) in carried["evidence_refs"], "the row must come from the earlier snapshot"
    assert (fresh["disposition"], fresh["reason"]) == PARITY[case], \
        "unverified drains and absent targets refuse; a verified drain keeps its history"
    assert (carried["disposition"], carried["reason"], carried["result_refs"]) == \
        (fresh["disposition"], fresh["reason"], fresh["result_refs"]), \
        "a carried row must get the fresh row's disposition, reason and result_refs"
    assert len(carried["result_refs"]) == (0 if divergence else 1)
    parked = {a["artifact_id"] for a in carried_asks}
    assert (source["artifact_id"] in parked) == (PARITY[case][0] != "history"), "refused rows keep their parked ask"


# Apply runs against a real, isolated ledger plugin. StoreCheck's existing Python
# injection boundary admits fixtures; the CLI has no admission override.
APPLY_CHILD = r'''
import base64, importlib, json, os, shutil, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import review_migration as migration
import review_migration_apply as materialize
import review_records
rg = review_records.review_gate()
for name in ("receipt_import", "receipt_writer", "ledger_records", "ledger_runtime", "records", "gh", "store"):
    importlib.import_module("review_gate." + name)
tmp = Path(sys.argv[2])
source = Path(os.environ.get("PYTHONPATH", "").split(os.pathsep)[0]) / "ledger"
if not source.is_dir():
    source = Path(sys.argv[1]).parent / "skills/_lib/ledger"
plugin = tmp / "plugin"
shutil.copytree(source, plugin / "ledger", ignore=shutil.ignore_patterns("tests", "__pycache__"))
version = __import__("re").search(r'__version__ = "([^"]+)"', (source / "__init__.py").read_text())[1]
(plugin / ".claude-plugin").mkdir()
(plugin / ".claude-plugin/plugin.json").write_text(json.dumps({"name":"ledger-hooks", "version":version}))
os.environ["PYTHONPATH"] = str(plugin)
(tmp / "temp-roots").write_text(str(tmp / "lane-tmp") + "\n")
(tmp / "sandbox-roots").write_text(".fixture-sandbox\n")
os.environ["TMPDIR"] = str(tmp / "lane-tmp")
check = rg.store.StoreCheck(str(tmp / "temp-roots"), str(tmp / "sandbox-roots"),
                           environ=os.environ, gettempdir=lambda: str(tmp / "lane-tmp"))
db = tmp / "db/ledger.db"
db.parent.mkdir()
records = rg.ledger_records.LedgerRecords(str(db), plugin_check=check, guard_patterns=review_records.toolkit_guard_patterns())
rg.ledger_runtime.load_ledger(check)
store = rg.ledger_runtime.ledger_module("store")
with store.open_ledger(str(db)) as lg:
    for item in ("pr-item", "T2"):
        lg.append(kind="item.created", payload={"type":"ticket","title":item},
                  item_id=item, idempotency_key="new:"+item)
    lg.append(kind="item.linked", payload={"rel":"pr","target":"https://github.com/example/toolkit/pull/12"},
              item_id="pr-item", idempotency_key="pr-link")
def canonical(value):
    return migration.canonical(value)
def receipt(lane="sol", round=1, head="a"*40, **changes):
    return dict(pr_repo="example/toolkit", pr=12, reviewed_head=head, lane=lane, round=round,
                tier="guard", counts_toward_cap=True, requested_model="test-model",
                served_model="test-model", severity_rubric="v2", verdict="approved",
                findings=[], hardened_carried=[], cells={"block":0,"harden":0,"nit":0},
                open_bugs=0, changed_files_sha256="f"*64, base="b"*40, **changes)
def put(doc, name):
    name = "pr-12-" + name
    data = canonical(doc)
    target = tmp / "receipts" / name / "review-run.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    index = tmp / "receipts/review-run.index"
    line = f'{migration.sha(data)}\t{name}/review-run.json\t{doc["reviewed_head"]}\t{doc["lane"]}\t{doc["round"]}\t12\t-\n'
    with index.open("a") as output:
        output.write(line)
    return migration.sha(data)
def capture(body="", projection=False, scope_evidence=None):
    prs = [{"repository":"example/toolkit","pr":12,"url":"https://github.com/example/toolkit/pull/12",
            "head":"a"*40,"body":body,"state":"OPEN","merge_commit":None}]
    files = {str(p):p.read_bytes() for p in (tmp / "receipts").rglob("*") if p.is_file()}
    for evidence in scope_evidence or []:
        files[evidence["evidence_refs"][0]] = Path(evidence["evidence_refs"][0]).read_bytes()
    manifest = dict(schema_version=1, roots=[str(tmp / "receipts")], repositories=["example/toolkit"],
                    scope_evidence=scope_evidence or [], drain_evidence=[])
    if projection:
        manifest["projection_stores"] = True
    snap = dict(schema_version=1, manifest=manifest, files=[
        dict(locator=p, sha256=migration.sha(data), bytes_b64=base64.b64encode(data).decode())
        for p,data in sorted(files.items())], pull_requests=prs, errors=[])
    snap["snapshot_id"] = migration.sha(canonical(snap))
    destination = tmp / "capture"
    destination.mkdir(exist_ok=True)
    path = destination / "snapshot.json"
    path.write_bytes(canonical(snap))
    migration.gh_api = lambda endpoint: dict(number=12, html_url=prs[0]["url"],
        head={"sha":prs[0]["head"]}, body=prs[0]["body"], state="open", merged=False, merge_commit_sha=None)
    return path, snap, files
class Gh:
    def run(self, args):
        if args[1] == "graphql":
            value = {"data":{"repository":{"nameWithOwner":"example/toolkit","defaultBranchRef":{"name":"main"},
                "pullRequest":{"number":12,"headRefOid":"a"*40,"headRefName":"branch",
                    "headRepository":{"nameWithOwner":"example/toolkit"},"isCrossRepository":False,
                    "baseRefName":"main","baseRefOid":"b"*40,"state":"OPEN","isDraft":False,"changedFiles":1}}}}
        else:
            value = {"merge_base_commit":{"sha":"b"*40}}
        return rg.gh.GhResult(0, canonical(value), b"")
gh = Gh()
def apply(plan):
    path,snap,files = plan
    return materialize.apply(path,snap,files, records=records, store_check=check, gh=gh)
def events(kind=None):
    with store.open_ledger_readonly(str(db)) as lg:
        return lg.events(kind=kind)
def rows(plan):
    return json.loads((plan[0].parent / "census.json").read_bytes())
'''


def test_apply_changed_source_before_any_output(tmp_path, monkeypatch):
    path = snapshot(tmp_path, body="")
    payload = json.loads(path.read_bytes())
    add_receipt(payload, tmp_path / "receipts")
    for entry in payload["files"]:
        target = Path(entry["locator"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(entry["bytes_b64"]))
    path = save_snapshot(tmp_path, payload)
    receipt = next(Path(f["locator"]) for f in payload["files"] if f["locator"].endswith(".json"))
    receipt.write_bytes(receipt.read_bytes() + b" ")
    monkeypatch.setenv("PATH", str(tmp_path / "no-executables"))
    result = run("apply", "--snapshot", path)
    assert result.returncode == 2 and "migration_source_changed" in result.stderr, \
        "a changed receipt must refuse before opening a ledger or publishing outcomes"
    assert not (path.parent / "census.json").exists()


def apply_scenario(tmp_path, code):
    result = subprocess.run([sys.executable, "-B", "-c", APPLY_CHILD + "\n" + code, str(SCRIPTS), str(tmp_path)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_apply_import_readback_restart_and_row5(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "one")
plan = capture()
apply(plan)
result = rows(plan)[0]
assert result["disposition"] == "imported", "only read-back receipts become imported"
assert result["pr_item"] == "pr-item"
assert len(events("review.receipt")) == len(events("doc.attached")) == 1
before = events()
apply(plan)
assert events() == before, "a rerun must never rewrite receipt events"
event = events("review.receipt")[0]
assert event.payload["imported_from"]["sha256"] == result["source_sha256"]
''')


def test_apply_prless_receipt_stays_unresolved(tmp_path):
    apply_scenario(tmp_path, '''
doc = receipt(design_row="ROW1", design_scope_sha256="b"*64)
doc["pr"] = None
put(doc, "design-row")
index = tmp / "receipts/review-run.index"
index.write_text(index.read_text().replace("\\t12\\t", "\\t-\\t"))
plan = capture()
before, _ = migration.census(plan[1], plan[2])
assert len(before) == 1 and before[0]["pr"] is None
assert before[0]["disposition"] == "pending"
ledger_before = events()
try:
    apply(plan)
except migration.Refusal as exc:
    assert str(exc).startswith("migration_scope_unresolved:"), "pending PR-less receipt must refuse migration_scope_unresolved"
else:
    raise AssertionError("pending PR-less receipt must refuse migration_scope_unresolved")
assert rows(plan) == before, "unresolved receipt must remain pending, never imported or skipped"
assert json.loads((plan[0].parent / "outcomes.json").read_bytes())["imported"] == []
assert events() == ledger_before, "unresolved scope must not write receipt events or documents"
''')


def test_apply_row5_preserves_event_and_provenance(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "one")
plan = capture()
data = next(data for path,data in plan[2].items() if path.endswith(".json"))
rg.receipt_writer.write_receipt(data, records=records, store_check=check)
before = events()
apply(plan)
assert events() == before, "row-5 events are immutable"
assert rows(plan)[0]["reason"] == "already_recorded", "provenance belongs only in the census"
assert "imported_from" not in events("review.receipt")[0].payload
''')


def test_apply_keeps_old_heads_and_siblings(tmp_path):
    apply_scenario(tmp_path, '''
first = receipt(head="c"*40)
prior = put(first, "old")
second = receipt(round=2)
second["prior_receipt"] = {"sha256":prior}
source = put(second, "new")
sibling = dict(second, reparsed_from={"sha256":source}, requested_model="other-model")
put(sibling, "sibling")
plan = capture()
apply(plan)
assert len(events("review.receipt")) == 3, "old heads and siblings are carry history, not filtered"
assert all(row["disposition"] == "imported" for row in rows(plan))
assert events("review.receipt")[-1].payload["supersedes"] == events("review.receipt")[-2].id
''')


def test_apply_partial_and_readback_failure_resume(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "one")
put(receipt(lane="claude-empirical"), "two")
plan = capture()
original = rg.receipt_import.append_receipt
calls = []
def interrupted(*args):
    calls.append(1)
    if len(calls) == 2:
        raise RuntimeError("stop after first receipt")
    return original(*args)
rg.receipt_import.append_receipt = interrupted
try:
    apply(plan)
except migration.Refusal as exc:
    assert str(exc).startswith("import_partial:"), "upstream refusals propagate unchanged"
else:
    raise AssertionError("partial import must refuse")
assert sorted(r["disposition"] for r in rows(plan)) == ["imported","pending"], "read-back precedes imported"
rg.receipt_import.append_receipt = original
before = events("review.receipt")[0]
apply(plan)
assert len(events("review.receipt")) == 2 and events("review.receipt")[0] == before
assert all(r["disposition"] == "imported" for r in rows(plan))
''')


def test_apply_hardening_satisfies_gate_and_reuses_child(tmp_path):
    apply_scenario(tmp_path, '''
doc = receipt()
doc["findings"] = [{"file":"a.py","line":2,"description":"guard the exact target","cell":"harden",
                    "reach":"lane","breaks":"avail","evidence":"probed","cell_reason":None}]
doc["cells"]["harden"] = 1
put(doc, "one")
put(receipt(lane="claude-empirical"), "two")
plan = capture("Hardening: a.py:2 — T2")
apply(plan)
hardening = next(r for r in rows(plan) if r["kind"] == "hardening_line")
assert hardening["disposition"] == "imported", "hardening requires a finding-specific child"
subject = rg.records.Subject("https://github.com/example/toolkit/pull/12", "example/toolkit", 12,
                             "a"*40, "", "f"*64, ("pr-item",))
proof = records.hardening(subject, "pr-item")
assert proof[1], "the real gate must read the child source and parent"
before = events()
apply(plan)
assert events() == before, "repeat hardening must reuse exactly the same child"
''')


@pytest.mark.parametrize("mode", ["ambiguous", "self", "unresolved"])
def test_apply_hardening_refuses_unsafe_ticket(tmp_path, mode):
    apply_scenario(tmp_path, f'''
doc = receipt()
doc["findings"] = [{{"file":"a.py","line":2,"description":"guard target","cell":"harden",
                    "reach":"lane","breaks":"avail","evidence":"probed","cell_reason":None}}]
doc["cells"]["harden"] = 1
put(doc, "one")
mode = {mode!r}
if mode == "ambiguous":
    with store.open_ledger(str(db), create=False) as lg:
        lg.append(kind="item.linked",payload={{"rel":"url","target":"T2"}},
                  item_id="pr-item",idempotency_key="also-ticket")
ticket = "#12" if mode == "self" else "T9" if mode == "unresolved" else "T2"
plan = capture("Hardening: a.py:2 — " + ticket)
try:
    apply(plan)
except migration.Refusal as exc:
    expected = {{"ambiguous":"migration_followup_ambiguous", "self":"migration_followup_self_reference",
                 "unresolved":"migration_followup_unresolved"}}[mode]
    assert str(exc).startswith(expected + ":"), "unsafe hardening target must refuse by name"
else:
    raise AssertionError("unsafe hardening must refuse")
assert not [e for e in events("item.created") if ":harden:" in e.payload.get("source","")]
''')


@pytest.mark.parametrize("elected", [False, True])
def test_apply_projection_preserves_index_and_bytes(tmp_path, elected):
    apply_scenario(tmp_path, f'''
put(receipt(), "one")
index = tmp / "receipts/review-run.index"
line = index.read_bytes()
index.write_bytes(line + line)
plan = capture(projection={elected!r})
if not {elected!r}:
    try:
        apply(plan)
    except migration.Refusal as exc:
        assert str(exc).startswith("import_index_invalid:"), "without E1 reused stores remain refused"
    else:
        raise AssertionError("reused-path store must refuse without E1")
    assert not events("review.receipt"), "refusal must precede imports"
else:
    apply(plan)
    event = events("review.receipt")[0]
    projected = Path(event.payload["imported_from"]["store"])
    original = tmp / "receipts/pr-12-one/review-run.json"
    copied = projected / "pr-12-one/review-run.json"
    assert copied.read_bytes() == original.read_bytes(), "projection never re-mints document bytes"
    assert copied.stat().st_nlink == 1 and copied.stat().st_ino != original.stat().st_ino, "no hardlinks"
    assert (projected / "review-run.index").read_bytes() == line, "copy the original matching index entry"
    manifest = json.loads((projected / "manifest.json").read_bytes())
    assert len(manifest["entries"]) == 2 and manifest["entries"][1]["reason"] == "identical_entry"
    before = events()
    apply(plan)
    assert events() == before
''')


def test_apply_readback_failure_never_marks_imported(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "one")
plan = capture()
original = materialize.receipt_readback
materialize.receipt_readback = lambda *args: migration.refuse("migration_readback_mismatch", "interrupted read-back")
try:
    apply(plan)
except migration.Refusal as exc:
    assert str(exc).startswith("migration_readback_mismatch:")
else:
    raise AssertionError("read-back failure must refuse")
assert rows(plan)[0]["disposition"] == "pending", "subprocess success is not import evidence"
assert len(events("review.receipt")) == 1
materialize.receipt_readback = original
apply(plan)
assert rows(plan)[0]["disposition"] == "imported" and len(events("review.receipt")) == 1
''')


@pytest.mark.parametrize("when", ["first", "rerun"])
def test_apply_source_movement_invalidates_plan(tmp_path, when):
    apply_scenario(tmp_path, f'''
put(receipt(), "one")
plan = capture()
if {when!r} == "rerun":
    apply(plan)
before = events()
read = migration.gh_api
migration.gh_api = lambda endpoint: dict(read(endpoint), body="moved source")
try:
    apply(plan)
except migration.Refusal as exc:
    assert str(exc).startswith("migration_source_changed:"), "changed body invalidates captured scope"
else:
    raise AssertionError("source movement must refuse")
assert events() == before
''')


@pytest.mark.parametrize("when", ["first", "rerun"])
def test_importer_changed_bytes_boundary(tmp_path, when):
    apply_scenario(tmp_path, f'''
put(receipt(), "one")
plan = capture()
if {when!r} == "rerun":
    apply(plan)
before = events()
target = tmp / "receipts/pr-12-one/review-run.json"
target.write_bytes(target.read_bytes() + b" ")
out, err = __import__("io").StringIO(), __import__("io").StringIO()
code = rg.receipt_import.run(["import","--store",str(tmp / "receipts"),
    "--pr","https://github.com/example/toolkit/pull/12"],
    records=records, gh=gh, store_check=check, out=out, err=err)
assert code == 2 and err.getvalue().startswith("import_index_digest_mismatch:"), "changed bytes must refuse at shipped digest comparison"
assert events() == before, "even an already-recorded receipt must pass the index check again"
''')


@pytest.mark.parametrize("route", ["cli", "migration"])
def test_import_routes_refuse_misfiled_receipt(tmp_path, route):
    apply_scenario(tmp_path, r'''
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from io import StringIO
from unittest.mock import patch

home = tmp / "home"
home.mkdir()
os.environ["HOME"] = str(home)
with store.open_ledger(str(db)) as lg:
    for number in (7, 8):
        item = f"pr-{number}"
        lg.append(kind="item.created", payload={"type":"ticket", "title":item},
                  item_id=item, idempotency_key=f"new:{item}")
        lg.append(kind="item.linked",
                  payload={"rel":"pr", "target":f"https://github.com/example/toolkit/pull/{number}"},
                  item_id=item, idempotency_key=f"link:{item}")

# A valid PR 7 pair precedes a clean PR 8 document filed under PR 7.
# The index number must match the document (8), not the directory (7),
# or the earlier import_index_identity_mismatch would mask the path check.
for number, lane, name in (
    (7, "claude-empirical", "pr-7-claude-r1"),
    (7, "sol", "pr-7-sol-r1"),
    (8, "sol", "pr-7-codex-r1"),
):
    doc = receipt(lane=lane)
    doc["pr"] = number
    data = canonical(doc)
    target = tmp / "receipts" / name / "review-run.json"
    target.parent.mkdir(parents=True)
    target.write_bytes(data)
    with (tmp / "receipts/review-run.index").open("a") as output:
        output.write(f'{migration.sha(data)}\t{name}/review-run.json\t{doc["reviewed_head"]}'
                     f'\t{lane}\t1\t{number}\t-\n')

path, snap, files = capture()
snap["pull_requests"] = [
    dict(repository="example/toolkit", pr=number,
         url=f"https://github.com/example/toolkit/pull/{number}",
         head="a"*40, body="", state="OPEN", merge_commit=None)
    for number in (7, 8)
]
snap.pop("snapshot_id")
snap["snapshot_id"] = migration.sha(canonical(snap))
path.write_bytes(canonical(snap))
# The migration route re-reads each captured pull request before it imports.
live = {f'repos/example/toolkit/pulls/{pr["pr"]}':
        dict(number=pr["pr"], html_url=pr["url"], head={"sha":pr["head"]}, body=pr["body"],
             state="open", merged=False, merge_commit_sha=None)
        for pr in snap["pull_requests"]}
migration.gh_api = live.__getitem__

class ImportGh(Gh):
    def run(self, args):
        result = super().run(args)
        if args[1] == "graphql":
            value = json.loads(result.stdout)
            number = int(next(arg.split("=", 1)[1] for arg in args if arg.startswith("number=")))
            value["data"]["repository"]["pullRequest"]["number"] = number
            return rg.gh.GhResult(0, canonical(value), b"")
        return result
gh = ImportGh()
before = events()
''' + (r'''
cli = importlib.import_module("review_gate.cli")
guard_file = tmp / "guard-patterns.json"
guard_file.write_bytes(canonical({"version":1, "patterns":list(review_records.toolkit_guard_patterns())}))
os.environ["LEDGER_DB"] = str(db)
out, err = StringIO(), StringIO()
# Exercise the real CLI dispatcher and argument grammar; only its existing
# dependency constructors admit the temporary store/plugin and offline GitHub.
with patch.object(cli.StoreCheck, "shipped", return_value=check), \
     patch.object(cli, "LedgerRecords", partial(rg.ledger_records.LedgerRecords, plugin_check=check)), \
     patch.object(cli, "GhTransport", return_value=gh), \
     redirect_stdout(out), redirect_stderr(err):
    code = cli.main(["import", "--store", str(tmp / "receipts"),
                     "--pr", "https://github.com/example/toolkit/pull/7",
                     "--guard-patterns", str(guard_file)])
assert (code, err.getvalue()) == (
    2, "import_path_identity_mismatch: path number differs from document\n"
), f"CLI must refuse import_path_identity_mismatch, got {code=}, {err.getvalue()=}, {out.getvalue()=}"
''' if route == "cli" else r'''
try:
    apply((path, snap, files))
except migration.Refusal as exc:
    assert str(exc) == "import_path_identity_mismatch: path number differs from document", \
        f"migration must refuse import_path_identity_mismatch, got {exc}"
else:
    raise AssertionError("migration must refuse import_path_identity_mismatch, but imported the misfiled store")
''') + r'''
assert events() == before, "misfiled store must not write any events for PR 7 or PR 8"
assert not events("review.receipt") and not events("doc.attached"), \
    "neither the clean PR 7 pair nor the misfiled PR 8 receipt may be published"
''')


@pytest.mark.parametrize("proved", [False, True])
def test_apply_projection_accounts_for_lost_index_bytes(tmp_path, proved):
    apply_scenario(tmp_path, f'''
put(receipt(), "one")
index = tmp / "receipts/review-run.index"
current = index.read_bytes()
lost = ("d"*64 + current.decode()[64:]).encode()
index.write_bytes(lost + current)
evidence = []
if {proved!r}:
    scope = migration.legacy.empty_scope()
    scope.update(head="a"*40, lane="sol", round=1)
    entry = dict(source_locator=str(index)+":1", source_sha256=migration.sha(lost),
                 scope=scope, state="superseded", reason="verified obsolete index entry",
                 evidence_refs=[str(tmp / "history.json")])
    outcome = {{k:v for k,v in entry.items() if k != "evidence_refs"}}
    outcome.update(schema_version=1, kind="migration_scope_outcome")
    Path(entry["evidence_refs"][0]).write_bytes(canonical(outcome))
    evidence.append(entry)
plan = capture(projection=True, scope_evidence=evidence)
if {proved!r}:
    apply(plan)
    assert sorted(r["disposition"] for r in rows(plan)) == ["history","imported"], "every omitted entry needs positive history evidence"
    assert events("review.receipt")[0].payload["doc_sha256"] == migration.sha((tmp / "receipts/pr-12-one/review-run.json").read_bytes())
else:
    try:
        apply(plan)
    except migration.Refusal as exc:
        assert str(exc).startswith("migration_projection_unproven:"), "lost bytes cannot silently become history"
    else:
        raise AssertionError("unexplained lost bytes must refuse")
    assert not events("review.receipt")
''')


def test_apply_concurrent_writers_and_live_reconciliation(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "one")
plan = capture()
pids = []
for _ in range(2):
    pid = os.fork()
    if pid == 0:
        try:
            apply(plan)
        except BaseException:
            __import__("traceback").print_exc()
            os._exit(1)
        os._exit(0)
    pids.append(pid)
assert all(os.waitpid(pid,0)[1] == 0 for pid in pids), "concurrent apply must serialize without duplicate events"
assert len(events("review.receipt")) == 1
expected = rows(plan)
actual, asks = materialize.reconcile(plan[0],plan[1],plan[2], records=records, store_check=check)
assert actual == expected, "verification must read live event/document evidence"
with store.open_ledger(str(db), create=False) as lg:
    # Corrupt an inline document, not the census: derived progress must not prove it.
    event = lg.events(kind="doc.attached")[0]
    payload = dict(event.payload, content_b64=base64.b64encode(b"altered").decode())
    lg._conn.execute("DROP TRIGGER events_no_update")
    lg._conn.execute("UPDATE events SET payload = ? WHERE id = ?", (json.dumps(payload),event.id))
try:
    materialize.reconcile(plan[0],plan[1],plan[2], records=records, store_check=check)
except (migration.Refusal, rg.refusal.Refusal):
    pass
else:
    raise AssertionError("a census marker is not proof of the live document")
''')


@pytest.mark.parametrize("stop", [1, 2, 3])
def test_apply_hardening_transaction_restart(tmp_path, stop):
    apply_scenario(tmp_path, f'''
doc = receipt()
doc["findings"] = [{{"file":"a.py","line":2,"description":"guard target","cell":"harden",
                    "reach":"lane","breaks":"avail","evidence":"probed","cell_reason":None}}]
doc["cells"]["harden"] = 1
put(doc, "one")
plan = capture("Hardening: a.py:2 — T2")
original = store.Ledger.append
calls = []
def interrupted(self, **kwargs):
    event = original(self, **kwargs)
    if kwargs.get("harness") == "review-migration":
        calls.append(event)
        if len(calls) == {stop}:
            raise RuntimeError("interrupted hardening transaction")
    return event
store.Ledger.append = interrupted
try:
    apply(plan)
except RuntimeError:
    pass
else:
    raise AssertionError("interruption must abort hardening")
assert not [e for e in events("item.created") if ":harden:" in e.payload.get("source","")], "hardening transaction must roll back every intermediate step"
store.Ledger.append = original
apply(plan)
assert all(r["disposition"] == "imported" for r in rows(plan))
''')


def test_apply_carried_hardening_uses_origin(tmp_path):
    apply_scenario(tmp_path, '''
doc = receipt(head="c"*40)
finding = {"file":"a.py","line":2,"description":"guard target","cell":"harden",
           "reach":"lane","breaks":"avail","evidence":"probed","cell_reason":None}
doc["findings"] = [finding]
doc["cells"]["harden"] = 1
prior = put(doc, "old")
origin = rg.receipt_document.finding_id(finding)
root = "a.py:2@" + migration.sha(finding["description"].encode())[:16]
carried = dict(finding, file="moved.py", line=9, residual_root=root)
second = receipt(round=2)
second.update(prior_receipt={"sha256":prior}, hardened_carried=[carried])
put(second, "new")
put(receipt(lane="claude-empirical"), "other")
plan = capture("Hardening: moved.py:9 — T2")
apply(plan)
children = [e for e in events("item.created") if ":harden:" in e.payload.get("source","")]
assert len(children) == 1 and children[0].payload["source"] == "pr-item:harden:" + origin, "moved carried findings must use the canonical origin"
subject = rg.records.Subject("https://github.com/example/toolkit/pull/12","example/toolkit",12,"a"*40,"","f"*64,("pr-item",))
assert records.hardening(subject,"pr-item")[1]
''')


@pytest.mark.parametrize("value", ["yes", 1, None, [], {}])
def test_projection_election_grammar_refuses_near_misses(tmp_path, value):
    path = snapshot(tmp_path)
    payload = json.loads(path.read_bytes())
    payload["manifest"]["projection_stores"] = value
    path = save_snapshot(tmp_path, payload)
    result = run("census", "--snapshot", path)
    assert result.returncode == 2 and "migration_snapshot_invalid" in result.stderr, \
        "projection selection accepts only a JSON boolean, never truthy near misses"


def test_apply_hardening_wrong_parent_conflicts(tmp_path):
    apply_scenario(tmp_path, '''
doc = receipt()
finding = {"file":"a.py","line":2,"description":"guard target","cell":"harden",
           "reach":"lane","breaks":"avail","evidence":"probed","cell_reason":None}
doc["findings"] = [finding]
doc["cells"]["harden"] = 1
put(doc, "one")
source = "pr-item:harden:" + rg.receipt_document.finding_id(finding)
with store.open_ledger(str(db), create=False) as lg:
    lg.append(kind="item.created",payload={"type":"ticket","title":"other","source":source},
              item_id="other-child",idempotency_key="other-child")
    lg.append(kind="item.linked",payload={"rel":"child-of","target":"T2"},item_id="other-child",
              idempotency_key="other-parent")
plan = capture("Hardening: a.py:2 — T2")
try:
    apply(plan)
except migration.Refusal as exc:
    assert str(exc).startswith("migration_followup_conflict:"), "matching source alone cannot adopt a child from another parent"
else:
    raise AssertionError("wrong-parent sourced child must refuse")
''')


def test_receipt_readback_requires_same_slot(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "one")
plan = capture()
apply(plan)
row = rows(plan)[0]
row["scope"]["round"] += 1
try:
    materialize.receipt_readback(rg,records,row)
except migration.Refusal as exc:
    assert str(exc).startswith("migration_readback_mismatch:"), "digest alone is not the receipt slot"
else:
    raise AssertionError("read-back must match both slot and digest")
''')


@pytest.mark.parametrize("args", [("Apply",), ("apply", "--snap", "missing"), ("apply", "--snapshot", "missing", "extra")])
def test_apply_argument_near_misses(args):
    result = run(*args)
    assert result.returncode == 2 and result.stderr.startswith("migration_argument_invalid:"), \
        "apply grammar is exact: lowercase verb, unabbreviated --snapshot, no positional extras"


@pytest.mark.parametrize("damage", ["unknown_field", "duplicate_id", "wrong_snapshot"])
def test_apply_outcome_grammar_refuses_derived_near_misses(tmp_path, damage):
    apply_scenario(tmp_path, f'''
put(receipt(), "one")
plan = capture()
apply(plan)
path = plan[0].parent / "outcomes.json"
outcome = json.loads(path.read_bytes())
if {damage!r} == "unknown_field":
    outcome["approved"] = True
elif {damage!r} == "duplicate_id":
    outcome["imported"] *= 2
else:
    outcome["snapshot_id"] = "d"*64
path.write_bytes(canonical(outcome))
try:
    materialize.reconcile(plan[0],plan[1],plan[2], records=records, store_check=check)
except migration.Refusal as exc:
    assert str(exc).startswith("migration_snapshot_invalid:"), "outcomes accepts only its exact versioned grammar"
else:
    raise AssertionError("malformed progress must refuse")
''')


def test_apply_verify_cli_reads_back_materialized_census(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "one")
plan = capture()
apply(plan)
reconcile = materialize.reconcile
materialize.reconcile = lambda path,snap,files: reconcile(path,snap,files,records=records,store_check=check)
assert migration.main(["verify","--snapshot",str(plan[0])]) == 0, "verify must accept materialized, read-back census rows"
assert migration.main(["census","--snapshot",str(plan[0])]) == 0, "census must preserve materialized outcomes"
''')


def test_hardening_origin_missing_receipt_document_refuses(tmp_path):
    apply_scenario(tmp_path, '''
doc = receipt()
doc["findings"] = [{"file":"a.py","line":2,"description":"guard target","cell":"harden",
                    "reach":"lane","breaks":"avail","evidence":"probed","cell_reason":None}]
doc["cells"]["harden"] = 1
put(doc, "one")
plan = capture("Hardening: a.py:2 — T2")
row = next(r for r in migration.census(plan[1], plan[2])[0] if r["kind"] == "hardening_line")
data = canonical(doc)
derived = rg.receipt_document.derive_document(data, guard_patterns=records.guard_patterns)
fields = rg.receipt_writer.prepare_receipt(derived, data, [], base=doc["base"], guard_patterns=records.guard_patterns)
receipts = rg.ledger_runtime.ledger_module("receipts")
with store.open_ledger(str(db), create=False) as lg:
    lg._append_receipt_event(receipts._RECEIPT_WRITER_CAPABILITY, kind="review.receipt",
        payload=dict(fields, doc_sha256=migration.sha(data)), item_id="pr-item",
        idempotency_key="orphan-receipt", harness="review-gate")
assert len(events("review.receipt")) == 1 and events("doc.attached") == []
# Isolate this document lookup from LedgerRecords' separate document guard.
records._events = lambda lg, subject, item, **kwargs: lg.events(item_id=item, kind="review.receipt")
before = events()
with records._open() as lg:
    try:
        materialize.hardening_origin(rg, records, lg, row, "pr-item")
    except migration.Refusal as exc:
        assert str(exc) == "migration_readback_mismatch: " + row["artifact_id"], "missing document must refuse by name, never leak StopIteration"
    else:
        raise AssertionError("missing document must refuse migration_readback_mismatch")
assert row["disposition"] == "pending"
assert events() == before, "missing document must not create a follow-up or mark the row imported"
''')


def test_apply_refused_receipt_prevents_completion(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "valid")
invalid = receipt(lane="claude-empirical")
invalid["pr_repo"] = "invalid-repository"
put(invalid, "invalid")
plan = capture()
try:
    apply(plan)
except migration.Refusal as exc:
    assert str(exc) == "migration_repository_unresolved: " + str(tmp / "receipts/pr-12-invalid/review-run.json"), "a refused receipt must block apply completion"
else:
    raise AssertionError("a refused receipt must block apply completion")
actual = rows(plan)
bad = next(r for r in actual if r["source_locator"].endswith("/pr-12-invalid/review-run.json"))
good = next(r for r in actual if r["source_locator"].endswith("/pr-12-valid/review-run.json"))
assert (bad["disposition"], bad["reason"]) == ("refused", "migration_repository_unresolved")
assert good["disposition"] == "imported"
assert json.loads((plan[0].parent / "outcomes.json").read_bytes())["imported"] == [good["artifact_id"]]
assert not all(r["disposition"] == "imported" for r in actual), "partial import is not migration completion"
assert len(events("review.receipt")) == len(events("doc.attached")) == 1
''')


def test_apply_outcomes_cannot_import_refused_census_row(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "one")
data = (tmp / "receipts/pr-12-one/review-run.json").read_bytes()
rg.receipt_writer.write_receipt(data, records=records, store_check=check)
index = tmp / "receipts/review-run.index"
index.write_text(index.read_text().replace("\\tsol\\t1\\t", "\\tsol\\t2\\t"))
plan = capture()
expected, asks = migration.census(plan[1], plan[2])
assert len(expected) == 1
row = expected[0]
assert (row["disposition"], row["reason"]) == ("refused", "import_index_identity_mismatch")
# The ledger has a matching slot and digest: only the census-disposition guard rejects this progress.
materialize.receipt_readback(rg, records, row)
(plan[0].parent / "census.json").write_bytes(canonical(expected))
(plan[0].parent / "outcomes.json").write_bytes(canonical(dict(
    schema_version=1, snapshot_id=plan[1]["snapshot_id"], imported=[row["artifact_id"]])))
reconcile = materialize.reconcile
materialize.reconcile = lambda path,snap,files: reconcile(path,snap,files,records=records,store_check=check)
import contextlib, io
error = io.StringIO()
before = events()
with contextlib.redirect_stderr(error):
    code = migration.main(["census", "--snapshot", str(plan[0])])
assert code == 2 and error.getvalue() == "migration_readback_mismatch: " + row["artifact_id"] + "\\n", "outcomes cannot turn a refused census row into an imported receipt"
assert rows(plan) == expected, "refused census must never be published as imported"
assert events() == before
''')


@pytest.mark.parametrize("cell", ["block", "nit"])
def test_apply_hardening_rejects_nonharden_finding(tmp_path, cell):
    apply_scenario(tmp_path, f'''
cell = {cell!r}
doc = receipt()
doc["findings"] = [{{"file":"a.py","line":2,"description":"guard target","cell":cell,
                    "reach":"lane","breaks":"gate" if cell == "block" else "docs",
                    "evidence":"probed","cell_reason":None}}]
doc["cells"][cell] = 1
doc["open_bugs"] = int(cell == "block")
doc["verdict"] = "changes_requested" if cell == "block" else "approved"
put(doc, "one")
plan = capture("Hardening: a.py:2 — T2")
try:
    apply(plan)
except migration.Refusal as exc:
    assert str(exc) == "migration_followup_unresolved: https://github.com/example/toolkit/pull/12#body:1", "block and nit findings cannot become hardening follow-ups"
else:
    raise AssertionError("non-harden finding must refuse migration_followup_unresolved")
row = next(r for r in rows(plan) if r["kind"] == "hardening_line")
assert row["disposition"] == "pending", "unresolved hardening must not be marked imported"
assert row["artifact_id"] not in json.loads((plan[0].parent / "outcomes.json").read_bytes())["imported"]
assert not [e for e in events("item.created") if ":harden:" in e.payload.get("source", "")], "non-harden finding must not create a child"
''')


def test_apply_new_artifact_after_capture_refuses_before_write(tmp_path):
    apply_scenario(tmp_path, '''
put(receipt(), "one")
plan = capture()
new_store = tmp / "receipts/new-store"
new_store.mkdir()
(new_store / "review-run.index").write_bytes(b"")
before = events()
try:
    apply(plan)
except migration.Refusal as exc:
    assert str(exc) == "migration_source_changed: new migration artifacts", "newly discovered artifacts invalidate capture before any write"
else:
    raise AssertionError("new artifact must refuse migration_source_changed")
assert events() == before, "new artifact must refuse before ledger writes"
assert not any((plan[0].parent / name).exists() for name in ("census.json", "outcomes.json", "owner-asks.json")), "new artifact must refuse before publishing progress"
''')
