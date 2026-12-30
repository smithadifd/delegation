#!/usr/bin/env bash
# test-roll-post-fix.sh — --dry-run plan plus live-path checks of
# scripts/roll-post-fix.sh via PATH shims; never a live gh/omp/git.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SCRIPT="${ROLL_POST_FIX_UNDER_TEST:-$ROOT/scripts/roll-post-fix.sh}"
COMPLETED_FIXTURE="$HERE/fixtures/lane-result-completed.jsonl"
MODEL="xai-oauth/grok-4.7"
unset ROLL_MODEL ROLL_THINKING
REAL_PYTHON3=$(command -v python3)
REAL_GIT=$(command -v git)
export REAL_GIT
TMP="$(mktemp -d "${TMPDIR:-/tmp}/test-roll-post-fix.XXXXXX")"
TMP="$(cd "$TMP" && pwd -P)"
cleanup() { [ ! -d "$TMP" ] || find "$TMP" -depth -delete; }
trap cleanup EXIT

FAILURES=0
pass() { echo "PASS: $1"; }
fail() { echo "FAIL: $1"; FAILURES=$((FAILURES + 1)); }
assert_rc() { local want="$1" got="$2" label="$3"; if [ "$want" -eq "$got" ]; then pass "$label"; else fail "$label (wanted $want, got $got)"; fi; }
assert_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) pass "$label" ;; *) fail "$label (missing [$needle] in [$text])" ;; esac; }
assert_not_has() { local text="$1" needle="$2" label="$3"; case "$text" in *"$needle"*) fail "$label (unexpected [$needle] in [$text])" ;; *) pass "$label" ;; esac; }
assert_eq() { local want="$1" got="$2" label="$3"; if [ "$want" = "$got" ]; then pass "$label"; else fail "$label (wanted [$want], got [$got])"; fi; }

HOME="$TMP/home"
mkdir -p "$HOME"
# The guard asks the declared engine about the non-Claude model: declare a scratch
# engine under a sandbox config home. The git stand-ins forward its three read forms.
export XDG_CONFIG_HOME="$TMP/xdg"
python3 "$ROOT/scripts/lanes/tests/usage_engine_setup.py" "$TMP/engine" "$XDG_CONFIG_HOME"
POOL_TEST_ENGINE_REPO="$(cd "$TMP/engine" && pwd -P)"
POOL_TEST_REAL_GIT="$(command -v git)"
export POOL_TEST_ENGINE_REPO POOL_TEST_REAL_GIT
BIN="$TMP/bin"
mkdir -p "$BIN"
SHIM_LOG="$TMP/shim.log"
: > "$SHIM_LOG"
for cmd in gh omp git; do
  cat > "$BIN/$cmd" <<EOF
#!/usr/bin/env bash
printf '%s\n' "$cmd \$*" >> "$SHIM_LOG"
echo "shim: unexpected live call: $cmd" >&2
exit 97
EOF
  chmod +x "$BIN/$cmd"
done
cat > "$BIN/git" <<EOF
#!/usr/bin/env bash
if [ "\${1:-}" = -C ] && [ "\${2:-}" = "\${ENGINE_REPO:-}" ]; then
  exec "\${REAL_GIT:?}" "\$@"
fi
exec "$BIN/git-shim" "\$@"
EOF
chmod +x "$BIN/git"

SCRATCH="$TMP/scratch"
JOB=JOB1
ROUND=2
PR=42
REPO=owner/repo
mkdir -p "$SCRATCH/$JOB/worktree"
printf '%s\n' "$PR" > "$SCRATCH/$JOB/pr-number.txt"
printf 'body\n' > "$SCRATCH/$JOB/pr-body.md"
printf '%s\n' 'FIX-DC3: prior finding fixture' > "$SCRATCH/$JOB/findings-r1.md"

MISSING_JOB=JOB-MISSING-FINDINGS
mkdir -p "$SCRATCH/$MISSING_JOB/worktree"
printf '%s\n' "$PR" > "$SCRATCH/$MISSING_JOB/pr-number.txt"
printf 'body\n' > "$SCRATCH/$MISSING_JOB/pr-body.md"
EMPTY_JOB=JOB-EMPTY-FINDINGS
mkdir -p "$SCRATCH/$EMPTY_JOB/worktree"
printf '%s\n' "$PR" > "$SCRATCH/$EMPTY_JOB/pr-number.txt"
printf 'body\n' > "$SCRATCH/$EMPTY_JOB/pr-body.md"
: > "$SCRATCH/$EMPTY_JOB/findings-r1.md"
BEFORE=$(find "$SCRATCH" -print | sort)

FORM_A="$ROOT/skills/orchestrate/references/second-harness-builder-form.md"
FORM_B="$ROOT/skills/orchestrate/references/codex-exec-form.md"
GROK_FORM="$ROOT/skills/orchestrate/references/grok-review-form.md"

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
    case " $* " in
      *" HEAD "*) printf '%s\n' 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' ;;
      *) printf '%s\n' 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb' ;;
    esac
    ;;
  diff)
    printf '%s\n' 'diff --git a/example.txt b/example.txt' '+inline delta fixture'
    ;;
  merge-base)
    exit 0
    ;;
  *)
    echo "shim git: unexpected dry-run call [$*]" >&2
    exit 97
    ;;
esac
GITEOF
chmod +x "$BIN/git-shim"

# Grok no-tools reviews reject high thinking case-insensitively before reading
# or mutating inputs.
: > "$SHIM_LOG"
rc=0
ROLL_MODEL="$MODEL" ROLL_THINKING=HIGH PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" \
  "$SCRIPT" --dry-run --scratch "$SCRATCH" --repo "$REPO" "$JOB" "$ROUND" \
  >"$TMP/high-thinking.out" 2>"$TMP/high-thinking.err" || rc=$?
assert_rc 2 "$rc" "Grok no-tools review with HIGH thinking exits 2"
assert_eq "roll_post_fix_grok_high_no_tools" "$(cat "$TMP/high-thinking.err")" \
  "Grok no-tools review with HIGH thinking names refusal"
assert_eq "" "$(cat "$SHIM_LOG")" \
  "Grok no-tools HIGH-thinking refusal runs before Git or OMP"

# The engine under this suite is made up. The cases here hold only what
# roll-post-fix does with an engine's answer; what a shipped adapter answers is
# held by that adapter's own tests.
write_stand_in_engine() {
  mkdir -p "$1" || return 1
  cat > "$1/engine.py" <<'PYEOF' || return 1
"""A made-up engine: every name and default here is invented."""
import os


class DomainRefusal(ValueError):
    def __init__(self, token, detail):
        self.token, self.detail = token, detail
        super().__init__(f"{token}: {detail}")


QUEUED_BUILD_MODEL = "made-up/model-one"
QUEUED_BUILD_HOOK = os.path.join(os.path.expanduser("~"), ".claude", "hooks", "destructive-command-guard.omp-hook.mjs")


def _selector(request):
    provider, _, model = request["selector"].partition("/")
    return {"drivable": bool(model), "provider": provider if model else None, "model": model or None}


def call(entry, operation, request):
    if (entry, operation) == ("M", "surfaces"):
        return {"surfaces": ["workbench"], "driving_surface": "workbench"}
    if (entry, operation) == ("M", "selector"):
        return _selector(request)
    if (entry, operation) == ("M", "identity"):
        return {"family": "made-up", "provider": None}
    if (entry, operation) != ("A", "launch") or request["form"] != "delta-check":
        raise DomainRefusal("lane_engine_request_invalid", "the stand-in engine does not answer this")
    model = request["model"] or QUEUED_BUILD_MODEL
    hook = request["hook_path"] or QUEUED_BUILD_HOOK
    thinking = request["thinking"] or "steady"
    return {"wrapper": [], "requires": [], "config_text": None, "harness": None, "retry_match": None,
            "agent": ["omp", "-p", "--model", model, "--hook", hook, "--thinking=" + thinking,
                      "--no-tools", "--no-session", "--mode", "json"],
            "model": model, "hook_path": hook, "thinking": thinking, "pool": "made-up-pool", "pool_cap": "2",
            "label": "kind=review(omp -p --no-tools --mode json)"}
PYEOF
  cat > "$1/adapter.json" <<'JSONEOF' || return 1
{"version": 1, "dependencies": ["engine.py", "model-policy.json"], "entries": {
  "A": {"version": 1, "implementation": "engine.py", "operations": ["launch"]},
  "M": {"version": 1, "implementation": "engine.py",
        "operations": ["surfaces", "selector", "identity", "catalog", "catalog_decode"]},
  "C": {}, "G": {}, "P": {}, "Q": {}, "R": {}, "U": {}, "X": {}}}
JSONEOF
  # scripts/lane_engine_identity.py accepts one policy file, by its digest, so
  # this one cannot be made up. It is the lanes part's own test copy.
  cp "$ROOT/scripts/tests/fixtures/lanes-engine/model-policy.json" "$1/" || return 1
}
ENGINE_SOURCE="$TMP/stand-in-engine"
write_stand_in_engine "$ENGINE_SOURCE" || { echo "FAIL: stand-in engine could not be written"; exit 1; }

