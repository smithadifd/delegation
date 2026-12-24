#!/usr/bin/env python3
"""Reject layer-2 dependencies on layer 3, jobs dependencies on harness, and
core files that reach outside the core.

``layers.json`` names the layers ``skills``, ``job-host``, ``harness``,
``integrations`` and ``jobs``, and tags every component with one of them plus
a numeric level (2 or 3)::

    {"version": 1,
     "names": ["skills", "job-host", "harness", "integrations", "jobs"],
     "layers": {"path": {"level": 2, "name": "harness"},
                "jobs/recipe": {"level": 2, "name": "jobs", "loop_recipe": true}},
     "allow": [{"from": "file", "to": "path", "reason": "why",
                "follow_up": "removal plan"}]}

A jobs component may not reference a harness component unless that jobs
component sets ``loop_recipe`` to true. Level-2 components may not reference
level-3 paths except for exact allow entries. Integer layer levels without
``names`` remain accepted. Allow entries are exact source-to-layer pairs and
must continue to match at least one reference. The level-2 rule reads every
tracked file whose component (an immediate ``skills/*``, ``integrations/*``,
``agents/*`` or ``jobs/*`` folder, or the ``launchd-kit``, ``scripts`` or
``job-host`` folder) has a level-2 entry, whatever the file's own entry or
tags say. A ``jobs/*`` component named ``jobs`` uses only the jobs rule.

A layer entry may also set ``core`` to true. The core-tagged entries are the
shareable core: a file belongs to the core when its nearest layer entry is
core-tagged. A core file may reference only other core files, the pinned
upstream skills (``skills-upstream.pin``) and the core-owned vendored ledger
folder ``skills/_lib/ledger``. Core reaches have no allow entries.

The vendored ledger is a byte-for-byte copy carried by harness-core
(scripts/check-core-vendor.py holds the mirror to core-vendor.pin), so its entries carry
``"vendored": "ledger"`` instead of ``core``. That tag is valid only on
``skills/_lib/ledger`` and entries under it, and never together with
``core``; an entry at or under that folder may not be core-tagged. Its files
are not read by the core rule; the ledger leaf rule below still reads them.

The tests of core modules travel with them to the core repository but are not
core themselves, so their entries carry ``"vendored": "core"``.

The files that cross to the job-host leaf repository carry
``"vendored": "job-host"``. The value is the leaf's name: the toolkit folder
``job-host/`` holds the host scripts and ``job-host`` is also a layer name, so
every refusal spells the tag out as ``"vendored": "job-host"``. The tag is
valid only on an entry whose key, with trailing slashes removed, is
``launchd-kit`` or ``job-host`` or starts with ``launchd-kit/`` or
``job-host/``, and never together with ``core``. It is not core-carried: its
files are never in the core manifest. No ``core:true`` or ``vendored:core``
entry may sit below any strict job-host-tagged ancestor, even through an
untagged entry. The reverse nesting remains legal. This structural refusal
does not prove job-host dependency closure. Other rules are unchanged: the
layer rule still reads tagged files; core reaches to them remain non-core.

The files that cross to the lanes leaf repository carry ``"vendored":
"lanes"``, each on its own file-level entry. The tag is never together with
``core`` and is not core-carried; no ``core:true`` or ``vendored:core`` entry
may sit below a lanes-tagged entry. The lanes pin, ``lanes-vendor.pin`` at
the root, has two states. Absent: no entry may carry the tag (exit 2 by
name); an absent pin is never a skip that passes a tag. Present: the lanes
leaf check (``scripts/check-lanes-vendor.py``) reads it under its admission
rules (refusals exit 2), and three sets must be equal, each difference one
``lanes_membership <path>`` line (exit 1): the pin's members; the tracked
files the lanes part owns (layers.json ``parts``, plus the executable list
``.lanes-executables``) less the files the core pin owns (its members and
tree folders, compared after ``str.casefold()``); and the keys whose own
entry is tagged ``"vendored": "lanes"``.

The grammar of an entry's two tags is closed: ``core`` is absent or
``true``; ``vendored`` is absent, ``"ledger"``, ``"core"``, ``"job-host"`` or
``"lanes"``; the two are never together; ``"ledger"`` is valid only at or
under ``skills/_lib/ledger``, ``"core"`` never there, and ``"job-host"`` only
at or under ``launchd-kit`` or ``job-host``. A ``"job-host"`` entry must have
no ``loop_recipe`` field (even false), must not be named ``jobs``, and must
not have level 3. Any other value or combination refuses the whole check
(exit 2) by name. The core rule does not read ``vendored: core`` files,
exactly as it does not read the ledger's.

The job-host pin, ``job-host-vendor.pin`` at the repository root, has two
states. Absent (``lstat`` finds nothing): when at least one entry carries
``"vendored": "job-host"`` the check prints one notice on stderr that the
job-host pin rules were skipped, and absence never changes the exit code.
Present: the shared parser from ``scripts/check-job-host-vendor.py`` reads a
regular pin under its closed grammar; malformed or non-regular pins refuse
(exit 2). Its manifest and the tracked files whose nearest entry carries
``"vendored": "job-host"`` must agree in both directions (exit 1 by path).

The core manifest is the set of paths vendored into the core repository:
``core-vendor.pin``'s manifest lines when that pin exists, and otherwise the
output of ``scripts/core-manifest.py --print`` (every file tracked at HEAD
whose nearest entry at HEAD carries ``core``, ``"vendored": "core"`` or
``"vendored": "ledger"``). Against it:

- an entry tagged ``"vendored": "core"`` fails while any tracked file at or
  under it is not a manifest path (``... is tagged vendored core but <file>
  is not in the manifest``), so a test that stays toolkit-owned needs its own
  untagged entry and cannot be pulled into the core by a folder tag;
- a manifest path whose nearest entry carries neither ``core`` nor a
  core-carried ``vendored`` value (``"core"`` or ``"ledger"``) fails as
  ``core_manifest_untagged <path>``; a path whose nearest entry is tagged
  ``"vendored": "job-host"`` is one of them.

With neither the pin nor the script present the two manifest rules are
skipped with one notice on stderr, unless an entry is tagged
``"vendored": "core"``: that tag cannot be checked without a manifest, so the
check refuses (exit 2). A pin outside its grammar, or the script failing or
printing a line that is not a repository path, refuses the check (exit 2).
Each source is checked with ``lstat`` before it is read or run: a pin or
script that is a symlink, sits under a symlinked folder, or is not a regular
file refuses the check (exit 2) by name, so the checker never reads or runs a
file reached through a link.

The vendored-core manifest rule bites on committed state only once
``core-vendor.pin`` exists; before then the manifest is derived from the same
committed tags the rule checks, so a committed ``"vendored": "core"`` tag on
a file that reaches toolkit-only code passes here, and the gate is
``python3 scripts/core-manifest.py --standalone --vendored core`` in CI, which
fails it.

``skills/_lib/ledger`` is the only path from the core to ledger code. A core
file fails by name when it reaches ledger code anywhere else:

- Text, in every core file: a path-shaped word (one holding ``/``) with a
  ``ledger`` or ``ledger-src`` component, unless the word starts with
  ``skills/_lib/ledger`` (optionally after one leading variable component:
  ``$ROOT``, ``${ROOT}`` or a format field such as ``{root}``), or starts with ``./`` or ``../`` and resolves from the file's
  folder into ``skills/_lib/ledger``. An absolute or ``~`` path, a copy in
  another folder (``vendor/ledger``), a ledger checkout (``ledger-src/``) and
  a relative ``../ledger`` that lands elsewhere all fail. The ledger's own
  data folder, ``.local/share/ledger``, is a data path, not code, and passes.
- Python: every path the core rule resolves (path expressions, ``sys.path``
  additions, loader operands, resolved imports), inside or outside the
  repository, is held to the same rule. A core file that imports ``ledger``
  (an ``import`` or ``from`` import of it, or a call argument, or an element
  of a list or tuple passed as one, that is the string ``ledger`` or
  ``ledger.<module>``, which covers the loaders and ``-m``) also fails on
  each ``sys.path`` addition
  that could supply a different ``ledger``: one the check cannot resolve, one
  outside the repository, or an in-repository folder other than
  ``skills/_lib`` that holds a ``ledger`` folder or ``ledger.py``.
- Python ``sys.path`` writes, in every core Python file: the only writes the
  check reads are ``sys.path.insert(<index>, <path>)`` and
  ``sys.path.append(<path>)``, spelled through the name ``sys``. For
  ``sys.path`` written directly by name, and for the aliases bound by
  ``from sys import path [as p]`` and ``p = sys.path``, every other write fails
  by name, whatever it adds: any other method call on the path (``extend``,
  ``remove``, ``clear``, ``pop`` and the rest; only ``copy``, ``count`` and
  ``index`` read it), ``+=`` or another augmented assignment, assigning or
  deleting ``sys.path`` or an item or slice of it, binding ``sys.path`` to
  another name (``p = sys.path``), ``setattr`` or ``delattr`` of ``sys`` and
  ``"path"``, and ``site.addsitedir``. Not read: writes through any other
  binding of ``sys`` or its path (``s = sys``, ``from sys import *``,
  ``sys.modules["sys"]``, ``sys.__dict__``, ``importlib.import_module("sys")``)
  and names computed at run time (``getattr(sys, "path")``); those pass.

The core rule reads a closed list of forms in every core file. Each form
either resolves to a repository path, which is then judged, or fails by name;
a form on the list whose operand the check cannot resolve fails and is never
skipped. A resolved path fails when its nearest layer entry is not core, when
it is a tracked file no layer entry covers (a root file such as
``install.sh``), or when it is a folder no layer entry covers that holds a
file outside the core. A path expression counts at its full length, so the
folders a path passes through are not reaches. A path outside the repository
is not a reference. The forms:

- Text, in every core file: each literal repository path (a covered top-level
  folder with an optional tail, ``skills-upstream.pin``, or a root
  ``test-*.sh``), where a bare folder word that is not path-shaped (no ``/``,
  ``$`` or ``}`` before it and no ``/`` or dotted name after it) is prose; and
  a literal instance-standards path. Comments, docstrings and heredoc bodies
  are text.
- Install profiles (a core file under ``install-profiles/``): a file entry is
  a reference. A ``<dir>/`` entry reaches every tracked file under the folder
  except the paths an ``exclude:`` line of the same profile names (a path
  ending in ``/`` excludes everything under it) and a ``tests`` folder
  directly below the entry. An ``exclude:`` path is not a reach when it sits
  in a core entry, and fails unless a ``<dir>/`` entry of the profile ships
  it. An ``upstream:`` path names the pinned upstream. Every reason is text.
- Python static forms: ``import`` and ``from`` imports (a relative one against
  the file's package; an absolute one against the repository, the file's
  folder and, under ``skills/_lib``, that folder), a ``sys.path`` addition of
  a resolvable path, and path expressions built from string constants,
  ``__file__``, names bound to such a value in the same scope, ``/``,
  ``.parent``, ``.parents[n]``, ``Path()``, ``str()``, ``.resolve()``,
  ``.with_name()``, ``.with_suffix()``, ``.joinpath()``, ``os.pardir`` and
  ``os.path.dirname``, ``abspath``, ``realpath`` and ``join``.
- Python loaders, called through any import binding or alias:
  ``importlib.import_module``, ``__import__`` and ``runpy.run_module`` load a
  module name; ``importlib.util.spec_from_file_location``,
  ``importlib.machinery.SourceFileLoader`` and ``runpy.run_path`` load a
  path; ``pkgutil.iter_modules`` and ``walk_packages`` reach every module in
  the scanned folder (the file's own folder when the scanned path is not a
  path expression); and a ``subprocess`` call whose argument list holds the
  literal ``"-m"`` runs the module after it. The operand is read by position
  or by keyword. A literal operand resolves; any other fails, a function
  parameter included, except a module name taken from the loop variable of a
  scan in the same file.
- Shell (a core file named ``*.sh`` or ``*.bash``, or whose shebang names
  ``bash``, ``sh``, ``zsh``, ``dash`` or ``ksh``): every simple command,
  including those inside ``( ... )``, ``{ ... }``, ``$( ... )``, backticks,
  ``<( ... )`` and ``>( ... )``, a heredoc fed to a shell interpreter, ``eval``,
  ``source`` or ``.``, and the text of an ``eval`` whose words are all
  literal. Leading ``NAME=value`` words, structure words, and the prefixes
  ``exec``, ``builtin``, ``nohup``, ``command``, ``time``, ``env``, ``sudo``,
  ``nice``, ``xargs`` and ``timeout`` (each with its own option list) are
  skipped. The path positions are the operand of ``cd`` or ``pushd``; the
  operand of ``source`` or ``.``; the script operand of ``bash``, ``sh``,
  ``zsh``, ``dash``, ``ksh``, ``python``, ``python3``, ``node``, ``perl`` or
  ``ruby``; the module after ``python -m``; a command word holding ``/``; and
  any other word or redirect target holding ``/``. A word resolves through
  the ``dirname "$0"`` forms, ``${V:-default}``, and the variables assigned a
  resolvable value earlier at the same or an enclosing nesting; a word
  ``$V/<tail>`` whose tail is a tracked path reaches that path, and any other
  word still holding ``$`` or a backtick is unresolved (which fails only in a
  run or source position). The working directory starts unknown; a
  resolvable ``cd`` or ``pushd`` sets it, ``popd`` and ``cd -`` restore it, a
  subshell or substitution restores it when it ends, and it becomes unknown
  when an ``if``, loop, ``case`` or function body that changed it ends.

Each failure names its form: an unresolved shell source path, run path,
module name or loader path; a relative run or source path with no known
working directory; a shell line the check cannot tokenize; an ``eval`` of
text that is not literal; a prefix option no option list names; and an
``exclude:`` line that no profile entry ships. Not read: symlinks, ``.pth``
files, ``PYTHONPATH``, names computed at run time, and shell variables
assigned in a sourced file.

Exactly one core-tagged entry is the folder for shipped standards: a real
directory named ``standards`` holding at least one tracked file. No other
tracked directory may be named ``standards``.

The ledger leaf, ``skills/_lib/ledger``, is a folder carved to stand alone: it
may reach only itself and the standard library, with no allow entries. Every
tracked file under it is read. In a Python file, an import must resolve inside
the folder or name a standard-library module (``sys.stdlib_module_names``); a
file under its ``tests`` folder may also import the test runner (``pytest``).
An absolute import in a file outside ``tests`` resolves the way Python resolves
it at run time, where the leaf is imported as ``ledger`` with ``skills/_lib``
on the import path: against ``skills/_lib`` only, never the file's own folder.
A file under ``tests`` resolves an absolute import as the other rules do (the
repository, its own folder, then ``skills/_lib``), since pytest puts the test
folder on the path. A relative import resolves against the file's package. An
absolute import whose top name is a module both inside the folder (in the
folder itself or in the importing file's folder) and on ``skills/_lib`` outside
the folder fails as a shadow, whichever one the check would resolve.
A Python path expression, ``sys.path`` addition or loader operand (the forms
the core rule reads) must land inside the folder, on the folder that holds it
(the import root that makes ``ledger`` importable) or outside the repository.
A file outside ``tests`` also fails on a loader operand the check cannot
resolve and on any literal repository path (the text form above) outside the
folder; test text and fixtures are data, not reaches.

Coverage includes every immediate ``skills/*``, ``integrations/*``,
``agents/*`` and ``jobs/*`` component, plus ``launchd-kit``, ``scripts``,
``docs``, ``hooks``, ``tools``, ``workflows``, ``tests``, ``skills-archive``,
``job-host``, ``skills-upstream.pin`` and root ``test-*.sh`` files. The
checker examines tracked files only. It recognizes Python imports and
literal-built paths, static ``sys.path`` additions, imports that a module
under ``skills/_lib`` makes relative to that folder (the launchers put it on
the import path), shell ``source``
statements, and literal repository-relative paths. Dynamic shell source paths
that cannot be resolved are reported as unresolved.

``--report`` is diagnostic only: it prints a graph of tracked-file reference
sites, not enforcement results, and exits 0 (2 for configuration errors).
Optional ``parts`` maps layer-shaped path keys to exactly ``mirror``, ``lanes``,
``review-runner``, ``loop``, ``seats``, ``adapters``, ``jobs`` or ``plumbing``.
Keys must match a tracked file or a folder containing one. Optional ``cuts`` maps nonempty ASCII
``[A-Za-z0-9_-]+`` names to maps of the same shape. Longest prefix wins across
the base and cut maps; the cut wins an equal key. These maps never affect
enforcement. Ranks follow the order above, except plumbing is unranked.

Report grammar: newline-terminated, tab-separated records. Strings and string
arrays use compact JSON, counts use decimal integers. Each ``cut <name>``
block (base first, then named cuts sorted) begins with ``largest <file-count>
<parts>`` and ``totals upward <count> unranked <count> unresolved <count>``.
Each block then prints ``external import <count> source <count> run <count>
path <count>``. External references are unique by (source, form, operand);
forms use the same four kinds as edges. Absolute paths outside the repository,
URLs, ``/`` and ``.`` are external, never unresolved or edges. ``layers.json``
configures plumbing; its keys are not references.
Then sorted nonzero ``edges <from-part> <to-part> <import|source|run|path>
<count> <upward|downward|same-part|unranked> unranked <count> unresolved <count>``
records give rank direction, not architectural compliance. Next are
``circle <id> <parts> <file-count> <kinds>``, its ``circle-file <id> <file>``
records, sorted ``circle-pair <part> <part> <count>`` records and sorted
``unassigned <file>`` records. Missing assignments are shown as "unassigned".
Circle IDs start at 1 in file-list order; only components with at least two
files count, and kinds come only from edges internal to that component.
Finally, sorted ``edge <source> <target> <kind> <first-line>`` records and
``unresolved <file> <line> <kind> <operand>`` records appear once, outside
the blocks. Edges are unique by (source, target, kind). Overlapping readers
at one source line and target prefer import, source, run, then path.
Package folders resolve to a tracked __init__.py, otherwise are unresolved.
Markdown, Python comments/docstrings and shell comments are not references;
path strings in executable code are. Shebangs identify extensionless code.
JavaScript literal require/import paths are import edges; other literal paths
are path edges. Relative JavaScript paths resolve beside the source file.
Backtick template literals without interpolation follow the same path rules;
interpolated templates are unresolved with form ``template literal``.
Bare shell filename arguments resolve only with a known working directory
and a tracked target. Python no-argument flags do not consume inline code;
only Python -W/-X and shell -o/+o/-O/+O consume the next option word.
Unparsed interpreter -c bodies, computed process launchers, variable shell
commands, unknown sys.path insertions and missing local modules are named
unresolved. Standard-library and installed third-party imports are external,
not unresolved; detection reads import metadata without importing targets.
Report candidates are inventoried before final outcome handling. A candidate with
no resolver becomes ``unparsed: <operand>`` at the single unresolved fall-through.
Shell path-shaped words are inventoried before command dispatch, including
heredoc bodies whose consumer is unknown. Candidate accounting uses the same
unique identities as edge, external and unresolved records, not occurrences.
Assignment values bind shell names rather than making independent edges.
Unreadable files and syntax the readers cannot parse are unresolved, not
configuration errors. Report mode never executes an analyzed file.
"""
from __future__ import annotations

import argparse
import codecs
import importlib.machinery
import ast
import importlib.util
import io
import json
import os
import re
import runpy
import stat
import subprocess
import sys
import tokenize
from collections.abc import Callable
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

