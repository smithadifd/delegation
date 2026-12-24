#!/usr/bin/env bash
# notify-owner.sh — async escalation ping for a BLOCKING or time-sensitive ask.
#
# ADR 0020 § Escalation: blocking or time-sensitive items send the harness
# push notification and, once the owner webhook is provisioned, a Discord
# ping. Never hold a session open waiting.
#
# By default this fires ONLY on genuinely blocking / time-sensitive asks. It is
# NOT a session-close notifier — everything non-blocking waits for the
# session-close NEEDS-YOU banner. Use --fyi only for informational notices.
#
# Usage:
#   notify-owner.sh "<the ask>" [flags] < optional-detail-on-stdin
#   Detail from stdin has a 5-second read limit; close the pipe after writing.
#
# Flags:
#   --fyi      send an informational notice without mentioning the owner
#   --why      "<what it unblocks>"
#   --effort   "<how long it takes Andrew, in minutes>"
#   --default  "<what happens if unanswered>"
#   --source   "<where the ask came from: session / job / agent>"
# Environment:
#   NOTIFY_OWNER_DRY_RUN=1 or DISCORD_NOTIFY_DRY_RUN=1 renders the redacted
#   payload to stderr without reading secrets or calling 1Password or curl.
#   The old NEEDS_ANDREW_* names of the NOTIFY_OWNER_* variables and
#   ANDREW_DISCORD_ID (for OWNER_DISCORD_ID) are read for one release; the
#   new name wins when both are set.
# Examples:
#   notify-owner.sh "Approve the DNS cutover for app.example.com?" \
#     --why "unblocks the AH12 deploy" --effort "2m" --default "hold until tomorrow"
#   printf 'stack trace...\n' | notify-owner.sh "Prod deploy failed twice — roll back?"
#
# Destination (deliberately its own channel, never an ambient one):
#   1. $NOTIFY_OWNER_WEBHOOK_URL if exported (tests / overrides)
#   2. channels.owner in notify.json, the one fixed configuration file
#      (harness-core first, then claude-toolkit for one release, beneath
#      absolute $XDG_CONFIG_HOME or otherwise ~/.config; schema in
#      scripts/notify-sink.md). Its webhook is a literal URL or an op://
#      reference resolved downstream by discord-notify.sh.
#   3. Only while notify.json is absent, for one release: DISCORD_WEBHOOK_URL
#      read as data from $NOTIFY_OWNER_ENV_FILE (default
#      ~/.claude/secrets/needs-andrew.env), with a deprecation line on stderr.
#      No configuration file is ever sourced.
#   None of those => exit 2. It deliberately does NOT fall back to an
#   ambient $DISCORD_WEBHOOK_URL: a blocking ping landing in the
#   dependabot-sweep feed is a delivery failure, not a delivery.
#
# Mention target: see the OWNER_DISCORD_ID block below. Absent or malformed =>
# the ping still sends, just without a mention. It never emits a broken
# `<@username>` fragment (that renders as literal text and pings nobody).
#
# Exit codes:
#   0  ping delivered
#   2  usage or configuration error (no ask, no webhook configured, an
#      invalid notify.json, or no notifier that supports --content)
#   3  delivery failed or a deadline expired
#
# Delivery is fail-fast with no retry loop: this script is called from live
# sessions and hooks, and a retrying escalation that wedges the thing it is
# escalating from is worse than a loud failure. discord-notify.sh already
# bounds curl (10s connect / 20s total) and the op read. The entire call has
# a 40-second deadline, including detail input and the notifier.
#
# Notifier contract: launchd-kit/discord-notify.md
set -uo pipefail