make_engine_fixture() {
  local base repo xdg revision source_dir name
  base=$(cd "$1" && pwd -P) || return 1
  source_dir="$2"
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
ENGINE_XDG=$(make_engine_fixture "$TMP" "$ENGINE_SOURCE") || { echo "FAIL: engine fixture could not be built"; exit 1; }
ENGINE_REPO=$(cat "$TMP/engine-repo-path")
export ENGINE_REPO
export XDG_CONFIG_HOME="$ENGINE_XDG"

# engine_says <model or empty> <field>: the declared engine's own delta-check
# answer, asked with no other default filled in.
engine_says() {
  "$REAL_PYTHON3" -I -c '
import json, subprocess, sys
facade, model, field = sys.argv[1:]
request = dict.fromkeys(("thinking", "wrapper_cwd", "config_path", "background_threshold_ms",
                         "hook_path", "output_schema", "result_path"))
request.update(form="delta-check", model=model or None, cwd="/", roots=[])
answer = subprocess.check_output([sys.executable, "-I", facade, "engine", "A", "launch",
                                  "--request-json", json.dumps(request)])
print(json.loads(answer)[field])
' "$ROOT/scripts/lane_engine_identity.py" "$1" "$2"
}
ANSWERED_MODEL=$(engine_says "" model)
ANSWERED_THINKING=$(engine_says "" thinking)
ANSWERED_POOL=$(engine_says "" pool)
ANSWERED_CAP=$(engine_says "" pool_cap)

rc=0
out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" 2>"$TMP/err") || rc=$?
assert_rc 0 "$rc" "dry-run exits 0"
assert_has "$out" "DRY-RUN" "dry-run prefixes planned commands"
assert_has "$out" "push -q origin HEAD" "dry-run plans git push"
assert_has "$out" "gh pr ready $PR --repo $REPO --undo" "dry-run prints the ready-undo line"
assert_has "$out" "gh pr edit $PR --repo $REPO --remove-label ci:full" "dry-run removes the full-CI label before push"
assert_has "$out" "pr_body_edit.py" "dry-run names pr_body_edit.py"
assert_has "$out" "--body-file" "dry-run syncs the PR body from a file"
assert_has "$out" "pool-gate.sh" "dry-run names pool-gate.sh"
assert_has "$out" "--wait" "dry-run passes --wait to pool-gate"
assert_has "$out" "omp -p" "dry-run plans omp -p"
assert_has "$out" "--no-tools" "dry-run plans a no-tools review"
assert_has "$out" "--model" "dry-run pins --model"
assert_has "$out" "--model $ANSWERED_MODEL " "dry-run default model is the engine's answer"
assert_has "$out" "--thinking=$ANSWERED_THINKING " "dry-run default thinking is the engine's answer"
assert_has "$out" " $ANSWERED_POOL --cap $ANSWERED_CAP " "dry-run pool and cap are the engine's answer"
assert_has "$out" "$FORM_A" "dry-run brief points at second-harness-builder-form.md"
# The path alone does not prove the brief is useful: read the file the output names.
named_form=${out#*DRY-RUN recheck brief * points at }
named_form=${named_form%% and *}
for form_line in 'grok -p "<brief>" --output-format json' 'codex sandbox -C "$worktree" --permission-profile lane' \
  '- **Refuse if `<worktree>/.mcp.json` exists.**'; do
  if grep -qF -- "$form_line" "$named_form"; then
    pass "the form the brief names holds [$form_line]"
  else
    fail "the form the brief names holds [$form_line] (not in [$named_form])"
  fi
done
assert_has "$out" "$FORM_B" "dry-run brief points at codex-exec-form.md"
assert_has "$out" "recheck-r${ROUND}.md" "dry-run names the recheck brief path"
delta_prompt=${out#*DRY-RUN grok-delta prompt follows$'\n'}
assert_not_has "$delta_prompt" "$GROK_FORM" "dry-run no-tools prompt has no absolute form pointer"
assert_not_has "$delta_prompt" "Follow the pinned form at" "dry-run no-tools prompt has no file-reading instruction"
assert_has "$delta_prompt" "## FINDINGS" "dry-run no-tools prompt inlines findings grammar"
assert_has "$delta_prompt" "## VERDICT" "dry-run no-tools prompt inlines verdict grammar"
# The grok-notools adapter refuses a return whose last non-blank line is not
# its INTERVAL record, so the shape ends with one and the prompt says so.
assert_has "$delta_prompt" $'<cleared|flagged> — <one sentence>\n\nINTERVAL: none\n' "dry-run no-tools prompt shape ends with the INTERVAL record"
assert_has "$delta_prompt" "The last non-blank line of the return is its INTERVAL record, with nothing after it" "dry-run no-tools prompt asks for the INTERVAL record last"
assert_has "$delta_prompt" "\`INTERVAL: from <start event>, <start source> to <end event>, <end source> = <duration>\`" "dry-run no-tools prompt gives the measured INTERVAL form"
assert_has "$delta_prompt" "FIX-DC3: prior finding fixture" "dry-run no-tools prompt inlines prior findings"
assert_has "$delta_prompt" "+inline delta fixture" "dry-run no-tools prompt inlines delta diff"
assert_not_has "$(cat "$SHIM_LOG")" " push " "dry-run never invokes mutating git"
assert_not_has "$(cat "$SHIM_LOG")" "gh " "dry-run never invokes gh"
assert_not_has "$(cat "$SHIM_LOG")" "omp " "dry-run never invokes omp"
AFTER=$(find "$SCRATCH" -print | sort)
assert_eq "$BEFORE" "$AFTER" "dry-run writes nothing under scratch"

# A deliberately different engine answer proves there is no launcher fallback.
# Re-pin only the scratch adapter; its declaration remains the verification boundary.
engine_answer() {
  "$REAL_PYTHON3" - "$ENGINE_SOURCE/engine.py" "$ENGINE_REPO" "$ENGINE_XDG" "$1" "${2:-}" <<'PY'
import json, os, pathlib, subprocess, sys
source, repo, xdg, edit, defaults = sys.argv[1:]
repo = pathlib.Path(repo)
text = pathlib.Path(source).read_text()
text += '\n' + defaults
text += '\n_original_call = call\ndef call(entry, operation, request):\n'
text += '    response = _original_call(entry, operation, request)\n'
text += '    if (entry, operation) == ("A", "launch"):\n'
text += '        ' + edit + '\n    return response\n'
(repo / 'engine.py').write_text(text)
env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
def git(*args):
    return subprocess.check_output([os.environ['REAL_GIT'], '-C', str(repo), *args], env=env, text=True).strip()
git('add', 'engine.py')
git('-c', 'user.name=engine-fixture', '-c', 'user.email=engine-fixture@example.invalid',
    'commit', '-qm', 'Pin the launch answer')
declaration = pathlib.Path(xdg) / 'harness-core/second-family-engine.json'
data = json.loads(declaration.read_text())
data['revision'] = git('rev-parse', 'HEAD')
declaration.write_text(json.dumps(data))
PY
}
ANSWER_HOOK="$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs"
CALLER_HOOK="$ANSWER_HOOK"
engine_answer pass "QUEUED_BUILD_MODEL = 'openai-codex/gpt-6.1-sol'
QUEUED_BUILD_HOOK = '$ANSWER_HOOK'"
for override in none model hook thinking all; do
  rc=0
  args=()
  expected_model=openai-codex/gpt-6.1-sol
  expected_hook="$ANSWER_HOOK"
  expected_thinking=$(engine_says "" thinking)
  case "$override" in
    model) args+=(ROLL_MODEL="$MODEL"); expected_model="$MODEL"; expected_thinking=$(engine_says "$MODEL" thinking) ;;
    hook) args+=(ROLL_HOOK="$CALLER_HOOK"); expected_hook="$CALLER_HOOK" ;;
    thinking) args+=(ROLL_THINKING=low); expected_thinking=low ;;
    all) args+=(ROLL_MODEL="$MODEL" ROLL_HOOK="$CALLER_HOOK" ROLL_THINKING=low)
         expected_model="$MODEL"; expected_hook="$CALLER_HOOK"; expected_thinking=low ;;
  esac
  answer_out=$(env "${args[@]}" PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run \
    --scratch "$SCRATCH" --repo "$REPO" --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb \
    "$JOB" "$ROUND" 2>"$TMP/answer-$override.err") || rc=$?
  assert_rc 0 "$rc" "$override override accepts the engine answer"
  assert_has "$answer_out" "--model $expected_model" "$override override binds model independently"
  assert_has "$answer_out" "--hook $expected_hook" "$override override binds hook independently"
  assert_has "$answer_out" "--thinking=$expected_thinking" "$override override binds thinking independently"
