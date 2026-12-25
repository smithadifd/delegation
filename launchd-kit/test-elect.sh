#!/usr/bin/env bash
# Offline smoke test for launchd-kit/elect.sh (DH7 serialized ping-then-Ask).
#
# Stubs `curl` on PATH and the notifier behind notify-owner.sh, so nothing hits
# the network or a real Discord. Runs
# against a temp env file, never ~/.claude/secrets. Proves:
#   (a) fake endpoint 204: notify completes before ask content is emitted,
#   (b) fake endpoint 200/202/500: exact-status failure is printed first and
#       ask content is still emitted afterward,
#   (c) no-follow snapshot validation, allowed-root confinement, safe mode,
#       and swap-to-symlink resistance fail closed without secret exfiltration,
#   (d) dash-prefixed ask titles are content, never notify-owner controls,
#   (e) no "same breath" / parallel Ask+ping wording remains in the relevant
#       ROLL, OMP, and director seat cards,
#   (f) CI invokes this suite through run-suite.sh,
#   (g) notify-owner.sh outside the election path is unchanged,
#   (h) DI11 identity: duplicate-open refuses, reply-present refuses with
#       the reply path, no-match and legacy asks without ids fire as today.
#
# Usage:  bash launchd-kit/test-elect.sh
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ELECT="$HERE/elect.sh"
NEEDS="$HERE/notify-owner.sh"
ROOT="$(cd "$HERE/.." && pwd)"

SB="$(mktemp -d)"
STUBS="$SB/stubs"; mkdir -p "$STUBS"

cat > "$STUBS/curl" <<EOF
#!/usr/bin/env bash
echo "CURL_CALLED_WITH_ARGS: \$*" >> "$SB/curl.log"
echo "CURL_START" >> "$SB/order.log"
_prev=""
_out=""
for _a in "\$@"; do
  if [[ "\$_prev" == "-d" ]]; then printf '%s' "\$_a" > "$SB/payload.json"; fi
  if [[ "\$_prev" == "-o" ]]; then _out="\$_a"; fi
  _prev="\$_a"
done
: > "\$_out"
if [[ "\${CURL_STUB_HTTP:-204}" != 204 ]]; then
  echo "simulated discord error body" > "\$_out"
fi
# Sleep so a backgrounded ping would let ask content leak first.
sleep 0.15
echo "CURL_END" >> "$SB/order.log"
printf '%s' "\${CURL_STUB_HTTP:-204}"
EOF
chmod +x "$STUBS/curl"
export PATH="$STUBS:$PATH"
# notify-owner.sh reads notify.json under XDG_CONFIG_HOME; keep the real one out of reach.
export XDG_CONFIG_HOME="$SB/xdg"

FAILURES=0
pass() { echo "PASS: $1"; }
fail() { echo "FAIL: $1"; FAILURES=$((FAILURES + 1)); }

FAKE_URL="https://discord.com/api/webhooks/NEEDS/ANDREW_TEST"
ENVF="$SB/notify-owner.env"
printf 'DISCORD_WEBHOOK_URL="%s"\n' "$FAKE_URL" > "$ENVF"
# The notifier is a stand-in too: this suite is about elect.sh and notify-owner.sh.
cat > "$STUBS/notifier.sh" <<'EOF'
#!/usr/bin/env bash
# Stand-in notifier: the call notify-owner.sh makes, one curl call, one status line.
set -uo pipefail
CONTENT=""
ARGS=()
while (( $# )); do
  case "$1" in
    --content) CONTENT="$2"; shift 2 ;;
    --no-mentions) shift ;;
    *) ARGS+=("$1"); shift ;;
  esac
done
PAYLOAD="$(jq -n --arg t "${ARGS[0]}" --arg d "$(cat)" --arg c "$CONTENT" \
  '{embeds: [{title: $t, description: $d}], content: $c}')"
REPLY_FILE="$(mktemp)"
CODE="$(curl -sS -o "$REPLY_FILE" -w '%{http_code}' -d "$PAYLOAD" "$DISCORD_WEBHOOK_URL")"
if [[ "$CODE" == 2* ]]; then
  echo "discord-notify: ok ($CODE)"
  RC=0
else
  { echo "discord-notify: HTTP $CODE"; cat "$REPLY_FILE"; } >&2
  RC=1
fi
rm -f "$REPLY_FILE"
exit "$RC"
EOF
export NOTIFY_SCRIPT="$STUBS/notifier.sh"
export NOTIFY_OWNER_ENV_FILE="$ENVF"

reset() { rm -f "$SB/curl.log" "$SB/payload.json" "$SB/order.log"; }

elect() {
  bash "$ELECT" --scratch "$SB" "$@"
}

