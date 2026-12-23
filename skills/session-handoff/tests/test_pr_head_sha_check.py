"""PR-head SHA check — the close-time rail that a drafted stamp's per-PR
head SHA still matches live `headRefOid` at write time (CC5; session
#280 retro finding 2).

Seams under test:

  normalize_sha / sha_matches     the prefix-match seam
  check_pr_head_sha(...)          accounting seam (pass/violate)
  _drafted_from_json / _live_from_json
                                  CLI JSON-parse seam
  _main(argv)                     CLI seam, wired like pr_count_autodiff

The two fixtures this row's own OUTCOME requires:

  (a) a stamp whose drafted short SHA is a prefix of live headRefOid
      → passes
  (b) the #280 shapes, replayed: typo / stale / nonexistent SHA vs the
      live head → STOPs the write, naming both values

This module never calls `gh` and no test here makes a live call — every
live OID is caller-assembled fixture JSON, per this row's own
Decision-authority rail.
"""

from __future__ import annotations

import json

import pr_head_sha_check as phs

# The #280 live heads, 40-char object ids. Shorts in the stamp were
# 7-char; the rail compares prefix, never equality of unlike lengths.
HOARD_376_LIVE = "7d0603f" + "a" * 33
TOOLKIT_275_LIVE = "dd1f938" + "b" * 33
TOOLKIT_273_LIVE = "207110e" + "c" * 33
MATCHING_LIVE = "abc1234" + "d" * 33


def _drafted(pr_ref: str, sha: str) -> phs.DraftedPrHead:
    return phs.DraftedPrHead(pr_ref, sha)


def _live(pr_ref: str, oid: str) -> phs.LivePrHead:
    return phs.LivePrHead(pr_ref, oid)


# ---------------------------------------------------------------------------
# (a) matching short SHA vs live headRefOid → passes
# ---------------------------------------------------------------------------


def test_a_matching_short_sha_passes():
    drafted = [_drafted("claude-toolkit#900", "abc1234")]
    live = [_live("claude-toolkit#900", MATCHING_LIVE)]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is True
    assert result.message is None


def test_matching_full_sha_passes():
    drafted = [_drafted("claude-toolkit#900", MATCHING_LIVE)]
    live = [_live("claude-toolkit#900", MATCHING_LIVE)]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is True


def test_conflicting_duplicate_live_heads_fail_by_ref():
    drafted = [_drafted("repo#1", "aaaaaaa")]
    stale = "bbbbbbb" + "b" * 33
    matching = "aaaaaaa" + "a" * 33
    live = [_live("repo#1", stale), _live("repo#1", matching)]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is False
    assert "repo#1" in result.message
    assert "conflicting live headRefOid" in result.message
    assert stale in result.message
    assert matching in result.message


def test_same_sha_duplicate_live_heads_pass():
    drafted = [_drafted("repo#1", "abc1234")]
    live = [_live("repo#1", MATCHING_LIVE), _live("repo#1", MATCHING_LIVE.upper())]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is True
    assert result.message is None


def test_match_is_case_insensitive():
    drafted = [_drafted("claude-toolkit#900", "ABC1234")]
    live = [_live("claude-toolkit#900", MATCHING_LIVE.upper())]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is True


# ---------------------------------------------------------------------------
# (b) the #280 shapes: typo / stale / nonexistent → STOPs, naming both
# ---------------------------------------------------------------------------


def test_b_session_280_typo_hoard_376_fails():
    """hoard#376 stamped `760603f`; live head was `7d0603f…`."""
    drafted = [_drafted("hoard#376", "760603f")]
    live = [_live("hoard#376", HOARD_376_LIVE)]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is False
    assert "hoard#376" in result.message
    assert "760603f" in result.message
    assert "7d0603f" in result.message


def test_b_session_280_stale_toolkit_275_fails():
    """claude-toolkit#275 stamped stale `2d4adf6`; live was `dd1f938…`."""
    drafted = [_drafted("claude-toolkit#275", "2d4adf6")]
    live = [_live("claude-toolkit#275", TOOLKIT_275_LIVE)]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is False
    assert "claude-toolkit#275" in result.message
    assert "2d4adf6" in result.message
    assert "dd1f938" in result.message


def test_b_session_280_nonexistent_toolkit_273_fails():
    """claude-toolkit#273 stamped nonexistent `1b6ce50`; live was `207110e…`."""
    drafted = [_drafted("claude-toolkit#273", "1b6ce50")]
    live = [_live("claude-toolkit#273", TOOLKIT_273_LIVE)]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is False
    assert "claude-toolkit#273" in result.message
    assert "1b6ce50" in result.message
    assert "207110e" in result.message


