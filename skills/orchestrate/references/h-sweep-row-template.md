# H-SWEEP row template

One sweep row is charted at every wave close, for every repository that has
open `-H` hardening tickets (owner election: the sweep runs at each wave close,
with the seven-day alarm as the floor). It bundles the test-only `-H` tickets
of one repository so they land as one small change rather than one pull request
each. Code-bearing `-H` tickets are not bundled here: they ride the next row
that names their file (`roll-dispatch.sh` prints them under
`## Hardening in scope`), or get a row of their own.

Row id: `H-SWEEP-<wave>` (one per repository when a wave leaves debt in more
than one; add the repository short name, `H-SWEEP-<wave>-<repo>`).

```
Row: H-SWEEP-<wave> — land the open test-only -H tickets for <owner/repo>
Size: S (up to five tickets) or M
Merge class: MC-1 when every bundled ticket is test-only; a ticket that touches
  production code leaves the bundle
Repo: <owner/repo>
Collision group: <the test files the bundled tickets name, one path per entry>
Tickets: <ID-H<n>, ...>  (open at chart time; each heading is `### Ticket: <ID>-H<n>`)
Change: for each ticket, add the test or assertion its Prompt/Test line names,
  with the mutation its ticket gives; touch no production file.
Proof: each ticket's mutation turns its named test red, the restored file turns
  it green. Close each ticket in its roadmap by putting the line
  `- **DONE <date>** in <repo> #<pr>: <test name>, mutation red then green.`
  directly under that ticket's `### Ticket:` heading (a line appended at the end
  of the file closes the file's last ticket, not this one).
  The landing change cannot edit another repository's roadmap, so the chart
  seat records the DONE lines when the row merges.
```

Chart-time steps:

1. Run `python3 scripts/hardening_debt.py debt` (harness root from
   `HARNESS_ROOT`) and read the `H-debt:` line. The same line, and an alarm at
   seven days or twenty open tickets, is in the `waste-audit.py --scope week`
   report.
2. List the open `-H` tickets per repository with
   `python3 scripts/hardening_debt.py scope --row-lines <file naming the
   Collision group> --repo-path <clone of the repository>` (without
   `--repo-path` the repository is unknown and no ticket is listed); an `unparsed:` line is a heading to fix by hand first.
3. Chart one `H-SWEEP-<wave>` row per repository whose open tickets are all or
   partly test-only. Tickets that need production code stay open and are named
   in the chart note.
4. Record the open count and oldest age at the wave close in the close record,
   so the debt has a measured trend.
