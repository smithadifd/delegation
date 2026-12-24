"""Contract tests for orchestrate public core configuration and adapter protocols."""

from __future__ import annotations

import io
import inspect
import os
from pathlib import Path
from typing import Any

import pytest

from skills.orchestrate.core.adapters import (
    AdapterError,
    CiJobStatus,
    CiReader,
    DefaultCiReader,
    DefaultGuard,
    DefaultReviewLane,
    Guard,
    MarkdownSotAdapter,
    MarkdownTicketAdapter,
    NotificationClass,
    Notifier,
    NotifierError,
    PoolPolicy,
    ReviewLane,
    ReviewResult,
    SingleLanePoolPolicy,
    SotAdapter,
    StdoutNotifier,
    Ticket,
    TicketAdapter,
)
from skills.orchestrate.core.config import (
    DEFAULT_MERGE_POLICY,
    DEFAULT_SCRATCH_ROOT,
    Config,
    ConfigTypeError,
    InvalidEnumValueError,
    MergePolicy,
    UnknownKeyError,
    load_config,
)


# ---------------------------------------------------------------------------
# Test Helpers / Custom Dummy Adapters
# ---------------------------------------------------------------------------

class CustomTicketAdapter:
    def list(self, state: str | None = None) -> list[Ticket]:
        return []

    def get(self, ticket_id: str) -> Ticket | None:
        return None

    def comment(self, ticket_id: str, body: str) -> None:
        pass

    def set_state(self, ticket_id: str, state: str) -> None:
        pass


class CustomSotAdapter:
    def read_contract(self) -> dict[str, Any]:
        return {"custom": True}

    def write_decisions(self, decisions: list[str]) -> None:
        pass

    def checkpoint(self, message: str) -> str:
        return "custom-cp"


class CustomNotifier:
    def __init__(self) -> None:
        self.messages: list[tuple[NotificationClass, str]] = []

    def notify(self, classification: NotificationClass, message: str) -> None:
        self.messages.append((classification, message))


class CustomPoolPolicy:
    builder_providers: list[str] = ["custom-builder"]
    reviewer_providers: list[str] = ["custom-reviewer"]
    concurrency_floors: dict[str, int] = {"builder": 1, "reviewer": 1}

    def acquire_builder(self) -> str:
        return "custom-b"

    def acquire_reviewer(self) -> str:
        return "custom-r"

    def release_builder(self, worker_id: str) -> None:
        pass

    def release_reviewer(self, worker_id: str) -> None:
        pass


class CustomReviewLane:
    name: str = "custom-reviewer"
    fresh_context: bool = True
    read_only: bool = True
    blind_to_peers: bool = True
    command: str = "custom-review-cmd"
    model: str = "custom-model"

    def parse_verdict(self, output: str) -> ReviewResult:
        return ReviewResult(
            lane_name=self.name,
            verdict="pass",
            summary="custom parsed pass",
            findings=[],
            passed=True,
        )

    def run_review(self, target: str, brief: str = "") -> ReviewResult:
        return ReviewResult(
            lane_name=self.name,
            verdict="pass",
            summary="custom pass",
            findings=[],
            passed=True,
        )


class CustomGuard:
    def check_prerequisite(self, operation: str, context: dict[str, Any] | None = None) -> bool:
        return True

    def verify_mutation(self, target: str, context: dict[str, Any] | None = None) -> bool:
        return True

    def verify_confinement(self, target: str, context: dict[str, Any] | None = None) -> bool:
        return True
    def verify_envelope(self, target: str, context: dict[str, Any] | None = None) -> bool:
        return True

    def verify_git_state(self, target: str, context: dict[str, Any] | None = None) -> bool:
        return True


class CustomCiReader:
    def get_job_statuses(self, commit_ref: str) -> list[CiJobStatus]:
        return [CiJobStatus(name="custom-job", status="success", conclusion="success")]


# ---------------------------------------------------------------------------
# Contract Test Cases
# ---------------------------------------------------------------------------

