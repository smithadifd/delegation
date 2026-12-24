from __future__ import annotations

from pathlib import Path

from test_watch_pane_prompt import (
    add_launch,
    ask_files,
    load_helper,
    notification_count,
    run_scan,
    set_capture,
)


def build_lineage(
    tmp_path: Path, *, close_brief: str = "/tmp/handoff-roll-ed-2.txt"
) -> Path:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-2",
        kind="continuation",
        workspace="workspace:41",
        pid=4100,
        brief="/tmp/handoff-roll-ed-1.txt",
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-3",
        kind="continuation",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/handoff-roll-ed-2.txt",
    )
    add_launch(
        lifecycle_root,
        label="roll-ed-4",
        kind="continuation",
        workspace="workspace:43",
        pid=4300,
        brief="/tmp/handoff-roll-ed-3.txt",
    )
    add_launch(
        lifecycle_root,
        label="close-ed",
        kind="CLOSE",
        workspace="workspace:44",
        pid=4400,
        brief=close_brief,
    )
    return lifecycle_root


def add_acknowledgement(
    lifecycle_root: Path, *, predecessor: str, successor: str
) -> None:
    fields = [
        "2026-10-08T12:00:00Z",
        "ack",
        predecessor,
        "-",
        "-",
        "-",
        "-",
        "-",
        "-",
        "-",
        successor,
        "-",
        "-",
    ]
    with (lifecycle_root / "seat-lifecycle.tsv").open(
        "a", encoding="utf-8"
    ) as stream:
        stream.write("\t".join(fields) + "\n")


def add_unmatched_lifecycle_launch(
    lifecycle_root: Path,
    *,
    label: str,
    workspace: str = "workspace:49",
    pid: int = 4900,
) -> None:
    fields = [
        "2026-10-08T12:00:00Z",
        "launch",
        label,
        "claude",
        "/tmp/lineage-worktree",
        workspace,
        "-",
        str(pid),
        "workspace",
        "-",
        "-",
        "-",
        "-",
    ]
    with (lifecycle_root / "seat-lifecycle.tsv").open(
        "a", encoding="utf-8"
    ) as stream:
        stream.write("\t".join(fields) + "\n")


