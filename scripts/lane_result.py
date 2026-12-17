#!/usr/bin/env python3
"""Build a lane-result/v1 envelope from one OMP JSON event stream."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from typing import Any

SCHEMA = "lane-result/v1"
REFUSAL_EXIT = {
    "lane_return_empty": 80,
    "lane_return_malformed_json": 81,
    "lane_return_waiting_only": 82,
    "lane_return_nonterminal": 83,
    "lane_return_model_unattributed": 84,
    "lane_return_unverifiable": 85,
}
_HANDBACK_STATUS = re.compile(r"^STATUS:[ \t]*(?:DONE|BLOCKED)[ \t]*$", re.MULTILINE)
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_WAITING_LINE = re.compile(
    r"(?:Working|Waiting|Still working)(?:\.\.\.)?"
    r"|Waiting for .+"
    r"|(?:Still )?(?:running|working) in (?:the )?background(?:\.\.\.)?"
    r"|Background (?:task|command|process) (?:is )?(?:running|started)(?:\.\.\.)?",
    re.IGNORECASE,
)
_CAPACITY_PATTERN = re.compile(
    r"(?:selected\s+|the\s+)?model\s+(?:is\s+)?at\s+capacity(?:\.\s*please\s+try\s+a\s+different\s+model\.?)?"
    r"|please\s+try\s+a\s+different\s+model\.?",
    re.IGNORECASE,
)
_VERDICT_LINE = re.compile(r"^(?:#{1,6}\s*)?(?:\*\*)?VERDICT\s*:", re.IGNORECASE)


def _is_structured_verdict_dict(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    verdict = obj.get("verdict")
    return isinstance(verdict, str) and bool(verdict.strip())


def _has_structured_verdict_text(text: str) -> bool:
    if "verdict" not in text.lower():
        return False
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            obj, _ = json.JSONDecoder().raw_decode(stripped, 0)
            if _is_structured_verdict_dict(obj):
                return True
        except ValueError:
            pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r"```(?:json)?\s*(\{)", text, re.DOTALL):
        try:
            obj, _ = decoder.raw_decode(text, match.start(1))
            if _is_structured_verdict_dict(obj):
                return True
        except ValueError:
            pass
    return False

class Refusal(Exception):
    def __init__(self, token: str, detail: str | None = None) -> None:
        super().__init__(token)
        self.token = token
        self.detail = detail


def _report_refusal(refusal: Refusal, sidecar: Path | None = None) -> int:
    """Print the refusal token on stdout; name the cause on a separate line.

    The token is the machine contract (lane-launch.sh matches it). The detail
    line is separate and begins with ``lane_result:`` so it cannot be read as
    a diff or hand-back finding. With a ``sidecar`` path (the build run, whose
    caller prints only the token and keeps stderr silent for a refusal that
    loses exit-code precedence) the line is written to that file; without one
    (the standalone structured-result check) it goes to stderr.
    """
    print(refusal.token)
    if refusal.detail:
        line = f"lane_result: {refusal.token}: {refusal.detail}\n"
        if sidecar is None:
            sys.stderr.write(line)
        else:
            try:
                _atomic_write(sidecar, line)
            except OSError:
                pass
    return REFUSAL_EXIT[refusal.token]


def _event_models(event: dict[str, Any]) -> list[str]:
    models: list[str] = []
    messages: list[Any] = [event.get("message")]
    if event.get("type") == "agent_end" and isinstance(event.get("messages"), list):
        messages.extend(event["messages"])
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        model = message.get("model")
        if isinstance(model, str) and model.strip():
            models.append(model.strip())
    return models


def _read_stream(path: Path) -> tuple[dict[str, Any], str | None]:
    final: dict[str, Any] | None = None
    served_model: str | None = None
    try:
        with path.open("rb") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise Refusal(
                        "lane_return_malformed_json",
                        f"{path} line {number}: {exc}",
                    ) from exc
                if not isinstance(event, dict):
                    raise Refusal(
                        "lane_return_malformed_json",
                        f"{path} line {number}: event is not a JSON object",
                    )
                final = event
                models = _event_models(event)
                if models:
                    served_model = models[-1]
    except Refusal:
        raise
    except OSError as exc:
        raise Refusal("lane_return_unverifiable") from exc
    if final is None:
        raise Refusal("lane_return_empty")
    return final, served_model


def _text_content(message: Any) -> str:
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
            parts.append(item["text"])
        elif isinstance(item, str):
            parts.append(item)
    return "".join(parts)


def extract_assistant_texts(path: Path) -> list[str]:
    texts: list[str] = []
    if not path.is_file():
        return texts
    try:
        with path.open("rb") as handle:
            for line in handle:
                line_str = line.strip()
                if not line_str:
                    continue
                try:
                    event = json.loads(line_str)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(event, dict):
                    continue
                message = event.get("message")
                if isinstance(message, dict) and message.get("role") == "assistant":
                    text = _text_content(message)
                    if text:
                        texts.append(text)
                messages = event.get("messages")
                if isinstance(messages, list):
                    for item in messages:
                        if isinstance(item, dict) and item.get("role") == "assistant":
                            text = _text_content(item)
                            if text:
                                texts.append(text)
                for key in ("verdict", "final_answer"):
                    val = event.get(key)
                    if isinstance(val, str) and val.strip():
                        texts.append(val)
    except OSError:
        pass
    return texts


def has_substantive_raw_output(path: Path) -> bool:
    """Return True if path contains a verdict line or final structured result."""
    if not path.is_file():
        return False
    try:
        with path.open("rb") as handle:
            for raw_line in handle:
                line_str = raw_line.strip()
                if not line_str:
                    continue
                try:
                    event = json.loads(line_str)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    try:
                        decoded = line_str.decode("utf-8", errors="replace").strip()
                        if _VERDICT_LINE.match(decoded):
                            return True
                    except (UnicodeDecodeError, TypeError):
                        pass
                    continue
                if not isinstance(event, dict):
                    continue
                if _is_structured_verdict_dict(event):
                    return True
                final_answer = event.get("final_answer")
                if isinstance(final_answer, str) and final_answer.strip():
                    return True
                if event.get("type") == "agent_end" and event.get("isTerminal") is True:
                    try:
                        _terminal_output(event, path)
                        return True
                    except Refusal:
                        pass
                texts: list[str] = []
                message = event.get("message")
                if isinstance(message, dict) and message.get("role") == "assistant":
                    t = _text_content(message)
                    if t:
                        texts.append(t)
                messages = event.get("messages")
                if isinstance(messages, list):
                    for item in messages:
                        if isinstance(item, dict) and item.get("role") == "assistant":
                            t = _text_content(item)
                            if t:
                                texts.append(t)
                for key in ("verdict", "final_answer"):
                    val = event.get(key)
                    if isinstance(val, str) and val.strip():
                        texts.append(val)
                for text in texts:
                    cleaned = _ANSI.sub("", text)
                    without_capacity = _CAPACITY_PATTERN.sub("", cleaned)
                    for line in without_capacity.splitlines():
                        if _VERDICT_LINE.match(line.strip()):
                            return True
                    if _has_structured_verdict_text(without_capacity):
                        return True
    except OSError:
        pass
    return False


def snapshot_handback(directory: Path) -> dict[str, tuple[int, int]]:
    snapshot: dict[str, tuple[int, int]] = {}
    if not directory.is_dir():
        return snapshot
    try:
        for path in directory.rglob("*"):
            if path.is_file():
                try:
                    st = path.stat()
                    snapshot[str(path.relative_to(directory))] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    pass
    except OSError:
        pass
    return snapshot


ROUND_MARKER = "ROUND KIND: evidence-only"
ROUND_RECORD = re.compile(
    rb"(?P<head>[0-9a-f]{40})\n"
    rb"(?P<kind>ROUND KIND: evidence-only\n)?"
    rb"(?:DIFF MAIN: (?P<main>[0-9a-f]{40})\n)?"
)


def regular_bytes(path: Path, limit: int) -> bytes:
    """No following symlinks, blocking on FIFOs, or accepting unreadable files."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        mode = os.fstat(handle.fileno()).st_mode
        if not stat.S_ISREG(mode) or not mode & 0o444:
            raise ValueError("nonregular or unreadable file")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file too large")
    return data


