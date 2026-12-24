"""Isolated launcher checks for retry ownership and Claude folder trust."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from test_launch_seat_refusals import Harness, Invocation, dead_ps

LAUNCH = Path(os.environ.get("LAUNCH_SEAT_TEST_SCRIPT", Path(__file__).resolve().parents[2] / "scripts" / "launch-seat.sh"))


def launch_row(cwd: Path, pid: str = "99999991", ws: str = "workspace:501") -> str:
    return "\t".join(["2026-10-02T00:00:00Z", "launch", "retry", "claude",
                      str(cwd), ws, "-", pid, "workspace", "-", "-", "-", "-"])


def ledger_row(cwd: Path, status: str, pid: str = "99999991", ws: str = "workspace:501") -> str:
    return "\t".join(["2026-10-02T00:00:00Z", "ROLL", "claude",
                      "claude-opus-5", "-", str(cwd), "brief", ws, pid, status, "-", "-"])


def setup_case() -> tuple[Harness, Path, Path]:
    h = Harness()
    repo = h.git_repo()
    (h.home / ".claude.json").write_text(json.dumps({"projects": {
        str(repo.resolve()): {"hasTrustDialogAccepted": True}}}))
    scratch = h.root / "scratch"
    scratch.mkdir()
    return h, repo, scratch


def invoke(h: Harness, repo: Path, scratch: Path, **kwargs):
    args = h.launch_args(scratch=scratch, kind="ROLL", harness="claude",
                         model="claude-opus-5", thinking=None, cwd=repo,
                         name="retry", dry_run=False)
    return h.run(Invocation(args, env=kwargs, script=LAUNCH))


def invoke_worktree(h: Harness, repo: Path, destination: Path, scratch: Path):
    args = h.launch_args(scratch=scratch, kind="ROLL", harness="claude",
                         model="claude-opus-5", thinking=None, cwd=repo,
                         name="retry", dry_run=False)
    cwd_index = args.index("--cwd")
    args[cwd_index:cwd_index + 2] = ["--worktree", f"{repo}:{destination}"]
    return h.run(Invocation(args, script=LAUNCH))


def prepare_worktree_source(h: Harness, repo: Path):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c",
                    "user.email=t@example.invalid", "commit", "-q", "--allow-empty",
                    "-m", "init"], check=True, env=h.base_env())
    subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/main",
                    "HEAD"], check=True, env=h.base_env())


def ready_retry(h: Harness, repo: Path, scratch: Path):
    (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n")
    (scratch / "launch-ledger.tsv").write_text(ledger_row(repo, "watch_unarmed") + "\n")
    counter = h.root / "pgrep-count"
    h._write_executable(h.pgrep, f'''#!/bin/sh
count=$(cat "{counter}" 2>/dev/null || printf 0)
count=$((count + 1))
printf '%s\\n' "$count" >"{counter}"
[ "$count" -ne 1 ] || exit 1
printf '99999993\\n'
''')
    return invoke(h, repo, scratch, FAKE_CMUX_NEW_OUTPUT="workspace:502")


def assert_failed_retry_reaches_workspace(h: Harness, repo: Path, scratch: Path) -> None:
    (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n")
    (scratch / "launch-ledger.tsv").write_text(ledger_row(repo, "watch_unarmed") + "\n")
    result = invoke(h, repo, scratch)
    assert "launch_seat_name_reused" not in result.stderr, result.stderr
    assert "new-workspace" in h.cmux_log.read_text(), result.stderr
    h.cmux_log.unlink()


def test_failed_only_label_relaunches_with_new_row():
    h, repo, scratch = setup_case()
    try:
        (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n")
        (scratch / "launch-ledger.tsv").write_text(
            ledger_row(repo, "launched") + "\n" + ledger_row(repo, "watch_unarmed") + "\n")
        result = invoke(h, repo, scratch)
        assert "launch_seat_name_reused" not in result.stderr, result.stderr
        assert "new-workspace" in h.cmux_log.read_text(), result.stderr
        assert len((scratch / "launch-ledger.tsv").read_text().splitlines()) > 2
    finally:
        h.close()


def test_live_pid_refuses_failed_label():
    h, repo, scratch = setup_case()
    try:
        assert_failed_retry_reaches_workspace(h, repo, scratch)
        (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n")
        (scratch / "launch-ledger.tsv").write_text(ledger_row(repo, "watch_unarmed") + "\n")
        ps = h.bin / "ps"
        h._write_executable(ps, "#!/bin/sh\nexit 0\n")
        result = invoke(h, repo, scratch, LAUNCH_SEAT_PS=str(ps))
        assert "launch_seat_name_reused" in result.stderr, result.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_live_watcher_pid_refuses_failed_label():
    h, repo, scratch = setup_case()
    try:
        assert_failed_retry_reaches_workspace(h, repo, scratch)
        (scratch / "seat-lifecycle.tsv").write_text(
            launch_row(repo) + "\n" + "\t".join([
                "2026-10-02T00:00:01Z", "watch-unarmed", "retry", "claude",
                str(repo), "workspace:501", "-", "99999992", str(scratch / "watch-retry"),
                "-", "-", "-", "-"]) + "\n")
        (scratch / "launch-ledger.tsv").write_text(ledger_row(repo, "watch_unarmed") + "\n")
        ps = h.bin / "ps"
        h._write_executable(ps, '#!/bin/sh\n[ "$2" = 99999992 ]\n')
        result = invoke(h, repo, scratch, LAUNCH_SEAT_PS=str(ps))
        assert "launch_seat_name_reused" in result.stderr, result.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_live_pid_refuses_when_ps_cannot_probe():
    h, repo, scratch = setup_case()
    try:
        assert_failed_retry_reaches_workspace(h, repo, scratch)
        pid = str(os.getpid())
        (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo, pid=pid) + "\n")
        (scratch / "launch-ledger.tsv").write_text(
            ledger_row(repo, "watch_unarmed", pid=pid) + "\n")
        ps = h.bin / "ps"
        h._write_executable(ps, "#!/bin/sh\nexit 1\n")
        result = invoke(h, repo, scratch, LAUNCH_SEAT_PS=str(ps))
        assert "launch_seat_name_reused" in result.stderr, result.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_successful_label_refused():
    h, repo, scratch = setup_case()
    try:
        assert_failed_retry_reaches_workspace(h, repo, scratch)
        (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n")
        (scratch / "launch-ledger.tsv").write_text(ledger_row(repo, "launched") + "\n")
        result = invoke(h, repo, scratch)
        assert "launch_seat_name_reused" in result.stderr, result.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_successful_retry_records_launch_and_blocks_next_retry():
    h, repo, scratch = setup_case()
    try:
        result = ready_retry(h, repo, scratch)
        assert result.returncode == 0, result.stderr
        rows = (scratch / "seat-lifecycle.tsv").read_text().splitlines()
        assert len([row for row in rows if row.split("\t")[1:3] == ["launch", "retry"]]) == 2
        h.cmux_log.unlink()
        again = invoke(h, repo, scratch)
        assert again.returncode == 2 and "launch_seat_name_reused" in again.stderr, again.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_successful_retry_can_be_acknowledged_and_retired():
    h, repo, scratch = setup_case()
    try:
        result = ready_retry(h, repo, scratch)
        assert result.returncode == 0, result.stderr
        (scratch / "seat-lifecycle.tsv").open("a").write(
            launch_row(repo, pid="99999994", ws="workspace:503").replace("\tretry\t", "\tnext\t") + "\n")
        (scratch / "launch-ledger.tsv").open("a").write(
            ledger_row(repo, "launched", pid="99999994", ws="workspace:503") + "\n")
        ack = h.run(Invocation(["acknowledge", "retry", "--successor", "next",
                                "--scratch", str(scratch)], script=LAUNCH))
        assert ack.returncode == 0, ack.stderr
        # The retire never saw a watch row, so it takes the never-armed branch,
        # which needs the recorded pid (99999993) proven gone. Left to the real
        # ps, that read depends on the machine: macOS ps prints "process id too
        # large" and exits 1, which the launcher rightly reads as unknown and
        # refuses. dead_ps proves the pid gone the same way on every machine.
        retired = h.run(Invocation(["retire", "retry", "--scratch", str(scratch),
                                    "--cmux", str(h.cmux)], script=LAUNCH,
                                   env={"LAUNCH_SEAT_PS": dead_ps(h)}))
        assert retired.returncode == 0, retired.stderr
    finally:
        h.close()


def test_two_successful_launches_remain_ambiguous():
    h, repo, scratch = setup_case()
    try:
        (scratch / "seat-lifecycle.tsv").write_text(
            launch_row(repo) + "\n" + launch_row(repo, pid="99999993", ws="workspace:502") + "\n")
        (scratch / "launch-ledger.tsv").write_text(
            ledger_row(repo, "launched") + "\n" +
            ledger_row(repo, "launched", pid="99999993", ws="workspace:502") + "\n")
        ack = h.run(Invocation(["acknowledge", "retry", "--successor", "next",
                                "--scratch", str(scratch)], script=LAUNCH))
        assert ack.returncode == 2 and "launch_seat_retire_ambiguous_label" in ack.stderr, ack.stderr
    finally:
        h.close()


def test_other_label_failure_with_same_workspace_and_pid_does_not_release_name():
    h, repo, scratch = setup_case()
    try:
        other = h.git_repo("other-repo")
        (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n")
        (scratch / "launch-ledger.tsv").write_text(
            ledger_row(repo, "launched") + "\n" + ledger_row(other, "watch_unarmed") + "\n")
        result = invoke(h, repo, scratch)
        assert result.returncode == 2 and "launch_seat_name_reused" in result.stderr, result.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_shared_identity_with_failed_other_label_keeps_name_reserved():
    h, repo, scratch = setup_case()
    try:
        other_launch = launch_row(repo).replace("\tretry\t", "\tother\t", 1)
        (scratch / "seat-lifecycle.tsv").write_text(
            launch_row(repo) + "\n" + other_launch + "\n")
        (scratch / "launch-ledger.tsv").write_text(ledger_row(repo, "watch_unarmed") + "\n")
        result = invoke(h, repo, scratch)
        assert result.returncode == 2 and "launch_seat_name_reused" in result.stderr, result.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_later_failure_with_different_pid_does_not_release_name():
    h, repo, scratch = setup_case()
    try:
        (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n")
        (scratch / "launch-ledger.tsv").write_text(
            ledger_row(repo, "launched") + "\n" +
            ledger_row(repo, "watch_unarmed", pid="99999992") + "\n")
        result = invoke(h, repo, scratch)
        assert result.returncode == 2 and "launch_seat_name_reused" in result.stderr, result.stderr
    finally:
        h.close()


def test_launch_without_matching_ledger_row_keeps_name_reserved():
    h, repo, scratch = setup_case()
    try:
        (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n")
        (scratch / "launch-ledger.tsv").write_text("")
        result = invoke(h, repo, scratch)
        assert result.returncode == 2 and "launch_seat_name_reused" in result.stderr, result.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_uncertain_or_live_failure_keeps_name_reserved():
    for status in ("watch_unarmed_seat_live", "watch_unarmed_unverified"):
        h, repo, scratch = setup_case()
        try:
            (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n")
            (scratch / "launch-ledger.tsv").write_text(ledger_row(repo, status) + "\n")
            result = invoke(h, repo, scratch)
            assert result.returncode == 2 and "launch_seat_name_reused" in result.stderr, result.stderr
            assert not h.cmux_log.exists()
        finally:
            h.close()


def test_ack_or_watch_row_keeps_failed_name_reserved():
    for event in ("ack", "watch"):
        h, repo, scratch = setup_case()
        try:
            if event == "ack":
                extra = "\t".join(["2026-10-02T00:00:01Z", "ack", "retry", "-", "-",
                                   "-", "-", "-", "-", "-", "next", "-", "-"])
            else:
                extra = "\t".join(["2026-10-02T00:00:01Z", "watch", "retry", "claude",
                                   str(repo), "-", "11111111-2222-4333-8444-555555555555",
                                   "99999992", str(scratch / "watch-retry"), "-", "-", "1", "1"])
            (scratch / "seat-lifecycle.tsv").write_text(launch_row(repo) + "\n" + extra + "\n")
            (scratch / "launch-ledger.tsv").write_text(ledger_row(repo, "watch_unarmed") + "\n")
            result = invoke(h, repo, scratch)
            assert result.returncode == 2 and "launch_seat_name_reused" in result.stderr, result.stderr
            assert not h.cmux_log.exists()
        finally:
            h.close()


def test_untrusted_claude_refuses_before_workspace():
    h, repo, scratch = setup_case()
    try:
        (h.home / ".claude.json").write_text('{"projects": {}}')
        result = invoke(h, repo, scratch)
        assert "launch_seat_trust_missing" in result.stderr, result.stderr
        assert str(repo) in result.stderr
        assert "use --worktree <repo-checkout>:<new-path>" in result.stderr, result.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_trusted_main_root_admits_linked_worktree():
    h, repo, scratch = setup_case()
    try:
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c",
                        "user.email=t@example.invalid", "commit", "-q", "--allow-empty",
                        "-m", "init"], check=True, env=h.base_env())
        wt = h.root / "linked"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b",
                        "linked", str(wt)], check=True, env=h.base_env())
        (h.home / ".claude.json").write_text('{"projects": {}}')
        untrusted = invoke(h, wt, scratch)
        assert "launch_seat_trust_missing" in untrusted.stderr, untrusted.stderr
        (h.home / ".claude.json").write_text(json.dumps({"projects": {
            str(repo.resolve()): {"hasTrustDialogAccepted": True}}}))
        result = invoke(h, wt, scratch)
        assert "launch_seat_trust_missing" not in result.stderr, result.stderr
        assert "new-workspace" in h.cmux_log.read_text(), result.stderr
    finally:
        h.close()


@pytest.mark.parametrize("entry", [{"hasTrustDialogAccepted": False}, {},
                                   {"hasTrustDialogAccepted": None},
                                   {"hasTrustDialogAccepted": 1}, None],
                         ids=["false", "missing-key", "null", "non-boolean",
                              "null-entry"])
def test_explicitly_untrusted_linked_worktree_overrides_trusted_main_root(entry):
    h, repo, scratch = setup_case()
    try:
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c",
                        "user.email=t@example.invalid", "commit", "-q", "--allow-empty",
                        "-m", "init"], check=True, env=h.base_env())
        wt = h.root / "linked"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b",
                        "linked", str(wt)], check=True, env=h.base_env())
        (h.home / ".claude.json").write_text(json.dumps({"projects": {
            str(repo.resolve()): {"hasTrustDialogAccepted": True},
            str(wt.resolve()): entry}}))
        result = invoke(h, wt, scratch)
        assert result.returncode == 2 and "launch_seat_trust_missing" in result.stderr, result.stderr
        assert f"Trust this folder before launching: {wt}" in result.stderr, result.stderr
        assert not h.cmux_log.exists()
    finally:
        h.close()


@pytest.mark.parametrize("entry", [{"hasTrustDialogAccepted": False}, {},
                                   {"hasTrustDialogAccepted": None}],
                         ids=["false", "missing-key", "null"])
def test_explicitly_untrusted_worktree_destination_refuses_before_workspace(entry):
    h, repo, scratch = setup_case()
    try:
        prepare_worktree_source(h, repo)
        destination = h.root / "destination"
        (h.home / ".claude.json").write_text(json.dumps({"projects": {
            str(repo.resolve()): {"hasTrustDialogAccepted": True},
            str(destination.resolve()): entry}}))
        result = invoke_worktree(h, repo, destination, scratch)
        assert result.returncode == 2 and "launch_seat_trust_missing" in result.stderr, result.stderr
        assert f"Trust this folder before launching: {destination}" in result.stderr, result.stderr
        assert "use --worktree <repo-checkout>:<new-path>" in result.stderr, result.stderr
        assert not destination.exists()
        assert not h.cmux_log.exists()
    finally:
        h.close()


def test_worktree_destination_without_entry_inherits_trusted_source():
    h, repo, scratch = setup_case()
    try:
        prepare_worktree_source(h, repo)
        destination = h.root / "destination"
        result = invoke_worktree(h, repo, destination, scratch)
        assert "launch_seat_trust_missing" not in result.stderr, result.stderr
        assert "new-workspace" in h.cmux_log.read_text(), result.stderr
    finally:
        h.close()


def test_untrusted_worktree_source_refuses_before_workspace():
    h, repo, scratch = setup_case()
    try:
        prepare_worktree_source(h, repo)
        (h.home / ".claude.json").write_text('{"projects": {}}')
        destination = h.root / "destination"
        result = invoke_worktree(h, repo, destination, scratch)
        assert result.returncode == 2 and "launch_seat_trust_missing" in result.stderr, result.stderr
        assert f"Trust this folder before launching: {repo}" in result.stderr, result.stderr
        assert "trust the checkout instead" in result.stderr, result.stderr
        assert "use --worktree <repo-checkout>:<new-path>" not in result.stderr, result.stderr
        assert not destination.exists()
        assert not h.cmux_log.exists()
    finally:
        h.close()
