"""What the roadmap import tests share: the parser path and two ledger helpers."""
from __future__ import annotations

from pathlib import Path

from ledger.store import open_ledger

ROOT = Path(__file__).resolve().parents[3]
PARSER = ROOT / "skills" / "_lib" / "roadmap_parser.py"


def seed_legacy_ticket(db: Path, source: Path, filename: str, row_id: str,
                       title: str, line: int = 1) -> str:
    """Create ``rm-<row_id>`` the way the earlier importer did for ``filename``:
    its legacy created key and locator. Returns the item id."""
    from ledger_import.importer import item_created_event, source_identity, source_locator

    path = source / filename
    identity = source_identity(path)
    event = item_created_event(
        item_id=f"rm-{row_id}", item_type="ticket", title=title,
        source=source_locator(path, line, identity=identity),
        rel=identity[0], anchor=f"rm-{row_id}")
    lg = open_ledger(db)
    try:
        lg.append(kind=event.kind, payload=event.payload, item_id=event.item_id,
                  idempotency_key=event.idempotency_key, channel="roadmap",
                  provenance_class="imported", actor="tester", harness="pytest")
    finally:
        lg.close()
    return event.item_id


def _import_main(monkeypatch, argv):
    import io
    from contextlib import redirect_stderr, redirect_stdout
    from ledger_import.import_cli import main

    monkeypatch.setenv("LEDGER_HARNESS", "pytest")
    monkeypatch.setenv("LEDGER_AGENT", "tester")
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv), roadmap_parser=PARSER)
    return code, out.getvalue(), err.getvalue()
