#!/usr/bin/env bash
# scripts/tests/test-worktree-census.sh — fixture test for scripts/worktree-census.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd -P)"
SCRIPT="${WORKTREE_CENSUS_SCRIPT:-$ROOT/scripts/worktree-census.sh}"
TARGET_TEST="${1:-${WORKTREE_CENSUS_TARGET_TEST:-all}}"

TMP="$(mktemp -d /tmp/test-worktree-census.XXXXXX)"
TMP="$(cd "$TMP" && pwd -P)"
cleanup() {
  rm -rf "$TMP" 2>/dev/null || true
}
trap cleanup EXIT

FAILURES=0
pass() { echo "PASS: $1"; }
fail() { echo "FAIL: $1"; FAILURES=$((FAILURES + 1)); }

assert_eq() {
  local want="$1" got="$2" label="$3"
  if [ "$want" = "$got" ]; then
    pass "$label"
  else
    fail "$label (AssertionError: wanted [$want], got [$got])"
  fi
}

assert_file_eq() {
  local want_file="$1" got_file="$2" label="$3"
  if cmp -s "$want_file" "$got_file"; then
    pass "$label"
  else
    diff_out=$(diff -u "$want_file" "$got_file" 2>&1 || true)
    fail "$label (AssertionError: file content mismatch: $diff_out)"
  fi
}

assert_no_diff() {
  local file1="$1" file2="$2" label="$3"
  if cmp -s "$file1" "$file2"; then
    pass "$label"
  else
    diff_out=$(diff -u "$file1" "$file2" 2>&1 || true)
    fail "$label (AssertionError: repository modified: $diff_out)"
  fi
}

# The exact removal command the census emits for one local branch.
want_branch_removal() {
  local repo="$1" name="$2" sha="$3"
  printf 'if ! census_wt=$(git -C %q worktree list --porcelain); then echo "worktree-census: cannot list worktrees; not deleting "%q >&2; false; elif printf %%s "$census_wt" | grep -Fxq "branch "%q; then echo "worktree-census: not deleting a branch checked out in a worktree: "%q >&2; false; else git -C %q update-ref -d %q %s; fi\n' \
    "$repo" "refs/heads/$name" "refs/heads/$name" "refs/heads/$name" "$repo" "refs/heads/$name" "$sha"
}

# The exact removal command the census emits for one worktree on <branch>
# recorded at <sha>.
want_tree_removal() {
  local repo="$1" tree="$2" branch="$3" sha="$4" q_tree q_branch restore
  q_tree=$(printf '%q' "$tree")
  q_branch=$(printf '%q' "$branch")
  restore=$(printf 'git -C %q worktree add %q %q' "$repo" "$tree" "$branch")
  printf 'if ! census_head=$(git -C %q rev-parse HEAD); then echo "worktree-census: cannot read the worktree HEAD; not removing "%q >&2; false; elif [ "$census_head" != %q ]; then echo "worktree-census: not removing a worktree whose HEAD moved since the census: "%q >&2; false; elif ! census_ref=$(git -C %q symbolic-ref -q HEAD) || [ "$census_ref" != %q ]; then printf "%%s\\n" "worktree-census: not removing a worktree whose branch changed since the census: "%q" recorded "%q" found $census_ref" >&2; false; elif ! git -C %q worktree remove %q; then false; elif ! census_tip=$(git -C %q rev-parse --verify %q); then printf "%%s\\n" "worktree-census: removed the worktree "%q" but could not read its branch "%q" afterwards; restore the worktree with: "%q >&2; false; elif [ "$census_tip" != %q ]; then printf "%%s\\n" "worktree-census: removed the worktree "%q" but its branch "%q" moved to $census_tip since the census; restore the worktree with: "%q >&2; false; fi\n' \
    "$tree" "$tree" "$sha" "$tree" "$tree" "refs/heads/$branch" "$tree" "refs/heads/$branch" "$repo" "$tree" "$repo" "refs/heads/$branch" "$q_tree" "$q_branch" "$restore" "$sha" "$q_tree" "$q_branch" "$restore"
}

# Scratch origin plus clone with a GitHub-looking origin URL; sets NR_ORIGIN and NR_REPO.
new_census_repo() {
  local dir="$1"
  mkdir -p "$dir"
  NR_ORIGIN="$dir/origin.git"
  NR_REPO="$dir/repo"
  git init --bare "$NR_ORIGIN" >/dev/null 2>&1
  git clone "$NR_ORIGIN" "$NR_REPO" >/dev/null 2>&1
  git -C "$NR_REPO" config user.email "test@example.com"
  git -C "$NR_REPO" config user.name "Test User"
  git -C "$NR_REPO" config commit.gpgsign false
  echo "init" > "$NR_REPO/README.md"
  git -C "$NR_REPO" add README.md
  git -C "$NR_REPO" commit -m "init" >/dev/null
  git -C "$NR_REPO" branch -M main
  git -C "$NR_REPO" push origin main >/dev/null 2>&1
  git -C "$NR_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$NR_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$NR_REPO" config url."$NR_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"
}

# Re-point the GitHub-looking origin at a path that does not exist, so ls-remote
# fails locally without any network access: <repo> <origin-dir-from-new_census_repo>.
break_census_remote() {
  local repo="$1" origin="$2"
  git -C "$repo" config --unset "url.$origin.insteadOf"
  git -C "$repo" config "url.$repo.missing-origin.git.insteadOf" "https://github.com/smithadifd/scratch-fixture.git"
}

# Write a gh pr list fixture of <count> PRs whose first entry is a MERGED PR for
# <branch> at <sha>: <count> <branch> <sha> <path>.
make_pr_fixture() {
  python3 -c '
import json, sys
n, branch, sha = int(sys.argv[1]), sys.argv[2], sys.argv[3]
items = [{"number": 1, "state": "MERGED", "headRefName": branch, "headRefOid": sha}]
for i in range(2, n + 1):
    items.append({"number": i, "state": "MERGED", "headRefName": "filler-%d" % i, "headRefOid": "0" * 40})
print(json.dumps(items))
' "$1" "$2" "$3" > "$4"
}

# Branch off main with one commit, leave main checked out; sets NR_SHA.
new_census_branch() {
  local repo="$1" name="$2"
  git -C "$repo" checkout -q -b "$name"
  echo "$name" > "$repo/$name.txt"
  git -C "$repo" add "$name.txt"
  git -C "$repo" commit -m "$name" >/dev/null
  NR_SHA=$(git -C "$repo" rev-parse HEAD)
  git -C "$repo" checkout -q main
}

# 1. Setup PATH stub for gh
BIN="$TMP/bin"
mkdir -p "$BIN"
GH_LOG="$TMP/gh.log"
: > "$GH_LOG"
FIXTURE_JSON="$TMP/fixture_prs.json"

cat > "$BIN/gh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s
' "$*" >> "${GH_LOG:-/tmp/gh.log}"
if [ "${1:-}" = "pr" ] && [ "${2:-}" = "list" ]; then
  cat "${GH_FIXTURE_JSON:-/tmp/fixture.json}"
  exit 0
fi
echo "gh stub: unexpected call: $*" >&2
exit 1
EOF
chmod +x "$BIN/gh"

export PATH="$BIN:$PATH"
export GH_LOG="$GH_LOG"
export GH_FIXTURE_JSON="$FIXTURE_JSON"

if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_worktree_census_fixture" ]; then
# 2. Build scratch origin and clone
ORIGIN="$TMP/origin.git"
git init --bare "$ORIGIN" >/dev/null

REPO="$TMP/repo"
git clone "$ORIGIN" "$REPO" >/dev/null
git -C "$REPO" config user.email "test@example.com"
git -C "$REPO" config user.name "Test User"
git -C "$REPO" config commit.gpgsign false

echo "main initial" > "$REPO/README.md"
git -C "$REPO" add README.md
git -C "$REPO" commit -m "initial commit on main" >/dev/null
git -C "$REPO" branch -M main
git -C "$REPO" push origin main >/dev/null
git -C "$ORIGIN" symbolic-ref HEAD refs/heads/main
git -C "$REPO" remote set-head origin main 2>/dev/null || true
MAIN_SHA=$(git -C "$REPO" rev-parse HEAD)

# Change remote URL to a GitHub URL so the slug is recognized
git -C "$REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
git -C "$REPO" config url."$ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git" 

TREES="$TMP/trees"
mkdir -p "$TREES"

# Fixture item 1: clean+merged worktree (REMOVE)
git -C "$REPO" checkout -b b-clean-merged >/dev/null
echo "clean merged text" > "$REPO/clean_merged.txt"
git -C "$REPO" add clean_merged.txt
git -C "$REPO" commit -m "commit clean merged" >/dev/null
CLEAN_MERGED_SHA=$(git -C "$REPO" rev-parse HEAD)
git -C "$REPO" checkout main >/dev/null
git -C "$REPO" worktree add "$TREES/wt-clean-merged" b-clean-merged >/dev/null

# Fixture item 2: dirty+merged worktree (KEEP-DIRTY)
git -C "$REPO" checkout -b b-dirty-merged >/dev/null
echo "dirty merged text" > "$REPO/dirty_merged.txt"
git -C "$REPO" add dirty_merged.txt
git -C "$REPO" commit -m "commit dirty merged" >/dev/null
DIRTY_MERGED_SHA=$(git -C "$REPO" rev-parse HEAD)
git -C "$REPO" checkout main >/dev/null
git -C "$REPO" worktree add "$TREES/wt-dirty-merged" b-dirty-merged >/dev/null
echo "uncommitted dirty file" > "$TREES/wt-dirty-merged/uncommitted.txt"

# Fixture item 3: clean+open worktree (KEEP-OPEN)
git -C "$REPO" checkout -b b-clean-open >/dev/null
echo "clean open text" > "$REPO/clean_open.txt"
git -C "$REPO" add clean_open.txt
git -C "$REPO" commit -m "commit clean open" >/dev/null
CLEAN_OPEN_SHA=$(git -C "$REPO" rev-parse HEAD)
git -C "$REPO" checkout main >/dev/null
git -C "$REPO" worktree add "$TREES/wt-clean-open" b-clean-open >/dev/null

# Fixture item 4: clean+no-PR worktree (KEEP-NO-PR)
git -C "$REPO" checkout -b b-clean-no-pr >/dev/null
echo "clean no pr text" > "$REPO/clean_no_pr.txt"
git -C "$REPO" add clean_no_pr.txt
git -C "$REPO" commit -m "commit clean no pr" >/dev/null
git -C "$REPO" checkout main >/dev/null
git -C "$REPO" worktree add "$TREES/wt-clean-no-pr" b-clean-no-pr >/dev/null

# Fixture item 5: detached worktree (KEEP-DETACHED)
git -C "$REPO" worktree add --detach "$TREES/wt-detached" HEAD >/dev/null

# Fixture item 6: local branch whose tip matches merged PR head (BRANCH-REMOVE)
git -C "$REPO" checkout -b b-local-unattached-merged >/dev/null
echo "unattached text" > "$REPO/unattached.txt"
git -C "$REPO" add unattached.txt
git -C "$REPO" commit -m "commit unattached merged" >/dev/null
LOCAL_UNATTACHED_SHA=$(git -C "$REPO" rev-parse HEAD)
git -C "$REPO" checkout main >/dev/null

# Fixture item 7: local branch whose tip differs from merged PR head (KEEP-DIVERGED)
git -C "$REPO" checkout -b b-local-diverged >/dev/null
echo "diverged v1" > "$REPO/diverged.txt"
git -C "$REPO" add diverged.txt
git -C "$REPO" commit -m "commit diverged v1" >/dev/null
OLD_DIVERGED_SHA=$(git -C "$REPO" rev-parse HEAD)
echo "diverged v2" >> "$REPO/diverged.txt"
git -C "$REPO" commit -am "commit diverged v2 (local only)" >/dev/null
CURRENT_DIVERGED_SHA=$(git -C "$REPO" rev-parse HEAD)
git -C "$REPO" checkout main >/dev/null

# Fixture item 8: remote branch with a merged PR (REMOTE-REMOVE)
REMOTE_MERGED_SHA="$CLEAN_MERGED_SHA"
git -C "$REPO" branch b-remote-merged "$REMOTE_MERGED_SHA"
git -C "$REPO" push origin b-remote-merged >/dev/null
git -C "$REPO" branch -D b-remote-merged >/dev/null

# Populate stub PR fixture JSON
cat > "$FIXTURE_JSON" <<EOF
[
  {
    "number": 1,
    "state": "MERGED",
    "headRefName": "b-clean-merged",
    "headRefOid": "$CLEAN_MERGED_SHA"
  },
  {
    "number": 2,
    "state": "MERGED",
    "headRefName": "b-dirty-merged",
    "headRefOid": "$DIRTY_MERGED_SHA"
  },
  {
    "number": 3,
    "state": "OPEN",
    "headRefName": "b-clean-open",
    "headRefOid": "$CLEAN_OPEN_SHA"
  },
  {
    "number": 4,
    "state": "MERGED",
    "headRefName": "b-local-unattached-merged",
    "headRefOid": "$LOCAL_UNATTACHED_SHA"
  },
  {
    "number": 5,
    "state": "MERGED",
    "headRefName": "b-local-diverged",
    "headRefOid": "$OLD_DIVERGED_SHA"
  },
  {
    "number": 6,
    "state": "MERGED",
    "headRefName": "b-remote-merged",
    "headRefOid": "$REMOTE_MERGED_SHA"
  },
  {
    "number": 7,
    "state": "MERGED",
    "headRefName": "main",
    "headRefOid": "$MAIN_SHA"
  }
]
EOF

# 3. Snapshot repository state BEFORE running census
git -C "$REPO" worktree list --porcelain > "$TMP/before_worktrees.txt"
git -C "$REPO" for-each-ref > "$TMP/before_refs.txt"
git -C "$REPO" status --porcelain > "$TMP/before_primary_status.txt"
for tree in "$TREES"/wt-*; do
  name="$(basename "$tree")"
  git -C "$tree" status --porcelain > "$TMP/before_status_${name}.txt"
done

