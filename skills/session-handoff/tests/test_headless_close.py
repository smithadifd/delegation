"""Headless-close mode (BX8) — the close ritual's non-interactive execution
mode.

Seams under test (the three this row's brief declares, plus the composed dry
path and the CLI they are reached through):

  (a) detect_context(env, prefixes)    pure context seam — the shared reader's
                                        prefix tuple and environment are
                                        injected; configuration is read only
                                        at the command-line boundary.
  (b) SITES / locate_sites(text)       elicitation-site seam — the registry of
      / resolve_default_arm(site_id)    every `AskUserQuestion` occurrence in
      / check_site_registry(text)       SKILL.md and the headless default arm
                                        each one resolves to. `locate_sites`
                                        binds the registry to the live
                                        SKILL.md text, so a future edit that
                                        adds an 8th occurrence (BX12 lands in
                                        this same file) fails the lint instead
                                        of silently acquiring no default.
  (c) push_gate(...)                   push seam — decides push /
      / scoped_exception_present(text)  stop-and-report / interactive-dry-run,
      / adr_status(text)                given an INJECTED probe of whether
                                        BX10's scoped git-guard exception
                                        exists yet and what ADR 0020's
                                        amendment STATUS line reads. Two real
                                        adapters (a live file read at the CLI
                                        boundary, a fixture string here), so
                                        the seam is real, not hypothetical.
      / normalize_push_url(url)         the push-scope bar — the guard's own
      / pin_covers(scope, identities)   remote-identity rule ported verbatim,
                                        so the pin a headless push needs is
                                        derived from the harness root's push
                                        remote and checked BEFORE any push is
                                        attempted, never hardcoded.

  run_close_dry_path(...)              the composed dry path — every rail, the
                                        close-escalation-reviewer, the seven
                                        sites, and the push gate.
  _main(argv)                          CLI seam, wired the same way as
                                        `origin_write_rail.py`'s.

The two fixtures this row's OUTCOME requires:

  (1) a HEADLESS run of the dry path -> all 7 sites logged as
      `headless-default: <site> → <arm>`, every rail still invoked, the
      close-escalation-reviewer still invoked, `AskUserQuestion` never called
      at any site, and the push step STOPPING AND REPORTING (BX10 unmerged)
      rather than attempting a push or silently skipping it.
  (2) an INTERACTIVE run -> byte-for-byte identical to the pre-change
      behaviour, captured as a hand-written golden
      (`fixtures/headless_close/interactive_baseline.txt`). This is the
      regression bar: headless detection must not change ANYTHING for a normal
      interactive close, so the interactive render must also carry none of the
      tokens this row introduces.
"""

from __future__ import annotations

import io
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import headless_close as hc
import close_records_rail as rail


FIXTURES = Path(__file__).parent / "fixtures" / "headless_close"
SKILL_DIR = Path(hc.__file__).parent
SKILL_MD = SKILL_DIR / "SKILL.md"  # the table of contents; the corpus is SKILL_DIR

INTERACTIVE_ENV = {"PATH": "/usr/bin", "TERM_PROGRAM": "iTerm.app"}
CMUX_ENV = {"PATH": "/usr/bin", "CMUX_SESSION_ID": "cmux-7"}
HEADLESS_ENV = {"PATH": "/usr/bin", "HOME": "/srv/seat"}


