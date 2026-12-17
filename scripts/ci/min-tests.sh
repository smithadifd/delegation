#!/usr/bin/env bash
# Run one test command and fail unless it passed at least N tests.
#
# Usage: bash scripts/ci/min-tests.sh (--pytest | --shell) N -- COMMAND [ARGS...]
#
# N is a decimal integer from 1 up, with no leading zero. The command's
# output (stdout and stderr together) is shown as it runs, then counted:
#   --pytest  the last pytest summary line, such as
#             "83 passed, 2 skipped in 4.10s", must count at least N passed
#             and no failed or error;
#   --shell   at least N lines must begin with "PASS: ", and one line must
#             be exactly "ALL TESTS PASSED".
# A failure or error count, or no summary or marker at all, counts as zero
# passed. A nonzero exit from the command is returned unchanged. A run that
# counted fewer than N passed exits 1. A usage error exits 2 and runs nothing.
set -uo pipefail

usage() {
  echo "usage: bash scripts/ci/min-tests.sh (--pytest | --shell) N -- COMMAND [ARGS...]" >&2
  exit 2
}
[ "$#" -ge 4 ] || usage
mode=$1
minimum=$2
case "$mode" in
  --pytest | --shell) ;;
  *) usage ;;
esac
[[ "$minimum" =~ ^[1-9][0-9]*$ ]] || usage
[ "$3" = -- ] || usage
shift 3

output=$(mktemp "${TMPDIR:-/tmp}/min-tests.XXXXXX") || exit 1
trap 'rm -f "$output"' EXIT
"$@" 2>&1 | tee "$output"
statuses=("${PIPESTATUS[@]}")
[ "${statuses[0]}" -eq 0 ] || exit "${statuses[0]}"
[ "${statuses[1]}" -eq 0 ] || exit "${statuses[1]}"

passed=$(awk -v mode="$mode" '
  mode == "--shell" && /^PASS: / { passed++ }
  mode == "--shell" && $0 == "ALL TESTS PASSED" { complete = 1 }
  # A pytest summary: comma-separated counts with label words, then the time.
  # Each one replaces the one before, so the last summary is the result.
  mode == "--pytest" && /^(=+ )?[0-9]+ [a-z]+( [a-z]+)*(, [0-9]+ [a-z]+( [a-z]+)*)* in [0-9]+([.][0-9]+)?s( \([0-9]+:[0-9][0-9](:[0-9][0-9])?\))?( =+)?$/ {
    complete = 1
    passed = 0
    failed = 0
    for (i = 2; i <= NF; i++) {
      token = $i
      sub(/,$/, "", token)
      if (token == "passed" && $(i - 1) ~ /^[0-9]+$/) passed = $(i - 1) + 0
      if (token == "failed" || token == "error" || token == "errors") failed = 1
    }
  }
  END { print (complete && !failed) ? passed + 0 : 0 }
' "$output") || exit 1
if [ "$passed" -lt "$minimum" ]; then
  echo "min-tests: counted $passed passed, expected at least $minimum" >&2
  exit 1
fi
echo "min-tests: $passed passed (minimum $minimum)"