# 4. Run census
OUT="$TMP/out"
CENSUS_STDOUT="$TMP/census.stdout"
"$SCRIPT" --out "$OUT" "$REPO" > "$CENSUS_STDOUT"

# 5. Snapshot repository state AFTER running census and assert no changes
git -C "$REPO" worktree list --porcelain > "$TMP/after_worktrees.txt"
git -C "$REPO" for-each-ref > "$TMP/after_refs.txt"
git -C "$REPO" status --porcelain > "$TMP/after_primary_status.txt"
for tree in "$TREES"/wt-*; do
  name="$(basename "$tree")"
  git -C "$tree" status --porcelain > "$TMP/after_status_${name}.txt"
done

assert_no_diff "$TMP/before_worktrees.txt" "$TMP/after_worktrees.txt" "git worktree list unchanged"
assert_no_diff "$TMP/before_refs.txt" "$TMP/after_refs.txt" "git refs unchanged"
assert_no_diff "$TMP/before_primary_status.txt" "$TMP/after_primary_status.txt" "primary tree status unchanged"
for tree in "$TREES"/wt-*; do
  name="$(basename "$tree")"
  assert_no_diff "$TMP/before_status_${name}.txt" "$TMP/after_status_${name}.txt" "worktree $name status unchanged"
done

# 6. Assert exact removal-file contents
WANT_WORKTREE_REMOVALS="$TMP/want_worktree_removals.txt"
want_tree_removal "$REPO" "$TREES/wt-clean-merged" b-clean-merged "$CLEAN_MERGED_SHA" > "$WANT_WORKTREE_REMOVALS"

WANT_BRANCH_REMOVALS="$TMP/want_branch_removals.txt"
{
  want_branch_removal "$REPO" b-local-unattached-merged "$LOCAL_UNATTACHED_SHA"
  want_branch_removal "$REPO" b-clean-merged "$CLEAN_MERGED_SHA"
} > "$WANT_BRANCH_REMOVALS"

WANT_REMOTE_REMOVALS="$TMP/want_remote_removals.txt"
cat > "$WANT_REMOTE_REMOVALS" <<EOF
git -C $REPO push --force-with-lease=refs/heads/b-remote-merged:$REMOTE_MERGED_SHA origin :refs/heads/b-remote-merged
EOF

assert_file_eq "$WANT_WORKTREE_REMOVALS" "$OUT/worktree-removals.txt" "exact worktree-removals.txt content"
assert_file_eq "$WANT_BRANCH_REMOVALS" "$OUT/branch-removals.txt" "exact branch-removals.txt content"
assert_file_eq "$WANT_REMOTE_REMOVALS" "$OUT/remote-branch-removals.txt" "exact remote-branch-removals.txt content"

# Assert no default branch in any removal file
if grep -q "main" "$OUT/worktree-removals.txt" "$OUT/branch-removals.txt" "$OUT/remote-branch-removals.txt" 2>/dev/null; then
  fail "default branch (main) found in removal files (AssertionError: main must never be listed)"
else
  pass "default branch (main) excluded from all removal files"
fi

# Assert no --force flag in worktree removals
if grep -q -- "--force" "$OUT/worktree-removals.txt"; then
  fail "worktree-removals.txt contains --force (AssertionError: --force must never be used)"
else
  pass "worktree-removals.txt does not contain --force"
fi

# 7. Assert stdout summary line and TOTAL line
REPO_NAME="$(basename "$REPO")"
WANT_SUMMARY="${REPO_NAME} trees=5 remove=1 keep-dirty=1 keep-open=1 keep-no-pr=1 keep-detached=1 missing=0 branches-remove=2 keep-diverged=1 remote-remove=1 unknown=0"
WANT_TOTAL="TOTAL trees=5 remove=1 keep-dirty=1 keep-open=1 keep-no-pr=1 keep-detached=1 missing=0 branches-remove=2 keep-diverged=1 remote-remove=1 unknown=0"

GOT_SUMMARY=$(grep "^${REPO_NAME} " "$CENSUS_STDOUT" || true)
GOT_TOTAL=$(grep "^TOTAL " "$CENSUS_STDOUT" || true)

assert_eq "$WANT_SUMMARY" "$GOT_SUMMARY" "repo summary line exact"
assert_eq "$WANT_TOTAL" "$GOT_TOTAL" "TOTAL summary line exact"
fi

if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_missing_worktree" ]; then
# 8. Test missing worktree handling (path gone on disk)
MISSING_TMP="$TMP/missing_test"
mkdir -p "$MISSING_TMP"
MISSING_OUT="$MISSING_TMP/out"
# Remove a worktree directory without pruning
rm -rf "$TREES/wt-clean-no-pr"
"$SCRIPT" --out "$MISSING_OUT" "$REPO" >/dev/null

if grep -q "MISSING (git -C $REPO worktree prune --dry-run)" "$MISSING_OUT/census.tsv"; then
  pass "missing worktree receives prune advice in census.tsv"
else
  fail "missing worktree prune advice missing from census.tsv (AssertionError: expected prune advice)"
fi

if grep -q "wt-clean-no-pr" "$MISSING_OUT/worktree-removals.txt"; then
  fail "missing worktree found in worktree-removals.txt (AssertionError: missing trees must not have removal lines)"
else
  pass "missing worktree has no removal line in worktree-removals.txt"
fi
fi

if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_unknown_repo" ]; then
# 9. Test unknown repo (no GitHub origin or failed gh)
NO_GH_REPO="$TMP/no_gh_repo"
git init "$NO_GH_REPO" >/dev/null
git -C "$NO_GH_REPO" config user.email "test@example.com"
git -C "$NO_GH_REPO" config user.name "Test User"
git -C "$NO_GH_REPO" config commit.gpgsign false
echo "no gh" > "$NO_GH_REPO/file.txt"
git -C "$NO_GH_REPO" add file.txt
git -C "$NO_GH_REPO" commit -m "init" >/dev/null
git -C "$NO_GH_REPO" worktree add -b feat1 "$TMP/no_gh_wt" >/dev/null

NO_GH_OUT="$TMP/no_gh_out"
NO_GH_STDOUT="$TMP/no_gh.stdout"
no_gh_rc=0
"$SCRIPT" --out "$NO_GH_OUT" "$NO_GH_REPO" > "$NO_GH_STDOUT" 2>/dev/null || no_gh_rc=$?
assert_eq "2" "$no_gh_rc" "unknown repo (no origin) is an incomplete census: exit 2"

NO_GH_NAME="$(basename "$NO_GH_REPO")"
NO_GH_SUMMARY=$(grep "^${NO_GH_NAME} " "$NO_GH_STDOUT" || true)
case "$NO_GH_SUMMARY" in
  *"unknown=1"*) pass "unknown repo counted in summary unknown=1" ;;
  *) fail "unknown repo not counted in summary (AssertionError: got [$NO_GH_SUMMARY])" ;;
esac
fi


# 10. (Sol finding 1) Failing git status -> UNKNOWN and preserved branch
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_status_failure_unknown" ]; then
  T10_TMP="$TMP/t10"
  mkdir -p "$T10_TMP"
  T10_ORIGIN="$T10_TMP/origin.git"
  git init --bare "$T10_ORIGIN" >/dev/null
  T10_REPO="$T10_TMP/repo"
  git clone "$T10_ORIGIN" "$T10_REPO" >/dev/null
  git -C "$T10_REPO" config user.email "test@example.com"
  git -C "$T10_REPO" config user.name "Test User"
  git -C "$T10_REPO" config commit.gpgsign false
  echo "init" > "$T10_REPO/README.md"
  git -C "$T10_REPO" add README.md
  git -C "$T10_REPO" commit -m "init" >/dev/null
  git -C "$T10_REPO" branch -M main
  git -C "$T10_REPO" push origin main >/dev/null
  git -C "$T10_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$T10_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T10_REPO" config url."$T10_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  git -C "$T10_REPO" checkout -b b-corrupt >/dev/null
  echo "corrupt feat" > "$T10_REPO/f.txt"
  git -C "$T10_REPO" add f.txt
  git -C "$T10_REPO" commit -m "feat" >/dev/null
  T10_SHA=$(git -C "$T10_REPO" rev-parse HEAD)
  git -C "$T10_REPO" checkout main >/dev/null

  T10_TREES="$T10_TMP/trees"
  mkdir -p "$T10_TREES"
  git -C "$T10_REPO" worktree add "$T10_TREES/wt-corrupt" b-corrupt >/dev/null

  # Corrupt gitdir so git status fails
  echo "gitdir: /nonexistent/corrupt/path" > "$T10_TREES/wt-corrupt/.git"

  T10_FIXTURE="$T10_TMP/fixture.json"
  printf '[{"number": 1, "state": "MERGED", "headRefName": "b-corrupt", "headRefOid": "%s"}]\n' "$T10_SHA" > "$T10_FIXTURE"

  T10_OUT="$T10_TMP/out"
  GH_FIXTURE_JSON="$T10_FIXTURE" "$SCRIPT" --out "$T10_OUT" "$T10_REPO" >/dev/null

  if grep -q "wt-corrupt	b-corrupt	-	#1 MERGED	UNKNOWN" "$T10_OUT/census.tsv" 2>/dev/null && \
     ! grep -q "wt-corrupt" "$T10_OUT/worktree-removals.txt" 2>/dev/null && \
     ! grep -q "b-corrupt" "$T10_OUT/branch-removals.txt" 2>/dev/null; then
    pass "test_status_failure_unknown"
  else
    fail "test_status_failure_unknown (AssertionError: corrupt tree must get UNKNOWN and not be removed)"
  fi
fi

# 11. (Sol finding 2) Remote-delete uses current remote tip via ls-remote, never stale tracking refs
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_remote_remove_uses_ls_remote" ]; then
  T11_TMP="$TMP/t11"
  mkdir -p "$T11_TMP"
  T11_ORIGIN="$T11_TMP/origin.git"
  git init --bare "$T11_ORIGIN" >/dev/null
  T11_REPO="$T11_TMP/repo"
  git clone "$T11_ORIGIN" "$T11_REPO" >/dev/null
  git -C "$T11_REPO" config user.email "test@example.com"
  git -C "$T11_REPO" config user.name "Test User"
  git -C "$T11_REPO" config commit.gpgsign false
  echo "init" > "$T11_REPO/README.md"
  git -C "$T11_REPO" add README.md
  git -C "$T11_REPO" commit -m "init" >/dev/null
  git -C "$T11_REPO" branch -M main
  git -C "$T11_REPO" push origin main >/dev/null
  git -C "$T11_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$T11_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T11_REPO" config url."$T11_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  T11_SHA=$(git -C "$T11_REPO" rev-parse HEAD)
  # Update local tracking ref only; branch does NOT exist on origin
  git -C "$T11_REPO" update-ref refs/remotes/origin/b-stale-tracking "$T11_SHA"

  T11_FIXTURE="$T11_TMP/fixture.json"
  printf '[{"number": 2, "state": "MERGED", "headRefName": "b-stale-tracking", "headRefOid": "%s"}]\n' "$T11_SHA" > "$T11_FIXTURE"

  T11_OUT="$T11_TMP/out"
  GH_FIXTURE_JSON="$T11_FIXTURE" "$SCRIPT" --out "$T11_OUT" "$T11_REPO" >/dev/null

  if ! grep -q "b-stale-tracking" "$T11_OUT/remote-branch-removals.txt" 2>/dev/null; then
    pass "test_remote_remove_uses_ls_remote"
  else
    fail "test_remote_remove_uses_ls_remote (AssertionError: stale tracking ref must not produce remote removal line)"
  fi
fi

# 12. (Claude finding 3) Remote branch whose tip moved past merged PR head -> KEEP-DIVERGED
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_remote_diverged_keep_diverged" ]; then
  T12_TMP="$TMP/t12"
  mkdir -p "$T12_TMP"
  T12_ORIGIN="$T12_TMP/origin.git"
  git init --bare "$T12_ORIGIN" >/dev/null
  T12_REPO="$T12_TMP/repo"
  git clone "$T12_ORIGIN" "$T12_REPO" >/dev/null
  git -C "$T12_REPO" config user.email "test@example.com"
  git -C "$T12_REPO" config user.name "Test User"
  git -C "$T12_REPO" config commit.gpgsign false
  echo "init" > "$T12_REPO/README.md"
  git -C "$T12_REPO" add README.md
  git -C "$T12_REPO" commit -m "init" >/dev/null
  git -C "$T12_REPO" branch -M main
  git -C "$T12_REPO" push origin main >/dev/null
  git -C "$T12_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$T12_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T12_REPO" config url."$T12_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  git -C "$T12_REPO" checkout -b b-remote-div >/dev/null
  echo "v1" > "$T12_REPO/div.txt"
  git -C "$T12_REPO" add div.txt
  git -C "$T12_REPO" commit -m "v1" >/dev/null
  T12_OLD_SHA=$(git -C "$T12_REPO" rev-parse HEAD)

  echo "v2" >> "$T12_REPO/div.txt"
  git -C "$T12_REPO" commit -am "v2" >/dev/null
  T12_NEW_SHA=$(git -C "$T12_REPO" rev-parse HEAD)

  git -C "$T12_REPO" push origin b-remote-div >/dev/null
  git -C "$T12_REPO" checkout main >/dev/null
  git -C "$T12_REPO" branch -D b-remote-div >/dev/null

  T12_FIXTURE="$T12_TMP/fixture.json"
  printf '[{"number": 3, "state": "MERGED", "headRefName": "b-remote-div", "headRefOid": "%s"}]\n' "$T12_OLD_SHA" > "$T12_FIXTURE"

  T12_OUT="$T12_TMP/out"
  GH_FIXTURE_JSON="$T12_FIXTURE" "$SCRIPT" --out "$T12_OUT" "$T12_REPO" >/dev/null

  if grep -q "origin/b-remote-div	b-remote-div	-	#3 MERGED	KEEP-DIVERGED" "$T12_OUT/census.tsv" 2>/dev/null && \
     ! grep -q "b-remote-div" "$T12_OUT/remote-branch-removals.txt" 2>/dev/null; then
    pass "test_remote_diverged_keep_diverged"
  else
    fail "test_remote_diverged_keep_diverged (AssertionError: remote branch past PR head must be KEEP-DIVERGED)"
  fi
