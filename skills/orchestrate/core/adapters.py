"""Typed adapter interfaces and standalone defaults for orchestrate public core."""

from __future__ import annotations

import os
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from enum import Enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# Domain Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Ticket:
    """A self-contained work item brief and metadata."""

    id: str
    title: str
    body: str
    state: str = "open"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ReviewResult:
    """Verdict and findings from an independent review pass."""

    lane_name: str
    verdict: str
    summary: str
    findings: list[str] = field(default_factory=list)
    passed: bool = False


@dataclass(frozen=True)
class CiJobStatus:
    """Status record for an individual CI job (job-grain, no aggregate rollup)."""

    name: str
    status: str
    conclusion: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class GuardResult:
    """Result of a guard safety check."""

    allowed: bool
    reason: str = ""


class NotificationClass(str, Enum):
    """Supported notification delivery classes."""

    BLOCKING = "blocking"
    FYI = "fyi"
# ---------------------------------------------------------------------------
# Adapter Exceptions
# ---------------------------------------------------------------------------

class AdapterError(Exception):
    """Base error raised by orchestrate core adapters."""


class TicketNotFoundError(AdapterError):
    """Raised when an operation targets a non-existent ticket."""


class NotifierError(AdapterError):
    """Raised when sending a notification fails."""


class PoolError(AdapterError):
    """Raised when worker pool management encounters an invalid state."""


class PoolExhaustedError(PoolError):
    """Raised when worker pool capacity is exhausted."""


class ReviewExecutionError(AdapterError):
    """Raised when an empirical review run fails to execute."""


class GuardViolationError(AdapterError):
    """Raised when a safety check detects a violation."""


class CiReaderError(AdapterError):
    """Raised when reading CI job statuses fails."""


# ---------------------------------------------------------------------------
# Typed Adapter Protocols
# ---------------------------------------------------------------------------

@runtime_checkable
class TicketAdapter(Protocol):
    """Interface for querying and updating work items in an issue tracker or file."""

    def list(self, state: str | None = None) -> list[Ticket]:
        """List work tickets, optionally filtered by state.

        Args:
            state: Optional state filter (e.g. 'open', 'closed').

        Returns:
            A list of Ticket instances.

        Raises:
            AdapterError: If reading tickets from storage fails.
        """
        ...

    def get(self, ticket_id: str) -> Ticket | None:
        """Retrieve a ticket by its identifier.

        Args:
            ticket_id: Unique identifier for the ticket.

        Returns:
            The Ticket if found, or None if it does not exist.

        Raises:
            AdapterError: If querying storage fails.
        """
        ...

    def comment(self, ticket_id: str, body: str) -> None:
        """Add a progress or resolution comment to a ticket.

        Args:
            ticket_id: Unique identifier for the ticket.
            body: Comment text to append.

        Raises:
            TicketNotFoundError: If the target ticket cannot be found.
            AdapterError: If writing the comment fails.
        """
        ...

    def set_state(self, ticket_id: str, state: str) -> None:
        """Update the status of a ticket.

        Args:
            ticket_id: Unique identifier for the ticket.
            state: New state value (e.g. 'open', 'in_progress', 'closed').

        Raises:
            TicketNotFoundError: If the target ticket cannot be found.
            AdapterError: If persisting the state change fails.
        """
        ...


@runtime_checkable
class SotAdapter(Protocol):
    """Interface for state-of-truth durable contract and decision storage."""

    def read_contract(self) -> dict[str, Any]:
        """Read the active state-of-truth parameters or contract specification.

        Returns:
            Dictionary containing contract keys and configuration.

        Raises:
            AdapterError: If reading or parsing the contract fails.
        """
        ...

    def write_decisions(self, decisions: list[str]) -> None:
        """Append durable decisions to the state-of-truth log.

        Args:
            decisions: List of recorded decision lines.

        Raises:
            AdapterError: If persisting decisions fails.
        """
        ...

    def checkpoint(self, message: str) -> str:
        """Record a durable checkpoint or snapshot reference.

        Args:
            message: Descriptive checkpoint summary.

        Returns:
            Checkpoint identifier or revision token.

        Raises:
            AdapterError: If creating the checkpoint fails.
        """
        ...