done
cp "$ANSWER_HOOK" "$TMP/other.mjs"
rc=0
ROLL_HOOK="$TMP/other.mjs" PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run \
  --scratch "$SCRATCH" --repo "$REPO" --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb \
  "$JOB" "$ROUND" >"$TMP/other.out" 2>"$TMP/other.err" || rc=$?
assert_rc 2 "$rc" "alternate caller hook refuses on dry run"
assert_has "$(cat "$TMP/other.err")" "lane_engine_guard_unverified" "alternate caller hook names refusal"
for field in model hook_path thinking; do
  engine_answer "response['$field'] = None"
  rc=0
  : > "$SHIM_LOG"
  refused_out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" \
    --scratch "$SCRATCH" --repo "$REPO" "$JOB" "$ROUND" 2>"$TMP/answer-missing.err") || rc=$?
  token_field="$field"
  [ "$field" != hook_path ] || token_field=hook
  assert_rc 2 "$rc" "missing answered $field refuses"
  assert_has "$(cat "$TMP/answer-missing.err")" "lane_engine_default_${token_field}_missing" \
    "missing answered $field names refusal"
  assert_eq "" "$(cat "$SHIM_LOG")" "missing answered $field writes nothing remotely"
  assert_eq "$BEFORE" "$(find "$SCRATCH" -print | sort)" "missing answered $field writes nothing locally"
done
for field in model hook_path thinking; do
  engine_answer "response['$field'] = 'two words'"
  rc=0
  : > "$SHIM_LOG"
  PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" \
    --scratch "$SCRATCH" --repo "$REPO" "$JOB" "$ROUND" \
    >"$TMP/answer-invalid.out" 2>"$TMP/answer-invalid.err" || rc=$?
  assert_rc 2 "$rc" "malformed answered $field refuses"
  assert_has "$(cat "$TMP/answer-invalid.err")" "lane_engine_response_invalid" "malformed answered $field names refusal"
  assert_eq "" "$(cat "$SHIM_LOG")" "malformed answered $field writes nothing remotely"
  assert_eq "$BEFORE" "$(find "$SCRATCH" -print | sort)" "malformed answered $field writes nothing locally"
done

# An empty caller model requests the engine default, just like an unset one.
# The pinned engine refuses this model only on selection, not on launch.
# Both answered forms must refuse exactly as an explicitly supplied id does.
engine_answer pass "QUEUED_BUILD_MODEL = 'openai-codex/unavailable'
QUEUED_BUILD_HOOK = '$ANSWER_HOOK'
_original_selector = _selector
def _selector(request):
    if request['selector'] == QUEUED_BUILD_MODEL:
        raise DomainRefusal('lane_engine_request_invalid', 'model is unavailable')
    return _original_selector(request)"
for model_input in supplied unset empty; do
  args=()
  case "$model_input" in
    supplied) args+=(ROLL_MODEL=openai-codex/unavailable) ;;
    empty) args+=(ROLL_MODEL=) ;;
  esac
  : > "$SHIM_LOG"
  rc=0
  env "${args[@]}" PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" \
    --scratch "$SCRATCH" --repo "$REPO" "$JOB" "$ROUND" \
    >"$TMP/selection-$model_input.out" 2>"$TMP/selection-$model_input.err" || rc=$?
  assert_rc 2 "$rc" "$model_input ROLL_MODEL rejects refused engine model"
  assert_has "$(cat "$TMP/selection-$model_input.err")" "lane_engine_request_invalid: model is unavailable" \
    "$model_input ROLL_MODEL names selection refusal"
  assert_eq "" "$(cat "$SHIM_LOG")" "$model_input ROLL_MODEL refuses before Git or live action"
  assert_eq "$BEFORE" "$(find "$SCRATCH" ! -name '.env*' ! -name '*.pem' ! -name '*.key' ! -name review_receipts.py -print | sort)" \
    "$model_input ROLL_MODEL writes nothing locally"
done
engine_answer pass "QUEUED_BUILD_HOOK = '$TMP/missing-guard.mjs'"
: > "$SHIM_LOG"
rc=0
PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" \
  --scratch "$SCRATCH" --repo "$REPO" "$JOB" "$ROUND" \
  >"$TMP/answer-no-file.out" 2>"$TMP/answer-no-file.err" || rc=$?
assert_rc 2 "$rc" "answered hook must name a file"
assert_has "$(cat "$TMP/answer-no-file.err")" "lane_engine_guard_unverified" "answered hook file refusal is named"
assert_eq "" "$(cat "$SHIM_LOG")" "missing answered hook file writes nothing remotely"
assert_eq "$BEFORE" "$(find "$SCRATCH" -print | sort)" "missing answered hook file writes nothing locally"
engine_answer pass "QUEUED_BUILD_MODEL = '$MODEL'"
: > "$SHIM_LOG"
rc=0
ROLL_THINKING=HIGH PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" \
  --scratch "$SCRATCH" --repo "$REPO" "$JOB" "$ROUND" \
  >"$TMP/default-high.out" 2>"$TMP/default-high.err" || rc=$?
assert_rc 2 "$rc" "engine-selected Grok still refuses HIGH"
assert_eq "roll_post_fix_grok_high_no_tools" "$(cat "$TMP/default-high.err")" \
  "engine-selected Grok names the thinking refusal"
assert_eq "" "$(cat "$SHIM_LOG")" "engine-selected Grok HIGH writes nothing remotely"
assert_eq "$BEFORE" "$(find "$SCRATCH" -print | sort)" "engine-selected Grok HIGH writes nothing locally"

# With a named model the thinking default is still the engine's answer for it.
rc=0
non_grok_out=$(ROLL_MODEL=openai-codex/gpt-5.6-sol PATH="$BIN:$PATH" \
  SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" \
  2>"$TMP/non-grok-default.err") || rc=$?
assert_rc 0 "$rc" "non-Grok default-thinking dry-run exits 0"
assert_has "$non_grok_out" "--thinking=$(engine_says openai-codex/gpt-5.6-sol thinking) " \
  "non-Grok review keeps the engine's thinking default"

# A selected prior-findings file is required input to the no-tools review.
# Fail before emitting any review prompt rather than silently rendering an
# empty PRIOR FINDINGS section.
: > "$SHIM_LOG"
rc=0
missing_findings_out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run \
  --scratch "$SCRATCH" --repo "$REPO" --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb \
  "$MISSING_JOB" 3 2>"$TMP/missing-findings.err") || rc=$?
