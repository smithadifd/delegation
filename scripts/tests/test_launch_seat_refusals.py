from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lanes" / "tests"))
from usage_engine_setup import declare_scratch_engine, install_pool_baseline  # noqa: E402
sys.path.insert(0, str(ROOT / "scripts" / "tests"))
import pytest  # noqa: E402
from test_lane_engine_identity import isolated_environment, real_engine  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _declared_engine(real_engine):
    """A non-Claude model id reaches the guard's engine: every launch under test inherits
    the sandbox declaration (and the example pool baseline) through XDG_CONFIG_HOME."""
    return real_engine

LAUNCH = ROOT / "scripts" / "launch-seat.sh"
SANDBOX_ENVELOPE = ROOT / "scripts" / "lib" / "sandbox-envelope.sh"
WAIT_REPLY = ROOT / "scripts" / "wait-reply.py"
MODEL_SELECTION = ROOT / "scripts" / "model-selection.sh"
ALLOWLIST = Path(__file__).with_name("launch-seat-refusal-allowlist.txt")
UUID = "11111111-2222-4333-8444-555555555555"
TOKEN_RE = re.compile(
    r"\b(?:refuse|retire_refuse_with_close|retire_refuse)\s+"
    r"(?:\"(?P<double>[^\"\n]*)|(?P<single>'[^'\n]*')|(?P<bare>[^\s;&|]+))"
)
TOKEN_VALUE_RE = re.compile(r"\blaunch_seat_[A-Za-z0-9_]+\b")

# scripts/model-selection.sh is sourced into launch-seat.sh and prints its own
# refusal token via `printf ... >&2`, not via launch-seat.sh's own `refuse`
# helper — TOKEN_RE/TOKEN_VALUE_RE above cannot see it (the token also has no
# launch_seat_ prefix), so an unmapped call site here is a silent hole in
# refusal-token coverage. Map each known guard call to the exact token it
# emits so the call site in launch-seat.sh still requires a fixture.
GUARD_CALL_TOKENS = {
    "model_selection_check": "gemini_pro_refused",
}
GUARD_CALL_RE = re.compile(
    r"\b(" + "|".join(re.escape(name) for name in GUARD_CALL_TOKENS) + r")\b\s"
)


@dataclass(frozen=True)
class Invocation:
    argv: list[str]
    env: dict[str, str] | None = None
    script: Path = LAUNCH
    path: str | None = None


@dataclass(frozen=True)
class Fixture:
    name: str
    build: Callable[["Harness"], Invocation]


def literal_refusals(path: Path = LAUNCH) -> dict[str, list[int]]:
    calls: dict[str, list[int]] = {}
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        record_refusal(calls, line, line_number)
    if path == LAUNCH:
        # The sandbox refusals live in the sourced envelope library; they are
        # still launch-seat.sh refusals, so they keep their fixture coverage.
        for line_number, line in enumerate(SANDBOX_ENVELOPE.read_text(encoding="utf-8").splitlines(), 1):
            record_refusal(calls, line, line_number)
    return calls


def record_refusal(calls: dict[str, list[int]], line: str, line_number: int) -> None:
    match = TOKEN_RE.search(line)
    if match is not None:
        first_argument = next(value for value in match.groupdict().values() if value is not None)
        token_match = TOKEN_VALUE_RE.search(first_argument)
        if token_match is not None:
            calls.setdefault(token_match.group(0), []).append(line_number)
            return
    guard_match = GUARD_CALL_RE.search(line)
    if guard_match is not None:
        calls.setdefault(GUARD_CALL_TOKENS[guard_match.group(1)], []).append(line_number)


def read_allowlist() -> dict[str, str]:
    allowed: dict[str, str] = {}
    for line_number, raw in enumerate(ALLOWLIST.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        token, separator, reason = line.partition("\t")
        assert separator and reason.strip(), (
            f"allowlist line {line_number} must be TOKEN<TAB>one-line reason"
        )
        assert token not in allowed, f"duplicate allowlist token: {token}"
        allowed[token] = reason.strip()
    return allowed


class Harness:
    def __init__(self) -> None:
        self.root = Path(subprocess.check_output(["mktemp", "-d"], text=True).strip())
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        self.cwd = self.root / "cwd"
        self.home.mkdir()
        self.bin.mkdir()
        self.cwd.mkdir()
        self.brief = self.root / "brief.md"
        self.brief.write_text("fixture brief\n", encoding="utf-8")
        # The pinned adapter OMP launches list sessions through; no sessions folder.
        declare_scratch_engine(self.root / "engine", self.home.resolve() / ".config")
        install_pool_baseline(self.home.resolve() / ".config")
        self.cmux_log = self.root / "cmux.log"
        self.cmux = self.bin / "cmux"
        self.pgrep = self.bin / "pgrep"
        self._write_executable(
            self.cmux,
            """#!/bin/sh
printf '%s\\n' "$*" >>"$FAKE_CMUX_LOG"
if [ "${1-}" = new-workspace ]; then printf '%s\\n' "${FAKE_CMUX_NEW_OUTPUT-workspace:42}"; fi
if [ "${1-}" = workspace ] && [ "${2-}" = list ]; then printf '%s\\n' "${FAKE_CMUX_WORKSPACES-}"; fi
if [ "${1-}" = --id-format ] && [ "${2-}" = both ] && [ "${3-}" = workspace ] && [ "${4-}" = list ]; then
  printf '%s\\n' "${FAKE_CMUX_WORKSPACES-}" |
    awk '{ for (i = 1; i <= NF; i++) if ($i ~ /^workspace:[0-9]+$/) $i = $i " " sprintf("00000000-0000-4000-8000-%012d", substr($i, 11)) } 1'
fi
if [ "${1-}" = list-pane-surfaces ]; then printf '%s\\n' "${FAKE_CMUX_SURFACES-}"; fi
if [ "${1-}" = send ]; then printf '%s' "$5" >"$FAKE_CMUX_LOG.input"; fi
if [ "${1-}" = read-screen ]; then
  if [ -n "${FAKE_CMUX_SCREEN-}" ]; then
    printf '%s\\n' "$FAKE_CMUX_SCREEN"
  elif [ "${FAKE_CMUX_KEEP_INPUT-}" = 1 ] && [ -f "$FAKE_CMUX_LOG.input" ]; then
    printf '❯ %s\\n' "$(cat "$FAKE_CMUX_LOG.input")"
  else
    printf '%s\\n' 'Working on the requested change'
  fi
fi
if [ "${1-}" = close-workspace ]; then exit "${FAKE_CMUX_CLOSE_RC-0}"; fi
exit "${FAKE_CMUX_RC-0}"
""",
        )
        self._write_executable(
            self.pgrep,
            """#!/bin/sh
[ -z "${FAKE_PGREP_OUTPUT-}" ] || printf '%s\\n' "$FAKE_PGREP_OUTPUT"
exit "${FAKE_PGREP_RC-1}"
""",
        )


        self.df = self.bin / "df"
        self._write_executable(
            self.df,
            """#!/bin/sh
# Free space is injected, never read from the runner: FAKE_DF_KB defaults to
# 100 GB available, well above the launcher's 30 GB default floor.
printf 'Filesystem 1K-blocks Used Available Capacity Mounted on\n/dev/disk 209715200 20000000 %s 10%% /\n' "${FAKE_DF_KB:-104857600}"
exit "${FAKE_DF_RC-0}"
""",
        )
    def close(self) -> None:
        shutil.rmtree(self.root)

    def _write_executable(self, path: Path, body: str) -> None:
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def base_env(self) -> dict[str, str]:
        env = os.environ.copy()
        for key in ("CLAUDE_CONFIG_DIR", "CLAUDE_SESSION_ID", "CLAUDE_TRANSCRIPT_PATH"):
            env.pop(key, None)
        env.update(
            HOME=str(self.home.resolve()),
            XDG_CONFIG_HOME=str(self.home.resolve() / ".config"),
            PATH=f"{self.bin}:{env['PATH']}",
            FAKE_CMUX_LOG=str(self.cmux_log),
            LAUNCH_SEAT_SOT_REPOS="fixture-never-shared",
            LAUNCH_SEAT_DF=str(self.df),
        )
        return env

    def run(self, invocation: Invocation) -> subprocess.CompletedProcess[str]:
        env = self.base_env()
        if invocation.env:
            env.update(invocation.env)
        if invocation.path is not None:
            env["PATH"] = invocation.path
        return subprocess.run(
            [str(invocation.script), *invocation.argv],
            cwd=self.cwd,
            env=env,
            text=True,
            capture_output=True,
            # An unsubmitted kickoff is retried twice, 6s of waiting each.
            timeout=30,
            check=False,
        )

    def launch_args(
        self,
        *,
        scratch: Path | None = None,
        kind: str = "CHART",
        harness: str = "omp",
        model: str = "openai/gpt-test",
        thinking: str | None = "high",
        cwd: Path | None = None,
        brief: Path | None = None,
        name: str = "DI10-fixture",
        dry_run: bool = True,
        no_watch: bool = True,
    ) -> list[str]:
        args = [
            "--kind", kind,
            "--harness", harness,
            "--model", model,
            "--cwd", str(cwd or self.cwd),
            "--brief", str(brief or self.brief),
            "--scratch", str(scratch or self.root / "scratch"),
            "--name", name,
            "--cmux", str(self.cmux),
            "--pgrep", str(self.pgrep),
            "--ready-timeout", "0",
            "--no-census",
        ]
        if thinking is not None:
            args.extend(["--thinking", thinking])
        if no_watch:
            args.append("--no-watch")
        if dry_run:
            args.append("--dry-run")
        return args

    def watch_args(self, scratch: Path | None = None) -> tuple[list[str], Path]:
        target = scratch or self.root / "watch"
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(WAIT_REPLY, target / "wait-reply.py")
        return (
            [
                "watch", "--scratch", str(target), "--timeout-min", "1",
                "--poll-interval", "1", "--session-id", UUID,
                "--label", "DI10-watch", "--harness", "claude",
                "--model", "claude-opus-5",
            ],
            target,
        )

    def transcript(self, *, fresh: bool = False) -> Path:
        path = self.root / f"{UUID}.jsonl"
        path.write_text(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"role": "assistant", "usage": {"input_tokens": 1000}},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        if not fresh:
            old = time.time() - 900
            os.utime(path, (old, old))
        return path

    def git_repo(self, name: str = "source-repo") -> Path:
        repo = self.root / name
        repo.mkdir()
        subprocess.run(
            ["git", "init", "-q", str(repo)],
            env=self.base_env(),
            check=True,
            capture_output=True,
            text=True,
        )
        return repo

    def copied_launcher(self) -> Path:
        scripts = self.root / "isolated" / "scripts"
        scripts.mkdir(parents=True)
        target = scripts / "launch-seat.sh"
        shutil.copy2(LAUNCH, target)
        shutil.copy2(WAIT_REPLY, scripts / "wait-reply.py")
        # launch-seat.sh sources this unconditionally (gemini_pro_refused's
        # model_selection_check guard), same as wait-reply.py above — an
        # isolated copy without it fails at the source line before any of
        # the scenarios below get a chance to run.
        shutil.copy2(MODEL_SELECTION, scripts / "model-selection.sh")
        shutil.copy2(MODEL_SELECTION.with_name("model-identity.sh"), scripts / "model-identity.sh")
        shutil.copy2(MODEL_SELECTION.with_name("cmux-calls.sh"), scripts / "cmux-calls.sh")
        for name in ("lane_engine_identity.py", "lane_engine.py"):
            shutil.copy2(MODEL_SELECTION.with_name(name), scripts / name)
        (scripts / "lib").mkdir()
        shutil.copy2(SANDBOX_ENVELOPE, scripts / "lib" / "sandbox-envelope.sh")
        table = self.root / "isolated" / "skills" / "_lib" / "model-windows.tsv"
        table.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "skills" / "_lib" / "model-windows.tsv", table)
        shutil.copy2(ROOT / "skills" / "_lib" / "overrides.py", table.parent / "overrides.py")
        # Every launch reads its brief through launch_rows.py (the ROWS line),
        # so the isolated tree carries it, and nothing else from skills/launch-seat.
        rows_helper = self.root / "isolated" / "skills" / "launch-seat" / "launch_rows.py"
        rows_helper.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "skills" / "launch-seat" / "launch_rows.py", rows_helper)
        return target

    def prepare_retire(
        self,
        *,
        successor: bool = True,
        ack: bool = True,
        watch: bool = True,
        fresh: bool = False,
    ) -> tuple[Path, Path]:
        scratch = self.root / "retire"
        watcher = scratch / "watch-target"
        watcher.mkdir(parents=True)
        transcript = self.transcript(fresh=fresh)
        stat = transcript.stat()
        target_ledger = "\t".join(
            ["2026-09-25T00:00:00Z", "ROLL", "claude", "model/test", "high",
             str(self.cwd), str(self.brief), "workspace:501", "7001", "launched",
             "-", "-"]
        )
        ledger_rows = [target_ledger]
        lifecycle_rows = [
            "\t".join(
                ["2026-09-25T00:00:00Z", "launch", "target", "claude", str(self.cwd),
                 "workspace:501", "-", "7001", "workspace", "-",
                 "00000000-0000-4000-8000-000000000501", "-", "-"]
            )
        ]
        if watch:
            lifecycle_rows.append(
                "\t".join(
                    ["2026-09-25T00:00:00Z", "watch", "target", "claude", str(self.cwd),
                     "-", UUID, "999999", str(watcher), "-", "-", str(stat.st_dev),
                     str(stat.st_ino)]
                )
            )
        if successor:
            ledger_rows.append(
                "\t".join(
                    ["2026-09-25T00:00:01Z", "continuation", "claude", "model/test", "high",
                     str(self.cwd), str(self.brief), "workspace:502", "7002", "launched",
                     "-", "-"]
                )
            )
            lifecycle_rows.append(
                "\t".join(
                    ["2026-09-25T00:00:01Z", "launch", "successor", "claude", str(self.cwd),
                     "workspace:502", "-", "7002", "workspace", "-", "-", "-", "-"]
                )
            )
        if ack:
            lifecycle_rows.append(
                "\t".join(
                    ["2026-09-25T00:00:02Z", "ack", "target", "-", "-", "-", "-", "-",
                     "-", "-", "successor", "-", "-"]
                )
            )
        (scratch / "launch-ledger.tsv").write_text("\n".join(ledger_rows) + "\n", encoding="utf-8")
        (scratch / "seat-lifecycle.tsv").write_text("\n".join(lifecycle_rows) + "\n", encoding="utf-8")
        return scratch, transcript


