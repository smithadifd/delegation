"""The broker's copy of the question socket's neutral core does not drift."""

import ast
import importlib.util
from itertools import zip_longest
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_lib" / "tests"))
# `socket` is a fixture: the broker cases below take it by name.
from test_question_socket import (  # noqa: E402
    ADAPTER_DIFFERS, SOCKET, _top_level_bindings, _top_level_statements, socket,
)

# These are exhaustive, disjoint ownership lists, not wildcard exclusions.
SOCKET_ONLY = {
    "importlib", "_subprocess", "_sys", "Path",
    "_TEXT", "_ID", "_TIME", "_OPTION", "_PROBLEM", "_QUESTION", "_OPENED",
    "_ANSWER", "_QUESTION_REF", "_REPORT", "_DELIVERY", "_RENDERED", "_DELIVERY_STATUS",
    "_CHECKPOINT", "SocketError", "MintFailed", "check_rendered", "check_delivery_status",
    "_check", "check_question", "check_opened", "check_answer", "check_checkpoint",
    "check_read_request", "check_report", "check_delivery", "check_open_result",
    "answer_record", "_load_file", "EmptyAdapter", "load_adapter", "retain_question",
    "park_question", "report", "render", "status", "checkpoint_question_id",
}
BROKER_ONLY = {
    "argparse", "hashlib", "subprocess", "sys",
    "EXIT_ACTED", "EXIT_USAGE", "EXIT_REFUSED", "EXIT_YIELDED",
    "EXIT_PARKED", "EXIT_BREAKER", "EXIT_PAYLOAD_FAILED",
    "DEFAULT_CHAIN_CAP", "DEFAULT_LEASE_SECS",
    "CONSUMERS", "REFUSED_KICKOFF_TYPES",
    "Envelope", "Outcome", "armed_dir", "ready_dir",
    "claimed_dir", "kickoff", "ready_kickoff", "_replace_json",
    "ReadySnapshot", "_record_identity", "snapshot_ready", "read_ready",
    "_claim_move", "claim_ready", "read_answer", "codec_call",
    "stamp_receipt_payload", "command_payload",
    "record_alert", "run_once", "_load_elicitation", "_cli_claim_ready",
    "_claim_ready_resolved", "_default_root", "_env_float", "main",
    "_importlib_util", "_load_question_socket", "_socket",
}
BROKER_ONLY_STATEMENTS = {'if __name__ == "__main__":\n    sys.exit(main())'}