# Old variable names, read for one release: NEEDS_ANDREW_* for NOTIFY_OWNER_*
# and ANDREW_DISCORD_ID for OWNER_DISCORD_ID. A new name that is set wins.
_no_alias() {
  if [[ -z "${!1:-}" && -n "${!2:-}" ]]; then
    printf -v "$1" '%s' "${!2}"
  fi
}
_no_alias NOTIFY_OWNER_WEBHOOK_URL NEEDS_ANDREW_WEBHOOK_URL
_no_alias NOTIFY_OWNER_DRY_RUN NEEDS_ANDREW_DRY_RUN
_no_alias NOTIFY_OWNER_TEST_DEADLINE_SECS NEEDS_ANDREW_TEST_DEADLINE_SECS
_no_alias NOTIFY_OWNER_TEST_DETAIL_SECS NEEDS_ANDREW_TEST_DETAIL_SECS
_no_alias NOTIFY_OWNER_TITLE NEEDS_ANDREW_TITLE
_no_alias NOTIFY_OWNER_COLOR NEEDS_ANDREW_COLOR
_no_alias NOTIFY_OWNER_ENV_FILE NEEDS_ANDREW_ENV_FILE
_no_alias OWNER_DISCORD_ID ANDREW_DISCORD_ID
unset -f _no_alias

NOTIFY_OWNER_DEADLINE_SECS=40
NOTIFY_OWNER_KILL_GRACE_SECS=1
NOTIFY_OWNER_DETAIL_SECS=5
_na_detail_limit="${NOTIFY_OWNER_TEST_DETAIL_SECS:-$NOTIFY_OWNER_DETAIL_SECS}"
[[ "$_na_detail_limit" =~ ^[1-9][0-9]*$ ]] && (( _na_detail_limit <= NOTIFY_OWNER_DETAIL_SECS )) || _na_detail_limit=$NOTIFY_OWNER_DETAIL_SECS
_na_guarded=0
if [[ "${_NOTIFY_OWNER_GUARDED:-}" == 1 && "${1:-}" == --_notify-owner-guarded ]]; then
  _na_guarded=1
  shift
fi
_na_original_args=("$@")

ASK=""
WHY=""
EFFORT=""
DEFAULT=""
SOURCE=""
FYI=0

_na_endflags=0
while (( $# )); do
  if (( _na_endflags )); then
    if [[ -z "$ASK" ]]; then ASK="$1"; else ASK="$ASK $1"; fi; shift; continue
  fi
  case "$1" in
    --fyi)     FYI=1; shift ;;
    --why)     [[ $# -ge 2 ]] || { echo "notify-owner: --why requires a value" >&2; exit 2; };     WHY="$2";     shift 2 ;;
    --why=*)      WHY="${1#--why=}";         shift ;;
    --effort)  [[ $# -ge 2 ]] || { echo "notify-owner: --effort requires a value" >&2; exit 2; };  EFFORT="$2";  shift 2 ;;
    --effort=*)   EFFORT="${1#--effort=}";   shift ;;
    --default) [[ $# -ge 2 ]] || { echo "notify-owner: --default requires a value" >&2; exit 2; }; DEFAULT="$2"; shift 2 ;;
    --default=*)  DEFAULT="${1#--default=}"; shift ;;
    --source)  [[ $# -ge 2 ]] || { echo "notify-owner: --source requires a value" >&2; exit 2; };  SOURCE="$2";  shift 2 ;;
    --source=*)   SOURCE="${1#--source=}";   shift ;;
    -h|--help)
      sed -n '2,40p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    --) _na_endflags=1; shift ;;
    *)  if [[ -z "$ASK" ]]; then ASK="$1"; else ASK="$ASK $1"; fi; shift ;;
  esac
done
unset _na_endflags

_na_dry_run=0
if [[ "${NOTIFY_OWNER_DRY_RUN:-}" == 1 || "${DISCORD_NOTIFY_DRY_RUN:-}" == 1 ]]; then
  _na_dry_run=1
fi
if [[ -z "${ASK// /}" ]]; then
  echo "notify-owner: no ask given — usage: notify-owner.sh \"<the ask>\" [--fyi] [--why ...] [--effort ...] [--default ...] [--source ...]" >&2
  exit 2
fi


