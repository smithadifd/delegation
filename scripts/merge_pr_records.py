"""Toolkit policy over the pinned review-gate records port.

Recovery commands (the bare vendored recover closes items; these do not leave
that to it):
    python3 scripts/merge_pr_records.py recover URL HEAD --items ID[,ID...]
    python3 scripts/merge_pr_records.py recover-human URL HEAD --items ID --key K --confirm-merged

Pending notes bind the receipts decision before a merge call. The intent
creator writes the note in write_intent; a retry of a started key writes it in
resume_intent, behind the same guard, and accepts one already there only when
its text is identical. Only the run that made a merge call finishes the key.
Recover never finishes a started key: it refuses merge_not_by_gate or
merge_intent_unreconciled and writes nothing.
Normal recovery never closes items; row-item.sh remains the normal closer.
recover-human is for a human-checked merge with no pending note; it never
backfills one. With a pending note present it refuses, and a started key then
stays started.
Human recovery records unavailable substitution context before done and PR-item
closure; managed closure requires the loop adapter's launcher-pinned live holder.
Human recovery retries reuse that exact note, never grant substitution authority.
Carry history exposes fresh authenticated evidence, never an approval decision.
The v2 carry pending context binds both heads, the carry kind and the counted
authenticated event identities before any merge call.

The decisions guard (merge-pr.sh's, through merge_pr_decisions.check_decisions)
runs in write_intent and resume_intent before the inner call: every --items id
needs its decisions proposal at the bound approved head, equal at a bound
carried head. Only status ok passes. An empty item list is passed, never
skipped, and refuses; recovery builds its wrapper without items and never
reaches either method.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import lru_cache
import hashlib
import json
import re

import os
import shutil
import sys
import subprocess
from pathlib import Path

import review_records
import merge_pr_decisions
import merge_pr_runs
from review_records import patch_document, review_gate

RG = review_gate()
Refusal, refuse = RG.refusal.Refusal, RG.refusal.refuse
PROOF = re.compile(
    r"ok unrelated approved=([0-9a-f]{40}) head=([0-9a-f]{40}) "
    r"conditions=(a,b,c,d,e|a,b,c,d,e-noci) base=([^ ]+) "
    r"base_oid=([0-9a-f]{40}) files_sha256=([0-9a-f]{64})"
    r"( single_family_docs| carry_delta=(none|docs|tests) carried=([0-9a-f]{40}))?"
)
DIGEST = re.compile(r"[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
# merge-pr.sh's decisions reader helper, beside this file.
DECISIONS_HELPER = Path(__file__).resolve().with_name("row-item.sh")
KEY = re.compile(r"merge:[a-z0-9_.-]+/[a-z0-9_.-]+#[1-9][0-9]*:[0-9a-f]{40}")
PENDING = re.compile(
    r"merge-pr: merge pending v=1 key=(" + KEY.pattern + r") mode="
    r"(direct|unrelated approved=([0-9a-f]{40}) "
    r"conditions=(a,b,c,d,e|a,b,c,d,e-noci) base_oid=([0-9a-f]{40}))")
PENDING_V2 = re.compile(
    r"merge-pr: merge pending v=2 key=(" + KEY.pattern + r") mode=carry "
    r"approved=([0-9a-f]{40}) conditions=(a,b,c,d,e|a,b,c,d,e-noci) "
    r"base_oid=([0-9a-f]{40}) carried=([0-9a-f]{40}) "
    r"carry_delta=(none|docs|tests) evidence_sha256=([0-9a-f]{64})")


@dataclass(frozen=True)
class CarryDecision:
    kind: str
    carried: str
    evidence_sha256: str


@dataclass(frozen=True)
class ApprovalDecision:
    item: str
    key: str
    approved_head: str
    conditions: str | None
    base_oid: str | None
    carry: CarryDecision | None


@dataclass(frozen=True)
class PendingContext:
    version: int
    key: str
    mode: str
    approved: str | None = None
    conditions: str | None = None
    base_oid: str | None = None
    carried: str | None = None
    carry_delta: str | None = None
    evidence_sha256: str | None = None


def checked_key(key, name="merge_key_invalid"):
    if type(key) is not str or KEY.fullmatch(key) is None:
        refuse(name, "expected canonical merge:owner/repo#PR:head")
    return key


def note_key(kind, key):
    return f"merge-pr-records:{kind}:{key}"


def read_event(ledger, key):
    try:
        return ledger.event_by_key(key)
    except Exception as exc:
        refuse("records_read_failed", f"note lookup: {type(exc).__name__}")


def note_text(event, item, key, refusal):
    """One strict, harness-only envelope for pending and human attestations."""
    if (getattr(event, "kind", None) != "item.note"
            or type(getattr(event, "payload_version", None)) is not int
            or event.payload_version != 1
            or getattr(event, "item_id", None) != item
            or getattr(event, "idempotency_key", None) != key
            or getattr(event, "harness", None) != "merge-pr"
            or any(getattr(event, field, False) is not None for field in
                   ("actor", "session", "model", "channel", "provenance_class"))
            or type(getattr(event, "payload", None)) is not dict
            or set(event.payload) != {"text"}
            or type(event.payload["text"]) is not str):
        refuse(refusal, "invalid note envelope")
    return event.payload["text"]


def pending_context(event, item, key):
    text = note_text(event, item, note_key("pending", key), "substitution_pending_invalid")
    match = PENDING.fullmatch(text)
    if match is not None:
        if match[1] != key or match[3] == key.rsplit(":", 1)[1]:
            refuse("substitution_pending_invalid", "invalid pending text or binding")
        return PendingContext(1, key, "direct" if match[3] is None else "unrelated",
                              match[3], match[4], match[5])
    match = PENDING_V2.fullmatch(text)
    if match is None or match[1] != key or match[2] == match[5]:
        refuse("substitution_pending_invalid", "invalid pending text or binding")
    return PendingContext(2, key, "carry", *match.groups()[1:])


@lru_cache(maxsize=1)
def load_reader():
    """One reader instance, including its own Refusal class; loaded on first use."""
    return merge_pr_runs.load_reader()

@dataclass(frozen=True)
class ReceiptEvidence:
    """One authenticated raw receipt, including failed and correction sources."""
    event: object
    identity: tuple
    label: str
    data: bytes
    document: dict
    attachment: object
    attachment_identity: tuple
    family: str | None


@dataclass(frozen=True)
class SlotEvidence:
    slot: tuple
    sources: tuple
    effective: int


@dataclass(frozen=True)
class CarryHistory:
    """Evidence only: all raw receipts and every effective sibling, across heads."""
    receipts: tuple
    effective: tuple
    slots: tuple
    identity: tuple
    patches: tuple = ()


@dataclass(frozen=True)
class NativeProof:
    line: str
    history: tuple
    hardening: frozenset


def carry_settled(history):
    return (any(len(slot.sources) > 1 for slot in history.slots)
            or any(any(key in evidence.document for key in
                       ("settled_from", "adjudicated_from", "reparsed_from", "settle_open"))
                   for evidence in history.receipts))


def receipt_family(reader, doc):
    """The old reader's family of a receipt, or None. A failed review that never
    learned its served model takes its lane's family."""
    family = reader.family(doc.get("served_model"))
    if (family is None and doc.get("verdict") in reader.FAILED_VERDICTS
            and doc.get("served_model") is None):
        family = reader.LANE_FAMILY.get(doc.get("lane"))
    return family


