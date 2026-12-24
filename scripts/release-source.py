#!/usr/bin/env python3
"""Rebuild the package records from a commit, or check a commit before tagging it.

    release-source.py refresh --previous TAG
    release-source.py check --previous TAG [COMMIT]

The recorded source S is a commit of this repository. lanes.manifest holds
`sha S` and one `blob path` line per package file; delegation-source.pin holds
exactly `repo smithadifd/delegation` and `sha S`, both lines LF ended.

refresh writes both files with S = HEAD. check passes a COMMIT (40 hex digits,
HEAD when absent) only when both files name the same S, S is an ancestor of
COMMIT, both are on origin/main, the records rebuilt from S equal lanes.manifest
byte for byte, and no package blob or mode differs between S and COMMIT.

TAG is the last checked release. Its own lists say which files are the package:
the paths, modes, executable lists and the core, review-gate and job-host pins
must equal TAG's. A file that one of those three pins names at TAG must not be
added, changed or removed here, in the package or not, whatever any other list
says. Any other changed package file must be a lanes or loop-seats member at
TAG, or be named by the ownership list of COMMIT (of HEAD for refresh). check
also refuses any other file added or changed since TAG unless it is a regular
file that the same list names.

Everything is read from committed objects, never the working tree or the index.
Nothing is fetched: fetch origin first. An origin/main that is behind can only
refuse. Outside the package, refresh looks only at files that a pin names.

Exit 0 means done or verified, 1 means findings (one `kind detail` line each),
and 2 means refused or unverifiable. refresh writes nothing unless it exits 0,
or a write fails; run it again then, since each run replaces both files. It
refuses before either write when one of the two is a link or no regular file.
"""
import argparse
import importlib.util
import os
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = 'delegation-source.pin'
REPO = 'smithadifd/delegation'
REQUIRED = ('.lanes-manifest', '.lanes-executables')
MEMBERS = ('.lanes-manifest', '.loop-seats-manifest')
LISTS = (*MEMBERS, '.lanes-executables', '.loop-seats-executables')
# Pin file: its repository, and the folder here that its paths are relative to.
VENDORS = {
    'review-gate-vendor.pin': ('smithadifd/review-gate', 'skills/_lib/review_gate/'),
    'job-host-vendor.pin': ('smithadifd/job-host', ''),
}