def test_neutral_core_does_not_drift():
    socket = _top_level_bindings(SOCKET)
    broker = _top_level_bindings(REPO / "launchd-kit" / "continuation.py")
    assert set(socket) - set(broker) == SOCKET_ONLY, \
        f"socket-only names: {sorted(set(socket) ^ (set(broker) - BROKER_ONLY))}"
    assert set(broker) - set(socket) == BROKER_ONLY, \
        f"broker-only names: {sorted(set(broker) ^ (set(socket) - SOCKET_ONLY))}"
    shared = set(socket) & set(broker)
    assert [name for name in socket if name in shared] == \
        [name for name in broker if name in shared], "shared binding order differs"
    for name in sorted(shared - {ADAPTER_DIFFERS, "FORBIDDEN_MODEL_MARKS"}):
        socket_node, socket_text = socket[name]
        broker_node, broker_text = broker[name]
        assert socket_text == broker_text, f"neutral core differs: {name}"
        if isinstance(socket_node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert ast.get_docstring(socket_node, clean=False) == \
                ast.get_docstring(broker_node, clean=False), f"docstring differs: {name}"

    # The broker delegates neutral state filtering to the socket; only the
    # declared adapter can enumerate transport answers.
    socket_node, socket_text = socket[ADAPTER_DIFFERS]
    broker_node, broker_text = broker[ADAPTER_DIFFERS]
    assert [arg.arg for arg in socket_node.args.args] == \
        ["root", "landed_answer", "include_parked"], "pending_asks: predicate signature differs"
    assert [arg.arg for arg in broker_node.args.args] == \
        ["root", "include_parked"], "pending_asks: broker signature differs"
    assert broker_text[-1] == '''def pending_asks(root, include_parked=False):
    """List landed answers through the declared adapter; state remains local."""
    adapter = _socket.load_adapter(continuation_root=root)
    landed = _socket._check(
        adapter.pending(include_parked=True) if include_parked else adapter.pending(),
        ("array", _socket._ID), "pending")
    return _socket.pending_asks(root, set(landed).__contains__, include_parked=include_parked)'''
    module = cont.__wrapped__()
    assert module.FORBIDDEN_MODEL_MARKS is module._socket.FORBIDDEN_MODEL_MARKS

    socket_statements = _top_level_statements(SOCKET, socket, SOCKET_ONLY)
    broker_statements = _top_level_statements(
        REPO / "launchd-kit" / "continuation.py", broker, BROKER_ONLY,
        BROKER_ONLY_STATEMENTS,
    )
    for index, (socket_statement, broker_statement) in enumerate(
            zip_longest(socket_statements, broker_statements), 1):
        assert socket_statement == broker_statement, \
            f"top-level statement {index} differs: socket={socket_statement!r}; broker={broker_statement!r}"


@pytest.fixture
def cont():
    spec = importlib.util.spec_from_file_location(
        "question_socket_test_continuation", REPO / "launchd-kit/continuation.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_continuation_preserves_exports(cont):
    assert callable(cont.pending_asks)


@pytest.mark.parametrize("module_name", ["broker"])
def test_registration_marks_are_required_without_default(socket, cont, module_name):
    import inspect

    module = cont
    parameter = inspect.signature(module.validate_registration_fields).parameters["forbidden_model_marks"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty
    with pytest.raises(TypeError):
        module.validate_registration_fields({})


@pytest.mark.parametrize("module_name", ["broker"])
def test_registration_callers_pass_existing_marks(socket, cont, module_name):
    module = cont
    refusal = module.validate_registration_fields(
        dict(allowed_verbs=["stamp-receipt"], model="claude-fable-5"),
        forbidden_model_marks=socket.FORBIDDEN_MODEL_MARKS)
    assert refusal.code == "model_forbidden"


@pytest.mark.parametrize("module_name", ["broker"])
def test_registration_without_question_id_defaults_to_ask_id(socket, cont, tmp_path, module_name):
    module = cont
    ask_id = "11111111-2222-4333-8444-555555555555"
    fields = dict(ask_id=ask_id, row_key="ASK1", repo="toolkit", cwd=str(tmp_path),
                  session_id="test-session", expires_at="2026-11-30T12:00:00Z",
                  allowed_verbs=["sot-decision"], model="claude-sonnet-5-5",
                  created_at="2026-11-29T12:00:00Z")
    path = Path(module.write_registration(str(tmp_path), fields))
    import json
    record = json.loads(path.read_text())["registration"]
    assert set(record) == {"askId", "rowKey", "repo", "cwd", "sessionId", "expiresAt",
                           "allowedVerbs", "model", "createdAt", "harness"}
    registration = module.load_registration(str(tmp_path), ask_id, 0)
    assert isinstance(registration, module.Registration), registration
    assert registration.question_id == ask_id, "missing questionId must default to the ask id"


@pytest.mark.parametrize("module_name", ["broker"])
@pytest.mark.parametrize("question_id", [None, "", 7, False])
def test_registration_invalid_question_id_keeps_malformed_refusal(
        socket, cont, tmp_path, module_name, question_id):
    import json

    module = cont
    ask_id = "11111111-2222-4333-8444-555555555555"
    fields = dict(ask_id=ask_id, row_key="ASK1", repo="toolkit", cwd=str(tmp_path),
                  session_id="test-session", expires_at="2026-11-30T12:00:00Z",
                  allowed_verbs=["sot-decision"], model="claude-sonnet-5-5")
    path = Path(module.write_registration(str(tmp_path), fields))
    record = json.loads(path.read_text())
    record["registration"]["questionId"] = question_id
    path.write_text(json.dumps(record))
    refusal = module.load_registration(str(tmp_path), ask_id, 0)
    assert isinstance(refusal, module.Refusal), refusal
    assert refusal.code == "registration_malformed"
    assert "questionId must be a nonempty string" in refusal.message