fi

# 13. (Sol+Claude finding 4) Shell quoting with printf %q
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_shell_quote_removal_commands" ]; then
  T13_TMP="$TMP/t13"
  mkdir -p "$T13_TMP"
  T13_ORIGIN="$T13_TMP/origin space.git"
  git init --bare "$T13_ORIGIN" >/dev/null
  T13_REPO="$T13_TMP/repo with spaces"
  git clone "$T13_ORIGIN" "$T13_REPO" >/dev/null
  git -C "$T13_REPO" config user.email "test@example.com"
  git -C "$T13_REPO" config user.name "Test User"
  git -C "$T13_REPO" config commit.gpgsign false
  echo "init" > "$T13_REPO/README.md"
  git -C "$T13_REPO" add README.md
  git -C "$T13_REPO" commit -m "init" >/dev/null
  git -C "$T13_REPO" branch -M main
  git -C "$T13_REPO" push origin main >/dev/null
  git -C "$T13_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$T13_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T13_REPO" config url."$T13_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  EVIL_BRANCH='evil;>PWNED'
  git -C "$T13_REPO" checkout -b "$EVIL_BRANCH" >/dev/null
  echo "evil" > "$T13_REPO/evil.txt"
  git -C "$T13_REPO" add evil.txt
  git -C "$T13_REPO" commit -m "evil" >/dev/null
  T13_SHA=$(git -C "$T13_REPO" rev-parse HEAD)
  git -C "$T13_REPO" checkout main >/dev/null

  T13_TREES="$T13_TMP/trees with spaces"
  mkdir -p "$T13_TREES"
  git -C "$T13_REPO" worktree add "$T13_TREES/wt space" "$EVIL_BRANCH" >/dev/null

  T13_FIXTURE="$T13_TMP/fixture.json"
  printf '[{"number": 4, "state": "MERGED", "headRefName": "evil;>PWNED", "headRefOid": "%s"}]\n' "$T13_SHA" > "$T13_FIXTURE"

  T13_OUT="$T13_TMP/out"
  GH_FIXTURE_JSON="$T13_FIXTURE" "$SCRIPT" --out "$T13_OUT" "$T13_REPO" >/dev/null

  WT_FILE="$T13_OUT/worktree-removals.txt"
  B_FILE="$T13_OUT/branch-removals.txt"

  wt_line_count=$(grep -c . "$WT_FILE" || true)
  b_line_count=$(grep -c . "$B_FILE" || true)

  if bash -n "$WT_FILE" 2>/dev/null && bash -n "$B_FILE" 2>/dev/null && \
     [ "$wt_line_count" -eq 1 ] && [ "$b_line_count" -eq 1 ] && \
     grep -F -q 'repo\ with\ spaces' "$WT_FILE" && \
     grep -F -q 'wt\ space' "$WT_FILE" && \
     grep -F -q 'evil\;\>PWNED' "$B_FILE"; then
    pass "test_shell_quote_removal_commands"
  else
    fail "test_shell_quote_removal_commands (AssertionError: removal files must safely escape paths and special characters)"
  fi
fi

# 14. (Sol finding 5) Default branch trunk protection & fail-closed on unresolved default branch
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_default_branch_trunk_and_fail_closed" ]; then
  T14_TMP="$TMP/t14"
  mkdir -p "$T14_TMP"
  T14_ORIGIN="$T14_TMP/origin.git"
  git init --bare -b trunk "$T14_ORIGIN" >/dev/null
  T14_REPO="$T14_TMP/repo"
  git clone "$T14_ORIGIN" "$T14_REPO" >/dev/null
  git -C "$T14_REPO" config user.email "test@example.com"
  git -C "$T14_REPO" config user.name "Test User"
  git -C "$T14_REPO" config commit.gpgsign false
  echo "trunk" > "$T14_REPO/README.md"
  git -C "$T14_REPO" add README.md
  git -C "$T14_REPO" commit -m "init" >/dev/null
  git -C "$T14_REPO" push origin trunk >/dev/null
  git -C "$T14_ORIGIN" symbolic-ref HEAD refs/heads/trunk
  git -C "$T14_REPO" update-ref -d refs/remotes/origin/HEAD 2>/dev/null || true
  git -C "$T14_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T14_REPO" config url."$T14_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  T14_SHA=$(git -C "$T14_REPO" rev-parse HEAD)
  T14_FIXTURE="$T14_TMP/fixture.json"
  printf '[{"number": 5, "state": "MERGED", "headRefName": "trunk", "headRefOid": "%s"}]\n' "$T14_SHA" > "$T14_FIXTURE"

  T14_OUT="$T14_TMP/out"
  GH_FIXTURE_JSON="$T14_FIXTURE" "$SCRIPT" --out "$T14_OUT" "$T14_REPO" >/dev/null

  # Part 2: fail closed when default branch cannot be resolved
  T14_OUT2="$T14_TMP/out2"
  git -C "$T14_REPO" config --unset "url.$T14_ORIGIN.insteadOf"
  T14_STDOUT="$T14_TMP/out2.stdout"
  GH_FIXTURE_JSON="$T14_FIXTURE" "$SCRIPT" --out "$T14_OUT2" "$T14_REPO" > "$T14_STDOUT" 2>/dev/null || true

  if ! grep -q "trunk" "$T14_OUT/branch-removals.txt" 2>/dev/null && \
     ! grep -q "trunk" "$T14_OUT/remote-branch-removals.txt" 2>/dev/null && \
     grep -q "trunk.*UNKNOWN" "$T14_OUT2/census.tsv" 2>/dev/null && \
     ! grep -q "trunk" "$T14_OUT2/branch-removals.txt" 2>/dev/null && \
     ! grep -q "trunk" "$T14_OUT2/remote-branch-removals.txt" 2>/dev/null && \
     grep -q "unknown=1" "$T14_STDOUT" 2>/dev/null; then
    pass "test_default_branch_trunk_and_fail_closed"
  else
    fail "test_default_branch_trunk_and_fail_closed (AssertionError: trunk must be protected and unresolved default branch must fail closed)"
  fi
fi

# 15. (Sol finding 6) KEEP-OPEN and KEEP-NO-PR rows emitted in census.tsv
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_open_and_no_pr_branches_census" ]; then
  T15_TMP="$TMP/t15"
  mkdir -p "$T15_TMP"
  T15_ORIGIN="$T15_TMP/origin.git"
  git init --bare "$T15_ORIGIN" >/dev/null
  T15_REPO="$T15_TMP/repo"
  git clone "$T15_ORIGIN" "$T15_REPO" >/dev/null
  git -C "$T15_REPO" config user.email "test@example.com"
  git -C "$T15_REPO" config user.name "Test User"
  git -C "$T15_REPO" config commit.gpgsign false
  echo "init" > "$T15_REPO/README.md"
  git -C "$T15_REPO" add README.md
  git -C "$T15_REPO" commit -m "init" >/dev/null
  git -C "$T15_REPO" branch -M main
  git -C "$T15_REPO" push origin main >/dev/null
  git -C "$T15_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$T15_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T15_REPO" config url."$T15_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  git -C "$T15_REPO" checkout -b b-local-open >/dev/null
  echo "1" > "$T15_REPO/f1.txt"
  git -C "$T15_REPO" add f1.txt
  git -C "$T15_REPO" commit -m "1" >/dev/null

  git -C "$T15_REPO" checkout -b b-local-no-pr >/dev/null
  echo "2" > "$T15_REPO/f2.txt"
  git -C "$T15_REPO" add f2.txt
  git -C "$T15_REPO" commit -m "2" >/dev/null

  git -C "$T15_REPO" checkout -b b-origin-open >/dev/null
  echo "3" > "$T15_REPO/f3.txt"
  git -C "$T15_REPO" add f3.txt
  git -C "$T15_REPO" commit -m "3" >/dev/null
  git -C "$T15_REPO" push origin b-origin-open >/dev/null

  git -C "$T15_REPO" checkout -b b-origin-no-pr >/dev/null
  echo "4" > "$T15_REPO/f4.txt"
  git -C "$T15_REPO" add f4.txt
  git -C "$T15_REPO" commit -m "4" >/dev/null
  git -C "$T15_REPO" push origin b-origin-no-pr >/dev/null

  git -C "$T15_REPO" checkout main >/dev/null
  git -C "$T15_REPO" branch -D b-origin-open >/dev/null
  git -C "$T15_REPO" branch -D b-origin-no-pr >/dev/null

  T15_FIXTURE="$T15_TMP/fixture.json"
  printf '[{"number": 10, "state": "OPEN", "headRefName": "b-local-open", "headRefOid": "abc"}, {"number": 11, "state": "OPEN", "headRefName": "b-origin-open", "headRefOid": "def"}]\n' > "$T15_FIXTURE"

  T15_OUT="$T15_TMP/out"
  GH_FIXTURE_JSON="$T15_FIXTURE" "$SCRIPT" --out "$T15_OUT" "$T15_REPO" >/dev/null

  if grep -q "branch	b-local-open	b-local-open	-	#10 OPEN	KEEP-OPEN" "$T15_OUT/census.tsv" 2>/dev/null && \
     grep -q "branch	b-local-no-pr	b-local-no-pr	-	no-pr	KEEP-NO-PR" "$T15_OUT/census.tsv" 2>/dev/null && \
     grep -q "remote	origin/b-origin-open	b-origin-open	-	#11 OPEN	KEEP-OPEN" "$T15_OUT/census.tsv" 2>/dev/null && \
     grep -q "remote	origin/b-origin-no-pr	b-origin-no-pr	-	no-pr	KEEP-NO-PR" "$T15_OUT/census.tsv" 2>/dev/null; then
    pass "test_open_and_no_pr_branches_census"
  else
    fail "test_open_and_no_pr_branches_census (AssertionError: open and no-pr branches must emit rows in census.tsv)"
  fi
fi

# 16. (Claude finding 7) Dirty count line counting & invalid REPO_PATH exit 2
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_dirty_count_and_invalid_repo_exit_2" ]; then
  T16_TMP="$TMP/t16"
  mkdir -p "$T16_TMP"
  T16_ORIGIN="$T16_TMP/origin.git"
  git init --bare "$T16_ORIGIN" >/dev/null
  T16_REPO="$T16_TMP/repo"
  git clone "$T16_ORIGIN" "$T16_REPO" >/dev/null
  git -C "$T16_REPO" config user.email "test@example.com"
  git -C "$T16_REPO" config user.name "Test User"
  git -C "$T16_REPO" config commit.gpgsign false
  echo "init" > "$T16_REPO/README.md"
  git -C "$T16_REPO" add README.md
  git -C "$T16_REPO" commit -m "init" >/dev/null
  git -C "$T16_REPO" branch -M main
  git -C "$T16_REPO" push origin main >/dev/null
  git -C "$T16_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$T16_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T16_REPO" config url."$T16_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  git -C "$T16_REPO" checkout -b b-dirty-spaces >/dev/null
  echo "base" > "$T16_REPO/base.txt"
  git -C "$T16_REPO" add base.txt
  git -C "$T16_REPO" commit -m "base" >/dev/null
  T16_SHA=$(git -C "$T16_REPO" rev-parse HEAD)
  git -C "$T16_REPO" checkout main >/dev/null

  T16_TREES="$T16_TMP/trees"
  mkdir -p "$T16_TREES"
  git -C "$T16_REPO" worktree add "$T16_TREES/wt-dirty-spaces" b-dirty-spaces >/dev/null
  echo "uncommitted" > "$T16_TREES/wt-dirty-spaces/name with spaces.txt"

  T16_FIXTURE="$T16_TMP/fixture.json"
  printf '[{"number": 20, "state": "MERGED", "headRefName": "b-dirty-spaces", "headRefOid": "%s"}]\n' "$T16_SHA" > "$T16_FIXTURE"

  T16_OUT="$T16_TMP/out"
  GH_FIXTURE_JSON="$T16_FIXTURE" "$SCRIPT" --out "$T16_OUT" "$T16_REPO" >/dev/null

  T16_OUT2="$T16_TMP/out2"
  T16_STDERR="$T16_TMP/err.log"
  t16_exit=0
  GH_FIXTURE_JSON="$T16_FIXTURE" "$SCRIPT" --out "$T16_OUT2" "$T16_REPO" "/nonexistent/fake/path" 2> "$T16_STDERR" || t16_exit=$?

  if grep -q "wt-dirty-spaces	b-dirty-spaces	1	#20 MERGED	KEEP-DIRTY" "$T16_OUT/census.tsv" 2>/dev/null && \
     [ "$t16_exit" -eq 2 ] && \
     grep -q "not a git repository" "$T16_STDERR" 2>/dev/null && \
     grep -q "wt-dirty-spaces" "$T16_OUT2/census.tsv" 2>/dev/null; then
    pass "test_dirty_count_and_invalid_repo_exit_2"
  else
    fail "test_dirty_count_and_invalid_repo_exit_2 (AssertionError: dirty count must be accurate and invalid repo arg must exit 2)"
  fi
fi

