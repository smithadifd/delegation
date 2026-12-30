## Verdict: APPROVE

Round 3 checks the delta from 00205b77 to 4fa3d343. It adds one test that covers round 2's untested `or inside(outer)` clause, and a README line about plugin verbs. The new test goes red when I remove that clause, and the README line matches the code.

### Issues
- none

### Minor notes
- Round 1's open README note is now closed. `README.md:435` says a plugin verb is listed in `MODULES` in `skills/_lib/ledger_plugins.py`, and `scripts/ledger` does pass that list to the CLI (`plugin_modules=ledger_plugins.MODULES`).

Resolved carried: scripts/check-layers.py:649@f68cd7c8828c778e

### Evidence
- Head checked: the worktree and the mutate clone are both at `4fa3d343f1641c30389cbe04f7a41e7cca51a1e8`. The delta is one commit that touches two files: `scripts/tests/test_check_layers.py` (+20) and `README.md` (+2).
- Ran in the mutate clone, with HOME set to a sandbox folder and a fresh `PYTHONPYCACHEPREFIX` for each run:

INTERVAL: none
