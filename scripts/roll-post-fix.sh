#!/usr/bin/env bash
# scripts/roll-post-fix.sh — push a fix-forward, sync the PR body, launch a
# scoped no-tools delta review, write a re-check brief that points at the
# canonical form files.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLKIT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
ENGINE_FACADE="$SCRIPT_DIR/lane_engine_identity.py"
source "$SCRIPT_DIR/lib/lane-launch-op.sh"
GATE="${ROLL_GATE:-$SCRIPT_DIR/pool-gate.sh}"
RESULT_HELPER="$SCRIPT_DIR/lane_result.py"
SPAWN_LEDGER="$TOOLKIT_ROOT/scripts/lanes/spawn_ledger.py"
PR_BODY_EDIT="$TOOLKIT_ROOT/skills/orchestrate/pr_body_edit.py"
FORM_A="$TOOLKIT_ROOT/skills/orchestrate/references/second-harness-builder-form.md"
FORM_B="$TOOLKIT_ROOT/skills/orchestrate/references/codex-exec-form.md"
HOOK="${ROLL_HOOK:-}"
MODEL="${ROLL_MODEL-}"
model_supplied="${ROLL_MODEL:+yes}"
THINKING="${ROLL_THINKING:-}"

usage() {
  cat <<'EOF'
usage: roll-post-fix.sh [--dry-run] [--scratch DIR] [--repo OWNER/REPO] [--since SHA] [-h] <id> <round>

Push the fix-forward head, sync the PR body from <scratch>/<id>/pr-body.md, launch a scoped
no-tools delta review through the pool gate, normalize a successful terminal
stream into a lane-result/v1 envelope, and write the re-check brief. Raw
events remain beside the envelope as `.events.jsonl`. The brief points at the
canonical form files by absolute path; it does not re-type a launch argv.
A READY PR is returned to draft before the push (fail closed on failure);
re-run roll-land.sh <id> to READY-flip after the re-check converges.
Scratch dir: --scratch or ROLL_SCRATCH. Repo: --repo or ROLL_REPO.
--since SHA: delta start override (default: successful reviewed= head in grok-r<round-1>.meta; otherwise refuse).
--dry-run renders the real prompt, so it reads the worktree via git and exits
nonzero when git cannot read the requested delta.
EOF
}

shell_line() {
  local rendered="" arg quoted
  for arg in "$@"; do
    printf -v quoted '%q' "$arg"
    rendered="${rendered}${rendered:+ }${quoted}"
  done
  printf '%s\n' "$rendered"
}

dry_print() {
  printf 'DRY-RUN %s\n' "$(shell_line "$@")"
}

die() {
  echo "roll-post-fix: $1" >&2
  exit "${2:-1}"
}

delta_die() {
  if [ "$dry_run" -eq 1 ]; then
    die "dry-run reads the worktree via git and can fail: $1" 1
  fi
  die "$1" 1
}

scratch="${ROLL_SCRATCH:-}"
repo="${ROLL_REPO:-}"
since="${ROLL_SINCE:-}"
since_given=0
if [ "${ROLL_SINCE+x}" = x ]; then
  since_given=1
fi
dry_run=0
pos=()
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    --scratch)
      if [ $# -lt 2 ]; then
        echo "roll-post-fix: --scratch needs a value" >&2
        exit 2
      fi
      scratch="$2"
      shift 2
      ;;
    --repo)
      if [ $# -lt 2 ]; then
        echo "roll-post-fix: --repo needs a value" >&2
        exit 2
      fi
      repo="$2"
      shift 2
      ;;
    --since)
      if [ $# -lt 2 ]; then
        echo "roll-post-fix: --since needs a value" >&2
        exit 2
      fi
      since="$2"
      since_given=1
      shift 2
      ;;
    --)
      shift
      pos+=("$@")
      break
      ;;
    -*)
      echo "roll-post-fix: unrecognized argument: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      pos+=("$1")
      shift
      ;;
  esac
done

