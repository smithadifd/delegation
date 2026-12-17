#!/usr/bin/env bash
# Tests for scripts/lib/sandbox-envelope.sh: the library is sourced with no
# cmux anywhere on PATH, has no side effects on source, and
# sandbox_envelope_prefix returns the codex write-envelope prefix (NUL
# separated) or refuses by name.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
LIB="$HERE/scripts/lib/sandbox-envelope.sh"
TMP=$(cd "$(mktemp -d)" && pwd -P)
FAILURES=0
UUID=11111111-2222-4333-8444-555555555555

pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
assert_eq() { if [ "$1" = "$2" ]; then pass "$3"; else fail "$3 (expected [$1], got [$2])"; fi; }

# A PATH that holds only what the library needs: no cmux, and codex only where
# a case adds it.
TOOLS="$TMP/tools"
CODEX_BIN="$TMP/codex-bin"
mkdir -p "$TOOLS" "$CODEX_BIN"
for name in bash git python3 sed head mkdir cat env tr dirname; do
  found=$(command -v "$name") && ln -s "$found" "$TOOLS/$name"
done
printf '#!/bin/sh\nexit 0\n' >"$CODEX_BIN/codex"
chmod +x "$CODEX_BIN/codex"
PATH_NO_CODEX="$TOOLS"
PATH_CODEX="$CODEX_BIN:$TOOLS"
if PATH="$PATH_CODEX" command -v cmux >/dev/null 2>&1; then fail "cmux is absent from the test PATH"; else pass "cmux is absent from the test PATH"; fi

# Stub repo with a linked worktree; the main root is trusted.
git init -q "$TMP/repo"
git -C "$TMP/repo" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m init
git -C "$TMP/repo" worktree add -q -b wt "$TMP/wt"
git -C "$TMP/repo" worktree add -q -b wt-space "$TMP/wt with space"
REPO=$(cd "$TMP/repo" && pwd -P)
WT=$(cd "$TMP/wt" && pwd -P)
SLUG=$(printf '%s' "$WT" | sed 's/[^A-Za-z0-9]/-/g')
mkdir -p "$TMP/home" "$TMP/home-untrusted"
FIXTURE_HOME="$TMP/home"
printf '{"projects": {"%s": {"hasTrustDialogAccepted": true}}}\n' "$REPO" >"$FIXTURE_HOME/.claude.json"
printf '{"projects": {"%s": {"hasTrustDialogAccepted": false}}}\n' "$REPO" >"$TMP/home-untrusted/.claude.json"
SCRATCH="$TMP/scratch"

# Sourcing defines functions only: no output, no directories, no shell option
# changes in the caller.
shell_opts() { printf '%s|' "$-"; if [ -o pipefail ]; then echo pipefail; else echo nopipefail; fi; }
shell_opts >"$TMP/opts.before"  # a command substitution would hide errexit
out=$(cd "$TMP" && HOME="$TMP/home-source" PATH="$PATH_CODEX" bash -c 'source "$1"' _ "$LIB" 2>&1)
assert_eq "" "$out" "sourcing prints nothing"
[ ! -e "$TMP/home-source" ] && pass "sourcing creates nothing" || fail "sourcing created a directory"
HOME="$TMP/home" PATH="$PATH_CODEX" source "$LIB"
shell_opts >"$TMP/opts.after"
assert_eq "$(cat "$TMP/opts.before")" "$(cat "$TMP/opts.after")" "sourcing leaves the caller's shell options alone"
[ ! -e "$FIXTURE_HOME/.claude" ] && pass "sourcing under a real HOME creates no state dirs" || fail "sourcing created state dirs"
declare -F sandbox_envelope_prefix >/dev/null && pass "sandbox_envelope_prefix is defined after sourcing" || fail "sandbox_envelope_prefix undefined"

