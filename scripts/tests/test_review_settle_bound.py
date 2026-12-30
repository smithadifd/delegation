"""Sibling archives use the parsed terminal answer, never a line from tool output."""

import hashlib
import json
import shutil
import subprocess
import sys

import pytest

import test_review_run as rig


LIMIT = 16777216
FIXED = f"Settle: fixed — {rig.SL_COMMAND}; red 1 green 0"
CLAIM = f"{rig.sp_id(rig.SP_C)}=lane:claude-empirical,{rig.SS_TEST_SUFFIX}"


def only_test_changed(root, big):
    repo = root / "repo"
    repo.mkdir()
    rig.git(repo, "init", "-q")
    (repo / "lib").mkdir()
    (repo / "lib/p.py").write_text("\n" * 11 + "value = 1\n")
    raised = rig.commit_all(repo, "raised")
    (repo / "tests").mkdir()
    (repo / "tests/test_p.py").write_text("from lib.p import value\n\ndef test_p():\n    assert value == 1\n")
    return repo, raised, rig.commit_all(repo, "add regression test")


def install_scanner(fx):
    scanner = "skills/_lib/ledger/credscan.py"
    target = fx.toolkit.parent / scanner
    target.parent.mkdir(parents=True)
    shutil.copyfile(rig.ROOT / scanner, target)


@pytest.fixture
def turns(tmp_path):
    fx = rig.sl_setup(tmp_path, rig.sl_only("claude-empirical"), repository=only_test_changed)
    install_scanner(fx)
    fx.answers = tmp_path / "answers.json"
    return fx


def test_long_sibling_publishes_one_test_fix_with_trailing_commentary(turns, tmp_path):
    result = rig.sq_run(turns, CLAIM, answers=(None, f"Evidence:\n{FIXED}\nMore detail follows.\n"),
                        env={"SETTLE_STUB_SIZE": f"sol={LIMIT + 1}"})
    assert result.returncode == 0, result.stderr.splitlines()[-1]
    assert rig.sl_launched(turns) == ["claude", "lane-launch.sh"]
    sibling = rig.sl_sibling(turns, "pr-7-claude-empirical-r2")
    second = sibling["fixed_by_delta"][0]["settle"]["lane_probe"]["second"]
    assert (second["lane"], second["fix_at"]) == ("sol", rig.SS_TEST_SUFFIX)
    archived = (turns.store / second["output_path"]).read_bytes()
    assert archived == FIXED.encode(), "archive did not preserve the parsed line"
    assert second["output_sha256"] == hashlib.sha256(archived).hexdigest()
    gate = rig.sl_merge(tmp_path, turns)
    assert gate.returncode == 0, gate.stdout + gate.stderr
    before = rig.pp_digests(turns.store)
    rig.pp_refused(rig.sl_settle(turns, CLAIM), "review_settle_exists", turns.store, before)


def test_sibling_at_limit_keeps_raw_log(turns):
    result = rig.sl_settle(turns, CLAIM, env={"SETTLE_STUB_SIZE": f"sol={LIMIT}"})
    assert result.returncode == 0, result.stderr
    archive = turns.store / rig.sl_second_path("pr-7-claude-empirical-r2", rig.SP_C)
    assert archive.stat().st_size == LIMIT, "exactly fitting log was shortened"


def test_discarded_tool_output_still_refuses_credentials(turns):
    before = rig.pp_digests(turns.store)
    result = rig.sl_settle(turns, CLAIM, env={"SETTLE_STUB_SIZE": f"sol={LIMIT + 1}",
                                             "SETTLE_STUB_EXTRA": f"sol={rig.PP_SHAPE}"})
    rig.pp_refused(result, "review_settle_output_credential_shape", turns.store, before)
    rig.pp_published(rig.sl_settle(turns, CLAIM), turns, "pr-7-claude-empirical-r2")


