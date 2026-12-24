#!/usr/bin/env python3
"""Validate and exclusively create a pending close stamp.

write --path P --session N --from F accepts UTF-8 with one matching session
heading on line one and one pending delivery region. Identical bytes are a
no-op; different existing bytes refuse stage1_exists (exit 2).
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from delivery import validate_stage1
from headless_close import envelope_close_plan, terminal_markers


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    write = commands.add_parser('write')
    write.add_argument('--path', type=Path, required=True)
    write.add_argument('--session', type=int, required=True)
    write.add_argument('--from', dest='source', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        data = args.source.read_bytes()
        text = validate_stage1(data, args.session)
        suffix = f'-session{args.session}-stamp-stage1.md'
        name = args.path.name
        prefixes = terminal_markers.effective_prefixes()
        plan = envelope_close_plan(os.environ, name[:10],
                                   name[11:-len(suffix)] if name.endswith(suffix) else 'wave-current',
                                   args.session, prefixes=prefixes)
        if plan is not None:
            for line in plan.stamp_lines:
                if text.splitlines().count(line) != 1:
                    raise ValueError(f'missing envelope close stamp line: {line}')
        try:
            fd = os.open(args.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if args.path.read_bytes() != data:
                raise ValueError(f'stage1_exists: {args.path}') from None
            return 0
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except (OSError, ValueError) as exc:
        print('stage1_stamp: ' + ' '.join(str(exc).split()), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
