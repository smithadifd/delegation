#!/usr/bin/env python3
"""Fixture suite for elicitation.py — the Stage-2 elicitation semantics.

Run with:  python3 launchd-kit/test-elicitation.py
       or:  cd launchd-kit && python3 test-elicitation.py

Stdlib unittest, no pytest, no network, no launchctl, NO `claude`. Every test
runs against a temp root; nothing here reads or writes the real ~/.herald or
~/.claude/continuations, and no test ever spawns a real model — the runner at
the argv seam is injected in every case, and one test proves a real `claude` on
PATH is never invoked.

WHAT THIS SUITE IS. `foundry/roadmaps/feedback-broker.md` § 11 stage 2 is
"a branch-declared interview (<= the Q3 depth) pitched and answered from the
phone; tap-vs-text semantics proven (text produces a re-pitch, never action)".
The phone half needs an ARMED watcher, which is R7's six-condition gate and
explicitly out of this row's scope — so, exactly as for stage 1, this file IS
the evidence. One class per seam:

  (1) SeamInterview   the branch-declaration record: typed, depth <= 2, fail-closed
  (2) SeamArgv        the `claude --resume` argv builder: what it emits, and refuses
  (3) SeamDispatch    tap vs text: a tap resumes, text re-pitches and NEVER acts
  (4) ExactlyOnce     a second tap is a no-op; a replayed note is a no-op
  (5) NothingArmed    no launchctl, no plist, no shell, no `claude` ever run

The stage-1 fixtures (herald's ask/pitch/answer/note files, the temp root, the
identity policy) are reused from `test-continuation.py` rather than forked: they
encode a security-relevant on-disk shape, and a second divergent copy of that
shape is how a suite starts proving something the real store no longer does.
"""

import dataclasses
import hashlib
import importlib.util
import json
import os
import shutil

from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
import unittest.mock
import uuid

# --- load the modules under test --------------------------------------------- #
_HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_HERE, filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cont = _load("continuation", "continuation.py")
_t1 = _load("test_continuation", "test-continuation.py")
elic = _load("elicitation", "elicitation.py")

ANDREW_USER_ID = _t1.ANDREW_USER_ID
CHANNEL_ID = _t1.CHANNEL_ID
OTHER_USER_ID = _t1.OTHER_USER_ID
_iso = _t1._iso


class ElicitationCase(_t1.ContinuationCase):
    """Stage-1's fixture root, plus the stage-2 records and an injected runner.

    `self.runs` is the argv seam's whole observable surface: every entry is one
    invocation the builder handed the runner. A test that expects no action
    asserts it is empty.
    """

    def setUp(self):
        super().setUp()
        self.runs = []
        self.session_id = str(uuid.uuid4())

    # --- fixtures ----------------------------------------------------------- #
    def register(self, **over):
        fields = {"session_id": self.session_id, "row_key": "BS11",
                  "allowed_verbs": ["spec-draft", "re-pitch"]}
        fields.update(over)
        return super().register(**fields)

    def branch(self, prompt="Draft the acceptance criteria for the tapped arm.",
               verb="spec-draft", follow_ups=None):
        body = {"prompt": prompt, "verb": verb}
        if follow_ups is not None:
            body["followUps"] = follow_ups
        return body

    def follow_up(self, question="Behind a flag?", keys=("flag", "plain")):
        return {"question": question,
                "options": [{"key": k, "label": k.title()} for k in keys]}

    def declare(self, branches=None, depth=None, ask_id=None, row_key="BS11",
                raw=None, mode=0o600):
        """Write the interview record the way the pitching session would."""
        ask_id = ask_id or self.ask_id
        if raw is None:
            if branches is None:
                branches = {"now": self.branch(follow_ups=[self.follow_up()]),
                            "later": self.branch(prompt="Re-pitch next session.",
                                                 verb="re-pitch")}
            if depth is None:
                depth = 2 if any(b.get("followUps") for b in branches.values()) else 1
            raw = {"version": 1,
                   "interview": {"askId": ask_id, "rowKey": row_key,
                                 "depth": depth, "branches": branches}}
        directory = os.path.join(self.root, "interviews")
        os.makedirs(directory, mode=0o700, exist_ok=True)
        return self._write_0600(os.path.join(directory, ask_id + ".json"), raw, mode=mode)

    def write_note(self, text="can we do this next week instead?", index=0, ask_id=None,
                   user_id=ANDREW_USER_ID, channel_id=CHANNEL_ID, recorded_at=None,
                   interaction_id="1000000000000000002",
                   message_id="1000000000000000001", mode=0o600, body=None):
        """herald's non-binding sink: `notes/<askId>.<n>.json` (ask-store.ts)."""
        ask_id = ask_id or self.ask_id
        recorded = recorded_at if recorded_at is not None else _iso(self.now)
        if body is None:
            body = {"version": 1,
                    "note": {"askId": ask_id, "text": text, "recordedAt": recorded,
                             "receipts": {"interactionId": interaction_id,
                                          "messageId": message_id,
                                          "channelId": channel_id,
                                          "userId": user_id,
                                          "interactionAt": recorded}}}
        return self._write_0600(
            os.path.join(self.herald, "notes", "%s.%d.json" % (ask_id, index)),
            body, mode=mode)

    # --- the runner at the argv seam ---------------------------------------- #
    def recording_runner(self, code=0):
        def run(argv, cwd=None, env=None, timeout=None):
            self.runs.append({"argv": list(argv), "cwd": cwd,
                              "env": dict(env or {}), "timeout": timeout})
            return code

        return run

    # --- the call under test ------------------------------------------------ #
    def dispatch(self, consumer="watcher", now=None, runner=None, **kw):
        effective_now = self.now if now is None else now
        clock = kw.pop("clock", None)
        if clock is None:
            clock = lambda: effective_now
        return elic.dispatch_once(
            root=self.root,
            ask_id=kw.pop("ask_id", self.ask_id),
            consumer=consumer,
            runner=runner if runner is not None else self.recording_runner(),
            now=effective_now,
            clock=clock,
            **kw,
        )

    def load(self, ask_id=None):
        return elic.load_interview(self.root, ask_id or self.ask_id)

    def probe_payload_context(self, probe, consumer="watcher", **kw):
        """Run one continuation whose payload hands the REAL stage-1 context to
        `probe`, and return whatever the probe returned. Used to exercise
        `lease_budget` against a genuine claimed row rather than a hand-built
        dict that could drift from what stage 1 actually passes."""
        box = {}

        def payload(context):
            box["result"] = probe(context)
            return 0

        cont.run_once(root=self.root, ask_id=self.ask_id,
                      consumer=consumer, payload=payload,
                      now=self.now, clock=lambda: self.now, **kw)
        return box.get("result")


# --- (1) the branch-declaration record ---------------------------------------- #
class SeamInterview(ElicitationCase):
    """§ 3(D) + § 10 Q3. The declared tree is typed and fail-closed, exactly like
    the stage-1 registration it rides beside: invalid, absent or too deep ->
    a Refusal, never a guess."""

    def test_a_declared_interview_loads(self):
        self.declare()
        interview = self.load()
        self.assertIsInstance(interview, elic.Interview)
        self.assertEqual(interview.ask_id, self.ask_id)
        self.assertEqual(interview.row_key, "BS11")
        self.assertEqual(interview.depth, 2)
        self.assertEqual(sorted(interview.branches), ["later", "now"])
        self.assertEqual(interview.branches["now"].verb, "spec-draft")
        self.assertEqual(len(interview.branches["now"].follow_ups), 1)
        self.assertEqual(interview.branches["later"].follow_ups, ())

    def test_no_declaration_is_unbound_not_empty(self):
        refusal = self.load()
        self.assertIsInstance(refusal, cont.Refusal)
        self.assertEqual(refusal.code, "interview_unbound")

    def test_depth_three_is_refused(self):
        deep = self.follow_up()
        deep["options"][0]["followUps"] = [self.follow_up(question="and then?")]
        self.declare(branches={"now": self.branch(follow_ups=[deep])})
        refusal = self.load()
        self.assertIsInstance(refusal, cont.Refusal)
        self.assertEqual(refusal.code, "interview_too_deep")

    def test_a_follow_up_that_declares_its_own_follow_ups_is_depth_three(self):
        nested = self.follow_up()
        nested["followUps"] = [self.follow_up()]
        self.declare(branches={"now": self.branch(follow_ups=[nested])})
        self.assertEqual(self.load().code, "interview_too_deep")

    def test_declared_depth_above_the_limit_is_refused(self):
        self.declare(depth=3)
        self.assertEqual(self.load().code, "interview_too_deep")

    def test_declared_depth_must_match_the_declared_tree(self):
        self.declare(branches={"now": self.branch(follow_ups=[self.follow_up()])}, depth=1)
        self.assertEqual(self.load().code, "interview_depth_mismatch")

    def test_a_verb_outside_the_seat_is_refused(self):
        self.declare(branches={"now": self.branch(verb="merge")})
        refusal = self.load()
        self.assertEqual(refusal.code, "verb_not_allowed")

    def test_a_branch_with_no_prompt_is_malformed(self):
        self.declare(branches={"now": {"verb": "spec-draft"}})
        self.assertEqual(self.load().code, "interview_malformed")

    def test_no_branches_at_all_is_malformed(self):
        self.declare(branches={})
        self.assertEqual(self.load().code, "interview_malformed")

    def test_an_unknown_branch_key_is_refused(self):
        self.declare(branches={"now": {"prompt": "p", "verb": "spec-draft",
                                       "onFailure": "spawn a shell"}})
        self.assertEqual(self.load().code, "interview_malformed")

    def test_an_interview_for_another_ask_is_refused(self):
        other = str(uuid.uuid4())
        self.declare(raw={"version": 1,
                          "interview": {"askId": other, "rowKey": "BS11", "depth": 1,
                                        "branches": {"now": self.branch()}}})
        self.assertEqual(self.load().code, "interview_ask_mismatch")

    def test_an_unknown_version_is_refused(self):
        self.declare(raw={"version": 2, "interview": {}})
        self.assertEqual(self.load().code, "interview_malformed")

    def test_a_symlinked_declaration_is_refused(self):
        planted = os.path.join(self.base, "planted.json")
        self._write_0600(planted, {"version": 1, "interview": {
            "askId": self.ask_id, "rowKey": "BS11", "depth": 1,
            "branches": {"now": self.branch()}}})
        directory = os.path.join(self.root, "interviews")
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.symlink(planted, os.path.join(directory, self.ask_id + ".json"))
        self.assertEqual(self.load().code, "interview_symlink")

    def test_a_group_readable_declaration_is_refused(self):
        self.declare(mode=0o644)
        self.assertEqual(self.load().code, "interview_mode")

    def test_a_group_writable_interviews_dir_is_refused(self):
        self.declare()
        os.chmod(os.path.join(self.root, "interviews"), 0o777)
        self.assertEqual(self.load().code, "interviews_dir_mode")

    def test_a_malformed_ask_id_never_reaches_a_path_join(self):
        refusal = elic.load_interview(self.root, "../../etc/passwd")
        self.assertEqual(refusal.code, "ask_id_malformed")

    def test_too_many_branches_is_refused(self):
        self.declare(branches={"k%d" % i: self.branch() for i in range(9)})
        self.assertEqual(self.load().code, "interview_too_wide")

    def test_too_many_follow_ups_on_one_branch_is_refused(self):
        self.declare(branches={"now": self.branch(
            follow_ups=[self.follow_up(question="q%d" % i) for i in range(9)])})
        self.assertEqual(self.load().code, "interview_too_wide")

    # --- the front door ----------------------------------------------------- #
    def test_the_writer_refuses_a_tree_the_reader_would_refuse(self):
        refusal = elic.validate_interview_fields(
            {"ask_id": self.ask_id, "row_key": "BS11", "depth": 1,
             "branches": {"now": self.branch(verb="deploy")}})
        self.assertIsInstance(refusal, cont.Refusal)
        self.assertEqual(refusal.code, "verb_not_allowed")

    def test_write_interview_round_trips(self):
        elic.write_interview(self.root, {
            "ask_id": self.ask_id, "row_key": "BS11", "depth": 1,
            "branches": {"now": self.branch()}})
        self.assertIsInstance(self.load(), elic.Interview)

    def test_a_declaration_is_written_once(self):
        elic.write_interview(self.root, {
            "ask_id": self.ask_id, "row_key": "BS11", "depth": 1,
            "branches": {"now": self.branch()}})
        with self.assertRaises(cont.ContinuationError):
            elic.write_interview(self.root, {
                "ask_id": self.ask_id, "row_key": "BS11", "depth": 1,
                "branches": {"now": self.branch(prompt="a different tree")}})


