### 3b. The v3 Andrew-facing layer: NEEDS-YOU banner (open) → HANDOFF projection → wave-card artifact

**Execution owner:** the CLOSE process renders this chapter directly from step 3's canonical stamp.

`standards/delegation-loop.md` § v3 (the "HANDOFF projection" and "NEEDS-YOU
banner" subsections) is **normative here — read it in full**, not just this
summary. This step renders a layer that prints **ABOVE the ledger mechanics**
in the emitted output: it consumes step 3's just-stamped ledger (and the
contract blocks below — including any step 2c drafted for a live-chartered
row, since 2c runs before this step), but in the rendered report it comes
**first** — steps 3-4 stay exactly as they are, underneath it. This is a
render step only: it adds no new SoT edit type (write-back stays the four
scoped edits in step 6).

**Read each worked item's intent contract first.** Per `delegation-loop.md` §
v3, a queue row may carry a keyed block beneath it.
Page those contracts and the gated populations through the shared grammar:

```
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --queue <current>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --roll <current>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --heading '## 3'
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --heading '## 4'
python3 ~/claude-toolkit/skills/_lib/sot_rows.py grep <resolved-sot> '^## .*Needs-design-first'
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --heading '<returned Needs-design-first heading>'
```

Use only the pages that exist. The Queue/ROLL pages preserve live-chartered
and worked-row coverage; the three heading pages preserve the banner and
decision-debt populations.

**The block's shape and the intent fields this step parses (`GOAL`,
`QUESTIONS`), plus the ledger decision-receipt read and the no-block rule,
are in
`~/claude-toolkit/skills/session-handoff/references/contract-v3-fields.md`
([in-repo](references/contract-v3-fields.md)) — open it by that absolute path (§
Sources) and read it before rendering the projection below.**

**a. NEEDS-YOU banner — OPEN.** Render this literally FIRST — before the
projection, before the ledger, before anything else in the output. Aggregate
into one banner:
- every `QUESTIONS: Qn (BLOCKING …)` from a worked-or-still-open contract that
  has no Andrew answer yet,
- every `## 3` (Supervised) and `## 4` (Andrew-only) item this handoff
  surfaces or still carries,
- any row this session stamped HELD,
- every line `python3 ~/claude-toolkit/skills/session-handoff/owed_design_passes.py --scratch <wave-scratch>`
  prints (a design pass an owner substitution left owing a Sol pass, or a record or
  store it cannot read); it prints nothing when none is owed, and the close turns
  each printed line into one four-field entry by the four-field rule below (the line
  is the ask),
- every **decision-debt item older than 21 days** (step 4's decision-debt
  census, below) — promoted into the banner regardless of whether the three
  bullets above would already have surfaced it this close, and it **stays**
  listed every close until decided or explicitly dropped (struck with a
  reason), never silently re-parked — **subject to the volume control below**,
