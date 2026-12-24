#!/usr/bin/env bash
# Compose an empirical documentation-review brief on stdout.
set -euo pipefail

if [ "$#" -ne 4 ]; then
  echo "usage: $0 <ROW> <owner/repo> <PR#> <round>" >&2
  exit 2
fi

row=$1
repo=$2
pr=$3
round=$4
page_kind=${REVIEW_PAGE_KIND:-}
case "$page_kind" in
  ''|research|topic) ;;
  *) echo "REVIEW_PAGE_KIND must be research or topic" >&2; exit 2 ;;
esac
if [ -n "$page_kind" ]; then
  case "$round" in
    1|2|3) ;;
    *) echo "research and topic page reviews stop after round 3" >&2; exit 2 ;;
  esac
  if [ "$round" -ge 2 ]; then
    if [ -z "${REVIEW_R1_CHECKLIST_FILE:-}" ] || [ ! -s "$REVIEW_R1_CHECKLIST_FILE" ]; then
      echo "round $round requires a nonempty REVIEW_R1_CHECKLIST_FILE from round 1" >&2
      exit 2
    fi
    if ! grep -Eq '^[[:space:]]*[0-9]+[.)][[:space:]]+[^[:space:]]' "$REVIEW_R1_CHECKLIST_FILE"; then
      echo "round $round requires a numbered item in REVIEW_R1_CHECKLIST_FILE: $REVIEW_R1_CHECKLIST_FILE" >&2
      exit 2
    fi
    if command -v shasum >/dev/null 2>&1; then
      checklist_digest=$(shasum -a 256 "$REVIEW_R1_CHECKLIST_FILE")
    elif command -v sha256sum >/dev/null 2>&1; then
      checklist_digest=$(sha256sum "$REVIEW_R1_CHECKLIST_FILE")
    else
      echo "round $round requires shasum or sha256sum to freeze REVIEW_R1_CHECKLIST_FILE" >&2
      exit 2
    fi
    checklist_digest=${checklist_digest%% *}
    checklist_sidecar="$REVIEW_R1_CHECKLIST_FILE.sha256"
    if [ ! -e "$checklist_sidecar" ]; then
      (set -C; printf '%s\n' "$checklist_digest" > "$checklist_sidecar") || true
    fi
    if [ ! -f "$checklist_sidecar" ] || [ "$(cat "$checklist_sidecar")" != "$checklist_digest" ]; then
      echo "round $round checklist digest differs from $checklist_sidecar for $REVIEW_R1_CHECKLIST_FILE" >&2
      exit 2
    fi
    frozen_checklist=$(cat "$REVIEW_R1_CHECKLIST_FILE")
  fi
fi
root=$(git rev-parse --show-toplevel)
claims=$(gh pr view "$pr" --repo "$repo" --json body --jq .body)
touched=$(gh pr diff "$pr" --repo "$repo" --name-only)
diff=$(gh pr diff "$pr" --repo "$repo")
source "$(dirname "$0")/review-hygiene.sh"
hygiene_checks=$(review_hygiene_checks)

page_review_rules=
if [ -n "$page_kind" ]; then
  if [ "$round" -eq 1 ]; then
    page_review_rules="Review this $page_kind page against the contract's OUTCOME. In your report, write a numbered R1-CHECKLIST of concrete claims and required coverage checked in this round. Save that exact checklist for later rounds; it is frozen when round 1 ends. Record a missing OUTCOME requirement as a finding now."
  else
    page_review_rules="Review this $page_kind page against the contract's OUTCOME and the frozen round-1 checklist below. A REQUEST CHANGES verdict may block only on a false claim or an item on that checklist. Report any newly noticed omission for the page's Known gaps list; do not request another review round for it. Report each blocking finding as FALSE CLAIM or R1 CHECKLIST ITEM with its checklist number.

## Frozen round-1 claim checklist — verbatim
$frozen_checklist"
    if [ "$round" -eq 3 ]; then
      page_review_rules="Round 3 is the final round: there is no round 4 review. A FALSE CLAIM raised in round 3 must be corrected or removed in the landing commit without another review round. Only an unresolved R1 CHECKLIST ITEM or a newly noticed omission may be listed on the page under Known gaps; then land the page.
$page_review_rules"
    fi
  fi
fi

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
# Review brief — $row — $repo#$pr — round $round — empirical documentation review

You have no prior context. Review the checked-out PR worktree and every cited source read-only; do not edit, commit, push, merge, or change the PR. You own no process, worktree, or stash you did not create. Never kill a process you did not spawn or use the shared stash stack. The only copy you make is the mutation copy of the reviewed head that check 3 below names, under your own review scratch.

## Builder claims — verbatim and complete
$claims

## Touched files
$touched

## PR diff — complete
$diff

