# Lane output (Sol build shape)

The builder wrote this output.md and no hand-back note. The mutation table is unfenced and the RED cell carries the verbatim failure line.

| mutation | targeted test | guarded condition | verbatim RED | verbatim GREEN |
| --- | --- | --- | --- | --- |
| drop the lane-output fallback | test_rfc1_sol_output_table_accepted_when_handback_note_missing | accept the table from lane output when the hand-back note is missing | 1 failed in 0.03s — AssertionError: expected observed RED | 1 passed in 0.02s |
