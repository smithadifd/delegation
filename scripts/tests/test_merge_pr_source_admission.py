"""Run the real merge entry, before its first GitHub or ledger operation."""
from __future__ import annotations

import ast
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import re
import runpy
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = 'delegation-source.pin'
PIN = 'review-runner-vendor.pin'
LOOP = 'loop-seats-vendor.pin'
LIST = '.review-runner-manifest'
EXE = '.review-runner-executables'
RECORDS = 'lanes.manifest'
GATE_PIN = 'review-gate-vendor.pin'
WRITER = 'scripts/review_records.py'
LOADER = 'skills/_lib/review_gate_loader.py'
GATE = 'scripts/merge_pr_gate.py'
LATER = 'remediation_value_missing: --remediation= names no job'
MARK = 'open("imported", "a").write(__file__ + "\\n")\n'
ENTRY = pytest.mark.parametrize('entry', ['direct', 'check', 'shell'])
BOTH = pytest.mark.parametrize('kind', ['source', 'consumer'])
HEADER = '# runner\n\nrepo smithadifd/delegation\ntag v1.0.2-rc.1\nsha ' + 'a' * 40 + '\n'


def environment(root):
    return dict(PATH=os.pathsep.join([str(root / 'bin'), str(Path(sys.executable).parent), os.defpath]),
                HOME=str(root), TMPDIR=str(root), PYTHONDONTWRITEBYTECODE='1',
                GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid')


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, env=environment(root), check=True,
                          capture_output=True, text=True).stdout.strip()


def payload():
    return {'skills/_lib/review_gate/' + line[41:]
            for line in (ROOT / GATE_PIN).read_text().splitlines() if re.match('[0-9a-f]{40} ', line)}


def blob(data):
    return hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()


def pin(root, paths):
    (root / PIN).write_text(HEADER + ''.join(f'{blob((root / p).read_bytes())} {p}\n' for p in sorted(paths)))


# The receipt reader, the two CI files it loads, and the files it reads.
READER_FILES = ('scripts/review_receipts.py', 'scripts/ci/check-suite-inventory.py', 'scripts/ci/suite_exemptions.py',
                'guard-paths.json', 'scripts/receipt-lane-folders.txt', 'scripts/merge-pr-expected-skips.guard.json')


def fixture(tmp_path, kind='source', *, watch=True, reader=False):
    root = tmp_path / 'tree'
    root.mkdir()
    # Include the bootstrap independently of runner membership: dropping a line
    # must not remove its module from the execution trace as well.
    controls = {GATE_PIN, 'scripts/check-review-gate-vendor.py', 'scripts/check-ledger-vendor.py'}
    files = controls | payload() | {WRITER, LOADER, 'scripts/merge-pr.sh', EXE}
    if reader:
        files.update(READER_FILES)
        files.update(name for name in git(ROOT, 'ls-files', 'guard-paths.d').splitlines())
    files.update('scripts/merge_pr_' + name + '.py' for name in
                 ('gate', 'context', 'stage8', 'decisions', 'records', 'runs', 'unrelated'))
    if kind == 'source':
        files.update((SOURCE, LIST, RECORDS))
        files.update((ROOT / LIST).read_text().splitlines())
    else:
        members = controls | {WRITER, LOADER, EXE, 'scripts/review', 'scripts/ci_wait.py'}
        files.update(members)
    for name in files:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
        target.chmod(0o755 if (ROOT / name).stat().st_mode & 0o100 else 0o644)
    if kind == 'consumer':
        (root / EXE).write_text('scripts/check-ledger-vendor.py\nscripts/check-review-gate-vendor.py\nscripts/review\n')
        pin(root, members)
    if watch:
        for module in ('context', 'stage8'):
            mark(root / f'scripts/merge_pr_{module}.py')
    (root / 'bin').mkdir()
    for name in ('gh', 'ledger'):
        tool = root / 'bin' / name
        tool.write_text('#!/bin/sh\necho "$0" >> external\nexit 1\n')
        tool.chmod(0o755)
    git(root, 'init', '-q')
    git(root, 'add', '-f', '.')
    return root


def mark(path):
    future = 'from __future__ import annotations\n'
    text = path.read_text()
    assert future in text
    path.write_text(text.replace(future, future + MARK, 1))