def fixture_sandbox_codex_missing(h: Harness) -> Invocation:
    # A PATH holding only the tools the launcher needs, so `codex` is absent
    # regardless of what the developer machine has installed.
    tools = h.root / "tools-only"
    tools.mkdir()
    for name in ("bash", "git", "python3", "sed", "awk", "cat", "cp", "mkdir", "touch",
                 "tr", "dirname", "basename", "env", "date", "stat", "ls", "rm", "mv",
                 "readlink", "grep", "head", "sort", "wc", "uname", "cmp", "find"):
        found = shutil.which(name)
        if found is not None:
            (tools / name).symlink_to(found)
    repo = h.git_repo("trusted-repo")
    (h.home / ".claude.json").write_text(
        json.dumps({"projects": {str(repo.resolve()): {"hasTrustDialogAccepted": True}}}),
        encoding="utf-8",
    )
    # A linked worktree: launching from the main checkout would make the slug
    # dir contain the memory dir, which is refused.
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], env=h.base_env(),
                   check=True, capture_output=True, text=True)
    worktree = h.root / "trusted-wt"
    subprocess.run([*git, "worktree", "add", "-q", "-b", "wt", str(worktree)], env=h.base_env(),
                   check=True, capture_output=True, text=True)
    args = h.launch_args(cwd=worktree, harness="claude", model="claude-opus-5-5", thinking=None, dry_run=False)
    return Invocation(args + ["--sandbox"], path=f"{h.bin}:{tools}")


def fixture_sandbox_untracked_trusted(h: Harness) -> Invocation:
    (h.home / ".claude.json").write_text(json.dumps({"projects": {
        str(h.cwd.resolve()): {"hasTrustDialogAccepted": True}}}), encoding="utf-8")
    args = h.launch_args(harness="claude", model="claude-opus-5-5", thinking=None)
    return Invocation(args + ["--sandbox"])


def fixture_trust_missing(h: Harness) -> Invocation:
    return Invocation(h.launch_args(harness="claude", model="claude-opus-5-5",
                                    thinking=None, dry_run=False))


def fixture_sandbox_forbidden_root(h: Harness) -> Invocation:
    claude_dir = h.home / ".claude"
    subprocess.run(["git", "init", "-q", str(claude_dir)], env=h.base_env(), check=True,
                   capture_output=True, text=True)
    (h.home / ".claude.json").write_text(
        json.dumps({"projects": {str(claude_dir.resolve()): {"hasTrustDialogAccepted": True}}}),
        encoding="utf-8",
    )
    args = h.launch_args(cwd=claude_dir, harness="claude", model="claude-opus-5-5", thinking=None)
    return Invocation(args + ["--sandbox"])


def fixture_transcript_missing(h: Harness) -> Invocation:
    repo = h.git_repo("transcript-repo")
    (h.home / ".claude.json").write_text(
        json.dumps({"projects": {str(repo.resolve()): {"hasTrustDialogAccepted": True}}}),
        encoding="utf-8",
    )
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], env=h.base_env(),
                   check=True, capture_output=True, text=True)
    worktree = h.root / "transcript-wt"
    subprocess.run([*git, "worktree", "add", "-q", "-b", "wt", str(worktree)], env=h.base_env(),
                   check=True, capture_output=True, text=True)
    h._write_executable(h.bin / "codex", "#!/bin/sh\nexit 0\n")
    pgrep_state = h.root / "pgrep-state"
    h._write_executable(
        h.pgrep,
        """#!/bin/sh
if [ -e "$FAKE_PGREP_STATE" ]; then
  printf '4242\\n'
else
  : >"$FAKE_PGREP_STATE"
fi
""",
    )
    notifier = h.bin / "notify-owner"
    h._write_executable(notifier, "#!/bin/sh\nexit 0\n")
    args = h.launch_args(
        cwd=worktree,
        harness="claude",
        model="claude-opus-5-5",
        thinking=None,
        dry_run=False,
    )
    return Invocation(
        args + ["--sandbox", "--transcript-timeout", "1"],
        env={
            "FAKE_PGREP_STATE": str(pgrep_state),
            "LAUNCH_SEAT_NEEDS_ANDREW": str(notifier),
        },
    )


def launch_fixture(name: str, mutate: Callable[[Harness, list[str]], list[str]]) -> Fixture:
    def build(harness: Harness) -> Invocation:
        return Invocation(mutate(harness, harness.launch_args()))

    return Fixture(name, build)

def fixture_director(harness: Harness, shape: str) -> Invocation:
    args = harness.launch_args(
        kind="DIRECTOR",
        harness="claude",
        model="claude-opus-5-5",
        thinking=None,
    )
    if shape == "mode-required":
        return Invocation(args)
    if shape == "mode-invalid":
        return Invocation(args + ["--mode", "automatic"])
    if shape == "mode-kind-invalid":
        return Invocation(harness.launch_args() + ["--mode", "attended"])
    if shape == "mandate-kind-invalid":
        return Invocation(
            harness.launch_args() + ["--mandate", str(harness.root / "mandate.md")]
        )
    if shape == "mandate-mode-invalid":
        return Invocation(
            args
            + [
                "--mode",
                "attended",
                "--mandate",
                str(harness.root / "mandate.md"),
            ]
        )
    if shape == "mandate-missing":
        return Invocation(args + ["--mode", "unattended"])
    if shape == "mandate-unreadable":
        return Invocation(
            args + ["--mode", "unattended", "--mandate", str(harness.root / "missing.md")]
        )

    sections = [
        "Stop condition",
        "Pools and floors",
        "Freezes",
        "Escalation",
        "Contingencies",
    ]
    mandate = harness.root / "mandate.md"
    lines = []
    for heading in sections:
        if shape == "heading-missing" and heading == "Freezes":
            continue
        lines.append(f"### {heading}")
        if shape == "section-empty" and heading == "Escalation":
            lines.extend(["", "<!-- empty -->"])
        else:
            lines.append("filled")
    if shape == "heading-duplicate":
        lines.extend(["### Freezes", "filled again"])
    mandate.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Invocation(args + ["--mode", "unattended", "--mandate", str(mandate)])


