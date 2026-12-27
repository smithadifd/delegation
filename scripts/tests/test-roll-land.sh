#!/usr/bin/env bash
# test-roll-land.sh — --dry-run plan plus live-path checks of scripts/roll-land.sh
# via PATH shims; never a live gh/omp/git.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SCRIPT="${ROLL_LAND_SCRIPT:-$ROOT/scripts/roll-land.sh}"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/test-roll-land.XXXXXX")"
cleanup() { [ ! -d "$TMP" ] || find "$TMP" -depth -delete; }
trap cleanup EXIT

FAILURES=0
pass() { echo "PASS: $1"; }
fail() { echo "FAIL: $1"; FAILURES=$((FAILURES + 1)); }
assert_rc() { local want="$1" got="$2" label="$3"; if [ "$want" -eq "$got" ]; then pass "$label"; else fail "$label (wanted $want, got $got)"; fi; }
assert_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) pass "$label" ;; *) fail "$label (missing [$needle] in [$text])" ;; esac; }
assert_not_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) fail "$label (unexpected [$needle] in [$text])" ;; *) pass "$label" ;; esac; }
assert_eq() { local want="$1" got="$2" label="$3"; if [ "$want" = "$got" ]; then pass "$label"; else fail "$label (wanted [$want], got [$got])"; fi; }

HOME="$TMP/home"
mkdir -p "$HOME"
BIN="$TMP/bin"
mkdir -p "$BIN"
# CI and transient merge states may wait; record no real delay in this rig.
cat > "$BIN/sleep" <<'SLEEPEOF'
#!/usr/bin/env bash
exit 0
SLEEPEOF
chmod +x "$BIN/sleep"
SHIM_LOG="$TMP/shim.log"
: > "$SHIM_LOG"
for cmd in gh omp git; do
  cat > "$BIN/$cmd" <<EOF
#!/usr/bin/env bash
printf '%s\n' "$cmd \$*" >> "$SHIM_LOG"
echo "shim: unexpected live call: $cmd" >&2
exit 97
EOF
  chmod +x "$BIN/$cmd"
done

SCRATCH="$TMP/scratch"
JOB=JOB1
PR=42
REPO=owner/repo
mkdir -p "$SCRATCH/$JOB/worktree"
printf '%s\n' "$PR" > "$SCRATCH/$JOB/pr-number.txt"
printf '## Scope\nImprove metadata.\n\n## Evidence\nTests passed.\n' > "$SCRATCH/$JOB/pr-body.md"
printf 'Improve PR metadata\n' > "$SCRATCH/$JOB/row-title.txt"
printf '| JOB1 | **Improve PR metadata** Scope |\n' > "$SCRATCH/$JOB/brief-1.md"
BEFORE=$(find "$SCRATCH" -print | sort)

rc=0
out=$(PATH="$BIN:$PATH" "$SCRIPT" --dry-run --scratch "$SCRATCH" --repo "$REPO" "$JOB" 2>"$TMP/err") || rc=$?
assert_rc 0 "$rc" "dry-run exits 0"
assert_has "$out" "DRY-RUN" "dry-run prefixes planned commands"
assert_has "$out" "pr_body_edit.py" "dry-run names pr_body_edit.py"
assert_has "$out" "--append" "dry-run appends the rendered block"
assert_has "$out" "--render" "dry-run plans the receipt render"
assert_has "$out" "check-pr-optics.py" "dry-run plans the public-optics check"
assert_has "$out" "check-pr-optics.py --body" "dry-run plans the review-block check before the append"
assert_has "$out" "gh pr ready $PR --repo $REPO" "dry-run plans the READY flip with gh pr ready"
assert_has "$out" "review_receipts.py ready" "dry-run plans the READY gate (review_receipts.py ready)"
assert_has "$out" "roll-prepare-decisions.py" "dry-run plans decisions preflight"
assert_has "$out" "--check" "dry-run decisions preflight is read-only"
assert_has "$out" "/receipts $PR --repo $REPO" "dry-run binds the READY gate to the PR's repository"
assert_has "$out" "roll_land_required.py $REPO $PR" "dry-run plans the required-workflow read (merge-pr's selection)"
required_line=$(printf '%s\n' "$out" | grep -n "roll_land_required.py" | head -n 1 | cut -d: -f1) || required_line=""
append_at=$(printf '%s\n' "$out" | grep -n -- "--append" | head -n 1 | cut -d: -f1) || append_at=""
if [ -n "$required_line" ] && [ -n "$append_at" ] && [ "$required_line" -lt "$append_at" ]; then
  pass "dry-run plans the required-workflow read before the review-block post"
else
  fail "dry-run plans the required-workflow read before the review-block post (required [$required_line], append [$append_at])"
fi
gate_line=$(printf '%s\n' "$out" | grep -n "review_receipts.py ready" | head -n 1 | cut -d: -f1) || gate_line=""
append_line=$(printf '%s\n' "$out" | grep -n -- "--append" | head -n 1 | cut -d: -f1) || append_line=""
flip_line=$(printf '%s\n' "$out" | grep -n "gh pr ready" | head -n 1 | cut -d: -f1) || flip_line=""
if [ -n "$gate_line" ] && [ -n "$append_line" ] && [ -n "$flip_line" ] \
  && [ "$gate_line" -lt "$append_line" ] && [ "$append_line" -lt "$flip_line" ]; then
  pass "dry-run plans the READY gate before the review-block post and the flip"
else
  fail "dry-run plans the READY gate before the review-block post and the flip (gate [$gate_line], append [$append_line], flip [$flip_line])"
fi
assert_not_has "$out" "commit-tree" "dry-run plans no marker commit"
assert_not_has "$out" "push" "dry-run plans no push for the READY flip"
assert_has "$out" "head=<current PR head>" "dry-run MERGE-ASK names the current PR head"
assert_has "$out" "mergeStateStatus" "dry-run reads mergeStateStatus before CI"
assert_has "$out" "--runs-verdict" "dry-run plans merge-pr's direct-path verdict"
assert_has "$out" "--pin-identity" "dry-run plans the identity pin after the flip"
assert_has "$out" "--pinned" "dry-run binds each verdict to the identity pin"
assert_not_has "$out" "head_sha=" "dry-run plans no run snapshot before the flip"
assert_not_has "$out" "actions/" "dry-run reads no workflow catalog and no run list of its own"
assert_not_has "$out" "/timeline" "dry-run reads no READY event of its own"
assert_not_has "$out" "/activity" "dry-run never reads the repository activity feed"
assert_not_has "$out" "--runs-green" "dry-run plans no second run judge"
assert_has "$out" "MERGE-ASK:" "dry-run renders the MERGE-ASK line"
assert_has "$out" "$REPO #$PR" "dry-run MERGE-ASK names repo and PR"
assert_eq "" "$(cat "$SHIM_LOG")" "dry-run never invokes gh/omp/git"
AFTER=$(find "$SCRATCH" -print | sort)
assert_eq "$BEFORE" "$AFTER" "dry-run writes nothing under scratch"

: > "$SHIM_LOG"
rc=0
open_out=$(PATH="$BIN:$PATH" "$SCRIPT" --dry-run --open --scratch "$SCRATCH" --repo "$REPO" "$JOB" 2>"$TMP/open.err") || rc=$?
assert_rc 0 "$rc" "--open dry-run exits 0"
assert_has "$open_out" "push -u origin" "open dry-run plans git push"
assert_has "$open_out" "gh pr create" "open dry-run plans gh pr create"
assert_has "$open_out" "--draft" "open dry-run creates a draft"
assert_has "$open_out" "pr-body.md" "open dry-run uses pr-body.md"
assert_has "$open_out" "row\\ title\\ from\\ brief" "open dry-run names row title source"
assert_has "$open_out" "row-item.sh link-pr $JOB" "open dry-run plans PR admission"
assert_eq "" "$(cat "$SHIM_LOG")" "open dry-run never invokes gh/omp/git"
AFTER_OPEN=$(find "$SCRATCH" -print | sort)
assert_eq "$BEFORE" "$AFTER_OPEN" "open dry-run writes nothing under scratch"

rc=0
help_out=$("$SCRIPT" -h 2>"$TMP/help.err") || rc=$?
assert_rc 0 "$rc" "-h exits 0"
assert_has "$help_out" "usage:" "-h prints usage"
assert_has "$help_out" "--allow-merge-state" "-h documents --allow-merge-state"
assert_has "$help_out" "--ci-wait-min N" "-h documents --ci-wait-min"
assert_has "$help_out" "default 60" "-h names the 60-minute default wait bound"
assert_has "$help_out" "background" "-h says to run the flip run as one background call"
header_text=$(sed -n '1,/^set -euo pipefail/p' "$SCRIPT")
assert_has "$header_text" "--ci-wait-min" "the header comment names the wait bound option"
assert_has "$header_text" "one background call" "the header comment says a seat runs the flip run in the background"
for bad_wait in 0 -5 x 1.5 07; do
  : > "$SHIM_LOG"
  rc=0
  bad_wait_out=$(PATH="$BIN:$PATH" "$SCRIPT" --ci-wait-min "$bad_wait" --scratch "$SCRATCH" --repo "$REPO" "$JOB" 2>&1) || rc=$?
  assert_rc 2 "$rc" "--ci-wait-min $bad_wait exits 2"
  assert_has "$bad_wait_out" "usage:" "--ci-wait-min $bad_wait prints usage"
  assert_eq "" "$(cat "$SHIM_LOG")" "--ci-wait-min $bad_wait calls nothing"
done

# --- live path: PATH shims (never a real gh/omp/git) ---

HEAD_OID="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
STALE_OID="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
HEAD_REF="da/da8"
# The READY event the timeline shim reports; every fixture run below is
# created after it unless a test says otherwise.
READY_AT_FIXTURE="2026-09-17T00:00:00Z"

# The READY gate: a flip runs `review_receipts.py ready` on the head it read
# just before the flip, against <scratch>/receipts. That reader refuses a
# store under a temp root, and $TMP is under one. So every flip below runs a
# mirror of the toolkit: real copies of roll-land.sh ($SCRIPT) and the reader
# (from RECEIPT_SCRIPTS_UNDER_TEST when set, as scripts/tests/receipt_rig.py
# reads it), beside a receipt-temp-roots.txt naming only $TMP/lane-tmp, and
# links to every other file a run reads; TMPDIR is that lane-tmp. The store
# holds a clean two-family pair on HEAD_OID, in the runner's layout.
READER_SOURCE="${RECEIPT_SCRIPTS_UNDER_TEST:-$ROOT/scripts}"
LANE_TMP="$TMP/lane-tmp"
mkdir -m 700 "$LANE_TMP"
MIRROR="$TMP/toolkit"
mkdir -p "$MIRROR/scripts"
# The adapters part's lane-folders list, by the name the reader gives it.
LANE_FOLDERS=$(python3 -B -c 'import runpy, sys
print(runpy.run_path(sys.argv[1])["LANE_FOLDERS_FILE"])' "$READER_SOURCE/review_receipts.py") || LANE_FOLDERS=""
if [ -z "$LANE_FOLDERS" ]; then
  fail "the receipt reader names its lane-folders list"
  exit 1
fi
for entry in "$ROOT"/scripts/*; do
  case "${entry##*/}" in
    roll-land.sh|review_receipts.py|receipt-sandbox-roots.txt|receipt-temp-roots.txt|"$LANE_FOLDERS") ;;
    *) ln -s "$entry" "$MIRROR/scripts/${entry##*/}" ;;
  esac
done
cp "$SCRIPT" "$MIRROR/scripts/roll-land.sh"
cp "$READER_SOURCE/review_receipts.py" "$READER_SOURCE/receipt-sandbox-roots.txt" "$MIRROR/scripts/"
# The lane-folders list: copied when the source tree has it, skipped when it
# does not; the reader decides what a missing list means.
if [ -e "$READER_SOURCE/$LANE_FOLDERS" ] || [ -L "$READER_SOURCE/$LANE_FOLDERS" ]; then
  cp "$READER_SOURCE/$LANE_FOLDERS" "$MIRROR/scripts/"
fi
if [ -e "$READER_SOURCE/$LANE_FOLDERS" ] || [ -L "$READER_SOURCE/$LANE_FOLDERS" ]; then
  if [ -f "$MIRROR/scripts/$LANE_FOLDERS" ] && [ ! -L "$MIRROR/scripts/$LANE_FOLDERS" ]; then
    pass "the mirror holds the lane-folders list the source tree has"
  else
    fail "the mirror holds the lane-folders list the source tree has (no regular file [$LANE_FOLDERS])"
  fi
fi
cp "$READER_SOURCE/../guard-paths.json" "$MIRROR/guard-paths.json"
cp -R "$READER_SOURCE/../guard-paths.d" "$MIRROR/guard-paths.d"
printf '# test rig: the temp roots this copy refuses\n%s\n' "$LANE_TMP" > "$MIRROR/scripts/receipt-temp-roots.txt"
ln -s "$ROOT/skills" "$MIRROR/skills"
FLIP_SCRIPT="$MIRROR/scripts/roll-land.sh"
export TMPDIR="$LANE_TMP"
STORE="$SCRATCH/receipts"
mkdir -m 755 "$STORE"
: > "$STORE/review-run.index"
# write_receipt <lane> <served model> <head> <round>: one indexed receipt.
write_receipt() {
  python3 - "$STORE" "$PR" "$@" <<'PYEOF'
import hashlib, json, os, sys
store, pr, lane, model, head, round_number = sys.argv[1:]
doc = {"lane": lane, "served_model": model, "pr": int(pr), "pr_repo": "owner/repo",
       "reviewed_head": head, "round": int(round_number), "verdict": "approved",
       "open_bugs": 0, "result_path": "/dev/null", "tier": "guard"}
relative = "pr-%s-%s-r%s/review-run.json" % (pr, lane, round_number)
path = os.path.join(store, relative)
os.makedirs(os.path.dirname(path))
data = json.dumps(doc).encode("utf-8")
with open(path, "wb") as handle:
    handle.write(data)
fields = [hashlib.sha256(data).hexdigest(), relative, head, lane, round_number, pr, "-"]
with open(os.path.join(store, "review-run.index"), "a", encoding="utf-8") as handle:
    handle.write("\t".join(fields) + "\n")
PYEOF
}
write_receipt claude-empirical claude-opus-5-5 "$HEAD_OID" 1
write_receipt sol gpt-5.6-sol "$HEAD_OID" 1