# 17. (Sol finding 1) Remote deletion has lease; advanced remote branch push is rejected and survives
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_remote_remove_lease_rejects_advanced" ]; then
  T17_TMP="$TMP/t17"
  mkdir -p "$T17_TMP"
  T17_ORIGIN="$T17_TMP/origin.git"
  git init --bare "$T17_ORIGIN" >/dev/null
  T17_REPO="$T17_TMP/repo"
  git clone "$T17_ORIGIN" "$T17_REPO" >/dev/null
  git -C "$T17_REPO" config user.email "test@example.com"
  git -C "$T17_REPO" config user.name "Test User"
  git -C "$T17_REPO" config commit.gpgsign false
  echo "init" > "$T17_REPO/README.md"
  git -C "$T17_REPO" add README.md
  git -C "$T17_REPO" commit -m "init" >/dev/null
  git -C "$T17_REPO" branch -M main
  git -C "$T17_REPO" push origin main >/dev/null
  git -C "$T17_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$T17_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T17_REPO" config url."$T17_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  git -C "$T17_REPO" checkout -b b-remote-lease >/dev/null
  echo "v1" > "$T17_REPO/lease.txt"
  git -C "$T17_REPO" add lease.txt
  git -C "$T17_REPO" commit -m "v1" >/dev/null
  T17_OLD_SHA=$(git -C "$T17_REPO" rev-parse HEAD)
  git -C "$T17_REPO" push origin b-remote-lease >/dev/null
  git -C "$T17_REPO" checkout main >/dev/null

  T17_FIXTURE="$T17_TMP/fixture.json"
  printf '[{"number": 17, "state": "MERGED", "headRefName": "b-remote-lease", "headRefOid": "%s"}]\n' "$T17_OLD_SHA" > "$T17_FIXTURE"

  T17_OUT="$T17_TMP/out"
  GH_FIXTURE_JSON="$T17_FIXTURE" "$SCRIPT" --out "$T17_OUT" "$T17_REPO" >/dev/null

  # Advance remote branch b-remote-lease on origin after census
  git -C "$T17_REPO" checkout b-remote-lease >/dev/null
  echo "v2 advanced" >> "$T17_REPO/lease.txt"
  git -C "$T17_REPO" commit -am "v2 advanced" >/dev/null
  T17_ADV_SHA=$(git -C "$T17_REPO" rev-parse HEAD)
  git -C "$T17_REPO" push origin b-remote-lease >/dev/null
  git -C "$T17_REPO" checkout main >/dev/null

  # Run the generated remote removal line
  t17_push_rc=0
  bash "$T17_OUT/remote-branch-removals.txt" >/dev/null 2>&1 || t17_push_rc=$?

  t17_survived_sha=$(git -C "$T17_ORIGIN" rev-parse refs/heads/b-remote-lease 2>/dev/null || true)

  if [ "$t17_push_rc" -ne 0 ] && [ "$t17_survived_sha" = "$T17_ADV_SHA" ]; then
    pass "test_remote_remove_lease_rejects_advanced"
  else
    fail "test_remote_remove_lease_rejects_advanced (AssertionError: advanced remote branch must reject push and survive)"
  fi
fi

# 18. (Sol finding 2) Option-like branch names (--all and -f) are not parsed as git options
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_option_like_branch_names" ]; then
  T18_TMP="$TMP/t18"
  mkdir -p "$T18_TMP"
  T18_ORIGIN="$T18_TMP/origin.git"
  git init --bare "$T18_ORIGIN" >/dev/null
  T18_REPO="$T18_TMP/repo"
  git clone "$T18_ORIGIN" "$T18_REPO" >/dev/null
  git -C "$T18_REPO" config user.email "test@example.com"
  git -C "$T18_REPO" config user.name "Test User"
  git -C "$T18_REPO" config commit.gpgsign false
  echo "init" > "$T18_REPO/README.md"
  git -C "$T18_REPO" add README.md
  git -C "$T18_REPO" commit -m "init" >/dev/null
  git -C "$T18_REPO" branch -M main
  git -C "$T18_REPO" push origin main >/dev/null
  git -C "$T18_ORIGIN" symbolic-ref HEAD refs/heads/main
  git -C "$T18_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T18_REPO" config url."$T18_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  T18_MAIN_SHA=$(git -C "$T18_REPO" rev-parse HEAD)

  # Create branch --all via update-ref
  git -C "$T18_REPO" update-ref refs/heads/--all "$T18_MAIN_SHA"
  git -C "$T18_REPO" push origin refs/heads/--all:refs/heads/--all >/dev/null

  # Create branch -f via update-ref
  git -C "$T18_REPO" update-ref refs/heads/-f "$T18_MAIN_SHA"
  git -C "$T18_REPO" push origin refs/heads/-f:refs/heads/-f >/dev/null

  T18_FIXTURE="$T18_TMP/fixture.json"
  printf '[{"number": 181, "state": "MERGED", "headRefName": "--all", "headRefOid": "%s"}, {"number": 182, "state": "MERGED", "headRefName": "-f", "headRefOid": "%s"}]\n' "$T18_MAIN_SHA" "$T18_MAIN_SHA" > "$T18_FIXTURE"

  T18_OUT="$T18_TMP/out"
  GH_FIXTURE_JSON="$T18_FIXTURE" "$SCRIPT" --out "$T18_OUT" "$T18_REPO" >/dev/null

  t18_branch_rc=0
  bash "$T18_OUT/branch-removals.txt" >/dev/null 2>&1 || t18_branch_rc=$?

  t18_remote_rc=0
  bash "$T18_OUT/remote-branch-removals.txt" >/dev/null 2>&1 || t18_remote_rc=$?

  t18_all_local_deleted=0
  git -C "$T18_REPO" show-ref --verify --quiet refs/heads/--all || t18_all_local_deleted=1

  t18_f_local_deleted=0
  git -C "$T18_REPO" show-ref --verify --quiet refs/heads/-f || t18_f_local_deleted=1

  t18_all_remote_deleted=0
  git -C "$T18_ORIGIN" show-ref --verify --quiet refs/heads/--all || t18_all_remote_deleted=1

  t18_f_remote_deleted=0
  git -C "$T18_ORIGIN" show-ref --verify --quiet refs/heads/-f || t18_f_remote_deleted=1

  if [ "$t18_branch_rc" -eq 0 ] && [ "$t18_remote_rc" -eq 0 ] && \
     [ "$t18_all_local_deleted" -eq 1 ] && [ "$t18_f_local_deleted" -eq 1 ] && \
     [ "$t18_all_remote_deleted" -eq 1 ] && [ "$t18_f_remote_deleted" -eq 1 ]; then
    pass "test_option_like_branch_names"
  else
    fail "test_option_like_branch_names (AssertionError: option-like branch names must be deleted cleanly with -- guard)"
  fi
fi

# 19. (Sol finding 3) Unresolved origin HEAD symref produces UNKNOWN branch rows and zero removal lines
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_origin_no_head_symref_emits_unknown_no_removals" ]; then
  T19_TMP="$TMP/t19"
  mkdir -p "$T19_TMP"
  T19_ORIGIN="$T19_TMP/origin.git"
  git init --bare "$T19_ORIGIN" >/dev/null
  T19_REPO="$T19_TMP/repo"
  git clone "$T19_ORIGIN" "$T19_REPO" >/dev/null
  git -C "$T19_REPO" config user.email "test@example.com"
  git -C "$T19_REPO" config user.name "Test User"
  git -C "$T19_REPO" config commit.gpgsign false
  echo "init" > "$T19_REPO/README.md"
  git -C "$T19_REPO" add README.md
  git -C "$T19_REPO" commit -m "init" >/dev/null
  git -C "$T19_REPO" branch -M main
  git -C "$T19_REPO" push origin main >/dev/null

  git -C "$T19_REPO" checkout -b b-nohead >/dev/null
  echo "feature" > "$T19_REPO/feat.txt"
  git -C "$T19_REPO" add feat.txt
  git -C "$T19_REPO" commit -m "feature" >/dev/null
  T19_SHA=$(git -C "$T19_REPO" rev-parse HEAD)
  git -C "$T19_REPO" push origin b-nohead >/dev/null
  git -C "$T19_REPO" checkout main >/dev/null

  # Point origin HEAD at an unborn branch so ls-remote --symref cannot resolve HEAD
  git -C "$T19_ORIGIN" symbolic-ref HEAD refs/heads/unborn-nohead

  git -C "$T19_REPO" remote set-url origin "https://github.com/smithadifd/scratch-fixture.git"
  git -C "$T19_REPO" config url."$T19_ORIGIN".insteadOf "https://github.com/smithadifd/scratch-fixture.git"

  T19_FIXTURE="$T19_TMP/fixture.json"
  printf '[{"number": 19, "state": "MERGED", "headRefName": "b-nohead", "headRefOid": "%s"}]\n' "$T19_SHA" > "$T19_FIXTURE"

  T19_OUT="$T19_TMP/out"
  t19_rc=0
  GH_FIXTURE_JSON="$T19_FIXTURE" "$SCRIPT" --out "$T19_OUT" "$T19_REPO" >/dev/null 2>&1 || t19_rc=$?
  assert_eq "2" "$t19_rc" "test_origin_no_head_symref_emits_unknown_no_removals: exit code 2 (incomplete census)"

  t19_b_removals=0
  if [ -f "$T19_OUT/branch-removals.txt" ]; then
    t19_b_removals=$(grep -c . "$T19_OUT/branch-removals.txt" || true)
  fi

  t19_r_removals=0
  if [ -f "$T19_OUT/remote-branch-removals.txt" ]; then
    t19_r_removals=$(grep -c . "$T19_OUT/remote-branch-removals.txt" || true)
  fi

  t19_wt_removals=0
  if [ -f "$T19_OUT/worktree-removals.txt" ]; then
    t19_wt_removals=$(grep -c . "$T19_OUT/worktree-removals.txt" || true)
  fi

  if grep -q "branch	b-nohead	b-nohead	-	#19 MERGED	UNKNOWN" "$T19_OUT/census.tsv" 2>/dev/null && \
     grep -q "remote	origin/b-nohead	b-nohead	-	#19 MERGED	UNKNOWN" "$T19_OUT/census.tsv" 2>/dev/null && \
     [ "$t19_b_removals" -eq 0 ] && \
     [ "$t19_r_removals" -eq 0 ] && \
     [ "$t19_wt_removals" -eq 0 ]; then
    pass "test_origin_no_head_symref_emits_unknown_no_removals"
  else
    fail "test_origin_no_head_symref_emits_unknown_no_removals (AssertionError: origin with no HEAD symref must produce UNKNOWN branch rows and zero removals)"
  fi
fi

# 20. gh pr list fails while ls-remote succeeds: every branch is UNKNOWN, no removals, a warning, exit 2
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_gh_failure_emits_unknown_and_exits_2" ]; then
  new_census_repo "$TMP/t20"
  T20_REPO="$NR_REPO"
  T20_ORIGIN="$NR_ORIGIN"
  new_census_branch "$T20_REPO" b-gh-local
  git -C "$T20_REPO" push origin b-gh-local >/dev/null 2>&1
  new_census_branch "$T20_REPO" b-gh-remote
  git -C "$T20_REPO" push origin b-gh-remote >/dev/null 2>&1
  git -C "$T20_REPO" branch -D b-gh-remote >/dev/null
  new_census_branch "$T20_REPO" b-gh-wt
  git -C "$T20_REPO" push origin b-gh-wt >/dev/null 2>&1
  mkdir -p "$TMP/t20/trees"
  git -C "$T20_REPO" worktree add "$TMP/t20/trees/wt-gh" b-gh-wt >/dev/null 2>&1

  T20_BIN="$TMP/t20/bin"
  mkdir -p "$T20_BIN"
  printf '#!/usr/bin/env bash\necho "gh stub: forced failure" >&2\nexit 1\n' > "$T20_BIN/gh"
  chmod +x "$T20_BIN/gh"

  T20_OUT="$TMP/t20/out"
  T20_STDOUT="$TMP/t20/stdout"
  T20_STDERR="$TMP/t20/stderr"
  t20_rc=0
  PATH="$T20_BIN:$PATH" "$SCRIPT" --out "$T20_OUT" "$T20_REPO" > "$T20_STDOUT" 2> "$T20_STDERR" || t20_rc=$?

  t20_branch_rows=$(awk -F'\t' '$2 == "branch"' "$T20_OUT/census.tsv" | wc -l | tr -d ' ')
  t20_branch_unknown=$(awk -F'\t' '$2 == "branch" && $7 == "UNKNOWN"' "$T20_OUT/census.tsv" | wc -l | tr -d ' ')
  t20_remote_rows=$(awk -F'\t' '$2 == "remote"' "$T20_OUT/census.tsv" | wc -l | tr -d ' ')
  t20_remote_unknown=$(awk -F'\t' '$2 == "remote" && $7 == "UNKNOWN"' "$T20_OUT/census.tsv" | wc -l | tr -d ' ')
  t20_tree_unknown=$(awk -F'\t' '$2 == "tree" && $7 == "UNKNOWN"' "$T20_OUT/census.tsv" | wc -l | tr -d ' ')
  t20_warned=0
  grep -q "worktree-census: repo: gh pr list failed" "$T20_STDERR" 2>/dev/null && t20_warned=1

  assert_eq "2" "$t20_rc" "test_gh_failure_emits_unknown_and_exits_2: exit code 2 (incomplete census)"
  assert_eq "1" "$t20_warned" "test_gh_failure_emits_unknown_and_exits_2: stderr names the repository and the gh pr list failure"
  assert_eq "3" "$t20_branch_rows" "test_gh_failure_emits_unknown_and_exits_2: one row per local branch (main, b-gh-local, b-gh-wt)"
  assert_eq "3" "$t20_branch_unknown" "test_gh_failure_emits_unknown_and_exits_2: every local branch row is UNKNOWN"
  assert_eq "4" "$t20_remote_rows" "test_gh_failure_emits_unknown_and_exits_2: one row per remote branch (main, b-gh-local, b-gh-remote, b-gh-wt)"
  assert_eq "4" "$t20_remote_unknown" "test_gh_failure_emits_unknown_and_exits_2: every remote branch row is UNKNOWN"
  assert_eq "1" "$t20_tree_unknown" "test_gh_failure_emits_unknown_and_exits_2: linked worktree row is UNKNOWN"
  for t20_f in worktree-removals.txt branch-removals.txt remote-branch-removals.txt; do
    if [ -s "$T20_OUT/$t20_f" ]; then
      fail "test_gh_failure_emits_unknown_and_exits_2: $t20_f must be empty (AssertionError: got [$(cat "$T20_OUT/$t20_f")])"
    else
      pass "test_gh_failure_emits_unknown_and_exits_2: $t20_f is empty"
    fi
  done
fi