def fixture_continuation_predecessor(
    h: Harness, shape: str, *, harness: str = "omp"
) -> Invocation:
    """A continuation whose packet names seat `pred`, with the predecessor's
    launch recorded (or not) in the scratch as `shape` asks."""
    scratch = h.root / "scratch"
    scratch.mkdir()
    packet = scratch / "handoff-pred.txt"
    packet.write_text("continuation packet\n", encoding="utf-8")

    def seed(kind: str, pid: int) -> None:
        workspace = f"workspace:{pid}"
        lifecycle = ["2026-11-02T00:00:00Z", "launch", "pred", harness, str(h.cwd),
                     workspace, "-", str(pid), "workspace", "-", "-", "-", "-"]
        ledger = ["2026-11-02T00:00:00Z", kind, harness, "openai/gpt-test", "high",
                  str(h.cwd), str(h.brief), workspace, str(pid), "launched", "-", "-"]
        with (scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as fh:
            fh.write("\t".join(lifecycle) + "\n")
        with (scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as fh:
            fh.write("\t".join(ledger) + "\n")

    if shape == "ambiguous":
        seed("ROLL", 7001)
        seed("ROLL", 7002)
    elif shape == "kind-unknown":
        seed("PILOT", 7001)
    elif shape == "malformed":
        seed("ROLL", 7001)
        with (scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as fh:
            fh.write("too\tfew\tcolumns\n")
    elif shape == "foreign":
        # The right name, but outside the launch scratch.
        seed("ROLL", 7001)
        packet = h.root / "handoff-pred.txt"
        packet.write_text("foreign packet\n", encoding="utf-8")
    elif shape == "roll":
        seed("ROLL", 7001)
    elif shape != "missing":
        raise AssertionError(shape)
    if harness == "claude":
        return Invocation(h.launch_args(
            kind="continuation", harness="claude", model="claude-opus-5-5",
            thinking=None, brief=packet, scratch=scratch,
        ))
    return Invocation(h.launch_args(kind="continuation", brief=packet, scratch=scratch))


def replace_option(args: list[str], option: str, value: str) -> list[str]:
    changed = list(args)
    changed[changed.index(option) + 1] = value
    return changed


def remove_option(args: list[str], option: str) -> list[str]:
    changed = list(args)
    index = changed.index(option)
    del changed[index:index + 2]
    return changed


def simple(argv: list[str], *, env: dict[str, str] | None = None) -> Callable[[Harness], Invocation]:
    return lambda _harness: Invocation(list(argv), env=env)


def fixture_extract_spec_invalid(h: Harness) -> Invocation:
    spec = h.root / "invalid.tsv"
    spec.write_text("not-five-fields\n", encoding="utf-8")
    return Invocation(["extract", "--spec", str(spec), "--scratch", str(h.root / "extract")])


def fixture_extract_range_missing(h: Harness) -> Invocation:
    spec = h.root / "range.tsv"
    spec.write_text(f"origin\t{h.root / 'missing'}\t1\t1\tdigest\n", encoding="utf-8")
    return Invocation(["extract", "--spec", str(spec), "--scratch", str(h.root / "extract")])


def fixture_extract_exists(h: Harness) -> Invocation:
    source = h.root / "source.md"
    source.write_text("line\n", encoding="utf-8")
    spec = h.root / "extract.tsv"
    spec.write_text(f"origin\t{source}\t1\t1\tdigest\n", encoding="utf-8")
    scratch = h.root / "extract"
    (scratch / "gh-state").mkdir(parents=True)
    (scratch / "gh-state" / "origin.md").write_text("different\n", encoding="utf-8")
    return Invocation(["extract", "--spec", str(spec), "--scratch", str(scratch)])


def fixture_extract_scratch_unsafe(h: Harness) -> Invocation:
    spec = h.root / "empty.tsv"
    spec.write_text("", encoding="utf-8")
    return Invocation(["extract", "--spec", str(spec), "--scratch", str(h.home)])


def fixture_sha256_unavailable(h: Harness) -> Invocation:
    source = h.root / "source.md"
    source.write_text("line\n", encoding="utf-8")
    spec = h.root / "hash.tsv"
    spec.write_text(f"origin\t{source}\t1\t1\tdigest\n", encoding="utf-8")
    launcher = h.copied_launcher()
    isolated_bin = h.root / "hash-bin"
    isolated_bin.mkdir()
    for command in ("bash", "dirname", "python3", "mkdir", "awk", "mktemp", "date"):
        found = shutil.which(command)
        assert found is not None
        (isolated_bin / command).symlink_to(found)
    return Invocation(
        ["extract", "--spec", str(spec), "--scratch", str(h.root / "hash-out")],
        script=launcher,
        path=str(isolated_bin),
    )


def fixture_watch(h: Harness, change: Callable[[list[str], Path], tuple[list[str], dict[str, str] | None]]) -> Invocation:
    args, scratch = h.watch_args()
    changed, env = change(args, scratch)
    return Invocation(changed, env=env)

def fixture_transcript_wait(h: Harness, value: str) -> Invocation:
    args, scratch = h.watch_args()
    (scratch / "done.txt").write_text("DONE fixture\n", encoding="utf-8")
    return Invocation(
        args,
        env={
            "CLAUDE_TRANSCRIPT_PATH": str(h.transcript()),
            "LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": value,
        },
    )


def fixture_excessive_transcript_wait(h: Harness) -> Invocation:
    return fixture_transcript_wait(h, "100000")


def fixture_context_helper_missing(h: Harness) -> Invocation:
    args, _scratch = h.watch_args()
    return Invocation(args, script=h.copied_launcher())

def fixture_context_unavailable(h: Harness) -> Invocation:
    args, _scratch = h.watch_args()
    transcript = h.root / f"{UUID}.jsonl"
    transcript.write_text("{}\n", encoding="utf-8")
    return Invocation(
        args,
        env={
            "CLAUDE_TRANSCRIPT_PATH": str(transcript),
            "LAUNCH_SEAT_BIRTH_GRACE_SECONDS": "1",
        },
    )


def fixture_directive_helper_missing(h: Harness) -> Invocation:
    # copied_launcher() ships an isolated scripts/launch-seat.sh whose
    # skills/launch-seat holds only launch_rows.py, so burn_directive.py is absent under
    # the isolated harness root — the same shape fixture_context_helper_missing
    # uses for the watch-side context helper.
    return Invocation(h.launch_args(), script=h.copied_launcher())


def fixture_seat_helper_missing(h: Harness) -> Invocation:
    # copied_launcher() ships wait-reply.py but not seat-log.sh / seat-ping.sh,
    # so a ROLL launch from it cannot install log.sh and ping.sh into its scratch.
    return Invocation(h.launch_args(kind="ROLL"), script=h.copied_launcher())


def fixture_directive_snapshot_failed(h: Harness) -> Invocation:
    # A helper that exits non-zero with no stderr at all is the only way to
    # reach the bare fallback token: every named DirectiveRefusal the real
    # burn_directive.py raises prints its own token to stderr first.
    launcher = h.copied_launcher()
    helper_dir = launcher.parent.parent / "skills" / "launch-seat"
    helper_dir.mkdir(parents=True, exist_ok=True)
    (helper_dir / "burn_directive.py").write_text(
        "import sys\nsys.exit(1)\n", encoding="utf-8"
    )
    return Invocation(h.launch_args(), script=launcher)


def fixture_pool_directive(h: Harness) -> Invocation:
    args, scratch = h.watch_args()
    (scratch / "provider-pool-board.tsv").write_text("directive\tprovider\tmodel\n", encoding="utf-8")
    transcript = h.transcript()
    return Invocation(args, env={"CLAUDE_TRANSCRIPT_PATH": str(transcript)})


def fixture_name_reused(h: Harness) -> Invocation:
    scratch = h.root / "reused"
    scratch.mkdir()
    (scratch / "launch-ledger.tsv").write_text(
        "\t".join(
            ["2026-09-25T00:00:00Z", "CHART", "omp", "openai/gpt-test", "high",
             str(h.cwd), str(h.brief), "workspace:42", "42", "launched", "-", "-"]
        ) + "\n",
        encoding="utf-8",
    )
    (scratch / "seat-lifecycle.tsv").write_text(
        "\t".join(
            ["2026-09-25T00:00:00Z", "launch", "DI10-fixture", "omp", str(h.cwd),
             "workspace:42", "-", "42", "workspace", "-", "-", "-", "30"]
        ) + "\n",
        encoding="utf-8",
    )
    return Invocation(h.launch_args(scratch=scratch, dry_run=False))


def fixture_watch_unarmed(h: Harness) -> Invocation:
    scratch = h.root / "watch-unarmed"
    (scratch / "watch-DI10-fixture").mkdir(parents=True)
    return Invocation(h.launch_args(scratch=scratch, dry_run=False, no_watch=False))


def fixture_session_ambiguous(h: Harness) -> Invocation:
    (h.home / ".claude.json").write_text(
        json.dumps({"projects": {str(h.cwd.resolve()): {"hasTrustDialogAccepted": True}}}),
        encoding="utf-8",
    )
    # Nothing runs before the start line; afterwards two processes both carry
    # the session id this launch put on that line.
    h._write_executable(
        h.pgrep,
        """#!/bin/sh
if [ -e "$FAKE_PGREP_STATE" ]; then
  printf '4242\\n4343\\n'
else
  : >"$FAKE_PGREP_STATE"
fi
""",
    )
    ps = h.bin / "fake-ps"
    h._write_executable(
        ps,
        """#!/bin/sh
case "$*" in
  *command=*)
    id=$(grep -o -- '--session-id [0-9a-f-]*' "$FAKE_CMUX_LOG" | head -n 1 | cut -d ' ' -f 2)
    printf 'claude --model claude-opus-5-5 --session-id %s\\n' "$id" ;;
esac
exit 0
""",
    )
    args = h.launch_args(
        harness="claude", model="claude-opus-5-5", thinking=None,
        dry_run=False, no_watch=False,
    )
    return Invocation(
        args,
        env={"FAKE_PGREP_STATE": str(h.root / "pgrep-state"), "LAUNCH_SEAT_PS": str(ps)},
    )


def dead_ps(h: Harness) -> str:
    """A ps that finds no process, for fixtures whose recorded seat pid has exited.

    Left to the real ps, the launcher asks about whichever unrelated process
    holds that fixed pid (4242, 7001) on the machine running the suite.
    """
    path = h.bin / "dead-ps"
    h._write_executable(path, "#!/bin/sh\nexit 1\n")
    return str(path)


def fixture_watch_unarmed_workspace_leftover(h: Harness) -> Invocation:
    return Invocation(
        h.launch_args(
            scratch=h.root / "watch-unarmed-leftover",
            dry_run=False,
            no_watch=False,
        ),
        env={
            "FAKE_CMUX_CLOSE_RC": "1",
            "FAKE_PGREP_OUTPUT": "4242",
            "LAUNCH_SEAT_PS": dead_ps(h),
        },
    )


def fixture_shared_clone(h: Harness) -> Invocation:
    repo = h.git_repo("shared-fixture")
    args = h.launch_args(cwd=repo)
    return Invocation(args, env={"LAUNCH_SEAT_SOT_REPOS": repo.name})


def fixture_worktree(h: Harness, shape: str) -> Invocation:
    repo = h.git_repo()
    args = h.launch_args()
    args = remove_option(args, "--cwd")
    if shape == "invalid":
        spec = str(repo)
    elif shape == "missing-repo":
        spec = f"{h.root / 'absent'}:{h.root / 'outside'}"
    elif shape == "relative":
        spec = f"{repo}:relative-destination"
    elif shape == "inside":
        spec = f"{repo}:{repo / 'inside'}"
    elif shape == "origin":
        spec = f"{repo}:{h.root / 'outside'}"
    elif shape == "existing":
        destination = h.root / "outside"
        destination.mkdir()
        tracked = repo / "tracked.txt"
        tracked.write_text("fixture\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", tracked.name], check=True)
        subprocess.run(
            [
                "git", "-C", str(repo),
                "-c", "user.name=Fixture",
                "-c", "user.email=fixture@example.invalid",
                "commit", "-q", "-m", "fixture",
            ],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "update-ref", "refs/remotes/origin/main", "HEAD"],
            check=True,
        )
        spec = f"{repo}:{destination}"
    else:
        raise AssertionError(shape)
    args.extend(["--worktree", spec])
    return Invocation(args)


def fixture_retire(h: Harness, shape: str) -> Invocation:
    if shape == "missing-ledgers":
        scratch = h.root / "missing-ledgers"
        scratch.mkdir()
        return Invocation(["retire", "target", "--scratch", str(scratch), "--cmux", str(h.cmux)])
    if shape == "missing-successor":
        scratch, transcript = h.prepare_retire(successor=False, ack=False)
    elif shape == "successor-scratch-mismatch":
        scratch, transcript = h.prepare_retire(successor=False, ack=True)
        watch_succ = scratch / "watch-successor"
        watch_succ.mkdir()
        (watch_succ / "launch-ledger.tsv").write_text("", encoding="utf-8")
        (watch_succ / "seat-lifecycle.tsv").write_text("", encoding="utf-8")
        (scratch / "successor-scratch-successor").write_text(
            str(watch_succ.resolve()) + "\n", encoding="utf-8"
        )
    elif shape == "missing-transcript":
        scratch, transcript = h.prepare_retire()
        transcript.unlink()
    elif shape == "live-writing":
        scratch, transcript = h.prepare_retire()
        h._write_executable(
            h.bin / "sleep",
            '#!/bin/sh\nprintf "%s\\n" "{\\"type\\":\\"progress\\"}" >>"$RETIRE_SETTLE_MUTATE"\n',
        )
    elif shape == "no-ack":
        scratch, transcript = h.prepare_retire(ack=False)
    else:
        scratch, transcript = h.prepare_retire()
    lifecycle = scratch / "seat-lifecycle.tsv"
    if shape == "torn":
        with (scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as stream:
            stream.write("bad\trow\n")
    elif shape == "ambiguous":
        first = lifecycle.read_text(encoding="utf-8").splitlines()[0]
        lifecycle.write_text(lifecycle.read_text(encoding="utf-8") + first + "\n", encoding="utf-8")
    elif shape == "stale":
        rows = lifecycle.read_text(encoding="utf-8").splitlines()
        fields = rows[1].split("\t")
        fields[12] = str(int(fields[12]) + 1)
        rows[1] = "\t".join(fields)
        lifecycle.write_text("\n".join(rows) + "\n", encoding="utf-8")
    env = {
        "CLAUDE_TRANSCRIPT_PATH": str(transcript),
        "FAKE_CMUX_WORKSPACES": "workspace:999 other" if shape == "unresolved" else "workspace:501 target\nworkspace:502 successor",
        "LAUNCH_SEAT_PS": dead_ps(h),
    }
    if shape == "live-writing":
        env["RETIRE_SETTLE_MUTATE"] = str(transcript)
    args = ["retire", "target", "--scratch", str(scratch), "--cmux", str(h.cmux)]
    if shape == "no-successor-inapplicable":
        # The default fixture records an ack and a successor launch, so the
        # flag is refused before done.txt is read.
        args.append("--no-successor")
    return Invocation(args, env=env)




def fixture_retire_stale_early(h: Harness) -> Invocation:
    scratch, _transcript = h.prepare_retire()
    (scratch / "launch-ledger.tsv").write_text(
        (scratch / "launch-ledger.tsv").read_text(encoding="utf-8").replace("workspace:501", "workspace:599", 1),
        encoding="utf-8",
    )
    return Invocation(["retire", "target", "--scratch", str(scratch), "--cmux", str(h.cmux)])


def fixture_sha_or_context(name: str, function: Callable[[Harness], Invocation]) -> Fixture:
    return Fixture(name, function)


def fixture_work_kind(h: Harness, shape: str) -> Invocation:
    if shape == "undeclared":
        return Invocation(h.launch_args() + ["--work-kind", "deployment"])
    if shape == "config-invalid":
        return Invocation(
            h.launch_args() + ["--work-kind", "docs", "--pool-config", str(h.root / "absent.json")]
        )
    if shape == "config-without-kind":
        override = h.root / "unused-pool-config.json"
        override.write_text('{"version": 1}\n', encoding="utf-8")
        return Invocation(h.launch_args() + ["--pool-config", str(override)])
    if shape == "no-drivable":
        override = h.root / "claude-only-pool-config.json"
        override.write_text(
            json.dumps({"version": 1, "work_kinds": [
                {"id": "claude_only", "models": ["claude-sonnet-5-5"]}]}),
            encoding="utf-8",
        )
        # The registry must qualify the pool's model for the job, or it refuses
        # before the drivability check this fixture exists to reach.
        record = {
            "id": "claude-sonnet-5-5", "family": "anthropic", "provider": "anthropic",
            "billing": "quota",
            "data_use": {"decision": None, "source": "test", "as_of": "2026-10-23"},
            "jobs": {}, "cards": [],
        }
        record["jobs"]["claude_only"] = {"status": "qualified", "as_of": "2026-10-23", "card": None}
        config_home = h.home / ".config"
        overlay = config_home / "claude-toolkit" / "model-registry-defaults.json"
        overlay.parent.mkdir(parents=True, exist_ok=True)
        overlay.write_text(json.dumps({"version": 1, "models": [record]}), encoding="utf-8")
        return Invocation(
            h.launch_args() + ["--work-kind", "claude_only", "--pool-config", str(override)],
            env={"XDG_CONFIG_HOME": str(config_home)},
        )
    if shape == "unqualified":
        override = h.root / "unqualified-pool-config.json"
        override.write_text(
            json.dumps({"version": 1, "work_kinds": [
                {"id": "unqualified_kind", "models": ["claude-sonnet-5-5"]}]}),
            encoding="utf-8",
        )
        # No registry record carries this job for the pool's model, so the
        # registry qualifies none of the eligible models.
        baseline = h.home / ".config" / "claude-toolkit" / "model-registry-defaults.json"
        baseline.parent.mkdir(parents=True, exist_ok=True)
        baseline.write_text('{"version":1,"models":[]}', encoding="utf-8")
        return Invocation(
            h.launch_args() + ["--work-kind", "unqualified_kind", "--pool-config", str(override)],
            env={"XDG_CONFIG_HOME": str(h.home / ".config")},
        )
    if shape == "unresolved":
        # copied_launcher() ships no work_kind_model.py beside the launcher.
        return Invocation(h.launch_args() + ["--work-kind", "hard_build"], script=h.copied_launcher())
    raise AssertionError(shape)


def fixture_mcp_json(harness: Harness) -> Invocation:
    (harness.cwd / ".mcp.json").write_text("{}\n", encoding="utf-8")
    return Invocation(harness.launch_args(dry_run=False))


def fixture_kickoff_unsubmitted(harness: Harness) -> Invocation:
    catalog = _write_catalog(
        harness,
        [{"selector": "openai/gpt-test", "contextWindow": 200000}],
    )
    return Invocation(
        harness.launch_args(dry_run=False, no_watch=False),
        env={
            "FAKE_CMUX_SURFACES": "surface:42",
            "FAKE_PGREP_OUTPUT": "4242",
            "FAKE_PGREP_RC": "0",
            "FAKE_CMUX_KEEP_INPUT": "1",
            "LAUNCH_SEAT_OMP_CATALOG": str(catalog),
        },
    )


def fixture_kickoff_blocked_by_prompt(harness: Harness) -> Invocation:
    invocation = fixture_kickoff_unsubmitted(harness)
    invocation.env.pop("FAKE_CMUX_KEEP_INPUT")
    invocation.env["FAKE_CMUX_SCREEN"] = "Do you want to proceed?"
    return invocation

def fixture_unattended(h: Harness, shape: str, *, dry_run: bool = True) -> Invocation:
    claude = dict(
        kind="ROLL", harness="claude", model="claude-opus-5-5", thinking=None,
        dry_run=dry_run, no_watch=False,
    )
    if shape == "omp":
        return Invocation(h.launch_args(dry_run=dry_run, no_watch=False) + ["--unattended"])
    if shape == "no-watch":
        return Invocation(h.launch_args(**{**claude, "no_watch": True}) + ["--unattended"])
    if shape in ("MERGE", "SWEEP"):
        return Invocation(h.launch_args(**{**claude, "kind": shape}) + ["--unattended"])
    if shape == "director-no-watch":
        # A complete mandate, so only the missing watcher can refuse.
        invocation = fixture_director(h, "complete")
        argv = [arg for arg in invocation.argv if arg != "--dry-run"]
        return Invocation(argv + ([] if not dry_run else ["--dry-run"]))
    if shape == "attended-director":
        return Invocation(
            h.launch_args(**{**claude, "kind": "DIRECTOR"}) + ["--mode", "attended", "--unattended"]
        )
    raise AssertionError(shape)


UNATTENDED_REFUSALS = {
    "launch_seat_unattended_harness_invalid": ("omp",),
    "launch_seat_unattended_watch_missing": ("no-watch", "MERGE", "SWEEP", "director-no-watch"),
    "launch_seat_unattended_mode_invalid": ("attended-director",),
}


FIXTURES: dict[str, Fixture] = {
    "gemini_pro_refused": launch_fixture(
        "gemini-pro-model-selection-guard",
        lambda _h, a: replace_option(a, "--model", "google-antigravity/gemini-3.1-pro"),
    ),
    "launch_seat_argument_invalid": launch_fixture("option-like-model", lambda _h, a: replace_option(a, "--model", "-r")),
    "launch_seat_argument_missing": Fixture("missing-option-value", simple(["--kind"])),
    "launch_seat_argument_unknown": Fixture("unknown-relay-option", simple(["relay", "--unknown"])),
    "launch_seat_birth_grace_seconds_invalid": Fixture(
        "noninteger-birth-grace",
        lambda h: fixture_watch(h, lambda a, _s: (a, {"LAUNCH_SEAT_BIRTH_GRACE_SECONDS": "bad"})),
    ),
    "launch_seat_brief_missing": launch_fixture("missing-brief", lambda h, a: replace_option(a, "--brief", str(h.root / "missing"))),
    "launch_seat_claude_settings_invalid": Fixture(
        "claude-settings-neither-on-nor-off",
        lambda h: Invocation(h.launch_args(), env={"LAUNCH_SEAT_CLAUDE_SETTINGS": "yes"}),
    ),
    "launch_seat_context_helper_missing": Fixture("isolated-launcher-without-helper", fixture_context_helper_missing),
    "launch_seat_context_unavailable": Fixture("unmeasurable-transcript", fixture_context_unavailable),
    "launch_seat_transcript_unavailable": Fixture(
        "missing-transcript-in-named-cwd",
        lambda h: fixture_watch(
            h,
            lambda a, _s: (
                [*a, "--cwd", str(h.cwd)],
                {"LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": "1"},
            ),
        ),
    ),
    "launch_seat_watch_cwd_required": Fixture(
        "no-cwd-and-no-transcript-by-session-id",
        lambda h: fixture_watch(
            h,
            lambda a, _s: (
                a,
                {"LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": "60"},
            ),
        ),
    ),
    "launch_seat_transcript_wait_seconds_invalid": Fixture(
        "excessive-transcript-wait",
        fixture_excessive_transcript_wait,
    ),
    "launch_seat_continuation_brief_invalid": launch_fixture("invalid-continuation-brief", lambda _h, a: replace_option(a, "--kind", "continuation")),
    "launch_seat_continuation_predecessor_missing": Fixture(
        "continuation-without-predecessor-launch-row",
        lambda h: fixture_continuation_predecessor(h, "missing"),
    ),
    "launch_seat_continuation_predecessor_ambiguous": Fixture(
        "continuation-with-two-predecessor-launch-rows",
        lambda h: fixture_continuation_predecessor(h, "ambiguous"),
    ),
    "launch_seat_continuation_predecessor_kind_unknown": Fixture(
        "continuation-of-unknown-kind",
        lambda h: fixture_continuation_predecessor(h, "kind-unknown"),
    ),
    "launch_seat_continuation_packet_foreign": Fixture(
        "continuation-packet-outside-the-scratch",
        lambda h: fixture_continuation_predecessor(h, "foreign"),
    ),
    "launch_seat_continuation_ledger_malformed": Fixture(
        "continuation-with-malformed-ledger",
        lambda h: fixture_continuation_predecessor(h, "malformed"),
    ),
    "launch_seat_cwd_conflict": Fixture(
        "cwd-and-worktree",
        lambda h: Invocation(h.launch_args() + ["--worktree", f"{h.cwd}:{h.root / 'other'}"]),
    ),
    "launch_seat_cwd_missing": Fixture(
        "missing-cwd-option",
        lambda h: Invocation(remove_option(h.launch_args(), "--cwd")),
    ),
    "launch_seat_directive_failed": Fixture("directive-helper-exits-silently", fixture_directive_snapshot_failed),
    "launch_seat_director_mandate_heading_duplicate": Fixture(
        "director-mandate-heading-duplicate",
        lambda h: fixture_director(h, "heading-duplicate"),
    ),
    "launch_seat_director_mandate_heading_missing": Fixture(
        "director-mandate-heading-missing",
        lambda h: fixture_director(h, "heading-missing"),
    ),
    "launch_seat_director_mandate_kind_invalid": Fixture(
        "director-mandate-on-chart",
        lambda h: fixture_director(h, "mandate-kind-invalid"),
    ),
    "launch_seat_director_mandate_missing": Fixture(
        "director-mandate-missing",
        lambda h: fixture_director(h, "mandate-missing"),
    ),
    "launch_seat_director_mandate_mode_invalid": Fixture(
        "director-mandate-in-attended-mode",
        lambda h: fixture_director(h, "mandate-mode-invalid"),
    ),
    "launch_seat_director_mandate_section_empty": Fixture(
        "director-mandate-section-empty",
        lambda h: fixture_director(h, "section-empty"),
    ),
    "launch_seat_director_mandate_unreadable": Fixture(
        "director-mandate-unreadable",
        lambda h: fixture_director(h, "mandate-unreadable"),
    ),
    "launch_seat_director_mode_invalid": Fixture(
        "director-mode-invalid",
        lambda h: fixture_director(h, "mode-invalid"),
    ),
    "launch_seat_director_mode_kind_invalid": Fixture(
        "director-mode-on-chart",
        lambda h: fixture_director(h, "mode-kind-invalid"),
    ),
    "launch_seat_director_mode_required": Fixture(
        "director-mode-required",
        lambda h: fixture_director(h, "mode-required"),
    ),
    "launch_seat_directive_helper_missing": Fixture("isolated-launcher-without-directive-helper", fixture_directive_helper_missing),
    "launch_seat_seat_helper_missing": Fixture("isolated-launcher-without-log-and-ping-helpers", fixture_seat_helper_missing),
    "launch_seat_drain_tokens_invalid": Fixture(
        "noninteger-drain",
        lambda h: fixture_watch(h, lambda a, _s: (a, {"LAUNCH_SEAT_DRAIN_TOKENS": "bad"})),
    ),
    "launch_seat_effort_harness_invalid": Fixture(
        "effort-on-omp", lambda h: Invocation(h.launch_args() + ["--effort", "high"])
    ),
    "launch_seat_effort_invalid": launch_fixture(
        "invalid-claude-effort",
        lambda _h, a: remove_option(
            replace_option(
                replace_option(a + ["--effort", "bogus"], "--harness", "claude"),
                "--model",
                "claude-opus-5-5",
            ),
            "--thinking",
        ),
    ),
    "launch_seat_extract_exists_differing": Fixture("existing-different-extract", fixture_extract_exists),
    "launch_seat_extract_range_missing": Fixture("missing-extract-source", fixture_extract_range_missing),
    "launch_seat_extract_spec_invalid": Fixture("malformed-extract-row", fixture_extract_spec_invalid),
    "launch_seat_extract_spec_missing": Fixture("missing-extract-spec", simple(["extract"])),
    "launch_seat_forbidden_flag": launch_fixture(
        "forbidden-flag-in-process-line",
        lambda h, a: replace_option(a, "--cwd", str((h.root / "cwd --resume suffix"))),
    ),
    "launch_seat_harness_invalid": Fixture("invalid-harness", simple(["--kind", "CHART", "--harness", "invalid"])),
    "launch_seat_hook_harness_invalid": Fixture(
        "hook-on-claude",
        lambda h: Invocation(
            remove_option(
                replace_option(
                    replace_option(h.launch_args(), "--harness", "claude"),
                    "--model",
                    "claude-opus-5-5",
                ),
                "--thinking",
            )
            + ["--hook", str(h.brief)]
        ),
    ),
    "launch_seat_hook_invalid": Fixture("unsafe-hook", lambda h: Invocation(h.launch_args() + ["--hook", "bad;hook"])),
    "launch_seat_kickoff_unsubmitted": Fixture(
        "kickoff-remains-in-input", fixture_kickoff_unsubmitted
    ),
    "launch_seat_kickoff_blocked_by_prompt": Fixture(
        "trust-prompt-over-kickoff", fixture_kickoff_blocked_by_prompt
    ),
    "launch_seat_kind_invalid": Fixture("invalid-kind", simple(["--kind", "invalid"])),
    "launch_seat_label_invalid": Fixture(
        "invalid-watch-label",
        lambda h: fixture_watch(h, lambda a, _s: (replace_option(a, "--label", "bad label"), None)),
    ),
    "launch_seat_lint_failed": Fixture(
        "failing-lint", lambda h: Invocation([arg for arg in h.launch_args(dry_run=False) if arg != "--no-watch"] + ["--no-watch", "--lint", "false"])
    ),

    "launch_seat_mcp_json_present": Fixture("cwd-mcp-file", fixture_mcp_json),
    "launch_seat_model_unpinned": launch_fixture("unqualified-model", lambda _h, a: replace_option(a, "--model", "not-qualified")),
    "launch_seat_model_window_unknown": Fixture(
        "unknown-omp-model-window",
        lambda h: fixture_watch(
            h,
            lambda a, _s: (
                replace_option(replace_option(a, "--harness", "omp"), "--model", "openai/unknown"),
                {"LAUNCH_SEAT_OMP_CATALOG": str(_write_catalog(h, []))},
            ),
        ),
    ),
    "launch_seat_name_invalid": launch_fixture("invalid-name", lambda _h, a: replace_option(a, "--name", "bad name")),
    "launch_seat_name_missing": Fixture(
        "missing-name", lambda h: Invocation(remove_option(h.launch_args(), "--name"))
    ),
    "launch_seat_name_reused": Fixture("reused-lifecycle-name", fixture_name_reused),
    "launch_seat_not_ready": Fixture(
        "fake-cmux-no-process",
        lambda h: Invocation(h.launch_args(dry_run=False), env={"FAKE_CMUX_NEW_OUTPUT": "workspace:42", "FAKE_PGREP_RC": "1"}),
    ),
    "launch_seat_origin_main_missing": Fixture("repo-without-origin-main", lambda h: fixture_worktree(h, "origin")),
    "launch_seat_pool_config_invalid": Fixture("missing-pool-config", lambda h: fixture_work_kind(h, "config-invalid")),
    "launch_seat_pool_config_without_work_kind": Fixture(
        "pool-config-without-work-kind", lambda h: fixture_work_kind(h, "config-without-kind")
    ),
    "launch_seat_poll_interval_invalid": Fixture(
        "zero-poll-interval",
        lambda h: fixture_watch(h, lambda a, _s: (replace_option(a, "--poll-interval", "0"), None)),
    ),
    "launch_seat_pool_directive_unsupported": Fixture("nonempty-pool-board", fixture_pool_directive),
    "launch_seat_process_pattern_unrepresentable": launch_fixture(
        "claude-model-containing-space",
        lambda _h, a: replace_option(replace_option(a, "--harness", "claude"), "--model", "claude-opus 5"),
    ),
    "launch_seat_relay_line_missing": Fixture("relay-without-line", simple(["relay", "--workspace", "workspace:1"])),
    "launch_seat_relay_line_multiline": Fixture(
        "relay-multiline", lambda h: Invocation(["relay", "--workspace", "workspace:1", "--line", "one\ntwo", "--cmux", str(h.cmux)])
    ),
    "launch_seat_relay_workspace_missing": Fixture("relay-without-workspace", simple(["relay", "--line", "pointer"])),
    "launch_seat_retire_ambiguous_label": Fixture("duplicate-retire-label", lambda h: fixture_retire(h, "ambiguous")),
    "launch_seat_retire_label_invalid": Fixture("invalid-retire-label", simple(["retire", "bad label"])),
    "launch_seat_retire_label_missing": Fixture("retire-without-label", simple(["retire"])),
    "launch_seat_retire_ledger_missing": Fixture("missing-retire-ledgers", lambda h: fixture_retire(h, "missing-ledgers")),
    "launch_seat_retire_live_writing": Fixture("fresh-retire-transcript", lambda h: fixture_retire(h, "live-writing")),
    "launch_seat_retire_malformed_ledger": Fixture("torn-retire-ledger-row", lambda h: fixture_retire(h, "torn")),
    "launch_seat_retire_missing_successor": Fixture("retire-without-successor", lambda h: fixture_retire(h, "missing-successor")),
    "launch_seat_retire_missing_transcript": Fixture("retire-deleted-transcript", lambda h: fixture_retire(h, "missing-transcript")),
    "launch_seat_retire_no_ack": Fixture("retire-without-ack-file", lambda h: fixture_retire(h, "no-ack")),
    "launch_seat_retire_no_successor_inapplicable": Fixture(
        "retire-no-successor-after-ack", lambda h: fixture_retire(h, "no-successor-inapplicable")
    ),
    "launch_seat_retire_stale_identity": Fixture("retire-ledger-identity-mismatch", fixture_retire_stale_early),
    "launch_seat_retire_successor_invalid": Fixture("invalid-ack-successor", simple(["acknowledge", "target", "--successor", "bad label"])),
    "launch_seat_retire_successor_scratch_mismatch": Fixture(
        "retire-followed-successor-missing", lambda h: fixture_retire(h, "successor-scratch-mismatch")
    ),
    "launch_seat_retire_unresolved_workspace": Fixture("fake-cmux-missing-workspace", lambda h: fixture_retire(h, "unresolved")),
    "launch_seat_sandbox_codex_missing": Fixture("sandbox-without-codex-on-path", fixture_sandbox_codex_missing),
    "launch_seat_sandbox_forbidden_root": Fixture("sandbox-worktree-is-claude-dir", fixture_sandbox_forbidden_root),
    "launch_seat_sandbox_harness_invalid": Fixture(
        "sandbox-on-omp", lambda h: Invocation(h.launch_args() + ["--sandbox"])
    ),
    "launch_seat_trust_missing": Fixture("claude-in-untrusted-directory", fixture_trust_missing),
    "launch_seat_unattended_harness_invalid": Fixture(
        "unattended-on-omp", lambda h: fixture_unattended(h, "omp")
    ),
    "launch_seat_unattended_mode_invalid": Fixture(
        "unattended-on-attended-director", lambda h: fixture_unattended(h, "attended-director")
    ),
    "launch_seat_unattended_watch_missing": Fixture(
        "unattended-with-no-watch", lambda h: fixture_unattended(h, "no-watch")
    ),
    "launch_seat_sandbox_untrusted_repo": Fixture(
        "sandbox-in-untracked-directory", fixture_sandbox_untracked_trusted
    ),
    "launch_seat_transcript_missing": Fixture(
        "sandbox-transcript-never-created", fixture_transcript_missing
    ),
    "launch_seat_scratch_missing": Fixture("launch-without-scratch", simple(["--kind", "CHART", "--harness", "omp"])),
    "launch_seat_scratch_unsafe": Fixture("extract-under-home", fixture_extract_scratch_unsafe),
    "launch_seat_session_ambiguous": Fixture("two-processes-claim-one-session", fixture_session_ambiguous),
    "launch_seat_session_id_missing": Fixture(
        "context-watch-without-session",
        lambda h: fixture_watch(h, lambda a, _s: (remove_option(a, "--session-id"), None)),
    ),
    "launch_seat_sha256_unavailable": fixture_sha_or_context("path-without-hash-tool", fixture_sha256_unavailable),
    "launch_seat_shared_clone_reason_missing": Fixture(
        "override-without-reason", lambda h: Invocation(h.launch_args() + ["--allow-shared-clone"])
    ),
    "launch_seat_shared_clone_reason_without_override": Fixture(
        "reason-without-override", lambda h: Invocation(h.launch_args() + ["--reason", "fixture"])
    ),
    "launch_seat_shared_clone_refused": Fixture("temporary-primary-clone", fixture_shared_clone),
    "launch_seat_stop_tokens_invalid": Fixture(
        "zero-stop-tokens",
        lambda h: fixture_watch(h, lambda a, _s: (a, {"LAUNCH_SEAT_STOP_TOKENS": "0"})),
    ),
    "launch_seat_thinking_invalid": launch_fixture("invalid-thinking", lambda _h, a: replace_option(a, "--thinking", "bogus")),
    "launch_seat_thinking_required": Fixture(
        "missing-omp-thinking",
        lambda h: Invocation(remove_option(h.launch_args(), "--thinking")),
    ),
    "launch_seat_timeout_invalid": Fixture(
        "invalid-watch-timeout",
        lambda h: fixture_watch(h, lambda a, _s: (replace_option(a, "--timeout-min", "bad"), None)),
    ),
    "launch_seat_wait_helper_missing": Fixture(
        "watch-without-helper",
        lambda h: Invocation(["watch", "--scratch", str(h.root / "missing-helper"), "--timeout-min", "1"]),
    ),
    "launch_seat_watch_unarmed": Fixture("preexisting-watch-scratch", fixture_watch_unarmed),
    "launch_seat_watch_unarmed_workspace_leftover": Fixture(
        "watch-unarmed-close-failure",
        fixture_watch_unarmed_workspace_leftover,
    ),
    "launch_seat_workspace_unparsed": Fixture(
        "fake-cmux-unparseable-output",
        lambda h: Invocation(h.launch_args(dry_run=False), env={"FAKE_CMUX_NEW_OUTPUT": "not-a-workspace"}),
    ),
    "launch_seat_work_kind_no_drivable_model": Fixture(
        "claude-only-work-kind-on-omp", lambda h: fixture_work_kind(h, "no-drivable")
    ),
    "launch_seat_work_kind_unqualified": Fixture(
        "registry-qualifies-no-eligible-model", lambda h: fixture_work_kind(h, "unqualified")
    ),
    "launch_seat_work_kind_undeclared": Fixture("undeclared-work-kind", lambda h: fixture_work_kind(h, "undeclared")),
    "launch_seat_work_kind_unresolved": Fixture(
        "isolated-launcher-without-resolver", lambda h: fixture_work_kind(h, "unresolved")
    ),
    "launch_seat_worktree_in_repo": Fixture("worktree-destination-inside-repo", lambda h: fixture_worktree(h, "inside")),
    "launch_seat_worktree_exists": Fixture("existing-non-worktree", lambda h: fixture_worktree(h, "existing")),
    "launch_seat_worktree_invalid": Fixture("worktree-without-colon", lambda h: fixture_worktree(h, "invalid")),
    "launch_seat_worktree_relative": Fixture("relative-worktree-destination", lambda h: fixture_worktree(h, "relative")),
    "launch_seat_worktree_repo_missing": Fixture("missing-worktree-source-repo", lambda h: fixture_worktree(h, "missing-repo")),
    "launch_seat_wrap_tokens_roll_only": Fixture(
        "wrap-on-non-roll-kind",
        lambda h: Invocation(
            h.launch_args(
                kind="CHART",
                harness="claude",
                model="claude-opus-5-5",
                thinking=None,
            )
            + ["--wrap", "300000"]
        ),
    ),
    "launch_seat_wrap_tokens_invalid": Fixture(
        "nonpositive-derived-wrap",
        lambda h: fixture_watch(h, lambda a, _s: (a, {"LAUNCH_SEAT_STOP_TOKENS": "20000"})),
    ),
    "launch_seat_wrap_tokens_exceeds_window": Fixture(
        "wrap-exceeds-model-window",
        lambda h: Invocation(
            h.launch_args(
                kind="ROLL",
                harness="claude",
                model="claude-opus-5",
                thinking=None,
            )
            + ["--wrap", "150000"]
        ),
    ),
}


@pytest.mark.parametrize(
    ("model", "window"),
    [
        ("claude-opus-5-6", 1000000),
        ("claude-sonnet-5-6", 1000000),
        ("claude-opus-5-6-extra", 200000),
    ],
)
def test_claude_context_window(model: str, window: int) -> None:
    source = LAUNCH.read_text(encoding="utf-8")
    match = re.search(r"^claude_context_window\(\) \{\n.*?^\}\n", source, re.S | re.M)
    assert match, "claude_context_window not found in launch-seat.sh"
    script = match.group(0) + 'SCRIPT_DIR="$1"\nclaude_context_window "$2"\n'
    result = subprocess.run(
        ["bash", "-c", script, "window", LAUNCH.parent, model],
        text=True, capture_output=True, check=True, timeout=10,
    )
    assert int(result.stdout) == window


def _write_catalog(harness: Harness, models: list[object]) -> Path:
    path = harness.root / "models.json"
    path.write_text(json.dumps({"models": models}), encoding="utf-8")
    return path


# A ledger path under --scratch that is absent, a symlink (dangling or not) or
# not a regular file refuses as launch_seat_retire_ledger_missing and names the
# file and the folder; a regular file with a torn row keeps
# launch_seat_retire_malformed_ledger. Both exit 2 and write nothing.
LEDGER_FILE_FAULTS = (
    "empty-scratch",
    "lifecycle-missing",
    "ledger-symlink-to-a-good-copy",
    "lifecycle-dangling-symlink",
    "ledger-is-a-directory",
)


def ledger_file_fault(h: Harness, case: str) -> tuple[Path, str]:
    if case == "empty-scratch":
        scratch = h.root / "empty-scratch"
        scratch.mkdir()
        return scratch, f"launch-ledger.tsv in {scratch} is missing"
    scratch, _transcript = h.prepare_retire()
    ledger = scratch / "launch-ledger.tsv"
    lifecycle = scratch / "seat-lifecycle.tsv"
    if case == "lifecycle-missing":
        lifecycle.unlink()
        return scratch, f"seat-lifecycle.tsv in {scratch} is missing"
    if case == "ledger-symlink-to-a-good-copy":
        good = h.root / "good-launch-ledger.tsv"
        good.write_text(ledger.read_text(encoding="utf-8"), encoding="utf-8")
        ledger.unlink()
        ledger.symlink_to(good)
        return scratch, f"launch-ledger.tsv in {scratch} is a symlink"
    if case == "lifecycle-dangling-symlink":
        lifecycle.unlink()
        lifecycle.symlink_to(h.root / "absent-seat-lifecycle.tsv")
        return scratch, f"seat-lifecycle.tsv in {scratch} is a symlink"
    if case == "ledger-is-a-directory":
        ledger.unlink()
        ledger.mkdir()
        return scratch, f"launch-ledger.tsv in {scratch} is not a regular file"
    raise AssertionError(f"unknown ledger fault case {case}")


def ledger_command(h: Harness, command: str, scratch: Path) -> Invocation:
    if command == "retire":
        argv = ["retire", "target", "--scratch", str(scratch), "--cmux", str(h.cmux)]
    else:
        argv = ["acknowledge", "target", "--successor", "successor", "--scratch", str(scratch)]
    return Invocation(argv, env={"LAUNCH_SEAT_PS": dead_ps(h)})


def tree_listing(root: Path) -> list[tuple[str, str]]:
    listing = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in sorted(dirnames + filenames):
            path = Path(dirpath) / name
            content = "" if path.is_dir() or not path.exists() else path.read_text(encoding="utf-8")
            listing.append((str(path.relative_to(root)), content))
    return sorted(listing)


@pytest.mark.parametrize("command", ("retire", "acknowledge"))
@pytest.mark.parametrize("case", LEDGER_FILE_FAULTS)
def test_a_ledger_file_fault_refuses_as_ledger_missing_naming_file_and_folder(
    command: str, case: str
) -> None:
    h = Harness()
    try:
        scratch, detail = ledger_file_fault(h, case)
        before = tree_listing(scratch)
        result = h.run(ledger_command(h, command, scratch))
        assert result.returncode == 2, result.stdout + result.stderr
        assert result.stderr.splitlines() == ["launch_seat_retire_ledger_missing", detail], result.stderr
        assert result.stdout == "", result.stdout
        assert tree_listing(scratch) == before, "a refused invocation changed the scratch"
        assert not h.cmux_log.exists(), "a refused invocation reached cmux"
    finally:
        h.close()


@pytest.mark.parametrize("command", ("retire", "acknowledge"))
@pytest.mark.parametrize("ledger_name", ("launch-ledger.tsv", "seat-lifecycle.tsv"))
def test_a_torn_row_keeps_the_malformed_ledger_name(command: str, ledger_name: str) -> None:
    h = Harness()
    try:
        scratch, _transcript = h.prepare_retire()
        with (scratch / ledger_name).open("a", encoding="utf-8") as stream:
            stream.write("bad\trow\n")
        before = tree_listing(scratch)
        result = h.run(ledger_command(h, command, scratch))
        assert result.returncode == 2, result.stdout + result.stderr
        assert result.stderr.splitlines() == ["launch_seat_retire_malformed_ledger"], result.stderr
        assert tree_listing(scratch) == before, "a refused invocation changed the scratch"
        assert not h.cmux_log.exists(), "a refused invocation reached cmux"
    finally:
        h.close()


def test_every_refusal_token_has_fixture() -> None:
    calls = literal_refusals()
    allowlist = read_allowlist()
    discovered = set(calls)
    fixture_tokens = set(FIXTURES)
    allowlisted_tokens = set(allowlist)
    uncovered = sorted(discovered - fixture_tokens - allowlisted_tokens)
    stale_fixtures = sorted(fixture_tokens - discovered)
    stale_allowlist = sorted(allowlisted_tokens - discovered)
    duplicated = {token: lines for token, lines in calls.items() if len(lines) > 1}
    print("UNCOVERED: " + (", ".join(uncovered) if uncovered else "none"))
    print("DUPLICATED:")
    if duplicated:
        for token, lines in sorted(duplicated.items()):
            print(f"  {token}: {','.join(map(str, lines))}")
    else:
        print("  none")
    problems = []
    if uncovered:
        problems.append("uncovered tokens: " + ", ".join(uncovered))
    if stale_fixtures:
        problems.append("fixture tokens absent from launch-seat.sh: " + ", ".join(stale_fixtures))
    if stale_allowlist:
        problems.append("allowlist tokens absent from launch-seat.sh: " + ", ".join(stale_allowlist))
    assert not problems, "; ".join(problems)


def test_refusal_fixtures() -> None:
    calls = literal_refusals()
    allowlist = read_allowlist()
    print("TOKEN | LINE(S) | FIXTURE | RESULT")
    for token in sorted(set(calls) - set(allowlist)):
        fixture = FIXTURES[token]
        harness = Harness()
        try:
            result = harness.run(fixture.build(harness))
            stderr = result.stderr.rstrip("\n")
            assert result.returncode == 2, (
                f"{token} via {fixture.name}: expected exit status 2, got {result.returncode}; "
                f"stdout={result.stdout!r}; stderr={result.stderr!r}"
            )
            assert token in result.stderr, (
                f"{token} via {fixture.name}: exact token absent from stderr; "
                f"stderr={result.stderr!r}"
            )
            print(f"{token} | {','.join(map(str, calls[token]))} | {fixture.name} | PASS")
        finally:
            harness.close()


def test_continuation_without_model_is_refused_before_launch() -> None:
    harness = Harness()
    try:
        # A recorded ROLL predecessor, so only the missing model can refuse.
        args = fixture_continuation_predecessor(harness, "roll", harness="claude").argv
        result = harness.run(Invocation(remove_option(args, "--model")))
        assert result.returncode == 2, result
        assert result.stderr.strip() == "launch_seat_model_unpinned", result.stderr
        assert result.stdout == "", result.stdout
        assert not harness.cmux_log.exists(), "a missing model must launch nothing"
    finally:
        harness.close()


def test_kickoff_blocked_by_prompt_sends_no_retry_enter() -> None:
    harness = Harness()
    try:
        result = harness.run(fixture_kickoff_blocked_by_prompt(harness))
        assert result.returncode == 2, result.stderr
        assert "launch_seat_kickoff_blocked_by_prompt" in result.stderr.splitlines()
        assert "LAUNCHED " not in result.stdout
        keys = [
            line
            for line in harness.cmux_log.read_text(encoding="utf-8").splitlines()
            if line.startswith("send-key")
        ]
        # Only the Enters that submit the start line and the kickoff line.
        assert keys == ["send-key --workspace workspace:42 enter"] * 2, keys
    finally:
        harness.close()


def test_transcript_wait_refuses_zero_and_excessive_values() -> None:
    for value in ("0", "100000"):
        harness = Harness()
        try:
            result = harness.run(fixture_transcript_wait(harness, value))
            assert result.returncode == 2, (
                f"transcript wait {value}: expected exit status 2, got {result.returncode}; "
                f"stderr={result.stderr!r}"
            )
            assert "launch_seat_transcript_wait_seconds_invalid" in result.stderr
        finally:
            harness.close()


def start_words(stdout: str) -> tuple[list[str], list[str]]:
    """The start line the launcher printed, split into its env prefix and argv."""
    for line in stdout.splitlines():
        try:
            words = shlex.split(line)
        except ValueError:
            continue
        index = 0
        while index < len(words) and re.match(r"^[A-Z_][A-Z0-9_]*=", words[index]):
            index += 1
        if index < len(words) and words[index] in ("claude", "codex"):
            return words[:index], words[index:]
    raise AssertionError(f"no start line in stdout: {stdout!r}")


def auto_watch_scratch(stdout: str) -> Path:
    for line in stdout.splitlines():
        if line.startswith("DRY-RUN AUTO-WATCH "):
            for word in shlex.split(line):
                if word.startswith("scratch="):
                    return Path(word.removeprefix("scratch="))
    raise AssertionError(f"no AUTO-WATCH line in stdout: {stdout!r}")


def unattended_claude_args(h: Harness, kind: str = "ROLL", **overrides: object) -> list[str]:
    options: dict[str, object] = dict(
        kind=kind, harness="claude", model="claude-opus-5-5", thinking=None, no_watch=False,
    )
    options.update(overrides)
    return h.launch_args(**options)  # type: ignore[arg-type]


def test_unattended_dry_run_start_line_exports_the_watch_scratch() -> None:
    for kind in ("ROLL", "CHART", "CLOSE"):
        h = Harness()
        try:
            scratch = h.root / "scratch"
            result = h.run(Invocation(unattended_claude_args(h, kind) + ["--unattended"]))
            assert result.returncode == 0, (kind, result.stderr)
            env, argv = start_words(result.stdout)
            watch = (scratch / "watch-DI10-fixture").resolve()
            assert env == ["CLAUDE_SEAT_UNATTENDED=1", f"SEAT_SCRATCH={watch}"], (kind, env)
            assert argv[0] == "claude", (kind, argv)
            # The exported directory is the one the watcher is armed on.
            assert auto_watch_scratch(result.stdout).resolve() == watch, kind
            # A dry run creates no watch scratch.
            assert not watch.exists(), kind
        finally:
            h.close()


def test_launch_without_unattended_exports_neither_variable() -> None:
    h = Harness()
    try:
        result = h.run(Invocation(unattended_claude_args(h)))
        assert result.returncode == 0, result.stderr
        env, argv = start_words(result.stdout)
        assert env == [], env
        assert argv[0] == "claude", argv
        assert "CLAUDE_SEAT_UNATTENDED" not in result.stdout + result.stderr
        assert "SEAT_SCRATCH" not in result.stdout + result.stderr
    finally:
        h.close()


def test_unattended_refusals_fire_by_name_and_launch_nothing() -> None:
    for token, shapes in UNATTENDED_REFUSALS.items():
        for shape in shapes:
            for dry_run in (True, False):
                h = Harness()
                try:
                    result = h.run(fixture_unattended(h, shape, dry_run=dry_run))
                    label = f"{token} via {shape} dry_run={dry_run}"
                    assert result.returncode == 2, f"{label}: {result.stderr!r}"
                    assert result.stderr.strip() == token, f"{label}: {result.stderr!r}"
                    assert result.stdout == "", f"{label}: {result.stdout!r}"
                    assert not h.cmux_log.exists(), f"{label}: cmux was called"
                    assert not (h.root / "scratch").exists(), f"{label}: scratch created"
                finally:
                    h.close()


def test_unattended_sandbox_seat_records_in_the_watch_scratch() -> None:
    h = Harness()
    try:
        repo = h.git_repo("unattended-sandbox-repo")
        (h.home / ".claude.json").write_text(
            json.dumps({"projects": {str(repo.resolve()): {"hasTrustDialogAccepted": True}}}),
            encoding="utf-8",
        )
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], env=h.base_env(),
                       check=True, capture_output=True, text=True)
        worktree = h.root / "unattended-sandbox-wt"
        subprocess.run([*git, "worktree", "add", "-q", "-b", "wt", str(worktree)], env=h.base_env(),
                       check=True, capture_output=True, text=True)
        args = unattended_claude_args(h, cwd=worktree) + ["--sandbox", "--unattended"]
        result = h.run(Invocation(args))
        assert result.returncode == 0, result.stderr
        env, argv = start_words(result.stdout)
        scratch = (h.root / "scratch").resolve()
        assert env == ["CLAUDE_SEAT_UNATTENDED=1", f"SEAT_SCRATCH={scratch / 'watch-DI10-fixture'}"], env
        assert argv[:2] == ["codex", "sandbox"], argv
        # The watch scratch sits inside a writable root of the envelope.
        roots = next(word for word in argv if word.startswith("sandbox_workspace_write.writable_roots="))
        assert f'"{scratch}"' in roots, roots
    finally:
        h.close()