def test_empty_mapping_yields_documented_defaults() -> None:
    """An empty mapping (or None) yields all documented standalone defaults."""
    for empty_input in ({}, None):
        cfg = load_config(empty_input)
        assert isinstance(cfg, Config)

        # 1. scratch_root
        assert cfg.scratch_root == DEFAULT_SCRATCH_ROOT
        assert cfg.scratch_root == "./.orchestrate"

        # 2. ticket_adapter
        assert isinstance(cfg.ticket_adapter, MarkdownTicketAdapter)

        # 3. sot_adapter
        assert isinstance(cfg.sot_adapter, MarkdownSotAdapter)

        # 4. notifier
        assert isinstance(cfg.notifier, StdoutNotifier)

        # 5. pool_policy
        assert isinstance(cfg.pool_policy, SingleLanePoolPolicy)

        # 6. review_lanes
        assert isinstance(cfg.review_lanes, tuple)
        assert len(cfg.review_lanes) == 1
        assert isinstance(cfg.review_lanes[0], DefaultReviewLane)

        # 7. guard
        assert isinstance(cfg.guard, DefaultGuard)
        assert cfg.guard.refuse_destructive is True

        # 8. merge_policy
        assert cfg.merge_policy == DEFAULT_MERGE_POLICY
        assert cfg.merge_policy == MergePolicy.HUMAN

        # 9. ci_reader
        assert isinstance(cfg.ci_reader, DefaultCiReader)


def test_each_key_accepts_valid_override() -> None:
    """Each of the nine configuration keys accepts a valid override."""
    custom_ticket = CustomTicketAdapter()
    custom_sot = CustomSotAdapter()
    custom_notifier = CustomNotifier()
    custom_pool = CustomPoolPolicy()
    custom_lane = CustomReviewLane()
    custom_guard = CustomGuard()
    custom_ci = CustomCiReader()

    overrides = {
        "scratch_root": "/tmp/test-scratch",
        "ticket_adapter": custom_ticket,
        "sot_adapter": custom_sot,
        "notifier": custom_notifier,
        "pool_policy": custom_pool,
        "review_lanes": [custom_lane],
        "guard": custom_guard,
        "merge_policy": "human",
        "ci_reader": custom_ci,
    }

    cfg = load_config(overrides)

    assert cfg.scratch_root == "/tmp/test-scratch"
    assert cfg.ticket_adapter is custom_ticket
    assert cfg.sot_adapter is custom_sot
    assert cfg.notifier is custom_notifier
    assert cfg.pool_policy is custom_pool
    assert cfg.review_lanes == (custom_lane,)
    assert cfg.guard is custom_guard
    assert cfg.merge_policy == MergePolicy.HUMAN
    assert cfg.ci_reader is custom_ci

    # Also test merge_policy overrides as enum and "session"
    assert load_config({"merge_policy": "session"}).merge_policy == MergePolicy.SESSION
    assert load_config({"merge_policy": MergePolicy.RECOMMEND}).merge_policy == MergePolicy.RECOMMEND
    assert load_config({"merge_policy": MergePolicy.HUMAN}).merge_policy == MergePolicy.HUMAN

    # Also test review_lanes as a single ReviewLane instance
    single_lane_cfg = load_config({"review_lanes": custom_lane})
    assert single_lane_cfg.review_lanes == (custom_lane,)


def test_unknown_key_refused_by_name() -> None:
    """Any unrecognized configuration key is rejected by name with UnknownKeyError."""
    with pytest.raises(UnknownKeyError) as exc_info:
        load_config({"unknown_option_key": "some_value"})

    assert exc_info.value.key == "unknown_option_key"
    assert "unknown_option_key" in str(exc_info.value)

    # Test with another distinct key name
    with pytest.raises(UnknownKeyError) as exc_info2:
        load_config({"disallowed_harness_path": "/path"})

    assert exc_info2.value.key == "disallowed_harness_path"
    assert "disallowed_harness_path" in str(exc_info2.value)


def test_invalid_enum_value_refused_by_name() -> None:
    """An invalid enum value for merge_policy is rejected by name with InvalidEnumValueError."""
    with pytest.raises(InvalidEnumValueError) as exc_info:
        load_config({"merge_policy": "auto_merge_everything"})

    assert exc_info.value.key == "merge_policy"
    assert exc_info.value.value == "auto_merge_everything"
    assert "merge_policy" in str(exc_info.value)
    assert "auto_merge_everything" in str(exc_info.value)

    # Test with non-string invalid value
    with pytest.raises(InvalidEnumValueError) as exc_info2:
        load_config({"merge_policy": 999})

    assert exc_info2.value.key == "merge_policy"
    assert exc_info2.value.value == 999


