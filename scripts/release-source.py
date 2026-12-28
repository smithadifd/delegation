#!/usr/bin/env python3
"""Rebuild the package records from a commit, or check a commit before tagging it.

    release-source.py refresh --previous TAG [--gate-source DIR] [--trial | --lists-only]
    release-source.py check --previous TAG [--gate-source DIR] [COMMIT]

The recorded source S is a commit of this repository. lanes.manifest holds
`sha S` and one `blob path` line per package file; delegation-source.pin holds
exactly `repo smithadifd/delegation` and `sha S`, both lines LF ended.

refresh writes both files with S = HEAD, and rebuilds the member, executables
and ownership lists. With --lists-only it writes those lists and neither record
file. With --trial it writes nothing, and also names each of those lists that is
not, as committed at HEAD, the rebuilt one: `list-stale NAME`.

check passes a COMMIT (40 hex digits, HEAD when absent) only when both files name
the same S, S is an ancestor of COMMIT, both are on origin/main, the records
rebuilt from S equal lanes.manifest byte for byte, no package blob or mode differs
between S and COMMIT, and every list equals the rebuilt one.

TAG is the last checked release. The package is TAG's package changed by the
declaration, package-changes.txt at COMMIT (at HEAD for refresh), and nothing
else. Its lines end in LF: `previous TAG`, then sorted unique lines, each one of

    add PATH PART          a new package file; PART is what layers.json gives it
    remove PATH            a package file that is gone
    rename OLD NEW         a package file that moved
    mode PATH FROM TO      100644 100755, or the other way round
    member PATH            a package file that joins the member list of its part
    shell PATH             a new file that is not in the package

A path is on one line only, but `mode` may also name the NEW path of a rename. A
declaration that is absent or names another tag declares nothing; one that breaks
this grammar is refused. Every new file needs a line, the lists and the
declaration itself included.

The core, review-gate and job-host pins must equal TAG's, with one exception
below. A file that one of those three pins names at TAG must not be added, changed
or removed here, in the package or not, whatever any other list or the declaration
says. Any other changed package file must be a member at TAG, or be named by the
ownership list of COMMIT (of HEAD for refresh). check also refuses any other file
added or changed since TAG unless it is a regular file that the same list names.

The exception is a review-gate pin that moved and matches its own repository. DIR
is a full checkout of that repository, read only when the pin differs from TAG's.
The pin's tag must resolve there to its commit, which must be on origin/main and
descend from TAG's pinned commit, and the pin, the files under
skills/_lib/review_gate/ and that commit's review_gate/ must agree in every path,
blob and mode. Then the files that the old or the new pin names may differ from
TAG's, with no line in the declaration; a line that names one is refused. A release
is tied to the published repository only when DIR is a new clone made as
VENDORING.md says: this script reads DIR's origin address, which proves nothing.

Everything is read from committed objects, never the working tree or the index.
Nothing is fetched: fetch origin first. An origin/main that is behind can only
refuse. refresh accepts lists at HEAD that lack some declared changes, since it
is about to write them, but no list that differs from TAG's in any other way.

Exit 0 means done or verified, 1 means findings (one `kind detail` line each),
and 2 means refused or unverifiable. refresh writes nothing unless it exits 0,
or a write fails; run it again then, since each run replaces every file. It
refuses before any write when one of them is a link or no regular file.
"""
import argparse
import importlib.util
from itertools import combinations
import json
import os
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = 'delegation-source.pin'
REPO = 'smithadifd/delegation'
CHANGES = 'package-changes.txt'
LAYERS = 'layers.json'
# Member list: its list of executables, and the parts whose files it names.
MEMBERS = {
    '.lanes-manifest': ('.lanes-executables', ('lanes',)),
    '.loop-seats-manifest': ('.loop-seats-executables', ('loop', 'seats')),
    '.review-runner-manifest': ('.review-runner-executables', ('review-runner',)),
}
LISTS = (*MEMBERS, *(executables for executables, _ in MEMBERS.values()))
# Every other pair of lists may be absent.
REQUIRED = ('.lanes-manifest', '.lanes-executables')
GATE = 'review-gate-vendor.pin'
# Pin file: its repository, and the folder here that its paths are relative to.
VENDORS = {
    GATE: ('smithadifd/review-gate', 'skills/_lib/review_gate/'),
    'job-host-vendor.pin': ('smithadifd/job-host', ''),
}
GATE_REPO, GATE_FOLDER = VENDORS[GATE]
# The folder in that repository, and every address that names the repository.
GATE_TREE = 'review_gate/'
GATE_ORIGINS = (f'https://github.com/{GATE_REPO}', f'https://github.com/{GATE_REPO}.git',
                f'git@github.com:{GATE_REPO}.git', f'ssh://git@github.com/{GATE_REPO}.git')