LAYER_NAMES = ("skills", "job-host", "harness", "integrations", "jobs")
PART_NAMES = ("mirror", "lanes", "review-runner", "loop", "seats", "adapters", "jobs", "plumbing")
PART_RANK = {name: rank for rank, name in enumerate(PART_NAMES[:-1])}
ReportSink = Callable[[int, str, Path | None, str], None]
# Occurrence patterns for the report-only person-tool inventory. Word boundaries
# exclude embedded tool names. Home-path order is absolute, tilde, variable, call.
# A home-form match counts only when _home_segments_count accepts its segments.
# Tilde and $HOME/${HOME} segments are whole: the trailing class includes name
# characters so the match cannot end mid-name, and glob, variable and placeholder
# characters so a segment that runs into one does not count. A Path.home() quoted
# literal may contain /-separated segments, judged by the same rule. The absolute
# /Users/<name>/ and /home/<name>/ pattern always counts.
# Do not backtrack to .local when its exempt second name is unfinished; the
# scoped case flag keeps these exemptions case-sensitive under IGNORECASE.
PERSON_TOOL_PATTERNS: dict[str, tuple[str, ...]] = {
    "ticket-board": (r"\bnotion\b", r"\blinear\b", r"\bjira\b", r"\basana\b", r"\btrello\b"),
    "notifier": (r"\bdiscord\b", r"\bslack\b", r"\btelegram\b", r"\bpushover\b",
                 r"\bntfy\b", r"\bnotify-owner\b"),
    "terminal": (r"\bcmux\b", r"\btmux\b", r"\biterm\b", r"\bwezterm\b", r"\bghostty\b"),
    "second-family": (r"\bomp\b", r"\bcodex\b", r"\bgemini\b", r"\bgrok\b",
                      r"\bantigravity\b", r"\bopenai\b"),
    "home-path": (
        r"""(?<![\w/])/(?:Users|home)/[^/\s"'<>]+/""",
        r"(?<![\w/~])~/(?!(?-i:\.local/(?:state|share))[*?${\[])([A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*)(?![A-Za-z0-9._*?${\[-])",
        r"""\$(?:HOME\b|\{HOME\})(?:["']?/(?!(?-i:\.local/(?:state|share))[*?${\[])([A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*))?(?![A-Za-z0-9._*?${\[-])""",
        r"""\bPath\.home\(\)((?: */ *["'][A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*["'])+)""",
    ),
}
_HOME_EXEMPT_FIRST = frozenset({".claude", ".claude.json", ".config", ".cache"})
_HOME_EXEMPT_LOCAL_SECOND = frozenset({"state", "share"})
_HOME_CALL_SEGMENT = re.compile(
    r""" */ *["']([A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*)["']"""
)
# person-tool rows and totals. review-runner is reported separately.
_PERSON_TOOL_TOTAL_PARTS = frozenset({"lanes", "loop"})
_PERSON_TOOL_LEDGER = frozenset({
    "scripts/check-ledger-vendor.py",
    "scripts/ledger-vendor-bump.py",
})
PERSON_TOOL_TEST_FILENAME = re.compile(
    r"test_[^/]*\.py|test-[^/]*\.sh|[^/]*\.test\.sh|[^/]*_test\.py|conftest\.py"
)
PERSON_TOOL_KEEP: dict[str, str] = {
    "skills/orchestrate/config.json": (
        "three resource values deliberately use absolute home paths: per-file skill "
        "installs find nothing by a relative path (the pinned contract)"
    ),
    "scripts/claude_lane.py": (
        "sandbox confinement rules: ~/ git locations, denyRead and Edit() path rules; "
        "removing them weakens the lane sandbox"
    ),
    "scripts/review_migration.py": (
        "historical codex lane vocabulary in captured manifests and indexes"
    ),
    "scripts/review_reader_parity.py": (
        "legacy settlement lane selector and population-rule wording are compatibility "
        "vocabulary; director ruling 2026-12-16 keeps the visible count"
    ),
    "scripts/row_item.py": (
        "envelope-source harness label is immutable stored builder-fact vocabulary; "
        "changing it breaks idempotent replay"
    ),
    "scripts/managed_hook_policy.json": (
        "managed-hook harness keys, receipts and messages are compatibility vocabulary"
    ),
    "scripts/lane_engine.py": (
        "runtime floor table, version prefixes, probe tuple and grammar comments name "
        "the executable tools the pin check probes; owner election 2026-12-14 keeps "
        "them as data, with the visible report count as the control"
    ),
    "scripts/apply_reviewed_patch.py": (
        "review-record family values name the accepted review providers; "
        "owner election 2026-12-14 keeps this vocabulary with a visible count"
    ),
    "scripts/lane_engine_identity.py": (
        "launch checks name executable tools, model ids and harness labels; "
        "owner election 2026-12-14 keeps this vocabulary with a visible count"
    ),
    "scripts/lib/sandbox-envelope.sh": (
        "sandbox launch checks and argv name the executable tool; "
        "owner election 2026-12-14 keeps this vocabulary with a visible count"
    ),
    "scripts/review_receipts.py": (
        "review-record values name review providers and harnesses; "
        "owner election 2026-12-14 keeps this vocabulary with a visible count"
    ),
    "scripts/roll-dispatch.sh": (
        "dispatch interface names the launch harness; "
        "owner election 2026-12-14 keeps this vocabulary with a visible count"
    ),
    "skills/orchestrate/design_tier.py": (
        "review-record values and receipt grammar name the review harness; "
        "owner election 2026-12-14 keeps this vocabulary with a visible count"
    ),
    "skills/orchestrate/row_resume.py": (
        "dispatch interface names stored driver values; "
        "owner election 2026-12-14 keeps this vocabulary with a visible count"
    ),
    "skills/session-handoff/mix_report.py": (
        "report labels and transcript readers name model families and harnesses; "
        "owner election 2026-12-14 keeps this vocabulary with a visible count"
    ),
    "scripts/ledger": (
        "directory name of the vendored ledger CLI parser dependency "
        "(the path is not quoted here: the layer check rejects quoting it)"
    ),
    "scripts/check-ledger-vendor.py": (
        "review-gate imports the generic parser/checker as a private library; "
        "retiring the ledger CLI does not retire that shared implementation"
    ),
    "scripts/ledger-vendor-bump.py": (
        "review-gate imports the bump/render/staging implementations as a private library; "
        "retiring the ledger CLI does not retire those shared implementations"
    ),
    "guard-paths.json": (
        "protected-path list: its entries are literal paths of files named after tools, "
        "and must match those files exactly"
    ),
    "skills/_lib/sot_events/validator.py": (
        "forbidden-value patterns name harness home and session folders; "
        "removing the names weakens the event check"
    ),
    "skills/_lib/ticket_source.py": (
        "ticket-source interface with an opt-in board implementation, "
        "selected and documented by the board's name"
    ),
    "skills/_lib/question_socket.py": (
        "harness id value, notifier line wording and review-history comments; "
        "all eight hits are elected keeps"
    ),
    "skills/orchestrate/references/review-briefs/delta-review.sh": (
        "review backend id line: the brief must name the adapter exactly"
    ),
    "skills/orchestrate/references/review-briefs/mk-docs-review.sh": (
        "review backend id line: the brief must name the adapter exactly"
    ),
    "skills/orchestrate/references/review-briefs/mk-review.sh": (
        "review backend id line: the brief must name the adapter exactly"
    ),
    "skills/_lib/recall/extract.py": (
        "the omp-jsonl reader kind and the OMP compat export are stored "
        "transcript-sources data vocabulary on every recall machine, so renaming "
        "them would change that data contract (owner election: keep)"
    ),
    "skills/work/work_loop.py": (
        "the notifier target name is the loop's stored delivery vocabulary; the owner "
        "elected keep"
    ),
    "scripts/lanes/meter_board.py": (
        "TEMPORARY: the pool label table names harness pools; TAL1-ENGINE-USAGE1-NAMES1 "
        "removes this entry"
    ),
    "skills/session-handoff/delivery.py": (
        "TEMPORARY: the Desktop mirror defaults name an app; "
        "TAL1-CLOSE-REST1-DELIVERY-CONTRACT1 removes this entry"
    ),
    "skills/session-handoff/config.json": (
        "TEMPORARY: handoff_mirror_path and handoff_mirror_index_path name an app "
        "folder; TAL1-CLOSE-REST1-DELIVERY-CONTRACT1 removes this entry"
    ),
}
PATH_ROOTS = (
    "skills",
    "integrations",
    "agents",
    "jobs",
    "job-host",
    "launchd-kit",
    "scripts",
    "docs",
    "hooks",
    "tools",
    "workflows",
    "tests",
    "skills-archive",
)
_PATH_ROOT = "|".join(re.escape(root) for root in PATH_ROOTS)
PATH_REFERENCE = re.compile(
    rf"(?<![A-Za-z0-9_.-])((?:{_PATH_ROOT})(?![A-Za-z0-9_-])(?:/[A-Za-z0-9_./-]+)?|"
    rf"skills-upstream\.pin|ledger-vendor\.pin|review-gate-vendor\.pin|test-[A-Za-z0-9_.-]+\.sh)"
)
SHELL_SOURCE = re.compile(r"^\s*(?:source|\.)\s+(.+?)\s*(?:#.*)?$")
SHELL_ASSIGNMENT = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
SHELL_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
UNRESOLVED = "unresolved"
# Core-only markers, one per form the core rule reads but cannot resolve.
UNRESOLVED_RUN = "unresolved run"
UNRESOLVED_IMPORT = "unresolved import"
UNRESOLVED_LOAD = "unresolved load"
UNREADABLE_LINE = "unreadable shell line"
UNREADABLE_EVAL = "unreadable eval"
UNKNOWN_DIRECTORY = "unknown working directory"
UNREADABLE_PREFIX = "unreadable prefix option"
CORE_MESSAGES = {
    UNRESOLVED: "core file has an unresolved shell source path",
    UNRESOLVED_RUN: "core file runs a shell path the check cannot resolve",
    UNRESOLVED_IMPORT: "core file imports a module by a name the check cannot resolve",
    UNRESOLVED_LOAD: "core file loads a module from a path the check cannot resolve",
    UNREADABLE_LINE: "core file has a shell line the check cannot read",
    UNREADABLE_EVAL: "core file evaluates shell text the check cannot read",
    UNKNOWN_DIRECTORY: (
        "core file runs a relative path with no working directory the check can resolve"
    ),
    UNREADABLE_PREFIX: "core file runs a command through a prefix option the check cannot read",
}
INSTALL_PROFILES = "install-profiles"
PROFILE_EXCLUSION = re.compile(r"^(exclude:)(\S+?)(\s*\|.*)$")
PROFILE_UPSTREAM = re.compile(r"^(upstream:)(\S+?)(\s*\|.*)$")
SHELL_INTERPRETERS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
SCRIPT_INTERPRETERS = frozenset({"python", "python3", "node", "perl", "ruby"})
_SHELL_STRUCTURE = frozenset({"then", "do", "else", "elif", "!"})
_SHELL_OPENERS = {"if": "if", "while": "loop", "until": "loop"}
_SHELL_CLOSERS = {"fi": "if", "done": "loop", "esac": "case"}
_SHELL_SEPARATORS = (";;&", ";;", ";&", "&&", "||", "|&", ";", "&", "|")
_SHELL_CASE_SEPARATORS = frozenset({";;", ";&", ";;&"})
_SHELL_REDIRECT = re.compile(r"(?:\d+|&)?(?:<<<|<<-|<<|<>|<&|>&|>>|>\||<|>)")
_SHELL_ASSIGNMENT_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?(\+?)=")
_SHELL_DIRNAME = re.compile(
    r"""\$\(\s*dirname\s+(?:"?\$0"?|"?\$\{?BASH_SOURCE(?:\[0\])?\}?"?)\s*\)"""
)
_SHELL_CD_PWD = re.compile(
    r"""\$\(\s*cd\s+(?:-P\s+)?("[^"]*"|'[^']*'|[^\s;&|)]+)\s*(?:>\s*/dev/null\s*)?"""
    r"""(?:2>&1\s*)?(?:&&|;)\s*pwd(?:\s+-P)?\s*\)"""
)
_SHELL_DEFAULT = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*):?-([^}]*)\}")
_SHELL_TAIL = re.compile(
    r"\$(?:\{(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+)\}|[A-Za-z_][A-Za-z0-9_]*|[0-9])/(.+)"
)
# Each prefix utility: (options taking no word, options that consume one word).
_PREFIX_GRAMMAR: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "exec": (frozenset(), frozenset()),
    "builtin": (frozenset(), frozenset()),
    "nohup": (frozenset(), frozenset()),
    "command": (frozenset({"-p", "-v", "-V"}), frozenset()),
    "time": (frozenset({"-p"}), frozenset({"-f", "-o"})),
    "env": (frozenset({"-i", "-0", "-v"}), frozenset({"-u", "-C", "-S"})),
    "sudo": (
        frozenset({"-E", "-H", "-i", "-n", "-s", "-b", "-k", "-K", "-v"}),
        frozenset({"-u", "-g", "-C", "-p", "-h"}),
    ),
    "nice": (frozenset(), frozenset({"-n"})),
    "xargs": (
        frozenset({"-0", "-r", "-t", "-p", "-x"}),
        frozenset({"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a"}),
    ),
    "timeout": (
        frozenset({"--preserve-status", "--foreground"}),
        frozenset({"-s", "-k"}),
    ),
}
_LEGACY_ROOTS = {"skills", "integrations", "agents", "jobs"}
_LEGACY_DIRS = {"launchd-kit", "scripts", "job-host"}
_TAGGED_DIRS = _LEGACY_DIRS | {
    "docs",
    "hooks",
    "tools",
    "workflows",
    "tests",
    "skills-archive",
}
_LAYER_FIELDS = {"level", "name", "loop_recipe", "core", "vendored"}
CORE_STANDARDS_DIR = "standards"
STANDARDS_LITERAL = "foundry" + "/standards/"
PINNED_UPSTREAMS = frozenset({"skills-upstream.pin"})
# Bare top-level words every rule reads as prose rather than a path.
_BARE_PROSE_ROOTS = frozenset({"jobs", "skills", "integrations", "agents"})
# The folder the shared-library launchers put on the import path, so a module
# under it imports its siblings by their package-relative name.
LIB_IMPORT_ROOT = "skills/_lib"
# The ledger leaf: a folder that may reach only itself and the standard
# library, so that it can be copied out and run on its own.
LEDGER_LEAF = "skills/_lib/ledger"
# The values of a layer entry's ``vendored`` tag: the core-owned ledger tree,
# valid only at or under LEDGER_LEAF;
# the tests (and their fixtures) that travel with the core modules; and the
# files that cross to the job-host leaf repository, valid only at or under
# JOB_HOST_FOLDERS. Only the first two are core-carried.
VENDORED_LEDGER = "ledger"
VENDORED_CORE = "core"
VENDORED_JOB_HOST = "job-host"
# The files that cross to the lanes leaf repository, tagged file by file.
VENDORED_LANES = "lanes"
VENDORED_JOINT = "loop-seats"
VENDORED_VALUES = (VENDORED_LEDGER, VENDORED_CORE, VENDORED_JOB_HOST, VENDORED_LANES, VENDORED_JOINT)
CORE_CARRIED_VENDORED = (VENDORED_LEDGER, VENDORED_CORE)
# The leaf tags no core-carried entry may sit below.
LEAF_VENDORED = (VENDORED_JOB_HOST, VENDORED_LANES, VENDORED_JOINT)
JOB_HOST_FOLDERS = ("launchd-kit", "job-host")
# The job-host leaf's pin; its drift check owns the complete pin grammar.
JOB_HOST_VENDOR_PIN = "job-host-vendor.pin"
# The lanes leaf's pin; its drift check owns the pin grammar and admission.
LANES_VENDOR_PIN = "lanes-vendor.pin"
LANES_MEMBERSHIP = "lanes_membership"
# The core manifest's two sources: the pin once the core is vendored, and
# until then the manifest computed from layers.json at HEAD.
CORE_VENDOR_PIN = "core-vendor.pin"
CORE_MANIFEST_SCRIPT = "scripts/core-manifest.py"
CORE_MANIFEST_UNTAGGED = "core_manifest_untagged"
# The pin lines this check reads (scripts/check-core-vendor.py owns the pin's
# full rules): header comments and blank lines, then repo, tag and sha, then
# tree lines, then one manifest line per vendored path.
_PIN_REPO = re.compile(r"repo [A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
_PIN_TAG = re.compile(r"tag [A-Za-z0-9._-]+")
_PIN_SHA = re.compile(r"sha [0-9a-f]{40}")
_PIN_TREE = re.compile(r"tree ([A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*/)")
_PIN_MANIFEST = re.compile(r"[0-9a-f]{40} ([A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*)")
# Path components that name ledger code (a package folder or a checkout).
LEDGER_CODE_NAMES = frozenset({"ledger", "ledger-src"})
# The ledger's own data folder (``~/.local/share/ledger``): a data path.
LEDGER_DATA_PARENT = (".local", "share")
# A path-shaped word in core text: the run of characters a path can hold.
LEDGER_TEXT_WORD = re.compile(r"[^\s\"'`()\[\]<>,;:=|&*!?]+")
# A leading variable component a ledger path may start with.
LEDGER_TEXT_VARIABLE = re.compile(
    r"\$[A-Za-z_][A-Za-z0-9_]*|\$\{[A-Za-z_][A-Za-z0-9_]*\}|\{[A-Za-z_][A-Za-z0-9_.]*\}"
)
# A module name the ledger package answers to.
LEDGER_MODULE = re.compile(r"ledger(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
# Third-party modules a test under the leaf's ``tests`` folder may import.
LEAF_TEST_MODULES = frozenset({"pytest"})
LEAF_UNRESOLVED = {
    UNRESOLVED_IMPORT: "imports a module by a name the check cannot resolve",
    UNRESOLVED_LOAD: "loads a module from a path the check cannot resolve",
}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Layer:
    level: int
    name: str | None = None
    loop_recipe: bool = False
    core: bool = False
    vendored: str | None = None


@dataclass(frozen=True, order=True)
class Reference:
    source: str
    line: int
    target: str


def _tracked_files(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, capture_output=True, check=False
    )
    if result.returncode != 0:
        raise ConfigError("git ls-files failed")
    return sorted(os.fsdecode(item) for item in result.stdout.split(b"\0") if item)


def _layer_value(key: str, value: Any, *, named: bool) -> Layer:
    if not named:
        if type(value) is not int or value not in (2, 3):
            raise ConfigError(f"malformed layers.json: invalid layer entry {key!r}")
        return Layer(value)
    if (
        not isinstance(value, dict)
        or not {"level", "name"} <= set(value) <= _LAYER_FIELDS
        or type(value["level"]) is not int
        or value["level"] not in (2, 3)
        or value["name"] not in LAYER_NAMES
        or ("loop_recipe" in value and type(value["loop_recipe"]) is not bool)
        or ("core" in value and type(value["core"]) is not bool)
        or ("vendored" in value and value["vendored"] not in VENDORED_VALUES)
    ):
        raise ConfigError(f"malformed layers.json: invalid layer entry {key!r}")
    if value.get("core") is False:
        raise ConfigError(
            f"malformed layers.json: core is absent or true, never false ({key})"
        )
    loop_recipe = bool(value.get("loop_recipe", False))
    if loop_recipe and value["name"] != "jobs":
        raise ConfigError(
            f"malformed layers.json: loop_recipe is only valid on jobs ({key})"
        )
    core = bool(value.get("core", False))
    vendored = value.get("vendored")
    leaf_entry = key.rstrip("/") == LEDGER_LEAF or key.startswith(LEDGER_LEAF + "/")
    stripped = key.rstrip("/")
    job_host_entry = any(
        stripped == folder or stripped.startswith(folder + "/") for folder in JOB_HOST_FOLDERS
    )
    if vendored == VENDORED_JOB_HOST and core:
        raise ConfigError(
            f'malformed layers.json: {key} is tagged both core and "vendored": '
            f'"{VENDORED_JOB_HOST}"; the job-host leaf is never core-carried'
        )
    if vendored in (VENDORED_LANES, VENDORED_JOINT) and core:
        raise ConfigError(
            f'malformed layers.json: {key} is tagged both core and "vendored": '
            f'"{vendored}"; the {vendored} leaf is never core-carried'
        )
    if vendored == VENDORED_JOB_HOST and not job_host_entry:
        raise ConfigError(
            f'malformed layers.json: "vendored": "{VENDORED_JOB_HOST}" is only valid '
            f"at or under {' or '.join(JOB_HOST_FOLDERS)} ({key})"
        )
    if vendored == VENDORED_CORE and core:
        raise ConfigError(
            f'malformed layers.json: {key} is tagged both core and "vendored": '
            f'"{VENDORED_CORE}"; the two are never together'
        )
    if vendored == VENDORED_CORE and leaf_entry:
        raise ConfigError(
            f"malformed layers.json: {key} is the vendored ledger, not vendored core; "
            f'tag it "vendored": "{VENDORED_LEDGER}"'
        )
    if vendored == VENDORED_LEDGER and not leaf_entry:
        raise ConfigError(
            f"malformed layers.json: vendored is only valid on {LEDGER_LEAF} ({key})"
        )
    if core and leaf_entry:
        raise ConfigError(
            f"malformed layers.json: {key} is the vendored ledger, not core; "
            f'tag it "vendored": "{VENDORED_LEDGER}"'
        )
    if vendored == VENDORED_JOB_HOST:
        if "loop_recipe" in value:
            raise ConfigError(
                f'malformed layers.json: "vendored": "job-host" and loop_recipe are never together ({key})'
            )
        if value.get("name") == "jobs":
            raise ConfigError(
                f'malformed layers.json: "vendored": "job-host" is not valid on jobs ({key})'
            )
        if value.get("level") == 3:
            raise ConfigError(
                f'malformed layers.json: "vendored": "job-host" is not valid on level 3 ({key})'
            )
    return Layer(value["level"], value["name"], loop_recipe, core, vendored)


def _load_manifest(
    root: Path, *, report_maps: dict[str, dict[str, str]] | None = None
) -> tuple[dict[str, Layer], list[dict[str, str]]]:
    path = root / "layers.json"
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"malformed layers.json: {exc}") from exc
    tracked = _tracked_files(root) if isinstance(raw, dict) and ("parts" in raw or "cuts" in raw) else []
    return _parse_manifest(raw, tracked, report_maps)


def _parse_manifest(raw, tracked, report_maps):
    if not isinstance(raw, dict):
        raise ConfigError("malformed layers.json: expected version, layers, and allow")
    keys = set(raw)
    allowed_keys = {"version", "layers", "allow"}
    if "names" in keys:
        allowed_keys.add("names")
    allowed_keys |= keys & {"parts", "cuts"}
    unknown = keys - allowed_keys
    if unknown:
        raise ConfigError(f"malformed layers.json: unknown key {sorted(unknown)[0]!r}")
    if keys != allowed_keys:
        raise ConfigError("malformed layers.json: expected version, layers, and allow")
    if (
        type(raw["version"]) is not int
        or raw["version"] != 1
        or not isinstance(raw["layers"], dict)
        or not isinstance(raw["allow"], list)
    ):
        raise ConfigError("malformed layers.json: invalid version, layers, or allow")
    named = "names" in raw
    if named and raw["names"] != list(LAYER_NAMES):
        raise ConfigError("malformed layers.json: invalid names")

    if "parts" in raw or "cuts" in raw:
        parts = _part_map(raw.get("parts", {}), "parts", tracked)
        cuts = raw.get("cuts", {})
        if not isinstance(cuts, dict):
            raise ConfigError("malformed layers.json: invalid cuts")
        validated = {"": parts}
        for name, mapping in cuts.items():
            if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                raise ConfigError(f"malformed layers.json: invalid {('cuts.' + name)!r}")
            validated[name] = _part_map(mapping, f"cuts.{name}", tracked)
        if report_maps is not None:
            report_maps.update(validated)

    layers: dict[str, Layer] = {}
    for key, value in raw["layers"].items():
        if (
            not isinstance(key, str)
            or not key
            or key.startswith("/")
            or ".." in PurePosixPath(key).parts
        ):
            raise ConfigError(f"malformed layers.json: invalid layer entry {key!r}")
        layers[key.rstrip("/")] = _layer_value(key, value, named=named)

    for key in sorted(layers):
        layer = layers[key]
        if not (layer.core or layer.vendored in CORE_CARRIED_VENDORED):
            continue
        parent = key.rpartition("/")[0]
        while parent:
            if parent in layers and layers[parent].vendored in LEAF_VENDORED:
                raise ConfigError(
                    f"malformed layers.json: core-carried entry {key} is nested under "
                    f'"vendored": "{layers[parent].vendored}" entry {parent}'
                )
            parent = parent.rpartition("/")[0]

    allow: list[dict[str, str]] = []
    required = {"from", "to", "reason", "follow_up"}
    for index, entry in enumerate(raw["allow"]):
        if (
            not isinstance(entry, dict)
            or set(entry) != required
            or any(not isinstance(entry[key], str) or not entry[key].strip() for key in required)
            or (
                entry["to"] != UNRESOLVED
                and (entry["to"] not in layers or layers[entry["to"]].level != 3)
            )
        ):
            raise ConfigError(f"malformed layers.json: invalid allow entry {index}")
        allow.append(entry)
    return layers, allow


def _part_map(value: Any, label: str, files: list[str]) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError(f"malformed layers.json: invalid {label!r}")
    result = {}
    for key, part in value.items():
        if (
            not key or key.startswith("/") or ".." in PurePosixPath(key).parts
            or not isinstance(part, str) or part not in PART_NAMES
        ):
            raise ConfigError(f"malformed layers.json: invalid {(label + '.' + key)!r}")
        key = key.rstrip("/")
        if not any(path == key or path.startswith(key + "/") for path in files):
            raise ConfigError(f"malformed layers.json: {(label + '.' + key)!r} matches no tracked file")
        result[key] = part
    return result


def _legacy_component(path: str) -> str | None:
    parts = PurePosixPath(path).parts
    if not parts:
        return None
    if parts[0] in _LEGACY_ROOTS and len(parts) >= 2:
        return "/".join(parts[:2])
    if parts[0] in _LEGACY_DIRS:
        return parts[0]
    return None


def _component(path: str) -> str | None:
    parts = PurePosixPath(path).parts
    if not parts:
        return None
    if parts[0] in {"skills", "integrations", "agents", "jobs"} and len(parts) >= 2:
        return "/".join(parts[:2])
    if parts[0] in _TAGGED_DIRS:
        return parts[0]
    if len(parts) == 1 and (
        parts[0] in PINNED_UPSTREAMS
        or (parts[0].startswith("test-") and parts[0].endswith(".sh"))
    ):
        return parts[0]
    return None


def _layer_path(path: Path, root: Path, layers: dict[str, Layer]) -> str | None:
    try:
        relative = path.resolve(strict=False).relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    candidates = [
        key for key in layers
        if (relative == key and key not in {"jobs", "skills", "integrations", "agents"})
        or relative.startswith(key + "/")
    ]
    return max(candidates, key=len) if candidates else None


def _resolved_layer(path: str, layers: dict[str, Layer]) -> Layer | None:
    candidates = [key for key in layers if path == key or path.startswith(key + "/")]
    if not candidates:
        return None
    return layers[max(candidates, key=len)]


def _validate_coverage(files: list[str], layers: dict[str, Layer]) -> None:
    components = sorted({component for path in files if (component := _component(path))})
    for component in components:
        if component not in layers and _resolved_layer(component, layers) is None:
            raise ConfigError(f"unmapped directory: {component}")


def _validate_named_entries(files: list[str], layers: dict[str, Layer]) -> None:
    if all(layer.name is None for layer in layers.values()):
        return
    for key, layer in layers.items():
        if layer.name is None:
            continue
        if not any(path == key or path.startswith(key + "/") for path in files):
            raise ConfigError(f"layer entry matches no tracked file: {key}")

def _job_host_pin(root: Path, layers: dict[str, Layer], files: list[str]) -> list[str]:
    """Hold the nearest job-host tags and the shared pin manifest to each other."""
    try:
        os.lstat(root / JOB_HOST_VENDOR_PIN)
    except FileNotFoundError:
        if any(layer.vendored == VENDORED_JOB_HOST for layer in layers.values()):
            print(
                f"notice: no {JOB_HOST_VENDOR_PIN}; the job-host pin rules were skipped",
                file=sys.stderr,
            )
        return []
    except OSError as exc:
        raise ConfigError(f"{JOB_HOST_VENDOR_PIN}: unreadable: {exc}") from exc
    try:
        path = Path(__file__).resolve().with_name("check-job-host-vendor.py")
        spec = importlib.util.spec_from_file_location("layer_job_host_check", path)
        if spec is None:
            raise ImportError(f"cannot load {path}")
        entry = importlib.util.module_from_spec(spec)
        exec(compile(path.read_bytes(), str(path), "exec"), entry.__dict__)
        manifest = entry.vendor_check().read_pin(root).manifest
    except Exception as exc:
        raise ConfigError(f"{JOB_HOST_VENDOR_PIN}: {exc}") from exc
    tagged = {
        path for path in files
        if (layer := _resolved_layer(path, layers)) is not None
        and layer.vendored == VENDORED_JOB_HOST
    }
    problems = [
        f"job_host_manifest_missing {path}" for path in sorted(tagged - manifest.keys())
    ]
    tracked = set(files)
    for path in sorted(manifest):
        layer = _resolved_layer(path, layers)
        if layer is None or layer.vendored != VENDORED_JOB_HOST:
            problems.append(f"job_host_manifest_untagged {path}")
        if path not in tracked:
            problems.append(f"job_host_manifest_untracked {path}")
    return problems


def _lanes_pin(root: Path, layers: dict[str, Layer], files: list[str]) -> list[str]:
    """Hold the lanes pin, the lanes ownership rule and the file-level lanes
    tags to one set (see the module docstring)."""
    tagged = sorted(key for key, layer in layers.items() if layer.vendored == VENDORED_LANES)
    try:
        os.lstat(root / LANES_VENDOR_PIN)
    except FileNotFoundError:
        if tagged:
            raise ConfigError(
                f'{LANES_VENDOR_PIN}: absent while {tagged[0]} is tagged "vendored": '
                f'"{VENDORED_LANES}"; a lanes tag is held to the pin, never skipped'
            ) from None
        return []
    except OSError as exc:
        raise ConfigError(f"{LANES_VENDOR_PIN}: unreadable: {exc}") from exc
    try:
        path = Path(__file__).resolve().with_name("check-lanes-vendor.py")
        spec = importlib.util.spec_from_file_location("layer_lanes_check", path)
        if spec is None:
            raise ImportError(f"cannot load {path}")
        entry = importlib.util.module_from_spec(spec)
        exec(compile(path.read_bytes(), str(path), "exec"), entry.__dict__)
        pinned = set(entry.vendor_check().read_pin(root).manifest)
        expected = entry.members(root)
    except Exception as exc:
        raise ConfigError(f"{LANES_VENDOR_PIN}: {exc}") from exc
    problems = [
        f"{LANES_MEMBERSHIP} {path}: in {LANES_VENDOR_PIN} but not a tracked file the lanes "
        "part owns outside the core pin"
        for path in sorted(pinned - expected)
    ]
    problems += [
        f"{LANES_MEMBERSHIP} {path}: a tracked file the lanes part owns outside the core pin "
        f"that {LANES_VENDOR_PIN} does not list"
        for path in sorted(expected - pinned)
    ]
    for path in sorted(pinned):
        layer = layers.get(path)
        if layer is None or layer.vendored != VENDORED_LANES:
            problems.append(
                f'{LANES_MEMBERSHIP} {path}: its own layers.json entry is not tagged "vendored": '
                f'"{VENDORED_LANES}"'
            )
    for key in tagged:
        if key not in pinned:
            problems.append(
                f'{LANES_MEMBERSHIP} {key}: tagged "vendored": "{VENDORED_LANES}" but not in '
                f"{LANES_VENDOR_PIN}"
            )
    return problems


def _pin_manifest(pin: Path) -> set[str]:
    """The manifest paths of core-vendor.pin; any line outside the grammar
    (see CORE_VENDOR_PIN above) refuses the check by line number."""
    try:
        lines = pin.read_text(encoding="utf-8").split("\n")
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"{CORE_VENDOR_PIN}: unreadable: {exc}") from exc
    if lines and lines[-1] == "":
        lines.pop()
    expected = [_PIN_REPO, _PIN_TAG, _PIN_SHA]
    paths: list[str] = []
    stage = "header"
    for number, line in enumerate(lines, 1):
        where = f"{CORE_VENDOR_PIN}:{number}"
        if stage == "header" and (line == "" or line.startswith("#")):
            continue
        if stage == "header":
            stage = "fields"
        if stage == "fields":
            if not expected[0].fullmatch(line):
                raise ConfigError(f"{where}: expected {expected[0].pattern.split(' ')[0]} line, got {line!r}")
            expected.pop(0)
            if not expected:
                stage = "trees"
            continue
        if stage == "trees" and _PIN_TREE.fullmatch(line):
            continue
        stage = "manifest"
        match = _PIN_MANIFEST.fullmatch(line)
        if match is None or any(part in (".", "..") for part in match.group(1).split("/")):
            raise ConfigError(f"{where}: not a manifest line (<40-hex blob> <path>): {line!r}")
        path = match.group(1)
        if paths and path <= paths[-1]:
            raise ConfigError(f"{where}: manifest path {path} is out of order or repeated")
        paths.append(path)
    if expected or not paths:
        raise ConfigError(f"{CORE_VENDOR_PIN}: no manifest lines after repo, tag and sha")
    return set(paths)


