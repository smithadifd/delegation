"""scripts/release-source.py against temporary repositories.

`hub` stands in for the published repository: a tagged release whose package
has lanes and loop-seats members, one file that no list but the ownership list
names, one file for each of the core, review-gate and job-host pins, with the
last two pins themselves, the parts map, and three files that a part names but
no member list does. Releases are checked in a fresh clone of it, made over
file:// so that it holds only what a branch or tag still reaches.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap

import pytest

ROOT = Path(__file__).resolve().parents[2]
PIN, PKG, OWN = 'delegation-source.pin', 'lanes.manifest', '.lanes-owned-manifest'
TOOLKIT = 'd' * 40
CORE, GATE, HOST, SUPPORT = 'core/x.txt', 'skills/_lib/review_gate/gate.py', 'launchd-kit/lib.sh', 'support/tool.py'
CORE_PIN, GATE_PIN, HOST_PIN = 'core-vendor.pin', 'review-gate-vendor.pin', 'job-host-vendor.pin'
# Each pin, a file it names, and that file's name inside the pin.
PINNED = [(CORE_PIN, CORE, CORE), (GATE_PIN, GATE, 'gate.py'), (HOST_PIN, HOST, HOST)]
FILES = {
    'lanes/a.sh': 0o755, 'lanes/b.txt': 0o644, 'seats/c.py': 0o644, 'seats/run.sh': 0o755,
    CORE: 0o644, GATE: 0o644, HOST: 0o644, SUPPORT: 0o644, GATE_PIN: 0o644, HOST_PIN: 0o644,
    'layers.json': 0o644, 'seats/late.py': 0o644, 'review/run.sh': 0o755, 'review/lib.py': 0o644,
}
# The last key names no file here, as some of the real map's keys do not.
PARTS = {
    'lanes': 'lanes', 'seats': 'seats', 'review': 'review-runner', 'support': 'jobs', 'launchd-kit': 'jobs',
    'core': 'mirror', 'skills': 'mirror', 'job-host': 'jobs', 'scripts': 'plumbing', 'scripts/absent.py': 'loop',
}
CHANGES = 'package-changes.txt'
RUNNER = ('.review-runner-manifest', '.review-runner-executables')
LISTS = {
    '.lanes-manifest': ['.lanes-executables', 'lanes/a.sh', 'lanes/b.txt'],
    '.lanes-executables': ['lanes/a.sh'],
    '.loop-seats-manifest': ['.loop-seats-executables', 'seats/c.py', 'seats/run.sh'],
    '.loop-seats-executables': ['seats/run.sh'],
}
SCRIPTS = ['scripts/check-lanes-core.py', 'scripts/release-source.py']
OK = 'release source: ok, '


def env():
    kept = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    who = {f'GIT_{role}_{key}': value for role in ('AUTHOR', 'COMMITTER')
           for key, value in (('NAME', 'fixture'), ('EMAIL', 'fixture@example.invalid'))}
    return kept | who | {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}


def vendor_pin(name, *paths):
    return f'repo smithadifd/{name}\ntag v0.0.1\nsha {"c" * 40}\n' + ''.join(f'{"b" * 40} {p}\n' for p in paths)


def git(repo, *args):
    return subprocess.run(['git', *args], cwd=repo, env=env(), check=True, capture_output=True,
                          text=True).stdout.strip()


def run(repo, *args):
    done = subprocess.run([sys.executable, *args], cwd=repo, env=env(), capture_output=True, text=True)
    return done.returncode, done.stdout, done.stderr


def release_source(repo, command, *args, previous='v0.1.0'):
    return run(repo, 'scripts/release-source.py', command, '--previous', previous, *args)


def findings(result):
    code, out, err = result
    assert (code, err) == (1, ''), result
    return out.splitlines()


def refusal(result):
    code, out, err = result
    assert (code, out) == (2, ''), result
    return err.partition(':')[0]


def verified(result):
    code, out, err = result
    assert (code, err) == (0, ''), result
    assert out.startswith(OK)


def write(repo, path, text, mode=None):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    if mode is not None:
        target.chmod(mode)


def commit(repo, message):
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', message)
    return git(repo, 'rev-parse', 'HEAD')


def blob(repo, path, at='HEAD'):
    return git(repo, 'rev-parse', f'{at}:{path}')


def records(repo, sha, paths):
    return f'sha {sha}\n' + ''.join(f'{blob(repo, p)} {p}\n' for p in sorted(paths))


def record_by_hand(repo, sha, paths=FILES):
    write(repo, PKG, records(repo, sha, paths))
    write(repo, PIN, f'repo smithadifd/delegation\nsha {sha}\n')
    own(repo, PIN)


def swap(repo, path, old, new):
    text = (repo / path).read_text()
    assert old in text
    write(repo, path, text.replace(old, new))


def own(repo, *paths):
    lines = set((repo / OWN).read_text().splitlines())
    write(repo, OWN, ''.join(p + '\n' for p in sorted(lines | set(paths))))


def refresh_and_commit(repo):
    verified(release_source(repo, 'refresh'))
    own(repo, PIN)
    return commit(repo, 'records')


def declare(repo, *lines, previous='v0.1.0'):
    """Write the declaration, with its own line when the previous release has no such file."""
    known = CHANGES in git(repo, 'ls-tree', '--name-only', 'v0.1.0' if previous == 'v0.0.9' else previous).split('\n')
    lines = sorted([*lines, *([] if known else [f'shell {CHANGES}'])])
    write(repo, CHANGES, ''.join(f'{line}\n' for line in [f'previous {previous}', *lines]))


def parts(repo, **more):
    write(repo, 'layers.json', json.dumps({'parts': PARTS | more}))


def listed(repo, name):
    lines = (repo / name).read_text().splitlines()
    return [line[41:] for line in lines[1:]] if name == PKG else lines


def edit(repo, *paths):
    for path in paths or ('lanes/b.txt', 'seats/c.py'):
        write(repo, path, f'edited {path}\n')
    return commit(repo, 'edit')


def clone(hub, name='clone', *options):
    target = hub.parent / name
    git(hub.parent, 'clone', '-q', *options, hub.as_uri(), str(target))
    return target


@pytest.fixture
def hub(tmp_path):
    repo = tmp_path / 'hub'
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'main')
    # Automatic maintenance can pack the loose blob that one test removes.
    git(repo, 'config', 'maintenance.auto', 'false')
    write(repo, 'README.md', 'shell\n')
    commit(repo, 'root')
    for path in SCRIPTS:
        write(repo, path, (ROOT / path).read_text())
    for path, mode in FILES.items():
        write(repo, path, f'first {path}\n', mode)
    write(repo, GATE_PIN, '# note\n\n' + vendor_pin('review-gate', 'gate.py', 'store.py'))
    write(repo, HOST_PIN, vendor_pin('job-host', 'job-host/host.sh', HOST))
    parts(repo)
    for path, lines in LISTS.items():
        write(repo, path, ''.join(line + '\n' for line in lines))
    commit(repo, 'package')
    write(repo, CORE_PIN, vendor_pin('harness-core', CORE).replace('b' * 40, blob(repo, CORE)))
    write(repo, OWN, '')
    record_by_hand(repo, TOOLKIT)
    own(repo, *(FILES.keys() - {CORE}), *LISTS, *SCRIPTS, OWN, PKG, CORE_PIN, 'README.md')
    commit(repo, 'extraction')
    git(repo, 'tag', 'v0.1.0')
    assert run(repo, 'scripts/check-lanes-core.py') == (0, 'lanes ownership: ok\n', '')
    return repo


@pytest.fixture
def released(hub):
    """An edited package (S) and its records (R), both on main; not yet tagged."""
    edit(hub)
    refresh_and_commit(hub)
    return hub


def test_refresh_reads_only_committed_objects(hub):
    head = edit(hub)
    verified(release_source(hub, 'refresh'))
    first = [(hub / name).read_bytes() for name in (PKG, PIN)]
    assert first == [records(hub, head, FILES).encode(), f'repo smithadifd/delegation\nsha {head}\n'.encode()]
    write(hub, 'lanes/a.sh', 'staged\n')
    git(hub, 'add', 'lanes/a.sh')
    write(hub, 'lanes/b.txt', 'unstaged\n')
    verified(release_source(hub, 'refresh'))
    assert [(hub / name).read_bytes() for name in (PKG, PIN)] == first


@pytest.mark.parametrize('kind', ['link', 'dangling', 'link-to-folder', 'folder'])
@pytest.mark.parametrize('name', [PIN, PKG, OWN, '.lanes-manifest'], ids=['pin', 'manifest', 'owned', 'member-list'])
def test_refresh_refuses_a_destination_that_is_no_regular_file(released, name, kind):
    # Every destination is at the top of the repository, so none has a folder that could be a link.
    outside = released.parent / 'outside'
    outside.mkdir()
    write(outside, 'kept.txt', 'kept\n')
    (released / name).unlink()
    if kind == 'folder':
        (released / name).mkdir()
    else:
        target = {'link': 'kept.txt', 'dangling': 'absent.txt', 'link-to-folder': '.'}[kind]
        (released / name).symlink_to(outside / target)
    if name == PIN:
        commit(released, 'the branch controls the source file')
    else:
        # A committed link in place of any of these is refused as control_missing, so it is only in the working tree.
        commit_empty(released)
    others = {PIN, PKG, OWN, *LISTS} - {name}
    before = {other: (released / other).read_bytes() for other in others}
    code, out, err = release_source(released, 'refresh')
    assert (code, out, err) == (2, '', f'destination_not_regular: {name}\n')
    assert {other: (released / other).read_bytes() for other in others} == before
    assert {p.name: p.read_text() for p in outside.iterdir()} == {'kept.txt': 'kept\n'}


def test_a_write_does_not_follow_a_link_that_appears_after_the_check(released):
    write(released.parent, 'kept.txt', 'kept\n')
    (released / PIN).unlink()
    (released / PIN).symlink_to(released.parent / 'kept.txt')
    call = f"import pathlib, runpy; runpy.run_path({SCRIPTS[1]!r})['_write'](pathlib.Path({PIN!r}), b'new')"
    code, _, err = run(released, '-B', '-c', call)
    assert (released.parent / 'kept.txt').read_text() == 'kept\n'
    assert code == 1 and err.splitlines()[-1].startswith('OSError: ')


def test_an_edit_needs_a_refresh_to_pass_the_ownership_check(hub):
    edit(hub)
    assert findings(run(hub, 'scripts/check-lanes-core.py')) == ['package lanes/b.txt', 'package seats/c.py']
    refresh_and_commit(hub)
    assert [line[41:] for line in (hub / PKG).read_text().splitlines()[1:]] == sorted(FILES)
    assert run(hub, 'scripts/check-lanes-core.py') == (0, 'lanes ownership: ok\n', '')


@pytest.mark.parametrize('squash', [True, False])
def test_the_source_must_survive_the_merge(hub, squash):
    work = clone(hub, 'work')
    git(work, 'switch', '-q', '-c', 'edit')
    edit(work)
    refresh_and_commit(work)
    git(hub, 'fetch', '-q', str(work), 'edit')
    if squash:
        git(hub, 'merge', '-q', '--squash', 'FETCH_HEAD')
        commit(hub, 'squashed')
        assert refusal(release_source(clone(hub, 'dropped'), 'check')) == 'source_absent'
        refresh_and_commit(hub)
    else:
        git(hub, 'merge', '-q', '--no-ff', '--no-edit', 'FETCH_HEAD')
    verified(release_source(clone(hub), 'check'))


def test_a_source_outside_the_release_history_is_refused(released):
    git(released, 'switch', '-q', '-c', 'side', 'HEAD^')
    side = commit_empty(released)
    git(released, 'switch', '-q', 'main')
    record_by_hand(released, side)
    head = commit(released, 'side source')
    assert findings(release_source(clone(released), 'check')) == [
        f'not-ancestor source {side} of commit {head}',
        f'not-ancestor source {side} of origin/main {head}',
    ]


def commit_empty(repo):
    git(repo, 'commit', '-q', '--allow-empty', '-m', 'empty')
    return git(repo, 'rev-parse', 'HEAD')


def test_a_release_commit_missing_from_origin_main_is_refused(released):
    copy = clone(released)
    main = git(copy, 'rev-parse', 'origin/main')
    ahead = commit_empty(released)
    git(copy, 'fetch', '-q', released.as_uri(), 'main')
    assert findings(release_source(copy, 'check', ahead)) == [f'not-ancestor commit {ahead} of origin/main {main}']
    git(copy, 'fetch', '-q', 'origin')
    verified(release_source(copy, 'check', ahead))
    git(copy, 'update-ref', '-d', 'refs/remotes/origin/main')
    assert refusal(release_source(copy, 'check')) == 'ref_missing'


def test_a_previous_tag_outside_the_release_history_is_refused(released):
    git(released, 'switch', '-q', '-c', 'side', 'v0.1.0')
    side = commit_empty(released)
    git(released, 'tag', 'v0.2.0')
    git(released, 'switch', '-q', 'main')
    head = git(released, 'rev-parse', 'HEAD')
    copy = clone(released)
    assert findings(release_source(copy, 'check', previous='v0.2.0')) == [
        f'not-ancestor v0.2.0 {side} of commit {head}']
    before = (copy / PKG).read_bytes()
    assert findings(release_source(copy, 'refresh', previous='v0.2.0')) == [
        f'not-ancestor v0.2.0 {side} of HEAD {head}']
    assert (copy / PKG).read_bytes() == before


def test_a_wrong_record_is_refused(released):
    swap(released, PKG, blob(released, 'lanes/b.txt'), blob(released, 'lanes/a.sh'))
    commit(released, 'wrong blob')
    assert findings(release_source(clone(released), 'check')) == ['record lanes/b.txt', f'records {PKG}']


def test_a_wrong_source_on_main_is_refused(released):
    source = git(released, 'rev-parse', 'HEAD^')
    for path in (PKG, PIN):
        swap(released, path, source, git(released, 'rev-parse', 'v0.1.0'))
    commit(released, 'wrong source')
    assert findings(release_source(clone(released), 'check')) == [
        'changed-after-source lanes/b.txt', 'changed-after-source seats/c.py',
        'record lanes/b.txt', 'record seats/c.py', f'records {PKG}']


def test_records_rebuilt_from_an_older_source_do_not_hide_newer_bytes(released):
    write(released, 'lanes/b.txt', 'after the source\n')
    commit(released, 'late edit')
    assert findings(release_source(clone(released), 'check')) == ['changed-after-source lanes/b.txt']


def test_a_mode_change_is_refused(released):
    (released / 'lanes/b.txt').chmod(0o755)
    commit(released, 'late mode')
    assert findings(release_source(clone(released), 'check')) == [
        'mode lanes/b.txt', 'mode-after-source lanes/b.txt']
    assert findings(release_source(released, 'refresh')) == ['mode lanes/b.txt']


def test_a_source_without_a_package_file_is_refused(released):
    # S is the commit before the package existed; its records cover nothing.
    first = git(released, 'rev-list', '--max-parents=0', 'HEAD')
    record_by_hand(released, first)
    commit(released, 'empty source')
    assert findings(release_source(clone(released), 'check')) == [
        f'records {PKG}', *(f'source-lacks {p}' for p in sorted(FILES))]


def test_a_missing_source_file_is_refused(released):
    (released / PIN).unlink()
    commit(released, 're-export without the source file')
    assert refusal(release_source(clone(released), 'check')) == 'control_missing'


def test_a_reexport_that_keeps_the_old_source_file_is_refused(released):
    write(released, PKG, records(released, TOOLKIT, FILES))
    commit(released, 're-export')
    assert refusal(release_source(clone(released), 'check')) == 'source_disagrees'


def test_a_foreign_repository_is_refused(released):
    swap(released, PIN, 'smithadifd/delegation', 'smithadifd/harness-core')
    commit(released, 'foreign')
    assert refusal(release_source(clone(released), 'check')) == 'source_pin_foreign'


@pytest.mark.parametrize('old, new', [
    ('repo ', 'Repo '), ('repo ', 'repo  '), ('sha ', '- sha '), ('sha ', '\nsha '), ('\nsha ', '\r\nsha '),
    ('sha ', '# note\nsha '), ('sha ', 'sha A'), ('sha ', 'tag v0.1.0\nsha '),
])
def test_a_near_miss_of_the_source_grammar_is_refused(released, old, new):
    text = (released / PIN).read_bytes()
    (released / PIN).write_bytes(text.replace(old.encode(), new.encode(), 1))
    commit(released, 'near miss')
    expected = 'source_pin_foreign' if new in ('repo  ', '\r\nsha ') else 'source_pin_malformed'
    assert refusal(release_source(clone(released), 'check')) == expected


@pytest.mark.parametrize('ending', ['', '\n\n', '\nsha ' + '0' * 40 + '\n'])
def test_the_source_file_is_exactly_two_ended_lines(released, ending):
    write(released, PIN, (released / PIN).read_text().rstrip('\n') + ending)
    commit(released, 'ending')
    assert refusal(release_source(clone(released), 'check')) == 'source_pin_malformed'


def _relist(repo, old, new):
    for path in ('.lanes-manifest', PKG, OWN):
        lines = [line for line in (repo / path).read_text().splitlines() if line.split(' ')[-1] != old]
        head = lines[:1] if path == PKG else []
        body = lines[len(head):]
        if new:
            body.append((f'{"0" * 40} ' if path == PKG else '') + new)
        write(repo, path, ''.join(f'{x}\n' for x in head + sorted(body, key=lambda x: x.split(' ')[-1])))


def _add(repo):
    write(repo, 'lanes/new.txt', 'new\n')
    _relist(repo, None, 'lanes/new.txt')
    return FILES.keys() | {'lanes/new.txt'}


def _remove(repo):
    (repo / 'lanes/b.txt').unlink()
    _relist(repo, 'lanes/b.txt', None)
    return FILES.keys() - {'lanes/b.txt'}


def _rename(repo):
    (repo / 'lanes/b.txt').rename(repo / 'lanes/new.txt')
    _relist(repo, 'lanes/b.txt', 'lanes/new.txt')
    return FILES.keys() - {'lanes/b.txt'} | {'lanes/new.txt'}


def _change(path):
    def change(repo):
        write(repo, path, 'changed\n')
        return FILES
    return change


def _change_core_and_own_it(repo):
    own(repo, CORE)
    return _change(CORE)(repo)


def _change_and_disown(repo):
    swap(repo, OWN, SUPPORT + '\n', '')
    return _change(SUPPORT)(repo)


def _claim(repo):
    # The candidate lists a file as its own member, takes it off the ownership list and edits it.
    write(repo, '.lanes-manifest', ''.join(f'{p}\n' for p in sorted([*LISTS['.lanes-manifest'], SUPPORT])))
    return _change_and_disown(repo)


def _executable_list(repo):
    write(repo, '.loop-seats-executables', 'seats/c.py\nseats/run.sh\n')
    return FILES


@pytest.mark.parametrize('change, expected', [
    (_add, ['added lanes/new.txt', 'control .lanes-manifest', f'control {OWN}']),
    (_remove, ['control .lanes-manifest', f'control {OWN}', 'removed lanes/b.txt']),
    (_rename, ['added lanes/new.txt', 'control .lanes-manifest', f'control {OWN}', 'removed lanes/b.txt']),
    (_change(CORE), [f'pinned {CORE}']),
    (_change_core_and_own_it, [f'added {CORE}', f'control {OWN}', f'pinned {CORE}']),
    (_change(GATE), [f'pinned {GATE}']),
    (_change(HOST), [f'pinned {HOST}']),
    (_change_and_disown, [f'control {OWN}', f'not-owned {SUPPORT}', f'removed {SUPPORT}']),
    (_claim, [f'added {SUPPORT}', 'control .lanes-manifest', f'control {OWN}', f'not-owned {SUPPORT}',
              f'removed {SUPPORT}']),
    (_executable_list, ['added seats/c.py', 'control .loop-seats-executables']),
], ids=['add', 'remove', 'rename', 'core', 'core-owned', 'gate', 'host', 'disowned', 'claimed-member', 'executables'])
def test_a_change_outside_the_released_package_is_refused_by_name(hub, change, expected):
    paths = change(hub)
    head = commit(hub, 'outside')
    assert findings(release_source(hub, 'refresh')) == expected
    assert git(hub, 'status', '--porcelain') == ''
    # Records written by hand agree with the bytes, so only the scope refuses.
    record_by_hand(hub, head, paths)
    commit(hub, 'records by hand')
    result = findings(release_source(clone(hub), 'check'))
    assert [line for line in result if not line.startswith(('source-lacks', 'records'))] == expected


@pytest.mark.parametrize('with_file', [False, True], ids=['pin', 'pin-and-file'])
@pytest.mark.parametrize('pin, path, name', PINNED, ids=['core', 'gate', 'host'])
def test_a_changed_pin_is_refused_and_frees_no_file(hub, pin, path, name, with_file):
    # The candidate takes the file's name out of the pin, so only TAG's pin still names it.
    swap(hub, pin, f' {name}\n', f' {name}.moved\n')
    if with_file:
        write(hub, path, 'changed\n')
    head = commit(hub, 'pin')
    expected = [f'control {pin}'] + ([f'pinned {path}'] if with_file else [])
    assert findings(release_source(hub, 'refresh')) == expected
    record_by_hand(hub, head)
    commit(hub, 'records by hand')
    assert findings(release_source(clone(hub), 'check')) == expected


def test_a_pinned_file_is_refused_even_when_it_is_a_member(hub):
    write(hub, HOST_PIN, vendor_pin('job-host', 'lanes/b.txt'))
    commit(hub, 'pin a member')
    git(hub, 'tag', 'v0.2.0')
    edit(hub, 'lanes/b.txt')
    assert findings(release_source(hub, 'refresh', previous='v0.2.0')) == ['pinned lanes/b.txt']


@pytest.mark.parametrize('kind', ['added', 'changed', 'removed'])
def test_a_pinned_file_outside_the_package_is_refused(hub, kind):
    path = 'job-host/host.sh'
    assert path not in FILES and path in (hub / HOST_PIN).read_text()
    # The ownership list names it throughout, so only the pin refuses.
    own(hub, path)
    if kind != 'added':
        write(hub, path, 'first\n')
    commit(hub, 'before')
    git(hub, 'tag', 'v0.2.0')
    if kind == 'removed':
        (hub / path).unlink()
        swap(hub, OWN, path + '\n', '')
    else:
        write(hub, path, 'second\n')
    head = commit(hub, kind)
    assert findings(release_source(hub, 'refresh', previous='v0.2.0')) == [f'pinned {path}']
    assert git(hub, 'status', '--porcelain') == ''
    record_by_hand(hub, head)
    commit(hub, 'records by hand')
    assert findings(release_source(clone(hub), 'check', previous='v0.2.0')) == [f'pinned {path}']


def test_an_owned_file_that_is_no_member_passes(hub):
    edit(hub, SUPPORT)
    refresh_and_commit(hub)
    copy = clone(hub)
    assert git(copy, 'diff', '--name-only', 'v0.1.0', 'HEAD^') == SUPPORT
    verified(release_source(copy, 'check'))
    assert run(copy, SCRIPTS[0]) == (0, 'lanes ownership: ok\n', '')


@pytest.mark.parametrize('pin, repo', [(GATE_PIN, 'review-gate'), (HOST_PIN, 'job-host')], ids=['gate', 'host'])
@pytest.mark.parametrize('old, new, expected', [
    ('repo smithadifd/', 'repo someone/', 'pin_malformed'),
    ('repo ', 'Repo ', 'pin_malformed'),
    ('repo ', ' repo ', 'pin_malformed'),
    ('tag v0.0.1\n', '', 'pin_malformed'),
    ('tag v0.0.1\n', 'tag main\n', 'pin_malformed'),
    ('sha c', 'sha C', 'pin_malformed'),
    ('b' * 40 + ' a.sh', 'b' * 39 + ' a.sh', 'pin_malformed'),
    (' a.sh', '  a.sh', 'pin_malformed'),
    (' b.sh\n', ' b.sh\n\n', 'pin_malformed'),
    (' a.sh\n', ' a.sh\n# note\n', 'pin_malformed'),
    (' b.sh\n', ' b.sh', None),
    (' a.sh', ' ./a.sh', None),
    (' a.sh', ' c.sh', None),
])
def test_a_near_miss_of_the_pin_grammar_at_the_previous_tag_is_refused(hub, pin, repo, old, new, expected):
    text = vendor_pin(repo, 'a.sh', 'b.sh')
    assert old in text
    write(hub, pin, text.replace(old, new, 1))
    commit(hub, 'near miss')
    git(hub, 'tag', 'v0.2.0')
    edit(hub)
    # Without a reason of its own, the shared parser names the pin instead.
    assert refusal(release_source(hub, 'refresh', previous='v0.2.0')) == (expected or pin)


@pytest.mark.parametrize('listed', [True, False])
def test_a_record_list_that_differs_alone_is_refused_by_name(released, listed):
    source = git(released, 'rev-parse', 'HEAD^')
    paths = FILES.keys() | {'README.md'} if listed else FILES.keys() - {'lanes/b.txt'}
    record_by_hand(released, source, paths)
    commit(released, 'records list')
    named = ['added README.md'] if listed else ['record lanes/b.txt']
    expected = named + [f'records {PKG}'] + ([] if listed else ['removed lanes/b.txt'])
    assert findings(release_source(clone(released), 'check')) == expected


def test_a_package_file_missing_from_the_tree_is_refused_by_name(released):
    # Every list and record still names it; only the file is gone.
    (released / 'lanes/b.txt').unlink()
    commit(released, 'deleted')
    assert findings(release_source(clone(released), 'check')) == ['removed lanes/b.txt']
    assert findings(release_source(released, 'refresh')) == ['removed lanes/b.txt']


def test_a_file_that_the_candidate_does_not_own_is_refused_by_name(released):
    verified(release_source(clone(released, 'before'), 'check'))
    write(released, 'gate/new.py', 'added, on no list\n')
    write(released, 'README.md', 'changed, and dropped from the list\n')
    swap(released, OWN, 'README.md\n', '')
    (released / 'link').symlink_to('README.md')
    own(released, 'link')
    commit(released, 'outside every list')
    assert findings(release_source(clone(released), 'check')) == [
        'added gate/new.py', 'added link', f'control {OWN}', 'removed README.md',
        'unowned README.md', 'unowned gate/new.py', 'unowned link']


def test_owned_shell_changes_between_releases_pass(released):
    # One file added, one changed, one changed in mode, and the list itself.
    write(released, '.github/workflows/new.yml', 'name: new\n')
    write(released, CHANGES, 'previous v0.1.0\n')
    write(released, 'README.md', 'changed\n')
    (released / SCRIPTS[1]).chmod(0o755)
    own(released, '.github/workflows/new.yml', CHANGES)
    commit(released, 'shell')
    # Named only by the ownership list, a new file could be a package file that claude-toolkit never gets.
    assert findings(release_source(clone(released, 'undeclared'), 'check')) == [
        'added .github/workflows/new.yml', f'added {CHANGES}', f'control {OWN}']
    declare(released, 'shell .github/workflows/new.yml')
    commit(released, 'declared')
    copy = clone(released)
    assert run(copy, SCRIPTS[0]) == (0, 'lanes ownership: ok\n', '')
    verified(release_source(copy, 'check'))


def test_a_candidate_without_its_ownership_list_is_refused(released):
    (released / OWN).unlink()
    commit(released, 'no ownership list')
    assert refusal(release_source(clone(released), 'check')) == 'control_missing'


def test_a_shallow_clone_is_refused(released):
    # Deep enough to hold the tag, S and R: only the cut history is wrong.
    copy = clone(released, 'shallow', '--depth', '3')
    assert git(copy, 'rev-parse', 'v0.1.0') == git(released, 'rev-parse', 'v0.1.0')
    for command in ('check', 'refresh'):
        assert refusal(release_source(copy, command)) == 'shallow_clone'


def test_an_unavailable_package_blob_is_refused(released):
    git(released, 'update-ref', 'refs/remotes/origin/main', 'main')
    verified(release_source(released, 'check'))
    oid = blob(released, 'lanes/b.txt')
    (released / '.git/objects' / oid[:2] / oid[2:]).unlink()
    assert refusal(release_source(released, 'check')) == 'unavailable blob'
    git(released, 'commit', '-q', '--allow-empty', '-m', 'next')
    assert refusal(release_source(released, 'refresh')) == 'unavailable blob'


@pytest.mark.parametrize('name', ['main', 'v1', '0.1.0', 'v0.1.0^{}', 'refs/tags/v0.1.0'])
def test_the_previous_release_is_a_tag_name(released, name):
    assert refusal(release_source(clone(released), 'check', previous=name)) == 'tag_invalid'


def test_a_branch_named_like_the_previous_tag_is_not_the_tag(released):
    copy = clone(released)
    git(copy, 'branch', 'v0.0.9', 'v0.1.0')
    assert refusal(release_source(copy, 'check', previous='v0.0.9')) == 'ref_missing'


def test_a_release_is_not_compared_with_itself(released):
    git(released, 'tag', 'v0.2.0')
    assert refusal(release_source(clone(released), 'check', previous='v0.2.0')) == 'previous_is_commit'


@pytest.mark.parametrize('name', ['HEAD', 'main', 'abbreviated'])
def test_the_release_commit_is_a_full_id(released, name):
    copy = clone(released)
    if name == 'abbreviated':
        name = git(copy, 'rev-parse', '--short', 'HEAD')
    assert refusal(release_source(copy, 'check', name)) == 'commit_invalid'


@pytest.mark.parametrize('path', [CORE_PIN, GATE_PIN, HOST_PIN, '.lanes-manifest', '.lanes-executables'])
def test_a_previous_tag_without_its_lists_is_refused(released, path):
    held = (released / path).read_bytes()
    (released / path).unlink()
    commit(released, 'list removed')
    git(released, 'tag', 'v0.2.0')
    (released / path).write_bytes(held)
    commit(released, 'list restored')
    assert refusal(release_source(clone(released), 'check', previous='v0.2.0')) == 'control_missing'


def test_a_lanes_only_release_has_no_loop_seats_lists(hub):
    for path in ('.loop-seats-manifest', '.loop-seats-executables'):
        (hub / path).unlink()
    commit(hub, 'lanes only')
    git(hub, 'tag', 'v0.2.0')
    edit(hub, 'lanes/b.txt')
    verified(release_source(hub, 'refresh', previous='v0.2.0'))
    own(hub, PIN)
    commit(hub, 'records')
    verified(release_source(clone(hub), 'check', previous='v0.2.0'))
    swap(hub, OWN, 'seats/c.py\n', '')
    edit(hub, 'seats/c.py')
    assert findings(release_source(hub, 'refresh', previous='v0.2.0')) == [
        f'control {OWN}', 'not-owned seats/c.py', 'removed seats/c.py']


PART_FILES = {'lanes': ('lanes/b.txt', '.lanes-manifest', '.lanes-executables'),
              'seats': ('seats/c.py', '.loop-seats-manifest', '.loop-seats-executables')}
VERBS = ['add', 'remove', 'rename', 'mode']


def make(repo, verb, part):
    """Make one change; return its line, the findings without that line, and each list's new and lost paths."""
    path, members, executables = PART_FILES[part]
    new = f'{part}/new.sh'
    if verb == 'add':
        write(repo, new, 'new\n', 0o755)
        return (f'add {new} {part}', [f'added {new}'],
                {name: ({new}, set()) for name in (members, executables, PKG, OWN)})
    if verb == 'remove':
        (repo / path).unlink()
        return f'remove {path}', [f'removed {path}'], {name: (set(), {path}) for name in (members, PKG, OWN)}
    if verb == 'rename':
        (repo / path).rename(repo / new)
        return (f'rename {path} {new}', [f'added {new}', f'removed {path}'],
                {name: ({new}, {path}) for name in (members, PKG, OWN)})
    (repo / path).chmod(0o755)
    return f'mode {path} 100644 100755', [f'mode {path}'], {executables: ({path}, set())}


