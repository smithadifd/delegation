#!/usr/bin/env bash
# scripts/worktree-census.sh — read-only worktree and branch census
# Hands back removal lists; never removes anything.
set -euo pipefail

usage() {
  echo "Usage: $0 [--root DIR] --out DIR [REPO_PATH...]" >&2
  echo "Exit codes: 0 complete census; 2 bad usage or an incomplete census" >&2
  echo "  (a REPO_PATH that is not a git repository, or a repository whose" >&2
  echo "  remote heads could not be read or whose gh pr list failed or hit its" >&2
  echo "  result cap, so its branch rows are UNKNOWN with no removals)." >&2
  exit 2
}

# One removal command per local branch: delete only at the tip the census saw,
# and refuse when any worktree has the branch checked out at run time.
branch_removal_line() {
  local repo="$1" name="$2" sha="$3" q_repo q_ref
  q_repo="$(printf '%q' "$repo")"
  q_ref="$(printf '%q' "refs/heads/$name")"
  printf 'if ! census_wt=$(git -C %s worktree list --porcelain); then echo "worktree-census: cannot list worktrees; not deleting "%s >&2; false; elif printf %%s "$census_wt" | grep -Fxq "branch "%s; then echo "worktree-census: not deleting a branch checked out in a worktree: "%s >&2; false; else git -C %s update-ref -d %s %s; fi\n' \
    "$q_repo" "$q_ref" "$q_ref" "$q_ref" "$q_repo" "$q_ref" "$sha"
}

# One removal command per worktree: re-read the tree's HEAD when the line runs,
# and refuse unless it is still the PR head the census recorded. Also re-read
# the tree's branch (`git symbolic-ref -q HEAD`) and refuse unless it is still
# refs/heads/<recorded branch>; a detached HEAD refuses the same way. The
# removal is never forced, so git itself refuses a tree with uncommitted changes.
# Removing a worktree never deletes a branch or a commit, so the branch and its
# commits survive in every ordering. A commit that lands between the HEAD check
# and the removal can therefore lose only the checkout. Git has no supported
# lock that spans both steps, so after removing, the line re-reads the branch
# tip; if it is not the PR head, or cannot be read, the line exits non-zero and
# prints the command that puts the worktree back.
worktree_removal_line() {
  local repo="$1" tree="$2" branch="$3" sha="$4" q_repo q_tree q_sha q_ref q_branch qq_tree qq_branch qq_restore
  q_repo="$(printf '%q' "$repo")"
  q_tree="$(printf '%q' "$tree")"
  q_sha="$(printf '%q' "$sha")"
  q_ref="$(printf '%q' "refs/heads/$branch")"
  q_branch="$(printf '%q' "$branch")"
  # The message prints the quoted forms, so they are quoted once more here and
  # the printed restore command can be pasted as is.
  qq_tree="$(printf '%q' "$q_tree")"
  qq_branch="$(printf '%q' "$q_branch")"
  qq_restore="$(printf '%q' "git -C $q_repo worktree add $q_tree $q_branch")"
  printf 'if ! census_head=$(git -C %s rev-parse HEAD); then echo "worktree-census: cannot read the worktree HEAD; not removing "%s >&2; false; elif [ "$census_head" != %s ]; then echo "worktree-census: not removing a worktree whose HEAD moved since the census: "%s >&2; false; elif ! census_ref=$(git -C %s symbolic-ref -q HEAD) || [ "$census_ref" != %s ]; then printf "%%s\\n" "worktree-census: not removing a worktree whose branch changed since the census: "%s" recorded "%s" found $census_ref" >&2; false; elif ! git -C %s worktree remove %s; then false; elif ! census_tip=$(git -C %s rev-parse --verify %s); then printf "%%s\\n" "worktree-census: removed the worktree "%s" but could not read its branch "%s" afterwards; restore the worktree with: "%s >&2; false; elif [ "$census_tip" != %s ]; then printf "%%s\\n" "worktree-census: removed the worktree "%s" but its branch "%s" moved to $census_tip since the census; restore the worktree with: "%s >&2; false; fi\n' \
    "$q_tree" "$q_tree" "$q_sha" "$q_tree" "$q_tree" "$q_ref" "$q_tree" "$q_ref" "$q_repo" "$q_tree" "$q_repo" "$q_ref" "$qq_tree" "$qq_branch" "$qq_restore" "$q_sha" "$qq_tree" "$qq_branch" "$qq_restore"
}