# 21. A local branch that advanced after the census is not deleted by the generated removal file
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_branch_removal_refuses_moved_tip" ]; then
  new_census_repo "$TMP/t21"
  T21_REPO="$NR_REPO"
  new_census_branch "$T21_REPO" b-adv
  T21_OLD_SHA="$NR_SHA"
  T21_FIXTURE="$TMP/t21/fixture.json"
  printf '[{"number": 21, "state": "MERGED", "headRefName": "b-adv", "headRefOid": "%s"}]\n' "$T21_OLD_SHA" > "$T21_FIXTURE"
  T21_OUT="$TMP/t21/out"
  GH_FIXTURE_JSON="$T21_FIXTURE" "$SCRIPT" --out "$T21_OUT" "$T21_REPO" >/dev/null

  # Advance the branch after the census
  git -C "$T21_REPO" checkout -q b-adv
  echo "advanced" >> "$T21_REPO/b-adv.txt"
  git -C "$T21_REPO" commit -am "advanced after census" >/dev/null
  T21_NEW_SHA=$(git -C "$T21_REPO" rev-parse HEAD)
  git -C "$T21_REPO" checkout -q main

  t21_rc=0
  bash "$T21_OUT/branch-removals.txt" >/dev/null 2>&1 || t21_rc=$?
  t21_tip=$(git -C "$T21_REPO" rev-parse refs/heads/b-adv 2>/dev/null || true)

  assert_eq "$T21_NEW_SHA" "$t21_tip" "test_branch_removal_refuses_moved_tip: advanced branch survives at its new tip"
  if [ "$t21_rc" -ne 0 ]; then
    pass "test_branch_removal_refuses_moved_tip: removal file exits non-zero"
  else
    fail "test_branch_removal_refuses_moved_tip: removal file exits non-zero (AssertionError: got exit 0 for an advanced branch)"
  fi
fi

# 22. A local branch checked out in any worktree at run time is not deleted
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_branch_removal_refuses_checked_out" ]; then
  new_census_repo "$TMP/t22"
  T22_REPO="$NR_REPO"
  new_census_branch "$T22_REPO" b-co-wt
  T22_WT_SHA="$NR_SHA"
  new_census_branch "$T22_REPO" b-co-primary
  T22_PRIMARY_SHA="$NR_SHA"
  T22_FIXTURE="$TMP/t22/fixture.json"
  printf '[{"number": 22, "state": "MERGED", "headRefName": "b-co-wt", "headRefOid": "%s"}, {"number": 23, "state": "MERGED", "headRefName": "b-co-primary", "headRefOid": "%s"}]\n' "$T22_WT_SHA" "$T22_PRIMARY_SHA" > "$T22_FIXTURE"
  T22_OUT="$TMP/t22/out"
  GH_FIXTURE_JSON="$T22_FIXTURE" "$SCRIPT" --out "$T22_OUT" "$T22_REPO" >/dev/null

  # After the census: one branch is checked out in a linked worktree, the other in the primary tree
  mkdir -p "$TMP/t22/trees"
  git -C "$T22_REPO" worktree add "$TMP/t22/trees/wt-co" b-co-wt >/dev/null 2>&1
  git -C "$T22_REPO" checkout -q b-co-primary

  grep -F "update-ref -d refs/heads/b-co-wt " "$T22_OUT/branch-removals.txt" > "$TMP/t22/line-wt.sh"
  grep -F "update-ref -d refs/heads/b-co-primary " "$T22_OUT/branch-removals.txt" > "$TMP/t22/line-primary.sh"
  t22_wt_rc=0
  bash "$TMP/t22/line-wt.sh" >/dev/null 2>&1 || t22_wt_rc=$?
  t22_primary_rc=0
  bash "$TMP/t22/line-primary.sh" >/dev/null 2>&1 || t22_primary_rc=$?
  t22_wt_tip=$(git -C "$T22_REPO" rev-parse refs/heads/b-co-wt 2>/dev/null || true)
  t22_primary_tip=$(git -C "$T22_REPO" rev-parse refs/heads/b-co-primary 2>/dev/null || true)

  assert_eq "$T22_WT_SHA" "$t22_wt_tip" "test_branch_removal_refuses_checked_out: branch checked out in a linked worktree survives"
  assert_eq "$T22_PRIMARY_SHA" "$t22_primary_tip" "test_branch_removal_refuses_checked_out: branch checked out in the primary tree survives"
  if [ "$t22_wt_rc" -ne 0 ] && [ "$t22_primary_rc" -ne 0 ]; then
    pass "test_branch_removal_refuses_checked_out: both removal commands exit non-zero"
  else
    fail "test_branch_removal_refuses_checked_out: both removal commands exit non-zero (AssertionError: linked worktree rc=$t22_wt_rc, primary rc=$t22_primary_rc)"
  fi
fi

# 23. An unmoved, unattached branch is deleted by the generated removal file
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_branch_removal_deletes_unmoved_unattached" ]; then
  new_census_repo "$TMP/t23"
  T23_REPO="$NR_REPO"
  new_census_branch "$T23_REPO" b-free
  T23_FIXTURE="$TMP/t23/fixture.json"
  printf '[{"number": 24, "state": "MERGED", "headRefName": "b-free", "headRefOid": "%s"}]\n' "$NR_SHA" > "$T23_FIXTURE"
  T23_OUT="$TMP/t23/out"
  GH_FIXTURE_JSON="$T23_FIXTURE" "$SCRIPT" --out "$T23_OUT" "$T23_REPO" >/dev/null

  t23_rc=0
  bash "$T23_OUT/branch-removals.txt" >/dev/null 2>&1 || t23_rc=$?
  t23_gone=0
  git -C "$T23_REPO" show-ref --verify --quiet refs/heads/b-free || t23_gone=1

  assert_eq "0" "$t23_rc" "test_branch_removal_deletes_unmoved_unattached: removal file exits 0"
  assert_eq "1" "$t23_gone" "test_branch_removal_deletes_unmoved_unattached: branch is deleted"
fi

# 24. ls-remote fails and gh fails: one diagnostic naming the repository and both causes, exit 2, no removals
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_remote_and_gh_failure_exits_2" ]; then
  new_census_repo "$TMP/t24"
  T24_REPO="$NR_REPO"
  new_census_branch "$T24_REPO" b-both-merged
  T24_SHA="$NR_SHA"
  git -C "$T24_REPO" push origin b-both-merged >/dev/null 2>&1
  mkdir -p "$TMP/t24/trees"
  git -C "$T24_REPO" worktree add "$TMP/t24/trees/wt-both" b-both-merged >/dev/null 2>&1
  break_census_remote "$T24_REPO" "$NR_ORIGIN"

  T24_BIN="$TMP/t24/bin"
  mkdir -p "$T24_BIN"
  printf '#!/usr/bin/env bash\necho "gh stub: forced failure" >&2\nexit 1\n' > "$T24_BIN/gh"
  chmod +x "$T24_BIN/gh"

  T24_OUT="$TMP/t24/out"
  T24_STDERR="$TMP/t24/stderr"
  t24_rc=0
  PATH="$T24_BIN:$PATH" "$SCRIPT" --out "$T24_OUT" "$T24_REPO" > "$TMP/t24/stdout" 2> "$T24_STDERR" || t24_rc=$?

  t24_diag=$(grep -c '^worktree-census: repo: ' "$T24_STDERR" || true)
  t24_remote=$(grep -c 'remote heads could not be read from origin' "$T24_STDERR" || true)
  t24_gh=$(grep -c 'gh pr list failed' "$T24_STDERR" || true)

  assert_eq "2" "$t24_rc" "test_remote_and_gh_failure_exits_2: exit code 2 (incomplete census)"
  assert_eq "1" "$t24_diag" "test_remote_and_gh_failure_exits_2: exactly one diagnostic naming the repository"
  assert_eq "1" "$t24_remote" "test_remote_and_gh_failure_exits_2: diagnostic names the remote-head cause"
  assert_eq "1" "$t24_gh" "test_remote_and_gh_failure_exits_2: diagnostic names the gh cause"
  for t24_f in worktree-removals.txt branch-removals.txt remote-branch-removals.txt; do
    if [ -s "$T24_OUT/$t24_f" ]; then
      fail "test_remote_and_gh_failure_exits_2: $t24_f must be empty (AssertionError: got [$(cat "$T24_OUT/$t24_f")])"
    else
      pass "test_remote_and_gh_failure_exits_2: $t24_f is empty"
    fi
  done
fi

# 25. ls-remote fails while gh succeeds: diagnostic naming the remote-head cause, exit 2, no removals
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_remote_failure_exits_2" ]; then
  new_census_repo "$TMP/t25"
  T25_REPO="$NR_REPO"
  new_census_branch "$T25_REPO" b-rem-merged
  T25_SHA="$NR_SHA"
  new_census_branch "$T25_REPO" b-rem-local
  T25_LOCAL_SHA="$NR_SHA"
  git -C "$T25_REPO" push origin b-rem-merged >/dev/null 2>&1
  mkdir -p "$TMP/t25/trees"
  git -C "$T25_REPO" worktree add "$TMP/t25/trees/wt-rem" b-rem-merged >/dev/null 2>&1
  break_census_remote "$T25_REPO" "$NR_ORIGIN"

  T25_FIXTURE="$TMP/t25/fixture.json"
  printf '[{"number": 25, "state": "MERGED", "headRefName": "b-rem-merged", "headRefOid": "%s"}, {"number": 26, "state": "MERGED", "headRefName": "b-rem-local", "headRefOid": "%s"}]\n' "$T25_SHA" "$T25_LOCAL_SHA" > "$T25_FIXTURE"

  T25_OUT="$TMP/t25/out"
  T25_STDERR="$TMP/t25/stderr"
  t25_rc=0
  GH_FIXTURE_JSON="$T25_FIXTURE" "$SCRIPT" --out "$T25_OUT" "$T25_REPO" > "$TMP/t25/stdout" 2> "$T25_STDERR" || t25_rc=$?

  t25_diag=$(grep -c '^worktree-census: repo: ' "$T25_STDERR" || true)
  t25_remote=$(grep -c 'remote heads could not be read from origin' "$T25_STDERR" || true)
  t25_gh=$(grep -c 'gh pr list' "$T25_STDERR" || true)
  t25_branch_unknown=$(awk -F'\t' '$2 == "branch" && $3 == "b-rem-local" && $7 == "UNKNOWN"' "$T25_OUT/census.tsv" | wc -l | tr -d ' ')

  assert_eq "2" "$t25_rc" "test_remote_failure_exits_2: exit code 2 (incomplete census)"
  assert_eq "1" "$t25_diag" "test_remote_failure_exits_2: exactly one diagnostic naming the repository"
  assert_eq "1" "$t25_remote" "test_remote_failure_exits_2: diagnostic names the remote-head cause"
  assert_eq "0" "$t25_gh" "test_remote_failure_exits_2: diagnostic does not blame gh"
  assert_eq "1" "$t25_branch_unknown" "test_remote_failure_exits_2: merged local branch row is UNKNOWN"
  for t25_f in worktree-removals.txt branch-removals.txt remote-branch-removals.txt; do
    if [ -s "$T25_OUT/$t25_f" ]; then
      fail "test_remote_failure_exits_2: $t25_f must be empty (AssertionError: got [$(cat "$T25_OUT/$t25_f")])"
    else
      pass "test_remote_failure_exits_2: $t25_f is empty"
    fi
  done
fi

# 26. gh returns exactly the result cap: the repository is incomplete, exit 2, no removals; one under the cap is complete
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_gh_result_cap_is_incomplete" ]; then
  new_census_repo "$TMP/t26"
  T26_REPO="$NR_REPO"
  new_census_branch "$T26_REPO" b-cap-merged
  T26_SHA="$NR_SHA"
  mkdir -p "$TMP/t26/trees"
  git -C "$T26_REPO" worktree add "$TMP/t26/trees/wt-cap" b-cap-merged >/dev/null 2>&1

  T26_FIXTURE="$TMP/t26/fixture.json"
  make_pr_fixture 1000 b-cap-merged "$T26_SHA" "$T26_FIXTURE"
  T26_OUT="$TMP/t26/out"
  T26_STDERR="$TMP/t26/stderr"
  t26_rc=0
  GH_FIXTURE_JSON="$T26_FIXTURE" "$SCRIPT" --out "$T26_OUT" "$T26_REPO" > "$TMP/t26/stdout" 2> "$T26_STDERR" || t26_rc=$?

  t26_diag=$(grep -c '^worktree-census: repo: ' "$T26_STDERR" || true)
  t26_cap=$(grep -c '1000-result cap' "$T26_STDERR" || true)
  t26_tree_unknown=$(awk -F'\t' '$2 == "tree" && $7 == "UNKNOWN"' "$T26_OUT/census.tsv" | wc -l | tr -d ' ')

  assert_eq "2" "$t26_rc" "test_gh_result_cap_is_incomplete: exact cap exits 2"
  assert_eq "1" "$t26_diag" "test_gh_result_cap_is_incomplete: exactly one diagnostic naming the repository"
  assert_eq "1" "$t26_cap" "test_gh_result_cap_is_incomplete: diagnostic names the result cap"
  assert_eq "1" "$t26_tree_unknown" "test_gh_result_cap_is_incomplete: linked worktree row is UNKNOWN"
  for t26_f in worktree-removals.txt branch-removals.txt remote-branch-removals.txt; do
    if [ -s "$T26_OUT/$t26_f" ]; then
      fail "test_gh_result_cap_is_incomplete: $t26_f must be empty at the cap (AssertionError: got [$(cat "$T26_OUT/$t26_f")])"
    else
      pass "test_gh_result_cap_is_incomplete: $t26_f is empty at the cap"
    fi
  done

  # One under the cap the census is complete and still emits the removal
  make_pr_fixture 999 b-cap-merged "$T26_SHA" "$T26_FIXTURE"
  T26_OUT2="$TMP/t26/out2"
  t26_rc2=0
  GH_FIXTURE_JSON="$T26_FIXTURE" "$SCRIPT" --out "$T26_OUT2" "$T26_REPO" > "$TMP/t26/stdout2" 2> "$TMP/t26/stderr2" || t26_rc2=$?
  t26_wt_lines=$(grep -c . "$T26_OUT2/worktree-removals.txt" || true)
  assert_eq "0" "$t26_rc2" "test_gh_result_cap_is_incomplete: one under the cap exits 0"
  assert_eq "1" "$t26_wt_lines" "test_gh_result_cap_is_incomplete: one under the cap still emits the worktree removal"
