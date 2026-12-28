"""Behavioral contract for scripts/ledger-drift.py (LS3, D1–D6)."""
from __future__ import annotations

import os
import queue
import shlex
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ledger-drift.py"
LEDGER = ROOT / "scripts" / "ledger"
URL = "https://github.com/acme/repo/pull/7"
URL_AAA = "https://github.com/acme/repo/pull/1"
URL_ZZZ = "https://github.com/acme/repo/pull/9"
MERGED_AT = "2026-11-01T00:00:00Z"
DEAD_PID = 2147483647
ROW_ITEM = ROOT / "scripts" / "row_item.py"
WHO = "--harness '<harness>' --agent '<agent>'"
ENSURE_CLAIM = (
    "row-item.sh ensure {row} --title '<title>' --source '<source>' " + WHO
    + " && row-item.sh claim {row} --seat '<seat>' " + WHO
)

def load_drift():
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("ledger_drift", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def ledger_write(db: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["LEDGER_HARNESS"] = "test"
    result = subprocess.run(
        [sys.executable, str(LEDGER), "--db", str(db), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result


# A claim whose lease is already over is recorded at an earlier ledger clock, through the
# seam skills/_lib/ledger/lease.py documents (`ledger.lease.now`): the claim is written
# `ago` seconds in the past, so a ttl shorter than `ago` is expired when the drift
# check runs, with no wall-clock wait.
LEDGER_AT = """
import importlib.machinery, importlib.util, sys
from datetime import timedelta
root, ago, *argv = sys.argv[1:]
sys.path.insert(0, root + "/skills/_lib")
import ledger.lease as lease
real_now = lease.now
lease.now = lambda: real_now() - timedelta(seconds=float(ago))
loader = importlib.machinery.SourceFileLoader("ledger_cli", root + "/scripts/ledger")
spec = importlib.util.spec_from_loader("ledger_cli", loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)
sys.exit(module.main(argv))
"""


def ledger_write_ago(db: Path, ago: int, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["LEDGER_HARNESS"] = "test"
    result = subprocess.run(
        [sys.executable, "-B", "-I", "-c", LEDGER_AT, str(ROOT), str(ago), "--db", str(db), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result


def write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def write_row(seat_dir: Path, row_id: str) -> None:
    folder = seat_dir / "rows"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{row_id}.row.md").write_text(f"# {row_id}\n", encoding="utf-8")


def seed_seat(
    director: Path,
    seat_dir: Path,
    label: str,
    pid: int,
    *,
    rows: str | None = "ROWS: ITEM1",
    items_line: str | None = None,
    kind: str = "ROLL",
    watch_session: str | None = None,
) -> None:
    seat_dir.mkdir(parents=True, exist_ok=True)
    brief = seat_dir / "brief.md"
    body = f"# brief {label}\n"
    if rows is not None:
        body += rows + "\n"
    brief.write_text(body, encoding="utf-8")
    if items_line is not None:
        (seat_dir / f"handoff-{label}.txt").write_text(
            f"# packet\n{items_line}\n", encoding="utf-8"
        )
    cwd = str(seat_dir)
    workspace = f"workspace:{pid}"
    stamp = "2026-11-01T00:00:00Z"
    with (director / "launch-ledger.tsv").open("a", encoding="utf-8") as handle:
        handle.write(
            "\t".join(
                [
                    stamp,
                    kind,
                    "claude",
                    "model/test",
                    "high",
                    cwd,
                    str(brief),
                    workspace,
                    str(pid),
                    "launched",
                    "-",
                    "-",
                ]
            )
            + "\n"
        )
    with (director / "seat-lifecycle.tsv").open("a", encoding="utf-8") as handle:
        handle.write(
            "\t".join(
                [
                    stamp,
                    "launch",
                    label,
                    "claude",
                    cwd,
                    workspace,
                    "-",
                    str(pid),
                    "workspace",
                    "-",
                    "-",
                    "-",
                    "-",
                ]
            )
            + "\n"
        )
        if watch_session is not None:
            # The launcher's `watch` row: event, label, harness, cwd, workspace "-",
            # session id, watcher pid, watch scratch.
            handle.write(
                "\t".join(
                    [
                        stamp,
                        "watch",
                        label,
                        "claude",
                        cwd,
                        "-",
                        watch_session,
                        str(pid),
                        cwd,
                        "-",
                        "-",
                        "-",
                        "-",
                    ]
                )
                + "\n"
            )


def gh_stub(
    bin_dir: Path,
    *,
    list_json: str = "[]",
    view_json: str = '{"state": "OPEN"}',
    fail: bool = False,
    hang: float = 0,
    fail_urls: tuple[str, ...] | None = None,
    fail_first_view: bool = False,
    view_by_url: dict[str, str] | None = None,
    log: Path | None = None,
    batch_hang: float = 0,
    list_fail_repos: tuple[str, ...] = (),
) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    if fail:
        body = "#!/bin/sh\necho gh-boom >&2\nexit 1\n"
    else:
        fail_urls = list(fail_urls or ())
        view_by_url = dict(view_by_url or ())
        body = f"""#!/usr/bin/env python3
import json, re, sys, time
from pathlib import Path
args = sys.argv[1:]
log = {None if log is None else str(log)!r}
if log:
    with open(log, "a") as handle:
        handle.write(json.dumps(args) + "\\n")
hang = {hang!r}
if hang:
    time.sleep(hang)
if args[:2] == ["pr", "list"]:
    if args[args.index("--repo") + 1] in {list(list_fail_repos)!r}:
        print("gh-boom", file=sys.stderr)
        raise SystemExit(1)
    print({list_json!r})
    raise SystemExit(0)
if args[:2] == ["api", "graphql"]:
    time.sleep({batch_hang!r})
    asked = re.findall(
        r'(p[0-9]+): repository\\(owner: "([^"]*)", name: "([^"]*)"\\) '
        r'\\{{ pullRequest\\(number: ([0-9]+)\\)', args[-1])
    data, errors = {{}}, []
    for alias, owner, repo, number in asked:
        url = f"https://github.com/{{owner}}/{{repo}}/pull/{{number}}"
        stamp = Path(__file__).with_suffix(".views")
        first = {fail_first_view!r} and not stamp.is_file()
        if first:
            stamp.write_text("1")
        if first or url in {fail_urls!r}:
            data[alias] = None
            errors.append({{"message": "gh-boom"}})
        else:
            data[alias] = {{"pullRequest": json.loads({view_by_url!r}.get(url, {view_json!r}))}}
    print(json.dumps({{"data": data, "errors": errors}} if errors else {{"data": data}}))
    raise SystemExit(1 if errors else 0)
if args[:2] == ["pr", "view"]:
    url = args[2] if len(args) > 2 else ""
    fail_urls = {fail_urls!r}
    by_url = {view_by_url!r}
    if url in fail_urls:
        print("gh-boom", file=sys.stderr)
        raise SystemExit(1)
    if url in by_url:
        print(by_url[url])
        raise SystemExit(0)
    if {fail_first_view!r}:
        stamp = Path(__file__).with_suffix(".views")
        n = int(stamp.read_text()) if stamp.is_file() else 0
        n += 1
        stamp.write_text(str(n))
        if n == 1:
            print("gh-boom", file=sys.stderr)
            raise SystemExit(1)
    print({view_json!r})
    raise SystemExit(0)
print("unexpected", args, file=sys.stderr)
raise SystemExit(1)
"""
    write_exec(bin_dir / "gh", body)


class Rig:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.db = tmp / "ledger.db"
        self.director = tmp / "director"
        self.director.mkdir()
        (self.director / "launch-ledger.tsv").write_text("", encoding="utf-8")
        (self.director / "seat-lifecycle.tsv").write_text("", encoding="utf-8")
        self.bin = tmp / "bin"
        self.repo = "acme/repo"

    def new_item(self, item_id: str, title: str = "t") -> None:
        ledger_write(
            self.db,
            "new",
            "--type",
            "ticket",
            "--title",
            title,
            "--id",
            item_id,
            "--source",
            f"test:{item_id}",
        )

    def claim(self, item_id: str, seat: str, ttl: int = 43200) -> None:
        ledger_write(
            self.db,
            "claim",
            item_id,
            "--owner",
            seat,
            "--claim",
            seat,
            "--ttl",
            str(ttl),
        )

    def claim_ago(self, item_id: str, seat: str, *, ttl: int, ago: int) -> None:
        """Claim at a ledger clock `ago` seconds in the past; `ttl < ago` is expired now."""
        ledger_write_ago(
            self.db,
            ago,
            "claim",
            item_id,
            "--owner",
            seat,
            "--claim",
            seat,
            "--ttl",
            str(ttl),
        )

    def link_pr(self, item_id: str, url: str = URL) -> None:
        ledger_write(self.db, "link", item_id, "--rel", "pr", url)

    def link_pr_stored(self, item_id: str, url: str) -> None:
        """A PR link as one stored before `link --rel pr` checked the target's shape
        (ledger v0.4.0): the same item.linked payload, appended directly."""
        payload = json_dumps({"rel": "pr", "target": url})
        ledger_write(self.db, "append", "--kind", "item.linked", "--item", item_id,
                     "--payload", payload)

    def close(self, item_id: str) -> None:
        ledger_write(self.db, "state", item_id, "--status", "closed")

    def run(self, extra_env=None, repos=True) -> subprocess.CompletedProcess[str]:
        if not self.db.exists():
            self.new_item("_seed", title="seed")
        env = os.environ.copy()
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["LEDGER_DB"] = str(self.tmp / "must-not-use.db")
        if extra_env:
            env.update(extra_env)
        argv = [
            sys.executable,
            str(SCRIPT),
            "--scratch",
            str(self.director),
            "--db",
            str(self.db),
        ]
        if repos:
            argv += ["--repo", self.repo]
        return subprocess.run(argv, capture_output=True, text=True, env=env, check=False)

    def lines(self, result: subprocess.CompletedProcess[str]) -> list[str]:
        assert result.returncode == 0, result.stderr
        return result.stdout.splitlines()


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def test_d1_merged_pr_open_item(rig: Rig) -> None:
    gh_stub(
        rig.bin,
        list_json="[]",
        view_json=json_dumps({"state": "MERGED", "mergedAt": MERGED_AT}),
    )
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    rig.link_pr("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid())
    lines = rig.lines(rig.run())
    assert f"D1 ITEM1 open; {URL} MERGED {MERGED_AT}" in lines
    assert f"fix: row-item.sh close ITEM1 --pr {URL} --why '<reason>' {WHO}" in lines
    assert lines[-1] != "ledger-drift: 0 findings"


def test_d1_nine_pr_links_reports_the_oldest_merged_on_full_card(rig: Rig) -> None:
    oldest = "https://github.com/acme/repo/pull/1"
    newer = [f"https://github.com/acme/repo/pull/{n}" for n in range(2, 10)]
    merged = json_dumps({"state": "MERGED", "mergedAt": MERGED_AT})
    opened = json_dumps({"state": "OPEN", "mergedAt": None})
    gh_stub(
        rig.bin,
        list_json="[]",
        view_json=opened,
        view_by_url={oldest: merged},
    )
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    rig.link_pr("ITEM1", oldest)
    for url in newer:
        rig.link_pr("ITEM1", url)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid())
    lines = rig.lines(rig.run())
    assert f"D1 ITEM1 open; {oldest} MERGED {MERGED_AT}" in lines
    assert lines[-1] != "ledger-drift: 0 findings"


def test_d2_claimed_no_live_seat(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID)
    lines = rig.lines(rig.run())
    assert (
        f"D2 ITEM1 claimed by seat-a; no live seat (pid {DEAD_PID} gone); claim age 0h" in lines
    )


def test_d3_live_row_no_item(rig: Rig) -> None:
    gh_stub(rig.bin)
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: GHOST1",
    )
    lines = rig.lines(rig.run())
    assert "D3 GHOST1 in seat-a's ROWS/ITEMS line; no item" in lines
    assert "fix: " + ENSURE_CLAIM.format(row="GHOST1") in lines


def test_d3_row_file_no_item(rig: Rig) -> None:
    gh_stub(rig.bin)
    seat = rig.tmp / "seat-a"
    seed_seat(rig.director, seat, "seat-a", os.getpid(), rows=None)
    write_row(seat, "GHOST1")
    lines = rig.lines(rig.run())
    assert "D3 GHOST1 in rows/GHOST1.row.md; no item" in lines
    assert "fix: " + ENSURE_CLAIM.format(row="GHOST1") in lines


def test_d3_round_id_filter(rig: Rig) -> None:
    gh_stub(rig.bin)
    seat = rig.tmp / "seat-a"
    seed_seat(rig.director, seat, "seat-a", os.getpid(), rows=None)
    for stem in (
        "GHOST1-r2fix",
        "GHOST1-r2reviewfix",
        "GHOST1-r2cifix",
        "GHOST1-fix-r2",
    ):
        write_row(seat, stem)
    lines = rig.lines(rig.run())
    joined = "\n".join(lines)
    assert "D3 GHOST1-r2fix" not in joined
    assert "D3 GHOST1-r2reviewfix" not in joined
    assert "D3 GHOST1-r2cifix" not in joined
    assert "D3 GHOST1-fix-r2" not in joined
    assert not any(line.startswith("D3 ") for line in lines)


def test_d3_continuation_brief_items(rig: Rig) -> None:
    gh_stub(rig.bin)
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ITEMS: GHOST1",
        kind="continuation",
    )
    lines = rig.lines(rig.run())
    assert "D3 GHOST1 in seat-a's ROWS/ITEMS line; no item" in lines


def test_d3_open_pr_branch_dead_seat(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 7,
                "headRefName": "feat/GHOST2",
                "url": URL,
                "title": "work",
            }
        ]
    )
    gh_stub(rig.bin, list_json=listed)
    seed_seat(
        rig.director,
        rig.tmp / "seat-dead",
        "seat-dead",
        DEAD_PID,
        rows="ROWS: GHOST2",
    )
    lines = rig.lines(rig.run())
    assert "D3 GHOST2 in branch feat/GHOST2 on acme/repo#7; no item" in lines


def test_rm_prefix_item_is_the_row(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("rm-ITEM1")
    rig.claim("rm-ITEM1", "seat-a")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert not any(line.startswith("D3 ") for line in lines)
    assert lines == ["ledger-drift: 0 findings"]


def test_d4_live_seat_expired_lease(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    # Recorded an hour ago with a one-minute lease: expired now, with no wait.
    rig.claim_ago("ITEM1", "seat-a", ttl=60, ago=3600)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid())
    lines = rig.lines(rig.run())
    matched = [line for line in lines if line.startswith("D4 ITEM1 lease expired ")]
    assert len(matched) == 1, lines
    assert matched[0].endswith("; holder seat-a alive")


def query_row(db: Path, item_id: str) -> dict:
    """The item's `query` row, read through the real ledger CLI."""
    import json

    result = ledger_write(db, "--json", "query", "--item", item_id)
    rows = json.loads(result.stdout.splitlines()[0])["data"]["items"]
    assert len(rows) == 1, rows
    return rows[0]


def test_d4_names_the_expiry_stamp_query_reports(rig: Rig) -> None:
    # The expired lease is read off the query row: it reads `open`, keeps
    # `recorded_status: claimed`, and carries the lease's `expires_at` stamp.
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim_ago("ITEM1", "seat-a", ttl=60, ago=3600)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid())
    row = query_row(rig.db, "ITEM1")
    assert (row["status"], row["recorded_status"]) == ("open", "claimed"), row
    assert row["expires_at"], row
    lines = rig.lines(rig.run())
    assert f"D4 ITEM1 lease expired {row['expires_at']}; holder seat-a alive" in lines, lines


def test_a_drift_run_leaves_no_search_index_beside_the_database(rig: Rig) -> None:
    # `ledger doctor` refreshes the search index (search.db beside the database, built
    # from the harness root's markdown) on every call. Drift is read-only: it reads
    # expired leases off `query` and never runs doctor, so no index appears.
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim_ago("ITEM1", "seat-a", ttl=60, ago=3600)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid())
    before = sorted(path.name for path in rig.db.parent.glob("search.db*"))
    assert before == [], before
    lines = rig.lines(rig.run())
    assert any(line.startswith("D4 ITEM1 lease expired ") for line in lines), lines
    after = sorted(path.name for path in rig.db.parent.glob("search.db*"))
    assert after == [], after


def test_only_a_claim_that_reads_open_is_an_expired_lease() -> None:
    # Asserted on the helper itself: D4 looks up a lease only for a row that
    # `_is_claimed` accepts, so no drift line shows a never-claimed row counted here.
    lease_expired = load_drift()._lease_expired
    # Never claimed, without and with the `recorded_status` that `query` adds.
    assert lease_expired({"status": "open"}) is False
    assert lease_expired({"status": "open", "recorded_status": "open"}) is False
    # A live claim, then a claim past its lease.
    assert lease_expired({"status": "claimed", "recorded_status": "claimed"}) is False
    assert lease_expired({"status": "open", "recorded_status": "claimed"}) is True


def test_d5_two_holders(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-b", "seat-b", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert (
        "D5 ITEM1 claimed by seat-a in ledger; seat-b's ROWS line names it" in lines
    )


def test_d5_row_file_names_claimed_item(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seat_a = rig.tmp / "seat-a"
    seat_b = rig.tmp / "seat-b"
    seed_seat(rig.director, seat_a, "seat-a", os.getpid(), rows="ROWS: ITEM1")
    seed_seat(rig.director, seat_b, "seat-b", os.getpid(), rows=None)
    write_row(seat_b, "ITEM1")
    lines = rig.lines(rig.run())
    assert (
        "D5 ITEM1 claimed by seat-a in ledger; seat-b's ROWS line names it" in lines
    )


SESSION = "123e4567-e89b-42d3-a456-426614174000"


@pytest.mark.parametrize(
    ("holder", "expected"),
    [
        ("seat-a", ("seat-a", None)),
        ("-", ("-", None)),
        (f"seat-a@{SESSION}", ("seat-a", SESSION)),
        (f"a@b@{SESSION}", ("a@b", SESSION)),
        ("seat-a@not-a-uuid", ("seat-a@not-a-uuid", None)),
        (f"seat-a@{SESSION.upper()}", (f"seat-a@{SESSION.upper()}", None)),
        (f"@{SESSION}", (f"@{SESSION}", None)),
        (f"seat-a@{SESSION[:-1]}", (f"seat-a@{SESSION[:-1]}", None)),
        (f"seat-a@{SESSION}0", (f"seat-a@{SESSION}0", None)),
        (f"seat-a@x{SESSION}", (f"seat-a@x{SESSION}", None)),
        (f"seat-a@{SESSION}\n", (f"seat-a@{SESSION}\n", None)),
        (f"seat-a@{SESSION}@", (f"seat-a@{SESSION}@", None)),
        ("seat-a@", ("seat-a@", None)),
    ],
)
def test_split_holder_grammar(holder: str, expected: tuple[str, str | None]) -> None:
    drift = load_drift()
    assert drift._split_holder(holder) == expected


def test_uuid_suffixed_holder_matches_its_live_seat(rig: Rig) -> None:
    # A ROWS claim is held as <label>@<session-uuid>; the live seat launched with <label>
    # holds it, so neither D2 nor D5 fires.
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", f"seat-a@{SESSION}")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert lines == ["ledger-drift: 0 findings"], lines


def test_bare_label_holder_findings_are_unchanged(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    assert rig.lines(rig.run()) == ["ledger-drift: 0 findings"]


def test_dead_bare_label_holder_is_still_d2(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID)
    assert (
        f"D2 ITEM1 claimed by seat-a; no live seat (pid {DEAD_PID} gone); claim age 0h"
        in rig.lines(rig.run())
    )


def test_uuid_suffixed_holder_of_an_unlaunched_name_is_still_d2(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", f"ghost@{SESSION}")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM2")
    lines = rig.lines(rig.run())
    assert f"D2 ITEM1 claimed by ghost@{SESSION}; no live seat (no launch row); claim age 0h" in lines


def test_uuid_suffixed_holder_still_gets_d5_when_another_seat_names_it(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", f"seat-a@{SESSION}")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-b", "seat-b", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert (
        f"D5 ITEM1 claimed by seat-a@{SESSION} in ledger; seat-b's ROWS line names it"
        in lines
    )
    assert not any(line.startswith("D2 ") for line in lines), lines


@pytest.mark.parametrize(
    "holder",
    [
        "seat-a@not-a-uuid",
        f"seat-a@{SESSION.upper()}",
        f"seat-a@{SESSION[:-1]}",
        f"seat-a@{SESSION}0",
        f"seat-a@x{SESSION}",
    ],
)
def test_near_miss_suffix_is_compared_whole(rig: Rig, holder: str) -> None:
    # seat-a is live and names the item, so a holder wrongly split down to `seat-a` would
    # read as clean. Compared whole it matches no launch label: D2, and D5 for seat-a.
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", holder)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert f"D2 ITEM1 claimed by {holder}; no live seat (no launch row); claim age 0h" in lines
    assert f"D5 ITEM1 claimed by {holder} in ledger; seat-a's ROWS line names it" in lines


def test_split_is_at_the_last_at_sign(rig: Rig) -> None:
    # `a@b@<uuid>` is label `a@b`: it matches the seat launched as `a@b`, and does not match
    # a seat launched as `a` (a split at the first @ would pick that one).
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", f"a@b@{SESSION}")
    seed_seat(rig.director, rig.tmp / "a-b", "a@b", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert lines == ["ledger-drift: 0 findings"], lines


def test_split_at_the_first_at_sign_is_not_a_match(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", f"a@b@{SESSION}")
    seed_seat(rig.director, rig.tmp / "a", "a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert f"D2 ITEM1 claimed by a@b@{SESSION}; no live seat (no launch row); claim age 0h" in lines
    assert f"D5 ITEM1 claimed by a@b@{SESSION} in ledger; a's ROWS line names it" in lines


def test_d4_fires_for_a_uuid_suffixed_holder_past_its_lease(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim_ago("ITEM1", f"seat-a@{SESSION}", ttl=60, ago=3600)
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM1",
        watch_session=SESSION,
    )
    lines = rig.lines(rig.run())
    matched = [line for line in lines if line.startswith("D4 ITEM1 lease expired ")]
    assert len(matched) == 1, lines
    assert matched[0].endswith(f"; holder seat-a@{SESSION} alive")
    assert not any(line.startswith(("D2 ", "D5 ")) for line in lines), lines


def test_d6_closed_item_open_pr(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 7,
                "headRefName": "feat/item1",
                "url": URL,
                "title": "ITEM1 done",
            }
        ]
    )
    gh_stub(rig.bin, list_json=listed, view_json=json_dumps({"state": "OPEN", "mergedAt": None}))
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1")
    rig.close("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert f"D6 ITEM1 closed; {URL} still OPEN" in lines


def test_d6_normalizes_trailing_slash(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 7,
                "headRefName": "feat/item1",
                "url": URL,
                "title": "ITEM1 done",
            }
        ]
    )
    gh_stub(rig.bin, list_json=listed, view_json=json_dumps({"state": "OPEN", "mergedAt": None}))
    rig.new_item("ITEM1")
    rig.link_pr_stored("ITEM1", URL + "/")
    rig.close("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert f"D6 ITEM1 closed; {URL}/ still OPEN" in lines


def test_d6_normalizes_files_suffix(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 7,
                "headRefName": "feat/item1",
                "url": URL,
                "title": "ITEM1 done",
            }
        ]
    )
    gh_stub(rig.bin, list_json=listed, view_json=json_dumps({"state": "OPEN", "mergedAt": None}))
    rig.new_item("ITEM1")
    rig.link_pr_stored("ITEM1", URL + "/files")
    rig.close("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert f"D6 ITEM1 closed; {URL}/files still OPEN" in lines


def test_d1_survives_failed_pr_view(rig: Rig) -> None:
    gh_stub(
        rig.bin,
        list_json="[]",
        view_json=json_dumps({"state": "MERGED", "mergedAt": MERGED_AT}),
        fail_first_view=True,
    )
    rig.new_item("AAA")
    rig.claim("AAA", "seat-a")
    rig.link_pr("AAA", URL_AAA)
    rig.new_item("ZZZ")
    rig.claim("ZZZ", "seat-a")
    rig.link_pr("ZZZ", URL_ZZZ)
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: AAA, ZZZ",
    )
    lines = rig.lines(rig.run())
    d1 = [line for line in lines if line.startswith("D1 ")]
    assert len(d1) == 1, lines
    assert any(line.startswith("ledger-drift: gh failed:") for line in lines)


def test_gh_timeout_exits_0(rig: Rig) -> None:
    gh_stub(rig.bin, hang=10)
    rig.new_item("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    start = time.monotonic()
    result = rig.run()
    elapsed = time.monotonic() - start
    assert result.returncode == 0, result.stderr
    assert elapsed < 8, elapsed
    lines = result.stdout.splitlines()
    assert any("timed out" in line for line in lines)
    assert lines[-1].endswith(" findings")


def test_clean_fixture_zero_findings(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 7,
                "headRefName": "feat/item1",
                "url": URL,
                "title": "ITEM1",
            }
        ]
    )
    gh_stub(rig.bin, list_json=listed, view_json=json_dumps({"state": "OPEN", "mergedAt": None}))
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    rig.link_pr("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert lines == ["ledger-drift: 0 findings"]


def test_exit_0_when_gh_fails(rig: Rig) -> None:
    gh_stub(rig.bin, fail=True)
    rig.new_item("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    result = rig.run()
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[-1].startswith("ledger-drift: ")
    assert lines[-1].endswith(" findings")
    assert any(line.startswith("ledger-drift: gh failed:") for line in lines)


def test_exit_0_when_db_missing(rig: Rig) -> None:
    gh_stub(rig.bin)
    missing = rig.tmp / "no-such.db"
    env = os.environ.copy()
    env["PATH"] = str(rig.bin) + os.pathsep + env.get("PATH", "")
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--scratch",
            str(rig.director),
            "--db",
            str(missing),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[-1].endswith(" findings")
    assert any("ledger unreadable" in line for line in lines)


def test_exit_0_when_scratch_missing(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--scratch",
            str(rig.tmp / "no-scratch"),
            "--db",
            str(rig.db),
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": str(rig.bin) + os.pathsep + os.environ.get("PATH", "")},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert any(line.startswith("ledger-drift: scratch missing:") for line in lines)


def test_i1_dead_pid_not_saved_by_marker(rig: Rig) -> None:
    """I1: a seat-writable alive marker is not proof of liveness."""
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seat = rig.tmp / "seat-a"
    seed_seat(rig.director, seat, "seat-a", DEAD_PID)
    (seat / "alive").write_text("yes\n", encoding="utf-8")
    lines = rig.lines(rig.run())
    assert (
        f"D2 ITEM1 claimed by seat-a; no live seat (pid {DEAD_PID} gone); claim age 0h" in lines
    )


@pytest.mark.parametrize(
    "line, reason",
    [
        ("rows: ITEM1", "rows_line_prefix"),
        ("ROWS : ITEM1", "rows_line_prefix"),
        (" ROWS: ITEM1", "rows_line_indent"),
        ("- ROWS: ITEM1", "rows_line_bullet"),
        ("ROWS:ITEM1", "rows_line_spacing"),
        ("ROWS:  ITEM1", "rows_line_spacing"),
        ("ROWS:", "rows_line_empty"),
        ("ROWS: ITEM1,", "rows_line_empty_slot"),
        ("ROWS: ITEM1 (open)", "rows_line_status"),
    ],
)
def test_i2_rows_near_miss_named_reason(rig: Rig, line: str, reason: str) -> None:
    gh_stub(rig.bin)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows=line)
    lines = rig.lines(rig.run())
    assert any(line_out.endswith(f": {reason}") for line_out in lines), lines


@pytest.mark.parametrize(
    "line, reason",
    [
        ("items: ITEM1", "items_line_prefix"),
        (" ITEMS: ITEM1", "items_line_indent"),
        ("- ITEMS: ITEM1", "items_line_bullet"),
        ("ITEMS:ITEM1", "items_line_spacing"),
        ("ITEMS:", "items_line_empty"),
        ("ITEMS: ITEM1,", "items_line_empty_slot"),
        ("ITEMS: ITEM1 (open", "items_line_parens"),
    ],
)
def test_i2_items_near_miss_named_reason(rig: Rig, line: str, reason: str) -> None:
    gh_stub(rig.bin)
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows=None,
        items_line=line,
    )
    lines = rig.lines(rig.run())
    assert any(line_out.endswith(f": {reason}") for line_out in lines), lines


def test_i2_accepted_rows_and_items_forms(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.new_item("ITEM2")
    rig.claim("ITEM1", "seat-a")
    rig.claim("ITEM2", "seat-a")
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM1, ITEM2",
        items_line="ITEMS: ITEM1 (claimed), ITEM2 (open)",
    )
    lines = rig.lines(rig.run())
    assert lines == ["ledger-drift: 0 findings"]


def test_i3_rerun_after_unreadable_input_stays_exit_0(rig: Rig) -> None:
    """I3: a missing db then a rerun with the db present both exit 0."""
    gh_stub(rig.bin)
    missing = rig.tmp / "gone.db"
    first = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--scratch",
            str(rig.director),
            "--db",
            str(missing),
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": str(rig.bin) + os.pathsep + os.environ.get("PATH", "")},
        check=False,
    )
    assert first.returncode == 0, first.stderr
    rig.new_item("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    second = rig.run()
    assert second.returncode == 0, second.stderr


def test_script_does_not_write_the_db(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    before = rig.db.read_bytes()
    mtime = rig.db.stat().st_mtime_ns
    rig.lines(rig.run())
    assert rig.db.read_bytes() == before
    assert rig.db.stat().st_mtime_ns == mtime


def test_d6_rejects_notgithub_host(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 7,
                "headRefName": "feat/item1",
                "url": URL,
                "title": "ITEM1 done",
            }
        ]
    )
    gh_stub(rig.bin, list_json=listed, view_json=json_dumps({"state": "OPEN", "mergedAt": None}))
    fake = "https://notgithub.com/acme/repo/pull/7"
    rig.new_item("ITEM1")
    rig.link_pr_stored("ITEM1", fake)
    rig.close("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert not any(line.startswith("D6 ") for line in lines), lines
    assert lines == ["ledger-drift: 0 findings"]


def test_d6_normalizes_case(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 7,
                "headRefName": "feat/item1",
                "url": URL,
                "title": "ITEM1 done",
            }
        ]
    )
    gh_stub(rig.bin, list_json=listed, view_json=json_dumps({"state": "OPEN", "mergedAt": None}))
    mixed = "https://github.com/Acme/Repo/pull/7"
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1", mixed)
    rig.close("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert f"D6 ITEM1 closed; {mixed} still OPEN" in lines


def test_d6_strips_git_suffix(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 7,
                "headRefName": "feat/item1",
                "url": URL,
                "title": "ITEM1 done",
            }
        ]
    )
    gh_stub(rig.bin, list_json=listed, view_json=json_dumps({"state": "OPEN", "mergedAt": None}))
    git_url = "https://github.com/acme/repo.git/pull/7"
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1", git_url)
    rig.close("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    assert f"D6 ITEM1 closed; {git_url} still OPEN" in lines


def test_id_boundary_underscore_not_prefix(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 7,
                "headRefName": "feat/ITEM1_more",
                "url": URL,
                "title": "work",
            }
        ]
    )
    gh_stub(rig.bin, list_json=listed)
    seed_seat(
        rig.director,
        rig.tmp / "seat-dead",
        "seat-dead",
        DEAD_PID,
        rows="ROWS: ITEM1, ITEM1_more",
    )
    lines = rig.lines(rig.run())
    d3 = [line for line in lines if line.startswith("D3 ")]
    assert d3 == ["D3 ITEM1_more in branch feat/ITEM1_more on acme/repo#7; no item"], lines