source "$SCRIPT_DIR/model-selection.sh"
[ -z "$model_supplied" ] || model_selection_check "$MODEL" || exit 2
check_thinking() {
  local normalized_model normalized_thinking
  normalized_model=$(printf '%s' "$MODEL" | tr '[:upper:]' '[:lower:]')
  normalized_thinking=$(printf '%s' "$THINKING" | tr '[:upper:]' '[:lower:]')
  if [ "$normalized_thinking" = "high" ]; then
    case "$normalized_model" in
      *grok*)
        echo "roll_post_fix_grok_high_no_tools" >&2
        exit 2
        ;;
    esac
  fi
}
# Explicit incompatible inputs still refuse before any Git read.
check_thinking

if [ -z "$scratch" ]; then
  echo "roll-post-fix: scratch required (--scratch or ROLL_SCRATCH)" >&2
  exit 2
fi
if [ -z "$repo" ]; then
  echo "roll-post-fix: repo required (--repo or ROLL_REPO)" >&2
  exit 2
fi
if [ "${#pos[@]}" -lt 2 ]; then
  usage >&2
  exit 2
fi

id="${pos[0]}"
round="${pos[1]}"
if [[ ! "$round" =~ ^[1-9][0-9]{0,8}$ ]]; then
  die "round must be an integer from 1 to 999999999" 2
fi
job_dir="$scratch/$id"
wt="$job_dir/worktree"
pr_file="$job_dir/pr-number.txt"
recheck="$job_dir/recheck-r$round.md"
body_copy="$job_dir/body-r$round.md"
pr_body="$job_dir/pr-body.md"
legacy_body=0
if [ ! -e "$pr_body" ] && [ -e "$wt/pr-body.md" ]; then
  pr_body="$wt/pr-body.md"
  legacy_body=1
  echo "warn: pr-body.md read from the worktree (legacy lane); write it to $job_dir/pr-body.md" >&2
fi
out="$job_dir/grok-r$round"
log="$job_dir/grok-r$round.pool.log"
result="$out.json"
raw="$out.events.jsonl"
substantive="$out.output.md"