def _regular_source(root: Path, relative: str) -> bool:
    """Whether the manifest source ``relative`` exists under ``root``, read
    with ``lstat`` component by component and never followed. A symlink at
    any component, or a final component that is not a regular file, refuses
    the check by name; a missing component means the source is absent."""
    path = root
    parts = PurePosixPath(relative).parts
    for index, part in enumerate(parts):
        path = path / part
        shown = "/".join(parts[: index + 1])
        try:
            mode = path.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError as exc:
            raise ConfigError(f"{relative}: unreadable: {exc}") from exc
        if stat.S_ISLNK(mode):
            raise ConfigError(
                f"{relative}: refused: {shown} is a symlink; the manifest source "
                "is never followed through a link"
            )
        if index == len(parts) - 1:
            if not stat.S_ISREG(mode):
                raise ConfigError(f"{relative}: refused: not a regular file")
        elif not stat.S_ISDIR(mode):
            return False
    return True


def _core_manifest(root: Path) -> set[str] | None:
    """The core manifest (see the module docstring), or None when neither
    source exists. A source that exists but cannot be read, is a symlink or
    is not a regular file refuses."""
    pin = root / CORE_VENDOR_PIN
    if _regular_source(root, CORE_VENDOR_PIN):
        return _pin_manifest(pin)
    script = root / CORE_MANIFEST_SCRIPT
    if not _regular_source(root, CORE_MANIFEST_SCRIPT):
        return None
    try:
        result = subprocess.run(
            [sys.executable, str(script), "--print"],
            cwd=root, capture_output=True, text=True, check=False,
        )
    except OSError as exc:
        raise ConfigError(f"{CORE_MANIFEST_SCRIPT} --print could not run: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()
        raise ConfigError(
            f"{CORE_MANIFEST_SCRIPT} --print failed (exit {result.returncode})"
            + (f": {detail[-1]}" if detail else "")
        )
    paths = result.stdout.splitlines()
    for path in paths:
        parts = PurePosixPath(path).parts
        if not path or path.startswith("/") or ".." in parts or path != path.strip():
            raise ConfigError(f"{CORE_MANIFEST_SCRIPT} --print printed a non-path line: {path!r}")
    return set(paths)


def _core_manifest_problems(
    files: list[str], layers: dict[str, Layer], root: Path
) -> list[str]:
    """Hold the vendored-core tags and the manifest to each other (see the
    module docstring)."""
    vendored_core = sorted(
        key for key, layer in layers.items() if layer.vendored == VENDORED_CORE
    )
    manifest = _core_manifest(root)
    if manifest is None:
        if vendored_core:
            raise ConfigError(
                f'core manifest unavailable: {vendored_core[0]} is tagged "vendored": '
                f'"{VENDORED_CORE}" but neither {CORE_VENDOR_PIN} nor '
                f"{CORE_MANIFEST_SCRIPT} exists to check it against"
            )
        print(
            f"notice: no {CORE_VENDOR_PIN} and no {CORE_MANIFEST_SCRIPT}; "
            "the core manifest rules were skipped",
            file=sys.stderr,
        )
        return []
    problems: list[str] = []
    for key in vendored_core:
        for path in files:
            if (path == key or path.startswith(key + "/")) and path not in manifest:
                problems.append(
                    f"malformed layers.json: {key} is tagged vendored core but "
                    f"{path} is not in the manifest"
                )
    for path in sorted(manifest):
        layer = _resolved_layer(path, layers)
        if layer is None or (not layer.core and layer.vendored not in CORE_CARRIED_VENDORED):
            problems.append(f"{CORE_MANIFEST_UNTAGGED} {path}")
    return problems


def _core_standards_problems(
    files: list[str], layers: dict[str, Layer], root: Path
) -> list[str]:
    """Hold the one core standards folder to its rule.

    Exactly one core-tagged entry must be named ``standards``; it must be a
    real directory (not a file or a symlink) holding at least one tracked file
    beneath it (a submodule at that path does not count), and no other tracked
    directory may carry that name.
    """
    problems: list[str] = []
    standards = sorted(
        key for key, layer in layers.items()
        if layer.core and PurePosixPath(key).name == CORE_STANDARDS_DIR
    )
    if not standards:
        problems.append(
            "missing core standards folder: no core-tagged entry is named standards"
        )
    if len(standards) > 1:
        problems.append("second core standards folder tagged: " + ", ".join(standards))
    for key in standards:
        if not any(path.startswith(key + "/") for path in files):
            problems.append(f"core standards folder holds no tracked file: {key}")
        location = root / key
        if (
            location.is_symlink()
            or not location.is_dir()
            or location.resolve() != root.resolve() / key
        ):
            problems.append(f"core standards folder is not a real directory in the repository: {key}")
    seen: set[str] = set()
    for path in files:
        parts = PurePosixPath(path).parts
        for index, part in enumerate(parts[:-1]):
            directory = "/".join(parts[: index + 1])
            if part == CORE_STANDARDS_DIR and directory not in standards and directory not in seen:
                seen.add(directory)
                problems.append(f"second standards folder: {directory}")
    return problems


def _core_reach_problems(
    files: list[str], layers: dict[str, Layer], root: Path
) -> list[str]:
    """Report every reference from a core file to something outside the core.

    A file is core when its nearest layer entry is core-tagged. It may reach
    other core files and the pinned upstream skills; any other layer entry, a
    resolved path that lands on a tracked repository path covered by no layer
    entry, a form the check reads but cannot resolve, or a literal
    instance-standards path is a reach outside the core. A core file the
    check cannot read as UTF-8 text fails by name.
    """
    outside_core = lambda target: (
        not layers[target].core
        and target not in PINNED_UPSTREAMS
        and layers[target].vendored != VENDORED_LEDGER
    )
    tracked = set(files)
    tracked_dirs = {
        "/".join(PurePosixPath(path).parts[:index])
        for path in files
        for index in range(1, len(PurePosixPath(path).parts))
    }
    core_file = {
        path: (
            (layer := _resolved_layer(path, layers)) is not None
            and (
                layer.core
                or path in PINNED_UPSTREAMS
                or layer.vendored == VENDORED_LEDGER
            )
        )
        for path in files
    }

    def unmapped(path: Path) -> str | None:
        """Name a tracked in-repository path that no layer entry covers.

        A folder no entry covers counts only when it holds a file outside
        the core, so a folder whose files are all core passes; a reach into
        a mixed folder must name the mapped file it wants instead.
        """
        try:
            relative = path.resolve(strict=False).relative_to(root.resolve()).as_posix()
        except ValueError:
            return None
        if relative == ".":
            return None
        if relative in tracked:
            return relative
        if relative in tracked_dirs:
            prefix = relative + "/"
            if all(core_file[name] for name in files if name.startswith(prefix)):
                return None
            return relative
        return None

    problems: list[str] = []
    for path in files:
        layer = _resolved_layer(path, layers)
        if layer is None or not layer.core:
            continue
        text = _read_text(root, path)
        if text is None:
            problems.append(f"{path}:1: core file cannot be read as UTF-8 text")
            continue
        references: set[Reference] = set()
        profile_problems: list[str] = []
        read_text = text
        if path.startswith(INSTALL_PROFILES + "/"):
            read_text = _without_profile_exclusions(text, layers)
            references |= _profile_references(
                text, path, root, files, layers, outside_core, unmapped, profile_problems
            )
        references |= _text_references(
            read_text,
            path,
            root,
            layers,
            outside_core,
            include_unresolved=True,
            prose_filter=True,
            unmapped=unmapped,
            read_shell_source=False,
        )
        if _is_shell(path, text):
            references |= _core_shell_references(
                text, path, root, layers, outside_core, unmapped, tracked | tracked_dirs
            )
        observed: list[tuple[int, str, Path | None]] = []
        if path.endswith(".py"):
            references |= _python_references(
                text,
                path,
                root,
                layers,
                outside_core,
                unmapped=unmapped,
                dynamic=True,
                tracked_files=frozenset(tracked),
                observe=lambda line, kind, value: observed.append((line, kind, value)),
            )
        problems.extend(_ledger_text_problems(text, path, root))
        if path.endswith(".py"):
            problems.extend(_ledger_python_problems(text, path, root, observed))
            problems.extend(_sys_path_write_problems(text, path))
        for ref in sorted(references):
            message = CORE_MESSAGES.get(ref.target)
            if message is not None:
                problems.append(f"{ref.source}:{ref.line}: {message}")
            elif ref.target in tracked_dirs and ref.target not in layers:
                problems.append(
                    f"{ref.source}:{ref.line}: core file references {ref.target}, "
                    "a folder no layer entry covers that holds files outside the core"
                )
            elif ref.target not in layers:
                problems.append(
                    f"{ref.source}:{ref.line}: core file references {ref.target}, "
                    "which no layer entry covers"
                )
            else:
                problems.append(
                    f"{ref.source}:{ref.line}: core file references non-core path {ref.target}"
                )
        problems.extend(profile_problems)
        for number, line in enumerate(text.splitlines(), 1):
            if STANDARDS_LITERAL in line:
                problems.append(
                    f"{path}:{number}: core file names a literal {STANDARDS_LITERAL} "
                    "path; reach standards through the resolver"
                )
    return problems


def _shown(value: Path, root: Path) -> str:
    normal = Path(os.path.normpath(value))
    try:
        relative = normal.relative_to(Path(os.path.normpath(root.resolve())))
    except ValueError:
        try:
            relative = normal.relative_to(Path(os.path.normpath(root)))
        except ValueError:
            return normal.as_posix()
    return relative.as_posix()


def _in_ledger_leaf(relative: str) -> bool:
    return relative == LEDGER_LEAF or relative.startswith(LEDGER_LEAF + "/")


def _names_other_ledger(parts: list[str]) -> bool:
    """Whether path components name ledger code (``.local/share/ledger`` is data)."""
    for index, part in enumerate(parts):
        if part not in LEDGER_CODE_NAMES:
            continue
        if part == "ledger" and tuple(parts[max(0, index - 2):index]) == LEDGER_DATA_PARENT:
            continue
        return True
    return False


def _ledger_reach(value: Path, root: Path) -> bool:
    """Whether a resolved path reaches ledger code other than the vendored copy."""
    shown = _shown(value, root)
    if not Path(shown).is_absolute() and _in_ledger_leaf(shown):
        return False
    return _names_other_ledger(shown.split("/"))


def _ledger_text_problems(text: str, source_name: str, root: Path) -> list[str]:
    """Path-shaped words in a core file that name ledger code outside the copy."""
    problems: list[str] = []
    prefix = LEDGER_LEAF.split("/")
    for number, line in enumerate(text.splitlines(), 1):
        for match in LEDGER_TEXT_WORD.finditer(line):
            word = match.group(0).rstrip(".")
            if "/" not in word:
                continue
            parts = word.split("/")
            if not _names_other_ledger(parts):
                continue
            if parts[: len(prefix)] == prefix:
                continue
            if (
                LEDGER_TEXT_VARIABLE.fullmatch(parts[0])
                and parts[1 : 1 + len(prefix)] == prefix
            ):
                continue
            if parts[0] in {".", ".."}:
                landed = _shown((root / source_name).parent / word, root)
                if not Path(landed).is_absolute() and _in_ledger_leaf(landed):
                    continue
            problems.append(
                f"{source_name}:{number}: core file reaches ledger code at {word}, "
                f"outside the vendored copy {LEDGER_LEAF}"
            )
    return problems


def _imports_ledger(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            alias.name.split(".")[0] == "ledger" for alias in node.names
        ):
            return True
        if (
            isinstance(node, ast.ImportFrom)
            and not node.level
            and node.module
            and node.module.split(".")[0] == "ledger"
        ):
            return True
        if isinstance(node, ast.Call):
            for argument in [*node.args, *(keyword.value for keyword in node.keywords)]:
                elements = (
                    argument.elts if isinstance(argument, (ast.List, ast.Tuple)) else [argument]
                )
                for element in elements:
                    if (
                        isinstance(element, ast.Constant)
                        and isinstance(element.value, str)
                        and LEDGER_MODULE.fullmatch(element.value)
                    ):
                        return True
    return False


def _ledger_python_problems(
    text: str,
    source_name: str,
    root: Path,
    observed: list[tuple[int, str, Path | None]],
) -> list[str]:
    """Resolved paths and ``sys.path`` additions of a core Python file that
    reach, or could supply, ledger code other than the vendored copy."""
    problems: set[tuple[int, str]] = set()
    imports = _imports_ledger(ast.parse(text, filename=source_name))
    library = Path(os.path.normpath(root / LIB_IMPORT_ROOT))
    for line, kind, value in observed:
        if value is not None and _ledger_reach(value, root):
            problems.add(
                (line, f"core file reaches ledger code at {_shown(value, root)}, "
                       f"outside the vendored copy {LEDGER_LEAF}")
            )
        if kind != "sys.path" or not imports:
            continue
        if value is None:
            problems.add(
                (line, "core file imports ledger after a sys.path addition the check "
                       f"cannot resolve; the ledger loads only from {LEDGER_LEAF}")
            )
            continue
        folder = Path(os.path.normpath(value))
        shown = _shown(folder, root)
        if folder == library or Path(os.path.normpath(root.resolve() / LIB_IMPORT_ROOT)) == folder:
            continue
        inside = not Path(shown).is_absolute()
        if inside and not (folder / "ledger").exists() and not (folder / "ledger.py").exists():
            continue
        problems.add(
            (line, f"core file imports ledger with sys.path addition {shown}, which can "
                   f"supply a ledger other than {LEDGER_LEAF}")
        )
    return [f"{source_name}:{line}: {message}" for line, message in sorted(problems)]


# Methods of ``sys.path`` that only read it; any other method call is a write.
_SYS_PATH_READS = frozenset({"copy", "count", "index"})


def _sys_path_write_problems(text: str, source_name: str) -> list[str]:
    """Every write to ``sys.path`` in a core Python file other than the
    ``sys.path.insert`` and ``sys.path.append`` calls the core rule reads.

    The core rule judges what an ``insert`` or ``append`` adds; any other
    write could add a folder it never sees (``extend``, ``+=``, a slice, an
    alias, ``site.addsitedir``), so it fails closed by name.
    """
    tree = ast.parse(text, filename=source_name)
    bindings = _import_bindings(tree)

    def names(node: ast.AST) -> set[str]:
        found = set(_qualified(node, bindings))
        if isinstance(node, ast.Name) and node.id in {"sys", "site"} and node.id not in bindings:
            found.add(node.id)
        if isinstance(node, ast.Attribute):
            found |= {f"{base}.{node.attr}" for base in names(node.value)}
        return found

    def is_sys_path(node: ast.AST) -> bool:
        return "sys.path" in names(node)

    def plain(node: ast.AST) -> bool:
        """``sys.path`` spelled as the attribute ``path`` of the name ``sys``."""
        return (
            isinstance(node, ast.Attribute)
            and node.attr == "path"
            and isinstance(node.value, ast.Name)
            and node.value.id == "sys"
        )

    def targets(node: ast.AST) -> list[ast.AST]:
        if isinstance(node, (ast.Tuple, ast.List)):
            return [leaf for element in node.elts for leaf in targets(element)]
        if isinstance(node, ast.Starred):
            return targets(node.value)
        return [node]

    def written(node: ast.AST) -> bool:
        if is_sys_path(node):
            return True
        return isinstance(node, ast.Subscript) and is_sys_path(node.value)

    problems: set[tuple[int, str]] = set()

    def fail(node: ast.AST, form: str) -> None:
        problems.add((node.lineno, form))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and is_sys_path(func.value):
                if func.attr in {"insert", "append"} and plain(func.value):
                    continue
                if func.attr in _SYS_PATH_READS:
                    continue
                if func.attr in {"insert", "append"}:
                    fail(node, f"sys.path.{func.attr} through another binding")
                else:
                    fail(node, f"sys.path.{func.attr}()")
            elif "site.addsitedir" in names(func):
                fail(node, "site.addsitedir()")
            elif (
                isinstance(func, ast.Name)
                and func.id in {"setattr", "delattr"}
                and len(node.args) >= 2
                and "sys" in names(node.args[0])
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == "path"
            ):
                fail(node, f"{func.id}(sys, 'path')")
        elif isinstance(node, ast.AugAssign):
            if written(node.target):
                fail(node, "an augmented assignment to sys.path")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            assigned = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(written(leaf) for target in assigned for leaf in targets(target)):
                fail(node, "an assignment to sys.path or an item or slice of it")
            elif node.value is not None and is_sys_path(node.value):
                fail(node, "sys.path bound to another name")
        elif isinstance(node, ast.NamedExpr):
            if is_sys_path(node.value):
                fail(node, "sys.path bound to another name")
        elif isinstance(node, ast.Delete):
            if any(written(leaf) for target in node.targets for leaf in targets(target)):
                fail(node, "a del of sys.path or an item or slice of it")
        elif isinstance(node, (ast.Name, ast.Attribute)) and is_sys_path(node) and not plain(node):
            fail(node, "sys.path through another binding")
    return [
        f"{source_name}:{line}: core file writes sys.path with {form}, which the check "
        "cannot follow; add a folder only with sys.path.insert or sys.path.append"
        for line, form in sorted(problems)
    ]


def _leaf_problems(files: list[str], root: Path) -> list[str]:
    """Report every reach from a ledger-leaf file outside the leaf folder.

    The leaf may reach only itself and the standard library; see the module
    docstring for the forms read. A repository without the folder has no
    leaf, so the rule then reports nothing.
    """
    prefix = LEDGER_LEAF + "/"
    leaf_files = [path for path in files if path.startswith(prefix)]
    if not leaf_files:
        return []
    stdlib = getattr(sys, "stdlib_module_names", None)
    if stdlib is None:
        raise ConfigError("the ledger leaf rule needs Python 3.10 or newer")
    repo = root.resolve()
    leaf = repo / LEDGER_LEAF
    import_root = leaf.parent
    layers = {LEDGER_LEAF: Layer(2)}
    tracked = frozenset(files)

    def inside(path: Path) -> bool:
        resolved = path.resolve(strict=False)
        return resolved == leaf or leaf in resolved.parents

    def outside(path: Path) -> str | None:
        """The repository path ``path`` names when it is outside the leaf."""
        resolved = path.resolve(strict=False)
        if resolved == import_root or inside(resolved):
            return None
        try:
            return resolved.relative_to(repo).as_posix()
        except ValueError:
            return None

    def resolves_in_repo(top: str, roots: list[Path]) -> bool:
        return any(
            (base / top).exists() or (base / f"{top}.py").exists() for base in roots
        )

    def module_at(base: Path, top: str) -> Path | None:
        for candidate in (base / top, base / f"{top}.py"):
            if candidate.exists():
                return candidate
        return None

    def shadow(top: str, source: Path) -> tuple[str, str] | None:
        """The inside and outside modules an absolute ``top`` names, if both exist."""
        outer = module_at(import_root, top)
        if outer is None or inside(outer):
            return None
        for base in dict.fromkeys((source.parent, leaf)):
            inner = module_at(base, top)
            if inner is not None and inside(inner):
                return (
                    inner.resolve(strict=False).relative_to(repo).as_posix(),
                    outer.resolve(strict=False).relative_to(repo).as_posix(),
                )
        return None

    problems: list[str] = []
    for path in leaf_files:
        is_test = path.startswith(prefix + "tests/")
        text = _read_text(root, path)
        if text is None:
            if not is_test:
                problems.append(f"{path}:1: ledger leaf file cannot be read as UTF-8 text")
            continue
        if path.endswith(".py"):
            # Python imports a leaf module as ``ledger.<module>`` with
            # ``skills/_lib`` on the import path, so its own folder is no
            # absolute-import root; pytest puts a test's folder on the path.
            references = _python_references(
                text,
                path,
                root,
                layers,
                lambda _target: False,
                unmapped=outside,
                dynamic=True,
                tracked_files=tracked,
                absolute_roots=None if is_test else [root / LIB_IMPORT_ROOT],
            )
            for ref in sorted(references):
                message = LEAF_UNRESOLVED.get(ref.target)
                if message is not None:
                    if not is_test:
                        problems.append(f"{ref.source}:{ref.line}: ledger leaf file {message}")
                    continue
                problems.append(
                    f"{ref.source}:{ref.line}: ledger leaf file references {ref.target}, "
                    f"outside {LEDGER_LEAF}"
                )
            source = repo / path
            roots = [repo, source.parent, import_root] if is_test else [import_root]
            for node in ast.walk(ast.parse(text, filename=path)):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    top = name.split(".", 1)[0]
                    shadowed = shadow(top, source)
                    if shadowed is not None:
                        problems.append(
                            f"{path}:{node.lineno}: ledger leaf file imports {name}, a name "
                            f"that is both {shadowed[0]} inside {LEDGER_LEAF} and "
                            f"{shadowed[1]} outside it"
                        )
                    if top in stdlib or top == "__future__":
                        continue
                    if is_test and top in LEAF_TEST_MODULES:
                        continue
                    if resolves_in_repo(top, roots):
                        # Judged above by where it resolves.
                        continue
                    problems.append(
                        f"{path}:{node.lineno}: ledger leaf file imports {name}, which is "
                        f"neither the standard library nor a module in {LEDGER_LEAF}"
                    )
        if is_test:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            for match in PATH_REFERENCE.finditer(line):
                target = match.group(1).rstrip(".,:;)'\"`")
                if target in _BARE_PROSE_ROOTS:
                    continue
                if target in PATH_ROOTS and _is_prose_word(line, match):
                    continue
                if target == LEDGER_LEAF or target.startswith(prefix):
                    continue
                # Bare ledger-repo spelling of a tracked leaf file, not
                # tests/ only: ``ledger/<path>`` whose leaf form
                # ``skills/_lib/ledger/<path>`` is tracked. The exemption
                # applies only when ledger/ is at the start of the line, or
                # the character just before it is whitespace or quote or
                # bracket punctuation (the quote, backtick, parenthesis,
                # square-bracket, curly-brace and angle-bracket characters).
                # Every other predecessor, ASCII or not, gets no exemption.
                ledger_at = match.start() - 7
                if (
                    ledger_at >= 0
                    and line[ledger_at : match.start()] == "ledger/"
                    and (
                        ledger_at == 0
                        or line[ledger_at - 1].isspace()
                        or line[ledger_at - 1]
                        in frozenset(
                            ["'", '"', '`', '(', ')', '[', ']', '{', '}', '<', '>']
                        )
                    )
                    and f"{prefix}{target}" in tracked
                ):
                    continue
                problems.append(
                    f"{path}:{number}: ledger leaf file names {target}, outside {LEDGER_LEAF}"
                )
    return problems


def _profile_references(
    text: str,
    source_name: str,
    root: Path,
    files: list[str],
    layers: dict[str, Layer],
    match_target: Callable[[str], bool],
    unmapped: Callable[[Path], str | None],
    problems: list[str],
) -> set[Reference]:
    """Read the folder entries and exclusions of one core install profile.

    A ``<dir>/`` entry ships every tracked file under the folder except the
    paths the profile's ``exclude:`` lines name (one ending in ``/`` covers
    everything under it) and a ``tests`` folder directly below the entry, so
    each shipped file is a reference on the entry's line. An exclusion that
    no folder entry of the profile ships is reported into ``problems``.
    """
    references: set[Reference] = set()
    folders: list[tuple[int, str]] = []
    exclusions: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), 1):
        entry = line.split("|", 1)[0].strip()
        if not entry or entry.startswith("#") or entry.startswith("upstream:"):
            continue
        if entry.startswith("exclude:"):
            exclusions.append((number, entry[len("exclude:"):]))
        elif entry.endswith("/"):
            folders.append((number, entry.rstrip("/")))

    def excluded(name: str) -> bool:
        return any(
            name == path or (path.endswith("/") and name.startswith(path))
            for _, path in exclusions
        )

    for number, folder in folders:
        prefix = folder + "/"
        for name in files:
            if not name.startswith(prefix) or excluded(name):
                continue
            parts = name[len(prefix):].split("/")
            if len(parts) > 1 and parts[0] == "tests":
                continue
            path = root / name
            target = _layer_path(path, root, layers)
            if target is not None:
                if match_target(target):
                    references.add(Reference(source_name, number, target))
            elif (missing := unmapped(path)) is not None:
                references.add(Reference(source_name, number, missing))
    for number, path in exclusions:
        bare = path.rstrip("/")
        if not any(bare == folder or bare.startswith(folder + "/") for _, folder in folders):
            problems.append(
                f"{source_name}:{number}: core install profile excludes {path}, "
                "which no entry of the profile ships"
            )
    return references