ASKF="$SB/ask.md"
printf '%s\n' "Should we merge DH7?" "ASK_BODY_TOKEN=elect-dh7-unique" "option A: yes" "option B: park" > "$ASKF"
chmod 600 "$ASKF"

echo "== (a) fake 204 — notify completes before ask content =="
reset
COMB_A="$SB/a.comb"
OWNER_DISCORD_ID=123456789012345678 CURL_STUB_HTTP=204 \
  elect "$ASKF" --why "unblocks DH7" --source "ROLL" \
  >"$COMB_A" 2>&1; RC_A=$?
[[ $RC_A -eq 0 ]] && pass "exit 0" || fail "expected exit 0, got $RC_A"
grep -q "discord-notify: ok (204)" "$COMB_A" && pass "204 printed" || fail "no 204 line"
grep -q "elect: notify 204" "$COMB_A" && pass "elect notify-204 marker" || fail "no notify 204 marker"
grep -q "elect: ask begin" "$COMB_A" && pass "ask begin marker" || fail "no ask begin"
grep -q "ASK_BODY_TOKEN=elect-dh7-unique" "$COMB_A" && pass "ask content emitted" || fail "ask content missing"
grep -q "CURL_END" "$SB/order.log" && pass "curl completed" || fail "curl did not complete"
# Line-order: last notify marker before first ask marker.
NLINE=$(grep -m1 -n "elect: notify 204" "$COMB_A" | cut -d: -f1)
ALINE=$(grep -m1 -n "elect: ask begin" "$COMB_A" | cut -d: -f1)
DLINE=$(grep -m1 -n "discord-notify: ok (204)" "$COMB_A" | cut -d: -f1)
ASKBODY=$(grep -m1 -n "ASK_BODY_TOKEN=elect-dh7-unique" "$COMB_A" | cut -d: -f1)
if [[ -n "$NLINE" && -n "$ALINE" && "$NLINE" -lt "$ALINE" ]]; then
  pass "notify 204 marker before ask begin"
else
  fail "ordering broken: notify=$NLINE ask=$ALINE"
fi
if [[ -n "$DLINE" && -n "$ASKBODY" && "$DLINE" -lt "$ASKBODY" ]]; then
  pass "discord-notify ok (204) before ask body"
else
  fail "204 after ask body: 204=$DLINE ask=$ASKBODY"
fi
grep -q "$FAKE_URL" "$COMB_A" && fail "webhook leaked" || pass "no webhook in output"
reset

echo "== (b) fake 200/202 — non-204 failure printed first, ask still emitted =="
for HTTP in 200 202; do
  reset
  COMB_2XX="$SB/$HTTP.comb"
  OWNER_DISCORD_ID=123456789012345678 CURL_STUB_HTTP="$HTTP" \
    elect "$ASKF" >"$COMB_2XX" 2>&1; RC_2XX=$?
  [[ $RC_2XX -eq 0 ]] && pass "HTTP $HTTP: exit 0 (ask still emitted)" || fail "HTTP $HTTP: expected exit 0, got $RC_2XX"
  grep -q "discord-notify: ok ($HTTP)" "$COMB_2XX" && pass "HTTP $HTTP: actual status printed" || fail "HTTP $HTTP: actual status missing"
  grep -q "elect: notify failed (HTTP $HTTP" "$COMB_2XX" && pass "HTTP $HTTP: failure marker" || fail "HTTP $HTTP: no failure marker"
  grep -q "elect: notify 204" "$COMB_2XX" && fail "HTTP $HTTP: falsely labeled 204" || pass "HTTP $HTTP: no false 204 marker"
  grep -q "ASK_BODY_TOKEN=elect-dh7-unique" "$COMB_2XX" && pass "HTTP $HTTP: ask emitted" || fail "HTTP $HTTP: ask missing"
  F2LINE=$(grep -m1 -n "elect: notify failed" "$COMB_2XX" | cut -d: -f1)
  A2LINE=$(grep -m1 -n "elect: ask begin" "$COMB_2XX" | cut -d: -f1)
  if [[ -n "$F2LINE" && -n "$A2LINE" && "$F2LINE" -lt "$A2LINE" ]]; then
    pass "HTTP $HTTP: failure before ask"
  else
    fail "HTTP $HTTP: ordering broken: fail=$F2LINE ask=$A2LINE"
  fi
done
reset

echo "== (b2) fake 500 — failure printed first, ask still emitted =="

reset
COMB_B="$SB/b.comb"
OWNER_DISCORD_ID=123456789012345678 CURL_STUB_HTTP=500 \
  elect "$ASKF" >"$COMB_B" 2>&1; RC_B=$?
