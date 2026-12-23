### 2. Gather live ground truth (never trust the doc over live state)
Cheap main-loop recon — the same discipline `orchestrate` opens with, run in
reverse to verify claims:
- Open PRs across repos: `gh search prs --author @me --state open --json number,title,repository,isDraft,url,createdAt`; retain `createdAt` for the close report without another network call.
Before reconciling live state, page the current queue and ledger history with
the shared grammar; do not load unrelated SoT sections:

```
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --queue <current>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --sessions
```

- Recent merges this session's window: `gh pr list --repo <r> --state merged --limit 20 --json number,title,mergedAt,mergeCommit`, run **per repo** — never the org-wide search form, which has a 100-result cap and index lag that can silently drop or stale-date a merge feeding the un-stamped-merge probe below.
- **Un-stamped-merge probe (`delegation-loop.md` § *Close-time mechanization* rule 2):** any merge in that recent-merges read on a wave/`roll-*` head branch timestamped AFTER the SoT's newest ledger stamp and claimed by no ledger is a first-line finding — a prior session died between its work and its stamp; reconcile or reconstruct it before this close stamps anything else. Print the clean case too (`un-stamped-merge probe: <n> repos, 0 orphan merges`).
- CI state on anything still open (`gh pr checks <n>`), and stranded worktrees
  (`git worktree list` per repo) that a dead runner may have left.
- Reconcile each against what the SoT/memory claims. Where they disagree, **live
  wins** and the disagreement is itself a ledger line ("doc said O2 GATED; #38
  is merged + deployed → gate SATISFIED").

