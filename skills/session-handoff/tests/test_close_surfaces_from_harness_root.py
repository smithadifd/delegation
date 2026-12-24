"""The close's surfaces all resolve from one harness root — proven against a
throwaway root, never the primary checkout.

One observable: with `HARNESS_ROOT` pointed at a fixture root (a git repo
whose `origin` pushes to `git@github.com:example/throwaway.git`, the four
subkey directories, a minimal wave SoT / needs-you scratchpad / calibration
file / standards / ADR 0020 stub) and the push scope re-pointed to that
root's identity, every entrypoint the close runs at step 1 and step 6
resolves every root-scoped path INSIDE the fixture, opens nothing under the
primary checkout, and runs its one `git` read against the fixture.

Seams (declared before implementation):

  S2  strict path print       `harness_paths.py --require-root` refuses with
                              the one-line fix (exit 2) when nothing names a
                              root — it never falls back to the primary
                              checkout, and prints no path at all.
  S3  guard-pin derivation    `headless_close.py guard-pin` prints the
                              `host/owner/repo` the guard will accept,
                              derived from the root's `origin` push url(s);
                              exit 2 when the root has no usable remote.
  S4  push-gate third bar     `headless_close.py push-gate` reads the pin
                              from the same env it detects the context in,
                              derives the root's identity itself, and stops
                              (naming the exact `GIT_GUARD_ALLOW_PUSH_REPOS=`
                              fix) when the pin points elsewhere; with the
                              pin re-pointed the verdict is `push`.
  S5  zero primary-clone I/O  every entrypoint above, plus every rail at its
                              real entrypoint, opens nothing under the
                              primary checkout and spawns nothing that names
                              it — observed with `sys.addaudithook` on
                              `open` and `subprocess.Popen`.

Every expected path and identity is a literal built from `tmp_path` or the
fixture's own remote url, never computed through the module under test.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_session_handoff_harness_root_resolution import (
    CORE_TRUST_LADDER,
    GUARD_WITH_BX10,
    _rail_invocations,
)

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
HOME = os.path.expanduser("~")

#: Every spelling of the primary checkout a stray read could reach: the
#: historical path, the relocated one, and whatever the
#: historical path really points at on this machine (a symlink shim, if any).
#: NO trailing slash (F4, fix-forward r2) — a `git -C <primary>` argv token
#: and a Popen `cwd=<primary>` never carry one; `_under_primary` below adds
#: the `/`-boundary check a bare `startswith` would otherwise need it for.
PRIMARY_CLONE_PREFIXES: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            f"{HOME}/foundry",
            f"{HOME}/code/foundry",
            os.path.realpath(f"{HOME}/foundry"),
        )
    )
)


def _under_primary(path: str) -> bool:
    """True iff `path` IS one of the primary clone roots, or is a path
    beneath one (F4). A bare `startswith(prefix)` — with or without a
    trailing slash baked into `prefix` — either misses the bare root
    (`/srv/checkouts/foundry`, the exact argv/`cwd=` shape a real spawn
    uses, which never carries a trailing slash) or would wrongly match an
    unrelated sibling like `/srv/checkouts/foundry-old`; the `/`-boundary
    check (or exact equality) avoids both."""
    return any(path == p or path.startswith(p + "/") for p in PRIMARY_CLONE_PREFIXES)

FIXTURE_REMOTE_URL = "git@github.com:example/throwaway.git"
FIXTURE_IDENTITY = "github.com/example/throwaway"
PRIMARY_IDENTITY = "github.com/smithadifd/foundry"

ROOT_SCOPED_KEYS = (
    "harness_root",
    "roadmaps",
    "standards",
    "decisions",
    "topics",
    "sot_path",
    "calibration_sot",
    "needs_you_path",
    "model_routing_standard",
    "delegation_loop_standard",
    "trust_grants_standard",
    "autonomy_adr",
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _throwaway_root(tmp_path: Path, remote_url: str | None = FIXTURE_REMOTE_URL) -> Path:
    root = tmp_path / "throwaway-root"
    for d in ("roadmaps", "standards", "decisions", "topics"):
        (root / d).mkdir(parents=True)
    (root / "roadmaps" / "wave-current.md").write_text(
        "# Wave SoT\n\n## 0\n\n### Active waves\n\n| wave | state |\n|---|---|\n\n"
        "## Session #1\n",
        encoding="utf-8",
    )
    (root / "roadmaps" / "needs-you.md").write_text("# NEEDS-YOU\n\n## Open asks\n\n## Resolved\n", encoding="utf-8")
    (root / "roadmaps" / "calibration.md").write_text("# Calibration\n", encoding="utf-8")
    for name in ("model-routing.md", "delegation-loop.md", "trust-grants.md"):
        (root / "standards" / name).write_text(f"# {name}\n", encoding="utf-8")
    (root / "decisions" / "0020-session-autonomy-recalibration.md").write_text(
        "# ADR 0020\n\nSTATUS: RATIFIED 2026-09-02\n", encoding="utf-8"
    )
    _git(root, "init", "-q")
    if remote_url is not None:
        _git(root, "remote", "add", "origin", remote_url)
    return root


AUDIT_WRAPPER = r"""
import json, runpy, sys
from urllib.parse import unquote, urlsplit
opens, spawns = [], []
def _hook(event, args):
    if event == "open":
        opens.append(str(args[0]))
    elif event == "sqlite3.connect":
        opens.append(unquote(urlsplit(str(args[0])).path))
    elif event == "subprocess.Popen":
        # F4 (fix-forward r2): the `subprocess.Popen` audit event's args are
        # (executable, args, cwd, env) — the OLD hook recorded only argv,
        # so a rail that reached the primary clone via a Popen `cwd=` (never
        # an argv token at all) went completely unobserved.
        spawns.append({
            "argv": [str(a) for a in (args[1] or [])],
            "cwd": str(args[2]) if args[2] else None,
        })
