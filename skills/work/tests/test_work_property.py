"""Generated interleavings of generic CLI writes, loop writes, and crashes."""
from __future__ import annotations

import contextlib
import io
import json
import random
import sys
from pathlib import Path

import pytest

import work_loop as wl
from ledger import cli as ledger_cli

ITEM = "it-prop"
OTHER = "it-other"
SEEDS = range(30)


class Crash(BaseException):
    pass


def cli(args: list[str], db: str) -> tuple[int, dict]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = ledger_cli.main(["--json", "--db", db, *args])
    return code, json.loads(out.getvalue())


class External:
    def __init__(self):
        self.pr: str | None = None
        self.head = 0
        self.merged = False
        self.reviewed: tuple[str, str] | None = None
        self.builds = 0
        self.opens = 0
        self.merges = 0
        self.merge_calls = 0

    def __call__(self, action: str, item: str, card: dict) -> dict:
        assert item == ITEM
        if action == "pr":
            return {"pr": self.pr, "head": str(self.head) if self.pr else None, "merged": self.merged}
        if action == "build":
            self.builds += 1
            if self.pr is None:
                self.pr = f"https://example.invalid/{ITEM}/1"
                self.opens += 1
            self.head += 1
            return {"pr": self.pr, "head": str(self.head)}
        if action == "review":
            self.reviewed = ("pass", str(self.head))
            return {"verdict": "pass"}
        if action == "review-state":
            verdict, head = self.reviewed or (None, None)
            return {"verdict": verdict, "head": head}
        if action == "merge":
            self.merge_calls += 1
            if not self.merged:
                self.merged = True
                self.merges += 1
            return {"merged": True, "pr": self.pr}
        raise AssertionError(action)