def test_raising_open_leaves_unpublished_oversized_sibling_unjudged(tmp_path):
    fx = rig.sl_setup(tmp_path, rig.sl_only("sol"))
    install_scanner(fx)
    result = rig.sl_settle(
        fx, f"{rig.sp_id(rig.SP_A)}=lane:sol", answer="claude-empirical=fixed,sol=open",
        env={"SETTLE_STUB_SIZE": f"claude-empirical={LIMIT + 1}",
             "SETTLE_STUB_EXTRA": f"claude-empirical={rig.PP_SHAPE}"},
    )
    assert result.returncode == 2, result.stderr
    assert result.stderr.splitlines()[-1].startswith("review_settle_lane_open: "), result.stderr
    assert rig.sl_launched(fx) == ["claude", "lane-launch.sh"]
    name = "pr-7-sol-r2"
    opened, = rig.sl_sibling(fx, name)["settle_open"]
    assert (opened["lane"], opened["answer"]) == ("sol", "open")
    assert not (fx.store / rig.sl_second_path(name, rig.SP_A)).exists()


def test_briefs_give_byte_limit_and_request_short_answer(tmp_path):
    runner = rig.sp_namespace()
    probe = runner["settle_turn_brief"](rig.SP_C, rig.ST_RAISED, rig.ST_HEAD, "", pr=rig.SP_PR,
                                         worktree=tmp_path, probe_dir=tmp_path, mutation_copy=tmp_path,
                                         claude_lane=False, fix_at=rig.SS_TEST_SUFFIX)
    quote = runner["settle_quote_brief"](rig.SQ_ENTRY, rig.ST_RAISED, rig.ST_HEAD, "", [])
    for brief in (probe, quote):
        assert f"{LIMIT} bytes" in brief and "short" in brief, "missing short-answer byte limit"