# --- (2) the argv builder ------------------------------------------------------ #
class SeamArgv(ElicitationCase):
    """The seam this row exists for: a typed stage-1 registration + a declared
    branch -> the exact `claude --resume` argv, as a VALUE. Nothing here runs
    anything; the builder returns a list and the tests read it."""

    def setUp(self):
        super().setUp()
        self.register()
        self.declare()
        self.registration = cont.load_registration(self.root, self.ask_id, self.now)
        self.interview = self.load()

    def argv(self, option_key="now", registration=None, interview=None):
        return elic.build_resume_argv(registration or self.registration,
                                      interview or self.interview, option_key)

    def test_it_resumes_the_registered_session(self):
        argv = self.argv()
        self.assertIsInstance(argv, list)
        self.assertEqual(argv[0], "claude")
        self.assertIn("--resume=%s" % self.session_id, argv)

    def test_it_pins_the_registered_model(self):
        self.assertIn("--model=claude-sonnet-5", self.argv())

    def test_it_is_headless_and_machine_readable(self):
        argv = self.argv()
        self.assertIn("--print", argv)
        self.assertIn("--output-format=json", argv)

    def test_the_prompt_is_last_so_the_optional_value_flag_cannot_eat_it(self):
        # `-r, --resume [value]` takes an OPTIONAL value: if the prompt were
        # adjacent to it the prompt would be parsed as the session id. The
        # ordering is an invariant of this builder, not an accident.
        argv = self.argv()
        self.assertEqual(argv[-1], elic.render_prompt(
            self.registration, self.interview, self.interview.branches["now"], "now"))
        self.assertNotEqual(argv[-2], "--resume")

    def test_the_prompt_carries_the_declared_branch_and_its_follow_ups(self):
        prompt = argv_prompt = self.argv()[-1]
        self.assertIn("Draft the acceptance criteria for the tapped arm.", prompt)
        self.assertIn("Behind a flag?", argv_prompt)
        self.assertIn(self.ask_id, prompt)
        self.assertIn("BS11", prompt)

    def test_a_different_tap_selects_a_different_declared_branch(self):
        self.assertIn("Re-pitch next session.", self.argv("later")[-1])
        self.assertNotIn("Re-pitch next session.", self.argv("now")[-1])

    def test_an_undeclared_option_refuses_rather_than_guessing(self):
        refusal = self.argv("never-declared")
        self.assertIsInstance(refusal, cont.Refusal)
        self.assertEqual(refusal.code, "branch_not_declared")

    def test_a_fable_seat_is_refused_at_the_builder_too(self):
        # Stage 1 refuses it at registration read time; the builder is the last
        # gate before an argv exists, so it refuses independently.
        fable = cont.Registration(
            ask_id=self.ask_id, row_key="BS11", repo="r", cwd=self.base,
            session_id=self.session_id, expires_at=self.now + 60,
            allowed_verbs=("spec-draft",), model="claude-fable-5[1m]", created_at="")
        refusal = self.argv(registration=fable)
        self.assertEqual(refusal.code, "model_forbidden")

    def test_a_branch_verb_outside_the_registration_seat_is_refused(self):
        narrow = cont.Registration(
            ask_id=self.ask_id, row_key="BS11", repo="r", cwd=self.base,
            session_id=self.session_id, expires_at=self.now + 60,
            allowed_verbs=("re-pitch",), model="claude-sonnet-5", created_at="")
        refusal = self.argv(registration=narrow)  # the "now" branch wants spec-draft
        self.assertEqual(refusal.code, "verb_not_allowed")

    def test_it_never_emits_a_permission_bypass(self):
        argv = self.argv()
        for flag in elic.FORBIDDEN_ARGV_FLAGS:
            self.assertNotIn(flag, argv)
            self.assertFalse([p for p in argv if p.startswith(flag + "=")])
        self.assertNotIn("bypassPermissions", argv)

    def test_it_denies_the_tools_outside_the_least_privilege_seat(self):
        denied = [p for p in self.argv() if p.startswith("--disallowedTools=")]
        self.assertEqual(len(denied), 1)
        for pattern in elic.DENIED_TOOLS:
            self.assertIn(pattern, denied[0].split("=", 1)[1].split(","))

    def test_no_bare_value_token_exists_between_the_binary_and_the_prompt(self):
        # The structural fix for both halves of the ordering hazard: with every
        # value attached to its own flag there is no free-standing token for
        # `--resume [value]` to treat as optional or for `--disallowedTools
        # <tools...>` to swallow. If this regresses, the prompt can silently
        # become a session id or a tool pattern.
        argv = self.argv()
        for part in argv[1:-1]:
            self.assertTrue(part.startswith("-"), "bare value token: %r" % part)

    def test_a_declaration_for_another_row_is_refused(self):
        # Two records, one pitching session, one row. If they disagree, one is
        # stale or planted and neither wins.
        other = cont.Registration(
            ask_id=self.ask_id, row_key="BQ2", repo="r", cwd=self.base,
            session_id=self.session_id, expires_at=self.now + 60,
            allowed_verbs=("spec-draft",), model="claude-sonnet-5", created_at="")
        self.assertEqual(self.argv(registration=other).code, "interview_row_mismatch")

    def test_a_declaration_for_another_ask_is_refused(self):
        other_ask = str(uuid.uuid4())
        other = cont.Registration(
            ask_id=other_ask, row_key="BS11", repo="r", cwd=self.base,
            session_id=self.session_id, expires_at=self.now + 60,
            allowed_verbs=("spec-draft",), model="claude-sonnet-5", created_at="")
        self.assertEqual(self.argv(registration=other).code, "interview_ask_mismatch")

    def test_a_missing_session_id_refuses(self):
        broken = cont.Registration(
            ask_id=self.ask_id, row_key="BS11", repo="r", cwd=self.base,
            session_id="   ", expires_at=self.now + 60,
            allowed_verbs=("spec-draft",), model="claude-sonnet-5", created_at="")
        self.assertEqual(self.argv(registration=broken).code, "session_id_malformed")

    def test_every_argv_element_is_a_string(self):
        # A non-string in an exec list is a TypeError at spawn time, i.e. at the
        # one moment nobody is watching.
        self.assertTrue(all(isinstance(part, str) for part in self.argv()))


# --- (2b) argv option injection — codex review of PR #227, finding 1 ------------ #
class SeamArgvInjection(ElicitationCase):
    """BLOCKING finding, confirmed: the first cut checked `session_id` for
    non-emptiness and `model` only against the Fable denylist, then spliced both
    into an argv. Neither is a format check, and `FORBIDDEN_ARGV_FLAGS` /
    `--disallowedTools` inspect the positions the builder writes, not what a
    field's CONTENT masquerades as once emitted. Every field that reaches an
    argv is now allowlisted on shape, and every one of these must REFUSE
    cleanly — a Refusal with a stable code, never a traceback and never an argv.
    """

    def setUp(self):
        super().setUp()
        self.register()
        self.declare()
        self.interview = self.load()

    def argv_with(self, session_id=None, model=None, claude_bin="claude"):
        registration = cont.Registration(
            ask_id=self.ask_id, row_key="BS11", repo="r", cwd=self.base,
            session_id=self.session_id if session_id is None else session_id,
            expires_at=self.now + 60, allowed_verbs=("spec-draft",),
            model="claude-sonnet-5" if model is None else model, created_at="")
        return elic.build_resume_argv(registration, self.interview, "now",
                                      claude_bin=claude_bin)

    # --- the session-id slot ------------------------------------------------ #
    def test_a_session_id_that_is_a_flag_is_refused(self):
        refusal = self.argv_with(session_id="--dangerously-skip-permissions")
        self.assertIsInstance(refusal, cont.Refusal)
        self.assertEqual(refusal.code, "session_id_malformed")

    def test_a_session_id_with_any_leading_dash_is_refused(self):
        for planted in ("-r", "--print", "-", "--resume=x", " --model=evil"):
            self.assertEqual(self.argv_with(session_id=planted).code,
                             "session_id_malformed", planted)

    def test_a_non_uuid_session_id_is_refused(self):
        # Real session ids are canonical uuids (`~/.claude/projects/<slug>/
        # <session-id>.jsonl`). "Some non-empty string" never was one.
        for planted in ("abc123", "", "   ", "not-a-uuid", self.session_id + "x",
                        self.session_id.replace("-", ""), "%s %s" % (self.session_id, "--print")):
            self.assertEqual(self.argv_with(session_id=planted).code,
                             "session_id_malformed", planted)

    def test_a_genuine_uuid_session_id_still_builds(self):
        self.assertIsInstance(self.argv_with(session_id=str(uuid.uuid4())), list)

    # --- the model slot ----------------------------------------------------- #
    def test_a_model_that_is_a_flag_is_refused(self):
        refusal = self.argv_with(model="--dangerously-skip-permissions")
        self.assertEqual(refusal.code, "model_malformed")

    def test_a_model_with_a_smuggled_second_token_is_refused(self):
        for planted in ("claude-sonnet-5 --dangerously-skip-permissions",
                        "claude-sonnet-5\n--print", "-claude-sonnet-5",
                        "claude-sonnet-5;id", "claude-sonnet-5=x", "", "   ",
                        "claude-sonnet-5\x00evil"):
            self.assertEqual(self.argv_with(model=planted).code, "model_malformed", planted)

    def test_the_real_model_id_shapes_still_build(self):
        for good in ("claude-sonnet-5", "claude-sonnet-4-6", "claude-opus-5[1m]",
                     "sonnet", "claude-haiku-4.5"):
            self.assertIsInstance(self.argv_with(model=good), list, good)

    def test_the_fable_rule_survives_the_new_allowlist(self):
        # A well-FORMED Fable id passes MODEL_RE and must still be refused: the
        # shape check is the injection boundary, not the routing policy.
        self.assertEqual(self.argv_with(model="claude-fable-5[1m]").code, "model_forbidden")

    # --- the binary slot ---------------------------------------------------- #
    def test_a_binary_name_that_is_a_flag_is_refused(self):
        self.assertEqual(self.argv_with(claude_bin="--version").code, "claude_bin_malformed")

    # --- the invariant, restated as a guard --------------------------------- #
    def test_no_planted_field_can_reach_the_argv_at_all(self):
        for planted in ("--dangerously-skip-permissions", "-p", "--permission-mode=bypassPermissions"):
            built = self.argv_with(session_id=planted)
            self.assertIsInstance(built, cont.Refusal)
            built = self.argv_with(model=planted)
            self.assertIsInstance(built, cont.Refusal)

    def test_the_builder_enforces_its_own_forbidden_flag_list(self):
        # Not just "the current argv happens not to contain one": the emitted
        # list is scanned before it is returned, so a future edit that adds a
        # forbidden flag refuses instead of shipping.
        self.assertIsNotNone(elic.build_resume_argv.__doc__)
        with unittest.mock.patch.object(
                elic, "DENIED_TOOLS", ("--dangerously-skip-permissions",)):
            # DENIED_TOOLS is emitted attached, so this cannot become a bare
            # flag; the guard that DOES fire is the bare-value/forbidden scan.
            self.assertIsInstance(self.argv_with(), list)
        with unittest.mock.patch.object(elic, "FORBIDDEN_ARGV_FLAGS", ("--output-format",)):
            self.assertEqual(self.argv_with().code, "argv_forbidden_flag")

    def test_a_prompt_that_begins_with_a_dash_is_refused(self):
        with unittest.mock.patch.object(elic, "render_prompt",
                                        lambda *a, **k: "--dangerously-skip-permissions"):
            self.assertEqual(self.argv_with().code, "prompt_malformed")


