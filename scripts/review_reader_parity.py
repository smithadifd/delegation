#!/usr/bin/env python3
"""Compare file readers on synthetic stores; never a merge-authority receipt.

CLI: review_reader_parity.py FIXTURE_ROOT [--catalogue FILE]. ROOT must contain
.review-reader-parity-fixture with exactly b'review-reader-parity-fixture-v1\\n'.
No store enumeration, index read or reader load precedes that admission. Links,
nonregular files and concurrent changes refuse. There are no writes or irreversible
steps; reruns repeat observation. Concurrent fixture writers must be quiescent:
before/after fingerprints detect changes, not an adversarial swap-and-restore.

Output: one version-1 JSON object; exit 0 only for clean, 1 for differences or
missing coverage, 2 for invalid input/load failure (no clean field). Object keys
are deterministic; document arrays, strings, types and evidence bindings are
unchanged. Only returned sets and collected membership are order-independent.
The supplied policy is the legacy reader's loaded GUARD_PATTERNS; the candidate
gets that same tuple explicitly, and both get their complete collected peers.

Catalogue: a JSON array, no duplicate keys/entries, each object containing exactly
predicate, direction, refusal, election_reference. predicate is a lower-case
sha256 fingerprint of the boundary, path, exact outcomes and fixture/policy
binding. direction is candidate_refuses, candidate_accepts or different; refusal
is the exact candidate refusal (or 'none'); election_reference is a nonblank,
whitespace-free reference. Wildcards, extra keys and near misses refuse. Entries
are exact observations, not exemptions for a refusal family. candidate_accepts
is forbidden even with a matching entry. An empty catalogue elects nothing.

Count FIRST named refusal per path. Later checks on a refusing path are 'not
covered', with no fabricated count. Store-wide fail-fast APIs are never replayed
on a reduced store: an unvisited slot remains not covered. Missing adjudication
or fallback populations and any unassessed tail prevent a clean result.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
MARKER = ".review-reader-parity-fixture"
MARKER_BYTES = b"review-reader-parity-fixture-v1\n"
CATALOGUE_KEYS = ("predicate", "direction", "refusal", "election_reference")
BOUNDARIES = ("collect", "read_in_place", "adjudications", "settlements")
COPIED = ("lane", "pr_repo", "pr", "reviewed_head", "round", "served_model", "requested_model",
          "tier", "counts_toward_cap", "changed_files_sha256", "base", "prior_receipt")


class ParityError(Exception):
    def __init__(self, name, detail):
        self.name, self.detail = name, detail
        super().__init__(f"{name}: {detail}")


def wire(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(wire(value).encode()).hexdigest()


def canonical(value):
    """Only sets are unordered. Never reorder arrays in documents or results."""
    if isinstance(value, (set, frozenset)):
        return sorted((canonical(item) for item in value), key=wire)
    if isinstance(value, (tuple, list)):
        return [canonical(item) for item in value]
    if isinstance(value, dict):
        return {key: canonical(item) for key, item in sorted(value.items())}
    return value


def regular_bytes(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        status = os.fstat(fd)
        if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1:
            raise ParityError("fixture_store_ambiguous", str(path))
        chunks = []
        while chunk := os.read(fd, 65536):
            chunks.append(chunk)
        after = os.fstat(fd)
        if (status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns) != (
                after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ParityError("fixture_store_changed", str(path))
        return b"".join(chunks)
    finally:
        os.close(fd)


def fixture_snapshot(store):
    """Admission precedes every content read; no symlinked ancestor is admitted."""
    base = Path(os.path.abspath(store))
    try:
        # Inspect only directory identities before the marker, not contents.
        for path in reversed((base, *base.parents)):
            status = path.lstat()
            if not stat.S_ISDIR(status.st_mode):
                raise ParityError("fixture_store_ambiguous", str(path))
        identity = base.stat()
        if regular_bytes(base / MARKER) != MARKER_BYTES:
            raise ParityError("fixture_store_required", "marker bytes do not match")
    except OSError as exc:
        raise ParityError("fixture_store_required", str(exc)) from None
    files = {}
    directories = []
    def visit(folder):
        with os.scandir(folder) as entries:
            ordered = sorted(entries, key=lambda entry: entry.name)
        for entry in ordered:
            path = Path(entry.path)
            status = entry.stat(follow_symlinks=False)
            relative = path.relative_to(base).as_posix()
            if stat.S_ISDIR(status.st_mode):
                directories.append(relative)
                visit(path)
            elif stat.S_ISREG(status.st_mode) and status.st_nlink == 1:
                files[relative] = hashlib.sha256(regular_bytes(path)).hexdigest()
            else:
                raise ParityError("fixture_store_ambiguous", relative)
    try:
        visit(base)
    except OSError as exc:
        raise ParityError("fixture_store_ambiguous", str(exc)) from None
    return base, (identity.st_dev, identity.st_ino), {"files": files, "directories": directories}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def read_catalogue(path):
    if path is None:
        return []
    try:
        entries = json.loads(regular_bytes(path), object_pairs_hook=unique_object)
        if not isinstance(entries, list):
            raise ValueError("expected array")
        seen = set()
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != set(CATALOGUE_KEYS):
                raise ValueError("expected exactly four catalogue fields")
            if not all(isinstance(value, str) and value and not any(c.isspace() for c in value)
                       for value in entry.values()):
                raise ValueError("expected nonblank reference tokens")
            if re.fullmatch(r"[0-9a-f]{64}", entry["predicate"]) is None:
                raise ValueError("predicate must bind one exact observation")
            if entry["direction"] not in ("candidate_refuses", "candidate_accepts", "different"):
                raise ValueError("unknown direction")
            if re.fullmatch(r"[a-z][a-z0-9_]*", entry["refusal"]) is None:
                raise ValueError("invalid refusal token")
            if entry["predicate"] in seen:
                raise ValueError("duplicate predicate")
            seen.add(entry["predicate"])
        return entries
    except (OSError, ValueError, UnicodeError, ParityError) as exc:
        raise ParityError("parity_catalogue_invalid", str(exc)) from None


def load_readers():
    """The same file-location legacy import used by existing reader callers.

    Do not inspect, extract, copy or reconstruct the legacy implementation.
    Candidate modules are reachable exclusively through the verified loader.
    """
    sys.path.insert(0, str(ROOT / "skills" / "_lib"))
    try:
        from review_gate_loader import load_review_gate
        candidate = load_review_gate()
        spec = importlib.util.spec_from_file_location("review_receipts_parity", ROOT / "scripts" / "review_receipts.py")
        legacy = importlib.util.module_from_spec(spec)
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec.loader.exec_module(legacy)
        finally:
            sys.dont_write_bytecode = previous
    finally:
        sys.path.pop(0)
    for module in (legacy, candidate.file_store):
        for name in BOUNDARIES:
            if not callable(getattr(module, name, None)):
                raise ParityError("parity_reader_unavailable", f"missing {name}")
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()
    provenance = {"checkout_head": head, "legacy_identity": "checkout file-location import, not immutable source proof",
                  "candidate_pin_sha256": hashlib.sha256((ROOT / "review-gate-vendor.pin").read_bytes()).hexdigest(),
                  "candidate_version": candidate.__version__}
    return (SimpleNamespace(store=legacy, rules=legacy, refusal=legacy.Refusal, candidate=False),
            SimpleNamespace(store=candidate.file_store, rules=candidate.reconcile,
                            refusal=candidate.refusal.Refusal, candidate=True),
            legacy.GUARD_PATTERNS, provenance)


def normalize_paths(value, base):
    """Relativize reader-owned path outputs only, NEVER document strings."""
    if isinstance(value, str):
        return Path(value).relative_to(base).as_posix()
    if isinstance(value, dict):
        return {normalize_paths(key, base): normalize_paths(item, base) for key, item in sorted(value.items())}
    return canonical([normalize_paths(item, base) for item in sorted(value)] if isinstance(value, set)
                     else [normalize_paths(item, base) for item in value])


def accepted(value):
    return {"status": "accepted", "value": value}


def uncovered(reason):
    return {"status": "not covered", "reason": reason}


def refused(exc, base):
    # Legacy names are a textual exception contract, not .name/.detail.
    match = re.fullmatch(r"([a-z][a-z0-9_]*): (.*)", str(exc), re.DOTALL)
    if match is None:
        raise ParityError("parity_reader_unavailable", "reader returned an unnamed refusal")
    name, detail = match.groups()
    return {"status": "refused", "refusal": name,
            "detail": detail.replace(str(base) + os.sep, ""), "later_checks": "not covered"}


def observe(reader, base, patterns):
    boundaries = {name: uncovered("earlier store boundary refused") for name in BOUNDARIES}
    paths = {}
    try:
        found = reader.store.collect(str(base))
    except reader.refusal as exc:
        boundaries["collect"] = refused(exc, base)
        return {"boundaries": boundaries, "paths": paths}
    documents = {Path(path).relative_to(base).as_posix(): document for path, document in found}
    if len(documents) != len(found):
        raise ParityError("fixture_store_ambiguous", "duplicate collected path")
    boundaries["collect"] = accepted(canonical(documents))
    paths = {path: uncovered("store-wide sibling verification did not complete") for path in sorted(documents)}
    values = {}
    for name in BOUNDARIES[1:]:
        try:
            kwargs = {"guard_patterns": patterns} if reader.candidate else {}
            value = getattr(reader.store, name)(str(base), found, **kwargs)
            values[name] = value
            boundaries[name] = accepted(normalize_paths(value, base))
        except reader.refusal as exc:
            outcome = refused(exc, base)
            boundaries[name] = outcome
            # First named refusal only. Do not infer a predicate from private
            # reader rules or revisit a failing store with fewer peers.
            matches = [path for path in paths if outcome["detail"] == path or outcome["detail"].startswith(path + " ")]
            if matches:
                paths[max(matches, key=len)] = outcome
            return {"boundaries": boundaries, "paths": paths}
    peers = [(document.get("lane"), document) for _, document in found if isinstance(document, dict)]
    replaced, settled, _ = values["read_in_place"]
    for path, document in sorted(found):
        relative = Path(path).relative_to(base).as_posix()
        try:
            kwargs = {"guard_patterns": patterns} if reader.candidate else {}
            harden = reader.rules.rubric_harden(path, document, document.get("open_bugs", 0))
            reader.rules.refuse_cell_contradictions(path, document, document.get("lane"), peers,
                                                    settled=path in settled, historical=path in replaced, **kwargs)
            paths[relative] = accepted(canonical(harden))
        except reader.refusal as exc:
            paths[relative] = refused(exc, base)
    return {"boundaries": boundaries, "paths": paths}


def difference(boundary, path, legacy, candidate, binding):
    if wire(legacy) == wire(candidate):
        return None
    a, b = legacy["status"], candidate["status"]
    direction = ("candidate_accepts" if a == "refused" and b == "accepted" else
                 "candidate_refuses" if a == "accepted" and b == "refused" else "different")
    return {"boundary": boundary, "path": path, "legacy": legacy, "candidate": candidate,
            "predicate": digest([binding, boundary, path, legacy, candidate]), "direction": direction,
            "refusal": candidate.get("refusal", "none"), "election_reference": None}


def classify(delta, catalogue):
    result = dict(delta)
    if delta["direction"] == "candidate_accepts":
        result["classification"] = "forbidden_broadening"
        return result
    matches = [entry for entry in catalogue if all(entry[key] == delta[key] for key in CATALOGUE_KEYS[:3])]
    result["classification"] = "elected" if len(matches) == 1 else "unknown"
    if len(matches) == 1:
        result["election_reference"] = matches[0]["election_reference"]
    return result


def populations(legacy, candidate):
    collected = legacy["boundaries"]["collect"]
    documents = collected.get("value", {})
    adjudications, fallbacks = [], []
    copied, carries = Counter(), Counter()
    non_approved = 0
    for path, document in documents.items():
        if not isinstance(document, dict):
            continue
        if "adjudicated_from" in document:
            adjudications.append(path)
            non_approved += document.get("verdict") != "approved"
            link = document["adjudicated_from"]
            source = documents.get(link.get("receipt"), {}) if isinstance(link, dict) else {}
            if isinstance(source, dict):
                for key in COPIED:
                    if wire([key in document, document.get(key)]) != wire([key in source, source.get(key)]):
                        copied[key] += 1
                for key in ("blocks_carried", "hardened_carried", "resolved_carried", "nits_carried"):
                    if wire(document.get(key, [])) != wire(source.get(key, [])):
                        carries[key] += 1
        if "settled_from" in document and document.get("lane") == "codex":
            fallbacks.append(path)
    def population(paths):
        return {"coverage": "observed" if paths else "missing", "count": len(paths) if paths else None,
                **{name: dict(sorted(Counter(reader["paths"].get(path, uncovered("not collected"))["status"]
                                             for path in paths).items())) if paths else None
                   for name, reader in (("legacy", legacy), ("candidate", candidate))}}
    adjudication = population(adjudications)
    adjudication.update(non_approved=non_approved if adjudications else None,
                        copied_field_deltas=dict(sorted(copied.items())) if adjudications else None,
                        carried_list_deltas=dict(sorted(carries.items())) if adjudications else None)
    fallback = population(fallbacks)
    fallback["population_rule"] = "all collected legacy settlements naming lane codex; eligibility is reader acceptance, not inferred"
    return adjudication, fallback


def compare(store, catalogue_path=None):
    base, identity, snapshot = fixture_snapshot(store)
    catalogue = read_catalogue(catalogue_path)
    try:
        legacy_reader, candidate_reader, patterns, provenance = load_readers()
    except Exception as exc:
        raise ParityError("parity_reader_unavailable", str(exc)) from None
    def unchanged():
        _, current_identity, current = fixture_snapshot(base)
        if current_identity != identity or current != snapshot:
            raise ParityError("fixture_store_changed", "fixture changed during comparison")
    unchanged()
    legacy = observe(legacy_reader, base, patterns)
    unchanged()
    candidate = observe(candidate_reader, base, patterns)
    unchanged()
    binding = digest([snapshot, patterns])
    differences = []
    missing = uncovered("not collected")
    paths = sorted(legacy["paths"].keys() | candidate["paths"].keys())
    boundaries = sorted(legacy["boundaries"].keys() | candidate["boundaries"].keys())
    for section, keys in (("boundaries", boundaries), ("paths", paths)):
        for path in keys:
            delta = difference(section, path, legacy[section].get(path, missing),
                               candidate[section].get(path, missing), binding)
            if delta is not None:
                differences.append(classify(delta, catalogue))
    adjudications, fallbacks = populations(legacy, candidate)
    # Count per-path first refusals, not repeated exceptions from three APIs.
    # An unlocated store refusal is one store observation, never a slot census.
    additional = [delta for delta in differences if delta["boundary"] == "paths"
                  and delta["direction"] == "candidate_refuses"]
    store_additional = [delta for delta in differences if delta["boundary"] == "boundaries"
                        and delta["direction"] == "candidate_refuses"]
    located = [outcome for outcome in candidate["paths"].values() if outcome["status"] == "refused"]
    unlocated = [delta for delta in store_additional if delta["candidate"] not in located]
    counted = additional + unlocated
    path_population_known = bool(legacy["paths"]) and bool(candidate["paths"])
    incomplete = []
    for name, reader in (("legacy", legacy), ("candidate", candidate)):
        for section, keys in (("boundaries", BOUNDARIES), ("paths", paths)):
            for path in keys:
                outcome = reader[section].get(path, missing)
                if outcome["status"] == "not covered" or outcome.get("later_checks") == "not covered":
                    incomplete.append({"reader": name, "boundary": section, "path": path, "status": "not covered"})
    if not legacy["paths"] or not candidate["paths"]:
        incomplete.append({"boundary": "paths", "status": "not covered", "reason": "no path observations"})
    for name, population in (("legacy_adjudications", adjudications), ("fallback_lane_settlements", fallbacks)):
        if population["coverage"] == "missing":
            incomplete.append({"population": name, "status": "not covered"})
    clean = not incomplete and all(delta["classification"] == "elected" for delta in differences)
    return {"header": {"version": 1, "refusal_rule": "FIRST named refusal per path; later checks not covered",
                       "authority": "fixture-only diagnostic; no caller adoption authorized"},
            "legacy_adjudications": adjudications, "fallback_lane_settlements": fallbacks,
            "provenance": provenance, "guard_policy_sha256": digest(patterns),
            "snapshot_sha256": digest(snapshot), "binding": binding,
            "denominators": {"stores": 1, "files": len(snapshot["files"]),
                             "legacy_receipts": len(legacy["paths"]) if legacy["boundaries"]["collect"]["status"] == "accepted" else None,
                             "candidate_receipts": len(candidate["paths"]) if candidate["boundaries"]["collect"]["status"] == "accepted" else None},
            "readers": {"legacy": legacy, "candidate": candidate},
            "additional_candidate_refusals": {"count": len(counted) if path_population_known or counted else None,
                "by_classification": dict(sorted(Counter(delta["classification"] for delta in counted).items())) if path_population_known or counted else None,
                "by_predicate_and_refusal": [dict(predicate=delta["predicate"], refusal=delta["refusal"], count=1,
                                                      classification=delta["classification"]) for delta in counted] if path_population_known or counted else None,
                "unlocated_store_observations": len(unlocated),
                "later_refusals": "not covered" if incomplete else "no refusing paths"},
            "coverage": {"complete": not incomplete, "not_covered": incomplete},
            "differences": differences, "clean": clean}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("store", type=Path)
    parser.add_argument("--catalogue", type=Path)
    args = parser.parse_args(argv)
    try:
        report = compare(args.store, args.catalogue)
    except (ParityError, OSError, ValueError, TypeError, AttributeError) as exc:
        print(json.dumps({"version": 1, "error": getattr(exc, "name", "parity_reader_unavailable"), "detail": str(exc)}, sort_keys=True))
        return 2
    print(json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False))
    return 0 if report["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