fi

# 27. A relative repository argument yields absolute git -C paths in every removal file
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_relative_repo_arg_yields_absolute_removals" ]; then
  new_census_repo "$TMP/t27"
  T27_REPO="$NR_REPO"
  new_census_branch "$T27_REPO" b-rel-wt
  T27_WT_SHA="$NR_SHA"
  new_census_branch "$T27_REPO" b-rel-unattached
  T27_UNATTACHED_SHA="$NR_SHA"
  new_census_branch "$T27_REPO" b-rel-remote
  T27_REMOTE_SHA="$NR_SHA"
  git -C "$T27_REPO" push origin b-rel-remote >/dev/null 2>&1
  git -C "$T27_REPO" branch -D b-rel-remote >/dev/null
  mkdir -p "$TMP/t27/trees"
  git -C "$T27_REPO" worktree add "$TMP/t27/trees/wt-rel" b-rel-wt >/dev/null 2>&1

  T27_FIXTURE="$TMP/t27/fixture.json"
  printf '[{"number": 31, "state": "MERGED", "headRefName": "b-rel-wt", "headRefOid": "%s"}, {"number": 32, "state": "MERGED", "headRefName": "b-rel-unattached", "headRefOid": "%s"}, {"number": 33, "state": "MERGED", "headRefName": "b-rel-remote", "headRefOid": "%s"}]\n' "$T27_WT_SHA" "$T27_UNATTACHED_SHA" "$T27_REMOTE_SHA" > "$T27_FIXTURE"

  T27_OUT="$TMP/t27/out"
  t27_rc=0
  (cd "$TMP/t27" && GH_FIXTURE_JSON="$T27_FIXTURE" "$SCRIPT" --out "$T27_OUT" repo > "$TMP/t27/stdout" 2> "$TMP/t27/stderr") || t27_rc=$?

  {
    want_tree_removal "$T27_REPO" "$TMP/t27/trees/wt-rel" b-rel-wt "$T27_WT_SHA"
  } > "$TMP/t27/want-worktree.txt"
  {
    want_branch_removal "$T27_REPO" b-rel-unattached "$T27_UNATTACHED_SHA"
    want_branch_removal "$T27_REPO" b-rel-wt "$T27_WT_SHA"
  } > "$TMP/t27/want-branch.txt"
  {
    printf 'git -C %q push %q origin %q\n' "$T27_REPO" "--force-with-lease=refs/heads/b-rel-remote:$T27_REMOTE_SHA" ":refs/heads/b-rel-remote"
  } > "$TMP/t27/want-remote.txt"

  assert_eq "0" "$t27_rc" "test_relative_repo_arg_yields_absolute_removals: census exits 0"
  assert_file_eq "$TMP/t27/want-worktree.txt" "$T27_OUT/worktree-removals.txt" "test_relative_repo_arg_yields_absolute_removals: worktree-removals.txt uses the absolute repository path"
  assert_file_eq "$TMP/t27/want-branch.txt" "$T27_OUT/branch-removals.txt" "test_relative_repo_arg_yields_absolute_removals: branch-removals.txt uses the absolute repository path"
  assert_file_eq "$TMP/t27/want-remote.txt" "$T27_OUT/remote-branch-removals.txt" "test_relative_repo_arg_yields_absolute_removals: remote-branch-removals.txt uses the absolute repository path"

  # A relative --root discovers the same repository and must give the same absolute paths
  T27_OUT2="$TMP/t27/out-root"
  t27_rc2=0
  (cd "$TMP/t27" && GH_FIXTURE_JSON="$T27_FIXTURE" "$SCRIPT" --root . --out "$T27_OUT2" > "$TMP/t27/stdout2" 2> "$TMP/t27/stderr2") || t27_rc2=$?
  assert_eq "0" "$t27_rc2" "test_relative_repo_arg_yields_absolute_removals: relative --root census exits 0"
  assert_file_eq "$TMP/t27/want-worktree.txt" "$T27_OUT2/worktree-removals.txt" "test_relative_repo_arg_yields_absolute_removals: relative --root worktree-removals.txt uses the absolute repository path"
  assert_file_eq "$TMP/t27/want-branch.txt" "$T27_OUT2/branch-removals.txt" "test_relative_repo_arg_yields_absolute_removals: relative --root branch-removals.txt uses the absolute repository path"
  assert_file_eq "$TMP/t27/want-remote.txt" "$T27_OUT2/remote-branch-removals.txt" "test_relative_repo_arg_yields_absolute_removals: relative --root remote-branch-removals.txt uses the absolute repository path"
fi

# 28. The embedded Python is valid on 3.11: no f-string (nested same-quote f-strings need 3.12)
# No python3.11 interpreter is assumed, so this is a static check of the extracted source.
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_embedded_python_has_no_fstring" ]; then
  T28_PY="$TMP/t28-embedded.py"
  awk -v q="'" '$0 ~ ("python3 -c " q "$") { on = 1; next } on && substr($0, 1, 1) == q { exit } on { print }' "$SCRIPT" > "$T28_PY"
  t28_lines=$(grep -c . "$T28_PY" || true)
  t28_fstrings=$(grep -Ec '(^|[^[:alnum:]_])([rR]?[fF]|[fF][rR])["'"'"']' "$T28_PY" || true)

  if [ "$t28_lines" -gt 5 ]; then
    pass "test_embedded_python_has_no_fstring: embedded Python extracted ($t28_lines lines)"
  else
    fail "test_embedded_python_has_no_fstring: embedded Python extracted (AssertionError: got [$t28_lines] lines)"
  fi
  assert_eq "0" "$t28_fstrings" "test_embedded_python_has_no_fstring: no f-string in the embedded Python"
fi

# 29. An open PR blocks every removal for its branch, even when a higher-numbered PR on that branch is closed
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_open_pr_blocks_removal_despite_later_closed" ]; then
  new_census_repo "$TMP/t29"
  T29_REPO="$NR_REPO"
  new_census_branch "$T29_REPO" b-oc-wt
  T29_WT_SHA="$NR_SHA"
  git -C "$T29_REPO" push origin b-oc-wt >/dev/null 2>&1
  new_census_branch "$T29_REPO" b-oc-free
  T29_FREE_SHA="$NR_SHA"
  git -C "$T29_REPO" push origin b-oc-free >/dev/null 2>&1
  mkdir -p "$TMP/t29/trees"
  git -C "$T29_REPO" worktree add "$TMP/t29/trees/wt-oc" b-oc-wt >/dev/null 2>&1

  # Same SHA per branch. The tree's branch lists closed #11 before open #10 (gh's
  # newest-first order); the unattached branch lists open #12 before closed #13.
  T29_FIXTURE="$TMP/t29/fixture.json"
  printf '[{"number": 11, "state": "CLOSED", "headRefName": "b-oc-wt", "headRefOid": "%s"}, {"number": 10, "state": "OPEN", "headRefName": "b-oc-wt", "headRefOid": "%s"}, {"number": 12, "state": "OPEN", "headRefName": "b-oc-free", "headRefOid": "%s"}, {"number": 13, "state": "CLOSED", "headRefName": "b-oc-free", "headRefOid": "%s"}]\n' "$T29_WT_SHA" "$T29_WT_SHA" "$T29_FREE_SHA" "$T29_FREE_SHA" > "$T29_FIXTURE"

  T29_OUT="$TMP/t29/out"
  t29_rc=0
  GH_FIXTURE_JSON="$T29_FIXTURE" "$SCRIPT" --out "$T29_OUT" "$T29_REPO" > "$TMP/t29/stdout" 2> "$TMP/t29/stderr" || t29_rc=$?

  t29_tree=$(awk -F'\t' '$2 == "tree" && $4 == "b-oc-wt" { print $5 "|" $6 "|" $7 }' "$T29_OUT/census.tsv")
  t29_branch=$(awk -F'\t' '$2 == "branch" && $3 == "b-oc-free" { print $6 "|" $7 }' "$T29_OUT/census.tsv")
  t29_remote_wt=$(awk -F'\t' '$2 == "remote" && $4 == "b-oc-wt" { print $6 "|" $7 }' "$T29_OUT/census.tsv")
  t29_remote_free=$(awk -F'\t' '$2 == "remote" && $4 == "b-oc-free" { print $6 "|" $7 }' "$T29_OUT/census.tsv")

  assert_eq "0" "$t29_rc" "test_open_pr_blocks_removal_despite_later_closed: census exits 0"
  assert_eq "0|#10 OPEN|KEEP-OPEN" "$t29_tree" "test_open_pr_blocks_removal_despite_later_closed: the tree is KEEP-OPEN on open PR #10"
  assert_eq "#12 OPEN|KEEP-OPEN" "$t29_branch" "test_open_pr_blocks_removal_despite_later_closed: the unattached local branch is KEEP-OPEN on open PR #12"
  assert_eq "#10 OPEN|KEEP-OPEN" "$t29_remote_wt" "test_open_pr_blocks_removal_despite_later_closed: the tree's remote branch is KEEP-OPEN"
  assert_eq "#12 OPEN|KEEP-OPEN" "$t29_remote_free" "test_open_pr_blocks_removal_despite_later_closed: the unattached remote branch is KEEP-OPEN"
  for t29_f in worktree-removals.txt branch-removals.txt remote-branch-removals.txt; do
    if grep -q -e "b-oc-" -e "wt-oc" "$T29_OUT/$t29_f"; then
      fail "test_open_pr_blocks_removal_despite_later_closed: no line for the open-PR branches or tree in $t29_f (AssertionError: got [$(cat "$T29_OUT/$t29_f")])"
    else
      pass "test_open_pr_blocks_removal_despite_later_closed: no line for the open-PR branches or tree in $t29_f"
    fi
  done
fi

# 30. A clean tree advanced past its merged PR's head is KEEP-DIVERGED and gets no removal line
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_tree_ahead_of_pr_head_keep_diverged" ]; then
  new_census_repo "$TMP/t30"
  T30_REPO="$NR_REPO"
  new_census_branch "$T30_REPO" b-ahead
  T30_HEAD_SHA="$NR_SHA"
  mkdir -p "$TMP/t30/trees"
  T30_TREE="$TMP/t30/trees/wt-ahead"
  git -C "$T30_REPO" worktree add "$T30_TREE" b-ahead >/dev/null 2>&1
  # One commit past the PR head; the tree stays clean
  echo "ahead" >> "$T30_TREE/b-ahead.txt"
  git -C "$T30_TREE" commit -qam "one commit past the PR head"
  T30_TIP=$(git -C "$T30_TREE" rev-parse HEAD)

  T30_FIXTURE="$TMP/t30/fixture.json"
  printf '[{"number": 30, "state": "MERGED", "headRefName": "b-ahead", "headRefOid": "%s"}]\n' "$T30_HEAD_SHA" > "$T30_FIXTURE"

  T30_OUT="$TMP/t30/out"
  t30_rc=0
  GH_FIXTURE_JSON="$T30_FIXTURE" "$SCRIPT" --out "$T30_OUT" "$T30_REPO" > "$TMP/t30/stdout" 2> "$TMP/t30/stderr" || t30_rc=$?

  t30_tree=$(awk -F'\t' '$2 == "tree" && $4 == "b-ahead" { print $5 "|" $6 "|" $7 }' "$T30_OUT/census.tsv")
  t30_moved=0
  [ "$T30_TIP" != "$T30_HEAD_SHA" ] && t30_moved=1

  assert_eq "0" "$t30_rc" "test_tree_ahead_of_pr_head_keep_diverged: census exits 0"
  assert_eq "1" "$t30_moved" "test_tree_ahead_of_pr_head_keep_diverged: fixture tree tip is past the PR head"
  assert_eq "0|#30 MERGED|KEEP-DIVERGED" "$t30_tree" "test_tree_ahead_of_pr_head_keep_diverged: the tree is KEEP-DIVERGED"
  for t30_f in worktree-removals.txt branch-removals.txt; do
    if grep -q -e "b-ahead" -e "wt-ahead" "$T30_OUT/$t30_f"; then
      fail "test_tree_ahead_of_pr_head_keep_diverged: no line for the advanced tree or its branch in $t30_f (AssertionError: got [$(cat "$T30_OUT/$t30_f")])"
    else
      pass "test_tree_ahead_of_pr_head_keep_diverged: no line for the advanced tree or its branch in $t30_f"
    fi
  done
fi

# 31. Control: a clean tree whose tip is its merged PR's head is still REMOVE
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_tree_at_pr_head_still_removed" ]; then
  new_census_repo "$TMP/t31"
  T31_REPO="$NR_REPO"
  new_census_branch "$T31_REPO" b-at-head
  T31_SHA="$NR_SHA"
  mkdir -p "$TMP/t31/trees"
  T31_TREE="$TMP/t31/trees/wt-at-head"
  git -C "$T31_REPO" worktree add "$T31_TREE" b-at-head >/dev/null 2>&1

  T31_FIXTURE="$TMP/t31/fixture.json"
  printf '[{"number": 31, "state": "MERGED", "headRefName": "b-at-head", "headRefOid": "%s"}]\n' "$T31_SHA" > "$T31_FIXTURE"

  T31_OUT="$TMP/t31/out"
  t31_rc=0
  GH_FIXTURE_JSON="$T31_FIXTURE" "$SCRIPT" --out "$T31_OUT" "$T31_REPO" > "$TMP/t31/stdout" 2> "$TMP/t31/stderr" || t31_rc=$?

  t31_tree=$(awk -F'\t' '$2 == "tree" && $4 == "b-at-head" { print $5 "|" $6 "|" $7 }' "$T31_OUT/census.tsv")
  want_tree_removal "$T31_REPO" "$T31_TREE" b-at-head "$T31_SHA" > "$TMP/t31/want-worktree.txt"

  assert_eq "0" "$t31_rc" "test_tree_at_pr_head_still_removed: census exits 0"
  assert_eq "0|#31 MERGED|REMOVE" "$t31_tree" "test_tree_at_pr_head_still_removed: the tree is REMOVE"
  assert_file_eq "$TMP/t31/want-worktree.txt" "$T31_OUT/worktree-removals.txt" "test_tree_at_pr_head_still_removed: exact worktree-removals.txt content"

  # No race: the line removes the tree, exits 0, prints nothing, and the branch stays at the PR head
  t31_line_rc=0
  bash "$T31_OUT/worktree-removals.txt" > /dev/null 2> "$TMP/t31/line.stderr" || t31_line_rc=$?
  git -C "$T31_REPO" worktree list --porcelain > "$TMP/t31/after-worktrees.txt"
  t31_listed=0
  grep -Fxq "worktree $T31_TREE" "$TMP/t31/after-worktrees.txt" && t31_listed=1
  t31_dir=0
  [ -d "$T31_TREE" ] && t31_dir=1
  t31_stderr_bytes=$(wc -c < "$TMP/t31/line.stderr" | tr -d ' ')
  t31_tip=$(git -C "$T31_REPO" rev-parse --verify refs/heads/b-at-head 2>/dev/null || true)
  assert_eq "0" "$t31_line_rc" "test_tree_at_pr_head_still_removed: the removal line exits 0"
  assert_eq "0" "$t31_dir" "test_tree_at_pr_head_still_removed: the tree's directory is removed"
  assert_eq "0" "$t31_listed" "test_tree_at_pr_head_still_removed: the tree is no longer a registered worktree"
  assert_eq "0" "$t31_stderr_bytes" "test_tree_at_pr_head_still_removed: the removal line prints nothing to stderr"
  assert_eq "$T31_SHA" "$t31_tip" "test_tree_at_pr_head_still_removed: the branch stays at the PR head"
