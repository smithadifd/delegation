#!/usr/bin/env bash
# Shared dispatch preflight (the guard producer). Every policy question, and
# every non-Claude model question, is answered by the declared engine through
# the identity facade's `guard` subcommand; this file holds no policy, no pool
# list and no model name. With no engine declared a non-Claude question refuses
# lane_engine_unconfigured. An exact Claude id is answered locally and never
# reads a declaration.
# The first statement sources model-identity.sh from this file's own folder.
# When that file is missing this file defines nothing and returns 2, so a
# caller that sources it cannot reach a guard function by mistake.
builtin source "$(builtin cd -- "$(command dirname -- "${BASH_SOURCE[0]}")" && builtin pwd)/model-identity.sh" 2>/dev/null || {
  builtin printf '%s\n' 'model_selection: model-identity.sh is missing beside model-selection.sh' >&2
  return 2
}

# One Python process per guard question; stdout and the exit status pass through.
_model_selection_guard() {
  local script_dir
  script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd) || return 2
  python3 -I "$script_dir/lane_engine_identity.py" guard "$@"
}

# The retired rule only, read through the declared engine. Never asks the
# engine about a model.
retired_pool_check() {
  _model_selection_guard retired-check "${1-}"
}

# The retired rule, then the forbidden rule, then the engine's own selector
# answer. A successful answer passes whether or not the selector is drivable.
model_selection_check() {
  local model="${1-}"
  if [[ "$model" =~ ^claude-[a-z0-9][a-z0-9.-]*(\[1m\])?$ ]]; then
    return 0
  fi
  _model_selection_guard selection-check "$model"
}

# lane-launch.sh calls this by name after model_selection_check; the only route
# it still refuses is a retired pool's.
native_provider_route_check() {
  _model_selection_guard retired-check "${1-}"
}

# The retired-pool rule document that pool_config.py reads: one JSON object.
model_retired_pool_policy() {
  _model_selection_guard retired-policy
}
