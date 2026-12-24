### 4. Look-ahead analysis
From the reconciled state, work out:
Read only the analysis inputs this step names, through the shared grammar:

```
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --queue <current>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --queue <previous-1>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --queue <previous-2>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --sessions
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --heading '## 3'
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --heading '## 4'
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --heading '## 5. Calendar gates & validations'
```

The three Queue pages feed the growth-share window and top-of-queue; session
pages feed calibration tokens; §3/§4 feed decision debt and SWEEP; §5 feeds
due validations. Resolve actual previous queue letters from the current Queue
heading, never by widening the read.
- **Gates cleared** this session and **what each unblocks** (e.g. "O2 deployed →
  O3 ungated"). Cross-reference `## 5. Calendar gates & validations`.
- The **new top-of-queue** — the earliest item now actionable.
- **The CHART-vs-ROLL decision** — is there still ungated AI-able work in the
  current wave? If yes → next session ROLLs it. If the wave's ungated items are
  drained → do NOT jump to "wait on Andrew": next session **CHARTS** (front
  bookend `chart-wave` refills the queue from the roadmaps). This is decision-
  list branch 2 below; getting it wrong is exactly the scoping-gap failure the
  loop was built to prevent (`<standards>/delegation-loop.md`).
- **The next-wave offer — one line, printed once.** A close that leaves the
  queue in its tail does not end silent, because silence reads as "waiting on
  Andrew" (owner election 2026-10-24: the close prints a next-wave offer
  whenever the ready queue is under the measured thresholds). From the
  reconciled state take the ready-row count (`ready_rows`: preconditions met,
  first builder not started) and the builds-outstanding count
  (`builds_outstanding`: rows whose builder has started and that are not yet
  merged, parked, closed or done: a fix round and a row in review count): the
  same two numbers this close already prints in the road-ahead, never a second
  count from the SoT. Add the latent AI-able-now count only if this step
  already has one, save the meter board's printed output to a file, and run
  `python3 ~/claude-toolkit/skills/session-handoff/next_wave_offer.py --ready <N> --outstanding <N> [--latent <N>] [--meter-file <file>]`.
  The script owns the four
  thresholds: no ready row, at most one build outstanding, at least 6 latent
  items when counted, no binding pool TIGHT or EXHAUSTED. When it prints a
  line, paste that line verbatim, once, in the road-ahead output beside the
  CHART-vs-ROLL decision; when it prints nothing, print nothing. The line is
  informational: it asks no question, launches no seat, and an error exit
  leaves the line out without blocking the close.
- **A MOOT row outcome maps to DONE** in the session-ledger stamp (step 3):
  the outcome table's five outcomes (**DONE · DEFERRED · BLOCKED · ROUTED ·
  HELD** — step 3; `references/ledger-formats.md`) name no separate MOOT
  state, so a row whose work turned out unnecessary before it built anything
  (docs-only, ships zero behaviour, authorizes nothing) is never left
  unstamped or invented a sixth outcome — it stamps **DONE**. A MOOT row
  never had a builder, so its ledger receipt takes the **PR-less DONE-row
  empty form** through bare `row-item.sh decisions <ID> --value <V>`:
  `none — no material decision this execution (orchestrator-attested at
  the #<N> stamp, transcribed YYYY-MM-DD)`. Step 2b verifies the stamp;
  markdown keeps its structural placeholder, never this value.
