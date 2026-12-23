### 7. Post-close addendum — mandatory, self-reporting (AJ12b)
The Gotchas entry *"Post-close work re-opens the mirror obligation"* mandates
the refresh; this step is what makes that refresh **self-enforcing** — it is
not satisfied by refreshing quietly, only by refreshing AND reporting, every
time. This step fires whenever the Gotchas entry's trigger fires; it is the
enforcement half of that obligation, not a separate one.

**How this relates to step 6's equality assertion (AS5) — two different
windows, neither redundant.** Step 6 asserts the mirror and §6 are equal *at
the moment the close writes them*; this step asks whether they are **still**
equal after the session went on to change something. Step 6 can say nothing
about state changes that had not happened yet when it ran, and this step
cannot fire at all unless a post-close state change occurs — so neither
covers the other's window. What the assertion does buy this step is
**attribution**: when step 6's assertion **passed**, the two sides entered
this window byte-equal, so a non-empty diff here can only be genuine
post-close movement, not a derivation artifact this skill manufactured — and
when it **failed**, that failure is already on the record as its own defect
line, so a diff here is read against a starting point known to be bad rather
than silently misattributed. Either way the reader is never guessing which
of the two produced it. That is the #125 failure mode retired — the first
live AJ12b run found real drift, but its cause was two independent renders
of one block, so the detector fired at a defect upstream of the thing it was
built to watch.

**What AS5 changes here, precisely — and what it does not.** The **trigger,
the verdict forms and the invariant are untouched**: nothing below is
narrowed, made conditional, or made skippable by step 6's assertion, and the
mandated clean literal in particular is never withheld because of it. The
**sequence is touched**, in three places, each of them to keep the diff
honest rather than to weaken it: sub-step 1 now names the same verbatim §6
extraction step 6 uses; **sub-step 2b is new** (both of the things a
block-vs-block diff structurally cannot see are checked directly); and
sub-step 3 resolves kickoff conditionals **in §6 first**, then re-extracts,
instead of resolving them on the mirror alone. One bullet is also **added**:
because 3(a) writes SoT content, the **write-gating bullet** below answers
the three gates step 6's identical edit sits behind (report-first, `--write`,
`sot_commit` landing) rather than leaving them inherited by implication.

