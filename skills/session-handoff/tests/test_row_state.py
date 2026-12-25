"""Small wave-shaped fixtures through the real command-line entry points."""
from pathlib import Path
import subprocess
import sys
import shutil
import json
import os
import re

import pytest

import row_state_lint as lint
import row_state_writeback as writer

STAMP = '2026-09-20T12:00:00Z'
ENTRY = STAMP + ' DE2 repo#12 reviewed-head abcdef0 MERGED 1234567'


def wave(row='DE2', decisions='none yet'):
    return (f'| {row} | Watcher | builder | M | source | TAG: BAU — repair |\n'
            f'\n**{row}**\ncontract: v3\nINTENT: MECHANICAL\nORIGIN: requested\n'
            f'GOAL: reliable state\nOUTCOME: one receipt\nQUESTIONS: none\nDECISIONS: {decisions}\n')


def write_args(path, *mode, stamp=True):
    return ['--row', 'DE2', '--pr', PR, '--head', 'abcdef0123456789',
            *(mode or ('--merged', '123456789abcdef0')),
            *(['--stamp', STAMP] if stamp else []), '--harness', 'test', '--agent', 'seat-a']


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'skills' / '_lib'))
from ledger.store import open_ledger, open_ledger_readonly  # noqa: E402

PR = 'acme/repo#12'
RECEIPT_KEY = 'row-item:decisions:DE2'
RETURN = '## Decisions\nD1: chose indexed records — reversible\n'
VALUE = 'D1: chose indexed records — reversible — acme/repo#12'
OTHER = 'D1: chose a flat file — reversible — acme/repo#12'
ATTESTED = 'none — no material decision this build (builder-attested, transcribed {})'


def ledger_of(sot):
    return sot.parent / 'ledger.db'


def seeded_ledger(db, rows=('DE2',)):
    """A temp ledger holding an item for each row, as the launch's ensure leaves it."""
    with open_ledger(db) as lg:
        for row in rows:
            if lg.item(row) is None:
                lg.append(kind='item.created', item_id=row,
                          payload={'type': 'ticket', 'title': 'seeded ' + row, 'status': 'open'},
                          idempotency_key='seed:' + row, harness='fixture')
    return db


def plant_receipt(db, text, item='DE2'):
    """A receipt another writer left under the row's key (the verb's own key)."""
    with open_ledger(db) as lg:
        lg.append(kind='item.note', item_id=item, payload={'text': text},
                  idempotency_key='row-item:decisions:' + item, harness='fixture')


def decide_args(sot, *, seed=True, db=True, labels=True):
    """write_args for a decision return: a seeded ledger, an owner/repo pointer, the labels."""
    args = ['--row', 'DE2', '--pr', PR, '--head', '1' * 40,
            '--merged', '123456789abcdef0', '--stamp', STAMP,
            '--receipts', str(sot.parent / 'reader' / 'home' / 'state' / 'receipts')]
    if seed:
        seeded_ledger(ledger_of(sot))
        value = writer.decision_value(sot.parent / 'return.md', PR)
        if value is not None and len(value.encode()) <= writer.DECISIONS_MAX_BYTES:
            with open_ledger(ledger_of(sot)) as lg:
                key = 'row-item:decisions-proposed:DE2:' + '1' * 40
                if lg.event_by_key(key) is None:
                    lg.append(kind='item.note', item_id='DE2', payload={'text': 'DECISIONS: ' + value},
                              idempotency_key=key, harness='fixture')
    if db:
        args += ['--db', str(ledger_of(sot))]
    if labels:
        args += ['--harness', 'test', '--agent', 'seat-a']
    return args


def receipt(db, key=RECEIPT_KEY):
    """The DECISIONS receipt the ledger holds under ``key``, or None."""
    if not db.exists():
        return None
    lg = open_ledger_readonly(db)
    try:
        event = lg.event_by_key(key)
    finally:
        lg.close()
    return None if event is None else event.payload['text']


def event_count(db):
    lg = open_ledger_readonly(db)
    try:
        return len(lg.events())
    finally:
        lg.close()


@pytest.fixture
def sot(tmp_path, monkeypatch):
    path = tmp_path / 'wave.md'
    path.write_text(wave())
    monkeypatch.delenv('LEDGER_DB', raising=False)
    sys.path.insert(0, str(ROOT / 'scripts' / 'tests'))
    from test_reviewed_head import LogRig, rec, msg, N1, S
    (tmp_path / 'reader').mkdir()
    rig = LogRig(tmp_path / 'reader')
    rig.seed(rec(N1, repo='acme/repo', pr=12))
    rig.serve(message=msg(N1))
    # The ledger reader (a merge the entry made) imports the entry's records module.
    for name in ('row-item.sh', 'row_item.py', 'row_close_key.py', 'ledger', *('row_pr_link.py', 'merge_pr_records.py', 'review_records.py', 'merge_pr_decisions.py', 'merge_pr_runs.py')):
        shutil.copy2(ROOT / 'scripts' / name, rig.scripts / name)
    (rig.tmp / 'skills').mkdir()
    (rig.tmp / 'skills' / '_lib').symlink_to(ROOT / 'skills' / '_lib', target_is_directory=True)
    for name, value in rig.environ().items():
        if name in ('HOME', 'PATH', 'GH_STATE', 'TMPDIR', 'TEMP', 'TMP', 'CLAUDE_CODE_TMPDIR'):
            monkeypatch.setenv(name, str(value))
    monkeypatch.setattr(writer, 'ROW_ITEM', rig.scripts / 'row-item.sh')
    return path


def test_decision_replaces_legacy_merge_receipts(sot, tmp_path):
    old = '2026-09-20T12:00:00Z DE2 repo#12 reviewed-head abcdef0 MERGED 1234567'
    sot.write_text(wave(decisions=old + ' · ' + old))
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: chose indexed records — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert sot.read_text() == wave(decisions=old + ' · ' + old)
    assert receipt(ledger_of(sot)) == 'DECISIONS: D1: chose indexed records — reversible — acme/repo#12'


