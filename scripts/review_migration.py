#!/usr/bin/env python3
"""Legacy review migration inventory and index-verified materialization.

Version 1 manifest (all keys required; unknown keys, including nested keys,
refused): {schema_version:1, roots:[absolute-directory], repositories:[owner/repo],
scope_evidence:[{source_locator, source_sha256, scope, state, reason,
evidence_refs:[absolute-file]}], drain_evidence:[{repository, pr, head,
merge_commit, evidence_refs:[absolute-file]}]}. Scope evidence is director-supplied
inventory evidence, NOT an election. state is live/closed/superseded; evidence
files are captured byte-for-byte. It must bind the exact extracted scope and
source digest. No evidence is inferred from age, names or approval verdicts.
Optional manifest key previous_snapshots:[absolute-snapshot-file] retains older
source artifacts. A scope outcome file has exactly schema_version:1,
kind:\"migration_scope_outcome\", source_locator, source_sha256, scope, state,
reason; these last five fields must equal its manifest evidence entry.
Scope always carries head (40 hex or null), lane (sol/codex/claude-empirical or
null), round (positive integer or null), finding_ids (exact string identities),
design_scope_sha256 and prior_receipt_sha256 (64 hex or null); legacy locator
path/line, hardening ticket and original reason are retained when applicable.

Snapshot v1: {schema_version, snapshot_id, manifest, files:[{locator, sha256,
bytes_b64}], pull_requests:[{repository, pr, url, head, body, state,
merge_commit}], errors:[{reason, locator}]}. Its ID hashes canonical JSON with
snapshot_id omitted. File digests hash exact bytes. No timestamps are added.

Capture reads GitHub through `gh api` GET only; census/verify use captured scope.
Apply rechecks source bytes and live PR records before writes. Optional manifest
boolean projection_stores (default false) selects owner-elected verified projection.
Apply's mutable census/outcomes progress is serialized by the admitted snapshot
directory lock and atomically replaced; reruns re-read receipt events/documents.
Census/verify reconcile applied outcomes against the live ledger, never trust
progress as proof. Other capture outputs remain immutable. Changed inputs need a
new capture. No verb grants authority, edits a PR, merges, or marks a drain.
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

import review_migration_legacy as legacy

SCHEMA = 1
MANIFEST_KEYS = {"schema_version", "roots", "repositories", "scope_evidence", "drain_evidence"}
SNAPSHOT_KEYS = {"schema_version", "snapshot_id", "manifest", "files", "pull_requests", "errors"}
PR_KEYS = {"repository", "pr", "url", "head", "body", "state", "merge_commit"}
SCOPE_KEYS = {"head", "lane", "round", "finding_ids", "design_scope_sha256", "prior_receipt_sha256"}
# Deliberately do not enter lane worktrees, test fixtures or copied handbacks.
EXCLUDED = {".git", "__pycache__", ".pytest_cache", "fixtures", "tests", "worktree", "worktrees",
            "handback", "hand-back", "handbacks", "hand-back-copies"}


class Refusal(ValueError):
    pass


def refuse(reason, detail):
    raise Refusal(f"{reason}: {detail}")


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def object_keys(value, keys, reason="migration_snapshot_invalid"):
    if not isinstance(value, dict) or set(value) != keys:
        refuse(reason, f"expected keys {sorted(keys)}")


def no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            refuse("migration_snapshot_invalid", f"duplicate key {key}")
        obj[key] = value
    return obj


def decode_json(data):
    try:
        return json.loads(data, object_pairs_hook=no_duplicates,
                          parse_constant=lambda s: refuse("migration_snapshot_invalid", s))
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, Refusal):
            raise
        refuse("migration_snapshot_invalid", str(exc))


def repo_ok(value):
    return isinstance(value, str) and legacy.REPOSITORY.fullmatch(value) is not None


def hex_ok(value, pattern=legacy.SHA256):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def path_ok(value):
    return isinstance(value, str) and Path(value).is_absolute() and "\x00" not in value


def scope_ok(scope):
    if not isinstance(scope, dict) or not SCOPE_KEYS <= set(scope) or set(scope) - SCOPE_KEYS - {"path", "line", "ticket", "reason"}:
        return False
    return (all(scope[k] is None or hex_ok(scope[k], legacy.SHA1 if k == "head" else legacy.SHA256)
                for k in ("head", "design_scope_sha256", "prior_receipt_sha256"))
            and (scope["round"] is None or legacy.positive(scope["round"]))
            and (scope["lane"] is None or scope["lane"] in ("sol", "codex", "claude-empirical"))
            and isinstance(scope["finding_ids"], list)
            and all(isinstance(x, str) and x for x in scope["finding_ids"])
            and ("path" not in scope or legacy.relative(scope["path"]))
            and ("line" not in scope or legacy.positive(scope["line"]))
            and all(isinstance(scope[k], str) and scope[k] for k in ("ticket", "reason") if k in scope))


def validate_manifest(manifest):
    optional = {k for k in ("previous_snapshots", "projection_stores") if isinstance(manifest, dict) and k in manifest}
    object_keys(manifest, MANIFEST_KEYS | optional)
    if "projection_stores" in optional and type(manifest["projection_stores"]) is not bool:
        refuse("migration_snapshot_invalid", "projection_stores must be boolean")
    if "previous_snapshots" in optional and (not isinstance(manifest["previous_snapshots"], list)
                     or not all(path_ok(p) for p in manifest["previous_snapshots"])):
        refuse("migration_snapshot_invalid", "previous snapshot paths")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != SCHEMA:
        refuse("migration_snapshot_invalid", "manifest version")
    for name in ("roots", "repositories", "scope_evidence", "drain_evidence"):
        if not isinstance(manifest[name], list):
            refuse("migration_snapshot_invalid", name)
    if not all(path_ok(x) for x in manifest["roots"]) or not all(repo_ok(x) for x in manifest["repositories"]):
        refuse("migration_snapshot_invalid", "root/repository grammar")
    if len(set(manifest["roots"])) != len(manifest["roots"]) or len(set(manifest["repositories"])) != len(manifest["repositories"]):
        refuse("migration_snapshot_invalid", "duplicate roots/repositories")
    for entry in manifest["scope_evidence"]:
        object_keys(entry, {"source_locator", "source_sha256", "scope", "state", "reason", "evidence_refs"})
        if (not isinstance(entry["source_locator"], str) or not entry["source_locator"]
                or not hex_ok(entry["source_sha256"]) or not scope_ok(entry["scope"])
                or entry["state"] not in ("live", "closed", "superseded")
                or not isinstance(entry["reason"], str) or not entry["reason"].strip()):
            refuse("migration_snapshot_invalid", "scope evidence grammar")
        evidence_paths(entry)
    for entry in manifest["drain_evidence"]:
        object_keys(entry, {"repository", "pr", "head", "merge_commit", "evidence_refs"})
        if (not repo_ok(entry["repository"]) or not legacy.positive(entry["pr"])
                or not hex_ok(entry["head"], legacy.SHA1) or not hex_ok(entry["merge_commit"], legacy.SHA1)):
            refuse("migration_snapshot_invalid", "drain evidence grammar")
        evidence_paths(entry)


def evidence_paths(entry):
    refs = entry["evidence_refs"]
    if not isinstance(refs, list) or not refs or not all(path_ok(x) for x in refs):
        refuse("migration_snapshot_invalid", "evidence_refs must name captured absolute files")


def read_source(path):
    """Never follow symlinks, including intermediate components, or block on a FIFO."""
    path = Path(path)
    for ancestor in (path, *path.parents[:-1]):
        if ancestor.is_symlink():
            refuse("migration_source_unreadable", f"symlink: {ancestor}")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode):
                refuse("migration_source_unreadable", f"not regular: {path}")
            data = source.read()
            after = os.fstat(source.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                refuse("migration_source_changed", str(path))
            return data
    except OSError as exc:
        refuse("migration_source_unreadable", f"{path}: {exc}")


def publish(path, data):
    """Exclusive atomic publication; existing bytes are never replaced."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".migration-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if read_source(path) != data:
                refuse("migration_source_changed", f"output exists with different bytes: {path}")
    finally:
        os.unlink(temporary)