[[ $RC_B -eq 0 ]] && pass "exit 0 (ask still emitted)" || fail "expected exit 0, got $RC_B"
grep -q "HTTP 500" "$COMB_B" && pass "HTTP 500 printed" || fail "no HTTP 500"
grep -q "ping NOT delivered" "$COMB_B" && pass "not-delivered printed" || fail "no not-delivered"
grep -q "elect: notify failed" "$COMB_B" && pass "notify-failed marker" || fail "no notify-failed marker"
grep -q "elect: ask begin" "$COMB_B" && pass "ask still opened" || fail "ask suppressed on 500"
grep -q "ASK_BODY_TOKEN=elect-dh7-unique" "$COMB_B" && pass "ask content after 500" || fail "ask content missing on 500"
FLINE=$(grep -m1 -n "elect: notify failed" "$COMB_B" | cut -d: -f1)
HLINE=$(grep -m1 -n "HTTP 500" "$COMB_B" | cut -d: -f1)
BLINE=$(grep -m1 -n "elect: ask begin" "$COMB_B" | cut -d: -f1)
BBODY=$(grep -m1 -n "ASK_BODY_TOKEN=elect-dh7-unique" "$COMB_B" | cut -d: -f1)
if [[ -n "$FLINE" && -n "$BLINE" && "$FLINE" -lt "$BLINE" ]]; then
  pass "notify-failed marker before ask begin"
else
  fail "500 ordering broken: fail=$FLINE ask=$BLINE"
fi
if [[ -n "$HLINE" && -n "$BBODY" && "$HLINE" -lt "$BBODY" ]]; then
  pass "HTTP 500 before ask body"
else
  fail "500 after ask body: 500=$HLINE ask=$BBODY"
fi
grep -q "$FAKE_URL" "$COMB_B" && fail "webhook leaked on 500" || pass "no webhook on 500"
reset

echo "== (c) validation fails closed — no endpoint contact =="
# missing
elect "$SB/does-not-exist.md" >"$SB/c.out" 2>"$SB/c.err"; RC_C=$?
[[ $RC_C -eq 2 ]] && pass "missing: exit 2" || fail "missing: expected 2, got $RC_C"
grep -q "ask-file missing" "$SB/c.err" && pass "missing: message" || fail "missing: no message"
grep -q "elect: ask begin" "$SB/c.out" && fail "missing: asked anyway" || pass "missing: no ask emit"
[[ ! -f "$SB/curl.log" ]] && pass "missing: curl not called" || fail "missing: contacted endpoint"
reset

# unreadable — filename must not contain the word "unreadable" (that hid M3).
UNR="$SB/noperm.md"
printf '%s\n' "secret ask" > "$UNR"
chmod 000 "$UNR"
elect "$UNR" >"$SB/c2.out" 2>"$SB/c2.err"; RC_C2=$?
chmod 600 "$UNR"
[[ $RC_C2 -eq 2 ]] && pass "unreadable: exit 2" || fail "unreadable: expected 2, got $RC_C2"
grep -q "ask-file unreadable" "$SB/c2.err" && pass "unreadable: message" || fail "unreadable: no message"
grep -q "elect: ask begin" "$SB/c2.out" && fail "unreadable: asked anyway" || pass "unreadable: no ask emit"
[[ ! -f "$SB/curl.log" ]] && pass "unreadable: curl not called" || fail "unreadable: contacted endpoint"
reset

# symlink
ln -s "$ASKF" "$SB/link.md"
elect "$SB/link.md" >"$SB/c3.out" 2>"$SB/c3.err"; RC_C3=$?
[[ $RC_C3 -eq 2 ]] && pass "symlink: exit 2" || fail "symlink: expected 2, got $RC_C3"
grep -q "symlink" "$SB/c3.err" && pass "symlink: message" || fail "symlink: no message"
[[ ! -f "$SB/curl.log" ]] && pass "symlink: curl not called" || fail "symlink: contacted endpoint"
reset

# directory
mkdir -p "$SB/askdir"
elect "$SB/askdir" >"$SB/c4.out" 2>"$SB/c4.err"; RC_C4=$?
[[ $RC_C4 -eq 2 ]] && pass "dir: exit 2" || fail "dir: expected 2, got $RC_C4"
grep -q "not a regular file" "$SB/c4.err" && pass "dir: message" || fail "dir: no message"
[[ ! -f "$SB/curl.log" ]] && pass "dir: curl not called" || fail "dir: contacted endpoint"
reset

# empty
: > "$SB/empty.md"
chmod 600 "$SB/empty.md"
elect "$SB/empty.md" >"$SB/c5.out" 2>"$SB/c5.err"; RC_C5=$?
[[ $RC_C5 -eq 2 ]] && pass "empty: exit 2" || fail "empty: expected 2, got $RC_C5"
grep -q "ask-file is empty" "$SB/c5.err" && pass "empty: message" || fail "empty: no message"
[[ ! -f "$SB/curl.log" ]] && pass "empty: curl not called" || fail "empty: contacted endpoint"
reset

