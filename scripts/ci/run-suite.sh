#!/usr/bin/env bash
# Require both a successful command and evidence that its suite completed.
#
# With `--exec-proof CALLER` the command must be exactly `bash CALLER`. The
# suite then runs with a recorder (scripts/ci/exec-proof/) that logs every
# bash script, Python script and pytest test file it starts, and after the
# suite finishes check-exec-proof.py refuses each inventory exemption naming
# CALLER that the run did not start. The suite's own failure status wins.
set -uo pipefail

usage() {
  echo "Usage: $0 (--marker 'exact line' | --min-tests N) [--exec-proof CALLER] -- command [args...]" >&2
  echo "       with --exec-proof the command must be exactly: bash CALLER" >&2
  exit 2
}
[ "$#" -ge 4 ] || usage
mode=$1
expected=$2
shift 2
proof_caller=
if [ "$1" = --exec-proof ]; then
  [ "$#" -ge 2 ] && [ -n "$2" ] || usage
  proof_caller=$2
  shift 2
  [ "$#" -eq 3 ] && [ "$2" = bash ] && [ "$3" = "$proof_caller" ] || usage
fi
[ "${1-}" = -- ] || usage
shift
[ "$#" -gt 0 ] || usage
case "$mode" in
  --marker) [[ -n "$expected" && "$expected" != *$'\n'* ]] || usage ;;
  --min-tests) [[ "$expected" =~ ^[1-9][0-9]*$ ]] || usage ;;
  *) usage ;;
esac

scratch=$(mktemp -d "${TMPDIR:-/tmp}/run-suite.XXXXXX") || exit 1
trap 'rm -f "$scratch/output" "$scratch/exec.log"; rmdir "$scratch"' EXIT

# Exit with the suite's status, after the exec proof when one was asked for.
finish() {
  local status=$1 proof_rc=0
  if [ -n "$proof_caller" ]; then
    python3 -E "$root/scripts/ci/check-exec-proof.py" --root "$root" \
      --caller "$proof_caller" --log "$scratch/exec.log" \
      --suite-status "$status" || proof_rc=$?
    [ "$status" -ne 0 ] || status=$proof_rc
  fi
  exit "$status"
}

if [ -n "$proof_caller" ]; then
  root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P) || exit 1
  : > "$scratch/exec.log" || exit 1
  BASH_ENV="$root/scripts/ci/exec-proof/bash-env.sh" \
    RUN_SUITE_EXEC_LOG="$scratch/exec.log" \
    PYTHONPATH="$root/scripts/ci/exec-proof${PYTHONPATH:+:$PYTHONPATH}" \
    "$@" 2>&1 | tee "$scratch/output"
  statuses=("${PIPESTATUS[@]}")
else
  "$@" 2>&1 | tee "$scratch/output"
  statuses=("${PIPESTATUS[@]}")
fi
# Preserve the command's status even if it printed a valid completion line.
if [ "${statuses[0]}" -ne 0 ]; then
  finish "${statuses[0]}"
fi
[ "${statuses[1]}" -eq 0 ] || finish "${statuses[1]}"

case "$mode" in
  --marker)
    if ! grep -Fqx -- "$expected" "$scratch/output"; then
      echo "run-suite: missing exact completion line: $expected" >&2
      finish 1
    fi
    ;;
  --min-tests)
    # Accept the completion summaries emitted by unittest and pytest. The
    # command status remains authoritative; contradictory pytest counts are
    # rejected only on the final summary. Warning text is not a test result.
    if ! awk -v minimum="$expected" '
      /^Ran [0-9]+ tests?( in .*)?$/ { if ($2 >= minimum) unittest_count = 1 }
      /^OK( \(skipped=[0-9]+\))?$/ { unittest_status = 1 }
      /^NO TESTS RAN$/ { no_tests = 1 }
      # A summary is a comma-separated list of numeric counts with one or
      # more label words, then "in <seconds>s", optionally a clock and equals.
      # Every recognized summary replaces the previous result, even no passes.
      /^(=+ )?[0-9]+ [a-z]+( [a-z]+)*(, [0-9]+ [a-z]+( [a-z]+)*)* in [0-9]+([.][0-9]+)?s( \([0-9]+:[0-9][0-9](:[0-9][0-9])?\))?( =+)?$/ {
        pytest_count = 0
        pytest_failure = 0
        for (i = 1; i <= NF; i++) {
          token = $i
          gsub(/[,;]/, "", token)
          if (token == "passed" && i > 1 && $(i - 1) ~ /^[0-9]+$/ &&
              $(i - 1) >= minimum) {
            pytest_count = 1
          }
          # Any failure word in a count label refuses, even "subtests failed".
          if (token == "failed" || token == "error" || token == "errors") {
            pytest_failure = 1
          }
        }
      }
      END {
        unittest_ok = unittest_count && unittest_status && !no_tests
        pytest_ok = pytest_count && !pytest_failure
        exit !(unittest_ok || pytest_ok)
      }
    ' "$scratch/output"; then
      echo "run-suite: expected at least $expected passing unittest or pytest tests" >&2
      finish 1
    fi
    ;;
esac
finish 0
