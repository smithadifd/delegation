# Queue fixture — no SLICE clause

## Queue Q — fixture

| # | Item | Who | Size | Source | Constraints / gate |
|---|------|-----|------|--------|--------------------|
| Q1a | Parser boundary | builder | L | fixture | **full** (MC-3). Probe: `true` → ok → PRESENT. SPLIT: Q1a, Q1b — parser boundary. TAG: BAU — fixture |
| Q1b | Consumer update | builder | M | fixture | **full** (MC-3). Probe: `true` → ok → PRESENT. TAG: BAU — fixture |