sys.addaudithook(_hook)
target = sys.argv[1]
sys.argv = sys.argv[1:]
rc = 0
try:
    runpy.run_path(target, run_name="__main__")
except SystemExit as exc:
    code = exc.code
    rc = code if isinstance(code, int) else (0 if code is None else 1)
sys.stderr.write("\n__AUDIT__" + json.dumps({"rc": rc, "opens": opens, "spawns": spawns}) + "\n")
"""


def _audit(
    script: str,
    args: list[str],
    stdin: str,
    env: dict,
    cwd: Path | None = None,
) -> dict:
    proc = subprocess.run(
        [sys.executable, "-c", AUDIT_WRAPPER, str(SKILL_DIR / script), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd) if cwd is not None else str(SKILL_DIR),
    )
    marker = "__AUDIT__"
    assert marker in proc.stderr, f"{script}: audit record missing\n{proc.stderr}"
    head, tail = proc.stderr.rsplit(marker, 1)
    assert "Traceback" not in head, f"{script} crashed:\n{head}"
    payload = json.loads(tail.strip())
    payload["stdout"] = proc.stdout
    payload["stderr"] = head
    return payload


def _primary_opens(opens: list[str]) -> list[str]:
    return [p for p in opens if _under_primary(p)]


def _primary_spawns(spawns: list[dict]) -> list[dict]:
    """F4: a primary-clone spawn is one whose argv names the primary (a
    `git -C <primary>` token, however deep) OR whose Popen `cwd` is the
    primary (a spawn that reaches it purely through its working directory,
    with no path in argv at all)."""
    return [
        s for s in spawns
        if any(_under_primary(a) for a in s["argv"]) or (s["cwd"] is not None and _under_primary(s["cwd"]))
    ]


def _redirected_env(root: Path, **extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("TERM_PROGRAM", "GIT_GUARD_ALLOW_PUSH_REPOS")}
    env = {k: v for k, v in env.items() if not k.startswith("CMUX_")}
    env["HARNESS_ROOT"] = str(root)
    env.update(extra)
    return env


# ---------------------------------------------------------------------------
# S5 — the path print resolves everything inside the fixture
# ---------------------------------------------------------------------------


def test_the_path_print_resolves_every_root_scoped_key_inside_the_fixture(tmp_path):
    root = _throwaway_root(tmp_path)
    result = _audit("harness_paths.py", ["--json"], "", _redirected_env(root))
    assert result["rc"] == 0, result["stderr"]
    printed = json.loads(result["stdout"])
    for key in ROOT_SCOPED_KEYS:
        assert printed[key] == str(root) or printed[key].startswith(f"{root}/"), (
            f"{key} resolved outside the fixture: {printed[key]}"
        )
    assert printed["sot_path"] == f"{root}/roadmaps/wave-current.md"
    assert printed["needs_you_path"] == f"{root}/roadmaps/needs-you.md"
    assert printed["calibration_sot"] == f"{root}/roadmaps/calibration.md"
    assert printed["autonomy_adr"] == f"{root}/decisions/0020-session-autonomy-recalibration.md"
    # The ladder's classes are core: found by the ordered search, not under the instance root.
    assert printed["trust_ladder_standard"] == str(CORE_TRUST_LADDER)
    assert _primary_opens(result["opens"]) == []
    assert result["spawns"] == [
        {
            "argv": [
                "git",
                "-C",
                str(root),
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            ],
            "cwd": None,
        }
    ]


# ---------------------------------------------------------------------------
# S2 — strict print: absent root → refusal, never the primary checkout
# ---------------------------------------------------------------------------


def test_the_strict_print_refuses_without_a_root_and_prints_no_path():
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    result = _audit("harness_paths.py", ["--require-root"], "", env)
    assert result["rc"] == 2
    assert result["stdout"] == ""
    assert "HARNESS_ROOT=" in result["stderr"]
    assert "harness_root.root" in result["stderr"]
    assert _primary_opens(result["opens"]) == []


def test_the_strict_print_resolves_normally_once_a_root_is_named(tmp_path):
    root = _throwaway_root(tmp_path)
    result = _audit("harness_paths.py", ["--require-root", "sot_path"], "", _redirected_env(root))
    assert result["rc"] == 0, result["stderr"]
    assert result["stdout"] == f"{root}/roadmaps/wave-current.md\n"


def test_resolve_paths_raises_the_named_error_under_strict_resolution(monkeypatch, tmp_path):
    import harness_paths

    monkeypatch.delenv("HARNESS_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(harness_paths.harness_root.HarnessRootAbsent):
        harness_paths.resolve_paths(require_root=True)


# ---------------------------------------------------------------------------
# S3 — the guard pin derives from the fixture's own origin remote
# ---------------------------------------------------------------------------


def test_guard_pin_prints_the_identity_of_the_fixtures_origin_remote(tmp_path):
    root = _throwaway_root(tmp_path)
    result = _audit("headless_close.py", ["guard-pin"], "", _redirected_env(root))
    assert result["rc"] == 0, result["stderr"]
    assert result["stdout"] == f"{FIXTURE_IDENTITY}\n"
    assert _primary_opens(result["opens"]) == []
    assert _primary_spawns(result["spawns"]) == []
    git_calls = [s["argv"] for s in result["spawns"] if s["argv"] and s["argv"][0] == "git"]
    assert git_calls == [
        [
            "git",
            "-C",
            str(root),
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        ],
        ["git", "-C", str(root), "remote", "get-url", "--push", "--all", "origin"],
    ]


def test_guard_pin_prints_one_comma_joined_line_for_a_multi_pushurl_origin(tmp_path):
    """F2 (grok): `guard-pin` used to print one identity per line — a
    multi-pushurl origin (git pushes to every pushurl a remote has) made its
    own documented wrapper recipe, `export GIT_GUARD_ALLOW_PUSH_REPOS="$(…
    guard-pin)"`, capture only the FIRST identity. The fix is one
    comma-joined line, `pin_covers`'s own list shape."""
    root = _throwaway_root(tmp_path)
    second = "github.com/example/second"
    # Re-add the original pushurl explicitly, THEN the second — `set-url
    # --add --push` on a remote with no prior explicit pushurl REPLACES the
    # implicit fetch-url-as-pushurl fallback rather than appending to it.
    _git(root, "remote", "set-url", "--add", "--push", "origin", FIXTURE_REMOTE_URL)
    _git(root, "remote", "set-url", "--add", "--push", "origin", "git@github.com:example/second.git")
    result = _audit("headless_close.py", ["guard-pin"], "", _redirected_env(root))
    assert result["rc"] == 0, result["stderr"]
    assert result["stdout"] == f"{FIXTURE_IDENTITY},{second}\n"
    assert result["stdout"].strip().count("\n") == 0


