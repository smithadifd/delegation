#!/usr/bin/env python3
"""Project core ownership, or check an exported checkout without writing or fetching.

Offline authority is one captured export commit, not a proof of how it was
assembled. The exporter supplies independent package and output tuples. With
--source the caller also supplies a trusted core checkout including fetched
main and tags. Run on quiescent checkouts; rerun after concurrent changes.

The two record files, lanes.manifest and delegation-source.pin, are written by
the release pull request, and by one that changes a review-runner member. With
--records-since REV, when git shows both unchanged between REV and HEAD, a
package file may differ from its recorded blob or be gone at HEAD.
Every other finding stays. When either file changed, or REV cannot be read, the
records are compared in full, as they are without the option.

All records are UTF-8 LF with a final newline. The pin has repo/tag/sha,
then tree dir/ headers, then sorted SHA-1/path pairs (one space); comments
and blanks only in its header. Upstream has tree headers then sorted paths.
Package provenance has sha then sorted pairs. Lanes ownership has paths only.
"""
import argparse
from collections.abc import Mapping, Sequence
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import NamedTuple

Triple = tuple[str, str, str]
Files = Mapping[str, tuple[str, bytes]]
Expected = Mapping[str, tuple[str, str]]
PIN, OWN, PKG = 'core-vendor.pin', '.lanes-owned-manifest', 'lanes.manifest'
CONTROLS = {PIN, OWN, PKG}
RECORDS = (PKG, 'delegation-source.pin')
MANIFEST = '.core-manifest'
MAIN = 'refs/remotes/origin/main'
REPO = 'smithadifd/harness-core'
REG, EXE = '100644', '100755'
OID = re.compile('[0-9a-f]{40}')
NUMBER = r'(?:0|[1-9][0-9]*)'
TAG = re.compile(rf'v{NUMBER}\.{NUMBER}\.{NUMBER}(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?')


class ProjectionError(ValueError):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class Pin(NamedTuple):
    tag: str
    sha: str
    trees: list[str]
    blobs: dict[str, str]


def _path(path, label, core=False):
    parts = path.split('/')
    if (any(not re.fullmatch('[A-Za-z0-9._-]+', p) or p in ('.', '..', '__pycache__')
            or p.casefold() == '.git' for p in parts)
            or parts[-1].casefold() in ('.gitignore', '.gitattributes', '.gitmodules')
            or path.endswith('.pyc') or (core and parts[0].casefold() == '.github')):
        raise ProjectionError(2, f'{label}: invalid path {path!r}')


def _paths(paths, label, core=False):
    # Also reject inconsistent spelling of shared directories on folding volumes.
    seen = {}
    for path in paths:
        _path(path, label, core)
        parts = path.split('/')
        for end in range(1, len(parts) + 1):
            prefix = '/'.join(parts[:end])
            directory = end < len(parts)
            key = prefix.casefold()
            if key in seen and (not directory or seen[key] != (prefix, True)):
                raise ProjectionError(2, f'{label}: path collision {path}')
            seen[key] = prefix, directory


def _lines(data, label):
    if not data.endswith(b'\n') or b'\r' in data:
        raise ProjectionError(2, f'{label}: expected LF termination')
    try:
        return data[:-1].decode().split('\n')
    except UnicodeDecodeError as exc:
        raise ProjectionError(2, f'{label}: invalid UTF-8') from exc


def _body(lines, label):
    paths = []
    blobs = {}
    for line in lines:
        path = line
        if label in (PIN, PKG):
            oid, _, path = line.partition(' ')
            if not OID.fullmatch(oid):
                raise ProjectionError(2, f'{label}: invalid blob {line!r}')
            blobs[path] = oid
        if paths and path <= paths[-1]:
            raise ProjectionError(2, f'{label}: duplicate or unsorted path {path}')
        paths.append(path)
    if not paths:
        raise ProjectionError(2, f'{label}: empty body')
    _paths(paths, label, label in (PIN, MANIFEST))
    return blobs if label in (PIN, PKG) else set(paths)


