#!/usr/bin/env bash
# test-roll-post-fix-reviewed-base.sh — reviewed-base resolution and recording.
set -euo pipefail
export LC_ALL=C LANG=C

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SCRIPT="${ROLL_POST_FIX_SCRIPT:-$ROOT/scripts/roll-post-fix.sh}"
COMPLETED_FIXTURE="$HERE/fixtures/lane-result-completed.jsonl"
REAL_PYTHON3=$(command -v python3)
REAL_GIT=$(command -v git)
export REAL_GIT
TMP="$(mktemp -d "${TMPDIR:-/tmp}/test-roll-post-fix-reviewed-base.XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
cleanup() { [ ! -d "$TMP" ] || find "$TMP" -depth -delete; }
trap cleanup EXIT

A=1111111111111111111111111111111111111111
B=2222222222222222222222222222222222222222
C=3333333333333333333333333333333333333333
D=4444444444444444444444444444444444444444
REPO=owner/repo
PR=42
MODEL=xai-oauth/grok-4.7
FAILURES=0
RAN=0
pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
assert_rc() { local want=$1 got=$2 label=$3; if [ "$want" -eq "$got" ]; then pass "$label"; else fail "$label (wanted $want, got $got)"; fi; }
assert_has() { local text=$1 needle=$2 label=$3; case "$text" in *"$needle"*) pass "$label" ;; *) fail "$label (missing [$needle] in [$text])" ;; esac; }
assert_not_has() { local text=$1 needle=$2 label=$3; case "$text" in *"$needle"*) fail "$label (unexpected [$needle] in [$text])" ;; *) pass "$label" ;; esac; }
assert_file_has() { local file=$1 needle=$2 label=$3; if [ -f "$file" ] && case "$(cat "$file")" in *"$needle"*) true;; *) false;; esac; then pass "$label"; else fail "$label (missing [$needle] in [$file])"; fi; }
assert_file_not_has() { local file=$1 needle=$2 label=$3; if [ ! -f "$file" ] || case "$(cat "$file")" in *"$needle"*) false;; *) true;; esac; then pass "$label"; else fail "$label (unexpected [$needle] in [$file])"; fi; }

HOME="$TMP/home"
BIN="$TMP/bin"
SCRATCH="$TMP/scratch"
SHIM_LOG="$TMP/shim.log"
mkdir -p "$HOME/.claude/hooks" "$BIN" "$SCRATCH"
: > "$SHIM_LOG"
# The pin is not a Claude id, so the model guard needs a declared engine under a
# sandbox config home. The git stand-in forwards its three read forms.
export XDG_CONFIG_HOME="$TMP/xdg"
python3 "$ROOT/scripts/lanes/tests/usage_engine_setup.py" "$TMP/engine" "$XDG_CONFIG_HOME"
POOL_TEST_ENGINE_REPO="$(cd "$TMP/engine" && pwd -P)"
POOL_TEST_REAL_GIT="$(command -v git)"
export POOL_TEST_ENGINE_REPO POOL_TEST_REAL_GIT

cat > "$BIN/git-shim" <<'GITEOF'
#!/usr/bin/env bash
# The engine verification's three read forms reach the real git, unlogged.
if [ "${1:-}" = -C ] && [ "${2:-}" = "${POOL_TEST_ENGINE_REPO:-}" ]; then
  case "${3:-} ${4:-}" in
    "rev-parse --show-toplevel"|"cat-file blob"|"cat-file -t") exec "$POOL_TEST_REAL_GIT" "$@" ;;
  esac
fi
printf '%s\n' "git $*" >> "$SHIM_LOG"
if [ "${1:-}" = "-C" ]; then shift 2; fi
case "${1:-}" in
  rev-parse)
    shift
    while [ $# -gt 0 ]; do
      case "$1" in
        --verify|--quiet|-q) shift ;;
        *) target=$1; shift ;;
      esac
    done
    if [ "${target:-}" = HEAD ]; then
      printf '%s\n' "$GIT_HEAD"
    else
      printf '%s\n' "${target:-}"
    fi
    ;;
  merge-base)
    exit "${ANCESTOR_RC:-0}"
    ;;
  diff)
    printf 'DELTA_RANGE=%s\n' "${2:-}"
    ;;
  status|push)
    exit 0
    ;;
  *)
    printf 'unexpected git call: %s\n' "$*" >&2
    exit 97
    ;;
esac
GITEOF
chmod +x "$BIN/git-shim"
cat > "$BIN/git" <<EOF
#!/usr/bin/env bash
if [ "\${1:-}" = -C ] && [ "\${2:-}" = "\${ENGINE_REPO:-}" ]; then
  exec "\${REAL_GIT:?}" "\$@"
fi
exec "$BIN/git-shim" "\$@"
EOF
chmod +x "$BIN/git"

