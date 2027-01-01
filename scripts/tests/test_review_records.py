"""Tests for scripts/review_records.py, the ledger shadow writer, and the grant child
skills/orchestrate/grant_writer.py, which shares its helpers.

review-gate's shipped store check refuses a database or plugin root under a
temp root, and pytest's tmp_path is under one. So each writer case runs in a
child process (`python3 -I`) that imports scripts/review_records.py by path and
calls its write() with a StoreCheck built from Python, as review-gate's own
tests do: its temp roots are only <tmp>/lane-tmp. The ledger-hooks plugin is a
fixture root under tmp_path holding a copy of this checkout's vendored ledger
package, its manifest and a bin/ledger that runs it; the child puts that bin
first on PATH, and the writer finds the root from there. Fixture databases are
built and read in child processes too, so this process never imports a ledger.
Nothing here reads or writes a live ledger: conftest.py removes LEDGER_DB for
every test, and every database named here is under tmp_path.
"""
from __future__ import annotations

import base64
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
WRITER = ROOT / "scripts" / "review_records.py"
GRANT_WRITER = ROOT / "skills" / "orchestrate" / "grant_writer.py"
GRANT_CLIENT = ROOT / "skills" / "orchestrate" / "grant_records.py"
LEDGER_PACKAGE = ROOT / "skills" / "_lib" / "ledger"
REPO = "example/repo"
PR = 12
URL = f"https://github.com/{REPO}/pull/{PR}"
H1 = "1" * 40
H2 = "2" * 40
BASE = "b" * 40
FILES = "f" * 64
ITEM = "it-pr"
OTHER = "it-other"
MANAGED = "row-managed"
AGENT = "seat-test"


@pytest.fixture(autouse=True)
def clear_guard_selection(monkeypatch):
    monkeypatch.delenv("REVIEW_GUARD_PATTERNS", raising=False)


