# Hand-back (Grok lane shape)

The mutation table is unfenced, but the RED cell is only `1 failed` — no verbatim failure line.

| mutation | targeted test | guarded condition | verbatim RED | verbatim GREEN |
| --- | --- | --- | --- | --- |
| drop the guarded branch | test_feature | RED cell must carry the verbatim failure line | 1 failed | 1 passed in 0.02s |