def stage_as_documented(repo):
    """Run the `git add` of VENDORING.md, which must leave nothing that refresh wrote."""
    line, = re.findall(r'^ +(git add .*)$', (ROOT / 'VENDORING.md').read_text(), re.M)
    subprocess.run(['bash', '-c', line], cwd=repo, env=env(), check=True)
    assert not re.search(r'^(?:.\S|\?\?)', subprocess.run(
        ['git', 'status', '--porcelain'], cwd=repo, env=env(), check=True, capture_output=True, text=True).stdout, re.M)


@pytest.mark.parametrize('part', PART_FILES)
@pytest.mark.parametrize('verb', VERBS)
def test_a_declared_change_rebuilds_every_list_and_passes(hub, verb, part):
    before = {name: set(listed(hub, name)) for name in (*LISTS, PKG, OWN)}
    line, _, moved = make(hub, verb, part)
    declare(hub, line)
    commit(hub, 'change')
    verified(release_source(hub, 'refresh'))
    stage_as_documented(hub)
    commit(hub, 'records')
    for name, paths in before.items():
        new, lost = moved.get(name, (set(), set()))
        assert listed(hub, name) == sorted((paths | new | ({CHANGES} if name == OWN else set())) - lost), name
    copy = clone(hub)
    assert run(copy, SCRIPTS[0]) == (0, 'lanes ownership: ok\n', '')
    verified(release_source(copy, 'check'))