# merge-pr's own reads of GitHub, made by review_receipts.py's
# post_ready_runs_green when roll_land_required.py --runs-green calls it:
# the runs on a head (GH_API_RUNS kept to that head, as GitHub's head_sha
# filter keeps them) and a run's jobs (GH_RUN_JOBS, as run view serves them).
# GitHub's run object carries its workflow's path and, once completed, its
# conclusion; a fixture run without them gets the path of its catalog entry
# in GH_API_WORKFLOWS and success.
MERGE_PR_READS="$TMP/merge-pr-reads.py"
cat > "$MERGE_PR_READS" <<'PYEOF'
import json, os, re, sys
endpoint = sys.argv[1]
jobs = re.fullmatch(r"repos/[^/]+/[^/]+/actions/runs/([0-9]+)/jobs\?per_page=100", endpoint)
if jobs:
    served = json.loads(os.environ.get("GH_RUN_JOBS") or "{}").get(jobs.group(1), [])
    print(json.dumps([{"jobs": served}]))
    raise SystemExit(0)
head = re.fullmatch(r"repos/[^/]+/[^/]+/actions/runs\?head_sha=([0-9a-f]{40})&per_page=100", endpoint)
if not head:
    sys.stderr.write("shim gh: unexpected merge-pr read %s\n" % endpoint)
    raise SystemExit(97)
workflows = {}
for page in json.loads(os.environ.get("GH_API_WORKFLOWS") or "[]"):
    for workflow in page.get("workflows") or []:
        if isinstance(workflow.get("path"), str):
            workflows[workflow.get("id")] = workflow
pages = []
for page in json.loads(os.environ.get("GH_API_RUNS") or "[]"):
    runs = []
    for run in page.get("workflow_runs") or []:
        if run.get("head_sha") != head.group(1):
            continue
        run = dict(run)
        workflow = workflows.get(run.get("workflow_id"), {})
        run.setdefault("path", workflow.get("path"))
        if "conclusion" not in run:
            run["conclusion"] = "success" if run.get("status") == "completed" else None
        run.setdefault("head_branch", os.environ["HEAD_REF"])
        run.setdefault("head_repository", {"full_name": "owner/repo"})
        run.setdefault("repository", {"full_name": "owner/repo"})
        runs.append(run)
    pages.append({"workflow_runs": runs})
print(json.dumps(pages))
PYEOF
export MERGE_PR_READS

