#!/usr/bin/env bash
# scripts/roll-verify.sh — run the builder return check and print ONE summary line;
# on a nonzero exit, stderr also names the first refusal and the output file.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHECKER="$SCRIPT_DIR/../skills/orchestrate/builder_return_check.py"

usage() {
  cat <<'EOF'
usage: roll-verify.sh --row ID --wt PATH --handback FILE [--base SHA] [--round N] [--round-base SHA] [--snapshot PATH]

Runs skills/orchestrate/builder_return_check.py <wt> --handback <file> --base <base>,
writes its full output to return-check-<ID>.out beside the hand-back, and prints
one line:
  <ID> return_check rc=<n> commits=<n> files=<n> +<adds>/-<dels> handback=<first line, 100 chars>
commits and the file/line counts are against the same base. When the checker's
stdout holds exactly one guard summary line (builder_return_check: guard_refusals
named=N exempt=N unnamed=N files=N), the line carries guard=<named>/<exempt>/<unnamed>
just before handback=; otherwise (none, several, or one on stderr only) it has
no guard field. The output file holds the checker's stderr, then its stdout.
The exit status is the checker's, with one addition: when the checker exits 0 but
the hand-back's first line is a BLOCKED heading and the branch has no commit past
the base (or the commit count cannot be read), the exit is 2, the summary line
shows rc=2, and the output file gains the line
refuse_builder_return: roll_verify_blocked_no_commit (...), which the reason
line below then names. Exit 0 means the build produced the work the row asked for.
The BLOCKED heading grammar: the first line is one to six # characters, one space,
text whose last word is BLOCKED (a word is set off by a space or a colon; the
heading may be just BLOCKED), then optional trailing spaces, tabs or a carriage
return. A BLOCKED hand-back that has commits, or a checker exit that is not 0,
is left to the checker's status.

When the checker exits nonzero, two more lines go to stderr, after the
summary line: roll_verify_reason: <the first output-file line that starts
with "refuse_builder_return: ", cut to 1000 characters, with control
characters other than tab shown as ?>, or "none found" when no line starts
that way, or "output unreadable"; then roll_verify_output: <the output
file's path>. The reason line is advisory: a file path holding a newline can
make an earlier line look like a refusal, so nothing may decide on it; read
the output file. On exit 0 neither line is written, and roll-verify's own
refusals before the checker runs write neither.

The base is the full 40-hex commit id recorded once for the row, at its first
dispatch, before any lane of the row ran: the row's dispatch record
<scratch>/dispatch/<row>.base (one line: the id, then a newline), which
roll-dispatch.sh and lane-launch.sh write. The record is found from the
hand-back path's shape, <scratch>/handback/<row>-r<N>/<file>, read from its
canonical spelling: the directory is resolved (single-dot and double-dot
segments, symlinked parents), the file name kept, and that path is the one
the checker gets, so an equivalent spelling finds the same records; every round of
the row reads the same record. For canonical fixes --base must equal the record
(roll_verify_base_conflict), never replace it. Standalone legacy --base supplies
a full lowercase 40-hex commit id (roll_verify_base_invalid). Missing records
(roll_verify_base_record_missing) and malformed records
(roll_verify_base_record_malformed) refuse.
Every refusal exits 2 before the checker runs; no ref is read in its place.

A fix round rendered from the receipt store has a findings record,
<scratch>/dispatch/<row>-r<N>.findings, which mk-builder-brief.py writes for the
same <row>-r<N> the hand-back path names. When it exists (a symlink counts, and
the checker refuses it), the checker gets --findings-record <that path> and
refuses a hand-back with fewer Siblings lines than the record's findings.

Fix rounds (numeric round >=2) read <scratch>/dispatch/<row>-r<N>.head,
written before launch, never a hand-back claim. --round-base must equal that
record; it cannot replace it. --round must agree with the canonical identity.
The record is exactly SHA LF, optionally followed by "ROUND KIND: evidence-only"
LF, then optionally "DIFF MAIN: " SHA LF. No duplicates, reordering or near
misses; read at most 120 bytes (maximum valid length 119). Old SHA-only records
remain ordinary and conservative. No verifier flag can elect kind or main.
The checker keeps B for progress ancestry, S for round-local counts, and uses
D=merge-base(M,HEAD) for every whole-row scan when pinned M is integrated into
HEAD; otherwise D=B. Elected but invalid M refuses, never falls back.
Only zero-commit, unchanged, clean evidence-only returns waive the commit rule.
They use the protected dispatch/<row>-r<N>.snapshot.json, automatically, for
canonical file and directory inputs; a conflicting --snapshot refuses.
Every other evidence gate still runs on fresh complete proof. All fixes need
one unfenced column-zero STATUS: DONE and no first-line BLOCKED heading.
Ordinary fix directories need --snapshot. Round 1 retains its legacy behavior.
EOF
}

