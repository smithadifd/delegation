#!/usr/bin/env bash
# Copy a verified offline export into one exclusively created folder.
set -euo pipefail
SOURCE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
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