- **Declared-vs-actual — the growth-share gauge, computed at EVERY close.**
  `<roadmaps>/calibration.md` (config `calibration_sot`) is
  **normative** here — read its §2 (CALIBRATE spec: mode, bands, cadence,
  STALE semantics) and its current `### Declared mode + period contract`
  live, never from memory or from this file's examples. Read-only, always:
  computing this adds no write surface, and the four scoped SoT edits
  (step 6) are unchanged.
  - **The declared side.** Take the mode (**GROWTH / BALANCED / MAINTAIN**),
    its band (§2: GROWTH ≥ 1/2 · BALANCED ≥ 1/3 · **MAINTAIN: gauge off** —
    only the BAU floor is protected), the ratification date, and the STALE
    date. If the calibration is not **RATIFIED**, it confers nothing (§2
    Authority) — print `no ratified calibration — gauge off` and skip to the
    next bullet. Same honest-off render when `calibration_sot` is unset or the
    file is unreadable (`no calibration SoT configured — gauge off`): the gauge
    goes quiet, it never guesses a mode, and it never blocks the close. If
    today ≥ the STALE date, the gauge still prints but is **advisory**: say so,
    because stale tiers have stopped binding.
  - **This skill parses the calibration SoT itself, and these are the fields
    it depends on** — named here so the dependency is auditable rather than
    implicit: the **RATIFIED status**, the **ratification date** (which also
    scopes every checkpoint period — step 3), the **declared mode**, the
    **band** for that mode, the **STALE date**, any **declared
    next-checkpoint date and id**, and **dated `CAL-CHK-n` answer stamps**.
    It reads them directly and does not depend on any other skill having
    parsed them first; if a field is missing or unparseable, that field's
    branch renders honestly off rather than guessing. Note for whoever
    maintains the other bookend: `chart-wave` reads the same document, so the
    two should agree on these field shapes — a divergence would show up as
    the two bookends reporting different modes for the same calibration.
  - **The actual side.** Count row tags across the **last 3 waves** — every
    `## Queue <letter>` table's `Constraints / gate` cell ends with `TAG:
    GROWTH | BAU | RECORDS` (mutually exclusive, one-line justification). The
    ratio is `GROWTH ÷ (GROWTH + BAU + RECORDS)` over those waves pooled.
  - **Untagged waves are reported, never inferred.** Waves charted before the
    tag discipline carry no `TAG:` cell. Such rows are **excluded from the
    denominator** and printed as an explicit `untagged: N rows across <waves>`
    exclusion — never back-classified by reading the row's title. Inferring a
    GROWTH tag to fill the denominator is exactly the tag inflation §2's
    anti-gaming clause names, done by the gauge itself. When fewer than 3
    tagged waves exist, print `INSUFFICIENT DATA (<k> of 3 waves tagged)` and
    state plainly that the band's trigger **cannot fire** yet — a one-wave
    reading is a data point, not a trend.
  - **Print the list, not just the number** (§2, the F6 hardening — *"a legible
    list resists gaming better than a formula"*). The line is: the ratio with
    its arithmetic, the band it is measured against, PASS/BELOW, and then the
    **actual growth-tagged rows enumerated** — row id paired with its
    plain-English meaning, same codename rule as step 3b(b). Never the ratio
    alone; a bare percentage is the thing this gauge was built not to be.
  - **The gauge measures against the DECLARED mode, never against growth per
    se** (§2). A MAINTAIN period shipping
    zero growth rows is **healthy** and the gauge prints `off (mode MAINTAIN)`
    — not a deviation, not a nudge, not a softly-worded suggestion that he
    should be shipping growth.
- **Calibration-due — the three trigger branches, evaluated at EVERY close,
  printed with their numbers** (same "never let a number hide" discipline as
  the SWEEP breakdown below). `calibration.md` §2 Triggers is normative:
  1. **Band branch** — growth-share below the declared mode's band across the
     last 3 waves → **checkpoint**. Print the ratio, the bar, and
     FIRED / not-fired / INSUFFICIENT DATA.
  2. **Cadence branch** — **≥ 4 weeks** since the last ratified calibration →
     **checkpoint**. Print `today − <ratified date> = <n>d vs 28d`. When the
     calibration names an explicit next-checkpoint date (Calibration 0 named
     one), **that date governs** and the 28-day arithmetic prints beside it as
     corroboration — a declared date is the ratified instruction, the interval
     is the default that stands in when no date was declared.
  3. **Backstop branch** — today ≥ the declared **STALE** date (§2's 8-week
     horizon) → **full calibration**, and an outstanding checkpoint escalates
     into it. Print `today vs <STALE date> = <n>d`.
  Either of us calling it is §2's third trigger and is a human act, not
  something this skill detects — if the session was told to, treat it as fired
  and say who called it.
- **The one-outstanding rule — resolved from the SoT's own prior stamps, never
  from new state.** §2: *"checkpoints carry stable IDs (`CAL-CHK-n`); at most
  ONE is outstanding … one reminder maximum; the 8-week backstop escalates the
  open checkpoint into a full-calibration request."* Mechanically, at every
  close:
  - **Scan** the `**Calibration:**` lines in the output of
    `sot_rows.py section <resolved-sot> --sessions` for `CAL-CHK-<n>` mentions,
    and scan the calibration SoT for dated `CAL-CHK-<n>` answer/transcription
    stamps (`calibration.md` is the SoT for dated calibration stamps — §2
    Promotion).
  - **Everything below reads IN-PERIOD stamps only.** A stamp counts toward
    this close's derivation only when the `(ratified <date>, …)` it records
    equals the current calibration's ratification date. This one scoping rule
    governs the whole derivation — outstanding-ness, terminal states, the
    reminder budget, and every validation check below. The single deliberate
    exception is the **consumed-id set** used by allocation, which is read
    across all periods so a number is never reused.
  - **Three terminal states, and `ESCALATED` is one of them.** A checkpoint is
    **ANSWERED** when the calibration SoT carries its dated transcription;
    **ESCALATED** when a prior in-period stamp carries `CAL-CHK-<n> ESCALATED
    <date>`; and the period itself is **REQUESTED** when a prior in-period
    stamp carries `FULL-CALIBRATION REQUESTED <date>`. **Outstanding** =
    minted **in-period** and in none of the three states **for that same
    period** — both halves carry the in-period qualifier, and leaving it off
    the minted half is exactly how the bug comes back (a mint read across all
    periods plus a terminal state read out of scope equals "outstanding"
    again, and the backstop re-fires). All three are terminal — never
    re-opened by a later trigger, never re-escalated, never re-entered into
    the banner. Getting this wrong is not cosmetic: an `ESCALATED` checkpoint
    that still reads as outstanding re-fires the backstop branch at **every**
    post-STALE close and rebuilds the indefinitely-repeating banner entry the
    one-outstanding rule exists to kill — the anti-spam design defeating
    itself in week 9.
  - **Once a period is terminal, every later close stamps
    `AWAITING-RATIFICATION`** (step 3), copying the original request date
    forward unchanged, rendering the card's one-line reference, and putting
    nothing in the banner. This is the token that makes the terminal state
    *expressible*: without it the post-escalation close has no legal stamp and
    falls into the validation layer, which would re-surface the ask on the
    banner as a records defect — the original defect wearing a different hat.
  - **Terminal-until-ratification, not terminal-forever.** `ESCALATED` and
    `FULL-CALIBRATION REQUESTED` are scoped to the calibration period they were
    stamped under (step 3: the token counts only when its recorded ratification
    date equals the current one). A newly ratified calibration changes that
    date, drops the prior period's tokens out of scope, and the cycle restarts
    at `NONE`. **ANSWERED and the id space do not restart** — a consumed id
    stays consumed across every future calibration.
  - **Allocation — a declared id is a ONE-SHOT reservation, and a collision
    fails closed.** If the calibration SoT names the next checkpoint's id
    (Calibration 0 declares its first as `CAL-CHK-1`, due ≤ 2026-09-08), mint
    **that** id — the number was ratified along with the cadence, and inventing
    a different one would fork the id space between the two documents that
    have to agree about it. But the declaration **does not disappear when the
    id is consumed**: `calibration.md` still reads `CAL-CHK-1` after
    `CAL-CHK-1` has been answered, so honouring it unconditionally reuses the
    id on the very next checkpoint cycle — not a remote edge case, the
    immediate next one. So the reservation holds only while the id is
    unconsumed:
    - `declared > max(consumed)` → **honour it**; mint the declared id.
    - `declared ≤ max(consumed)` (the id is already spent, or the declaration
      has fallen behind) → **fail closed**: do NOT mint the declared id, mint
      `max(consumed) + 1` instead, and **stamp a records defect for SWEEP**
      naming both numbers — the calibration SoT's declaration needs a human
      update, and silently colliding or silently skipping would hide that.
    Consumed = the id appears in any ledger stamp as `MINTED`/`REMINDED`/
    `OPEN`/`ANSWERED`/`ESCALATED`/`AWAITING-RATIFICATION`, or carries a dated
    answer stamp in the calibration SoT — **across all periods** (the one
    deliberate exception to in-period scoping), not just the current one. With
    nothing consumed yet `max(consumed) = 0`, so a declared `CAL-CHK-1` is
    honoured on the first cycle exactly as ratified. Ids are consumed forever:
    never reused, never renumbered, never re-derived from a date.
  - **Reminder budget:** count this id's `MINTED` and `REMINDED` tokens across
    prior ledger stamps. Exactly one `MINTED` and no `REMINDED` → this close
    may spend the one permitted `REMINDED`. A `REMINDED` already present → the
    budget is spent; `OPEN` reference line only, until the id reaches a
    terminal state.
  - **Fail-closed on a defective history — two tiers, and the tier decides
    whether the machinery keeps running.** The checkpoint state is re-derived
    from prose this skill wrote, and prose can be hand-edited, duplicated by a
    re-run, or lost. Cardinality and transitions are therefore **validated,
    not assumed**, and every failure resolves toward silence rather than
    toward a guess. Every defect in either tier is **stamped as a records
    finding for the next SWEEP**, and in both tiers the close itself still
    completes and the gauge still prints — this is a reporting skill, and a
    records defect must never block a handoff, exactly as a mirror failure
    never blocks the SoT write. What differs is whether a stated rule can
    determine the answer:
    - **Tier 1 — RECOVERABLE: a rule decides it, so the machinery keeps
      running** (and the stamp carries the *resolved* state's token, never
      `UNVERIFIABLE`).
      - **A duplicated birth or reminder record** — two `MINTED` tokens for
        one id, or two `REMINDED`. Resolve conservatively: the **earliest**
        `MINTED` date is the mint date, and a duplicated `REMINDED` counts as
        **spent**. The safe direction is always the quieter one.
        (`OPEN`, `AWAITING-RATIFICATION`, `NONE` and `UNVERIFIABLE` are
        repeatable by design and are **never** duplicate findings.)
      - **Two ids outstanding.** The rule permits one, and the rule for
        picking is stated: the **oldest** outstanding id governs — it is the
        one that actually owes an answer. No new id is minted and no reminder
        budget is granted to either; the elder renders its reference line, and
        the younger is surfaced as the finding — never silently dropped, never
        silently merged into the elder.
    - **Tier 2 — UNRECOVERABLE: no rule can decide it, so mint/remind/escalate
      are all suspended**, the token is `UNVERIFIABLE — <reason>`, and the
      **records defect itself** rides the NEEDS-YOU banner as a one-line ask
      in place of any checkpoint entry.
      - **A history gap** — an in-period ledger stamp carrying **no**
        `**Calibration:**` line that is *later* than an in-period stamp that
        has one. (Stamps predating this skill version legitimately have no
        line; an unbroken run of them reads as a clean slate, `NONE`, which is
        the true state and not a defect. Only a line that *stops* appearing is
        a gap.) **This gap rule reads bookend and merge stamps only — CHART ·
        ROLL · MERGE · CLOSE — never SWEEP ride-alongs or POST-CLOSE
        addenda** (§ 7): those non-bookend stamps are not required to carry a
        `**Calibration:**` line, so a run of them with none is never a gap,
        in-period or not, and is never counted toward "later than an in-period
        stamp that has one" above.
      - **A contradiction** — a `NONE` token dated at or after an in-period
        `MINTED` that had not yet reached a terminal state, a `REMINDED` with
        no preceding `MINTED`, an `ESCALATED`/`ANSWERED`/`AWAITING-RATIFICATION`
        for an id never minted, or any token naming an id above the highest
        ever minted.
    Both tier-2 causes are **period-scoped like everything else**, which
    bounds how long they can stick: a gap or contradiction inside the current
    period suppresses the machinery until the period ends, and the next
    ratification drops those stamps out of scope and clears the state to
    `NONE`. It is still sticky *within* a period — an append-only ledger has
    no erase — so the SWEEP finding is the real remedy and the ratification
    boundary is the backstop.
- **The decision-debt census — evaluate this at EVERY close.** Do not count by
  reading. Run `python3 ~/claude-toolkit/skills/session-handoff/needs_you_census.py
  <resolved-needs-you> [--now <close-time>Z]` (`--json` when a later step
  needs the machine form). Open = a `### NY-<n>` entry under `## Open asks`
  with no `resolved:` line; age is today minus `added:`; Held / Carried
  lines are not asks. This census's population is `needs-you.md`
  `## Open asks` only — not supervised-queue rows, Andrew-only rows,
  Needs-design-first entries, or open BLOCKING questions. An undated ask
  is malformed and reported, not counted as maximally old. Render
  `Decision debt: N open (oldest: <item> — added <YYYY-MM-DD>, <age>d).`
  from that print. `over_21d` items promote into the NEEDS-YOU banner and stay
  there until decided or struck. `--remind` sends one
  `launchd-kit/notify-owner.sh` ping listing `due_24h` asks and records it; at
  most one ping per 24h; do not schedule it. A malformed entry is reported by
  the script, never skipped in silence. The decision-debt census is based on
  `needs-you.md` and the durable close records.
- **What stays blocked and ON WHOM** — split cleanly: Andrew-only (§4),
  supervised-one-per-sitting (§3), or the ai-tasks pipeline. Never propose the
  next session *do* a §3/§4 item; those are surfaced, not scheduled. But an
  item "routed to a blocked pipeline" is NOT the same as Andrew-gated — if the
  work is a plain PR, it belongs in a CHART reclaim, not the blocked list.
- **Calendar validations coming due** (dated gates in §5) so the kickoff can
  name them. **The #193 finding: run `python3
  ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --heading
  '## 5. Calendar gates & validations'` DIRECTLY every close** — never
  substitute a prior close's own claim about what was due. A due maturation
  batch once went 2 days overdue past three same-day closes, each of which
  trusted the prior close's claim instead of re-reading §5 itself.