def read_round_record(path: Path) -> tuple[str, str, str]:
    try:
        match = ROUND_RECORD.fullmatch(regular_bytes(path, 119))
    except ValueError:
        raise ValueError("malformed round record") from None
    if match is None:
        raise ValueError("malformed round record")
    return (
        match["head"].decode("ascii"),
        "evidence-only" if match["kind"] else "code",
        match["main"].decode("ascii") if match["main"] else "",
    )


def brief_kind(path: Path, selected: str | None = None) -> str:
    # Raw LF-delimited lines, including EOF. Duplicates are idempotent here;
    # CRLF, bullets, quoting, case and whitespace near misses never elect.
    text = path.read_bytes().decode("utf-8")
    kind = "evidence-only" if ROUND_MARKER in text.split("\n") else "code"
    if selected is not None and selected != kind:
        raise ValueError("round_kind_conflict")
    return kind


def strict_snapshot(directory: Path) -> dict[str, tuple[int, int]]:
    """Complete top-level Markdown baseline; never a partial or repaired map."""
    snapshot = {}
    for path in directory.iterdir():
        if path.name.endswith(".md"):
            regular_bytes(path, 8 << 20).decode("utf-8")
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("nonregular Markdown")
            snapshot[path.name] = (st.st_mtime_ns, st.st_size)
    return snapshot