def run_beside_ledger(
    rig: Rig, ledger_body: str, source: str
) -> subprocess.CompletedProcess[str]:
    """Run a copy of the script (``source``) with ``ledger_body`` as the ledger beside it."""
    copy_dir = rig.tmp / "beside"
    copy_dir.mkdir()
    script = copy_dir / "ledger-drift.py"
    script.write_text(source, encoding="utf-8")
    write_exec(copy_dir / "ledger", ledger_body)
    return subprocess.run(
        [
            sys.executable,
            str(script),
            "--scratch",
            str(rig.director),
            "--db",
            str(rig.db),
            "--repo",
            rig.repo,
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": str(rig.bin) + os.pathsep + os.environ.get("PATH", "")},
        check=False,
    )


def slow_ledger(verb: str, seconds: float) -> str:
    """The real ledger, answering ``verb`` only after ``seconds``."""
    return f"""#!/usr/bin/env python3
import os, sys, time
args = sys.argv[1:]
if {verb!r} in args:
    time.sleep({seconds!r})
os.execv(sys.executable, [sys.executable, {str(LEDGER)!r}, *args])
"""


def test_a_full_query_slower_than_a_per_item_read_is_used(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1, GONE1")
    result = run_beside_ledger(rig, slow_ledger("query", 4), SCRIPT.read_text(encoding="utf-8"))
    lines = rig.lines(result)
    # D3 names only the absent row, so the slow answer's items were read.
    assert [line for line in lines if not line.startswith("fix: ")] == [
        "D3 GONE1 in seat-a's ROWS/ITEMS line; no item",
        "ledger-drift: 1 findings",
    ], lines


MERGED = {"state": "MERGED", "mergedAt": MERGED_AT}


def pr_url(number: int) -> str:
    return f"https://github.com/acme/repo/pull/{number}"


def with_page_limit(limit: int) -> str:
    """The script with a small page, so a few links make more than one."""
    source = SCRIPT.read_text(encoding="utf-8")
    whole = "EVENT_PAGE_LIMIT = 1000\n"
    assert source.count(whole) == 1
    return source.replace(whole, f"EVENT_PAGE_LIMIT = {limit}\n")


def counting_ledger(log: Path) -> str:
    """The real ledger, noting each call's arguments in ``log``."""
    return f"""#!/usr/bin/env python3
import os, sys
with open({str(log)!r}, "a", encoding="utf-8") as handle:
    handle.write(" ".join(sys.argv[1:]) + "\\n")
os.execv(sys.executable, [sys.executable, {str(LEDGER)!r}, *sys.argv[1:]])
"""


# Append through the real CLI with the ledger's write clock set to a given time.
LEDGER_STAMPED = """
import importlib.machinery, importlib.util, sys
root, stamp, *argv = sys.argv[1:]
sys.path.insert(0, root + "/skills/_lib")
import ledger.store as store
store._now = lambda: stamp
loader = importlib.machinery.SourceFileLoader("ledger_cli", root + "/scripts/ledger")
spec = importlib.util.spec_from_loader("ledger_cli", loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)
sys.exit(module.main(argv))
"""


def link_at(rig: Rig, number: int, stamp: str) -> None:
    """A new item ITEM<number> whose PR link is recorded at ``stamp``."""
    item_id = f"ITEM{number}"
    rig.new_item(item_id)
    payload = json_dumps({"rel": "pr", "target": pr_url(number)})
    result = subprocess.run(
        [
            sys.executable, "-B", "-I", "-c", LEDGER_STAMPED, str(ROOT), stamp,
            "--db", str(rig.db), "append", "--kind", "item.linked", "--item", item_id,
            "--payload", payload,
        ],
        capture_output=True, text=True, check=False,
        env={**os.environ, "LEDGER_HARNESS": "test"},
    )
    assert result.returncode == 0, result.stderr


def read_links(rig: Rig, source: str) -> tuple[list[int], list[str]]:
    """Run ``source`` with every PR merged: the items D1 names, and the ledger-drift lines."""
    gh_stub(rig.bin, view_json=json_dumps(MERGED))
    result = run_beside_ledger(rig, counting_ledger(rig.tmp / "calls.log"), source)
    lines = rig.lines(result)
    named = sorted(int(line.split()[1][len("ITEM"):]) for line in lines if line.startswith("D1 "))
    return named, [line for line in lines if line.startswith("ledger-drift:")]


def page_calls(rig: Rig) -> list[str]:
    calls = (rig.tmp / "calls.log").read_text(encoding="utf-8").splitlines()
    return [call for call in calls if " events " in call]


def test_links_on_more_than_one_page_are_all_read(rig: Rig) -> None:
    for number in range(1, 6):
        link_at(rig, number, f"2026-11-01T10:0{number}:00.000Z")
    named, notes = read_links(rig, with_page_limit(2))
    assert named == [1, 2, 3, 4, 5]
    assert notes == ["ledger-drift: 5 findings"], notes
    assert len(page_calls(rig)) > 1
    assert not any(" card " in line for line in (rig.tmp / "calls.log").read_text().splitlines())


def test_links_that_share_a_time_across_a_page_boundary_are_all_read(rig: Rig) -> None:
    for number, minute in ((1, 1), (2, 2), (3, 2), (4, 3)):
        link_at(rig, number, f"2026-11-01T10:0{minute}:00.000Z")
    named, notes = read_links(rig, with_page_limit(2))
    assert named == [1, 2, 3, 4]
    assert notes == ["ledger-drift: 4 findings"], notes


def test_a_link_written_late_with_an_early_time_hides_no_other(rig: Rig) -> None:
    for number, minute in ((1, 1), (2, 2), (3, 3), (4, 0)):
        link_at(rig, number, f"2026-11-01T10:0{minute}:00.000Z")
    named, notes = read_links(rig, with_page_limit(2))
    assert named == [1, 2, 3, 4]
    assert notes == ["ledger-drift: 4 findings"], notes


def test_more_links_at_one_time_than_a_page_holds_are_reported_as_not_read(rig: Rig) -> None:
    link_at(rig, 1, "2026-11-01T10:01:00.000Z")
    for number in (2, 3, 4):
        link_at(rig, number, "2026-11-01T10:02:00.000Z")
    named, notes = read_links(rig, with_page_limit(2))
    assert named == [1, 3, 4], "everything outside the one crowded time is still read"
    assert notes == [
        "ledger-drift: PR links not all read: more than 2 events share one time, "
        "so paging cannot advance; 3 link events read, the number not read is unknown, "
        "so D1 and D6 may miss items",
        "ledger-drift: 4 findings",
    ], notes


def test_a_link_page_slower_than_three_seconds_is_read(rig: Rig) -> None:
    gh_stub(rig.bin, view_json=json_dumps(MERGED))
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1")
    result = run_beside_ledger(rig, slow_ledger("events", 4.5), SCRIPT.read_text(encoding="utf-8"))
    assert rig.lines(result) == [
        f"D1 ITEM1 open; {URL} MERGED {MERGED_AT}",
        f"fix: row-item.sh close ITEM1 --pr {URL} --why '<reason>' {WHO}",
        "ledger-drift: 1 findings",
    ]


def test_a_timed_out_link_page_is_reported_and_not_clean(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1")
    # The copy shortens the budget so a page that times out is cheap to wait for.
    source = SCRIPT.read_text(encoding="utf-8")
    budget = "LINK_BUDGET_SEC = 60\n"
    assert source.count(budget) == 1
    result = run_beside_ledger(
        rig, slow_ledger("events", 8), source.replace(budget, "LINK_BUDGET_SEC = 1\n")
    )
    assert rig.lines(result) == [
        "ledger-drift: PR links not all read: ledger unreadable: timed out; 0 link events "
        "read, the number not read is unknown, so D1 and D6 may miss items",
        "ledger-drift: 1 findings",
    ]


def link_event(event_id: int, item_id: str, at: str | None, url: str) -> dict:
    # Keywords, not a JSON-shaped literal: see state_event.
    return dict(
        id=event_id, item_id=item_id, kind="item.linked", recorded_at=at,
        payload=dict(rel="pr", target=url),
    )


def run_on_pages(
    drift, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    pages: list, seconds: float = 0.0,
) -> tuple[list[float], list[str]]:
    """Run in process against ``pages``, each taking ``seconds``: (timeouts, output lines)."""
    elapsed = 0.0
    timeouts: list[float] = []
    items = [dict(item_id=f"ITEM{number}", status="open") for number in (1, 2, 3)]

    def ledger(db, argv, timeout):
        nonlocal elapsed
        if argv[0] == "query":
            return dict(items=items), None
        assert argv[0] == "events", argv
        timeouts.append(timeout)
        elapsed += seconds
        return pages[len(timeouts) - 1]

    monkeypatch.setattr(drift, "monotonic", lambda: elapsed)
    monkeypatch.setattr(drift, "_ledger_json", ledger)
    monkeypatch.setattr(drift, "_gh_json", lambda argv, timeout: [])
    monkeypatch.setattr(
        drift, "_gh_pr_states", lambda urls, timeout: ({url: MERGED for url in urls}, None)
    )
    # One page at a time, so the pages are asked for in the order given.
    monkeypatch.setattr(drift, "EVENT_READERS", 1)
    assert drift.main(["--scratch", str(tmp_path), "--repo", "acme/repo"]) == 0
    return timeouts, capsys.readouterr().out.splitlines()


def full_page(*events: dict) -> tuple[dict, None]:
    return dict(events=list(events), truncated=True), None


AT_TWO = "2026-11-01T10:02:00.000Z"


def test_a_failed_link_page_keeps_what_was_read_and_is_not_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    pages = [full_page(link_event(2, "ITEM2", AT_TWO, pr_url(2))),
             (None, "ledger unreadable: boom")]
    timeouts, lines = run_on_pages(load_drift(), tmp_path, monkeypatch, capsys, pages)
    assert len(timeouts) == 2, "no page is asked for after a failed one"
    assert lines[0] == (
        "ledger-drift: PR links not all read: ledger unreadable: boom; 1 link events read, "
        "the number not read is unknown, so D1 and D6 may miss items"
    )
    assert f"D1 ITEM2 open; {pr_url(2)} MERGED {MERGED_AT}" in lines
    assert lines[-1] == "ledger-drift: 2 findings"


def test_link_reading_stops_at_its_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    pages = [full_page(link_event(3, "ITEM3", "2026-11-01T10:03:00.000Z", pr_url(3))),
             full_page(link_event(2, "ITEM2", AT_TWO, pr_url(2)))]
    timeouts, lines = run_on_pages(
        load_drift(), tmp_path, monkeypatch, capsys, pages, seconds=40
    )
    assert timeouts == [30, 20], "a page keeps 30 s, cut to what is left of the budget"
    assert lines[0] == (
        "ledger-drift: PR links not all read: the 60s budget ran out; 2 link events read, "
        "the number not read is unknown, so D1 and D6 may miss items"
    )


@pytest.mark.parametrize("at", [None, "yesterday"])
def test_a_full_page_with_no_readable_time_is_reported_as_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    at: str | None,
) -> None:
    pages = [full_page(link_event(2, "ITEM2", at, pr_url(2)))]
    timeouts, lines = run_on_pages(load_drift(), tmp_path, monkeypatch, capsys, pages)
    assert len(timeouts) == 1
    assert lines[0].startswith(
        "ledger-drift: PR links not all read: a page has no readable time to page from;"
    ), lines


def test_the_links_are_the_ones_a_card_shows(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(ROOT / "skills" / "_lib"))
    from ledger.card import _projected_links

    drift = load_drift()
    linked, done = "item.linked", "loop.done"
    # Each row: event id, kind, payload. One item, in the order the ledger holds them.
    rows = [
        (1, done, dict(operation="build", target=pr_url(1))),
        (2, linked, dict(rel="pr", target=pr_url(2))),
        (3, linked, dict(rel="branch", target=pr_url(3))),
        (4, done, dict(operation="review", target=pr_url(4))),
        (5, linked, dict(rel="pr", target=pr_url(2))),
        (6, done, dict(operation="build", target=pr_url(2))),
        (7, linked, dict(rel="pr", target=pr_url(1))),
        (8, done, dict(operation="build", target=pr_url(8))),
        (9, done, dict(operation="build", target=pr_url(8))),
        (10, done, dict(operation="build")),
    ]
    events = [SimpleNamespace(id=i, kind=kind, payload=payload) for i, kind, payload in rows]
    card = [
        row["target"] for row in _projected_links(events)
        if row["rel"] == "pr" and row["target"]
    ]
    listed = [dict(id=i, item_id="ITEM1", kind=kind, payload=payload) for i, kind, payload in rows]
    assert drift._pr_links_by_item(list(reversed(listed))) == {"ITEM1": card}
    assert card == [pr_url(2), pr_url(2), pr_url(1), pr_url(8)]


def test_ledger_timeout_exits_0(rig: Rig) -> None:
    gh_stub(rig.bin)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    # The copy shortens the query limit so a ledger that never answers is cheap to wait for.
    source = SCRIPT.read_text(encoding="utf-8")
    limit = "LEDGER_QUERY_TIMEOUT_SEC = 30\n"
    assert source.count(limit) == 1
    start = time.monotonic()
    result = run_beside_ledger(
        rig, "#!/bin/sh\nexec sleep 20\n", source.replace(limit, "LEDGER_QUERY_TIMEOUT_SEC = 1\n")
    )
    elapsed = time.monotonic() - start
    assert result.returncode == 0, result.stderr
    assert elapsed < 12, elapsed
    lines = result.stdout.splitlines()
    assert "ledger-drift: ledger unreadable: timed out" in lines, lines
    assert lines[-1].endswith(" findings")


def test_one_gh_failed_line_per_run(rig: Rig) -> None:
    gh_stub(rig.bin, fail=True)
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1", URL_AAA)
    rig.new_item("ITEM2")
    rig.link_pr("ITEM2", URL_ZZZ)
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM1, ITEM2",
    )
    lines = rig.lines(rig.run())
    gh_lines = [line for line in lines if line.startswith("ledger-drift: gh failed:")]
    assert len(gh_lines) == 1, lines



def test_id_in_text_trailing_period_matches() -> None:
    drift = load_drift()
    assert drift._id_in_text("ITEM9", "Finish ITEM9.")
    assert drift._id_in_text("ITEM9", "Finish ITEM9,")
    assert drift._id_in_text("ITEM9", "Finish ITEM9;")
    assert drift._id_in_text("ITEM9", "Finish ITEM9:")
    assert drift._id_in_text("ITEM9", "Finish ITEM9)")
    assert drift._id_in_text("ITEM9", "Finish ITEM9!")
    assert drift._id_in_text("ITEM9", "Finish ITEM9?")


def test_id_in_text_dotted_number_is_not_prefix() -> None:
    drift = load_drift()
    assert not drift._id_in_text("ITEM1", "ITEM1.5")
    assert not drift._id_in_text("ITEM1", "ITEM1_more")
    assert not drift._id_in_text("ITEM1", "ITEM1-x")


def test_id_in_text_period_then_id_char_continues() -> None:
    drift = load_drift()
    assert not drift._id_in_text("ITEM1", "feat/ITEM1._child")
    assert not drift._id_in_text("ITEM1", "ITEM1.-x")
    assert not drift._id_in_text("ITEM1", "ITEM1..")
    assert drift._id_in_text("ITEM1", "Finish ITEM1.")
    assert drift._id_in_text("ITEM1", "ITEM1.)")


def test_pr_identity_www_github_matches_canonical() -> None:
    drift = load_drift()
    canonical = drift._pr_identity("https://github.com/acme/repo/pull/7")
    www = drift._pr_identity("https://www.github.com/acme/repo/pull/7")
    assert canonical == ("acme", "repo", "7")
    assert www == canonical
    assert drift._pr_identity("https://api.github.com/acme/repo/pull/7") is None
    assert drift._pr_identity("https://notgithub.com/acme/repo/pull/7") is None


def test_pr_identity_rejects_non_pull_path() -> None:
    drift = load_drift()
    assert drift._pr_identity("https://github.com/acme/repo/issues/5") is None
    assert drift._pr_identity("https://github.com/o/r/pull/1") == ("o", "r", "1")


def test_pr_identity_rejects_non_http_scheme() -> None:
    drift = load_drift()
    assert drift._pr_identity("ftp://github.com/o/r/pull/1") is None
    assert drift._pr_identity("ssh://github.com/o/r/pull/1") is None
    assert drift._pr_identity("https://github.com/o/r/pull/1") == ("o", "r", "1")


def load_row_item():
    import importlib.util

    spec = importlib.util.spec_from_file_location("row_item_for_drift_hints", ROW_ITEM)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def check_fix_line_parses(row_item, fix: str) -> int:
    """Parse every row-item command in one fix line with row_item's own parser."""
    import shlex

    seen = 0
    for part in fix.split("&&"):
        words = shlex.split(part)
        assert words[0] == "row-item.sh", fix
        # parse_args is row_item's own grammar; a refusal is a Refusal carrying its line.
        # The row id and the --pr url are real values here, so they meet row_item's checks too.
        try:
            verb, positionals, options = row_item.parse_args(words[1:])
            row_item.check_row_id("id", positionals[0])
            if verb == "close" and "pr" in options:
                row_item.check_pr_url("pr", options["pr"])
        except row_item.Refusal as refusal:
            raise AssertionError(f"row-item rejects {part.strip()!r}: {refusal.line()}") from None
        seen += 1
    return seen


def test_every_printed_row_item_fix_is_a_valid_invocation(rig: Rig) -> None:
    listed = json_dumps(
        [
            {
                "number": 8,
                "headRefName": "feat/GHOST2",
                "url": "https://github.com/acme/repo/pull/8",
                "title": "work",
            }
        ]
    )
    gh_stub(
        rig.bin,
        list_json=listed,
        view_json=json_dumps({"state": "MERGED", "mergedAt": MERGED_AT}),
    )
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    rig.link_pr("ITEM1")
    # A legacy rm- item and a non-canonical stored PR link also reach the D1 hint.
    rig.new_item("rm-ITEM2")
    rig.claim("rm-ITEM2", "seat-a")
    rig.link_pr_stored("rm-ITEM2", URL_AAA + "/")
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM1, ITEM2, GHOST1",
    )
    seed_seat(
        rig.director,
        rig.tmp / "seat-dead",
        "seat-dead",
        DEAD_PID,
        rows="ROWS: GHOST2",
    )
    lines = rig.lines(rig.run())
    fixes = [line[len("fix: "):] for line in lines if line.startswith("fix: row-item.sh ")]
    findings = [line for line in lines if line.startswith(("D1 ", "D3 "))]
    # Guard against a vacuous pass: both D1 items and both D3 sources must have printed.
    assert sum(line.startswith("D1 ") for line in findings) == 2, lines
    assert any(line.startswith("D3 GHOST1 in seat-a's") for line in findings), lines
    assert any(line.startswith("D3 GHOST2 in branch") for line in findings), lines
    assert len(fixes) == 4, lines
    row_item = load_row_item()
    commands = sum(check_fix_line_parses(row_item, fix) for fix in fixes)
    assert commands == 6
    assert f"row-item.sh close ITEM2 --pr {URL_AAA} --why '<reason>' {WHO}" in fixes