# The prefix, byte for byte, for the stub worktree.
WT_GITDIR="$REPO/.git/worktrees/wt"
ROOTS="[\"$WT\",\"$REPO/.git\",\"$FIXTURE_HOME/.claude/projects/$SLUG\",\"$FIXTURE_HOME/.claude/session-env/$UUID\",\"$TMP/scratch\",\"$WT_GITDIR\"]"
printf '%s\0' codex sandbox -c 'sandbox_mode="workspace-write"' -c 'sandbox_workspace_write.network_access=true' \
  -c "sandbox_workspace_write.writable_roots=$ROOTS" -- >"$TMP/expected.prefix"
rc=0
(HOME="$TMP/home" PATH="$PATH_CODEX"; sandbox_envelope_prefix "$WT" "$UUID" "$SCRATCH") >"$TMP/actual.prefix" 2>"$TMP/actual.err" || rc=$?
assert_eq 0 "$rc" "prefix call succeeds with no cmux on PATH"
if cmp -s "$TMP/expected.prefix" "$TMP/actual.prefix"; then pass "prefix is the NUL-separated codex sandbox argv with five roots plus the linked worktree's own git dir"; else fail "prefix bytes differ"; fi
assert_eq "" "$(cat "$TMP/actual.err")" "prefix call is silent on stderr"
[ -d "$FIXTURE_HOME/.claude/projects/$SLUG" ] && pass "prefix pre-creates the transcript dir" || fail "transcript dir missing"
[ -d "$FIXTURE_HOME/.claude/session-env/$UUID" ] && pass "prefix pre-creates the session-env dir" || fail "session-env dir missing"
assert_eq "projects"$'\n'"session-env" "$(cd "$FIXTURE_HOME/.claude" && find . -mindepth 1 -maxdepth 1 | sed 's|^\./||' | LC_ALL=C sort)" "prefix creates nothing else under the fixture home's .claude folder"

# A main-checkout cwd renders exactly the five base roots: no worktree git dir.
# (The checkout root itself is refused as a cwd because its transcript dir
# contains the repo's memory dir, so the case uses a directory inside it.)
mkdir -p "$REPO/sub"
MSLUG=$(printf '%s' "$REPO/sub" | sed 's/[^A-Za-z0-9]/-/g')
MROOTS="[\"$REPO/sub\",\"$REPO/.git\",\"$FIXTURE_HOME/.claude/projects/$MSLUG\",\"$FIXTURE_HOME/.claude/session-env/$UUID\",\"$TMP/scratch\"]"
printf '%s\0' codex sandbox -c 'sandbox_mode="workspace-write"' -c 'sandbox_workspace_write.network_access=true' \
  -c "sandbox_workspace_write.writable_roots=$MROOTS" -- >"$TMP/expected-main.prefix"
(HOME="$TMP/home" PATH="$PATH_CODEX"; sandbox_envelope_prefix "$REPO/sub" "$UUID" "$SCRATCH") >"$TMP/actual-main.prefix" 2>/dev/null
if cmp -s "$TMP/expected-main.prefix" "$TMP/actual-main.prefix"; then pass "main-checkout cwd renders exactly the five base roots"; else fail "main-checkout cwd roots differ"; fi

# An inherited GIT_DIR naming another linked worktree's git dir changes
# neither the main-style cwd (still five roots) nor the linked cwd (its own git
# dir, never the other one).
git -C "$TMP/repo" worktree add -q -b wt-other "$TMP/wt-other"
OTHER_GITDIR="$REPO/.git/worktrees/wt-other"
env_roots() { # env_roots <cwd>: the rendered roots with GIT_DIR pointing at the other worktree
  (HOME="$TMP/home" PATH="$PATH_CODEX" GIT_DIR="$OTHER_GITDIR" GIT_WORK_TREE="$TMP/wt-other"; export GIT_DIR GIT_WORK_TREE
   sandbox_envelope_prefix "$1" "$UUID" "$SCRATCH") 2>/dev/null | tr '\0' '\n' | grep '^sandbox_workspace_write.writable_roots='
}
case "$(env_roots "$REPO/sub")" in
  *wt-other*) fail "inherited GIT_DIR leaks another worktree's git dir into a main-style cwd" ;;
  *) pass "inherited GIT_DIR leaks nothing into a main-style cwd" ;;
