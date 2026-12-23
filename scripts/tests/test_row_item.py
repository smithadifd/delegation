"""Behavioural contract for scripts/row-item.sh (the ledger-sync write helper).

Every test drives the helper as a subprocess against a fresh database under
``tmp_path``; ``run_row_item`` refuses any database path outside it, and the
subprocess HOME is a scratch folder, so nothing here can reach a live ledger.
Interleavings use the helper's ``ROW_ITEM_TEST_HOOK`` seam (a bash file run
between the read and the write); races use two real processes and a barrier.
``--check`` (claim and ensure) is held to the same helper: it decides like the
real verb and writes nothing, checked by hashing the database and its side files.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shlex
import sqlite3
import stat
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "scripts" / "row-item.sh"
MODULE = ROOT / "scripts" / "row_item.py"
LEDGER = ROOT / "scripts" / "ledger"
LIB = ROOT / "skills" / "_lib"
LIVE_STATE = Path.home() / ".local" / "state" / "ledger"
URL = "https://github.com/acme/repo/pull/7"
URL2 = "https://github.com/acme/repo/pull/8"
SESSION = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
DECISION_VALUE = "D1: chose indexed records — reversible by restoring the prior format — acme/repo#7"
DECISION_OTHER = "D1: chose a flat file — reversible — acme/repo#7"
ATTESTED_2000 = "none — no material decision this build (builder-attested, transcribed 2000-01-01)"
ATTESTED_2026 = "none — no material decision this build (builder-attested, transcribed 2026-11-16)"
DECISIONS_KEY = "row-item:decisions:ROW1"
DECISIONS_CAP = 100_000  # the verb's bound on V, in UTF-8 bytes
SESSION_VALUE = "D1: chose indexed records — reversible — wave.md § Session #12"
SESSION_OTHER = "D1: chose a flat file — reversible — wave.md § Session #12"
ORCH_2000 = "none — no material decision this execution (orchestrator-attested at the #12 stamp, transcribed 2000-01-01)"
ORCH_2026 = ORCH_2000.replace("2000-01-01", "2026-11-16")


def decision_of_bytes(size: int, fill: str = "x") -> str:
    """A one-record DECISIONS value of exactly ``size`` UTF-8 bytes (``fill`` pads it)."""
    head, tail = "D1: ", " — y — acme/repo#7"
    room = size - len(head.encode()) - len(tail.encode())
    width = len(fill.encode())
    return head + fill * (room // width) + "x" * (room % width) + tail


# --- harness --------------------------------------------------------------------


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _guard(path: Path, tmp_path: Path) -> None:
    assert _inside(path, tmp_path), f"database outside tmp_path: {path}"
    assert not _inside(path, LIVE_STATE), f"live ledger path: {path}"


def base_env(tmp_path: Path, db: Path | None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("LEDGER_") and k != "ROW_ITEM_TEST_HOOK"
    }
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    if db is not None:
        _guard(db, tmp_path)
        env["LEDGER_DB"] = str(db)
    return env


def run_row_item(
    tmp_path: Path,
    db: Path,
    *args: str,
    harness: str = "test",
    agent: str = "seat-a",
    pass_db: bool = True,
    ledger_db: Path | None = None,
    hook: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    argv = ["bash", str(HELPER), *args, "--harness", harness, "--agent", agent]
    if pass_db:
        _guard(db, tmp_path)
        argv += ["--db", str(db)]
    env = base_env(tmp_path, ledger_db if ledger_db is not None else db)
    if hook is not None:
        env["ROW_ITEM_TEST_HOOK"] = str(hook)
    env.update(extra_env or {})
    return subprocess.run(argv, capture_output=True, text=True, env=env, check=False, timeout=300)


def start_row_item(tmp_path: Path, db: Path, *args: str, agent: str, hook: Path, extra_env=None):
    _guard(db, tmp_path)
    argv = ["bash", str(HELPER), *args, "--harness", "test", "--agent", agent, "--db", str(db)]
    env = base_env(tmp_path, db)
    env["ROW_ITEM_TEST_HOOK"] = str(hook)
    env.update(extra_env or {})
    return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)


def ledger(tmp_path: Path, db: Path, *args: str, harness: str = "fixture", agent: str | None = None,
           stdin: str | None = None, check: bool = True,
           extra_env: dict[str, str] | None = None) -> dict:
    _guard(db, tmp_path)
    env = base_env(tmp_path, db)
    env["LEDGER_HARNESS"] = harness
    if agent:
        env["LEDGER_AGENT"] = agent
    env.update(extra_env or {})
    proc = subprocess.run(
        [sys.executable, str(LEDGER), "--json", "--db", str(db), *args],
        capture_output=True, text=True, env=env, input=stdin, check=False, timeout=120,
    )
    out = json.loads(proc.stdout)
    if check:
        assert proc.returncode == 0, proc.stdout + proc.stderr
    out["_rc"] = proc.returncode
    return out


def lib():
    if str(LIB) not in sys.path:
        sys.path.insert(0, str(LIB))
    from ledger import loop, store  # noqa: PLC0415

    return loop, store


def all_events(db: Path, item: str | None = None) -> list:
    if not db.exists():
        return []
    _loop, store = lib()
    lg = store.open_ledger_readonly(db)
    try:
        return lg.events(item_id=item) if item else lg.events()
    finally:
        lg.close()


def count(db: Path, item: str | None = None) -> int:
    return len(all_events(db, item))


def kinds(db: Path, item: str, kind: str) -> list:
    return [e for e in all_events(db, item) if e.kind == kind]


def item_ids(db: Path) -> set[str]:
    return {e.item_id for e in all_events(db) if e.kind == "item.created"}


def status(tmp_path: Path, db: Path, item: str) -> dict:
    return ledger(tmp_path, db, "query", f"--item={item}")["data"]["items"][0]


def mint(tmp_path: Path, db: Path, item: str, source: str | None = None) -> None:
    args = ["new", "--type=ticket", f"--id={item}", f"--title=title {item}"]
    if source:
        args.append(f"--source={source}")
    ledger(tmp_path, db, *args)


def manage(db: Path, item: str) -> None:
    loop, store = lib()
    with store.open_ledger(db) as lg:
        loop.manage_item(lg, item, idempotency_key=uuid.uuid4().hex, harness="loop-test")


def progress(db: Path, item: str, ttl: int | None = None, stamped: bool = True) -> None:
    loop, store = lib()
    with store.open_ledger(db) as lg:
        if stamped:
            loop.record_progress(lg, item, "beat", idempotency_key=uuid.uuid4().hex,
                                 ttl_seconds=ttl, harness="loop-test")
        else:
            lg.append(kind="item.progress", payload={"text": "beat"}, item_id=item,
                      idempotency_key=uuid.uuid4().hex, harness="loop-test")


def hook_file(tmp_path: Path, body: str, name: str = "hook.sh", once: bool = False) -> Path:
    """A ROW_ITEM_TEST_HOOK file; ``once`` makes it act on the first attempt only."""
    path = tmp_path / name
    if once:
        marker = shlex.quote(str(tmp_path / f"{name}.ran"))
        body = f"if [ -e {marker} ]; then exit 0; fi\ntouch {marker}\n" + body
    path.write_text("#!/bin/bash\nset -e\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def ledger_cmd(db: Path, *args: str, harness: str = "hook", agent: str | None = None) -> str:
    prefix = f"LEDGER_HARNESS={shlex.quote(harness)} "
    if agent:
        prefix += f"LEDGER_AGENT={shlex.quote(agent)} "
    return prefix + " ".join(
        shlex.quote(a) for a in [sys.executable, str(LEDGER), "--json", "--db", str(db), *args]
    ) + " > /dev/null"


def barrier_hook(tmp_path: Path, barrier: Path) -> Path:
    barrier.mkdir()
    return hook_file(
        tmp_path,
        f'B={shlex.quote(str(barrier))}\n'
        'touch "$B/$$"\n'
        'for i in $(seq 1 200); do\n'
        '  n=$(ls "$B" | wc -l)\n'
        '  if [ "$n" -ge 2 ]; then exit 0; fi\n'
        '  sleep 0.05\n'
        'done\n'
        'exit 0',
        name=f"barrier-{barrier.name}.sh",
    )


def ok(proc: subprocess.CompletedProcess[str]) -> None:
    assert proc.returncode == 0, proc.stdout + proc.stderr


def refused(proc, code: int, name: str) -> None:
    assert proc.returncode == code, proc.stdout + proc.stderr
    lines = proc.stderr.splitlines()
    assert len(lines) == 1, proc.stderr
    assert lines[0].split(" ")[0] == name, proc.stderr


def load_module():
    spec = importlib.util.spec_from_file_location("row_item_under_test", MODULE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module  # dataclasses resolve annotations through it
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "ledger.db"


@pytest.fixture
def item(tmp_path: Path, db: Path) -> str:
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "rows/a.md#ROW1"))
    return "ROW1"


def claim_events(db: Path, item: str) -> list:
    return [e for e in kinds(db, item, "item.state") if e.payload.get("status") == "claimed"]


# --- grammar and usage ------------------------------------------------------------


@pytest.mark.parametrize("row_id", ["LS1-r2fix", "LS1-r10reviewfix", "LS1-r3cifix", "LS1-fix-r3", "A-fix-r1-more"])
def test_round_id_is_refused(tmp_path, db, row_id):
    proc = run_row_item(tmp_path, db, "ensure", row_id, "--title", "t", "--source", f"rows/s.md#{row_id}")
    refused(proc, 2, "row_item_round_not_a_row")
    assert not db.exists()


def test_round_id_check_is_case_insensitive(tmp_path, db):
    for row_id in ("X-R2FIX", "X-Fix-R2"):
        proc = run_row_item(tmp_path, db, "ensure", row_id, "--title", "t", "--source", f"rows/s.md#{row_id}")
        refused(proc, 2, "row_item_round_not_a_row")
    assert not db.exists()


@pytest.mark.parametrize("value", ["a\tb", "a b", "a/b", "a*", "", "x" * 201, "-lead", "a\nb"])
@pytest.mark.parametrize("field", ["--seat", "--agent", "--by"])
def test_bad_labels_refused_before_any_read(tmp_path, db, field, value):
    verb = "block" if field == "--by" else "claim"
    args = [verb, "ROW1"]
    agent = "seat-a"
    if field == "--agent":
        agent = value
        args += ["--seat", "seat-a"] if verb == "claim" else []
    else:
        args += [field, value]
    proc = run_row_item(tmp_path, db, *args, agent=agent)
    refused(proc, 2, "row_item_bad_label")
    assert not db.exists()


def test_missing_harness_or_agent_is_usage(tmp_path, db):
    env = base_env(tmp_path, db)
    for argv in (
        ["claim", "ROW1", "--seat", "s", "--agent", "a", "--db", str(db)],
        ["claim", "ROW1", "--seat", "s", "--harness", "h", "--db", str(db)],
    ):
        proc = subprocess.run(["bash", str(HELPER), *argv], capture_output=True, text=True, env=env)
        refused(proc, 2, "row_item_usage")
    assert not db.exists()


def test_no_db_and_no_ledger_db_is_usage(tmp_path, db):
    env = base_env(tmp_path, None)
    proc = subprocess.run(
        ["bash", str(HELPER), "claim", "ROW1", "--seat", "s", "--harness", "h", "--agent", "a"],
        capture_output=True, text=True, env=env,
    )
    refused(proc, 2, "row_item_usage")


def test_empty_db_refused(tmp_path, db):
    other = tmp_path / "ambient.db"
    mint(tmp_path, other, "ROW1")
    before = count(other)
    for value in ("", " ", "\t"):
        proc = subprocess.run(
            ["bash", str(HELPER), "note", "ROW1", "--key", "k", "text", "--harness", "h",
             "--agent", "a", "--db", value],
            capture_output=True, text=True, env=base_env(tmp_path, other),
        )
        refused(proc, 2, "row_item_bad_label")
        assert proc.stderr.split() == ["row_item_bad_label", "db"]
    assert count(other) == before


@pytest.mark.parametrize(
    "args,field",
    [
        (["ensure", "rm-X", "--title", "t", "--source", "rows/s.md#X"], "id"),
        (["claim", "RM-x", "--seat", "s"], "id"),
        (["ensure", "Y", "--title", "t", "--source", "rows/s.md#Y", "--parent", "rm-P"], "parent"),
        (["ensure", "Y", "--title", "t", "--source", "rows/s.md#Y", "--initiative", "Rm-I"], "initiative"),
    ],
)
def test_rm_prefixed_ids_refused(tmp_path, db, args, field):
    proc = run_row_item(tmp_path, db, *args)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.split() == ["row_item_bad_label", field]
    assert not db.exists()


def test_rm_resolution_writes_only_the_legacy_item(tmp_path, db):
    mint(tmp_path, db, "rm-X", source="legacy/rows.md:1")
    mint(tmp_path, db, "X", source="other/rows.md:1")
    ok(run_row_item(tmp_path, db, "note", "X", "--key", "k", "hello"))
    assert len(kinds(db, "rm-X", "item.note")) == 1
    assert kinds(db, "X", "item.note") == []


@pytest.mark.parametrize(
    "verb,value",
    [
        ("link-pr", "https://github.com/acme/repo?x=1/pull/1"),
        ("link-pr", "https://github.com/acme/repo/pull/0"),
        ("link-pr", "https://github.com/acme/repo/pull/7/"),
        ("link-pr", "https://github.com/acme/repo/pull/7?x=1"),
        ("link-pr", "https://github.com/acme/repo/pull/7#frag"),
        ("link-pr", "http://github.com/acme/repo/pull/7"),
        ("link-session", "--------"),
        ("link-session", SESSION.upper()),
        ("link-branch", "a..b"),
        ("link-branch", "-x"),
        ("link-branch", "@{-1}"),
    ],
)
def test_link_targets_are_canonical(tmp_path, db, item, verb, value):
    before = count(db)
    proc = run_row_item(tmp_path, db, verb, item, value)
    refused(proc, 2, "row_item_bad_label")
    assert count(db) == before
    assert kinds(db, item, "item.linked") == []


def test_canonical_link_targets_write(tmp_path, db, item):
    for verb, value in (("link-pr", URL), ("link-session", SESSION), ("link-branch", "feat/ls1r-x")):
        ok(run_row_item(tmp_path, db, verb, item, value))
    links = sorted((e.payload["rel"], e.payload["target"]) for e in kinds(db, item, "item.linked"))
    assert links == [("branch", "feat/ls1r-x"), ("pr", URL), ("session", SESSION)]


@pytest.mark.parametrize("why", ["", "   ", "a\nb", "x" * 2001])
def test_bad_text_refused(tmp_path, db, item, why):
    before = count(db)
    refused(run_row_item(tmp_path, db, "close", item, "--why", why), 2, "row_item_bad_label")
    assert count(db) == before


@pytest.mark.parametrize(
    "args,field",
    [
        (["close", "ROW1", "--why", "<reason>"], "why"),
        (["ensure", "ROW2", "--title", "<title>", "--source", "rows/s.md#ROW2"], "title"),
        (["ensure", "ROW2", "--title", "t", "--source", "<source>"], "source"),
        (["note", "ROW1", "--key", "k", "<text>"], "text"),
    ],
)
def test_placeholder_text_is_refused_before_any_read(tmp_path, db, item, args, field):
    before = count(db)
    proc = run_row_item(tmp_path, db, *args)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.split() == ["row_item_bad_label", field]
    assert count(db) == before


@pytest.mark.parametrize("text", ["<a b>", "<>", "<a>b", "x<a>", "<a><b>", "< a>"])
def test_text_that_is_not_one_placeholder_token_is_accepted(tmp_path, db, item, text):
    ok(run_row_item(tmp_path, db, "note", item, "--key", "k", text))
    assert [e.payload["text"] for e in kinds(db, item, "item.note")][-1] == text


def test_text_with_brackets_among_words_is_accepted(tmp_path, db, item):
    before = count(db)
    ok(run_row_item(tmp_path, db, "close", item, "--why", "fix <b> tag"))
    assert count(db) > before


@pytest.mark.parametrize("ttl", ["0", "2592001", "-1", "1.5", "abc", ""])
def test_bad_ttl_refused(tmp_path, db, item, ttl):
    before = count(db)
    refused(run_row_item(tmp_path, db, "claim", item, "--seat", "s", "--ttl", ttl), 2, "row_item_bad_label")
    assert count(db) == before


# --- ensure ------------------------------------------------------------------------


def test_ensure_mints_ticket_with_row_source(tmp_path, db):
    assert not db.exists()
    proc = run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "rows/a.md#ROW1")
    ok(proc)
    assert db.exists()
    created = kinds(db, "ROW1", "item.created")
    assert len(created) == 1
    assert created[0].payload == {"type": "ticket", "title": "Row one", "source": "row:ROW1"}
    notes = [e.payload["text"] for e in kinds(db, "ROW1", "item.note")]
    assert notes == ["also at rows/a.md#ROW1"]


def test_ensure_race_with_importer_converges(tmp_path, db):
    mint(tmp_path, db, "OTHER")  # the database exists; ROW1 does not
    hook = hook_file(tmp_path, ledger_cmd(db, "new", "--type=ticket", "--id=rm-ROW1",
                                          "--title=legacy", "--source=row:ROW1"))
    proc = run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "rows/a.md#ROW1",
                        hook=hook)
    ok(proc)
    assert item_ids(db) == {"OTHER", "rm-ROW1"}
    assert [e.payload["text"] for e in kinds(db, "rm-ROW1", "item.note")] == ["also at rows/a.md#ROW1"]
    assert "rm-ROW1" in proc.stdout.splitlines()[0]


def test_ensure_two_processes_one_item(tmp_path, db):
    mint(tmp_path, db, "OTHER")
    hook = barrier_hook(tmp_path, tmp_path / "barrier")
    procs = [
        start_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "rows/a.md#ROW1",
                       agent=agent, hook=hook)
        for agent in ("seat-a", "seat-b")
    ]
    results = [p.communicate(timeout=120) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], results
    created = [e for e in all_events(db) if e.kind == "item.created" and e.item_id != "OTHER"]
    assert len(created) == 1, [e.item_id for e in created]
    assert created[0].item_id == "ROW1"
    assert created[0].payload["source"] == "row:ROW1"
    assert len(kinds(db, "ROW1", "item.note")) == 1


def test_ensure_parent_missing_refused_before_write(tmp_path, db):
    mint(tmp_path, db, "OTHER")
    before = count(db)
    proc = run_row_item(tmp_path, db, "ensure", "CHILD", "--title", "c", "--source", "rows/c.md#CHILD",
                        "--parent", "NOPE")
    refused(proc, 3, "row_item_parent_missing")
    assert count(db) == before
    assert "CHILD" not in item_ids(db)


def test_ensure_initiative_missing_refused_before_write(tmp_path, db):
    mint(tmp_path, db, "OTHER")
    before = count(db)
    proc = run_row_item(tmp_path, db, "ensure", "CHILD", "--title", "c", "--source", "rows/c.md#CHILD",
                        "--initiative", "NOPE")
    refused(proc, 3, "row_item_parent_missing")
    assert count(db) == before


def test_ensure_reuses_legacy_rm_item(tmp_path, db):
    mint(tmp_path, db, "rm-ROW1", source="roadmaps/legacy.md:12")
    proc = run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "rows/a.md#ROW1")
    ok(proc)
    assert item_ids(db) == {"rm-ROW1"}
    assert [e.payload["text"] for e in kinds(db, "rm-ROW1", "item.note")] == ["also at rows/a.md#ROW1"]
    before = count(db)
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "rows/a.md#ROW1"))
    assert count(db) == before  # the also-at note is written once


def test_ensure_repeat_and_new_locator(tmp_path, db, item):
    before = count(db)
    proc = run_row_item(tmp_path, db, "ensure", item, "--title", "Row one", "--source", "rows/a.md#ROW1")
    ok(proc)
    assert count(db) == before
    assert "no-op" in proc.stdout.splitlines()[0]
    ok(run_row_item(tmp_path, db, "ensure", item, "--title", "Row one", "--source", "rows/b.md#ROW1"))
    assert count(db) == before + 1
    ok(run_row_item(tmp_path, db, "ensure", item, "--title", "Renamed", "--source", "rows/b.md#ROW1"))
    assert count(db) == before + 1
    assert item_ids(db) == {item}


# A row id that differs from an existing item's only in case is never minted
# beside it (DESIGN-PASS-RENDER-CHECK1): the dispatch minted JH1C beside JH1c.
ENSURE_JH1C = ["ensure", "JH1C", "--title", "JH1C", "--source", "row:JH1C"]


@pytest.mark.parametrize("check", [False, True], ids=["real", "check"])
@pytest.mark.parametrize(
    "existing, closed",
    [("JH1c", False), ("JH1c", True), ("rm-jh1c", False)],
    ids=["open", "closed", "legacy-other-case"],
)
def test_ensure_refuses_a_case_only_collision(tmp_path, db, existing, closed, check):
    """M4: an exact compare instead of casefold. M7: the scan skipped under --check."""
    mint(tmp_path, db, existing)
    if closed:
        ledger(tmp_path, db, "state", "--status=closed", existing)
    before = count(db)
    proc = run_row_item(tmp_path, db, *ENSURE_JH1C, *(["--check"] if check else []))
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert proc.stderr == f"row_item_case_collision JH1C {existing}\n"
    assert proc.stdout == ""
    assert count(db) == before
    assert item_ids(db) == {existing}


@pytest.mark.parametrize("check", [False, True], ids=["real", "check"])
def test_ensure_on_an_exact_item_ignores_an_other_case_sibling(tmp_path, db, check):
    """Both spellings present, as the home ledger holds JH1C and JH1c: ensure on either
    resolves to its own item and never reads the other as a collision. M6: the scan run
    before resolve."""
    mint(tmp_path, db, "JH1c")
    mint(tmp_path, db, "JH1C")
    before = count(db)
    for row_id in ("JH1C", "JH1c"):
        proc = run_row_item(
            tmp_path, db, "ensure", row_id, "--title", row_id, "--source", f"row:{row_id}",
            *(["--check"] if check else []),
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert proc.stderr == ""
        status_line = proc.stdout.splitlines()[0]
        if check:
            assert status_line == f"row-item ensure {row_id}: check no-op"
        else:
            assert status_line.startswith(f"row-item ensure {row_id}: no-op "), status_line
    assert count(db) == before
    assert item_ids(db) == {"JH1c", "JH1C"}


def _scan_reply(module, kind: str):
    """The `query --all` reply for each way the case scan cannot answer."""
    Reply = module.Reply
    if kind == "unparsable":
        return Reply(rc=1, ok=False, data=None, code=None, message="not json", parsed=False)
    if kind == "other-code":
        return Reply(rc=2, ok=False, data=None, code="unusable", message="database is locked", parsed=True)
    if kind == "empty-rc-2":
        return Reply(rc=2, ok=False, data=None, code="empty", message=None, parsed=True)
    rows = [{"item_id": "OTHER"}]
    data = {
        "truncated": {"items": rows, "limit": 1, "truncated": True},
        "truncated-missing": {"items": rows},
        "truncated-not-bool": {"items": rows, "truncated": 0},
        "items-not-a-list": {"items": None, "truncated": False},
        "row-without-id": {"items": [{"title": "x"}], "truncated": False},
    }[kind]
    return Reply(rc=0, ok=True, data=data, code=None, message=None, parsed=True)


@pytest.mark.parametrize("check", [False, True], ids=["real", "check"])
@pytest.mark.parametrize(
    "kind",
    ["unparsable", "other-code", "empty-rc-2", "truncated", "truncated-missing", "truncated-not-bool",
     "items-not-a-list", "row-without-id"],
)
def test_ensure_case_scan_that_fails_refuses_and_never_mints(tmp_path, db, monkeypatch, kind, check):
    """The ledger answers the resolution reads but not the case scan: ensure refuses
    row_item_read_failed and mints nothing. The scan's reply is replaced at the ledger
    CLI boundary; every other call runs the real CLI on this test's database.
    M5: a failed scan read as no match."""
    mint(tmp_path, db, "OTHER")
    before = count(db)
    module = load_module()
    for name in [name for name in os.environ if name.startswith("LEDGER_")] + ["ROW_ITEM_TEST_HOOK"]:
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "home").mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    base = module.ReadOnlyLedger if check else module.Ledger
    scans = []

    class ScanFails(base):
        def call(self, args, stdin=None):
            if args == ["query", "--all"]:
                scans.append(args)
                return _scan_reply(module, kind)
            return super().call(args, stdin)

    call = module.Call(
        verb="ensure", row_id="JH1C", db=str(db), harness="test", agent="seat-a",
        options={"title": "JH1C", "source": "row:JH1C"}, check=check,
    )
    with pytest.raises(module.Refusal) as caught:
        module.run_ensure(ScanFails(str(db), "test", "seat-a"), call)
    assert caught.value.code == 2
    assert caught.value.line().split(" ")[:2] == ["row_item_read_failed", "JH1C"]
    assert len(scans) == 1
    assert count(db) == before
    assert item_ids(db) == {"OTHER"}


def test_ensure_with_parent_and_initiative(tmp_path, db):
    for row in ("PAR", "INIT"):
        ok(run_row_item(tmp_path, db, "ensure", row, "--title", row, "--source", f"rows/{row}.md#{row}"))
    ok(run_row_item(tmp_path, db, "ensure", "KID", "--title", "kid", "--source", "rows/kid.md#KID",
                    "--parent", "PAR", "--initiative", "INIT"))
    links = sorted(e.payload["target"] for e in kinds(db, "KID", "item.linked"))
    assert links == ["INIT", "PAR"]
    assert [e.payload["text"] for e in kinds(db, "PAR", "item.note")][-1] == "sub-row KID at rows/kid.md#KID"
    before = count(db)
    ok(run_row_item(tmp_path, db, "ensure", "KID", "--title", "kid", "--source", "rows/kid.md#KID",
                    "--parent", "PAR", "--initiative", "INIT"))
    assert count(db) == before


def test_parent_note_repeated_from_second_locator(tmp_path, db):
    ok(run_row_item(tmp_path, db, "ensure", "PAR", "--title", "p", "--source", "rows/p.md#PAR"))
    ok(run_row_item(tmp_path, db, "ensure", "KID", "--title", "k", "--source", "rows/one.md#KID", "--parent", "PAR"))
    proc = run_row_item(tmp_path, db, "ensure", "KID", "--title", "k", "--source", "rows/two.md#KID", "--parent", "PAR")
    ok(proc)
    notes = [e.payload["text"] for e in kinds(db, "PAR", "item.note") if e.payload["text"].startswith("sub-row")]
    assert notes == ["sub-row KID at rows/one.md#KID", "sub-row KID at rows/two.md#KID"]


def test_source_taken_refused(tmp_path, db):
    mint(tmp_path, db, "ZED", source="row:ROW1")
    before = count(db)
    proc = run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "t", "--source", "rows/a.md#ROW1")
    refused(proc, 3, "row_item_source_taken")
    line = proc.stderr.splitlines()[0]
    assert line.startswith("row_item_source_taken row:ROW1 -- ")
    assert "ZED" in line.split(" -- ", 1)[1]
    assert count(db) == before


# --- ensure --source: the importer's locator form only ----------------------------


def test_ensure_accepts_the_importer_locator_form(tmp_path, db):
    ok(run_row_item(tmp_path, db, "ensure", "X", "--title", "t", "--source", "roadmaps/f.md#X"))
    assert [e.payload["text"] for e in kinds(db, "X", "item.note")] == ["also at roadmaps/f.md#X"]


@pytest.mark.parametrize(
    "source",
    [
        "roadmaps/with space.md#X",  # a roadmap file name with a space
        "roadmaps/a#b.md#X",  # a # in the file name: cut at the last #
        "roadmaps\\f.md#X",  # a backslash in the file name
    ],
)
def test_ensure_accepts_real_roadmap_paths_with_space_hash_or_backslash(tmp_path, db, source):
    ok(run_row_item(tmp_path, db, "ensure", "X", "--title", "t", "--source", source))
    assert [e.payload["text"] for e in kinds(db, "X", "item.note")] == [f"also at {source}"]


@pytest.mark.parametrize(
    "source",
    [
        "roadmaps/f.md#Y",  # another id
        "roadmaps/f.md#x",  # the id compared exactly, not loosely
        "roadmaps/f.md:12@abc1234",  # a spec locator
        "/abs/f.md#X",  # absolute
        "../f.md#X",  # parent segment
        "roadmaps/../f.md#X",
        "roadmaps/./f.md#X",
        "roadmaps//f.md#X",  # empty segment
        "roadmaps/f.txt#X",  # not .md
        "roadmaps/f.md#X#Z",  # cut at the last #: rel "roadmaps/f.md#X" is not a .md file
        "roadmaps/f.md#X Y",  # an id that fails the label grammar
        "roadmaps/f.md#X/Y",
        "roadmaps/a b.txt#X",  # whitespace is allowed in rel, the .md suffix is not optional
        " roadmaps/f.md#X",  # the export reader refuses a note that begins with whitespace
        "\troadmaps/f.md#X",
        "roadmaps/a\tb.md#X",  # a control character inside the path
        "roadmaps/a\x01b.md#X",
        "roadmaps/a\x7fb.md#X",
        # The ledger refuses an item.note holding a display control character, so the
        # also-at note could never be written: refused here, before any read.
        "roadmaps/a\x80b.md#X",  # a C1 control
        "roadmaps/a\x85b.md#X",  # U+0085: a line break to str.splitlines, not below 32
        "roadmaps/a\x9bb.md#X",  # U+009B: the C1 control sequence introducer
        "roadmaps/a\u2028b.md#X",  # U+2028
        "roadmaps/a\u2029b.md#X",  # U+2029
        "roadmaps/a\u202eb.md#X",  # U+202E: a bidirectional control
        "roadmaps/a\u2066b.md#X",  # U+2066: a bidirectional isolate
        "free text",
        "roadmaps/f:1.md#X",  # colon: the importer cuts a source at its first colon
        "roadmaps/f.md#",  # no id
        "roadmaps/f.md",  # no #
        "#X",  # no path
        "roadmaps/f.md#rm-X",  # the legacy storage prefix is never a row id
        "roadmaps/f.md#RM-X",
        "<source>",  # the unfilled hint placeholder
        "rows/a.md",  # the old free-form locator
        "row:Y",  # the row: form naming another id
        "row:x",  # the id compared exactly, not loosely
        "row:",  # no id
        "row:X ",  # trailing text
        "row:X extra",
        "row:X#X",  # a locator tail on the row: form
        "row:X:Y",  # an id that is not the positional one
        "row:X:",
        "row:row:X",
        "row:rm-X",  # the legacy storage prefix is never a row id
        "row:RM-X",
        " row:X",  # leading text
        "row: X",
        "row::X",
        "ROW:X",  # the prefix is exactly lowercase row:
        "Row:X",
        "rows:X",
        "row;X",
        "row:X\n",
    ],
)
def test_ensure_refuses_any_other_source_before_any_read(tmp_path, db, source):
    proc = run_row_item(tmp_path, db, "ensure", "X", "--title", "t", "--source", source)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.split() == ["row_item_bad_label", "source"]
    assert not db.exists()  # nothing was read, created or written


def source_of_length(length: int, fill: str = "a") -> str:
    """A well-formed ``<rel>#ROW1`` locator that is exactly ``length`` characters long."""
    head, tail = "roadmaps/", ".md#ROW1"
    return head + fill * (length - len(head) - len(tail)) + tail