cat > "$BIN/gh" <<'GHEOF'
#!/usr/bin/env bash
printf '%s\n' "gh $*" >> "$SHIM_LOG"
case " $* " in
  *" pr view "*" --jq .isDraft "*) printf 'true\n'; exit 0 ;;
  *" pr ready "*" --undo "*) exit 0 ;;
  *" label list "*) printf 'true\n'; exit 0 ;;
  *" pr edit "*" --remove-label ci:full "*) exit 0 ;;
esac
printf 'unexpected gh call: %s\n' "$*" >&2
exit 97
GHEOF
chmod +x "$BIN/gh"

cat > "$BIN/omp" <<'OMPEOF'
#!/usr/bin/env bash
printf '%s\n' "omp $*" >> "$SHIM_LOG"
printf 'unexpected direct omp call\n' >&2
exit 97
OMPEOF
chmod +x "$BIN/omp"

cat > "$BIN/python3" <<PYEOF
#!/usr/bin/env bash
printf '%s\n' "python3 \$*" >> "$SHIM_LOG"
case " \$* " in
  *"/pr_body_edit.py "*) exit 0 ;;
esac
exec "$REAL_PYTHON3" "\$@"
PYEOF
chmod +x "$BIN/python3"

cat > "$BIN/gate-success" <<GATEEOF
#!/usr/bin/env bash
cat "$COMPLETED_FIXTURE"
exit 0
GATEEOF
cat > "$BIN/gate-fail" <<'GATEEOF'
#!/usr/bin/env bash
exit 1
GATEEOF
cat > "$BIN/gate-cap" <<'GATEEOF'
#!/usr/bin/env bash
printf 'cap 6 reached\n' >&2
exit 75
GATEEOF
cat > "$BIN/gate-lane-fail-normalized" <<GATEEOF
#!/usr/bin/env bash
cat "$COMPLETED_FIXTURE"
exit 1
GATEEOF
cat > "$BIN/gate-normalization-fail" <<'GATEEOF'
#!/usr/bin/env bash
exit 0
GATEEOF
chmod +x "$BIN/gate-success" "$BIN/gate-fail" "$BIN/gate-cap" \
  "$BIN/gate-normalization-fail" "$BIN/gate-lane-fail-normalized"

make_engine_fixture() {
  local base repo xdg revision source_dir name
  base=$(cd "$1" && pwd -P) || return 1
  source_dir="$2/scripts/tests/fixtures/lanes-engine"
  repo="$base/engine-repo"
  xdg="$base/engine-xdg"
  mkdir -p "$repo" "$xdg/harness-core" || return 1
  cp "$source_dir/adapter.json" "$source_dir/engine.py" "$source_dir/model-policy.json" "$repo/" || return 1
  python3 "$ROOT/scripts/lanes/tests/usage_engine_setup.py" pin-guard "$repo" "$HOME" || return 1
  revision=$(
    for name in $(compgen -e); do
      case "$name" in (GIT_*) unset "$name" ;; esac
    done
    export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
    "$REAL_GIT" -C "$repo" -c init.defaultBranch=main init -q &&
      "$REAL_GIT" -C "$repo" add adapter.json engine.py model-policy.json &&
      "$REAL_GIT" -C "$repo" -c user.name=engine-fixture -c user.email=engine-fixture@example.invalid \
        commit -q -m "Pin the engine fixture" &&
      "$REAL_GIT" -C "$repo" rev-parse HEAD
  ) || return 1
  "$REAL_PYTHON3" -c '
import hashlib, json, sys
adapter, revision, out = sys.argv[1:]
with open(adapter, "rb") as handle:
    digest = hashlib.sha256(handle.read()).hexdigest()
with open(out, "w", encoding="utf-8") as handle:
    json.dump({"schema": "second-family-engine/v1", "adapter": adapter,
               "revision": revision, "sha256": digest}, handle)
' "$repo/adapter.json" "$revision" "$xdg/harness-core/second-family-engine.json" || return 1
  printf '%s\n' "$repo" > "$1/engine-repo-path"
  printf '%s\n' "$xdg"
}
ENGINE_XDG=$(make_engine_fixture "$TMP" "$ROOT") || { echo "FAIL: engine fixture could not be built"; exit 1; }
ENGINE_REPO=$(cat "$TMP/engine-repo-path")
export ENGINE_REPO
export XDG_CONFIG_HOME="$ENGINE_XDG"

setup_job() {
  local job=$1 dir="$SCRATCH/$1"
  mkdir -p "$dir/worktree"
  printf '%s\n' "$PR" > "$dir/pr-number.txt"
  printf 'body\n' > "$dir/pr-body.md"
  printf 'FIX-R1: prior finding\n' > "$dir/findings-r1.md"
  printf 'FIX-R2: prior finding\n' > "$dir/findings-r2.md"
  printf 'FIX-R3: prior finding\n' > "$dir/findings-r3.md"
}