def excluded(path):
    return path.name in EXCLUDED or path.name.startswith("pytest-") or path.name.startswith("test_")


def discover(roots):
    paths = set()
    for raw in roots:
        root = Path(raw)
        if excluded(root) or root.is_symlink() or not root.is_dir():
            refuse("migration_argument_invalid", f"not a scratch root: {root}")
        def walk_error(exc):
            refuse("migration_source_unreadable", str(exc))
        for directory, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
            here = Path(directory)
            if ".git" in dirs or ".git" in files:
                dirs[:] = []
                continue
            for name in list(dirs):
                child = here / name
                if excluded(child):
                    dirs.remove(name)
                elif child.is_symlink():
                    refuse("migration_inventory_incomplete", f"symlinked scratch directory: {child}")
            for name in files:
                path = here / name
                if (name in ("review-run.index", "review-grant.index") or name.endswith(".grant")
                        or (here.name == "divergence" and "waiver" in name)
                        or (here.name == "dispatch" and name.endswith(".design"))):
                    paths.add(str(path))
    return paths


def index_entries(data, *, grants=False):
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return [(1, None, "import_index_invalid")]
    result = []
    for number, line in enumerate(text.splitlines(), 1):
        parts = line.split("\t")
        common = (len(parts) == 7 and hex_ok(parts[0]) and legacy.relative(parts[1])
                  and parts[3] in ("sol", "codex", "claude-empirical")
                  and parts[4].isascii() and parts[4].isdigit() and not parts[4].startswith("0"))
        if grants:
            valid = (common and legacy.ROW.fullmatch(parts[2]) is not None and hex_ok(parts[5])
                     and re.fullmatch(r"director-[0-9]+", parts[6]) is not None)
        else:
            valid = (common and hex_ok(parts[2], legacy.SHA1)
                     and (parts[5] == "-" or (parts[5].isascii() and parts[5].isdigit() and not parts[5].startswith("0")))
                     and (parts[6] == "-" or hex_ok(parts[6])))
        result.append((number, parts if valid else None, None if valid else "import_index_invalid"))
    return result