resolve_delta() {
  local prev_round prev_meta meta_line meta_finished field
  local meta_exit meta_lane_exit meta_reviewed meta_dispatch
  local meta_repo meta_pr meta_round meta_head
  local meta_repo_count meta_pr_count meta_round_count meta_head_count
  local -a meta_fields

  head=$(git -C "$wt" rev-parse HEAD) || delta_die "rev-parse HEAD failed"
  prev=""
  if [ "$since_given" -eq 1 ]; then
    if [ -z "$since" ]; then
      delta_die "since_empty: --since must name a previous reviewed head"
    fi
    prev=$(git -C "$wt" rev-parse --verify "$since") || delta_die "rev-parse --since $since failed"
  else
    prev_round=$((round - 1))
    prev_meta="$job_dir/grok-r${prev_round}.meta"
    meta_dispatch=""
    meta_repo=""
    meta_pr=""
    meta_round=""
    meta_head=""
    meta_repo_count=0
    meta_pr_count=0
    meta_round_count=0
    meta_head_count=0
    meta_finished=""
    if [ "$round" -ge 2 ] && [ -f "$prev_meta" ]; then
      local -a all_dispatches=()
      local -a dispatch_section_finished=()
      local -a all_finished=()
      local current_disp=""
      local current_fin=""
      local line idx d h f fin_line

      while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
          finished=*)
            all_finished+=("$line")
            current_fin="$line"
            ;;
          pid=*)
            ;;
          ""|\#*)
            ;;
          id=*)
            if [ -n "$current_disp" ]; then
              all_dispatches+=("$current_disp")
              dispatch_section_finished+=("$current_fin")
              current_fin=""
            fi
            current_disp="$line"
            ;;
          *)
            ;;
        esac
      done < "$prev_meta"

      if [ -n "$current_disp" ]; then
        all_dispatches+=("$current_disp")
        dispatch_section_finished+=("$current_fin")
      fi

      local num_dispatches=${#all_dispatches[@]}
      local chosen_idx=-1

      if [ "$num_dispatches" -le 1 ]; then
        # Finding 4: a single dispatch line keeps main's behaviour exactly
        # (reading the first line of prev_meta for dispatch fields, and the
        # last finished line for completion).
        if IFS= read -r meta_dispatch < "$prev_meta" || [ -n "$meta_dispatch" ]; then
          read -r -a meta_fields <<< "$meta_dispatch"
          for field in "${meta_fields[@]}"; do
            case "$field" in
              repo=*) meta_repo="${field#repo=}"; meta_repo_count=$((meta_repo_count + 1)) ;;
              pr=*) meta_pr="${field#pr=}"; meta_pr_count=$((meta_pr_count + 1)) ;;
              round=*) meta_round="${field#round=}"; meta_round_count=$((meta_round_count + 1)) ;;
              head=*) meta_head="${field#head=}"; meta_head_count=$((meta_head_count + 1)) ;;
            esac
          done
        fi
        if [ "$meta_repo_count" -gt 1 ]; then
          delta_die "reviewed_base_mismatch: repo field appears more than once; pass --since <previous reviewed head>"
        fi
        if [ "$meta_pr_count" -gt 1 ]; then
          delta_die "reviewed_base_mismatch: pr field appears more than once; pass --since <previous reviewed head>"
        fi
        if [ "$meta_round_count" -gt 1 ]; then
          delta_die "reviewed_base_mismatch: round field appears more than once; pass --since <previous reviewed head>"
        fi
        if [ "$meta_head_count" -gt 1 ]; then
          delta_die "reviewed_base_mismatch: head field appears more than once; pass --since <previous reviewed head>"
        fi

        while IFS= read -r meta_line || [ -n "$meta_line" ]; do
          case "$meta_line" in
            finished=*) meta_finished="$meta_line" ;;
          esac
        done < "$prev_meta"
      else
        local -a disp_heads=()
        for ((idx=0; idx<num_dispatches; idx++)); do
          d="${all_dispatches[idx]}"
          h=""
          read -r -a meta_fields <<< "$d"
          for f in "${meta_fields[@]}"; do
            case "$f" in
              head=*) h="${f#head=}" ;;
            esac
          done
          disp_heads+=("$h")
        done

        local -a named_indices=()
        if [ -f "$pr_body" ]; then
          # (b) verbatim copy of one dispatch line selects THAT line by position
          for ((idx=0; idx<num_dispatches; idx++)); do
            d="${all_dispatches[idx]}"
            if grep -q -F "$d" "$pr_body"; then
              named_indices+=("$idx")
            fi
          done

          # (a) whole-token lowercase hex string of 8-40 chars bounded by non-hex
          # chars or line edges that is a prefix of exactly ONE dispatch line's head.
          # Minimum length 8 is chosen so ordinary decimal issue or PR numbers
          # (e.g. 7-digit numbers like "issue 1111111" / #1111111) cannot accidentally
          # name a dispatch line via a hex prefix match, while still supporting standard
          # 8-char git commit abbreviations and full 40-char SHAs.
          local -a hex_tokens=()
          while IFS= read -r tok || [ -n "$tok" ]; do
            [ -n "$tok" ] && hex_tokens+=("$tok")
          done < <(awk -F '[^0-9a-fA-F]+' '
            {
              for (i = 1; i <= NF; i++) {
                if (length($i) >= 8 && length($i) <= 40 && $i ~ /^[0-9a-f]+$/) {
                  print $i
                }
              }
            }' "$pr_body")

          for tok in "${hex_tokens[@]}"; do
            local match_count=0
            local match_idx=-1
            for ((idx=0; idx<num_dispatches; idx++)); do
              h="${disp_heads[idx]}"
              if [ -n "$h" ] && [ "${h#"$tok"}" != "$h" ]; then
                match_count=$((match_count + 1))
                match_idx="$idx"
              fi
            done
            if [ "$match_count" -eq 1 ]; then
              named_indices+=("$match_idx")
            fi
          done
        fi

        local -a unique_named=()
        for idx in "${named_indices[@]}"; do
          local already=0
          for u in "${unique_named[@]}"; do
            if [ "$u" -eq "$idx" ]; then
              already=1
              break
            fi
          done
          if [ "$already" -eq 0 ]; then
            unique_named+=("$idx")
          fi
        done

        if [ "${#unique_named[@]}" -gt 1 ]; then
          # Ambiguous naming: more than one distinct dispatch line named
          # (by token or verbatim quote) refuses, even if their heads agree.
          delta_die "reviewed_base_conflict: multiple conflicting dispatch lines in grok-r${prev_round}.meta; pass --since <previous reviewed head>"
        elif [ "${#unique_named[@]}" -eq 1 ]; then
          chosen_idx="${unique_named[0]}"
        else
          local first_head="${disp_heads[0]}"
          local all_agree=1
          for ((idx=1; idx<num_dispatches; idx++)); do
            if [ "${disp_heads[idx]}" != "$first_head" ]; then
              all_agree=0
              break
            fi
          done
          if [ "$all_agree" -eq 1 ]; then
            chosen_idx=$((num_dispatches - 1))
          else
            delta_die "reviewed_base_conflict: multiple conflicting dispatch lines in grok-r${prev_round}.meta; pass --since <previous reviewed head>"
          fi
        fi

        if [ "$chosen_idx" -ge 0 ]; then
          meta_dispatch="${all_dispatches[chosen_idx]}"
          read -r -a meta_fields <<< "$meta_dispatch"
          for field in "${meta_fields[@]}"; do
            case "$field" in
              repo=*) meta_repo="${field#repo=}"; meta_repo_count=$((meta_repo_count + 1)) ;;
              pr=*) meta_pr="${field#pr=}"; meta_pr_count=$((meta_pr_count + 1)) ;;
              round=*) meta_round="${field#round=}"; meta_round_count=$((meta_round_count + 1)) ;;
              head=*) meta_head="${field#head=}"; meta_head_count=$((meta_head_count + 1)) ;;
            esac
          done
          if [ "$meta_repo_count" -gt 1 ]; then
            delta_die "reviewed_base_mismatch: repo field appears more than once; pass --since <previous reviewed head>"
          fi
          if [ "$meta_pr_count" -gt 1 ]; then
            delta_die "reviewed_base_mismatch: pr field appears more than once; pass --since <previous reviewed head>"
          fi
          if [ "$meta_round_count" -gt 1 ]; then
            delta_die "reviewed_base_mismatch: round field appears more than once; pass --since <previous reviewed head>"
          fi
          if [ "$meta_head_count" -gt 1 ]; then
            delta_die "reviewed_base_mismatch: head field appears more than once; pass --since <previous reviewed head>"
          fi

          meta_finished="${dispatch_section_finished[chosen_idx]}"
          if [ -z "$meta_finished" ] && [ -n "$meta_head" ]; then
            for fin_line in "${all_finished[@]}"; do
              case "$fin_line" in
                *reviewed="$meta_head"*) meta_finished="$fin_line" ;;
              esac
            done
          fi
          if [ -z "$meta_finished" ] && [ "${#all_finished[@]}" -gt 0 ]; then
            meta_finished="${all_finished[${#all_finished[@]}-1]}"
          fi
        fi
      fi
    fi

    meta_exit=""
    meta_lane_exit=""
    meta_reviewed=""
    read -r -a meta_fields <<< "$meta_finished"
    for field in "${meta_fields[@]}"; do
      case "$field" in
        exit=*) meta_exit="${field#exit=}" ;;
        lane_exit=*) meta_lane_exit="${field#lane_exit=}" ;;
        reviewed=*) meta_reviewed="${field#reviewed=}" ;;
      esac
    done
    if [ "$meta_exit" = "0" ] && [ "$meta_lane_exit" = "0" ] \
      && [[ "$meta_reviewed" =~ ^[0-9a-f]{40}$ ]]; then
      prev="$meta_reviewed"
    fi
    if [ -z "$prev" ]; then
      delta_die "reviewed_base_missing: round $round has no successful reviewed head in grok-r${prev_round}.meta; pass --since <previous reviewed head>"
    fi

    if [ "$meta_repo" != "$repo" ]; then
      delta_die "reviewed_base_mismatch: repo field is '${meta_repo:-<missing>}' (expected '$repo'); pass --since <previous reviewed head>"
    fi
    if [ "$meta_pr" != "$pr" ]; then
      delta_die "reviewed_base_mismatch: pr field is '${meta_pr:-<missing>}' (expected '$pr'); pass --since <previous reviewed head>"
    fi
    if [ "$meta_round" != "$prev_round" ]; then
      delta_die "reviewed_base_mismatch: round field is '${meta_round:-<missing>}' (expected '$prev_round'); pass --since <previous reviewed head>"
    fi
    if [ "$meta_head" != "$prev" ]; then
      delta_die "reviewed_base_mismatch: head field is '${meta_head:-<missing>}' (expected reviewed '$prev'); pass --since <previous reviewed head>"
    fi
  fi

  if [ "$prev" = "$head" ]; then
    delta_die "reviewed_base_not_distinct: base $prev equals head under review"
  fi
  if ! git -C "$wt" merge-base --is-ancestor "$prev" "$head"; then
    delta_die "reviewed_base_not_ancestor: base $prev is not an ancestor of head $head"
  fi
}

