"""Synthetic several-item runs over the real ledger CLI and single-item loop."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

from conftest import HELPER, SKILL, Env

WAVE = SKILL / "work_wave.py"
A, B, C, D, X = "multi-a", "multi-b", "multi-c", "multi-d", "multi-x"
SOLO = "solo-reference"

RUNNER = '''#!{python}
import json, os, subprocess, sys
from pathlib import Path

action, item = sys.argv[1], sys.argv[2]
card = json.load(sys.stdin)
assert card["item_id"] == item, card
state = Path(os.environ["MULTI_STATE"])
state.mkdir(exist_ok=True)
head = state / (item + ".head")
review = state / (item + ".review")
merged = state / (item + ".merged")
pr = "https://example.invalid/synthetic/pull/" + item
record = {{"action": action, "item": item, "operation_key": card.get("operation_key")}}
with open(os.environ["MULTI_RUNNER_LOG"], "a") as fh:
    fh.write(json.dumps(record, sort_keys=True) + "\\n")

if os.environ.get("FAIL_AT") == action + ":" + item:
    print("synthetic failure on " + item, file=sys.stderr)
    sys.exit(7)
if action == "pr":
    print(json.dumps({{"pr": pr if head.exists() else None,
                      "head": head.read_text() if head.exists() else None,
                      "merged": merged.exists()}}))
elif action == "build":
    value = "head-" + item
    head.write_text(value)
    print(json.dumps({{"pr": pr, "head": value}}))
elif action == "review":
    value = card["review_head"]
    review.write_text(json.dumps({{"verdict": "pass", "head": value}}))
    print(review.read_text())
elif action == "review-state":
    print(review.read_text() if review.exists()
          else json.dumps({{"verdict": None, "head": None}}))
elif action == "merge":
    merged.touch()
    reopen = os.environ.get("REOPEN_ON_MERGE", "")
    if reopen and reopen.split(":")[0] == item:
        subprocess.run([sys.executable, os.environ["WORK_LEDGER"], "--json", "state",
                        reopen.split(":")[1], "--status", "open"],
                       check=True, capture_output=True)
    print(json.dumps({{"pr": pr, "merged": True, "outcome": "merged " + item}}))
else:
    sys.exit(9)
'''

LOOP = '''#!{python}
import json, os, sys, time
from pathlib import Path

sys.path.insert(0, {skill!r})
import work_loop

argv = sys.argv[1:]
verb = next((name for name in ("run", "next") if name in argv), None)
item = argv[argv.index(verb) + 1] if verb else "-"
span = Path(os.environ["MULTI_SPAN_LOG"])
barrier = int(os.environ.get("MULTI_BARRIER", "0"))
if verb == "run":
    with span.open("a") as fh:
        fh.write("start " + item + "\\n")
    if barrier:
        marker = span.parent / ("started-" + item)
        marker.touch()
        deadline = time.monotonic() + 10
        while len(list(span.parent.glob("started-*"))) < barrier:
            if time.monotonic() >= deadline:
                raise RuntimeError("concurrency barrier timed out")
            time.sleep(0.01)

_refresh = work_loop.refresh_card
def counted(refresh_item, db, card_md):
    with open(os.environ["MULTI_REFRESH_LOG"], "a") as fh:
        fh.write(refresh_item + "\\n")
    return _refresh(refresh_item, db, card_md)
work_loop.refresh_card = counted
with open(os.environ["MULTI_CALL_LOG"], "a") as fh:
    fh.write(json.dumps(argv) + "\\n")
code = work_loop.main(argv)
if verb == "run":
    with span.open("a") as fh:
        fh.write("end " + item + "\\n")
sys.exit(code)
'''


def make_env(tmp: Path) -> Env:
    tmp.mkdir(parents=True, exist_ok=True)
    env = Env(tmp)
    runner = tmp / "multi-runner"
    runner.write_text(RUNNER.format(python=sys.executable))
    runner.chmod(0o755)
    loop = tmp / "multi-loop"
    loop.write_text(LOOP.format(python=sys.executable, skill=str(SKILL)))
    loop.chmod(0o755)
    env.env.update(
        {
            "WORK_RUNNER": str(runner),
            "WORK_LOOP": str(loop),
            "MULTI_STATE": str(tmp / "state"),
            "MULTI_RUNNER_LOG": str(tmp / "runner-calls.jsonl"),
            "MULTI_REFRESH_LOG": str(tmp / "refresh.log"),
            "MULTI_CALL_LOG": str(tmp / "calls.jsonl"),
            "MULTI_SPAN_LOG": str(tmp / "spans.log"),
        }
    )
    return env


def lines(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


def records(path: Path) -> list[dict]:
    return [json.loads(line) for line in lines(path)]


def calls(env: Env) -> list[list[str]]:
    return [json.loads(line) for line in lines(env.tmp / "calls.jsonl")]


def started(env: Env) -> list[str]:
    return [argv[argv.index("run") + 1] for argv in calls(env) if "run" in argv]


def refreshes(env: Env) -> list[str]:
    return lines(env.tmp / "refresh.log")


def runner_calls(env: Env) -> list[dict]:
    return records(env.tmp / "runner-calls.jsonl")


def run_many(env: Env, *args: str, expect: int = 0, **extra: str) -> dict:
    proc = subprocess.run(
        [sys.executable, str(WAVE), *args],
        env=dict(env.env, **extra),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == expect, (proc.returncode, proc.stdout, proc.stderr)
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


def setup_item(env: Env, item: str) -> None:
    env.new_item(item)
    env.elect_merge(item, env.utterance())


def normalize_value(value, item: str):
    if isinstance(value, dict):
        return {
            key: (
                "<event>"
                if key.endswith("_event_id") or key == "quote_ref"
                else f"{value['operation']}-<anchor>"
                if key == "operation_id"
                else normalize_value(child, item)
            )
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [normalize_value(child, item) for child in value]
    return value.replace(item, "<item>") if isinstance(value, str) else value


def normalized(env: Env, item: str) -> list[tuple[str, dict]]:
    return [
        # A lease stamp is wall-clock time, never part of the loop's shape.
        (event.kind, normalize_value({k: v for k, v in event.payload.items() if k != "expires_at"}, item))
        for event in env.events()
        if event.item_id == item
    ]


def solo_reference(tmp: Path) -> list[tuple[str, dict]]:
    ref = make_env(tmp / "solo")
    setup_item(ref, SOLO)
    card = ref.tmp / "cards" / f"{SOLO}.card.md"
    out = ref.work("run", SOLO, "--card-md", str(card))
    assert out["data"]["stopped_at"] == "done"
    assert "status: closed" in card.read_text()
    return normalized(ref, SOLO)


def three_items(env: Env) -> None:
    env.new_item(X, "Blocker that stays open")
    setup_item(env, A)
    setup_item(env, B)
    setup_item(env, C)
    env.ledger("state", C, "--status", "blocked", "--blocked-by", X)


def rows_by_item(out: dict) -> dict[str, dict]:
    return {row["item"]: row for row in out["data"]["items"]}


def test_independent_items_match_single_item_loop_and_blocked_item_never_starts(tmp_path):
    reference = solo_reference(tmp_path)
    env = make_env(tmp_path / "many")
    three_items(env)
    before_ids = {event.id for event in env.events()}
    before_c = normalized(env, C)
    before_x = normalized(env, X)
    summary = env.tmp / "summary.txt"

    out = run_many(
        env,
        "run",
        A,
        B,
        C,
        "--card-dir",
        str(env.tmp / "cards"),
        "--summary",
        str(summary),
        MULTI_BARRIER="2",
    )
    rows = rows_by_item(out)

    assert normalized(env, A) == reference
    assert normalized(env, B) == reference
    assert normalized(env, C) == before_c
    assert normalized(env, X) == before_x
    assert sorted(started(env)) == [A, B]
    assert sorted(refreshes(env)) == [A, B]
    assert rows[C]["final"] == "blocked"
    assert rows[C]["blockers"] == [X]
    assert rows[C]["started"] is False

    appended = [event for event in env.events() if event.id not in before_ids]
    assert appended
    assert {event.item_id for event in appended} == {A, B}
    for event in appended:
        other = B if event.item_id == A else A
        assert other not in json.dumps(event.payload), (event.item_id, event.kind, event.payload)

    assert [row["item"] for row in out["data"]["items"]] == [A, B, C]
    assert [row["final"] for row in out["data"]["items"]] == ["done", "done", "blocked"]
    for item in (A, B):
        assert rows[item]["pr"] == f"https://example.invalid/synthetic/pull/{item}"
        assert "status: closed" in (env.tmp / "cards" / f"{item}.card.md").read_text()
    assert not (env.tmp / "cards" / f"{C}.card.md").exists()
    assert summary.read_text().splitlines() == out["data"]["summary"]
    assert out["data"]["summary"][0].startswith(f"{A}\tdone\t")
    assert out["data"]["summary"][2].startswith(f"{C}\tblocked\t-\t")

    spans = lines(env.tmp / "spans.log")
    assert set(spans[:2]) == {f"start {A}", f"start {B}"}
    assert all(line.startswith("end ") for line in spans[2:])

    effects = [row for row in runner_calls(env) if row["action"] in {"build", "review", "merge"}]
    assert Counter((row["item"], row["action"]) for row in effects) == Counter(
        (item, action) for item in (A, B) for action in ("build", "review", "merge")
    )
    for row in effects:
        assert row["operation_key"] and f":{row['item']}:" in row["operation_key"]
    assert env.ping_calls() == []

    before_rerun = list(runner_calls(env))
    rerun = run_many(env, "run", A, B)
    assert [row["final"] for row in rerun["data"]["items"]] == ["done", "done"]
    assert runner_calls(env) == before_rerun
    env.ledger("verify")


def test_card_dir_refuses_unsafe_item_paths_without_affecting_sibling(tmp_path):
    env = make_env(tmp_path)
    card_dir = env.tmp / "cards"
    card_dir.mkdir()
    absolute = str(env.tmp / "absolute-escape")
    relative = "../relative-escape"
    separator = "nested/separator-escape"
    symlink = "symlink-escape"
    unsafe = (absolute, relative, separator, symlink)
    for item in (*unsafe, A):
        setup_item(env, item)
    before = {item: normalized(env, item) for item in unsafe}
    symlink_target = env.tmp / "symlink-target.card.md"
    (card_dir / f"{symlink}.card.md").symlink_to(symlink_target)

    out = run_many(env, "run", *unsafe, A, "--card-dir", str(card_dir))
    rows = rows_by_item(out)

    assert rows[A]["final"] == "done"
    assert refreshes(env) == [A]
    for item in unsafe:
        assert rows[item]["final"] == "refused"
        assert rows[item]["started"] is False
        assert normalized(env, item) == before[item]
    for item in (absolute, relative, separator):
        assert rows[item]["reason"].startswith("unsafe item id for --card-dir:")
    assert rows[symlink]["reason"] == f"card path for {symlink!r} resolves outside --card-dir"
    assert not Path(f"{absolute}.card.md").exists()
    assert not (env.tmp / "relative-escape.card.md").exists()
    assert not (card_dir / "nested" / "separator-escape.card.md").exists()
    assert not symlink_target.exists()


def test_a_failing_item_does_not_change_other_outcomes(tmp_path):
    reference = solo_reference(tmp_path)
    env = make_env(tmp_path / "many")
    setup_item(env, A)
    setup_item(env, B)
    setup_item(env, D)

    out = run_many(env, "run", B, A, D, "--jobs", "2", FAIL_AT=f"review:{B}")
    rows = rows_by_item(out)

    assert rows[B]["final"] == "failed"
    assert "runner review exited 7" in rows[B]["reason"]
    assert rows[A]["final"] == rows[D]["final"] == "done"
    assert normalized(env, A) == normalized(env, D) == reference
    assert sorted(refreshes(env)) == [A, D]
    assert sorted(started(env)) == [A, B, D]


def test_item_unblocked_mid_run_waits_for_next_invocation(tmp_path):
    env = make_env(tmp_path)
    setup_item(env, A)
    setup_item(env, C)
    env.ledger("state", C, "--status", "blocked", "--blocked-by", A)
    before_c = len(normalized(env, C))

    out = run_many(env, "run", A, C, REOPEN_ON_MERGE=f"{A}:{C}")

    assert rows_by_item(out)[A]["final"] == "done"
    assert rows_by_item(out)[C]["started"] is False
    assert started(env) == [A]
    assert [kind for kind, _ in normalized(env, C)][before_c:] == ["item.state"]


def test_hold_is_item_local_and_summary_uses_each_final_step(tmp_path):
    env = make_env(tmp_path)
    setup_item(env, A)
    env.new_item(B)

    out = run_many(env, "run", A, B)
    rows = rows_by_item(out)

    assert rows[A]["final"] == "done"
    assert rows[B]["final"] == "held"
    assert rows[A]["pr"].endswith(A)
    assert rows[B]["pr"].endswith(B)
    assert out["data"]["summary"][0].startswith(f"{A}\tdone\t")
    assert out["data"]["summary"][1].startswith(f"{B}\theld\t")
    assert refreshes(env) == [A]
    assert len(env.ping_calls()) == 1


def test_pool_size_environment_override_and_usage_errors(tmp_path):
    env = make_env(tmp_path)
    setup_item(env, A)
    assert run_many(env, "run", A, WORK_WAVE_JOBS="2")["data"]["jobs"] == 2
    assert run_many(env, "run", A, "--jobs", "5", WORK_WAVE_JOBS="2")["data"]["jobs"] == 5
    assert run_many(env, "run", A)["data"]["jobs"] == 3
    assert "jobs must be" in run_many(env, "run", A, "--jobs", "0", expect=2)["error"]
    run_many(env, "run", expect=2)


def test_file_guards_cover_the_several_item_helper():
    from test_skill_guards import own_files

    names = {path.name for path in own_files()}
    assert {"work_wave.py", "work_loop.py"} <= names
    assert HELPER.parent == WAVE.parent


STUB = '''#!{python}
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["STUB_ARGV_LOG"], "a") as fh:
    fh.write(json.dumps(argv) + "\\n")
verb = "run" if "run" in argv else "next"
item = argv[argv.index(verb) + 1]
card = {{"item_id": item, "links": [], "blockers": [], "status": "closed"}}
data = {{"item": item, "reason": "stub", "card": card, "steps": [],
         "stopped_at" if verb == "run" else "step": "done"}}
if os.environ.get("STUB_WRONG") == item:
    data["item"] = card["item_id"] = "someone-else"
print(json.dumps({{"ok": True, "data": data}}))
'''


def stub_env(tmp_path: Path, items: tuple[str, ...]) -> Env:
    env = make_env(tmp_path)
    stub = env.tmp / "stub-loop"
    stub.write_text(STUB.format(python=sys.executable))
    stub.chmod(0o755)
    env.env.update({"WORK_LOOP": str(stub), "STUB_ARGV_LOG": str(env.tmp / "stub-argv.jsonl")})
    for item in items:
        env.new_item(item)
    return env


def test_merge_scope_and_item_id_reach_each_child_process(tmp_path):
    env = stub_env(tmp_path, (A, B))
    out = run_many(env, "run", A, B, "--merge-scope", "standing-boilerplate")
    runs = records(env.tmp / "stub-argv.jsonl")
    assert len(runs) == 2
    assert {argv[argv.index("run") + 1] for argv in runs} == {A, B}
    for argv in runs:
        assert argv[argv.index("--merge-scope") + 1] == "standing-boilerplate"
    assert [row["final"] for row in out["data"]["items"]] == ["done", "done"]


def test_duplicate_item_starts_one_child_and_has_one_summary_line(tmp_path):
    env = stub_env(tmp_path, (A, B))

    out = run_many(env, "run", A, A, B)
    runs = records(env.tmp / "stub-argv.jsonl")

    assert [argv[argv.index("run") + 1] for argv in runs].count(A) == 1
    assert [row["item"] for row in out["data"]["items"]] == [A, B]
    assert sum(line.startswith(f"{A}\t") for line in out["data"]["summary"]) == 1


def test_unwritable_summary_reports_after_items_run_once(tmp_path):
    env = stub_env(tmp_path, (A,))
    unwritable = tmp_path / "summary-is-a-directory"
    unwritable.mkdir()

    proc = subprocess.run(
        [sys.executable, str(WAVE), "run", A, "--summary", str(unwritable)],
        env=env.env,
        capture_output=True,
        text=True,
        check=False,
    )
    out = json.loads(proc.stdout)
    runs = records(env.tmp / "stub-argv.jsonl")

    assert proc.returncode == 3
    assert out["data"]["summary"] == [f"{A}\tdone\t-\tstub"]
    assert [argv[argv.index("run") + 1] for argv in runs] == [A]
    assert len(proc.stderr.splitlines()) == 1
    assert proc.stderr.startswith("work_wave: summary write failed:")
    assert "Traceback" not in proc.stderr


def test_child_envelope_for_another_item_fails_only_that_item(tmp_path):
    env = stub_env(tmp_path, (A, B))
    rows = rows_by_item(run_many(env, "run", A, B, STUB_WRONG=B))
    assert rows[A]["final"] == "done"
    assert rows[B]["final"] == "failed"
    assert rows[B]["reason"] == f"envelope names someone-else, not {B}"


def import_wave():
    spec = importlib.util.spec_from_file_location("work_wave_under_test", WAVE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_truncated_ready_set_is_refused_before_any_child_starts(tmp_path, monkeypatch, capsys):
    module = import_wave()
    ledger_stub = tmp_path / "ledger-stub"
    ledger_stub.write_text(
        "import json\n"
        "print(json.dumps({'ok': True, 'data': {'items': [{'item_id': 'r-1'}],"
        " 'limit': 1, 'truncated': True}}))\n"
    )
    monkeypatch.setattr(module, "LEDGER", ledger_stub)
    child_calls = []
    monkeypatch.setattr(module, "call_loop", lambda args, db: child_calls.append(args) or (0, None, ""))
    assert module.main(["--db", str(tmp_path / "unused.db"), "run", "r-1"]) == 3
    assert json.loads(capsys.readouterr().out)["error"].startswith("ledger ready truncated")
    assert child_calls == []


def test_oserror_is_confined_to_its_item(monkeypatch):
    module = import_wave()
    monkeypatch.setattr(module, "ready_set", lambda db: {A, B})

    def child(args, db):
        if args[1] == B:
            raise OSError("helper missing")
        item = args[1]
        return 0, {"ok": True, "data": {
            "item": item, "stopped_at": "done", "card": {"item_id": item}
        }}, ""

    monkeypatch.setattr(module, "call_loop", child)
    rows = {row["item"]: row for row in module.wave([A, B], None, jobs=2)["items"]}
    assert rows[A]["final"] == "done"
    assert rows[B]["final"] == "failed"
    assert rows[B]["reason"] == "helper missing"
