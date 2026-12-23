"""Standalone continuation cores stay text-identical outside their adapters."""

import ast
import importlib.util
from itertools import zip_longest
from pathlib import Path
from textwrap import indent
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parents[3]
SOCKET = REPO / "skills" / "_lib" / "question_socket.py"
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
ADAPTER_DIFFERS = "pending_asks"
# Module documentation and the checked adapter legitimately differ.
STATEMENT_DIFFERS = {"module docstring", ADAPTER_DIFFERS, "FORBIDDEN_MODEL_MARKS"}
BROKER_ONLY_STATEMENTS = {'if __name__ == "__main__":\n    sys.exit(main())'}


def _top_level_bindings(path):
    source = path.read_text()
    bindings = {}
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.asname or (
                alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name
            ) for alias in node.names]
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [part.id for target in targets for part in ast.walk(target)
                     if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store)]
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.AsyncFor,
                               ast.AsyncWith, ast.While, ast.Match)):
            names = []
            for part in ast.walk(node):
                if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store):
                    names.append(part.id)
                elif isinstance(part, (ast.Import, ast.ImportFrom)):
                    names.extend(alias.asname or (
                        alias.name.split(".")[0] if isinstance(part, ast.Import) else alias.name
                    ) for alias in part.names)
                elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.append(part.name)
            # Multiple writes within one statement still bind that statement once.
            names = list(dict.fromkeys(names))
        else:
            continue
        segments = [ast.get_source_segment(source, decorator)
                    for decorator in getattr(node, "decorator_list", [])]
        segments.append(ast.get_source_segment(source, node))
        for name in names:
            assert name not in bindings, f"{path.name}: duplicate top-level binding: {name}"
            bindings[name] = (node, segments)
    return bindings


def _top_level_statements(path, bindings, excluded_names, excluded_statements=()):
    source = path.read_text()
    bound_names = {}
    for name, (node, _) in bindings.items():
        position = (node.lineno, node.col_offset, node.end_lineno, node.end_col_offset)
        bound_names.setdefault(position, set()).add(name)
    statements = []
    for index, node in enumerate(ast.parse(source).body):
        text = ast.get_source_segment(source, node)
        position = (node.lineno, node.col_offset, node.end_lineno, node.end_col_offset)
        names = bound_names.get(position, set())
        if index == 0 and isinstance(node, ast.Expr) and \
                isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            names = {"module docstring"}
        if names and names <= excluded_names | STATEMENT_DIFFERS:
            continue
        if text in excluded_statements:
            continue
        decorators = [ast.get_source_segment(source, decorator)
                      for decorator in getattr(node, "decorator_list", [])]
        statements.append((type(node).__name__, decorators, text))
    return statements


@pytest.mark.parametrize("template, indentation", [
    pytest.param("if condition:\n{body}", "    ", id="if"),
    pytest.param("try:\n{body}except Exception:\n    pass\n", "    ", id="try"),
    pytest.param("with context():\n{body}", "    ", id="with"),
    pytest.param("for ALLOWED_VERBS in values:\n{body}", "    ", id="for"),
    pytest.param("async for ALLOWED_VERBS in values:\n{body}", "    ", id="async-for"),
    pytest.param("async with context():\n{body}", "    ", id="async-with"),
    pytest.param("while condition:\n{body}", "    ", id="while"),
    pytest.param("match value:\n    case _:\n{body}", "        ", id="match"),
])
def test_top_level_compound_bindings(tmp_path, template, indentation):
    body = (
        'ALLOWED_VERBS = frozenset()\n'
        'ALLOWED_VERBS |= {"merge"}\n'
        'import os.path\n'
        'import errno as errors\n'
        'from pathlib import Path\n'
        'from sys import version as python_version\n'
        'def helper():\n    pass\n'
        'async def async_helper():\n    pass\n'
        'class Helper:\n    pass\n'
    )
    statement = template.format(body=indent(body, indentation)).rstrip()
    module = tmp_path / "compound.py"
    module.write_text('"""Module docstring."""\n' + statement + '\nnotify()\n')

    bindings = _top_level_bindings(module)
    expected = {
        "ALLOWED_VERBS", "os", "errors", "Path", "python_version",
        "helper", "async_helper", "Helper",
    }
    assert set(bindings) == expected, "compound statement bindings missing or unexpected"
    for name, (node, segments) in bindings.items():
        assert type(node) is type(ast.parse(statement).body[0]), \
            f"{name}: binding must belong to the outer compound statement"
        assert segments == [statement], f"{name}: compound source text differs"


@pytest.mark.parametrize("statement", [
    'if condition:\n    ALLOWED_VERBS = {"merge"}\n',
    'try:\n    ALLOWED_VERBS = {"merge"}\nexcept Exception:\n    pass\n',
], ids=["if", "try"])
def test_top_level_compound_rebinding_is_duplicate(tmp_path, statement):
    module = tmp_path / "duplicate.py"
    module.write_text("ALLOWED_VERBS = frozenset()\n" + statement)

    with pytest.raises(AssertionError, match=(
        "duplicate.py: duplicate top-level binding: ALLOWED_VERBS"
    )):
        _top_level_bindings(module)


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