def test_ensure_source_at_the_2000_character_cap_is_accepted(tmp_path, db):
    source = source_of_length(2000)
    assert len(source) == 2000
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "t", "--source", source))
    assert "ROW1" in item_ids(db)


def test_ensure_source_one_over_the_cap_is_refused(tmp_path, db):
    source = source_of_length(2001)
    assert len(source) == 2001
    proc = run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "t", "--source", source)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.split() == ["row_item_bad_label", "source"]
    assert not db.exists()


def test_ensure_source_multibyte_within_the_cap_is_accepted(tmp_path, db):
    # The cap counts characters: 2000 two-byte characters (about 4000 bytes) are within it.
    source = source_of_length(2000, fill="\u00e9")
    assert len(source) == 2000 and len(source.encode("utf-8")) > 2000
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "t", "--source", source))
    assert "ROW1" in item_ids(db)


def test_ensure_source_that_cannot_encode_as_utf8_is_refused(tmp_path, db):
    # A raw 0xFF byte on argv reaches the helper as the lone surrogate U+DCFF, which has no UTF-8 form.
    source = "roadmaps/a\udcffb.md#ROW1"
    with pytest.raises(UnicodeEncodeError):
        source.encode("utf-8")
    proc = run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "t", "--source", source)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.split() == ["row_item_bad_label", "source"]
    assert not db.exists()


def test_ensure_source_refusal_holds_under_check_and_the_equals_form(tmp_path, db, item):
    before = count(db)
    for extra in (["--check"], []):
        proc = run_row_item(tmp_path, db, "ensure", "X", "--title", "t", "--source=roadmaps/f.md#Y", *extra)
        refused(proc, 2, "row_item_bad_label")
        assert proc.stderr.split() == ["row_item_bad_label", "source"]
    assert count(db) == before


@pytest.mark.parametrize(
    "rel",
    ["roadmaps/f.md", "roadmaps/with space.md", "roadmaps/a#b.md", "roadmaps/back\\slash.md",
     "roadmaps/sub dir/two  spaces.md", "f.md"],
)
def test_ensure_writes_a_note_the_export_reader_reads_back(tmp_path, db, rel):
    """Writer and reader agree on the accepted set: for each accepted locator, ensure writes the
    note and ``ledger export-item --ticket``'s reader (``item_ticket_text``) returns the section."""
    lib()
    from ledger.export import item_ticket_text  # noqa: PLC0415
    from ledger.store import open_ledger_readonly  # noqa: PLC0415

    repo = tmp_path / "repo"
    target = repo / rel
    target.parent.mkdir(parents=True)
    target.write_text("### Ticket: LS5a \u2014 t\n- AI-able: yes\n- Prompt: p\n", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
           "-c", "commit.gpgsign=false"]
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (["init", "-q"], ["add", "--", rel], ["commit", "-q", "-m", "roadmap"]):
        subprocess.run([*git, *args], check=True, env=env, capture_output=True)
    ok(run_row_item(tmp_path, db, "ensure", "LS5a", "--title", "t", "--source", f"{rel}#LS5a"))
    lg = open_ledger_readonly(db)
    try:
        text = item_ticket_text(lg, "LS5a", cwd=repo)
    finally:
        lg.close()
    assert text.startswith("### Ticket: LS5a") and "Prompt: p" in text, text


@pytest.mark.parametrize("name", ["f.md", "with space.md", "a#b.md", "back\\slash.md"])
def test_ensure_accepts_exactly_the_locator_the_importer_matches(tmp_path, db, name):
    """The importer's own ``also_at_locator`` for a fixture ticket is what ensure takes, and the
    note it writes satisfies the importer's identity rule for that ticket."""
    lib()
    from ledger_import.importer import (  # noqa: PLC0415
        PlannedItem, _ticket_mismatch, also_at_locator, also_at_locators, source_locator,
    )

    repo = tmp_path / "repo"
    (repo / "roadmaps").mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    roadmap = repo / "roadmaps" / name
    roadmap.write_text("### Ticket: LS5a \u2014 t\n- AI-able: yes\n- Prompt: p\n", encoding="utf-8")
    # The importer builds a row's source with source_locator: the path relative to the git top level.
    planned = PlannedItem(
        origin="roadmap", item_id="LS5a", item_type="ticket", title="t", line=1,
        source=source_locator(roadmap, 1), extra="", events=(),
    )
    locator = also_at_locator(planned)
    assert locator == f"roadmaps/{name}#LS5a"  # the path relative to the git top level, verbatim
    ok(run_row_item(tmp_path, db, "ensure", "LS5a", "--title", "t", "--source", locator))
    notes = [(e.idempotency_key, e.payload["text"]) for e in kinds(db, "LS5a", "item.note")]
    assert [text for _key, text in notes] == [f"also at {locator}"]
    assert _ticket_mismatch(planned, "ticket", "item.created:row:LS5a", also_at_locators(notes)) is None
    # The same helper refuses the spec locator form of the same ticket.
    proc = run_row_item(tmp_path, db, "ensure", "LS5a", "--title", "t", "--source", planned.source)
    refused(proc, 2, "row_item_bad_label")


# --- ensure --source: the row:<ID> form (the one scripts/launch-seat.sh writes) --------

LAUNCH_SEAT = ROOT / "scripts" / "launch-seat.sh"


@pytest.mark.parametrize("row_id", ["X", "LS5a", "X:Y"])
def test_ensure_row_source_form_mints_with_no_also_at_note(tmp_path, db, row_id):
    """``row:<ID>`` with the positional id: a new item is minted with ledger source ``row:<ID>``
    and gets no ``also at`` note (the source stays in ``item.created``); a repeat writes nothing."""
    source = f"row:{row_id}"
    ok(run_row_item(tmp_path, db, "ensure", row_id, "--title", "t", "--source", source))
    assert [e.payload["source"] for e in kinds(db, row_id, "item.created")] == [source]
    assert kinds(db, row_id, "item.note") == []
    before = count(db)
    ok(run_row_item(tmp_path, db, "ensure", row_id, "--title", "t", "--source", source))
    assert count(db) == before


def test_ensure_row_source_form_on_an_existing_item_writes_nothing(tmp_path, db):
    mint(tmp_path, db, "X", source="row:X")
    before = count(db)
    proc = run_row_item(tmp_path, db, "ensure", "X", "--title", "t", "--source", "row:X")
    ok(proc)
    assert proc.stdout.startswith("row-item ensure X: no-op"), proc.stdout
    assert count(db) == before
    assert kinds(db, "X", "item.note") == []


def test_ensure_locator_source_still_writes_its_note_once(tmp_path, db):
    """A ``<rel>#<ID>`` source keeps its ``also at`` note: written once on the mint, never again
    on a repeat, and once more for the same item when a launch's ``row:`` ensure ran first."""
    ok(run_row_item(tmp_path, db, "ensure", "X", "--title", "t", "--source", "roadmaps/f.md#X"))
    ok(run_row_item(tmp_path, db, "ensure", "X", "--title", "t", "--source", "roadmaps/f.md#X"))
    assert [e.payload["text"] for e in kinds(db, "X", "item.note")] == ["also at roadmaps/f.md#X"]
    ok(run_row_item(tmp_path, db, "ensure", "Y", "--title", "t", "--source", "row:Y"))
    ok(run_row_item(tmp_path, db, "ensure", "Y", "--title", "t", "--source", "roadmaps/f.md#Y"))
    assert [e.payload["text"] for e in kinds(db, "Y", "item.note")] == ["also at roadmaps/f.md#Y"]


def test_launch_minted_row_is_adopted_by_the_roadmap_import(tmp_path, db):
    """A row ``scripts/launch-seat.sh`` minted (its exact ``ensure`` words) is the item the roadmap
    import later adopts for that row's ticket: ``ledger import`` (build_plan, then apply_plan) plans
    and writes its spec, with no ambiguity and no "not this ticket" mismatch."""
    mint_argv = next(call for call in launch_seat_ensure_calls() if "--check" not in call)
    argv = [word.replace("${id}", "AA1").replace("$id", "AA1") for word in mint_argv]
    ok(run_row_item(tmp_path, db, *argv, harness="launch-seat", agent="launch-test"))
    assert [e.payload["source"] for e in kinds(db, "AA1", "item.created")] == ["row:AA1"]
    roadmaps = tmp_path / "roadmaps"
    roadmaps.mkdir()
    (roadmaps / "f.md").write_text(
        "### Ticket: AA1 \u2014 launched first\n- AI-able: yes\n- Prompt: p\n", encoding="utf-8")
    planned = ledger(tmp_path, db, "import", "--roadmaps", str(roadmaps), "--plan")["data"]
    assert planned["ambiguous"] == [], planned["ambiguous"]
    assert [row["action"] for row in planned["specs"] if row["item_id"] == "AA1"] == ["write"], planned
    applied = ledger(tmp_path, db, "import", "--roadmaps", str(roadmaps), "--apply")["data"]
    assert applied["ambiguous"] == [] and applied["errors"] == [], applied
    assert applied["specs_written"] == 1, applied
    assert len(kinds(db, "AA1", "item.spec")) == 1
    also_at = [e.payload["text"] for e in kinds(db, "AA1", "item.note")
               if str(e.payload.get("text", "")).startswith("also at ")]
    assert len(also_at) == 1 and also_at[0].endswith("f.md#AA1"), also_at


def test_parse_ensure_source_forms():
    lib()
    from ledger_import.locator import parse_ensure_source  # noqa: PLC0415

    assert parse_ensure_source("row:X") == (None, "X")
    assert parse_ensure_source("roadmaps/f.md#X") == ("roadmaps/f.md", "X")
    assert parse_ensure_source("row:") is None
    assert parse_ensure_source("ROW:X") is None
    assert parse_ensure_source("row:X ") is None


@pytest.mark.parametrize("row_id", ["rm-X", "RM-X", "Rm-X", "rM-X", "rm-"])
def test_parse_ensure_source_refuses_a_legacy_prefixed_id_in_the_row_form(row_id):
    """The shared parser itself refuses ``row:rm-<X>`` (any case), with the same id as the one the
    caller would pass: the ensure-level cell cannot reach this branch, since ``rm-X`` is never the
    positional id."""
    lib()
    from ledger_import.locator import parse_ensure_source  # noqa: PLC0415

    assert parse_ensure_source(f"row:{row_id}") is None
    assert parse_ensure_source(f"roadmaps/f.md#{row_id}") is None
    assert parse_ensure_source(None) is None  # type: ignore[arg-type]


def launch_seat_ensure_calls() -> list[list[str]]:
    """Every ``launch_rows_run ensure ...`` call in scripts/launch-seat.sh, as its words after
    ``launch_rows_run``."""
    calls = []
    for line in LAUNCH_SEAT.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("launch_rows_run ensure "):
            calls.append(shlex.split(line, comments=True)[1:])
    return calls


def launch_seat_ensure_calls_by_function() -> dict[str, list[list[str]]]:
    """Every ``launch_rows_run ensure ...`` call in scripts/launch-seat.sh, as its words after
    ``launch_rows_run``, keyed by the shell function (a ``name() {`` line at column 0) that holds
    it."""
    calls: dict[str, list[list[str]]] = {}
    function = ""
    for line in LAUNCH_SEAT.read_text(encoding="utf-8").splitlines():
        head = line.rstrip()
        if head.endswith("() {") and not line[:1].isspace():
            function = head[: -len("() {")]
        if line.strip().startswith("launch_rows_run ensure "):
            calls.setdefault(function, []).append(shlex.split(line, comments=True)[1:])
    return calls


def test_the_exact_source_launch_seat_passes_to_ensure_is_accepted(tmp_path, db):
    """Pins the three ``launch_rows_run ensure`` calls in scripts/launch-seat.sh, each by the
    function that makes it: the preflight check (preflight_launch_rows, ``--check``), the fresh
    launch's mint (claim_launch_rows) and the continuation's mint (continue_launch_items). The test
    reads them from the script, substitutes the row id for ``$id`` and runs row-item with those
    exact words (and the harness and agent flags ``launch_rows_run`` adds)."""
    by_function = launch_seat_ensure_calls_by_function()
    expected = ["claim_launch_rows", "continue_launch_items", "preflight_launch_rows"]
    assert sorted(by_function) == expected, f"expected one ensure call in each of {expected} in {LAUNCH_SEAT}, found {by_function}"
    for function, found in by_function.items():
        assert len(found) == 1, f"expected one ensure call in {function}, found {found}"
    assert len(launch_seat_ensure_calls()) == 3, launch_seat_ensure_calls()
    calls = {
        "check": by_function["preflight_launch_rows"][0],
        "mint": by_function["claim_launch_rows"][0],
        "continuation": by_function["continue_launch_items"][0],
    }
    assert "--check" in calls["check"], calls
    assert "--check" not in calls["mint"] and "--check" not in calls["continuation"], calls
    row_id = "AA1"
    continued_id = "AA2"

    def argv_for(call, item_id):
        return [word.replace("${id}", item_id).replace("$id", item_id) for word in call]

    argvs = {name: argv_for(call, row_id) for name, call in calls.items()}
    for name, argv in argvs.items():
        assert argv[0] == "ensure" and argv[1] == row_id and "--source" in argv, (name, argv)
        assert not any("$" in word for word in argv), f"unsubstituted word in the {name} call: {argv}"
    sources = {argv[argv.index("--source") + 1] for argv in argvs.values()}
    assert len(sources) == 1, sources  # all three call sites pass the same source form
    (source,) = sources
    check_argv, mint_argv = argvs["check"], argvs["mint"]
    continuation_argv = argv_for(calls["continuation"], continued_id)

    def run(argv):
        return run_row_item(tmp_path, db, *argv, harness="launch-seat", agent="launch-test")

    proc = run(check_argv)
    ok(proc)
    # The mint alone: a row: source writes no also-at note.
    assert proc.stdout.strip() == f"row-item ensure {row_id}: check would-write=1", proc.stdout
    assert not db.exists()  # --check read and wrote nothing
    ok(run(mint_argv))
    assert [e.payload["source"] for e in kinds(db, row_id, "item.created")] == [source]
    proc = run(check_argv)
    ok(proc)
    assert proc.stdout.strip() == f"row-item ensure {row_id}: check no-op", proc.stdout
    # The continuation's mint, for an item the packet names that the ledger lacks.
    ok(run(continuation_argv))
    continued_source = continuation_argv[continuation_argv.index("--source") + 1]
    assert [e.payload["source"] for e in kinds(db, continued_id, "item.created")] == [continued_source]
    assert continued_source == source.replace(row_id, continued_id), (continued_source, source)


# --- claim and renew ---------------------------------------------------------------


def test_claim_race_two_processes(tmp_path, db, item):
    trials = []
    for trial in range(5):
        ok(run_row_item(tmp_path, db, "ensure", f"RACE{trial}", "--title", "r", "--source", f"r/{trial}.md#RACE{trial}"))
        hook = barrier_hook(tmp_path, tmp_path / f"barrier{trial}")
        procs = [
            start_row_item(tmp_path, db, "claim", f"RACE{trial}", "--seat", seat, agent=seat, hook=hook)
            for seat in ("seat-a", "seat-b")
        ]
        outs = [p.communicate(timeout=120) for p in procs]
        codes = sorted(p.returncode for p in procs)
        loser = next((o[1] for p, o in zip(procs, outs) if p.returncode == 3), "")
        trials.append((codes, len(claim_events(db, f"RACE{trial}")), loser.strip()))
    for codes, claims, loser in trials:
        assert codes == [0, 3], trials
        assert claims == 1, trials
        assert loser.startswith("row_item_held "), trials