def _jobs_depends_on_harness(source: Layer, target: Layer) -> bool:
    """A jobs component may not depend on harness unless it is a loop recipe."""
    if source.name != "jobs" or target.name != "harness":
        return False
    return not source.loop_recipe


def _path_part(
    node: ast.AST, source: Path, root: Path, names: dict[str, Path], core: bool = False
) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
        and node.attr == "pardir"
    ):
        return os.pardir
    value = _eval_path(node, source, root, names, core)
    return os.fspath(value) if value is not None else None


# Path methods the core rule evaluates on top of the shared path forms.
_CORE_PATH_METHODS = frozenset({"with_name", "with_suffix", "joinpath"})


def _eval_path(
    node: ast.AST, source: Path, root: Path, names: dict[str, Path], core: bool = False
) -> Path | None:
    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return source
        return names.get(node.id)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        value = Path(node.value)
        return value if value.is_absolute() else root / value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _eval_path(node.left, source, root, names, core)
        part = _path_part(node.right, source, root, names, core)
        return left / part if left is not None and part is not None else None
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        value = _eval_path(node.value, source, root, names, core)
        return value.parent if value is not None else None
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
        value = _eval_path(node.value.value, source, root, names, core)
        index = node.slice.value if isinstance(node.slice, ast.Constant) else None
        if value is not None and isinstance(index, int) and index >= 0:
            try:
                return value.parents[index]
            except IndexError:
                return None
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in {"Path", "str"} and len(node.args) == 1:
            return _eval_path(node.args[0], source, root, names, core)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "resolve" and not node.args:
            return _eval_path(node.func.value, source, root, names, core)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "dirname" and len(node.args) == 1:
            value = _eval_path(node.args[0], source, root, names, core)
            return value.parent if value is not None else None
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"abspath", "realpath"} and len(node.args) == 1:
            return _eval_path(node.args[0], source, root, names, core)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "join" and node.args:
            value = _eval_path(node.args[0], source, root, names, core)
            if value is None:
                return None
            for node_part in node.args[1:]:
                part = _path_part(node_part, source, root, names, core)
                if part is None:
                    return None
                value /= part
            return value
        if (
            core
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _CORE_PATH_METHODS
            and not node.keywords
        ):
            value = _eval_path(node.func.value, source, root, names, core)
            parts = [_path_part(argument, source, root, names, core) for argument in node.args]
            if value is None or any(part is None for part in parts):
                return None
            try:
                if node.func.attr == "joinpath":
                    return value.joinpath(*parts)
                if len(parts) == 1 and node.func.attr == "with_name":
                    return value.with_name(parts[0])
                if len(parts) == 1:
                    return value.with_suffix(parts[0])
            except ValueError:
                return None
    return None