def test_guard_pin_exits_2_when_the_root_has_no_origin_remote(tmp_path):
    root = _throwaway_root(tmp_path, remote_url=None)
    result = _audit("headless_close.py", ["guard-pin"], "", _redirected_env(root))
    assert result["rc"] == 2
    assert result["stdout"] == ""
    assert "origin" in result["stderr"]


def test_guard_pin_exits_2_when_the_origin_remote_is_not_on_an_approved_host(tmp_path):
    root = _throwaway_root(tmp_path, remote_url="git@gitlab.com:example/throwaway.git")
    result = _audit("headless_close.py", ["guard-pin"], "", _redirected_env(root))
    assert result["rc"] == 2
    assert result["stdout"] == ""


def test_guard_pin_refuses_without_a_root_and_spawns_no_git_call_against_the_primary(
    tmp_path,
):
    """A `git rev-parse` probe of cwd is unavoidable for checkout discovery.
    The proof is that none of those calls target the primary clone:
    `require_root=True` raises `HarnessRootAbsent` before any root is handed
    to `root_identities_for`."""
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    result = _audit("headless_close.py", ["guard-pin"], "", env)
    assert result["rc"] == 2
    assert result["stdout"] == ""
    assert "HARNESS_ROOT=" in result["stderr"]
    assert "harness_root.root" in result["stderr"]
    assert _primary_opens(result["opens"]) == []
    assert _primary_spawns(result["spawns"]) == []


