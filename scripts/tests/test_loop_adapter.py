"""Tests for scripts/loop-adapter.sh (scripts/loop_adapter.py): the loop's hand-off and handback.

Every ledger test runs the real vendored ledger (skills/_lib/ledger) on a
database in the test's own temp dir; no LEDGER_* variable is inherited. Every
refusal test asserts that the database's events are unchanged. The case names
(HO1, HB2, ...) are the bar's.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
LIB = ROOT / "skills" / "_lib"
ADAPTER = SCRIPTS / "loop-adapter.sh"
ADAPTER_PY = SCRIPTS / "loop_adapter.py"
SEAT_HOLDER = SCRIPTS / "seat_holder.py"
LEDGER_CLI = SCRIPTS / "ledger"
ROW_ITEM = SCRIPTS / "row-item.sh"

if sys.path[:1] != [str(LIB)]:
    sys.path.insert(0, str(LIB))
from ledger import lease, loop, store  # noqa: E402

U1 = "11111111-1111-4111-8111-1111111111a1"
U2 = "22222222-2222-4222-8222-2222222222a2"
H1 = "roll-1@" + U1
H2 = "roll-2@" + U2
SEAMS = {"build": "roll-dispatch", "review": "review-run", "outward": "roll-land"}
SEAMS_TEXT = "build=roll-dispatch,review=review-run,outward=roll-land"
CONTROL_VARIABLES = ("LOOP_ADAPTER_CONTROLLER", "LOOP_CONTROLLER", "LEDGER_CONTROLLER", "CONTROLLER",
                     "LOOP_ADAPTER_SEAMS", "LOOP_SEAMS", "LOOP_ADAPTER_HOLDER", "LOOP_HOLDER")


def lifecycle_row(event, label, session="-"):
    """One seat-lifecycle.tsv row as scripts/launch-seat.sh writes it."""
    if event == "launch":
        fields = ["2026-11-19T00:00:00Z", "launch", label, "claude", "/cwd", "workspace:1", "-",
                  "4242", "workspace", "-", "-", "-", "-"]
    else:
        fields = ["2026-11-19T00:00:01Z", event, label, "claude", "/cwd", "-", session,
                  "4343", "/watch", "-", "-", "1", "2"]
    return "\t".join(fields) + "\n"


def base_env():
    return {name: value for name, value in os.environ.items()
            if not name.startswith("LEDGER_") and name not in ("CLEANUP_SEAT", "CLEANUP_ITEMS_REGISTRY")}


class Rig:
    """A temp ledger, a seat lifecycle file pinning roll-1 (session U1), roll-2 (U2) and roll-3
    (no watch row), and the calls the cases make."""

    def __init__(self, base: Path):
        self.base = base
        self.db = base / "ledger.db"
        (base / "home").mkdir(exist_ok=True)
        self.life = base / "life"
        self.life.mkdir(exist_ok=True)
        rows = [lifecycle_row("launch", "roll-1"), lifecycle_row("watch", "roll-1", U1),
                lifecycle_row("launch", "roll-2"), lifecycle_row("watch", "roll-2", U2),
                lifecycle_row("launch", "roll-3")]
        (self.life / "seat-lifecycle.tsv").write_text("".join(rows), encoding="utf-8")
        self.cli("new", "--id", "GATE-1", "--type", "initiative", "--title", "gate")

    def pin(self, seat):
        return {"CLEANUP_SEAT": seat,
                "CLEANUP_ITEMS_REGISTRY": str(self.life / ("watch-" + seat) / "cleanup-items.tsv")}

    def env(self, seat="roll-1", **extra):
        env = dict(base_env(), HOME=str(self.base / "home"), LEDGER_DB=str(self.db),
                   PYTHONDONTWRITEBYTECODE="1")
        if seat:
            env.update(self.pin(seat))
        env.update(extra)
        return {name: value for name, value in env.items() if value is not None}

    def cli(self, *args):
        env = dict(base_env(), HOME=str(self.base / "home"), LEDGER_HARNESS="fixture",
                   PYTHONDONTWRITEBYTECODE="1")
        done = subprocess.run([sys.executable, str(LEDGER_CLI), "--json", "--db", str(self.db), *args],
                              capture_output=True, text=True, env=env, timeout=120)
        assert done.returncode == 0, done.stdout + done.stderr
        return json.loads(done.stdout)

    def row_item_run(self, *args):
        env = dict(base_env(), HOME=str(self.base / "home"), LEDGER_DB=str(self.db),
                   PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run(["bash", str(ROW_ITEM), *args, "--harness", "test", "--agent", "fixture"],
                              capture_output=True, text=True, env=env, timeout=120)

    def row_item(self, *args):
        done = self.row_item_run(*args)
        assert done.returncode == 0, done.stdout + done.stderr
        return done

    def file(self, item, spec=True):
        """A row: created, its spec set, linked rel item to its gate (as row-item files it)."""
        self.cli("new", "--id", item, "--type", "ticket", "--title", "row " + item)
        if spec:
            self.cli("spec", "set", item, "--title=row " + item, "--body=Do the thing.",
                     "--acceptance=- the thing is done", "--source=row:" + item)
        self.cli("link", item, "--rel", "item", "GATE-1")

    def run(self, *args, seat="roll-1", env=None, **extra):
        return subprocess.run(["bash", str(ADAPTER), *args], capture_output=True, text=True,
                              env=env if env is not None else self.env(seat, **extra), timeout=120)

    @contextmanager
    def lib(self):
        with store.open_ledger(self.db, create=False) as lg:
            yield lg

    def events(self, item=None):
        lg = store.open_ledger_readonly(self.db)
        try:
            return lg.events(item_id=item) if item else lg.events()
        finally:
            lg.close()

    def row(self, item):
        lg = store.open_ledger_readonly(self.db)
        try:
            return lg.item(item)
        finally:
            lg.close()

    def append(self, kind, payload, item, key=None):
        with self.lib() as lg:
            return lg.append(kind=kind, payload=payload, item_id=item,
                             idempotency_key=key or "fixture:" + uuid.uuid4().hex)

    def claim(self, item, holder):
        """A live twelve-hour lease for HOLDER, as ledger claim writes it."""
        return self.append("item.state", {"status": "claimed", "owner": holder, "claim": holder,
                                          "expires_at": lease.expires_at(43200)}, item)

    def state(self, item, status):
        return self.append("item.state", {"status": status}, item)

    def take(self, item, holder):
        with self.lib() as lg:
            return loop.take_item(lg, item, holder, idempotency_key=f"loop:{item}:managed",
                                  claim_key="fixture:" + uuid.uuid4().hex)

    def foreign_hand_off(self, item, holder, controller="director", seams=None, op=None):
        """A hand-off this adapter did not write: through the ledger library directly."""
        self.take(item, holder)
        with self.lib() as lg:
            op = op or "build-%d" % lg.event_by_key(f"loop:{item}:managed").id
            return loop.claim_operation(lg, item, "build", op, holder=holder, hand_off=True,
                                        controller=controller, seams=seams or dict(SEAMS)).event

    def pass_record(self, item, pass_id, holder=H1, version="v2"):
        record = {"holder": holder, "id": pass_id, "lease": "joined"}
        return self.append("item.note", {"text": f"ticket-pass:{version} " + json.dumps(record)}, item,
                           key=f"ticket-pass/{item}/{pass_id}/record")

    def old_claim(self, item, pass_id):
        return self.append("session.opened", {"purpose": "ticket pass"}, item,
                           key=f"ticket-pass/{item}/{pass_id}/claimed")

    def pass_end(self, item, pass_id):
        return self.append("session.closed", {"outcome": f"ticket pass {pass_id} released"}, item,
                           key=f"ticket-pass/{item}/{pass_id}/released")

    def hand_off(self, item, seat="roll-1"):
        done = self.run("hand-off", item, seat=seat)
        assert done.returncode == 0, done.stderr
        return done


def kinds(events):
    return [(event.kind, event.payload_version) for event in events]


def open_hand_off(rig, item):
    with rig.lib() as lg:
        return loop.open_hand_off(lg, item)


def line(verb, item, what, op, holder, *extra):
    return " ".join([f"loop-adapter {verb} {item}:", what, f"operation={op}", f"holder={holder}",
                     "controller=director", f"seams={SEAMS_TEXT}", *extra]) + "\n"


def managed_id(rig, item):
    with rig.lib() as lg:
        return lg.event_by_key(f"loop:{item}:managed").id


def load_adapter():
    spec = importlib.util.spec_from_file_location("loop_adapter_under_test", ADAPTER_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_in_process(rig, monkeypatch, capsys, *args, seat="roll-1"):
    """The adapter's main() in this process, so a case can race a writer between its steps."""
    for name in list(os.environ):
        if name.startswith("LEDGER_") or name in ("CLEANUP_SEAT", "CLEANUP_ITEMS_REGISTRY"):
            monkeypatch.delenv(name, raising=False)
    for name, value in rig.env(seat).items():
        monkeypatch.setenv(name, value)
    code = load_adapter().main(list(args))
    out = capsys.readouterr()
    return code, out.out, out.err


