## Verdict: APPROVE

PR 9137 at head 93b97744, the expected head. The delta adds tests only, in `scripts/tests/test_review_run.py`: two parametrized cases (an event after the refusing `agent_end`, and `stopReason: "stop"`), a fresh-copy test for the Codex fallback, and a preflight test for a symlinked fallback raw output. With them, all four round 1 guard mutations now go red. `scripts/review` is unchanged in the delta.

### Issues
- none

### Minor notes
- The new fallback fresh-copy test covers only the `tracked-edit` and `untracked-file` leftovers. The retry test it copies also covers `moved-head` and `symlink-at-copy`. Removing the `make_mutation_copy` call already turns the test red, so the guard is pinned; adding the other two leftovers would only bring it level with the retry test.
- The round 1 note on the Sol slot still applies: the run keeps its Sol slot (`held_slots`) during the Codex fallback. This is conservative and not a finding.

### Evidence
- Ran (mutate clone at 93b97744): `python3 -m pytest -q scripts/tests/test_review_run.py -k "cyber_policy or fallback or symlink"` — 54 passed, 841 deselected (baseline). After each mutation was restored, the same 54 passed again and the clone was clean.

INTERVAL: none
