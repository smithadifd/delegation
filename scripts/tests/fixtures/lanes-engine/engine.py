"""Lanes-owned engine fixture for tests: representation mechanics, not admission.

The engine the tests pin and declare. It is a copy of the real engine with only
this docstring changed; a parity test on the real engine's side holds every
definition here equal to the one there.
"""
from contextlib import contextmanager
import io
import json
import os
import re
import stat
import subprocess
from datetime import datetime, timezone
from pathlib import Path


class DomainRefusal(ValueError):
    """The facade preserves these named domain errors across call()."""

    def __init__(self, token, detail):
        self.token = token
        self.detail = detail
        super().__init__(f"{token}: {detail}")


SURFACES = ("omp", "codex")
SELECTOR = re.compile(r"[a-z0-9][a-z0-9-]*/[A-Za-z0-9][A-Za-z0-9._:-]*")
PATTERNS = {
    "antigravity": "omp -p .*google-antigravity/",
    "gemini": "omp -p .*google-antigravity/",
    "codex": "codex exec",
    "grok": "grok -p",
    "xai": "omp -p .*--model xai-oauth/",
    "openai-codex": "omp -p .*--model openai-codex/",
}
POOLS = {"xai-oauth": "xai", "google-antigravity": "gemini", "openai-codex": "openai-codex"}
FAMILIES = (("claude-", "anthropic"), ("gpt-", "openai"), ("chatgpt-", "openai"),
            ("codex-", "openai"), ("grok-", "xai"), ("gemini-", "google"),
            ("glm-", "zhipu"), ("kimi-", "moonshot"), ("deepseek-", "deepseek"))
WRAPPER_ARGV0 = r"(?:codex|/(?:[^\s/]*/)*codex)"
# pool-gate's glob: a space on each side of "--", anything or nothing after
# "omp ", and wildcards that cross newlines.
WRAPPER_GLOB_FORM = re.compile(WRAPPER_ARGV0 + r" sandbox .* -- omp .*", re.DOTALL)
# Also a wrapper, though the glob refuses it: one line with no separate space
# before "--". It never matches across a newline.
WRAPPER_ONE_LINE_FORM = re.compile(WRAPPER_ARGV0 + r" sandbox .*-- omp .+")


def _surface(surface, *, catalog=False):
    if surface not in SURFACES:
        raise DomainRefusal("lane_engine_surface_unknown", f"unknown surface {surface!r}")
    if surface != "omp":
        token = "lane_engine_catalog_unsupported" if catalog else "lane_engine_surface_not_drivable"
        raise DomainRefusal(token, f"surface {surface!r} does not implement this operation")


def _selector(request):
    _surface(request["surface"])
    selector = request["selector"]
    if selector == "provider/model" or SELECTOR.fullmatch(selector) is None:
        return {"drivable": False, "provider": None, "model": None}
    provider, model = selector.split("/", 1)
    return {"drivable": True, "provider": provider, "model": model}


def _identity(model):
    provider = model.split("/", 1)[0] if "/" in model else None
    for part in model.rsplit("/", 1)[-1].lower().split("."):
        for prefix, family in FAMILIES:
            if part.startswith(prefix):
                return {"family": family, "provider": provider}
        if re.match(r"o[0-9]", part):
            return {"family": "openai", "provider": provider}
    return {"family": "unknown", "provider": provider}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f"not a JSON value: {value}")


def _decode(raw):
    try:
        document = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        if not isinstance(document, dict) or not isinstance(document.get("models"), list):
            raise ValueError("expected an object with a models list")
        models = []
        seen = set()
        for item in document["models"]:
            if not isinstance(item, dict):
                raise ValueError("catalog record must be an object")
            selector = item.get("selector")
            if (not isinstance(selector, str) or not selector or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in selector)
                    or selector in seen):
                raise ValueError("invalid or duplicate exact selector")
            seen.add(selector)
            models.append({"selector": selector, "context_window": item.get("contextWindow")})
        return {"models": models}
    except (ValueError, RecursionError) as exc:
        raise DomainRefusal("lane_engine_catalog_invalid", str(exc)) from exc


