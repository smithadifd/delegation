#!/usr/bin/env python3
"""Verified identity operations and literal, sparse instance input loading.

The shell guards (`scripts/model-selection.sh`, `scripts/model-identity.sh`)
and `scripts/pool-gate.sh` call this module. Its `guard` subcommand answers
every policy question through the declared engine: the retired and forbidden
rules are read only as the verified blob of the declared adapter's policy
dependency, never from a path named here.
"""
from __future__ import annotations

import argparse
import builtins
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from functools import cache
import fnmatch
import hashlib
import importlib.util
import math
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys

POLICY_SHA256 = "04c64694c563cea8169a27a3588a34aebc17243f76329570e11de400bc2e3ab5"
OPERATIONS = {
    "A": ["launch"],
    "M": ["surfaces", "selector", "identity", "catalog", "catalog_decode"],
    "Q": ["target", "pattern", "wrapper"],
    "X": ["roots"],
    "U": ["sample", "decode", "sessions_root", "sessions", "counters", "records"],
}
# Wire schemas are independent of field classes: unexpected wire keys refuse first.
SCHEMAS = {
    ("A", "launch"): (("form", "model", "thinking", "cwd", "wrapper_cwd", "roots",
                       "config_path", "background_threshold_ms", "hook_path", "output_schema", "result_path"),
                      ("wrapper", "agent", "config_text", "hook_path", "model", "requires", "thinking",
                       "pool", "pool_cap", "label", "harness", "retry_match")),
    ("M", "surfaces"): ((), ("surfaces", "driving_surface")),
    ("M", "selector"): (("surface", "selector"), ("drivable", "provider", "model")),
    ("M", "identity"): (("model",), ("family", "provider")),
    ("M", "catalog"): (("surface",), ("models",)),
    ("M", "catalog_decode"): (("surface", "raw"), ("models",)),
    ("Q", "target"): (("surface", "selector"), ("pool",)),
    ("Q", "pattern"): (("pool",), ("pool", "pattern")),
    ("Q", "wrapper"): (("command",), ("is_wrapper",)),
    ("X", "roots"): ((), ("roots",)),
    ("U", "sample"): (("timeout",), ("status", "text", "checked_at")),
    ("U", "decode"): (("text",), ("readings",)),
    ("U", "sessions_root"): ((), ("sessions_root",)),
    ("U", "sessions"): (("session_id",), ("status", "sessions_root", "candidates")),
    ("U", "counters"): (("path",), ("status", "turns", "current_tokens", "turn_peak_tokens", "compaction_peak_tokens")),
    ("U", "records"): (("path",), ("status", "sessions_root", "utf8_clean", "failed_results", "messages")),
}
FIELD_CLASSES = {
    ("A", "launch"): (
        {"form": "value", "model": "identity", "thinking": "text", "cwd": "text",
         "wrapper_cwd": "text", "roots": "container", "config_path": "text",
         "background_threshold_ms": "value", "hook_path": "text", "output_schema": "text", "result_path": "text"},
        {"wrapper": "container", "agent": "container", "config_text": "text", "hook_path": "text",
         "model": "identity", "requires": "container", "thinking": "text", "pool": "text", "pool_cap": "text",
         "label": "text", "harness": "text", "retry_match": "text"}),
    ("M", "surfaces"): ({}, {"surfaces": "identity", "driving_surface": "identity"}),
    ("M", "selector"): ({"surface": "identity", "selector": "identity"}, {"drivable": "value", "provider": "identity", "model": "identity"}),
    ("M", "identity"): ({"model": "identity"}, {"family": "identity", "provider": "identity"}),
    ("M", "catalog"): ({"surface": "identity"}, {"models": "container", "models[].selector": "identity", "models[].context_window": "value"}),
    ("M", "catalog_decode"): ({"surface": "identity", "raw": "text"}, {"models": "container", "models[].selector": "identity", "models[].context_window": "value"}),
    ("Q", "target"): ({"surface": "identity", "selector": "identity"}, {"pool": "identity"}),
    ("Q", "pattern"): ({"pool": "identity"}, {"pool": "identity", "pattern": "text"}),
    ("Q", "wrapper"): ({"command": "text"}, {"is_wrapper": "value"}),
    ("X", "roots"): ({}, {"roots": "container", "roots[]": "text"}),
    ("U", "sample"): ({"timeout": "value"}, {"status": "value", "text": "text", "checked_at": "text"}),
    ("U", "decode"): ({"text": "text"}, {"readings": "container", "readings[].pool": "text", "readings[].window": "text", "readings[].status": "value", "readings[].used_percent": "text", "readings[].reset_seconds": "value"}),
    ("U", "sessions_root"): ({}, {"sessions_root": "text"}),
    ("U", "sessions"): ({"session_id": "text"}, {"status": "value", "sessions_root": "text", "candidates": "container", "candidates[].path": "text", "candidates[].status": "value", "candidates[].is_symlink": "value", "candidates[].is_file": "value", "candidates[].mtime": "value", "candidates[].resolved_path": "text", "candidates[].session_id": "text", "candidates[].cwd": "text"}),
    ("U", "counters"): ({"path": "text"}, {"status": "value", "turns": "value", "current_tokens": "value", "turn_peak_tokens": "value", "compaction_peak_tokens": "value"}),
    ("U", "records"): ({"path": "text"}, {"status": "value", "sessions_root": "text", "utf8_clean": "value", "failed_results": "container", "failed_results[].time": "text", "failed_results[].exit_code": "value", "failed_results[].command_head": "text", "messages": "container", "messages[].id": "text", "messages[].time": "text", "messages[].model": "text", "messages[].input": "value", "messages[].cache_read": "value", "messages[].cache_write": "value", "messages[].output": "value", "messages[].sent_texts": "container", "messages[].sent_texts[]": "text"}),
}
USAGE_RECORD_FIELDS = {
    "readings": ("pool", "window", "status", "used_percent", "reset_seconds"),
    "candidates": ("path", "status", "is_symlink", "is_file", "mtime", "resolved_path", "session_id", "cwd"),
    "failed_results": ("time", "exit_code", "command_head"),
    "messages": ("id", "time", "model", "input", "cache_read", "cache_write", "output", "sent_texts", "sent_texts[]"),
}
DOMAIN_TOKENS = frozenset({"lane_engine_surface_unknown", "lane_engine_surface_not_drivable",
    "lane_engine_catalog_unavailable", "lane_engine_catalog_unsupported", "lane_engine_catalog_invalid",
    "lane_engine_pool_unknown", "lane_engine_request_invalid"})
