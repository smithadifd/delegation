## Calibration binding (mode · tiers · ranked outcomes · the `TAG:` axis)

`calibration_sot` (inside `<roadmaps>`) is the **portfolio altitude above this loop** — the layer that answers *what matters now*, which neither the roadmaps (what exists) nor the wave-SoT (what's queued) can. Its § 2 is the normative CALIBRATE spec; the dated calibration stamp beneath it is the live declaration. Read the file; never restate its numbers from memory — the same rule the model-routing standard already gets.

This section exists because of a **mechanism**, not a mood (calibration.md § 1): CHART's survey can only harvest what is already written down, and records/retrofits/hygiene are always ticket-shaped while growth work usually isn't until Andrew talks. When the AI-able vein thins, the queue refills from the always-harvestable. Nobody chooses BAU — the structure does. Binding the ratified calibration at CHART open is the counterweight; the `TAG:` axis is what makes the drift *visible* instead of arguable.

### What binds — and only while it binds

Four things, held for the whole run once read:

- **Mode + band** — `GROWTH` / `BALANCED` / `MAINTAIN` plus the period's capacity note. The band is the growth-share gauge (below).
- **The ratified tier table** — each project's tier **together with the correction text recorded against it**. The tier *names* (`INVEST` / `MAINTAIN` / `PARK` / `DONE`) are labels on Andrew's own words, not a rule set: read what the calibration actually says about that project and chart to that, quoting his correction in a row's why when it is the reason the row is scoped as it is. **Do not derive a behavior from a tier name.** "MAINTAIN means no growth rows here" and "PARK means nothing chartered here" are inventions unless that calibration's own text for that project says so — and inventing them suppresses work Andrew never asked to suppress. Where the recorded text is silent on appetite, the tier is a **relative-priority signal that breaks ties** (below), never a veto; a genuinely unclear case is charted and flagged for Andrew, not dropped.
- **The period's ranked outcomes** — and **outcomes outrank tiers**: chart toward the ranked outcomes first; INVEST tiers break ties, they never override the ranking. An explicit *not-this-period* list, where the calibration names one, is a charting exclusion.
- **The audience grid** — the standing product-context lookup that replaces mid-wave interrupt-or-guess. Audience sets the **product** bar (scope, polish, docs); the **engineering** bar (tests, CI, security) stays house-standard regardless of tier or audience.

**And one thing that must parse before any of those four bind: the ratification date.** It is *not* a fifth steering input — nothing is ever charted *toward* a date, and no tier, ranking or appetite is read off it — but it is a hard precondition, because three separate things consume it: the mandatory calibration print stamps `RATIFIED <date>`, § 2's backstop horizon is computed **from** it when no STALE stamp exists, and `session-handoff`'s checkpoint look-ahead scopes the period against the same stamp. A calibration whose ratification date is absent or unparseable is **Unusable**; the four bindings do not bind around it (below). This is the must-parse set — four bindings plus the date — and it is deliberately larger than the set of things that steer.

**Binding is a reading discipline, not a write.** chart-wave still writes only the wave-SoT (+ its report). It never edits the calibration SoT, never stamps it, never marks it stale in place, never "refreshes" a date. Staleness is recomputed at read time on every run.

**Authority, unchanged:** Claude proposes, Andrew ratifies. An unratified proposal confers **no** charting authority — the calibration binds only once Andrew has ratified it, and only until it expires.

### The four states — resolve this FIRST, print the verdict always

| State | How you detect it | What binds |
|---|---|---|
| **RATIFIED + fresh + complete** | the file's status reads RATIFIED **and** its ratification date parses **and is not later than today** **and** today is before its STALE date **and** every field you would bind parses (below) | everything above binds |
| **RATIFIED + STALE** | today is on or after the STALE date **and** the ratification date parses | **nothing binds** — surface the staleness, fall back |
| **Unratified** (PROPOSED / draft / unanswered packet) | the status is not RATIFIED | **nothing binds** — CHART behaves exactly as it did pre-calibration |
| **Unusable** — missing / unreadable / **incomplete, malformed, or rev-superseded** | no file at `calibration_sot`; **or** the status won't parse; **or** the ratification date is absent, unparseable, self-conflicting, or later than today or than the STALE date; **or** a STALE stamp is present but malformed or self-conflicting; **or** any field you would bind is absent or present-but-unparseable; **or** a declaration that would steer this wave is bound to a superseded packet rev | **nothing binds** — fall back, and name *which* condition and *which field* |

**Resolve `Unusable` FIRST — a parse failure outranks the staleness comparison.** The rows are not evaluated top-to-bottom: a calibration can satisfy `RATIFIED + STALE`'s clock test *and* an `Unusable` condition at the same time (a past-due STALE stamp sitting above a ratification date you cannot read), and both verdicts say "nothing binds", so nothing about the *binding* turns on the order. That particular pair is now excluded twice over — the `RATIFIED + STALE` row carries its own `and the ratification date parses` conjunct, so it can no longer match at all — and **both guards stay**: this rule is the general backstop for any future overlap, the conjunct is the local one, and deleting either on the belief that the other covers it is precisely how the overlap comes back. What turns on it is the **print** — reporting `STALE` there would stamp `ratified <date>` with the very value that failed to parse, and it would hide the defect behind an expiry that looks routine. Check parseability first, then the clock, so the verdict always names the field.

Detection rules that keep this honest:

- **Validate every field you bind — and the ratification date — not just the metadata around it.** Good status + good STALE date + a mangled mode is **not** a binding calibration; neither is a clean mode + tiers + outcomes + grid sitting under a ratification date you could not read. Before treating the calibration as binding, confirm **all five** of these resolve to something you can actually act on: the **mode** to one of `GROWTH`/`BALANCED`/`MAINTAIN` (with its band), the **tier table** to a per-project tier plus whatever correction text is recorded against it, the **ranked outcomes** to an ordered list, the **audience grid** to per-project rows, and the **ratification date** to **exactly one** unambiguous calendar date (`YYYY-MM-DD`) that is **not later than today** and **not later than the STALE date**. Read "resolve to exactly one" as *agreement*, not as a count of mentions: a calibration normally states its ratification date in several places — the status line, the section headings, the per-block stamps — and that is healthy, not a defect. What must hold is that every statement of it agrees; statements that disagree are the failure. **A future ratification date is the case to watch, because it is not a parse failure** — it reads perfectly, it clears the STALE clock, and it sails through every other conjunct here. It is still not a fact about a ratification that has happened, and it silently disables the period arithmetic downstream: `session-handoff` computes `today − <ratified date>` against its 4-week checkpoint trigger, which goes **negative and never fires**, so the checkpoint is never minted while this skill prints `BINDING` — the exact fail-open this must-parse set exists to close, reached through an input that parses. Fail closed on it like any other malformed field. Any one of the five absent, present-but-malformed, or out of those bounds ⇒ the whole calibration is **Unusable**, named by field in the print. Never bind four and quietly improvise the fifth — a partially-bound calibration is indistinguishable in the output from a fully-ratified one, which is the worst of the four states.
- **The STALE date is written in the file — read it, don't compute it.** Take the explicit `STALE <YYYY-MM-DD>` stamp (the declared-mode/period-contract heading carries it; the status line repeats it).
- **Derive `ratification date + 8 weeks` (§ 2's backstop horizon) ONLY when no STALE stamp is present at all AND the ratification date itself parsed** — genuine absence of the stamp, nothing to read, and a sound date to compute from. A STALE stamp that *is* present but malformed, unparseable, or conflicting (two different dates, a date that contradicts the status line) is an **Unusable** calibration, exactly like a broken status: **you do not fall back to the derived date to rescue it.** And when the *ratification* date is the broken one, the derive has no sound input at all: a missing, unparseable or self-conflicting ratification date is **Unusable** outright — never a licence to guess a ratification day, take the earlier/later of two conflicting ones, or substitute a date from a ledger, a session stamp or the file's own git history, and derive a horizon from that. Deriving around either broken date restores binding through the same door the parse failure just closed — that path is the fail-open, and it is closed on **both** dates. When you do derive from genuine absence, say so in the print.
- **Compare against today's real date**, not the date of the last session, the last ledger stamp, or the calibration's own ratification day.
- **Never read "I can't parse this" as fresh.** Unparseable — of a date, a status, or a binding field — is a fallback state, not a pass. Fail loudly, degrade gracefully: the wave still gets charted, it just gets charted without the binding, and the reader is told exactly what didn't parse.
- **Rev-binding carries through — and escalates to Unusable, it never binds partially.** If the calibration records answers bound to a packet revision and the file has since moved to a newer revision on a question that would steer this wave, that declaration is unratified (an old "lgtm" is never silently applied to newer content) — and because a declaration you cannot bind is indistinguishable in the output from one you can, **the whole calibration goes Unusable rather than binding around the hole.** There is deliberately no "binding except X" state: the four states are exhaustive, and partial binding is the one this section refuses to represent. Name the superseded declaration and its two revs in the print. CHART is also the wrong venue to repair it — re-asking only the questions that changed is the transcription sitting's job (§ 2), not a charting decision — so surface it and fall back, exactly as with STALE. A rev *match*, or a rev delta that touches nothing this wave would steer on, is not an escalation: read it and move on.

### The calibration print (mandatory in every state, including the clean one)

One line at CHART open, repeated into the Queue's gate-split block. Shapes:

```
Calibration: RATIFIED <date> · mode <MODE> (band <band>) · STALE <date> (<n>d out) · BINDING
Calibration: STALE — ratified <date>, expired <date> (<n>d ago). Mode, tiers and the ranked outcomes DO NOT bind
  this wave; charting falls back to pre-calibration heuristics (growth.md § 1 + the roadmaps). A refresh is a full
  calibration per § 2's backstop — carried into the needs-design bucket as a dated entry.
Calibration: UNRATIFIED (<status as read>) — no charting authority; charting falls back to pre-calibration heuristics.
Calibration: UNUSABLE — <not found at <path> | status unparseable | STALE stamp present but malformed/conflicting
  (<what you saw>) | ratification date absent | ratification date present but unparseable/conflicting (<what you
  saw>) | ratification date <date> is later than today <date> (or than STALE <date>) — a ratification cannot be
  in the future, and the checkpoint interval would never fire | <field> present but unparseable (<what you saw>)
  | no STALE stamp and no ratification date
  | <declaration> bound to superseded packet rev <old>, file now at rev <new> — re-ask belongs to a transcription
  sitting (§ 2), not to CHART>. Nothing binds; charting falls back to pre-calibration heuristics.
```

The `UNUSABLE` line **names the offending field**, never just the verdict — `mode present but unparseable ("Growth-ish?")` is actionable in ten seconds; "calibration unreadable" sends the next reader back through a 300-line file. Same discipline the `Probe:` clause already enforces: the query *and* its result, never a bare verdict.

**The clean case prints too.** A run that emits no calibration line is byte-indistinguishable from a run where the read never happened — the same defect the `DECISIONS: none yet` placeholder rule exists to prevent. Silence must never be able to mean "fine."

### Fallback = the pre-calibration behavior, plus a flag

"Fall back to heuristics" means the charting judgment this skill used **before this section existed**, unchanged: `GOAL` still comes from `growth.md` § 1's (a)/(b)/(c) rule, INTENT still runs on the observable-trigger list, ordering is your own survey-grounded judgment, the gate-split still prints, the survey still fans out the same way. Nothing is *substituted* for the missing direction — no remembered mode, no inferred ranking, no last-wave's tiers.

Two row-contract properties are retained even under fallback, because neither is calibration-*derived*:

- **Rows still carry a `TAG:`** — the vocabulary keeps the wave legible and challengeable regardless of whether a mode is in force.
- **The growth-share still prints** — but against no band: `band: n/a (calibration <state>)`. The ratio is a fact about the wave either way; only its *interpretation* needed a ratified mode.

What must never happen is the quiet third option: continuing to steer on a mode, a tier table or a ranking nobody re-ratified. That is the zombie-priority failure the expiry exists to prevent.

### Row tags — `GROWTH` | `BAU` | `RECORDS`

Exactly one per AI-able-NOW row, **mutually exclusive**, at the end of the `Constraints / gate` cell (§ Ceremony & merge-class). Never two, never a slashed `GROWTH/BAU`. A row that genuinely spans is either split, or charted at its **dominant purpose** with the span named in its why.

- **`GROWTH`** — moves a ranked outcome or an `INVEST` tier forward: new capability, new leverage, more machine-output per unit of Andrew-attention. The why names *which* outcome or tier.
- **`BAU`** — keeps what exists working or honest: bugfixes, hygiene, retrofits, carried elections, upkeep of a project the calibration is not investing in this period.
- **`RECORDS`** — writes something already decided or already learned into its SoT: transcriptions, ADR/standard records, doc-drift closures. No new capability, no repair — the write-down itself.

The one-line why is **evidence, not the label restated**. A `TAG: GROWTH` whose why names no ranked outcome, no INVEST tier and no `growth.md` (a)/(b)/(c) leg is a mislabel, and so is a `TAG: BAU` on a row that introduces a new surface. It is prose, with one hard constraint: **it may not contain a literal merge-class token** (§ Ceremony & merge-class — consumers take the maximum class found anywhere in the cell, so a class named in a reason is read as a class declared). Three cell tails, as they read in a live Queue:

```
TAG: GROWTH — ranked outcome #2 (harness/loop): the discipline becomes mechanical instead of prose-dependent
TAG: BAU — MAINTAIN tier, stabilization only on this project
TAG: RECORDS — transcribes a finding already made into the standard that still contradicts it
```

**Challengeable at ROLL lint — the same authority separation as everything else here.** chart-wave *assigns* the tag; ROLL's fresh-context pre-spawn lint re-derives it, and disagreement is a finding: the row is re-tagged and the growth-share recomputed. A ROLL may downgrade `GROWTH` → `BAU`/`RECORDS` on a fresh read. **The tag never stands merely because CHART wrote it** — CHART proposes, it never certifies, on this axis as on the others.

**Anti-gaming.** The tags are mutually exclusive and justified precisely so the share cannot be inflated by relabeling, or by splitting one item into three. That is also why the print carries the growth-row **list**, not just the ratio: a legible list resists gaming better than a formula does.

### Growth-share in the gate-split

Printed inside the mandatory gate-split (Flow step 4), after the ceremony and INTENT breakdowns:

```
by TAG: <g> GROWTH · <b> BAU · <r> RECORDS
Growth-share: <g>/<n> (<pct>%) against the <MODE> band (<band>) — <MEETS|BELOW> the band this wave.
Growth rows: <row-ids>.

# and when the mode does not gauge, or the calibration does not bind — same three lines, no verdict:
Growth-share: <g>/<n> (<pct>%) — band: n/a (MAINTAIN — gauge off).
Growth-share: <g>/<n> (<pct>%) — band: n/a (calibration STALE|UNRATIFIED|UNUSABLE).
```

- **Bands are a lookup; the calibration file is normative** — `GROWTH` ≥ 1/2 · `BALANCED` ≥ 1/3 · `MAINTAIN` **gauge OFF**. Under a declared **mode** of `MAINTAIN`, print the counts and the row list, print `band: n/a (MAINTAIN — gauge off)`, and never read a low share as drift: a MAINTAIN *period* shipping zero growth rows is healthy, not drifting. This is the spec's one genuine zero-growth statement and it is about the **period's mode** — it says nothing about any individual project's tier, which may share the word (§ Calibration binding, tier bullet). Every gauge here measures actual against the **declared** mode, never against growth per se.
- **The denominator is the wave's AI-able-NOW row count** — the same `n` as the gate-split's AI-able count. Gated / supervised / needs-design entries are not rows and are not counted. State the denominator so the number is reproducible.
- **The band reads across the last 3 waves** (calibration.md § 2), so this print is *this wave's* honest number against it. The multi-wave trend and the checkpoint trigger belong to `session-handoff`'s look-ahead, not here — say that in one line rather than implying a single wave can clear or breach the gauge on its own.
- **Below band is a fact to print, not a gate.** chart-wave never withholds a Queue, never pads a wave with thin growth rows to hit a number, and never re-tags to close a gap. When the wave is honestly below band, print it and add the one-line reason (e.g. "this wave's BAU is dominated by election-routed carries the calibration itself ratified as standing obligations"). The gauge is a tripwire for a conversation, not a KPI — Goodharting it is the failure mode on both sides.