fi

# 32. A tree advanced after the census is not removed by its generated line; an unchanged tree is
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_tree_removal_refuses_moved_head" ]; then
  new_census_repo "$TMP/t32"
  T32_REPO="$NR_REPO"
  new_census_branch "$T32_REPO" b-moves
  T32_MOVES_SHA="$NR_SHA"
  new_census_branch "$T32_REPO" b-stays
  T32_STAYS_SHA="$NR_SHA"
  mkdir -p "$TMP/t32/trees"
  T32_MOVED="$TMP/t32/trees/wt-moved"
  T32_UNCHANGED="$TMP/t32/trees/wt-unchanged"
  git -C "$T32_REPO" worktree add "$T32_MOVED" b-moves >/dev/null 2>&1
  git -C "$T32_REPO" worktree add "$T32_UNCHANGED" b-stays >/dev/null 2>&1

  T32_FIXTURE="$TMP/t32/fixture.json"
  printf '[{"number": 32, "state": "MERGED", "headRefName": "b-moves", "headRefOid": "%s"}, {"number": 33, "state": "CLOSED", "headRefName": "b-stays", "headRefOid": "%s"}]\n' "$T32_MOVES_SHA" "$T32_STAYS_SHA" > "$T32_FIXTURE"

  T32_OUT="$TMP/t32/out"
  t32_rc=0
  GH_FIXTURE_JSON="$T32_FIXTURE" "$SCRIPT" --out "$T32_OUT" "$T32_REPO" > "$TMP/t32/stdout" 2> "$TMP/t32/stderr" || t32_rc=$?
  t32_lines=$(grep -c . "$T32_OUT/worktree-removals.txt" || true)
  assert_eq "0" "$t32_rc" "test_tree_removal_refuses_moved_head: census exits 0"
  assert_eq "2" "$t32_lines" "test_tree_removal_refuses_moved_head: both trees at their PR heads get a removal line"

  # After the census: one tree gains a commit and stays clean
  echo "moved" >> "$T32_MOVED/b-moves.txt"
  git -C "$T32_MOVED" commit -qam "advanced after the census"
  T32_MOVED_TIP=$(git -C "$T32_MOVED" rev-parse HEAD)

  grep -F "$T32_MOVED" "$T32_OUT/worktree-removals.txt" > "$TMP/t32/line-moved.sh" || true
  grep -F "$T32_UNCHANGED" "$T32_OUT/worktree-removals.txt" > "$TMP/t32/line-unchanged.sh" || true
  t32_moved_rc=0
  bash "$TMP/t32/line-moved.sh" > /dev/null 2> "$TMP/t32/moved.stderr" || t32_moved_rc=$?
  t32_unchanged_rc=0
  bash "$TMP/t32/line-unchanged.sh" > /dev/null 2>&1 || t32_unchanged_rc=$?

  git -C "$T32_REPO" worktree list --porcelain > "$TMP/t32/after-worktrees.txt"
  t32_moved_listed=0
  grep -Fxq "worktree $T32_MOVED" "$TMP/t32/after-worktrees.txt" && t32_moved_listed=1
  t32_unchanged_listed=0
  grep -Fxq "worktree $T32_UNCHANGED" "$TMP/t32/after-worktrees.txt" && t32_unchanged_listed=1
  t32_moved_dir=0
  [ -d "$T32_MOVED" ] && t32_moved_dir=1
  t32_unchanged_dir=0
  [ -d "$T32_UNCHANGED" ] && t32_unchanged_dir=1
  t32_moved_head=$(git -C "$T32_MOVED" rev-parse HEAD 2>/dev/null || true)
  t32_named=0
  grep -Fq "worktree-census: not removing a worktree whose HEAD moved since the census: $T32_MOVED" "$TMP/t32/moved.stderr" && t32_named=1

  if [ "$t32_moved_rc" -ne 0 ]; then
    pass "test_tree_removal_refuses_moved_head: the advanced tree's line exits non-zero"
  else
    fail "test_tree_removal_refuses_moved_head: the advanced tree's line exits non-zero (AssertionError: got exit 0 for a tree advanced after the census)"
  fi
  assert_eq "1" "$t32_named" "test_tree_removal_refuses_moved_head: the refusal names the advanced tree"
  assert_eq "1" "$t32_moved_dir" "test_tree_removal_refuses_moved_head: the advanced tree's directory still exists"
  assert_eq "1" "$t32_moved_listed" "test_tree_removal_refuses_moved_head: the advanced tree is still a registered worktree"
  assert_eq "$T32_MOVED_TIP" "$t32_moved_head" "test_tree_removal_refuses_moved_head: the advanced tree keeps its new HEAD"
  assert_eq "0" "$t32_unchanged_rc" "test_tree_removal_refuses_moved_head: the unchanged tree's line exits 0"
  assert_eq "0" "$t32_unchanged_dir" "test_tree_removal_refuses_moved_head: the unchanged tree's directory is removed"
  assert_eq "0" "$t32_unchanged_listed" "test_tree_removal_refuses_moved_head: the unchanged tree is no longer a registered worktree"
fi

# 33. A tree whose HEAD cannot be read is UNKNOWN with no removal lines, even when its PR is merged
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_unreadable_tree_tip_is_unknown" ]; then
  new_census_repo "$TMP/t33"
  T33_REPO="$NR_REPO"
  T33_MAIN_SHA=$(git -C "$T33_REPO" rev-parse HEAD)
  mkdir -p "$TMP/t33/trees"
  T33_TREE="$TMP/t33/trees/wt-unborn"
  # A clean linked tree on an unborn branch: git status succeeds but git
  # rev-parse HEAD fails, so the census reaches its tip read for a merged PR.
  git -C "$T33_REPO" worktree add --detach "$T33_TREE" main >/dev/null 2>&1
  git -C "$T33_TREE" checkout -q --orphan b-unborn
  git -C "$T33_TREE" rm -rfq .
  t33_status_rc=0
  git -C "$T33_TREE" status --porcelain > "$TMP/t33/status.txt" 2>/dev/null || t33_status_rc=$?
  t33_status_lines=$(grep -c . "$TMP/t33/status.txt" || true)
  t33_tip_rc=0
  git -C "$T33_TREE" rev-parse HEAD > /dev/null 2>&1 || t33_tip_rc=$?

  T33_FIXTURE="$TMP/t33/fixture.json"
  printf '[{"number": 40, "state": "MERGED", "headRefName": "b-unborn", "headRefOid": "%s"}]\n' "$T33_MAIN_SHA" > "$T33_FIXTURE"

  T33_OUT="$TMP/t33/out"
  T33_STDOUT="$TMP/t33/stdout"
  t33_rc=0
  GH_FIXTURE_JSON="$T33_FIXTURE" "$SCRIPT" --out "$T33_OUT" "$T33_REPO" > "$T33_STDOUT" 2> "$TMP/t33/stderr" || t33_rc=$?

  t33_tree=$(awk -F'\t' '$2 == "tree" && $4 == "b-unborn" { print $5 "|" $6 "|" $7 }' "$T33_OUT/census.tsv")
  t33_summary=$(grep "^repo " "$T33_STDOUT" || true)
  t33_tip_failed=0
  [ "$t33_tip_rc" -ne 0 ] && t33_tip_failed=1

  assert_eq "0" "$t33_status_rc" "test_unreadable_tree_tip_is_unknown: fixture git status succeeds in the tree"
  assert_eq "0" "$t33_status_lines" "test_unreadable_tree_tip_is_unknown: fixture tree is clean"
  assert_eq "1" "$t33_tip_failed" "test_unreadable_tree_tip_is_unknown: fixture git rev-parse HEAD fails in the tree"
  # Remote heads and gh were both read, so by the usage contract the census is complete: exit 0.
  assert_eq "0" "$t33_rc" "test_unreadable_tree_tip_is_unknown: census exits 0"
  assert_eq "0|#40 MERGED|UNKNOWN" "$t33_tree" "test_unreadable_tree_tip_is_unknown: the tree is UNKNOWN"
  case "$t33_summary" in
    *" remove=0 "*"keep-diverged=0 "*"unknown=1") pass "test_unreadable_tree_tip_is_unknown: summary counts the tree as unknown, not removed or diverged" ;;
    *) fail "test_unreadable_tree_tip_is_unknown: summary counts the tree as unknown, not removed or diverged (AssertionError: got [$t33_summary])" ;;
  esac
  for t33_f in worktree-removals.txt branch-removals.txt remote-branch-removals.txt; do
    if grep -q -e "b-unborn" -e "wt-unborn" "$T33_OUT/$t33_f"; then
      fail "test_unreadable_tree_tip_is_unknown: no line for the unreadable tree or its branch in $t33_f (AssertionError: got [$(cat "$T33_OUT/$t33_f")])"
    else
      pass "test_unreadable_tree_tip_is_unknown: no line for the unreadable tree or its branch in $t33_f"
    fi
  done
fi

# 34. A commit that lands between the line's HEAD check and its removal: the
# checkout is removed, the commit survives on the branch, and the line exits
# non-zero with the command that restores the worktree.
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_tree_removal_race_prints_restore_line" ]; then
  new_census_repo "$TMP/t34"
  T34_REPO="$NR_REPO"
  new_census_branch "$T34_REPO" b-race
  T34_SHA="$NR_SHA"
  mkdir -p "$TMP/t34/trees"
  # A space in the path proves the printed restore command can be pasted as is.
  T34_TREE="$TMP/t34/trees/wt race"
  git -C "$T34_REPO" worktree add "$T34_TREE" b-race >/dev/null 2>&1

  T34_FIXTURE="$TMP/t34/fixture.json"
  printf '[{"number": 34, "state": "MERGED", "headRefName": "b-race", "headRefOid": "%s"}]\n' "$T34_SHA" > "$T34_FIXTURE"
  T34_OUT="$TMP/t34/out"
  t34_census_rc=0
  GH_FIXTURE_JSON="$T34_FIXTURE" "$SCRIPT" --out "$T34_OUT" "$T34_REPO" > "$TMP/t34/stdout" 2> "$TMP/t34/stderr" || t34_census_rc=$?
  t34_lines=$(grep -c . "$T34_OUT/worktree-removals.txt" || true)
  assert_eq "0" "$t34_census_rc" "test_tree_removal_race_prints_restore_line: census exits 0"
  assert_eq "1" "$t34_lines" "test_tree_removal_race_prints_restore_line: the tree gets one removal line"

  # A git shim, first on PATH only while the line runs: on `worktree remove` it
  # makes one commit on the tree's branch, then runs the real removal.
  T34_REAL_GIT=$(command -v git)
  T34_SHIM="$TMP/t34/shim"
  mkdir -p "$T34_SHIM"
  {
    printf '#!/usr/bin/env bash\nset -euo pipefail\n'
    printf 'real_git=%q\ntree=%q\n' "$T34_REAL_GIT" "$T34_TREE"
    printf '%s\n' \
      'if [ "${3:-}" = worktree ] && [ "${4:-}" = remove ]; then' \
      '  echo "raced" >> "$tree/b-race.txt"' \
      '  "$real_git" -C "$tree" commit -qam "a commit between the check and the removal"' \
      'fi' \
      'exec "$real_git" "$@"'
  } > "$T34_SHIM/git"
  chmod +x "$T34_SHIM/git"

  t34_rc=0
  PATH="$T34_SHIM:$PATH" bash "$T34_OUT/worktree-removals.txt" > /dev/null 2> "$TMP/t34/line.stderr" || t34_rc=$?

  T34_NEW_TIP=$(git -C "$T34_REPO" rev-parse --verify refs/heads/b-race 2>/dev/null || true)
  t34_parent=$(git -C "$T34_REPO" rev-parse --verify "refs/heads/b-race^" 2>/dev/null || true)
  t34_subject=$(git -C "$T34_REPO" log -1 --format=%s refs/heads/b-race 2>/dev/null || true)
  T34_RESTORE=$(printf 'git -C %q worktree add %q %q' "$T34_REPO" "$T34_TREE" b-race)
  t34_msgs=$(grep -c '^worktree-census: ' "$TMP/t34/line.stderr" || true)
  t34_msg=$(grep '^worktree-census: ' "$TMP/t34/line.stderr" || true)
  t34_printed=$(printf '%s\n' "$t34_msg" | sed -n 's/^.*; restore the worktree with: //p')
  t34_names_branch=0
  case "$t34_msg" in *" its branch b-race "*) t34_names_branch=1 ;; esac
  t34_names_tip=0
  [ -n "$T34_NEW_TIP" ] && case "$t34_msg" in *" moved to $T34_NEW_TIP "*) t34_names_tip=1 ;; esac
  t34_dir_after_line=0
  [ -d "$T34_TREE" ] && t34_dir_after_line=1

  if [ "$t34_rc" -ne 0 ]; then
    pass "test_tree_removal_race_prints_restore_line: the line exits non-zero"
  else
    fail "test_tree_removal_race_prints_restore_line: the line exits non-zero (AssertionError: got exit 0 after the branch moved during the removal)"
  fi
  assert_eq "1" "$t34_msgs" "test_tree_removal_race_prints_restore_line: stderr has one census message"
  assert_eq "1" "$t34_names_branch" "test_tree_removal_race_prints_restore_line: the message names the branch"
  assert_eq "1" "$t34_names_tip" "test_tree_removal_race_prints_restore_line: the message names the new tip"
  assert_eq "$T34_RESTORE" "$t34_printed" "test_tree_removal_race_prints_restore_line: the message ends with the exact restore line"
  assert_eq "$T34_SHA" "$t34_parent" "test_tree_removal_race_prints_restore_line: the raced commit sits on the branch on top of the PR head"
  assert_eq "a commit between the check and the removal" "$t34_subject" "test_tree_removal_race_prints_restore_line: the branch tip is the raced commit"
  assert_eq "0" "$t34_dir_after_line" "test_tree_removal_race_prints_restore_line: only the checkout was removed"

  # The printed restore line, pasted as is, recreates the tree at the new tip
  printf '%s\n' "$t34_printed" > "$TMP/t34/restore.sh"
  t34_restore_rc=0
  bash "$TMP/t34/restore.sh" > /dev/null 2>&1 || t34_restore_rc=$?
  t34_restored_head=$(git -C "$T34_TREE" rev-parse HEAD 2>/dev/null || true)
  t34_restored_ref=$(git -C "$T34_TREE" symbolic-ref HEAD 2>/dev/null || true)
  git -C "$T34_REPO" worktree list --porcelain > "$TMP/t34/after-worktrees.txt"
  t34_listed=0
  grep -Fxq "worktree $T34_TREE" "$TMP/t34/after-worktrees.txt" && t34_listed=1
  assert_eq "0" "$t34_restore_rc" "test_tree_removal_race_prints_restore_line: the printed restore line exits 0"
  assert_eq "1" "$t34_listed" "test_tree_removal_race_prints_restore_line: the restored tree is a registered worktree"
  assert_eq "refs/heads/b-race" "$t34_restored_ref" "test_tree_removal_race_prints_restore_line: the restored tree is on the branch"
  if [ -n "$T34_NEW_TIP" ] && [ "$T34_NEW_TIP" != "$T34_SHA" ] && [ "$t34_restored_head" = "$T34_NEW_TIP" ]; then
    pass "test_tree_removal_race_prints_restore_line: the restored tree is at the new tip"
  else
    fail "test_tree_removal_race_prints_restore_line: the restored tree is at the new tip (AssertionError: wanted [$T34_NEW_TIP] past [$T34_SHA], got [$t34_restored_head])"
  fi
