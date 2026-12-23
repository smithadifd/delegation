"""The review runner's policy interface: design tier, round grants and grant records.

scripts/review asks every policy question through load_policy(adapter_path).
The adapter is the one file that knows the policy; this module names no
location and imports no policy module. The trusted entry passes the path, so
nothing under a reviewed worktree or in the environment can choose it.

An adapter declares OPERATIONS (a tuple of names covering REQUIRED_OPERATIONS),
a function for each, and its own Refused exception. Every answer is checked
here before the runner uses it, and an answer can only narrow what the runner
does: receipt, confinement and settlement checks take no policy input.

Two exceptions leave this interface. Refused is a refusal the policy answered
with, and a caller may put its own name in front of it. Broken names a policy
that is incomplete, unavailable, failing or answering outside its shape, and
is never prefixed. The runner's own error passes through unchanged.

With no adapter file the policy is NO_POLICY: every operation refuses
review_policy_unavailable. Absence never grants anything.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import importlib.util
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable

REQUIRED_OPERATIONS = (
    "validate_design",
    "design_scope",
    "design_round_grant",
    "round_grant",
    "command",
)
ADAPTER_MODULE = "review_runner_adapter"

_SHA256 = re.compile(r"[0-9a-f]{64}")
# A scoped round grant, or the standing past-cap grant a current cite names.
_ROUND_GRANT_ID = re.compile(r"grant:review-round(?::\S+|-past-cap)")
_DESIGN_PROOF_KEYS = frozenset({"record", "sha256", "round", "line", "by", "at", "prior_receipt"})


class Refused(Exception):
    """A refusal the policy answered with; a caller may put its own name first."""


class Broken(Exception):
    """An incomplete, unavailable, failing or misshapen policy, already named."""


@dataclass(frozen=True)
class RunnerServices:
    """The runner's own callables and store layout, handed to policy operations."""

    refuse: Callable[..., Any]
    absolute_path: Callable[..., Path]
    refuse_unsafe_spelling: Callable[[str], None]
    refuse_unsafe_path: Callable[[Path], None]
    read_no_follow: Callable[[str], bytes]
    read_one_link: Callable[[Path], tuple]
    receipt_reader: Callable[[], Any]
    design_target_slug: Callable[..., str]
    acquire_round_lock: Callable[..., tuple]
    release_round_lock: Callable[..., None]
    select_prior_receipt: Callable[..., tuple]
    make_directory: Callable[..., None]
    append_receipt: Callable[..., None]
    atomic_write: Callable[..., None]
    grant_relative: Callable[..., str]
    GRANT_INDEX: str
    GRANT_DIRECTORY: str
    ROUND_CAP: int
    SOL_RECEIPT_LANES: frozenset
    ReviewRunError: type


@dataclass(frozen=True)
class DesignRoundContext:
    """The pinned target of one counted design round past the cap."""

    row: str
    lane: str
    round_number: int
    scope: str | None
    design_text: str | None
    prior_design_row: object
    prior_binding: dict[str, str] | None
    store_dir: Path


def _is_digest(value: object) -> bool:
    return type(value) is str and _SHA256.fullmatch(value) is not None


class _Interface:
    Refused = Refused
    Broken = Broken
    RunnerServices = RunnerServices
    DesignRoundContext = DesignRoundContext


