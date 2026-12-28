#!/usr/bin/env python3
"""delivery.py — close-time delivery adapters.

`local` writes the wake-up report beside the ledger in `report_dir`, or in
`SEAT_SCRATCH` for a headless close under the launcher envelope.
The Desktop mirror + glance index and the declared question transport are
adapters selected by `harness_root.delivery` (a string or a list).
Absent / unset selects `local` plus the extras implied by existing config
keys; an explicit value selects exactly the named adapters (`local` is
always included). When a selected target is absent the close skips it and
says so on the stamp; a skip or an adapter error never gates the close.

The finalized stage-2-owned `delivery:` line contains one primary clause per
selected adapter, joined by ` · ` in adapter order. Only this session's mirror
is written; the stage-1 input and every other session's mirror stay untouched.

  local    `local sent` | `local skipped (<ExceptionType>)`
  desktop  `mirror sent` | SKIP_MIRROR | `mirror skipped (envelope)` |
           `mirror skipped (<ExceptionType>)`
  question adapter-owned presence stamps, not send receipts; without an adapter,
           `question transport skipped (no_transport_declared)`

`mix` and `efficiency` are not adapters (they are not part of
`harness_root.delivery` / `selected_adapters`); each runs once, at most, when
`close()` is called with `scratch` set. `efficiency` lands the close's one
efficiency line (`efficiency_line.py`) beside the ledger and returns it for
the CLI to print. They are silent on success and add a
visible ``<receipt> skipped (<ExceptionType>)`` clause on failure, so a receipt
attempt is never invisible.

`waste` is the third receipt with `scratch` set: it runs
`scripts/waste-audit.py --scope seat` after the efficiency line, lands its
block as `<date>-<sot>-session<N>-waste.md` beside the ledger, and returns the
block's first `waste:` line for the CLI to print after the efficiency line. It
routes nothing and gates nothing: any failure (script absent, timeout, a
nonzero exit, no `waste:` line, a failed write) becomes the one line
`waste: unavailable (<reason>)`, and the close goes on unchanged.

Python 3 stdlib only. No network in this module; the waste audit's own
subprocess may read GitHub through `gh` (read-only). No question sink writes.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_lib"))
import question_socket as _question_socket  # noqa: E402

from headless_close import envelope_close_plan, terminal_markers

STAGE2_REGION_START = "<!-- close-stage2:start -->"
STAGE2_REGION_END = "<!-- close-stage2:end -->"
STAGE2_PENDING_DELIVERY = "delivery: pending stage2 adapters"


class RelayRefusal(ValueError):
    """Evidence is well-formed enough to inspect but cannot be trusted."""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _sha_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _decode_sot(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RelayRefusal("sot_not_utf8", f"SoT is not UTF-8: {exc}") from exc


def _session_pattern(session: int) -> re.Pattern[str]:
    return re.compile(rf"^## Session #{session}(?=\s|$).*?$", re.MULTILINE)


def _session_spans(text: str, session: int) -> list[tuple[int, int]]:
    matches = list(_session_pattern(session).finditer(text))
    next_heading = re.compile(r"^## (?!#)", re.MULTILINE)
    spans: list[tuple[int, int]] = []
    for match in matches:
        following = next_heading.search(text, match.end())
        spans.append((match.start(), following.start() if following else len(text)))
    return spans


def _session_blocks(text: str, session: int) -> list[str]:
    return [text[start:end].rstrip() + "\n" for start, end in _session_spans(text, session)]


def _one_stamp(
    data: bytes, session: int, expected_sha: str | None = None
) -> tuple[str, str]:
    blocks = _session_blocks(_decode_sot(data), session)
    if len(blocks) != 1:
        raise RelayRefusal(
            "duplicate_or_missing_stamp",
            f"expected exactly one canonical `## Session #{session}` stamp; observed {len(blocks)}",
        )
    digest = _sha_bytes(blocks[0].encode())
    if expected_sha is not None and digest != expected_sha:
        raise RelayRefusal(
            "stamp_mismatch",
            f"session #{session} stamp hash changed: expected {expected_sha}, observed {digest}",
        )
    return blocks[0], digest


def _stage2_region_match(
    text: str,
    session: int,
    *,
    require_pending: bool | None = None,
) -> re.Match[str]:
    spans = _session_spans(text, session)
    if len(spans) != 1:
        raise RelayRefusal(
            "duplicate_or_missing_stamp",
            f"expected exactly one canonical `## Session #{session}` stamp; observed {len(spans)}",
        )
    pattern = re.compile(
        rf"^{re.escape(STAGE2_REGION_START)}\n"
        rf"(?P<body>[^\r\n]+)\n"
        rf"{re.escape(STAGE2_REGION_END)}(?=\n|$)",
        re.MULTILINE,
    )
    start, end = spans[0]
    target = text[start:end]
    matches = [
        match for match in pattern.finditer(text) if start <= match.start() and match.end() <= end
    ]
    if (
        len(matches) != 1
        or target.count(STAGE2_REGION_START) != 1
        or target.count(STAGE2_REGION_END) != 1
    ):
        raise RelayRefusal(
            "stage2_region_invalid",
            "canonical stamp must contain exactly one bounded stage2 delivery region",
        )
    body = matches[0].group("body")
    if body != STAGE2_PENDING_DELIVERY and not (
        body.startswith("delivery: ") and body[len("delivery: ") :].strip()
    ):
        raise RelayRefusal(
            "stage2_region_invalid",
            "stage2 delivery region must contain pending state or one delivery line",
        )
    if require_pending is True and body != STAGE2_PENDING_DELIVERY:
        raise RelayRefusal(
            "stage2_region_invalid",
            "stage1 candidate must leave delivery pending until adapters execute",
        )
    if require_pending is False and body == STAGE2_PENDING_DELIVERY:
        raise RelayRefusal(
            "stage2_region_incomplete",
            "stage2 delivery region is still pending",
        )
    return matches[0]


def stage2_delivery_target(
    data: bytes, session: int, *, require_pending: bool | None = None
) -> str:
    text = _decode_sot(data)
    _stage2_region_match(text, session, require_pending=require_pending)
    return _one_stamp(data, session)[0]


def validate_stage1(data: bytes, session: int) -> str:
    """One pending session stamp, with its heading at byte zero."""
    try:
        text = data.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError(f"stage1_not_utf8: {exc}") from exc
    first = text.splitlines()[0] if text else ""
    if _session_pattern(session).fullmatch(first) is None:
        raise ValueError("stage1_session_mismatch")
    if sum(line.startswith("## Session #") for line in text.splitlines()) != 1:
        raise ValueError("duplicate_or_missing_stamp")
    _stage2_region_match(text, session, require_pending=True)
    return text


def finalize_stage2_delivery(
    data: bytes, session: int, delivery_line: str
) -> tuple[bytes, str]:
    if (
        "\n" in delivery_line
        or "\r" in delivery_line
        or not delivery_line.startswith("delivery: ")
        or not delivery_line[len("delivery: ") :].strip()
        or delivery_line == STAGE2_PENDING_DELIVERY
    ):
        raise RelayRefusal(
            "stage2_region_invalid",
            "delivery result must be one finalized delivery line",
        )
    text = _decode_sot(data)
    match = _stage2_region_match(text, session)
    updated = text[: match.start("body")] + delivery_line + text[match.end("body") :]
    encoded = updated.encode()
    return encoded, stage2_delivery_target(encoded, session, require_pending=False)


HERE = Path(__file__).resolve().parent
SKILLS_DIR = HERE.parent


DEFAULT_DELIVERY = "local"
ADAPTER_LOCAL = "local"
ADAPTER_DESKTOP = "desktop"
ADAPTER_QUESTION = "question"
ADAPTER_MIX = "mix"
ADAPTER_EFFICIENCY = "efficiency"

SKIP_MIRROR = "mirror skipped (no ~/Desktop)"


def expand_user(path: str, home: Path) -> Path:
    """Resolve `~` against `home`, not the process home.

    A close running with an injected home (a test, a coworker machine, a
    headless host) must never expand onto the real `$HOME`.
    """
    text = (path or "").strip()
    if text == "~":
        return home
    if text.startswith("~/"):
        return home / text[2:]
    return Path(text)


def normalize_delivery(value: Any) -> tuple[str, ...]:
    """String or list → adapter names. Empty / None → `("local",)`."""
    if value is None or value is False or value == "":
        return (DEFAULT_DELIVERY,)
    if isinstance(value, str):
        name = value.strip()
        return (name,) if name else (DEFAULT_DELIVERY,)
    if isinstance(value, (list, tuple)):
        names = tuple(str(v).strip() for v in value if str(v).strip())
        return names if names else (DEFAULT_DELIVERY,)
    return (DEFAULT_DELIVERY,)


def selected_adapters(
    delivery_value: Any, config: Mapping[str, Any] | None = None
) -> tuple[str, ...]:
    """The adapters this close will attempt.

    `None` (absent / unset) picks up extras implied by existing config keys
    (`handoff_mirror_path` → desktop, `wakeup_report` → question). Explicit
    channel names are adapter-owned and filtered from its status, never inferred
    from a transport checkout. `local` is always included.
    """
    cfg = config or {}
    if delivery_value is None:
        names = [ADAPTER_LOCAL]
        if cfg.get("handoff_mirror_path"):
            names.append(ADAPTER_DESKTOP)
        if cfg.get("wakeup_report"):
            names.append(ADAPTER_QUESTION)
    else:
        names = list(normalize_delivery(delivery_value))
    if ADAPTER_LOCAL not in names:
        names.insert(0, ADAPTER_LOCAL)
    seen: list[str] = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return tuple(seen)


def stamp_delivery_line(parts: Sequence[str]) -> str:
    if not parts:
        return "delivery: local"
    return "delivery: " + " · ".join(parts)


def extract_sot_paste_block(text: str) -> str:
    """Every fenced kickoff block, fences included and bytes preserved."""
    if not text:
        return ""
    lines = text.splitlines(keepends=True)
    blocks: list[str] = []
    buf: list[str] = []
    in_fence = False
    for line in lines:
        if line.startswith("```"):
            buf.append(line)
            if in_fence:
                blocks.append("".join(buf))
                buf = []
                in_fence = False
            else:
                in_fence = True
        elif in_fence:
            buf.append(line)
    return "".join(blocks)


def session_artifact_name(
    date_s: str, sot_stem: str, session_n: int, suffix: str = ""
) -> str:
    """`<YYYY-MM-DD>-<sot-stem>-session<N>[suffix].md`."""
    return f"{date_s}-{sot_stem}-session{session_n}{suffix}.md"


def ensure_stamp_writable(path: Path, stamp: str) -> None:
    """Refuse an existing stamp unless its bytes already match."""
    if path.exists() and path.read_bytes() != stamp.encode("utf-8"):
        raise FileExistsError(f"refusing to replace existing stamp: {path}")


def write_stamp(path: Path, stamp: str) -> None:
    """Write a stamp once; an existing stamp must already be byte-identical."""
    ensure_stamp_writable(path, stamp)
    if not path.exists():
        path.write_bytes(stamp.encode("utf-8"))


def _desktop_present(home: Path) -> bool:
    return (home / "Desktop").is_dir()




def _compose_mirror_body(wakeup_body: str, paste_block: str) -> str:
    banner = (wakeup_body or "").rstrip()
    block = paste_block or ""
    if block and not block.endswith("\n"):
        block += "\n"
    if block:
        return banner + "\n\n" + block
    return banner + "\n"


@dataclass(frozen=True)
class DeliveryOutcome:
    stamp_line: str
    ledger_path: Path
    wakeup_path: Optional[Path]
    mirror_path: Optional[Path]
    skipped: tuple[str, ...]
    mix_report_path: Optional[Path] = None
    ledger_line: Optional[str] = None
    efficiency_path: Optional[Path] = None
    efficiency_line: Optional[str] = None
    waste_path: Optional[Path] = None
    waste_line: Optional[str] = None


WASTE_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "waste-audit.py"
WASTE_TIMEOUT_SECONDS = 300
WASTE_PREFIX = "waste:"


def _waste_unavailable(reason: str) -> str:
    text = " ".join(str(reason).split())[:160] or "no reason given"
    return f"{WASTE_PREFIX} unavailable ({text})"


def waste_block(
    scratch: Path,
    report_path: Path,
    *,
    home: Path,
    script: Optional[Path] = None,
    timeout: Optional[float] = None,
) -> tuple[Optional[Path], str]:
    """Run the seat-scope waste audit; return (its report file, its one line).

    A receipt like the efficiency line: it never raises and never gates the
    close. Any failure returns ``(None, "waste: unavailable (<reason>)")``.
    """
    script = WASTE_SCRIPT if script is None else script
    timeout = WASTE_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        if not Path(script).is_file():
            return None, _waste_unavailable("waste-audit.py not found")
        env = dict(os.environ)
        env["HOME"] = str(home)
        result = subprocess.run(
            [sys.executable, "-I", str(script), "--scope", "seat", "--scratch", str(scratch)],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        if result.returncode != 0:
            tail = (result.stderr or "").strip().splitlines()
            return None, _waste_unavailable(
                tail[-1] if tail else f"waste-audit.py exited {result.returncode}"
            )
        lines = (result.stdout or "").splitlines()
        if not lines or not lines[0].startswith(WASTE_PREFIX + " "):
            return None, _waste_unavailable("no waste line in the audit output")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(result.stdout, encoding="utf-8")
        return report_path, lines[0]
    except subprocess.TimeoutExpired:
        return None, _waste_unavailable(f"timed out after {timeout:g}s")
    except Exception as exc:  # noqa: BLE001 — a receipt never gates a close
        return None, _waste_unavailable(type(exc).__name__)


def _write_local(
    report_dir: Path, date_s: str, sot_stem: str, session_n: int, wakeup_body: str
) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    wakeup_path = report_dir / session_artifact_name(
        date_s, sot_stem, session_n, "-wakeup"
    )
    wakeup_path.write_text(wakeup_body, encoding="utf-8")
    return wakeup_path


def _write_desktop(
    home: Path,
    config: Mapping[str, Any],
    date_s: str,
    sot_stem: str,
    session_n: int,
    following_session_ns: Sequence[int],
    body: str,
) -> tuple[Path, tuple[Path, ...]]:
    mirror_cfg = str(config.get("handoff_mirror_path") or "~/Desktop/CLAUDE-NEXT/")
    index_cfg = str(config.get("handoff_mirror_index_path") or "~/Desktop/CLAUDE-NEXT.md")
    mirror_dir = expand_user(mirror_cfg, home)
    index_path = expand_user(index_cfg, home)
    mirror_dir.mkdir(parents=True, exist_ok=True)
    body_bytes = body.encode("utf-8")
    mirror_path = mirror_dir / session_artifact_name(date_s, sot_stem, session_n)
    following_paths = [
        mirror_dir / session_artifact_name(date_s, sot_stem, number)
        for number in following_session_ns
    ]
    refused: list[Path] = []
    if not mirror_path.exists() or mirror_path.read_bytes() != body_bytes:
        mirror_path.write_bytes(body_bytes)
    for path in following_paths:
        if path.exists():
            if path.read_bytes() != body_bytes:
                refused.append(path)
        else:
            path.write_bytes(body_bytes)
    rows = []
    for child in sorted(mirror_dir.iterdir(), key=lambda p: p.name, reverse=True):
        if child.is_file():
            rows.append(f"- [{child.name}]({child.name})")
    index_body = "# CLAUDE-NEXT\n\n" + ("\n".join(rows) + "\n" if rows else "")
    if not index_path.exists() or index_path.read_text(encoding="utf-8") != index_body:
        index_path.write_text(index_body, encoding="utf-8")
    return mirror_path, tuple(refused)


def _delivery_from_config(cfg: Mapping[str, Any]) -> Any:
    """Raw `harness_root.delivery`, or `None` when the key is absent / null.

    Does not substitute the resolver default: that would collapse an unset
    key into explicit `"local"` and drop the extras implied by config keys.
    """
    hr = cfg.get("harness_root")
    if not isinstance(hr, Mapping) or "delivery" not in hr:
        return None
    return hr.get("delivery")


def close(
    *,
    stage1_path: Path,
    report_dir: Path,
    home: Path,
    wakeup_body: str,
    config: Mapping[str, Any] | None = None,
    delivery: Any = None,
    date: str | None = None,
    sot_stem: str = "wave-current",
    session_n: int = 2,
    env: Mapping[str, str] | None = None,
    scratch: Path | None = None,
    paste_block_path: Path | None = None,
    ledger_db: str | Path | None = None,
    items: str | Path | None = None,
) -> DeliveryOutcome:
    """Run delivery adapters, then finalize only the canonical stamp's
    stage-2-owned delivery region. Never raises for an adapter skip or error.

    `home` and `env` are passed to the declared adapter as constructor context;
    tests pass a temp home and synthetic environment.

    `scratch` (optional, DE9/DH13): this session's scratch dir — the same one
    that holds the launch ledgers and persisted ``*.result.json`` review phase
    results. When given, the close lands the model-mix receipt, the efficiency
    line and the waste block (`waste_block`) beside the ledger. The receipts
    route and gate nothing. `items` (optional) is the close's per-item JSON; it
    names the merged rows the efficiency line counts.
    A build/write failure degrades its path to ``None`` and appends a visible
    skipped clause to ``parts``/``skipped``. Omitting `scratch` closes exactly
    as before.

    After the final stamp lands, append one ``session.closed`` to an existing
    ledger (`ledger_db`, else ``LEDGER_DB`` in `env`). Its fail-open result
    is ``ledger_line``.
    """
    cfg = dict(config or {})
    if delivery is None:
        delivery = _delivery_from_config(cfg)
    adapters = selected_adapters(delivery, cfg)
    date_s = date or date_today()
    env_map = env if env is not None else {}
    prefixes = terminal_markers.effective_prefixes()
    envelope_plan = envelope_close_plan(
        env_map, date_s, sot_stem, session_n, prefixes=prefixes
    )
    if envelope_plan is not None:
        report_dir = envelope_plan.report_dir
    parts: list[str] = []
    skipped: list[str] = []
    wakeup_path: Optional[Path] = None
    mirror_path: Optional[Path] = None

    try:
        existing_bytes = stage1_path.read_bytes()
    except OSError as exc:
        raise ValueError(f"stage1_unreadable: {stage1_path}: {exc}") from exc
    stamp_before_delivery = validate_stage1(existing_bytes, session_n)
    if envelope_plan is not None:
        for line in envelope_plan.stamp_lines:
            if stamp_before_delivery.splitlines().count(line) != 1:
                raise ValueError(f"missing envelope close stamp line: {line}")
    try:
        paste_block = (extract_sot_paste_block(paste_block_path.read_text(encoding="utf-8"))
                       if paste_block_path is not None else "")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"paste_block_unreadable: {paste_block_path}: {exc}") from exc
    mirror_body = _compose_mirror_body(wakeup_body, paste_block)
    following_session_ns = ()

    if ADAPTER_LOCAL in adapters:
        try:
            wakeup_path = _write_local(
                report_dir, date_s, sot_stem, session_n, wakeup_body
            )
            parts.append("local sent")
        except Exception as exc:  # noqa: BLE001 — adapters never gate a close
            parts.append(f"local skipped ({type(exc).__name__})")
            skipped.append(ADAPTER_LOCAL)

    if ADAPTER_DESKTOP in adapters:
        if envelope_plan is not None:
            parts.append("mirror skipped (envelope)")
            skipped.append(ADAPTER_DESKTOP)
        elif not _desktop_present(home):
            parts.append(SKIP_MIRROR)
            skipped.append(ADAPTER_DESKTOP)
        else:
            try:
                mirror_path, refused = _write_desktop(
                    home,
                    cfg,
                    date_s,
                    sot_stem,
                    session_n,
                    following_session_ns,
                    mirror_body,
                )
                parts.append("mirror sent")
                for path in refused:
                    parts.append(f"mirror {path.name} skipped (FileExistsError)")
                if refused:
                    skipped.append(ADAPTER_DESKTOP)
            except Exception as exc:  # noqa: BLE001
                parts.append(f"mirror skipped ({type(exc).__name__})")
                skipped.append(ADAPTER_DESKTOP)

    channels = [name for name in adapters if name not in (ADAPTER_LOCAL, ADAPTER_DESKTOP)]
    if channels:
        try:
            status = _question_socket.status(
                continuation_root=env_map.get("LK_CONTINUATION_DIR")
                or str(home / ".claude" / "continuations"),
                home=home, environment=env_map)
            if status["kind"] == "refused":
                for problem in status["problems"]:
                    parts.append("question transport skipped (%s)" % problem["code"])
                skipped.append(ADAPTER_QUESTION)
            else:
                emitted = set()
                for name in channels:
                    for channel in status["channels"]:
                        if (name == ADAPTER_QUESTION or channel["channel"] == name) and channel["channel"] not in emitted:
                            emitted.add(channel["channel"])
                            parts.append(channel["part"])
                            if not channel["present"]:
                                skipped.append(channel["channel"])
        except _question_socket.SocketError as exc:
            parts.append("question transport skipped (%s)" % exc.field)
            skipped.append(ADAPTER_QUESTION)

    mix_report_path: Optional[Path] = None
    efficiency_path: Optional[Path] = None
    efficiency_text: Optional[str] = None
    waste_path: Optional[Path] = None
    waste_text: Optional[str] = None
    if scratch is not None:
        try:
            import mix_report

            mix_report_path = mix_report.write_report(
                Path(scratch),
                report_dir / session_artifact_name(date_s, sot_stem, session_n, "-mix"),
            )
        except Exception as exc:  # noqa: BLE001 — a receipt never gates a close
            mix_report_path = None
            parts.append(f"mix report skipped ({type(exc).__name__})")
            skipped.append(ADAPTER_MIX)
        try:
            import efficiency_line

            efficiency = efficiency_line.build_report(
                Path(scratch), items_path=Path(items) if items else None
            )
            efficiency_path = efficiency_line.write_report(
                efficiency,
                report_dir
                / session_artifact_name(date_s, sot_stem, session_n, "-efficiency"),
            )
            efficiency_text = efficiency.line
        except Exception as exc:  # noqa: BLE001 — a receipt never gates a close
            efficiency_path = None
            efficiency_text = None
            parts.append(f"efficiency line skipped ({type(exc).__name__})")
            skipped.append(ADAPTER_EFFICIENCY)
        waste_path, waste_text = waste_block(
            Path(scratch),
            report_dir / session_artifact_name(date_s, sot_stem, session_n, "-waste"),
            home=home,
        )

    stamp_line = stamp_delivery_line(parts)
    _, stamp = finalize_stage2_delivery(existing_bytes, session_n, stamp_line)
    ledger_path = report_dir / session_artifact_name(
        date_s, sot_stem, session_n, "-stamp"
    )
    ensure_stamp_writable(ledger_path, stamp)

    report_dir.mkdir(parents=True, exist_ok=True)
    write_stamp(ledger_path, stamp)
    ledger_line = _record_close(ledger_db, env_map, ledger_path, session_n, stamp_line)

    return DeliveryOutcome(
        ledger_line=ledger_line,
        stamp_line=stamp_line,
        mix_report_path=mix_report_path,
        efficiency_path=efficiency_path,
        efficiency_line=efficiency_text,
        waste_path=waste_path,
        waste_line=waste_text,
        ledger_path=ledger_path,
        wakeup_path=wakeup_path,
        mirror_path=mirror_path,
        skipped=tuple(skipped),
    )


def _record_close(
    ledger_db: str | Path | None,
    env: Mapping[str, str],
    stamp_path: Path,
    session_n: int,
    stamp_line: str,
) -> str:
    """Dual-write this close to the state ledger; fail-open, one line back."""
    try:
        import close_ledger

        return close_ledger.record_session_closed(
            close_ledger.resolve_db(ledger_db, env),
            stamp_path=stamp_path,
            session_n=session_n,
            outcome=f"Session #{session_n} closed; {stamp_line}",
            env=env,
        ).line
    except Exception as exc:  # noqa: BLE001 — the ledger half never gates a close
        reason = " ".join(str(exc).split()) or type(exc).__name__
        return f"ledger close dual-write refused: {reason}"


def date_today() -> str:
    return date.today().isoformat()


def _main(argv: Optional[list[str]] = None) -> int:
    import argparse
    import json as json_mod
    import os

    parser = argparse.ArgumentParser(prog="delivery.py")
    parser.add_argument("--stage1", required=True)
    parser.add_argument("--paste-block")
    parser.add_argument("--report-dir", required=True)
    parser.add_argument("--wakeup-body", required=True)
    parser.add_argument("--config", default=str(HERE / "config.json"))
    parser.add_argument("--date", default=None)
    parser.add_argument("--home", default=None)
    parser.add_argument("--session", type=int, default=2)
    parser.add_argument("--sot-stem", default=None)
    parser.add_argument(
        "--scratch",
        default=None,
        help="session scratch dir; when given, also lands the model-mix, "
        "efficiency-line receipts beside the ledger",
    )
    parser.add_argument(
        "--items",
        default=None,
        help="the close's per-item JSON (item_id/outcome/pr_refs); names the "
        "merged rows the efficiency line counts",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="existing state ledger DB for the session.closed dual-write "
        "(default: LEDGER_DB)",
    )
    args = parser.parse_args(argv)
    home = Path(args.home) if args.home else Path(os.path.expanduser("~"))
    try:
        report_dir = Path(args.report_dir).expanduser()
    except RuntimeError as exc:  # `~name` with no such user
        sys.stderr.write(f"delivery: --report-dir {args.report_dir}: {exc}\n")
        return 2
    try:
        cfg = json_mod.loads(Path(args.config).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    try:
        outcome = close(
            stage1_path=Path(args.stage1),
            paste_block_path=Path(args.paste_block) if args.paste_block else None,
            report_dir=report_dir,
            home=home,
            wakeup_body=Path(args.wakeup_body).read_text(encoding="utf-8")
            if Path(args.wakeup_body).is_file()
            else args.wakeup_body,
            config=cfg,
            date=args.date,
            sot_stem=args.sot_stem or "wave-current",
            session_n=args.session,
            env=os.environ,
            scratch=Path(args.scratch) if args.scratch else None,
            ledger_db=args.db,
            items=args.items,
        )
    except ValueError as exc:
        sys.stderr.write(f"delivery: {exc}\n")
        return 2
    sys.stdout.write(outcome.stamp_line + "\n")
    if outcome.efficiency_line:
        sys.stdout.write(outcome.efficiency_line + "\n")
    if outcome.waste_line:
        sys.stdout.write(outcome.waste_line + "\n")
    if outcome.ledger_line:
        _emit_stderr(outcome.ledger_line)
    return 0


def _emit_stderr(line: str) -> None:
    """One stderr line; a closed or broken stderr never changes the exit code."""
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.write(line + "\n")
        stream.flush()
    except (OSError, ValueError):
        pass


if __name__ == "__main__":
    raise SystemExit(_main())
