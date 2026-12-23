# Handoff packet

The ROLL seat's WRAP packet: its size cap, paging rule and layout, cited from [roll-wrap.md](seat-cards/roll-wrap.md) § Stop rules. `packet_writer.py` reads and writes the layout's § 3, and `scripts/launch-seat.sh` carries its § 0 and Open elections inline into a continuation kickoff; `skills/orchestrate/tests/test_handoff_packet_template.py` feeds the layout below to both, so this file and those tools cannot drift apart.

## Packet shape (20 KB cap)
A `handoff-<seat>.txt` is capped at 20 KB (`wc -c`; at most 20,480 bytes). See [brief-convention.md](brief-convention.md). Reserve the absolute paths to `handoff-<seat>-part2.txt` and any further parts in § 0 before launch, even if those parts are not needed yet; the launch call always names the first file. Check the size before launch and after every drain-time append (WRAP step 3 in [roll-wrap.md](seat-cards/roll-wrap.md) § Stop rules). When an append would cross the cap, append it to the next already advertised part instead; keep each part at or below 20 KB. If the reserved parts cannot hold another append, send the new part's absolute path to the successor over `SendMessage` before writing it. Do not rewrite or move text already visible to the successor; the one exception is filling a helper-added § 3 row's `<fill>` values in place before `--check`. The launcher's continuation kickoff carries the packet's § 0 (the verbatim rule sentence and start row) and the section headed Open elections inline; live packets put DONE at § 4 and Open elections at § 6, so the heading text governs. Carry the `Director scratch:` line forward verbatim into every `handoff-<seat>.txt` § 0 so continuation seats inherit it. Keep these two sections short. The successor pages every other section by heading (`grep -n '^## '`, then a bounded `sed -n`), never reads the packet whole, and collects § 3 only after `packet final`. A predecessor's sections are referenced by path (`handoff-<prior>.txt § N`), never inlined or copied forward; a row's history stays in its hand-back and the SoT. For the first two successors after this change lands, record the packet path and `wc -c` size at birth, then read the first `context.tsv` row for that successor as birth `turns=` and `context=`. At its first actual builder dispatch, note the dispatch timestamp, row, and `context.tsv` `turns=` sample at or immediately after that time. Subtract birth turns from dispatch turns, and record the source rows and delta in the PR follow-up comment or next close; `context.tsv` has no dispatch marker by itself.

### Handoff packet template

The handoff packet layout:

```markdown
# handoff-<seat>.txt
## § 0 Rules
Director scratch: <absolute path, copied verbatim from your brief; omit only when no director supervises>
The § 3 lanes belong to <seat> until you receive "packet final: <this packet's path>" over SendMessage; start at the row named below and collect this packet's § 3 only after that.
START: <row>

## § 1 Rows
- <row>: <status>

## § 3 Lanes
- <row>: <owner/repo>#<n> [<STATUS>]
  PR and head: <owner/repo>#<n>@<head>
  round per family: <family> r<n>/<cap>
  last verdict per family: <family> <verdict>
  open BUG ids: <ids|none>
  hand-back and result paths: <hand-back> <result>
  grants and waivers: <text|none>
  next step: <step>
  title: <PR title>

## § 4 DONE
- <row>: <summary>

## § 6 Open elections
- <row>, <question id>, <ask path>, <reply present y/n>

## § 7 Builder record
- <row>: <outcome>, <counts>; rounds-to-APPROVE, BUG classes per builder per row class
```

Each § 3 in-flight row carries a round ledger, one indented `<label>: <value>` per line: PR and head, round per family out of the cap, last verdict per family, open BUG ids, hand-back and result paths, grants and waivers, next step, then title last, verbatim to end of line. The head line holds only the row, the PR and the bracketed status.

Write each § 3 PR as `<owner/repo>#<n>` or its full GitHub PR URL; a bare `#<n>` does not identify the repository. Before `packet final`, `packet_writer.py` (or `gh pr list --state open --search 'head:roll-'` per repo) diffs open PRs against § 3. Each PR's receipts stay in the `<scratch>/receipts` store `scripts/review run` wrote, never a copy or hand-built one; its reader refuses a store overlapping a lane-writable root it can name, and unindexed receipts. Merge with `merge-pr.sh <PR URL> <full sha> --items ID[,ID]`: the merge gate reads review records from the ledger `LEDGER_DB` names, a harden needs a ledger child item and a waiver is a ledger grant.

The merge gate normally requires both model-family receipts on the pinned head. After a fix round, family F's earlier receipt at PR commit A may instead carry when it is a clean approval at the required tier, A remains on the pinned head's first-parent chain, and family G has a clean approval on the fixed head from an enforced immediately preceding round whose `--base` is A or a later commit on that chain. Git diffs use 40-hex OIDs, renames disabled. If a fix changes any path in the PR diff F reviewed at A, `receipt_carry_forward_reviewed_file_touched` refuses and F must re-review. A clean default-branch merge may follow the fixed head only through the same unrelated-update proof below.

The fail-closed unrelated-update proof accepts both an exact two-family approved head and that split fix-round approval. The reader proves each candidate approved head nearest-first and names the nearest whose proof holds; when none holds, it refuses with the nearest candidate's reason. Receipt code identity is the reviewed root tree; every non-superseded target-PR BUG blocks regardless of tree; and the only temporal exemption is a marker-backed, strictly lower round in the same runner directory lane than that lane's receipt at the approved head. Those provably pre-approved-head receipts are not fetched; every other off-chain receipt head is fetched from the target repository. The PR patch must retain the same verbatim patch-id, advanced-base paths (with renames disabled) must not overlap PR paths, every later first-parent commit must be an unedited two-parent merge whose second parent belongs to the fetched base, and a full-tier run on the pinned head must have every job the review runner treats as required succeeded, with any other job succeeded or skipped (every job when the required set cannot be read). A later clean receipt from the same lane at the approved head clears that lane's earlier BUG only under the existing temporal rule; every other BUG remains a veto. A force-push or rebase that drops A gets no carry-forward. Any failed proof preserves the ordinary stale-head or one-family refusal, except the reviewed-file overlap's distinct refusal.

Main moved? update-branch, wait for CI, run merge-pr.sh with the new SHA. After a fix, re-run only the family that flagged it unless the fix touched a path the approving family reviewed; then both families re-review.
