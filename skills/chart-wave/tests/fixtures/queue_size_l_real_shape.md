## Queue Example — trimmed production shape

**Budget:** 2 items · concurrency target: 2

| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| 1 | Parser boundary | builder | L | source note | **full** (MC-3). SPLIT: 1a, 1b — parser boundary. SLICE: thin — one behavior. TAG: BAU |
| 2 | Consumer update | builder | M | source note | **full** (MC-3). SLICE: thin — one behavior. TAG: BAU |

### INITIATIVE — "Example"

| # | Gate | State | Owner · expected cycle |
|---|---|---|---|
| Foundation | root seam | cleared | — |
| Proof | consumer proof | open | operator · next cycle |