successful_meta() {
  local job=$1 round=$2 reviewed=$3 head=${4:-$3}
  printf 'id=%s repo=%s pr=%s round=%s base=%s head=%s delta=0000000..0000000 model=%s thinking=medium was_ready=0 started=2026-10-11T00:00:00Z\nfinished=2026-10-11T00:01:00Z exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$round" "$A" "$head" "$MODEL" "$reviewed" \
    > "$SCRATCH/$job/grok-r$round.meta"
}

run_dry() {
  local job=$1 round=$2 head=$3 ancestor_rc=$4
  shift 4
  RUN_RC=0
  RUN_OUT=$(GIT_HEAD="$head" ANCESTOR_RC="$ancestor_rc" PATH="$BIN:$PATH" \
    HOME="$HOME" SHIM_LOG="$SHIM_LOG" ROLL_MODEL="$MODEL" ROLL_THINKING=medium \
    "$SCRIPT" --dry-run --scratch "$SCRATCH" --repo "$REPO" "$@" "$job" "$round" \
    2>"$TMP/$job-r$round.err") || RUN_RC=$?
  RUN_ERR=$(cat "$TMP/$job-r$round.err")
}

run_live() {
  local job=$1 round=$2 head=$3 gate=$4 base=$5
  RUN_RC=0
  GIT_HEAD="$head" ANCESTOR_RC=0 PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
    ROLL_GATE="$gate" ROLL_MODEL="$MODEL" ROLL_THINKING=medium \
    "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" --since "$base" "$job" "$round" \
    >"$TMP/$job-r$round.live.out" 2>"$TMP/$job-r$round.live.err" || RUN_RC=$?
}

wait_finished() {
  local meta=$1 n=0
  while [ "$n" -lt 120 ]; do
    if [ -f "$meta" ] && case "$(cat "$meta")" in *finished=*) true;; *) false;; esac; then
      return 0
    fi
    sleep 0.05
    n=$((n + 1))
  done
  return 1
}

case_round_reuse() {
  local job=ROUND-REUSE
  setup_job "$job"
  successful_meta "$job" 1 "$A"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "round 2 accepts the successful round-1 reviewed head"
  assert_has "$RUN_OUT" "delta ${A:0:7}..${B:0:7}" "round 2 renders reviewed A through head B"
  assert_has "$(cat "$SHIM_LOG")" "diff $A..$B" "round 2 diffs the complete reviewed range"

  successful_meta "$job" 2 "$B"
  : > "$SHIM_LOG"
  run_dry "$job" 3 "$C" 0
  assert_rc 0 "$RUN_RC" "round 3 accepts the successful round-2 reviewed head"
  assert_has "$(cat "$SHIM_LOG")" "diff $B..$C" "round 3 reuses reviewed= rather than head= or HEAD~1"
  assert_not_has "$(cat "$SHIM_LOG")" "HEAD~1" "round 3 never probes HEAD~1"
}

case_metadata_binding() {
  local kind job dispatch field
  for kind in foreign-pr wrong-round foreign-repo reviewed-head missing-pr missing-round missing-repo missing-head; do
    job="BIND-$kind"
    setup_job "$job"
    field=${kind#*-}
    case "$kind" in
      foreign-pr)
        dispatch="id=$job repo=$REPO pr=99 round=1 base=$D head=$A"
        ;;
      wrong-round)
        dispatch="id=$job repo=$REPO pr=$PR round=7 base=$D head=$A"
        ;;
      foreign-repo)
        dispatch="id=$job repo=other/repo pr=$PR round=1 base=$D head=$A"
        ;;
      reviewed-head)
        dispatch="id=$job repo=$REPO pr=$PR round=1 base=$D head=$D"
        field=head
        ;;
      missing-pr)
        dispatch="id=$job repo=$REPO round=1 base=$D head=$A"
        ;;
      missing-round)
        dispatch="id=$job repo=$REPO pr=$PR base=$D head=$A"
        ;;
      missing-repo)
        dispatch="id=$job pr=$PR round=1 base=$D head=$A"
        ;;
      missing-head)
        dispatch="id=$job repo=$REPO pr=$PR round=1 base=$D"
        ;;
    esac
    printf '%s\nfinished=x exit=0 lane_exit=0 reviewed=%s\n' "$dispatch" "$A" \
      > "$SCRATCH/$job/grok-r1.meta"
    : > "$SHIM_LOG"
    run_dry "$job" 2 "$B" 0
    assert_rc 1 "$RUN_RC" "$kind metadata refuses"
    assert_has "$RUN_ERR" "reviewed_base_mismatch" "$kind names the binding refusal"
    assert_has "$RUN_ERR" "$field field" "$kind names the mismatched field"
    assert_has "$RUN_ERR" "--since" "$kind refusal names the explicit override"
    assert_not_has "$(cat "$SHIM_LOG")" " diff " "$kind metadata launches no delta review"
  done

  for field in pr head; do
    job="BIND-duplicate-$field"
    setup_job "$job"
    case "$field" in
      pr) dispatch="id=$job repo=$REPO pr=99 pr=$PR round=1 base=$D head=$A" ;;
      head) dispatch="id=$job repo=$REPO pr=$PR round=1 base=$D head=$D head=$A" ;;
    esac
    printf '%s\nfinished=x exit=0 lane_exit=0 reviewed=%s\n' "$dispatch" "$A" \
      > "$SCRATCH/$job/grok-r1.meta"
    : > "$SHIM_LOG"
    run_dry "$job" 2 "$B" 0
    assert_rc 1 "$RUN_RC" "duplicate $field metadata refuses"
    assert_has "$RUN_ERR" "reviewed_base_mismatch" "duplicate $field names the binding refusal"
    assert_has "$RUN_ERR" "$field field appears more than once" "duplicate $field names the repeated field"
    assert_not_has "$(cat "$SHIM_LOG")" " diff " "duplicate $field metadata launches no delta review"
  done
}

