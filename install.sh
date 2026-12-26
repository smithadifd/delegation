#!/usr/bin/env bash
# Copy a verified offline export into one exclusively created folder.
set -euo pipefail
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# An argument that starts with "-" selects the linked install below; a folder
# name selects the copy after it.
#   bash install.sh --loop            link the loop into this account
#   bash install.sh --loop --remove   take it away again
MODE=copy
for ARGUMENT in "$@"; do
  case "$ARGUMENT" in -*) MODE=links ;; esac
done
if [ "$MODE" = links ]; then
python3 -I -B - "$SOURCE" "$@" <<'PY_LINKS'
"""Link one part of a tagged release into this account, or take it away.

Install checks the release and upstream before linking anything. In the
account configuration, only the link record is replaced. Remove needs a
recorded link whose text still matches this checkout, or settings whose
bytes match this checkout's record.

Exit 0: done. Exit 1: a write or a delete failed part-way; inspect the
listed changes and resolve the error before retrying. A link or settings
file left without a record is never adopted on retry. Exit 2: refused by
name, with nothing installed or removed.
"""
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys

UPSTREAM = '.skills-upstream'
# part -> (path in the .claude folder, target in the checkout). Every function
# below takes the part, so another part is another entry here.
LINKS = {
    'loop': (
        ('skills/chart-wave', 'skills/chart-wave'),
        ('skills/orchestrate', 'skills/orchestrate'),
        ('skills/work', 'skills/work'),
        ('skills/session-handoff', 'skills/session-handoff'),
        ('agents/contract-lint.md', 'agents/contract-lint.md'),
        ('agents/reviewer.md', UPSTREAM + '/agents/reviewer.md'),
        ('agents/close-escalation-reviewer.md', 'agents/close-escalation-reviewer.md'),
    ),
}
# What the review needs from the pinned skills tree.
UPSTREAM_NEEDS = ('skills/review/review_phase.py', 'agents/reviewer.md')
LANE_SETTINGS = 'lane-protected-paths.json'
LANE_RECORD = 'lane-protected-paths.loop-install'
CLOSE_LAUNCHER = 'session-launch.json'
# The settings readers' folders, in the order they look (skills/_lib/overrides.py).
CONFIG_FOLDERS = ('harness-core', 'claude-toolkit')
RELEASE_TAG = re.compile(r'v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)')
PIN_GRAMMAR = {
    'repo': re.compile(r'[A-Za-z0-9._-]+/[A-Za-z0-9._-]+'),
    'tag': re.compile(r'[A-Za-z0-9._][A-Za-z0-9._-]*'),
    'sha': re.compile(r'[0-9a-f]{40}'),
}
GIT_LOCATION = {
    'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR', 'GIT_OBJECT_DIRECTORY',
    'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_NAMESPACE',
}


def refuse(name, detail):
    print('install: ' + name + ': ' + detail, file=sys.stderr)
    raise SystemExit(2)


def say(text):
    print(text, flush=True)