class ReviewPolicy(_Interface):
    """A loaded adapter, with every answer checked."""

    present = True

    def __init__(self, adapter: Any, adapter_path: Path, runner_error: type[BaseException]) -> None:
        self._adapter = adapter
        self._path = adapter_path
        self._runner_error = runner_error

    def _call(self, operation: str, *args: Any, exits: tuple = (SystemExit,)) -> Any:
        try:
            return getattr(self._adapter, operation)(*args)
        except self._runner_error:
            raise
        except self._adapter.Refused as exc:
            raise Refused(str(exc)) from exc
        except (Exception, *exits) as exc:
            raise Broken(f"review_policy_failed: {operation}: {type(exc).__name__}") from exc

    def validate_design(self, row: str, text: str) -> str | None:
        """None, or why the row text fails the design block check."""
        try:
            answer = self._adapter.validate_design(row, text)
        except self._runner_error:
            raise
        except self._adapter.Refused as exc:
            raise Refused(str(exc)) from exc
        except (Exception, SystemExit) as exc:
            detail = " ".join(str(exc).split()) or type(exc).__name__
            return f"unreadable {detail}"
        if answer is not None and (type(answer) is not str or not answer):
            raise Broken("review_policy_invalid: validate_design")
        return answer

    def design_scope(self, text: str) -> str:
        """The row's 64-hex scope digest; any failure is a Refused naming it."""
        try:
            answer = self._adapter.design_scope(text)
        except self._runner_error:
            raise
        except self._adapter.Refused as exc:
            raise Refused(str(exc)) from exc
        except (Exception, SystemExit) as exc:
            raise Refused(f"{self._path}: {exc}") from exc
        if not _is_digest(answer):
            raise Broken("review_policy_invalid: design_scope")
        return answer

    def design_round_grant(self, context: DesignRoundContext, services: RunnerServices) -> dict:
        """The proof a counted design round past the cap runs on, bound to the request."""
        binding = None if context.prior_binding is None else dict(context.prior_binding)
        answer = self._call("design_round_grant", replace(context, prior_binding=binding), services)
        if (
            type(answer) is not dict
            or set(answer) != _DESIGN_PROOF_KEYS
            or type(answer["round"]) is not int
            or any(type(answer[key]) is not str for key in ("line", "by", "at"))
            or not _is_digest(answer["sha256"])
        ):
            raise Broken("review_policy_invalid: design_round_grant")
        record = services.grant_relative(context.row, context.lane, context.round_number)
        if (
            answer["round"] != context.round_number
            or context.prior_binding is None
            or answer["prior_receipt"] != context.prior_binding
            or answer["record"] != record
        ):
            raise Broken("review_policy_invalid: design_round_grant")
        return answer

    def round_grant(self, item: str, url: str, round_number: int) -> dict:
        """The standing ledger grant covering one pull request round."""
        answer = self._call("round_grant", item, url, round_number)
        if (
            type(answer) is not dict
            or set(answer) != {"grant_id", "deciding_event_id"}
            or type(answer["grant_id"]) is not str
            or _ROUND_GRANT_ID.fullmatch(answer["grant_id"]) is None
            or type(answer["deciding_event_id"]) is not int
            or answer["deciding_event_id"] <= 0
        ):
            raise Broken("review_policy_invalid: round_grant")
        return answer

    def command(self, name: str, argv: list[str], services: RunnerServices) -> int:
        """A policy command's exit status; argparse's own exit passes through."""
        status = self._call("command", name, argv, services, exits=())
        if type(status) is not int:
            raise Broken("review_policy_invalid: command")
        return status


class _NoPolicy(_Interface):
    """No adapter file: every operation refuses by name."""

    present = False

    def validate_design(self, row: str, text: str) -> str | None:
        raise Refused("review_policy_unavailable: validate_design")

    def design_scope(self, text: str) -> str:
        raise Refused("review_policy_unavailable: design_scope")

    def design_round_grant(self, context: DesignRoundContext, services: RunnerServices) -> dict:
        raise Refused("review_policy_unavailable: design_round_grant")

    def round_grant(self, item: str, url: str, round_number: int) -> dict:
        raise Refused("review_policy_unavailable: round_grant")

    def command(self, name: str, argv: list[str], services: RunnerServices) -> int:
        raise Refused("review_policy_unavailable: command")


NO_POLICY = _NoPolicy()


def load_policy(adapter_path: Path, runner_error: type[BaseException]) -> Any:
    """The policy at `adapter_path`, NO_POLICY when no file is there.

    The adapter must declare every required operation before any command runs.
    No bytecode is written: the adapter may sit inside a reviewed worktree.
    """
    if not os.path.lexists(adapter_path):
        return NO_POLICY
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location(ADAPTER_MODULE, adapter_path)
        if spec is None or spec.loader is None:
            raise ImportError("no loader")
        adapter = importlib.util.module_from_spec(spec)
        sys.modules[ADAPTER_MODULE] = adapter
        spec.loader.exec_module(adapter)
    except (Exception, SystemExit) as exc:
        sys.modules.pop(ADAPTER_MODULE, None)
        detail = " ".join(str(exc).split()) or type(exc).__name__
        raise Broken(f"review_policy_unavailable: {detail}") from exc
    finally:
        sys.dont_write_bytecode = previous
    declared = getattr(adapter, "OPERATIONS", None)
    if type(declared) is not tuple:
        declared = ()
    for operation in REQUIRED_OPERATIONS:
        if operation not in declared or not callable(getattr(adapter, operation, None)):
            raise Broken(f"review_policy_incomplete: {operation}")
    refused = getattr(adapter, "Refused", None)
    if not (isinstance(refused, type) and issubclass(refused, Exception)):
        raise Broken("review_policy_incomplete: Refused")
    return ReviewPolicy(adapter, adapter_path, runner_error)
