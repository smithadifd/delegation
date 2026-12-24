"""Tests for efficiency_line.py (EO91 / context-diet T11 — the close's one
efficiency line per wave).

The fixture is a scratch built in `tmp_path` with three merged rows and one
parked row, because the spawn rows carry absolute artifact paths:
  EO1  registry family google builds, openai reviews (1 round)
  EO2  in-seat agents under family anthropic build and review (3 rounds)
  EO3  family openai builds twice and reviews twice (2 rounds)
  EO9  a parked row: its gemini build is out of scope, as is one lane that
       names no row

Every token figure below is hand-computed from the retained weights (input 1,
cache write 1.25, cache read 0.1, output 5) so the expected line is a literal.
"""
from __future__ import annotations

import json
from pathlib import Path
import os
import sys

import pytest

import delivery
import efficiency_line as el

SKILL_DIR = Path(__file__).resolve().parents[1]
PARENT = "11111111-2222-3333-4444-555555555555"
CHILD_BUILD = "abuild0123456789ab"
CHILD_REVIEW = "areview123456789ab"

GEMINI = "google-antigravity/gemini-3.8-flash"
SOL = "openai-codex/gpt-5.6-sol"

EXPECTED_LINE = (
    "efficiency: merged rows=3"
    " | anthropic launches=2 rows=1 wtok=2.2k (2.2k/row) metered=2/2"
    " | google launches=1 rows=1 wtok=3.0k (3.0k/row) metered=1/1"
    " | openai launches=5 rows=2 wtok=11.6k (5.8k/row) metered=5/5"
    " | rounds-to-APPROVE by builder anthropic=3.0(n=1) google=1.0(n=1) openai=2.0(n=1)"
    " | orchestrator context=187432 peak=201000 turns=412"
    " | meters sol/5h 80.0->62.5"
    " | out-of-scope lanes=2"
)


def _record(model, family, status="untested"):
    return {
        "id": model, "family": family,
        "provider": model.split("/", 1)[0] if "/" in model else "anthropic",
        "billing": "quota",
        "data_use": {"decision": None, "source": "unscreened", "as_of": "2026-10-23"},
        "jobs": {"docs": {"status": status, "as_of": "2026-10-23", "card": None}},
        "cards": [],
    }


def _registry(path, records):
    path.write_text(json.dumps({"version": 1, "models": records}), encoding="utf-8")


@pytest.fixture(autouse=True)
def inventory(tmp_path, monkeypatch):
    config = tmp_path / "xdg" / "harness-core"
    config.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "isolated-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    # Exercise the real pool-policy guard against a pinned synthetic engine,
    # never the machine's installed adapter or configuration.
    sys.path.insert(0, str(SKILL_DIR.parents[1] / "scripts" / "tests"))
    from test_lane_engine_identity import EngineRepo
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    EngineRepo(tmp_path / "engine", config_home=config.parent)
    (config / "pool-defaults.json").write_text(json.dumps({
        "version": 1,
        "pools": [{"id": "fixture-quota", "tier": "primary", "billing": "quota", "windows": ["5h"]}],
        "models": [{"id": "fixture-model", "pool": "fixture-quota"}],
        "work_kinds": [
            {"id": kind["id"], "models": ["fixture-model"]}
            for kind in json.loads(
                (SKILL_DIR.parent / "_lib" / "pool-defaults.json").read_text(encoding="utf-8")
            )["work_kinds"]
        ],
    }), encoding="utf-8")
    _registry(config / "model-registry-defaults.json", [
        _record(GEMINI, "google"),
        _record(SOL, "openai", "failed"),
        _record("claude-sonnet-5-5", "anthropic"),
        _record("claude-opus-5-5", "anthropic"),
    ])
    return config


def _message(input_, output, cache_read=0, cache_write=0):
    return {
        "role": "assistant",
        "model": "served-model",
        "stopReason": "stop",
        "content": [{"type": "text", "text": "done"}],
        "usage": {
            "input": input_,
            "output": output,
            "cacheRead": cache_read,
            "cacheWrite": cache_write,
        },
    }


def _write_events(path: Path, message) -> None:
    """An OMP event stream whose per-message and non-terminal events repeat the
    usage: only the terminal `agent_end` counts."""
    events = [
        {"type": "session", "id": "fixture"},
        {"type": "agent_start"},
        {"type": "message_start", "message": {"role": "user", "content": []}},
        {"type": "message_end", "message": message},
        {"type": "agent_end", "isTerminal": False, "messages": [message, message]},
        {"type": "message_end", "message": message},
        {
            "type": "agent_end",
            "isTerminal": True,
            "messages": [{"role": "user", "content": []}, message],
        },
    ]
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")


