# Sourcing this file defines only the two public guard functions. Each
# non-Claude question is one facade process: `guard family` and `guard drivable`.
model_identity_family() {
  local model="${1-}" script_dir
  if [[ "$model" =~ ^claude-[a-z0-9][a-z0-9.-]*(\[1m\])?$ ]]; then
    printf '%s\n' anthropic
    return 0
  fi
  script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd) || return 2
  python3 -I "$script_dir/lane_engine_identity.py" guard family "$model"
}

# Exit 0 drivable, 1 not drivable or refused by model policy, 2 any other refusal.
model_selector_drivable() {
  local model="${1-}" script_dir
  if [[ "$model" =~ ^claude-[a-z0-9][a-z0-9.-]*(\[1m\])?$ ]]; then
    return 0
  fi
  script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd) || return 2
  python3 -I "$script_dir/lane_engine_identity.py" guard drivable "$model"
}