def truncate_all_rows(path: Path, field_count: int) -> None:
    rows = [
        "\t".join(line.split("\t")[:field_count])
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def remove_launch_record(lifecycle_root: Path, workspace: str) -> None:
    ledger = lifecycle_root / "launch-ledger.tsv"
    rows = [
        line
        for line in ledger.read_text(encoding="utf-8").splitlines()
        if workspace not in line
    ]
    ledger.write_text("\n".join(rows) + "\n", encoding="utf-8")


def set_degraded_scan_captures(tmp_path: Path) -> None:
    set_capture(tmp_path, "workspace:42", "busy.txt")
    for workspace in ("workspace:41", "workspace:43", "workspace:44"):
        set_capture(tmp_path, workspace, "permission-4m59.txt")


def assert_only_current_workspace_was_scanned(tmp_path: Path) -> None:
    calls = (tmp_path / "cmux-calls").read_text(encoding="utf-8")
    for workspace in ("workspace:41", "workspace:43", "workspace:44"):
        assert (
            f"read-screen --workspace {workspace}" not in calls
        ), f"degraded ledger admitted {workspace}"


def test_missing_launch_ledger_scans_only_the_current_workspace(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(tmp_path)
    (lifecycle_root / "launch-ledger.tsv").unlink()
    for workspace in ("workspace:41", "workspace:43", "workspace:44"):
        set_capture(tmp_path, workspace, "permission-4m59.txt")
    set_capture(tmp_path, "workspace:42", "busy.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""
    assert len(ask_files(tmp_path)) == 0, "missing ledger produced an ask"
    assert notification_count(tmp_path) == 0, "missing ledger produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_predecessor_close_is_never_scanned_when_the_ledger_is_missing(
    tmp_path: Path,
) -> None:
    lifecycle_root = build_lineage(tmp_path)
    (lifecycle_root / "launch-ledger.tsv").unlink()
    for workspace in ("workspace:41", "workspace:42", "workspace:43"):
        set_capture(tmp_path, workspace, "busy.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "predecessor CLOSE produced an ask"
    assert notification_count(tmp_path) == 0, "predecessor CLOSE produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_unreadable_launch_ledger_scans_only_the_current_workspace(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(tmp_path)
    ledger = lifecycle_root / "launch-ledger.tsv"
    ledger.unlink()
    ledger.mkdir()
    for workspace in ("workspace:41", "workspace:43", "workspace:44"):
        set_capture(tmp_path, workspace, "permission-4m59.txt")
    set_capture(tmp_path, "workspace:42", "busy.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "directory-shaped ledger produced an ask"
    assert notification_count(tmp_path) == 0, "directory-shaped ledger produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_undecodable_launch_ledger_scans_only_the_current_workspace(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(tmp_path)
    (lifecycle_root / "launch-ledger.tsv").write_bytes(b"\xff\xfe\x00\x01garbage\n")
    for workspace in ("workspace:41", "workspace:43", "workspace:44"):
        set_capture(tmp_path, workspace, "permission-4m59.txt")
    set_capture(tmp_path, "workspace:42", "busy.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "undecodable ledger produced an ask"
    assert notification_count(tmp_path) == 0, "undecodable ledger produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_invalid_utf8_among_complete_launch_rows_fails_closed(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(
        tmp_path, close_brief="/tmp/handoff-roll-ed-3.txt"
    )
    ledger = lifecycle_root / "launch-ledger.tsv"
    ledger.write_bytes(
        ledger.read_bytes().replace(b"claude-opus-5-5", b"claude-opus-\xff", 1)
    )
    set_degraded_scan_captures(tmp_path)

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "lenient decoding admitted recorded lineage"
    assert notification_count(tmp_path) == 0, "lenient decoding pinged recorded lineage"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_all_truncated_launch_ledger_rows_degrade_the_file(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(tmp_path)
    truncate_all_rows(lifecycle_root / "launch-ledger.tsv", 10)
    set_degraded_scan_captures(tmp_path)

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "truncated launch ledger produced an ask"
    assert notification_count(tmp_path) == 0, "truncated launch ledger produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_all_truncated_lifecycle_rows_degrade_the_file(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(tmp_path)
    truncate_all_rows(lifecycle_root / "seat-lifecycle.tsv", 12)
    set_degraded_scan_captures(tmp_path)

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "truncated lifecycle ledger produced an ask"
    assert notification_count(tmp_path) == 0, "truncated lifecycle ledger produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_one_truncated_row_degrades_an_otherwise_valid_file(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(tmp_path)
    ledger = lifecycle_root / "launch-ledger.tsv"
    rows = ledger.read_text(encoding="utf-8").splitlines()
    rows[0] = "\t".join(rows[0].split("\t")[:10])
    ledger.write_text("\n".join(rows) + "\n", encoding="utf-8")
    set_degraded_scan_captures(tmp_path)

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "one truncated row did not degrade the ledger"
    assert notification_count(tmp_path) == 0, "one truncated row produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_missing_seat_lifecycle_does_not_fall_back_to_titles(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(tmp_path)
    (lifecycle_root / "seat-lifecycle.tsv").unlink()
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")
    workspace_list = "workspace:43 roll-ed-4\nworkspace:44 close-ed\n"

    result = run_scan(
        tmp_path,
        lifecycle_root,
        label="roll-ed-3",
        workspace_list=workspace_list,
    )

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "missing lifecycle file produced an ask"
    assert notification_count(tmp_path) == 0, "missing lifecycle file produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_a_label_with_no_launch_row_does_not_fall_back_to_titles(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(tmp_path)
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")
    workspace_list = "workspace:43 roll-ed-6\nworkspace:44 close-ed\n"

    result = run_scan(
        tmp_path,
        lifecycle_root,
        label="roll-ed-5",
        workspace_list=workspace_list,
    )

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "unknown label produced an ask"
    assert notification_count(tmp_path) == 0, "unknown label produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_degraded_ledger_still_surfaces_the_current_workspace_prompt(
    tmp_path: Path,
) -> None:
    lifecycle_root = build_lineage(tmp_path)
    (lifecycle_root / "launch-ledger.tsv").unlink()
    set_capture(tmp_path, "workspace:42", "permission-4m59.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 1, "current workspace prompt was not surfaced"
    assert notification_count(tmp_path) == 1, "current workspace prompt was not pinged"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_empty_launch_ledger_does_not_admit_name_matched_launches(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(tmp_path)
    (lifecycle_root / "launch-ledger.tsv").write_text("", encoding="utf-8")
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "empty ledger admitted a name match"
    assert notification_count(tmp_path) == 0, "empty ledger pinged a name match"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_readable_ledger_missing_one_launch_row_does_not_admit_it_by_name(
    tmp_path: Path,
) -> None:
    lifecycle_root = build_lineage(tmp_path)
    ledger = lifecycle_root / "launch-ledger.tsv"
    ledger.write_text(
        "\n".join(
            line
            for line in ledger.read_text(encoding="utf-8").splitlines()
            if "workspace:43" not in line
        )
        + "\n",
        encoding="utf-8",
    )
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "unrecorded successor was admitted by name"
    assert notification_count(tmp_path) == 0, "unrecorded successor was pinged"
    calls = (tmp_path / "cmux-calls").read_text(encoding="utf-8")
    assert "read-screen --workspace workspace:43" not in calls, "unrecorded successor was scanned"


def test_missing_current_launch_ledger_row_fails_closed(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(
        tmp_path, close_brief="/tmp/handoff-roll-ed-3.txt"
    )
    remove_launch_record(lifecycle_root, "workspace:42")
    set_degraded_scan_captures(tmp_path)

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "missing current launch record produced an ask"
    assert notification_count(tmp_path) == 0, "missing current launch record produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_acknowledged_successor_without_launch_record_is_not_admitted(
    tmp_path: Path,
) -> None:
    lifecycle_root = build_lineage(tmp_path)
    remove_launch_record(lifecycle_root, "workspace:43")
    add_acknowledgement(
        lifecycle_root, predecessor="roll-ed-3", successor="roll-ed-4"
    )
    set_degraded_scan_captures(tmp_path)

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "ack admitted an unrecorded successor"
    assert notification_count(tmp_path) == 0, "ack pinged an unrecorded successor"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_close_reachable_only_through_unrecorded_successor_is_not_admitted(
    tmp_path: Path,
) -> None:
    lifecycle_root = build_lineage(
        tmp_path, close_brief="/tmp/handoff-roll-ed-4.txt"
    )
    remove_launch_record(lifecycle_root, "workspace:43")
    add_acknowledgement(
        lifecycle_root, predecessor="roll-ed-3", successor="roll-ed-4"
    )
    set_degraded_scan_captures(tmp_path)

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "CLOSE traversed an unrecorded successor"
    assert notification_count(tmp_path) == 0, "CLOSE traversal produced a ping"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_healthy_ledger_still_scans_recorded_successor_and_close(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(
        tmp_path, close_brief="/tmp/handoff-roll-ed-3.txt"
    )
    set_capture(tmp_path, "workspace:41", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 2, "healthy lineage did not surface both prompts"
    assert notification_count(tmp_path) == 2, "healthy lineage did not ping both prompts"
    calls = (tmp_path / "cmux-calls").read_text(encoding="utf-8")
    assert "read-screen --workspace workspace:41" not in calls, "predecessor was scanned"
    assert "read-screen --workspace workspace:43" in calls, "successor was not scanned"
    assert "read-screen --workspace workspace:44" in calls, "CLOSE was not scanned"


def test_extra_trailing_fields_preserve_recorded_lineage(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(
        tmp_path, close_brief="/tmp/handoff-roll-ed-3.txt"
    )
    for name in ("launch-ledger.tsv", "seat-lifecycle.tsv"):
        path = lifecycle_root / name
        rows = [
            f"{line}\textra"
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    set_capture(tmp_path, "workspace:41", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    set_capture(tmp_path, "workspace:44", "permission-4m59.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 2, "extra fields hid recorded lineage"
    assert notification_count(tmp_path) == 2, "extra fields suppressed lineage pings"
    calls = (tmp_path / "cmux-calls").read_text(encoding="utf-8")
    assert "read-screen --workspace workspace:41" not in calls, "predecessor was scanned"
    assert "read-screen --workspace workspace:43" in calls, "successor was not scanned"
    assert "read-screen --workspace workspace:44" in calls, "CLOSE was not scanned"


def test_no_lifecycle_scratch_keeps_title_matching(tmp_path: Path) -> None:
    build_lineage(tmp_path)
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")
    workspace_list = "workspace:43 roll-ed-4\n"

    result = run_scan(
        tmp_path,
        None,
        label="roll-ed-3",
        workspace_list=workspace_list,
    )

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 1, "title-matched successor prompt was not surfaced"
    assert notification_count(tmp_path) == 1, "title-matched successor prompt was not pinged"
    calls = (tmp_path / "cmux-calls").read_text(encoding="utf-8")
    assert "workspace list" in calls, "title matching did not list workspaces"
    assert "read-screen --workspace workspace:43" in calls, "title match was not scanned"


def test_unmatched_launch_for_current_seat_fails_closed(tmp_path: Path) -> None:
    lifecycle_root = build_lineage(
        tmp_path, close_brief="/tmp/handoff-roll-ed-3.txt"
    )
    add_unmatched_lifecycle_launch(lifecycle_root, label="roll-ed-3")
    set_degraded_scan_captures(tmp_path)

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "unmatched launch admitted recorded lineage"
    assert notification_count(tmp_path) == 0, "unmatched launch pinged recorded lineage"
    assert_only_current_workspace_was_scanned(tmp_path)


def test_unmatched_launch_for_acknowledged_successor_fails_closed(tmp_path: Path) -> None:
    lifecycle_root = tmp_path / "launch"
    add_launch(
        lifecycle_root,
        label="roll-ed-3",
        kind="continuation",
        workspace="workspace:42",
        pid=4200,
        brief="/tmp/handoff-roll-ed-2.txt",
    )
    add_launch(
        lifecycle_root,
        label="reviewer-blind-ed",
        kind="reviewer-blind",
        workspace="workspace:43",
        pid=4300,
        brief="-",
    )
    add_acknowledgement(
        lifecycle_root, predecessor="roll-ed-3", successor="reviewer-blind-ed"
    )
    add_unmatched_lifecycle_launch(
        lifecycle_root, label="reviewer-blind-ed", workspace="workspace:49", pid=4900
    )
    set_capture(tmp_path, "workspace:42", "busy.txt")
    set_capture(tmp_path, "workspace:43", "permission-4m59.txt")

    result = run_scan(tmp_path, lifecycle_root, label="roll-ed-3")

    assert result.returncode == 0
    assert len(ask_files(tmp_path)) == 0, "unmatched ack successor was admitted"
    assert notification_count(tmp_path) == 0, "unmatched ack successor was pinged"
    calls = (tmp_path / "cmux-calls").read_text(encoding="utf-8")
    assert "read-screen --workspace workspace:43" not in calls, "unmatched ack successor was scanned"


def test_unmatched_successor_launch_fails_discovery_despite_matched_continuation(
    tmp_path: Path,
) -> None:
    lifecycle_root = build_lineage(tmp_path)
    add_unmatched_lifecycle_launch(
        lifecycle_root, label="roll-ed-4", workspace="workspace:49"
    )
    assert load_helper().recorded_workspaces(lifecycle_root, "roll-ed-3") is None