def ledger_version() -> str:
    text = (LEDGER_PACKAGE / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'^__version__ = "([^"]+)"$', text, re.M).group(1)


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def make_plugin(root: Path, *, version: str | None = None, package: bool = True) -> Path:
    """A ledger-hooks plugin root: manifest, the vendored ledger package, bin/ledger."""
    private_dir(root)
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "ledger-hooks", "version": version or ledger_version()}), encoding="utf-8"
    )
    if package:
        shutil.copytree(LEDGER_PACKAGE, root / "ledger", ignore=shutil.ignore_patterns("tests", "__pycache__"))
    (root / "bin").mkdir()
    launcher = root / "bin" / "ledger"
    launcher.write_text(
        "#!/bin/sh\n"
        f"exec {sys.executable} -I -S -B -c 'import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
        "runpy.run_module(\"ledger\", run_name=\"__main__\", alter_sys=True)' "
        f"{root} \"$@\"\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return root


# Builds a fixture database through the plugin's own ledger package: items, pr
# links and loop-managed items, from a JSON plan.
SETUP = r'''
import json, sys
plan = json.loads(sys.argv[1])
sys.path.insert(0, plan["plugin"])
from ledger.store import open_ledger
from ledger.loop import take_item
with open_ledger(plan["db"]) as lg:
    for item in plan["items"]:
        lg.append(kind="item.created", payload={"type": "ticket", "title": item},
                  item_id=item, idempotency_key="created:" + item)
    for item, target in plan["links"]:
        lg.append(kind="item.linked", payload={"rel": "pr", "target": target},
                  item_id=item, idempotency_key="link:" + item + ":" + target)
    for item in plan["managed"]:
        take_item(lg, item, "loop-1", idempotency_key="loop:" + item + ":managed",
                  claim_key="take:" + item + ":1")
'''

# Prints every event of a fixture database as JSON, through the plugin's package.
EVENTS = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
from ledger.store import open_ledger_readonly
with open_ledger_readonly(sys.argv[2]) as lg:
    print(json.dumps([
        {"id": e.id, "kind": e.kind, "item": e.item_id, "payload": e.payload,
         "actor": e.actor, "harness": e.harness}
        for e in lg.events()
    ]))
'''

# Imports the writer by path and calls write() with a StoreCheck whose only
# temp root is <tmp>/lane-tmp; prints the outcome (and, for "receipts", what
# LedgerRecords.receipts returns for a subject).
CHILD = r'''
import importlib.util, json, os, sys
config = json.loads(sys.argv[1])
spec = importlib.util.spec_from_file_location("review_records_under_test", config["writer"])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
loader = module.review_gate_loader()
rg = module.review_gate(loader)
os.environ["PATH"] = config["path"]
os.environ["TMPDIR"] = config["lane_tmp"]
if "pythonpath" in config:
    os.environ["PYTHONPATH"] = config["pythonpath"]
check = rg.store.StoreCheck(
    config["temp_roots"], str(rg.store.DATA_DIR / rg.store.SANDBOX_ROOTS_FILE),
    environ=os.environ, gettempdir=lambda: config["lane_tmp"],
)
if config.get("query") == "retained-patch":
    import sqlite3
    os.environ["LEDGER_DB"] = config["db"]
    rg.store.StoreCheck.shipped = lambda: check
    if config.get("sqlite_error"):
        def broken_open(self):
            raise sqlite3.OperationalError("injected ledger read failure")
        rg.ledger_records.LedgerRecords._open = broken_open
    print(json.dumps(module.retained_patch("example/repo", 12, "0" * 64)))
    raise SystemExit(0)
if config.get("query") == "patch-content":
    import hashlib
    sys.path.insert(0, os.path.dirname(config["writer"]))
    import merge_pr_records
    os.environ["PYTHONPATH"] = config["plugin"]
    records = merge_pr_records.SettlingRecords(config["db"], plugin_check=check,
                                              guard_patterns=module.toolkit_guard_patterns())
    check.check(records.database_paths())
    subject = rg.records.Subject(config["url"], config["repo"], config["pr"], config["head"], "",
                                 config["files"], (config["item"],))
    history = records.carry_history(subject, config["item"])
    data = dict(history.patches).get(config["patch_digest"])
    print(json.dumps({"data": None if data is None else data.hex(),
                      "identity": hashlib.sha256(repr(history.identity).encode()).hexdigest()}))
    raise SystemExit(0)
if config.get("query") == "receipts":
    records = rg.ledger_records.LedgerRecords(config["db"], plugin_check=check, guard_patterns=module.toolkit_guard_patterns())
    os.environ["PYTHONPATH"] = config["plugin"]
    subject = rg.records.Subject(config["url"], config["repo"], config["pr"], config["head"], "",
                                 config["files"], (config["item"],))
    identities, required, proof = records.receipts(subject, config["item"])
    print(json.dumps([identity[0] for identity in identities]))
    raise SystemExit(0)
if config.get("query") == "cap-parity":
    os.environ["PYTHONPATH"] = config["plugin"]
    records = rg.ledger_records.LedgerRecords(config["db"], plugin_check=check, guard_patterns=module.toolkit_guard_patterns())
    check.check(records.database_paths())
    subject = rg.records.Subject(config["url"], config["repo"], config["pr"], config["head"], "",
                                 config["files"], (config["item"],))
    try:
        records.round_cap(subject, config["item"])
        print(json.dumps({"passes": True}))
    except rg.refusal.Refusal as exc:
        print(json.dumps({"refusal": exc.name}))
    raise SystemExit(0)
if config.get("query") == "grants":
    spec = importlib.util.spec_from_file_location("grant_writer_under_test", config["grant_writer"])
    grants = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(grants)
    try:
        answer = grants.grant_request(config["request"], store_check=check, plugin_check=check)
        print(json.dumps({"ok": answer}))
    except Exception as exc:
        print(json.dumps({"refusal": getattr(exc, "name", getattr(exc, "code", type(exc).__name__)),
                          "detail": str(exc)}))
    raise SystemExit(0)
if config.get("query") == "recorded-slot":
    database, repo, pr, lane, round_number, head = config["slot"]
    if "port_document" in config:
        read_events = rg.ledger_records.LedgerRecords._events

        def stub_events(*args, verified_documents, **kwargs):
            events = read_events(*args, verified_documents=verified_documents, **kwargs)
            # Break the port's guarantee *after* its own verification.
            if config["port_document"] == "missing":
                verified_documents.clear()
            else:
                verified_documents[events[0].id] += b" "
            return events

        rg.ledger_records.LedgerRecords._events = stub_events
    print(json.dumps(list(module.recorded_slot(database, repo, pr, lane, round_number, head,
                                               store_check=check, plugin_check=check))))
    raise SystemExit(0)
if config.get("query") == "lane-rounds":
    print(json.dumps(list(module.lane_rounds(*config["rounds"], store_check=check, plugin_check=check))))
    raise SystemExit(0)
if config.get("interrupt_receipt"):
    def interrupted(*args, **kwargs):
        raise rg.refusal.Refusal("receipt_doc_missing", "injected stop after patch attachment")
    rg.receipt_writer.write_receipt = interrupted
outcome = module.write(config["db"], config["doc"], config["sha256"], config.get("item"),
                       store_check=check, plugin_check=check)
print(json.dumps(list(outcome)))
'''

# Runs the writer's real main() (its parse and its write) on `argv`, with write()
# bound to a StoreCheck built as CHILD builds one; PATH, and PYTHONPATH (absent
# unless named), are the config's. Prints main's line, then its exit status.
CHILD_MAIN = r'''
import functools, importlib.util, json, os, sys
config = json.loads(sys.argv[1])
spec = importlib.util.spec_from_file_location("review_records_under_test", config["writer"])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
rg = module.review_gate()
os.environ["PATH"] = config["path"]
os.environ["TMPDIR"] = config["lane_tmp"]
os.environ.pop("PYTHONPATH", None)
if config.get("pythonpath") is not None:
    os.environ["PYTHONPATH"] = config["pythonpath"]
check = rg.store.StoreCheck(
    config["temp_roots"], str(rg.store.DATA_DIR / rg.store.SANDBOX_ROOTS_FILE),
    environ=os.environ, gettempdir=lambda: config["lane_tmp"],
)
module.write = functools.partial(module.write, store_check=check, plugin_check=check)
module.recorded_slot = functools.partial(module.recorded_slot, store_check=check, plugin_check=check)
module.lane_rounds = functools.partial(module.lane_rounds, store_check=check, plugin_check=check)
code = module.main(config["argv"])
print(json.dumps({"exit": code}))
'''


class Fixture:
    """A tmp ledger, its plugin root, and receipt documents published under <tmp>/scratch."""

    def __init__(self, tmp: Path, *, items=(), links=(), managed=()):
        self.tmp = tmp
        self.lane_tmp = private_dir(tmp / "lane-tmp")
        self.temp_roots = tmp / "temp-roots.txt"
        self.temp_roots.write_text(f"{self.lane_tmp}\n", encoding="utf-8")
        self.plugin = make_plugin(tmp / "plugin")
        self.store = private_dir(tmp / "store")
        self.db = str(self.store / "ledger.db")
        self.scratch = tmp / "scratch" / "receipts"
        self.scratch.mkdir(parents=True)
        self.path = f"{self.plugin / 'bin'}{os.pathsep}{os.environ['PATH']}"
        plan = {"plugin": str(self.plugin), "db": self.db, "items": list(items),
                "links": [list(link) for link in links], "managed": list(managed)}
        subprocess.run([sys.executable, "-I", "-B", "-c", SETUP, json.dumps(plan)], check=True,
                       cwd=tmp, capture_output=True)

    def publish(self, name: str, document: dict) -> tuple[Path, str]:
        """Write the document as the runner does; its path and the sha256 of the text."""
        text = json.dumps(document, indent=2) + "\n"
        path = self.scratch / name / "review-run.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path, hashlib.sha256(text.encode("utf-8")).hexdigest()

    def write(self, doc_path: Path, digest: str, item: str | None = None, *, env=None, **config) -> list:
        settings = {
            "writer": str(WRITER), "db": self.db, "doc": str(doc_path), "sha256": digest, "item": item,
            "path": self.path, "lane_tmp": str(self.lane_tmp), "temp_roots": str(self.temp_roots),
            "plugin": str(self.plugin), "grant_writer": str(GRANT_WRITER), **config,
        }
        done = subprocess.run(
            [sys.executable, "-I", "-B", "-c", CHILD, json.dumps(settings)],
            cwd=self.tmp, capture_output=True, text=True, env={**os.environ, **(env or {})},
        )
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout.splitlines()[-1])

    def main(self, doc_path: Path, digest: str, *, path: str, pythonpath: str | None,
             context: bool = True) -> tuple[str, int]:
        """The writer's own main() on a write command: (its stdout line, its exit status)."""
        argv = ["write", "--db", self.db, "--doc", str(doc_path), "--sha256", digest]
        if context:
            argv += ["--runtime-context", "pythonpath"]
        settings = {
            "writer": str(WRITER), "argv": argv, "path": path, "pythonpath": pythonpath,
            "lane_tmp": str(self.lane_tmp), "temp_roots": str(self.temp_roots),
        }
        done = subprocess.run(
            [sys.executable, "-I", "-B", "-c", CHILD_MAIN, json.dumps(settings)],
            cwd=self.tmp, capture_output=True, text=True,
        )
        assert done.returncode == 0, done.stderr
        line, status = done.stdout.splitlines()[-2:]
        return line, json.loads(status)["exit"]

    def publish_and_write(self, name: str, document: dict, item: str | None = None, **config) -> list:
        path, digest = self.publish(name, document)
        return self.write(path, digest, item, **config)

    def events(self, kind: str | None = None) -> list:
        done = subprocess.run(
            [sys.executable, "-I", "-B", "-c", EVENTS, str(self.plugin), self.db],
            cwd=self.tmp, capture_output=True, text=True, check=True,
        )
        events = json.loads(done.stdout)
        return [event for event in events if kind is None or event["kind"] == kind]

    def ledger_cli(self, *args: str, db: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(self.plugin / "bin" / "ledger"), "--db", db or self.db, *args],
            cwd=self.tmp, capture_output=True, text=True,
        )


def receipt(lane: str = "sol", round_number: int = 1, head: str = H1, *, prior: tuple | None = None,
            verdict: str = "approved", **changes) -> dict:
    """A receipt document as scripts/review writes one for a --pr run."""
    served = "gpt-5.5" if lane == "sol" else "claude-opus-5-6"
    document = {
        "lane": lane, "served_model": served, "pr": PR, "pr_repo": REPO, "reviewed_head": head,
        "round": round_number, "round_order": "enforced", "verdict": verdict, "open_bugs": 0,
        "severity_rubric": "v2", "findings": [], "cells": {"block": 0, "harden": 0, "nit": 0},
        "hardened_carried": [], "nits_carried": [], "blocks_carried": [], "resolved_carried": [],
        "standing_carried": [], "unsettled_carried": [], "result_path": None, "result_sha256": None,
        "tier": "guard", "class_claimed": "guard", "class_from_diff": "guard", "class_culprits": [],
        "changed_files_sha256": FILES, "requested_model": served, "requested_effort": None,
        "requested_thinking": None, "counts_toward_cap": True, "cap_rounds": round_number,
        "ci_run_id": None, "skills_ci_run_id": None, "ci_workflows": [], "ci_first": False,
        "lanes_isolated": True, "base": BASE,
    }
    if verdict in ("unparseable", "crashed"):
        document.update(open_bugs=None, findings=[])
        document["failure"] = {"reason": "review_run_verdict_unparseable", "exit_code": 0,
                               "log_path": None, "raw_output_path": None}
    if prior is not None:
        name, digest = prior
        document["prior_receipt"] = {"receipt": f"{name}/review-run.json", "sha256": digest}
        document["reconcile_base"] = H1
        document["reconcile_diff_sha256"] = "d" * 64
        document["blind_violated"] = []
    for key, value in changes.items():
        if value is None:
            document.pop(key, None)
        else:
            document[key] = value
    return document


def linked(fixture: Fixture) -> list:
    return [(event["item"], event["payload"]["target"]) for event in fixture.events("item.linked")
            if event["payload"].get("rel") == "pr"]


# --- (a) one receipt event and its document --------------------------------------------


def test_a_receipt_writes_one_event_and_its_document_on_the_prs_item(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM, OTHER], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    state, event_id = fixture.write(path, digest)
    assert state == "written"
    [event] = fixture.events("review.receipt")
    assert (str(event["id"]), event["item"]) == (event_id, ITEM)
    assert event["payload"]["doc_sha256"] == digest
    assert (event["payload"]["head"], event["payload"]["base"]) == (H1, BASE)
    [document] = fixture.events("doc.attached")
    assert document["item"] == ITEM
    assert (document["payload"]["role"], document["payload"]["sha256"]) == ("review-receipt", digest)
    assert base64.b64decode(document["payload"]["content_b64"]) == path.read_bytes()
    verified = fixture.ledger_cli("doc", "verify")
    assert verified.returncode == 0, verified.stdout + verified.stderr
    # The same bytes again: the stored event, nothing appended.
    assert fixture.write(path, digest) == ["already_recorded", event_id]
    assert len(fixture.events("review.receipt")) == 1
    # One altered stored byte (in a copy of the database) fails doc verify.
    altered = tmp_path / "altered" / "ledger.db"
    altered.parent.mkdir()
    shutil.copyfile(fixture.db, altered)
    content = bytearray(path.read_bytes())
    content[0] ^= 0x01
    connection = sqlite3.connect(altered)
    try:
        (payload,) = connection.execute("SELECT payload FROM events WHERE id = ?", (document["id"],)).fetchone()
        changed = json.loads(payload)
        changed["content_b64"] = base64.b64encode(bytes(content)).decode("ascii")
        connection.execute("DROP TRIGGER events_no_update")
        connection.execute("UPDATE events SET payload = ? WHERE id = ?",
                           (json.dumps(changed, sort_keys=True, separators=(",", ":")), document["id"]))
        connection.commit()
    finally:
        connection.close()
    red = fixture.ledger_cli("doc", "verify", db=str(altered))
    assert red.returncode != 0, red.stdout
    assert "doc verify failed" in red.stdout + red.stderr


# --- (b) a receipt for another head is not read for this head ---------------------------


def test_receipts_for_a_head_read_only_that_heads_events(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    ids = {}
    for lane in ("sol", "claude-empirical"):
        path, digest = fixture.publish(f"pr-12-{lane}-r1", receipt(lane, 1, H1))
        state, ids[(lane, 1)] = fixture.write(path, digest)
        assert state == "written"
        path, second = fixture.publish(
            f"pr-12-{lane}-r2", receipt(lane, 2, H2, prior=(f"pr-12-{lane}-r1", digest))
        )
        state, ids[(lane, 2)] = fixture.write(path, second)
        assert state == "written"
    config = {"query": "receipts", "url": URL, "repo": REPO, "pr": PR, "head": H2, "files": FILES}
    read = fixture.write(Path("/unused"), "0" * 64, ITEM, **config)
    assert sorted(str(value) for value in read) == sorted([ids[("sol", 2)], ids[("claude-empirical", 2)]])


# --- (c) siblings supersede their source --------------------------------------------------


@pytest.mark.parametrize("kind", ["adjudicated", "reparsed", "settled"])
def test_a_sibling_supersedes_the_event_of_its_source(tmp_path, kind):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    verdict = "unparseable" if kind == "adjudicated" else "approved"
    original = receipt(verdict=verdict)
    path, digest = fixture.publish("pr-12-sol-r1", original)
    state, source_id = fixture.write(path, digest)
    assert state == "written"
    sibling = {key: value for key, value in original.items() if key != "failure"}
    source = {"receipt": "pr-12-sol-r1/review-run.json", "sha256": digest}
    if kind == "adjudicated":
        sibling.update(verdict="approved", open_bugs=0, raw_output_path=None, adjudicated_by=AGENT,
                       adjudication_reason="read by hand",
                       adjudicated_from={**source, "verdict": "unparseable", "reason": "unparsed"})
    elif kind == "reparsed":
        sibling.update(reparsed_from=source, reparsed_adapter_sha256="a" * 64)
    else:
        sibling.update(settled_from=source, settled_by=AGENT, settle_reason="fixed", settled_at="2026-11-23T00:00:00Z")
    state, sibling_id = fixture.publish_and_write(f"pr-12-sol-r1-{kind}", sibling)
    assert state == "written"
    events = {str(event["id"]): event for event in fixture.events("review.receipt")}
    assert events[sibling_id]["payload"]["supersedes"] == int(source_id)
    assert "supersedes" not in events[source_id]["payload"]


# --- (d) the item ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setup", "item", "outcome", "links_after"),
    [
        pytest.param({"items": [ITEM]}, None, "pr_item_missing", [], id="no-link-no-item"),
        pytest.param({"items": [ITEM, OTHER], "links": [(ITEM, URL)]}, None, "written", [(ITEM, URL)],
                     id="one-linked"),
        pytest.param({"items": [ITEM]}, ITEM, "pr_item_missing", [], id="item-not-yet-linked"),
        pytest.param({"items": [ITEM], "links": [(ITEM, URL)]}, ITEM, "written", [(ITEM, URL)],
                     id="item-already-linked"),
        pytest.param({"items": [ITEM, OTHER], "links": [(OTHER, URL)]}, ITEM, "pr_item_conflict",
                     [(OTHER, URL)], id="another-item-linked"),
        pytest.param({"items": [MANAGED], "managed": [MANAGED]}, MANAGED, "pr_item_conflict", [],
                     id="loop-managed-item"),
        pytest.param({"items": [ITEM, OTHER], "links": [(ITEM, URL), (OTHER, f"{REPO}#{PR}")]}, None,
                     "pr_item_ambiguous", [(ITEM, URL), (OTHER, f"{REPO}#{PR}")], id="two-linked"),
        pytest.param({"items": [ITEM]}, "it-nobody", "item_unknown", [], id="unknown-item"),
    ],
)
def test_the_writer_only_uses_an_admitted_item_and_never_creates_or_links_one(tmp_path, setup, item, outcome, links_after):
    fixture = Fixture(tmp_path, **setup)
    items_before = fixture.events("item.created")
    state, value = fixture.publish_and_write("pr-12-sol-r1", receipt(), item, env={"LEDGER_AGENT": AGENT})
    if outcome == "written":
        assert state == "written"
        [event] = fixture.events("review.receipt")
        assert event["item"] == (item or ITEM)
    else:
        assert [state, value] == ["skipped", outcome]
        assert fixture.events("review.receipt") == []
        assert fixture.events("doc.attached") == []
    assert fixture.events("item.created") == items_before
    assert linked(fixture) == links_after


def test_the_receipt_writer_does_not_repair_a_missing_link(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM])
    assert fixture.publish_and_write("pr-12-sol-r1", receipt(), ITEM) == ["skipped", "pr_item_missing"]
    assert linked(fixture) == []
    assert fixture.events("review.receipt") == []


def test_two_writers_with_different_items_link_at_most_one(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM, OTHER], links=[(ITEM, URL)])
    first, first_digest = fixture.publish("pr-12-sol-r1", receipt("sol"))
    second, second_digest = fixture.publish("pr-12-claude-empirical-r1", receipt("claude-empirical"))
    processes = []
    for path, digest, item in ((first, first_digest, ITEM), (second, second_digest, OTHER)):
        settings = {
            "writer": str(WRITER), "db": fixture.db, "doc": str(path), "sha256": digest, "item": item,
            "path": fixture.path, "lane_tmp": str(fixture.lane_tmp), "temp_roots": str(fixture.temp_roots),
            "plugin": str(fixture.plugin),
        }
        processes.append(subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", CHILD, json.dumps(settings)],
            cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ))
    outcomes = []
    for process in processes:
        out, err = process.communicate(timeout=120)
        assert process.returncode == 0, err
        outcomes.append(json.loads(out.splitlines()[-1])[0:2])
    assert sorted(state for state, _ in outcomes) == ["skipped", "written"]
    assert ["skipped", "pr_item_conflict"] in outcomes
    assert len(linked(fixture)) == 1
    assert len(fixture.events("review.receipt")) == 1


# --- skips before write_receipt, and review-gate refusals ------------------------------------


def test_bytes_changed_after_publish_are_refused_and_nothing_is_written(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    path.write_text(path.read_text(encoding="utf-8").replace('"approved"', '"changes_requested"'), encoding="utf-8")
    assert fixture.write(path, digest) == ["skipped", "receipt_bytes_changed"]
    assert fixture.events("review.receipt") == []
    assert fixture.events("doc.attached") == []


@pytest.mark.parametrize(
    ("changes", "name"),
    [
        pytest.param({"pr": None, "pr_repo": None, "design_row": "R1"}, "design_pass_unsupported", id="design"),
        pytest.param({"base": None}, "receipt_base_missing", id="no-base"),
    ],
)
def test_a_receipt_the_ledger_has_no_form_for_is_skipped(tmp_path, changes, name):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    document = receipt()
    for key, value in changes.items():
        if value is None and key == "base":
            document.pop(key)
        else:
            document[key] = value
    assert fixture.publish_and_write("diff-R1-sol-r1", document) == ["skipped", name]
    assert fixture.events("review.receipt") == []


def test_no_ledger_on_path_or_one_outside_a_plugin_root_is_skipped(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    empty = private_dir(tmp_path / "empty-bin")
    assert fixture.write(path, digest, **{"path": str(empty)}) == [
        "skipped", "ledger_plugin_missing"
    ]
    loose = private_dir(tmp_path / "loose" / "bin")
    shutil.copy2(fixture.plugin / "bin" / "ledger", loose / "ledger")
    assert fixture.write(path, digest, **{"path": f"{loose}{os.pathsep}{os.environ['PATH']}"}) == [
        "skipped", "ledger_plugin_missing"
    ]
    assert fixture.events("review.receipt") == []


def test_without_a_runtime_context_the_writer_ignores_an_inherited_pythonpath(tmp_path):
    """The default contract: no --runtime-context, so the plugin on PATH, whatever PYTHONPATH says."""
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    decoy = make_plugin(tmp_path / "decoy", version="0.0.1", package=False)
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    state, event_id = fixture.write(path, digest, pythonpath=str(decoy))
    assert state == "written"
    line, status = fixture.main(path, digest, path=fixture.path, pythonpath=str(decoy), context=False)
    assert (line, status) == (f"ledger: already_recorded {event_id} pr-12-sol-r1/review-run.json", 0)


# --- the runtime context (--runtime-context pythonpath) ---------------------------------------
#
# Each case runs the writer's own main() with a PATH that holds no `ledger`, unless
# the case puts one there on purpose. That PATH still holds git: the review-gate
# loader's vendor check runs it.


def no_ledger_path(tmp_path: Path) -> str:
    folder = private_dir(tmp_path / "git-only-bin")
    git = shutil.which("git")
    assert git is not None
    if not (folder / "git").exists():
        (folder / "git").symlink_to(git)
    assert shutil.which("ledger", path=str(folder)) is None
    return str(folder)


def test_with_the_runtime_context_the_writer_loads_the_root_pythonpath_names(tmp_path):
    """The elected contract: the context's root, admitted again here, with no ledger on PATH."""
    fixture = Fixture(tmp_path, items=[ITEM, OTHER], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    line, status = fixture.main(path, digest, path=no_ledger_path(tmp_path), pythonpath=str(fixture.plugin))
    [event] = fixture.events("review.receipt")
    assert (line, status) == (f"ledger: written {event['id']} pr-12-sol-r1/review-run.json", 0)
    assert (event["item"], event["payload"]["doc_sha256"]) == (ITEM, digest)
    [document] = fixture.events("doc.attached")
    assert base64.b64decode(document["payload"]["content_b64"]) == path.read_bytes()


@pytest.mark.parametrize(
    "shape",
    [
        pytest.param("unset", id="unset"),
        pytest.param("empty", id="empty"),
        pytest.param("relative", id="relative"),
        pytest.param("two-entries", id="two-entries"),
        pytest.param("trailing-separator", id="trailing-separator"),
    ],
)
def test_a_runtime_context_that_is_not_one_absolute_entry_is_refused_without_reading_path(tmp_path, shape):
    """A good plugin sits on PATH: a refused context never falls back to it."""
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    plugin = str(fixture.plugin)
    context = {
        "unset": None, "empty": "", "relative": "plugin",
        "two-entries": f"{plugin}{os.pathsep}{plugin}", "trailing-separator": f"{plugin}{os.pathsep}",
    }[shape]
    assert fixture.main(path, digest, path=fixture.path, pythonpath=context) == (
        "ledger: refused ledger_plugin_invalid pr-12-sol-r1/review-run.json", 3
    )
    assert fixture.events("review.receipt") == []
    assert fixture.events("doc.attached") == []


def test_a_runtime_context_root_is_the_plugin_root_itself_never_a_folder_above_it(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    container = private_dir(tmp_path / "container")
    private_dir(container / "plugins")
    make_plugin(container / "plugins" / "ledger-hooks")
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    assert fixture.main(path, digest, path=no_ledger_path(tmp_path), pythonpath=str(container)) == (
        "ledger: refused ledger_plugin_missing pr-12-sol-r1/review-run.json", 3
    )
    assert fixture.events("review.receipt") == []


@pytest.mark.parametrize("held", ["bare", "plugin"])
def test_a_runtime_context_root_under_a_temp_root_is_refused_before_it_is_read(tmp_path, held):
    """The directory checks come first: a folder with no manifest under a temp root is
    refused as under a temp root, and a whole plugin there is refused the same way, never
    replaced by the good plugin on PATH."""
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    root = fixture.lane_tmp / "context"
    if held == "bare":
        private_dir(root)
    else:
        make_plugin(root)
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    assert fixture.main(path, digest, path=fixture.path, pythonpath=str(root)) == (
        "ledger: refused receipt_store_in_temp_root pr-12-sol-r1/review-run.json", 3
    )
    assert fixture.events("review.receipt") == []


def test_a_valid_runtime_context_wins_over_another_plugin_on_path(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    decoy = make_plugin(tmp_path / "decoy", version="0.0.1", package=False)
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    line, status = fixture.main(path, digest, path=f"{decoy / 'bin'}{os.pathsep}{no_ledger_path(tmp_path)}",
                                pythonpath=str(fixture.plugin))
    [event] = fixture.events("review.receipt")
    assert (line, status) == (f"ledger: written {event['id']} pr-12-sol-r1/review-run.json", 0)


def test_the_no_context_writer_with_no_ledger_on_path_is_still_skipped(tmp_path):
    """A plugin root on PYTHONPATH is no context without --runtime-context."""
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    assert fixture.main(path, digest, path=no_ledger_path(tmp_path), pythonpath=str(fixture.plugin),
                        context=False) == ("ledger: skipped ledger_plugin_missing pr-12-sol-r1/review-run.json", 3)
    assert fixture.events("review.receipt") == []


def test_grants_never_take_the_publication_runtime_context(tmp_path):
    """No ledger on PATH: a grant read stays ledger_plugin_missing though PYTHONPATH names a good root."""
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    answer = fixture.write(Path("/unused"), "0" * 64, query="grants", path=no_ledger_path(tmp_path),
                           pythonpath=str(fixture.plugin),
                           request=dict(command="round-cap", database=fixture.db, item=ITEM, url=URL, round=4))
    assert answer["detail"].startswith("ledger_plugin_missing: "), answer


def test_a_review_gate_refusal_is_named_on_the_line(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    document = receipt("sol", 2, H2, prior=("pr-12-sol-r1", "9" * 64))
    assert fixture.publish_and_write("pr-12-sol-r2", document) == ["refused", "receipt_prior_mismatch"]
    assert fixture.events("review.receipt") == []


# --- a tier rise between rounds ----------------------------------------------------------


@pytest.mark.parametrize("lane", ["sol", "claude-empirical"])
def test_a_full_reread_after_a_tier_rise_is_round_two_and_a_restart_is_refused(tmp_path, lane):
    """Round 1 ran at code at H1, and H2 raised the files to guard. The full re-read
    scripts/review now runs is round 2 off round 1 at the resolved tier: the ledger
    records it. The remedy it replaces, a second round 1 at H2, is refused as a restart."""
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    first = receipt(lane, 1, H1, tier="code", class_claimed="code", class_from_diff="code")
    path, digest = fixture.publish(f"pr-12-{lane}-r1", first)
    state, first_id = fixture.write(path, digest)
    assert state == "written"
    reread = receipt(lane, 2, H2, prior=(f"pr-12-{lane}-r1", digest), tier="guard",
                     class_claimed="code", class_from_diff="guard")
    state, reread_id = fixture.publish_and_write(f"pr-12-{lane}-r2", reread)
    assert state == "written", reread_id
    events = {str(event["id"]): event["payload"] for event in fixture.events("review.receipt")}
    assert (events[reread_id]["round"], events[reread_id]["head"]) == (2, H2)
    assert events[reread_id]["prior_receipt"] == int(first_id)
    restart = receipt(lane, 1, H2, tier="guard", class_claimed="code", class_from_diff="guard")
    assert fixture.publish_and_write(f"pr-12-{lane}-r1", restart) == ["refused", "receipt_round_restart"]
    assert len(fixture.events("review.receipt")) == 2


# --- the command line ---------------------------------------------------------------------


def run_writer(*args: str, env=None, cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", str(WRITER), *args], capture_output=True, text=True,
        env={**os.environ, **(env or {})}, cwd=cwd,
    )


def test_the_command_prints_review_gates_refusal_and_exits_3(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    done = run_writer("write", "--db", fixture.db, "--doc", str(path), "--sha256", digest,
                      env={"PATH": fixture.path}, cwd=tmp_path)
    assert (done.returncode, done.stdout) == (
        3, "ledger: refused receipt_store_in_temp_root pr-12-sol-r1/review-run.json\n"
    ), done.stderr
    assert fixture.events("review.receipt") == []


def test_any_other_failure_is_record_failed_with_no_traceback(tmp_path):
    missing = tmp_path / "pr-12-sol-r1" / "review-run.json"
    done = run_writer("write", "--db", str(tmp_path / "ledger.db"), "--doc", str(missing), "--sha256", "0" * 64)
    assert (done.returncode, done.stdout) == (3, "ledger: refused record_failed pr-12-sol-r1/review-run.json\n")
    assert done.stderr == "review_records: record_failed: FileNotFoundError\n"


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("write", "--db", "/x.db", "--doc", "/x/review-run.json"), id="no-sha256"),
        pytest.param(("write", "--db", "/x.db", "--doc", "x/review-run.json", "--sha256", "0" * 64), id="relative"),
        pytest.param(("write", "--db", "/x.db", "--doc", "/x/review-run.json", "--sha256", "0" * 63), id="short"),
        pytest.param(("write", "--db", "/x.db", "--doc", "/x/review-run.json", "--sha256", "A" * 64), id="upper"),
        pytest.param(("write", "--db", "/x.db", "--doc", "/x/review-run.json", "--sha256", "0" * 64,
                      "--item", "rm-x"), id="item"),
        pytest.param(("write", "--db", "/x.db", "--doc", "/x/review-run.json", "--sha", "0" * 64), id="abbrev"),
        pytest.param(("write", "--db", "/x.db", "--doc", "/x/review-run.json", "--sha256", "0" * 64,
                      "--runtime-context", "/x/plugin"), id="context-path"),
        pytest.param(("write", "--db", "/x.db", "--doc", "/x/review-run.json", "--sha256", "0" * 64,
                      "--runtime-context", "PYTHONPATH"), id="context-case"),
        pytest.param(("write", "--db", "/x.db", "--doc", "/x/review-run.json", "--sha256", "0" * 64,
                      "--runtime-context"), id="context-no-mode"),
        pytest.param(("write", "--db", "/x.db", "--doc", "/x/review-run.json", "--sha256", "0" * 64,
                      "--runtime"), id="context-abbrev"),
        pytest.param(("grants", "--runtime-context", "pythonpath"), id="grants-context"),
        pytest.param(("check-outputs", "--runtime-context"), id="check-context-no-mode"),
        pytest.param(("check-outputs", "--db", "/x.db"), id="check-database"),
        pytest.param(("read",), id="command"),
    ],
)
def test_a_usage_error_prints_no_line_and_exits_2(args):
    done = run_writer(*args)
    assert (done.returncode, done.stdout) == (2, "")



def grant_request(fixture, command, **fields):
    return fixture.write(Path("/unused"), "0" * 64, query="grants",
                         request=dict(command=command, database=fixture.db, **fields))


def pick_grant(fixture, grant_id, chosen="granted", *, item=ITEM):
    """A real ask, captured owner picker answer and pick; never a seat election."""
    def cli(*args, stdin=None):
        done = subprocess.run(
            [str(fixture.plugin / "bin" / "ledger"), "--db", fixture.db, "--json", *args],
            input=stdin, text=True, capture_output=True,
            env={**os.environ, "LEDGER_HARNESS": "pytest"},
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return json.loads(done.stdout)["data"]
    asked = cli("append", "--kind", "decision.asked", "--item", item, "--payload", json.dumps({
        "question": "Stand this grant?", "question_id": grant_id, "scope": "fixture",
        "options": [{"label": "granted", "description": "granted"},
                    {"label": "withdrawn", "description": "withdrawn"}],
    }))["event"]["id"]
    questions = cli("ask-display", str(asked))["input"]["questions"]
    cli("capture", "--kind", "picker", stdin=json.dumps({
        "session_id": f"fixture-{asked}", "transcript_path": "/fixture/transcript.jsonl",
        "cwd": "/fixture", "hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion",
        "tool_use_id": f"toolu_{asked}", "tool_input": {"questions": questions},
        "tool_response": {"questions": questions, "answers": {questions[0]["question"]: chosen}},
    }))
    cli("pick", item, "--ask", str(asked))
    return fixture.events("decision.elected")[-1]["id"]


def test_cap_uses_live_picker_grant_not_body_or_seat_election(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    fields = dict(item=ITEM, url=URL, round=4)
    assert grant_request(fixture, "round-cap", **fields)["refusal"] == "review_round_not_granted"
    grant_id = f"grant:review-round:{REPO}#{PR}:r4"
    pick_grant(fixture, grant_id)
    assert "ok" in grant_request(fixture, "round-cap", **fields)
    pick_grant(fixture, grant_id, "withdrawn")
    assert grant_request(fixture, "round-cap", **fields)["refusal"] == "review_round_not_granted"


def test_cite_is_atomic_idempotent_and_tracks_current_election(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM, OTHER], links=[(ITEM, URL)])
    fields = dict(item=ITEM, url=URL, round=4, scope="fixture delta")
    assert grant_request(fixture, "cite", **fields)["refusal"] == "grant_unknown"
    assert not fixture.events("review.grant-cite")
    grant_id = "grant:review-round-past-cap"
    event = pick_grant(fixture, grant_id)
    assert "ok" in grant_request(fixture, "cite", dry_run=True, **fields)
    assert not fixture.events("review.grant-cite")
    first = grant_request(fixture, "cite", **fields)
    assert "ok" in first, first
    assert grant_request(fixture, "cite", **fields) == first
    assert len(fixture.events("review.grant-cite")) == 1
    assert fixture.events("review.grant-cite")[0]["payload"]["grant_event_id"] == event
    assert "ok" in grant_request(fixture, "round-cap", item=ITEM, url=URL, round=4)
    pick_grant(fixture, grant_id, "withdrawn")
    assert grant_request(fixture, "round-cap", item=ITEM, url=URL, round=4)["refusal"] == "review_round_not_granted"
    pick_grant(fixture, grant_id)
    assert grant_request(fixture, "round-cap", item=ITEM, url=URL, round=4)["refusal"] == "review_round_cite_stale"
    assert "ok" in grant_request(fixture, "cite", **fields)
    assert "ok" in grant_request(fixture, "round-cap", item=ITEM, url=URL, round=4)
    assert grant_request(fixture, "round-cap", item=ITEM, url=URL, round=5)["refusal"] == "review_round_not_granted"
    assert grant_request(fixture, "cite", **dict(fields, item=OTHER))["refusal"] == "receipt_item_mismatch"


@pytest.mark.parametrize("command,dry_run", [("round-cap", False), ("cite", True)])
def test_grant_reads_refuse_an_item_not_linked_to_the_pr(tmp_path, command, dry_run):
    fixture = Fixture(tmp_path, items=[ITEM, OTHER], links=[(OTHER, URL)])
    pick_grant(fixture, f"grant:review-round:{REPO}#{PR}:r4")
    pick_grant(fixture, "grant:review-round-past-cap")
    answer = grant_request(
        fixture, command, item=ITEM, url=URL, round=4, scope="fixture delta", dry_run=dry_run,
    )
    assert answer["refusal"] == "receipt_item_mismatch", answer
    assert not fixture.events("review.grant-cite")


def install_grant_client(tree: Path, fixture: Fixture) -> None:
    """Scratch client and real backend; only StoreCheck's Python API is injected."""
    # scripts/review reaches the client through its policy interface and adapter.
    added = ("scripts/review_policy.py", "skills/orchestrate/review_runner_adapter.py")
    for name in added:
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, tree / name)
    if (tree / ".git" / "info").is_dir():
        with (tree / ".git" / "info" / "exclude").open("a", encoding="utf-8") as handle:
            handle.write("\n" + "\n".join((*added, "skills/orchestrate/grant_writer.py")) + "\n")
    helper = tree / "skills" / "orchestrate" / "grant_records.py"
    helper.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "skills" / "orchestrate" / "grant_records.py", helper)
    # A publication writer a test put in the tree is run through the shadow name.
    child = tree / "scripts" / "review_records.py"
    child.parent.mkdir(parents=True, exist_ok=True)
    shadow = child.with_name("shadow_review_records.py")
    if child.exists():
        child.rename(shadow)
    child.write_text(
        "import runpy, sys\n"
        "sys.dont_write_bytecode = True\n"
        f"runpy.run_path({str(shadow)!r}, run_name='__main__')\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    helper.with_name("grant_writer.py").write_text(
        "import functools, importlib.util, os, sys\n"
        "sys.dont_write_bytecode = True\n"
        "if sys.argv[1:] != ['grants']:\n"
        "    raise SystemExit(2)\n"
        f"spec = importlib.util.spec_from_file_location('grant_backend', {str(GRANT_WRITER)!r})\n"
        "m = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(m)\n"
        "rg = m.records_writer().review_gate()\n"
        f"os.environ['PATH'] = {fixture.path!r}\n"
        f"os.environ['TMPDIR'] = {str(fixture.lane_tmp)!r}\n"
        f"check = rg.store.StoreCheck({str(fixture.temp_roots)!r}, "
        "str(rg.store.DATA_DIR / rg.store.SANDBOX_ROOTS_FILE), environ=os.environ, "
        f"gettempdir=lambda: {str(fixture.lane_tmp)!r})\n"
        "m.grant_request = functools.partial(m.grant_request, store_check=check, plugin_check=check)\n"
        "raise SystemExit(m.grant_main())\n",
        encoding="utf-8",
    )


def seat_grant(fixture, grant_id):
    """A seat-written election cannot become STANDING merely by claiming owner words."""
    code = '''
import json, sys
sys.path.insert(0, sys.argv[1])
from ledger.store import open_ledger
with open_ledger(sys.argv[2]) as lg:
    spoken = lg.append(kind="utterance.captured", item_id=sys.argv[3], idempotency_key="seat-u",
        payload={"text": "I grant this"}, actor="owner/capture", channel="terminal",
        provenance_class="submitted-prompt", harness="pytest")
    lg.append(kind="decision.elected", item_id=sys.argv[3], idempotency_key="seat-e",
        harness="pytest", payload={"question": "Stand this grant?", "chosen": "granted",
        "chosen_description": "granted", "rejected": ["withdrawn"], "scope": "fixture",
        "quote_ref": spoken.id, "quotes": ["I grant this"], "question_id": sys.argv[4]})
'''
    subprocess.run([sys.executable, "-I", "-B", "-c", code, str(fixture.plugin), fixture.db,
                    ITEM, grant_id], check=True, capture_output=True, text=True)


@pytest.mark.parametrize("grant_number,pr,round_number,passes", [
    (4, 12, 4, True), (4, 13, 4, False), (4, 12, 5, False), (5, 12, 4, True),
])
def test_round_grants_bind_pr_and_round(tmp_path, grant_number, pr, round_number, passes):
    url = f"https://github.com/{REPO}/pull/{pr}"
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, url)])
    pick_grant(fixture, f"grant:review-round:{REPO}#12:r{grant_number}")
    answer = grant_request(fixture, "round-cap", item=ITEM, url=url, round=round_number)
    assert ("ok" in answer) is passes, answer


@pytest.mark.parametrize("kind", ["round-cap", "design", "audit"])
def test_each_reader_refuses_a_seat_written_election(tmp_path, kind):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    grant_id = (f"grant:design-exception:R1:{FILES[:12]}" if kind == "design"
                else f"grant:review-round:{REPO}#12:r4")
    seat_grant(fixture, grant_id)
    fields = dict(row="R1", digest=FILES) if kind == "design" else dict(item=ITEM, url=URL, round=4)
    answer = grant_request(fixture, kind, **fields)
    if kind == "audit":
        assert answer == {"ok": {"cites": [], "grants": []}}
    else:
        expected = "design_exception_not_granted" if kind == "design" else "review_round_not_granted"
        assert answer["refusal"] == expected, answer
        if kind == "design":
            assert "grant_unverified" in answer["detail"]


@pytest.mark.parametrize("authority", ["absent", "scoped", "cite", "withdrawn", "stale"])
def test_launch_and_merge_round_cap_are_the_same_predicate(tmp_path, authority):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    grant_id = f"grant:review-round:{REPO}#12:r4" if authority == "scoped" else "grant:review-round-past-cap"
    if authority != "absent":
        pick_grant(fixture, grant_id)
    if authority in ("cite", "withdrawn", "stale"):
        assert "ok" in grant_request(fixture, "cite", item=ITEM, url=URL, round=4, scope="fixture")
    if authority == "withdrawn":
        pick_grant(fixture, grant_id, "withdrawn")
    if authority == "stale":
        pick_grant(fixture, grant_id)
    previous = None
    for number in range(1, 5):
        name = f"pr-12-sol-r{number}"
        path, digest = fixture.publish(name, receipt(round_number=number, prior=previous))
        assert fixture.write(path, digest, ITEM)[0] == "written"
        previous = (name, digest)
    launch = grant_request(fixture, "round-cap", item=ITEM, url=URL, round=4)
    merge = fixture.write(Path("/unused"), "0" * 64, ITEM, query="cap-parity",
                          url=URL, repo=REPO, pr=PR, head=H1, files=FILES)
    assert ("ok" in launch) == merge.get("passes", False), (launch, merge)
    if "refusal" in merge:
        assert launch["refusal"] == merge["refusal"]


def test_concurrent_cites_append_one_event_and_neither_writer_loses_it(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    pick_grant(fixture, "grant:review-round-past-cap")
    def cite():
        return grant_request(fixture, "cite", item=ITEM, url=URL, round=4, scope="same delta")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: cite(), range(2)))
    assert "ok" in first and first == second, (first, second)
    assert len(fixture.events("review.grant-cite")) == 1
    assert cite() == first


# --- the grant child lives in the loop -------------------------------------------------------


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_grant_client_runs_the_loops_grant_writer(monkeypatch):
    client = _load_module("grant_client_under_test", GRANT_CLIENT)
    assert client.WRITER == GRANT_WRITER
    with pytest.raises(client.Refused) as refusal:
        client.request("audit", database="")
    assert str(refusal.value) == "records_unavailable: LEDGER_DB is unset or empty"


@pytest.mark.parametrize("stderr,expected", [
    ("", "records_unavailable: grant child failed"),
    ("Traceback (most recent call last):\n  boom\n", "records_unavailable: grant child failed"),
    ("ledger_plugin_missing: gone\n", "ledger_plugin_missing: gone"),
])
def test_a_failed_grant_child_is_never_a_success(tmp_path, monkeypatch, stderr, expected):
    client = _load_module("grant_client_failed_child", GRANT_CLIENT)
    child = tmp_path / "child.py"
    child.write_text(f"import sys\nsys.stderr.write({stderr!r})\nraise SystemExit(3)\n", encoding="utf-8")
    monkeypatch.setattr(client, "WRITER", child)
    with pytest.raises(client.Refused) as refusal:
        client.request("audit", database="/unused")
    assert str(refusal.value) == expected


# Publishes one receipt and judges one pre-publish request through the real
# writer, recording every file it opens, imports or starts.
AUDITED = r"""
import functools, importlib.util, json, os, sys
config = json.loads(sys.argv[1])
seen = []
def hook(event, args):
    if event == "open":
        seen.append(str(args[0]))
    elif event == "import":
        seen.append(str(args[1]))
    elif event == "subprocess.Popen":
        seen.extend(str(part) for part in args[1])
sys.addaudithook(hook)
spec = importlib.util.spec_from_file_location("review_records_audited", config["writer"])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
rg = module.review_gate()
os.environ["PATH"] = config["path"]
os.environ["TMPDIR"] = config["lane_tmp"]
check = rg.store.StoreCheck(
    config["temp_roots"], str(rg.store.DATA_DIR / rg.store.SANDBOX_ROOTS_FILE),
    environ=os.environ, gettempdir=lambda: config["lane_tmp"],
)
module.write = functools.partial(module.write, store_check=check, plugin_check=check)
code = module.main(config["argv"])
line = module.check_outputs({"outputs": [], "receipts": [{"b64": "e30="}]}, plugin_check=check)
loop = [path for path in seen if "/skills/orchestrate/" in path]
# The source, or its cached bytecode, which a run of this suite may have left.
control = any("/scripts/" in path and "review_receipts." in path for path in seen)
print(json.dumps({"exit": code, "line": line, "loop": loop, "control": control}))
"""


def test_receipt_publication_loads_no_loop_file(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    settings = {
        "writer": str(WRITER), "path": fixture.path, "lane_tmp": str(fixture.lane_tmp),
        "temp_roots": str(fixture.temp_roots),
        "argv": ["write", "--db", fixture.db, "--doc", str(path), "--sha256", digest],
    }
    done = subprocess.run([sys.executable, "-I", "-B", "-c", AUDITED, json.dumps(settings)],
                          cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout.splitlines()[-1])
    assert answer["control"], "the hook saw no file the writer is known to load"
    assert answer["loop"] == [], "receipt publication loaded a loop file"
    assert (answer["exit"], answer["line"]) == (0, "prepublish: ok")


def test_audit_lists_only_standing_round_grants(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    standing = f"grant:review-round:{REPO}#{PR}:r4"
    revoked = f"grant:review-round:{REPO}#{PR}:r5"
    event = pick_grant(fixture, standing)
    pick_grant(fixture, revoked)
    pick_grant(fixture, revoked, "withdrawn")
    answer = grant_request(fixture, "audit")
    assert answer["ok"]["grants"] == [{"grant_id": standing, "deciding_event_id": event}], answer


def test_the_publication_writer_no_longer_serves_grants():
    done = subprocess.run(
        [sys.executable, "-I", "-B", str(WRITER), "grants"],
        input=json.dumps({"command": "audit", "database": ""}), capture_output=True, text=True,
    )
    assert (done.returncode, done.stdout) == (2, ""), done.stderr
    assert "invalid choice" in done.stderr


@pytest.mark.parametrize("argv", [
    (), ("audit",), ("Grants",), ("grants ",), ("grants", "--runtime-context", "pythonpath"),
])
def test_the_grant_writer_takes_only_the_grants_command(argv):
    done = subprocess.run(
        [sys.executable, "-I", "-B", str(GRANT_WRITER), *argv],
        input=json.dumps({"command": "audit", "database": ""}), capture_output=True, text=True,
    )
    assert (done.returncode, done.stdout, done.stderr) == (2, "", "usage: grant_writer.py grants\n")


def test_an_unreadable_grant_request_is_a_named_refusal():
    done = subprocess.run(
        [sys.executable, "-I", "-B", str(GRANT_WRITER), "grants"],
        input="not json", capture_output=True, text=True,
    )
    assert (done.returncode, done.stdout, done.stderr) == (
        3, "", "records_unavailable: grant operation failed\n"
    )


@pytest.mark.parametrize("command,fields,expected", [
    ("round-cap", {"round": 0}, "round_invalid"),
    ("round-cap", {"round": "4"}, "round_invalid"),
    ("round-cap", {"item": "rm-x"}, "item_invalid"),
    ("round-cap", {"item": None}, "item_invalid"),
    ("elect", {}, "grant_command_invalid"),
])
def test_the_grant_writer_refuses_a_malformed_request(tmp_path, command, fields, expected):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    answer = grant_request(fixture, command, **{"item": ITEM, "url": URL, "round": 4, **fields})
    assert answer.get("refusal") == expected, answer


def test_a_failed_design_grant_lookup_is_records_unavailable(tmp_path, monkeypatch):
    from types import SimpleNamespace

    grants = _load_module("grant_writer_lookup", GRANT_WRITER)
    shared = grants.records_writer()
    rg = shared.review_gate()
    monkeypatch.setattr(shared, "plugin_ledger", lambda: ("ledger", tmp_path))
    monkeypatch.setattr(rg.ledger_records, "LedgerRecords",
                        lambda *args, **kwargs: SimpleNamespace(database_paths=lambda: None))

    def lookup_failed(*args):
        rg.refusal.refuse("grant_lookup_failed", "the ledger did not answer")

    monkeypatch.setattr(rg.records, "ask_grant", lookup_failed)
    monkeypatch.setenv("PYTHONPATH", "")
    with pytest.raises(rg.refusal.Refusal) as refusal:
        grants.grant_request(dict(database="/unused", command="design", row="R1", digest=FILES),
                             store_check=SimpleNamespace(check=lambda paths: None))
    assert refusal.value.name == "records_unavailable"


def test_export_guard_patterns(tmp_path):
    writer = _load_module("guard_export", WRITER)
    expected = json.dumps({"version": 1, "patterns": writer.toolkit_guard_patterns()},
                          ensure_ascii=False, separators=(",", ":")) + "\n"
    for _ in range(2):
        result = run_writer("export-guard-patterns", cwd=tmp_path,
                            env={"PATH": "", "REVIEW_GUARD_PATTERNS": "invalid"})
        assert result.returncode == 0, result.stderr
        assert result.stdout == expected


def test_export_guard_patterns_source_failure(tmp_path):
    script = tmp_path / "scripts" / WRITER.name
    script.parent.mkdir()
    shutil.copy2(WRITER, script)
    result = subprocess.run([sys.executable, "-I", str(script), "export-guard-patterns"],
                            capture_output=True)
    assert result.returncode != 0
    assert result.stdout == b""


@pytest.mark.parametrize("selection", [
    "empty", "relative", "missing", "directory", b"\xff", b"{", b"[]",
    b'{"version":1,"version":1,"patterns":["x"]}',
    b'{"version":1,"patterns":[],"patterns":["x"]}',
    b'{"version":1,"patterns":["x"],"extra":0}',
    b'{"patterns":["x"]}', b'{"version":1}',
    b'{"version":2,"patterns":["x"]}', b'{"version":true,"patterns":["x"]}',
    b'{"version":1.0,"patterns":["x"]}', b'{"version":1,"patterns":"x"}',
    b'{"version":1,"patterns":[]}', b'{"version":1,"patterns":["x",1]}',
    b'{"version":1,"patterns":["x",""]}', b'{"version":1,"patterns":["x","  "]}',
])
def test_invalid_guard_selection(tmp_path, monkeypatch, selection):
    writer = _load_module("guard_selection", WRITER)
    path = tmp_path / "policy.json"
    if isinstance(selection, bytes):
        path.write_bytes(selection)
    elif selection == "relative":
        monkeypatch.chdir(tmp_path)
        path.write_text('{"version":1,"patterns":["x"]}')
    name = {"empty": "", "relative": path.name, "directory": str(tmp_path)}.get(selection, str(path))
    monkeypatch.setenv("REVIEW_GUARD_PATTERNS", name)
    monkeypatch.setattr(writer, "plugin_ledger", lambda: ("ledger", tmp_path))
    monkeypatch.setenv("PYTHONPATH", "")
    expected = ("guard_file_unreadable" if selection in ("missing", "directory")
                else "guard_file_malformed")
    # Invalid receipt bytes would give a different refusal if projection ran first.
    result = writer.with_ledger_runtime(None, None, lambda rg: writer._write(
        rg, str(tmp_path / "unused.db"), b"{}", ITEM, None, None, "unused"))
    assert result == writer.refused(expected), result.line("unused")


# Observes the records constructor at each site in a fresh process that imports
# the merge gate first: the gate refuses any sibling module a process already
# holds, so nothing may import review_records or merge_pr_* before it.
CONSTRUCTOR = r"""
import io, json, os, sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
tests, tmp_path, site, selected = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4] == "1"
sys.path.insert(0, str(tests.parents[1] / "scripts"))
import merge_pr_gate as gate
sys.path.insert(1, str(tests))
import test_review_records as f
import review_records as writer
import review_receipts
import merge_pr_records as port
import merge_pr_context as context
import train_pr
import merge_pr_harden_sources as harden
import merge_pr_shadow as shadow
import review_migration_apply as migration
import waiver_asks as waiver
REPO, PR, URL, H1, H2, BASE, ITEM, OTHER = f.REPO, f.PR, f.URL, f.H1, f.H2, f.BASE, f.ITEM, f.OTHER

rg = writer.review_gate()
grants = f._load_module("grant_writer_constructor", f.GRANT_WRITER)
calls = []


class Captured(BaseException):
    pass


class Records:
    def __init__(self, database, **kwargs):
        calls.append(kwargs)
        if len(calls) == (2 if site == "prospective-round" else 1):
            raise Captured

    def database_paths(self):
        return None

    def _open(self):
        return nullcontext(None)


rg.ledger_records.LedgerRecords = Records
for module in (port, context, harden):
    module.SettlingRecords = Records
writer.plugin_ledger = lambda: ("ledger", tmp_path)
grants.records_writer().plugin_ledger = lambda: ("ledger", tmp_path)
context.plugin_root = lambda environ: str(tmp_path)
os.environ["PYTHONPATH"] = ""
migration.check_sources = lambda *args: None
migration.runtime = lambda: rg
policy = tmp_path / "policy.json"
patterns = ("walk/**", "A.py")
if selected:
    policy.write_text(json.dumps({"version": 1, "patterns": patterns}))
    os.environ["REVIEW_GUARD_PATTERNS"] = str(policy)


def project(data, *, guard_patterns):
    assert guard_patterns == (patterns if selected else review_receipts.GUARD_PATTERNS)
    if selected:
        policy.write_text("{}")
    return SimpleNamespace(fields={"repo": REPO, "pr": PR})


rg.receipt_document.project_document = project
rg.ledger_runtime.ledger_module = lambda name: SimpleNamespace(_require_pr_item=lambda *args: None)
waiver.chain = lambda *args: (
    SimpleNamespace(document={}, fields={"repo": REPO, "pr": PR}),
    [SimpleNamespace(payload={"findings": []})])
os.environ["LEDGER_DB"] = str(tmp_path / "ledger.db")
check = SimpleNamespace(check=lambda paths: None)
argv = [URL, H1, "--items", ITEM]
request = dict(database=str(tmp_path / "ledger.db"), command="audit")
if site == "prospective-round":
    request.update(command="round-cap", url=URL, round=4, item=ITEM)
receipt_path = tmp_path / "receipt.json"
receipt_path.write_text('{"verdict":"approved"}')
args = SimpleNamespace(write=True, dry_run=False, receipt=str(receipt_path),
                       store=str(tmp_path), reasons=None, db=request["database"], item=ITEM)
def member(head, *, formation=False):
    raw = json.dumps({"data": {"repository": {"defaultBranchRef": {"name": "main"}, "pullRequest": {
        "headRefOid": head, "baseRefOid": BASE, "state": "OPEN", "baseRefName": "main",
        "isDraft": False, "body": "", "changedFiles": 1}}}}).encode()
    if formation:
        return train_pr.admit_member(URL, PR, head, raw, (ITEM,))
    return train_pr.regate(None, dict(url=URL, pr=PR, items=[ITEM, OTHER]), head, raw, "", H1)

actions = {
    "recovery": lambda: port.main(["recover", *argv]),
    "write": lambda: writer._write(rg, request["database"], b"{}", ITEM, check, None, str(receipt_path)),
    "grant": lambda: grants.grant_request(request, store_check=check),
    "migration-apply": lambda: migration.apply(str(tmp_path / "snapshot"), {}, {}),
    "migration-reconcile": lambda: migration.reconcile(str(tmp_path / "snapshot"), {}, {}),
    "waiver": lambda: waiver.run(args, admission_checker=lambda args: True),
    "merge": lambda: gate.run(argv, environ={"LEDGER_DB": request["database"]},
                             gh=None, store_check=check, out=io.StringIO(), err=io.StringIO()),
    "wire1_pr1-form": lambda: member(H1, formation=True),
    "wire1_pr1-reviewed": lambda: member(H1),
    "wire1_pr1-update": lambda: member(H2),
    "harden-sources": lambda: harden.run(argv, environ={"LEDGER_DB": request["database"]},
                                       gh=None, store_check=check, out=io.StringIO(), err=io.StringIO()),
    "shadow": shadow.load_records,
    "prospective-round": lambda: grants.grant_request(request, store_check=check),
}
try:
    actions[site]()
except Captured:
    pass
else:
    raise AssertionError("the records constructor was not reached")
if site.startswith("wire1_pr1-"):
    assert os.environ["PYTHONPATH"] == str(tmp_path)
if selected and site == "write":
    assert calls[-1]["guard_patterns"] == patterns
    try:
        actions[site]()
    except rg.refusal.Refusal as failure:
        assert failure.name == "guard_file_malformed"
    else:
        raise AssertionError("guard_file_malformed was not raised")
else:
    assert calls[-1].get("guard_patterns") == review_receipts.GUARD_PATTERNS, site
print("constructor-ok")
"""


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("site", [
    "recovery", "write", "grant", "migration-apply", "migration-reconcile",
    "waiver", "merge", "harden-sources", "shadow", "prospective-round",
    "wire1_pr1-form", "wire1_pr1-reviewed", "wire1_pr1-update",
])
def test_records_constructor_guard_set(tmp_path, site, selected):
    """Observe the constructor boundary, not a source-code spelling."""
    done = subprocess.run(
        [sys.executable, "-I", "-B", "-c", CONSTRUCTOR, str(Path(__file__).resolve().parent),
         str(tmp_path), site, "1" if selected else "0"],
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1:] == ["constructor-ok"], done.stdout + done.stderr


def _settle_output_path(directory, prior):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "settle_path_helper", ROOT / "scripts" / "review_receipts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.settle_lane_output(directory, prior)


def _settled_with_probe(fixture, data, *, output_path=None, output_sha=None, prior="src/guard.py:1@" + "ab" * 8):
    """A settled sibling whose one lane-probe names `data`'s archive, and that archive on disk."""
    original = receipt()
    source, source_digest = fixture.publish("pr-12-sol-r1", original)
    assert fixture.write(source, source_digest)[0] == "written"
    directory = "pr-12-sol-r1-settled"
    expected = _settle_output_path(directory, prior)
    sibling = dict(original)
    sibling.update(
        settled_from={"receipt": "pr-12-sol-r1/review-run.json", "sha256": source_digest},
        settled_by=AGENT, settle_reason="fixed", settled_at="2026-11-23T00:00:00Z",
        resolved_carried=[{
            "cell": "harden", "file": "src/guard.py", "line": 1, "description": "bind the output",
            "evidence": "probed", "reach": "lane", "breaks": "avail", "cell_reason": None,
            "settle": {
                "kind": "lane-probe", "prior": prior, "root": prior, "raised_head": H1,
                "touched_hunks": [[[1, 1], [1, 1]]],
                "lane_probe": {
                    "lane": "sol", "launch_kind": "lane-launch", "served_model": original["served_model"],
                    "command": "test guard", "red": 1, "green": 0,
                    "output_sha256": (
                        output_sha if output_sha is not None
                        else hashlib.sha256(b"" if data is None else data).hexdigest()),
                    "output_path": output_path if output_path is not None else expected,
                },
            },
        }],
    )
    path, digest = fixture.publish(directory, sibling)
    leaf = path.parent / expected.split("/", 1)[1]
    if data is not None:
        leaf.write_bytes(data)
    return path, digest, expected, leaf


def _other_documents(fixture):
    return [event for event in fixture.events("doc.attached") if event["payload"].get("role") == "other"]


def test_a_mismatched_settle_output_refuses_and_still_writes_the_receipt(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest, _expected, leaf = _settled_with_probe(
        fixture, b"stored bytes\n", output_sha=hashlib.sha256(b"other bytes\n").hexdigest())
    state, value = fixture.write(path, digest)
    assert [state, value] == ["refused", "settle_output_mismatch"]
    assert _other_documents(fixture) == []
    assert len(fixture.events("review.receipt")) == 2
    assert leaf.read_bytes() == b"stored bytes\n"


def test_an_unexpected_settle_output_path_is_refused_unread(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.raw"
    secret.write_bytes(b"sk-" + b"a" * 20)
    path, digest, _expected, leaf = _settled_with_probe(
        fixture, None, output_path="outside/secret.raw",
        output_sha=hashlib.sha256(b"sk-" + b"a" * 20).hexdigest())
    state, value = fixture.write(path, digest)
    assert [state, value] == ["refused", "settle_output_path"], (state, value)
    assert _other_documents(fixture) == []
    assert len(fixture.events("review.receipt")) == 2
    assert not leaf.exists()
    assert secret.read_bytes() == b"sk-" + b"a" * 20


def test_a_credential_shaped_settle_output_is_refused_without_the_override(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    shaped = b"sk-" + b"a" * 20
    path, digest, _expected, leaf = _settled_with_probe(fixture, shaped)
    state, value = fixture.write(path, digest)
    assert [state, value] == ["refused", "settle_output_credential_shape"], (state, value)
    assert _other_documents(fixture) == []
    assert len(fixture.events("review.receipt")) == 2
    # The source archive is gone; the refusal must not have left a copy under
    # the document root. Reverting the scan to after placement fails this.
    leaf.unlink()
    documents = Path(fixture.db + ".documents")
    held = []
    if documents.exists():
        for found in documents.rglob("*"):
            if found.is_symlink() or not found.is_file():
                continue
            if found.read_bytes() == shaped:
                held.append(str(found))
    assert held == [], held


def test_a_missing_or_oversize_settle_output_still_writes_the_receipt(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest, _expected, _leaf = _settled_with_probe(fixture, None)
    state, value = fixture.write(path, digest)
    assert [state, value] == ["refused", "settle_output_missing"], (state, value)
    assert len(fixture.events("review.receipt")) == 2
    limit = int(re.search(
        r"^DOC_PATH_LIMIT = (\d+)$",
        (ROOT / "skills" / "_lib" / "ledger" / "schema.py").read_text(encoding="utf-8"),
        re.M,
    ).group(1))
    over = Fixture(tmp_path / "over", items=[ITEM], links=[(ITEM, URL)])
    blob = b"x" * (limit + 1)
    path, digest, _expected, leaf = _settled_with_probe(over, blob)
    state, value = over.write(path, digest)
    assert [state, value] == ["refused", "settle_output_oversize"], (state, value)
    assert _other_documents(over) == []
    assert len(over.events("review.receipt")) == 2
    assert not (Path(over.db + ".documents") / "settle-output").exists()


def test_a_symlinked_settle_output_is_not_followed(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    data = b"the real output\n"
    path, digest, _expected, leaf = _settled_with_probe(
        fixture, None, output_sha=hashlib.sha256(data).hexdigest())
    real = tmp_path / "real-output"
    real.write_bytes(data)
    leaf.symlink_to(real)
    state, value = fixture.write(path, digest)
    assert [state, value] == ["refused", "settle_output_symlink"], (state, value)
    assert _other_documents(fixture) == []
    assert real.read_bytes() == data
    escaped = tmp_path / "escaped"
    escaped.mkdir()
    linked = Fixture(tmp_path / "linked", items=[ITEM], links=[(ITEM, URL)])
    path, digest, expected, _leaf = _settled_with_probe(linked, data)
    docs = Path(linked.db + ".documents")
    docs.mkdir(mode=0o700)
    (docs / "settle-output").symlink_to(escaped)
    state, value = linked.write(path, digest)
    assert [state, value] == ["refused", "settle_output_symlink"], (state, value)
    assert _other_documents(linked) == []
    assert list(escaped.iterdir()) == []
    assert len(linked.events("review.receipt")) == 2


def test_an_existing_settle_output_with_wrong_bytes_is_not_replaced(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    data = b"the output to place\n"
    path, digest, expected, _leaf = _settled_with_probe(fixture, data)
    placed = Path(fixture.db + ".documents") / "settle-output" / hashlib.sha256(data).hexdigest()
    # Each folder by itself: mkdir(parents=True) gives its mode to the last one only,
    # and the writer refuses a document root the caller's umask left group-writable.
    placed.parent.parent.mkdir(mode=0o700)
    placed.parent.mkdir(mode=0o700)
    placed.write_bytes(b"wrong bytes")
    state, value = fixture.write(path, digest)
    assert [state, value] == ["refused", "settle_output_exists"], (state, value)
    assert placed.read_bytes() == b"wrong bytes"
    assert _other_documents(fixture) == []
    assert len(fixture.events("review.receipt")) == 2


def test_a_second_writer_run_adds_no_settle_output_document(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    data = b"placed once\n"
    path, digest, _expected, _leaf = _settled_with_probe(fixture, data)
    assert fixture.write(path, digest)[0] == "written"
    before = [event["id"] for event in _other_documents(fixture)]
    assert len(before) == 1
    state, value = fixture.write(path, digest)
    assert state == "already_recorded"
    assert [event["id"] for event in _other_documents(fixture)] == before


def test_a_settled_sibling_outside_its_folder_refuses_folder(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, _digest, _expected, _leaf = _settled_with_probe(fixture, b"bytes\n")
    document = json.loads(path.read_text(encoding="utf-8"))
    wrong, wrong_digest = fixture.publish("not-the-settled-folder", document)
    state, value = fixture.write(wrong, wrong_digest)
    assert [state, value] == ["refused", "settle_output_folder"], (state, value)
    assert len(fixture.events("review.receipt")) == 2


def test_a_settle_output_sha_that_is_not_a_digest_refuses_malformed(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest, _expected, _leaf = _settled_with_probe(
        fixture, b"bytes\n", output_sha="not-a-digest")
    state, value = fixture.write(path, digest)
    assert [state, value] == ["refused", "settle_output_malformed"], (state, value)
    assert len(fixture.events("review.receipt")) == 2
    assert _other_documents(fixture) == []


def test_a_settle_output_that_is_a_directory_refuses_unreadable(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    data = b"the output\n"
    path, digest, _expected, leaf = _settled_with_probe(
        fixture, None, output_sha=hashlib.sha256(data).hexdigest())
    leaf.mkdir()
    state, value = fixture.write(path, digest)
    assert [state, value] == ["refused", "settle_output_unreadable"], (state, value)
    assert len(fixture.events("review.receipt")) == 2
    assert _other_documents(fixture) == []


def test_an_attach_event_whose_sha_differs_refuses_sha(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import review_records as writer

    data = b"the output\n"
    digest = hashlib.sha256(data).hexdigest()
    prior = "src/guard.py:1@" + "ab" * 8
    directory = "pr-12-sol-r1-settled"
    expected = writer.toolkit_reader_module().settle_lane_output(directory, prior)
    doc_path = tmp_path / directory / "review-run.json"
    doc_path.parent.mkdir()
    doc_path.write_text("{}\n", encoding="utf-8")
    (doc_path.parent / expected.split("/", 1)[1]).write_bytes(data)
    home = tmp_path / "dbhome"
    home.mkdir()
    root = SimpleNamespace(
        home=str(home), name="ledger.db.documents", path=str(home / "ledger.db.documents"))
    document = {
        "pr": PR, "lane": "sol", "round": 1,
        "resolved_carried": [{
            "settle": {
                "kind": "lane-probe", "prior": prior,
                "lane_probe": {"output_sha256": digest, "output_path": expected},
            },
        }],
    }

    class Event:
        payload = {"sha256": "0" * 64}

    def attach_document(*_args, **_kwargs):
        return Event(), True

    @contextmanager
    def admitted(_records, _check):
        yield None

    schema = SimpleNamespace(DOC_PATH_LIMIT=16 * 1024 * 1024)
    doc_mod = SimpleNamespace(attach_document=attach_document)
    # These bytes have no credential shape. The double returns that result so
    # the sha check still runs; the child-process case calls the real scan.
    credscan = SimpleNamespace(scan=lambda data: ())

    def ledger_module(name):
        if name == "schema":
            return schema
        if name == "credscan":
            return credscan
        return doc_mod

    rg = SimpleNamespace(
        settlement=SimpleNamespace(LISTS=("resolved_carried",)),
        ledger_runtime=SimpleNamespace(ledger_module=ledger_module),
        receipt_writer=SimpleNamespace(admitted_writer=admitted),
    )
    with pytest.raises(writer._SettleOutputError) as caught:
        writer._attach_settled(rg, SimpleNamespace(root=root), None, document, str(doc_path), ITEM)
    assert caught.value.why == "settle_output_sha"


def test_an_unclassified_attach_exception_refuses_failed(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import review_records as writer

    assert writer._settle_why(RuntimeError("boom")) == "failed"
    outcome = writer._settle_outcome("failed")
    assert outcome.state == "refused"
    assert outcome.value == "settle_output_failed"


# --- check-outputs: the pre-publish judgement ---------------------------------------------
#
# The writer's real main() on `check-outputs`, only its StoreCheck the rig's.
# Credential shapes are built here and never written whole.

CHILD_CHECK = r"""
import functools, importlib.util, json, os, sys
config = json.loads(sys.argv[1])
spec = importlib.util.spec_from_file_location("review_records_under_test", config["writer"])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
rg = module.review_gate()
os.environ["PATH"] = config["path"]
os.environ["TMPDIR"] = config["lane_tmp"]
os.environ.pop("PYTHONPATH", None)
if config["pythonpath"] is not None:
    os.environ["PYTHONPATH"] = config["pythonpath"]
check = rg.store.StoreCheck(
    config["temp_roots"], str(rg.store.DATA_DIR / rg.store.SANDBOX_ROOTS_FILE),
    environ=os.environ, gettempdir=lambda: config["lane_tmp"],
)
module.check_outputs = functools.partial(module.check_outputs, plugin_check=check)
code = module.main(config["argv"])
print(json.dumps({"exit": code}))
"""

CHECK_SHAPE = ("xox" + "b-" + "Z9" * 8).encode("ascii")


def check_line(fixture: Fixture, request, *, path: str | None = None, context: str | None = None,
               raw: str | None = None) -> str:
    """check-outputs' one stdout line, its exit status asserted to go with it."""
    argv = ["check-outputs"] + ([] if context is None else ["--runtime-context", "pythonpath"])
    settings = {
        "writer": str(WRITER), "argv": argv, "path": fixture.path if path is None else path,
        "pythonpath": context, "lane_tmp": str(fixture.lane_tmp), "temp_roots": str(fixture.temp_roots),
    }
    done = subprocess.run(
        [sys.executable, "-I", "-B", "-c", CHILD_CHECK, json.dumps(settings)],
        input=json.dumps(request) if raw is None else raw, cwd=fixture.tmp, capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert len(lines) == 2, lines
    status = json.loads(lines[1])["exit"]
    assert status == (0 if lines[0] == "prepublish: ok" else 3), lines
    return lines[0]


def check_output(tmp: Path, name: str, data: bytes) -> dict:
    path = tmp / name
    path.write_bytes(data)
    return {"path": str(path), "sha256": hashlib.sha256(data).hexdigest()}


def check_receipt(data: bytes) -> dict:
    return {"b64": base64.b64encode(data).decode("ascii")}


def edit_plugin(fixture: Fixture, name: str, old: str, new: str) -> None:
    path = fixture.plugin / "ledger" / name
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_check_outputs_passes_clean_entries(tmp_path):
    fixture = Fixture(tmp_path)
    request = {"outputs": [check_output(tmp_path, "a", b"clean\n")], "receipts": [check_receipt(b"{}\n")]}
    assert check_line(fixture, request) == "prepublish: ok"


@pytest.mark.parametrize("kind", ["output", "receipt"])
def test_check_outputs_scans_with_the_loaded_plugins_shapes(tmp_path, kind):
    """A shape only the fixture plugin knows: the checkout's scanner would pass it."""
    fixture = Fixture(tmp_path)
    scanner = fixture.plugin / "ledger" / "credscan.py"
    with scanner.open("a", encoding="utf-8") as handle:
        handle.write('SHAPES = SHAPES + (("fixture-shape", re.compile(rb"zz9-fixture-[0-9]{4}")),)\n')
    data = b"holds zz9-fixture-" + b"1234\n"
    request = {"outputs": [], "receipts": []}
    request[kind + "s"] = [check_output(tmp_path, "a", data) if kind == "output" else check_receipt(data)]
    assert check_line(fixture, request) == f"prepublish: refused {kind} 0 credential_shape"


@pytest.mark.parametrize(
    ("kind", "constant", "shipped"),
    [("output", "DOC_PATH_LIMIT", 16777216), ("receipt", "DOC_INLINE_LIMIT", 65536)],
)
def test_check_outputs_takes_each_limit_from_the_loaded_plugin(tmp_path, kind, constant, shipped):
    fixture = Fixture(tmp_path)
    edit_plugin(fixture, "schema.py", f"{constant} = {shipped}\n", f"{constant} = 40\n")

    def entry(size: int) -> dict:
        data = b"x" * size
        return check_output(tmp_path, f"o{size}", data) if kind == "output" else check_receipt(data)

    request = {"outputs": [], "receipts": []}
    request[kind + "s"] = [entry(40)]
    assert check_line(fixture, request) == "prepublish: ok"
    request[kind + "s"] = [entry(40), entry(41)]
    assert check_line(fixture, request) == f"prepublish: refused {kind} 1 oversize"


@pytest.mark.parametrize(
    ("case", "name"),
    [("wrong-digest", "output_changed"), ("symlink", "output_symlink"), ("missing", "output_unreadable"),
     ("directory", "output_unreadable")],
)
def test_check_outputs_does_not_judge_an_output_it_cannot_bind(tmp_path, case, name):
    fixture = Fixture(tmp_path)
    entry = check_output(tmp_path, "real", b"the output\n")
    if case == "wrong-digest":
        entry["sha256"] = "0" * 64
    elif case == "symlink":
        (tmp_path / "link").symlink_to(entry["path"])
        entry["path"] = str(tmp_path / "link")
    elif case == "missing":
        entry["path"] = str(tmp_path / "absent")
    else:
        entry["path"] = str(private_dir(tmp_path / "folder"))
    assert check_line(fixture, {"outputs": [entry], "receipts": []}) == f"prepublish: unjudged {name}"


def test_check_outputs_names_the_first_refusal_over_any_unjudged_entry(tmp_path):
    fixture = Fixture(tmp_path)
    changed = check_output(tmp_path, "changed", b"clean\n") | {"sha256": "0" * 64}
    shaped = check_output(tmp_path, "shaped", b"key " + CHECK_SHAPE + b"\n")
    clean = check_output(tmp_path, "clean", b"clean\n")
    receipts = [check_receipt(b"{}\n"), check_receipt(b'{"a": "' + b"x " + CHECK_SHAPE + b'"}\n')]
    request = {"outputs": [changed, clean, shaped, shaped], "receipts": receipts}
    assert check_line(fixture, request) == "prepublish: refused output 2 credential_shape"
    request = {"outputs": [changed], "receipts": receipts}
    assert check_line(fixture, request) == "prepublish: refused receipt 1 credential_shape"


def test_check_outputs_does_not_call_an_entry_its_scan_failed_on_ok(tmp_path):
    fixture = Fixture(tmp_path)
    with (fixture.plugin / "ledger" / "credscan.py").open("a", encoding="utf-8") as handle:
        handle.write("def scan(data):\n    raise RuntimeError('boom')\n")
    request = {"outputs": [check_output(tmp_path, "a", b"clean\n")], "receipts": []}
    assert check_line(fixture, request) == "prepublish: unjudged check_failed"


def test_check_outputs_does_not_judge_a_receipt_that_is_not_base64(tmp_path):
    fixture = Fixture(tmp_path)
    request = {"outputs": [], "receipts": [{"b64": "not base64!"}]}
    assert check_line(fixture, request) == "prepublish: unjudged receipt_unreadable"


GOOD_ENTRY = {"path": "/abs/output", "sha256": "0" * 64}


@pytest.mark.parametrize(
    "request_",
    [
        pytest.param([], id="not-an-object"),
        pytest.param({"outputs": []}, id="missing-key"),
        pytest.param({"outputs": [], "receipts": [], "db": "/x"}, id="extra-key"),
        pytest.param({"Outputs": [], "receipts": []}, id="other-case"),
        pytest.param({"outputs": {}, "receipts": []}, id="outputs-not-a-list"),
        pytest.param({"outputs": [], "receipts": {}}, id="receipts-not-a-list"),
        pytest.param({"outputs": [GOOD_ENTRY | {"path": "rel/output"}], "receipts": []}, id="relative-path"),
        pytest.param({"outputs": [GOOD_ENTRY | {"sha256": "A" * 64}], "receipts": []}, id="upper-digest"),
        pytest.param({"outputs": [GOOD_ENTRY | {"sha256": "0" * 63}], "receipts": []}, id="short-digest"),
        pytest.param({"outputs": [GOOD_ENTRY | {"allow": True}], "receipts": []}, id="extra-entry-key"),
        pytest.param({"outputs": [], "receipts": [{"b64": 1}]}, id="b64-not-text"),
        pytest.param({"outputs": [], "receipts": [{"b64": "", "a": 1}]}, id="extra-receipt-key"),
    ],
)
def test_check_outputs_refuses_a_request_outside_its_shape(tmp_path, request_):
    fixture = Fixture(tmp_path)
    assert check_line(fixture, request_) == "prepublish: unjudged request_invalid"


def test_check_outputs_refuses_input_that_is_not_json(tmp_path):
    fixture = Fixture(tmp_path)
    assert check_line(fixture, None, raw="{not json") == "prepublish: unjudged request_invalid"


def test_check_outputs_loads_the_ledger_as_write_does(tmp_path):
    fixture = Fixture(tmp_path)
    request = {"outputs": [], "receipts": [check_receipt(b"{}\n")]}
    bare = no_ledger_path(tmp_path)
    assert check_line(fixture, request, path=bare) == "prepublish: unjudged ledger_plugin_missing"
    assert check_line(fixture, request, path=bare, context=str(fixture.plugin)) == "prepublish: ok"
    assert check_line(fixture, request, context="plugin") == "prepublish: unjudged ledger_plugin_invalid"


@pytest.mark.parametrize("case", ["exact", "missing", "altered"])
def test_original_reviewed_patch_is_retained_and_digest_bound(tmp_path, case):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    patch = b"diff --git a/card.md b/card.md\n--- a/card.md\n+++ b/card.md\n@@ -1 +1 @@\n-old\n+reviewed\n"
    sha = hashlib.sha256(patch).hexdigest()
    path, digest = fixture.publish("pr-12-sol-r1", receipt(reviewed_patch_sha256=sha))
    original = fixture.scratch.parent / "pr-12-sol-r1.patch"
    if case != "missing":
        original.write_bytes(patch + (b"\n" if case == "altered" else b""))
    result = fixture.write(path, digest)
    if case != "exact":
        assert result == ["refused", "receipt_doc_missing" if case == "missing" else "patch_sha256_mismatch"]
        assert fixture.events("review.receipt") == []
        return
    assert result[0] == "written", result
    [attached] = [e for e in fixture.events("doc.attached") if e["payload"]["role"] == "other"]
    assert attached["payload"]["sha256"] == sha
    retained = Path(fixture.db + ".documents") / attached["payload"]["path"]
    assert retained.read_bytes() == patch
    config = dict(query="patch-content", patch_digest=sha, url=URL, repo=REPO, pr=PR,
                  head=H2, files=FILES)
    before = fixture.write(path, digest, ITEM, **config)
    assert before["data"] == patch.hex()
    assert fixture.write(path, digest) == ["already_recorded", result[1]]
    assert len([e for e in fixture.events("doc.attached") if e["payload"]["role"] == "other"]) == 1
    retained.write_bytes(patch + b"\n")
    after = fixture.write(path, digest, ITEM, **config)
    assert after["data"] is None
    assert after["identity"] != before["identity"], "damaged retained bytes must invalidate cached proof"


def test_patch_publication_interrupted_then_concurrent_reruns(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    patch = b"diff --git a/card.md b/card.md\n--- a/card.md\n+++ b/card.md\n@@ -1 +1 @@\n-old\n+new\n"
    path, digest = fixture.publish(
        "pr-12-sol-r1", receipt(reviewed_patch_sha256=hashlib.sha256(patch).hexdigest()))
    (fixture.scratch.parent / "pr-12-sol-r1.patch").write_bytes(patch)
    assert fixture.write(path, digest, interrupt_receipt=True) == ["refused", "receipt_doc_missing"]
    assert fixture.events("review.receipt") == []
    assert len(fixture.events("doc.attached")) == 1
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda _: fixture.write(path, digest), range(2)))
    assert sorted(a[0] for a in answers) == ["already_recorded", "written"]
    assert len({a[1] for a in answers}) == 1
    assert len(fixture.events("review.receipt")) == 1
    assert len(fixture.events("doc.attached")) == 2


@pytest.mark.parametrize("case", ["missing", "ambiguous", "sqlite"])
def test_retained_patch_lookup_errors_grant_no_evidence(tmp_path, case):
    links = [(ITEM, URL), (OTHER, URL)] if case == "ambiguous" else []
    fixture = Fixture(tmp_path, items=[ITEM, OTHER], links=links)
    path, digest = fixture.publish("pr-12-sol-r1", receipt())
    assert fixture.write(path, digest, query="retained-patch", sqlite_error=case == "sqlite") is None


@pytest.mark.parametrize("patch_stem", [
    "pr-12-sol-r1", "pr-12-codex-r1", "pr-12-claude-empirical-r1",
    "pr-13-sol-r1", "pr-12-sol-r2",
])
def test_fallback_patch_uses_requested_lane_stem(tmp_path, patch_stem):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    patch = b"diff --git a/card.md b/card.md\n--- a/card.md\n+++ b/card.md\n@@ -1 +1 @@\n-old\n+reviewed\n"
    sha = hashlib.sha256(patch).hexdigest()
    path, digest = fixture.publish(
        "pr-12-sol-r1", receipt("codex", served_model="gpt-5.5", reviewed_patch_sha256=sha))
    (fixture.scratch.parent / f"{patch_stem}.patch").write_bytes(patch)
    result = fixture.write(path, digest)
    if patch_stem != "pr-12-sol-r1":
        assert result == ["refused", "receipt_doc_missing"], result
        assert fixture.events("review.receipt") == []
        return
    assert result[0] == "written", result
    [attached] = [e for e in fixture.events("doc.attached") if e["payload"]["role"] == "other"]
    assert attached["payload"]["sha256"] == sha
    retained = Path(fixture.db + ".documents") / attached["payload"]["path"]
    assert retained.read_bytes() == patch
    [event] = fixture.events("review.receipt")
    assert event["payload"]["lane"] == "codex"


@pytest.mark.parametrize("directory", [
    "pr-13-sol-r1", "pr-12-sol-r2", "pr-12-claude-empirical-r1",
    "pr-12-Sol-r1", "pr-12-sol-r1 ", "pr-12-sol-r1-extra",
])
def test_fallback_patch_refuses_unrelated_receipt_directory(tmp_path, directory):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    patch = b"diff --git a/card.md b/card.md\n--- a/card.md\n+++ b/card.md\n@@ -1 +1 @@\n-old\n+reviewed\n"
    path, digest = fixture.publish(
        directory, receipt("codex", served_model="gpt-5.5",
                           reviewed_patch_sha256=hashlib.sha256(patch).hexdigest()))
    (fixture.scratch.parent / f"{directory}.patch").write_bytes(patch)
    assert fixture.write(path, digest) == ["refused", "receipt_doc_missing"]
    assert fixture.events("review.receipt") == []


@pytest.mark.parametrize("cell", ["nit", "block"])
def test_a_published_alias_chain_keeps_two_hardens_and_asks_one_child_per_root(tmp_path, cell):
    """Run the writer and hardening stage in a child with its own ledger environment."""
    home = private_dir(tmp_path / "home")
    done = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "alias-chain", cell, str(tmp_path)],
                          capture_output=True, text=True, env={"PATH": os.environ["PATH"], "HOME": str(home)})
    assert done.returncode == 0, done.stdout + done.stderr


def alias_chain(tmp: Path, cell: str) -> None:
    import runpy
    import types

    sys.path.insert(0, str(ROOT / "scripts"))
    import merge_pr_records as port
    import test_merge_pr_records as records

    rg = port.RG
    reader = types.SimpleNamespace(**runpy.run_path(str(ROOT / "scripts" / "review_receipts.py")))
    runner = runpy.run_path(str(ROOT / "scripts" / "review"))
    fixture = Fixture(tmp, items=[ITEM], links=[(ITEM, URL)])
    os.environ.update(PYTHONPATH=str(fixture.plugin), TMPDIR=str(fixture.lane_tmp),
                      PATH=fixture.path, LEDGER_DB=fixture.db)
    check = rg.store.StoreCheck(str(fixture.temp_roots), str(rg.store.DATA_DIR / rg.store.SANDBOX_ROOTS_FILE),
                                environ=os.environ, gettempdir=lambda: str(fixture.lane_tmp))
    inner = port.SettlingRecords(fixture.db, plugin_check=check, guard_patterns=records.reader.GUARD_PATTERNS)
    inner.database_paths()
    subject = records.subject()
    alias = dict(cell=cell, file="src/guard.py", line=7, description="The guard reads a stale field",
                 evidence="probed", reach="lane", breaks="docs" if cell == "nit" else "gate", cell_reason=None)
    same = dict(alias, cell="harden", breaks="avail")
    other = dict(same, description="Bind the child proof to its origin")

    def publish(number, head, findings, previous=None, lane="sol"):
        doc = receipt(lane, number, head)
        doc.update(records.document(lane, head=head))
        if previous is not None:
            prior, event = previous
            hardened, _ = runner["prior_hardened"](reader, Path("previous"), prior)
            entries = runner["prior_reconcile_entries"](reader, Path("previous"), prior)
            findings = reader.reconcile(entries, findings, {})
            doc.update(reader.carry_forward(prior, hardened, findings, {}))
            doc.update(prior_receipt={"sha256": event.payload["doc_sha256"]}, reconcile_base=prior["reviewed_head"],
                       reconcile_diff_sha256="d" * 64, reconcile_rule=2, blind_violated=[])
        doc["findings"] = findings
        counts = {name: sum(f["cell"] == name for f in findings) for name in ("block", "harden", "nit")}
        counts["block"] += len(doc["blocks_carried"])
        doc.update(cells=counts, open_bugs=counts["block"], verdict="changes_requested" if counts["block"] else "approved")
        event = rg.receipt_writer.write_receipt(json.dumps(doc).encode(), records=inner, store_check=check).event
        return doc, event

    first = publish(1, records.A, [alias])
    second = publish(2, records.A, [other], first)
    assert second[0]["findings"][0]["residual_root"] is None, "reworded harden must have its own root"
    third = publish(3, records.H, [same], second)
    assert third[0]["findings"][0]["residual_root"] == reader.carried_id(alias)
    publish(4, records.H, [], third)
    publish(1, records.H, [], lane="claude-empirical")
    roots = [rg.receipt_document.finding_id(gap) for gap in (other, same)]
    assert {e["finding_id"] for e in inner.hardening_sources(subject, ITEM)} == set(roots)
    for number, root in enumerate(roots):
        with pytest.raises(rg.refusal.Refusal) as caught:
            inner.hardening(subject, ITEM)
        assert caught.value.name == "hardening_missing"
        if number == 1:
            assert root in caught.value.detail
        child = f"it-alias-{number}"
        with inner._open(write=True) as lg:
            lg.append(kind="item.created", item_id=child, idempotency_key="create:" + child,
                      payload=dict(type="ticket", title="Follow up", source=f"{ITEM}:harden:{root}"))
            lg.append(kind="item.linked", item_id=child, idempotency_key="parent:" + child,
                      payload=dict(rel="child-of", target=ITEM))
    assert {covered[0] for covered in inner.hardening(subject, ITEM)[1]} == set(roots)

# --- (r) recorded-slot and the rerun link ---------------------------------------------------
#
# recorded-slot names the newest receipt document the ledger records for one
# slot (pull request, lane, round, head). scripts/review names a failed attempt it
# replaces (rerun_of) only when that document's sha256 is the replaced file's; the
# runner-level cases are in test_review_run.py. The vendored writer takes rerun_of
# only for the slot's newest document, and only for a crashed or unparseable one.


def slot(fixture: Fixture, lane: str = "sol", round_number: int = 1, head: str = H1, *,
         db: str | None = None) -> list:
    """recorded_slot's outcome for one slot of the fixture pull request."""
    return fixture.write(Path("/unused"), "0" * 64, query="recorded-slot",
                         slot=[db or fixture.db, REPO, PR, lane, round_number, head])


def slot_main(fixture: Fixture, argv: list) -> subprocess.CompletedProcess:
    """The writer's real main() on a recorded-slot command, with the rig's StoreCheck."""
    settings = {
        "writer": str(WRITER), "argv": argv, "path": fixture.path, "pythonpath": None,
        "lane_tmp": str(fixture.lane_tmp), "temp_roots": str(fixture.temp_roots),
    }
    return subprocess.run(
        [sys.executable, "-I", "-B", "-c", CHILD_MAIN, json.dumps(settings)],
        cwd=fixture.tmp, capture_output=True, text=True,
    )


def test_recorded_slot_names_the_newest_document_the_ledger_records_for_the_slot(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    assert slot(fixture) == ["skipped", "slot_empty"]
    path, failed = fixture.publish("pr-12-sol-r1", receipt(verdict="crashed"))
    state, failed_id = fixture.write(path, failed)
    assert state == "written"
    assert slot(fixture) == ["recorded", f"{failed} {failed_id}"]
    path, rerun = fixture.publish("pr-12-sol-r1", receipt(rerun_of={"sha256": failed}))
    state, rerun_id = fixture.write(path, rerun)
    assert state == "written"
    assert slot(fixture) == ["recorded", f"{rerun} {rerun_id}"]
    for other in (dict(lane="claude-empirical"), dict(round_number=2), dict(head=H2)):
        assert slot(fixture, **other) == ["skipped", "slot_empty"], other


@pytest.mark.parametrize("case", ["missing", "altered"])
def test_recorded_slot_rechecks_the_document_returned_by_the_port(tmp_path, case):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt(verdict="crashed"))
    assert fixture.write(path, digest)[0] == "written"
    answer = fixture.write(path, digest, query="recorded-slot", port_document=case,
                           slot=[fixture.db, REPO, PR, "sol", 1, H1])
    assert answer == ["skipped", "receipt_doc_altered"]


@pytest.mark.parametrize("case", ["no-database", "no-link", "two-links", "altered"])
def test_recorded_slot_never_answers_recorded_without_proof(tmp_path, case):
    links = {"no-link": [], "two-links": [(ITEM, URL), (OTHER, URL)]}.get(case, [(ITEM, URL)])
    fixture = Fixture(tmp_path, items=[ITEM, OTHER], links=links)
    path, digest = fixture.publish("pr-12-sol-r1", receipt(verdict="crashed"))
    if case == "no-database":
        absent = fixture.store / "absent.db"
        answer = slot(fixture, db=str(absent))
        assert answer[0] != "recorded", answer
        assert not absent.exists(), "a lookup never creates a database"
        return
    if case == "altered":
        assert fixture.write(path, digest)[0] == "written"
        assert slot(fixture)[0] == "recorded"
        # One altered stored byte of the attached document, in a copy of the database.
        altered = private_dir(tmp_path / "altered") / "ledger.db"
        shutil.copy2(fixture.db, altered)
        [document] = fixture.events("doc.attached")
        content = bytearray(path.read_bytes())
        content[0] ^= 0x01
        connection = sqlite3.connect(altered)
        try:
            (payload,) = connection.execute(
                "SELECT payload FROM events WHERE id = ?", (document["id"],)).fetchone()
            changed = json.loads(payload)
            changed["content_b64"] = base64.b64encode(bytes(content)).decode("ascii")
            connection.execute("DROP TRIGGER events_no_update")
            connection.execute("UPDATE events SET payload = ? WHERE id = ?",
                               (json.dumps(changed, sort_keys=True, separators=(",", ":")), document["id"]))
            connection.commit()
        finally:
            connection.close()
        assert slot(fixture, db=str(altered)) == ["refused", "receipt_doc_altered"]
        return
    expected = {"no-link": "pr_item_missing", "two-links": "pr_item_ambiguous"}[case]
    assert slot(fixture) == ["skipped", expected]


def test_recorded_slot_prints_one_line_of_its_grammar(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, digest = fixture.publish("pr-12-sol-r1", receipt(verdict="crashed"))
    state, event_id = fixture.write(path, digest)
    assert state == "written"
    argv = ["recorded-slot", "--db", fixture.db, "--repo", REPO, "--pr", str(PR), "--lane", "sol",
            "--round", "1", "--head", H1]
    done = slot_main(fixture, argv)
    assert done.stdout.splitlines() == [f"slot: recorded {digest} {event_id}", json.dumps({"exit": 0})], done.stderr
    done = slot_main(fixture, argv[:-1] + [H2])
    assert done.stdout.splitlines() == ["slot: unknown slot_empty", json.dumps({"exit": 3})], done.stderr
    # Each near miss of an argument is a usage error: no line, exit 2.
    for name, value in (("--head", "A" * 40), ("--head", H1[:-1]), ("--pr", "012"), ("--pr", "x"),
                        ("--round", "0"), ("--lane", "Sol"), ("--repo", "example"),
                        ("--db", "ledger.db")):
        changed = list(argv)
        changed[changed.index(name) + 1] = value
        done = slot_main(fixture, changed)
        assert (done.returncode, done.stdout) == (2, ""), (name, value, done.stdout)


def rounds(fixture: Fixture, lane: str = "sol", *, db: str | None = None) -> list:
    """lane_rounds's outcome for one lane of the fixture pull request."""
    return fixture.write(Path("/unused"), "0" * 64, query="lane-rounds",
                         rounds=[db or fixture.db, REPO, PR, lane])


def test_lane_rounds_lists_every_receipt_of_the_lane_at_any_round_and_head(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    assert rounds(fixture) == ["read", "[]"]
    scratch = "/review/scratch-1"
    lost = {"reason": "review_run_lane_failed", "exit_code": 9, "log_path": f"{scratch}/pr-12-sol-r1.launcher.log",
            "raw_output_path": None}
    path, failed = fixture.publish("pr-12-sol-r1", receipt(verdict="crashed", failure=lost))
    first = fixture.write(path, failed)[1]
    path, rerun = fixture.publish("pr-12-sol-r1", receipt(
        rerun_of={"sha256": failed}, result_path=f"{scratch}/pr-12-sol-r1.rerun-1.output.md", result_sha256="e" * 64))
    second = fixture.write(path, rerun)[1]
    path, later = fixture.publish("pr-12-sol-r2", receipt(round_number=2, head=H2, prior=("pr-12-sol-r1", rerun)))
    third = fixture.write(path, later)[1]
    path, other = fixture.publish("pr-12-claude-empirical-r1", receipt(lane="claude-empirical"))
    fourth = fixture.write(path, other)[1]
    state, listed = rounds(fixture)
    assert state == "read"
    assert json.loads(listed) == [
        {"round": 1, "head": H1, "lane": "sol", "verdict": "crashed", "digest": failed, "event": int(first),
         "scratch": scratch},
        {"round": 1, "head": H1, "lane": "sol", "verdict": "approved", "digest": rerun, "event": int(second),
         "scratch": scratch},
        {"round": 2, "head": H2, "lane": "sol", "verdict": "approved", "digest": later, "event": int(third),
         "scratch": None},
    ]
    assert [entry["event"] for entry in json.loads(rounds(fixture, "claude-empirical")[1])] == [int(fourth)]


def test_lane_rounds_gives_a_sol_run_the_codex_receipts_too(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    fallback = receipt("codex", served_model="gpt-5.5", requested_model="gpt-5.5")
    assert fixture.publish_and_write("pr-12-sol-r1", fallback)[0] == "written"
    assert [entry["lane"] for entry in json.loads(rounds(fixture)[1])] == ["codex"]
    assert rounds(fixture, "claude-empirical") == ["read", "[]"]


@pytest.mark.parametrize("value", [
    "relative/pr-12-sol-r1.output.md", "/s/../s/pr-12-sol-r1.output.md", "/s p/pr-12-sol-r1.output.md",
    "/s/pr-12-sol-r2.output.md", "/s/pr-13-sol-r1.output.md", "/s/notes.md", "/s/pr-12-sol-r1.output.md\n",
])
def test_lane_rounds_names_no_scratch_from_a_path_that_is_not_this_rounds(tmp_path, value):
    """Read from the document's bytes; the good form beside each near miss names its folder."""
    module = _load_module("review_records_scratch", WRITER)
    document = {"result_path": value, "failure": None}
    assert module.receipt_scratch(json.dumps(document).encode(), PR, 1) is None
    document["result_path"] = "/s/pr-12-sol-r1.output.md"
    assert module.receipt_scratch(json.dumps(document).encode(), PR, 1) == "/s"


@pytest.mark.parametrize("case,expected", [
    ("no-link", ["skipped", "pr_item_missing"]), ("two-links", ["skipped", "pr_item_ambiguous"]),
    ("no-database", None),
])
def test_lane_rounds_never_answers_read_when_the_rounds_cannot_be_read(tmp_path, case, expected):
    links = {"no-link": [], "two-links": [(ITEM, URL), (OTHER, URL)]}.get(case, [(ITEM, URL)])
    fixture = Fixture(tmp_path, items=[ITEM, OTHER], links=links)
    absent = fixture.store / "absent.db"
    answer = rounds(fixture, db=str(absent) if case == "no-database" else None)
    assert answer[0] != "read", answer
    assert expected is None or answer == expected
    assert not absent.exists(), "a lookup never creates a database"


def test_lane_rounds_prints_one_line_of_its_grammar_and_writes_nothing(tmp_path):
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    fixture.publish_and_write("pr-12-sol-r1", receipt())
    before = fixture.events()
    argv = ["lane-rounds", "--db", fixture.db, "--repo", REPO, "--pr", str(PR), "--lane", "sol"]
    line, status = slot_main(fixture, argv).stdout.splitlines()
    assert re.fullmatch(r"rounds: read \[\{.*\}\]", line) and json.loads(status) == {"exit": 0}, line
    absent = [*argv]
    absent[2] = str(fixture.store / "absent.db")
    line, status = slot_main(fixture, absent).stdout.splitlines()
    assert re.fullmatch(r"rounds: unknown [a-z0-9_]+", line) and json.loads(status) == {"exit": 3}, line
    assert fixture.events() == before
    for name, value in (("--pr", "012"), ("--lane", "Sol"), ("--repo", "example"), ("--db", "ledger.db")):
        changed = list(argv)
        changed[changed.index(name) + 1] = value
        done = slot_main(fixture, changed)
        assert (done.returncode, done.stdout) == (2, ""), (name, value, done.stdout)


def launch_with_competitor(case, fault):
    """Hold the fixture agent at its input until a competing writer has acted."""
    from concurrent.futures import ThreadPoolExecutor
    import time

    raw = case.fixture.root / "result.events.jsonl"
    case.completed.rename(case.completed.with_name("original-input"))
    os.mkfifo(case.completed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        launch = pool.submit(case.run_case, 0)
        while not launch.done():
            try:
                fd = os.open(case.completed, os.O_WRONLY | os.O_NONBLOCK)
            except OSError as exc:
                if exc.errno != errno.ENXIO:
                    raise
                time.sleep(0.01)
                continue
            with os.fdopen(fd, "w") as stream:
                if fault == "identity":
                    raw.rename(raw.with_name("original-stream"))
                    raw.write_bytes(b"competitor")
                else:
                    (raw.parent / "result.output.md").write_bytes(b"competitor")
                stream.write(case.payload)
            break
        return launch.result()


def direct_launch(text, fault=None):
    # Keep the unittest fixture local: pytest must not collect its other cases.
    import test_lane_launch_work_kind

    class Launch(test_lane_launch_work_kind.CapacityRetryTests):
        def runTest(self):
            event = {"type": "agent_end", "isTerminal": True, "messages": [{
                "role": "assistant", "stopReason": "stop", "provider": "openai-codex",
                "model": "gpt-5.6-sol", "content": [{"type": "text", "text": text}],
            }]}
            self.payload = json.dumps(event) + "\n"
            if fault:
                result = launch_with_competitor(self, fault)
            else:
                self.completed.write_text(self.payload)
                result = self.run_case(0)
            self.result, self.count, self.delays = result
            paths = dict(line.split("=", 1) for line in self.result.stdout.splitlines()
                         if line.startswith("LANE_") and "=" in line)
            self.raw = Path(paths["LANE_RAW_OUTPUT_PATH"])
            self.result_path = paths["LANE_RESULT_PATH"]
            self.published = Path(self.result_path).exists()
            original = self.raw.with_name("original-stream") if fault == "identity" else self.raw
            self.captured = original.read_bytes()
            if fault:
                other = self.raw if fault == "identity" else Path(paths["LANE_OUTPUT_PATH"])
                self.competitor = other.read_bytes()
            self.done = Path(paths["LANE_DONE_PATH"]).read_text().splitlines()
            ledger = self.fixture.scratch / "spawns.tsv"
            self.spawns = ledger.read_text().splitlines() if ledger.exists() else []

    launch = Launch("runTest")
    outcome = launch.run()
    assert outcome.wasSuccessful(), outcome.errors + outcome.failures
    return launch


def test_unencodable_result_records_unverifiable_spawn():
    launch = direct_launch("answer" + chr(0xD800))
    assert launch.count == 1 and not launch.delays
    assert launch.captured == launch.payload.encode()
    assert launch.result.returncode == 85, launch.result.stderr
    assert "lane_capture_failed" not in launch.result.stderr
    assert "lane_return_unverifiable" in launch.result.stderr.splitlines()
    assert launch.done == ["85", "lane_return_unverifiable"]
    assert not launch.published
    row, = launch.spawns
    fields = row.split("\t")
    assert "openai-codex/gpt-5.6-sol" in fields and launch.result_path in fields
    assert "exit=lane_return_unverifiable" in fields and "retry=0" in fields


@pytest.mark.parametrize("fault", ["identity", "publication"])
def test_direct_capture_fault_preserves_evidence(fault):
    launch = direct_launch("answer", fault)
    assert launch.result.returncode == 2
    assert launch.count == 1 and not launch.delays
    assert launch.captured == launch.payload.encode() and launch.competitor == b"competitor"
    assert launch.done[0] == "2" and not launch.spawns and not launch.published
    diagnostics = launch.result.stderr.splitlines()
    expected = f"lane_capture_failed: inspect {launch.raw}"
    if fault == "identity":
        expected += f" and {launch.raw.with_name('result.events.attempt-1.jsonl')}"
        assert f"lane_capture_failed: {launch.raw}: unsafe or changed capture: {launch.raw.name}" in diagnostics
    else:
        assert any(line.startswith("lane_capture_failed: ") and
                   line.endswith(": unsafe or changed capture: result.output.md") for line in diagnostics)
    assert expected in diagnostics, "capture diagnostic must name every evidence path"


def check_embedded_scan(tmp_path, index, event):
    # Run the quoted Python command alone. A downstream verify or publish
    # refusal must not mask a scanner that accepted another writer's bytes.
    launcher = (ROOT / "scripts/lane-launch.sh").read_text()
    fragments = launcher.split("""' "$raw_out" "$capture_id"; then""")
    body = fragments[index].rsplit("python3 -I -c '", 1)[1]
    raw = tmp_path / "result.events.jsonl"
    payload = json.dumps(event) + "\n"
    raw.write_text(payload)
    info = raw.stat()
    command = ["python3", "-B", "-I", "-c", body, str(raw), f"{info.st_dev}:{info.st_ino}"]
    assert subprocess.run(command).returncode == 0
    os.link(raw, tmp_path / "alias")
    linked = subprocess.run(command).returncode
    replacement = tmp_path / "replacement"
    replacement.write_text(payload)
    replacement.replace(raw)
    replaced = subprocess.run(command).returncode
    assert (linked, replaced) == (2, 2), "scanner must reject extra links and substituted inodes"


def test_capacity_scan_checks_capture(tmp_path):
    check_embedded_scan(tmp_path, 0, {"type": "error", "message": "model is at capacity"})


def test_background_scan_checks_capture(tmp_path):
    check_embedded_scan(tmp_path, 1, {"message": {
        "role": "toolResult", "toolName": "bash", "details": {"async": True},
        "content": [{"text": "Backgrounded as job 1"}],
    }})


def test_capture_rename_collision_keeps_errno_and_files(tmp_path):
    capture = SimpleNamespace(**runpy.run_path(str(ROOT / "scripts/lane_process.py")))
    src, dst = tmp_path / "raw", tmp_path / "archive"
    src.write_bytes(b"first")
    dst.write_bytes(b"second")
    before = [(p.stat().st_ino, p.read_bytes()) for p in (src, dst)]
    with capture.capture_parent(src) as folder:
        with pytest.raises(OSError) as error:
            capture.move_once(folder, src.name, folder, dst.name, capture.identity(src.stat()))
    assert error.value.errno == errno.EEXIST
    assert [(p.stat().st_ino, p.read_bytes()) for p in (src, dst)] == before


@pytest.fixture
def sol_runner(tmp_path, monkeypatch):
    """Real runner and capture, with a local executable in place of the lane."""
    runner = SimpleNamespace(**runpy.run_path(str(ROOT / "scripts/review"), run_name="review_capture"))
    repo = private_dir(tmp_path / "repo")
    scratch = private_dir(tmp_path / "scratch")
    launcher = tmp_path / "lane-launch.sh"
    launcher.write_text(f"#!{sys.executable} -B\n" + r'''
import json, sys
from pathlib import Path
brief, result = map(Path, sys.argv[-2:])
stem = str(result)[:-5]
raw, output = Path(stem + ".events.jsonl"), Path(stem + ".output.md")
handback = result.parent / "handback" / (sys.argv[sys.argv.index("--id")+1] + "-r1")
action = brief.read_text().splitlines()[-1]
if ".retry." in result.name:
    action = "refuse"
if ".rephrase." in result.name:
    action = "refuse" if action == "twice" else "ok"
print("LANE_RESULT_PATH=" + str(result) + (".wrong" if action == "wrong" else ""))
print("LANE_RAW_OUTPUT_PATH=" + str(raw))
print("LANE_CWD=" + str(handback / "cwd-test"))
if action == "crash":
    sys.exit(9)
if action in ("refuse", "twice", "stale"):
    raw.write_text(json.dumps({"type":"agent_end", "isTerminal":True, "messages":[
        {"role":"assistant","stopReason":"error","errorMessage":"blocked (code=cyber_policy)"}]}))
else:
    raw.write_bytes(b'{"type":"agent_end","isTerminal":true}\n')
if action == "stale":
    sys.exit(9)
print(f"LANE_CAPTURE_ID={raw.stat().st_dev}:{raw.stat().st_ino}")
if action in ("refuse", "twice"):
    sys.exit(9)
if action in ("malformed", "plant"):
    if action == "plant":
        Path(stem[:-7] + ".retry.result.events.jsonl").write_bytes(b"planted")
    print("lane_return_malformed_json")
    sys.exit(81)
output.write_text("Settle: open — the original defect is still reachable\n")
result.write_text(json.dumps(dict(schema="lane-result/v1", served_model="model",
    raw_output_path=str(raw), output_path=str(output), handback_path=str(handback))))
''')
    launcher.chmod(0o700)
    reader = SimpleNamespace(served_matches=lambda a, b: a == b, carried_id=lambda e: "claim",
                             family=lambda m: "family", LANE_FAMILY={"sol": "family"},
                             SETTLE_LAUNCH_KINDS={"sol": "review"},
                             SOL_REFUSAL_BRIEFS=("original", "rephrase"), SOL_REFUSAL_SCHEMA="refusal")
    scope = runner.settle_lane_turn.__globals__
    monkeypatch.setitem(scope, "lane_launcher", lambda _: str(launcher))
    return SimpleNamespace(r=runner, scope=scope, repo=repo, scratch=scratch, reader=reader,
                           launcher=launcher, run=runner.LaneRun({}, {}),
                           termination=runner.ParentTerminationHandler())


def test_sol_blind_reuse_reads_only_the_selected_result(sol_runner):
    f = sol_runner
    call = f.r.ToolFreeLane(reader=f.reader, lane="sol", requested_model="model",
                            requested_effort=None, requested_thinking="high", settings_path=f.scratch,
                            scratch=f.scratch, stem=f.scratch / "round", worktree=f.repo,
                            review_id="review", round_number=1, script_dir=f.launcher.parent,
                            lane_run=f.run, termination=f.termination)
    assert call.ask("check", "first")[0].startswith("Settle:")
    old = {p: (p.stat().st_ino, p.read_bytes()) for p in f.scratch.glob("round.*")}
    assert call.ask("check", "second")[0].startswith("Settle:")
    assert all((p.stat().st_ino, p.read_bytes()) == pair for p, pair in old.items()), "blind evidence replaced"
    assert (f.scratch / "round.check.rerun-1.brief.md").read_text() == "second\n"
    assert "review_run_sol_result_invalid" in call.ask("check", "wrong")[2]


def sol_attempts(f, prompt):
    stem = f.r.fresh_sol_stem(f.scratch / "pr-12-sol-r1")
    command = [str(f.launcher), "--id", "pr-12-sol", str(stem) + ".brief.md", str(stem) + ".result.json"]
    f.logs, f.rebuilds = [], []
    return f.r.run_sol_attempts(command, f.repo, f.scratch / "handback/pr-12-sol-r1", prompt,
                                f.run, f.termination, f.logs, f.reader, lambda: f.rebuilds.append(True))


def test_sol_refuses_derived_done_symlink_before_launch(sol_runner):
    f = sol_runner
    target = f.scratch / "target"
    target.write_bytes(b"prior status")
    done = f.scratch / "pr-12-sol-review-r1.done"
    done.symlink_to(target)
    with pytest.raises(f.r.ReviewRunError):
        sol_attempts(f, "ok")
    assert done.is_symlink() and target.read_bytes() == b"prior status"
    assert not (f.scratch / "pr-12-sol-r1.brief.md").exists()
    assert not list(f.scratch.glob("*.launcher.log"))


def test_sol_malformed_retry_and_rephrase_keep_distinct_evidence(sol_runner):
    f = sol_runner
    result = sol_attempts(f, "malformed")
    assert result.name == "pr-12-sol-r1.rephrase.result.json"
    assert len(f.rebuilds) == 2
    _, _, final, _ = f.r.parse_sol_result(result)
    paths = [Path(p) for p in [*f.logs, final]]
    assert [p.name for p in paths] == [
        f"pr-12-sol-r1{s}.result.events.jsonl" for s in ("", ".retry", ".rephrase")]
    assert len({p.stat().st_ino for p in paths}) == 3
    assert paths[0].read_bytes() == paths[2].read_bytes()
    assert f.r.blind_reads(paths, f.repo, set()) == ([], [])
    assert f.run.receipt["rephrase"]["refused_events_path"] == str(paths[1])
    assert len(list(f.scratch.glob("*.launcher.log"))) == 3
    assert len(list(f.scratch.glob("*.brief.md"))) == 3


def test_sol_failed_receipt_rerun_keeps_prior_hashes(sol_runner, monkeypatch):
    f = sol_runner
    with pytest.raises(f.r.ReviewRunError, match="review_run_sol_refused_twice"):
        sol_attempts(f, "twice")
    attempts = f.run.receipt["refusal"]["attempts"]
    assert len(attempts) == 2
    path = private_dir(f.scratch / "receipts/pr-12-sol-r1") / "review-run.json"
    path.write_text(json.dumps(receipt(verdict="crashed", refusal=f.run.receipt["refusal"])))
    data, digest = f.r.replaced_attempt(path, [])
    f.r.keep_failed_attempts(path.parent.parent, [dict(round=1, data=data, sha256=digest,
                             relative="pr-12-sol-r1/review-run.json")], 1)
    f.run = f.r.LaneRun({}, {})
    assert sol_attempts(f, "ok").name == "pr-12-sol-r1.rerun-1.result.json"
    for attempt in attempts:
        for kind in ("events", "brief"):
            assert hashlib.sha256(Path(attempt[kind + "_path"]).read_bytes()).hexdigest() == attempt[kind + "_sha256"]
    assert (path.parent.parent / "failed-attempts" / digest).read_bytes() == data
    monkeypatch.setenv("LEDGER_DB", str(f.scratch / "test.db"))
    monkeypatch.setitem(f.scope, "ledger_recorded_digest", lambda *args: digest)
    assert f.r.rerun_link((data, digest), pr_repo=REPO, pr_number=str(PR), lane="sol",
                          round_number=1, reviewed_head=H1) == {"sha256": digest}


def test_sol_refuses_planted_retry_and_unbound_refusal(sol_runner):
    f = sol_runner
    with pytest.raises(f.r.ReviewRunError, match="review_run_path_invalid"):
        sol_attempts(f, "plant")
    planted = f.scratch / "pr-12-sol-r1.retry.result.events.jsonl"
    assert planted.read_bytes() == b"planted"
    with pytest.raises(f.r.LaneFailed):
        sol_attempts(f, "stale")
    assert not f.rebuilds, "unbound refusal triggered rephrase"
    assert sol_attempts(f, "ok").name == "pr-12-sol-r1.rerun-2.result.json"
    assert planted.read_bytes() == b"planted"


@pytest.mark.parametrize("action", ["ok", "stale", "refuse"])
def test_sol_settle_binds_refusal_and_separate_proof(sol_runner, monkeypatch, action):
    f = sol_runner
    for name, value in {
        "omp_is_up": True, "make_mutation_copy": None, "remove_mutation_copy": None,
        "settle_file_diff": "", "settle_turn_brief": action,
        "settle_lane_verdict": dict(lane="sol", requested_model="model", requested_thinking="high"),
    }.items():
        monkeypatch.setitem(f.scope, name, lambda *args, value=value, **kwargs: value)
    turn = dict(reader=f.reader, round_number=1, target_slug="pr-12", store_dir=f.scratch,
                repository=f.repo, termination=f.termination, source={"name": "source"},
                pr_repo=REPO, claim="claim", nonce="nonce", fix_at=None, fix_present=False, pr=PR, raising=True)
    args = ({}, "sol", H1, H2, f.scratch, turn)
    if action != "ok":
        token = "review_settle_lane_policy" if action == "refuse" else "review_settle_lane_failed"
        with pytest.raises(f.r.ReviewRunError, match=token):
            f.r.settle_lane_turn(*args)
        return
    outcome = f.r.settle_lane_turn(*args)
    group = dict(items=[{"source": turn["source"]}], claim="claim", outcomes={"sol": outcome})
    staged, data = f.r.settle_staged_output(f.scratch, "pr-12", 1, group, "sol", "nonce")
    raw, = f.scratch.glob("*.events.jsonl")
    assert data == raw.read_bytes() and not staged.samefile(raw)
    assert outcome["output_sha256"] == hashlib.sha256(data).hexdigest()


def test_the_ledger_takes_a_rerun_only_of_the_slots_newest_failed_document(tmp_path):
    """The writer behaviour the rerun link relies on: a rerun_of naming a digest that is
    not the slot's newest document is refused, and so is a second document naming none."""
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, failed = fixture.publish("pr-12-sol-r1", receipt(verdict="crashed"))
    assert fixture.write(path, failed)[0] == "written"
    wrong = fixture.publish_and_write("pr-12-sol-r1", receipt(rerun_of={"sha256": "e" * 64}))
    assert wrong == ["refused", "receipt_supersedes_mismatch"]
    plain = fixture.publish_and_write("pr-12-sol-r1", receipt())
    assert plain == ["refused", "receipt_supersedes_required"]
    state, _ = fixture.publish_and_write("pr-12-sol-r1", receipt(rerun_of={"sha256": failed}))
    assert state == "written"
    # An approved document is never rerun in its slot.
    other = Fixture(tmp_path / "approved", items=[ITEM], links=[(ITEM, URL)])
    path, approved = other.publish("pr-12-sol-r1", receipt())
    assert other.write(path, approved)[0] == "written"
    again = other.publish_and_write("pr-12-sol-r1", receipt(rerun_of={"sha256": approved}, open_bugs=0))
    assert again == ["refused", "receipt_rerun_verdict_forbidden"]


def test_a_settled_sibling_of_a_rerun_keeps_its_rerun_of_and_the_ledger_takes_it(tmp_path):
    """build_settled_sibling copies every field of its source: rerun_of included, which the
    ledger requires of a sibling of a rerun (settlement's identical-rerun_of rule)."""
    fixture = Fixture(tmp_path, items=[ITEM], links=[(ITEM, URL)])
    path, failed = fixture.publish("pr-12-sol-r1", receipt(verdict="crashed"))
    assert fixture.write(path, failed)[0] == "written"
    link = {"sha256": failed}
    path, rerun = fixture.publish("pr-12-sol-r1", receipt(rerun_of=link))
    state, rerun_id = fixture.write(path, rerun)
    assert state == "written"
    runner = runpy.run_path(str(ROOT / "scripts" / "review"), run_name="review_rerun_under_test")
    text = runner["build_settled_sibling"](
        ("pr-12-sol-r1/review-run.json", path.read_bytes()), [],
        by=AGENT, reason="Nothing carried is left to settle.", at="2026-12-18T00:00:00Z",
    )
    assert json.loads(text)["rerun_of"] == link
    sibling = fixture.scratch / "pr-12-sol-r1-settled" / "review-run.json"
    sibling.parent.mkdir()
    sibling.write_text(text, encoding="utf-8")
    state, sibling_id = fixture.write(sibling, hashlib.sha256(text.encode("utf-8")).hexdigest())
    assert state == "written", (state, sibling_id)
    events = {str(event["id"]): event for event in fixture.events("review.receipt")}
    assert events[sibling_id]["payload"]["supersedes"] == int(rerun_id)


# The live merge gate over a rerun: scripts/merge_pr_gate.py check, on a real ledger
# holding a failed sol attempt, its rerun and a claude-empirical receipt, with the
# GitHub stand-in and stage patches test_merge_pr_gate.py's end-to-end cases use.
RERUN_GATE = r"""
import io, json, os, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import test_merge_pr_gate as g
m = g.entry()
import test_review_records as f
import test_merge_pr_records as p
tmp, verdict = Path(sys.argv[2]), sys.argv[3]
fixture = f.Fixture(tmp, items=["it-pr"], managed=["it-pr"])
env = {"PATH": str(fixture.plugin / "bin"), "LEDGER_DB": fixture.db,
       "PYTHONPATH": str(fixture.plugin), "TMPDIR": str(fixture.lane_tmp)}
check = m.RG.store.StoreCheck(str(fixture.temp_roots), str(m.RG.store.DATA_DIR / m.RG.store.SANDBOX_ROOTS_FILE),
                              environ=env, gettempdir=lambda: str(fixture.lane_tmp))
inner = m.RG.ledger_records.LedgerRecords(fixture.db, plugin_check=check, guard_patterns=p.reader.GUARD_PATTERNS)
inner.database_paths()
with inner._open(write=True) as lg:
    m.RG.ledger_runtime.ledger_module("loop").link_pull_request(lg, "it-pr", "loop-1", "example/repo", 12)


def document(lane, **changes):
    doc = f.receipt(lane, head=g.H, **changes)
    doc.update(p.document(lane, head=g.H))
    return doc


def write(doc):
    return m.RG.receipt_writer.write_receipt(json.dumps(doc).encode(), records=inner, store_check=check).event


failed = write(document("sol", verdict=verdict))
rerun = write(document("sol", rerun_of={"sha256": failed.payload["doc_sha256"]}))
write(document("claude-empirical"))


def green(gate):
    gate.tip = g.O


def ci(gate):
    gate.expected = {".github/workflows/ci.yml": "CI"}


table = tuple((name, green if name == "main_green" else fn) for name, fn in m.RG.gate.STAGES)
answers = {"rerun": rerun.id, "supersedes": rerun.payload.get("supersedes"), "failed": failed.id}
with patch.object(m.RG.gate, "STAGES", table), patch.object(m.RG.gate, "base_in_head", lambda *a: g.O), \
        patch.object(m.merge_pr_stage8, "stage_ci", ci):
    out, err, runs = io.StringIO(), io.StringIO(), []
    code = m.run(["check", g.URL, g.H, "--items", "it-pr"], environ=env, gh=g.GitHub(), store_check=check,
                 out=out, err=err, plugin_check=check, decisions_runner=g.decisions_runner(runs))
    answers["live"] = [code, out.getvalue(), err.getvalue()]
    out, err = io.StringIO(), io.StringIO()
    code = m.RG.gate.check(["check", g.URL, g.H, "--items", "it-pr"], records=inner, gh=g.GitHub(),
                           store_check=check, out=out, err=err, ci_stage=ci)
    answers["base"] = [code, out.getvalue(), err.getvalue()]
print(json.dumps(answers))
"""


@pytest.mark.parametrize("verdict", ["crashed", "unparseable"])
def test_the_live_gate_counts_a_rerun_and_the_vendored_check_still_refuses_it(tmp_path, verdict):
    done = subprocess.run(
        [sys.executable, "-I", "-B", "-c", RERUN_GATE, str(Path(__file__).resolve().parent),
         str(tmp_path), verdict],
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    answers = json.loads(done.stdout.splitlines()[-1])
    assert answers["supersedes"] == answers["failed"]
    url, head = "https://github.com/example/repo/pull/12", "1" * 40
    assert answers["live"] == [0, f"would-merge {url} head={head}\n", ""], answers["live"]
    code, out, err = answers["base"]
    assert (code, out) == (2, ""), answers["base"]
    assert err.startswith("receipt_settlement_unsupported"), err


# Recovery does not judge receipts: recover and recover-human behave with a rerun
# receipt at the head as test_merge_pr_records.py's recovery cases expect without one.
RERUN_RECOVERY = r"""
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import test_review_records as f
import test_merge_pr_records as p
tmp, case = Path(sys.argv[2]), sys.argv[3]
unmanaged = case == "recover-human-cli"
fixture = f.Fixture(tmp, items=[p.ITEM, "it-other"], links=[(p.ITEM, p.URL)] if unmanaged else [],
                    managed=[] if unmanaged else [p.ITEM])
os.environ["PYTHONPATH"] = str(fixture.plugin)
os.environ["TMPDIR"] = str(fixture.lane_tmp)
check = p.RG.store.StoreCheck(str(fixture.temp_roots), str(p.RG.store.DATA_DIR / p.RG.store.SANDBOX_ROOTS_FILE),
                              environ=os.environ, gettempdir=lambda: str(fixture.lane_tmp))
inner = p.port.SettlingRecords(fixture.db, plugin_check=check, guard_patterns=p.reader.GUARD_PATTERNS)
inner.database_paths()
if not unmanaged:
    with inner._open(write=True) as lg:
        p.RG.ledger_runtime.ledger_module("loop").link_pull_request(lg, p.ITEM, "loop-1", "example/repo", 12)


def document(lane, **changes):
    doc = f.receipt(lane, head=p.H, **changes)
    doc.update(p.document(lane, head=p.H))
    return doc


def write(doc):
    return p.RG.receipt_writer.write_receipt(json.dumps(doc).encode(), records=inner, store_check=check).event


failed = write(document("sol", verdict="crashed"))
rerun = write(document("sol", rerun_of={"sha256": failed.payload["doc_sha256"]}))
write(document("claude-empirical"))
assert rerun.payload["supersedes"] == failed.id
p.recovery_cli_case(fixture, inner, check, case)
print("recovery-ok")
"""


@pytest.mark.parametrize("case", ["recover-cli", "recover-human-cli"])
def test_recovery_with_a_rerun_receipt_at_the_head_is_unchanged(tmp_path, case):
    home, temp = tmp_path / "home", tmp_path / "tmp"
    home.mkdir()
    temp.mkdir()
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("LEDGER_") and key not in ("CLEANUP_SEAT", "CLEANUP_ITEMS_REGISTRY")}
    env.update(HOME=str(home), TMPDIR=str(temp), PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run(
        [sys.executable, "-I", "-B", "-c", RERUN_RECOVERY, str(Path(__file__).resolve().parent),
         str(tmp_path / "fixture"), case],
        env=env, capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1] == "recovery-ok"


if __name__ == "__main__" and sys.argv[1:2] == ["alias-chain"]:
    alias_chain(Path(sys.argv[3]), sys.argv[2])