def expect(root, entry, reason, **extra):
    args = ['https://github.com/example/repo/pull/7', 'b' * 40, '--items', 'item', '--remediation=']
    if entry == 'shell':
        command = ['bash', 'scripts/merge-pr.sh']
    else:
        command = [sys.executable, '-I', GATE]
        if entry == 'check':
            command.append('check')
    result = subprocess.run(command + args, cwd=root, env=environment(root) | extra,
                            capture_output=True, text=True)
    assert not (root / 'external').exists(), result.stderr
    assert not (root / 'imported').exists(), (root / 'imported').read_text()
    assert result.returncode == 2, result.stderr
    lines = [line for line in result.stderr.splitlines() if line.strip()]
    assert not result.stdout
    if entry == 'shell':
        assert lines[-2:] == [reason, 'merge-pr: refused: ' + reason]
        assert 'evaluator_failed' not in result.stderr
    else:
        assert lines[-1:] == [reason]
        assert not any(line.startswith('merge-pr: ') for line in lines)


@ENTRY
def test_no_declaration(tmp_path, entry):
    root = fixture(tmp_path)
    (root / SOURCE).unlink()
    expect(root, entry, 'review_runner_pin: absent')


@ENTRY
@pytest.mark.parametrize('checkout', ['clone', 'linked'])
def test_clean_source(tmp_path, entry, checkout):
    repo = fixture(tmp_path, watch=False)
    git(repo, 'commit', '-qm', 'Fixture')
    root = tmp_path / checkout
    if checkout == 'clone':
        git(repo, 'clone', '-q', '--no-local', str(repo), str(root))
        assert (root / '.git').is_dir()
    else:
        git(repo, 'worktree', 'add', '-q', '--detach', str(root))
        assert (root / '.git').is_file()
    expect(root, entry, LATER)


def link(path):
    target = path.rename(path.with_name(path.name + '.real'))
    path.symlink_to(target.name)


@pytest.mark.parametrize('damage', ['linked', 'dangling', 'crlf', 'extra', 'repo', 'case', 'space',
                                    'uppercase-sha', 'short', 'no-lf', 'bullet', 'fence', 'non-text'])
def test_declaration(tmp_path, damage):
    root = fixture(tmp_path)
    path = root / SOURCE
    data = path.read_bytes()
    if damage == 'linked':
        link(path)
    elif damage == 'dangling':
        path.unlink()
        path.symlink_to('missing')
    else:
        path.write_bytes({
            'crlf': data.replace(b'\n', b'\r\n'), 'extra': data + b'\n',
            'repo': data.replace(b'delegation', b'other'), 'case': data.replace(b'repo', b'Repo'),
            'space': data.replace(b'sha ', b'sha  '), 'uppercase-sha': data[:-41] + b'A' * 40 + b'\n',
            'short': data[:-2] + b'\n', 'no-lf': data[:-1], 'bullet': b'- ' + data,
            'fence': b'```\n' + data + b'```\n', 'non-text': data + b'\xff',
        }[damage])
    expect(root, 'direct', 'runner_source_invalid')


@ENTRY
@pytest.mark.parametrize('control,reason', [(PIN, 'runner_source_conflict'), (LOOP, 'runner_source_in_consumer')])
@pytest.mark.parametrize('form', ['file', 'dangling'])
def test_conflict(tmp_path, entry, control, reason, form):
    root = fixture(tmp_path)
    if form == 'dangling':
        (root / control).symlink_to('missing')
    elif control == PIN:
        pin(root, (root / LIST).read_text().splitlines())
    else:
        (root / LOOP).touch()
    expect(root, entry, reason)


@ENTRY
def test_installed(tmp_path, entry):
    root = fixture(tmp_path)
    (root / '.git').rename(tmp_path / 'metadata')
    expect(root, entry, 'runner_source_installed_copy')


@ENTRY
@pytest.mark.parametrize('place', ['alone', 'nested', 'git-dir'])
def test_installed_consumer(tmp_path, entry, place):
    """Modes come from the root's own index: never an enclosing or inherited repository."""
    root = fixture(tmp_path, 'consumer')
    metadata = tmp_path / 'metadata'
    (root / '.git').rename(metadata)
    extra = {}
    if place == 'nested':
        git(tmp_path, 'init', '-q')
        git(tmp_path, 'add', '-f', 'tree')
    elif place == 'git-dir':
        extra = dict(GIT_DIR=str(metadata), GIT_WORK_TREE=str(root))
    expect(root, entry, 'runner_index_unavailable', **extra)


@BOTH
@pytest.mark.parametrize('name', [GATE_PIN, 'scripts/check-ledger-vendor.py',
                                  'scripts/check-review-gate-vendor.py', WRITER, LOADER])