# whitespace-only (distinct from empty: -s is true)
printf ' \n\t\n' > "$SB/ws.md"
chmod 600 "$SB/ws.md"
elect "$SB/ws.md" >"$SB/c5b.out" 2>"$SB/c5b.err"; RC_C5B=$?
[[ $RC_C5B -eq 2 ]] && pass "whitespace: exit 2" || fail "whitespace: expected 2, got $RC_C5B"
grep -q "no non-empty line" "$SB/c5b.err" && pass "whitespace: message" || fail "whitespace: no message"
[[ ! -f "$SB/curl.log" ]] && pass "whitespace: curl not called" || fail "whitespace: contacted endpoint"
reset

# no arg
bash "$ELECT" --scratch "$SB" >"$SB/c6.out" 2>"$SB/c6.err"; RC_C6=$?
[[ $RC_C6 -eq 2 ]] && pass "no-arg: exit 2" || fail "no-arg: expected 2, got $RC_C6"
[[ ! -f "$SB/curl.log" ]] && pass "no-arg: curl not called" || fail "no-arg: contacted endpoint"
reset

# no explicit scratch root
env -u ROLL_SCRATCH bash "$ELECT" "$ASKF" >"$SB/c7.out" 2>"$SB/c7.err"; RC_C7=$?
[[ $RC_C7 -eq 2 ]] && pass "no-root: exit 2" || fail "no-root: expected 2, got $RC_C7"
grep -q "seat scratch root required" "$SB/c7.err" && pass "no-root: message" || fail "no-root: no message"
[[ ! -f "$SB/curl.log" ]] && pass "no-root: curl not called" || fail "no-root: contacted endpoint"
reset

# outside the declared root
ALLOWED="$SB/allowed"
mkdir -p "$ALLOWED"
OUTSIDE="$SB/outside.md"
printf '%s\n' "outside ask" > "$OUTSIDE"
bash "$ELECT" --scratch "$ALLOWED" "$OUTSIDE" >"$SB/c8.out" 2>"$SB/c8.err"; RC_C8=$?
[[ $RC_C8 -eq 2 ]] && pass "outside-root: exit 2" || fail "outside-root: expected 2, got $RC_C8"
grep -q "outside the allowed seat scratch root" "$SB/c8.err" && pass "outside-root: message" || fail "outside-root: no message"
[[ ! -f "$SB/curl.log" ]] && pass "outside-root: curl not called" || fail "outside-root: contacted endpoint"
reset

# Group/other write makes the immutable election source unsafe.
# 0644 is the default-umask write the seat cards instruct; it elects.
MODE644="$SB/mode-644.md"
printf '%s\n' "default umask ask" "ASK_BODY_TOKEN=mode-644" > "$MODE644"
chmod 644 "$MODE644"
reset
COMB_644="$SB/mode644.comb"
OWNER_DISCORD_ID=123456789012345678 CURL_STUB_HTTP=204 \
  elect "$MODE644" >"$COMB_644" 2>&1; RC_644=$?
[[ $RC_644 -eq 0 ]] && pass "0644-mode: exit 0" || fail "0644-mode: expected 0, got $RC_644"
grep -q "discord-notify: ok (204)" "$COMB_644" && pass "0644-mode: 204 printed" || fail "0644-mode: no 204"
grep -q "elect: ask begin" "$COMB_644" && pass "0644-mode: ask opened" || fail "0644-mode: ask suppressed"
grep -q "ASK_BODY_TOKEN=mode-644" "$COMB_644" && pass "0644-mode: ask content" || fail "0644-mode: ask content missing"
grep -q "ask-file has unsafe mode" "$COMB_644" && fail "0644-mode: refused" || pass "0644-mode: not refused"
reset

# 0664 (group-writable) refuses.
MODE664="$SB/mode-664.md"
printf '%s\n' "group writable ask" > "$MODE664"
chmod 664 "$MODE664"
elect "$MODE664" >"$SB/c9.out" 2>"$SB/c9.err"; RC_664=$?
chmod 600 "$MODE664"
[[ $RC_664 -eq 2 ]] && pass "0664-mode: exit 2" || fail "0664-mode: expected 2, got $RC_664"
grep -q "ask-file has unsafe mode" "$SB/c9.err" && pass "0664-mode: message" || fail "0664-mode: no message"
grep -q "group/other write" "$SB/c9.err" && pass "0664-mode: names write" || fail "0664-mode: did not name write"
grep -q "elect: ask begin" "$SB/c9.out" && fail "0664-mode: asked anyway" || pass "0664-mode: no ask emit"
[[ ! -f "$SB/curl.log" ]] && pass "0664-mode: curl not called" || fail "0664-mode: contacted endpoint"
reset