# Declaration verb: how many paths it names, and what must follow them.
VERBS = {
    'add': (1, ' [a-z]+(?:-[a-z]+)*'),
    'remove': (1, ''),
    'rename': (2, ''),
    'mode': (1, ' 100644 100755| 100755 100644'),
    'member': (1, ''),
    'shell': (1, ''),
}


def _load():
    # A bytecode cache here would be an unowned file to the ownership check.
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('check_lanes_core', ROOT / 'scripts/check-lanes-core.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core = _load()
FILE_MODES = (core.REG, core.EXE)
# Files that describe the package, so none of them can be in it. The two vendor pins are package files.
RESERVED = {*LISTS, *core.CONTROLS, SOURCE, CHANGES}


def _refuse(reason, detail):
    raise core.ProjectionError(2, f'{reason}: {detail}')


def _ref(root, name):
    # The exact ref only: rev-parse alone would also accept a branch of this name.
    records = core._git(root, 'for-each-ref', '--format=%(refname) %(objectname)', name).decode()
    refs = dict(line.split(' ') for line in records.splitlines())
    if name not in refs:
        _refuse('ref_missing', name)
    return core._git(root, 'rev-parse', '--verify', refs[name] + '^{commit}').decode().strip()


def _full(root):
    core._top(root)
    if core._git(root, 'rev-parse', '--is-shallow-repository') != b'false\n':
        _refuse('shallow_clone', 'fetch the full history first')


def _is_commit(root, sha):
    # An unknown id is reported as missing on stdout, with exit 0.
    return core._git(root, 'cat-file', '--batch-check=%(objecttype)', stdin=sha.encode() + b'\n') == b'commit\n'


def _previous(root, name):
    _full(root)
    if not core.TAG.fullmatch(name):
        _refuse('tag_invalid', name)
    return _ref(root, 'refs/tags/' + name)


def _ancestor(root, old, new):
    (old_name, old_sha), (new_name, new_sha) = old, new
    if core._git(root, 'merge-base', '--is-ancestor', old_sha, new_sha, allow_one=True) is None:
        return [('not-ancestor', f'{old_name} {old_sha} of {new_name} {new_sha}')]
    return []


def _control(root, tree, sha, path):
    if path not in tree or tree[path][0] != core.REG:
        _refuse('control_missing', f'{path} at {sha}')
    return core._git(root, 'cat-file', 'blob', tree[path][1])


def _listed(root, tree, sha, path):
    if path not in tree:
        return set()
    return core._body(core._lines(_control(root, tree, sha, path), path), path)


def _owned(root, tree, sha):
    return core._body(core._lines(_control(root, tree, sha, core.OWN), core.OWN), core.OWN)


def _vendor(root, tree, sha, pin):
    """Return a vendor pin at SHA, with its paths as they are here.

    It is comments and blank lines, then `repo`, `tag` and `sha` in that order, then
    sorted `blob path` lines.
    """
    repo, folder = VENDORS[pin]
    text = '\n'.join(core._lines(_control(root, tree, sha, pin), pin)) + '\n'
    body = re.fullmatch(rf'(?:(?:#.*)?\n)*repo {re.escape(repo)}\ntag ({core.TAG.pattern})\nsha ({core.OID.pattern})\n'
                        rf'((?:{core.OID.pattern} \S+\n)+)', text)
    if not body:
        _refuse('pin_malformed', f'{pin} at {sha}')
    lines = body[3].split('\n')[:-1]
    core._body([line[41:] for line in lines], pin)
    return core.Pin(body[1], body[2], [], {folder + line[41:]: line[:40] for line in lines})


def _pins(root, tree, sha):
    """Return every pin at SHA. The files they name change in their own repository."""
    return {core.PIN: core._core(_control(root, tree, sha, core.PIN)),
            **{pin: _vendor(root, tree, sha, pin) for pin in VENDORS}}


def _moved(root, source, pins, before, commit, tree):
    """Compare the review-gate pin at COMMIT with SOURCE, a checkout of its repository.

    PINS and BEFORE are TAG's pins and files. Return the paths that the new pin
    names, and findings; without findings the pin and its files are the ones of
    the commit it names.
    """
    _full(source)
    if GATE not in tree or tree[GATE][0] != core.REG:
        return set(), [('control', GATE)]
    findings = []
    old, new = pins[GATE], _vendor(root, tree, commit, GATE)
    urls = core._git(source, 'config', '--get-all', 'remote.origin.url', allow_one=True)
    if urls is None:
        _refuse('gate_origin_missing', source)
    if urls.decode(errors='replace') not in [url + '\n' for url in GATE_ORIGINS]:
        # The address is not printed: it can hold a password.
        findings.append(('gate-origin', f'the origin of the source is not {GATE_REPO} on github.com alone'))
    main = _ref(source, core.MAIN)
    tagged = _ref(source, 'refs/tags/' + new.tag)
    if tagged != new.sha:
        # The source need not hold the pinned commit, so there is nothing more to compare.
        return new.blobs.keys(), [*findings, ('gate-tag', f'{new.tag} is {tagged}, pinned as {new.sha}')]
    findings.extend(_ancestor(source, (new.tag, new.sha), ('origin/main', main)))
    if _is_commit(source, old.sha):
        findings.extend(_ancestor(source, (old.tag, old.sha), (new.tag, new.sha)))
    else:
        findings.append(('gate-absent', f'{old.tag} {old.sha}'))

    theirs = {GATE_FOLDER + path.removeprefix(GATE_TREE): entry
              for path, entry in core._entries(source, new.sha).items() if path.startswith(GATE_TREE)}
    here = {path: entry for path, entry in tree.items() if path.startswith(GATE_FOLDER)}
    listed = new.blobs.keys()
    findings.extend(('gate-list', path) for path in listed | theirs.keys()
                    if path not in theirs or new.blobs.get(path) != theirs[path][1])
    findings.extend(('gate-files', path) for path in listed ^ here.keys())
    findings.extend(('gate-differs', path) for path in here.keys() & theirs.keys()
                    if here[path] != theirs[path] or here[path][0] not in FILE_MODES)
    findings.extend(('gate-overlap', f'{pin} {path}') for pin in pins.keys() - {GATE}
                    for path in pins[pin].blobs if path.startswith(GATE_FOLDER))
    findings.extend(('gate-not-new', path) for path in (listed - old.blobs.keys()) & before.keys())

    init = GATE_FOLDER + '__init__.py'
    text = _control(root, tree, commit, init).decode(errors='replace') if init in here else ''
    versions = [line for line in text.split('\n') if line.lstrip().startswith('__version__')]
    if not re.fullmatch('v[0-9]+[.][0-9]+[.][0-9]+', new.tag) or versions != [f'__version__ = "{new.tag[1:]}"']:
        findings.append(('gate-version', f'{init} does not give {new.tag} once'))
    return listed, findings


def _names(before, after):
    return [('removed', p) for p in before - after] + [('added', p) for p in after - before]


def _records(sha, tree, paths):
    return (f'sha {sha}\n' + ''.join(f'{tree[p][1]} {p}\n' for p in sorted(paths))).encode()


def _changes(root, tree, sha, previous):
    """Return the declared changes as verb: list of words. The grammar holds for a stale file too."""
    changes = {verb: [] for verb in VERBS}
    if CHANGES not in tree:
        return changes
    head, *lines = core._lines(_control(root, tree, sha, CHANGES), CHANGES)
    if not re.fullmatch('previous ' + core.TAG.pattern, head):
        _refuse('changes_malformed', f'first line {head!r}')
    named, modes = [], []
    for before, line in zip(['', *lines], lines):
        verb, *words = line.split(' ')
        count, rest = VERBS.get(verb, (0, ''))
        if not count or len(words) < count or not re.fullmatch(rest, ''.join(' ' + w for w in words[count:])):
            _refuse('changes_malformed', repr(line))
        if line <= before:
            _refuse('changes_unsorted', repr(line))
        for path in words[:count]:
            core._path(path, CHANGES)
        (modes if verb == 'mode' else named).extend(words[:count])
        changes[verb].append(words)
    moved = {new for _, new in changes['rename']}
    for path in {*named, *modes}:
        if named.count(path) > 1 or modes.count(path) > 1 or (path in named and path in modes and path not in moved):
            _refuse('changes_repeated', path)
    return changes if head == 'previous ' + previous else {verb: [] for verb in VERBS}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('repeated key')
    return result


def _parts(root, tree, sha):
    """Return the parts map at SHA. Its keys may name files that are not in this repository."""
    try:
        layers = json.loads(_control(root, tree, sha, LAYERS), object_pairs_hook=_unique)
    except ValueError as exc:
        _refuse('parts_malformed', f'{LAYERS} at {sha}: {exc}')
    parts = layers.get('parts') if isinstance(layers, dict) else None
    if not isinstance(parts, dict) or not all(isinstance(part, str) for part in parts.values()):
        _refuse('parts_malformed', f'{LAYERS} at {sha}')
    return parts


def _part(parts, path):
    """Return the part of the longest key that is PATH or a folder above it."""
    while path and path not in parts:
        path = path.rpartition('/')[0]
    return parts.get(path)


def _members(root, tree, sha, package):
    """Return the files that each member list at SHA names, without its list of executables."""
    members = {}
    for name, (executables, _) in MEMBERS.items():
        if (name in tree) != (executables in tree):
            _refuse('list_pair', f'{name} and {executables} at {sha}')
        members[name] = _listed(root, tree, sha, name) - {executables}
        if members[name] - package:
            _refuse('member_not_package', f'{name} at {sha}: {min(members[name] - package)}')
    return members


def _apply(changes, parts, before, tree, package, members):
    """Apply the declaration to PACKAGE (path: mode) and MEMBERS, both as at TAG, in place.

    Return what the declaration says that is not so, and notes for the reader.
    """
    findings, notes = [], []
    released = set(package)

    def arrive(path, line):
        if path in RESERVED:
            findings.append(('reserved', path))
        elif path in before:
            findings.append(('not-new', path))
        elif path not in tree:
            findings.append(('not-made', line))
        elif tree[path][0] not in FILE_MODES:
            findings.append(('not-regular', path))

    def leave(path, line):
        if path not in released:
            findings.append(('not-package', path))
        elif path in tree:
            findings.append(('not-made', line))
        package.pop(path, None)
        held = [name for name, paths in members.items() if path in paths]
        for name in held:
            members[name].remove(path)
        return held

    def lists(path):
        return [name for name, (_, owners) in MEMBERS.items() if _part(parts, path) in owners]

    for path, part in changes['add']:
        arrive(path, f'add {path}')
        if _part(parts, path) != part:
            findings.append(('part', f'{path} claimed {part}, {LAYERS} gives {_part(parts, path)}'))
        package[path] = tree[path][0] if path in tree else core.REG
        for name in lists(path):
            members[name].add(path)
    for path, in changes['remove']:
        leave(path, f'remove {path}')
        for new, _ in changes['add']:
            if path in before and new in tree and before[path][1] == tree[new][1]:
                findings.append(('use-rename', f'{path} {new}'))
    for old, new in changes['rename']:
        arrive(new, f'rename {old} {new}')
        mode = package.get(old, core.REG)
        held = leave(old, f'rename {old} {new}')
        if _part(parts, new) is None:
            findings.append(('part', f'{new} has none in {LAYERS}'))
        package[new] = mode
        for name in lists(new):
            members[name].add(new)
        if old in before and new in tree and before[old][1] != tree[new][1]:
            notes.append(f'renamed with changed bytes: {old} {new}')
        if held != lists(new):
            notes.append(f'renamed to another member list: {old} {new}, '
                         f'from {" ".join(held) or "none"} to {" ".join(lists(new)) or "none"}')
    for path, old, new in changes['mode']:
        if path not in package:
            findings.append(('not-package', path))
            continue
        if package[path] != old:
            findings.append(('mode-from', path))
        package[path] = new
    for path, in changes['member']:
        if path not in released:
            findings.append(('not-package', path))
        elif not lists(path):
            findings.append(('no-member-list', path))
        elif path in members[lists(path)[0]]:
            findings.append(('already-member', path))
        else:
            members[lists(path)[0]].add(path)
    return findings, notes


def _rebuild(package, members):
    """Return each member and executables list that must exist, and what no list can say."""
    findings, lists = [], {}
    for one, other in combinations(members.values(), 2):
        findings.extend(('two-lists', path) for path in one & other)
    for name, (executables, _) in MEMBERS.items():
        paths = members[name]
        findings.extend(('member-path', path) for path in paths if path.split('/')[0].casefold() == '.github')
        if paths or name in REQUIRED:
            lists[name] = paths | {executables}
            lists[executables] = {path for path in paths if package.get(path) == core.EXE}
            # The list grammar has no empty list, here or in claude-toolkit.
            findings.extend(('empty', kind) for kind, held in ((name, paths), (executables, lists[executables]))
                            if not held)
    return lists, findings


def _scope(root, previous, tag, commit, tree, source, writing):
    """Return the package COMMIT must have, its lists, every way COMMIT differs, and notes.

    SOURCE is the review-gate checkout, or None. It is read only when that pin moved.
    WRITING is for refresh: the lists may still lack declared changes, and the files
    refresh is about to write count as present.
    """
    before = core._entries(root, tag)
    released = core._package_record(_control(root, before, tag, core.PKG)).keys()
    recorded = core._package_record(_control(root, tree, commit, core.PKG)).keys()
    for path in REQUIRED:
        _control(root, before, tag, path)
    # Pins and members come from TAG, so that a commit cannot free a file by editing a list.
    pins = _pins(root, before, tag)
    pinned = {path for pin in pins.values() for path in pin.blobs}
    held = _members(root, before, tag, released)
    was_member = set().union(*held.values())
    changes = _changes(root, tree, commit, previous)
    parts = _parts(root, tree, commit) if changes['add'] or changes['rename'] or changes['member'] else {}
    package = {path: before[path][0] if path in before else None for path in released}
    findings, notes = _apply(changes, parts, before, tree, package, held)
    named = {path for verb, lines in changes.items() for words in lines for path in words[:VERBS[verb][0]]}
    arrived, freed = set(), set()
    if source is not None and before[GATE] != tree.get(GATE):
        arrived, more = _moved(root, source, pins, before, commit, tree)
        findings.extend(more)
        if not more:
            freed = pins[GATE].blobs.keys() | arrived
    findings.extend(('pinned', path) for path in named & (pinned | arrived))
    pinned -= freed
    for path in freed - arrived:
        package.pop(path, None)
        for paths in held.values():
            paths.discard(path)
    package.update((path, tree[path][0]) for path in freed & arrived)
    lists, more = _rebuild(package, held)
    findings.extend(more)

    present = set(tree)
    if writing:
        present = present - set(LISTS) | lists.keys() | {core.PKG, core.OWN, SOURCE}
    core._paths(sorted(present), f'files at {commit}')
    shell = {path for path, in changes['shell']}
    for path in shell:
        if path in before:
            findings.append(('not-new', path))
        elif path not in present:
            findings.append(('not-made', f'shell {path}'))
        elif path in tree and tree[path][0] not in FILE_MODES:
            findings.append(('not-regular', path))
    findings.extend(('added', path) for path in present - before.keys() - package.keys() - shell - pinned)

    was_owned = _owned(root, before, tag)
    owned = _owned(root, tree, commit)
    # A package file that the ownership list does not name at TAG belongs to the core pin.
    lists[core.OWN] = (((was_owned - released) & present) | (was_owned & package.keys())
                       | (package.keys() - released) | shell)
    for path in (core.PIN, *VENDORS):
        if before.get(path) != tree.get(path) and not (path == GATE and freed):
            findings.append(('control', path))
    for path, old, now, new in ((core.PKG, released, recorded, package.keys()),
                                *((name, _listed(root, before, tag, name), _listed(root, tree, commit, name),
                                   lists.get(name, set())) for name in (*LISTS, core.OWN))):
        extra, lost = now - new, new - now
        if writing:
            extra, lost = extra - old, lost & old
        if extra or lost:
            findings.extend([('added', p) for p in extra] + [('removed', p) for p in lost])
            if path != core.PKG:
                findings.append(('control', path))

    for path, mode in package.items():
        old, new = before.get(path), tree.get(path)
        if path in released and (old is None or new is None):
            findings.append(('removed', path))
        elif new is not None and new[0] != mode:
            findings.append(('mode', path))
        if old and new and old[1] != new[1]:
            if path in pinned:
                findings.append(('pinned', path))
            elif path not in was_member and path not in owned:
                findings.append(('not-owned', path))
    findings.extend(('pinned', path) for path in pinned - released if before.get(path) != tree.get(path))
    return package.keys(), lists, findings, notes


def _unowned(root, tag, commit, tree, package):
    """Name every file outside the package that differs from TAG's and that COMMIT does not own."""
    before = core._entries(root, tag)
    owned = _owned(root, tree, commit)
    return [('unowned', path) for path, entry in tree.items()
            if before.get(path) != entry and path not in package
            and (path not in owned or entry[0] not in FILE_MODES)]


def _writable(root, names):
    """Refuse unless each name is a regular file or absent.

    Every name is a file at the top of the repository, so no folder inside it can be a link on the way.
    """
    bad = []
    for name in names:
        try:
            mode = os.lstat(root / name).st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            bad.append(name)
    if bad:
        _refuse('destination_not_regular', ' '.join(bad))


def _write(path, data):
    # A link that appears after _writable looked makes the open fail; its target is not touched.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o666)
    with open(descriptor, 'wb') as stream:
        stream.write(data)


def refresh(root, previous, gate=None, *, trial=False, lists_only=False):
    tag = _previous(root, previous)
    head = core._git(root, 'rev-parse', '--verify', 'HEAD^{commit}').decode().strip()
    tree = core._entries(root, head)
    package, lists, findings, notes = _scope(root, previous, tag, head, tree, gate, writing=True)
    findings.extend(_ancestor(root, (previous, tag), ('HEAD', head)))
    # None for a list that must not exist.
    rebuilt = {name: ''.join(f'{p}\n' for p in sorted(lists[name])).encode() if name in lists else None
               for name in (core.OWN, *LISTS)}
    if not findings:
        core._objects(root, {tree[p][1] for p in package})
        _writable(root, (core.PKG, SOURCE, core.OWN, *LISTS))
    if trial:
        findings.extend(('list-stale', name) for name, data in rebuilt.items()
                        if data != (_control(root, tree, head, name) if name in tree else None))
        return findings, '\n'.join([f'trial at {head}, nothing written', *notes])
    if not findings:
        if not lists_only:
            _write(root / core.PKG, _records(head, tree, package))
            _write(root / SOURCE, f'repo {REPO}\nsha {head}\n'.encode())
        for name, data in rebuilt.items():
            if data is not None:
                _write(root / name, data)
            else:
                (root / name).unlink(missing_ok=True)
    return findings, '\n'.join([f'{"lists rebuilt from" if lists_only else "recorded source"} {head}', *notes])


def _source(root, tree, commit):
    pin = re.fullmatch(rb'repo ([^\n]*)\nsha ([0-9a-f]{40})\n', _control(root, tree, commit, SOURCE))
    if not pin:
        _refuse('source_pin_malformed', f'{SOURCE} at {commit}')
    if pin[1] != REPO.encode():
        _refuse('source_pin_foreign', pin[1].decode(errors='replace'))
    return pin[2].decode()


def check(root, previous, commit, gate=None):
    tag = _previous(root, previous)
    if commit is not None and not core.OID.fullmatch(commit):
        _refuse('commit_invalid', commit)
    commit = core._git(root, 'rev-parse', '--verify', (commit or 'HEAD') + '^{commit}').decode().strip()
    # Keep this refusal: a tag compared with itself has no differences, so any change would pass.
    if commit == tag:
        _refuse('previous_is_commit', previous)
    main = _ref(root, core.MAIN)
    tree = core._entries(root, commit)
    source = _source(root, tree, commit)
    manifest = _control(root, tree, commit, core.PKG)
    recorded = core._package_record(manifest)
    if manifest[4:44].decode() != source:
        _refuse('source_disagrees', f'{core.PKG} and {SOURCE} at {commit}')
    if not _is_commit(root, source):
        _refuse('source_absent', source)
    package, _, findings, notes = _scope(root, previous, tag, commit, tree, gate, writing=False)
    findings.extend(_unowned(root, tag, commit, tree, package))
    for old, new in (((previous, tag), ('commit', commit)), (('source', source), ('commit', commit)),
                     (('source', source), ('origin/main', main)), (('commit', commit), ('origin/main', main))):
        findings.extend(_ancestor(root, old, new))
    origin = core._entries(root, source)
    released = core._package_record(_control(root, core._entries(root, tag), tag, core.PKG)).keys()
    findings.extend(('source-has', path) for path in released - package if path in origin)
    for path in package:
        if path not in origin:
            findings.append(('source-lacks', path))
            continue
        if recorded.get(path) != origin[path][1]:
            findings.append(('record', path))
        if path in tree and tree[path][0] != origin[path][0]:
            findings.append(('mode-after-source', path))
        if path in tree and tree[path][1] != origin[path][1]:
            findings.append(('changed-after-source', path))
    present = package & origin.keys()
    if _records(source, origin, present) != manifest:
        findings.append(('records', core.PKG))
    core._objects(root, {origin[p][1] for p in present})
    return findings, '\n'.join([f'{commit} from source {source}', *notes])


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('refresh', 'check'):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument('--previous', required=True, metavar='TAG')
        command.add_argument('--gate-source', action='append', default=[], type=Path, metavar='DIR')
        if name == 'check':
            command.add_argument('commit', nargs='?', metavar='COMMIT')
        else:
            modes = command.add_mutually_exclusive_group()
            modes.add_argument('--trial', action='store_true')
            modes.add_argument('--lists-only', action='store_true')
    args = parser.parse_args()
    if len(args.gate_source) > 1:
        parser.error('--gate-source is given more than once')
    gate = args.gate_source[0] if args.gate_source else None
    try:
        if args.command == 'refresh':
            findings, done = refresh(ROOT, args.previous, gate, trial=args.trial, lists_only=args.lists_only)
        else:
            findings, done = check(ROOT, args.previous, args.commit, gate)
    except (OSError, core.ProjectionError) as exc:
        print(exc, file=sys.stderr)
        return 2
    for kind, detail in sorted(set(findings)):
        print(kind, detail)
    if findings:
        return 1
    print(f'release source: ok, {done}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