# --- hand-off -----------------------------------------------------------------


@pytest.mark.parametrize("leased", [True, False], ids=["HO1-leased-through-row-item", "HO2-open-unclaimed"])
def test_hand_off_writes_the_take_and_one_version_2_intent(tmp_path, leased):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    if leased:
        rig.row_item("claim", "ROW-1", "--seat", H1, "--ttl", "43200")
    before = rig.events("ROW-1")
    done = rig.run("hand-off", "ROW-1")
    assert done.returncode == 0, done.stderr
    new = rig.events("ROW-1")[len(before):]
    assert kinds(new) == [("loop.managed", 1), ("item.state", 1), ("loop.intent", 2), ("item.state", 1)]
    managed, take, intent, unstamped = new
    assert managed.idempotency_key == "loop:ROW-1:managed"
    assert take.payload["status"] == "claimed" and take.payload["claim"] == H1
    assert take.payload["expires_at"]
    op = f"build-{managed.id}"
    assert intent.payload == {"operation": "build", "operation_id": op, "controller": "director",
                              "seams": SEAMS}
    assert unstamped.payload == {"status": "claimed", "claim": H1}
    assert open_hand_off(rig, "ROW-1").id == intent.id
    assert done.stdout == line("hand-off", "ROW-1", "written=take,hand-off", op, H1,
                               f"db={rig.db}", f"cli={LEDGER_CLI}")