def test_guard_pin_refuses_a_foreign_origin_checkout(tmp_path):
    """A cwd checkout with `roadmaps/wave-current.md` and a different origin
    than the default root must not become the guard-pin identity."""
    home = tmp_path / "home"
    home.mkdir()
    primary = home / "foundry"
    (primary / "roadmaps").mkdir(parents=True)
    (primary / "roadmaps" / "wave-current.md").write_text("# SoT\n", encoding="utf-8")
    _git(primary, "init", "-q")
    _git(primary, "remote", "add", "origin", "git@github.com:example/foundry.git")
    foreign = _throwaway_root(tmp_path)
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    env["HOME"] = str(home)
    result = _audit("headless_close.py", ["guard-pin"], "", env, cwd=foreign)
    assert result["rc"] == 2
    assert result["stdout"] == ""
    assert FIXTURE_IDENTITY not in result["stdout"]
    assert "HARNESS_ROOT=" in result["stderr"]

# ---------------------------------------------------------------------------
# S4 — push-gate: pin re-pointed → push; pin left on the primary clone → stop
# ---------------------------------------------------------------------------


def _push_gate(root: Path, pin: str | None) -> dict:
    env = _redirected_env(root)
    env_json: dict = {"PATH": env.get("PATH", "/usr/bin")}
    if pin is not None:
        env_json["GIT_GUARD_ALLOW_PUSH_REPOS"] = pin
    return _audit(
        "headless_close.py",
        [
            "push-gate",
            "--env-json",
            json.dumps(env_json),
            "--guard-source-text",
            GUARD_WITH_BX10,
            "--diff-path",
            "/fixture/close.diff",
        ],
        "",
        env,
    )