row="" wt="" handback="" base="" base_given=0
round="" round_base="" round_base_given=0 snapshot="" snapshot_given=0
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --row|--wt|--handback|--base|--round|--round-base|--snapshot)
      if [ $# -lt 2 ]; then echo "roll-verify: $1 needs a value" >&2; exit 2; fi
      case "$1" in
        --row) row="$2" ;;
        --wt) wt="$2" ;;
        --handback) handback="$2" ;;
        --base) base="$2"; base_given=1 ;;
        --round) round="$2" ;;
        --round-base) round_base="$2"; round_base_given=1 ;;
        --snapshot) snapshot="$2"; snapshot_given=1 ;;
      esac
      shift 2 ;;
    *) echo "roll-verify: unrecognized argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done
if [ -z "$row" ] || [ -z "$wt" ] || [ -z "$handback" ]; then
  echo "roll-verify: --row, --wt and --handback are required" >&2
  exit 2
fi
if [ "$base_given" -eq 1 ] && ! [[ "$base" =~ ^[0-9a-f]{40}$ ]]; then
  echo "roll_verify_base_invalid: --base must be a full 40-hex commit id, not $base" >&2
  exit 2
fi

# Canonical before anything is derived from it: the meta, base and findings
# records come from the path's shape, and an equivalent spelling (a ./ or
# ../ segment, a symlinked parent) must not skip them. The checker is given
# the same path.
handback="$(python3 -I -c '
import os, re, sys
path = sys.argv[1]
if not os.path.isabs(path):
    path = os.path.join(os.getcwd(), path)
resolved = os.path.realpath(path)
match = re.fullmatch(r".+-r([0-9]+)", os.path.basename(resolved))
if os.path.isdir(path) and os.path.basename(os.path.dirname(resolved)) == "handback" and match and int(match[1]) >= 2:
    print(resolved)
    raise SystemExit(0)
head, tail = os.path.split(path)
if tail in ("", ".", ".."):
    print(os.path.realpath(path))
else:
    print(os.path.join(os.path.realpath(head), tail))