write_gh_shim() {
  cat > "$BIN/gh" <<'GHEOF'
#!/usr/bin/env bash
printf '%s\n' "gh $*" >> "$SHIM_LOG"
cmd="$*"
# The PR state merge-pr.sh reads and the changed files of its comparison,
# read by roll_land_required.py before the flip: one file that every
# workflow with no paths filter runs on.
if [[ "$cmd" == "api graphql "* && "$cmd" == *"changedFiles"* ]]; then
  printf '{"data":{"repository":{"defaultBranchRef":{"name":"main"},"pullRequest":{"headRefOid":"%s","baseRefName":"main","baseRefOid":"%s","state":"OPEN","isDraft":true,"body":"","changedFiles":1}}}}\n' "$HEAD_OID" "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  exit 0
fi
if [[ "$cmd" == "api --jq "*"/compare/"* ]]; then
  printf '%s\n' '["scripts/roll-land.sh",null]'
  exit 0
fi
# GH_BODY_STATEFUL=1: a body edit is what later body reads serve
# (${SHIM_LOG}.body.current), unless the edited body holds
# GH_EDIT_DROP_PATTERN, which the shim records but never serves.
if [[ "$cmd" == *"--jq .body"* ]]; then
  if [ -n "${GH_BODY_STATEFUL:-}" ] && [ -e "${SHIM_LOG}.body.current" ]; then
    cat "${SHIM_LOG}.body.current"
  else
    printf '%s\n' "$GH_BODY"
  fi
  exit 0
fi
if [[ "$cmd" == *"run list"* ]]; then
  printf '%s\n' "${GH_RUNS_TRUNCATED:-$GH_RUNS}"
  exit 0
fi
if [[ "$cmd" == "pr ready"* ]]; then
  : > "${SHIM_LOG}.ready"
  exit 0
fi
# merge-pr's post_ready_runs_green, called by roll_land_required.py
# --runs-green before the MERGE-ASK, reads the runs on the head and each
# run's jobs itself ($MERGE_PR_READS serves both from the fixture).
if [ "$#" -eq 4 ] && [ "$1 $2 $3" = "api --paginate --slurp" ] && [[ "$4" == repos/*/actions/runs* ]]; then
  exec python3 "$MERGE_PR_READS" "$4"
fi
# merge-pr's identity query (roll_land_required.py --pin-identity, then every
# verdict call) and the head branch's pull requests (head_branch_problem):
# this pull request alone on HEAD_REF, in owner/repo.
if [[ "$cmd" == "api graphql "* ]]; then
  printf '{"data":{"repository":{"pullRequest":{"headRefName":"%s","labels":{"totalCount":0,"nodes":[]},"headRepository":{"nameWithOwner":"owner/repo"},"headRefOid":"%s"}}}}\n' "$HEAD_REF" "$HEAD_OID"
  exit 0
fi
if [[ "$cmd" == *"pulls?head="* ]]; then
  printf '[[{"number":42,"state":"open","closed_at":null,"head":{"ref":"%s"}}]]\n' "$HEAD_REF"
  exit 0
fi
if [[ "$cmd" == "api user" ]]; then
  printf '%s\n' '{"login":"builder"}'
  exit 0
fi
if [[ "$cmd" == *"api --paginate"* && "$cmd" == *"/pulls/"*"/commits"* ]]; then
  if [ -n "${GH_OPTICS_FAIL:-}" ]; then echo "shim gh: commits unavailable" >&2; exit 1; fi
  printf '%s\n' "${GH_COMMITS:-[[]]}"
  exit 0
fi
if [[ "$cmd" == *"api --paginate"* && "$cmd" == *"/comments"* ]]; then
  printf '%s\n' "${GH_COMMENTS:-[[]]}"
  exit 0
fi
# The PR timeline, read by merge-pr's READY reader: one ready_for_review
# event at the READY time.
if [[ "$cmd" == *"api --paginate"* && "$cmd" == *"/timeline"* ]]; then
  printf '[[{"event":"ready_for_review","created_at":"%s"}]]\n' "$READY_AT_FIXTURE"
  exit 0
fi
if [[ "$cmd" =~ run\ view\ ([0-9]+) ]]; then
  GH_RUN_ID="${BASH_REMATCH[1]}" python3 -c 'import json,os
data=json.loads(os.environ.get("GH_RUN_JOBS", "{}"))
print(json.dumps({"jobs": data.get(os.environ["GH_RUN_ID"], [])}))'
  exit 0
fi
if [[ "$cmd" == *"--json isDraft" ]]; then
  # GH_CONCURRENT_LINE (with GH_BODY_STATEFUL): the first time pr_body_edit.py
  # reads the draft state, another writer saves this line at the end of the
  # stored body, as a concurrent edit would while that read runs.
  if [ -n "${GH_CONCURRENT_LINE:-}" ] && [ -n "${GH_BODY_STATEFUL:-}" ] && [ ! -e "${SHIM_LOG}.concurrent" ]; then
    : > "${SHIM_LOG}.concurrent"
    [ -e "${SHIM_LOG}.body.current" ] || printf '%s' "$GH_BODY" > "${SHIM_LOG}.body.current"
    printf '\n%s\n' "$GH_CONCURRENT_LINE" >> "${SHIM_LOG}.body.current"
  fi
  printf '%s\n' '{"isDraft":true}'
  exit 0
fi
if [[ "$cmd" == *"pr view"* && "$cmd" == *"--json headRefOid"* ]]; then
  printf '%s\n' "$GH_VIEW"
  exit 0
fi
if [[ "$cmd" == *"pr view"* && "$cmd" == *"--json isDraft,headRefOid,headRefName" ]]; then
  # Draft with HEAD_OID before the flip; ready after it, with the head
  # GH_HEAD_AFTER_READY names when a test moves it across the flip.
  if [ -e "${SHIM_LOG}.ready" ]; then
    printf '{"isDraft":false,"headRefOid":"%s","headRefName":"%s"}\n' "${GH_HEAD_AFTER_READY:-$HEAD_OID}" "$HEAD_REF"
  else
    printf '{"isDraft":true,"headRefOid":"%s","headRefName":"%s"}\n' "$HEAD_OID" "$HEAD_REF"
  fi
  exit 0
fi
if [[ "$cmd" == *"pr view"* && "$cmd" == *"mergeStateStatus"* ]]; then
  printf '%s\n' "$GH_VIEW"
  exit 0
fi
if [[ "$cmd" == *"pr view"* && "$cmd" == *"--json body"* ]]; then
  if [ -n "${GH_BODY_STATEFUL:-}" ] && [ -e "${SHIM_LOG}.body.current" ]; then
    python3 -c 'import json,sys; print(json.dumps({"body": open(sys.argv[1], encoding="utf-8").read()}))' "${SHIM_LOG}.body.current"
  else
    python3 -c 'import json,os; print(json.dumps({"body": os.environ.get("GH_BODY","")}))'
  fi
  exit 0
fi
if [[ "$cmd" == *"pr edit"* ]]; then
  prev=""
  for arg in "$@"; do
    if [ "$prev" = "--body-file" ]; then
      if [ -n "${GH_EDIT_FAIL_PATTERN:-}" ] && grep -qF "$GH_EDIT_FAIL_PATTERN" "$arg"; then
        echo "shim gh: body edit refused" >&2
        exit 1
      fi
      edits=$(( $(cat "${SHIM_LOG}.nedits" 2>/dev/null || echo 0) + 1 ))
      printf '%s\n' "$edits" > "${SHIM_LOG}.nedits"
      cp "$arg" "${SHIM_LOG}.body.$edits"
      if [ -n "${GH_BODY_STATEFUL:-}" ] && { [ -z "${GH_EDIT_DROP_PATTERN:-}" ] || ! grep -qF "$GH_EDIT_DROP_PATTERN" "$arg"; }; then
        cp "$arg" "${SHIM_LOG}.body.current"
      fi
    fi
    prev="$arg"
  done
  exit 0
fi
if [[ "$cmd" == *"pr create"* ]]; then
  printf 'https://github.com/owner/repo/pull/42\n'
  exit 0
fi
if [[ "$cmd" == *"repo view"* ]]; then
  if [[ "$cmd" == *"visibility"* ]]; then printf '%s\n' "${GH_VISIBILITY:-PRIVATE}"; exit 0; fi
  printf '%s\n' '{"defaultBranchRef":{"name":"main"}}'
  exit 0
fi
echo "shim gh: unexpected [$cmd]" >&2
exit 97
GHEOF
  chmod +x "$BIN/gh"
}

write_git_shim() {
  cat > "$BIN/git" <<'GITEOF'
#!/usr/bin/env bash
printf '%s\n' "git $*" >> "$SHIM_LOG"
# roll_land_required.py and review_receipts.py read the row worktree under
# git's proof environment, which drops every GIT_* variable: the git
# directory, then the workflow files at the head: one workflow with no
# filter (it runs on every pull request) per path in GH_API_WORKFLOWS (a
# description of the head's workflow files; roll-land reads no workflow
# catalog), named as its entry names it.
if [ "${1:-}" = "-c" ] && [ "${2:-}" = "core.hooksPath=/dev/null" ]; then
  shift 2
  if [ "${1:-}" = "-C" ] && [ "${3:-} ${4:-}" = "rev-parse --absolute-git-dir" ]; then
    printf '%s/.git\n' "$2"
    exit 0
  fi
  if [ "${1:-}" = "--git-dir" ]; then
    shift 2
    exec python3 -c 'import json,os,sys
args=sys.argv[1:]
paths={}
for page in json.loads(os.environ.get("GH_API_WORKFLOWS") or "[]"):
    for workflow in page.get("workflows") or []:
        path=workflow.get("path")
        prefix=".github/workflows/"
        if isinstance(path, str) and path.startswith(prefix) and "/" not in path[len(prefix):] and path.endswith((".yml", ".yaml")):
            paths[path]=workflow.get("name")
if args[:2] == ["ls-tree", "-z"] and args[3:] == ["--", ".github/workflows/"]:
    for path in sorted(paths):
        sys.stdout.write("100644 blob %s\t%s\0" % ("0" * 40, path))
    raise SystemExit(0)
if args[:2] == ["ls-tree", "-z"] and args[3:] == ["--", ".github/workflows"]:
    if paths:
        sys.stdout.write("040000 tree %s\t.github/workflows\0" % ("0" * 40))
    raise SystemExit(0)
if args[:2] == ["cat-file", "blob"] and len(args) == 3 and args[2].split(":", 1)[-1] in paths:
    name=paths[args[2].split(":", 1)[-1]]
    title="name: %s\n" % json.dumps(name) if isinstance(name, str) else ""
    sys.stdout.write(title + "on:\n  pull_request:\n    types: [opened, synchronize, reopened, ready_for_review]\n")
    raise SystemExit(0)
if args[:2] == ["cat-file", "blob"] and len(args) == 3:
    raise SystemExit(128)
sys.stderr.write("shim git: unexpected proof read %r\n" % (args,))
raise SystemExit(97)' "$@"
  fi
  echo "shim git: unexpected [-c core.hooksPath=/dev/null $*]" >&2
  exit 97
fi
dir=""
while [ $# -gt 0 ]; do
  case "$1" in
    -C) dir="$2"; shift 2 ;;
    *) break ;;
  esac
done
# GIT_PROBE_REAL routes the workflow-file probe to real git in the row worktree.
if [ -n "${GIT_PROBE_REAL-}" ]; then
  case "${1:-} ${2:-}" in
    "cat-file -e"|"ls-tree "*|"rev-parse --verify")
      exec "$REAL_GIT" -C "$dir" "$@"
      ;;
  esac
fi
case "${1:-}" in
  symbolic-ref)
    printf 'refs/remotes/origin/main\n'
    exit 0
    ;;
  rev-list)
    printf '%s\n' "${GIT_REVLIST_COUNT:-1}"
    exit 0
    ;;
  status)
    printf '%s' "${GIT_PORCELAIN-}"
    exit 0
    ;;
  rev-parse)
    case "${2:-}" in
      HEAD)
        printf '%s\n' "$HEAD_OID"
        ;;
      *)
        exit 1
        ;;
    esac
    exit 0
    ;;
  ls-tree)
    # Every workflow file exists at the certified head.
    printf '%s\0' "${@: -1}"
    exit 0
    ;;
  diff)
    if [[ " $* " == *" --unified=0 "* ]]; then printf '%s' "${GIT_PATCH-}"; exit 0; fi
    printf '%s' "${GIT_DIFF_NAMES-}"
    exit 0
    ;;
  log)
    printf 'deadbeef msg\n'
    exit 0
    ;;
  branch)
    printf 'da/da8\n'
    exit 0
    ;;
  cat-file)
    # The workflow-file probe: the certified commit is in the object store.
    exit 0
    ;;
  push)
    exit 0
    ;;
  *)
    echo "shim git: unexpected [$*]" >&2
    exit 97
    ;;
esac
GITEOF
  chmod +x "$BIN/git"
}
write_gh_shim
write_git_shim

HARNESS=$'Harness: test\nBuilt-By: test\n'
GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","url":"https://github.com/owner/repo/pull/42","mergeStateStatus":"CLEAN"}' "$HEAD_OID" "$HEAD_REF")
GH_RUNS=$(printf '[{"databaseId":111,"status":"completed","headSha":"%s","workflowName":"CI","createdAt":"2026-09-18T12:00:00Z"},{"databaseId":301,"status":"completed","headSha":"%s","workflowName":"CI","createdAt":"2026-09-18T12:01:00Z"},{"databaseId":302,"status":"completed","headSha":"%s","workflowName":"CI","createdAt":"2026-09-18T12:02:00Z"},{"databaseId":401,"status":"completed","headSha":"%s","workflowName":"Security","createdAt":"2026-09-18T12:03:00Z"},{"databaseId":402,"status":"completed","headSha":"%s","workflowName":"Security","createdAt":"2026-09-18T12:04:00Z"}]' "$STALE_OID" "$HEAD_OID" "$HEAD_OID" "$HEAD_OID" "$HEAD_OID")
GH_API_WORKFLOWS='[{"total_count":2,"workflows":[{"id":10,"name":"CI","state":"active","path":".github/workflows/ci.yml"},{"id":20,"name":"Security","state":"active","path":".github/workflows/security.yml"}]}]'
GH_API_RUNS=$(printf '[{"total_count":5,"workflow_runs":[{"id":111,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:00:00Z"},{"id":301,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:01:00Z"},{"id":302,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:02:00Z"},{"id":401,"workflow_id":20,"status":"completed","event":"pull_request","head_sha":"%s","name":"Security","created_at":"2026-09-18T12:03:00Z"},{"id":402,"workflow_id":20,"status":"completed","event":"pull_request","head_sha":"%s","name":"Security","created_at":"2026-09-18T12:04:00Z"}]}]' "$STALE_OID" "$HEAD_OID" "$HEAD_OID" "$HEAD_OID" "$HEAD_OID")
GH_RUN_JOBS='{"301":[{"name":"skills test suites","conclusion":"success"}],"302":[{"name":"skills test suites","conclusion":"success"}],"401":[{"name":"security suites","conclusion":"success"}],"402":[{"name":"security suites","conclusion":"success"}]}'
export HEAD_OID HEAD_REF READY_AT_FIXTURE GH_VIEW GH_RUNS GH_API_WORKFLOWS GH_API_RUNS GH_RUN_JOBS SHIM_LOG
# The public-optics check reads a fixture list, never the machine's own.
export PUBLIC_OPTICS_PATTERNS="$ROOT/scripts/tests/fixtures/public-optics/patterns.tsv"

# The READY path reads the row's builder and decision facts from its ledger
# item (row-item.sh facts), never from the PR body. Each row the flips below
# use has an item in a ledger under $TMP, never the home ledger: one builder
# fact, the decisions-none note and a matching pr link. ledger_rows <db> <row>...
# writes them with the real helper.
ledger_rows() {
  local db="$1" row
  shift
  mkdir -p "$(dirname "$db")"
  for row in "$@"; do
    LEDGER_DB="$db" "$ROOT/scripts/row-item.sh" ensure "$row" --title "row $row" --source "row:$row" --harness test --agent fixture >/dev/null
    if [ -z "${LEDGER_NO_BUILDER:-}" ]; then
      LEDGER_DB="$db" "$ROOT/scripts/row-item.sh" builder "$row" --round 1 --built-by claude-opus-5-5 --harness-label claude --harness test --agent fixture >/dev/null
    fi
    LEDGER_DB="$db" "$ROOT/scripts/row-item.sh" decisions-none "$row" --harness test --agent fixture >/dev/null
    mkdir -p "$SCRATCH/$row"
    printf '## Decisions\nnone — no material decision this build\n' > "$SCRATCH/$row/decision-return.md"
    LEDGER_DB="$db" "$ROOT/scripts/row-item.sh" decisions-propose "$row" --head "$HEAD_OID" --value "none — no material decision this build (builder-attested, transcribed 2026-09-16)" --harness test --agent fixture >/dev/null
    LEDGER_HARNESS=test python3 "$ROOT/scripts/ledger" --db "$db" link "$row" --rel pr --target "https://github.com/$REPO/pull/$PR" >/dev/null
  done
}
LEDGER_DB="$TMP/ledger/ledger.db"
ledger_rows "$LEDGER_DB" "$JOB" JOB-CLAUDE
export LEDGER_DB

run_land() {
  local body="$1"
  shift
  export GH_BODY="$body"
  : > "$SHIM_LOG"
  rm -f "${SHIM_LOG}.ready" "$SCRATCH/$JOB/ready-baseline.json" "${SHIM_LOG}.body.current"
  rc=0
  land_out=$(PATH="$BIN:$PATH" GH_BODY="$body" GH_VIEW="$GH_VIEW" GH_RUNS="$GH_RUNS" GH_RUN_JOBS="$GH_RUN_JOBS" SHIM_LOG="$SHIM_LOG" \
    GH_API_WORKFLOWS="$GH_API_WORKFLOWS" GH_API_RUNS="$GH_API_RUNS" \
    "$FLIP_SCRIPT" --ci-wait-min 1 --scratch "$SCRATCH" --repo "$REPO" "$@" "$JOB" 2>"$TMP/land.err") || rc=$?
  land_err=$(cat "$TMP/land.err")
}

# F1 accept: header + none line (canonical attested-empty)
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
assert_rc 0 "$rc" "F1 header+none accepts"
assert_has "$land_out" "MERGE-ASK:" "F1 header+none reaches MERGE-ASK"
assert_has "$land_out" "run=302 (CI)" "post-flip fixture selects the newest successful CI run"
assert_not_has "$land_out" "run=301" "post-flip fixture does not select an older successful CI run"
assert_has "$land_out" "run=402 (Security)" "each workflow selects its own newest successful run"
assert_not_has "$land_out" "run=401" "each workflow ignores its own older successful run"
# The READY flip is gh pr ready alone: no commit is created or pushed, and the
# MERGE-ASK names the head read before the flip (the reviewed sha).
flip_log=$(cat "$SHIM_LOG")
assert_has "$flip_log" "gh pr ready $PR --repo $REPO" "READY flip marks the PR ready with gh pr ready"
assert_not_has "$flip_log" " push " "READY flip pushes no commit"
assert_not_has "$flip_log" "commit-tree" "READY flip creates no commit"
assert_not_has "$flip_log" "update-ref" "READY flip moves no ref"
assert_has "$land_out" "MERGE-ASK: $REPO #$PR head=$HEAD_OID run=302 (CI)" "MERGE-ASK names the head read before the flip"
MERGE_PR_PATH="$(CDPATH='' cd -- "$MIRROR/scripts" && pwd)/merge-pr.sh"
MERGE_PR_LINE="roll-land: next: $MERGE_PR_PATH https://github.com/$REPO/pull/$PR $HEAD_OID --receipts $STORE --items $JOB"
assert_has "$land_err" "$MERGE_PR_LINE" "certification prints the complete item-bound merge-pr line on stderr"
assert_eq "1" "$(printf '%s\n' "$land_err" | grep -Fxc "$MERGE_PR_LINE")" "certification prints the merge-pr line exactly once"
assert_not_has "$land_out" "roll-land: next:" "the merge-pr line never reaches stdout"
cleanup_text=$(cat "$SCRATCH/cleanup.log")
assert_has "$cleanup_text" "$MERGE_PR_LINE" "the item-bound merge-pr line is recorded in cleanup.log"
assert_eq "1" "$(printf '%s\n' "$cleanup_text" | grep -Fc "$MERGE_PR_LINE")" "cleanup.log records the merge-pr line exactly once"
last_merge_ask_at=$(printf '%s\n' "$cleanup_text" | grep -n 'MERGE-ASK:' | tail -n 1 | cut -d: -f1)
merge_line_at=$(printf '%s\n' "$cleanup_text" | grep -nF "$MERGE_PR_LINE" | cut -d: -f1)
if [ -n "$last_merge_ask_at" ] && [ -n "$merge_line_at" ] && [ "$merge_line_at" -gt "$last_merge_ask_at" ]; then
  pass "cleanup.log records the merge-pr line after every MERGE-ASK"
else
  fail "cleanup.log records the merge-pr line after every MERGE-ASK (last ask [$last_merge_ask_at], merge line [$merge_line_at])"
fi
assert_eq "{\"ready_head\": \"$HEAD_OID\"}" "$(cat "$SCRATCH/$JOB/ready-baseline.json")" "READY baseline records the flipped head, for display only"

# The row id is the item id. A derived name (rm-<id>) names no row in
# row-item's grammar (merge-pr's shared one), so the READY path reads no facts
# for it and refuses before anything is posted.
saved_job="$JOB"
BAD_JOB="rm-$JOB"
cp -R "$SCRATCH/$JOB" "$SCRATCH/$BAD_JOB"
JOB="$BAD_JOB"
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
assert_rc 2 "$rc" "an invalid item id is refused before the flip"
assert_has "$land_err" "refuse: roll_land_item_facts_unreadable: row-item.sh facts exited 2: row_item_bad_label id;" "an invalid item id is refused by row-item's grammar"
assert_eq "" "$(cat "$SHIM_LOG")" "an invalid item id reads and posts nothing on GitHub"
assert_not_has "$land_out" "MERGE-ASK:" "an invalid item id never reaches MERGE-ASK"
JOB="$saved_job"

# A row id holding the item list's separator would name two items. No row
# label holds a comma, so row-item refuses the read and the READY path stops
# before anything is posted: no flip, no merge line, no --items value.
LIST_JOB="$JOB,OTHER"
cp -R "$SCRATCH/$JOB" "$SCRATCH/$LIST_JOB"
JOB="$LIST_JOB"
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
assert_rc 2 "$rc" "a comma-joined row id is refused before the flip"
assert_has "$land_err" "refuse: roll_land_item_facts_unreadable: row-item.sh facts exited 2: row_item_bad_label" "a comma-joined row id is refused by row-item's grammar"
assert_eq "" "$(cat "$SHIM_LOG")" "a comma-joined row id reads and posts nothing on GitHub"
assert_not_has "$land_err" "--items" "a comma-joined row id never reaches an --items value"
JOB="$saved_job"

# The final PR URL must be the URL built from --repo and the PR number. An
# absent or different URL keeps certification but suppresses the merge line.
saved_merge_line_view="$GH_VIEW"
GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","mergeStateStatus":"CLEAN"}' "$HEAD_OID" "$HEAD_REF")
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
assert_rc 0 "$rc" "an unreadable final PR URL does not revoke certification"
assert_has "$land_err" "roll-land: finding: roll_land_merge_line_url_invalid: final PR URL is unreadable" "an unreadable final PR URL is refused by name"
assert_not_has "$land_err" "roll-land: next:" "an unreadable final PR URL suppresses the merge-pr line"
GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","url":"https://github.com/other/repo/pull/42","mergeStateStatus":"CLEAN"}' "$HEAD_OID" "$HEAD_REF")
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
assert_rc 0 "$rc" "a mismatched final PR URL does not revoke certification"
assert_has "$land_err" "roll-land: finding: roll_land_merge_line_url_invalid: expected https://github.com/$REPO/pull/$PR, got https://github.com/other/repo/pull/42" "a mismatched final PR URL is refused by name"
assert_not_has "$land_err" "roll-land: next:" "a mismatched final PR URL suppresses the merge-pr line"
GH_VIEW="$saved_merge_line_view"

# The READY gate: with no store, nothing is posted or flipped.
mv "$STORE" "$STORE.held"
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
assert_rc 2 "$rc" "READY gate: a missing receipt store refuses"
assert_has "$land_err" "refuse: roll_land_reviews_not_clean: receipt_store_missing: $STORE" "READY gate: the refusal names the reader's reason"
assert_not_has "$(cat "$SHIM_LOG")" "pr edit" "READY gate: a refusal posts no review block"
assert_not_has "$(cat "$SHIM_LOG")" "pr ready" "READY gate: a refusal never flips the PR"
assert_not_has "$land_out" "MERGE-ASK:" "READY gate: a refusal never reaches MERGE-ASK"
assert_not_has "$land_err" "roll-land: next:" "READY gate: a refusal never prints a merge-pr line"
mv "$STORE.held" "$STORE"

# L1, the Sol refusal pair (owner election of 2026-11-20): when the READY gate
# passes on it (`families=claude sol_refused`), roll-land prints the body line
# with `review_receipts.py sol-refused-line` and writes it into the body
# through pr_body_edit.py, before the review block and before the flip.
# write_sol_refusal_pair <head>: a tiered Claude receipt and the crashed
# receipt of a Sol round refused twice, both on <head> and indexed.
write_sol_refusal_pair() {
  python3 - "$STORE" "$PR" "$1" <<'PYEOF'
import hashlib, json, os, sys
store, pr, head = sys.argv[1:]
def put(relative, doc):
    path = os.path.join(store, relative)
    os.makedirs(os.path.dirname(path))
    data = json.dumps(doc).encode("utf-8")
    with open(path, "wb") as handle:
        handle.write(data)
    fields = [hashlib.sha256(data).hexdigest(), relative, head, doc["lane"], "1", pr, "-"]
    with open(os.path.join(store, "review-run.index"), "a", encoding="utf-8") as handle:
        handle.write("\t".join(fields) + "\n")
base = {"pr": int(pr), "pr_repo": "owner/repo", "reviewed_head": head, "round": 1}
put("pr-%s-claude-empirical-r1/review-run.json" % pr, dict(
    base, lane="claude-empirical", served_model="claude-opus-5-5", verdict="approved",
    open_bugs=0, result_path="/dev/null", tier="guard"))
attempts = [
    {"brief": "original", "brief_path": "/s/b1", "brief_sha256": "1" * 64,
     "events_path": "/s/e1", "events_sha256": "2" * 64},
    {"brief": "rephrased", "brief_path": "/s/b2", "brief_sha256": "3" * 64,
     "events_path": "/s/e2", "events_sha256": "4" * 64},
]
put("pr-%s-sol-r1/review-run.json" % pr, dict(
    base, lane="sol", served_model=None, verdict="crashed", open_bugs=None, result_path=None,
    failure={"reason": "review_run_sol_refused_twice: code=cyber_policy", "exit_code": 1,
             "log_path": "/s/l", "raw_output_path": "/s/e2"},
    refusal={"schema": "sol-refusal/v1", "code": "cyber_policy", "attempts": attempts}))
PYEOF
}
mv "$STORE" "$STORE.pair"
mkdir -m 755 "$STORE"
: > "$STORE/review-run.index"
write_sol_refusal_pair "$HEAD_OID"
SOL_EVENTS_1="2222222222222222222222222222222222222222222222222222222222222222"
SOL_EVENTS_2="4444444444444444444444444444444444444444444444444444444444444444"
SOL_LINE="Sol review refused twice: the provider refused the Sol review of head $HEAD_OID with code cyber_policy on the original brief (events sha256 $SOL_EVENTS_1) and again on the rephrased brief (events sha256 $SOL_EVENTS_2), so under the owner election of 2026-11-20 the fresh-context Claude review is the whole gate for this pull request."
# Roll-land reads the body back after writing the line, so the shim serves
# each edit to later reads for the L1 and L2 runs.
export GH_BODY_STATEFUL=1
# The derived line names the Sol review by the lane's name, and the fixture
# pattern list flags that name as a model codename, so the whole-body optics
# check, which now reads the body with the line in it, would refuse every
# run here. These runs use the fixture list without that one row; the line's
# wording against a list that flags the name is reported with this change.
saved_optics_patterns="$PUBLIC_OPTICS_PATTERNS"
SOL_OPTICS_PATTERNS="$TMP/optics-without-lane-name.tsv"
grep -vF '])Sol([' "$saved_optics_patterns" > "$SOL_OPTICS_PATTERNS" || true
assert_eq "$(( $(wc -l < "$saved_optics_patterns") - 1 ))" "$(( $(wc -l < "$SOL_OPTICS_PATTERNS") ))" "L1 the optics list for these runs drops exactly the lane-name row"
export PUBLIC_OPTICS_PATTERNS="$SOL_OPTICS_PATTERNS"
rm -f "${SHIM_LOG}.nedits" "${SHIM_LOG}".body.*
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
assert_rc 0 "$rc" "L1 the Sol refusal pair flips: $land_err"
assert_has "$land_out" "MERGE-ASK: $REPO #$PR head=$HEAD_OID" "L1 the Sol refusal pair reaches MERGE-ASK"
assert_eq "2" "$(cat "${SHIM_LOG}.nedits" 2>/dev/null || echo 0)" "L1 posts two body edits: the line, then the review block"
assert_has "$(cat "${SHIM_LOG}.body.1" 2>/dev/null)" "$SOL_LINE" "L1 the first body edit carries the derived line"
assert_eq "1" "$(grep -cxF "$SOL_LINE" "${SHIM_LOG}.body.1" 2>/dev/null || echo 0)" "L1 the line stands on a line of its own"
assert_has "$(cat "${SHIM_LOG}.body.2" 2>/dev/null)" "## Review" "L1 the second body edit carries the rendered review"
l1_edit=$(grep -n "pr edit" "$SHIM_LOG" | head -n 1 | cut -d: -f1) || l1_edit=""
l1_flip=$(grep -n "pr ready" "$SHIM_LOG" | head -n 1 | cut -d: -f1) || l1_flip=""
if [ -n "$l1_edit" ] && [ -n "$l1_flip" ] && [ "$l1_edit" -lt "$l1_flip" ]; then
  pass "L1 the line is written before the flip"
else
  fail "L1 the line is written before the flip (edit line [$l1_edit], flip line [$l1_flip])"
fi
# A body edit that fails refuses before the flip, naming pr_body_edit.py's exit.
rm -f "${SHIM_LOG}.nedits" "${SHIM_LOG}".body.*
export GH_EDIT_FAIL_PATTERN="Sol review refused twice"
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
unset GH_EDIT_FAIL_PATTERN
assert_rc 2 "$rc" "L1 a failed line edit refuses"
assert_has "$land_err" "refuse: roll_land_sol_refused_line_unwritten: pr_body_edit.py exited 1" "L1 a failed line edit is refused by name"
assert_not_has "$(cat "$SHIM_LOG")" "pr ready" "L1 a failed line edit never flips the PR"
# L1: a `ready` line that ends ` sol_refused` but is not exactly
# `ok ready head=<head> families=claude sol_refused` refuses with nothing
# posted or flipped. The real reader never prints one, so the mirror's reader
# answers `ready` with such a line for this one run; every other command runs
# the real reader.
cp "$MIRROR/scripts/review_receipts.py" "$MIRROR/scripts/review_receipts_real.py"
cat > "$MIRROR/scripts/review_receipts.py" <<'PYEOF'
import os, runpy, sys
if sys.argv[1:2] == ["ready"]:
    print("ok ready head=%s families=claude,gpt sol_refused" % sys.argv[2])
    raise SystemExit(0)
sys.argv[0] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "review_receipts_real.py")
runpy.run_path(sys.argv[0], run_name="__main__")
PYEOF
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
mv "$MIRROR/scripts/review_receipts_real.py" "$MIRROR/scripts/review_receipts.py"
assert_rc 2 "$rc" "L1 an unexpected sol_refused READY line refuses"
assert_has "$land_err" "refuse: roll_land_reviews_not_clean: unexpected READY gate line: ok ready head=$HEAD_OID families=claude,gpt sol_refused" "L1 an unexpected sol_refused READY line is refused by name"
assert_not_has "$(cat "$SHIM_LOG")" "pr edit" "L1 an unexpected sol_refused READY line posts nothing"
assert_not_has "$(cat "$SHIM_LOG")" "pr ready" "L1 an unexpected sol_refused READY line never flips the PR"
# L2: the line goes at the top of the body, above whatever stops merge-pr.sh's
# gate from reading on (review_receipts.visible_lines), is read back among the
# visible lines before the flip, and is not written again when that exact line
# is already visible. An earlier HTML comment, or an earlier backticked
# placeholder, would each hide a line appended at the end.
l2_visible() {
  python3 -I -c 'import importlib.util,sys
spec = importlib.util.spec_from_file_location("l2_reader", sys.argv[1])
reader = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(reader)
body = open(sys.argv[2], encoding="utf-8").read()
print(sum(1 for line in reader.visible_lines(body) if line == sys.argv[3]))' "$MIRROR/scripts/review_receipts.py" "$1" "$SOL_LINE" 2>/dev/null || echo unreadable
}
l2_records="## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)"
for l2_case in comment placeholder; do
  case "$l2_case" in
    comment) l2_lead="<!-- reviewer notes stay below this line -->" ;;
    placeholder) l2_lead='Next: run merge-pr.sh with `<head>` once CI is green.' ;;
  esac
  rm -f "${SHIM_LOG}.nedits" "${SHIM_LOG}".body.*
  run_land "${l2_lead}
${l2_records}
${HARNESS}"
  assert_rc 0 "$rc" "L2 a body with an earlier $l2_case flips: $land_err"
  assert_eq "$SOL_LINE" "$(head -n 1 "${SHIM_LOG}.body.1" 2>/dev/null)" "L2 the line is written at the top, above an earlier $l2_case"
  assert_eq "1" "$(l2_visible "${SHIM_LOG}.body.current")" "L2 the body read at merge holds the line once among its visible lines, above an earlier $l2_case"
  l2_edit=$(grep -n "pr edit" "$SHIM_LOG" | head -n 1 | cut -d: -f1) || l2_edit=""
  l2_flip=$(grep -n "pr ready" "$SHIM_LOG" | head -n 1 | cut -d: -f1) || l2_flip=""
  if [ -n "$l2_edit" ] && [ -n "$l2_flip" ] && [ "$l2_edit" -lt "$l2_flip" ]; then
    pass "L2 the line is written before the flip, above an earlier $l2_case"
  else
    fail "L2 the line is written before the flip, above an earlier $l2_case (edit line [$l2_edit], flip line [$l2_flip])"
  fi
done
# A body that does not hold the line when read back refuses before the flip,
# with no review block posted.
rm -f "${SHIM_LOG}.nedits" "${SHIM_LOG}".body.*
export GH_EDIT_DROP_PATTERN="Sol review refused twice"
run_land "${l2_records}
${HARNESS}"
unset GH_EDIT_DROP_PATTERN
assert_rc 2 "$rc" "L2 a line not read back among the visible lines refuses"
assert_has "$land_err" "refuse: roll_land_sol_refused_line_hidden: " "L2 a line not read back among the visible lines is refused by name"
assert_not_has "$(cat "$SHIM_LOG")" "pr ready" "L2 a line not read back among the visible lines never flips the PR"
assert_eq "1" "$(cat "${SHIM_LOG}.nedits" 2>/dev/null || echo 0)" "L2 a line not read back among the visible lines posts no review block"
# Idempotence: a body whose visible lines already hold the exact line gets
# no second copy; the one edit is the review block.
rm -f "${SHIM_LOG}.nedits" "${SHIM_LOG}".body.*
run_land "${SOL_LINE}

${l2_records}
${HARNESS}"
assert_rc 0 "$rc" "L2 a body already holding the visible line flips: $land_err"
assert_eq "1" "$(cat "${SHIM_LOG}.nedits" 2>/dev/null || echo 0)" "L2 a line already visible is not written again: one edit, the review block"
assert_has "$(cat "${SHIM_LOG}.body.1" 2>/dev/null)" "## Review" "L2 the one edit of a body already holding the line is the rendered review"
assert_eq "1" "$(grep -cxF "$SOL_LINE" "${SHIM_LOG}.body.current" 2>/dev/null || echo 0)" "L2 a rerun leaves one copy of the line in the body"
# L3: a decision line another writer saves while pr_body_edit.py reads the
# draft state, after roll-land's own body read, stays in the body; the
# derived line still goes first and is visible once.
L3_LINE="Decision: keep the retry bound at three (saved while the line was written)"
rm -f "${SHIM_LOG}.nedits" "${SHIM_LOG}".body.* "${SHIM_LOG}.concurrent"
export GH_CONCURRENT_LINE="$L3_LINE"
run_land "${l2_records}
${HARNESS}"
unset GH_CONCURRENT_LINE
assert_rc 0 "$rc" "L3 a body edited during the draft-state read flips: $land_err"
assert_eq "1" "$(grep -cxF "$L3_LINE" "${SHIM_LOG}.body.current" 2>/dev/null || echo 0)" "L3 the body read at merge keeps the line saved during the draft-state read"
assert_eq "$SOL_LINE" "$(head -n 1 "${SHIM_LOG}.body.current" 2>/dev/null)" "L3 the derived line stays first in the body read at merge"
assert_eq "1" "$(l2_visible "${SHIM_LOG}.body.current")" "L3 the derived line is among the visible lines once"
rm -f "${SHIM_LOG}.concurrent"
unset GH_BODY_STATEFUL
export PUBLIC_OPTICS_PATTERNS="$saved_optics_patterns"
mv "$STORE" "$STORE.sol"
mv "$STORE.pair" "$STORE"

# Merge-state gate: anything but CLEAN is refused, unless named. It is read
# with the final head just before the MERGE-ASK, once CI on the flipped head
# has finished, because a branch that requires checks reads BLOCKED while CI
# runs.
assert_merge_state_judged_after_ci() {
  local label="$1" first_runs last_view
  # The first poll's verdict reads the runs; the merge state judged is the
  # final view's, read after the wait (the final verdict call follows it).
  first_runs=$(grep -n 'actions/runs?head_sha=' "$SHIM_LOG" | head -n 1 | cut -d: -f1 || true)
  last_view=$(grep -n 'mergeStateStatus' "$SHIM_LOG" | tail -n 1 | cut -d: -f1 || true)
  if [ -n "$first_runs" ] && [ -n "$last_view" ] && [ "$last_view" -gt "$first_runs" ]; then
    pass "$label"
  else
    fail "$label (first CI read at line ${first_runs:-none}, last merge-state read at line ${last_view:-none})"
  fi
}
NOT_CERTIFIED_LINE="roll-land: not certified: PR $PR is ready, and only the run that flips it ready certifies. Fix: gh pr ready $PR --repo $REPO --undo, then rerun roll-land"
saved_view="$GH_VIEW"
for blocked_state in CONFLICTING BEHIND DIRTY BLOCKED; do
  GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","url":"https://github.com/owner/repo/pull/42","mergeStateStatus":"%s"}' "$HEAD_OID" "$HEAD_REF" "$blocked_state")
  run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
  assert_rc 2 "$rc" "$blocked_state merge state is refused"
  assert_has "$land_err" "merge state $blocked_state" "$blocked_state refusal names the state"
  assert_not_has "$land_out" "MERGE-ASK:" "$blocked_state never reaches MERGE-ASK"
  assert_not_has "$land_err" "roll-land: next:" "$blocked_state never prints a merge-pr line"
  assert_has "$land_err" "$NOT_CERTIFIED_LINE" "$blocked_state refusal prints the reflip fix"
  assert_merge_state_judged_after_ci "$blocked_state is judged once CI has finished"
done
GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","url":"https://github.com/owner/repo/pull/42","mergeStateStatus":"UNKNOWN"}' "$HEAD_OID" "$HEAD_REF")
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
assert_rc 2 "$rc" "UNKNOWN merge state is refused"
assert_has "$land_err" "merge state UNKNOWN" "UNKNOWN refusal names the state"
assert_has "$land_err" "retry" "UNKNOWN refusal hints retry"
assert_has "$land_err" "$NOT_CERTIFIED_LINE" "UNKNOWN refusal prints the reflip fix"
assert_merge_state_judged_after_ci "UNKNOWN is judged once CI has finished"
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}" --allow-merge-state UNKNOWN
assert_rc 2 "$rc" "UNKNOWN is refused even when named as an override"
assert_has "$land_err" "retry" "overridden UNKNOWN still hints retry"
GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","url":"https://github.com/owner/repo/pull/42","mergeStateStatus":"HAS_HOOKS"}' "$HEAD_OID" "$HEAD_REF")
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
assert_rc 2 "$rc" "HAS_HOOKS without override is refused"
assert_has "$land_err" "merge state HAS_HOOKS" "HAS_HOOKS refusal names the state"
assert_merge_state_judged_after_ci "HAS_HOOKS without override is judged once CI has finished"
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}" --allow-merge-state HAS_HOOKS,UNSTABLE
assert_rc 0 "$rc" "HAS_HOOKS proceeds when named"
assert_has "$land_out" "MERGE-ASK:" "HAS_HOOKS override reaches MERGE-ASK"
GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","url":"https://github.com/owner/repo/pull/42","mergeStateStatus":"UNSTABLE"}' "$HEAD_OID" "$HEAD_REF")
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}" --allow-merge-state HAS_HOOKS
assert_rc 2 "$rc" "UNSTABLE is refused when not named"
assert_has "$land_err" "merge state UNSTABLE" "unnamed UNSTABLE names the state"
run_land "## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}" --allow-merge-state HAS_HOOKS,UNSTABLE
assert_rc 0 "$rc" "UNSTABLE proceeds when named"
assert_has "$land_out" "MERGE-ASK:" "UNSTABLE override reaches MERGE-ASK"
GH_VIEW="$saved_view"
# Glob mergeStateStatus values must not fail-open via case-pattern matching.
glob_body="## Decision records
none — no material decision this build (builder-attested, transcribed 2026-09-16)
${HARNESS}"
for glob_state in '*' '?*' '[A-Z]*' 'CLEAN*'; do
  GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","url":"https://github.com/owner/repo/pull/42","mergeStateStatus":"%s"}' "$HEAD_OID" "$HEAD_REF" "$glob_state")
  run_land "$glob_body"
  assert_rc 2 "$rc" "glob merge state $glob_state with empty allow list is refused"
  assert_not_has "$land_out" "MERGE-ASK:" "glob $glob_state empty allow never reaches MERGE-ASK"
  run_land "$glob_body" --allow-merge-state HAS_HOOKS
  assert_rc 2 "$rc" "glob merge state $glob_state with non-matching allow list is refused"
  assert_not_has "$land_out" "MERGE-ASK:" "glob $glob_state non-matching allow never reaches MERGE-ASK"
done
GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","url":"https://github.com/owner/repo/pull/42","mergeStateStatus":"HAS_HOOKS"}' "$HEAD_OID" "$HEAD_REF")
run_land "$glob_body" --allow-merge-state HAS_HOOKS
assert_rc 0 "$rc" "named merge state still passes after glob refusals"
assert_has "$land_out" "MERGE-ASK:" "named HAS_HOOKS still reaches MERGE-ASK"
GH_VIEW="$saved_view"
run_land "$glob_body"
assert_rc 0 "$rc" "CLEAN still passes after glob refusals"
assert_has "$land_out" "MERGE-ASK:" "CLEAN still reaches MERGE-ASK"


# F1 accept: colon-prefixed literal
run_land "Decision records: none — no material decision this build
${HARNESS}"
assert_rc 0 "$rc" "F1 colon form accepts"
assert_has "$land_out" "MERGE-ASK:" "F1 colon form reaches MERGE-ASK"
assert_has "$land_out" "run=302 (CI)" "F3 colon form still picks the newest successful headSha run"

# No same-SHA workflow run may be reported until its suites job has a terminal,
# non-skipped conclusion. This fixture combines draft-diet and in-progress runs.
saved_runs="$GH_RUNS"
saved_api_workflows="$GH_API_WORKFLOWS"
saved_api_runs="$GH_API_RUNS"
saved_jobs="$GH_RUN_JOBS"

# A required workflow's name (its `name:` at the head) reaches the MERGE-ASK
# line. Every ASCII control must fail closed before a verdict row or
# MERGE-ASK can escape.
for hostile_case in \
  'newline|CI\nInjected' \
  'carriage return|CI\rInjected' \
  'tab|CI\tInjected' \
  'escape|CI\u001bInjected'
do
  hostile_label="${hostile_case%%|*}"
  hostile_name="${hostile_case#*|}"
  GH_API_WORKFLOWS=$(printf '[{"total_count":1,"workflows":[{"id":10,"name":"%s","state":"active","path":".github/workflows/ci.yml"}]}]' "$hostile_name")
  GH_API_RUNS=$(printf '[{"total_count":1,"workflow_runs":[{"id":491,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:00:00Z"}]}]' "$HEAD_OID")
  GH_RUN_JOBS='{"491":[{"name":"skills test suites","conclusion":"success"}]}'
  run_land "## Decision records
none — no material decision this build
${HARNESS}"
  assert_rc 7 "$rc" "workflow name with $hostile_label exits 7"
  assert_has "$land_err" "roll_land_workflow_control_character" "workflow name with $hostile_label fails safely"
  assert_not_has "$land_out" "MERGE-ASK:" "workflow name with $hostile_label suppresses every merge ask"
done
GH_RUNS="$saved_runs"
GH_API_WORKFLOWS="$saved_api_workflows"
GH_API_RUNS="$saved_api_runs"
GH_RUN_JOBS="$saved_jobs"

# A run counts when it is on the certified head, whenever it was created
# (owner decision 2026-11-23: READY plays no part). Green runs from the
# draft cycle on the same head certify it; green runs on another sha certify
# nothing, and the verdict waits for one to the bound.
before_ready_body="## Decision records
none — no material decision this build
${HARNESS}"
GH_API_RUNS=$(printf '[{"total_count":2,"workflow_runs":[{"id":381,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-16T23:59:59Z"},{"id":382,"workflow_id":20,"status":"completed","event":"pull_request","head_sha":"%s","name":"Security","created_at":"2026-09-16T23:59:59Z"}]}]' "$HEAD_OID" "$HEAD_OID")
GH_RUN_JOBS='{"381":[{"name":"skills test suites","conclusion":"success"}],"382":[{"name":"security suites","conclusion":"success"}]}'
run_land "$before_ready_body" --ci-wait-min 1
assert_rc 0 "$rc" "runs created before READY certify the head"
assert_has "$land_out" "MERGE-ASK: owner/repo #42 head=$HEAD_OID run=381 (CI)" "a green run created before READY reaches MERGE-ASK"
assert_not_has "$land_err" "CI still pending" "a green run created before READY is never waited past"
GH_API_RUNS=$(printf '[{"total_count":2,"workflow_runs":[{"id":383,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:00:00Z"},{"id":384,"workflow_id":20,"status":"completed","event":"pull_request","head_sha":"%s","name":"Security","created_at":"2026-09-18T12:00:00Z"}]}]' "$STALE_OID" "$STALE_OID")
GH_RUN_JOBS='{"383":[{"name":"skills test suites","conclusion":"success"}],"384":[{"name":"security suites","conclusion":"success"}]}'
run_land "$before_ready_body" --ci-wait-min 1
assert_rc 7 "$rc" "runs on another sha exit 7"
assert_has "$land_err" "roll-land: not certified; CI still pending on the current PR head sha $HEAD_OID after 1 min" "runs on another sha leave CI pending until the bound"
assert_has "$land_err" "roll-land: no workflow run on $HEAD_OID" "runs on another sha are refused by name"
assert_not_has "$land_out" "MERGE-ASK:" "runs on another sha never reach MERGE-ASK"
GH_API_RUNS="$saved_api_runs"
GH_RUN_JOBS="$saved_jobs"
export GH_HEAD_AFTER_READY="$STALE_OID"
run_land "$before_ready_body"
assert_rc 7 "$rc" "a head change across the READY flip exits 7"
assert_has "$land_err" "PR head changed across the READY flip (was $HEAD_OID, now $STALE_OID)" "a head change across the READY flip is refused by name"
assert_not_has "$land_out" "MERGE-ASK:" "a head change across the READY flip never reaches MERGE-ASK"
assert_not_has "$(cat "$SHIM_LOG")" "actions/runs" "a head change across the READY flip never reads CI"
if [ -e "$SCRATCH/$JOB/ready-baseline.json" ]; then fail "a head change across the READY flip writes no baseline"; else pass "a head change across the READY flip writes no baseline"; fi
unset GH_HEAD_AFTER_READY
# The head CI is certified on must be the head this run flipped ready: a
# head pushed after the flip never certifies.
saved_flip_view="$GH_VIEW"
GH_VIEW=$(printf '{"state":"OPEN","isDraft":false,"headRefOid":"%s","headRefName":"%s","url":"https://github.com/owner/repo/pull/42","mergeStateStatus":"CLEAN"}' "$STALE_OID" "$HEAD_REF")
run_land "$before_ready_body"
assert_rc 7 "$rc" "a head pushed after the flip exits 7"
assert_has "$land_err" "roll_land_head_changed_after_ready: PR head $STALE_OID is not the head this run flipped ready ($HEAD_OID); nothing is certified" "a head pushed after the flip is refused by name"
assert_has "$land_err" "roll-land: not certified: PR $PR is ready, and only the run that flips it ready certifies. Fix: gh pr ready $PR --repo $REPO --undo, then rerun roll-land" "a refusal after the flip prints the reflip fix"
assert_not_has "$land_out" "MERGE-ASK:" "a head pushed after the flip never reaches MERGE-ASK"
GH_VIEW="$saved_flip_view"

GH_RUNS=$(printf '[{"databaseId":501,"status":"completed","headSha":"%s","workflowName":"CI","createdAt":"2026-09-18T12:01:00Z"},{"databaseId":502,"status":"in_progress","headSha":"%s","workflowName":"CI","createdAt":"2026-09-18T12:02:00Z"},{"databaseId":601,"status":"completed","headSha":"%s","workflowName":"Security","createdAt":"2026-09-18T12:03:00Z"}]' "$HEAD_OID" "$HEAD_OID" "$HEAD_OID")
GH_API_RUNS=$(printf '[{"total_count":3,"workflow_runs":[{"id":501,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:01:00Z"},{"id":502,"workflow_id":10,"status":"in_progress","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:02:00Z"},{"id":601,"workflow_id":20,"status":"completed","event":"pull_request","head_sha":"%s","name":"Security","created_at":"2026-09-18T12:03:00Z"}]}]' "$HEAD_OID" "$HEAD_OID" "$HEAD_OID")
GH_RUN_JOBS='{"501":[{"name":"skills test suites","conclusion":"skipped"}],"502":[{"name":"skills test suites","conclusion":null}],"601":[{"name":"security suites","conclusion":"success"}]}'
run_land "## Decision records
none — no material decision this build
${HARNESS}" --ci-wait-min 1
assert_rc 7 "$rc" "an in-progress run beside a skipped one exits 7 at the bound"
assert_has "$land_err" "roll-land: run 502 (CI) status=in_progress conclusion=None" "an in-progress run keeps CI pending, with the verdict's last reason"
assert_has "$land_err" "roll-land: not certified; CI still pending on the current PR head sha $HEAD_OID after 1 min" "an in-progress run is not certified at the bound"
assert_not_has "$land_out" "MERGE-ASK:" "one pending workflow suppresses every partial merge ask"
GH_RUNS="$saved_runs"
GH_API_WORKFLOWS="$saved_api_workflows"
GH_API_RUNS="$saved_api_runs"
GH_RUN_JOBS="$saved_jobs"

GH_RUN_JOBS='{"301":[{"name":"skills test suites","conclusion":"success"}],"302":[{"name":"skills test suites","conclusion":"skipped"}],"401":[{"name":"security suites","conclusion":"success"}],"402":[{"name":"security suites","conclusion":"success"}]}'
run_land "## Decision records
none — no material decision this build
${HARNESS}"
# A3: a newer cheap-tier run (its suites job skipped) neither certifies nor
# refuses; the older full run certifies, and MERGE-ASK names it.
assert_rc 0 "$rc" "a newer run with a skipped suites job beside an older full run exits 0"
assert_has "$land_out" "MERGE-ASK: owner/repo #42 head=$HEAD_OID run=301 (CI)" "the older full run is the one named"
assert_not_has "$land_out" "run=302 (CI)" "the newer cheap-tier run is never named"
GH_RUN_JOBS="$saved_jobs"

# An active workflow is expected even if it has never produced a run on this
# branch. Selection must fail closed, not emit CI alone.
GH_API_WORKFLOWS='[{"total_count":2,"workflows":[{"id":10,"name":"CI","state":"active","path":".github/workflows/ci.yml"},{"id":20,"name":"Security","state":"active","path":".github/workflows/security.yml"}]}]'
GH_RUNS=$(printf '[{"databaseId":701,"status":"completed","headSha":"%s","workflowName":"CI","createdAt":"2026-09-18T12:10:00Z"}]' "$HEAD_OID")
GH_API_RUNS=$(printf '[{"total_count":1,"workflow_runs":[{"id":701,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:10:00Z"}]}]' "$HEAD_OID")
GH_RUN_JOBS='{"701":[{"name":"skills test suites","conclusion":"success"}]}'
run_land "## Decision records
none — no material decision this build
${HARNESS}" --ci-wait-min 1
assert_rc 7 "$rc" "active-but-unseen workflow exits 7"
assert_has "$land_err" "roll-land: not certified; CI still pending on the current PR head sha $HEAD_OID after 1 min" "active-but-unseen workflow is not certified at the bound"
assert_has "$land_err" "roll-land: workflow Security has no run on $HEAD_OID" "active-but-unseen workflow fails loudly"
assert_not_has "$land_out" "MERGE-ASK:" "active-but-unseen workflow suppresses partial merge ask"

# A retired workflow may remain in branch history, but only current active
# workflows are required. History-only names must not block forever.
GH_API_WORKFLOWS='[{"total_count":2,"workflows":[{"id":10,"name":"CI","state":"active","path":".github/workflows/ci.yml"},{"id":30,"name":"Legacy","state":"disabled_manually"}]}]'
GH_API_RUNS=$(printf '[{"total_count":2,"workflow_runs":[{"id":711,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:11:00Z"},{"id":712,"workflow_id":30,"status":"completed","event":"pull_request","head_sha":"%s","name":"Legacy","created_at":"2026-09-17T12:11:00Z"}]}]' "$HEAD_OID" "$STALE_OID")
GH_RUN_JOBS='{"711":[{"name":"skills test suites","conclusion":"success"}]}'
run_land "## Decision records
none — no material decision this build
${HARNESS}"
assert_rc 0 "$rc" "history-only retired workflow is not required"
assert_has "$land_out" "run=711 (CI)" "current active workflow is selected"
assert_not_has "$land_out" "Legacy" "history-only retired workflow is excluded"

# Two current active workflows each need their own eligible head evidence.
GH_API_WORKFLOWS="$saved_api_workflows"
GH_API_RUNS=$(printf '[{"total_count":2,"workflow_runs":[{"id":721,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:12:00Z"},{"id":722,"workflow_id":20,"status":"completed","event":"pull_request","head_sha":"%s","name":"Security","created_at":"2026-09-18T12:13:00Z"}]}]' "$HEAD_OID" "$HEAD_OID")
GH_RUN_JOBS='{"721":[{"name":"skills test suites","conclusion":"success"}],"722":[{"name":"security suites","conclusion":"success"}]}'
run_land "## Decision records
none — no material decision this build
${HARNESS}"
assert_rc 0 "$rc" "current multi-workflow selection exits 0"
assert_has "$land_out" "run=721 (CI)" "current multi-workflow selection includes CI"
assert_has "$land_out" "run=722 (Security)" "current multi-workflow selection includes Security"

# Model a branch with more than 100 newer rows: run-list's closed first page
# omits CI entirely, while the paginated API result contains its older run.
GH_RUNS_TRUNCATED=$(printf '[{"databaseId":801,"status":"completed","headSha":"%s","workflowName":"Security","createdAt":"2026-09-18T12:20:00Z"}]' "$HEAD_OID")
GH_RUNS=$(printf '[{"databaseId":801,"status":"completed","headSha":"%s","workflowName":"Security","createdAt":"2026-09-18T12:20:00Z"},{"databaseId":802,"status":"completed","headSha":"%s","workflowName":"CI","createdAt":"2026-09-17T12:20:00Z"}]' "$HEAD_OID" "$HEAD_OID")
GH_API_WORKFLOWS="$saved_api_workflows"
GH_API_RUNS=$(printf '[{"total_count":101,"workflow_runs":[{"id":801,"workflow_id":20,"status":"completed","event":"pull_request","head_sha":"%s","name":"Security","created_at":"2026-09-18T12:20:00Z"}]},{"total_count":101,"workflow_runs":[{"id":802,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-17T12:20:00Z"}]}]' "$HEAD_OID" "$HEAD_OID")
GH_RUN_JOBS='{"801":[{"name":"security suites","conclusion":"success"}],"802":[{"name":"skills test suites","conclusion":"success"}]}'
export GH_RUNS_TRUNCATED
run_land "## Decision records
none — no material decision this build
${HARNESS}"
assert_rc 0 "$rc" "paginated run history exits 0"
assert_has "$land_out" "run=801 (Security)" "paginated history selects first-page workflow"
assert_has "$land_out" "run=802 (CI)" "paginated history selects workflow beyond 100 rows"
assert_has "$(cat "$SHIM_LOG")" "api --paginate" "run history requests every API page"
assert_not_has "$(cat "$SHIM_LOG")" "run list" "run history does not use closed run-list enumeration"
unset GH_RUNS_TRUNCATED
GH_RUNS="$saved_runs"
GH_API_WORKFLOWS="$saved_api_workflows"
GH_API_RUNS="$saved_api_runs"
GH_RUN_JOBS="$saved_jobs"

# --- READY-flip re-run: one review block (I1), and a rerun never certifies ---

# A stateful gh shim records pr edit bodies so a second READY-flip reads the
# already-appended body back, instead of the static fixture body.
STATEFUL_BIN="$TMP/statefulbin"
mkdir -p "$STATEFUL_BIN"
BODY_RAW="$TMP/stateful-body.md"
export BODY_RAW
GH_API_WORKFLOWS='[{"total_count":2,"workflows":[{"id":10,"name":"CI","state":"active","path":".github/workflows/ci.yml"},{"id":20,"name":"Security","state":"active","path":".github/workflows/security.yml"}]}]'
GH_API_RUNS=$(printf '[{"total_count":2,"workflow_runs":[{"id":721,"workflow_id":10,"status":"completed","event":"pull_request","head_sha":"%s","name":"CI","created_at":"2026-09-18T12:12:00Z"},{"id":722,"workflow_id":20,"status":"completed","event":"pull_request","head_sha":"%s","name":"Security","created_at":"2026-09-18T12:13:00Z"}]}]' "$HEAD_OID" "$HEAD_OID")
GH_RUN_JOBS='{"721":[{"name":"skills test suites","conclusion":"success"}],"722":[{"name":"security suites","conclusion":"success"}]}'
cat > "$STATEFUL_BIN/gh" <<'GHEOF'
#!/usr/bin/env bash
printf '%s\n' "gh $*" >> "${SHIM_LOG:?}"
cmd="$*"
# The PR state merge-pr.sh reads and the changed files of its comparison,
# read by roll_land_required.py before the flip: one file that every
# workflow with no paths filter runs on.
if [[ "$cmd" == "api graphql "* && "$cmd" == *"changedFiles"* ]]; then
  printf '{"data":{"repository":{"defaultBranchRef":{"name":"main"},"pullRequest":{"headRefOid":"%s","baseRefName":"main","baseRefOid":"%s","state":"OPEN","isDraft":true,"body":"","changedFiles":1}}}}\n' "$HEAD_OID" "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  exit 0
fi
if [[ "$cmd" == "api --jq "*"/compare/"* ]]; then
  printf '%s\n' '["scripts/roll-land.sh",null]'
  exit 0
fi
if [[ "$cmd" == *"--jq .body"* ]]; then
  cat "$BODY_RAW"
  exit 0
fi
if [[ "$cmd" == *"pr edit"* && "$cmd" == *"--body-file"* ]]; then
  prev=""
  for arg in "$@"; do
    if [ "$prev" = "--body-file" ]; then cp "$arg" "$BODY_RAW"; fi
    prev="$arg"
  done
  exit 0
fi
if [[ "$cmd" == *"--json isDraft" ]]; then
  if [ -e "${SHIM_LOG}.ready" ]; then
    printf '%s\n' '{"isDraft":false}'
  else
    printf '%s\n' '{"isDraft":true}'
  fi
  exit 0
fi
if [[ "$cmd" == *"pr view"* && "$cmd" == *"--json body"* ]]; then
  python3 -c 'import json,os; print(json.dumps({"body": open(os.environ["BODY_RAW"]).read()}))'
  exit 0
fi
if [[ "$cmd" == *"pr view"* && "$cmd" == *"--json isDraft,headRefOid,headRefName" ]]; then
  if [ -e "${SHIM_LOG}.ready" ]; then
    printf '{"isDraft":false,"headRefOid":"%s","headRefName":"%s"}\n' "$HEAD_OID" "$HEAD_REF"
  else
    printf '{"isDraft":true,"headRefOid":"%s","headRefName":"%s"}\n' "$HEAD_OID" "$HEAD_REF"
  fi
  exit 0
fi
if [[ "$cmd" == "pr ready"* ]]; then
  : > "${SHIM_LOG}.ready"
  exit 0
fi
if [[ "$cmd" == *"pr view"* && "$cmd" == *"mergeStateStatus"* ]]; then
  printf '%s\n' "$GH_VIEW"
  exit 0
fi
# merge-pr's post_ready_runs_green, called by roll_land_required.py
# --runs-green before the MERGE-ASK, reads the runs on the head and each
# run's jobs itself ($MERGE_PR_READS serves both from the fixture).
if [ "$#" -eq 4 ] && [ "$1 $2 $3" = "api --paginate --slurp" ] && [[ "$4" == repos/*/actions/runs* ]]; then
  exec python3 "$MERGE_PR_READS" "$4"
fi
# merge-pr's identity query (roll_land_required.py --pin-identity, then every
# verdict call) and the head branch's pull requests (head_branch_problem):
# this pull request alone on HEAD_REF, in owner/repo.
if [[ "$cmd" == "api graphql "* ]]; then
  printf '{"data":{"repository":{"pullRequest":{"headRefName":"%s","labels":{"totalCount":0,"nodes":[]},"headRepository":{"nameWithOwner":"owner/repo"},"headRefOid":"%s"}}}}\n' "$HEAD_REF" "$HEAD_OID"
  exit 0
fi
if [[ "$cmd" == *"pulls?head="* ]]; then
  printf '[[{"number":42,"state":"open","closed_at":null,"head":{"ref":"%s"}}]]\n' "$HEAD_REF"
  exit 0
fi
if [[ "$cmd" == *"run view"* ]]; then
  run_id="${cmd##*run view }"
  run_id="${run_id%% *}"
  GH_RUN_ID="$run_id" python3 -c 'import json,os
data=json.loads(os.environ.get("GH_RUN_JOBS", "{}"))
print(json.dumps({"jobs": data.get(os.environ["GH_RUN_ID"], [])}))'
  exit 0
fi
if [[ "$cmd" == "api user" ]]; then
  printf '%s\n' '{"login":"builder"}'
  exit 0
fi
if [[ "$cmd" == *"api --paginate"* && "$cmd" == *"/pulls/"*"/commits"* ]]; then
  if [ -n "${GH_OPTICS_FAIL:-}" ]; then echo "shim gh: commits unavailable" >&2; exit 1; fi
  printf '%s\n' "${GH_COMMITS:-[[]]}"
  exit 0
fi
if [[ "$cmd" == *"api --paginate"* && "$cmd" == *"/comments"* ]]; then
  printf '%s\n' "${GH_COMMENTS:-[[]]}"
  exit 0
fi
# The PR timeline: one ready_for_review event at the READY time.
if [[ "$cmd" == *"api --paginate"* && "$cmd" == *"/timeline"* ]]; then
  printf '[[{"event":"ready_for_review","created_at":"%s"}]]\n' "$READY_AT_FIXTURE"
  exit 0
fi
if [[ "$cmd" == *"api --paginate"* ]]; then
  if [[ "$cmd" == *"actions/workflows"* ]]; then
    printf '%s\n' "$GH_API_WORKFLOWS"
  else
    printf '%s\n' "$GH_API_RUNS"
  fi
  exit 0
fi
echo "shim gh: unexpected stateful call [$cmd]" >&2
exit 97
GHEOF
chmod +x "$STATEFUL_BIN/gh"
printf '%s' "## Decision records
none — no material decision this build
${HARNESS}" > "$BODY_RAW"
: > "$SHIM_LOG"
rm -f "${SHIM_LOG}.ready" "$SCRATCH/$JOB/ready-baseline.json"
rc=0
rerun1_out=$(PATH="$STATEFUL_BIN:$BIN:$PATH" "$FLIP_SCRIPT" --scratch "$SCRATCH" --repo "$REPO" "$JOB" 2>"$TMP/land-rerun1.err") || rc=$?
assert_rc 0 "$rc" "first READY-flip exits 0: $(cat "$TMP/land-rerun1.err")"
assert_has "$rerun1_out" "MERGE-ASK:" "first READY-flip reaches MERGE-ASK"
assert_eq 1 "$(grep -c '## Review' "$BODY_RAW")" "first READY-flip appends one review block"
# The PR is now ready and its post-READY CI is green, but only the run that
# flipped it certifies: the rerun is refused by name.
rc=0
rerun2_out=$(PATH="$STATEFUL_BIN:$BIN:$PATH" "$FLIP_SCRIPT" --scratch "$SCRATCH" --repo "$REPO" "$JOB" 2>"$TMP/land-rerun2.err") || rc=$?
rerun2_err=$(cat "$TMP/land-rerun2.err")
assert_rc 7 "$rc" "re-run of an already-ready PR exits 7"
assert_has "$rerun2_err" "roll-land: roll_land_rerun_requires_reflip: PR $PR is already ready; only the run that flips it ready certifies. Fix: gh pr ready $PR --repo $REPO --undo, then rerun roll-land" "re-run of an already-ready PR is refused by name, with green CI"
assert_not_has "$rerun2_out" "MERGE-ASK:" "re-run of an already-ready PR never reaches MERGE-ASK"
assert_eq 1 "$(grep -c '## Review' "$BODY_RAW")" "re-run READY-flip leaves exactly one review block"
assert_eq 1 "$(grep -c 'pr ready' "$SHIM_LOG")" "re-run of an already-ready PR never flips it again"
assert_eq 2 "$(grep -c 'actions/runs?head_sha=' "$SHIM_LOG")" "re-run of an already-ready PR never reads CI (one poll and the final verdict, both the first run's)"

# --- public-optics check runs on the PR text before READY ---

optics_body="## Decision records
none — no material decision this build
${HARNESS}"
optics_refused_before_ready() {
  local label="$1" shim_txt
  shim_txt=$(cat "$SHIM_LOG")
  assert_rc 2 "$rc" "$label refuses the flip"
  assert_not_has "$shim_txt" "pr ready" "$label never marks the PR ready"
  assert_not_has "$shim_txt" " push " "$label never pushes a marker"
  assert_not_has "$land_out" "MERGE-ASK:" "$label never reaches MERGE-ASK"
}

run_land "$optics_body"
assert_rc 0 "$rc" "optics: clean PR text proceeds to READY: $land_err"
commits_at=$(grep -n "pulls/42/commits" "$SHIM_LOG" | head -n 1 | cut -d: -f1) || commits_at=""
ready_at=$(grep -n "pr ready" "$SHIM_LOG" | head -n 1 | cut -d: -f1) || ready_at=""
if [ -n "$commits_at" ] && [ -n "$ready_at" ] && [ "$commits_at" -lt "$ready_at" ]; then
  pass "optics: the check reads the PR commits before the READY mutation"
else
  fail "optics: the check reads the PR commits before the READY mutation (commits at [$commits_at], READY at [$ready_at])"
fi
assert_has "$land_err" "clean" "optics: clean result is printed"

run_land "$optics_body
Logs are under /Users/someone/x for now."
optics_refused_before_ready "optics: body hit"
assert_has "$land_err" "path: /Users/someone/ -> " "optics: body refusal prints the hit"
assert_has "$land_err" "public-optics check failed (exit 1)" "optics: body refusal names the check"

export GH_COMMITS='[[{"sha":"abcdef1234567890abcdef1234567890abcdef12","commit":{"message":"feat: add thing\n\nApproved under DIRECTOR-000."}}]]'
run_land "$optics_body"
optics_refused_before_ready "optics: commit hit"
assert_has "$land_err" "commit abcdef1:3: internals: DIRECTOR-000" "optics: commit refusal prints the hit"
unset GH_COMMITS

export GH_COMMENTS='[[{"id":101,"user":{"login":"builder"},"body":"Moved the file off examplebox."},{"id":102,"user":{"login":"someone-else"},"body":"Moved the file off examplebox."}]]'
run_land "$optics_body"
assert_rc 0 "$rc" "optics: comment-only hit proceeds to READY: $land_err"
assert_has "$land_out" "MERGE-ASK:" "optics: comment-only hit reaches MERGE-ASK"
assert_has "$land_err" "WARN comment 101:1: host: examplebox" "optics: comment hit is printed as a warning"
assert_not_has "$land_err" "comment 102" "optics: another account's comment is not checked"
unset GH_COMMENTS

export GH_OPTICS_FAIL=1
run_land "$optics_body"
optics_refused_before_ready "optics: gh failure"
assert_has "$land_err" "pulls/42/commits failed" "optics: gh failure names the failed call"
# The review block passes on its own and prints one `clean`; the failed PR
# check must not add a second.
assert_eq 1 "$(grep -cx clean "$TMP/land.err")" "optics: gh failure is never clean"
unset GH_OPTICS_FAIL

saved_patterns="$PUBLIC_OPTICS_PATTERNS"
export PUBLIC_OPTICS_PATTERNS="$TMP/no-such-list.tsv"
run_land "$optics_body"
optics_refused_before_ready "optics: configured but missing list"
assert_has "$land_err" "no-such-list.tsv (from \$PUBLIC_OPTICS_PATTERNS)" "optics: missing list names its path"
# A list error refuses at the review-block check, before the block is posted.
assert_not_has "$(cat "$SHIM_LOG")" "pr edit" "optics: configured but missing list never edits the PR body"

# No list source at all: generic categories only, printed, and the flip proceeds.
unset PUBLIC_OPTICS_PATTERNS
saved_harness_root="${HARNESS_ROOT-}"
saved_xdg="${XDG_CONFIG_HOME-}"
unset HARNESS_ROOT XDG_CONFIG_HOME
pushd "$TMP" > /dev/null
run_land "$optics_body"
popd > /dev/null
assert_rc 0 "$rc" "optics: no list source proceeds to READY: $land_err"
assert_has "$land_out" "MERGE-ASK:" "optics: no list source reaches MERGE-ASK"
assert_has "$land_err" "WARN: no public-optics pattern list" "optics: no list source is printed loudly"
[ -z "$saved_harness_root" ] || export HARNESS_ROOT="$saved_harness_root"
[ -z "$saved_xdg" ] || export XDG_CONFIG_HOME="$saved_xdg"
export PUBLIC_OPTICS_PATTERNS="$saved_patterns"

# A legacy seat file is ignored, including text optics would otherwise refuse.
printf 'review block\nApproved under DIRECTOR-000.\n' > "$SCRATCH/$JOB/review-block.md"
run_land "$optics_body"
assert_rc 0 "$rc" "optics: legacy seat file cannot affect the flip: $land_err"
assert_has "$land_err" "review-block.md is ignored" "legacy seat file is named as ignored"
rm -f "$SCRATCH/$JOB/review-block.md"

# The PR body is not read for the row's facts: a body with none of the old
# Decision records, Harness or Built-By lines flips on the item's facts.
run_land "## Scope
Improve metadata."
assert_rc 0 "$rc" "item facts: a body with none of the old lines flips: $land_err"
assert_has "$land_out" "MERGE-ASK:" "item facts: a body with none of the old lines reaches MERGE-ASK"
assert_not_has "$(cat "$SHIM_LOG")" "--jq .body" "item facts: the READY path makes no body read of its own"
# The old lines in the body with no builder fact on the item refuse by name,
# before any GitHub read.
saved_ledger_db="$LEDGER_DB"
LEDGER_NO_BUILDER=1 ledger_rows "$TMP/ledger-no-builder/ledger.db" "$JOB"
export LEDGER_DB="$TMP/ledger-no-builder/ledger.db"
run_land "## Decision records
D1: chose x over y because z — reversible
${HARNESS}"
export LEDGER_DB="$saved_ledger_db"
assert_rc 2 "$rc" "item facts: the old body lines with no builder fact refuse"
assert_has "$land_err" "refuse: roll_land_item_facts_missing: builder: item $JOB has no builder fact" "item facts: the missing builder fact is named"
assert_eq "" "$(cat "$SHIM_LOG")" "item facts: a refusal reads and posts nothing on GitHub"
# LEDGER_DB unset refuses by name.
unset LEDGER_DB
run_land "## Scope
Improve metadata."
export LEDGER_DB="$saved_ledger_db"
assert_rc 2 "$rc" "item facts: an unset LEDGER_DB refuses"
assert_has "$land_err" "refuse: roll_land_ledger_unset: " "item facts: an unset LEDGER_DB is named"
assert_eq "" "$(cat "$SHIM_LOG")" "item facts: an unset LEDGER_DB reads and posts nothing on GitHub"

# F10 --open: commit-count / dirty / hook-vector
run_open() {
  : > "$SHIM_LOG"
  rc=0
  open_live=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" GIT_REVLIST_COUNT="${GIT_REVLIST_COUNT:-1}" \
    GIT_PORCELAIN="${GIT_PORCELAIN-}" GIT_DIFF_NAMES="${GIT_DIFF_NAMES-}" \
    "$SCRIPT" --open --scratch "$SCRATCH" --repo "$REPO" "$JOB" 2>"$TMP/open-live.err") || rc=$?
  open_err=$(cat "$TMP/open-live.err")
}

GIT_REVLIST_COUNT=2 GIT_PORCELAIN="" GIT_DIFF_NAMES="" run_open
assert_rc 4 "$rc" "open commit-count refuses when not 1"
assert_has "$open_err" "expected 1 commit, got 2" "open commit-count names the count"

GIT_REVLIST_COUNT=1 GIT_PORCELAIN=$' M dirty.c\n' GIT_DIFF_NAMES="" run_open
assert_rc 5 "$rc" "open dirty tree refuses"
assert_has "$open_err" "dirty tree:" "open dirty names dirty tree"

GIT_REVLIST_COUNT=1 GIT_PORCELAIN="" GIT_DIFF_NAMES=$'.githooks/pre-commit\n' run_open
assert_rc 6 "$rc" "open hook-vector refuses"
assert_has "$open_err" "hook-vector touched" "open hook-vector names the refuse"

mv "$SCRATCH/$JOB/brief-1.md" "$SCRATCH/$JOB/held.md"
GIT_REVLIST_COUNT=1 GIT_PORCELAIN="" GIT_DIFF_NAMES="" run_open
assert_rc 2 "$rc" "open refuses missing row title"
assert_has "$open_err" "cannot derive row title" "open names missing row title"
mv "$SCRATCH/$JOB/held.md" "$SCRATCH/$JOB/brief-1.md"

printf '## Scope\nChanged metadata.\n' > "$SCRATCH/$JOB/pr-body.md"
GIT_REVLIST_COUNT=1 GIT_PORCELAIN="" GIT_DIFF_NAMES="" run_open
assert_rc 2 "$rc" "open refuses absent evidence before push"
assert_has "$open_err" "nonempty ## Evidence" "open names missing evidence"
assert_not_has "$(cat "$SHIM_LOG")" "push" "invalid body never pushes"
printf '## Scope\nImprove metadata.\n\n## Evidence\nTests passed.\n' > "$SCRATCH/$JOB/pr-body.md"

GH_VISIBILITY=PUBLIC GIT_REVLIST_COUNT=1 GIT_PORCELAIN="" GIT_DIFF_NAMES="" run_open
assert_rc 2 "$rc" "public open refuses opaque branch before push"
assert_has "$open_err" "PUBLIC branch needs a descriptive name" "public open names branch rule"
assert_not_has "$(cat "$SHIM_LOG")" "push" "public branch refusal never pushes"

case "$(cat "$SHIM_LOG")" in
  *"push"*) fail "open refuse paths never push" ;;
  *) pass "open refuse paths never push" ;;