def test_claim_refuses_blocked_and_closed(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=ASK-1", item)
    before = count(db)
    proc = run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a")
    refused(proc, 3, "row_item_not_claimable")
    assert proc.stderr.split() == ["row_item_not_claimable", "blocked"]
    ledger(tmp_path, db, "state", "--status=closed", item)
    before = count(db)
    proc = run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a")
    assert proc.stderr.split() == ["row_item_not_claimable", "closed"]
    assert proc.returncode == 3
    assert count(db) == before


def test_claim_blocked_between_read_and_write_refuses(tmp_path, db, item):
    hook = hook_file(tmp_path, ledger_cmd(db, "state", "--status=blocked", "--blocked-by=ASK-1", item))
    proc = run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a", hook=hook)
    refused(proc, 3, "row_item_not_claimable")
    assert claim_events(db, item) == []


def test_holder_is_owner_first(tmp_path, db, item):
    ledger(tmp_path, db, "claim", "--owner=owner-a", "--claim=claim-b", item)
    before = count(db)
    refused(run_row_item(tmp_path, db, "renew", item, "--seat", "claim-b"), 3, "row_item_not_holder")
    refused(run_row_item(tmp_path, db, "release", item, "--from", "claim-b", "--to", "x"), 3, "row_item_not_holder")
    assert count(db) == before
    ok(run_row_item(tmp_path, db, "renew", item, "--seat", "owner-a"))
    assert count(db) == before + 1


def test_claim_and_renew_repeat_write_nothing(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    before = count(db)
    for verb in ("claim", "renew", "claim"):
        proc = run_row_item(tmp_path, db, verb, item, "--seat", "seat-a")
        ok(proc)
        assert "no-op" in proc.stdout.splitlines()[0]
    assert count(db) == before


def claim_expiring_in(db: Path, item: str, seat: str, seconds: int) -> None:
    """Seed ``seat``'s claim as row-item writes it, with the lease ending ``seconds`` from now.

    The injected clock: a negative ``seconds`` is a lease that already ran out, so a test of
    expiry reads real time and waits for nothing. The stamp is the lease verbs' only time input.
    """
    _loop, store = lib()
    from ledger import lease  # noqa: PLC0415

    ends = lease.expires_at(0, at=datetime.now(UTC) + timedelta(seconds=seconds))
    with store.open_ledger(db) as lg:
        lg.append(kind="item.state", payload={"status": "claimed", "owner": seat, "claim": seat,
                                              "expires_at": ends},
                  item_id=item, idempotency_key=uuid.uuid4().hex, harness="test")


def test_same_seat_claim_after_expiry_restamps(tmp_path, db, item):
    claim_expiring_in(db, item, "seat-a", -60)
    ready = ledger(tmp_path, db, "ready", check=False)
    assert item in [i["item_id"] for i in (ready["data"] or {}).get("items", [])]
    before = count(db)
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    assert count(db) == before + 1
    ready = ledger(tmp_path, db, "ready", check=False)
    assert item not in [i["item_id"] for i in (ready["data"] or {}).get("items", [])]


def test_renew_past_window_extends(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a", "--ttl", "301"))
    first = claim_events(db, item)[-1].payload["expires_at"]
    ok(run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a"))
    claims = claim_events(db, item)
    assert len(claims) == 2
    assert claims[-1].payload["expires_at"] > first
    assert claims[-1].idempotency_key.startswith(f"row-item:renew:{item}:")


def test_short_ttl_renew_inside_margin_extends(tmp_path, db, item):
    # ttl 120 -> margin 60: a lease with 30 s left is unexpired and inside
    # the margin, so a renew writes. 30 s cannot elapse between seed and the
    # subprocess read, so this cannot slip onto the expired-lease write path.
    claim_expiring_in(db, item, "seat-a", 30)
    first = claim_events(db, item)[-1].payload["expires_at"]
    before = count(db)
    ok(run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a", "--ttl", "120"))
    claims = claim_events(db, item)
    assert count(db) == before + 1
    assert len(claims) == 2
    assert claims[-1].payload["expires_at"] > first
    assert claims[-1].idempotency_key.startswith(f"row-item:renew:{item}:")
    # an immediate repeat finds the new lease fresh (remaining ~120 > 60): no write
    proc = run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a", "--ttl", "120")
    ok(proc)
    assert "no-op" in proc.stdout.splitlines()[0]
    assert count(db) == before + 1


def test_long_ttl_margin_is_capped_at_300(tmp_path, db, item):
    # ttl 1300 -> margin min(300, 650) = 300: fresh only if remaining > 1000. A lease
    # claimed with ttl 900 has about 900 left, so the renew writes. Without the cap the
    # margin is 650 (fresh above 650) and the renew would be a no-op.
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a", "--ttl", "900"))
    first = claim_events(db, item)[-1].payload["expires_at"]
    before = count(db)
    ok(run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a", "--ttl", "1300"))
    claims = claim_events(db, item)
    assert count(db) == before + 1
    assert len(claims) == 2
    assert claims[-1].payload["expires_at"] > first


@pytest.mark.parametrize("setup", ["open", "blocked", "closed", "other"])
def test_renew_refuses_non_holder_states(tmp_path, db, item, setup):
    if setup == "blocked":
        ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=ASK-1", item)
    elif setup == "closed":
        ledger(tmp_path, db, "state", "--status=closed", item)
    elif setup == "other":
        ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-b", agent="seat-b"))
    before = count(db)
    refused(run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a"), 3, "row_item_not_holder")
    assert count(db) == before


def test_renew_after_release_refused(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    ok(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b"))
    before = count(db)
    proc = run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a")
    refused(proc, 3, "row_item_not_holder")
    assert proc.stderr.split() == ["row_item_not_holder", "open", "-"]
    assert count(db) == before


def test_renew_release_interleaved_refuses(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a", "--ttl", "301"))
    hook = hook_file(tmp_path, ledger_cmd(db, "state", "--status=open", item))
    proc = run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a", hook=hook)
    refused(proc, 3, "row_item_not_holder")
    assert status(tmp_path, db, item)["status"] == "open"
    assert len(claim_events(db, item)) == 1


def test_renew_never_stamps_loop_hand_off(tmp_path, db, item):
    manage(db, item)
    ledger(tmp_path, db, "state", "--status=claimed", "--claim=seat-a", item)
    before = count(db)
    for verb in ("renew", "claim"):
        proc = run_row_item(tmp_path, db, verb, item, "--seat", "seat-a")
        ok(proc)
        assert proc.stderr.split() == ["row_item_loop_held", item]
        assert "finding row_item_loop_held" in proc.stdout.splitlines()[0]
    assert count(db) == before


def test_claim_other_holder_on_loop_hand_off_refused(tmp_path, db, item):
    manage(db, item)
    ledger(tmp_path, db, "state", "--status=claimed", "--claim=seat-a", item)
    before = count(db)
    proc = run_row_item(tmp_path, db, "claim", item, "--seat", "seat-b")
    refused(proc, 3, "row_item_held")
    assert proc.stderr.split() == ["row_item_held", "seat-a"]
    assert count(db) == before


def test_unstamped_claim_on_unmanaged_item_is_stamped(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=claimed", "--owner=seat-a", item)
    ok(run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a"))
    assert "expires_at" in claim_events(db, item)[-1].payload
    refused(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-b"), 3, "row_item_held")


def test_legacy_unstamped_other_holder_is_held(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=claimed", "--owner=seat-a", item)
    before = count(db)
    refused(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-b"), 3, "row_item_held")
    assert count(db) == before


def test_progress_stamp_keeps_holder_live(tmp_path, db, item):
    claim_expiring_in(db, item, "seat-a", -60)
    progress(db, item, ttl=3600)
    before = count(db)
    refused(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-b"), 3, "row_item_held")
    proc = run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a", "--ttl", "3600")
    ok(proc)
    assert "no-op" in proc.stdout.splitlines()[0]
    assert count(db) == before


def test_expired_other_holder_is_taken_over(tmp_path, db, item):
    claim_expiring_in(db, item, "seat-a", -60)
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-b", agent="seat-b"))
    payload = claim_events(db, item)[-1].payload
    assert payload["owner"] == "seat-b" and payload["prior_holder"] == "seat-a"


def test_own_expired_lease_is_renewed(tmp_path, db, item):
    # The ledger's query shows a lapsed lease as open and keeps the recorded
    # claimed in recorded_status; its own holder still renews it.
    claim_expiring_in(db, item, "seat-a", -60)
    shown = status(tmp_path, db, item)
    assert shown["status"] == "open" and shown["recorded_status"] == "claimed"
    before = count(db)
    ok(run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a"))
    assert count(db) == before + 1
    payload = claim_events(db, item)[-1].payload
    assert payload["owner"] == "seat-a" and "prior_holder" not in payload
    assert status(tmp_path, db, item)["status"] == "claimed"


def test_expired_claim_is_released_by_its_holder(tmp_path, db, item):
    claim_expiring_in(db, item, "seat-a", -60)
    assert status(tmp_path, db, item)["status"] == "open"
    ok(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b"))
    assert kinds(db, item, "item.state")[-1].payload == {"status": "open"}
    assert kinds(db, item, "item.note")[-1].payload["text"] == "released from seat-a for seat-b"


def test_holderless_claimed_is_claimable(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=claimed", item)
    assert status(tmp_path, db, item)["owner"] is None
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    payload = claim_events(db, item)[-1].payload
    assert payload["owner"] == "seat-a" and payload["claim"] == "seat-a"
    assert "prior_holder" not in payload


def test_spec_version_stamped_on_claim(tmp_path, db, item):
    ledger(tmp_path, db, "spec", "set", item, "--title=t", "--body=b")
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    assert claim_events(db, item)[-1].payload["spec_version"] == 1


def test_claim_payload_matches_ledger_claim_shape(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    event = claim_events(db, item)[-1]
    assert set(event.payload) == {"status", "owner", "claim", "expires_at"}
    assert event.idempotency_key.startswith(f"row-item:claim:{item}:")
    # the ledger reads it as its own: another holder's ledger claim is refused
    other = ledger(tmp_path, db, "claim", item, agent="seat-b", check=False)
    assert other["_rc"] == 3 and other["error"]["code"] == "claimed"


def test_plain_lease_on_managed_item_is_a_lease(tmp_path, db, item):
    manage(db, item)
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a", "--ttl", "301"))
    assert "expires_at" in claim_events(db, item)[-1].payload
    ok(run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a"))
    assert len(claim_events(db, item)) == 2
    ok(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b"))
    assert status(tmp_path, db, item)["status"] == "open"


# --- release ------------------------------------------------------------------------


@pytest.mark.parametrize("setup", ["open", "closed", "blocked", "other"])
def test_release_refuses_non_holder(tmp_path, db, item, setup):
    if setup == "closed":
        ledger(tmp_path, db, "state", "--status=closed", item)
    elif setup == "blocked":
        ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=ASK-1", item)
    elif setup == "other":
        ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-b"))
    before = count(db)
    refused(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-c"), 3,
            "row_item_not_holder")
    assert count(db) == before


def test_release_writes_open_and_note(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    ok(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b"))
    assert status(tmp_path, db, item)["status"] == "open"
    assert kinds(db, item, "item.note")[-1].payload["text"] == "released from seat-a for seat-b"


def test_release_retry_after_successor_claim_is_noop(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    ok(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b"))
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-b"))
    before = count(db)
    proc = run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b")
    ok(proc)
    assert count(db) == before


def test_release_repeat_to_other_successor_refused(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    ok(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b"))
    before = count(db)
    refused(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-c"), 3,
            "row_item_not_holder")
    assert count(db) == before


def test_forged_release_note_is_not_proof(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    ledger(tmp_path, db, "state", "--status=open", item)
    ledger(tmp_path, db, "note", item, "released from seat-a for seat-b")
    before = count(db)
    refused(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b"), 3,
            "row_item_not_holder")
    assert count(db) == before


def test_release_takeover_interleaved_refuses(tmp_path, db, item):
    claim_expiring_in(db, item, "seat-a", -60)
    hook = hook_file(tmp_path, ledger_cmd(db, "claim", item, agent="seat-b"))
    proc = run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b", hook=hook)
    refused(proc, 3, "row_item_not_holder")
    assert proc.stderr.split() == ["row_item_not_holder", "claimed", "seat-b"]
    row = status(tmp_path, db, item)
    assert row["status"] == "claimed" and row["owner"] == "seat-b"


def test_release_proof_survives_60_later_notes(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    ok(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b"))
    batch = [{"kind": "item.note", "payload": {"text": f"n{i}"}} for i in range(60)]
    ledger(tmp_path, db, "append-many", item, stdin=json.dumps(batch))
    before = count(db)
    ok(run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b"))
    assert count(db) == before


def test_release_loop_held_is_finding(tmp_path, db, item):
    manage(db, item)
    ledger(tmp_path, db, "state", "--status=claimed", "--claim=seat-a", item)
    before = count(db)
    proc = run_row_item(tmp_path, db, "release", item, "--from", "seat-a", "--to", "seat-b")
    ok(proc)
    assert proc.stderr.split() == ["row_item_loop_held", item]
    assert count(db) == before


# --- links and notes -------------------------------------------------------------------


def test_link_pr_branch_session_keyed(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "link-pr", item, URL))
    before = count(db)
    ok(run_row_item(tmp_path, db, "link-pr", item, URL))
    assert count(db) == before
    ok(run_row_item(tmp_path, db, "link-pr", item, URL2))
    assert count(db) == before + 1
    ok(run_row_item(tmp_path, db, "close", item, "--pr", URL, "--why", "merged"))
    pr_links = [e for e in kinds(db, item, "item.linked") if e.payload["rel"] == "pr"]
    assert sorted(e.payload["target"] for e in pr_links) == [URL, URL2]


def test_link_pr_stamps_actor_and_session_like_cli(tmp_path, db, item):
    env = {"LEDGER_OPERATOR": "operator", "LEDGER_SESSION": "session-7"}
    ok(run_row_item(tmp_path, db, "link-branch", item, "feat/stamps", extra_env=env))
    ok(run_row_item(tmp_path, db, "link-pr", item, URL, extra_env=env))
    branch, pr = kinds(db, item, "item.linked")
    assert (branch.actor, branch.session) == ("operator/seat-a", "session-7")
    assert (pr.actor, pr.session) == (branch.actor, branch.session)


def test_link_pr_stamps_model_like_cli(tmp_path, db, item):
    env = {
        "LEDGER_OPERATOR": "operator",
        "LEDGER_AGENT": "agent-x",
        "LEDGER_SESSION": "session-7",
        "LEDGER_MODEL": "claude-opus-5-5",
    }
    ok(run_row_item(tmp_path, db, "link-pr", item, URL, extra_env=env, agent="agent-x"))
    ledger(tmp_path, db, "note", item, "cli stamp", extra_env=env)
    pr = [e for e in kinds(db, item, "item.linked") if e.payload.get("rel") == "pr"][-1]
    note = kinds(db, item, "item.note")[-1]
    assert (pr.actor, pr.session, pr.model) == ("operator/agent-x", "session-7", "claude-opus-5-5")
    assert (pr.actor, pr.session, pr.model) == (note.actor, note.session, note.model)


def test_link_pr_session_model_overrides_env_like_cli(tmp_path, db, item):
    lib()
    from ledger.session_model import record_hook_model, stamp  # noqa: PLC0415

    env = {
        "LEDGER_OPERATOR": "operator",
        "LEDGER_AGENT": "agent-x",
        "LEDGER_SESSION": "session-7",
        "LEDGER_MODEL": "model-from-env",
    }
    recorded_model = "model-from-session"
    assert record_hook_model(
        db, env["LEDGER_SESSION"], "model", recorded_model, "SessionStart", stamp()
    )
    ok(run_row_item(tmp_path, db, "link-pr", item, URL, extra_env=env, agent="agent-x"))
    ledger(tmp_path, db, "note", item, "cli stamp", extra_env=env)
    pr = [e for e in kinds(db, item, "item.linked") if e.payload.get("rel") == "pr"][-1]
    note = kinds(db, item, "item.note")[-1]
    assert pr.model == recorded_model
    assert pr.model == note.model


def test_link_pr_omits_model_when_cli_has_none(tmp_path, db, item):
    env = {
        "LEDGER_OPERATOR": "operator",
        "LEDGER_AGENT": "agent-x",
        "LEDGER_SESSION": "session-7",
    }
    ok(run_row_item(tmp_path, db, "link-pr", item, URL, extra_env=env, agent="agent-x"))
    ledger(tmp_path, db, "note", item, "cli stamp", extra_env=env)
    pr = [e for e in kinds(db, item, "item.linked") if e.payload.get("rel") == "pr"][-1]
    note = kinds(db, item, "item.note")[-1]
    assert (pr.actor, pr.session, pr.model) == ("operator/agent-x", "session-7", None)
    assert (pr.actor, pr.session, pr.model) == (note.actor, note.session, note.model)


def test_link_pr_on_loop_managed_item_is_finding(tmp_path, db, item):
    manage(db, item)
    before = count(db)
    proc = run_row_item(tmp_path, db, "link-pr", item, URL)
    ok(proc)
    assert proc.stderr.split() == ["row_item_loop_managed", item, "loop-pr"]
    assert count(db) == before


def test_link_pr_refuses_another_item_and_preserves_equivalent_link(tmp_path, db, item):
    mint(tmp_path, db, "OTHER")
    ledger(tmp_path, db, "link", item, "--rel", "pr", "--target", "ACME/Repo#7")
    before = count(db)
    ok(run_row_item(tmp_path, db, "link-pr", item, URL))
    assert count(db) == before
    proc = run_row_item(tmp_path, db, "link-pr", "OTHER", URL)
    refused(proc, 3, "pr_item_link_conflict")
    assert count(db) == before


def test_link_pr_racing_after_both_reads_links_exactly_one(tmp_path, db, item):
    mint(tmp_path, db, "OTHER")
    hook = barrier_hook(tmp_path, tmp_path / "pr-barrier")
    processes = [
        start_row_item(tmp_path, db, "link-pr", row, URL, agent=row, hook=hook)
        for row in (item, "OTHER")
    ]
    outcomes = []
    for process in processes:
        out, err = process.communicate(timeout=60)
        outcomes.append((process.returncode, out, err))
    assert sorted(code for code, _, _ in outcomes) == [0, 3], outcomes
    assert [err.split()[0] for code, _, err in outcomes if code] == ["pr_item_link_conflict"]
    assert len([e for e in all_events(db) if e.kind == "item.linked"
                and e.payload.get("rel") == "pr"]) == 1


def test_link_pr_cross_item_check_stays_in_append_transaction(tmp_path, db, item):
    mint(tmp_path, db, "OTHER")
    barrier = tmp_path / "unlocked-lookups"
    barrier.mkdir()
    # Exercise the real helper with two independent connections. If a future
    # edit moves lookup out of the write transaction, both stale reads finish
    # before either append; transaction-protected reads must not rendezvous.
    program = r'''
import json, pathlib, sys, time
sys.path.insert(0, sys.argv[1])
import row_pr_link as helper
database, item, url, barrier = sys.argv[2:]
rg = helper.load_review_gate()
lookup = rg.pr_item._lookup
def interleave(lg, url):
    linked = lookup(lg, url)
    if not lg._conn.in_transaction:
        pathlib.Path(barrier, item).touch()
        deadline = time.monotonic() + 15
        while len(list(pathlib.Path(barrier).iterdir())) != 2:
            if time.monotonic() >= deadline:
                raise RuntimeError("second unlocked lookup never arrived")
            time.sleep(0.01)
    return linked
rg.pr_item._lookup = interleave
try:
    with helper.open_ledger(database) as lg:
        print(json.dumps(helper.link(lg, rg, item, url, "race:" + item, "test", item)))
except Exception as exc:
    print(getattr(exc, "name", type(exc).__name__), file=sys.stderr)
    raise SystemExit(3)
'''
    processes = [
        subprocess.Popen(
            [sys.executable, "-I", "-c", program, str(ROOT / "scripts"),
             str(db), row, URL, str(barrier)],
            env=base_env(tmp_path, db), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for row in (item, "OTHER")
    ]
    outcomes = []
    for process in processes:
        out, err = process.communicate(timeout=30)
        outcomes.append((process.returncode, out, err))
    assert sorted(code for code, _, _ in outcomes) == [0, 3], outcomes
    assert [err.strip() for code, _, err in outcomes if code] == ["pr_item_link_conflict"]
    assert len([e for e in all_events(db) if e.kind == "item.linked"
                and e.payload.get("rel") == "pr"]) == 1


def test_facts_accepts_short_pr_identity(tmp_path, db, item):
    ledger(tmp_path, db, "link", item, "--rel", "pr", "--target", "ACME/Repo#7")
    assert facts_of(tmp_path, db) == facts_line(links=1, match=1)


def test_repeat_from_another_caller_writes_nothing(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "note", item, "--key", "k1", "hello"))
    before = count(db)
    proc = run_row_item(tmp_path, db, "note", item, "--key", "k1", "hello", harness="other",
                        agent="seat-z", extra_env={"LEDGER_SESSION": "sess-2"})
    ok(proc)
    assert count(db) == before


def test_key_conflict_refused(tmp_path, db, item):
    ledger(tmp_path, db, "note", "--idempotency-key", f"row-item:note:{item}:k1", item, "other text")
    before = count(db)
    proc = run_row_item(tmp_path, db, "note", item, "--key", "k1", "mine")
    refused(proc, 3, "row_item_key_conflict")
    assert proc.stderr.split() == ["row_item_key_conflict", f"row-item:note:{item}:k1"]
    assert count(db) == before


def test_note_reserved_prefix_is_ledger_failed(tmp_path, db, item):
    before = count(db)
    proc = run_row_item(tmp_path, db, "note", item, "--key", "k1", "work: x")
    refused(proc, 2, "row_item_ledger_failed")
    assert proc.stderr.split()[:2] == ["row_item_ledger_failed", "validation"]
    assert count(db) == before


def test_key_components_encoded(tmp_path, db):
    for row in ("A:B", "A", "P", "P:X"):
        ok(run_row_item(tmp_path, db, "ensure", row, "--title", row, "--source", f"rows/{row.replace(':', '-')}.md#{row}"))
    ok(run_row_item(tmp_path, db, "note", "A:B", "--key", "C", "one"))
    ok(run_row_item(tmp_path, db, "note", "A", "--key", "B:C", "two"))
    assert [e.payload["text"] for e in kinds(db, "A:B", "item.note")][-1] == "one"
    assert [e.payload["text"] for e in kinds(db, "A", "item.note")][-1] == "two"
    ok(run_row_item(tmp_path, db, "ensure", "X:Y", "--title", "c", "--source", "rows/same.md#X:Y", "--parent", "P"))
    ok(run_row_item(tmp_path, db, "ensure", "Y", "--title", "c", "--source", "rows/same.md#Y", "--parent", "P:X"))
    assert [e.payload["text"] for e in kinds(db, "P", "item.note")][-1] == "sub-row X:Y at rows/same.md#X:Y"
    assert [e.payload["text"] for e in kinds(db, "P:X", "item.note")][-1] == "sub-row Y at rows/same.md#Y"
    keys = [e.idempotency_key for e in all_events(db) if e.idempotency_key.startswith("row-item:note:")]
    assert sorted(keys) == ["row-item:note:A%3AB:C", "row-item:note:A:B%3AC"]


def test_encoding_unit():
    module = load_module()
    assert module.enc("ROW1") == "ROW1"
    assert module.enc("a:b%c/d é") == "a%3Ab%25c%2Fd%20%C3%A9"
    assert ":" not in module.enc("::")


# --- close ---------------------------------------------------------------------------


def test_close_note_key_binds_producer_to_shadow_selector():
    module = load_module()
    from row_close_key import bound_close_note

    projection = spec_projection(module, GOOD_SPEC)
    projection.created_event_id = 1
    why = "merged"
    decision = module.decide_close(projection, URL, why)
    note = next(want for want in decision.wants if want.kind == "item.note")
    assert bound_close_note(note.key, projection.item, URL, why) is True
    assert bound_close_note(note.key, projection.item, URL2, why) is False
    assert bound_close_note(note.key, projection.item, URL, "not merged") is False


def test_close_is_one_batch(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "close", item, "--pr", URL, "--why", "merged"))
    events = all_events(db, item)
    assert [e.kind for e in events[-2:]] == ["item.note", "item.state"]
    assert kinds(db, item, "item.linked") == []
    assert events[-1].payload == {"status": "closed"}
    assert events[-2].payload == {"text": "closed: merged"}


def test_close_batch_refusal_writes_none(tmp_path, db, item):
    mint(tmp_path, db, "ELSEWHERE")
    module = load_module()
    cycle = status(tmp_path, db, item)["created_event_id"]
    state_key = f"row-item:close:{item}:{cycle}:{module.sha12(URL + chr(10) + 'merged')}:state"
    hook = hook_file(tmp_path, ledger_cmd(db, "note", "--idempotency-key", state_key, "ELSEWHERE", "squat"))
    before_item = count(db, item)
    proc = run_row_item(tmp_path, db, "close", item, "--pr", URL, "--why", "merged", hook=hook)
    refused(proc, 3, "row_item_key_conflict")
    assert count(db, item) == before_item
    assert status(tmp_path, db, item)["status"] == "open"


def test_close_reopen_close_is_a_new_cycle(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "close", item, "--why", "done"))
    ledger(tmp_path, db, "state", "--status=open", item)
    ok(run_row_item(tmp_path, db, "close", item, "--why", "done"))
    closes = [e for e in kinds(db, item, "item.state") if e.payload["status"] == "closed"]
    notes = [e for e in kinds(db, item, "item.note") if e.payload["text"] == "closed: done"]
    assert len(closes) == 2 and len(notes) == 2
    assert status(tmp_path, db, item)["status"] == "closed"


def test_loop_managed_close_retry_writes_nothing(tmp_path, db, item):
    manage(db, item)
    for attempt in range(2):
        proc = run_row_item(tmp_path, db, "close", item, "--pr", URL, "--why", "merged")
        ok(proc)
        assert proc.stderr.split() == ["row_item_loop_managed", item, "loop-close"]
    notes = [e for e in kinds(db, item, "item.note") if e.payload["text"] == "closed: merged"]
    assert len(notes) == 1
    assert kinds(db, item, "item.linked") == []
    assert status(tmp_path, db, item)["status"] == "open"


def test_close_fresh_item_uses_created_event_id(tmp_path, db, item):
    assert status(tmp_path, db, item)["state_event_id"] is None
    ok(run_row_item(tmp_path, db, "close", item, "--why", "done"))
    assert status(tmp_path, db, item)["status"] == "closed"
    created = status(tmp_path, db, item)["created_event_id"]
    assert kinds(db, item, "item.state")[-1].idempotency_key.startswith(f"row-item:close:{item}:{created}:")


def test_close_already_closed_is_noop(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "close", item, "--why", "done"))
    before = count(db)
    proc = run_row_item(tmp_path, db, "close", item, "--why", "other reason")
    ok(proc)
    assert count(db) == before
    assert "no-op" in proc.stdout.splitlines()[0]


def test_close_interleaved_close_writes_no_duplicate(tmp_path, db, item):
    hook = hook_file(tmp_path, ledger_cmd(db, "state", "--status=closed", item))
    ok(run_row_item(tmp_path, db, "close", item, "--why", "done", hook=hook))
    closes = [e for e in kinds(db, item, "item.state") if e.payload["status"] == "closed"]
    assert len(closes) == 1


def test_close_reason_with_reserved_prefix_closes(tmp_path, db, item):
    proc = run_row_item(tmp_path, db, "close", item, "--why", "work: merged")
    ok(proc)
    assert status(tmp_path, db, item)["status"] == "closed"
    assert kinds(db, item, "item.note")[-1].payload["text"] == "closed: work: merged"
    before = count(db)
    ok(run_row_item(tmp_path, db, "close", item, "--why", "work: merged"))
    assert count(db) == before


def test_close_claimed_and_blocked_items(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    ok(run_row_item(tmp_path, db, "close", item, "--why", "merged"))
    assert status(tmp_path, db, item)["status"] == "closed"
    ok(run_row_item(tmp_path, db, "ensure", "ROW2", "--title", "t", "--source", "rows/s2.md#ROW2"))
    ok(run_row_item(tmp_path, db, "block", "ROW2", "--by", "ASK-1"))
    ok(run_row_item(tmp_path, db, "close", "ROW2", "--why", "merged"))
    assert status(tmp_path, db, "ROW2")["status"] == "closed"


# --- block ---------------------------------------------------------------------------


def blockers(tmp_path, db, item):
    return kinds(db, item, "item.state")[-1].payload.get("blocked_by")


def test_block_new_blocker_is_a_write(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "block", item, "--by", "ASK-A"))
    ok(run_row_item(tmp_path, db, "block", item, "--by", "ASK-B"))
    assert blockers(tmp_path, db, item) == ["ASK-A", "ASK-B"]


def test_block_keeps_existing_blockers(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=X", "--blocked-by=Y", item)
    before = count(db)
    ok(run_row_item(tmp_path, db, "block", item, "--by", "X"))
    assert count(db) == before
    ok(run_row_item(tmp_path, db, "block", item, "--by", "Z"))
    assert blockers(tmp_path, db, item) == ["X", "Y", "Z"]


def test_block_round_trips_odd_blocker_values(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=a b", "--blocked-by=*", item)
    ok(run_row_item(tmp_path, db, "block", item, "--by", "Q"))
    assert blockers(tmp_path, db, item) == ["a b", "*", "Q"]


def test_block_concurrent_blocker_not_lost(tmp_path, db, item):
    hook = hook_file(tmp_path, ledger_cmd(db, "state", "--status=blocked", "--blocked-by=ASK-B", item),
                     once=True)
    ok(run_row_item(tmp_path, db, "block", item, "--by", "ASK-A", hook=hook))
    assert sorted(blockers(tmp_path, db, item)) == ["ASK-A", "ASK-B"]


def test_block_refuses_closed_and_loop_held(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=closed", item)
    before = count(db)
    proc = run_row_item(tmp_path, db, "block", item, "--by", "ASK-A")
    refused(proc, 3, "row_item_closed")
    ok(run_row_item(tmp_path, db, "ensure", "ROW2", "--title", "t", "--source", "rows/s2.md#ROW2"))
    manage(db, "ROW2")
    ledger(tmp_path, db, "state", "--status=claimed", "--claim=seat-a", "ROW2")
    before = count(db)
    proc = run_row_item(tmp_path, db, "block", "ROW2", "--by", "ASK-A")
    ok(proc)
    assert proc.stderr.split() == ["row_item_loop_held", "ROW2"]
    assert count(db) == before


# --- unblock and shared blocker history ----------------------------------------------


def test_unblock_removes_only_exact_target(tmp_path, db, item):
    values = ["a b", "A B", "*", "a bc", "a b", " a b", "A B", "é", "e\u0301"]
    ledger(tmp_path, db, "state", "--status=blocked", *(f"--blocked-by={x}" for x in values), item)
    for by, expected in [
        ("a b", ["A B", "*", "a bc", " a b", "A B", "é", "e\u0301"]),
        ("*", ["A B", "a bc", " a b", "A B", "é", "e\u0301"]),
        ("é", ["A B", "a bc", " a b", "A B", "e\u0301"]),
    ]:
        ok(run_row_item(tmp_path, db, "unblock", item, "--by", by))
        assert kinds(db, item, "item.state")[-1].payload == {"status": "blocked", "blocked_by": expected}


def test_unblock_leaves_inbound_blocker_alone(tmp_path, db, item):
    mint(tmp_path, db, "OTHER")
    ledger(tmp_path, db, "link", "OTHER", item, "--rel=blocks")
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=A", item)
    before = count(db)
    proc = run_row_item(tmp_path, db, "unblock", item, "--by", "OTHER")
    ok(proc)
    assert proc.stderr == f"row_item_not_a_blocker {item}\n"
    assert count(db) == before
    ok(run_row_item(tmp_path, db, "unblock", item, "--by", "A"))
    card = ledger(tmp_path, db, "card", item)["data"]
    assert card["status"] == "open" and card["blockers"] == ["OTHER"]


def test_unblock_keeps_current_owner_and_claim(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", "--owner=owner", "--claim=seat-a",
           "--blocked-by=A", item)
    ok(run_row_item(tmp_path, db, "unblock", item, "--by", "A"))
    row = status(tmp_path, db, item)
    assert (row["status"], row["owner"], row["claim"]) == ("open", "owner", "seat-a")


def test_unblock_last_blocker_opens_item(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    ok(run_row_item(tmp_path, db, "block", item, "--by", "A"))
    proc = run_row_item(tmp_path, db, "unblock", item, "--by", "A")
    ok(proc)
    assert proc.stderr == ""
    assert kinds(db, item, "item.state")[-1].payload == {"status": "open", "blocked_by": []}
    assert ledger(tmp_path, db, "card", item)["data"]["status"] == "open"


def assert_hold_kept(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "block", item, "--by", "A"))
    proc = run_row_item(tmp_path, db, "unblock", item, "--by", "A")
    ok(proc)
    assert kinds(db, item, "item.state")[-1].payload == {"status": "blocked", "blocked_by": []}
    assert proc.stderr == f"row_item_hold_kept {item}\n"
    assert proc.stdout.splitlines()[0] == f"row-item unblock {item}: finding row_item_hold_kept"


def test_unblock_last_blocker_of_listless_run_keeps_hold(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", item)
    assert_hold_kept(tmp_path, db, item)


def create_blocked(db, item):
    _, store = lib()
    with store.open_ledger(db) as lg:
        lg.append(kind="item.created", item_id=item, harness="fixture", idempotency_key=uuid.uuid4().hex,
                  payload={"type": "ticket", "title": "Imported hold", "status": "blocked"})


def test_unblock_import_created_hold_is_kept(tmp_path, db):
    create_blocked(db, "IMPORTED")
    assert_hold_kept(tmp_path, db, "IMPORTED")


def test_unblock_new_explicit_run_opens_after_old_hold(tmp_path, db):
    create_blocked(db, "IMPORTED")
    ledger(tmp_path, db, "state", "--status=open", "IMPORTED")
    ok(run_row_item(tmp_path, db, "block", "IMPORTED", "--by", "A"))
    ok(run_row_item(tmp_path, db, "unblock", "IMPORTED", "--by", "A"))
    assert status(tmp_path, db, "IMPORTED")["status"] == "open"


def test_unblock_repeat_writes_nothing(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=A", "--blocked-by=B", item)
    for by, result in [("A", "finding row_item_not_a_blocker"), ("B", "no-op revision=")]:
        args = ["unblock", item, "--by", by]
        ok(run_row_item(tmp_path, db, *args))
        before = count(db)
        proc = run_row_item(tmp_path, db, *args)
        ok(proc)
        assert count(db) == before
        assert proc.stdout.splitlines()[0].startswith(f"row-item unblock {item}: {result}")


def test_unblock_absent_target_names_finding(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=A", item)
    before = count(db)
    proc = run_row_item(tmp_path, db, "unblock", item, "--by", "a")
    ok(proc)
    assert proc.stderr == f"row_item_not_a_blocker {item}\n"
    assert proc.stdout.splitlines()[0] == f"row-item unblock {item}: finding row_item_not_a_blocker"
    assert count(db) == before


def test_unblock_nonblocked_item_preserves_claim(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    before = all_events(db)
    proc = run_row_item(tmp_path, db, "unblock", item, "--by", "A")
    ok(proc)
    assert proc.stderr == ""
    assert proc.stdout.splitlines()[0] == f"row-item unblock {item}: no-op revision={before[-1].id}"
    assert all_events(db) == before


def test_unblock_closed_refuses(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=closed", item)
    before = count(db)
    refused(run_row_item(tmp_path, db, "unblock", item, "--by", "A"), 3, "row_item_closed")
    assert count(db) == before


@pytest.mark.parametrize("state, finding", [
    (["--status=claimed", "--claim=seat-a"], "row_item_loop_held ROW1"),
    (["--status=blocked", "--blocked-by=A"], "row_item_loop_managed ROW1 loop-unblock"),
], ids=["held", "managed"])
def test_unblock_loop_owned_item_is_not_mutated(tmp_path, db, item, state, finding):
    manage(db, item)
    ledger(tmp_path, db, "state", *state, item)
    before = count(db)
    proc = run_row_item(tmp_path, db, "unblock", item, "--by", "A")
    ok(proc)
    assert proc.stderr == finding + "\n"
    assert count(db) == before


def test_unblock_reblocked_target_can_be_removed_again(tmp_path, db, item):
    for _ in range(2):
        ok(run_row_item(tmp_path, db, "block", item, "--by", "A"))
        ok(run_row_item(tmp_path, db, "unblock", item, "--by", "A"))
        assert status(tmp_path, db, item)["status"] == "open"


def test_unblock_concurrent_added_blocker_survives(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=A", item)
    hook = hook_file(tmp_path, ledger_cmd(db, "state", "--status=blocked", "--blocked-by=A",
                                         "--blocked-by=B", item), once=True)
    ok(run_row_item(tmp_path, db, "unblock", item, "--by", "A", hook=hook))
    assert blockers(tmp_path, db, item) == ["B"]


def test_unblock_concurrent_removal_is_not_resurrected(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=A", "--blocked-by=B", item)
    hook = hook_file(tmp_path, ledger_cmd(db, "state", "--status=blocked", "--blocked-by=A", item),
                     once=True)
    ok(run_row_item(tmp_path, db, "unblock", item, "--by", "A", hook=hook))
    assert kinds(db, item, "item.state")[-1].payload == {"status": "open", "blocked_by": []}


def test_unblock_concurrent_close_is_preserved(tmp_path, db, item):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=A", item)
    hook = hook_file(tmp_path, ledger_cmd(db, "state", "--status=closed", item), once=True)
    before = count(db)
    proc = run_row_item(tmp_path, db, "unblock", item, "--by", "A", hook=hook)
    refused(proc, 3, "row_item_closed")
    assert count(db) == before + 1
    assert status(tmp_path, db, item)["status"] == "closed"


@pytest.mark.parametrize("verb, by, expected", [
    ("block", "C", ["A", "B", "C"]), ("unblock", "A", ["B"]),
])
def test_block_and_unblock_use_inherited_blocker_list(tmp_path, db, item, verb, by, expected):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=A", "--blocked-by=B", item)
    ledger(tmp_path, db, "state", "--status=blocked", item)
    ok(run_row_item(tmp_path, db, verb, item, "--by", by))
    assert blockers(tmp_path, db, item) == expected


@pytest.mark.parametrize("reset, expected", [
    ({"status": "open"}, ["Y"]),
    ({"status": "blocked", "blocked_by": []}, ["Y"]),
    ({"status": "open", "blocked_by": ["X"]}, ["X", "Y"]),
], ids=["open", "empty", "open-list"])
def test_blocker_inheritance_stops_at_reset(tmp_path, db, item, reset, expected):
    ledger(tmp_path, db, "state", "--status=blocked", "--blocked-by=A", item)
    _, store = lib()
    with store.open_ledger(db) as lg:
        lg.append(kind="item.state", item_id=item, payload=reset,
                  idempotency_key=uuid.uuid4().hex, harness="fixture")
    ledger(tmp_path, db, "state", "--status=blocked", item)
    ok(run_row_item(tmp_path, db, "block", item, "--by", "Y"))
    assert blockers(tmp_path, db, item) == expected


def test_blocker_history_ends_at_projected_state():
    module = load_module()
    events = [
        export_event(1, "item.created", {"type": "ticket", "title": "t"}, "c"),
        export_event(2, "item.state", {"status": "blocked", "blocked_by": ["A"]}, "a"),
        export_event(3, "item.state", {"status": "blocked"}, "b"),
        export_event(4, "item.state", {"status": "open"}, "o"),
    ]
    row = {"status": "blocked", "state_event_id": 3, "created_event_id": 1, "revision": 3}
    p = module.project("X", row, events, datetime.now(UTC))
    assert p.blocked_by == ["A"]
    assert module.decide_unblock(p, "A").wants[0].payload == {"status": "open", "blocked_by": []}


@pytest.mark.parametrize("extra", [["--all"], ["--why", "text"], ["--check"]])
def test_unblock_rejects_unsupported_options(tmp_path, db, extra):
    proc = run_row_item(tmp_path, db, "unblock", "ROW1", "--by", "A", *extra)
    refused(proc, 2, "row_item_usage")
    assert not db.exists()


@pytest.mark.parametrize("by", ["", "\udcff"], ids=["empty", "invalid-utf8"])
def test_unblock_invalid_target_refused_before_read(tmp_path, db, monkeypatch, capsys, by):
    module = file_module(tmp_path, monkeypatch)

    class Unreadable(module.Ledger):
        def call(self, *args, **kwargs):
            pytest.fail("invalid --by reached a ledger read")

    code, _, err = run_file_main(module, monkeypatch, capsys, tmp_path, db, Unreadable,
                                 ["unblock", "ROW1", "--by", by])
    assert code == 2 and err == "row_item_bad_label by\n"


# --- the read, retries and failures ---------------------------------------------------


def export_event(number: int, kind: str, payload: dict, key: str) -> dict:
    """One export-item record with the fields project() reads."""
    return dict(id=number, kind=kind, payload=payload, idempotency_key=key)


def test_projection_reads_expiry_keys_blockers_from_export():
    module = load_module()
    now = datetime(2026, 11, 7, 12, 0, tzinfo=UTC)
    later = module.stamp(now + timedelta(hours=2))
    claim_stamp = module.stamp(now + timedelta(hours=1))
    events = [
        export_event(1, "item.created", {"type": "ticket", "title": "t"}, "c"),
        export_event(2, "item.spec", {"version": 3}, "s"),
        export_event(3, "loop.managed", {}, "m"),
        export_event(4, "item.state",
                     {"status": "claimed", "owner": "o", "claim": "c", "expires_at": claim_stamp}, "k4"),
        export_event(5, "item.progress", {"text": "beat"}, "p5"),
        export_event(6, "item.progress", {"text": "beat", "expires_at": later}, "p6"),
    ]
    row = {"status": "claimed", "owner": "o", "claim": "c", "state_event_id": 4,
           "created_event_id": 1, "revision": 6}
    p = module.project("X", row, events, now)
    assert p.holder == "o" and p.expires_at == later and not p.expired
    assert p.loop_managed and p.stamped and not p.loop_held
    assert p.spec_version == 3
    assert p.keys["k4"][0] == "item.state"
    # an unstamped progress event alone leaves the claim's own expiry
    p = module.project("X", row, events[:5], now)
    assert p.expires_at == claim_stamp
    blocked = export_event(7, "item.state", {"status": "blocked", "blocked_by": ["a b", "*"]}, "k7")
    row_b = dict(row, status="blocked", owner=None, claim=None, state_event_id=7, revision=7)
    p = module.project("X", row_b, events + [blocked], now)
    assert p.blocked_by == ["a b", "*"] and p.holder is None
    hand_off = export_event(8, "item.state", {"status": "claimed", "claim": "loop"}, "k8")
    row_h = dict(row, owner=None, claim="loop", state_event_id=8, revision=8)
    p = module.project("X", row_h, events + [hand_off], now)
    assert p.loop_held and not p.legacy_unstamped and p.expires_at is None


def test_unstamped_progress_after_claim_does_not_break_the_helper(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a"))
    progress(db, item, stamped=False)
    proc = run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a")
    ok(proc)
    assert "no-op" in proc.stdout.splitlines()[0]


def test_decayed_ephemeral_event_does_not_stall_reads(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "close", item, "--why", "done"))
    progress(db, item, ttl=60)  # recorded while closed: decays out of the export
    exported = ledger(tmp_path, db, "export-item", item)["data"]
    assert exported["completeness"]["events_decayed"] == 1
    ok(run_row_item(tmp_path, db, "close", item, "--why", "done"))
    ok(run_row_item(tmp_path, db, "note", item, "--key", "after", "still writable"))
    ledger(tmp_path, db, "state", "--status=open", item)
    ok(run_row_item(tmp_path, db, "claim", item, "--seat", "seat-a", "--ttl", "301"))
    ok(run_row_item(tmp_path, db, "renew", item, "--seat", "seat-a"))
    ok(run_row_item(tmp_path, db, "close", item, "--why", "again"))
    assert status(tmp_path, db, item)["status"] == "closed"


def test_stale_twice_exits_4(tmp_path, db, item):
    hook = hook_file(tmp_path, ledger_cmd(db, "note", item, "interleaved"))
    before = count(db, item)
    proc = run_row_item(tmp_path, db, "note", item, "--key", "k1", "mine", hook=hook)
    refused(proc, 4, "row_item_stale_revision")
    notes = [e.payload["text"] for e in kinds(db, item, "item.note")]
    assert "mine" not in notes
    assert notes.count("interleaved") == 2
    assert count(db, item) == before + 2


class _StubLedger:
    """Stands in for Ledger: `query` answers revisions in order, `export` counts its calls."""

    def __init__(self, module, item, revisions):
        self.module = module
        self.item = item
        self.revisions = list(revisions)
        self.exports = 0

    def query(self, _item):
        revision = self.revisions.pop(0)
        row = {"item_id": self.item, "revision": revision, "status": "open"}
        return self.module.Reply(rc=0, ok=True, data={"items": [row]}, code=None, message=None, parsed=True)

    def export(self, _item):
        self.exports += 1
        return self.module.Reply(rc=0, ok=True, data={"events": []}, code=None, message=None, parsed=True)


def test_read_stale_on_both_tries_exits_4():
    module = load_module()
    lg = _StubLedger(module, "ROW1", [1, 2, 3, 4])
    with pytest.raises(module.Refusal) as caught:
        module.read(lg, "ROW1")
    assert caught.value.code == 4
    assert caught.value.line().split(" ")[0] == "row_item_stale_revision"
    assert caught.value.line() == "row_item_stale_revision ROW1"
    assert lg.exports == 2 and lg.revisions == []


def test_read_stale_once_then_agrees_succeeds():
    module = load_module()
    lg = _StubLedger(module, "ROW1", [1, 2, 5, 5])
    projection = module.read(lg, "ROW1")
    assert projection.item == "ROW1"
    assert lg.exports == 2 and lg.revisions == []


def test_conflict_from_other_attribution_reconciles(tmp_path, db, item):
    hook = hook_file(tmp_path, ledger_cmd(db, "note", "--idempotency-key", f"row-item:note:{item}:k1",
                                          item, "mine", harness="other-harness"))
    proc = run_row_item(tmp_path, db, "note", item, "--key", "k1", "mine", hook=hook)
    ok(proc)
    assert [e.payload["text"] for e in kinds(db, item, "item.note")].count("mine") == 1


def test_no_write_outside_db(tmp_path, db, item):
    ambient = tmp_path / "ambient.db"
    mint(tmp_path, ambient, item)
    ledger(tmp_path, ambient, "state", "--status=blocked", "--blocked-by=ASK-1", item)
    before = [(e.id, e.hash) for e in all_events(ambient)]
    calls = [
        ["ensure", item, "--title", "t", "--source", f"rows/z.md#{item}"],
        ["claim", item, "--seat", "seat-a"],
        ["renew", item, "--seat", "seat-a", "--ttl", "3600"],
        ["release", item, "--from", "seat-a", "--to", "seat-b"],
        ["link-pr", item, URL],
        ["link-branch", item, "feat/x"],
        ["link-session", item, SESSION],
        ["note", item, "--key", "k", "text"],
        ["block", item, "--by", "ASK-1"],
        ["unblock", item, "--by", "ASK-1"],
        ["close", item, "--why", "done"],
    ]
    for args in calls:
        ok(run_row_item(tmp_path, db, *args, ledger_db=ambient))
    assert [(e.id, e.hash) for e in all_events(ambient)] == before


def test_output_is_status_line_then_footer(tmp_path, db, item):
    proc = run_row_item(tmp_path, db, "note", item, "--key", "k", "hello")
    ok(proc)
    footer = ledger(tmp_path, db, "card", item)["data"]["footer"]
    lines = proc.stdout.splitlines()
    assert len(lines) == 2, proc.stdout
    assert lines[0].startswith(f"row-item note {item}: written=1 revision=")
    assert lines[1] == footer
    assert proc.stderr == ""


def test_resolution_prefers_rm(tmp_path, db):
    mint(tmp_path, db, "rm-X", source="legacy/a.md:1")
    mint(tmp_path, db, "X", source="other/a.md:1")
    calls = [
        ["ensure", "X", "--title", "t", "--source", "rows/x.md#X"],
        ["claim", "X", "--seat", "seat-a"],
        ["renew", "X", "--seat", "seat-a", "--ttl", "3600"],
        ["release", "X", "--from", "seat-a", "--to", "seat-b"],
        ["link-pr", "X", URL],
        ["link-branch", "X", "feat/x"],
        ["link-session", "X", SESSION],
        ["note", "X", "--key", "k", "text"],
        ["block", "X", "--by", "ASK-1"],
        ["unblock", "X", "--by", "ASK-1"],
        ["close", "X", "--why", "done"],
    ]
    for args in calls:
        proc = run_row_item(tmp_path, db, *args)
        ok(proc)
        assert proc.stdout.splitlines()[0].startswith(f"row-item {args[0]} rm-X:")
    assert count(db, "X") == 1
    assert status(tmp_path, db, "rm-X")["status"] == "closed"


def test_read_failed_refused(tmp_path, db):
    db.write_bytes(b"this is not a sqlite database" * 20)
    before = db.read_bytes()
    proc = run_row_item(tmp_path, db, "note", "ROW1", "--key", "k", "text")
    refused(proc, 2, "row_item_read_failed")
    proc = run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "t", "--source", "rows/s.md#ROW1")
    refused(proc, 2, "row_item_read_failed")
    assert db.read_bytes() == before


def test_ledger_failed_refused(tmp_path, db, item):
    hook = hook_file(tmp_path, f"chmod 444 {shlex.quote(str(db))}")
    before = count(db)
    try:
        proc = run_row_item(tmp_path, db, "note", item, "--key", "k", "text", hook=hook)
    finally:
        db.chmod(0o644)
    refused(proc, 2, "row_item_ledger_failed")
    # the store's code for a read-only database file (observed: unusable)
    assert proc.stderr.split()[1] == "unusable", proc.stderr
    assert count(db) == before


def test_not_found_refused(tmp_path, db, item):
    before = count(db)
    proc = run_row_item(tmp_path, db, "claim", "NOPE", "--seat", "seat-a")
    refused(proc, 1, "row_item_not_found")
    assert proc.stderr.split() == ["row_item_not_found", "NOPE"]
    assert count(db) == before
    assert "NOPE" not in item_ids(db)


@pytest.mark.parametrize(
    "args",
    [
        ["claim", "ROW1", "--seat", "seat-a"],
        ["note", "ROW1", "--key", "k", "t"],
        ["close", "ROW1", "--why", "w"],
        ["unblock", "ROW1", "--by", "ASK-1"],
        ["decisions", "ROW1", "--value", SESSION_VALUE],
    ],
)
def test_missing_db_is_not_found_except_ensure(tmp_path, db, args):
    proc = run_row_item(tmp_path, db, *args)
    refused(proc, 1, "row_item_not_found")
    assert not db.exists()


def test_hook_failure_aborts(tmp_path, db, item):
    hook = hook_file(tmp_path, "exit 7")
    before = count(db)
    refused(run_row_item(tmp_path, db, "note", item, "--key", "k", "t", hook=hook), 2, "row_item_test_hook_failed")
    assert count(db) == before


# --- every verb is safe to repeat ---------------------------------------------------------


REPEATS = {
    "ensure": ([], ["ensure", "ROW1", "--title", "Row one", "--source", "rows/a.md#ROW1"]),
    "claim": ([], ["claim", "ROW1", "--seat", "seat-a"]),
    "renew": ([["claim", "ROW1", "--seat", "seat-a", "--ttl", "301"]], ["renew", "ROW1", "--seat", "seat-a"]),
    "release": ([["claim", "ROW1", "--seat", "seat-a"]], ["release", "ROW1", "--from", "seat-a", "--to", "seat-b"]),
    "link-pr": ([], ["link-pr", "ROW1", URL]),
    "link-branch": ([], ["link-branch", "ROW1", "feat/x"]),
    "link-session": ([], ["link-session", "ROW1", SESSION]),
    "note": ([], ["note", "ROW1", "--key", "k", "hello"]),
    "decisions": ([], ["decisions", "ROW1", "--value", SESSION_VALUE]),
    "close": ([], ["close", "ROW1", "--pr", URL, "--why", "merged"]),
    "block": ([], ["block", "ROW1", "--by", "ASK-1"]),
    "unblock": ([["block", "ROW1", "--by", "ASK-1"]], ["unblock", "ROW1", "--by", "ASK-1"]),
    "builder": (
        [],
        ["builder", "ROW1", "--round", "1", "--built-by", "claude-opus-5-5", "--harness-label", "claude"],
    ),
    "decisions-none": ([], ["decisions-none", "ROW1"]),
}


@pytest.mark.parametrize("verb", sorted(REPEATS))
def test_repeat_writes_nothing(tmp_path, db, item, verb):
    setup, args = REPEATS[verb]
    for pre in setup:
        ok(run_row_item(tmp_path, db, *pre))
    ok(run_row_item(tmp_path, db, *args))
    before = count(db)
    proc = run_row_item(tmp_path, db, *args)
    ok(proc)
    assert count(db) == before
    assert "no-op" in proc.stdout.splitlines()[0]


def test_helper_spells_attribution_only_inline():
    text = MODULE.read_text(encoding="utf-8")
    assert "os.environ[\"LEDGER_HARNESS\"]" not in text and "putenv" not in text
    for name in ('"claim"', '"state"', '"note"', '"link"'):
        assert f"self.call([{name}" not in text


# --- --check: decide and report, write nothing -------------------------------------------


def fingerprint(db: Path) -> dict[str, str]:
    """sha256 of the database file and of each SQLite side file beside it, read as bytes."""
    found = {}
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db) + suffix)
        if path.exists():
            found[suffix or "-db"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def prime_side_files(db: Path) -> None:
    """A read-only open leaves SQLite's -wal and -shm beside a WAL database. Make them
    exist first, so a before/after fingerprint covers all three files."""
    all_events(db)
    assert set(fingerprint(db)) == {"-db", "-wal", "-shm"}


def seat_claims(seat: str, ttl: str = "43200"):
    def setup(tmp_path, db):
        ok(run_row_item(tmp_path, db, "claim", "ROW1", "--seat", seat, "--ttl", ttl))

    return setup


def seat_claim_expired(seat: str):
    def setup(tmp_path, db):
        claim_expiring_in(db, "ROW1", seat, -60)

    return setup


def loop_held(tmp_path, db):
    manage(db, "ROW1")
    ledger(tmp_path, db, "state", "--status=claimed", "--claim=seat-a", "ROW1")


def set_state(status: str):
    def setup(tmp_path, db):
        extra = ["--blocked-by=ASK-1"] if status == "blocked" else []
        ledger(tmp_path, db, "state", f"--status={status}", *extra, "ROW1")

    return setup


def ensure_kid_with_parent(tmp_path, db):
    ok(run_row_item(tmp_path, db, "ensure", "ROW2", "--title", "kid", "--source", "rows/k.md#ROW2", "--parent", "ROW1"))


def decided(value: str):
    def setup(tmp_path, db):
        ok(run_row_item(tmp_path, db, "decisions", "ROW1", "--value", value))

    return setup


ENSURE_ROW1 = ["ensure", "ROW1", "--title", "Row one", "--source", "rows/a.md#ROW1"]
DECIDE_ROW1 = ["decisions", "ROW1", "--value", SESSION_VALUE]
CLAIM_A = ["claim", "ROW1", "--seat", "seat-a"]
# (setup, argv, exit code, stderr, stdout) for each decision `--check` reaches. The fixture
# item ROW1 is open and unclaimed; stdout is the one status line.
CHECK_CASES = [
    pytest.param(None, CLAIM_A, 0, "", "row-item claim ROW1: check would-write=1", id="claim-writes"),
    pytest.param(
        seat_claims("seat-a"), CLAIM_A, 0, "", "row-item claim ROW1: check no-op", id="claim-own-fresh-lease-noop"
    ),
    pytest.param(
        seat_claims("seat-b"), CLAIM_A, 3, "row_item_held seat-b\n", "", id="claim-held"
    ),
    pytest.param(
        seat_claim_expired("seat-b"), CLAIM_A, 0, "", "row-item claim ROW1: check would-write=1",
        id="claim-expired-other-takeover",
    ),
    pytest.param(
        loop_held, CLAIM_A, 0, "row_item_loop_held ROW1\n", "row-item claim ROW1: check no-op", id="claim-loop-held"
    ),
    pytest.param(
        loop_held, ["claim", "ROW1", "--seat", "seat-b"], 3, "row_item_held seat-a\n", "", id="claim-loop-other-seat-held"
    ),
    pytest.param(
        set_state("blocked"), CLAIM_A, 3, "row_item_not_claimable blocked\n", "", id="claim-blocked"
    ),
    pytest.param(
        set_state("closed"), CLAIM_A, 3, "row_item_not_claimable closed\n", "", id="claim-closed"
    ),
    pytest.param(None, ["claim", "NOPE", "--seat", "seat-a"], 1, "row_item_not_found NOPE\n", "", id="claim-not-found"),
    pytest.param(None, ENSURE_ROW1, 0, "", "row-item ensure ROW1: check no-op", id="ensure-noop"),
    pytest.param(
        None,
        ["ensure", "ROW1", "--title", "Row one", "--source", "rows/b.md#ROW1"],
        0,
        "",
        "row-item ensure ROW1: check would-write=1",
        id="ensure-new-locator",
    ),
    pytest.param(
        None,
        ["ensure", "ROW2", "--title", "two", "--source", "rows/two.md#ROW2"],
        0,
        "",
        "row-item ensure ROW2: check would-write=2",
        id="ensure-mints",
    ),
    pytest.param(
        None,
        ["ensure", "ROW2", "--title", "two", "--source", "rows/two.md#ROW2", "--parent", "ROW1"],
        0,
        "",
        "row-item ensure ROW2: check would-write=4",
        id="ensure-mints-under-parent",
    ),
    pytest.param(
        ensure_kid_with_parent,
        ["ensure", "ROW2", "--title", "kid", "--source", "rows/k.md#ROW2", "--parent", "ROW1"],
        0,
        "",
        "row-item ensure ROW2: check no-op",
        id="ensure-under-parent-noop",
    ),
    pytest.param(
        None,
        ["ensure", "ROW2", "--title", "two", "--source", "rows/two.md#ROW2", "--parent", "NOPE"],
        3,
        "row_item_parent_missing NOPE\n",
        "",
        id="ensure-parent-missing",
    ),
    pytest.param(
        None,
        ["ensure", "ROW2", "--title", "two", "--source", "rows/two.md#ROW2", "--initiative", "NOPE"],
        3,
        "row_item_parent_missing NOPE\n",
        "",
        id="ensure-initiative-missing",
    ),
    pytest.param(None, DECIDE_ROW1, 0, "", "row-item decisions ROW1: check would-write=1", id="decisions-writes"),
    pytest.param(
        decided(SESSION_VALUE), DECIDE_ROW1, 0, "", "row-item decisions ROW1: check no-op", id="decisions-same-noop"
    ),
    pytest.param(
        decided(ORCH_2000),
        ["decisions", "ROW1", "--value", ORCH_2026],
        0,
        "",
        "row-item decisions ROW1: check no-op",
        id="decisions-attested-other-date-noop",
    ),
    pytest.param(
        decided(SESSION_OTHER), DECIDE_ROW1, 3, "row_item_decisions_terminal ROW1\n", "", id="decisions-terminal"
    ),
    pytest.param(
        None,
        ["decisions", "NOPE", "--value", SESSION_VALUE],
        1,
        "row_item_not_found NOPE\n",
        "",
        id="decisions-not-found",
    ),
]


@pytest.mark.parametrize("setup,args,rc,err,out", CHECK_CASES)
def test_check_writes_nothing(tmp_path, db, item, setup, args, rc, err, out):
    if setup:
        setup(tmp_path, db)
    prime_side_files(db)
    events = count(db)
    before = fingerprint(db)
    proc = run_row_item(tmp_path, db, *args, "--check")
    assert fingerprint(db) == before  # the database, its -wal and its -shm: byte for byte
    assert count(db) == events
    assert proc.returncode == rc, proc.stdout + proc.stderr
    assert proc.stderr == err
    assert proc.stdout == (out + "\n" if out else "")


@pytest.mark.parametrize("setup,args,rc,err,out", CHECK_CASES)
def test_check_decides_like_the_real_verb(tmp_path, db, item, setup, args, rc, err, out):
    if setup:
        setup(tmp_path, db)
    check = run_row_item(tmp_path, db, *args, "--check")
    real = run_row_item(tmp_path, db, *args)
    assert check.returncode == real.returncode == rc, check.stderr + real.stderr
    assert check.stderr == real.stderr == err
    if rc != 0:
        assert check.stdout == real.stdout == ""
        return
    check_head, check_status = check.stdout.splitlines()[0].split(": ", 1)
    real_head, real_status = real.stdout.splitlines()[0].split(": ", 1)
    assert check_head == real_head
    if check_status == "check no-op":
        assert real_status.startswith(("no-op ", "finding "))
    else:
        written = check_status.removeprefix("check would-write=")
        assert real_status.startswith(f"written={written} "), (check_status, real_status)


@pytest.mark.parametrize(
    "args,rc,err,out",
    [
        (["claim", "ROW1", "--seat", "seat-a"], 1, "row_item_not_found ROW1\n", ""),
        (["ensure", "ROW1", "--title", "t", "--source", "rows/a.md#ROW1"], 0, "", "row-item ensure ROW1: check would-write=2"),
        (["ensure", "ROW1", "--title", "t", "--source", "rows/r.md#ROW1", "--parent", "P"], 3, "row_item_parent_missing P\n", ""),
        (["ensure", "ROW1", "--title", "t", "--source", "rows/r.md#ROW1", "--initiative", "I"], 3, "row_item_parent_missing I\n", ""),
    ],
    ids=["claim", "ensure-would-mint", "ensure-parent", "ensure-initiative"],
)
def test_check_never_creates_the_database(tmp_path, db, args, rc, err, out):
    proc = run_row_item(tmp_path, db, *args, "--check")
    assert proc.returncode == rc, proc.stdout + proc.stderr
    assert proc.stderr == err
    assert proc.stdout == (out + "\n" if out else "")
    assert fingerprint(db) == {}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["home"]  # no database, no side file, no directory


def test_check_leaves_the_database_bytes_and_at_most_empty_side_files(tmp_path, db, item):
    before = fingerprint(db)
    assert list(before) == ["-db"]
    ok(run_row_item(tmp_path, db, *CLAIM_A, "--check"))
    after = fingerprint(db)
    assert after["-db"] == before["-db"]
    assert set(after) <= {"-db", "-wal", "-shm"}
    wal = Path(str(db) + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0  # SQLite's own coordination files, no ledger bytes


@pytest.mark.parametrize(
    "args,name,detail",
    [
        (["renew", "ROW1", "--seat", "seat-a", "--check"], "row_item_usage", "renew takes no option --check"),
        (["release", "ROW1", "--from", "a", "--to", "b", "--check"], "row_item_usage", "release takes no option --check"),
        (["link-pr", "ROW1", URL, "--check"], "row_item_usage", "link-pr takes no option --check"),
        (["link-branch", "ROW1", "feat/x", "--check"], "row_item_usage", "link-branch takes no option --check"),
        (["link-session", "ROW1", SESSION, "--check"], "row_item_usage", "link-session takes no option --check"),
        (["note", "ROW1", "--key", "k", "t", "--check"], "row_item_usage", "note takes no option --check"),
        (["close", "ROW1", "--why", "w", "--check"], "row_item_usage", "close takes no option --check"),
        (["block", "ROW1", "--by", "ASK-1", "--check"], "row_item_usage", "block takes no option --check"),
        (["claim", "ROW1", "--seat", "seat-a", "--check=1"], "row_item_usage", "--check takes no value"),
        (["claim", "ROW1", "--seat", "seat-a", "--check="], "row_item_usage", "--check takes no value"),
        (["ensure", "ROW1", "--title", "t", "--source", "rows/s.md#ROW1", "--check=true"], "row_item_usage", "--check takes no value"),
        (["claim", "ROW1", "--seat", "seat-a", "--check", "--check"], "row_item_usage", "--check given twice"),
        (["ensure", "ROW1", "--title", "t", "--source", "rows/s.md#ROW1", "--check", "--check"], "row_item_usage", "--check given twice"),
        # near misses: other case, one dash, a value taken by --seat
        (["claim", "ROW1", "--seat", "seat-a", "--Check"], "row_item_usage", "claim takes 1 positional"),
        (["claim", "ROW1", "--seat", "seat-a", "-check"], "row_item_usage", "claim takes 1 positional"),
        (["claim", "ROW1", "--seat", "--check"], "row_item_bad_label", "seat"),
    ],
)
def test_check_grammar_is_refused_by_name(tmp_path, db, args, name, detail):
    proc = run_row_item(tmp_path, db, *args)
    refused(proc, 2, name)
    assert detail in proc.stderr, proc.stderr
    assert fingerprint(db) == {}


@pytest.mark.parametrize("verb", ["claim", "ensure"])
def test_check_read_failure_is_refused_and_never_retried_writable(tmp_path, db, verb):
    db.write_bytes(b"this is not a sqlite database" * 20)
    before = db.read_bytes()
    args = CLAIM_A if verb == "claim" else ["ensure", "ROW1", "--title", "t", "--source", "rows/s.md#ROW1"]
    refused(run_row_item(tmp_path, db, *args, "--check"), 2, "row_item_read_failed")
    assert db.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["home", db.name]


@pytest.mark.parametrize("verb", ["claim", "ensure"])
def test_check_on_a_database_needing_migration_refuses_and_does_not_migrate(tmp_path, db, item, verb):
    conn = sqlite3.connect(db)
    try:
        conn.execute("DELETE FROM schema_version WHERE version = (SELECT MAX(version) FROM schema_version)")
        conn.commit()
    finally:
        conn.close()
    before = fingerprint(db)
    args = CLAIM_A if verb == "claim" else ENSURE_ROW1
    proc = run_row_item(tmp_path, db, *args, "--check")
    refused(proc, 2, "row_item_read_failed")
    assert "needs migrations" in proc.stderr, proc.stderr
    after = fingerprint(db)
    assert after["-db"] == before["-db"]  # the real verb would migrate; the check must not
    assert set(after) <= {"-db", "-wal", "-shm"}


def test_check_stops_before_the_send_point(tmp_path, db, item):
    marker = tmp_path / "hook.ran"
    hook = hook_file(tmp_path, f"touch {shlex.quote(str(marker))}\nexit 7")
    ok(run_row_item(tmp_path, db, *CLAIM_A, "--check", hook=hook))
    ok(run_row_item(tmp_path, db, "ensure", "ROW2", "--title", "t", "--source", "rows/s.md#ROW2", "--check", hook=hook))
    assert not marker.exists()
    # control: the same hook does run, and abort, the real verb
    refused(run_row_item(tmp_path, db, *CLAIM_A, hook=hook), 2, "row_item_test_hook_failed")
    assert marker.exists()


def test_check_names_the_legacy_item_it_resolved(tmp_path, db):
    mint(tmp_path, db, "rm-X", source="legacy/a.md:1")
    mint(tmp_path, db, "X", source="other/a.md:1")
    proc = run_row_item(tmp_path, db, "claim", "X", "--seat", "seat-a", "--check")
    ok(proc)
    assert proc.stdout == "row-item claim rm-X: check would-write=1\n"
    proc = run_row_item(tmp_path, db, "ensure", "X", "--title", "t", "--source", "rows/x.md#X", "--check")
    ok(proc)
    assert proc.stdout == "row-item ensure rm-X: check would-write=1\n"
    assert count(db, "X") == 1


def test_check_runner_is_the_ledger_cli_with_a_read_only_open(tmp_path, db, item):
    module = load_module()
    lg = module.ReadOnlyLedger(str(db), "test", "seat-a")
    env = base_env(tmp_path, db)
    env["LEDGER_HARNESS"] = "test"
    prime_side_files(db)
    before = fingerprint(db)
    # a read through the runner answers like the plain CLI
    argv = lg.command(["query", f"--item={item}"])
    proc = subprocess.run(argv, capture_output=True, text=True, env=env, check=False, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["data"]["items"][0]["item_id"] == item
    # a write verb run through it cannot open the database for writing
    argv = lg.command(["new", "--type=ticket", "--id=ZZ", "--title=t", "--source=row:ZZ"])
    proc = subprocess.run(argv, capture_output=True, text=True, env=env, check=False, timeout=120)
    assert proc.returncode != 0
    assert "opens the ledger read-only" in proc.stderr
    assert "ZZ" not in item_ids(db)
    assert fingerprint(db) == before


def test_a_same_named_package_earlier_on_the_path_is_not_imported(tmp_path, db):
    decoy = tmp_path / "decoy"
    package = decoy / "ledger_import"
    package.mkdir(parents=True)
    ran = tmp_path / "decoy.ran"
    (package / "__init__.py").write_text(f"open({str(ran)!r}, 'w').close()\n", encoding="utf-8")
    (package / "locator.py").write_text(
        "LABEL_RE = None\ndef parse_ensure_source(text):\n    raise SystemExit(99)\n", encoding="utf-8"
    )
    proc = run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "t", "--source", "rows/a.md#ROW1",
                        extra_env={"PYTHONPATH": str(decoy)})
    ok(proc)
    assert not ran.exists()  # the repository's ledger_import ran, not the decoy
    assert "ROW1" in item_ids(db)


def test_the_internal_lib_dir_goes_first_on_the_path_once(monkeypatch):
    monkeypatch.setattr(sys, "path", ["/nonexistent-first", *[p for p in sys.path if p != str(LIB)]])
    load_module()
    load_module()
    assert sys.path[0] == str(LIB)
    assert sys.path.count(str(LIB)) == 1


def test_check_runner_ignores_the_working_directory(tmp_path, db, item):
    plant = tmp_path / "plant"
    plant.mkdir()
    ran = tmp_path / "planted.ran"
    (plant / "json.py").write_text(f"open({str(ran)!r}, 'w').close()\nraise SystemExit(99)\n", encoding="utf-8")
    argv = ["bash", str(HELPER), *CLAIM_A, "--harness", "test", "--agent", "seat-a", "--db", str(db), "--check"]
    proc = subprocess.run(
        argv, capture_output=True, text=True, env=base_env(tmp_path, db), cwd=plant, check=False, timeout=300
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == "row-item claim ROW1: check would-write=1\n"
    assert not ran.exists()  # the runner reads no module from the caller's directory


@pytest.mark.parametrize(
    "args",
    [["new", "--type=ticket", "--id=ZZ", "--title=t"], ["append-many", "ROW1"], ["card", "ROW1"], ["note", "ROW1", "x"]],
)
def test_check_ledger_refuses_every_verb_but_the_two_reads(tmp_path, db, item, args):
    module = load_module()
    lg = module.ReadOnlyLedger(str(db), "test", "seat-a")
    with pytest.raises(RuntimeError, match="--check never runs ledger"):
        lg.call(args)


# --- file: a ticket is born in the ledger -------------------------------------------


BODY = (
    "Why: the loop files tickets where they are read.\n"
    "DESIGN-TIER: 1\n"
    "DESIGN-PASS: approved r1\n"
    "Collision group:\n"
    "scripts/row_item.py, scripts/row-item.sh\n"
    "Design hardening: scripts/row_item.py:12 — folded in abc1234\n"
    "Hardening in scope: LS1R-H1 (ledger-sync-2026-11-06.md:126)\n"
    "\ttab line, trailing spaces   \n"
    "non-ASCII: café — ✓\n"
)


def body_file(tmp_path: Path, text: str | bytes = BODY, name: str = "body.md") -> Path:
    path = tmp_path / name
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_bytes(text.encode("utf-8"))
    return path


def file_args(row_id: str, body: Path, *extra: str, title: str = "Row one", size: str = "M",
              merge_class: str = "MC-2") -> list[str]:
    return ["file", row_id, "--title", title, "--body-file", str(body), "--size", size,
            "--merge-class", merge_class, *extra]


def specs(db: Path, item: str) -> list:
    return kinds(db, item, "item.spec")


def nothing_written(db: Path, before: int, row_id: str = "ROW1") -> None:
    assert count(db) == before
    assert row_id not in item_ids(db) and f"rm-{row_id}" not in item_ids(db)


def test_file_twice_writes_one_item_and_one_spec_version(tmp_path, db):
    body = body_file(tmp_path)
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body))
    ok(proc)
    assert proc.stdout.splitlines()[0].startswith("row-item file ROW1: written=2 ")
    assert item_ids(db) == {"ROW1"}
    created = kinds(db, "ROW1", "item.created")
    assert created[0].payload == {"type": "ticket", "title": "Row one", "source": "row:ROW1"}
    assert kinds(db, "ROW1", "item.note") == []  # a row: source writes no also-at note
    [spec] = specs(db, "ROW1")
    assert spec.payload["version"] == 1
    assert (spec.payload["title"], spec.payload["size"], spec.payload["merge_class"]) == ("Row one", "M", "MC-2")
    assert spec.payload["source"] == "row:ROW1"
    assert "acceptance" not in spec.payload
    assert (spec.harness, spec.actor) == ("test", "seat-a")  # attribution set inline per call
    before = count(db)
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body))
    ok(proc)
    assert count(db) == before, "a repeat with equal input must append no event"
    assert proc.stdout.splitlines()[0].startswith("row-item file ROW1: no-op ")
    assert len(specs(db, "ROW1")) == 1


def test_file_with_an_edited_body_writes_version_2(tmp_path, db):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    before = count(db)
    edited = body_file(tmp_path, BODY + "One more line.\n", name="edited.md")
    proc = run_row_item(tmp_path, db, *file_args("ROW1", edited))
    ok(proc)
    assert proc.stdout.splitlines()[0].startswith("row-item file ROW1: written=1 ")
    assert count(db) == before + 1
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1, 2]
    assert specs(db, "ROW1")[-1].payload["body_md"] == BODY + "One more line.\n"
    assert item_ids(db) == {"ROW1"}


@pytest.mark.parametrize(
    ("kwargs", "extra"),
    [
        pytest.param({"title": "Row one, renamed"}, [], id="title"),
        pytest.param({"size": "L"}, [], id="size"),
        pytest.param({"merge_class": "MC-3"}, [], id="merge-class"),
        pytest.param({}, ["--acceptance", "the repeat writes nothing"], id="acceptance-added"),
    ],
)
def test_file_each_content_field_is_compared(tmp_path, db, kwargs, extra):
    body = body_file(tmp_path)
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body)))
    args = file_args("ROW1", body, *extra, **kwargs)
    ok(run_row_item(tmp_path, db, *args))
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1, 2]
    before = count(db)
    ok(run_row_item(tmp_path, db, *args))
    assert count(db) == before


def test_file_dropping_the_acceptance_writes_the_next_version(tmp_path, db):
    body = body_file(tmp_path)
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body, "--acceptance", "a")))
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body)))
    latest = specs(db, "ROW1")[-1].payload
    assert latest["version"] == 2 and "acceptance" not in latest


def test_file_equal_spec_from_another_source_writes_nothing(tmp_path, db):
    # The roadmap importer wrote this content under its own locator source: equal input is a no-op.
    mint(tmp_path, db, "ROW1", source="row:ROW1")
    ledger(tmp_path, db, "spec", "set", "--title=Row one", f"--body={BODY}", "--size=M", "--merge-class=MC-2",
           "--source=roadmaps/f.md#ROW1", "ROW1")
    before = count(db)
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path)))
    ok(proc)
    assert count(db) == before, "equal content under another source must write no second version"
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1]


@pytest.mark.parametrize("missing", ["--size", "--merge-class", "--title", "--body-file"])
def test_file_missing_field_is_refused_by_name_and_writes_nothing(tmp_path, db, missing):
    mint(tmp_path, db, "OTHER")
    before = count(db)
    args = file_args("ROW1", body_file(tmp_path))
    index = args.index(missing)
    del args[index:index + 2]
    proc = run_row_item(tmp_path, db, *args)
    refused(proc, 2, "row_item_usage")
    assert proc.stderr.strip() == f"row_item_usage -- file needs {missing}"
    nothing_written(db, before)


@pytest.mark.parametrize(
    ("option", "value", "field"),
    [
        ("size", "s", "size"),
        ("size", "XL", "size"),
        ("size", " M", "size"),
        ("size", "M ", "size"),
        ("size", "SM", "size"),
        ("size", "", "size"),
        ("merge_class", "MC-4", "merge-class"),
        ("merge_class", "mc-2", "merge-class"),
        ("merge_class", "MC-02", "merge-class"),
        ("merge_class", "MC2", "merge-class"),
        ("merge_class", "MC-2\n", "merge-class"),
        ("merge_class", "MC-2 ", "merge-class"),
        ("title", "", "title"),
        ("title", "two\nlines", "title"),
        ("title", "<title>", "title"),
    ],
)
def test_file_near_miss_values_are_refused_by_name_and_write_nothing(tmp_path, db, option, value, field):
    mint(tmp_path, db, "OTHER")
    before = count(db)
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path), **{option: value}))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.strip() == f"row_item_bad_label {field}"
    nothing_written(db, before)


@pytest.mark.parametrize("value", ["", "two\nlines", "<acceptance>"])
def test_file_bad_acceptance_is_refused_and_writes_nothing(tmp_path, db, value):
    mint(tmp_path, db, "OTHER")
    before = count(db)
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path), "--acceptance", value))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.strip() == "row_item_bad_label acceptance"
    nothing_written(db, before)


def test_file_takes_no_check_flag(tmp_path, db):
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path)), "--check")
    refused(proc, 2, "row_item_usage")
    assert not db.exists()


@pytest.mark.parametrize("row_id", ["rm-ROW1", "ROW1-r2fix", "-ROW1"])
def test_file_takes_the_ids_ensure_takes(tmp_path, db, row_id):
    proc = run_row_item(tmp_path, db, *file_args(row_id, body_file(tmp_path)))
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert not db.exists()


def test_file_missing_parent_is_refused_and_writes_nothing(tmp_path, db):
    mint(tmp_path, db, "OTHER")
    before = count(db)
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path), "--parent", "NOPE"))
    refused(proc, 3, "row_item_parent_missing")
    assert proc.stderr.strip() == "row_item_parent_missing NOPE"
    nothing_written(db, before)
    assert all(e.kind != "item.spec" for e in all_events(db))


def test_file_missing_parent_on_no_database_creates_nothing(tmp_path, db):
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path), "--parent", "NOPE"))
    refused(proc, 3, "row_item_parent_missing")
    assert not db.exists()


def test_file_missing_initiative_is_refused_and_writes_nothing(tmp_path, db):
    mint(tmp_path, db, "OTHER")
    before = count(db)
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path), "--initiative", "NOPE"))
    refused(proc, 3, "row_item_parent_missing")
    nothing_written(db, before)


def test_file_links_parent_and_initiative_once(tmp_path, db):
    for row in ("PAR", "INIT"):
        ok(run_row_item(tmp_path, db, *file_args(row, body_file(tmp_path), title=row)))
    args = file_args("KID", body_file(tmp_path), "--parent", "PAR", "--initiative", "INIT", title="kid")
    ok(run_row_item(tmp_path, db, *args))
    assert sorted(e.payload["target"] for e in kinds(db, "KID", "item.linked")) == ["INIT", "PAR"]
    assert [e.payload["text"] for e in kinds(db, "PAR", "item.note")] == ["sub-row KID at row:KID"]
    assert [s.payload["version"] for s in specs(db, "KID")] == [1]
    before = count(db)
    ok(run_row_item(tmp_path, db, *args))
    assert count(db) == before


def test_file_reuses_the_legacy_rm_item(tmp_path, db):
    mint(tmp_path, db, "rm-ROW1", source="roadmaps/legacy.md:12")
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path)))
    ok(proc)
    assert item_ids(db) == {"rm-ROW1"}
    assert proc.stdout.startswith("row-item file rm-ROW1: written=1 ")
    assert [s.payload["version"] for s in specs(db, "rm-ROW1")] == [1]