' "$handback")"
# Only fix identities use corrected directory discovery. Keep the legacy
# directory spelling, raw round suffix and checker argv unchanged.
fix=0
fix_dir=0
identity_invalid=0
head_record=""
progress_args=()
candidate="$(dirname "$handback")"
if [ -d "$handback" ]; then candidate="$handback"; fi
candidate_name="$(basename "$candidate")"
identity_round=""
if [ "$(basename "$(dirname "$candidate")")" = handback ] && [[ "$candidate_name" =~ ^(.+)-r([0-9]+)$ ]]; then
  identity_row="${BASH_REMATCH[1]}"
  identity_round="${BASH_REMATCH[2]}"
  if [[ "$identity_round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then
    fix=1
    if [ "$identity_row" != "$row" ] || { [ ! -d "$handback" ] && [ "$(basename "$handback")" != "handback-${identity_row}.md" ]; }; then
      identity_invalid=1
    fi
    if [ -d "$handback" ]; then fix_dir=1; fi
    head_record="$(dirname "$(dirname "$candidate")")/dispatch/${candidate_name}.head"
  fi
fi
if [ -n "$round" ]; then
  if ! [[ "$round" =~ ^[0-9]+$ ]]; then
    identity_invalid=1
  else
    if [[ "$round" =~ ^0*([2-9]|[1-9][0-9]+)$ ]]; then fix=1; fi
    if [ -n "$identity_round" ] && ! python3 -I -c 'import sys; sys.exit(0 if int(sys.argv[1]) == int(sys.argv[2]) else 1)' "$round" "$identity_round"; then
      identity_invalid=1
    fi
  fi
fi
out="$(dirname "$handback")/return-check-${row}.out"
# The whole-row base, meta and findings retain their existing discovery.
# Only fix-directory mode corrects the legacy dirname-only discovery.
meta_args=()
findings_args=()
base_record=""
findings_record=""
lane_dir="$(dirname "$handback")"
if [ "$fix_dir" -eq 1 ]; then
  lane_dir="$handback"
  out="$handback/return-check-${row}.out"
fi
lane_name="$(basename "$lane_dir")"
if [ "$(basename "$(dirname "$lane_dir")")" = handback ] && [[ "$lane_name" =~ ^(.+)-r([0-9]+)$ ]]; then
  scratch_dir="$(dirname "$(dirname "$lane_dir")")"
  meta="$scratch_dir/${BASH_REMATCH[1]}/run-r${BASH_REMATCH[2]}.meta"
  base_record="$scratch_dir/dispatch/${BASH_REMATCH[1]}.base"
  findings_record="$scratch_dir/dispatch/${BASH_REMATCH[1]}-r${BASH_REMATCH[2]}.findings"
  if [ -f "$meta" ]; then
    meta_args=(--meta "$meta")
  fi
  if [ -e "$findings_record" ] || [ -L "$findings_record" ]; then
    findings_args=(--findings-record "$findings_record")
  fi
fi
# The gate's base: --base when given, else the dispatch record. Nothing falls
# back to a ref: a lane can move origin/main and main.
if [ "$base_given" -eq 0 ] || { [ "$fix" -eq 1 ] && [ -n "$base_record" ]; }; then
  if [ -z "$base_record" ] || { [ ! -e "$base_record" ] && [ ! -L "$base_record" ]; }; then
    echo "roll_verify_base_record_missing: no dispatch record ${base_record:-for $handback}; pass --base" >&2
    exit 2
  fi
  base_rc=0
  recorded_base=$(python3 -I -c '
import os, re, stat, sys
try:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except OSError:
    raise SystemExit(1)
with os.fdopen(fd, "rb") as handle:
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        raise SystemExit(1)
    data = handle.read(42)
if not re.fullmatch(rb"[0-9a-f]{40}\n", data):
    raise SystemExit(1)
sys.stdout.write(data.decode("ascii").strip())
' "$base_record") || base_rc=$?
  if [ "$base_rc" -ne 0 ]; then
    echo "roll_verify_base_record_malformed: $base_record must be a regular file holding one full 40-hex commit id and a newline" >&2
    exit 2
  fi
  if [ "$base_given" -eq 1 ] && [ "$base" != "$recorded_base" ]; then
    echo "roll_verify_base_conflict: --base differs from the protected row record" >&2
    exit 2
  fi
  base="$recorded_base"
fi
if [ "$identity_invalid" -eq 1 ] || { [ "$snapshot_given" -eq 1 ] && [ "$fix" -ne 1 ]; }; then
  echo "roll_verify_round_identity_invalid: round, row and hand-back identity must agree" >&2
  exit 2
fi
if [ "$fix" -eq 1 ]; then
  if [ -z "$head_record" ] || { [ ! -e "$head_record" ] && [ ! -L "$head_record" ]; }; then
    echo "roll_verify_round_head_record_missing: no trusted launch record for $handback" >&2
    exit 2
  fi
  head_rc=0
  launch_fields=$(python3 -I -c '
import os, re, stat, sys
try:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode) or not os.fstat(handle.fileno()).st_mode & 0o444:
            raise SystemExit(1)
        data = handle.read(120)
except OSError:
    raise SystemExit(1)
match = re.fullmatch(rb"([0-9a-f]{40})\n(ROUND KIND: evidence-only\n)?(?:DIFF MAIN: ([0-9a-f]{40})\n)?", data)
if match is None:
    raise SystemExit(1)
print(match[1].decode("ascii"))
print("evidence-only" if match[2] else "code")
print(match[3].decode("ascii") if match[3] else "-")
' "$head_record") || head_rc=$?
  if [ "$head_rc" -ne 0 ]; then
    echo "roll_verify_round_head_record_malformed: $head_record must be one regular SHA record" >&2
    exit 2
  fi
  progress_base="${launch_fields%%$'\n'*}"
  remaining="${launch_fields#*$'\n'}"
  round_kind="${remaining%%$'\n'*}"
  diff_main="${remaining#*$'\n'}"
  if [ "$round_base_given" -eq 1 ]; then
    if ! [[ "$round_base" =~ ^[0-9a-f]{40}$ ]]; then
      echo "roll_verify_round_base_invalid: --round-base needs a full 40-hex commit id" >&2
      exit 2
    fi
    if [ "$round_base" != "$progress_base" ]; then
      echo "roll_verify_round_base_conflict: --round-base differs from the launch record" >&2
      exit 2
    fi
  fi
  progress_args=(--progress-base "$progress_base")
  if [ "$round_kind" = code ] && [ "$snapshot_given" -eq 1 ] && [ "$fix_dir" -ne 1 ]; then
    echo "roll_verify_round_identity_invalid: ordinary snapshots need a fix directory" >&2
    exit 2
  fi
  if [ "$round_kind" = evidence-only ]; then
    protected_snapshot="${head_record%.head}.snapshot.json"
    if [ "$snapshot_given" -eq 1 ] && [ "$(python3 -I -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$snapshot")" != "$protected_snapshot" ]; then
      echo "roll_verify_snapshot_conflict: evidence-only needs the protected snapshot" >&2
      exit 2
    fi
    handback="$lane_dir"
    out="$lane_dir/return-check-${row}.out"
    snapshot="$protected_snapshot"
    snapshot_given=1
    meta_args=()
    progress_args+=(--round-kind evidence-only)
  fi
  if [ "$diff_main" != "-" ]; then progress_args+=(--diff-main "$diff_main"); fi
  if [ "$snapshot_given" -eq 1 ]; then progress_args+=(--snapshot "$snapshot"); fi
elif [ "$round_base_given" -eq 1 ]; then
  echo "roll_verify_round_base_not_applicable: --round-base is fix-round-only" >&2
  exit 2
fi
rc=0
# stdout is kept apart: stderr carries file paths, which may hold a newline,
# so only stdout may supply the guard summary.
# Made beside the output file: the default temp dir may not be writable
# (a sandboxed lane), while the hand-back directory is.
checker_stdout="$(mktemp "${out}.stdout.XXXXXX")"
trap 'rm -f "$checker_stdout"' EXIT
python3 "$CHECKER" "$wt" --handback "$handback" ${meta_args[@]+"${meta_args[@]}"} --base "$base" ${findings_args[@]+"${findings_args[@]}"} ${progress_args[@]+"${progress_args[@]}"} > "$checker_stdout" 2> "$out" || rc=$?
cat "$checker_stdout" >> "$out"

if [ "$fix" -eq 1 ]; then
  commits="?" files="?" adds="?" dels="?" first="" heading=0
  metrics_rc=0
  metrics=$(python3 -I -c '
import json, sys
def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result
try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        records = [line for line in handle if line.startswith("builder_return_check: round_progress")]
    if len(records) != 1:
        raise ValueError("missing/duplicate progress")
    prefix = "builder_return_check: round_progress "
    if not records[0].startswith(prefix):
        raise ValueError("prefix")
    record = json.loads(records[0][len(prefix):], object_pairs_hook=unique)
    counts = ("commits", "files", "additions", "deletions")
    if type(record) is not dict or set(record) != {*counts, "first", "blocked_heading"}:
        raise ValueError("schema")
    if any(type(record[key]) is not int or record[key] < 0 for key in counts):
        raise ValueError("counts")
    if type(record["first"]) is not str or type(record["blocked_heading"]) is not bool:
        raise ValueError("text/flag")
    values = [str(record[key]) for key in counts]
    values += [str(int(record["blocked_heading"])), json.dumps(record["first"], ensure_ascii=True)[1:-1]]
    print("\t".join(values))
except (OSError, UnicodeError, ValueError, TypeError):
    raise SystemExit(1)
' "$checker_stdout") || metrics_rc=$?
  if [ "$metrics_rc" -eq 0 ]; then
    IFS=$'\t' read -r commits files adds dels heading first <<< "$metrics"
    if [ "$rc" -eq 0 ] && [ "$heading" = 1 ]; then
      rc=2
      echo "refuse_builder_return: round_handback_blocked (first-line BLOCKED heading)" >> "$out"
    fi
  elif [ "$rc" -eq 0 ]; then
    rc=2
    echo "refuse_builder_return: roll_verify_round_progress_unreadable (expected exactly one valid stdout progress record)" >> "$out"
  fi
else
commits=$(git -C "$wt" rev-list --count "$base..HEAD" 2>/dev/null || echo "?")
files=0 adds=0 dels=0
while IFS=$'\t' read -r a d _; do
  [ -n "$a" ] || continue
  files=$((files + 1))
  case "$a" in -) ;; *) adds=$((adds + a)) ;; esac
  case "$d" in -) ;; *) dels=$((dels + d)) ;; esac