render_delta_prompt() {
  cat <<'EOF'
You are an independent, adversarial code reviewer with NO prior context and NO tools — you cannot read files, run commands, or call tools; everything you need is in this message. This is a SCOPED post-fix re-check: the PRIOR FINDINGS below were raised on an earlier head; the DELTA DIFF is the fix-forward commit. Verify, finding by finding, whether each named FIX item is resolved by the delta, and whether the delta introduces any regression. Do not re-review the whole PR. Return EXACTLY this shape:

## FINDINGS
- <one bullet per PRIOR FIX item: "<tag>: resolved | not resolved — <why>"; then any NEW finding from the delta, or 'none'>

## VERDICT
<cleared|flagged> — <one sentence>

INTERVAL: none

The last non-blank line of the return is its INTERVAL record, with nothing after it: `INTERVAL: none` when the verdict relies on no measured time interval; otherwise one line per measured interval the verdict relies on, consecutive, in the form `INTERVAL: from <start event>, <start source> to <end event>, <end source> = <duration>` (every part non-empty, the duration a number then ms, s, m, h or d, like `41m`). A return that does not end with it is refused.

EOF
  printf '=== PR %s#%s round %s — delta %s..%s ===\n' "$repo" "$pr" "$round" "${prev:0:7}" "${head:0:7}"
  printf '=== PRIOR FINDINGS ===\n'
  if [ -n "$findings" ] && [ -f "$findings" ]; then
    cat "$findings"
  fi
  printf '\n=== DELTA DIFF (%s..%s) ===\n' "${prev:0:7}" "${head:0:7}"
  git -C "$wt" diff "$prev..$head"
}