def test_push_gate_pushes_when_the_pin_is_re_pointed_to_the_fixture(tmp_path):
    root = _throwaway_root(tmp_path)
    result = _push_gate(root, FIXTURE_IDENTITY)
    assert result["rc"] == 0, result["stdout"] + result["stderr"]
    assert result["stdout"].startswith("push: push")
    assert f"{root}/decisions/0020-session-autonomy-recalibration.md" in result["opens"]
    assert _primary_opens(result["opens"]) == []
    assert _primary_spawns(result["spawns"]) == []


def test_push_gate_stops_and_names_the_fix_when_the_pin_still_points_at_the_primary_clone(tmp_path):
    root = _throwaway_root(tmp_path)
    result = _push_gate(root, PRIMARY_IDENTITY)
    assert result["rc"] == 2
    assert result["stdout"].startswith("push: STOP-AND-REPORT")
    assert f"set GIT_GUARD_ALLOW_PUSH_REPOS={FIXTURE_IDENTITY}" in result["stdout"]
    assert _primary_opens(result["opens"]) == []


def test_push_gate_stops_when_the_pin_is_unset(tmp_path):
    root = _throwaway_root(tmp_path)
    result = _push_gate(root, None)
    assert result["rc"] == 2
    assert "GIT_GUARD_ALLOW_PUSH_REPOS is unset" in result["stdout"]
    assert f"set GIT_GUARD_ALLOW_PUSH_REPOS={FIXTURE_IDENTITY}" in result["stdout"]


def test_push_gate_reads_the_pin_from_the_process_env_when_no_env_json_is_given(tmp_path):
    root = _throwaway_root(tmp_path)
    env = _redirected_env(root, GIT_GUARD_ALLOW_PUSH_REPOS=FIXTURE_IDENTITY)
    result = _audit(
        "headless_close.py",
        ["push-gate", "--guard-source-text", GUARD_WITH_BX10],
        "",
        env,
    )
    assert result["rc"] == 0, result["stdout"] + result["stderr"]
    assert result["stdout"].startswith("push: push")


def test_an_explicit_pin_scope_argument_wins_over_the_env(tmp_path):
    root = _throwaway_root(tmp_path)
    env = _redirected_env(root, GIT_GUARD_ALLOW_PUSH_REPOS=PRIMARY_IDENTITY)
    result = _audit(
        "headless_close.py",
        ["push-gate", "--guard-source-text", GUARD_WITH_BX10, "--pin-scope", FIXTURE_IDENTITY],
        "",
        env,
    )
    assert result["rc"] == 0, result["stdout"] + result["stderr"]


def test_push_gate_spawns_no_git_call_against_the_primary_when_no_root_is_named(
    tmp_path,
):
    """A `git rev-parse` probe of cwd is unavoidable for checkout discovery.
    `require_root=True` here degrades to `root_identities=()` (push_gate's
    EXISTING "could not be resolved" blocker fires, unchanged wording)
    without spawning the identity `git` call against the primary.
    `--adr-source-text` sidesteps the separate ADR-default read so this
    test stays about root_identities alone."""
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_ROOT"}
    result = _audit(
        "headless_close.py",
        [
            "push-gate",
            "--env-json",
            "{}",
            "--guard-source-text",
            GUARD_WITH_BX10,
            "--adr-source-text",
            "STATUS: RATIFIED",
        ],
        "",
        env,
    )
    assert result["rc"] == 2, result["stdout"]
    assert "push remote could not be resolved" in result["stdout"]
    assert _primary_spawns(result["spawns"]) == []
    assert _primary_opens(result["opens"]) == []


# ---------------------------------------------------------------------------
# S5 — every rail at its real entrypoint, under the redirect
# ---------------------------------------------------------------------------


