#!/usr/bin/env bash
# test-quote-word.sh — isolated unit test for quote_word (scripts/launch-seat.sh)
# ASCII, UTF-8, tab, newline, empty, brackets under bash 3.2 and 5.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAUNCH="$HERE/scripts/launch-seat.sh"

FAILURES=0
pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
assert_eq() {
  local want="$1" got="$2" label="$3"
  if [ "$want" = "$got" ]; then
    pass "$label"
  else
    fail "$label (wanted [$want] hex=$(to_hex "$want"), got [$got] hex=$(to_hex "$got"))"
  fi
}

resolve_path() {
  local p="$1"
  if command -v realpath >/dev/null 2>&1; then
    realpath "$p"
  elif command -v readlink >/dev/null 2>&1; then
    readlink -f "$p" 2>/dev/null || printf '%s\n' "$p"
  else
    printf '%s\n' "$p"
  fi
}

BASHES=()
SEEN=()
for cand in "$(command -v bash 2>/dev/null || true)" "/bin/bash"; do
  [ -n "$cand" ] && [ -x "$cand" ] || continue
  res=$(resolve_path "$cand")
  already=0
  for s in ${SEEN[@]+"${SEEN[@]}"}; do
    if [ "$s" = "$res" ]; then already=1; break; fi
  done
  if [ "$already" -eq 0 ]; then
    SEEN+=("$res")
    ver=$("$cand" -c 'printf "%s" "${BASH_VERSION%%.*}"' 2>/dev/null || echo "unknown")
    BASHES+=("$cand:$ver")
  fi
done