if [ ! -s "$pr_file" ]; then
  echo "roll-post-fix: missing $pr_file" >&2
  exit 2
fi
pr=$(tr -d '[:space:]' < "$pr_file")

if [ "$round" -ge 2 ]; then
  findings="$job_dir/findings-r$((round - 1)).md"
  if [ ! -f "$findings" ]; then
    echo "roll-post-fix: findings-r$((round - 1)).md absent; falling back to findings-r1.md" >&2
    findings="$job_dir/findings-r1.md"
  fi
else
  findings="$job_dir/findings-r1.md"
fi
if [ ! -f "$findings" ]; then
  die "missing prior findings: $findings" 2
fi
if [ ! -s "$findings" ]; then
  die "empty prior findings: $findings" 2
fi

# One delta-check call before any dry-run print or remote write. Omitted fields
# are null; only the engine names their defaults. The absolute cwd is unused
# in argv, and fields not used by this form stay null.
launch_request=$(python3 -I -c 'import json, os, sys
model, thinking, hook, cwd = sys.argv[1:]
if not cwd.startswith("/"):
    cwd = os.path.abspath(cwd)
print(json.dumps({"form": "delta-check", "model": model or None, "thinking": thinking or None,
                  "cwd": cwd, "wrapper_cwd": None, "roots": [], "config_path": None,
                  "background_threshold_ms": None, "hook_path": hook or None,
                  "output_schema": None, "result_path": None}))' \
  "$MODEL" "$THINKING" "$HOOK" "$wt") || exit 2
lane_launch_op "$ENGINE_FACADE" "$launch_request" || exit 2
MODEL="$LANE_LAUNCH_MODEL"
HOOK="$LANE_LAUNCH_HOOK_PATH"
THINKING="$LANE_LAUNCH_THINKING"
[ -n "$model_supplied" ] || model_selection_check "$MODEL" || exit 2
check_thinking

if [ "$dry_run" -eq 1 ]; then
  delta_prompt=""
  resolve_delta
  if ! delta_prompt=$(render_delta_prompt); then
    delta_die "render review prompt failed"
  fi
  dry_print gh pr ready "$pr" --repo "$repo" --undo
  dry_print gh pr edit "$pr" --repo "$repo" --remove-label ci:full
  dry_print git -C "$wt" push -q origin HEAD
  dry_print python3 "$PR_BODY_EDIT" "$pr" --repo "$repo" --body-file "$body_copy"
  dry_print bash "$GATE" "$LANE_LAUNCH_POOL" --cap "$LANE_LAUNCH_POOL_CAP" --log "$log" --wait -- \
    "${LANE_LAUNCH_AGENT[@]}"
  printf 'DRY-RUN recheck brief %s points at %s and %s (sonnet-recheck)\n' "$recheck" "$FORM_A" "$FORM_B"
  printf 'DRY-RUN grok-delta prompt follows\n'
  printf '%s\n' "$delta_prompt"
  exit 0
fi

if [ ! -f "$HOOK" ]; then
  die "hook not found: $HOOK" 2
fi

if [ -e "$wt/BLOCKED.md" ]; then
  echo "BLOCKED" >&2
  cat "$wt/BLOCKED.md" >&2
  exit 3
fi
# Untracked files are tolerated except a stray worktree pr-body.md (legacy
# lanes, whose body lives there, excepted).
if git -C "$wt" status --porcelain | grep -v -E '^\?\? ' | grep -q . \
  || { [ "$legacy_body" -eq 0 ] && git -C "$wt" status --porcelain | grep -q -E '^\?\? pr-body\.md$'; }; then
  echo "dirty:" >&2
  git -C "$wt" status --porcelain >&2
  exit 5
fi

resolve_delta

if [ ! -f "$pr_body" ]; then
  die "missing pr-body.md (expected $job_dir/pr-body.md)" 2
fi

was_ready=0
if ! gh pr view "$pr" --repo "$repo" --json isDraft --jq .isDraft 2>/dev/null | grep -q '^true$'; then
  if ! gh pr ready "$pr" --repo "$repo" --undo; then
    die "PR $pr is READY and could not be returned to draft; refusing to push" 1
  fi
  was_ready=1
fi

repo_has_full_ci_label=""
if ! repo_has_full_ci_label=$(
  gh label list --repo "$repo" --json name --limit 1000 \
    --jq 'any(.[]; .name == "ci:full")'
); then
  die "could not read repository labels; refusing to push" 1
fi
case "$repo_has_full_ci_label" in
  true)
    gh pr edit "$pr" --repo "$repo" --remove-label ci:full \
      || die "could not remove ci:full label; refusing to push" 1
    ;;
  false)
    echo "roll_post_fix_ci_label_absent: repository has no ci:full label; continuing without a label edit" >&2
    ;;
  *)
    die "repository label query returned neither true nor false; refusing to push" 1
    ;;