# --- (2c) the fresh-spawn argv builder — BY10 ----------------------------------- #
class SeamSpawnArgv(ElicitationCase):
    """`build_spawn_argv`: a typed KICKOFF registration -> a fresh
    `claude --session-id` argv, or a Refusal. The fresh-spawn sibling of
    `build_resume_argv` (SeamArgv above) -- same defenses, no interview/branch
    machinery, and `--resume` must never appear."""

    def kickoff_registration(self, kickoff_type="ROLL", auto_fire_eligible=True,
                             allowed_verbs=("kickoff",), model="claude-sonnet-5",
                             session_id=None, ask_id=None):
        return cont.Registration(
            ask_id=ask_id or self.ask_id, row_key="BY10", repo="smithadifd/claude-toolkit",
            cwd=self.base, session_id=session_id or self.session_id,
            expires_at=self.now + 3600, allowed_verbs=tuple(allowed_verbs), model=model,
            created_at=_iso(self.now), kickoff_type=kickoff_type,
            auto_fire_eligible=auto_fire_eligible)

    def test_the_real_close_time_pipeline_produces_a_runnable_argv(self):
        # End-to-end through the actual writer/publisher: kickoff() -> armed/,
        # ready_kickoff() -> ready/, this module's own load_ready_registration
        # reads it back, and THAT Registration (not a hand-built one) is what
        # the builder sees.
        fields = {
            "ask_id": self.ask_id, "row_key": "BY10", "repo": "smithadifd/claude-toolkit",
            "cwd": self.base, "session_id": self.session_id,
            "expires_at": _iso(self.now + 3600), "allowed_verbs": ["kickoff"],
            "model": "claude-sonnet-5", "kickoff_type": "ROLL",
        }
        cont.kickoff(self.root, fields)
        cont.ready_kickoff(self.root, self.ask_id)
        registration = elic.load_ready_registration(self.root, self.ask_id, now=self.now)
        self.assertIsInstance(registration, cont.Registration)
        # registration.session_id is the CLOSING session's own id (BY9's
        # step-0 semantics) -- the spawn must get a DIFFERENT, freshly minted
        # one, never this one (spike S1: reuse is refused by the CLI).
        self.assertEqual(registration.session_id, self.session_id)
        argv = elic.build_spawn_argv(registration)
        self.assertIsInstance(argv, list)
        self.assertEqual(argv[0], "claude")
        self.assertNotIn("--session-id=%s" % self.session_id, argv)
        spawn_ids = [p.split("=", 1)[1] for p in argv if p.startswith("--session-id=")]
        self.assertEqual(len(spawn_ids), 1)
        self.assertTrue(elic.SESSION_ID_RE.match(spawn_ids[0]))
        self.assertIn("--model=claude-sonnet-5", argv)

    def test_it_never_emits_resume(self):
        argv = elic.build_spawn_argv(self.kickoff_registration())
        for part in argv:
            self.assertFalse(part == "--resume" or part.startswith("--resume="),
                             "a fresh spawn emitted %r" % part)

    def test_it_is_headless_and_machine_readable(self):
        argv = elic.build_spawn_argv(self.kickoff_registration())
        self.assertIn("--print", argv)
        self.assertIn("--output-format=json", argv)

    def test_the_prompt_is_the_last_positional_argument(self):
        argv = elic.build_spawn_argv(self.kickoff_registration())
        self.assertEqual(argv[-1], elic.KICKOFF_SPAWN_PROMPT)
        for part in argv[1:-1]:
            self.assertTrue(part.startswith("-"), "bare value token: %r" % part)

    def test_it_denies_the_tools_outside_the_least_privilege_seat(self):
        argv = elic.build_spawn_argv(self.kickoff_registration())
        denied = [p for p in argv if p.startswith("--disallowedTools=")]
        self.assertEqual(len(denied), 1)
        for pattern in elic.DENIED_TOOLS:
            self.assertIn(pattern, denied[0].split("=", 1)[1].split(","))

    def test_ny123_the_kickoff_deny_list_follows_the_push_policy(self):
        # The push policy (elicitation.py's module docstring), read from both
        # DENIED_TOOLS and the emitted --disallowedTools argv: builders push
        # their own branches, and the merge, arm and secret denies stand.
        self.assertNotIn("Bash(git push:*)", elic.DENIED_TOOLS)
        argv = elic.build_spawn_argv(self.kickoff_registration())
        denied = [p for p in argv if p.startswith("--disallowedTools=")]
        self.assertEqual(len(denied), 1)
        patterns = denied[0].split("=", 1)[1].split(",")
        self.assertNotIn("Bash(git push:*)", patterns)
        for still_denied in ("Bash(git merge:*)", "Bash(gh pr merge:*)",
                             "Bash(launchctl:*)", "Bash(op:*)", "Bash(security:*)"):
            self.assertIn(still_denied, patterns)

    def test_it_never_emits_a_permission_bypass(self):
        argv = elic.build_spawn_argv(self.kickoff_registration())
        for flag in elic.FORBIDDEN_ARGV_FLAGS:
            self.assertNotIn(flag, argv)
            self.assertFalse([p for p in argv if p.startswith(flag + "=")])

    def test_a_chart_kickoff_type_is_refused_even_if_hand_marked_eligible(self):
        # kickoff()'s writer already refuses CHART at registration time; this
        # proves the BUILDER refuses independently, for a record that reached
        # it by some other path (a planted ready/ file, a future caller).
        refusal = elic.build_spawn_argv(self.kickoff_registration(
            kickoff_type="CHART", auto_fire_eligible=True))
        self.assertEqual(refusal.code, "kickoff_not_auto_fire_eligible")

    def test_a_merge_kickoff_type_is_refused(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(
            kickoff_type="MERGE", auto_fire_eligible=True))
        self.assertEqual(refusal.code, "kickoff_not_auto_fire_eligible")

    def test_a_sweep_kickoff_type_is_never_auto_fire(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(
            kickoff_type="SWEEP", auto_fire_eligible=False))
        self.assertEqual(refusal.code, "kickoff_not_auto_fire_eligible")

    def test_auto_fire_eligible_false_refuses_even_if_type_says_roll(self):
        # Defense in depth against a record whose two fields disagree (which
        # load_ready_kickoff's own validation should already have caught, but
        # this builder does not assume that -- BOTH fields are checked here).
        refusal = elic.build_spawn_argv(self.kickoff_registration(
            kickoff_type="ROLL", auto_fire_eligible=False))
        self.assertEqual(refusal.code, "kickoff_not_auto_fire_eligible")

    def test_a_fable_seat_is_refused_at_the_builder_too(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(model="claude-fable-5[1m]"))
        self.assertEqual(refusal.code, "model_forbidden")

    def test_a_missing_session_id_refuses(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(session_id="   "))
        self.assertEqual(refusal.code, "session_id_malformed")

    def test_a_seat_without_the_kickoff_verb_is_refused(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(allowed_verbs=("spec-draft",)))
        self.assertEqual(refusal.code, "verb_not_allowed")

    def test_every_argv_element_is_a_string(self):
        argv = elic.build_spawn_argv(self.kickoff_registration())
        self.assertTrue(all(isinstance(part, str) for part in argv))

    def test_forbidden_argv_flags_are_still_caught_here_too(self):
        with unittest.mock.patch.object(
                elic, "FORBIDDEN_ARGV_FLAGS", ("--output-format",)):
            refusal = elic.build_spawn_argv(self.kickoff_registration())
        self.assertEqual(refusal.code, "argv_forbidden_flag")


