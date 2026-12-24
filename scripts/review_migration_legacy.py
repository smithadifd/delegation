"""Historical grammar copies, for inventory only; no authority readers imported.

Candidates include hidden/fenced/near-miss text. Recognition extracts scope,
never decides whether an artifact grants anything. Malformed candidates survive
with migration_artifact_invalid. Source bytes are retained by the caller.
"""
from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import PurePosixPath
import re

SHA256 = re.compile(r"[0-9a-f]{64}")
SHA1 = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[a-z0-9_.-]+/[a-z0-9_.-]+")
ROW = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ROUND_GRANT = re.compile(
    r"^Review round grant: r([4-9]|[1-9][0-9]{1,2})\s+[—–-]?\s*"
    r"(?P<who>[A-Za-z][A-Za-z .'-]*?)\s+(?P<date>\d{4}-\d{2}-\d{2})\b.*$"
)
WAIVER = re.compile(r"^\s*waiver:\s+(\S+):([1-9][0-9]*)\s+—\s+\S.{18,}\S\s*$", re.I)
TICKET = r"[A-Za-z][A-Za-z0-9-]*[0-9]+|(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#[1-9][0-9]*"
HARDENING = re.compile(
    r"^\s*hardening:\s+(\S+):([1-9][0-9]*)\s+—\s+(%s)(?: \(alias [A-Za-z][A-Za-z0-9-]*\))?\s*$" % TICKET,
    re.I,
)
CANDIDATE = re.compile(r"review[ _-]*round[ _-]*grant|waiver\s*:|hardening\s*:", re.I)
DESIGN_RECEIPT = re.compile(
    r"diff-(?:(?P<row>[A-Za-z0-9][A-Za-z0-9._-]*)-)?"
    r"(?P<lane>sol|claude-empirical)-r(?P<round>[1-9][0-9]*)"
    r"(?:-settled|-adjudicated|-reparsed)?/review-run\.json"
)
DISPATCH = re.compile(
    r"^(?P<path>[^\t\n]+)\t(?P<sha>[0-9a-f]{64})"
    r"(?:\ttier\t(?P<tier>[^\t\n]*))?"
    r"(?:\t(?P<mode>sol-design-pass-owed|owner-exception)\t(?P<line>[^\t\n]+))?\n$"
)
OWNER_DESIGN = re.compile(
    r"^(?:[-*+] )?Design pass (?P<mode>substitution|exception): owner (?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2}); "
    r"scope: (?P<row>[A-Za-z0-9][A-Za-z0-9._-]*), (?P<reason>.*\S.*); design (?P<digest>[0-9a-f]{12})"
    r"(?:; receipts (?P<receipts>[^\s,]+(?:, [^\s,]+)*))?$"
)


def positive(value):
    return type(value) is int and value > 0


def relative(value):
    return isinstance(value, str) and bool(value) and not PurePosixPath(value).is_absolute() and all(
        p not in ("", ".", "..") for p in value.split("/")
    ) and not any(c.isspace() for c in value) and "\\" not in value


def empty_scope():
    return {"head": None, "lane": None, "round": None, "finding_ids": [],
            "design_scope_sha256": None, "prior_receipt_sha256": None}


def body_artifacts(body):
    for number, line in enumerate(body.splitlines(), 1):
        candidate = CANDIDATE.search(line)
        if candidate is None:
            continue
        word = candidate.group().lower()
        kind = "body_grant_line" if word.startswith("review") else (
            "waiver_line" if word.startswith("waiver") else "hardening_line")
        pattern = {"body_grant_line": ROUND_GRANT, "waiver_line": WAIVER, "hardening_line": HARDENING}[kind]
        match = pattern.fullmatch(line)
        scope = empty_scope()
        problem = None
        if match is None:
            problem = "migration_artifact_invalid"
        elif kind == "body_grant_line":
            scope["round"] = int(match.group(1))
            try:
                date.fromisoformat(match.group("date"))
            except ValueError:
                problem = "migration_artifact_invalid"
        else:
            scope.update(path=match.group(1), line=int(match.group(2)))
            if not relative(scope["path"]):
                problem = "migration_artifact_invalid"
            if kind == "hardening_line":
                scope["ticket"] = match.group(3)
        yield {"kind": kind, "subtype": "legacy", "line": number,
               "verbatim": line, "scope": scope, "problem": problem}


