#!/usr/bin/env python3
"""Attribute a seat transcript's context growth by tool and command.

Usage: seat_attrib.py <transcript.jsonl> [--json]

Read-only and stdlib only: it reads the transcript and writes to stdout.

Method. The ground truth is the per-request token delta, never chars/4
(measured on real seat transcripts the ratio is ~1.9 chars/token, not 4).
For each request (assistant lines deduplicated by message.id; one request can
span several JSONL lines):

    context_k = input_tokens + cache_read_input_tokens + cache_creation_input_tokens
    growth_k  = context_k - context_{k-1}

Everything that entered the context between request k-1 and request k is
attributed that growth: request k-1's own output (tool_use inputs, text,
thinking), the tool results, user / notification / cross-session text and
system-reminder attachments. Where one delta covers several items it is split
in proportion to the items' character length. Thinking is the exception: the
transcript stores it redacted, so its tokens come exactly from
usage.output_tokens_details.thinking_tokens and are taken off the delta first.
Fixed per-request framing is not a separate class; it is spread across the
items of the delta, and reported on its own as the median growth of requests
that carried no tool result.
"""

from __future__ import annotations

import fnmatch
import json
import re
import shlex
import statistics
import sys
from datetime import datetime

SPILL_MARK = "/tool-results/"
REVIEW_PATTERNS = ("*review*.out", "*.result.output.md")
READ_COMMANDS = ("cat", "sed", "head", "tail", "grep")


def is_review_path(path: str) -> bool:
    base = path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(base, pat) for pat in REVIEW_PATTERNS)


def bash_reads_review_output(command: str) -> bool:
    if bash_first_word(command) not in READ_COMMANDS:
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    return any(is_review_path(w) for w in words)
TASK_ID_RE = re.compile(r"<task-id>\s*([^<\s]+)\s*</task-id>")
CROSS_SESSION_PREFIX = "Another Claude session sent a message"


def bash_first_word(command: str) -> str:
    """First meaningful word of a shell command: skips VAR=x, cd X &&, timeout N."""
    text = command.strip()
    for _ in range(8):
        m = re.match(r"cd\s+\S+\s*(?:&&|;)\s*", text)
        if m:
            text = text[m.end():]
            continue
        m = re.match(r"[A-Za-z_][A-Za-z0-9_]*=\S*\s+", text)
        if m:
            text = text[m.end():]
            continue
        m = re.match(r"timeout\s+\S+\s+", text)
        if m:
            text = text[m.end():]
            continue
        break
    m = re.match(r"[\w./~-]+", text)
    if not m:
        return "?"
    return m.group(0).rsplit("/", 1)[-1] or "?"


def result_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            else:
                parts.append(json.dumps(block))
        return "".join(parts)
    return json.dumps(content)


def rendered_len(entry: dict) -> int:
    rendered = entry.get("rendered")
    if not rendered:
        return 0
    return sum(len(r.get("content", "")) for r in rendered if isinstance(r, dict))


