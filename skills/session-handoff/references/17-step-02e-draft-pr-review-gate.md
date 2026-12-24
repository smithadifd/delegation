### 2e. Draft-PR-and-review gate (NY-29(a) — the close gates its own DONE stamp, before any merge sitting)
Confirms NY-29(a) (`<roadmaps>/needs-you.md` § NY-29, ELECTED "Charter
all three" at session #225): *"a draft-PR-with-completed-review gate before
any merge sitting."* The incident this closes: a PR whose review had run
(APPROVE) but was never transcribed into a `**Review:**` block, and whose
draft flag was never flipped to ready, was nonetheless treated as done by a
later merge sitting (serotine#215, session #221). `orchestrate` § *Who
merges* already says a recommend-rung row's executor "opens the PR
(draft→ready)," and § *Review-attribution record* already says the
orchestrator writes the `**Review:**` block once both review passes return —
but both are prose describing what SHOULD have happened upstream, in the
build/review loop, and #221 shows a gap between that design and what actually
lands on GitHub can go unnoticed all the way to a merge sitting. This step is
the mechanized backstop, living in the closer exactly like 2b's
DECISIONS-terminality check does — the loop's one seat nothing else reviews
auditing the roller's own claim, live, rather than trusting the design
assumed the write-back happened.

**Scope — only this session's own NEW DONE-with-a-PR rows, never the SoT's
history.** Unlike 2b/2c, which page ledger history with `sot_rows.py
section <resolved-sot> --sessions`, this gate reads only:

```
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --queue <current>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --roll <current>
```

Those pages identify rows **this close's own step 3 is about to stamp DONE for
the first time this session** and that **carry a PR**. A row already DONE from
a prior session's stamp is unreachable here by construction. Re-litigating
its `**Review:**` block against AZ7's own "no backfill" rule would manufacture
exactly the flood 2b's own scoping already had to rule out on its first
unscoped run. A **PR-less DONE row** (report-only-by-charter, or
no-PR-by-design like the BA16 experiment class) has no PR for `gh pr view` to
inspect and is out of scope the same way it is for 2b's pointer-grain finding
— there is nothing here to gate.

**The check itself.** For every row in scope, fetch the row's PR live —
`gh pr view --json state,isDraft,body <pr>` (repo resolved the same way step
2's own `gh search prs` recon already resolves it) — and assemble one JSON
record per row: `{"item_id": "<id>", "state": "<state>", "isDraft": <bool>,
"body": "<body>", "pr_ref": "<repo>#<number>"}`. Pipe the assembled array
into

```
python3 ~/claude-toolkit/skills/session-handoff/draft_review_gate.py
```

(absolute path — same reason as every other script this skill invokes; §
Files). **`PASS` and exit `0` is the only mechanical pass; `FAIL` (exit `1`)
or the process erroring is a STOP**, the same discipline as § *Write-rail
verification*'s four rails, applied here against live `gh` state instead of
a diff. An OPEN row fails when its PR is still draft, when its body carries
no `**Review:**` (or `**Review (codex-built):**`, `ledger-formats.md` §
*Per-reviewer attribution*) block, or both. A MERGED row with a Review block
passes regardless of a stale `isDraft: true`; without that block it still
fails. The printed violation names every applicable reason, one line per
offending row, never a bare "not ready."

**On `FAIL`: do not stamp that row DONE this close.** Name it — item id, PR
reference, and which condition(s) failed — in this close's own report and in
the ledger reconciliation lines (the same "live wins, and the disagreement
is itself a ledger line" discipline step 2 already states). The row stays at
whatever non-terminal state actually reflects live truth (most often it
simply isn't DONE yet — hold it exactly where 2b/2c would already flag an
"ambiguous BUILT status" row, or stamp it HELD/BLOCKED if that is what the
gap genuinely is) until the write-back gap closes: an open PR flips ready,
and the orchestrator's `**Review:**` block lands. **This gate never writes
either fix itself** — flipping `gh pr ready` and transcribing the `Review:`
block are the ROLL/orchestrator's own actions (`orchestrate` § *Who merges*,
§ *Review-attribution record*), not a close-time repair; this step only
surfaces the gap and blocks the stamp that would otherwise paper over it,
exactly as 2b reads ledger decision receipts without authoring them.

**Also gates the merge-sitting-kickoff predicate, closing the "before any
merge sitting" framing at its other end.** The Model-selection heuristic's
merge-sitting eligibility test ("recommend-rung, reviewed clean, and
unmerged") is evaluated on a wave's **still-unmerged** backlog — rows this
step's own scope above does not reach, because they have not yet been
stamped DONE by anyone. Run the identical `draft_review_gate.py` check
against that candidate list too, before naming it in a merge-sitting
kickoff's binding PR list (cross-referenced at that predicate, below): a PR
failing this gate is excluded from the eligible list the same way a PARKed
or open-finding PR already is, and is named in the reconciliation lines
rather than silently dropped or, worse, carried into the sitting on the
strength of an untranscribed "LGTM."

**Fixture the parse logic; never a live call in a test.** `draft_review_gate.py`
calls `gh` nowhere and reads no file but the JSON it is given — the live `gh
pr view` calls are this step's own responsibility, not the script's, so its
test suite (`tests/test_draft_review_gate.py`) exercises `check_pr_readiness`
and `has_review_block` entirely against fixtured response shapes: a merged
draft with a Review block passes, one without a Review block STOPs, an open
draft STOPs, and the adjacent Review-block grammar remains covered.