esac

git -C "$wt" push -q origin HEAD || die "git push failed" 1

cp "$pr_body" "$body_copy" || die "copy pr-body.md failed" 1
python3 "$PR_BODY_EDIT" "$pr" --repo "$repo" --body-file "$body_copy" > /dev/null || die "body sync failed" 6

delta_prompt=""
if ! delta_prompt=$(render_delta_prompt); then
  die "render review prompt failed" 1
fi
prompt="$out.prompt.md"
prompt_tmp=$(mktemp "${prompt}.tmp.XXXXXX") || die "create review prompt temp file failed" 1
if ! printf '%s\n' "$delta_prompt" > "$prompt_tmp"; then
  rm -f "$prompt_tmp"
  die "write review prompt failed" 1
fi
if ! mv "$prompt_tmp" "$prompt"; then
  rm -f "$prompt_tmp"
  die "publish review prompt failed" 1
fi

argv=("${LANE_LAUNCH_AGENT[@]}" "$(cat "$prompt")")
ts=$(date -u +%FT%TZ)
echo "id=$id repo=$repo pr=$pr round=$round base=$prev head=$head delta=${prev:0:7}..${head:0:7} model=$MODEL thinking=$THINKING was_ready=$was_ready started=$ts" > "$out.meta"
rm -f "$result" "$substantive"
nohup "$SCRIPT_DIR/lib/detach-session.sh" bash -c '
GATE=$1; LOG=$2; RAW=$3; ERR=$4; META=$5; RESULT_HELPER=$6
RESULT=$7; OUTPUT=$8; MODEL=$9; REVIEWED_HEAD=${10}
POOL=${11}; CAP=${12}
shift 12
bash "$GATE" "$POOL" --cap "$CAP" --log "$LOG" --wait -- "$@" > "$RAW" 2> "$ERR"
lane_rc=$?
result_rc=0
result_token=""
result_token=$(
  python3 -I "$RESULT_HELPER" \
    --raw "$RAW" \
    --result "$RESULT" \
    --output "$OUTPUT" \
    --requested-model "$MODEL" \
    --exit-status "$lane_rc" \
    --handback "$OUTPUT"
) || result_rc=$?
final_rc=$lane_rc
if [ "$lane_rc" -eq 0 ] && [ "$result_rc" -ne 0 ]; then
  final_rc=$result_rc
  printf "%s\n" "$result_token" >&2
