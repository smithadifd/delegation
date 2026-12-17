# Synthetic model-card regression

synthetic regression inputs; not model-performance evidence

All reviewer IDs, card metadata, rounds, findings, locations, verdicts and match
bases are invented. Nothing reproduces a recorded review or a human matching
judgement. The clockwork workshop and its files do not exist.

`replay.json` and `hits.json` use the unchanged version-1 model-card schema.
The scorer consumes the invented matches; it does not infer them.

| Round | Class | Incumbent | Candidate | Comparison |
|---|---|---|---|---|
| g | guard | 2 BUGs; rejects | 1 BUG match, 1 NIT-rated BUG match; approves | 1 BUG match; rejects |
| u | guard | 2 BUGs; rejects | 1 BUG match; rejects | no review |
| c | code | 2 BUGs, 1 NIT; rejects | 1 NIT-rated BUG match, 1 BUG matching the NIT, 1 unmatched BUG; approves | 1 BUG match; approves |
| l | light | no findings; approves | no findings; approves | no findings; approves |

Expected totals: 4 rounds, 6 incumbent BUGs, 2 BUGs found, 4 including NIT-rated
matches, 4 BUG claims, 1 false positive and 2 verdict agreements. Only g enters
the paired guard comparison: denominator 2, candidate/comparison finds 1/1.
The verdict is `not-qualify`: recall is below half, despite the guard tie.

| Class | Rounds | Incumbent BUGs | Found | Including NIT | BUG claims | False positives | Agreements | Rejected | Flagged |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| guard | 2 | 4 | 2 | 3 | 2 | 0 | 1 | 2 | 1 |
| code | 1 | 2 | 0 | 1 | 2 | 1 | 0 | 1 | 0 |
| light | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