missing_findings_err=$(cat "$TMP/missing-findings.err")
assert_rc 2 "$rc" "missing selected prior findings exits 2"
assert_has "$missing_findings_err" "missing prior findings: $SCRATCH/$MISSING_JOB/findings-r1.md" \
  "missing selected prior findings names the required file"
assert_not_has "$missing_findings_out" "DRY-RUN grok-delta prompt follows" \
  "missing selected prior findings emits no review prompt"
assert_not_has "$(cat "$SHIM_LOG")" " push " \
  "missing selected prior findings never invokes mutating git"

# A zero-byte regular file is no more usable as required findings input than
# an absent file. Reject it before Git reads or any prompt/action output.
: > "$SHIM_LOG"
rc=0
empty_findings_out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run \
  --scratch "$SCRATCH" --repo "$REPO" --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb \
  "$EMPTY_JOB" 2 2>"$TMP/empty-findings.err") || rc=$?
empty_findings_err=$(cat "$TMP/empty-findings.err")
assert_rc 2 "$rc" "empty selected prior findings exits 2"
assert_has "$empty_findings_err" "empty prior findings: $SCRATCH/$EMPTY_JOB/findings-r1.md" \
  "empty selected prior findings names the invalid file"
assert_not_has "$empty_findings_out" "DRY-RUN grok-delta prompt follows" \
  "empty selected prior findings emits no review prompt"
assert_eq "" "$(cat "$SHIM_LOG")" \
  "empty selected prior findings performs no Git or live action"

# Round is untrusted input and reaches several arithmetic contexts. Its shape
# and bounded positive range must be established before any such evaluation.
: > "$SHIM_LOG"
rc=0
round_injection_marker="$TMP/ROUND_INJECTION"
injection_round='pos[$(printf ROUND_INJECTION > '"$round_injection_marker"')]'
round_injection_out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run \
  --scratch "$SCRATCH" --repo "$REPO" "$JOB" "$injection_round" \
  2>"$TMP/round-injection.err") || rc=$?
round_injection_err=$(cat "$TMP/round-injection.err")
assert_rc 2 "$rc" "arithmetic-injection round exits 2"
assert_has "$round_injection_err" "round must be an integer from 1 to 999999999" \
  "arithmetic-injection round reports the supported range"
assert_not_has "$round_injection_err" "ROUND_INJECTION" \
  "arithmetic-injection round does not execute its marker"
if [ -e "$round_injection_marker" ]; then
  fail "arithmetic-injection round creates no marker file"
else
  pass "arithmetic-injection round creates no marker file"
fi
assert_not_has "$round_injection_out" "DRY-RUN" \
  "arithmetic-injection round emits no action plan"
assert_eq "" "$(cat "$SHIM_LOG")" \
  "arithmetic-injection round performs no Git or live action"

# Without --since, malformed prior-round metadata cannot supply a successful
# reviewed head. Refuse instead of silently narrowing the delta to HEAD~1.
META_JOB=JOB-MALFORMED-META
mkdir -p "$SCRATCH/$META_JOB/worktree"
printf '%s\n' "$PR" > "$SCRATCH/$META_JOB/pr-number.txt"
printf 'body\n' > "$SCRATCH/$META_JOB/pr-body.md"
printf '%s\n' 'FIX-META: prior finding fixture' > "$SCRATCH/$META_JOB/findings-r1.md"
printf '%s\n' 'malformed metadata without a reviewed field' > "$SCRATCH/$META_JOB/grok-r1.meta"
: > "$SHIM_LOG"
rc=0
malformed_meta_out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run \
  --scratch "$SCRATCH" --repo "$REPO" "$META_JOB" "$ROUND" \
  2>"$TMP/malformed-meta.err") || rc=$?
malformed_meta_err=$(cat "$TMP/malformed-meta.err")
assert_rc 1 "$rc" "malformed prior-round metadata refuses"
assert_has "$malformed_meta_err" "reviewed_base_missing" \
  "malformed prior-round metadata names the missing reviewed base"
assert_not_has "$malformed_meta_out" "DRY-RUN grok-delta prompt follows" \
  "malformed prior-round metadata launches no review prompt"
assert_not_has "$(cat "$SHIM_LOG")" "HEAD~1" \
  "malformed prior-round metadata never probes HEAD~1"

# Round 1 has no preceding successful review and therefore also refuses
# without an explicit --since, even when HEAD is a root commit.
ROOT_JOB=JOB-ROOT-COMMIT
mkdir -p "$SCRATCH/$ROOT_JOB/worktree"
printf '%s\n' "$PR" > "$SCRATCH/$ROOT_JOB/pr-number.txt"
printf 'body\n' > "$SCRATCH/$ROOT_JOB/pr-body.md"
printf '%s\n' 'FIX-ROOT: prior finding fixture' > "$SCRATCH/$ROOT_JOB/findings-r1.md"
: > "$SHIM_LOG"
rc=0
root_out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run \
  --scratch "$SCRATCH" --repo "$REPO" "$ROOT_JOB" 1 2>"$TMP/root.err") || rc=$?
root_err=$(cat "$TMP/root.err")
assert_rc 1 "$rc" "round 1 without --since refuses"
assert_has "$root_err" "reviewed_base_missing" \
  "round 1 without --since names the missing reviewed base"
assert_not_has "$root_out" "DRY-RUN grok-delta prompt follows" \
  "round 1 without --since launches no review prompt"
assert_not_has "$(cat "$SHIM_LOG")" "diff-tree" \
  "round 1 without --since never renders a root diff"

# A dry run renders the real delta prompt. It therefore reads the worktree
# through Git and fails rather than fabricating a preview when Git cannot read
# the worktree.
cat > "$BIN/git-shim" <<'GITEOF'
#!/usr/bin/env bash
# The engine verification's three read forms reach the real git, unlogged.
if [ "${1:-}" = -C ] && [ "${2:-}" = "${POOL_TEST_ENGINE_REPO:-}" ]; then
  case "${3:-} ${4:-}" in
    "rev-parse --show-toplevel"|"cat-file blob"|"cat-file -t") exec "$POOL_TEST_REAL_GIT" "$@" ;;
  esac
fi
printf '%s\n' "git $*" >> "$SHIM_LOG"
exit 1
GITEOF
chmod +x "$BIN/git-shim"

rc=0
git_failure_out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" 2>"$TMP/git-failure.err") || rc=$?
git_failure_err=$(cat "$TMP/git-failure.err")
assert_rc 1 "$rc" "dry-run fails when Git cannot read the worktree"
assert_has "$git_failure_err" "dry-run reads the worktree via git and can fail" \
  "dry-run discloses its Git-read failure contract"
assert_not_has "$git_failure_out" "DRY-RUN grok-delta prompt follows" \
  "dry-run does not print a fabricated prompt after Git failure"

# Revision resolution can succeed while reading the delta itself fails. Keep
# the complete prompt buffered so this branch has the same fail-closed output
# contract as an earlier Git read failure.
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
    case " $* " in
      *" HEAD "*) printf '%s\n' 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' ;;
      *) printf '%s\n' 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb' ;;
    esac
    ;;
  diff)
    exit 42
    ;;
  merge-base)
    exit 0
    ;;
  *)
    echo "shim git: unexpected dry-run call [$*]" >&2
    exit 97
    ;;
esac
GITEOF
chmod +x "$BIN/git-shim"

rc=0
diff_failure_out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" 2>"$TMP/diff-failure.err") || rc=$?
diff_failure_err=$(cat "$TMP/diff-failure.err")
assert_rc 1 "$rc" "dry-run fails when Git cannot read the delta"
assert_has "$diff_failure_err" "dry-run reads the worktree via git and can fail" \
  "dry-run discloses its delta-read failure contract"
assert_not_has "$diff_failure_out" "DRY-RUN grok-delta prompt follows" \
  "dry-run does not print a partial prompt after delta failure"