def gh_api(endpoint):
    result = subprocess.run(["gh", "api", "--method", "GET", endpoint], capture_output=True, text=True)
    if result.returncode:
        refuse("migration_inventory_incomplete", result.stderr.strip() or endpoint)
    return decode_json(result.stdout)


def normalize_pr(repo, doc):
    try:
        number = doc["number"]
        url = doc["html_url"]
        state = doc["state"]
        head = doc["head"]["sha"]
        merged = doc.get("merged_at") is not None or doc.get("merged") is True
        body = doc["body"] if doc["body"] is not None else ""
        commit = doc.get("merge_commit_sha") if merged else None
        value = {"repository": repo, "pr": number, "url": url, "head": head, "body": body,
                 "state": "MERGED" if merged else state.upper(), "merge_commit": commit}
        validate_pr(value)
        return value
    except (KeyError, TypeError, AttributeError):
        refuse("migration_inventory_incomplete", f"invalid GitHub pull request in {repo}")


def validate_pr(pr):
    object_keys(pr, PR_KEYS)
    if (not repo_ok(pr["repository"]) or not legacy.positive(pr["pr"])
            or pr["url"] != f'https://github.com/{pr["repository"]}/pull/{pr["pr"]}'
            or not hex_ok(pr["head"], legacy.SHA1) or not isinstance(pr["body"], str)
            or pr["state"] not in ("OPEN", "CLOSED", "MERGED")
            or (pr["state"] == "MERGED" and not hex_ok(pr["merge_commit"], legacy.SHA1))
            or (pr["state"] != "MERGED" and pr["merge_commit"] is not None)):
        refuse("migration_snapshot_invalid", "pull request grammar")


def capture(manifest_path, out):
    manifest_data = read_source(manifest_path)
    manifest = decode_json(manifest_data)
    validate_manifest(manifest)
    roots = manifest["roots"]
    destination = Path(out).resolve()
    for root in roots:
        resolved = Path(root).resolve()
        if destination == resolved or resolved in destination.parents or destination in resolved.parents:
            refuse("migration_argument_invalid", "output overlaps an input root")
    initial = discover(roots)
    paths = set(initial)
    for entry in manifest["scope_evidence"] + manifest["drain_evidence"]:
        paths.update(entry["evidence_refs"])
    files = {}
    errors = []
    repositories = set(manifest["repositories"])
    targets = set()
    for path in manifest.get("previous_snapshots", []):
        data = read_source(path)
        previous, _ = decode_snapshot(data)
        files[path] = data
        for pr in previous["pull_requests"]:
            repositories.add(pr["repository"])
            targets.add((pr["repository"], pr["pr"]))
        prior_rows, _ = census(*decode_snapshot(data))
        for row in prior_rows:
            if repo_ok(row["repository"]):
                repositories.add(row["repository"])
                if legacy.positive(row["pr"]):
                    targets.add((row["repository"], row["pr"]))
    while paths - files.keys():
        for path in sorted(paths - files.keys()):
            try:
                data = read_source(path)
            except Refusal as exc:
                errors.append({"reason": str(exc).split(":", 1)[0], "locator": path})
                files[path] = None
                continue
            files[path] = data
            if Path(path).name in ("review-run.index", "review-grant.index"):
                for _, parts, _ in index_entries(data, grants=Path(path).name == "review-grant.index"):
                    if parts:
                        paths.add(str(Path(path).parent / parts[1]))
            if Path(path).name == "review-run.json":
                try:
                    doc = decode_json(data)
                    repo = doc.get("pr_repo")
                    if repo_ok(repo):
                        repositories.add(repo)
                        if legacy.positive(doc.get("pr")):
                            targets.add((repo, doc["pr"]))
                except (Refusal, AttributeError):
                    pass  # The census retains invalid indexed bytes as a refused row.
            if Path(path).suffix in (".grant", ".design") or Path(path).parent.name == "divergence":
                try:
                    artifact = legacy.file_artifact(path, data.decode("utf-8"))
                except UnicodeError:
                    artifact = None
                if artifact:
                    repo = artifact["repository"]
                    if repo_ok(repo):
                        repositories.add(repo)
                        if legacy.positive(artifact["pr"]):
                            targets.add((repo, artifact["pr"]))
    prs = {}
    for repo in sorted(repositories):
        page = 1
        while True:
            docs = gh_api(f"repos/{repo}/pulls?state=open&per_page=100&page={page}")
            if not isinstance(docs, list) or len(docs) > 100:
                refuse("migration_inventory_incomplete", f"pagination: {repo}")
            for doc in docs:
                pr = normalize_pr(repo, doc)
                key = (repo, pr["pr"])
                if key in prs or pr["state"] != "OPEN":
                    refuse("migration_inventory_incomplete", f"duplicate/nonopen pagination: {key}")
                prs[key] = pr
            if len(docs) < 100:
                break
            page += 1
        for target in sorted(targets):
            if target[0] == repo and target not in prs:
                pr = normalize_pr(repo, gh_api(f"repos/{repo}/pulls/{target[1]}"))
                if pr["pr"] != target[1]:
                    refuse("migration_inventory_incomplete", "PR lookup identity")
                prs[target] = pr
    if discover(roots) != initial or read_source(manifest_path) != manifest_data:
        refuse("migration_source_changed", "manifest or discovery changed during capture")
    for path, data in files.items():
        if data is not None and read_source(path) != data:
            refuse("migration_source_changed", path)
    payload = {"schema_version": SCHEMA, "manifest": manifest,
               "files": [{"locator": path, "sha256": sha(data), "bytes_b64": base64.b64encode(data).decode()}
                         for path, data in sorted(files.items()) if data is not None],
               "pull_requests": [prs[k] for k in sorted(prs)], "errors": sorted(errors, key=canonical)}
    payload["snapshot_id"] = sha(canonical(payload))
    publish(destination / "snapshot.json", canonical(payload))
    return payload


