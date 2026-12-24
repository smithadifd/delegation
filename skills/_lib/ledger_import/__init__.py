"""The toolkit's markdown import into the ledger: ``ledger import``.

The import reads open and held asks, standing elections, topics and curated
roadmaps and maps them onto ledger events. It belongs to the loop, not to
the ledger, and is handed the roadmap parser by ``scripts/ledger``. The
ledger itself stays a leaf that imports only itself and the standard library;
this package reaches it through public modules and adds its verb through
the ledger's plugin seam (``ledger_plugins.MODULES``).
"""