def test_required(tmp_path, kind, name):
    """The gate's own import and the review-gate bootstrap are members in either mode."""
    root = fixture(tmp_path, kind)
    if kind == 'source':
        lines = (root / LIST).read_text().splitlines()
        lines.remove(name)
        (root / LIST).write_text(''.join(line + '\n' for line in lines))
    else:
        rows = (root / PIN).read_text().removeprefix(HEADER).splitlines()
        pin(root, [row[41:] for row in rows if row[41:] != name])
    reason = 'runner_source_unverified' if kind == 'source' else 'review_runner_unverified'
    expect(root, 'direct', f'{reason}: {name}')


@pytest.mark.parametrize('record', [LIST, EXE, RECORDS])
@pytest.mark.parametrize('damage', ['absent', 'linked', 'empty', 'crlf', 'repeat', 'unsorted'])
def test_source_records(tmp_path, record, damage):
    root = fixture(tmp_path)
    path = root / record
    data = path.read_bytes()
    lines = data.splitlines(keepends=True)
    if damage == 'absent':
        path.unlink()
    elif damage == 'linked':
        link(path)
    else:
        path.write_bytes({'empty': b'', 'crlf': data.replace(b'\n', b'\r\n'),
                          'repeat': data + lines[-1],
                          'unsorted': b''.join(lines[:-2] + lines[-2:][::-1])}[damage])
    expect(root, 'direct', 'runner_source_unverified: ' + record)


@pytest.mark.parametrize('damage,offender', [('sha', RECORDS), ('not-member', EXE), ('self', EXE),
                                             ('no-executables', LIST), ('casefold', LIST), ('unsafe', LIST)])
def test_source_relationships(tmp_path, damage, offender):
    root = fixture(tmp_path)
    path = root / offender
    lines = path.read_text().splitlines()
    if damage == 'sha':
        lines[0] = 'sha ' + '0' * 40
    elif damage == 'no-executables':
        lines.remove(EXE)
    else:
        lines.append({'not-member': 'other', 'self': EXE, 'casefold': WRITER.upper(), 'unsafe': '../x'}[damage])
    path.write_text(''.join(name + '\n' for name in sorted(lines)) if offender != RECORDS
                    else '\n'.join(lines) + '\n')
    expect(root, 'direct', 'runner_source_unverified: ' + offender)


@ENTRY
def test_consumer(tmp_path, entry):
    expect(fixture(tmp_path, 'consumer', watch=False), entry, LATER)


@BOTH
@ENTRY
@pytest.mark.parametrize('damage', ['missing', 'changed', 'linked', 'folder', 'mode', 'executable',
                                    'untracked', 'index-mode', 'shadow', 'loader', 'checker'])
def test_member(tmp_path, kind, entry, damage):
    root = fixture(tmp_path, kind)
    relative = {'loader': LOADER, 'folder': LOADER, 'checker': 'scripts/check-ledger-vendor.py',
                'executable': 'scripts/review'}.get(damage, WRITER)
    path = root / relative
    if damage == 'missing':
        path.unlink()
    elif damage in ('changed', 'loader', 'checker'):
        mark(path)
    elif damage == 'linked':
        link(path)
    elif damage == 'folder':
        link(path.parent)
    elif damage == 'mode':
        path.chmod(0o755)
    elif damage == 'executable':
        path.chmod(0o644)
    elif damage == 'untracked':
        git(root, 'rm', '--cached', '-f', relative)
    elif damage == 'index-mode':
        git(root, 'update-index', '--chmod=+x', relative)
    elif damage == 'shadow':
        shadow = path.with_suffix('')
        shadow.mkdir()
        (shadow / '__init__.py').write_text(MARK)
    reason = 'runner_source_unverified' if kind == 'source' else 'review_runner_unverified'
    expect(root, entry, f'{reason}: {relative}')


@BOTH
@ENTRY
@pytest.mark.parametrize('relative', [WRITER, LOADER, 'scripts/check-review-gate-vendor.py',
                                      'scripts/check-ledger-vendor.py', 'scripts/merge_pr_context.py',
                                      'scripts/merge_pr_stage8.py'])
