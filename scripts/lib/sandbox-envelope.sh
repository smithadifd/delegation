# Sourced library: the write envelope for a sandboxed claude launch.
#
# Nothing runs on source: this file only defines functions. It sets no shell
# options and reads no environment until a function is called.
#
# The envelope is `codex sandbox` in workspace-write mode with five base
# writable roots (the worktree, the git common dir, the per-cwd transcript
# dir, the per-session env dir and the scratch), plus a sixth when the cwd is
# a linked worktree (that worktree's own git dir), and two child env vars.
# The envelope never names $HOME/.claude as a whole, $HOME/.claude.json or the
# project memory dir.
#
# A launch that works on other repos than the cwd repo names them, and each
# one adds three roots: its repo root, its git common dir, and one lane
# worktree root, <scratch>/lanes. Every extra repo passes the same trust
# check as the cwd repo and its roots the same forbidden-root check. With no
# extra repos the roots are exactly the base roots above (five, or six for a
# linked worktree).
#
# Pieces, in the order a launcher needs them:
#   sandbox_envelope_trust <cwd> [<worktree-spec>]
#       repo root and git common dir; refuses an untrusted repo
#   sandbox_envelope_extra_repos <repo-path>...
#       optional, after trust and before roots: the same trust check for each
#       extra repo, then its root and git common dir join the writable roots
#   sandbox_envelope_roots <cwd> <session-id> <scratch>
#       slug and env dirs, the five roots, the forbidden-root check, the
#       roots TOML and the two env vars
#   sandbox_envelope_check_roots
#       refuses a root that cannot be rendered into the roots array
#   sandbox_envelope_precreate
#       requires codex on PATH, then creates the transcript and env dirs;
#       a dir that cannot be created prints
#       `sandbox_envelope_precreate_failed: <dir>` on stderr and returns 2
#   sandbox_envelope_codex_prefix <roots-toml>
#       sets the array sandbox_codex_prefix (the `codex sandbox ... --` argv)
#   sandbox_envelope_render
#       prints the prefix argv NUL-separated on stdout, from the roots TOML
#       the compute step already set; it recomputes nothing
# The roots are computed once per launch. A launcher runs trust and roots
# (the compute step), check_roots and precreate (validate and pre-create) at
# the points it chooses, then render. A bare caller uses the composition:
#   sandbox_envelope_prefix <cwd> <session-id> <scratch> [<extra-repo-path>...]
#       compute + validate + pre-create + render in one subshell (a refusal
#       never exits the caller; check the return status), pre-creating the
#       two dirs and printing the prefix argv NUL-separated on stdout
#
# Globals set by the pieces: sandbox_repo_src sandbox_common sandbox_repo_root
# sandbox_cwd sandbox_scratch sandbox_session_id sandbox_slug_dir
# sandbox_env_dir sandbox_extra_roots (array) sandbox_extra_memories (array)
# sandbox_roots (array) sandbox_roots_toml sandbox_env (array)
# sandbox_codex_prefix (array).

# A launcher defines its own refuse before calling anything here; a bare
# caller gets the same behavior: print the name on stderr, exit 2.
if ! declare -F refuse >/dev/null 2>&1; then
  refuse() {
    printf '%s\n' "$1" >&2
    exit 2
  }
fi

resolve_abs() {
  python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$1"
}

# True when the main repo root (the parent of the git common dir) is trusted
# in the claude state file under $HOME. The path is resolved (symlinks) and
# walked upward from the root: the nearest path that has a `projects` entry
# decides, and it is trusted only when that entry's hasTrustDialogAccepted is
# true, so a false entry nearer the repo refuses even under a trusted parent.
# The walk stops before $HOME and before "/": an entry for either never
# counts. A missing or unreadable file is "not trusted". Reads only that one
# boolean.
repo_root_trusted() {
  python3 -c '
import json, os, sys
try:
    with open(os.path.join(os.environ["HOME"], ".claude.json"), encoding="utf-8") as fh:
        projects = json.load(fh).get("projects", {})
    home = os.path.realpath(os.environ["HOME"])
    path = os.path.realpath(sys.argv[1])
    while path not in (home, os.sep, os.path.dirname(path)):
        if path in projects:
            sys.exit(0 if projects[path].get("hasTrustDialogAccepted") is True else 1)
        path = os.path.dirname(path)
    sys.exit(1)
except (OSError, ValueError, AttributeError):
    sys.exit(1)
' "$1"
}