esac
assert_eq "$(tr '\0' '\n' <"$TMP/expected-main.prefix" | grep '^sandbox_workspace_write.writable_roots=')" "$(env_roots "$REPO/sub")" "inherited GIT_DIR: main-style cwd renders exactly five roots"
env_linked=$(env_roots "$WT")
case "$env_linked" in
  *"\"$WT_GITDIR\""*) pass "inherited GIT_DIR: linked cwd renders its own git dir" ;;
  *) fail "inherited GIT_DIR: linked cwd lost its own git dir ($env_linked)" ;;
esac
case "$env_linked" in
  *wt-other*) fail "inherited GIT_DIR: linked cwd also renders the other worktree's git dir" ;;
  *) pass "inherited GIT_DIR: linked cwd never renders the other worktree's git dir" ;;
esac

# A git dir whose back-pointer names a different checkout is not this cwd's.
cp "$WT_GITDIR/gitdir" "$TMP/gitdir.bak"
printf '%s\n' "$TMP/wt-other/.git" >"$WT_GITDIR/gitdir"
roots_bad=$( (HOME="$TMP/home" PATH="$PATH_CODEX"; sandbox_envelope_prefix "$WT" "$UUID" "$SCRATCH") 2>/dev/null | tr '\0' '\n' | grep '^sandbox_workspace_write.writable_roots=')
case "$roots_bad" in
  *"\"$WT_GITDIR\""*) fail "a git dir whose back-pointer is another checkout is still granted" ;;
  *) pass "a git dir whose back-pointer is another checkout is not granted" ;;
esac
cp "$TMP/gitdir.bak" "$WT_GITDIR/gitdir"

# A relative back-pointer (git can record the worktree path relative to the git
# dir) resolves against that git dir, whatever directory the caller is in.
git -C "$TMP/repo" worktree add -q -b wt-rel "$TMP/wt-rel"
REL_WT=$(cd "$TMP/wt-rel" && pwd -P)
REL_GITDIR="$REPO/.git/worktrees/wt-rel"
printf '%s\n' "../../../../wt-rel/.git" >"$REL_GITDIR/gitdir"
roots_rel=$( (cd / && HOME="$TMP/home" PATH="$PATH_CODEX"; sandbox_envelope_prefix "$REL_WT" "$UUID" "$SCRATCH") 2>/dev/null | tr '\0' '\n' | grep '^sandbox_workspace_write.writable_roots=')
case "$roots_rel" in
  *"\"$REL_GITDIR\""*) pass "a relative back-pointer still renders the worktree's own git dir" ;;
  *) fail "a relative back-pointer dropped the worktree's own git dir ($roots_rel)" ;;
esac
printf '%s\n' "../../../../wt-other/.git" >"$REL_GITDIR/gitdir"
roots_rel_bad=$( (cd / && HOME="$TMP/home" PATH="$PATH_CODEX"; sandbox_envelope_prefix "$REL_WT" "$UUID" "$SCRATCH") 2>/dev/null | tr '\0' '\n' | grep '^sandbox_workspace_write.writable_roots=')
case "$roots_rel_bad" in
  *"\"$REL_GITDIR\""*) fail "a relative back-pointer to another checkout is still granted" ;;
  *) pass "a relative back-pointer to another checkout is not granted" ;;
esac

# An inherited GIT_DIR naming a different repository changes neither the git
# common dir nor the repo root the trust check reads.
git init -q "$TMP/foreign"
FOREIGN=$(cd "$TMP/foreign" && pwd -P)
foreign_roots=$( (HOME="$TMP/home" PATH="$PATH_CODEX" GIT_DIR="$FOREIGN/.git"; export GIT_DIR
  sandbox_envelope_prefix "$WT" "$UUID" "$SCRATCH") 2>"$TMP/foreign.err" | tr '\0' '\n' | grep '^sandbox_workspace_write.writable_roots=')
