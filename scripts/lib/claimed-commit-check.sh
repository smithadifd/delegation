# scripts/lib/claimed-commit-check.sh — refuse a build hand-back that claims a
# commit the worktree HEAD did not move to.
# Sourced by build-lane wrappers.
#
# Claim detection: every 7-40 hex token is a claim by default. A token is
# exempt only when the ENTIRE text before it on its line (list markers,
# emphasis, table pipes and the trailing separator stripped) is one of a closed
# set of citation phrases (base, review base, comparison, CI, PR, run, ...).
# A token that ends a range expression (A..B or A...B) cites a comparison and
# is exempt when the text before the range is empty, such a citation phrase,
# or a git diff/log command with an optional evidence label. Anything else,
# including every unlisted phrase, is a claim.
#
# If a claim resolves to a commit that is neither before-HEAD nor its ancestor
# and after-HEAD equals before-HEAD, print one stderr line and return
# CLAIMED_COMMIT_STALE_EXIT (87). A moved HEAD is accepted without scanning.
# With --evidence-only (after the label), a round with no new commit is
# accepted without scanning: the caller says the brief asked for evidence only.
# No claim is a no-op. Unresolvable before/after still scans and fails closed.

CLAIMED_COMMIT_STALE_EXIT=87

_claimed_commit_tokens() {
  local handback="$1"
  python3 -I -c '
import re, sys
from pathlib import Path

root = Path(sys.argv[1])
if not root.is_dir():
    raise SystemExit(0)

CITATION_PHRASES = (
    r"(?:(?:at|against|from|on|onto|off|over) (?:the )?)?"
    r"(?:(?:review|comparison)[ _-]?)?base(?:[ _-]?sha)?",
    r"merge[ -]?base",
    r"comparison",
    r"before[ _-]?head",
    r"ci",
    r"(?:ci )?run(?: \d+)?(?: at)?",
    r"pr(?: \#\d+)?(?: at)?",
    r"compared against(?: \S+)?",
    r"(?:main|master) at",
    r"reproduces(?: (?:at|on)(?: \S+)?)?",
    r"detached(?: \S+){1,3} at",
)
citation_pat = re.compile(
    "(?:" + "|".join(CITATION_PHRASES) + ")", re.IGNORECASE
)
range_prefix_pat = re.compile(
    r"(?:(?:delta|diff|diffstat|range|comparison|check|evidence|verification)"
    r"[ ]*[:=]?[ ]*)?"
    r"(?:git (?:diff|log|range-diff|shortlog)(?: -{1,2}[\w-]+)*|index)",
    re.IGNORECASE,
)
lead_pat = re.compile(r"^[\s|>]*(?:(?:[-+*]|\d+[.)])\s+)?[\s|*_`]*")
trail_pat = re.compile(r"[\s|*_`:=#]+$")
sha_pat = re.compile(r"(?<![0-9a-fA-F])([0-9a-fA-F]{7,40})(?![0-9a-fA-F])")


def normalize(prefix):
    prefix = lead_pat.sub("", prefix)
    prefix = trail_pat.sub("", prefix)
    return re.sub(r"\s+", " ", prefix)


def is_citation_prefix(prefix):
    return citation_pat.fullmatch(normalize(prefix)) is not None


def range_start(line, match):
    """Start of the A..B / A...B token holding this SHA, or None."""
    before, after = line[:match.start()], line[match.end():]
    if not (before.endswith("..") or after.startswith("..")):
        return None
    start = match.start()
    while start > 0 and not line[start - 1].isspace() and line[start - 1] != "`":
        start -= 1
    return start


for path in sorted(p for p in root.rglob("*") if p.is_file()):
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        continue
    for line in text.splitlines():
        for match in sha_pat.finditer(line):
            start = range_start(line, match)
            if start is not None:
                prefix = line[:start]
                norm = normalize(prefix)
                if (
                    not norm
                    or is_citation_prefix(prefix)
                    or range_prefix_pat.fullmatch(norm)
                ):
                    continue
            elif is_citation_prefix(line[:match.start()]):
                continue
            print(match.group(1))
' "$handback"
}

# check_claimed_commit_vs_head <worktree> <handback_dir> <before_head> <after_head> [label] [--evidence-only]
#   --evidence-only  accept a round with no new commit (evidence-only brief)
check_claimed_commit_vs_head() {
  local wt="$1" handback="$2" before="$3" after="$4" label="${5:-}"
  local evidence_only=0
  if [ "${5:-}" = "--evidence-only" ]; then
    label=""
    evidence_only=1
  elif [ "${6:-}" = "--evidence-only" ]; then
    evidence_only=1
  fi
  if [ "$evidence_only" -eq 1 ]; then
    return 0
  fi
  local token resolved claimed=""
  if [ -n "$before" ] && [ -n "$after" ] && [ "$before" != "$after" ]; then
    return 0
  fi
  [ -d "$handback" ] || return 0
  while IFS= read -r token || [ -n "$token" ]; do
    [ -n "$token" ] || continue
    resolved=$(git -C "$wt" rev-parse --verify "${token}^{commit}" 2>/dev/null) || continue
    resolved="${resolved#"${resolved%%[![:space:]]*}"}"
    resolved="${resolved%"${resolved##*[![:space:]]}"}"
    if [ -n "$resolved" ] && [ "$resolved" != "$before" ]; then
      if [ -n "$before" ] && git -C "$wt" merge-base --is-ancestor "$resolved" "$before" 2>/dev/null; then
        continue
      fi
      claimed="$resolved"
      break
    fi
  done < <(_claimed_commit_tokens "$handback")
  if [ -n "$claimed" ]; then
    if [ -n "$label" ]; then
      printf '%s: hand-back claims commit %s but HEAD did not move\n' "$label" "$claimed" >&2
    else
      printf 'hand-back claims commit %s but HEAD did not move\n' "$claimed" >&2
    fi
    return "$CLAIMED_COMMIT_STALE_EXIT"
  fi
  return 0
}
