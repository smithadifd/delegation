# Hand-back (CI9 r2 shape)

Mutation evidence is a fenced summary, not an unfenced table.

```
| mutation | targeted test | guarded condition | verbatim RED | verbatim GREEN |
| --- | --- | --- | --- | --- |
| drop the guarded branch | test_feature | table must be unfenced | 1 failed in 0.03s — AssertionError: expected observed RED | 1 passed in 0.02s |
```