@pytest.mark.parametrize('part', PART_FILES)
@pytest.mark.parametrize('verb', VERBS)
def test_an_undeclared_change_is_refused_by_name(hub, verb, part):
    _, expected, _ = make(hub, verb, part)
    declare(hub)
    commit(hub, 'undeclared')
    assert findings(release_source(hub, 'refresh')) == expected
    assert git(hub, 'status', '--porcelain') == ''


@pytest.mark.parametrize('line, expected', [
    ('add lanes/new.sh lanes', ['not-made add lanes/new.sh']),
    ('remove lanes/b.txt', ['not-made remove lanes/b.txt']),
    ('rename lanes/b.txt lanes/new.sh', ['not-made rename lanes/b.txt lanes/new.sh']),
    ('mode lanes/b.txt 100644 100755', ['mode lanes/b.txt']),
    ('mode lanes/b.txt 100755 100644', ['mode-from lanes/b.txt']),
    ('member seats/c.py', ['already-member seats/c.py']),
    ('shell new.txt', ['not-made shell new.txt']),
    ('add lanes/b.txt lanes', ['not-new lanes/b.txt']),
    ('shell README.md', ['not-new README.md']),
    ('remove README.md', ['not-package README.md']),
    ('member README.md', ['not-package README.md']),
    ('mode README.md 100644 100755', ['not-package README.md']),
    ('member support/tool.py', ['no-member-list support/tool.py']),
])
def test_a_declaration_that_is_not_so_is_refused_by_name(hub, line, expected):
    declare(hub, line)
    commit(hub, 'only declared')
    result = findings(release_source(hub, 'refresh'))
    assert [found for found in result if not found.startswith('removed ')] == expected
    assert git(hub, 'status', '--porcelain') == ''