def test_file_body_round_trips_byte_exact(tmp_path, db):
    body = body_file(tmp_path)
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body)))
    [spec] = specs(db, "ROW1")
    stored = spec.payload["body_md"]
    assert stored.encode("utf-8") == body.read_bytes()
    for line in ("DESIGN-TIER: 1", "DESIGN-PASS: approved r1", "Collision group:",
                 "Design hardening: scripts/row_item.py:12 — folded in abc1234"):
        assert line in stored.splitlines()
    shown = ledger(tmp_path, db, "spec", "show", "ROW1")["data"]
    assert shown["body_md"].encode("utf-8") == body.read_bytes()


def test_file_body_symlink_is_refused(tmp_path, db):
    link = tmp_path / "link.md"
    link.symlink_to(body_file(tmp_path))
    proc = run_row_item(tmp_path, db, *file_args("ROW1", link))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.strip() == "row_item_bad_label body-file"
    assert not db.exists()


@pytest.mark.parametrize(
    "case",
    ["absent", "directory", "fifo", "empty", "whitespace", "nul", "not-utf8", "over-cap"],
)
def test_file_unusable_body_file_is_refused_and_writes_nothing(tmp_path, db, case):
    mint(tmp_path, db, "OTHER")
    before = count(db)
    path = tmp_path / "body.md"
    if case == "directory":
        path.mkdir()
    elif case == "fifo":
        os.mkfifo(path)
    elif case == "empty":
        path.write_bytes(b"")
    elif case == "whitespace":
        path.write_bytes(b"  \n\t\n")
    elif case == "nul":
        path.write_bytes(b"DESIGN-TIER: 1\n\x00\n")
    elif case == "not-utf8":
        path.write_bytes(b"DESIGN-TIER: 1\n\xff\xfe\n")
    elif case == "over-cap":
        path.write_bytes(b"a" * 100_001)
    proc = run_row_item(tmp_path, db, *file_args("ROW1", path))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.strip() == "row_item_bad_label body-file"
    nothing_written(db, before)