ROOT="${HOME}/code"
OUT=""
REPOS=()
# gh pr list returns at most this many PRs; a result of exactly this size may
# have been truncated, so the repository's census is treated as incomplete.
PR_LIMIT=1000

while [ $# -gt 0 ]; do
  case "$1" in
    --root)
      [ $# -gt 1 ] || usage
      ROOT="$2"
      shift 2
      ;;
    --root=*)
      ROOT="${1#--root=}"
      shift
      ;;
    --out)
      [ $# -gt 1 ] || usage
      OUT="$2"
      shift 2
      ;;
    --out=*)
      OUT="${1#--out=}"
      shift
      ;;
    -*)
      usage
      ;;
    *)
      REPOS+=("$1")
      shift
      ;;
  esac
done

[ -n "$OUT" ] || usage
ROOT="${ROOT%/}"

mkdir -p "$OUT"
: > "$OUT/census.tsv"
: > "$OUT/worktree-removals.txt"
: > "$OUT/branch-removals.txt"
: > "$OUT/remote-branch-removals.txt"

TMP="$(mktemp -d /tmp/worktree-census.XXXXXX)"
cleanup() {
  rm -rf "$TMP" 2>/dev/null || true
}
trap cleanup EXIT

exit_code=0
TARGET_REPOS=()
if [ "${#REPOS[@]}" -gt 0 ]; then
  for r in "${REPOS[@]}"; do
    r="${r%/}"
    if [ -d "$r/.git" ] && abs_r=$(cd "$r" 2>/dev/null && pwd -P); then
      TARGET_REPOS+=("$abs_r")
    else
      printf 'worktree-census: %s: not a git repository\n' "$r" >&2
      exit_code=2
    fi
  done