def test_a_file_outside_the_package_joins_no_member_list_of_its_part(hub):
    parts(hub, **{'README.md': 'lanes'})
    declare(hub, 'member README.md')
    commit(hub, 'a part with a member list')
    assert findings(release_source(hub, 'refresh')) == ['not-package README.md']
    assert git(hub, 'status', '--porcelain') == ''


def test_a_file_on_the_ownership_list_alone_needs_a_shell_line(released):
    write(released, 'scripts/new.py', 'new\n')
    own(released, 'scripts/new.py', CHANGES)
    declare(released)
    commit(released, 'owned only')
    assert run(released, SCRIPTS[0]) == (0, 'lanes ownership: ok\n', '')
    assert findings(release_source(clone(released, 'before'), 'check')) == ['added scripts/new.py', f'control {OWN}']
    declare(released, 'shell scripts/new.py')
    commit(released, 'declared')
    verified(release_source(clone(released), 'check'))


def three_loop_files(repo, claim='loop'):
    names = ['scripts/session-launch.sh', 'scripts/session_launch.py', 'scripts/tests/test_session_launch.py']
    for name in names:
        write(repo, name, f'{name}\n', 0o755 if name.endswith('.sh') else 0o644)
    declare(repo, *(f'add {name} {claim}' for name in names))
    return names