done < <(git -C "$wt" diff --numstat --no-renames "$base...HEAD" 2>/dev/null || true)

# A hand-back that opens as a BLOCKED heading with no commit past the base is
# not a built row, whatever the checker said: exit 0 means the build produced
# the work the row asked for. A commit count that cannot be read fails closed
# the same way. A checker exit that is already nonzero is left alone.
first=""
if [ -f "$handback" ]; then
  IFS= read -r first < "$handback" || true
fi
blocked_re=$'^#{1,6} (.*[ :])?BLOCKED[ \t\r]*$'
if [ "$rc" -eq 0 ] && [[ "$first" =~ $blocked_re ]] && { [ "$commits" = 0 ] || [ "$commits" = "?" ]; }; then
  rc=2
  echo "refuse_builder_return: roll_verify_blocked_no_commit (the hand-back opens as a BLOCKED heading and the branch has no commit past the base)" >> "$out" || true
fi
fi

# The checker's guard summary: exactly one such line on its stdout, or none.
guard=""
summaries=0
summary_re='^builder_return_check: guard_refusals named=([0-9]+) exempt=([0-9]+) unnamed=([0-9]+) files=[0-9]+$'
while IFS= read -r line || [ -n "$line" ]; do
  if [[ "$line" =~ $summary_re ]]; then
    summaries=$((summaries + 1))
    guard=" guard=${BASH_REMATCH[1]}/${BASH_REMATCH[2]}/${BASH_REMATCH[3]}"
  fi