rc=0
help_out=$("$SCRIPT" -h 2>"$TMP/help.err") || rc=$?
assert_rc 0 "$rc" "-h exits 0"
assert_has "$help_out" "usage:" "-h prints usage"
assert_has "$help_out" $'Raw\nevents remain beside the envelope as `.events.jsonl`.' \
  "-h describes raw events without tool attribution"

# --- live path: fail-fast on a failed push (F4) ---


# gh shim for the live path: answers the draft-state read (default: draft),
# honors a GH_UNDO_RC override on the undo call, and fails any other gh call.
cat > "$BIN/gh" <<GHEOF
#!/usr/bin/env bash
printf '%s\n' "gh \$*" >> "$SHIM_LOG"
cmd="\$*"
if [[ "\$cmd" == *"--jq .isDraft"* ]]; then
  printf '%s\n' "\${GH_IS_DRAFT:-true}"
  exit 0
fi
if [[ "\$cmd" == *"label list"* && "\$cmd" == *"--json name"* ]]; then
  printf '%s\n' "\${GH_REPO_HAS_CI_FULL:-true}"
  exit "\${GH_REPO_LABEL_RC:-0}"
fi
if [[ "\$cmd" == *" pr view "* && "\$cmd" == *"--json isDraft"* ]]; then
  printf '{"isDraft": %s}\n' "\${GH_IS_DRAFT:-true}"
  exit 0
fi
if [[ "\$cmd" == *"pr ready"* && "\$cmd" == *"--undo"* ]]; then
  exit "\${GH_UNDO_RC:-0}"
fi
if [[ "\$cmd" == *"pr edit"* && "\$cmd" == *"--remove-label ci:full"* ]]; then
  exit "\${GH_REMOVE_RC:-0}"
fi
echo "shim gh: unexpected [\$cmd]" >&2
exit 97
GHEOF
chmod +x "$BIN/gh"

cat > "$BIN/git-shim" <<'GITEOF'
#!/usr/bin/env bash
# The engine verification's three read forms reach the real git, unlogged.
if [ "${1:-}" = -C ] && [ "${2:-}" = "${POOL_TEST_ENGINE_REPO:-}" ]; then
  case "${3:-} ${4:-}" in
    "rev-parse --show-toplevel"|"cat-file blob"|"cat-file -t") exec "$POOL_TEST_REAL_GIT" "$@" ;;
  esac
fi
printf '%s\n' "git $*" >> "$SHIM_LOG"
while [ $# -gt 0 ]; do
  case "$1" in
    -C) shift 2 ;;
    *) break ;;
  esac
done
case "${1:-}" in
  status)
    exit 0
    ;;
  rev-parse)
    shift
    target=""
    quiet=0
    while [ $# -gt 0 ]; do
      case "$1" in
        --verify|--quiet|-q) shift ;;
        *) target="$1"; shift ;;
      esac
    done
    case "$target" in
      HEAD)
        printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n'
        exit 0
        ;;
      HEAD~1)
        printf 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n'
        exit 0
        ;;
      *)
        printf '%s\n' "${target:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
        exit 0
        ;;
    esac
    ;;
  merge-base)
    exit 0
    ;;
  push)
    echo "remote rejected" >&2
    exit 1
    ;;
  *)
    echo "shim git: unexpected [$*]" >&2
    exit 97
    ;;
esac
GITEOF
chmod +x "$BIN/git-shim"

: > "$SHIM_LOG"
rc=0
pf_out=$(PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" 2>"$TMP/pf.err") || rc=$?
pf_err=$(cat "$TMP/pf.err")
assert_rc 1 "$rc" "F4 failed push exits 1"
assert_has "$pf_err" "git push failed" "F4 names the push failure"
if [ -f "$SCRATCH/$JOB/recheck-r$ROUND.md" ]; then
  fail "F4 failed push does not write recheck brief"
else
  pass "F4 failed push does not write recheck brief"
fi
if [ -f "$SCRATCH/$JOB/body-r$ROUND.md" ]; then
  fail "F4 failed push does not sync the PR body"
else
  pass "F4 failed push does not sync the PR body"
fi
assert_not_has "$(cat "$SHIM_LOG")" "--undo" "F4 draft PR never calls gh pr ready --undo"
label_reads=$(grep -c "gh label list --repo $REPO --json name --limit 1000" "$SHIM_LOG" || true)
assert_eq "1" "$label_reads" "F4 reads repository labels exactly once before push"
assert_has "$(cat "$SHIM_LOG")" "gh pr edit $PR --repo $REPO --remove-label ci:full" "defined ci:full label removal succeeds before push"
case "$(cat "$SHIM_LOG")" in
  *$'\nomp '*|*" omp "*) fail "F4 failed push never invokes omp" ;;
  *) pass "F4 failed push never invokes omp" ;;
esac

# A READY PR is returned to draft before the push: the shim sees
# `gh pr ready --undo` before any push attempt, and the (failing) push then
# still runs last.
: > "$SHIM_LOG"
GH_IS_DRAFT=false
export GH_IS_DRAFT
rc=0
undo_out=$(PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" 2>"$TMP/undo.err") || rc=$?
undo_err=$(cat "$TMP/undo.err")
assert_rc 1 "$rc" "READY PR returns to draft, push still fails"
assert_has "$undo_err" "git push failed" "ready-undo conversion reaches the push"
assert_has "$(cat "$SHIM_LOG")" "gh pr ready $PR --repo $REPO --undo" "READY PR records the undo call"
undo_ln=$(grep -n -- '--undo' "$SHIM_LOG" | head -1 | cut -d: -f1)
push_ln=$(grep -n -- ' push ' "$SHIM_LOG" | head -1 | cut -d: -f1)
if [ -n "$undo_ln" ] && [ -n "$push_ln" ] && [ "$undo_ln" -lt "$push_ln" ]; then
  pass "READY PR runs gh pr ready --undo before the push"
else
  fail "READY PR runs gh pr ready --undo before the push (undo_ln=$undo_ln push_ln=$push_ln)"
fi
unset GH_IS_DRAFT

# A failed conversion dies fail-closed before the push; no push may be
# recorded anywhere in the shim log.
: > "$SHIM_LOG"
GH_IS_DRAFT=false
GH_UNDO_RC=3
export GH_IS_DRAFT GH_UNDO_RC
rc=0
undo_fail_out=$(PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" 2>"$TMP/undo-fail.err") || rc=$?
undo_fail_err=$(cat "$TMP/undo-fail.err")
assert_rc 1 "$rc" "failed ready-undo exits nonzero"
assert_has "$undo_fail_err" "could not be returned to draft" "failed ready-undo names the fail-closed refusal"
assert_not_has "$(cat "$SHIM_LOG")" " push " "failed ready-undo never pushes"
unset GH_IS_DRAFT GH_UNDO_RC

# A repository without ci:full emits one named notice and continues to push.
: > "$SHIM_LOG"
GH_REPO_HAS_CI_FULL=false
export GH_REPO_HAS_CI_FULL
rc=0
PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" \
  >"$TMP/label-absent.out" 2>"$TMP/label-absent.err" || rc=$?
assert_rc 1 "$rc" "absent ci:full label still reaches the failing push"
assert_has "$(cat "$TMP/label-absent.err")" \
  "roll_post_fix_ci_label_absent: repository has no ci:full label; continuing without a label edit" \
  "absent ci:full label prints one named notice"
assert_has "$(cat "$SHIM_LOG")" " push " "absent ci:full label lets the fix push proceed"
assert_not_has "$(cat "$SHIM_LOG")" "--remove-label ci:full" \
  "absent ci:full label performs no label edit"
unset GH_REPO_HAS_CI_FULL

# A failed repository-label read is not equivalent to an absent label. Refuse
# before either editing the pull request or pushing the fix.
: > "$SHIM_LOG"
GH_REPO_LABEL_RC=4
export GH_REPO_LABEL_RC
rc=0
PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" \
  >"$TMP/label-read-fail.out" 2>"$TMP/label-read-fail.err" || rc=$?
assert_rc 1 "$rc" "failed repository-label read exits nonzero"
assert_has "$(cat "$TMP/label-read-fail.err")" \
  "could not read repository labels; refusing to push" \
  "failed repository-label read names the fail-closed refusal"
assert_not_has "$(cat "$SHIM_LOG")" " push " \
  "failed repository-label read never pushes"
assert_not_has "$(cat "$SHIM_LOG")" "--remove-label ci:full" \
  "failed repository-label read never edits the PR label"
unset GH_REPO_LABEL_RC

# gh's --jq contract is exactly true or false. Any other successful output is
# unresolved state and must stop before the push.
: > "$SHIM_LOG"
GH_REPO_HAS_CI_FULL=unknown
export GH_REPO_HAS_CI_FULL
rc=0
PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" \
  >"$TMP/label-invalid.out" 2>"$TMP/label-invalid.err" || rc=$?
assert_rc 1 "$rc" "invalid repository-label answer exits nonzero"
assert_has "$(cat "$TMP/label-invalid.err")" \
  "repository label query returned neither true nor false; refusing to push" \
  "invalid repository-label answer names the fail-closed refusal"
assert_not_has "$(cat "$SHIM_LOG")" " push " \
  "invalid repository-label answer never pushes"
assert_not_has "$(cat "$SHIM_LOG")" "--remove-label ci:full" \
  "invalid repository-label answer never edits the PR label"
unset GH_REPO_HAS_CI_FULL

# Label removal for a defined ci:full label is fail-closed before any push.
: > "$SHIM_LOG"
GH_REMOVE_RC=4
export GH_REMOVE_RC
rc=0
PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" \
  >"$TMP/remove-fail.out" 2>"$TMP/remove-fail.err" || rc=$?
assert_rc 1 "$rc" "failed ci:full removal exits nonzero"
assert_has "$(cat "$TMP/remove-fail.err")" "could not remove ci:full label; refusing to push" \
  "failed ci:full removal names the fail-closed refusal"
assert_not_has "$(cat "$SHIM_LOG")" " push " "failed ci:full removal never pushes"
unset GH_REMOVE_RC

# The live lifecycle intentionally pushes and synchronizes the body before
# rendering. A later delta-read failure must publish no partial prompt and
# must never launch the review gate.
LIVE_DIFF_JOB=JOB-LIVE-DIFF-FAILURE
mkdir -p "$SCRATCH/$LIVE_DIFF_JOB/worktree"
printf '%s\n' "$PR" > "$SCRATCH/$LIVE_DIFF_JOB/pr-number.txt"
printf 'body\n' > "$SCRATCH/$LIVE_DIFF_JOB/pr-body.md"
printf '%s\n' 'FIX-LIVE-DIFF: prior finding fixture' > "$SCRATCH/$LIVE_DIFF_JOB/findings-r1.md"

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
  status)
    exit 0
    ;;
  rev-parse)
    case " $* " in
      *" HEAD "*) printf '%s\n' 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' ;;
      *) printf '%s\n' 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb' ;;
    esac
    ;;
  push)
    exit 0
    ;;
  diff)
    printf '%s\n' 'partial delta must remain unpublished'
    exit 42
    ;;
  merge-base)
    exit 0
    ;;
  *)
    echo "shim git: unexpected live delta call [$*]" >&2
    exit 97
    ;;
