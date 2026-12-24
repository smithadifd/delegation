#!/usr/bin/env python3
"""Survey roadmap candidates beside ready items from an existing ledger."""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

_LIB = str(Path(__file__).resolve().parents[1] / '_lib')
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

SYNCED = 0
NOT_CONFIGURED = 2
REFUSED = 3
SURVEY_SKIP_LINE = 'ledger not configured; survey reads the roadmaps only'
SURVEY_REFUSED_PREFIX = 'ledger survey skipped: '


@dataclass(frozen=True)
class LedgerSurvey:
    status: int
    line: str
    ready: tuple[dict[str, Any], ...] = ()
    known: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SurveyResult:
    candidates: list[dict[str, Any]]
    ledger: LedgerSurvey


def resolve_db(explicit: str | Path | None, env: Mapping[str, str] | None) -> str | None:
    """`--db` first, then `LEDGER_DB`; `None` when neither is set."""
    if explicit:
        return str(explicit)
    value = (env or {}).get('LEDGER_DB') or ''
    return value or None


def _one_line(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return ' '.join(text.split())


_SPEC_FIELDS = ('title', 'body_md', 'acceptance', 'size', 'merge_class')


def _latest_specs(lg) -> dict[str, Mapping[str, Any]]:
    """Current spec payload per item; last event in id order wins."""
    specs: dict[str, Mapping[str, Any]] = {}
    for event in lg.events(kind='item.spec'):
        specs[event.item_id] = event.payload
    return specs


def _ledger_candidate(row: Mapping[str, Any],
                      spec: Mapping[str, Any] | None = None) -> dict[str, Any]:
    candidate: dict[str, Any] = {
        'origin': 'ledger', 'item_id': row['item_id'], 'type': row['type'],
        'title': row['title'], 'status': row['status'],
    }
    if spec:
        for key in _SPEC_FIELDS:
            value = spec.get(key)
            if value is not None:
                candidate[key] = value
        if spec.get('version') is not None:
            candidate['spec_version'] = spec['version']
        source = spec.get('source')
        if source:
            candidate['source'] = source
    return candidate


def survey_ledger(db: str | Path | None) -> LedgerSurvey:
    """The ledger's ready items (current spec when present) and every item's status.

    Read-only; never raises. A ledger-born item needs no roadmap block.
    """
    if not db:
        return LedgerSurvey(NOT_CONFIGURED, SURVEY_SKIP_LINE)
    try:
        from ledger.store import open_ledger_readonly

        with open_ledger_readonly(db) as lg:
            # Autocommit would let a close split the ready and known projections.
            conn = lg._conn  # the store exposes no read-transaction API
            conn.execute('BEGIN')
            try:
                specs = _latest_specs(lg)
                ready = tuple(
                    _ledger_candidate(row, specs.get(row['item_id']))
                    for row in lg.ready())
                known = {row['item_id']: row['status'] for row in lg.items_with_revision()}
            finally:
                conn.execute('ROLLBACK')
    except Exception as exc:  # reported and skipped, never raised
        return LedgerSurvey(REFUSED, SURVEY_REFUSED_PREFIX + _one_line(exc))
    return LedgerSurvey(SYNCED, f'ledger survey: ready={len(ready)} items={len(known)}',
                        ready, known)


def survey(roadmap: Sequence[Mapping[str, Any]], db: str | Path | None) -> SurveyResult:
    """Roadmap candidates, then ready ledger items with their current spec."""
    ledger = survey_ledger(db)
    candidates: list[dict[str, Any]] = []
    for item in roadmap:
        entry = {**item, 'origin': 'roadmap'}
        ident = str(item.get('id') or '')
        status = (ledger.known.get(ident) or ledger.known.get(f'rm-{ident}')) if ident else None
        if status:
            entry['ledger_status'] = status
        candidates.append(entry)
    candidates.extend(dict(item) for item in ledger.ready)
    return SurveyResult(candidates, ledger)


def _emit(line: str) -> None:
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.write(line + '\n')
        stream.flush()
    except (OSError, ValueError):
        pass


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    read = commands.add_parser('survey', help='list ready ledger items; no roadmap block required')
    read.add_argument('--db', help='ledger database (default: $LEDGER_DB)')
    read.add_argument('--roadmap-json', type=Path, help='a JSON list of roadmap candidates')
    args = parser.parse_args(argv)
    db = resolve_db(args.db, os.environ)
    roadmap: list[dict[str, Any]] = []
    if args.roadmap_json is not None:
        try:
            loaded = json.loads(args.roadmap_json.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError) as exc:
            parser.error(f'--roadmap-json unreadable: {_one_line(exc)}')
        if not isinstance(loaded, list) or not all(isinstance(item, dict) for item in loaded):
            parser.error('--roadmap-json must hold a JSON list of objects')
        roadmap = loaded
    result = survey(roadmap, db)
    sys.stdout.write(json.dumps(result.candidates, indent=2, sort_keys=True) + '\n')
    _emit(result.ledger.line)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