def fill_identity(fix: str) -> str:
    """Replace only the identity placeholders; every text placeholder stays as printed."""
    return (
        fix.replace("'<harness>'", "harness-x")
        .replace("'<agent>'", "agent-x")
        .replace("'<seat>'", "seat-x")
    )


def test_printed_hints_still_refuse_when_only_the_identity_is_filled_in(rig: Rig) -> None:
    gh_stub(
        rig.bin,
        list_json=json_dumps(
            [
                {
                    "number": 8,
                    "headRefName": "feat/GHOST2",
                    "url": "https://github.com/acme/repo/pull/8",
                    "title": "work",
                }
            ]
        ),
        view_json=json_dumps({"state": "MERGED", "mergedAt": MERGED_AT}),
    )
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    rig.link_pr("ITEM1")
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM1, GHOST1",
    )
    seed_seat(
        rig.director,
        rig.tmp / "seat-dead",
        "seat-dead",
        DEAD_PID,
        rows="ROWS: GHOST2",
    )
    lines = rig.lines(rig.run())
    fixes = [line[len("fix: "):] for line in lines if line.startswith("fix: row-item.sh ")]
    assert len(fixes) == 3, lines
    row_item = load_row_item()
    import shlex

    # row_item's own parse and validate path, with a real --db so only the text fields can refuse.
    refusals: dict[str, list[str]] = {"close": [], "ensure": [], "claim": []}
    for fix in fixes:
        for part in fill_identity(fix).split("&&"):
            words = shlex.split(part)
            verb, positionals, options = row_item.parse_args([*words[1:], "--db", "unused.db"])
            try:
                row_item.validate(verb, positionals, options)
            except row_item.Refusal as refusal:
                refusals[verb].append(refusal.line())
            else:
                refusals[verb].append("accepted")
    # Every close and every ensure is still refused, on the text field the hint left open;
    # the claim half of ensure-and-claim carries no text placeholder, so it validates.
    assert refusals["close"] == ["row_item_bad_label why"], refusals
    assert refusals["ensure"] == ["row_item_bad_label title"] * 2, refusals
    assert refusals["claim"] == ["accepted"] * 2, refusals