# 0666 (other-writable) refuses the same way.
MODE666="$SB/mode-666.md"
printf '%s\n' "other writable ask" > "$MODE666"
chmod 666 "$MODE666"
elect "$MODE666" >"$SB/c9b.out" 2>"$SB/c9b.err"; RC_666=$?
chmod 600 "$MODE666"
[[ $RC_666 -eq 2 ]] && pass "0666-mode: exit 2" || fail "0666-mode: expected 2, got $RC_666"
grep -q "ask-file has unsafe mode" "$SB/c9b.err" && pass "0666-mode: message" || fail "0666-mode: no message"
grep -q "group/other write" "$SB/c9b.err" && pass "0666-mode: names write" || fail "0666-mode: did not name write"
grep -q "elect: ask begin" "$SB/c9b.out" && fail "0666-mode: asked anyway" || pass "0666-mode: no ask emit"
[[ ! -f "$SB/curl.log" ]] && pass "0666-mode: curl not called" || fail "0666-mode: contacted endpoint"
reset

# 0600 still elects.
MODE600="$SB/mode-600.md"
printf '%s\n' "owner-only ask" "ASK_BODY_TOKEN=mode-600" > "$MODE600"
chmod 600 "$MODE600"
COMB_600="$SB/mode600.comb"
OWNER_DISCORD_ID=123456789012345678 CURL_STUB_HTTP=204 \
  elect "$MODE600" >"$COMB_600" 2>&1; RC_600=$?
[[ $RC_600 -eq 0 ]] && pass "0600-mode: exit 0" || fail "0600-mode: expected 0, got $RC_600"
grep -q "discord-notify: ok (204)" "$COMB_600" && pass "0600-mode: 204 printed" || fail "0600-mode: no 204"
grep -q "elect: ask begin" "$COMB_600" && pass "0600-mode: ask opened" || fail "0600-mode: ask suppressed"
grep -q "ASK_BODY_TOKEN=mode-600" "$COMB_600" && pass "0600-mode: ask content" || fail "0600-mode: ask content missing"
reset

echo "== (c2) swap-to-symlink — immutable opened bytes only =="
SWAP_HELPER="$SB/swap-helper"
SWAP_STUBS="$SB/swap-stubs"
SWAP_ROOT="$SB/swap-root"
mkdir -p "$SWAP_HELPER" "$SWAP_STUBS" "$SWAP_ROOT"
cp "$ELECT" "$SWAP_HELPER/elect.sh"
cp "$NEEDS" "$SWAP_HELPER/notify-owner.sh"
cp "$HERE/lib.sh" "$SWAP_HELPER/lib.sh"
cat > "$SWAP_STUBS/cat" <<'EOF'
#!/usr/bin/env bash
if [[ ! -e "$SWAP_DONE" ]]; then
  mv "$SWAP_ASK" "$SWAP_ASK.opened"
  ln -s "$SWAP_SECRET" "$SWAP_ASK"
  : > "$SWAP_DONE"
fi
exec /bin/cat "$@"
EOF
chmod +x "$SWAP_STUBS/cat"
SWAP_ASK="$SWAP_ROOT/ask.md"
SWAP_SECRET="$SB/outside-secret.md"
SWAP_DONE="$SB/swap.done"
SWAP_PAYLOAD="$SB/payload.json"
SWAP_OUTPUT="$SB/swap-output.txt"
printf '%s\n' "Original election title" "ORIGINAL_ASK_BYTES=stay" > "$SWAP_ASK"
chmod 600 "$SWAP_ASK"
printf '%s\n' "SECRET_TOKEN=must-not-egress" > "$SWAP_SECRET"
PATH="$SWAP_STUBS:$PATH" SWAP_ASK="$SWAP_ASK" SWAP_SECRET="$SWAP_SECRET" SWAP_DONE="$SWAP_DONE" \
  bash "$SWAP_HELPER/elect.sh" --scratch "$SWAP_ROOT" "$SWAP_ASK" >"$SWAP_OUTPUT" 2>&1
RC_SWAP=$?
[[ $RC_SWAP -eq 0 ]] && pass "swap: exit 0" || fail "swap: expected 0, got $RC_SWAP"
[[ -L "$SWAP_ASK" ]] && pass "swap: ask path became symlink" || fail "swap: fixture did not replace ask path"
grep -q "ORIGINAL_ASK_BYTES=stay" "$SWAP_PAYLOAD" && pass "swap: original bytes reached payload" || fail "swap: original payload bytes missing"
grep -q "ORIGINAL_ASK_BYTES=stay" "$SWAP_OUTPUT" && pass "swap: original bytes reached output" || fail "swap: original output bytes missing"
grep -q "SECRET_TOKEN=must-not-egress" "$SWAP_PAYLOAD" && fail "swap: secret entered payload" || pass "swap: secret absent from payload"
grep -q "SECRET_TOKEN=must-not-egress" "$SWAP_OUTPUT" && fail "swap: secret entered output" || pass "swap: secret absent from output"