def _core(data, label=PIN):
    lines = _lines(data, label)
    header = []
    trees = []
    for i, line in enumerate(lines):
        if label == PIN:
            if not line or line.startswith('#'):
                continue
            if len(header) < 3:
                header.append(line)
                continue
        if not line.startswith('tree '):
            break
        tree = line[5:]
        if not tree.endswith('/') or any(tree.startswith(t) or t.startswith(tree) for t in trees):
            raise ProjectionError(2, f'{label}: invalid or overlapping tree {tree}')
        _path(tree[:-1], label, True)
        trees.append(tree)
    else:
        raise ProjectionError(2, f'{label}: missing body')
    entries = _body(lines[i:], label)
    for tree in trees:
        if not any(p.startswith(tree) for p in entries):
            raise ProjectionError(2, f'{label}: empty tree {tree}')
    if label == MANIFEST:
        return trees, entries
    repo, tag, sha = header
    if (repo != 'repo ' + REPO or not re.fullmatch('tag ' + TAG.pattern, tag)
            or not re.fullmatch('sha ' + OID.pattern, sha)):
        raise ProjectionError(2, f'{PIN}: invalid repo/tag/sha header')
    return Pin(tag[4:], sha[4:], trees, entries)


def _package_record(data):
    lines = _lines(data, PKG)
    if not re.fullmatch('sha ' + OID.pattern, lines[0]):
        raise ProjectionError(2, f'{PKG}: invalid sha')
    return _body(lines[1:], PKG)


def _inventory(triples, label):
    result = {}
    for path, mode, oid in triples:
        if path in result or mode not in (REG, EXE) or not OID.fullmatch(oid):
            raise ProjectionError(2, f'{label}: duplicate or invalid path tuple {path}')
        result[path] = mode, oid
    _paths(result, label)
    return result


def _package(package):
    result = _inventory(package, PKG)
    if not result or CONTROLS.intersection(result):
        raise ProjectionError(2, f'{PKG}: empty package or reserved path')
    return result


def _complete(trees, paths, selected):
    omitted = paths - selected
    return [tree for tree in trees if not any(p.startswith(tree) for p in omitted)]


def _git(root, *args, stdin=None, allow_one=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_NO_REPLACE_OBJECTS='1', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ALLOW_PROTOCOL='', LC_ALL='C', GIT_GRAFT_FILE=os.devnull)
    # Replace refs, grafts and a commit-graph file can each claim parents that a commit does not name.
    options = ('--no-lazy-fetch', '--no-replace-objects', '-c', 'core.commitGraph=false',
               '-c', 'advice.graftFileDeprecated=false')
    try:
        proc = subprocess.run(['git', *options, *args], cwd=root, input=stdin, capture_output=True, env=env)
    except OSError as exc:
        raise ProjectionError(2, f'git {root}: {exc}') from exc
    if allow_one and proc.returncode == 1:
        return None
    if proc.returncode:
        raise ProjectionError(2, f'git {args} at {root}: {proc.stderr.decode(errors="replace").strip()}')
    return proc.stdout


def _top(root):
    if os.fsdecode(_git(root, 'rev-parse', '--show-toplevel')[:-1]) != str(root.resolve()):
        raise ProjectionError(2, f'not repository root: {root}')


def _entries(root, sha=None):
    raw = (_git(root, 'ls-tree', '-rz', '--full-tree', sha) if sha else
           _git(root, 'ls-files', '--stage', '-z'))
    result = {}
    for record in raw.split(b'\0'):
        if not record:
            continue
        meta, _, name = record.partition(b'\t')
        path = os.fsdecode(name)
        mode, second, third = meta.decode('ascii').split()
        if path in result or (not sha and third != '0'):
            raise ProjectionError(2, f'ambiguous git entry {path}')
        result[path] = mode, third if sha else second
    return result


def _objects(root, ids):
    # ls-tree alone also succeeds for a partial clone missing its blobs.
    request = ''.join(oid + '\n' for oid in ids).encode()
    output = _git(root, 'cat-file', '--batch-check=%(objectname) %(objecttype)', stdin=request)
    for oid, line in zip(request.splitlines(), output.splitlines(), strict=True):
        if line != oid + b' blob':
            raise ProjectionError(2, f'unavailable blob: {oid.decode()}')