esac

# --- pr-body.md lives in lane scratch, not the worktree ---

# A stray worktree pr-body.md alongside a scratch body reads dirty.
GIT_REVLIST_COUNT=1 GIT_PORCELAIN=$'?? pr-body.md\n' GIT_DIFF_NAMES="" run_open
assert_rc 5 "$rc" "open: stray worktree pr-body.md reads dirty"
assert_has "$open_err" "dirty tree:" "open: stray pr-body.md names dirty tree"
assert_not_has "$open_err" "legacy lane" "open: scratch body does not warn as legacy"

# A lane launched before the change keeps its body in the worktree: it is
# still read, with a warning, and tolerated as untracked.
LEGACY_JOB=JOB-LEGACY
mkdir -p "$SCRATCH/$LEGACY_JOB/worktree"
printf '## Scope\nImprove metadata.\n\n## Evidence\nTests passed.\n' > "$SCRATCH/$LEGACY_JOB/worktree/pr-body.md"
printf 'Improve legacy metadata\n' > "$SCRATCH/$LEGACY_JOB/row-title.txt"
printf '| %s | **Improve legacy metadata** Scope |\n' "$LEGACY_JOB" > "$SCRATCH/$LEGACY_JOB/brief-1.md"
: > "$SHIM_LOG"
rc=0
legacy_out=$(PATH="$BIN:$PATH" "$SCRIPT" --dry-run --open --scratch "$SCRATCH" --repo "$REPO" "$LEGACY_JOB" 2>"$TMP/legacy.err") || rc=$?
assert_rc 0 "$rc" "legacy dry-run exits 0"
assert_has "$(cat "$TMP/legacy.err")" "legacy lane" "legacy body fallback warns"
assert_has "$legacy_out" "$SCRATCH/$LEGACY_JOB/worktree/pr-body.md" "legacy dry-run reads the worktree body"
assert_has "$open_out" "$SCRATCH/$JOB/pr-body.md" "fresh dry-run reads the scratch body"