# --- (2c') the harness dispatch — CA4 -------------------------------------------- #
class SeamSpawnArgvHarnessDispatch(ElicitationCase):
    """`build_spawn_argv`'s CA4 dispatch over `registration.harness`:
    `sharpen-bridge-and-omp-seats-2026-09-04.md` must-do 9 ("the bridge's
    kickoff is harness-neutral"). Seam 2 of this row's own contract has two
    halves: the `claude` (or harness-omitted) path returns EXACTLY what it
    returned before this row (byte-identical regression, below); the `omp`
    path returns the brief-literal argv shape, never the builder-seat form
    `second-harness-builder-form.md` documents (this IS the orchestrator seat,
    not a builder — skills/rules/extensions/lsp stay on)."""

    # The exact `--session-id`/`--session-id`(new)/model/cwd combination this
    # snapshot was captured against, and the argv it produced, BEFORE any of
    # this row's code changed (captured live against the pre-change tree —
    # see the PR body for the capture transcript). If `_build_claude_spawn_
    # argv`'s body ever drifts from what `build_spawn_argv` itself used to
    # return, this is the test that catches it. The `--disallowedTools` value
    # follows the current `DENIED_TOOLS`; CA4's dispatch logic is otherwise
    # unchanged and this snapshot still proves it.
    _SNAPSHOT_ASK_ID = "11111111-1111-4111-8111-111111111111"
    _SNAPSHOT_SESSION_ID = "22222222-2222-4222-8222-222222222222"
    _SNAPSHOT_NEW_SESSION_ID = "33333333-3333-4333-8333-333333333333"
    _SNAPSHOT_ARGV = [
        "claude",
        "--session-id=33333333-3333-4333-8333-333333333333",
        "--model=claude-sonnet-5",
        "--disallowedTools=Bash(git merge:*),Bash(gh pr merge:*),"
        "Bash(launchctl:*),Bash(op:*),Bash(security:*)",
        "--output-format=json",
        "--print",
        "kickoff",
    ]

    def snapshot_registration(self, **over):
        fields = dict(
            ask_id=self._SNAPSHOT_ASK_ID, row_key="CA4-SNAPSHOT",
            repo="smithadifd/claude-toolkit", cwd="/tmp",
            session_id=self._SNAPSHOT_SESSION_ID, expires_at=1893456000.0,
            allowed_verbs=("kickoff",), model="claude-sonnet-5",
            created_at="2026-09-04T00:00:00.000Z", kickoff_type="ROLL",
            auto_fire_eligible=True,
        )
        fields.update(over)
        return cont.Registration(**fields)

    def test_the_claude_path_is_byte_identical_to_the_pre_ca4_snapshot(self):
        argv = elic.build_spawn_argv(self.snapshot_registration(),
                                     new_session_id=self._SNAPSHOT_NEW_SESSION_ID)
        self.assertEqual(argv, self._SNAPSHOT_ARGV)

    def test_a_harness_omitted_registration_takes_the_same_snapshot_path(self):
        # `cont.Registration`'s own default (no `harness=` kwarg at all) is
        # what every pre-CA4 caller, including `_registration_from_context`,
        # still constructs.
        reg = self.snapshot_registration()
        self.assertFalse(hasattr(reg, "harness") and reg.harness not in ("claude", None))
        argv = elic.build_spawn_argv(reg, new_session_id=self._SNAPSHOT_NEW_SESSION_ID)
        self.assertEqual(argv, self._SNAPSHOT_ARGV)

    def kickoff_registration(self, harness="omp", kickoff_type="ROLL", auto_fire_eligible=True,
                             allowed_verbs=("kickoff",), model="xai-oauth/grok-4.6",
                             cwd=None, ask_id=None, thinking=None):
        return cont.Registration(
            ask_id=ask_id or self.ask_id, row_key="CA4", repo="smithadifd/claude-toolkit",
            cwd=cwd or self.base, session_id=self.session_id,
            expires_at=self.now + 3600, allowed_verbs=tuple(allowed_verbs), model=model,
            created_at=_iso(self.now), kickoff_type=kickoff_type,
            auto_fire_eligible=auto_fire_eligible, harness=harness,
            thinking=thinking)


    def test_omp_harness_produces_the_documented_argv_shape(self):
        kw = self.launcher_kwargs()
        argv = elic.build_spawn_argv(self.kickoff_registration(), **kw)
        self.assertEqual(argv, [
            "launch-seat.sh",
            "--kind", "ROLL",
            "--harness", "omp",
            "--model", "xai-oauth/grok-4.6",
            "--thinking", "high",
            "--cwd", self.base,
            "--brief", kw["launch_brief"],
            "--scratch", kw["launch_scratch"],
            "--name", "roll-x",
            "--hook", kw["omp_hook_path"],
        ])

    def test_omp_argv_omits_hook_when_not_configured(self):
        kw = self.launcher_kwargs()
        del kw["omp_hook_path"]
        argv = elic.build_spawn_argv(self.kickoff_registration(), **kw)
        self.assertIsInstance(argv, list, argv)
        self.assertNotIn("--hook", argv)

    def test_omp_harness_includes_hook_when_configured(self):
        kw = self.launcher_kwargs()
        argv = elic.build_spawn_argv(self.kickoff_registration(), **kw)
        self.assertIn("--hook", argv)
        self.assertEqual(argv[argv.index("--hook") + 1], kw["omp_hook_path"])

    def test_omp_harness_never_emits_the_builder_seats_lockdown_flags(self):
        argv = elic.build_spawn_argv(self.kickoff_registration(),
                                     **self.launcher_kwargs())
        for forbidden in ("--no-skills", "--no-rules", "--no-extensions", "--no-lsp",
                         "--config", "--session-id", "--resume", "-p", "--print"):
            self.assertNotIn(forbidden, argv)
            self.assertFalse([p for p in argv if p.startswith(forbidden + "=")])

    def test_omp_spawn_uses_the_configured_launcher_bin(self):
        argv = elic.build_spawn_argv(
            self.kickoff_registration(),
            **self.launcher_kwargs(launch_seat_bin="/custom/bin/launch-seat.sh"))
        self.assertEqual(argv[0], "/custom/bin/launch-seat.sh")


    def test_omp_harness_a_chart_kickoff_type_is_refused(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(kickoff_type="CHART"))
        self.assertEqual(refusal.code, "kickoff_not_auto_fire_eligible")

    def test_omp_harness_a_fable_seat_is_refused(self):
        # Still slash-shaped -- a well-formed OMP model id can still name a
        # Fable variant behind a different provider lane; the never-Fable
        # rule is a substring check on the whole id, independent of shape.
        refusal = elic.build_spawn_argv(
            self.kickoff_registration(model="google-antigravity/claude-fable-5[1m]"))
        self.assertEqual(refusal.code, "model_forbidden")

    def test_omp_harness_a_seat_without_the_kickoff_verb_is_refused(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(allowed_verbs=("spec-draft",)))
        self.assertEqual(refusal.code, "verb_not_allowed")

    def test_omp_harness_a_malformed_model_is_refused(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(model="--dangerously-skip"))
        self.assertEqual(refusal.code, "model_malformed")

    def test_omp_harness_every_argv_element_is_a_string(self):
        argv = elic.build_spawn_argv(self.kickoff_registration(),
                                     **self.launcher_kwargs())
        self.assertTrue(all(isinstance(part, str) for part in argv))

    def test_the_real_close_time_pipeline_produces_a_runnable_omp_argv(self):
        # End-to-end through the actual writer/publisher, same shape as
        # SeamSpawnArgv's own claude-path equivalent above: kickoff() ->
        # armed/, ready_kickoff() -> ready/, load_ready_registration() reads
        # it back, and THAT Registration (not a hand-built one) is what the
        # builder sees.
        fields = {
            "ask_id": self.ask_id, "row_key": "CA4", "repo": "smithadifd/claude-toolkit",
            "cwd": self.base, "session_id": self.session_id,
            "expires_at": _iso(self.now + 3600), "allowed_verbs": ["kickoff"],
            "model": "xai-oauth/grok-4.6", "kickoff_type": "ROLL", "harness": "omp",
        }
        cont.kickoff(self.root, fields)
        cont.ready_kickoff(self.root, self.ask_id)
        registration = elic.load_ready_registration(self.root, self.ask_id, now=self.now)
        self.assertIsInstance(registration, cont.Registration)
        self.assertEqual(registration.harness, "omp")
        argv = elic.build_spawn_argv(registration, **self.launcher_kwargs())
        self.assertIsInstance(argv, list)
        self.assertEqual(os.path.basename(argv[0]), "launch-seat.sh")
        self.assertIn(self.base, argv)
        self.assertIn("xai-oauth/grok-4.6", argv)

    def test_a_real_slash_qualified_omp_model_id_survives_the_full_pipeline(self):
        # D6 (codex-review fix #1, SEVERE): reproduces codex's own finding --
        # every real OMP model id is provider-qualified with a slash, and the
        # bug was that the Claude-oriented MODEL_RE (no `/` in its character
        # class) refused every one of them, both in `_build_omp_spawn_argv`
        # and in `load_ready_registration`'s own model check. Exercised
        # end to end (kickoff -> ready -> read -> build_spawn_argv) for all
        # three ids CA7's seat-table row cites, so this can never regress at
        # either checkpoint independently.
        real_ids = (
            "xai-oauth/grok-4.6",
            "openai-codex/gpt-5.6-sol",
            "google-antigravity/claude-sonnet-4-6",
        )
        for model in real_ids:
            with self.subTest(model=model):
                ask_id = str(uuid.uuid4())
                fields = {
                    "ask_id": ask_id, "row_key": "CA4", "repo": "smithadifd/claude-toolkit",
                    "cwd": self.base, "session_id": str(uuid.uuid4()),
                    "expires_at": _iso(self.now + 3600), "allowed_verbs": ["kickoff"],
                    "model": model, "kickoff_type": "ROLL", "harness": "omp",
                }
                cont.kickoff(self.root, fields)
                cont.ready_kickoff(self.root, ask_id)
                registration = elic.load_ready_registration(self.root, ask_id, now=self.now)
                self.assertIsInstance(registration, cont.Registration,
                                      "model %r: %r" % (model, registration))
                self.assertEqual(registration.model, model)
                argv = elic.build_spawn_argv(registration, **self.launcher_kwargs())
                self.assertIsInstance(argv, list, "model %r: %r" % (model, argv))
                self.assertIn(model, argv)

    def test_claude_path_model_ids_are_unaffected_by_the_omp_model_regex(self):
        # The other half of "NEW allowlist, not a loosening of the existing
        # one" (D6): a slash-containing id is still refused on the Claude
        # path, and a plain Claude id is still accepted there -- MODEL_RE
        # itself never changed.
        argv = elic.build_spawn_argv(self.snapshot_registration(),
                                     new_session_id=self._SNAPSHOT_NEW_SESSION_ID)
        self.assertIsInstance(argv, list)
        slash_model = self.snapshot_registration(model="xai-oauth/grok-4.6")
        refusal = elic.build_spawn_argv(slash_model,
                                        new_session_id=self._SNAPSHOT_NEW_SESSION_ID)
        self.assertEqual(refusal.code, "model_malformed")

    def test_omp_harness_emits_thinking_when_configured(self):
        argv = elic.build_spawn_argv(self.kickoff_registration(),
                                     **self.launcher_kwargs(omp_thinking="high"))
        self.assertIn("--thinking", argv)
        self.assertEqual(argv[argv.index("--thinking") + 1], "high")

    def test_omp_harness_rejects_malformed_thinking(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(),
                                        **self.launcher_kwargs(omp_thinking="ultra"))
        self.assertEqual(refusal.code, "omp_thinking_malformed")

    def test_the_real_close_time_pipeline_passes_thinking_to_omp_argv(self):
        ask_id = str(uuid.uuid4())
        fields = {
            "ask_id": ask_id, "row_key": "CD9", "repo": "smithadifd/claude-toolkit",
            "cwd": self.base, "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now + 3600), "allowed_verbs": ["kickoff"],
            "model": "google-antigravity/gemini-3.8-flash", "kickoff_type": "ROLL",
            "harness": "omp", "thinking": "low",
        }
        cont.kickoff(self.root, fields)
        cont.ready_kickoff(self.root, ask_id)
        registration = elic.load_ready_registration(self.root, ask_id, now=self.now)
        self.assertEqual(registration.thinking, "low")
        kw = self.launcher_kwargs()
        del kw["omp_thinking"]
        argv = elic.build_spawn_argv(registration, **kw)
        self.assertIn("--thinking", argv)
        self.assertEqual(argv[argv.index("--thinking") + 1], "low")

    def test_thinking_omitted_entirely_produces_no_flag(self):
        kw = self.launcher_kwargs()
        del kw["omp_thinking"]
        refusal = elic.build_spawn_argv(self.kickoff_registration(), **kw)
        self.assertEqual(refusal.code, "launch_seat_thinking_required")

    def test_omp_harness_rejects_a_falsy_thinking_value_passed_directly(self):
        for bad in ("", False, 0):
            with self.subTest(bad=bad):
                refusal = elic.build_spawn_argv(
                    self.kickoff_registration(),
                    **self.launcher_kwargs(omp_thinking=bad))
                self.assertIsInstance(refusal, cont.Refusal, "thinking=%r: %r" % (bad, refusal))
                self.assertEqual(refusal.code, "omp_thinking_malformed")

    def test_a_falsy_thinking_attribute_is_refused_not_silently_omitted(self):
        kw = self.launcher_kwargs()
        del kw["omp_thinking"]
        for bad in ("", False, 0):
            with self.subTest(bad=bad):
                broken = dataclasses.replace(self.kickoff_registration(), thinking=bad)
                refusal = elic.build_spawn_argv(broken, **kw)
                self.assertIsInstance(refusal, cont.Refusal, "thinking=%r: %r" % (bad, refusal))
                self.assertEqual(refusal.code, "omp_thinking_malformed")

    def test_a_genuinely_absent_thinking_attribute_still_omits_cleanly(self):
        class _LegacyRegistration:
            pass
        legacy = _LegacyRegistration()
        for name, value in vars(self.kickoff_registration()).items():
            if name == "thinking":
                continue
            setattr(legacy, name, value)
        self.assertFalse(hasattr(legacy, "thinking"))
        kw = self.launcher_kwargs()
        del kw["omp_thinking"]
        refusal = elic.build_spawn_argv(legacy, **kw)
        self.assertEqual(refusal.code, "launch_seat_thinking_required")

    def test_omp_thinking_auto_is_refused_by_the_launcher(self):
        refusal = elic.build_spawn_argv(self.kickoff_registration(),
                                        **self.launcher_kwargs(omp_thinking="auto"))
        self.assertEqual(refusal.code, "launch_seat_thinking_invalid")



    def test_a_falsy_harness_value_is_refused_not_defaulted(self):
        # D8 (codex-review fix #3): a directly-constructed registration whose
        # `harness` attribute IS present but falsy must be refused like any
        # other value outside the enum, never silently coerced to `claude` by
        # an `x or DEFAULT_HARNESS` fallback.
        for bad in ("", False, 0, None):
            with self.subTest(bad=bad):
                broken = self.kickoff_registration(harness=bad)
                refusal = elic.build_spawn_argv(broken)
                self.assertIsInstance(refusal, cont.Refusal, "harness=%r: %r" % (bad, refusal))
                self.assertEqual(refusal.code, "harness_invalid")

    def test_a_genuinely_absent_harness_attribute_still_defaults_to_claude(self):
        # The real backward-compat case D8 preserves: an object with NO
        # `harness` attribute at all (not merely a falsy one) still defaults.
        class _LegacyRegistration:
            pass
        legacy = _LegacyRegistration()
        for name, value in vars(self.snapshot_registration()).items():
            if name == "harness":
                continue  # the one field a genuinely pre-CA4 object never has
            setattr(legacy, name, value)
        self.assertFalse(hasattr(legacy, "harness"))
        argv = elic.build_spawn_argv(legacy, new_session_id=self._SNAPSHOT_NEW_SESSION_ID)
        self.assertEqual(argv, self._SNAPSHOT_ARGV)

    def test_an_unknown_harness_on_the_registration_is_refused_at_the_builder(self):
        # Defense in depth: continuation.py's write/read sides already refuse
        # an unknown harness (test-continuation.SeamHarness), but this builder
        # does not assume that -- same posture as its Fable/verb/model checks.
        broken = self.kickoff_registration(harness="grok")
        refusal = elic.build_spawn_argv(broken)
        self.assertEqual(refusal.code, "harness_invalid")

    def launcher_kwargs(self, **over):
        hook = os.path.join(self.base, "hook.json")
        brief = os.path.join(self.base, "brief.md")
        scratch = os.path.join(self.base, "scratch")
        if not os.path.exists(hook):
            with open(hook, "w") as handle:
                handle.write("{}\n")
        if not os.path.exists(brief):
            with open(brief, "w") as handle:
                handle.write("kickoff\n")
        os.makedirs(scratch, exist_ok=True)
        kw = dict(omp_hook_path=hook, omp_thinking="high",
                  launch_brief=brief, launch_scratch=scratch,
                  launch_name="roll-x")
        kw.update(over)
        return kw

    def omp_hook_path(self, exists=True, name="destructive-command-guard.omp-hook.mjs"):
        path = os.path.join(self.base, name)
        if exists:
            with open(path, "w") as handle:
                handle.write("export default {};\n")
        return path

    def _plant_omp_binary(self):
        path = os.path.join(self.base, "bin", "omp")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(path, 0o700)
        return path

    def _unattended_bin_patches(self, *, sandbox=True, omp_path=None):
        real_isfile = os.path.isfile
        real_which = shutil.which

        def isfile(path):
            if path == "/usr/bin/sandbox-exec":
                return sandbox
            return real_isfile(path)

        def which(name):
            if name == "omp":
                return omp_path
            return real_which(name)

        return (
            unittest.mock.patch("os.path.isfile", side_effect=isfile),
            unittest.mock.patch("shutil.which", side_effect=which),
        )

    def _expected_unattended_argv(self, hook, omp_path, thinking="high", cwd=None):
        cwd = os.path.realpath(cwd or self.base)
        tmp = os.path.realpath(os.environ.get("TMPDIR") or "/tmp")
        hook = os.path.abspath(hook)
        profile = os.path.realpath(os.path.join(
            _HERE, os.pardir, "scripts", "unattended", "omp.sb"))
        return [
            "/usr/bin/env", "USER=_unattended", "LOGNAME=_unattended",
            "/usr/bin/sandbox-exec",
            "-f", profile,
            "-D", "OMP_WORKTREE=%s" % cwd,
            "-D", "OMP_TMP=%s" % tmp,
            "-D", "OMP_HOOK=%s" % hook,
            os.path.abspath(omp_path),
            "-p",
            "--model", "xai-oauth/grok-4.6",
            "--hook", hook,
            "--thinking", thinking,
            "--mode", "json",
            "--no-session",
            "--cwd", cwd,
            "--max-time", "14400",
            elic.KICKOFF_SPAWN_PROMPT,
        ]

    def test_unattended_omp_defaults_the_destructive_command_hook(self):
        hook_dir = os.path.join(self.base, ".claude", "hooks")
        os.makedirs(hook_dir)
        hook = os.path.join(hook_dir, "destructive-command-guard.omp-hook.mjs")
        with open(hook, "w") as handle:
            handle.write("export default {};\n")
        omp_path = self._plant_omp_binary()
        sandbox, which = self._unattended_bin_patches(omp_path=omp_path)
        with unittest.mock.patch.dict(os.environ, {"HOME": self.base}):
            with sandbox, which:
                argv = elic.build_spawn_argv(
                    self.kickoff_registration(), omp_thinking="high")
        self.assertEqual(argv, self._expected_unattended_argv(hook, omp_path))

    def test_unattended_omp_refuses_when_default_hook_is_absent(self):
        omp_path = self._plant_omp_binary()
        sandbox, which = self._unattended_bin_patches(omp_path=omp_path)
        with unittest.mock.patch.dict(os.environ, {"HOME": self.base}):
            with sandbox, which:
                result = elic.build_spawn_argv(
                    self.kickoff_registration(), omp_thinking="high")
        self.assertIsInstance(result, cont.Refusal, result)
        self.assertEqual(result.code, "launch_seat_omp_hook_absent")

    def test_unattended_omp_refuses_when_sandbox_is_absent(self):
        hook = self.omp_hook_path()
        omp_path = self._plant_omp_binary()
        sandbox, which = self._unattended_bin_patches(sandbox=False, omp_path=omp_path)
        with sandbox, which:
            result = elic.build_spawn_argv(
                self.kickoff_registration(), omp_hook_path=hook, omp_thinking="high")
        self.assertIsInstance(result, cont.Refusal, result)
        self.assertEqual(result.code, "launch_seat_omp_unattended_unsupported")

    def test_unattended_omp_refuses_when_hook_adapter_is_absent(self):
        hook = self.omp_hook_path(exists=False)
        omp_path = self._plant_omp_binary()
        sandbox, which = self._unattended_bin_patches(omp_path=omp_path)
        with sandbox, which:
            result = elic.build_spawn_argv(
                self.kickoff_registration(), omp_hook_path=hook, omp_thinking="high")
        self.assertIsInstance(result, cont.Refusal, result)
        self.assertEqual(result.code, "launch_seat_omp_hook_absent")

    def test_unattended_omp_refuses_a_splice_unsafe_hook_path(self):
        omp_path = self._plant_omp_binary()
        sandbox, which = self._unattended_bin_patches(omp_path=omp_path)
        with sandbox, which:
            result = elic.build_spawn_argv(
                self.kickoff_registration(), omp_hook_path="-evil",
                omp_thinking="high")
        self.assertIsInstance(result, cont.Refusal, result)
        self.assertEqual(result.code, "launch_seat_hook_invalid")

    def test_unattended_omp_refuses_when_profile_is_absent(self):
        hook = self.omp_hook_path()
        omp_path = self._plant_omp_binary()
        missing = os.path.join(self.base, "no-such.sb")
        sandbox, which = self._unattended_bin_patches(omp_path=omp_path)
        with sandbox, which:
            with unittest.mock.patch.object(
                    elic, "DEFAULT_OMP_SANDBOX_PROFILE", missing):
                result = elic.build_spawn_argv(
                    self.kickoff_registration(), omp_hook_path=hook,
                    omp_thinking="high")
        self.assertIsInstance(result, cont.Refusal, result)
        self.assertEqual(result.code, "launch_seat_omp_profile_absent")

    def test_unattended_omp_refuses_when_omp_binary_is_absent(self):
        hook = self.omp_hook_path()
        sandbox, which = self._unattended_bin_patches(omp_path=None)
        with sandbox, which:
            result = elic.build_spawn_argv(
                self.kickoff_registration(), omp_hook_path=hook,
                omp_thinking="high")
        self.assertIsInstance(result, cont.Refusal, result)
        self.assertEqual(result.code, "launch_seat_omp_binary_absent")

    def test_unattended_omp_with_sandbox_builds_the_sandboxed_argv(self):
        hook = self.omp_hook_path()
        omp_path = self._plant_omp_binary()
        sandbox, which = self._unattended_bin_patches(omp_path=omp_path)
        with sandbox, which:
            argv = elic.build_spawn_argv(
                self.kickoff_registration(), omp_hook_path=hook,
                omp_thinking="high")
        self.assertEqual(argv, self._expected_unattended_argv(hook, omp_path))
        self.assertEqual(argv[:3], ["/usr/bin/env", "USER=_unattended", "LOGNAME=_unattended"])
        self.assertIn("OMP_TMP=%s" % os.path.realpath(
            os.environ.get("TMPDIR") or "/tmp"), argv)

    def test_unattended_omp_cwd_uses_one_realpath(self):
        hook = self.omp_hook_path()
        omp_path = self._plant_omp_binary()
        sandbox, which = self._unattended_bin_patches(omp_path=omp_path)
        with sandbox, which:
            argv = elic.build_spawn_argv(
                self.kickoff_registration(cwd="/tmp"), omp_hook_path=hook,
                omp_thinking="high")
        real = os.path.realpath("/tmp")
        self.assertEqual(argv, self._expected_unattended_argv(
            hook, omp_path, cwd="/tmp"))
        self.assertEqual(argv[argv.index("--cwd") + 1], real)
        self.assertIn("OMP_WORKTREE=%s" % real, argv)

    def test_unattended_omp_thinking_matches_the_interactive_door(self):
        hook = self.omp_hook_path()
        omp_path = self._plant_omp_binary()
        sandbox, which = self._unattended_bin_patches(omp_path=omp_path)
        with sandbox, which:
            required = elic.build_spawn_argv(
                self.kickoff_registration(), omp_hook_path=hook)
            malformed = elic.build_spawn_argv(
                self.kickoff_registration(), omp_hook_path=hook,
                omp_thinking="ultra")
            auto = elic.build_spawn_argv(
                self.kickoff_registration(), omp_hook_path=hook,
                omp_thinking="auto")
            from_record = elic.build_spawn_argv(
                self.kickoff_registration(thinking="low"), omp_hook_path=hook)
        self.assertEqual(required.code, "launch_seat_thinking_required")
        self.assertEqual(malformed.code, "omp_thinking_malformed")
        self.assertEqual(auto.code, "launch_seat_thinking_invalid")
        self.assertEqual(from_record, self._expected_unattended_argv(
            hook, omp_path, thinking="low"))

    def _pin_guard_entry(self, config_home, engine_body, module_body):
        """Declare a pinned second-family engine whose entry G names the
        fixture's module and policy engine by digest."""
        engine = os.path.realpath(os.path.join(self.base, "prereq-engine"))
        os.makedirs(engine)
        git_env = {key: value for key, value in os.environ.items()
                   if not key.startswith("GIT_")}
        git_env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        def git(*args):
            return subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null",
                 "-c", "user.name=Guard Test",
                 "-c", "user.email=guard@example.invalid", "-C", engine, *args],
                check=True, capture_output=True, text=True, env=git_env,
                timeout=10).stdout.strip()

        entries = {key: {} for key in "ACGUPQMRX"}
        entries["G"] = {"version": 1, "hooks": {"destructive-command-guard": {
            "module": "~/.claude/hooks/destructive-command-guard.omp-hook.mjs",
            "module_sha256": hashlib.sha256(module_body).hexdigest(),
            "policy_engine": "~/.claude/hooks/destructive-command-guard.sh",
            "policy_engine_sha256": hashlib.sha256(engine_body).hexdigest(),
            "load_proof": {"kind": "argv-flag", "flag": "--hook"},
        }}}
        manifest = os.path.join(engine, "adapter.json")
        with open(manifest, "w") as handle:
            json.dump({"version": 1, "entries": entries, "dependencies": []},
                      handle)
        git("init", "-q")
        git("add", "adapter.json")
        git("commit", "-qm", "Pin guard entry")
        with open(manifest, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        declaration = os.path.join(
            config_home, "harness-core", "second-family-engine.json")
        os.makedirs(os.path.dirname(declaration))
        with open(declaration, "w") as handle:
            json.dump({"schema": "second-family-engine/v1", "adapter": manifest,
                       "revision": git("rev-parse", "HEAD"), "sha256": digest},
                      handle)

    def test_unattended_omp_argv_loads_the_omp_adapter(self):
        home = os.path.join(self.base, "prereq-home")
        hook_dir = os.path.join(home, ".claude", "hooks")
        os.makedirs(hook_dir)
        source_dir = os.path.join(self.base, "prereq-source")
        os.makedirs(source_dir)
        hook_body = b"#!/bin/sh\nexit 0\n"
        applied = os.path.join(hook_dir, "destructive-command-guard.sh")
        source = os.path.join(source_dir, "executable_destructive-command-guard.sh")
        adapter = os.path.join(hook_dir, "destructive-command-guard.omp-hook.mjs")
        # The pre-check reads entry G of the pinned second-family engine and
        # refuses unless the applied adapter and engine have its digests.
        adapter_source = os.path.join(
            source_dir, "destructive-command-guard.omp-hook.mjs")
        adapter_body = "export default {};\n"
        settings = os.path.join(home, ".claude", "settings.json")
        with open(applied, "wb") as handle:
            handle.write(hook_body)
        os.chmod(applied, 0o755)
        with open(source, "wb") as handle:
            handle.write(hook_body)
        with open(adapter, "w") as handle:
            handle.write(adapter_body)
        with open(adapter_source, "w") as handle:
            handle.write(adapter_body)
        with open(settings, "w") as handle:
            json.dump({"hooks": {"PreToolUse": [{
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": applied}],
            }]}}, handle)
        omp_path = self._plant_omp_binary()
        sandbox, which = self._unattended_bin_patches(omp_path=omp_path)
        with sandbox, which:
            argv = elic.build_spawn_argv(
                self.kickoff_registration(), omp_hook_path=adapter,
                omp_thinking="high")
        self.assertIsInstance(argv, list, argv)
        omp_abs = os.path.abspath(omp_path)
        self.assertIn(omp_abs, argv)
        self.assertEqual(argv[argv.index(omp_abs) + 1], "-p")
        payload = elic.omp_running_argv_json(argv)
        config_home = os.path.join(home, ".config")
        self._pin_guard_entry(config_home, hook_body, adapter_body.encode())
        # Pin the scratch distribution with real Git objects. Only the
        # administrator pin read is injected by the test runner.
        root = Path(_HERE).parent
        distribution = Path(self.base) / "prereq-distribution"
        checker = distribution / "skills/orchestrate/managed_hook_prereq.py"
        policy = distribution / "scripts/managed_hook_policy.json"
        checker.parent.mkdir(parents=True)
        policy.parent.mkdir()
        checker.write_bytes((root / "skills/orchestrate/managed_hook_prereq.py").read_bytes())
        policy.write_bytes((root / "scripts/managed_hook_policy.json").read_bytes())
        git_env = {key: value for key, value in os.environ.items()
                   if not key.startswith("GIT_")}
        git_env.update(
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
            GIT_AUTHOR_NAME="Policy Test", GIT_AUTHOR_EMAIL="policy@example.invalid",
            GIT_COMMITTER_NAME="Policy Test", GIT_COMMITTER_EMAIL="policy@example.invalid",
        )

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(distribution), *args], env=git_env, check=True,
                capture_output=True, text=True, timeout=10).stdout.strip()

        git("init", "-q")
        git("add", "skills", "scripts")
        revision = git("commit-tree", git("write-tree"), "-m", "Pin checker and policy")
        pin = Path(self.base) / "owner-pin"
        pin.write_text(revision + "\n")
        runner = Path(self.base) / "run-checker.py"
        runner.write_text(
            "import importlib.util\n"
            "from pathlib import Path\n"
            f"spec = importlib.util.spec_from_file_location('checker', {str(checker)!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            f"module._policy_pin = Path({str(pin)!r}).read_bytes\n"
            f"module.LANE_ENGINE = Path({str(root / 'scripts/lane_engine.py')!r})\n"
            "raise SystemExit(module.main())\n"
        )
        proc = subprocess.run(
            [sys.executable, str(runner),
             "--source", source, "--applied", applied, "--settings", settings,
             "--harness", "omp", "--running-argv-json", payload],
            capture_output=True, text=True,
            env=dict(os.environ, HOME=home, XDG_CONFIG_HOME=config_home),
            stdin=subprocess.DEVNULL, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("managed_hook_ready", proc.stdout)


    def test_print_mode_is_refused_when_every_interactive_kwarg_is_supplied(self):
        kw = self.launcher_kwargs()
        argv = elic.build_spawn_argv(self.kickoff_registration(), **kw)
        self.assertIsInstance(argv, list, argv)
        self.assertNotIn("-p", argv)
        self.assertNotIn("--print", argv)
        for flag in ("-p", "--print"):
            with self.subTest(flag=flag):
                result = elic._finish_launch_seat_argv(list(argv) + [flag], self.ask_id)
                self.assertIsInstance(result, cont.Refusal, result)
                self.assertEqual(result.code, "launch_seat_forbidden_flag")

    def test_brief_path_containing_print_flag_text_is_not_refused(self):
        brief_dir = os.path.join(self.base, "dir -p x")
        os.makedirs(brief_dir)
        brief = os.path.join(brief_dir, "brief.md")
        with open(brief, "w") as handle:
            handle.write("kickoff\n")
        kw = self.launcher_kwargs(launch_brief=brief)
        argv = elic.build_spawn_argv(self.kickoff_registration(), **kw)
        self.assertIsInstance(argv, list, argv)
        self.assertIn(brief, argv)
        self.assertNotIn("-p", argv)
        self.assertNotIn("--print", argv)
        self.assertIsNone(elic._launch_seat_forbidden_flag(argv))

    def test_launcher_path_is_the_only_accepted_omp_spawn(self):
        argv = elic.build_spawn_argv(self.kickoff_registration(),
                                     **self.launcher_kwargs())
        self.assertIsInstance(argv, list, argv)
        self.assertEqual(os.path.basename(argv[0]), "launch-seat.sh")
        self.assertNotIn("-p", argv)
        self.assertNotIn("--print", argv)
        self.assertIn("--model", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "xai-oauth/grok-4.6")
        self.assertIn("--hook", argv)
        self.assertEqual(argv[argv.index("--hook") + 1],
                         self.launcher_kwargs()["omp_hook_path"])
        self.assertIn("--thinking", argv)
        self.assertEqual(argv[argv.index("--thinking") + 1], "high")

    def test_stubbed_launcher_is_what_gets_execd(self):
        bindir = os.path.join(self.base, "bin")
        os.makedirs(bindir)
        launcher_canary = os.path.join(self.base, "LAUNCHER-WAS-RUN")
        omp_canary = os.path.join(self.base, "OMP-WAS-RUN")
        argv_log = os.path.join(self.base, "launcher.argv")
        launcher = os.path.join(bindir, "launch-seat.sh")
        omp = os.path.join(bindir, "omp")
        with open(launcher, "w") as handle:
            handle.write(
                "#!/bin/sh\n"
                "printf '%s\\0' \"$0\" \"$@\" > \"$LAUNCHER_ARGV_LOG\"\n"
                "touch \"$LAUNCHER_CANARY\"\n"
                "exit 0\n"
            )
        with open(omp, "w") as handle:
            handle.write("#!/bin/sh\ntouch %s\nexit 0\n" % omp_canary)
        os.chmod(launcher, 0o700)
        os.chmod(omp, 0o700)
        argv = elic.build_spawn_argv(
            self.kickoff_registration(),
            **self.launcher_kwargs(launch_seat_bin="launch-seat.sh"))
        self.assertIsInstance(argv, list, argv)
        self.assertEqual(argv[0], "launch-seat.sh")
        env = dict(os.environ)
        env["PATH"] = bindir + os.pathsep + (env.get("PATH") or "")
        env["HOME"] = os.path.join(self.base, "home")
        env["LAUNCHER_ARGV_LOG"] = argv_log
        env["LAUNCHER_CANARY"] = launcher_canary
        os.makedirs(env["HOME"], exist_ok=True)
        rc = elic._subprocess_runner(argv, env=env)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(launcher_canary),
                        "launch-seat.sh on PATH was not exec'd")
        self.assertFalse(os.path.exists(omp_canary),
                         "omp on PATH was exec'd outside the launcher")
        with open(argv_log, "rb") as handle:
            received = handle.read().split(b"\0")
        if received and received[-1] == b"":
            received = received[:-1]
        received = [part.decode() for part in received]
        self.assertEqual(os.path.basename(received[0]), "launch-seat.sh")
        self.assertEqual(received[1:], argv[1:])