esac
GITEOF
chmod +x "$BIN/git-shim"
cat > "$BIN/python3" <<EOF
#!/usr/bin/env bash
printf '%s\n' "python3 \$*" >> "\$SHIM_LOG"
case " \$* " in
  *"/pr_body_edit.py "*) exit 0 ;;
esac
exec "$REAL_PYTHON3" "\$@"
EOF
chmod +x "$BIN/python3"
cat > "$BIN/gate" <<'GATEEOF'
#!/usr/bin/env bash
printf '%s\n' "gate $*" >> "$SHIM_LOG"
exit 0
GATEEOF
chmod +x "$BIN/gate"

: > "$SHIM_LOG"
rc=0
live_diff_out=$(PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" ROLL_GATE="$BIN/gate" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb \
  "$LIVE_DIFF_JOB" 2 2>"$TMP/live-diff-failure.err") || rc=$?
live_diff_err=$(cat "$TMP/live-diff-failure.err")
assert_rc 1 "$rc" "live delta-read failure exits 1"
assert_has "$live_diff_err" "render review prompt failed" \
  "live delta-read failure names prompt rendering"
assert_not_has "$live_diff_out" "partial delta must remain unpublished" \
  "live delta-read failure emits no partial prompt"
if [ -e "$SCRATCH/$LIVE_DIFF_JOB/grok-r2.prompt.md" ]; then
  fail "live delta-read failure publishes no prompt file"
else
  pass "live delta-read failure publishes no prompt file"
fi
assert_not_has "$(cat "$SHIM_LOG")" "gate " \
  "live delta-read failure never starts the review gate"
assert_not_has "$(cat "$SHIM_LOG")" "omp " \
  "live delta-read failure never starts the reviewer"

# A successful no-tools pass uses the same lane-result envelope as builder
# lanes; the `.json` ledger target is never raw JSONL.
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
  status|push)
    exit 0
    ;;
  rev-parse)
    case " $* " in
      *" HEAD "*) printf '%s\n' 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' ;;
      *) printf '%s\n' 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb' ;;
    esac
    ;;
  diff)
    printf '%s\n' 'diff --git a/example.txt b/example.txt' '+normalized review fixture'
    ;;
  merge-base)
    exit 0
    ;;
  *)
    echo "shim git: unexpected successful live call [$*]" >&2
    exit 97
    ;;
esac
GITEOF
chmod +x "$BIN/git-shim"
cat > "$BIN/python3" <<EOF
#!/usr/bin/env bash
printf '%s\n' "python3 \$*" >> "$SHIM_LOG"
case " \$* " in
  *"/pr_body_edit.py "*) exit 0 ;;
esac
exec "$REAL_PYTHON3" "\$@"
EOF
chmod +x "$BIN/python3"
cat > "$BIN/gate-success" <<EOF
#!/usr/bin/env bash
printf '%s\n' "gate-success \$*" >> "$SHIM_LOG"
printf '%s\0' "\$@" > "$TMP/success.argv"
cat "$COMPLETED_FIXTURE"
exit 0
EOF
chmod +x "$BIN/gate-success"