@pytest.mark.parametrize("module_name", ["socket", "broker"])
def test_registration_marks_are_required_without_default(socket, cont, module_name):
    import inspect

    module = socket if module_name == "socket" else cont
    parameter = inspect.signature(module.validate_registration_fields).parameters["forbidden_model_marks"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty
    with pytest.raises(TypeError):
        module.validate_registration_fields({})


@pytest.mark.parametrize("module_name", ["socket", "broker"])
def test_registration_callers_pass_existing_marks(socket, cont, module_name):
    module = socket if module_name == "socket" else cont
    refusal = module.validate_registration_fields(
        dict(allowed_verbs=["stamp-receipt"], model="claude-fable-5"),
        forbidden_model_marks=socket.FORBIDDEN_MODEL_MARKS)
    assert refusal.code == "model_forbidden"


def test_pending_asks_uses_landed_answer_predicate(tmp_path):
    spec = importlib.util.spec_from_file_location("question_socket_predicate_test", SOCKET)
    socket = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = socket
    spec.loader.exec_module(socket)
    directory = Path(socket.registrations_dir(tmp_path))
    directory.mkdir(mode=0o700)
    ids = ["%08d-0000-0000-0000-000000000000" % n for n in (1, 2)]
    for ask_id in ids:
        (directory / (ask_id + ".json")).touch(mode=0o600)
    seen = []

    def landed(ask_id):
        seen.append(ask_id)
        return ask_id != ids[1]

    assert socket.pending_asks(tmp_path, landed) == [ids[0]], \
        "landed-answer predicate ignored"
    assert seen == ids, "predicate must receive each registered id"


@pytest.fixture
def socket(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for module in tuple(sys.modules.values()):
        existing = getattr(module, "__file__", None)
        if existing and Path(existing).resolve() == SOCKET:
            return module
    spec = importlib.util.spec_from_file_location("question_socket_test", SOCKET)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("module_name", ["socket", "broker"])
def test_registration_without_question_id_defaults_to_ask_id(socket, cont, tmp_path, module_name):
    module = socket if module_name == "socket" else cont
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


@pytest.mark.parametrize("module_name", ["socket", "broker"])
@pytest.mark.parametrize("question_id", [None, "", 7, False])
def test_registration_invalid_question_id_keeps_malformed_refusal(
        socket, cont, tmp_path, module_name, question_id):
    import json

    module = socket if module_name == "socket" else cont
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


def test_ask_without_declaration_records_and_blocks_without_node(tmp_path):
    import json
    import os

    home = tmp_path / "home"
    home.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    node = bin_dir / "node"
    node.write_text("#!/bin/sh\nprintf 'NODE RAN\\n' >&2\nexit 99\n")
    node.chmod(0o700)
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(config),
               PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
               LEDGER_HARNESS="test", LEDGER_AGENT="test")
    db = tmp_path / "ledger.db"
    ledger = [sys.executable, str(REPO / "scripts/ledger"), "--json", "--db", str(db)]
    created = subprocess.run(
        [*ledger, "new", "--type=ticket", "--id=ASK1", "--title=Question socket"],
        env=env, capture_output=True, text=True)
    assert created.returncode == 0, created.stdout + created.stderr
    root = tmp_path / "continuations"
    command = [
        sys.executable, str(REPO / "skills/orchestrate/mid_wave_ask.py"), "mint",
        "--row-key", "ASK1", "--item-id", "ASK1", "--scope", "the caller",
        "--question", "Which caller should ship?",
        "--option", "keep-both|Keep both signatures", "--recommend", "keep-both",
        "--row-default", "hold the row", "--repo", "toolkit", "--cwd", str(tmp_path),
        "--session-id", "test-session", "--model", "claude-sonnet-5-5",
        "--verb", "sot-decision", "--db", str(db), "--harness", "test",
        "--agent", "test", "--continuation-root", str(root),
    ]
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[0].startswith(
        "Question recorded in the ledger; nothing was sent.")
    assert "NODE RAN" not in result.stderr
    assert "binding until" not in result.stdout
    exported = subprocess.run([*ledger, "export-item", "ASK1"], env=env,
                              capture_output=True, text=True)
    assert exported.returncode == 0, exported.stdout + exported.stderr
    events = json.loads(exported.stdout)["data"]["events"]
    asked = [e for e in events if e["kind"] == "decision.asked"]
    assert len(asked) == 1
    question_id = asked[0]["payload"]["question_id"]
    blocked = [e for e in events if e["kind"] == "item.state"]
    assert blocked[-1]["payload"]["blocked_by"] == [question_id]
    assert not (root / "registrations").exists()


def question_value():
    return dict(
        version=1, question_id="11111111-2222-4333-8444-555555555555",
        item_id="ASK1", row_key="ASK1", question="Which caller should ship?",
        scope="the caller", options=[
            dict(key="keep-both", label="Keep both signatures (Recommended)",
                 detail=None, recommended=True),
            dict(key="park-it", label="Park it", detail=None, recommended=False)],
        row_default="hold the row", repo="toolkit", cwd="/tmp", session_id="test-session",
        model="claude-sonnet-5-5", allowed_verbs=["sot-decision"],
        ttl_seconds=86400, default_option_key="park-it")


@pytest.mark.parametrize("change,field", [
    (lambda q: q.pop("scope"), "Question.scope"),
    (lambda q: q.update(extra=True), "Question.extra"),
    (lambda q: q.update(version=True), "Question.version"),
    (lambda q: q.update(version=2), "Question.version"),
    (lambda q: q.update(question=[]), "Question.question"),
    (lambda q: q.update(item_id=""), "Question.item_id"),
    (lambda q: q.update(options={}), "Question.options"),
    (lambda q: q["options"][0].pop("detail"), "Question.options[0].detail"),
    (lambda q: q["options"][0].update(recommended=1), "Question.options[0].recommended"),
    (lambda q: q["options"][0].update(extra=False), "Question.options[0].extra"),
    (lambda q: q.update(ttl_seconds=True), "Question.ttl_seconds"),
])
def test_question_values_refuse_near_misses_by_field(socket, change, field):
    value = question_value()
    change(value)
    with pytest.raises(socket.SocketError) as caught:
        socket.check_question(value)
    assert caught.value.field == field


@pytest.mark.parametrize("change,field", [
    (lambda e: e.pop("pitched"), "Checkpoint.pitched"),
    (lambda e: e.update(extra=1), "Checkpoint.extra"),
    (lambda e: e.update(version=2), "Checkpoint.version"),
    (lambda e: e.update(pitched={}), "Checkpoint.pitched"),
    (lambda e: e["pitched"][0].pop("label"), "Checkpoint.pitched[0].label"),
    (lambda e: e["pitched"][0].update(label=None), "Checkpoint.pitched[0].label"),
    (lambda e: e["pitched"][0].update(extra=1), "Checkpoint.pitched[0].extra"),
    (lambda e: e["answer"].pop("notes"), "Checkpoint.answer.notes"),
    (lambda e: e["answer"].update(pitched=[]), "Checkpoint.answer.pitched"),
    (lambda e: e["answer"].update(version=2), "Checkpoint.answer.version"),
    (lambda e: e["answer"].update(applied=True), "Checkpoint.answer.applied"),
    (lambda e: e["answer"].update(disposition="BOUND"), "Checkpoint.answer.disposition"),
    (lambda e: e["answer"].update(disposition="TIMED_OUT"), "Answer.disposition"),
    (lambda e: e["answer"].update(disposition="PARK_BOTH"), "Answer.disposition"),
    (lambda e: e["answer"].update(disposition="BIND_WITH_TWEAK"), "Answer.disposition"),
    (lambda e: e["answer"].update(recorded_at="2026-11-28T12:00:00"),
     "Checkpoint.answer.recorded_at"),
])
def test_checkpoint_envelope_refuses_near_misses_by_field(socket, change, field):
    envelope = dict(version=1, answer=socket.answer_record(
        question_value()["question_id"], transport_id="transport-id", disposition="BIND",
        option_key="keep-both", option_label="Keep both signatures"),
        pitched=[dict(key="keep-both", label="Keep both signatures")])
    change(envelope)
    with pytest.raises(socket.SocketError) as caught:
        socket.check_checkpoint(envelope)
    assert caught.value.field == field


def test_retained_question_is_create_once_and_conflicts_refuse(socket, tmp_path):
    value = question_value()
    path = Path(socket.retain_question(str(tmp_path), value))
    before = path.read_bytes(), path.stat().st_ino
    assert socket.retain_question(str(tmp_path), value) == str(path)
    assert (path.read_bytes(), path.stat().st_ino) == before
    value["scope"] = "different scope"
    with pytest.raises(socket.SocketError, match="Question.question_id"):
        socket.retain_question(str(tmp_path), value)
    assert (path.read_bytes(), path.stat().st_ino) == before


def test_racing_identical_questions_keep_one_original(socket, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    value = question_value()
    with ThreadPoolExecutor(max_workers=2) as pool:
        paths = list(pool.map(lambda _: socket.retain_question(str(tmp_path), value), range(2)))
    assert paths[0] == paths[1]
    import json
    assert json.loads(Path(paths[0]).read_text()) == value
    assert list((tmp_path / "questions").iterdir()) == [Path(paths[0])]


def test_report_default_sends_nothing_and_preserves_close(socket, tmp_path):
    report = dict(version=1, banner="Needs a decision", summary="One row parked",
                  full_close="The full close", now="2026-11-30T12:00:00Z", questions=[])
    delivered = socket.report(report, continuation_root=str(tmp_path))
    assert delivered == dict(version=1, kind="refused", ok=False, attempts=0,
                             message_id=None, error="no_transport_declared",
                             elisions=[], skipped=[], log=[], fails_close=False)


@pytest.mark.parametrize("declaration", ["absent", "null"])
@pytest.mark.parametrize("consumer", ["checkpoint", "session", "watcher"])
def test_empty_default_read_refuses_for_every_consumer(socket, tmp_path, declaration, consumer):
    if declaration == "null":
        config = tmp_path / "config" / "claude-toolkit"
        config.mkdir(parents=True)
        (config / "question-socket.json").write_text('{"adapter": null}')
    adapter = socket.load_adapter(continuation_root=str(tmp_path))
    question_id = question_value()["question_id"]
    result = adapter.read(question_id, None, consumer)
    if consumer == "checkpoint":
        socket.check_checkpoint(result)
        assert result["pitched"] == []
        answer = result["answer"]
    else:
        answer = socket.check_answer(result)
    assert answer == socket.answer_record(
        question_id, disposition="REFUSED",
        problems=[dict(code="no_transport_declared", message="No question transport is declared.")])
    with pytest.raises(socket.SocketError, match="no_transport_declared"):
        adapter.pending()


@pytest.mark.parametrize("record,check,field", [
    (dict(version=1, banner="", summary="", full_close="", questions=[], extra=1),
     "check_report", "Report.extra"),
    (dict(version=1, banner="", summary="", full_close="", now="2026-11-30T12:00:00Z"),
     "check_report", "Report.questions"),
    (dict(version=2, banner="", summary="", full_close="", questions=[]),
     "check_report", "Report.version"),
    (dict(version=1, kind="refused", ok=False, attempts=-1, message_id=None, error="refused",
          elisions=[], skipped=[], log=[], fails_close=False), "check_delivery", "Delivery.attempts"),
    (dict(version=1, kind="sent", ok=False, attempts=0, message_id=None, error="refused",
          elisions=[], skipped=[], log=[], fails_close=False), "check_delivery", "Delivery.kind"),
])
def test_report_delivery_grammar(socket, record, check, field):
    with pytest.raises(socket.SocketError) as caught:
        getattr(socket, check)(record)
    assert caught.value.field == field


@pytest.fixture
def cli_rig(tmp_path):
    import json
    import os

    class Rig:
        def __init__(self):
            self.db = tmp_path / "ledger.db"
            self.root = tmp_path / "continuations"
            self.marker = tmp_path / "node-ran"
            self.config = tmp_path / "config" / "claude-toolkit"
            self.config.mkdir(parents=True)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            node = bin_dir / "node"
            node.write_text("#!/bin/sh\nprintf 'ran' > '" + str(self.marker) + "'\nexit 99\n")
            node.chmod(0o700)
            self.env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
                            PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                            LEDGER_HARNESS="test", LEDGER_AGENT="test")
            self.ledger("new", "--type=ticket", "--id=ASK1", "--title=Caller")

        def ledger(self, *args):
            result = subprocess.run(
                [sys.executable, str(REPO / "scripts/ledger"), "--json", "--db", str(self.db), *args],
                env=self.env, capture_output=True, text=True)
            assert result.returncode == 0, result.stdout + result.stderr
            return json.loads(result.stdout)["data"]

        def mint(self, *extra):
            return subprocess.run([
                sys.executable, str(REPO / "skills/orchestrate/mid_wave_ask.py"), "mint",
                "--row-key", "ASK1", "--item-id", "ASK1", "--scope", "the caller",
                "--question", "Which caller should ship?",
                "--option", "keep-both|Keep both signatures", "--recommend", "keep-both",
                "--row-default", "hold the row", "--repo", "toolkit", "--cwd", str(tmp_path),
                "--session-id", "test-session", "--model", "claude-sonnet-5-5",
                "--verb", "sot-decision", "--db", str(self.db), "--harness", "test",
                "--agent", "test", "--continuation-root", str(self.root), *extra,
            ], env=self.env, capture_output=True, text=True)

        def events(self, item="ASK1"):
            return self.ledger("export-item", item)["events"]

    return Rig()


@pytest.mark.parametrize("declaration,field", [
    ("not JSON", "question-socket.json"),
    ('{"adapter": "relative.py"}', "question-socket.json.adapter"),
    ('{"adapter": 7}', "question-socket.json.adapter"),
    ('{"adapter": "/missing/question-adapter.py"}', "question-socket.json.adapter"),
    ('{"adapter": null, "extra": true}', "question-socket.json.extra"),
    ("no-adapter-export", "question-socket.json.adapter.Adapter"),
])
def test_bad_declaration_never_falls_back(cli_rig, tmp_path, declaration, field):
    import json

    if declaration == "no-adapter-export":
        path = tmp_path / "no_adapter.py"
        path.write_text("value = 1\n")
        declaration = json.dumps({"adapter": str(path)})
    (cli_rig.config / "question-socket.json").write_text(declaration)
    result = cli_rig.mint()
    assert result.returncode == 2, result.stdout + result.stderr
    assert "declaration:" in result.stderr and field in result.stderr
    assert "PARKED" not in result.stdout
    assert not cli_rig.marker.exists(), "a malformed override must never run the old minter"
    assert len(list((cli_rig.root / "questions").glob("*.json"))) == 1
    events = cli_rig.events()
    assert len([e for e in events if e["kind"] == "decision.asked"]) == 1
    assert [e for e in events if e["kind"] == "item.state"][-1]["payload"]["status"] == "blocked"


def test_park_failure_never_loads_adapter(cli_rig, tmp_path):
    import json

    loaded = tmp_path / "adapter-loaded"
    adapter = tmp_path / "adapter.py"
    adapter.write_text("from pathlib import Path\nPath(" + repr(str(loaded)) + ").touch()\n")
    (cli_rig.config / "question-socket.json").write_text(json.dumps({"adapter": str(adapter)}))
    result = cli_rig.mint("--db", str(tmp_path / "absent" / "ledger.db"))
    assert result.returncode == 2, result.stdout + result.stderr
    assert "park:" in result.stderr
    assert "PARKED" not in result.stdout
    assert not loaded.exists(), "park must precede the adapter import, not merely its open"
    assert not cli_rig.marker.exists()
    assert len(list((cli_rig.root / "questions").glob("*.json"))) == 1


def test_legacy_item_resolves_for_event_but_block_receives_bare_id(cli_rig):
    cli_rig.ledger("new", "--type=ticket", "--id=rm-ASK1", "--title=Legacy caller")
    result = cli_rig.mint()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PARKED" in result.stdout
    assert not [e for e in cli_rig.events() if e["kind"] == "decision.asked"]
    events = cli_rig.events("rm-ASK1")
    asked = [e for e in events if e["kind"] == "decision.asked"]
    assert len(asked) == 1
    blocked = [e for e in events if e["kind"] == "item.state"]
    assert blocked[-1]["payload"]["blocked_by"] == [asked[0]["payload"]["question_id"]]


def test_park_rerun_keeps_question_inode_event_and_single_block(cli_rig):
    first = cli_rig.mint()
    assert first.returncode == 0, first.stdout + first.stderr
    path, = (cli_rig.root / "questions").glob("*.json")
    original = path.read_bytes(), path.stat().st_ino
    before = cli_rig.events()
    second = cli_rig.mint()
    assert second.returncode == 0, second.stdout + second.stderr
    assert second.stdout == first.stdout
    assert (path.read_bytes(), path.stat().st_ino) == original
    assert cli_rig.events() == before, "a rerun must append neither another question nor another block"


def test_loop_held_finding_is_failed_park_not_a_parked_stamp(cli_rig, socket):
    socket._load_file(REPO / "scripts/row_item.py", "question_held_seed_row_item")
    from ledger import loop, store

    with store.open_ledger(cli_rig.db) as ledger:
        loop.manage_item(ledger, "ASK1", idempotency_key="test-held", harness="test")
    cli_rig.ledger("state", "--status=claimed", "--claim=test-seat", "ASK1")
    result = cli_rig.mint()
    assert result.returncode == 2, result.stdout + result.stderr
    assert "park:" in result.stderr and "row_item_loop_held" in result.stderr
    assert "PARKED" not in result.stdout
    events = cli_rig.events()
    assert len([e for e in events if e["kind"] == "decision.asked"]) == 1
    assert [e for e in events if e["kind"] == "item.state"][-1]["payload"]["status"] == "claimed"
    assert not cli_rig.marker.exists()


def test_explicit_null_declaration_is_the_empty_default(cli_rig):
    (cli_rig.config / "question-socket.json").write_text('{"adapter": null}')
    result = cli_rig.mint()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "nothing was sent" in result.stdout
    assert not cli_rig.marker.exists()


def test_declaration_is_loaded_at_call_time_not_cached_as_empty(socket, tmp_path):
    import json

    with pytest.raises(socket.SocketError, match="no_transport_declared"):
        socket.load_adapter(continuation_root=str(tmp_path)).pending()
    adapter = tmp_path / "broken_adapter.py"
    adapter.write_text(
        "class Adapter:\n"
        "    def __init__(self, **context):\n"
        "        raise RuntimeError('planted adapter constructor failure')\n")
    config = tmp_path / "config" / "claude-toolkit"
    config.mkdir(parents=True)
    (config / "question-socket.json").write_text(json.dumps({"adapter": str(adapter)}))
    with pytest.raises(socket.SocketError, match="question-socket.json.adapter.Adapter"):
        socket.load_adapter(continuation_root=str(tmp_path))


def test_racing_parks_keep_one_event_and_one_block(cli_rig):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: cli_rig.mint(), range(2)))
    for result in results:
        assert result.returncode == 0, result.stdout + result.stderr
    assert results[0].stdout == results[1].stdout
    events = cli_rig.events()
    asked = [e for e in events if e["kind"] == "decision.asked"]
    blocked = [e for e in events if e["kind"] == "item.state"]
    assert len(asked) == len(blocked) == 1
    assert blocked[0]["payload"]["blocked_by"] == [asked[0]["payload"]["question_id"]]