_MODULE_IDS = itertools.count()
_DISCOVER = object()


class Refusal(ValueError):
    """Socket-compatible named failure, with no success value."""

    def __init__(self, token, detail):
        self.token, self.detail = token, detail
        super().__init__(f"{token}: {detail}")


def _load(path):
    # Dataclasses require a registered module. Never shadow another consumer's names.
    name = f"_lane_identity_{path.stem}_{next(_MODULE_IDS)}"
    while name in sys.modules:
        name = f"_lane_identity_{path.stem}_{next(_MODULE_IDS)}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Refusal("lane_engine_contract_invalid", f"cannot load library {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@cache
def _socket():
    return _load(Path(__file__).with_name("lane_engine.py"))


@cache
def _registry():
    return _load(Path(__file__).resolve().parents[1] / "skills/_lib/model_registry.py")


@cache
def _overrides():
    return _load(Path(__file__).resolve().parents[1] / "skills/_lib/overrides.py")


def _unique_object(pairs):
    document = {}
    for key, value in pairs:
        if key in document:
            raise ValueError(f"duplicate key {key!r}")
        document[key] = value
    return document


def _invalid_constant(value):
    raise ValueError(f"not a JSON value: {value}")


def _json_object(data, token):
    try:
        document = json.loads(data, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        if not isinstance(document, dict):
            raise ValueError("expected exactly one JSON object")
        return document
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise Refusal(token, str(exc)) from exc


def _token(value):
    if not isinstance(value, str) or not value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)


def valid_edit_root(value, *, home_relative=False):
    """Literal path grammar shared by machine data and the roots wire contract."""
    if not isinstance(value, str):
        return False
    prefix = r"(?:~/|/)" if home_relative else "/"
    return (re.fullmatch(prefix + r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*", value) is not None
            and all(part not in {".", ".."} for part in value.split("/")))


def _text(value):
    if not isinstance(value, str) or "\0" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def _finite_number(value):
    return type(value) in (int, float) and (type(value) is int or math.isfinite(value))


def _wire_object(value, required, optional=None):
    """Exact nested keys, including variant/optional fields, before value checks."""
    optional = optional or {}
    return (isinstance(value, dict) and required.keys() <= value.keys()
            and value.keys() <= required.keys() | optional.keys()
            and all((required.get(key) or optional[key])(item) for key, item in value.items()))


def _wire_list(predicate):
    return lambda value: isinstance(value, list) and all(predicate(item) for item in value)


def _usage_grammar(operation, document, side):
    integer = lambda value: type(value) is int
    count = lambda value: type(value) is int and value >= 0
    path = lambda value: _text(value) and os.path.isabs(value)
    if side == 0:
        if operation == "sessions":
            return _wire_object(document, {}, {"session_id": _text})
        fields = {
            "sample": {"timeout": lambda value: _finite_number(value) and value > 0},
            "decode": {"text": _text}, "sessions_root": {},
            "counters": {"path": path}, "records": {"path": path},
        }
        return _wire_object(document, fields[operation])
    if operation == "sessions_root":
        return _wire_object(document, {"sessions_root": path})
    if operation == "decode":
        def reading(item):
            if not isinstance(item, dict):
                return False
            required = {"pool": _token, "window": _token,
                        "status": lambda value: value in ("ok", "unparseable")}
            if item.get("status") == "ok":
                required.update(used_percent=lambda value: _text(value) and re.fullmatch(r"\d+(?:\.\d+)?", value) is not None,
                                reset_seconds=count)
            return _wire_object(item, required)
        return _wire_object(document, {"readings": _wire_list(reading)})
    if not isinstance(document, dict) or document.get("status") not in ("ok", "unavailable"):
        return False
    required = {"status": lambda value: value in ("ok", "unavailable")}
    if operation in ("sessions", "records"):
        required["sessions_root"] = path
    if document["status"] == "unavailable":
        return _wire_object(document, required)
    if operation == "sample":
        required.update(text=lambda value: _text(value) and bool(value.strip()),
                        checked_at=lambda value: _text(value) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value) is not None)
    elif operation == "counters":
        # Current context can be negative in source data; the source peaks
        # retain their zero floor. Do not silently change its arithmetic.
        required.update(turns=count, current_tokens=integer,
                        turn_peak_tokens=count, compaction_peak_tokens=count)
    elif operation == "sessions":
        def candidate(item):
            return _wire_object(item, {
                "path": path, "status": lambda value: value in ("ok", "unavailable"),
                "is_symlink": lambda value: type(value) is bool,
                "is_file": lambda value: type(value) is bool,
            }, {"mtime": _finite_number, "resolved_path": path,
                "session_id": _text, "cwd": _text})
        required["candidates"] = _wire_list(candidate)
    elif operation == "records":
        required["utf8_clean"] = lambda value: type(value) is bool
        required["failed_results"] = _wire_list(lambda item: _wire_object(item, {
            "time": _text, "exit_code": lambda value: integer(value) and value != 0,
            "command_head": lambda value: _text(value) and len(value) <= 80}))
        required["messages"] = _wire_list(lambda item: _wire_object(item, {
            "id": lambda value: _text(value) and bool(value), "time": _text,
            "model": _text, "sent_texts": _wire_list(_text),
        }, {name: count for name in ("input", "cache_read", "cache_write", "output")}))
    return _wire_object(document, required)


LAUNCH_FORMS = frozenset({"lane-build", "lane-review", "lane-blind", "queued-build", "delta-check", "native-build"})
LAUNCH_WRAPPED = frozenset({"lane-build", "lane-review", "lane-blind", "queued-build"})
LAUNCH_HOOKED = frozenset({"lane-review", "lane-blind", "queued-build", "delta-check"})


def _launch_grammar(document, side):
    if side == 1:
        return all(isinstance(document[name], list) and all(_text(v) for v in document[name])
                   for name in ("wrapper", "agent", "requires")) and all(
            value is None or _text(value) for name, value in document.items()
            if name not in {"wrapper", "agent", "requires"})
    form = document["form"]
    if not isinstance(form, str) or form not in LAUNCH_FORMS:
        return False
    # Only these forms may ask the engine to name omitted launch fields.
    asks_model = form in {"queued-build", "delta-check"}
    if not (_token(document["model"]) or asks_model and document["model"] is None):
        return False
    if not (_token(document["thinking"]) or form == "delta-check" and document["thinking"] is None):
        return False
    path = lambda value: _text(value) and value.startswith("/")
    if not path(document["cwd"]):
        return False
    roots = document["roots"]
    if not isinstance(roots, list) or any(
        not isinstance(root, list) or len(root) != 2 or not path(root[0])
        or root[1] not in ("read", "write") for root in roots
    ):
        return False
    if form in LAUNCH_WRAPPED:
        if (not path(document["wrapper_cwd"]) or not path(document["config_path"])
                or type(document["background_threshold_ms"]) is not int
                or document["background_threshold_ms"] <= 0):
            return False
    elif any(document[name] is not None for name in ("wrapper_cwd", "config_path", "background_threshold_ms")):
        return False
    if form in LAUNCH_HOOKED:
        if not (path(document["hook_path"]) or document["hook_path"] is None):
            return False
    elif document["hook_path"] is not None:
        return False
    if form == "native-build":
        if (not path(document["output_schema"]) or not path(document["result_path"])
                or len(roots) != 1 or roots[0][1] != "write"
                or re.fullmatch(r"openai-codex/[A-Za-z0-9][A-Za-z0-9._:-]*", document["model"]) is None):
            return False
    elif document["output_schema"] is not None or document["result_path"] is not None:
        return False
    return form != "delta-check" or not roots


def _launch_options(argv, prefix, pairs, flags):
    """Compare option/value units, never unordered individual tokens."""
    if argv[:2] != prefix:
        return False
    expected = Counter((name, value) for name, values in pairs.items() for value in values)
    expected.update((flag,) for flag in flags)
    actual = Counter()
    index = 2
    while index < len(argv):
        option = argv[index]
        if option in pairs:
            if index + 1 == len(argv):
                return False
            actual[(option, argv[index + 1])] += 1
            index += 2
        elif option in flags:
            actual[(option,)] += 1
            index += 1
        else:
            return False
    return actual == expected


def _launch_response(request, response):
    """Independent confinement grammar; the adapter cannot choose its own guard."""
    form = request["form"]
    thinking = request["thinking"]
    # Each explicit caller value binds independently of other omitted fields.
    model, hook = request["model"], request["hook_path"]
    if model is None:
        model = response["model"]
        if not model:
            raise Refusal("lane_engine_default_model_missing",
                          "the request names no model and the launch answer has no default")
        if not _token(model):
            raise Refusal("lane_engine_response_invalid", "the default model must be a receipt token")
    if hook is None and form in LAUNCH_HOOKED:
        hook = response["hook_path"]
        if not hook:
            raise Refusal("lane_engine_default_hook_missing",
                          "the request names no guard hook and the launch answer has no default")
        if not hook.startswith("/"):
            raise Refusal("lane_engine_response_invalid", "the default guard hook must be an absolute path")
    if thinking is None:
        thinking = response["thinking"]
        if not thinking:
            raise Refusal("lane_engine_default_thinking_missing",
                          "the request names no thinking and the launch answer has no default")
        if not _token(thinking):
            raise Refusal("lane_engine_response_invalid", "the default thinking must be a receipt token")
    pairs, flags = {}, []
    if form == "native-build":
        prefix = ["codex", "exec"]
        pairs = {"-C": [request["cwd"]], "-s": ["workspace-write"],
                 "--add-dir": [request["roots"][0][0]], "--output-schema": [request["output_schema"]],
                 "-o": [request["result_path"]], "-m": [model.split("/", 1)[1]],
                 "-c": ["model_reasoning_effort=" + thinking, "sandbox_workspace_write.network_access=false"]}
        flags = ["--json", "--strict-config"]
    else:
        prefix = ["omp", "-p"]
        pairs = {"--model": [model], "--mode": ["json"]}
        flags = ["--no-session"]
        if form == "delta-check":
            flags += ["--thinking=" + thinking, "--no-tools"]
        else:
            pairs.update({"--thinking": [thinking], "--cwd": [request["cwd"]], "--config": [request["config_path"]]})
            flags += ["--no-tools" if form == "lane-blind" else "--tools=bash,edit,glob,grep,read,write"]
            if form in {"lane-review", "lane-blind"}:
                flags += ["--no-rules"]
        if form in LAUNCH_HOOKED:
            pairs["--hook"] = [hook]
    valid = _launch_options(response["agent"], prefix, pairs, flags)
    wrapper = response["wrapper"]
    if form in LAUNCH_WRAPPED:
        filesystem = "{ " + ", ".join(json.dumps(path) + '="' + mode + '"' for path, mode in request["roots"]) + " }"
        valid = valid and bool(wrapper) and wrapper[-1] == "--" and _launch_options(
            wrapper[:-1], ["codex", "sandbox"],
            {"-C": [request["wrapper_cwd"]], "--permission-profile": ["lane"],
             "-c": ['permissions.lane.extends=":workspace"', "permissions.lane.filesystem=" + filesystem,
                    "permissions.lane.network={ enabled=true }"]}, [])
        config = ("bash:\n  autoBackground:\n    enabled: false\n    thresholdMs: "
                  + str(request["background_threshold_ms"]) + "\nasync:\n  enabled: false\n")
    else:
        valid = valid and wrapper == []
        config = None
    label = None
    if form.startswith("lane-"):
        label = "kind=" + form[5:] + "(omp -p --thinking " + thinking + ")"
    elif form == "queued-build":
        label = "kind=build(omp -p --thinking " + thinking + " --mode json)"
    elif form == "delta-check":
        label = "kind=review(omp -p --no-tools --mode json)"
    valid = (valid and response["hook_path"] == hook
             and response["model"] == model
             and response["config_text"] == config
             and response["thinking"] == thinking
             and response["harness"] == ("omp" if form == "queued-build" else None)
             and response["requires"] == (["codex"] if wrapper else [])
             and response["label"] == label)
    if form in {"queued-build", "delta-check"}:
        valid = valid and _token(response["pool"]) and _text(response["pool_cap"])
    else:
        valid = valid and response["pool"] is None and response["pool_cap"] is None
    if form == "native-build":
        valid = valid and _text(response["retry_match"]) and bool(response["retry_match"])
    else:
        valid = valid and response["retry_match"] is None
    if not valid:
        raise Refusal("lane_engine_response_invalid", "launch response violates the caller-bound form grammar")


def _validate(entry, operation, document, side):
    key = (entry, operation)
    token = "lane_engine_request_invalid" if side == 0 else "lane_engine_response_invalid"
    schema = SCHEMAS.get(key)
    if entry == "U" and key in SCHEMAS:
        if not _usage_grammar(operation, document, side):
            raise Refusal(token, "usage operation requires its exact typed object grammar")
        classes = FIELD_CLASSES.get(key, ({}, {}))[side]
        # Nested paths are declared alongside top-level fields. Unknown wire
        # keys have already refused, before this contract metadata check.
        expected = set(schema[side])
        if side == 1:
            for field in schema[side]:
                expected.update(f"{field}[].{name}" for name in USAGE_RECORD_FIELDS.get(field, ()))
        if (set(classes) != expected
                or any(kind not in {"identity", "text", "value", "container"} for kind in classes.values())):
            raise Refusal("lane_engine_contract_invalid", "schema field lacks exactly one field class")
        if side == 1:
            try:
                json.dumps(document, allow_nan=False).encode("utf-8")
            except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
                raise Refusal(token, "response must contain finite JSON values") from exc
        return
    if schema is None or not isinstance(document, dict) or set(document) != set(schema[side]):
        raise Refusal(token, "operation requires its exact object keys")
    if key == ("A", "launch"):
        if not _launch_grammar(document, side):
            raise Refusal(token, "launch requires the exact typed form grammar")
        classes = FIELD_CLASSES.get(key, ({}, {}))[side]
        if set(classes) != set(schema[side]) or any(
                kind not in {"identity", "text", "value", "container"} for kind in classes.values()):
            raise Refusal("lane_engine_contract_invalid", "schema field lacks exactly one field class")
        return
    nested = side == 1 and operation in ("catalog", "catalog_decode")
    if nested:
        if not isinstance(document["models"], list) or any(
            not isinstance(item, dict) or set(item) != {"selector", "context_window"}
            for item in document["models"]
        ):
            raise Refusal(token, "models must contain exact selector/context_window objects")
    expected = set(schema[side])
    if nested:
        expected.update(("models[].selector", "models[].context_window"))
    if key == ("X", "roots") and side == 1:
        expected.add("roots[]")
    classes = FIELD_CLASSES.get(key, ({}, {}))[side]
    if set(classes) != expected or any(value not in {"identity", "text", "value", "container"} for value in classes.values()):
        raise Refusal("lane_engine_contract_invalid", "schema field lacks exactly one field class")
    for name, value in document.items():
        if name in {"surface", "selector", "model", "provider", "family", "pool", "driving_surface"}:
            if value is None and side == 1 and name in {"provider", "model"}:
                continue
            if not _token(value):
                raise Refusal(token, f"{name} must be a nonempty receipt token")
        elif name in {"raw", "command", "pattern"}:
            if not isinstance(value, str) or "\0" in value:
                raise Refusal(token, f"{name} must be text without NUL")
            try:
                value.encode("utf-8")
            except UnicodeError as exc:
                raise Refusal(token, f"{name} must be UTF-8") from exc
            if name == "pattern" and (not value or any(ord(c) < 32 or ord(c) == 127 for c in value)):
                raise Refusal(token, "pattern must be nonempty single-line text")
        elif name in {"drivable", "is_wrapper"}:
            if type(value) is not bool:
                raise Refusal(token, f"{name} must be a boolean")
        elif name == "surfaces":
            if not isinstance(value, list) or not all(_token(item) for item in value) or len(set(value)) != len(value):
                raise Refusal(token, "surfaces must be unique receipt tokens")
            if not value:
                raise Refusal("lane_engine_contract_invalid", "second-family surfaces must not be empty")
        elif name == "roots":
            if (not isinstance(value, list) or not value
                    or any(not valid_edit_root(root) for root in value)
                    or len(set(value)) != len(value)):
                raise Refusal(token, "roots must be nonempty unique absolute paths with safe non-dot segments")
    if side == 1 and operation == "surfaces" and document["driving_surface"] not in document["surfaces"]:
        raise Refusal(token, "driving_surface must be a listed surface")
    if side == 1 and operation == "identity" and re.fullmatch(r"[a-z][a-z0-9-]*", document["family"]) is None:
        raise Refusal(token, "family must be a safe family token")
    if nested:
        selectors = set()
        for item in document["models"]:
            if not _token(item["selector"]) or item["selector"] in selectors:
                raise Refusal(token, "catalog selectors must be unique receipt tokens")
            selectors.add(item["selector"])
    if side == 1:
        try:
            json.dumps(document, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise Refusal(token, "response must contain finite JSON values") from exc


def _git(directory, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
    try:
        return subprocess.run(["git", "-C", str(directory), *args], env=env,
                              capture_output=True, check=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refusal("lane_engine_adapter_unverified", f"cannot retrieve verified blob: {exc}") from exc


def _blob_bytes(selected, path):
    """Retrieve immutable object bytes, never installed bytes after verification."""
    root = Path(os.fsdecode(_git(selected.adapter.parent, "rev-parse", "--show-toplevel").rstrip(b"\n")))
    relative = path.relative_to(root).as_posix()
    return _git(selected.adapter.parent, "cat-file", "blob", f"{selected.revision}:{relative}")


def _entry(selected, entry):
    declaration = selected.entries[entry]
    if (set(declaration) != {"version", "implementation", "operations"}
            or type(declaration.get("version")) is not int or declaration["version"] != 1
            or declaration.get("operations") != OPERATIONS[entry]):
        raise Refusal("lane_engine_contract_invalid", "entry requires the exact version and operation list")
    implementation = declaration["implementation"]
    if not isinstance(implementation, str):
        raise Refusal("lane_engine_contract_invalid", "implementation must name a declared dependency")
    path = Path(os.path.normpath(selected.adapter.parent / implementation))
    if path not in selected.dependencies:
        raise Refusal("lane_engine_contract_invalid", f"implementation not declared: {implementation}")
    return path


def _policy_bytes(selected):
    paths = [path for path in selected.dependencies if path.name == "model-policy.json"]
    if len(paths) != 1:
        raise Refusal("lane_engine_model_policy_unverified", "exactly one model-policy.json dependency is required")
    data = _blob_bytes(selected, paths[0])
    if hashlib.sha256(data).hexdigest() != POLICY_SHA256:
        raise Refusal("lane_engine_model_policy_unverified", "mandatory policy bytes differ from the release anchor")
    return data


def _stdlib_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level or name.partition(".")[0] not in sys.stdlib_module_names:
        raise ImportError("engine imports must be absolute standard-library imports")
    return builtins.__import__(name, globals, locals, fromlist, level)


def _implementation(selected, path):
    namespace = {"__name__": "_verified_identity_engine", "__file__": str(path),
                 "__builtins__": {**vars(builtins), "__import__": _stdlib_import}}
    try:
        exec(compile(_blob_bytes(selected, path), str(path), "exec"), namespace)
        if not callable(namespace.get("call")):
            raise Refusal("lane_engine_contract_invalid", "implementation must define call")
    except Refusal:
        raise
    except Exception as exc:
        raise Refusal("lane_engine_operation_failed", str(exc)) from exc
    return namespace


def _match_policy(entry, operation, document, side, policy):
    # Identity and catalog selectors classify/list; they do not admit, route or count.
    if (entry, operation) == ("M", "identity"):
        return
    fields = FIELD_CLASSES[(entry, operation)][side]
    values = []
    for field, kind in fields.items():
        if kind != "identity" or field.startswith("models[]."):
            continue
        value = document[field]
        if isinstance(value, list):
            values.extend(value)
        elif value is not None:
            values.append(value)
    if isinstance(document.get("provider"), str) and isinstance(document.get("model"), str):
        values.append(document["provider"] + "/" + document["model"])
    for rule in policy["rules"]:
        for value in values:
            normalized = value.strip().lower()
            if any(fnmatch.fnmatchcase(normalized, pattern) for pattern in rule["patterns"]):
                raise Refusal(rule["refusal"], f"identity field matches {rule['kind']} model policy")


def _invoke(namespace, entry, operation, request):
    if (entry, operation) in {("A", "launch"), ("Q", "pattern")}:
        # Keep the caller-bound comparison reference out of the adapter's reach.
        request = deepcopy(request)
    try:
        return namespace["call"](entry, operation, request)
    except Exception as exc:
        domain = namespace.get("DomainRefusal")
        if isinstance(domain, type) and isinstance(exc, domain) and getattr(exc, "token", None) in DOMAIN_TOKENS:
            raise Refusal(exc.token, str(exc.detail)) from exc
        raise Refusal("lane_engine_operation_failed", str(exc)) from exc


def _run(selected, namespace, policy, entry, operation, request, *, require_drivable=False):
    _validate(entry, operation, request, 0)
    _match_policy(entry, operation, request, 0, policy)
    if (entry, operation) == ("Q", "target"):
        # Both entries can declare different implementations, but share one verified revision.
        m_path = _entry(selected, "M")
        m_namespace = namespace if m_path == _entry(selected, "Q") else _implementation(selected, m_path)
        _run(selected, m_namespace, policy, "M", "selector", request, require_drivable=True)
    response = _invoke(namespace, entry, operation, request)
    _validate(entry, operation, response, 1)
    if (entry, operation) == ("A", "launch"):
        _launch_response(request, response)
    if (entry, operation) == ("M", "selector"):
        if require_drivable and response["drivable"] is not True:
            raise Refusal("lane_engine_response_invalid", "target requires a drivable selector")
        if (require_drivable or response["drivable"]) and not all(isinstance(response[name], str) for name in ("provider", "model")):
            raise Refusal("lane_engine_response_invalid", "admitting selector requires string provider and model")
    if (entry, operation) == ("Q", "pattern") and response["pool"] != request["pool"]:
        raise Refusal("lane_engine_response_invalid", "pattern pool must echo the exact requested pool")
    _match_policy(entry, operation, response, 1, policy)
    return response


def engine_call(entry, operation, request):
    """Every independent call verifies current installed bytes before policy or execution."""
    _validate(entry, operation, request, 0)
    socket = _socket()
    try:
        selected = socket.require_second_family()
        guard = None
        if (entry, operation) == ("A", "launch") and request["form"] in {
            "lane-review", "lane-blind", "delta-check"
        }:
            guard = socket.verify_installed_guard(selected)
    except socket.Refusal as exc:
        raise Refusal(exc.token, exc.detail) from exc
    path = _entry(selected, entry)
    policy = _json_object(_policy_bytes(selected), "lane_engine_model_policy_unverified")
    _match_policy(entry, operation, request, 0, policy)
    namespace = _implementation(selected, path)
    response = _run(selected, namespace, policy, entry, operation, request)
    # _launch_response already binds the single --hook value to hook_path.
    if guard is not None and response["hook_path"] != str(guard):
        raise Refusal(socket.GUARD_UNVERIFIED, "launch hook does not match entry G")
    return response


@dataclass(frozen=True)
class DataSource:
    path: Path
    state: str
    sha256: str | None


@dataclass(frozen=True)
class RegistryInput:
    registry: object
    sources: tuple[DataSource, ...]


def _read_data(path, *, optional, token):
    path = Path(path)
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        if optional and not path.is_symlink():
            return None, DataSource(path, "absent", None)
        raise Refusal(token, f"cannot read {path}: {exc}") from exc
    except OSError as exc:
        raise Refusal(token, f"cannot read {path}: {exc}") from exc
    document = _json_object(data, token)
    return document, DataSource(path, "present", hashlib.sha256(data).hexdigest())


def _registry_seed():
    return Path(__file__).resolve().parents[1] / "skills/_lib/model-registry.json"


def load_registry(override_path=_DISCOVER, *, job_ids, model_pools=None, defaults_path=_DISCOVER):
    """Read once, merge seed/baseline/overlay, validate with caller-supplied job ids.

    The normal seed contributes gating policy, never the old instance inventory.
    Explicit defaults_path suppresses discovered baseline injection. Explicit None
    suppresses only the final overlay. Literal registry validators stay unchanged;
    in particular a non-slash id still has their existing provider interpretation.
    """
    registry = _registry()
    sources = []
    def read(path, optional=False):
        try:
            document, source = _read_data(path, optional=optional, token="lane_model_registry_invalid")
        except Refusal as exc:
            raise registry.ModelRegistryError(str(exc)) from exc
        sources.append(source)
        return document
    explicit_seed = defaults_path is not _DISCOVER
    document = read(defaults_path if explicit_seed else _registry_seed())
    if not explicit_seed:
        document = {**document, "models": []}
        baseline = read(_overrides().toolkit_override_path("model-registry-defaults.json"), True)
        if baseline is not None:
            document = registry.merge_documents(document, baseline)
    if override_path is _DISCOVER:
        overlay = read(_overrides().toolkit_override_path("model-registry.json"), True)
    elif override_path is None:
        overlay = None
    else:
        overlay = read(override_path)
    if overlay is not None:
        document = registry.merge_documents(document, overlay)
    result = registry.validate_document(document, job_ids=job_ids,
                                        model_pools={} if model_pools is None else model_pools)
    return RegistryInput(result, tuple(sources))


def validate_choices(document):
    """Validate sparse declarations, never elect a choice or authorize a fallback."""
    token = "lane_model_choices_invalid"
    if (not isinstance(document, dict) or set(document) - {"version", "defaults", "fallbacks"}
            or type(document.get("version", 1)) is not int or document.get("version", 1) != 1):
        raise Refusal(token, "choices require version 1 and only defaults/fallbacks")
    for kind in ("defaults", "fallbacks"):
        if kind not in document:
            continue
        entries = document[kind]
        if not isinstance(entries, dict) or set(entries) - {"roll-queue", "roll-post-fix", "native-builder"}:
            raise Refusal(token, f"{kind} must be a map of declared consumers")
        expected = {"surface", "model"} if kind == "defaults" else {"surface", "model", "on"}
        for consumer, choice in entries.items():
            if (not isinstance(choice, dict) or set(choice) != expected
                    or not _token(choice.get("surface")) or not _token(choice.get("model"))
                    or re.search(r"(?:^|[/:-])(?:latest|auto|default)(?:\[1m\])?\Z", choice["model"], re.IGNORECASE) is not None
                    or (kind == "fallbacks" and choice["on"] != "unsupported-model")):
                raise Refusal(token, f"invalid {kind} entry for {consumer}")
            if choice["surface"] == "claude":
                valid = re.fullmatch(r"claude-[a-z0-9][a-z0-9.-]*(\[1m\])?", choice["model"]) is not None
            else:
                facts = engine_call("M", "selector", {"surface": choice["surface"], "selector": choice["model"]})
                valid = facts["drivable"]
            if not valid:
                raise Refusal(token, f"{consumer} requires a literal drivable pin")
    return document


def load_choices():
    document, source = _read_data(_overrides().toolkit_override_path("model-choices.json"),
                                  optional=True, token="lane_model_choices_invalid")
    return validate_choices({} if document is None else document), source


def model_choice(document, kind, consumer):
    if kind not in {"defaults", "fallbacks"} or consumer not in document.get(kind, {}):
        raise Refusal("lane_model_choice_missing", f"no {kind} declaration for {consumer}")
    return document[kind][consumer]


CLAUDE_ID = re.compile(r"claude-[a-z0-9][a-z0-9.-]*(\[1m\])?")
GUARD_ARITY = {"retired-policy": 0, "retired-check": 1, "selection-check": 1, "family": 1, "drivable": 1, "driving-surface": 0}
POLICY_NOT_DRIVABLE = frozenset({"pool_config_retired_pool", "gemini_pro_refused", "lane_engine_request_invalid"})


def _refusal_line(exc):
    detail = " ".join("".join(c if c.isprintable() else " " for c in str(exc.detail)).split())
    return f"lane_engine: {exc.token}: {detail}"


def _declared_policy():
    """The declaration first, then the verified policy blob (single anchor)."""
    socket = _socket()
    try:
        selected = socket.require_second_family()
    except socket.Refusal as exc:
        raise Refusal(exc.token, exc.detail) from exc
    return _json_object(_policy_bytes(selected), "lane_engine_model_policy_unverified")


def _policy_rule(policy, kind):
    rules = [rule for rule in policy.get("rules", []) if isinstance(rule, dict) and rule.get("kind") == kind]
    if len(rules) != 1:
        raise Refusal("lane_engine_model_policy_unverified", f"policy needs exactly one {kind} rule")
    return rules[0]


def _match_rule(rule, value):
    normalized = value.strip().lower()
    if any(fnmatch.fnmatchcase(normalized, pattern) for pattern in rule["patterns"]):
        raise Refusal(rule["refusal"], f"{normalized} matches the {rule['kind']} model policy")


def driving_surface():
    """Read the verified engine's current driving surface; never cache admission."""
    surface = engine_call("M", "surfaces", {})["driving_surface"]
    if re.fullmatch(r"[a-z][a-z0-9-]*", surface) is None:
        raise Refusal("lane_engine_response_invalid", "driving_surface must be a lowercase harness token")
    return surface


def _guard(args):
    """Return (stdout text, status, stderr line). A refusal raises Refusal (exit 2)."""
    if not args or args[0] not in GUARD_ARITY or len(args) - 1 != GUARD_ARITY[args[0]]:
        raise Refusal("lane_engine_request_invalid",
                      "guard takes retired-policy, retired-check V, selection-check V, family M, drivable M or driving-surface")
    subcommand = args[0]
    value = args[1] if len(args) > 1 else None
    if subcommand == "driving-surface":
        return driving_surface() + "\n", 0, None
    if subcommand == "retired-policy":
        retired = _policy_rule(_declared_policy(), "retired")
        return json.dumps({"version": 1, "rules": [retired]}, separators=(",", ":")) + "\n", 0, None
    if subcommand == "retired-check":
        _match_rule(_policy_rule(_declared_policy(), "retired"), value)
        return "", 0, None
    if subcommand == "selection-check":
        if CLAUDE_ID.fullmatch(value) or not value.strip():
            # An exact Claude id stays local. An empty or blank id asks the engine
            # nothing: every caller refuses it by its own name.
            return "", 0, None
        policy = _declared_policy()
        for kind in ("retired", "forbidden"):
            _match_rule(_policy_rule(policy, kind), value)
        engine_call("M", "selector", {"surface": driving_surface(), "selector": value})
        return "", 0, None
    if subcommand == "family":
        return engine_call("M", "identity", {"model": value})["family"] + "\n", 0, None
    surface = driving_surface()
    try:
        facts = engine_call("M", "selector", {"surface": surface, "selector": value})
    except Refusal as exc:
        if exc.token in POLICY_NOT_DRIVABLE:
            return "", 1, _refusal_line(exc)
        raise
    return "", (0 if facts["drivable"] is True else 1), None


def _guard_main(args):
    try:
        output, status, note = _guard(args)
    except Refusal as exc:
        print(_refusal_line(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        # An unexpected defect is a named refusal, never a status the shell reads as a pass.
        print(_refusal_line(Refusal("lane_engine_operation_failed", f"{type(exc).__name__}: {exc}")), file=sys.stderr)
        return 2
    if note is not None:
        print(note, file=sys.stderr)
    sys.stdout.write(output)
    return status


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else list(argv)
    if arguments[:1] == ["guard"]:
        return _guard_main(arguments[1:])
    # Parse errors use the same one-line refusal wire format as operation errors.
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            raise Refusal("lane_engine_request_invalid", message)
    try:
        parser = Parser(description=__doc__)
        parser.add_argument("command", choices=["engine"])
        parser.add_argument("entry")
        parser.add_argument("operation")
        parser.add_argument("--request-json", required=True)
        parser.add_argument("--nul", action="store_true", help="launch/v1 NUL records (A launch only)")
        args = parser.parse_args(arguments)
        request = _json_object(args.request_json, "lane_engine_request_invalid")
        if args.nul and (args.entry, args.operation) != ("A", "launch"):
            raise Refusal("lane_engine_request_invalid", "NUL transport requires A launch")
        response = engine_call(args.entry, args.operation, request)
        output = json.dumps(response, separators=(",", ":"), allow_nan=False)
        if args.nul:
            records = ["launch/v1"]
            for name in SCHEMAS[("A", "launch")][1]:
                value = response[name]
                records.extend([str(len(value)), *value] if isinstance(value, list)
                               else ["" if value is None else value])
            output = "\0".join([*records, "end", ""])
    except Refusal as exc:
        print(_refusal_line(exc), file=sys.stderr)
        return 2
    if args.nul:
        sys.stdout.buffer.write(output.encode("utf-8"))
    else:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
