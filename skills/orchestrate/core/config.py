"""Configuration schema, standalone defaults, and validation for orchestrate public core."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from skills.orchestrate.core.adapters import (
    CiReader,
    DefaultCiReader,
    DefaultGuard,
    DefaultReviewLane,
    Guard,
    MarkdownSotAdapter,
    MarkdownTicketAdapter,
    Notifier,
    PoolPolicy,
    ReviewLane,
    SingleLanePoolPolicy,
    SotAdapter,
    StdoutNotifier,
    TicketAdapter,
)


# ---------------------------------------------------------------------------
# Enums and Constants
# ---------------------------------------------------------------------------

class MergePolicy(str, Enum):
    """Allowed merge behaviors for the orchestrator."""

    RECOMMEND = "recommend"
    HUMAN = "human"
    SESSION = "session"


DEFAULT_SCRATCH_ROOT: str = "./.orchestrate"
DEFAULT_MERGE_POLICY: MergePolicy = MergePolicy.HUMAN

KNOWN_CONFIG_KEYS: frozenset[str] = frozenset({
    "scratch_root",
    "ticket_adapter",
    "sot_adapter",
    "notifier",
    "pool_policy",
    "review_lanes",
    "guard",
    "merge_policy",
    "ci_reader",
})


# ---------------------------------------------------------------------------
# Configuration Exceptions
# ---------------------------------------------------------------------------

class ConfigError(Exception):
    """Base exception for configuration errors."""


class UnknownKeyError(ConfigError):
    """Raised when an unrecognized configuration key is passed."""

    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"Unknown configuration key: {key!r}")


class InvalidEnumValueError(ConfigError):
    """Raised when an enum configuration key receives an invalid value."""

    def __init__(self, key: str, value: Any, valid_values: tuple[str, ...]) -> None:
        self.key = key
        self.value = value
        self.valid_values = valid_values
        valid_repr = ", ".join(repr(v) for v in valid_values)
        super().__init__(
            f"Invalid value {value!r} for configuration key {key!r}. "
            f"Expected one of: {valid_repr}"
        )


class ConfigTypeError(ConfigError, TypeError):
    """Raised when a configuration key receives a value of incompatible type."""

    def __init__(self, key: str, expected_type: str, actual_type: str) -> None:
        self.key = key
        self.expected_type = expected_type
        self.actual_type = actual_type
        super().__init__(
            f"Invalid type for configuration key {key!r}: "
            f"expected {expected_type}, got {actual_type}"
        )


# ---------------------------------------------------------------------------
# Config Representation
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Config:
    """Frozen, validated configuration for the orchestrator public core."""

    scratch_root: str
    ticket_adapter: TicketAdapter
    sot_adapter: SotAdapter
    notifier: Notifier
    pool_policy: PoolPolicy
    review_lanes: tuple[ReviewLane, ...]
    guard: Guard
    merge_policy: MergePolicy
    ci_reader: CiReader


# ---------------------------------------------------------------------------
# Config Validator and Loader
# ---------------------------------------------------------------------------

def load_config(mapping: Mapping[str, Any] | None = None) -> Config:
    """Validate and fill standalone defaults for the orchestrator configuration.

    Args:
        mapping: Optional mapping of configuration key overrides.

    Returns:
        A validated, frozen Config instance populated with defaults or overrides.

    Raises:
        UnknownKeyError: If any key in mapping is unrecognized.
        InvalidEnumValueError: If an enum key (like merge_policy) receives an invalid value.
        ConfigTypeError: If a key's value does not satisfy its required type or Protocol.
    """
    if mapping is None:
        mapping = {}

    if not isinstance(mapping, Mapping):
        raise ConfigTypeError("mapping", "Mapping", type(mapping).__name__)

    # Guard 1: Refuse unknown keys by name
    for key in mapping:
        if key not in KNOWN_CONFIG_KEYS:
            raise UnknownKeyError(key)

    # 1. scratch_root
    if "scratch_root" in mapping:
        raw_scratch = mapping["scratch_root"]
        if not isinstance(raw_scratch, (str, os.PathLike)):
            raise ConfigTypeError("scratch_root", "str or PathLike", type(raw_scratch).__name__)
        scratch_root = os.path.expanduser(str(raw_scratch))
    else:
        scratch_root = DEFAULT_SCRATCH_ROOT

    # 2. ticket_adapter
    if "ticket_adapter" in mapping:
        raw_ticket = mapping["ticket_adapter"]
        if not isinstance(raw_ticket, TicketAdapter):
            raise ConfigTypeError("ticket_adapter", "TicketAdapter", type(raw_ticket).__name__)
        ticket_adapter = raw_ticket
    else:
        ticket_adapter = MarkdownTicketAdapter()

    # 3. sot_adapter
    if "sot_adapter" in mapping:
        raw_sot = mapping["sot_adapter"]
        if not isinstance(raw_sot, SotAdapter):
            raise ConfigTypeError("sot_adapter", "SotAdapter", type(raw_sot).__name__)
        sot_adapter = raw_sot
    else:
        sot_adapter = MarkdownSotAdapter()

    # 4. notifier
    if "notifier" in mapping:
        raw_notifier = mapping["notifier"]
        if not isinstance(raw_notifier, Notifier):
            raise ConfigTypeError("notifier", "Notifier", type(raw_notifier).__name__)
        notifier = raw_notifier
    else:
        notifier = StdoutNotifier()

    # 5. pool_policy
    if "pool_policy" in mapping:
        raw_pool = mapping["pool_policy"]
        if not isinstance(raw_pool, PoolPolicy):
            raise ConfigTypeError("pool_policy", "PoolPolicy", type(raw_pool).__name__)
        pool_policy = raw_pool
    else:
        pool_policy = SingleLanePoolPolicy()

    # 6. review_lanes
    if "review_lanes" in mapping:
        raw_lanes = mapping["review_lanes"]
        if isinstance(raw_lanes, ReviewLane):
            review_lanes = (raw_lanes,)
        elif isinstance(raw_lanes, Sequence) and not isinstance(raw_lanes, (str, bytes)):
            if not raw_lanes:
                raise ConfigTypeError("review_lanes", "non-empty sequence of ReviewLane", "empty sequence")
            for idx, item in enumerate(raw_lanes):
                if not isinstance(item, ReviewLane):
                    raise ConfigTypeError(f"review_lanes[{idx}]", "ReviewLane", type(item).__name__)
            review_lanes = tuple(raw_lanes)
        else:
            raise ConfigTypeError("review_lanes", "ReviewLane or Sequence[ReviewLane]", type(raw_lanes).__name__)
    else:
        review_lanes = (DefaultReviewLane(),)

    # 7. guard
    if "guard" in mapping:
        raw_guard = mapping["guard"]
        if not isinstance(raw_guard, Guard):
            raise ConfigTypeError("guard", "Guard", type(raw_guard).__name__)
        guard = raw_guard
    else:
        guard = DefaultGuard(refuse_destructive=True)

    # 8. merge_policy
    if "merge_policy" in mapping:
        raw_policy = mapping["merge_policy"]
        if isinstance(raw_policy, MergePolicy):
            merge_policy = raw_policy
        elif isinstance(raw_policy, str):
            normalized = raw_policy.strip().lower()
            valid_strings = tuple(m.value for m in MergePolicy)
            if normalized in valid_strings:
                merge_policy = MergePolicy(normalized)
            else:
                raise InvalidEnumValueError("merge_policy", raw_policy, valid_strings)
        else:
            raise InvalidEnumValueError(
                "merge_policy",
                raw_policy,
                tuple(m.value for m in MergePolicy),
            )
    else:
        merge_policy = DEFAULT_MERGE_POLICY

    # 9. ci_reader
    if "ci_reader" in mapping:
        raw_ci = mapping["ci_reader"]
        if not isinstance(raw_ci, CiReader):
            raise ConfigTypeError("ci_reader", "CiReader", type(raw_ci).__name__)
        ci_reader = raw_ci
    else:
        ci_reader = DefaultCiReader()

    return Config(
        scratch_root=scratch_root,
        ticket_adapter=ticket_adapter,
        sot_adapter=sot_adapter,
        notifier=notifier,
        pool_policy=pool_policy,
        review_lanes=review_lanes,
        guard=guard,
        merge_policy=merge_policy,
        ci_reader=ci_reader,
    )
