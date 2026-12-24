#!/usr/bin/env python3
"""Identity + duplicate-refusal tests for launchd-kit/elect.sh (DI11).

Stubs curl on PATH and the notifier behind notify-owner.sh, sandboxes HOME,
and never hits a real Discord endpoint.
Covers: duplicate open ask, reply-present, no-match fire, legacy passthrough,
and same-row/different-question-id (the row+id conjunction).
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ELECT = HERE / "elect.sh"
NEEDS = HERE / "notify-owner.sh"

CURL_STUB = r"""#!/usr/bin/env bash
echo "CURL_CALLED_WITH_ARGS: $*" >> "$CURL_LOG"
_prev=""
for _a in "$@"; do
  if [[ "$_prev" == "-d" ]]; then printf '%s' "$_a" > "$PAYLOAD_JSON"; fi
  _prev="$_a"
done
printf '%s' "${CURL_STUB_HTTP:-204}"
"""

NOTIFIER_STUB = r"""#!/usr/bin/env bash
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
"""


def _write(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def _ask_text(row: str, qid: str, question: str = "Should we merge DI11?") -> str:
    return (
        f"ROW: {row}\n"
        f"QUESTION-ID: {qid}\n"
        f"{question}\n"
        "option A: yes\n"
        "option B: park\n"
    )


def _legacy_text() -> str:
    return (
        "Should we merge DH7?\n"
        "ASK_BODY_TOKEN=elect-legacy-unique\n"
        "option A: yes\n"
        "option B: park\n"
    )


class ElectSandbox:
    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.stubs = tmp_path / "stubs"
        self.stubs.mkdir()
        self.scratch = tmp_path / "scratch"
        self.scratch.mkdir()
        self.pred = tmp_path / "pred"
        self.pred.mkdir()
        self.curl_log = tmp_path / "curl.log"
        self.payload = tmp_path / "payload.json"
        envf = tmp_path / "notify-owner.env"
        envf.write_text(
            'DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/NEEDS/ANDREW_TEST"\n',
            encoding="utf-8",
        )
        stub = self.stubs / "curl"
        stub.write_text(
            CURL_STUB.replace("$CURL_LOG", str(self.curl_log)).replace(
                "$PAYLOAD_JSON", str(self.payload)
            ),
            encoding="utf-8",
        )
        stub.chmod(0o755)
        notifier = _write(self.stubs / "notifier.sh", NOTIFIER_STUB, 0o755)
        self.env = os.environ.copy()
        self.env["HOME"] = str(self.home)
        self.env["PATH"] = str(self.stubs) + os.pathsep + self.env.get("PATH", "")
        self.env["NOTIFY_OWNER_ENV_FILE"] = str(envf)
        self.env["NOTIFY_SCRIPT"] = str(notifier)
        self.env["OWNER_DISCORD_ID"] = "123456789012345678"
        self.env["CURL_STUB_HTTP"] = "204"
        self.env.pop("ROLL_SCRATCH", None)

    def write_ask(self, directory: Path, name: str, text: str) -> Path:
        return _write(directory / name, text)

    def run(
        self,
        ask: Path,
        scratch: Path | None = None,
        inherit: list[Path] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        root = scratch if scratch is not None else self.scratch
        cmd = ["bash", str(ELECT), "--scratch", str(root)]
        for inherited in inherit or []:
            cmd.extend(["--inherit", str(inherited)])
        cmd.append(str(ask))
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            env=self.env,
            cwd=str(HERE),
        )


def test_duplicate_open_ask_refuses(tmp_path: Path) -> None:
    sb = ElectSandbox(tmp_path)
    existing = sb.write_ask(sb.pred, "ask-1.md", _ask_text("DI11", "one-channel"))
    current = sb.write_ask(sb.scratch, "ask-2.md", _ask_text("DI11", "one-channel"))
    result = sb.run(current, inherit=[sb.pred])
    combined = result.stdout + result.stderr
    assert result.returncode == 2, combined
    assert "elect_duplicate_open_ask" in result.stderr, result.stderr
    assert str(existing.resolve()) in result.stderr, result.stderr
    assert "elect: ask begin" not in combined
    assert not sb.curl_log.exists()


def test_reply_present_refuses_and_prints_reply_path(tmp_path: Path) -> None:
    sb = ElectSandbox(tmp_path)
    sb.write_ask(sb.pred, "ask-1.md", _ask_text("DI11", "one-channel"))
    reply = _write(sb.pred / "reply-1.md", "already answered: keep one channel\n")
    current = sb.write_ask(sb.scratch, "ask-2.md", _ask_text("DI11", "one-channel"))
    result = sb.run(current, inherit=[sb.pred])
    combined = result.stdout + result.stderr
    assert result.returncode == 2, combined
    assert "elect_reply_exists" in result.stderr, result.stderr
    assert str(reply.resolve()) in result.stderr, result.stderr
    assert "elect: ask begin" not in combined
    assert not sb.curl_log.exists()


def test_no_match_fires_as_today(tmp_path: Path) -> None:
    sb = ElectSandbox(tmp_path)
    sb.write_ask(sb.pred, "ask-1.md", _ask_text("DI11", "other-question"))
    current = sb.write_ask(sb.scratch, "ask-2.md", _ask_text("DI11", "one-channel"))
    result = sb.run(current, inherit=[sb.pred])
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "elect: ask begin" in result.stdout
    assert "Should we merge DI11?" in result.stdout
    assert "elect_duplicate_open_ask" not in combined
    assert "elect_reply_exists" not in combined
    assert sb.curl_log.exists()


def test_legacy_ask_without_ids_fires_as_today(tmp_path: Path) -> None:
    sb = ElectSandbox(tmp_path)
    sb.write_ask(sb.pred, "ask-1.md", _ask_text("DI11", "one-channel"))
    current = sb.write_ask(sb.scratch, "ask.md", _legacy_text())
    result = sb.run(current, inherit=[sb.pred])
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "elect: ask begin" in result.stdout
    assert "ASK_BODY_TOKEN=elect-legacy-unique" in result.stdout
    assert "elect_duplicate_open_ask" not in combined
    assert "elect_reply_exists" not in combined
    assert sb.curl_log.exists()


def test_same_row_different_question_id_fires(tmp_path: Path) -> None:
    sb = ElectSandbox(tmp_path)
    sb.write_ask(sb.pred, "ask-1.md", _ask_text("DI11", "channel-a"))
    current = sb.write_ask(sb.scratch, "ask-2.md", _ask_text("DI11", "channel-b"))
    result = sb.run(current, inherit=[sb.pred])
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "elect: ask begin" in result.stdout
    assert "elect_duplicate_open_ask" not in combined
    assert "elect_reply_exists" not in combined
    assert sb.curl_log.exists()


def test_same_scratch_open_duplicate_refuses(tmp_path: Path) -> None:
    sb = ElectSandbox(tmp_path)
    existing = sb.write_ask(sb.scratch, "ask-1.md", _ask_text("DI13", "stable-slug"))
    current = sb.write_ask(sb.scratch, "ask-2.md", _ask_text("DI13", "stable-slug"))
    result = sb.run(current)
    combined = result.stdout + result.stderr
    assert result.returncode == 2, combined
    assert "elect_duplicate_open_ask" in result.stderr
    assert str(existing.resolve()) in result.stderr
    assert not sb.curl_log.exists()


def test_current_ask_is_not_its_own_duplicate(tmp_path: Path) -> None:
    sb = ElectSandbox(tmp_path)
    current = sb.write_ask(sb.scratch, "ask-1.md", _ask_text("DI11", "one-channel"))
    result = sb.run(current)
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "elect: ask begin" in result.stdout
    assert "elect_duplicate_open_ask" not in combined
    assert sb.curl_log.exists()


def test_elect_script_still_next_to_notify_owner() -> None:
    assert ELECT.is_file()
    assert NEEDS.is_file()
    mode = ELECT.stat().st_mode
    assert mode & stat.S_IXUSR
    source = ELECT.read_text(encoding="utf-8")
    assert "pytest.skip" not in source
    assert "pytest.xfail" not in source
    assert "importorskip" not in source