## Required checks
For a tests-only change, a test that pins confirmed wrong behavior must link to a GitHub issue in this repository, written for a human with expected and actual behavior, reproduction, and impact. A pinned bug without a linked issue fails the review.
$hygiene_checks${page_review_rules:+
$page_review_rules}
1. Check every factual claim and file/line citation against its authoritative source. Name each claim confirmed or unsupported.
2. Run the contract's observable outcome check and check completeness, authority, decision records, privacy, and whether a docs-only merge class still matches the diff.
3. Independently choose and run your own mutation against the head under review for every condition or branch each new or relied-on test claims to guard; do not merely inspect or replay the builder's mutation table. Mutate only in a copy of the reviewed head that you make under your own review scratch, never in the worktree under review: a builder may have uncommitted work there, and a restore erases it. Make the copy first at <scratch>/mutate-<n> (\`<scratch>\` is a directory of your own outside the worktree, such as one \`mktemp -d\` makes; \`<n>\` numbers each copy you make): \`git clone --quiet --shared --no-checkout <git-common-dir> <scratch>/mutate-<n>\`, where \`<git-common-dir>\` is the absolute path \`git rev-parse --path-format=absolute --git-common-dir\` prints, then \`git -C <scratch>/mutate-<n> checkout --quiet --detach <reviewed head sha>\`; a clone writes only the copy, while a linked worktree would write the reviewed repository's git directory. Mutate a real implementation line inside the copy only (\`git -C <scratch>/mutate-<n> apply <patch>\`, or an in-place edit of a file under <scratch>/mutate-<n>), run the RED suite from the copy and observe RED, restore the line inside the copy with \`git -C <scratch>/mutate-<n> checkout -- <file>\`, run the suite from the copy again and observe GREEN, then delete the copy. Never edit, check out or restore any file in the worktree under review. Never use a \`python -c ... write_text\` rewrite for this mutation.
4. For every touched script, read \`.github/workflows/*.yml\`, identify the workflow's EXACT test command, and run that command verbatim. Report the command and its real exit code; an invented narrower command does not count.
5. Preserve stdin: append \`</dev/null\` only to a command that does not consume piped stdin. Never append it blanketly after a pipe, because that replaces the pipe's input.
6. Runner parity: grep the complete diff for machine-local absolute paths (\`/Users/\`, home-derived literals, and any path outside the repository) and report every match, or explicitly report that none were found. If the change adds a path-dependent test, run that test with its documented environment override pointed at a missing target and report the command, exit code, and observed result.
7. Verification exceptions must be explicit and bounded. In the manifest-measured restricted sandbox, \`ps\`/\`pgrep\` may be unavailable. For \`test-launch-seat.sh\`, capture its complete output in a lane-writable file and set \`CAPTURED_SUITE_OUTPUT\` to that path, then run from the repository root: \`python3 skills/orchestrate/sandbox_expected_failures.py test-launch-seat.sh --output "\$CAPTURED_SUITE_OUTPUT"\`. Its exit status is the lane's baseline gate. The manifest currently carries only \`test-launch-seat.sh\`; for any other suite, do not call the scorer (an unknown id fails closed as \`suite_unknown\`): gate on that suite's normal exit and explicitly report that it has no manifest entry. The unrelated known main failure is \`jobs/portfolio-health/tests/test_layer1_dead_man.py::test_main_writes_evidence_with_injected_stub_exit_code_determined\`; confirm it is the only inherited failure if it appears.

## Workflow run-command inventory — copied verbatim from this checkout
$ci_commands

## Return
The first line of your report file must be the bare token line \`VERDICT: <TOKEN>\` — the literal uppercase label \`VERDICT:\`, no \`#\`/\`##\` heading above it, no bold, nothing else on that line. \`<TOKEN>\` is exactly one of: \`APPROVE\`, \`APPROVE_WITH_FINDINGS\`, \`APPROVE-WITH-FINDINGS\`, \`REQUEST_CHANGES\`, \`REQUEST-CHANGES\`, \`REQUEST CHANGES\`. A report scored \`UNPARSED\` by the scoring script almost always means this first line was missing or mis-shaped.
VERDICT: APPROVE | APPROVE-WITH-FINDINGS | REQUEST CHANGES — use exactly one token.
FINDINGS: numbered, with citation or hunk, observable failure, and severity; or none.
A clean (zero-finding) review must use one of these sentinels — non-sentinel prose inside a findings section is a parse failure, not a clean review:
- claude-fresh: \`No bugs or security issues found.\` inside \`### Issues\`
- grok-notools: \`## FINDINGS\` containing \`none\`
CLAIMS: total checked, confirmed, and unsupported.
OUTCOME-CHECK: exact command and real exit code.
CI-INVOCATION: every exact workflow command run and its real exit code.
EVIDENCE: mutation RED/GREEN when applicable and other probes with real exit codes.
RUNNER-PARITY: every machine-local absolute path found, or an explicit none-found result; for each path-dependent test, the missing-target override probe and what happened.
INTERVAL: the last non-blank line of the report, with nothing after it: \`INTERVAL: none\` when the verdict relies on no measured time interval; otherwise one line per measured interval the verdict relies on, consecutive, \`INTERVAL: from <start event>, <start source> to <end event>, <end source> = <duration>\` (every part non-empty, the duration a number then ms, s, m, h or d, like \`41m\`). The review adapter refuses a report that does not end with it.
EOF