def report_value():
    return dict(version=1, banner="Decisions", summary="One parked row",
                full_close="Full close", now="2026-11-30T12:00:00Z",
                questions=[dict(question_id="question-1", transport_id="transport-1")])


def rendered_value(**changes):
    value = dict(version=1, kind="rendered", content="Live question",
                 attached=report_value()["questions"], elisions=[], skipped=[], problems=[])
    value.update(changes)
    return value


@pytest.mark.parametrize("change,field", [
    ({"now": "2026-11-30"}, "Report.now"),
    ({"now": None}, "Report.now"),
    ({"stateDir": "/private"}, "Report.stateDir"),
    ({"questions": [{"question_id": "q", "transport_id": "t", "extra": 1}]},
     "Report.questions[0].extra"),
    ({"questions": [{"question_id": "q"}]}, "Report.questions[0].transport_id"),
    ({"questions": [{"question_id": "", "transport_id": "t"}]}, "Report.questions[0].question_id"),
    ({"questions": [{"question_id": "q", "transport_id": False}]}, "Report.questions[0].transport_id"),
])
def test_report_references_exact_live_input(socket, change, field):
    value = report_value()
    assert socket.check_report(value) is value
    value.update(change)
    with pytest.raises(socket.SocketError) as caught:
        socket.check_report(value)
    assert caught.value.field == field


