"""The survey remains read-only, snapshot-consistent and byte-compatible."""
from pathlib import Path
import hashlib
import json
import sys

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / '_lib'))
import ledger_survey as survey
from ledger.store import Ledger, open_ledger
from ledger.verbs.spec import set_spec

ROADMAP = [{'id': 'SL40', 'title': 'Synthetic'}, {'id': 'SL41', 'title': 'Closed'},
           {'title': 'No id'}]
SPEC = {'title': 'Current title', 'body_md': 'Current body', 'acceptance': 'Runnable',
        'size': 'M', 'merge_class': 'MC-2'}


def seeded(tmp_path):
    db = tmp_path / 'ledger.db'
    with open_ledger(db) as lg:
        for ident in ('P1', 'P2', 'P3', 'rm-SL41'):
            lg.append(kind='item.created', item_id=ident, idempotency_key='seed:' + ident,
                      payload={'type': 'ticket', 'title': ident, 'status': 'open'})
        lg.append(kind='item.state', item_id='P3', idempotency_key='claimed',
                  payload={'status': 'claimed', 'owner': 'synthetic'})
        lg.append(kind='item.state', item_id='rm-SL41', idempotency_key='closed',
                  payload={'status': 'closed'})
    return db


def test_the_survey_returns_ledger_ready_items_beside_roadmap_items(tmp_path):
    db = seeded(tmp_path)
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    result = survey.survey(ROADMAP, db)
    assert result.ledger.status == survey.SYNCED
    assert result.ledger.line == 'ledger survey: ready=2 items=4'
    assert [c['origin'] for c in result.candidates] == ['roadmap'] * 3 + ['ledger'] * 2
    assert result.candidates[0] == {**ROADMAP[0], 'origin': 'roadmap'}
    assert result.candidates[1]['ledger_status'] == 'closed'
    assert 'ledger_status' not in result.candidates[2]
    assert sorted(c['item_id'] for c in result.candidates[3:]) == ['P1', 'P2']
    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest


def test_the_survey_reads_both_projections_from_one_snapshot(tmp_path, monkeypatch):
    db = seeded(tmp_path)
    real_ready = Ledger.ready
    def ready_then_close(self):
        rows = real_ready(self)
        with open_ledger(db, create=False) as other:
            other.append(kind='item.state', item_id='P1', idempotency_key='later-close',
                         payload={'status': 'closed'})
        return rows
    monkeypatch.setattr(Ledger, 'ready', ready_then_close)
    result = survey.survey_ledger(db)
    assert result.status == survey.SYNCED
    assert sorted(c['item_id'] for c in result.ready) == ['P1', 'P2']
    assert result.known['P1'] == 'open'
    with open_ledger(db, create=False) as lg:
        assert lg.item('P1')['status'] == 'closed'


@pytest.mark.parametrize('broken', ['unset', 'missing', 'corrupt'])
def test_the_survey_reports_and_skips_a_missing_or_unreadable_ledger(tmp_path, broken):
    db = None if broken == 'unset' else tmp_path / 'ledger.db'
    if broken == 'corrupt':
        db.write_bytes(b'not sqlite' * 100)
    result = survey.survey(ROADMAP, db)
    assert [c['origin'] for c in result.candidates] == ['roadmap'] * 3
    if broken == 'unset':
        assert result.ledger == survey.LedgerSurvey(survey.NOT_CONFIGURED, survey.SURVEY_SKIP_LINE)
    else:
        assert result.ledger.status == survey.REFUSED
        assert result.ledger.line.startswith(survey.SURVEY_REFUSED_PREFIX)
    if broken == 'missing':
        assert not db.exists()


def test_the_survey_cli_prints_candidates_and_never_fails_on_the_ledger(tmp_path, capsys):
    db = seeded(tmp_path)
    roadmap = tmp_path / 'roadmap.json'
    roadmap.write_text(json.dumps(ROADMAP))
    assert survey.main(['survey', '--db', str(db), '--roadmap-json', str(roadmap)]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == survey.survey(ROADMAP, db).candidates
    assert captured.err == 'ledger survey: ready=2 items=4\n'
    assert survey.main(['survey', '--db', str(tmp_path / 'absent.db')]) == 0
    captured = capsys.readouterr()
    assert captured.out == '[]\n'
    assert captured.err.startswith(survey.SURVEY_REFUSED_PREFIX)


def test_the_survey_lists_current_spec_without_roadmap_block(tmp_path, capsys):
    db = seeded(tmp_path)
    with open_ledger(db, create=False) as lg:
        set_spec(lg, 'P1', SPEC, harness='pytest')
        set_spec(lg, 'P1', {**SPEC, 'title': 'Revised title', 'size': 'S'}, harness='pytest')
    before = db.read_bytes()
    born = next(c for c in survey.survey([], db).candidates if c['item_id'] == 'P1')
    assert born == {'origin': 'ledger', 'item_id': 'P1', 'type': 'ticket', 'status': 'open',
                    **SPEC, 'title': 'Revised title', 'size': 'S', 'spec_version': 2}
    assert survey.main(['survey', '--db', str(db)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert next(c for c in printed if c['item_id'] == 'P1') == born
    assert db.read_bytes() == before