**This step's reachable inputs, stated plainly (the AS5 question).** Before
AS5 the paste-block diff also fired on render noise — two renders of one
block disagreeing — and that noise is now gone by construction, so the
inputs that remain are named rather than assumed, and each is named by what
**originates** it, never by this step's own remedy (an input that exists
only because sub-step 3 wrote it would be circular, and would not detect
anything). Three, all independent of this step: **(i) the mirror's own
content went stale** — banner rows cleared or renumbered, the report/
wave-card pointer invalidated (detected by 2b(a); invisible to the block
diff by construction); **(ii) the world moved out from under the kickoff** —
a merge landed, a gate cleared, a promotion the block still calls pending,
so *both* copies of the block are equally stale and the diff stays empty
while the text is false (detected by 2b(b), against live state rather than
against a diff — the ground that then obliges 3(a)'s §6 write); **(iii) §6
or the mirror moved by some other hand** — a later close, an out-of-band
edit to either file. Sub-step 3(a)'s own §6 write is deliberately **not** on
this list: it is the remedy these inputs trigger, not a fourth input.
Render noise is not on it either — it was never signal, it was the defect.

The relationship runs one way only: step 6's assertion cleans up the *inputs*
to this diff, and this step's verdict covers the post-close window only — it
never retroactively certifies step 6, so a failed step-6 assertion still
ships its own defect line alongside whatever this step reports.

- **Trigger — ANY post-close state change.** Same enumeration as the Gotchas entry: banner items cleared live, extra merges, a promotion, a supervised apply, or any other session state-change after the handoff (step 6) has already run. Post-close answer files are not a close trigger; post-close state changes are evaluated through the durable close records.
- **Operation — re-derive, diff, and (on drift) refresh + re-verify.** The
  full sequence, in order:
  1. Re-derive the mirror's paste-block — the kickoff block(s) Andrew pastes
     verbatim (step 5) — from the current §6 page:
     `python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot>
     --heading '## 6. Kickoff prompts'`. Take its fenced blocks verbatim;
     never re-render them from a drafting pass. `current` is the load-bearing
     word: post-close work may have moved §6 since step 6 read it, and that
     movement is exactly what this diff exists to catch. **On a dry-run-only
     close**, write the exact proposed content step 6 used to a narrowly named
     scratch file and run the same `sot_rows.py section <proposed-sot-temp>
     --heading '## 6. Kickoff prompts'` call against it; the on-disk §6 was
     never this close's, so reading it would report the previous session's
     kickoff as this session's drift.
  2. `diff` it against the paste-block this session's own per-session mirror
     file (step 6, AJ12a) currently holds — the block, not the whole file:
     the mirror also carries the NEEDS-YOU banner and the report pointer
     (step 6), so diffing the file entire can never come back empty and the
     clean verdict below would be unreachable.

     **2b — then check the TWO things a block-vs-block diff structurally
     cannot see (AS5).** (Kept inside sub-step 2 rather than renumbered, so
     the verdict forms below still cite sub-steps 2 and 4 by their original
     numbers.) Sub-step 2 compares the mirror's copy of the block against
     §6's copy of the block. That comparison is blind in two directions at
     once, and **both must be checked or the clean verdict is unearned**:
     - **2b(a) — the mirror's own content.** The close NEEDS-YOU banner and
       the report/wave-card pointer are rendered by this skill and are
       **not** extracted from §6, so no change to either can ever appear in
       a block diff.
     - **2b(b) — the world the block describes.** When reality moves out
       from under the kickoff, **both copies of the block go stale
       together** — so they still match each other perfectly, and the diff
       stays empty while the text on the Desktop has become false. A merged
       PR, a cleared gate, a landed migration: the block diff cannot see any
       of it, *because it never compares the block to anything but itself*.
     Before AS5 both gaps were masked by accident: two independent renders
     made sub-step 2 fire on ordinary render noise, and the refresh it
     triggered swept banner and conditionals along with it — by luck, not by
     rule. Step 6 now asserts both block sides byte-equal at the close, so
     sub-step 2 is empty **by construction** until something moves §6 — which
     is the point, and which also means an empty block diff is now *silence*
     about (a) and (b), never a clean bill for either. Treating sub-step 2 as
     the sole gate would let a banner row that post-close work already
     cleared sit on the Desktop under a clean verdict, **and** ship a kickoff
     that re-litigates a merge already landed — the two halves of the exact
     failure the Gotchas entry names ("A cleared ask still showing on the
     Desktop … or a kickoff that re-litigates a gate already cleared"). So
     evaluate the **trigger's own enumeration** directly against the mirror
     and against live state — this is a check against reality, not a diff:
     *did the post-close state change answer, clear, resolve or renumber
     anything the banner renders (an ask answered, a gate cleared, a merge
     landed, a promotion), invalidate the dated report/wave-card pointer,
     **or make any conditional in the paste-block false (a gate cleared, a
     merge landed, a promotion the kickoff still assumes pending)**?* If yes
     to any limb, the mirror — and, for that last limb, §6 itself — is stale
     even with sub-step 2 empty, and the refresh below is owed on that
     ground alone. Record which ground fired — block diff, 2b(a), 2b(b), or
     several — since the correction line in the verdict names it, and since
     3(a) runs only for 2b(b) and the block-diff ground.

  3. **On a non-empty diff — or a stale mirror or §6 per 2b — sweep AND
     refresh; detection alone does not complete this step.** Sweep resolves
     any stale conditional phrasing the state change should have removed;
     this is not new scope, it is the same clause already shipped in this
     skill's Gotchas — *"kickoff conditionals resolved to what is now
     true"* — reused here, not redefined. **The sweep resolves them in the
     SoT's §6 FIRST, and the mirror receives them by re-extraction — never
     the reverse (AS5).** Resolving a conditional on the mirror side only
     would be a second render of the block — the exact divergence step 6 now
     asserts against — and it would leave sub-step 4 comparing a resolved
     mirror against an unresolved §6, i.e. permanently non-empty,
     structurally blocking the clean literal on an ordinary path. So, in
     order: **(a)** edit §6 in the SoT, under step 6's own §6-replacement
     scoping (the same section, nothing else in the file) — this is
     *edit type (3) of the four scoped edit types (§ What this skill is),
     performed a second time* in the post-close window, alongside the
     ledger-stamp addendum the Gotchas entry already mandates — never a
     *new*, fifth kind of edit, and never AZ12's edit (4), which this
     post-close window does not perform; **(b)** re-run
     sub-step 1's extraction against the newly-written §6; **(c)** perform
     the refresh —
     rewrite this session's own per-session mirror file **whole** (the
     Gotchas mechanics — banner rows dropped AND renumbered, and the
     paste-block replaced by the freshly extracted one) and regenerate the
     union index (step 6, AJ12a). If §6 itself cannot be written, **never**
     resolve the conditional on the mirror alone to make the diff go away —
     report it instead as its own named defect line, in the same shape step
     6's assertion failure uses (`post-close §6 resolution FAILED: <why> —
     the kickoff still carries a conditional that is no longer true`), and
     stamp it for SWEEP. That line is additive and changes nothing below: if
     the re-diff comes back clean the literal still ships, because the mirror
     genuinely does match the SoT — both simply still carry the conditional,
     which is what the defect line is there to say out loud. A session that
     reports drift and stops, never performing this rewrite, has not
     completed the step.
     **Which grounds reach (a).** The block-diff ground and **2b(b)** both
     do — 2b(b) is the ground that exists precisely because a stale
     conditional leaves the two block copies matching, so §6 is the only
     side that can be wrong and (a) is the only thing that can fix it. A
     refresh on **2b(a) grounds alone** (banner or pointer moved, the block
     still true) needs no §6 edit and no re-extraction: the paste-block is
     already correct and is re-extracted unchanged, and (c) runs by itself.
     Either way it is "drift found and repaired" for the verdict below, so
     the correction line ships with the clean literal naming what moved.
     **The block that sub-step 4 re-diffs is the one from (b)** — or, where
     (b) did not run, a fresh sub-step-1 extraction taken after (c); never a
     block cached from before the refresh.
  4. **Re-diff to verify.** After the refresh, re-run the same diff (the
     re-derived block against the just-rewritten mirror file's paste-block)
     to confirm the rewrite actually landed clean rather than assuming it
     did — this re-diff's result, not sub-step 2's, is what the verdict
     below reports.
- **Write gating for this step's own SoT edits (AS5) — the three gates step
  6's identical edit sits behind, answered here rather than inherited.**
  Sub-step 3(a) writes §6: the same section, the same edit type that step 6
  performs only behind a shown diff, an explicit `--write`, and the
  `sot_commit` landing. This step runs in a different window, so each gate
  gets a stated answer:
  - **Only a close that actually wrote may write here.** Step 7's SoT edits
    — the ledger-stamp addendum and 3(a)'s §6 resolution — require **this
    close to have run `--write`**. The Trigger's "after the handoff (step 6)
    has already run" is satisfied by a **dry-run** too, so this is the case
    to get right: on a dry-run-only close the on-disk SoT still holds the
    *previous* §6 while the mirror holds this run's proposed one, so an
    unscoped step 7 would (1) read that gap as post-close drift, and (2)
    "resolve" it by writing the very §6 the user just declined to write —
    sweeping the previous session's kickoff on the way. Neither is
    acceptable, and before AS5 neither was possible, because step 7 touched
    no SoT at all. So on a dry-run-only close: **sub-step 1 extracts from
    the same proposed content step 6 used** (its documented dry-run source,
    which is what the mirror was built from — otherwise this diff reports
    the previous session's §6 as drift); the refresh rewrites **only** the
    mirror and the index; and any conditional that would need a §6 edit is
    **reported as owed, never performed** — `§6 resolution owed at --write:
    <what>`. The verdict forms below are unaffected: the mirror is still
    made to match its own source, so a clean re-diff still emits the
    literal, with the owed-line beside it.
  - **3(a) is exempt from report-first, and the exemption is narrow.**
    `--write` has already happened by the time this step can fire, Andrew
    has already seen and approved that diff, and the Gotchas obligation is
    explicitly *same-breath* — a second dry-run cycle for a one-line
    conditional resolution is exactly the "separate later step" that entry
    forbids (the ledger-stamp addendum has always been written on the same
    terms). The exemption is bounded two ways. **Scope:** 3(a) may ONLY
    resolve conditionals to what is now true. It may not re-scope, re-order,
    re-emit or otherwise rewrite a kickoff — a kickoff that needs *rewriting*
    is a fresh close, with its own dry-run and its own `--write`, never an
    addendum. **Visibility:** it is shown, not hidden — the addendum reports
    the before/after of every conditional it resolved, in the same message
    as the verdict. Report-*with*, rather than report-first.
  - **Landing follows `sot_commit`, exactly as step 6's write does.** When
    it is true (the live config's setting) and this close landed the SoT,
    3(a)'s §6 resolution and the ledger addendum **re-land the same way** —
    staged, committed `docs:`, pushed — because the next session boots from
    the *committed* SoT, and an unlanded resolution would leave the very
    conditional this step just resolved sitting in the doc that session
    reads. When it is false, the user lands it, and the addendum says so
    (`SoT dirty: post-close §6 resolution + ledger addendum unlanded`)
    rather than leaving it silent.
- **Emission — state the verdict, unprompted, every time; the verdict is the
  POST-REFRESH result, never the pre-refresh detection.** The election's
  purpose — always stating whether the CLAUDE-NEXT
  prompt was updated — is only answerable from post-refresh state, and the invariant
  below binds the refresh, not the detection. This is not three disjoint
  forms to pick one of — it is: the clean literal is mandatory on **every**
  clean-ending outcome, the correction line is mandatory **in addition** when
  drift was found and repaired (augmenting the literal, never replacing it),
  and the failure form is its own distinct case that never carries the clean
  literal:
  - **Every clean-ending outcome emits the literal, unconditionally** — that
    covers BOTH no drift ever found (sub-step 2 already empty) AND drift
    found and the refresh's re-diff (sub-step 4) now coming back empty:
    state it in exactly this form — **"mirror matches SoT, no drift"** (that
    literal string, unwrapped, so it stays greppable and matches the
    election verbatim). This is the one stable, greppable token every clean
    ending carries; no clean path is exempt from it.
  - **When that clean ending was reached by finding and repairing drift,
    ALSO state — alongside the literal, never in place of it — what
    drifted and that the re-diff is now clean:** append the shape **"drift
    found and corrected: <what>"** — e.g. `mirror matches SoT, no drift.
    drift found and corrected: GATED line + NEEDS-YOU still referenced the
    cleared O9 gate.` Both lines are mandatory together on this path; the
    correction note is additive detail, never a substitute for the literal.
  - **The re-diff (sub-step 4) is still non-empty after the refresh:** the
    step has failed — this is its own distinct case, stated explicitly (e.g.
    "mirror refresh attempted but re-diff still shows drift: <what>"), never
    rendered as success and never carrying the clean literal.
  This addendum verdict is a separate line (or lines) the final message
  owns — it is not satisfied by the SoT diff step 6 already shows on a
  dry-run.
- **The invariant.** **An unreported refresh counts as not done.** Silence is
  never read as "the mirror must already be fine" — silence always means the
  step did not run. This is what makes the post-close obligation
  self-enforcing instead of dependent on Andrew hand-auditing every session
  for drift (Andrew's 2026-08-08 election).