@pytest.mark.parametrize("operation", ["render", "report"])
@pytest.mark.parametrize("change,field", [
    ({"now": "yesterday"}, "Report.now"),
    ({"stateDir": "/private"}, "Report.stateDir"),
])
def test_report_boundaries_validate_before_calling_adapter(socket, tmp_path, operation, change, field):
    class Adapter:
        def __init__(self):
            self.calls = []

        def render(self, value):
            self.calls.append(("render", value))
            return rendered_value()

        def report(self, value):
            self.calls.append(("report", value))
            return dict(version=1, kind="delivered", ok=True, attempts=1,
                        message_id="message-1", error=None, elisions=[], skipped=[],
                        log=[], fails_close=False)

    adapter = Adapter()
    value = report_value()
    value.update(change)
    with pytest.raises(socket.SocketError) as caught:
        getattr(socket, operation)(value, continuation_root=str(tmp_path), adapter=adapter)
    assert caught.value.field == field
    assert adapter.calls == [], "invalid reports must not reach the adapter"


@pytest.mark.parametrize("operation", ["render", "report"])
@pytest.mark.parametrize("change,field", [
    ({"now": "yesterday"}, "Report.now"),
    ({"stateDir": "/private"}, "Report.stateDir"),
])
def test_report_boundaries_validate_before_loading_adapter(socket, tmp_path, operation, change, field):
    import json

    marker = tmp_path / "constructed"
    path = tmp_path / "adapter.py"
    delivery = dict(version=1, kind="delivered", ok=True, attempts=1,
                    message_id="message-1", error=None, elisions=[], skipped=[],
                    log=[], fails_close=False)
    path.write_text(
        "from pathlib import Path\n"
        "class Adapter:\n"
        "    def __init__(self, **context):\n"
        "        Path(" + repr(str(marker)) + ").write_text('constructed')\n"
        "    def open(self, *args): pass\n"
        "    def read(self, *args): pass\n"
        "    def pending(self, *args): pass\n"
        "    def status(self, *args): pass\n"
        "    def render(self, value): return " + repr(rendered_value()) + "\n"
        "    def report(self, value): return " + repr(delivery) + "\n")
    config = tmp_path / "config" / "claude-toolkit"
    config.mkdir(parents=True)
    (config / "question-socket.json").write_text(json.dumps({"adapter": str(path)}))

    value = report_value()
    value.update(change)
    with pytest.raises(socket.SocketError) as caught:
        getattr(socket, operation)(value, continuation_root=str(tmp_path))
    assert caught.value.field == field
    assert not marker.exists(), "invalid reports must refuse before the adapter constructor runs"

    getattr(socket, operation)(report_value(), continuation_root=str(tmp_path))
    assert marker.read_text() == "constructed", "valid reports must load the declared adapter"