def test_every_adapter_default_satisfies_protocol(tmp_path: Path) -> None:
    """Every adapter default satisfies its Protocol via runtime check and can be exercised."""
    cfg = load_config({})

    # Protocol runtime instance checks
    assert isinstance(cfg.ticket_adapter, TicketAdapter)
    assert isinstance(cfg.sot_adapter, SotAdapter)
    assert isinstance(cfg.notifier, Notifier)
    assert isinstance(cfg.pool_policy, PoolPolicy)
    assert all(isinstance(lane, ReviewLane) for lane in cfg.review_lanes)
    assert isinstance(cfg.guard, Guard)
    assert isinstance(cfg.ci_reader, CiReader)

    # Behavioral execution of default file adapters starts from explicit creation.
    ticket_adapter = MarkdownTicketAdapter(tmp_path / "tickets.md")
    ticket_adapter.create()
    assert ticket_adapter.list() == []
    sot_adapter = MarkdownSotAdapter(tmp_path / "decisions.md")
    sot_adapter.create()
    assert sot_adapter.read_contract()["format"] == "markdown"

    # Behavioral execution of default Notifier
    buf = io.StringIO()
    custom_notifier = StdoutNotifier(stream=buf)
    custom_notifier.notify(NotificationClass.FYI, "Review in progress")
    assert "[FYI] Review in progress\n" in buf.getvalue()

    # Behavioral execution of default PoolPolicy
    builder_id = cfg.pool_policy.acquire_builder()
    assert builder_id == "builder-1"
    reviewer_id = cfg.pool_policy.acquire_reviewer()
    assert reviewer_id == "reviewer-1"
    cfg.pool_policy.release_builder(builder_id)
    cfg.pool_policy.release_reviewer(reviewer_id)

    # Behavioral execution of default ReviewLane
    lane = cfg.review_lanes[0]
    assert lane.name == "default-reviewer"
    assert lane.fresh_context is True
    assert lane.read_only is True
    assert lane.blind_to_peers is True
    verdict = lane.run_review("HEAD", brief="Verify behavioral contract")
    assert isinstance(verdict, ReviewResult)
    assert verdict.passed is False
    assert verdict.verdict == "unavailable"

    # Behavioral execution of default Guard fails closed
    assert cfg.guard.check_prerequisite("git status") is False
    assert cfg.guard.check_prerequisite("rm -rf /") is False
    assert cfg.guard.verify_mutation("HEAD") is False
    assert cfg.guard.verify_confinement("HEAD") is False
    assert cfg.guard.verify_envelope("HEAD") is False
    assert cfg.guard.verify_git_state("HEAD") is False
    # Behavioral execution of default CiReader
    job_statuses = cfg.ci_reader.get_job_statuses("HEAD")
    assert isinstance(job_statuses, list)
    assert len(job_statuses) == 1
    assert isinstance(job_statuses[0], CiJobStatus)
    assert job_statuses[0].status == "unknown"


def test_type_validation_rejects_incompatible_types() -> None:
    """Invalid types for configuration keys raise ConfigTypeError."""
    with pytest.raises(ConfigTypeError):
        load_config("not a mapping")  # type: ignore

    with pytest.raises(ConfigTypeError):
        load_config({"scratch_root": 12345})

    with pytest.raises(ConfigTypeError):
        load_config({"ticket_adapter": "not an adapter"})

    with pytest.raises(ConfigTypeError):
        load_config({"sot_adapter": "not an adapter"})

    with pytest.raises(ConfigTypeError):
        load_config({"notifier": "not an adapter"})

    with pytest.raises(ConfigTypeError):
        load_config({"pool_policy": "not a policy"})

    with pytest.raises(ConfigTypeError):
        load_config({"review_lanes": "not a lane"})

    with pytest.raises(ConfigTypeError):
        load_config({"review_lanes": []})  # empty sequence

    with pytest.raises(ConfigTypeError):
        load_config({"guard": "not a guard"})

    with pytest.raises(ConfigTypeError):
        load_config({"ci_reader": "not a ci reader"})

def test_scratch_root_tilde_expansion() -> None:
    """Tilde in scratch_root override is expanded to the user home directory."""
    cfg = load_config({"scratch_root": "~/custom_scratch"})
    expected = os.path.expanduser("~/custom_scratch")
    assert cfg.scratch_root == expected

    cfg_rel = load_config({"scratch_root": "./local_scratch"})
    assert cfg_rel.scratch_root == "./local_scratch"


