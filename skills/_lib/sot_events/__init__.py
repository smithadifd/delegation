"""Validation API for immutable event records."""

from .validator import EventInvalid, validate_event, validate_history

__all__ = ["EventInvalid", "validate_event", "validate_history"]