else
  if [ -d "$ROOT" ]; then
    for r in "$ROOT"/*; do
      [ -d "$r" ] || continue
      r="${r%/}"
      if [ -f "$r/.git" ]; then
        continue
      fi
      if [ -d "$r/.git" ] && abs_r=$(cd "$r" 2>/dev/null && pwd -P); then
        TARGET_REPOS+=("$abs_r")
      fi
    done
  fi
fi

tot_trees=0
tot_remove=0
tot_keep_dirty=0
tot_keep_open=0
tot_keep_no_pr=0
tot_keep_detached=0
tot_missing=0
tot_branches_remove=0
tot_keep_diverged=0
tot_remote_remove=0
tot_unknown=0

for repo in "${TARGET_REPOS[@]}"; do
  repo_name="$(basename "$repo")"

  repo_trees=0
  repo_remove=0
  repo_keep_dirty=0
  repo_keep_open=0
  repo_keep_no_pr=0
  repo_keep_detached=0
  repo_missing=0
  repo_branches_remove=0
  repo_keep_diverged=0
  repo_remote_remove=0
  repo_unknown=0

  : > "$TMP/keep_branches.txt"
  : > "$TMP/remove_tree_branches.txt"
  : > "$TMP/unattached_branch_removals.txt"
  : > "$TMP/attached_branch_removals.txt"
  : > "$TMP/prs.tsv"

  default_branch=""
  remote_heads_ok=0
  : > "$TMP/remote_branches.txt"

  has_gh=0
  origin_url=$(git -C "$repo" config --get remote.origin.url 2>/dev/null || git -C "$repo" remote get-url origin 2>/dev/null || true)
  slug=""
  if [ -n "$origin_url" ]; then
    case "$origin_url" in
      *github.com[:/]*)
        slug=$(printf '%s' "$origin_url" | sed -E 's#.*github.com[:/]##; s#\.git$##')
        ;;
    esac
    ls_remote_raw=""
    if ls_remote_raw=$(git -C "$repo" ls-remote --symref origin HEAD "refs/heads/*" 2>/dev/null); then
      default_branch=$(printf '%s\n' "$ls_remote_raw" | awk '$1 == "ref:" && $3 == "HEAD" { sub(/^refs\/heads\//, "", $2); print $2; exit }')
      if [ -n "$default_branch" ]; then
        remote_heads_ok=1
      fi
      printf '%s\n' "$ls_remote_raw" | awk '$1 != "ref:" && $2 ~ /^refs\/heads\// { sub(/^refs\/heads\//, "", $2); print $2 "\t" $1 }' > "$TMP/remote_branches.txt"
    fi
    if [ ! -s "$TMP/remote_branches.txt" ]; then
      git -C "$repo" for-each-ref --format='%(refname:strip=3)%09%(objectname)' refs/remotes/origin/ 2>/dev/null | awk '$1 != "HEAD"' > "$TMP/remote_branches.txt" || true
    fi
  fi

  gh_cause="gh pr list failed"
  if [ -z "$origin_url" ]; then
    gh_cause="gh pr list not run"
  elif [ -z "$slug" ]; then
    gh_cause="gh pr list not run (origin is not a GitHub URL)"
  fi
  if [ -n "$slug" ]; then
    gh_output=""
    if gh_output=$(gh pr list --repo "$slug" --state all --limit "$PR_LIMIT" --json number,state,headRefName,headRefOid 2>/dev/null); then
      py_rc=0
      printf '%s' "$gh_output" | python3 -c '
import json, sys
cap = int(sys.argv[1])
raw = sys.stdin.read()
try:
    data = json.loads(raw)
except Exception:
    sys.exit(1)
if len(data) >= cap:
    sys.exit(3)
prs = {}
for item in data:
    b = item.get("headRefName")
    if not b:
        continue
    prs.setdefault(b, []).append(item)
for b, items in prs.items():
    # Every PR on a branch is kept. An open one is chosen over any closed or
    # merged one whatever the numbering, so it blocks every removal for the
    # branch; otherwise the highest-numbered PR is chosen.
    open_items = [i for i in items if str(i.get("state", "")).upper() == "OPEN"]
    pool = open_items or items
    item = max(pool, key=lambda i: i.get("number", 0))
    st = str(item.get("state", "")).upper()
    print("%s\t%s\t%s\t%s" % (b, item.get("number", 0), st, item.get("headRefOid", "")))
' "$PR_LIMIT" > "$TMP/prs.tsv" 2>/dev/null || py_rc=$?
      if [ "$py_rc" -eq 0 ]; then
        has_gh=1
      else
        : > "$TMP/prs.tsv"
        if [ "$py_rc" -eq 3 ]; then
          gh_cause="gh pr list reached its $PR_LIMIT-result cap, so older PRs may be missing"
        fi
      fi
    fi
  fi

  gh_reason="-"
  if [ "$has_gh" -eq 0 ] && [ -n "$slug" ]; then
    gh_reason="gh-failed"
  fi

  # One diagnostic per incomplete repository: the cause, then exit 2 for the run.
  # Removal lines are only ever emitted when remote heads and gh both succeeded.
  incomplete_cause=""
  if [ "$remote_heads_ok" -eq 0 ]; then
    if [ -z "$origin_url" ]; then
      incomplete_cause="no origin remote"
    else
      incomplete_cause="remote heads could not be read from origin (ls-remote failed or origin HEAD unresolved)"
    fi
  fi
  if [ "$has_gh" -eq 0 ]; then
    if [ -n "$incomplete_cause" ]; then
      incomplete_cause="$incomplete_cause and $gh_cause"
    else
      incomplete_cause="$gh_cause"
    fi
  fi
  if [ -n "$incomplete_cause" ]; then
    printf 'worktree-census: %s: %s; census incomplete, rows are UNKNOWN and no removals are emitted\n' "$repo_name" "$incomplete_cause" >&2
    exit_code=2
  fi

  git -C "$repo" worktree list --porcelain > "$TMP/raw_worktrees.txt"
  awk '
  /^worktree / {
    tree_count++
    p = substr($0, 10)
    b = ""
    is_detached = 0
    next
  }
  /^branch / {
    b = substr($0, 8)
    sub(/^refs\/heads\//, "", b)
    next
  }
  /^detached/ {
    is_detached = 1
    b = "(detached)"
    next
  }
  /^$/ {
    if (p != "") {
      if (b == "") b = "(detached)"
      print tree_count "	" p "	" b
      p = ""
      b = ""
    }
  }
  END {
    if (p != "") {
      if (b == "") b = "(detached)"
      print tree_count "	" p "	" b
    }
  }
  ' "$TMP/raw_worktrees.txt" > "$TMP/parsed_worktrees.tsv"

  while IFS=$'	' read -r tree_idx tree_path tree_branch; do
    [ -n "$tree_idx" ] || continue

    if [ "$tree_idx" -eq 1 ]; then
      if [ "$tree_branch" != "(detached)" ] && [ -n "$tree_branch" ]; then
        echo "$tree_branch" >> "$TMP/keep_branches.txt"
      fi
      continue
    fi

    repo_trees=$((repo_trees + 1))

    pr_line=""
    pr_num=""
    pr_state=""
    pr_oid=""
    if [ "$tree_branch" != "(detached)" ] && [ "$has_gh" -eq 1 ]; then
      pr_line=$(awk -F'	' -v target="$tree_branch" '$1 == target { print $2 "	" $3 "	" $4; exit }' "$TMP/prs.tsv")
      if [ -n "$pr_line" ]; then
        pr_num=$(printf '%s' "$pr_line" | cut -f1)
        pr_state=$(printf '%s' "$pr_line" | cut -f2)
        pr_oid=$(printf '%s' "$pr_line" | cut -f3)
      fi
    fi

    if [ ! -e "$tree_path" ]; then
      verdict="MISSING (git -C $repo worktree prune --dry-run)"
      dirty="MISSING"
      if [ -n "$pr_line" ]; then
        pr="#$pr_num $pr_state"
      elif [ "$tree_branch" = "(detached)" ]; then
        pr="-"
      else
        pr="no-pr"
      fi
      repo_missing=$((repo_missing + 1))
      if [ "$tree_branch" != "(detached)" ]; then
        echo "$tree_branch" >> "$TMP/keep_branches.txt"
      fi
    elif [ "$has_gh" -eq 0 ]; then
      verdict="UNKNOWN"
      status_rc=0
      status_raw=$(git -C "$tree_path" status --porcelain 2>/dev/null) || status_rc=$?
      if [ "$status_rc" -ne 0 ]; then
        dirty="-"
      elif [ -z "$status_raw" ]; then
        dirty="0"
      else
        dirty=$(printf '%s\n' "$status_raw" | wc -l | tr -d ' ')
      fi
      pr="-"
      repo_unknown=$((repo_unknown + 1))
      if [ "$tree_branch" != "(detached)" ]; then
        echo "$tree_branch" >> "$TMP/keep_branches.txt"
      fi
    else
      status_rc=0
      status_raw=$(git -C "$tree_path" status --porcelain 2>/dev/null) || status_rc=$?
      if [ "$status_rc" -ne 0 ]; then
        verdict="UNKNOWN"
        dirty="-"
        if [ -n "$pr_line" ]; then
          pr="#$pr_num $pr_state"
        elif [ "$tree_branch" = "(detached)" ]; then
          pr="-"
        else
          pr="no-pr"
        fi
        repo_unknown=$((repo_unknown + 1))
        if [ "$tree_branch" != "(detached)" ]; then
          echo "$tree_branch" >> "$TMP/keep_branches.txt"
        fi
      elif [ -n "$status_raw" ]; then
        verdict="KEEP-DIRTY"
        dirty=$(printf '%s\n' "$status_raw" | wc -l | tr -d ' ')
        if [ -n "$pr_line" ]; then
          pr="#$pr_num $pr_state"
        elif [ "$tree_branch" = "(detached)" ]; then
          pr="-"
        else
          pr="no-pr"
        fi
        repo_keep_dirty=$((repo_keep_dirty + 1))
        if [ "$tree_branch" != "(detached)" ]; then
          echo "$tree_branch" >> "$TMP/keep_branches.txt"
        fi
      elif [ "$tree_branch" = "(detached)" ]; then
        verdict="KEEP-DETACHED"
        dirty="0"
        pr="-"
        repo_keep_detached=$((repo_keep_detached + 1))
      elif [ -z "$pr_line" ]; then
        verdict="KEEP-NO-PR"
        dirty="0"
        pr="no-pr"
        repo_keep_no_pr=$((repo_keep_no_pr + 1))
        echo "$tree_branch" >> "$TMP/keep_branches.txt"
      elif [ "$pr_state" = "OPEN" ]; then
        verdict="KEEP-OPEN"
        dirty="0"
        pr="#$pr_num $pr_state"
        repo_keep_open=$((repo_keep_open + 1))
        echo "$tree_branch" >> "$TMP/keep_branches.txt"
      elif [ "$pr_state" = "MERGED" ] || [ "$pr_state" = "CLOSED" ]; then
        # REMOVE only when the tree's tip is the PR head: a tree advanced past
        # it is KEEP-DIVERGED, and a tip that cannot be read is UNKNOWN.
        tip_rc=0
        tree_tip=$(git -C "$tree_path" rev-parse HEAD 2>/dev/null) || tip_rc=$?
        dirty="0"
        pr="#$pr_num $pr_state"
        if [ "$remote_heads_ok" -ne 1 ] || [ "$tip_rc" -ne 0 ] || [ -z "$tree_tip" ]; then
          verdict="UNKNOWN"
          repo_unknown=$((repo_unknown + 1))
          echo "$tree_branch" >> "$TMP/keep_branches.txt"
        elif [ "$tree_tip" != "$pr_oid" ]; then
          verdict="KEEP-DIVERGED"
          repo_keep_diverged=$((repo_keep_diverged + 1))
          echo "$tree_branch" >> "$TMP/keep_branches.txt"
        else
          verdict="REMOVE"
          repo_remove=$((repo_remove + 1))
          worktree_removal_line "$repo" "$tree_path" "$tree_branch" "$pr_oid" >> "$OUT/worktree-removals.txt"
          echo "$tree_branch" >> "$TMP/remove_tree_branches.txt"
        fi
      else
        verdict="UNKNOWN"
        dirty="0"
        pr="#$pr_num $pr_state"
        repo_unknown=$((repo_unknown + 1))
        echo "$tree_branch" >> "$TMP/keep_branches.txt"
      fi
    fi

    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "tree" "$tree_path" "$tree_branch" "$dirty" "$pr" "$verdict" >> "$OUT/census.tsv"
  done < "$TMP/parsed_worktrees.tsv"

  if [ "$remote_heads_ok" -eq 0 ]; then
    if [ "$repo_unknown" -eq 0 ]; then
      repo_unknown=1
    fi
  fi

  git -C "$repo" for-each-ref --format='%(refname:short)%09%(objectname)' refs/heads/ > "$TMP/local_branches.txt" 2>/dev/null || true
  if [ -f "$TMP/local_branches.txt" ]; then
    while IFS=$'\t' read -r b_name b_sha; do
      [ -n "$b_name" ] || continue
      if [ "$remote_heads_ok" -eq 1 ] && [ "$has_gh" -eq 1 ]; then
        if [ "$b_name" = "main" ] || [ "$b_name" = "master" ] || [ "$b_name" = "$default_branch" ]; then
          continue
        fi
        if grep -Fxq "$b_name" "$TMP/keep_branches.txt" 2>/dev/null; then
          continue
        fi

        b_pr_line=$(awk -F'\t' -v target="$b_name" '$1 == target { print $2 "\t" $3 "\t" $4; exit }' "$TMP/prs.tsv")
        if [ -z "$b_pr_line" ]; then
          b_verdict="KEEP-NO-PR"
          printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "branch" "$b_name" "$b_name" "-" "no-pr" "$b_verdict" >> "$OUT/census.tsv"
        else
          b_pr_num=$(printf '%s' "$b_pr_line" | cut -f1)
          b_pr_state=$(printf '%s' "$b_pr_line" | cut -f2)
          b_pr_oid=$(printf '%s' "$b_pr_line" | cut -f3)

          if [ "$b_pr_state" = "OPEN" ]; then
            b_verdict="KEEP-OPEN"
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "branch" "$b_name" "$b_name" "-" "#$b_pr_num $b_pr_state" "$b_verdict" >> "$OUT/census.tsv"
          elif [ "$b_pr_state" = "MERGED" ] || [ "$b_pr_state" = "CLOSED" ]; then
            b_pr_str="#$b_pr_num $b_pr_state"
            if [ "$b_sha" = "$b_pr_oid" ]; then
              b_verdict="BRANCH-REMOVE"
              repo_branches_remove=$((repo_branches_remove + 1))
              if grep -Fxq "$b_name" "$TMP/remove_tree_branches.txt" 2>/dev/null; then
                branch_removal_line "$repo" "$b_name" "$b_sha" >> "$TMP/attached_branch_removals.txt"
              else
                branch_removal_line "$repo" "$b_name" "$b_sha" >> "$TMP/unattached_branch_removals.txt"
              fi
            else
              b_verdict="KEEP-DIVERGED"
              repo_keep_diverged=$((repo_keep_diverged + 1))
            fi
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "branch" "$b_name" "$b_name" "-" "$b_pr_str" "$b_verdict" >> "$OUT/census.tsv"
          else
            b_verdict="UNKNOWN"
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "branch" "$b_name" "$b_name" "-" "#$b_pr_num $b_pr_state" "$b_verdict" >> "$OUT/census.tsv"
          fi
        fi
      else
        b_pr_str="no-pr"
        if [ "$has_gh" -eq 1 ]; then
          b_pr_line=$(awk -F'\t' -v target="$b_name" '$1 == target { print $2 "\t" $3 "\t" $4; exit }' "$TMP/prs.tsv")
          if [ -n "$b_pr_line" ]; then
            b_pr_num=$(printf '%s' "$b_pr_line" | cut -f1)
            b_pr_state=$(printf '%s' "$b_pr_line" | cut -f2)
            b_pr_str="#$b_pr_num $b_pr_state"
          fi
        else
          b_pr_str="$gh_reason"
        fi
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "branch" "$b_name" "$b_name" "-" "$b_pr_str" "UNKNOWN" >> "$OUT/census.tsv"
      fi
    done < "$TMP/local_branches.txt"
  fi

  if [ -f "$TMP/unattached_branch_removals.txt" ]; then
    cat "$TMP/unattached_branch_removals.txt" >> "$OUT/branch-removals.txt"
  fi
  if [ -f "$TMP/attached_branch_removals.txt" ]; then
    cat "$TMP/attached_branch_removals.txt" >> "$OUT/branch-removals.txt"
  fi

  if [ -f "$TMP/remote_branches.txt" ]; then
    while IFS=$'\t' read -r r_name r_sha; do
      [ -n "$r_name" ] || continue
      if [ "$remote_heads_ok" -eq 1 ] && [ "$has_gh" -eq 1 ]; then
        if [ "$r_name" = "main" ] || [ "$r_name" = "master" ] || [ "$r_name" = "$default_branch" ]; then
          continue
        fi

        r_pr_line=$(awk -F'\t' -v target="$r_name" '$1 == target { print $2 "\t" $3 "\t" $4; exit }' "$TMP/prs.tsv")
        if [ -z "$r_pr_line" ]; then
          r_verdict="KEEP-NO-PR"
          printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "remote" "origin/$r_name" "$r_name" "-" "no-pr" "$r_verdict" >> "$OUT/census.tsv"
        else
          r_pr_num=$(printf '%s' "$r_pr_line" | cut -f1)
          r_pr_state=$(printf '%s' "$r_pr_line" | cut -f2)
          r_pr_oid=$(printf '%s' "$r_pr_line" | cut -f3)

          if [ "$r_pr_state" = "OPEN" ]; then
            r_verdict="KEEP-OPEN"
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "remote" "origin/$r_name" "$r_name" "-" "#$r_pr_num $r_pr_state" "$r_verdict" >> "$OUT/census.tsv"
          elif [ "$r_pr_state" = "MERGED" ] || [ "$r_pr_state" = "CLOSED" ]; then
            if [ "$r_sha" = "$r_pr_oid" ]; then
              r_verdict="REMOTE-REMOVE"
              repo_remote_remove=$((repo_remote_remove + 1))
              printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "remote" "origin/$r_name" "$r_name" "-" "#$r_pr_num $r_pr_state" "$r_verdict" >> "$OUT/census.tsv"
              printf 'git -C %q push %q origin %q\n' "$repo" "--force-with-lease=refs/heads/${r_name}:${r_sha}" ":refs/heads/${r_name}" >> "$OUT/remote-branch-removals.txt"
            else
              r_verdict="KEEP-DIVERGED"
              repo_keep_diverged=$((repo_keep_diverged + 1))
              printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "remote" "origin/$r_name" "$r_name" "-" "#$r_pr_num $r_pr_state" "$r_verdict" >> "$OUT/census.tsv"
            fi
          else
            r_verdict="UNKNOWN"
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "remote" "origin/$r_name" "$r_name" "-" "#$r_pr_num $r_pr_state" "$r_verdict" >> "$OUT/census.tsv"
          fi
        fi
      else
        r_pr_str="no-pr"
        if [ "$has_gh" -eq 1 ]; then
          r_pr_line=$(awk -F'\t' -v target="$r_name" '$1 == target { print $2 "\t" $3 "\t" $4; exit }' "$TMP/prs.tsv")
          if [ -n "$r_pr_line" ]; then
            r_pr_num=$(printf '%s' "$r_pr_line" | cut -f1)
            r_pr_state=$(printf '%s' "$r_pr_line" | cut -f2)
            r_pr_str="#$r_pr_num $r_pr_state"
          fi
        else
          r_pr_str="$gh_reason"
        fi
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo_name" "remote" "origin/$r_name" "$r_name" "-" "$r_pr_str" "UNKNOWN" >> "$OUT/census.tsv"
      fi
    done < "$TMP/remote_branches.txt"
  fi

  if [ "$has_gh" -eq 0 ] && [ "$repo_trees" -eq 0 ]; then
    repo_unknown=1
  fi

  printf '%s trees=%d remove=%d keep-dirty=%d keep-open=%d keep-no-pr=%d keep-detached=%d missing=%d branches-remove=%d keep-diverged=%d remote-remove=%d unknown=%d\n' \
    "$repo_name" "$repo_trees" "$repo_remove" "$repo_keep_dirty" "$repo_keep_open" "$repo_keep_no_pr" "$repo_keep_detached" "$repo_missing" "$repo_branches_remove" "$repo_keep_diverged" "$repo_remote_remove" "$repo_unknown"

  tot_trees=$((tot_trees + repo_trees))
  tot_remove=$((tot_remove + repo_remove))
  tot_keep_dirty=$((tot_keep_dirty + repo_keep_dirty))
  tot_keep_open=$((tot_keep_open + repo_keep_open))
  tot_keep_no_pr=$((tot_keep_no_pr + repo_keep_no_pr))
  tot_keep_detached=$((tot_keep_detached + repo_keep_detached))
  tot_missing=$((tot_missing + repo_missing))
  tot_branches_remove=$((tot_branches_remove + repo_branches_remove))
  tot_keep_diverged=$((tot_keep_diverged + repo_keep_diverged))
  tot_remote_remove=$((tot_remote_remove + repo_remote_remove))
  tot_unknown=$((tot_unknown + repo_unknown))
done

printf 'TOTAL trees=%d remove=%d keep-dirty=%d keep-open=%d keep-no-pr=%d keep-detached=%d missing=%d branches-remove=%d keep-diverged=%d remote-remove=%d unknown=%d\n' \
  "$tot_trees" "$tot_remove" "$tot_keep_dirty" "$tot_keep_open" "$tot_keep_no_pr" "$tot_keep_detached" "$tot_missing" "$tot_branches_remove" "$tot_keep_diverged" "$tot_remote_remove" "$tot_unknown"

exit "$exit_code"