def _omp_row(scratch: Path, prefix: str, row: str, round_: int, model: str, usage):
    artifact = scratch / "lanes" / f"{row}-{prefix}-r{round_}.json"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    if usage is not None:
        _write_events(artifact.with_suffix(".events.jsonl"), _message(*usage))
    return "\t".join(
        [
            "2026-10-21T10:00:00Z",
            f"{prefix}:{row} r{round_}",
            model,
            "kind=build(omp -p --thinking high)",
            str(artifact),
            "exit=0",
            "retry=0",
            f"parent={PARENT}",
        ]
    )


def _agent_row(label: str, model: str, kind: str, tool_id: str, child: str | None):
    fields = [
        "2026-10-21T10:00:00Z",
        label,
        model,
        kind,
        f"agent={tool_id}",
        f"parent={PARENT}",
    ]
    if child:
        fields.append(f"child={child}")
    return "\t".join(fields)


def _transcript(projects: Path, child: str, records: list[dict]) -> None:
    path = projects / "-slug" / PARENT / "subagents" / f"agent-{child}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _assistant(message_id, input_, output, cache_read=0, cache_write=0):
    return {
        "type": "assistant",
        "message": {
            "id": message_id,
            "usage": {
                "input_tokens": input_,
                "output_tokens": output,
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": cache_write,
            },
        },
    }


def _receipt(scratch: Path, pr: int, lane: str, round_: int, verdict: str) -> None:
    directory = scratch / "receipts" / f"pr-{pr}-{lane}-r{round_}"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "review-run.json").write_text(
        json.dumps({"pr": pr, "lane": lane, "verdict": verdict, "open_bugs": 0}),
        encoding="utf-8",
    )