SEAT_SCRATCH_CMUX = """#!/bin/sh
printf '%s\\n' "$*" >>"$FAKE_CMUX_LOG"
if [ "${1-}" = new-workspace ]; then printf '%s\\n' workspace:42; fi
if [ "${1-}" = send ]; then
  case "$5" in
    *SEAT_SCRATCH=*)
      dir=${5#*SEAT_SCRATCH=}
      dir=${dir%% *}
      if [ -d "$dir" ] && [ -f "$dir/wait-reply.py" ]; then state=present; else state=absent; fi
      printf '%s %s\\n' "$state" "$dir" >>"$FAKE_SEAT_SCRATCH_LOG"
      if [ "${FAKE_SEAT_WRITES_OWED-}" = 1 ] && [ -d "$dir" ]; then
        printf 'denied\\n' >>"$dir/owed.log"
      fi
      ;;
  esac
fi
if [ "${1-}" = send-key ] && [ "${FAKE_FAIL_SEND_KEY-}" = 1 ]; then exit 1; fi
exit 0
"""


def run_unattended_launch(
    h: Harness, env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    (h.home / ".claude.json").write_text(
        json.dumps({"projects": {str(h.cwd.resolve()): {"hasTrustDialogAccepted": True}}}),
        encoding="utf-8",
    )
    h._write_executable(h.cmux, SEAT_SCRATCH_CMUX)
    seat_log = h.root / "seat-scratch.log"
    args = unattended_claude_args(h, dry_run=False) + ["--unattended"]
    result = h.run(Invocation(args, env={"FAKE_SEAT_SCRATCH_LOG": str(seat_log), **(env or {})}))
    return result, seat_log, (h.root / "scratch" / "watch-DI10-fixture").resolve()


def test_unattended_watch_scratch_exists_when_the_start_line_is_typed() -> None:
    h = Harness()
    try:
        result, seat_log, watch = run_unattended_launch(h)
        # No process ever appears, so the launch refuses after typing the start line.
        assert result.returncode == 2, result.stderr
        assert "launch_seat_not_ready" in result.stderr, result.stderr
        assert seat_log.read_text(encoding="utf-8") == f"present {watch}\n"
        # The workspace stays open for the operator, so its scratch stays too.
        assert (watch / "wait-reply.py").is_file()
    finally:
        h.close()


def test_closed_unattended_launch_removes_its_watch_scratch() -> None:
    h = Harness()
    try:
        # The Enter after the start line fails: the launch closes its workspace.
        result, seat_log, watch = run_unattended_launch(h, {"FAKE_FAIL_SEND_KEY": "1"})
        assert result.returncode == 3, result.stderr
        assert "LAUNCH-REFUSED workspace-closed workspace=workspace:42" in result.stderr
        assert seat_log.read_text(encoding="utf-8") == f"present {watch}\n"
        assert not watch.exists(), sorted(p.name for p in watch.iterdir())
    finally:
        h.close()


def test_closed_unattended_launch_keeps_a_recorded_denial() -> None:
    h = Harness()
    try:
        result, seat_log, watch = run_unattended_launch(
            h, {"FAKE_FAIL_SEND_KEY": "1", "FAKE_SEAT_WRITES_OWED": "1"}
        )
        assert result.returncode == 3, result.stderr
        assert seat_log.read_text(encoding="utf-8") == f"present {watch}\n"
        assert sorted(p.name for p in watch.iterdir()) == ["owed.log"]
    finally:
        h.close()


def _disk_inv(h: "Harness", *, floor: str | None = None, df_kb: str | None = None, df_rc: str | None = "0", dry: bool = False, extra_args: list[str] | None = None) -> Invocation:
    args = h.launch_args(dry_run=dry)
    env: dict[str, str] = {"LAUNCH_SEAT_DF": str(h.df)}
    if floor is not None:
        env["LAUNCH_SEAT_DISK_FLOOR_GB"] = floor
    if df_kb is not None:
        env["FAKE_DF_KB"] = df_kb
    if df_rc is not None:
        env["FAKE_DF_RC"] = df_rc
    if extra_args:
        args = args + extra_args
    return Invocation(args, env=env)


# Register new tokens so test_every_refusal_token_has_fixture and test_refusal_fixtures pass
# (these are exercised by the tests below)
FIXTURES["launch_seat_disk_floor"] = Fixture(
    "below-disk-floor",
    lambda h: _disk_inv(h, floor="30", df_kb="10000000"),  # ~9GB < 30
)
FIXTURES["launch_seat_disk_floor_unreadable"] = Fixture(
    "df-unreadable",
    lambda h: _disk_inv(h, floor="30", df_rc="1"),
)
FIXTURES["launch_seat_disk_floor_invalid"] = Fixture(
    "malformed-disk-floor",
    lambda h: _disk_inv(h, floor="notanumber"),
)


def test_disk_floor_below_refuses_by_name_and_creates_nothing() -> None:
    h = Harness()
    try:
        scratch = h.root / "scratch"
        res = h.run(_disk_inv(h, floor="30", df_kb="10000000", dry=True))
        assert res.returncode == 2, res.stderr
        assert "launch_seat_disk_floor" in res.stderr
        assert "free=" in res.stderr and "floor=30" in res.stderr
        # nothing created (check before layout)
        assert not scratch.exists() or not any(scratch.iterdir())
    finally:
        h.close()


def test_disk_floor_at_or_above_proceeds() -> None:
    h = Harness()
    try:
        # 40GB > 30
        res = h.run(_disk_inv(h, floor="30", df_kb=str(40 * 1048576), dry=True))
        assert res.returncode == 0, res.stderr
        assert "launch_seat_disk_floor" not in res.stderr
    finally:
        h.close()


def test_disk_floor_cli_overrides_env() -> None:
    h = Harness()
    try:
        # env says 1 (would refuse), --disk-floor 0 bypasses
        res = h.run(_disk_inv(h, floor="1", df_kb="100", extra_args=["--disk-floor", "0"], dry=True))
        assert res.returncode == 0
        assert "launch_seat_disk_floor" not in res.stderr
    finally:
        h.close()


def test_disk_floor_env_overrides_default() -> None:
    h = Harness()
    try:
        # default 30, env 1 with low space refuses
        res = h.run(_disk_inv(h, floor="1", df_kb="100", dry=False))
        assert res.returncode == 2
        assert "launch_seat_disk_floor" in res.stderr
    finally:
        h.close()


def test_disk_floor_malformed_refused_by_name() -> None:
    h = Harness()
    try:
        res = h.run(_disk_inv(h, floor="bad", dry=True))
        assert res.returncode == 2
        assert "launch_seat_disk_floor_invalid" in res.stderr
    finally:
        h.close()


def test_disk_floor_df_fail_refuses_unreadable() -> None:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        scratch = td / "scratch"
        cwd = td / "cwd"
        brief = td / "brief.md"
        cwd.mkdir()
        brief.write_text("b\n", encoding="utf-8")
        env = os.environ.copy()
        env.update({"HOME": str(td), "LAUNCH_SEAT_DISK_FLOOR_GB": "30", "FAKE_DF_RC": "1"})
        # write a df that fails
        dfp = td / "df"
        dfp.write_text('#!/bin/sh\nexit 1\n', encoding="utf-8")
        dfp.chmod(0o755)
        env["LAUNCH_SEAT_DF"] = str(dfp)
        args = ["--kind", "CHART", "--harness", "omp", "--model", "openai/gpt-test", "--thinking", "high", "--cwd", str(cwd), "--brief", str(brief), "--scratch", str(scratch), "--name", "D1", "--dry-run", "--no-watch", "--no-census", "--ready-timeout", "0"]
        res = subprocess.run([str(LAUNCH)] + args, cwd=td, env=env, text=True, capture_output=True, timeout=8)
        assert res.returncode == 2
        assert "launch_seat_disk_floor_unreadable" in (res.stderr or res.stdout)



def test_disk_floor_zero_bypasses() -> None:
    h = Harness()
    try:
        res = h.run(_disk_inv(h, floor="0", df_kb="1", dry=True))
        assert res.returncode == 0
        assert "launch_seat_disk" not in res.stderr
    finally:
        h.close()


def test_disk_floor_records_used_in_lifecycle_row() -> None:
    h = Harness()
    try:
        invocation = _disk_inv(h, floor="42", df_kb=str(100 * 1048576), dry=False)
        assert invocation.env is not None
        invocation.env.update(FAKE_PGREP_OUTPUT="4242", FAKE_PGREP_RC="0")
        res = h.run(invocation)
        assert res.returncode == 0, res.stderr
        lifecycle = h.root / "scratch" / "seat-lifecycle.tsv"
        rows = [
            line.split("\t")
            for line in lifecycle.read_text(encoding="utf-8").splitlines()
            if line.split("\t")[1:3] == ["launch", "DI10-fixture"]
        ]
        assert len(rows) == 1, rows
        assert len(rows[0]) == 13, rows[0]
        assert rows[0][-1] == "42", "the launch row must record the floor that was applied"
    finally:
        h.close()


def _run_bounded(
    argv: list[str], *, cwd: Path, env: dict[str, str], limit: float = 10.0
) -> subprocess.CompletedProcess[str]:
    # Its own process group, so a launch that never returns is killed whole.
    proc = subprocess.Popen(
        argv, cwd=cwd, env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise AssertionError(f"launch did not terminate within {limit}s: {argv}")
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def test_disk_floor_relative_new_scratch_terminates() -> None:
    # A relative --scratch that does not exist yet, one and two levels deep,
    # resolves against the launch's working directory: the floor is met or
    # refused within seconds, and a refusal names the existing ancestor.
    for relative in ("relnew", "relnew/sub"):
        for df_kb, met in ((str(100 * 1048576), True), ("10000000", False)):
            h = Harness()
            try:
                env = h.base_env()
                env.update(LAUNCH_SEAT_DISK_FLOOR_GB="30", FAKE_DF_KB=df_kb, FAKE_DF_RC="0")
                args = h.launch_args(scratch=Path(relative), dry_run=True)
                res = _run_bounded([str(LAUNCH), *args], cwd=h.root, env=env)
                if met:
                    assert res.returncode == 0, res.stderr
                    assert "launch_seat_disk_floor" not in res.stderr
                else:
                    assert res.returncode == 2, res.stderr
                    assert "launch_seat_disk_floor" in res.stderr.splitlines()
                    assert f"(ancestor={h.root.resolve()})" in res.stderr
                    assert not (h.root / "relnew").exists()
            finally:
                h.close()


def test_disk_floor_empty_option_refuses_even_with_env_zero() -> None:
    h = Harness()
    try:
        res = h.run(_disk_inv(h, floor="0", df_kb=str(100 * 1048576), dry=True,
                              extra_args=["--disk-floor", ""]))
        assert res.returncode == 2, res.stderr
        assert "launch_seat_disk_floor_invalid" in res.stderr.splitlines()
        assert not (h.root / "scratch").exists()
    finally:
        h.close()


def test_help_without_home_exits_zero() -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("HOME", "XDG_STATE_HOME")}
    res = subprocess.run(
        [str(LAUNCH), "--help"], env=env, text=True, capture_output=True,
        timeout=10, check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "Usage: launch-seat.sh" in res.stdout


def test_disk_floor_nothing_created_on_any_refusal() -> None:
    for fl, kb, expect, rc in [
        ("30", "10000000", "launch_seat_disk_floor", "0"),
        ("30", None, "launch_seat_disk_floor_unreadable", "1"),
    ]:
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            scratch = td / "scratch"
            cwd = td / "cwd"
            brief = td / "brief.md"
            cwd.mkdir()
            brief.write_text("b\n", encoding="utf-8")
            env = os.environ.copy()
            env.update({"HOME": str(td), "LAUNCH_SEAT_DISK_FLOOR_GB": fl, "FAKE_DF_RC": rc})
            dfp = td / "df"
            if kb:
                dfp.write_text(f'#!/bin/sh\nprintf "Filesystem 1K-blocks Used Available Capacity Mounted on\n/dev 100000 0 {kb} 0 /\n"\n', encoding="utf-8")
            else:
                dfp.write_text('#!/bin/sh\nexit 1\n', encoding="utf-8")
            dfp.chmod(0o755)
            env["LAUNCH_SEAT_DF"] = str(dfp)
            args = ["--kind", "CHART", "--harness", "omp", "--model", "openai/gpt-test", "--thinking", "high", "--cwd", str(cwd), "--brief", str(brief), "--scratch", str(scratch), "--name", "D1", "--dry-run", "--no-watch", "--no-census", "--ready-timeout", "0"]
            res = subprocess.run([str(LAUNCH)] + args, cwd=td, env=env, text=True, capture_output=True, timeout=8)
            assert expect in (res.stderr or res.stdout)
            assert not scratch.exists() or len(list(scratch.iterdir() or [])) == 0