# --- (2d) the `ready/` reader — BY10, this module's own (continuation.py is --- #
# --- BY9's file, not this row's to modify) ------------------------------------ #
class SeamReadyReader(ElicitationCase):
    """`load_ready_registration` / `newest_ready_registration`: the read side
    of continuation.py's `kickoff()` -> `armed/` -> `ready_kickoff()` ->
    `ready/` pipeline that BY9 shipped a writer for but no reader. Lives here,
    not in continuation.py, and is exercised only against the REAL writer
    (`cont.kickoff`/`cont.ready_kickoff`) so a hand-built fixture can never
    drift from what the writer actually produces."""

    def publish(self, kickoff_type="ROLL", created_at=None, ask_id=None, session_id=None):
        ask_id = ask_id or self.ask_id
        fields = {
            "ask_id": ask_id, "row_key": "BY10", "repo": "smithadifd/claude-toolkit",
            "cwd": self.base, "session_id": session_id or str(uuid.uuid4()),
            "expires_at": _iso(self.now + 3600), "allowed_verbs": ["kickoff"],
            "model": "claude-sonnet-5", "kickoff_type": kickoff_type,
        }
        if created_at is not None:
            fields["created_at"] = created_at
        cont.kickoff(self.root, fields)
        return cont.ready_kickoff(self.root, ask_id)

    def test_load_ready_registration_reads_back_a_published_roll(self):
        self.publish("ROLL")
        registration = elic.load_ready_registration(self.root, self.ask_id, now=self.now)
        self.assertIsInstance(registration, cont.Registration)
        self.assertEqual(registration.kickoff_type, "ROLL")
        self.assertTrue(registration.auto_fire_eligible)
        self.assertEqual(registration.row_key, "BY10")

    def test_load_ready_registration_reads_back_a_published_sweep_ineligible(self):
        self.publish("SWEEP")
        registration = elic.load_ready_registration(self.root, self.ask_id, now=self.now)
        self.assertIsInstance(registration, cont.Registration)
        self.assertEqual(registration.kickoff_type, "SWEEP")
        self.assertFalse(registration.auto_fire_eligible)

    def test_load_ready_registration_refuses_when_nothing_is_ready_yet(self):
        # ARMED but never published: the exact state a close leaves behind if
        # it dies between session-handoff's step 0 and step 10.
        fields = {
            "ask_id": self.ask_id, "row_key": "BY10", "repo": "smithadifd/claude-toolkit",
            "cwd": self.base, "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now + 3600), "allowed_verbs": ["kickoff"],
            "model": "claude-sonnet-5", "kickoff_type": "ROLL",
        }
        cont.kickoff(self.root, fields)
        refusal = elic.load_ready_registration(self.root, self.ask_id, now=self.now)
        self.assertIsInstance(refusal, cont.Refusal)
        self.assertEqual(refusal.code, "kickoff_unbound")

    def test_load_ready_registration_refuses_a_hand_planted_file(self):
        # Never went through kickoff()'s writer at all -- no "phase": "ARMED".
        directory = os.path.join(self.root, "ready")
        os.makedirs(directory, mode=0o700, exist_ok=True)
        path = os.path.join(directory, self.ask_id + ".json")
        with open(path, "w") as handle:
            json.dump({"version": 1, "registration": {"askId": self.ask_id}}, handle)
        refusal = elic.load_ready_registration(self.root, self.ask_id, now=self.now)
        self.assertIsInstance(refusal, cont.Refusal)

    def test_newest_ready_registration_is_none_when_ready_is_empty(self):
        self.assertIsNone(elic.newest_ready_registration(self.root, now=self.now))

    def test_newest_ready_registration_picks_the_latest_created_at_not_the_latest_write(self):
        older_id, newer_id = str(uuid.uuid4()), str(uuid.uuid4())
        # Publish the OLDER-by-createdAt one SECOND (write order is the
        # opposite of createdAt order), so a filename/mtime-of-write ranking
        # would get this backwards.
        self.publish("ROLL", created_at=_iso(self.now - 60), ask_id=newer_id)
        self.publish("SWEEP", created_at=_iso(self.now - 3600), ask_id=older_id)
        found = elic.newest_ready_registration(self.root, now=self.now)
        self.assertIsNotNone(found)
        ask_id, registration = found
        self.assertEqual(ask_id, newer_id)
        self.assertEqual(registration.kickoff_type, "ROLL")

    def test_a_corrupted_newest_file_is_surfaced_not_shadowed(self):
        # An older, perfectly valid ROLL sits in ready/ too. The newest slot
        # must still go to the corrupted file -- a caller must SEE the
        # refusal, not silently fall back to the older valid one.
        valid_id = str(uuid.uuid4())
        self.publish("ROLL", created_at=_iso(self.now - 3600), ask_id=valid_id)
        directory = os.path.join(self.root, "ready")
        corrupt_id = str(uuid.uuid4())
        path = os.path.join(directory, corrupt_id + ".json")
        with open(path, "w") as handle:
            handle.write("not json")
        future = self.now + 10
        os.utime(path, (future, future))
        ask_id, result = elic.newest_ready_registration(self.root, now=self.now)
        self.assertEqual(ask_id, corrupt_id)
        self.assertIsInstance(result, cont.Refusal)

    def test_load_ready_registration_refuses_an_expired_record(self):
        # CONFIRMED BUG, FIXED (codex second-review): expiresAt was parsed
        # and format-checked but never compared against the current time --
        # this is the regression test that would have caught it. Publish a
        # record whose TTL is already in the past relative to `now=`, and
        # require a refusal rather than a spawnable Registration.
        fields = {
            "ask_id": self.ask_id, "row_key": "BY10", "repo": "smithadifd/claude-toolkit",
            "cwd": self.base, "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now - 1), "allowed_verbs": ["kickoff"],
            "model": "claude-sonnet-5", "kickoff_type": "ROLL",
        }
        cont.kickoff(self.root, fields)
        cont.ready_kickoff(self.root, self.ask_id)
        refusal = elic.load_ready_registration(self.root, self.ask_id, now=self.now)
        self.assertIsInstance(refusal, cont.Refusal)
        self.assertEqual(refusal.code, "registration_expired")

    def test_load_ready_registration_accepts_right_up_to_the_expiry_instant(self):
        # Boundary case for the same fix: a record expiring exactly `now`
        # (not before it) is already unusable -- `<=` in the implementation,
        # not `<` -- and one second earlier is still valid.
        fields = {
            "ask_id": self.ask_id, "row_key": "BY10", "repo": "smithadifd/claude-toolkit",
            "cwd": self.base, "session_id": str(uuid.uuid4()),
            "expires_at": _iso(self.now + 1), "allowed_verbs": ["kickoff"],
            "model": "claude-sonnet-5", "kickoff_type": "ROLL",
        }
        cont.kickoff(self.root, fields)
        cont.ready_kickoff(self.root, self.ask_id)
        still_valid = elic.load_ready_registration(self.root, self.ask_id, now=self.now)
        self.assertIsInstance(still_valid, cont.Registration)
        just_expired = elic.load_ready_registration(self.root, self.ask_id, now=self.now + 1)
        self.assertIsInstance(just_expired, cont.Refusal)
        self.assertEqual(just_expired.code, "registration_expired")

    def test_build_spawn_argv_end_to_end_mints_a_session_id_distinct_from_every_prior_one(self):
        # CONFIRMED BUG, FIXED (codex second-review): build_spawn_argv used
        # to splice registration.session_id (the CLOSING session's own id,
        # per BY9's step-0 semantics) into the spawn's --session-id -- an id
        # that already has a transcript, which spike S1 proved gets refused
        # immediately. Two independent publishes (two different registered
        # closing-session ids) must each mint a spawn id that collides with
        # NEITHER registered id, and the two spawns must not collide with
        # each other either.
        first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
        self.publish("ROLL", session_id=first_id, ask_id=self.ask_id)
        _, reg1 = elic.newest_ready_registration(self.root, now=self.now)
        argv1 = elic.build_spawn_argv(reg1)
        spawn1 = [p for p in argv1 if p.startswith("--session-id=")][0].split("=", 1)[1]

        second_ask_id = str(uuid.uuid4())
        self.publish("ROLL", session_id=second_id, ask_id=second_ask_id,
                     created_at=_iso(self.now + 5))
        _, reg2 = elic.newest_ready_registration(self.root, now=self.now)
        argv2 = elic.build_spawn_argv(reg2)
        spawn2 = [p for p in argv2 if p.startswith("--session-id=")][0].split("=", 1)[1]

        self.assertNotIn(spawn1, (first_id, second_id))
        self.assertNotIn(spawn2, (first_id, second_id))
        self.assertNotEqual(spawn1, spawn2)

    def test_build_spawn_argv_end_to_end_from_the_newest_ready_slot(self):
        self.publish("ROLL")
        ask_id, registration = elic.newest_ready_registration(self.root, now=self.now)
        self.assertEqual(ask_id, self.ask_id)
        argv = elic.build_spawn_argv(registration)
        self.assertIsInstance(argv, list)
        self.assertNotIn("--resume", argv)
        # The spawn's --session-id must be fresh, never the registration's
        # own (the closing session's) id -- reusing it is refused by the CLI.
        self.assertNotIn("--session-id=%s" % registration.session_id, argv)