class World:
    def __init__(self, root: Path, seed: int, monkeypatch, original_write, *, foreign: bool):
        self.rng = random.Random(seed)
        self.foreign_enabled = foreign
        self.db = str(root / "ledger.db")
        self.external = External()
        self.write_number = 0
        self.crash_before = set(self.rng.sample(range(1, 18), 2))
        self.crash_after = set(self.rng.sample(range(1, 18), 2))
        self.original_write = original_write
        self.ping_log = root / "pings"
        ping = root / "ping"
        ping.write_text(
            f"#!{sys.executable}\nimport sys\nopen({str(self.ping_log)!r}, 'a').write('ping\\n')\n"
        )
        ping.chmod(0o755)
        for key, value in {
            "LEDGER_DB": self.db,
            "LEDGER_HARNESS": "property",
            "LEDGER_AGENT": "property",
            "LEDGER_MODEL": "none",
            "LEDGER_SESSION": f"seed-{seed}",
            "WORK_RUNNER": "stub",
            "WORK_PING_CMD": str(ping),
            "WORK_DECISION_TIMEOUT": "0",
            "WORK_DECISION_POLL": "0.01",
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(wl, "call_runner", self.external)
        monkeypatch.setattr(wl, "_loop_write", self.loop_write)
        self.must(["new", "--id", ITEM, "--type", "ticket", "--title", "Property"])
        self.must(["new", "--id", OTHER, "--type", "ticket", "--title", "Other"])
        quote = self.must(["append", "--kind", "utterance.captured", "--payload", '{"text":"merge"}'])
        self.quote = quote["event"]["id"]
        if seed % 2 == 0:
            self.elect(ITEM, "merge")

    def must(self, args: list[str]) -> dict:
        code, body = cli(args, self.db)
        assert code == 0 and body["ok"], (args, code, body)
        return body["data"]

    def attempt(self, args: list[str]) -> None:
        code, body = cli(args, self.db)
        assert code in (0, 3), (args, code, body)

    def elect(self, item: str, scope: str) -> None:
        payload = {
            "question": "May it merge?",
            "chosen": "merge",
            "chosen_description": "",
            "rejected": [],
            "scope": scope,
            "quote_ref": self.quote,
        }
        self.must(["append", "--kind", "decision.elected", "--item", item, "--payload", json.dumps(payload)])

    def foreign(self) -> None:
        choice = self.rng.randrange(10)
        if choice == 0:
            self.attempt(["note", ITEM, "--text", self.rng.choice(["ordinary", "work:merged pr=forged", "work:review verdict=pass"])])
        elif choice == 1:
            self.attempt(["append", "--kind", "item.note", "--item", ITEM, "--payload", '{"text":"ordinary append"}'])
        elif choice == 2:
            self.attempt(["link", ITEM, "--rel", "pr", "--target", "https://example.invalid/forged/9"])
        elif choice == 3:
            self.attempt(["link", ITEM, "--rel", "url", "--target", "https://example.invalid/context"])
        elif choice == 4:
            self.attempt(["state", ITEM, "--status", self.rng.choice(["open", "claimed", "blocked", "closed"])])
        elif choice == 5:
            self.elect(OTHER, self.rng.choice(["merge", f"merge:{ITEM}"]))
        elif choice == 6:
            self.elect(ITEM, f"merge:{OTHER}")
        elif choice == 7:
            payload = {"question": "Foreign?", "options": [{"label": "a"}], "default": "a"}
            self.attempt(["append", "--kind", "decision.asked", "--item", ITEM, "--payload", json.dumps(payload)])
        elif choice == 8:
            self.attempt(["append", "--kind", "session.opened", "--payload", '{"purpose":"foreign"}'])
        else:
            self.attempt(["claim", OTHER, "--owner", f"foreign-{self.rng.randrange(4)}"])

    def loop_write(self, db, action, *args, **kwargs):
        self.write_number += 1
        number = self.write_number
        if self.foreign_enabled and action not in ("manage", "take"):
            for _ in range(self.rng.randrange(3)):
                self.foreign()
        if number in self.crash_before:
            raise Crash(f"before loop write {number}")
        result = self.original_write(db, action, *args, **kwargs)
        if self.foreign_enabled:
            for _ in range(self.rng.randrange(3)):
                self.foreign()
        if number in self.crash_after:
            raise Crash(f"after loop write {number}")
        return result

    def drive(self) -> tuple:
        last = None
        for _ in range(30):
            try:
                last = wl.run(ITEM, None, sleep=lambda _seconds: None)
            except Crash:
                continue
            if last["stopped_at"] in ("done", "hold", "blocked", "refused"):
                break
        card, facts = wl.load(ITEM, None)
        return (
            wl.phase_of(facts),
            bool(wl.closed_event(facts)),
            wl.pr_target(facts),
            last["stopped_at"] if last else None,
        )

    def ping_count(self) -> int:
        return len(self.ping_log.read_text().splitlines()) if self.ping_log.exists() else 0


def run_world(tmp_path: Path, seed: int, monkeypatch, original_write, *, foreign: bool):
    root = tmp_path / ("foreign" if foreign else "baseline")
    root.mkdir()
    world = World(root, seed, monkeypatch, original_write, foreign=foreign)
    signature = world.drive()
    effects = (world.external.builds, world.external.opens, world.external.merge_calls, world.external.merges, world.ping_count())
    return signature, effects


@pytest.mark.parametrize("seed", SEEDS)
def test_generic_writes_and_crashes_never_change_loop_authority_or_repeat_effects(seed, tmp_path, monkeypatch):
    production_write = wl._loop_write
    baseline_signature, _baseline_effects = run_world(
        tmp_path, seed, monkeypatch, production_write, foreign=False
    )
    monkeypatch.setattr(wl, "_loop_write", production_write)
    foreign_signature, effects = run_world(
        tmp_path, seed, monkeypatch, production_write, foreign=True
    )

    assert foreign_signature == baseline_signature, (
        f"generic writes changed loop authority; seed={seed} baseline={baseline_signature} foreign={foreign_signature}"
    )
    builds, opens, merge_calls, merges, pings = effects
    assert builds <= 1, f"builder repeated; seed={seed} effects={effects}"
    assert opens <= 1, f"PR creation repeated; seed={seed} effects={effects}"
    assert merge_calls <= 1 and merges <= 1, f"merge repeated; seed={seed} effects={effects}"
    assert pings <= 1, f"ping repeated; seed={seed} effects={effects}"
