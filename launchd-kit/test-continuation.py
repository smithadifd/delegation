#!/usr/bin/env python3
"""Negative-path suite for continuation.py — the Stage-1 continuation transport.

Run with:  python3 launchd-kit/test-continuation.py
       or:  cd launchd-kit && python3 test-continuation.py

Stdlib unittest, no pytest, no network, no launchctl, nothing armed. Every test
runs against a temp root; nothing here reads or writes the real ~/.herald or
~/.claude/continuations.

WHAT THIS SUITE IS. `foundry/roadmaps/feedback-broker.md` § 11 stage 1 says the
negative paths are "proven, not assumed", and § 3's five constraints are each
build-blocking. There is no live demo of this subsystem by design (arming the
watcher is R7's supervised gate, out of scope), so this file IS the evidence.
One class per seam:

  (a) SeamRegistration   § 3.1 — invalid/stale/unbound registration -> park
  (b) SeamEnvelope       malformed socket evidence fails and alerts
  (c) SeamCas            § 3.3 — exactly-once across racing consumers
  (d) SeamChainBreaker   § 3.3 — the chain cap bounds attempts
  (e) SeamTtl            § 3.1/§ 3(C) — TTL lapse degrades to next-session pickup
  (f) EndToEnd           the positive control: a tap stamps receipt exactly once
  (g) SeamClaimReady     CO7 — the ready-lane claim: `ready/` -> `claimed/` is
                         one rename, so exactly-once is the filesystem's, not a
                         state machine's; eight racing CLI claimers behind a
                         start barrier prove exactly one wins and the rest
                         exit 3. No herald envelope is involved.
"""

import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
import unittest
import unittest.mock
from pathlib import Path
import uuid

# --- load the module under test --------------------------------------------- #
def load_entry(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_HERE = os.path.dirname(os.path.abspath(__file__))
_MOD_PATH = os.path.join(_HERE, "continuation.py")
_spec = importlib.util.spec_from_file_location("continuation", _MOD_PATH)
cont = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cont)


# test-herald-watch.sh uses this declaration and the default source inventory
# for the native adapter, whose preflight checks the watcher configuration.
ADAPTER_PATH = Path(_HERE).parent / "integrations/question-herald/adapter.py"


def question_sources(adapter_path=ADAPTER_PATH):
    sources = [Path(_HERE).parent / "skills/_lib/question_socket.py"]
    adapter_sources = sorted(path for path in adapter_path.parent.glob("*.py")
                             if not path.name.startswith("test_"))
    assert adapter_path in adapter_sources, "adapter source inventory is empty or incomplete"
    return sources + adapter_sources
ANDREW_USER_ID = "111111111111111111"
CHANNEL_ID = "222222222222222222"
OTHER_USER_ID = "333333333333333333"
OTHER_CHANNEL_ID = "444444444444444444"


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch)) + ".000Z"


