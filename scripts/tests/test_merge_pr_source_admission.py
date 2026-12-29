"""Run the real merge entry, before its first GitHub or ledger operation."""
from __future__ import annotations

import hashlib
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


def fixture(tmp_path, kind='source', *, watch=True):
    root = tmp_path / 'tree'
    root.mkdir()
    # Include the bootstrap independently of runner membership: dropping a line
    # must not remove its module from the execution trace as well.
    controls = {GATE_PIN, 'scripts/check-review-gate-vendor.py', 'scripts/check-ledger-vendor.py'}
    files = controls | payload() | {WRITER, LOADER, 'scripts/merge-pr.sh', EXE}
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
    expect(root, entry, 'review_runner_unverified: ' + EXE, **extra)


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
    'interleaved', 'gap',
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
            'interleaved': data.replace('tag v1', '# note\ntag v1'), 'gap': HEADER + '\n' + ''.join(rows),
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
    """An importing process may hold a sibling from its own file, never from another."""
    root = fixture(tmp_path, kind, watch=False)
    result = subprocess.run([sys.executable, '-I', '-c', PRELOAD, held], cwd=root, env=environment(root),
                            capture_output=True, text=True)
    assert not (root / 'external').exists(), result.stderr
    if held == 'same':
        assert result.returncode == 0, result.stderr
    else:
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