assert_eq "$(tr '\0' '\n' <"$TMP/expected.prefix" | grep '^sandbox_workspace_write.writable_roots=')" "$foreign_roots" "inherited GIT_DIR naming another repo: the roots are still this worktree's own"
trust_foreign=$( (HOME="$TMP/home" PATH="$PATH_CODEX" GIT_DIR="$FOREIGN/.git"; export GIT_DIR
  sandbox_envelope_trust "$WT"; printf '%s' "$sandbox_common") 2>/dev/null)
assert_eq "$REPO/.git" "$trust_foreign" "inherited GIT_DIR naming another repo: trust reads the cwd repo's common dir"

# An inherited GIT_COMMON_DIR naming another repository is ignored too: the
# trust check still reads the cwd repo's own common dir.
common_roots=$( (HOME="$TMP/home" PATH="$PATH_CODEX" GIT_COMMON_DIR="$FOREIGN/.git"; export GIT_COMMON_DIR
  sandbox_envelope_prefix "$WT" "$UUID" "$SCRATCH") 2>"$TMP/common.err" | tr '\0' '\n' | grep '^sandbox_workspace_write.writable_roots=')
assert_eq "$(tr '\0' '\n' <"$TMP/expected.prefix" | grep '^sandbox_workspace_write.writable_roots=')" "$common_roots" "inherited GIT_COMMON_DIR naming another repo: the roots are still this worktree's own"
trust_common=$( (HOME="$TMP/home" PATH="$PATH_CODEX" GIT_COMMON_DIR="$FOREIGN/.git"; export GIT_COMMON_DIR
  sandbox_envelope_trust "$WT"; printf '%s' "$sandbox_common") 2>/dev/null)
assert_eq "$REPO/.git" "$trust_common" "inherited GIT_COMMON_DIR naming another repo: trust reads the cwd repo's common dir"

# Repos whose git common dir is not named .git (a separate git dir, a bare
# repo) find their repo root through `git worktree list` and `rev-parse
# --show-toplevel`. An inherited GIT_DIR naming another repository must not
# change what either call reports: each shape renders the same roots with and
# without it. The cwd is a subdirectory of the checkout (a cwd equal to the
# repo root is refused by design).
G() { git -c user.name=t -c user.email=t@example.invalid "$@"; }
git init -q --separate-git-dir "$TMP/sep.git" "$TMP/sepwt"
G -C "$TMP/sepwt" commit -q --allow-empty -m init
G -C "$TMP/sepwt" worktree add -q -b sep-linked "$TMP/sepwt-l"
git init -q --bare "$TMP/bare.git"
bare_tree=$(G --git-dir="$TMP/bare.git" hash-object -t tree -w /dev/null)
bare_commit=$(G --git-dir="$TMP/bare.git" commit-tree -m init "$bare_tree")
G --git-dir="$TMP/bare.git" update-ref refs/heads/main "$bare_commit"
G --git-dir="$TMP/bare.git" worktree add -q -b bare-linked "$TMP/bare-wt" main
mkdir -p "$TMP/sepwt/sub" "$TMP/sepwt-l/sub" "$TMP/bare-wt/sub" "$TMP/home-shapes"
python3 -c '
import json, os, sys
t = sys.argv[1]
projects = {os.path.realpath(os.path.join(t, p)): {"hasTrustDialogAccepted": True} for p in ("sepwt", "sepwt-l", "bare-wt")}
with open(os.path.join(t, "home-shapes", ".claude.json"), "w", encoding="utf-8") as fh:
    json.dump({"projects": projects}, fh)