def test_every_rail_under_the_redirect_opens_nothing_under_the_primary_clone(tmp_path):
    """F5 (grok): the old body only asserted `rc in (0, 1, 2)` (near-tautological)
    and a NEGATIVE "nothing under the primary" — both trivially true of a rail
    that opened and spawned nothing at all, so a broken audit hook (or a rail
    that silently no-ops) would pass unnoticed. Strengthened two ways: (1)
    EVERY rail's `opens` list must be non-empty — real per-process activity
    (stdlib imports at minimum) is observed, proving the hook actually ran,
    not a vacuous empty-list pass; (2) the two checks `_rail_invocations`
    hands an explicit fixture-file argv (the other eight read stdin only,
    by design — the S6 census this suite is named for: none of the 10
    rail/check/gate scripts open a root path) must show THAT exact fixture
    path among their opens — a concrete, path-level proof of "ran against
    the fixture", not just "opened something"."""
    root = _throwaway_root(tmp_path)
    sys.path.insert(0, str(SKILL_DIR.parent / "_lib"))
    from ledger.store import open_ledger
    from ledger.verbs.spec import set_spec

    db = tmp_path / "ledger.db"
    with open_ledger(db) as lg:
        lg.append(kind="item.created", item_id="X1", idempotency_key="fixture:X1",
                  payload={"type": "ticket", "title": "Redirected readiness fixture"})
        set_spec(lg, "X1", {"title": "Redirected readiness fixture",
                 "size": "S", "merge_class": "MC-2", "body_md":
                 '**X1**\ncontract: v3\nINTENT: CONFIRMED\n'
                 'ORIGIN: verbatim-Andrew "Hold the sample entry." (fixture, 2026-03-04)\n'
                 'GOAL: RELIABILITY — fixture\nOUTCOME: fixture reads READY\n'
                 'QUESTIONS: none\nDECISIONS: none yet\n'})
    env = _redirected_env(root)
    fixture_arg_path = {
        "close_records_rail.py": str(tmp_path / "stamp.txt"),
        "readiness_gate.py": str(db),
    }
    for script, args, stdin in _rail_invocations(tmp_path):
        if script == "readiness_gate.py":
            args = ["check", "--item", "X1", "--db", str(db)]
        result = _audit(script, args, stdin, env)
        if script == "readiness_gate.py":
            assert result["rc"] == 0, result["stdout"] + result["stderr"]
            assert result["stdout"].startswith("READY\n")
        assert result["rc"] in (0, 1, 2), f"{script} exited {result['rc']}"
        assert result["opens"], f"{script}: the audit hook observed nothing at all — a vacuous run"
        assert _primary_opens(result["opens"]) == [], f"{script} opened the primary checkout"
        assert _primary_spawns(result["spawns"]) == [], f"{script} spawned against the primary checkout"
        wanted = fixture_arg_path.get(script)
        if wanted:
            assert wanted in result["opens"], f"{script} never opened its own fixture input {wanted}"


def test_the_primary_clone_audit_actually_detects_a_stray_spawn_against_it(tmp_path):
    """F4 negative control: proves `_primary_spawns` is not vacuously empty
    by planting BOTH shapes of a stray primary-clone spawn — a `git -C
    <primary>` argv token (no trailing slash, the real argv shape) and a
    Popen `cwd=<primary>` (no primary path in argv at all) — in a throwaway
    script run under the SAME audit machinery every other test here trusts,
    and asserting the detector catches both."""
    primary = PRIMARY_CLONE_PREFIXES[0]
    stray = tmp_path / "stray_rail.py"
    stray.write_text(
        "import subprocess, sys\n"
        "try:\n"
        f"    subprocess.run(['git', '-C', {primary!r}, 'status'], capture_output=True, check=False)\n"
        "except Exception:\n"
        "    pass\n"
        "try:\n"
        f"    subprocess.run([sys.executable, '-c', 'pass'], cwd={primary!r}, capture_output=True, check=False)\n"
        "except Exception:\n"
        "    pass\n",
        encoding="utf-8",
    )
    result = _audit(str(stray), [], "", dict(os.environ))
    caught = _primary_spawns(result["spawns"])
    assert len(caught) == 2, (
        f"the audit missed a stray primary-clone spawn (argv token or cwd=) — F4: {result['spawns']}"
    )