def test_lettered_return_records_without_heading(sot, tmp_path):
    returned = tmp_path / 'return.md'
    returned.write_text('(a) Verdict: DONE\n(b) Decisions:\n- D1: chose indexed records '
                        'because the digest needs a compact index — reversible by restoring the prior format\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert receipt(ledger_of(sot)) == 'DECISIONS: D1: chose indexed records — reversible by restoring the prior format — acme/repo#12'


def test_lettered_return_empty_attestation_without_heading(sot, tmp_path):
    returned = tmp_path / 'return.md'
    returned.write_text('(a) Verdict: DONE\n(b) DECISIONS: none — no material decision this build\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert sot.read_text() == wave()
    assert receipt(ledger_of(sot)).startswith('DECISIONS: none — no material decision this build (builder-attested, transcribed ')


def test_decision_outside_decisions_section_is_owed(sot, tmp_path, capsys):
    returned = tmp_path / 'return.md'
    packet = tmp_path / 'packet.md'
    returned.write_text('## Tests\nD1: example from a different row — reversible — owner/repo#42\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned),
                                          '--packet', str(packet)]) == 0
    assert 'DECISIONS: none yet' in sot.read_text()
    assert packet.read_text() == 'DECISIONS owed: DE2\n'
    assert 'DECISIONS owed: DE2' in capsys.readouterr().err
    assert receipt(ledger_of(sot)) is None, 'an owed decision writes neither store'


@pytest.mark.parametrize('fence', ['```', '~~~'])
def test_fenced_decisions_example_is_owed(sot, tmp_path, capsys, fence):
    returned = tmp_path / 'return.md'
    packet = tmp_path / 'packet.md'
    returned.write_text('## Tests\n' + fence + 'text\nDECISIONS:\n'
                        'D1: example from a different row — reversible — owner/repo#42\n'
                        + fence + '\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned),
                                          '--packet', str(packet)]) == 0
    assert 'DECISIONS: none yet' in sot.read_text()
    assert packet.read_text() == 'DECISIONS owed: DE2\n'
    assert 'DECISIONS owed: DE2' in capsys.readouterr().err


@pytest.mark.parametrize('prefix', ['- ', '* ', '+ ', '1. ', '1) ', '> ', '> - 1) '])
def test_list_nested_fenced_example_is_owed(sot, tmp_path, capsys, prefix):
    returned = tmp_path / 'return.md'
    packet = tmp_path / 'packet.md'
    returned.write_text('## Tests\n- Example:\n    ' + prefix + '```text\n'
                        '    DECISIONS:\n'
                        '    - D1: example from another row — reversible — owner/repo#42\n'
                        '    ' + prefix + '```\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned),
                                          '--packet', str(packet)]) == 0
    assert 'DECISIONS: none yet' in sot.read_text()
    assert packet.read_text() == 'DECISIONS owed: DE2\n'
    assert 'DECISIONS owed: DE2' in capsys.readouterr().err


def test_prefixed_inner_fences_do_not_close_top_level_example(sot, tmp_path, capsys):
    returned = tmp_path / 'return.md'
    packet = tmp_path / 'packet.md'
    returned.write_text('## Tests\n```text\n- ```\nDECISIONS:\n'
                        '- D1: ex — rev — x\n- ```\n```\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned),
                                          '--packet', str(packet)]) == 0
    assert 'DECISIONS: none yet' in sot.read_text()
    assert packet.read_text() == 'DECISIONS owed: DE2\n'
    assert 'DECISIONS owed: DE2' in capsys.readouterr().err


def test_matching_list_fence_preserves_decisions_after_it(sot, tmp_path):
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: chose indexed records — reversible\n'
                        '- ```text\n- D3: example — ignored\n- ```\n'
                        'D2: preserved context — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert receipt(ledger_of(sot)) == ('DECISIONS: D1: chose indexed records — reversible · '
            'D2: preserved context — reversible — acme/repo#12')


@pytest.mark.parametrize(('opener', 'closer'), [
    ('- ', ''),
    ('1. ', '2. '),
    ('> ', '>> '),
])
def test_mismatched_fence_closer_owes_entire_return(sot, tmp_path, capsys, opener, closer):
    returned = tmp_path / 'return.md'
    packet = tmp_path / 'packet.md'
    returned.write_text('## Decisions\nD1: a — rev\n' + opener + '```text\nx\n'
                        + closer + '```\nD2: b — rev\n' + opener + '```text\ny\n'
                        + opener + '```\n')
    before = sot.read_text()
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned),
                                          '--packet', str(packet)]) == 0
    assert sot.read_text() == before, 'mismatched fence must owe the full decision value'
    assert packet.read_text() == 'DECISIONS owed: DE2\n'
    assert 'DECISIONS owed: DE2' in capsys.readouterr().err


def test_unterminated_fence_after_record_is_owed(sot, tmp_path, capsys):
    returned = tmp_path / 'return.md'
    packet = tmp_path / 'packet.md'
    returned.write_text('## Decisions\nD1: chose indexed records — reversible\n'
                        '```text\nD2: example from another row — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned),
                                          '--packet', str(packet)]) == 0
    assert 'DECISIONS: none yet' in sot.read_text()
    assert packet.read_text() == 'DECISIONS owed: DE2\n'
    assert 'DECISIONS owed: DE2' in capsys.readouterr().err


@pytest.mark.parametrize('closer', ['~~~', '``'])
def test_invalid_fence_closer_keeps_return_owed(sot, tmp_path, capsys, closer):
    returned = tmp_path / 'return.md'
    packet = tmp_path / 'packet.md'
    returned.write_text('## Decisions\nD1: chose indexed records — reversible\n'
                        '```text\n' + closer + '\n'
                        'D2: example from another row — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned),
                                          '--packet', str(packet)]) == 0
    assert 'DECISIONS: none yet' in sot.read_text()
    assert packet.read_text() == 'DECISIONS owed: DE2\n'
    assert 'DECISIONS owed: DE2' in capsys.readouterr().err


def test_closer_with_info_string_keeps_return_owed(sot, tmp_path, capsys):
    returned = tmp_path / 'return.md'
    packet = tmp_path / 'packet.md'
    returned.write_text('## Decisions\nD1: chose indexed records — reversible\n'
                        '```text\n```not-a-closer\n'
                        'D2: example from another row — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned),
                                          '--packet', str(packet)]) == 0
    assert 'DECISIONS: none yet' in sot.read_text()
    assert packet.read_text() == 'DECISIONS owed: DE2\n'
    assert 'DECISIONS owed: DE2' in capsys.readouterr().err


def test_long_fence_ignores_short_inner_fence(sot, tmp_path):
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: chose indexed records — reversible\n'
                        '````text\n```\nD2: example from another row — reversible\n'
                        '````\nD3: preserved context — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert receipt(ledger_of(sot)) == ('DECISIONS: D1: chose indexed records — reversible · '
            'D3: preserved context — reversible — acme/repo#12')