def load_snapshot(path):
    return decode_snapshot(read_source(path))


def decode_snapshot(data):
    snapshot = decode_json(data)
    object_keys(snapshot, SNAPSHOT_KEYS)
    if type(snapshot["schema_version"]) is not int or snapshot["schema_version"] != SCHEMA:
        refuse("migration_snapshot_invalid", "snapshot version")
    validate_manifest(snapshot["manifest"])
    if not hex_ok(snapshot["snapshot_id"]) or snapshot["snapshot_id"] != sha(canonical({k: v for k, v in snapshot.items() if k != "snapshot_id"})):
        refuse("migration_snapshot_invalid", "snapshot digest")
    if not all(isinstance(snapshot[k], list) for k in ("files", "pull_requests", "errors")):
        refuse("migration_snapshot_invalid", "snapshot lists")
    files = {}
    for entry in snapshot["files"]:
        object_keys(entry, {"locator", "sha256", "bytes_b64"})
        try:
            data = base64.b64decode(entry["bytes_b64"], validate=True)
        except (ValueError, TypeError):
            refuse("migration_snapshot_invalid", "file bytes")
        if not path_ok(entry["locator"]) or entry["locator"] in files or sha(data) != entry["sha256"]:
            refuse("migration_snapshot_invalid", "file identity/digest")
        files[entry["locator"]] = data
    seen = set()
    for pr in snapshot["pull_requests"]:
        validate_pr(pr)
        key = (pr["repository"], pr["pr"])
        if key in seen:
            refuse("migration_snapshot_invalid", "duplicate pull request")
        seen.add(key)
    for entry in snapshot["errors"]:
        object_keys(entry, {"reason", "locator"})
        if entry["reason"] not in ("migration_source_unreadable", "migration_source_changed") or not path_ok(entry["locator"]):
            refuse("migration_snapshot_invalid", "capture error grammar")
    return snapshot, files


def document(data):
    try:
        value = decode_json(data)
        return value if isinstance(value, dict) else {}
    except Refusal:
        return {}


def receipt_identity(doc):
    repo, pr, row = doc.get("pr_repo"), doc.get("pr"), doc.get("design_row")
    if not repo_ok(repo):
        return repo, pr, row, "migration_repository_unresolved"
    if pr is None:
        if not isinstance(row, str) or not legacy.ROW.fullmatch(row):
            return repo, pr, row, "migration_scope_unresolved"
    elif not legacy.positive(pr):
        return repo, pr, row, "migration_artifact_invalid"
    return repo, pr, row, None


