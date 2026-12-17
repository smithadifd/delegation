#!/usr/bin/env bash
# launch/v1: NUL records in facade schema order, lists as canonical decimal
# count then items, nullable text as an empty record, final end plus EOF.
# Counts are bounded by Bash's signed arithmetic; malformed/truncated output
# never publishes arrays. The producer's exit status is not the success proof.

lane_launch_read() {
  LANE_LAUNCH_WRAPPER=() LANE_LAUNCH_AGENT=() LANE_LAUNCH_REQUIRES=()
  LANE_LAUNCH_CONFIG_TEXT= LANE_LAUNCH_HOOK_PATH= LANE_LAUNCH_MODEL= LANE_LAUNCH_THINKING=
  LANE_LAUNCH_POOL= LANE_LAUNCH_POOL_CAP= LANE_LAUNCH_LABEL=
  LANE_LAUNCH_HARNESS= LANE_LAUNCH_RETRY_MATCH=
  local header field count item i end extra
  local config_text hook_path model thinking pool pool_cap label harness retry_match
  local -a wrapper=() agent=() requires=()
  if ! IFS= read -r -d '' header || [ "$header" != launch/v1 ]; then
    printf '%s\n' 'lane_engine_response_invalid: launch header' >&2
    return 2
  fi
  for field in wrapper agent config_text hook_path model requires thinking pool pool_cap label harness retry_match; do
    case "$field" in
      wrapper|agent|requires)
        if ! IFS= read -r -d '' count || ! [[ "$count" =~ ^(0|[1-9][0-9]*)$ ]] ||
           [ "${#count}" -gt 10 ] || { [ "${#count}" -eq 10 ] && [[ "$count" > 2147483647 ]]; }; then
          printf '%s\n' 'lane_engine_response_invalid: launch list count' >&2
          return 2
        fi
        for ((i=0; i<count; i++)); do
          if ! IFS= read -r -d '' item; then
            printf '%s\n' 'lane_engine_response_invalid: truncated launch list' >&2
            return 2
          fi
          case "$field" in
            wrapper) wrapper+=("$item") ;;
            agent) agent+=("$item") ;;
            requires) requires+=("$item") ;;
          esac
        done
        ;;
      *)
        if ! IFS= read -r -d '' "$field"; then
          printf '%s\n' 'lane_engine_response_invalid: truncated launch field' >&2
          return 2
        fi
        ;;
    esac
  done
  if ! IFS= read -r -d '' end || [ "$end" != end ]; then
    printf '%s\n' 'lane_engine_response_invalid: launch end' >&2
    return 2
  fi
  if IFS= read -r -d '' extra || [ -n "$extra" ]; then
    printf '%s\n' 'lane_engine_response_invalid: trailing launch data' >&2
    return 2
  fi
  LANE_LAUNCH_WRAPPER=(${wrapper[@]+"${wrapper[@]}"})
  LANE_LAUNCH_AGENT=(${agent[@]+"${agent[@]}"})
  LANE_LAUNCH_REQUIRES=(${requires[@]+"${requires[@]}"})
  LANE_LAUNCH_CONFIG_TEXT="$config_text" LANE_LAUNCH_HOOK_PATH="$hook_path" LANE_LAUNCH_MODEL="$model"
  LANE_LAUNCH_THINKING="$thinking" LANE_LAUNCH_POOL="$pool" LANE_LAUNCH_POOL_CAP="$pool_cap"
  LANE_LAUNCH_LABEL="$label" LANE_LAUNCH_HARNESS="$harness" LANE_LAUNCH_RETRY_MATCH="$retry_match"
}

# Arguments are the facade's resolved path and the complete launch request JSON.
# A failed producer cannot emit end; a process substitution's status is irrelevant.
lane_launch_op() {
  lane_launch_read < <(python3 -I "$1" engine A launch --request-json "$2" --nul)
}
