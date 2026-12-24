#!/usr/bin/env bash
# Allow rule for the installed fixed path (add to Claude Code permissions):
# Bash(<install-root>/scripts/ff-push.sh *)
# The git guard sees only this outer command, so this script guards the inner push.
# The allow line trusts the file at this fixed path, and the clean repository below
# carries the same trust. It never pushes the repository's default branch, read live
# from origin, under any spelling that resolves to it, and refuses when that read fails.
#
# A confined lane can write its worktree and the git common dir (config, hooks, refs),
# and this script runs in the unsandboxed seat. So it works in two phases:
#   1. Read phase, in the lane's repository: plumbing only (rev-parse, symbolic-ref,
#      config --local). These read the lane's config but run no program from it.
#   2. Clean phase: every command that talks to origin, compares commits or inspects
#      the worktree runs with GIT_DIR set to an empty bare repository this script owns,
#      borrowing the lane's objects through GIT_OBJECT_DIRECTORY. Git then reads the
#      seat's own system and global config (where the credential helper lives) and
#      never the lane's config, hooks, filters, fsmonitor, remote definitions or
#      submodule repositories. No repository hook runs. Pinned on every clean-phase
#      command: core.hooksPath=/dev/null, core.fsmonitor=false, core.commitGraph=false.
# The lane can also write the borrowed object store, so after git's own ancestry check
# the ancestry is walked again on commit bytes this script hashes itself
# (ancestry_unverified when that fails). An honest repository meets that refusal only
# past the cap of 2000 commits visited (merged sides count) or with a NUL byte in a
# commit message on the way. The walk costs about two git processes per commit.
# A sha256 repository would too (the clean repository is sha1); it is refused earlier,
# at the worktree check.
# Worktree check: a staged gitlink change refuses. The lane's core.fileMode=false is
# carried over.
# The default branch and origin's tip come from one ls-remote of the origin URL, and the
# push goes to that same URL with the commit id and the destination spelled in full:
#   git push -- <url> <commit>:refs/heads/<branch>
# Only https and ssh transports are allowed (FF_PUSH_ALLOW_PROTOCOLS overrides, for
# tests): a local-path origin would run that repository's receive hooks in the seat.
# The URL is used as the lane's config spells it: confirm a repository's origin before
# trusting a push from it.
set -euo pipefail

refuse() { printf 'ff-push: %s\n' "$1" >&2; exit 1; }