if (( ! _na_dry_run )); then
  _na_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  if [[ ! -f "$_na_dir/lib.sh" ]]; then
    echo "notify-owner: timeout helper unavailable" >&2
    exit 3
  fi
  # shellcheck disable=SC1091
  source "$_na_dir/lib.sh"
  if (( ! _na_guarded )); then
    _na_limit="${NOTIFY_OWNER_TEST_DEADLINE_SECS:-$NOTIFY_OWNER_DEADLINE_SECS}"
    [[ "$_na_limit" =~ ^[1-9][0-9]*$ ]] && (( _na_limit > NOTIFY_OWNER_KILL_GRACE_SECS && _na_limit <= NOTIFY_OWNER_DEADLINE_SECS )) || _na_limit=$NOTIFY_OWNER_DEADLINE_SECS
    _na_runtime=$((_na_limit - NOTIFY_OWNER_KILL_GRACE_SECS))
    _na_stderr_dir="$(mktemp -d)" || { echo "notify-owner: cannot create deadline log" >&2; exit 3; }
    _NOTIFY_OWNER_GUARDED=1 LK_TIMEOUT_KILL_AFTER="${NOTIFY_OWNER_KILL_GRACE_SECS}s" \
      _lk_timeout "$_na_runtime" bash "${BASH_SOURCE[0]}" --_notify-owner-guarded "${_na_original_args[@]}" 2>"$_na_stderr_dir/stderr"
    _na_rc=$?
    if [[ $_na_rc -eq 124 || $_na_rc -eq 137 ]]; then
      rm -f "$_na_stderr_dir/stderr"
      rmdir "$_na_stderr_dir"
      echo "notify-owner: deadline exceeded (${_na_limit}s)" >&2
      exit 3
    fi
    cat "$_na_stderr_dir/stderr" >&2
    rm -f "$_na_stderr_dir/stderr"
    rmdir "$_na_stderr_dir"
    exit "$_na_rc"
  fi
fi
unset _na_guarded _na_original_args

# >>> notify-config. Keep this block byte-identical in notify-owner.sh,
# discord-notify.sh and hands-on-digest-run.sh; a test compares the copies.
# Configuration is read as data and never sourced or executed. Look for
# notify.json in harness-core first, then claude-toolkit for one release,
# under $XDG_CONFIG_HOME when absolute, else $HOME/.config (the same lookup
# as skills/_lib/overrides.py). The first present file decides, even if broken.
# Shell checks walk to the nearest existing ancestor before allowing fallback.
# Dangling ancestors refuse; lookup errors/ACL-only denials may look absent.
# The schema is in scripts/notify-sink.md.
_nc_config_path() {
  local base="${XDG_CONFIG_HOME:-}" at
  if [[ "$base" != /* ]]; then
    base="$HOME/.config"
  fi
  if [[ -e "$base/harness-core/notify.json" || -L "$base/harness-core/notify.json" ]]; then
    printf '%s/harness-core/notify.json' "$base"
    return 0
  fi
  at="$base/harness-core"
  while [[ ! -e "$at" && ! -L "$at" ]]; do
    case "$at" in
      */*) at="${at%/*}"; [[ -n "$at" ]] || at=/ ;;
      *) at=.; break ;;
    esac
  done
  [[ -d "$at" && -x "$at" ]] || {
    printf 'notify_config_invalid: invalid notify configuration directory %s: %s is not a searchable directory\n' "$base/harness-core" "$at" >&2
    return 2
  }
  printf '%s/claude-toolkit/notify.json' "$base"
}

# jq validates the whole file, every channel included, then prints one record
# for the asked channel: OK, webhook, mention and desktop_fallback joined by the
# unit separator (0x1f), or ERR and a reason. A reason names keys, never a
# value. A malformed channel refuses the file even when another channel is
# asked for, so a broken entry never waits silently for its first caller.
_NC_JQ='
def chan($n): "channel " + ($n | @json);
def check_channel($n):
  if type != "object" then error(chan($n) + " must be an object") else . end
  | ((keys - ["webhook", "mention"]) | .[0]) as $cextra
  | if $cextra != null
    then error(chan($n) + " has an unknown key " + ($cextra | @json)) else . end
  | if has("webhook") | not then error(chan($n) + " has no webhook") else . end
  | if (.webhook | type) != "string"
    then error(chan($n) + " webhook must be an https:// URL or an op:// reference") else . end
  | if (.webhook | (test("\\Ahttps://[!-~]+\\z") or test("\\Aop://[ -~]+\\z")) | not)
    then error(chan($n) + " webhook must be an https:// URL or an op:// reference") else . end
  | if has("mention") and ((.mention | type) != "string")
    then error(chan($n) + " mention must be a numeric Discord user id in quotes") else . end
  | if has("mention") and ((.mention | test("\\A[0-9]{15,25}\\z")) | not)
    then error(chan($n) + " mention must be a numeric Discord user id in quotes") else . end;