def git(folder, *arguments):
    """Run git in folder: no hooks, no prompt, no repository from the environment."""
    environment = {key: value for key, value in os.environ.items() if key not in GIT_LOCATION}
    environment.update(GIT_TERMINAL_PROMPT='0', GIT_NO_REPLACE_OBJECTS='1')
    command = ['git', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull, *arguments]
    try:
        result = subprocess.run(command, cwd=folder, env=environment, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as error:
        return 127, '', str(error)
    return result.returncode, os.fsdecode(result.stdout), os.fsdecode(result.stderr).strip()


def is_own_checkout(folder):
    code, top, _ = git(folder, 'rev-parse', '--show-toplevel')
    try:
        return code == 0 and os.path.samefile(top[:-1], folder)
    except OSError:
        return False


def head_commit(folder):
    code, head, _ = git(folder, 'rev-parse', '-q', '--verify', 'HEAD^{commit}')
    return head.strip() if code == 0 else ''


def changed_files(folder):
    """Why the tracked files cannot be taken as HEAD's, or ''."""
    code, status, error = git(folder, 'status', '--porcelain', '--untracked-files=no')
    if code != 0:
        return 'git status failed: ' + error
    if status:
        return 'changed: ' + ', '.join(line[3:] for line in status.splitlines())
    # git status does not look at files marked assume-unchanged or skip-worktree.
    code, flags, error = git(folder, 'ls-files', '-v', '-z')
    if code != 0:
        return 'git ls-files failed: ' + error
    hidden = [entry[2:] for entry in flags.split('\0') if entry and (entry[0] == 'S' or entry[0].islower())]
    return 'hidden from git status: ' + ', '.join(hidden) if hidden else ''


def present(path):
    """Whether an entry is there, a dangling link included; unanswerable counts as there."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return True


def read_regular(path):
    """The bytes of a regular file that is not a link, else None."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            return stream.read() if stat.S_ISREG(os.fstat(stream.fileno()).st_mode) else None
    except OSError:
        return None


# Where things go.

def home():
    return os.environ.get('HOME') or os.path.expanduser('~')


def links(source, part):
    return [(os.path.join(home(), '.claude', link), source + '/' + target) for link, target in LINKS[part]]


def link_record(part):
    return os.path.join(home(), '.claude', '.' + part + '-install-links.json')


def link_bytes(entries):
    rows = [{'link': path, 'target': target} for path, target in entries.items()]
    return (json.dumps(rows) + '\n').encode()


def recorded_links(part):
    """Missing: {}. Foreign: None. Otherwise a nonempty list in link_bytes form.

    Each path occurs once, under this account. Its target must be the table
    suffix under a valid checkout path, not necessarily the current checkout.
    """
    record = link_record(part)
    if not present(record):
        return {}
    raw = read_regular(record)
    try:
        rows = json.loads(raw or b'')
    except (ValueError, RecursionError):
        return None
    if not isinstance(rows, list) or not rows:
        return None
    suffixes = dict(links('', part))
    entries = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        path, target = row.get('link'), row.get('target')
        if not isinstance(path, str) or path not in suffixes or not isinstance(target, str):
            return None
        suffix = suffixes[path]
        if not target.endswith(suffix) or not path_is_safe(target[:-len(suffix)]):
            return None
        entries[path] = target
    # Re-encoding also rejects duplicate paths, duplicate keys and extra fields.
    return entries if raw == link_bytes(entries) else None


def config_paths(name):
    """name in both settings folders, the one install writes first."""
    base = os.environ.get('XDG_CONFIG_HOME') or ''
    if not os.path.isabs(base):
        base = os.path.join(home(), '.config')
    return [os.path.join(base, folder, name) for folder in CONFIG_FOLDERS]


def existing_setting(name):
    return next((path for path in config_paths(name) if present(path)), None)


def is_link_to(path, target):
    try:
        return os.readlink(path) == target
    except OSError:
        return False


# Checks. None of them writes, and each part's install calls the ones it needs.

def check_config_dir():
    if 'CLAUDE_CONFIG_DIR' in os.environ:
        refuse('install_config_dir_set',
               'CLAUDE_CONFIG_DIR is set, but the review looks in the .claude folder of HOME only; unset it')


def check_release(source, part):
    """The checkout is a tagged release, unmodified, that holds the part's files."""
    if not is_own_checkout(source):
        refuse('install_not_a_release', source + ' is not the top of a git work tree')
    head = head_commit(source)
    code, names, error = git(source, 'for-each-ref', '--points-at=HEAD', '--format=%(refname:lstrip=2)', 'refs/tags')
    tags = [name for name in names.splitlines() if RELEASE_TAG.fullmatch(name)]
    if not head or code != 0 or not tags:
        refuse('install_not_a_release', 'no tag of the form vX.Y.Z at HEAD of ' + source + ' ' + error)
    changed = changed_files(source)
    if changed:
        refuse('install_checkout_modified', changed)
    for _, target in LINKS[part]:
        if not target.startswith(UPSTREAM + '/') and git(source, 'cat-file', '-e', 'HEAD:' + target)[0] != 0:
            refuse('install_not_a_release', 'this release does not hold ' + target)
    return tags, head


def path_is_safe(path):
    """The grammar the lane settings reader holds an absolute path to."""
    return (re.fullmatch(r'/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*', path) is not None
            and not {'.', '..'} & set(path.split('/')))


def check_checkout_path(source):
    if not path_is_safe(source):
        refuse('install_checkout_path_unsafe',
               source + ' holds a character other than letters, digits, ".", "_", "-" and "/"')


def blocking_parent(path):
    """The nearest entry above path when it is not a folder, else None."""
    parent = os.path.dirname(path)
    while not present(parent):
        parent = os.path.dirname(parent)
    return None if os.path.isdir(parent) else parent


def check_targets(source, part, settings_name, record_name, data):
    """Everything install would write is free, or already as install writes it."""
    occupied = []
    wanted = [path for path, target in links(source, part) if not is_link_to(path, target)]
    entries = recorded_links(part)
    if entries is None:
        occupied.append(link_record(part))
    if existing_setting(settings_name) is None:
        record = config_paths(record_name)[0]
        wanted.append(config_paths(settings_name)[0])
        if read_regular(record) != record_bytes(source, data):
            wanted.append(record)
    for path in wanted:
        entry = path if present(path) else blocking_parent(path)
        if entry and entry not in occupied:
            occupied.append(entry)
    if occupied:
        refuse('install_target_occupied', 'already there, and left as it is: ' + ', '.join(occupied))
    return entries


# Writes.

def check_record_unchanged(path, previous):
    """Detect record changes since the last read, not changes after this check."""
    if (read_regular(path) != previous if previous else present(path)):
        raise FileExistsError('link record changed at ' + path)


def publish(path, data, *, previous_record=None):
    """Publish whole files. Recheck the link record before replacing it.

    A writer that ignores the lock can still change it between check and rename.
    """
    temporary = os.path.join(os.path.dirname(path), '.' + os.path.basename(path) + '.' + secrets.token_hex(8))
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if previous_record is not None:
            check_record_unchanged(path, previous_record)
            os.replace(temporary, path)
            temporary = None
        else:
            try:
                os.link(temporary, path)
            except FileExistsError:
                return False
    finally:
        if temporary is not None:
            os.unlink(temporary)
    return True


def record_bytes(source, data):
    record = {'checkout': source, 'sha256': hashlib.sha256(data).hexdigest()}
    return (json.dumps(record) + '\n').encode()


def recorded_sha(source, path):
    """The sha256 in a record that is exactly one this checkout writes, else None."""
    form = re.escape(('{"checkout": ' + json.dumps(source) + ', "sha256": "').encode()) + rb'([0-9a-f]{64})"\}\n'
    match = re.fullmatch(form, read_regular(path) or b'')
    return match.group(1).decode() if match else None


def make_links(source, part, entries, made):
    previous = link_bytes(entries) if entries else b''
    for path, target in links(source, part):
        if is_link_to(path, target):
            say('Already linked: ' + path)
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.symlink(target, path)
        except FileExistsError:
            # A matching link made by someone else is not ours to remove.
            if not is_link_to(path, target):
                raise
            say('Already linked: ' + path)
            continue
        made.append(path)
        entries[path] = target
        data = link_bytes(entries)
        publish(link_record(part), data, previous_record=previous)
        previous = data
        say('Linked: ' + path + ' -> ' + target)


def publish_settings(source, settings_name, record_name, data, made):
    """Write a settings file and its record, unless either settings folder has the file."""
    path, record = config_paths(settings_name)[0], config_paths(record_name)[0]
    if existing_setting(settings_name) is None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if publish(path, data):
            made.append(path)
            if publish(record, record_bytes(source, data)):
                made.append(record)
            elif read_regular(record) != record_bytes(source, data):
                raise FileExistsError('another record is at ' + record)
            say('Wrote: ' + path)
            return
    say('Kept the settings file that was there: ' + (existing_setting(settings_name) or path))


def remove_links(source, part, removed):
    record = link_record(part)
    entries = recorded_links(part)
    if not entries:
        say('No valid link record; keeping all links: ' + record)
        entries = {}
    previous = link_bytes(entries) if entries else b''
    original_count = len(entries)
    for path, target in links(source, part):
        recorded = entries.get(path)
        if recorded == target and is_link_to(path, recorded):
            os.unlink(path)
            removed.append(path)
            say('Removed: ' + path)
        elif present(path):
            say('Kept, ownership not verified: ' + path)
        if recorded == target and not present(path):
            del entries[path]
    # Commit the removals last. A retry also retires entries already unlinked.
    if len(entries) != original_count:
        if entries:
            publish(record, link_bytes(entries), previous_record=previous)
        else:
            check_record_unchanged(record, previous)
            os.unlink(record)
            removed.append(record)
            say('Removed: ' + record)


def remove_settings(source, settings_name, record_name, removed):
    path, record = config_paths(settings_name)[0], config_paths(record_name)[0]
    recorded = recorded_sha(source, record)
    data = read_regular(path)
    ours = recorded is not None and data is not None and hashlib.sha256(data).hexdigest() == recorded
    # A record alone is what a removal stopped between its two deletes leaves.
    if ours or (recorded is not None and not present(path)):
        # The record goes last: without it a second run would keep the settings file.
        for entry in (path, record):
            if present(entry):
                os.unlink(entry)
                removed.append(entry)
                say('Removed: ' + entry)
    for entry in [*config_paths(settings_name), record]:
        if present(entry):
            say('Kept, not provably written by this checkout: ' + entry)


# The pinned skills tree, which only the loop needs.

def check_upstream_override():
    if 'SKILLS_UPSTREAM_DIR' in os.environ:
        refuse('install_upstream_override_set',
               'SKILLS_UPSTREAM_DIR is set, so the review would read that tree and not the installed one; unset it')


def read_pin(source):
    path = source + '/skills-upstream.pin'
    raw = read_regular(path)
    if raw is None:
        refuse('install_upstream_pin_invalid', path + ' is missing or not a regular file')
    lines = raw.decode('utf-8', 'replace').split('\n')
    pin = {}
    for key, grammar in PIN_GRAMMAR.items():
        values = [line[len(key) + 1:] for line in lines if line.startswith(key + '=')]
        if len(values) != 1 or not grammar.fullmatch(values[0]):
            refuse('install_upstream_pin_invalid', path + ' needs exactly one valid ' + key + '= line')
        pin[key] = values[0]
    return pin


def fetch_upstream(tree, pin):
    url = 'https://github.com/' + pin['repo'] + '.git'
    say('Fetching ' + pin['repo'] + ' ' + pin['tag'] + ' into ' + tree)
    if not present(tree):
        code, _, error = git(os.path.dirname(tree), 'init', '-q', tree)
        if code != 0:
            refuse('install_upstream_fetch_failed', 'could not create ' + tree + ': ' + error)
    code, _, error = git(tree, 'fetch', '-q', '--depth', '1', '--no-tags', url, 'refs/tags/' + pin['tag'])
    if code != 0:
        refuse('install_upstream_fetch_failed', url + ' ' + pin['tag'] + ': ' + error)
    # Compared before the checkout, so a moved tag never changes the tree.
    code, fetched, _ = git(tree, 'rev-parse', '-q', '--verify', 'FETCH_HEAD^{commit}')
    if code != 0 or fetched.strip() != pin['sha']:
        refuse('install_upstream_fetch_failed',
               pin['tag'] + ' names ' + (fetched.strip() or 'no commit') + ', the pin names ' + pin['sha'])
    # Inspect the immutable commit before moving the active reviewer's tree.
    code, listing, error = git(tree, 'ls-tree', '-z', pin['sha'], '--', *UPSTREAM_NEEDS)
    regular = {entry.partition('\t')[2] for entry in listing.split('\0')
               if entry.startswith(('100644 blob ', '100755 blob '))}
    for name in UPSTREAM_NEEDS:
        if code != 0 or name not in regular:
            refuse('install_upstream_tree_unusable', pin['sha'] + ' needs regular file ' + name + ' ' + error)
    code, _, error = git(tree, 'checkout', '-q', '--detach', '--no-overwrite-ignore', pin['sha'])
    if code != 0:
        refuse('install_upstream_tree_unusable', tree + ' cannot be checked out: ' + error)


def ensure_upstream(source, pin):
    """The pinned tree is in the checkout and unmodified; fetched when it is not at the pin."""
    tree = source + '/' + UPSTREAM

    def check_tree():
        if os.path.islink(tree) or not os.path.isdir(tree) or not is_own_checkout(tree):
            refuse('install_upstream_tree_unusable', tree + ' is not a git checkout of its own; move it away')
        changed = changed_files(tree)
        if changed:
            refuse('install_upstream_tree_unusable', tree + ' ' + changed)

    if present(tree):
        check_tree()
    if not present(tree) or head_commit(tree) != pin['sha']:
        fetch_upstream(tree, pin)
        check_tree()
    if head_commit(tree) != pin['sha']:
        refuse('install_upstream_tree_unusable', tree + ' is not at ' + pin['sha'])
    for name in UPSTREAM_NEEDS:
        if git(tree, 'cat-file', '-e', 'HEAD:' + name)[0] != 0 or read_regular(tree + '/' + name) is None:
            refuse('install_upstream_tree_unusable', tree + ' does not hold the file ' + name)


# The commands.

def finish(work, done, verb):
    """Run the writes; a failure part-way lists what was done."""
    try:
        work(done)
    except OSError as error:
        print('install: stopped part-way: ' + str(error), file=sys.stderr)
        for path in done:
            print('install: ' + verb + ' before that: ' + path, file=sys.stderr)
        print('install: inspect the changes and resolve the error before retrying', file=sys.stderr)
        raise SystemExit(1)


def install_loop(source):
    data = (json.dumps({'schema': 'lane-protected-paths/v1', 'deny_edit': [source]}) + '\n').encode()
    tags, head = check_release(source, 'loop')
    check_checkout_path(source)
    pin = read_pin(source)
    entries = check_targets(source, 'loop', LANE_SETTINGS, LANE_RECORD, data)
    ensure_upstream(source, pin)

    def work(made):
        make_links(source, 'loop', entries, made)
        publish_settings(source, LANE_SETTINGS, LANE_RECORD, data, made)

    finish(work, [], 'made')
    launcher = existing_setting(CLOSE_LAUNCHER)
    say('Close launcher: ' + (launcher + ' is there and was left alone' if launcher else 'none registered')
        + '; ' + CLOSE_LAUNCHER + ' only records the launcher, and nothing reads it yet')
    say('Installed the loop from ' + ', '.join(tags) + ' (' + head + ') in ' + source)


def remove_loop(source):
    # Every refusal of a removal belongs here, before the first delete.
    def work(removed):
        remove_links(source, 'loop', removed)
        remove_settings(source, LANE_SETTINGS, LANE_RECORD, removed)

    finish(work, [], 'removed')
    say('Check any retained links before deleting this checkout by hand (including ' + UPSTREAM + '): ' + source)


COMMANDS = {('--loop',): install_loop, ('--loop', '--remove'): remove_loop}


def main(source, *arguments):
    command = COMMANDS.get(arguments)
    if command is None:
        refuse('install_usage', 'bash install.sh --loop [--remove], or bash install.sh DEST')
    if os.environ.get('HOME'):
        os.environ['HOME'] = os.path.abspath(os.environ['HOME'])
    # The folder's name as the file system spells it, so every run writes the same links.
    os.chdir(source)
    if command is install_loop:
        check_config_dir()
        check_upstream_override()
    # Both commands share the account's links even across checkouts and XDG roots.
    folder = os.path.join(home(), '.claude')
    descriptor = None
    try:
        try:
            os.makedirs(folder, exist_ok=True)
            descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            refuse('install_lock_unavailable', folder + ': ' + str(error))
        command(os.getcwd())
    finally:
        if descriptor is not None:
            os.close(descriptor)


if __name__ == '__main__':
    main(*sys.argv[1:])
PY_LINKS
# The program's status is the script's; the folder copy below never runs after it.
exit "$?"
fi
exec python3 -B - "$SOURCE" "$@" <<'PY'
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

EXCLUDED = {'.git', '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache'}


def refuse(message):
    print('install: ' + message, file=sys.stderr)
    raise SystemExit(2)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


if len(sys.argv) != 3:
    refuse('usage: bash install.sh DEST')
source = Path(sys.argv[1]).resolve()
destination = Path(sys.argv[2]).absolute()
# Inspect lexical components as well as the resolved target: do not follow aliases.
if any(p.is_symlink() for p in [destination, *destination.parents]):
    refuse('destination alias')
destination = destination.resolve()
if destination == Path('/') or destination == source or source in destination.parents:
    refuse('unsafe destination')
if destination.exists():
    refuse('destination already exists')
if not destination.parent.is_dir():
    refuse('destination parent missing')
verified = subprocess.run([sys.executable, '-B', str(source / 'scripts/check-lanes-core.py')])
if verified.returncode != 0:
    refuse('offline ownership verification failed')

files = []
try:
    for folder, directories, names in os.walk(source, followlinks=False):
        directories[:] = sorted(d for d in directories if d not in EXCLUDED)
        for name in directories:
            if (Path(folder) / name).is_symlink():
                refuse('payload contains symlink')
        for name in sorted(names):
            if name in EXCLUDED:
                continue
            path = Path(folder) / name
            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode) or stat.S_IMODE(mode) not in {0o644, 0o755}:
                refuse('payload has invalid file or mode')
            files.append((path.relative_to(source), stat.S_IMODE(mode), digest(path)))
    # mkdir is the only admission write: a second writer or rerun never overwrites.
    destination.mkdir(mode=0o755)
except OSError as error:
    refuse('preflight or exclusive creation failed: ' + str(error))

try:
    for relative, mode, expected in files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with (source / relative).open('rb') as incoming, target.open('xb') as outgoing:
            shutil.copyfileobj(incoming, outgoing)
        target.chmod(mode)
        if digest(target) != expected:
            raise OSError('payload changed while copying: ' + relative.as_posix())
    verified = subprocess.run([sys.executable, '-B', str(destination / 'scripts/check-lanes-core.py')])
    if verified.returncode != 0:
        raise OSError('installed ownership verification failed')
except OSError as error:
    print('install: incomplete destination retained: ' + str(destination) + ': ' + str(error), file=sys.stderr)
    raise SystemExit(1)
print('Installed: ' + str(destination))
print('Uninstall: delete only this folder: ' + str(destination))
PY