def test_ensure_hint_source_placeholder_is_refused_once_the_title_is_filled_in() -> None:
    import shlex

    drift = load_drift()
    row_item = load_row_item()
    fix = fill_identity(drift._ensure_claim_hint("GHOST1")).replace("'<title>'", "a-title")
    words = shlex.split(fix.split("&&")[0])
    assert words[:3] == ["row-item.sh", "ensure", "GHOST1"], words
    verb, positionals, options = row_item.parse_args([*words[1:], "--db", "unused.db"])
    assert options["source"] == "<source>"
    with pytest.raises(row_item.Refusal) as refusal:
        row_item.validate(verb, positionals, options)
    assert refusal.value.line() == "row_item_bad_label source"


def test_close_hint_strips_only_a_lower_case_rm_prefix() -> None:
    import shlex

    drift = load_drift()
    words = shlex.split(drift._close_hint("rm-ITEM3", URL))
    assert words[:3] == ["row-item.sh", "close", "ITEM3"], words
    assert load_row_item().check_row_id("id", words[2]) == "ITEM3"
    for item_id in ("RM-ITEM3", "Rm-ITEM3", "rM-ITEM3"):
        hint = drift._close_hint(item_id, URL)
        assert hint == (
            f"none: {item_id} is not addressable by row-item "
            "(its rm- prefix is not lower case); close it with the ledger CLI"
        )
        assert "row-item.sh" not in hint


def item_status(db: Path, item_id: str) -> str:
    import json

    env = os.environ.copy()
    env["LEDGER_HARNESS"] = "test"
    proc = subprocess.run(
        [sys.executable, str(LEDGER), "--json", "--db", str(db), "query", f"--item={item_id}"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["data"]["items"][0]["status"]


def test_printed_fix_for_an_upper_case_rm_item_never_closes_the_bare_item(rig: Rig) -> None:
    import shlex

    gh_stub(
        rig.bin,
        view_json=json_dumps({"state": "MERGED", "mergedAt": MERGED_AT}),
    )
    rig.new_item("RM-ITEM3")
    rig.link_pr("RM-ITEM3")
    rig.new_item("ITEM3")
    lines = rig.lines(rig.run())
    # Guard against a vacuous pass: the drift on RM-ITEM3 must have printed a finding and a fix.
    findings = [line for line in lines if line.startswith("D1 ")]
    assert len(findings) == 1 and findings[0].startswith("D1 RM-ITEM3 open;"), lines
    fixes = [line[len("fix: "):] for line in lines if line.startswith("fix: ")]
    assert len(fixes) == 1, lines
    placeholders = {
        "'<harness>'": "harness-x",
        "'<agent>'": "agent-x",
        "'<seat>'": "seat-x",
        "'<reason>'": "merged",
        "'<title>'": "title-x",
        "'<source>'": "source-x",
    }
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEDGER_")}
    env["HOME"] = str(rig.tmp / "home")
    (rig.tmp / "home").mkdir()
    for fix in fixes:
        for part in fix.split("&&"):
            if not part.strip().startswith("row-item.sh "):
                continue
            for name, value in placeholders.items():
                part = part.replace(name, value)
            argv = shlex.split(part)[1:]
            subprocess.run(
                ["bash", str(ROOT / "scripts" / "row-item.sh"), *argv, "--db", str(rig.db)],
                capture_output=True, text=True, env=env, check=False, timeout=300,
            )
    assert item_status(rig.db, "ITEM3") == "open"
    assert item_status(rig.db, "RM-ITEM3") == "open"
    assert fixes[0].startswith("none: RM-ITEM3 is not addressable by row-item"), fixes


def test_fix_line_check_rejects_the_old_hints() -> None:
    row_item = load_row_item()
    for old in (
        f"row-item.sh close ITEM1 --pr {URL}",
        "row-item.sh ensure GHOST1 ... && claim",
    ):
        with pytest.raises(AssertionError, match="row-item rejects"):
            check_fix_line_parses(row_item, old)


def json_dumps(value) -> str:
    import json

    return json.dumps(value)


OTHER_SESSION = "00000000-1111-4222-8333-444444444444"


def test_holder_session_differing_from_the_watch_session_is_d2(rig: Rig) -> None:
    # LEDGER-DRIFT-HOLDER-UUID-JOIN1: seat-a is live, but its watch row names another
    # session than the one that holds the claim, so the claim has no live holder.
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", f"seat-a@{SESSION}")
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM2",
        watch_session=OTHER_SESSION,
    )
    lines = rig.lines(rig.run())
    assert (
        f"D2 ITEM1 claimed by seat-a@{SESSION}; no live seat "
        f"(session mismatch: holder session {SESSION}, live launch session {OTHER_SESSION}); claim age 0h"
    ) in lines


def test_holder_session_equal_to_the_watch_session_is_clean(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", f"seat-a@{SESSION}")
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM1",
        watch_session=SESSION,
    )
    assert rig.lines(rig.run()) == ["ledger-drift: 0 findings"]


def test_holder_session_mismatch_also_expires_to_d2_not_d4(rig: Rig) -> None:
    # An expired lease held by another session of a live name is not "holder alive".
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim_ago("ITEM1", f"seat-a@{SESSION}", ttl=60, ago=3600)
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM2",
        watch_session=OTHER_SESSION,
    )
    lines = rig.lines(rig.run())
    assert any(line.startswith(f"D2 ITEM1 claimed by seat-a@{SESSION}; no live seat (session mismatch") for line in lines), lines
    assert not any(line.startswith("D4 ") for line in lines), lines


def test_holder_session_mismatch_is_d5_when_that_launch_names_the_item(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", f"seat-a@{SESSION}")
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM1",
        watch_session=OTHER_SESSION,
    )
    lines = rig.lines(rig.run())
    assert (
        f"D5 ITEM1 claimed by seat-a@{SESSION} in ledger; "
        f"seat-a (session {OTHER_SESSION})'s ROWS line names it"
    ) in lines


def test_launch_without_a_watch_row_falls_back_to_the_name_and_says_so(rig: Rig) -> None:
    # The launch has no session (no watch row): the name alone decides, and a D4 finding
    # resting on that match says so.
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim_ago("ITEM1", f"seat-a@{SESSION}", ttl=60, ago=3600)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(rig.run())
    matched = [line for line in lines if line.startswith("D4 ITEM1 lease expired ")]
    assert len(matched) == 1, lines
    assert matched[0].endswith(
        f"; holder seat-a@{SESSION} alive (matched by name only: the launch records no session)"
    )
    assert not any(line.startswith(("D2 ", "D5 ")) for line in lines), lines


def test_bare_label_holder_falls_back_to_the_name_and_says_so(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim_ago("ITEM1", "seat-a", ttl=60, ago=3600)
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ROWS: ITEM1",
        watch_session=SESSION,
    )
    lines = rig.lines(rig.run())
    matched = [line for line in lines if line.startswith("D4 ITEM1 lease expired ")]
    assert len(matched) == 1, lines
    assert matched[0].endswith(
        "; holder seat-a alive (matched by name only: the holder carries no session)"
    )
    assert not any(line.startswith(("D2 ", "D5 ")) for line in lines), lines


def test_a_relaunch_without_a_watch_row_forgets_the_old_watch_session(rig: Rig) -> None:
    # The first launch watched session OTHER_SESSION; the same name then launched again
    # with no watch row. The old session is not the new launch's, so the claim held by
    # SESSION is matched by name, not called a mismatch against a stale session.
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", f"seat-a@{SESSION}")
    seat = rig.tmp / "seat-a"
    seed_seat(rig.director, seat, "seat-a", os.getpid(), rows="ROWS: ITEM1", watch_session=OTHER_SESSION)
    seed_seat(rig.director, seat, "seat-a", os.getpid(), rows="ROWS: ITEM1")
    assert rig.lines(rig.run()) == ["ledger-drift: 0 findings"]