def check_ci_metadata(label, doc):
    """The old reader's grammar for a receipt's CI fields; each may be absent."""
    def malformed(field):
        refuse("receipt_unparseable",
               f"{label} {field} is malformed; it takes a superseding receipt for the same "
               "lane, round and head, otherwise a new pull request")

    for field in ("ci_run_id", "skills_ci_run_id"):
        value = doc.get(field)
        if value is not None and not (type(value) is int and value > 0):
            malformed(field)
    if "ci_workflows" in doc:
        names = doc["ci_workflows"]
        # The elements are tested before set(), which needs them hashable.
        if (type(names) is not list or not all(name in ("CI", "Skills CI") for name in names)
                or len(set(names)) != len(names)):
            malformed("ci_workflows")
    if "ci_first" in doc and type(doc["ci_first"]) is not bool:
        malformed("ci_first")


def slot_newest(history):
    """The highest-id event of each (lane, round, head) slot."""
    return tuple({(e.payload["lane"], e.payload["round"], e.payload["head"]): e
                  for e in sorted(history, key=lambda e: e.id)}.values())


def complete_winners(effective):
    """The slot winners whose review ran to a verdict; the caller picks the head."""
    return tuple(e for e in effective
                 if e.payload["verdict"] in ("approved", "changes_requested"))


def carry_entries(history):
    """Adapt authenticated winners without filtering failed reviews or copying docs."""
    reader = load_reader()
    entries = []
    for evidence in history.effective:
        doc = evidence.document
        family = receipt_family(reader, doc)
        if family is None:
            refuse("receipt_family_unrecognised", evidence.label)
        entries.append(dict(
            path=evidence.label, doc=doc, family=family, lane=evidence.event.payload["lane"],
            lane_present=True, directory_round=evidence.event.payload["round"],
            settled=any(k in doc for k in ("settled_from", "adjudicated_from")),
            settled_rounds={},
        ))
    peers = [(entry["lane"], entry["doc"]) for entry in entries]
    for entry in entries:
        entry["peers"] = peers
    return entries

@dataclass(frozen=True)
class _AskReceipt:
    """The two fields CountedRecords reads: the event and its verified bytes."""
    event: object
    data: bytes


class CountedRecords(RG.ledger_records.LedgerRecords):
    """Reuse vendored policy over an already authenticated, scope-bound carry set."""

    def __init__(self, inner, counted):
        self.inner, self.counted = inner, counted
        self.guard_patterns = inner.guard_patterns

    def _open(self, **kwargs):
        return self.inner._open(**kwargs)

    def _events(self, *args, **kwargs):
        return self.inner._events(*args, **kwargs)

    def standing(self, grant_id):
        return self.inner.standing(grant_id)

    def _second_family(self):
        return self.inner._second_family()

    def _deciding(self, lg, subject, item, *, verified_documents=None):
        if verified_documents is not None:
            verified_documents.update((e.event.id, e.data) for e in self.counted)
        return tuple(e.event for e in self.counted)