def classify_scope(artifact, pr, snapshot, files):
    """Exact scope binding; absent closure proof is never history."""
    matches = [e for e in snapshot["manifest"]["scope_evidence"]
               if e["source_locator"] == artifact["source_locator"] and e["source_sha256"] == artifact["source_sha256"]]
    if len(matches) > 1:
        return "refused", "migration_scope_conflict", []
    if matches:
        evidence = matches[0]
        if evidence["scope"] != artifact["scope"]:
            return "refused", "migration_scope_conflict", []
        refs = evidence["evidence_refs"]
        expected = {k: evidence[k] for k in ("source_locator", "source_sha256", "scope", "state", "reason")}
        expected.update(schema_version=SCHEMA, kind="migration_scope_outcome")
        if not refs or not all(ref in files and document(files[ref]) == expected for ref in refs):
            return "refused", "migration_history_unproven", refs
        if evidence["state"] in ("closed", "superseded"):
            return "history", evidence["reason"], refs
        return "asked", evidence["reason"], refs
    if pr and pr["state"] in ("CLOSED", "MERGED") and artifact["kind"] in ("body_grant_line", "waiver_line"):
        return "history", "captured GitHub target is closed", [pr["url"]]
    if pr and pr["state"] == "OPEN" and artifact["kind"] == "body_grant_line":
        return "asked", "covered counted round remains available on the open pull request", [pr["url"]]
    if pr and pr["state"] == "OPEN" and artifact["kind"] == "waiver_line" and artifact.get("live_scope_proven"):
        return "asked", "matched finding roots remain in the captured review scope", [pr["url"]]
    return "refused", "migration_history_unproven", []


def drain_verified(drain, pr, files):
    """Director merge evidence plus the captured MERGED state and merge identity."""
    return bool(pr and pr["state"] == "MERGED" and pr["head"] == drain["head"]
                and pr["merge_commit"] == drain["merge_commit"]
                and all(ref in files and files[ref] for ref in drain["evidence_refs"]))


def disposition_of(artifact, pr, snapshot, files, problem):
    """The one disposition path for fresh and carried rows.

    problem is the artifact's intrinsic source problem, or None. Everything else
    comes from the current snapshot, so a carried row is judged on the same
    evidence as a fresh row. Returns (disposition, reason, refs, result_refs).
    """
    if not problem and artifact["pr"] is not None and not pr:
        problem = "migration_inventory_incomplete"
    refs = list(artifact["evidence_refs"])
    if problem:
        disposition, reason = "refused", problem
    elif artifact["kind"] in ("indexed_receipt", "hardening_line"):
        disposition, reason = "pending", "migration_incomplete"
    else:
        disposition, reason, evidence = classify_scope(artifact, pr, snapshot, files)
        refs.extend(evidence)
    result_refs = []
    for drain in snapshot["manifest"]["drain_evidence"]:
        if (drain["repository"], drain["pr"]) == (artifact["repository"], artifact["pr"]):
            result_refs.append("drain_candidate:" + sha(canonical(drain)))
            # A recorded candidate is deliberately never a terminal disposition.
            if not drain_verified(drain, pr, files):
                disposition, reason = "refused", "migration_drain_unverified"
    return disposition, reason, sorted(set(refs)), result_refs


def questions(row):
    scope = row["scope"]
    target = f'{row["repository"]}#{row["pr"]}'
    if row["kind"] == "waiver_line":
        ids = [f"grant:waiver:{target}:{finding}" for finding in scope["finding_ids"]]
    elif row["kind"] == "body_grant_line" and scope["round"]:
        ids = [f'grant:review-round:{target}:r{scope["round"]}']
    elif row["kind"] == "divergence_waiver_file" and scope["round"]:
        ids = [f'grant:divergence:{target}:r{scope["round"]}']
    elif row["subtype"] == "design_round" and scope["prior_receipt_sha256"]:
        ids = [f'grant:design-round:{row["repository"]}:{row["design_row"]}:{scope["lane"]}:r{scope["round"]}:'
               f'{scope["design_scope_sha256"]}:{scope["prior_receipt_sha256"]}']
    elif row["subtype"] in ("exception", "substitution"):
        ids = [f'grant:design-exception:{row["design_row"]}:{scope["design_scope_sha256"][:12]}']
    else:
        ids = []
    if not ids or row["disposition"] == "refused":
        return [{"question_id": f'migration-scope:{row["artifact_id"]}',
                 "prompt": f'Resolve exact legacy scope; no grant proposed: {row["reason"]}; {canonical(scope).decode().strip()}',
                 "options": ["scope resolved", "declined"]}]
    return [{"question_id": identity,
             "prompt": f'Grant only {identity}; legacy source: {row["verbatim"]}; binding: {canonical(scope).decode().strip()}',
             "options": ["granted", "declined"]} for identity in ids]


def census(snapshot, files):
    rows, asks, _ = _census(snapshot, files)
    return rows, asks