rc=0
legacy_live=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" GIT_REVLIST_COUNT=1 GIT_PORCELAIN=$'?? pr-body.md\n' GIT_DIFF_NAMES="" \
  "$SCRIPT" --open --scratch "$SCRATCH" --repo "$REPO" "$LEGACY_JOB" 2>"$TMP/legacy-live.err") || rc=$?
assert_not_has "$(cat "$TMP/legacy-live.err")" "dirty tree:" "legacy worktree pr-body.md is not dirty"

# Real git: a fresh lane leaves an empty porcelain after --open.
REAL_JOB=JOB-REAL
REAL_BIN="$TMP/realbin"
mkdir -p "$REAL_BIN" "$SCRATCH/$REAL_JOB"
cat > "$REAL_BIN/gh" <<'GHEOF'
#!/usr/bin/env bash
case "$*" in
  *"repo view"*"visibility"*) printf 'PRIVATE\n' ;;
  *"pr create"*) printf '%s\n' "$*" > "$GH_CREATE_ARGS"; printf 'create\n' >> "$GH_CREATE_ARGS.count"; printf 'https://github.com/owner/repo/pull/42\n' ;;
  *) echo "shim gh: unexpected [$*]" >&2; exit 97 ;;
esac
GHEOF
chmod +x "$REAL_BIN/gh"
REAL_ORIGIN="$TMP/real-origin.git"
REAL_WT="$SCRATCH/$REAL_JOB/worktree"
git init -q --bare -b main "$REAL_ORIGIN"
git init -q -b main "$REAL_WT"
git -C "$REAL_WT" config user.email t@example.com
git -C "$REAL_WT" config user.name t
git -C "$REAL_WT" remote add origin "$REAL_ORIGIN"
printf 'a\n' > "$REAL_WT/a.txt"
git -C "$REAL_WT" add a.txt
git -C "$REAL_WT" commit -q -m "chore: base"
git -C "$REAL_WT" push -q origin main
git -C "$REAL_WT" checkout -q -b lane/real
printf 'b\n' > "$REAL_WT/b.txt"
git -C "$REAL_WT" add b.txt
git -C "$REAL_WT" commit -q -m "feat: change"
printf '## Scope\nImprove metadata.\n\n## Evidence\nTests passed.\n' > "$SCRATCH/$REAL_JOB/pr-body.md"
printf 'Improve real metadata\n' > "$SCRATCH/$REAL_JOB/row-title.txt"
printf '| %s | **Improve real metadata** Scope |\n' "$REAL_JOB" > "$SCRATCH/$REAL_JOB/brief-1.md"
rc=0
REAL_OUT=$(PATH="$REAL_BIN:$PATH" LEDGER_DB= GH_CREATE_ARGS="$TMP/gh-create.args" ROLL_BASE=main /bin/bash "$SCRIPT" --open --scratch "$SCRATCH" --repo "$REPO" "$REAL_JOB" 2>"$TMP/real.err") || rc=$?
assert_rc 0 "$rc" "private real-git --open exits 0 under system Bash: $(cat "$TMP/real.err")"
assert_has "$REAL_OUT" "pull/42" "real-git --open prints the PR url"
assert_has "$(cat "$TMP/real.err")" "open_pr_link_failed" "open with no ledger reports one finding"
assert_has "$(cat "$TMP/real.err")" "rerun: $ROOT/scripts/row-item.sh link-pr $REAL_JOB https://github.com/$REPO/pull/$PR" "open failure prints the exact repair call"
assert_eq "create" "$(cat "$TMP/gh-create.args.count")" "failed admission opens exactly once"
assert_eq "https://github.com/$REPO/pull/$PR" "$(cat "$SCRATCH/$REAL_JOB/pr-url.txt")" "open persists the URL despite failed admission"
assert_has "$(cat "$TMP/gh-create.args")" "--title Improve real metadata" "open uses row title rather than commit subject"
assert_eq "" "$(git -C "$REAL_WT" status --porcelain)" "landed fresh lane worktree has empty porcelain"