def test_oversized_quote_refuses_before_publication_and_allows_retry(tmp_path):
    fx = rig.sq_setup(tmp_path, lane="claude-empirical")
    before = rig.pp_digests(fx.store)
    result = rig.sq_run(fx, answers=(rig.SQ_FIXED, "Settle: fixed — " + "é" * (LIMIT // 2)))
    line = rig.pp_refused(result, "review_settle_output_oversize", fx.store, before)
    assert f"{LIMIT} bytes" in line and "shorter" in line, "missing byte limit or remedy"
    rig.pp_published(rig.sq_run(fx), fx, fx.source)


def test_verdict_alone_too_large_is_not_cut(turns, tmp_path):
    before = rig.pp_digests(turns.store)
    result = rig.sq_run(turns, CLAIM, answers=(None, "Settle: open — " + "é" * (LIMIT // 2)),
                        env={"PATH": rig.pp_bare_path(tmp_path, turns)})
    line = rig.pp_refused(result, "review_settle_output_oversize", turns.store, before)
    assert f"{LIMIT} bytes" in line and "shorter" in line, "missing byte limit or remedy"


def test_missing_scanner_cannot_drop_evidence(turns):
    (turns.toolkit.parent / "skills/_lib/ledger/credscan.py").rename(turns.scratch / "missing.py")
    before = rig.pp_digests(turns.store)
    result = rig.sl_settle(turns, CLAIM, env={"SETTLE_STUB_SIZE": f"sol={LIMIT + 1}"})
    rig.pp_refused(result, "review_settle_output_unjudged", turns.store, before)


def test_writer_can_still_refuse_a_shorter_archive(turns):
    rig.grant_rig.edit_plugin(turns, "schema.py", f"DOC_PATH_LIMIT = {LIMIT}\n", "DOC_PATH_LIMIT = 20000\n")
    before = rig.pp_digests(turns.store)
    result = rig.sq_run(turns, CLAIM, answers=(None, "Settle: open — " + "x" * 20000),
                        env={"SETTLE_STUB_SIZE": f"sol={LIMIT + 1}"})
    line = rig.pp_refused(result, "review_settle_output_oversize", turns.store, before)
    assert "lane sol" in line and "shorter" in line, "missing lane or remedy for the writer limit"


# The Sol stub's stream, with progress events of the shape a long bash call
# gives: each repeats the whole trace so far. The last tool result holds a trace too.
TRACE_STREAM = r"""
trace = {"v": 1, "seq": 0, "status": 0, "rootVpid": 1, "t_ns": 5, "script": "run é \\\" }",
         "units": [{"id": n, "text": "u" * 400} for n in range(UNITS)], "history": []}
lines[1:1] = [
    {"type": "tool_execution_update", "toolCallId": "c1", "toolName": "bash",
     "args": {"command": command, "timeout": 60, "pty": False},
     "partialResult": {"content": [{"type": "text", "text": f"é step {seq}" + CONTENT}],
                       "details": {"trace": {**trace, "seq": seq, "script": trace["script"] + SCRIPT},
                                   "access": "workspace"}}}
    for seq in range(EVENTS)
]
lines[-2] = {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash", "isError": False,
             "result": {"content": [{"type": "text", "text": tool}],
                        "details": {"trace": {"script": "é", "units": ["r" * RESULT]}}}}
"""


def traced(fx, *, events=3, units=5, content="", script="", result=200):
    """Make the Sol stub write TRACE_STREAM's events."""
    stub = fx.toolkit / "lane-launch.sh"
    source = stub.read_text(encoding="utf-8")
    anchor = 'events_path = Path(stem + ".events.jsonl")\n'
    assert source.count(anchor) == 1
    names = f"EVENTS, UNITS, RESULT, CONTENT, SCRIPT = {(events, units, result, content, script)!r}\n"
    stub.write_text(source.replace(anchor, names + TRACE_STREAM + anchor), encoding="utf-8")
    return fx


def marker(count):
    return b'"[review settle dropped %d bytes of repeated trace]"' % count


def without_traces(raw):
    """The stream less each progress event's trace, by the writer's own spelling of it."""
    lines, count, size = [], 0, 0
    for line in raw.splitlines(keepends=True):
        event = json.loads(line)
        if event["type"] == "tool_execution_update":
            trace = json.dumps(event["partialResult"]["details"]["trace"], ensure_ascii=False).encode()
            assert line.count(trace) == 1
            line = line.replace(trace, marker(len(trace)))
            count, size = count + 1, size + len(trace)
        lines.append(line)
    return b"".join(lines), count, size


def sol_events(fx):
    path, = fx.scratch.glob("*-sol-settle-*.events.jsonl")
    return path.read_bytes()


def test_repeated_trace_over_the_limit_settles_with_every_other_byte_kept(tmp_path):
    fx = traced(rig.sl_setup(tmp_path, rig.sl_only("sol")), events=45, units=3860)
    result = rig.sl_settle(fx, f"{rig.sp_id(rig.SP_A)}=lane:sol")
    raw = sol_events(fx)
    assert 73_000_000 < len(raw) < 76_000_000
    assert result.returncode == 0, result.stderr.splitlines()[-1]
    name = "pr-7-sol-r2"
    archived = (fx.store / rig.sl_output_path(name, rig.SP_A)).read_bytes()
    expected, count, size = without_traces(raw)
    same = archived == expected
    assert same, "a byte outside a progress event's trace changed"
    record = rig.sl_sibling(fx, name)["fixed_by_delta"][0]["settle"]["lane_probe"]
    assert record["output_sha256"] == hashlib.sha256(archived).hexdigest()
    assert count == 45
    assert f"trace_events_dropped={count} trace_bytes_dropped={size} " in result.stdout, "drop not reported"
    gate = rig.sl_merge(tmp_path, fx)
    assert gate.returncode == 0, gate.stdout + gate.stderr


@pytest.mark.parametrize("big", [
    pytest.param({"content": "x" * 6000000}, id="progress-content"),
    pytest.param({"result": LIMIT}, id="tool-result-trace"),
])
def test_stream_too_large_outside_the_repeated_trace_is_refused(tmp_path, big):
    fx = traced(rig.sl_setup(tmp_path), **big)
    before = rig.pp_digests(fx.store)
    result = rig.sl_settle(fx, f"{rig.sp_id(rig.SP_H)}=lane:sol")
    line = rig.pp_refused(result, "review_settle_output_oversize", fx.store, before)
    assert f"{LIMIT} bytes" in line


@pytest.mark.parametrize(("big", "whole"), [
    pytest.param({"events": 6, "units": 9000}, True, id="repeated-trace"),
    pytest.param({"content": "x" * 6000000}, False, id="progress-content"),
    pytest.param({"result": LIMIT}, False, id="tool-result-trace"),
])
def test_sibling_log_is_cut_only_when_its_other_bytes_are_too_large(turns, big, whole):
    traced(turns, **big)
    result = rig.sl_settle(turns, CLAIM)
    assert result.returncode == 0, result.stderr.splitlines()[-1]
    archived = (turns.store / rig.sl_second_path("pr-7-claude-empirical-r2", rig.SP_C)).read_bytes()
    raw = sol_events(turns)
    assert len(raw) > LIMIT
    kept = archived == (without_traces(raw)[0] if whole else FIXED.encode())
    assert kept, "archive is not the log less its repeated traces" if whole else "log over the limit was not cut"


@pytest.mark.parametrize("oversize", [False, True], ids=["archived-whole", "cut-to-verdict-line"])
def test_credential_beside_a_dropped_trace_is_still_refused(turns, oversize):
    traced(turns, content=f" {rig.PP_SHAPE} ", result=LIMIT if oversize else 200)
    before = rig.pp_digests(turns.store)
    result = rig.sl_settle(turns, CLAIM)
    rig.pp_refused(result, "review_settle_output_credential_shape", turns.store, before)


def test_credential_only_in_a_dropped_trace_is_not_stored(turns):
    traced(turns, script=f" {rig.PP_SHAPE} ")
    result = rig.sl_settle(turns, CLAIM)
    assert result.returncode == 0, result.stderr.splitlines()[-1]
    present = rig.PP_SHAPE.encode() in sol_events(turns)
    assert present, "the fixture lost its credential shape"
    stored = [path for path in turns.store.rglob("*") if path.is_file() and rig.PP_SHAPE.encode() in path.read_bytes()]
    assert not stored


TRACE = '{"units": ["' + "x" * 100 + '", {"trace": "é"}], "n": [1, 2.50, null]}'
UPDATE = '{"type": "tool_execution_update", "partialResult": {"details": {"trace": %s, "access": "é"}}}'


@pytest.mark.parametrize("line", [
    pytest.param(UPDATE, id="plain"),
    pytest.param(' { "partialResult" :\t{"details":{ "a":"}\\"" ,"trace" : %s } , "x":[] },"type":"tool_execution_update"} \r',
                 id="spacing-and-order"),
    pytest.param(UPDATE.replace('"trace"', '"tr\\u0061ce"'), id="escaped-key"),
])
def test_only_the_trace_value_is_replaced(line):
    drop = rig.sp_namespace()["settle_drop_trace"]
    size = len(TRACE.encode())
    raw = ("{}\n" + line % TRACE + "\n").encode()
    want = b"{}\n" + line.encode().replace(b"%s", marker(size)) + b"\n"
    assert drop(raw) == (want, 1, size)


@pytest.mark.parametrize("line", [
    pytest.param(UPDATE.replace("_update", "_end"), id="other-type"),
    pytest.param(UPDATE.replace('"type"', '"kind"'), id="no-type"),
    pytest.param('{"type": "tool_execution_update", "partialResult": {"trace": %s}}', id="trace-above-details"),
    pytest.param('{"type": "tool_execution_update", "partialResult": {"details": {"in": {"trace": %s}}}}', id="trace-below-details"),
    pytest.param('{"type": "tool_execution_update", "partialResult": {"details": [{"trace": %s}]}}', id="details-a-list"),
    pytest.param('{"type": "tool_execution_update", "result": {"details": {"trace": %s}}}', id="other-parent"),
    pytest.param(UPDATE.replace('{"trace"', '{"trace": "é", "trace"'), id="repeated-trace-key"),
    pytest.param('{"type": "tool_execution_end", ' + UPDATE[1:], id="repeated-type-key"),
    pytest.param("[" + UPDATE + "]", id="not-an-object"),
    pytest.param(UPDATE[:-1], id="cut-short"),
    pytest.param(UPDATE + "x", id="trailing-text"),
    pytest.param("[" * 200000 + UPDATE, id="too-deep"),
])
def test_any_other_line_is_kept_whole(line):
    raw = (line % TRACE).encode()
    kept = rig.sp_namespace()["settle_drop_trace"](raw)
    unchanged = kept == (raw, 0, 0)
    assert unchanged, "a line outside the grammar changed"


def test_undecodable_line_and_short_trace_are_kept():
    drop = rig.sp_namespace()["settle_drop_trace"]
    undecodable = (UPDATE % TRACE).encode().replace("é".encode(), b"\xff")
    short = (UPDATE % '"small"').encode()
    assert drop(undecodable) == (undecodable, 0, 0)
    assert drop(short) == (short, 0, 0)


# One Sol turn the provider refuses beside other claims' turns. H is a harden on Sol's
# receipt, A a block there; C (a block) and CH (a harden) are on Claude's. A harden's
# claim runs one Claude turn here, a block's a Claude turn and then a Sol turn, so
# "sol=1" fails block claims' Sol turns alone.
SOL, CLAUDE = "pr-7-sol-r2", "pr-7-claude-empirical-r2"
A, H = f"{rig.sp_id(rig.SP_A)}=lane:sol", f"{rig.sp_id(rig.SP_H)}=lane:claude-empirical"
C, CH = f"{rig.sp_id(rig.SP_C)}=lane:claude-empirical", f"{rig.sp_id(rig.SL_CH)}=lane:claude-empirical"
HELD = "held until its lane's next round: its receipt has a settled sibling now"
FREE = "and can be settled again: its receipt got no sibling"


def refused_env(*middle, error=rig.CYBER_POLICY_ERROR, **extra):
    """Every Sol turn exits 1, its events ending on the provider's refusal."""
    stream = rig.sol_stream(*middle, final=rig.sol_message("error", error))
    return {"SETTLE_STUB_EXIT": "sol=1", "SETTLE_STUB_SOL_EVENTS": json.dumps(stream), **extra}


def said(result):
    """The stderr lines, less each Sol launch's own lines."""
    return [line for line in result.stderr.splitlines() if not line.startswith(rig.SL_LAUNCH_LINES)]


def policy_line(entry, tail):
    ident = rig.sp_id(entry)
    return (f"review_settle_lane_policy: {ident} lane sol: the provider refused the settle turn "
            f"(code=cyber_policy); a settle turn has no Codex fallback; claim {ident} stays carried, {tail}")


@pytest.mark.parametrize("claims", [(CH, C), (C, CH)], ids=["refused-last", "refused-first"])
def test_a_refused_turn_leaves_its_claim_carried_and_the_answered_claim_published(tmp_path, claims):
    """C's Claude turn answered fixed and its Sol turn was refused: C does not move, has no
    settle_open entry and keeps the merge gate shut, while CH, on the same receipt, moves."""
    fx = rig.sl_setup(tmp_path, rig.sl_claude_harden)
    result = rig.sl_settle(fx, *claims, env=refused_env())
    assert result.returncode == 0, result.stderr
    assert sorted(rig.sl_launched(fx)) == ["claude", "claude", "lane-launch.sh"]
    sibling = rig.sl_sibling(fx, CLAUDE)
    assert [entry["settle"]["prior"] for entry in sibling["resolved_carried"]] == [rig.sp_id(rig.SL_CH)]
    assert sibling["blocks_carried"] == [rig.st_carried(rig.SP_C)], "the refused claim's block moved"
    assert (sibling["fixed_by_delta"], sibling["open_bugs"], "settle_open" in sibling) == ([], 1, False)
    assert said(result) == ["review-settle: turns=3", policy_line(rig.SP_C, HELD)]
    assert rig.sp_settlements(fx.store) == dict([rig.sp_paths(fx.store, CLAUDE, f"{CLAUDE}-settled")])
    names = sorted(path.name for path in (fx.store / f"{CLAUDE}-settled").iterdir())
    assert names == sorted(["review-run.json", rig.sl_output_path(CLAUDE, rig.SL_CH).split("/")[1]])
    gate = rig.sl_merge(tmp_path, fx)
    assert gate.returncode != 0 and "open_bug_without_waiver" in gate.stdout + gate.stderr, gate.stdout


def test_a_receipt_whose_every_named_claim_was_refused_gets_no_sibling_and_settles_later(tmp_path):
    fx = rig.sl_setup(tmp_path, rig.sl_claude_harden)
    source = (fx.store / SOL / "review-run.json").read_bytes()
    result = rig.sl_settle(fx, A, CH, env=refused_env())
    assert result.returncode == 0, result.stderr
    rig.pp_published(result, fx, CLAUDE)
    assert not (fx.store / f"{SOL}-settled").exists(), "a receipt with only refused claims got a sibling"
    assert SOL + "-settled" not in (fx.store / "review-run.index").read_text(encoding="utf-8")
    assert (fx.store / SOL / "review-run.json").read_bytes() == source
    assert said(result)[-1] == policy_line(rig.SP_A, FREE)
    rig.pp_published(rig.sl_settle(fx, A), fx, SOL)
    assert [entry["settle"]["prior"] for entry in rig.sl_sibling(fx, SOL)["fixed_by_delta"]] == [rig.sp_id(rig.SP_A)]


def test_a_call_whose_every_claim_was_refused_publishes_nothing_and_names_each(tmp_path):
    """No ledger is on PATH and LEDGER_DB is set: with nothing to publish, the writer's
    check is not asked, so the exit names the refused claim and not that check."""
    fx = rig.sl_setup(tmp_path, rig.sl_claude_harden)
    before = rig.pp_digests(fx.store)
    env = refused_env(PATH=rig.pp_bare_path(tmp_path, fx), LEDGER_DB=str(tmp_path / "absent.db"))
    result = rig.sl_settle(fx, A, C, env=env)
    assert (result.returncode, result.stdout) == (2, ""), result.stderr
    assert said(result) == [
        "review-settle: turns=4", policy_line(rig.SP_C, FREE), policy_line(rig.SP_A, FREE),
    ]
    assert rig.pp_digests(fx.store) == before


def test_an_unpublished_answer_of_a_refused_claim_is_not_judged(tmp_path):
    """A's Claude output is over the archive limit and holds a credential shape, but A's Sol
    turn was refused: no sibling names that output, so it does not stop H's settlement."""
    fx = rig.sl_setup(tmp_path, rig.sl_claude_harden)
    install_scanner(fx)
    result = rig.sl_settle(fx, A, H, env=refused_env(
        SETTLE_STUB_SIZE=f"claude-empirical={LIMIT + 1},claude-empirical=0",
        SETTLE_STUB_EXTRA=f"claude-empirical={rig.PP_SHAPE},claude-empirical="))
    assert result.returncode == 0, said(result)[-1]
    resolved = rig.sl_sibling(fx, SOL)["resolved_carried"]
    assert [entry["settle"]["prior"] for entry in resolved] == [rig.sp_id(rig.SP_H)]


@pytest.mark.parametrize("claims", [(CH, C), (C, CH)], ids=["blind-last", "blind-first"])
def test_a_refused_turn_that_read_a_receipt_refuses_the_whole_call(tmp_path, claims):
    """The events carry both the provider's refusal and a tool call naming the store."""
    fx = rig.sl_setup(tmp_path, rig.sl_claude_harden)
    before = rig.pp_digests(fx.store)
    path = fx.store / SOL / "review-run.json"
    read = {"type": "tool_execution_start", "toolName": "bash", "args": {"command": f"cat {path}"}}
    result = rig.sl_settle(fx, *claims, env=refused_env(read))
    line = rig.pp_refused(result, "review_settle_blind_violated", fx.store, before)
    assert line == f"review_settle_blind_violated: sol read {path}"


@pytest.mark.parametrize(("env", "name"), [
    pytest.param(refused_env(error="The server failed. (code=server_error)"), "review_settle_lane_failed",
                 id="other-code"),
    pytest.param(refused_env(SETTLE_STUB_READ="sol=unreadable"), "review_settle_lane_failed",
                 id="unreadable-events"),
    pytest.param(refused_env(SETTLE_STUB_EXIT="claude-empirical=0,claude-empirical=3,sol=1"),
                 "review_settle_lane_failed", id="a-later-turn-fails"),
    pytest.param(refused_env(SETTLE_STUB_ANSWER="claude-empirical=fixed,claude-empirical=red-zero"),
                 "review_settle_lane_answer_invalid", id="a-later-answer-is-invalid"),
    pytest.param(refused_env(SETTLE_STUB_SERVED="claude-empirical=claude-sonnet-5-5-20261001,claude-empirical=unknown"),
                 "review_settle_lane_model_mismatch", id="a-later-turn-is-another-model"),
])
def test_any_other_turn_refusal_beside_a_refused_turn_publishes_nothing(tmp_path, env, name):
    fx = rig.sl_setup(tmp_path, rig.sl_claude_harden)
    before = rig.pp_digests(fx.store)
    rig.pp_refused(rig.sl_settle(fx, C, CH, env=env), name, fx.store, before)


def test_a_refused_turn_that_moved_the_checkout_refuses_the_whole_call(tmp_path):
    """The refused turn's own check catches it, before the next claim's turn starts."""
    fx = rig.sl_setup(tmp_path, rig.sl_claude_harden)
    before = rig.pp_digests(fx.store)
    result = rig.sl_settle(fx, C, CH, env=refused_env(
        SETTLE_STUB_REPO=str(fx.repo), SETTLE_STUB_DETACH=f"sol={fx.raised}"))
    rig.pp_refused(result, "review_settle_head_moved", fx.store, before)
    assert rig.sl_launched(fx) == ["claude", "lane-launch.sh"], "another turn ran on the moved checkout"


def test_a_quoted_claims_refused_turn_refuses_the_whole_call(tmp_path):
    """The harden beside it answered fixed, and is still not published."""
    harden = dict(rig.SP_H, file="checks.yml", line=3)

    def edit(docs):
        docs["pr-7-sol-r1"]["findings"].append(harden)
        docs[SOL]["hardened_carried"].append(rig.st_carried(harden))

    fx = rig.sq_setup(tmp_path, edit=edit)
    claims = (f"{rig.sp_id(harden)}=lane:claude-empirical", rig.sp_id(rig.SQ_ENTRY))
    before = rig.pp_digests(fx.store)
    result = rig.sq_run(fx, *claims, answers=(None, rig.SQ_FIXED), env=refused_env())
    line = rig.pp_refused(result, "review_settle_lane_policy", fx.store, before)
    assert line.endswith("a settle turn has no Codex fallback"), "the call did not stop at the refused turn: " + line
    assert rig.sl_launched(fx) == ["claude", "claude", "lane-launch.sh"]
    # The stub picks each answer by its launch number, so the control starts a fresh log.
    fx.log.unlink()
    rig.pp_published(rig.sq_run(fx, *claims, answers=(None, rig.SQ_FIXED)), fx, SOL)


def test_the_turn_count_is_printed_before_the_first_turn(tmp_path):
    """The first turn fails, so a count printed after any turn would not be there; it is the
    sum of both claims' turns, two for the block and one for the harden."""
    fx = rig.sl_setup(tmp_path, rig.sl_claude_harden)
    result = rig.sl_settle(fx, C, CH, env={"SETTLE_STUB_EXIT": "3"})
    assert rig.sl_launched(fx) == ["claude"]
    lines = result.stderr.splitlines()
    assert lines[0] == "review-settle: turns=3", result.stderr
    assert [line.partition(":")[0] for line in lines[1:]] == ["review_settle_lane_failed"]


# The runner reads one stream per launch attempt, which lane_process.py keeps by the
# kernel's own no-replace rename. A system without that rename must refuse, never copy,
# link or replace. This file runs on Linux; test_review_run_loop.py runs the same cases
# on macOS. The driver runs the real commands and changes only that one library call.
RENAME_DRIVER = r"""
import ctypes, errno, runpy, sys, types
script, fault, rival, *argv = sys.argv[1:]
main = runpy.run_path(script)["main"]


def plant():
    if rival:
        with open(rival, "x") as handle:
            handle.write("rival")


class Library:
    def __init__(self):
        self.real = ctypes.CDLL(None, use_errno=True)

    def __getattr__(self, name):
        if name not in ("renameatx_np", "renameat2"):
            return getattr(self.real, name)
        if fault == "missing":
            plant()
            raise AttributeError(name)

        def refused(*args):
            plant()
            ctypes.set_errno(errno.ENOTSUP)
            return -1
        return refused


def load(name, *args, **kwargs):
    return Library() if name is None and fault != "none" else ctypes.CDLL(name, *args, **kwargs)


patched = types.ModuleType("ctypes")
patched.__dict__.update({**vars(ctypes), "CDLL": load})
main.__globals__["ctypes"] = patched
sys.argv = [script, *argv]
sys.exit(main())
"""
RENAME_HELPER = """import sys
from pathlib import Path
for flag, text in (("--output", "answer"), ("--result", "{}")):
    Path(sys.argv[sys.argv.index(flag) + 1]).write_text(text)
"""
RENAME_CASES = [
    pytest.param(step, fault, rival, id=f"{step}-{fault}{'-rival' if rival else ''}")
    for step in ("rotation", "publication")
    for fault, rival in (("none", False), ("missing", False), ("missing", True),
                         ("unsupported", False), ("unsupported", True))
]


def check_native_rename(tmp_path, step, fault, rival):
    folder = tmp_path / "lane"
    folder.mkdir(mode=0o700)
    driver, helper = tmp_path / "driver.py", tmp_path / "helper.py"
    driver.write_text(RENAME_DRIVER)
    helper.write_text(RENAME_HELPER)
    result, raw, output = (folder / f"result{end}" for end in (".json", ".events.jsonl", ".output.md"))
    archive = folder / "result.events.attempt-1.jsonl"
    target = archive if step == "rotation" else output

    def call(fault, *argv):
        return subprocess.run(
            [sys.executable, "-I", "-B", str(driver), str(rig.ROOT / "scripts/lane_process.py"), fault,
             str(target) if rival and fault != "none" else "", *map(str, argv)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)

    reserved = call("none", "reserve", result, ".omp-config.yml", "1", folder / "lane.done")
    assert reserved.returncode == 0, reserved.stderr
    token = reserved.stdout.strip()
    launch = ["run", "--scratch", tmp_path / "scratch", "--id", "row", "--kind", "review", "--round", "1",
              "--reservation", token, "--result", result, "--output", raw]
    first = call("none", *launch, "--", "sh", "-c", "printf first; exit 75")
    assert first.returncode == 75, first.stderr
    writer = first.stdout.strip()
    assert writer == f"{raw.stat().st_dev}:{raw.stat().st_ino}" and raw.read_bytes() == b"first"
    before = set(folder.iterdir())
    if step == "rotation":
        done = call(fault, *launch, "--previous", writer, "--", "sh", "-c", "printf second")
    else:
        done = call(fault, "publish", helper, f"{token} {writer}", "--raw", raw, "--result", result,
                    "--output", output)

    kept = archive if step == "rotation" and fault == "none" else raw
    held = kept.stat()
    assert (f"{held.st_dev}:{held.st_ino}", held.st_nlink, kept.read_bytes()) == (writer, 1, b"first"), (
        "the first stream was replaced, linked or changed")
    if fault == "none":
        assert done.returncode == 0, done.stderr
        added = {archive} if step == "rotation" else {result, output}
        assert set(folder.iterdir()) == before | added
        assert step == "publication" or raw.read_bytes() == b"second"
        return
    assert not result.exists(), "a failed attempt published a result"
    assert set(folder.iterdir()) == before | ({target} if rival else set())
    assert not rival or target.read_bytes() == b"rival", "a competing file was replaced"
    assert (done.returncode, done.stdout) == (2, ""), "the failed attempt was not refused"
    assert done.stderr.startswith("lane_capture_failed: "), done.stderr


@pytest.mark.parametrize(("step", "fault", "rival"), RENAME_CASES)
def test_a_missing_native_rename_refuses_and_keeps_every_stream(tmp_path, step, fault, rival):
    check_native_rename(tmp_path, step, fault, rival)