def test_envelope_plan_cli_prints_exact_noops_and_tick_log(tmp_path, monkeypatch, capsys):
    scratch = tmp_path / "scratch"
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    for key in list(os.environ):
        if key.startswith("CMUX_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("CLAUDE_SEAT_UNATTENDED", "1")
    monkeypatch.setenv("SEAT_SCRATCH", str(scratch))
    assert hc._main([
        "envelope-plan", "--date", "2026-09-16",
        "--sot-stem", "wave-current", "--session", "2",
    ]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "continuation: NO-OP (envelope)",
        f"report_dir: NO-OP (envelope); report: {scratch}/2026-09-16-wave-current-session2-wakeup.md",
        "tick-log: none",
        "mirror: NO-OP (envelope)",
    ]


def test_attended_envelope_plan_has_no_noops(tmp_path):
    env = {
        "TERM_PROGRAM": "Terminal.app", "CLAUDE_SEAT_UNATTENDED": "1",
        "SEAT_SCRATCH": str(tmp_path / "scratch"),
    }
    assert hc.envelope_close_plan(env, "2026-09-16", "wave-current", 2) is None


def test_envelope_plan_requires_absolute_scratch():
    env = {"CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": "relative/scratch"}
    with pytest.raises(ValueError, match="SEAT_SCRATCH must be absolute"):
        hc.envelope_close_plan(env, "2026-09-16", "wave-current", 2)


def test_envelope_plan_records_tick_log_none_when_missing(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    env = {"CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(scratch)}
    plan = hc.envelope_close_plan(env, "2026-09-16", "wave-current", 2)
    assert plan is not None
    assert "tick-log: none" in plan.stamp_lines


def test_envelope_plan_records_tick_log_path_and_stamps(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    tick = scratch / "tick.log"
    tick.write_text("2026-10-04 01:00 UTC first tick\n2026-10-04 02:00 UTC last tick\n", encoding="utf-8")
    env = {"CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(scratch)}
    plan = hc.envelope_close_plan(env, "2026-09-16", "wave-current", 2)
    assert plan is not None
    expected = f"tick-log: {tick} (2026-10-04 01:00 UTC \u00b7 2026-10-04 02:00 UTC)"
    assert expected in plan.stamp_lines


def test_envelope_plan_does_not_copy_tick_log_body(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    tick = scratch / "tick.log"
    tick.write_text(
        "2026-10-04T00:00:00Z begin\n"
        "2026-10-04 01:00 UTC middle body that must not appear\n"
        "2026-10-04 02:00 UTC end\n",
        encoding="utf-8",
    )
    env = {"CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(scratch)}
    plan = hc.envelope_close_plan(env, "2026-09-16", "wave-current", 2)
    assert plan is not None
    tick_lines = [line for line in plan.stamp_lines if line.startswith("tick-log:")]
    assert len(tick_lines) == 1
    assert "middle body that must not appear" not in tick_lines[0]


def test_tick_log_summary_keeps_stamp_only_not_trailing_content(tmp_path):
    tick = tmp_path / "tick.log"
    tick.write_text(
        "2026-10-04 22:00 EDT tick one\n"
        "2026-10-04 22:30 EDT middle\n"
        "2026-10-04 23:00 EDT tick SECRET_TOKEN=abc123\n",
        encoding="utf-8",
    )
    out = hc._tick_log_summary(tick)
    assert out == f"tick-log: {tick} (2026-10-04 22:00 EDT \u00b7 2026-10-04 23:00 EDT)"
    assert "SECRET_TOKEN" not in out
    assert "abc123" not in out


def test_tick_log_summary_non_stamp_lines_contribute_no_text(tmp_path):
    tick = tmp_path / "tick.log"
    tick.write_text("API_KEY=hunter2 not a stamp\nPASSWORD=zzz tail\n", encoding="utf-8")
    out = hc._tick_log_summary(tick)
    assert out == f"tick-log: {tick} ((no stamp) \u00b7 (no stamp))"
    for leaked in ("hunter2", "API_KEY", "PASSWORD", "zzz", "tail"):
        assert leaked not in out


def _first_stamp(tmp_path, line):
    tick = tmp_path / "tick.log"
    tick.write_text(line + "\n", encoding="utf-8")
    out = hc._tick_log_summary(tick)
    prefix = f"tick-log: {tick} ("
    assert out.startswith(prefix) and out.endswith(")")
    return out[len(prefix):-1].split(" \u00b7 ")[0], out


def test_leading_stamp_valid_writer_stamp_is_kept(tmp_path):
    stamp, _ = _first_stamp(tmp_path, "2026-10-04 22:00 EDT tick one")
    assert stamp == "2026-10-04 22:00 EDT"


def test_leading_stamp_rejects_fullwidth_digits(tmp_path):
    line = "\uff12\uff10\uff12\uff16-\uff11\uff10-\uff10\uff14 \uff12\uff12:\uff10\uff10 EDT tick"
    stamp, out = _first_stamp(tmp_path, line)
    assert stamp == "(no stamp)"
    assert "\uff12" not in out


def test_leading_stamp_rejects_arabic_indic_digits(tmp_path):
    line = "\u0662\u0660\u0662\u0666-\u0661\u0660-\u0660\u0664 \u0662\u0662:\u0660\u0660 EDT tick"
    stamp, out = _first_stamp(tmp_path, line)
    assert stamp == "(no stamp)"
    assert "\u0662" not in out


def test_leading_stamp_rejects_impossible_date_and_time(tmp_path):
    stamp, _ = _first_stamp(tmp_path, "2026-99-99 99:99 ABCDE tick")
    assert stamp == "(no stamp)"


def test_leading_stamp_rejects_missing_timezone(tmp_path):
    stamp, out = _first_stamp(tmp_path, "2026-10-04 22:00 SECRET_TOKEN=abc")
    assert stamp == "(no stamp)"
    assert "SECRET" not in out
    stamp, _ = _first_stamp(tmp_path, "2026-10-04 22:00")
    assert stamp == "(no stamp)"


def test_leading_stamp_rejects_caps_body_word_as_zone(tmp_path):
    stamp, out = _first_stamp(tmp_path, "2026-10-04 23:00 TOKEN abc")
    assert stamp == "(no stamp)"
    assert "TOKEN" not in out


def test_leading_stamp_zone_glued_to_long_tail_is_not_a_stamp(tmp_path):
    stamp, out = _first_stamp(tmp_path, "2026-10-04 22:00 EDT" + "X" * 5000)
    assert stamp == "(no stamp)"
    assert "XXXX" not in out


def test_leading_stamp_with_long_tail_keeps_only_the_stamp(tmp_path):
    stamp, out = _first_stamp(tmp_path, "2026-10-04 22:00 EDT " + "X" * 5000)
    assert stamp == "2026-10-04 22:00 EDT"
    assert "XXXX" not in out


def test_commit_rechecks_denials_after_rail_returns(tmp_path, monkeypatch, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    stamp = repo / "close-1.md"
    stamp.write_text("## Session #1\npermission denials: toolu_prior\n")
    subprocess.run(["git", "-C", str(repo), "add", "close-1.md"], check=True)
    (scratch / "permission-denials.json").write_text(
        json.dumps([{"tool_use_id": "toolu_prior"}])
    )
    transcript = scratch / "session.jsonl"
    transcript.write_text("")
    message = tmp_path / "message.txt"
    message.write_text("docs: close session\n")
    def initial_check(*args, **kwargs):
        transcript.write_text(json.dumps({
            "type": "user", "message": {"role": "user", "content": [{
                "type": "tool_result", "tool_use_id": "toolu_late",
                "is_error": True, "content": "Permission denied",
            }]},
        }) + "\n")
        return True, ["PASS"]

    monkeypatch.setattr(rail, "check_close_records_rail", initial_check)
    assert hc.commit_close(stamp, scratch, transcript, repo, message) == 1
    assert "toolu_late" in capsys.readouterr().out
    assert subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"],
        capture_output=True, check=False,
    ).returncode != 0
    transcript.write_text("")
    monkeypatch.setattr(rail, "check_close_records_rail", lambda *a, **k: (True, ["PASS"]))
    assert hc.commit_close(stamp, scratch, transcript, repo, message) == 0
    assert subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%s"],
        capture_output=True, text=True, check=True,
    ).stdout.strip() == "docs: close session"


def test_commit_requires_live_transcript_even_with_saved_denials(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("")
    (scratch / "permission-denials.json").write_text(
        json.dumps([{"tool_use_id": "toolu_prior"}])
    )
    stamp = repo / "close-1.md"
    stamp.write_text(
        "## Session #1\nspawn ledger:\nTotal spawns: 0\n\n"
        "| PR | Row | CI |\n|---|---|---|\n| #1 | A | passed |\n"
        "toolu_prior\n"
    )
    subprocess.run(["git", "-C", str(repo), "add", "close-1.md"], check=True)
    message = tmp_path / "message.txt"
    message.write_text("docs: close session\n")
    assert hc.commit_close(stamp, scratch, None, repo, message) == 1
    assert "live transcript is required" in capsys.readouterr().out
    assert subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"],
        capture_output=True, check=False,
    ).returncode != 0

    with pytest.raises(SystemExit, match="2"):
        hc._main([
            "commit", "--stamp", str(stamp), "--scratch", str(scratch),
            "--repo", str(repo), "--message-file", str(message),
        ])


def test_commit_checks_staged_stamp_instead_of_working_copy(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text("")
    (scratch / "permission-denials.json").write_text(
        json.dumps([{"tool_use_id": "toolu_ninth"}])
    )
    transcript = scratch / "current.jsonl"
    transcript.write_text("")
    stamp = repo / "close-1.md"
    old_stamp = (
        "## Session #1\nspawn ledger:\nTotal spawns: 0\n\n"
        "| PR | Row | CI |\n|---|---|---|\n| #1 | A | passed |\n"
    )
    stamp.write_text(old_stamp)
    subprocess.run(["git", "-C", str(repo), "add", "close-1.md"], check=True)
    stamp.write_text(old_stamp + "toolu_ninth\n")
    message = tmp_path / "message.txt"
    message.write_text("docs: close session\n")

    assert hc.commit_close(stamp, scratch, transcript, repo, message) == 1
    assert "toolu_ninth" in capsys.readouterr().out

    subprocess.run(["git", "-C", str(repo), "add", "close-1.md"], check=True)
    stamp.write_text(old_stamp)
    assert hc.commit_close(stamp, scratch, transcript, repo, message) == 0
    committed = subprocess.run(
        ["git", "-C", str(repo), "show", "HEAD:close-1.md"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert "toolu_ninth" in committed

#: The push-scope bar's inputs, as a wrapper would export them: the identity
#: of the harness root's `origin` push remote and a pin that covers it.
ROOT_IDENTITIES = ("github.com/example/throwaway",)
COVERING_PIN = "github.com/example/throwaway"


def _absent_sot_case(name):
    cases = json.loads(
        (FIXTURES / "close_absent_sot_cases.json").read_text(encoding="utf-8")
    )
    return cases[name]


def _absent_sot_root(tmp_path):
    root = tmp_path / "root"
    for name in ("roadmaps", "standards", "decisions", "topics"):
        (root / name).mkdir(parents=True)
    return root, root / "roadmaps" / "wave-current.md"


def test_close_live_root_without_sot_refuses_loudly_and_writes_no_report(
    tmp_path, monkeypatch, capsys
):
    case = _absent_sot_case("live")
    root, sot = _absent_sot_root(tmp_path)
    report_dir = tmp_path / "reports"
    monkeypatch.setenv("HARNESS_ROOT", str(root))

    rc = hc._main(["close", *case["extra_args"], "--report-dir", str(report_dir)])
    captured = capsys.readouterr()

    assert rc == case["exit_code"]
    assert case["writes_report"] is False
    assert captured.out == ""
    assert captured.err == case["stderr"].format(sot=sot)
    assert not report_dir.exists()


def test_close_explicit_report_only_mode_preserves_absent_sot_printout(
    tmp_path, monkeypatch, capsys
):
    case = _absent_sot_case("report_only")
    root, sot = _absent_sot_root(tmp_path)
    report_dir = tmp_path / "reports"
    monkeypatch.setenv("HARNESS_ROOT", str(root))

    rc = hc._main(["close", *case["extra_args"], "--report-dir", str(report_dir)])
    captured = capsys.readouterr()

    assert rc == case["exit_code"]
    assert case["writes_report"] is True
    assert captured.out == case["stdout"].format(sot=sot)
    assert captured.err == ""
    reports = list(report_dir.glob("*-printout.md"))
    assert len(reports) == 1
    assert reports[0].read_text(encoding="utf-8") == captured.out


def _boom(*args, **kwargs):  # pragma: no cover - only called on failure
    raise AssertionError(
        "AskUserQuestion was reached in headless mode — the whole point of "
        "this row is that it never is"
    )


def _dry_path(env, **overrides):
    """Every collaborator injected, none constructed inside the module."""
    calls = {"rails": [], "reviewer": 0, "elicited": []}

    def rail(name):
        def _run():
            calls["rails"].append(name)
            return True

        return _run

    kwargs = dict(
        env=env,
        rails={name: rail(name) for name in hc.RAILS},
        escalation_reviewer=lambda: calls.__setitem__("reviewer", calls["reviewer"] + 1),
        elicit=lambda site: calls["elicited"].append(site.id),
        guard_source="",  # BX10 unmerged: no scoped exception in git-guard.sh
        adr_source="**STATUS: PROPOSED — pending Andrew's ratification of this text**",
        diff_path="/fixture/close.diff",
    )
    kwargs.update(overrides)
    return hc.run_close_dry_path(**kwargs), calls


# ---------------------------------------------------------------------------
# (a) the headless-context detection seam
# ---------------------------------------------------------------------------


def test_a_term_program_means_interactive():
    v = hc.detect_context(INTERACTIVE_ENV)
    assert v.context == hc.CONTEXT_INTERACTIVE
    assert v.is_headless() is False
    assert v.signals == ("TERM_PROGRAM",)


def test_a_any_cmux_prefixed_var_means_interactive():
    v = hc.detect_context(CMUX_ENV)
    assert v.context == hc.CONTEXT_INTERACTIVE
    assert v.signals == ("CMUX_SESSION_ID",)


def test_a_neither_signal_means_headless():
    v = hc.detect_context(HEADLESS_ENV)
    assert v.context == hc.CONTEXT_HEADLESS
    assert v.is_headless() is True
    assert v.signals == ()


def test_a_empty_term_program_is_not_a_signal():
    """`detect_context` returns the headless context for this environment, the
    same answer git-guard.sh gives."""
    assert hc.detect_context({"TERM_PROGRAM": ""}).context == hc.CONTEXT_HEADLESS


def test_a_a_real_cmux_session_exports_many_vars_and_all_are_signals():
    """With 33 `CMUX_*` variables the context is interactive, all 33 are listed
    as signals, and the formatted line names three and counts the other 30."""
    env = {f"CMUX_VAR_{i}": "1" for i in range(33)}
    v = hc.detect_context(env)
    assert v.context == hc.CONTEXT_INTERACTIVE
    assert len(v.signals) == 33
    assert hc.format_signals(v).endswith("(+30 more)")


def test_a_format_signals_says_none_when_headless():
    assert hc.format_signals(hc.detect_context(HEADLESS_ENV)) == "none"


def test_a_cmux_match_is_a_prefix_not_a_substring():
    """`env | grep -q '^CMUX_'` anchors at the start of the NAME."""
    assert hc.detect_context({"NOT_CMUX_THING": "1"}).context == hc.CONTEXT_HEADLESS
    assert hc.detect_context({"CMUX_": "1"}).context == hc.CONTEXT_INTERACTIVE


def test_declared_prefix_controls_context():
    verdict = hc.detect_context({"PANE_ID": ""}, ("CMUX_", "PANE_"))
    assert verdict.context == hc.CONTEXT_INTERACTIVE
    assert verdict.signals == ("PANE_ID",)

MARKER_PARITY = json.loads(
    (SKILL_DIR.parent / "_lib/tests/fixtures/terminal_markers_parity.json").read_text()
)


@pytest.fixture
def marker_declaration(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = tmp_path / "config/claude-toolkit/terminal-markers.json"
    path.parent.mkdir(parents=True)
    return path


def _write_marker(path, text):
    with path.open("w", encoding="utf-8") as stream:
        path.chmod(0o600)
        stream.write(text)


@pytest.mark.parametrize("case", MARKER_PARITY, ids=lambda c: c["id"])
def test_terminal_marker_parity(case, marker_declaration, capsys):
    if case["declaration_text"] is not None:
        _write_marker(marker_declaration, case["declaration_text"])
    env = dict.fromkeys(case["environment_names"], "")
    if case["term_program"] is not None:
        env["TERM_PROGRAM"] = case["term_program"]
    refusal = case["expected_refusal"]
    if not refusal:
        prefixes = hc.terminal_markers.effective_prefixes()
        assert hc.detect_context(env, prefixes).context == case["expected_verdict"]
    rc = hc._main(["detect", "--env-json", json.dumps(env)])
    captured = capsys.readouterr()
    assert rc == (2 if refusal else 0)
    if refusal:
        assert captured.out == ""
        assert str(marker_declaration) in captured.err
        assert refusal in captured.err
    else:
        assert captured.err == ""
        assert captured.out.startswith(f"context: {case['expected_verdict']} ")


def test_detect_context_never_reads_configuration(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("detect_context attempted configuration I/O")

    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(hc.terminal_markers, "effective_prefixes", forbidden)
    monkeypatch.setattr(hc.terminal_markers.overrides, "toolkit_override_path", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    assert hc.detect_context({}).context == hc.CONTEXT_HEADLESS
    assert hc.detect_context({"PANE_ID": ""}, ("CMUX_", "PANE_")).context == hc.CONTEXT_INTERACTIVE


@pytest.mark.parametrize("cmd", ["detect", "push-gate", "envelope-plan"])
def test_cli_marker_refusal_never_becomes_headless(cmd, marker_declaration, capsys):
    _write_marker(marker_declaration, "{")
    args = [cmd]
    if cmd == "envelope-plan":
        args += ["--date", "2026-11-30", "--sot-stem", "wave", "--session", "1"]
    assert hc._main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert str(marker_declaration) in captured.err
    assert "invalid UTF-8 JSON" in captured.err


def test_injected_markers_reach_composed_close_paths(tmp_path):
    env = {"PANE_ID": "", "CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(tmp_path)}
    prefixes = ("CMUX_", "PANE_")
    assert hc.envelope_close_plan(env, "2026-11-30", "wave", 1, prefixes=prefixes) is None
    log, _ = _dry_path(env, prefixes=prefixes)
    assert log.context == hc.CONTEXT_INTERACTIVE
    assert log.write_implied is False
    assert log.push.action == hc.PUSH_INTERACTIVE_DRY_RUN


def test_cli_reads_markers_once(marker_declaration, monkeypatch, capsys):
    _write_marker(marker_declaration, '{"prefixes":["PANE_"]}')
    reader = hc.terminal_markers.effective_prefixes
    calls = 0

    def one_snapshot():
        nonlocal calls
        calls += 1
        assert calls == 1, "context must use one configuration snapshot"
        return reader()

    monkeypatch.setattr(hc.terminal_markers, "effective_prefixes", one_snapshot)
    assert hc._main(["detect", "--env-json", '{"PANE_ID":""}']) == 0
    assert capsys.readouterr().out == "context: interactive (signals: PANE_ID)\n"
    assert calls == 1


# ---------------------------------------------------------------------------
# (b) the elicitation-site registry seam
# ---------------------------------------------------------------------------


def test_b_registry_holds_exactly_four_sites():
    assert [s.id for s in hc.SITES] == ["S2", "S3", "S6", "S7"]


def test_b_every_site_has_a_resolved_arm_and_a_basis():
    for site in hc.SITES:
        assert site.arm, f"{site.id} has no default arm"
        assert site.basis, f"{site.id} has no basis for its default arm"
        assert site.kind in (hc.SITE_ELICITATION, hc.SITE_REFERENCE)
        assert hc.resolve_default_arm(site.id) == site.arm


def test_b_resolve_default_arm_rejects_an_unknown_site():
    with pytest.raises(KeyError):
        hc.resolve_default_arm("S99")


def test_b_the_two_live_call_sites_park_rather_than_proceed():
    """Neither site marks a `(Recommended)` arm, so the contract's fallback
    applies: the conservative arm, park rather than proceed. That arm is the
    skill's OWN documented behaviour for an unanswered flag, not an invention:
    'a flag Andrew does not answer at close ships as drafted with its question
    attached to the banner entry'."""
    live = [s for s in hc.SITES if s.kind == hc.SITE_ELICITATION]
    assert [s.id for s in live] == ["S2", "S3"]
    for s in live:
        assert s.arm.startswith("park (")


def test_b_registry_matches_the_live_skill_md():
    """The lint: every `AskUserQuestion` occurrence outside the registry fence
    maps to exactly one registered site, and every registered site matches
    exactly one occurrence. BX12 lands in this same file — an 8th site it adds
    fails here rather than silently acquiring no headless default."""
    text = hc.read_skill_corpus(str(SKILL_DIR))
    passed, violations = hc.check_site_registry(text)
    assert passed, "\n".join(violations)


def test_b_locate_sites_returns_a_line_for_every_site():
    text = hc.read_skill_corpus(str(SKILL_DIR))
    located = hc.locate_sites(text)
    assert sorted(located) == [s.id for s in hc.SITES]
    assert all(n > 0 for n in located.values())
    # In file order, matching the registry's own order.
    assert list(located.values()) == sorted(located.values())


def test_b_an_unregistered_occurrence_fails_the_lint():
    text = hc.read_skill_corpus(str(SKILL_DIR))
    passed, violations = hc.check_site_registry(
        text + "\nA brand new AskUserQuestion nobody registered.\n"
    )
    assert not passed
    assert any("unregistered" in v for v in violations)


@pytest.mark.parametrize("change", ["missing", "duplicated"])
def test_b_missing_or_duplicated_live_site_fails_the_lint(change):
    text = hc.read_skill_corpus(str(SKILL_DIR))
    line = next(line for line in text.splitlines() if hc.SITES[0].anchor in line)
    altered = text.replace(line, "", 1) if change == "missing" else text + "\n" + line
    passed, violations = hc.check_site_registry(altered)
    assert not passed, f"{change} live site must refuse"
    expected = "matches no" if change == "missing" else "anchors must be unique"
    assert any(expected in violation for violation in violations), violations


def test_b_occurrences_inside_the_registry_fence_are_excluded():
    """The fence is what keeps this row's own prose about `AskUserQuestion`
    from inflating the count it documents."""
    fenced = "\n".join(
        [
            hc.REGISTRY_FENCE_BEGIN,
            "This block talks about AskUserQuestion a lot: AskUserQuestion.",
            hc.REGISTRY_FENCE_END,
        ]
    )
    text = hc.read_skill_corpus(str(SKILL_DIR)) + "\n" + fenced + "\n"
    passed, violations = hc.check_site_registry(text)
    assert passed, "\n".join(violations)


# ---------------------------------------------------------------------------
# (c) the push-step stop-and-report gate
# ---------------------------------------------------------------------------


def test_c_bx10_exception_detection_is_exact():
    assert hc.scoped_exception_present("") is False
    assert hc.scoped_exception_present(None) is False
    assert hc.scoped_exception_present("ALLOW_MAIN_PUSH_REPOS=foundry") is False


def test_c_bx10_exception_present_in_the_live_guard_source():
    """BX10 SHIPPED (dotfiles-core#15, merged 2026-09-04T02:09:55Z).

    This assertion used to run the other way: it asserted the exception was
    ABSENT, documenting the row's then-true premise that BX10 was HELD, and it
    was written to fail the day the token landed. It landed, and it fired. The
    tripwire has done its job, so it is inverted rather than deleted — the live
    guard must now KEEP carrying the token, and a chezmoi apply that silently
    dropped it would take ADR 0020 GRANT item 4's precondition back out from
    under the headless close without anything noticing.

    Still `exists()`-guarded: on a runner with no rendered ~/.claude the check
    is vacuous, exactly as before.
    """
    live_guard = Path.home() / ".claude" / "hooks" / "git-guard.sh"
    if live_guard.exists():
        assert hc.scoped_exception_present(live_guard.read_text()) is True


def test_c_bx10_exception_present_once_the_token_ships():
    assert hc.scoped_exception_present('GIT_GUARD_ALLOW_PUSH_REPOS="foundry"') is True


def test_c_adr_status_reads_the_amendment_status_line():
    assert hc.adr_status("**STATUS: PROPOSED — pending Andrew's**") == "PROPOSED"
    assert hc.adr_status("**STATUS: RATIFIED 2026-09-02**") == "RATIFIED"
    assert hc.adr_status("nothing status-shaped here") is None


def test_c_headless_push_stops_and_reports_when_bx10_is_unmerged():
    v = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source="",
        adr_source="STATUS: PROPOSED",
        diff_path="/fixture/close.diff",
    )
    assert v.action == hc.PUSH_STOP_AND_REPORT
    assert v.diff_on_disk == "/fixture/close.diff"
    assert any("GIT_GUARD_ALLOW_PUSH_REPOS" in b for b in v.blockers)
    assert any("PROPOSED" in b for b in v.blockers)


def test_c_the_gate_never_silently_skips():
    """Three actions exist and `skip` is not one of them — a headless run that
    cannot push must SAY so."""
    assert hc.PUSH_ACTIONS == (
        hc.PUSH_INTERACTIVE_DRY_RUN,
        hc.PUSH_STOP_AND_REPORT,
        hc.PUSH_PUSH,
    )
    v = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source="",
        adr_source="STATUS: PROPOSED",
        diff_path="/fixture/close.diff",
    )
    assert "silently skipped" in v.reason
    assert v.reason.strip() != ""


def test_c_the_gate_fails_closed_when_the_guard_source_is_unreadable():
    v = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source=None,
        adr_source="STATUS: RATIFIED 2026-09-02",
        diff_path="/fixture/close.diff",
    )
    assert v.action == hc.PUSH_STOP_AND_REPORT
    assert any("could not be read" in b for b in v.blockers)


def test_c_a_ratified_adr_alone_does_not_unblock_the_push():
    v = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source="",
        adr_source="**STATUS: RATIFIED 2026-09-02**",
        diff_path="/fixture/close.diff",
        pin_scope=COVERING_PIN,
        root_identities=ROOT_IDENTITIES,
    )
    assert v.action == hc.PUSH_STOP_AND_REPORT
    assert v.blockers == (
        "BX10's scoped git-guard exception (GIT_GUARD_ALLOW_PUSH_REPOS) is "
        "absent from the git-guard source",
    )


def test_c_both_bars_clear_lets_the_push_proceed():
    """The forward-compatible arm — proven, but never reachable today. When
    BX10 ships its token AND the amendment's STATUS reads RATIFIED AND the
    push scope covers the root's remote, the gate stops blocking. Nothing
    here executes a push; the gate returns a verdict."""
    v = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source='GIT_GUARD_ALLOW_PUSH_REPOS="foundry"',
        adr_source="**STATUS: RATIFIED 2026-09-02**",
        diff_path="/fixture/close.diff",
        pin_scope=COVERING_PIN,
        root_identities=ROOT_IDENTITIES,
    )
    assert v.action == hc.PUSH_PUSH
    assert v.blockers == ()


# ---------------------------------------------------------------------------
# (c) the push-scope bar — the pin derives from the root's remote
# ---------------------------------------------------------------------------

# Every expected identity below is the literal form git-guard.sh's own header
# comment documents (`github.com/smithadifd/foundry`), never computed here.


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:smithadifd/foundry.git",
        "git@github.com:smithadifd/foundry",
        "https://github.com/smithadifd/foundry.git",
        "https://github.com/smithadifd/foundry.git/",
        "https://github.com/smithadifd/foundry//",
        "http://github.com/smithadifd/foundry",
        "ssh://git@github.com/smithadifd/foundry.git",
    ],
)
def test_c_normalize_push_url_canonicalises_every_github_form(url):
    assert hc.normalize_push_url(url) == "github.com/smithadifd/foundry"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://gitlab.com/smithadifd/foundry.git",
        "git@gitlab.com:smithadifd/foundry.git",
        "/srv/checkouts/foundry",
        "file:///srv/checkouts/foundry",
        "https://github.com",
        "https://github.com/",
        "git@github.com",
        "ssh://git@github.com",
    ],
)
def test_c_normalize_push_url_fails_closed_on_anything_else(url):
    assert hc.normalize_push_url(url) is None


def test_c_pin_covers_requires_an_exact_entry_for_every_identity():
    assert hc.pin_covers("github.com/example/throwaway", ("github.com/example/throwaway",)) is True
    assert hc.pin_covers(
        " github.com/smithadifd/foundry , github.com/example/throwaway ",
        ("github.com/example/throwaway",),
    ) is True
    assert hc.pin_covers(
        "github.com/smithadifd/foundry,github.com/example/throwaway",
        ("github.com/example/throwaway", "github.com/smithadifd/foundry"),
    ) is True


def test_c_pin_covers_fails_closed():
    assert hc.pin_covers(None, ("github.com/example/throwaway",)) is False
    assert hc.pin_covers("", ("github.com/example/throwaway",)) is False
    assert hc.pin_covers("github.com/smithadifd/foundry", ("github.com/example/throwaway",)) is False
    assert hc.pin_covers("github.com/example/throwaway", ()) is False
    assert hc.pin_covers(
        "github.com/example/throwaway",
        ("github.com/example/throwaway", "github.com/example/mirror"),
    ) is False
    # substring / prefix forms never match — the guard compares whole entries
    assert hc.pin_covers("github.com/example/throwaway-2", ("github.com/example/throwaway",)) is False
    assert hc.pin_covers("example/throwaway", ("github.com/example/throwaway",)) is False


def test_c_headless_push_stops_when_the_roots_remote_cannot_be_resolved():
    v = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source='GIT_GUARD_ALLOW_PUSH_REPOS="foundry"',
        adr_source="**STATUS: RATIFIED 2026-09-02**",
        diff_path="/fixture/close.diff",
        pin_scope=COVERING_PIN,
        root_identities=(),
    )
    assert v.action == hc.PUSH_STOP_AND_REPORT
    assert v.blockers == (
        "the harness root's origin push remote could not be resolved to a "
        "github.com owner/repo, so the push scope cannot be checked",
    )


def test_c_headless_push_stops_and_names_the_fix_when_the_pin_points_elsewhere():
    v = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source='GIT_GUARD_ALLOW_PUSH_REPOS="foundry"',
        adr_source="**STATUS: RATIFIED 2026-09-02**",
        diff_path="/fixture/close.diff",
        pin_scope="github.com/smithadifd/foundry",
        root_identities=ROOT_IDENTITIES,
    )
    assert v.action == hc.PUSH_STOP_AND_REPORT
    assert v.blockers == (
        "GIT_GUARD_ALLOW_PUSH_REPOS=github.com/smithadifd/foundry does not "
        "cover the harness root's push remote github.com/example/throwaway "
        "— set GIT_GUARD_ALLOW_PUSH_REPOS=github.com/example/throwaway",
    )
    assert "nothing pushed" in v.reason


def test_c_an_unset_pin_is_reported_as_unset_not_as_empty_string():
    v = hc.push_gate(
        context=hc.CONTEXT_HEADLESS,
        guard_source='GIT_GUARD_ALLOW_PUSH_REPOS="foundry"',
        adr_source="**STATUS: RATIFIED 2026-09-02**",
        pin_scope=None,
        root_identities=ROOT_IDENTITIES,
    )
    assert v.action == hc.PUSH_STOP_AND_REPORT
    assert v.blockers[0].startswith("GIT_GUARD_ALLOW_PUSH_REPOS is unset")
    assert v.blockers[0].endswith("set GIT_GUARD_ALLOW_PUSH_REPOS=github.com/example/throwaway")


def test_c_interactive_push_step_never_consults_the_pin():
    v = hc.push_gate(
        context=hc.CONTEXT_INTERACTIVE,
        guard_source=None,
        adr_source=None,
        pin_scope=None,
        root_identities=(),
    )
    assert v.action == hc.PUSH_INTERACTIVE_DRY_RUN
    assert v.blockers == ()


def test_c_interactive_push_step_is_untouched_by_this_row():
    """An interactive close's push step must not consult BX10 or ADR 0020 at
    all — it does exactly what it did before: show the diff and stop."""
    v = hc.push_gate(
        context=hc.CONTEXT_INTERACTIVE,
        guard_source=None,
        adr_source=None,
        diff_path="/fixture/close.diff",
    )
    assert v.action == hc.PUSH_INTERACTIVE_DRY_RUN
    assert v.blockers == ()
    assert "BX10" not in v.reason
    assert "headless" not in v.reason


# ---------------------------------------------------------------------------
# Fixture (1) — the headless dry-path run
# ---------------------------------------------------------------------------


def test_headless_fixture_matches_the_expected_transcript():
    log, _ = _dry_path(HEADLESS_ENV)
    expected = (FIXTURES / "headless_expected.txt").read_text(encoding="utf-8")
    assert log.render() == expected


def test_headless_fixture_logs_all_four_sites_with_their_arm():
    log, _ = _dry_path(HEADLESS_ENV)
    lines = [ln for ln in log.lines if ln.startswith("headless-default: ")]
    assert len(lines) == 4
    for site, line in zip(hc.SITES, lines):
        assert line == f"headless-default: {site.id} {site.name} → {site.arm}"
    assert log.headless_defaults == tuple((s.id, s.arm) for s in hc.SITES)


def test_headless_fixture_never_reaches_askuserquestion():
    log, calls = _dry_path(HEADLESS_ENV, elicit=_boom)
    assert calls["elicited"] == []
    assert log.elicitations_posed == ()


def test_headless_fixture_still_runs_every_rail():
    log, calls = _dry_path(HEADLESS_ENV)
    assert calls["rails"] == list(hc.RAILS)
    assert log.rails_run == hc.RAILS
    assert hc.RAILS == (
        "origin-write",
        "registry-write",
        "pr-count",
    )


def test_headless_fixture_still_runs_the_close_escalation_reviewer():
    log, calls = _dry_path(HEADLESS_ENV)
    assert calls["reviewer"] == 1
    assert log.escalation_reviewer_ran is True


def test_headless_fixture_implies_write():
    log, _ = _dry_path(HEADLESS_ENV)
    assert log.write_implied is True
    assert any(ln.startswith("headless-implied: --write") for ln in log.lines)


def test_headless_fixture_stops_at_the_push_with_the_diff_on_disk():
    log, _ = _dry_path(HEADLESS_ENV)
    assert log.push.action == hc.PUSH_STOP_AND_REPORT
    assert log.push.diff_on_disk == "/fixture/close.diff"
    push_lines = [ln for ln in log.lines if ln.startswith("push: ")]
    assert len(push_lines) == 1
    assert push_lines[0].startswith("push: STOP-AND-REPORT — ")
    assert "/fixture/close.diff" in push_lines[0]


def test_headless_fixture_refuses_a_missing_rail_rather_than_skipping_it():
    """'every rail still runs' is enforced, not assumed."""
    with pytest.raises(ValueError) as exc:
        _dry_path(HEADLESS_ENV, rails={"origin-write": lambda: True})
    assert "registry-write" in str(exc.value)


# ---------------------------------------------------------------------------
# Fixture (2) — the interactive regression bar
# ---------------------------------------------------------------------------


def test_interactive_fixture_matches_the_ct11_baseline():
    """This fixture used to be named 'the pre-change baseline' and asserted
    byte-identity with the interactive rendering BX8 originally shipped —
    true until CT11. `close_ask_rail.py`'s marker is the close-escalation-
    reviewer's SPAWN, not its return, so BX8's own interactive branch (elicit
    S2/S3 live, right after that spawn) could never pass its own rail. CT11
    retired that live call in both modes; the fixture moved once,
    deliberately, to the ordering this rail was actually built to enforce —
    see `interactive_baseline.txt`'s `default: …` lines."""
    log, _ = _dry_path(INTERACTIVE_ENV)
    baseline = (FIXTURES / "interactive_baseline.txt").read_text(encoding="utf-8")
    assert log.render() == baseline


def test_interactive_fixture_carries_no_token_this_row_introduced():
    log, _ = _dry_path(INTERACTIVE_ENV)
    rendered = log.render()
    for token in ("headless", "HEADLESS", "BX8", "BX10", "ADR 0020", "STOP-AND-REPORT"):
        assert token not in rendered, f"{token!r} leaked into an interactive close"


def test_interactive_fixture_never_elicits_s2_s3_live_and_logs_their_default():
    """CT11: `elicit` is never called, in either mode — S2/S3 always resolve
    to `park` now, the same arm headless always took, because both are
    definitionally after `close_ask_rail.py`'s marker (the reviewer spawn)."""
    log, calls = _dry_path(INTERACTIVE_ENV, elicit=_boom)
    assert calls["elicited"] == []
    assert log.elicitations_posed == ()
    assert log.headless_defaults == (("S2", hc.PARK_ARM), ("S3", hc.PARK_ARM))


def test_interactive_fixture_runs_the_same_rails_and_reviewer():
    log, calls = _dry_path(INTERACTIVE_ENV)
    assert calls["rails"] == list(hc.RAILS)
    assert calls["reviewer"] == 1


def test_interactive_fixture_does_not_imply_write():
    log, _ = _dry_path(INTERACTIVE_ENV)
    assert log.write_implied is False
    assert log.push.action == hc.PUSH_INTERACTIVE_DRY_RUN


def test_interactive_under_cmux_is_the_same_baseline():
    log, _ = _dry_path(CMUX_ENV)
    assert log.render() == (FIXTURES / "interactive_baseline.txt").read_text(
        encoding="utf-8"
    )


def test_interactive_is_unchanged_even_when_bx10_has_landed():
    """The regression bar's sharpest form: once BX10 merges, an interactive
    close must STILL be byte-identical. Only the headless branch may move."""
    log, _ = _dry_path(
        INTERACTIVE_ENV,
        guard_source='GIT_GUARD_ALLOW_PUSH_REPOS="foundry"',
        adr_source="**STATUS: RATIFIED 2026-09-02**",
    )
    assert log.render() == (FIXTURES / "interactive_baseline.txt").read_text(
        encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# CLI seam
# ---------------------------------------------------------------------------


@pytest.fixture
def close_person_reads(tmp_path, monkeypatch):
    """Use the real reader with an isolated HOME and a fresh process cache."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ORIGIN_PERSON", raising=False)
    spec = importlib.util.spec_from_file_location(
        "origin_person", SKILL_DIR.parent / "_lib" / "origin_person.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    read = module.read_origin_person
    calls = []

    def counted_read():
        calls.append(None)
        return read()

    monkeypatch.setattr(module, "read_origin_person", counted_read)
    return calls


@pytest.mark.parametrize("source", ["env", "config"])
def test_cli_sites_names_configured_person(
    source, close_person_reads, tmp_path, monkeypatch, capsys
):
    person = "OrbitPerson7"
    if source == "env":
        monkeypatch.setenv("ORIGIN_PERSON", person)
    else:
        config = tmp_path / ".claude" / "skill-config" / "session-handoff.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"origin_person": person}), encoding="utf-8")
    assert hc._main(["sites"]) == 0
    out = capsys.readouterr().out
    assert f"question STILL reaches {person} through the " in out
    assert f"whether {person} answered." in out


@pytest.mark.parametrize("value", [None, "", "not a token"])
def test_cli_sites_unconfigured_person_is_neutral(
    value, close_person_reads, monkeypatch, capsys
):
    if value is not None:
        monkeypatch.setenv("ORIGIN_PERSON", value)
    assert hc._main(["sites"]) == 0
    out = capsys.readouterr().out
    assert "question STILL reaches the owner through the " in out
    assert "whether the owner answered." in out


def test_cli_sites_reads_person_once(close_person_reads, monkeypatch, capsys):
    monkeypatch.setenv("ORIGIN_PERSON", "OrbitPerson7")
    assert hc._main(["sites"]) == 0
    out = capsys.readouterr().out
    assert out.count("    basis: ") == 4
    assert close_person_reads == [None], "person must be read once for the full report"


def test_cli_sites_prints_all_four_with_their_arms(capsys):
    rc = hc._main(["sites"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.count("headless-default: ") == 4
    for site in hc.SITES:
        assert site.id in out


def test_cli_lint_passes_against_the_live_skill_md(capsys):
    rc = hc._main(["lint", str(SKILL_DIR)])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.startswith("PASS")


def test_corpus_reader_orders_the_chapters_and_refuses_a_partial_read(tmp_path):
    d = tmp_path / "skill"
    (d / "references").mkdir(parents=True)
    (d / "SKILL.md").write_text("toc\n", encoding="utf-8")
    (d / "references" / "90-late.md").write_text("late\n", encoding="utf-8")
    (d / "references" / "04-early.md").write_text("early\n", encoding="utf-8")
    (d / "references" / "notes.md").write_text("NOT A CHAPTER\n", encoding="utf-8")
    assert hc.read_skill_corpus(str(d)) == "toc\n\nearly\n\nlate\n"
    assert hc.read_skill_corpus(str(d / "SKILL.md")) == "toc\n"
    (d / "SKILL.md").unlink()
    assert hc.read_skill_corpus(str(d)) is None


def test_corpus_reader_refuses_a_table_of_contents_with_no_chapters(tmp_path):
    d = tmp_path / "skill"
    d.mkdir()
    (d / "SKILL.md").write_text("toc\n", encoding="utf-8")
    assert hc.read_skill_corpus(str(d)) is None          # no references/ at all
    (d / "references").mkdir()
    (d / "references" / "notes.md").write_text("not a chapter\n", encoding="utf-8")
    assert hc.read_skill_corpus(str(d)) is None          # references/ without NN- chapters


def test_live_corpus_lint_is_not_green_by_emptiness():
    text = hc.read_skill_corpus(str(SKILL_DIR))
    assert text is not None
    assert len(hc.find_elicitation_occurrences(text)) == len(hc.SITES)


def test_cli_lint_fails_on_an_unregistered_occurrence(tmp_path, capsys):
    p = tmp_path / "SKILL.md"
    p.write_text(hc.read_skill_corpus(str(SKILL_DIR)) + "\nstray AskUserQuestion\n")
    rc = hc._main(["lint", str(p)])
    assert rc == 1
    assert "FAIL" in capsys.readouterr().out


def test_cli_detect_reports_the_context(capsys):
    assert hc._main(["detect", "--env-json", json.dumps(HEADLESS_ENV)]) == 0
    assert "headless" in capsys.readouterr().out
    assert hc._main(["detect", "--env-json", json.dumps(INTERACTIVE_ENV)]) == 0
    assert "interactive" in capsys.readouterr().out


def test_cli_push_gate_exits_nonzero_when_it_stops(capsys):
    rc = hc._main(
        [
            "push-gate",
            "--env-json",
            json.dumps(HEADLESS_ENV),
            "--guard-source-text",
            "",
            "--adr-source-text",
            "STATUS: PROPOSED",
            "--diff-path",
            "/fixture/close.diff",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 2
    assert "STOP-AND-REPORT" in out
    assert "/fixture/close.diff" in out


# ---------------------------------------------------------------------------
# (d) The SHIPPED/GATED/DELIVERED report seam (CQ6, extended by CT5)
#
# `<roadmaps>/wave-current.md` § Queue CQ, row CQ6 — "the report
# carries two named sections — SHIPPED (merged, with PR + commit) and GATED
# (one line per held item: the gate that holds it … and exactly what clears
# it, in NEEDS-YOU four-field shape); a row in GATED can never print as DONE;
# the notifier summary counts both (`shipped n · gated m`)." (paraphrased) Extended by Queue CT,
# row CT5 (this row's own change, § (e) below) to a THIRD named section,
# DELIVERED — the report now carries three named sections and the summary
# line counts all three (`shipped n · gated m · delivered k`).
#
# Seams exercised here, each with its own malformed/absence case:
#   - the report render (rows -> SHIPPED/GATED/DELIVERED text) — zero rows
#   - the GATED-line shape (all four NEEDS-YOU fields present) — an unknown
#     gate kind
#   - the never-DONE-under-GATED invariant (negative test)  — a row with no
#     state, and a HELD row forced at `_render_shipped_line`
#   - the summary line counts (`shipped n · gated m · delivered k`)
#
# Every expected report below is a literal fixture file, hand-authored
# independently of `render_shipped_gated_report` — not recomputed by the
# function under test.
# ---------------------------------------------------------------------------

REPORT_FIXTURES = Path(__file__).parent / "fixtures" / "headless_close"


def _merged(row_id, title, pr, sha):
    return hc.ReportRow(
        id=row_id, title=title, raw_state="MERGED", pr_url=pr, commit_sha=sha
    )


def _gated(row_id, title, raw_state, gate_kind, ask, effort, unblocks, default):
    return hc.ReportRow(
        id=row_id,
        title=title,
        raw_state=raw_state,
        gate_kind=gate_kind,
        clears=hc.NeedsYouFields(
            ask=ask, effort=effort, unblocks=unblocks, default=default
        ),
    )


def test_d_render_report_all_shipped_matches_the_literal_fixture():
    rows = [
        _merged(
            "R1",
            "Rollup verb ships",
            "https://github.com/smithadifd/claude-toolkit/pull/401",
            "1a2b3c4",
        ),
        _merged(
            "R2",
            "Chart reads the rollup",
            "https://github.com/smithadifd/claude-toolkit/pull/402",
            "5d6e7f8",
        ),
    ]
    expected = (REPORT_FIXTURES / "shipped_gated_all_shipped.txt").read_text(
        encoding="utf-8"
    )
    assert hc.render_shipped_gated_report(rows) == expected


def test_d_render_report_all_gated_matches_the_literal_fixture():
    rows = [
        _gated(
            "R3",
            "Board schema value",
            "HELD",
            hc.GATE_PR_AT_RECOMMEND,
            "merge PR #403 (the proposal Type value)",
            "3 min",
            "R3, R5",
            "waits at recommend until merged",
        ),
        _gated(
            "R4",
            "Urgent label trigger",
            "PARKED",
            hc.GATE_PRE_SPAWN_LINT_PARK,
            "confirm the AI Label name before the lint reruns",
            "2 min",
            "R4's builder respawns",
            "stays parked, unanswered",
        ),
    ]
    expected = (REPORT_FIXTURES / "shipped_gated_all_gated.txt").read_text(
        encoding="utf-8"
    )
    assert hc.render_shipped_gated_report(rows) == expected


def test_d_render_report_mixed_matches_the_literal_fixture():
    rows = [
        _merged(
            "R1",
            "Rollup verb ships",
            "https://github.com/smithadifd/claude-toolkit/pull/404",
            "9f8e7d6",
        ),
        _gated(
            "R5",
            "Reviewer flag on the ORIGIN quote",
            "HELD",
            hc.GATE_REVIEWER_FLAG,
            "resolve the reviewer's ORIGIN-quote flag on PR #405",
            "5 min",
            "R5 clears to merge",
            "stays flagged, PR sits at recommend",
        ),
        _gated(
            "R6",
            "One slice past the wave's cap",
            "PARKED",
            hc.GATE_BUDGET,
            "approve one more builder spawn past the wave's cap",
            "1 min",
            "R6's remaining slice builds",
            "R6 final-parks this wave, re-charters next CHART",
        ),
    ]
    expected = (REPORT_FIXTURES / "shipped_gated_mixed.txt").read_text(
        encoding="utf-8"
    )
    assert hc.render_shipped_gated_report(rows) == expected


def test_d_render_report_zero_rows_renders_all_three_sections_explicitly_empty():
    """Absence case for the report-render seam: zero rows never omits a
    section — each of the three renders `(none)` rather than nothing.
    Updated for CT5's third `DELIVERED` section (was: "both sections")."""
    assert hc.render_shipped_gated_report([]) == (
        "SHIPPED (0)\n(none)\n\nGATED (0)\n(none)\n\nDELIVERED (0)\n(none)\n"
    )


def test_d_summary_line_counts_all_three_sections():
    """Updated for CT5's third `DELIVERED` count (was: "both sections")."""
    rows = [
        _merged("R1", "t", "https://github.com/x/y/pull/1", "abc1234"),
        _gated(
            "R2",
            "t",
            "HELD",
            hc.GATE_BUDGET,
            "ask",
            "1 min",
            "unblocks",
            "default",
        ),
        _gated(
            "R3",
            "t",
            "PARKED",
            hc.GATE_BUDGET,
            "ask",
            "1 min",
            "unblocks",
            "default",
        ),
    ]
    assert hc.summary_line(rows) == "shipped 1 · gated 2 · delivered 0"


def test_d_summary_line_zero_rows_is_not_blank():
    assert hc.summary_line([]) == "shipped 0 · gated 0 · delivered 0"


def test_d_gated_row_requires_a_registered_gate_kind():
    """The GATED-line shape's malformed case: an unknown gate kind."""
    with pytest.raises(ValueError, match="gate_kind"):
        hc.ReportRow(
            id="R7",
            title="t",
            raw_state="HELD",
            gate_kind="some kind nobody registered",
            clears=hc.NeedsYouFields(
                ask="a", effort="b", unblocks="c", default="d"
            ),
        )


def test_d_gated_row_requires_all_four_needs_you_fields():
    """The GATED-line shape: every field of `NeedsYouFields` is mandatory."""
    with pytest.raises(ValueError, match="default"):
        hc.NeedsYouFields(ask="a", effort="b", unblocks="c", default="   ")


def test_d_gated_row_requires_clears_present():
    with pytest.raises(ValueError, match="clears"):
        hc.ReportRow(
            id="R8",
            title="t",
            raw_state="HELD",
            gate_kind=hc.GATE_BUDGET,
            clears=None,
        )


def test_d_shipped_row_requires_pr_and_commit():
    with pytest.raises(ValueError, match="pr_url and commit_sha"):
        hc.ReportRow(id="R9", title="t", raw_state="MERGED", pr_url=None, commit_sha=None)


def test_d_a_row_with_no_state_fails_loud_rather_than_defaulting_to_shipped():
    """The never-DONE-under-GATED invariant's absence case: a row carrying no
    state at all must never resolve to SHIPPED by default — it must fail."""
    with pytest.raises(ValueError, match="no state"):
        hc.ReportRow(id="R10", title="t", raw_state="").section()


def test_d_an_unknown_raw_state_fails_loud_too():
    """Construction always runs `__post_init__`, so to reach `section()` on an
    otherwise-valid instance with an unregistered state, build a valid HELD
    row and then move its `raw_state` to something `RAW_STATE_SECTION` does
    not know — frozen, so `object.__setattr__` is the only way in, same as
    any frozen-dataclass mutation test. Uses `"NOPE"`, not `"DONE"` — CT5
    registers `"DONE"` (DELIVERED), so it is no longer an example of an
    unknown state."""
    row = _gated("R11", "t", "HELD", hc.GATE_BUDGET, "a", "b", "c", "d")
    object.__setattr__(row, "raw_state", "NOPE")
    with pytest.raises(ValueError, match="unknown raw_state"):
        row.section()


def test_d_a_held_row_can_never_render_under_shipped():
    """THE negative test CQ6's OUTCOME requires: a HELD/PARKED row rendering
    under SHIPPED fails, rather than silently printing as done."""
    held = _gated(
        "R12",
        "A held row",
        "HELD",
        hc.GATE_REVIEWER_FLAG,
        "resolve the flag",
        "5 min",
        "R12 clears to merge",
        "stays flagged",
    )
    with pytest.raises(ValueError, match="can never render under SHIPPED"):
        hc._render_shipped_line(held)

    parked = _gated(
        "R13",
        "A parked row",
        "PARKED",
        hc.GATE_PRE_SPAWN_LINT_PARK,
        "confirm the label",
        "2 min",
        "R13's builder respawns",
        "stays parked",
    )
    with pytest.raises(ValueError, match="can never render under SHIPPED"):
        hc._render_shipped_line(parked)


def test_d_a_merged_row_can_never_render_under_gated():
    """Symmetric guard on the other side of the same invariant."""
    merged = _merged("R14", "t", "https://github.com/x/y/pull/1", "abc1234")
    with pytest.raises(ValueError):
        hc._render_gated_lines(merged)


def test_d_report_never_contains_the_word_done():
    """CQ6's OUTCOME in one string check: nothing this render ever produces
    reads DONE, in either section."""
    rows = [
        _merged("R1", "t", "https://github.com/x/y/pull/1", "abc1234"),
        _gated(
            "R2",
            "t",
            "HELD",
            hc.GATE_BUDGET,
            "ask",
            "1 min",
            "unblocks",
            "default",
        ),
    ]
    rendered = hc.render_shipped_gated_report(rows)
    assert "DONE" not in rendered


# ---------------------------------------------------------------------------
# (d) The `report` CLI subcommand — review finding F1 (PR #330)
#
# F1: the render must be reachable from the documented headless-close path,
# not only by Python import. These tests exercise `hc._main(["report", ...])`
# exactly as the fixed-helper tests above exercise the pure functions
# directly — the PUBLIC path, end to end, JSON rows in, rendered text out.
# ---------------------------------------------------------------------------

_MIXED_ROWS_JSON = json.dumps(
    [
        {
            "id": "R1",
            "title": "Rollup verb ships",
            "raw_state": "MERGED",
            "pr_url": "https://github.com/smithadifd/claude-toolkit/pull/404",
            "commit_sha": "9f8e7d6",
        },
        {
            "id": "R5",
            "title": "Reviewer flag on the ORIGIN quote",
            "raw_state": "HELD",
            "gate_kind": hc.GATE_REVIEWER_FLAG,
            "clears": {
                "ask": "resolve the reviewer's ORIGIN-quote flag on PR #405",
                "effort": "5 min",
                "unblocks": "R5 clears to merge",
                "default": "stays flagged, PR sits at recommend",
            },
        },
        {
            "id": "R6",
            "title": "One slice past the wave's cap",
            "raw_state": "PARKED",
            "gate_kind": hc.GATE_BUDGET,
            "clears": {
                "ask": "approve one more builder spawn past the wave's cap",
                "effort": "1 min",
                "unblocks": "R6's remaining slice builds",
                "default": "R6 final-parks this wave, re-charters next CHART",
            },
        },
    ]
)


def test_cli_report_help_lists_the_subcommand(capsys):
    with pytest.raises(SystemExit) as exc:
        hc._main(["report", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "rows_json" in out
    assert "--summary-line" in out


def test_cli_report_matches_the_mixed_fixture_byte_for_byte(tmp_path, capsys):
    """The public CLI path, over the same data as the mixed fixture, must
    match the same literal expected-report file the pure-function test uses
    — proving the CLI is a thin, faithful wrapper over the render seam."""
    p = tmp_path / "rows.json"
    p.write_text(_MIXED_ROWS_JSON)
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 0
    expected = (REPORT_FIXTURES / "shipped_gated_mixed.txt").read_text(
        encoding="utf-8"
    )
    assert out == expected


def test_cli_report_summary_line_flag_prints_only_the_summary(tmp_path, capsys):
    p = tmp_path / "rows.json"
    p.write_text(_MIXED_ROWS_JSON)
    rc = hc._main(["report", str(p), "--summary-line"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out == "shipped 1 · gated 2 · delivered 0\n"


def test_cli_report_reads_stdin_when_path_omitted(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(_MIXED_ROWS_JSON))
    rc = hc._main(["report"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.startswith("SHIPPED (1)")


def test_cli_report_a_malformed_row_exits_nonzero_with_one_line_reason(
    tmp_path, capsys
):
    """The existing ValueError surfaces at the CLI boundary — fail loud,
    D1's spirit, extended to the documented entry point (F1)."""
    p = tmp_path / "rows.json"
    p.write_text(json.dumps([{"id": "R7", "title": "t", "raw_state": "HELD"}]))
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.count("\n") == 1
    assert out.startswith("FAIL: ")


def test_cli_report_a_held_row_appears_only_under_gated_never_shipped(
    tmp_path, capsys
):
    """F2 (major, extended through the public path): a HELD row's id must
    appear under GATED and never between the SHIPPED header and the GATED
    header."""
    p = tmp_path / "rows.json"
    p.write_text(_MIXED_ROWS_JSON)
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 0
    shipped_pos = out.index("SHIPPED")
    gated_pos = out.index("GATED")
    shipped_block = out[shipped_pos:gated_pos]
    gated_block = out[gated_pos:]
    assert "R1" in shipped_block and "R1" not in gated_block
    for held_id in ("R5", "R6"):
        assert held_id not in shipped_block, (
            f"{held_id} (HELD/PARKED) must never appear under SHIPPED"
        )
        assert held_id in gated_block


def test_cli_report_a_row_forced_to_an_invalid_shipped_state_exits_nonzero(
    tmp_path, capsys
):
    """F2's other half: a row whose state is forced to something that reads
    like 'shipped' but is not the registered `MERGED` state (i.e. a
    HELD/PARKED-shaped row someone tried to mark done) must exit non-zero,
    never render under SHIPPED."""
    p = tmp_path / "rows.json"
    p.write_text(
        json.dumps(
            [
                {
                    "id": "R8",
                    "title": "t",
                    "raw_state": "SHIPPED",
                    "gate_kind": hc.GATE_BUDGET,
                    "clears": {
                        "ask": "a",
                        "effort": "b",
                        "unblocks": "c",
                        "default": "d",
                    },
                }
            ]
        )
    )
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "R8" in out
    assert "unknown raw_state" in out


def test_cli_report_positional_ordering_for_the_mixed_fixture(tmp_path, capsys):
    """F3 (stronger than the string-search test above): every gated row id
    occurs strictly after the GATED header, and no gated id occurs between
    the SHIPPED header and the GATED header — a positional check that a
    misclassified row without the literal word "DONE" could still slip."""
    p = tmp_path / "rows.json"
    p.write_text(_MIXED_ROWS_JSON)
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 0
    shipped_pos = out.index("SHIPPED")
    gated_pos = out.index("GATED")
    assert shipped_pos < gated_pos
    for gated_id in ("R5", "R6"):
        idx = out.index(gated_id)
        assert idx > gated_pos, f"{gated_id} must occur after the GATED header"
        assert not (shipped_pos < idx < gated_pos), (
            f"{gated_id} must never occur between the SHIPPED and GATED headers"
        )


# ---------------------------------------------------------------------------
# (e) The DELIVERED report seam (CT5) — a third named section
#
# `<roadmaps>/wave-current.md` § Queue CT, row CT5 — "a row whose
# ledger stamp is DONE with no PR … renders under a third named section
# `DELIVERED` (one line: row id · what was delivered · the session-stamp
# pointer), never under `SHIPPED` … and never under `GATED`." The class
# itself: `<standards>/delegation-loop.md` § *Decision records* →
# *PR-less DONE rows* — keyed on one observable: the row's ledger stamp
# reads DONE and no PR exists.
#
# Seams exercised here, each with its own malformed/absence case:
#   - the DELIVERED derivation on `ReportRow.section()`      — a DONE row that
#     DOES carry a pr_url/commit_sha (D2's negative: not this class, FAIL)
#   - the "cannot be placed under SHIPPED/GATED" property     — symmetric
#     negative tests, same shape as (d)'s HELD/MERGED negatives
#   - the DELIVERED-line render shape                         — literal
#     fixture, hand-authored independently of the renderer
#   - the summary line's three-way count (`shipped n · gated m · delivered k`)
# ---------------------------------------------------------------------------


def _delivered(row_id, title, stamp_pointer):
    return hc.ReportRow(
        id=row_id, title=title, raw_state="DONE", stamp_pointer=stamp_pointer
    )


def test_e_delivered_row_requires_stamp_pointer():
    with pytest.raises(ValueError, match="stamp_pointer"):
        hc.ReportRow(id="R20", title="t", raw_state="DONE")


def test_e_delivered_row_requires_a_non_blank_stamp_pointer():
    with pytest.raises(ValueError, match="stamp_pointer"):
        hc.ReportRow(id="R20", title="t", raw_state="DONE", stamp_pointer="   ")


def test_e_delivered_row_rejects_a_pr_url():
    """D2's negative: a DONE row that DOES carry a PR is not the PR-less
    class — it must fail rather than silently render as DELIVERED."""
    with pytest.raises(ValueError, match="MERGED"):
        hc.ReportRow(
            id="R21",
            title="t",
            raw_state="DONE",
            stamp_pointer="roadmaps/wave-current.md § Session #351",
            pr_url="https://github.com/smithadifd/claude-toolkit/pull/406",
        )


def test_e_delivered_row_rejects_a_commit_sha():
    with pytest.raises(ValueError, match="MERGED"):
        hc.ReportRow(
            id="R22",
            title="t",
            raw_state="DONE",
            stamp_pointer="roadmaps/wave-current.md § Session #351",
            commit_sha="abc1234",
        )


def test_e_render_report_all_delivered_matches_the_literal_fixture():
    rows = [
        _delivered(
            "R20",
            "Research spike into the OMP driver latency",
            "roadmaps/wave-current.md § Session #351",
        ),
        _delivered(
            "R21",
            "Triage-third-lane investigation doc",
            "roadmaps/triage-third-lane.md § Session #348",
        ),
    ]
    expected = (REPORT_FIXTURES / "shipped_gated_all_delivered.txt").read_text(
        encoding="utf-8"
    )
    assert hc.render_shipped_gated_report(rows) == expected


def test_e_a_delivered_row_can_never_render_under_shipped():
    row = _delivered("R20", "t", "roadmaps/wave-current.md § Session #351")
    with pytest.raises(ValueError, match="can never render under SHIPPED"):
        hc._render_shipped_line(row)


def test_e_a_delivered_row_can_never_render_under_gated():
    row = _delivered("R20", "t", "roadmaps/wave-current.md § Session #351")
    with pytest.raises(ValueError):
        hc._render_gated_lines(row)


def test_e_a_merged_row_can_never_render_under_delivered():
    row = _merged("R1", "t", "https://github.com/x/y/pull/1", "abc1234")
    with pytest.raises(ValueError):
        hc._render_delivered_line(row)


def test_e_a_held_row_can_never_render_under_delivered():
    row = _gated(
        "R2", "t", "HELD", hc.GATE_BUDGET, "ask", "1 min", "unblocks", "default"
    )
    with pytest.raises(ValueError):
        hc._render_delivered_line(row)


def test_e_report_never_contains_the_bare_word_done():
    """CQ6's OUTCOME extended to CT5: nothing this render ever produces reads
    the bare word DONE — DELIVERED is not a synonym for it, and the header
    itself never prints DONE."""
    rows = [
        _merged("R1", "t", "https://github.com/x/y/pull/1", "abc1234"),
        _gated(
            "R2", "t", "HELD", hc.GATE_BUDGET, "ask", "1 min", "unblocks", "default"
        ),
        _delivered("R20", "t", "roadmaps/wave-current.md § Session #351"),
    ]
    rendered = hc.render_shipped_gated_report(rows)
    assert "DONE" not in rendered


# ---------------------------------------------------------------------------
# (e) The `report` CLI subcommand, extended for DELIVERED
# ---------------------------------------------------------------------------

_ALL_THREE_ROWS_JSON = json.dumps(
    [
        {
            "id": "R1",
            "title": "Rollup verb ships",
            "raw_state": "MERGED",
            "pr_url": "https://github.com/smithadifd/claude-toolkit/pull/404",
            "commit_sha": "9f8e7d6",
        },
        {
            "id": "R5",
            "title": "Reviewer flag on the ORIGIN quote",
            "raw_state": "HELD",
            "gate_kind": hc.GATE_REVIEWER_FLAG,
            "clears": {
                "ask": "resolve the reviewer's ORIGIN-quote flag on PR #405",
                "effort": "5 min",
                "unblocks": "R5 clears to merge",
                "default": "stays flagged, PR sits at recommend",
            },
        },
        {
            "id": "R20",
            "title": "Research spike into the OMP driver latency",
            "raw_state": "DONE",
            "stamp_pointer": "roadmaps/wave-current.md § Session #351",
        },
    ]
)


def test_cli_report_a_delivered_row_appears_only_under_delivered(tmp_path, capsys):
    p = tmp_path / "rows.json"
    p.write_text(_ALL_THREE_ROWS_JSON)
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 0
    shipped_pos = out.index("SHIPPED")
    gated_pos = out.index("GATED")
    delivered_pos = out.index("DELIVERED")
    assert shipped_pos < gated_pos < delivered_pos
    shipped_block = out[shipped_pos:gated_pos]
    gated_block = out[gated_pos:delivered_pos]
    delivered_block = out[delivered_pos:]
    assert "R1" in shipped_block
    assert "R5" in gated_block
    assert "R20" in delivered_block
    assert "R20" not in shipped_block
    assert "R20" not in gated_block


def test_cli_report_summary_line_counts_delivered(tmp_path, capsys):
    p = tmp_path / "rows.json"
    p.write_text(_ALL_THREE_ROWS_JSON)
    rc = hc._main(["report", str(p), "--summary-line"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out == "shipped 1 · gated 1 · delivered 1\n"


def test_cli_report_a_done_row_with_a_pr_exits_nonzero(tmp_path, capsys):
    """D2's negative through the public CLI path: a DONE row carrying a
    pr_url is not the PR-less class and must fail loud, never silently
    render as DELIVERED (or as SHIPPED)."""
    p = tmp_path / "rows.json"
    p.write_text(
        json.dumps(
            [
                {
                    "id": "R23",
                    "title": "t",
                    "raw_state": "DONE",
                    "stamp_pointer": "roadmaps/wave-current.md § Session #351",
                    "pr_url": "https://github.com/smithadifd/claude-toolkit/pull/407",
                }
            ]
        )
    )
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.startswith("FAIL: ")
    assert "MERGED" in out


# ---------------------------------------------------------------------------
# (f) JSON -> row type validation at the fail-loud boundary
# (fix-forward #1, PR #350 review)
#
# The promised one-line `FAIL: <reason>` path was bypassed for a non-mapping
# row (`rows_from_json` iterated the list unchecked) and for a non-string
# field (a numeric `stamp_pointer`/`id`, a numeric NEEDS-YOU field) — those
# crashed inside `.strip()` or an f-string with a raw traceback instead of
# the documented `FAIL: <reason>` exit 1. `_string_field` is the seam that
# now catches every one of these at the JSON boundary, independent of
# `ReportRow.__post_init__`'s own (already-tested) state-dependent checks.
# ---------------------------------------------------------------------------


def test_f_rows_from_json_rejects_a_null_row():
    with pytest.raises(ValueError, match="row 0: expected an object"):
        hc.rows_from_json("[null]")


def test_f_rows_from_json_rejects_a_number_row():
    with pytest.raises(ValueError, match="row 0: expected an object"):
        hc.rows_from_json("[1]")


def test_f_rows_from_json_rejects_a_string_row():
    with pytest.raises(ValueError, match="row 0: expected an object"):
        hc.rows_from_json('["x"]')


def test_f_rows_from_json_rejects_a_non_mapping_row_by_position():
    """A malformed row later in the array is still caught (not only index 0)
    — the index the error names matches where the bad row actually sits."""
    with pytest.raises(ValueError, match="row 1: expected an object"):
        hc.rows_from_json(
            json.dumps(
                [
                    {
                        "id": "R1",
                        "title": "t",
                        "raw_state": "MERGED",
                        "pr_url": "https://github.com/x/y/pull/1",
                        "commit_sha": "abc1234",
                    },
                    "not an object",
                ]
            )
        )


def test_f_rows_from_json_rejects_a_numeric_stamp_pointer():
    with pytest.raises(ValueError, match="stamp_pointer` must be a string"):
        hc.rows_from_json(
            json.dumps(
                [{"id": "X", "title": "t", "raw_state": "DONE", "stamp_pointer": 5}]
            )
        )


def test_f_rows_from_json_rejects_a_numeric_id():
    with pytest.raises(ValueError, match="`id` must be a string"):
        hc.rows_from_json(
            json.dumps(
                [
                    {
                        "id": 5,
                        "title": "t",
                        "raw_state": "MERGED",
                        "pr_url": "https://github.com/x/y/pull/1",
                        "commit_sha": "abc1234",
                    }
                ]
            )
        )


def test_f_rows_from_json_rejects_a_numeric_needs_you_field():
    """The GATED-line NEEDS-YOU fields die at `.strip()` on a numeric value
    without this boundary check — same class of bug as the numeric
    `stamp_pointer`, one layer deeper (inside `clears`)."""
    with pytest.raises(ValueError, match="`ask` must be a string"):
        hc.rows_from_json(
            json.dumps(
                [
                    {
                        "id": "R2",
                        "title": "t",
                        "raw_state": "HELD",
                        "gate_kind": hc.GATE_BUDGET,
                        "clears": {
                            "ask": 5,
                            "effort": "1 min",
                            "unblocks": "u",
                            "default": "d",
                        },
                    }
                ]
            )
        )


def test_f_a_present_but_blank_optional_field_is_still_a_valid_string():
    """D5's other half: a present empty string is a valid string at this
    boundary (not a type error) — the existing falsy checks downstream
    (`ReportRow.__post_init__`, `NeedsYouFields.__post_init__`) are what
    reject blankness where it matters; `_string_field` only enforces type."""
    row = hc._report_row_from_dict(
        {
            "id": "R30",
            "title": "t",
            "raw_state": "DONE",
            "stamp_pointer": "roadmaps/wave-current.md § Session #351",
            "commit_sha": "",
        }
    )
    assert row.commit_sha == ""


# ---------------------------------------------------------------------------
# (f) The `report` CLI subcommand — each probe prints exactly one FAIL: line
# ---------------------------------------------------------------------------


def test_cli_report_a_null_row_exits_nonzero_with_one_fail_line(tmp_path, capsys):
    p = tmp_path / "rows.json"
    p.write_text("[null]")
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.count("\n") == 1
    assert out.startswith("FAIL: ")
    assert "expected an object" in out


def test_cli_report_a_number_row_exits_nonzero_with_one_fail_line(tmp_path, capsys):
    p = tmp_path / "rows.json"
    p.write_text("[1]")
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.count("\n") == 1
    assert out.startswith("FAIL: ")


def test_cli_report_a_string_row_exits_nonzero_with_one_fail_line(tmp_path, capsys):
    p = tmp_path / "rows.json"
    p.write_text('["x"]')
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.count("\n") == 1
    assert out.startswith("FAIL: ")


def test_cli_report_a_numeric_stamp_pointer_exits_nonzero_with_one_fail_line(
    tmp_path, capsys
):
    p = tmp_path / "rows.json"
    p.write_text(
        json.dumps(
            [{"id": "X", "title": "t", "raw_state": "DONE", "stamp_pointer": 5}]
        )
    )
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.count("\n") == 1
    assert out.startswith("FAIL: ")
    assert "stamp_pointer" in out


def test_cli_report_a_numeric_id_exits_nonzero_with_one_fail_line(tmp_path, capsys):
    p = tmp_path / "rows.json"
    p.write_text(
        json.dumps(
            [
                {
                    "id": 5,
                    "title": "t",
                    "raw_state": "MERGED",
                    "pr_url": "https://github.com/x/y/pull/1",
                    "commit_sha": "abc1234",
                }
            ]
        )
    )
    rc = hc._main(["report", str(p)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.count("\n") == 1
    assert out.startswith("FAIL: ")
    assert "id" in out


def test_envelope_plan_tick_log_non_utf8_does_not_abort(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "tick.log").write_bytes(b"\xff\xfe\n")
    env = {"CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(scratch)}
    plan = hc.envelope_close_plan(env, "2026-09-16", "wave-current", 2)
    assert plan is not None
    assert plan.stamp_lines[2].startswith("tick-log: ")


def test_envelope_plan_tick_log_env_override_and_missing(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    other = tmp_path / "other.log"
    other.write_text("2026-10-04 22:00 EDT a\n2026-10-04 23:00 EDT b\n", encoding="utf-8")
    base = {"CLAUDE_SEAT_UNATTENDED": "1", "SEAT_SCRATCH": str(scratch)}
    plan = hc.envelope_close_plan({**base, "TICK_LOG": str(other)}, "2026-09-16", "w", 2)
    assert plan.stamp_lines[2] == f"tick-log: {other} (2026-10-04 22:00 EDT · 2026-10-04 23:00 EDT)"
    plan = hc.envelope_close_plan({**base, "TICK_LOG": str(tmp_path / "nope")}, "2026-09-16", "w", 2)
    assert plan.stamp_lines[2] == "tick-log: none"