@pytest.mark.parametrize("changes,field", [
    ({"content": None}, "Rendered.content"),
    ({"problems": [{"code": "bad", "message": "bad"}]}, "Rendered.problems"),
    ({"kind": "refused"}, "Rendered.content"),
    ({"kind": "refused", "content": None}, "Rendered.problems"),
    ({"extra": 1}, "Rendered.extra"),
    ({"attached": [{"question_id": "q", "transport_id": "t", "extra": 1}]},
     "Rendered.attached[0].extra"),
    ({"elisions": [False]}, "Rendered.elisions[0]"),
    ({"skipped": [{"question_id": "q", "reason": ""}]}, "Rendered.skipped[0].reason"),
    ({"kind": "Rendered"}, "Rendered.kind"),
])
def test_rendered_exclusive_outcomes(socket, changes, field):
    assert socket.check_rendered(rendered_value())["content"] == "Live question"
    refused = rendered_value(kind="refused", content=None,
                             problems=[dict(code="bad", message="Bad record")])
    assert socket.check_rendered(refused) is refused
    with pytest.raises(socket.SocketError) as caught:
        socket.check_rendered(rendered_value(**changes))
    assert caught.value.field == field


@pytest.mark.parametrize("changes,field", [
    ({"kind": "Ready"}, "DeliveryStatus.kind"),
    ({"channels": [{"channel": "", "present": True, "part": "ready"}]},
     "DeliveryStatus.channels[0].channel"),
    ({"channels": [{"channel": "adapter-owned", "present": 1, "part": "ready"}]},
     "DeliveryStatus.channels[0].present"),
    ({"channels": [{"channel": "adapter-owned", "present": True, "part": "ready", "token": "secret"}]},
     "DeliveryStatus.channels[0].token"),
    ({"problems": [{"code": "bad", "message": "bad", "extra": 1}]},
     "DeliveryStatus.problems[0].extra"),
])
def test_status_exact_secret_free_record(socket, changes, field):
    value = dict(version=1, kind="ready", channels=[
        dict(channel="adapter-owned", present=True, part="Adapter ready")], problems=[])
    assert socket.check_delivery_status(value) is value
    value.update(changes)
    with pytest.raises(socket.SocketError) as caught:
        socket.check_delivery_status(value)
    assert caught.value.field == field


