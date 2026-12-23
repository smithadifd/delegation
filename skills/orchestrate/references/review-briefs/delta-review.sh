#!/usr/bin/env bash
# Compose a scoped post-fix re-check brief on stdout.
set -euo pipefail

if [ "$#" -ne 5 ]; then
  echo "usage: $0 <ROW> <owner/repo> <PR#> <round> <scratch-root>" >&2
  exit 2
fi

row=$1
repo=$2
pr=$3
round=$4
scratch_root=$5
case "$scratch_root" in
  /*) ;;
  *)
    echo "delta-review.sh: scratch-root must be an absolute path: ${scratch_root:-empty}" >&2
    exit 2
    ;;
esac
handback_dir="${scratch_root%/}/handback/${row}-review-sol-r${round}"
if [ -z "${REVIEW_FINDINGS_FILE+x}" ]; then
  echo "delta-review.sh: REVIEW_FINDINGS_FILE is unset; specify a path to an existing, non-empty file or 'none'" >&2
  exit 2
elif [ -z "$REVIEW_FINDINGS_FILE" ]; then
  echo "delta-review.sh: REVIEW_FINDINGS_FILE is empty: '$REVIEW_FINDINGS_FILE'; specify a path to an existing, non-empty file or 'none'" >&2
  exit 2
elif [ "$REVIEW_FINDINGS_FILE" = "none" ]; then
  prior_findings="No prior findings."
elif [ ! -e "$REVIEW_FINDINGS_FILE" ]; then
  echo "delta-review.sh: REVIEW_FINDINGS_FILE path does not exist: $REVIEW_FINDINGS_FILE" >&2
  exit 2
elif [ ! -f "$REVIEW_FINDINGS_FILE" ]; then
  echo "delta-review.sh: REVIEW_FINDINGS_FILE path is not a regular file: $REVIEW_FINDINGS_FILE" >&2
  exit 2
elif [ ! -s "$REVIEW_FINDINGS_FILE" ]; then
  echo "delta-review.sh: REVIEW_FINDINGS_FILE path is empty: $REVIEW_FINDINGS_FILE" >&2
  exit 2
elif [ ! -r "$REVIEW_FINDINGS_FILE" ]; then
  echo "delta-review.sh: REVIEW_FINDINGS_FILE path is not readable: $REVIEW_FINDINGS_FILE" >&2
  exit 2
elif [ -z "$(tr -d '[:space:]' < "$REVIEW_FINDINGS_FILE")" ]; then
  echo "delta-review.sh: REVIEW_FINDINGS_FILE path is whitespace-only: $REVIEW_FINDINGS_FILE" >&2
  exit 2
else
  prior_findings=$(<"$REVIEW_FINDINGS_FILE")
fi
root=$(git rev-parse --show-toplevel)
claims=$(gh pr view "$pr" --repo "$repo" --json body --jq .body)
touched=$(gh pr diff "$pr" --repo "$repo" --name-only)
source "$(dirname "$0")/review-hygiene.sh"
hygiene_checks=$(review_hygiene_checks)
guard_matrix_check=""
if printf '%s\n' "$touched" | grep -Eq '(^|/)(executable_[^/]*-guard\.sh|sandbox-envelope\.sh|[^/]*destructive-command[^/]*)$'; then
  guard_matrix_check=$(cat <<'GUARD_MATRIX'
7. Guard-row differential matrix: on this reviewed head, independently run the full corpus against the origin/main guard and the PR guard, even when this round changes only tests or corpus data. Paste the main→PR transition matrix verbatim: counts by from→to and every unintended main-deny→non-deny case named. Compare it with the builder's matrix. Any round adding an unintended transition is a BUG.
   In the dotfiles-core repository, run `DD3_BASE_SHA="$(git rev-parse origin/main)" bash .tests/differential.test.sh` for the destructive-command guard and policy. For other executable guards, run `bash .tests/git-guard.test.sh`, `bash .tests/exfil-guard.test.sh`, or `bash .tests/skill-load-guard.test.sh` against the origin/main and PR guard versions and diff the per-case verdicts.
   For `scripts/lib/sandbox-envelope.sh`, no differential corpus exists yet. From the checked-out PR head, use two temporary detached worktrees so the suite sources the library at each revision. Compare the per-case verdicts; the suite alone is a unit suite, not a differential:

   ```bash
   review_tmp=$(mktemp -d)
   git worktree add --detach "$review_tmp/base" origin/main
   git worktree add --detach "$review_tmp/head" HEAD
   (cd "$review_tmp/base" && bash scripts/ci/run-suite.sh --marker 'ALL TESTS PASSED' -- bash scripts/tests/test-sandbox-envelope.sh) >"$review_tmp/base.log" 2>&1
   base_status=$?
   (cd "$review_tmp/head" && bash scripts/ci/run-suite.sh --marker 'ALL TESTS PASSED' -- bash scripts/tests/test-sandbox-envelope.sh) >"$review_tmp/head.log" 2>&1
   head_status=$?
   printf 'suite exit codes: base=%s head=%s\n' "$base_status" "$head_status"
   grep -E '^(PASS|FAIL):' "$review_tmp/base.log" >"$review_tmp/base.verdicts"
   grep -E '^(PASS|FAIL):' "$review_tmp/head.log" >"$review_tmp/head.verdicts"
   diff -u "$review_tmp/base.verdicts" "$review_tmp/head.verdicts"
   ```
   Inspect both suite exit codes and logs before interpreting the verdict diff. Remove both worktrees with `git worktree remove` when finished.
GUARD_MATRIX
)
fi
if [ -n "${REVIEW_BASE_SHA:-}" ]; then
  base=$REVIEW_BASE_SHA
  base_source="REVIEW_BASE_SHA"
elif ! base_metadata=$(gh pr view "$pr" --repo "$repo" --json baseRefName,baseRefOid); then
  echo "delta-review.sh: could not resolve the base for $repo#$pr with gh; set REVIEW_BASE_SHA to the round-1 reviewed sha" >&2
  exit 3
elif ! base_ref=$(python3 -c 'import json, sys; value = json.load(sys.stdin)["baseRefName"]; assert isinstance(value, str) and value; print(value)' <<<"$base_metadata" 2>/dev/null) ||
     ! base_oid=$(python3 -c 'import json, sys; value = json.load(sys.stdin)["baseRefOid"]; assert isinstance(value, str) and value; print(value)' <<<"$base_metadata" 2>/dev/null); then
  echo "delta-review.sh: gh returned an invalid base for $repo#$pr; set REVIEW_BASE_SHA to the round-1 reviewed sha" >&2
  exit 3
elif ! git rev-parse --verify --quiet "origin/$base_ref" >/dev/null; then
  echo "delta-review.sh: origin/$base_ref does not resolve in this checkout (PR base $base_oid); set REVIEW_BASE_SHA to the round-1 reviewed sha" >&2
  exit 3
elif ! base=$(git merge-base "origin/$base_ref" HEAD 2>/dev/null); then
  echo "delta-review.sh: could not compute a merge-base between origin/$base_ref and HEAD; set REVIEW_BASE_SHA to the round-1 reviewed sha" >&2
  exit 3
else
  base_source="git merge-base origin/$base_ref HEAD (PR base $base_oid)"
fi
delta=$(git diff "$base..HEAD")

ci_commands=$(
  for workflow in "$root"/.github/workflows/*.yml "$root"/.github/workflows/*.yaml; do
    [ -f "$workflow" ] || continue
    python3 - "$workflow" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
lines = path.read_text().splitlines()
for index, line in enumerate(lines):
    stripped = line.lstrip()
    if not stripped.startswith("run:"):
        continue
    indent = len(line) - len(stripped)
    value = stripped[4:].strip()
    print(f"{path.name}:{index + 1}")
    if value and value[0] not in "|>":
        print(value)
        continue
    cursor = index + 1
    while cursor < len(lines):
        candidate = lines[cursor]
        candidate_indent = len(candidate) - len(candidate.lstrip())
        if candidate.strip() and candidate_indent <= indent:
            break
        print(candidate[indent + 2 :] if candidate.strip() else "")
        cursor += 1
PY
  done
)

cat <<EOF
# Review brief — $row — $repo#$pr — round $round — scoped delta re-check

You have no prior context. Re-check only the prior findings against the inline delta, plus regressions caused by that delta. Review the checked-out PR worktree; do not edit, commit, push, merge, or change the PR. Make the mutations check 2 below requires only in your own copy of the reviewed head under your review scratch, never in the worktree under review. You own no process, worktree, or stash you did not create.

HANDBACK: $handback_dir/
Write the report file only in that directory. Any other directory is unwritable under the lane envelope.

## Prior findings — verbatim and complete
$prior_findings

## Builder claims — verbatim and complete
$claims

## Touched files in the PR
$touched

## Delta diff — complete ($base..HEAD)
Resolved base: $base (source: $base_source)
$delta

## Required checks
For a tests-only change, a test that pins confirmed wrong behavior must link to a GitHub issue in this repository, written for a human with expected and actual behavior, reproduction, and impact. A pinned bug without a linked issue fails the review.
$hygiene_checks
1. For every prior finding, report resolved or not resolved and cite the delta evidence. Then name any regression introduced by the delta. For every entry point, guard, or invocation condition the delta changes, ask: does every invocation path still run? Exercise each path that reaches the changed lines (direct run, symlinked or relocated checkout, sourced use, wrapper or hook call) and report what you observed, not what the delta implies. Then check the PR body against the code: for every factual claim in the builder claims above that the delta touches, cite the line or output that proves or contradicts it, and name every claim the code does not support.
2. Independently choose and run your own mutation against the head under review for every condition or branch each new or relied-on test claims to guard; do not merely inspect or replay the builder's mutation table. Mutate only in a copy of the reviewed head that you make under your own review scratch, never in the worktree under review: a builder may have uncommitted work there, and a restore erases it. Make the copy first at $handback_dir/mutate-<n> (\`<n>\` numbers each copy you make): \`git clone --quiet --shared --no-checkout <git-common-dir> $handback_dir/mutate-<n>\`, where \`<git-common-dir>\` is the absolute path \`git rev-parse --path-format=absolute --git-common-dir\` prints, then \`git -C $handback_dir/mutate-<n> checkout --quiet --detach <reviewed head sha>\`; a clone writes only the copy, while a linked worktree would write the reviewed repository's git directory. Mutate a real implementation line inside the copy only (\`git -C $handback_dir/mutate-<n> apply <patch>\`, or an in-place edit of a file under $handback_dir/mutate-<n>), run the RED suite from the copy and observe RED, restore the line inside the copy with \`git -C $handback_dir/mutate-<n> checkout -- <file>\`, run the suite from the copy again and observe GREEN, then delete the copy. Never edit, check out or restore any file in the worktree under review. Never use a \`python -c ... write_text\` rewrite for this mutation.
3. For every touched script affected by the delta, read \`.github/workflows/*.yml\`, identify the workflow's EXACT test command, and run that command verbatim. Report the command and its real exit code; an invented narrower command does not count.
4. Preserve stdin: append \`</dev/null\` only to a command that does not consume piped stdin. Never append it blanketly after a pipe, because that replaces the pipe's input.
5. Runner parity: grep the complete delta diff for machine-local absolute paths (\`/Users/\`, home-derived literals, and any path outside the repository) and report every match, or explicitly report that none were found. If the change adds a path-dependent test, run that test with its documented environment override pointed at a missing target and report the command, exit code, and observed result.
6. Verification exceptions must be explicit and bounded. In the manifest-measured restricted sandbox, \`ps\`/\`pgrep\` may be unavailable. For \`test-launch-seat.sh\`, capture its complete output in a lane-writable file and set \`CAPTURED_SUITE_OUTPUT\` to that path, then run from the repository root: \`python3 skills/orchestrate/sandbox_expected_failures.py test-launch-seat.sh --output "\$CAPTURED_SUITE_OUTPUT"\`. Its exit status is the lane's baseline gate. The manifest currently carries only \`test-launch-seat.sh\`; for any other suite, do not call the scorer (an unknown id fails closed as \`suite_unknown\`): gate on that suite's normal exit and explicitly report that it has no manifest entry. The unrelated known main failure is \`jobs/portfolio-health/tests/test_layer1_dead_man.py::test_main_writes_evidence_with_injected_stub_exit_code_determined\`; confirm it is the only inherited failure if it appears.
$guard_matrix_check
Invariant probes — for every guard, bound, or persisted artifact the change adds or relies on (in a delta round: the ones the delta touches), report each probe's command and observed result, or state that the change adds none
- Find every producer of a guarded resource and every sink it reaches, then assert the bound as an invariant over all of them (fuzz with random caps and inputs); "smaller than before" or "the author's case now passes" is not proof.
- For each guard, ask what other signal means the same condition, and test the case where only that other signal fires.
- State the trust boundary: who can write each path the code reads or writes. Exercise every write path with a planted symlink, a planted directory, and a stale file at the target.
- Build a crash matrix: for each write step, stop after it and check the external state keyed to each artifact (caches, sync keys, manifests, cursors) is still consistent on resume.

## CI-gating checks
- For any PR touching tests, skills, or layout, run the \`Check layer dependencies\` step exactly as defined in \`.github/workflows/ci.yml\`: \`python3 scripts/check-layers.py\`. Step \`if:\` condition: none.

## Workflow run-command inventory — copied verbatim from this checkout
$ci_commands

## Return
The first line of your report file must be the bare token line \`VERDICT: <TOKEN>\` — the literal uppercase label \`VERDICT:\`, no \`#\`/\`##\` heading above it, no bold, nothing else on that line. \`<TOKEN>\` is exactly one of: \`APPROVE\`, \`APPROVE_WITH_FINDINGS\`, \`APPROVE-WITH-FINDINGS\`, \`REQUEST_CHANGES\`, \`REQUEST-CHANGES\`, \`REQUEST CHANGES\`. A report scored \`UNPARSED\` by the scoring script almost always means this first line was missing or mis-shaped.
VERDICT: APPROVE | APPROVE-WITH-FINDINGS | REQUEST CHANGES — use exactly one token.
FINDINGS: one entry per prior finding (resolved or not resolved), then every new regression; or none.
A clean (zero-finding) review must use one of these sentinels — non-sentinel prose inside a findings section is a parse failure, not a clean review:
- claude-fresh: \`No bugs or security issues found.\` inside \`### Issues\`
- grok-notools: \`## FINDINGS\` containing \`none\`
CI-INVOCATION: every exact workflow command run and its real exit code.
EVIDENCE: mutation RED/GREEN commands and other probes with real exit codes.
RUNNER-PARITY: every machine-local absolute path found, or an explicit none-found result; for each path-dependent test, the missing-target override probe and what happened.
INTERVAL: the last non-blank line of the report, with nothing after it: \`INTERVAL: none\` when the verdict relies on no measured time interval; otherwise one line per measured interval the verdict relies on, consecutive, \`INTERVAL: from <start event>, <start source> to <end event>, <end source> = <duration>\` (every part non-empty, the duration a number then ms, s, m, h or d, like \`41m\`). The review adapter refuses a report that does not end with it.
EOF