fi
if [ "$result_rc" -eq 0 ] && [ "$lane_rc" -eq 0 ]; then
  echo "finished=$(date -u +%FT%TZ) exit=0 lane_exit=0 reviewed=$REVIEWED_HEAD" >> "$META"
else
  echo "finished=$(date -u +%FT%TZ) exit=$final_rc lane_exit=$lane_rc" >> "$META"
fi
exit "$final_rc"
' _ "$GATE" "$log" "$raw" "$out.err" "$out.meta" "$RESULT_HELPER" \
  "$result" "$substantive" "$MODEL" "$head" "$LANE_LAUNCH_POOL" "$LANE_LAUNCH_POOL_CAP" "${argv[@]}" \
  < /dev/null > /dev/null 2>&1 &
review_pid=$!
echo "pid=$review_pid pgid=$review_pid" >> "$out.meta"

n=0
cap_hit=0
while [ "$n" -lt 50 ]; do
  if grep -q -E "cap [0-9]+ reached" "$log" "$out.err" 2>/dev/null; then
    cap_hit=1
    break
  fi
  if grep -q '^finished=' "$out.meta" 2>/dev/null; then
    break
  fi
  sleep 0.1
  n=$((n + 1))
done

if [ "$cap_hit" -eq 1 ]; then
  echo "delta pass refused: cap (re-run later)" >&2
  echo "roll-post-fix: cap reached; re-run: $0 --scratch $scratch --repo $repo $id $round" >&2
  echo "post-fix $id r$round head=${head:0:7} pushed; body synced"
  exit 75
fi

spawn_line=$(printf '%s\treview:%s r%s delta (%s#%s %s..%s)\t%s\t%s\t%s/grok-r%s.json' \
  "$ts" "$id" "$round" "$repo" "$pr" "${prev:0:7}" "${head:0:7}" "$MODEL" "$LANE_LAUNCH_LABEL" "$id" "$round")
python3 -I "$SPAWN_LEDGER" --scratch "$scratch" --spawn-line "$spawn_line" || exit $?

cat > "$recheck" <<EOF
# Scoped post-fix re-check — $id — $repo#$pr — round $round (sonnet-recheck)

Canonical form (do not reconstruct the launch argv):
$FORM_A
$FORM_B

Name: sonnet-recheck
Worktree: $wt
Delta: ${prev:0:7}..${head:0:7}

Verify only that each named finding is resolved and that the delta introduces
no regression. Read-only.

## Prior findings
$(cat "$findings" 2>/dev/null || true)
EOF

if [ "$was_ready" -eq 1 ]; then
  echo "post-fix $id r$round: PR returned to draft for the fix round; run roll-land.sh <id> to READY-flip once the re-check converges"
fi
echo "post-fix $id r$round head=${head:0:7} pushed; body synced; recheck brief $recheck"
exit 0