def _python_references(
    text: str,
    source_name: str,
    root: Path,
    layers: dict[str, Layer],
    match_target: Callable[[str], bool],
    *,
    unmapped: Callable[[Path], str | None] | None = None,
    dynamic: bool = False,
    tracked_files: frozenset[str] = frozenset(),
    absolute_roots: list[Path] | None = None,
    observe: Callable[[int, str, Path | None], None] | None = None,
    report_sink: ReportSink | None = None,
) -> set[Reference]:
    """Collect the references of one Python file.

    ``absolute_roots`` names the folders an absolute import resolves against,
    first hit wins; by default they are the repository, the file's folder and,
    under ``skills/_lib``, that folder. A relative import always resolves
    against the file's package.

    With ``dynamic`` (the core rule), a path expression is recorded only at
    its full length, so the folders a path passes through are not reaches;
    ``.with_name()``, ``.with_suffix()`` and ``.joinpath()`` build paths too;
    and the loader calls are read through every import binding of the file:
    a ``pkgutil.iter_modules`` or ``walk_packages`` scan reaches every module
    in the scanned folder (the file's own folder when the scanned path is not
    a path expression); a module or path loader with a literal operand
    reaches what it names; and any other operand is unresolved, unless it is
    a module name taken from the loop variable of a scan.

    ``observe``, when given, is called with (line, "path", path) for every
    path recorded, inside the repository or not, and with (line, "sys.path",
    path or None) for every ``sys.path`` addition.
    """
    try:
        tree = ast.parse(text, filename=source_name)
    except SyntaxError as exc:
        raise ConfigError(f"cannot parse Python file {source_name}:{exc.lineno}: {exc.msg}") from exc
    source = root / source_name
    references: set[Reference] = set()
    if absolute_roots is not None:
        import_roots = list(absolute_roots)
    else:
        import_roots = [root, source.parent]
        if source_name.startswith(LIB_IMPORT_ROOT + "/"):
            import_roots.append(root / LIB_IMPORT_ROOT)
    bindings = _import_bindings(tree) if dynamic else {}

    def record(line: int, value: Path, kind: str = "path") -> None:
        if report_sink is not None:
            report_sink(line, kind, value, _shown(value, root))
            return
        if observe is not None:
            observe(line, "path", value)
        target = _layer_path(value, root, layers)
        if target is not None:
            if match_target(target):
                references.add(Reference(source_name, line, target))
        elif unmapped is not None and (name := unmapped(value)) is not None:
            references.add(Reference(source_name, line, name))

    def record_module(
        line: int, module: str, *, quiet: bool = False, kind: str = "import"
    ) -> bool:
        roots = import_roots
        level = len(module) - len(module.lstrip("."))
        if level:
            base = source.parent
            for _ in range(level - 1):
                base = base.parent
            roots = [base]
            module = module[level:]
        if not module:
            if report_sink is None:
                return False
            module = "__init__"
        parts = module.split(".")
        for import_root in roots:
            candidate = import_root.joinpath(*parts)
            existing = (
                _report_module_path(candidate, tracked_files, root)
                if report_sink is not None
                else candidate if candidate.exists() else candidate.with_suffix(".py")
            )
            if existing is not None and (report_sink is not None or existing.exists()):
                record(line, existing, kind)
                return True
        if report_sink is not None and not quiet:
            if not level and _report_external_module(parts[0], root):
                report_sink(line, kind, None, "external module: " + module)
            else:
                report_sink(line, kind, None, "module import: " + "." * level + module)
        return False

    class PathVisitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.scopes: list[dict[str, Path]] = [{}]
            # Path expressions nested inside a longer one (core rule only).
            self.inner: set[int] = set()
            # The loop variables of the enclosing scan loops (core rule only).
            self.scan_loops: list[set[str]] = []

        def _is_inner(self, node: ast.AST) -> bool:
            return dynamic and id(node) in self.inner

        @property
        def names(self) -> dict[str, Path]:
            return self.scopes[-1]

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.scopes.append(self.names.copy())
            self.generic_visit(node)
            self.scopes.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_For(self, node: ast.For) -> None:
            loop: set[str] = set()
            if (
                dynamic
                and isinstance(node.iter, ast.Call)
                and _loader_name(node.iter.func, bindings) in _MODULE_SCANS
            ):
                loop = {name.id for name in ast.walk(node.target) if isinstance(name, ast.Name)}
            self.scan_loops.append(loop)
            self.generic_visit(node)
            self.scan_loops.pop()

        visit_AsyncFor = visit_For

        def visit_Assign(self, node: ast.Assign) -> None:
            value = _eval_path(node.value, source, root, self.names, dynamic)
            if value is not None:
                for target_node in node.targets:
                    if isinstance(target_node, ast.Name):
                        self.names[target_node.id] = value
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            value = (
                _eval_path(node.value, source, root, self.names, dynamic)
                if node.value is not None
                else None
            )
            if value is not None and isinstance(node.target, ast.Name):
                self.names[node.target.id] = value
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            if report_sink is not None and isinstance(node.func, ast.Name) and node.func.id == "Path":
                if not self._is_inner(node):
                    self._record(node, _eval_path(node, source, root, self.names, True))
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in {"insert", "append"}
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "path"
                and isinstance(node.func.value.value, ast.Name)
                and node.func.value.value.id == "sys"
            ):
                argument = (
                    node.args[1]
                    if node.func.attr == "insert" and len(node.args) >= 2
                    else (node.args[0] if node.args else None)
                )
                value = (
                    _eval_path(argument, source, root, self.names, dynamic)
                    if argument is not None
                    else None
                )
                if observe is not None:
                    observe(node.lineno, "sys.path", value)
                if value is not None:
                    import_roots.append(value)
                    self._record(node, value)
                elif report_sink is not None:
                    report_sink(node.lineno, "import", None,
                                "sys.path: " + (ast.unparse(argument) if argument else "<missing>"))
            if isinstance(node.func, ast.Attribute) and node.func.attr == "join":
                if node.args and (
                    _is_path_join(node.args[0])
                    or (dynamic and _is_path_method(node.args[0]))
                ):
                    self.inner.add(id(node.args[0]))
                if not self._is_inner(node):
                    self._record(node, _eval_path(node, source, root, self.names, dynamic))
            if dynamic and isinstance(node.func, ast.Attribute) and node.func.attr in _CORE_PATH_METHODS:
                if _is_path_method(node.func.value) or (
                    isinstance(node.func.value, ast.BinOp) and isinstance(node.func.value.op, ast.Div)
                ):
                    self.inner.add(id(node.func.value))
                if not self._is_inner(node):
                    self._record(node, _eval_path(node, source, root, self.names, True))
            if dynamic:
                self._loader_call(node)
            self.generic_visit(node)

        def visit_BinOp(self, node: ast.BinOp) -> None:
            if isinstance(node.op, ast.Div):
                if isinstance(node.left, ast.BinOp) and isinstance(node.left.op, ast.Div):
                    self.inner.add(id(node.left))
                elif dynamic and _is_path_method(node.left):
                    self.inner.add(id(node.left))
                if not self._is_inner(node):
                    self._record(node, _eval_path(node, source, root, self.names, dynamic))
            self.generic_visit(node)

        def _loader_call(self, node: ast.Call) -> None:
            name = _loader_name(node.func, bindings)
            if name is None:
                return
            if report_sink is not None:
                # Suppress only the loader operand, not unrelated keyword paths.
                if name in _MODULE_LOADERS or name in _PATH_LOADERS:
                    grammar = _MODULE_LOADERS.get(name) or _PATH_LOADERS[name]
                    operand = _loader_operand(node, *grammar)
                else:
                    operand = _loader_operand(node, 0, ("args", "path"))
                if isinstance(operand, ast.AST):
                    self.inner.update(id(child) for child in ast.walk(operand))
            if name in _MODULE_SCANS:
                self._scan(node, _MODULE_SCANS[name])
            elif name in _MODULE_LOADERS:
                self._module(node, _loader_operand(node, *_MODULE_LOADERS[name]))
            elif name in _PATH_LOADERS:
                operand = _loader_operand(node, *_PATH_LOADERS[name])
                if operand is None:
                    return
                value = (
                    None
                    if operand is _COMPUTED
                    else _eval_path(operand, source, root, self.names, True)
                )
                if value is None:
                    references.add(Reference(source_name, node.lineno, UNRESOLVED_LOAD))
                    if report_sink is not None:
                        report_sink(node.lineno, "import", None, ast.unparse(operand)
                                    if isinstance(operand, ast.AST) else "<computed>")
                else:
                    record(node.lineno, value, "import")
            elif name in _SUBPROCESS_CALLS:
                argv = node.args[0] if node.args else next(
                    (keyword.value for keyword in node.keywords if keyword.arg == "args"), None
                )
                if not isinstance(argv, (ast.List, ast.Tuple)):
                    if report_sink is not None:
                        report_sink(node.lineno, "run", None, "process launcher: " + (
                            ast.unparse(argv) if isinstance(argv, ast.AST) else "<missing>"))
                    return
                if report_sink is not None:
                    words = []
                    for element in argv.elts:
                        if isinstance(element, ast.Constant) and isinstance(element.value, str):
                            text = element.value
                        elif ast.unparse(element) == "sys.executable":
                            text = "python3"
                        else:
                            value = _eval_path(element, source, root, self.names, True)
                            text = os.fspath(value) if value is not None else "$computed"
                        words.append(_Word(text, []))
                    if words:
                        command = words[0].text
                        interpreter = PurePosixPath(command).name
                        inline = _report_inline_operand(interpreter, words[1:])
                        if inline is not None:
                            report_sink(node.lineno, "import" if interpreter in {"python", "python3"}
                                        else "run", None, "interpreter -c: " + inline.text)
                            return
                        found = _interpreter_operand(interpreter, words[1:]) if (
                            interpreter in SHELL_INTERPRETERS | SCRIPT_INTERPRETERS
                        ) else None
                        operands = [words[0]] if "/" in command or "$" in command else []
                        if found is not None:
                            form, word = found
                            if form == "module":
                                record_module(node.lineno, word.text, kind="run")
                            else:
                                operands.append(word)
                        for word in words[1:]:
                            if word not in operands and _report_path_literal(word.text):
                                operands.append(word)
                        for word in operands:
                            value = None if "$" in word.text else root / word.text
                            report_sink(node.lineno, "run", value, "process launcher: " + word.text)
                    return
                for index, element in enumerate(argv.elts):
                    if isinstance(element, ast.Constant) and element.value == "-m":
                        operand = argv.elts[index + 1] if index + 1 < len(argv.elts) else None
                        if isinstance(operand, ast.Starred):
                            operand = _COMPUTED
                        self._module(node, operand)
                        break

        def _module(self, node: ast.Call, operand: ast.AST | object | None) -> None:
            if operand is None:
                return
            if isinstance(operand, ast.Constant) and isinstance(operand.value, str):
                record_module(node.lineno, operand.value)
                return
            if operand is not _COMPUTED and self._scan_covered(operand):
                return
            references.add(Reference(source_name, node.lineno, UNRESOLVED_IMPORT))
            if report_sink is not None:
                report_sink(node.lineno, "import", None, ast.unparse(operand)
                            if isinstance(operand, ast.AST) else "<computed>")

        def _scan_covered(self, operand: ast.AST) -> bool:
            name = operand.value if isinstance(operand, ast.Attribute) else operand
            return isinstance(name, ast.Name) and any(
                name.id in loop for loop in self.scan_loops
            )

        def _scan(self, node: ast.Call, recursive: bool) -> None:
            argument = node.args[0] if node.args else next(
                (keyword.value for keyword in node.keywords if keyword.arg == "path"), None
            )
            elements = (
                list(argument.elts)
                if isinstance(argument, (ast.List, ast.Tuple))
                else [argument] if argument is not None else []
            )
            folders = [
                _eval_path(element, source, root, self.names, True) for element in elements
            ]
            if not folders or any(folder is None for folder in folders):
                folders = [source.parent]
            for folder in folders:
                assert folder is not None
                try:
                    prefix = folder.resolve(strict=False).relative_to(root.resolve()).as_posix()
                except ValueError:
                    continue
                prefix = "" if prefix == "." else prefix + "/"
                for tracked in sorted(tracked_files):
                    if not tracked.startswith(prefix) or not tracked.endswith(".py"):
                        continue
                    rest = PurePosixPath(tracked[len(prefix):]).parts
                    if (
                        len(rest) == 1
                        or (len(rest) == 2 and rest[1] == "__init__.py")
                        or (recursive and all(part.isidentifier() for part in rest[:-1]))
                    ):
                        record(node.lineno, root / tracked, "import")

        def _record(self, node: ast.AST, value: Path | None) -> None:
            if report_sink is not None:
                self.inner.update(id(child) for child in ast.walk(node) if child is not node)
            if value is not None:
                record(node.lineno, value)
            elif report_sink is not None and any(
                isinstance(child, ast.Name) and (
                    child.id in self.names or child.id in {"Path", "__file__"}
                ) for child in ast.walk(node)
            ):
                report_sink(node.lineno, "path", None, ast.unparse(node))

        def visit_Expr(self, node: ast.Expr) -> None:
            if report_sink is not None and isinstance(node.value, ast.Constant):
                return  # A standalone string is prose (including docstrings).
            self.generic_visit(node)

        def visit_Constant(self, node: ast.Constant) -> None:
            if report_sink is None or self._is_inner(node) or not isinstance(node.value, str):
                return
            if _report_path_literal(node.value):
                report_sink(node.lineno, "path", root / node.value, node.value)

    PathVisitor().visit(tree)

    if report_sink is not None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    record_module(node.lineno, alias.name)
            elif isinstance(node, ast.ImportFrom):
                prefix = "." * node.level
                base = prefix + (node.module or "")
                for alias in node.names:
                    child = base + ("." if node.module else "") + alias.name
                    if alias.name == "*" or not record_module(node.lineno, child, quiet=True):
                        record_module(node.lineno, base)
        return references

    for node in ast.walk(tree):
        modules: list[str] = []
        roots = import_roots
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                import_root = source.parent
                for _ in range(node.level - 1):
                    import_root = import_root.parent
                roots = [import_root]
            if node.module:
                modules = [
                    node.module,
                    *(f"{node.module}.{alias.name}" for alias in node.names),
                ]
            elif node.level:
                modules = [alias.name for alias in node.names]
        if not modules:
            continue
        for module in modules:
            parts = module.split(".")
            for import_root in roots:
                candidate = import_root.joinpath(*parts)
                existing = candidate if candidate.exists() else candidate.with_suffix(".py")
                if not existing.exists():
                    continue
                record(node.lineno, existing)
                break
    return references


def _is_path_join(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "join"
    )


def _is_path_method(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _CORE_PATH_METHODS
    )


# The loaders the core rule reads, by module-qualified name. A module loader
# and a path loader name the position and the keywords of their operand.
_MODULE_SCANS = {"pkgutil.iter_modules": False, "pkgutil.walk_packages": True}
_MODULE_LOADERS: dict[str, tuple[int, tuple[str, ...]]] = {
    "importlib.import_module": (0, ("name",)),
    "importlib.__import__": (0, ("name",)),
    "builtins.__import__": (0, ("name",)),
    "runpy.run_module": (0, ("mod_name", "name")),
}
_PATH_LOADERS: dict[str, tuple[int, tuple[str, ...]]] = {
    "importlib.util.spec_from_file_location": (1, ("location",)),
    "importlib.machinery.SourceFileLoader": (1, ("path",)),
    "runpy.run_path": (0, ("path_name",)),
}
_SUBPROCESS_CALLS = frozenset(
    {
        "subprocess.run",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
        "subprocess.Popen",
    }
)
_LOADER_NAMES = (
    set(_MODULE_SCANS) | set(_MODULE_LOADERS) | set(_PATH_LOADERS) | _SUBPROCESS_CALLS
)
# An operand the check cannot see: a ``*args`` or ``**kwargs`` argument.
_COMPUTED = object()


def _import_bindings(tree: ast.AST) -> dict[str, set[str]]:
    """Names bound by import statements, mapped to everything they name.

    The map is file-wide and keeps every binding of a name, so a use counts
    as every binding it could reach (the same walk as the linear kit's
    strict-root scanner).
    """
    bound: dict[str, set[str]] = {}

    def bind(name: str, target: str) -> None:
        bound.setdefault(name, set()).add(target)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bind(alias.asname, alias.name)
                else:
                    top = alias.name.split(".", 1)[0]
                    bind(top, top)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                if alias.name != "*":
                    bind(alias.asname or alias.name, f"{node.module}.{alias.name}")
    return bound


def _qualified(node: ast.AST, bindings: dict[str, set[str]]) -> list[str]:
    """Every module-qualified name ``node`` can refer to, sorted."""
    if isinstance(node, ast.Name):
        names = set(bindings.get(node.id, ()))
        if node.id == "__import__" and node.id not in bindings:
            names.add("builtins.__import__")
        return sorted(names)
    if isinstance(node, ast.Attribute):
        return [f"{base}.{node.attr}" for base in _qualified(node.value, bindings)]
    return []


def _loader_name(node: ast.AST, bindings: dict[str, set[str]]) -> str | None:
    return next((name for name in _qualified(node, bindings) if name in _LOADER_NAMES), None)


def _loader_operand(
    node: ast.Call, index: int, keywords: tuple[str, ...]
) -> ast.AST | object | None:
    """The operand of a loader call, ``_COMPUTED`` when it cannot be seen."""
    for position, argument in enumerate(node.args):
        if isinstance(argument, ast.Starred):
            return _COMPUTED
        if position == index:
            return argument
    for keyword in node.keywords:
        if keyword.arg is None:
            return _COMPUTED
        if keyword.arg in keywords:
            return keyword.value
    return None


def _shell_variables(text: str, source: Path) -> dict[str, Path]:
    variables: dict[str, Path] = {}
    for line in text.splitlines():
        match = SHELL_ASSIGNMENT.match(line)
        if not match:
            continue
        name, value = match.groups()
        if (
            re.search(r"\bdirname\b", value)
            and ("$0" in value or "BASH_SOURCE" in value)
        ) or "BASH_SOURCE%/*" in value:
            variables[name] = source.parent
    return variables