def file_artifact(locator, text):
    """Return an inventory candidate, or None for a non-authority dispatch record."""
    scope = empty_scope()
    result = {"kind": "design_pass_grant_file", "subtype": "design_round",
              "scope": scope, "repository": None, "pr": None, "design_row": None,
              "problem": None, "dependencies": []}
    try:
        if locator.endswith(".design"):
            match = DISPATCH.fullmatch(text)
            if match and match.group("mode") is None:
                return None
            result["subtype"] = "dispatch"
            if match is None or match.group("tier") not in (None, "2", "3"):
                raise ValueError("dispatch grammar")
            line = OWNER_DESIGN.fullmatch(match.group("line"))
            if line is None:
                raise ValueError("owner line")
            date.fromisoformat(line.group("date"))
            mode = "substitution" if match.group("mode") == "sol-design-pass-owed" else "exception"
            if line.group("mode") != mode or (mode == "exception") != bool(line.group("receipts")):
                raise ValueError("dispatch scope")
            result.update(subtype=mode, design_row=line.group("row"))
            scope.update(design_scope_sha256=match.group("sha"), reason=line.group("reason"))
            if not match.group("sha").startswith(line.group("digest")):
                raise ValueError("scope prefix")
            result["dependencies"] = [match.group("path")]
            if line.group("receipts"):
                result["dependencies"].extend(line.group("receipts").split(", "))
            if not all(relative(p) for p in result["dependencies"]):
                raise ValueError("receipt path")
            return result
        doc = json.loads(text)
        if not isinstance(doc, dict):
            raise ValueError("object required")
        if locator.endswith(".grant"):
            keys = {"kind", "written_by", "version", "row", "lane", "round", "prior_receipt",
                    "design_scope_sha256", "line", "line_round", "by", "at"}
            if set(doc) != keys:
                raise ValueError("grant keys")
            result["design_row"] = doc["row"]
            scope.update(lane=doc["lane"], round=doc["round"], design_scope_sha256=doc["design_scope_sha256"])
            prior = doc["prior_receipt"]
            if not isinstance(prior, dict) or set(prior) != {"receipt", "sha256"}:
                raise ValueError("prior keys")
            scope["prior_receipt_sha256"] = prior["sha256"]
            result["dependencies"] = [prior["receipt"]]
            match = DESIGN_RECEIPT.fullmatch(prior["receipt"])
            grant = ROUND_GRANT.fullmatch(doc["line"])
            if (doc["kind"] != "review_round_grant" or doc["written_by"] != "scripts/review grant"
                    or type(doc["version"]) is not int or doc["version"] != 1
                    or not isinstance(doc["row"], str) or not ROW.fullmatch(doc["row"])
                    or doc["lane"] not in ("sol", "claude-empirical")
                    or not positive(doc["round"]) or doc["round"] <= 3
                    or not match or match.group("lane") != doc["lane"]
                    or int(match.group("round")) != doc["round"] - 1
                    or match.group("row") not in (None, doc["row"])
                    or not SHA256.fullmatch(prior["sha256"]) or not SHA256.fullmatch(doc["design_scope_sha256"])
                    or not grant or grant.group("who").strip() not in ("owner", "owner standing grant")
                    or type(doc["line_round"]) is not int or int(grant.group(1)) != doc["line_round"]
                    or doc["line_round"] < doc["round"] or not re.fullmatch(r"director-[0-9]+", doc["by"])):
                raise ValueError("grant binding")
            date.fromisoformat(grant.group("date"))
            date.fromisoformat(doc["at"])
        else:
            result.update(kind="divergence_waiver_file", subtype="rule_D",
                          repository=doc.get("pr_repo"), pr=doc.get("pr"))
            keys = {"rule", "pr", "round", "reason", "by", "at"}
            if set(doc) - {"pr_repo"} != keys:
                raise ValueError("divergence keys")
            scope.update(round=doc["round"], reason=doc["reason"])
            if (doc["rule"] != "D" or not positive(doc["pr"]) or not positive(doc["round"])
                    or not isinstance(doc["reason"], str) or len(doc["reason"].strip()) < 20
                    or not isinstance(doc["by"], str) or not doc["by"].strip()
                    or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", doc["at"])):
                raise ValueError("divergence grammar")
            datetime.strptime(doc["at"], "%Y-%m-%dT%H:%M:%SZ")
            if result["repository"] is not None and not REPOSITORY.fullmatch(result["repository"]):
                raise ValueError("repository grammar")
    except (ValueError, KeyError, TypeError):
        result["problem"] = "migration_artifact_invalid"
    return result


def finding_identity(finding):
    """Copy the historical carried-id/root grammar, without authority readers."""
    if not isinstance(finding, dict) or finding.get("cell", "block") != "block":
        return None, set()
    path = finding.get("file", finding.get("path"))
    line = finding.get("line")
    if not relative(path) or not positive(line):
        return None, set()
    places = {(path, line)}
    root = finding.get("residual_root")
    if isinstance(root, str):
        match = re.fullmatch(r"(\S+):([1-9][0-9]*)@[0-9a-f]{16}", root)
        if not match or not relative(match.group(1)):
            return None, places
        places.add((match.group(1), int(match.group(2))))
        return root, places
    identity = finding.get("id")
    if isinstance(identity, str) and re.fullmatch(r"\S+:[1-9][0-9]*#[^\s#]+", identity):
        return identity, places
    description = finding.get("description")
    if isinstance(description, str):
        import hashlib
        return f"{path}:{line}@{hashlib.sha256(description.encode()).hexdigest()[:16]}", places
    return None, places