def _source(root, pin, package=None):
    """Compare the full pin for generation, or its exact projection for verification."""
    _top(root)
    if _git(root, 'cat-file', '-t', pin.sha) != b'commit\n':
        raise ProjectionError(2, f'not a commit: {pin.sha}')
    tree = _entries(root, pin.sha)
    if MANIFEST not in tree or tree[MANIFEST][0] != REG:
        raise ProjectionError(2, f'{MANIFEST}: missing or invalid mode')
    trees, paths = _core(_git(root, 'cat-file', 'blob', tree[MANIFEST][1]), MANIFEST)
    selected = paths if package is None else paths.intersection(package)
    findings = [('core', p) for p in selected.symmetric_difference(pin.blobs)]
    for p in selected:
        if tree.get(p) != (REG, pin.blobs.get(p)):
            findings.append(('upstream', p))
    _objects(root, {tree[p][1] for p in selected if p in tree and tree[p][0] == REG})
    complete = _complete(trees, paths, selected)
    findings.extend(('tree', t) for t in set(complete).symmetric_difference(pin.trees))
    for p in tree:
        if p.startswith(tuple(complete)) and p not in selected:
            findings.append(('unlisted', p))
    tag = 'refs/tags/' + pin.tag
    # Capture both exact ref names before peeling. Revision DWIM can also
    # find a branch literally named refs/tags/... if the tag is missing.
    records = _git(root, 'for-each-ref', '--format=%(refname) %(objectname)', tag, MAIN)
    refs = dict(line.split(' ') for line in records.decode().splitlines())
    for ref in (tag, MAIN):
        resolved = ref in refs and _git(root, 'rev-parse', '--verify', refs[ref] + '^{commit}')
        if ref == tag:
            if resolved != (pin.sha + '\n').encode():
                findings.append(('tag', tag))
        elif not resolved or _git(root, 'merge-base', '--is-ancestor', pin.sha, resolved.decode().strip(),
                                  allow_one=True) is None:
            findings.append(('main', MAIN))
    return findings


def project_ownership(package: Sequence[Triple], source_pin: bytes, repository_modes: Mapping[str, str],
                      *, core_source: Path | None = None) -> dict[str, bytes]:
    pkg = _package(package)
    _paths([*pkg, *repository_modes, PKG], 'output')
    if (any(repository_modes.get(p) != REG for p in (PIN, OWN))
            or any(m not in (REG, EXE) for m in repository_modes.values())):
        raise ProjectionError(2, 'repository modes or generated controls invalid')
    pin = _core(source_pin)
    if core_source is not None:
        findings = _source(core_source, pin)
        if findings:
            raise ProjectionError(1, f'{PIN}: {sorted(findings)}')
    selected = pkg.keys() & pin.blobs.keys()
    if not selected:
        raise ProjectionError(1, f'{PIN}: no selected core paths')
    for p in selected:
        if pkg[p] != (REG, pin.blobs[p]):
            raise ProjectionError(1, f'core tuple mismatch: {p}')
    trees = _complete(pin.trees, pin.blobs.keys(), selected)
    owned = (pkg.keys() - selected) | repository_modes.keys() | {PKG}
    for p in owned:
        if p.startswith(tuple(trees)):
            raise ProjectionError(1, f'lanes path inside core tree: {p}')
    header = f'repo {REPO}\ntag {pin.tag}\nsha {pin.sha}\n'
    header += ''.join(f'tree {t}\n' for t in trees)
    body = ''.join(f'{pin.blobs[p]} {p}\n' for p in sorted(selected))
    return {PIN: (header + body).encode(), OWN: ''.join(p + '\n' for p in sorted(owned)).encode()}


def _blob(data):
    digest = hashlib.sha1(b'blob %d\0' % len(data))
    digest.update(data)
    return digest.hexdigest()


def _drift(actual, expected):
    findings = [('missing', p) for p in expected.keys() - actual.keys()]
    findings.extend(('extra', p) for p in actual.keys() - expected.keys())
    for p in actual.keys() & expected.keys():
        if actual[p][0] != expected[p][0]:
            findings.append(('mode', p))
        if actual[p][1] != expected[p][1]:
            findings.append(('changed', p))
    return findings


