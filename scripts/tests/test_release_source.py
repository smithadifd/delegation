"""scripts/release-source.py against temporary repositories.

`hub` stands in for the published repository: a tagged release whose package
has lanes and loop-seats members, one file that no list but the ownership list
names, and one file for each of the core, review-gate and job-host pins, with
the last two pins themselves. Releases are checked in a fresh clone of it, made over
file:// so that it holds only what a branch or tag still reaches.
"""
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
}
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
    for path, lines in LISTS.items():
        write(repo, path, ''.join(line + '\n' for line in lines))
    commit(repo, 'package')
    write(repo, CORE_PIN, vendor_pin('harness-core', CORE).replace('b' * 40, blob(repo, CORE)))
    write(repo, PKG, records(repo, TOOLKIT, FILES))
    write(repo, OWN, '')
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
@pytest.mark.parametrize('name, other', [(PIN, PKG), (PKG, PIN)], ids=['pin', 'manifest'])
def test_refresh_refuses_a_destination_that_is_no_regular_file(released, name, other, kind):
    # Both destinations are at the top of the repository, so neither has a folder that could be a link.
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
        # A committed manifest link is refused as control_missing, so this one is only in the working tree.
        commit_empty(released)
    before = (released / other).read_bytes()
    code, out, err = release_source(released, 'refresh')
    assert (code, out, err) == (2, '', f'destination_not_regular: {name}\n')
    assert (released / other).read_bytes() == before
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
    (_add, ['added lanes/new.txt', 'control .lanes-manifest']),
    (_remove, ['control .lanes-manifest', 'removed lanes/b.txt']),
    (_rename, ['added lanes/new.txt', 'control .lanes-manifest', 'removed lanes/b.txt']),
    (_change(CORE), [f'pinned {CORE}']),
    (_change_core_and_own_it, [f'pinned {CORE}']),
    (_change(GATE), [f'pinned {GATE}']),
    (_change(HOST), [f'pinned {HOST}']),
    (_change_and_disown, [f'not-owned {SUPPORT}']),
    (_claim, [f'added {SUPPORT}', 'control .lanes-manifest', f'not-owned {SUPPORT}']),
    (_executable_list, ['added seats/c.py', 'control .loop-seats-executables']),
], ids=['add', 'remove', 'rename', 'core', 'core-owned', 'gate', 'host', 'disowned', 'claimed-member', 'executables'])
def test_a_change_outside_the_released_package_is_refused_by_name(hub, change, expected):
    paths = change(hub)
    head = commit(hub, 'outside')
    before = (hub / PKG).read_bytes()
    assert findings(release_source(hub, 'refresh')) == expected
    assert (hub / PKG).read_bytes() == before and not (hub / PIN).exists()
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
    else:
        write(hub, path, 'second\n')
    head = commit(hub, kind)
    before = (hub / PKG).read_bytes()
    assert findings(release_source(hub, 'refresh', previous='v0.2.0')) == [f'pinned {path}']
    assert (hub / PKG).read_bytes() == before and not (hub / PIN).exists()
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
        'unowned README.md', 'unowned gate/new.py', 'unowned link']


def test_owned_shell_changes_between_releases_pass(released):
    # One file added, one changed, one changed in mode, and the list itself.
    write(released, '.github/workflows/new.yml', 'name: new\n')
    write(released, 'README.md', 'changed\n')
    (released / SCRIPTS[1]).chmod(0o755)
    own(released, '.github/workflows/new.yml')
    commit(released, 'shell')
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
    assert findings(release_source(hub, 'refresh', previous='v0.2.0')) == ['not-owned seats/c.py']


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