case_last_finished() {
  local job
  job=LAST-FINISHED-FAIL
  setup_job "$job"
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s\nfinished=x exit=0 lane_exit=0 reviewed=%s\nfinished=y exit=1 lane_exit=1\n' \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" > "$SCRATCH/$job/grok-r1.meta"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "success followed by failure refuses"
  assert_has "$RUN_ERR" "reviewed_base_missing" "later failure decides the reviewed base"
  assert_not_has "$(cat "$SHIM_LOG")" " diff " "later failure launches no delta review"

  job=LAST-FINISHED-UNTERMINATED-FAIL
  setup_job "$job"
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s\nfinished=x exit=0 lane_exit=0 reviewed=%s\nfinished=y exit=1 lane_exit=1' \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" > "$SCRATCH/$job/grok-r1.meta"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "unterminated failure after success refuses"
  assert_has "$RUN_ERR" "reviewed_base_missing" "unterminated failure decides the reviewed base"
  assert_not_has "$(cat "$SHIM_LOG")" " diff " "unterminated failure launches no delta review"

  job=LAST-FINISHED-UNTERMINATED-SUCCESS
  setup_job "$job"
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s\nfinished=x exit=0 lane_exit=0 reviewed=%s' \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" > "$SCRATCH/$job/grok-r1.meta"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "unterminated success is accepted"
  assert_has "$(cat "$SHIM_LOG")" "diff $A..$B" "unterminated success selects the reviewed base"

  job=UNTERMINATED-DISPATCH
  setup_job "$job"
  printf 'id=%s repo=%s pr=99 pr=%s round=1 base=%s head=%s' \
    "$job" "$REPO" "$PR" "$D" "$A" > "$SCRATCH/$job/grok-r1.meta"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "unterminated dispatch line is read"
  assert_has "$RUN_ERR" "reviewed_base_mismatch" "unterminated dispatch detects its duplicate field"

  job=LAST-FINISHED-SUCCESS
  setup_job "$job"
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s\nfinished=x exit=1 lane_exit=1\nfinished=y exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" > "$SCRATCH/$job/grok-r1.meta"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "failure followed by success is accepted"
  assert_has "$(cat "$SHIM_LOG")" "diff $A..$B" "later success decides the reviewed base"
}

case_multi_commit() {
  local job=MULTI-COMMIT
  setup_job "$job"
  successful_meta "$job" 1 "$A"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$D" 0
  assert_rc 0 "$RUN_RC" "multi-commit fix resolves"
  assert_has "$(cat "$SHIM_LOG")" "diff $A..$D" "multi-commit fix covers every commit since reviewed head"
  assert_not_has "$(cat "$SHIM_LOG")" "HEAD~1" "multi-commit fix never narrows to HEAD~1"
}

case_failed_review() {
  local job=FAILED-PREV
  setup_job "$job"
  printf 'id=%s head=%s started=x\nfinished=x exit=1 lane_exit=1 reviewed=%s\n' "$job" "$A" "$A" > "$SCRATCH/$job/grok-r1.meta"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "failed previous review refuses"
  assert_has "$RUN_ERR" "reviewed_base_missing" "failed previous review names missing successful base"
  assert_not_has "$(cat "$SHIM_LOG")" " diff " "failed previous review launches no delta review"
}

case_unsuccessful_previous() {
  local job
  for kind in cap unfinished; do
    job="PREV-$kind"
    setup_job "$job"
    if [ "$kind" = cap ]; then
      printf 'id=%s head=%s started=x\nfinished=x exit=75 lane_exit=75 reviewed=%s\n' "$job" "$A" "$A" > "$SCRATCH/$job/grok-r1.meta"
    else
      printf 'id=%s head=%s reviewed=%s started=x\n' "$job" "$A" "$A" > "$SCRATCH/$job/grok-r1.meta"
    fi
    : > "$SHIM_LOG"
    run_dry "$job" 2 "$B" 0
    assert_rc 1 "$RUN_RC" "$kind previous review refuses"
    assert_has "$RUN_ERR" "reviewed_base_missing" "$kind previous review names missing successful base"
    assert_not_has "$(cat "$SHIM_LOG")" " diff " "$kind previous review launches no delta review"
  done
}