try (
  if length != 1 then error("must hold exactly one JSON value") else .[0] end
  | if type != "object" then error("is not a JSON object") else . end
  | ((keys - ["channels", "desktop_fallback"]) | .[0]) as $extra
  | if $extra != null then error("has an unknown key " + ($extra | @json)) else . end
  | if has("desktop_fallback") and ((.desktop_fallback | type) != "boolean")
    then error("desktop_fallback must be true or false") else . end
  | if has("channels") and ((.channels | type) != "object")
    then error("channels must be an object") else . end
  | (if .desktop_fallback == true then "true" else "false" end) as $fallback
  | (.channels // {}) as $channels
  | ($channels | to_entries | map(.key as $n | .value | check_channel($n)) | length) as $checked
  | if ($channels | has($channel)) | not then
      "OK\u001f\u001f\u001f" + $fallback
    else
      $channels[$channel] as $c
      | "OK\u001f" + ($c | .webhook) + "\u001f" + ($c | .mention // "") + "\u001f" + $fallback
    end
) catch ("ERR\u001f" + (. | tostring))'

# _nc_read_channel <file> <channel>: validate the file and read one channel.
# Returns 0 with _NC_WEBHOOK and _NC_MENTION set (both empty when the channel
# is absent) and _NC_DESKTOP_FALLBACK set to true or false. Returns 2 with
# _NC_ERROR set to the reason when the file breaks the schema.
_nc_read_channel() {
  local record
  _NC_WEBHOOK="" _NC_MENTION="" _NC_DESKTOP_FALLBACK="" _NC_ERROR=""
  if [[ ! -f "$1" ]]; then
    _NC_ERROR="is not a regular file"
    return 2
  fi
  if [[ ! -r "$1" ]]; then
    _NC_ERROR="is not readable"
    return 2
  fi
  if ! command -v jq >/dev/null 2>&1; then
    _NC_ERROR="cannot be read: jq is not on PATH"
    return 2
  fi
  if ! record="$(jq -r -s --arg channel "$2" "$_NC_JQ" "$1" 2>/dev/null)"; then
    _NC_ERROR="is not valid JSON"
    return 2
  fi
  case "$record" in
    "OK"$'\x1f'*)
      IFS=$'\x1f' read -r _ _NC_WEBHOOK _NC_MENTION _NC_DESKTOP_FALLBACK <<<"$record"
      return 0
      ;;
    "ERR"$'\x1f'*)
      _NC_ERROR="${record#ERR$'\x1f'}"
      return 2
      ;;
  esac
  _NC_ERROR="could not be read"
  return 2
}