def test_new_loop_files_enter_the_lists_that_the_parts_map_gives(hub):
    names = three_loop_files(hub)
    commit(hub, 'no keys')
    assert findings(release_source(hub, 'refresh')) == [
        f'part {name} claimed loop, layers.json gives plumbing' for name in names]
    parts(hub, **dict.fromkeys(names, 'loop'))
    commit(hub, 'keys')
    refresh_and_commit(hub)
    loop = LISTS['.loop-seats-manifest']
    assert listed(hub, '.loop-seats-manifest') == sorted([*loop, *names])
    assert listed(hub, '.loop-seats-executables') == [names[0], 'seats/run.sh']
    assert listed(hub, '.lanes-manifest') == LISTS['.lanes-manifest']
    assert set(names) <= set(listed(hub, PKG)) & set(listed(hub, OWN))
    verified(release_source(clone(hub), 'check'))


def test_a_new_file_of_a_part_without_a_member_list_joins_none(hub):
    write(hub, 'support/new.py', 'new\n')
    declare(hub, 'add support/new.py jobs')
    commit(hub, 'jobs file')
    refresh_and_commit(hub)
    assert {name: listed(hub, name) for name in LISTS} == LISTS
    assert 'support/new.py' in listed(hub, PKG) and 'support/new.py' in listed(hub, OWN)
    verified(release_source(clone(hub), 'check'))