def test_b_all_three_280_defects_named_together():
    drafted = [
        _drafted("hoard#376", "760603f"),
        _drafted("claude-toolkit#275", "2d4adf6"),
        _drafted("claude-toolkit#273", "1b6ce50"),
    ]
    live = [
        _live("hoard#376", HOARD_376_LIVE),
        _live("claude-toolkit#275", TOOLKIT_275_LIVE),
        _live("claude-toolkit#273", TOOLKIT_273_LIVE),
    ]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is False
    assert result.message.count("PR-head SHA mismatch") == 3


# ---------------------------------------------------------------------------
# Adjacent regression fixtures
# ---------------------------------------------------------------------------


def test_empty_drafted_list_passes_trivially():
    result = phs.check_pr_head_sha([], [_live("repo#1", MATCHING_LIVE)])
    assert result.passed is True
    assert result.message is None


def test_drafted_pr_with_no_live_counterpart_fails():
    drafted = [_drafted("hoard#376", "7d0603f")]
    result = phs.check_pr_head_sha(drafted, [])
    assert result.passed is False
    assert "hoard#376" in result.message
    assert "no live headRefOid" in result.message


def test_live_only_extra_prs_are_ignored():
    drafted = [_drafted("claude-toolkit#900", "abc1234")]
    live = [
        _live("claude-toolkit#900", MATCHING_LIVE),
        _live("other#1", HOARD_376_LIVE),
    ]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is True


def test_malformed_stamped_sha_fails_closed():
    drafted = [_drafted("repo#1", "not-a-sha")]
    live = [_live("repo#1", MATCHING_LIVE)]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is False
    assert "not a 7–40 hex SHA" in result.message


def test_too_short_stamped_sha_fails_closed():
    drafted = [_drafted("repo#1", "abc")]
    live = [_live("repo#1", MATCHING_LIVE)]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is False
    assert "not a 7–40 hex SHA" in result.message


def test_malformed_live_oid_fails_closed():
    drafted = [_drafted("repo#1", "abc1234")]
    live = [_live("repo#1", "zzzzzzz")]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is False
    assert "live headRefOid" in result.message


def test_truncated_live_oid_fails_even_when_it_matches_stamped_sha():
    drafted = [_drafted("repo#1", "abc1234")]
    live = [_live("repo#1", "abc1234")]
    result = phs.check_pr_head_sha(drafted, live)
    assert result.passed is False
    assert "not a full 40-hex SHA" in result.message


def test_sha_matches_requires_full_live_oid_and_stamped_prefix():
    assert phs.sha_matches("760603f", "7d0603f") is False
    assert phs.sha_matches("abc1234", "abc1234") is False
    assert phs.sha_matches(MATCHING_LIVE, "abc1234") is False
    assert phs.sha_matches("abc1234", MATCHING_LIVE) is True

def test_normalize_sha_rejects_empty_and_non_hex():
    assert phs.normalize_sha("") is None
    assert phs.normalize_sha("xyzxyzx") is None
    assert phs.normalize_sha("abc1234") == "abc1234"


# ---------------------------------------------------------------------------
# CLI seam — file arg and stdin, exit codes match PASS/FAIL
# ---------------------------------------------------------------------------


def _payload_matching():
    return {
        "drafted": [{"pr_ref": "claude-toolkit#900", "stamped_sha": "abc1234"}],
        "live": [{"pr_ref": "claude-toolkit#900", "headRefOid": MATCHING_LIVE}],
    }


def _payload_mismatching():
    return {
        "drafted": [{"pr_ref": "hoard#376", "stamped_sha": "760603f"}],
        "live": [{"pr_ref": "hoard#376", "headRefOid": HOARD_376_LIVE}],
    }


def test_cli_stdin_pass(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(_payload_matching())))
    rc = phs._main(["-"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "PASS"


def test_cli_stdin_fail_names_both_shas(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(_payload_mismatching())))
    rc = phs._main(["-"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL" in out
    assert "760603f" in out
    assert "7d0603f" in out


def test_cli_file_arg_pass(tmp_path, capsys):
    p = tmp_path / "heads.json"
    p.write_text(json.dumps(_payload_matching()))
    rc = phs._main([str(p)])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "PASS"


def test_cli_empty_input_passes_trivially(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(""))
    rc = phs._main(["-"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip() == "PASS"


def test_cli_accepts_snake_case_head_ref_oid_key(monkeypatch, capsys):
    payload = {
        "drafted": [{"pr_ref": "repo#1", "stamped_sha": "abc1234"}],
        "live": [{"pr_ref": "repo#1", "head_ref_oid": MATCHING_LIVE}],
    }
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(payload)))
    rc = phs._main(["-"])
    assert rc == 0