def test_items_line_status_with_comma() -> None:
    # LS3-H18: the documented status form may hold ", "; it never starts a new item.
    drift = load_drift()
    assert drift.parse_items_line("ITEMS: A (waiting, blocked), B") == ["A", "B"]
    assert drift.parse_items_line("ITEMS: A (x, y, z)") == ["A"]
    assert drift.parse_items_line("ITEMS: A, B (done, but, late), C.1") == ["A", "B", "C.1"]


def test_items_line_status_with_comma_gives_no_false_d3(rig: Rig) -> None:
    gh_stub(rig.bin)
    seed_seat(
        rig.director,
        rig.tmp / "seat-a",
        "seat-a",
        os.getpid(),
        rows="ITEMS: GHOST1 (waiting, blocked), GHOST2",
        kind="continuation",
    )
    lines = rig.lines(rig.run())
    assert "D3 GHOST1 in seat-a's ROWS/ITEMS line; no item" in lines
    assert "D3 GHOST2 in seat-a's ROWS/ITEMS line; no item" in lines
    assert not any("blocked)" in line for line in lines), lines


def test_items_line_near_misses_are_named_findings() -> None:
    # LS3-H18: a malformed ITEMS value is a named finding, never a crash or an empty set.
    drift = load_drift()
    for line, reason in (
        ("ITEMS: A (waiting, blocked, B", "items_line_parens"),
        ("ITEMS: A (waiting, blocked)),", "items_line_empty_slot"),
        ("ITEMS: A (waiting, blocked),B", "items_line_malformed"),
        ("ITEMS: A ((waiting, nested)), B", "items_line_parens"),
    ):
        try:
            drift.parse_items_line(line)
        except ValueError as exc:
            assert str(exc) == reason, (line, str(exc))
        else:
            raise AssertionError(f"{line!r} parsed")


def test_scratch_regular_file_is_a_finding(rig: Rig) -> None:
    # LS3-H19: a path that exists but is not a directory is a named finding, not a clean
    # "0 findings" that read no launch records.
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    not_a_dir = rig.tmp / "scratch-file"
    not_a_dir.write_text("not a directory\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--scratch", str(not_a_dir), "--db", str(rig.db)],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": str(rig.bin) + os.pathsep + os.environ.get("PATH", "")},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert f"ledger-drift: scratch not a directory: {not_a_dir}" in lines, lines
    assert lines[-1] != "ledger-drift: 0 findings"


def test_ledger_unreadable_suppresses_d3(rig: Rig) -> None:
    # LS3-H20: with an unreadable ledger, item absence is unknown. The unreadable finding
    # stays, and neither D3 check (a live seat's row, an open PR's branch) reports.
    listed = json_dumps(
        [{"number": 7, "headRefName": "feat/GHOST2", "url": URL, "title": "work"}]
    )
    gh_stub(rig.bin, list_json=listed)
    seed_seat(rig.director, rig.tmp / "seat-live", "seat-live", os.getpid(), rows="ROWS: GHOST1")
    seed_seat(rig.director, rig.tmp / "seat-dead", "seat-dead", DEAD_PID, rows="ROWS: GHOST2")
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--scratch",
            str(rig.director),
            "--db",
            str(rig.tmp / "no-such.db"),
            "--repo",
            rig.repo,
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": str(rig.bin) + os.pathsep + os.environ.get("PATH", "")},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert any(line.startswith("ledger-drift: ledger unreadable") for line in lines), lines
    assert "ledger-drift: D3 skipped: the ledger query failed, so item absence is unknown" in lines
    assert not any(line.startswith("D3 ") for line in lines), lines


# --- LOOP-CLAIM-LEASE1 tests --------------------------------------------------------
# A D2 finding reports the claim's age; a lease-less claim over 7 days gets one release
# command that row-item accepts (or, for a loop-managed item, the reconcile ticket).

DAY = 24 * 60 * 60
# A margin inside the unit for an aged write that a test reads back as a whole count: it
# absorbs a small backward step of the wall clock on CI runners between the write and the
# drift read, which would otherwise floor an exact multiple down by one.
CLOCK_SLACK = 60 * 60  # whole-day reads: stays under the next day
HOUR_CLOCK_SLACK = 5 * 60  # whole-hour reads: stays under the next hour
RELEASE_FIX = "row-item.sh release {row} --from {holder} --to '<seat>' " + WHO
DEFAULT_D2_FIX = "re-claim for the seat that holds it, or state --status open"


def release_fix(rig: "Rig", row: str, holder: str) -> str:
    """The release command printed for a run given `--db`: it names that database."""
    return RELEASE_FIX.format(row=row, holder=holder) + f" --db {shlex.quote(str(rig.db))}"

# The ledger CLI at an earlier clock: both the lease clock and the clock that stamps an
# event's recorded_at move back `ago` seconds, so a claim is recorded as if made then.
LEDGER_AT_RECORDED = """
import importlib.machinery, importlib.util, sys
from datetime import UTC, datetime, timedelta
root, ago, *argv = sys.argv[1:]
sys.path.insert(0, root + "/skills/_lib")
import ledger.lease as lease
import ledger.store as store
shift = timedelta(seconds=float(ago))
real_now = lease.now
lease.now = lambda: real_now() - shift
store._now = lambda: (datetime.now(UTC) - shift).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
loader = importlib.machinery.SourceFileLoader("ledger_cli", root + "/scripts/ledger")
spec = importlib.util.spec_from_loader("ledger_cli", loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)
sys.exit(module.main(argv))
"""

MANAGE_LOOP = """
import sys, uuid
sys.path.insert(0, sys.argv[1] + "/skills/_lib")
from ledger import loop, store
with store.open_ledger(sys.argv[2]) as lg:
    loop.manage_item(lg, sys.argv[3], idempotency_key=uuid.uuid4().hex, harness="loop-test")
"""


def ledger_write_aged(db: Path, ago: int, *args: str) -> None:
    env = os.environ.copy()
    env["LEDGER_HARNESS"] = "test"
    result = subprocess.run(
        [sys.executable, "-B", "-I", "-c", LEDGER_AT_RECORDED, str(ROOT), str(ago), "--db", str(db), *args],
        capture_output=True, text=True, env=env, check=False,
    )
    assert result.returncode == 0, result.stderr


def claim_leaseless(rig: Rig, item_id: str, holder: str, ago: int) -> None:
    """A claim with no lease stamp (`ledger state`, not `ledger claim`), made `ago` seconds back."""
    ledger_write_aged(
        rig.db, ago, "state", item_id, "--status", "claimed", "--owner", holder, "--claim", holder
    )


def claim_leased(rig: Rig, item_id: str, holder: str, ago: int) -> None:
    ledger_write_aged(
        rig.db, ago, "claim", item_id, "--owner", holder, "--claim", holder, "--ttl", str(30 * DAY)
    )


def open_aged(rig: Rig, item_id: str, ago: int) -> None:
    ledger_write_aged(rig.db, ago, "state", item_id, "--status", "open")