@pytest.mark.parametrize("declaration", ["absent", "null"])
def test_empty_render_and_status_record_nothing(socket, tmp_path, declaration):
    if declaration == "null":
        config = tmp_path / "config" / "claude-toolkit"
        config.mkdir(parents=True)
        (config / "question-socket.json").write_text('{"adapter": null}')
    before = sorted(tmp_path.rglob("*"))
    problem = dict(code="no_transport_declared", message="question transport skipped (no_transport_declared)")
    assert socket.render(report_value(), continuation_root=str(tmp_path)) == dict(
        version=1, kind="refused", content=None, attached=[], elisions=[], skipped=[],
        problems=[problem])
    assert socket.status(continuation_root=str(tmp_path)) == dict(
        version=1, kind="refused", channels=[], problems=[problem])
    assert sorted(tmp_path.rglob("*")) == before, "no render/status state may be retained"


@pytest.mark.parametrize("missing", ["open", "read", "pending", "report", "render", "status"])
def test_declared_adapter_requires_all_operations(socket, tmp_path, missing):
    import json

    path = tmp_path / "adapter.py"
    methods = ["open", "read", "pending", "report", "render", "status"]
    path.write_text("class Adapter:\n    def __init__(self, **context): pass\n" + "".join(
        "    def " + method + "(self, *args): pass\n" for method in methods if method != missing))
    config = tmp_path / "config" / "claude-toolkit"
    config.mkdir(parents=True)
    (config / "question-socket.json").write_text(json.dumps({"adapter": str(path)}))
    with pytest.raises(socket.SocketError) as caught:
        socket.load_adapter(continuation_root=str(tmp_path), home="/injected", environment={})
    assert caught.value.field == "question-socket.json.adapter.Adapter." + missing