def test_a_rename_may_change_bytes_mode_and_part_and_says_so(hub):
    (hub / 'lanes/b.txt').unlink()
    write(hub, 'seats/moved.py', 'other bytes\n', 0o755)
    declare(hub, 'mode seats/moved.py 100644 100755', 'rename lanes/b.txt seats/moved.py')
    commit(hub, 'move')
    result = release_source(hub, 'refresh')
    verified(result)
    assert result[1].splitlines()[1:] == [
        'renamed with changed bytes: lanes/b.txt seats/moved.py',
        'renamed to another member list: lanes/b.txt seats/moved.py, from .lanes-manifest to .loop-seats-manifest']
    commit(hub, 'records')
    assert listed(hub, '.lanes-manifest') == ['.lanes-executables', 'lanes/a.sh']
    assert listed(hub, '.loop-seats-executables') == ['seats/moved.py', 'seats/run.sh']
    verified(release_source(clone(hub), 'check'))


def rename_to_another_part(repo):
    (repo / 'lanes/b.txt').rename(repo / 'seats/moved.txt')
    declare(repo, 'rename lanes/b.txt seats/moved.txt')
    commit(repo, 'move')


@pytest.mark.parametrize('command', ['refresh', 'check'])
def test_both_commands_print_a_move_to_another_part(hub, command):
    rename_to_another_part(hub)
    result = release_source(hub, 'refresh')
    if command == 'check':
        refresh_and_commit(hub)
        result = release_source(clone(hub), 'check')
    verified(result)
    assert result[1].splitlines()[1:] == [
        'renamed to another member list: lanes/b.txt seats/moved.txt, from .lanes-manifest to .loop-seats-manifest']


def test_a_renamed_file_on_its_old_and_new_list_is_refused(hub):
    rename_to_another_part(hub)
    refresh_and_commit(hub)
    write(hub, '.lanes-manifest', '.lanes-executables\nlanes/a.sh\nseats/moved.txt\n')
    commit(hub, 'on both lists')
    assert findings(release_source(clone(hub), 'check')) == ['added seats/moved.txt', 'control .lanes-manifest']


def test_a_new_file_without_a_part_is_refused(hub):
    write(hub, 'loose.txt', 'new\n')
    declare(hub, 'add loose.txt lanes')
    commit(hub, 'no part')
    assert findings(release_source(hub, 'refresh')) == ['part loose.txt claimed lanes, layers.json gives None']


def test_a_rename_keeps_its_mode_unless_a_line_says_otherwise(hub):
    (hub / 'lanes/b.txt').rename(hub / 'lanes/new.txt')
    (hub / 'lanes/new.txt').chmod(0o755)
    declare(hub, 'rename lanes/b.txt lanes/new.txt')
    commit(hub, 'move and mode')
    assert findings(release_source(hub, 'refresh')) == ['mode lanes/new.txt']


def test_the_same_bytes_removed_and_added_are_a_rename(hub):
    (hub / 'lanes/b.txt').rename(hub / 'lanes/new.txt')
    declare(hub, 'add lanes/new.txt lanes', 'remove lanes/b.txt')
    commit(hub, 'move')
    assert findings(release_source(hub, 'refresh')) == ['use-rename lanes/b.txt lanes/new.txt']


def test_a_removed_file_must_be_gone_from_the_source(hub):
    source = edit(hub)
    (hub / 'lanes/b.txt').unlink()
    declare(hub, 'remove lanes/b.txt')
    commit(hub, 'remove')
    refresh_and_commit(hub)
    swap(hub, PKG, git(hub, 'rev-parse', 'HEAD^'), source)
    swap(hub, PIN, git(hub, 'rev-parse', 'HEAD^'), source)
    commit(hub, 'older source')
    assert findings(release_source(clone(hub), 'check')) == ['source-has lanes/b.txt']