def manage_loop(rig: Rig, item_id: str) -> None:
    result = subprocess.run(
        [sys.executable, "-B", "-I", "-c", MANAGE_LOOP, str(ROOT), str(rig.db), item_id],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


def d2_for(rig: Rig, item_id: str = "ITEM1", holder: str = "seat-a") -> tuple[str, str]:
    """The one D2 line for the item and its fix line (a dead launch holds nothing)."""
    gh_stub(rig.bin)
    seed_seat(rig.director, rig.tmp / holder, holder, DEAD_PID, rows="ROWS: NOTHING")
    lines = rig.lines(rig.run())
    at = [i for i, line in enumerate(lines) if line.startswith(f"D2 {item_id} ")]
    assert len(at) == 1, lines
    assert lines[at[0] + 1].startswith("fix: "), lines
    return lines[at[0]], lines[at[0] + 1][len("fix: "):]


def run_printed(
    rig: Rig, fix: str, *, ledger_db_env: Path | None = None, append_db: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run a printed row-item command with the identity placeholders filled in.

    A command that names no database gets the rig's appended (`append_db`); with
    `ledger_db_env` the environment's LEDGER_DB names another ledger, so only a --db in
    the printed command itself can reach the rig's."""
    home = rig.tmp / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEDGER_")}
    env["HOME"] = str(home)
    if ledger_db_env is not None:
        env["LEDGER_DB"] = str(ledger_db_env)
    argv = shlex.split(fill_identity(fix))[1:]
    if append_db and "--db" not in argv:
        argv += ["--db", str(rig.db)]
    return subprocess.run(
        ["bash", str(ROW_ITEM.parent / "row-item.sh"), *argv],
        capture_output=True, text=True, env=env, check=False, timeout=300,
    )


def test_d2_reports_the_claim_age_in_whole_days(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 3 * DAY + 5 * 3600)
    line, fix = d2_for(rig)
    assert line == f"D2 ITEM1 claimed by seat-a; no live seat (pid {DEAD_PID} gone); claim age 3d"
    assert fix == DEFAULT_D2_FIX


def test_d2_reports_the_claim_age_in_hours_under_a_day(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 5 * 3600 + HOUR_CLOCK_SLACK)
    line, fix = d2_for(rig)
    assert line.endswith("; claim age 5h"), line
    assert fix == DEFAULT_D2_FIX


def test_age_text_boundaries() -> None:
    drift = load_drift()
    assert drift._age_text(None) == "unknown"
    assert drift._age_text(0) == "0h"
    assert drift._age_text(3599) == "0h"
    assert drift._age_text(3600) == "1h"
    assert drift._age_text(DAY - 1) == "23h"
    assert drift._age_text(DAY) == "1d"
    assert drift._age_text(8 * DAY + 3600) == "8d"


def test_leaseless_claim_over_seven_days_gets_a_release_that_row_item_accepts(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 8 * DAY + CLOCK_SLACK)
    line, fix = d2_for(rig)
    assert line.endswith("; claim age 8d"), line
    assert fix == release_fix(rig, "ITEM1", "seat-a"), fix
    assert item_status(rig.db, "ITEM1") == "claimed"
    # The suggestion is accepted for this item, not only well-formed.
    ran = run_printed(rig, fix)
    assert ran.returncode == 0 and ran.stderr == "", (ran.returncode, ran.stderr)
    assert item_status(rig.db, "ITEM1") == "open"


def test_leaseless_legacy_rm_item_is_released_by_its_bare_id(rig: Rig) -> None:
    rig.new_item("rm-ITEM1")
    claim_leaseless(rig, "rm-ITEM1", "seat-a", 8 * DAY)
    line, fix = d2_for(rig, item_id="rm-ITEM1")
    assert fix == release_fix(rig, "ITEM1", "seat-a"), fix
    ran = run_printed(rig, fix)
    assert ran.returncode == 0 and ran.stderr == "", (ran.returncode, ran.stderr)
    assert item_status(rig.db, "rm-ITEM1") == "open"


def test_leaseless_claim_under_seven_days_gets_no_release(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 6 * DAY + 23 * 3600)
    line, fix = d2_for(rig)
    assert line.endswith("; claim age 6d"), line
    assert fix == DEFAULT_D2_FIX


def test_leased_claim_over_seven_days_gets_no_leaseless_release(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leased(rig, "ITEM1", "seat-a", 8 * DAY + CLOCK_SLACK)
    line, fix = d2_for(rig)
    assert line.endswith("; claim age 8d"), line
    assert fix == DEFAULT_D2_FIX


def test_the_flag_is_strictly_over_seven_days() -> None:
    from datetime import UTC, datetime

    drift = load_drift()
    facts = drift.ClaimFacts(datetime(2026, 11, 1, tzinfo=UTC), leased=False, loop_managed=False)
    assert drift.LEASELESS_FLAG_SECONDS == 7 * DAY
    assert drift._d2_fix("ITEM1", "seat-a", facts, 7 * DAY) == DEFAULT_D2_FIX
    # The ids drift read are an input of the release hint: with no rm-ITEM1 among them the
    # bare id lands on ITEM1.
    ids = frozenset({"ITEM1"})
    assert drift._d2_fix("ITEM1", "seat-a", facts, 7 * DAY, ids) == DEFAULT_D2_FIX
    assert drift._d2_fix("ITEM1", "seat-a", facts, 7 * DAY + 1, ids) == RELEASE_FIX.format(
        row="ITEM1", holder="seat-a"
    )


def test_loop_managed_leaseless_claim_names_the_reconcile_ticket_not_a_command(rig: Rig) -> None:
    rig.new_item("ITEM1")
    manage_loop(rig, "ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 8 * DAY + CLOCK_SLACK)
    line, fix = d2_for(rig)
    assert line.endswith("; claim age 8d"), line
    assert "LOOP-RECONCILE-MERGED1" in fix, fix
    assert "row-item.sh" not in fix, fix
    # The command the generic path would print is refused for this item: it is a
    # finding that writes nothing, and the claim stays.
    ran = run_printed(rig, RELEASE_FIX.format(row="ITEM1", holder="seat-a"))
    assert ran.returncode == 0, ran.stderr
    assert ran.stderr.split() == ["row_item_loop_held", "ITEM1"], ran.stderr
    assert item_status(rig.db, "ITEM1") == "claimed"


def test_loop_managed_claim_under_seven_days_keeps_the_standing_fix(rig: Rig) -> None:
    rig.new_item("ITEM1")
    manage_loop(rig, "ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 2 * DAY)
    line, fix = d2_for(rig)
    assert fix == DEFAULT_D2_FIX


def test_claim_age_counts_from_the_run_that_put_the_holder_on_the_item(rig: Rig) -> None:
    # Claimed 10 days back and rewritten by the same holder a day back: one holding, 10d.
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 10 * DAY + CLOCK_SLACK)
    claim_leaseless(rig, "ITEM1", "seat-a", 1 * DAY)
    line, fix = d2_for(rig)
    assert line.endswith("; claim age 10d"), line
    assert fix == release_fix(rig, "ITEM1", "seat-a")


def test_claim_age_restarts_after_a_release(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 10 * DAY)
    open_aged(rig, "ITEM1", 9 * DAY)
    claim_leaseless(rig, "ITEM1", "seat-a", 2 * 3600 + HOUR_CLOCK_SLACK)
    line, fix = d2_for(rig)
    assert line.endswith("; claim age 2h"), line
    assert fix == DEFAULT_D2_FIX


def test_claim_age_restarts_when_the_holder_changes(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-b", 10 * DAY)
    claim_leaseless(rig, "ITEM1", "seat-a", 1 * DAY + CLOCK_SLACK)
    line, fix = d2_for(rig)
    assert line.endswith("; claim age 1d"), line
    assert fix == DEFAULT_D2_FIX


def run_with_ledger_wrapper(rig: Rig, body: str) -> subprocess.CompletedProcess[str]:
    """Run the check against a copy whose `ledger` is a wrapper around the real one."""
    wrapped = rig.tmp / "wrapped"
    wrapped.mkdir()
    (wrapped / "ledger-drift.py").write_bytes(SCRIPT.read_bytes())
    write_exec(
        wrapped / "ledger",
        f"#!{sys.executable}\nimport json, subprocess, sys\n"
        f"proc = subprocess.run([sys.executable, {str(LEDGER)!r}, *sys.argv[1:]],"
        " capture_output=True, text=True)\n"
        "out = proc.stdout\n" + body +
        "sys.stdout.write(out)\nsys.stderr.write(proc.stderr)\nsys.exit(proc.returncode)\n",
    )
    return subprocess.run(
        [
            sys.executable, str(wrapped / "ledger-drift.py"),
            "--scratch", str(rig.director), "--db", str(rig.db), "--repo", rig.repo,
        ],
        capture_output=True, text=True, check=False,
        env={**os.environ, "PATH": str(rig.bin) + os.pathsep + os.environ.get("PATH", "")},
    )


def test_unreadable_claim_time_is_age_unknown_with_no_release(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 8 * DAY)
    gh_stub(rig.bin)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID, rows="ROWS: NOTHING")
    result = run_with_ledger_wrapper(
        rig, 'if "item.state" in sys.argv[1:]:\n    out = "not json\\n"\n'
    )
    lines = rig.lines(result)
    assert (
        "ledger-drift: claim events not all read: ledger unreadable: non-json output; "
        "claim age unknown for 1 claims"
    ) in lines, lines
    line = next(line for line in lines if line.startswith("D2 ITEM1 "))
    assert line.endswith("; claim age unknown"), line
    assert f"fix: {DEFAULT_D2_FIX}" in lines, lines
    assert not any("row-item.sh release" in line for line in lines), lines


AT = "2026-11-01T00:00:00.000Z"


def state_event(event_id: int, payload: dict, at) -> dict:
    # Built with keywords, never as a JSON-shaped literal: the shared-repo ledger-leak
    # lint reads a literal with an id, an event kind and a payload as a ledger event.
    return dict(id=event_id, kind="item.state", payload=payload, recorded_at=at)


def test_a_claim_event_without_a_readable_time_is_age_unknown() -> None:
    drift = load_drift()
    claimed = dict(status="claimed", owner="a")
    good = state_event(2, claimed, AT)
    assert drift._claim_facts([good], 2) is not None
    for bad_time in (None, "", "yesterday", "2026-11-01 00:00:00", "2026-13-45T00:00:00.000Z"):
        assert drift._claim_facts([state_event(2, claimed, bad_time)], 2) is None, bad_time
    assert drift._claim_facts([good], 3) is None  # the newest state event is not in the export
    assert drift._claim_facts([good], None) is None
    assert drift._claim_facts("nope", 2) is None
    assert drift._claim_facts([good, "x"], 2) is None
    assert drift._claim_facts([state_event(2, dict(status="open"), AT)], 2) is None
    # A newest state that names the holder but is not a claim is not a claim.
    assert drift._claim_facts([state_event(2, dict(status="blocked", owner="a"), AT)], 2) is None


def test_a_non_claim_state_of_the_same_owner_breaks_the_claim_run() -> None:
    drift = load_drift()
    events = [
        state_event(1, dict(status="claimed", owner="a"), "2026-10-01T00:00:00.000Z"),
        state_event(2, dict(status="blocked", owner="a", blocked_by=["X"]), "2026-10-02T00:00:00.000Z"),
        state_event(3, dict(status="claimed", owner="a"), "2026-10-03T00:00:00.000Z"),
    ]
    facts = drift._claim_facts(events, 3)
    assert facts is not None and facts.claimed_at.day == 3, facts
    # The same events with the middle one a claim by the same holder are one run.
    events[1]["payload"] = dict(status="claimed", owner="a")
    facts = drift._claim_facts(events, 3)
    assert facts is not None and facts.claimed_at.day == 1, facts


def test_release_hint_never_prints_a_command_row_item_would_refuse() -> None:
    drift = load_drift()
    for item_id in ("RM-ITEM1", "Rm-ITEM1", "rM-ITEM1"):
        hint = drift._release_hint(item_id, "seat-a")
        assert hint.startswith(f"none: {item_id} is not addressable by row-item"), hint
        assert "row-item.sh" not in hint
    assert drift._release_hint("ITEM1", "bad holder").startswith("none: the holder of ITEM1")
    assert drift._release_hint("ITEM1", None).startswith("none: the holder of ITEM1")
    assert drift._release_hint("bad id!", "seat-a").startswith("none: bad id! is not a row-item label")
    # A uuid-suffixed holder is a label row-item takes.
    hint = drift._release_hint("rm-ITEM1", f"seat-a@{SESSION}")
    assert hint == RELEASE_FIX.format(row="ITEM1", holder=f"seat-a@{SESSION}"), hint
    check_fix_line_parses(load_row_item(), hint)


def test_row_item_label_grammar_is_the_one_row_item_uses() -> None:
    assert load_drift().ROW_ITEM_LABEL.pattern == load_row_item().LABEL_RE.pattern


def test_d2_age_and_suggestion_write_nothing(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 8 * DAY)
    gh_stub(rig.bin)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID, rows="ROWS: NOTHING")
    before = rig.db.read_bytes()
    mtime = rig.db.stat().st_mtime_ns
    lines = rig.lines(rig.run())
    assert any(line.startswith("D2 ITEM1 ") for line in lines), lines
    assert rig.db.read_bytes() == before
    assert rig.db.stat().st_mtime_ns == mtime


# `query` shows a claim whose lease has expired as `open` and keeps the stored value in
# `recorded_status` (`claimed`). The wrapper rewrites every claimed row of the real ledger
# into that shape, so a claim is still read as a claim there.
RECORDED_STATUS_BODY = (
    'if "query" in sys.argv[1:]:\n'
    "    envelope = json.loads(out.splitlines()[0])\n"
    '    for row in envelope["data"].get("items", []):\n'
    '        if row["status"] == "claimed":\n'
    '            row["recorded_status"] = "claimed"\n'
    '            row["status"] = "open"\n'
    "    out = json.dumps(envelope) + '\\n'\n"
)


def test_d2_fires_on_the_current_ledger_shape_status_claimed(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID, rows="ROWS: NOTHING")
    lines = rig.lines(rig.run())
    assert any(line.startswith("D2 ITEM1 claimed by seat-a;") for line in lines), lines


def test_d2_fires_on_the_next_ledger_shape_recorded_status_claimed(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID, rows="ROWS: NOTHING")
    lines = rig.lines(run_with_ledger_wrapper(rig, RECORDED_STATUS_BODY))
    assert any(line.startswith("D2 ITEM1 claimed by seat-a;") for line in lines), lines


def test_d2_does_not_fire_on_an_open_item_with_no_recorded_claim(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID, rows="ROWS: NOTHING")
    lines = rig.lines(run_with_ledger_wrapper(rig, RECORDED_STATUS_BODY))
    assert not any(line.startswith(("D2 ", "D5 ")) for line in lines), lines


def test_d5_fires_on_the_next_ledger_shape_recorded_status_claimed(rig: Rig) -> None:
    gh_stub(rig.bin)
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    seed_seat(rig.director, rig.tmp / "seat-b", "seat-b", os.getpid(), rows="ROWS: ITEM1")
    lines = rig.lines(run_with_ledger_wrapper(rig, RECORDED_STATUS_BODY))
    assert "D5 ITEM1 claimed by seat-a in ledger; seat-b's ROWS line names it" in lines, lines


# --- LOOP-CLAIM-LEASE1 r2: the release hint targets the reported item, in the database read ----
# row-item resolves <id> as rm-<id> when that item exists, else <id>, and `--db` else
# LEDGER_DB. A printed release command, filled in and run, releases the reported item in the
# database drift read and nothing else; otherwise a `none:` sentence says why.


def d2_fixes(rig: Rig, holder: str = "seat-a") -> dict[str, str]:
    """Every D2 item of the run mapped to its fix line (a dead launch holds nothing)."""
    gh_stub(rig.bin)
    seed_seat(rig.director, rig.tmp / holder, holder, DEAD_PID, rows="ROWS: NOTHING")
    lines = rig.lines(rig.run())
    found: dict[str, str] = {}
    for at, line in enumerate(lines):
        if line.startswith("D2 "):
            assert lines[at + 1].startswith("fix: "), lines
            found[line.split()[1]] = lines[at + 1][len("fix: "):]
    return found


def test_a_bare_item_shadowed_by_its_rm_twin_gets_no_command_and_says_why(rig: Rig) -> None:
    rig.new_item("ITEM1")
    rig.new_item("rm-ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 8 * DAY)
    claim_leaseless(rig, "rm-ITEM1", "seat-a", 8 * DAY)
    fixes = d2_fixes(rig)
    assert set(fixes) == {"ITEM1", "rm-ITEM1"}, fixes
    bare = fixes["ITEM1"]
    # row-item would act on rm-ITEM1 for `release ITEM1`, so no command is printed for ITEM1.
    assert bare.startswith("none: "), bare
    assert "row-item.sh" not in bare, bare
    assert "row-item resolves ITEM1 to rm-ITEM1, not ITEM1" in bare, bare
    # The legacy item's command, run, releases rm-ITEM1 and leaves ITEM1 claimed.
    assert fixes["rm-ITEM1"] == release_fix(rig, "ITEM1", "seat-a"), fixes
    ran = run_printed(rig, fixes["rm-ITEM1"])
    assert ran.returncode == 0 and ran.stderr == "", (ran.returncode, ran.stderr)
    assert item_status(rig.db, "rm-ITEM1") == "open"
    assert item_status(rig.db, "ITEM1") == "claimed"


def test_a_bare_item_with_an_unrelated_legacy_item_still_gets_its_command(rig: Rig) -> None:
    rig.new_item("ITEM1")
    rig.new_item("rm-OTHER")
    claim_leaseless(rig, "ITEM1", "seat-a", 8 * DAY)
    fixes = d2_fixes(rig)
    assert fixes == {"ITEM1": release_fix(rig, "ITEM1", "seat-a")}, fixes
    ran = run_printed(rig, fixes["ITEM1"])
    assert ran.returncode == 0 and ran.stderr == "", (ran.returncode, ran.stderr)
    assert item_status(rig.db, "ITEM1") == "open"


def test_a_database_path_with_a_space_round_trips_and_the_command_releases_there_only(
    rig: Rig,
) -> None:
    spaced = rig.tmp / "my ledgers"
    spaced.mkdir()
    rig.db = spaced / "ledger.db"
    other = rig.tmp / "other.db"
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 8 * DAY)
    # The same item, claimed the same way, in the ledger the reader's LEDGER_DB names.
    ledger_write(
        other, "new", "--type", "ticket", "--title", "t", "--id", "ITEM1", "--source", "test:ITEM1"
    )
    ledger_write_aged(
        other, 8 * DAY, "state", "ITEM1", "--status", "claimed", "--owner", "seat-a",
        "--claim", "seat-a",
    )
    line, fix = d2_for(rig)
    words = shlex.split(fix)
    assert " " in str(rig.db)
    assert words[-2:] == ["--db", str(rig.db)], words
    assert fix == release_fix(rig, "ITEM1", "seat-a"), fix
    ran = run_printed(rig, fix, ledger_db_env=other, append_db=False)
    assert ran.returncode == 0 and ran.stderr == "", (ran.returncode, ran.stderr)
    assert item_status(rig.db, "ITEM1") == "open"
    assert item_status(other, "ITEM1") == "claimed"


def test_a_run_given_no_database_prints_a_command_that_names_none(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 8 * DAY)
    gh_stub(rig.bin)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID, rows="ROWS: NOTHING")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--scratch", str(rig.director), "--repo", rig.repo],
        capture_output=True, text=True, check=False,
        env={
            **os.environ,
            "PATH": str(rig.bin) + os.pathsep + os.environ.get("PATH", ""),
            "LEDGER_DB": str(rig.db),
        },
    )
    lines = rig.lines(result)
    at = next(i for i, line in enumerate(lines) if line.startswith("D2 ITEM1 "))
    assert lines[at + 1] == "fix: " + RELEASE_FIX.format(row="ITEM1", holder="seat-a"), lines
    assert "--db" not in lines[at + 1]


def test_release_hint_resolution_table() -> None:
    drift = load_drift()
    row_item = load_row_item()
    both = frozenset({"ITEM1", "rm-ITEM1"})
    plain = RELEASE_FIX.format(row="ITEM1", holder="seat-a")
    # A reported rm-X: the printed X always lands on it (row-item tries rm-X first).
    assert drift._release_hint("rm-ITEM1", "seat-a", both) == plain
    assert drift._release_hint("rm-ITEM1", "seat-a", frozenset({"rm-ITEM1"})) == plain
    assert drift._release_hint("rm-ITEM1", "seat-a", None) == plain
    # A reported X lands on it only when no rm-X exists in what drift read.
    assert drift._release_hint("ITEM1", "seat-a", frozenset({"ITEM1", "rm-OTHER"})) == plain
    shadowed = drift._release_hint("ITEM1", "seat-a", both)
    assert shadowed.startswith("none: row-item resolves ITEM1 to rm-ITEM1, not ITEM1;"), shadowed
    assert "row-item.sh" not in shadowed
    # An unknown or cut-short read is doubt: no command for a bare id.
    unknown = drift._release_hint("ITEM1", "seat-a", None)
    assert unknown.startswith("none: whether row-item would resolve ITEM1 to ITEM1 is unknown"), unknown
    assert "row-item.sh" not in unknown


def test_release_hint_prints_no_command_for_a_row_id_row_item_refuses() -> None:
    drift = load_drift()
    row_item = load_row_item()
    ids = frozenset({"rm-", "rm-rm-X", "rm-ITEM1-r2fix", "rm-X-fix-r1", "rm-Y-R3CIFIX"})
    for item_id in sorted(ids):
        hint = drift._release_hint(item_id, "seat-a", ids)
        assert hint.startswith("none: "), (item_id, hint)
        assert "row-item.sh" not in hint, (item_id, hint)
    # Each refused row id is one row-item itself refuses; each accepted one it takes.
    options = {"db": "x.db", "harness": "h", "agent": "a", "from": "seat-a", "to": "seat-b"}
    for row in ("rm-X", "ITEM1-r2fix", "X-fix-r1", "Y-R3CIFIX", "rm-ITEM1-r2fix"):
        with pytest.raises(row_item.Refusal):
            row_item.validate("release", [row], options)
    for row in ("ITEM1", "ITEM1-r2", "X-fixed"):
        row_item.validate("release", [row], options)
        hint = drift._release_hint(row, "seat-a", frozenset({row}))
        assert hint.startswith("row-item.sh release "), (row, hint)


def test_row_id_round_patterns_are_the_ones_row_item_uses() -> None:
    drift, row_item = load_drift(), load_row_item()
    assert drift.ROW_ITEM_ROUND_END.pattern == row_item.ROUND_END_RE.pattern
    assert drift.ROW_ITEM_ROUND_END.flags == row_item.ROUND_END_RE.flags
    assert drift.ROW_ITEM_ROUND_FIX.pattern == row_item.ROUND_FIX_RE.pattern
    assert drift.ROW_ITEM_ROUND_FIX.flags == row_item.ROUND_FIX_RE.flags


def test_release_hint_names_the_database_by_its_absolute_quoted_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drift = load_drift()
    ids = frozenset({"ITEM1"})
    spaced = tmp_path / "a b" / "it's.db"
    hint = drift._release_hint("ITEM1", "seat-a", ids, str(spaced))
    words = shlex.split(hint)
    assert words[-2:] == ["--db", str(spaced)], words
    assert hint.endswith(" --db " + shlex.quote(str(spaced))), hint
    # A relative path is made absolute against this run's directory, so a reader's own
    # directory cannot point it at another ledger.
    monkeypatch.chdir(tmp_path)
    hint = drift._release_hint("ITEM1", "seat-a", ids, "rel/l.db")
    assert shlex.split(hint)[-2:] == ["--db", str(tmp_path / "rel" / "l.db")], hint
    # A none sentence names no database and no command.
    refused = drift._release_hint("ITEM1", "bad holder", ids, str(spaced))
    assert refused.startswith("none: ") and "--db" not in refused, refused


def test_a_truncated_ledger_read_prints_no_command_for_a_bare_item(rig: Rig) -> None:
    rig.new_item("ITEM1")
    claim_leaseless(rig, "ITEM1", "seat-a", 8 * DAY)
    gh_stub(rig.bin)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID, rows="ROWS: NOTHING")
    result = run_with_ledger_wrapper(
        rig,
        'if "query" in sys.argv[1:]:\n'
        "    envelope = json.loads(out.splitlines()[0])\n"
        '    envelope["data"]["truncated"] = True\n'
        "    out = json.dumps(envelope) + '\\n'\n",
    )
    lines = rig.lines(result)
    assert "ledger-drift: query truncated" in lines, lines
    at = next(i for i, line in enumerate(lines) if line.startswith("D2 ITEM1 "))
    assert lines[at + 1].startswith("fix: none: whether row-item would resolve ITEM1"), lines
    assert not any("row-item.sh release" in line for line in lines), lines


