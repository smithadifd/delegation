"""The toolkit's own ledger verb plugins.

``scripts/ledger`` imports this module and passes ``MODULES`` to the ledger
CLI (``cli.main(plugin_modules=...)``). The ledger appends their verbs after
its own and refuses a name that is already taken, so a plugin can only add
verbs. List each plugin verb module here with a plain static import, so that
static import analysis sees it.

- ``ledger_import.import_cli``: ``ledger import``, the loop's markdown import.
- ``recall.ledger_verb``: ``ledger recall``, the transcript recall index.
"""
from __future__ import annotations

from ledger_import import import_cli
from recall import ledger_verb

MODULES = (import_cli, ledger_verb)
