#!/usr/bin/env python3
"""Check loop-seats-vendor.pin offline, against a local checkout or from both release tags."""
from __future__ import annotations

import argparse
import os
import runpy
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PREFIX = 'loop-seats vendor:'
URL = 'https://github.com/smithadifd/delegation.git'


def verify_source(parts, result, source, check):
    # The mapping records the original toolkit extraction, not the latest
    # upstream payload. Authenticate each against its own repository.
    origins = {}
    for entry in result.parts[parts.JOINT]['mapping']:
        commit, path = entry['source_commit'], entry['source_path']
        if commit not in origins:
            if check.resolve_commit(REPO_ROOT, commit) != commit:
                raise check.CheckError(f'mapping_provenance: {commit}')
            origins[commit] = check._ls_tree(REPO_ROOT, commit)
        if origins[commit].get(path) != (entry['source_mode'], 'blob', entry['source_blob']):
            raise check.CheckError(f'mapping_provenance: {commit}:{path}')
    refs = set()
    for items in ([r['evidence'] for r in result.records.values()] +
                  [p['compatibility_evidence'] for p in result.pairs]):
        for item in items:
            ref = item['ref']
            refs.add((ref['commit'], ref['path'], ref['blob']))
    for commit, path, blob in sorted(refs):
        spec = f'{commit}:{path}'
        if (check._run_git(['cat-file', '-e', spec], source).returncode != 0
                or check._git(['cat-file', '-t', spec], source) != b'blob\n'
                or check._git(['rev-parse', '--verify', spec], source).strip() != blob.encode()):
            raise check.CheckError(f'evidence_blob: {spec}')


def resolve_inputs(parts, root):
    view = parts.IndexView(root)
    parts.read(view, parts.NAMES[parts.JOINT][0], 'loop_seats_pin')
    return parts.resolve(view)


def vendor_check(parts, *, resolved=None, peer_source=None):
    check = parts.engine(parts.JOINT)
    parse = check.parse_core_manifest
    reserved = check.check_reserved
    source_drift = check.source_drift
    result = resolved

    def read_pin(root):
        nonlocal result
        try:
            if resolved is None:
                result = resolve_inputs(parts, root)
            return result.pins[parts.JOINT]
        except (OSError, ValueError, parts.core.CheckError) as exc:
            raise check.PinError(str(exc)) from exc

    def leaf_manifest(data):
        trees, paths = parse(data)
        if trees:
            raise ValueError(f'tree_manifest: {trees[0]}')
        return trees, paths

    def source_check(source, pin):
        joint = check.SETTINGS.pin_name
        try:
            drift = source_drift(source, pin)
            if drift:
                return [(kind, f'{joint}: {detail}') for kind, detail in drift]
            verify_source(parts, result, source, check)
        except check.CheckError as exc:
            raise check.CheckError(f'{joint}: {exc}') from exc
        peer = parts.lanes.vendor_check()
        label = f'peer_source: {peer.SETTINGS.pin_name}'
        try:
            problems = peer.source_drift(peer_source if peer_source is not None else source,
                                         result.pins[parts.LANES])
        except peer.CheckError as exc:
            raise check.CheckError(f'{label}: {exc}') from exc
        drift.extend((kind, f'{label}: {detail}') for kind, detail in problems)
        return drift

    check.read_pin = read_pin
    check.parse_core_manifest = leaf_manifest
    check.check_reserved = lambda paths: reserved(p for p in paths if p != check.SETTINGS.executables)
    check.source_drift = source_check
    return check


def fetch_pin(core, directory, pin, filename, *, peer=False):
    tag = f'refs/tags/{pin.tag}'
    fetch = ['-C', str(directory), 'fetch', '--no-tags', URL]
    for stage, args in (
        ('init', ['init', '-q', str(directory)]),
        ('main', [*fetch, f'refs/heads/main:{core.CORE_MAIN_REF}']),
        ('tag', [*fetch, f'{tag}:{tag}']),
    ):
        try:
            core._git(args, directory.parent)
        except core.CheckError as exc:
            prefix = 'peer_source: ' if peer else ''
            raise core.CheckError(f'{prefix}source_fetch: {filename}: {stage}: {exc}') from exc


def fetch_source(parts, required_tree):
    result = resolve_inputs(parts, REPO_ROOT)
    peer = result.pins[parts.LANES]
    with tempfile.TemporaryDirectory(dir=os.environ.get('RUNNER_TEMP')) as tmp:
        parent = Path(tmp).resolve()
        joint, lanes = parent / 'joint', parent / 'lanes'
        fetch_pin(parts.core, joint, result.pins[parts.JOINT], parts.NAMES[parts.JOINT][0])
        fetch_pin(parts.core, lanes, peer, parts.lanes.PIN_NAME, peer=True)
        check = vendor_check(parts, resolved=result, peer_source=lanes)
        status = check.run(joint, required_tree)
    if status == 0:
        print(f'{PREFIX} ok: {parts.lanes.PIN_NAME} ({peer.repo}@{peer.sha} tag {peer.tag})')
    return status


def main(argv=None):
    scripts = REPO_ROOT / 'scripts'
    try:
        load_private = runpy.run_path(str(scripts / 'check-lanes-vendor.py'))['load_private']
        parts = load_private('_joint_parts', scripts / 'part_resolver.py')
        parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
        source = parser.add_mutually_exclusive_group()
        source.add_argument('--source', type=Path, help='local delegation checkout containing both tags')
        source.add_argument('--fetch-source', action='store_true', help='fetch each pinned release separately')
        parser.add_argument('--require-tree', help='require this exact owned tree')
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    except (ImportError, OSError, SyntaxError, ValueError, AttributeError, KeyError) as exc:
        print(f'{PREFIX} refused: resolver_missing: {exc}', file=sys.stderr)
        return 2
    try:
        if args.fetch_source:
            return fetch_source(parts, args.require_tree)
        return vendor_check(parts).run(args.source, args.require_tree)
    except (OSError, ValueError, parts.core.CheckError) as exc:
        print(f'{PREFIX} ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