# _nc_read_legacy <file>: read a legacy env file as data, for one release
# while callers move to notify.json. Only two lines count:
#   [export ]DISCORD_WEBHOOK_URL=VALUE   and   [export ]OWNER_DISCORD_ID=VALUE
# (the old key ANDREW_DISCORD_ID still counts; OWNER_DISCORD_ID wins over it)
# VALUE is bare (no quotes, whitespace, $, backtick, backslash, ~ or shell
# operator), or wholly inside one pair of single quotes, or wholly inside one
# pair of double quotes holding no $, backtick or backslash; spaces and a
# # comment may follow. Every other line is ignored, nothing is executed or
# expanded, and the last matching line wins. Sets _NC_LEGACY_WEBHOOK,
# _NC_LEGACY_ID and _NC_LEGACY_ID_SET (1 when an owner id line counted).
_nc_read_legacy() {
  local line key value owner_seen=0
  local re_line='^[[:space:]]*(export[[:space:]]+)?(DISCORD_WEBHOOK_URL|OWNER_DISCORD_ID|ANDREW_DISCORD_ID)=(.*)$'
  local re_tail='([[:space:]]+#.*)?[[:space:]]*$'
  local re_double="^\"([^\"\$\`\\\\]*)\"$re_tail"
  local re_single="^'([^']*)'$re_tail"
  local re_bare="^([^\"'\$\`\\\\[:space:];&|<>()~]*)$re_tail"
  _NC_LEGACY_WEBHOOK="" _NC_LEGACY_ID="" _NC_LEGACY_ID_SET=0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    if [[ ! "$line" =~ $re_line ]]; then
      continue
    fi
    key="${BASH_REMATCH[2]}"
    value="${BASH_REMATCH[3]}"
    if [[ "$value" =~ $re_double || "$value" =~ $re_single || "$value" =~ $re_bare ]]; then
      value="${BASH_REMATCH[1]}"
    else
      continue
    fi
    if [[ "$key" == DISCORD_WEBHOOK_URL ]]; then
      _NC_LEGACY_WEBHOOK="$value"
    elif [[ "$key" == OWNER_DISCORD_ID ]]; then
      _NC_LEGACY_ID="$value"
      _NC_LEGACY_ID_SET=1
      owner_seen=1
    elif (( ! owner_seen )); then
      _NC_LEGACY_ID="$value"
      _NC_LEGACY_ID_SET=1
    fi
  done <"$1"
  return 0
}