@pytest.fixture
def three_rows(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    projects = tmp_path / "projects"
    rows = [
        _omp_row(scratch, "build", "EO1", 1, GEMINI, (1000, 200, 10000, 0)),
        _omp_row(scratch, "review-empirical", "EO1", 1, SOL, (2000, 100)),
        _agent_row(
            "agent:builder EO2 r1 build the widget",
            "claude-sonnet-5-5",
            "kind=agent-build",
            "toolu_1",
            CHILD_BUILD,
        ),
        _agent_row(
            "agent:code-reviewer EO2 r1 review the widget",
            "claude-opus-5-5",
            "kind=agent-review(code-reviewer)",
            "toolu_2",
            CHILD_REVIEW,
        ),
        _omp_row(scratch, "build", "EO3", 1, SOL, (3000, 300)),
        _omp_row(scratch, "build", "EO3", 2, SOL, (1000, 100)),
        _omp_row(scratch, "review-empirical", "EO3", 1, SOL, (1000, 100)),
        _omp_row(scratch, "review-empirical", "EO3", 2, SOL, (1000, 120)),
        _omp_row(scratch, "build", "EO9", 1, GEMINI, (500, 50)),
        _agent_row(
            "agent:Explore survey the repo",
            "claude-haiku-4-5-20251001",
            "kind=agent-review(Explore)",
            "toolu_3",
            None,
        ),
    ]
    (scratch / "spawns.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    # One message logged on two lines (a text block and a tool_use block): the
    # later line carries the larger output. Deduped by id it is 500 in, 100 out,
    # 5000 cache read, 400 cache write = 2000; summed it would be 2540.
    _transcript(
        projects,
        CHILD_BUILD,
        [_assistant("msg_a", 500, 40, 5000, 400), _assistant("msg_a", 500, 100, 5000, 400)],
    )
    _transcript(projects, CHILD_REVIEW, [_assistant("msg_b", 100, 20)])
    for pr, lane, round_, verdict in [
        (101, "claude-empirical", 1, "approved"),
        (101, "sol", 1, "approved"),
        (102, "claude-empirical", 1, "changes_requested"),
        (102, "claude-empirical", 2, "changes_requested"),
        (102, "claude-empirical", 3, "approved"),
        (102, "sol", 1, "approved"),
        (103, "claude-empirical", 1, "approved"),
        (103, "sol", 1, "changes_requested"),
        (103, "sol", 2, "approved"),
    ]:
        _receipt(scratch, pr, lane, round_, verdict)
    context = [
        "2026-10-21T09:00:00Z\tlaunch\tEO1\tturns=100\tcontext=90000\tpeak=90000\tbound=match\tsession=x",
        "2026-10-21T11:00:00Z\tlaunch\tEO3\tturns=412\tcontext=187432\tpeak=201000\tbound=match\tsession=x",
    ]
    (scratch / "context.tsv").write_text("\n".join(context) + "\n", encoding="utf-8")
    picks = [
        {"readings": {"sol": {"status": "ok", "windows": [{"label": "5h", "remaining_percent": 80.0}]}}},
        {"readings": {"sol": {"status": "ok", "windows": [{"label": "5h", "remaining_percent": 62.5}]}}},
    ]
    (scratch / "lane-picks.jsonl").write_text(
        "".join(json.dumps(p) + "\n" for p in picks), encoding="utf-8"
    )
    items = tmp_path / "items.json"
    items.write_text(
        json.dumps(
            {
                "items": [
                    {"item_id": "EO1", "outcome": "DONE", "pr_refs": ["#101"]},
                    {"item_id": "EO2", "outcome": "DONE", "pr_refs": ["owner/repo#102"]},
                    {
                        "item_id": "EO3",
                        "outcome": "DONE",
                        "pr_refs": ["https://github.com/o/r/pull/103"],
                    },
                    {"item_id": "EO9", "outcome": "PARKED", "pr_refs": []},
                ]
            }
        ),
        encoding="utf-8",
    )
    return scratch, items, projects


def _build(three_rows, **overrides):
    scratch, items, projects = three_rows
    kwargs = {"items_path": items, "claude_projects": projects}
    kwargs.update(overrides)
    return el.build_report(scratch, **kwargs)


# ---------------------------------------------------------------------------
# The line itself
# ---------------------------------------------------------------------------


def test_three_row_scratch_prints_the_per_family_line(three_rows):
    assert _build(three_rows).line == EXPECTED_LINE


def test_per_family_split_keeps_each_family_in_its_own_segment(three_rows):
    totals = _build(three_rows).totals
    assert list(totals) == ["anthropic", "google", "openai"]
    assert [totals[f].launches for f in totals] == [2, 1, 5]
    assert [len(totals[f].rows) for f in totals] == [1, 1, 2]
    assert [totals[f].tokens for f in totals] == [2200.0, 3000.0, 11600.0]


def test_only_merged_rows_are_counted_and_the_rest_is_reported_out_of_scope(three_rows):
    report = _build(three_rows)
    assert [row.row for row in report.rows] == ["EO1", "EO2", "EO3"]
    assert report.out_of_scope == 2
    assert "google launches=1" in report.line  # EO9's build is not here


def test_per_row_detail_names_builder_family_and_rounds(three_rows):
    detail = {row.row: row for row in _build(three_rows).rows}
    assert [(r.builder_family, r.rounds) for r in detail.values()] == [
        ("google", 1),
        ("anthropic", 3),
        ("openai", 2),
    ]
    assert detail["EO3"].families["openai"].launches == 4
    assert detail["EO3"].families["openai"].tokens == 9100.0


def test_written_receipt_leads_with_the_line_then_one_line_per_row(three_rows):
    text = el.render_text(_build(three_rows))
    lines = text.splitlines()
    assert lines[0] == EXPECTED_LINE
    assert lines[2] == "per row:"
    assert lines[3] == (
        "  EO1: builder=google rounds-to-APPROVE=1"
        " | google launches=1 wtok=3.0k metered=1/1"
        " | openai launches=1 wtok=2.5k metered=1/1"
    )
    assert len(lines) == 6


# ---------------------------------------------------------------------------
# Tokens: never zero, never estimated, never double counted
# ---------------------------------------------------------------------------


def test_omp_tokens_come_from_the_terminal_agent_end_only(tmp_path):
    path = tmp_path / "lane.events.jsonl"
    _write_events(path, _message(1000, 200, 10000, 0))
    assert el.omp_events_tokens(path) == 3000.0


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda text: text + "{not json\n", id="damaged-line"),
        pytest.param(
            lambda text: text.replace('"isTerminal": true', '"isTerminal": false'),
            id="no-terminal-agent-end",
        ),
        pytest.param(lambda text: text.replace('"output": 200', '"output": "many"'), id="bad-output"),
        pytest.param(lambda text: text.replace('"output": 200', '"other": 200'), id="missing-output"),
    ],
)
def test_an_unreadable_omp_stream_is_unmetered_not_zero(tmp_path, mutate):
    path = tmp_path / "lane.events.jsonl"
    _write_events(path, _message(1000, 200, 10000, 0))
    path.write_text(mutate(path.read_text(encoding="utf-8")), encoding="utf-8")
    assert el.omp_events_tokens(path) is None


