"""The close socket starts only the registered program or the ledger helper."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from test_loop_adapter import H1, ROW_ITEM, ROOT, Rig

SOCKET = ROOT / "scripts/session-launch.sh"
EMPTY = "--no-worked-rows"


@pytest.fixture
def options(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("LEDGER_DB", raising=False)
    monkeypatch.delenv("ROW_ITEM_TEST_HOOK", raising=False)
    brief = tmp_path / "packet's bytes"
    brief.write_bytes(b"packet\r\n\xff")
    return ["--harness", "claude", "--model", "a model", "--name", "close $1",
            "--brief", str(brief), "--scratch", str(tmp_path / "shared scratch"),
            "--cwd", str(tmp_path)]


def declare(text):
    folder = Path(os.environ["XDG_CONFIG_HOME"]) / "harness-core"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session-launch.json").write_text(text)


def invoke(*args):
    return subprocess.run([SOCKET, "close", *args], text=True, capture_output=True, timeout=30)


@pytest.fixture
def observed(monkeypatch):
    return observe(monkeypatch)


def observe(monkeypatch):
    spec = importlib.util.spec_from_file_location("socket_under_test", SOCKET.with_name("session_launch.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []
    for name in dir(os):
        if name.startswith("exec"):
            monkeypatch.setattr(os, name, lambda *a, **kw: pytest.fail(f"unexpected exec: {a}"))

    def watch(name, original):
        def record(argv, *args, **kwargs):
            assert str(argv[0]) == str(ROW_ITEM), f"unexpected process: {argv}"
            calls.append(name)
            return original(argv, *args, **kwargs)
        return record

    for name in ("run", "Popen"):
        monkeypatch.setattr(subprocess, name, watch(name, getattr(subprocess, name)))
    return module.main, calls


def expected(tmp_path, effort=(), clear=None):
    prompt = (f"Read {ROOT}/skills/session-handoff/SKILL.md in full and run that skill with --write. "
              f"Packet: {tmp_path}/packet's bytes. Shared scratch: {tmp_path}/shared scratch.")
    if clear:
        prompt += " Only after its delivery has succeeded and done.txt is written, run: " + shlex.join(clear)
    return ["claude", "--model", "a model", "--name", "close $1", *effort, prompt]


@pytest.mark.parametrize("effort", [[], ["--effort", "high"]])
def test_print_and_clear(tmp_path, options, effort, monkeypatch, capsys):
    rig = Rig(tmp_path)
    rig.file("R1")
    if effort:
        rig.take("R1", H1)
    else:
        rig.state("R1", "closed")
    monkeypatch.setenv("LEDGER_DB", str(rig.db))
    before = rig.events()
    with monkeypatch.context() as patch:
        # Observe only the socket itself, not fixture setup or the pasted command.
        main, calls = observe(patch)
        assert main(["close", "R1", *options, *effort]) == 0
        assert calls == ["run", "Popen"]
    out = capsys.readouterr()
    assert out.err == ""
    packet = hashlib.sha256(b"packet\r\n\xff").hexdigest()[:16]
    clear = ["bash", str(ROW_ITEM), "note", "R1", "--key", f"close-done:{packet}",
             f"close done: packet={packet}", "--db", str(rig.db), "--harness", "claude-code", "--agent", "close"]
    assert len(out.out.splitlines()) == 1
    words = shlex.split(out.out)
    assert words == ["cd", str(tmp_path), "&&", *expected(tmp_path, effort, clear)]
    owed, = rig.events()[len(before):]
    assert (owed.kind, owed.item_id, owed.idempotency_key) == ("item.note", "R1", f"row-item:note:R1:close-owed%3A{packet}")
    assert owed.payload == {"text": f"close owed: packet={tmp_path}/packet's bytes scratch={tmp_path}/shared scratch dir={tmp_path}"}
    subprocess.run(shlex.split(words[-1].split("run: ")[-1]), check=True)
    done, = rig.events()[len(before) + 1:]
    assert done.idempotency_key == f"row-item:note:R1:close-done%3A{packet}"
    assert done.payload == {"text": f"close done: packet={packet}"}


def test_no_rows(options, tmp_path, observed, capsys):
    main, calls = observed
    for declaration in (None, '{"launcher": null}'):
        if declaration:
            declare(declaration)
        assert main(["close", EMPTY, *options]) == 0
        output = capsys.readouterr()
        assert not output.err and len(output.out.splitlines()) == 1
        assert shlex.split(output.out) == ["cd", str(tmp_path), "&&", *expected(tmp_path)]
        assert calls == []


@pytest.fixture
def stub(tmp_path, options):
    launcher = tmp_path / "launch stub"
    marker = tmp_path / "arguments"
    launcher.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {shlex.quote(str(marker))}\nexit 17\n")
    launcher.chmod(0o755)
    declare(json.dumps({"launcher": str(launcher)}))
    return marker


def test_registered(options, stub, tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    rig.file("R1")
    before = rig.events()
    options += ["--opaque", "two words", "--dry-run"]
    for item in (EMPTY, "R1", "R1"):
        result = invoke(item, *options)
        assert result.returncode == 17, result.stderr
        assert stub.read_text().splitlines() == ["launch", "--kind", "CLOSE", *options]
        assert rig.events() == before
        if item == "R1":
            monkeypatch.setenv("LEDGER_DB", str(rig.db))


def test_declaration_reread_and_refused(tmp_path, options, observed, capsys):
    main, calls = observed
    for broken in ("{", "[]", "{}", '{"launcher":null,"extra":1}', '{"launcher":false}',
                   '{"launcher":"relative"}', '{"launcher":"/bad\\u0000path"}',
                   *(json.dumps({"launcher": str(p)}) for p in (tmp_path / "absent", tmp_path, options[7]))):
        declare(broken)
        assert main(["close", EMPTY, *options]) == 2, broken
        output = capsys.readouterr()
        assert output.err.startswith("session_launch_declaration_invalid "), broken
        assert output.out == "" and calls == []


def test_selector_and_kind(options, tmp_path, observed, capsys):
    main, calls = observed
    for launcher in (None, str(ROW_ITEM)):
        declare(json.dumps({"launcher": launcher}))
        for args in ([], options, ["R1", EMPTY], [EMPTY, "R1"], [EMPTY, EMPTY],
                     ["R1", "--kind", "other"], [EMPTY, "--kind=other"]):
            assert main(["close", *args]) == 2, args
            output = capsys.readouterr()
            assert output.err.startswith("session_launch_usage"), args
            assert output.out == "" and calls == []


def test_options_refuse_without_writes(options, tmp_path, observed, capsys, monkeypatch):
    main, calls = observed
    monkeypatch.setenv("LEDGER_DB", options[7])
    for flag, value in (("--harness", "omp"), ("--model", "bad\nvalue"), ("--name", "a\tb"),
                        ("--scratch", "relative"), ("--brief", "packet"), ("--brief", str(tmp_path)),
                        ("--brief", str(tmp_path / "missing")), ("--brief", "/dev/null"), ("--cwd", "relative"),
                        ("--worktree", "repo:/dir"), ("--worktree", "/repo:dir"), ("--worktree", "/repo")):
        args = options[:-2] + [flag, value] if flag == "--worktree" else options.copy()
        args[args.index(flag) + 1] = value
        assert main(["close", "R1", *args]) == 2
        output = capsys.readouterr()
        assert output.err.strip() == f"session_launch_usage {flag}"
        assert output.out == "" and calls == []
    for args in (options[:-2], options[:-1], options[2:], options + ["--cwd", "/"],
                 options + ["--worktree", "/a:/b"], options + ["--extra", "x"], options + ["--effort"]):
        assert main(["close", "R1", *args]) == 2
        output = capsys.readouterr()
        assert output.err.startswith("session_launch_usage ")
        assert output.out == "" and calls == []


def test_no_ledger(options, tmp_path, monkeypatch, observed, capsys):
    main, calls = observed
    for db in (None, "relative", str(tmp_path), str(tmp_path / "missing")):
        if db:
            monkeypatch.setenv("LEDGER_DB", db)
        assert main(["close", "R1", *options]) == 2
        output = capsys.readouterr()
        assert output.err.strip() == "session_launch_no_ledger"
        assert output.out == "" and calls == []


def test_worktree(options, tmp_path):
    folder = tmp_path / "feature one"
    args = [EMPTY, *options[:-2], "--worktree", f"{tmp_path}:{folder}"]
    prefix = ["git", "-C", str(tmp_path), "worktree", "add", "-b", folder.name, str(folder), "origin/main", "&&"]
    for start in (prefix, []):
        result = invoke(*args)
        assert result.returncode == 0, result.stderr
        assert shlex.split(result.stdout) == [*start, "cd", str(folder), "&&", *expected(tmp_path)]
        folder.mkdir(exist_ok=True)


def test_retry_and_conflict(options, tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    rig.file("R1")
    monkeypatch.setenv("LEDGER_DB", str(rig.db))
    before = rig.events()
    # Two callers can race after a lost response. Both must see one debt.
    with subprocess.Popen([SOCKET, "close", "R1", *options], stdout=subprocess.PIPE, text=True) as peer:
        first = invoke("R1", *options)
        output, _ = peer.communicate(timeout=30)
    assert first.returncode == peer.returncode == 0, first.stderr
    assert output == first.stdout
    after = rig.events()
    assert len(after) == len(before) + 1
    again = invoke("R1", *options)
    assert again.returncode == 0 and again.stdout == first.stdout
    for item, error in (("R1", "row_item_key_conflict"), ("UNKNOWN", "row_item_not_found")):
        result = invoke(item, *options[:-1], str(tmp_path / "different"))
        assert result.returncode == 3, result.stderr
        assert result.stderr.startswith(error + " ")
        assert result.stderr.endswith(f"session_launch_not_recorded {item}\n")
        assert len(result.stdout.splitlines()) == 1 and "close-done:" in result.stdout
    assert rig.events() == after


def refuses(observed, capsys, args, line):
    main, calls = observed
    assert main(args) == 2
    output = capsys.readouterr()
    assert output.err == line + "\n"
    assert output.out == "" and calls == []


def test_unknown_key_beside_a_usable_launcher(options, stub, tmp_path, observed, capsys):
    declare(json.dumps({"launcher": str(tmp_path / "launch stub"), "extra": 1}))
    refuses(observed, capsys, ["close", EMPTY, *options], "session_launch_declaration_invalid unknown key")


def test_relative_launcher_that_exists(options, stub, tmp_path, observed, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    declare(json.dumps({"launcher": "launch stub"}))
    refuses(observed, capsys, ["close", EMPTY, *options],
            "session_launch_declaration_invalid launcher must be an absolute path")


@pytest.mark.parametrize("verb, item", [("open", "R1"), ("close", ""), ("close", "-x"), ("close", "R\n1")],
                         ids=["other-verb", "empty-item", "hyphen-item", "newline-item"])
def test_verb_and_item_shape(verb, item, options, stub, observed, capsys):
    # The usable launcher would start if either check let the words through.
    refuses(observed, capsys, [verb, item, *options], "session_launch_usage")


@pytest.mark.parametrize("flag, value", [("--name", ""), ("--model", "--name")], ids=["empty", "flag-as-value"])
def test_option_without_a_value(flag, value, options, observed, capsys):
    options[options.index(flag) + 1] = value
    refuses(observed, capsys, ["close", EMPTY, *options], f"session_launch_usage {flag}")


@pytest.mark.parametrize("folder, name", [("", "ledger"), ("{}/", "ledger\n1")], ids=["relative", "control-character"])
def test_unsafe_ledger_path_that_exists(folder, name, options, tmp_path, observed, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / name).touch()
    monkeypatch.setenv("LEDGER_DB", folder.format(tmp_path) + name)
    refuses(observed, capsys, ["close", "R1", *options], "session_launch_no_ledger")


def test_helper_cannot_start(options, tmp_path, monkeypatch):
    # A checkout without the ledger helper, so the start itself fails.
    checkout = tmp_path / "checkout"
    for name in ("scripts/session-launch.sh", "scripts/session_launch.py", "skills/_lib/overrides.py"):
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, checkout / name)
    monkeypatch.setenv("LEDGER_DB", options[7])
    result = subprocess.run([checkout / "scripts/session-launch.sh", "close", "R1", *options],
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 3, result.stderr
    cause, line = result.stderr.splitlines()
    assert str(checkout / "scripts/row-item.sh") in cause
    assert line == "session_launch_not_recorded R1"
    assert len(result.stdout.splitlines()) == 1 and "close-done:" in result.stdout