class SettlingRecords(RG.ledger_records.LedgerRecords):
    """Document-bound settlement over the pinned records port.

    A settled receipt counts only when every turn it names (`lane_probe`,
    `lane_probe.second`, `settle_open`) has exactly one `role="other"` document
    on the item whose sha256 equals that turn's `output_sha256`, whose bytes
    verify in this call (inline or by path, status ok), and which carries no
    `credential_override`. That holds for a settlement at any head: stale-head
    slots that hold a `settled_from` are supersedes-checked and `check_slot`'d
    locally, and are not added to the `slots` or `effective` this returns.
    `settled_lanes` and `settlements` still come from `effective` only.

    Not checked: `probe-run` output digests and `quote` hashes, and who wrote
    the receipt document (the trust root is unchanged). A group settlement is
    still refused by `check_slot`. An output that cannot be attached, a
    stale-head settlement that fails `check_slot`, and a placed file that no
    longer hashes right each refuse at every later head; the way out of the
    first two is a new pull request, and of the third is removing that file
    by hand and rerunning the writer.

    Seven of the old reader's refusals are applied here, under its names.
    On every path, the newest receipt of each (lane, round, head) slot of the
    pull request refuses receipt_lane_unknown, receipt_lane_family_mismatch or
    receipt_family_unrecognised; only a same-slot re-run of a failed attempt
    clears one, otherwise a new pull request does. The same receipts refuse
    receipt_unparseable for a malformed CI field (check_ci_metadata); a
    superseding receipt for the same slot clears it, otherwise a new pull
    request does. Another pull request's receipts are not read for it.
    On the direct path, every completed slot winner at the head also refuses
    receipt_findings_unparseable, receipt_contradictory or
    receipt_tier_invalid; a new head and a re-review clear those.
    open_bugs, hardening and hardening_sources ask every effective complete
    receipt at the current head, every round and lane, counted receipts first.

    The tier floor (MergePrRecords._floor) runs on the receipts stage only. On
    the direct path it asks every completed slot winner at the head, counted
    receipts first, then head_rounds. For a round below what the diff needs it
    refuses by the old reader's names: receipt_tier_below_diff,
    receipt_tier_effort_below, receipt_tier_thinking_below,
    receipt_tier_model_mismatch or receipt_changed_files_mismatch. A new head
    and a re-review clear those; a later round at the same head does not.
    """

    def _authenticate(self, lg, item, events, history, data):
        """Shared historical writer/document and selected-slot authentication."""
        documents = {e.id: RG.receipt_document.parse_document(data[e.id]) for e in history}
        peers = RG.receipt_cells.ReceiptPeers(
            [(e.payload["lane"], documents[e.id]) for e in history],
            history, lambda event: documents[event.id])
        slots = {}
        for event in events:
            p = event.payload
            slot = (p["lane"], p["round"], p["head"])
            chain = slots.setdefault(slot, [])
            prior = chain[-1] if chain else None
            if ((prior is None and "supersedes" in p)
                    or (prior is not None and p.get("supersedes") != prior.id)):
                refuse("receipt_supersedes_invalid", str(event.id))
            chain.append(event)

        effective = []
        for (lane, round_, head), chain in slots.items():
            earlier = [documents[e.id] for e in history if e.payload["lane"] == lane
                       and e.payload["round"] < round_ and e.payload["head"] != head]
            # Singletons and nonwinning rounds are as authoritative as winners.
            effective.append(RG.settlement.check_slot(chain, documents, earlier))
        # Stale-head slots that hold a settled_from are judged here and nowhere
        # else: nothing from this pass is added to slots or effective.
        stale = {}
        for event in history:
            payload = event.payload
            slot = (payload["lane"], payload["round"], payload["head"])
            if slot in slots:
                continue
            stale.setdefault(slot, []).append(event)
        for slot, chain in stale.items():
            chain.sort(key=lambda event: event.id)
            if not any("settled_from" in documents[event.id] for event in chain):
                continue
            prior = None
            for event in chain:
                payload = event.payload
                if ((prior is None and "supersedes" in payload)
                        or (prior is not None and payload.get("supersedes") != prior.id)):
                    refuse("receipt_supersedes_invalid", str(event.id))
                prior = event
            lane, round_, head = slot
            earlier = [documents[event.id] for event in history if event.payload["lane"] == lane
                       and event.payload["round"] < round_ and event.payload["head"] != head]
            RG.settlement.check_slot(chain, documents, earlier)


        reader = load_reader()
        attachments = RG.ledger_runtime.ledger_module("verbs.doc").item_documents(lg, item)
        bound_attachments = {}
        newest = {e.id for e in slot_newest(history)}
        for event in history:
            p = event.payload
            matches = [e for e in attachments if e.payload.get("role") == "review-receipt"
                       and e.payload.get("sha256") == p["doc_sha256"]]
            if len(matches) != 1 or matches[0].id >= event.id or "path" in matches[0].payload:
                refuse("receipt_doc_binding_invalid", str(event.id))
            bound_attachments[event.id] = matches[0]
            derived = RG.receipt_document.derive_document(
                data[event.id], peers=peers, guard_patterns=self.guard_patterns)
            # Reuse the real writer's resolution of prior, carried, adjudication
            # and supersedes links. Only earlier events may bind a receipt.
            expected = RG.receipt_writer.prepare_receipt(
                derived, data[event.id], [e for e in history if e.id < event.id],
                base=p.get("base") if "imported_from" in p else derived.document.get("base"),
                imported_from=p.get("imported_from"), verified_documents=data,
                peers=peers, guard_patterns=self.guard_patterns)
            expected["doc_sha256"] = hashlib.sha256(data[event.id]).hexdigest()
            if expected != p:
                refuse("receipt_document_inconsistent", str(event.id))
            doc = derived.document
            original = f"pr-{doc['pr']}-{doc['lane']}-r{doc['round']}"
            # settled_from is exactly receipt and sha256. adjudicated_from is the
            # four keys `scripts/review adjudicate` writes: receipt and sha256, the
            # original's unparseable verdict, and its failure reason (a string, or
            # null when the failure named none). A settled sibling of an
            # adjudication copies its adjudicated_from, so the copy reads the same.
            for key in ("settled_from", "adjudicated_from"):
                if key not in doc:
                    continue
                link = doc[key]
                source = original + (
                    "-adjudicated" if key == "settled_from" and "adjudicated_from" in doc else "")
                expected = {"receipt": f"{source}/{reader.RECEIPT}", "sha256": link["sha256"]}
                typed = True
                if key == "adjudicated_from":
                    expected.update(verdict="unparseable", reason=link.get("reason"))
                    typed = expected["reason"] is None or type(expected["reason"]) is str
                if link != expected or not typed:
                    if key == "settled_from":
                        refuse("receipt_settlement_invalid", f"{event.id} source_name")
                    refuse("receipt_adjudication_invalid", f"{event.id} source_name")
            if event.id not in newest:
                continue
            check_ci_metadata(f"ledger:{event.id}", doc)
            label, lane, model = f"ledger:{event.id}", doc["lane"], doc.get("served_model")
            if lane not in reader.LANE_FAMILY:
                refuse("receipt_lane_unknown", f"{label} lane={lane!r}")
            family = receipt_family(reader, doc)
            if family is not None and family != reader.LANE_FAMILY[lane]:
                refuse("receipt_lane_family_mismatch", f"{label} lane={lane} served_model={model}")
            if family is None:
                refuse("receipt_family_unrecognised", f"{label} served_model={model!r}")


        def turn(record, directory, prior, output, event):
            lane = record["lane"]
            if (lane not in reader.SETTLE_LAUNCH_KINDS
                    or record["launch_kind"] != reader.SETTLE_LAUNCH_KINDS[lane]
                    or reader.family(record["served_model"]) != reader.LANE_FAMILY[lane]
                    or record["output_path"] != output(directory, prior)):
                refuse("receipt_settlement_invalid", f"{event.id} turn_metadata")
            digest = record["output_sha256"]
            matches = [attached for attached in attachments
                       if attached.payload.get("role") == "other"
                       and attached.payload.get("sha256") == digest]
            if len(matches) != 1:
                refuse("receipt_settlement_invalid",
                       f"{event.id} output_missing" if not matches else f"{event.id} output_altered")
            evidence = matches[0]
            if evidence.payload.get("credential_override"):
                refuse("receipt_settlement_invalid", f"{event.id} output_credential_override")
            try:
                RG.ledger_runtime.ledger_module("verbs.doc").verified_content(evidence, self.root)
            except RG.ledger_runtime.ledger_module("verbs").CliError:
                refuse("receipt_settlement_invalid", f"{event.id} output_altered")

        def bind_turns(event):
            doc = documents[event.id]
            if "settled_from" not in doc:
                return
            directory = f"pr-{doc['pr']}-{doc['lane']}-r{doc['round']}-settled"
            for key in RG.settlement.LISTS:
                for entry in doc.get(key, []):
                    settle = entry.get("settle", {}) if isinstance(entry, dict) else {}
                    if not isinstance(settle, dict) or settle.get("kind") != "lane-probe":
                        continue
                    probe = settle["lane_probe"]
                    turn(probe, directory, settle["prior"], reader.settle_lane_output, event)
                    if "second" in probe:
                        turn(probe["second"], directory, settle["prior"],
                             reader.settle_lane_second_output, event)
            for record in doc.get("settle_open", []):
                turn(record, directory, record["prior"], reader.settle_lane_output, event)

        settled_lanes, settlements = set(), []
        for event in effective:
            if "settled_from" not in documents[event.id]:
                continue
            settled_lanes.add(event.payload["lane"])
            settlements.append(event.id)
        for event in history:
            bind_turns(event)


        return documents, slots, effective, settlements, settled_lanes, bound_attachments, peers

    def _deciding(self, lg, subject, item, *, verified_documents=None):
        # Keep the direct path's current-read and refusal precedence unchanged.
        self.settlements_used = ()
        self.winners = ()
        data = {}
        events = self._events(lg, subject, item, verified_documents=data)
        if not events:
            refuse("receipts_missing", subject.url)
        history = self._events(lg, subject, item, current=False, verified_documents=data)
        documents, _, effective, settlements, settled_lanes, _, peers = self._authenticate(
            lg, item, events, history, data)
        lanes = {}
        for event in effective:
            lane = event.payload["lane"]
            if lane not in lanes or event.payload["round"] > lanes[lane].payload["round"]:
                lanes[lane] = event
        for event in effective:
            p = event.payload
            if p["lane"] in settled_lanes and p["round"] < lanes[p["lane"]].payload["round"]:
                derived = RG.receipt_document.derive_document(
                    data[event.id], peers=peers, guard_patterns=self.guard_patterns)
                if (p["verdict"] not in ("approved", "changes_requested")
                        or derived.fields["open_bugs"] or derived.harden_ids):
                    refuse("receipt_earlier_round_unresolved", str(event.id))
        for event in lanes.values():
            p = event.payload
            if p["changed_files_sha256"] != subject.files_sha256:
                refuse("receipt_files_mismatch", str(event.id))
            if p["verdict"] == "changes_requested" and not p["findings"]:
                refuse("receipt_changes_requested_empty", str(event.id))
        counted = tuple(e for e in lanes.values()
                        if e.payload["verdict"] in ("approved", "changes_requested"))
        if len(counted) < 2:
            refuse("receipts_insufficient", "two distinct deciding lanes are required")
        reader = load_reader()
        for event in effective:
            if event.payload["verdict"] in reader.FAILED_VERDICTS:
                refuse("receipt_not_approved", str(event.id))
        # Every completed winner at the head, not only each lane's highest round.
        # The old reader's peers are one document per slot, across all heads.
        winners = complete_winners(effective)
        slot_peers = [(e.payload["lane"], documents[e.id]) for e in slot_newest(history)]
        successors = [(e.payload["lane"], documents[e.id]) for e in winners]
        call = MergePrRecords._reader_call
        for event in winners:
            label, doc = f"ledger:{event.id}", documents[event.id]
            call(reader, "rubric_harden", label, doc, doc["open_bugs"])
            # The old reader checks this inline, so there is no function to call.
            if event.payload["verdict"] == "changes_requested" and not any(doc["cells"].values()):
                refuse("receipt_contradictory",
                       f"{label} (changes_requested with no block, harden or nit finding)")
            call(reader, "refuse_cell_contradictions", label, doc, event.payload["lane"],
                 slot_peers, "settled_from" in doc, superseding_peers=successors)
            call(reader, "tier_of_receipt", doc)
        if verified_documents is not None:
            verified_documents.update(data)
        self.settlements_used = tuple(sorted(settlements))
        self.winners = winners
        return counted

    def _ask_events(self, counted):
        """Counted receipts first, then every other winner _deciding published."""
        seen = {event.id for event in counted}
        return tuple(counted) + tuple(event for event in self.winners if event.id not in seen)

    def _ask_view(self, counted, verified, additional=()):
        return CountedRecords(self, tuple(
            _AskReceipt(event, verified[event.id]) for event in self._ask_events(counted)) + additional)

    def _ask(self, subject, item, method, additional=()):
        with self._open() as lg:
            verified = {}
            counted = self._deciding(lg, subject, item, verified_documents=verified)
            view = self._ask_view(counted, verified, additional)
        return getattr(view, method)(subject, item)

    def head_rounds(self, subject, item, counted):
        """(event id, payload) of each completed winner at the head that counted lacks.

        counted is the (event id, payload) pairs of the caller's receipts token.
        The winners are read afresh on every call, so a round recorded since that
        token was read is returned even when it would be counted now.
        """
        seen = {event_id for event_id, _ in counted}
        with self._open() as lg:
            self._deciding(lg, subject, item)
            return tuple((event.id, event.payload)
                         for event in self.winners if event.id not in seen)

    def open_bugs(self, subject, item):
        return self._ask(subject, item, "open_bugs")

    def hardening(self, subject, item, *, additional=()):
        return self._ask(subject, item, "hardening", additional)

    def carry_history(self, subject, item):
        """Reread exact-subject evidence without a same-head family/count floor.

        No selection, policy, grant or document cache; identities include raw
        canonical payloads and attachments, not just the greatest event id.
        Slot ownership retains correction sources independently of winners.
        """
        with self._open() as lg:
            data = {}
            history = self._events(lg, subject, item, current=False, verified_documents=data)
            documents, slots, effective, _, _, attachments, _ = self._authenticate(
                lg, item, history, history, data)
            identity = RG.ledger_records._identity
            reader = load_reader()
            entries = tuple(ReceiptEvidence(
                event, identity(event), f"ledger:{event.id}", data[event.id], documents[event.id],
                attachments[event.id], identity(attachments[event.id]),
                reader.family(documents[event.id].get("served_model"))) for event in history)
            by_id = {entry.event.id: entry for entry in entries}
            ownership = tuple(SlotEvidence(slot, tuple(e.id for e in chain), winner.id)
                              for (slot, chain), winner in zip(slots.items(), effective))
            digests = {e.document.get("reviewed_patch_sha256") for e in entries
                       if isinstance(e.document.get("reviewed_patch_sha256"), str)
                       and DIGEST.fullmatch(e.document["reviewed_patch_sha256"])}
            patches = tuple((digest, patch_document(RG, lg, item, self.root, digest))
                            for digest in sorted(digests))
            return CarryHistory(
                entries, tuple(by_id[e.id] for e in effective), ownership,
                (tuple((e.identity, e.attachment_identity) for e in entries), ownership, patches),
                patches)

    def hardening_sources(self, subject, item):
        """Inspect the inner hardening stage without requiring its children.

        Only the pinned hardening token proves coverage. Source inventory
        identifies existing tickets for recipes, never qualifying children.
        The asks use every published current-head winner, counted receipts
        first, not only each lane's highest round.
        Parity tests exercise both on the same ledger.
        Entries retain receipt order, including repeated origins across lanes.
        """
        with self._open() as lg:
            verified_documents = {}
            counted = self._deciding(lg, subject, item, verified_documents=verified_documents)
            # _deciding guarantees event/document equality, refusing
            # receipt_document_inconsistent before this derivation.
            entries = []
            existing = None
            for event in self._ask_events(counted):
                harden_ids = RG.receipt_document.project_document(
                    verified_documents[event.id], guard_patterns=self.guard_patterns).harden_ids
                if not harden_ids:
                    continue
                if existing is None:
                    existing = {}
                    for row in lg.items():
                        child = row["item_id"]
                        created = lg.events(item_id=child, kind="item.created")[0]
                        existing[created.payload.get("source")] = child
                # The port stops at the first missing finding. Ask separately
                # per receipt so missing tickets don't mask other receipts.
                receipt = _AskReceipt(event, verified_documents[event.id])
                try:
                    _, evidence, _ = CountedRecords(self, (receipt,)).hardening(subject, item)
                except Refusal as exc:
                    if exc.name != "hardening_missing":
                        raise
                    missing = exc
                    evidence = ()
                children = {origin: tuple(child for child, _ in matches)
                            for origin, _, matches in evidence}
                for finding in event.payload["findings"]:
                    if finding["id"] not in harden_ids:
                        continue
                    finding_id, _ = self._root_finding(lg, subject, item, event, finding)
                    source = f"{item}:harden:{finding_id}"
                    ticket = existing.get(source)
                    if not evidence and ticket is not None and ticket not in subject.items:
                        # No partial token: never guess at another finding's
                        # coverage, or prescribe a move for an already linked
                        # child the ledger rejected.
                        if finding_id != missing.detail or self._parent(lg, ticket) == item:
                            raise missing
                    entries.append(dict(finding_id=finding_id, source=source,
                                        children=children.get(finding_id, ()), existing_item=ticket))
            return tuple(entries)