@pytest.mark.parametrize(
    ("field", "title", "body", "acceptance"),
    [
        pytest.param("body-file", "Row one", b"line one\r\nline two\n", None, id="body-crlf"),
        pytest.param("body-file", "Row one", b"a \x1b[2J b\n", None, id="body-esc"),
        pytest.param("body-file", "Row one", "a \u2028 b\n".encode(), None, id="body-u2028"),
        pytest.param("body-file", "Row one", "a \u202e b\n".encode(), None, id="body-bidi"),
        pytest.param("title", "Row\tone", b"body\n", None, id="title-tab"),
        pytest.param("title", "Row \x9b one", b"body\n", None, id="title-c1"),
        pytest.param("acceptance", "Row one", b"body\n", "done \x1b]52;c;x\x07", id="acceptance-osc"),
    ],
)
def test_file_spec_text_the_ledger_refuses_is_refused_before_any_write(
    tmp_path, db, field, title, body, acceptance
):
    # The ledger refuses item.spec text holding these code points, so file refuses
    # them by option name before it mints the item.
    mint(tmp_path, db, "OTHER")
    before = count(db)
    extra = ["--acceptance", acceptance] if acceptance is not None else []
    proc = run_row_item(
        tmp_path, db, *file_args("ROW1", body_file(tmp_path, body), *extra, title=title)
    )
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.strip() == f"row_item_bad_label {field}"
    nothing_written(db, before)


def test_file_body_at_the_cap_is_accepted(tmp_path, db):
    body = body_file(tmp_path, b"a" * 100_000)
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body)))
    assert len(specs(db, "ROW1")[0].payload["body_md"]) == 100_000


def test_file_after_a_stop_at_the_mint_finishes_on_rerun(tmp_path, db):
    # The first step of file alone (ensure with the row source) is a run stopped after the mint.
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "row:ROW1"))
    assert specs(db, "ROW1") == []
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    assert item_ids(db) == {"ROW1"}
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1]


def test_file_spec_write_failure_is_named_never_success_and_a_rerun_finishes(tmp_path, db):
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "row:ROW1"))
    side = [p for p in (db, Path(f"{db}-wal"), Path(f"{db}-shm")) if p.exists()]
    for path in side:
        path.chmod(0o444)
    try:
        proc = run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path)))
    finally:
        for path in (db, Path(f"{db}-wal"), Path(f"{db}-shm")):
            if path.exists():
                path.chmod(0o644)
    refused(proc, 2, "row_item_ledger_failed")
    assert proc.stdout == ""
    assert specs(db, "ROW1") == []
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1]


def test_file_two_processes_with_one_body_write_one_version(tmp_path, db):
    mint(tmp_path, db, "OTHER")
    hook = barrier_hook(tmp_path, tmp_path / "barrier")
    body = body_file(tmp_path)
    procs = [start_row_item(tmp_path, db, *file_args("ROW1", body), agent=agent, hook=hook)
             for agent in ("seat-a", "seat-b")]
    results = [p.communicate(timeout=120) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], results
    assert item_ids(db) == {"OTHER", "ROW1"}
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1]


@pytest.mark.parametrize("legacy", [False, True], ids=["row-item", "legacy-rm-item"])
def test_file_on_a_closed_item_is_refused_and_writes_nothing(tmp_path, db, legacy):
    # A follow-up filed under the id an older closed ticket holds: refused by name before
    # ensure runs, so no link, no parent note and no spec version is written.
    old = "rm-OLD1" if legacy else "OLD1"
    if legacy:
        mint(tmp_path, db, old, source="roadmaps/legacy.md:12")
    else:
        ok(run_row_item(tmp_path, db, *file_args("OLD1", body_file(tmp_path))))
    ok(run_row_item(tmp_path, db, "close", "OLD1", "--why", "done"))
    mint(tmp_path, db, "PAR")
    versions = [s.payload["version"] for s in specs(db, old)]
    before = count(db)
    follow_up = body_file(tmp_path, BODY + "A new follow-up.\n", name="follow-up.md")
    proc = run_row_item(tmp_path, db, *file_args("OLD1", follow_up, "--parent", "PAR", title="New follow-up"))
    refused(proc, 3, "row_item_closed")
    assert proc.stderr.strip() == f"row_item_closed {old}"
    assert proc.stdout == ""
    assert count(db) == before, "a refused file must append no event"
    assert [s.payload["version"] for s in specs(db, old)] == versions
    assert kinds(db, "PAR", "item.note") == []
    assert status(tmp_path, db, old)["status"] == "closed"


def test_file_fifo_holding_a_body_is_refused_as_not_a_regular_file(tmp_path, db):
    # The FIFO holds a whole body and has no live writer, so a read would return it:
    # only the regular-file check refuses it.
    mint(tmp_path, db, "OTHER")
    before = count(db)
    path = tmp_path / "body.md"
    os.mkfifo(path)
    reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        writer = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        try:
            assert os.write(writer, BODY.encode("utf-8")) == len(BODY.encode("utf-8"))
        finally:
            os.close(writer)
        proc = run_row_item(tmp_path, db, *file_args("ROW1", path))
    finally:
        os.close(reader)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr.strip() == "row_item_bad_label body-file"
    nothing_written(db, before)


def file_module(tmp_path: Path, monkeypatch):
    """The helper's module, loaded in this process with a scratch HOME and no ledger variables."""
    for name in [k for k in os.environ if k.startswith("LEDGER_")]:
        monkeypatch.delenv(name)
    monkeypatch.delenv("ROW_ITEM_TEST_HOOK", raising=False)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    return load_module()


def racer_class(module, before_send):
    """A ledger whose ``spec set`` first runs ``before_send(n)`` (n counts the sends from 1):
    another writer landing between ``file``'s read and its send. It records the revision each
    send carried (``None`` when the send carried none)."""

    class Racer(module.Ledger):
        sent: list = []

        def spec_set(self, item, content, source, *expect):
            Racer.sent.append(expect[0] if expect else None)
            before_send(len(Racer.sent))
            return super().spec_set(item, content, source, *expect)

    return Racer


def run_file_main(module, monkeypatch, capsys, tmp_path, db, racer, args):
    """``main`` of the loaded module with ``racer`` as its ledger: (exit code, stdout, stderr)."""
    _guard(db, tmp_path)
    monkeypatch.setattr(module, "Ledger", racer)
    code = module.main([*args, "--db", str(db), "--harness", "test", "--agent", "seat-b"])
    out, err = capsys.readouterr()
    return code, out, err


def import_spec(tmp_path: Path, db: Path, body: str = BODY) -> None:
    """What the roadmap importer writes for ROW1: ``set_spec`` under its own locator source."""
    ledger(tmp_path, db, "spec", "set", "--title=Row one", f"--body={body}", "--size=M",
           "--merge-class=MC-2", "--source=roadmaps/f.md#ROW1", "ROW1")


def seat_b_events(db: Path) -> list:
    return [e for e in all_events(db) if e.actor == "seat-b"]


def test_file_spec_set_replayed_after_its_own_write_landed_is_stale_then_re_read(tmp_path, db, monkeypatch):
    # The same body lands between this call's read and its spec set (a crash after the send,
    # or another file call). The send with the earlier revision is stale_revision, not
    # unchanged; the call re-reads, finds the spec equal and writes nothing.
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    module = file_module(tmp_path, monkeypatch)

    class OtherWriterFirst(module.Ledger):
        replies: list = []

        def spec_set(self, item, content, source, *expect):
            if not OtherWriterFirst.replies:
                other = super().spec_set(item, content, source, *expect)
                assert other.ok and other.data["unchanged"] is False, other
            reply = super().spec_set(item, content, source, *expect)
            OtherWriterFirst.replies.append(reply)
            return reply

    edited = body_file(tmp_path, BODY + "One more line.\n", name="edited.md")
    _guard(db, tmp_path)
    argv = [*file_args("ROW1", edited), "--db", str(db), "--harness", "test", "--agent", "seat-b"]
    call = module.validate(*module.parse_args(argv))
    outcome = module.run_file(OtherWriterFirst(call.db, call.harness, call.agent), call)
    [replayed] = OtherWriterFirst.replies
    assert (replayed.rc, replayed.code) == (5, "stale_revision"), replayed
    assert outcome.written == 0
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1, 2]
    assert outcome.rev == specs(db, "ROW1")[-1].id
    assert outcome.rev == status(tmp_path, db, "ROW1")["revision"]


def test_file_uncontended_sends_the_revision_it_read_and_a_repeat_sends_nothing(
    tmp_path, db, monkeypatch, capsys
):
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "row:ROW1"))
    read_rev = status(tmp_path, db, "ROW1")["revision"]
    module = file_module(tmp_path, monkeypatch)
    args = file_args("ROW1", body_file(tmp_path))
    racer = racer_class(module, lambda _n: None)
    code, out, err = run_file_main(module, monkeypatch, capsys, tmp_path, db, racer, args)
    assert code == 0, err
    assert out.startswith("row-item file ROW1: written=1 ")
    assert racer.sent == [read_rev]
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1]
    before = count(db)
    again = racer_class(module, lambda _n: None)
    code, out, err = run_file_main(module, monkeypatch, capsys, tmp_path, db, again, args)
    assert code == 0, err
    assert out.startswith("row-item file ROW1: no-op ")
    assert again.sent == []
    assert count(db) == before


def test_file_import_landing_between_read_and_spec_set_writes_no_second_version(
    tmp_path, db, monkeypatch, capsys
):
    # The cross-source import race: the importer sets the same content under its own source
    # after file compared. Without the revision, file's send would write a second version with
    # identical content and the row: source.
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "row:ROW1"))
    module = file_module(tmp_path, monkeypatch)

    def importer(n):
        if n == 1:
            import_spec(tmp_path, db)

    racer = racer_class(module, importer)
    code, out, err = run_file_main(
        module, monkeypatch, capsys, tmp_path, db, racer, file_args("ROW1", body_file(tmp_path))
    )
    assert code == 0, err
    assert out.startswith("row-item file ROW1: no-op ")
    [spec] = specs(db, "ROW1")
    assert (spec.payload["source"], spec.payload["body_md"]) == ("roadmaps/f.md#ROW1", BODY)
    assert seat_b_events(db) == []
    assert len(racer.sent) == 1, "the fresh read found the spec equal: no second send"


def test_file_close_landing_after_the_preflight_read_is_refused_by_the_spec_read(
    tmp_path, db, monkeypatch, capsys
):
    # The close lands after file's preflight read and its ensure, before the read the spec
    # decision uses: that read's closed status refuses before any send.
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    module = file_module(tmp_path, monkeypatch)
    real_ensure = module.run_ensure
    marks: dict[str, int] = {}

    def ensure_then_close(lg, call):
        outcome = real_ensure(lg, call)
        closed = run_row_item(tmp_path, db, "close", "ROW1", "--why", "done")
        marks["close_rc"] = closed.returncode
        marks["after_close"] = count(db, "ROW1")
        return outcome

    monkeypatch.setattr(module, "run_ensure", ensure_then_close)
    racer = racer_class(module, lambda _n: None)
    edited = body_file(tmp_path, BODY + "One more line.\n", name="edited.md")
    code, out, err = run_file_main(module, monkeypatch, capsys, tmp_path, db, racer, file_args("ROW1", edited))
    assert marks["close_rc"] == 0
    assert (code, err.strip(), out) == (3, "row_item_closed ROW1", "")
    assert racer.sent == []
    assert count(db, "ROW1") == marks["after_close"], "no event may follow the close"
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1]
    assert status(tmp_path, db, "ROW1")["status"] == "closed"


def test_file_close_landing_between_read_and_spec_set_is_refused_and_writes_nothing(
    tmp_path, db, monkeypatch, capsys
):
    # The close lands after the spec read, before the send: the send is stale, and the fresh
    # read's closed status refuses. Nothing is appended to the closed item.
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    module = file_module(tmp_path, monkeypatch)
    marks: dict[str, int] = {}

    def closer(n):
        if n == 1:
            closed = run_row_item(tmp_path, db, "close", "ROW1", "--why", "done")
            marks["close_rc"] = closed.returncode
            marks["after_close"] = count(db, "ROW1")

    racer = racer_class(module, closer)
    edited = body_file(tmp_path, BODY + "One more line.\n", name="edited.md")
    code, out, err = run_file_main(module, monkeypatch, capsys, tmp_path, db, racer, file_args("ROW1", edited))
    assert marks["close_rc"] == 0
    assert (code, err.strip(), out) == (3, "row_item_closed ROW1", "")
    assert len(racer.sent) == 1
    assert count(db, "ROW1") == marks["after_close"], "no event may follow the close"
    assert [s.payload["version"] for s in specs(db, "ROW1")] == [1]
    assert status(tmp_path, db, "ROW1")["status"] == "closed"


def test_file_stale_once_re_reads_and_sends_the_fresh_revision(tmp_path, db, monkeypatch, capsys):
    # Another spec version lands after file's read: the first send is stale, the retry re-reads
    # and sends the new revision (never the old one), and writes the next version.
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    module = file_module(tmp_path, monkeypatch)

    def other(n):
        if n == 1:
            import_spec(tmp_path, db, BODY + "Imported line.\n")

    racer = racer_class(module, other)
    edited = body_file(tmp_path, BODY + "One more line.\n", name="edited.md")
    code, out, err = run_file_main(module, monkeypatch, capsys, tmp_path, db, racer, file_args("ROW1", edited))
    assert code == 0, err
    assert out.startswith("row-item file ROW1: written=1 ")
    versions = specs(db, "ROW1")
    assert [s.payload["version"] for s in versions] == [1, 2, 3]
    assert (versions[2].payload["source"], versions[2].payload["body_md"]) == (
        "row:ROW1", BODY + "One more line.\n",
    )
    assert len(racer.sent) == 2
    assert racer.sent[1] == versions[1].id, "the retry sends the revision it re-read"
    assert racer.sent[0] is not None and racer.sent[0] < racer.sent[1]


def test_file_stale_twice_refuses_exit_4_and_writes_nothing(tmp_path, db, monkeypatch, capsys):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    module = file_module(tmp_path, monkeypatch)

    def other(n):
        import_spec(tmp_path, db, BODY + f"Imported line {n}.\n")

    racer = racer_class(module, other)
    edited = body_file(tmp_path, BODY + "One more line.\n", name="edited.md")
    code, out, err = run_file_main(module, monkeypatch, capsys, tmp_path, db, racer, file_args("ROW1", edited))
    assert code == 4, out + err
    assert out == ""
    [line] = err.splitlines()
    assert line.split(" ")[:2] == ["row_item_stale_revision", "ROW1"], err
    versions = specs(db, "ROW1")
    assert [s.payload["source"] for s in versions] == ["row:ROW1", "roadmaps/f.md#ROW1", "roadmaps/f.md#ROW1"]
    assert seat_b_events(db) == []
    assert len(racer.sent) == 2
    assert racer.sent[1] == versions[1].id, "the retry sends the revision it re-read"


# --- row-lines: the row-lines file from the item's current spec ---------------------


def row_lines_args(row_id: str, out: Path) -> list[str]:
    return ["row-lines", row_id, "--out", str(out)]


def render_dir(tmp_path: Path) -> Path:
    """A directory for ``--out`` beside the ledger's (row-lines refuses the ledger's own)."""
    path = tmp_path / "render"
    path.mkdir(exist_ok=True)
    return path


def listing(directory: Path) -> dict[str, str]:
    """Each entry by name: a regular file's sha256, a symlink's target, else ``dir``."""
    found = {}
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink():
            found[entry.name] = "-> " + os.readlink(entry)
        elif entry.is_file():
            found[entry.name] = hashlib.sha256(entry.read_bytes()).hexdigest()
        else:
            found[entry.name] = "dir"
    return found


def rendered(proc, out: Path) -> str:
    ok(proc)
    return out.read_bytes().decode("utf-8")


def test_row_lines_renders_the_spec_in_its_grammar_byte_for_byte(tmp_path, db):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path), "--acceptance", "the dispatch reads it")))
    before = fingerprint(db)
    out = render_dir(tmp_path) / "rows.md"
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", out))
    assert rendered(proc, out) == (
        "Ledger item ROW1 spec version 1\n\nRow one\n\nSize: M\nMerge class: MC-2\n\n"
        + BODY
        + "\nAcceptance: the dispatch reads it\n"
    )
    assert proc.stdout == "row-item row-lines ROW1: spec version 1\n"
    assert proc.stderr == ""
    assert fingerprint(db)["-db"] == before["-db"], "row-lines is a read: it writes nothing to the ledger"


def test_row_lines_without_acceptance_and_a_body_with_no_final_newline(tmp_path, db):
    body = body_file(tmp_path, "Only line, no newline at the end")
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body, size="S", merge_class="MC-0")))
    out = render_dir(tmp_path) / "rows.md"
    assert rendered(run_row_item(tmp_path, db, *row_lines_args("ROW1", out)), out) == (
        "Ledger item ROW1 spec version 1\n\nRow one\n\nSize: S\nMerge class: MC-0\n\n"
        "Only line, no newline at the end\n"
    )


def test_row_lines_renders_the_current_spec_version_not_the_first(tmp_path, db):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    edited = body_file(tmp_path, BODY + "Round two line.\n", name="edited.md")
    ok(run_row_item(tmp_path, db, *file_args("ROW1", edited, size="L")))
    out = render_dir(tmp_path) / "rows.md"
    text = rendered(run_row_item(tmp_path, db, *row_lines_args("ROW1", out)), out)
    assert text.splitlines()[0] == "Ledger item ROW1 spec version 2"
    assert "Size: L\n" in text and text.endswith("Round two line.\n")


def test_row_lines_names_the_legacy_item_it_resolved(tmp_path, db):
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "Row one", "--source", "rows/a.md#ROW1"))
    mint(tmp_path, db, "rm-ROW1")
    ledger(tmp_path, db, "spec", "set", "--title=Legacy", "--body=legacy body\n", "--size=M",
           "--merge-class=MC-1", "--source=roadmaps/f.md#ROW1", "rm-ROW1")
    out = render_dir(tmp_path) / "rows.md"
    text = rendered(run_row_item(tmp_path, db, *row_lines_args("ROW1", out)), out)
    assert text.splitlines()[:3] == ["Ledger item rm-ROW1 spec version 1", "", "Legacy"]


def test_row_lines_on_an_item_with_no_spec_is_refused_by_name_and_writes_no_file(tmp_path, db, item):
    before = fingerprint(db)
    out = render_dir(tmp_path) / "rows.md"
    proc = run_row_item(tmp_path, db, *row_lines_args(item, out))
    refused(proc, 3, "row_item_no_spec")
    assert proc.stderr == "row_item_no_spec ROW1\n"
    assert proc.stdout == ""
    assert not out.exists()
    assert fingerprint(db)["-db"] == before["-db"]


def test_row_lines_on_an_absent_item_or_database_is_not_found_and_creates_nothing(tmp_path, db, item):
    out = render_dir(tmp_path) / "rows.md"
    proc = run_row_item(tmp_path, db, *row_lines_args("NOPE", out))
    refused(proc, 1, "row_item_not_found")
    absent = tmp_path / "absent.db"
    proc = run_row_item(tmp_path, absent, *row_lines_args("ROW1", out))
    refused(proc, 1, "row_item_not_found")
    assert not absent.exists(), "row-lines opens read-only and never creates a database"
    assert not out.exists()


def test_row_lines_on_an_unreadable_ledger_is_read_failed(tmp_path, db):
    db.write_bytes(b"this is not a sqlite database" * 20)
    out = render_dir(tmp_path) / "rows.md"
    refused(run_row_item(tmp_path, db, *row_lines_args("ROW1", out)), 2, "row_item_read_failed")
    assert not out.exists()


@pytest.mark.parametrize(
    ("spec_args", "field"),
    [
        pytest.param(["--size=M"], "merge_class", id="no-merge-class"),
        pytest.param(["--merge-class=MC-2"], "size", id="no-size"),
    ],
)
def test_row_lines_on_a_spec_missing_a_rendered_field_is_refused_by_name(tmp_path, db, item, spec_args, field):
    ledger(tmp_path, db, "spec", "set", "--title=Row one", "--body=body\n", *spec_args,
           "--source=roadmaps/f.md#ROW1", item)
    out = render_dir(tmp_path) / "rows.md"
    proc = run_row_item(tmp_path, db, *row_lines_args(item, out))
    refused(proc, 3, "row_item_spec_unreadable")
    assert proc.stderr == f"row_item_spec_unreadable ROW1 {field}\n"
    assert not out.exists()


def spec_projection(module, payload: dict):
    events = [export_event(1, "item.created", {"type": "ticket"}, "k1"),
              export_event(2, "item.spec", payload, "k2")]
    row = {"item_id": "ROW1", "revision": 2, "status": "open"}
    return module.project("ROW1", row, events, datetime.now(UTC))


GOOD_SPEC = {"version": 1, "title": "Row one", "body_md": "body\n", "size": "M", "merge_class": "MC-4"}


@pytest.mark.parametrize(
    ("change", "field"),
    [
        pytest.param({"version": 0}, "version", id="version-0"),
        pytest.param({"version": "1"}, "version", id="version-text"),
        pytest.param({"version": True}, "version", id="version-bool"),
        pytest.param({"title": "two\nlines"}, "title", id="title-two-lines"),
        pytest.param({"title": "  "}, "title", id="title-blank"),
        pytest.param({"body_md": ""}, "body_md", id="body-empty"),
        pytest.param({"body_md": 7}, "body_md", id="body-not-text"),
        pytest.param({"acceptance": " "}, "acceptance", id="acceptance-blank"),
        pytest.param({"size": "XL"}, "size", id="size-other"),
        pytest.param({"size": "m"}, "size", id="size-other-case"),
        pytest.param({"merge_class": "MC-5"}, "merge_class", id="merge-class-other"),
    ],
)
def test_current_spec_refuses_each_unreadable_field_by_name(change, field):
    module = load_module()
    with pytest.raises(module.Refusal) as caught:
        module.current_spec(spec_projection(module, {**GOOD_SPEC, **change}))
    assert caught.value.line() == f"row_item_spec_unreadable ROW1 {field}"
    assert caught.value.code == 3


def test_current_spec_reads_a_readable_spec_and_mc4():
    module = load_module()
    spec = module.current_spec(spec_projection(module, GOOD_SPEC))
    assert (spec["version"], spec["merge_class"], spec["acceptance"]) == (1, "MC-4", None)


@pytest.mark.parametrize("kind", ["directory", "symlink", "dangling-symlink", "fifo"])
def test_row_lines_out_that_is_not_a_regular_file_is_refused_before_any_read(tmp_path, db, kind):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    out = tmp_path / "out"
    target = tmp_path / "target.md"
    target.write_text("keep\n")
    if kind == "directory":
        out.mkdir()
    elif kind == "symlink":
        out.symlink_to(target)
    elif kind == "dangling-symlink":
        out.symlink_to(tmp_path / "nowhere.md")
    else:
        os.mkfifo(out)
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", out))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"
    assert target.read_text() == "keep\n"
    assert not (tmp_path / "nowhere.md").exists()


def test_row_lines_empty_out_is_refused(tmp_path, db, item):
    proc = run_row_item(tmp_path, db, "row-lines", "ROW1", "--out", "")
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
@pytest.mark.parametrize("spelling", ["plain", "dot-dot", "out-via-symlinked-dir", "db-via-symlinked-dir",
                                      "db-from-ledger-db"])
def test_row_lines_out_naming_the_database_or_a_side_file_is_refused_and_keeps_it(tmp_path, db, suffix, spelling):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    prime_side_files(db)
    before = fingerprint(db)
    target = Path(str(db) + suffix)
    existed = target.exists()
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    db_arg, out, pass_db = db, target, True
    if spelling == "dot-dot":
        (tmp_path / "sub").mkdir()
        out = tmp_path / "sub" / ".." / target.name
    elif spelling == "out-via-symlinked-dir":
        out = alias / target.name
    elif spelling == "db-via-symlinked-dir":
        db_arg = alias / db.name
    elif spelling == "db-from-ledger-db":
        pass_db = False
    proc = run_row_item(tmp_path, db_arg, *row_lines_args("ROW1", out), pass_db=pass_db)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"
    assert proc.stdout == ""
    assert fingerprint(db) == before, "the database and its side files are left byte for byte"
    assert target.exists() == existed
    # The ledger still reads.
    ok(run_row_item(tmp_path, db, *row_lines_args("ROW1", render_dir(tmp_path) / "rows.md")))


