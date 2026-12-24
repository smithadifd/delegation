# Sourced library: the inner-Codex half of the sandbox write envelope.
#
# Nothing runs on source: this file only defines the three
# sandbox_envelope_inner_codex_* functions. It sets no shell options.
# A launcher sources it after scripts/lib/sandbox-envelope.sh.
#
# Inner Codex also gets a private CODEX_HOME, its executable path, and a shim
# on PATH.

# Prepare credentials and a codex shim for commands started by Claude inside
# the outer envelope. The caller keeps this directory until its EXIT handler.
# CODEX_AUTH_SOURCE is an offline-test seam; production uses the normal file.
sandbox_envelope_inner_codex_setup() {
  local scratch="$1" source="${CODEX_AUTH_SOURCE:-$HOME/.codex/auth.json}" real_codex
  local private_dir
  real_codex=$(command -v codex) || return 2
  private_dir=$(umask 077; mktemp -d "$scratch/codex-home.XXXXXX") || return 2
  if ! mkdir -p "$private_dir/bin"; then
    rm -r "$private_dir" 2>/dev/null || true
    return 2
  fi
  # A Claude launch can finish without calling Codex. Keep its sandboxed
  # child runnable when credentials are unavailable; the shim refuses Codex
  # at the point of use instead of blocking the whole launch.
  if [ -f "$source" ] && [ ! -L "$source" ]; then
    if ! cp "$source" "$private_dir/auth.json" ||
        ! chmod 600 "$private_dir/auth.json"; then
      rm -f "$private_dir/auth.json" 2>/dev/null || true
    fi
  fi
  if ! cat >"$private_dir/bin/codex" <<'INNER_CODEX'
#!/usr/bin/env bash
if [[ ! -f "$CODEX_HOME/auth.json" ]]; then
  printf '%s\n' inner_codex_auth_unavailable >&2
  exit 2
fi
original=("$@")
subcommand=""
pending_value=0
for arg in "$@"; do
  if (( pending_value )); then pending_value=0; continue; fi
  case "$arg" in
    -s|--sandbox|-m|--model|-c|--config|-C|--cd|-p|--profile|--add-dir|-a|--ask-for-approval|--enable|--disable|--remote|--remote-auth-token-env|-i|--image|--local-provider)
      pending_value=1 ;;
    -s?*|-m?*|-c?*|-C?*|-p?*|-a?*|-i?*|--sandbox=*|--model=*|--config=*|--cd=*|--profile=*|--add-dir=*|--ask-for-approval=*|--enable=*|--disable=*|--remote=*|--remote-auth-token-env=*|--image=*|--local-provider=*) ;;
    --strict-config|--oss|--approve-for-me|--dangerously-bypass-approvals-and-sandbox|--dangerously-bypass-hook-trust|--worktree|--search|--no-alt-screen|-h|--help|-V|--version) ;;
    --) break ;;
    -*) exec "$SANDBOX_INNER_CODEX_BIN" "${original[@]}" ;;
    *) subcommand="$arg"; break ;;
  esac
done
if [[ "$subcommand" != exec ]]; then
  exec "$SANDBOX_INNER_CODEX_BIN" "${original[@]}"
fi
rewritten=()
seen_exec=0
while (( $# )); do
  case "$1" in
    --) rewritten+=("$@"); break ;;
    -s|--sandbox) shift; (( $# )) && shift; continue ;;
    -s?*|--sandbox=*) shift; continue ;;
    -m|--model|-c|--config|-C|--cd|-p|--profile|--add-dir|-a|--ask-for-approval|--enable|--disable|--remote|--remote-auth-token-env|-i|--image|--local-provider)
      rewritten+=("$1")
      shift
      if (( $# )); then rewritten+=("$1"); shift; fi
      ;;
    exec)
      if (( seen_exec )); then
        rewritten+=(exec)
      else
        rewritten+=(exec -s danger-full-access)
        seen_exec=1
      fi
      shift
      ;;
    *) rewritten+=("$1"); shift ;;
  esac
done
if (( seen_exec )); then
  exec "$SANDBOX_INNER_CODEX_BIN" "${rewritten[@]}"
fi
exec "$SANDBOX_INNER_CODEX_BIN" "${original[@]}"
INNER_CODEX
  then
    rm -r "$private_dir" 2>/dev/null || true
    return 2
  fi
  if ! chmod 700 "$private_dir/bin/codex"; then
    rm -r "$private_dir" 2>/dev/null || true
    return 2
  fi
  sandbox_inner_codex_home="$private_dir"
  sandbox_inner_codex_bin="$real_codex"
}

sandbox_envelope_inner_codex_cleanup() {
  [ -z "${sandbox_inner_codex_home:-}" ] ||
    rm -r "$sandbox_inner_codex_home" 2>/dev/null || true
  sandbox_inner_codex_home=""
}

# Keep the outer codex process on its original PATH and home. These env
# assignments begin only after the outer sandbox prefix's `--` separator.
sandbox_envelope_inner_codex_argv() {
  sandbox_inner_codex_argv=(/usr/bin/env "CODEX_HOME=$sandbox_inner_codex_home"
    "SANDBOX_INNER_CODEX_BIN=$sandbox_inner_codex_bin"
    "PATH=$sandbox_inner_codex_home/bin:$PATH" "$@")
}