@pytest.mark.parametrize('name', [*LISTS, OWN])
@pytest.mark.parametrize('kind', ['extra', 'lost'])
def test_a_list_edited_after_refresh_is_refused_by_name(released, name, kind):
    verified(release_source(released, 'refresh'))
    path = 'support/zz.py' if kind == 'extra' else [p for p in listed(released, name) if '/' in p][-1]
    lines = set(listed(released, name)) ^ {path}
    write(released, name, ''.join(f'{p}\n' for p in sorted(lines or {'support/zz.py'})))
    commit(released, 'edited list')
    result = findings(release_source(clone(released), 'check'))
    assert f'control {name}' in result
    assert f'{"added" if kind == "extra" else "removed"} {path}' in result


def test_a_mode_change_with_a_stale_executables_list_is_refused(hub):
    (hub / 'lanes/b.txt').chmod(0o755)
    declare(hub, 'mode lanes/b.txt 100644 100755')
    commit(hub, 'mode')
    refresh_and_commit(hub)
    write(hub, '.lanes-executables', 'lanes/a.sh\n')
    commit(hub, 'stale')
    assert findings(release_source(clone(hub), 'check')) == ['control .lanes-executables', 'removed lanes/b.txt']


@pytest.mark.parametrize('verb', ['remove', 'rename', 'mode', 'member'])
@pytest.mark.parametrize('pin, path, name', PINNED, ids=['core', 'gate', 'host'])
def test_a_declaration_frees_no_pinned_file(hub, pin, path, name, verb):
    # The candidate takes the name out of the pin too, so only TAG's pin still holds the file.
    swap(hub, pin, f' {name}\n', f' {name}.moved\n')
    if verb == 'remove':
        (hub / path).unlink()
    elif verb == 'rename':
        (hub / path).rename(hub / 'lanes/new.txt')
    elif verb == 'mode':
        (hub / path).chmod(0o755)
    declare(hub, {'rename': f'rename {path} lanes/new.txt', 'mode': f'mode {path} 100644 100755'}.get(
        verb, f'{verb} {path}'))
    commit(hub, 'pinned')
    assert f'pinned {path}' in findings(release_source(hub, 'refresh'))


@pytest.mark.parametrize('verb', ['add', 'rename', 'shell'])
@pytest.mark.parametrize('pin, path, name', [
    (GATE_PIN, 'skills/_lib/review_gate/store.py', 'store.py'), (HOST_PIN, 'job-host/host.sh', 'job-host/host.sh'),
], ids=['gate', 'host'])
def test_a_declaration_creates_no_pinned_file(hub, pin, path, name, verb):
    swap(hub, pin, f' {name}\n', f' {name}.moved\n')
    write(hub, path, (hub / 'lanes/b.txt').read_text())
    if verb == 'rename':
        (hub / 'lanes/b.txt').unlink()
    line = {'add': f'add {path} {PARTS[path.split("/")[0]]}', 'rename': f'rename lanes/b.txt {path}'}
    declare(hub, line.get(verb, f'shell {path}'))
    commit(hub, 'pinned')
    assert findings(release_source(hub, 'refresh')) == [f'control {pin}', f'pinned {path}']


def test_a_declaration_for_an_older_tag_declares_nothing(hub):
    line, expected, _ = make(hub, 'add', 'lanes')
    declare(hub, line, previous='v0.0.9')
    commit(hub, 'stale')
    assert findings(release_source(hub, 'refresh')) == [*expected, f'added {CHANGES}']


@pytest.mark.parametrize('text, reason', [
    ('', CHANGES), ('previous v0.1.0', CHANGES), ('previous v0.1.0\r\n', CHANGES),
    ('Previous v0.1.0\n', 'changes_malformed'), ('previous main\n', 'changes_malformed'),
    ('previous  v0.1.0\n', 'changes_malformed'), ('# note\nprevious v0.1.0\n', 'changes_malformed'),
    ('previous v0.1.0\n\n', 'changes_malformed'), ('previous v0.1.0\n# note\n', 'changes_malformed'),
    ('previous v0.1.0\n- remove a\n', 'changes_malformed'), ('previous v0.1.0\nRemove a\n', 'changes_malformed'),
    ('previous v0.1.0\nremove a \n', 'changes_malformed'), ('previous v0.1.0\nremove  a\n', 'changes_malformed'),
    ('previous v0.1.0\nremove\n', 'changes_malformed'), ('previous v0.1.0\nadd a\n', 'changes_malformed'),
    ('previous v0.1.0\nadd a Loop\n', 'changes_malformed'), ('previous v0.1.0\nrename a\n', 'changes_malformed'),
    ('previous v0.1.0\nmode a 100644 100644\n', 'changes_malformed'),
    ('previous v0.1.0\nmode a 100644 120000\n', 'changes_malformed'),
    ('previous v0.1.0\nremove ../a\n', CHANGES), ('previous v0.1.0\nremove .git/a\n', CHANGES),
    ('previous v0.1.0\nremove b\nremove a\n', 'changes_unsorted'),
    ('previous v0.1.0\nremove a\nremove a\n', 'changes_unsorted'),
    ('previous v0.1.0\nadd a loop\nremove a\n', 'changes_repeated'),
    ('previous v0.1.0\nadd a loop\nmode a 100644 100755\n', 'changes_repeated'),
    ('previous v0.1.0\nmode a 100644 100755\nrename a b\n', 'changes_repeated'),
    ('previous v0.1.0\nmode a 100644 100755\nmode a 100755 100644\n', 'changes_repeated'),
    ('previous v0.1.0\nrename a a\n', 'changes_repeated'),
    ('previous v0.0.9\nremove\n', 'changes_malformed'),
])
def test_a_near_miss_of_the_declaration_grammar_is_refused(hub, text, reason):
    (hub / CHANGES).write_bytes(text.encode())
    commit(hub, 'near miss')
    assert refusal(release_source(hub, 'refresh')) == reason


@pytest.mark.parametrize('text', ['{', '[]', '{}', '{"parts": {"lanes": 1}}', '{"parts": {"a": "x", "a": "y"}}'])
def test_a_parts_map_that_cannot_be_read_is_refused(hub, text):
    line, _, _ = make(hub, 'add', 'lanes')
    declare(hub, line)
    write(hub, 'layers.json', text)
    commit(hub, 'parts')
    assert refusal(release_source(hub, 'refresh')) == 'parts_malformed'


def test_a_rename_to_a_path_without_a_part_is_refused(hub):
    (hub / 'lanes/b.txt').rename(hub / 'loose.txt')
    declare(hub, 'rename lanes/b.txt loose.txt')
    commit(hub, 'no part')
    assert findings(release_source(hub, 'refresh')) == ['part loose.txt has none in layers.json']


@pytest.mark.parametrize('path, expected', [
    ('lanes/link', 'not-regular lanes/link'), ('.github/new.yml', 'member-path .github/new.yml'),
    (RUNNER[0], f'reserved {RUNNER[0]}'),
])
def test_a_path_that_cannot_be_a_package_member_is_refused(hub, path, expected):
    parts(hub, **{path: 'lanes'})
    if path == 'lanes/link':
        (hub / path).symlink_to('b.txt')
    else:
        write(hub, path, 'review/run.sh\n')
    declare(hub, f'add {path} lanes')
    commit(hub, 'no member')
    assert expected in findings(release_source(hub, 'refresh'))