: > "$SHIM_LOG"
rc=0
success_out=$(PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  XAI_CAP=3 ROLL_GATE="$BIN/gate-success" ROLL_MODEL="$MODEL" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" \
  2>"$TMP/success.err") || rc=$?
assert_rc 0 "$rc" "successful post-fix launch exits 0"
assert_has "$success_out" "post-fix $JOB r$ROUND" \
  "successful post-fix launch reports its round"
argv_rc=0
EXECUTION_ARGV="$TMP/success.argv" HOOK="$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs" \
  PROMPT="$SCRATCH/$JOB/grok-r$ROUND.prompt.md" MODEL="$MODEL" \
  THINKING="$(engine_says "$MODEL" thinking)" POOL="$(engine_says "$MODEL" pool)" \
  CAP="$(XAI_CAP=3 engine_says "$MODEL" pool_cap)" \
  python3 -c '
import os

with open(os.environ["EXECUTION_ARGV"], "rb") as handle:
    captured = handle.read()
assert captured.endswith(b"\0"), "execution argv capture must be NUL-terminated"
argv = captured[:-1].split(b"\0")
execution = argv[argv.index(b"--") + 1:]
assert execution and execution[0] == b"omp", "execution argv capture must contain the OMP request"
count = execution.count(b"--no-tools")
assert count == 1, f"execution argv must contain exactly one standalone --no-tools argument (got {count})"
prompt = open(os.environ["PROMPT"], "rb").read()
while prompt.endswith(b"\n"):
    prompt = prompt[:-1]
expected = [
    b"omp", b"-p", b"--model", os.environ["MODEL"].encode(), b"--hook",
    os.environ["HOOK"].encode(), b"--thinking=" + os.environ["THINKING"].encode(), b"--no-tools",
    b"--no-session", b"--mode", b"json", prompt,
]
assert execution == expected, (execution, expected)
assert argv[0] == os.environ["POOL"].encode(), argv
assert argv[1:3] == [b"--cap", os.environ["CAP"].encode()], argv[:3]
' || argv_rc=$?
assert_rc 0 "$argv_rc" \
  "delta-check argv, pool and cap are the engine's answer"
result="$SCRATCH/$JOB/grok-r$ROUND.json"
raw="$SCRATCH/$JOB/grok-r$ROUND.events.jsonl"
output="$SCRATCH/$JOB/grok-r$ROUND.output.md"
result_rc=0
RESULT="$result" RAW="$raw" OUTPUT="$output" REQUESTED="$MODEL" \
  python3 -c '
import json
import os

with open(os.environ["RESULT"], encoding="utf-8") as handle:
    result = json.load(handle)
assert result["schema"] == "lane-result/v1", result
assert result["requested_model"] == os.environ["REQUESTED"], result
assert result["served_model"] == "grok-4.6", result
assert result["completion_state"] == "completed", result
assert result["exit_status"] == 0, result
expected_paths = {
    "output_path": os.environ["OUTPUT"],
    "handback_path": os.environ["OUTPUT"],
    "raw_output_path": os.environ["RAW"],
}
for key, expected in expected_paths.items():
    assert os.path.realpath(result[key]) == os.path.realpath(expected), (key, result[key])
    assert os.path.exists(result[key]), (key, result[key])
' || result_rc=$?
assert_rc 0 "$result_rc" \
  "successful post-fix writes a structured result with existing artifact paths"
if cmp -s "$COMPLETED_FIXTURE" "$raw"; then
  pass "successful post-fix preserves raw OMP events separately"
else
  fail "successful post-fix preserves raw OMP events separately"
fi
assert_has "$(cat "$SCRATCH/$JOB/grok-r$ROUND.meta")" "exit=0 lane_exit=0" \
  "successful post-fix metadata records normalized completion"
assert_has "$(cat "$SCRATCH/spawns.tsv")" "$JOB/grok-r$ROUND.json" \
  "successful post-fix ledger points at the result envelope"
assert_has "$(cat "$SCRATCH/spawns.tsv")" "kind=review(omp -p --no-tools --mode json)" \
  "spawn row label comes from the launch response"

# (b) A draft PR skips conversion: no undo call, no was_ready flag, no notice.
assert_not_has "$(cat "$SHIM_LOG")" "--undo" "successful draft round never calls gh pr ready --undo"
assert_has "$(cat "$SCRATCH/$JOB/grok-r$ROUND.meta")" "was_ready=0" \
  "successful draft round records was_ready=0"
assert_not_has "$success_out" "returned to draft" \
  "successful draft round prints no returned-to-draft notice"

# (a) A READY PR: the round converts to draft before the push, records
# was_ready=1, and prints the returned-to-draft notice with the READY-flip
# pointer.
: > "$SHIM_LOG"
GH_IS_DRAFT=false
export GH_IS_DRAFT
rc=0
ready_out=$(PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  ROLL_GATE="$BIN/gate-success" ROLL_MODEL="$MODEL" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" \
  2>"$TMP/ready-success.err") || rc=$?
assert_rc 0 "$rc" "READY-to-draft post-fix launch exits 0"
assert_has "$(cat "$SHIM_LOG")" "gh pr ready $PR --repo $REPO --undo" \
  "READY round records the undo call"
undo_ln=$(grep -n -- '--undo' "$SHIM_LOG" | head -1 | cut -d: -f1)
push_ln=$(grep -n -- ' push ' "$SHIM_LOG" | head -1 | cut -d: -f1)
if [ -n "$undo_ln" ] && [ -n "$push_ln" ] && [ "$undo_ln" -lt "$push_ln" ]; then
  pass "READY round runs gh pr ready --undo before the push"
else
  fail "READY round runs gh pr ready --undo before the push (undo_ln=$undo_ln push_ln=$push_ln)"
fi
assert_has "$(cat "$SCRATCH/$JOB/grok-r$ROUND.meta")" "was_ready=1" \
  "READY round records was_ready=1 in the round meta"
assert_has "$ready_out" \
  "PR returned to draft for the fix round; run roll-land.sh <id> to READY-flip once the re-check converges" \
  "READY round prints the returned-to-draft notice"
unset GH_IS_DRAFT

# A gate that prints nothing and exits 0 is a refused return (exit 80), with
# no completed result published.
cat > "$BIN/gate-silent" <<EOF
#!/usr/bin/env bash
printf '%s\n' "gate-silent \$*" >> "$SHIM_LOG"
exit 0
EOF
chmod +x "$BIN/gate-silent"
: > "$SHIM_LOG"
rc=0
PATH="$BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
  ROLL_GATE="$BIN/gate-silent" ROLL_MODEL="$MODEL" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" 2 \
  >"$TMP/silent.out" 2>"$TMP/silent.err" || rc=$?
assert_rc 0 "$rc" "silent post-fix launch parent exits 0"
silent_meta="$SCRATCH/$JOB/grok-r2.meta"
silent_found=0
n=0
while [ "$n" -lt 50 ]; do
  if [ -f "$silent_meta" ] && grep -q 'finished=' "$silent_meta"; then
    silent_found=1
    break
  fi
  sleep 0.1
  n=$((n + 1))
done
assert_eq 1 "$silent_found" "silent post-fix run finishes"
assert_has "$(cat "$silent_meta")" "exit=80 lane_exit=0" \
  "silent post-fix records lane_return_empty as exit 80"
if [ ! -e "$SCRATCH/$JOB/grok-r2.json" ]; then
  pass "silent post-fix publishes no completed result"
else
  fail "silent post-fix publishes no completed result"
fi

# A child that has started must complete after its launcher's process group exits.
cat > "$BIN/gate-delayed" <<'GATEEOF'
#!/usr/bin/env bash
printf 'started\n' > "$GATE_MARKER"
sleep 2
if [ "$GATE_FAIL" = 1 ]; then exit 42; fi
cat "$COMPLETED_FIXTURE"
GATEEOF
chmod +x "$BIN/gate-delayed"
for mode in success failure; do
  group_job="JOB-GROUP-$mode"
  mkdir -p "$SCRATCH/$group_job/worktree"
  printf '%s\n' "$PR" > "$SCRATCH/$group_job/pr-number.txt"
  printf 'body\n' > "$SCRATCH/$group_job/pr-body.md"
  printf 'FIX-GROUP: prior finding fixture\n' > "$SCRATCH/$group_job/findings-r1.md"
  gate_fail=0
  [ "$mode" != failure ] || gate_fail=1
  GROUP_JOB="$group_job" GATE_FAIL="$gate_fail" GATE_MARKER="$TMP/$mode.started" \
    COMPLETED_FIXTURE="$COMPLETED_FIXTURE" GROUP_SCRIPT="$SCRIPT" GROUP_SCRATCH="$SCRATCH" \
    GROUP_BIN="$BIN" GROUP_HOME="$HOME" GROUP_SHIM_LOG="$SHIM_LOG" GROUP_REPO="$REPO" \
    GROUP_MODEL="$MODEL" "$REAL_PYTHON3" - <<'PYEOF'
import os
import signal
import subprocess
import time

job = os.environ["GROUP_JOB"]
scratch = os.environ["GROUP_SCRATCH"]
marker = os.environ["GATE_MARKER"]
mode = "failure" if os.environ["GATE_FAIL"] == "1" else "success"
root = os.path.join(scratch, job, "grok-r2")
env = os.environ.copy()
env.update(PATH=os.environ["GROUP_BIN"] + ":" + env["PATH"],
           HOME=os.environ["GROUP_HOME"], SHIM_LOG=os.environ["GROUP_SHIM_LOG"],
           ROLL_GATE=os.path.join(os.environ["GROUP_BIN"], "gate-delayed"),
           ROLL_MODEL=os.environ["GROUP_MODEL"])
with open(os.devnull, "w") as null:
    parent = subprocess.Popen([os.environ["GROUP_SCRIPT"], "--scratch", scratch,
                               "--repo", os.environ["GROUP_REPO"], "--since",
                               "b" * 40, job, "2"], env=env,
                              stdout=null, stderr=null, start_new_session=True)
    try:
        for _ in range(100):
            if os.path.exists(marker):
                break
            time.sleep(.05)
        assert os.path.exists(marker), "delayed child did not start"
        launch_meta = open(root + ".meta").read()
        ids = dict(field.split("=", 1) for field in launch_meta.split()
                   if field.startswith(("pid=", "pgid=")))
        observed_pgid = os.getpgid(int(ids["pid"])) if "pid" in ids else None
        os.killpg(parent.pid, signal.SIGTERM)
        parent.wait(timeout=5)
        for _ in range(140):
            if os.path.exists(root + ".meta") and "finished=" in open(root + ".meta").read():
                break
            time.sleep(.05)
        meta = open(root + ".meta").read()
        if mode == "success":
            assert os.path.exists(root + ".json"), "result absent after parent group termination"
            assert "pid" in ids and "pgid" in ids, launch_meta
            child_pid = int(ids["pid"])
            recorded_pgid = int(ids["pgid"])
            assert observed_pgid == recorded_pgid == child_pid, launch_meta
            assert recorded_pgid != parent.pid, launch_meta
            assert "exit=0 lane_exit=0" in meta, meta
        else:
            assert "pid" in ids and "pgid" in ids, launch_meta
            assert "exit=42 lane_exit=42" in meta, meta
            assert not os.path.exists(root + ".json"), "failed child wrote result"
        print("PASS: delayed %s child records completion after parent group termination" % mode)
    finally:
        if parent.poll() is None:
            os.killpg(parent.pid, signal.SIGTERM)
            parent.wait(timeout=5)
PYEOF
done

# --- pr-body.md lives in lane scratch, not the worktree (real git) ---

REAL_BIN="$TMP/realbin"
mkdir -p "$REAL_BIN"
for cmd in omp; do
  printf '#!/usr/bin/env bash\nprintf "%%s\\n" "%s $*" >> "%s"\nexit 97\n' "$cmd" "$SHIM_LOG" > "$REAL_BIN/$cmd"
  chmod +x "$REAL_BIN/$cmd"
done
# gh shim answers the draft-state read like a real draft PR and the --undo
# like a success; any other gh call still fails closed, so the real-git
# section reaches "git push failed" without network access.
cat > "$REAL_BIN/gh" <<GHEOF
#!/usr/bin/env bash
printf '%s\n' "gh \$*" >> "$SHIM_LOG"
cmd="\$*"
if [[ "\$cmd" == *" pr view "* && "\$cmd" == *"--jq .isDraft"* ]]; then
  printf '%s\n' "\${GH_IS_DRAFT:-true}"
  exit 0
fi
if [[ "\$cmd" == *"label list"* && "\$cmd" == *"--json name"* ]]; then
  printf '%s\n' "\${GH_REPO_HAS_CI_FULL:-true}"
  exit "\${GH_REPO_LABEL_RC:-0}"
fi
if [[ "\$cmd" == *"pr ready"* && "\$cmd" == *"--undo"* ]]; then
  exit "\${GH_UNDO_RC:-0}"
fi
if [[ "\$cmd" == *"pr edit"* && "\$cmd" == *"--remove-label ci:full"* ]]; then
  exit "\${GH_REMOVE_RC:-0}"
fi
echo "shim gh: unexpected live call: \$*" >&2
exit 97
GHEOF
chmod +x "$REAL_BIN/gh"
make_real_lane() {
  local job="$1" wt="$SCRATCH/$1/worktree"
  mkdir -p "$SCRATCH/$job"
  printf '%s\n' "$PR" > "$SCRATCH/$job/pr-number.txt"
  printf '%s\n' 'FIX-REAL: prior finding fixture' > "$SCRATCH/$job/findings-r1.md"
  git init -q -b main "$wt"
  git -C "$wt" config user.email t@example.com
  git -C "$wt" config user.name t
  printf 'a\n' > "$wt/a.txt"
  git -C "$wt" add a.txt
  git -C "$wt" commit -q -m "chore: base"
  printf 'b\n' >> "$wt/a.txt"
  git -C "$wt" add a.txt
  git -C "$wt" commit -q -m "fix: delta"
}
run_real() {
  rc=0
  real_err_file="$TMP/real-$1.err"
  PATH="$REAL_BIN:$PATH" HOME="$HOME" SHIM_LOG="$SHIM_LOG" \
    "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" --since HEAD~1 \
    "$1" 1 >/dev/null 2>"$real_err_file" || rc=$?
  real_err=$(cat "$real_err_file")
}

# Fresh lane: body in scratch, clean worktree -> passes the cleanliness and
# body checks (the push then fails: no remote) and leaves the worktree clean.
make_real_lane JOB-REAL-FRESH
printf 'body\n' > "$SCRATCH/JOB-REAL-FRESH/pr-body.md"
run_real JOB-REAL-FRESH
assert_rc 1 "$rc" "fresh lane passes cleanliness and body checks"
assert_has "$real_err" "git push failed" "fresh lane reaches the push"
assert_not_has "$real_err" "legacy lane" "fresh lane does not warn as legacy"
assert_eq "" "$(git -C "$SCRATCH/JOB-REAL-FRESH/worktree" status --porcelain)" "fresh lane worktree has empty porcelain"

# A stray worktree pr-body.md alongside the scratch body reads dirty.
printf 'stray\n' > "$SCRATCH/JOB-REAL-FRESH/worktree/pr-body.md"
run_real JOB-REAL-FRESH
assert_rc 5 "$rc" "stray worktree pr-body.md refuses as dirty"
assert_has "$real_err" "dirty:" "stray worktree pr-body.md names dirty"

# Legacy lane: body only in the worktree -> still read, with a warning.
make_real_lane JOB-REAL-LEGACY
printf 'body\n' > "$SCRATCH/JOB-REAL-LEGACY/worktree/pr-body.md"
run_real JOB-REAL-LEGACY
assert_rc 1 "$rc" "legacy lane still passes to the push"
assert_has "$real_err" "legacy lane" "legacy body fallback warns"

# No body anywhere.
make_real_lane JOB-REAL-NOBODY
run_real JOB-REAL-NOBODY
assert_rc 2 "$rc" "missing body refuses"
assert_has "$real_err" "missing pr-body.md" "missing body is named"

# No declaration: the live run refuses before gh pr ready --undo. A fake gh
# records nothing and nothing is pushed.
mkdir -p "$TMP/empty-home/.claude/hooks"
: > "$TMP/empty-home/.claude/hooks/destructive-command-guard.omp-hook.mjs"
: > "$SHIM_LOG"
rc=0
env -u XDG_CONFIG_HOME HOME="$TMP/empty-home" PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" \
  "$SCRIPT" --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" \
  >"$TMP/no-engine.out" 2>"$TMP/no-engine.err" || rc=$?
assert_rc 2 "$rc" "no declaration live run exits 2"
assert_has "$(cat "$TMP/no-engine.err")" "lane_engine_unconfigured" \
  "no declaration names lane_engine_unconfigured"
assert_not_has "$(cat "$SHIM_LOG")" "gh " "no declaration records no gh call"
assert_not_has "$(cat "$SHIM_LOG")" "push" "no declaration records no push"

# Another answered cap: the dry-run print uses the response cap, not a local literal.
engine_answer "response['pool_cap'] = '9'"
rc=0
cap_out=$(PATH="$BIN:$PATH" SHIM_LOG="$SHIM_LOG" "$SCRIPT" --dry-run \
  --scratch "$SCRATCH" --repo "$REPO" \
  --since bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb "$JOB" "$ROUND" 2>"$TMP/cap9.err") || rc=$?
assert_rc 0 "$rc" "answered-cap dry-run exits 0"
assert_has "$cap_out" " $ANSWERED_POOL --cap 9 " "an answered cap of 9 is the delta-check cap"

[ "$FAILURES" -eq 0 ] || exit 1
printf 'ALL TESTS PASSED\n'
