"""The cmux 0.65 calls the pane watcher makes, one named function per call.

Loaded by watch-pane-prompt.py; never run on its own. cmux-calls.sh is the same
list for shell callers: a call both languages make has the same name and the
same argument list in both files.

Each function takes the cmux program and the values of its call and returns the
whole argument list. It runs nothing: the caller runs the list and reads the
result itself.
"""

from __future__ import annotations


def cmux_call_workspace_list(cmux: str) -> list[str]:
    return [cmux, "workspace", "list"]


def cmux_call_read_screen(cmux: str, target_option: str, target: str, lines: int) -> list[str]:
    """target_option is --workspace or --surface, as the watcher's own options name it."""
    return [cmux, "read-screen", target_option, target, "--lines", str(lines)]


def cmux_call_surface_size(cmux: str, target_option: str, target: str) -> list[str]:
    return [cmux, "surface", "size", target_option, target, "--json"]