def _catalog():
    try:
        result = subprocess.run(["omp", "models", "--json"], capture_output=True,
                                text=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise DomainRefusal("lane_engine_catalog_unavailable", str(exc)) from exc
    return _decode(result.stdout)


# Runtime representation only. Window declarations, binding, deduplication and
# cutoffs belong to callers, so these operations retain all matching facts.
_POOL_HEADINGS = (
    ("google-antigravity-gemini", ("google antigravity",)),
    ("openai-codex", ("openai codex",)),
    ("xai-grok", ("xai oauth", "xai grok", "grok build", "supergrok")),
    ("claude", ("anthropic claude",)),
)
_SESSION_NAME = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-\d{3}Z_"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\.jsonl\Z")
_EXIT_FOOTER = re.compile(r"^Command exited with code (\d+)\s*$", re.MULTILINE)
_OR_SUCCESS = re.compile(r"[|][|]\s*(?:true\b|echo\b)", re.IGNORECASE)


def _sessions_root():
    return Path.home() / ".omp" / "agent" / "sessions"


def _sample(timeout):
    try:
        result = subprocess.run(["omp", "usage"], capture_output=True, text=True,
                                timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {"status": "unavailable"}
    if result.returncode != 0 or not result.stdout.strip():
        return {"status": "unavailable"}
    return {"status": "ok", "text": result.stdout,
            "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def _usage_decode(text):
    readings = []
    current_pool = None
    for line in text.splitlines():
        if "capacity:" in line.lower():
            continue
        if "% used" not in line.lower():
            normalized = re.sub(r"[^a-z0-9]+", " ", line.lower()).strip()
            heading = next((pool for pool, aliases in _POOL_HEADINGS
                            if any(alias in normalized for alias in aliases)), None)
            if heading is not None:
                current_pool = heading
            elif line.strip() and not line[0].isspace():
                current_pool = None
            continue
        if current_pool is None:
            continue
        pool = current_pool
        before_percent = line.lower().split("%", 1)[0]
        if pool == "google-antigravity-gemini":
            label = re.sub(r"[^a-z0-9]+", " ", before_percent).strip()
            if "claude gpt shared" in label:
                pool = "google-antigravity-shared"
            elif "gemini" not in label:
                continue
        if "monthly" in before_percent:
            window = "monthly"
        elif "fable" in before_percent and ("week" in before_percent or "7 day" in before_percent):
            window = "fable-weekly"
        elif re.search(r"\b5\s*(?:hours?|h)\b", before_percent):
            window = "5h"
        elif "weekly" in before_percent or re.search(r"\b7\s*(?:days?|d)\b", before_percent):
            window = "fable-weekly" if pool == "claude" and "fable" in before_percent else "7d"
        else:
            continue
        item = {"pool": pool, "window": window, "status": "unparseable"}
        used = re.search(r"(\d+(?:\.\d+)?)%\s*used", line, re.IGNORECASE)
        reset = re.search(r"resets\s+in\s+((?:\d+\s*[dhms]\s*)+)", line, re.IGNORECASE)
        parts = re.findall(r"(\d+)\s*([dhms])", reset.group(1), re.IGNORECASE) if reset else []
        if used is not None and parts:
            units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
            item.update(status="ok", used_percent=used.group(1),
                        reset_seconds=sum(int(amount) * units[unit.lower()] for amount, unit in parts))
        readings.append(item)
    return {"readings": readings}


@contextmanager
def _regular_file(path):
    # A path-type check alone races replacement by a FIFO or symlink.
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("not a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            yield handle
    finally:
        os.close(descriptor)


def _session_candidate(path):
    item = {"path": str(path), "is_symlink": path.is_symlink(),
            "is_file": path.is_file(), "status": "unavailable"}
    try:
        item["mtime"] = path.stat().st_mtime
        item["resolved_path"] = str(path.resolve(strict=True))
        with _regular_file(path) as raw, io.TextIOWrapper(raw, encoding="utf-8", errors="replace") as handle:
            for _ in range(8):
                line = handle.readline()
                if not line:
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("type") == "session":
                    for source, target in (("id", "session_id"), ("cwd", "cwd")):
                        if isinstance(event.get(source), str):
                            item[target] = event[source]
                    break
        item["status"] = "ok"
    except OSError:
        pass
    return item


def _sessions(request):
    root = _sessions_root()
    base = {"status": "unavailable", "sessions_root": str(root)}
    candidates = []
    try:
        # Path.glob suppresses directory I/O errors. Enumerate explicitly so
        # an inaccessible source cannot masquerade as an empty session set.
        with os.scandir(root) as directories:
            for directory in directories:
                if not directory.is_dir():
                    continue
                with os.scandir(directory.path) as files:
                    for file in files:
                        if _SESSION_NAME.fullmatch(file.name) is None:
                            continue
                        if "session_id" in request and not file.name.endswith("_" + request["session_id"] + ".jsonl"):
                            continue
                        candidates.append(_session_candidate(Path(file.path)))
    except OSError:
        return base
    return {**base, "status": "ok", "candidates": candidates}


def _events(path):
    with _regular_file(path) as raw, io.TextIOWrapper(raw, encoding="utf-8") as handle:
        for number, line in enumerate(handle):
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                yield number, event


def _turn_tokens(message):
    snapshot = message.get("contextSnapshot")
    if isinstance(snapshot, dict):
        value = snapshot.get("promptTokens")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
    usage = message.get("usage")
    if isinstance(usage, dict):
        parts = [usage[key] for key in ("input", "cacheRead")
                 if isinstance(usage.get(key), (int, float)) and not isinstance(usage[key], bool)]
        if parts:
            return int(sum(parts))
    return None


def _counters(path):
    turns = current = turn_peak = compaction_peak = 0
    try:
        for _, event in _events(path):
            if event.get("type") == "compaction":
                before = event.get("tokensBefore")
                if isinstance(before, (int, float)) and not isinstance(before, bool):
                    compaction_peak = max(compaction_peak, int(before))
                continue
            message = event.get("message")
            if event.get("type") != "message" or not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            turns += 1
            tokens = _turn_tokens(message)
            if tokens is not None:
                current = tokens
                turn_peak = max(turn_peak, tokens)
    except (OSError, UnicodeError):
        return {"status": "unavailable"}
    return {"status": "ok", "turns": turns, "current_tokens": current,
            "turn_peak_tokens": turn_peak, "compaction_peak_tokens": compaction_peak}


def _error_time(event, message):
    stamp = event.get("timestamp")
    if isinstance(stamp, str) and stamp:
        return stamp
    stamp = message.get("timestamp")
    if isinstance(stamp, str) and stamp:
        return stamp
    if isinstance(stamp, (int, float)):
        seconds = stamp / 1000.0 if stamp > 10_000_000_000 else float(stamp)
        return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return ""


def _failed_results(events):
    commands = {}
    for _, event in events:
        message = event.get("message")
        if event.get("type") != "message" or not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        for block in message.get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "toolCall":
                continue
            args = block.get("arguments") or {}
            command = args.get("command") if isinstance(args, dict) else None
            if block.get("id") and isinstance(command, str):
                commands[str(block["id"])] = command
    failed = []
    for _, event in events:
        message = event.get("message")
        if event.get("type") != "message" or not isinstance(message, dict) or message.get("role") != "toolResult":
            continue
        if message.get("toolName") and message["toolName"] != "bash":
            continue
        content = message.get("content")
        text = content if isinstance(content, str) else "\n".join(
            block if isinstance(block, str) else block["text"]
            for block in content or [] if isinstance(block, str)
            or isinstance(block, dict) and isinstance(block.get("text"), str))
        matches = list(_EXIT_FOOTER.finditer(text))
        if not matches:
            continue
        footer = int(matches[-1].group(1))
        details = message.get("details")
        details = details if isinstance(details, dict) else {}
        command = commands.get(str(message.get("toolCallId") or ""), "")
        if details.get("exitCode") == 0 or footer == 0:
            continue
        if message.get("isError") is False and details.get("exitCode") is None and _OR_SUCCESS.search(command):
            continue
        try:
            code = int(details.get("exitCode", footer))
        except (TypeError, ValueError):
            code = footer
        if code:
            failed.append({"time": _error_time(event, message), "exit_code": code,
                           "command_head": " ".join(command.split())[:80]})
    return failed


def _model_id(record):
    model = record.get("model")
    provider = record.get("provider") or record.get("providerId") or record.get("providerID")
    if isinstance(model, dict):
        provider = model.get("provider") or model.get("providerId") or model.get("providerID") or provider
        model = model.get("id") or model.get("model") or model.get("modelId") or model.get("modelID")
    if not isinstance(model, str) or not model.strip():
        model = record.get("modelId") or record.get("modelID")
    if not isinstance(model, str) or not model.strip():
        return None
    model = model.strip()
    return model if "/" in model or not isinstance(provider, str) or not provider.strip() else provider.strip() + "/" + model


def _message_time(event, message):
    stamp = event.get("timestamp")
    if stamp is None:
        stamp = message.get("timestamp")
    if isinstance(stamp, str):
        return stamp
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        seconds = stamp / 1000.0 if stamp > 10_000_000_000 else stamp
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        except (OSError, OverflowError, ValueError):
            pass
    return None


def _messages(events, path):
    messages = []
    current_model = None
    for number, event in events:
        if event.get("type") == "model_change":
            model = _model_id(event)
            if model is not None:
                current_model = model
            continue
        message = event.get("message")
        if not isinstance(message, dict) or event.get("type") not in ("assistant", "message"):
            continue
        if event["type"] == "message" and message.get("role") != "assistant" or event.get("isSidechain") is True:
            continue
        stamp = _message_time(event, message)
        # Match mix_report's accepted timestamp substring, not a new date grammar.
        match = re.search(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)", stamp or "")
        if match is None:
            continue
        try:
            datetime.fromisoformat(match.group().replace("Z", "+00:00"))
        except ValueError:
            continue
        msg_id = message.get("id")
        key = f"message:{msg_id}" if msg_id else f"{path}:{event.get('id') or f'line:{number}'}"
        sent = []
        for block in message.get("content") or []:
            if not isinstance(block, dict) or block.get("name") != "SendMessage" or block.get("type") not in ("tool_use", "toolCall"):
                continue
            args = block.get("arguments")
            if isinstance(args, dict) and isinstance(args.get("message"), str):
                sent.append(args["message"])
        item = {"id": key, "time": stamp, "model": current_model or _model_id(message) or "", "sent_texts": sent}
        usage = message.get("usage")
        if isinstance(usage, dict):
            for target, source in (("input", "input"), ("cache_read", "cacheRead"),
                                   ("cache_write", "cacheWrite"), ("output", "output")):
                value = usage.get(source)
                if isinstance(value, int) and value >= 0:
                    item[target] = int(value)
        messages.append(item)
    return messages


def _records(path):
    base = {"status": "unavailable", "sessions_root": str(_sessions_root())}
    try:
        with _regular_file(path) as handle:
            raw = handle.read()
    except (OSError, UnicodeError):
        return base
    try:
        text = raw.decode("utf-8")
        utf8_clean = True
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
        utf8_clean = False
    events = []
    # Universal newlines match the session readers, not Unicode splitlines.
    for number, line in enumerate(io.StringIO(text, newline=None)):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append((number, event))
    return {**base, "status": "ok", "utf8_clean": utf8_clean,
            "failed_results": _failed_results(events), "messages": _messages(events, path)}


# Launch defaults are engine-owned; explicit fields remain independent.
QUEUED_BUILD_MODEL = "xai-oauth/grok-4.7"
# Adjacent string literals: the parser joins them, so the module's AST stays
# identical to the shipped adapter engine this copy is held to.
QUEUED_BUILD_HOOK = "~" "/.claude/hooks/destructive-command-guard.omp-hook.mjs"


def _launch(request):
    form = request["form"]
    thinking = request["thinking"]
    model = request["model"]
    hook = request["hook_path"]
    if form in ("queued-build", "delta-check") and model is None:
        model = QUEUED_BUILD_MODEL
    if form in ("queued-build", "delta-check", "lane-review", "lane-blind") and hook is None:
        hook = os.path.expanduser(QUEUED_BUILD_HOOK)
    if form == "delta-check" and thinking is None:
        thinking = "medium" if "grok" in model.lower() else "high"
    wrapped = form in ("lane-build", "lane-review", "lane-blind", "queued-build")
    wrapper, label, pool, cap = [], None, None, None
    config = None
    if wrapped:
        filesystem = "{ " + ", ".join(json.dumps(path) + '="' + mode + '"' for path, mode in request["roots"]) + " }"
        wrapper = ["codex", "sandbox", "-C", request["wrapper_cwd"], "--permission-profile", "lane",
                   "-c", 'permissions.lane.extends=":workspace"', "-c", "permissions.lane.filesystem=" + filesystem,
                   "-c", "permissions.lane.network={ enabled=true }", "--"]
        config = ("bash:\n  autoBackground:\n    enabled: false\n    thresholdMs: "
                  + str(request["background_threshold_ms"]) + "\nasync:\n  enabled: false\n")
    if form == "native-build":
        if re.fullmatch(r"openai-codex/[A-Za-z0-9][A-Za-z0-9._:-]*", model) is None:
            raise DomainRefusal("lane_engine_request_invalid", "native-build requires an openai-codex model pin")
        agent = ["codex", "exec", "-C", request["cwd"], "-s", "workspace-write",
                 "--add-dir", request["roots"][0][0], "--json", "--output-schema", request["output_schema"],
                 "-o", request["result_path"], "--strict-config", "-m", model.split("/", 1)[1],
                 "-c", "model_reasoning_effort=" + thinking, "-c", "sandbox_workspace_write.network_access=false"]
    elif form == "delta-check":
        agent = ["omp", "-p", "--model", model, "--hook", hook, "--thinking=" + thinking,
                 "--no-tools", "--no-session", "--mode", "json"]
        label = "kind=review(omp -p --no-tools --mode json)"
        pool, cap = "xai", os.environ.get("XAI_CAP") or "6"
    elif wrapped:
        agent = ["omp", "-p", "--model", model, "--thinking", thinking, "--no-session"]
        if form == "queued-build":
            agent += ["--cwd", request["cwd"], "--mode", "json", "--config", request["config_path"],
                      "--hook", hook, "--tools=bash,edit,glob,grep,read,write"]
            provider = model.split("/", 1)[0]
            pool = POOLS.get(provider)
            if pool is None:
                raise DomainRefusal("lane_engine_pool_unknown", "no declared pool for queued-build")
            cap = (os.environ.get("XAI_CAP") or "6") if pool == "xai" else "4"
            label = "kind=build(omp -p --thinking " + thinking + " --mode json)"
        else:
            agent += ["--mode", "json", "--cwd", request["cwd"], "--config", request["config_path"]]
            if form in ("lane-review", "lane-blind"):
                agent += ["--no-rules"]
            agent += ["--no-tools" if form == "lane-blind" else "--tools=bash,edit,glob,grep,read,write"]
            if form in ("lane-review", "lane-blind"):
                agent += ["--hook", hook]
            label = "kind=" + form[5:] + "(omp -p --thinking " + thinking + ")"
    else:
        raise DomainRefusal("lane_engine_request_invalid", "unknown launch form")
    return {"wrapper": wrapper, "agent": agent, "config_text": config, "hook_path": hook, "model": model,
            "requires": ["codex"] if wrapper else [], "thinking": thinking, "pool": pool, "pool_cap": cap,
            "label": label, "harness": "omp" if form == "queued-build" else None,
            "retry_match": "is not supported when using Codex with a ChatGPT account" if form == "native-build" else None}


def call(entry, operation, request):
    """Return only representation facts; the lanes facade validates and applies policy."""
    if entry == "A" and operation == "launch":
        return _launch(request)
    if entry == "X" and operation == "roots":
        return {"roots": [os.path.expanduser("~" "/.omp")]}
    if entry == "U":
        if operation == "sample":
            return _sample(request["timeout"])
        if operation == "decode":
            return _usage_decode(request["text"])
        if operation == "sessions_root":
            return {"sessions_root": str(_sessions_root())}
        if operation == "sessions":
            return _sessions(request)
        if operation == "counters":
            return _counters(Path(request["path"]))
        if operation == "records":
            return _records(Path(request["path"]))
    if entry == "M":
        if operation == "surfaces":
            return {"surfaces": list(SURFACES), "driving_surface": "omp"}
        if operation == "selector":
            return _selector(request)
        if operation == "identity":
            return _identity(request["model"])
        if operation in ("catalog", "catalog_decode"):
            _surface(request["surface"], catalog=True)
            return _catalog() if operation == "catalog" else _decode(request["raw"])
    if entry == "Q":
        if operation == "target":
            facts = _selector(request)
            pool = POOLS.get(facts["provider"])
            if pool is None:
                raise DomainRefusal("lane_engine_pool_unknown", "no declared pool for this selector")
            return {"pool": pool}
        if operation == "pattern":
            pool = request["pool"]
            if pool not in PATTERNS:
                raise DomainRefusal("lane_engine_pool_unknown", f"unknown pool {pool!r}")
            return {"pool": pool, "pattern": PATTERNS[pool]}
        if operation == "wrapper":
            command = request["command"]
            # This is a process command line, not shell text or shell tokenization.
            forms = (WRAPPER_GLOB_FORM, WRAPPER_ONE_LINE_FORM)
            return {"is_wrapper": any(form.fullmatch(command) for form in forms)}
    raise DomainRefusal("lane_engine_request_invalid", "unowned entry or operation")