echo "== (d) dash-prefixed ask titles remain content =="
for DASH_TITLE in --help -h --why; do
  reset
  DASH_NAME="${DASH_TITLE#-}"
  DASH_NAME="${DASH_NAME#-}"
  DASH_ASK="$SB/dash-$DASH_NAME.md"
  DASH_OUT="$SB/dash-$DASH_NAME.out"
  printf '%s\n' "$DASH_TITLE" "DASH_BODY_TOKEN=$DASH_NAME" > "$DASH_ASK"
  chmod 600 "$DASH_ASK"
  OWNER_DISCORD_ID=123456789012345678 elect "$DASH_ASK" >"$DASH_OUT" 2>&1
  RC_DASH=$?
  [[ $RC_DASH -eq 0 ]] && pass "$DASH_TITLE: exit 0" || fail "$DASH_TITLE: expected 0, got $RC_DASH"
  [[ -f "$SB/payload.json" ]] && pass "$DASH_TITLE: notifier executed" || fail "$DASH_TITLE: notifier did not execute"
  DASH_SENT="$(jq -r '.content' "$SB/payload.json" 2>/dev/null)"
  [[ "$DASH_SENT" == "<@123456789012345678> **NEEDS ANDREW** — $DASH_TITLE" ]] \
    && pass "$DASH_TITLE: title sent as content" || fail "$DASH_TITLE: wrong content [$DASH_SENT]"
  grep -q "requires a value\|Usage:" "$DASH_OUT" && fail "$DASH_TITLE: parsed as a control" || pass "$DASH_TITLE: no false control parsing"
done
reset

echo "== (e) no parallel Ask+ping wording in relevant cards =="
CARDS=(
  "$ROOT/skills/orchestrate/references/seat-cards/roll.md"
  "$ROOT/skills/orchestrate/references/seat-cards/director.md"
  "$ROOT/skills/orchestrate/references/director-seat.md"
  "$ROOT/skills/orchestrate/references/second-harness-seat-form.md"
)
# Builder forms pose no election, so only the wording that must be absent applies to them.
BUILDER_FORM="$ROOT/skills/orchestrate/references/second-harness-builder-form.md"
HIT=0
for CARD in "${CARDS[@]}" "$BUILDER_FORM"; do
  [[ -f "$CARD" ]] || { fail "missing card $CARD"; continue; }
  if grep -nE 'same breath|alongside the `AskUserQuestion`|alongside the Ask|parallel tool submission|in the same breath as every election' "$CARD" \
      | grep -vE 'elect\.sh|serialized|notify call completes'; then
    fail "parallel wording remains in $CARD"
    HIT=1
  fi
  [[ "$CARD" != "$BUILDER_FORM" ]] || continue
  if grep -q "elect.sh" "$CARD" || grep -q "notify 204" "$CARD" || grep -q "then the Ask" "$CARD" || grep -q "THEN open" "$CARD" || grep -q "then open" "$CARD"; then
    pass "$(basename "$CARD"): serialized order present"
  else
    fail "$(basename "$CARD"): serialized order not stated"
  fi
  if grep -q -- '--scratch' "$CARD"; then
    pass "$(basename "$CARD"): explicit scratch root present"
  else
    fail "$(basename "$CARD"): explicit scratch root missing"
  fi
done
[[ $HIT -eq 0 ]] && pass "no same-breath / alongside-Ask / parallel-tool wording in cards"

echo "== (f) election helper suite is wired into CI =="
# The toolkit runs this suite from ci.yml; the joint tree runs it from
# loop-seats.yml, through that workflow's recorder, so each file has its own
# exact command. One workflow file must hold both exact lines: an absent
# file, or a file with only one of the two, does not satisfy the check, and
# the step name in one file with the command in the other does not count.
STEP_NAME="      - name: test-elect.sh"
STEP_RUN="        run: bash scripts/ci/run-suite.sh --marker 'ALL SMOKE TESTS PASSED' -- bash launchd-kit/test-elect.sh"
LOOP_STEP_RUN="        run: bash \"\$RUNNER_TEMP/rec.sh\" launchd-kit/test-elect.sh -- ${STEP_RUN#*run: }"
step_run() { if [[ "$1" == loop-seats.yml ]]; then echo "$LOOP_STEP_RUN"; else echo "$STEP_RUN"; fi; }
elect_workflow() {
  local workflows="$1" wf file
  for wf in ci.yml loop-seats.yml; do
    file="$workflows/$wf"
    [[ -f "$file" ]] || continue
    if grep -Fqx "$STEP_NAME" "$file" && grep -Fqx "$(step_run "$wf")" "$file"; then
      echo "$wf"
      return 0
    fi
  done
  return 1
}

