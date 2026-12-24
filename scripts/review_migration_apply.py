"""Migration materialization; imported lazily, never by the inventory scanner."""
from __future__ import annotations

import fcntl
from contextlib import nullcontext
import importlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import tempfile

import review_migration as migration
from review_records import toolkit_guard_patterns


def check_sources(snapshot, files):
    for locator, captured in files.items():
        try:
            current = migration.read_source(locator)
        except migration.Refusal:
            migration.refuse("migration_source_changed", locator)
        if migration.sha(current) != migration.sha(captured):
            migration.refuse("migration_source_changed", locator)
    for pr in snapshot["pull_requests"]:
        current = migration.normalize_pr(pr["repository"], migration.gh_api(
            f'repos/{pr["repository"]}/pulls/{pr["pr"]}'))
        if current != pr:
            migration.refuse("migration_source_changed", pr["url"])
    if migration.discover(snapshot["manifest"]["roots"]) - files.keys():
        migration.refuse("migration_source_changed", "new migration artifacts")


def runtime():
    loader = Path(__file__).resolve().parents[1] / "skills/_lib/review_gate_loader.py"
    spec = importlib.util.spec_from_file_location("migration_review_gate_loader", loader)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        rg = module.load_review_gate()
    except module.ReviewGateRefusal as exc:
        migration.refuse(exc.name, exc.detail)
    for name in ("receipt_import", "receipt_writer", "ledger_records", "ledger_runtime", "gh", "store"):
        importlib.import_module("review_gate." + name)
    return rg