def parse_ts(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        return None


class Item:
    __slots__ = ("cls", "sub", "chars", "exact", "flags", "has_result")

    def __init__(self, cls, sub=None, chars=0, exact=None, flags=(), has_result=False):
        self.cls = cls
        self.sub = sub
        self.chars = chars
        self.exact = exact
        self.flags = tuple(flags)
        self.has_result = has_result


def classify_call(name: str, inp: dict):
    """(sub, flags) for a tool call, shared by its input and its result."""
    flags = []
    sub = None
    if name == "Bash":
        command = str((inp or {}).get("command", ""))
        sub = bash_first_word(command)
        if SPILL_MARK in command:
            flags.append("spill_read")
        if bash_reads_review_output(command):
            flags.append("review_read")
    elif name == "Read":
        path = str((inp or {}).get("file_path", ""))
        if SPILL_MARK in path:
            sub = "spill"
            flags.append("spill_read")
        elif is_review_path(path):
            sub = "review-output"
            flags.append("review_read")
        else:
            sub = "other"
    return sub, flags


def analyse(path: str) -> dict:
    calls = {}  # tool_use id -> (name, sub, flags)
    seen_notif_ids = {}
    requests = []  # dicts: id, context, tool_results(bool), delta, items
    pending: list[Item] = []
    current_id = None
    seen_request_ids = set()
    current_usage = None
    thinking_added = set()
    first_ts = last_ts = None
    tool_call_count = 0
    counted_calls = set()

    def add_assistant_blocks(msg, rid):
        nonlocal tool_call_count
        usage = msg.get("usage") or {}
        content = msg.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            kind = block.get("type")
            if kind == "tool_use":
                name = block.get("name", "?")
                inp = block.get("input", {})
                sub, flags = classify_call(name, inp)
                if block.get("id") not in counted_calls:
                    counted_calls.add(block.get("id"))
                    tool_call_count += 1
                calls[block.get("id")] = (name, sub, flags)
                pending.append(Item("tool_use:" + name, sub, len(json.dumps(inp))))
            elif kind == "text":
                pending.append(Item("assistant_text", None, len(block.get("text", ""))))
            elif kind == "thinking":
                if rid in thinking_added:
                    continue
                thinking_added.add(rid)
                tokens = (usage.get("output_tokens_details") or {}).get("thinking_tokens")
                if tokens is None:
                    pending.append(Item("thinking", None, len(block.get("thinking", ""))))
                else:
                    pending.append(Item("thinking", None, 0, exact=float(tokens)))

    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            try:
                entry = json.loads(raw)
            except Exception:
                continue
            if entry.get("isSidechain"):
                continue
            ts = parse_ts(entry.get("timestamp")) if entry.get("timestamp") else None
            if ts:
                first_ts = first_ts or ts
                last_ts = ts
            etype = entry.get("type")
            if etype == "assistant":
                msg = entry.get("message") or {}
                rid = msg.get("id")
                usage = msg.get("usage")
                if rid is None or usage is None:
                    continue
                if rid != current_id and rid in seen_request_ids:
                    continue
                if rid != current_id:
                    seen_request_ids.add(rid)
                    ctx = (
                        usage.get("input_tokens", 0)
                        + usage.get("cache_read_input_tokens", 0)
                        + usage.get("cache_creation_input_tokens", 0)
                    )
                    requests.append(
                        {"id": rid, "context": ctx, "items": list(pending)}
                    )
                    pending.clear()
                    current_id = rid
                add_assistant_blocks(msg, rid)
            elif etype == "user":
                msg = entry.get("message") or {}
                content = msg.get("content")
                if isinstance(content, str):
                    pending.append(user_text_item(content, seen_notif_ids))
                elif isinstance(content, list):
                    for block in content:
                        kind = block.get("type")
                        if kind == "tool_result":
                            name, sub, flags = calls.get(
                                block.get("tool_use_id"), ("?", None, ())
                            )
                            pending.append(
                                Item(
                                    "tool_result:" + name,
                                    sub,
                                    len(result_text(block.get("content"))),
                                    flags=flags,
                                    has_result=True,
                                )
                            )
                        elif kind == "text":
                            pending.append(
                                user_text_item(block.get("text", ""), seen_notif_ids)
                            )
            elif etype == "attachment":
                att = entry.get("attachment") or {}
                kind = att.get("type", "?")
                size = rendered_len(entry)
                if kind == "queued_command":
                    prompt = str(att.get("prompt", ""))
                    if prompt.lstrip().startswith("<task-notification>"):
                        item = user_text_item(prompt, seen_notif_ids)
                        item.chars = size or item.chars
                        pending.append(item)
                    else:
                        pending.append(Item("queued_prompt", None, size or len(prompt)))
                elif size:
                    pending.append(Item("system_reminder", kind, size))

    # first request is birth context: its pending items entered before it.
    flags_tot = {"spill_read": [0.0, 0], "review_read": [0.0, 0], "duplicate_notification": [0.0, 0]}
    classes = {}
    deltas = []
    no_result_growth = []
    negative = 0.0
    prev = None
    for req in requests:
        if prev is None:
            prev = req
            continue
        delta = req["context"] - prev["context"]
        items = req["items"]
        deltas.append(delta)
        if not any(i.has_result for i in items):
            no_result_growth.append(delta)
        if delta <= 0:
            negative += delta
            prev = req
            continue
        exact_total = sum(i.exact for i in items if i.exact is not None)
        scale = min(1.0, delta / exact_total) if exact_total else 1.0
        remaining = delta - min(delta, exact_total)
        char_total = sum(i.chars for i in items if i.exact is None)
        for item in items:
            if item.exact is not None:
                share = item.exact * scale
            elif char_total:
                share = remaining * item.chars / char_total
            else:
                share = 0.0
            if share == 0.0 and item.exact is None:
                tally(classes, item, 0.0)
                continue
            tally(classes, item, share)
            for flag in item.flags:
                flags_tot[flag][0] += share
                flags_tot[flag][1] += 1
        # unattributed remainder when no item carries characters
        attributed = sum(
            (i.exact * scale if i.exact is not None else (remaining * i.chars / char_total if char_total else 0))
            for i in items
        )
        if delta - attributed > 0.5:
            tally(classes, Item("unattributed", None, 0), delta - attributed)
        prev = req

    # duplicate notifications are tracked inside user_text_item via flags
    first_ctx = requests[0]["context"] if requests else 0
    last_ctx = requests[-1]["context"] if requests else 0
    growth = sum(d for d in deltas if d > 0)
    wall = (last_ts - first_ts).total_seconds() / 60 if first_ts and last_ts else 0.0
    table = []
    for cls, data in sorted(classes.items(), key=lambda kv: -kv[1]["tokens"]):
        row = {
            "class": cls,
            "tokens": round(data["tokens"]),
            "pct": round(100 * data["tokens"] / growth, 1) if growth else 0.0,
            "count": data["count"],
            "sub": [
                {
                    "class": sub,
                    "tokens": round(sd["tokens"]),
                    "pct": round(100 * sd["tokens"] / growth, 1) if growth else 0.0,
                    "count": sd["count"],
                }
                for sub, sd in sorted(data["subs"].items(), key=lambda kv: -kv[1]["tokens"])
            ],
        }
        table.append(row)
    flag_rows = {
        k: {"tokens": round(v[0]), "pct": round(100 * v[0] / growth, 1) if growth else 0.0, "count": v[1]}
        for k, v in flags_tot.items()
    }
    return {
        "transcript": path,
        "method": "per-request token deltas (input + cache_read + cache_creation); "
        "a delta covering several items is split in proportion to item char length; "
        "thinking uses exact usage.output_tokens_details.thinking_tokens",
        "requests": len(requests),
        "tool_calls": tool_call_count,
        "birth_context": first_ctx,
        "final_context": last_ctx,
        "growth_tokens": round(growth),
        "negative_delta_tokens": round(negative),
        "wall_clock_minutes": round(wall, 1),
        "overhead_per_request_tokens": (
            round(statistics.median(no_result_growth), 1) if no_result_growth else None
        ),
        "overhead_requests": len(no_result_growth),
        "classes": table,
        "flags": flag_rows,
        "duplicate_notification_ids": sorted(k for k, v in seen_notif_ids.items() if v > 1),
    }


def user_text_item(text: str, seen_notif_ids: dict) -> Item:
    stripped = text.lstrip()
    if stripped.startswith("<task-notification>"):
        match = TASK_ID_RE.search(text)
        flags = []
        if match:
            task_id = match.group(1)
            seen_notif_ids[task_id] = seen_notif_ids.get(task_id, 0) + 1
            if seen_notif_ids[task_id] > 1:
                flags.append("duplicate_notification")
        return Item("task_notification", None, len(text), flags=flags)
    if stripped.startswith(CROSS_SESSION_PREFIX):
        return Item("cross_session_message", None, len(text))
    return Item("user_text", None, len(text))


def tally(classes: dict, item: Item, share: float) -> None:
    data = classes.setdefault(item.cls, {"tokens": 0.0, "count": 0, "subs": {}})
    data["tokens"] += share
    data["count"] += 1
    if item.sub:
        sd = data["subs"].setdefault(item.sub, {"tokens": 0.0, "count": 0})
        sd["tokens"] += share
        sd["count"] += 1


def render(report: dict) -> str:
    out = []
    out.append(f"transcript: {report['transcript']}")
    out.append(f"method: {report['method']}")
    out.append(
        f"requests={report['requests']} tool_calls={report['tool_calls']} "
        f"wall_clock={report['wall_clock_minutes']} min"
    )
    out.append(
        f"birth_context={report['birth_context']} final_context={report['final_context']} "
        f"growth={report['growth_tokens']} (negative deltas not counted: {report['negative_delta_tokens']})"
    )
    out.append(
        f"fixed per-request overhead (median growth of requests with no tool result): "
        f"{report['overhead_per_request_tokens']} tokens over {report['overhead_requests']} requests"
    )
    out.append("")
    out.append(f"{'class':<42}{'tokens':>10}{'% growth':>10}{'count':>8}")
    for row in report["classes"]:
        out.append(f"{row['class']:<42}{row['tokens']:>10}{row['pct']:>10}{row['count']:>8}")
        for sub in row["sub"][:12]:
            out.append(
                f"  {sub['class']:<40}{sub['tokens']:>10}{sub['pct']:>10}{sub['count']:>8}"
            )
    out.append("")
    out.append("flags (tokens are already inside the classes above)")
    for name, row in report["flags"].items():
        out.append(f"  {name:<24}{row['tokens']:>10}{row['pct']:>10}%{row['count']:>8}")
    if report["duplicate_notification_ids"]:
        out.append(
            "  duplicate task ids: " + ", ".join(report["duplicate_notification_ids"])
        )
    return "\n".join(out)


def main(argv) -> int:
    args = [a for a in argv[1:] if a != "--json"]
    as_json = "--json" in argv[1:]
    if len(args) != 1:
        sys.stderr.write("usage: seat_attrib.py <transcript.jsonl> [--json]\n")
        return 2
    try:
        report = analyse(args[0])
    except OSError as exc:
        sys.stderr.write(f"seat_attrib: {exc}\n")
        return 2
    if as_json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(render(report) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