# --- the run ends inside its caller's shell call ------------------------------------------
# Claim facts come from one listing, PR states from batched GraphQL queries, every call is
# cut to a run budget, whatever was not read is a finding, and findings print as found.


def source_with(**limits: int) -> str:
    """The script with some of its limits changed."""
    source = SCRIPT.read_text(encoding="utf-8")
    drift = load_drift()
    for name, value in limits.items():
        whole = f"\n{name} = {getattr(drift, name)}\n"
        assert source.count(whole) == 1, name
        source = source.replace(whole, f"\n{name} = {value}\n")
    return source


def gh_calls(log: Path) -> list[list[str]]:
    import json

    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def dead_seat(rig: Rig) -> None:
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", DEAD_PID, rows="ROWS: NOTHING")


def d2_line(item_id: str, age: str, holder: str = "seat-a") -> str:
    return (
        f"D2 {item_id} claimed by {holder}; no live seat (pid {DEAD_PID} gone); claim age {age}"
    )


def test_claim_facts_come_from_one_listing_not_one_read_per_claim(rig: Rig) -> None:
    for number in (1, 2, 3):
        rig.new_item(f"ITEM{number}")
    manage_loop(rig, "ITEM3")
    claim_leaseless(rig, "ITEM1", "seat-a", 9 * DAY + CLOCK_SLACK)
    claim_leaseless(rig, "ITEM2", "seat-a", 3 * DAY + CLOCK_SLACK)
    claim_leaseless(rig, "ITEM3", "seat-a", 8 * DAY + CLOCK_SLACK)
    gh_stub(rig.bin)
    dead_seat(rig)
    log = rig.tmp / "calls.log"
    lines = rig.lines(run_beside_ledger(rig, counting_ledger(log), SCRIPT.read_text()))
    for item_id, age in (("ITEM1", "9d"), ("ITEM2", "3d"), ("ITEM3", "8d")):
        assert d2_line(item_id, age) in lines, lines
    fixes = {
        line.split()[1]: lines[at + 1] for at, line in enumerate(lines) if line.startswith("D2 ")
    }
    assert fixes["ITEM1"] == "fix: " + release_fix(rig, "ITEM1", "seat-a"), fixes
    assert fixes["ITEM2"] == "fix: " + DEFAULT_D2_FIX, fixes
    assert "LOOP-RECONCILE-MERGED1" in fixes["ITEM3"], fixes
    calls = log.read_text(encoding="utf-8").splitlines()
    assert not any(" export-item " in call or " card " in call for call in calls), calls
    state = [call for call in calls if "--kind item.state" in call]
    assert len(state) == 1 and "--kind loop.managed" in state[0], calls


def test_claim_ages_are_the_same_when_the_listing_takes_many_pages(rig: Rig) -> None:
    for number in (1, 2, 3, 4):
        rig.new_item(f"ITEM{number}")
    # One run of three claims, a run broken by a release, one broken by another holder,
    # and a single claim: their events interleave, so pages split every run.
    claim_leaseless(rig, "ITEM1", "seat-a", 20 * DAY + CLOCK_SLACK)
    claim_leaseless(rig, "ITEM2", "seat-a", 19 * DAY)
    claim_leaseless(rig, "ITEM3", "seat-b", 18 * DAY)
    open_aged(rig, "ITEM2", 15 * DAY)
    claim_leaseless(rig, "ITEM1", "seat-a", 12 * DAY)
    claim_leaseless(rig, "ITEM2", "seat-a", 6 * DAY + CLOCK_SLACK)
    claim_leaseless(rig, "ITEM4", "seat-a", 5 * DAY + CLOCK_SLACK)
    claim_leaseless(rig, "ITEM3", "seat-a", 4 * DAY + CLOCK_SLACK)
    claim_leaseless(rig, "ITEM1", "seat-a", 1 * DAY)
    gh_stub(rig.bin)
    dead_seat(rig)
    log = rig.tmp / "calls.log"
    lines = rig.lines(run_beside_ledger(rig, counting_ledger(log), with_page_limit(2)))
    assert [line for line in lines if line.startswith("D2 ")] == [
        d2_line("ITEM1", "20d"),
        d2_line("ITEM2", "6d"),
        d2_line("ITEM3", "4d"),
        d2_line("ITEM4", "5d"),
    ], lines
    assert lines[-1] == "ledger-drift: 4 findings", lines
    state = [c for c in log.read_text(encoding="utf-8").splitlines() if "--kind item.state" in c]
    assert len(state) > 3, state


def test_no_claim_listing_is_read_when_every_claim_has_a_live_seat(rig: Rig) -> None:
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    gh_stub(rig.bin)
    seed_seat(rig.director, rig.tmp / "seat-a", "seat-a", os.getpid(), rows="ROWS: ITEM1")
    log = rig.tmp / "calls.log"
    lines = rig.lines(run_beside_ledger(rig, counting_ledger(log), SCRIPT.read_text()))
    assert lines == ["ledger-drift: 0 findings"]
    assert "item.state" not in log.read_text(encoding="utf-8")


class Fake:
    """The check in process, on a clock only the stand-in calls move.

    ``pages`` maps a listing (its first ``--kind``) to the answers to its pages, in order.
    ``seconds`` maps ``query``, a listing, ``list`` or ``batch`` to what one call takes.
    """

    def __init__(self, drift, monkeypatch: pytest.MonkeyPatch, items: list, **seconds: float):
        self.drift = drift
        self.items = items
        self.seconds = seconds
        self.now = 0.0
        self.query_error: str | None = None
        self.calls: list[tuple[str, float]] = []
        self.pages: dict[str, list] = {"item.linked": [], "item.state": []}
        monkeypatch.setattr(drift, "monotonic", lambda: self.now)
        monkeypatch.setattr(drift, "_ledger_json", self.ledger)
        monkeypatch.setattr(drift, "_gh_json", self.gh_json)
        monkeypatch.setattr(drift, "_gh_pr_states", self.batch)
        monkeypatch.setattr(drift, "EVENT_READERS", 1)

    def take(self, what: str, timeout: float) -> None:
        self.calls.append((what, timeout))
        self.now += self.seconds.get(what.replace(".", "_"), 0.0)

    def ledger(self, db, argv, timeout):
        if argv[0] == "query":
            self.take("query", timeout)
            if self.query_error:
                return None, self.query_error
            return dict(items=self.items), None
        assert argv[0] == "events", argv
        listing = argv[2]
        self.take(listing, timeout)
        answers = self.pages[listing]
        return answers.pop(0) if answers else (dict(events=[]), None)

    def gh_json(self, argv, timeout):
        self.take(argv[1], timeout)  # "list" or "view"; neither answers with an object
        return []

    def batch(self, urls, timeout):
        self.take("batch", timeout)
        return {url: MERGED for url in urls}, None

    def timeouts(self, what: str) -> list[float]:
        return [timeout for name, timeout in self.calls if name == what]

    def run(self, scratch: Path, capsys: pytest.CaptureFixture[str], *repos: str) -> list[str]:
        argv = ["--scratch", str(scratch)]
        for repo in repos:
            argv += ["--repo", repo]
        assert self.drift.main(argv) == 0
        return capsys.readouterr().out.splitlines()


def linked_items(*numbers: int, status: str = "open") -> tuple[list, list]:
    """Items and the one page of their PR links; a claimed one is held by ``seat-a``."""
    items = [
        dict(item_id=f"ITEM{n}", status=status, owner="seat-a", claim="seat-a", state_event_id=n)
        for n in numbers
    ]
    events = [link_event(100 + n, f"ITEM{n}", AT_TWO, pr_url(n)) for n in numbers]
    return items, [(dict(events=events), None)]


def claim_event(number: int) -> dict:
    return dict(
        state_event(number, dict(status="claimed", owner="seat-a"), AT_TWO), item_id=f"ITEM{number}"
    )


def test_a_claim_listing_not_wholly_read_gives_no_age_and_counts_the_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    items = [
        dict(item_id=f"ITEM{n}", status="claimed", owner="seat-a", claim="seat-a", state_event_id=n)
        for n in (1, 2)
    ]
    # A third claim whose seat is alive past its lease (D4): it needs no claim time.
    items.append(dict(
        item_id="ITEM3", status="open", recorded_status="claimed", owner="seat-b",
        claim="seat-b", state_event_id=3,
    ))
    seed_seat(tmp_path, tmp_path / "seat-b", "seat-b", os.getpid(), rows="ROWS: ITEM3")
    fake = Fake(load_drift(), monkeypatch, items)
    fake.pages["item.state"] = [
        full_page(claim_event(1), claim_event(2)), (None, "ledger unreadable: boom"),
    ]
    lines = fake.run(tmp_path, capsys)
    assert lines[0] == (
        "ledger-drift: claim events not all read: ledger unreadable: boom; "
        "claim age unknown for 2 claims"
    ), lines
    d2 = [line for line in lines if line.startswith("D2 ")]
    assert len(d2) == 2 and all(line.endswith("; claim age unknown") for line in d2), lines
    assert any(line.startswith("D4 ITEM3 ") for line in lines), lines
    assert lines[-1] == "ledger-drift: 4 findings", lines


def test_the_two_parts_of_a_split_page_are_asked_for_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drift = load_drift()
    together = threading.Barrier(2, timeout=5)
    asked: list[list[str]] = []

    def ledger(db, argv, timeout):
        asked.append(argv)
        if len(asked) == 1:
            return full_page(link_event(2, "ITEM2", AT_TWO, pr_url(2)))
        together.wait()  # breaks, and fails the test, unless the other part is asked for too
        return dict(events=[]), None

    monkeypatch.setattr(drift, "_ledger_json", ledger)
    events, problem = drift._read_events(None, ("item.linked",), time.monotonic() + 60, "spent")
    assert (len(events), problem, len(asked)) == (1, None, 3)


def test_pr_states_are_read_in_batches_not_one_call_per_link(rig: Rig) -> None:
    for number in range(1, 6):
        rig.new_item(f"ITEM{number}")
        rig.link_pr(f"ITEM{number}", pr_url(number))
    log = rig.tmp / "gh.log"
    gh_stub(rig.bin, view_json=json_dumps(MERGED), log=log)
    lines = rig.lines(
        run_beside_ledger(rig, counting_ledger(rig.tmp / "calls.log"), source_with(GH_BATCH_SIZE=2))
    )
    assert [line for line in lines if line.startswith("D1 ")] == [
        f"D1 ITEM{n} open; {pr_url(n)} MERGED {MERGED_AT}" for n in range(1, 6)
    ], lines
    assert lines[-1] == "ledger-drift: 5 findings", lines
    calls = gh_calls(log)
    assert [call[:2] for call in calls] == [["pr", "list"]] + [["api", "graphql"]] * 3, calls
    for call in calls[1:]:
        assert call[2:5] == ["--hostname", "github.com", "-f"], call
        assert call[5].startswith("query=query { p0: repository("), call
        assert "mutation" not in call[5], call


@pytest.mark.parametrize("size", [1, 50])
def test_a_link_shared_by_two_items_is_asked_for_once(rig: Rig, size: int) -> None:
    for item_id in ("ITEM1", "ITEM2"):
        rig.new_item(item_id)
        rig.link_pr(item_id)
    log = rig.tmp / "gh.log"
    gh_stub(rig.bin, view_json=json_dumps(MERGED), log=log)
    lines = rig.lines(
        run_beside_ledger(
            rig, counting_ledger(rig.tmp / "calls.log"), source_with(GH_BATCH_SIZE=size)
        )
    )
    assert sum(line.startswith("D1 ") for line in lines) == 2, lines
    queries = [call[-1] for call in gh_calls(log) if call[:2] == ["api", "graphql"]]
    assert len(queries) == 1 and queries[0].count("repository(") == 1, queries


def test_one_unresolved_pr_leaves_the_others_read_and_is_counted(rig: Rig) -> None:
    for number in (1, 2):
        rig.new_item(f"ITEM{number}")
        rig.link_pr(f"ITEM{number}", pr_url(number))
    gh_stub(rig.bin, view_json=json_dumps(MERGED), fail_urls=(pr_url(1),))
    assert [line for line in rig.lines(rig.run()) if not line.startswith("fix: ")] == [
        "ledger-drift: gh failed: gh-boom",
        f"D1 ITEM2 open; {pr_url(2)} MERGED {MERGED_AT}",
        "ledger-drift: PR states not all read: gh-boom; 1 of 2 PR links not read, "
        "so D1 may miss items",
        "ledger-drift: 3 findings",
    ]


def test_a_link_that_is_no_github_pr_keeps_its_own_view_and_is_counted(rig: Rig) -> None:
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1")
    rig.new_item("ITEM2")
    rig.link_pr_stored("ITEM2", "acme/repo#8")
    log = rig.tmp / "gh.log"
    gh_stub(rig.bin, view_json=json_dumps(MERGED), log=log, fail_urls=("acme/repo#8",))
    lines = rig.lines(rig.run())
    assert f"D1 ITEM1 open; {URL} MERGED {MERGED_AT}" in lines, lines
    assert (
        "ledger-drift: PR states not all read: gh-boom; 1 of 2 PR links not read, "
        "so D1 may miss items"
    ) in lines, lines
    views = [call for call in gh_calls(log) if call[:2] == ["pr", "view"]]
    assert views == [["pr", "view", "acme/repo#8", "--json", "state,mergedAt"]], views


@pytest.mark.parametrize(
    "url",
    [
        'https://github.com/ac"me/repo/pull/7',
        "https://github.com/acme/re po/pull/7",
        "https://github.com/acme/repo){x}/pull/7",
        "https://github.com/acme/repo/pull/0",
        "https://github.com/acme/repo/pull/\u00b2",
        "https://github.com/acme/repo/pull/2147483648",
        "https://example.com/acme/repo/pull/7",
    ],
)
def test_only_a_plain_github_pr_url_goes_into_a_query(url: str) -> None:
    drift = load_drift()
    assert drift._batch_identity(url) is None
    assert drift._batch_identity(URL) == ("acme", "repo", "7")


def test_a_batch_slower_than_one_view_is_read(rig: Rig) -> None:
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1")
    gh_stub(rig.bin, view_json=json_dumps(MERGED), batch_hang=4.5)
    lines = rig.lines(rig.run())
    assert f"D1 ITEM1 open; {URL} MERGED {MERGED_AT}" in lines, lines
    assert lines[-1] == "ledger-drift: 1 findings", lines