# A separate open with a real item uses real git for the pinned lookup too.
OPEN_JOB=JOB-ADMITTED
OPEN_DB="$TMP/open-ledger/ledger.db"
mkdir -p "$TMP/open-ledger" "$SCRATCH/$OPEN_JOB"
cp "$SCRATCH/$REAL_JOB/pr-body.md" "$SCRATCH/$OPEN_JOB/pr-body.md"
LEDGER_DB="$OPEN_DB" "$ROOT/scripts/row-item.sh" ensure "$OPEN_JOB" --title "Open fixture" --source "row:$OPEN_JOB" --harness test --agent fixture >/dev/null
rc=0
PATH="$REAL_BIN:$PATH" LEDGER_DB="$OPEN_DB" GH_CREATE_ARGS="$TMP/admitted-create.args" ROLL_BASE=main /bin/bash "$SCRIPT" --open --scratch "$SCRATCH" --repo "$REPO" --wt "$REAL_WT" --title "Improve admitted metadata" "$OPEN_JOB" >"$TMP/admitted.out" 2>"$TMP/admitted.err" || rc=$?
assert_rc 0 "$rc" "open with an item succeeds: $(cat "$TMP/admitted.err")"
assert_not_has "$(cat "$TMP/admitted.err")" "open_pr_link_failed" "open with an item admits its PR"
assert_eq "create" "$(cat "$TMP/admitted-create.args.count")" "successful admission opens exactly once"
assert_eq "https://github.com/$REPO/pull/$PR" "$(cat "$SCRATCH/$OPEN_JOB/pr-url.txt")" "successful open persists its URL"
open_facts=$(LEDGER_DB="$OPEN_DB" "$ROOT/scripts/row-item.sh" facts "$OPEN_JOB" --pr "https://github.com/$REPO/pull/$PR" --harness test --agent fixture)
assert_has "$open_facts" "pr_links=1 pr_match=1" "open writes exactly one matching PR link"
LEDGER_DB="$OPEN_DB" "$ROOT/scripts/row-item.sh" link-pr "$OPEN_JOB" "https://github.com/$REPO/pull/$PR" --harness test --agent fixture >/dev/null
assert_eq "$open_facts" "$(LEDGER_DB="$OPEN_DB" "$ROOT/scripts/row-item.sh" facts "$OPEN_JOB" --pr "https://github.com/$REPO/pull/$PR" --harness test --agent fixture)" "by-hand repair of admitted open is a no-op"