def test_paths_that_differ_only_by_case_are_refused(hub):
    declare(hub, 'add lanes/B.txt lanes')
    commit(hub, 'declared')
    # Written to the index alone: many file systems cannot hold both names.
    git(hub, 'update-index', '--add', '--cacheinfo', f'100644,{blob(hub, "lanes/a.sh")},lanes/B.txt')
    git(hub, 'commit', '-q', '-m', 'case')
    code, out, err = release_source(hub, 'refresh')
    assert (code, out) == (2, '') and err.endswith(': path collision lanes/b.txt\n')


def test_a_second_refresh_after_a_squash_gives_the_same_lists(hub):
    work = clone(hub, 'work')
    git(work, 'switch', '-q', '-c', 'change')
    line, _, _ = make(work, 'add', 'lanes')
    declare(work, line, 'member seats/late.py')
    commit(work, 'change')
    refresh_and_commit(work)
    # A second declared change on the same branch starts from lists that hold only the first.
    more, _, _ = make(work, 'remove', 'seats')
    declare(work, line, 'member seats/late.py', more)
    commit(work, 'second change')
    refresh_and_commit(work)
    git(hub, 'fetch', '-q', str(work), 'change')
    git(hub, 'merge', '-q', '--squash', 'FETCH_HEAD')
    commit(hub, 'squashed')
    refresh_and_commit(hub)
    for name in (*LISTS, OWN):
        assert (hub / name).read_bytes() == (work / name).read_bytes()
    assert listed(hub, PKG) == listed(work, PKG)
    assert git(hub, 'diff', '--name-only', 'HEAD^').split('\n') == [PIN, PKG]
    verified(release_source(clone(hub), 'check'))


def start_runner(repo, *members, lists=RUNNER):
    declare(repo, *(f'member {path}' for path in members), *(f'shell {name}' for name in lists))
    commit(repo, 'runner members')


def test_the_first_release_with_a_third_member_list_passes_when_declared(hub):
    start_runner(hub, 'review/lib.py', 'review/run.sh')
    refresh_and_commit(hub)
    assert listed(hub, RUNNER[0]) == [RUNNER[1], 'review/lib.py', 'review/run.sh']
    assert listed(hub, RUNNER[1]) == ['review/run.sh']
    copy = clone(hub)
    assert run(copy, SCRIPTS[0]) == (0, 'lanes ownership: ok\n', '')
    verified(release_source(copy, 'check'))


def test_a_new_list_file_needs_its_own_lines(hub):
    start_runner(hub, 'review/run.sh', lists=())
    assert findings(release_source(hub, 'refresh')) == [f'added {name}' for name in sorted(RUNNER)]


def test_a_third_member_list_that_nothing_declares_is_refused(hub):
    write(hub, RUNNER[0], f'{RUNNER[1]}\nreview/run.sh\n')
    write(hub, RUNNER[1], 'review/run.sh\n')
    declare(hub, *(f'shell {name}' for name in RUNNER))
    commit(hub, 'by hand')
    result = findings(release_source(hub, 'refresh'))
    assert [line for line in result if line.startswith('control')] == [f'control {name}' for name in sorted(RUNNER)]
    assert 'added review/run.sh' in result


@pytest.mark.parametrize('name', RUNNER)
def test_an_empty_third_list_is_refused(hub, name):
    start_runner(hub, 'review/run.sh')
    refresh_and_commit(hub)
    write(hub, name, '')
    commit(hub, 'empty')
    assert refusal(release_source(clone(hub), 'check')) == name


def test_a_third_list_without_an_executable_is_refused(hub):
    start_runner(hub, 'review/lib.py')
    assert findings(release_source(hub, 'refresh')) == [f'empty {RUNNER[1]}']


@pytest.mark.parametrize('name', RUNNER)
def test_half_a_pair_of_lists_is_refused(hub, name):
    start_runner(hub, 'review/run.sh')
    refresh_and_commit(hub)
    (hub / name).unlink()
    swap(hub, OWN, name + '\n', '')
    commit(hub, 'half')
    assert f'control {name}' in findings(release_source(clone(hub), 'check'))
    git(hub, 'tag', 'v0.2.0')
    commit_empty(hub)
    assert refusal(release_source(hub, 'refresh', previous='v0.2.0')) == 'list_pair'


def test_a_file_on_two_member_lists_is_refused(hub):
    parts(hub, **{'lanes/a.sh': 'review-runner'})
    start_runner(hub, 'lanes/a.sh')
    assert findings(release_source(hub, 'refresh')) == ['two-lists lanes/a.sh']


@pytest.mark.parametrize('removed', [False, True])
def test_a_third_list_goes_only_with_all_its_members(hub, removed):
    start_runner(hub, 'review/run.sh')
    refresh_and_commit(hub)
    git(hub, 'tag', 'v0.2.0')
    if removed:
        (hub / 'review/run.sh').unlink()
    else:
        for name in RUNNER:
            (hub / name).unlink()
    declare(hub, *(['remove review/run.sh'] if removed else []), previous='v0.2.0')
    commit(hub, 'drop')
    result = release_source(hub, 'refresh', previous='v0.2.0')
    if not removed:
        assert [line for line in findings(result) if line.startswith('control')] == [
            f'control {name}' for name in sorted(RUNNER)]
        return
    verified(result)
    stage_as_documented(hub)
    commit(hub, 'records')
    assert not any((hub / name).exists() for name in RUNNER)
    verified(release_source(clone(hub), 'check', previous='v0.2.0'))


def test_a_previous_member_outside_its_package_is_refused(hub):
    write(hub, '.lanes-manifest', ''.join(f'{p}\n' for p in ['.lanes-executables', 'README.md', 'lanes/a.sh']))
    commit(hub, 'bad member')
    git(hub, 'tag', 'v0.2.0')
    commit_empty(hub)
    assert refusal(release_source(hub, 'refresh', previous='v0.2.0')) == 'member_not_package'


WORKFLOW = '.github/workflows/release-source.yml'


def test_the_tag_workflow_fetches_the_full_history():
    text = (ROOT / WORKFLOW).read_text()
    assert re.findall(r'uses: actions/checkout@\S+\n +with:\n +fetch-depth: (.*)\n', text) == ['0']


@pytest.mark.parametrize('passed_over', [None, 'v1', 'v0.1.1.1', 'v0.01.1', 'v0.1.1+build'])
def test_the_tag_workflow_checks_against_the_release_before(released, passed_over):
    script = textwrap.dedent((ROOT / WORKFLOW).read_text().partition('        run: |\n')[2])
    if passed_over:
        git(released, 'tag', passed_over, 'HEAD^')
    git(released, 'tag', 'v0.2.0')
    copy = clone(released)
    done = subprocess.run(['bash', '-e', '-c', script], cwd=copy, env=env(), capture_output=True, text=True)
    verified((done.returncode, done.stdout, done.stderr))