[[ $# -eq 2 ]] || refuse 'usage: expected <repo-path> <branch> only'
repo=$1
branch=$2

[[ -d "$repo" ]] || refuse 'repo_not_found: repository path does not exist'
[[ "$(git -C "$repo" rev-parse --is-inside-work-tree 2>/dev/null)" == true ]] || refuse 'not_worktree: repository is not a worktree'
[[ "$branch" != +* && "$branch" != *:+* && "$branch" != --force* ]] || refuse 'force_refspec: force push is forbidden'
[[ "$branch" != --delete && "$branch" != :* && "$branch" != *: ]] || refuse 'delete_refspec: delete push is forbidden'
[[ "$branch" != refs/tags/* && "$branch" != *refs/tags/* && "$branch" != --tags && "$branch" != --follow-tags ]] || refuse 'tag_refspec: tag push is forbidden'
[[ "$branch" != *:* && "$branch" != -* ]] || refuse 'invalid_branch: expected a branch name, not a refspec or option'
git check-ref-format --branch "$branch" >/dev/null 2>&1 || refuse 'invalid_branch: branch name is invalid'

# Read phase. The origin URL as the lane's own config file spells it (no includes, no
# insteadOf rewriting): exactly one non-empty value. A pushurl is read only to refuse one.
lane=(git --no-pager -C "$repo")
urls=()
while IFS= read -r -d '' value; do urls+=("$value"); done < <("${lane[@]}" config --local -z --get-all remote.origin.url 2>/dev/null || true)
[[ ${#urls[@]} -eq 1 && -n "${urls[0]}" ]] || refuse 'origin_url_missing: cannot resolve origin'
url=${urls[0]}
pushurls=()
while IFS= read -r -d '' value; do pushurls+=("$value"); done < <("${lane[@]}" config --local -z --get-all remote.origin.pushurl 2>/dev/null || true)
for value in ${pushurls[@]+"${pushurls[@]}"}; do
  [[ -n "$value" ]] || refuse 'origin_push_url_missing: cannot resolve push destination'
done
# Plumbing path reads; a failure exits through set -e.
objects=$("${lane[@]}" rev-parse --path-format=absolute --git-path objects)
top=$("${lane[@]}" rev-parse --path-format=absolute --show-toplevel)
index=$("${lane[@]}" rev-parse --path-format=absolute --git-path index)
exclude=$("${lane[@]}" rev-parse --path-format=absolute --git-path info/exclude)

# The clean repository: bare, no template (so no hooks folder), created once from /
# (so no repository's config, such as init.templateDir, is read) and never written
# afterwards. It must sit where no lane can write.
state=${FF_PUSH_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/ff-push}
clean_repo=$state/clean.git
[[ "$clean_repo" == /* ]] || refuse 'clean_repo_failed: the clean repository path must be absolute'
if [[ ! -f "$clean_repo/HEAD" ]]; then
  { mkdir -p "$state" && git -C / init -q --bare --template= "$clean_repo"; } >/dev/null 2>&1 \
    || refuse 'clean_repo_failed: cannot create the clean repository'
fi
protocols=${FF_PUSH_ALLOW_PROTOCOLS:-https:ssh}
# The pins keep a seat-level (global) hooks path or fsmonitor out of the clean phase,
# and stop git taking parents from a commit-graph file the lane wrote.
clean=(env GIT_DIR="$clean_repo" GIT_OBJECT_DIRECTORY="$objects" GIT_ALLOW_PROTOCOL="$protocols"
  git --no-pager -c core.hooksPath=/dev/null -c core.fsmonitor=false -c core.commitGraph=false)

remote_output=$("${clean[@]}" ls-remote --symref -- "$url" HEAD "refs/heads/$branch") || refuse "default_branch_unknown: cannot read origin's default branch"
default_branch=
before=
while IFS= read -r line; do
  case "$line" in
    'ref: refs/heads/'*$'\tHEAD')
      if [[ -z "$default_branch" ]]; then
        default_branch=${line#ref: refs/heads/}
        default_branch=${default_branch%$'\tHEAD'}
      fi ;;
    *$'\trefs/heads/'"$branch") before=${line%%$'\t'*} ;;
  esac
done <<< "$remote_output"
[[ -n "$default_branch" ]] || refuse "default_branch_unknown: origin's HEAD does not name a branch"
# The push spells the destination in full, so only refs/heads/<branch> can move; all
# three spellings still refuse so the answer does not depend on the spelling.
case "$branch" in
  "$default_branch"|"heads/$default_branch"|"refs/heads/$default_branch")
    refuse "default_branch: $branch is the repository's default branch" ;;
esac

head_ref=$("${lane[@]}" symbolic-ref --quiet HEAD) || refuse 'wrong_branch: detached HEAD'
[[ "$head_ref" == "refs/heads/$branch" ]] || refuse "wrong_branch: checked out ${head_ref#refs/heads/}, requested $branch"
after=$("${lane[@]}" rev-parse --verify --quiet 'HEAD^{commit}') || refuse 'wrong_branch: HEAD names no commit'

# Worktree check from the clean repository: the lane's index and files are data. Staged,
# unstaged and untracked changes (honouring .gitignore, the lane's info/exclude and the
# seat's global excludes) refuse; lane-local filters and line-ending config do not apply.
tree=(env GIT_WORK_TREE="$top" GIT_INDEX_FILE="$index" "${clean[@]}" --no-optional-locks -C "$top")
# core.fileMode=false is carried over when the lane's own config sets it. Git reads the
# value as a boolean; only its canonical answer is compared, so the lane's text never
# reaches a command line.
[[ "$("${lane[@]}" config --local --type=bool --get core.fileMode 2>/dev/null || true)" != false ]] \
  || tree+=(-c core.fileMode=false)
quiet=(diff --quiet --no-ext-diff --no-textconv)
others=(ls-files --others --exclude-standard)
[[ ! -f "$exclude" ]] || others+=("--exclude-from=$exclude")
dirty=0
inspect() {
  local rc=0 out
  out=$("${tree[@]}" "$@") || rc=$?
  [[ $rc -eq 0 || $rc -eq 1 ]] || refuse 'status_failed: cannot inspect worktree'
  [[ $rc -eq 0 && -z "$out" ]] || dirty=1
}
# Index against the commit: a staged gitlink change counts. The option is spelled here
# so neither .gitmodules nor a global diff.ignoreSubmodules can hide it; in --cached mode
# git compares the recorded ids only and starts nothing inside a submodule.
inspect "${quiet[@]}" --ignore-submodules=dirty --cached "$after" --
# Worktree against the index: submodule folders are not looked into at all.
inspect "${quiet[@]}" --ignore-submodules=all --
inspect "${others[@]}"
[[ $dirty -eq 0 ]] || refuse 'dirty_tree: commit or remove worktree changes first'

# The push goes to the URL the default branch was read from, so a pushurl has no say;
# one that names anywhere else is still refused rather than silently ignored.
[[ ${#pushurls[@]} -eq 0 || ( ${#pushurls[@]} -eq 1 && "${pushurls[0]}" == "$url" ) ]] || refuse 'pushurl_differs: origin push destinations must be the single fetch destination'

# before is origin's own tip, read above; the local tracking ref is never consulted
# (a lane can write it) and the push does not update it.
[[ -n "$before" ]] || refuse 'missing_origin_branch: origin has no such branch'
[[ "$before" != "$after" ]] || refuse 'not_strict_descendant: local branch equals origin'
"${clean[@]}" merge-base --is-ancestor "$before" "$after" 2>/dev/null || refuse 'non_ff: local branch does not descend from origin'

# merge-base trusts the borrowed store: git does not check a parent's bytes against its
# name when it walks history, so a rewritten loose object can claim any parent. Walk the
# ancestry again on bytes this script reads once and hashes itself. Each commit must hash
# to the name it was looked up by, and its parents come from those same bytes (held in a
# shell variable, never re-read), parsed as git parses a commit header: the tree line,
# then consecutive parent lines. A commit that hashes to its name has one fixed parent
# list, so a store rewritten during the run cannot change a verified answer. The shell
# drops a NUL byte, so such a commit fails its hash and refuses. Any doubt refuses; the
# cap bounds the work (a seat may set FF_PUSH_WALK_LIMIT lower, never higher).
walk_limit=2000
case "${FF_PUSH_WALK_LIMIT:-}" in
  ''|*[!0123456789]*|0*) ;;
  *) [[ ${#FF_PUSH_WALK_LIMIT} -gt 4 || $FF_PUSH_WALK_LIMIT -ge $walk_limit ]] || walk_limit=$FF_PUSH_WALK_LIMIT ;;
esac
id_length=${#after}
full_id() { [[ ${#1} -eq $id_length && "$1" != *[!0123456789abcdef]* ]]; }
verified_descends() { # $1 origin's tip, $2 the commit to push
  local target=$1 queue=$2 seen=" $2 " id data hash line rest parents parent visited=0
  full_id "$target" && full_id "$queue" || return 1
  while [[ -n "$queue" ]]; do
    id=${queue%% *}
    if [[ "$queue" == *' '* ]]; then queue=${queue#* }; else queue=; fi
    [[ $visited -lt $walk_limit ]] || return 1
    visited=$((visited + 1))
    # One read of the store; the trailing x keeps the object's final newlines.
    { data=$("${clean[@]}" cat-file commit "$id" 2>/dev/null && printf x); } 2>/dev/null || return 1
    data=${data%x}
    hash=$(printf '%s' "$data" | "${clean[@]}" hash-object -t commit --literally --stdin 2>/dev/null) || return 1
    [[ "$hash" == "$id" ]] || return 1
    rest=$data
    [[ "$rest" == *$'\n'* ]] || return 1
    line=${rest%%$'\n'*}
    rest=${rest#*$'\n'}
    [[ "$line" == 'tree '* ]] && full_id "${line#tree }" || return 1
    parents=
    while [[ "$rest" == 'parent '*$'\n'* ]]; do
      line=${rest%%$'\n'*}
      rest=${rest#*$'\n'}
      full_id "${line#parent }" || return 1
      parents="$parents ${line#parent }"
    done
    [[ "$rest" != 'parent '* ]] || return 1
    for parent in $parents; do
      [[ "$parent" != "$target" ]] || return 0
      [[ "$seen" != *" $parent "* ]] || continue
      seen="$seen$parent "
      queue="${queue:+$queue }$parent"
    done
  done
  return 1
}
verified_descends "$before" "$after" \
  || refuse 'ancestry_unverified: cannot confirm on hashed commit objects that the local branch descends from origin'

"${clean[@]}" push -- "$url" "$after:refs/heads/$branch"
printf 'ff-push: %s -> %s\n' "$before" "$after"