def test_a_missing_events_file_is_unmetered_and_the_line_says_n_a(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    row = _omp_row(scratch, "build", "EO5", 1, GEMINI, None)
    (scratch / "spawns.tsv").write_text(row + "\n", encoding="utf-8")
    line = el.build_report(scratch, claude_projects=tmp_path / "none").line
    assert "google launches=1 rows=1 wtok=n/a metered=0/1" in line


def test_a_partly_metered_family_reports_the_sum_and_the_coverage(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    rows = [
        _omp_row(scratch, "build", "EO5", 1, GEMINI, (1000, 200, 10000, 0)),
        _omp_row(scratch, "review-empirical", "EO5", 1, GEMINI, None),
    ]
    (scratch / "spawns.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    line = el.build_report(scratch, claude_projects=tmp_path / "none").line
    assert "google launches=2 rows=1 wtok=3.0k (3.0k/row) metered=1/2" in line


def test_claude_agent_usage_dedupes_by_message_id(tmp_path):
    projects = tmp_path / "projects"
    _transcript(
        projects,
        CHILD_BUILD,
        [_assistant("msg_a", 500, 40, 5000, 400), _assistant("msg_a", 500, 100, 5000, 400)],
    )
    assert el.claude_agent_tokens(projects, PARENT, CHILD_BUILD) == 2000.0


def test_an_omp_lane_with_a_usage_less_assistant_message_is_unmetered_not_partial(tmp_path):
    path = tmp_path / "lane.events.jsonl"
    events = [
        {
            "type": "agent_end",
            "isTerminal": True,
            "messages": [
                _message(1000, 200, 10000, 0),
                {"role": "assistant", "content": [{"type": "text", "text": "no usage"}]},
            ],
        }
    ]
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    assert el.omp_events_tokens(path) is None


def test_a_claude_agent_with_a_usage_less_assistant_record_is_unmetered_not_partial(tmp_path):
    projects = tmp_path / "projects"
    _transcript(
        projects,
        CHILD_BUILD,
        [
            _assistant("msg_a", 500, 100, 5000, 400),
            {"type": "assistant", "message": {"id": "msg_b", "content": []}},
        ],
    )
    assert el.claude_agent_tokens(projects, PARENT, CHILD_BUILD) is None
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    row = _agent_row(
        "agent:builder EO2 r1 build the widget",
        "claude-sonnet-5-5",
        "kind=agent-build",
        "toolu_1",
        CHILD_BUILD,
    )
    (scratch / "spawns.tsv").write_text(row + "\n", encoding="utf-8")
    line = el.build_report(scratch, claude_projects=projects).line
    assert "anthropic launches=1 rows=1 wtok=n/a metered=0/1" in line


def test_claude_agent_with_no_child_transcript_is_unmetered(tmp_path):
    assert el.claude_agent_tokens(tmp_path, PARENT, CHILD_BUILD) is None
    assert el.claude_agent_tokens(tmp_path, "../x", CHILD_BUILD) is None


# ---------------------------------------------------------------------------
# Rounds-to-APPROVE
# ---------------------------------------------------------------------------


def test_rounds_is_the_latest_of_each_lanes_first_approval():
    receipts = {
        7: [
            ("claude-empirical", 1, "changes_requested"),
            ("claude-empirical", 2, "approved"),
            ("claude-empirical", 3, "approved"),
            ("sol", 1, "approved"),
        ]
    }
    assert el.rounds_to_approve([7], receipts) == 2


def test_a_lane_that_never_approved_leaves_the_row_unverified():
    receipts = {7: [("claude-empirical", 1, "approved"), ("sol", 1, "changes_requested")]}
    assert el.rounds_to_approve([7], receipts) is None
    assert el.rounds_to_approve([8], receipts) is None


def test_an_approval_on_one_pr_never_stands_in_for_the_same_lane_on_another():
    receipts = {
        7: [("sol", 1, "approved")],
        8: [("sol", 1, "changes_requested"), ("sol", 2, "changes_requested")],
    }
    assert el.rounds_to_approve([7, 8], receipts) is None
    assert el.rounds_to_approve([8, 7], receipts) is None


def test_a_pr_with_no_receipts_leaves_the_row_unverified():
    assert el.rounds_to_approve([7, 8], {7: [("sol", 1, "approved")]}) is None
    assert el.rounds_to_approve([], {7: [("sol", 1, "approved")]}) is None


def test_a_row_spanning_two_prs_is_approved_only_when_every_pr_lane_pair_approves():
    receipts = {
        7: [("sol", 1, "approved")],
        8: [("sol", 1, "changes_requested"), ("sol", 3, "approved")],
    }
    assert el.rounds_to_approve([7, 8], receipts) == 3


def test_a_two_pr_row_with_an_unapproved_pr_is_unverified_in_the_line(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text(
        _omp_row(scratch, "build", "EO5", 1, GEMINI, (1000, 200)) + "\n", encoding="utf-8"
    )
    _receipt(scratch, 7, "sol", 1, "approved")
    _receipt(scratch, 8, "sol", 1, "changes_requested")
    items = tmp_path / "items.json"
    items.write_text(
        json.dumps({"items": [{"item_id": "EO5", "outcome": "DONE", "pr_refs": ["#7", "#8"]}]}),
        encoding="utf-8",
    )
    report = el.build_report(scratch, items_path=items)
    assert [(r.builder_family, r.rounds) for r in report.rows] == [("google", None)]
    assert "rounds-to-APPROVE by builder n/a unverified=1" in report.line


def test_a_merged_row_with_no_receipts_counts_as_unverified(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "spawns.tsv").write_text(
        _omp_row(scratch, "build", "EO5", 1, GEMINI, (1000, 200)) + "\n", encoding="utf-8"
    )
    items = tmp_path / "items.json"
    items.write_text(
        json.dumps({"items": [{"item_id": "EO5", "outcome": "DONE", "pr_refs": ["#5"]}]}),
        encoding="utf-8",
    )
    line = el.build_report(scratch, items_path=items).line
    assert "rounds-to-APPROVE by builder n/a unverified=1" in line


def test_an_escalated_row_is_grouped_under_its_final_builder(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    rows = [
        _omp_row(scratch, "build", "EO7", 1, GEMINI, None),
        _omp_row(scratch, "build", "EO7", 2, SOL, None),
        _omp_row(scratch, "build", "EO7", 2, "claude-sonnet-5-5", None),
        _omp_row(scratch, "build", "EO7", 1, GEMINI, None),
    ]
    (scratch / "spawns.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    for lane in ("claude-empirical", "sol"):
        _receipt(scratch, 7, lane, 2, "approved")
    items = tmp_path / "items.json"
    items.write_text(
        json.dumps({"items": [{"item_id": "EO7", "outcome": "DONE", "pr_refs": ["#7"]}]}),
        encoding="utf-8",
    )
    report = el.build_report(scratch, items_path=items)
    assert [(r.builder_family, r.rounds) for r in report.rows] == [("anthropic", 2)]
    assert "rounds-to-APPROVE by builder anthropic=2.0(n=1)" in report.line


# ---------------------------------------------------------------------------
# Inputs that are absent or wrong
# ---------------------------------------------------------------------------


def test_without_an_item_list_every_row_seen_is_reported_and_flagged(three_rows):
    scratch, _items, projects = three_rows
    line = el.build_report(scratch, claude_projects=projects).line
    assert line.startswith("efficiency: rows seen (merged set not verified)=4 ")
    assert "rounds-to-APPROVE n/a (no item list)" in line
    assert line.endswith(" | out-of-scope lanes=1")  # only the lane that names no row


def test_absent_spawns_ledger_prints_n_a_not_zero(tmp_path):
    assert el.build_report(tmp_path).line == "efficiency: n/a (spawns.tsv absent)"


def test_absent_context_and_meters_print_n_a(three_rows):
    scratch, items, projects = three_rows
    (scratch / "context.tsv").unlink()
    (scratch / "lane-picks.jsonl").unlink()
    line = el.build_report(scratch, items_path=items, claude_projects=projects).line
    assert "orchestrator context n/a | meters n/a" in line


@pytest.mark.parametrize("final", [None, "unavailable", True], ids=["null", "text", "bool"])
def test_a_final_meter_sample_with_no_reading_prints_n_a_not_the_older_value(tmp_path, final):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    picks = [
        {"readings": {"sol": {"status": "ok", "windows": [{"label": "5h", "remaining_percent": 80.0}]}}},
        {"readings": {"sol": {"status": "ok", "windows": [{"label": "5h", "remaining_percent": 62.5}]}}},
        {"readings": {"sol": {"status": "stale", "windows": [{"label": "5h", "remaining_percent": final}]}}},
    ]
    (scratch / "lane-picks.jsonl").write_text(
        "".join(json.dumps(p) + "\n" for p in picks), encoding="utf-8"
    )
    assert el.read_meters(scratch) == {"sol/5h": (80.0, None)}
    (scratch / "spawns.tsv").write_text(
        _omp_row(scratch, "build", "EO5", 1, GEMINI, (1000, 200)) + "\n", encoding="utf-8"
    )
    line = el.build_report(scratch).line
    assert " | meters sol/5h 80.0->n/a" in line
    assert "62.5" not in line


def test_a_malformed_item_list_is_a_loud_error(tmp_path):
    bad = tmp_path / "items.json"
    bad.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        el.build_report(tmp_path, items_path=bad)
    with pytest.raises(ValueError):
        el.build_report(tmp_path, items_path=tmp_path / "missing.json")


@pytest.mark.parametrize("model", [
    "GPT-Misleading", "gpt", "provider/gpt-misleading", "gpt-misleading-extra",
    "claude-unregistered", "gemini-unregistered", "grok-unregistered", "",
])
def test_family_of_requires_exact_ids(model):
    assert el.family_of(model, {"gpt-misleading": "unrelated"}) == "other"


def test_family_of_uses_declared_family_not_spelling():
    assert el.family_of("gpt-misleading", {"gpt-misleading": "unrelated"}) == "unrelated"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_text_and_json(three_rows, capsys):
    scratch, items, projects = three_rows
    args = ["--scratch", str(scratch), "--items", str(items), "--claude-projects", str(projects)]
    assert el._main(args) == 0
    assert capsys.readouterr().out.splitlines()[0] == EXPECTED_LINE
    assert el._main(args + ["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["line"] == EXPECTED_LINE
    assert payload["families"]["openai"] == {
        "launches": 5,
        "rows": 2,
        "metered_lanes": 5,
        "weighted_tokens": 11600.0,
    }


def test_cli_refuses_a_bad_item_list_with_exit_2(tmp_path, capsys):
    bad = tmp_path / "items.json"
    bad.write_text("not json", encoding="utf-8")
    assert el._main(["--scratch", str(tmp_path), "--items", str(bad)]) == 2
    assert "efficiency_line:" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# The close prints it: delivery.close and the delivery CLI
# ---------------------------------------------------------------------------


def _close_kwargs(tmp_path, **extra):
    sot = tmp_path / "inputs" / "stage1.md"
    sot.parent.mkdir(parents=True, exist_ok=True)
    if not sot.exists():
        sot.write_text(
            "## Session #2\n\nclosed.\n\n"
            f"{delivery.STAGE2_REGION_START}\n"
            f"{delivery.STAGE2_PENDING_DELIVERY}\n"
            f"{delivery.STAGE2_REGION_END}\n",
            encoding="utf-8",
        )
    return dict(
        stage1_path=sot,
        report_dir=tmp_path / "logs",
        home=tmp_path / "home",
        wakeup_body="NEEDS-YOU: nothing outstanding this handoff\n",
        config={},
        date="2026-09-20",
        env={},
        **extra,
    )


def test_close_with_scratch_lands_the_efficiency_line_beside_the_stamp(
    three_rows, tmp_path, monkeypatch
):
    scratch, items, projects = three_rows
    monkeypatch.setattr(el.spawn_ledger, "CLAUDE_PROJECTS_DIR", projects)
    outcome = delivery.close(**_close_kwargs(tmp_path, scratch=scratch, items=items))
    assert outcome.efficiency_path == (
        outcome.ledger_path.parent / "2026-09-20-wave-current-session2-efficiency.md"
    )
    assert outcome.efficiency_line == EXPECTED_LINE
    assert outcome.efficiency_path.read_text(encoding="utf-8").splitlines()[0] == EXPECTED_LINE
    assert "efficiency" not in outcome.stamp_line
    assert delivery.ADAPTER_EFFICIENCY not in outcome.skipped


def test_close_without_scratch_prints_no_efficiency_line(tmp_path):
    outcome = delivery.close(**_close_kwargs(tmp_path))
    assert outcome.efficiency_path is None
    assert outcome.efficiency_line is None
    assert not list((tmp_path / "logs").glob("*-efficiency.md"))


def test_a_failed_efficiency_write_leaves_a_trace_and_never_gates_the_close(
    three_rows, tmp_path
):
    scratch, items, _projects = three_rows
    target = tmp_path / "logs" / "2026-09-20-wave-current-session2-efficiency.md"
    target.mkdir(parents=True)
    outcome = delivery.close(**_close_kwargs(tmp_path, scratch=scratch, items=items))
    assert outcome.ledger_path.is_file()
    assert outcome.efficiency_path is None
    assert outcome.efficiency_line is None
    assert "efficiency line skipped (" in outcome.stamp_line
    assert delivery.ADAPTER_EFFICIENCY in outcome.skipped


def test_delivery_cli_prints_the_efficiency_line_after_the_stamp_line(
    three_rows, tmp_path, monkeypatch, capsys
):
    scratch, items, projects = three_rows
    monkeypatch.setattr(el.spawn_ledger, "CLAUDE_PROJECTS_DIR", projects)
    kwargs = _close_kwargs(tmp_path)
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    code = delivery._main(
        [
            "--stage1", str(kwargs["stage1_path"]),
            "--report-dir", str(kwargs["report_dir"]),
            "--wakeup-body", kwargs["wakeup_body"],
            "--config", str(config),
            "--date", "2026-09-20",
            "--home", str(tmp_path / "home"),
            "--session", "2",
            "--scratch", str(scratch),
            "--items", str(items),
        ]
    )
    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3, (
        f"expected the stamp line, the efficiency line, then the waste line, got {lines!r}"
    )
    assert lines[0].startswith("delivery: ")
    assert lines[1] == EXPECTED_LINE
    assert lines[2].startswith("waste: ")


@pytest.mark.parametrize("empty_registry", [False, True])
def test_unknown_accounting_in_text_and_json(three_rows, inventory, capsys, empty_registry):
    scratch, items, projects = three_rows
    _registry(inventory / "model-registry-defaults.json",
              [] if empty_registry else [_record("unseen", "unused")])
    report = _build(three_rows)
    assert list(report.totals) == ["other"]
    assert report.as_dict()["families"] == {
        "other": {"launches": 8, "rows": 3, "metered_lanes": 8, "weighted_tokens": 16800.0}
    }
    assert [(r.builder_family, r.rounds) for r in report.rows] == [
        ("other", 1), ("other", 3), ("other", 2)
    ]
    assert "other launches=8 rows=3 wtok=16.8k (5.6k/row) metered=8/8" in report.line
    assert "rounds-to-APPROVE by builder other=2.0(n=3)" in report.line
    assert "builder=other" in el.render_text(report)
    assert el._main(["--scratch", str(scratch), "--items", str(items),
                     "--claude-projects", str(projects), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["families"] == report.as_dict()["families"]


def test_unknown_unmetered_lane_is_retained(tmp_path, inventory):
    (tmp_path / "spawns.tsv").write_text(
        _omp_row(tmp_path, "build", "EO5", 1, "", None) + "\n", encoding="utf-8"
    )
    assert "other launches=1 rows=1 wtok=n/a metered=0/1" in el.build_report(tmp_path).line


def test_observed_families_order_text_json_and_rounds(three_rows, inventory, capsys):
    scratch, items, projects = three_rows
    _registry(inventory / "model-registry-defaults.json", [
        _record(SOL, "xai"), _record("claude-opus-5-5", "new-family"),
        _record("claude-sonnet-5-5", "new-family"), _record(GEMINI, "alpha"),
        _record("unseen", "unused"),
    ])
    with (scratch / "spawns.tsv").open("a", encoding="utf-8") as stream:
        stream.write(_omp_row(scratch, "build", "EO3", 3, "unknown", (100, 20)) + "\n")
    report = _build(three_rows)
    expected = ["alpha", "new-family", "xai", "other"]
    assert list(report.totals) == expected
    assert list(report.rows[1].families) == ["new-family"]
    assert list(report.rows[2].families) == ["xai", "other"]
    assert list(report.as_dict()["families"]) == expected
    assert "rounds-to-APPROVE by builder alpha=1.0(n=1) new-family=3.0(n=1) other=2.0(n=1)" in report.line
    assert report.line.index("alpha launches=") < report.line.index("new-family launches=")
    assert report.line.index("xai launches=") < report.line.index("other launches=")
    assert "EO2: builder=new-family" in el.render_text(report)
    assert el._main(["--scratch", str(scratch), "--items", str(items),
                     "--claude-projects", str(projects), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert list(payload["families"]) == expected
    assert list(payload["rows"][2]["families"]) == ["xai", "other"]
    baseline = inventory / "model-registry-defaults.json"
    records = json.loads(baseline.read_text())["models"]
    _registry(baseline, list(reversed(records)))
    assert _build(three_rows).as_dict() == report.as_dict()


def test_baseline_and_whole_record_overlay(three_rows, inventory, monkeypatch):
    overlay = _record(SOL, "overlay-family")
    overlay["jobs"] = {}
    _registry(inventory / "model-registry.json", [overlay])
    original = el.model_registry.load_model_registry
    def load(**kwargs):
        registry = original(**kwargs)
        assert not registry.records_by_id[SOL].jobs
        return registry
    monkeypatch.setattr(el.model_registry, "load_model_registry", load)
    assert _build(three_rows).rows[2].builder_family == "overlay-family"


def test_optional_overlay_absent_uses_baseline(three_rows, inventory):
    assert not (inventory / "model-registry.json").exists()
    assert _build(three_rows).rows[0].builder_family == "google"


@pytest.mark.parametrize("state", [
    "missing", "unreadable", "invalid-json", "invalid-schema", "invalid-hidden",
    "invalid-overlay", "invalid-pool", "missing-pool", "missing-family",
    "empty-family", "non-string-family",
])
def test_cli_refuses_invalid_inventory(three_rows, inventory, capsys, state):
    baseline = inventory / "model-registry-defaults.json"
    diagnostic = "model-registry-defaults.json"
    if state in {"missing", "unreadable"}:
        baseline.rename(inventory / "saved-baseline.json")
        if state == "unreadable":
            baseline.mkdir()
    elif state in {"invalid-json", "invalid-schema", "invalid-hidden"}:
        baseline.write_text("{" if state == "invalid-json" else '{"version": 999}', encoding="utf-8")
        if state == "invalid-hidden":
            _registry(inventory / "model-registry.json", [_record(SOL, "valid-overlay")])
    elif state == "invalid-overlay":
        diagnostic = "model-registry.json"
        (inventory / diagnostic).write_text("{", encoding="utf-8")
    elif state in {"invalid-pool", "missing-pool"}:
        diagnostic = "pool"
        pool = inventory / "pool-defaults.json"
        if state == "invalid-pool":
            pool.write_text("{", encoding="utf-8")
        else:
            pool.rename(inventory / "saved-pool.json")
    else:
        record = _record(SOL, "valid")
        if state == "missing-family":
            del record["family"]
        else:
            record["family"] = "" if state == "empty-family" else 42
        _registry(baseline, [record])
        diagnostic = "family"
    assert el._main(["--scratch", str(three_rows[0]), "--json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "efficiency_family_registry_invalid" in captured.err
    assert diagnostic in captured.err


@pytest.mark.parametrize("family", [
    "Upper", " leading", "trailing ", "two words", "under_score", "slash/name",
    "pipe|name", "equals=name", "carriage\rreturn", "new\nline", "éclair",
])
def test_cli_refuses_unsafe_family_tokens(three_rows, inventory, capsys, family):
    _registry(inventory / "model-registry-defaults.json", [_record(SOL, family)])
    assert el._main(["--scratch", str(three_rows[0])]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "efficiency_family_token_invalid" in captured.err


def test_inventory_is_fresh_per_report_and_loaded_once_per_report(three_rows, inventory, monkeypatch):
    original = el.model_registry.load_model_registry
    calls = []
    def load(**kwargs):
        registry = original(**kwargs)
        calls.append(kwargs)
        # A concurrent replacement is visible only to the next report.
        _registry(inventory / "model-registry.json", [_record(SOL, "replacement")])
        return registry
    monkeypatch.setattr(el.model_registry, "load_model_registry", load)
    first = _build(three_rows)
    second = _build(three_rows)
    assert len(calls) == 2
    assert first.totals["openai"].launches == 5
    assert second.totals["replacement"].launches == 5
    assert "replacement" not in first.totals
    assert "openai" not in second.totals


@pytest.mark.parametrize("ledger", [None, "", "malformed\n"])
def test_no_accepted_lanes_need_no_inventory(tmp_path, inventory, monkeypatch, ledger):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "no-config"))
    if ledger is not None:
        (tmp_path / "spawns.tsv").write_text(ledger, encoding="utf-8")
    report = el.build_report(tmp_path)
    assert report.totals == {}
    assert report.spawns_present == (ledger is not None)
    assert report.line == (
        "efficiency: n/a (spawns.tsv absent)" if ledger is None else
        "efficiency: rows seen (merged set not verified)=0 | rounds-to-APPROVE n/a (no item list)"
        " | orchestrator context n/a | meters n/a"
        + (" | out-of-scope lanes=1" if ledger else "")
    )


def test_registry_failure_never_gates_close(three_rows, tmp_path, inventory):
    (inventory / "model-registry-defaults.json").write_text("{", encoding="utf-8")
    scratch, items, _ = three_rows
    outcome = delivery.close(**_close_kwargs(tmp_path, scratch=scratch, items=items))
    assert outcome.ledger_path.is_file()
    assert outcome.efficiency_path is None
    assert outcome.efficiency_line is None
    assert "efficiency line skipped (EfficiencyFamilyRegistryError)" in outcome.stamp_line
    assert delivery.ADAPTER_EFFICIENCY in outcome.skipped
    assert not list(outcome.ledger_path.parent.glob("*-efficiency.md"))


def test_the_close_chapters_name_the_efficiency_line_and_its_items_input():
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    chapter = (SKILL_DIR / "references" / "25-step-06-write-back.md").read_text(encoding="utf-8")
    assert "efficiency_line.py" in skill
    assert "efficiency" in chapter and "--items" in chapter
