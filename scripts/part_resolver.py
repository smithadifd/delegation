"""Interpret toolkit vendoring controls over one consumer tree, without fetching.

The index view reads regular worktree files named by the index. Object views
read only the captured commit's blobs; proposed trees supply their own bytes.
The executable-list and pin grammars belong to the vendor engines. Workflow
execution and collection completeness are separate from admission.
"""
from __future__ import annotations

import json
import re
import runpy
import stat
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / 'scripts'
LANES = 'lanes'
JOINT = 'loop-seats'
PARTS = 'vendor-parts.json'
STATE = 'scripts/ci/part-suite-state.json'
INVENTORIES = ('scripts/ci/suite-inventory.txt', '.github/skills-suite-inventory.txt')
OWNERS = ('loop', 'seats')
REQUIRED = {'collection-list', 'public-execution', 'drift-offline', 'drift-source', 'case-map'}
KINDS = REQUIRED | {'compat-integration', 'bootstrap'}
TEST = re.compile(r'(?:^|/)test[-_][\w.-]*\.(?:sh|py)$')


class Refusal(ValueError):
    def __init__(self, rule, detail):
        self.rule = rule
        super().__init__(f'{rule}: {detail}')


def require(condition, rule, detail):
    if not condition:
        raise Refusal(rule, detail)


# Only the checker's own engines execute, never code in the tree being read.
_load = runpy.run_path(str(SCRIPTS / 'check-lanes-vendor.py'))['load_private']
lanes = _load('_parts_lanes', SCRIPTS / 'check-lanes-vendor.py')
layers, core = lanes.load_engines()
gate = _load('_parts_gate', SCRIPTS / 'check-review-gate-vendor.py')
gate_reader = gate.vendor_check()
_grammar = SCRIPTS / 'ci/suite_exemptions.py'
if _grammar.resolve() != _grammar:
    raise ImportError(f'invalid inventory reader: {_grammar}')
exemptions = gate.load_source_module('_parts_exemptions', _grammar)
NAMES = {
    LANES: (lanes.PIN_NAME, lanes.MANIFEST, lanes.EXECUTABLES),
    JOINT: ('loop-seats-vendor.pin', '.loop-seats-manifest', '.loop-seats-executables'),
}
CONTROLS = (core.JOB_HOST_GATES | core.LANES_GATES | core.JOINT_GATES |
            {lanes.CORE_PIN, '.core-manifest', gate.PIN_NAME, 'layers.json',
             'scripts/check-core-vendor.py', 'scripts/vendor-core.py', 'scripts/core-manifest.py',
             'scripts/check-layers.py', 'scripts/check-review-gate-vendor.py',
             'scripts/check-ledger-vendor.py', *INVENTORIES})


class TreeView(Protocol):
    def tracked(self) -> set[str]: ...
    def present(self, path: str) -> bool: ...
    def read(self, path: str) -> bytes: ...


class IndexView:
    def __init__(self, root):
        self.root = Path(root)
        core._require_top(self.root)
        self.entries = core._index_entries(self.root)

    def tracked(self):
        return set(self.entries)

    def present(self, path):
        return path in self.entries or core._lstat(self.root, path) is not None

    def read(self, path):
        entries = self.entries.get(path, [])
        if (len(entries) != 1 or entries[0][1] != '0' or entries[0][0] not in core.REGULAR_MODES
                or core._symlinked_prefix(self.root, path)
                or not stat.S_ISREG((self.root / path).lstat().st_mode)):
            raise OSError(f'not a tracked regular file: {path}')
        return (self.root / path).read_bytes()


class GitObjectView:
    def __init__(self, root, commit):
        self.root = Path(root)
        self.commit = core.resolve_commit(self.root, commit)
        require(self.commit, 'tree_unreadable', commit)
        self.entries = core._ls_tree(self.root, self.commit)

    @classmethod
    def from_listing(cls, root, entries):
        """Use the blob IDs the vendor reader already captured at its HEAD."""
        view = cls.__new__(cls)
        view.root = Path(root)
        view.entries = entries
        return view

    def tracked(self):
        return set(self.entries)

    def present(self, path):
        return path in self.entries

    def read(self, path):
        entry = self.entries.get(path)
        if not entry or entry[1] != 'blob' or entry[0] not in core.REGULAR_MODES:
            raise OSError(f'not a regular blob: {path}')
        return core._git(['cat-file', 'blob', entry[2]], self.root)