if WIRED=$(elect_workflow "$ROOT/.github/workflows"); then
  pass "CI step name and wrapped command are exact in $WIRED"
else
  fail "CI step missing: neither ci.yml nor loop-seats.yml holds both the exact step name and wrapped command"
fi

# An empty filename omits that line. Append so both can share a workflow.
# Arguments 5 and 6 replace the exact name and run lines.
check_workflow_fixture() {
  local dir="$SB/$1" expected="$2" name_file="$3" run_file="$4" actual
  local name_line="${5:-$STEP_NAME}" run_line="${6:-$(step_run "$run_file")}"
  if ! mkdir "$dir" ||
     { [[ -n "$name_file" ]] && ! printf '%s\n' "$name_line" >> "$dir/$name_file"; } ||
     { [[ -n "$run_file" ]] && ! printf '%s\n' "$run_line" >> "$dir/$run_file"; }; then
    fail "$1: could not create workflow fixture"
    return
  fi
  if elect_workflow "$dir" >/dev/null; then
    actual=accepted
  else
    actual=refused
  fi
  if [[ "$actual" == "$expected" ]]; then
    pass "$1: $actual"
  else
    fail "$1: expected $expected, got $actual"
  fi
}

check_workflow_fixture ci-name-loop-run refused ci.yml loop-seats.yml
check_workflow_fixture loop-name-ci-run refused loop-seats.yml ci.yml
check_workflow_fixture name-only refused ci.yml ""
check_workflow_fixture run-only refused "" ci.yml
check_workflow_fixture neither-file refused "" ""
check_workflow_fixture ci-only accepted ci.yml ci.yml
check_workflow_fixture loop-only accepted loop-seats.yml loop-seats.yml
# Each file must hold its own command, not the other file's.
check_workflow_fixture loop-unrecorded refused loop-seats.yml loop-seats.yml "" "$STEP_RUN"
check_workflow_fixture ci-recorded refused ci.yml ci.yml "" "$LOOP_STEP_RUN"
# The whole line must match: one line sits inside a longer line, the other is exact.
check_workflow_fixture name-commented refused ci.yml ci.yml "#$STEP_NAME"
check_workflow_fixture name-indented refused ci.yml ci.yml "  $STEP_NAME"
check_workflow_fixture name-suffixed refused ci.yml ci.yml "$STEP_NAME (disabled)"
check_workflow_fixture run-commented refused ci.yml ci.yml "" "#$STEP_RUN"
check_workflow_fixture run-indented refused ci.yml ci.yml "" "  $STEP_RUN"
check_workflow_fixture run-suffixed refused ci.yml ci.yml "" "$STEP_RUN || true"

echo "== (g) notify-owner.sh still delivers outside elect.sh =="
reset
echo "detail" | OWNER_DISCORD_ID=123456789012345678 NOTIFY_OWNER_ENV_FILE="$ENVF" \
  bash "$NEEDS" "Approve the DNS cutover?" >/dev/null 2>"$SB/e.err"; RC_E=$?
[[ $RC_E -eq 0 ]] && pass "notify-owner exit 0" || fail "notify-owner expected 0, got $RC_E"
[[ -f "$SB/payload.json" ]] && pass "notify-owner still posted" || fail "notify-owner did not post"
reset

echo "== (h) DI11 identity — duplicate refusal and legacy passthrough =="
HOMEDIR_H="$SB/fakehome-h"; mkdir -p "$HOMEDIR_H"
PRED="$SB/pred-h"; mkdir -p "$PRED"
CUR="$SB/cur-h"; mkdir -p "$CUR"
write_id_ask() {
  local dest="$1" row="$2" qid="$3"
  printf '%s\n' "ROW: $row" "QUESTION-ID: $qid" "Should we merge DI11?" "option A: yes" "option B: park" > "$dest"
  chmod 600 "$dest"
}

# (h1) no-reply — refuses duplicate open, prints the open ask path
reset
write_id_ask "$PRED/ask-1.md" "DI11" "one-channel"
write_id_ask "$CUR/ask-2.md" "DI11" "one-channel"
HOME="$HOMEDIR_H" OWNER_DISCORD_ID=123456789012345678 CURL_STUB_HTTP=204 \
  bash "$ELECT" --scratch "$CUR" --inherit "$PRED" "$CUR/ask-2.md" \
  >"$SB/h1.out" 2>"$SB/h1.err"; RC_H1=$?
