"""``ledger import --apply`` cannot impersonate the internal item-loop writer.

The ledger's own suite proves that its generic CLI writers cannot write
loop-reserved events or unlock the reserved work notes. The import verb lives
outside the ledger (``ledger_import``) and joins the command as a plugin, so
the same check for it lives here. Every ledger is built under tmp_path.
"""
from __future__ import annotations

import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ledger.loop import manage_item  # noqa: E402
from ledger.store import open_ledger  # noqa: E402
from ledger.verbs import discover_verbs  # noqa: E402
from ledger_import.import_cli import VERB, main  # noqa: E402

NEEDS_YOU = (
    "# NEEDS-YOU\n\n"
    "## Open asks\n\n"
    "### NY-900 — Imported boundary fixture\n"
    "- default: Keep the boundary unchanged\n"
    "- key: import-boundary\n"
)


def invoke(monkeypatch, db: str, *args: str) -> tuple[int, str, str]:
    monkeypatch.setenv("LEDGER_HARNESS", "foreign-writer")
    monkeypatch.setenv("LEDGER_AGENT", "item-loop")
    monkeypatch.setenv("LEDGER_MODEL", "forged-model")
    monkeypatch.setenv("LEDGER_SESSION", "forged-session")
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["--db", db, *args])
    return code, out.getvalue(), err.getvalue()


def test_import_is_a_plugin_writer_the_ledger_does_not_list() -> None:
    assert VERB.name == "import"
    assert "import" not in discover_verbs()


@pytest.mark.parametrize("repeats", (1, 2))
def test_import_apply_writes_no_loop_event_and_unlocks_no_reserved_note(
    tmp_path: Path, monkeypatch, repeats: int
) -> None:
    db = str(tmp_path / "ledger.db")
    code, _out, err = invoke(
        monkeypatch, db, "new", "--id", "item-1", "--type", "ticket", "--title", "Loop item"
    )
    assert code == 0, err
    with open_ledger(db) as ledger:
        managed = manage_item(ledger, "item-1", idempotency_key="manage:item-1")
    source = tmp_path / "needs-you.md"
    source.write_text(NEEDS_YOU, encoding="utf-8")

    appended = 0
    event_ids: set[int] = set()
    for _ in range(repeats):
        code, out, err = invoke(
            monkeypatch, db, "--json", "import", "--apply", "--needs-you", str(source)
        )
        assert code == 0, err
        data = json.loads(out)["data"]
        appended += data["appended"]
        event_ids.update(data["event_ids"])
        note_code, _note_out, note_err = invoke(
            monkeypatch, db, "note", "item-1", "--text", "work:merged pr=forged/repo#1"
        )
        assert note_code == 3, "import accepted a reserved work note"
        assert "reserved-note-prefix" in note_err

    assert appended > 0, "import --apply must append events from its source fixture"
    with open_ledger(db, create=False) as ledger:
        imported = [event for event in ledger.events() if event.id in event_ids]
        reserved = [event for event in ledger.events() if event.kind.startswith("loop.")]
    assert imported, "import --apply must return persisted event ids"
    assert not any(event.kind.startswith("loop.") for event in imported), (
        f"import wrote loop-reserved events: {imported}"
    )
    assert [event.id for event in reserved] == [managed.id]
