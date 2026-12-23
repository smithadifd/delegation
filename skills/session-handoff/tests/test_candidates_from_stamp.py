"""Unit tests for candidates_from_stamp.py (CF6, INPUT (hh)).

Seams under test:

  parse_candidate_pr_refs(...)   stamp-table PR-column parse
  build_candidates(..., gh_json) fixture-fed assembly (no `gh`)
  main(argv)                     CLI seam: --gh-json → stdout JSON

The row's own OUTCOME requires turning the #295-shaped candidate table
into the JSON `inseat_build_rail.py --candidates` consumes, fixture-fed
so CI never hits the network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import candidates_from_stamp as cfs
import inseat_build_rail as rail

# #295-shaped candidate table (session #295 STEP 1 & 2). PR cells are the
# `owner#n` form the builder reads; Worktree / Branch is the live head.
STAMP_295 = """\
## Session #295 — (GAQ-GEMINI-MERGE) MERGE SITTING (2026-09-06 18:00 ET)

**STEP 1 & 2 — candidate PR & row status ledger:**

| # | PR | Row(s) | MC | Worktree / Branch | Head SHA | CI | Merge SHA | Outcome |
|---|---|---|---|---|---|---|---|---|
| 1 | `foundry#126` | Batch F: CE9, CE10 | MC-0 | `roll-ce-batch-f` | `75aee34` | `none (docs repo)` | `bca39ce` | **MERGED** |
| 2 | `claude-toolkit#294` | CE3 | MC-2 | `roll-ce3` | `ef77d2f` | `34066428144` (success) | `b03d145` | **MERGED** |
| 3 | `claude-toolkit#292` | CE6 | MC-2 | `roll-ce6` | `5686ee3` | `34067346981` (success) | `bacd4fb` | **MERGED** |
| 4 | `claude-toolkit#289` | Batch T: CE7, CE8 | MC-0 | `roll-ce-batch-t` | `80e8186` | `34074426894` (success) | `9a338fa` | **MERGED** |
| 5 | `claude-toolkit#290` | CE4 | MC-1 | `roll-ce4-test-install-omp-snapshot` | `aeaa141` | `34058143024` (success) | `0e13310` | **MERGED** |
| 6 | `claude-toolkit#291` | CE5 | MC-2 | `roll-ce5-install-omp-temp-refusal` | `27e5984` | `34059006150` (success) | `1499aad` | **MERGED** |
| 7 | `hoard#377` | CE11 | MC-2 | `ce11-hoard` | `d7051f1` | `34040016054` (success) | `0fb8ddc` | **MERGED** |
| 8 | `claude-toolkit#295` | CE1 | MC-2 | `roll-ce1` | `7b1a2b1` | `none (path filter)` | — | **HELD-BY-ANDREW** |
| 9 | `claude-toolkit#293` | CE2 | MC-3 | `roll-ce2` | `5f044b2` | `none (path filter)` | — | **HELD-BY-ANDREW** |
| 10 | `claude-toolkit#296` | CE12 (LAST) | MC-1 | `roll-ce12-harness-map-re-attest` | `ecb774a` | `34075597128` (success) | `246f9a4` | **MERGED** |