case_missing_malformed() {
  local job kind
  for kind in absent malformed truncated; do
    job="META-$kind"
    setup_job "$job"
    case "$kind" in
      absent) : ;;
      malformed) printf 'not metadata\n' > "$SCRATCH/$job/grok-r1.meta" ;;
      truncated) printf 'finished=x exit=0 lane_exit=0 reviewed=%s\n' "${A:0:39}" > "$SCRATCH/$job/grok-r1.meta" ;;
    esac
    run_dry "$job" 2 "$B" 0
    assert_rc 1 "$RUN_RC" "$kind previous metadata refuses"
    assert_has "$RUN_ERR" "reviewed_base_missing" "$kind previous metadata names missing reviewed base"
  done
}

case_round_one() {
  local job=ROUND-ONE
  setup_job "$job"
  run_dry "$job" 1 "$B" 0
  assert_rc 1 "$RUN_RC" "round 1 without --since refuses"
  assert_has "$RUN_ERR" "reviewed_base_missing" "round 1 refusal names missing reviewed base"
  : > "$SHIM_LOG"
  run_dry "$job" 1 "$B" 0 --since "$A"
  assert_rc 0 "$RUN_RC" "round 1 with --since proceeds"
  assert_has "$(cat "$SHIM_LOG")" "diff $A..$B" "round 1 with --since renders the requested delta"
}

case_override() {
  local job=SINCE-OVERRIDE
  setup_job "$job"
  successful_meta "$job" 1 "$A"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$C" 0 --since "$B"
  assert_rc 0 "$RUN_RC" "--since overrides present reviewed metadata"
  assert_has "$(cat "$SHIM_LOG")" "diff $B..$C" "--since selects its verified base"
  assert_not_has "$(cat "$SHIM_LOG")" "diff $A..$C" "--since does not reuse metadata"
}

case_empty_override() {
  local job=SINCE-EMPTY
  setup_job "$job"
  successful_meta "$job" 1 "$A"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0 --since ""
  assert_rc 1 "$RUN_RC" "explicit empty --since refuses"
  assert_has "$RUN_ERR" "since_empty" "empty --since names its refusal"
  assert_not_has "$(cat "$SHIM_LOG")" " diff " "empty --since does not fall through to metadata"

  job=SINCE-ENV-EMPTY
  setup_job "$job"
  successful_meta "$job" 1 "$A"
  : > "$SHIM_LOG"
  ROLL_SINCE= run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "explicit empty ROLL_SINCE refuses"
  assert_has "$RUN_ERR" "since_empty" "empty ROLL_SINCE names its refusal"
  assert_not_has "$(cat "$SHIM_LOG")" " diff " "empty ROLL_SINCE does not fall through to metadata"
}

case_distinct() {
  local job=BASE-DISTINCT
  setup_job "$job"
  successful_meta "$job" 1 "$A"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$A" 0
  assert_rc 1 "$RUN_RC" "base equal to head refuses"
  assert_has "$RUN_ERR" "reviewed_base_not_distinct" "equal base names distinctness refusal"
  assert_not_has "$(cat "$SHIM_LOG")" " merge-base " "equal base refuses before ancestry probe"
}

case_ancestor() {
  local job=BASE-ANCESTOR
  setup_job "$job"
  successful_meta "$job" 1 "$A"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 1
  assert_rc 1 "$RUN_RC" "non-ancestor reviewed base refuses"
  assert_has "$RUN_ERR" "reviewed_base_not_ancestor" "non-ancestor base names ancestry refusal"
  assert_not_has "$(cat "$SHIM_LOG")" " diff " "non-ancestor base launches no delta review"
}