@runtime_checkable
class Notifier(Protocol):
    """Interface for broadcasting progress, blocking alerts, and FYIs."""

    def notify(self, classification: NotificationClass, message: str) -> None:
        """Send a notification message.

        Args:
            classification: Required blocking or informational classification.
            message: Plain-text notification body.

        Raises:
            NotifierError: If delivering the notification fails critically.
        """
        ...


@runtime_checkable
class PoolPolicy(Protocol):
    """Interface for managing builder and reviewer worker allocations."""

    builder_providers: list[str]
    reviewer_providers: list[str]
    concurrency_floors: dict[str, int]
    def acquire_builder(self) -> str:
        """Acquire an available builder lane or worker identifier.

        Returns:
            Identifier string for the builder worker.

        Raises:
            PoolExhaustedError: If no builder capacity is available.
        """
        ...

    def acquire_reviewer(self) -> str:
        """Acquire an available reviewer lane or worker identifier.

        Returns:
            Identifier string for the reviewer worker.

        Raises:
            PoolExhaustedError: If no reviewer capacity is available.
        """
        ...

    def release_builder(self, worker_id: str) -> None:
        """Release a previously acquired builder worker back to the pool.

        Args:
            worker_id: The identifier returned by acquire_builder.

        Raises:
            PoolError: If the worker identifier is unknown or already released.
        """
        ...

    def release_reviewer(self, worker_id: str) -> None:
        """Release a previously acquired reviewer worker back to the pool.

        Args:
            worker_id: The identifier returned by acquire_reviewer.

        Raises:
            PoolError: If the worker identifier is unknown or already released.
        """
        ...


@runtime_checkable
class ReviewLane(Protocol):
    """Interface for an independent, read-only empirical review lane."""

    name: str
    fresh_context: bool
    read_only: bool
    blind_to_peers: bool
    command: str
    model: str

    def parse_verdict(self, output: str) -> ReviewResult:
        """Parse raw reviewer execution output into a ReviewResult.

        Args:
            output: Raw text output from review execution.

        Returns:
            A ReviewResult instance containing parsed verdict, summary, and findings.
        """
        ...

    def run_review(self, target: str, brief: str = "") -> ReviewResult:
        """Execute an adversarial review pass against target changes.

        Args:
            target: Target branch, commit ref, or diff identifier.
            brief: Review instructions, requirements, or focus areas.

        Returns:
            A ReviewResult instance containing verdict and findings.

        Raises:
            ReviewExecutionError: If reviewer execution fails unexpectedly.
        """
        ...


@runtime_checkable
class Guard(Protocol):
    """Interface for safety rails, destructive prerequisites, and mutation proof."""

    def check_prerequisite(self, operation: str, context: dict[str, Any] | None = None) -> bool:
        """Verify prerequisites for a potentially destructive command or operation.

        Args:
            operation: Description or command string of the planned operation.
            context: Optional dictionary containing additional execution metadata.

        Returns:
            True if the operation is permitted, False if refused.

        Raises:
            GuardViolationError: If an explicit safety barrier is breached.
        """
        ...

    def verify_mutation(self, target: str, context: dict[str, Any] | None = None) -> bool:
        """Verify that observable mutations and required test evidence are present.

        Args:
            target: Path or repository identifier where mutations were made.
            context: Optional dictionary containing expected mutation proof.

        Returns:
            True if mutation requirements are satisfied, False otherwise.

        Raises:
            GuardViolationError: If mutation verification fails critically.
        """
        ...

    def verify_confinement(self, target: str, context: dict[str, Any] | None = None) -> bool:
        """Verify workspace boundary isolation and confinement evidence.

        Args:
            target: Workspace path or execution target.
            context: Optional context metadata.

        Returns:
            True if execution was safely confined, False otherwise.

        Raises:
            GuardViolationError: If unconfined writes or escapes were detected.
        """
        ...
    def verify_envelope(self, target: str, context: dict[str, Any] | None = None) -> bool:
        """Verify envelope probe and execution isolation boundaries.

        Args:
            target: Execution target or path.
            context: Optional dictionary containing execution envelope metadata.

        Returns:
            True if envelope requirements are met, False otherwise.

        Raises:
            GuardViolationError: If boundary or isolation violations are detected.
        """
        ...

    def verify_git_state(self, target: str, context: dict[str, Any] | None = None) -> bool:
        """Verify Git state cleanliness, branch tracking, and commit mutation proof.

        Args:
            target: Working directory or repository target.
            context: Optional dictionary containing expected Git status or commit evidence.

        Returns:
            True if Git state verification succeeds, False otherwise.

        Raises:
            GuardViolationError: If unexpected dirty state or missing commits are found.
        """
        ...


