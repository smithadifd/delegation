#!/usr/bin/env bash
# serotine.gov.v1 countersign mirror — opt-in git post-commit hook (ADR 0016
# adoption step 4; foundry roadmaps/gov-v1.md § Countersign).
#
# WHAT IT IS: a machine-readable MIRROR of a signed trust-ladder grant commit.
# trust-ladder § 1 makes the git commit itself the countersign ("a rung grant
# is a committed edit to a trust-ladder table; the commit is the countersign").
# git stays authoritative; this event is a regenerable pointer that carries the
# commit sha so the grant is queryable next to the trips and freezes it relates
# to. git wins on any divergence.
#
# FLAG-OFF BY DEFAULT — this is dormant until a SEPARATE, SUPERVISED arming.
# NEVER auto-installed into any repo's .git/hooks (AB4 brief § Do-not-touch).
# It ships as a script + these instructions; a human installs it deliberately.
#
# TRIGGER SURFACE (Dn — deliberately narrow): it mirrors a countersign ONLY
# when the just-created commit carries BOTH governance trailers
#     Gov-Subject-Type: <judge|act-class|merge-class|domain>
#     Gov-Subject-Ref:  <the class identity, e.g. A3 / MC-3 / feed-condenser/news>
# i.e. only a DELIBERATE grant commit. Ordinary commits are ignored (no-op).
# Optional trailers map to optional schema fields; everything the schema has no
# field for (author, message body, ...) stays OUT — no ad-hoc extensions.
#     Gov-Cause:  <free-text rationale — spool-only>   → serotine.gov.cause
#     Gov-Report: <path/URL of the human record>       → serotine.gov.report
#
# FIELD MAPPING (commit metadata → schema named fields):
#     serotine.gov.commit_sha  ← git rev-parse HEAD            (required, >=7)
#     serotine.gov.subject.*   ← the two Gov-Subject trailers  (required)
#     serotine.gov.time        ← committer date, %cI strict-ISO/RFC3339
#     serotine.gov.cause        ← Gov-Cause trailer   (optional)
#     serotine.gov.report       ← Gov-Report trailer  (optional)
#
# INSTALL (supervised, deliberate — never unattended):
#     ln -s <toolkit>/scripts/adapters/telemetry/hooks/serotine-gov-countersign-post-commit.sh \
#           <repo>/.git/hooks/post-commit
#   (a symlink keeps this script able to resolve serotine_gov.py beside it; if
#   you copy it instead, point SEROTINE_GOV_MODULE at serotine_gov.py.)
#   Then arm: export SEROTINE_GOV_EMIT=1 and SEROTINE_GOV_SPOOL_DIR=<dir>.
#   Disarmed (the default) it exits 0 immediately and writes nothing.
#
# NEVER fails the commit: a post-commit hook cannot abort the commit, and this
# one exits 0 on every path regardless (never-fail-the-producer).

set -u

# --- fail-safe DISARMED short-circuit (quiet on ordinary commits) -----------
case "${SEROTINE_GOV_EMIT:-}" in
  1|true|yes|on|TRUE|YES|ON|True|Yes|On) : ;;
  *) exit 0 ;;
esac

# Resolve the emitter module: env override wins, else beside this script.
# Follow symlinks so the documented `ln -s …/hooks/<this>.sh .git/hooks/post-commit`
# install resolves serotine_gov.py next to the REAL script — `dirname` of a
# symlink is the link's own dir (.git/hooks), not the target's, so without this
# a symlinked hook would look for .git/serotine_gov.py and silently no-op.
# Portable single-level readlink loop (bash 3.2 / POSIX sh; no `readlink -f`).
_src="${BASH_SOURCE[0]:-$0}"
while [ -h "$_src" ]; do
  _dir="$(cd -P "$(dirname "$_src")" && pwd)"
  _src="$(readlink "$_src")"
  case "$_src" in /*) ;; *) _src="$_dir/$_src" ;; esac
done
_here="$(cd -P "$(dirname "$_src")" && pwd)"
MODULE="${SEROTINE_GOV_MODULE:-$_here/../serotine_gov.py}"
[ -f "$MODULE" ] || exit 0   # emitter unavailable → no-op, never break a commit

command -v git >/dev/null 2>&1 || exit 0
git rev-parse --git-dir >/dev/null 2>&1 || exit 0

sha="$(git rev-parse HEAD 2>/dev/null)" || exit 0
[ -n "$sha" ] || exit 0

_trailer() {  # $1 = trailer key → its value (empty if absent)
  git show -s --format="%(trailers:key=$1,valueonly,separator=%x0A)" HEAD 2>/dev/null \
    | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' | head -n1
}

stype="$(_trailer Gov-Subject-Type)"
sref="$(_trailer Gov-Subject-Ref)"

# Not a grant commit (no governance trailers) → nothing to mirror.
[ -n "$stype" ] && [ -n "$sref" ] || exit 0

ctime="$(git show -s --format=%cI HEAD 2>/dev/null)"
cause="$(_trailer Gov-Cause)"
report="$(_trailer Gov-Report)"

args=(countersign --subject-type "$stype" --subject-ref "$sref" --commit-sha "$sha")
[ -n "$ctime" ]  && args+=(--time "$ctime")
[ -n "$cause" ]  && args+=(--cause "$cause")
[ -n "$report" ] && args+=(--report "$report")

# Best-effort; serotine_gov.py itself is fail-safe/never-raises. Swallow all.
python3 "$MODULE" "${args[@]}" >/dev/null 2>&1 || true
exit 0