[[ $RC_H1 -eq 2 ]] && pass "h1 open-dup: exit 2" || fail "h1 open-dup: expected 2, got $RC_H1"
grep -q "elect_duplicate_open_ask" "$SB/h1.err" && pass "h1 open-dup: token" || fail "h1 open-dup: no token"
grep -q "$PRED/ask-1.md" "$SB/h1.err" && pass "h1 open-dup: ask path" || fail "h1 open-dup: no ask path"
grep -q "elect: ask begin" "$SB/h1.out" && fail "h1 open-dup: asked anyway" || pass "h1 open-dup: no ask emit"
[[ ! -f "$SB/curl.log" ]] && pass "h1 open-dup: curl not called" || fail "h1 open-dup: contacted endpoint"

# (h2) reply-present — refuses and prints the reply path
reset
write_id_ask "$PRED/ask-1.md" "DI11" "one-channel"
printf '%s\n' "already answered: keep one channel" > "$PRED/reply-1.md"
chmod 600 "$PRED/reply-1.md"
write_id_ask "$CUR/ask-2.md" "DI11" "one-channel"
HOME="$HOMEDIR_H" OWNER_DISCORD_ID=123456789012345678 CURL_STUB_HTTP=204 \
  bash "$ELECT" --scratch "$CUR" --inherit "$PRED" "$CUR/ask-2.md" \
  >"$SB/h2.out" 2>"$SB/h2.err"; RC_H2=$?
[[ $RC_H2 -eq 2 ]] && pass "h2 reply: exit 2" || fail "h2 reply: expected 2, got $RC_H2"
grep -q "elect_reply_exists" "$SB/h2.err" && pass "h2 reply: token" || fail "h2 reply: no token"
grep -q "$PRED/reply-1.md" "$SB/h2.err" && pass "h2 reply: reply path" || fail "h2 reply: no reply path"
grep -q "elect: ask begin" "$SB/h2.out" && fail "h2 reply: asked anyway" || pass "h2 reply: no ask emit"
[[ ! -f "$SB/curl.log" ]] && pass "h2 reply: curl not called" || fail "h2 reply: contacted endpoint"

# (h3) no-match — fires as today
reset
write_id_ask "$PRED/ask-1.md" "DI11" "other-question"
write_id_ask "$CUR/ask-2.md" "DI11" "one-channel"
HOME="$HOMEDIR_H" OWNER_DISCORD_ID=123456789012345678 CURL_STUB_HTTP=204 \
  bash "$ELECT" --scratch "$CUR" --inherit "$PRED" "$CUR/ask-2.md" \
  >"$SB/h3.out" 2>"$SB/h3.err"; RC_H3=$?
[[ $RC_H3 -eq 0 ]] && pass "h3 no-match: exit 0" || fail "h3 no-match: expected 0, got $RC_H3"
grep -q "elect: ask begin" "$SB/h3.out" && pass "h3 no-match: ask emitted" || fail "h3 no-match: no ask"
grep -q "elect_duplicate_open_ask" "$SB/h3.err" && fail "h3 no-match: false duplicate" || pass "h3 no-match: no dup token"
grep -q "discord-notify: ok (204)" "$SB/h3.out" && pass "h3 no-match: 204" || fail "h3 no-match: no 204"

# (h4) legacy ask without ids — fires as today even with a matching-row inherit
reset
write_id_ask "$PRED/ask-1.md" "DI11" "one-channel"
printf '%s\n' "Should we merge DH7?" "ASK_BODY_TOKEN=elect-legacy-unique" "option A: yes" > "$CUR/ask.md"
chmod 600 "$CUR/ask.md"
HOME="$HOMEDIR_H" OWNER_DISCORD_ID=123456789012345678 CURL_STUB_HTTP=204 \
  bash "$ELECT" --scratch "$CUR" --inherit "$PRED" "$CUR/ask.md" \
  >"$SB/h4.out" 2>"$SB/h4.err"; RC_H4=$?
[[ $RC_H4 -eq 0 ]] && pass "h4 legacy: exit 0" || fail "h4 legacy: expected 0, got $RC_H4"
grep -q "ASK_BODY_TOKEN=elect-legacy-unique" "$SB/h4.out" && pass "h4 legacy: content" || fail "h4 legacy: no content"
grep -q "elect_duplicate_open_ask" "$SB/h4.err" && fail "h4 legacy: refused" || pass "h4 legacy: not refused"

# WRAP packet records open elections and names --inherit
grep -q 'every open election as `row, question id, ask path, reply present y/n`' \
  "$ROOT/skills/orchestrate/references/seat-cards/roll-wrap.md" \
  && pass "h5 wrap: election record clause" || fail "h5 wrap: election record clause missing"
grep -q 'elect.sh --inherit' "$ROOT/skills/orchestrate/references/seat-cards/roll-wrap.md" \
  && pass "h5 wrap: --inherit named" || fail "h5 wrap: --inherit missing"
reset


echo
if [[ $FAILURES -eq 0 ]]; then
  echo "ALL SMOKE TESTS PASSED"
else
  echo "$FAILURES FAILURES"
fi
exit $FAILURES