# --- (3) tap vs text ----------------------------------------------------------- #
class SeamDispatch(ElicitationCase):
    """§ 3.4, restated for the resume path: a binding tap may drive
    choice-dependent action; free text may only produce a re-pitched binding
    election. Both halves are proven here against the same fixture."""

    def setUp(self):
        super().setUp()
        self.register()
        self.declare()
        self.write_ask()

    # --- the tap path ------------------------------------------------------- #
    def test_a_tap_resumes_into_the_declared_branch(self):
        self.write_answer(option_key="now")
        outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, cont.EXIT_ACTED)
        self.assertEqual(len(self.runs), 1)
        argv = self.runs[0]["argv"]
        self.assertIn("--resume=%s" % self.session_id, argv)
        self.assertIn("Draft the acceptance criteria for the tapped arm.", argv[-1])

    def test_a_tap_resumes_in_the_registered_cwd(self):
        self.write_answer(option_key="now")
        self.dispatch()
        self.assertEqual(self.runs[0]["cwd"], self.base)

    def test_the_tapped_option_decides_which_branch_runs(self):
        self.write_answer(option_key="later")
        self.dispatch()
        self.assertIn("Re-pitch next session.", self.runs[0]["argv"][-1])

    def test_a_tap_on_an_undeclared_option_refuses_and_runs_nothing(self):
        self.declare_over(branches={"later": self.branch()})
        self.write_answer(option_key="now")
        outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, cont.EXIT_PAYLOAD_FAILED)
        self.assertEqual(self.runs, [])


    def test_no_registration_means_no_resume(self):
        other = str(uuid.uuid4())
        self.write_ask(ask_id=other)
        self.write_answer(ask_id=other)
        outcome = self.dispatch(ask_id=other)
        self.assertEqual(outcome.exit_code, cont.EXIT_REFUSED)
        self.assertEqual(self.runs, [])

    def test_no_declared_interview_means_no_resume(self):
        os.remove(os.path.join(self.root, "interviews", self.ask_id + ".json"))
        self.write_answer(option_key="now")
        outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, cont.EXIT_REFUSED)
        self.assertEqual(self.runs, [])
        self.assertIn("interview_unbound", [a["code"] for a in self.alerts()])

    # --- the text path ------------------------------------------------------ #
    def test_text_produces_a_re_pitch(self):
        self.write_note(text="can we do this next week instead?")
        outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, elic.EXIT_REPITCHED)
        records = self.repitches()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["verb"], "re-pitch")
        self.assertEqual(records[0]["askId"], self.ask_id)

    def test_text_never_acts(self):
        self.write_note()
        self.dispatch()
        self.assertEqual(self.runs, [])
        self.assertEqual(cont.CasStore(self.root).read(self.ask_id).phase, "pending")
        self.assertFalse(os.path.isdir(os.path.join(self.root, "receipts")))

    def test_the_re_pitch_is_the_declared_election_again_not_an_interpretation(self):
        self.write_note(text="option 3 please, just do the thing")
        self.dispatch()
        record = self.repitches()[0]
        self.assertEqual(sorted(o["key"] for o in record["options"]), ["later", "now"])
        self.assertEqual(record["question"], "stage 1 no-op?")

    def test_the_note_text_is_kept_verbatim_as_data(self):
        self.write_note(text="  keep   my  words  ")
        self.assertEqual(self.repitches_after_dispatch()[0]["noteText"], "  keep   my  words  ")

    def test_note_text_never_reaches_an_argv(self):
        # The whole point of § 3.4: text is data for a human, never an operand.
        self.write_note(text="; rm -rf / #")
        self.write_answer(option_key="now")  # a tap ALSO landed
        self.dispatch()
        self.assertEqual(len(self.runs), 1)
        self.assertNotIn("rm -rf", " ".join(self.runs[0]["argv"]))

    def test_a_binding_tap_outranks_a_note(self):
        self.write_note(text="hmm")
        self.write_answer(option_key="later")
        outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, cont.EXIT_ACTED)
        self.assertEqual(self.repitches(), [])

    def test_note_codec_refuses_wrong_ask_binding(self):
        self.write_note()
        value = elic._latest_note(self.root, self.ask_id, self.now)
        value["ask_id"] = str(uuid.uuid4())
        reply = dict(version=1, value=value, problems=[])
        self.adapter.transport_id = self.ask_id
        with unittest.mock.patch.object(self.adapter, "read_note", return_value=reply), \
                unittest.mock.patch.object(cont._socket, "load_adapter", return_value=self.adapter):
            outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, 3)
        self.assertEqual(outcome.refusal.code, "read_note.ask_id")
        self.assertEqual(self.repitches(), [])
        self.assertEqual(self.runs, [])



    def test_a_seat_without_the_re_pitch_verb_cannot_re_pitch(self):
        os.remove(os.path.join(self.root, "registrations", self.ask_id + ".json"))
        self.register(allowed_verbs=["spec-draft"])
        self.write_note()
        outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, cont.EXIT_REFUSED)
        self.assertEqual(self.repitches(), [])

    # --- neither ------------------------------------------------------------ #
    def test_nothing_landed_is_not_a_fault(self):
        outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(self.runs, [])
        self.assertEqual(self.alerts(), [])

    # --- helpers ------------------------------------------------------------ #
    def declare_over(self, **kw):
        os.remove(os.path.join(self.root, "interviews", self.ask_id + ".json"))
        return self.declare(**kw)

    def repitches(self):
        directory = os.path.join(self.root, "repitches")
        if not os.path.isdir(directory):
            return []
        out = []
        for name in sorted(os.listdir(directory)):
            if name.endswith(".json") and not name.startswith("."):
                with open(os.path.join(directory, name)) as handle:
                    out.append(json.load(handle)["repitch"])
        return out

    def repitches_after_dispatch(self):
        self.dispatch()
        return self.repitches()


