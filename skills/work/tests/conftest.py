"""Shared fixtures for the work loop: a tmp ledger, stub runner and stub ping.

Nothing here touches the network, gh, a git remote or a model. The builder,
review and merge steps are a stub runner script; the ping is a stub script.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
ROOT = SKILL.parents[1]
LEDGER = ROOT / "scripts" / "ledger"
HELPER = SKILL / "work_loop.py"

for path in (str(SKILL), str(ROOT / "skills" / "_lib")):
    if path not in sys.path:
        sys.path.insert(0, path)

RUNNER = '''#!{python}
import json, os, signal, sys, time
action, item = sys.argv[1], sys.argv[2]
card = json.load(sys.stdin)
assert card["item_id"] == item, card
log = os.environ["WORK_RUNNER_LOG"]
pr_file = log + ".pr"
if action == "pr":
    # GitHub as the fake knows it: the PR, its head (one commit per build), merged.
    head = open(pr_file).read().strip() if os.path.exists(pr_file) else None
    stale = os.environ.get("RUNNER_STALE_PR_ONCE") and os.path.exists(log + ".merged") and not os.path.exists(log + ".stale")
    if stale:
        open(log + ".stale", "w").close()
    print(json.dumps({{"pr": "https://example.invalid/synthetic/pull/1" if head else None,
                      "merged": os.path.exists(log + ".merged") and not stale, "head": head}}))
    sys.exit(0)
if action == "review-state":
    # What the reviewer last passed or failed, and at which head.
    review = log + ".review"
    print(open(review).read() if os.path.exists(review) else json.dumps({{"verdict": None, "head": None}}))
    sys.exit(0)
with open(log, "a") as fh:
    fh.write(action + " " + item + "\\n")
if os.environ.get("RUNNER_DELAY_ACTION") == action:
    time.sleep(float(os.environ.get("RUNNER_DELAY_SECONDS", "0.25")))
if action == "build":
    head = int(open(pr_file).read()) if os.path.exists(pr_file) else 0
    if not (os.environ.get("RUNNER_KEEP_HEAD") and head):
        open(pr_file, "w").write(str(head + 1))
    if os.environ.get("RUNNER_CRASH_AFTER_BUILD"):
        # The builder returned; the helper dies before it can record completion.
        os.kill(os.getppid(), signal.SIGKILL)
        sys.exit(0)
    print(json.dumps({{"pr": "https://example.invalid/synthetic/pull/1",
                      "head": open(pr_file).read().strip()}}))
elif action == "review":
    verdict = os.environ.get("RUNNER_VERDICT", "pass")
    head = card.get("review_head") or (open(pr_file).read().strip() if os.path.exists(pr_file) else None)
    if os.environ.get("RUNNER_MOVE_HEAD_DURING_REVIEW"):
        open(pr_file, "w").write(str(int(head) + 1))
    open(log + ".review", "w").write(json.dumps({{"verdict": verdict, "head": head}}))
    print(json.dumps({{"verdict": verdict, "head": head}}))
elif action == "merge":
    # Idempotent: a second call on a merged PR reports merged again.
    head = open(pr_file).read().strip() if os.path.exists(pr_file) else None
    moved = "merge_head" in card and card["merge_head"] != head
    open(log + ".merge_head", "w").write(str(card.get("merge_head")))
    if os.environ.get("RUNNER_MERGED") == "false" or (moved and not os.path.exists(log + ".merged")):
        print(json.dumps({{"merged": False}}))
        sys.exit(0)
    state = os.environ["WORK_RUNNER_LOG"] + ".merged"
    already = os.path.exists(state)
    open(state, "a").close()
    if os.environ.get("RUNNER_CRASH_AFTER_MERGE") and not already:
        # The PR is merged; the helper dies before it can record that.
        os.kill(os.getppid(), signal.SIGKILL)
        sys.exit(0)
    print(json.dumps({{"merged": True, "already": already, "outcome": "merged synthetic PR 1"}}))
else:
    sys.exit(9)
'''

PING = '''#!{python}
import json, os, re, subprocess, sys
argv = sys.argv[1:]
with open(os.environ["WORK_PING_LOG"], "a") as fh:
    fh.write(json.dumps(argv) + "\\n")
if os.environ.get("PING_CRASH"):
    # Delivered; the helper dies before it can record that.
    import signal
    os.kill(os.getppid(), signal.SIGKILL)
    sys.exit(0)
elect = os.environ.get("PING_ELECT")
if elect:
    # An elector answers from what the ping carried: the item and the ask id
    # in --why. PING_ELECT=<quote_ref>[:uncited]; "uncited" elects without
    # asked_event_id and with a question that matches no ask.
    quote_ref, _, mode = elect.partition(":")
    why = argv[argv.index("--why") + 1]
    item = re.search(r"item ([^;\\s]+)", why).group(1)
    payload = {{"question": "merge?", "chosen": "merge", "chosen_description": "",
               "rejected": ["hold"], "scope": "merge", "quote_ref": int(quote_ref)}}
    if mode != "uncited":
        cited = re.search(r"asked_event_id=(\\d+)", why)
        if cited:
            payload["asked_event_id"] = int(cited.group(1))
    subprocess.run([sys.executable, os.environ["WORK_LEDGER"], "--json", "append",
                    "--kind", "decision.elected", "--item", item,
                    "--payload", json.dumps(payload)], check=True, capture_output=True)
payloads = os.environ.get("PING_PAYLOADS")
if payloads:
    # Elections appended in order; "$ASKED" becomes the ask id from --why.
    why = argv[argv.index("--why") + 1]
    item = re.search(r"item ([^;\\s]+)", why).group(1)
    asked = int(re.search(r"asked_event_id=(\\d+)", why).group(1))
    rows = [{{k: (asked if v == "$ASKED" else v) for k, v in p.items()}} for p in json.loads(payloads)]
    script = (
        "import json, subprocess, sys, time\\n"
        "time.sleep(float(sys.argv[1]))\\n"
        "for p in json.loads(sys.argv[4]):\\n"
        "    subprocess.run([sys.executable, sys.argv[2], '--json', 'append', '--kind',"
        " 'decision.elected', '--item', sys.argv[3], '--payload', json.dumps(p)],"
        " check=True, capture_output=True)\\n"
    )
    cmd = [sys.executable, "-c", script, os.environ.get("PING_DELAY", "0"),
           os.environ["WORK_LEDGER"], item, json.dumps(rows)]
    if os.environ.get("PING_DELAY"):
        # A late elector: the helper has already polled at least once.
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        subprocess.run(cmd, check=True)
'''


GH = '''#!{python}
import os, sys, json
with open(os.environ["FAKE_GH_LOG"], "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
state = os.environ.get("FAKE_GH_JSON")
if not state:
    sys.stderr.write("fake gh: no state\\n")
    sys.exit(1)
print(state)
'''


class Env:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.db = str(tmp_path / "ledger.db")
        self.runner_log = tmp_path / "runner.log"
        self.ping_log = tmp_path / "ping.log"
        runner = tmp_path / "runner"
        runner.write_text(RUNNER.format(python=sys.executable))
        runner.chmod(0o755)
        ping = tmp_path / "ping"
        ping.write_text(PING.format(python=sys.executable))
        ping.chmod(0o755)
        # A fake gh first on PATH: no test can reach the real one.
        (tmp_path / "bin").mkdir()
        gh = tmp_path / "bin" / "gh"
        gh.write_text(GH.format(python=sys.executable))
        gh.chmod(0o755)
        self.gh_log = tmp_path / "gh.log"
        self.env = {
            "PATH": str(tmp_path / "bin") + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
            "FAKE_GH_LOG": str(self.gh_log),
            "LEDGER_DB": self.db,
            "LEDGER_HARNESS": "test-harness",
            "LEDGER_AGENT": "work-test",
            "LEDGER_MODEL": "none",
            "LEDGER_SESSION": "session-1",
            "WORK_RUNNER": str(runner),
            "WORK_RUNNER_LOG": str(self.runner_log),
            "WORK_PING_CMD": str(ping),
            "WORK_PING_LOG": str(self.ping_log),
            "WORK_LEDGER": str(LEDGER),
            "WORK_DECISION_TIMEOUT": "0",
            "WORK_DECISION_POLL": "0.05",
        }

    def ledger(self, *args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, str(LEDGER), "--json", *args],
            env=self.env, capture_output=True, text=True, check=False,
        )
        envelope = json.loads(proc.stdout)
        assert envelope["ok"], envelope
        return envelope["data"]

    def ledger_result(self, *args: str) -> tuple[int, dict]:
        proc = subprocess.run(
            [sys.executable, str(LEDGER), "--json", *args],
            env=self.env, capture_output=True, text=True, check=False,
        )
        return proc.returncode, json.loads(proc.stdout)

    def work(
        self, *args: str, expect: int = 0, timeout: float | None = None, **extra: str
    ) -> dict:
        """Run the helper in a fresh process: no in-memory state carries over."""
        env = dict(self.env, **extra)
        proc = subprocess.run(
            [sys.executable, str(HELPER), *args],
            env=env, capture_output=True, text=True, check=False, timeout=timeout,
        )
        assert proc.returncode == expect, (proc.returncode, proc.stdout, proc.stderr)
        return json.loads(proc.stdout)

    def pushed(self) -> str:
        """A builder outside the runner pushed: the fake PR gains a head."""
        pr_file = Path(str(self.runner_log) + ".pr")
        head = str(int(pr_file.read_text()) + 1) if pr_file.exists() else "1"
        pr_file.write_text(head)
        return head

    def reviewed(self, verdict: str = "pass", head: str | None = None) -> None:
        """A reviewer outside the runner reports a verdict on a head (default: current)."""
        pr_file = Path(str(self.runner_log) + ".pr")
        head = head or (pr_file.read_text().strip() if pr_file.exists() else None)
        Path(str(self.runner_log) + ".review").write_text(json.dumps({"verdict": verdict, "head": head}))

    def gh_calls(self) -> list[list[str]]:
        if not self.gh_log.exists():
            return []
        return [json.loads(line) for line in self.gh_log.read_text().splitlines()]

    def runner_calls(self) -> list[str]:
        if not self.runner_log.exists():
            return []
        return self.runner_log.read_text().splitlines()

    def ping_calls(self) -> list[list[str]]:
        if not self.ping_log.exists():
            return []
        return [json.loads(line) for line in self.ping_log.read_text().splitlines()]

    def events(self):
        from ledger.store import open_ledger

        lg = open_ledger(self.db, create=False)
        try:
            return lg.events()
        finally:
            lg.close()

    def kinds(self, item: str) -> list[str]:
        return [e.kind for e in self.events() if e.item_id == item]

    def new_item(self, item: str, title: str = "Synthetic item") -> None:
        self.ledger("new", "--type", "ticket", "--title", title, "--id", item)

    def utterance(self, text: str = "merge it") -> int:
        data = self.ledger(
            "append", "--kind", "utterance.captured", "--payload", json.dumps({"text": text})
        )
        return int(data["event"]["id"])

    def elect_merge(self, item: str, quote_ref: int, scope: str = "merge", chosen: str = "merge",
                    **extra) -> int:
        payload = {
            "question": f"May {item} merge on a passing review?",
            "chosen": chosen,
            "chosen_description": "",
            "rejected": [],
            "scope": scope,
            "quote_ref": quote_ref,
            **extra,
        }
        data = self.ledger(
            "append", "--kind", "decision.elected", "--item", item, "--payload", json.dumps(payload)
        )
        return int(data["event"]["id"])

    def ask_by_hand(self, item: str, key: str | None = None, question: str = "Q?",
                    default: str = "a") -> int:
        """A decision.asked as the loop writes it (key prefix) or a foreign one."""
        payload = {"question": question, "options": [{"label": default}],
                   "recommendation": default, "default": default}
        args = ["append", "--kind", "decision.asked", "--item", item,
                "--payload", json.dumps(payload)]
        if key:
            args += ["--idempotency-key", key]
        return int(self.ledger(*args)["event"]["id"])

    def notes(self, item: str) -> list[str]:
        return [e.payload["text"] for e in self.events() if e.item_id == item and e.kind == "item.note"]


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)