' "$TMP"
shape_roots() { # shape_roots <cwd> [VAR=value...]: the rendered roots line, or the refusal name
  local cwd="$1" out
  shift
  out=$( (env ${1+"$@"} HOME="$TMP/home-shapes" PATH="$PATH_CODEX" bash -c 'source "$1"; sandbox_envelope_prefix "$2" "$3" "$4"' _ "$LIB" "$cwd" "$UUID" "$SCRATCH") 2>&1 | tr '\0' '\n' | grep -E '^sandbox_workspace_write.writable_roots=|^launch_seat')
  printf '%s' "$out"
}
for shape in "separate-git-dir checkout:$TMP/sepwt/sub" "linked worktree of a separate-git-dir repo:$TMP/sepwt-l/sub" "linked worktree of a bare repo:$TMP/bare-wt/sub"; do
  label="${shape%%:*}"
  shape_cwd=$(cd "${shape#*:}" && pwd -P)
  plain=$(shape_roots "$shape_cwd")
  case "$plain" in
    sandbox_workspace_write.writable_roots=*"\"$shape_cwd\""*) pass "$label: renders its own roots with no inherited GIT_DIR" ;;
    *) fail "$label: expected roots with no inherited GIT_DIR, got [$plain]" ;;
  esac
  assert_eq "$plain" "$(shape_roots "$shape_cwd" GIT_DIR="$FOREIGN/.git")" "$label: an inherited GIT_DIR naming another repo changes nothing"
done

# A not-yet-created linked worktree (dry-run preview) renders the git dir git
# will give it, and a taken name gets git's numeric suffix.
NEW_WT="$TMP/new-wt"
absent_roots() { (HOME="$TMP/home" PATH="$PATH_CODEX"
   sandbox_envelope_trust "$REPO"
   sandbox_envelope_roots "$NEW_WT" "$UUID" "$SCRATCH"
   printf '%s\n' "${sandbox_roots[@]}" | sed -n '$p'); }
assert_eq "$REPO/.git/worktrees/new-wt" "$(absent_roots)" "absent destination renders the git dir the creation will give it"
assert_eq "$REPO/.git/worktrees/new-wt" "$(NEW_WT="$TMP/new-wt/" absent_roots)" "slash-terminated absent destination previews the same root as the slash-free one"
slash_gitdir() { (HOME="$TMP/home" PATH="$PATH_CODEX"; sandbox_envelope_trust "$REPO"; sandbox_envelope_cwd_gitdir "$1"; printf '%s' "$sandbox_cwd_gitdir"); }
assert_eq "$REPO/.git/worktrees/new-wt" "$(slash_gitdir "$TMP/new-wt/")" "helper: a slash-terminated absent destination yields the same git dir root"
assert_eq "$REPO/.git/worktrees/new-wt" "$(slash_gitdir "$TMP/new-wt//")" "helper: a destination with several trailing slashes yields the same git dir root"
mkdir -p "$REPO/.git/worktrees/new-wt"
assert_eq "$REPO/.git/worktrees/new-wt1" "$(absent_roots)" "absent destination with a taken name renders git's numeric suffix"

# A dangling symlink at the name git would use is taken: the preview steps past it.
ln -s "$TMP/nowhere" "$REPO/.git/worktrees/new-wt1"
assert_eq "$REPO/.git/worktrees/new-wt2" "$(absent_roots)" "absent destination steps past a dangling symlink at the next name"

# The linked worktree's git dir is never wider than worktrees/<name>.
case "$(tr '\0' '\n' <"$TMP/actual.prefix")" in
  *"\"$REPO/.git/worktrees\""*|*"\"$REPO/.git/worktrees/\""*) fail "no bare worktrees dir root" ;;
  *) pass "no bare worktrees dir root" ;;
esac

# Render reads only what the compute step set: compute under one HOME, then
# render under another, and the bytes still carry the first HOME's roots.
mkdir -p "$TMP/home-other"
render_rc=0
(
  HOME="$TMP/home" PATH="$PATH_CODEX"
  sandbox_envelope_trust "$WT"
  sandbox_envelope_roots "$WT" "$UUID" "$SCRATCH"
  HOME="$TMP/home-other"
  sandbox_envelope_render
) >"$TMP/render.prefix" 2>"$TMP/render.err" || render_rc=$?
assert_eq 0 "$render_rc" "render after compute succeeds"
if cmp -s "$TMP/expected.prefix" "$TMP/render.prefix"; then pass "render emits the computed roots, recomputing nothing"; else fail "render bytes differ from the computed roots"; fi
[ ! -e "$TMP/home-other/.claude" ] && pass "render creates nothing" || fail "render created dirs"