@runtime_checkable
class CiReader(Protocol):
    """Interface for querying individual CI job run statuses without aggregate rollups."""

    def get_job_statuses(self, commit_ref: str) -> list[CiJobStatus]:
        """Fetch job-grain CI statuses for the specified commit reference.

        Args:
            commit_ref: Git commit SHA or branch reference.

        Returns:
            List of CiJobStatus records for individual jobs.

        Raises:
            CiReaderError: If querying CI status fails.
        """
        ...


# ---------------------------------------------------------------------------
# Standalone Default Implementations (Zero External Services)
# ---------------------------------------------------------------------------

_EMPTY_TICKET_STORE = "<!-- orchestrate-ticket-store:v1 -->\n"


def _malformed(path: Path, problem: str) -> AdapterError:
    return AdapterError(f"Malformed Markdown file {path}: {problem}")


def _parse_tickets_markdown(text: str, path: Path) -> dict[str, Ticket]:
    """Parse the length-delimited ticket format without interpreting body lines."""
    if text == _EMPTY_TICKET_STORE:
        return {}
    if not text:
        raise _malformed(path, "file is empty")
    if not text.startswith("# Ticket: "):
        raise _malformed(path, "expected '# Ticket:' at line 1; preamble is not allowed")

    tickets: dict[str, Ticket] = {}
    position = 0

    def read_line(expected: str) -> tuple[str, int]:
        nonlocal position
        line_number = text.count("\n", 0, position) + 1
        newline = text.find("\n", position)
        if newline < 0:
            raise _malformed(path, f"line {line_number}: expected {expected}")
        line = text[position:newline]
        position = newline + 1
        return line, line_number

    while position < len(text):
        heading, heading_line = read_line("'# Ticket: <id>'")
        if not heading.startswith("# Ticket: "):
            raise _malformed(path, f"line {heading_line}: undefined heading or ticket preamble")
        ticket_id = heading.removeprefix("# Ticket: ")
        if "\r" in ticket_id:
            raise _malformed(path, f"line {heading_line}: ticket id contains a carriage return")
        if not ticket_id:
            raise _malformed(path, f"line {heading_line}: ticket id is empty")
        if ticket_id in tickets:
            raise _malformed(path, f"line {heading_line}: duplicate ticket id {ticket_id!r}")

        title_line, title_number = read_line("'Title: <title>'")
        if not title_line.startswith("Title: "):
            raise _malformed(path, f"line {title_number}: expected 'Title:'")
        title = title_line.removeprefix("Title: ")
        if "\r" in title:
            raise _malformed(path, f"line {title_number}: title contains a carriage return")

        state_line, state_number = read_line("'State: <state>'")
        if not state_line.startswith("State: "):
            raise _malformed(path, f"line {state_number}: expected 'State:'")
        state = state_line.removeprefix("State: ")
        if "\r" in state:
            raise _malformed(path, f"line {state_number}: state contains a carriage return")

        length_line, length_number = read_line("'Body-Characters: <count>'")
        if not length_line.startswith("Body-Characters: "):
            raise _malformed(path, f"line {length_number}: expected 'Body-Characters:'")
        raw_length = length_line.removeprefix("Body-Characters: ")
        if not raw_length.isdecimal():
            raise _malformed(path, f"line {length_number}: body character count is not an integer")
        body_length = int(raw_length)

        separator, separator_number = read_line("a blank line before the body")
        if separator:
            raise _malformed(path, f"line {separator_number}: expected a blank line before the body")
        body_end = position + body_length
        if body_end > len(text):
            raise _malformed(path, f"ticket {ticket_id!r}: body is shorter than declared")
        body = text[position:body_end]
        position = body_end

        if not text.startswith("\nComments: ", position):
            raise _malformed(path, f"ticket {ticket_id!r}: expected 'Comments:' after the body")
        position += 1
        comments_line, comments_number = read_line("'Comments: <JSON array>'")
        raw_comments = comments_line.removeprefix("Comments: ")
        try:
            comments = json.loads(raw_comments)
        except (json.JSONDecodeError, UnicodeError) as exc:
            raise _malformed(path, f"line {comments_number}: comments are not valid JSON") from exc
        if not isinstance(comments, list) or any(not isinstance(comment, str) for comment in comments):
            raise _malformed(path, f"line {comments_number}: comments must be a JSON array of strings")

        tickets[ticket_id] = Ticket(
            id=ticket_id,
            title=title,
            body=body,
            state=state,
            metadata={"comments": comments} if comments else {},
        )
        if position == len(text):
            break
        if not text.startswith("\n# Ticket: ", position):
            line_number = text.count("\n", 0, position) + 1
            raise _malformed(path, f"line {line_number}: expected the next '# Ticket:' heading")
        position += 1

    return tickets