def verify_ownership(files: Files, *, expected: Expected, package: Sequence[Triple],
                     core_source: Path | None = None, compare_records: bool = True) -> list[tuple[str, str]]:
    pkg = _package(package)
    baseline = _inventory(((p, *entry) for p, entry in expected.items()), 'expected')
    actual = _inventory(((p, mode, _blob(data)) for p, (mode, data) in files.items()), 'files')
    for p in CONTROLS:
        if p not in files:
            raise ProjectionError(2, f'missing control {p}')
    pin = _core(files[PIN][1])
    owned = _body(_lines(files[OWN][1], OWN), OWN)
    provenance = _package_record(files[PKG][1])
    findings = _drift(actual, baseline)
    findings.extend(('mode', p) for p in CONTROLS if actual[p][0] != REG)
    findings.extend(('double', p) for p in owned.intersection(pin.blobs))
    union = owned.union(pin.blobs)
    findings.extend(('unowned', p) for p in baseline.keys() - union)
    findings.extend(('unexpected', p) for p in union - baseline.keys())
    # Without this comparison, _drift still refuses bytes that differ from the commit.
    for p in pkg.keys() | provenance.keys() if compare_records else ():
        if p not in pkg or pkg[p] != actual.get(p) or provenance.get(p) != pkg[p][1]:
            findings.append(('package', p))
    for p, oid in pin.blobs.items():
        if p not in pkg or actual.get(p) != (REG, oid):
            findings.append(('pin', p))
    findings.extend(('tree', p) for p in owned if p.startswith(tuple(pin.trees)))
    if core_source is not None:
        findings.extend(_source(core_source, pin, pkg))
    return sorted(set(findings))


def _disk(root):
    def unreadable(error):
        raise error

    files = {}
    for directory, dirs, names, fd in os.fwalk(root, onerror=unreadable):
        base = Path(directory).relative_to(root)
        if not base.parts:
            for group in (dirs, names):
                if '.git' in group:
                    group.remove('.git')
        for name in dirs + names:
            path = str(base / name)
            if name.casefold() == '.git':
                raise ProjectionError(2, f'nested git administration {path}')
            mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
            if stat.S_ISDIR(mode):
                continue
            if not stat.S_ISREG(mode):
                raise ProjectionError(2, f'not a regular file: {path}')
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as f:
                files[path] = (EXE if mode & 0o111 else REG, f.read())
    return files


def _records_unchanged(root, rev, sha):
    """Return whether git shows both record files the same at REV and SHA; False when it cannot tell."""
    try:
        since = _git(root, 'rev-parse', '--verify', '--end-of-options', rev + '^{commit}').decode().strip()
        old, new = (_git(root, 'ls-tree', '-z', '--full-tree', commit, '--', *RECORDS) for commit in (since, sha))
    except ProjectionError:
        return False
    return old == new


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--records-since', metavar='REV')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        _top(root)
        sha = _git(root, 'rev-parse', '--verify', 'HEAD^{commit}').decode().strip()
        expected = _entries(root, sha)
        index = _inventory(((p, *v) for p, v in _entries(root).items()), 'index')
        if PKG not in expected:
            raise ProjectionError(2, f'missing {PKG} at {sha}')
        _objects(root, {oid for _, oid in expected.values()})
        members = _package_record(_git(root, 'cat-file', 'blob', expected[PKG][1]))
        package = [(p, expected[p][0], oid) for p, oid in members.items() if p in expected]
        findings = _drift(index, expected)
        unchanged = args.records_since is not None and _records_unchanged(root, args.records_since, sha)
        findings.extend(verify_ownership(_disk(root), expected=expected, package=package, core_source=args.source,
                                         compare_records=not unchanged))
    except (OSError, ProjectionError) as exc:
        print(exc, file=sys.stderr)
        return 2
    for kind, path in sorted(set(findings)):
        print(kind, path)
    if findings:
        return 1
    print('lanes ownership: ok')
    return 0


if __name__ == '__main__':
    sys.exit(main())