done < "$checker_stdout"
if [ "$summaries" -ne 1 ]; then
  guard=""
fi

printf '%s return_check rc=%s commits=%s files=%s +%s/-%s%s handback=%s\n' \
  "$row" "$rc" "$commits" "$files" "$adds" "$dels" "$guard" "${first:0:100}"
# On a refusal, name it where the seat reads: the first output-file line that
# starts with "refuse_builder_return: " and the output file's path, on stderr,
# after the summary line. Advisory only (a file path holding a newline can
# make an earlier line look like a refusal), so nothing may decide on it.
# No command here can stop the script or change its exit status.
if [ "$rc" -ne 0 ]; then
  python3 -I -c '
import sys
prefix = b"refuse_builder_return: "
try:
    with open(sys.argv[1], "rb") as handle:
        data = handle.read()
except OSError:
    reason = "output unreadable"
else:
    reason = "none found"
    for raw in data.split(b"\n"):
        if raw.startswith(prefix):
            text = raw.decode("utf-8", "replace")[:1000]
            reason = "".join(
                "?" if (ord(ch) < 0x20 and ch != "\t") or 0x7F <= ord(ch) <= 0x9F else ch
                for ch in text
            )
            break
try:
    sys.stderr.buffer.write(b"roll_verify_reason: " + reason.encode("utf-8") + b"\n")
    sys.stderr.buffer.flush()
except OSError:
    pass
' "$out" || true
  printf 'roll_verify_output: %s\n' "$out" >&2 || true
fi
exit "$rc"