def _serialize_tickets_markdown(tickets: Iterable[Ticket]) -> str:
    chunks: list[str] = []
    seen_ids: set[str] = set()
    for ticket in tickets:
        if not ticket.id or "\n" in ticket.id or "\r" in ticket.id:
            raise AdapterError("Ticket id must be a non-empty single line")
        if ticket.id in seen_ids:
            raise AdapterError(f"Duplicate ticket id while writing: {ticket.id!r}")
        seen_ids.add(ticket.id)
        if "\n" in ticket.title or "\r" in ticket.title:
            raise AdapterError(f"Ticket {ticket.id!r} title must be one line")
        if "\n" in ticket.state or "\r" in ticket.state:
            raise AdapterError(f"Ticket {ticket.id!r} state must be one line")
        comments = ticket.metadata.get("comments", [])
        if not isinstance(comments, list) or any(not isinstance(comment, str) for comment in comments):
            raise AdapterError(f"Ticket {ticket.id!r} comments must be a list of strings")
        chunks.append(
            "\n".join(
                [
                    f"# Ticket: {ticket.id}",
                    f"Title: {ticket.title}",
                    f"State: {ticket.state}",
                    f"Body-Characters: {len(ticket.body)}",
                    "",
                    ticket.body,
                    f"Comments: {json.dumps(comments, ensure_ascii=False)}",
                ]
            )
            + "\n"
        )
    return "\n".join(chunks) if chunks else _EMPTY_TICKET_STORE