# Each refusal keeps its name; the prefix call never exits the caller.
expect_refusal() {
  local label="$1" name="$2" home="$3" path="$4" cwd="$5" session="$6" scratch="$7" rc=0 err
  err=$( (HOME="$home" PATH="$path"; sandbox_envelope_prefix "$cwd" "$session" "$scratch") 2>&1 >/dev/null) || rc=$?
  assert_eq 2 "$rc" "$label exits 2"
  assert_eq "$name" "$err" "$label names $name"
}
expect_refusal "untrusted repo" launch_seat_sandbox_untrusted_repo "$TMP/home-untrusted" "$PATH_CODEX" "$WT" "$UUID" "$SCRATCH"
expect_refusal "not a git repo" launch_seat_sandbox_untrusted_repo "$TMP/home" "$PATH_CODEX" "$TMP" "$UUID" "$SCRATCH"
expect_refusal "scratch inside the home .claude folder" launch_seat_sandbox_forbidden_root "$TMP/home" "$PATH_CODEX" "$WT" "$UUID" "$FIXTURE_HOME/.claude/cache"
expect_refusal "malformed session id" launch_seat_argument_invalid "$TMP/home" "$PATH_CODEX" "$WT" "not-a-uuid" "$SCRATCH"
expect_refusal "root with whitespace" launch_seat_process_pattern_unrepresentable "$TMP/home" "$PATH_CODEX" "$TMP/wt with space" "$UUID" "$SCRATCH"
mkdir -p "$TMP/home-nocodex"
cp "$FIXTURE_HOME/.claude.json" "$TMP/home-nocodex/.claude.json"
expect_refusal "codex missing" launch_seat_sandbox_codex_missing "$TMP/home-nocodex" "$PATH_NO_CODEX" "$WT" "$UUID" "$SCRATCH"
[ ! -e "$TMP/home-nocodex/.claude" ] && pass "codex-missing refusal creates no dirs" || fail "codex-missing refusal created dirs"

# A failed pre-create is one named refusal: no prefix on stdout, nonzero
# return. A regular file stands in for the home .claude folder so mkdir -p fails (ENOTDIR)
# even for a user who can write anywhere.
mkdir -p "$TMP/home-blocked"
cp "$FIXTURE_HOME/.claude.json" "$TMP/home-blocked/.claude.json"
printf 'not a directory\n' >"$TMP/home-blocked/.claude"
blocked_rc=0
(HOME="$TMP/home-blocked" PATH="$PATH_CODEX"; sandbox_envelope_prefix "$WT" "$UUID" "$SCRATCH") >"$TMP/blocked.out" 2>"$TMP/blocked.err" || blocked_rc=$?
[ "$blocked_rc" -ne 0 ] && pass "precreate failure returns nonzero" || fail "precreate failure returned success"
assert_eq 0 "$(wc -c <"$TMP/blocked.out" | tr -d ' ')" "precreate failure prints no prefix on stdout"
assert_eq 1 "$(grep -c '^sandbox_envelope_precreate_failed: ' "$TMP/blocked.err")" "precreate failure prints one named refusal"
assert_eq 1 "$(wc -l <"$TMP/blocked.err" | tr -d ' ')" "precreate failure prints nothing else on stderr"

# Trust walks up from the repo root to the nearest ancestor with an entry and
# stops before $HOME and "/". Each case gets a fixture HOME holding a
# .claude.json; repos live under it (in its code folder) or outside it.
TH="$TMP/trust-home"
mkdir -p "$TH/code" "$TMP/elsewhere"
for r in "$TH/code/demo-app" "$TH/code/a/b/deep" "$TMP/elsewhere/proj"; do
  mkdir -p "$r"
  git init -q "$r"