case_recording() {
  local job meta
  job=LIVE-SUCCESS
  setup_job "$job"
  run_live "$job" 2 "$B" "$BIN/gate-success" "$A"
  assert_rc 0 "$RUN_RC" "successful live parent exits 0"
  meta="$SCRATCH/$job/grok-r2.meta"
  if wait_finished "$meta"; then pass "successful live review finishes"; else fail "successful live review finishes (no finished record)"; fi
  assert_file_has "$meta" "base=$A" "dispatch metadata records the full base"
  assert_file_has "$meta" "reviewed=$B" "successful completion records the reviewed head"

  job=LIVE-FAIL
  setup_job "$job"
  run_live "$job" 2 "$B" "$BIN/gate-fail" "$A"
  assert_rc 0 "$RUN_RC" "failed live review leaves the asynchronous parent clean"
  meta="$SCRATCH/$job/grok-r2.meta"
  if wait_finished "$meta"; then pass "failed live review finishes"; else fail "failed live review finishes (no finished record)"; fi
  assert_file_has "$meta" "base=$A" "failed dispatch still records the full base"
  assert_file_has "$meta" "exit=1 lane_exit=1" "failed completion records both failures"
  assert_file_not_has "$meta" "reviewed=" "failed completion never records reviewed="

  job=LIVE-LANE-FAIL-NORMALIZED
  setup_job "$job"
  run_live "$job" 2 "$B" "$BIN/gate-lane-fail-normalized" "$A"
  assert_rc 0 "$RUN_RC" "normalized lane-failure live parent exits 0"
  meta="$SCRATCH/$job/grok-r2.meta"
  if wait_finished "$meta"; then pass "normalized lane-failure live review finishes"; else fail "normalized lane-failure live review finishes (no finished record)"; fi
  assert_file_has "$SCRATCH/$job/grok-r2.json" '"exit_status": 1' "lane failure is normalized with its non-zero exit"
  assert_file_has "$meta" "exit=1 lane_exit=1" "normalized lane failure records both failures"
  assert_file_not_has "$meta" "reviewed=" "normalized lane failure never records reviewed="

  job=LIVE-CAP
  setup_job "$job"
  run_live "$job" 2 "$B" "$BIN/gate-cap" "$A"
  assert_rc 75 "$RUN_RC" "cap-hit live parent exits 75"
  meta="$SCRATCH/$job/grok-r2.meta"
  if wait_finished "$meta"; then pass "cap-hit live review finishes"; else fail "cap-hit live review finishes (no finished record)"; fi
  assert_file_has "$meta" "base=$A" "cap-hit dispatch records the full base"
  assert_file_not_has "$meta" "reviewed=" "cap-hit completion never records reviewed="

  job=LIVE-NORMALIZATION-FAIL
  setup_job "$job"
  run_live "$job" 2 "$B" "$BIN/gate-normalization-fail" "$A"
  assert_rc 0 "$RUN_RC" "normalization-failure live parent exits 0"
  meta="$SCRATCH/$job/grok-r2.meta"
  if wait_finished "$meta"; then pass "normalization-failure live review finishes"; else fail "normalization-failure live review finishes (no finished record)"; fi
  assert_file_has "$meta" "exit=80 lane_exit=0" "normalization failure records the final and lane exits"
  assert_file_not_has "$meta" "reviewed=" "normalization failure never records reviewed="
}