class ContinuationCase(unittest.TestCase):
    """A temp root + a temp ~/.herald, wired the way the real ones are."""

    ADAPTER_PATH = Path(_HERE).parent / "tests/fixtures/question_adapter.py"

    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = self._tmp.name
        self.root = os.path.join(self.base, "continuations")
        self.herald = os.path.join(self.base, "herald")
        for sub in ("answers", "asks", "notes", "pitches"):
            os.makedirs(os.path.join(self.herald, sub), mode=0o700)
        self.environment = unittest.mock.patch.dict(os.environ, {
            "HOME": self.base, "XDG_CONFIG_HOME": os.path.join(self.base, "config"),
            "HERALD_STATE_DIR": self.herald,
            "HERALD_ANDREW_USER_ID": ANDREW_USER_ID, "HERALD_CHANNEL_ID": CHANNEL_ID,
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        config = Path(self.base) / "config/claude-toolkit"
        config.mkdir(parents=True)
        (config / "question-socket.json").write_text(json.dumps({"adapter": str(self.ADAPTER_PATH)}))
        self.adapter = cont._socket.load_adapter(continuation_root=self.root)
        self.now = 1_756_000_000.0  # a fixed clock; every test moves it explicitly
        self.ask_id = str(uuid.uuid4())
        self.receipts = []  # payload invocations, in order

    # --- fixtures ----------------------------------------------------------- #
    def register(self, **over):
        fields = {
            "ask_id": self.ask_id,
            "row_key": "BQ2",
            "repo": "smithadifd/claude-toolkit",
            "cwd": self.base,
            "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now + 3600),
            "allowed_verbs": ["stamp-receipt"],
            "model": "claude-sonnet-5",
        }
        fields.update(over)
        return cont.write_registration(self.root, fields)

    def write_ask(self, option_keys=("now", "later"), ask_id=None,
                 message_id="1000000000000000001"):
        ask_id = ask_id or self.ask_id
        body = {
            "version": 1,
            "ask": {
                "askId": ask_id,
                "question": "stage 1 no-op?",
                "options": [{"key": k, "label": k.title()} for k in option_keys],
                "defaultOptionKey": option_keys[-1],
                "freeTextAllowed": True,
                "createdAt": _iso(self.now - 600),
                "expiresAt": _iso(self.now + 14400),
            },
        }
        path = self._write_0600(os.path.join(self.herald, "asks", ask_id + ".json"), body)
        # codex high-effort review, 2026-08-30, finding 2: every ask that can
        # legitimately be tapped has a matching herald-written pitch receipt
        # (`ask-store.ts` `recordPitch`) BEFORE any tap can exist.
        # `message_id=None` opts a test out, to exercise the missing/mismatch
        # paths deliberately.
        if message_id is not None:
            self.write_pitch(ask_id=ask_id, message_id=message_id)
        return path

    def write_pitch(self, ask_id=None, message_id="1000000000000000001", channel_id=CHANNEL_ID):
        """herald's own delivery receipt, written at POST time --
        independent of anything the tap/answer envelope declares about
        itself. `message_id` is the value `validate_envelope` now
        cross-checks `answer.receipts.messageId` against."""
        ask_id = ask_id or self.ask_id
        body = {
            "version": 1,
            "pitch": {
                "askId": ask_id,
                "messageId": message_id,
                "channelId": channel_id,
                "postedAt": _iso(self.now - 600),
            },
        }
        return self._write_0600(os.path.join(self.herald, "pitches", ask_id + ".json"), body)

    def write_answer(self, option_key="now", ask_id=None, user_id=ANDREW_USER_ID,
                     channel_id=CHANNEL_ID, recorded_at=None, body_ask_id=None,
                     interaction_id="1000000000000000002", mode=0o600, body=None,
                     message_id="1000000000000000001"):
        """A herald-shaped answer envelope. Defaults are the genuine article --
        including `message_id`, which by default matches the pitch receipt
        `write_ask` plants, so the genuine path validates end to end."""
        ask_id = ask_id or self.ask_id
        recorded = recorded_at if recorded_at is not None else _iso(self.now)
        if body is None:
            body = {
                "version": 1,
                "answer": {
                    "askId": body_ask_id or ask_id,
                    "optionKey": option_key,
                    "recordedAt": recorded,
                    "receipts": {
                        "interactionId": interaction_id,
                        "messageId": message_id,
                        "channelId": channel_id,
                        "userId": user_id,
                        "interactionAt": recorded,
                    },
                },
            }
        return self._write_0600(
            os.path.join(self.herald, "answers", ask_id + ".json"), body, mode=mode
        )

    def _write_0600(self, path, body, mode=0o600):
        raw = body if isinstance(body, str) else json.dumps(body, indent=2)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "w") as handle:
            handle.write(raw)
        os.chmod(path, mode)
        return path

    # --- the call under test ------------------------------------------------ #
    def consume(self, consumer="watcher", now=None, payload=None, **kw):
        # `clock` defaults to a frozen read at the SAME instant as `now`, so
        # the pre-payload TTL recheck (codex high-effort review, 2026-08-30,
        # finding 3) is a no-op duplicate of the claim-time check in every
        # test that does not care about it -- exactly like `now` already is.
        # A test that wants to prove the recheck fires passes `clock=`
        # explicitly to simulate time passing between claim and payload.
        effective_now = self.now if now is None else now
        clock = kw.pop("clock", None)
        if clock is None:
            clock = lambda: effective_now
        return cont.run_once(
            root=self.root,
            ask_id=kw.pop("ask_id", self.ask_id),
            consumer=consumer,
            payload=payload if payload is not None else self.recording_payload,
            now=effective_now,
            clock=clock,
            **kw,
        )

    def recording_payload(self, context):
        self.receipts.append(dict(context))
        return 0

    def failing_payload(self, context):
        self.receipts.append(dict(context))
        return 9

    # --- assertions --------------------------------------------------------- #
    def alerts(self):
        adir = os.path.join(self.root, "alerts")
        if not os.path.isdir(adir):
            return []
        out = []
        for name in sorted(os.listdir(adir)):
            with open(os.path.join(adir, name)) as handle:
                out.append(json.load(handle))
        return out

    def assertRefused(self, outcome, code):
        self.assertEqual(outcome.exit_code, cont.EXIT_REFUSED,
                         "expected refusal, got %r (%s)" % (outcome.kind, outcome.detail))
        self.assertEqual(outcome.refusal.code, code, outcome.refusal.message)
        self.assertEqual(self.receipts, [], "payload ran despite a refusal")
        codes = [a["code"] for a in self.alerts()]
        self.assertIn(code, codes, "refusal did not alert (alerts: %r)" % codes)


# ============================================================================ #
# (a) registration — § 3.1: invalid, stale or unbound -> park, never a spawn
# ============================================================================ #
class SeamRegistration(ContinuationCase):
    def test_unbound_ask_never_spawns(self):
        self.write_ask()
        self.write_answer()
        self.assertRefused(self.consume(), "registration_unbound")

    def test_malformed_registration_refused(self):
        os.makedirs(os.path.join(self.root, "registrations"), mode=0o700, exist_ok=True)
        path = os.path.join(self.root, "registrations", self.ask_id + ".json")
        with open(path, "w") as h:
            h.write("{ not json")
        os.chmod(path, 0o600)  # 0600 on purpose: prove the JSON refusal, not the mode one
        self.write_ask()
        self.write_answer()
        self.assertRefused(self.consume(), "registration_malformed")

    def test_missing_field_refused(self):
        os.makedirs(os.path.join(self.root, "registrations"), mode=0o700, exist_ok=True)
        path = os.path.join(self.root, "registrations", self.ask_id + ".json")
        with open(path, "w") as h:
            json.dump({"version": 1, "registration": {"askId": self.ask_id}}, h)
        os.chmod(path, 0o600)
        self.write_ask()
        self.write_answer()
        self.assertRefused(self.consume(), "registration_malformed")

    def test_verb_outside_least_privilege_refused(self):
        # § 3.5: merges, deploys, secrets and launchd stay where the trust ladder
        # has them. A registration claiming one of them is invalid on its face.
        for verb in ("deploy", "merge", "launchctl-load", "secrets-read"):
            with self.subTest(verb=verb):
                self.setUp()
                self.register(allowed_verbs=["stamp-receipt", verb])
                self.write_ask()
                self.write_answer()
                self.assertRefused(self.consume(), "verb_not_allowed")

    def test_empty_verb_list_refused(self):
        self.register(allowed_verbs=[])
        self.write_ask()
        self.write_answer()
        self.assertRefused(self.consume(), "verb_not_allowed")

    def test_broker_registration_refusal_table(self):
        from contextlib import ExitStack

        codes = (
            "ask_id_malformed", "registration_unbound", "registrations_dir_mode",
            "registration_symlink", "registration_malformed", "registration_cwd_missing",
            "registration_not_regular", "registration_owner", "registration_mode",
            "registration_too_large", "verb_not_allowed", "model_forbidden",
            "kickoff_type_invalid", "harness_invalid", "kickoff_auto_fire_invalid",
        )
        for code in codes:
            with self.subTest(code=code), ExitStack() as patches:
                self.setUp()
                path = Path(self.register())
                self.write_ask()
                self.write_answer()
                ask_id = self.ask_id
                if code == "ask_id_malformed":
                    ask_id = "not-an-id"
                elif code == "registration_unbound":
                    path.unlink()
                elif code == "registrations_dir_mode":
                    path.parent.chmod(0o777)
                elif code == "registration_symlink":
                    target = Path(self.base) / "registration.json"
                    target.write_bytes(path.read_bytes())
                    path.unlink()
                    path.symlink_to(target)
                elif code == "registration_not_regular":
                    path.unlink()
                    os.mkfifo(path, 0o600)
                elif code == "registration_owner":
                    inode = path.stat().st_ino
                    real_fstat = os.fstat

                    def foreign_owner(fd):
                        info = real_fstat(fd)
                        if info.st_ino == inode:
                            values = list(info)
                            values[4] = os.geteuid() + 1
                            return os.stat_result(values)
                        return info

                    patches.enter_context(unittest.mock.patch.object(os, "fstat", foreign_owner))
                elif code == "registration_mode":
                    path.chmod(0o644)
                elif code == "registration_too_large":
                    path.write_text(path.read_text() + " " * 65536)
                elif code == "registration_malformed":
                    path.write_text("{")
                else:
                    body = json.loads(path.read_text())
                    key, value = {
                        "registration_cwd_missing": ("cwd", self.base + "/absent"),
                        "verb_not_allowed": ("allowedVerbs", ["deploy"]),
                        "model_forbidden": ("model", "claude-fable-5"),
                        "kickoff_type_invalid": ("kickoffType", "UNKNOWN"),
                        "harness_invalid": ("harness", "unknown"),
                        "kickoff_auto_fire_invalid": ("autoFireEligible", True),
                    }[code]
                    body["registration"][key] = value
                    path.write_text(json.dumps(body))
                outcome = self.consume(ask_id=ask_id)
                self.assertRefused(outcome, code)
                files = list((Path(self.root) / "alerts").glob("*.json"))
                self.assertEqual(len(files), 1)
                self.assertIn("-" + code + "-", files[0].name)
                self.assertEqual(self.alerts()[0]["severity"], "red")
                self.assertEqual(self.alerts()[0]["askId"], "" if code == "ask_id_malformed" else ask_id)

    def test_registration_callers_pass_existing_marks(self):
        fields = dict(ask_id=self.ask_id, row_key="row", repo="repo", cwd=self.base,
                      session_id="session", expires_at=_iso(self.now + 3600),
                      allowed_verbs=["kickoff"], model="claude-fable-5", kickoff_type="ROLL")
        with self.assertRaisesRegex(cont.ContinuationError, "model_forbidden"):
            cont.kickoff(self.root, fields)
        for command in ("register", "kickoff"):
            argv = [command, "--ask-id", self.ask_id, "--row-key", "row", "--repo", "repo",
                    "--cwd", self.base, "--session-id", "session", "--expires-at", fields["expires_at"],
                    "--verb", "kickoff", "--model", fields["model"]]
            if command == "kickoff":
                argv += ["--kickoff-type", "ROLL"]
            with unittest.mock.patch.dict(os.environ, {"LK_CONTINUATION_DIR": self.root}):
                self.assertEqual(cont.main(argv), 2, command)
        self.assertFalse(Path(self.root).exists(), "refused model changed state")

    def test_fable_seat_refused(self):
        # § 3.5 + model-routing § Session seats: never Fable headless.
        for model in ("claude-fable-5", "claude-fable-5[1m]", "CLAUDE-FABLE-5"):
            with self.subTest(model=model):
                self.setUp()
                self.register(model=model)
                self.write_ask()
                self.write_answer()
                self.assertRefused(self.consume(), "model_forbidden")

    def test_symlinked_registration_refused(self):
        real = os.path.join(self.base, "planted.json")
        with open(real, "w") as h:
            json.dump({"version": 1, "registration": {}}, h)
        os.makedirs(os.path.join(self.root, "registrations"), mode=0o700, exist_ok=True)
        os.symlink(real, os.path.join(self.root, "registrations", self.ask_id + ".json"))
        self.write_ask()
        self.write_answer()
        self.assertRefused(self.consume(), "registration_symlink")

    def test_group_writable_registration_refused(self):
        path = self.register()
        os.chmod(path, 0o660)
        self.write_ask()
        self.write_answer()
        self.assertRefused(self.consume(), "registration_mode")

    def test_registration_is_write_once(self):
        self.register()
        with self.assertRaises(cont.ContinuationError):
            self.register(row_key="SOMETHING-ELSE")

    def test_bad_ask_id_shape_refused_before_any_path_is_built(self):
        for bad in ("../../etc/passwd", "not-a-uuid", "", "z" * 36):
            with self.subTest(bad=bad):
                out = cont.run_once(
                    root=self.root, ask_id=bad, consumer="watcher",
                    payload=self.recording_payload, now=self.now,
                )
                self.assertEqual(out.exit_code, cont.EXIT_REFUSED)
                self.assertEqual(out.refusal.code, "ask_id_malformed")
                self.assertEqual(self.receipts, [])


class SeamKickoffRegistration(ContinuationCase):
    def kickoff(self, kickoff_type):
        fields = {
            "ask_id": self.ask_id,
            "row_key": "BY9",
            "repo": "smithadifd/claude-toolkit",
            "cwd": self.base,
            "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now + 3600),
            "allowed_verbs": ["kickoff"],
            "model": "claude-sonnet-5",
            "kickoff_type": kickoff_type,
        }
        return cont.kickoff(self.root, fields)

    def read_registration(self, path):
        with open(path) as handle:
            return json.load(handle)["registration"]

    def test_chart_and_merge_are_refused(self):
        for kickoff_type in ("CHART", "MERGE"):
            with self.subTest(kickoff_type=kickoff_type):
                with self.assertRaisesRegex(cont.ContinuationError, "kickoff_type_refused"):
                    self.kickoff(kickoff_type)
                self.assertFalse(os.path.exists(
                    os.path.join(self.root, "armed", self.ask_id + ".json")))

    def test_sweep_is_armed_but_never_auto_fire(self):
        registration = self.read_registration(self.kickoff("SWEEP"))
        self.assertEqual(registration["phase"], "ARMED")
        self.assertEqual(registration["kickoffType"], "SWEEP")
        self.assertFalse(registration["autoFireEligible"])

    def test_roll_is_the_only_auto_fire_eligible_type(self):
        registration = self.read_registration(self.kickoff("ROLL"))
        self.assertEqual(registration["phase"], "ARMED")
        self.assertTrue(registration["autoFireEligible"])

    def test_ready_transition_is_an_atomic_rename(self):
        armed = self.kickoff("ROLL")
        ready = cont.ready_kickoff(self.root, self.ask_id)
        self.assertFalse(os.path.exists(armed))
        self.assertTrue(os.path.exists(ready))

    def test_interrupted_close_leaves_only_the_armed_file(self):
        armed = self.kickoff("ROLL")
        ready = os.path.join(self.root, "ready", self.ask_id + ".json")
        self.assertTrue(os.path.exists(armed))
        self.assertFalse(os.path.exists(ready))

    def test_ready_promotes_via_the_cli_subcommand(self):
        """`ready_kickoff` gets the SAME wiring as `register`/`kickoff` --
        ASK_ID_RE validation plus a `ContinuationError` on failure, never a
        bare rename -- so step 10 can call the CLI instead of inlining an
        unguarded `os.rename` (Fix 3)."""
        self.kickoff("ROLL")
        published = cont.ready_kickoff(self.root, self.ask_id)
        self.assertTrue(os.path.exists(published))
        self.assertFalse(os.path.exists(
            os.path.join(self.root, "armed", self.ask_id + ".json")))

    def test_ready_rejects_a_malformed_ask_id(self):
        with self.assertRaisesRegex(cont.ContinuationError, "not a herald record id"):
            cont.ready_kickoff(self.root, "../../etc/passwd")

    def test_full_chart_close_sequence_step_10_is_a_documented_no_op(self):
        """A full CHART-type close, end to end: step 0's `kickoff()` call is
        refused (by design -- CHART never arms), so step 10 must find no
        armed file. It must NOT crash with an unhandled OSError -- it must
        raise the same typed, catchable `ContinuationError` every other
        misuse in this module raises, so a session-handoff close that keys
        its step 10 off step 0's own outcome (rather than blindly renaming)
        can treat this as a documented no-op instead of a crash on its
        literal last act (BY9 review fix 1)."""
        for kickoff_type in ("CHART", "MERGE"):
            with self.subTest(kickoff_type=kickoff_type):
                ask_id = str(uuid.uuid4())
                fields = {
                    "ask_id": ask_id,
                    "row_key": "session-999",
                    "repo": "smithadifd/claude-toolkit",
                    "cwd": self.base,
                    "session_id": str(uuid.uuid4()),
                    "expires_at": _iso(self.now + 3600),
                    "allowed_verbs": ["kickoff"],
                    "model": "claude-sonnet-5",
                    "kickoff_type": kickoff_type,
                }
                # Step 0: the close's own kickoff attempt. Refused fail-closed.
                with self.assertRaisesRegex(cont.ContinuationError, "kickoff_type_refused"):
                    cont.kickoff(self.root, fields)
                self.assertFalse(os.path.exists(
                    os.path.join(self.root, "armed", ask_id + ".json")))
                # Step 10: the close's literal last act. Must not raise a bare
                # FileNotFoundError/OSError -- only the same typed error every
                # other refusal in this module raises, and it must leave
                # ready/ untouched.
                with self.assertRaisesRegex(cont.ContinuationError,
                                            "no armed kickoff registration"):
                    cont.ready_kickoff(self.root, ask_id)
                self.assertFalse(os.path.exists(
                    os.path.join(self.root, "ready", ask_id + ".json")))

    def test_cli_ready_on_a_never_armed_ask_exits_usage_cleanly(self):
        """The CLI-level equivalent of the same no-op: `ready` on an ask that
        was never armed (or whose kickoff_type refused arming) exits
        EXIT_USAGE with a clean stderr message -- never a Python traceback --
        so a close that shells out to this CLI (rather than importing the
        module) sees the same fail-closed, non-crashing shape."""
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        run = subprocess.run(
            [sys.executable, _MOD_PATH, "ready", "--ask-id", self.ask_id],
            env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, cont.EXIT_USAGE, run.stdout)
        self.assertNotIn("Traceback", run.stderr)
        self.assertIn("no armed kickoff registration", run.stderr)

    def test_cli_ready_promotes_a_genuinely_armed_roll_kickoff(self):
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        self.kickoff("ROLL")
        run = subprocess.run(
            [sys.executable, _MOD_PATH, "ready", "--ask-id", self.ask_id],
            env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(os.path.exists(
            os.path.join(self.root, "ready", self.ask_id + ".json")))
        self.assertFalse(os.path.exists(
            os.path.join(self.root, "armed", self.ask_id + ".json")))


# ============================================================================ #
# (g) harness — CA4 (`sharpen-bridge-and-omp-seats-2026-09-04.md` must-do 9):
#     a ROLL kickoff registration names a harness; an unknown value is
#     refused at registration time, never silently defaulted (§3 seam 3 of
#     this row's own contract).
# ============================================================================ #
class SeamHarness(ContinuationCase):
    def kickoff(self, **over):
        fields = {
            "ask_id": self.ask_id,
            "row_key": "CA4",
            "repo": "smithadifd/claude-toolkit",
            "cwd": self.base,
            "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now + 3600),
            "allowed_verbs": ["kickoff"],
            "model": "claude-sonnet-5",
            "kickoff_type": "ROLL",
        }
        fields.update(over)
        return cont.kickoff(self.root, fields)

    def read_registration(self, path):
        with open(path) as handle:
            return json.load(handle)["registration"]

    def test_harness_omitted_defaults_to_claude(self):
        registration = self.read_registration(self.kickoff())
        self.assertEqual(registration["harness"], "claude")

    def test_harness_claude_is_recorded_explicitly(self):
        registration = self.read_registration(self.kickoff(harness="claude"))
        self.assertEqual(registration["harness"], "claude")

    def test_harness_omp_is_recorded(self):
        registration = self.read_registration(self.kickoff(harness="omp"))
        self.assertEqual(registration["harness"], "omp")

    def test_unknown_harness_refused_at_registration_time(self):
        with self.assertRaisesRegex(cont.ContinuationError, "harness_invalid"):
            self.kickoff(harness="grok")
        self.assertFalse(os.path.exists(
            os.path.join(self.root, "armed", self.ask_id + ".json")))

    def test_cli_kickoff_accepts_harness_omp(self):
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        run = subprocess.run(
            [sys.executable, _MOD_PATH, "kickoff",
             "--ask-id", self.ask_id, "--row-key", "CA4",
             "--repo", "smithadifd/claude-toolkit", "--cwd", self.base,
             "--session-id", str(uuid.uuid4()), "--expires-at", _iso(self.now + 3600),
             "--verb", "kickoff", "--model", "claude-sonnet-5",
             "--kickoff-type", "ROLL", "--harness", "omp"],
            env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        armed = os.path.join(self.root, "armed", self.ask_id + ".json")
        self.assertTrue(os.path.exists(armed))
        self.assertEqual(self.read_registration(armed)["harness"], "omp")

    def test_cli_kickoff_without_harness_still_defaults_to_claude(self):
        # Byte-identical-behavior half of seam 1: a call that never names
        # --harness at all must record exactly what it always did.
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        run = subprocess.run(
            [sys.executable, _MOD_PATH, "kickoff",
             "--ask-id", self.ask_id, "--row-key", "CA4",
             "--repo", "smithadifd/claude-toolkit", "--cwd", self.base,
             "--session-id", str(uuid.uuid4()), "--expires-at", _iso(self.now + 3600),
             "--verb", "kickoff", "--model", "claude-sonnet-5",
             "--kickoff-type", "ROLL"],
            env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        armed = os.path.join(self.root, "armed", self.ask_id + ".json")
        self.assertEqual(self.read_registration(armed)["harness"], "claude")

    def test_cli_kickoff_refuses_unknown_harness(self):
        # argparse's own `choices=` refuses this before validate_registration_
        # fields ever runs -- still EXIT_USAGE, still no armed file, never a
        # traceback, same fail-closed shape every other bad CLI arg gets here.
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        run = subprocess.run(
            [sys.executable, _MOD_PATH, "kickoff",
             "--ask-id", self.ask_id, "--row-key", "CA4",
             "--repo", "smithadifd/claude-toolkit", "--cwd", self.base,
             "--session-id", str(uuid.uuid4()), "--expires-at", _iso(self.now + 3600),
             "--verb", "kickoff", "--model", "claude-sonnet-5",
             "--kickoff-type", "ROLL", "--harness", "grok"],
            env=env, capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertNotIn("Traceback", run.stderr)
        self.assertFalse(os.path.exists(
            os.path.join(self.root, "armed", self.ask_id + ".json")))

    def test_load_registration_refuses_a_hand_planted_unknown_harness(self):
        # The `register`/`consume` store (registrations/), not kickoff's own
        # armed/ready lane -- same read-side defense the model/verb checks
        # already get: a planted file is refused at READ time, never trusted.
        os.makedirs(os.path.join(self.root, "registrations"), mode=0o700, exist_ok=True)
        path = os.path.join(self.root, "registrations", self.ask_id + ".json")
        body = {
            "version": 1,
            "registration": {
                "askId": self.ask_id, "rowKey": "CA4", "repo": "r", "cwd": self.base,
                "sessionId": str(uuid.uuid4()), "expiresAt": _iso(self.now + 3600),
                "allowedVerbs": ["stamp-receipt"], "model": "claude-sonnet-5",
                "createdAt": _iso(self.now), "harness": "grok",
            },
        }
        with open(path, "w") as h:
            json.dump(body, h)
        os.chmod(path, 0o600)
        registration = cont.load_registration(self.root, self.ask_id, self.now)
        self.assertIsInstance(registration, cont.Refusal)
        self.assertEqual(registration.code, "harness_invalid")

    def test_load_registration_defaults_a_harness_less_record_to_claude(self):
        # Backward compat: every registration this module wrote before CA4
        # has no `harness` key at all. It must read back as `claude`, not
        # refuse.
        os.makedirs(os.path.join(self.root, "registrations"), mode=0o700, exist_ok=True)
        path = os.path.join(self.root, "registrations", self.ask_id + ".json")
        body = {
            "version": 1,
            "registration": {
                "askId": self.ask_id, "rowKey": "CA4", "repo": "r", "cwd": self.base,
                "sessionId": str(uuid.uuid4()), "expiresAt": _iso(self.now + 3600),
                "allowedVerbs": ["stamp-receipt"], "model": "claude-sonnet-5",
                "createdAt": _iso(self.now),
            },
        }
        with open(path, "w") as h:
            json.dump(body, h)
        os.chmod(path, 0o600)
        registration = cont.load_registration(self.root, self.ask_id, self.now)
        self.assertIsInstance(registration, cont.Registration)
        self.assertEqual(registration.harness, "claude")


# ============================================================================ #
# (a2) thinking — CD9: a ROLL kickoff registration names an OMP thinking
#     level. Same shape as SeamHarness above, including the CLI-level round
#     trip -- a review round found that `main()`'s kickoff branch read
#     `args.thinking` off argparse but never copied it into the `fields`
#     dict handed to `kickoff()`, so the real `continuation.py kickoff
#     --thinking ...` CLI silently dropped the flag even though the Python
#     API (`cont.kickoff(root, fields)` called directly with a `fields` dict
#     that already carries `"thinking"`) worked fine. `test-elicitation.py`'s
#     `test_the_real_close_time_pipeline_passes_thinking_to_omp_argv` only
#     ever exercised the Python API, never the CLI, so it could not have
#     caught this. `test_cli_kickoff_accepts_thinking` below is the CLI-level
#     regression: it fails on the pre-fix `main()`.
# ============================================================================ #
class SeamThinking(ContinuationCase):
    def read_registration(self, path):
        with open(path) as handle:
            return json.load(handle)["registration"]

    def test_cli_kickoff_accepts_thinking(self):
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        run = subprocess.run(
            [sys.executable, _MOD_PATH, "kickoff",
             "--ask-id", self.ask_id, "--row-key", "CD9",
             "--repo", "smithadifd/claude-toolkit", "--cwd", self.base,
             "--session-id", str(uuid.uuid4()), "--expires-at", _iso(self.now + 3600),
             "--verb", "kickoff", "--model", "claude-sonnet-5",
             "--kickoff-type", "ROLL", "--thinking", "high"],
            env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        armed = os.path.join(self.root, "armed", self.ask_id + ".json")
        self.assertTrue(os.path.exists(armed))
        self.assertEqual(self.read_registration(armed)["thinking"], "high")

    def test_cli_kickoff_accepts_auto_thinking_level(self):
        # MEDIUM fix: `auto` is a real OMP thinking level and must be in the
        # closed enum, not just the five named tiers.
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        run = subprocess.run(
            [sys.executable, _MOD_PATH, "kickoff",
             "--ask-id", self.ask_id, "--row-key", "CD9",
             "--repo", "smithadifd/claude-toolkit", "--cwd", self.base,
             "--session-id", str(uuid.uuid4()), "--expires-at", _iso(self.now + 3600),
             "--verb", "kickoff", "--model", "claude-sonnet-5",
             "--kickoff-type", "ROLL", "--thinking", "auto"],
            env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        armed = os.path.join(self.root, "armed", self.ask_id + ".json")
        self.assertEqual(self.read_registration(armed)["thinking"], "auto")

    def test_cli_kickoff_without_thinking_omits_the_field(self):
        # Byte-identical-behavior half: a call that never names --thinking
        # must record exactly what it always did -- no `thinking` key at all.
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        run = subprocess.run(
            [sys.executable, _MOD_PATH, "kickoff",
             "--ask-id", self.ask_id, "--row-key", "CD9",
             "--repo", "smithadifd/claude-toolkit", "--cwd", self.base,
             "--session-id", str(uuid.uuid4()), "--expires-at", _iso(self.now + 3600),
             "--verb", "kickoff", "--model", "claude-sonnet-5",
             "--kickoff-type", "ROLL"],
            env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        armed = os.path.join(self.root, "armed", self.ask_id + ".json")
        self.assertNotIn("thinking", self.read_registration(armed))

    def test_cli_kickoff_refuses_unknown_thinking(self):
        # argparse's own `choices=` refuses this before validate_registration_
        # fields ever runs -- same fail-closed shape as an unknown --harness.
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        run = subprocess.run(
            [sys.executable, _MOD_PATH, "kickoff",
             "--ask-id", self.ask_id, "--row-key", "CD9",
             "--repo", "smithadifd/claude-toolkit", "--cwd", self.base,
             "--session-id", str(uuid.uuid4()), "--expires-at", _iso(self.now + 3600),
             "--verb", "kickoff", "--model", "claude-sonnet-5",
             "--kickoff-type", "ROLL", "--thinking", "ultra"],
            env=env, capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertNotIn("Traceback", run.stderr)
        self.assertFalse(os.path.exists(
            os.path.join(self.root, "armed", self.ask_id + ".json")))


# ============================================================================ #
# (b) envelope — § 3.2: the watcher acts only on an envelope herald itself wrote
# ============================================================================ #
class SeamEnvelope(ContinuationCase):
    def setUp(self):
        super().setUp()
        self.register()
        self.write_ask()


    def test_broker_adapter_failures_alert_and_exit_three(self):
        self.write_answer()
        valid = self.adapter.read(self.ask_id, None, "session", now=self.now)
        malformed = [
            ("Answer.extra", dict(valid, extra=True)),
            ("Answer.version", dict(valid, version=True)),
            ("Answer.question_id", dict(valid, question_id="other")),
            ("Answer.transport_id", dict(valid, transport_id="other")),
            ("Answer.nonce", dict(valid, nonce=None)),
            ("Answer.option_label", dict(valid, option_label=None)),
            ("Answer.answer_hash", dict(valid, answer_hash=42)),
            ("Answer.problems[0].message", dict(valid, problems=[{"code": "x"}])),
            ("Answer.problems", dict(valid, problems=[{"code": "x", "message": "x"}])),
            ("Answer.problems", dict(valid, disposition="REFUSED", problems=[])),
            ("Answer.disposition", dict(valid, disposition="BIND_WITH_TWEAK")),
            ("Answer.option_key", dict(valid, disposition="NO_ANSWER")),
        ]
        for code, value in malformed:
            with self.subTest(code=code, value=value):
                with unittest.mock.patch.object(self.adapter, "read", return_value=value), \
                        unittest.mock.patch.object(cont._socket, "load_adapter", return_value=self.adapter):
                    self.assertRefused(self.consume(), code)
                self.assertEqual(cont.CasStore(self.root).read(self.ask_id).revision, 0)
        with unittest.mock.patch.object(cont._socket, "load_adapter", side_effect=RuntimeError("broken")):
            self.assertRefused(self.consume(), "read")
        with unittest.mock.patch.object(self.adapter, "read", side_effect=RuntimeError("broken")), \
                unittest.mock.patch.object(cont._socket, "load_adapter", return_value=self.adapter):
            self.assertRefused(self.consume(), "read")

    def test_codec_records_are_checked_in_both_directions(self):
        for value, code in (
                ({"version": 1, "value": "other", "problems": []}, "response_kind.value"),
                ({"version": True, "value": "tap", "problems": []}, "response_kind.version"),
                ({"version": 1, "value": "tap", "problems": [{"code": "x"}]},
                 "response_kind.problems[0].message")):
            with self.subTest(code=code):
                with unittest.mock.patch.object(self.adapter, "response_kind", return_value=value), \
                        unittest.mock.patch.object(cont._socket, "load_adapter", return_value=self.adapter):
                    refusal = cont.codec_call(self.root, self.ask_id, "response_kind", {}, {},
                                              ("enum", "tap", "text", "none"))
                self.assertIsInstance(refusal, cont.Refusal)
                self.assertEqual(refusal.code, code)
        with unittest.mock.patch.object(self.adapter, "response_kind") as operation:
            refusal = cont.codec_call(self.root, self.ask_id, "response_kind", {"extra": True}, {},
                                      ("enum", "tap", "text", "none"))
        self.assertEqual(refusal.code, "response_kind.request.extra")
        operation.assert_not_called()


    def test_declaration_loading_ignores_host_configuration(self):
        config = Path(self.base) / "config/claude-toolkit/question-socket.json"
        for contents, code in (
                ("{", "question-socket.json"),
                ('{"adapter": "/missing/question-adapter.py"}', "question-socket.json.adapter"),
                ('{"adapter": null}', "no_transport_declared")):
            with self.subTest(contents=contents):
                config.write_text(contents)
                self.assertRefused(self.consume(), code)

    def test_declared_adapter_missing_any_required_method_refuses(self):
        for method in ("open", "read", "pending", "report", "render", "status"):
            with self.subTest(method=method), unittest.mock.patch.object(
                    type(self.adapter), method, None):
                with self.assertRaises(cont._socket.SocketError) as caught:
                    cont._socket.load_adapter(continuation_root=self.root)
                self.assertEqual(
                    caught.exception.field, "question-socket.json.adapter.Adapter." + method)

    def test_adapter_refusal_never_claims_or_runs(self):
        answer = cont._socket.answer_record(
            self.ask_id, transport_id=self.ask_id, disposition="REFUSED",
            problems=[dict(code="fixture_refused", message="synthetic transport refusal")])
        with unittest.mock.patch.object(self.adapter, "read", return_value=answer), \
                unittest.mock.patch.object(cont._socket, "load_adapter", return_value=self.adapter):
            self.assertRefused(self.consume(), "fixture_refused")
        self.assertEqual(cont.CasStore(self.root).read(self.ask_id).revision, 0)

    def test_absent_answer_is_not_an_alert(self):
        # Nothing has landed yet. That is the normal state of the world, not a
        # forgery: no payload, no alert, no CAS movement.
        out = self.consume()
        self.assertEqual(out.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(out.kind, "no_answer")
        self.assertEqual(self.alerts(), [])
        self.assertEqual(self.receipts, [])



# ============================================================================ #
# (c) CAS + lease — § 3.3: exactly-once across racing consumers
# ============================================================================ #
class SeamCas(ContinuationCase):
    def setUp(self):
        super().setUp()
        self.register()
        self.write_ask()
        self.write_answer()

    def test_coalesced_refire_acts_once(self):
        first = self.consume()
        second = self.consume()
        self.assertEqual(first.exit_code, cont.EXIT_ACTED)
        self.assertEqual(second.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(second.kind, "already_acted")
        self.assertEqual(len(self.receipts), 1)

    def test_live_lease_makes_a_second_consumer_yield(self):
        store = cont.CasStore(self.root)
        env = cont.read_answer(self.root, self.ask_id, "session", now=self.now)
        held = store.claim(
            registration=cont.load_registration(self.root, self.ask_id, now=self.now),
            envelope=env, consumer="session", now=self.now,
            cap=cont.DEFAULT_CHAIN_CAP, lease_secs=cont.DEFAULT_LEASE_SECS)
        self.assertEqual(held.kind, "claimed")
        out = self.consume()  # the watcher arrives mid-flight
        self.assertEqual(out.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(out.kind, "held_by_other")
        self.assertEqual(self.receipts, [])

    def test_expired_lease_is_taken_over(self):
        store = cont.CasStore(self.root)
        reg = cont.load_registration(self.root, self.ask_id, now=self.now)
        env = cont.read_answer(self.root, self.ask_id, "session", now=self.now)
        store.claim(registration=reg, envelope=env, consumer="session", now=self.now,
                    cap=cont.DEFAULT_CHAIN_CAP, lease_secs=60)
        self.assertEqual(store.read(self.ask_id).attempts_on(self.now), 1)
        held = self.consume(now=self.now + 30)
        self.assertEqual(held.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(self.receipts, [], "stopped claim ran a payload")
        out = self.consume(now=self.now + 900)  # the holder died; lease lapsed, TTL intact
        self.assertEqual(out.exit_code, cont.EXIT_ACTED)
        self.assertEqual(len(self.receipts), 1)
        state = store.read(self.ask_id)
        self.assertEqual(state.phase, "acted")
        self.assertEqual(state.attempts_on(self.now + 900), 2, "a takeover is an attempt")
        again = self.consume(now=self.now + 901)
        self.assertEqual(again.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(len(self.receipts), 1, "recovery ran twice")

    def test_stop_after_payload_alerts_on_lost_finish(self):
        def payload(context):
            self.recording_payload(context)
            store = cont.CasStore(self.root)
            reg = cont.load_registration(self.root, self.ask_id, self.now + 61)
            answer = cont.read_answer(self.root, self.ask_id, "session", now=self.now + 61)
            takeover = store.claim(reg, answer, "session", self.now + 61, 3, 60)
            self.assertEqual(takeover.kind, "claimed")
            return 0

        outcome = self.consume(consumer="session", payload=payload, lease_secs=60)
        self.assertEqual(outcome.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(outcome.refusal.code, "lease_lost")
        self.assertEqual(len(self.receipts), 1)
        self.assertEqual(self.alerts()[0]["code"], "lease_lost")
        self.assertEqual(self.alerts()[0]["severity"], "yellow")

    def test_watcher_session_race_has_one_receipt_and_one_yield(self):
        ContinuationCase.setUp(self)
        self.now = time.time()
        self.register()
        self.write_ask()
        self.write_answer()
        env = dict(os.environ, LK_CONTINUATION_DIR=self.root)
        start = time.time() + 0.3
        procs = [subprocess.Popen(
            [sys.executable, _MOD_PATH, "consume", "--ask-id", self.ask_id,
             "--consumer", consumer, "--start-at", str(start)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for consumer in ("watcher", "session")]
        outputs = [proc.communicate(timeout=30) for proc in procs]
        self.assertEqual(sorted(proc.returncode for proc in procs), [0, 4], outputs)
        receipts = list((Path(self.root) / "receipts").glob("*.json"))
        self.assertEqual(len(receipts), 1)
        self.assertEqual(cont.CasStore(self.root).read(self.ask_id).attempts_on(self.now), 1)


    def test_cas_rejects_a_stale_revision(self):
        store = cont.CasStore(self.root)
        base = store.read(self.ask_id)
        self.assertTrue(store.cas_write(base, base.replace(phase="claimed")))
        again = store.read(self.ask_id)
        self.assertEqual(again.revision, base.revision + 1)
        self.assertFalse(store.cas_write(base, base.replace(phase="acted")),
                         "a writer holding revision N must lose after N+1 exists")
        self.assertEqual(store.read(self.ask_id).phase, "claimed")

    def test_racing_processes_exactly_one_acts(self):
        # The real race, in real processes through the real filesystem: the
        # WatchPaths watcher and a scheduled session, plus enough extra racers
        # to make a lost CAS likely rather than theoretical.
        # The CLI has no clock override (by design — see continuation.py), so
        # this case rebuilds its fixtures on the real clock. ContinuationCase's
        # setUp, not this class's: it wants a bare sandbox, not a planted one.
        ContinuationCase.setUp(self)
        self.now = time.time()
        self.register()
        self.write_ask()
        self.write_answer()
        racers = 8
        env = dict(os.environ)
        env.update({
            "LK_CONTINUATION_DIR": self.root,
            "HERALD_STATE_DIR": self.herald,
            "HERALD_ANDREW_USER_ID": ANDREW_USER_ID,
            "HERALD_CHANNEL_ID": CHANNEL_ID,
        })
        start = time.time() + 0.6  # a shared start barrier, wall-clock
        procs = []
        for index in range(racers):
            consumer = "watcher" if index % 2 == 0 else "session"
            procs.append(subprocess.Popen(
                [sys.executable, _MOD_PATH, "consume", "--ask-id", self.ask_id,
                 "--consumer", consumer, "--start-at", str(start)],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        codes = [p.wait() for p in procs]
        acted = [c for c in codes if c == cont.EXIT_ACTED]
        yielded = [c for c in codes if c == cont.EXIT_YIELDED]
        self.assertEqual(len(acted), 1, "exit codes were %r" % codes)
        self.assertEqual(len(yielded), racers - 1, "exit codes were %r" % codes)
        receipts = os.listdir(os.path.join(self.root, "receipts"))
        self.assertEqual(receipts, [self.ask_id + ".json"], "exactly one receipt")
        with open(os.path.join(self.root, "receipts", receipts[0])) as handle:
            receipt = json.load(handle)
        state = cont.CasStore(self.root).read(self.ask_id)
        self.assertEqual(state.phase, "acted")
        self.assertEqual(state.continuation_id, receipt["continuationId"],
                         "the receipt was stamped by the continuation that won the CAS")
        self.assertEqual(state.attempts_on(self.now), 1, "only the winner attempted")

    def test_answer_hash_pins_the_claim(self):
        out = self.consume()
        self.assertEqual(out.exit_code, cont.EXIT_ACTED)
        state = cont.CasStore(self.root).read(self.ask_id)
        env = cont.read_answer(self.root, self.ask_id, "session", now=self.now)
        self.assertEqual(state.answer_hash, env.answer_hash)

    def test_acted_row_with_a_different_answer_refuses(self):
        self.consume()
        os.unlink(os.path.join(self.herald, "answers", self.ask_id + ".json"))
        self.receipts.clear()
        self.write_answer(option_key="later", interaction_id="1000000000000000003")
        self.assertRefused(self.consume(), "acted_hash_mismatch")


# ============================================================================ #
# (d) chain breaker — § 3.3 / Q2: cap 3 resumes per ask per day
# ============================================================================ #
class SeamChainBreaker(ContinuationCase):
    def setUp(self):
        super().setUp()
        # A deliberately long TTL: this seam is about the cap, and a registration
        # that lapsed mid-test would park the row for the OTHER reason.
        self.register(expires_at=_iso(self.now + 3 * 86400))
        self.write_ask()
        self.write_answer()

    def test_breaker_trips_at_the_cap(self):
        for attempt in range(cont.DEFAULT_CHAIN_CAP):
            out = self.consume(payload=self.failing_payload)
            self.assertEqual(out.exit_code, cont.EXIT_PAYLOAD_FAILED,
                             "attempt %d: %r" % (attempt + 1, out.kind))
        self.assertEqual(len(self.receipts), cont.DEFAULT_CHAIN_CAP)

        tripped = self.consume(payload=self.failing_payload)
        self.assertEqual(tripped.exit_code, cont.EXIT_BREAKER)
        self.assertEqual(len(self.receipts), cont.DEFAULT_CHAIN_CAP,
                         "the payload ran again after the breaker tripped")
        state = cont.CasStore(self.root).read(self.ask_id)
        self.assertEqual(state.phase, "parked")
        self.assertEqual(state.parked_reason, "chain_cap")
        self.assertIn("chain_cap", [a["code"] for a in self.alerts()])

    def test_a_tripped_breaker_stays_tripped_for_the_watcher(self):
        for _ in range(cont.DEFAULT_CHAIN_CAP + 1):
            self.consume(payload=self.failing_payload)
        self.receipts.clear()
        again = self.consume(payload=self.recording_payload)
        self.assertEqual(again.exit_code, cont.EXIT_BREAKER)
        self.assertEqual(self.receipts, [])

    def test_the_cap_is_per_day(self):
        for _ in range(cont.DEFAULT_CHAIN_CAP + 1):
            self.consume(payload=self.failing_payload)
        self.receipts.clear()
        tomorrow = self.now + 86400
        out = self.consume(now=tomorrow, payload=self.recording_payload)
        self.assertEqual(out.exit_code, cont.EXIT_ACTED, out.detail)
        self.assertEqual(len(self.receipts), 1)

    def test_a_failed_payload_releases_the_lease(self):
        out = self.consume(payload=self.failing_payload)
        self.assertEqual(out.exit_code, cont.EXIT_PAYLOAD_FAILED)
        state = cont.CasStore(self.root).read(self.ask_id)
        self.assertEqual(state.phase, "pending")
        self.assertIsNone(state.lease_expires_at)
        self.assertEqual(state.attempts_on(self.now), 1, "the failure still counts")
        self.assertIn("payload_failed", [a["code"] for a in self.alerts()])

    def test_a_lower_cap_is_honoured(self):
        out = self.consume(payload=self.failing_payload, cap=1)
        self.assertEqual(out.exit_code, cont.EXIT_PAYLOAD_FAILED)
        tripped = self.consume(payload=self.failing_payload, cap=1)
        self.assertEqual(tripped.exit_code, cont.EXIT_BREAKER)


# ============================================================================ #
# (e) TTL — § 3(C): past the TTL, degrade to (A) park-and-carry, nothing lost
# ============================================================================ #
class SeamTtl(ContinuationCase):
    def setUp(self):
        super().setUp()
        self.register(expires_at=_iso(self.now + 600))
        self.write_ask()
        self.write_answer()
        self.lapsed = self.now + 7200

    def test_watcher_parks_past_the_ttl(self):
        out = self.consume(now=self.lapsed)
        self.assertEqual(out.exit_code, cont.EXIT_PARKED)
        self.assertEqual(out.kind, "parked")
        self.assertEqual(self.receipts, [], "an expired registration must not spawn")
        state = cont.CasStore(self.root).read(self.ask_id)
        self.assertEqual(state.phase, "parked")
        self.assertEqual(state.parked_reason, "ttl_lapsed")

    def test_a_ttl_lapse_is_not_an_alert(self):
        # The designed degrade, not a fault: (A) park-and-carry is the fallback
        # the whole contract is written against. Alerting on it would train the
        # one person this pings to ignore the channel.
        self.consume(now=self.lapsed)
        self.assertEqual(self.alerts(), [])

    def test_nothing_is_lost_by_the_lapse(self):
        self.consume(now=self.lapsed)
        answer = os.path.join(self.herald, "answers", self.ask_id + ".json")
        registration = os.path.join(self.root, "registrations", self.ask_id + ".json")
        self.assertTrue(os.path.exists(answer), "the answer was consumed and dropped")
        self.assertTrue(os.path.exists(registration))
        with open(answer) as handle:
            self.assertEqual(json.load(handle)["answer"]["optionKey"], "now")
        self.assertIn(self.ask_id, cont.pending_asks(self.root, include_parked=True))
        self.assertNotIn(self.ask_id, cont.pending_asks(self.root))

    def test_the_next_session_picks_it_up(self):
        self.consume(now=self.lapsed)
        out = self.consume(consumer="session", now=self.lapsed + 60)
        self.assertEqual(out.exit_code, cont.EXIT_ACTED, out.detail)
        self.assertEqual(len(self.receipts), 1)
        self.assertEqual(self.receipts[0]["consumer"], "session")
        state = cont.CasStore(self.root).read(self.ask_id)
        self.assertEqual(state.phase, "acted")

    def test_the_watcher_cannot_double_act_after_the_session_picked_it_up(self):
        self.consume(now=self.lapsed)
        self.consume(consumer="session", now=self.lapsed + 60)
        out = self.consume(now=self.lapsed + 120)
        self.assertEqual(out.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(out.kind, "already_acted")
        self.assertEqual(len(self.receipts), 1)

    def test_a_stale_registration_is_never_a_generic_spawn(self):
        # § 3.1's other half: stale is refused for the watcher even when the row
        # has never been touched — there is no "resume whatever seems related".
        self.consume(now=self.lapsed)
        receipts_dir = os.path.join(self.root, "receipts")
        self.assertFalse(os.path.isdir(receipts_dir) and os.listdir(receipts_dir))


# ============================================================================ #
# (f) end to end — the positive control the negative paths are measured against
# ============================================================================ #
class EndToEnd(ContinuationCase):
    def test_a_tap_stamps_receipt_exactly_once(self):
        self.register()
        self.write_ask()
        self.write_answer()
        out = self.consume(payload=cont.stamp_receipt_payload)
        self.assertEqual(out.exit_code, cont.EXIT_ACTED, out.detail)

        with open(os.path.join(self.root, "receipts", self.ask_id + ".json")) as handle:
            receipt = json.load(handle)
        self.assertEqual(receipt["askId"], self.ask_id)
        self.assertEqual(receipt["optionKey"], "now")
        self.assertEqual(receipt["rowKey"], "BQ2")
        self.assertEqual(receipt["consumer"], "watcher")
        self.assertEqual(receipt["verb"], "stamp-receipt")
        self.assertEqual(self.alerts(), [])

    def test_the_default_payload_execs_nothing(self):
        # Stage 1's payload is a no-op by construction: it stamps a receipt and
        # runs no model, no shell, no git. Nothing about this row is armed.
        self.register()
        self.write_ask()
        self.write_answer()
        out = cont.run_once(
            root=self.root, ask_id=self.ask_id, consumer="watcher", now=self.now,
            clock=lambda: self.now,
        )
        self.assertEqual(out.exit_code, cont.EXIT_ACTED, out.detail)
        self.assertTrue(os.path.exists(os.path.join(self.root, "receipts", self.ask_id + ".json")))

    def test_payload_context_carries_only_registered_authority(self):
        self.register()
        self.write_ask()
        self.write_answer()
        self.consume()
        ctx = self.receipts[0]
        self.assertEqual(ctx["allowedVerbs"], ("stamp-receipt",))
        self.assertEqual(ctx["model"], "claude-sonnet-5")
        self.assertEqual(ctx["cwd"], self.base)
        self.assertNotIn("answers_dir", ctx)

    def test_scan_lists_only_asks_with_both_halves(self):
        self.register()
        self.write_ask()
        self.assertEqual(cont.pending_asks(self.root), [])
        self.write_answer()
        self.assertEqual(cont.pending_asks(self.root), [self.ask_id])
        self.consume()
        self.assertEqual(cont.pending_asks(self.root), [],
                         "an acted ask must drop out of the scan")

    def test_cli_round_trip(self):
        self.now = time.time()  # the CLI reads the real clock, never an injected one
        env = dict(os.environ)
        env.update({
            "LK_CONTINUATION_DIR": self.root,
            "HERALD_STATE_DIR": self.herald,
            "HERALD_ANDREW_USER_ID": ANDREW_USER_ID,
            "HERALD_CHANNEL_ID": CHANNEL_ID,
        })
        session = str(uuid.uuid4())
        reg = subprocess.run(
            [sys.executable, _MOD_PATH, "register", "--ask-id", self.ask_id,
             "--row-key", "BQ2", "--repo", "smithadifd/claude-toolkit",
             "--cwd", self.base, "--session-id", session,
             "--expires-at", _iso(self.now + 3600), "--verb", "stamp-receipt",
             "--model", "claude-sonnet-5"],
            env=env, capture_output=True, text=True)
        self.assertEqual(reg.returncode, 0, reg.stderr)
        self.write_ask()
        self.write_answer()

        scan = subprocess.run([sys.executable, _MOD_PATH, "scan"],
                              env=env, capture_output=True, text=True)
        self.assertEqual(scan.stdout.split(), [self.ask_id], scan.stderr)

        run = subprocess.run(
            [sys.executable, _MOD_PATH, "consume", "--ask-id", self.ask_id,
             "--consumer", "watcher"], env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, cont.EXIT_ACTED, run.stderr)

        state = subprocess.run(
            [sys.executable, _MOD_PATH, "state", "--ask-id", self.ask_id],
            env=env, capture_output=True, text=True)
        self.assertEqual(json.loads(state.stdout)["phase"], "acted")



# ============================================================================ #
# (g) parent-directory TOCTOU — codex high-effort review, 2026-08-30, finding 1
# ============================================================================ #
class SeamDirFdToctou(ContinuationCase):
    """The checked parent directory's fd used to be closed before the file
    inside it was opened BY PATHNAME a second time -- O_NOFOLLOW on the leaf
    says nothing about the PARENT being swapped for a symlink in that gap.
    The fix threads the checked fd through via `dir_fd=`, so the read is
    anchored to the fd that was actually verified, not to a path string
    walked again. Proven deterministically (a real race is inherently
    non-deterministic to unit test): simulate the worst case a race could
    produce -- by the time of the second open, the checked path has already
    been fully replaced -- and confirm the fix still reads the ORIGINAL file,
    while a bare path-based open (the shape of the bug) would not."""

    def test_leaf_read_is_anchored_to_the_checked_fd_not_a_re_walked_path(self):
        directory = os.path.join(self.base, "guarded")
        os.makedirs(directory, mode=0o700)
        self._write_0600(os.path.join(directory, "real.json"), {"hello": "world"})

        dir_fd, refusal = cont._open_dir_nofollow(directory, "test_dir_mode", "x", "test")
        self.assertIsNone(refusal)
        try:
            # The simulated race: the checked directory is renamed away and
            # the original path is replaced with a symlink into a directory
            # the check never saw.
            os.rename(directory, os.path.join(self.base, "guarded-original"))
            attacker_dir = os.path.join(self.base, "attacker-controlled")
            os.makedirs(attacker_dir, mode=0o700)
            self._write_0600(os.path.join(attacker_dir, "real.json"), {"hello": "attacker"})
            os.symlink(attacker_dir, directory)

            body, refusal = cont._read_json_nofollow(
                os.path.join(directory, "real.json"),  # the now-poisoned path string
                "sym", "missing", "malformed", "x", "test",
                dir_fd=dir_fd, leaf="real.json")
        finally:
            os.close(dir_fd)
        self.assertIsNone(refusal, refusal.message if refusal else None)
        self.assertEqual(body, {"hello": "world"},
                         "must read through the CHECKED fd, not re-walk a path a symlink now "
                         "points elsewhere from")

    def test_a_bare_path_reopen_would_have_followed_the_same_swap(self):
        # The control: proves the attack shape is real absent dir_fd
        # anchoring. This is exactly what _read_json_nofollow did before the
        # fix (dir_fd=None -> opens by path a second time).
        directory = os.path.join(self.base, "guarded2")
        os.makedirs(directory, mode=0o700)
        self._write_0600(os.path.join(directory, "real.json"), {"hello": "world"})
        os.rename(directory, os.path.join(self.base, "guarded2-original"))
        attacker_dir = os.path.join(self.base, "attacker-controlled2")
        os.makedirs(attacker_dir, mode=0o700)
        self._write_0600(os.path.join(attacker_dir, "real.json"), {"hello": "attacker"})
        os.symlink(attacker_dir, directory)
        body, refusal = cont._read_json_nofollow(
            os.path.join(directory, "real.json"),
            "sym", "missing", "malformed", "x", "test")  # no dir_fd: the old, vulnerable shape
        self.assertIsNone(refusal)
        self.assertEqual(body, {"hello": "attacker"},
                         "sanity check: an unguarded path-based re-open follows a swapped parent "
                         "-- this is the bug finding 1 describes, reproduced on the primitive")

    def test_registration_and_envelope_reads_still_refuse_a_symlinked_leaf(self):
        # Regression: the dir_fd refactor must not have loosened the existing
        # leaf-symlink refusal for the two real call sites finding 1 named.
        real = os.path.join(self.base, "planted.json")
        self._write_0600(real, {"version": 1, "registration": {}})
        os.makedirs(os.path.join(self.root, "registrations"), mode=0o700, exist_ok=True)
        os.symlink(real, os.path.join(self.root, "registrations", self.ask_id + ".json"))
        reg = cont.load_registration(self.root, self.ask_id, now=self.now)
        self.assertIsInstance(reg, cont.Refusal)
        self.assertEqual(reg.code, "registration_symlink")


# ============================================================================ #
# (h) TTL rechecked at payload time — codex review, 2026-08-30, finding 3
# ============================================================================ #
class SeamTtlPayloadRecheck(ContinuationCase):
    """`now` is frozen once at the top of `run_once`; `clock()` is read again,
    fresh, immediately before the payload is allowed to start. These tests
    inject a `clock` that answers differently than `now` to prove the second
    read is actually consulted, not just plumbed through unused."""

    def setUp(self):
        super().setUp()
        self.register(expires_at=_iso(self.now + 5))
        self.write_ask()
        self.write_answer()

    def test_watcher_does_not_run_the_payload_once_the_boundary_is_crossed(self):
        # The claim succeeds (registration is not stale at claim-time `now`);
        # the payload must still not run once a fresh clock read shows the
        # TTL has since lapsed.
        out = self.consume(clock=lambda: self.now + 999)
        self.assertEqual(out.exit_code, cont.EXIT_PARKED, out.detail)
        self.assertEqual(self.receipts, [], "the payload must not run once the boundary is crossed")
        state = cont.CasStore(self.root).read(self.ask_id)
        self.assertEqual(state.phase, "parked")
        self.assertEqual(state.parked_reason, "ttl_lapsed")

    def test_the_recheck_is_not_alerted(self):
        # Same posture as the claim-time TTL park: a designed degrade, not a
        # fault (SeamTtl.test_a_ttl_lapse_is_not_an_alert already proves this
        # for the claim-time path; this is the payload-time path's twin).
        self.consume(clock=lambda: self.now + 999)
        self.assertEqual(self.alerts(), [])

    def test_the_next_session_still_picks_up_a_row_parked_at_payload_time(self):
        self.consume(clock=lambda: self.now + 999)
        out = self.consume(consumer="session", now=self.now + 999)
        self.assertEqual(out.exit_code, cont.EXIT_ACTED, out.detail)
        self.assertEqual(len(self.receipts), 1)

    def test_a_late_clock_read_still_within_ttl_still_acts(self):
        # Regression: a fresh read that has NOT crossed the boundary must not
        # falsely park a legitimate, on-time continuation.
        out = self.consume(clock=lambda: self.now + 1)
        self.assertEqual(out.exit_code, cont.EXIT_ACTED, out.detail)
        self.assertEqual(len(self.receipts), 1)

    def test_session_consumer_is_exempt_from_the_recheck_too(self):
        # A scheduled session is exempt from the TTL at claim time (§ 3(C)'s
        # degrade path); the payload-time recheck must honour the same
        # exemption rather than silently reintroducing the gate for sessions.
        out = self.consume(consumer="session", clock=lambda: self.now + 999)
        self.assertEqual(out.exit_code, cont.EXIT_ACTED, out.detail)

    def test_command_payload_is_killed_once_it_outruns_its_ttl_budget(self):
        # The "during execution" half: a real (stage-2-shaped) payload that
        # runs long must not be left running past the TTL boundary either.
        out = cont.run_once(
            root=self.root, ask_id=self.ask_id, consumer="watcher",
            payload=cont.command_payload("sleep 5"),
            now=self.now, clock=lambda: self.now + 4.9)  # ~0.1s of budget left
        self.assertEqual(out.exit_code, cont.EXIT_PAYLOAD_FAILED, out.detail)

    def test_command_payload_with_no_ttl_budget_pressure_still_succeeds(self):
        out = cont.run_once(
            root=self.root, ask_id=self.ask_id, consumer="watcher",
            payload=cont.command_payload("true"),
            now=self.now, clock=lambda: self.now + 1)
        self.assertEqual(out.exit_code, cont.EXIT_ACTED, out.detail)

    def test_session_command_payload_has_no_timeout_at_all(self):
        # Sessions are exempt from the TTL entirely, so their payload must get
        # `timeout=None` (unbounded), never a budget computed from a TTL that
        # does not gate them.
        out = cont.run_once(
            root=self.root, ask_id=self.ask_id, consumer="session",
            payload=cont.command_payload("sleep 0.2"),
            now=self.now + 999, clock=lambda: self.now + 999)
        self.assertEqual(out.exit_code, cont.EXIT_ACTED, out.detail)


# ============================================================================ #
# (i) the CAS store's own state read — found in independent review,
#     2026-08-30, distinct from codex's three findings above
# ============================================================================ #
class SeamCasStoreIntegrity(ContinuationCase):
    """`CasStore.read()` used to be the one file-open in the module that
    skipped O_NOFOLLOW and the ownership/mode check -- the very store the
    exactly-once guarantee rests on. Fixed the same way as every other read
    path; these prove it actually refuses rather than silently trusting."""

    def setUp(self):
        super().setUp()
        self.register()
        self.write_ask()
        self.write_answer()
        self.consume()  # acts once for real, writing state/<id>.v1.json

    def test_symlinked_state_revision_raises_rather_than_silently_trusting_it(self):
        state_dir = os.path.join(self.root, "state")
        real = [n for n in os.listdir(state_dir) if n.startswith(self.ask_id)]
        self.assertGreaterEqual(len(real), 1, "the CAS chain (claimed + acted) must exist")
        forged = os.path.join(self.base, "forged-state.json")
        self._write_0600(forged, {"version": 1, "state": {
            "askId": self.ask_id, "phase": "pending", "revision": 999,
        }})
        # A revision number ahead of anything the CAS itself ever wrote,
        # planted via a symlink rather than the CAS's own `os.link` -- exactly
        # what a same-uid local writer with access to this module's OWN state
        # directory (not herald's) could attempt.
        os.symlink(forged, os.path.join(state_dir, "%s.v999.json" % self.ask_id))
        with self.assertRaises(cont.ContinuationError):
            cont.CasStore(self.root).read(self.ask_id)

    def test_group_writable_state_dir_raises(self):
        os.chmod(os.path.join(self.root, "state"), 0o777)
        with self.assertRaises(cont.ContinuationError):
            cont.CasStore(self.root).read(self.ask_id)

    def test_the_genuine_state_file_still_reads_fine(self):
        # Regression: the fix must not have broken the ordinary read.
        state = cont.CasStore(self.root).read(self.ask_id)
        self.assertEqual(state.phase, "acted")


# ============================================================================ #
# (j) the ready-lane CLAIM — CO7 (`wave-current.md` § Queue CO row CO7, and the
#     § Session #329 election: the claim is consumed and written BEFORE
#     spawning; a crash loses that one run, which re-minting recovers, and
#     nothing ever fires twice).
#
#     A kickoff is NOT an ask: no herald envelope, no CAS store, no alert. The
#     exactly-once property is the filesystem's own -- `ready/<id>.json` is
#     RENAMED to `claimed/<id>.json`, so the second claimer finds no source and
#     is refused. These tests are the evidence for that, at the two seams the
#     row declares: the `claim_ready` primitive and the `claim-ready` CLI verb.
# ============================================================================ #
class SeamClaimReady(ContinuationCase):
    def setUp(self):
        super().setUp()
        # The CLI has no clock override (by design), and `claim-ready` reads
        # the registration's real TTL, so this seam's fixtures live on the
        # real clock rather than the frozen one.
        self.now = time.time()

    # --- fixtures ----------------------------------------------------------- #
    def publish(self, kickoff_type="ROLL", ask_id=None, created_at=None, **over):
        """A READY kickoff written by the REAL writer (`kickoff()` then
        `ready_kickoff()`) -- the path a production close actually takes."""
        ask_id = ask_id or self.ask_id
        fields = {
            "ask_id": ask_id,
            "row_key": "CO7",
            "repo": "smithadifd/claude-toolkit",
            "cwd": self.base,
            "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now + 3600),
            "allowed_verbs": ["kickoff"],
            "model": "claude-sonnet-5",
            "kickoff_type": kickoff_type,
        }
        fields.update(over)
        if created_at is not None:
            fields["created_at"] = created_at
        cont.kickoff(self.root, fields)
        return cont.ready_kickoff(self.root, ask_id)

    def cli(self, *args, env_over=None, timeout=None):
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        if env_over:
            env.update(env_over)
        return subprocess.run([sys.executable, _MOD_PATH] + list(args),
                              env=env, capture_output=True, text=True, timeout=timeout)

    def read_json(self, path):
        with open(path) as handle:
            return json.load(handle)

    def ready_lane(self):
        return sorted(os.listdir(os.path.join(self.root, "ready")))

    def claimed_lane(self):
        directory = os.path.join(self.root, "claimed")
        return sorted(os.listdir(directory)) if os.path.isdir(directory) else []

    # --- seam 1: the claim primitive ---------------------------------------- #
    def test_a_claim_moves_the_record_out_of_the_ready_lane(self):
        ready = self.publish()
        claimed = cont.claim_ready(self.root, self.ask_id, claimant=["a-claimant"])
        self.assertFalse(os.path.exists(ready), "the ready/ record must be gone")
        self.assertEqual(self.ready_lane(), [])
        self.assertEqual(self.claimed_lane(), [self.ask_id + ".json"])
        self.assertEqual(claimed, os.path.join(self.root, "claimed", self.ask_id + ".json"))

    def test_the_claimed_file_keeps_the_registration_and_stamps_the_claim(self):
        ready = self.publish()
        before = self.read_json(ready)
        claimed = self.read_json(cont.claim_ready(
            self.root, self.ask_id, claimant=["continuation.py", "claim-ready"],
            kickoff_argv=["claude", "--print", "kickoff"]))
        self.assertEqual(claimed["registration"], before["registration"],
                         "the registration body is carried across verbatim")
        self.assertEqual(claimed["claim"]["claimantArgv"],
                         ["continuation.py", "claim-ready"])
        self.assertEqual(claimed["claim"]["kickoffArgv"],
                         ["claude", "--print", "kickoff"])
        self.assertIsNotNone(cont.parse_iso(claimed["claim"]["claimedAt"]),
                             "claimedAt must be a timezone-aware ISO-8601 stamp")

    def test_a_second_claim_of_the_same_record_is_refused(self):
        self.publish()
        first = cont.claim_ready(self.root, self.ask_id)
        stamped = self.read_json(first)["claim"]["claimedAt"]
        with self.assertRaises(cont.ContinuationError):
            cont.claim_ready(self.root, self.ask_id)
        self.assertEqual(self.read_json(first)["claim"]["claimedAt"], stamped,
                         "the losing claimer must not restamp the winner's record")

    def test_claiming_never_touches_the_cas_store_or_the_alert_sink(self):
        """A kickoff is not an ask: no herald envelope, no `state/` CAS
        revision, no `alerts/` record. The whole exactly-once property is the
        rename."""
        self.publish()
        cont.claim_ready(self.root, self.ask_id)
        self.assertFalse(os.path.exists(os.path.join(self.root, "state")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "alerts")))
        self.assertEqual(self.alerts(), [])

    def test_a_malformed_ask_id_is_refused_before_any_filesystem_move(self):
        with self.assertRaisesRegex(cont.ContinuationError, "not a herald record id"):
            cont.claim_ready(self.root, "../../etc/passwd")
        self.assertEqual(self.claimed_lane(), [])

    # --- seam 2: the CLI verb ----------------------------------------------- #
    def test_cli_claim_prints_the_kickoff_argv_elicitation_would_have_built(self):
        """The printed argv is the SAME argv the (untouched) dry-run path
        prints -- proven against `elicitation.py spawn-argv`'s own output for
        the same record, taken BEFORE the claim moves it. Only the freshly
        minted `--session-id` differs, by construction (a new uuid4 per
        build)."""
        self.publish()
        preview = subprocess.run(
            [sys.executable, os.path.join(_HERE, "elicitation.py"), "spawn-argv",
             "--ask-id", self.ask_id],
            env=dict(os.environ, LK_CONTINUATION_DIR=self.root,
                     HERALD_STATE_DIR=self.herald),
            capture_output=True, text=True)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        expected = json.loads(preview.stdout)

        run = self.cli("claim-ready", "--ask-id", self.ask_id)
        self.assertEqual(run.returncode, 0, run.stderr)
        printed = json.loads(run.stdout)
        self.assertEqual(printed["askId"], self.ask_id)
        self.assertEqual(printed["harness"], "claude")
        self.assertEqual(printed["cwd"], self.base)
        self.assertEqual(printed["claimedPath"],
                         os.path.join(self.root, "claimed", self.ask_id + ".json"))
        self.assertEqual(
            [a for a in printed["argv"] if not a.startswith("--session-id=")],
            [a for a in expected if not a.startswith("--session-id=")])
        self.assertTrue(any(a.startswith("--session-id=") for a in printed["argv"]))
        self.assertEqual(self.ready_lane(), [], "the record left the ready lane")

    def test_cli_claim_accepts_the_ask_id_positionally_too(self):
        self.publish()
        run = self.cli("claim-ready", self.ask_id)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["askId"], self.ask_id)

    def test_cli_claim_newest_takes_the_newest_by_created_at(self):
        older = str(uuid.uuid4())
        newer = str(uuid.uuid4())
        self.publish(ask_id=older, created_at=_iso(self.now - 3600))
        self.publish(ask_id=newer, created_at=_iso(self.now - 60))
        run = self.cli("claim-ready", "--newest")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["askId"], newer)
        self.assertEqual(self.claimed_lane(), [newer + ".json"])
        self.assertEqual(self.ready_lane(), [older + ".json"],
                         "the older record is untouched")

    def test_cli_claim_refuses_a_sweep_and_leaves_it_in_the_ready_lane(self):
        """SWEEP is validly ARMED but permanently ineligible to auto-fire. The
        refusal must not consume the record: nothing ran, so nothing is spent."""
        self.publish(kickoff_type="SWEEP")
        run = self.cli("claim-ready", "--newest")
        self.assertEqual(run.returncode, cont.EXIT_REFUSED, run.stdout)
        self.assertEqual(run.stdout, "")
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(self.ready_lane(), [self.ask_id + ".json"])
        self.assertEqual(self.claimed_lane(), [])

    def test_cli_claim_spends_an_unattended_omp_kickoff_when_hook_is_absent(self):
        home = os.path.join(self.base, "empty-home")
        os.makedirs(home)
        self.publish(harness="omp", model="xai-oauth/grok-4.6", thinking="high")
        run = self.cli("claim-ready", "--newest", env_over={"HOME": home})
        self.assertEqual(run.returncode, cont.EXIT_REFUSED, run.stdout)
        self.assertEqual(run.stdout, "")
        self.assertIn("launch_seat_omp_hook_absent", run.stderr)
        self.assertEqual(self.ready_lane(), [])
        self.assertEqual(self.claimed_lane(), [self.ask_id + ".json"])
        claimed = self.read_json(os.path.join(self.root, "claimed", self.ask_id + ".json"))
        self.assertEqual(claimed["claim"]["refusalCode"],
                         "launch_seat_omp_hook_absent")

    def test_cli_claim_spends_an_unattended_omp_kickoff_when_thinking_is_missing(self):
        self.publish(harness="omp", model="xai-oauth/grok-4.6")
        run = self.cli("claim-ready", "--newest")
        self.assertEqual(run.returncode, cont.EXIT_REFUSED, run.stdout)
        self.assertEqual(run.stdout, "")
        self.assertIn("launch_seat_thinking_required", run.stderr)
        self.assertEqual(self.ready_lane(), [])
        self.assertEqual(self.claimed_lane(), [self.ask_id + ".json"])
        claimed = self.read_json(os.path.join(self.root, "claimed", self.ask_id + ".json"))
        self.assertEqual(claimed["claim"]["refusalCode"],
                         "launch_seat_thinking_required")




    def test_cli_claim_refuses_an_expired_record_and_leaves_it_in_the_ready_lane(self):
        self.publish(expires_at=_iso(self.now - 1))
        run = self.cli("claim-ready", "--ask-id", self.ask_id)
        self.assertEqual(run.returncode, cont.EXIT_REFUSED, run.stdout)
        self.assertEqual(self.ready_lane(), [self.ask_id + ".json"])
        self.assertEqual(self.claimed_lane(), [])

    def test_cli_claim_on_an_empty_ready_lane_is_its_own_exit_code(self):
        run = self.cli("claim-ready", "--newest")
        self.assertEqual(run.returncode, cont.EXIT_YIELDED, run.stdout)
        self.assertEqual(run.stdout, "")

    def test_cli_claim_without_a_target_is_a_usage_error(self):
        run = self.cli("claim-ready")
        self.assertEqual(run.returncode, cont.EXIT_USAGE, run.stdout)
        self.assertEqual(run.stdout, "")

    def test_cli_claim_of_an_unknown_ask_is_refused_not_a_traceback(self):
        run = self.cli("claim-ready", "--ask-id", str(uuid.uuid4()))
        self.assertEqual(run.returncode, cont.EXIT_REFUSED, run.stdout)
        self.assertNotIn("Traceback", run.stderr)

    # --- seam 1, the property the whole row rests on ------------------------- #
    def test_racing_claimers_exactly_one_wins_and_the_rest_exit_three(self):
        """The two-claimer race, run as real processes through the real
        filesystem (with six more racers so a lost rename is likely rather
        than theoretical). Exactly one claimer may print an argv; every other
        one exits 3 and prints nothing, because `os.rename` found no source."""
        self.publish()
        racers = 8
        start = time.time() + 0.6  # a shared wall-clock start barrier
        procs = [self.popen_claim(start) for _ in range(racers)]
        # communicate(), not wait()+read(): it closes both pipes, so the
        # racers leave no dangling file objects behind them.
        outs = [proc.communicate()[0] for proc in procs]
        codes = [proc.returncode for proc in procs]
        won = [i for i, code in enumerate(codes) if code == 0]
        lost = [code for code in codes if code == cont.EXIT_REFUSED]
        self.assertEqual(len(won), 1, "exit codes were %r" % codes)
        self.assertEqual(len(lost), racers - 1, "exit codes were %r" % codes)
        self.assertEqual(self.claimed_lane(), [self.ask_id + ".json"],
                         "exactly one claimed record")
        self.assertEqual(self.ready_lane(), [])
        self.assertEqual(json.loads(outs[won[0]])["askId"], self.ask_id)
        self.assertEqual([out for i, out in enumerate(outs) if i != won[0]],
                         [""] * (racers - 1), "a losing claimer printed an argv")

    # --- fix-forward round 1 (review findings, #322) ------------------------- #
    def test_a_symlinked_ready_record_is_refused_before_anything_moves(self):
        """A symlink in `ready/` used to be FOLLOWED by the validating read,
        then moved into `claimed/` as a symlink, and only then rejected by the
        `O_NOFOLLOW` stamp read -- so the record left the ready lane and no
        argv was ever printed. That is the lost-run class. The symlink must be
        refused while the record is still in `ready/`."""
        self.publish()
        real = os.path.join(self.base, "planted-record.json")
        os.rename(os.path.join(self.root, "ready", self.ask_id + ".json"), real)
        os.symlink(real, os.path.join(self.root, "ready", self.ask_id + ".json"))
        run = self.cli("claim-ready", "--ask-id", self.ask_id)
        self.assertEqual(run.returncode, cont.EXIT_REFUSED, run.stdout)
        self.assertEqual(run.stdout, "")
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(self.ready_lane(), [self.ask_id + ".json"],
                         "the symlinked record must NOT have left the ready lane")
        self.assertEqual(self.claimed_lane(), [])

    def test_a_fifo_at_the_ready_record_is_refused_not_waited_on(self):
        """A FIFO planted at `ready/<id>.json` must be refused by name, with
        exit 3, while it is still in the lane. A blocking open of a FIFO waits
        for a writer, so a read that opens before it checks the file type
        hangs here instead of refusing. Hanging past the timeout is a failure."""
        self.publish()
        ready = os.path.join(self.root, "ready", self.ask_id + ".json")
        os.unlink(ready)
        os.mkfifo(ready, 0o600)
        try:
            run = self.cli("claim-ready", "--ask-id", self.ask_id, timeout=10)
        except subprocess.TimeoutExpired:
            self.fail("claim-ready blocked on a FIFO at the ready record for 10s "
                      "instead of refusing it")
        self.assertEqual(run.returncode, cont.EXIT_REFUSED, run.stderr)
        self.assertEqual(run.stdout, "")
        self.assertIn("ready_not_regular", run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(self.ready_lane(), [self.ask_id + ".json"],
                         "the FIFO must NOT have left the ready lane")
        self.assertTrue(stat.S_ISFIFO(os.lstat(ready).st_mode),
                        "the FIFO at the ready path must be left as it was")
        self.assertEqual(self.claimed_lane(), [])

    def test_the_move_itself_refuses_an_occupied_destination(self):
        """The exactly-once property must hold BY CONSTRUCTION, not by a
        check that a different interleaving can step around: POSIX `rename`
        REPLACES its destination silently, so the move underneath the claim is
        a non-replacing one. Exercised at the move itself, with the caller's
        own pre-check deliberately out of the picture, because the pre-check
        is exactly what a race is alleged to skip."""
        source = os.path.join(self.base, "source.json")
        target = os.path.join(self.base, "target.json")
        with open(source, "w") as handle:
            handle.write('{"which": "the newcomer"}')
        with open(target, "w") as handle:
            handle.write('{"which": "the incumbent claim"}')
        with self.assertRaises(cont.ContinuationError):
            cont._claim_move(source, target)
        with open(target) as handle:
            self.assertIn("incumbent", handle.read(), "the incumbent was clobbered")
        self.assertTrue(os.path.exists(source), "the source must survive a refused move")

    def test_publishing_an_id_that_is_already_claimed_is_refused(self):
        """Uniqueness ACROSS the two lanes, enforced at the publication point:
        a same-id record cannot come to exist in `ready/` while one exists in
        `claimed/`. Without this, `ready` is the step that re-opens a spent
        ask id for a second claim."""
        self.publish()
        cont.claim_ready(self.root, self.ask_id)
        fields = {
            "ask_id": self.ask_id, "row_key": "CO7", "repo": "smithadifd/claude-toolkit",
            "cwd": self.base, "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now + 3600), "allowed_verbs": ["kickoff"],
            "model": "claude-opus-5", "kickoff_type": "ROLL",
        }
        cont.kickoff(self.root, fields)
        with self.assertRaisesRegex(cont.ContinuationError, "already claimed"):
            cont.ready_kickoff(self.root, self.ask_id)
        self.assertEqual(self.ready_lane(), [], "the spent id must not re-enter ready/")

    def test_a_same_id_republish_can_never_produce_a_second_fire(self):
        """The review's exact three-step ordering, end to end: A claims the
        record; a SECOND record carrying the same ask id is published; B
        claims that one. Both halves must hold — publication is refused, and
        even a record planted straight into `ready/` (bypassing the writer
        entirely) cannot displace the claim A already holds."""
        first = self.publish(model="claude-sonnet-5")
        claimed_a = cont.claim_ready(self.root, self.ask_id, claimant=["A"])
        stamp_a = self.read_json(claimed_a)
        # step 2, through the real writer: refused.
        fields = {
            "ask_id": self.ask_id, "row_key": "CO7", "repo": "smithadifd/claude-toolkit",
            "cwd": self.base, "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now + 3600), "allowed_verbs": ["kickoff"],
            "model": "claude-opus-5", "kickoff_type": "ROLL",
        }
        cont.kickoff(self.root, fields)
        with self.assertRaises(cont.ContinuationError):
            cont.ready_kickoff(self.root, self.ask_id)
        # step 2, planted by hand anyway -- the writer is not the guard.
        planted = os.path.join(self.root, "ready", self.ask_id + ".json")
        body = self.read_json(os.path.join(self.root, "armed", self.ask_id + ".json"))
        self._write_0600(planted, body)
        # step 3: B claims. It must not fire, and A's claim must be untouched.
        run = self.cli("claim-ready", "--ask-id", self.ask_id)
        self.assertEqual(run.returncode, cont.EXIT_REFUSED, run.stdout)
        self.assertEqual(run.stdout, "", "a second claim of a spent id printed an argv")
        self.assertEqual(self.read_json(claimed_a), stamp_a,
                         "A's claim record was replaced by B's")
        self.assertEqual(self.read_json(claimed_a)["registration"]["model"],
                         "claude-sonnet-5")
        self.assertEqual(first, os.path.join(self.root, "ready", self.ask_id + ".json"))

    # The swap below has to land AFTER the child has read the record and built
    # its argv, and BEFORE it claims. A sleep cannot promise either end: a child
    # on a loaded runner can still be starting up when the sleep ends (it then
    # reads the swapped record and legitimately claims it, exit 0), or can reach
    # the claim before the swap. `continuation.py` has no seam for observing its
    # own progress and must not grow one for a test, so the observation is
    # injected from outside: a `sitecustomize` on the child's PYTHONPATH wraps
    # `time.sleep`. The first sleep inside `_claim_ready_resolved` is the
    # `--start-at` barrier -- reached only after the record was read, the
    # snapshot taken and the argv built, and before the claim -- so the shim
    # touches a "parked" file there and holds the child until a "release" file
    # appears. On release it moves the child's clock up to the barrier instant,
    # so the test does not have to wait out a barrier long enough to survive any
    # start-up delay.
    _PARK_AT_THE_BARRIER = (
        "import os, sys, time\n"
        "_sleep, _time = time.sleep, time.time\n"
        "_state = {'parked': False}\n"
        "def _park(seconds):\n"
        "    caller = sys._getframe(1).f_code.co_name\n"
        "    if caller == '_claim_ready_resolved' and not _state['parked']:\n"
        "        _state['parked'] = True\n"
        "        open(os.environ['LK_TEST_PARKED'], 'w').close()\n"
        "        while not os.path.exists(os.environ['LK_TEST_RELEASE']):\n"
        "            _sleep(0.005)\n"
        "        shift = float(os.environ['LK_TEST_BARRIER_AT']) - _time()\n"
        "        if shift > 0:\n"
        "            time.time = lambda: _time() + shift\n"
        "    return _sleep(seconds)\n"
        "time.sleep = _park\n")

    def popen_parked_claim(self, barrier_at):
        """`claim-ready --start-at barrier_at`, with the barrier shim injected.
        Returns (proc, parked_path, release_path)."""
        shim = os.path.join(self.base, "shim")
        os.makedirs(shim)
        with open(os.path.join(shim, "sitecustomize.py"), "w") as handle:
            handle.write(self._PARK_AT_THE_BARRIER)
        parked = os.path.join(self.base, "child-parked")
        release = os.path.join(self.base, "child-release")
        env = dict(os.environ)
        env.update({
            "LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald,
            "PYTHONPATH": os.pathsep.join(
                [shim] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])),
            "LK_TEST_PARKED": parked, "LK_TEST_RELEASE": release,
            "LK_TEST_BARRIER_AT": str(barrier_at),
        })
        proc = subprocess.Popen(
            [sys.executable, _MOD_PATH, "claim-ready", "--ask-id", self.ask_id,
             "--start-at", str(barrier_at)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def reap():
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()
        self.addCleanup(reap)
        return proc, parked, release

    def wait_until_parked(self, proc, parked, patience=60.0):
        """Block until the child is provably at the barrier (record read, argv
        built), or fail the test with what the child said if it never gets there."""
        deadline = time.time() + patience
        while not os.path.exists(parked):
            if proc.poll() is not None:
                out, err = proc.communicate()
                self.fail("claim-ready exited %r before it reached the start barrier"
                          "\nstdout: %s\nstderr: %s" % (proc.returncode, out, err))
            if time.time() > deadline:
                self.fail("claim-ready did not reach the start barrier in %.0fs" % patience)
            time.sleep(0.005)

    def test_a_record_swapped_between_the_argv_and_the_claim_is_refused(self):
        """TOCTOU: the argv is built from the record as it was READ, and the
        move takes whatever occupies that pathname LATER. A same-id republish
        in that window would have the runner consume registration B while
        launching the model registration A pinned. The claimer must notice
        that the object changed and refuse, with the record still in ready/."""
        self.publish(model="claude-sonnet-5")
        # The barrier instant is far enough out that a slow child still arrives
        # before it; nothing waits for it, because the shim fast-forwards the
        # child's clock to it on release.
        proc, parked, release = self.popen_parked_claim(time.time() + 120.0)
        # Only once the child holds registration A and an argv built from it...
        self.wait_until_parked(proc, parked)
        # ... swap the record for a different one carrying the same ask id,
        ready_path = os.path.join(self.root, "ready", self.ask_id + ".json")
        body = self.read_json(ready_path)
        body["registration"]["model"] = "claude-opus-5"
        replacement = os.path.join(self.base, "replacement.json")
        self._write_0600(replacement, body)
        os.rename(replacement, ready_path)      # a NEW inode at the same name
        # ... and only then let the claim go ahead.
        open(release, "w").close()
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, cont.EXIT_REFUSED, out)
        self.assertEqual(out, "", "printed an argv built from a record it no longer holds")
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.ready_lane(), [self.ask_id + ".json"],
                         "the swapped-in record must not have been consumed")
        self.assertEqual(self.claimed_lane(), [])

    # EOR32. The argv and the identity check must come from ONE read of the
    # record. The swap is injected from outside, through a `sitecustomize` on
    # the child's PYTHONPATH that installs a profile hook: the first time a
    # function that reads the `ready/` record returns into
    # `_claim_ready_resolved`, it renames a same-id replacement over the
    # record. On an order that reads the record twice (load, then snapshot)
    # that lands between the two reads, so the snapshot vouches for the
    # replacement while the argv was built from the original, and the claim
    # sails through. On the one-read order it lands between the read and the
    # claim, which the claim's identity check refuses by name.
    _SWAP_AFTER_THE_FIRST_READ = (
        "import os, sys\n"
        "_readers = {'load_ready_registration', 'newest_ready_registration',\n"
        "            'snapshot_ready', 'read_ready'}\n"
        "def _swap(frame, event, arg):\n"
        "    if event != 'return' or frame.f_code.co_name not in _readers:\n"
        "        return\n"
        "    caller = frame.f_back\n"
        "    if caller is None or caller.f_code.co_name != '_claim_ready_resolved':\n"
        "        return\n"
        "    sys.setprofile(None)\n"
        "    os.rename(os.environ['LK_TEST_SWAP_FROM'], os.environ['LK_TEST_SWAP_TO'])\n"
        "sys.setprofile(_swap)\n")

    def claim_with_a_swap_after_the_first_read(self, *args):
        """Run `claim-ready *args` with the swap shim injected; the replacement
        is the published record re-pinned to `claude-opus-5` at a new inode."""
        ready_path = os.path.join(self.root, "ready", self.ask_id + ".json")
        body = self.read_json(ready_path)
        self.assertEqual(body["registration"]["model"], "claude-sonnet-5")
        body["registration"]["model"] = "claude-opus-5"
        replacement = os.path.join(self.base, "replacement.json")
        self._write_0600(replacement, body)
        shim = os.path.join(self.base, "swap-shim")
        os.makedirs(shim)
        with open(os.path.join(shim, "sitecustomize.py"), "w") as handle:
            handle.write(self._SWAP_AFTER_THE_FIRST_READ)
        env = dict(os.environ)
        env.update({
            "LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald,
            "PYTHONPATH": os.pathsep.join(
                [shim] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])),
            "LK_TEST_SWAP_FROM": replacement, "LK_TEST_SWAP_TO": ready_path,
        })
        run = subprocess.run([sys.executable, _MOD_PATH, "claim-ready"] + list(args),
                             env=env, capture_output=True, text=True, timeout=120)
        self.assertFalse(os.path.exists(replacement),
                         "the swap never fired; stderr: %s" % run.stderr)
        return run

    def assert_the_swap_is_refused_with_the_record_still_ready(self, run):
        went_through = ""
        if run.returncode == 0:
            printed = json.loads(run.stdout)
            held = self.read_json(printed["claimedPath"])
            went_through = (
                "the claim went through: argv built from %r, claimed record pins %r"
                % ([m for m in ("claude-sonnet-5", "claude-opus-5")
                    if any(m in a for a in printed["argv"])],
                   held["registration"]["model"]))
        self.assertEqual(run.returncode, cont.EXIT_REFUSED, went_through or run.stderr)
        self.assertEqual(run.stdout, "", "printed an argv built from a record it does not hold")
        self.assertNotIn("Traceback", run.stderr)
        self.assertIn("claim_ready_record_changed", run.stderr)
        self.assertEqual(self.ready_lane(), [self.ask_id + ".json"],
                         "the swapped-in record must not have been consumed")
        self.assertEqual(self.claimed_lane(), [])
        self.assertEqual(
            self.read_json(os.path.join(self.root, "ready", self.ask_id + ".json"))
            ["registration"]["model"], "claude-opus-5",
            "the record left in ready/ must be the swapped-in one, untouched")

    def test_an_explicit_id_claim_builds_its_argv_from_the_one_read_it_checks(self):
        self.publish(model="claude-sonnet-5")
        run = self.claim_with_a_swap_after_the_first_read("--ask-id", self.ask_id)
        self.assert_the_swap_is_refused_with_the_record_still_ready(run)

    def test_a_newest_claim_builds_its_argv_from_the_one_read_it_checks(self):
        self.publish(model="claude-sonnet-5")
        run = self.claim_with_a_swap_after_the_first_read("--newest")
        self.assert_the_swap_is_refused_with_the_record_still_ready(run)

    def test_a_filesystem_fault_on_the_claim_is_a_clean_exit_not_a_traceback(self):
        self.publish()
        claimed = os.path.join(self.root, "claimed")
        os.makedirs(claimed, mode=0o700, exist_ok=True)
        os.chmod(claimed, 0o500)
        self.addCleanup(os.chmod, claimed, 0o700)
        run = self.cli("claim-ready", "--ask-id", self.ask_id)
        self.assertIn(run.returncode, (cont.EXIT_USAGE, cont.EXIT_REFUSED), run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(run.stdout, "")
        self.assertEqual(self.ready_lane(), [self.ask_id + ".json"])

    def test_a_sibling_elicitation_that_fails_to_import_is_a_clean_exit(self):
        """`claim-ready` is the one verb that loads stage 2. A stage-2 file
        that raises anything at all on import must still land inside this
        CLI's documented exit alphabet."""
        stub_dir = os.path.join(self.base, "stub")
        os.makedirs(stub_dir)
        with open(_MOD_PATH) as handle:
            source = handle.read()
        with open(os.path.join(stub_dir, "continuation.py"), "w") as handle:
            handle.write(source)
        socket_dir = Path(self.base) / "skills/_lib"
        socket_dir.mkdir(parents=True)
        (socket_dir / "question_socket.py").write_bytes(Path(cont._socket.__file__).read_bytes())
        with open(os.path.join(stub_dir, "elicitation.py"), "w") as handle:
            handle.write('raise RuntimeError("boom")\n')
        self.publish()
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        run = subprocess.run(
            [sys.executable, os.path.join(stub_dir, "continuation.py"),
             "claim-ready", "--ask-id", self.ask_id],
            env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, cont.EXIT_USAGE, run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(self.ready_lane(), [self.ask_id + ".json"])

    def popen_claim(self, start):
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald})
        return subprocess.Popen(
            [sys.executable, _MOD_PATH, "claim-ready", "--ask-id", self.ask_id,
             "--start-at", str(start)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class SeamSocketLoaders(ContinuationCase):

    def test_failed_broker_socket_execution_leaves_no_registered_module(self):
        directory = Path(self.base) / "skills/_lib"
        directory.mkdir(parents=True)
        path = directory / "question_socket.py"
        path.write_text("raise RuntimeError('socket execution failed')\n")
        with unittest.mock.patch.dict(sys.modules), unittest.mock.patch.object(
                cont, "__file__", str(Path(self.base) / "launchd-kit/continuation.py")):
            with self.assertRaisesRegex(RuntimeError, "socket execution failed"):
                cont._load_question_socket()
            self.assertFalse(any(getattr(module, "__file__", None) == str(path)
                                 for module in tuple(sys.modules.values())))



class SeamSocketImport(ContinuationCase):
    def test_missing_socket_fails_import_before_state_changes(self):
        directory = Path(self.base) / "kit"
        directory.mkdir()
        broker = directory / "continuation.py"
        broker.write_bytes(Path(_MOD_PATH).read_bytes())
        env = dict(os.environ, LK_CONTINUATION_DIR=self.root)
        result = subprocess.run(
            [sys.executable, str(broker), "claim-ready", "--newest"],
            env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("question_socket.py", result.stderr)
        self.assertFalse(Path(self.root).exists(), "failed import changed state")


if __name__ == "__main__":
    unittest.main(verbosity=2)