done
TH=$(cd "$TH" && pwd -P)
ln -s "$TMP/elsewhere/proj" "$TH/code/link-out"
ln -s "$TH/code/demo-app" "$TMP/link-in"
trust_json() { # trust_json <path:true|false>...
  python3 -c 'import json,sys; print(json.dumps({"projects": {a.rsplit(":",1)[0]: {"hasTrustDialogAccepted": a.rsplit(":",1)[1] == "true"} for a in sys.argv[1:]}}))' "$@" >"$TH/.claude.json"
}
trust_rc() { # trust_rc <repo>: prints the refusal name or ACCEPT
  ( HOME="$TH" PATH="$PATH_CODEX"; refuse() { printf 'REFUSE:%s' "$1"; exit 7; }; sandbox_envelope_trust "$1" && printf ACCEPT )
}
trust_json "$TH/code:true"
assert_eq ACCEPT "$(trust_rc "$TH/code/demo-app")" "parent code folder trusted: code/demo-app accepted"
assert_eq ACCEPT "$(trust_rc "$TH/code/a/b/deep")" "parent code folder trusted: a deeper repo is accepted"
assert_eq REFUSE:launch_seat_sandbox_untrusted_repo "$(trust_rc "$TMP/elsewhere/proj")" "parent code folder trusted: an untrusted path outside it is refused"
assert_eq REFUSE:launch_seat_sandbox_untrusted_repo "$(trust_rc "$TH/code/link-out")" "parent code folder trusted: a symlink under it to an outside repo is refused"
trust_json "$TH:true"
assert_eq REFUSE:launch_seat_sandbox_untrusted_repo "$(trust_rc "$TH/code/demo-app")" "\$HOME trusted alone: refused"
trust_json "/:true"
assert_eq REFUSE:launch_seat_sandbox_untrusted_repo "$(trust_rc "$TH/code/demo-app")" "/ trusted alone: a repo under HOME is refused"
assert_eq REFUSE:launch_seat_sandbox_untrusted_repo "$(trust_rc "$TMP/elsewhere/proj")" "/ trusted alone: a repo outside HOME is refused"
trust_json "$TH/code:true" "$TH/code/demo-app:false"
assert_eq REFUSE:launch_seat_sandbox_untrusted_repo "$(trust_rc "$TH/code/demo-app")" "false entry nearer the repo refuses under a trusted parent"
trust_json "$TH/code:false" "$TH/code/demo-app:true"
assert_eq ACCEPT "$(trust_rc "$TH/code/demo-app")" "exact root trusted wins over a false parent"
trust_json "$TH/code/demo-app:true"
assert_eq ACCEPT "$(trust_rc "$TH/code/demo-app")" "exact-root entry alone: accepted"
assert_eq REFUSE:launch_seat_sandbox_untrusted_repo "$(trust_rc "$TH/code/a/b/deep")" "exact-root entry for a sibling does not cover another repo"
trust_json "$TH/code:true"
assert_eq ACCEPT "$(trust_rc "$TMP/link-in")" "a symlink from outside HOME to a repo under a trusted parent is accepted"

# The helper itself resolves symlinks before walking, whatever path it is given.
helper_rc() { ( HOME="$TH"; repo_root_trusted "$1" ) && printf ACCEPT || printf REFUSE; }
assert_eq REFUSE "$(helper_rc "$TH/code/link-out")" "helper: a symlink under a trusted parent to an untrusted outside path is refused"
assert_eq ACCEPT "$(helper_rc "$TMP/link-in")" "helper: a symlink from outside to a repo under a trusted parent is accepted"

# HOME reached through a symlink: the stop is the resolved home, so a $HOME-only
# entry (resolved path) still refuses a repo under it.
ln -s "$TH" "$TMP/home-link"
trust_json "$TH:true"
sym_rc=$( HOME="$TMP/home-link" PATH="$PATH_CODEX"; refuse() { printf 'REFUSE:%s' "$1"; exit 7; }; sandbox_envelope_trust "$TMP/home-link/code/demo-app" && printf ACCEPT )
assert_eq REFUSE:launch_seat_sandbox_untrusted_repo "$sym_rc" "symlinked HOME with a resolved \$HOME-only entry: code/demo-app under it is refused"

if [ "$FAILURES" -ne 0 ]; then
  printf 'RESULT: %s TESTS FAILED\n' "$FAILURES"
  exit 1
fi
printf 'ALL TESTS PASSED\n'