def read_protected_snapshot(path: Path) -> dict:
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate snapshot key")
        return result
    data = json.loads(regular_bytes(path, 8 << 20), object_pairs_hook=unique)
    if not isinstance(data, dict) or not all(
        isinstance(key, str) and Path(key).name == key and key.endswith(".md")
        and isinstance(value, list) and len(value) == 2
        and all(type(item) is int and item >= 0 for item in value)
        for key, value in data.items()
    ):
        raise ValueError("malformed snapshot")
    return data


def _exclusive_publish(path: Path, data: bytes) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
    finally:
        os.unlink(temporary)


def publish_round(
    record: Path, head: str, scratch: Path, roots: list[Path],
    kind: str = "code", diff_main: str = "",
) -> None:
    """Serialize both launch routes; snapshot first, .head last, never repair.

    A stop with only a snapshot requires a new round. A complete pair is
    reused byte-for-byte, without looking at returned hand-back contents.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", head) or (
        diff_main and not re.fullmatch(r"[0-9a-f]{40}", diff_main)
    ) or kind not in ("code", "evidence-only"):
        raise ValueError("invalid")
    parent = record.parent.resolve()
    real = parent / record.name
    if parent != scratch.resolve() / "dispatch" or any(
        real.is_relative_to(root.resolve()) for root in roots
    ):
        raise ValueError("unconfined")
    parent.mkdir(parents=True, exist_ok=True)
    record = real
    snapshot = record.with_suffix(".snapshot.json")
    expected = (head + "\n" + (ROUND_MARKER + "\n" if kind == "evidence-only" else "")
                + ("DIFF MAIN: " + diff_main + "\n" if diff_main else "")).encode("ascii")
    lock = os.open(str(record) + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(lock).st_mode):
            raise ValueError("malformed")
        fcntl.flock(lock, fcntl.LOCK_EX)
        has_head = os.path.lexists(record)
        has_snapshot = os.path.lexists(snapshot)
        if has_head:
            try:
                read_round_record(record)
                actual = regular_bytes(record, 119)
            except (OSError, ValueError):
                raise ValueError("malformed") from None
            if actual != expected:
                raise ValueError("conflict")
        if kind == "evidence-only":
            if has_head != has_snapshot:
                raise ValueError("snapshot_incomplete")
            if has_head:
                try:
                    read_protected_snapshot(snapshot)
                except (OSError, ValueError):
                    raise ValueError("snapshot_invalid") from None
                return
            try:
                baseline = strict_snapshot(roots[-1])
            except (OSError, ValueError, UnicodeError):
                raise ValueError("snapshot_invalid") from None
            _exclusive_publish(snapshot, json.dumps(baseline).encode("utf-8"))
        elif has_snapshot:
            raise ValueError("conflict")
        if not has_head:
            try:
                _exclusive_publish(record, expected)
            except FileExistsError:
                # Also reject a writer not using the lock; never overwrite it.
                read_round_record(record)
                if regular_bytes(record, 119) != expected:
                    raise ValueError("conflict") from None
    finally:
        os.close(lock)


def check_handback_changed(directory: Path, snapshot: dict[str, tuple[int, int]]) -> bool:
    if not directory.is_dir():
        return False
    try:
        for path in directory.rglob("*"):
            if path.is_file():
                try:
                    st = path.stat()
                except OSError:
                    continue
                if st.st_size <= 0:
                    continue
                rel = str(path.relative_to(directory))
                if rel not in snapshot:
                    return True
                old_mtime, old_size = snapshot[rel]
                if st.st_size != old_size or st.st_mtime_ns != old_mtime:
                    return True
    except OSError:
        pass
    return False


def _extract_failure_output(final: dict[str, Any] | None, raw_path: Path) -> str:
    texts = extract_assistant_texts(raw_path)
    if texts:
        return "\n\n".join(texts)
    if isinstance(final, dict):
        error = final.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"]
        if isinstance(error, str):
            return error
        if isinstance(final.get("message"), str):
            return final["message"]
    return ""


def _terminal_output(final: dict[str, Any], raw_path: Path) -> str:
    if final.get("type") != "agent_end" or final.get("isTerminal") is not True:
        raise Refusal("lane_return_nonterminal")
    messages = final.get("messages")
    if not isinstance(messages, list):
        raise Refusal(
            "lane_return_malformed_json",
            f"{raw_path}: messages is not a list",
        )
    assistant = next(
        (
            message
            for message in reversed(messages)
            if isinstance(message, dict) and message.get("role") == "assistant"
        ),
        None,
    )
    if assistant is None or assistant.get("stopReason") != "stop":
        raise Refusal("lane_return_nonterminal")
    text = _text_content(assistant)
    if not text.strip():
        raise Refusal("lane_return_empty")
    normalized = _ANSI.sub("", text)
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    if lines and all(_WAITING_LINE.fullmatch(line) for line in lines):
        raise Refusal("lane_return_waiting_only")
    return text


def validate_structured_result(path: Path) -> None:
    """Refuse a Codex result with no substantive output."""
    try:
        source = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise Refusal("lane_return_empty") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise Refusal("lane_return_unverifiable") from exc
    if not source.strip():
        raise Refusal("lane_return_empty")
    try:
        result = json.loads(source)
    except json.JSONDecodeError as exc:
        raise Refusal("lane_return_malformed_json", f"{path}: {exc}") from exc
    if not isinstance(result, dict):
        raise Refusal(
            "lane_return_malformed_json",
            f"{path}: result is not a JSON object",
        )
    if any(
        str(result.get(key, "")).lower() in {"error", "failed", "waiting"}
        for key in ("status", "state")
    ):
        raise Refusal("lane_return_nonterminal")

    # Only result fields can substantiate a completed response. Metadata and
    # errors must not turn a failed response into a successful one.
    output_keys = {
        "summary", "message", "content", "text", "output", "result", "response", "final_answer"
    }

    def content(value: Any) -> list[str]:
        if isinstance(value, str):
            return [value.strip()] if value.strip() else []
        if isinstance(value, list):
            return [part for item in value for part in content(item)]
        if isinstance(value, dict):
            return [
                part
                for key, item in value.items()
                if key.lower() in output_keys
                for part in content(item)
            ]
        return []

    parts = content(result)
    if not parts:
        if result and any(key.lower() != "waiting" for key in result):
            raise Refusal("lane_return_nonterminal")
        raise Refusal("lane_return_empty")
    if all(_WAITING_LINE.fullmatch(part) for part in parts):
        raise Refusal("lane_return_waiting_only")


def _complete_handback(handback_path: Path, started_at: float | None) -> str | None:
    """Return the text of a complete, parseable hand-back, else None.

    Complete means a regular UTF-8 file under handback_path with a line that
    states a final STATUS (DONE or BLOCKED), last modified at or after
    started_at (the moment this run started). A file older than that, or any
    file when no start time is known, is not this run's hand-back. The
    directory is shared by every kind at one id and round, so a sibling run
    that writes a status file after this run started cannot be told apart.
    """
    if started_at is None:
        return None
    try:
        files = (
            sorted(path for path in handback_path.rglob("*") if path.is_file())
            if handback_path.is_dir()
            else []
        )
    except OSError:
        return None
    for path in files:
        try:
            if path.stat().st_mtime < started_at:
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if _HANDBACK_STATUS.search(text):
            return text
    return None


def _atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise

def build_result(
    *,
    raw_path: Path,
    result_path: Path,
    output_path: Path,
    requested_model: str,
    exit_status: int,
    handback_path: Path,
    started_at: float | None = None,
    kind: str | None = None,
    retry: int | None = None,
    no_retry_reason: str | None = None,
    retry_reason: str | None = None,
    descendants_unverified: bool = False,
) -> dict[str, Any]:
    reason = no_retry_reason or retry_reason
    final: dict[str, Any] | None = None
    served_model: str | None = None
    try:
        final, served_model = _read_stream(raw_path)
    except Refusal:
        if reason is None:
            raise
        final = {}
    completion_state = "completed"
    try:
        if final:
            output = _terminal_output(final, raw_path)
        else:
            raise Refusal("lane_return_empty")
    except Refusal as refusal:
        # A lane that wrote a complete hand-back but never emitted a terminal
        # turn has finished its work; record it terminal rather than failed.
        # Only a build run writes a hand-back into the directory it shares
        # with every kind at this id and round; a review run's report goes
        # elsewhere, so a status file there is never a review run's own.
        handback_text = (
            _complete_handback(handback_path, started_at)
            if refusal.token == "lane_return_nonterminal" and kind == "build"
            else None
        )
        if handback_text is not None and exit_status == 0:
            output = handback_text
            completion_state = "terminal_handback"
        elif reason is not None:
            completion_state = "failed"
            output = handback_text if handback_text is not None else _extract_failure_output(final, raw_path)
        else:
            raise
    if reason is not None and exit_status != 0:
        completion_state = "failed"
    if served_model is None:
        if reason is not None:
            served_model = requested_model
        else:
            raise Refusal("lane_return_model_unattributed")
    envelope = {
        "schema": SCHEMA,
        "requested_model": requested_model,
        "served_model": served_model,
        "completion_state": completion_state,
        "exit_status": exit_status,
        "output_path": str(output_path),
        "handback_path": str(handback_path),
        "raw_output_path": str(raw_path),
    }
    if retry is not None:
        envelope["retry"] = retry
    if reason is not None:
        envelope["no_retry_reason"] = reason
        envelope["retry_reason"] = reason
    if descendants_unverified:
        envelope["descendants_unverified"] = True
    try:
        _atomic_write(output_path, output)
        _atomic_write(result_path, json.dumps(envelope, indent=2, sort_keys=True) + "\n")
    except OSError as exc:
        raise Refusal("lane_return_unverifiable") from exc
    return envelope


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--requested-model", required=True)
    parser.add_argument("--exit-status", type=int, required=True)
    parser.add_argument("--handback", type=Path, required=True)
    parser.add_argument("--started-at", type=float, default=None)
    parser.add_argument("--kind", choices=("build", "review", "blind"), default=None)
    parser.add_argument("--retry", type=int, default=None)
    parser.add_argument("--no-retry-reason", default=None)
    parser.add_argument("--retry-reason", default=None)
    parser.add_argument("--descendants-unverified", action="store_true")
    return parser


def main() -> int:
    if "--publish-round" in sys.argv[1:]:
        parser = argparse.ArgumentParser(description="Publish protected launch inputs", allow_abbrev=False)
        parser.add_argument("--publish-round", type=Path, required=True)
        parser.add_argument("--head", required=True)
        parser.add_argument("--scratch", type=Path, required=True)
        parser.add_argument("--roots", type=Path, nargs=3, required=True)
        parser.add_argument("--round-kind", choices=("code", "evidence-only"), default="code")
        parser.add_argument("--diff-main", default="")
        parser.add_argument("--prefix", choices=("lane_launch", "roll_queue"), required=True)
        args = parser.parse_args()
        try:
            publish_round(args.publish_round, args.head, args.scratch, args.roots, args.round_kind, args.diff_main)
        except (OSError, ValueError) as error:
            reason = str(error) if isinstance(error, ValueError) else "unwritable"
            sys.stderr.write(f"{args.prefix}_round_head_{reason}: {args.publish_round}\n")
            return 2
        return 0
    if "--brief-kind" in sys.argv[1:]:
        parser = argparse.ArgumentParser(description="Bind the final brief to its selected kind", allow_abbrev=False)
        parser.add_argument("--brief-kind", required=True, type=Path)
        parser.add_argument("--round-kind", choices=("code", "evidence-only"))
        args = parser.parse_args()
        try:
            print(brief_kind(args.brief_kind, args.round_kind))
        except (OSError, UnicodeError, ValueError) as error:
            sys.stderr.write(f"round_kind_invalid: {error}\n")
            return 2
        return 0
    if "--check-structured-result" in sys.argv[1:]:
        parser = argparse.ArgumentParser(description="Check a structured builder result")
        parser.add_argument("--check-structured-result", required=True, type=Path)
        args = parser.parse_args()
        try:
            validate_structured_result(args.check_structured_result)
        except Refusal as exc:
            return _report_refusal(exc)
        return 0
    if "--check-substantive-raw" in sys.argv[1:]:
        parser = argparse.ArgumentParser(description="Check raw event stream for substantive output")
        parser.add_argument("--check-substantive-raw", required=True, type=Path)
        args = parser.parse_args()
        return 0 if has_substantive_raw_output(args.check_substantive_raw) else 1
    if "--snapshot-handback" in sys.argv[1:]:
        parser = argparse.ArgumentParser(description="Snapshot hand-back directory")
        parser.add_argument("--snapshot-handback", required=True, type=Path)
        parser.add_argument("--out", required=True, type=Path)
        args = parser.parse_args()
        snap = snapshot_handback(args.snapshot_handback)
        _atomic_write(args.out, json.dumps(snap))
        return 0
    if "--check-handback-changed" in sys.argv[1:]:
        parser = argparse.ArgumentParser(description="Check if hand-back directory changed")
        parser.add_argument("--check-handback-changed", required=True, type=Path)
        parser.add_argument("--snapshot", required=True, type=Path)
        args = parser.parse_args()
        snap = {}
        if args.snapshot.is_file():
            try:
                snap = json.loads(args.snapshot.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError):
                snap = {}
        return 0 if check_handback_changed(args.check_handback_changed, snap) else 1
    args = _parser().parse_args()
    try:
        build_result(
            raw_path=args.raw,
            result_path=args.result,
            output_path=args.output,
            requested_model=args.requested_model,
            exit_status=args.exit_status,
            handback_path=args.handback,
            started_at=args.started_at,
            kind=args.kind,
            retry=args.retry,
            no_retry_reason=args.no_retry_reason,
            retry_reason=args.retry_reason,
            descendants_unverified=args.descendants_unverified,
        )
    except Refusal as exc:
        sidecar = args.result.with_name(args.result.name + ".refusal.txt")
        return _report_refusal(exc, sidecar)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