**fix-forward ledger:**
- none — all builds detached; all candidate branches refreshed via main-merge.
"""

# Live head SHAs from the #295 table, padded to 40 hex so the rail's SHA
# token check accepts them. Two parents: the sitting's candidate commits
# were main-merges the rail ignores by design (finding (5) substance).
_PARENTS = [
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
]

EXPECTED_295 = [
    ("foundry#126", "roll-ce-batch-f", "75aee34"),
    ("claude-toolkit#294", "roll-ce3", "ef77d2f"),
    ("claude-toolkit#292", "roll-ce6", "5686ee3"),
    ("claude-toolkit#289", "roll-ce-batch-t", "80e8186"),
    ("claude-toolkit#290", "roll-ce4-test-install-omp-snapshot", "aeaa141"),
    ("claude-toolkit#291", "roll-ce5-install-omp-temp-refusal", "27e5984"),
    ("hoard#377", "ce11-hoard", "d7051f1"),
    ("claude-toolkit#295", "roll-ce1", "7b1a2b1"),
    ("claude-toolkit#293", "roll-ce2", "5f044b2"),
    ("claude-toolkit#296", "roll-ce12-harness-map-re-attest", "ecb774a"),
]


def _oid(short: str) -> str:
    return (short + "c" * 40)[:40]


def _gh_fixture() -> dict:
    fixture: dict = {}
    for raw, branch, short in EXPECTED_295:
        fixture[raw] = {
            "headRefName": branch,
            "commits": [
                {
                    "oid": _oid(short),
                    "committedDate": "2026-09-06T22:00:00Z",
                    "messageHeadline": f"merge sitting refresh {raw}",
                    "parents": list(_PARENTS),
                }
            ],
        }
    return fixture


def test_parse_295_table_reads_owner_hash_n_from_pr_column():
    refs = cfs.parse_candidate_pr_refs(STAMP_295)
    assert [r.raw for r in refs] == [raw for raw, _, _ in EXPECTED_295]
    assert all(r.number > 0 for r in refs)
    # Prose `#295` in the heading must not leak in; only the PR column.
    assert sum(1 for r in refs if r.number == 295) == 1


def test_295_stamp_fixture_emits_rail_candidates_json(tmp_path, capsys, monkeypatch):
    """#295-shaped table + --gh-json → the rail's candidate format."""
    stamp = tmp_path / "stamp.md"
    stamp.write_text(STAMP_295)
    gh_json = tmp_path / "gh.json"
    gh_json.write_text(json.dumps(_gh_fixture()))

    def _boom(*_a, **_k):
        raise AssertionError("gh must not be invoked when --gh-json is set")

    monkeypatch.setattr(cfs, "_gh_pr_view", _boom)

    rc = cfs.main(
        [
            str(stamp),
            "--repo",
            "smithadifd/foundry",
            "--repo",
            "smithadifd/claude-toolkit",
            "--repo",
            "smithadifd/hoard",
            "--gh-json",
            str(gh_json),
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list)
    assert len(payload) == len(EXPECTED_295)
    for item, (_raw, branch, short) in zip(payload, EXPECTED_295, strict=True):
        assert set(item) >= {"headRefName", "commits"}
        assert item["headRefName"] == branch
        assert isinstance(item["commits"], list)
        assert item["commits"], f"{branch} emitted no commits"
        assert item["commits"][0]["oid"].startswith(short)


def test_295_fixture_fed_candidates_run_the_real_rail_check(tmp_path, capsys):
    """CF6: with the fixture, inseat_build_rail.py actually checks (not [])."""
    stamp = tmp_path / "stamp.md"
    stamp.write_text(STAMP_295)
    gh_json = tmp_path / "gh.json"
    gh_json.write_text(json.dumps(_gh_fixture()))
    candidates_path = tmp_path / "candidates.json"

    rc = cfs.main(
        [str(stamp), "--gh-json", str(gh_json), "--output", str(candidates_path)]
    )
    assert rc == 0
    assert candidates_path.is_file()

    rc = rail.main([str(stamp), "--candidates", str(candidates_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "PASS: in-seat build rail clean" in out


def test_bare_hash_n_resolves_via_repo_and_gh_json():
    stamp = (
        "## Session #300 — ROLL (2026-09-06 16:46 ET)\n"
        "| # | PR | Branch |\n"
        "|---|---|---|\n"
        "| 1 | `#294` | `roll-ce3` |\n"
    )
    gh_json = {
        "claude-toolkit#294": {
            "headRefName": "roll-ce3",
            "commits": [{"oid": _oid("ef77d2f")}],
        }
    }
    out = cfs.build_candidates(
        stamp,
        repos=["smithadifd/claude-toolkit"],
        gh_json=gh_json,
    )
    assert out == [
        {
            "headRefName": "roll-ce3",
            "commits": [{"oid": _oid("ef77d2f")}],
        }
    ]


def test_full_slug_uses_exact_repo_when_short_names_collide():
    stamp = (
        "## Session #300\n"
        "| PR | Branch |\n"
        "|---|---|\n"
        "| `smithadifd/claude-toolkit#123` | `chosen` |\n"
    )
    calls = []

    def view(number, repo):
        calls.append((number, repo))
        return {"headRefName": "chosen", "commits": [{"oid": _oid("123")}]}

    out = cfs.build_candidates(
        stamp,
        repos=["someone-else/claude-toolkit", "smithadifd/claude-toolkit"],
        gh_view=view,
    )
    assert calls == [(123, "smithadifd/claude-toolkit")]
    assert out == [
        {"headRefName": "chosen", "commits": [{"oid": _oid("123")}]}
    ]


def test_full_slug_resolves_without_a_matching_repo_option():
    ref = cfs.StampPrRef(
        "smithadifd/claude-toolkit", 123, "smithadifd/claude-toolkit#123"
    )
    assert cfs.resolve_repo(ref, ["someone-else/claude-toolkit"]) == (
        "smithadifd/claude-toolkit"
    )


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("**#294**", ["#294"]),
        ("`foundry#126` (merged)", ["foundry#126"]),
        ("foundry#126 ✓", ["foundry#126"]),
        ("#295 / #296", ["#295"]),
        ("[#294](https://example.test/pr/294)", ["#294"]),
    ],
)
def test_decorated_pr_cell_keeps_first_ref(cell, expected):
    stamp = f"## Session #300\n| PR |\n|---|\n| {cell} |\n"
    assert [ref.raw for ref in cfs.parse_candidate_pr_refs(stamp)] == expected


@pytest.mark.parametrize("as_list", [False, True])
def test_full_slug_fixture_does_not_use_other_owners_number(as_list):
    stamp = (
        "## Session #300\n| PR |\n|---|\n"
        "| smithadifd/claude-toolkit#123 |\n"
    )
    other = {
        "headRefName": "wrong-owner",
        "commits": [{"oid": _oid("123")}],
    }
    fixture = (
        [{"pr": "someone-else/claude-toolkit#123", **other}]
        if as_list
        else {"someone-else/claude-toolkit#123": other}
    )
    with pytest.raises(
        ValueError, match="no gh-json entry for smithadifd/claude-toolkit#123"
    ):
        cfs.build_candidates(stamp, gh_json=fixture)


def test_full_slug_fixture_chooses_exact_owner():
    stamp = (
        "## Session #300\n| PR |\n|---|\n"
        "| smithadifd/claude-toolkit#123 |\n"
    )
    wanted = {"headRefName": "right-owner", "commits": [{"oid": _oid("abc")}]}
    other = {"headRefName": "wrong-owner", "commits": [{"oid": _oid("def")}]}
    assert cfs.build_candidates(
        stamp,
        gh_json={
            "smithadifd/claude-toolkit#123": wanted,
            "someone-else/claude-toolkit#123": other,
        },
    ) == [wanted]


def test_pr_column_accepts_only_ref_cells():
    stamp = (
        "## Session #300\n"
        "See smithadifd/claude-toolkit#999 in prose.\n"
        "| PR | Notes |\n"
        "|---|---|\n"
        "| https://example.test/issue#111 | URL fragment |\n"
        "| See smithadifd/claude-toolkit#222 | prose |\n"
        "| `smithadifd/claude-toolkit#123` | valid |\n"
    )
    assert [ref.raw for ref in cfs.parse_candidate_pr_refs(stamp)] == [
        "smithadifd/claude-toolkit#123"
    ]


@pytest.mark.parametrize(
    "cell",
    [
        "example.test/issue#111",
        "github.com/o/r/pull/5#x",
        "/smithadifd/claude-toolkit#123",
    ],
)
def test_schemeless_fragments_are_not_pr_refs(cell):
    stamp = f"## Session #300\n| PR |\n|---|\n| {cell} |\n"
    assert cfs.parse_candidate_pr_refs(stamp) == []


def test_pr_column_rejects_number_with_identifier_suffix():
    stamp = "## Session #300\n| PR |\n|---|\n| #294extra |\n"
    assert cfs.parse_candidate_pr_refs(stamp) == []


def test_missing_gh_json_entry_exits_2(tmp_path, capsys):
    stamp = tmp_path / "stamp.md"
    stamp.write_text(STAMP_295)
    gh_json = tmp_path / "gh.json"
    gh_json.write_text(json.dumps({"foundry#126": _gh_fixture()["foundry#126"]}))
    rc = cfs.main([str(stamp), "--gh-json", str(gh_json)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "ERROR:" in err
    assert "claude-toolkit#294" in err