def test_shared_composition_rereads_refs_and_skips_missing_without_mint(socket, tmp_path):
    import json

    class Adapter:
        def __init__(self):
            self.sent = []

        def render(self, report):
            content, attached, skipped = [], [], []
            for ref in report["questions"]:
                record = tmp_path / (ref["transport_id"] + ".json")
                if not record.exists():
                    skipped.append(dict(question_id=ref["question_id"], reason="no-record"))
                    continue
                content.append(json.loads(record.read_text())["question"])
                attached.append(ref)
            return rendered_value(content="\n".join(content), attached=attached, skipped=skipped)

        def report(self, report):
            composed = self.render(report)
            self.sent.append(composed["content"])
            return dict(version=1, kind="delivered", ok=True, attempts=1,
                        message_id="message-1", error=None, elisions=composed["elisions"],
                        skipped=composed["skipped"], log=[
                            "delivered as message message-1 with %d attached ask(s)" % len(composed["attached"])],
                        fails_close=False)

    adapter = Adapter()
    value = report_value()
    record = tmp_path / "transport-1.json"
    record.write_text(json.dumps({"question": "Old ask"}))
    assert socket.render(value, continuation_root=str(tmp_path), adapter=adapter)["content"] == "Old ask"
    record.write_text(json.dumps({"question": "Live ask"}))
    composed = socket.render(value, continuation_root=str(tmp_path), adapter=adapter)
    assert composed["content"] == "Live ask", "references must be re-read, not cached Opened records"
    assert composed["attached"] == value["questions"]
    assert adapter.sent == [], "render must not send"
    delivered = socket.report(value, continuation_root=str(tmp_path), adapter=adapter)
    assert adapter.sent == [composed["content"]], "render and report must share composition"
    assert delivered["log"] == ["delivered as message message-1 with 1 attached ask(s)"]
    record.unlink()
    composed = socket.render(value, continuation_root=str(tmp_path), adapter=adapter)
    assert composed["attached"] == []
    assert composed["skipped"] == [dict(question_id="question-1", reason="no-record")]
    assert socket.report(value, continuation_root=str(tmp_path), adapter=adapter)["skipped"] == composed["skipped"]
    assert not list(tmp_path.iterdir()), "render/report must not mint or register"