def test_row_lines_out_that_is_the_database_file_by_another_name_is_refused(tmp_path, db):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    before = fingerprint(db)
    other = tmp_path / "other-name.db"
    os.link(db, other)
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", other))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"
    assert fingerprint(db) == before
    assert os.path.samefile(db, other)


def test_row_lines_out_is_compared_with_the_database_path_after_tilde(tmp_path, monkeypatch):
    module = file_module(tmp_path, monkeypatch)
    home = Path(os.environ["HOME"])
    options = {"out": str(home / "ledger.db"), "db": "~/ledger.db", "harness": "t", "agent": "a"}
    with pytest.raises(module.Refusal) as caught:
        module.validate("row-lines", ["ROW1"], options)
    assert caught.value.line() == "row_item_bad_label out"
    assert not (home / "ledger.db").exists()
    # Any other name in that directory is refused too; another directory is allowed.
    options["out"] = str(home / "rows.md")
    with pytest.raises(module.Refusal) as caught:
        module.validate("row-lines", ["ROW1"], options)
    assert caught.value.line() == "row_item_bad_label out"
    (home / "render").mkdir()
    options["out"] = str(home / "render" / "rows.md")
    assert module.validate("row-lines", ["ROW1"], options).options["out"] == options["out"]


def test_row_lines_reads_through_the_read_only_ledger_that_refuses_every_write(tmp_path, db, monkeypatch, capsys):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    module = file_module(tmp_path, monkeypatch)
    original = module.run_row_lines
    seen = []

    def recording(lg, call):
        seen.append(lg)
        return original(lg, call)

    monkeypatch.setattr(module, "run_row_lines", recording)
    out = render_dir(tmp_path) / "rows.md"
    _guard(db, tmp_path)
    # --db spelled through a symlinked directory: the read gets the path the ledger resolves.
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    code = module.main(["row-lines", "ROW1", "--out", str(out), "--db", str(alias / db.name),
                        "--harness", "t", "--agent", "a"])
    stdout, stderr = capsys.readouterr()
    assert (code, stdout, stderr) == (0, "row-item row-lines ROW1: spec version 1\n", "")
    [lg] = seen
    assert isinstance(lg, module.ReadOnlyLedger), f"row-lines opened the ledger as {type(lg).__name__}"
    assert lg.read_only
    assert lg.db == str(module.resolve_db_path(db)), "the read opens the path --out's guard resolved"
    # A write verb reached through that ledger is refused before the CLI runs.
    with pytest.raises(RuntimeError, match="--check never runs ledger new"):
        lg.new("ZZ", "t")
    assert "ZZ" not in item_ids(db)


def test_row_lines_replaces_an_existing_regular_file_whole(tmp_path, db):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    out = render_dir(tmp_path) / "rows.md"
    out.write_text("an earlier render, much longer than the new one " * 50)
    text = rendered(run_row_item(tmp_path, db, *row_lines_args("ROW1", out)), out)
    assert text.startswith("Ledger item ROW1 spec version 1\n") and text.endswith(BODY)
    assert sorted(p.name for p in render_dir(tmp_path).iterdir() if p.name.startswith(".rows.md")) == []


def test_row_lines_into_a_missing_directory_is_out_unwritable_and_leaves_nothing(tmp_path, db):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    out = tmp_path / "missing" / "rows.md"
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", out))
    refused(proc, 2, "row_item_out_unwritable")
    assert proc.stderr.split(" ")[1] == str(out)
    assert not (tmp_path / "missing").exists()


def test_row_lines_rename_failure_is_out_unwritable_and_removes_its_temp_file(tmp_path, db, monkeypatch, capsys):
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    module = file_module(tmp_path, monkeypatch)
    out = render_dir(tmp_path) / "rows.md"

    def fail(_src, _dst, **_dir_fds):
        raise OSError("rename refused")

    monkeypatch.setattr(module.os, "replace", fail)
    code = module.main(["row-lines", "ROW1", "--out", str(out), "--db", str(db), "--harness", "t", "--agent", "a"])
    _out, err = capsys.readouterr()
    assert code == 2
    assert err.split(" ")[0] == "row_item_out_unwritable", err
    assert sorted(p.name for p in render_dir(tmp_path).iterdir() if p.name.startswith(".rows.md")) == []
    assert not out.exists()


class _RowLinesStub:
    """A ledger for row-lines: ``rm-<ID>`` absent, ``<ID>`` found at the revisions given, in order."""

    read_only = True

    def __init__(self, module, revisions):
        self.module = module
        self.revisions = list(revisions)

    def query(self, item):
        if item.startswith("rm-"):
            return self.module.Reply(rc=1, ok=False, data=None, code="empty", message=None, parsed=True)
        row = {"item_id": item, "revision": self.revisions.pop(0), "status": "open"}
        return self.module.Reply(rc=0, ok=True, data={"items": [row]}, code=None, message=None, parsed=True)

    def export(self, _item):
        events = [export_event(1, "item.spec", GOOD_SPEC, "k1")]
        return self.module.Reply(rc=0, ok=True, data={"events": events}, code=None, message=None, parsed=True)


def test_row_lines_stale_after_its_one_re_read_is_refused_and_writes_no_file(tmp_path):
    module = load_module()
    out = render_dir(tmp_path) / "rows.md"
    call = module.validate("row-lines", ["ROW1"], {"out": str(out), "db": str(tmp_path / "x.db"),
                                                   "harness": "t", "agent": "a"})
    # resolve() reads once, then the read's two attempts each see the revision move.
    with pytest.raises(module.Refusal) as caught:
        module.run_row_lines(_RowLinesStub(module, [1, 1, 2, 3, 4]), call)
    assert caught.value.line() == "row_item_stale_revision ROW1"
    assert not out.exists()
    # Moved once, then agreeing: the render is written.
    assert module.run_row_lines(_RowLinesStub(module, [1, 1, 2, 3, 3]), call) == ("ROW1", 1)
    assert out.read_text().startswith("Ledger item ROW1 spec version 1\n")


def test_row_lines_takes_no_check_flag(tmp_path, db, item):
    proc = run_row_item(tmp_path, db, "row-lines", "ROW1", "--out", str(tmp_path / "o.md"), "--check")
    refused(proc, 2, "row_item_usage")


# --- row-lines --out: never a file in the ledger's directory (T1 to T8) ------------
#
# The guard compares directories by device and inode: --out's directory, opened as
# given, against resolve_db_path(--db).parent. The write goes through that same
# descriptor. Each test names the case of the round-3 design it covers.


def test_row_lines_out_equal_to_db_is_refused_and_the_database_is_unchanged(tmp_path, db):
    # T1
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    before = fingerprint(db)
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", db))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"
    assert fingerprint(db) == before


@pytest.mark.parametrize("name", ["notes.md", "ledger.db-wal", "LEDGER.DB-WAL", "ledger.db-journal",
                                  "Ledger.db", "search.db"])
def test_row_lines_out_anywhere_in_the_ledger_directory_is_refused_whatever_its_name(tmp_path, db, name):
    # T2: no list of names; a name not created yet and a case variant are refused alike.
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    before = listing(tmp_path)
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", tmp_path / name))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"
    assert listing(tmp_path) == before, "the ledger's directory is left as it was"


def test_row_lines_db_spelled_through_a_symlink_and_dotdot_guards_the_directory_the_ledger_reads(tmp_path):
    # T3: --db p/link/../ledger.db is p/ledger.db to the ledger (abspath, then the
    # parent's symlinks), not p/far/ledger.db (realpath first).
    p = tmp_path / "p"
    (p / "far" / "deep").mkdir(parents=True)
    (p / "link").symlink_to(p / "far" / "deep", target_is_directory=True)
    db = p / "ledger.db"
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    before = fingerprint(db)
    spelled = Path(f"{p}/link/../ledger.db")
    proc = run_row_item(tmp_path, spelled, *row_lines_args("ROW1", db))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"
    assert fingerprint(db) == before
    # That spelling reads the real database.
    ok(run_row_item(tmp_path, spelled, *row_lines_args("ROW1", render_dir(tmp_path) / "rows.md")))


def test_row_lines_out_through_a_symlink_and_dotdot_into_the_ledger_directory_is_refused(tmp_path, db):
    # T4: q/link/.. is the ledger's directory when link points into it; --out's
    # directory is opened as given, never normalised to q.
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    (tmp_path / "sub").mkdir()
    q = tmp_path / "q"
    q.mkdir()
    (q / "link").symlink_to(tmp_path / "sub", target_is_directory=True)
    before = listing(tmp_path)
    proc = run_row_item(tmp_path, db, "row-lines", "ROW1", "--out", f"{q}/link/../x.md")
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"
    assert listing(tmp_path) == before
    assert not (q / "x.md").exists()


def test_row_lines_out_through_an_alias_of_the_ledger_directory_is_refused(tmp_path, db):
    # T5: the directories are compared by device and inode, not by path text.
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    alias = render_dir(tmp_path) / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    before = listing(tmp_path)
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", alias / "x.md"))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"
    assert listing(tmp_path) == before


@pytest.mark.parametrize("when", ["during-the-read", "after-the-write-opens-it"])
def test_row_lines_directory_swapped_after_the_check_is_never_the_ledger_directory(
        tmp_path, db, monkeypatch, capsys, when):
    # T6: --out's directory is renamed aside and a symlink to the ledger's directory
    # put in its place. Swapped during the read, the write's own check refuses it;
    # swapped after the write opened it, the render lands in the directory checked.
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    module = file_module(tmp_path, monkeypatch)
    out_dir = render_dir(tmp_path)
    aside = tmp_path / "render-aside"
    out = out_dir / "rows.md"
    before = fingerprint(db)

    def swap():
        out_dir.rename(aside)
        out_dir.symlink_to(tmp_path, target_is_directory=True)

    if when == "during-the-read":
        original_read = module.read

        def read(lg, item):
            projection = original_read(lg, item)
            swap()
            return projection

        monkeypatch.setattr(module, "read", read)
    else:
        original_open = module.open_out_dir

        def open_out_dir(path, db_path, *, need_ledger):
            fd = original_open(path, db_path, need_ledger=need_ledger)
            if need_ledger:
                swap()
            return fd

        monkeypatch.setattr(module, "open_out_dir", open_out_dir)
    _guard(db, tmp_path)
    code = module.main(["row-lines", "ROW1", "--out", str(out), "--db", str(db), "--harness", "t", "--agent", "a"])
    stdout, stderr = capsys.readouterr()
    assert out_dir.is_symlink(), "the swap ran"
    assert not (tmp_path / "rows.md").exists(), "the render landed in the ledger's directory"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".rows.md")] == []
    assert fingerprint(db)["-db"] == before["-db"], "the read leaves side files; the database bytes stay"
    if when == "during-the-read":
        assert (code, stdout, stderr) == (2, "", "row_item_bad_label out\n")
        assert not (aside / "rows.md").exists()
    else:
        assert (code, stderr) == (0, ""), stderr
        assert (aside / "rows.md").read_text(encoding="utf-8").startswith("Ledger item ROW1 spec version 1\n")


@pytest.mark.parametrize("where", ["sibling", "subdirectory"])
def test_row_lines_out_beside_or_below_the_ledger_directory_is_written_whole(tmp_path, where):
    # T7: only the ledger's own directory is refused; an existing file is replaced whole.
    led = tmp_path / "led"
    led.mkdir()
    db = led / "ledger.db"
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    target = tmp_path / "other" if where == "sibling" else led / "sub"
    target.mkdir()
    out = target / "rows.md"
    out.write_text("an earlier render, much longer than the new one " * 50)
    text = rendered(run_row_item(tmp_path, db, *row_lines_args("ROW1", out)), out)
    assert text.startswith("Ledger item ROW1 spec version 1\n") and text.endswith(BODY)
    assert sorted(p.name for p in target.iterdir()) == ["rows.md"]


def test_row_lines_database_in_an_absent_directory_is_not_found_and_writes_nothing(tmp_path):
    # T8: no ledger directory to compare before the read: the read refuses by its own name.
    db = tmp_path / "nodir" / "ledger.db"
    out = render_dir(tmp_path) / "rows.md"
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", out))
    refused(proc, 1, "row_item_not_found")
    assert proc.stderr == "row_item_not_found ROW1\n"
    assert not out.exists()
    assert not (tmp_path / "nodir").exists()


def test_row_lines_write_with_no_ledger_directory_to_compare_writes_nothing(tmp_path):
    # T8: at the write, no ledger directory identity means no write.
    module = load_module()
    out = render_dir(tmp_path) / "rows.md"
    with pytest.raises(module.Refusal) as caught:
        module.write_out(str(out), "text\n", str(tmp_path / "nodir" / "ledger.db"))
    assert caught.value.line() == "row_item_bad_label out"
    assert list(render_dir(tmp_path).iterdir()) == []


def test_row_lines_resolver_warning_is_never_printed(tmp_path):
    # T8: a database under ~/Documents makes resolve_db_path warn; row-lines still
    # prints nothing on success and exactly one line on a refusal.
    docs = tmp_path / "home" / "Documents"
    docs.mkdir(parents=True)
    db = docs / "ledger.db"
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path))))
    out = render_dir(tmp_path) / "rows.md"
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", out))
    ok(proc)
    assert (proc.stdout, proc.stderr) == ("row-item row-lines ROW1: spec version 1\n", "")
    proc = run_row_item(tmp_path, db, *row_lines_args("ROW1", docs / "rows.md"))
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"
    assert not (docs / "rows.md").exists()


@pytest.mark.parametrize("tail", ["/", "/.", "/.."])
def test_row_lines_out_with_no_file_name_is_refused(tmp_path, db, tail):
    proc = run_row_item(tmp_path, db, "row-lines", "ROW1", "--out", str(tmp_path / "absent") + tail)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label out\n"


# --- decisions: the row's DECISIONS receipt -------------------------------------------


def receipts(db: Path, item: str = "ROW1") -> list:
    return [e for e in kinds(db, item, "item.note") if e.idempotency_key.startswith("row-item:decisions:")]


def test_decisions_proposal_is_head_bound_write_once_and_read_only(tmp_path, db, item):
    head = "a" * 40
    argv = ["decisions-propose", item, "--value", DECISION_VALUE, "--head", head]
    before = count(db)
    ok(run_row_item(tmp_path, db, *argv))
    assert item_notes(db) == {
        f"row-item:decisions-proposed:{item}:{head}": "DECISIONS: " + DECISION_VALUE
    }
    assert count(db) == before + 1
    ok(run_row_item(tmp_path, db, *argv))
    assert count(db) == before + 1
    proc = run_row_item(tmp_path, db, *argv[:3], DECISION_OTHER, *argv[4:])
    refused(proc, 3, "row_item_decisions_proposal_terminal")
    proc = run_row_item(tmp_path, db, "decisions-show", item, "--head", head)
    ok(proc)
    assert proc.stdout == "DECISIONS: " + DECISION_VALUE + "\n"
    assert count(db) == before + 1


def test_decisions_proposal_dates_heads_check_resolution_and_missing(tmp_path, db):
    mint(tmp_path, db, "ROW1")
    mint(tmp_path, db, "rm-ROW1")
    head, other = "a" * 40, "b" * 40
    argv = ["decisions-propose", "ROW1", "--head", head, "--value"]
    before = count(db)
    ok(run_row_item(tmp_path, db, *argv, ATTESTED_2000, "--check"))
    assert count(db) == before
    ok(run_row_item(tmp_path, db, *argv, ATTESTED_2000))
    ok(run_row_item(tmp_path, db, *argv, ATTESTED_2026))
    ok(run_row_item(tmp_path, db, "decisions-propose", "ROW1",
                    "--head", other, "--value", DECISION_OTHER))
    assert item_notes(db, "rm-ROW1") == {
        f"row-item:decisions-proposed:rm-ROW1:{head}": "DECISIONS: " + ATTESTED_2000,
        f"row-item:decisions-proposed:rm-ROW1:{other}": "DECISIONS: " + DECISION_OTHER,
    }
    assert item_notes(db, "ROW1") == {}
    before = count(db)
    refused(run_row_item(tmp_path, db, "decisions-propose", "NOPE",
                         "--head", head, "--value", DECISION_VALUE), 1, "row_item_not_found")
    assert count(db) == before


@pytest.mark.parametrize("extra", [
    [], ["--head", "a" * 40, "--pr", "acme/repo#7"],
    ["--head", "a" * 40, "--receipts", "store"],
])
def test_decisions_proposal_usage_precedes_read(tmp_path, db, extra):
    refused(run_row_item(tmp_path, db, "decisions-propose", "ROW1",
                         "--value", DECISION_VALUE, *extra), 2, "row_item_usage")
    assert not db.exists()


@pytest.mark.parametrize("theirs,expected", [
    (DECISION_VALUE, 0), (DECISION_OTHER, 3),
])
def test_decisions_proposal_racing_writer_is_terminal(tmp_path, db, item, theirs, expected):
    head = "a" * 40
    proposal_key = f"row-item:decisions-proposed:{item}:{head}"
    hook = hook_file(tmp_path, ledger_cmd(
        db, "note", "--idempotency-key", proposal_key, item, "DECISIONS: " + theirs
    ), once=True)
    proc = run_row_item(tmp_path, db, "decisions-propose", item,
                        "--value", DECISION_VALUE, "--head", head, hook=hook)
    assert proc.returncode == expected, proc.stderr
    if expected:
        assert proc.stderr == f"row_item_decisions_proposal_terminal {item} head={head}\n"
    assert item_notes(db) == {proposal_key: "DECISIONS: " + theirs}


def test_decisions_proposal_stale_twice(tmp_path, db, item):
    hook = hook_file(tmp_path, ledger_cmd(db, "note", item, "interleaved"))
    refused(run_row_item(tmp_path, db, "decisions-propose", item, "--value", DECISION_VALUE,
                         "--head", "a" * 40, hook=hook), 4, "row_item_stale_revision")
    assert not any(k.startswith("row-item:decisions-proposed:") for k in item_notes(db))


def test_decisions_writes_one_keyed_note(tmp_path, db, item):
    before = count(db)
    proc = run_row_item(tmp_path, db, "decisions", item, "--value", SESSION_VALUE)
    ok(proc)
    assert proc.stdout.splitlines()[0].startswith(f"row-item decisions {item}: written=1 revision=")
    [event] = receipts(db)
    assert event.idempotency_key == DECISIONS_KEY
    assert event.payload == {"text": "DECISIONS: " + SESSION_VALUE}
    assert count(db) == before + 1


@pytest.mark.parametrize(
    "value",
    [
        DECISION_VALUE,
        "D1: chose indexed records — reversible · D2: kept the old reader — reversible — acme/repo#7",
        "D10: x — y — my-org/re.po_x#1234567890",
        ATTESTED_2000,
        "D1: preserve alpha · beta ordering — reversible — acme/repo#7",
        "D1: chose a · D2: b — reversible — acme/repo#7",
        "D1: a — b · trailing note — acme/repo#7",
        "D1: a\t—\tc — acme/repo#7",
        "D1: a\u00a0—\u00a0c — acme/repo#7",
        decision_of_bytes(DECISIONS_CAP),
        decision_of_bytes(DECISIONS_CAP, fill="é"),
    ],
    ids=[
        "one-record",
        "two-records",
        "github-name-characters",
        "attested-empty",
        "separator-in-record-text",
        "record-label-in-record-text",
        "separator-after-the-dash-part",
        "because-reshape-tab-around-the-dash",
        "because-reshape-no-break-space-around-the-dash",
        "at-the-byte-cap",
        "multibyte-at-the-byte-cap",
    ],
)
def test_decisions_accepted_forms_are_stored_verbatim(tmp_path, db, item, value):
    head = "a" * 40
    ok(run_row_item(tmp_path, db, "decisions-propose", item, "--value", value, "--head", head))
    assert item_notes(db)[f"row-item:decisions-proposed:{item}:{head}"] == "DECISIONS: " + value


def test_decisions_same_value_from_another_caller_writes_nothing(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "decisions", item, "--value", SESSION_VALUE))
    before = count(db)
    proc = run_row_item(tmp_path, db, "decisions", item, "--value", SESSION_VALUE, harness="other", agent="seat-z")
    ok(proc)
    assert proc.stdout.splitlines()[0].startswith(f"row-item decisions {item}: no-op revision=")
    assert count(db) == before


def test_decisions_attested_empty_retry_keeps_the_stored_date(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "decisions", item, "--value", ORCH_2000))
    before = count(db)
    proc = run_row_item(tmp_path, db, "decisions", item, "--value", ORCH_2026)
    ok(proc)
    assert proc.stdout.splitlines()[0].startswith(f"row-item decisions {item}: no-op revision=")
    assert count(db) == before
    assert [e.payload["text"] for e in receipts(db)] == ["DECISIONS: " + ORCH_2000]


@pytest.mark.parametrize(
    "first,second",
    [
        (SESSION_VALUE, SESSION_OTHER),
        (SESSION_VALUE, ORCH_2026),
        (ORCH_2000, SESSION_VALUE),
        (SESSION_VALUE, SESSION_VALUE.replace("#12", "#13")),
    ],
    ids=["other-record", "records-then-attested", "attested-then-records", "other-pointer"],
)
def test_decisions_a_different_value_is_terminal_and_writes_nothing(tmp_path, db, item, first, second):
    ok(run_row_item(tmp_path, db, "decisions", item, "--value", first))
    before = count(db)
    proc = run_row_item(tmp_path, db, "decisions", item, "--value", second)
    refused(proc, 3, "row_item_decisions_terminal")
    assert proc.stderr == f"row_item_decisions_terminal {item}\n"
    assert proc.stdout == ""
    assert count(db) == before
    assert [e.payload["text"] for e in receipts(db)] == ["DECISIONS: " + first]


@pytest.mark.parametrize("stored", ["not a receipt", "DECISIONS:" + DECISION_VALUE])
def test_decisions_a_stored_payload_of_another_shape_is_terminal(tmp_path, db, item, stored):
    ledger(tmp_path, db, "note", "--idempotency-key", DECISIONS_KEY, item, stored)
    before = count(db)
    refused(run_row_item(tmp_path, db, "decisions", item, "--value", SESSION_VALUE), 3, "row_item_decisions_terminal")
    assert count(db) == before


DECISION_NEAR_MISSES = [
    pytest.param("", id="empty"),
    pytest.param("d1: chose — reversible — acme/repo#7", id="other-case-label"),
    pytest.param("D1 chose — reversible — acme/repo#7", id="no-colon"),
    pytest.param("D1:chose — reversible — acme/repo#7", id="no-space-after-colon"),
    pytest.param("D1: chose reversible — acme/repo#7", id="record-missing-its-dash-part"),
    pytest.param("- D1: chose — reversible — acme/repo#7", id="bullet"),
    pytest.param("```D1: chose — reversible — acme/repo#7", id="fence"),
    pytest.param(" D1: chose — reversible — acme/repo#7", id="leading-space"),
    pytest.param("D1: chose — reversible — acme/repo#7 ", id="trailing-space"),
    pytest.param("D1: chose — reversible — repo#7", id="pointer-without-owner"),
    pytest.param("D1: chose — reversible — acme/repo#07", id="pointer-leading-zero"),
    pytest.param("D1: chose — reversible — acme/repo#0", id="pointer-zero"),
    pytest.param("D1: chose — reversible — acme/repo", id="pointer-without-number"),
    pytest.param("D1: chose — reversible - acme/repo#7", id="hyphen-before-pointer"),
    pytest.param("D1: chose — reversible —  acme/repo#7", id="extra-space-before-pointer"),
    pytest.param("D1: chose — reversible\nD2: x — y — acme/repo#7", id="two-lines"),
    pytest.param("D1: chose — reversible\u2028 — acme/repo#7", id="line-separator"),
    pytest.param(decision_of_bytes(DECISIONS_CAP + 1), id="over-the-byte-cap"),
    pytest.param(decision_of_bytes(DECISIONS_CAP + 1, fill="é"), id="over-the-byte-cap-in-fewer-characters"),
    pytest.param("D1: chose · — acme/repo#7", id="separator-but-no-dash-part"),
    pytest.param("D1: a—c — acme/repo#7", id="dash-with-no-whitespace"),
    pytest.param("D1: a - c — acme/repo#7", id="hyphen-for-the-dash"),
    pytest.param("DECISIONS: " + DECISION_VALUE, id="field-prefix"),
    pytest.param(ATTESTED_2026.replace("none", "None", 1), id="attested-other-case"),
    pytest.param(ATTESTED_2026.replace("2026-11-16", "2026-13-01"), id="attested-not-a-date"),
    pytest.param(ATTESTED_2026.replace("2026-11-16", "2026-02-30"), id="attested-no-such-day"),
    pytest.param(ATTESTED_2026.replace("2026-11-16", "2026-1-16"), id="attested-short-month"),
    pytest.param(ATTESTED_2026 + " ", id="attested-trailing-space"),
    pytest.param("none — no material decision this build", id="attested-without-transcription"),
    pytest.param("none yet", id="not-terminal"),
]


@pytest.mark.parametrize("check", [[], ["--check"]], ids=["write", "check"])
@pytest.mark.parametrize("value", DECISION_NEAR_MISSES)
def test_decisions_near_misses_are_refused_by_name_before_any_read(tmp_path, db, value, check):
    proc = run_row_item(tmp_path, db, "decisions", "ROW1", "--value", value, *check)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == "row_item_bad_label value\n"
    assert fingerprint(db) == {}


@pytest.mark.parametrize(
    "theirs,ours,rc,stored",
    [
        (SESSION_VALUE, SESSION_VALUE, 0, SESSION_VALUE),
        (SESSION_OTHER, SESSION_VALUE, 3, SESSION_OTHER),
        (ORCH_2000, ORCH_2026, 0, ORCH_2000),
    ],
    ids=["same-value-first", "other-value-first", "attested-other-date-first"],
)
def test_decisions_a_writer_landing_between_read_and_write_is_judged_as_stored(
    tmp_path, db, item, theirs, ours, rc, stored
):
    hook = hook_file(
        tmp_path,
        ledger_cmd(db, "note", "--idempotency-key", DECISIONS_KEY, item, "DECISIONS: " + theirs),
        once=True,
    )
    proc = run_row_item(tmp_path, db, "decisions", item, "--value", ours, hook=hook)
    assert proc.returncode == rc, proc.stdout + proc.stderr
    if rc == 3:
        assert proc.stderr == f"row_item_decisions_terminal {item}\n"
    assert [e.payload["text"] for e in receipts(db)] == ["DECISIONS: " + stored]


def test_decisions_stale_twice_exits_4_and_writes_no_receipt(tmp_path, db, item):
    hook = hook_file(tmp_path, ledger_cmd(db, "note", item, "interleaved"))
    proc = run_row_item(tmp_path, db, "decisions", item, "--value", SESSION_VALUE, hook=hook)
    refused(proc, 4, "row_item_stale_revision")
    assert receipts(db) == []


def test_decisions_on_a_legacy_item_writes_the_rm_item(tmp_path, db):
    mint(tmp_path, db, "rm-X", source="legacy/rows.md:1")
    mint(tmp_path, db, "X", source="other/rows.md:1")
    ok(run_row_item(tmp_path, db, "decisions", "X", "--value", SESSION_VALUE))
    assert [e.idempotency_key for e in receipts(db, "rm-X")] == ["row-item:decisions:rm-X"]
    assert receipts(db, "X") == []


def test_decisions_on_a_closed_item_is_recorded(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "close", item, "--why", "executed"))
    ok(run_row_item(tmp_path, db, "decisions", item, "--value", SESSION_VALUE))
    assert [e.payload["text"] for e in receipts(db)] == ["DECISIONS: " + SESSION_VALUE]


def test_decisions_unknown_item_is_not_found_and_writes_nothing(tmp_path, db, item):
    before = count(db)
    refused(run_row_item(tmp_path, db, "decisions", "NOPE", "--value", SESSION_VALUE), 1, "row_item_not_found")
    assert count(db) == before


@pytest.mark.parametrize("value", [SESSION_VALUE, ORCH_2000])
def test_decisions_session_pr_bound_refusal(tmp_path, db, item, value):
    ok(run_row_item(tmp_path, db, "link-pr", item, URL))
    refused(run_row_item(tmp_path, db, "decisions", item, "--value", value),
            3, "row_item_decisions_pr_bound")
    assert receipts(db) == []


@pytest.mark.parametrize("value", [
    "D1: x — y — a.md §Session #12", "D1: x — y — a.md § Session #0",
    "D1: x — y — a.md § Session #012", "D1: x — y — a.md § Session #1234567",
    "D1: x — y — a/b.md § Session #12", SESSION_VALUE + " ",
    "D1: x — y — a.md § Session #12".replace("Session", "session"),
    ORCH_2000.replace("orchestrator-attested", "builder-attested"),
    ORCH_2000.replace("#12", "#0"), ORCH_2000.replace("2000-01-01", "2026-02-30"),
])
def test_decisions_session_near_misses(tmp_path, db, value):
    refused(run_row_item(tmp_path, db, "decisions", "ROW1", "--value", value), 2, "row_item_bad_label")
    assert not db.exists()


@pytest.mark.parametrize("verb,options,value,reason", [
    ("decisions-propose", ["--head", "a" * 40], SESSION_VALUE, "row_item_bad_label"),
    ("decisions-propose", ["--head", "a" * 40], ORCH_2000, "row_item_bad_label"),
    ("decisions", [], DECISION_VALUE, "row_item_decisions_needs_pr"),
    ("decisions", ["--pr", "acme/repo#7", "--head", "a" * 40], ATTESTED_2000, "row_item_decisions_needs_pr"),
    ("decisions", ["--pr", "acme/repo#7", "--receipts", "x"], ATTESTED_2000, "row_item_decisions_needs_pr"),
    ("decisions", ["--pr", "acme/repo#8", "--head", "a" * 40, "--receipts", "x"],
     DECISION_VALUE, "row_item_decisions_pointer_mismatch"),
    *[("decisions", ["--pr", p, "--head", "a" * 40, "--receipts", "x"], ATTESTED_2000,
       "row_item_bad_label") for p in ("o/r#07", "o/r", "o r#7")],
    ("decisions", ["--pr", "o/r#7"], SESSION_VALUE, "row_item_bad_label"),
    *[("decisions-propose", ["--head", h], DECISION_VALUE, "row_item_bad_label")
      for h in ("A" * 40, "a" * 39, "a" * 41)],
])
def test_decisions_write_grammar_precedes_read(tmp_path, db, verb, options, value, reason):
    refused(run_row_item(tmp_path, db, verb, "ROW1", "--value", value, *options), 2, reason)
    assert not db.exists()