fi

# 35. A REMOVE tree that gains an uncommitted change after the census is kept: git refuses the removal
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_tree_removal_refuses_dirty_tree" ]; then
  new_census_repo "$TMP/t35"
  T35_REPO="$NR_REPO"
  new_census_branch "$T35_REPO" b-dirty-later
  T35_SHA="$NR_SHA"
  mkdir -p "$TMP/t35/trees"
  T35_TREE="$TMP/t35/trees/wt-dirty-later"
  git -C "$T35_REPO" worktree add "$T35_TREE" b-dirty-later >/dev/null 2>&1

  T35_FIXTURE="$TMP/t35/fixture.json"
  printf '[{"number": 35, "state": "MERGED", "headRefName": "b-dirty-later", "headRefOid": "%s"}]\n' "$T35_SHA" > "$T35_FIXTURE"
  T35_OUT="$TMP/t35/out"
  t35_census_rc=0
  GH_FIXTURE_JSON="$T35_FIXTURE" "$SCRIPT" --out "$T35_OUT" "$T35_REPO" > "$TMP/t35/stdout" 2> "$TMP/t35/stderr" || t35_census_rc=$?
  t35_tree=$(awk -F'\t' '$2 == "tree" && $4 == "b-dirty-later" { print $5 "|" $6 "|" $7 }' "$T35_OUT/census.tsv")
  assert_eq "0" "$t35_census_rc" "test_tree_removal_refuses_dirty_tree: census exits 0"
  assert_eq "0|#35 MERGED|REMOVE" "$t35_tree" "test_tree_removal_refuses_dirty_tree: the clean tree is REMOVE at census time"

  # After the census: an uncommitted change to a tracked file
  echo "uncommitted after the census" >> "$T35_TREE/b-dirty-later.txt"
  T35_WANT_CONTENT=$(cat "$T35_TREE/b-dirty-later.txt")

  t35_rc=0
  bash "$T35_OUT/worktree-removals.txt" > /dev/null 2> "$TMP/t35/line.stderr" || t35_rc=$?
  git -C "$T35_REPO" worktree list --porcelain > "$TMP/t35/after-worktrees.txt"
  t35_listed=0
  grep -Fxq "worktree $T35_TREE" "$TMP/t35/after-worktrees.txt" && t35_listed=1
  t35_dir=0
  [ -d "$T35_TREE" ] && t35_dir=1
  t35_content=$(cat "$T35_TREE/b-dirty-later.txt" 2>/dev/null || true)
  t35_status=$(git -C "$T35_TREE" status --porcelain 2>/dev/null || true)

  if [ "$t35_rc" -ne 0 ]; then
    pass "test_tree_removal_refuses_dirty_tree: the line exits non-zero"
  else
    fail "test_tree_removal_refuses_dirty_tree: the line exits non-zero (AssertionError: got exit 0 for a tree with an uncommitted change)"
  fi
  assert_eq "1" "$t35_dir" "test_tree_removal_refuses_dirty_tree: the tree's directory still exists"
  assert_eq "1" "$t35_listed" "test_tree_removal_refuses_dirty_tree: the tree is still a registered worktree"
  assert_eq "$T35_WANT_CONTENT" "$t35_content" "test_tree_removal_refuses_dirty_tree: the uncommitted change is still in the file"
  assert_eq " M b-dirty-later.txt" "$t35_status" "test_tree_removal_refuses_dirty_tree: the tree still shows the uncommitted change"
fi

# 36. A tree switched after the census to another branch at the same commit is not removed
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_tree_removal_refuses_switched_branch" ]; then
  new_census_repo "$TMP/t36"
  T36_REPO="$NR_REPO"
  new_census_branch "$T36_REPO" b-merged-pr
  T36_SHA="$NR_SHA"
  mkdir -p "$TMP/t36/trees"
  T36_TREE="$TMP/t36/trees/wt-merged-pr"
  git -C "$T36_REPO" worktree add "$T36_TREE" b-merged-pr >/dev/null 2>&1

  T36_FIXTURE="$TMP/t36/fixture.json"
  printf '[{"number": 36, "state": "MERGED", "headRefName": "b-merged-pr", "headRefOid": "%s"}]\n' "$T36_SHA" > "$T36_FIXTURE"
  T36_OUT="$TMP/t36/out"
  t36_census_rc=0
  GH_FIXTURE_JSON="$T36_FIXTURE" "$SCRIPT" --out "$T36_OUT" "$T36_REPO" > "$TMP/t36/stdout" 2> "$TMP/t36/stderr" || t36_census_rc=$?
  t36_tree=$(awk -F'\t' '$2 == "tree" && $4 == "b-merged-pr" { print $5 "|" $6 "|" $7 }' "$T36_OUT/census.tsv")
  t36_lines=$(grep -c . "$T36_OUT/worktree-removals.txt" || true)
  assert_eq "0" "$t36_census_rc" "test_tree_removal_refuses_switched_branch: census exits 0"
  assert_eq "0|#36 MERGED|REMOVE" "$t36_tree" "test_tree_removal_refuses_switched_branch: the tree is REMOVE at census time"
  assert_eq "1" "$t36_lines" "test_tree_removal_refuses_switched_branch: the tree gets one removal line"

  # After the census: switch the tree to another branch at the same commit
  git -C "$T36_TREE" checkout -q -b b-replacement

  t36_rc=0
  bash "$T36_OUT/worktree-removals.txt" > /dev/null 2> "$TMP/t36/line.stderr" || t36_rc=$?
  git -C "$T36_REPO" worktree list --porcelain > "$TMP/t36/after-worktrees.txt"
  t36_listed=0
  grep -Fxq "worktree $T36_TREE" "$TMP/t36/after-worktrees.txt" && t36_listed=1
  t36_dir=0
  [ -d "$T36_TREE" ] && t36_dir=1
  t36_head=$(git -C "$T36_TREE" rev-parse HEAD 2>/dev/null || true)
  t36_ref=$(git -C "$T36_TREE" symbolic-ref HEAD 2>/dev/null || true)
  t36_msg=$(grep '^worktree-census: ' "$TMP/t36/line.stderr" || true)
  t36_names_tree=0
  case "$t36_msg" in *"$T36_TREE"*) t36_names_tree=1 ;; esac
  t36_names_recorded=0
  case "$t36_msg" in *"b-merged-pr"*) t36_names_recorded=1 ;; esac
  t36_names_found=0
  case "$t36_msg" in *"b-replacement"*) t36_names_found=1 ;; esac

  if [ "$t36_rc" -ne 0 ]; then
    pass "test_tree_removal_refuses_switched_branch: the line exits non-zero"
  else
    fail "test_tree_removal_refuses_switched_branch: the line exits non-zero (AssertionError: got exit 0 for a tree switched to another branch at the same commit)"
  fi
  assert_eq "1" "$t36_names_tree" "test_tree_removal_refuses_switched_branch: the message names the tree"
  assert_eq "1" "$t36_names_recorded" "test_tree_removal_refuses_switched_branch: the message names the recorded branch"
  assert_eq "1" "$t36_names_found" "test_tree_removal_refuses_switched_branch: the message names the branch it found"
  assert_eq "1" "$t36_dir" "test_tree_removal_refuses_switched_branch: the tree's directory still exists"
  assert_eq "1" "$t36_listed" "test_tree_removal_refuses_switched_branch: the tree is still a registered worktree"
  assert_eq "$T36_SHA" "$t36_head" "test_tree_removal_refuses_switched_branch: the tree stays at the same commit"
  assert_eq "refs/heads/b-replacement" "$t36_ref" "test_tree_removal_refuses_switched_branch: the tree stays on the replacement branch"
fi

# 37. A tree detached after the census at the same commit is not removed
if [ "$TARGET_TEST" = "all" ] || [ "$TARGET_TEST" = "test_tree_removal_refuses_detached_head" ]; then
  new_census_repo "$TMP/t37"
  T37_REPO="$NR_REPO"
  new_census_branch "$T37_REPO" b-detach
  T37_SHA="$NR_SHA"
  mkdir -p "$TMP/t37/trees"
  T37_TREE="$TMP/t37/trees/wt-detach"
  git -C "$T37_REPO" worktree add "$T37_TREE" b-detach >/dev/null 2>&1

  T37_FIXTURE="$TMP/t37/fixture.json"
  printf '[{"number": 37, "state": "MERGED", "headRefName": "b-detach", "headRefOid": "%s"}]\n' "$T37_SHA" > "$T37_FIXTURE"
  T37_OUT="$TMP/t37/out"
  t37_census_rc=0
  GH_FIXTURE_JSON="$T37_FIXTURE" "$SCRIPT" --out "$T37_OUT" "$T37_REPO" > "$TMP/t37/stdout" 2> "$TMP/t37/stderr" || t37_census_rc=$?
  t37_tree=$(awk -F'\t' '$2 == "tree" && $4 == "b-detach" { print $5 "|" $6 "|" $7 }' "$T37_OUT/census.tsv")
  assert_eq "0" "$t37_census_rc" "test_tree_removal_refuses_detached_head: census exits 0"
  assert_eq "0|#37 MERGED|REMOVE" "$t37_tree" "test_tree_removal_refuses_detached_head: the tree is REMOVE at census time"

  # After the census: detach HEAD at the same commit
  git -C "$T37_TREE" checkout -q --detach HEAD

  t37_rc=0
  bash "$T37_OUT/worktree-removals.txt" > /dev/null 2> "$TMP/t37/line.stderr" || t37_rc=$?
  git -C "$T37_REPO" worktree list --porcelain > "$TMP/t37/after-worktrees.txt"
  t37_listed=0
  grep -Fxq "worktree $T37_TREE" "$TMP/t37/after-worktrees.txt" && t37_listed=1
  t37_dir=0
  [ -d "$T37_TREE" ] && t37_dir=1
  t37_head=$(git -C "$T37_TREE" rev-parse HEAD 2>/dev/null || true)
  t37_ref_rc=0
  git -C "$T37_TREE" symbolic-ref -q HEAD >/dev/null 2>&1 || t37_ref_rc=$?

  if [ "$t37_rc" -ne 0 ]; then
    pass "test_tree_removal_refuses_detached_head: the line exits non-zero"
  else
    fail "test_tree_removal_refuses_detached_head: the line exits non-zero (AssertionError: got exit 0 for a tree with a detached HEAD)"
  fi
  assert_eq "1" "$t37_dir" "test_tree_removal_refuses_detached_head: the tree's directory still exists"
  assert_eq "1" "$t37_listed" "test_tree_removal_refuses_detached_head: the tree is still a registered worktree"
  assert_eq "$T37_SHA" "$t37_head" "test_tree_removal_refuses_detached_head: the tree stays at the same commit"
  if [ "$t37_ref_rc" -ne 0 ]; then
    pass "test_tree_removal_refuses_detached_head: the tree stays detached"
  else
    fail "test_tree_removal_refuses_detached_head: the tree stays detached (AssertionError: HEAD is attached after the line ran)"
  fi
fi

[ "$FAILURES" -eq 0 ] || exit 1
printf 'ALL TESTS PASSED
'