def _census(snapshot, files):
    """Keep intrinsic source failures separate from reevaluable scope outcomes."""
    prs = {(p["repository"], p["pr"]): p for p in snapshot["pull_requests"]}
    artifacts = []
    receipts = []
    for locator, data in sorted(files.items()):
        if Path(locator).name != "review-run.index":
            continue
        grouped = {}
        for line, parts, problem in index_entries(data):
            key = tuple(parts) if parts else ("invalid", line)
            if key in grouped:
                grouped[key]["evidence_refs"].append(f"{locator}:{line}")
                continue
            source = str(Path(locator).parent / parts[1]) if parts else locator
            raw = files.get(source, b"")
            doc = document(raw)
            repo, pr, row, identity_problem = receipt_identity(doc)
            scope = legacy.empty_scope()
            scope.update(head=doc.get("reviewed_head"), lane=doc.get("lane"), round=doc.get("round"),
                         design_scope_sha256=doc.get("design_scope_sha256"))
            if parts and source not in files:
                problem = "import_file_unreadable"
            elif parts and sha(raw) != parts[0]:
                problem = "migration_index_history_unresolved"
            elif parts and (doc.get("reviewed_head") != parts[2] or doc.get("lane") != parts[3]
                            or doc.get("round") != int(parts[4]) or str(doc.get("pr") or "-") != parts[5]
                            or (doc.get("reviewed_patch_sha256") or "-") != parts[6]):
                problem = "import_index_identity_mismatch"
            elif not scope_ok(scope):
                problem = "migration_artifact_invalid"
            artifact = {"repository": repo, "pr": pr, "design_row": row, "kind": "indexed_receipt", "subtype": "receipt",
                        "scope": scope, "source_locator": source, "verbatim": raw.decode("utf-8", errors="replace"),
                        "source_sha256": sha(raw), "evidence_refs": [f"{locator}:{line}"],
                        "problem": problem or identity_problem, "index_entry": parts}
            grouped[key] = artifact
            artifacts.append(artifact)
            if artifact["problem"] is None:
                receipts.append((source, doc, repo, pr, row))
    latest = {}
    for _, doc, repo, number, _ in receipts:
        key = (repo, number, doc["lane"])
        latest[key] = max(latest.get(key, 0), doc["round"])
    for pr in snapshot["pull_requests"]:
        for candidate in legacy.body_artifacts(pr["body"]):
            raw = candidate["verbatim"].encode()
            scope = candidate["scope"]
            scope["head"] = pr["head"]
            if candidate["kind"] == "waiver_line" and candidate["problem"] is None:
                # All exact roots named by matching findings, never the legacy PR-wide waiver.
                found = set()
                live = set()
                for _, doc, repo, number, _ in receipts:
                    if (repo, number) != (pr["repository"], pr["pr"]):
                        continue
                    for key in ("findings", "blocks_carried"):
                        entries = doc.get(key, [])
                        if not isinstance(entries, list):
                            continue
                        for finding in entries:
                            identity, places = legacy.finding_identity(finding)
                            if identity and (scope["path"], scope["line"]) in places:
                                found.add(identity)
                                if (doc["reviewed_head"] == pr["head"]
                                        and doc["round"] == latest[(repo, number, doc["lane"])]):
                                    live.add(identity)
                scope["finding_ids"] = sorted(found)
                candidate["live_scope_proven"] = bool(live) and live == found
                if not found:
                    candidate["problem"] = "migration_scope_unresolved"
            artifacts.append({**candidate, "repository": pr["repository"], "pr": pr["pr"], "design_row": None,
                              "source_locator": f'{pr["url"]}#body:{candidate["line"]}', "source_sha256": sha(raw),
                              "evidence_refs": [pr["url"]]})
    for locator, data in sorted(files.items()):
        path = Path(locator)
        if not (path.suffix in (".grant", ".design") or (path.parent.name == "divergence" and "waiver" in path.name)):
            continue
        try:
            candidate = legacy.file_artifact(locator, data.decode("utf-8"))
        except UnicodeError:
            candidate = {"kind": "design_pass_grant_file" if path.suffix in (".grant", ".design") else "divergence_waiver_file",
                         "subtype": "invalid", "repository": None, "pr": None, "design_row": None,
                         "scope": legacy.empty_scope(), "problem": "migration_artifact_invalid", "dependencies": []}
        if candidate is None:
            continue
        dependencies = candidate.pop("dependencies")
        evidence = []
        if candidate["design_row"]:
            matching = [(s, d, r) for s, d, r, p, row in receipts if row == candidate["design_row"] and p is None]
            identities = {r for _, _, r in matching}
            if len(identities) == 1:
                candidate["repository"] = identities.pop()
            elif len(identities) > 1:
                candidate["problem"] = "migration_scope_conflict"
            for dep in dependencies if candidate["problem"] is None else ():
                expected = str(path.parent.parent / dep)
                matches = [(s, d) for s, d, _ in matching if s == expected]
                if len(matches) != 1:
                    candidate["problem"] = "migration_scope_unresolved"
                    continue
                source, doc = matches[0]
                evidence.append(source)
                if candidate["subtype"] == "design_round" and sha(files[source]) != candidate["scope"]["prior_receipt_sha256"]:
                    candidate["problem"] = "migration_scope_conflict"
                if doc.get("design_scope_sha256") != candidate["scope"]["design_scope_sha256"]:
                    candidate["problem"] = "migration_scope_conflict"
            if path.suffix == ".grant":
                grant_index = str(path.parent.parent / "review-grant.index")
                entries = index_entries(files.get(grant_index, b""), grants=True)
                indexed = [(n, p) for n, p, error in entries if p and not error]
                matching_entries = [(n, p) for n, p in indexed if p[0] == sha(data) and p[1] == f"grants/{path.name}"]
                if not matching_entries:
                    candidate["problem"] = "migration_artifact_invalid"
                for n, p in matching_entries:
                    evidence.append(f"{grant_index}:{n}")
                    if (p[2], p[3], int(p[4]), p[5]) != (
                            candidate["design_row"], candidate["scope"]["lane"], candidate["scope"]["round"],
                            candidate["scope"]["prior_receipt_sha256"]):
                        candidate["problem"] = "migration_scope_conflict"
                evidence.append(grant_index)
        artifacts.append({**candidate, "source_locator": locator, "source_sha256": sha(data),
                          "verbatim": data.decode("utf-8", errors="replace"), "evidence_refs": evidence})
    # An append-only grant index can name bytes that were overwritten or never
    # published. Keep those entries independently; current files cannot repair them.
    for locator, data in sorted(files.items()):
        if Path(locator).name != "review-grant.index":
            continue
        seen = set()
        for line, parts, error in index_entries(data, grants=True):
            key = tuple(parts) if parts else ("invalid", line)
            if key in seen:
                continue
            seen.add(key)
            source = str(Path(locator).parent / parts[1]) if parts else locator
            captured = parts and source in files and sha(files[source]) == parts[0]
            if captured and any(
                    a["source_locator"] == source and a["source_sha256"] == parts[0]
                    and (a["design_row"], a["scope"]["lane"], a["scope"]["round"],
                         a["scope"]["prior_receipt_sha256"]) == (parts[2], parts[3], int(parts[4]), parts[5])
                    for a in artifacts):
                continue
            scope = legacy.empty_scope()
            row = parts[2] if parts else None
            if parts:
                scope.update(lane=parts[3], round=int(parts[4]), prior_receipt_sha256=parts[5])
            repositories = {repo for _, _, repo, pr, design_row in receipts if pr is None and design_row == row}
            artifacts.append({"repository": next(iter(repositories)) if len(repositories) == 1 else None,
                              "pr": None, "design_row": row, "kind": "design_pass_grant_file", "subtype": "lost_index_entry",
                              "scope": scope, "source_locator": source, "source_sha256": parts[0] if parts else sha(data),
                              "verbatim": files[source].decode("utf-8", errors="replace") if captured else "",
                              "evidence_refs": [f"{locator}:{line}"],
                              "problem": error or ("migration_artifact_invalid" if captured else "migration_index_history_unresolved")})
    for error in snapshot["errors"]:
        artifacts.append({"repository": None, "pr": None, "design_row": None, "kind": "indexed_receipt",
                          "subtype": "capture_error", "source_locator": error["locator"], "source_sha256": sha(b""),
                          "scope": legacy.empty_scope(), "verbatim": "", "evidence_refs": [], "problem": error["reason"]})
    rows, asks = [], []
    source_problems = {}
    occurrences = Counter()
    for artifact in sorted(artifacts, key=canonical):
        # Malformed identities remain in captured bytes, not in hash-table keys.
        if not isinstance(artifact["repository"], str):
            artifact["repository"] = None
        if not legacy.positive(artifact["pr"]):
            artifact["pr"] = None
        if not isinstance(artifact["design_row"], str):
            artifact["design_row"] = None
        identity = {k: artifact[k] for k in ("repository", "pr", "design_row", "kind", "source_locator", "source_sha256")}
        if "index_entry" in artifact:
            identity["index_entry"] = artifact["index_entry"]
        key = sha(canonical(identity))
        occurrences[key] += 1
        occurrence = occurrences[key]
        artifact_id = sha(canonical({**identity, "occurrence": occurrence}))
        pr = prs.get((artifact["repository"], artifact["pr"]))
        problem = artifact["problem"]
        if not problem and not repo_ok(artifact["repository"]):
            problem = "migration_repository_unresolved"
        if not problem and artifact["pr"] is None and not artifact["design_row"]:
            problem = "migration_scope_unresolved"
        source_problems[artifact_id] = problem
        disposition, reason, refs, result_refs = disposition_of(artifact, pr, snapshot, files, problem)
        row = {"schema_version": SCHEMA, "artifact_id": artifact_id, **identity, "occurrence": occurrence,
               "snapshot_id": snapshot["snapshot_id"], "observed_head": pr["head"] if pr else None,
               "pr_item": None, "subtype": artifact["subtype"], "scope": artifact["scope"],
               "evidence_refs": sorted(set(refs)), "disposition": disposition, "reason": reason, "result_refs": result_refs}
        row.pop("index_entry", None)
        rows.append(row)
        if artifact["kind"] not in ("indexed_receipt", "hardening_line") and disposition != "history":
            ask_row = {**row, "verbatim": artifact["verbatim"]}
            asks.append({"ask_id": f'cp1-migration:{artifact_id}:{sha(canonical(row["scope"]))}',
                         **{k: row[k] for k in ("artifact_id", "repository", "pr", "design_row", "kind", "scope")},
                         "source": {"locator": row["source_locator"], "sha256": row["source_sha256"], "verbatim": artifact["verbatim"]},
                         "still_in_force": {"reason": reason, "evidence_refs": row["evidence_refs"]},
                         "questions": questions(ask_row), "status": "parked", "elected_event_id": None})
    known = {r["artifact_id"] for r in rows}
    for locator in snapshot["manifest"].get("previous_snapshots", []):
        if locator not in files:
            refuse("migration_snapshot_invalid", f"missing previous snapshot: {locator}")
        previous, previous_files = decode_snapshot(files[locator])
        previous_rows, previous_asks, previous_problems = _census(previous, previous_files)
        previous_asks = {a["artifact_id"]: a for a in previous_asks}
        for row in previous_rows:
            if row["artifact_id"] in known:
                continue
            known.add(row["artifact_id"])
            row = dict(row)
            pr = prs.get((row["repository"], row["pr"]))
            # The earlier census supplies only the intrinsic source problem, never
            # a disposition reason that scope or drain evidence can also produce.
            problem = previous_problems[row["artifact_id"]]
            source_problems[row["artifact_id"]] = problem
            row["evidence_refs"] = row["evidence_refs"] + [locator]
            disposition, reason, refs, result_refs = disposition_of(row, pr, snapshot, files, problem)
            row.update(snapshot_id=snapshot["snapshot_id"], observed_head=pr["head"] if pr else None,
                       disposition=disposition, reason=reason, evidence_refs=refs, result_refs=result_refs)
            if row["kind"] not in ("indexed_receipt", "hardening_line") and disposition != "history":
                ask = previous_asks.get(row["artifact_id"])
                if ask is None:
                    raw = previous_files.get(row["source_locator"], b"").decode("utf-8", errors="replace")
                    ask = {"ask_id": f'cp1-migration:{row["artifact_id"]}:{sha(canonical(row["scope"]))}',
                           **{k: row[k] for k in ("artifact_id", "repository", "pr", "design_row", "kind", "scope")},
                           "source": {"locator": row["source_locator"], "sha256": row["source_sha256"], "verbatim": raw},
                           "status": "parked", "elected_event_id": None}
                ask["still_in_force"] = {"reason": reason, "evidence_refs": row["evidence_refs"]}
                ask["questions"] = questions({**row, "verbatim": ask["source"]["verbatim"]})
                asks.append(ask)
            rows.append(row)
    return sorted(rows, key=lambda r: r["artifact_id"]), sorted(asks, key=lambda a: a["ask_id"]), source_problems


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        refuse("migration_argument_invalid", message)