if [ ${#BASHES[@]} -eq 0 ]; then
  fail "no bash interpreters found"
elif [ ${#BASHES[@]} -eq 1 ]; then
  printf 'NOTE: only one bash found\n'
fi

to_hex() {
  if command -v od >/dev/null 2>&1; then
    printf '%s' "$1" | od -An -tx1 | tr -d ' \n\t\r'
  elif command -v xxd >/dev/null 2>&1; then
    printf '%s' "$1" | xxd -p | tr -d ' \n\t\r'
  fi
}

get_quoted() {
  local b="$1" word="$2"
  "$b" -c '
    eval "$(awk '"'"'
      /^quote_word\(\)/ { keep=1 }
      keep { print }
      keep && /^}/ { keep=0 }
    '"'"' "'"$LAUNCH"'")"
    q=""
    quote_word q "$1"
    printf "%sY" "$q"
  ' _ "$word" 2>&1 || { printf 'ERR'; return 1; }
}

# Round trip: eval the quoted text under shell $1 and compare the bytes to $2.
roundtrip() {
  local b="$1" word="$2" label="$3" q out
  q=${4%Y}
  out=$("$b" -c 'eval "printf %sY $1"' _ "$q" 2>&1) || true
  assert_eq "$word" "${out%Y}" "$label round-trip"
}

for bspec in "${BASHES[@]}"; do
  b=${bspec%%:*}
  ver=${bspec#*:}
  echo "=== quote_word tests under bash $ver ($b) ==="
  # empty
  raw=$(get_quoted "$b" ""); got=${raw%Y}
  assert_eq "''" "$got" "empty under $ver"
  roundtrip "$b" "" "empty under $ver" "$raw"
  # tab — contract (scripts/launch-seat.sh:44-46) specifies bash 4+ quoting / quoting ASCII bytes
  raw=$(get_quoted "$b" $'\t'); got=${raw%Y}
  assert_eq "\$'\\t'" "$got" "tab under $ver"
  roundtrip "$b" $'\t' "tab under $ver" "$raw"
  # newline — contract (scripts/launch-seat.sh:44-46) specifies bash 4+ quoting / quoting ASCII bytes
  raw=$(get_quoted "$b" $'\n'); got=${raw%Y}
  assert_eq "\$'\\n'" "$got" "newline under $ver"
  roundtrip "$b" $'\n' "newline under $ver" "$raw"
  # brackets
  raw=$(get_quoted "$b" '[foo]'); got=${raw%Y}
  assert_eq '\[foo\]' "$got" "brackets under $ver"
  roundtrip "$b" '[foo]' "brackets under $ver" "$raw"
  # ascii
  raw=$(get_quoted "$b" 'hello'); got=${raw%Y}
  assert_eq "hello" "$got" "ascii under $ver"
  roundtrip "$b" 'hello' "ascii under $ver" "$raw"
  raw=$(get_quoted "$b" '~'); got=${raw%Y}
  assert_eq '\~' "$got" "lone tilde under $ver"
  roundtrip "$b" '~' "lone tilde under $ver" "$raw"
  # utf-8
  raw=$(get_quoted "$b" 'café'); got=${raw%Y}
  assert_eq "café" "$got" "utf8-é under $ver"
  roundtrip "$b" 'café' "utf8-é under $ver" "$raw"
  raw=$(get_quoted "$b" '中文'); got=${raw%Y}
  assert_eq "中文" "$got" "utf8-中文 under $ver"
  roundtrip "$b" '中文' "utf8-中文 under $ver" "$raw"
  # ascii specials that trigger \ escapes (direct %q path)
  raw=$(get_quoted "$b" '$HOME'); got=${raw%Y}
  assert_eq '\$HOME' "$got" "dollar under $ver"
  roundtrip "$b" '$HOME' "dollar under $ver" "$raw"
  raw=$(get_quoted "$b" '`id`'); got=${raw%Y}
  assert_eq '\`id\`' "$got" "backtick under $ver"
  roundtrip "$b" '`id`' "backtick under $ver" "$raw"
  raw=$(get_quoted "$b" '"hi"'); got=${raw%Y}
  assert_eq '\"hi\"' "$got" "dquote under $ver"
  roundtrip "$b" '"hi"' "dquote under $ver" "$raw"
  raw=$(get_quoted "$b" 'a\b'); got=${raw%Y}
  assert_eq 'a\\b' "$got" "backslash under $ver"
  roundtrip "$b" 'a\b' "backslash under $ver" "$raw"
  # mixed: controls + utf8 + specials (per-byte path)
  raw=$(get_quoted "$b" $'a b\tc\n[d]é'); got=${raw%Y}
  # According to contract: tab and newline must be quoted, not raw unescaped bytes 0x09 and 0x0a
  want_mixed="\$'a b\\tc\\n[d]é'"
  assert_eq "$want_mixed" "$got" "mixed under $ver"
  roundtrip "$b" $'a b\tc\n[d]é' "mixed under $ver" "$raw"
  # other control bytes, quote and backslash inside a control word (bash 5 %q form)
  raw=$(get_quoted "$b" $'\001\177\033\'\\ x'); got=${raw%Y}
  assert_eq "\$'\\001\\177\\E\\'\\\\ x'" "$got" "ctrl-misc under $ver"
  roundtrip "$b" $'\001\177\033\'\\ x' "ctrl-misc under $ver" "$raw"
  # DEL alone must select the control-word path.
  raw=$(get_quoted "$b" $'x\177'); got=${raw%Y}
  assert_eq "\$'x\\177'" "$got" "DEL-only under $ver"
  roundtrip "$b" $'x\177' "DEL-only under $ver" "$raw"
  # Compare every ASCII control byte with bash 4+ and round-trip on every bash.
  for code in {1..31} 127; do
    printf -v byte '%b' "\\$(printf '%03o' "$code")"
    word="x${byte}y"
    printf -v label 'control 0x%02x under %s' "$code" "$ver"
    raw=$(get_quoted "$b" "$word"); got=${raw%Y}
    if [ "$ver" -ge 4 ]; then
      want=$("$b" -c 'printf %q "$1"' _ "$word")
      assert_eq "$want" "$got" "$label vs bash %q"
    fi
    roundtrip "$b" "$word" "$label" "$raw"
  done
done

if [ "$FAILURES" -ne 0 ]; then
  exit 1
fi
printf 'ALL TESTS PASSED\n'
