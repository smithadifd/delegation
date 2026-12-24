"""Ledger-only close inputs and one-call row-state outcomes."""
from pathlib import Path
import argparse
import importlib.util
import json
import os
import subprocess
import sys

import pytest

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / 'skills' / '_lib'))
import delivery
import harness_paths
import row_state_writeback as writer
from ledger.schema import display_text_problem
from ledger.store import open_ledger


def stage1(n=7):
    return (f'## Session #{n}\n\nclosed.\n\n<!-- close-stage2:start -->\n'
            'delivery: pending stage2 adapters\n<!-- close-stage2:end -->\n').encode()


def stamp_module():
    spec = importlib.util.spec_from_file_location('stage1_test', HERE / 'stage1_stamp.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ordinary_close_after_sot_retired(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    root = tmp_path / 'root'
    root.mkdir()
    monkeypatch.setenv('HARNESS_ROOT', str(root))
    config = tmp_path / 'config.json'
    reports = tmp_path / 'reports'
    config.write_text(json.dumps({'harness_root': {'root': str(root)},
                                  'sot_path': 'wave-current.md', 'report_dir': str(reports)}))
    assert harness_paths._main(['--config', str(config), '--write', '--report-dir', str(reports)]) == 0
    candidate = tmp_path / 'candidate.md'
    candidate.write_bytes(stage1())
    stamp = reports / '2026-12-01-wave-current-session7-stamp-stage1.md'
    helper = stamp_module()
    assert helper.main(['write', '--path', str(stamp), '--session', '7', '--from', str(candidate)]) == 0
    db = tmp_path / 'ledger.db'
    with open_ledger(db):
        pass
    kickoff = tmp_path / 'kickoff.md'
    kickoff.write_text('intro\n```\nnext\n```\nprose\n```sh\necho ok\n```\n')
    outcome = delivery.close(stage1_path=stamp, paste_block_path=kickoff,
                             report_dir=reports, home=home, wakeup_body='ready\n',
                             date='2026-12-01', session_n=7, delivery='local', ledger_db=db, env={})
    assert outcome.ledger_path.read_bytes() == stage1().replace(
        b'delivery: pending stage2 adapters', b'delivery: local sent')
    assert stamp.read_bytes() == stage1(), 'delivery changed the stage-1 input'
    assert not (root / 'roadmaps' / 'wave-current.md').exists()
    with open_ledger(db, create=False) as lg:
        events = lg.events(kind='session.closed')
    assert len(events) == 1
    event = events[0]
    assert event.idempotency_key == f'session-handoff:{outcome.ledger_path.name}:session-7:session.closed'
    assert f'{outcome.ledger_path.name}:1@' in event.payload['source']
    again = delivery.close(stage1_path=stamp, report_dir=reports, home=home, wakeup_body='ready\n',
                           date='2026-12-01', session_n=7, delivery='local', ledger_db=db, env={})
    assert 'appended=0 existing=1' in again.ledger_line


@pytest.mark.parametrize('mutate,reason', [
    (lambda b: b.replace(b'#7', b'#6'), 'stage1_session_mismatch'),
    (lambda b: b + b'## Session #8\n', 'duplicate_or_missing_stamp'),
    (lambda b: b.replace(b'pending stage2 adapters', b'local sent'), 'stage2_region_invalid'),
    (lambda b: b.replace(b'<!-- close-stage2:end -->', b''), 'stage2_region_invalid'),
    (lambda b: b'\xff' + b, 'stage1_not_utf8'),
])
def test_stage1_invalid_before_adapters(tmp_path, mutate, reason):
    path = tmp_path / 'stage1.md'
    path.write_bytes(mutate(stage1()))
    reports = tmp_path / 'reports'
    with pytest.raises(ValueError, match=reason):
        delivery.close(stage1_path=path, report_dir=reports, home=tmp_path,
                       wakeup_body='ready', session_n=7, delivery='local')
    assert not reports.exists()


def test_stage1_exclusive_and_validated(tmp_path, capsys):
    helper = stamp_module()
    source = tmp_path / 'source.md'
    target = tmp_path / 'stage1.md'
    source.write_bytes(stage1())
    args = ['write', '--path', str(target), '--session', '7', '--from', str(source)]
    assert helper.main(args) == 0
    before = target.stat().st_mtime_ns
    assert helper.main(args) == 0
    assert target.stat().st_mtime_ns == before
    source.write_bytes(stage1().replace(b'closed.', b'other.'))
    assert helper.main(args) == 2
    assert 'stage1_exists' in capsys.readouterr().err
    assert target.read_bytes() == stage1()


def test_missing_stage1_or_kickoff_refuses_before_write(tmp_path):
    path = tmp_path / 'stage1.md'
    reports = tmp_path / 'reports'
    kwargs = dict(stage1_path=path, report_dir=reports, home=tmp_path,
                  wakeup_body='ready', session_n=7, delivery='local')
    with pytest.raises(ValueError):
        delivery.close(**kwargs)
    path.write_bytes(stage1())
    with pytest.raises(ValueError):
        delivery.close(**kwargs, paste_block_path=tmp_path / 'absent.md')
    assert not reports.exists()


@pytest.mark.parametrize('mode,verb', [
    (['--merged', 'b' * 40], 'close'), (['--draft'], 'link-pr'),
    (['--receipt', 'DONE x\x1b\u200b '], 'close'),
    (['--receipt', 'PARKED x\x1b\u202e '], 'block'),
    (['--receipt', 'PARKED ' + 'x' * 2100], 'block'),
    (['--receipt', 'OPEN z'], 'link-pr'),
])
def test_row_state_one_call_display_safe(tmp_path, monkeypatch, mode, verb):
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, 'ok\n', '')
    monkeypatch.setattr(writer.subprocess, 'run', run)
    assert writer.main(['--row', 'NEW1', '--pr', 'acme/repo#1', '--head', 'a' * 40,
                        '--db', str(tmp_path / 'ledger.db'), '--harness', 'test', '--agent', 'test', *mode]) == 0
    assert len(calls) == 1, 'row state spawned more than one verb'
    argv, kwargs = calls[0]
    assert argv[2:4] == [verb, 'NEW1']
    assert kwargs['timeout'] > 0
    if '--why' in argv:
        why = argv[argv.index('--why') + 1]
        assert display_text_problem(why) is None, 'terminal-active receipt reached --why'
        assert len(why) <= 2000, 'oversize reason refused the state transition'
        if mode[-1].startswith('PARKED ') and len(mode[-1]) > 2000:
            assert len(why) == 2000 and why.endswith(' 2107 bytes]')
    if verb == 'block':
        assert '--by' in argv