def test_default_review_lane_never_yields_pass() -> None:
    """DefaultReviewLane never yields pass for any input and indicates unavailable."""
    lane = DefaultReviewLane()
    inputs = [
        ("HEAD", "adversarial review"),
        ("", ""),
        ("/definitely/missing/ed17-target", "probe target"),
        ("refs/heads/feature", "feature review"),
    ]
    for target, brief in inputs:
        res = lane.run_review(target, brief=brief)
        assert isinstance(res, ReviewResult)
        assert res.passed is False
        assert res.verdict != "pass"
        assert res.verdict == "unavailable"
        assert "configured" in res.summary.lower()
        assert len(res.findings) > 0

    parse_res = lane.parse_verdict("VERDICT: PASS\npassed: true")
    assert isinstance(parse_res, ReviewResult)
    assert parse_res.passed is False
    assert parse_res.verdict != "pass"
    assert parse_res.verdict == "unavailable"


def test_default_guard_fails_closed() -> None:
    """DefaultGuard fails closed for destructive, mutation, confinement, envelope, and git checks."""
    guard = DefaultGuard(refuse_destructive=True)

    # Destructive operations refused
    assert guard.check_prerequisite("truncate -s 0 file") is False
    assert guard.check_prerequisite("shred /path/to/file") is False
    assert guard.check_prerequisite("sudo reboot") is False
    assert guard.check_prerequisite("rm -rf /") is False
    assert guard.check_prerequisite("dd if=/dev/zero of=disk") is False

    # Unrecognised and harmless-looking operations refused without configured rules
    assert guard.check_prerequisite("git status") is False
    assert guard.check_prerequisite("arbitrary_unknown_cmd") is False

    # Missing target refused
    assert guard.verify_mutation("/definitely/missing/ed17-target") is False
    assert guard.verify_mutation("") is False
    assert guard.verify_confinement("/definitely/missing/ed17-target") is False
    assert guard.verify_confinement("") is False

    # Existing target refused without configured verification rules
    assert guard.verify_mutation(".") is False
    assert guard.verify_confinement(".") is False
    assert guard.verify_envelope(".") is False
    assert guard.verify_git_state(".") is False


