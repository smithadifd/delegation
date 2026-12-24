#!/usr/bin/env python3
"""Read tickets from the configured source: ``ticket_source.py pull|get``.

The board client is not named here. The declared board role selects
the source through the ticket-source protocol and supplies that source its
task-client loader.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parents[1]
LIBRARY_PATH = ROOT / "skills" / "_lib" / "ticket_source.py"
REGISTRY_PATH = ROOT / "scripts" / "adapter_registry.py"
DECLARATION = ROOT / "scripts" / "adapters" / "roles.json"
_REGISTRY = None
_DEFAULT = object()


def load_library():
    spec = importlib.util.spec_from_file_location("ticket_source_library", LIBRARY_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _registry():
    global _REGISTRY
    if _REGISTRY is None:
        spec = importlib.util.spec_from_file_location(
            "ticket_source_adapter_registry", REGISTRY_PATH
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _REGISTRY = module
    return _REGISTRY


def load_board():
    registry = _registry()
    try:
        loaded = registry.load_registry(DECLARATION)
    except registry.RegistryError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            raise OSError("ticket_source_unset") from exc
        raise
    relative = loaded.optional("board")
    if relative is None:
        raise OSError("ticket_source_unset")
    path = ROOT / relative
    try:
        if not path.is_file():
            raise FileNotFoundError(path)
        spec = importlib.util.spec_from_file_location("ticket_source_board", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    except FileNotFoundError as exc:
        raise OSError("ticket_source_unset") from exc
    return module


def default_tasks_helper_path() -> Path:
    return load_board().tasks_helper_path()


def tasks_helper_loader(path: Path | str | None):
    """The loader the protocol takes for the helper at ``path``; None when unset."""
    return load_board().tasks_loader(path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read tickets from a configured source")
    subparsers = parser.add_subparsers(dest="command", required=True)
    pull_parser = subparsers.add_parser("pull")
    pull_parser.add_argument("--lane", required=True)
    get_parser = subparsers.add_parser("get")
    get_parser.add_argument("--id", required=True, dest="ticket_id")
    return parser


def main(
    argv: list[str] | None = None,
    env: Mapping[str, str] = os.environ,
    *,
    library=None,
    tasks_helper_path: Path | str | None | object = _DEFAULT,
) -> int:
    args = _parser().parse_args(argv)
    lib = library or load_library()
    registry = _registry()
    try:
        board = load_board()
    except OSError as exc:
        if str(exc) != "ticket_source_unset":
            raise
        print("ticket_source: ticket_source_unset", file=sys.stderr)
        return 2
    except registry.RegistryError as exc:
        print(f"ticket_source: {exc}", file=sys.stderr)
        return 2
    if tasks_helper_path is _DEFAULT:
        tasks_helper_path = board.tasks_helper_path()
    source = None
    try:
        source = board.select_source(lib, env, tasks_helper_path)
        if source is None:
            raise lib.TicketSourceRefused("ticket_source_unset")
        if args.command == "pull":
            tickets = source.pull(args.lane)
        else:
            tickets = [source.get(args.ticket_id)]
    except lib.TicketSourceRefused as exc:
        print(f"ticket_source: {exc.reason}", file=sys.stderr)
        return 2
    except SystemExit:
        print(f"ticket_source: {board.system_exit_refusal()}", file=sys.stderr)
        return 2
    except Exception as exc:
        name = board.named_refusal(lib, source, exc)
        if name is None:
            raise
        print(f"ticket_source: {name}", file=sys.stderr)
        return 2

    for ticket in tickets:
        print(json.dumps(asdict(ticket), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