class MarkdownTicketAdapter:
    """Durable Markdown ticket storage with length-delimited, opaque bodies.

    Stores use ``# Ticket:`` records with Title, State, Body-Characters, and
    JSON Comments fields. Call :meth:`create` explicitly to initialize a file;
    every read refuses a missing or malformed backing file.
    """

    def __init__(self, path: str | Path = "tickets.md") -> None:
        self.path = Path(path)

    def create(self, tickets: Iterable[Ticket] = ()) -> None:
        """Create a new ticket store without overwriting an existing file."""
        content = _serialize_tickets_markdown(tickets)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("x", encoding="utf-8", newline="") as stream:
                stream.write(content)
        except OSError as exc:
            raise AdapterError(f"Failed to create tickets file {self.path}: {exc}") from exc

    def _read_tickets(self) -> dict[str, Ticket]:
        if not self.path.exists():
            raise AdapterError(f"Tickets file {self.path} is missing")
        try:
            with self.path.open("r", encoding="utf-8", newline="") as stream:
                content = stream.read()
        except UnicodeError as exc:
            raise AdapterError(f"Tickets file {self.path} is not valid UTF-8: {exc}") from exc
        except OSError as exc:
            raise AdapterError(f"Failed to read tickets from {self.path}: {exc}") from exc
        return _parse_tickets_markdown(content, self.path)

    def _write_tickets(self, tickets: Iterable[Ticket]) -> None:
        if not self.path.exists():
            raise AdapterError(f"Tickets file {self.path} is missing")
        try:
            content = _serialize_tickets_markdown(tickets)
            with self.path.open("w", encoding="utf-8", newline="") as stream:
                stream.write(content)
        except (OSError, UnicodeError) as exc:
            raise AdapterError(f"Failed to write tickets to {self.path}: {exc}") from exc

    def list(self, state: str | None = None) -> list[Ticket]:
        tickets = list(self._read_tickets().values())
        if state is None:
            return tickets
        return [t for t in tickets if t.state == state]

    def get(self, ticket_id: str) -> Ticket | None:
        return self._read_tickets().get(ticket_id)

    def comment(self, ticket_id: str, body: str) -> None:
        tickets = self._read_tickets()
        ticket = tickets.get(ticket_id)
        if ticket is None:
            raise TicketNotFoundError(f"Ticket not found: {ticket_id}")
        existing_comments = list(ticket.metadata.get("comments", []))
        existing_comments.append(body)
        new_metadata = dict(ticket.metadata)
        new_metadata["comments"] = existing_comments
        tickets[ticket_id] = Ticket(
            id=ticket.id,
            title=ticket.title,
            body=ticket.body,
            state=ticket.state,
            metadata=new_metadata,
        )
        self._write_tickets(tickets.values())

    def set_state(self, ticket_id: str, state: str) -> None:
        tickets = self._read_tickets()
        ticket = tickets.get(ticket_id)
        if ticket is None:
            raise TicketNotFoundError(f"Ticket not found: {ticket_id}")
        tickets[ticket_id] = Ticket(
            id=ticket.id,
            title=ticket.title,
            body=ticket.body,
            state=state,
            metadata=dict(ticket.metadata),
        )
        self._write_tickets(tickets.values())