class LedgerSide:
    """Independent, lazy reads of the admitted database; no inner private state."""

    def __init__(self, inner):
        self.inner = inner

    @contextmanager
    def _open(self, *, write=False):
        paths = self.inner.database_paths()
        try:
            store = RG.ledger_runtime.ledger_module("store")
            with (store.open_ledger(paths.database, create=False) if write
                  else store.open_ledger_readonly(paths.database)) as lg:
                yield lg, paths
        except Refusal:
            raise
        except Exception as exc:
            refuse("records_read_failed", f"ledger side: {type(exc).__name__}")

    def document(self, item, sha):
        with self._open() as (lg, paths):
            doc = RG.ledger_runtime.ledger_module("verbs.doc")
            matches = [e for e in doc.item_documents(lg, item)
                       if e.payload.get("role") == "review-receipt"
                       and e.payload.get("sha256") == sha]
            if not matches:
                refuse("receipt_doc_missing", sha)
            event = matches[-1]
            if "path" in event.payload:
                refuse("receipt_doc_not_inline", sha)
            try:
                return doc.verified_content(event, doc.document_root(paths.database))
            except RG.ledger_runtime.ledger_module("verbs").CliError:
                refuse("receipt_doc_altered", sha)

    def receipt_heads(self, subject, item):
        """All exact-subject receipt identities, including failed/new-version events."""
        with self._open() as (lg, _):
            return [(e.id, e.payload_version, e.payload.get("head"))
                    for e in lg.events(item_id=item, kind="review.receipt")
                    if e.payload.get("repo") == subject.repo
                    and e.payload.get("pr") == subject.number]

    def receipt_ids(self, subject, item):
        return [event_id for event_id, _, _ in self.receipt_heads(subject, item)]

    def event_by_key(self, key):
        with self._open() as (lg, _):
            return lg.event_by_key(key)

    def is_loop_managed(self, item):
        with self._open() as (lg, _):
            return lg.is_loop_managed(item)

    def note(self, item, text, key):
        with self._open(write=True) as (lg, _):
            lg.append(kind="item.note", item_id=item, payload={"text": text},
                      idempotency_key=key, harness="merge-pr")