# Refuse unless the main repo root is trusted, directly or through its nearest
# trusted ancestor below $HOME (a linked worktree inherits its main root's).
sandbox_envelope_trust() {
  local cwd="$1" worktree="${2-}"
  sandbox_repo_src="$cwd"
  [ -z "$worktree" ] || sandbox_repo_src="${worktree%%:*}"
  sandbox_common=$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_COMMON_DIR -u GIT_INDEX_FILE \
    git -C "$sandbox_repo_src" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) ||
    refuse "launch_seat_sandbox_untrusted_repo"
  sandbox_common=$(resolve_abs "$sandbox_common")
  # Main repo root: the common dir's parent when it is named .git; otherwise
  # (separate git dir, bare) the first worktree git lists, unless git listed
  # the metadata dir itself (a separate git dir does that), in which case the
  # common dir's core.worktree; otherwise the checkout's toplevel. A metadata
  # directory is never the repo root.
  case "${sandbox_common##*/}" in
    .git) sandbox_repo_root="${sandbox_common%/*}" ;;
    *)
      sandbox_repo_root=$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_COMMON_DIR -u GIT_INDEX_FILE \
        git -C "$sandbox_repo_src" worktree list --porcelain 2>/dev/null |
        sed -n 's/^worktree //p' | head -1) || sandbox_repo_root=""
      [ -z "$sandbox_repo_root" ] || sandbox_repo_root=$(resolve_abs "$sandbox_repo_root")
      if [ "$sandbox_repo_root" = "$sandbox_common" ]; then
        sandbox_repo_root=$(git --git-dir="$sandbox_common" config --get core.worktree 2>/dev/null) || sandbox_repo_root=""
        case "$sandbox_repo_root" in
          ''|/*) ;;
          *) sandbox_repo_root="$sandbox_common/$sandbox_repo_root" ;;
        esac
      fi
      [ -n "$sandbox_repo_root" ] ||
        sandbox_repo_root=$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_COMMON_DIR -u GIT_INDEX_FILE \
          git -C "$sandbox_repo_src" rev-parse --show-toplevel 2>/dev/null) ||
        refuse "launch_seat_sandbox_untrusted_repo"
      sandbox_repo_root=$(resolve_abs "$sandbox_repo_root")
      [ "$sandbox_repo_root" != "$sandbox_common" ] || refuse "launch_seat_sandbox_untrusted_repo"
      ;;
  esac
  repo_root_trusted "$sandbox_repo_root" || refuse "launch_seat_sandbox_untrusted_repo"
}

# Requires sandbox_envelope_trust to have run for the cwd repo. For each extra
# repo path: refuse unless the repo is trusted (the same check the cwd repo
# passes), then record its repo root and git common dir. A repo that is the
# cwd repo itself, or one already listed, adds nothing. The cwd repo's own
# globals are left exactly as they were.
sandbox_envelope_extra_repos() {
  local keep_src="$sandbox_repo_src" keep_common="$sandbox_common" keep_root="$sandbox_repo_root"
  local extra existing seen
  sandbox_extra_roots=()
  sandbox_extra_memories=()
  for extra in "$@"; do
    sandbox_envelope_trust "$extra"
    seen=0
    [ "$sandbox_repo_root" != "$keep_root" ] || seen=1
    for existing in ${sandbox_extra_roots[@]+"${sandbox_extra_roots[@]}"}; do
      [ "$existing" != "$sandbox_repo_root" ] || seen=1
    done
    if [ "$seen" -eq 0 ]; then
      sandbox_extra_roots+=("$sandbox_repo_root" "$sandbox_common")
      sandbox_extra_memories+=("$HOME/.claude/projects/$(printf '%s' "$sandbox_repo_root" | sed 's/[^A-Za-z0-9]/-/g')/memory")
    fi
  done
  sandbox_repo_src="$keep_src"
  sandbox_common="$keep_common"
  sandbox_repo_root="$keep_root"
}

# Sets sandbox_cwd_gitdir to the linked worktree's own git dir for <cwd>, or
# "" when <cwd> is not a linked worktree. Requires sandbox_common. Inherited
# GIT_* locators are ignored (they could name another worktree's git dir), and
# the git dir must belong to this cwd: its gitdir back-pointer resolves to the
# cwd checkout's .git (a relative back-pointer is relative to the git dir
# itself, not to the caller's directory). An absent <cwd> (a dry-run preview
# of a worktree the real launch creates first) gets the name git will give it:
# the basename, with a numeric suffix from 1 when that name is already taken
# (a dangling symlink at that name counts as taken).
sandbox_envelope_cwd_gitdir() {
  local cwd="$1" gd top back name n
  sandbox_cwd_gitdir=""
  if [ ! -e "$cwd" ]; then
    name="$cwd"
    while [ "${name%/}" != "$name" ]; do name="${name%/}"; done
    name="${name##*/}"
    [ -n "$name" ] || return 0
    gd="$sandbox_common/worktrees/$name"
    n=1
    while [ -e "$gd" ] || [ -L "$gd" ]; do
      gd="$sandbox_common/worktrees/$name$n"
      n=$((n + 1))
    done
    sandbox_cwd_gitdir="$gd"
    return 0
  fi
  gd=$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_COMMON_DIR -u GIT_INDEX_FILE \
    git -C "$cwd" rev-parse --path-format=absolute --git-dir 2>/dev/null) || return 0
  top=$(env -u GIT_DIR -u GIT_WORK_TREE -u GIT_COMMON_DIR -u GIT_INDEX_FILE \
    git -C "$cwd" rev-parse --show-toplevel 2>/dev/null) || return 0
  gd=$(resolve_abs "$gd")
  case "$gd" in "$sandbox_common/worktrees/"*) ;; *) return 0 ;; esac
  [ -f "$gd/gitdir" ] || return 0
  back=$(head -1 "$gd/gitdir")
  case "$back" in /*) ;; *) back="$gd/$back" ;; esac
  [ "$(resolve_abs "${back%/.git}")" = "$(resolve_abs "$top")" ] || return 0
  sandbox_cwd_gitdir="$gd"
}

# Requires sandbox_envelope_trust to have run (sandbox_common and
# sandbox_repo_root).
sandbox_envelope_roots() {
  local cwd="$1" session_id="$2" scratch="$3"
  local sandbox_slug sandbox_home sandbox_memory sandbox_root sandbox_root_abs sandbox_protected
  local sandbox_extra_protected
  sandbox_cwd=$(resolve_abs "$cwd")
  sandbox_scratch=$(resolve_abs "$scratch")
  sandbox_session_id="$session_id"
  [[ "$sandbox_session_id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
    refuse "launch_seat_argument_invalid"
  sandbox_slug=$(printf '%s' "$sandbox_cwd" | sed 's/[^A-Za-z0-9]/-/g')
  sandbox_slug_dir="$HOME/.claude/projects/$sandbox_slug"
  sandbox_env_dir="$HOME/.claude/session-env/$sandbox_session_id"
  # Five base roots: the worktree (workspace-write also grants the process cwd, but
  # naming it keeps the envelope explicit and the argv self-describing), the
  # git common dir, the per-cwd transcript dir, the per-session env dir, and
  # the scratch. Never $HOME/.claude as a whole, $HOME/.claude.json or the memory dir.
  sandbox_roots=("$sandbox_cwd" "$sandbox_common" "$sandbox_slug_dir" "$sandbox_env_dir" "$sandbox_scratch")
  # A linked-worktree cwd has a top-level .git pointer file. The sandbox
  # protects the resolved target of that pointer inside a writable root, so
  # the common dir root alone does not let git create index.lock there. Name
  # the worktree's own git dir (<common>/worktrees/<name>) as a sixth root;
  # nothing wider. A main-checkout cwd has no such dir and renders the five.
  local sandbox_cwd_gitdir
  sandbox_envelope_cwd_gitdir "$sandbox_cwd"
  if [ -n "$sandbox_cwd_gitdir" ]; then
    sandbox_roots+=("$sandbox_cwd_gitdir")
  fi
  # Extra target repos (see sandbox_envelope_extra_repos): each one's root and
  # common dir, then the lane worktree root under the scratch. They go through
  # the same forbidden-root check below as the base roots above.
  if [ -n "${sandbox_extra_roots[*]-}" ]; then
    sandbox_roots+=("${sandbox_extra_roots[@]}" "$sandbox_scratch/lanes")
  fi
  # No root may be, contain, or sit inside what the seat must never write:
  # $HOME/.claude, $HOME/.claude.json, or this project's memory dir. The slug
  # and session-env dirs are strict descendants of $HOME/.claude and stay allowed.
  sandbox_home=$(resolve_abs "$HOME")
  sandbox_memory=$(resolve_abs "$HOME/.claude/projects/$(printf '%s' "$sandbox_repo_root" | sed 's/[^A-Za-z0-9]/-/g')/memory")
  sandbox_extra_protected=()
  if [ -n "${sandbox_extra_memories[*]-}" ]; then
    for sandbox_root in "${sandbox_extra_memories[@]}"; do
      sandbox_extra_protected+=("$(resolve_abs "$sandbox_root")")
    done
  fi
  for sandbox_root in "${sandbox_roots[@]}"; do
    sandbox_root_abs=$(resolve_abs "$sandbox_root")
    for sandbox_protected in "$sandbox_home/.claude" "$sandbox_home/.claude.json" "$sandbox_memory" ${sandbox_extra_protected[@]+"${sandbox_extra_protected[@]}"}; do
      case "$sandbox_protected/" in "$sandbox_root_abs/"*) refuse "launch_seat_sandbox_forbidden_root" ;; esac
    done
    case "$sandbox_root_abs/" in "$sandbox_memory/"*) refuse "launch_seat_sandbox_forbidden_root" ;; esac
    for sandbox_protected in ${sandbox_extra_protected[@]+"${sandbox_extra_protected[@]}"}; do
      case "$sandbox_root_abs/" in "$sandbox_protected/"*) refuse "launch_seat_sandbox_forbidden_root" ;; esac
    done
    # A root strictly inside $HOME/.claude is refused unless it is exactly the
    # slug dir or the session-env dir (both already checked against the
    # memory dir above).
    case "$sandbox_root_abs/" in
      "$sandbox_home/.claude/"*)
        [ "$sandbox_root_abs" = "$(resolve_abs "$sandbox_slug_dir")" ] ||
          [ "$sandbox_root_abs" = "$(resolve_abs "$sandbox_env_dir")" ] ||
          refuse "launch_seat_sandbox_forbidden_root"
        ;;
    esac
  done
  sandbox_roots_toml=""
  for sandbox_root in "${sandbox_roots[@]}"; do
    sandbox_roots_toml="${sandbox_roots_toml:+${sandbox_roots_toml},}\"${sandbox_root}\""
  done
  sandbox_roots_toml="[${sandbox_roots_toml}]"
  sandbox_env=(CLAUDE_SEAT_UNATTENDED=1 "SEAT_SCRATCH=$sandbox_scratch")
}

# A root that carries whitespace, a quote, a backslash or a comma cannot be
# rendered into the writable_roots array or matched by a readiness pattern.
sandbox_envelope_check_roots() {
  local sandbox_root
  for sandbox_root in "${sandbox_roots[@]}"; do
    case "$sandbox_root" in
      *[[:space:]]*|*\"*|*\\*|*,*) refuse "launch_seat_process_pattern_unrepresentable" ;;
    esac
  done
}

# Created outside the sandbox: a Seatbelt root cannot cover a directory that
# does not exist yet, and a missing transcript dir loses the session silently.
sandbox_envelope_precreate() {
  command -v codex >/dev/null 2>&1 || refuse "launch_seat_sandbox_codex_missing"
  local sandbox_dir
  for sandbox_dir in "$sandbox_slug_dir" "$sandbox_env_dir"; do
    mkdir -p "$sandbox_dir" 2>/dev/null || {
      printf 'sandbox_envelope_precreate_failed: %s\n' "$sandbox_dir" >&2
      return 2
    }
  done
  # The lane worktree root exists before the sandbox starts, for the same
  # reason: a root that does not exist yet cannot be granted.
  if [ -n "${sandbox_extra_roots[*]-}" ]; then
    mkdir -p "$sandbox_scratch/lanes" 2>/dev/null || {
      printf 'sandbox_envelope_precreate_failed: %s\n' "$sandbox_scratch/lanes" >&2
      return 2
    }
  fi
}

# Key names are the ones the codex CLI reads for workspace-write.
sandbox_envelope_codex_prefix() {
  local roots_toml="$1"
  sandbox_codex_prefix=(codex sandbox
    -c 'sandbox_mode="workspace-write"'
    -c 'sandbox_workspace_write.network_access=true'
    -c "sandbox_workspace_write.writable_roots=${roots_toml}"
    --)
}

# Emits the prefix from values the compute step set; reads nothing else.
sandbox_envelope_render() {
  sandbox_envelope_codex_prefix "$sandbox_roots_toml"
  printf '%s\0' "${sandbox_codex_prefix[@]}"
}

sandbox_envelope_prefix() {
  local cwd="$1" session_id="$2" scratch="$3"
  shift 3
  (
    sandbox_envelope_trust "$cwd"
    sandbox_envelope_extra_repos "$@"
    sandbox_envelope_roots "$cwd" "$session_id" "$scratch"
    sandbox_envelope_check_roots
    sandbox_envelope_precreate || exit $?
    sandbox_envelope_render
  )
}
