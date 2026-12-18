"""The guard boundary preserves local Claude and distinguishes skips from errors."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_lane_engine_identity import ROOT, engine, isolated_environment

SHELL = ROOT / "scripts/model-identity.sh"


def guard(function, model):
    return subprocess.run(["bash", "--noprofile", "--norc", "-c", 'source "$1"; "$2" "$3"',
        "identity-test", str(SHELL), function, model], capture_output=True, text=True, timeout=10)


def test_source_inert():
    # Capture shell state before and after, excluding dynamic interpreter counters.
    # bash 3.2, the system bash on macOS, prints a bare `declare -p` in the `set` form:
    # NAME=value lines with no `declare` prefix, then every function body. The filter
    # below never matched that form, so the counters it names (BASH_LINENO, PIPESTATUS,
    # _) and the two function bodies the source defines, which `declare -F` checks
    # below, read as a change. Under bash 3 each variable is listed by name instead:
    # `declare -p NAME` prints the declare form, attributes included, that the filter
    # expects. There `compgen -v` also names three counters the bare `declare -p`
    # leaves out (HISTCMD, RANDOM, SECONDS); only those are dropped, by exact name.
    # bash 4 and later keep the bare `declare -p`.
    script = '''snapshot() {
    if [ "${BASH_VERSINFO[0]}" -ge 4 ]; then
        declare -p
    else
        declare -p $(compgen -v | grep -vxE 'HISTCMD|RANDOM|SECONDS')
    fi | grep -vE '^declare .* (BASH_|EPOCH|LINENO|PIPESTATUS|_|FUNCNAME|BASH_SOURCE|BASH_LINENO)'
    alias -p
    set +o
    shopt -p
    trap -p
}
snapshot > "$2/before"
source "$1" > "$2/stdout" 2> "$2/stderr"
snapshot > "$2/after"
declare -F
'''
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        result = subprocess.run(["bash", "--noprofile", "--norc", "-c", script, "test", str(SHELL), directory], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == ["declare -f model_identity_family", "declare -f model_selector_drivable", "declare -f snapshot"]
        folder = Path(directory)
        assert (folder / "before").read_bytes() == (folder / "after").read_bytes(), "sourcing changed shell state"
        assert (folder / "stdout").read_bytes() == (folder / "stderr").read_bytes() == b""


@pytest.mark.parametrize("function,expected", [("model_identity_family", "anthropic\n"), ("model_selector_drivable", "")])
def test_claude_independent(function, expected):
    declaration = Path(os.environ["XDG_CONFIG_HOME"]) / "harness-core/second-family-engine.json"
    declaration.parent.mkdir(parents=True)
    declaration.write_text("broken")
    result = guard(function, "claude-opus-5-5")
    assert result.returncode == 0 and result.stdout == expected and result.stderr == "", "bare Claude must never resolve an engine"


def test_hosted_family(engine):
    engine.source = engine.source.replace('"family": "mineral"', '"family": "anthropic"')
    engine.pin()
    result = guard("model_identity_family", "gateway/claude-opus-5-5")
    assert result.returncode == 0 and result.stdout == "anthropic\n"


@pytest.mark.parametrize("model,token", [("gemini-3-pro", "gemini_pro_refused"),
    ("opencode-go/model-a", "pool_config_retired_pool"),
    ("forge::gemini-3-pro", "gemini_pro_refused"),
    (" forge::anvil.8 ", "lane_engine_request_invalid")])
def test_reviewer_skip(engine, model, token):
    result = guard("model_selector_drivable", model)
    assert result.returncode == 1, "a policy or selector-shape refusal skips the reviewer, never raises"
    assert result.stdout == "" and result.stderr.startswith(f"lane_engine: {token}: ")


def test_selector_drivable_and_nondrivable(engine):
    assert guard("model_selector_drivable", "forge::anvil.8").returncode == 0
    assert guard("model_selector_drivable", "not-a-pin").returncode == 1


def test_surfaces_policy_is_fatal(engine):
    engine.source = engine.source.replace('["quartz"]', '["quartz", "opencode-go"]')
    engine.pin()
    result = guard("model_selector_drivable", "forge::anvil.8")
    assert result.returncode == 2, "a surfaces defect is not a property of the reviewer selector"
    assert result.stdout == "" and "pool_config_retired_pool" in result.stderr


def test_exact_token_not_prose(engine, tmp_path, monkeypatch):
    # The shell passes the facade's exit status and refusal line through unread:
    # prose in a refusal detail never maps to a reviewer skip. The interpreter
    # executable is the shell's existing injection boundary; it answers the
    # `guard drivable` form the shell now runs.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    interpreter = bin_dir / "python3"
    interpreter.write_text(
        f"#!{sys.executable}\n"
        "import os,sys\n"
        "if sys.argv[3:5] == ['guard','drivable']:\n"
        "    print('lane_engine: lane_engine_contract_invalid: detail gemini_pro_refused', file=sys.stderr)\n"
        "    sys.exit(2)\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n"
    )
    interpreter.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    result = guard("model_selector_drivable", "forge::anvil.8")
    assert result.returncode == 2, "policy text in a contract detail must never map to a reviewer skip"
    assert result.stdout == "" and result.stderr.startswith("lane_engine: lane_engine_contract_invalid:")
    assert "gemini_pro_refused" in result.stderr


def test_contract_error_not_skip(engine):
    engine.manifest["entries"]["M"]["version"] = True
    engine.pin()
    result = guard("model_selector_drivable", "forge::anvil.8")
    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr.startswith("lane_engine: lane_engine_contract_invalid:")
