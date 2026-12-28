# Session Handoff

The closing bracket on [`orchestrate`](../orchestrate/SKILL.md). `orchestrate`
opens a delegation session — survey ground truth, spawn builders/reviewers, land
draft PRs, keep every judgment call. This skill **closes** one: it stamps what
just happened, reads the road ahead, and writes the paste-ready prompt that
boots the *next* session at the right model. Before it, every run ended with the
same request made by hand: a stamp, a queue analysis, a kickoff prompt and a
model choice. This is that ritual, made
repeatable.

It is the **back** bookend of the CHART → ROLL delegation loop
(`<standards>/delegation-loop.md` — `<standards>`, `<roadmaps>`, `<decisions>`
and `<topics>` throughout this file are `harness_root`'s subkey directories,
defined in § Sources); [`chart-wave`](../chart-wave/SKILL.md) is the **front**
one. This skill *rolls the queue that exists* — it does not
generate new scope. So when a wave drains, its look-ahead must hand off to a
CHART session (branch 2 of the model heuristic), never default to "wait on
Andrew." The two skills together make the queue self-feeding: every session ends
by emitting the next session's kickoff — and the grammar is three-way, **CHART,
ROLL, or SWEEP** (delegation-loop v2). SWEEP is the third session type: a
periodic parking-lot reconciliation this skill evaluates the trigger for at
every close (step 4) and emits when it is due — it ships nothing.

It treats the delegation doc as **Andrew's source of truth, reconciled against
live reality**: memory and the doc say what *was* true; `gh`/CI/logs say what
*is* true. On any conflict, live state wins and the stamp records the drift.

**v3 adds the intent half on top of this** (`standards/delegation-loop.md` §
v3 — read it in full, it is normative for the mechanics below, not just the
excerpts here). v2 fixed the loop's *throughput* failure modes; v3 fixes the
*intent* failure mode diagnosed from the drowned-question autopsy: a good
clarifying question drowned mid-stream and went unseen. This skill's v3 job is to render the **Andrew-facing HANDOFF layer**
(step 3b) every time it closes a session — a NEEDS-YOU banner at open AND
close, a plain-English projection of what shipped and why, a
decisions-made-on-your-behalf digest, and a regenerated wave-card artifact —
so an Andrew-decision can never again pass silently. This layer sits **above**
the existing ledger mechanics (steps 3-4 below are unchanged); it is a new
render, not a replacement for anything.

## What this skill is (and is NOT)

- It is a **docs/reporting skill.** It reads live `gh` state and writes its
  durable product ONLY to the roadmap/markdown SoT, its own report under
  `report_dir`, the regenerated wave-card artifact (step 3b(c)), and the
  standing NEEDS-YOU scratchpad.
  Under the headless launcher envelope, the local wake-up report and ledger
  instead land in the supplied scratch directory, with the configured
  `report_dir` recorded as a no-op in the stamp.
  No `report_dir` in the `harness_paths.py` print means stop and show its stderr reason, never the default folder.
  Its write-back to the SoT is **four scoped edits**
  (widened from three at AZ12, `delegation-loop.md` § *Live-chartered rows get
  a contract block at close*): the appended
  **session-ledger stamp** — which, per step 3's cross-stamp rule, carries
  with it **this close's own Active-waves registry row when the resolved SoT
  is the registry's home** (step 1 § the registry; a wave-level cross-stamp
  inside edit (1), not a separate edit — and on a side/project SoT it is not
  an edit at all, but a reported delta, because this skill writes one file and
  never reaches into a second) — any prior **`pending` merge rows matured in place**
  (the skill's own tokens only, ticket T2), the rewritten **§6
  kickoff-prompts** section, and (4, AZ12) a backfilled **`contract: v3`
  block for each live-chartered row step 2c identifies** — a row this wave
  worked that never passed through `chart-wave` and so carries no block
  anywhere. Nothing else in the file is rewritten. The v3
  Andrew-facing layer (NEEDS-YOU banner, HANDOFF projection, wave-card
  artifact — step 3b) is part of this skill's **report** output, same write
  surface as the dry-run report; it is never a fifth kind of SoT edit — and
  the wave-card is an explicitly permitted third write surface, not an
  exception to "writes ONLY to" above (don't read that line as licensing a
  skip of the artifact). **BG3 adds a fourth named write surface, and only a
  fourth: the standing NEEDS-YOU scratchpad `<roadmaps>/needs-you.md`
  (config `needs_you_path`)** — the durable backlog the banner steps 3b(a)/5b
  now render FROM, appending asks this close surfaced and marking resolved
  what it observed answered. It is a **different file**, reconciled under the
  same report-first/`--write` gating, and it is emphatically **not a fifth
  SoT edit**: the wave-SoT write-back stays exactly the four scoped edits
  above, unchanged and uncounted by this. The two numbers count different
  things and neither moved — *four* is how many edits this skill makes to the
  **wave-SoT**; *fourth* is the scratchpad's place among the **durable
  human-facing files** this skill may write (SoT · report · wave-card ·
  scratchpad). **This is still never a ROLL write:** the fourth edit
  is performed only by this skill, at close, never by `orchestrate` mid-ROLL —
  the ROLL writes ledger decision proposals/notes, never markdown decision
  values or queue tables; its narrow `ORIGIN` exception stays as stated in
  `orchestrate` § *Safety rails*.
- It **NEVER** edits a wrapper, plist, launchd job, scheduler, secret, or
  `inventory/automations.md`; it never runs a deploy, `git push`, `gh pr merge`,
  or any machine-mutating command. Surfacing "O13: op-call timeouts is still
  blocked on a supervised sitting" is its job; *doing* O13 is not. If the
  handoff surfaces live-automation work, it goes in the ledger as HELD/BLOCKED —
  the skill does not touch it.
- It does **not** garden memory. It *reads* the memory index for prior state;
  rewriting memory files is the `memory-gardener`'s job. Point the user there if
  the index needs reconciliation.
- It closes **delegation** sessions, not bespoke ones. A bespoke session
  (topic-file SoT per `<topics>/README.md`, the 2026-08-31 convention)
  that emitted no work and touched no live system closes **LITE**: the `/topic`
  close ledger IS its entire ritual — no mirror, no banner, no registry row —
  and this skill should not be invoked at all. If it is invoked anyway in that
  state, downshift instead of running the full flow: verify the topic file's
  promote-or-park ledger is stamped, report that, and write nothing. A bespoke
  session that DID touch prod or emit work runs the full ritual here as normal
  (its promoted items are ordinary roadmap lines by the time this skill reads
  them — nothing bespoke-shaped survives into the wave SoT).
- **Report-first.** The default run produces the report + the proposed SoT diff
  and stops. `--write` (alias `--apply`) performs the write-back, and only after
  the diff has been shown. **One stated exemption, bounded:** step 7's
  post-close addendum resolves a now-false kickoff conditional in §6 in the
  same breath as the action — it fires only on a close that already ran
  `--write`, may only resolve conditionals to what is now true, and reports the
  before/after alongside its verdict (step 7 § write gating). **Printout, not
  a close:** if no root is named, refuse (the path CLI's one-line fix) and
  write nothing; if the SoT file is absent, write the report to `report_dir`
  and stop — `--write` does not stamp, mirror, or register a continuation.