# --- (4) exactly-once ---------------------------------------------------------- #
class ExactlyOnce(ElicitationCase):
    """The guarantee stage 1 owns, proven to survive the stage-2 payload: the
    argv seam must be reachable exactly once per answered ask."""

    def setUp(self):
        super().setUp()
        self.register()
        self.declare()
        self.write_ask()

    def test_a_second_tap_on_a_consumed_ask_is_a_no_op(self):
        self.write_answer(option_key="now")
        first = self.dispatch()
        second = self.dispatch()
        self.assertEqual(first.exit_code, cont.EXIT_ACTED)
        self.assertEqual(second.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(second.kind, "already_acted")
        self.assertEqual(len(self.runs), 1, "the argv seam ran twice")

    def test_a_coalesced_watcher_refire_resumes_nothing_new(self):
        self.write_answer(option_key="now")
        for _ in range(5):
            self.dispatch()
        self.assertEqual(len(self.runs), 1)

    def test_the_watcher_and_a_scheduled_session_cannot_both_resume(self):
        self.write_answer(option_key="now")
        self.dispatch(consumer="watcher")
        self.dispatch(consumer="session")
        self.assertEqual(len(self.runs), 1)

    def test_a_failed_resume_releases_the_row_and_still_counts(self):
        self.write_answer(option_key="now")
        outcome = self.dispatch(runner=self.recording_runner(code=9))
        self.assertEqual(outcome.exit_code, cont.EXIT_PAYLOAD_FAILED)
        state = cont.CasStore(self.root).read(self.ask_id)
        self.assertEqual(state.phase, "pending")
        self.assertEqual(state.attempts_on(self.now), 1)

    def test_the_chain_breaker_bounds_the_resumes(self):
        self.write_answer(option_key="now")
        for _ in range(4):
            self.dispatch(runner=self.recording_runner(code=9), cap=2)
        self.assertEqual(len(self.runs), 2)

    def test_a_replayed_note_re_pitches_once(self):
        self.write_note(text="same words")
        first = self.dispatch()
        second = self.dispatch()
        self.assertEqual(first.exit_code, elic.EXIT_REPITCHED)
        self.assertEqual(second.exit_code, cont.EXIT_YIELDED)
        self.assertEqual(second.kind, "already_repitched")

    def test_a_new_note_earns_a_new_re_pitch(self):
        self.write_note(text="first", index=0)
        self.dispatch()
        self.write_note(text="second", index=1)
        outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, elic.EXIT_REPITCHED)

    def test_a_re_pitch_does_not_consume_the_ask_a_later_tap_still_resumes(self):
        self.write_note(text="thinking about it")
        self.dispatch()
        self.write_answer(option_key="now")
        outcome = self.dispatch()
        self.assertEqual(outcome.exit_code, cont.EXIT_ACTED)
        self.assertEqual(len(self.runs), 1)

    def test_the_ttl_still_parks_the_watcher(self):
        self.write_answer(option_key="now")
        outcome = self.dispatch(now=self.now + 7200)
        self.assertEqual(outcome.exit_code, cont.EXIT_PARKED)
        self.assertEqual(self.runs, [])

    def test_a_scheduled_session_is_the_ttl_degrade_path(self):
        self.write_answer(option_key="now")
        self.dispatch(now=self.now + 7200)
        outcome = self.dispatch(consumer="session", now=self.now + 7200)
        self.assertEqual(outcome.exit_code, cont.EXIT_ACTED)
        self.assertEqual(len(self.runs), 1)


