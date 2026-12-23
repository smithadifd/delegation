"""Offline broker stand-in, not a Herald validator.

Reads only the happy-path records written by ContinuationCase/ElicitationCase.
Malformed native records, identity policy, checkpoint semantics and native receipt
contracts belong to the integration suites. Supplementary codec replies use the
broker's {version, value, problems} grammar. Unsupported operations refuse rather
than pretending to send or mint anything. No host configuration is consulted.
"""

import hashlib
import json
import os
from pathlib import Path
import sys

_SOCKET_PATH = Path(__file__).resolve().parents[2] / "skills/_lib/question_socket.py"
_socket = next(module for module in tuple(sys.modules.values())
               if getattr(module, "__file__", None)
               and Path(module.__file__).resolve() == _SOCKET_PATH)


def _reply(value):
    return dict(version=1, value=value, problems=[])


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class Adapter:
    def __init__(self, *, continuation_root, transport_id=None, home=None, environment=None):
        self.continuation_root = continuation_root
        self.transport_id = transport_id
        self.state = Path(environment["HERALD_STATE_DIR"]) if environment and "HERALD_STATE_DIR" in environment else None

    def _path(self, kind):
        return self.state / kind / (self.transport_id + ".json")

    def _record(self, kind, key):
        return json.loads(self._path(kind).read_text())[key]

    def open(self, question):
        raise _socket.SocketError("fixture.open", "broker fixture cannot mint")

    def report(self, report):
        raise _socket.SocketError("fixture.report", "broker fixture cannot send")

    def render(self, report):
        raise _socket.SocketError("fixture.render", "broker fixture does not compose reports")

    def status(self):
        return dict(version=1, kind="ready", channels=[
            dict(channel="herald", present=True, part="fixture herald"),
            dict(channel="discord", present=True, part="fixture discord"),
        ], problems=[])

    def read(self, question_id, opened, consumer, *, now=None, skew=None):
        if consumer not in ("watcher", "session") or opened is not None:
            raise _socket.SocketError("fixture.read", "broker fixture only")
        self.transport_id = question_id
        if not self._path("answers").exists():
            return _socket.answer_record(question_id, transport_id=question_id,
                                         disposition="NO_ANSWER")
        answer = self._record("answers", "answer")
        receipts = answer["receipts"]
        labels = {option["key"]: option["label"]
                  for option in self._record("asks", "ask")["options"]}
        return _socket.answer_record(
            question_id, transport_id=question_id, disposition="BIND",
            option_key=answer["optionKey"], option_label=labels[answer["optionKey"]],
            recorded_at=answer["recordedAt"], nonce=receipts["interactionId"],
            user_id=receipts["userId"], channel_id=receipts["channelId"],
            answer_hash=_hash(answer))

    def pending(self, *, include_parked=False):
        return _socket.pending_asks(
            self.continuation_root,
            lambda ask_id: (self.state / "answers" / (ask_id + ".json")).exists(),
            include_parked=include_parked)

    def response_kind(self, request):
        if self._path("answers").exists():
            return _reply("tap")
        return _reply("text" if self._notes() else "none")

    def _notes(self):
        return sorted((self.state / "notes").glob(self.transport_id + ".*.json"),
                      key=lambda path: int(path.stem.rsplit(".", 1)[1]))

    def read_note(self, request):
        paths = self._notes()
        if not paths:
            return _reply(None)
        path = paths[-1]
        note = json.loads(path.read_text())["note"]
        receipts = note["receipts"]
        return _reply(dict(
            ask_id=self.transport_id, index=int(path.stem.rsplit(".", 1)[1]),
            text=note["text"], recorded_at=note["recordedAt"],
            interaction_id=receipts["interactionId"], user_id=receipts["userId"],
            channel_id=receipts["channelId"], note_hash=_hash(note)))

    def election(self, request):
        ask = self._record("asks", "ask")
        return _reply(dict(question=ask["question"], options=ask["options"]))

    def receipt_target(self, request):
        return _reply(str(self._path("receipts")))

    def receipt_write(self, request):
        # A durable recorder for the broker's ordering/recovery assertions, not
        # evidence for the native adapter's receipt format or filesystem checks.
        path = self._path("receipts")
        path.parent.mkdir(mode=0o700, exist_ok=True)
        names = dict(ask_id="askId", row_key="rowKey", option_key="optionKey",
                     answer_hash="answerHash", record_hash="recordHash",
                     ledger_path="ledgerPath", acted_at="actedAt")
        body = dict(version=1, receipt={names.get(key, key): value
                                       for key, value in request.items()})
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if json.loads(path.read_text()) != body:
                return dict(version=1, value=None, problems=[dict(
                    code="receipt_conflict", message="fixture recorder already occupied")])
            return _reply(dict(path=str(path), already=True))
        with os.fdopen(fd, "w") as handle:
            json.dump(body, handle)
        return _reply(dict(path=str(path), already=False))