def _load():
    # A bytecode cache here would be an unowned file to the ownership check.
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('check_lanes_core', ROOT / 'scripts/check-lanes-core.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core = _load()


def _refuse(reason, detail):
    raise core.ProjectionError(2, f'{reason}: {detail}')


def _ref(root, name):
    # The exact ref only: rev-parse alone would also accept a branch of this name.
    records = core._git(root, 'for-each-ref', '--format=%(refname) %(objectname)', name).decode()
    refs = dict(line.split(' ') for line in records.splitlines())
    if name not in refs:
        _refuse('ref_missing', name)
    return core._git(root, 'rev-parse', '--verify', refs[name] + '^{commit}').decode().strip()


def _previous(root, name):
    core._top(root)
    if core._git(root, 'rev-parse', '--is-shallow-repository') != b'false\n':
        _refuse('shallow_clone', 'fetch the full history first')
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


def _pinned(root, tree, sha):
    """Return every path that a pin at SHA names; those files change in their own repository.

    The core pin has its own parser. The other two are comments and blank lines,
    then `repo`, `tag` and `sha` in that order, then sorted `blob path` lines.
    """
    named = set(core._core(_control(root, tree, sha, core.PIN)).blobs)
    for pin, (repo, folder) in VENDORS.items():
        text = '\n'.join(core._lines(_control(root, tree, sha, pin), pin)) + '\n'
        body = re.fullmatch(rf'(?:(?:#.*)?\n)*repo {re.escape(repo)}\ntag {core.TAG.pattern}\nsha {core.OID.pattern}\n'
                            rf'((?:{core.OID.pattern} \S+\n)+)', text)
        if not body:
            _refuse('pin_malformed', f'{pin} at {sha}')
        named.update(folder + path for path in core._body([line[41:] for line in body[1].split('\n')[:-1]], pin))
    return named


def _names(before, after):
    return [('removed', p) for p in before - after] + [('added', p) for p in after - before]


def _records(sha, tree, paths):
    return (f'sha {sha}\n' + ''.join(f'{tree[p][1]} {p}\n' for p in sorted(paths))).encode()


def _scope(root, tag, commit, tree):
    """Return TAG's package paths and every way COMMIT leaves TAG's package."""
    before = core._entries(root, tag)
    package = core._package_record(_control(root, before, tag, core.PKG)).keys()
    findings = _names(package, core._package_record(_control(root, tree, commit, core.PKG)).keys())
    for path in REQUIRED:
        _control(root, before, tag, path)
    for path in (core.PIN, *VENDORS, *LISTS):
        if before.get(path) != tree.get(path):
            findings.append(('control', path))
            if path in LISTS:
                findings.extend(_names(_listed(root, before, tag, path), _listed(root, tree, commit, path)))
    # Pins and members come from TAG, so that a commit cannot free a file by editing a list.
    pinned = _pinned(root, before, tag)
    members = set().union(*(_listed(root, before, tag, path) for path in MEMBERS))
    owned = _owned(root, tree, commit)
    for path in package:
        old, new = before.get(path), tree.get(path)
        if old is None or new is None:
            findings.append(('removed', path))
            continue
        if old[0] != new[0]:
            findings.append(('mode', path))
        if old[1] != new[1]:
            if path in pinned:
                findings.append(('pinned', path))
            elif path not in members and path not in owned:
                findings.append(('not-owned', path))
    findings.extend(('pinned', path) for path in pinned - package if before.get(path) != tree.get(path))
    return package, findings


def _unowned(root, tag, commit, tree, package):
    """Name every file outside the package that differs from TAG's and that COMMIT does not own."""
    before = core._entries(root, tag)
    owned = _owned(root, tree, commit)
    return [('unowned', path) for path, entry in tree.items()
            if before.get(path) != entry and path not in package
            and (path not in owned or entry[0] not in (core.REG, core.EXE))]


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


def refresh(root, previous):
    tag = _previous(root, previous)
    head = core._git(root, 'rev-parse', '--verify', 'HEAD^{commit}').decode().strip()
    tree = core._entries(root, head)
    package, findings = _scope(root, tag, head, tree)
    findings.extend(_ancestor(root, (previous, tag), ('HEAD', head)))
    if not findings:
        core._objects(root, {tree[p][1] for p in package})
        _writable(root, (core.PKG, SOURCE))
        _write(root / core.PKG, _records(head, tree, package))
        _write(root / SOURCE, f'repo {REPO}\nsha {head}\n'.encode())
    return findings, f'recorded source {head}'


def _source(root, tree, commit):
    pin = re.fullmatch(rb'repo ([^\n]*)\nsha ([0-9a-f]{40})\n', _control(root, tree, commit, SOURCE))
    if not pin:
        _refuse('source_pin_malformed', f'{SOURCE} at {commit}')
    if pin[1] != REPO.encode():
        _refuse('source_pin_foreign', pin[1].decode(errors='replace'))
    return pin[2].decode()


def check(root, previous, commit):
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
    # An unknown id is reported as missing on stdout, with exit 0.
    if core._git(root, 'cat-file', '--batch-check=%(objecttype)', stdin=source.encode() + b'\n') != b'commit\n':
        _refuse('source_absent', source)
    package, findings = _scope(root, tag, commit, tree)
    findings.extend(_unowned(root, tag, commit, tree, package))
    for old, new in (((previous, tag), ('commit', commit)), (('source', source), ('commit', commit)),
                     (('source', source), ('origin/main', main)), (('commit', commit), ('origin/main', main))):
        findings.extend(_ancestor(root, old, new))
    origin = core._entries(root, source)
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
    return findings, f'{commit} from source {source}'


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('refresh', 'check'):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument('--previous', required=True, metavar='TAG')
        if name == 'check':
            command.add_argument('commit', nargs='?', metavar='COMMIT')
    args = parser.parse_args()
    try:
        if args.command == 'refresh':
            findings, done = refresh(ROOT, args.previous)
        else:
            findings, done = check(ROOT, args.previous, args.commit)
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