def test_ho3_the_same_hand_off_again_is_a_no_op_with_no_take(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    before = rig.events()
    again = rig.run("hand-off", "ROW-1")
    assert again.returncode == 0, again.stderr
    assert rig.events() == before
    op = f"build-{managed_id(rig, 'ROW-1')}"
    assert again.stdout == line("hand-off", "ROW-1", "no-op", op, H1, f"db={rig.db}", f"cli={LEDGER_CLI}")


def test_ho4_a_rerun_after_the_take_writes_one_intent_under_the_same_operation_id(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.take("ROW-1", H1)  # the state a hand-off stopped in after its take, before its intent
    done = rig.run("hand-off", "ROW-1")
    assert done.returncode == 0, done.stderr
    events = rig.events("ROW-1")
    intents = [event for event in events if event.kind == "loop.intent"]
    assert [event.kind for event in events].count("loop.managed") == 1
    assert len(intents) == 1
    assert intents[0].payload["operation_id"] == f"build-{managed_id(rig, 'ROW-1')}"
    assert open_hand_off(rig, "ROW-1").id == intents[0].id


def test_ho5_a_second_hand_off_after_a_handback_is_keyed_on_that_loop_done(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    back = rig.run("handback", "ROW-1", "handback")
    assert back.returncode == 0, back.stderr
    done_id = [event.id for event in rig.events("ROW-1") if event.kind == "loop.done"][-1]
    again = rig.run("hand-off", "ROW-1")
    assert again.returncode == 0, again.stderr
    assert open_hand_off(rig, "ROW-1").payload["operation_id"] == f"build-{done_id}"
    assert f"operation=build-{done_id} " in again.stdout


def test_ho6_a_successor_hands_off_a_managed_row_carrying_the_loops_pr_link(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    with rig.lib() as lg:
        loop.link_pull_request(lg, "ROW-1", H1, "example/repo", 7)
    back = rig.run("handback", "ROW-1", "seat-roll")
    assert back.returncode == 0, back.stderr
    done = rig.run("hand-off", "ROW-1", seat="roll-2")
    assert done.returncode == 0, done.stderr
    current = open_hand_off(rig, "ROW-1")
    assert current is not None and current.payload["controller"] == "director"
    assert rig.row("ROW-1")["claim"] == H2
    assert [event.kind for event in rig.events("ROW-1")].count("loop.managed") == 1


def no_pin(rig):
    return rig.env(None, LEDGER_AGENT="agent-from-env", LEDGER_ACTOR="actor-from-env")


REFUSALS = {
    # H1: no holder resolves; a pin that does not read; a pinned seat and another given name.
    "H1-no-holder": (lambda rig: rig.run("hand-off", "ROW-1", env=no_pin(rig)),
                     "loop_adapter_no_holder ROW-1"),
    "H1-pin-incomplete": (lambda rig: rig.run("hand-off", "ROW-1", env=rig.env(None, CLEANUP_SEAT="roll-1")),
                          "loop_adapter_holder_unresolved ROW-1 roll-1 pin_incomplete"),
    "H1-no-launch-row": (lambda rig: rig.run("hand-off", "ROW-1", seat="roll-9"),
                         "loop_adapter_holder_unresolved ROW-1 roll-9 launch_row_missing"),
    "H1-seat-conflict": (lambda rig: rig.run("hand-off", "ROW-1", "--seat", "roll-2"),
                         "loop_adapter_seat_conflict ROW-1 roll-1 roll-2"),
    # H2: LEDGER_DB unset, relative or not a file.
    "H2-unset": (lambda rig: rig.run("hand-off", "ROW-1", env={k: v for k, v in rig.env().items()
                                                               if k != "LEDGER_DB"}),
                 "loop_adapter_no_ledger ROW-1"),
    "H2-relative": (lambda rig: rig.run("hand-off", "ROW-1", LEDGER_DB="ledger.db"),
                    "loop_adapter_no_ledger ROW-1"),
    "H2-directory": (lambda rig: rig.run("hand-off", "ROW-1", LEDGER_DB=str(rig.base)),
                     "loop_adapter_no_ledger ROW-1"),
    "H2-absent": (lambda rig: rig.run("hand-off", "ROW-1", LEDGER_DB=str(rig.base / "absent.db")),
                  "loop_adapter_no_ledger ROW-1"),
    # H4 to H9.
    "H4-missing": (lambda rig: rig.run("hand-off", "NOPE-1"), "loop_adapter_item_missing NOPE-1"),
    "H5-closed": (lambda rig: (rig.state("ROW-1", "closed"), rig.run("hand-off", "ROW-1"))[1],
                  "loop_adapter_item_closed ROW-1"),
    "H5-blocked": (lambda rig: (rig.state("ROW-1", "blocked"), rig.run("hand-off", "ROW-1"))[1],
                   "loop_adapter_item_blocked ROW-1"),
    "H6-no-spec": (lambda rig: (rig.file("ROW-2", spec=False), rig.run("hand-off", "ROW-2"))[1],
                   "loop_adapter_item_no_spec ROW-2"),
    "H7-old-path-pr": (lambda rig: (rig.append("item.linked", {"rel": "pr",
                                                               "target": "https://github.com/example/repo/pull/11"},
                                               "ROW-1"),
                                    rig.run("hand-off", "ROW-1"))[1],
                       "loop_adapter_item_has_pr ROW-1"),
    "H8-held": (lambda rig: (rig.claim("ROW-1", H2), rig.run("hand-off", "ROW-1"))[1],
                "loop_adapter_row_held ROW-1 " + H2),
    "H9-other-holder": (lambda rig: (rig.foreign_hand_off("ROW-1", H2), rig.run("hand-off", "ROW-1"))[1],
                        "loop_adapter_handoff_open ROW-1 build-{managed}"),
    "H9-other-controller": (lambda rig: (rig.foreign_hand_off("ROW-1", H1, controller="person-x"),
                                         rig.run("hand-off", "ROW-1"))[1],
                            "loop_adapter_handoff_open ROW-1 build-{managed}"),
    "H9-other-seam": (lambda rig: (rig.foreign_hand_off("ROW-1", H1, seams=dict(SEAMS, review="builder-core")),
                                   rig.run("hand-off", "ROW-1"))[1],
                      "loop_adapter_handoff_open ROW-1 build-{managed}"),
}


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_ho7_each_hand_off_refusal_names_the_item_and_writes_nothing(tmp_path, case):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    call, expected = REFUSALS[case]
    before = {}

    def snapshot_then(original):
        def wrapped(*args, **kwargs):
            before["events"] = rig.events()
            return original(*args, **kwargs)
        return wrapped

    # The fixture writes of each case land first; the events are read just before the adapter runs.
    rig.run = snapshot_then(rig.run)
    done = call(rig)
    if "{managed}" in expected:
        expected = expected.format(managed=managed_id(rig, "ROW-1"))
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == [expected], done.stderr
    assert done.stdout == ""
    assert rig.events() == before["events"], "a refusal writes nothing"
    if case == "H5-closed":
        assert rig.row("ROW-1")["status"] == "closed"
    if case == "H5-blocked":
        assert rig.row("ROW-1")["status"] == "blocked"


@pytest.mark.parametrize("acceptance", [None, " \t\n"], ids=["missing", "whitespace"])
def test_hand_off_without_current_acceptance_writes_nothing(tmp_path, acceptance):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    args = [] if acceptance is None else ["--acceptance", acceptance]
    rig.cli("spec", "set", "ROW-1", "--title=row", "--body=New spec.", *args)
    before = rig.events()
    done = rig.run("hand-off", "ROW-1")
    assert (done.returncode, done.stdout, done.stderr) == (
        3, "", "loop_adapter_item_no_acceptance ROW-1\n")
    assert rig.events() == before, "an acceptance refusal writes no take, intent or other event"


@pytest.mark.parametrize("broken", ["empty", "null", "number", "list", "object", "payload",
                                  "missing-spec", "wrong-version", "read-error"])
def test_hand_off_unreadable_acceptance_fails_closed(tmp_path, monkeypatch, capsys, broken):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    before = rig.events()
    original = store.Ledger.events

    def unreadable(lg, *args, **kwargs):
        events = original(lg, *args, **kwargs)
        if kwargs.get("item_id") == "ROW-1" and kwargs.get("kind") in (None, "item.spec"):
            if broken == "read-error":
                raise ValueError("unreadable spec")
            if broken == "missing-spec":
                return [event for event in events if event.kind != "item.spec"]
            spec = next(event for event in events if event.kind == "item.spec")
            if broken == "payload":
                object.__setattr__(spec, "payload", None)
            elif broken == "wrong-version":
                spec.payload["version"] += 1
            else:
                spec.payload["acceptance"] = {
                    "empty": "", "null": None, "number": 1, "list": ["criterion"],
                    "object": {"criterion": True}}[broken]
        return events

    with monkeypatch.context() as patch:
        patch.setattr(store.Ledger, "events", unreadable)
        code, out, err = run_in_process(rig, patch, capsys, "hand-off", "ROW-1")
    assert (code, out, err) == (3, "", "loop_adapter_item_no_acceptance ROW-1\n")
    assert rig.events() == before, "unreadable acceptance writes nothing"


@pytest.mark.parametrize("writer", ["take_item", "claim_operation"], ids=["take-lock", "intent-lock"])
def test_hand_off_rereads_acceptance_under_each_lock_and_recovers(tmp_path, monkeypatch, capsys, writer):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    original = getattr(loop, writer)
    planted = {}

    def raced(*args, **kwargs):
        # A separate connection replaces the admitted spec before the writer acquires its lock.
        rig.cli("spec", "set", "ROW-1", "--title=row", "--body=New spec without acceptance.")
        planted["events"] = rig.events()
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(loop, writer, raced)
        code, out, err = run_in_process(rig, patch, capsys, "hand-off", "ROW-1")
    assert (code, out, err) == (3, "", "loop_adapter_item_no_acceptance ROW-1\n")
    assert rig.events() == planted["events"], "no write follows the newly inadmissible spec"
    assert open_hand_off(rig, "ROW-1") is None
    before = rig.events()
    again = rig.run("hand-off", "ROW-1")
    assert (again.returncode, again.stdout, again.stderr) == (
        3, "", "loop_adapter_item_no_acceptance ROW-1\n")
    assert rig.events() == before, "a rerun stays refused until the current spec is repaired"
    rig.cli("spec", "set", "ROW-1", "--title=row", "--body=Repaired.",
            "--acceptance= \n- done\t ")
    rig.hand_off("ROW-1")
    assert [event.kind for event in rig.events("ROW-1")].count("loop.managed") == 1
    assert [event.kind for event in rig.events("ROW-1")].count("loop.intent") == 1
    assert open_hand_off(rig, "ROW-1").payload["operation_id"] == f"build-{managed_id(rig, 'ROW-1')}"
    before = rig.events()
    rig.hand_off("ROW-1")
    assert rig.events() == before, "a completed hand-off remains idempotent"


def toolkit_copy(base: Path, version: str | None = None, drop_writer: str | None = None) -> Path:
    """The adapter, its resolver and the vendored ledger, laid out as in the toolkit, in a scratch
    copy whose ledger version or writer set a case changes."""
    root = base / "toolkit"
    (root / "scripts").mkdir(parents=True)
    for path in (ADAPTER, ADAPTER_PY, SEAT_HOLDER):
        shutil.copy(path, root / "scripts" / path.name)
    shutil.copytree(LIB / "ledger", root / "skills" / "_lib" / "ledger",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    package = root / "skills" / "_lib" / "ledger"
    import re
    init = package / "__init__.py"
    text = init.read_text(encoding="utf-8")
    form = re.compile(r'^__version__ = "[^"\n]*"$', re.MULTILINE)
    assert len(form.findall(text)) == 1
    pinned = "0.7.0" if version is None else version
    init.write_text(form.sub(lambda _: f'__version__ = "{pinned}"', text), encoding="utf-8")
    if drop_writer is not None:
        module = package / "loop.py"
        text = module.read_text(encoding="utf-8")
        assert text.count(f"def {drop_writer}(") == 1
        module.write_text(text.replace(f"def {drop_writer}(", f"def {drop_writer}_gone("), encoding="utf-8")
    return root


@pytest.mark.parametrize("version,drop,expected", [
    ("0.6.3", None, "loop_adapter_ledger_too_old ROW-1 0.6.3"),
    ("0.7", None, "loop_adapter_ledger_too_old ROW-1 0.7"),
    ("0.7.0rc1", None, "loop_adapter_ledger_too_old ROW-1 0.7.0rc1"),
    (None, "open_hand_off", "loop_adapter_ledger_too_old ROW-1 0.7.0"),
    (None, "link_pull_request", "loop_adapter_ledger_too_old ROW-1 0.7.0"),
], ids=["H3-0.6.3", "H3-two-parts", "H3-suffix", "H3-no-open_hand_off", "H3-no-link_pull_request"])
def test_h3_a_vendored_ledger_below_0_7_0_or_without_a_writer_refuses(tmp_path, version, drop, expected):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    root = toolkit_copy(tmp_path, version=version, drop_writer=drop)
    before = rig.events()
    done = subprocess.run(["bash", str(root / "scripts" / "loop-adapter.sh"), "hand-off", "ROW-1"],
                          capture_output=True, text=True, env=rig.env(), timeout=120)
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == [expected]
    assert rig.events() == before


def test_h3_the_version_is_compared_as_integers_not_as_text(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    root = toolkit_copy(tmp_path, version="0.10.0")
    done = subprocess.run(["bash", str(root / "scripts" / "loop-adapter.sh"), "hand-off", "ROW-1"],
                          capture_output=True, text=True, env=rig.env(), timeout=120)
    assert done.returncode == 0, done.stderr
    assert open_hand_off(rig, "ROW-1") is not None


@pytest.mark.parametrize("args", [
    ("hand-off", "ROW-1", "--controller", "person-x"),
    ("hand-off", "ROW-1", "--controller=person-x"),
    ("hand-off", "ROW-1", "--seam", "build=builder-core"),
    ("hand-off", "ROW-1", "--build", "builder-core"),
    ("hand-off", "ROW-1", "--holder", "roll-9@x"),
    ("hand-off", "ROW-1", "--seat"),
    ("hand-off", "ROW-1", "--seat", "roll-1", "--seat", "roll-1"),
    ("hand-off", "ROW-1", "director"),
    ("hand-off",),
    ("handoff", "ROW-1"),
], ids=["controller", "controller-eq", "seam", "build", "holder", "seat-no-value", "seat-twice",
        "extra-word", "no-item", "unknown-verb"])
def test_ho8_an_argument_naming_a_controller_seam_or_holder_is_a_usage_refusal(tmp_path, args):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    before = rig.events()
    done = rig.run(*args)
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stderr.startswith("loop_adapter_usage -- "), done.stderr
    assert len(done.stderr.splitlines()) == 1
    assert rig.events() == before


def test_ho8_no_variable_sets_the_controller_seams_or_a_pinned_seats_holder(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    planted = {name: "person-x" for name in CONTROL_VARIABLES}
    planted.update(LEDGER_AGENT="agent-from-env", LEDGER_ACTOR="actor-from-env")
    done = rig.run("hand-off", "ROW-1", "--seat", "roll-1", **planted)
    assert done.returncode == 0, done.stderr
    current = open_hand_off(rig, "ROW-1")
    assert current.payload["controller"] == "director"
    assert current.payload["seams"] == SEAMS
    # The pinned seat's holder is the resolver's answer, never the name given beside it.
    assert rig.row("ROW-1")["claim"] == H1
    assert f"holder={H1} " in done.stdout


ROLL_DISPATCH_ROW_ITEM_STUB = """#!/bin/bash
printf '%s\\n' "$@" > "$(dirname "$0")/row-item-args.txt"
echo "row_item_closed $2" >&2
exit 3
"""


def roll_dispatch_holder(base: Path, env: dict, given: str | None) -> str:
    """The holder roll-dispatch.sh claims under for ENV: its claim call's --seat, read from a
    row-item stub that refuses the claim so the dispatch stops there."""
    root = base / "rd"
    tree = root / "scripts"
    tree.mkdir(parents=True)
    shutil.copy(SCRIPTS / "roll-dispatch.sh", tree / "roll-dispatch.sh")
    shutil.copy(SEAT_HOLDER, tree / "seat_holder.py")
    stub = tree / "row-item.sh"
    stub.write_text(ROLL_DISPATCH_ROW_ITEM_STUB)
    stub.chmod(0o755)
    (root / "skills" / "launch-seat").mkdir(parents=True)
    shutil.copy(ROOT / "skills" / "launch-seat" / "launch_rows.py",
                root / "skills" / "launch-seat" / "launch_rows.py")
    (root / "skills" / "orchestrate").mkdir(parents=True)
    (root / "skills" / "orchestrate" / "design_tier.py").write_text("")
    rows = base / "rows.txt"
    rows.write_text("row text\n")
    args = ["bash", str(tree / "roll-dispatch.sh"), "--scratch", str(base / "scr"), "--row", "L5",
            "--round", "1", "--repo-path", str(base / "clone"), "--branch", "roll/l5",
            "--wt", str(base / "wt" / "L5"), "--row-lines", str(rows), "--claude"]
    if given:
        args += ["--seat", given]
    done = subprocess.run(args, capture_output=True, text=True, env=env, timeout=120)
    assert "roll_dispatch_row_claim_refused L5 row_item_closed" in done.stderr, done.stderr
    claim = (tree / "row-item-args.txt").read_text().splitlines()
    return claim[claim.index("--seat") + 1]


@pytest.mark.parametrize("seat,given,expected", [
    ("roll-1", None, H1),
    ("roll-3", None, "roll-3"),
    (None, "roll-4", "roll-4"),
], ids=["session-form", "bare-name-form", "unpinned-form"])
def test_ho9_the_adapter_and_roll_dispatch_resolve_one_holder_from_one_pinned_state(tmp_path, seat, given,
                                                                                   expected):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    env = rig.env(seat)
    args = ["hand-off", "ROW-1"] + (["--seat", given] if given else [])
    done = rig.run(*args, env=env)
    assert done.returncode == 0, done.stderr
    adapter_holder = rig.row("ROW-1")["claim"]
    dispatch_holder = roll_dispatch_holder(tmp_path, env, given)
    assert adapter_holder == dispatch_holder == expected
    if seat == "roll-3":
        assert done.stderr.splitlines() == ["loop_adapter_holder_name_only roll-3"]


def test_the_resolver_answers_as_the_lifted_block_did(tmp_path):
    rig = Rig(tmp_path)
    cases = [
        (("", "", ""), 4, ""),
        (("", "", "given-1"), 0, "given-1 given-1 0"),
        (("roll-1", "", ""), 5, "roll-1 pin_incomplete"),
        (("", str(rig.life / "watch-roll-1" / "cleanup-items.tsv"), ""), 5, "- pin_incomplete"),
        (("bad name", str(rig.life / "watch-bad name" / "cleanup-items.tsv"), ""), 5, "- seat_name_invalid"),
        (("roll-1", str(rig.life / "watch-roll-1" / "cleanup-items.tsv"), "roll-2"), 3, "roll-1 roll-2"),
        (("roll-1", str(rig.life / "other" / "cleanup-items.tsv"), ""), 5, "roll-1 registry_not_canonical"),
        (("roll-1", str(rig.life / "watch-roll-1" / "cleanup-items.tsv"), ""), 0, f"{H1} roll-1 0"),
        (("roll-3", str(rig.life / "watch-roll-3" / "cleanup-items.tsv"), ""), 0, "roll-3 roll-3 1"),
        (("roll-9", str(rig.life / "watch-roll-9" / "cleanup-items.tsv"), ""), 5, "roll-9 launch_row_missing"),
        (("roll-1", str(tmp_path / "none" / "watch-roll-1" / "cleanup-items.tsv"), ""), 5,
         "roll-1 lifecycle_unreadable"),
    ]
    for argv, code, out in cases:
        done = subprocess.run([sys.executable, "-I", str(SEAT_HOLDER), *argv], capture_output=True, text=True)
        assert (done.returncode, done.stdout) == (code, out + "\n"), argv


# --- handback -----------------------------------------------------------------


def test_hb1_a_handback_ends_the_hand_off_stamps_the_claim_then_releases_the_row(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    before = rig.events("ROW-1")
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 0, done.stderr
    new = rig.events("ROW-1")[len(before):]
    assert kinds(new) == [("loop.done", 1), ("item.state", 1), ("item.state", 1)]
    finished, stamp, release = new
    assert finished.payload["operation_id"] == op and finished.payload["outcome"] == "handback"
    assert stamp.payload["claim"] == H1 and stamp.payload["expires_at"]
    assert release.payload == {"status": "open"}
    assert release.idempotency_key == f"loop:ROW-1:build:{op}:release"
    assert open_hand_off(rig, "ROW-1") is None
    assert done.stdout == line("handback", "ROW-1", "written=done,release", op, H1, "outcome=handback")
    # A default holder's lease then lands, and the loop's old name is refused while it holds the row.
    rig.row_item("claim", "ROW-1", "--seat", "person-1", "--ttl", "43200")
    mark = rig.events()
    again = rig.run("hand-off", "ROW-1")
    assert again.returncode == 3
    assert again.stderr.splitlines() == ["loop_adapter_row_held ROW-1 person-1"]
    assert rig.events() == mark


def test_hb2_a_live_pass_record_refuses_the_handback_until_its_end_record(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    rig.pass_record("ROW-1", "abc123")
    before = rig.events()
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == ["loop_adapter_pass_live ROW-1 abc123"]
    assert rig.events() == before
    rig.pass_end("ROW-1", "abc123")
    after = rig.run("handback", "ROW-1", "handback")
    assert after.returncode == 0, after.stderr
    assert open_hand_off(rig, "ROW-1") is None


@pytest.mark.parametrize("outcome", ["handback", "seat-roll", "seat-lost"])
def test_a_pass_landing_before_finish_refuses_under_the_finish_lock(tmp_path, monkeypatch, capsys, outcome):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    handoff = open_hand_off(rig, "ROW-1")
    original = loop.finish_operation
    mark = []

    def raced(*args, **kwargs):
        rig.pass_record("ROW-1", "abc123")
        mark.extend(rig.events())
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "finish_operation", raced)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", outcome)
    assert code == 3, out + err
    assert out == ""
    assert err.splitlines() == ["loop_adapter_pass_live ROW-1 abc123"]
    assert rig.events() == mark
    assert not [event for event in rig.events("ROW-1") if event.kind == "loop.done"]
    assert open_hand_off(rig, "ROW-1").id == handoff.id
    assert rig.row("ROW-1")["status"] == "claimed" and rig.row("ROW-1")["claim"] == H1


@pytest.mark.parametrize("outcome", ["handback", "seat-roll"])
def test_a_pass_landing_before_release_waits_then_reruns_only_the_release(tmp_path, monkeypatch, capsys, outcome):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    mark = []

    def land_pass():
        rig.pass_record("ROW-1", "abc123")
        mark.extend(rig.events())

    finish_then(monkeypatch, land_pass)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", outcome)
    assert code == 3, out + err
    assert out == ""
    assert err.splitlines() == ["loop_adapter_pass_live ROW-1 abc123 -- written=done; release not written"]
    assert rig.events() == mark
    assert len([event for event in rig.events("ROW-1") if event.kind == "loop.done"]) == 1
    assert open_hand_off(rig, "ROW-1") is None
    assert rig.row("ROW-1")["status"] == "claimed" and rig.row("ROW-1")["claim"] == H1
    other = rig.row_item_run("claim", "ROW-1", "--seat", H2, "--ttl", "43200")
    assert other.returncode != 0, other.stdout + other.stderr
    assert rig.events() == mark

    rig.pass_end("ROW-1", "abc123")
    before = rig.events("ROW-1")
    again = rig.run("handback", "ROW-1", outcome)
    assert again.returncode == 0, again.stderr
    assert again.stdout == line("handback", "ROW-1", "written=release", op, H1, f"outcome={outcome}")
    assert [(event.kind, event.payload, event.idempotency_key) for event in rig.events("ROW-1")[len(before):]] == [
        ("item.state", {"status": "open"}, f"loop:ROW-1:build:{op}:release")]
    mark = rig.events()
    completed = rig.run("handback", "ROW-1", outcome)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == line("handback", "ROW-1", "no-op", op, H1, f"outcome={outcome}")
    assert rig.events() == mark


def test_a_note_at_the_release_key_refuses_on_every_rerun(tmp_path, monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    key = f"loop:ROW-1:build:{op}:release"
    mark = []

    def occupy_release():
        rig.cli("note", "ROW-1", "not a release", "--idempotency-key", key)
        mark.extend(rig.events())

    finish_then(monkeypatch, occupy_release)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 3, out + err
    assert out == ""
    assert err.startswith("loop_adapter_ledger_refused ROW-1 -- "), err
    assert rig.events() == mark
    assert rig.row("ROW-1")["status"] == "claimed" and rig.row("ROW-1")["claim"] == H1
    again = rig.run("handback", "ROW-1", "handback")
    assert again.returncode == 3, again.stdout + again.stderr
    assert again.stdout == ""
    assert again.stderr == err
    assert rig.events() == mark
    assert rig.row("ROW-1")["status"] == "claimed" and rig.row("ROW-1")["claim"] == H1


@pytest.mark.parametrize("plant,pass_id", [
    (lambda rig: rig.old_claim("ROW-1", "def456"), "def456"),
    (lambda rig: rig.pass_record("ROW-1", "abc789", version="v3"), "abc789"),
    (lambda rig: rig.append("item.note", {"text": "ticket-pass:v2 {}"}, "ROW-1", key="ticket-pass/ROW-1/XYZ/record"),
     None),
    (lambda rig: rig.append("item.note", {"text": "a plain note"}, "ROW-1", key="ticket-pass/ROW-1/abc/record"),
     "abc"),
], ids=["HB3-old-shape-claim", "HB3-v3-record", "unreadable-pass-id", "record-key-plain-text"])
def test_hb3_a_pass_record_the_adapter_cannot_read_counts_as_live(tmp_path, plant, pass_id):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    planted = plant(rig)
    before = rig.events()
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 3, done.stdout + done.stderr
    expected = pass_id or f"event-{planted.id}"
    assert done.stderr.splitlines() == [f"loop_adapter_pass_live ROW-1 {expected}"]
    assert rig.events() == before


def test_hb4_a_caller_that_does_not_hold_the_claim_writes_nothing(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    before = rig.events()
    done = rig.run("handback", "ROW-1", "handback", seat="roll-2")
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == ["loop_adapter_claim_lost ROW-1"]
    assert rig.events() == before


def take_over(rig, item, holder):
    """Another holder takes the row: a bare state open, then that holder's claim."""
    rig.state(item, "open")
    rig.claim(item, holder)


def test_hb4_the_claim_moving_before_the_loop_done_writes_neither_it_nor_the_release(tmp_path, monkeypatch,
                                                                                    capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    original = loop.finish_operation

    def raced(*args, **kwargs):
        take_over(rig, "ROW-1", H2)
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "finish_operation", raced)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 3, out + err
    assert err.splitlines()[0].startswith("loop_adapter_claim_lost ROW-1"), err
    events = rig.events("ROW-1")
    assert not [event for event in events if event.kind == "loop.done"]
    assert not [event for event in events if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]
    assert open_hand_off(rig, "ROW-1") is not None


@pytest.mark.parametrize("setup", ["unmanaged", "managed-no-hand-off"])
def test_hb5_a_handback_with_no_hand_off_and_nothing_to_finish_refuses(tmp_path, setup):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    if setup == "managed-no-hand-off":
        rig.take("ROW-1", H1)
    before = rig.events()
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == ["loop_adapter_no_handoff ROW-1"]
    assert rig.events() == before


@pytest.mark.parametrize("seat,holder", [("roll-1", H1), ("roll-2", H2)])
def test_hb6_a_rerun_after_the_loop_done_writes_only_the_release_then_nothing(tmp_path, seat, holder):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    with rig.lib() as lg:  # the state a handback stopped in after its loop.done
        loop.finish_operation(lg, "ROW-1", "build", op, outcome="handback", holder=H1)
    before = rig.events("ROW-1")
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 0, done.stderr
    new = rig.events("ROW-1")[len(before):]
    assert [(event.kind, event.payload, event.idempotency_key) for event in new] == [
        ("item.state", {"status": "open"}, f"loop:ROW-1:build:{op}:release")]
    assert done.stdout == line("handback", "ROW-1", "written=release", op, H1, "outcome=handback")
    mark = rig.events()
    again = rig.run("handback", "ROW-1", "handback", seat=seat)
    assert again.returncode == 0, again.stderr
    assert again.stdout == line("handback", "ROW-1", "no-op", op, holder, "outcome=handback")
    assert rig.events() == mark


@pytest.mark.parametrize("between", ["pass-live", "claim-moved"])
def test_a_release_left_to_finish_still_waits_for_the_pass_and_the_claim(tmp_path, between):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    with rig.lib() as lg:  # the state a handback stopped in after its loop.done
        loop.finish_operation(lg, "ROW-1", "build", op, outcome="handback", holder=H1)
    if between == "pass-live":
        rig.pass_record("ROW-1", "fed321")
        expected = "loop_adapter_pass_live ROW-1 fed321"
    else:
        take_over(rig, "ROW-1", H2)
        expected = "loop_adapter_claim_lost ROW-1"
    before = rig.events()
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == [expected]
    assert rig.events() == before


def test_hb7_another_holder_claiming_before_the_release_skips_it_and_says_so(tmp_path, monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    original = loop.finish_operation

    def then_raced(*args, **kwargs):
        event = original(*args, **kwargs)
        take_over(rig, "ROW-1", H2)
        return event

    monkeypatch.setattr(loop, "finish_operation", then_raced)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 0, out + err
    assert out == line("handback", "ROW-1", "written=done", op, H1, "outcome=handback", f"release=skipped:{H2}")
    events = rig.events("ROW-1")
    assert [event.payload["outcome"] for event in events if event.kind == "loop.done"] == ["handback"]
    assert not [event for event in events if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]
    assert rig.row("ROW-1")["status"] == "claimed" and rig.row("ROW-1")["owner"] == H2


def test_hb8_a_successor_holding_the_claim_closes_the_dead_hand_off_as_seat_lost(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")  # roll-1, which then dies
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    take_over(rig, "ROW-1", H2)  # the operator's bare state open, then the successor's claim
    before = rig.events("ROW-1")
    done = rig.run("handback", "ROW-1", "seat-lost", seat="roll-2")
    assert done.returncode == 0, done.stderr
    new = rig.events("ROW-1")[len(before):]
    assert kinds(new) == [("loop.done", 1)]
    assert new[0].payload["outcome"] == "seat-lost" and new[0].payload["operation_id"] == op
    assert not [event for event in rig.events("ROW-1") if event.idempotency_key.endswith(":release")]
    assert rig.row("ROW-1")["owner"] == H2
    assert done.stdout == line("handback", "ROW-1", "written=done", op, H2, "outcome=seat-lost")
    mark = rig.events()
    rerun = rig.run("handback", "ROW-1", "seat-lost", seat="roll-2")
    assert rerun.returncode == 0, rerun.stderr
    assert rerun.stdout == line("handback", "ROW-1", "no-op", op, H2, "outcome=seat-lost")
    assert rig.events() == mark
    again = rig.run("hand-off", "ROW-1", seat="roll-2")
    assert again.returncode == 0, again.stderr
    assert open_hand_off(rig, "ROW-1").payload["operation_id"] == f"build-{new[0].id}"


@pytest.mark.parametrize("outcome", ["handback", "seat-roll"])
def test_b2_a_releasing_handback_after_a_seat_lost_refuses_no_handoff(tmp_path, outcome):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    take_over(rig, "ROW-1", H2)
    lost = rig.run("handback", "ROW-1", "seat-lost", seat="roll-2")
    assert lost.returncode == 0, lost.stderr
    before = rig.events()
    # The operation finished as seat-lost; a handback naming another outcome has nothing to end or release.
    done = rig.run("handback", "ROW-1", outcome, seat="roll-2")
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == ["loop_adapter_no_handoff ROW-1"]
    assert done.stdout == ""
    assert rig.events() == before
    assert rig.row("ROW-1")["status"] == "claimed" and rig.row("ROW-1")["owner"] == H2


def test_b2_a_finished_hand_off_this_adapter_did_not_write_leaves_no_release_to_finish(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    event = rig.foreign_hand_off("ROW-1", H1, controller="person-x")
    with rig.lib() as lg:  # finished by its own writer, as the holder
        loop.finish_operation(lg, "ROW-1", "build", event.payload["operation_id"], outcome="handback", holder=H1)
    before = rig.events()
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == ["loop_adapter_no_handoff ROW-1"]
    assert done.stdout == ""
    assert rig.events() == before


def test_hb8_a_seat_lost_rerun_after_the_claim_moved_on_is_still_a_no_op(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    take_over(rig, "ROW-1", H2)
    lost = rig.run("handback", "ROW-1", "seat-lost", seat="roll-2")
    assert lost.returncode == 0, lost.stderr
    take_over(rig, "ROW-1", "person-1")  # the claim then moves on to a third holder
    mark = rig.events()
    rerun = rig.run("handback", "ROW-1", "seat-lost", seat="roll-2")
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert rerun.stdout == line("handback", "ROW-1", "no-op", op, H2, "outcome=seat-lost")
    assert rig.events() == mark


@pytest.mark.parametrize("outcome", ["merged", "", "seat roll", "Handback", "seat-roll "])
def test_hb9_an_outcome_outside_the_set_is_a_usage_refusal_before_any_read(tmp_path, outcome):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    before = rig.events()
    # Nothing pinned and no database: a read would refuse by another name first.
    env = {name: value for name, value in rig.env(None).items() if name != "LEDGER_DB"}
    done = rig.run("handback", "ROW-1", outcome, env=env)
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stderr.startswith("loop_adapter_usage -- the outcome is exactly one of"), done.stderr
    assert rig.events() == before


def test_a_handback_of_a_hand_off_this_adapter_did_not_write_refuses(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    event = rig.foreign_hand_off("ROW-1", H1, controller="person-x")
    before = rig.events()
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 3
    assert done.stderr.splitlines() == [f"loop_adapter_handoff_open ROW-1 {event.payload['operation_id']}"]
    assert rig.events() == before


# --- grammar, races and the ledger --------------------------------------------


@pytest.mark.parametrize("item", ["rm-ROW-1", "RM-ROW-1", "ROW-1-r2fix", "ROW-1-fix-r2", "-ROW", "ROW 1",
                                  "ROW/1", "x" * 201])
def test_an_item_id_outside_the_row_grammar_is_refused_before_any_read(tmp_path, item):
    rig = Rig(tmp_path)
    before = rig.events()
    done = rig.run("hand-off", item, env=rig.env(None))
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stderr.startswith("loop_adapter_bad_item ") or done.stderr.startswith("loop_adapter_usage -- ")
    assert rig.events() == before


def test_the_item_grammar_is_row_items():
    adapter = load_adapter()
    spec = importlib.util.spec_from_file_location("row_item_for_parity", SCRIPTS / "row_item.py")
    row_item = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = row_item  # its dataclasses resolve their module by name
    spec.loader.exec_module(row_item)
    assert adapter.LABEL_RE.pattern == row_item.LABEL_RE.pattern
    assert (adapter.ROUND_END_RE.pattern, adapter.ROUND_END_RE.flags) == (
        row_item.ROUND_END_RE.pattern, row_item.ROUND_END_RE.flags)
    assert (adapter.ROUND_FIX_RE.pattern, adapter.ROUND_FIX_RE.flags) == (
        row_item.ROUND_FIX_RE.pattern, row_item.ROUND_FIX_RE.flags)


def test_another_holders_claim_landing_before_the_take_writes_nothing(tmp_path, monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    original = loop.take_item
    planted = {}

    def raced(*args, **kwargs):
        planted["event"] = rig.claim("ROW-1", H2)
        planted["events"] = rig.events()
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "take_item", raced)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "hand-off", "ROW-1")
    assert code == 3, out + err
    assert err.splitlines()[0].startswith("loop_adapter_ledger_refused ROW-1 -- item already claimed by " + H2)
    assert rig.events() == planted["events"]
    assert open_hand_off(rig, "ROW-1") is None


@pytest.mark.parametrize("status", ["closed", "blocked"])
def test_a_close_or_block_committed_after_the_pre_check_is_refused_under_the_takes_lock(tmp_path, monkeypatch,
                                                                                     capsys, status):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    original = loop.take_item
    planted = {}

    def raced(*args, **kwargs):
        # A normal ledger state write, committed by another process after the adapter's read.
        rig.cli("state", "ROW-1", "--status", status)
        planted["events"] = rig.events()
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "take_item", raced)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "hand-off", "ROW-1")
    assert code == 3, out + err
    assert err.splitlines() == [f"loop_adapter_item_{status} ROW-1"]
    assert out == ""
    assert rig.events() == planted["events"], "nothing is written over the other writer's state"
    assert rig.row("ROW-1")["status"] == status
    assert open_hand_off(rig, "ROW-1") is None


def test_the_same_seats_hand_off_landing_after_the_pre_check_is_a_no_op_under_the_takes_lock(tmp_path,
                                                                                            monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    original = loop.take_item
    planted = {}

    def raced(*args, **kwargs):
        rig.hand_off("ROW-1")  # the same seat's other call, in another process, lands first
        planted["events"] = rig.events()
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "take_item", raced)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "hand-off", "ROW-1")
    assert code == 0, out + err
    op = f"build-{managed_id(rig, 'ROW-1')}"
    assert out == line("hand-off", "ROW-1", "no-op", op, H1, f"db={rig.db}", f"cli={LEDGER_CLI}")
    assert rig.events() == planted["events"], "no second take"
    # The handed-off claim stays unstamped, so it never runs out under the session.
    states = [event for event in rig.events("ROW-1") if event.kind == "item.state"]
    assert states[-1].payload == {"status": "claimed", "claim": H1}


def test_a_block_committed_between_the_take_and_the_intent_is_refused_under_the_intents_lock(tmp_path, monkeypatch,
                                                                                           capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    original = loop.claim_operation
    planted = {}

    def raced(*args, **kwargs):
        rig.cli("state", "ROW-1", "--status", "blocked")  # another process, after the take
        planted["events"] = rig.events()
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "claim_operation", raced)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "hand-off", "ROW-1")
    assert code == 3, out + err
    assert err.splitlines() == ["loop_adapter_item_blocked ROW-1"]
    assert out == ""
    assert rig.events() == planted["events"], "no hand-off on a blocked row"
    assert open_hand_off(rig, "ROW-1") is None
    assert rig.row("ROW-1")["status"] == "blocked"


@pytest.mark.parametrize("writer", ["adapter-process", "library-same-operation"])
def test_the_same_seats_hand_off_landing_between_the_take_and_the_intent_is_refused_by_name(tmp_path, monkeypatch,
                                                                                         capsys, writer):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    original = loop.claim_operation
    planted = {}

    def raced(*args, **kwargs):
        if writer == "adapter-process":
            rig.hand_off("ROW-1")  # the same seat's other call, in another process, takes and hands off first
        else:
            with rig.lib() as other:  # the same holder's hand-off, on its own connection, under this call's id
                original(other, "ROW-1", "build", f"build-{managed_id(rig, 'ROW-1')}", holder=H1, hand_off=True,
                         controller="director", seams=dict(SEAMS))
        planted["events"] = rig.events()
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "claim_operation", raced)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "hand-off", "ROW-1")
    op = f"build-{managed_id(rig, 'ROW-1')}"
    # The other hand-off carries this call's own operation id, so the ledger reads this call's intent as an exact
    # retry and refuses nothing (created false); only the adapter's check under the intent's lock refuses it.
    assert open_hand_off(rig, "ROW-1").payload["operation_id"] == op
    assert code == 3, out + err
    assert err.splitlines() == [f"loop_adapter_handoff_open ROW-1 {op}"]
    assert out == ""
    assert rig.events() == planted["events"], "the intent is never retried over the other call's"
    states = [event for event in rig.events("ROW-1") if event.kind == "item.state"]
    assert states[-1].payload == {"status": "claimed", "claim": H1}


def finish_then(monkeypatch, write):
    """Land WRITE right after the handback's build result commits, before its release."""
    original = loop.finish_operation

    def raced(*args, **kwargs):
        event = original(*args, **kwargs)
        write()
        return event

    monkeypatch.setattr(loop, "finish_operation", raced)


def build_done_id(rig, item):
    return [event.id for event in rig.events(item) if event.kind == "loop.done"][-1]


def test_the_same_seats_next_hand_off_before_the_release_is_never_released(tmp_path, monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    finish_then(monkeypatch, lambda: rig.hand_off("ROW-1"))  # the seat's next hand-off, in another process
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 0, out + err
    assert out == line("handback", "ROW-1", "written=done", op, H1, "outcome=handback", f"release=skipped:{H1}")
    events = rig.events("ROW-1")
    assert not [event for event in events if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]
    newer = open_hand_off(rig, "ROW-1")
    assert newer is not None and newer.payload["operation_id"] == f"build-{build_done_id(rig, 'ROW-1')}"
    assert rig.row("ROW-1")["status"] == "claimed" and rig.row("ROW-1")["claim"] == H1
    # Another seat cannot then claim the row from under its open hand-off.
    mark = rig.events()
    other = rig.row_item_run("claim", "ROW-1", "--seat", H2, "--ttl", "43200")
    assert other.returncode != 0, other.stdout + other.stderr
    assert rig.events() == mark
    assert rig.row("ROW-1")["claim"] == H1


def test_the_same_holders_next_take_before_the_release_moves_the_claim_generation(tmp_path, monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    finish_then(monkeypatch, lambda: rig.take("ROW-1", H1))  # a next hand-off, stopped after its take
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 0, out + err
    assert out == line("handback", "ROW-1", "written=done", op, H1, "outcome=handback", f"release=skipped:{H1}")
    assert not [event for event in rig.events("ROW-1")
                if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]
    assert rig.row("ROW-1")["status"] == "claimed" and rig.row("ROW-1")["claim"] == H1


def test_a_newer_hand_off_that_wrote_no_claim_is_never_released(tmp_path, monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.take("ROW-1", H1)  # a live, stamped claim
    rig.state("ROW-1", "open")  # bare, before the hand-off: the operation leaves the row open and writes no claim
    with rig.lib() as lg:
        op = "build-%d" % lg.event_by_key("loop:ROW-1:managed").id
        loop.claim_operation(lg, "ROW-1", "build", op, holder=H1, hand_off=True, controller="director",
                             seams=dict(SEAMS))

    def newer():
        # The same holder's next hand-off writes no claim either, so the claim generation stays.
        with rig.lib() as lg:
            loop.claim_operation(lg, "ROW-1", "build", f"build-{build_done_id(rig, 'ROW-1')}", holder=H1,
                                 hand_off=True, controller="director", seams=dict(SEAMS))

    finish_then(monkeypatch, newer)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 3, out + err
    # The row is open by a person's bare write, not claimed by a holder: the release refuses by name.
    assert err.splitlines() == ["loop_adapter_item_moved ROW-1 open -- written=done; release not written"]
    assert out == ""
    assert not [event for event in rig.events("ROW-1")
                if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]
    assert open_hand_off(rig, "ROW-1") is not None


def test_a_handback_whose_build_result_wrote_no_restamp_still_releases(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    # The same holder's live, stamped claim over the hand-off's unstamped one: the build result restamps nothing.
    rig.take("ROW-1", H1)
    before = rig.events("ROW-1")
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 0, done.stdout + done.stderr
    new = rig.events("ROW-1")[len(before):]
    assert [(event.kind, event.idempotency_key) for event in new] == [
        ("loop.done", f"loop:ROW-1:build:{op}:done"), ("item.state", f"loop:ROW-1:build:{op}:release")]
    assert done.stdout == line("handback", "ROW-1", "written=done,release", op, H1, "outcome=handback")


def test_a_rerun_after_a_person_blocked_the_row_refuses_and_leaves_it_blocked(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    with rig.lib() as lg:  # the state a handback stopped in after its loop.done
        loop.finish_operation(lg, "ROW-1", "build", op, outcome="handback", holder=H1)
    rig.cli("state", "ROW-1", "--status", "blocked")  # a person holds the row
    before = rig.events()
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == ["loop_adapter_item_moved ROW-1 blocked -- release not written"]
    assert done.stdout == ""
    assert rig.events() == before, "the release never writes over the block"
    assert rig.row("ROW-1")["status"] == "blocked"
    # The hold stands: the next hand-off is still refused by it.
    again = rig.run("hand-off", "ROW-1")
    assert again.returncode == 3, again.stdout + again.stderr
    assert again.stderr.splitlines() == ["loop_adapter_item_blocked ROW-1"]
    assert rig.events() == before


def test_a_block_while_the_hand_off_is_open_is_never_released(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    rig.cli("state", "ROW-1", "--status", "blocked")  # a person holds the row during the session
    before = rig.events("ROW-1")
    done = rig.run("handback", "ROW-1", "handback")
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.splitlines() == ["loop_adapter_item_moved ROW-1 blocked -- written=done; release not written"]
    assert done.stdout == ""
    new = rig.events("ROW-1")[len(before):]
    assert [(event.kind, event.payload.get("outcome")) for event in new] == [("loop.done", "handback")]
    assert rig.row("ROW-1")["status"] == "blocked"
    assert open_hand_off(rig, "ROW-1") is None
    mark = rig.events()
    rerun = rig.run("handback", "ROW-1", "handback")
    assert rerun.returncode == 3, rerun.stdout + rerun.stderr
    assert rerun.stderr.splitlines() == ["loop_adapter_item_moved ROW-1 blocked -- release not written"]
    assert rig.events() == mark
    assert not [event for event in rig.events("ROW-1") if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]


@pytest.mark.parametrize("status", ["blocked", "open", "claimed"])
def test_a_status_write_between_the_build_result_and_the_release_refuses_the_release(tmp_path, monkeypatch, capsys,
                                                                                    status):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    # A person's state write, by the ledger CLI in another process, after the build result commits.
    finish_then(monkeypatch, lambda: rig.cli("state", "ROW-1", "--status", status))
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 3, out + err
    assert err.splitlines() == [f"loop_adapter_item_moved ROW-1 {status} -- written=done; release not written"]
    assert out == ""
    events = rig.events("ROW-1")
    assert [event.payload["outcome"] for event in events if event.kind == "loop.done"] == ["handback"]
    assert not [event for event in events if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]
    assert rig.row("ROW-1")["status"] == status
    # A rerun refuses the same way and writes nothing.
    mark = rig.events()
    rerun = rig.run("handback", "ROW-1", "handback")
    assert rerun.returncode == 3, rerun.stdout + rerun.stderr
    assert rerun.stderr.splitlines() == [f"loop_adapter_item_moved ROW-1 {status} -- release not written"]
    assert rig.events() == mark


def test_a_block_naming_the_holder_between_the_build_result_and_the_release_refuses_the_release(tmp_path,
                                                                                               monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    finish_then(monkeypatch, lambda: rig.cli("state", "ROW-1", "--status", "blocked", "--claim", H1))
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 3, out + err
    assert err.splitlines() == ["loop_adapter_item_moved ROW-1 blocked -- written=done; release not written"]
    assert out == ""
    assert not [event for event in rig.events("ROW-1")
                if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]
    assert rig.row("ROW-1")["status"] == "blocked"


def test_an_open_status_naming_the_holder_between_the_build_result_and_the_release_refuses_the_release(
        tmp_path, monkeypatch, capsys):
    # The status half of the release guard: an open row that still names the holder passes the owner-or-claim
    # clause, so only the status check refuses it.
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    finish_then(monkeypatch, lambda: rig.cli("state", "ROW-1", "--status", "open", "--claim", H1))
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 3, out + err
    assert err.splitlines() == ["loop_adapter_item_moved ROW-1 open -- written=done; release not written"]
    assert out == ""
    events = rig.events("ROW-1")
    assert [event.payload["outcome"] for event in events if event.kind == "loop.done"] == ["handback"]
    assert not [event for event in events if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]
    assert rig.row("ROW-1")["status"] == "open" and rig.row("ROW-1")["claim"] == H1


def test_a_loop_close_between_the_build_result_and_the_release_refuses_the_release(tmp_path, monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    rig.hand_off("ROW-1")
    op = open_hand_off(rig, "ROW-1").payload["operation_id"]
    finish = loop.finish_operation  # the real writer; the raced one below lands the close after the build result

    def close():
        with rig.lib() as lg:
            loop.claim_operation(lg, "ROW-1", "merge", "merge-fixture", holder=H1)
            merged = finish(lg, "ROW-1", "merge", "merge-fixture", outcome="merged", holder=H1)
            loop.close_item(lg, "ROW-1", merged.id, idempotency_key="loop:ROW-1:closed", holder=H1)

    finish_then(monkeypatch, close)
    code, out, err = run_in_process(rig, monkeypatch, capsys, "handback", "ROW-1", "handback")
    assert code == 3, out + err
    assert err.splitlines()[0].startswith("loop_adapter_ledger_refused ROW-1 -- reserved-transition:loop-close"), err
    assert out == ""
    assert not [event for event in rig.events("ROW-1")
                if event.idempotency_key == f"loop:ROW-1:build:{op}:release"]
    assert rig.row("ROW-1")["status"] == "closed"


def test_a_database_the_ledger_cannot_open_is_a_named_failure(tmp_path):
    rig = Rig(tmp_path)
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"not a database at all" * 64)
    done = rig.run("hand-off", "ROW-1", LEDGER_DB=str(garbage))
    assert done.returncode == 3, done.stdout + done.stderr
    assert done.stderr.startswith("loop_adapter_ledger_failed ROW-1 "), done.stderr
    assert len(done.stderr.splitlines()) == 1


def test_the_adapter_writes_no_pass_record_spec_link_close_or_child_of(tmp_path):
    rig = Rig(tmp_path)
    rig.file("ROW-1")
    before = len(rig.events())
    rig.hand_off("ROW-1")
    back = rig.run("handback", "ROW-1", "handback")
    assert back.returncode == 0, back.stderr
    written = rig.events()[before:]
    assert {event.kind for event in written} <= {"loop.managed", "loop.intent", "loop.done", "item.state"}
    assert all(event.payload.get("status") != "closed" for event in written if event.kind == "item.state")
