#!/usr/bin/env python3
"""launch-seat.sh: --work-kind resolution through the pool configuration, and
the context rails a natively-1M Claude model gets.

Most launches here are a --dry-run against a fake cmux and pgrep; nothing
starts a real seat, and the watch fixtures measure synthetic transcripts.
`SeatFixture.launch_watched` drives a real auto-arm whose genuine detached
watcher argv is observed through the system `ps`. `launch_omp_continuation`
drives real OMP continuation launch/refusal paths against test-local process
stubs so their printed re-arm commands can be exercised.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
from usage_engine_setup import declare_scratch_engine, install_pool_baseline  # noqa: E402
from test_lane_engine_identity import POOL_BASELINE_EXAMPLE  # noqa: E402

LAUNCH = Path(
    os.environ.get(
        "LAUNCH_SEAT_TEST_SCRIPT",
        ROOT / "scripts" / "launch-seat.sh",
    )
)
WAIT_REPLY = ROOT / "scripts" / "wait-reply.py"
MODEL_SELECTION = ROOT / "scripts" / "model-selection.sh"
MODEL_IDENTITY = ROOT / "scripts" / "model-identity.sh"
SANDBOX_ENVELOPE = ROOT / "scripts" / "lib" / "sandbox-envelope.sh"
POOL_FIXTURES = ROOT / "skills" / "_lib" / "tests" / "fixtures" / "pool_config_toolkit"
UUID = "11111111-2222-4333-8444-555555555555"
PRO = "google-antigravity/gemini-3.1-pro"
FLASH = "google-antigravity/gemini-3.8-flash"
WORK_KIND_MODEL = ROOT / "scripts" / "work_kind_model.py"
# The files outside scripts/ that the launcher reads, copied into each tree.
TREE_SKILL_FILES = (
    "skills/_lib/model-windows.tsv",
    "skills/launch-seat/burn_directive.py",
    "skills/launch-seat/launch_rows.py",
    "skills/launch-seat/SKILL.md",
    "scripts/lanes/spawn_ledger.py",
    # the engine socket the guard asks reads its declaration through this file
    "skills/_lib/overrides.py",
)
# What the launcher printed, before --work-kind existed, for each identity
# scenario below. A launch with no work kind must still print exactly this.
# regenerate_work_kind_identity_goldens.py writes it; the header names the
# source revision and the command.
IDENTITY_GOLDEN = (Path(__file__).resolve().parent / "fixtures" / "work_kind_identity"
                   / "launch-seat.json")
# Stands in for skills/_lib/pool_config.py so each error class the resolver can
# meet is reachable. The messages are deliberately swapped (the validation
# failure reads like an undeclared work kind, and the other way round), so a
# mapping keyed off message text instead of the error type gets both wrong.
STUB_POOL_CONFIG = '''
class PoolConfigError(ValueError):
    pass


class WorkKindUndeclaredError(PoolConfigError):
    pass


def load_pool_config(override_path=None, *, defaults_path=None, model_selection_guard=None):
    return object()


def resolve_eligible_models(config, work_kind):
    if work_kind == "undeclared_kind":
        raise WorkKindUndeclaredError("pool config: stub eligible list failed validation")
    if work_kind == "fails_validation":
        raise PoolConfigError(
            "pool config: work kind 'fails_validation' is not declared in work_kinds")
    if work_kind == "empty_list":
        return ()
    if work_kind == "invalid_list":
        return ("",)
    raise AssertionError(work_kind)
'''


def write_registry_baseline(config_home: Path, qualified: tuple[tuple[str, str], ...]) -> None:
    """Qualify standard jobs plus each supplied pair in a temporary baseline."""
    defaults = json.loads(POOL_BASELINE_EXAMPLE.read_text())
    standard = tuple(
        (model["id"], kind["id"])
        for model in defaults["models"] for kind in defaults["work_kinds"]
    )
    records: dict[str, dict] = {}
    for model_id, kind in (*standard, *qualified):
        record = records.get(model_id) or {
            "id": model_id,
            "family": model_id.split("/", 1)[0] if "/" in model_id else "anthropic",
            "provider": model_id.split("/", 1)[0] if "/" in model_id else "anthropic",
            "billing": "quota",
            "data_use": {"decision": None, "source": "unscreened", "as_of": "2026-10-23"},
            "jobs": {},
            "cards": [],
        }
        record["jobs"][kind] = {"status": "qualified", "as_of": "2026-10-23", "card": None}
        records[model_id] = record
    target = config_home / "claude-toolkit" / "model-registry-defaults.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"version": 1, "models": list(records.values())}),
                      encoding="utf-8")


class SeatFixture:
    def qualify(self, *pairs: tuple[str, str]) -> None:
        """Qualify each (model id, work kind) pair in this fixture's home."""
        write_registry_baseline(self.home / ".config", pairs)

    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "home"
        self.bin = root / "bin"
        self.cwd = root / "cwd"
        for path in (self.home, self.bin, self.cwd):
            path.mkdir()
        write_registry_baseline(self.home / ".config", ())
        (self.home / ".claude.json").write_text(json.dumps({"projects": {
            str(self.cwd.resolve()): {"hasTrustDialogAccepted": True}}}), encoding="utf-8")
        self.brief = root / "brief.md"
        self.brief.write_text("fixture brief\n", encoding="utf-8")
        # The pinned adapter the OMP paths read; no sessions folder is made.
        declare_scratch_engine(root / "engine", self.home / ".config")
        # Every configured pool load reads the example pool baseline.
        install_pool_baseline(self.home / ".config")
        self.cmux_log = root / "cmux.log"
        self.cmux_state = root / "cmux-input"
        self.cmux = self._executable(
            "cmux",
            '#!/bin/sh\nprintf "%s\\n" "$*" >>"$FAKE_CMUX_LOG"\n'
            'if [ "${1-}" = new-workspace ]; then echo workspace:42; fi\n'
            'if [ "${1-}" = read-screen ]; then\n'
            '  if [ -f "$FAKE_CMUX_STATE" ]; then\n'
            '    IFS= read -r input <"$FAKE_CMUX_STATE"\n'
            '    printf "❯ %s\\n" "$input"\n'
            '  else\n'
            '    printf "Working on the requested change\\n"\n'
            '  fi\n'
            'fi\n'
            'if [ "${1-}" = send ]; then printf "%s" "$5" >"$FAKE_CMUX_STATE"; fi\n'
            'if [ "${1-}" = send-key ]; then rm -f "$FAKE_CMUX_STATE"; fi\n',
        )
        self.pgrep = self._executable("pgrep", "#!/bin/sh\nexit 1\n")
        self.runs = 0

    def _executable(self, name: str, body: str) -> Path:
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = os.environ.copy()
        for key in ("CLAUDE_CONFIG_DIR", "CLAUDE_SESSION_ID", "CLAUDE_TRANSCRIPT_PATH",
                    "LAUNCH_SEAT_STOP_TOKENS", "LAUNCH_SEAT_DRAIN_TOKENS"):
            env.pop(key, None)
        env.update(
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            PATH=f"{self.bin}{os.pathsep}{env['PATH']}",
            FAKE_CMUX_LOG=str(self.cmux_log),
            FAKE_CMUX_STATE=str(self.cmux_state),
            LAUNCH_SEAT_SOT_REPOS="fixture-never-shared",
        )
        env.update(extra or {})
        return env

    def launch(self, *extra: str, harness: str = "claude", kind: str = "ROLL",
               script: Path = LAUNCH, no_watch: bool = True) -> subprocess.CompletedProcess[str]:
        self.runs += 1
        args = [
            "--kind", kind, "--harness", harness,
            "--cwd", str(self.cwd), "--brief", str(self.brief),
            "--scratch", str(self.root / f"scratch-{self.runs}"),
            "--name", f"work-kind-{self.runs}",
            "--cmux", str(self.cmux), "--pgrep", str(self.pgrep),
            "--ready-timeout", "0", "--no-census", "--dry-run",
        ]
        if no_watch:
            args.append("--no-watch")
        if harness == "omp":
            args += ["--thinking", "high"]
        return subprocess.run(
            [str(script), *args, *extra], cwd=self.cwd, env=self.env(),
            text=True, capture_output=True, timeout=30, check=False,
        )

    def pool_override(self, name: str, document: object) -> Path:
        path = self.root / name
        path.write_text(json.dumps(document) if not isinstance(document, str) else document,
                        encoding="utf-8")
        return path

    def watch(
        self,
        model: str,
        peak: int,
        kind: str | None = None,
        wrap: int | str | None = None,
        *,
        harness: str = "claude",
        script: Path = LAUNCH,
        env_extra: dict[str, str] | None = None,
        poll_twice: bool = False,
        workspace: str | None = "workspace:42",
        design: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        self.runs += 1
        target = self.root / f"watch-{self.runs}"
        target.mkdir()
        shutil.copy2(WAIT_REPLY, target / "wait-reply.py")
        if poll_twice:
            (target / "wait-reply.py").write_text(
                "#!/usr/bin/env python3\n"
                "from pathlib import Path\n"
                "import sys\n"
                "scratch = Path(sys.argv[1])\n"
                "counter = scratch / 'wait-count'\n"
                "count = int(counter.read_text() if counter.exists() else '0') + 1\n"
                "counter.write_text(str(count))\n"
                "if count >= 2:\n"
                "    (scratch / 'done.txt').write_text('DONE fixture complete\\n')\n"
                "    print('done.txt')\n"
                "    raise SystemExit(0)\n"
                "raise SystemExit(1)\n",
                encoding="utf-8",
            )
            (target / "wait-reply.py").chmod(0o755)
        else:
            (target / "done.txt").write_text("DONE fixture complete\n", encoding="utf-8")
        transcript = self.root / f"transcript-{self.runs}" / f"{UUID}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text(
            json.dumps({"type": "assistant", "message": {"role": "assistant", "usage": {
                "input_tokens": peak, "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0}}}) + "\n",
            encoding="utf-8",
        )
        if kind in {"ROLL", "continuation"}:
            os.utime(transcript, (1, 1))
        if harness == "omp":
            omp_session = (
                self.home / ".omp" / "agent" / "sessions" / "-fixture"
                / f"2026-09-29T00-00-00-000Z_{UUID}.jsonl"
            )
            omp_session.parent.mkdir(parents=True, exist_ok=True)
            omp_session.write_text(
                json.dumps({
                    "type": "session", "version": 3, "id": UUID,
                    "timestamp": "2026-09-29T00:00:00.000Z",
                    "cwd": str(self.cwd), "title": "REDACTED",
                }) + "\n" + json.dumps({
                    "type": "message", "id": "a1",
                    "timestamp": "2026-09-29T00:01:00.000Z",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "REDACTED"}],
                        "contextSnapshot": {
                            "promptTokens": peak,
                            "nonMessageTokens": 0,
                            "compactionEpoch": 0,
                        },
                    },
                }) + "\n",
                encoding="utf-8",
            )
            if kind in {"ROLL", "continuation"}:
                os.utime(omp_session, (1, 1))
        argv = [str(script), "watch", "--scratch", str(target), "--timeout-min", "1",
                "--poll-interval", "1", "--session-id", UUID, "--label", f"rails-{self.runs}",
                "--model", model, "--harness", harness, "--cmux", str(self.cmux)]
        if workspace is not None:
            argv += ["--workspace", workspace]
        if kind is not None:
            argv += ["--kind", kind]
        if wrap is not None:
            argv += ["--wrap-tokens", str(wrap)]
        if design:
            argv += ["--design"]
        env = {
            "CLAUDE_TRANSCRIPT_PATH": str(transcript),
        }
        env.update(env_extra or {})
        result = subprocess.run(
            argv,
            cwd=self.cwd,
            env=self.env(env),
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        return result, target

    def launch_watched(
        self,
        *,
        kind: str,
        model: str,
        peak: int = 250000,
        wrap: int | None = None,
        design: bool = False,
        transcript_delay: float | None = 0,
        transcript_wait_seconds: int = 3,
        birth_grace_seconds: int = 2,
        continues: str | None = None,
        extra: tuple[str, ...] = (),
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        """Drive `launch` through a REAL auto-arm (no --dry-run, no --no-watch):
        a two-stage fake pgrep reports the seat pid only once cmux's
        new-workspace call has already happened (so it is never mistaken for
        one of the caller's own prior pids), a fake `ps` (LAUNCH_SEAT_PS)
        answers every pid query with one line naming both the seat's own
        --session-id and a `launch-seat.sh watch` command line (satisfying
        watcher_process_matches for the watcher's real pid too), and a
        transcript planted at the seat's own ~/.claude/projects/<slug>/ lets
        the real detached watcher resolve its own context on its first
        measurement. The watcher this arms is a genuine background process
        running the SAME script under `watch`; its own argv, read back
        through the system `ps`, is the observable seam this proves against
        rather than a stub."""
        self.runs += 1
        run_id = self.runs
        # The launcher mints the seat's session id and puts it on the start
        # line; this cmux records it the way the seat would take it.
        session_file = self.root / f"session-arm-{run_id}.txt"
        cmux = self._executable(
            f"cmux-arm-{run_id}",
            '#!/bin/sh\n'
            'case "${1-}:$*" in\n'
            '  send:*" -- claude "*)\n'
            '    printf "%s\\n" "$*" | sed -n "s/.*--session-id \\([0-9a-f-]*\\).*/\\1/p" '
            '>"$FAKE_SESSION_FILE.tmp" && mv "$FAKE_SESSION_FILE.tmp" "$FAKE_SESSION_FILE" ;;\n'
            'esac\n'
            f'exec {shlex.quote(str(self.cmux))} "$@"\n',
        )
        pgrep = self._executable(
            f"pgrep-arm-{run_id}",
            '#!/bin/sh\n'
            'count_file="$FAKE_PGREP_COUNT_FILE"\n'
            'n=0\n'
            '[ -f "$count_file" ] && n=$(cat "$count_file")\n'
            'n=$((n + 1))\n'
            'echo "$n" >"$count_file"\n'
            '[ "$n" -lt 2 ] || echo "$FAKE_PGREP_PID"\n'
            'exit 0\n',
        )
        ps_stub = self._executable(
            f"ps-arm-{run_id}",
            '#!/bin/sh\n'
            'printf "%s\\n" "launch-seat.sh watch --session-id $(cat "$FAKE_SESSION_FILE")"\n',
        )
        slug = str(self.cwd.resolve()).replace("/", "-")
        projects_dir = self.home / ".claude" / "projects" / slug
        projects_dir.mkdir(parents=True, exist_ok=True)
        transcript_body = json.dumps(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "usage": {
                        "input_tokens": peak,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                    },
                },
            }
        ) + "\n"
        written: list[Path] = []

        def write_transcript() -> None:
            # The seat writes its transcript under the id it was started with.
            deadline = time.monotonic() + 20
            while not session_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not session_file.exists():
                return
            if transcript_delay:
                time.sleep(transcript_delay)
            session_id = session_file.read_text(encoding="utf-8").strip()
            path = projects_dir / f"{session_id}.jsonl"
            path.write_text(transcript_body, encoding="utf-8")
            written.append(path)

        transcript_writer = None
        if transcript_delay is not None:
            transcript_writer = threading.Thread(target=write_transcript)
            transcript_writer.start()
        scratch = self.root / f"arm-scratch-{run_id}"
        count_file = self.root / f"pgrep-arm-count-{run_id}.txt"
        brief = self.brief
        if continues is not None:
            # A continuation of a recorded `continues` seat, from its packet.
            brief = seed_continued_seat(scratch, self.cwd, f"prior-{run_id}", continues)
        args = [
            "--kind", kind, "--harness", "claude", "--model", model,
            "--cwd", str(self.cwd), "--brief", str(brief),
            "--scratch", str(scratch), "--name", f"arm-{run_id}",
            "--cmux", str(cmux), "--pgrep", str(pgrep),
            "--ready-timeout", "0", "--no-census",
        ]
        if wrap is not None:
            args += ["--wrap", str(wrap)]
        if design:
            args += ["--design"]
        args += list(extra)
        env = self.env({
            "FAKE_PGREP_COUNT_FILE": str(count_file),
            "FAKE_PGREP_PID": "919191",
            "FAKE_SESSION_FILE": str(session_file),
            "LAUNCH_SEAT_PS": str(ps_stub),
            "LAUNCH_SEAT_BIRTH_GRACE_SECONDS": str(birth_grace_seconds),
            "LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": str(transcript_wait_seconds),
        })
        try:
            result = subprocess.run(
                [str(LAUNCH), *args],
                cwd=self.cwd,
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )
        finally:
            if transcript_writer is not None:
                transcript_writer.join(timeout=25)
        if kind in {"ROLL", "continuation"} and result.returncode == 0:
            for transcript in written:
                os.utime(transcript, (1, 1))
        return result, scratch / f"watch-arm-{run_id}"

    def write_omp_session(self, path: Path, session_id: str, marker: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({
                "type": "session",
                "version": 3,
                "id": session_id,
                "timestamp": "2026-09-29T00:00:00.000Z",
                "cwd": str(self.cwd),
                "title": "REDACTED",
            })
            + "\n"
            + json.dumps({
                "type": "message",
                "id": "a1",
                "timestamp": "2026-09-29T00:01:00.000Z",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": marker}],
                    "contextSnapshot": {
                        "promptTokens": 1000,
                        "nonMessageTokens": 0,
                        "compactionEpoch": 0,
                    },
                },
            })
            + "\n",
            encoding="utf-8",
        )

    def launch_omp_continuation(
        self,
        *,
        plant_session: bool,
        detach_fails: bool = False,
        lint: str | None = None,
        fail_new_workspace: bool = False,
        preexisting_watch_target: Path | None = None,
        script: Path = LAUNCH,
        kind: str = "continuation",
        design: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
        """Launch a real OMP continuation (or, with `kind`, another OMP seat)
        against test-local process stubs."""
        self.runs += 1
        run_id = self.runs
        name = f"omp-rearm-{run_id}"
        session_id = f"{run_id:08d}-2222-4222-8222-222222222222"
        scratch = self.root / f"omp-rearm-scratch-{run_id}"
        watch_scratch = scratch / f"watch-{name}"
        brief_body = "## 0\nFixture continuation.\n\n## Open elections\nNone.\n"
        # A continuation's packet is the predecessor's own, in the launch
        # scratch; it is written once the scratch exists (below).
        brief = (scratch if kind == "continuation" else self.root) / f"handoff-{run_id}.txt"
        if kind != "continuation":
            brief.write_text(brief_body, encoding="utf-8")
        session_path = (
            self.home
            / ".omp"
            / "agent"
            / "sessions"
            / "-fixture"
            / f"2026-09-29T00-00-00-000Z_{session_id}.jsonl"
        )
        catalog = self.root / f"omp-models-{run_id}.json"
        catalog.write_text(
            json.dumps({
                "models": [{
                    "selector": "openai-codex/gpt-5.6-sol",
                    "contextWindow": 1000000,
                }]
            }),
            encoding="utf-8",
        )
        if preexisting_watch_target is not None:
            scratch.mkdir()
            watch_scratch.symlink_to(preexisting_watch_target, target_is_directory=True)
        if kind == "continuation":
            # The ROLL seat the packet names, recorded as its own launch
            # wrote it: a continuation is told that seat's card.
            scratch.mkdir(exist_ok=True)
            brief.write_text(brief_body, encoding="utf-8")
            (scratch / "seat-lifecycle.tsv").write_text(
                "\t".join([
                    "2026-11-02T00:00:00Z", "launch", str(run_id), "omp",
                    str(self.cwd), "workspace:7001", "-", "7001", "workspace",
                    "-", "-", "-", "-",
                ]) + "\n",
                encoding="utf-8",
            )
            (scratch / "launch-ledger.tsv").write_text(
                "\t".join([
                    "2026-11-02T00:00:00Z", "ROLL", "omp", "openai-codex/gpt-5.6-sol",
                    "high", str(self.cwd), str(self.root / "roll-brief.md"),
                    "workspace:7001", "7001", "launched", "-", "-",
                ]) + "\n",
                encoding="utf-8",
            )

        cmux = self._executable(
            f"cmux-omp-rearm-{run_id}",
            f"""#!{sys.executable}
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
with Path(os.environ["FAKE_CMUX_LOG"]).open("a", encoding="utf-8") as handle:
    handle.write("\\t".join(args) + "\\n")
if args[:1] == ["new-workspace"]:
    if os.environ.get("FAKE_CMUX_FAIL_NEW_WORKSPACE") == "1":
        sys.exit(1)
    print("workspace:42")
elif args[:1] == ["read-screen"]:
    print("Working on the requested change")
elif (
    args[:1] == ["send"]
    and os.environ.get("FAKE_OMP_PLANT_SESSION") == "1"
    and args[-1].startswith(os.environ["FAKE_OMP_POINTER_PREFIX"])
):
    path = Path(os.environ["FAKE_OMP_SESSION_PATH"])
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({{
                "type": "session",
                "version": 3,
                "id": os.environ["FAKE_OMP_SESSION_ID"],
                "timestamp": "2026-09-29T00:00:00.000Z",
                "cwd": os.environ["FAKE_OMP_CWD"],
                "title": "REDACTED",
            }})
            + "\\n"
            + json.dumps({{
                "type": "message",
                "id": "a1",
                "timestamp": "2026-09-29T00:01:00.000Z",
                "message": {{
                    "role": "assistant",
                    "content": [{{"type": "text", "text": args[-1]}}],
                    "contextSnapshot": {{
                        "promptTokens": 1000,
                        "nonMessageTokens": 0,
                        "compactionEpoch": 0,
                    }},
                }},
            }})
            + "\\n",
            encoding="utf-8",
        )
""",
        )
        pgrep = self._executable(
            f"pgrep-omp-rearm-{run_id}",
            "#!/bin/sh\nprintf '%s\\n' 919191\n",
        )
        ps_stub = self._executable(
            f"ps-omp-rearm-{run_id}",
            "#!/bin/sh\n"
            'printf "%s\\n" "omp --model openai-codex/gpt-5.6-sol --thinking high"\n',
        )
        detach = self._executable(
            f"detach-omp-rearm-{run_id}",
            "#!/bin/sh\nexit 1\n",
        )
        env = self.env({
            "FAKE_OMP_PLANT_SESSION": "1" if plant_session else "0",
            "FAKE_OMP_SESSION_PATH": str(session_path),
            "FAKE_OMP_SESSION_ID": session_id,
            "FAKE_OMP_CWD": str(self.cwd),
            "LAUNCH_SEAT_PS": str(ps_stub),
            "LAUNCH_SEAT_BIRTH_GRACE_SECONDS": "1",
            "LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": "1",
            "LAUNCH_SEAT_OMP_CATALOG": str(catalog),
            "FAKE_CMUX_FAIL_NEW_WORKSPACE": "1" if fail_new_workspace else "0",
            # The seat's first prompt: a continuation's inline packet pointer,
            # any other kind's read-the-brief pointer.
            "FAKE_OMP_POINTER_PREFIX": (
                "You are the continuation seat;" if kind == "continuation" else "Read "
            ),
        })
        if detach_fails:
            env["LAUNCH_SEAT_DETACH_WATCHER"] = str(detach)
        args = [
            str(script),
            "--kind",
            kind,
            "--harness",
            "omp",
            "--model",
            "openai-codex/gpt-5.6-sol",
            "--thinking",
            "high",
            "--cwd",
            str(self.cwd),
            "--brief",
            str(brief),
            "--scratch",
            str(scratch),
            "--name",
            name,
            "--cmux",
            str(cmux),
            "--pgrep",
            str(pgrep),
            "--ready-timeout",
            "0",
            "--no-census",
        ]
        if design:
            args.append("--design")
        first_args = [*args]
        if lint is not None:
            first_args += ["--lint", lint]
        result = subprocess.run(
            first_args,
            cwd=self.cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.omp_rearm_context = {
            "cmux": cmux,
            "catalog": catalog,
            "name": name,
            "ps": ps_stub,
            "session_id": session_id,
            "session_path": session_path,
            "args": args,
            "env": env,
        }
        return result, scratch, watch_scratch

    def retry_omp_continuation(self) -> subprocess.CompletedProcess[str]:
        context = self.omp_rearm_context
        env = dict(context["env"])
        env["FAKE_CMUX_FAIL_NEW_WORKSPACE"] = "0"
        return subprocess.run(
            context["args"],
            cwd=self.cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )


def seed_continued_seat(
    scratch: Path, cwd: Path, label: str, kind: str, harness: str = "claude",
    body: str = "continuation packet\n",
) -> Path:
    """Record `label`'s launch in the scratch as the launcher writes it (its
    lifecycle `launch` row and its `launched` ledger row) and return its
    packet, <scratch>/handoff-<label>.txt: the brief a continuation of it
    is launched with."""
    scratch.mkdir(exist_ok=True)
    with (scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as fh:
        fh.write("\t".join([
            "2026-11-02T00:00:00Z", "launch", label, harness, str(cwd),
            "workspace:7001", "-", "7001", "workspace", "-", "-", "-", "-",
        ]) + "\n")
    with (scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as fh:
        fh.write("\t".join([
            "2026-11-02T00:00:00Z", kind, harness, "model/test", "high", str(cwd),
            str(scratch / "prior-brief.md"), "workspace:7001", "7001", "launched",
            "-", "-",
        ]) + "\n")
    packet = scratch / f"handoff-{label}.txt"
    packet.write_text(body, encoding="utf-8")
    return packet


def isolated_launcher(root: Path, *, resolver_output: str | None = None,
                      pool_config_source: str | None = None) -> Path:
    """A copy of the launcher whose resolver (or the reader behind it) is a stub."""
    scripts = root / "isolated" / "scripts"
    scripts.mkdir(parents=True)
    for source in (LAUNCH, WAIT_REPLY, MODEL_SELECTION, MODEL_IDENTITY, WORK_KIND_MODEL):
        shutil.copy2(source, scripts / source.name)
    shutil.copy2(ROOT / "scripts" / "cmux-calls.sh", scripts / "cmux-calls.sh")
    # K8: a model id that is not Claude's reaches the guard's engine facade and its loads.
    for name in ("lane_engine_identity.py", "lane_engine.py"):
        shutil.copy2(ROOT / "scripts" / name, scripts / name)
    (scripts / "lib").mkdir()
    shutil.copy2(SANDBOX_ENVELOPE, scripts / "lib" / SANDBOX_ENVELOPE.name)
    for relative in TREE_SKILL_FILES:
        (root / "isolated" / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, root / "isolated" / relative)
    if resolver_output is not None:
        (scripts / WORK_KIND_MODEL.name).write_text(
            f"import sys\nsys.stdout.write({resolver_output!r})\n", encoding="utf-8")
    if pool_config_source is not None:
        lib = root / "isolated" / "skills" / "_lib"
        lib.mkdir(parents=True, exist_ok=True)
        (lib / "pool_config.py").write_text(pool_config_source, encoding="utf-8")
    return scripts / LAUNCH.name


def model_line(result: subprocess.CompletedProcess[str]) -> str:
    lines = [line for line in result.stdout.splitlines() if line.startswith("MODEL ")]
    return lines[0] if len(lines) == 1 else f"<{len(lines)} MODEL lines in {result.stdout!r}>"


def markers(target: Path) -> list[str]:
    return sorted(name for name in ("WRAP", "STOP") if (target / name).is_file())


WATCHER_PID_RE = re.compile(r"watcher_pid=(\d+)")


def armed_watcher_pid(result: subprocess.CompletedProcess[str]) -> str:
    match = WATCHER_PID_RE.search(result.stdout)
    assert match is not None, f"no watcher_pid= in launch stdout: {result.stdout!r}"
    return match.group(1)


def watcher_argv(pid: str) -> str:
    """The real detached watcher process's own command line, read back
    through the system `ps` — never LAUNCH_SEAT_PS, which only stands in
    for the launcher's OWN internal identity checks."""
    probe = subprocess.run(["ps", "-p", pid, "-o", "command="],
                           text=True, capture_output=True, timeout=10, check=False)
    return probe.stdout.strip()


def watcher_is_alive(pid: str) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    return True


def end_watcher(target: Path, pid: str) -> None:
    """Finish a real auto-armed watcher and reap that exact process."""
    done = target / "done.txt"
    if target.is_dir():
        done.write_text("DONE fixture complete\n", encoding="utf-8")

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not watcher_is_alive(pid):
            return
        time.sleep(0.05)

    argv = watcher_argv(pid)
    if "launch-seat.sh watch " not in argv:
        raise AssertionError(
            f"watcher pid {pid} did not exit, but its command line changed: {argv!r}"
        )
    os.kill(int(pid), signal.SIGTERM)
    terminate_deadline = time.monotonic() + 2
    while time.monotonic() < terminate_deadline:
        if not watcher_is_alive(pid):
            return
        time.sleep(0.05)
    raise AssertionError(f"watcher pid {pid} survived SIGTERM: {watcher_argv(pid)!r}")


class OmpContinuationRearmTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="launch-seat-omp-rearm-")
        self.addCleanup(temp.cleanup)
        self.seat = SeatFixture(Path(temp.name))

    def assertRegularWaitHelper(self, watch_scratch: Path) -> None:
        helper = watch_scratch / "wait-reply.py"
        self.assertTrue(
            helper.is_file(),
            "an unarmed OMP continuation must leave wait-reply.py in its watcher scratch",
        )
        self.assertFalse(
            helper.is_symlink(),
            "the watcher helper must be a regular non-symlink copy",
        )
        self.assertEqual(
            helper.read_bytes(),
            WAIT_REPLY.read_bytes(),
            "the watcher helper must be byte-identical to scripts/wait-reply.py",
        )

    def test_omp_continuation_rearm_copies_wait_helper_when_session_is_missing(
        self,
    ) -> None:
        result, _, watch_scratch = self.seat.launch_omp_continuation(
            plant_session=False
        )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("launch_seat_watch_unarmed", result.stderr)
        self.assertIn("WATCH-UNARMED live pid=919191 workspace=workspace:42", result.stderr)
        self.assertRegularWaitHelper(watch_scratch)

    def test_omp_continuation_rearm_copies_wait_helper_for_runnable_watch(
        self,
    ) -> None:
        result, scratch, watch_scratch = self.seat.launch_omp_continuation(
            plant_session=False
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        context = self.seat.omp_rearm_context
        self.seat.write_omp_session(
            context["session_path"],
            context["session_id"],
            "re-arm fixture",
        )
        (watch_scratch / "done.txt").write_text(
            "DONE fixture complete\n", encoding="utf-8"
        )

        rearmed = subprocess.run(
            [
                str(LAUNCH),
                "watch",
                "--harness",
                "omp",
                "--model",
                "openai-codex/gpt-5.6-sol",
                "--label",
                context["name"],
                "--kind",
                "continuation",
                "--scratch",
                str(watch_scratch),
                "--lifecycle-scratch",
                str(scratch),
                "--cwd",
                str(self.seat.cwd),
                "--session-id",
                context["session_id"],
                "--cmux",
                str(context["cmux"]),
                "--workspace",
                "workspace:42",
                "--poll-interval",
                "1",
                "--timeout-min",
                "1",
            ],
            cwd=self.seat.cwd,
            env=self.seat.env({
                "LAUNCH_SEAT_PS": str(context["ps"]),
                "LAUNCH_SEAT_OMP_CATALOG": str(context["catalog"]),
                "LAUNCH_SEAT_BIRTH_GRACE_SECONDS": "1",
                "LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": "1",
            }),
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )

        self.assertNotIn(
            "launch_seat_wait_helper_missing",
            rearmed.stderr,
            "the printed OMP re-arm command's watcher scratch must be immediately runnable",
        )
        self.assertEqual(rearmed.returncode, 0, rearmed.stderr)
        self.assertIn("done.txt: DONE fixture complete", rearmed.stdout)

    def test_omp_continuation_rearm_copies_wait_helper_when_detach_fails(
        self,
    ) -> None:
        result, _, watch_scratch = self.seat.launch_omp_continuation(
            plant_session=True,
            detach_fails=True,
        )

        self.assertEqual(result.returncode, 2, result.stderr)
        rearm_lines = [
            shlex.split(line.removeprefix("RE-ARM: "))
            for line in result.stderr.splitlines()
            if line.startswith("RE-ARM: ")
        ]
        self.assertEqual(
            len(rearm_lines),
            1,
            f"a known OMP session whose watcher cannot detach must print one RE-ARM line: "
            f"{result.stderr!r}",
        )
        rearm = rearm_lines[0]
        self.assertEqual(Path(rearm[rearm.index("--scratch") + 1]), watch_scratch)
        # The packet names a recorded ROLL seat: the re-armed watcher runs as
        # the kind the continuation continues, as its first watcher would.
        self.assertEqual(rearm[rearm.index("--kind") + 1], "ROLL")
        self.assertRegularWaitHelper(watch_scratch)

    def rearm_argv_when_detach_fails(self, *, design: bool) -> list[str]:
        """The one printed RE-ARM argv of a live OMP ROLL seat whose watcher
        could not detach."""
        result, _, _ = self.seat.launch_omp_continuation(
            plant_session=True,
            detach_fails=True,
            kind="ROLL",
            design=design,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        rearm_lines = [
            shlex.split(line.removeprefix("RE-ARM: "))
            for line in result.stderr.splitlines()
            if line.startswith("RE-ARM: ")
        ]
        self.assertEqual(
            len(rearm_lines),
            1,
            f"a known OMP session whose watcher cannot detach must print one RE-ARM line: "
            f"{result.stderr!r}",
        )
        return rearm_lines[0]

    def test_design_rearm_line_keeps_design_when_detach_fails(self) -> None:
        rearm = self.rearm_argv_when_detach_fails(design=True)
        self.assertIn(
            "--design",
            rearm,
            "a design seat's printed re-arm command must re-arm a design watcher, "
            "which never writes WRAP or STOP",
        )
        self.assertEqual(rearm[rearm.index("--kind") + 1], "ROLL")

    def test_rearm_line_omits_design_for_ordinary_seat_when_detach_fails(self) -> None:
        rearm = self.rearm_argv_when_detach_fails(design=False)
        self.assertNotIn(
            "--design",
            rearm,
            "an ordinary seat's printed re-arm command must not turn its watcher into a "
            "design watcher",
        )
        self.assertEqual(rearm[rearm.index("--kind") + 1], "ROLL")

    def test_omp_continuation_refusal_then_retry_after_lint_failure(self) -> None:
        result, _, watch_scratch = self.seat.launch_omp_continuation(
            plant_session=False,
            lint="false",
        )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("launch_seat_lint_failed", result.stderr)
        self.assertFalse(
            watch_scratch.exists(),
            "a lint refusal must not lay out the watcher scratch",
        )

        retried = self.seat.retry_omp_continuation()
        self.assertIn(
            "WATCH-UNARMED live pid=919191 workspace=workspace:42",
            retried.stderr,
            "a corrected retry must pass the watcher-scratch preflight",
        )
        self.assertRegularWaitHelper(watch_scratch)

    def test_omp_continuation_refusal_then_retry_after_new_workspace_failure(
        self,
    ) -> None:
        result, _, watch_scratch = self.seat.launch_omp_continuation(
            plant_session=False,
            fail_new_workspace=True,
        )

        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("launch_seat_new_workspace_failed", result.stderr)
        self.assertFalse(
            watch_scratch.exists(),
            "a workspace-creation refusal must not lay out the watcher scratch",
        )

        retried = self.seat.retry_omp_continuation()
        self.assertIn(
            "WATCH-UNARMED live pid=919191 workspace=workspace:42",
            retried.stderr,
            "a corrected retry must pass the watcher-scratch preflight",
        )
        self.assertRegularWaitHelper(watch_scratch)

    def test_omp_continuation_rearm_copies_wait_helper_refuses_symlinked_watch_scratch(
        self,
    ) -> None:
        symlink_target = self.seat.root / "watch-symlink-target"
        symlink_target.mkdir()
        result, _, watch_scratch = self.seat.launch_omp_continuation(
            plant_session=False,
            preexisting_watch_target=symlink_target,
        )

        self.assertFalse(
            (symlink_target / "wait-reply.py").exists(),
            "a symlinked watcher scratch must refuse before writing the helper through it",
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr, "launch_seat_watch_unarmed\n")
        self.assertTrue(watch_scratch.is_symlink())
        self.assertFalse(
            self.seat.cmux_log.exists(),
            "a symlinked watcher scratch must refuse before creating a workspace",
        )


class WorkKindResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="launch-seat-work-kind-")
        self.addCleanup(temp.cleanup)
        self.seat = SeatFixture(Path(temp.name))

    def assertLaunched(self, result, condition: str) -> None:
        self.assertEqual(result.returncode, 0,
                         f"{condition}: expected the launch to proceed (exit 0), got "
                         f"{result.returncode}; stdout={result.stdout!r} stderr={result.stderr!r}")

    def assertStartTokens(
        self, result, expected: list[str], condition: str
    ) -> None:
        start_lines = [
            line for line in result.stdout.splitlines() if line.startswith("claude ")
        ]
        self.assertEqual(
            len(start_lines),
            1,
            f"{condition}: expected exactly one Claude start line; "
            f"stdout={result.stdout!r}",
        )
        self.assertEqual(shlex.split(start_lines[0]), expected, condition)

    def assertRefused(self, result, token: str, condition: str) -> None:
        self.assertEqual(result.returncode, 2,
                         f"{condition}: expected a refusal (exit 2), got {result.returncode}; "
                         f"stdout={result.stdout!r} stderr={result.stderr!r}")
        self.assertIn(token, result.stderr, f"{condition}: refusal must name {token}; "
                      f"stderr={result.stderr!r}")
        self.assertNotIn("--model", result.stdout,
                         f"{condition}: a refused launch must print no start line; "
                         f"stdout={result.stdout!r}")
        self.assertFalse(self.seat.cmux_log.exists(),
                         f"{condition}: a refused launch must never reach cmux")

    def test_no_model_resolves_the_first_eligible_claude_entry_from_pool_config(self) -> None:
        result = self.seat.launch("--work-kind", "hard_build")
        self.assertLaunched(result, "resolution: a no-model --work-kind launch must resolve "
                            "through the pool config")
        self.assertEqual(
            model_line(result),
            "MODEL claude-opus-5-5 reason=pool-config work_kind=hard_build rank=1/2 "
            "harness=claude config=override skipped=- policy=pace",
            "resolution: a no-model --work-kind launch must use the pool config's first "
            "eligible claude entry and print it with its reason",
        )
        self.assertStartTokens(
            result,
            ["claude", "--model", "claude-opus-5-5", "--name", "work-kind-1",
             "--effort", "medium"],
            "resolution: the start line must exactly launch the resolved model "
            "with the seat name",
        )

    def test_no_model_follows_a_user_pool_config_order(self) -> None:
        override = self.seat.pool_override("reordered.json", {
            "version": 1,
            "work_kinds": [{"id": "hard_build",
                            "models": ["claude-sonnet-5", "claude-opus-5-5"]}],
        })
        self.seat.qualify(("claude-sonnet-5", "hard_build"))
        result = self.seat.launch("--work-kind", "hard_build", "--pool-config", str(override))
        self.assertLaunched(result, "resolution: a no-model launch must follow a user pool config")
        self.assertEqual(
            model_line(result),
            "MODEL claude-sonnet-5 reason=pool-config work_kind=hard_build rank=1/2 "
            "harness=claude config=override skipped=- policy=pace",
            "resolution: the chosen model must follow the pool config document, not a "
            "launcher default",
        )
        self.assertIn("claude --model claude-sonnet-5", result.stdout,
                      "resolution: the start line must launch the config-ordered model")

    def test_omp_harness_skips_entries_it_cannot_drive(self) -> None:
        result = self.seat.launch("--work-kind", "hard_build", harness="omp")
        self.assertLaunched(result, "eligible-per-harness: an omp seat must resolve a model it "
                            "can drive")
        self.assertEqual(
            model_line(result),
            "MODEL openai-codex/gpt-6.1-sol reason=pool-config work_kind=hard_build rank=2/2 "
            "harness=omp config=override skipped=claude-opus-5-5 policy=pace",
            "eligible-per-harness: an omp seat must skip the bare claude id and take the "
            "first provider/model entry",
        )
        self.assertIn("--model openai-codex/gpt-6.1-sol", result.stdout)

    def test_explicit_model_wins_over_resolution_and_is_labelled_caller_pinned(self) -> None:
        result = self.seat.launch("--work-kind", "hard_build", "--model", "claude-sonnet-5")
        self.assertLaunched(result, "explicit model wins: a pinned model with a work kind must "
                            "launch")
        self.assertStartTokens(
            result,
            ["claude", "--model", "claude-sonnet-5", "--name", "work-kind-1",
             "--effort", "medium"],
            "explicit model wins: the start line must exactly launch the pinned "
            "model with the seat name",
        )
        self.assertEqual(model_line(result), "MODEL claude-sonnet-5 reason=caller-pinned",
                         "caller-pinned label: an explicit --model must be receipted as "
                         "caller-pinned")

    def test_undeclared_work_kind_refuses_by_name(self) -> None:
        result = self.seat.launch("--work-kind", "deployment")
        self.assertRefused(result, "launch_seat_work_kind_undeclared",
                           "undeclared work kind refusal")
        self.assertIn("declared work kinds are", result.stderr)

    def test_undeclared_work_kind_refuses_even_with_an_explicit_model(self) -> None:
        result = self.seat.launch("--work-kind", "deployment", "--model", "claude-sonnet-5")
        self.assertRefused(result, "launch_seat_work_kind_undeclared",
                           "undeclared work kind refusal with a pinned model")

    def test_broken_pool_config_refuses_by_name(self) -> None:
        cases = {
            "not JSON": self.seat.pool_override("broken.json", "{not json"),
            "missing file": self.seat.root / "absent.json",
            "undeclared model": POOL_FIXTURES / "invalid-model.json",
        }
        for label, path in cases.items():
            with self.subTest(label):
                result = self.seat.launch("--work-kind", "docs", "--pool-config", str(path))
                self.assertRefused(result, "launch_seat_pool_config_invalid",
                                   f"broken pool config refusal ({label})")
                self.assertIn("pool config: ", result.stderr)

    def test_no_drivable_eligible_model_refuses_by_name(self) -> None:
        override = self.seat.pool_override("omp-only.json", {
            "version": 1,
            "work_kinds": [{"id": "omp_only", "models": ["openai-codex/gpt-5.6-sol"]}],
        })
        self.seat.qualify(("openai-codex/gpt-5.6-sol", "omp_only"))
        result = self.seat.launch("--work-kind", "omp_only", "--pool-config", str(override))
        self.assertRefused(result, "launch_seat_work_kind_no_drivable_model",
                           "no drivable model refusal")

    def test_unqualified_eligible_model_refuses_by_name(self) -> None:
        override = self.seat.pool_override("unqualified.json", {
            "version": 1,
            "work_kinds": [{"id": "unqualified_kind", "models": ["claude-sonnet-5-5"]}],
        })
        result = self.seat.launch("--work-kind", "unqualified_kind", "--pool-config", str(override))
        self.assertRefused(result, "launch_seat_work_kind_unqualified",
                           "registry qualifies no eligible model refusal")

    def test_empty_baseline_refuses_gating_even_with_a_pinned_model(self) -> None:
        baseline = self.seat.home / ".config/claude-toolkit/model-registry-defaults.json"
        baseline.write_text('{"version":1,"models":[]}', encoding="utf-8")
        for model in ((), ("--model", "claude-opus-5-5")):
            with self.subTest(model=model):
                result = self.seat.launch("--work-kind", "hard_build", *model)
                self.assertEqual(result.returncode, 2,
                                 "an empty registry must never authorize a gating model")
                self.assertIn("launch_seat_work_kind_unqualified", result.stderr)
                self.assertFalse(self.seat.cmux_log.exists())

    def test_pool_config_without_work_kind_refuses(self) -> None:
        override = self.seat.pool_override("unused.json", {"version": 1})
        result = self.seat.launch("--model", "claude-sonnet-5", "--pool-config", str(override))
        self.assertRefused(result, "launch_seat_pool_config_without_work_kind",
                           "pool config without work kind refusal")

    def test_missing_resolver_refuses_rather_than_launching(self) -> None:
        scripts = self.seat.root / "isolated" / "scripts"
        scripts.mkdir(parents=True)
        for source in (LAUNCH, WAIT_REPLY, MODEL_SELECTION, MODEL_IDENTITY):
            shutil.copy2(source, scripts / source.name)
        shutil.copy2(ROOT / "scripts" / "cmux-calls.sh", scripts / "cmux-calls.sh")
        (scripts / "lib").mkdir()
        shutil.copy2(SANDBOX_ENVELOPE, scripts / "lib" / SANDBOX_ENVELOPE.name)
        # Every launch reads its brief through launch_rows.py.
        rows_helper = self.seat.root / "isolated" / "skills" / "launch-seat" / "launch_rows.py"
        rows_helper.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "skills" / "launch-seat" / "launch_rows.py", rows_helper)
        result = self.seat.launch("--work-kind", "hard_build", script=scripts / "launch-seat.sh")
        self.assertRefused(result, "launch_seat_work_kind_unresolved",
                           "unresolvable resolver refusal")

    def test_undeclared_error_type_refuses_as_undeclared(self) -> None:
        launcher = isolated_launcher(self.seat.root, pool_config_source=STUB_POOL_CONFIG)
        result = self.seat.launch("--work-kind", "undeclared_kind", script=launcher)
        self.assertRefused(result, "launch_seat_work_kind_undeclared",
                           "resolver error classes: the undeclared-work-kind error type maps "
                           "to the undeclared refusal")

    def test_other_reader_error_refuses_as_pool_config_invalid(self) -> None:
        launcher = isolated_launcher(self.seat.root, pool_config_source=STUB_POOL_CONFIG)
        result = self.seat.launch("--work-kind", "fails_validation", script=launcher)
        self.assertRefused(result, "launch_seat_pool_config_invalid",
                           "resolver error classes: any other reader error while resolving "
                           "maps to the pool-config-invalid refusal")
        self.assertNotIn("launch_seat_work_kind_undeclared", result.stderr)

    def test_empty_eligible_list_refuses_as_pool_config_invalid(self) -> None:
        launcher = isolated_launcher(self.seat.root, pool_config_source=STUB_POOL_CONFIG)
        result = self.seat.launch("--work-kind", "empty_list", script=launcher)
        self.assertRefused(result, "launch_seat_pool_config_invalid",
                           "resolver error classes: an empty eligible list maps to the "
                           "pool-config-invalid refusal")

    def test_invalid_eligible_list_refuses_as_pool_config_invalid(self) -> None:
        launcher = isolated_launcher(self.seat.root, pool_config_source=STUB_POOL_CONFIG)
        result = self.seat.launch("--work-kind", "invalid_list", script=launcher)
        self.assertRefused(result, "launch_seat_pool_config_invalid",
                           "resolver error classes: an eligible list holding an empty model id "
                           "maps to the pool-config-invalid refusal")

    def test_resolver_output_with_two_lines_is_refused(self) -> None:
        launcher = isolated_launcher(
            self.seat.root,
            resolver_output="claude-sonnet-5\tpool-config stub\nsecond line\n")
        result = self.seat.launch("--work-kind", "hard_build", script=launcher)
        self.assertRefused(result, "launch_seat_work_kind_unresolved",
                           "malformed resolver output: two lines on exit 0 must refuse, not "
                           "launch the first")
        self.assertIn("malformed work-kind resolver output", result.stderr)

    def test_resolver_output_with_an_empty_model_is_refused(self) -> None:
        outputs = {
            "empty model": "\tpool-config stub\n",
            "empty model, two fields after it": "\tpool-config stub\tsecond field\n",
        }
        for index, (label, output) in enumerate(outputs.items()):
            with self.subTest(label):
                launcher = isolated_launcher(self.seat.root / f"empty-{index}",
                                             resolver_output=output)
                result = self.seat.launch("--work-kind", "hard_build", script=launcher)
                self.assertRefused(result, "launch_seat_work_kind_unresolved",
                                   f"malformed resolver output ({label}): an empty model on "
                                   "exit 0 must refuse")
                self.assertIn("malformed work-kind resolver output", result.stderr)

    def test_resolved_gemini_pro_is_refused(self) -> None:
        override = self.seat.pool_override("pro-first.json", {
            "version": 1,
            "models": [{"id": PRO, "pool": "google-antigravity-gemini"}],
            "work_kinds": [{"id": "docs", "models": [PRO, "openai-codex/gpt-5.6-sol"]}],
        })
        self.seat.qualify((PRO, "docs"))
        result = self.seat.launch("--work-kind", "docs", "--pool-config", str(override),
                                  harness="omp")
        self.assertRefused(result, "gemini_pro_refused",
                           "Gemini Pro refusal on the resolved path")

    def test_explicit_gemini_pro_with_a_work_kind_is_refused(self) -> None:
        result = self.seat.launch("--work-kind", "docs", "--model", PRO, harness="omp")
        self.assertRefused(result, "gemini_pro_refused",
                           "Gemini Pro refusal on the caller-pinned path")

    def test_shipped_defaults_never_resolve_gemini_pro(self) -> None:
        defaults = json.loads(POOL_BASELINE_EXAMPLE.read_text())
        for work_kind in [entry["id"] for entry in defaults["work_kinds"]]:
            for harness in ("claude", "omp"):
                with self.subTest(work_kind=work_kind, harness=harness):
                    result = self.seat.launch("--work-kind", work_kind, harness=harness)
                    self.assertLaunched(result, "shipped defaults: every work kind must "
                                        "resolve without Gemini Pro")
                    self.assertNotIn("gemini-", model_line(result).replace(FLASH, ""),
                                     "shipped defaults must never resolve a Gemini id "
                                     "other than Flash")
                    self.assertNotIn("-pro", model_line(result))


# name -> (arguments, expected exit status)
# Claude scenarios whose command bytes intentionally changed live in
# CHANGED_IDENTITY_SCENARIOS.
IDENTITY_SCENARIOS = {
    "claude with no model refuses": (
        ["--kind", "CHART", "--harness", "claude", "--no-census", "--no-watch"], 2),
    "omp Gemini Pro refuses": (
        ["--kind", "CHART", "--harness", "omp", "--model", PRO, "--thinking", "high",
         "--no-census", "--no-watch"], 2),
}
CHANGED_IDENTITY_SCENARIOS = {
    "omp CHART",
    "claude CHART with census, no watch",
    "claude ROLL with a [1m] id, auto-watch",
    "claude ROLL with claude-opus-5-5, auto-watch",
}


# Values that differ per run, each replaced by a named placeholder. The same
# substitutions are applied when the golden is recorded and when it is checked.
# These dry runs print no timestamp or pid, so the only one is the fixture root.
FIXTURE_ROOT_PLACEHOLDER = b"<FIXTURE-ROOT>"


def fixture_root_substitutions(root: Path) -> list[tuple[str, bytes, bytes]]:
    """The "fixture root" substitution: one run's temporary directory.

    The resolved form goes first: on macOS it is /private/var/..., which holds
    the unresolved /var/... form as a substring.
    """
    forms = [os.path.realpath(root)]
    if str(root) not in forms:
        forms.append(str(root))
    return [("fixture root", os.fsencode(form), FIXTURE_ROOT_PLACEHOLDER) for form in forms]


def normalize_identity_output(data: bytes, root: Path) -> bytes:
    for _name, old, new in fixture_root_substitutions(root):
        data = data.replace(old, new)
    return data


def run_identity_scenario(work: Path, launcher: bytes,
                          args: list[str]) -> tuple[int, bytes, bytes]:
    """Run one launcher (given as bytes) in a fresh copy of the tree under work.

    Returns the exit status and the normalized stdout and stderr.
    """
    root = Path(tempfile.mkdtemp(prefix="run-", dir=work))
    tree = root / "tree"
    shutil.copytree(ROOT / "scripts", tree / "scripts",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    shutil.copy2(ROOT / "guard-paths.json", tree / "guard-paths.json")
    shutil.copytree(ROOT / "guard-paths.d", tree / "guard-paths.d")
    for relative in TREE_SKILL_FILES:
        (tree / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, tree / relative)
    script = tree / "scripts" / LAUNCH.name
    script.write_bytes(launcher)
    script.chmod(0o755)
    seat = SeatFixture(root)
    argv = [
        str(script), *args,
        "--cwd", str(seat.cwd), "--brief", str(seat.brief),
        "--scratch", str(root / "scratch"), "--name", "identity",
        "--cmux", str(seat.cmux), "--pgrep", str(seat.pgrep),
        "--ready-timeout", "0", "--dry-run",
    ]
    result = subprocess.run(argv, cwd=seat.cwd, env=seat.env(), capture_output=True,
                            timeout=30, check=False)
    return (result.returncode, normalize_identity_output(result.stdout, root),
            normalize_identity_output(result.stderr, root))


class NoWorkKindByteIdentityTests(unittest.TestCase):
    """A launch with no --work-kind prints exactly what the launcher printed
    before --work-kind existed.

    Only this launcher runs. Its normalized stdout, stderr and exit status are
    compared byte for byte with IDENTITY_GOLDEN, the checked-in record of the
    earlier launcher's output for the same scenarios.
    """

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="launch-seat-identity-")
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.golden = json.loads(IDENTITY_GOLDEN.read_text(encoding="utf-8"))

    def test_no_work_kind_output_is_byte_identical_to_the_base_launcher(self) -> None:
        recorded = self.golden["scenarios"]
        self.assertEqual(
            sorted(recorded), sorted(set(IDENTITY_SCENARIOS) | CHANGED_IDENTITY_SCENARIOS),
            f"byte-identity: {IDENTITY_GOLDEN.name} must record the unchanged identity "
            "scenarios plus the CHART scenario superseded by its 1M-only contract",
        )
        source = self.golden["source_commit"][:7]
        head = LAUNCH.read_bytes()
        for name, (args, expected_rc) in IDENTITY_SCENARIOS.items():
            with self.subTest(name):
                golden = recorded[name]
                rc, out, err = run_identity_scenario(self.work, head, args)
                self.assertTrue(out or err, f"byte-identity ({name}): the run printed nothing")
                condition = (f"byte-identity ({name}): a launch with no --work-kind must "
                             f"print exactly what the base launcher {source} printed "
                             f"({IDENTITY_GOLDEN.name})")
                self.assertEqual(out, "".join(golden["stdout"]).encode("utf-8"),
                                 f"{condition} on stdout")
                recorded_err = "".join(golden["stderr"]).encode("utf-8")
                if name == "omp Gemini Pro refuses":
                    # The refusal's wording moved to the engine's closure, which names
                    # its token and no replacement model: compare the token only.
                    self.assertIn(b"gemini_pro_refused", recorded_err)
                    self.assertIn(b"gemini_pro_refused", err,
                                  f"{condition} on the refusal token")
                else:
                    self.assertEqual(err, recorded_err, f"{condition} on stderr")
                self.assertEqual(rc, golden["exit"], f"{condition}, with the same exit status")
                self.assertEqual(rc, expected_rc,
                                 f"byte-identity ({name}): the launcher should exit "
                                 f"{expected_rc}")


def test_real_model_windows_keep_sonnet_native_1m_and_opus_5_standard() -> None:
    rows = [
        tuple(line.split("\t"))
        for line in (ROOT / "skills/_lib/model-windows.tsv").read_text().splitlines()
        if line and not line.startswith("#")
    ]
    for model, window in (
        ("claude-sonnet-5-5", "1000000"),
        ("claude-sonnet-5", "1000000"),
        ("claude-opus-5", "200000"),
    ):
        assert [row for row in rows if row[:2] == ("model", model)] == [
            ("model", model, window)
        ], f"{model} must have exactly one native window row at {window}"


class NativelyOneMillionRailsTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="launch-seat-rails-")
        self.addCleanup(temp.cleanup)
        self.seat = SeatFixture(Path(temp.name))

    def assertMarkers(self, model: str, peak: int, expected: list[str], condition: str) -> None:
        result, target = self.seat.watch(model, peak, kind="ROLL")
        self.assertEqual(result.returncode, 0, f"{condition}: watch failed: {result.stderr!r}")
        self.assertEqual(markers(target), expected,
                         f"{condition}: {model} at peak {peak} should leave {expected}")

    def relevant_cmux_calls(self) -> list[str]:
        if not self.seat.cmux_log.exists():
            return []
        return [
            call
            for call in self.seat.cmux_log.read_text(encoding="utf-8").splitlines()
            if call != "workspace list"
        ]

    def test_claude_opus_5_5_gets_the_1m_rails_without_a_suffix(self) -> None:
        condition = "natively-1M rails (default WRAP 300k / STOP 360k)"
        self.assertMarkers("claude-opus-5-5", 299999, [], condition)
        self.assertMarkers("claude-opus-5-5", 300000, ["WRAP"], condition)
        self.assertMarkers("claude-opus-5-5", 360000, ["STOP", "WRAP"], condition)

    def test_claude_fable_5_2_gets_the_1m_rails_without_a_suffix(self) -> None:
        condition = "claude-fable-5-2 window row (default WRAP 300k / STOP 360k)"
        self.assertMarkers("claude-fable-5-2", 299999, [], condition)
        self.assertMarkers("claude-fable-5-2", 300000, ["WRAP"], condition)
        self.assertMarkers("claude-fable-5-2", 360000, ["STOP", "WRAP"], condition)

    WRAP_BODY = [
        "WRAP",
        "take no new rows",
        "finish in-flight rows to a solid stopping point, fast follows included",
        "every lane writes its durable hand-back file",
        "packet: the rows you keep + where the successor starts",
        "hand off; wait for the ack",
    ]
    ROLL_WRAP_LINE = (
        f"read {os.path.realpath(ROOT)}/skills/orchestrate/references/seat-cards/roll-wrap.md § Stop rules"
    )

    def test_wrap_marker_body_names_the_roll_wrap_card(self) -> None:
        condition = "the WRAP marker body must end by naming the full roll-wrap.md path"
        result, target = self.seat.watch("claude-opus-5-5", 300000, kind="ROLL")
        self.assertEqual(result.returncode, 0, f"{condition}: {result.stderr!r}")
        self.assertEqual(markers(target), ["WRAP"], condition)
        lines = (target / "WRAP").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "WRAP", condition)
        self.assertEqual(lines[-1], self.ROLL_WRAP_LINE, condition)

    def test_wrap_marker_names_the_roll_wrap_card_only_for_roll_seats(self) -> None:
        # A hand-armed `watch --kind continuation` counts as ROLL here
        # (is_orchestration_kind). A launched continuation's watcher gets the
        # kind of the seat it continues instead (see
        # test_launch_hands_a_director_continuation_watcher_the_director_kind).
        for kind, expected in (
            ("ROLL", self.WRAP_BODY + [self.ROLL_WRAP_LINE]),
            ("continuation", self.WRAP_BODY + [self.ROLL_WRAP_LINE]),
            ("MERGE", self.WRAP_BODY),
            ("SWEEP", self.WRAP_BODY),
        ):
            with self.subTest(kind=kind):
                condition = f"a {kind} watcher's WRAP body"
                result, target = self.seat.watch("claude-opus-5-5", 300000, kind=kind)
                self.assertEqual(result.returncode, 0, f"{condition}: {result.stderr!r}")
                self.assertIn("WRAP", markers(target), condition)
                body = (target / "WRAP").read_text(encoding="utf-8")
                self.assertEqual(body, "".join(line + "\n" for line in expected), condition)

    def test_explicit_stop_override_keeps_override_rails(self) -> None:
        condition = "an explicit STOP override must suppress the 1M ROLL defaults"
        result, target = self.seat.watch(
            "claude-opus-5-5",
            250000,
            kind="ROLL",
            env_extra={"LAUNCH_SEAT_STOP_TOKENS": "300000"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["WRAP"], condition)

    def test_sub_1m_window_does_not_get_1m_roll_defaults(self) -> None:
        catalog = self.seat.root / "omp-models.json"
        catalog.write_text(
            json.dumps({
                "models": [{"selector": "fixture/half-million", "contextWindow": 500000}]
            }),
            encoding="utf-8",
        )
        condition = "a 500k ROLL model must keep WRAP 240k / STOP 300k"
        result, target = self.seat.watch(
            "fixture/half-million",
            250000,
            kind="ROLL",
            harness="omp",
            env_extra={"LAUNCH_SEAT_OMP_CATALOG": str(catalog)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["WRAP"], condition)

    def assertRails(self, model: str, kind: str, wrap, wrap_peak: int, stop_peak: int,
                    condition: str) -> None:
        extra = {} if wrap is None else {"wrap": wrap}
        for peak, expected in (
            (wrap_peak - 1, []),
            (wrap_peak, ["WRAP"]),
            (stop_peak - 1, ["WRAP"]),
            (stop_peak, ["STOP", "WRAP"]),
        ):
            result, target = self.seat.watch(model, peak, kind=kind, **extra)
            self.assertEqual(result.returncode, 0, f"{condition}: {result.stderr!r}")
            self.assertEqual(markers(target), expected,
                             f"{condition}: {kind} {model} at peak {peak} should leave {expected}")

    def test_continuation_on_a_1m_window_gets_the_roll_default(self) -> None:
        self.assertRails("claude-opus-5-5", "continuation", None, 300000, 360000,
                         "continuation on 1M defaults to WRAP 300000 / STOP 360000")

    def test_continuation_explicit_wrap_still_wins(self) -> None:
        self.assertRails("claude-opus-5-5", "continuation", 280000, 280000, 340000,
                         "continuation --wrap 280000 gives WRAP 280000 / STOP 340000")

    def test_roll_on_a_1m_window_default_is_unchanged(self) -> None:
        self.assertRails("claude-opus-5-5", "ROLL", None, 300000, 360000,
                         "ROLL on 1M defaults to WRAP 300000 / STOP 360000")

    def test_sonnet_native_1m_rails_for_roll_and_continuation(self) -> None:
        for model in ("claude-sonnet-5-5", "claude-sonnet-5"):
            for kind in ("ROLL", "continuation"):
                with self.subTest(model=model, kind=kind):
                    self.assertRails(model, kind, None, 300000, 360000,
                                     "native Sonnet 1M WRAP 300000 / STOP 360000")

    def test_standard_window_defaults_are_unchanged_for_both_kinds(self) -> None:
        for kind in ("continuation", "ROLL"):
            self.assertRails("claude-opus-5", kind, None, 150000, 200000,
                             f"{kind} on a STANDARD window keeps WRAP 150000 / STOP 200000")

    def test_roll_rail_markers_are_file_only(self) -> None:
        result, target = self.seat.watch(
            "claude-opus-5-5", 360000, kind="ROLL", poll_twice=True
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["STOP", "WRAP"])
        self.assertEqual(
            self.relevant_cmux_calls(),
            [
                "read-screen --workspace workspace:42 --lines 200",
                "read-screen --workspace workspace:42 --lines 200",
            ],
            "ROLL watches must write rail markers without typing into the pane",
        )

    def test_continuation_rail_markers_are_file_only(self) -> None:
        result, target = self.seat.watch(
            "claude-opus-5-5", 360000, kind="continuation", poll_twice=True
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["STOP", "WRAP"])
        self.assertEqual(
            self.relevant_cmux_calls(),
            [
                "read-screen --workspace workspace:42 --lines 200",
                "read-screen --workspace workspace:42 --lines 200",
            ],
            "continuation watches must write rail markers without typing into the pane",
        )

    def test_non_orchestration_kind_gets_no_rail_notice(self) -> None:
        result, target = self.seat.watch(
            "claude-opus-5-5", 300000, kind="MERGE"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["STOP", "WRAP"])
        notices = self.relevant_cmux_calls()
        self.assertEqual(
            notices,
            ["read-screen --workspace workspace:42 --lines 200"],
            "non-orchestration watches must not send context-rail notices",
        )

    def test_roll_watch_refuses_malformed_workspace_as_invalid(self) -> None:
        result, _ = self.seat.watch(
            "claude-opus-5-5", 300000, kind="ROLL", workspace="not-a-workspace"
        )

        self.assertEqual(result.returncode, 2)
        self.assertEqual(
            result.stderr,
            "launch_seat_argument_invalid\n",
            "a present malformed watch workspace must be invalid, not missing",
        )

    def test_roll_watch_refuses_absent_workspace_as_missing(self) -> None:
        result, _ = self.seat.watch(
            "claude-opus-5-5", 300000, kind="ROLL", workspace=None
        )

        self.assertEqual(result.returncode, 2)
        self.assertEqual(
            result.stderr,
            "launch_seat_argument_missing\n",
            "an absent required watch workspace must remain missing",
        )


    def test_suffixed_1m_id_keeps_its_rails(self) -> None:
        condition = "[1m]-suffix rails (default WRAP 300k / STOP 360k)"
        result, target = self.seat.watch(
            "claude-opus-5[1m]", 300000, kind="ROLL"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["WRAP"], condition)

    def test_other_claude_ids_stay_on_the_standard_rails(self) -> None:
        condition = "standard rails (claude-opus-5 stays STOP 200k / WRAP 150k)"
        self.assertMarkers("claude-opus-5", 149999, [], condition)
        self.assertMarkers("claude-opus-5", 150000, ["WRAP"], condition)
        self.assertMarkers("claude-opus-5", 200000, ["STOP", "WRAP"], condition)


class WatchedChartOneSeatTests(unittest.TestCase):
    """Long-running launch kinds use the shared context-window policy."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="launch-seat-chart-one-seat-")
        self.addCleanup(temp.cleanup)
        self.seat = SeatFixture(Path(temp.name))

    def test_new_self_contained_kinds_are_accepted(self) -> None:
        for kind in ("RETRO", "CLOSE"):
            with self.subTest(kind=kind):
                result = self.seat.launch(
                    "--model", "claude-opus-5-5", kind=kind
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("director.md", result.stdout)

    def test_chart_accepts_the_1m_suffix(self) -> None:
        result = self.seat.launch("--model", "claude-fable-5-1[1m]", kind="CHART")
        self.assertEqual(result.returncode, 0,
                         "a CHART seat must accept a claude-*[1m] model id "
                         f"(2026-09-28 one-seat election); stdout={result.stdout!r} "
                         f"stderr={result.stderr!r}")
        self.assertIn("claude --model claude-fable-5-1\\[1m\\]", result.stdout,
                     "the CHART start line must launch the exact [1m] id")

    def test_chart_accepts_plain_opus_5_5_as_natively_1m(self) -> None:
        result = self.seat.launch("--model", "claude-opus-5-5", kind="CHART")
        self.assertEqual(
            result.returncode, 0,
            "CHART must accept a plain id recognized by claude_model_has_1m_window; "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        self.assertIn("claude --model claude-opus-5-5", result.stdout)

    def test_chart_accepts_plain_fable_5_1_as_natively_1m(self) -> None:
        result = self.seat.launch("--model", "claude-fable-5-1", kind="CHART")
        self.assertEqual(
            result.returncode, 0,
            "CHART must accept plain claude-fable-5-1 through "
            "claude_model_has_1m_window; "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        self.assertIn("claude --model claude-fable-5-1", result.stdout)

    def test_chart_accepts_plain_fable_5_2_as_natively_1m(self) -> None:
        result = self.seat.launch("--model", "claude-fable-5-2", kind="CHART")
        self.assertEqual(
            result.returncode, 0,
            "CHART must accept plain claude-fable-5-2 through its "
            "model-windows.tsv row; "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        self.assertIn("claude --model claude-fable-5-2", result.stdout)

    def test_chart_accepts_fable_5_2_with_the_1m_suffix(self) -> None:
        result = self.seat.launch("--model", "claude-fable-5-2[1m]", kind="CHART")
        self.assertEqual(
            result.returncode, 0,
            "CHART must accept claude-fable-5-2[1m]; "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        self.assertIn("claude --model claude-fable-5-2\\[1m\\]", result.stdout)

    def test_chart_refuses_a_plain_fable_id_with_no_window_row(self) -> None:
        result = self.seat.launch("--model", "claude-fable-5-3", kind="CHART")
        self.assertEqual(
            result.returncode, 2,
            "CHART must refuse a plain Fable id that has no window row; "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        self.assertIn("launch_seat_model_unpinned", result.stderr)

    def test_chart_accepts_plain_sonnet_as_natively_1m(self) -> None:
        for model in ("claude-sonnet-5-5", "claude-sonnet-5"):
            with self.subTest(model=model):
                result = self.seat.launch("--model", model, kind="CHART")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"claude --model {model}", result.stdout)

    def test_chart_refuses_plain_opus_5(self) -> None:
        result = self.seat.launch("--model", "claude-opus-5", kind="CHART")
        self.assertEqual(
            result.returncode, 2,
            "CHART must refuse plain claude-opus-5 because it is not natively 1M; "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        self.assertIn("launch_seat_model_unpinned", result.stderr)

    def test_chart_invalid_model_precedes_invalid_effort(self) -> None:
        result = self.seat.launch(
            "--model", "not-a-claude-model", "--effort", "bogus", kind="CHART"
        )
        self.assertEqual(
            result.returncode, 2,
            "CHART with an invalid model and effort must refuse the model first; "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        self.assertIn(
            "launch_seat_model_unpinned", result.stderr,
            "Claude model validation must precede --effort validation",
        )

    def test_roll_still_accepts_plain_opus_5(self) -> None:
        result = self.seat.launch("--model", "claude-opus-5", kind="ROLL")
        self.assertEqual(
            result.returncode, 0,
            "ROLL's existing plain-id acceptance must remain unchanged; "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        self.assertIn("claude --model claude-opus-5", result.stdout)

    def test_merge_still_refuses_the_1m_suffix(self) -> None:
        result = self.seat.launch("--model", "claude-opus-5[1m]", kind="MERGE")
        self.assertEqual(result.returncode, 2,
                         "MERGE must stay on the STANDARD-only regex; "
                         f"stdout={result.stdout!r} stderr={result.stderr!r}")
        self.assertIn("launch_seat_model_unpinned", result.stderr,
                     "MERGE + [1m] must refuse by the unpinned-model token")

    def test_self_contained_kinds_write_context_without_directives(self) -> None:
        for kind in ("CHART", "RETRO", "CLOSE"):
            with self.subTest(kind=kind):
                result, target = self.seat.watch(
                    "claude-fable-5-1[1m]", 350000, kind=kind
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(markers(target), [])
                rows = (target / "context.tsv").read_text(encoding="utf-8").splitlines()
                # No directive row; a first reading this large does warn of growth.
                self.assertEqual([row.split("\t")[1] for row in rows],
                                 ["launch", "GROWTH-WARN"])

    def test_roll_watcher_uses_new_default_and_per_launch_override(self) -> None:
        result, target = self.seat.watch(
            "claude-opus-5[1m]", 300000, kind="ROLL"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["WRAP"])
        result, target = self.seat.watch(
            "claude-opus-5-5", 300000, kind="ROLL", wrap=300000
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["WRAP"])
        result, target = self.seat.watch(
            "claude-opus-5-5", 360000, kind="ROLL", wrap=300000
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["STOP", "WRAP"])

    def test_wrap_override_must_fit_the_model_window(self) -> None:
        result = self.seat.launch(
            "--model", "claude-opus-5", "--wrap", "150000", kind="ROLL"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("launch_seat_wrap_tokens_exceeds_window", result.stderr)

    def test_wrap_override_refuses_overflow_sized_values(self) -> None:
        result = self.seat.launch(
            "--model",
            "claude-opus-5-5",
            "--wrap",
            "9223372036854775807",
            kind="ROLL",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("launch_seat_wrap_tokens_exceeds_window", result.stderr)

    def test_wrap_override_parses_leading_zeroes_in_base_ten(self) -> None:
        result = self.seat.launch(
            "--model", "claude-opus-5-5", "--wrap", "0300000", kind="ROLL"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result, target = self.seat.watch(
            "claude-opus-5-5", 300000, kind="ROLL", wrap="0300000"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["WRAP"])

    def test_empty_wrap_override_is_refused(self) -> None:
        result = self.seat.launch(
            "--model", "claude-opus-5-5", "--wrap", "", kind="ROLL"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("launch_seat_wrap_tokens_invalid", result.stderr)

    def test_wrap_override_on_non_roll_kind_has_its_own_refusal(self) -> None:
        result = self.seat.launch(
            "--model", "claude-opus-5-5", "--wrap", "300000", kind="CHART"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("launch_seat_wrap_tokens_roll_only", result.stderr)

    def test_launch_hands_the_auto_armed_chart_watcher_its_own_kind(self) -> None:
        condition = "a real launch --kind CHART auto-arm must hand the detached watcher --kind CHART"
        result, target = self.seat.launch_watched(kind="CHART", model="claude-fable-5-1[1m]")
        self.assertEqual(result.returncode, 0, f"{condition}: launch failed: {result.stderr!r}")
        pid = armed_watcher_pid(result)
        self.addCleanup(end_watcher, target, pid)
        end_watcher(target, pid)
        self.assertEqual(markers(target), [],
                         f"{condition}: the auto-armed CHART watcher must suppress WRAP")

    def test_launch_hands_a_roll_continuation_watcher_the_roll_wrap(self) -> None:
        condition = "a ROLL's continuation past WRAP must get the ROLL WRAP marker"
        result, target = self.seat.launch_watched(
            kind="continuation", continues="ROLL", model="claude-opus-5-5", peak=320000
        )
        self.assertEqual(result.returncode, 0, f"{condition}: launch failed: {result.stderr!r}")
        pid = armed_watcher_pid(result)
        self.addCleanup(end_watcher, target, pid)
        end_watcher(target, pid)
        self.assertEqual(markers(target), ["WRAP"], condition)
        self.assertIn(
            "seat-cards/roll-wrap.md", (target / "WRAP").read_text(encoding="utf-8"), condition
        )

    def test_launch_hands_a_director_continuation_watcher_the_director_kind(self) -> None:
        # A DIRECTOR is self-contained: its watcher writes no WRAP, and so no
        # pointer at roll-wrap.md, whose successor form a director cannot use.
        # It rolls over by the director card's own step, as a direct DIRECTOR.
        condition = (
            "a DIRECTOR's continuation past the ROLL WRAP line must run a "
            "DIRECTOR watcher, which writes no roll-wrap.md WRAP marker"
        )
        result, target = self.seat.launch_watched(
            kind="continuation", continues="DIRECTOR", model="claude-fable-5-1[1m]",
            peak=320000, extra=("--mode", "attended"),
        )
        self.assertEqual(result.returncode, 0, f"{condition}: launch failed: {result.stderr!r}")
        pid = armed_watcher_pid(result)
        self.addCleanup(end_watcher, target, pid)
        end_watcher(target, pid)
        self.assertEqual(markers(target), [], condition)

    def test_launch_hands_a_chart_continuation_watcher_the_chart_kind(self) -> None:
        condition = "a CHART's continuation must keep chart.md's no-WRAP rail"
        result, target = self.seat.launch_watched(
            kind="continuation", continues="CHART", model="claude-fable-5-1[1m]", peak=350000
        )
        self.assertEqual(result.returncode, 0, f"{condition}: launch failed: {result.stderr!r}")
        pid = armed_watcher_pid(result)
        self.addCleanup(end_watcher, target, pid)
        end_watcher(target, pid)
        self.assertEqual(markers(target), [], condition)

    def test_launch_arms_when_transcript_appears_after_scaled_120_seconds(self) -> None:
        result, target = self.seat.launch_watched(
            kind="CHART",
            model="claude-fable-5-1[1m]",
            transcript_delay=2,
        )
        self.assertEqual(
            result.returncode,
            0,
            "transcript born at scaled 120 seconds did not arm watcher: "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
        )
        pid = armed_watcher_pid(result)
        self.addCleanup(end_watcher, target, pid)
        end_watcher(target, pid)

    def test_launch_refuses_when_transcript_never_appears(self) -> None:
        transcript_wait_seconds = 7
        birth_grace_seconds = 2
        started = time.monotonic()
        result, target = self.seat.launch_watched(
            kind="CHART",
            model="claude-fable-5-1[1m]",
            transcript_delay=None,
            transcript_wait_seconds=transcript_wait_seconds,
            birth_grace_seconds=birth_grace_seconds,
        )
        elapsed = time.monotonic() - started
        # Keep the parent's arm wait bounded too: the watcher never writes
        # watcher.ready on refusal. Allow its 5s arming margin plus 6s for
        # startup, refusal cleanup, and scheduler delays (healthy CI: 18.2s).
        self.assertLessEqual(
            elapsed,
            transcript_wait_seconds + birth_grace_seconds + 5 + 6,
            "launcher exceeded its transcript/birth arm budget and load slack",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("launch_seat_watch_unarmed", result.stderr)
        self.assertEqual(
            (target / "watcher.out").read_text(encoding="utf-8").splitlines()[-1],
            "launch_seat_transcript_unavailable",
        )
        watcher_output = (target / "watcher.out").read_text(encoding="utf-8")
        self.assertIn(
            f"elapsed 6s / bound {transcript_wait_seconds}s",
            watcher_output,
            "detached watcher did not receive its full transcript startup bound",
        )
        # Independently bound requested retries: scheduler slack above must
        # not hide a watcher that doubles its transcript startup bound.
        self.assertEqual(
            re.findall(r"elapsed (\d+)s / bound (\d+)s", watcher_output),
            [(str(elapsed), str(transcript_wait_seconds)) for elapsed in (0, 3, 6)],
            "watcher exceeded its transcript startup retry budget",
        )

    def test_launch_records_and_forwards_per_launch_wrap(self) -> None:
        result, target = self.seat.launch_watched(
            kind="ROLL", model="claude-opus-5-5", peak=300000, wrap=300000
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        pid = armed_watcher_pid(result)
        self.addCleanup(end_watcher, target, pid)
        end_watcher(target, pid)
        self.assertFalse(watcher_is_alive(pid), "quiet wrapped watcher must exit")
        self.assertEqual(markers(target), ["WRAP"])
        ledger = target.parent / "launch-ledger.tsv"
        fields = ledger.read_text(encoding="utf-8").strip().split("\t")
        self.assertEqual(fields[11], "300000")


HANDOFF_ADVICE = "hand off to a continuation seat"


class DesignSeatTests(unittest.TestCase):
    """`--design` marks a ROLL seat that never hands off: its context watch
    keeps measuring and recording context.tsv but never writes WRAP or STOP.
    A watch without the marker keeps its WRAP and STOP rails."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="launch-seat-design-")
        self.addCleanup(temp.cleanup)
        self.seat = SeatFixture(Path(temp.name))

    @staticmethod
    def launch_rows(target: Path) -> list[list[str]]:
        rows = (target / "context.tsv").read_text(encoding="utf-8").splitlines()
        return [row.split("\t") for row in rows if row.split("\t")[1] == "launch"]

    @staticmethod
    def directive_rows(target: Path) -> list[str]:
        rows = (target / "context.tsv").read_text(encoding="utf-8").splitlines()
        return [row.split("\t")[1] for row in rows
                if row.split("\t")[1] in ("STOP-AND-HAND-OFF", "DIET-WARN")]

    def test_design_watch_past_stop_writes_no_rail_marker(self) -> None:
        condition = "a --design ROLL watch at 950k on a 1M model must write neither WRAP nor STOP"
        result, target = self.seat.watch(
            "claude-opus-5-5", 950000, kind="ROLL", design=True, poll_twice=True
        )
        self.assertEqual(result.returncode, 0, f"{condition}: {result.stderr!r}")
        self.assertEqual(markers(target), [], condition)
        launches = self.launch_rows(target)
        self.assertEqual(len(launches), 2, f"{condition}: each poll must still record context")
        for row in launches:
            self.assertIn("peak=950000", row, f"{condition}: context.tsv must carry the peak")
        self.assertEqual(self.directive_rows(target), [],
                         f"{condition}: context.tsv must carry no hand-off directive")
        self.assertNotIn(HANDOFF_ADVICE, result.stdout + result.stderr,
                         f"{condition}: the watch must print no hand-off advice")

    def test_plain_roll_watch_past_stop_writes_both_markers(self) -> None:
        result, target = self.seat.watch(
            "claude-opus-5-5", 950000, kind="ROLL", poll_twice=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(markers(target), ["STOP", "WRAP"],
                         "a ROLL watch without --design keeps its WRAP and STOP rails")
        self.assertIn("STOP-AND-HAND-OFF", self.directive_rows(target),
                      "a ROLL watch without --design keeps its hand-off directive")
        self.assertIn(HANDOFF_ADVICE, result.stdout)

    def test_design_refuses_any_kind_but_roll(self) -> None:
        for kind in ("CHART", "MERGE"):
            with self.subTest(kind=kind):
                result = self.seat.launch("--model", "claude-opus-5-5", "--design", kind=kind)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("launch_seat_design_roll_only", result.stderr)
        with self.subTest(kind="continuation"):
            scratch = self.seat.root / "design-continuation"
            packet = seed_continued_seat(scratch, self.seat.cwd, "roll-1", "ROLL")
            result = self.seat.launch(
                "--model", "claude-opus-5-5", "--design",
                "--brief", str(packet), "--scratch", str(scratch), kind="continuation",
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("launch_seat_design_roll_only", result.stderr)
        result, _ = self.seat.watch("claude-opus-5-5", 1000, kind="CHART", design=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr, "launch_seat_design_roll_only\n")

    def test_design_refuses_with_a_wrap_override(self) -> None:
        result = self.seat.launch(
            "--model", "claude-opus-5-5", "--design", "--wrap", "400000", kind="ROLL"
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("launch_seat_design_wrap_conflict", result.stderr)
        result, _ = self.seat.watch(
            "claude-opus-5-5", 1000, kind="ROLL", wrap=300000, design=True
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr, "launch_seat_design_wrap_conflict\n")

    def test_design_dry_run_shows_the_marker_on_the_watcher(self) -> None:
        def auto_watch(result: subprocess.CompletedProcess[str]) -> str:
            lines = [line for line in result.stdout.splitlines()
                     if line.startswith("DRY-RUN AUTO-WATCH ")]
            self.assertEqual(len(lines), 1, result.stdout + result.stderr)
            return lines[0]

        result = self.seat.launch("--model", "claude-opus-5-5", "--design", no_watch=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(auto_watch(result).endswith(" design=1"), auto_watch(result))
        result = self.seat.launch("--model", "claude-opus-5-5", no_watch=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(" design=", auto_watch(result))

    def test_design_launch_records_and_forwards_the_marker(self) -> None:
        result, target = self.seat.launch_watched(
            kind="ROLL", model="claude-opus-5-5", peak=950000, design=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        pid = armed_watcher_pid(result)
        self.addCleanup(end_watcher, target, pid)
        end_watcher(target, pid)
        self.assertEqual(markers(target), [],
                         "the auto-armed watcher must get --design: at 950k it writes neither marker")
        ledger = target.parent / "launch-ledger.tsv"
        fields = ledger.read_text(encoding="utf-8").strip().split("\t")
        self.assertEqual(fields[11], "design")
        sent = self.seat.cmux_log.read_text(encoding="utf-8")
        self.assertIn("Watcher scratch: ", sent)
        self.assertNotIn("--growth-warn", sent,
                         "a design seat gets no growth warning, so none is waited for")


if __name__ == "__main__":
    unittest.main()
