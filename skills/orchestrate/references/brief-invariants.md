# Brief invariants

Design rules that recur across review rounds, written once and rendered into briefs by row class. `skills/orchestrate/brief_invariants.py` is the one parser and selector for this file. `scripts/mk-builder-brief.py` renders the rules a row selects as the builder brief's `## Invariants` section, and `skills/orchestrate/references/review-briefs/mk-review.sh` renders the same selection, from the pull request's touched files, as the review brief's "Check these first" list. A register that does not parse renders no brief at all.

Caps: at most twelve rules, and at most five in any one brief. A selection of more than five refuses the brief. A row can carry every tag (through an `Applies:` row line), and a row with every tag selects every rule, so the records test that runs every tag subset holds the register to five rules in practice: to add a rule, merge it into one that says the same thing or retire one.

Tags, a closed set: `guard`, `merge-path`, `parser`, `launch`, `concurrent`, `all`. A row's tags are `all`, plus `guard` and `merge-path` when it names a file in `GUARD_PATTERNS` or the checker set, `parser` for the parser set, and `launch` for the launcher set (the sets in `skills/orchestrate/design_block.py`). A builder row may add tags with one row line `Applies: <tag>[, <tag>]...`. A rule is selected when its tags and the row's tags share a member; selected rules render in register order.

Grammar: each rule is a heading line `### I<n>: <title>` (n a positive integer, unique, ascending) followed directly by exactly four lines in this order: `- Rule: <text>`, `- Red test: <text>`, `- Cite: <text>` (holding at least one pull request reference, `#<digits>` or `owner/repo#<digits>`), and `- Applies: <tag>[, <tag>]...`. Blank lines may separate rules; nothing else may sit between or after them.

Owner of updates: the seat that adjudicates a round-2-or-later design-gap block amends this register in the fix pull request and names the rule (its `I<n>`) in the pull request body.

### I1: Proofs bind to live or immutable state
- Rule: A check that proves a state (READY, a receipt, a push, a removal, a landing) reads immutable or live state at use time: a commit sha, the live remote (`git ls-remote`), the live tip and its actual parent. A seat-writable file, a local tracking ref, a recorded tip or a cached run is never proof, and a remote that resolves to the repository itself never proves a push.
- Red test: plant derived state that disagrees with the live state (a stale tracking ref, an edited marker file, a cached run for another head) and assert the check refuses.
- Cite: READY binding, eight blocks on #1217; receipt binding on #1229, rounds 1 and 2; live-state gaps on #1249, #1253 and #1254. Folds the 2026-11-02 stopgap rule "every check reads live state, not cached or derived state".
- Applies: guard, merge-path

### I2: Text a lane or seat writes has a grammar before anything parses it
- Rule: Text a lane or seat writes (a hand-back, a report, a row line, a log line) has a stated grammar before any checker parses it: the exact accepted forms, and what each near miss does. The parser accepts only that grammar and refuses everything else by name.
- Red test: for each accepted form, a near miss (other case, an extra space, a bullet, a fence, a missing part) refuses with its named reason.
- Cite: the grammar cluster, nine rounds on rows with no stated input grammar: #1186, #1199, #1247, #1228. Folds the 2026-11-02 stopgap rule "text a lane or seat writes has a stated grammar before anything parses it".
- Applies: parser, guard, launch

### I3: The failure path after an irreversible step and every concurrent writer are stated
- Rule: The design states the failure path after every irreversible step (merge, push, delete, a sent message) and every concurrent writer of each file, ref or record the change reads or writes, and says what a rerun does after a stop at each step. No step deletes a remote branch: that stays with the owner.
- Red test: stop the run after each irreversible step and rerun it, then race a second writer at the same target; assert the state stays consistent and the rerun neither repeats nor loses the step.
- Cite: live-state gaps on #1249, #1253 and #1254. Folds the 2026-11-02 stopgap's failure-path and concurrent-writer sentence and its "no remote branch deletes" line.
- Applies: merge-path, concurrent, launch

### I4: Every rebuild or copy site honours the round's inputs
- Rule: Every path that rebuilds, copies or reviews a tree uses the round's inputs (head plus patch) at every site: first attempt, retry, fallback lane, and any newer path a main merge brought in. A receipt never names inputs its probes did not run on. Search the whole function and its callers for every copy or rebuild site, not only the one the ticket names; mutation copies go where the brief says.
- Red test: give the round a patch and drive each site in turn (first attempt, retry, fallback); assert each ran on head plus patch and that the receipt names only the inputs it ran on.
- Cite: receipt binding on #1229, rounds 1 and 2. Folds the 2026-11-02 stopgap rule "every path that rebuilds or reviews a copy honours the round's inputs" and its mutation-copy line.
- Applies: guard, merge-path

### I5: After a main merge, re-read what main changed
- Rule: After main merges into the branch, re-read every file main changed that the pull request also touches, and look for a sibling path the pull request's own rule should now cover.
- Red test: drive the path main added through the pull request's rule and assert the rule holds there too.
- Cite: the 2026-11-02 stopgap's "after a main merge" line; the review lane's main-merge contradiction check, #1220.
- Applies: all