def test_decisions_show_receipt_waiver_malformed_missing(tmp_path, db, item):
    refused(run_row_item(tmp_path, db, "decisions-show", "NOPE"), 1, "row_item_not_found")
    refused(run_row_item(tmp_path, db, "decisions-show", item), 1, "row_item_decisions_none")
    ok(run_row_item(tmp_path, db, "note", item, "hand merge", "--key", "decisions-waiver"))
    refused(run_row_item(tmp_path, db, "decisions-show", item), 1, "row_item_decisions_waived")
    ledger(tmp_path, db, "note", "--idempotency-key", DECISIONS_KEY, item, "garbage")
    refused(run_row_item(tmp_path, db, "decisions-show", item), 3, "row_item_decisions_malformed")
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not sqlite")
    refused(run_row_item(tmp_path, bad, "decisions-show", item), 2, "row_item_read_failed")


def test_decisions_show_readonly_and_stamp_agreement(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "decisions", item, "--value", ORCH_2000))
    ok(run_row_item(tmp_path, db, "decisions", item, "--value", ORCH_2026))
    before = count(db)
    proc = run_row_item(tmp_path, db, "decisions-show", item)
    ok(proc)
    assert proc.stdout == "DECISIONS: " + ORCH_2000 + "\n"
    assert count(db) == before
    refused(run_row_item(tmp_path, db, "decisions", item, "--value", ORCH_2026.replace("#12", "#13")),
            3, "row_item_decisions_terminal")


@pytest.fixture
def decision_rig(tmp_path, db, item, monkeypatch):
    from test_reviewed_head import LogRig, rec, msg, N1, S, A1
    (tmp_path / "reader").mkdir()
    rig = LogRig(tmp_path / "reader")
    rig.seed(rec(N1, head=S, approved=A1, path="unrelated", repo="acme/repo"))
    rig.serve(message=msg(N1))
    module = file_module(tmp_path, monkeypatch)
    for name, value in rig.environ().items():
        if name in ("HOME", "PATH", "GH_STATE", "TMPDIR", "TEMP", "TMP", "CLAUDE_CODE_TMPDIR"):
            monkeypatch.setenv(name, str(value))
    monkeypatch.setattr(module, "REVIEWED_HEAD_READER", rig.scripts / "review_receipts.py")
    return module, rig, S, A1


def decision_main(decision_rig, db, capsys, value=DECISION_VALUE, **options):
    module, rig, head, _approved = decision_rig
    args = ["decisions", "ROW1", "--value", value, "--pr", "acme/repo#7",
            "--receipts", str(rig.store), "--head", head]
    for name, option in options.items():
        if name == "check":
            args.append("--check")
        else:
            index = args.index("--" + name)
            args[index + 1] = option
    code = module.main([*args, "--db", str(db), "--harness", "test", "--agent", "seat-a"])
    out, err = capsys.readouterr()
    return code, out, err


def seed_decision_proposal(tmp_path, db, head, value=DECISION_VALUE):
    ok(run_row_item(tmp_path, db, "decisions-propose", "ROW1", "--value", value, "--head", head))


def test_decisions_copy_approved_not_merged_or_latest(decision_rig, tmp_path, db, capsys):
    _module, rig, head, approved = decision_rig
    seed_decision_proposal(tmp_path, db, approved, ATTESTED_2000)
    seed_decision_proposal(tmp_path, db, head, DECISION_OTHER)
    code, _out, err = decision_main(decision_rig, db, capsys, ATTESTED_2026)
    assert code == 0, err
    assert receipts(db)[0].payload["text"] == "DECISIONS: " + ATTESTED_2000
    assert len(rig.gh_calls()) == 1


def test_decisions_direct_ignores_later_unrelated_proposal(decision_rig, tmp_path, db, capsys):
    from test_reviewed_head import rec, N1
    _module, rig, head, approved = decision_rig
    seed_decision_proposal(tmp_path, db, head, DECISION_OTHER)
    seed_decision_proposal(tmp_path, db, approved)
    rig.seed(rec(N1, head=head, approved=head, path="direct", repo="acme/repo"))
    code, _out, err = decision_main(decision_rig, db, capsys, DECISION_OTHER)
    assert code == 0, err
    assert receipts(db)[0].payload == {"text": "DECISIONS: " + DECISION_OTHER}


def test_decisions_final_pointer_and_free_record_text(decision_rig, tmp_path, db, capsys):
    _module, _rig, _head, approved = decision_rig
    value = "D1: kept § Session #3 wording — reversible — acme/repo#7"
    seed_decision_proposal(tmp_path, db, approved, value)
    code, _out, err = decision_main(decision_rig, db, capsys, value)
    assert code == 0, err
    assert receipts(db)[0].payload == {"text": "DECISIONS: " + value}
    mint(tmp_path, db, "OTHER")
    value = "D1: x — y — a.md § Session #1 — b.md § Session #2"
    ok(run_row_item(tmp_path, db, "decisions", "OTHER", "--value", value))
    assert receipts(db, "OTHER")[0].payload == {"text": "DECISIONS: " + value}


def test_decisions_reader_resolves_rm_item(decision_rig, tmp_path, db, capsys):
    _module, _rig, _head, approved = decision_rig
    mint(tmp_path, db, "rm-ROW1")
    seed_decision_proposal(tmp_path, db, approved)
    code, _out, err = decision_main(decision_rig, db, capsys)
    assert code == 0, err
    assert receipts(db) == []
    assert receipts(db, "rm-ROW1")[0].payload == {"text": "DECISIONS: " + DECISION_VALUE}


@pytest.mark.parametrize("state,expected,reason", [
    ("no-proposal", 3, "row_item_decisions_unreviewed"),
    ("wrong-proposal", 3, "row_item_decisions_mismatch"),
    ("malformed", 3, "row_item_decisions_malformed"),
    ("unbound", 3, "row_item_decisions_unbound"), ("gated", 3, "row_item_decisions_unbound"),
    ("open", 2, "row_item_decisions_reviewed_head_failed"),
    ("head-mismatch", 3, "row_item_decisions_head_mismatch"),
    ("record-missing", 2, "row_item_decisions_reviewed_head_failed"),
])
def test_decisions_reader_failure_writes_nothing(decision_rig, tmp_path, db, capsys, state, expected, reason):
    from test_reviewed_head import msg, N1
    _module, rig, head, approved = decision_rig
    seed_decision_proposal(tmp_path, db, head)
    if state == "malformed":
        ledger(tmp_path, db, "note", "--idempotency-key",
               f"row-item:decisions-proposed:ROW1:{approved}", "ROW1", "garbage")
    elif state != "no-proposal":
        seed_decision_proposal(tmp_path, db, approved,
                               DECISION_OTHER if state == "wrong-proposal" else DECISION_VALUE)
    if state in ("unbound", "gated"):
        rig.serve(message="t" if state == "unbound" else "t\n\nGated-Merge: gated-merge")
    if state == "open":
        rig.serve(state="OPEN", message=msg(N1))
    if state == "record-missing":
        rig.seed()
    code, _out, err = decision_main(decision_rig, db, capsys,
                                   **({"head": "f" * 40} if state == "head-mismatch" else {}))
    assert code == expected, err
    assert err.startswith(reason + " ROW1"), err
    assert receipts(db) == []


@pytest.mark.parametrize("value,expected", [(DECISION_VALUE, 0), (DECISION_OTHER, 3)])
def test_decisions_receipt_first_skips_reader(decision_rig, tmp_path, db, capsys, monkeypatch, value, expected):
    module, rig, _head, _approved = decision_rig
    ledger(tmp_path, db, "note", "--idempotency-key", DECISIONS_KEY, "ROW1", "DECISIONS: " + DECISION_VALUE)
    monkeypatch.setattr(module, "REVIEWED_HEAD_READER", tmp_path / "absent.py")
    code, _out, err = decision_main(decision_rig, db, capsys, value)
    assert code == expected, err
    if expected:
        assert err == "row_item_decisions_terminal ROW1\n"
    assert rig.gh_calls() == []


def test_decisions_retry_reuses_reader_and_check_reads(decision_rig, tmp_path, db, capsys, monkeypatch):
    _module, rig, _head, approved = decision_rig
    seed_decision_proposal(tmp_path, db, approved)
    before = count(db)
    code, _out, err = decision_main(decision_rig, db, capsys, check=True)
    assert code == 0, err
    assert count(db) == before
    assert len(rig.gh_calls()) == 1
    hook = hook_file(tmp_path, ledger_cmd(db, "note", "ROW1", "interleaved"), once=True)
    monkeypatch.setenv("ROW_ITEM_TEST_HOOK", str(hook))
    code, _out, err = decision_main(decision_rig, db, capsys)
    assert code == 0, err
    assert len(rig.gh_calls()) == 2, "the retry must reuse the first reader answer"
    assert len(receipts(db)) == 1


@pytest.mark.parametrize("status,line", [
    (3, "reviewed_head_failed: x"), (0, "ok garbage"),
    (0, "ok reviewed_head repo=acme/repo pr=7 head=" + "1" * 40 + " approved=" + "A" * 40),
    (0, "one\ntwo"),
    *[(0, f"ok reviewed_head repo={repo} pr={pr} head={'1' * 40} approved={'2' * 40} "
           f"path=direct attempt={'3' * 32} merge_commit={'4' * 40}")
      for repo, pr in (("acme/other", "7"), ("acme/repo", "8"))],
])
def test_decisions_reader_off_grammar(decision_rig, db, capsys, monkeypatch, status, line):
    module, _rig, _head, _approved = decision_rig
    real_run = module.subprocess.run

    def run(argv, **kwargs):
        if "reviewed-head" in argv:
            assert argv[:2] == ["python3", "-I"]
            assert kwargs["stdin"] == subprocess.DEVNULL
            assert argv[2:] == [str(module.REVIEWED_HEAD_READER), "reviewed-head",
                                str(_rig.store), "https://github.com/acme/repo/pull/7"]
            assert kwargs["timeout"] == module.LEDGER_TIMEOUT
            return subprocess.CompletedProcess(argv, status, line + "\n", "")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", run)
    code, _out, err = decision_main(decision_rig, db, capsys)
    assert code == 2, err
    assert err.startswith("row_item_decisions_reviewed_head_failed ROW1"), err
    assert receipts(db) == []


@pytest.mark.parametrize("failure", ["timeout", "missing-reader"])
def test_decisions_reader_launch_failure(decision_rig, tmp_path, db, capsys, monkeypatch, failure):
    module, _rig, _head, approved = decision_rig
    seed_decision_proposal(tmp_path, db, approved)
    if failure == "missing-reader":
        monkeypatch.setattr(module, "REVIEWED_HEAD_READER", tmp_path / "absent.py")
    else:
        real_run = module.subprocess.run

        def run(argv, **kwargs):
            if "reviewed-head" in argv:
                assert kwargs["timeout"] == module.LEDGER_TIMEOUT
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return real_run(argv, **kwargs)

        monkeypatch.setattr(module.subprocess, "run", run)
    code, _out, err = decision_main(decision_rig, db, capsys)
    assert code == 2, err
    assert err.startswith("row_item_decisions_reviewed_head_failed ROW1"), err
    if failure == "timeout":
        assert "TimeoutExpired" in err
    assert receipts(db) == []


@pytest.mark.parametrize("proposal", [False, True], ids=["receipt", "proposal"])
def test_decisions_show_opens_only_readonly_ledger(tmp_path, db, item, monkeypatch, capsys, proposal):
    module = file_module(tmp_path, monkeypatch)
    head = "a" * 40
    event_key = f"row-item:decisions-proposed:{item}:{head}" if proposal else DECISIONS_KEY
    ledger(tmp_path, db, "note", "--idempotency-key", event_key, item, "DECISIONS: " + DECISION_VALUE)
    before = count(db)

    def writable(*args, **kwargs):
        raise AssertionError("decisions-show must never open a writable ledger")

    monkeypatch.setattr(module, "Ledger", writable)
    code = module.main(["decisions-show", item, *(["--head", head] if proposal else []),
                        "--db", str(db), "--harness", "test", "--agent", "seat-a"])
    out, err = capsys.readouterr()
    assert (code, out, err) == (0, "DECISIONS: " + DECISION_VALUE + "\n", "")
    assert count(db) == before


def test_decisions_show_never_substitutes_receipt_or_other_head(tmp_path, db, item):
    head, other = "a" * 40, "b" * 40
    seed_decision_proposal(tmp_path, db, head)
    refused(run_row_item(tmp_path, db, "decisions-show", item), 1, "row_item_decisions_none")
    refused(run_row_item(tmp_path, db, "decisions-show", item, "--head", other),
            1, "row_item_decisions_unreviewed")
    ledger(tmp_path, db, "note", "--idempotency-key", DECISIONS_KEY, item, "DECISIONS: " + SESSION_VALUE)
    refused(run_row_item(tmp_path, db, "decisions-show", item, "--head", other),
            1, "row_item_decisions_unreviewed")
    mint(tmp_path, db, "rm-ROW1")
    refused(run_row_item(tmp_path, db, "decisions-show", item, "--head", head),
            1, "row_item_decisions_unreviewed")
    seed_decision_proposal(tmp_path, db, head, DECISION_OTHER)
    proc = run_row_item(tmp_path, db, "decisions-show", item, "--head", head)
    ok(proc)
    assert proc.stdout == "DECISIONS: " + DECISION_OTHER + "\n"


@pytest.mark.parametrize("extra", [
    ["--value", DECISION_VALUE], ["--check"], ["--pr", "acme/repo#7"], ["--head", "ABC"],
])
def test_decisions_show_usage_precedes_read(tmp_path, db, extra):
    proc = run_row_item(tmp_path, db, "decisions-show", "ROW1", *extra)
    refused(proc, 2, "row_item_bad_label" if extra[0] == "--head" else "row_item_usage")
    assert not db.exists()


@pytest.mark.parametrize("kind,payload", [
    ("item.note", {"text": "garbage"}), ("item.note", {"text": "DECISIONS: none yet"}),
    ("item.linked", {"rel": "pr", "target": URL}),
])
def test_decisions_show_malformed_proposal(tmp_path, db, item, kind, payload):
    _loop, store = lib()
    head = "a" * 40
    with store.open_ledger(db) as lg:
        lg.append(kind=kind, payload=payload, item_id=item, harness="fixture",
                  idempotency_key=f"row-item:decisions-proposed:{item}:{head}")
    before = count(db)
    refused(run_row_item(tmp_path, db, "decisions-show", item, "--head", head),
            3, "row_item_decisions_malformed")
    assert count(db) == before

# --- builder, decisions-none and facts: the row's shape facts (CP1 § 3.5) -----------------


BUILDER_KEY = "row-item:builder:ROW1:r1:claude-opus-5-5"
SEAT_TEXT = "built-by: harness=claude model=claude-opus-5-5 requested=- source=seat round=1"
SEAT_ARGS = ["--round", "1", "--built-by", "claude-opus-5-5", "--harness-label", "claude"]
LEGACY_ENVELOPE_KEY = "row-item:builder:ROW1:r1:gpt-5.6-sol-2026-11"
LEGACY_ENVELOPE_TEXT = (
    "built-by: harness=omp model=gpt-5.6-sol-2026-11 requested=openai-codex/gpt-5.6-sol "
    "source=envelope round=1"
)
NONE_KEY = "row-item:decisions-none:ROW1"


def envelope(tmp_path: Path, name: str = "run-r1.json", **change) -> Path:
    """A lane-result/v1 envelope as scripts/lane_result.py writes one; a None value drops the field."""
    doc = {
        "schema": "lane-result/v1",
        "requested_model": "openai-codex/gpt-5.6-sol",
        "served_model": "gpt-5.6-sol-2026-11",
        "completion_state": "completed",
        "exit_status": 0,
        "output_path": "/s/out.md",
        "handback_path": "/s/handback.md",
        "raw_output_path": "/s/run.events.jsonl",
    }
    doc.update(change)
    doc = {k: v for k, v in doc.items() if v is not None}
    path = tmp_path / name
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def item_notes(db: Path, item: str = "ROW1") -> dict[str, str]:
    """The item's notes by key, less the ``also at`` note the ``item`` fixture's ensure writes."""
    return {
        e.idempotency_key: e.payload.get("text")
        for e in kinds(db, item, "item.note")
        if not e.idempotency_key.startswith("row-item:also-at:")
    }


def facts_of(tmp_path: Path, db: Path, row: str = "ROW1", url: str = URL) -> str:
    proc = run_row_item(tmp_path, db, "facts", row, "--pr", url)
    ok(proc)
    assert proc.stderr == ""
    [line] = proc.stdout.splitlines()
    return line


def facts_line(item: str = "ROW1", builder: int = 0, malformed: int = 0, decided: int = 0,
               none: int = 0, links: int = 0, match: int = 0) -> str:
    return (
        f"facts item={item} builder={builder} builder_malformed={malformed} decided={decided} "
        f"decisions_none={none} pr_links={links} pr_match={match}"
    )


def test_shape_fact_verbs_are_in_the_usage():
    text = MODULE.read_text(encoding="utf-8")
    for line in (
        "    row-item.sh unblock <ID> --by VALUE\n",
        "    row-item.sh builder <ID> --round N (--envelope PATH | --built-by MODEL --harness-label H)\n",
        "    row-item.sh decisions-none <ID>\n",
        "    row-item.sh facts <ID> --pr URL\n",
    ):
        assert line in text


def test_builder_seat_form_writes_one_keyed_note(tmp_path, db, item):
    before = count(db)
    proc = run_row_item(tmp_path, db, "builder", item, *SEAT_ARGS)
    ok(proc)
    assert proc.stdout.splitlines()[0].startswith(f"row-item builder {item}: written=1 revision=")
    assert item_notes(db) == {BUILDER_KEY: SEAT_TEXT}
    assert count(db) == before + 1


def test_builder_envelope_takes_served_and_requested_verbatim(tmp_path, db, item):
    path = envelope(tmp_path)
    ok(run_row_item(tmp_path, db, "builder", item, "--round", "2", "--envelope", str(path)))
    assert item_notes(db) == {
        "row-item:builder:ROW1:r2:gpt-5.6-sol-2026-11": (
            "built-by: harness=omp model=gpt-5.6-sol-2026-11 requested=openai-codex/gpt-5.6-sol "
            "source=envelope round=2"
        )
    }


def test_builder_legacy_envelope_replay_writes_nothing(tmp_path, db, item):
    # Seed historical bytes independently of the current builder implementation.
    ledger(tmp_path, db, "note", "--idempotency-key", LEGACY_ENVELOPE_KEY, item, LEGACY_ENVELOPE_TEXT)
    before = ledger(tmp_path, db, "export-item", item)["data"]
    event_count = count(db)
    assert facts_of(tmp_path, db) == facts_line(builder=1)

    proc = run_row_item(tmp_path, db, "builder", item, "--round", "1",
                        "--envelope", str(envelope(tmp_path)))

    ok(proc)
    assert proc.stdout.splitlines()[0].startswith(f"row-item builder {item}: no-op revision=")
    assert count(db) == event_count
    assert ledger(tmp_path, db, "export-item", item)["data"] == before
    assert item_notes(db)[LEGACY_ENVELOPE_KEY].encode("utf-8") == LEGACY_ENVELOPE_TEXT.encode("utf-8")
    assert facts_of(tmp_path, db) == facts_line(builder=1)


def test_builder_envelope_same_key_with_other_text_is_a_key_conflict(tmp_path, db, item):
    stored = "different legacy note"
    ledger(tmp_path, db, "note", "--idempotency-key", LEGACY_ENVELOPE_KEY, item, stored)
    before = ledger(tmp_path, db, "export-item", item)["data"]
    event_count = count(db)
    assert facts_of(tmp_path, db) == facts_line(malformed=1)

    proc = run_row_item(tmp_path, db, "builder", item, "--round", "1",
                        "--envelope", str(envelope(tmp_path)))

    refused(proc, 3, "row_item_key_conflict")
    assert proc.stderr == f"row_item_key_conflict {LEGACY_ENVELOPE_KEY}\n"
    assert count(db) == event_count
    assert ledger(tmp_path, db, "export-item", item)["data"] == before
    assert item_notes(db) == {LEGACY_ENVELOPE_KEY: stored}
    assert facts_of(tmp_path, db) == facts_line(malformed=1)


def test_builder_envelope_model_with_a_slash_is_encoded_in_the_key(tmp_path, db, item):
    path = envelope(tmp_path, served_model="openai/gpt-5.6-sol")
    ok(run_row_item(tmp_path, db, "builder", item, "--round", "1", "--envelope", str(path)))
    assert list(item_notes(db)) == ["row-item:builder:ROW1:r1:openai%2Fgpt-5.6-sol"]
    assert facts_of(tmp_path, db) == facts_line(builder=1)


@pytest.mark.parametrize(
    "change,name",
    [
        ({"schema": "lane-result/v2"}, "row_item_envelope_not_lane_result"),
        ({"schema": None}, "row_item_envelope_not_lane_result"),
        ({"served_model": None}, "row_item_envelope_no_served_model"),
        ({"served_model": ""}, "row_item_envelope_no_served_model"),
        ({"served_model": 7}, "row_item_envelope_no_served_model"),
        ({"served_model": "gpt 5"}, "row_item_bad_label"),
        ({"requested_model": None}, "row_item_bad_label"),
        ({"requested_model": "-x"}, "row_item_bad_label"),
    ],
    ids=["other-schema", "no-schema", "no-served", "empty-served", "served-not-text",
         "served-outside-grammar", "no-requested", "requested-outside-grammar"],
)
def test_builder_envelope_that_is_not_a_lane_result_refuses_by_name(tmp_path, db, item, change, name):
    before = count(db)
    proc = run_row_item(tmp_path, db, "builder", item, "--round", "1", "--envelope", str(envelope(tmp_path, **change)))
    refused(proc, 2, name)
    assert count(db) == before


@pytest.mark.parametrize("content", [b"not json", b"[1, 2]", b"\xff\xfe", b""], ids=["text", "a-list", "not-utf8", "empty"])
def test_builder_envelope_that_cannot_be_read_refuses(tmp_path, db, item, content):
    path = tmp_path / "bad.json"
    path.write_bytes(content)
    proc = run_row_item(tmp_path, db, "builder", item, "--round", "1", "--envelope", str(path))
    name = "row_item_envelope_not_lane_result" if content == b"[1, 2]" else "row_item_envelope_unreadable"
    refused(proc, 2, name)


def test_builder_envelope_that_is_not_a_file_refuses(tmp_path, db, item):
    for path in (tmp_path / "absent.json", tmp_path):
        refused(
            run_row_item(tmp_path, db, "builder", item, "--round", "1", "--envelope", str(path)),
            2, "row_item_envelope_unreadable",
        )


@pytest.mark.parametrize(
    "args,detail",
    [
        (["--round", "1"], "builder needs --envelope, or --built-by and --harness-label"),
        (["--round", "1", "--built-by", "m"], "builder needs --envelope, or --built-by and --harness-label"),
        (["--round", "1", "--harness-label", "h"], "builder needs --envelope, or --built-by and --harness-label"),
        (["--round", "1", "--envelope", "e.json", "--built-by", "m"], "builder takes --envelope, or --built-by with --harness-label, not both"),
        (["--built-by", "m", "--harness-label", "h"], "builder needs --round"),
    ],
)
def test_builder_forms_do_not_mix(tmp_path, db, args, detail):
    proc = run_row_item(tmp_path, db, "builder", "ROW1", *args)
    refused(proc, 2, "row_item_usage")
    assert proc.stderr == f"row_item_usage -- {detail}\n"
    assert fingerprint(db) == {}


@pytest.mark.parametrize(
    "args,field",
    [
        (["--round", "0", "--built-by", "m", "--harness-label", "h"], "round"),
        (["--round", "01", "--built-by", "m", "--harness-label", "h"], "round"),
        (["--round", "r1", "--built-by", "m", "--harness-label", "h"], "round"),
        (["--round", "1234567890", "--built-by", "m", "--harness-label", "h"], "round"),
        (["--round", "1", "--built-by", "claude opus", "--harness-label", "h"], "built-by"),
        (["--round", "1", "--built-by", "-m", "--harness-label", "h"], "built-by"),
        (["--round", "1", "--built-by", "m", "--harness-label", "h h"], "harness-label"),
    ],
)
def test_builder_grammar_refuses_before_any_read(tmp_path, db, args, field):
    proc = run_row_item(tmp_path, db, "builder", "ROW1", *args)
    refused(proc, 2, "row_item_bad_label")
    assert proc.stderr == f"row_item_bad_label {field}\n"
    assert fingerprint(db) == {}


def test_builder_same_round_and_model_again_writes_nothing(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "builder", item, *SEAT_ARGS))
    before = count(db)
    proc = run_row_item(tmp_path, db, "builder", item, *SEAT_ARGS, harness="other", agent="seat-z")
    ok(proc)
    assert proc.stdout.splitlines()[0].startswith(f"row-item builder {item}: no-op revision=")
    assert count(db) == before


def test_builder_same_round_with_another_model_is_a_second_fact(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "builder", item, *SEAT_ARGS))
    ok(run_row_item(tmp_path, db, "builder", item, "--round", "1", "--envelope", str(envelope(tmp_path))))
    assert sorted(item_notes(db)) == [BUILDER_KEY, "row-item:builder:ROW1:r1:gpt-5.6-sol-2026-11"]
    assert facts_of(tmp_path, db) == facts_line(builder=2)


def test_builder_same_key_with_other_text_is_a_key_conflict(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "builder", item, *SEAT_ARGS))
    before = count(db)
    proc = run_row_item(tmp_path, db, "builder", item, "--round", "1", "--built-by", "claude-opus-5-5", "--harness-label", "other")
    refused(proc, 3, "row_item_key_conflict")
    assert proc.stderr == f"row_item_key_conflict {BUILDER_KEY}\n"
    assert count(db) == before
    assert item_notes(db) == {BUILDER_KEY: SEAT_TEXT}


def test_builder_on_a_legacy_item_writes_the_rm_item(tmp_path, db):
    mint(tmp_path, db, "rm-X", source="legacy/rows.md:1")
    mint(tmp_path, db, "X", source="other/rows.md:1")
    ok(run_row_item(tmp_path, db, "builder", "X", *SEAT_ARGS))
    assert list(item_notes(db, "rm-X")) == ["row-item:builder:rm-X:r1:claude-opus-5-5"]
    assert item_notes(db, "X") == {}


def test_decisions_none_writes_the_attested_empty_form(tmp_path, db, item):
    proc = run_row_item(tmp_path, db, "decisions-none", item)
    ok(proc)
    notes = item_notes(db)
    assert list(notes) == [NONE_KEY]
    module = load_module()
    assert module.decisions_form(notes[NONE_KEY]) == "attested"
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    assert notes[NONE_KEY] == f"none — no material decision this build (builder-attested, transcribed {today})"


def test_decisions_none_a_later_day_is_the_same_fact(tmp_path, db, item):
    ledger(tmp_path, db, "note", "--idempotency-key", NONE_KEY, item, ATTESTED_2000)
    before = count(db)
    proc = run_row_item(tmp_path, db, "decisions-none", item)
    ok(proc)
    assert proc.stdout.splitlines()[0].startswith(f"row-item decisions-none {item}: no-op revision=")
    assert count(db) == before
    assert item_notes(db) == {NONE_KEY: ATTESTED_2000}


@pytest.mark.parametrize("stored", ["not the form", "DECISIONS: " + ATTESTED_2000, DECISION_VALUE])
def test_decisions_none_another_note_under_its_key_is_a_conflict(tmp_path, db, item, stored):
    ledger(tmp_path, db, "note", "--idempotency-key", NONE_KEY, item, stored)
    before = count(db)
    proc = run_row_item(tmp_path, db, "decisions-none", item)
    refused(proc, 3, "row_item_key_conflict")
    assert count(db) == before


def test_facts_of_a_new_item_count_nothing(tmp_path, db, item):
    assert facts_of(tmp_path, db) == facts_line()


def test_facts_count_each_kind(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "builder", item, *SEAT_ARGS))
    ok(run_row_item(tmp_path, db, "decisions-none", item))
    ok(run_row_item(tmp_path, db, "note", item, "--key", "d1", "decided: keep it"))
    ok(run_row_item(tmp_path, db, "note", item, "--key", "d2", "  decided: and this"))
    ledger(tmp_path, db, "note", item, "decided: written by hand, no key of ours")
    ok(run_row_item(tmp_path, db, "link-pr", item, URL2))
    assert facts_of(tmp_path, db) == facts_line(builder=1, decided=3, none=1, links=1, match=0)
    ok(run_row_item(tmp_path, db, "link-pr", item, URL))
    assert facts_of(tmp_path, db) == facts_line(builder=1, decided=3, none=1, links=2, match=1)


def test_facts_pr_match_mixed_case_owner_and_repo(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "link-pr", item, "https://github.com/Acme/Repo/pull/7"))
    assert facts_of(tmp_path, db) == facts_line(links=1, match=1)


def test_facts_pr_match_a_different_repository_is_zero(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "link-pr", item, "https://github.com/acme/other/pull/7"))
    assert facts_of(tmp_path, db) == facts_line(links=1, match=0)


def test_facts_pr_match_a_different_number_is_zero(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "link-pr", item, URL2))
    assert facts_of(tmp_path, db) == facts_line(links=1, match=0)


def test_facts_pr_match_short_target_names_the_same_pr(tmp_path, db, item):
    ledger(tmp_path, db, "link", item, "--rel", "pr", "--target", "acme/repo#7")
    assert facts_of(tmp_path, db) == facts_line(links=1, match=1)


def test_facts_pr_match_non_github_host_matches_only_by_exact_string():
    # a gitlab.com pull form is not a GitHub pull request web address, so
    # mixed-case owner and repository do not match the same path in lower case.
    module = load_module()
    events = [
        {"kind": "item.linked", "payload": {"rel": "pr", "target": "https://gitlab.com/Acme/Repo/pull/7"},
         "idempotency_key": "k"},
    ]
    p = type("P", (), {"item": "ROW1", "events": events})()
    assert module.item_facts(p, "https://gitlab.com/acme/repo/pull/7") == facts_line(links=1, match=0)