def test_ticket_newline_contract(tmp_path: Path) -> None:
    """Ticket fields fail closed while opaque bodies preserve every newline byte."""
    bodies = {
        "crlf": "a\r\nb",
        "lone-cr": "a\rb",
        "only-crlf": "\r\n",
        "only-cr": "\r",
        "ending-cr": "body ending in CR\r",
        "comments-line": "x\nComments: []\ny",
        "comments-ending": 'x\nComments: ["z"]',
        "comments-line-crlf": "x\r\nComments: []\r\ny",
        "comments-ending-crlf": 'x\r\nComments: ["z"]',
    }
    path = tmp_path / "newline-tickets.md"
    adapter = MarkdownTicketAdapter(path)
    adapter.create(
        [
            Ticket(id=ticket_id, title=f"Ticket {ticket_id}", body=body)
            for ticket_id, body in bodies.items()
        ]
    )

    for ticket_id, body in bodies.items():
        try:
            ticket = adapter.get(ticket_id)
        except AdapterError as exc:
            pytest.fail(f"{ticket_id} body must remain readable after create: {exc}", pytrace=False)
        assert ticket is not None
        assert ticket.body == body, f"{ticket_id} body changed on initial read"

    comment = "comment with CRLF\r\nand lone CR\rtail"
    adapter.comment("comments-line", comment)
    after_comment_bytes = path.read_bytes()
    for ticket_id, body in bodies.items():
        body_record = (
            f"Body-Characters: {len(body)}\n\n".encode("utf-8")
            + body.encode("utf-8")
            + b"\nComments: "
        )
        assert body_record in after_comment_bytes, (
            f"{ticket_id} body bytes changed during comment rewrite"
        )

    adapter.set_state("crlf", "closed")
    stored_bytes = path.read_bytes()
    for ticket_id, body in bodies.items():
        try:
            ticket = adapter.get(ticket_id)
        except AdapterError as exc:
            pytest.fail(f"{ticket_id} body must remain readable after rewrites: {exc}", pytrace=False)
        assert ticket is not None
        assert ticket.body == body, f"{ticket_id} body changed after rewrites"
        assert ticket.state == ("closed" if ticket_id == "crlf" else "open")
        expected_comments = [comment] if ticket_id == "comments-line" else None
        assert ticket.metadata.get("comments") == expected_comments
        body_record = (
            f"Body-Characters: {len(body)}\n\n".encode("utf-8")
            + body.encode("utf-8")
            + b"\nComments: "
        )
        assert body_record in stored_bytes, f"{ticket_id} body bytes changed on disk"

    invalid_fields = {
        "id": Ticket(id="bad\rid", title="title", body="body"),
        "title": Ticket(id="bad-title", title="bad\rtitle", body="body"),
        "state": Ticket(id="bad-state", title="title", body="body", state="bad\rstate"),
    }
    for field_name, ticket in invalid_fields.items():
        with pytest.raises(AdapterError) as exc_info:
            MarkdownTicketAdapter(tmp_path / f"invalid-{field_name}.md").create([ticket])
        assert field_name in str(exc_info.value).lower()

    with pytest.raises(AdapterError) as exc_info:
        adapter.set_state("crlf", "closed\ragain")
    assert "state" in str(exc_info.value).lower()

    parsed_fields = {
        "ticket id": ("bad\rid", "title", "open"),
        "title": ("valid-title", "bad\rtitle", "open"),
        "state": ("valid-state", "title", "bad\rstate"),
    }
    for field_name, (ticket_id, title, state) in parsed_fields.items():
        edited_path = tmp_path / f"edited-{field_name.replace(' ', '-')}.md"
        edited_path.write_bytes(
            (
                f"# Ticket: {ticket_id}\n"
                f"Title: {title}\n"
                f"State: {state}\n"
                "Body-Characters: 4\n\n"
                "body\n"
                "Comments: []\n"
            ).encode("utf-8")
        )
        with pytest.raises(AdapterError) as exc_info:
            MarkdownTicketAdapter(edited_path).list()
        error = str(exc_info.value)
        assert str(edited_path) in error
        assert field_name in error.lower()

    crlf_path = tmp_path / "hand-edited-crlf.md"
    crlf_path.write_bytes(
        b"# Ticket: hand-edited\r\n"
        b"Title: title\r\n"
        b"State: open\r\n"
        b"Body-Characters: 4\r\n"
        b"\r\n"
        b"body\r\n"
        b"Comments: []\r\n"
    )
    with pytest.raises(AdapterError) as exc_info:
        MarkdownTicketAdapter(crlf_path).list()
    assert str(crlf_path) in str(exc_info.value)
    assert "ticket id" in str(exc_info.value).lower()


def test_sot_unicode_separator_contract(tmp_path: Path) -> None:
    """SoT rows split only on structural LF and preserve JSON string values."""
    separators = {
        "cr": "\r",
        "crlf": "\r\n",
        "line-separator": "\u2028",
        "paragraph-separator": "\u2029",
        "next-line": "\u0085",
        "vertical-tab": "\v",
        "form-feed": "\f",
    }
    decisions = [f"decision {name}: left{separator}right" for name, separator in separators.items()]
    checkpoint_messages = [
        f"checkpoint {name}: left{separator}right" for name, separator in separators.items()
    ]

    path = tmp_path / "separator-decisions.md"
    adapter = MarkdownSotAdapter(path)
    adapter.create()
    try:
        adapter.write_decisions(decisions)
        for message in checkpoint_messages:
            adapter.checkpoint(message)
        contract = adapter.read_contract()
    except AdapterError as exc:
        pytest.fail(f"SoT separators must remain readable after writes: {exc}", pytrace=False)
    expected_checkpoints = [
        f"cp-{index}: {message}" for index, message in enumerate(checkpoint_messages, start=1)
    ]
    assert contract["decisions"] == decisions, "decision separators changed on initial read"
    assert contract["checkpoints"] == expected_checkpoints, "checkpoint separators changed on initial read"

    try:
        adapter.write_decisions(["later decision"])
        adapter.checkpoint("later checkpoint")
        rewritten_contract = adapter.read_contract()
    except AdapterError as exc:
        pytest.fail(f"SoT separators must remain readable after later writes: {exc}", pytrace=False)
    assert rewritten_contract["decisions"] == [
        *decisions,
        "later decision",
    ], "earlier decisions changed after a later write"
    assert rewritten_contract["checkpoints"] == [
        *expected_checkpoints,
        "cp-8: later checkpoint",
    ], "earlier checkpoints changed after a later write"