def test_bytecode(tmp_path, kind, entry, relative):
    root = fixture(tmp_path, kind, watch=False)
    poison = tmp_path / 'poison.py'
    poison.write_text(MARK + 'raise AssertionError("ran unchecked bytecode")\n')
    py_compile.compile(str(poison), cfile=importlib.util.cache_from_source(str(root / relative)),
                       doraise=True, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    expect(root, entry, LATER)


@pytest.mark.parametrize('bad', [
    'repo', 'tag', 'leading-zero', 'suffix', 'sha', 'order', 'double', 'tree', 'blank', 'comment',
    'space', 'non-text', 'crlf', 'no-lf', 'empty', 'unsorted', 'duplicate', 'casefold', 'blob',
    'no-list', 'source-list', 'linked-list', 'linked-pin', 'missing-list', 'wrong-blob', 'wrong-mode',
])
def test_pin(tmp_path, bad):
    root = fixture(tmp_path, 'consumer')
    path = root / PIN
    data = path.read_text()
    rows = data.removeprefix(HEADER).splitlines(keepends=True)
    reason = 'review_runner_pin: invalid'
    if bad == 'source-list':
        (root / LIST).symlink_to('missing')
    elif bad == 'linked-pin':
        link(path)
    elif bad in ('linked-list', 'missing-list', 'wrong-blob', 'wrong-mode'):
        reason = 'review_runner_unverified: ' + EXE
        target = root / EXE
        if bad == 'linked-list':
            link(target)
        elif bad == 'missing-list':
            target.unlink()
        elif bad == 'wrong-mode':
            target.chmod(0o755)
        else:
            target.write_bytes(b'\xff')
    elif bad == 'non-text':
        path.write_bytes(b'#\xff\n' + data.encode())
    else:
        path.write_text({
            'repo': data.replace('delegation', 'elsewhere'), 'tag': data.replace('v1', '1'),
            'leading-zero': data.replace('v1', 'v01'), 'suffix': data.replace('rc.1', 'rc..1'),
            'sha': data.replace('a' * 40, 'A' * 40), 'order': data.replace('tag v1.0.2-rc.1\n', '') + 'tag v1.0.2-rc.1\n',
            'double': 'repo smithadifd/delegation\n' + data, 'tree': HEADER + 'tree scripts\n' + ''.join(rows),
            'blank': data + '\n', 'comment': data + '# late\n', 'space': data.replace(' ' + EXE, '  ' + EXE),
            'crlf': data.replace('\n', '\r\n'), 'no-lf': data[:-1], 'empty': HEADER,
            'unsorted': HEADER + ''.join(rows[::-1]), 'duplicate': data + rows[-1],
            'casefold': HEADER + rows[0] + rows[1].upper().replace(rows[1][:40].upper(), rows[1][:40]) + ''.join(rows[1:]),
            'blob': HEADER + 'Z' + ''.join(rows)[1:], 'no-list': HEADER + ''.join(rows[1:]),
        }[bad])
    expect(root, 'direct', reason)


@pytest.mark.parametrize('name', ['/root', 'a/', 'a//b', '.', '..', 'x/../b', 'x/./a', 'a b', 'a:b',
                                  'a\\b', '__pycache__/x', 'nested/a.pyc', 'a/.Git/b', '.GitHub/x',
                                  'a/.GitAttributes', '.GitModules', 'd/.GitIgnore', PIN, LIST])
def test_bad_member_name(tmp_path, name):
    root = fixture(tmp_path, 'consumer')
    path = root / PIN
    rows = path.read_text().removeprefix(HEADER).splitlines()
    rows.append('0' * 40 + ' ' + name)
    path.write_text(HEADER + ''.join(row + '\n' for row in sorted(rows, key=lambda row: row[41:])))
    expect(root, 'direct', 'review_runner_pin: invalid')


@pytest.mark.parametrize('data', [b'', b'\xff\n', b'scripts/review', b'scripts/review\r\n', b' scripts/review\n',
                                  b'scripts/review\n\n', b'scripts/review\nscripts/review\n',
                                  b'scripts/review\nscripts/ci_wait.py\n', b'SCRIPTS/review\nscripts/review\n',
                                  b'../x\n', b'other\n', *[(p + '\n').encode() for p in (EXE, PIN, LIST)]])
def test_bad_executables(tmp_path, data):
    root = fixture(tmp_path, 'consumer')
    paths = [row[41:] for row in (root / PIN).read_text().removeprefix(HEADER).splitlines()]
    (root / EXE).write_bytes(data)
    pin(root, paths)
    expect(root, 'direct', 'review_runner_unverified: ' + EXE)


def test_reserved(tmp_path):
    release = runpy.run_path(str(ROOT / 'scripts/release-source.py'))
    git(tmp_path, 'init', '-q')
    name = 'package-changes.txt'
    (tmp_path / name).write_text('previous v0.6.0\nadd delegation-source.pin loop\n')
    git(tmp_path, 'add', name)
    tree = {name: ('100644', git(tmp_path, 'rev-parse', ':' + name)), SOURCE: ('100644', '0' * 40)}
    changes = release['_changes'](tmp_path, tree, None, 'v0.6.0')
    members = {key: set() for key in release['MEMBERS']}
    findings, _ = release['_apply'](changes, {SOURCE: 'loop'}, {}, tree, {}, members)
    assert findings == [('reserved', SOURCE)]


def test_guards():
    reader = runpy.run_path(str(ROOT / 'scripts/review_receipts.py'))
    for name in (ROOT / LIST).read_text().splitlines():
        if not name.startswith(('scripts/tests/', 'docs/')):
            assert reader['diff_tier']([name]) == ('guard', [name]), name


PRELOAD = r'''
import importlib.machinery, runpy, sys, types
from pathlib import Path
root = Path.cwd().resolve()
if sys.argv[1] == 'other':
    module = types.ModuleType('review_records')
    module.__spec__ = importlib.machinery.ModuleSpec('review_records', None, origin=str(root / 'other.py'))
    sys.modules['review_records'] = module
else:
    sys.path.insert(0, str(root / 'scripts'))
    import review_records
    sys.path.pop(0)
runpy.run_path(str(root / 'scripts/merge_pr_gate.py'))
'''


@BOTH
@pytest.mark.parametrize('held', ['same', 'other'])
def test_preloaded(tmp_path, kind, held):
    """A sibling held before the gate refuses, from another file or its own: its bytes were never admitted."""
    root = fixture(tmp_path, kind, watch=False)
    result = subprocess.run([sys.executable, '-I', '-c', PRELOAD, held], cwd=root, env=environment(root),
                            capture_output=True, text=True)
    assert not (root / 'external').exists(), result.stderr
    reason = 'runner_source_unverified' if kind == 'source' else 'review_runner_unverified'
    assert result.returncode == 2, result.stderr
    assert result.stderr.splitlines()[-1:] == [f'{reason}: {WRITER}']


LATER_LOAD = r'''
import importlib.util, py_compile, sys
from pathlib import Path
root = Path.cwd().resolve()
spec = importlib.util.spec_from_file_location('gate_under_test', root / 'scripts/merge_pr_gate.py')
gate = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = gate
spec.loader.exec_module(gate)
writer = root / 'scripts/review_records.py'
mark = 'open("imported", "a").write(__file__ + "\\n")\n'
if sys.argv[1] == 'changed':
    writer.write_text(mark + writer.read_text())
else:
    poison = root / 'poison.py'
    poison.write_text(mark)
    py_compile.compile(str(poison), cfile=importlib.util.cache_from_source(str(writer)), doraise=True,
                       invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
def later(argv, **kwargs):
    later_spec = importlib.util.spec_from_file_location('later_writer', writer)
    module = importlib.util.module_from_spec(later_spec)
    later_spec.loader.exec_module(module)
    return 0
gate.run = later
gate.main([])
'''


@BOTH
@pytest.mark.parametrize('damage', ['changed', 'bytecode'])
def test_later_load(tmp_path, kind, damage):
    """A path load inside main(), after admission, executes the admitted bytes only."""
    root = fixture(tmp_path, kind, watch=False)
    result = subprocess.run([sys.executable, '-I', '-c', LATER_LOAD, damage], cwd=root, env=environment(root),
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert not (root / 'imported').exists(), (root / 'imported').read_text()


TRACE = r'''
import runpy, sys
from pathlib import Path
root = Path.cwd()
def record(event, args):
    if event == 'exec':
        file = Path(args[0].co_filename)
        if file.is_relative_to(root):
            with open('executed', 'a') as log:
                print(file.relative_to(root), file=log)
sys.addaudithook(record)
runpy.run_path(str(root / 'scripts/merge_pr_gate.py'))
'''


def test_closure(tmp_path):
    root = fixture(tmp_path, watch=False)
    subprocess.run([sys.executable, '-I', '-c', TRACE], cwd=root, env=environment(root), check=True)
    executed = set((root / 'executed').read_text().splitlines())
    assert {GATE, WRITER, LOADER, 'scripts/check-ledger-vendor.py', 'scripts/check-review-gate-vendor.py'} <= executed
    parts = json.loads((ROOT / 'layers.json').read_text())['parts']
    needed = {GATE_PIN}
    for name in executed - payload():
        owners = [p for p in parts if name == p or name.startswith(p + '/')]
        assert owners, name
        if parts[max(owners, key=len)] == 'review-runner':
            needed.add(name)
    listed = set((root / LIST).read_text().splitlines())
    assert not needed - listed, sorted(needed - listed)


# One table for the gate's pin reader and the vendor checks' reader
# (scripts/check-core-vendor.py parse_pin, read here as a reference only):
# id, pin text, the gate accepts, the reference accepts, and the runner-only
# restriction that explains each difference. {M} is the member lines, {M1} the
# first and {M2} the rest; {MNOLF} drops the final newline.
PIN_TABLE = (
    ('plain', '{R}\n{T}\n{S}\n{M}', True, True, None),
    ('leading', '# runner\n\n{R}\n{T}\n{S}\n{M}', True, True, None),
    ('interleaved', '{R}\n# note\n{T}\n\n{S}\n{M}', True, True, None),
    ('gap', '{R}\n{T}\n{S}\n\n# members\n{M}', True, True, None),
    ('bare-hash', '#\n{R}\n#\n{T}\n{S}\n#\n\n{M}', True, True, None),
    ('blank-inside', '{R}\n{T}\n{S}\n{M1}\n{M2}', False, False, None),
    ('comment-inside', '{R}\n{T}\n{S}\n{M1}# note\n{M2}', False, False, None),
    ('blank-after', '{R}\n{T}\n{S}\n{M}\n', False, False, None),
    ('comment-after', '{R}\n{T}\n{S}\n{M}# late\n', False, False, None),
    ('space-line', '{R}\n \n{T}\n{S}\n{M}', False, False, None),
    ('indented-comment', '{R}\n # note\n{T}\n{S}\n{M}', False, False, None),
    ('order', '{T}\n{R}\n{S}\n{M}', False, False, None),
    ('double-repo', '{R}\n{R}\n{T}\n{S}\n{M}', False, False, None),
    ('double-sha', '{R}\n{T}\n{S}\n{S}\n{M}', False, False, None),
    ('no-tag', '{R}\n{S}\n{M}', False, False, None),
    ('no-sha', '{R}\n{T}\n{M}', False, False, None),
    ('no-members', '{R}\n{T}\n{S}\n', False, False, None),
    ('leading-zero', '{R}\ntag v01.0.2\n{S}\n{M}', False, False, None),
    ('crlf', '{R}\r\n{T}\r\n{S}\r\n{M}', False, False, None),
    ('no-lf', '{R}\n{T}\n{S}\n{MNOLF}', False, False, None),
    ('other-repo', 'repo smithadifd/elsewhere\n{T}\n{S}\n{M}', False, True, 'runner-only: names this repository only'),
    ('tree', '{R}\n{T}\n{S}\ntree scripts/\n{M}', False, True, 'runner-only: no tree line'),
    ('tree-after-comment', '{R}\n{T}\n{S}\n# owned\ntree scripts/\n\n{M}', False, True,
     'runner-only: no tree line'),
)


def reference_reader():
    """scripts/check-core-vendor.py, loaded only to compare readers."""
    spec = importlib.util.spec_from_file_location('core_vendor_reference', ROOT / 'scripts/check-core-vendor.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('name,template,gate,reference,restriction', PIN_TABLE, ids=[row[0] for row in PIN_TABLE])
def test_pin_header(tmp_path, name, template, gate, reference, restriction):
    """Both readers on one table; the gate never accepts a form the reference refuses."""
    assert (gate != reference) == (restriction is not None), name
    assert reference or not gate, name
    root = fixture(tmp_path, 'consumer', watch=False)
    members = (root / PIN).read_text().removeprefix(HEADER)
    first, rest = members.split('\n', 1)
    text = template.format(R='repo smithadifd/delegation', T='tag v1.0.2-rc.1', S='sha ' + 'a' * 40, M=members,
                           M1=first + '\n', M2=rest, MNOLF=members[:-1])
    (root / PIN).write_bytes(text.encode())
    check = reference_reader()
    try:
        check.parse_pin(text.encode())
        accepted = True
    except check.PinError:
        accepted = False
    assert accepted == reference, name
    expect(root, 'direct', LATER if gate else 'review_runner_pin: invalid')


@BOTH
@ENTRY
@pytest.mark.parametrize('place', ['outside', 'inside'])
def test_hard_linked(tmp_path, kind, entry, place):
    """A member with a second name refuses: its bytes could change through that name."""
    root = fixture(tmp_path, kind)
    os.link(root / WRITER, tmp_path / 'second' if place == 'outside' else root / 'scripts/second.py')
    reason = 'runner_source_unverified' if kind == 'source' else 'review_runner_unverified'
    expect(root, entry, f'{reason}: {WRITER}')


NINE = {
    'scripts/merge_pr_context.py': 'loop', 'scripts/merge_pr_records.py': 'loop', 'scripts/merge_pr_runs.py': 'loop',
    'scripts/merge_pr_decisions.py': 'loop', 'scripts/merge_pr_stage8.py': 'loop',
    'scripts/merge_pr_unrelated.py': 'loop', 'scripts/review_receipts.py': 'loop',
    'scripts/ci/check-suite-inventory.py': 'plumbing', 'scripts/ci/suite_exemptions.py': 'plumbing',
}


def allowance(path):
    """The gate's ALLOWED set, read from its source without running it."""
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and [getattr(t, 'id', None) for t in node.targets] == ['ALLOWED']:
            return set(ast.literal_eval(node.value.args[0]))
    raise AssertionError('no ALLOWED in the gate')


def test_allowance():
    """Nine files by name: seven loop, two CI plumbing, none on either runner list."""
    allowed = allowance(ROOT / GATE)
    parts = json.loads((ROOT / 'layers.json').read_text())['parts']
    owners = {}
    for name in allowed:
        keys = [key for key in parts if name == key or name.startswith(key + '/')]
        owners[name] = parts[max(keys, key=len)] if keys else 'unassigned'
    assert owners == NINE
    runner = set((ROOT / LIST).read_text().splitlines()) | set((ROOT / EXE).read_text().splitlines())
    assert not allowed & runner, sorted(allowed & runner)


# Loads the real gate, then runs one late load inside main() in place of the
# gate's run, after or before a stand-in merge call through main()'s own gh.
LATE = r'''
import importlib.util, sys
from pathlib import Path
root = Path.cwd().resolve()
spec = importlib.util.spec_from_file_location('gate_under_test', root / 'scripts/merge_pr_gate.py')
gate = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = gate
spec.loader.exec_module(gate)
verb, when, route, relative, body = sys.argv[1:6]
target = root / relative
def load():
    if route == 'import':
        sys.path.insert(0, str(target.parent))
        importlib.import_module(target.name.split('.')[0])
    elif route == 'path':
        found = importlib.util.spec_from_file_location('late_load', target)
        module = importlib.util.module_from_spec(found)
        found.loader.exec_module(module)
    elif route == 'reader':
        reader = sys.modules['merge_pr_runs'].load_reader()
        reader._required_jobs_at(str(root / 'absent.git'), 'HEAD')
        held = sys.modules.get('suite_exemptions')
        if getattr(held, '__file__', None) != str(root / 'scripts/ci/suite_exemptions.py'):
            return 3
    elif route == 'controls':
        sys.modules['review_records'].review_gate()
    return 0
def late(argv, *, gh, **kwargs):
    try:
        if when == 'after':
            gh.run(['pr', 'merge', argv[-4], '--squash', '--match-head-commit', argv[-3], '--body', body])
        return load()
    except (Exception, SystemExit) as exc:
        print('swallowed:', type(exc).__name__, exc, file=sys.stderr)
        return 0
gate.run = late
gate.main((['check'] if verb == 'check' else []) + ['https://github.com/example/repo/pull/7', 'b' * 40, '--items', 'item'])
'''
KEY = 'merge:example/repo#7:' + 'b' * 40
NONCE = 'c' * 64
BODY = f'Review-Gate-Merge: {KEY} {NONCE}'
EXTENSION = importlib.machinery.EXTENSION_SUFFIXES[0]


def late(root, verb, when, route, relative):
    return subprocess.run([sys.executable, '-I', '-c', LATE, verb, when, route, relative, BODY], cwd=root,
                          env=environment(root), capture_output=True, text=True)


def plant(root, tmp_path, relative):
    """An unlisted file under the root whose execution would leave a mark."""
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if relative.endswith('.pyc'):
        poison = tmp_path / 'poison.py'
        poison.write_text(MARK)
        py_compile.compile(str(poison), cfile=str(target), doraise=True)
    elif relative.endswith(EXTENSION):
        target.write_bytes(b'not an extension module')
    elif relative.endswith('/alias.py'):
        target.symlink_to('../merge_pr_runs.py')
    elif relative.endswith('/package'):
        target.mkdir()
    else:
        target.write_text(MARK)


def refused(result, root, reason, code=2):
    assert not (root / 'imported').exists(), (root / 'imported').read_text()
    assert 'swallowed' not in result.stderr, result.stderr
    assert result.returncode == code, result.stderr
    lines = [line for line in result.stderr.splitlines() if line.strip()]
    assert lines[-1:] == [reason], result.stderr
    assert not any(line.startswith('merge-pr: ') for line in lines)
    return lines


@BOTH
@pytest.mark.parametrize('route,relative', [
    ('import', 'scripts/ci/main_tree_proof.py'), ('path', 'scripts/ci/main_tree_proof.py'),
    ('import', 'scripts/ci/third.pyc'), ('path', 'scripts/ci/third.pyc'),
    ('import', 'scripts/ci/third' + EXTENSION), ('path', 'scripts/ci/third' + EXTENSION),
    ('path', 'scripts/ci/alias.py'), ('import', 'scripts/ci/package'),
    ('import', '.venv/lib/site-packages/venv_module.py'),
], ids=['import', 'path', 'bytecode-import', 'bytecode-path', 'extension-import', 'extension-path',
        'linked', 'namespace', 'virtualenv'])
def test_unlisted_load(tmp_path, kind, route, relative):
    """While the gate runs, a file under the root that is neither admitted nor allowed refuses by name."""
    root = fixture(tmp_path, kind, watch=False)
    plant(root, tmp_path, relative)
    reason = 'runner_source_unverified' if kind == 'source' else 'review_runner_unverified'
    refused(late(root, 'merge', 'before', route, relative), root, f'{reason}: {relative}')
    assert not (root / 'external').exists()


@BOTH
@pytest.mark.parametrize('verb,when,code', [('merge', 'before', 2), ('merge', 'after', 4),
                                            ('check', 'before', 2), ('check', 'after', 2)])
def test_late_refusal_exit(tmp_path, kind, verb, when, code):
    """A refusal while the gate runs: 2 before the merge call, 4 after it with the attempt; check always 2."""
    root = fixture(tmp_path, kind, watch=False)
    relative = 'scripts/ci/main_tree_proof.py'
    plant(root, tmp_path, relative)
    reason = 'runner_source_unverified' if kind == 'source' else 'review_runner_unverified'
    lines = refused(late(root, verb, when, 'path', relative), root, f'{reason}: {relative}', code)
    assert (root / 'external').exists() == (when == 'after')
    attempt = hashlib.sha256(KEY.encode() + b'\0' + NONCE.encode()).hexdigest()
    unconfirmed = f'merge_unconfirmed: a load was refused after the merge call attempt={attempt}'
    assert (lines[-2:-1] == [unconfirmed]) == (code == 4), lines
    assert NONCE not in '\n'.join(lines)


@BOTH
@pytest.mark.parametrize('tenth', [False, True])
def test_reader_boundary(tmp_path, kind, tenth):
    """Both CI files load; a tenth file under scripts/ci refuses by name through the reader's own catches."""
    root = fixture(tmp_path, kind, watch=False, reader=True)
    reason = 'runner_source_unverified' if kind == 'source' else 'review_runner_unverified'
    if tenth:
        plant(root, tmp_path, 'scripts/ci/yaml.py')
        lines = refused(late(root, 'check', 'before', 'reader', 'scripts/ci/yaml.py'), root,
                        f'{reason}: scripts/ci/yaml.py')
        assert not any('YAML' in line or 'unchecked_head' in line for line in lines), lines
    else:
        result = late(root, 'check', 'before', 'reader', 'scripts/ci/suite_exemptions.py')
        assert result.returncode == 0, result.stderr
        assert 'swallowed' not in result.stderr, result.stderr


@BOTH
@pytest.mark.parametrize('control', [GATE_PIN, 'scripts/check-ledger-vendor.py', 'scripts/check-review-gate-vendor.py'])
def test_control_after_admission(tmp_path, kind, control):
    """Replacing a control on disk after admission changes neither the pin used nor the code executed."""
    root = fixture(tmp_path, kind, watch=False)
    script = LATE.replace("spec.loader.exec_module(gate)\n",
                          "spec.loader.exec_module(gate)\n" + REPLACE.format(control=control), 1)
    result = subprocess.run([sys.executable, '-I', '-c', script, 'check', 'before', 'controls', control, BODY],
                            cwd=root, env=environment(root), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'swallowed' not in result.stderr, result.stderr
    assert not (root / 'imported').exists(), (root / 'imported').read_text()
    assert (root / control).read_bytes() != (ROOT / control).read_bytes()


# Run after the gate's own admission: the pin's repo line no longer names
# review-gate, and each checker would leave a mark if executed from disk.
REPLACE = r'''
control = root / {control!r}
if control.suffix == '.pin':
    control.write_bytes(control.read_bytes().replace(b'smithadifd/review-gate', b'smithadifd/elsewhere'))
else:
    text = control.read_text()
    future = 'from __future__ import annotations\n'
    control.write_text(text.replace(future, future + 'open("imported", "a").write(__file__ + "\\n")\n', 1))
'''