printf 'stray\n' > "$REAL_WT/pr-body.md"
rc=0
PATH="$REAL_BIN:$PATH" ROLL_BASE=main "$SCRIPT" --open --scratch "$SCRATCH" --repo "$REPO" "$REAL_JOB" >/dev/null 2>"$TMP/real2.err" || rc=$?
assert_rc 5 "$rc" "real-git stray worktree pr-body.md refuses as dirty"
assert_has "$(git -C "$REAL_WT" status --porcelain)" "pr-body.md" "real-git stray pr-body.md reads dirty in porcelain"

# --- a Claude-builder lane: --wt outside <scratch>/<id>/worktree, no brief table ---

CL_JOB=JOB-CLAUDE
CL_WT="$TMP/claude-lanes/$CL_JOB"
mkdir -p "$CL_WT" "$SCRATCH/$CL_JOB"
printf '%s\n' "$PR" > "$SCRATCH/$CL_JOB/pr-number.txt"
printf '## Scope\nImprove metadata.\n\n## Evidence\nTests passed.\n' > "$SCRATCH/$CL_JOB/pr-body.md"
run_claude_open() {
  : > "$SHIM_LOG"
  rc=0
  open_live=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" GIT_REVLIST_COUNT=1 GIT_PORCELAIN="" GIT_DIFF_NAMES="" \
    "$SCRIPT" --open --scratch "$SCRATCH" --repo "$REPO" "$@" 2>"$TMP/claude-open.err") || rc=$?
  open_err=$(cat "$TMP/claude-open.err")
}
run_claude_open --wt "$CL_WT" --title "Improve Claude lane metadata" "$CL_JOB"
assert_rc 0 "$rc" "Claude lane --open with --wt and --title exits 0: $open_err"
assert_has "$(cat "$SHIM_LOG")" "pr create --repo $REPO --draft --title Improve Claude lane metadata" "Claude lane --open uses --title"
assert_has "$(cat "$SHIM_LOG")" "git -C $CL_WT push" "Claude lane --open pushes from the --wt worktree"
assert_not_has "$(cat "$SHIM_LOG")" "$SCRATCH/$CL_JOB/worktree" "Claude lane --open never reads <scratch>/<id>/worktree"