class MergePrRecords:
    """Only add refusals, except the explicitly tagged unrelated-head substitution.

    Proofs and the bound file tier are memoized; ledger answers and newest ids
    never are. Only the intent creator (write_intent) and a guarded retry
    (resume_intent) append pending. Finish reads that immutable context, not a
    local decision or a reconstructed receipt.
    """

    def __init__(self, inner, *, read_files, prover=None, ledger=None, err,
                 items=(), decisions_runner=None, harness="merge-pr"):
        self.inner, self.read_files, self.prover, self.err = inner, read_files, prover, err
        self.ledger = LedgerSide(inner) if ledger is None else ledger
        # The --items list the decisions guard reads; the default refuses.
        self.items = tuple(items)
        # runner(argv) -> CompletedProcess with byte streams (merge_pr_decisions' contract).
        self.decisions_runner = decisions_runner
        self.harness = harness
        self._proofs, self._tiers, self._marks = {}, {}, {}
        # Pending-binding state: successful receipts decisions bound to item and key.
        self._carry_subjects = {}
        self._pending_bindings = {}
        self._printed = False

    def database_paths(self):
        return self.inner.database_paths()

    def item(self, subject):
        return self.inner.item(subject)

    def standing(self, grant_id):
        return self.inner.standing(grant_id)

    def round_cap(self, subject, item):
        return self.inner.round_cap(subject, item)

    def merge_state(self, item, key):
        return self.inner.merge_state(item, key)

    def approval_decision(self, item, key) -> ApprovalDecision:
        """Project the receipts binding; only pending notes authorize completion."""
        checked_key(key)
        binding = self._pending_bindings.get((item, key))
        if binding is None:
            refuse("substitution_context_unseen", key)
        bound_item, bound_key, approved, conditions, base_oid, *carry = binding
        if bound_item != item or bound_key != key:
            refuse("substitution_key_mismatch", key)
        return ApprovalDecision(item, key, approved or key.rsplit(":", 1)[1], conditions,
                                base_oid, CarryDecision(*carry) if carry else None)

    def decisions(self, item, key):
        """merge-pr.sh's decisions guard over the receipts decision bound to item and key.

        Reads every listed item at the bound approved head (the head itself on
        the direct path) and, for a carry, at the carried head too. Status ok
        passes; every other answer refuses by the old guard's names. A reader
        failure refuses merge_pr_decisions_guard_failed.
        """
        checked_key(key)
        decision = self._pending_bindings.get((item, key))
        if decision is None:
            refuse("substitution_context_unseen", key)
        _, _, approved, _, _, *carry = decision
        head = key.rsplit(":", 1)[1]
        carried = carry[1] if carry else ""
        try:
            result = merge_pr_decisions.check_decisions(
                str(DECISIONS_HELPER), self.items, approved or head, carried, self.harness,
                self.decisions_runner or merge_pr_decisions._run)
            status, who, at, detail, carried_at = result
        except Exception as exc:
            refuse("merge_pr_decisions_guard_failed", f"evaluator_failed: {type(exc).__name__}")
        if status == "ok":
            return
        if carried_at:
            refuse("merge_pr_decisions_carry_mismatch", f"{who} approved={at} carried={carried_at}")
        if status == "unreviewed":
            refuse("merge_pr_decisions_unreviewed", f"{who} head={at}: {detail}")
        refuse("merge_pr_decisions_guard_failed", f"{who}: {detail}" if who else str(detail))

    def bound_decisions(self, key):
        """The check verb's decisions guard: the one receipts decision bound to key."""
        bound = [item for item, bound_key in self._pending_bindings if bound_key == key]
        if len(bound) != 1:
            refuse("merge_pr_decisions_guard_failed",
                   f"{len(bound)} receipts decisions bound to {key}")
        self.decisions(bound[0], key)

    def write_intent(self, item, key):
        return self._guarded_intent(item, key, self.inner.write_intent)

    def resume_intent(self, item, key):
        """A retry of a started key: the first call's guard and note, no new intent."""
        return self._guarded_intent(item, key, self.inner.resume_intent)

    def _guarded_intent(self, item, key, record):
        """Binding and decisions guard, then record(item, key), then the pending note."""
        checked_key(key)
        decision = self._pending_bindings.get((item, key))
        if decision is None:
            refuse("substitution_context_unseen", key)
        bound_item, bound_key, approved, conditions, base_oid, *carry = decision
        if bound_item != item or bound_key != key:
            refuse("substitution_key_mismatch", key)
        # Before the inner call: a refusal here exits 2 with no merge call and no ledger write.
        self.decisions(item, key)
        if carry:
            kind, carried, evidence = carry
            text = (f"merge-pr: merge pending v=2 key={key} mode=carry "
                    f"approved={approved} conditions={conditions} base_oid={base_oid} "
                    f"carried={carried} carry_delta={kind} evidence_sha256={evidence}")
        else:
            mode = ("direct" if approved is None else
                    f"unrelated approved={approved} conditions={conditions} base_oid={base_oid}")
            text = f"merge-pr: merge pending v=1 key={key} mode={mode}"
        answer = record(item, key)
        try:
            self.ledger.note(item, text, note_key("pending", key))
        except Exception as exc:
            refuse("substitution_pending_unwritten", type(exc).__name__)
        return answer

    def write_finished(self, item, key, merge_commit):
        checked_key(key)
        if type(merge_commit) is not str or SHA.fullmatch(merge_commit) is None:
            refuse("substitution_commit_invalid", "expected lowercase 40-hex merge commit")
        event = read_event(self.ledger, note_key("pending", key))
        if event is None:
            refuse("substitution_pending_missing", key)
        context = pending_context(event, item, key)
        if context.approved is not None:
            if context.version == 2:
                text = (f"merge-pr: carry substitution v=2 key={context.key} mode={context.mode} "
                        f"approved={context.approved} conditions={context.conditions} "
                        f"base_oid={context.base_oid} carried={context.carried} "
                        f"carry_delta={context.carry_delta} evidence_sha256={context.evidence_sha256} "
                        f"merge_commit={merge_commit}")
                confirmation_key = f"merge-pr-records:carry:{key}:{merge_commit}"
            else:
                text = (f"merge-pr: unrelated-update substitution key={key} approved={context.approved} "
                        f"conditions={context.conditions} base_oid={context.base_oid} merge_commit={merge_commit}")
                confirmation_key = f"merge-pr-records:substitution:{key}:{merge_commit}:{context.approved}"
            try:
                self.ledger.note(item, text, confirmation_key)
            except Exception as exc:
                refuse("substitution_note_unwritten",
                       f"approved={context.approved} merge_commit={merge_commit}: {type(exc).__name__}")
        return self.inner.write_finished(item, key, merge_commit)

    def close_items(self, items, url, head):
        return None

    def receipts(self, subject, item):
        return self._answer("receipts", subject, item)

    def open_bugs(self, subject, item):
        return self._answer("open_bugs", subject, item)

    def hardening(self, subject, item):
        return self._answer("hardening", subject, item)

    def _refused_proof(self, reason):
        # An evaluator may return multiple lines on failure; stderr stays one line.
        self.err.write("unrelated_update_refused: " + " ".join(str(reason).splitlines()) + "\n")

    def _proof(self, subject, history, *, allow_head=False):
        key = (subject.url, subject.head, subject.files_sha256,
               hashlib.sha256(repr(history.identity).encode()).hexdigest(), allow_head)
        if key in self._proofs:
            return self._proofs[key]
        try:
            text = self.prover(subject)
        except Exception as exc:
            self._refused_proof(f"a evaluator_failed: {type(exc).__name__}")
            return None
        # Shadow replay has only the historical line. Live proofs also bind
        # their selection to the exact authenticated history behind this key.
        obligations = frozenset()
        if isinstance(text, NativeProof):
            if text.history != history.identity:
                refuse("substitution_recheck_disagrees", subject.url)
            obligations, text = text.hardening, text.line
        if isinstance(text, str) and text.endswith("\n"):
            text = text[:-1]
        match = PROOF.fullmatch(text) if isinstance(text, str) and "\n" not in text else None
        if match is None:
            self._refused_proof(text if isinstance(text, str) else "substitution_line_invalid")
            return None
        approved, head, conditions, base, base_oid, digest, suffix, kind, carried = match.groups()
        for actual, expected, why in (
            (head, subject.head, "head"), (digest, subject.files_sha256, "files_sha256"),
            (base, subject.base, "base"),
        ):
            if actual != expected:
                self._refused_proof(f"substitution_unbound: {why}")
                return None
        if approved == subject.head and not (allow_head and kind is not None):
            self._refused_proof("substitution_unbound: approved is the head")
            return None
        if suffix == " single_family_docs":
            refuse("substitution_single_family_docs_refused", subject.url)
        if carried == approved:
            self._refused_proof("substitution_unbound: carried is approved")
            return None
        proof = (approved, conditions, base_oid, kind, carried, obligations)
        self._proofs[key] = proof
        return proof

    @staticmethod
    def _identities(token):
        if type(token) is not tuple or len(token) != 3 or type(token[0]) is not tuple or not token[0]:
            refuse("records_token_unrecognized", "expected counted receipt identities")
        result = []
        for ident in token[0]:
            if (type(ident) is not tuple or len(ident) != 4 or type(ident[0]) is not int
                    or ident[1] != "review.receipt" or type(ident[2]) is not int
                    or ident[2] != 1 or type(ident[3]) is not str):
                refuse("records_token_unrecognized", "invalid review.receipt identity")
            try:
                payload = json.loads(ident[3])
                sha = payload.get("doc_sha256") if type(payload) is dict else None
                if type(sha) is not str or DIGEST.fullmatch(sha) is None:
                    raise ValueError("doc_sha256")
            except (ValueError, RecursionError):
                refuse("records_token_unrecognized", "invalid receipt payload or doc_sha256")
            result.append((ident[0], payload))
        return result

    @staticmethod
    def _reader_call(reader, method, *args, **kwargs):
        try:
            return getattr(reader, method)(*args, **kwargs)
        except reader.Refusal as exc:
            name, _, detail = str(exc).partition(": ")
            refuse(name, detail)

    def _floor(self, subject, item, counted, *, carried=None, earlier=()):
        try:
            reader = load_reader()
            if subject.files_sha256 not in self._tiers:
                try:
                    raw, count = self.read_files(subject)
                except Exception as exc:
                    refuse("tier_files_unreadable", type(exc).__name__)
                paths = self._reader_call(reader, "compare_file_paths", raw, count)
                if RG.github.files_digest(paths) != subject.files_sha256:
                    refuse("tier_files_unbound", subject.files_sha256)
                self._tiers[subject.files_sha256] = self._reader_call(reader, "diff_tier", paths)
            required, culprits = self._tiers[subject.files_sha256]
            families = set()
            for position, (event_id, payload) in enumerate((*counted, *earlier)):
                label = f"ledger:{event_id}"
                data = self.ledger.document(item, payload["doc_sha256"])
                if type(data) is not bytes or hashlib.sha256(data).hexdigest() != payload["doc_sha256"]:
                    refuse("receipt_doc_altered", label)
                doc = RG.receipt_document.parse_document(data)
                if any(doc.get(source) != payload.get(target) for source, target in (
                        ("reviewed_head", "head"), ("tier", "tier"), ("lane", "lane"))):
                    refuse("receipt_document_inconsistent", label)
                fam = reader.family(doc.get("served_model"))
                if fam is None:
                    refuse("receipt_family_unrecognised", label)
                self._reader_call(reader, "refuse_below_tier", label, doc, fam,
                                  required, culprits,
                                  None if payload["head"] == carried else subject.files_sha256)
                # An earlier round is floored but never supplies a family.
                if position < len(counted):
                    families.add(fam)
            if not {"claude", "gpt"}.issubset(families):
                refuse("receipt_one_family_only",
                       f"have {','.join(sorted(families)) or 'none'}, "
                       f"need claude and gpt on {subject.head}")
        except Refusal:
            raise
        except Exception as exc:
            refuse("records_read_failed", f"tier floor: {type(exc).__name__}")

    def _newest(self, subject, item, counted):
        try:
            ids = self.ledger.receipt_ids(subject, item)
            if not ids or any(type(i) is not int for i in ids):
                refuse("records_token_unrecognized", "expected receipt event ids")
            newest = max(ids)
            if newest not in {event_id for event_id, _ in counted}:
                refuse("substitution_newer_receipt", str(newest))
        except Refusal:
            raise
        except Exception as exc:
            refuse("records_read_failed", f"newest receipt: {type(exc).__name__}")

    def _record_receipts_decision(self, subject, item, approved=None, conditions=None, base_oid=None):
        key = RG.records.merge_key(subject.repo, subject.number, subject.head)
        # Sole writer of both maps: substituted marks and pending bindings move
        # together; direct receipts remove the mark but retain an explicit binding.
        if approved is None:
            self._marks.pop(key, None)
        else:
            self._marks[key] = (item, approved, conditions, base_oid)
        self._pending_bindings[item, key] = (item, key, approved, conditions, base_oid)

    @staticmethod
    def _carry_hint(subject, history):
        entries = carry_entries(history)
        for evidence, entry in zip(history.effective, entries):
            p = evidence.event.payload
            if (p["head"] != subject.head or p["round"] < 2
                    or entry["doc"].get("round_order") != "enforced"):
                continue
            previous = [e for e in history.effective
                        if e.event.payload["lane"] == p["lane"]
                        and e.event.payload["round"] == p["round"] - 1]
            if (len(previous) == 1 and p.get("prior_receipt") == previous[0].event.id
                    and any(e["family"] != entry["family"]
                            and e["doc"]["reviewed_head"] != subject.head for e in entries)):
                return True
        return False

    def _carry_answer(self, method, subject, item, history, proof, original):
        approved, conditions, base_oid, kind, carried, obligations = proof
        if carry_settled(history):
            refuse("carry_settlement_unsupported", subject.url)
        entries = carry_entries(history)
        by_id = {e.event.id: entry for e, entry in zip(history.effective, entries)}
        current = [e for e in history.effective if e.event.payload["head"] == approved]
        families = {by_id[e.event.id]["family"] for e in current}
        if len(families) != 1:
            refuse("carry_binding_invalid", "re-review must have one family")
        family = next(iter(families))
        carried_set = [e for e in history.effective
                       if e.event.payload["head"] == carried
                       and by_id[e.event.id]["family"] != family]
        later_rounds = {}
        for e in current:
            if e.document.get("round_order") == "enforced":
                p = e.event.payload
                later_rounds[p["lane"]] = max(later_rounds.get(p["lane"], 0), p["round"])
        # D: only a later enforced round in the same lane at approved replaces
        # a carried-head receipt. Approval-family selection never limits vetoes.
        veto_receipts = tuple(sorted(
            (e for e in history.effective
             if e.event.payload["head"] in (approved, carried)
             and not (e.event.payload["head"] == carried
                      and e.event.payload["round"] < later_rounds.get(e.event.payload["lane"], 0))),
            key=lambda e: e.event.id))
        if not carried_set:
            refuse("receipt_one_family_only", "no other-family carried approval")
        previous = {e.event.id: e for e in history.effective}
        if not any(
            e.event.payload["round"] >= 2 and e.document.get("round_order") == "enforced"
            and (prior := previous.get(e.event.payload.get("prior_receipt"))) is not None
            and prior.event.payload["lane"] == e.event.payload["lane"]
            and prior.event.payload["round"] == e.event.payload["round"] - 1
            and prior.document.get("round_order") == "enforced"
            and prior.event.payload["head"] != approved
            for e in current
        ):
            refuse("carry_binding_invalid", "re-review has no effective previous round")
        counted = tuple(sorted((*current, *carried_set), key=lambda e: e.event.id))
        if any(e.document.get("verdict") != "approved" or e.document.get("open_bugs") != 0
               for e in veto_receipts):
            refuse("carry_receipt_not_clean", subject.url)
        if kind != "none" and (family != "claude"
                               or {by_id[e.event.id]["family"] for e in carried_set} != {"gpt"}):
            refuse("carry_delta_family_invalid", subject.url)
        # Approval policy keeps the pair; BUGs read D. Hardening also binds
        # obligations from replaced rounds at either substituted head.
        policy_receipts = (tuple(e for e in history.effective
                                 if e.event.payload["head"] in (approved, carried)
                                 or e.identity in obligations)
                           if method == "hardening" else
                           veto_receipts if method == "open_bugs" else counted)
        view = CountedRecords(self.inner, policy_receipts)
        answer = getattr(view, method)(subject, item)
        if method == "receipts":
            if answer[2] is not None:
                refuse("substitution_exception_refused", subject.url)
            identities = self._identities(answer)
            self._newest(subject, item, identities)
            self._floor(subject, item, identities, carried=carried)
            self._record_receipts_decision(subject, item, approved, conditions, base_oid)
            key = RG.records.merge_key(subject.repo, subject.number, subject.head)
            evidence = hashlib.sha256(json.dumps(
                [e.identity for e in counted], sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            self._pending_bindings[item, key] += (kind, carried, evidence)
            self._carry_subjects[subject.url, subject.head, subject.files_sha256] = (proof, original)
        if not self._printed:
            suffix = "" if kind == "none" else f" carry_delta={kind} carried={carried}"
            self.err.write(f"unrelated_update_accepted: approved={approved} head={subject.head} "
                           f"conditions={conditions}{suffix}\n")
            self._printed = True
        return ("merge-pr-records/carry", approved, conditions, base_oid, kind, carried, answer)

    def _answer(self, method, subject, item):
        subject_key = (subject.url, subject.head, subject.files_sha256)
        carry = self._carry_subjects.get(subject_key)
        if carry is not None:
            previous, original = carry
            history = self.inner.carry_history(subject, item)
            proof = self._proof(subject, history, allow_head=previous[0] == subject.head)
            if proof is None:
                raise original
            if proof != previous:
                refuse("substitution_recheck_disagrees", subject.url)
            return self._carry_answer(method, subject, item, history, proof, original)
        try:
            answer = getattr(self.inner, method)(subject, item)
            if method == "receipts":
                counted = self._identities(answer)
                self._floor(subject, item, counted,
                            earlier=self.inner.head_rounds(subject, item, counted))
        except Refusal as original:
            if self.prover is None or original.name not in (
                    "receipts_missing", "receipts_insufficient", "receipt_one_family_only"):
                raise
            if original.name != "receipts_missing" and method != "receipts":
                raise
            history = self.inner.carry_history(subject, item)
            hint = original.name != "receipts_missing"
            if hint and not self._carry_hint(subject, history):
                raise
            proof = self._proof(subject, history, allow_head=hint)
            if proof is None:
                raise
            approved, conditions, base_oid, kind, carried, obligations = proof
            if hint and (kind is None or approved != subject.head):
                raise
            if kind is not None:
                return self._carry_answer(method, subject, item, history, proof, original)
            try:
                target = replace(subject, head=approved)
                if method == "hardening" and obligations:
                    additional = tuple(e for e in history.effective
                                       if e.event.payload["head"] != approved
                                       and e.identity in obligations)
                    answer = self.inner.hardening(target, item, additional=additional)
                else:
                    answer = getattr(self.inner, method)(target, item)
            except Refusal as exc:
                if exc.name == "hardening_missing":
                    raise
                if exc.name in ("receipts_insufficient", "receipt_one_family_only"):
                    self._refused_proof("substitution_carry_unbound")
                else:
                    self._refused_proof(f"a {exc.line()}")
                raise original
            if method == "receipts":
                counted = self._identities(answer)
                if answer[2] is not None:
                    refuse("substitution_exception_refused", subject.url)
                self._newest(subject, item, counted)
                self._floor(subject, item, counted)
            if not self._printed:
                self.err.write(f"unrelated_update_accepted: approved={approved} head={subject.head} "
                               f"conditions={conditions}\n")
                self._printed = True
            if method == "receipts":
                self._record_receipts_decision(subject, item, approved, conditions, base_oid)
            return ("merge-pr-records/unrelated", approved, conditions, base_oid, answer)
        if method == "receipts":
            self._record_receipts_decision(subject, item)
        return answer


def recovery_records(records, err):
    def unreachable(subject):
        raise AssertionError("recovery cannot read receipt files")
    return MergePrRecords(records, read_files=unreachable, prover=None, err=err)


def recover(argv, *, records, gh, store_check, out, err):
    return RG.recovery.run(
        argv, records=recovery_records(records, err), gh=gh,
        store_check=store_check, out=out, err=err)


def parse_human_recovery_args(argv):
    rest, key, confirmed = ["recover"], None, False
    index = 1
    while index < len(argv):
        flag = argv[index]
        if flag == "--key":
            if key is not None:
                refuse("human_recovery_arguments_invalid", "duplicate --key")
            if index + 1 >= len(argv) or argv[index + 1].startswith("--"):
                refuse("human_recovery_arguments_invalid", "--key requires a value")
            key = argv[index + 1]
            index += 2
        elif flag == "--confirm-merged":
            if confirmed:
                refuse("human_recovery_arguments_invalid", "duplicate --confirm-merged")
            confirmed = True
            index += 1
        else:
            rest.append(flag)
            index += 1
    if key is None:
        refuse("human_recovery_arguments_invalid", "--key is required")
    if not confirmed:
        refuse("human_recovery_arguments_invalid", "--confirm-merged is required")
    args = RG.grammar.parse_recovery_args(rest)
    if len(args.items) != 1:
        refuse("human_recovery_arguments_invalid", "exactly one PR-item is required")
    checked_key(key, "human_recovery_key_invalid")
    if key != RG.records.merge_key(args.pr.slug, args.pr.number, args.sha):
        refuse("human_recovery_key_mismatch", "key does not match URL/head")
    return args, key


def recover_human(argv, *, records, gh, store_check, out, err):
    try:
        args, key = parse_human_recovery_args(argv)
        call = RG.records.port_call
        store_check.check(call(records, "database_paths"))
        item = call(records, "item", args)
        if item != args.items[0]:
            refuse("human_recovery_key_mismatch", "returned PR-item does not match supplied ID")
        read = RG.github.merged_state(gh, args.pr)
        if (read.get("state") != "MERGED" or read.get("merged") is not True
                or read.get("headRefOid") != args.sha):
            refuse("human_recovery_not_merged", "GitHub does not read MERGED at supplied head")
        commit = read.get("mergeCommit")
        if type(commit) is not str or SHA.fullmatch(commit) is None:
            refuse("human_recovery_commit_invalid", "expected lowercase 40-hex merge commit")
        state = call(records, "merge_state", item, key)
        if state not in RG.records.MERGE_STATES:
            refuse("records_answer_invalid", "unknown write-ahead state")
        wrapper = recovery_records(records, err)
        if read_event(wrapper.ledger, note_key("pending", key)) is not None:
            refuse("human_recovery_pending_present", "use normal recover")
        human_key = note_key("human-confirmed", key)
        text = (f"merge-pr: human-confirmed merge v=1 key={key} "
                f"merge_commit={commit} substitution_context=unavailable")
        existing = read_event(wrapper.ledger, human_key)
        if existing is not None:
            if note_text(existing, item, human_key, "human_recovery_note_invalid") != text:
                refuse("human_recovery_note_invalid", "human note conflicts with live merge")
        if state == "absent" or (state == "finished" and existing is None):
            refuse("human_recovery_not_started", "requires intent or finished with matching human note")
        try:
            wrapper.ledger.note(item, text, human_key)
        except Exception as exc:
            refuse("human_recovery_note_unwritten", type(exc).__name__)
        if state == "started":
            call(records, "write_finished", item, key, commit)
        if wrapper.ledger.is_loop_managed(item):
            # Keep the checkout-local ledger out of the admitted plugin process.
            closed = subprocess.run(
                [sys.executable, "-I", "-B", str(Path(__file__).with_name("loop_adapter.py")),
                 "close", item],
                env={**os.environ, "LEDGER_DB": call(records, "database_paths").database},
                capture_output=True, text=True)
            err.write(closed.stderr)
            if closed.returncode != 0:
                return 2
        else:
            call(records, "close_items", (item,), args.url, args.sha)
        out.write(f"human-confirmed; substitution context unavailable item={item} "
                  f"key={key} merge_commit={commit}\n")
        return 0
    except Refusal as exc:
        err.write(exc.line() + "\n")
        return 2
    except Exception as exc:
        err.write(f"recovery_failed: {type(exc).__name__}\n")
        return 2


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    try:
        if argv and argv[0] == "recover":
            RG.grammar.parse_recovery_args(argv)
            runner = recover
        elif argv and argv[0] == "recover-human":
            parse_human_recovery_args(argv)
            runner = recover_human
        else:
            refuse("command_unknown", "expected recover or recover-human")
        plugin = review_records.plugin_ledger()
        os.environ["PYTHONPATH"] = str(plugin[1]) if plugin else ""
        database = os.environ.get("LEDGER_DB")
        return runner(
            argv,
            records=RG.ledger_records.LedgerRecords(
                database, guard_patterns=review_records.toolkit_guard_patterns()) if database else RG.records.UnfilledRecords(),
            gh=RG.gh.GhTransport(shutil.which("gh")),
            store_check=RG.store.StoreCheck.shipped(), out=sys.stdout, err=sys.stderr)
    except Refusal as exc:
        sys.stderr.write(exc.line() + "\n")
        return 2
    except Exception as exc:
        sys.stderr.write(f"recovery_failed: {type(exc).__name__}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