def test_ledger_only_decision_and_derive_dispatch(tmp_path, monkeypatch, capsys):
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: chose records because simple  —  reversible\n')
    value = writer.decision_value(returned, 'acme/repo#1')
    assert writer.main(['--derive-only', '--row', 'NEW1', '--pr', 'acme/repo#1',
                        '--decision-return', str(returned)]) == 0
    assert capsys.readouterr().out == value + '\n'
    decisions = []
    states = []
    monkeypatch.setattr(writer, '_ledger_decisions', lambda args, v: decisions.append(v))
    monkeypatch.setattr(writer, '_ledger_row_state', lambda args: states.append(args.row))
    assert writer.main(['--row', 'NEW1', '--pr', 'acme/repo#1', '--head', 'a' * 40,
                        '--merged', 'b' * 40, '--decision-return', str(returned),
                        '--receipts', str(tmp_path), '--harness', 'test', '--agent', 'test']) == 0
    assert decisions == [value], 'ledger-only decision was blocked by a markdown row lookup'
    assert states == ['NEW1']


@pytest.mark.parametrize('mode', [
    ['--merged', 'b' * 40],
    ['--receipt', 'DONE x'],
    ['--receipt', 'PARKED waiting'],
    ['--receipt', 'PARKED ' + 'x' * 2100],
    ['--receipt', 'PARKED x\x1b\u200b'],
])
def test_merge_receipt_markdown_branch_gone(tmp_path, monkeypatch, mode):
    """A real ledger transition must leave historical markdown untouched."""
    db = tmp_path / 'ledger.db'
    with open_ledger(db) as ledger:
        ledger.append(kind='item.created', item_id='NEW1',
                      payload={'type': 'ticket', 'title': 'row', 'status': 'open'},
                      idempotency_key='seed:NEW1', harness='fixture')
    sot = tmp_path / 'wave.md'
    sot.write_text('## Queue A\n\n**NEW1**\ncontract: v3\nDECISIONS: none yet\n')
    before = sot.read_bytes(), sot.stat().st_mtime_ns
    monkeypatch.setenv('WAVE_SOT', str(sot))
    monkeypatch.setenv('CLOSE_LEDGER_DEADLINE_SECONDS', '30')
    assert writer.main(['--row', 'NEW1', '--pr', 'acme/repo#1', '--head', 'a' * 40,
                        '--db', str(db), '--harness', 'test', '--agent', 'test', *mode]) == 0
    with open_ledger(db, create=False) as ledger:
        events = ledger.events()
    states = [e.payload['status'] for e in events if e.kind == 'item.state']
    expected = 'blocked' if mode[-1].startswith('PARKED ') else 'closed'
    assert states == [expected], 'receipt did not change the authoritative ledger state'
    assert not [e for e in events if e.kind == 'item.linked'], 'close linked a PR'
    assert (sot.read_bytes(), sot.stat().st_mtime_ns) == before, 'writer changed the historical SoT'
    assert not sot.with_suffix('.md.lock').exists()


