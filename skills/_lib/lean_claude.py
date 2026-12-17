"""lean_claude.py — the argv for a tool-free headless `claude -p` call (EOR54).

WHY THIS EXISTS
---------------
A default headless `claude -p` loads the caller's settings, every MCP server,
the full tool set, the default system prompt and a session transcript. For a
call that only classifies or judges text none of that is used, and it is not
free: measured on 2026-10-23 with Haiku 5.5, a default call cost ~35k input
tokens and the same call with the six flags below cost ~630.

    claude -p --model <id> --setting-sources "" --strict-mcp-config
        --tools "" --system-prompt <prompt> --no-session-persistence
        --output-format json

`--bare` is never emitted: it forces an API key and drops the subscription
login the callers run under.

WHO MAY USE IT
--------------
Only a caller that needs no tools, no repo context, no settings, no MCP and no
session. Builder and review lanes, and anything a live launchd job runs, keep
their own argv (EOR54's inventory says which callers those are).

HOW TO CALL IT
--------------
Send the user prompt on stdin, never as a trailing argument: the CLI parses
`--tools` as variadic, and a positional placed after it can be swallowed as a
tool name. Parse the reply with `lean_result`; with `--output-format json` the
reply text is the `result` field of one JSON object.

It lives in `skills/_lib/` because that is where code shared across skills,
integrations and jobs already lives (`model_registry.py`, `pool_config.py`),
and every caller in the inventory can already reach it by path.
"""

from __future__ import annotations

import json
from typing import Optional

class LeanReplyError(ValueError):
    """The CLI's JSON reply was not a usable result (error, missing, unparseable)."""


def lean_argv(model: str, system_prompt: str, *, effort: Optional[str] = None) -> list[str]:
    """The lean `claude -p` argv. `effort` is the one caller-specific extra:
    when given it adds `--effort <effort>` right after the model."""
    for name, value in (("model", model), ("system_prompt", system_prompt)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
    if model.startswith("-"):
        raise ValueError(f"model {model!r} looks like a flag")
    argv = ["claude", "-p", "--model", model]
    if effort is not None:
        if not isinstance(effort, str) or not effort.strip() or effort.startswith("-"):
            raise ValueError(f"effort {effort!r} is not a level")
        argv += ["--effort", effort]
    argv += ["--setting-sources", "", "--strict-mcp-config", "--tools", "",
             "--system-prompt", system_prompt,
             "--no-session-persistence", "--output-format", "json"]
    return argv


def lean_result(stdout: str) -> str:
    """The reply text from a `--output-format json` reply.

    Raises `LeanReplyError` when stdout is not one JSON object, when it carries
    `is_error: true`, or when `result` is missing or not a string. Callers map
    that to their own failure path.
    """
    try:
        reply = json.loads(stdout)
    except (TypeError, ValueError) as exc:
        raise LeanReplyError(f"reply is not JSON: {exc}") from exc
    if not isinstance(reply, dict):
        raise LeanReplyError("reply is not a JSON object")
    if reply.get("is_error"):
        # Keep `result` too: a CLI error can arrive as `subtype: "success"`,
        # and then only the `result` text says what went wrong.
        detail = repr(reply.get("subtype"))
        text = reply.get("result")
        if isinstance(text, str) and text.strip():
            detail += f": {text}"
        raise LeanReplyError(f"reply is an error: {detail}")
    result = reply.get("result")
    if not isinstance(result, str):
        raise LeanReplyError("reply has no string `result`")
    return result
