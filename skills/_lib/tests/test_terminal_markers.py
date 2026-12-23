"""The shared declaration grammar and isolated guard-reader entry point."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

LIB = Path(__file__).resolve().parents[1]
READER = LIB / "terminal_markers.py"
PARITY = json.loads((LIB / "tests/fixtures/terminal_markers_parity.json").read_text())
spec = importlib.util.spec_from_file_location("terminal_markers_test", READER)
markers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(markers)


@pytest.fixture
def declaration(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = tmp_path / "config/claude-toolkit/terminal-markers.json"
    path.parent.mkdir(parents=True)
    return path


def _write(path, text):
    # Declarations are never placed outside pytest's temporary directory.
    with path.open("w", encoding="utf-8") as stream:
        path.chmod(0o600)
        stream.write(text)


def _names():
    return subprocess.run(
        [sys.executable, "-I", str(READER), "names"],
        capture_output=True, text=True, timeout=10,
    )


@pytest.mark.parametrize("case", PARITY, ids=lambda c: c["id"])
def test_reader_parity(case, declaration):
    text = case["declaration_text"]
    if text is not None:
        _write(declaration, text)
    refusal = case["expected_refusal"]
    if refusal:
        with pytest.raises(markers.TerminalMarkersError, match=refusal) as exc:
            markers.effective_prefixes()
        assert str(declaration) in str(exc.value)
    else:
        assert markers.effective_prefixes() == tuple(case["expected_prefixes"])
    result = _names()
    assert result.returncode == (2 if refusal else 0), result.stderr
    if refusal:
        assert result.stdout == ""
        assert str(declaration) in result.stderr
        assert refusal in result.stderr
    else:
        assert result.stderr == ""
        assert result.stdout.splitlines() == case["expected_prefixes"]


def test_additive_only_and_read_on_each_call(declaration):
    _write(declaration, '{"prefixes":["PANE_","CMUX_","PANE_","OTHER_"]}')
    assert markers.effective_prefixes() == ("CMUX_", "PANE_", "OTHER_")
    _write(declaration, '{"prefixes":[]}')
    assert markers.effective_prefixes() == ("CMUX_",)


@pytest.mark.parametrize("kind", ["symlink", "dangling-symlink", "directory", "fifo"])
def test_nonregular_declaration_refuses(kind, declaration):
    if kind == "directory":
        declaration.mkdir()
    elif kind == "fifo":
        os.mkfifo(declaration, 0o600)
    else:
        target = declaration.with_name("target.json")
        if kind == "symlink":
            _write(target, '{"prefixes":[]}')
        declaration.symlink_to(target)
    result = _names()
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == ""
    assert str(declaration) in result.stderr
    assert ("not a regular file" if kind in {"directory", "fifo"}
            else "could not read declaration") in result.stderr


def test_unreadable_declaration_refuses(declaration, monkeypatch, capsys):
    _write(declaration, '{"prefixes":[]}')

    def denied(*args, **kwargs):
        raise PermissionError("read denied")

    # Real I/O boundary, deterministic even when the suite runs as root.
    monkeypatch.setattr(markers.os, "open", denied)
    assert markers._main(["names"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert str(declaration) in captured.err
    assert "could not read declaration" in captured.err


def test_read_error_after_open_refuses(declaration, monkeypatch, capsys):
    _write(declaration, '{"prefixes":[]}')

    real_os = markers.os

    class FailingFstatOs:
        """The reader's own os reference, with only fstat failing.

        Patching the global os module would also stub the fstat that pytest's
        timeout plugin calls during the test.
        """

        def __getattr__(self, name):
            return getattr(real_os, name)

        @staticmethod
        def fstat(*args):
            raise OSError("descriptor read failed")

    monkeypatch.setattr(markers, "os", FailingFstatOs())
    assert markers._main(["names"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert str(declaration) in captured.err
    assert "could not read declaration" in captured.err


def test_invalid_utf8_refuses(declaration):
    declaration.touch(mode=0o600)
    declaration.write_bytes(b'\xff')
    result = _names()
    assert result.returncode == 2
    assert result.stdout == ""
    assert str(declaration) in result.stderr
    assert "invalid UTF-8 JSON" in result.stderr


def test_existing_override_location_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    path = tmp_path / ".config/claude-toolkit/terminal-markers.json"
    path.parent.mkdir(parents=True)
    _write(path, '{"prefixes":["PANE_"]}')
    assert markers.effective_prefixes() == ("CMUX_", "PANE_")