@pytest.mark.parametrize(
    "note_key,text",
    [
        (BUILDER_KEY, SEAT_TEXT.replace("built-by", "Built-by")),
        (BUILDER_KEY, SEAT_TEXT.replace("harness=", "harness= ")),
        (BUILDER_KEY, "- " + SEAT_TEXT),
        (BUILDER_KEY, "```\n" + SEAT_TEXT + "\n```"),
        (BUILDER_KEY, SEAT_TEXT + " "),
        (BUILDER_KEY, SEAT_TEXT.replace(" round=1", "")),
        (BUILDER_KEY, SEAT_TEXT.replace("round=1", "round=2")),
        (BUILDER_KEY, SEAT_TEXT.replace("model=claude-opus-5-5", "model=claude-sonnet-5-5")),
        (BUILDER_KEY, SEAT_TEXT.replace("source=seat", "source=hand")),
        (BUILDER_KEY, SEAT_TEXT.replace("requested=-", "requested=-x")),
        (BUILDER_KEY, SEAT_TEXT.replace("harness=claude", "harness=-claude")),
        ("row-item:builder:ROW1:r01:claude-opus-5-5", SEAT_TEXT),
        ("row-item:builder:ROW1:1:claude-opus-5-5", SEAT_TEXT),
        ("row-item:builder:ROW1:r1:claude-opus-5-5:x", SEAT_TEXT),
        ("row-item:builder:ROW1:r1:", SEAT_TEXT),
    ],
    ids=["other-case", "extra-space", "bullet", "fence", "trailing-space", "missing-round",
         "round-not-the-keys", "model-not-the-keys", "source-outside-grammar",
         "requested-outside-grammar", "harness-not-a-label", "key-round-leading-zero",
         "key-round-without-r", "key-extra-part", "key-without-model"],
)
def test_facts_a_near_miss_under_a_builder_key_is_malformed(tmp_path, db, item, note_key, text):
    ledger(tmp_path, db, "note", "--idempotency-key", note_key, item, text)
    assert facts_of(tmp_path, db) == facts_line(malformed=1)


def test_facts_builder_text_under_another_key_or_on_another_item_does_not_count(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "note", item, "--key", "builder", SEAT_TEXT))
    ok(run_row_item(tmp_path, db, "ensure", "ROW2", "--title", "t", "--source", "rows/b.md#ROW2"))
    ok(run_row_item(tmp_path, db, "builder", "ROW2", *SEAT_ARGS))
    ledger(tmp_path, db, "note", "--idempotency-key", BUILDER_KEY, "ROW2", SEAT_TEXT)
    ok(run_row_item(tmp_path, db, "decisions-none", "ROW2"))
    ok(run_row_item(tmp_path, db, "note", "ROW2", "--key", "d", "decided: elsewhere"))
    assert facts_of(tmp_path, db) == facts_line()


@pytest.mark.parametrize(
    "text", ["Decided: x", "decided : x", "- decided: x", "the decided: x"],
    ids=["other-case", "space-before-colon", "bullet", "not-at-the-start"],
)
def test_facts_a_note_not_starting_decided_is_no_decision(tmp_path, db, item, text):
    ok(run_row_item(tmp_path, db, "note", item, "--key", "d1", text))
    assert facts_of(tmp_path, db) == facts_line()


@pytest.mark.parametrize("stored", ["not the form", ATTESTED_2000.replace("none", "None", 1)])
def test_facts_a_malformed_decisions_none_note_is_not_counted(tmp_path, db, item, stored):
    ledger(tmp_path, db, "note", "--idempotency-key", NONE_KEY, item, stored)
    assert facts_of(tmp_path, db) == facts_line()


def test_facts_an_attested_note_under_another_key_is_not_decisions_none(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "note", item, "--key", "none", ATTESTED_2000))
    ledger(tmp_path, db, "note", "--idempotency-key", DECISIONS_KEY, item, "DECISIONS: " + ATTESTED_2000)
    assert facts_of(tmp_path, db) == facts_line()


def test_facts_resolve_the_legacy_item_first(tmp_path, db):
    mint(tmp_path, db, "rm-X", source="legacy/rows.md:1")
    mint(tmp_path, db, "X", source="other/rows.md:1")
    ok(run_row_item(tmp_path, db, "builder", "X", *SEAT_ARGS))
    assert facts_of(tmp_path, db, row="X") == facts_line(item="rm-X", builder=1)


def test_facts_write_nothing(tmp_path, db, item):
    ok(run_row_item(tmp_path, db, "builder", item, *SEAT_ARGS))
    prime_side_files(db)
    before = fingerprint(db)
    facts_of(tmp_path, db)
    assert fingerprint(db) == before


@pytest.mark.parametrize(
    "args,name",
    [
        (["facts", "NOPE", "--pr", URL], "row_item_not_found"),
        (["facts", "ROW1", "--pr", "https://github.com/acme/repo/pull/07"], "row_item_bad_label"),
        (["facts", "ROW1"], "row_item_usage"),
        (["facts", "ROW1", "--pr", URL, "--check"], "row_item_usage"),
        (["facts", "rm-ROW1", "--pr", URL], "row_item_bad_label"),
    ],
    ids=["no-item", "bad-url", "no-pr", "no-check", "derived-id"],
)
def test_facts_every_refusal_is_exit_2(tmp_path, db, item, args, name):
    proc = run_row_item(tmp_path, db, *args)
    refused(proc, 2, name)
    assert proc.stdout == ""


def test_facts_no_database_is_not_found_exit_2_and_creates_nothing(tmp_path, db):
    proc = run_row_item(tmp_path, db, "facts", "ROW1", "--pr", URL)
    refused(proc, 2, "row_item_not_found")
    assert not db.exists()


def test_facts_an_unreadable_database_is_exit_2(tmp_path, db):
    db.write_bytes(b"this is not a database\n" * 256)
    proc = run_row_item(tmp_path, db, "facts", "ROW1", "--pr", URL)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert proc.stderr.startswith("row_item_"), proc.stderr
    assert proc.stdout == ""


def test_file_new_loser_writes_no_relationship(tmp_path, db):
    for ident in ("P1", "P2"):
        mint(tmp_path, db, ident)
    body = body_file(tmp_path)
    args = file_args("ROW1", body, "--new", "--parent", "P1")
    ok(run_row_item(tmp_path, db, *args))
    before = all_events(db)
    ok(run_row_item(tmp_path, db, *args))
    assert all_events(db) == before
    refused(run_row_item(tmp_path, db, *file_args("ROW1", body, "--new", "--parent", "P2")),
            3, "row_item_spec_exists")
    assert all_events(db) == before, "losing intent wrote relationships"
    changed = body_file(tmp_path, BODY + "Changed.\n", name="other.md")
    refused(run_row_item(tmp_path, db, *file_args("ROW1", changed, "--new")),
            3, "row_item_spec_exists")
    assert all_events(db) == before, "file --new overwrote the spec"


@pytest.mark.parametrize("has_spec", [False, True])
def test_file_new_relationship_predicates(tmp_path, db, has_spec):
    mint(tmp_path, db, "P1")
    body = body_file(tmp_path)
    if has_spec:
        ok(run_row_item(tmp_path, db, *file_args("ROW1", body)))
    else:
        mint(tmp_path, db, "ROW1", source="row:ROW1")
    before = all_events(db)
    proc = run_row_item(tmp_path, db, *file_args("ROW1", body, "--new", "--parent", "P1"))
    if has_spec:
        refused(proc, 3, "row_item_spec_exists")
        assert all_events(db) == before, "equal unmarked spec requires exact relationships"
    else:
        ok(proc)
        assert len(specs(db, "ROW1")) == 1
        assert [e.payload["target"] for e in kinds(db, "ROW1", "item.linked")] == ["P1"]


def test_file_new_ensure_minted_other_parent_refuses(tmp_path, db):
    for ident in ("P1", "P2"):
        mint(tmp_path, db, ident)
    ok(run_row_item(tmp_path, db, "ensure", "ROW1", "--title", "t",
                    "--source", "row:ROW1", "--parent", "P1"))
    before = all_events(db)
    refused(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path),
                                                "--new", "--parent", "P2")),
            3, "row_item_spec_exists")
    assert all_events(db) == before, "incompatible relationships acquired another parent"


def test_file_new_refuses_case_only_twin(tmp_path, db):
    mint(tmp_path, db, "JH1c")
    before = all_events(db)
    proc = run_row_item(tmp_path, db, *file_args("JH1C", body_file(tmp_path), "--new"))
    refused(proc, 3, "row_item_case_collision")
    assert proc.stderr == "row_item_case_collision JH1C JH1c\n"
    assert all_events(db) == before, "case-only twin was minted"


def test_file_new_parent_missing_before_mint(tmp_path, db):
    mint(tmp_path, db, "OTHER")
    before = all_events(db)
    refused(run_row_item(tmp_path, db, *file_args("ROW1", body_file(tmp_path),
                                                "--new", "--parent", "ABSENT")),
            3, "row_item_parent_missing")
    assert all_events(db) == before


def test_block_why_state_note_and_repeat(tmp_path, db, item):
    args = ["block", item, "--by", "receipt-123", "--why", "RECEIPT PARKED y"]
    ok(run_row_item(tmp_path, db, *args))
    assert status(tmp_path, db, item)["status"] == "blocked", "receipt did not block item"
    notes = item_notes(db)
    assert notes[f"row-item:block:{item}:receipt-123:note"] == "RECEIPT PARKED y"
    before = all_events(db)
    ok(run_row_item(tmp_path, db, *args))
    assert all_events(db) == before
    refused(run_row_item(tmp_path, db, "block", item, "--by", "receipt-123", "--why", "other"),
            3, "row_item_key_conflict")
    assert all_events(db) == before


@pytest.mark.parametrize("why", ["", "x" * 2001, "a\nb", "<reason>", "x\u200b",
                                  "x ", "e\u0301", "x\x1b", "x\u202e"])
def test_block_why_invalid_before_read(tmp_path, db, monkeypatch, capsys, why):
    module = file_module(tmp_path, monkeypatch)
    calls = []

    class Recording(module.Ledger):
        def call(self, *args, **kwargs):
            calls.append(args)
            return super().call(*args, **kwargs)

    code, _out, err = run_file_main(
        module, monkeypatch, capsys, tmp_path, db, Recording,
        ["block", "ROW1", "--by", "L", "--why", why],
    )
    assert code == 2 and err == "row_item_bad_label why\n"
    assert calls == [], "invalid --why reached a ledger read"


@pytest.mark.parametrize("why", [None, "RECEIPT PARKED y"])
def test_block_loop_managed_keeps_state(tmp_path, db, item, why):
    manage(db, item)
    before = len(kinds(db, item, "item.state"))
    args = ["block", item, "--by", "L"]
    if why is not None:
        args += ["--why", why]
    proc = run_row_item(tmp_path, db, *args)
    ok(proc)
    assert proc.stderr == f"row_item_loop_managed {item} loop-block\n"
    assert len(kinds(db, item, "item.state")) == before, "loop-managed item was blocked"
    if why is not None:
        assert item_notes(db)[f"row-item:block:{item}:L:note"] == why


def test_file_new_resumes_after_marker_without_spec(tmp_path, db, monkeypatch, capsys):
    mint(tmp_path, db, "P1")
    body = body_file(tmp_path)
    args = file_args("ROW1", body, "--new", "--parent", "P1")
    module = file_module(tmp_path, monkeypatch)

    class Interrupted(module.Ledger):
        def spec_set(self, *args):
            raise RuntimeError("stopped after owning marker")

    code, _out, err = run_file_main(
        module, monkeypatch, capsys, tmp_path, db, Interrupted, args)
    assert code == 2
    assert err == "row_item_internal RuntimeError -- stopped after owning marker\n"
    assert specs(db, "ROW1") == []
    assert kinds(db, "P1", "item.note") == []
    assert item_notes(db)["row-item:file-new:ROW1"].startswith("filed --new ")
    ok(run_row_item(tmp_path, db, *args))
    assert len(specs(db, "ROW1")) == 1, "own marker was mistaken for a filed spec"
    assert [e.payload["text"] for e in kinds(db, "P1", "item.note")] == [
        "sub-row ROW1 at row:ROW1"]


def test_file_new_race_redecides_before_writing_loser_links(tmp_path, db, monkeypatch, capsys):
    for ident in ("ROW1", "P1", "P2"):
        mint(tmp_path, db, ident, source=f"row:{ident}")
    body = body_file(tmp_path)
    other = body_file(tmp_path, BODY + "Other intent.\n", name="other.md")
    module = file_module(tmp_path, monkeypatch)
    sends = []

    class Rival(module.Ledger):
        def append_many(self, item, batch, expect):
            if item == "ROW1" and not sends:
                sends.append(batch)
                ok(run_row_item(tmp_path, db, *file_args("ROW1", other, "--new", "--parent", "P2")))
            return super().append_many(item, batch, expect)

    code, _out, err = run_file_main(module, monkeypatch, capsys, tmp_path, db, Rival,
                                    file_args("ROW1", body, "--new", "--parent", "P1"))
    assert code == 3 and "row_item_spec_exists ROW1" in err, "stale loser did not re-decide"
    assert specs(db, "ROW1")[0].payload["body_md"] == BODY + "Other intent.\n"
    assert [e.payload["target"] for e in kinds(db, "ROW1", "item.linked")] == ["P2"]
    assert kinds(db, "P1", "item.note") == [], "loser's parent note landed"


def test_file_new_never_overwrites_spec_after_marker(tmp_path, db, monkeypatch, capsys):
    body = body_file(tmp_path)
    ok(run_row_item(tmp_path, db, *file_args("ROW1", body, "--new")))
    other = body_file(tmp_path, BODY + "Revised.\n", name="other.md")
    ok(run_row_item(tmp_path, db, *file_args("ROW1", other)))
    before = all_events(db)
    refused(run_row_item(tmp_path, db, *file_args("ROW1", body, "--new")),
            3, "row_item_spec_exists")
    assert all_events(db) == before


def test_block_why_uses_one_batch(tmp_path, db, item, monkeypatch, capsys):
    module = file_module(tmp_path, monkeypatch)
    batches = []

    class Recording(module.Ledger):
        def append_many(self, item, batch, expect):
            batches.append(batch)
            return super().append_many(item, batch, expect)

    code, _out, err = run_file_main(
        module, monkeypatch, capsys, tmp_path, db, Recording,
        ["block", item, "--by", "L", "--why", "RECEIPT PARKED y"],
    )
    assert code == 0, err
    assert [[w["kind"] for w in batch] for batch in batches] == [["item.state", "item.note"]], (
        "blocked state and reason were not one atomic batch")


# --- decisions: the ledger reader for a merge the entry made (falls through from the old reader) ---

LEDGER_PR_ITEM = "PRITEM"
LEDGER_CARRIED = "c" * 40
LEDGER_OTHER_HEAD = "e" * 40
DECISION_THIRD = "D1: chose a third way — reversible — acme/repo#7"


def entry_pending_note(head, approved=None, carry=None, pr=7, repo="acme/repo"):
    """(key, text) exactly as the entry's own ``MergePrRecords.write_intent`` writes them."""
    import io
    from types import SimpleNamespace

    scripts = str(ROOT / "scripts")
    sys.path.insert(0, scripts)
    try:
        import merge_pr_records as port  # noqa: PLC0415
    finally:
        sys.path.remove(scripts)
    key = port.RG.records.merge_key(repo, pr, head)
    notes = []
    ledger_side = SimpleNamespace(note=lambda item, text, note_key: notes.append((text, note_key)))
    inner = SimpleNamespace(write_intent=lambda item, merge_key: None)
    wrapper = port.MergePrRecords(inner, read_files=None, ledger=ledger_side, err=io.StringIO())
    wrapper.decisions = lambda item, merge_key: None
    wrapper._pending_bindings[LEDGER_PR_ITEM, key] = (
        LEDGER_PR_ITEM, key, approved, "a,b,c,d,e", "b" * 40, *(carry or ()))
    wrapper.write_intent(LEDGER_PR_ITEM, key)
    (text, note_key), = notes
    assert note_key == f"merge-pr-records:pending:{key}"
    return key, text


def seed_entry_merge(tmp_path, db, head, *, approved=None, carry=None, note=True, intent=True,
                     done=True, link=True, note_item=LEDGER_PR_ITEM, note_key=None,
                     note_harness="merge-pr", note_actor=None, repo="acme/repo", pr=7,
                     link_item=LEDGER_PR_ITEM):
    """What the entry leaves in the ledger: the pull request's link, the pending note, intent, done."""
    _loop, store = lib()
    from ledger import receipts as ledger_receipts  # noqa: PLC0415

    for name in {link_item, note_item}:
        if name not in item_ids(db):
            mint(tmp_path, db, name)
    key, text = entry_pending_note(head, approved, carry, pr, repo)
    fields = {"key": key, "pr": f"https://github.com/{repo.casefold()}/pull/{pr}", "head": head}
    with store.open_ledger(db) as lg:
        if link:
            lg.append(kind="item.linked", item_id=link_item,
                      payload={"rel": "pr", "target": f"https://github.com/{repo}/pull/{pr}"},
                      idempotency_key=f"fx:link:{link_item}:{pr}", harness="fixture")
        if note:
            lg.append(kind="item.note", item_id=note_item, payload={"text": text},
                      idempotency_key=note_key or f"merge-pr-records:pending:{key}",
                      harness=note_harness, actor=note_actor)
        if intent:
            ledger_receipts.write_merge_intent(lg, link_item, fields, harness="review-gate")
        if done:
            ledger_receipts.write_merge_done(lg, link_item, fields, harness="review-gate")
    return key


def doctor_events(module, monkeypatch, edit, item=LEDGER_PR_ITEM):
    """Hand the ledger reader an edited copy of one item's exported events."""
    import copy
    import dataclasses

    real = module.read

    def read(lg, name):
        projection = real(lg, name)
        if name != item:
            return projection
        events = copy.deepcopy(projection.events)
        edit(events)
        return dataclasses.replace(projection, events=events)

    monkeypatch.setattr(module, "read", read)


def seed_ledger_proposals(tmp_path, db, head, approved):
    seed_decision_proposal(tmp_path, db, head, DECISION_OTHER)
    seed_decision_proposal(tmp_path, db, approved, DECISION_VALUE)


def ledger_unbound(decision_rig, db, capsys, **options):
    code, _out, err = decision_main(decision_rig, db, capsys, **options)
    assert code == 3, err
    assert err.startswith("row_item_decisions_unbound ROW1 -- reviewed_head_none: "), err
    assert receipts(db) == []
    return err


@pytest.fixture
def ledger_rig(decision_rig):
    """The old reader answers none (a merge commit without an attempt id)."""
    _module, rig, _head, _approved = decision_rig
    rig.serve(message="t")
    return decision_rig


def test_ledger_reader_not_consulted_when_old_reader_answers(decision_rig, tmp_path, db, capsys, monkeypatch):
    module, _rig, _head, approved = decision_rig
    seed_decision_proposal(tmp_path, db, approved)
    consulted = []
    real = module.ledger_reviewed_head
    monkeypatch.setattr(module, "ledger_reviewed_head", lambda *a: consulted.append(a) or real(*a))
    code, _out, err = decision_main(decision_rig, db, capsys)
    assert code == 0, err
    assert consulted == []
    assert receipts(db)[0].payload == {"text": "DECISIONS: " + DECISION_VALUE}


@pytest.mark.parametrize("status", [0, 1, 2])
def test_ledger_reader_not_consulted_when_old_reader_refuses(ledger_rig, tmp_path, db, capsys, monkeypatch, status):
    module, rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved)
    real_run = module.subprocess.run

    def run(argv, **kwargs):
        if "reviewed-head" in argv:
            return subprocess.CompletedProcess(argv, status, "reviewed_head_none: nothing\n", "")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", run)
    code, _out, err = decision_main(ledger_rig, db, capsys)
    assert code == 2, err
    assert err.startswith("row_item_decisions_reviewed_head_failed ROW1"), err
    assert receipts(db) == []


@pytest.mark.parametrize("stdout", [
    "reviewed_head_failed: x\n", "reviewed_head_none:x\n", " reviewed_head_none: x\n",
    "xreviewed_head_none: x\n", "reviewed_head_none: x\nreviewed_head_none: y\n", "\n",
])
def test_ledger_reader_needs_the_none_line_on_exit_three(ledger_rig, tmp_path, db, capsys, monkeypatch, stdout):
    module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved)
    real_run = module.subprocess.run

    def run(argv, **kwargs):
        if "reviewed-head" in argv:
            return subprocess.CompletedProcess(argv, 3, stdout, "")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", run)
    code, _out, err = decision_main(ledger_rig, db, capsys)
    assert code == 2, err
    assert err.startswith("row_item_decisions_reviewed_head_failed ROW1"), err
    assert receipts(db) == []


@pytest.mark.parametrize("kind", ["direct", "unrelated", "carry"])
def test_entry_merge_resolves_the_approved_head_per_note_version(ledger_rig, tmp_path, db, capsys, kind):
    _module, _rig, head, approved = ledger_rig
    seed_decision_proposal(tmp_path, db, head, DECISION_OTHER)
    seed_decision_proposal(tmp_path, db, approved, DECISION_VALUE)
    seed_decision_proposal(tmp_path, db, LEDGER_CARRIED, DECISION_THIRD)
    carry = ("docs", LEDGER_CARRIED, "e" * 64) if kind == "carry" else None
    seed_entry_merge(tmp_path, db, head, approved=None if kind == "direct" else approved, carry=carry)
    expected = DECISION_OTHER if kind == "direct" else DECISION_VALUE
    code, _out, err = decision_main(ledger_rig, db, capsys, expected)
    assert code == 0, err
    assert receipts(db)[0].payload == {"text": "DECISIONS: " + expected}


def test_entry_merge_check_reads_and_writes_nothing(ledger_rig, tmp_path, db, capsys):
    _module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved)
    before = count(db)
    code, out, err = decision_main(ledger_rig, db, capsys, check=True)
    assert code == 0, err
    assert "check would-write=1" in out
    assert count(db) == before


def test_hand_confirmed_merge_has_no_pending_note_and_is_unbound(ledger_rig, tmp_path, db, capsys):
    _module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved, note=False)
    before = count(db)
    code, _out, err = decision_main(ledger_rig, db, capsys, DECISION_OTHER)
    assert code == 3, err
    assert err.startswith("row_item_decisions_unbound ROW1 -- reviewed_head_none: "), err
    assert receipts(db) == []
    assert count(db) == before


@pytest.mark.parametrize("missing", [dict(done=False), dict(intent=False, done=False)],
                         ids=["no-done", "no-records"])
def test_pending_note_without_merge_done_is_unbound(ledger_rig, tmp_path, db, capsys, missing):
    _module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved, **missing)
    ledger_unbound(ledger_rig, db, capsys)


def test_no_item_links_the_pull_request_is_unbound(ledger_rig, tmp_path, db, capsys):
    _module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved, link=False, intent=False, done=False)
    ledger_unbound(ledger_rig, db, capsys)


def test_two_items_linking_the_pull_request_are_unbound(ledger_rig, tmp_path, db, capsys):
    _module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved)
    mint(tmp_path, db, "PRITEM2")
    _loop, store = lib()
    with store.open_ledger(db) as lg:
        lg.append(kind="item.linked", item_id="PRITEM2", payload={"rel": "pr", "target": URL},
                  idempotency_key="fx:link:second", harness="fixture")
    err = ledger_unbound(ledger_rig, db, capsys)
    assert "more than one item" in err


@pytest.mark.parametrize("case", ["other-item", "other-head", "other-pr"])
def test_pending_note_for_another_item_head_or_pull_request_is_unbound(ledger_rig, tmp_path, db, capsys, case):
    _module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    if case == "other-item":
        seed_entry_merge(tmp_path, db, head, approved=approved, note_item="OTHER")
    else:
        seed_entry_merge(tmp_path, db, head, approved=approved, note=False)
        other = dict(head=LEDGER_OTHER_HEAD, pr=7) if case == "other-head" else dict(head=head, pr=8)
        seed_entry_merge(tmp_path, db, other["head"], approved=approved, pr=other["pr"],
                         link=False, intent=False, done=False)
    ledger_unbound(ledger_rig, db, capsys)


def _extra_field(events):
    for event in events:
        if event["kind"] == "item.note":
            event["payload"]["extra"] = "x"


def _version_two(events):
    for event in events:
        if event["kind"] == "item.note":
            event["payload_version"] = 2


def _wrong_kind(events):
    for event in events:
        if event["kind"] == "item.note":
            event["kind"] = "item.progress"


@pytest.mark.parametrize("case", ["harness", "actor", "extra-field", "payload-version", "kind"])
def test_pending_note_with_a_bad_envelope_is_unbound(ledger_rig, tmp_path, db, capsys, monkeypatch, case):
    module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seeds = {"harness": dict(note_harness="not-merge-pr"), "actor": dict(note_actor="seat-x")}
    seed_entry_merge(tmp_path, db, head, approved=approved, **seeds.get(case, {}))
    edits = {"extra-field": _extra_field, "payload-version": _version_two, "kind": _wrong_kind}
    if case in edits:
        doctor_events(module, monkeypatch, edits[case])
    ledger_unbound(ledger_rig, db, capsys)


def test_pending_note_sits_on_the_pull_request_item_not_the_closing_item(ledger_rig, tmp_path, db, capsys):
    _module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved)
    assert [e for e in kinds(db, "ROW1", "item.note") if "pending" in e.idempotency_key] == []
    assert len(kinds(db, LEDGER_PR_ITEM, "item.note")) == 1
    code, _out, err = decision_main(ledger_rig, db, capsys)
    assert code == 0, err
    assert receipts(db)[0].payload == {"text": "DECISIONS: " + DECISION_VALUE}


@pytest.mark.parametrize("kind", ["review.merge-intent", "review.merge-done"])
def test_merge_record_whose_head_differs_is_unbound(ledger_rig, tmp_path, db, capsys, monkeypatch, kind):
    module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved)

    def edit(events):
        for event in events:
            if event["kind"] == kind:
                event["payload"]["head"] = LEDGER_OTHER_HEAD

    doctor_events(module, monkeypatch, edit)
    ledger_unbound(ledger_rig, db, capsys)


def _drop_intent(events):
    events[:] = [e for e in events if e["kind"] != "review.merge-intent"]


def _duplicate_done(events):
    done = next(e for e in events if e["kind"] == "review.merge-done")
    events.append({**done, "id": done["id"] + 1000, "idempotency_key": "fx:second-done"})


def _duplicate_intent(events):
    intent = next(e for e in events if e["kind"] == "review.merge-intent")
    events.append({**intent, "id": intent["id"] + 1000, "idempotency_key": "fx:second-intent"})


def _done_first(events):
    events.sort(key=lambda e: e["kind"] != "review.merge-done")


@pytest.mark.parametrize("edit", [_drop_intent, _duplicate_done, _duplicate_intent, _done_first],
                         ids=["done-without-intent", "duplicate-done", "duplicate-intent", "done-before-intent"])
def test_merge_done_without_intent_or_a_duplicate_is_unbound(ledger_rig, tmp_path, db, capsys, monkeypatch, edit):
    module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved)
    doctor_events(module, monkeypatch, edit)
    ledger_unbound(ledger_rig, db, capsys)


def test_mixed_case_pr_binds_the_entry_note(ledger_rig, tmp_path, db, capsys):
    _module, _rig, head, approved = ledger_rig
    seed_decision_proposal(tmp_path, db, approved, ATTESTED_2000)
    seed_entry_merge(tmp_path, db, head, approved=approved)
    code, _out, err = decision_main(ledger_rig, db, capsys, ATTESTED_2000, pr="Acme/Repo#7")
    assert code == 0, err
    assert receipts(db)[0].payload == {"text": "DECISIONS: " + ATTESTED_2000}


def test_ledger_answer_is_read_once_across_a_stale_retry(ledger_rig, tmp_path, db, capsys, monkeypatch):
    module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved)
    reads = []
    real = module.read

    def counting(lg, name):
        reads.append(name)
        return real(lg, name)

    monkeypatch.setattr(module, "read", counting)
    hook = hook_file(tmp_path, ledger_cmd(db, "note", "ROW1", "interleaved"), once=True)
    monkeypatch.setenv("ROW_ITEM_TEST_HOOK", str(hook))
    code, _out, err = decision_main(ledger_rig, db, capsys)
    assert code == 0, err
    assert reads.count("ROW1") >= 2, "the retry must re-read the closing item"
    assert reads.count(LEDGER_PR_ITEM) == 1, "the retry must reuse the one ledger answer"
    assert len(receipts(db)) == 1


def test_a_verb_that_does_not_fall_through_leaves_the_records_module_unimported(
        decision_rig, tmp_path, db, capsys, monkeypatch):
    _module, rig, head, approved = decision_rig
    monkeypatch.delitem(sys.modules, "merge_pr_records", raising=False)
    module = file_module(tmp_path, monkeypatch)
    assert "merge_pr_records" not in sys.modules, "loading row_item must not import the entry's records"
    monkeypatch.setattr(module, "REVIEWED_HEAD_READER", rig.scripts / "review_receipts.py")
    seed_decision_proposal(tmp_path, db, approved)
    args = ["decisions", "ROW1", "--value", DECISION_VALUE, "--pr", "acme/repo#7",
            "--receipts", str(rig.store), "--head", head, "--db", str(db),
            "--harness", "test", "--agent", "seat-a"]
    assert module.main(args) == 0, capsys.readouterr().err
    assert "merge_pr_records" not in sys.modules, "an old-reader answer must not import the entry's records"


@pytest.mark.parametrize("case", ["lookup-exit", "lookup-timeout", "export", "loader"])
def test_unreadable_ledger_is_a_failure_never_unbound(ledger_rig, tmp_path, db, capsys, monkeypatch, case):
    module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    seed_entry_merge(tmp_path, db, head, approved=approved)
    real_run = module.subprocess.run

    def run(argv, **kwargs):
        if any(str(part).endswith("row_pr_link.py") for part in argv):
            if case == "lookup-timeout":
                raise subprocess.TimeoutExpired(argv, 1)
            return subprocess.CompletedProcess(argv, 3, "", "pr_item_lookup_failed\n")
        return real_run(argv, **kwargs)

    if case.startswith("lookup"):
        monkeypatch.setattr(module.subprocess, "run", run)
        name = "row_item_decisions_ledger_reader_failed"
    elif case == "export":
        real_read = module.read

        def read(lg, item):
            if item == LEDGER_PR_ITEM:
                raise module.Refusal(module.EXIT_USAGE, "row_item_read_failed", item)
            return real_read(lg, item)

        monkeypatch.setattr(module, "read", read)
        name = "row_item_read_failed"
    else:
        def load():
            raise RuntimeError("vendored drift")

        monkeypatch.setattr(module, "load_merge_records", load)
        name = "row_item_decisions_ledger_reader_failed"
    code, _out, err = decision_main(ledger_rig, db, capsys)
    assert code == 2, err
    assert err.startswith(name + " "), err
    assert receipts(db) == []


def test_note_mode_outside_direct_unrelated_carry_is_refused(ledger_rig, tmp_path, db, capsys, monkeypatch):
    _module, _rig, head, approved = ledger_rig
    seed_ledger_proposals(tmp_path, db, head, approved)
    key = seed_entry_merge(tmp_path, db, head, approved=approved)
    import merge_pr_records as port  # noqa: PLC0415

    monkeypatch.setattr(port, "pending_context",
                        lambda event, item, note_key: port.PendingContext(3, key, "future", approved))
    err = ledger_unbound(ledger_rig, db, capsys)
    assert "unknown mode" in err