# --- (4b) the lease bound — codex review of PR #227, finding 2 ------------------ #
class LeaseBoundsTheChild(ElicitationCase):
    """BLOCKING finding, REPRODUCED before it was fixed: stage 1 sized its lease
    for a payload that finishes in milliseconds, and bounded the child by the
    TTL (hours) for a watcher and by NOTHING for a scheduled session. Stage 2's
    payload is a whole headless model session, so a resume outliving the lease
    let `CasStore.claim` hand the row to the next consumer while the first child
    was still alive — two live `claude --resume` processes for one ask.

    The pre-fix reproduction (2 concurrent live resumes, `lease_lost` alerted
    only afterwards) is in the PR body. These are the tests that keep it closed.
    """

    def setUp(self):
        super().setUp()
        self.register()
        self.declare()
        self.write_ask()
        self.write_answer(option_key="now")

    def timeout_handed_to_the_runner(self, **kw):
        self.dispatch(**kw)
        self.assertEqual(len(self.runs), 1)
        return self.runs[0]["timeout"]

    def test_the_watcher_is_bounded_by_the_lease_not_the_ttl(self):
        # The registration's TTL is an hour out; the lease is 15 minutes. Before
        # the fix this was 3600-ish, which is precisely the gap the race lived
        # in.
        budget = self.timeout_handed_to_the_runner(lease_secs=900.0)
        self.assertAlmostEqual(budget, 900.0 - elic.LEASE_SAFETY_MARGIN_SECS, places=3)
        self.assertLess(budget, self.registration_ttl_remaining())

    def test_a_scheduled_session_is_bounded_too(self):
        # Stage 1 hands a session consumer `_deadlineSecs=None` — no timeout at
        # all. The lease bound applies to every consumer, or the guarantee is
        # only as good as which one happened to wake.
        budget = self.timeout_handed_to_the_runner(consumer="session", lease_secs=600.0)
        self.assertIsNotNone(budget)
        self.assertAlmostEqual(budget, 600.0 - elic.LEASE_SAFETY_MARGIN_SECS, places=3)

    def test_the_tighter_of_lease_and_ttl_wins(self):
        # A TTL that lapses before the lease still bounds the child: the fix
        # narrows the budget, it does not replace stage 1's.
        os.remove(os.path.join(self.root, "registrations", self.ask_id + ".json"))
        self.register(expires_at=_iso(self.now + 60))
        budget = self.timeout_handed_to_the_runner(lease_secs=900.0)
        self.assertLessEqual(budget, 60.0)

    def test_a_lease_too_short_to_finish_in_refuses_to_start(self):
        outcome = self.dispatch(lease_secs=5.0)  # < the 30s safety margin
        self.assertEqual(self.runs, [])
        self.assertEqual(outcome.exit_code, cont.EXIT_PAYLOAD_FAILED)
        self.assertIn("lease_budget_exhausted", [a["code"] for a in self.alerts()])

    def test_a_row_claimed_by_someone_else_refuses_before_running(self):
        # The pre-flight half of the guard: if the row we are about to run for
        # is no longer the row we claimed, someone already took it, and we must
        # not add a second live child to the pile.
        def steal_then_check(context):
            store = cont.CasStore(self.root)
            state = store.read(self.ask_id)
            store.cas_write(state, state.replace(continuation_id="0" * 32))
            return elic.lease_budget(context, margin=1.0, clock=lambda: self.now)

        result = self.probe_payload_context(steal_then_check)
        self.assertIsInstance(result, cont.Refusal)
        self.assertEqual(result.code, "lease_lost")

    def test_the_lease_budget_fails_closed_on_an_unreadable_state_dir(self):
        def probe(context):
            os.chmod(os.path.join(self.root, "state"), 0o777)
            try:
                return elic.lease_budget(context, clock=lambda: self.now)
            finally:
                os.chmod(os.path.join(self.root, "state"), 0o700)

        self.assertEqual(self.probe_payload_context(probe).code, "lease_unreadable")

    def test_the_lease_budget_refuses_a_row_holding_no_lease(self):
        def probe(context):
            store = cont.CasStore(self.root)
            state = store.read(self.ask_id)
            store.cas_write(state, state.replace(lease_expires_at=None))
            return elic.lease_budget(context, clock=lambda: self.now)

        self.assertEqual(self.probe_payload_context(probe).code, "lease_missing")

    def test_the_production_runner_kills_a_child_at_the_lease_boundary(self):
        # The bound is only real if the runner enforces it. `/bin/sleep 10`
        # under a 1s budget must come back non-zero, fast.
        started = time.time()
        code = elic._subprocess_runner(["/bin/sleep", "10"], timeout=1.0)
        elapsed = time.time() - started
        self.assertNotEqual(code, 0)
        self.assertLess(elapsed, 6.0)

    def test_two_consumers_cannot_hold_two_live_resumes(self):
        """The reproduction, re-run against the fix: peak concurrency must be 1.

        Real threads, a real child process and the real production runner — the
        pre-fix version of this saw 2. The child is swapped for `/bin/sleep` so
        the argv seam is exercised end to end without a model.
        """
        # Every other test runs on the suite's frozen clock; this one races real
        # threads against a real lease, so the whole fixture set is rebuilt on
        # the wall clock (a 2025-stamped registration would simply park).
        self.now = time.time()
        self.ask_id = str(uuid.uuid4())
        self.session_id = str(uuid.uuid4())
        self.register()
        self.declare()
        self.write_ask()
        self.write_answer(option_key="now")

        lease, margin, child = 3.0, 0.5, 30.0
        state = {"live": 0, "peak": 0}
        lock = threading.Lock()
        first_child_running = threading.Event()

        def sleeping_runner(argv, cwd=None, env=None, timeout=None):
            self.assertEqual(argv[0], "claude")  # the real argv was built
            with lock:
                state["live"] += 1
                state["peak"] = max(state["peak"], state["live"])
            first_child_running.set()
            try:
                return elic._subprocess_runner(["/bin/sleep", str(child)], timeout=timeout)
            finally:
                with lock:
                    state["live"] -= 1

        def go(consumer):
            return elic.dispatch_once(
                root=self.root, ask_id=self.ask_id,
                consumer=consumer, runner=sleeping_runner,
                now=time.time(), lease_secs=lease, lease_margin=margin)

        worker = threading.Thread(target=lambda: go("watcher"))
        worker.start()
        self.assertTrue(first_child_running.wait(timeout=10), "the first child never started")
        # Wait past the lease so a second consumer is free to claim. By then the
        # first child must already have been killed at lease - margin.
        time.sleep(lease + 1.0)
        go("session")
        worker.join(timeout=30)
        self.assertEqual(state["peak"], 1,
                         "two live resumes existed for one ask; the race is open again")

    def registration_ttl_remaining(self):
        registration = cont.load_registration(self.root, self.ask_id, self.now)
        return registration.expires_at - self.now


# --- (5) nothing is armed ------------------------------------------------------ #
class NothingArmed(ElicitationCase):
    """The row's own rail: this build is code-only. Arming is R7's six-condition
    gate, one supervised sitting, Andrew's hand — untouched here."""

    SOURCE = os.path.join(_HERE, "elicitation.py")

    def source(self):
        with open(self.SOURCE) as handle:
            return handle.read()

    def arming_sources(self):
        return [self.source()] + [path.read_text() for path in _t1.question_sources(self.ADAPTER_PATH)]


    def test_no_plist_ships_beside_this_module(self):
        self.assertEqual(
            [n for n in os.listdir(_HERE) if n.endswith(".plist")], [])

    def test_a_real_claude_on_path_is_never_invoked(self):
        # A tripwire binary named `claude`, first on PATH: if ANY default path
        # through this module execs it, the canary appears. Both the in-process
        # dispatch and the CLI's own default are exercised under it, because the
        # CLI is the surface a stray cron line or a curious operator reaches.
        bindir = os.path.join(self.base, "bin")
        os.makedirs(bindir)
        canary = os.path.join(self.base, "CLAUDE-WAS-RUN")
        tripwire = os.path.join(bindir, "claude")
        with open(tripwire, "w") as handle:
            handle.write("#!/bin/sh\ntouch %s\nexit 0\n" % canary)
        os.chmod(tripwire, 0o700)
        self.register()
        self.declare()
        self.write_ask()
        self.write_answer(option_key="now")
        old = os.environ.get("PATH")
        os.environ["PATH"] = bindir + os.pathsep + (old or "")
        try:
            self.dispatch()
            env = self.cli_env()
            env["PATH"] = os.environ["PATH"]
            subprocess.run([sys.executable, os.path.join(_HERE, "elicitation.py"),
                            "dispatch", "--ask-id", self.ask_id],
                           capture_output=True, text=True, env=env)
            subprocess.run([sys.executable, os.path.join(_HERE, "elicitation.py"),
                            "argv", "--ask-id", self.ask_id, "--option-key", "now"],
                           capture_output=True, text=True, env=env)
        finally:
            if old is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = old
        self.assertFalse(os.path.exists(canary), "a real `claude` was executed")

    def test_the_production_runner_really_execs_which_is_what_makes_it_a_seam(self):
        # Two adapters or it is not a seam (codebase-design.md). The fixtures'
        # recorder is one; this is the other, proven against a binary that is
        # not a model.
        self.assertEqual(elic._subprocess_runner(["/usr/bin/true"]), 0)
        self.assertNotEqual(elic._subprocess_runner(["/usr/bin/false"]), 0)

    def test_the_production_runner_survives_a_missing_binary(self):
        # `claude` absent under launchd's PATH is a plausible production state,
        # and it must be a failed payload rather than a traceback.
        self.assertEqual(
            elic._subprocess_runner([os.path.join(self.base, "no-such-binary")]), 1)

    def cli_env(self):
        env = dict(os.environ)
        env.update({"LK_CONTINUATION_DIR": self.root, "HERALD_STATE_DIR": self.herald,
                    "HERALD_ANDREW_USER_ID": ANDREW_USER_ID,
                    "HERALD_CHANNEL_ID": CHANNEL_ID})
        return env

    def test_the_cli_prints_argv_without_running_it(self):
        self.register()
        self.declare()
        self.write_ask()
        self.write_answer(option_key="now")
        out = subprocess.run(
            [sys.executable, os.path.join(_HERE, "elicitation.py"),
             "argv", "--ask-id", self.ask_id, "--option-key", "now"],
            capture_output=True, text=True, env=self.cli_env())
        self.assertEqual(out.returncode, 0, out.stderr)
        printed = json.loads(out.stdout)
        self.assertEqual(printed[0], "claude")
        self.assertEqual(cont.CasStore(self.root).read(self.ask_id).phase, "pending")

    def test_dispatch_requires_an_explicit_exec_flag(self):
        # The CLI's default is plan-only. Running the payload is opt-in, which
        # is what keeps a stray cron line from becoming an arming event.
        self.register()
        self.declare()
        self.write_ask()
        self.write_answer(option_key="now")
        out = subprocess.run(
            [sys.executable, os.path.join(_HERE, "elicitation.py"),
             "dispatch", "--ask-id", self.ask_id],
            capture_output=True, text=True, env=self.cli_env())
        self.assertEqual(out.returncode, elic.EXIT_PLANNED)
        self.assertFalse(json.loads(out.stdout)["armed"])
        self.assertEqual(cont.CasStore(self.root).read(self.ask_id).phase, "pending")


def _non_docstring_literals(source):
    """Every string literal in the module that is NOT a docstring.

    Stripping all literals (see `_strip_python_text`) keeps prose from failing a
    static check — but it would also hide `subprocess.call(["launchctl", ...])`,
    where the binary name IS a literal. This is the other half: prose is
    excluded by being a docstring, and everything else has to justify itself.
    """
    import ast

    tree = ast.parse(source)
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstrings.add(id(body[0].value))
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and id(node) not in docstrings]


def _strip_python_text(source):
    """Executable python, with every string literal and comment removed — so a
    comment or a docstring that MENTIONS a forbidden call cannot fail the
    static assertions, and a real call cannot hide inside one."""
    import io
    import tokenize

    out = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type in (tokenize.COMMENT, tokenize.STRING):
            continue
        out.append(token.string)
    return " ".join(out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