class MarkdownSotAdapter:
    """Durable, strict Markdown decision and checkpoint storage."""

    def __init__(self, path: str | Path = "decisions.md") -> None:
        self.path = Path(path)

    @staticmethod
    def _serialize(decisions: list[str], checkpoints: list[str]) -> str:
        lines = ["# State of Truth", "", "## Decisions"]
        lines.extend(f"- {json.dumps(decision, ensure_ascii=False)}" for decision in decisions)
        lines.extend(["", "## Checkpoints"])
        lines.extend(f"- {json.dumps(checkpoint, ensure_ascii=False)}" for checkpoint in checkpoints)
        lines.append("")
        return "\n".join(lines)

    def create(self) -> None:
        """Create an empty state-of-truth store without overwriting a file."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("x", encoding="utf-8", newline="") as stream:
                stream.write(self._serialize([], []))
        except OSError as exc:
            raise AdapterError(f"Failed to create state-of-truth file {self.path}: {exc}") from exc

    def _read_file_parts(self) -> tuple[list[str], list[str], str]:
        if not self.path.exists():
            raise AdapterError(f"State-of-truth file {self.path} is missing")
        try:
            with self.path.open("r", encoding="utf-8", newline="") as stream:
                content = stream.read()
        except UnicodeError as exc:
            raise AdapterError(f"State-of-truth file {self.path} is not valid UTF-8: {exc}") from exc
        except OSError as exc:
            raise AdapterError(f"Failed to read contract from {self.path}: {exc}") from exc

        decisions: list[str] = []
        checkpoints: list[str] = []
        current_section: str | None = None
        saw_decisions = False
        saw_checkpoints = False

        for line_number, line in enumerate(content.split("\n"), start=1):
            if line_number == 1:
                if line != "# State of Truth":
                    raise _malformed(self.path, "line 1: expected '# State of Truth'; preamble is not allowed")
                continue
            if line == "## Decisions":
                if saw_decisions or saw_checkpoints:
                    raise _malformed(self.path, f"line {line_number}: misplaced or duplicate Decisions heading")
                saw_decisions = True
                current_section = "decisions"
                continue
            if line == "## Checkpoints":
                if not saw_decisions or saw_checkpoints:
                    raise _malformed(self.path, f"line {line_number}: misplaced or duplicate Checkpoints heading")
                saw_checkpoints = True
                current_section = "checkpoints"
                continue
            if line.startswith("#"):
                raise _malformed(self.path, f"line {line_number}: undefined heading {line!r}")
            if not line:
                continue
            if current_section is None or not line.startswith("- "):
                raise _malformed(self.path, f"line {line_number}: unexpected content outside a defined row")
            try:
                item = json.loads(line.removeprefix("- "))
            except (json.JSONDecodeError, UnicodeError) as exc:
                raise _malformed(self.path, f"line {line_number}: row is not a valid JSON string") from exc
            if not isinstance(item, str):
                raise _malformed(self.path, f"line {line_number}: row must be a JSON string")
            if current_section == "decisions":
                decisions.append(item)
            else:
                checkpoints.append(item)

        if not content:
            raise _malformed(self.path, "file is empty")
        if not saw_decisions or not saw_checkpoints:
            raise _malformed(self.path, "required Decisions and Checkpoints sections are missing")
        return decisions, checkpoints, content

    def _write_file(self, decisions: list[str], checkpoints: list[str]) -> None:
        if not self.path.exists():
            raise AdapterError(f"State-of-truth file {self.path} is missing")
        try:
            content = self._serialize(decisions, checkpoints)
            with self.path.open("w", encoding="utf-8", newline="") as stream:
                stream.write(content)
        except (OSError, UnicodeError) as exc:
            raise AdapterError(f"Failed to write state-of-truth to {self.path}: {exc}") from exc

    def read_contract(self) -> dict[str, Any]:
        decisions, checkpoints, content = self._read_file_parts()
        return {
            "format": "markdown",
            "path": str(self.path),
            "content": content,
            "decisions": decisions,
            "checkpoints": checkpoints,
        }

    def write_decisions(self, decisions: list[str]) -> None:
        current_decisions, current_checkpoints, _ = self._read_file_parts()
        current_decisions.extend(decisions)
        self._write_file(current_decisions, current_checkpoints)

    def checkpoint(self, message: str) -> str:
        current_decisions, current_checkpoints, _ = self._read_file_parts()
        checkpoint_id = f"cp-{len(current_checkpoints) + 1}"
        current_checkpoints.append(f"{checkpoint_id}: {message}")
        self._write_file(current_decisions, current_checkpoints)
        return checkpoint_id

class StdoutNotifier:
    """Default notifier formatting and printing typed events to a stream."""

    def __init__(self, stream: Any = None) -> None:
        self._stream = stream if stream is not None else sys.stdout

    def notify(self, classification: NotificationClass, message: str) -> None:
        if not isinstance(classification, NotificationClass):
            raise NotifierError("Notification classification must be NotificationClass.BLOCKING or NotificationClass.FYI")
        try:
            self._stream.write(f"[{classification.value.upper()}] {message}\n")
            if hasattr(self._stream, "flush"):
                self._stream.flush()
        except Exception as exc:
            raise NotifierError(f"Failed to write notification: {exc}") from exc


class SingleLanePoolPolicy:
    """Default pool policy providing one builder and one reviewer lane."""

    def __init__(
        self,
        builder_providers: Sequence[str] | None = None,
        reviewer_providers: Sequence[str] | None = None,
        concurrency_floors: Mapping[str, int] | None = None,
    ) -> None:
        self.builder_providers: list[str] = (
            list(builder_providers) if builder_providers is not None else ["default-builder"]
        )
        self.reviewer_providers: list[str] = (
            list(reviewer_providers) if reviewer_providers is not None else ["default-reviewer"]
        )
        self.concurrency_floors: dict[str, int] = (
            dict(concurrency_floors) if concurrency_floors is not None else {"builder": 1, "reviewer": 1}
        )
        self._builder_busy: bool = False
        self._reviewer_busy: bool = False
    def acquire_builder(self) -> str:
        if self._builder_busy:
            raise PoolExhaustedError("Builder lane is currently busy")
        self._builder_busy = True
        return "builder-1"

    def acquire_reviewer(self) -> str:
        if self._reviewer_busy:
            raise PoolExhaustedError("Reviewer lane is currently busy")
        self._reviewer_busy = True
        return "reviewer-1"

    def release_builder(self, worker_id: str) -> None:
        if worker_id != "builder-1" or not self._builder_busy:
            raise PoolError(f"Unknown or idle builder worker: {worker_id}")
        self._builder_busy = False

    def release_reviewer(self, worker_id: str) -> None:
        if worker_id != "reviewer-1" or not self._reviewer_busy:
            raise PoolError(f"Unknown or idle reviewer worker: {worker_id}")
        self._reviewer_busy = False


class DefaultReviewLane:
    """Default single empirical review lane placeholder.

    A real review lane must be configured before anything can be recommended
    for merge. Standalone default returns an explicit unavailable verdict
    for all inputs and never yields pass.
    """

    def __init__(
        self,
        name: str = "default-reviewer",
        fresh_context: bool = True,
        read_only: bool = True,
        blind_to_peers: bool = True,
        command: str = "",
        model: str = "",
    ) -> None:
        self.name = name
        self.fresh_context = fresh_context
        self.read_only = read_only
        self.blind_to_peers = blind_to_peers
        self.command = command
        self.model = model

    def parse_verdict(self, output: str) -> ReviewResult:
        """Parse raw reviewer execution output into a ReviewResult.

        Default placeholder returns an unavailable verdict indicating no parser
        is configured.
        """
        return ReviewResult(
            lane_name=self.name,
            verdict="unavailable",
            summary=f"No verdict parser configured for lane {self.name!r}; reviewer execution is not configured.",
            findings=[
                f"Review lane {self.name!r} has no configured review parser or command."
            ],
            passed=False,
        )

    def run_review(self, target: str, brief: str = "") -> ReviewResult:
        return ReviewResult(
            lane_name=self.name,
            verdict="unavailable",
            summary=(
                f"No reviewer configured for lane {self.name!r}; cannot review {target}. "
                "A real review lane must be configured before anything can be recommended for merge."
            ),
            findings=[
                f"Review lane {self.name!r} is a default placeholder without an empirical review command or model."
            ],
            passed=False,
        )

class DefaultGuard:
    """Default safety rail implementation refusing destructive operations and unverified state.

    With no guard configured, mutation, confinement, envelope, Git state, and
    destructive-operation checks refuse (fail closed) by default, including for
    missing targets. Truncate, shred, sudo, and anything unrecognised are refused.
    """

    def __init__(self, refuse_destructive: bool = True) -> None:
        self.refuse_destructive = refuse_destructive

    def check_prerequisite(self, operation: str, context: dict[str, Any] | None = None) -> bool:
        """Verify prerequisites for a potentially destructive command or operation.

        Standalone default fails closed: destructive operations (such as rm,
        truncate, shred, sudo, dd, force push, hard reset) and any unrecognised
        operations are refused by default.
        """
        return False

    def verify_mutation(self, target: str, context: dict[str, Any] | None = None) -> bool:
        """Verify that observable mutations and required test evidence are present.

        Standalone default fails closed: missing targets and unverified
        mutations are refused by default.
        """
        if not target:
            return False
        try:
            if not Path(target).exists():
                return False
        except OSError:
            return False
        return False

    def verify_confinement(self, target: str, context: dict[str, Any] | None = None) -> bool:
        """Verify workspace boundary isolation and confinement evidence.

        Standalone default fails closed: missing targets and unverified
        confinement boundaries are refused by default.
        """
        if not target:
            return False
        try:
            if not Path(target).exists():
                return False
        except OSError:
            return False
        return False

    def verify_envelope(self, target: str, context: dict[str, Any] | None = None) -> bool:
        """Verify envelope probe and execution isolation boundaries.

        Standalone default fails closed: unconfigured envelope verification
        is refused by default.
        """
        return False

    def verify_git_state(self, target: str, context: dict[str, Any] | None = None) -> bool:
        """Verify Git state cleanliness, branch tracking, and commit mutation proof.

        Standalone default fails closed: unconfigured Git-state verification
        is refused by default.
        """
        return False

class DefaultCiReader:
    """Default CI reader without external CLI dependencies, reporting unknown."""

    def get_job_statuses(self, commit_ref: str) -> list[CiJobStatus]:
        return [
            CiJobStatus(
                name="default",
                status="unknown",
                conclusion="unknown",
                url=None,
            )
        ]
