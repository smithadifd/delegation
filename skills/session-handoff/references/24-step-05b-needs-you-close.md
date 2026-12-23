### 5b. NEEDS-YOU banner — CLOSE
Restate the SAME banner from step 3b(a) — same asks, same four fields (ask ·
effort in minutes · what it unblocks · the default if unanswered), and the
same `escalation-review:` stamp line beneath it — as the **last thing this
skill emits in the normal handoff flow**, immediately after the kickoff
block(s) from step 5. **The escalation review does not re-run here**: step
3b(a) already reviewed this banner, so its stamp covers every entry, the
delta is empty, and an empty delta means no spawn. That is the delta rule
reaching its base case, not an exemption from it — an ask that surfaced
after 3b(a) is unstamped, so it gets reviewed before this restatement ships.
Every `RESOLVABLE-NOW` flag ships as drafted, with its question attached to
the banner entry (step 3b(a)) — it was never posed live at 3b(a) in the
first place (CT11: the reviewer's flags always ship as drafted, in every
mode), so there is no in-session live answer to subtract here.
There is no answer-sink read in this restatement. It renders from
`<roadmaps>/needs-you.md` exactly as 3b(a) does — one reconcile-then-render pass
over the same file, with no extra folder scan.

**The scratchpad reconciliation runs again here too, and for the same reason
(BG3).** This restatement renders from `<roadmaps>/needs-you.md` exactly
as 3b(a) does — one more reconcile-then-render pass over the same file, on
the same four steps (append what is new, mark resolved what is now answered, render
the `## Open asks` section under the same volume control). The banner always
renders from the aggregation if the file is unavailable.
`delegation-loop.md` § v3's own text sets
the floor as "beginning or end (or both)"; this skill (like `orchestrate`'s
identical election) adopts the **stronger both-bookends policy** — every
handoff renders both, no picking one. The drowned-question miss happened
precisely because a question was surfaced once, mid-stream, and never
repeated, so it went unseen while the session kept running. A
banner shown only at the top is the same failure mode with the timestamp
moved. If anything in the open banner (step 3b(a)) was resolved between open
and close (an Andrew answer arrived mid-session), the close banner reflects
that; otherwise it is an exact repeat, not a summary. This step is
unconditional — it runs on every handoff this skill closes, regardless of
session type or whether the SWEEP trigger fired. **The one stated exception:
step 7's post-close verdict (AJ12b).** Post-close work happens after the
handoff has already run, by definition — so when step 7 fires, its verdict
line is emitted after this banner, not suppressed by it; this banner stays
the last word of the handoff proper, step 7 is the conditional word after
that. **BX12 adds a second stated exception and changes nothing about this
one:** step 6a hands this same banner to the declared question adapter once the write-back
has landed. It is a *transport* for what this step already emitted, not another
render and not another word — the terminal text this step prints is unchanged,
and a failed send never touches it.