def test_markdown_adapters_round_trip_through_file(tmp_path: Path) -> None:
    """Markdown adapters preserve durable values through public mutations."""
    ticket_path = tmp_path / "test_tickets.md"
    original_body = (
        "Work brief for testing public ticket adapter.\n"
        "## Comments\n"
        "This heading and the text after it are body data.\n"
        "### Any heading-shaped line survives too."
    )
    adapter = MarkdownTicketAdapter(path=ticket_path)
    adapter.create(
        [
            Ticket(
                id="ED17-1",
                title="Implement Public Core Seams",
                state="open",
                body=original_body,
                metadata={"comments": ["Initial intake comment"]},
            )
        ]
    )

    tickets = adapter.list()
    assert len(tickets) == 1
    ticket = tickets[0]
    assert ticket.id == "ED17-1"
    assert ticket.title == "Implement Public Core Seams"
    assert ticket.state == "open"
    assert ticket.body == original_body
    assert ticket.metadata.get("comments") == ["Initial intake comment"]

    adapter.comment("ED17-1", "Added progress update\nwith a second line")
    assert adapter.get("ED17-1").body == original_body  # type: ignore[union-attr]
    adapter.set_state("ED17-1", "closed")

    fresh_adapter = MarkdownTicketAdapter(path=ticket_path)
    fresh_ticket = fresh_adapter.get("ED17-1")
    assert fresh_ticket is not None
    assert fresh_ticket.state == "closed"
    assert fresh_ticket.body == original_body
    assert fresh_ticket.metadata.get("comments") == [
        "Initial intake comment",
        "Added progress update\nwith a second line",
    ]
    assert original_body in ticket_path.read_text(encoding="utf-8")
    assert len(fresh_adapter.list(state="closed")) == 1
    assert len(fresh_adapter.list(state="open")) == 0

    sot_path = tmp_path / "test_decisions.md"
    sot = MarkdownSotAdapter(path=sot_path)
    sot.create()
    sot.write_decisions(["D1: Standalone defaults fail closed", "D2: Real file round trip"])
    checkpoint = sot.checkpoint("Empirical review milestone")
    assert checkpoint == "cp-1"

    fresh_sot = MarkdownSotAdapter(path=sot_path)
    contract = fresh_sot.read_contract()
    assert contract["format"] == "markdown"
    assert contract["path"] == str(sot_path)
    assert "D1: Standalone defaults fail closed" in contract["decisions"]
    assert "D2: Real file round trip" in contract["decisions"]
    assert any("Empirical review milestone" in item for item in contract["checkpoints"])



@pytest.mark.parametrize(
    ("filename", "adapter_type", "entrypoint"),
    [
        ("missing-tickets.md", MarkdownTicketAdapter, "list"),
        ("missing-sot.md", MarkdownSotAdapter, "read_contract"),
    ],
)
def test_markdown_adapters_refuse_missing_files_by_name(
    tmp_path: Path, filename: str, adapter_type: type[Any], entrypoint: str
) -> None:
    path = tmp_path / filename
    adapter = adapter_type(path)
    with pytest.raises(AdapterError) as exc_info:
        getattr(adapter, entrypoint)()
    assert str(path) in str(exc_info.value)
    assert "missing" in str(exc_info.value).lower()


@pytest.mark.parametrize(
    ("filename", "adapter_type", "entrypoint"),
    [
        ("notes-tickets.md", MarkdownTicketAdapter, "list"),
        ("notes-sot.md", MarkdownSotAdapter, "read_contract"),
    ],
)
def test_markdown_adapters_refuse_preamble_only_files(
    tmp_path: Path, filename: str, adapter_type: type[Any], entrypoint: str
) -> None:
    path = tmp_path / filename
    path.write_text("# Notes\n- This must not become stored data.\n", encoding="utf-8")
    adapter = adapter_type(path)
    with pytest.raises(AdapterError) as exc_info:
        getattr(adapter, entrypoint)()
    assert str(path) in str(exc_info.value)
    assert "malformed" in str(exc_info.value).lower()


