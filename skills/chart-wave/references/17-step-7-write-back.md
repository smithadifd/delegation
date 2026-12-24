### 7. Write-back (dry-run FIRST)
- **Default (no flag):** write the full report to `report_dir/<date>.md` and show proposed row filings without filing them. The interview answers are folded into each proposed contract.
- **`--write` / `--apply`:** after showing the proposal, step 4 lints and files each row with `row-item.sh file --new`. A refusal stops naming the row; never overwrite an existing spec.
- Write the kickoff and mandatory registry delta in the report only. No SoT write, registry write or `sot_commit` landing.