def test_a_hanging_batch_is_cut_and_its_links_are_counted(rig: Rig) -> None:
    for number in (1, 2):
        rig.new_item(f"ITEM{number}")
        rig.link_pr(f"ITEM{number}", pr_url(number))
    gh_stub(rig.bin, batch_hang=20)
    result = run_beside_ledger(
        rig, counting_ledger(rig.tmp / "calls.log"), source_with(GH_BATCH_TIMEOUT_SEC=1)
    )
    assert rig.lines(result) == [
        "ledger-drift: gh failed: timed out",
        "ledger-drift: PR states not all read: timed out; 2 of 2 PR links not read, "
        "so D1 may miss items",
        "ledger-drift: 2 findings",
    ]


def test_the_github_budget_stops_the_calls_and_leaves_time_for_the_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    items, links = linked_items(1, 2, 3, status="claimed")
    fake = Fake(load_drift(), monkeypatch, items, batch=20.0)
    monkeypatch.setattr(fake.drift, "GH_BATCH_SIZE", 1)
    fake.pages["item.linked"] = links
    fake.pages["item.state"] = [(dict(events=[claim_event(n) for n in (1, 2, 3)]), None)]
    lines = fake.run(tmp_path, capsys)
    assert fake.timeouts("batch") == [15, 10], fake.calls
    assert (
        "ledger-drift: PR states not all read: the 30s GitHub budget ran out; "
        "1 of 3 PR links not read, so D1 may miss items"
    ) in lines, lines
    assert not any("gh failed" in line for line in lines), lines
    assert fake.timeouts("item.state") == [30], fake.calls
    d2 = [line for line in lines if line.startswith("D2 ")]
    assert len(d2) == 3 and not any(line.endswith("unknown") for line in d2), lines


def test_the_run_budget_cuts_every_call_and_names_what_was_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    items, links = linked_items(1, 2, 3, status="claimed")
    fake = Fake(load_drift(), monkeypatch, items, query=65.0, item_linked=10.0, batch=10.0)
    monkeypatch.setattr(fake.drift, "GH_BATCH_SIZE", 1)
    fake.pages["item.linked"] = links
    lines = fake.run(tmp_path, capsys)
    assert fake.calls == [
        ("query", 30), ("item.linked", 25), ("batch", 15), ("batch", 5),
    ], fake.calls
    assert (
        "ledger-drift: PR states not all read: the 90s run budget ran out; "
        "1 of 3 PR links not read, so D1 may miss items"
    ) in lines, lines
    assert (
        "ledger-drift: claim events not all read: the 90s run budget ran out; "
        "claim age unknown for 3 claims"
    ) in lines, lines
    assert lines[-1] == f"ledger-drift: {sum(not l.startswith('fix: ') for l in lines) - 1} findings"


def test_a_run_budget_spent_before_the_links_reads_none_and_lists_no_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    items, links = linked_items(1)
    fake = Fake(load_drift(), monkeypatch, items, query=95.0)
    fake.pages["item.linked"] = links
    lines = fake.run(tmp_path, capsys, "acme/repo", "acme/other")
    assert fake.calls == [("query", 30)], fake.calls
    assert lines == [
        "ledger-drift: PR links not all read: the 90s run budget ran out; 0 link events read, "
        "the number not read is unknown, so D1 and D6 may miss items",
        "ledger-drift: open PRs not listed for 2 of 2 repos: the 90s run budget ran out; "
        "D3 and D6 may miss items",
        "ledger-drift: 2 findings",
    ]


def test_the_query_is_cut_to_the_run_budget_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    fake = Fake(load_drift(), monkeypatch, [])
    monkeypatch.setattr(fake.drift, "RUN_BUDGET_SEC", 20)
    fake.run(tmp_path, capsys)
    assert fake.timeouts("query") == [20], fake.calls


def test_the_run_budget_leaves_a_margin_under_the_callers_limit() -> None:
    drift = load_drift()
    assert drift.RUN_BUDGET_SEC <= 90  # the caller's shell call is cut at 120 seconds
    assert drift.GH_BUDGET_SEC < drift.RUN_BUDGET_SEC


def test_a_run_with_everything_hanging_ends_by_itself_and_is_not_clean(rig: Rig) -> None:
    rig.new_item("ITEM1")
    rig.claim("ITEM1", "seat-a")
    gh_stub(rig.bin, hang=40)
    dead_seat(rig)
    start = time.monotonic()
    result = run_beside_ledger(rig, slow_ledger("events", 40), source_with(RUN_BUDGET_SEC=5))
    elapsed = time.monotonic() - start
    lines = rig.lines(result)
    assert elapsed < 20, elapsed
    for start_of in (
        "ledger-drift: PR links not all read: ",
        "ledger-drift: open PRs not listed for 1 of 1 repos: ",
        "ledger-drift: claim events not all read: ",
    ):
        assert any(line.startswith(start_of) for line in lines), lines
    assert d2_line("ITEM1", "unknown") in lines, lines
    assert lines[-1] != "ledger-drift: 0 findings"


def listed_pr(number: int) -> dict:
    return dict(number=number, headRefName="work", url=pr_url(number), title="work")


def test_a_pr_list_that_comes_back_full_is_reported(rig: Rig) -> None:
    log = rig.tmp / "gh.log"
    gh_stub(rig.bin, list_json=json_dumps([listed_pr(1), listed_pr(2)]), log=log)
    rig.new_item("ITEM1")
    result = run_beside_ledger(
        rig, counting_ledger(rig.tmp / "calls.log"), source_with(OPEN_PR_LIMIT=2)
    )
    lines = rig.lines(result)
    assert (
        "ledger-drift: open PRs of acme/repo not all listed: the list stopped at 2, "
        "the number not listed is unknown, so D3 and D6 may miss items"
    ) in lines, lines
    assert lines[-1] == "ledger-drift: 1 findings", lines
    call = gh_calls(log)[0]
    assert call[call.index("--limit") + 1] == "2", call


def test_a_repo_whose_prs_were_not_listed_is_counted(rig: Rig) -> None:
    rig.new_item("ITEM1")
    gh_stub(rig.bin, list_fail_repos=("acme/other",))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--scratch", str(rig.director), "--db", str(rig.db),
         "--repo", "acme/repo", "--repo", "acme/other"],
        capture_output=True, text=True, check=False,
        env={**os.environ, "PATH": str(rig.bin) + os.pathsep + os.environ.get("PATH", "")},
    )
    assert rig.lines(result) == [
        "ledger-drift: gh failed: gh-boom",
        "ledger-drift: open PRs not listed for 1 of 2 repos: gh-boom; D3 and D6 may miss items",
        "ledger-drift: 2 findings",
    ]


def test_a_pr_list_that_answers_with_no_list_is_not_clean(rig: Rig) -> None:
    rig.new_item("ITEM1")
    gh_stub(rig.bin, list_json="{}")
    assert rig.lines(rig.run()) == [
        "ledger-drift: open PRs not listed for 1 of 1 repos: gh returned no list; "
        "D3 and D6 may miss items",
        "ledger-drift: 1 findings",
    ]


def test_each_finding_is_shown_before_the_run_ends(rig: Rig) -> None:
    for number in (1, 2):
        rig.new_item(f"ITEM{number}")
        rig.link_pr(f"ITEM{number}", pr_url(number))
    copy_dir = rig.tmp / "beside"
    copy_dir.mkdir()
    (copy_dir / "ledger-drift.py").write_text(source_with(GH_BATCH_SIZE=1), encoding="utf-8")
    write_exec(copy_dir / "ledger", counting_ledger(rig.tmp / "calls.log"))
    # The second batch hangs, so the run is still going when the first D1 line is due.
    rig.bin.mkdir()
    write_exec(
        rig.bin / "gh",
        f"""#!{sys.executable}
import json, sys, time
if "number: 2" in sys.argv[-1]:
    time.sleep(12)
print(json.dumps({{"data": {{"p0": {{"pullRequest": {json_dumps(MERGED)}}}}}}}))
""",
    )
    env = {**os.environ, "PATH": str(rig.bin) + os.pathsep + os.environ.get("PATH", "")}
    env.pop("PYTHONUNBUFFERED", None)
    proc = subprocess.Popen(
        [sys.executable, str(copy_dir / "ledger-drift.py"), "--scratch", str(rig.director),
         "--db", str(rig.db)],
        stdout=subprocess.PIPE, text=True, env=env,
    )
    shown: queue.Queue[str] = queue.Queue()
    reader = threading.Thread(
        target=lambda: [shown.put(line.rstrip("\n")) for line in proc.stdout], daemon=True
    )
    reader.start()
    try:
        first = [shown.get(timeout=8), shown.get(timeout=2)]
        assert first[0] == f"D1 ITEM1 open; {pr_url(1)} MERGED {MERGED_AT}", first
        assert first[1].startswith("fix: row-item.sh close ITEM1 "), first
        assert proc.poll() is None, "the run had ended"
    finally:
        proc.kill()  # cut from outside, as the caller's shell call would
        proc.wait()


def test_findings_shown_before_a_crash_stay_and_are_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    items, links = linked_items(1, status="claimed")
    fake = Fake(load_drift(), monkeypatch, items)
    fake.pages["item.linked"] = links

    def boom(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(fake.drift, "_claim_facts", boom)
    lines = fake.run(tmp_path, capsys)
    assert [line for line in lines if not line.startswith("fix: ")] == [
        f"D1 ITEM1 open; {pr_url(1)} MERGED {MERGED_AT}",
        "ledger-drift: RuntimeError: boom",
        "ledger-drift: 2 findings",
    ], lines


def test_a_gh_error_of_several_lines_stays_on_one_line(rig: Rig) -> None:
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1")
    rig.bin.mkdir()
    write_exec(rig.bin / "gh", "#!/bin/sh\necho 'not signed in' >&2\necho 'run: gh auth login' >&2\nexit 4\n")
    said = "not signed in run: gh auth login"
    assert rig.lines(rig.run()) == [
        f"ledger-drift: gh failed: {said}",
        f"ledger-drift: open PRs not listed for 1 of 1 repos: {said}; D3 and D6 may miss items",
        f"ledger-drift: PR states not all read: {said}; 1 of 1 PR links not read, "
        "so D1 may miss items",
        "ledger-drift: 3 findings",
    ]


def test_the_link_listing_asks_for_both_link_kinds(rig: Rig) -> None:
    rig.new_item("ITEM1")
    gh_stub(rig.bin)
    log = rig.tmp / "calls.log"
    rig.lines(run_beside_ledger(rig, counting_ledger(log), SCRIPT.read_text(encoding="utf-8")))
    listings = [c for c in log.read_text(encoding="utf-8").splitlines() if " events " in c]
    assert len(listings) == 1 and "--kind item.linked --kind loop.done" in listings[0], listings


def test_a_pr_answered_with_no_state_is_counted_unread(rig: Rig) -> None:
    rig.new_item("ITEM1")
    rig.link_pr("ITEM1")
    gh_stub(rig.bin, view_by_url={URL: "{}"})
    assert rig.lines(rig.run()) == [
        "ledger-drift: gh failed: gh returned no state for a PR",
        "ledger-drift: PR states not all read: gh returned no state for a PR; "
        "1 of 1 PR links not read, so D1 may miss items",
        "ledger-drift: 2 findings",
    ]


def test_a_truncated_seat_row_is_reported(rig: Rig) -> None:
    gh_stub(rig.bin)
    (rig.director / "launch-ledger.tsv").write_text("x\ty\n", encoding="utf-8")
    assert rig.lines(rig.run()) == [
        f"ledger-drift: {rig.director / 'launch-ledger.tsv'}: truncated row",
        "ledger-drift: 1 findings",
    ]


def test_a_closed_items_link_is_not_asked_for(rig: Rig) -> None:
    for number in (1, 2):
        rig.new_item(f"ITEM{number}")
        rig.link_pr(f"ITEM{number}", pr_url(number))
    rig.close("ITEM2")
    log = rig.tmp / "gh.log"
    gh_stub(rig.bin, view_json=json_dumps(MERGED), log=log)
    lines = rig.lines(rig.run())
    assert [line for line in lines if line.startswith("D1 ")] == [
        f"D1 ITEM1 open; {pr_url(1)} MERGED {MERGED_AT}"
    ], lines
    queries = [call[-1] for call in gh_calls(log) if call[:2] == ["api", "graphql"]]
    assert len(queries) == 1 and "number: 1)" in queries[0], queries
    assert "number: 2)" not in queries[0], queries


def test_by_default_links_share_one_call_and_the_list_asks_for_one_hundred(rig: Rig) -> None:
    for number in (1, 2, 3):
        rig.new_item(f"ITEM{number}")
        rig.link_pr(f"ITEM{number}", pr_url(number))
    log = rig.tmp / "gh.log"
    gh_stub(rig.bin, log=log)
    assert rig.lines(rig.run()) == ["ledger-drift: 0 findings"]
    listed, batch = gh_calls(log)
    assert listed[listed.index("--limit") + 1] == "100", listed
    assert batch[:2] == ["api", "graphql"] and batch[-1].count("repository(") == 3, batch


def test_a_single_view_keeps_the_short_limit_and_counts_an_answer_with_no_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    items, _ = linked_items(1)
    fake = Fake(load_drift(), monkeypatch, items)
    fake.pages["item.linked"] = [
        (dict(events=[link_event(101, "ITEM1", AT_TWO, "acme/repo#8")]), None)
    ]
    lines = fake.run(tmp_path, capsys)
    assert fake.timeouts("view") == [3] and fake.timeouts("batch") == [], fake.calls
    assert lines == [
        "ledger-drift: PR states not all read: gh returned no state for a PR; "
        "1 of 1 PR links not read, so D1 may miss items",
        "ledger-drift: 1 findings",
    ], lines


def test_no_listing_is_read_after_a_failed_items_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    fake = Fake(load_drift(), monkeypatch, [])
    fake.query_error = "ledger unreadable: boom"
    lines = fake.run(tmp_path, capsys)
    assert [name for name, _ in fake.calls] == ["query"], fake.calls
    assert lines[0] == "ledger-drift: ledger unreadable: boom", lines


def test_a_usage_error_is_one_finding(capsys: pytest.CaptureFixture[str]) -> None:
    assert load_drift().main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("ledger-drift: usage: "), lines
    assert lines[1:] == ["ledger-drift: 1 findings"], lines


def test_a_gh_that_fails_without_a_word_is_still_named(rig: Rig) -> None:
    rig.new_item("ITEM1")
    rig.bin.mkdir()
    write_exec(rig.bin / "gh", "#!/bin/sh\nexit 4\n")
    assert rig.lines(rig.run()) == [
        "ledger-drift: gh failed: gh exit 4",
        "ledger-drift: open PRs not listed for 1 of 1 repos: gh exit 4; D3 and D6 may miss items",
        "ledger-drift: 2 findings",
    ]


def test_a_pr_list_that_is_not_json_is_reported(rig: Rig) -> None:
    rig.new_item("ITEM1")
    gh_stub(rig.bin, list_json="nope")
    lines = rig.lines(rig.run())
    assert lines[0].startswith("ledger-drift: gh failed: non-json output: "), lines
    assert lines[1].startswith("ledger-drift: open PRs not listed for 1 of 1 repos: non-json"), lines
    assert lines[2:] == ["ledger-drift: 2 findings"], lines