@pytest.mark.parametrize(
    ("filename", "adapter_type", "entrypoint"),
    [
        ("binary-tickets.md", MarkdownTicketAdapter, "list"),
        ("binary-sot.md", MarkdownSotAdapter, "read_contract"),
    ],
)
def test_markdown_adapters_wrap_non_utf8_errors(
    tmp_path: Path, filename: str, adapter_type: type[Any], entrypoint: str
) -> None:
    path = tmp_path / filename
    path.write_bytes(b"\xff\xfe")
    adapter = adapter_type(path)
    with pytest.raises(AdapterError) as exc_info:
        getattr(adapter, entrypoint)()
    assert str(path) in str(exc_info.value)
    assert "UTF-8" in str(exc_info.value)
    assert not isinstance(exc_info.value, UnicodeDecodeError)


def test_markdown_ticket_adapter_refuses_duplicate_ids(tmp_path: Path) -> None:
    path = tmp_path / "duplicate-tickets.md"
    adapter = MarkdownTicketAdapter(path)
    adapter.create(
        [
            Ticket(id="ED17-1", title="One", body="first"),
            Ticket(id="ED17-2", title="Two", body="second"),
        ]
    )
    path.write_text(
        path.read_text(encoding="utf-8").replace("# Ticket: ED17-2", "# Ticket: ED17-1"),
        encoding="utf-8",
    )

    with pytest.raises(AdapterError) as exc_info:
        adapter.list()
    assert str(path) in str(exc_info.value)
    assert "duplicate ticket id 'ED17-1'" in str(exc_info.value)


def test_markdown_sot_adapter_refuses_undefined_headings(tmp_path: Path) -> None:
    path = tmp_path / "undefined-sot.md"
    path.write_text(
        "# State of Truth\n\n## Decisions\n\n## Notes\n- \"not a defined row\"\n\n## Checkpoints\n",
        encoding="utf-8",
    )
    with pytest.raises(AdapterError) as exc_info:
        MarkdownSotAdapter(path).read_contract()
    assert str(path) in str(exc_info.value)
    assert "undefined heading" in str(exc_info.value)


def test_notification_classes_reach_notifier_distinctly_and_are_required() -> None:
    parameter = inspect.signature(StdoutNotifier.notify).parameters["classification"]
    assert parameter.default is inspect.Parameter.empty

    stream = io.StringIO()
    notifier = StdoutNotifier(stream)
    notifier.notify(NotificationClass.BLOCKING, "operator action needed")
    notifier.notify(NotificationClass.FYI, "review started")
    assert stream.getvalue() == "[BLOCKING] operator action needed\n[FYI] review started\n"
    with pytest.raises(NotifierError):
        notifier.notify("fyi", "untyped")  # type: ignore[arg-type]


def test_review_result_defaults_to_not_passed() -> None:
    result = ReviewResult(lane_name="review", verdict="failure", summary="found a defect")
    assert result.passed is False

def test_protocols_expose_required_design_capabilities() -> None:
    """Each Protocol exposes the methods and attributes required by the design spike."""
    # PoolPolicy: ordered providers and concurrency floors
    assert hasattr(PoolPolicy, "acquire_builder")
    assert hasattr(PoolPolicy, "acquire_reviewer")
    assert hasattr(PoolPolicy, "release_builder")
    assert hasattr(PoolPolicy, "release_reviewer")
    default_pool = SingleLanePoolPolicy()
    assert isinstance(default_pool, PoolPolicy)
    assert hasattr(default_pool, "builder_providers")
    assert hasattr(default_pool, "reviewer_providers")
    assert hasattr(default_pool, "concurrency_floors")
    assert default_pool.builder_providers == ["default-builder"]
    assert default_pool.reviewer_providers == ["default-reviewer"]
    assert default_pool.concurrency_floors == {"builder": 1, "reviewer": 1}

    # ReviewLane: command/model/verdict-parser surface
    assert hasattr(ReviewLane, "run_review")
    assert hasattr(ReviewLane, "parse_verdict")
    default_lane = DefaultReviewLane()
    assert isinstance(default_lane, ReviewLane)
    assert hasattr(default_lane, "command")
    assert hasattr(default_lane, "model")
    assert hasattr(default_lane, "parse_verdict")

    # Guard: envelope / git-state verification seams
    assert hasattr(Guard, "check_prerequisite")
    assert hasattr(Guard, "verify_mutation")
    assert hasattr(Guard, "verify_confinement")
    assert hasattr(Guard, "verify_envelope")
    assert hasattr(Guard, "verify_git_state")
    default_guard = DefaultGuard()
    assert isinstance(default_guard, Guard)