def test_matching_fence_closes_before_later_record(sot, tmp_path):
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: chose indexed records — reversible\n'
                        '```text\nD2: example from another row — reversible\n'
                        '```\nD3: preserved context — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert receipt(ledger_of(sot)) == ('DECISIONS: D1: chose indexed records — reversible · '
            'D3: preserved context — reversible — acme/repo#12')


def test_fenced_record_inside_decisions_is_ignored(sot, tmp_path):
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: chose indexed records — reversible\n'
                        '```text\nD2: example from a different row — reversible\n```\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert receipt(ledger_of(sot)) == 'DECISIONS: D1: chose indexed records — reversible — acme/repo#12'


def test_decisions_continue_through_rationale_and_rule(sot, tmp_path):
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: chose indexed records — reversible\n'
                        'Rationale: digest readability\n  Why: compact entries\n---\n'
                        'D2: preserved context — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert receipt(ledger_of(sot)) == ('DECISIONS: D1: chose indexed records — reversible · '
            'D2: preserved context — reversible — acme/repo#12')


@pytest.mark.parametrize('heading', ['## Decisions', 'DECISIONS:', '(b) Decisions:'])
@pytest.mark.parametrize('next_heading', ['# Tests', '## Tests', '### Tests'])
def test_decisions_section_stops_before_tests(sot, tmp_path, heading, next_heading):
    returned = tmp_path / 'return.md'
    returned.write_text(heading + '\n(a) D1: chose indexed records — reversible\n'
                        + next_heading + '\nD2: example from a different row — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert receipt(ledger_of(sot)) == 'DECISIONS: D1: chose indexed records — reversible — acme/repo#12'


def test_decision_ignores_existing_markdown_record(sot, tmp_path, capsys):
    sot.write_text(wave(decisions='D1: previous choice — reversible — acme/repo#12'))
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: new choice — reversible\n')
    before = sot.read_bytes()
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert sot.read_bytes() == before
    assert receipt(ledger_of(sot)) == 'DECISIONS: D1: new choice — reversible — acme/repo#12'


def test_attested_empty_retry_preserves_original_transcription_date(sot, tmp_path):
    original = 'none — no material decision this build (builder-attested, transcribed 2000-01-01)'
    sot.write_text(wave(decisions=original))
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nnone — no material decision this build\n')
    seeded_ledger(ledger_of(sot))
    plant_receipt(ledger_of(sot), 'DECISIONS: ' + original)
    before = sot.read_bytes()
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert sot.read_bytes() == before
    assert receipt(ledger_of(sot)) == 'DECISIONS: ' + original, 'the retry keeps the receipt date'


def test_owed_packet_is_dry_run_safe_and_deduplicated(sot, tmp_path, capsys):
    packet = tmp_path / 'packet.md'
    args = decide_args(sot) + ['--decision-return', str(tmp_path / 'missing.md'), '--packet', str(packet)]
    assert writer.main(args + ['--dry-run']) == 0
    assert not packet.exists()
    assert writer.main(args) == 0
    assert writer.main(args) == 0
    assert packet.read_text() == 'DECISIONS owed: DE2\n'
    assert capsys.readouterr().err.count('DECISIONS owed: DE2') == 3


@pytest.mark.parametrize('code,source,extra', [
    ('row_state_sha_invalid', wave(), ['--head', 'abcdef']),
    ('row_state_sha_invalid', wave(), ['--head', 'g' * 40]),
    ('row_state_sha_invalid', wave(), ['--merged', 'a' * 41]),
    ('row_state_receipt_multiline', wave(), ['--receipt', 'one\ntwo']),
    ('row_state_receipt_multiline', wave(), ['--receipt', 'one\rtwo']),
])
def test_refusals(sot, capsys, code, source, extra):
    sot.write_text(source)
    before = sot.read_bytes()
    args = write_args(sot, *(extra if extra and extra[0] in ('--receipt', '--merged') else ()))
    if extra and extra[0] == '--head':
        args += extra
    assert writer.main(args) == 2
    output = capsys.readouterr()
    assert output.err == code + '\n'
    assert output.out == ''
    assert sot.read_bytes() == before


@pytest.mark.parametrize('script', ['row_state_writeback.py', 'row_state_lint.py'])
def test_cli(sot, script):
    path = Path(writer.__file__).with_name(script)
    args = write_args(sot) if script == 'row_state_writeback.py' else [str(sot), '--db', str(seeded_ledger(ledger_of(sot)))]
    result = subprocess.run([sys.executable, str(path), *args], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    if script == 'row_state_writeback.py':
        assert sot.read_text() == wave(), "ledger-only writeback changed the SoT"
    else:
        assert result.stdout == ''


def test_a_fresh_interpreter_importing_the_writer_does_not_load_the_queue_reader():
    probe = ('import importlib, json, sys\n'
             'sys.path.insert(0, sys.argv[1])\n'
             'importlib.import_module(sys.argv[2])\n'
             'files = [getattr(module, "__file__", None) for module in list(sys.modules.values())]\n'
             'print(json.dumps([file for file in files if isinstance(file, str)]))\n')

    def loaded(module):
        done = subprocess.run([sys.executable, '-c', probe, str(Path(writer.__file__).parent), module],
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return {Path(name).name for name in json.loads(done.stdout)}

    assert 'sot_rows.py' in loaded('row_state_lint'), 'the probe must see the reader where it is loaded'
    names = loaded('row_state_writeback')
    assert 'row_state_writeback.py' in names
    assert 'sot_rows.py' not in names, 'importing the writer loaded the queue reader'


@pytest.mark.parametrize('source,expected', [
    (wave(), []),
    (wave() + wave('DE20') + 'DE2 MeRgEd abcdef0\n', ['merged_without_receipt DE2']),
    (wave('DE20') + 'DE2 merged abcdef0\n', []),
    (wave() + 'DE20 merged abcdef0\n', []),
    (wave(decisions=ENTRY) + 'DE2 merged abcdef0\n', ['merged_without_receipt DE2']),
    (wave() + 'DE2 merged ' + 'a' * 41 + '\n', []),
    (wave() + '#### `DE-c19` (NEW) — first\n\n\n\n\n\n\n\n\n\n\n\n> **Registered as `DE-c19`.**\n', ['duplicate_candidate_id DE-c19']),
    (wave() + '### Candidate: DE-c19 — first\n| DE-c19 | second |\n', ['duplicate_candidate_id DE-c19']),
    (wave() + '#### `DE-c19` — first\nMention DE-c19\n| DE-c19 BUILD | task |\n', []),
])
def test_lint(sot, capsys, source, expected):
    sot.write_text(source)
    before = sot.read_bytes()
    assert lint.main([str(sot), '--db', str(seeded_ledger(ledger_of(sot)))]) == int(bool(expected))
    output = capsys.readouterr()
    assert output.err == ''
    lines = output.out.splitlines()
    assert len(lines) == len(expected)
    for line, finding in zip(lines, expected):
        assert line.startswith('row_state_lint: ' + finding + ' ')
    assert sot.read_bytes() == before


@pytest.mark.parametrize('rows,expected', [('DE20', []), ('DE2', ['merged_without_receipt DE2']), ('DE-c19', ['duplicate_candidate_id DE-c19']), ('DE2,DE-c19', ['duplicate_candidate_id DE-c19', 'merged_without_receipt DE2'])])
def test_rows_filter(sot, capsys, rows, expected):
    sot.write_text(wave() + wave('DE20') + 'DE2 merged abcdef0\n### Candidate: DE-c19\n| DE-c19 | second |\n')
    assert lint.main([str(sot), '--rows', rows, '--db', str(seeded_ledger(ledger_of(sot)))]) == int(bool(expected))
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(expected)
    assert all(line.startswith('row_state_lint: ' + item + ' ') for line, item in zip(lines, expected))


@pytest.mark.parametrize('source', ['', 'not a wave', wave().replace('GOAL: ', 'BROKEN: '), wave() + wave(), wave().replace('DECISIONS: none yet\n', '')])
def test_lint_parse_failure(sot, capsys, source):
    sot.write_text(source)
    before = sot.read_bytes()
    assert lint.main([str(sot)]) == 2
    assert capsys.readouterr().err.startswith('row_state_lint: parse_error ')
    assert sot.read_bytes() == before


def queued(*sections):
    return ''.join(f'## Queue {name} — charted\n\n' + body for name, body in sections)


def test_lint_reads_blocks_from_the_last_queue_and_evidence_from_the_whole_file(sot, capsys):
    sot.write_text(queued(('DC', wave('DC5')), ('DE', wave('DC5'))) + '\n## Session\nDC5 merged 1234567\n')
    assert lint.main([str(sot), '--db', str(seeded_ledger(ledger_of(sot)))]) == 1
    out = capsys.readouterr().out
    assert out.startswith('row_state_lint: merged_without_receipt DC5 merged evidence at line ')
    assert out.count('\n') == 1
    assert lint.main([str(sot), '--queue', 'DF']) == 2
    assert capsys.readouterr().err.strip() == 'row_state_lint: parse_error row_state_queue_missing'


def test_titled_heading_and_extra_key_line_bind_their_own_block(sot):
    sot.write_text(wave('DD15') + '\n**DE20** — findings count under-reports (chartered mid-wave)\ncontract: v3\n'
                   'INTENT: CONFIRMED\nORIGIN: election\nGOAL: signal\nEVIDENCE (two reproductions; not re-derived): seat 3\n'
                   'OUTCOME: counter fixed\nQUESTIONS: none\nDECISIONS: none yet\n')
    lines, _rows, blocks = lint.parse_source(sot.read_text())
    assert set(blocks) == {'DD15', 'DE20'}
    assert lines[blocks['DE20']].strip() == 'DECISIONS: none yet'


@pytest.mark.parametrize('source, message', [
    (wave() + '\ncontract: v3\nINTENT: x\nORIGIN: y\nGOAL: z\nOUTCOME: o\nQUESTIONS: q\nDECISIONS: none yet\n', 'orphan contract at line 12'),
    (wave().replace('QUESTIONS: none\n', ''), 'malformed contract: DE2 (missing QUESTIONS)'),
    (wave() + '\n' + wave(), 'duplicate contract: DE2'),
])
def test_block_shape_refusals(sot, capsys, source, message):
    with pytest.raises(ValueError, match=re.escape(message)):
        lint.parse_source(source)


@pytest.mark.parametrize('line, fires', [
    ('DE2 MERGED 16:43:48Z — `f9a16243d449a4d03527255fb881546ba31ac3da` (squash)\n', True),
    ('- toolkit #465 DE2 relay — merged 1234567 — retires the row\n', True),
    ('`0011e5f`) → **DE2 = MERGED**. `#460` MERGED 13:09:18Z (squash `0883621`)\n', True),
    ('**Calibration:** the DE2 packet, cut from origin/main `2705990` = DC9 merged\n', False),
    ('| DE2 | re-attest after every other row has merged | builder | S | 2705990 | gate |\n', False),
])
def test_merged_evidence_needs_the_row_then_merged_then_a_sha(sot, capsys, line, fires):
    sot.write_text(wave() + '\n## Session\n' + line)
    assert lint.main([str(sot), '--db', str(seeded_ledger(ledger_of(sot)))]) == int(fires)
    assert ('merged_without_receipt DE2' in capsys.readouterr().out) is fires


def test_follow_up_headings_on_a_candidate_are_not_registrations(sot, capsys):
    sot.write_text(wave() + '\n## Seat 10\n#### `DE-c18` (NEW) — the launcher accepts the suffix\n'
                   '### `DE-c18` HELD by seat 10\n### DE-c18 LANDED → #461\n'
                   '#### `DE-c19` (NEW) — prompt suggestions OFF\n\n\n\n\n\n\n\n\n\n\n\n> or a wasted lane. **Registered as `DE-c19`.** Another item.\n')
    assert lint.main([str(sot), '--db', str(seeded_ledger(ledger_of(sot)))]) == 1
    out = capsys.readouterr().out
    assert 'duplicate_candidate_id DE-c18' not in out
    assert 'duplicate_candidate_id DE-c19 registrations at lines 16,28' in out


def test_declaration_beside_its_own_heading_is_one_registration(sot, capsys):
    sot.write_text(wave() + '\n## Seat 8\n**Registered as `DE-c13`.** The gated path is dead.\n\n#### `DE-c13` — the gated OMP builder path is dead\n')
    assert lint.main([str(sot), '--db', str(seeded_ledger(ledger_of(sot)))]) == 0
    assert capsys.readouterr().out == ''


def test_dedupe_is_whole_entry_membership_and_the_separator_is_refused_in_fields(sot, capsys):
    sot.write_text(wave(decisions=ENTRY + ' · later note'))
    assert writer.main(write_args(sot, '--receipt', 'x · later note')) == 2
    assert capsys.readouterr().err.strip() == 'row_state_separator_in_field'
    args = write_args(sot); args[args.index(PR)] = 'repo · 12'
    assert writer.main(args) == 2
    assert capsys.readouterr().err.strip() == 'row_state_separator_in_field'
    assert sot.read_text() == wave(decisions=ENTRY + ' · later note')


def spanning_queue():
    table = (
        '| # | Item | Who | Size | Source | Constraints / gate |\n'
        '|---|------|-----|------|--------|--------------------|\n'
        '| A1 | First | builder | S | src | TAG: BAU — a |\n'
        '| A2 | Second | builder | S | src | TAG: BAU — b |\n'
        '| A3 | Third | builder | S | src | TAG: BAU — c |\n'
    )

    def block(row, decisions='none yet', intent='MECHANICAL'):
        return (f'**{row}** — title\ncontract: v3\nINTENT: {intent}\nORIGIN: requested\n'
                f'GOAL: reliable state\nOUTCOME: one receipt\nQUESTIONS: none\nDECISIONS: {decisions}\n')

    return (
        '## Queue AA — charted\n\n' + table + '\n'
        + block('A1', decisions='ORIGINAL A1')
        + '\n## ROLL X-1 — intervening\n\n'
        + '| A8 | ROLL decoy | builder | S | src | TAG: BAU — decoy |\n\n'
        + block('A2')
        + block('A3')
        + '\n## Session #9 — close\n\n'
        + '| # | Item | Who | Size | Source | Constraints / gate |\n'
        '|---|------|-----|------|--------|--------------------|\n'
        '| A1 | DECOY | builder | S | src | TAG: BAU — decoy |\n'
        '| A9 | DECOY mint | builder | S | src | TAG: BAU — mint |\n\n'
        + block('A1', decisions='DECOY OVERWRITE', intent='CONFIRMED')
        + block('A9', decisions='DECOY MINT', intent='CONFIRMED')
        + '\n## Queue AB — next\n\n'
        + block('B1')
    )


def test_span_reaches_past_roll_and_session_decoys_do_not_bind(sot, capsys):
    text = spanning_queue()
    sot.write_text(text)
    lines, rows, blocks = lint.parse_source(text, 'AA')
    assert lines[blocks['A1']].startswith('DECISIONS: ORIGINAL A1')
    assert rows == {'A1', 'A2', 'A3'}
    assert set(blocks) == {'A1', 'A2', 'A3'}
    assert 'A8' not in rows and 'A9' not in rows
    assert 'A9' not in blocks and 'B1' not in blocks
    assert lint.main([str(sot), '--queue', 'AA', '--rows', 'A2,A3', '--db', str(seeded_ledger(ledger_of(sot)))]) == 0
    assert capsys.readouterr().out == ''
    assert lint.main([str(sot), '--queue', 'AA', '--rows', 'Z9', '--db', str(seeded_ledger(ledger_of(sot)))]) == 1
    out = capsys.readouterr().out
    assert 'Z9' in out
    assert out.startswith('row_state_lint: row_missing Z9')




@pytest.mark.parametrize('cause', ['terminal', 'no-item', 'no-ledger'])
def test_a_refused_ledger_write_leaves_the_markdown_none_yet(sot, tmp_path, capsys, cause):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    db = ledger_of(sot)
    if cause == 'terminal':
        seeded_ledger(db)
        plant_receipt(db, 'DECISIONS: ' + OTHER)
    elif cause == 'no-item':
        seeded_ledger(db, rows=())
    args = decide_args(sot, seed=cause == 'terminal', db=cause != 'no-ledger',
                       labels=cause != 'no-labels')
    before = sot.read_bytes()
    assert writer.main(args + ['--decision-return', str(returned)]) == 2
    assert sot.read_bytes() == before
    err = capsys.readouterr().err
    expected = {'terminal': 'row_item_decisions_terminal DE2', 'no-item': 'row_item_not_found DE2',
                'no-ledger': 'row_item_usage'}[cause]
    assert expected in err
    assert 'row_state_decisions_ledger_refused DE2 exit=' in err
    assert receipt(db) == ('DECISIONS: ' + OTHER if cause == 'terminal' else None)


def test_dry_run_runs_the_verb_with_check_and_writes_nothing(sot, tmp_path, capsys):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    args = decide_args(sot) + ['--decision-return', str(returned), '--dry-run']
    db = ledger_of(sot)
    events = event_count(db)
    before = sot.read_bytes()
    assert writer.main(args) == 0
    assert event_count(db) == events
    assert sot.read_bytes() == before
    assert 'row_state_writeback: decisions receipt: row-item decisions DE2: check would-write=1' in capsys.readouterr().err


def test_dry_run_reports_a_ledger_refusal(sot, tmp_path, capsys):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    db = seeded_ledger(ledger_of(sot))
    plant_receipt(db, 'DECISIONS: ' + OTHER)
    args = decide_args(sot)
    events = event_count(db)
    assert writer.main(args + ['--decision-return', str(returned), '--dry-run']) == 2
    assert event_count(db) == events
    assert 'row_item_decisions_terminal DE2' in capsys.readouterr().err


def test_a_row_decided_before_the_receipt_existed_is_seeded_from_the_markdown(sot, tmp_path):
    sot.write_text(wave(decisions=VALUE))
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    before = sot.read_bytes()
    args = decide_args(sot) + ['--decision-return', str(returned)]
    assert writer.main(args) == 0
    assert sot.read_bytes() == before
    assert receipt(ledger_of(sot)) == 'DECISIONS: ' + VALUE
    events = event_count(ledger_of(sot))
    assert writer.main(args) == 0
    assert event_count(ledger_of(sot)) == events


def test_attested_empty_dates_may_differ_between_the_stores(sot, tmp_path):
    db = seeded_ledger(ledger_of(sot))
    plant_receipt(db, 'DECISIONS: ' + ATTESTED.format('2000-01-01'))
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nnone — no material decision this build\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert 'transcribed 2000-01-01' not in sot.read_text()
    assert sot.read_text() == wave()
    assert receipt(db) == 'DECISIONS: ' + ATTESTED.format('2000-01-01'), 'the stored date is kept'
    assert lint.main([str(sot), '--db', str(db)]) == 0


def lint_out(capsys):
    output = capsys.readouterr()
    return output.out.splitlines(), output.err


def test_receipt_beside_placeholder_is_terminal_without_repair(sot, tmp_path, capsys):
    db = seeded_ledger(ledger_of(sot))
    plant_receipt(db, 'DECISIONS: ' + VALUE)
    assert lint.main([str(sot), '--db', str(db)]) == 0
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    before = sot.read_bytes()
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert sot.read_bytes() == before


@pytest.mark.parametrize('markdown,stored,finding', [
    (OTHER, VALUE, None),
    ('none yet', VALUE, None),
    (ENTRY, VALUE, None),
    (VALUE, VALUE, None),
    (ATTESTED.format('2000-01-01'), ATTESTED.format('2026-11-16'), None),
    (ATTESTED.format('2000-01-01'), VALUE, None),
    (VALUE, 'not a receipt', 'decisions_receipt_malformed DE2 invalid receipt on DE2'),
], ids=['differing-terminal', 'receipt-beside-none-yet', 'receipt-beside-receipts', 'agree',
        'attested-dates', 'attested-vs-records', 'receipt-of-another-shape'])
def test_lint_reads_receipt_not_markdown_value(sot, capsys, markdown, stored, finding):
    sot.write_text(wave(decisions=markdown) + 'DE2 merged abcdef0\n')
    db = seeded_ledger(ledger_of(sot))
    plant_receipt(db, stored if stored == 'not a receipt' else 'DECISIONS: ' + stored)
    before = sot.read_bytes()
    assert lint.main([str(sot), '--db', str(db)]) == int(finding is not None)
    lines, err = lint_out(capsys)
    assert lines == ([] if finding is None else ['row_state_lint: ' + finding])
    assert err == ''
    assert sot.read_bytes() == before


def test_lint_with_no_receipt_compares_nothing(sot, capsys):
    sot.write_text(wave(decisions=VALUE) + wave('DE20'))
    db = seeded_ledger(ledger_of(sot), rows=('DE2',))
    assert lint.main([str(sot), '--db', str(db)]) == 0
    assert lint_out(capsys) == ([], '')


def test_lint_reads_the_legacy_rm_item(sot, capsys):
    db = seeded_ledger(ledger_of(sot), rows=('rm-DE2', 'DE2'))
    sot.write_text(wave() + 'DE2 merged abcdef0\n')
    plant_receipt(db, 'DECISIONS: ' + VALUE, item='rm-DE2')
    assert lint.main([str(sot), '--db', str(db)]) == 0
    assert lint_out(capsys)[0] == []


def test_lint_rows_filter_limits_the_ledger_comparison(sot, capsys):
    sot.write_text(wave() + wave('DE20'))
    db = seeded_ledger(ledger_of(sot))
    plant_receipt(db, 'DECISIONS: ' + VALUE)
    assert lint.main([str(sot), '--db', str(db), '--rows', 'DE20']) == 0
    assert lint.main([str(sot), '--db', str(db), '--rows', 'DE2']) == 0


def test_lint_takes_the_ledger_from_ledger_db(sot, capsys, monkeypatch):
    db = seeded_ledger(ledger_of(sot))
    plant_receipt(db, 'DECISIONS: ' + VALUE)
    monkeypatch.setenv('LEDGER_DB', str(db))
    assert lint.main([str(sot)]) == 0
    assert lint_out(capsys)[0] == []


@pytest.mark.parametrize('broken', ['missing', 'corrupt'])
def test_an_unreadable_ledger_is_a_finding_never_a_pass(sot, capsys, broken):
    db = ledger_of(sot)
    if broken == 'corrupt':
        db.write_bytes(b'this is not a sqlite database' * 100)
    before = db.read_bytes() if db.exists() else None
    assert lint.main([str(sot), '--db', str(db)]) == 1
    lines, _err = lint_out(capsys)
    assert len(lines) == 1 and lines[0].startswith('row_state_lint: decisions_ledger_unreadable ')
    assert (db.read_bytes() if db.exists() else None) == before


def test_lint_without_a_ledger_refuses(sot, capsys, monkeypatch):
    monkeypatch.delenv('LEDGER_DB', raising=False)
    assert lint.main([str(sot)]) == 2
    lines, err = lint_out(capsys)
    assert lines == []
    assert err.startswith('row_state_lint: decisions_ledger_not_configured: ')


# --- the verb's grammar holds every value decision_value builds -------------------------


def build(tmp_path, text):
    returned = tmp_path / 'return.md'
    returned.write_text(text)
    return writer.decision_value(returned, PR)


def test_the_byte_bound_is_the_verbs():
    assert writer.DECISIONS_MAX_BYTES == lint._row_item().DECISIONS_MAX_BYTES == 100_000


@pytest.mark.parametrize('text', [
    RETURN,
    '## Decisions\nD1: preserve alpha · beta ordering — reversible\n',
    '## Decisions\nD1: chose a · D2: b — reversible\nD3: c — d\n',
    '## Decisions\nD1: a — b · trailing note\n',
    '## Decisions\n- D1: a — b   \n* D2: c · d — e · f\n',
    '## Decisions\nD1: chose x because y · z — reversible · costly\n',
    '## Decisions\nD1: chose x because y\t—\treversible\n',
    '## Decisions\nD1: chose x because y\u00a0—\u00a0reversible\n',
    '## Decisions\nD1: — — —\n',
    '## Decisions\n' + ''.join(f'D{n}: ' + 'é' * 200 + f' · {n} — r\n' for n in range(1, 13)),
    '## Decisions\nnone — no material decision this build\n',
], ids=['plain', 'separator-in-text', 'label-in-text', 'separator-after-dash', 'bullets-and-spaces',
        'because-reshape', 'because-tab-dash', 'because-no-break-space-dash', 'dashes-only', 'twelve-long-records', 'attested-empty'])
def test_every_value_decision_value_builds_is_accepted_by_the_verb(tmp_path, text):
    value = build(tmp_path, text)
    assert value is not None
    assert len(value.encode('utf-8')) <= writer.DECISIONS_MAX_BYTES
    assert lint._row_item().decisions_form(value) in ('records', 'attested'), value


def test_a_record_holding_the_separator_is_recorded_in_both_stores(sot, tmp_path, capsys):
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: preserve alpha · beta ordering — reversible\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    value = 'D1: preserve alpha · beta ordering — reversible — acme/repo#12'
    assert sot.read_text() == wave()
    assert receipt(ledger_of(sot)) == 'DECISIONS: ' + value
    capsys.readouterr()
    assert lint.main([str(sot), '--db', str(ledger_of(sot))]) == 0
    assert lint_out(capsys)[0] == []


def sized_return(size):
    """A one-record return whose DECISIONS value is exactly ``size`` UTF-8 bytes."""
    tail = ' — reversible — ' + PR
    record = 'D1: ' + 'x' * (size - len(('D1: ' + tail).encode())) + ' — reversible'
    return '## Decisions\n' + record + '\n', record + ' — ' + PR


def test_a_value_at_the_byte_bound_is_recorded_in_both_stores(sot, tmp_path):
    text, value = sized_return(writer.DECISIONS_MAX_BYTES)
    assert len(value.encode()) == writer.DECISIONS_MAX_BYTES
    returned = tmp_path / 'return.md'
    returned.write_text(text)
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert sot.read_text() == wave()
    assert receipt(ledger_of(sot)) == 'DECISIONS: ' + value


@pytest.mark.parametrize('dry', [False, True], ids=['write', 'dry-run'])
def test_a_value_past_the_byte_bound_is_owed_by_name_before_the_verb(sot, tmp_path, capsys, dry):
    text, value = sized_return(writer.DECISIONS_MAX_BYTES + 1)
    returned = tmp_path / 'return.md'
    returned.write_text(text)
    packet = tmp_path / 'packet.md'
    db = ledger_of(sot)
    args = decide_args(sot) + ['--decision-return', str(returned), '--packet', str(packet)]
    events = event_count(db)
    before = sot.read_bytes()
    assert writer.main(args + (['--dry-run'] if dry else [])) == 0
    err = capsys.readouterr().err
    assert 'row_state_decisions_over_cap DE2 bytes=100001 max=100000\nDECISIONS owed: DE2\n' in err
    assert 'decisions receipt' not in err, 'the verb never runs on an over-cap value'
    assert sot.read_bytes() == before
    assert event_count(db) == events
    assert receipt(db) is None
    assert (packet.read_text() if packet.exists() else None) == (None if dry else 'DECISIONS owed: DE2\n')


def test_a_multibyte_value_past_the_byte_bound_is_owed(sot, tmp_path, capsys):
    """Fewer characters than the bound, more UTF-8 bytes: owed, the verb never runs."""
    record = 'D1: ' + 'é' * (writer.DECISIONS_MAX_BYTES // 2) + ' — reversible'
    value = record + ' — ' + PR
    assert len(value) < writer.DECISIONS_MAX_BYTES < len(value.encode())
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\n' + record + '\n')
    before = sot.read_bytes()
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    err = capsys.readouterr().err
    assert f'row_state_decisions_over_cap DE2 bytes={len(value.encode())} max=100000' in err
    assert 'DECISIONS owed: DE2' in err
    assert sot.read_bytes() == before
    assert receipt(ledger_of(sot)) is None


def test_an_over_cap_value_the_markdown_already_holds_is_owed_not_refused(sot, tmp_path, capsys):
    text, value = sized_return(writer.DECISIONS_MAX_BYTES + 1)
    sot.write_text(wave(decisions=value))
    returned = tmp_path / 'return.md'
    returned.write_text(text)
    before = sot.read_bytes()
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert 'row_state_decisions_over_cap DE2 bytes=100001' in capsys.readouterr().err
    assert sot.read_bytes() == before
    assert receipt(ledger_of(sot)) is None


def test_over_cap_value_ignores_terminal_markdown_and_owes(sot, tmp_path, capsys):
    sot.write_text(wave(decisions=OTHER))
    text, _value = sized_return(writer.DECISIONS_MAX_BYTES + 1)
    returned = tmp_path / 'return.md'
    returned.write_text(text)
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert 'row_state_decisions_over_cap' in capsys.readouterr().err


def test_derive_only_uses_exact_return_without_stores(tmp_path, capsys):
    returned = tmp_path / 'return.md'
    returned.write_text('## Decisions\nD1: chose x because y\t—\treversible\n')
    args = ['--derive-only', '--row', 'DE2', '--pr', PR, '--decision-return', str(returned)]
    assert writer.main(args) == 0
    out = capsys.readouterr()
    assert out.out == 'D1: chose x\t—\treversible — ' + PR + '\n'
    assert out.err == ''
    returned.unlink()
    assert writer.main(args) == 3
    out = capsys.readouterr()
    assert out.out == ''
    assert out.err == 'DECISIONS owed: DE2\n'


def test_lint_requires_ledger_and_waiver_is_row_local(sot, capsys, monkeypatch):
    monkeypatch.delenv('LEDGER_DB', raising=False)
    assert lint.main([str(sot)]) == 2
    assert 'decisions_ledger_not_configured' in capsys.readouterr().err
    sot.write_text(wave(decisions=ENTRY) + 'DE2 merged abcdef0\n')
    db = seeded_ledger(ledger_of(sot), rows=('DE2', 'DE20'))
    with open_ledger(db) as lg:
        lg.append(kind='item.note', item_id='DE20', payload={'text': 'other waiver'},
                  idempotency_key='row-item:note:DE20:decisions-waiver', harness='fixture')
    assert lint.main([str(sot), '--db', str(db)]) == 1
    assert 'merged_without_receipt DE2' in capsys.readouterr().out
    with open_ledger(db) as lg:
        lg.append(kind='item.note', item_id='DE2', payload={'text': 'hand merge'},
                  idempotency_key='row-item:note:DE2:decisions-waiver', harness='fixture')
    assert lint.main([str(sot), '--db', str(db)]) == 0
    assert 'row_state_lint: decisions_waived DE2 hand merge' in capsys.readouterr().err


def test_decisions_receipts_required_before_lock_and_full_head(sot, tmp_path, capsys):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    args = decide_args(sot) + ['--decision-return', str(returned)]
    index = args.index('--receipts')
    args[index:index + 2] = []
    assert writer.main(args) == 2
    assert capsys.readouterr().err == 'row_state_receipts_required DE2\n'
    args += ['--receipts', str(tmp_path / 'store'), '--head', 'abcdef0']
    assert writer.main(args) == 2
    assert capsys.readouterr().err == 'row_state_head_not_full\n'


def test_decision_verb_never_takes_a_sot_lock(sot, tmp_path, monkeypatch):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    real = writer._ledger_decisions
    seen = []

    def invoke(args, value):
        seen.append(sot.with_suffix(sot.suffix + '.lock').exists())
        return real(args, value)

    monkeypatch.setattr(writer, '_ledger_decisions', invoke)
    before = sot.read_bytes()
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert seen == [False], 'the network-bound verb must run outside the SoT lock'
    assert sot.read_bytes() == before
    assert receipt(ledger_of(sot)) == 'DECISIONS: ' + VALUE


@pytest.mark.parametrize('return_kind', ['missing', 'empty', 'over-cap'])
def test_decision_owed_needs_no_receipts_or_verb(sot, tmp_path, capsys, monkeypatch, return_kind):
    returned = tmp_path / 'return.md'
    if return_kind == 'over-cap':
        returned.write_text(sized_return(writer.DECISIONS_MAX_BYTES + 1)[0])
    args = decide_args(sot) + ['--decision-return', '' if return_kind == 'empty' else str(returned),
                               '--packet', str(tmp_path / 'packet.md')]
    index = args.index('--receipts')
    del args[index:index + 2]

    def forbidden(*args, **kwargs):
        raise AssertionError('an owed decision must not invoke the ledger verb')

    monkeypatch.setattr(writer, '_ledger_decisions', forbidden)
    before = sot.read_bytes()
    assert writer.main(args) == 0
    err = capsys.readouterr().err
    assert 'DECISIONS owed: DE2\n' in err
    if return_kind == 'over-cap':
        assert 'row_state_decisions_over_cap DE2' in err
    assert (tmp_path / 'packet.md').read_text() == 'DECISIONS owed: DE2\n'
    assert sot.read_bytes() == before
    assert receipt(ledger_of(sot)) is None


def test_decision_missing_receipts_never_reads_a_store(sot, tmp_path, capsys, monkeypatch):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    args = decide_args(sot) + ['--decision-return', str(returned)]
    index = args.index('--receipts')
    del args[index:index + 2]

    def forbidden(*args, **kwargs):
        raise AssertionError('missing receipts must refuse before ledger access')

    monkeypatch.setattr(writer, '_ledger_decisions', forbidden)
    assert writer.main(args) == 2
    assert capsys.readouterr().err == 'row_state_receipts_required DE2\n'


@pytest.mark.parametrize('missing', ['row', 'block', 'file'])
def test_decision_needs_no_sot_row_or_block(sot, tmp_path, capsys, missing):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    if missing == 'file':
        sot.unlink()
    else:
        sot.write_text('unrelated text\n' if missing == 'row' else wave().split('\n\n', 1)[0] + '\n')
    assert writer.main(decide_args(sot) + ['--decision-return', str(returned)]) == 0
    assert receipt(ledger_of(sot)) == 'DECISIONS: ' + VALUE


@pytest.mark.parametrize('dry', [False, True], ids=['write', 'dry-run'])
def test_decision_verb_argv_is_bound_and_check_only_on_dry_run(sot, tmp_path, monkeypatch, dry):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    args = decide_args(sot) + ['--decision-return', str(returned), *(['--dry-run'] if dry else [])]
    real = writer.subprocess.run
    seen = []

    def invoke(argv, **kwargs):
        if argv[:3] == ['bash', str(writer.ROW_ITEM), 'decisions']:
            seen.append(argv)
        return real(argv, **kwargs)

    monkeypatch.setattr(writer.subprocess, 'run', invoke)
    assert writer.main(args) == 0
    expected = ['bash', str(writer.ROW_ITEM), 'decisions', 'DE2', '--value=' + VALUE,
                '--pr=' + PR, '--receipts=' + args[args.index('--receipts') + 1], '--head=' + '1' * 40,
                *(['--check'] if dry else []), '--db=' + str(ledger_of(sot)),
                '--harness=test', '--agent=seat-a']
    assert seen == [expected]
    assert receipt(ledger_of(sot)) == (None if dry else 'DECISIONS: ' + VALUE)


def test_decision_unbound_refuses_without_close_dual_write(sot, tmp_path, capsys, monkeypatch):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    args = decide_args(sot) + ['--decision-return', str(returned)]
    state = Path(os.environ['GH_STATE']) / 'served.json'
    document = json.loads(state.read_text())
    response = json.loads(document['stdout'])
    response['data']['repository']['pullRequest']['mergeCommit']['message'] = 't\n\nGated-Merge: gated-merge'
    document['stdout'] = json.dumps(response)
    state.write_text(json.dumps(document))
    calls = []
    monkeypatch.setattr(writer, '_ledger_row_state', lambda args: calls.append(args))
    before = sot.read_bytes()
    assert writer.main(args) == 2
    err = capsys.readouterr().err
    assert 'row_item_decisions_unbound DE2 -- reviewed_head_none:' in err
    assert 'row_state_decisions_ledger_refused DE2 exit=3' in err
    assert calls == []
    assert receipt(ledger_of(sot)) is None
    assert sot.read_bytes() == before


def test_decision_receipt_precedes_close_dual_write(sot, tmp_path, capsys, monkeypatch):
    returned = tmp_path / 'return.md'
    returned.write_text(RETURN)
    args = decide_args(sot) + ['--decision-return', str(returned)]
    monkeypatch.setenv('LEDGER_DB', str(ledger_of(sot)))
    real = writer._ledger_row_state
    seen = []

    def invoke(args):
        seen.append(receipt(ledger_of(sot)))
        return real(args)

    monkeypatch.setattr(writer, '_ledger_row_state', invoke)
    assert writer.main(args) == 0
    assert seen == ['DECISIONS: ' + VALUE]
    assert 'ledger close dual-write:' in capsys.readouterr().err


@pytest.mark.parametrize('markdown', ['none yet', ENTRY, OTHER])
@pytest.mark.parametrize('present', [False, True], ids=['no-receipt', 'receipt'])
def test_lint_merged_evidence_requires_receipt_regardless_of_markdown(sot, capsys, markdown, present):
    sot.write_text(wave(decisions=markdown) + 'DE2 merged abcdef0\n')
    db = seeded_ledger(ledger_of(sot))
    if present:
        plant_receipt(db, 'DECISIONS: ' + VALUE)
    before = event_count(db)
    assert lint.main([str(sot), '--db', str(db)]) == (0 if present else 1)
    out = capsys.readouterr()
    if present:
        assert out.out == ''
    else:
        assert out.out.startswith('row_state_lint: merged_without_receipt DE2 merged evidence at line ')
    assert event_count(db) == before


def test_lint_waiver_never_licenses_malformed_receipt(sot, capsys):
    db = seeded_ledger(ledger_of(sot))
    plant_receipt(db, 'garbage')
    with open_ledger(db) as lg:
        lg.append(kind='item.note', item_id='DE2', payload={'text': 'hand merge'},
                  idempotency_key='row-item:note:DE2:decisions-waiver', harness='fixture')
    assert lint.main([str(sot), '--db', str(db)]) == 1
    out = capsys.readouterr()
    assert out.out == 'row_state_lint: decisions_receipt_malformed DE2 invalid receipt on DE2\n'
    assert 'decisions_waived' not in out.err
