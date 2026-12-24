"""Supplied paths/meters, exercised through real consumers in copies.

Corrupt source is an installation error, not a meter sample or endpoint failure.
Every child has a finite timeout and a synthetic HOME; usage I/O is injected.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
SKILL = Path('skills/session-handoff')
OWNER = Path('scripts/lanes')
SOURCE = Path('config/harness-core/close-paths-meter.json')
HELPER = OWNER / 'close_paths_meter_contract.py'
ENTRIES = (SKILL / 'harness_paths.py', SKILL / 'step9_meter_resample.py', Path('scripts/lanes/anthropic_usage.py'))
ERROR = 'invalid close-paths-meter declaration'
REQUIRED = {'omp_usage': 23, 'grok_build': 42, 'codex_7d': 11}


@pytest.fixture
def tree(tmp_path, monkeypatch):
    tree = tmp_path / 'checkout'
    files = (
        *ENTRIES, SKILL / 'config.json', Path('skills/_lib/harness_root.py'),
        Path('skills/_lib/overrides.py'), Path('skills/_lib/sot_rows.py'),
        Path('skills/_lib/contract_grammar.py'), Path('scripts/lanes/spawn_fields.py'),
        Path('scripts/lanes/spawn_ledger.py'), Path('scripts/lane_engine.py'),
        Path('scripts/lane_engine_identity.py'),
        *(SKILL / name for name in (
            'close_evidence_contract.py', 'close_roots_contract.py',
            'close_records_rail.py', 'owed_design_passes.py',
            'single_family_docs_batch.py', 'close_ask_rail.py',
        )),
    )
    for relative in files:
        target = tree / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, target)
    for relative in (SOURCE, HELPER):
        target = tree / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        original = ROOT / 'scripts/lanes/tests/fixtures/close-config/close-paths-meter.json' if relative == SOURCE else ROOT / relative
        shutil.copy2(original, target)
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tree / 'config'))
    for name in ('close-evidence.json', 'close-roots.json'):
        shutil.copy2(ROOT / 'scripts/lanes/tests/fixtures/close-config' / name, tree / SOURCE.parent / name)
    monkeypatch.delenv('HARNESS_ROOT', raising=False)
    monkeypatch.delenv('LEDGER_DB', raising=False)
    monkeypatch.chdir(tmp_path)
    return tree


def load(tree, relative, name=None):
    name = name or '_profile_' + relative.stem
    spec = importlib.util.spec_from_file_location(name, tree / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # Existing consumers contain dataclasses.
    spec.loader.exec_module(module)
    return module


def child(tree, entry, args=(), input=b''):
    # A validator mutant may admit corrupt source. Even then, no child may
    # reach a real credential command or provider.
    if entry == ENTRIES[2]:
        args = ['--token-command', 'false', *args]
    env = {'HOME': os.environ['HOME'], 'XDG_CONFIG_HOME': os.environ['XDG_CONFIG_HOME'], 'PATH': os.environ['PATH'], 'LC_ALL': 'C', 'TZ': 'UTC', 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONPATH': ''}
    return subprocess.run([sys.executable, '-I', str(tree / entry), *args], input=input,
                          capture_output=True, env=env, timeout=10)


def assert_source_failure(proc, entry):
    if entry == ENTRIES[0]:
        expected = (2, b'', f'harness_paths: {ERROR}\n'.encode())
    elif entry == ENTRIES[1]:
        expected = (1, f'FAIL\n  {ERROR}\n'.encode(), b'')
    else:
        expected = (1, f'UNAVAILABLE (last cached reading: unknown) — close_paths_meter_declaration_invalid: {ERROR}\n'.encode(), b'')
    def normalize(output):
        return re.sub(rb" \((?:missing|provenance|unreadable|encoding|json|schema)\): [^\n]+", b"", output)
    assert (proc.returncode, normalize(proc.stdout), normalize(proc.stderr)) == expected, 'source failure must preserve its entry-specific streams/status'


@pytest.mark.parametrize('entry', ENTRIES)
def test_broken_source_precedes_external_io(tree, entry):
    (tree / SOURCE).write_text('{"unexpected":true}')
    args = ['--init-root', str(tree / 'must-not-exist')] if entry == ENTRIES[0] else ([str(tree / 'missing-input')] if entry == ENTRIES[1] else ['--cache-file', str(tree / 'existing-cache'), '--token-command', 'must-not-run'])
    assert_source_failure(child(tree, entry, args), entry)
    assert not (tree / 'must-not-exist').exists(), 'invalid declaration created a root'


@pytest.mark.parametrize('entry,args', (
    (ENTRIES[0], ['--init-root', 'must-not-exist']),
    (ENTRIES[0], ['--write']),
    (ENTRIES[1], []),
    (ENTRIES[1], ['missing-input.json']),
    (ENTRIES[2], []),
    (ENTRIES[2], ['--json']),
))
def test_source_gate_prevents_external_operations(tree, entry, args, monkeypatch, capsys):
    import runpy

    (tree / SOURCE).write_text('{}')

    def forbidden(*args, **kwargs):
        pytest.fail('invalid declaration reached external I/O')

    class UnreadableInput(io.StringIO):
        read = forbidden

    monkeypatch.setattr(Path, 'read_text', forbidden)
    monkeypatch.setattr(Path, 'mkdir', forbidden)
    monkeypatch.setattr(subprocess, 'run', forbidden)
    monkeypatch.setattr(sys, 'stdin', UnreadableInput())
    monkeypatch.setattr(sys, 'argv', [str(tree / entry), *args])
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(tree / entry), run_name='__main__')
    assert caught.value.code == (2 if entry == ENTRIES[0] else 1)
    output = capsys.readouterr()
    if entry == ENTRIES[2] and '--json' in args:
        assert json.loads(output.out)['refusal'] == 'close_paths_meter_declaration_invalid'
        assert output.err == ''
    else:
        assert_source_failure(subprocess.CompletedProcess([], caught.value.code, output.out.encode(), output.err.encode()), entry)


def invalid_sources():
    valid = {'defaults': {'mirror_dir': '~/Desktop/CLAUDE-NEXT/', 'report_dir': '~/.claude/logs/session-handoff/', 'usage_cache': '~/.claude/state/anthropic-usage-cache.json'},
             'meters': [{'role': role, 'key': key, 'required': required} for role, key, required in [('primary', 'omp_usage', True), ('build', 'grok_build', True), ('weekly', 'codex_7d', True), ('advisory', 'anthropic_usage', False)]]}
    yield 'encoding', json.dumps(valid).encode() + b'\xff'
    yield 'json', b'{'
    for value in (None, [], 4, 'x'):
        yield 'top-' + repr(value), json.dumps(value).encode()
    paths = [(), ('defaults',), ('meters', 0)]
    for path in paths:
        for change in ('extra', 'missing'):
            obj = json.loads(json.dumps(valid))
            node = obj
            for key in path:
                node = node[key]
            if change == 'extra':
                node['extra'] = True
            else:
                node.pop(next(iter(node)))
            yield f'fields-{path}-{change}', json.dumps(obj).encode()
    text = json.dumps(valid)
    for name, old, new in [('top', '"defaults":', '"meters":[],"defaults":'), ('defaults', '"mirror_dir":', '"report_dir":"~/x/","mirror_dir":'), ('record', '"role": "primary"', '"role":"primary","role":"primary"')]:
        yield 'duplicate-' + name, text.replace(old, new, 1).encode()
    for field in ('mirror_dir', 'report_dir', 'usage_cache'):
        for value in (None, True, 4, [], {}, '', '/absolute', '~/', '~/a//b', '~/a/./b', '~/a/../b', '~/a\\b', '~/a\x00b', '~/a~b', '~/a$b'):
            obj = json.loads(text)
            obj['defaults'][field] = value
            yield f'path-{field}-{value!r}', json.dumps(obj).encode()
    obj = json.loads(text)
    obj['defaults']['usage_cache'] = '~/cache/'
    yield 'cache-trailing-slash', json.dumps(obj).encode()
    for field in ('defaults', 'meters'):
        for value in (None, 1, 'x', {} if field == 'meters' else []):
            obj = json.loads(text)
            obj[field] = value
            yield f'container-{field}-{value!r}', json.dumps(obj).encode()
    for field, values in [('role', [None, 4, [], {}, '', 'unknown', 'build']), ('key', [None, False, 4, [], {}, '', 'grok_build']), ('required', [None, 'true', 1, [], {}, float('nan'), float('inf'), -float('inf')])]:
        for value in values:
            obj = json.loads(text)
            obj['meters'][0][field] = value
            yield f'meter-{field}-{value!r}', json.dumps(obj).encode()
    for value in (None, [], 'entry', 42):
        obj = json.loads(text)
        obj['meters'][0] = value
        yield f'record-{value!r}', json.dumps(obj).encode()
    for count in (0, 3, 5):
        obj = json.loads(text)
        obj['meters'] = (obj['meters'] + [obj['meters'][0]])[:count] if count else []
        yield f'meter-count-{count}', json.dumps(obj).encode()


INVALID = tuple(invalid_sources())


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('name,raw', INVALID, ids=[name for name, raw in INVALID])
def test_whole_source_validation(tree, entry, name, raw):
    (tree / SOURCE).write_bytes(raw)
    assert_source_failure(child(tree, entry), entry)
    with pytest.raises(OSError, match='^' + ERROR + r' \('):
        load(tree, entry)


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('relative', (SOURCE, HELPER))
@pytest.mark.parametrize('state', ('missing', 'link', 'directory'))
def test_source_provenance(tree, entry, relative, state):
    old_decoy(tree)
    target = tree / relative
    saved = target.with_suffix(target.suffix + '.retained')
    target.rename(saved)
    if state == 'link':
        target.symlink_to(saved)
    elif state == 'directory':
        target.mkdir()
    assert_source_failure(child(tree, entry), entry)
    with pytest.raises(OSError, match='^' + ERROR) as caught:
        load(tree, entry)
    assert caught.value.reason == ('missing' if state == 'missing' else 'provenance')


@pytest.mark.parametrize('entry', ENTRIES)
def test_import_and_nonmain_runpy_fail_closed(tree, entry):
    (tree / SOURCE).write_text('{}')
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        with pytest.raises(OSError, match='^' + ERROR + r' \(schema\): '):
            load(tree, entry)
        import runpy
        with pytest.raises(OSError, match='^' + ERROR + r' \(schema\): '):
            runpy.run_path(str(tree / entry), run_name='not_main')
    assert (out.getvalue(), err.getvalue()) == ('', '')


@pytest.mark.parametrize('entry', ENTRIES)
def test_help_and_syntax_precede_source_gate(tree, entry):
    (tree / SOURCE).write_text('{}')
    help_result = child(tree, entry, ['--help'])
    assert help_result.returncode == 0 and help_result.stderr == b''
    if entry == ENTRIES[2]:
        assert b''.join(f'(default unavailable: {ERROR} (schema): {tree / SOURCE})'.encode().split()) in b''.join(help_result.stdout.split())
    syntax = child(tree, entry, ['--not-an-option'])
    assert syntax.returncode == 2 and b'unrecognized arguments: --not-an-option' in syntax.stderr
    assert ERROR.encode() not in syntax.stderr


def test_paths_ignored_warning_precedes_source_gate(tree):
    (tree / SOURCE).write_text('{}')
    proc = child(tree, ENTRIES[0], ['--report-only-if-sot-absent', '--write', 'unknown'])
    assert (proc.returncode, proc.stdout, proc.stderr) == (2, b'', f'harness_paths: --report-only-if-sot-absent is ignored (SOT-RETIRE1b)\nharness_paths: {ERROR} (schema): {tree / SOURCE}\n'.encode())


def test_usage_json_source_failure_uses_only_render_clock(tree):
    (tree / SOURCE).write_text('{}')
    # The script guard is exercised in a child with a fixed formatter via runpy.
    program = "import runpy,sys; from unittest.mock import patch; from datetime import datetime,timezone; " + \
              "path=sys.argv[1]; sys.argv=[path,'--json','--cache-file','missing','--token-command','must-not-run']; " + \
              "fixed=type('Clock',(datetime,),{'now':classmethod(lambda cls,tz=None: datetime(2026,10,30,12,34,56,tzinfo=timezone.utc))}); " + \
              "ctx=patch('datetime.datetime',fixed); ctx.start(); runpy.run_path(path,run_name='__main__')"
    proc = subprocess.run([sys.executable, '-I', '-c', program, str(tree / ENTRIES[2])], capture_output=True, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=10)
    expected = {'status': 'UNAVAILABLE', 'checked_at': '2026-10-30T12:34:56Z', 'refusal': 'close_paths_meter_declaration_invalid', 'detail': f'{ERROR} (schema): {tree / SOURCE}', 'last_reading_age': 'unknown'}
    assert (proc.returncode, proc.stdout, proc.stderr) == (1, (json.dumps(expected, indent=2) + '\n').encode(), b'')


@pytest.mark.parametrize('key', tuple(REQUIRED))
@pytest.mark.parametrize('value', ['missing', '', None])
def test_registered_required_flags_guard_empty_stamp(tree, key, value):
    module = load(tree, ENTRIES[1])
    sample = {k: v for k, v in REQUIRED.items() if k != key}
    if value != 'missing':
        sample[key] = value
    result = module.check_step9_meter_resample({}, sample)
    assert not result.passed and key in result.message, 'required flag failed to block an unstamped missing sample'


@pytest.mark.parametrize('value', ['missing', '', 'new'])
def test_registered_advisory_key_and_flag(tree, value):
    module = load(tree, ENTRIES[1])
    sample = dict(REQUIRED)
    if value != 'missing':
        sample['anthropic_usage'] = value
    result = module.check_step9_meter_resample({'anthropic_usage': 'old'}, sample)
    assert result.passed and 'anthropic_usage' in result.advisory, 'advisory must not block a close'


def test_registered_order_controls_missing_diagnostic(tree):
    result = load(tree, ENTRIES[1]).check_step9_meter_resample({}, {})
    assert result.message == 'Final meter sample omitted required key(s) or has blank value(s): omp_usage, grok_build, codex_7d — failing the write'


def test_flags_not_positions_control_consumption(tree):
    document = json.loads((tree / SOURCE).read_bytes())
    document['meters'][0]['required'] = False
    document['meters'][3]['required'] = True
    document['meters'] = document['meters'][2:] + document['meters'][:2]
    (tree / SOURCE).write_text(json.dumps(document))
    module = load(tree, ENTRIES[1])
    result = module.check_step9_meter_resample({}, {'grok_build': 42, 'codex_7d': 11, 'anthropic_usage': 7})
    assert result.passed, 'validated required flags, not array positions, govern omissions'
    result = module.check_step9_meter_resample({'omp_usage': 'old'}, {'grok_build': 42, 'codex_7d': 11, 'anthropic_usage': 7})
    assert result.passed and 'omp_usage' in result.advisory


def test_snapshots_survive_source_removal(tree):
    paths, meters, usage = [load(tree, entry) for entry in ENTRIES]
    (tree / SOURCE).rename(tree / OWNER / 'retained-source.json')
    (tree / HELPER).rename(tree / OWNER / 'retained-helper.py')
    root = tree / 'instance'
    assert paths.handoff_mirror_path({'harness_root': {'root': str(root)}}) == Path.home() / 'example-mirror'
    assert paths._printout({}, config_path_or_dict={}, report_dir=None) == 0
    report = next((Path.home() / '.claude/logs/session-handoff').glob('*-printout.md'))
    assert report.read_bytes() == b'printout: no SoT at (unset) \xe2\x80\x94 report written, not a close\n'
    assert meters.check_step9_meter_resample({}, REQUIRED).passed
    cache = Path.home() / '.claude/state/anthropic-usage-cache.json'
    cache.parent.mkdir(parents=True)
    cache.write_text('{"checked_at":"snapshot-age"}')
    reading = usage.run(token_run=lambda *a, **k: subprocess.CompletedProcess([], 1, '', 'offline'), http_get=lambda *a: pytest.fail('HTTP must not run'), now=datetime(2026, 10, 30, tzinfo=timezone.utc))
    assert reading.last_reading_age == 'snapshot-age'


def test_registered_mirror_default_and_config_precedence(tree):
    module = load(tree, ENTRIES[0])
    cfg = {'harness_root': {'root': str(tree / 'instance')}}
    assert module.handoff_mirror_path(cfg) == Path.home() / 'example-mirror'
    cfg['handoff_mirror_path'] = '~/explicit'
    assert module.handoff_mirror_path(cfg) == Path.home() / 'explicit'
    cfg['harness_root']['delivery'] = {'handoff_mirror_path': 'delivery'}
    assert module.handoff_mirror_path(cfg) == tree / 'instance/delivery', 'delivery mirror override must win'


def test_registered_report_default_writes_artifact(tree, capsys):
    module = load(tree, ENTRIES[0])
    assert module._printout({}, config_path_or_dict={}, report_dir=None) == 0
    reports = tuple((Path.home() / '.claude/logs/session-handoff').glob('*-printout.md'))
    assert len(reports) == 1
    assert reports[0].read_bytes() == b'printout: no SoT at (unset) \xe2\x80\x94 report written, not a close\n'
    assert capsys.readouterr().out.encode() == reports[0].read_bytes()


def test_cache_default_is_import_expanded_and_explicit_wins(tree, monkeypatch):
    usage = load(tree, ENTRIES[2])
    original = Path.home()
    for home, age in [(original, 'import-home'), (tree / 'new-home', 'current-home')]:
        dest = home / '.claude/state/anthropic-usage-cache.json'
        dest.parent.mkdir(parents=True)
        dest.write_text(json.dumps({'checked_at': age}))
    monkeypatch.setenv('HOME', str(tree / 'new-home'))
    kwargs = {'token_run': lambda *a, **k: subprocess.CompletedProcess([], 1, '', 'offline'), 'http_get': lambda *a: pytest.fail('HTTP must not run')}
    assert usage.run(**kwargs).last_reading_age == 'import-home'
    assert usage.run(cache_path=Path.home() / '.claude/state/anthropic-usage-cache.json', **kwargs).last_reading_age == 'current-home'


@pytest.mark.parametrize('entry', ENTRIES)
def test_helper_syntax_error_is_not_relabelled(tree, entry):
    (tree / HELPER).write_text('this is not python !!!')
    result = child(tree, entry)
    assert result.returncode != 0 and b'SyntaxError' in result.stderr
    assert ERROR.encode() not in result.stdout


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('relative', (SOURCE, HELPER))
def test_unreadable_source_refuses_without_partial_action(tree, entry, relative, monkeypatch):
    read, opened = Path.read_bytes, os.open

    def denied(path, *args, **kwargs):
        if path == tree / relative:
            raise PermissionError('synthetic source read denial')
        return opened(path, *args, **kwargs)

    def denied_helper(path):
        if path == tree / relative:
            raise PermissionError('synthetic source read denial')
        return read(path)

    monkeypatch.setattr(os, 'open', denied)
    monkeypatch.setattr(Path, 'read_bytes', denied_helper)
    with pytest.raises(OSError, match='^' + ERROR) as caught:
        load(tree, entry)
    assert caught.value.reason == 'unreadable'


@pytest.mark.parametrize('entry', ENTRIES)
def test_invalid_loader_is_a_source_failure(tree, entry, monkeypatch):
    locate = importlib.util.spec_from_file_location

    def invalid(name, path, *args, **kwargs):
        if Path(path).name == HELPER.name:
            return None
        return locate(name, path, *args, **kwargs)

    monkeypatch.setattr(importlib.util, 'spec_from_file_location', invalid)
    with pytest.raises(OSError, match='^' + ERROR) as caught:
        load(tree, entry)
    assert caught.value.reason == 'loader'


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('relative', (SOURCE, HELPER))
def test_nonregular_source_refuses_before_read(tree, entry, relative):
    target = tree / relative
    target.rename(target.with_suffix('.retained'))
    target.mkdir()
    with pytest.raises(OSError, match='^' + ERROR) as caught:
        load(tree, entry)
    assert caught.value.reason == 'provenance'


@pytest.mark.parametrize('entry', ENTRIES)
def test_helper_parent_substitution_never_executes_decoy(tree, entry, monkeypatch):
    parent = tree / OWNER
    decoy = tree / 'decoy'
    decoy.mkdir()
    marker = tree / 'decoy-helper-executed'
    (decoy / HELPER.name).write_text(
        f'from pathlib import Path\nPath({str(marker)!r}).write_text("executed")\n'
        'raise RuntimeError("decoy helper executed")\n'
    )
    resolve = Path.resolve
    swapped = False

    def substitute(path, *args, **kwargs):
        nonlocal swapped
        physical = resolve(path, *args, **kwargs)
        if path == tree / entry and not swapped:
            swapped = True
            parent.rename(tree / 'retained-lanes')
            parent.symlink_to(decoy, target_is_directory=True)
        return physical

    monkeypatch.setattr(Path, 'resolve', substitute)
    try:
        with pytest.raises(OSError, match='^' + ERROR) as caught:
            load(tree, entry)
    finally:
        assert not marker.exists(), 'parent-swapped decoy helper executed'
    assert caught.value.reason == 'provenance'


@pytest.mark.parametrize('entry', ENTRIES)
def test_helper_ancestor_substitution_never_executes_decoy(tree, entry, monkeypatch):
    ancestor = tree / 'scripts'
    decoy = tree / 'decoy-scripts'
    shutil.copytree(ancestor, decoy)
    marker = tree / 'decoy-helper-executed'
    (decoy / 'lanes' / HELPER.name).write_text(
        f'from pathlib import Path\nPath({str(marker)!r}).write_text("executed")\n'
        'raise RuntimeError("ancestor-swapped decoy helper executed")\n'
    )
    resolve = Path.resolve
    swapped = False

    def substitute(path, *args, **kwargs):
        nonlocal swapped
        physical = resolve(path, *args, **kwargs)
        if path == tree / entry and not swapped:
            ancestor.rename(tree / 'retained-scripts')
            ancestor.symlink_to(decoy, target_is_directory=True)
            swapped = True
        return physical

    monkeypatch.setattr(Path, 'resolve', substitute)
    try:
        with pytest.raises(OSError, match='^' + ERROR) as caught:
            load(tree, entry)
    finally:
        assert not marker.exists(), 'ancestor-swapped decoy helper executed'
    assert caught.value.reason == 'provenance'
    assert swapped
    parent = tree / OWNER
    assert parent.is_dir() and not parent.is_symlink()
    assert parent.resolve() != parent


@pytest.mark.parametrize('entry', ENTRIES)
@pytest.mark.parametrize('entrance', ('checkout', 'directory', 'file'))
def test_physical_entrances_ignore_ambient_helper_and_cwd(tree, monkeypatch, entry, entrance):
    from types import SimpleNamespace
    monkeypatch.setitem(sys.modules, '_close_paths_meter_contract', SimpleNamespace(
        _DeclarationError=OSError, _load=lambda: pytest.fail('ambient helper reused')))
    marker = tree / 'cwd-helper-executed'
    Path('close_paths_meter_contract.py').write_text(
        f'from pathlib import Path\nPath({str(marker)!r}).write_text("executed")\n'
        'raise RuntimeError("cwd helper executed")\n'
    )
    alias = tree.parent / 'installed-alias'
    if entrance == 'checkout':
        alias.symlink_to(tree, target_is_directory=True)
        target = alias / entry
    elif entrance == 'directory':
        alias.symlink_to(tree / entry.parent, target_is_directory=True)
        target = alias / entry.name
    else:
        alias = alias.with_suffix('.py')
        alias.symlink_to(tree / entry)
        target = alias
    try:
        module = load(tree, target)
        if entry == ENTRIES[0]:
            assert module.handoff_mirror_path({'harness_root': {'root': str(tree / 'instance')}}) == Path.home() / 'example-mirror'
        elif entry == ENTRIES[1]:
            assert module.check_step9_meter_resample({}, REQUIRED).passed
        else:
            cache = Path.home() / '.claude/state/anthropic-usage-cache.json'
            cache.parent.mkdir(parents=True)
            cache.write_text('{"checked_at":"physical-source"}')
            reading = module.run(token_run=lambda *a, **k: subprocess.CompletedProcess([], 1, '', 'offline'))
            assert reading.last_reading_age == 'physical-source'
    finally:
        assert not marker.exists(), 'cwd helper executed'


@pytest.mark.parametrize('args', ([], ['--json'], ['unknown'], ['--write'], ['--write', '--report-dir', ' ']))
def test_paths_source_gate_precedes_config_and_key_failures(tree, args):
    (tree / SOURCE).write_text('{}')
    assert_source_failure(child(tree, ENTRIES[0], args), ENTRIES[0])


@pytest.mark.parametrize('caller', ('scripts/lane_pick.py', 'scripts/lanes/meter_board.py'))
def test_outside_top_level_import_retains_traceback_boundary(tree, caller):
    target = tree / caller
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / caller, target)
    if target.name == 'lane_pick.py':
        # The parser imports its source choices before the meter modules.
        choices = Path('skills/_lib/lane_picks.py')
        shutil.copy2(ROOT / choices, tree / choices)
    (tree / SOURCE).write_text('{}')
    # Sole --help bypasses validation; an unknown option must not.
    proc = child(tree, Path(caller), ['--unknown'])
    assert proc.returncode != 0 and b'Traceback' in proc.stderr and ERROR.encode() in proc.stderr
    assert proc.stdout == b''


def old_decoy(tree):
    """An intact old tree is adversarial input, never a shipping fallback."""
    for relative in (SOURCE, HELPER):
        shutil.copy2(tree / relative, tree / SKILL / relative.name)


@pytest.mark.parametrize('entry', ENTRIES)
def test_relocated_contract_without_old_files(tree, entry):
    assert not (tree / SKILL / HELPER.name).exists()
    assert not (tree / SKILL / SOURCE.name).exists()
    module = load(tree, entry)
    if entry == ENTRIES[0]:
        assert module.handoff_mirror_path({'harness_root': {'root': str(tree / 'instance')}}) == Path.home() / 'example-mirror'
    elif entry == ENTRIES[1]:
        assert module.check_step9_meter_resample({}, REQUIRED).passed
    else:
        assert module.DEFAULT_CACHE_PATH == Path.home() / '.claude/state/anthropic-usage-cache.json', 'default cache must use the supplied usage-cache field'


@pytest.mark.parametrize('entry', ENTRIES[:2])
def test_skills_only_tree_refuses_even_with_old_decoy(tree, entry):
    old_decoy(tree)
    (tree / 'scripts').rename(tree / 'retained-scripts')
    with pytest.raises(OSError, match='^' + ERROR) as caught:
        load(tree, entry)
    assert caught.value.reason == 'missing', 'skills-only copy must refuse without the lanes contract'
    assert_source_failure(child(tree, entry), entry)


@pytest.mark.parametrize('relative', (HELPER,))
def test_relocated_contract_has_exact_lanes_ownership(relative):
    parts = json.loads((ROOT / 'layers.json').read_bytes())['parts']
    assert parts.get(relative.as_posix()) == 'lanes', 'relocated contract must be explicitly owned by lanes'


@pytest.mark.parametrize('relative', (HELPER,))
def test_relocated_and_historical_contract_paths_are_guarded(relative):
    classifier = load(ROOT, Path('scripts/review_receipts.py'))
    assert classifier.diff_tier([relative.as_posix()]) == ('guard', [relative.as_posix()]), 'contract path must require guard review'


CONTRACTS = (
    (SKILL / 'close_evidence_contract.py', 'close-evidence.json'),
    (SKILL / 'close_roots_contract.py', 'close-roots.json'),
    (HELPER, 'close-paths-meter.json'),
)
CONSUMERS = (
    *((SKILL / script, document) for script, document in (
        ('close_records_rail.py', 'close-evidence.json'),
        ('owed_design_passes.py', 'close-evidence.json'),
        ('single_family_docs_batch.py', 'close-evidence.json'),
        ('close_ask_rail.py', 'close-roots.json'),
    )),
    *((entry, 'close-paths-meter.json') for entry in ENTRIES),
)


def consumer(tree, name):
    return load(tree, SKILL / (name + '.py'))


@pytest.mark.parametrize('helper,name', CONTRACTS)
def test_supplied_snapshot_matches_historic_values(tree, helper, name):
    module = load(tree, helper)
    document = json.loads((ROOT / 'scripts/lanes/tests/fixtures/close-config' / name).read_bytes())
    supplied = tree / SOURCE.parent / name
    actual = module._load(supplied)
    if name == 'close-evidence.json':
        expected = (
            tuple(document['model_families'].items()), document['reviewing_family'],
            document['owed_lane'], document['owed_receipt_pattern'],
            tuple(document['transcript_roles'].items()),
            tuple(document['context_window_roles'].values()),
            tuple(document['scratch_defaults'].values()), document['spawn_exemption_literal'],
        )
        actual = (*actual[:3], actual[3].pattern, *actual[4:])
    elif name == 'close-roots.json':
        expected = tuple(tuple(parts) for parts in document.values())
    else:
        expected = (
            tuple(document['defaults'].values()),
            tuple(tuple(item.values()) for item in document['meters']),
        )
    assert actual == expected, 'supplied bytes must preserve every published value and position'


@pytest.mark.parametrize('helper,name', CONTRACTS)
@pytest.mark.parametrize('fault,reason', (
    ('unsupplied', 'unsupplied'), ('missing', 'missing'),
    ('symlink', 'provenance'), ('directory', 'provenance'),
    ('fifo', 'provenance'), ('unreadable', 'unreadable'),
    ('encoding', 'encoding'), ('json', 'json'), ('duplicate', 'json'),
    ('schema', 'schema'),
))
def test_supplied_refusal_is_named_and_path_bound(tree, monkeypatch, helper, name, fault, reason):
    module = load(tree, helper)
    supplied = tree / SOURCE.parent / name
    original = supplied.read_bytes()
    (tree / helper.parent / name).write_bytes(original)
    saved = supplied.with_suffix('.retained')
    if fault in ('missing', 'symlink', 'directory', 'fifo'):
        supplied.rename(saved)
        if fault == 'symlink':
            supplied.symlink_to(saved)
        elif fault == 'directory':
            supplied.mkdir()
        elif fault == 'fifo':
            os.mkfifo(supplied)
    elif fault == 'encoding':
        supplied.write_bytes(b'\xff')
    elif fault == 'json':
        supplied.write_bytes(b'{')
    elif fault == 'duplicate':
        key, value = next(iter(json.loads(original).items()))
        supplied.write_text(original.decode().rstrip()[:-1] + ',' + json.dumps(key) + ':' + json.dumps(value) + '}')
    elif fault == 'schema':
        supplied.write_bytes(b'{}')
    opened = []
    real_open = os.open
    def observe(path, *args, **kwargs):
        opened.append(path)
        if fault == 'unreadable' and path == supplied:
            raise PermissionError('supplied document is unreadable')
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(os, 'open', observe)
    source = None if fault == 'unsupplied' else supplied
    with pytest.raises(module._DeclarationError) as caught:
        module._load(source)
    assert caught.value.reason == reason, 'wrong named refusal for supplied document'
    assert caught.value.path == source, 'refusal must bind to the actual supplied path'
    assert str(caught.value).endswith(f'({reason}): {source}'), 'diagnostic must name reason and path'
    assert opened == ([] if source is None else [supplied]), 'no sibling or fallback may be opened'


@pytest.mark.parametrize('helper,name', CONTRACTS)
def test_config_parent_alias_and_one_descriptor_snapshot(tree, helper, name, monkeypatch):
    module = load(tree, helper)
    supplied = tree / SOURCE.parent / name
    expected = module._load(supplied)
    alias = tree / 'linked-config'
    alias.symlink_to(supplied.parent, target_is_directory=True)
    source = alias / name
    opened = []
    real_open = os.open
    def replace_after_open(path, *args, **kwargs):
        descriptor = real_open(path, *args, **kwargs)
        if path == source:
            opened.append(path)
            path.rename(path.with_suffix('.retained'))
            path.write_text('{}')
        return descriptor
    monkeypatch.setattr(os, 'open', replace_after_open)
    observed = None
    try:
        observed = module._load(source)
    except module._DeclarationError:
        pass
    assert observed == expected, 'linked config parent and opened-inode snapshot must remain usable'
    assert opened == [source], 'a supplied document is opened once'


@pytest.mark.parametrize('entry,name', CONSUMERS)
def test_each_consumer_refuses_missing_supply_despite_valid_sibling(tree, entry, name):
    supplied = tree / SOURCE.parent / name
    (tree / entry.parent / name).write_bytes(supplied.read_bytes())
    supplied.rename(supplied.with_suffix('.retained'))
    with pytest.raises(OSError) as caught:
        load(tree, entry)
    assert caught.value.reason == 'missing', 'consumer must not use a sibling or built-in declaration'
    assert caught.value.path == supplied, 'consumer must resolve the bare name through overrides'


@pytest.mark.parametrize('entry,name', CONSUMERS)
def test_each_cli_names_missing_configuration(tree, entry, name):
    supplied = tree / SOURCE.parent / name
    supplied.rename(supplied.with_suffix('.retained'))
    arguments = {
        'close_records_rail.py': ['absent-stamp'],
        'owed_design_passes.py': ['--scratch', str(tree)],
        'single_family_docs_batch.py': ['check', 'absent-log', 'absent-receipt'],
        'close_ask_rail.py': ['absent-session'],
        'harness_paths.py': [],
        'step9_meter_resample.py': ['absent-input'],
        'anthropic_usage.py': ['--help'],
    }
    result = child(tree, entry, arguments[entry.name])
    output = b' '.join((result.stdout + result.stderr).split())
    assert b''.join(f'(missing): {supplied}'.encode().split()) in b''.join(output.split()), 'CLI refusal/help must name the missing supplied path'
    assert result.returncode == (0 if entry.name in ('owed_design_passes.py', 'anthropic_usage.py') else 2 if entry.name in ('close_records_rail.py', 'close_ask_rail.py', 'harness_paths.py') else 1)


def test_evidence_consumer_uses_previous_config_folder(tree):
    current = tree / SOURCE.parent / 'close-evidence.json'
    previous = tree / 'config/claude-toolkit/close-evidence.json'
    previous.parent.mkdir()
    current.rename(previous)
    records = None
    try:
        records = consumer(tree, 'close_records_rail')
    except OSError:
        pass
    assert records is not None, 'previous-folder supplied close-evidence must load'
    assert records._TRANSCRIPT_ROLES == {'omp': 'secondary_session', 'claude': 'primary_session'}, 'previous-folder supply must remain supported'


def test_evidence_consumers_publish_the_supplied_values(tree):
    document = json.loads((tree / SOURCE.parent / 'close-evidence.json').read_bytes())
    owed = consumer(tree, 'owed_design_passes')
    records = consumer(tree, 'close_records_rail')
    batch = consumer(tree, 'single_family_docs_batch')
    assert getattr(owed.SOL_RECEIPT_RE, 'pattern', None) == document['owed_receipt_pattern'], 'receipt grammar must use the pattern position'
    assert owed._OWED_LANE == document['owed_lane'], 'owed lane must use the lane position'
    assert batch.MODEL_FAMILIES == document['model_families']
    assert batch._REVIEWING_FAMILY == document['reviewing_family']
    assert records._TRANSCRIPT_ROLES == document['transcript_roles']
    roots = consumer(tree, 'close_ask_rail')
    assert (roots.SESSIONS_ROOT_PARTS, roots.OMP_SESSIONS_ROOT_PARTS) == (('.claude', 'projects'), ('.omp', 'agent', 'sessions')), 'root roles must not be exchanged'