case_dry_read_only() {
  local job=DRY-READ-ONLY before="$TMP/before.tar" after="$TMP/after.tar"
  setup_job "$job"
  successful_meta "$job" 1 "$A"
  tar -cf "$before" -C "$SCRATCH" .
  run_dry "$job" 2 "$B" 0
  tar -cf "$after" -C "$SCRATCH" .
  assert_rc 0 "$RUN_RC" "dry-run with reviewed base exits 0"
  if cmp -s "$before" "$after"; then pass "dry-run leaves scratch byte-identical"; else fail "dry-run leaves scratch byte-identical (archive bytes differ)"; fi
}
case_two_dispatch_lines() {
  local job=TWO-DISPATCH
  setup_job "$job"

  # Multiple conflicting dispatch lines:
  # Dispatch 1 specifies head A, Dispatch 2 specifies head C.
  # Each dispatch is followed by its corresponding completed review line.
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:00:00Z\nfinished=2026-10-11T00:01:00Z exit=0 lane_exit=0 reviewed=%s\nid=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:02:00Z\nfinished=2026-10-11T00:03:00Z exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" \
    "$job" "$REPO" "$PR" "$D" "$C" "$C" \
    > "$SCRATCH/$job/grok-r1.meta"

  # 1. PR body explicitly names the first dispatch line (head A).
  printf '## Scope\nDelta based on %s\n' "$A" > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "two-dispatch: PR body naming first dispatch line succeeds"
  assert_has "$RUN_OUT" "DELTA_RANGE=$A..$B" \
    "two-dispatch: delta is based on the first dispatch line named by PR body"

  # 2. PR body explicitly names the second dispatch line (head C).
  printf '## Scope\nDelta based on %s\n' "$C" > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "two-dispatch: PR body naming second dispatch line succeeds"
  assert_has "$RUN_OUT" "DELTA_RANGE=$C..$B" \
    "two-dispatch: delta is based on the second dispatch line named by PR body"

  # 3. Two conflicting dispatch lines when PR body names neither -> refuse.
  printf '## Scope\nNo dispatch named\n' > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "two-dispatch: conflicting lines with unnamed PR body refuses"
  assert_has "$RUN_ERR" "reviewed_base_conflict" \
    "two-dispatch: unnamed conflicting lines error names reviewed_base_conflict"

  # 4. Two conflicting dispatch lines when PR body names both -> refuse.
  printf '## Scope\nBoth %s and %s\n' "$A" "$C" > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "two-dispatch: PR body naming both conflicting lines refuses"
  assert_has "$RUN_ERR" "reviewed_base_conflict" \
    "two-dispatch: multiple named conflicting lines error names reviewed_base_conflict"

  # 5. Deterministic fallback: two non-conflicting dispatch lines (agree on head A),
  # PR body names neither -> falls back deterministically to the last line.
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:00:00Z\nid=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:02:00Z\nfinished=2026-10-11T00:03:00Z exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$D" "$A" \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" \
    > "$SCRATCH/$job/grok-r1.meta"
  printf '## Scope\nNo dispatch named\n' > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "two-dispatch: non-conflicting lines fallback succeeds"
  assert_has "$RUN_OUT" "DELTA_RANGE=$A..$B" \
    "two-dispatch: non-conflicting lines fall back to last line"

  # 6. Finding 1: 8-character and 40-character abbreviations select the right line.
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:00:00Z\nfinished=2026-10-11T00:01:00Z exit=0 lane_exit=0 reviewed=%s\nid=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:02:00Z\nfinished=2026-10-11T00:03:00Z exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" \
    "$job" "$REPO" "$PR" "$D" "$C" "$C" \
    > "$SCRATCH/$job/grok-r1.meta"
  # 8-char abbreviation of head A:
  printf '## Scope\nDelta based on %s\n' "${A:0:8}" > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "two-dispatch: 8-char abbreviation selects first line"
  assert_has "$RUN_OUT" "DELTA_RANGE=$A..$B" \
    "two-dispatch: delta is based on the first line named by 8-char abbreviation"

  # 40-char abbreviation of head C:
  printf '## Scope\nDelta based on %s\n' "$C" > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "two-dispatch: 40-char abbreviation selects second line"
  assert_has "$RUN_OUT" "DELTA_RANGE=$C..$B" \
    "two-dispatch: delta is based on the second line named by 40-char abbreviation"

  # 7. Finding 2: verbatim first line selects first line even when a later line shares its head and failed.
  local disp1="id=$job repo=$REPO pr=$PR round=1 base=$D head=$A started=2026-10-11T00:00:00Z"
  local disp2="id=$job repo=$REPO pr=$PR round=1 base=$D head=$A started=2026-10-11T00:02:00Z"
  printf '%s\nfinished=2026-10-11T00:01:00Z exit=0 lane_exit=0 reviewed=%s\n%s\nfinished=2026-10-11T00:03:00Z exit=1 lane_exit=1\n' \
    "$disp1" "$A" "$disp2" \
    > "$SCRATCH/$job/grok-r1.meta"
  printf '## Scope\n%s\n' "$disp1" > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "two-dispatch: verbatim first line succeeds despite later failed line with same head"
  assert_has "$RUN_OUT" "DELTA_RANGE=$A..$B" \
    "two-dispatch: verbatim first line selects first line"

  # 7b. Do 1: two same-head lines with different outcomes, both quoted verbatim -> refuses.
  local disp_same1="id=$job repo=$REPO pr=$PR round=1 base=$D head=$A started=2026-10-11T00:00:00Z"
  local disp_same2="id=$job repo=$REPO pr=$PR round=1 base=$D head=$A started=2026-10-11T00:02:00Z"
  printf '%s\nfinished=2026-10-11T00:01:00Z exit=1 lane_exit=1\n%s\nfinished=2026-10-11T00:03:00Z exit=0 lane_exit=0 reviewed=%s\n' \
    "$disp_same1" "$disp_same2" "$A" \
    > "$SCRATCH/$job/grok-r1.meta"
  printf '## Scope\n%s\n\n%s\n' "$disp_same1" "$disp_same2" > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "two-dispatch: two same-head lines both quoted verbatim refuses"
  assert_has "$RUN_ERR" "reviewed_base_conflict" \
    "two-dispatch: two same-head lines error names reviewed_base_conflict"

  # 8. Finding 5: 7-digit unrelated number does not select.
  # Two conflicting dispatch lines with heads C and D:
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:00:00Z\nfinished=2026-10-11T00:01:00Z exit=0 lane_exit=0 reviewed=%s\nid=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:02:00Z\nfinished=2026-10-11T00:03:00Z exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$A" "$C" "$C" \
    "$job" "$REPO" "$PR" "$A" "$D" "$D" \
    > "$SCRATCH/$job/grok-r1.meta"
  printf '## Scope\nissue 1111111\n' > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "two-dispatch: 7-digit unrelated number does not select"
  assert_has "$RUN_ERR" "reviewed_base_conflict" \
    "two-dispatch: unrelated number error names reviewed_base_conflict"

  # 8b. Do 2: heads 11111... and 33333... with PR body "issue 1111111" does not name a line
  # (minimum token length 8 ensures 7-digit issue numbers cannot name a dispatch).
  local H1="1111111111111111111111111111111111111111"
  local H2="3333333333333333333333333333333333333333"
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:00:00Z\nfinished=2026-10-11T00:01:00Z exit=0 lane_exit=0 reviewed=%s\nid=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:02:00Z\nfinished=2026-10-11T00:03:00Z exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$D" "$H1" "$H1" \
    "$job" "$REPO" "$PR" "$D" "$H2" "$H2" \
    > "$SCRATCH/$job/grok-r1.meta"
  printf '## Scope\nissue 1111111\n' > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "two-dispatch: issue 1111111 does not name dispatch line with head 1111111..."
  assert_has "$RUN_ERR" "reviewed_base_conflict" \
    "two-dispatch: issue 1111111 error names reviewed_base_conflict"

  # 8c. Do 2: 7-char token (one shorter than minimum 8) does not name line (kills minimum-length mutant).
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:00:00Z\nfinished=2026-10-11T00:01:00Z exit=0 lane_exit=0 reviewed=%s\nid=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:02:00Z\nfinished=2026-10-11T00:03:00Z exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" \
    "$job" "$REPO" "$PR" "$D" "$C" "$C" \
    > "$SCRATCH/$job/grok-r1.meta"
  printf '## Scope\nDelta based on %s\n' "${A:0:7}" > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "two-dispatch: 7-char token (one shorter than minimum) does not name line"
  assert_has "$RUN_ERR" "reviewed_base_conflict" \
    "two-dispatch: 7-char token error names reviewed_base_conflict"

  # 9. Mutant kill for same-head fallback: last->first.
  # Two dispatch lines agree on head A; first line failed, second line succeeded.
  # Unnamed PR body must fall back to the last line (second line, successful).
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:00:00Z\nfinished=2026-10-11T00:01:00Z exit=1 lane_exit=1\nid=%s repo=%s pr=%s round=1 base=%s head=%s started=2026-10-11T00:02:00Z\nfinished=2026-10-11T00:03:00Z exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$D" "$A" \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" \
    > "$SCRATCH/$job/grok-r1.meta"
  printf '## Scope\nNo dispatch named\n' > "$SCRATCH/$job/pr-body.md"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "two-dispatch: same-head fallback selects last line over earlier failed line"
  assert_has "$RUN_OUT" "DELTA_RANGE=$A..$B" \
    "two-dispatch: same-head fallback uses last line reviewed base"
}