# _nc_legacy_notice <program> <legacy file>: the one deprecation line.
_nc_legacy_notice() {
  local base="${XDG_CONFIG_HOME:-}"
  if [[ "$base" != /* ]]; then
    base="$HOME/.config"
  fi
  printf '%s: deprecated: read %s as data; move this configuration to %s/harness-core/notify.json (schema: scripts/notify-sink.md)\n' \
    "$1" "$2" "$base" >&2
}
# <<< notify-config

# --- destination -------------------------------------------------------------
# The configuration also supplies the mention id, which is why the mention
# block runs after this one. An ambient DISCORD_WEBHOOK_URL is never read here.
WEBHOOK=""
_na_owner_id="${OWNER_DISCORD_ID:-}"
if (( ! _na_dry_run )); then
  NOTIFY_OWNER_ENV_FILE="${NOTIFY_OWNER_ENV_FILE:-$HOME/.claude/secrets/needs-andrew.env}"
  WEBHOOK="${NOTIFY_OWNER_WEBHOOK_URL:-}"
  if [[ -z "$WEBHOOK" ]]; then
    _na_config="$(_nc_config_path)" || exit 2
    if [[ -e "$_na_config" || -L "$_na_config" ]]; then
      # A present notify.json is the whole configuration: a broken file
      # refuses, and a missing owner channel refuses below, rather than
      # falling through to the legacy file.
      if ! _nc_read_channel "$_na_config" owner; then
        echo "notify-owner: notify_config_invalid: invalid notify configuration $_na_config: $_NC_ERROR" >&2
        exit 2
      fi
      WEBHOOK="$_NC_WEBHOOK"
      if [[ -n "$_NC_MENTION" ]]; then
        _na_owner_id="$_NC_MENTION"
      fi
    elif [[ -f "$NOTIFY_OWNER_ENV_FILE" ]]; then
      _nc_read_legacy "$NOTIFY_OWNER_ENV_FILE"
      _nc_legacy_notice notify-owner "$NOTIFY_OWNER_ENV_FILE"
      WEBHOOK="$_NC_LEGACY_WEBHOOK"
      if (( _NC_LEGACY_ID_SET )); then
        _na_owner_id="$_NC_LEGACY_ID"
      fi
    fi
  fi
  if [[ -z "$WEBHOOK" ]]; then
    _na_config_base="${XDG_CONFIG_HOME:-}"
    if [[ "$_na_config_base" != /* ]]; then
      _na_config_base="$HOME/.config"
    fi
    echo "notify-owner: webhook_unconfigured: no webhook configured — set channels.owner.webhook (literal or op:// ref) in $_na_config_base/harness-core/notify.json, or export NOTIFY_OWNER_WEBHOOK_URL. Refusing to fall back to an ambient webhook: a blocking ping must not land in another channel." >&2
    exit 2
  fi
fi

# --- mention target ----------------------------------------------------------
# OWNER_DISCORD_ID must be Discord's NUMERIC user id (a "snowflake"), e.g.
# 123456789012345678 — NOT the @username. Discord's `<@…>` syntax only resolves
# a numeric id; `<@drew4bucks>` renders as literal text and pings NOBODY, which
# is a silently-broken escalation. A non-numeric value is therefore REFUSED here
# and the ping is sent with no mention at all, rather than shipping a mention
# that looks fine in the diff and never works in the channel.
#
# Andrew's handle is @drew4bucks; the numeric id behind it goes here. To get it:
#   Discord -> Settings -> Advanced -> enable Developer Mode,
#   then right-click your own name -> "Copy User ID".
#
# The id is NOT a secret (it is visible to anyone who can read a message you
# send), so it lives as a plain value (channels.owner.mention in notify.json, or
# OWNER_DISCORD_ID in the environment) — it does not need a 1Password field. An op:// reference here is treated as
# malformed and degrades to no mention rather than pasting the literal ref into
# a Discord message.
MENTION=""
if (( ! FYI )); then
  if (( _na_dry_run )); then
    MENTION="<@mention-redacted> "
  else
    _na_id="$_na_owner_id"
    _na_id="${_na_id//[[:space:]]/}"
    _na_id="${_na_id#<@}"; _na_id="${_na_id#@}"; _na_id="${_na_id#!}"; _na_id="${_na_id%>}"
    if [[ -n "$_na_id" ]]; then
      if [[ "$_na_id" =~ ^[0-9]{15,25}$ ]]; then
        MENTION="<@${_na_id}> "
      else
        # Never echo the offending value back — it is user-supplied and could be
        # anything, including a pasted secret.
        echo "notify-owner: OWNER_DISCORD_ID is not a numeric Discord user id — sending WITHOUT a mention. Discord only resolves numeric ids; a username pings nobody. Enable Developer Mode in Discord and use right-click -> Copy User ID." >&2
      fi
    fi
    unset _na_id
  fi
fi

# --- message -----------------------------------------------------------------
if (( FYI )); then
  CONTENT="**FYI** — ${ASK}"
else
  # The mention goes FIRST so tail-truncation in discord-notify.sh can never
  # split it into a broken `<@…` fragment.
  CONTENT="${MENTION}**NEEDS ANDREW** — ${ASK}"
fi

DETAIL=""
if [[ ! -t 0 ]]; then
  if (( _na_dry_run )); then
    DETAIL="$(cat)"
  else
    DETAIL="$(_lk_timeout "$_na_detail_limit" cat)"; _na_detail_rc=$?
    if [[ $_na_detail_rc -ne 0 ]]; then
      echo "notify-owner: detail read deadline exceeded (${_na_detail_limit}s)" >&2
      exit 3
    fi
  fi
fi

BODY="**Ask:** ${ASK}"
[[ -n "$WHY"     ]] && BODY="${BODY}"$'\n'"**Unblocks:** ${WHY}"
[[ -n "$EFFORT"  ]] && BODY="${BODY}"$'\n'"**Effort:** ${EFFORT}"
[[ -n "$DEFAULT" ]] && BODY="${BODY}"$'\n'"**If unanswered:** ${DEFAULT}"
[[ -n "$SOURCE"  ]] && BODY="${BODY}"$'\n'"**From:** ${SOURCE}"
[[ -n "$DETAIL"  ]] && BODY="${BODY}"$'\n\n'"${DETAIL}"

if (( FYI )); then
  TITLE="FYI"
  COLOR="9807270"
  MENTION_ARGS=(--no-mentions)
else
  TITLE="${NOTIFY_OWNER_TITLE:-Needs Andrew}"
  # Warning yellow per discord-notify.md (attention, not failure).
  COLOR="${NOTIFY_OWNER_COLOR:-16705372}"
  MENTION_ARGS=()
fi

# --- notifier ----------------------------------------------------------------
# Prefer the repo-colocated sibling: a machine-local mirror at
# ~/.claude/scripts/discord-notify.sh can lag this repo, and a mirror without
# --content would swallow the flag as a positional TITLE and send a ping that
# mentions nobody. Every candidate is therefore checked for --content support
# before it is used. In dry-run it must also advertise the dry-run guard; a
# lagging notifier is skipped rather than trusted with secrets or delivery.
_na_candidates=(
  "${NOTIFY_SCRIPT:-}"
  "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/discord-notify.sh"
  "$HOME/.claude/scripts/discord-notify.sh"
  "$HOME/claude-toolkit/launchd-kit/discord-notify.sh"
)
NOTIFY=""
for _na_c in ${_na_candidates[@]+"${_na_candidates[@]}"}; do
  [[ -n "$_na_c" && -f "$_na_c" ]] || continue
  grep -q -- '--content' "$_na_c" 2>/dev/null || continue
  if (( _na_dry_run )); then
    grep -q -- 'DISCORD_NOTIFY_DRY_RUN' "$_na_c" 2>/dev/null || continue
  fi
  NOTIFY="$_na_c"; break
done
unset _na_candidates _na_c
if [[ -z "$NOTIFY" ]]; then
  if (( _na_dry_run )); then
    _na_body="$BODY"
    _na_content="$CONTENT"
    _na_max=3900
    if (( ${#_na_body} > _na_max )); then
      _na_body="${_na_body:0:_na_max}"$'\n…(truncated — see local log for full output)'
    fi
    _na_max_content=1900
    if (( ${#_na_content} > _na_max_content )); then
      _na_mark=$'\n…(truncated — see local log for full output)'
      _na_content="${_na_content:0:$(( _na_max_content - ${#_na_mark} ))}${_na_mark}"
    fi
    _na_payload="$(jq -n --arg t "$TITLE" --arg d "$_na_body" \
      --argjson c "$COLOR" --arg content "$_na_content" \
      --argjson mentions "$(( ! FYI ))" \
      '{embeds:[{title:$t, description:$d, color:$c}], content:$content, allowed_mentions:{parse:(if $mentions == 1 then ["users"] else [] end)}}')"
    printf 'notify-owner: dry-run child notifier not called (no candidate supports DISCORD_NOTIFY_DRY_RUN) webhook=<redacted> token=<redacted> payload=%s\n' "$_na_payload" >&2
    exit 0
  fi
  echo "notify-owner: no discord-notify.sh supporting --content found (looked at \$NOTIFY_SCRIPT, this script's sibling, ~/.claude/scripts/, ~/claude-toolkit/launchd-kit/). Without --content a mention cannot ping — refusing to send a silently-muted escalation." >&2
  exit 2
fi


# The owner webhook is resolved above, so the notifier's channel choice plays no
# part here. NOTIFY_CHANNEL is removed from the child's environment: an ambient
# value, valid or not, must never redirect or refuse an owner ping.
if (( _na_dry_run )); then
  if printf '%s' "$BODY" | env -u NOTIFY_CHANNEL DISCORD_NOTIFY_DRY_RUN=1 \
       bash "$NOTIFY" --content "$CONTENT" ${MENTION_ARGS[@]+"${MENTION_ARGS[@]}"} "$TITLE" "$COLOR"; then
    exit 0
  fi
else
  if printf '%s' "$BODY" | env -u NOTIFY_CHANNEL DISCORD_WEBHOOK_URL="$WEBHOOK" \
       bash "$NOTIFY" --content "$CONTENT" ${MENTION_ARGS[@]+"${MENTION_ARGS[@]}"} "$TITLE" "$COLOR"; then
    exit 0
  fi
fi
echo "notify-owner: ping NOT delivered (see the discord-notify error above)" >&2
exit 3