@pytest.mark.parametrize('present', [False, True])
def test_close_skips_row_state_lint_without_sot(tmp_path, present):
    """Execute the documented entrance, then the real exclusive stamp writer."""
    import re
    import shlex

    chapter = (HERE / 'references/18-step-03-stamp-ledger.md').read_text()
    [check] = [block for block in re.findall(r'```sh\n(.*?)\n```', chapter, re.S)
               if 'row_state_lint.py' in block]
    sot = tmp_path / 'wave.md'
    if present:
        sot.write_text('not a Queue; the historical lint must refuse\n')
    source = tmp_path / 'candidate.md'
    source.write_bytes(stage1())
    target = tmp_path / 'stamp-stage1.md'
    command = check.replace('<sot_path>', str(sot)).replace('<DB>', str(tmp_path / 'ledger.db'))
    command += '\n' + shlex.join([
        sys.executable, str(HERE / 'stage1_stamp.py'), 'write', '--path', str(target),
        '--session', '7', '--from', str(source)])
    env = {key: value for key, value in os.environ.items()
           if not key.startswith('LEDGER_')}
    env['PATH'] = str(Path(sys.executable).parent) + os.pathsep + env.get('PATH', '')
    proc = subprocess.run(['bash', '-ec', command], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=30)
    if present:
        assert proc.returncode == 2 and 'row_state_lint: parse_error' in proc.stderr
        assert not target.exists(), 'a refused historical lint did not stop stamping'
    else:
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout == f'row_state_lint skipped: no SoT at {sot}\n'
        assert target.read_bytes() == stage1()


def _declared_headless_env(tmp_path, monkeypatch, declaration):
    """Unattended envelope environment whose only terminal signal is PANE_ID."""
    monkeypatch.setattr(os, 'environ', {
        'PATH': os.environ['PATH'],
        'HOME': str(tmp_path / 'home'),
        'XDG_CONFIG_HOME': str(tmp_path / 'config'),
        'PANE_ID': '1',
        'CLAUDE_SEAT_UNATTENDED': '1',
        'SEAT_SCRATCH': str(tmp_path / 'scratch'),
    })
    marker = tmp_path / 'config/claude-toolkit/terminal-markers.json'
    marker.parent.mkdir(parents=True)
    marker.touch(mode=0o600)
    marker.write_text(declaration, encoding='utf-8')
    return marker


def test_stage1_stamp_reads_declared_terminal_prefixes(tmp_path, monkeypatch):
    _declared_headless_env(tmp_path, monkeypatch, '{"prefixes":["PANE_"]}')
    candidate = tmp_path / 'candidate.md'
    candidate.write_bytes(stage1())
    stamp = tmp_path / '2026-12-01-wave-current-session7-stamp-stage1.md'
    helper = stamp_module()
    assert helper.main(['write', '--path', str(stamp), '--session', '7', '--from', str(candidate)]) == 0
    assert stamp.read_bytes() == stage1()


def test_stage1_stamp_refuses_malformed_terminal_declaration(tmp_path, monkeypatch, capsys):
    marker = _declared_headless_env(tmp_path, monkeypatch, '{"prefixes":["pane_"]}')
    candidate = tmp_path / 'candidate.md'
    candidate.write_bytes(stage1())
    stamp = tmp_path / '2026-12-01-wave-current-session7-stamp-stage1.md'
    helper = stamp_module()
    assert helper.main(['write', '--path', str(stamp), '--session', '7', '--from', str(candidate)]) == 2
    err = capsys.readouterr().err
    assert str(marker) in err and 'prefix must match' in err
    assert 'envelope close stamp line' not in err
    assert not stamp.exists()