class DictView:
    def __init__(self, files: dict[str, bytes]):
        self.files = files

    def tracked(self):
        return set(self.files)

    def present(self, path):
        return path in self.files

    def read(self, path):
        data = self.files.get(path)
        if not isinstance(data, bytes):
            raise OSError(f'not a regular file: {path}')
        return data


def read(view, path, rule='input_missing'):
    try:
        return view.read(path)
    except (OSError, core.CheckError) as exc:
        raise Refusal(rule, f'{path}: {exc}') from exc


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'schema', f'duplicate key {key}')
        result[key] = value
    return result


def document(view, path):
    try:
        return json.loads(read(view, path).decode('utf-8'), object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise Refusal('schema', f'{path}: {exc}') from exc


def fields(obj, keys, label):
    require(isinstance(obj, dict) and obj.keys() == set(keys.split()), 'schema', label)


def array(items, label):
    require(isinstance(items, list), 'schema', label)
    return items


def path_ok(path):
    return (isinstance(path, str) and exemptions.normalized_rel(path)
            and '.git' not in path.casefold().split('/'))


def oid(value):
    return isinstance(value, str) and core._SHA.fullmatch(value) is not None


def by_path(items, keys, label, key='path'):
    result = {}
    for entry in array(items, label):
        fields(entry, keys, label)
        path = entry[key]
        require(path_ok(path), 'schema', label)
        require(path not in result, 'duplicate_path', path)
        result[path] = entry
    return result


def drift(value, name):
    fields(value, 'workflow job job_keys offline source', name)
    step = name + '-vendor-'
    require(value['workflow'] == 'skills' and value['job'] == 'lint' and
            value['job_keys'] == ['name', 'outputs', 'runs-on', 'steps', 'timeout-minutes'], 'drift', name)
    require(value['offline'] == {'id': step + 'offline', 'if': '${{ !cancelled() }}',
            'run': f'python3 -B scripts/check-{name}-vendor.py'}, 'drift', name)
    source = value['source']
    fields(source, 'id if env run', name)
    require(source['id'] == step + 'source' and source['if'] == '${{ !cancelled() }}' and
            source['env'] == {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                              'GIT_TERMINAL_PROMPT': '0'}, 'drift', name)
    run = source['run']
    if name == JOINT:
        require(run == 'python3 -B scripts/check-loop-seats-vendor.py --fetch-source\n', 'drift', name)
    else:
        require(isinstance(run, str) and run.endswith('python3 -B scripts/check-lanes-vendor.py --source "$src"\n'),
                'drift', name)


def descriptors(view):
    doc = document(view, PARTS)
    fields(doc, 'version parts release_groups', PARTS)
    parts = doc['parts']
    require(isinstance(parts, dict) and parts.keys() == NAMES.keys(), 'descriptor_id', PARTS)
    for name, part in parts.items():
        keys = 'vendored repo release_group pin manifest executables selector drift suites suite_state'
        fields(part, keys + (' mapping toolkit_support' if name == JOINT else ''), name)
        selector = ({'kind': 'tracked-part-minus-core', 'owners': [LANES]} if name == LANES
                    else {'kind': 'export-manifest', 'owners': list(OWNERS)})
        require(part['vendored'] == name and part['repo'] == lanes.PIN_REPO and
                part['release_group'] == 'delegation' and part['suite_state'] == STATE and
                (part['pin'], part['manifest'], part['executables']) == NAMES[name] and
                part['selector'] == selector, 'descriptor_literal', name)
        drift(part['drift'], name)
        array(part['suites'], name)
    fields(doc['release_groups'], 'delegation', 'release_groups')
    group = doc['release_groups']['delegation']
    fields(group, 'pairs', 'delegation')
    state = document(view, STATE)
    fields(state, 'version records', STATE)
    for version in (doc['version'], state['version']):
        require(type(version) is int and version == 1, 'version', version)
    return parts, array(group['pairs'], 'pairs'), array(state['records'], 'records')


def peer_pins(view):
    result = {}
    for path, repo in ((lanes.CORE_PIN, lanes.CORE_REPO), (lanes.PIN_NAME, lanes.PIN_REPO),
                       (gate.PIN_NAME, gate.PIN_REPO)):
        parser = gate_reader.parse_pin if path == gate.PIN_NAME else core.parse_pin
        try:
            result[path] = parser(read(view, path, 'peer_pin'))
        except (core.PinError, gate_reader.PinError) as exc:
            raise Refusal('peer_pin', f'{path}: {exc}') from exc
        require(result[path].repo == repo, 'peer_pin', path)
    require(not result[lanes.PIN_NAME].trees, 'peer_pin', lanes.PIN_NAME)
    return result[lanes.CORE_PIN], result[lanes.PIN_NAME], result[gate.PIN_NAME]


def inventory_rows(view):
    rows = set()
    for path in INVENTORIES:
        _, _, found, problems = exemptions.parse_states(read(view, path).decode('utf-8'))
        require(not problems, 'inventory', problems)
        rows.update(found)
    return rows


def joint_pin(view, part, tags, records, pairs, lanes_pin):
    pin, manifest, executable = NAMES[JOINT]
    mapping = array(part['mapping'], 'mapping')
    support = array(part['toolkit_support'], 'toolkit_support')
    if not view.present(pin):
        require(not tags, 'stray_tags', sorted(tags))
        require(not view.present(executable) and not view.present(manifest), 'partial_controls', pin)
        require(not mapping, 'mapping_without_pin', pin)
        require(not support and not part['suites'], 'stray_joint_state', pin)
        require(not any(isinstance(r, dict) and r.get('descriptor') == JOINT for r in records),
                'stray_record', STATE)
        require(not pairs, 'stray_pair', PARTS)
        require(inventory_rows(view) <= lanes_pin.manifest.keys(), 'stray_rows', pin)
        return None
    # The manifest belongs to the upstream checkout, not the consumer.
    require(view.present(executable) and not view.present(manifest) and mapping, 'partial_controls', pin)
    try:
        result = core.parse_pin(read(view, pin, 'loop_seats_pin'))
    except core.PinError as exc:
        raise Refusal('loop_seats_pin', str(exc)) from exc
    require(result.repo == lanes.PIN_REPO, 'loop_seats_repo', result.repo)
    require(not result.trees, 'tree_manifest', pin)
    return result


def folded(path):
    return unicodedata.normalize('NFC', path).casefold()


class Claims:
    """Prefix index: a file cannot be another authority's directory or file."""
    def __init__(self):
        self.files = {}
        self.directories = set()

    def add(self, path):
        key = folded(path)
        require(key not in self.files, 'ownership_collision', path)
        require(key not in self.directories, 'ownership_collision', path)
        parent = key.rpartition('/')[0]
        while parent:
            require(parent not in self.files, 'ownership_collision', path)
            self.directories.add(parent)
            parent = parent.rpartition('/')[0]
        self.files[key] = path


def selection(view, parts, pins, core_pin, gate_pin, assigned, tags):
    joint = parts[JOINT]
    mapping = by_path(joint['mapping'], 'source_commit source_path source_blob source_mode '
                      'destination destination_mode owner', 'mapping', 'destination')
    support = by_path(joint['toolkit_support'], 'path owner', 'toolkit_support')
    for path, entry in mapping.items():
        require(oid(entry['source_commit']) and oid(entry['source_blob']) and path_ok(entry['source_path'])
                and entry['source_mode'] in core.REGULAR_MODES and entry['destination_mode'] in core.REGULAR_MODES
                and entry['owner'] in OWNERS, 'mapping', path)
    claims = Claims()
    trees = tuple(folded(t) + '/' for t in core_pin.trees)
    for path in core_pin.manifest:
        claims.add(path)
    gate_paths = dict.fromkeys(f'{gate.VENDORED}/{path}' for path in gate_pin.manifest)
    for group in (gate_paths, sorted(CONTROLS), sorted(pins[LANES].manifest.keys() - {lanes.EXECUTABLES}),
                  support, mapping):
        for path in group:
            require(not (folded(path) + '/').startswith(trees), 'ownership_collision', path)
            claims.add(path)
    own = lanes.Ownership(layers, assigned, {p.casefold() for p in core_pin.manifest},
                          tuple(t.casefold() for t in core_pin.trees))
    expected = {path for path, part in assigned.items() if part == LANES and not own.overlaps(path)}
    expected.add(lanes.EXECUTABLES)
    require(expected == pins[LANES].manifest.keys(), 'lanes_membership', lanes.PIN_NAME)
    if JOINT in pins:
        expected = set(mapping) | {joint['executables']}
        require(expected == pins[JOINT].manifest.keys(), 'pin_members', expected ^ pins[JOINT].manifest.keys())
    for name, pin in pins.items():
        require(tags[name] == pin.manifest.keys(), 'pin_tags', tags[name] ^ pin.manifest.keys())
        require(pin.manifest.keys() <= assigned.keys(), 'untracked_member', name)
        check = engine(name)
        control = parts[name]['executables']
        try:
            modes = check.executable_modes(pin.manifest, read(view, control), pin.manifest.get(control))
        except check.ContractError as exc:
            raise Refusal(exc.rule, str(exc)) from exc
        require(modes is not None, 'list_authentication', control)
        if name == JOINT:
            for path, entry in mapping.items():
                require(modes[path] == entry['destination_mode'], 'mapping_mode', path)
    if mapping:
        candidates = {path for path, owner in assigned.items() if owner in OWNERS and
                      path not in core_pin.manifest and path not in pins[LANES].manifest and
                      path not in gate_paths}
        require(support.keys() <= candidates, 'stale_support', support.keys() - candidates)
        require(mapping.keys() <= candidates, 'ownership', mapping.keys() - candidates)
        for group in (support, mapping):
            for path, entry in group.items():
                require(assigned[path] == entry['owner'], 'ownership', path)
        missing = candidates - mapping.keys() - support.keys()
        require(not missing, 'unlisted_candidate', sorted(missing))


def engine(name):
    check = _load('_parts_' + name + '_check', SCRIPTS / 'check-core-vendor.py')
    pin, manifest, executable = NAMES[name]
    check.SETTINGS = check.VendorSettings(pin_name=pin, manifest=manifest, executables=executable,
        prefix=f'{name} vendor:', name=name, description=f'Check {pin}', source_help='delegation checkout')
    return check


def evidence(items, bootstrap=False):
    kinds = set()
    for item in array(items, 'evidence'):
        fields(item, 'kind ref', 'evidence')
        kind, ref = item['kind'], item['ref']
        require(isinstance(kind, str) and kind in KINDS, 'evidence_kind', kind)
        require(kind != 'bootstrap' or bootstrap, 'bootstrap', kind)
        fields(ref, 'repo commit path blob', 'ref')
        require(ref['repo'] == lanes.PIN_REPO, 'evidence_repo', ref['repo'])
        require(oid(ref['commit']) and oid(ref['blob']) and path_ok(ref['path']), 'evidence_ref', kind)
        kinds.add(kind)
    return kinds


def qualify(pairs, pins):
    if JOINT not in pins:
        return
    require(pairs, 'pair_missing', PARTS)
    for pair in pairs:
        fields(pair, 'lanes loop-seats compatibility_evidence', 'pair')
        for name, pin in pins.items():
            require(pair[name] == {'tag': pin.tag, 'sha': pin.sha}, 'pair_identity', name)
        require('compat-integration' in evidence(pair['compatibility_evidence']), 'pair_evidence', PARTS)


def invocation(entry):
    path = entry['path']
    platforms = array(entry['platforms'], path)
    require(platforms and all(p in ('studio-macos', 'linux-ephemeral') for p in platforms)
            and len(set(platforms)) == len(platforms), 'platforms', path)
    require(entry['caller'] is None or path_ok(entry['caller']), 'schema', path)
    require(entry['invocation'] in ('pytest', 'shell', 'directory'), 'schema', path)
    return entry['invocation'], set(platforms), entry['caller']


def membership(record, part, pin, assigned):
    suites = by_path(part['suites'], 'path owner caller exempt_targets invocation dependencies platforms', 'suites')
    members = by_path(record['members'], 'path execution_home invocation platforms caller case_map', 'members')
    require(suites.keys() == members.keys(), 'suites_members_mismatch', part['vendored'])
    require(suites.keys() == {p for p in pin.manifest if TEST.search(p)}, 'suite_pin', part['vendored'])
    home = 'vendored-public' if record['state'] == 'vendored' else 'toolkit'
    old = set()
    for path, suite in suites.items():
        member = members[path]
        require(suite['owner'] == assigned[path] and suite['owner'] in part['selector']['owners'],
                'ownership', path)
        for key in ('exempt_targets', 'dependencies'):
            require(all(path_ok(p) for p in array(suite[key], key)), 'schema', key)
        require(invocation(suite) == invocation(member), 'suites_members_mismatch', path)
        require(member['execution_home'] == home, 'execution_home', path)
        cases = array(member['case_map'], path)
        require(cases or home == 'toolkit', 'case_map', path)
        for case in cases:
            fields(case, 'old new home', path)
            require(case['home'] == home and all(isinstance(case[k], str) and case[k].strip()
                                                for k in ('old', 'new')), 'case_map', path)
            require(case['old'] not in old, 'duplicate_case', case['old'])
            old.add(case['old'])


def suite_records(parts, pins, pairs, records, assigned):
    seen = {}
    for record in records:
        require(isinstance(record, dict) and record.get('descriptor') in (LANES, JOINT), 'descriptor_id', STATE)
        name = record['descriptor']
        pin = pins[name]
        require(name not in seen, 'duplicate_record', name)
        seen[name] = record
        keys = 'descriptor state members evidence qualified_pair'
        bootstrap = name == LANES and not pairs
        fields(record, keys if bootstrap else keys + ' repo tag sha', name)
        state = record['state']
        require(state in ('toolkit-resident', 'vendored', 'blocked'), 'suite_state', name)
        kinds = evidence(record['evidence'], bootstrap)
        index = record['qualified_pair']
        if bootstrap:
            require(state == 'vendored' and index is None and kinds == {'bootstrap'}
                    and len(record['evidence']) == 1, 'bootstrap', name)
        else:
            require((record['repo'], record['tag'], record['sha']) == (pin.repo, pin.tag, pin.sha),
                    'record_identity', name)
            require(type(index) is int and 0 <= index < len(pairs), 'record_pair', name)
            if name == LANES or state == 'vendored':
                require(REQUIRED <= kinds, 'evidence_required', name)
        membership(record, parts[name], pin, assigned)
    require(seen.keys() == pins.keys(), 'record_missing', pins.keys() - seen.keys())
    if pairs:
        require(seen[LANES]['qualified_pair'] == seen[JOINT]['qualified_pair'], 'record_pair', STATE)
    return seen


@dataclass(frozen=True)
class Resolution:
    parts: dict
    pins: dict
    records: dict
    pairs: list
    tags: dict


def resolve(view: TreeView) -> Resolution:
    parts, pairs, records = descriptors(view)
    files = sorted(view.tracked())
    raw = document(view, 'layers.json')
    maps = {}
    entries, _ = layers._parse_manifest(raw, files, maps)
    assigned = layers._assign_parts(files, maps.get('', {}))
    tags = {name: {p for p, entry in entries.items() if entry.vendored == name} for name in parts}
    core_pin, lane_pin, gate_pin = peer_pins(view)
    pins = {LANES: lane_pin}
    joint = joint_pin(view, parts[JOINT], tags[JOINT], records, pairs, lane_pin)
    if joint is not None:
        pins[JOINT] = joint
    selection(view, parts, pins, core_pin, gate_pin, assigned, tags)
    qualify(pairs, pins)
    all_tags = {p: ('core' if entry.core else f'vendored:{entry.vendored}' if entry.vendored else None)
                for p, entry in entries.items()}
    return Resolution(parts, pins, suite_records(parts, pins, pairs, records, assigned), pairs, all_tags)