run_claude_open --wt "$CL_WT" "$CL_JOB"
assert_rc 2 "$rc" "Claude lane --open without --title or a brief table refuses"
assert_has "$open_err" "roll_land_no_title" "missing title is refused by name"
assert_not_has "$(cat "$SHIM_LOG")" "push" "missing title never pushes"

run_claude_open --title "Improve Claude lane metadata" "$CL_JOB"
assert_rc 2 "$rc" "no --wt and no <scratch>/<id>/worktree refuses --open"
assert_has "$open_err" "roll_land_no_worktree" "missing worktree is refused by name on --open"
assert_not_has "$(cat "$SHIM_LOG")" "pr create" "missing worktree never opens a PR"

run_claude_open --wt "$TMP/claude-lanes/absent" --title "Improve Claude lane metadata" "$CL_JOB"
assert_rc 2 "$rc" "a --wt that is not a directory refuses"
assert_has "$open_err" "roll_land_wt_missing" "a --wt that is not a directory is refused by name"

rc=0
PATH="$BIN:$PATH" "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" --wt "$CL_WT" --title "x" "$CL_JOB" >/dev/null 2>"$TMP/claude-title.err" || rc=$?
assert_rc 2 "$rc" "--title without --open refuses"
assert_has "$(cat "$TMP/claude-title.err")" "--title applies only to --open" "--title without --open is refused by name"

saved_job="$JOB"
JOB="$CL_JOB"
run_land "## Decision records
none — no material decision this build
${HARNESS}" --wt "$CL_WT"
assert_rc 0 "$rc" "Claude lane READY flip with --wt exits 0: $land_err"
assert_has "$land_out" "MERGE-ASK: $REPO #$PR head=$HEAD_OID" "Claude lane READY flip reaches MERGE-ASK"
assert_has "$(cat "$SHIM_LOG")" "git -C $CL_WT rev-parse HEAD" "Claude lane READY flip checks the --wt HEAD"
assert_has "$(cat "$SHIM_LOG")" "git -c core.hooksPath=/dev/null -C $CL_WT rev-parse --absolute-git-dir" "Claude lane certification reads the required workflows from the --wt worktree"
assert_not_has "$(cat "$SHIM_LOG")" "$SCRATCH/$CL_JOB/worktree" "Claude lane READY flip never reads <scratch>/<id>/worktree"

run_land "## Decision records
none — no material decision this build
${HARNESS}"
assert_rc 2 "$rc" "READY flip with neither layout refuses"
assert_has "$land_err" "roll_land_no_worktree" "READY flip with neither layout is refused by name"
assert_not_has "$(cat "$SHIM_LOG")" "pr ready" "READY flip with neither layout never marks the PR ready"
JOB="$saved_job"

# Confirm-merge must pass the exact store the merge command uses.
CONFIRM="$TMP/confirm-toolkit"
mkdir -p "$CONFIRM/scripts" "$CONFIRM/skills/session-handoff" "$CONFIRM/bin"
cp "$SCRIPT" "$CONFIRM/scripts/roll-land.sh"
cat > "$CONFIRM/bin/gh" <<'GHEOF'
#!/usr/bin/env bash
printf '{"mergedAt":"2026-11-28T00:00:00Z","headRefOid":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","mergeCommit":{"oid":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}}\n'
GHEOF
chmod +x "$CONFIRM/bin/gh"
cat > "$CONFIRM/skills/session-handoff/row_state_writeback.py" <<'PYEOF'
import json, os, sys
with open(os.environ["CONFIRM_ARGS"], "w") as stream:
    json.dump(sys.argv[1:], stream)
PYEOF
confirm_rc=0
PATH="$CONFIRM/bin:$PATH" CLEANUP_ITEMS_REGISTRY= CONFIRM_ARGS="$TMP/confirm-args.json" \
  bash "$CONFIRM/scripts/roll-land.sh" --scratch "$SCRATCH" --repo "$REPO" \
  --confirm-merge --packet "$TMP/confirm-packet.md" \
  --decision-return "$TMP/return.md" "$JOB" >"$TMP/confirm.out" 2>"$TMP/confirm.err" || confirm_rc=$?
assert_rc 0 "$confirm_rc" "confirm-merge invokes the writer"
store_rc=0
python3 - "$TMP/confirm-args.json" "$STORE" <<'PYEOF' || store_rc=$?
import json, sys
args = json.load(open(sys.argv[1]))
assert args[0] == "--row", "writer argv must not carry a SoT path"
assert args[args.index("--receipts") + 1] == sys.argv[2], "writer must use the merge scratch receipt store"
PYEOF
assert_rc 0 "$store_rc" "confirm-merge passes the merge scratch receipt store"
dry_confirm=$("$SCRIPT" --dry-run --scratch "$SCRATCH" --repo "$REPO" --confirm-merge \
  --sot "$TMP/wave.md" --packet "$TMP/confirm-packet.md" "$JOB")
assert_has "$dry_confirm" "--receipts $STORE" "confirm-merge dry-run names the same receipt store"
assert_not_has "$dry_confirm" "$TMP/wave.md" "dry-run writer argv has no SoT"

[ "$FAILURES" -eq 0 ] || exit 1
printf 'ALL TESTS PASSED\n'