def replace_output(path, data):
    """Apply owns mutable progress, serialized by the snapshot-directory lock."""
    fd, temporary = tempfile.mkstemp(prefix=".migration-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def receipt_readback(rg, records, row):
    """Read both immutable events and verified document bytes, never a marker."""
    with records._open() as lg:
        item = rg.ledger_runtime.ledger_module("receipts").pr_item(
            lg, f'https://github.com/{row["repository"]}/pull/{row["pr"]}')
        scope = row["scope"]
        expected = (row["repository"], row["pr"], scope["lane"], scope["round"],
                    scope["head"], row["source_sha256"])
        matches = [e for e in lg.events(item_id=item, kind="review.receipt")
                   if tuple(e.payload.get(k) for k in ("repo", "pr", "lane", "round", "head", "doc_sha256")) == expected]
        if len(matches) != 1:
            migration.refuse("migration_readback_mismatch", row["artifact_id"])
        event = matches[0]
        doc = rg.ledger_runtime.ledger_module("verbs.doc")
        documents = [d for d in doc.item_documents(lg, item)
                     if d.payload.get("role") == "review-receipt"
                     and d.payload.get("sha256") == row["source_sha256"] and "path" not in d.payload]
        if len(documents) != 1 or migration.sha(doc.verified_content(documents[0], records.root)) != row["source_sha256"]:
            migration.refuse("migration_readback_mismatch", row["artifact_id"])
        return item, event, documents[0]


def mark_receipt(rg, records, row):
    item, event, doc = receipt_readback(rg, records, row)
    row.update(pr_item=item, disposition="imported",
               reason="receipt" if event.payload.get("imported_from") else "already_recorded",
               result_refs=[f"review.receipt:{event.id}", f"doc.attached:{doc.id}"])


def ticket_item(lg, row, parent):
    ticket = row["scope"]["ticket"]
    targets = {ticket}
    match = re.fullmatch(r"(?:(.*))?#([1-9][0-9]*)", ticket)
    if match:
        repo = match[1] or row["repository"]
        number = int(match[2])
        if (repo, number) == (row["repository"], row["pr"]):
            migration.refuse("migration_followup_self_reference", ticket)
        targets.update(f"https://github.com/{repo}/{kind}/{number}" for kind in ("issues", "pull"))
    matches = set()
    for item in lg.items():
        identity = item["item_id"]
        created = lg.events(item_id=identity, kind="item.created")[0]
        links = lg.events(item_id=identity, kind="item.linked")
        if identity in targets or created.payload.get("source") in targets or any(
                e.payload.get("rel") in ("url", "pr") and e.payload.get("target") in targets for e in links):
            matches.add(identity)
    if len(matches) > 1:
        migration.refuse("migration_followup_ambiguous", ticket)
    if not matches:
        migration.refuse("migration_followup_unresolved", ticket)
    target = matches.pop()
    if target == parent:
        migration.refuse("migration_followup_self_reference", ticket)
    return target


def hardening_origin(rg, records, lg, row, item):
    """Resolve a locator through exact document ids to the gate's carried root."""
    subject = rg.records.Subject(f'https://github.com/{row["repository"]}/pull/{row["pr"]}',
                                 row["repository"], row["pr"], row["scope"]["head"], "", "", (item,))
    found = set()
    doc = rg.ledger_runtime.ledger_module("verbs.doc")
    documents = doc.item_documents(lg, item)
    for event in records._events(lg, subject, item, current=False):
        attached = next((d for d in documents if d.payload.get("role") == "review-receipt"
                         and d.payload.get("sha256") == event.payload["doc_sha256"]), None)
        if attached is None:
            migration.refuse("migration_readback_mismatch", row["artifact_id"])
        derived = rg.receipt_document.derive_document(
            doc.verified_content(attached, records.root), guard_patterns=toolkit_guard_patterns())
        ids = set()
        for key in ("findings", "hardened_carried"):
            for entry in derived.document.get(key, []):
                places = {(entry.get("file"), entry.get("line"))}
                root = entry.get("residual_root")
                if isinstance(root, str):
                    match = re.fullmatch(r"(\S+):([1-9][0-9]*)@[0-9a-f]{16}", root)
                    if match:
                        places.add((match[1], int(match[2])))
                if (row["scope"]["path"], row["scope"]["line"]) in places:
                    ids.add(rg.receipt_document.finding_id(entry))
        for finding in event.payload.get("findings", []):
            if finding["cell"] == "harden" and finding["id"] in ids:
                origin, _ = records._root_finding(lg, subject, item, event, finding)
                found.add(origin)
    if len(found) != 1:
        migration.refuse("migration_followup_ambiguous" if found else "migration_followup_unresolved",
                         row["source_locator"])
    return found.pop()


def hardening(rg, records, check, row, *, write=True):
    with (rg.receipt_writer.admitted_writer(records, check) if write else records._open()) as lg:
        # All three ordinary ledger events commit together. A crash cannot leave
        # a sourced orphan that a subsequent run would have to adopt.
        with (lg.transaction() if write else nullcontext()):
            item = rg.ledger_runtime.ledger_module("receipts").pr_item(
                lg, f'https://github.com/{row["repository"]}/pull/{row["pr"]}')
            target = ticket_item(lg, row, item)
            origin = hardening_origin(rg, records, lg, row, item)
            source = f"{item}:harden:{origin}"
            children = [e.item_id for e in lg.events(kind="item.created") if e.payload.get("source") == source]
            if len(children) > 1:
                migration.refuse("migration_followup_ambiguous", source)
            child = children[0] if children else "it-" + migration.sha(("item.created:" + source).encode())[:12]
            if child in (item, target):
                migration.refuse("migration_followup_self_reference", child)
            if children and records._parent(lg, child) != item:
                migration.refuse("migration_followup_conflict", child)
            if not children:
                if not write:
                    migration.refuse("migration_readback_mismatch", source)
                if lg.item(child) is not None:
                    migration.refuse("migration_followup_conflict", child)
                lg.append(kind="item.created", payload={"type": "ticket", "title": f"Hardening follow-up: {origin}",
                          "source": source}, item_id=child, idempotency_key="item.created:" + source,
                          harness="review-migration")
                lg.append(kind="item.linked", payload={"rel": "child-of", "target": item}, item_id=child,
                          idempotency_key=f"migration:{source}:parent", harness="review-migration")
            links = lg.events(item_id=child, kind="item.linked")
            tickets = {e.payload["target"] for e in links if e.payload["rel"] == "item"}
            if tickets and tickets != {target}:
                migration.refuse("migration_followup_conflict", child)
            if target not in tickets:
                if not write:
                    migration.refuse("migration_readback_mismatch", child)
                lg.append(kind="item.linked", payload={"rel": "item", "target": target}, item_id=child,
                          idempotency_key=f"migration:{source}:ticket", harness="review-migration")
    # Fresh connection after commit, not the projected transaction.
    with records._open() as lg:
        created = lg.events(item_id=child, kind="item.created")
        links = lg.events(item_id=child, kind="item.linked")
        if (len(created) != 1 or created[0].payload.get("source") != source
                or records._parent(lg, child) != item
                or not any(e.payload == {"rel": "item", "target": target} for e in links)):
            migration.refuse("migration_readback_mismatch", child)
    row.update(pr_item=item, disposition="imported", reason="hardening_link",
               result_refs=[f"item:{child}", f"source:{source}", f"ticket:{target}"])


def projection(parent, store, snapshot, files, rows, check, *, write=True):
    """E1 projects existing entries, not replacement hashes or guessed history."""
    index = str(Path(store) / "review-run.index")
    raw = files[index]
    parsed = migration.index_entries(raw)
    if any(error for _, _, error in parsed):
        migration.refuse("import_index_invalid", index)
    paths = [parts[1] for _, parts, _ in parsed]
    if len(paths) == len(set(paths)) or not snapshot["manifest"].get("projection_stores", False):
        return store
    selected, entries, copies, history = {}, [], {}, []
    lines = raw.splitlines(keepends=True)
    for number, parts, _ in parsed:
        digest, relative, head, lane, round_, _, _ = parts
        source = str(Path(store) / relative)
        data = files.get(source)
        entry = {"original_line": number, "original_entry": lines[number - 1].decode("utf-8"),
                 "projection_line": None, "reason": None}
        if data is not None and migration.sha(data) == digest:
            if relative in selected:
                prior_parts, projected = selected[relative]
                if parts != prior_parts:
                    migration.refuse("migration_projection_unproven", f"{index}:{number}")
                entry.update(projection_line=projected, reason="identical_entry")
            else:
                projected = len(selected) + 1
                selected[relative] = (parts, projected)
                copies[relative] = data
                entry.update(projection_line=projected, reason="copied")
        else:
            scope = migration.legacy.empty_scope()
            scope.update(head=head, lane=lane, round=int(round_))
            artifact = {"kind": "indexed_receipt", "source_locator": f"{index}:{number}",
                        "source_sha256": migration.sha(lines[number - 1]), "scope": scope}
            state, reason, refs = migration.classify_scope(artifact, None, snapshot, files)
            if state != "history":
                migration.refuse("migration_projection_unproven", f"unaccounted bytes: {index}:{number}")
            entry.update(reason="history", evidence_refs=refs)
            history.append((f"{index}:{number}", reason, refs))
        entries.append(entry)
    # Every omitted line is either byte-identical to a selected entry or has an
    # exact, captured closure/supersession outcome. Missing required dependencies
    # are still refused by review-gate, not synthesized here.
    projected_index = b"".join(lines[e["original_line"] - 1] for e in entries if e["reason"] == "copied")
    identity = migration.sha(migration.canonical([index, migration.sha(raw)]))
    destination = parent / "projections" / identity
    if write:
        destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    check.check_root(str(destination))
    manifest = {"schema_version": 1, "original_index": index, "original_index_sha256": migration.sha(raw),
                "entries": entries}
    for relative, data in {**copies, "review-run.index": projected_index,
                           "manifest.json": migration.canonical(manifest)}.items():
        target = destination / relative
        if write:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.exists():
            if migration.read_source(target) != data or target.stat().st_nlink != 1:
                migration.refuse("migration_projection_unproven", str(target))
        elif write:
            replace_output(target, data)
        if migration.read_source(target) != data or target.stat().st_nlink != 1:
            migration.refuse("migration_projection_unproven", str(target))
    for ref, reason, refs in history:
        for row in rows:
            if ref in row["evidence_refs"] and row["reason"] == "migration_index_history_unresolved":
                row.update(disposition="history", reason=reason, result_refs=refs)
    return str(destination)


def apply(path, snapshot, files, *, records=None, store_check=None, gh=None):
    check_sources(snapshot, files)
    rg = runtime()
    records = records if records is not None else rg.ledger_records.LedgerRecords(
        os.environ.get("LEDGER_DB"), guard_patterns=toolkit_guard_patterns())
    check = store_check if store_check is not None else rg.store.StoreCheck.shipped()
    gh = gh if gh is not None else rg.gh.GhTransport(shutil.which("gh"))
    try:
        check.check(records.database_paths())
        parent = Path(check.check_root(str(Path(path).parent)))
        descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            check_sources(snapshot, files)
            rows, asks = migration.census(snapshot, files)
            try:
                groups = {}
                for row in rows:
                    if row["kind"] == "indexed_receipt" and row["disposition"] == "pending":
                        refs = [r.rsplit(":", 1)[0] for r in row["evidence_refs"]
                                if r.rsplit(":", 1)[0].endswith("/review-run.index")]
                        if len(set(refs)) != 1 or row["pr"] is None:
                            migration.refuse("migration_scope_unresolved", row["artifact_id"])
                        groups.setdefault((str(Path(refs[0]).parent), row["repository"], row["pr"]), []).append(row)
                for (store, repository, pr), selected in sorted(groups.items()):
                    check_sources(snapshot, files)
                    store = projection(parent, store, snapshot, files, rows, check)
                    out, err = io.StringIO(), io.StringIO()
                    code = rg.receipt_import.run(
                        ["import", "--store", store, "--pr", f"https://github.com/{repository}/pull/{pr}"],
                        records=records, gh=gh, store_check=check, out=out, err=err)
                    if code:
                        # A partial importer may have committed earlier documents. Only
                        # matching read-back rows advance; preserve the original refusal.
                        for row in selected:
                            try:
                                mark_receipt(rg, records, row)
                            except (migration.Refusal, rg.refusal.Refusal,
                                    rg.ledger_runtime.ledger_module("verbs").CliError):
                                pass
                        raise migration.Refusal(err.getvalue().strip())
                    for row in selected:
                        mark_receipt(rg, records, row)
                for row in rows:
                    if row["kind"] == "hardening_line" and row["disposition"] == "pending":
                        check_sources(snapshot, files)
                        hardening(rg, records, check, row)
                for row in rows:
                    if row["kind"] in ("indexed_receipt", "hardening_line") and row["disposition"] in ("pending", "refused"):
                        migration.refuse(row["reason"], row["source_locator"])
            finally:
                replace_output(parent / "outcomes.json", migration.canonical({
                    "schema_version": 1, "snapshot_id": snapshot["snapshot_id"],
                    "imported": [r["artifact_id"] for r in rows if r["disposition"] == "imported"]}))
                replace_output(parent / "census.json", migration.canonical(rows))
                migration.publish(parent / "owner-asks.json", migration.canonical(asks))
            return rows
        finally:
            os.close(descriptor)
    except rg.refusal.Refusal as exc:
        migration.refuse(exc.name, exc.detail)
    except rg.ledger_runtime.ledger_module("verbs").CliError as exc:
        migration.refuse(exc.code, str(exc))


def reconcile(path, snapshot, files, *, records=None, store_check=None):
    """Progress selects read-backs; it never supplies their proof."""
    rg = runtime()
    records = records if records is not None else rg.ledger_records.LedgerRecords(
        os.environ.get("LEDGER_DB"), guard_patterns=toolkit_guard_patterns())
    check = store_check if store_check is not None else rg.store.StoreCheck.shipped()
    try:
        check.check(records.database_paths())
        parent = Path(check.check_root(str(Path(path).parent)))
        progress = migration.decode_json(migration.read_source(parent / "outcomes.json"))
        migration.object_keys(progress, {"schema_version", "snapshot_id", "imported"})
        if (type(progress["schema_version"]) is not int or progress["schema_version"] != 1
                or progress["snapshot_id"] != snapshot["snapshot_id"]
                or not isinstance(progress["imported"], list)
                or not all(migration.hex_ok(i) for i in progress["imported"])
                or len(set(progress["imported"])) != len(progress["imported"])):
            migration.refuse("migration_snapshot_invalid", "outcomes grammar")
        rows, asks = migration.census(snapshot, files)
        indexed = {r["artifact_id"]: r for r in rows}
        for identity in progress["imported"]:
            row = indexed.get(identity)
            if row is None or row["disposition"] != "pending":
                migration.refuse("migration_readback_mismatch", identity)
            if row["kind"] == "indexed_receipt":
                mark_receipt(rg, records, row)
            elif row["kind"] == "hardening_line":
                hardening(rg, records, check, row, write=False)
            else:
                migration.refuse("migration_readback_mismatch", identity)
        stores = {str(Path(r.rsplit(":", 1)[0]).parent) for row in rows for r in row["evidence_refs"]
                  if r.rsplit(":", 1)[0].endswith("/review-run.index")}
        for store in sorted(stores):
            if snapshot["manifest"].get("projection_stores"):
                projection(parent, store, snapshot, files, rows, check, write=False)
        return rows, asks
    except rg.refusal.Refusal as exc:
        migration.refuse(exc.name, exc.detail)
    except rg.ledger_runtime.ledger_module("verbs").CliError as exc:
        migration.refuse(exc.code, str(exc))