def main(argv=None):
    parser = Arguments(description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True, parser_class=Arguments)
    cap = verbs.add_parser("capture")
    cap.add_argument("--roots", required=True)
    cap.add_argument("--out", required=True)
    for name in ("census", "verify", "apply"):
        sub = verbs.add_parser(name, allow_abbrev=False)
        sub.add_argument("--snapshot", required=True)
    try:
        args = parser.parse_args(argv)
        if args.verb == "capture":
            result = capture(args.roots, args.out)
            print(f'migration capture: {result["snapshot_id"]}')
            return 0
        snapshot, files = load_snapshot(args.snapshot)
        if args.verb == "apply":
            from review_migration_apply import apply
            apply(args.snapshot, snapshot, files)
            print(f'migration apply: {snapshot["snapshot_id"]}')
            return 0
        rows, asks = census(snapshot, files)
        parent = Path(args.snapshot).parent
        if (parent / "outcomes.json").exists():
            from review_migration_apply import reconcile
            rows, asks = reconcile(args.snapshot, snapshot, files)
        if args.verb == "census":
            publish(parent / "census.json", canonical(rows))
            publish(parent / "owner-asks.json", canonical(asks))
            print(f"migration census: rows={len(rows)} parked={len(asks)}")
            return 0
        for name, expected in (("census.json", rows), ("owner-asks.json", asks)):
            if read_source(parent / name) != canonical(expected):
                refuse("migration_readback_mismatch", name)
        counts = Counter((r["disposition"], r["kind"]) for r in rows if r["disposition"] in ("pending", "refused"))
        for (state, kind), count in sorted(counts.items()):
            print(f"{state} {kind}: {count}")
        if counts:
            refuse("migration_incomplete", f"{sum(counts.values())} unresolved rows")
        print(f"migration verify: accounted={len(rows)} parked={len(asks)} (not elected)")
        return 0
    except Refusal as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"migration_source_unreadable: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.modules["review_migration"] = sys.modules[__name__]
    raise SystemExit(main())