def _shell_path(token: str, source: Path, root: Path, variables: dict[str, Path]) -> Path | None:
    value = token.strip("'\"")
    value = re.sub(
        r"""\$\(\s*dirname\s+(?:"?\$0"?|"?\$\{?BASH_SOURCE(?:\[0\])?\}?"?)\s*\)""",
        os.fspath(source.parent),
        value,
    )
    value = value.replace("${BASH_SOURCE%/*}", os.fspath(source.parent))
    default = re.fullmatch(r"\$\{[A-Za-z_][A-Za-z0-9_]*:-([^}]+)\}", value)
    if default:
        value = default.group(1)

    def replace_variable(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        resolved = variables.get(name)
        return os.fspath(resolved) if resolved is not None else match.group(0)
    value = SHELL_VARIABLE.sub(replace_variable, value)
    candidate = Path(value)
    if candidate.is_absolute():
        return candidate
    parts = PurePosixPath(value).parts
    for index, part in enumerate(parts):
        if part in PATH_ROOTS:
            return root.joinpath(*parts[index:])
    if "$" in value or "`" in value:
        return None
    return source.parent / candidate


def _text_references(
    text: str,
    source_name: str,
    root: Path,
    layers: dict[str, Layer],
    match_target: Callable[[str], bool],
    *,
    include_unresolved: bool,
    prose_filter: bool = False,
    unmapped: Callable[[Path], str | None] | None = None,
    read_shell_source: bool = True,
    report_sink: ReportSink | None = None,
) -> set[Reference]:
    """Collect the literal paths of one file and, unless ``read_shell_source``
    is false (the core rule reads shell commands itself), its shell sources."""
    references: set[Reference] = set()
    source = root / source_name
    variables = _shell_variables(text, source)
    for line_number, line in enumerate(text.splitlines(), 1):
        for match in PATH_REFERENCE.finditer(line):
            target_str = match.group(1).rstrip(".,:;)'\"`")
            if target_str in _BARE_PROSE_ROOTS:
                continue
            if prose_filter and target_str in PATH_ROOTS and _is_prose_word(line, match):
                continue
            if report_sink is not None:
                report_sink(line_number, "path", root / target_str, target_str)
                continue
            target = _layer_path(root / target_str, root, layers)
            if target is not None and match_target(target):
                references.add(Reference(source_name, line_number, target))
        if read_shell_source and (
            source.suffix in {".sh", ".bash"} or text.startswith(("#!/bin/sh", "#!/bin/bash"))
        ):
            shell = SHELL_SOURCE.match(line)
            if shell:
                candidate = _shell_path(shell.group(1), source, root, variables)
                if candidate is None:
                    if include_unresolved:
                        references.add(Reference(source_name, line_number, UNRESOLVED))
                    continue
                target = _layer_path(candidate, root, layers)
                if target is not None:
                    if match_target(target):
                        references.add(Reference(source_name, line_number, target))
                elif unmapped is not None and (name := unmapped(candidate)) is not None:
                    references.add(Reference(source_name, line_number, name))
    return references


def _is_prose_word(line: str, match: re.Match[str]) -> bool:
    """Tell a bare folder word in a sentence from a path-shaped reach.

    The word is path-shaped when a path separator, ``$`` or ``}`` comes
    before it, or a path separator or a dotted name follows it, so
    ``$DIR/scripts``, ``${DIR}/tools/`` and ``scripts.worker`` are still read
    as reaches. Any other bare word, such as "tools" in a sentence or a
    quoted identifier that happens to match a folder name, is prose.
    """
    start, end = match.span(1)
    if start and line[start - 1] in "/$}":
        return False
    rest = line[end:]
    return not rest.startswith("/") and not re.match(r"\.[A-Za-z0-9_]", rest)


def _is_shell(source_name: str, text: str) -> bool:
    if source_name.endswith((".sh", ".bash")):
        return True
    first = text.split("\n", 1)[0]
    if not first.startswith("#!"):
        return False
    words = first[2:].split()
    if words and PurePosixPath(words[0]).name == "env":
        words = words[1:]
    return bool(words) and PurePosixPath(words[0]).name in SHELL_INTERPRETERS


def _without_profile_exclusions(text: str, layers: dict[str, Layer]) -> str:
    """Blank the paths an install profile names that are not reaches.

    An exclusion names a file the kit leaves out of a core folder it ships,
    so its path is blanked when it sits inside a core-tagged entry; any other
    exclusion is still read. An ``upstream:`` path names the pinned upstream
    and is always blanked. Every reason is still read.
    """
    lines = text.split("\n")
    for index, line in enumerate(lines):
        upstream = PROFILE_UPSTREAM.match(line)
        if upstream:
            lines[index] = upstream.group(1) + " " * len(upstream.group(2)) + upstream.group(3)
            continue
        match = PROFILE_EXCLUSION.match(line)
        if not match:
            continue
        excluded = PurePosixPath(match.group(2))
        if ".." in excluded.parts or excluded.is_absolute():
            continue
        parent = _resolved_layer(excluded.parent.as_posix(), layers)
        if parent is None or not parent.core:
            continue
        lines[index] = match.group(1) + " " * len(match.group(2)) + match.group(3)
    return "\n".join(lines)


class _ShellLexError(ValueError):
    """A shell line the core reader cannot tokenize."""


@dataclass
class _Word:
    text: str
    # The command text of each ``$( )``, backtick, ``<( )`` or ``>( )`` in it.
    subs: list[str]


@dataclass
class _Redirect:
    operator: str
    target: _Word
    # The numbered body lines of a heredoc, filled in by the reader.
    body: list[tuple[int, str]] | None = None


def _shell_balanced(line: str, index: int, depth: int = 1) -> int:
    """Return the index just past the ``)`` closing ``depth`` open parentheses."""
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char == "'":
            end = line.find("'", index + 1)
            if end < 0:
                raise _ShellLexError("unclosed single quote")
            index = end + 1
            continue
        if char == '"':
            index = _shell_double_quoted(line, index + 1, [])
            continue
        if char == "`":
            index = _shell_backtick(line, index + 1) + 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    raise _ShellLexError("unclosed parenthesis")


def _shell_backtick(line: str, index: int) -> int:
    """Return the index of the backtick that closes one opened before ``index``."""
    while index < len(line):
        if line[index] == "\\":
            index += 2
            continue
        if line[index] == "`":
            return index
        index += 1
    raise _ShellLexError("unclosed backtick")


def _shell_brace(line: str, index: int) -> int:
    """Return the index just past the ``}`` closing a ``${`` opened before ``index``."""
    depth = 1
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char == "'":
            end = line.find("'", index + 1)
            if end < 0:
                raise _ShellLexError("unclosed single quote")
            index = end + 1
            continue
        if char == '"':
            index = _shell_double_quoted(line, index + 1, [])
            continue
        if line.startswith("${", index):
            depth += 1
            index += 2
            continue
        if char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    raise _ShellLexError("unclosed parameter expansion")


def _shell_dollar(line: str, index: int, subs: list[str]) -> int:
    """Read the ``$`` form at ``index``, collecting a command substitution."""
    if line.startswith("$((", index):
        return _shell_balanced(line, index + 3, depth=2)
    if line.startswith("$(", index):
        end = _shell_balanced(line, index + 2)
        subs.append(line[index + 2:end - 1])
        return end
    if line.startswith("${", index):
        return _shell_brace(line, index + 2)
    return index + 1


def _shell_double_quoted(line: str, index: int, subs: list[str]) -> int:
    """Return the index just past the ``"`` closing a string opened before ``index``."""
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char == '"':
            return index + 1
        if char == "`":
            end = _shell_backtick(line, index + 1)
            subs.append(line[index + 1:end])
            index = end + 1
            continue
        if char == "$":
            index = _shell_dollar(line, index, subs)
            continue
        index += 1
    raise _ShellLexError("unclosed double quote")


def _shell_word(line: str, index: int) -> tuple[_Word, int]:
    start = index
    subs: list[str] = []
    while index < len(line):
        char = line[index]
        if char in " \t":
            break
        if char in "<>" and line.startswith("(", index + 1):
            end = _shell_balanced(line, index + 2)
            subs.append(line[index + 2:end - 1])
            index = end
            continue
        if char in ";&|()<>":
            break
        if char == "\\":
            index += 2
            continue
        if char == "'":
            end = line.find("'", index + 1)
            if end < 0:
                raise _ShellLexError("unclosed single quote")
            index = end + 1
            continue
        if char == '"':
            index = _shell_double_quoted(line, index + 1, subs)
            continue
        if char == "`":
            end = _shell_backtick(line, index + 1)
            subs.append(line[index + 1:end])
            index = end + 1
            continue
        if char == "$":
            index = _shell_dollar(line, index, subs)
            continue
        index += 1
    if index == start:
        raise _ShellLexError("empty word")
    return _Word(line[start:index], subs), index


def _shell_tokens(line: str) -> list[object]:
    """Split one logical shell line into words, redirects and operators."""
    tokens: list[object] = []
    index = 0
    while index < len(line):
        char = line[index]
        if char in " \t":
            index += 1
            continue
        if char == "#":
            break
        redirect = None
        if not line.startswith(("<(", ">("), index):
            redirect = _SHELL_REDIRECT.match(line, index)
        if redirect:
            index = redirect.end()
            while index < len(line) and line[index] in " \t":
                index += 1
            if index >= len(line):
                raise _ShellLexError("redirect without a target")
            word, index = _shell_word(line, index)
            tokens.append(_Redirect(redirect.group(0), word))
            continue
        if char in ";&|":
            separator = next(item for item in _SHELL_SEPARATORS if line.startswith(item, index))
            tokens.append(separator)
            index += len(separator)
            continue
        if char in "()":
            tokens.append(char)
            index += 1
            continue
        word, index = _shell_word(line, index)
        tokens.append(word)
    return tokens


def _shell_unquote(text: str) -> str:
    """Remove the quoting of one word, keeping ``$( )`` and ``${ }`` text whole."""
    out: list[str] = []
    index = 0
    double = False
    while index < len(text):
        char = text[index]
        if char == "\\":
            out.append(text[index + 1:index + 2])
            index += 2
            continue
        if char == "'" and not double:
            end = text.find("'", index + 1)
            if end < 0:
                raise _ShellLexError("unclosed single quote")
            out.append(text[index + 1:end])
            index = end + 1
            continue
        if char == '"':
            double = not double
            index += 1
            continue
        if text.startswith("$(", index):
            end = _shell_balanced(text, index + 2)
            out.append(text[index:end])
            index = end
            continue
        if text.startswith("${", index):
            end = _shell_brace(text, index + 2)
            out.append(text[index:end])
            index = end
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _shell_continued(line: str) -> bool:
    if line.lstrip().startswith("#"):
        return False
    return (len(line) - len(line.rstrip("\\"))) % 2 == 1


@dataclass
class _ShellFrame:
    kind: str
    directory: Path | None
    previous: Path | None
    stack: list[Path | None]
    variables: dict[str, str]
    changed: bool = False
    pattern: bool = False


# A relative path while the working directory is unknown.
_NEEDS_DIRECTORY = object()


class _ShellReader:
    """Read the commands of one core shell file (see the module docstring)."""

    def __init__(
        self,
        source_name: str,
        root: Path,
        layers: dict[str, Layer],
        match_target: Callable[[str], bool],
        unmapped: Callable[[Path], str | None],
        tracked_paths: set[str],
        report_sink: ReportSink | None = None,
    ) -> None:
        self.source_name = source_name
        self.root = root
        self.layers = layers
        self.match_target = match_target
        self.unmapped = unmapped
        self.tracked_paths = tracked_paths
        self.report_sink = report_sink
        self.source = root / source_name
        self.folder = os.fspath(self.source.parent)
        self.references: set[Reference] = set()
        # The working directory; None is unknown. A script inherits its
        # caller's directory, so it starts unknown.
        self.directory: Path | None = None
        self.previous: Path | None = None
        self.stack: list[Path | None] = []
        self.variables: dict[str, str] = {}
        self.frames: list[_ShellFrame] = []
        self.pending_function = False

    def read_lines(self, numbered: list[tuple[int, str]]) -> None:
        position = 0
        while position < len(numbered):
            number, line = numbered[position]
            position += 1
            while _shell_continued(line) and position < len(numbered):
                line = line[:-1] + numbered[position][1]
                position += 1
            try:
                tokens = _shell_tokens(line)
                for token in tokens:
                    if isinstance(token, _Redirect) and token.operator in ("<<", "<<-"):
                        delimiter = _shell_unquote(token.target.text)
                        body: list[tuple[int, str]] = []
                        while position < len(numbered):
                            body_number, body_line = numbered[position]
                            position += 1
                            ending = body_line.lstrip("\t") if token.operator == "<<-" else body_line
                            if ending == delimiter:
                                break
                            body.append((body_number, body_line))
                        token.body = body
            except _ShellLexError:
                self.problem(number, UNREADABLE_LINE)
                continue
            try:
                self.read_tokens(tokens, number)
            except _ShellLexError:
                self.problem(number, UNREADABLE_LINE)

    def read_tokens(self, tokens: list[object], number: int) -> None:
        words: list[_Word] = []
        redirects: list[_Redirect] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            index += 1
            frame = self.frames[-1] if self.frames else None
            if frame is not None and frame.kind == "case" and frame.pattern:
                if isinstance(token, _Word) and token.text == "esac":
                    self.close({"case"})
                elif token == ")":
                    frame.pattern = False
                continue
            if isinstance(token, _Word):
                words.append(token)
                continue
            if isinstance(token, _Redirect):
                redirects.append(token)
                continue
            if token == "(":
                if len(words) == 1 and not redirects and index < len(tokens) and tokens[index] == ")":
                    index += 1
                    words = []
                    self.pending_function = True
                    continue
                self.command(words, redirects, number)
                words, redirects = [], []
                self.open("subshell")
                continue
            self.command(words, redirects, number)
            words, redirects = [], []
            top = self.frames[-1] if self.frames else None
            if token == ")":
                if top is not None and top.kind == "subshell":
                    self.close({"subshell"})
            elif token in _SHELL_CASE_SEPARATORS and top is not None and top.kind == "case":
                top.pattern = True
        self.command(words, redirects, number)

    def open(self, kind: str, *, pattern: bool = False) -> None:
        self.frames.append(
            _ShellFrame(
                kind,
                self.directory,
                self.previous,
                list(self.stack),
                dict(self.variables),
                pattern=pattern,
            )
        )

    def pop(self) -> None:
        frame = self.frames.pop()
        self.variables = frame.variables
        if frame.kind == "subshell":
            self.directory, self.previous, self.stack = (
                frame.directory, frame.previous, frame.stack
            )
        elif frame.changed and frame.kind != "group":
            # The check does not know whether the body ran.
            self.directory = None

    def close(self, kinds: set[str]) -> None:
        if not any(frame.kind in kinds for frame in self.frames):
            return
        while self.frames:
            kind = self.frames[-1].kind
            self.pop()
            if kind in kinds:
                return

    def close_to(self, depth: int) -> None:
        while len(self.frames) > depth:
            self.pop()

    def changed_directory(self) -> None:
        for frame in reversed(self.frames):
            if frame.kind == "subshell":
                return
            frame.changed = True

    def problem(self, number: int, marker: str) -> None:
        if self.report_sink is not None:
            self.report_sink(number, "path", None, marker)
            return
        self.references.add(Reference(self.source_name, number, marker))

    def target(self, number: int, path: Path) -> None:
        if self.report_sink is not None:
            self.report_sink(number, "path", path, _shown(path, self.root))
            return
        target = _layer_path(path, self.root, self.layers)
        if target is not None:
            if self.match_target(target):
                self.references.add(Reference(self.source_name, number, target))
        elif (name := self.unmapped(path)) is not None:
            self.references.add(Reference(self.source_name, number, name))

    def isolated(self, read: Callable[[], None]) -> None:
        """Run ``read`` as a subshell: its directory and variables do not leak."""
        depth = len(self.frames)
        self.open("subshell")
        try:
            read()
        finally:
            self.close_to(depth)

    def substitution(self, body: str, number: int) -> None:
        def read() -> None:
            try:
                tokens = _shell_tokens(body)
            except _ShellLexError:
                self.problem(number, UNREADABLE_LINE)
                return
            self.read_tokens(tokens, number)

        self.isolated(read)

    def command(self, words: list[_Word], redirects: list[_Redirect], number: int) -> None:
        for word in words:
            for body in word.subs:
                self.substitution(body, number)
        for redirect in redirects:
            for body in redirect.target.subs:
                self.substitution(body, number)
            if redirect.operator not in ("<<", "<<-") and "/" in redirect.target.text:
                self.reach(number, redirect.target, "arg")
        heredoc = next((item.body for item in redirects if item.body is not None), None)
        index = 0
        while index < len(words):
            text = words[index].text
            if text in _SHELL_STRUCTURE:
                pass
            elif text in _SHELL_OPENERS:
                self.open(_SHELL_OPENERS[text])
            elif text in _SHELL_CLOSERS:
                self.close({_SHELL_CLOSERS[text]})
            elif text == "{":
                self.open("function" if self.pending_function else "group")
                self.pending_function = False
            elif text == "}":
                self.close({"group", "function"})
            elif _SHELL_ASSIGNMENT_WORD.match(text):
                self.assign(words[index])
            else:
                break
            index += 1
        words = words[index:]
        if not words:
            return
        self.pending_function = False
        command = words[0].text
        if command in ("for", "select"):
            self.open("loop")
            listed = [word.text for word in words]
            if "in" in listed:
                for word in words[listed.index("in") + 1:]:
                    if "/" in word.text:
                        self.reach(number, word, "arg")
            return
        if command == "case":
            self.open("case", pattern=any(word.text == "in" for word in words[2:]))
            if len(words) > 1 and "/" in words[1].text:
                self.reach(number, words[1], "arg")
            return
        if command == "function":
            self.pending_function = True
            if words[-1].text == "{":
                self.open("function")
                self.pending_function = False
            return
        if command in ("export", "local", "readonly", "declare", "typeset"):
            for word in words[1:]:
                if _SHELL_ASSIGNMENT_WORD.match(word.text):
                    self.assign(word)
                elif "/" in word.text:
                    self.reach(number, word, "arg")
            return
        rest = self.skip_prefixes(words, number)
        if rest:
            self.run(rest, number, heredoc)

    def skip_prefixes(self, words: list[_Word], number: int) -> list[_Word] | None:
        index = 0
        while index < len(words) and words[index].text in _PREFIX_GRAMMAR:
            name = words[index].text
            flags, consuming = _PREFIX_GRAMMAR[name]
            index += 1
            while (
                index < len(words)
                and words[index].text.startswith("-")
                and words[index].text != "-"
            ):
                option = words[index].text
                if option == "--":
                    index += 1
                    break
                if option in flags:
                    index += 1
                elif option in consuming:
                    index += 2
                elif name == "nice" and re.fullmatch(r"-[0-9]+", option):
                    index += 1
                else:
                    self.problem(number, UNREADABLE_PREFIX)
                    return None
            if name == "env":
                while index < len(words) and _SHELL_ASSIGNMENT_WORD.match(words[index].text):
                    index += 1
            elif name == "timeout" and index < len(words):
                index += 1
        return words[index:]

    def run(self, words: list[_Word], number: int, heredoc: list[tuple[int, str]] | None) -> None:
        command_word, args = words[0], words[1:]
        command = _shell_unquote(command_word.text)
        name = PurePosixPath(command).name if "/" in command else command
        operand: _Word | None = None
        if command in ("cd", "pushd"):
            operand = self.change_directory(number, args, push=command == "pushd")
        elif command == "popd":
            self.directory = self.stack.pop() if self.stack else None
            self.changed_directory()
        elif command in ("source", "."):
            if args:
                operand = args[0]
                self.reach(number, operand, "source")
            if heredoc is not None:
                self.read_lines(heredoc)
        elif command == "eval":
            self.evaluate(number, args)
            if heredoc is not None:
                self.read_lines(heredoc)
            return
        elif name in SHELL_INTERPRETERS or name in SCRIPT_INTERPRETERS:
            if "/" in command:
                self.reach(number, command_word, "run")
            if self.report_sink is not None:
                inline = _report_inline_operand(name, args)
                if inline is not None:
                    self.report_sink(number, "import" if name in {"python", "python3"} else "run",
                                     None, "interpreter -c: " + _shell_unquote(inline.text))
                    return
            found = _interpreter_operand(name, args)
            if found is not None:
                kind, operand = found
                if kind == "module":
                    self.module(number, operand)
                else:
                    self.reach(number, operand, "run")
            if heredoc is not None and name in SHELL_INTERPRETERS:
                self.isolated(lambda: self.read_lines(heredoc))
        elif "/" in command:
            self.reach(number, command_word, "run")
        elif self.report_sink is not None and ("$" in command or "`" in command):
            resolved = self.resolve(command)
            self.report_sink(number, "run", resolved if isinstance(resolved, Path) else None,
                             "shell command: " + command)
        for word in args:
            if word is operand:
                continue
            if "/" in word.text:
                self.reach(number, word, "arg")
            elif self.report_sink is not None:
                literal = _shell_unquote(word.text)
                resolved = self.resolve(literal)
                if literal == "." or (
                    isinstance(resolved, Path)
                    and _shown(resolved, self.root) in self.tracked_paths
                ):
                    self.reach(number, word, "arg")

    def change_directory(self, number: int, args: list[_Word], *, push: bool) -> _Word | None:
        operand: _Word | None = None
        for index, word in enumerate(args):
            text = _shell_unquote(word.text)
            if text == "--":
                operand = args[index + 1] if index + 1 < len(args) else None
                break
            if text.startswith("-") and text != "-":
                continue
            operand = word
            break
        if push:
            self.stack.append(self.directory)
        new: Path | None = None
        if operand is not None and _shell_unquote(operand.text) == "-":
            new = self.previous
        elif operand is not None:
            resolved = self.resolve(_shell_unquote(operand.text))
            if isinstance(resolved, Path):
                if resolved.resolve(strict=False) != self.source.parent.resolve():
                    self.target(number, resolved)
                new = resolved
        self.previous, self.directory = self.directory, new
        self.changed_directory()
        return operand

    def evaluate(self, number: int, args: list[_Word]) -> None:
        texts: list[str] = []
        for word in args:
            value = _shell_unquote(word.text)
            if "$" in word.text or "`" in word.text or any(char in value for char in "'\"\\"):
                self.problem(number, UNREADABLE_EVAL)
                return
            texts.append(value)
        try:
            tokens = _shell_tokens(" ".join(texts))
        except _ShellLexError:
            self.problem(number, UNREADABLE_EVAL)
            return
        self.read_tokens(tokens, number)

    def module(self, number: int, word: _Word) -> None:
        value = _shell_unquote(word.text)
        if self.report_sink is not None:
            roots = [self.root] + ([self.directory] if self.directory is not None else [])
            for base in roots:
                found = _report_module_path(base.joinpath(*value.split(".")),
                                            self.tracked_paths, self.root)
                if found is not None:
                    self.report_sink(number, "run", found, value)
                    return
            self.report_sink(number, "run", None, value)
            return
        if "$" in value or "`" in value:
            self.problem(number, UNRESOLVED_IMPORT)
            return
        parts = value.split(".")
        if not all(part.isidentifier() for part in parts):
            return
        roots = [self.root] + ([self.directory] if self.directory is not None else [])
        for import_root in roots:
            candidate = import_root.joinpath(*parts)
            existing = candidate if candidate.exists() else candidate.with_suffix(".py")
            if existing.exists():
                self.target(number, existing)
                return

    def reach(self, number: int, word: _Word, kind: str) -> None:
        resolved = self.resolve(_shell_unquote(word.text))
        if self.report_sink is not None:
            self.report_sink(number, kind if kind != "arg" else "path",
                             resolved if isinstance(resolved, Path) else None,
                             _shell_unquote(word.text))
            return
        if resolved is _NEEDS_DIRECTORY:
            if kind in ("run", "source"):
                self.problem(number, UNKNOWN_DIRECTORY)
            return
        if resolved is None:
            if kind == "source":
                self.problem(number, UNRESOLVED)
            elif kind == "run":
                self.problem(number, UNRESOLVED_RUN)
            return
        assert isinstance(resolved, Path)
        self.target(number, resolved)

    def assign(self, word: _Word) -> None:
        match = _SHELL_ASSIGNMENT_WORD.match(word.text)
        assert match is not None
        name = word.text[:match.end()].split("[", 1)[0].rstrip("+=")
        if match.group(1) or match.group(2):
            self.variables.pop(name, None)
            return
        value = self.expand(_shell_unquote(word.text[match.end():]))
        resolved = self.classify(value)
        if isinstance(resolved, Path):
            self.variables[name] = os.fspath(resolved)
        elif _SHELL_TAIL.fullmatch(value):
            self.variables[name] = value
        else:
            self.variables.pop(name, None)

    def expand(self, value: str) -> str:
        value = _SHELL_DIRNAME.sub(lambda _: self.folder, value)
        value = value.replace("${BASH_SOURCE%/*}", self.folder)

        def cd_pwd(match: re.Match[str]) -> str:
            operand = _shell_unquote(match.group(1))
            if operand.startswith("/") or "$" in operand:
                return operand
            if PurePosixPath(operand).parts[:1] and PurePosixPath(operand).parts[0] in PATH_ROOTS:
                return os.fspath(self.root / operand)
            if self.directory is not None:
                return os.fspath(self.directory / operand)
            return match.group(0)

        value = _SHELL_CD_PWD.sub(cd_pwd, value)
        value = _SHELL_DEFAULT.sub(
            lambda match: self.variables.get(match.group(1), match.group(2)), value
        )
        return SHELL_VARIABLE.sub(
            lambda match: self.variables.get(match.group(1) or match.group(2), match.group(0)),
            value,
        )

    def resolve(self, value: str) -> Path | None | object:
        return self.classify(self.expand(value))

    def classify(self, value: str) -> Path | None | object:
        if not value:
            return None
        if value.startswith("/"):
            return Path(value)
        if value.startswith("~"):
            # A home path lies outside the repository.
            return Path("/") / value.lstrip("~/")
        parts = PurePosixPath(value).parts
        if parts and parts[0] in PATH_ROOTS:
            return self.root.joinpath(*parts)
        if "$" in value or "`" in value:
            tail = _SHELL_TAIL.fullmatch(value)
            if tail:
                relative = os.path.normpath(tail.group(1))
                if relative in self.tracked_paths:
                    return self.root / relative
            return None
        if self.directory is None:
            return _NEEDS_DIRECTORY
        return self.directory / value


def _interpreter_operand(name: str, args: list[_Word]) -> tuple[str, _Word] | None:
    """The script (or ``python -m`` module) an interpreter command runs."""
    shell = name in SHELL_INTERPRETERS
    python = name in ("python", "python3")
    index = 0
    while index < len(args):
        text = _shell_unquote(args[index].text)
        if text == "--":
            return ("script", args[index + 1]) if index + 1 < len(args) else None
        if text == "-":
            return None
        if shell and text in ("-o", "+o", "-O", "+O"):
            index += 2
            continue
        if python and text in ("-W", "-X"):
            index += 2
            continue
        if text.startswith("--"):
            index += 1
            continue
        if text.startswith("-") or (shell and text.startswith("+")):
            letters = text[1:]
            if "c" in letters or (name in ("node", "perl", "ruby") and "e" in letters):
                return None
            if python and letters.endswith("m"):
                return ("module", args[index + 1]) if index + 1 < len(args) else None
            index += 1
            continue
        return ("script", args[index])
    return None


def _core_shell_references(
    text: str,
    source_name: str,
    root: Path,
    layers: dict[str, Layer],
    match_target: Callable[[str], bool],
    unmapped: Callable[[Path], str | None],
    tracked_paths: set[str],
) -> set[Reference]:
    """Read every command of one core shell file and the paths it reaches."""
    reader = _ShellReader(source_name, root, layers, match_target, unmapped, tracked_paths)
    reader.read_lines(list(enumerate(text.splitlines(), 1)))
    return reader.references


def _read_text(root: Path, source_name: str) -> str | None:
    try:
        return (root / source_name).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _check_parts(root, files, layers):
    # Standalone layer maps predate vendoring. A toolkit inventory, either
    # authority, or any trace of a joint adoption requires the whole contract.
    controls = {"vendor-parts.json", "scripts/ci/part-suite-state.json", "scripts/part_resolver.py",
                "loop-seats-vendor.pin", ".loop-seats-manifest", ".loop-seats-executables",
                "scripts/ci/suite-inventory.txt", ".github/skills-suite-inventory.txt"}
    if (controls.isdisjoint(files) and not any(v.vendored == VENDORED_JOINT for v in layers.values())
            and not any(os.path.lexists(root / p) for p in controls)):
        return
    scripts = Path(__file__).resolve().parent
    try:
        loader = runpy.run_path(str(scripts / "check-lanes-vendor.py"))["load_private"]
        resolver = loader("_layer_parts", scripts / "part_resolver.py")
    except (OSError, ImportError, SyntaxError, KeyError, AttributeError) as exc:
        raise ConfigError(f"resolver_missing: {exc}") from exc
    try:
        resolver.resolve(resolver.IndexView(root))
    except (OSError, ValueError, resolver.core.CheckError) as exc:
        raise ConfigError(str(exc)) from exc


def check(root: Path) -> int:
    try:
        layers, allow = _load_manifest(root)
        files = _tracked_files(root)
        _validate_coverage(files, layers)
        _validate_named_entries(files, layers)
        job_host_problems = _job_host_pin(root, layers, files)
        lanes_problems = _lanes_pin(root, layers, files)
        if not lanes_problems:
            _check_parts(root, files, layers)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2

    references: set[Reference] = set()
    job_violations: set[Reference] = set()
    level_three = lambda target: layers[target].level == 3
    try:
        for source_name in files:
            source_layer = _legacy_component(source_name)
            named = _resolved_layer(source_name, layers)
            scan_legacy = (
                source_layer is not None
                and layers.get(source_layer, Layer(0)).level == 2
                and (
                    not source_layer.startswith("jobs/")
                    or layers[source_layer].name != "jobs"
                )
            )
            scan_jobs = named is not None and named.name == "jobs"
            if not scan_legacy and not scan_jobs:
                continue
            text = _read_text(root, source_name)
            if text is None:
                continue
            if scan_legacy:
                references.update(
                    _text_references(
                        text, source_name, root, layers, level_three, include_unresolved=True
                    )
                )
                if source_name.endswith(".py"):
                    references.update(
                        _python_references(text, source_name, root, layers, level_three)
                    )
            if scan_jobs and named is not None:
                match_harness = lambda target, source=named: _jobs_depends_on_harness(
                    source, layers[target]
                )
                job_violations.update(
                    _text_references(
                        text,
                        source_name,
                        root,
                        layers,
                        match_harness,
                        include_unresolved=False,
                    )
                )
                if source_name.endswith(".py"):
                    job_violations.update(
                        _python_references(text, source_name, root, layers, match_harness)
                    )
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2

    allowed_pairs = {(entry["from"], entry["to"]) for entry in allow}
    matched_pairs = {(ref.source, ref.target) for ref in references}
    violations = [ref for ref in sorted(references) if (ref.source, ref.target) not in allowed_pairs]
    stale = sorted(allowed_pairs - matched_pairs)
    for ref in violations:
        if ref.target == UNRESOLVED:
            print(f"{ref.source}:{ref.line}: unresolved shell source path")
        else:
            print(f"{ref.source}:{ref.line}: layer-2 file references layer-3 path {ref.target}")
    for ref in sorted(job_violations):
        print(f"{ref.source}:{ref.line}: jobs component references harness path {ref.target}")
    for source, target in stale:
        print(f"stale allow entry: {source} -> {target}")
    try:
        core_problems = _core_standards_problems(files, layers, root)
        core_problems += _core_reach_problems(files, layers, root)
        core_problems += _core_manifest_problems(files, layers, root)
        leaf_problems = _leaf_problems(files, root)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    for problem in core_problems + leaf_problems + job_host_problems + lanes_problems:
        print(problem)
    failed = (violations or job_violations or stale or core_problems or leaf_problems
              or job_host_problems or lanes_problems)
    return 1 if failed else 0


def _report_external_module(top: str, root: Path) -> bool:
    """Inspect import metadata only; never import an analyzed module."""
    if top in sys.stdlib_module_names or top in sys.builtin_module_names:
        return True
    # PathFinder reads module metadata without running package __init__ code.
    search = [entry for entry in sys.path
              if entry and not Path(entry).resolve().is_relative_to(root)]
    try:
        return importlib.machinery.PathFinder.find_spec(top, search) is not None
    except (ImportError, OSError, ValueError):
        return False


def _report_inline_operand(name: str, args: list[_Word]) -> _Word | None:
    """Recognize inline interpreter code without pretending to evaluate it."""
    if name not in SHELL_INTERPRETERS | {"python", "python3"}:
        return None
    index = 0
    while index < len(args):
        text = _shell_unquote(args[index].text)
        if text in {"--", "-"} or not text.startswith(("-", "+")):
            return None
        consuming = {"-W", "-X"} if name in {"python", "python3"} else {"-o", "+o", "-O", "+O"}
        if text in consuming:
            index += 2
            continue
        if text.startswith("-") and not text.startswith("--") and "c" in text[1:]:
            return args[index + 1] if index + 1 < len(args) else _Word("<missing>", [])
        index += 1
    return None


def _report_python(source: str, text: str) -> bool:
    if source.endswith(".py"):
        return True
    first = text.split("\n", 1)[0]
    return first.startswith("#!") and bool(re.search(r"\bpython(?:3(?:\.\d+)?)?\b", first))


def _report_module_path(candidate: Path, tracked: set[str] | frozenset[str], root: Path) -> Path | None:
    """Resolve a module only to tracked files, never to an untracked decoy."""
    if not candidate.name:
        return None
    for path in (candidate.with_suffix(".py"), candidate / "__init__.py"):
        if _shown(path, root) in tracked:
            return path
    return None


def _report_path_literal(value: str) -> bool:
    return bool(
        value and not any(char.isspace() for char in value)
        and (value == "." or "/" in value or value.endswith((".py", ".sh", ".bash", ".js", ".json")))
    )


@dataclass
class _ReportCandidate:
    source: str
    line: int
    kind: str
    operand: str
    value: Path | None = None
    parsed: bool = False
    outcome: str = ""
    target: str = ""


def _report_shell_candidates(text: str) -> list[tuple[int, str]]:
    """Inventory path-shaped words before command/interpreter dispatch.

    Heredoc bodies use the same word test even when their consumer is unknown.
    Assignment values remain bindings, not independent references.
    """
    candidates = []
    delimiter = None
    for number, line in enumerate(text.splitlines(), 1):
        if delimiter is not None and line.lstrip("\t") == delimiter:
            delimiter = None
            continue
        try:
            tokens = _shell_tokens(line)
        except _ShellLexError:
            continue  # The semantic reader names unreadable shell syntax.
        for token in tokens:
            if isinstance(token, _Redirect):
                if token.operator in ("<<", "<<-"):
                    delimiter = _shell_unquote(token.target.text)
                    continue
                token = token.target
            if not isinstance(token, _Word) or _SHELL_ASSIGNMENT_WORD.match(token.text):
                continue
            word = _shell_unquote(token.text)
            if _report_path_literal(word):
                candidates.append((number, word))
    return candidates


def _report_is_prose(source: str) -> bool:
    """The report's existing code/prose boundary, shared by both inventories."""
    return source.lower().endswith((".md", ".markdown"))


def _report_candidates(root: Path, files: list[str]) -> list[_ReportCandidate]:
    """Discover and handle candidates, retaining unique report identities."""
    candidates: list[_ReportCandidate] = []
    tracked = frozenset(files)

    for source in files:
        if source == "layers.json":
            continue  # Assignment keys configure the graph; they are not file references.
        start = len(candidates)

        def emit(line: int, kind: str, value: Path | None, operand: str) -> None:
            candidates.append(_ReportCandidate(source, line, kind, operand, value, True))

        text = _read_text(root, source)
        if text is None:
            emit(1, "path", None, "<unreadable UTF-8 file>")
            continue
        shell_candidates = _report_shell_candidates(text) if _is_shell(source, text) else []

        def read_code(code: str, language: str, offset: int = 0) -> None:
            def sink(line: int, kind: str, value: Path | None, operand: str) -> None:
                emit(line + offset, kind, value, operand)

            if language == "python":
                try:
                    _python_references(
                        code, source, root, {}, lambda _: False, dynamic=True,
                        tracked_files=tracked, report_sink=sink,
                    )
                except ConfigError as exc:
                    sink(1, "path", None, str(exc))
            elif language == "shell":
                reader = _ShellReader(
                    source, root, {}, lambda _: False, lambda _: None,
                    set(tracked), report_sink=sink,
                )
                reader.read_lines(list(enumerate(code.splitlines(), 1)))
            else:
                # The shared literal reader handles other code/config formats.
                # Strip line comments without stripping quoted # characters.
                javascript = source.endswith((".js", ".cjs", ".mjs", ".ts", ".tsx", ".jsx"))
                quote = ""
                clean = []
                block_comment = False
                for line in code.splitlines():
                    out = []
                    quote = quote if javascript and quote == "`" else ""
                    escaped = False
                    index = 0
                    while index < len(line):
                        char = line[index]
                        if block_comment:
                            if line.startswith("*/", index):
                                block_comment = False
                                index += 2
                            else:
                                index += 1
                            continue
                        if escaped:
                            escaped = False
                        elif char == "\\":
                            escaped = True
                        elif quote:
                            if char == quote:
                                quote = ""
                        elif char in "'\"`":
                            quote = char
                        elif char == "#" or line.startswith("//", index):
                            break
                        elif line.startswith("/*", index):
                            block_comment = True
                            index += 2
                            continue
                        out.append(char)
                        index += 1
                    clean.append("".join(out))
                # Match templates as whole literals, including multiline bodies,
                # so quoted interpolation fragments cannot become false edges.
                if javascript:
                    literals = "\n".join(clean)
                    number, position = 1, 0
                    for match in re.finditer(
                        r""""(?:\\[^\n]|[^"\\\n])*"|'(?:\\[^\n]|[^'\\\n])*'|`(?:\\[\s\S]|[^`\\])*`""",
                        literals,
                    ):
                        number += literals.count("\n", position, match.start())
                        position = match.start()
                        value = match.group(0)[1:-1]
                        if match.group(0).startswith("`") and re.search(r"(?<!\\)(?:\\\\)*\$\{", value):
                            sink(number, "path", None, "template literal: " + value)
                            continue
                        if not _report_path_literal(value):
                            continue
                        prefix = literals[literals.rfind("\n", 0, match.start()) + 1:match.start()]
                        module = re.search(
                            r"(?:\brequire\s*\(\s*|\bimport\s*(?:\(\s*)?|"
                            r"\b(?:import|export)\b[^;]*\bfrom\s*)$", prefix,
                        )
                        base = (root / source).parent if value.startswith(("./", "../")) else root
                        sink(number, "import" if module else "path", base / value, value)
                else:
                    for number, line in enumerate(clean, 1):
                        _text_references(
                            line, source, root, {}, lambda _: False,
                            include_unresolved=True, prose_filter=True, read_shell_source=False,
                            report_sink=lambda _, kind, value, operand: sink(number, kind, value, operand),
                        )
        if _report_is_prose(source):
            continue
        read_code(text, "python" if _report_python(source, text) else
                  "shell" if _is_shell(source, text) else "text")
        if shell_candidates:
            # Reconcile the lexical inventory with semantic reader proposals.
            # A proposal may cover a whole expansion containing a literal token.
            proposed: dict[int, list[_ReportCandidate]] = {}
            for candidate in candidates[start:]:
                proposed.setdefault(candidate.line, []).append(candidate)
            for line, operand in shell_candidates:
                if not any(
                    operand == candidate.operand
                    or candidate.operand == "shell command: " + operand
                    for candidate in proposed.get(line, [])
                ):
                    candidates.append(_ReportCandidate(source, line, "path", operand))
    return _finish_report_candidates(candidates, root, tracked)


def _finish_report_candidates(
    candidates: list[_ReportCandidate], root: Path, tracked: frozenset[str]
) -> list[_ReportCandidate]:
    """Classify once, then apply the report's unique-reference identities."""
    priority = {"import": 0, "source": 1, "run": 2, "path": 3}
    sites: dict[tuple[str, int, str], _ReportCandidate] = {}
    unique: dict[tuple, _ReportCandidate] = {}
    for candidate in candidates:
        value, operand = candidate.value, candidate.operand
        target = _shown(value, root) if value is not None else None
        if (
            operand.startswith("external module:")
            or operand in {"/", "."}
            or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:/", operand)
            or (value is not None and Path(target).is_absolute())
        ):
            candidate.outcome = "external"
            unique["external", candidate.source, candidate.kind, operand] = candidate
            continue
        if target not in tracked and value is not None:
            package = _shown(value / "__init__.py", root)
            if package in tracked:
                target = package
        if target in tracked:
            candidate.outcome, candidate.target = "edge", target
            key = (candidate.source, candidate.line, target)
            if key not in sites or priority[candidate.kind] < priority[sites[key].kind]:
                sites[key] = candidate
            continue
        # The only fall-through: neither resolved nor external is never invisible.
        candidate.outcome = "unresolved"
        if not candidate.parsed:
            candidate.operand = "unparsed: " + operand
        unique["unresolved", candidate.source, candidate.line, candidate.kind,
               candidate.operand] = candidate
    for candidate in sites.values():
        key = ("edge", candidate.source, candidate.kind, candidate.target)
        if key not in unique or candidate.line < unique[key].line:
            unique[key] = candidate
    return list(unique.values())


def _report_references(root: Path, files: list[str]) -> tuple[
    set[tuple[str, int, str, str]], set[tuple[str, int, str, str]], Counter[str]
]:
    edges: set[tuple[str, int, str, str]] = set()
    unresolved: set[tuple[str, int, str, str]] = set()
    external: Counter[str] = Counter()
    for candidate in _report_candidates(root, files):
        if candidate.outcome == "edge":
            edges.add((candidate.source, candidate.line, candidate.kind, candidate.target))
        elif candidate.outcome == "external":
            external[candidate.kind] += 1
        elif candidate.outcome == "unresolved":
            unresolved.add((candidate.source, candidate.line, candidate.kind, candidate.operand))
    return edges, unresolved, external


def _report_circles(files: list[str], edges: set[tuple[str, int, str, str]]) -> list[list[str]]:
    """Iterative Kosaraju: linear graph traversal, no recursion-depth limit."""
    graph: dict[str, set[str]] = {path: set() for path in files}
    reverse: dict[str, set[str]] = {path: set() for path in files}
    for source, _, _, target in edges:
        graph[source].add(target)
        reverse[target].add(source)
    seen: set[str] = set()
    order: list[str] = []
    for source in files:
        if source in seen:
            continue
        seen.add(source)
        stack = [(source, iter(sorted(graph[source])))]
        while stack:
            node, children = stack[-1]
            child = next(children, None)
            if child is None:
                order.append(node)
                stack.pop()
            elif child not in seen:
                seen.add(child)
                stack.append((child, iter(sorted(graph[child]))))
    seen.clear()
    circles = []
    for source in reversed(order):
        if source in seen:
            continue
        component = []
        pending = [source]
        seen.add(source)
        while pending:
            node = pending.pop()
            component.append(node)
            for child in reverse[node]:
                if child not in seen:
                    seen.add(child)
                    pending.append(child)
        if len(component) >= 2:
            circles.append(sorted(component))
    return sorted(circles)


def _home_segments_count(segments: list[str]) -> bool:
    """A home form counts only with a literal first folder that is not exempt.

    Exempt names are whole segments and case-sensitive: ``.claude``,
    ``.claude.json``, ``.config``, ``.cache``, ``.local/state`` and
    ``.local/share``. ``.local/share/chezmoi`` counts. An empty segment list
    is a bare home form and does not count. ``.local`` followed by anything
    other than ``state`` or ``share`` counts.
    """
    if not segments or not segments[0]:
        return False
    first = segments[0]
    if first in _HOME_EXEMPT_FIRST:
        return False
    if first == ".local" and len(segments) >= 2 and segments[1] in _HOME_EXEMPT_LOCAL_SECOND:
        return segments[1] == "share" and len(segments) >= 3 and segments[2] == "chezmoi"
    return True


def _home_path_spans(text: str) -> list[tuple[int, int]]:
    """Spans of home-path hits. Absolute named homes always count; home forms do
    not unless a whole non-exempt literal folder follows. A tilde or variable
    segment that runs into a glob, variable or placeholder does not count. A
    Path.home() quoted literal is split on ``/`` and judged by the same segment
    rule.
    """
    absolute, tilde, variable, call = PERSON_TOOL_PATTERNS["home-path"]
    spans = [match.span() for match in re.finditer(absolute, text, re.IGNORECASE)]
    for pattern in (tilde, variable):
        for match in re.finditer(pattern, text, re.IGNORECASE):
            raw = match.group(1)
            if _home_segments_count(raw.split("/") if raw else []):
                spans.append(match.span())
    for match in re.finditer(call, text, re.IGNORECASE):
        segments = [
            segment
            for literal in _HOME_CALL_SEGMENT.findall(match.group(1))
            for segment in literal.split("/")
        ]
        if _home_segments_count(segments):
            spans.append(match.span())
    return spans


def _person_tool_hits(text: str) -> list[tuple[str, int, int]]:
    """Every hit in the whole file as (class, start, end) character offsets."""
    hits = []
    for name, patterns in PERSON_TOOL_PATTERNS.items():
        if name == "home-path":
            hits.extend((name, *span) for span in _home_path_spans(text))
            continue
        hits.extend(
            (name, *match.span())
            for pattern in patterns
            for match in re.finditer(pattern, text, re.IGNORECASE)
        )
    return hits


def _person_tool_counts(text: str) -> dict[str, int]:
    counts = dict.fromkeys(PERSON_TOOL_PATTERNS, 0)
    for name, _, _ in _person_tool_hits(text):
        counts[name] += 1
    return counts


def _shebang_names_python(text: str) -> bool:
    first = text.split("\n", 1)[0]
    if not first.startswith("#!"):
        return False
    words = first[2:].split()
    if words and PurePosixPath(words[0]).name == "env":
        words = words[1:]
    return bool(words) and re.fullmatch(
        r"python(?:3(?:\.\d+)?)?", PurePosixPath(words[0]).name
    ) is not None


def _python_text_spans(text: str) -> list[tuple[int, int]]:
    """Character spans of comment tokens and of module, class and function
    docstrings. Empty when the file does not tokenize and parse, or declares an
    encoding other than UTF-8 (its lines may then mean something else).
    """
    lines = text.split("\n")
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    try:
        encoding = tokenize.detect_encoding(io.BytesIO(text.encode("utf-8")).readline)[0]
        if codecs.lookup(encoding).name != "utf-8":
            return []
        tree = ast.parse(text)
        spans = [
            (starts[token.start[0] - 1] + token.start[1],
             starts[token.end[0] - 1] + token.end[1])
            for token in tokenize.generate_tokens(io.StringIO(text).readline)
            if token.type == tokenize.COMMENT
        ]
    except (SyntaxError, ValueError, LookupError, RecursionError, tokenize.TokenError):
        return []

    def offset(row: int, column: int) -> int:
        # ast columns count UTF-8 bytes; these spans count characters.
        return starts[row - 1] + len(lines[row - 1].encode("utf-8")[:column].decode("utf-8"))

    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        first = node.body[0] if node.body else None
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            value = first.value
            spans.append((
                offset(value.lineno, value.col_offset),
                offset(value.end_lineno, value.end_col_offset),
            ))
    return spans


# A heredoc delimiter word: quoted pieces, escapes and plain characters.
_SHELL_HEREDOC_WORD = re.compile(
    r"""(?:'[^'\n]*'|"[^"\\\n$`]*"|\\.|[^\s'"\\;&|()<>$`])+"""
)
_SHELL_ANSI_QUOTE_END = re.compile(r"(?:\\[\s\S]|[^'\\])*'")
_SHELL_CASE_WORD = re.compile(r"case(?![^ \t\n])")
# $'\t', $'\n', $'\x1f': the same text whether or not the quote is literal.
_SHELL_ANSI_ESCAPES = re.compile(r"\$'(?:\\[A-Za-z0-9]+)*'")


def _shell_comment_spans(text: str) -> list[tuple[int, int]]:
    """Character spans of whole-line shell comments, shebang excepted.

    A line is a comment only when this scanner reaches its leading ``#`` outside
    every quote, expansion, backtick span and heredoc body, at the start of a
    word. The answer is empty (the whole file is code) when the scanner cannot
    follow the file: an unterminated heredoc, quote or expansion; a heredoc
    delimiter it cannot read; a ``case`` inside a substitution (its ``)`` would
    close the substitution early); a ``#`` touching a parenthesis or redirect;
    a line continuation right after ``<`` or ``$``; ``((`` that does not
    close as ``))`` on its own line; ``<<`` inside a ``(( ))``, ``$(( ))`` or
    ``${ }`` span, which may open a heredoc the scanner would not see (a real
    shift gives up too); ``<<`` after an unclosed ``[``, or before a ``]`` that
    closes nothing after it, on its line, which may be a shift read as a
    heredoc; ``'`` inside a quoted ``${ }``; or ``$'`` there, unless the quote
    holds only letter and digit escapes.
    """
    spans: list[tuple[int, int]] = []
    # Open contexts, innermost last: [kind, open parentheses]. Kind "(" is a
    # $( ), <( ) or >( ) body, '"' a double-quoted string, "{" a ${ } expansion.
    frames: list[list] = []
    # Heredocs waiting for the end of their line: (delimiter, <<-, quoted, depth).
    heredocs: list[tuple[str, bool, bool, int]] = []
    word_start = True
    index = 0
    length = len(text)

    def line_end(position: int) -> int:
        end = text.find("\n", position)
        return length if end < 0 else end

    def arithmetic(position: int) -> int:
        end = _shell_balanced(text[:line_end(position)], position, depth=2)
        if text[end - 2] != ")":
            raise _ShellLexError("not arithmetic")
        # The span is skipped unread, and "((" may be two subshells.
        if "<<" in text[position:end]:
            raise _ShellLexError("heredoc opener inside arithmetic")
        return end

    try:
        while index < length:
            char = text[index]
            kind = frames[-1][0] if frames else ""
            if char == "\\":
                # An escaped newline joins two lines and starts no word.
                if text[index + 1:index + 2] != "\n":
                    word_start = False
                elif index and text[index - 1] in "<$":
                    raise _ShellLexError("line continuation inside an operator")
                index += 2
                continue
            if char == "`":
                index = _shell_backtick(text, index + 1) + 1
                word_start = False
                continue
            if char == "$":
                word_start = False
                if text.startswith("$$", index):
                    index += 2
                elif text.startswith("$((", index):
                    index = arithmetic(index + 3)
                elif text.startswith(("$(", "${"), index):
                    frames.append([text[index + 1], 0])
                    word_start = text[index + 1] == "("
                    index += 2
                elif kind != '"' and text.startswith("$'", index):
                    # zsh can read this quote as literal inside a quoted "${ }".
                    if (kind == "{" and ['"', 0] in frames
                            and not _SHELL_ANSI_ESCAPES.match(text, index)):
                        raise _ShellLexError("ANSI-C quote in a quoted expansion")
                    match = _SHELL_ANSI_QUOTE_END.match(text, index + 2)
                    if match is None:
                        raise _ShellLexError("unclosed ANSI-C quote")
                    index = match.end()
                else:
                    index += 1
                continue
            if kind == '"':
                if char == '"':
                    frames.pop()
                index += 1
                continue
            if char == '"':
                frames.append(['"', 0])
                word_start = False
                index += 1
                continue
            if char == "'":
                # Inside "${ }" a single quote is sometimes literal: give up.
                if kind == "{" and any(frame[0] == '"' for frame in frames):
                    raise _ShellLexError("single quote in a quoted expansion")
                end = text.find("'", index + 1)
                if end < 0:
                    raise _ShellLexError("unclosed single quote")
                index = end + 1
                word_start = False
                continue
            if kind == "{":
                # A <( ) or >( ) in here runs a command that is not read.
                if text.startswith("<<", index):
                    raise _ShellLexError("heredoc opener inside an expansion")
                if char == "}":
                    frames.pop()
                index += 1
                continue
            if char == "\n":
                index += 1
                word_start = True
                for delimiter, strip_tabs, quoted, depth in heredocs:
                    if depth != len(frames):
                        raise _ShellLexError("heredoc body across a substitution")
                    joined = False
                    while True:
                        if index >= length:
                            raise _ShellLexError("unterminated heredoc")
                        end = line_end(index)
                        line = text[index:end]
                        index = end + 1
                        ending = line.lstrip("\t") if strip_tabs else line
                        if not joined and ending == delimiter:
                            break
                        # In an unquoted heredoc a trailing backslash joins lines.
                        joined = not quoted and (len(line) - len(line.rstrip("\\"))) % 2 == 1
                heredocs = []
                continue
            if char == "#" and word_start:
                if index and text[index - 1] in "()<>":
                    raise _ShellLexError("ambiguous comment")
                end = line_end(index)
                leading = text[text.rfind("\n", 0, index) + 1:index]
                shebang = index == 0 and text.startswith("#!")
                if not leading.strip(" \t") and not shebang:
                    spans.append((index, end))
                index = end
                continue
            if text.startswith("<<<", index):
                index += 3
                word_start = True
                continue
            if text.startswith("<<", index):
                # In a[1<<2]= or $[1<<2] this is a shift; reading it as a
                # heredoc would skip the lines after it.
                before = text[text.rfind("\n", 0, index) + 1:index]
                after = text[index:line_end(index)]
                if (before.count("[") > before.count("]")
                        or after.count("]") > after.count("[")):
                    raise _ShellLexError("heredoc opener inside brackets")
                strip_tabs = text.startswith("<<-", index)
                index += 3 if strip_tabs else 2
                while index < length and text[index] in " \t":
                    index += 1
                match = _SHELL_HEREDOC_WORD.match(text, index)
                if match is None or text[match.end():match.end() + 1] not in (
                    "", " ", "\t", "\n", ";", "&", "|", "(", ")", "<", ">"
                ):
                    raise _ShellLexError("unreadable heredoc delimiter")
                raw = match.group(0)
                delimiter = _shell_unquote(raw)
                if not delimiter:
                    raise _ShellLexError("empty heredoc delimiter")
                quoted = any(mark in raw for mark in "'\"\\")
                heredocs.append((delimiter, strip_tabs, quoted, len(frames)))
                index = match.end()
                word_start = False
                continue
            if text.startswith(("<(", ">("), index):
                frames.append(["(", 0])
                word_start = True
                index += 2
                continue
            if word_start and text.startswith("((", index):
                index = arithmetic(index + 2)
                word_start = False
                continue
            if kind == "(":
                if word_start and _SHELL_CASE_WORD.match(text, index):
                    raise _ShellLexError("case inside a substitution")
                if char == "(":
                    frames[-1][1] += 1
                elif char == ")":
                    if frames[-1][1]:
                        frames[-1][1] -= 1
                    else:
                        if any(item[3] >= len(frames) for item in heredocs):
                            raise _ShellLexError("substitution closed before its heredoc")
                        frames.pop()
                        word_start = False
                        index += 1
                        continue
            word_start = char in " \t;&|()<>"
            index += 1
        if frames or heredocs:
            raise _ShellLexError("unterminated at end of file")
    except _ShellLexError:
        return []
    return spans


def _person_tool_split(source: str, text: str) -> tuple[dict[str, int], dict[str, int]]:
    """Split a file's hits into (code, text) counts; the two sum to the whole.

    A hit is text only when it lies wholly inside a comment or docstring span.
    Python and shell are told apart by name and shebang. Every other file type,
    and a file the two name differently, is all code.
    """
    python = source.endswith(".py") or _shebang_names_python(text)
    shell = _is_shell(source, text)
    spans: list[tuple[int, int]] = []
    if python != shell:
        spans = _python_text_spans(text) if python else _shell_comment_spans(text)
    code = dict.fromkeys(PERSON_TOOL_PATTERNS, 0)
    prose = dict.fromkeys(PERSON_TOOL_PATTERNS, 0)
    for name, start, end in _person_tool_hits(text):
        inside = any(first <= start and end <= last for first, last in spans)
        (prose if inside else code)[name] += 1
    return code, prose


def _report_person_tools(root: Path, files: list[str], assignments: dict[str, str]) -> None:
    """Append one base-map inventory; never interpret hits as violations.

    Tab-separated grammar: a ``person-tools`` heading, then sorted
    ``person-tool <JSON path> <count>...`` rows with code counts in
    PERSON_TOOL_PATTERNS order, then ``person-tool-total <class> <count>``
    for every class in that order. Those rows and totals cover files assigned
    to ``lanes`` and ``loop`` only, plus ``scripts/check-ledger-vendor.py`` and
    ``scripts/ledger-vendor-bump.py``. Next, sorted
    ``person-tool-runner <JSON path> <count>...`` rows for hit-bearing
    ``review-runner`` files and ``person-tool-runner <JSON path> read-error``
    for unreadable non-test runner files (one sorted list, by path), then
    ``person-tool-runner-total <class> <count>`` for every class (always
    printed, zero included). The text counts follow in the same two shapes:
    sorted ``person-tool-text <JSON path> <count>...`` rows with
    ``person-tool-text-total <class> <count>`` for the files the ``person-tool``
    rows cover, then sorted ``person-tool-runner-text <JSON path> <count>...``
    rows with ``person-tool-runner-text-total <class> <count>`` for the runner
    files. Both totals are printed for every class, zero included. Next is
    exactly one
    ``person-tool-excluded <files> <occurrences>`` line (``0 0`` if none):
    hit-bearing test/fixture files and their summed hits across all classes.
    A repo-relative path is a test/fixture if any folder above the file is
    exactly ``tests`` or ``fixtures``, or its filename matches ``test_*.py``,
    ``test-*.sh``, ``*.test.sh``, ``*_test.py`` or ``conftest.py``.
    This closed rule is case-sensitive; non-matches, including absolute or
    empty paths, remain counted. Exclusion precedes KEEP handling.
    A ``person-tool-keep`` heading follows, then sorted
    ``person-tool-keep <JSON path> <count>... <reason>`` rows for
    tracked, readable, report-eligible PERSON_TOOL_KEEP paths, even without hits,
    excluded from ordinary rows, runner rows and totals.
    Tests/fixtures produce no ordinary, runner or KEEP rows and contribute no
    totals. Other readable files are listed only with hits. Unreadable non-test
    lanes/loop files (including KEEP paths) use
    ``person-tool <JSON path> read-error`` and add no hits. Unreadable non-test
    runner files use ``person-tool-runner <JSON path> read-error`` and add no
    hits. Unreadable tests/fixtures add no excluded files or hits.
    The test/fixture exclusion and KEEP handling apply to runner files as they
    do to lanes and loop files: a runner test contributes to the excluded line,
    and a runner KEEP path is a KEEP row, not a runner row and not a total.
    Counts are case-insensitive lexical occurrences across the whole file,
    including comments and strings, not dependency edges, except the home-path
    exempt names below, which are case-sensitive. Home builders are literal
    $HOME/${HOME} and Path.home() forms; no evaluation is attempted.
    Code and text: every hit is found once over the whole file and counted in
    exactly one of the two, so for each file and class the code count plus the
    text count is the whole count. A file is listed in a row kind only when it
    has hits of that kind. Text is exactly: in Python (a ``.py`` name or a
    Python shebang), comment tokens and the string that is the first statement
    of a module, class or function; in shell (a ``.sh`` or ``.bash`` name or a
    shell shebang), a line whose first non-blank character starts a comment,
    except the shebang. A ``#`` line inside a heredoc body, a quoted string, an
    expansion or a backtick span is not a comment. Everything else is code: a
    trailing shell comment, every other file type, a file whose name and shebang
    say different languages, Python that does not tokenize and parse or that
    declares another encoding, and a whole shell file the scanner cannot follow
    (see _shell_comment_spans). The KEEP and excluded lines carry whole counts.
    Home-path class: an absolute ``/Users/<name>/`` or ``/home/<name>/`` path
    counts whatever follows. A home form (``~/``, ``$HOME``, ``${HOME}``,
    ``Path.home()``) counts only when a literal first folder name follows and
    that name is not exempt. For ``~/``, ``$HOME`` and ``${HOME}``, follows
    means a ``/`` then one or more whole ``[A-Za-z0-9._-]+`` segments
    separated by ``/``; a closing quote between the variable and the ``/``
    (as in ``"$HOME"/.x``) is allowed. Segments are matched whole: the match
    does not end mid-name. A literal segment that runs into a glob (``*``,
    ``?``, ``[``), a variable (``$``) or a placeholder (``{``) is not a
    finished segment, so that form does not count. An exempt name stays
    uncounted, and a home form followed directly by a glob, variable or
    placeholder does not count. For ``Path.home()``, follows means
    `` / "literal"`` or `` / 'literal'`` on the same line, spaces optional.
    A literal may contain ``/``-separated segments, and further quoted
    literals use that same form. Those segments, including ``.local/<second>``
    and the chezmoi exception, are judged by the same rule as the other home
    forms. Exempt first names, matched whole-segment and case-sensitively:
    ``.claude``, ``.claude.json``, ``.config``, ``.cache``, ``.local/state``,
    ``.local/share``. ``.local/share/chezmoi`` counts. A home form followed by
    nothing, a variable, a placeholder, a glob, a quote or a method call does
    not count. Any other literal first name counts. ``.local`` followed by
    anything other than ``state`` or ``share`` counts.
    Like the dependency report, code includes non-Markdown text/config files
    and extensionless files, but not the layer-map configuration itself.
    """
    totals: Counter[str] = Counter()
    runner_totals: Counter[str] = Counter()
    text_totals: Counter[str] = Counter()
    runner_text_totals: Counter[str] = Counter()
    keep: dict[str, dict[str, int]] = {}
    runner_file_rows: list[tuple[str, tuple]] = []
    text_file_rows: list[tuple[str, tuple]] = []
    runner_text_file_rows: list[tuple[str, tuple]] = []
    excluded_files = excluded_occurrences = 0
    print("person-tools")
    for source in files:
        assigned = assignments[source]
        ordinary = assigned in _PERSON_TOOL_TOTAL_PARTS or source in _PERSON_TOOL_LEDGER
        runner = assigned == "review-runner" and source not in _PERSON_TOOL_LEDGER
        if not ordinary and not runner:
            continue
        if source == "layers.json" or _report_is_prose(source):
            continue
        source_path = PurePosixPath(source)
        excluded = not source_path.is_absolute() and (
            any(part in {"tests", "fixtures"} for part in source_path.parts[:-1])
            or PERSON_TOOL_TEST_FILENAME.fullmatch(source_path.name) is not None
        )
        text = _read_text(root, source)
        path = json.dumps(source, ensure_ascii=True)
        if text is None:
            if not excluded:
                if ordinary:
                    print("person-tool", path, "read-error", sep="\t")
                else:
                    runner_file_rows.append((source, ("read-error",)))
            continue
        counts = _person_tool_counts(text)
        if excluded:
            if any(counts.values()):
                excluded_files += 1
                excluded_occurrences += sum(counts.values())
            continue
        if source in PERSON_TOOL_KEEP:
            keep[source] = counts
            continue
        if not any(counts.values()):
            continue
        code, prose = _person_tool_split(source, text)
        if not ordinary:
            if any(code.values()):
                runner_file_rows.append((source, tuple(code.values())))
                runner_totals.update(code)
            if any(prose.values()):
                runner_text_file_rows.append((source, tuple(prose.values())))
                runner_text_totals.update(prose)
            continue
        if any(code.values()):
            print("person-tool", path, *code.values(), sep="\t")
            totals.update(code)
        if any(prose.values()):
            text_file_rows.append((source, tuple(prose.values())))
            text_totals.update(prose)
    for name in PERSON_TOOL_PATTERNS:
        print("person-tool-total", name, totals[name], sep="\t")
    for kind, rows, sums in (
        ("person-tool-runner", runner_file_rows, runner_totals),
        ("person-tool-text", text_file_rows, text_totals),
        ("person-tool-runner-text", runner_text_file_rows, runner_text_totals),
    ):
        for source, fields in sorted(rows):
            print(kind, json.dumps(source, ensure_ascii=True), *fields, sep="\t")
        for name in PERSON_TOOL_PATTERNS:
            print(kind + "-total", name, sums[name], sep="\t")
    print("person-tool-excluded", excluded_files, excluded_occurrences, sep="\t")
    print("person-tool-keep")
    for source in sorted(keep):
        print("person-tool-keep", json.dumps(source, ensure_ascii=True),
              *keep[source].values(), PERSON_TOOL_KEEP[source], sep="\t")


def _assign_parts(files: list[str], mapping: dict[str, str]) -> dict[str, str]:
    """Longest key prefix wins; a file no key covers is ``unassigned``."""
    assignments = {}
    for path in files:
        candidates = [key for key in mapping if path == key or path.startswith(key + "/")]
        assignments[path] = mapping[max(candidates, key=len)] if candidates else "unassigned"
    return assignments


def part_blobs(root: Path, part: str, rev: str = "HEAD",
               only: tuple[str, ...] | None = None) -> list[tuple[str, str, str]]:
    """The files of ``part`` at ``rev``, read from git objects only.

    Returns sorted ``(path, mode, blob id)`` triples. ``layers.json`` and the
    file list both come from ``rev``, never from the working tree or index, and
    the ``parts`` map is checked by the same ``_part_map`` the report uses.
    Raises ``ConfigError`` for an unreadable ``layers.json``, a ``parts`` map
    that does not validate, or a file that is not a plain regular blob.
    ``only`` narrows the read to the entries equal to, or (for a name ending in
    ``/``) under, one of its names: an entry outside it is neither returned nor
    checked, so it cannot raise.
    """
    def git(*args: str) -> bytes:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
        if result.returncode != 0:
            raise ConfigError(f"git {args[0]} failed at {rev}")
        return result.stdout

    try:
        raw: Any = json.loads(git("show", f"{rev}:layers.json").decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"malformed layers.json: {exc}") from exc
    if not isinstance(raw, dict) or "parts" not in raw:
        raise ConfigError("malformed layers.json: no parts map")
    entries = {}
    for record in git("ls-tree", "-r", "-z", "--full-tree", rev).split(b"\0"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        mode, kind, blob = meta.decode("ascii").split(" ")
        entries[os.fsdecode(name)] = (mode, kind, blob)
    files = sorted(entries)
    assignments = _assign_parts(files, _part_map(raw["parts"], "parts", files))
    selected = []
    for path in files:
        if assignments[path] != part:
            continue
        if only is not None and not any(path == name or (name.endswith("/") and path.startswith(name))
                                        for name in only):
            continue
        mode, kind, blob = entries[path]
        if kind != "blob" or mode not in ("100644", "100755"):
            raise ConfigError(f"{path} is not a regular file blob (mode {mode})")
        selected.append((path, mode, blob))
    return selected


def report(root: Path) -> int:
    maps: dict[str, dict[str, str]] = {"": {}}
    try:
        layers, _ = _load_manifest(root, report_maps=maps)
        files = _tracked_files(root)
        _validate_coverage(files, layers)
        _validate_named_entries(files, layers)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    edges, unresolved, external = _report_references(root, files)
    circles = _report_circles(files, edges)
    circle_kinds = []
    for circle in circles:
        members = set(circle)
        circle_kinds.append(sorted({kind for src, _, kind, dst in edges
                                    if src in members and dst in members}))
    quote = lambda value: json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    base_assignments: dict[str, str] = {}
    for name in ["", *sorted(key for key in maps if key)]:
        mapping = {**maps[""], **maps[name]}
        assignments = _assign_parts(files, mapping)
        if not name:
            base_assignments = assignments
        print("cut", quote(name or "base"), sep="\t")
        largest = min(circles, key=lambda circle: (-len(circle), circle)) if circles else files[:1]
        print("largest", len(largest), quote(sorted({assignments[path] for path in largest})), sep="\t")
        upward = sum(1 for src, _, _, dst in edges
                     if assignments[src] in PART_RANK and assignments[dst] in PART_RANK
                     and PART_RANK[assignments[dst]] > PART_RANK[assignments[src]])
        unranked = sum(1 for src, _, _, dst in edges
                       if assignments[src] not in PART_RANK or assignments[dst] not in PART_RANK)
        print("totals", "upward", upward, "unranked", unranked,
              "unresolved", len(unresolved), sep="\t")
        print("external", "import", external["import"], "source", external["source"],
              "run", external["run"], "path", external["path"], sep="\t")
        counts = Counter((assignments[src], assignments[dst], kind) for src, _, kind, dst in edges)
        for (src, dst, kind), count in sorted(counts.items()):
            if src not in PART_RANK or dst not in PART_RANK:
                direction = "unranked"
            elif src == dst:
                direction = "same-part"
            else:
                direction = "upward" if PART_RANK[dst] > PART_RANK[src] else "downward"
            print("edges", quote(src), quote(dst), kind, count, direction,
                  "unranked", unranked, "unresolved", len(unresolved), sep="\t")
        pairs: Counter[tuple[str, str]] = Counter()
        for index, (circle, kinds) in enumerate(zip(circles, circle_kinds), 1):
            parts = sorted({assignments[path] for path in circle})
            print("circle", index, quote(parts), len(circle), quote(kinds), sep="\t")
            for path in circle:
                print("circle-file", index, quote(path), sep="\t")
            if len(parts) == 1:
                pairs[parts[0], parts[0]] += 1
            else:
                for at, part in enumerate(parts):
                    for other in parts[at + 1:]:
                        pairs[part, other] += 1
        for (src, dst), count in sorted(pairs.items()):
            print("circle-pair", quote(src), quote(dst), count, sep="\t")
        for path in files:
            if assignments[path] == "unassigned":
                print("unassigned", quote(path), sep="\t")
    for source, line, kind, target in sorted(edges, key=lambda edge: (edge[0], edge[3], edge[2])):
        print("edge", quote(source), quote(target), kind, line, sep="\t")
    for source, line, kind, operand in sorted(unresolved):
        print("unresolved", quote(source), line, kind, quote(operand), sep="\t")
    _report_person_tools(root, files, base_assignments)
    # --report is diagnostic: it exits 0 whatever the person-tool totals are.
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--report", action="store_true", help="Report tracked-file dependencies without enforcing rules")
    args = parser.parse_args()
    return report(args.root.resolve()) if args.report else check(args.root.resolve())


if __name__ == "__main__":
    raise SystemExit(main())