case_single_dispatch_compat() {
  local job=SINGLE-DISPATCH-COMPAT
  setup_job "$job"

  # 1. pid= first before single dispatch line refuses (matches main's behaviour)
  printf 'pid=123\nid=%s repo=%s pr=%s round=1 base=%s head=%s\nfinished=x exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" > "$SCRATCH/$job/grok-r1.meta"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "single-dispatch: pid= first refuses"
  assert_has "$RUN_ERR" "reviewed_base_mismatch" "single-dispatch: pid= first names mismatch"

  # 2. finished= first before single dispatch line refuses (matches main's behaviour)
  printf 'finished=x exit=0 lane_exit=0 reviewed=%s\nid=%s repo=%s pr=%s round=1 base=%s head=%s\n' \
    "$A" "$job" "$REPO" "$PR" "$D" "$A" > "$SCRATCH/$job/grok-r1.meta"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 1 "$RUN_RC" "single-dispatch: finished= first refuses"
  assert_has "$RUN_ERR" "reviewed_base_mismatch" "single-dispatch: finished= first names mismatch"

  # 3. Stray line after single dispatch line is accepted (matches main's behaviour)
  printf 'id=%s repo=%s pr=%s round=1 base=%s head=%s\n# stray comment or garbage line\nfinished=x exit=0 lane_exit=0 reviewed=%s\n' \
    "$job" "$REPO" "$PR" "$D" "$A" "$A" > "$SCRATCH/$job/grok-r1.meta"
  : > "$SHIM_LOG"
  run_dry "$job" 2 "$B" 0
  assert_rc 0 "$RUN_RC" "single-dispatch: stray line after dispatch is accepted"
  assert_has "$RUN_OUT" "DELTA_RANGE=$A..$B" "single-dispatch: stray line resolves reviewed base"
}

run_case() {
  local name=$1 fn=$2
  if [ "${1:-}" = "" ]; then return; fi
  if [ "$SELECTED" = all ] || [ "$SELECTED" = "$name" ]; then
    RAN=$((RAN + 1))
    "$fn"
  fi
}

SELECTED=${1:-all}
run_case round-reuse case_round_reuse
run_case metadata-binding case_metadata_binding
run_case last-finished case_last_finished
run_case multi-commit case_multi_commit
run_case failed-review case_failed_review
run_case unsuccessful-previous case_unsuccessful_previous
run_case missing-malformed case_missing_malformed
run_case round-one case_round_one
run_case override case_override
run_case empty-override case_empty_override
run_case distinct case_distinct
run_case ancestor case_ancestor
run_case recording case_recording
run_case dry-read-only case_dry_read_only
run_case two-dispatch case_two_dispatch_lines
run_case single-dispatch-compat case_single_dispatch_compat

if [ "$RAN" -eq 0 ]; then
  printf 'FAIL: unknown test section [%s]\n' "$SELECTED"
  exit 2
fi
if [ "$FAILURES" -ne 0 ]; then
  printf '%s TEST(S) FAILED\n' "$FAILURES"
  exit 1
fi
printf 'ALL TESTS PASSED\n'
