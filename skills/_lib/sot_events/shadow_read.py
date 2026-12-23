"""Read authoritative Markdown while checking a matching shadow import."""
from __future__ import annotations

from pathlib import Path

from sot_events import projector
from sot_events.rebuilder import load_event_set
from sot_events.validator import EventInvalid


class ShadowParityError(RuntimeError):
    """A present shadow import cannot reproduce the Markdown bytes."""


class ShadowRead(bytes):
    """Markdown bytes with the outcome of the shadow check attached."""

    shadow: str

    def __new__(cls, data: bytes, *, shadow: str) -> ShadowRead:
        result = super().__new__(cls, data)
        result.shadow = shadow
        return result


def read_sot(path: Path, *, repo: Path, sha: str) -> ShadowRead:
    """Read Markdown and check a same-SHA import under ``repo/ledger/events/v1``.

    With no non-cutover source ref for ``sha``, return ``shadow=unavailable``.
    Once a same-SHA import exists, any non-cutover event with a foreign
    producer, no source refs, or a different SHA raises ``event-log-mixed``.
    A matching import must project to the exact Markdown body. Markdown
    remains the returned authority on either successful read path.
    """
    markdown = Path(path).read_bytes()
    event_root = Path(repo) / "ledger" / "events" / "v1"
    try:
        event_set = load_event_set(event_root)
    except EventInvalid as exc:
        raise ShadowParityError(f"event-log-invalid:{exc.reason}") from exc

    imported = [
        event for event in event_set.events
        if event["kind"] != "authority.cutover"
    ]
    if not any(
        ref["git_sha"] == sha
        for event in imported
        for ref in event["source_refs"]
    ):
        return ShadowRead(markdown, shadow="unavailable")
    if any(
        event["producer"]["tool"] != "sot-events-importer"
        or not event["source_refs"]
        or any(ref["git_sha"] != sha for ref in event["source_refs"])
        for event in imported
    ):
        raise ShadowParityError("event-log-mixed")

    evaluated_at = max(
        max(event["recorded_at"], event["effective_at"] or event["recorded_at"])
        for event in event_set.events
    )
    try:
        projection = projector.project(event_set, evaluated_at)
    except (ValueError, projector.ProjectionRefused) as exc:
        raise ShadowParityError("projection-refused") from exc
    body = projection.partition(b"\n")[2]
    if body != markdown:
        raise ShadowParityError("body-mismatch")
    return ShadowRead(markdown, shadow="passed")