@pytest.mark.parametrize("retry_ok", [True, False])
def test_retry_concatenates_both_attempt_logs(socket, tmp_path, retry_ok):
    class Adapter:
        calls = 0

        def report(self, value):
            self.calls += 1
            ok = self.calls == 2 and retry_ok
            return dict(version=1, kind="delivered" if ok else "refused", ok=ok, attempts=1,
                        message_id="m" if ok else None, error=None if ok else "send failed",
                        elisions=["elision-%d" % self.calls],
                        skipped=[dict(question_id="q", reason="attempt-%d" % self.calls)],
                        log=["attempt-%d" % self.calls], fails_close=False)

    adapter = Adapter()
    result = socket.report(report_value(), continuation_root=str(tmp_path), adapter=adapter)
    assert adapter.calls == 2, "failed nonzero delivery must retry exactly once"
    assert result["attempts"] == 2
    assert result["ok"] is retry_ok
    assert result["log"] == ["attempt-1", "retry 1 of 1", "attempt-2"]
    assert result["elisions"] == ["elision-1", "elision-2"]
    assert result["skipped"] == [dict(question_id="q", reason="attempt-1"),
                                 dict(question_id="q", reason="attempt-2")]


def test_adapter_receives_explicit_context_without_process_secrets(socket, tmp_path):
    import json

    path = tmp_path / "adapter.py"
    path.write_text(
        "class Adapter:\n"
        "    def __init__(self, **context): self.context = context\n" +
        "".join("    def " + method + "(self, *args): pass\n"
                for method in ("open", "read", "pending", "report", "render", "status")))
    config = tmp_path / "config" / "claude-toolkit"
    config.mkdir(parents=True)
    (config / "question-socket.json").write_text(json.dumps({"adapter": str(path)}))
    adapter = socket.load_adapter(continuation_root="root", home="/injected", environment={},
                                  transport_id="t")
    assert adapter.context == dict(continuation_root="root", home="/injected",
                                   environment={}, transport_id="t")


@pytest.mark.parametrize("explicit", [False, True], ids=["defaults", "explicit"])
def test_adapter_constructor_home_and_environment(socket, tmp_path, monkeypatch, explicit):
    import json

    process_environment = {
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "QUESTION_CONTEXT": "process-fixture",
    }
    monkeypatch.setattr(socket.os, "environ", process_environment)
    path = tmp_path / "adapter.py"
    path.write_text(
        "class Adapter:\n"
        "    def __init__(self, **context): self.context = context\n" +
        "".join("    def " + method + "(self, *args): pass\n"
                for method in ("open", "read", "pending", "report", "render", "status")))
    config = tmp_path / "config" / "claude-toolkit"
    config.mkdir(parents=True)
    (config / "question-socket.json").write_text(json.dumps({"adapter": str(path)}))
    context = dict(home="/injected", environment={"QUESTION_CONTEXT": "explicit-fixture"}) if explicit else {}
    adapter = socket.load_adapter(continuation_root=str(tmp_path), **context)
    assert adapter.context["home"] == ("/injected" if explicit else str(tmp_path))
    assert adapter.context["environment"] == (
        context["environment"] if explicit else process_environment)


@pytest.mark.parametrize("operation", ["render", "status"])
def test_new_boundaries_validate_adapter_output(socket, tmp_path, operation):
    class Adapter:
        def render(self, report):
            return rendered_value(secret="must not escape")

        def status(self):
            return dict(version=1, kind="ready", channels=[], problems=[], secret="must not escape")

    with pytest.raises(socket.SocketError) as caught:
        if operation == "render":
            socket.render(report_value(), continuation_root=str(tmp_path), adapter=Adapter())
        else:
            socket.status(continuation_root=str(tmp_path), adapter=Adapter())
    assert caught.value.field == ("Rendered.secret" if operation == "render" else "DeliveryStatus.secret")


@pytest.mark.parametrize("change,field", [
    ({"log": None}, "Delivery.log"),
    ({"log": [1]}, "Delivery.log[0]"),
    ({"log": [], "extra": True}, "Delivery.extra"),
])
def test_delivery_requires_text_logs(socket, change, field):
    value = socket.EmptyAdapter().report(report_value())
    value.update(change)
    with pytest.raises(socket.SocketError) as caught:
        socket.check_delivery(value)
    assert caught.value.field == field


def test_report_requires_clock_and_delivery_requires_log(socket):
    value = report_value()
    del value["now"]
    with pytest.raises(socket.SocketError) as caught:
        socket.check_report(value)
    assert caught.value.field == "Report.now"
    delivered = socket.EmptyAdapter().report(report_value())
    del delivered["log"]
    with pytest.raises(socket.SocketError) as caught:
        socket.check_delivery(delivered)
    assert caught.value.field == "Delivery.log"


def test_zero_attempt_refusal_never_retries(socket, tmp_path):
    class Adapter(socket.EmptyAdapter):
        calls = 0

        def report(self, value):
            self.calls += 1
            return super().report(value)

    adapter = Adapter()
    result = socket.report(report_value(), continuation_root=str(tmp_path), adapter=adapter)
    assert adapter.calls == 1, "an empty adapter must never retry"
    assert result["log"] == []
    assert result["attempts"] == 0


