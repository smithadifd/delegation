# Queue tail-rule fixture

Per-PR attestation check: present

## Queue Q — fixture

| # | Item | Who | Size | Source | Constraints / gate |
|---|------|-----|------|--------|--------------------|
| Q1 | Review the sweep generator and exclusions | reviewer | S | fixture | **full** (MC-3). Generator review: EARLY, in parallel. SLICE: thin — one review. TAG: BAU — fixture |
| Q2 | Regenerate the repo-wide sweep | engineer | S | fixture | **light** (MC-1). LAST: mechanical regenerate + no-op check. SLICE: thin — one generated result. TAG: BAU — fixture |