- **a calibration checkpoint — but only on the three closes where it is
  loud** (step 4's calibration-due evaluation and step 3b(d)'s render): the
  close that **mints** a new `CAL-CHK-n`, the close that issues its **one
  reminder**, and the **single** close that **escalates it to a full
  calibration** at the STALE horizon. Each of those three happens at most once
  per checkpoint — escalation included, because `ESCALATED` is terminal
  (step 4). On every other close, before *and after* the STALE horizon, an open
  or escalated checkpoint is the one-line card reference and nothing more —
  that IS the one-outstanding rule, and putting it in the banner every close
  would defeat it. A close whose checkpoint history fails validation puts the
  **records defect** in the banner instead, never a checkpoint entry. A checkpoint entry carries the same
  four fields as any other ask; its default-if-unanswered is always stated
  honestly ("the gauge keeps reporting; tiers keep binding until the STALE date,
  then stop").

**A `CAL-CHK` is never decision debt.** It is not a `## 3` row, a `## 4` row,
a `Needs-design-first` entry, or an open `QUESTIONS: Qn (BLOCKING …)`, so it
enters neither step 4's census count nor the >21d age promotion, and it is
never counted in the volume control's rollup arithmetic. It has its own
lifecycle (mint → one reminder → escalate), deliberately shorter and quieter
than decision debt's; mixing the two would double-count the same ask and let
the checkpoint inherit an aging rule the calibration spec explicitly did not
give it.

**Volume control on the promoted set (T11 amendment, 2026-08-07).** The
decision-debt population this bullet promotes from is unbounded and only
grows — against the live SoT it was **16 items on this rule's very first
evaluation**, before a single close had run. Rendering all of them in full
four-field detail every close recreates the exact drowning failure this
banner exists to prevent (`delegation-loop.md` § v3: a question that is
not refused can still drown), just moved from mid-stream to the banner
itself. So this bullet — and only this bullet; the BLOCKING/§3-§4/HELD
bullets above stay uncapped, since they're bounded by the current handoff's
own scope — renders under a cap:
- **The oldest 5** promoted items get the full four-field entry — ask ·
  effort (minutes) · what it unblocks · default if unanswered. Priority is
  **strictly oldest-first** (largest age in days); ties break by the item's
  top-to-bottom position in its home section (§3, then §4, then
  Needs-design-first, then open `QUESTIONS`, then document order within each)
  — deterministic and reproducible by any fresh-context agent re-rendering
  the same close, per `delegation-loop.md` § v3 Decision debt (normative).
- **Every item beyond the 5** collapses into ONE rollup line right after
  them: `+ N more promoted (§3: a · §4: b · needs-design: c · BLOCKING: d) —
  full list: <SoT §3/§4/Needs-design-first + open QUESTIONS>` — the four
  class counts always print, even at zero (a+b+c+d = N), same "never let a
  number hide" discipline as the SWEEP trigger's breakdown print (below) and
  step 4's own decision-debt census line. Nothing is ever silently dropped —
  only compressed.
- **5 is chosen, not defaulted**: each full entry is 4 lines, so 5 (~20
  lines) is close to the largest count that still reads in one glance against
  the owner's limited review time (ADR 0020) — fewer starts hiding real asks behind
  the rollup on a population this size; more reproduces the wall-of-text the
  uncapped version already produced.
- **This caps rendering only.** Step 4's `Decision debt: N open (oldest: …)`
  line stays unabridged regardless — it is the full census, capped display or
  not. An item pushed out of the top-5 by a newer-promoted-but-older item is
  never "resolved" by that — it moves into the rollup's count until it
  re-enters the top-5 or is decided/struck.

One line per ask, and **all four fields, every time** — *the ask · effort in
minutes · what answering unblocks · what happens by default if unanswered.*
This is v2's SWEEP §4-packet shape (ask · minutes · unblocks) extended one
field per v3, and it is now emitted at **every** handoff this skill closes —
ROLL, CHART, or SWEEP — not only SWEEPs (`delegation-loop.md` § v3: "generalizes
v2's SWEEP-packet shape to every session type"). Per the standard, **"Blocking"
without the unblock-impact and default-consequence fields is not a valid
flag** — if a row doesn't carry an effort/unblock/default value, estimate one
and mark it a judgment call rather than dropping the field. If there is
genuinely nothing outstanding, the banner says so explicitly ("NEEDS-YOU:
nothing outstanding this handoff") — it is never silently omitted.

**Render the banner from the standing scratchpad.** The aggregation above does
not consume external answer records; answered items remain governed by the
durable scratchpad and live close evidence. A free-text note is not a banner
action. The wake-up report remains a separate delivery adapter and reads only
its own ask registry.

**Reconcile the standing scratchpad, then render this banner FROM it —
`<roadmaps>/needs-you.md` (BG3, config `needs_you_path`).** The
aggregation above is how an ask *gets into* the file; the file is what the
banner *renders*. This is the RATIFIED loop-chaining brief's Must-do —
*"A standing NEEDS-YOU scratchpad: one durable backlog of things-needing-Andrew
that the chain appends to as it runs and the alignment beat drains; per-close
banners become renders of it rather than the only record"*
(`<roadmaps>/sharpen-loop-chaining-2026-08-20.md` § *Must-dos*,
RATIFIED 2026-08-20). **Nothing above changes**: the same population is
aggregated, the same four fields stay mandatory, the same volume control caps
the render, and this banner still renders at OPEN and at CLOSE, every handoff.
Only the *record* moves — from a banner re-derived from scratch every close, and
lost the moment the session ends, to a file that outlives the close. The order
is reconcile-then-render, in four steps:

- **Read `needs-you.md`** and take its `## Open asks` entries as the standing
  set. Its `## Held by Andrew` and `## Carried, informational` sections are
  **not asks** — pointer lines, out of this banner's ordering, out of
  decision-debt age promotion by Andrew's own standing elections, never
  re-asked, and never counted in the volume control's rollup arithmetic.
- **Append** every ask the aggregation above produced that has no entry yet —
  one entry in the file's own shape, carrying all four mandatory fields plus
  `added:` (**the ask's own surfaced date, never today's when the ask is
  older** — `delegation-loop.md` § *Decision debt* → *Age*; an undated source
  line inherits its enclosing dated packet's date, marked as such) and
  `source:` (where it lives in the SoT) and **`key:`** (below). An ask you
  cannot give an `unblocks:` or a `default:` is **never appended half-built**:
  estimate one and mark it a judgment call, exactly as the four-field rule
  above already requires. Ids are `NY-<n>`, assigned in append order and never
  reused.
- **Dedup on `key:`, against the WHOLE file — never against `## Open asks`
  alone.** An entry's `key:` is its identity: a short lowercase kebab-case slug
  naming the ask's subject, assigned once at append, never changed, never
  reused, unique across every section (the pointer rows carry theirs inline as
  a trailing `· key: <slug>`). Before appending, check the ask's key against
  the **entire file** — `## Open asks`, `## Held by Andrew`,
  `## Carried, informational` **and `## Resolved`** — with a literal match
  (`grep -F "key: <slug>"`), not a judgment about whether two paraphrases mean
  the same thing. A hit anywhere means **do not append**. This is what makes
  the no-duplicate property grep-provable rather than a per-close opinion, and
  it is why the key exists at all.
- **A resolved entry is a TOMBSTONE, and it is load-bearing.** Its whole job is
  to absorb a later close whose aggregation independently re-derives an ask
  that was already settled. Without it, that ask is re-appended under a fresh
  `NY-<n>` and reappears in the banner as though it had never been answered —
  the silent resurrection of a closed ask, which costs Andrew the same attention
  twice and quietly tells him a decision he made did not stick. **Checking only
  `## Open asks` produces exactly that bug**, which is why the sweep above is
  whole-file.
- **Reopening needs explicit positive evidence, and is this skill's alone.** A
  `## Resolved` entry returns to `## Open asks` only on Andrew reopening it in
  so many words, or on live state that falsifies its own `resolved:` line (a
  supersession that was itself superseded, a shipped fix that regressed). It
  keeps its **original id and key** — never a new `NY-<n>` — and gains a dated
  `reopened:` line naming that evidence. **An aggregation re-surfacing the topic
  is not reopening evidence**: that is the case the tombstone exists to absorb,
  and treating it as evidence would reintroduce the resurrection bug through the
  front door. `orchestrate` may never reopen (it appends only); it reports the
  collision and this close rules on it.
- **Mark resolved — never delete.** Every entry this close observed answered,
  struck, superseded or shipped moves to `## Resolved` with a dated
  `resolved:` line naming the positive evidence available in the durable
  scratchpad or ledger. An entry the aggregation no longer surfaces is NOT
  thereby resolved — only positive evidence resolves an entry; silence leaves
  it open. A live ask silently vanishing because one close's aggregation
  missed it is the loss this file exists to make impossible.
- **Render the banner from the file's `## Open asks` section**, capped exactly
  as the volume control above specifies. **The rollup line's "full list"
  pointer is now this file** — and it stays the full list, because the file is
  never capped, only its render is. This names the render's **source, not its
  timing**: the close-time escalation review immediately below still runs over
  the aggregated set, and its `escalation-review:` stamp still has to sit
  beneath the banner, before the banner ships. Reconciling the file earlier
  changes nothing about that order.

**When the file cannot be read — three modes, none of them a blocker.**
**Missing** is the expected state before the file's first `--write` and on any
machine that has not synced `foundry`: say so in one line, render the banner
from the aggregation alone, and create the file seeded from that aggregation at
the next `--write` (a report-only run just reports it). **Unreadable** — a
permission error, an I/O error, a truncated file — is **loud, and never folded
into the missing case**: render the banner from the aggregation, name the error
in the report, and stamp it a records defect for SWEEP. **Malformed** — an
entry missing `unblocks:` or `default:` — is **not given a disposition of its
own**; estimate the missing value, mark it a judgment call, render a complete
four-field entry, and report the records defect as well.
For a malformed entry, the missing mandatory field is added at write-back and
existing values are never rewritten, so the append-only rail is untouched. In
all three modes, the banner still renders: the aggregation is a complete
fallback source by construction, so a scratchpad failure can cost this close
its durability but never its banner.

**Before spawning the reviewer: pose the seat's own elections first, on the
drafted banner.** Any election this close itself needs Andrew to decide —
a still-open banner item this sitting is ready to resolve live, a
merge-sitting go/no-go, a row's own contract `QUESTIONS: Qn`, a standing
checkpoint such as a freeze-window "solid spot?" — is drafted and, in an
interactive close, posed now, before the close-escalation-reviewer spawn
below, never after. The reason is mechanical, not stylistic:
`close_ask_rail.py`'s marker (`MARKER_SUBAGENT_TYPE =
"close-escalation-reviewer"`) IS that spawn — an `Agent` tool-use, not the
reviewer's later return — so any election the seat still wants Andrew to see
live has to land before the reviewer spawn, or it fails the rail built to
enforce exactly that ordering.

**The close-time escalation review.** Every close, unconditionally —
including "nothing outstanding this handoff." Spawn the shared
`close-escalation-reviewer` sub-agent (`agents/close-escalation-reviewer.md`,
Sonnet-pinned — its whole contract lives there and is deliberately not
restated here) over the banner aggregated above and every row this session
stamped `PARKED`, withholding the session's own reasoning for escalating.
Per item it returns `ESCALATE-AS-DRAFTED` or `RESOLVABLE-NOW` plus a drafted
question; **classify each drafted question ELECTION or SHARPEN first** (the
rule immediately below), **then attach it to the banner — never posed live,
in any mode, regardless of classification.** The spawn just above is already
`close_ask_rail.py`'s marker, so anything the reviewer hands back is
definitionally after it; posing any of it live at that point would fail
the rail built to enforce that. **A SHARPEN-class flag ships declined as
drafted with that one-line reason**, scheduling a sharpening session (below).
**An ELECTION-class flag ships as a drafted structured-election banner
entry** — the same content-specifying alternatives and named recommendation
an `AskUserQuestion` would have carried, rendered into the banner instead of
posed. It flags and drafts only — you may decline any flag with a one-line
reason, it never removes or rewords an entry, and every flag ships with its
question attached to the banner entry, answered or not. Normative source:
`<roadmaps>/cross-model-consult.md` §0/§3 (RATIFIED 2026-08-09); the
classification rule's normative source is `standards/delegation-loop.md` §
*Elicitation demarcation*.

**Both modes, identically (§ Headless-close mode, sites S2/S3).** The
reviewer still runs — unconditionally, unchanged, headless or interactive
alike. There is no separate headless posing left to describe: every
ELECTION-class flag it returns takes the single arm above in both modes — it
ships as drafted with its question attached to the banner entry. A headless
close logs it as `headless-default: S2 … → park (…)`; an interactive close
reaches the identical disposition by the same rule, not a mode-conditioned
default. The question still reaches Andrew, just through the banner instead
of a prompt; nothing is answered on his behalf, in either mode.

**Classify every close-time question before it ships — ELECTION or
SHARPEN.** `standards/delegation-loop.md` § *Elicitation demarcation — ELECTION
vs SHARPEN* (added 2026-08-14, Andrew-ratified at the #134 process election) is
**normative here — read it**, and it binds this step because this is where a
close puts a question to Andrew, live or drafted. Run the standard's
OUTCOME-line test on every question this close would ship — the reviewer's
drafted questions included:

- **ELECTION-class** — the answer only picks which of a few already-known
  outcomes ships. It ships as the drafted structured-election banner entry
  described above — never a live `AskUserQuestion` once the reviewer has run
  — shaped per § v3 (content-specifying alternatives, recommendation named).
- **SHARPEN-class** — the outcome *is* what the question is trying to learn, so
  any option list would be this session's own invention. **Never pose it as an
  election.** It ships as a banner entry that **schedules a sharpening session**
  ([`sharpen`](../../../.skills-upstream/skills/sharpen/SKILL.md)) in the same four fields as any other ask:
  ```
  <topic> — sharpening session (/sharpen) · ~15-30 min, his voice · unblocks: <the rows or vein it seeds> ·
  default if it never happens: those rows stay needs-design; nothing is charted from invented options
  ```
  A reviewer flag whose drafted question is SHARPEN-class is **declined as
  drafted with that one-line reason** (the decline right this step already
  grants) — the entry still ships, it just ships scheduling a session instead
  of carrying a manufactured option list. This is the live #134 precedent: the
  sharpening-pilot flag came back `ESCALATE-AS-DRAFTED` because *"the ask IS
  the conversation; no enumerable reduction exists."*
- **The guard binds both ways.** A bounded, reversible call with a real option
  set stays an election — never promoted to a session because sharpening sounds
  more careful; `sharpen` refuses such a topic and hands the drafted election
  back. Same #134 sitting, the other direction: a flag the reviewer called
  `RESOLVABLE-NOW` was posed as an election and took about a minute — a
  historical instance of the classification test, predating this step's
  marker-before-spawn rule above; today that same flag ships as drafted.
- **A scheduled sharpening session is not a new session type.** Kickoff grammar
  stays CHART / ROLL / SWEEP (step 5); the sitting is an Andrew-present
  judgment session, surfaced in the banner and the road-ahead, and emitted (when
  it is genuinely next) as a **Fable judgment block** naming `/sharpen <topic>`.
  This skill implements the standard's routing; it does not extend its grammar.
- **The session clears nothing by happening.** Only the mini-brief's dated
  `STATUS: RATIFIED` stamp clears the rows it was scheduled for — a draft brief
  is an AI artifact and the lineage rule applies (§ v3). Until then the entry
  stays in the banner, exactly as any other unanswered ask.

**Delta, not a re-run — this banner is a superset of `orchestrate`'s.** If
`orchestrate` closed earlier in this sitting, it stamped the items it
reviewed on an `escalation-review:` line beneath its own banner
(`orchestrate` § *NEEDS-YOU banner (open and close, v3)*, read-only). Review
only the items that line does not stamp — this banner also carries
decision-debt promotions, `## 3`/`## 4` items, HELD rows, and open-banner
carry-forwards it never saw. **An empty delta means no spawn at all**, and a
missing or unreadable stamp reads as *not yet reviewed*, so a lost marker
costs one extra spawn and never a skipped item. Stamp your own verdicts the
same way — one `escalation-review:` line beneath this banner, `<item id>:
<verdict>` per item plus `<n> reviewed · <k> RESOLVABLE-NOW`. If the spawn
fails or returns unusable output, that line reads `escalation-review: NOT RUN
— <reason>` and the banner renders as drafted: never silently skipped, never
blocked.

**b. The HANDOFF projection.** Immediately after the banner, render:
- **The INITIATIVE re-print — mandatory, one block per live initiative the
  closing Queue charted toward** (`standards/delegation-loop.md` §
  *Initiative standing*, the CP4/CP5 norm; first instance: `wave-current.md`
  § Queue CP's `### INITIATIVE — "Notion loop live"` block, charted session
  #337). Re-render the CHART's own `### INITIATIVE — "<name>"` block —
  the same gate table (`# | Gate | State | Owner · expected wave`) and
  Andrew's own definition-of-done, verbatim — with every gate's `State`
  **re-derived from this session's own ledger (step 3), never copied
  forward from the CHART's print.** Close it with the line `gates cleared n
  of m · this wave cleared: <row/gate ids> · left: <gate ids> (<owner>)`.
  **A gate that did not move prints why** — one clause, not silence (still
  `UNRESOLVED`, `PARKED`, or a supervised gate awaiting its own sitting) —
  the same "silence never means fine" discipline the banner and the
  calibration checkpoint (d, below) already keep. A Queue that charted
  toward no live initiative prints nothing here — that is not a gap, the
  same default chart-wave's own INITIATIVE bullet states (Flow step 4).
- **The wave's one-sentence theme** — synthesized from the wave's Queue
  heading, its `## 0` state note, or the CHART kickoff that opened it (cite
  the source; don't invent one from nothing).
- **Per item worked this session, plain English: what shipped + why it
  matters** — citing the item's **GOAL class** (GROWTH / RELIABILITY /
  OBLIGATION / PERSONAL) from its contract. **Every codename (a row id like
  "W6") must be paired with its plain-English meaning on first mention in this
  section** — "W6 — serotine alert-dispatcher crash fix," never a bare "W6."
- **The decisions-made-on-your-behalf digest.** For each row, use step 2b's
  `row-item.sh decisions-show <ID>` receipt output (common `--harness` and
  `--agent` options, configured ledger); never use `--head` here or read the
  markdown decision line. Render indexed one-liners and their final canonical
  pointer together: `<owner>/<repo>#<PR>` to the verbatim PR body, or
  `<sot-file>.md § Session #<N>` to a PR-less DONE row's verified stamp.
  The receipt is the index, not the rationale. **Receipt-sourced ONLY**:
  never reconstruct from memory, inference, a proposal or a fetched PR.
  Attested-empty receipts contribute no decision lines.
  `row_item_decisions_waived` names a waived row: put it in NEEDS-YOU and
  omit invented decisions. A missing receipt, unreadable ledger, malformed
  payload or other refusal remains a named finding and blocks the stamp;
  do not silently render it as empty. Receipt grammar enforces the canonical
  pointer; there is no markdown pointer-grain repair in the digest.
- **Evidence links** — the PR URLs, merge SHAs, CI check results, and any
  test/verification output already gathered in step 2's recon and step 3's
  ledger. Reuse what was already gathered; this section does not re-run recon.

**c. The wave-card artifact.** Regenerate an HTML artifact every handoff:
**goals → items → outcomes → decisions**, structured to be skimmable (Andrew's
07-21 election, `delegation-loop.md` § v3). Same codename-pairing rule as (b)
— a bare row id never appears alone on the card. **Build it by running
`skills/session-handoff/wave_card.py`** (BT4 — templatized 2026-09-01 on
request, so the card is never re-skinned by hand), never the former hand-built-via-`artifact-design` step:
assemble the per-item JSON — the same already-derived per-item shape
`pr_count_autodiff.py` takes (`item_id`/`outcome`/`pr_refs`) plus each
row's own header fields, from step 2's live recon and step 3's ledger, never
hand-narrated — and, optionally, the matching v3 intent/receipt JSON
(INTENT/TAG/SLICE/its OUTCOME sentence, plus `decisions` populated only from
`decisions-show` receipt output, one entry per `item_id`), then run:

```
python3 skills/session-handoff/wave_card.py --items <items.json> [--contracts <contracts.json>] [--calibration <calibration.json>] > card.html
```

The optional third flag, `--calibration`, is how step (d) below reaches the
card — pass step 4's already-computed checkpoint content (never re-derived
by the script; see (d)) as `{"calibration": {"state_label", "lines",
"packet_url"?}}` and the script renders it as the card's own last section.
Omitting the flag omits the section entirely (byte-identical to a run that
never knew it existed) — never a reason to hand-splice HTML afterward.

This prints one self-contained, byte-stable HTML page to stdout — a fixed
light+dark token set via `prefers-color-scheme`, no per-wave restyle, no
external resources — which the close redirects to a file and then publishes.
**Publish it via the session's Artifact-publishing tool** (the same mechanism
`teach` uses) as the primary path — a generated file nobody opens doesn't
satisfy the 07-21 visibility election (a narrative plus the wave card);
publishing is what makes the card actually visible, not just produced. Only
fall back to a plain file under `<report_dir>/wave-cards/<date>.html` if no
Artifact-publishing tool is available in the running session, and say so
explicitly in the report so the reduced visibility is never silent.
No `report_dir` in the `harness_paths.py` print means stop and show its stderr reason, never the default folder.
Either
way this is a report deliverable, not a SoT edit.

**d. The calibration-checkpoint section on the card.** The card gains one more
section, last, beneath the decisions digest: the **CALIBRATION CHECKPOINT**
strip (`calibration.md` §2 — "the wave card gains a checkpoint section", and
its one-outstanding rule; normative, read it). It renders from step 4's
calibration computation below — this step displays, it does not re-derive —
**by passing that computation's result through `wave_card.py`'s own
`--calibration` flag (see (c) above), never by hand-editing the rendered
HTML.** Resolve which of the six states below applies first (step 4's own
decision logic — genuinely not this step's job), then compose that state's
required content into the flag's fixed shape: `state_label` (a short badge —
e.g. the `CAL-CHK-n` token, or `"quiet"`), `lines` (the strip's body, one
paragraph per entry, in the exact wording each state below specifies), and,
only for a freshly-minted checkpoint, `packet_url` (rendered as a real
hyperlink, satisfying the same-line packet-URL rule below mechanically
rather than by proofreading). Rendered on **every** close, because a gauge
that only appears when it is
unhappy teaches nobody what normal looks like. Six states — and because more
than one can be *true* at a close (a trigger can fire while a checkpoint is
outstanding; the STALE horizon can pass in the same close a checkpoint would
have been minted), they are evaluated **first-match in this stated order**,
which is what makes "exactly one fires" a rule rather than an assertion:

1. **state unverifiable** (tier-2 validation failure) — beats everything; a
   history that cannot be resolved is never acted on.
2. **STALE, request already made** — the terminal quiet state.
3. **STALE, no request yet** — escalate / request.
4. **a checkpoint is outstanding** — reference line, or the one reminder.
5. **a trigger fired, nothing outstanding** — mint.
6. **otherwise** — the quiet state.

Read top-down, the ordering encodes the priorities the rest of this section
argues for: never act on unresolvable state, never re-ask something already
asked, never mint a second checkpoint alongside a live one. The six states in
that order:

- **No checkpoint outstanding and no trigger fired** — the quiet state. The
  strip is the gauge alone: declared mode + band, the declared-vs-actual ratio
  with its growth-row list, and the two due dates with their distances. Then
  one line: `CAL-CHK: none outstanding · next due <date> (<n>d)`.
- **No checkpoint outstanding and a trigger fired** — **mint** the next id and
  render the checkpoint in full. Contents are fixed by `calibration.md` §2:
  (1) the **growth-share trend** — this wave's ratio against the prior two
  tagged waves, not a single reading; (2) **"last calibration said X — still
  true?"**, quoting the declared mode + the Q12-ranked outcomes verbatim from
  the calibration SoT, never paraphrased; (3) a **top-3 re-rank** prompt
  against those same outcomes; (4) **at most 3 delta questions** — three is a
  ceiling, not a target, and a close with one real question asks one. Name the
  id, the trigger that fired, and how to answer (the packet/checkpoint
  instrument, § Instrument in the calibration SoT). This close's banner carries
  it too (step 3b(a)).
  **The checkpoint-mint step — the packet's own artifact URL lands on the
  SAME stamp line as the mint token, or the close STOPs (BO16, 2026-08-29;
  the packet-always rule, made mechanical).** `calibration.md`'s own
  on-the-record instrument defect is the reason this is no longer prose
  alone: the #179 mint stamp named no packet, and three later closes wrote
  "packet shipped with that close" on the strength of the stamp alone —
  no packet existed (§ CAL-CHK-3 lifecycle item 7; memory
  `cal-chk-3-packet-published-late`). **Publish the packet BEFORE writing
  this close's ledger stamp — never after, never "will publish shortly"**
  — and the stamp's own `**Calibration:**` line (step 3;
  `references/ledger-formats.md`'s fixed grammar) carries the URL as a
  trailing clause on the SAME physical line as the `CAL-CHK: CAL-CHK-<n>
  MINTED <date>` token, never a second line and never deferred to the
  wave-card alone:
  ```
  **Calibration:** mode <MODE> (ratified <date>, STALE <date>) · growth-share <ratio> (<list>) · CAL-CHK: CAL-CHK-<n> MINTED <date> · packet: <https://claude.ai/code/artifact/…>
  ```
  The wave-card's own checkpoint section (this bullet, above) renders the
  SAME URL it copies from that stamp line — never a second, independently
  authored one. `calibration_line_rail.py` validates this fixed
  `MINTED`/`packet:` shape before the SoT lands. A close that reaches
  this bullet with no packet yet published has not finished minting; do
  not write the ledger stamp until the URL exists to put on it.
- **A checkpoint is outstanding** — do **not** mint another one, whatever
  fired. Render the single reference line: `CAL-CHK-n OUTSTANDING since <date>
  (<n>d) — <one-clause what it asked>; answering it closes the gauge's open
  question`, plus the gauge's current numbers so the trend keeps accruing
  underneath it. **Exactly one reminder, ever**: if this is the first close
  after the mint, the line is stamped `REMINDER (1 of 1)` and the entry also
  rides the banner; on every later close it is the bare reference line and the
  banner stays quiet. Count reminders from the SoT, never from recollection —
  see step 4.
- **STALE horizon reached and the period's request has NOT yet been made**
  (today ≥ the calibration's declared STALE date) — **escalate, once.** An
  outstanding checkpoint escalates into a **full-calibration request**
  (`calibration.md` §2 Triggers: "the 8-week backstop escalates the open
  checkpoint into a full-calibration request") and is stamped
  `CAL-CHK-<n> ESCALATED <date>`; with nothing outstanding, the backstop fires
  the request on its own and is stamped `FULL-CALIBRATION REQUESTED <date>`.
  Either way the strip says the calibration is **STALE**, states plainly that
  ratified tiers have stopped binding new discretionary choices and the loop
  has fallen back to its pre-calibration heuristics (§2 Authority), and the
  request rides the banner — **on this close and no other.**
- **STALE and the period's request has ALREADY been made** — the terminal
  state, and the one that keeps the anti-spam promise past week 8. An
  `ESCALATED` or `FULL-CALIBRATION REQUESTED` token already stamped **under
  this calibration's ratification date** means the ask has been made and is
  now waiting on Andrew, not on the loop. Do **not** re-escalate, do **not**
  re-mint, do **not** re-enter the banner. The strip renders one line —
  `CALIBRATION STALE since <date> · full calibration requested <date>
  (CAL-CHK-n ESCALATED — <one clause>) · awaiting the next ratification` —
  above the gauge's current numbers, which keep printing so the trend is there
  when the calibration finally happens. **The date in that line is the
  ORIGINAL request date, never today's**, and the stamp for this close is
  `AWAITING-RATIFICATION <original-date>` (step 3) — the token that exists so
  this state has a legal stamp instead of falling through to the validation
  layer and re-surfacing the ask as a records defect. The terminal state
  **ends** when a new
  calibration is ratified: the ratification date in the calibration SoT
  changes, the prior period's tokens fall out of scope (step 3), and the cycle
  starts clean at `NONE` with fresh ids.
- **State unverifiable** — the fail-closed state (step 4). Render
  `CAL-CHK: STATE UNVERIFIABLE — <what contradicts what>`, name the records
  defect, and print the gauge underneath it as normal. Nothing is minted,
  reminded, or escalated while the history cannot be resolved.

Same codename-pairing rule as (b): `CAL-CHK-4` never appears without its
one-clause meaning. Nothing in this section is a SoT edit — the only thing this
skill *writes* about a checkpoint is the id line inside its own session-ledger
stamp (step 3, scoped edit 1), which is what makes the state re-derivable next
close.

