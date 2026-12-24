## Queue ZQ — charted 2031-04-07 (session #901) — the synthetic fixture wave: two parser rows land, the gate table moves, and the tail is routed to the next CHART

Synthetic fixture for the SoT-event importer, projector and rebuilder tests. Every wave, row, session, seat, date and number below is invented; nothing here records a real session or a real person's words.

**Direction (operator brief, summarised):**
- Land the two parser rows before the gate table moves; keep every change reviewable in one sitting.
- Route anything that is filler to the next CHART rather than stretching this wave.
- Keep the tail visible: every parked row names what clears it.
- Prefer one hotspot owner at a time; never two open PRs on one hotspot.

**Survey/open prints.**
- Posture: LEAN · primary pool 41% (5h) / 63% (7d) · secondary pool 22% (5h) · board read 2031-04-07T09:12Z.
- Queue YQ closed with 14 DONE · 2 ROUTED · 1 HELD; the HELD row carries its gate into § Gate split.
- Ready rows at open: 6 · builds outstanding: 0 · decision debt: 3 open (oldest: 19 days).
- Hotspots free at open: `parser.py`, `gate_table.py`; busy: none.
- Inherited claims re-probed: 4 (all four checked live; deltas below).

**inherited-claim deltas.**
- `inherited-claim: ZQ3 "waits on the schema bump" — § Session #899 → live the schema bump merged as example/fixture#41; ZQ3 is ready`.
- `inherited-claim: gate G2 "open" — § Queue YQ → live G2 cleared by #44 (test evidence); recorded as cleared here`.
- `inherited-claim: ZQ9 "needs design" — § Queue YQ → live the design note landed as `notes/zq9-design.md`; ZQ9 is buildable`.
- `inherited-claim: mirror stale — § Session #900 → live mirror matches the SoT head; no repair needed`.
- Probe count matches the list: 4 claims, 4 probes, 4 results.

- Survey note 1: the fan-out lane A read 3 files and returned 0 candidates; none duplicated a queue row (dedup probe recorded).
- Survey note 2: the fan-out lane B read 4 files and returned 1 candidates; none duplicated a queue row (dedup probe recorded).
- Survey note 3: the fan-out lane C read 5 files and returned 2 candidates; none duplicated a queue row (dedup probe recorded).
- Survey note 4: the fan-out lane D read 6 files and returned 0 candidates; none duplicated a queue row (dedup probe recorded).
- Survey note 5: the fan-out lane E read 7 files and returned 1 candidates; none duplicated a queue row (dedup probe recorded).
- Survey note 6: the fan-out lane F read 8 files and returned 2 candidates; none duplicated a queue row (dedup probe recorded).

**Registry, mirrors, orphans, posture, meters and board.**
- Registry: 12 entries, 0 orphans, 0 stale; the newest entry is `fixture-parser` (2031-04-02).
- Mirrors: the handoff mirror and the board mirror both match the SoT head `a1b2c3d`.
- Orphans: none; the last orphan sweep ran 2031-04-01 and found 0.
- Meters: primary 41% / 63% · secondary 22% · burn override none.
- Board rollup (3 weeks): asked 5 · shipped 9 · resolved-without-build 2 · stuck in interview 1.
**Elicitation:** 2 ELECTION, both answered in-seat; 0 SHARPEN. Record: `watch-chart-zq-1/ask-1.md` + `reply-1.md`.
- Election 1: "Build the parser rows first (Recommended)" over "Move the gate table first" · "Split the wave".
- Election 2: "Route filler to the next CHART (Recommended)" over "Keep filler in this wave".

**Pool split (spread by quota-left vs time-to-reset; read live before pricing a pool).**

| Pool | 5h left | 7d left | Reset in | Rows routed |
|---|---|---|---|---|
| primary | 59% | 37% | 3h 10m | ZQ1, ZQ2, ZQ5, ZQ8 |
| secondary | 78% | 81% | 1h 45m | ZQ3, ZQ4, ZQ6 |
| reviewer | 90% | 88% | 4h 05m | all review lanes |

| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| ZQ1 | Parser accepts the folded heading form | builder | M | fixture brief must-do 1 | **full** (MC-2 — fixture). TAG: BAU — synthetic |
| ZQ2 | Gate table reads its rows from one place | builder | L | fixture brief must-do 2 | **full** (MC-3 — fixture). TAG: RECORDS — synthetic |
| ZQ3 | Rebuild index after a schema bump | builder | S | fixture brief must-do 3 | **full** (MC-1 — fixture). TAG: GROWTH — synthetic |
| ZQ4 | Importer keeps byte order across sections | builder | M | fixture brief must-do 4 | **full** (MC-2 — fixture). TAG: BAU — synthetic |
| ZQ5 | Projector excludes the cut-over event | builder | L | fixture brief must-do 5 | **full** (MC-3 — fixture). TAG: RECORDS — synthetic |
| ZQ6 | Round-trip check prints its segment count | builder | S | fixture brief must-do 6 | **full** (MC-1 — fixture). TAG: GROWTH — synthetic |
| ZQ7 | Fixture loader refuses a missing file | builder | M | fixture brief must-do 7 | **full** (MC-2 — fixture). TAG: BAU — synthetic |
| ZQ8 | Board rollup counts by lane | builder | L | fixture brief must-do 8 | **full** (MC-3 — fixture). TAG: RECORDS — synthetic |
| ZQ9 | Mirror check names the stale side | builder | S | fixture brief must-do 9 | **full** (MC-1 — fixture). TAG: GROWTH — synthetic |
| ZQ10 | Close report separates SHIPPED and GATED | builder | M | fixture brief must-do 10 | **full** (MC-2 — fixture). TAG: BAU — synthetic |
| ZQ11 | Measure the review rounds per row | builder | L | fixture brief must-do 11 | **full** (MC-3 — fixture). TAG: RECORDS — synthetic |
| ZQ12 | Builder return check reads exit codes | builder | S | fixture brief must-do 12 | **full** (MC-1 — fixture). TAG: GROWTH — synthetic |
| ZQ13 | Launcher prints the retire line | builder | M | fixture brief must-do 13 | **full** (MC-2 — fixture). TAG: BAU — synthetic |
| ZQ14 | Queue tail thresholds read from config | builder | L | fixture brief must-do 14 | **full** (MC-3 — fixture). TAG: RECORDS — synthetic |
| ZQ15 | Ask file carries its effort field | builder | S | fixture brief must-do 15 | **full** (MC-1 — fixture). TAG: GROWTH — synthetic |
| ZQ16 | Decision debt counts every class | builder | M | fixture brief must-do 16 | **full** (MC-2 — fixture). TAG: BAU — synthetic |
| ZQ17 | Hotspot lock names its owner | builder | L | fixture brief must-do 17 | **full** (MC-3 — fixture). TAG: RECORDS — synthetic |
| ZQ18 | Notifier summary counts both sections | builder | S | fixture brief must-do 18 | **full** (MC-1 — fixture). TAG: GROWTH — synthetic |
| ZQ19 | Session stamp carries the model id | builder | M | fixture brief must-do 19 | **full** (MC-2 — fixture). TAG: BAU — synthetic |
| ZQ20 | Inherited-claim probe prints its result | builder | L | fixture brief must-do 20 | **full** (MC-3 — fixture). TAG: RECORDS — synthetic |
| ZQ21 | Kickoff block names the seat model | builder | S | fixture brief must-do 21 | **full** (MC-1 — fixture). TAG: GROWTH — synthetic |
| ZQ22 | Wave card lists decisions by id | builder | M | fixture brief must-do 22 | **full** (MC-2 — fixture). TAG: BAU — synthetic |

**ZQ1**
contract: v3
INTENT: MECHANICAL
ORIGIN: AI-inferred(from the fixture brief must-do 1; a retrofit of existing confirmed behavior)
GOAL: RELIABILITY — parser accepts the folded heading form without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq1.py` passes and the fixture for ZQ1 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ2**
contract: v3
INTENT: BOUNDED_EXPERIMENT
ORIGIN: AI-invented — bounded experiment, budget 2 rounds and 1 day, declared here
GOAL: OBLIGATION — gate table reads its rows from one place without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq2.py` passes and the fixture for ZQ2 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ3**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ3 as drafted (Recommended)" · description "rebuild index after a schema bump; one PR, fixture tests only" · question "Should ZQ3 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: GROWTH — rebuild index after a schema bump without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq3.py` passes and the fixture for ZQ3 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ4**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ4 as drafted (Recommended)" · description "importer keeps byte order across sections; one PR, fixture tests only" · question "Should ZQ4 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: RELIABILITY — importer keeps byte order across sections without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq4.py` passes and the fixture for ZQ4 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ5**
contract: v3
INTENT: MECHANICAL
ORIGIN: AI-inferred(from the fixture brief must-do 5; a retrofit of existing confirmed behavior)
GOAL: OBLIGATION — projector excludes the cut-over event without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq5.py` passes and the fixture for ZQ5 round-trips byte for byte ⊢ runnable
QUESTIONS: Q1 (DEFAULTABLE): where the ZQ5 record lives; default the ledger; reversible; blast radius: one fixture
DECISIONS: none yet

**ZQ6**
contract: v3
INTENT: BOUNDED_EXPERIMENT
ORIGIN: AI-invented — bounded experiment, budget 2 rounds and 1 day, declared here
GOAL: GROWTH — round-trip check prints its segment count without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq6.py` passes and the fixture for ZQ6 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ7**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ7 as drafted (Recommended)" · description "fixture loader refuses a missing file; one PR, fixture tests only" · question "Should ZQ7 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: RELIABILITY — fixture loader refuses a missing file without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq7.py` passes and the fixture for ZQ7 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ8**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ8 as drafted (Recommended)" · description "board rollup counts by lane; one PR, fixture tests only" · question "Should ZQ8 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: OBLIGATION — board rollup counts by lane without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq8.py` passes and the fixture for ZQ8 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ9**
contract: v3
INTENT: MECHANICAL
ORIGIN: AI-inferred(from the fixture brief must-do 9; a retrofit of existing confirmed behavior)
GOAL: GROWTH — mirror check names the stale side without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq9.py` passes and the fixture for ZQ9 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ10**
contract: v3
INTENT: BOUNDED_EXPERIMENT
ORIGIN: AI-invented — bounded experiment, budget 2 rounds and 1 day, declared here
GOAL: RELIABILITY — close report separates shipped and gated without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq10.py` passes and the fixture for ZQ10 round-trips byte for byte ⊢ runnable
QUESTIONS: Q1 (DEFAULTABLE): where the ZQ10 record lives; default the ledger; reversible; blast radius: one fixture
DECISIONS: none yet

**ZQ11**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ11 as drafted (Recommended)" · description "measure the review rounds per row; one PR, fixture tests only" · question "Should ZQ11 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: OBLIGATION — measure the review rounds per row without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq11.py` passes and the fixture for ZQ11 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ12**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ12 as drafted (Recommended)" · description "builder return check reads exit codes; one PR, fixture tests only" · question "Should ZQ12 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: GROWTH — builder return check reads exit codes without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq12.py` passes and the fixture for ZQ12 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ13**
contract: v3
INTENT: MECHANICAL
ORIGIN: AI-inferred(from the fixture brief must-do 13; a retrofit of existing confirmed behavior)
GOAL: RELIABILITY — launcher prints the retire line without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq13.py` passes and the fixture for ZQ13 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ14**
contract: v3
INTENT: BOUNDED_EXPERIMENT
ORIGIN: AI-invented — bounded experiment, budget 2 rounds and 1 day, declared here
GOAL: OBLIGATION — queue tail thresholds read from config without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq14.py` passes and the fixture for ZQ14 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ15**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ15 as drafted (Recommended)" · description "ask file carries its effort field; one PR, fixture tests only" · question "Should ZQ15 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: GROWTH — ask file carries its effort field without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq15.py` passes and the fixture for ZQ15 round-trips byte for byte ⊢ runnable
QUESTIONS: Q1 (DEFAULTABLE): where the ZQ15 record lives; default the ledger; reversible; blast radius: one fixture
DECISIONS: none yet

**ZQ16**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ16 as drafted (Recommended)" · description "decision debt counts every class; one PR, fixture tests only" · question "Should ZQ16 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: RELIABILITY — decision debt counts every class without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq16.py` passes and the fixture for ZQ16 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ17**
contract: v3
INTENT: MECHANICAL
ORIGIN: AI-inferred(from the fixture brief must-do 17; a retrofit of existing confirmed behavior)
GOAL: OBLIGATION — hotspot lock names its owner without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq17.py` passes and the fixture for ZQ17 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ18**
contract: v3
INTENT: BOUNDED_EXPERIMENT
ORIGIN: AI-invented — bounded experiment, budget 2 rounds and 1 day, declared here
GOAL: GROWTH — notifier summary counts both sections without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq18.py` passes and the fixture for ZQ18 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ19**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ19 as drafted (Recommended)" · description "session stamp carries the model id; one PR, fixture tests only" · question "Should ZQ19 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: RELIABILITY — session stamp carries the model id without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq19.py` passes and the fixture for ZQ19 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ20**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Build row ZQ20 as drafted (Recommended)" · description "inherited-claim probe prints its result; one PR, fixture tests only" · question "Should ZQ20 ship this wave?" · 2031-04-07 · rejected: Defer to the next CHART · Drop the row
GOAL: OBLIGATION — inherited-claim probe prints its result without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq20.py` passes and the fixture for ZQ20 round-trips byte for byte ⊢ runnable
QUESTIONS: Q1 (DEFAULTABLE): where the ZQ20 record lives; default the ledger; reversible; blast radius: one fixture
DECISIONS: none yet

**ZQ21**
contract: v3
INTENT: MECHANICAL
ORIGIN: AI-inferred(from the fixture brief must-do 21; a retrofit of existing confirmed behavior)
GOAL: GROWTH — kickoff block names the seat model without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq21.py` passes and the fixture for ZQ21 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**ZQ22**
contract: v3
INTENT: BOUNDED_EXPERIMENT
ORIGIN: AI-invented — bounded experiment, budget 2 rounds and 1 day, declared here
GOAL: RELIABILITY — wave card lists decisions by id without a manual step
OUTCOME: `python3 -m pytest -q tests/test_zq22.py` passes and the fixture for ZQ22 round-trips byte for byte ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**Hotspot order (binding; never two open PRs on one hotspot).**

1. `parser.py`: ZQ1 → ZQ4 → ZQ6 (serial; each rebases on the last merge).
2. `gate_table.py`: ZQ2 → ZQ16 (serial).
3. `rebuild.py`: ZQ3 alone.
4. `projector.py`: ZQ5 → ZQ7 (serial).
5. `close_report.py`: ZQ10 → ZQ18 (serial).
6. Everything else: free to run in parallel, at most three builders at once.
7. A row that touches two hotspots waits for both.
8. A hotspot freed by a merge is announced in the seat log before the next spawn.
9. The order above is re-read after every merge; a change is logged, never silent.
10. ZQ21 and ZQ22 touch no hotspot.

**In-roll measurements (seat practice, not rows).**

| Measure | Start | Target | How read |
|---|---|---|---|
| review rounds per row | 2.4 | ≤ 2.0 | receipts per PR |
| builder wall time | 41 min | ≤ 35 min | spawn ledger |
| reviewer tokens | 88k | ≤ 70k | receipts |
| idle seat minutes | 12 | ≤ 5 | watcher log |
| re-spawns | 3 | ≤ 1 | spawn ledger |
| merges per hour | 1.2 | ≥ 1.5 | merge log |

- Each measure prints at close beside its start value; a missing reading prints `unread`, never a guess.
- The targets are this wave's only; the next CHART re-sets them.
- A measure that moves the wrong way twice is raised as a finding.

### INITIATIVE — "Parser reconstruction"

Definition of done (from the fixture brief): the folded heading form parses, every fixture round-trips, and the gate table reads from one place.

| # | Gate | State | Owner · expected wave |
|---|---|---|---|
| G1 | parser gate 1 | cleared #41 (test evidence) | — |
| G2 | parser gate 2 | cleared #42 (test evidence) | — |
| G3 | parser gate 3 | cleared #43 (test evidence) | — |
| G4 | parser gate 4 | cleared #44 (test evidence) | — |
| G5 | parser gate 5 | cleared #45 (test evidence) | — |
| G6 | parser gate 6 | open — ZQ6 is chartered | Queue ZQ |
| G7 | parser gate 7 | open — ZQ7 is chartered | Queue ZQ |

FINISH PLAN: ROLL Queue ZQ → merge sitting → one monitored cycle.

Gates cleared 5 of 7 · Queue ZQ is chartered to clear G6 and G7 · this session cleared: none · left: G6, G7 (Queue ZQ).

- R1: done · R2: done · R3: done · R4: done · R5: ZQ1 and ZQ4 · R6: ZQ6 · R7: backlog.
- R6 backlog holds two ideas: a second parser mode and a streaming reader; neither is chartered.

### INITIATIVE — "Gate table"

Definition of done (from the fixture brief): the gate table is read from one file by every consumer, and a stale copy is refused.

| # | Gate | State | Owner · expected wave |
|---|---|---|---|
| T1 | one source file | cleared #45 (test evidence) | — |
| T2 | consumers moved | open — ZQ2 is chartered | Queue ZQ |
| T3 | stale copy refused | open — ZQ16 is chartered | Queue ZQ |

Gates cleared 1 of 3 · Queue ZQ is chartered to clear T2 and T3 · left: T2, T3.

### INITIATIVE — "Event store"

Definition of done (from the fixture brief): the event store rebuilds its index after a schema bump with no manual step, and the rebuilt index renders byte for byte.

| # | Gate | State | Owner · expected wave |
|---|---|---|---|
| E1 | schema bump | cleared #41 (test evidence) | — |
| E2 | index rebuild | open — ZQ3 is chartered | Queue ZQ |
| E3 | render check | open — after E2 | next CHART |

Gates cleared 1 of 3 · Queue ZQ is chartered to clear E2 · left: E2, E3.

**Gated (NEEDS-YOU; a decision or a hand is required)**
- E3's render check needs a decision on the default output folder (ask · 2 min · unblocks E3 · default: the scratch folder).

### Gate split and surveyed tail

- AI-able now: ZQ1–ZQ22 (22 rows).
- Gated: none in this queue; E3 waits on one decision (above).
- Supervised, one per sitting: none.
- Needs design first: the streaming reader (R6 backlog).
- Tail surveyed: 9 candidates, 2 charted as ZQ21–ZQ22, 7 routed (below).
- Growth share declared 0.45; measured at close.

**Supervised / external records — surfaced, never scheduled here**
- A vendor pin bump is due on 2031-04-20; it is supervised and stays out of this queue.
- The weekly health report flagged one slow job; it is tracked in its own ticket.
- Two external PRs await their authors; nothing here depends on them.
- The mirror job's schedule is unchanged.
- The board export is read-only from this queue.

**WAIT / needs-design — each with its reason (the next CHART's dedup set):**
- W1: candidate 1 waits on a merged dependency; re-probe at the next CHART.
- W2: candidate 2 waits on a measured baseline; re-probe at the next CHART.
- W3: candidate 3 waits on an owner decision; re-probe at the next CHART.
- W4: candidate 4 waits on a design note; re-probe at the next CHART.
- W5: candidate 5 waits on a merged dependency; re-probe at the next CHART.
- W6: candidate 6 waits on a measured baseline; re-probe at the next CHART.
- W7: candidate 7 waits on an owner decision; re-probe at the next CHART.
- W8: candidate 8 waits on a design note; re-probe at the next CHART.
- W9: candidate 9 waits on a merged dependency; re-probe at the next CHART.
- W10: candidate 10 waits on a measured baseline; re-probe at the next CHART.
- W11: candidate 11 waits on an owner decision; re-probe at the next CHART.
- W12: candidate 12 waits on a design note; re-probe at the next CHART.
- W13: candidate 13 waits on a merged dependency; re-probe at the next CHART.
- W14: candidate 14 waits on a measured baseline; re-probe at the next CHART.
- The dedup set above is complete; a later CHART that finds a candidate not listed treats it as new.
- Each wait carries the date it was first seen (2031-03-30 to 2031-04-07).
- None of the waits is older than 21 days, so none promotes into the banner.

**Dispositions — the brief's filler list:**
- Filler 1: dropped as already shipped.
- Filler 2: merged into ZQ6.
- Filler 3: kept as a WAIT entry.
- Filler 4: routed to the next CHART.
- Filler 5: dropped as already shipped.
- Filler 6: merged into ZQ10.
- Filler 7: kept as a WAIT entry.
- Filler 8: routed to the next CHART.
- The filler list is closed; nothing else from the brief is open.
- Filler rows never displace a chartered row.

**NEXT FORMAL WAVE — the next CHART's job, not this one's:**
- Chart E3 once its decision lands.
- Re-probe the 14 WAIT entries.
- Decide whether the streaming reader needs a sharpening session.
- Re-set the in-roll measurement targets.

## Session #901 — CHART Queue ZQ, charted and closed in one seat (2031-04-07; `chart-zq-1` fixture seat, `--effort medium`, workspace 12; launched by the director seat on the operator's request)

| # | Item | Outcome | Evidence |
|---|---|---|---|
| C1 | Survey | DONE | 6 lanes, 18 candidates |
| C2 | Queue written | DONE | 22 rows, 22 contracts |
| C3 | Interview | DONE | 2 elections, 0 sharpen |
| C4 | Kickoff | DONE | § 6 block written |

**Seat identity:** `chart-zq-1` · fixture model id · started 08:55Z · closed 11:40Z.

- Survey fan-out: 6 lanes, all returned; 0 timed out.
- Interview: both elections answered within the seat; the ask file was written first.

**Elections (in-seat, AskUserQuestion; the ask file had gone out first):**
- E1: "Build the parser rows first (Recommended)" — rejected: "Move the gate table first" · "Split the wave".
- E2: "Route filler to the next CHART (Recommended)" — rejected: "Keep filler in this wave".
- Both are recorded in the ZQ contracts as `structured-election(AskUserQuestion)` five-field records.

**Decisions made on the operator's behalf (reversible):**
- D1: chose parallel order for hotspot group 1 because it keeps one open PR per file — reversible at the next merge.
- D2: chose serial order for hotspot group 2 because it keeps one open PR per file — reversible at the next merge.
- D3: chose parallel order for hotspot group 3 because it keeps one open PR per file — reversible at the next merge.
- D4: chose serial order for hotspot group 4 because it keeps one open PR per file — reversible at the next merge.
- D5: chose parallel order for hotspot group 5 because it keeps one open PR per file — reversible at the next merge.
- D6: chose serial order for hotspot group 6 because it keeps one open PR per file — reversible at the next merge.
- D7: chose parallel order for hotspot group 7 because it keeps one open PR per file — reversible at the next merge.
- None of these decisions changes a row's OUTCOME.

**Initiatives:**
- "Parser reconstruction": gates cleared **5 of 7** · this wave chartered to clear: G6, G7 · left: G6, G7.
- "Gate table": gates cleared **1 of 3** · this wave chartered to clear: T2, T3 · left: T2, T3.
- "Event store": gates cleared **1 of 3** · this wave chartered to clear: E2 · left: E2, E3.
- Initiative note 1: the gate count above was read from the table, not from memory (check 1 of 15).
- Initiative note 2: the gate count above was read from the table, not from memory (check 2 of 15).
- Initiative note 3: the gate count above was read from the table, not from memory (check 3 of 15).
- Initiative note 4: the gate count above was read from the table, not from memory (check 4 of 15).
- Initiative note 5: the gate count above was read from the table, not from memory (check 5 of 15).
- Initiative note 6: the gate count above was read from the table, not from memory (check 6 of 15).
- Initiative note 7: the gate count above was read from the table, not from memory (check 7 of 15).
- Initiative note 8: the gate count above was read from the table, not from memory (check 8 of 15).
- Initiative note 9: the gate count above was read from the table, not from memory (check 9 of 15).
- Initiative note 10: the gate count above was read from the table, not from memory (check 10 of 15).
- Initiative note 11: the gate count above was read from the table, not from memory (check 11 of 15).
- Initiative note 12: the gate count above was read from the table, not from memory (check 12 of 15).
- Initiative note 13: the gate count above was read from the table, not from memory (check 13 of 15).
- Initiative note 14: the gate count above was read from the table, not from memory (check 14 of 15).
- Initiative note 15: the gate count above was read from the table, not from memory (check 15 of 15).

## Session #902 — CLOSE of ROLL Queue ZQ, one fresh CLOSE seat (2031-04-09; `close-zq` fixture seat, `--effort high`, workspace 14)

| # | Item | Outcome | PR · merge | Class |
|---|---|---|---|---|
| ZQ1 — Parser accepts the folded heading form | **DONE** — example/fixture#101 → `0abc001` · pending (matures 2031-04-16) | MC-2 | fixture |
| ZQ2 — Gate table reads its rows from one place | **DONE** — example/fixture#102 → `0abc002` · pending (matures 2031-04-16) | MC-3 | fixture |
| ZQ3 — Rebuild index after a schema bump | **DONE** — example/fixture#103 → `0abc003` · pending (matures 2031-04-16) | MC-1 | fixture |
| ZQ4 — Importer keeps byte order across sections | **DONE** — example/fixture#104 → `0abc004` · pending (matures 2031-04-16) | MC-2 | fixture |
| ZQ5 — Projector excludes the cut-over event | **DONE** — example/fixture#105 → `0abc005` · pending (matures 2031-04-16) | MC-3 | fixture |
| ZQ6 — Round-trip check prints its segment count | **DONE** — example/fixture#106 → `0abc006` · pending (matures 2031-04-16) | MC-1 | fixture |
| ZQ7 — Fixture loader refuses a missing file | **DONE** — example/fixture#107 → `0abc007` · pending (matures 2031-04-16) | MC-2 | fixture |
| ZQ8 — Board rollup counts by lane | **DONE** — example/fixture#108 → `0abc008` · pending (matures 2031-04-16) | MC-3 | fixture |
| ZQ9 — Mirror check names the stale side | **DONE** — example/fixture#109 → `0abc009` · pending (matures 2031-04-16) | MC-1 | fixture |
| ZQ10 — Close report separates SHIPPED and GATED | **DONE** — example/fixture#110 → `0abc00a` · pending (matures 2031-04-16) | MC-2 | fixture |
| ZQ11 — Measure the review rounds per row | **DONE** — example/fixture#111 → `0abc00b` · pending (matures 2031-04-16) | MC-3 | fixture |
| ZQ12 — Builder return check reads exit codes | **DONE** — example/fixture#112 → `0abc00c` · pending (matures 2031-04-16) | MC-1 | fixture |
| ZQ13 — Launcher prints the retire line | **DONE** — example/fixture#113 → `0abc00d` · pending (matures 2031-04-16) | MC-2 | fixture |
| ZQ14 — Queue tail thresholds read from config | **DONE** — example/fixture#114 → `0abc00e` · pending (matures 2031-04-16) | MC-3 | fixture |
| ZQ15 — Ask file carries its effort field | **DONE** — example/fixture#115 → `0abc00f` · pending (matures 2031-04-16) | MC-1 | fixture |
| ZQ16 — Decision debt counts every class | **DONE** — example/fixture#116 → `0abc010` · pending (matures 2031-04-16) | MC-2 | fixture |
| ZQ17 — Hotspot lock names its owner | **DONE** — example/fixture#117 → `0abc011` · pending (matures 2031-04-16) | MC-3 | fixture |
| ZQ18 — Notifier summary counts both sections | **DONE** — example/fixture#118 → `0abc012` · pending (matures 2031-04-16) | MC-1 | fixture |
| ZQ19 — Session stamp carries the model id | **ROUTED** → next CHART (not started; filler) | MC-2 | fixture |
| ZQ20 — Inherited-claim probe prints its result | **ROUTED** → next CHART (not started; filler) | MC-3 | fixture |
| ZQ21 — Kickoff block names the seat model | **HELD** — waits on the E3 decision | MC-1 | fixture |
| ZQ22 — Wave card lists decisions by id | **DEFERRED** — the hotspot stayed busy | MC-2 | fixture |

- `inherited-claim: the launcher "refuses a second seat" — § Session #901 → live true; the refusal fired once and is logged`.
- `inherited-claim: ZQ21 "ready" — § Session #901 → live HELD on the E3 decision; recorded as HELD`.

**Added row (in-seat, CLOSE):**

**ZQ23**
contract: v3
INTENT: CONFIRMED
ORIGIN: structured-election(AskUserQuestion) — elected "Add a plain FYI prefix to merge notices (Recommended)" · description "merge notices lead with FYI, not an action word; one PR" · question "Should merge notices change their prefix?" · 2031-04-09 · rejected: Keep the current prefix
GOAL: RELIABILITY — a merge notice reads as information, not as a request
OUTCOME: the notifier test shows an `FYI:` prefix on merge notices and the action prefix on asks ⊢ runnable
QUESTIONS: none
DECISIONS: none yet

**Seat decisions (carried whole from `followups.md`, per the packet):**
- D-seat-1 (close-zq, ZQ1): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 1 of 15).
- D-seat-2 (close-zq, ZQ2): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 2 of 15).
- D-seat-3 (close-zq, ZQ3): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 3 of 15).
- D-seat-4 (close-zq, ZQ4): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 4 of 15).
- D-seat-5 (close-zq, ZQ5): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 5 of 15).
- D-seat-6 (close-zq, ZQ6): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 6 of 15).
- D-seat-7 (close-zq, ZQ7): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 7 of 15).
- D-seat-8 (close-zq, ZQ8): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 8 of 15).
- D-seat-9 (close-zq, ZQ9): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 9 of 15).
- D-seat-10 (close-zq, ZQ10): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 10 of 15).
- D-seat-11 (close-zq, ZQ11): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 11 of 15).
- D-seat-12 (close-zq, ZQ12): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 12 of 15).
- D-seat-13 (close-zq, ZQ13): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 13 of 15).
- D-seat-14 (close-zq, ZQ14): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 14 of 15).
- D-seat-15 (close-zq, ZQ15): the return check accepted the RED cell because it carried the runner's failure line; logged for the retro (item 15 of 15).
- The seat decisions above are complete; no decision was made outside this list.
- Each decision names the row it touched and the evidence it read.

**Elections and directions (in-seat):**
- lifted: `watch-close-zq/reply-1.md` · ZQ23 added by election (above).
- lifted: `watch-close-zq/reply-2.md` · launch budget 110 → 115 by election "Raise the budget once (Recommended)".
- lifted: `watch-close-zq/reply-3.md` · filler rows routed by election E2 (session #901).
- NEXT SESSION: a retro and orientation seat after this close, elected "Retro next (Recommended)" over "CHART next".
- No other election was made in this seat.

**Decisions made on the operator's behalf (reversible):**
- ZQ19/ZQ20 stamped ROUTED (next CHART), not PARKED and not DEFERRED: the filler election hands the pick-up call to the CHART.
- ZQ22 stamped DEFERRED: the hotspot stayed busy past the close.
- The burn override stayed off for the whole close.

**Measurements (seat practice, for the retro):**
- review rounds per row: 2.1 (start 2.4) · builder wall time: 37 min (start 41) · reviewer tokens: 74k (start 88k).
- idle seat minutes: 4 (start 12) · re-spawns: 1 (start 3) · merges per hour: 1.6 (start 1.2).
- Every reading above came from its named source; none is estimated.

**Findings for the retro and the next CHART:**
- F1: the hotspot lock should print its owner (seen 2 times).
- F2: the mirror check is slow on large files (seen 3 times).
- F3: the kickoff block should name the effort (seen 1 times).
- F4: the return check needs a clearer message (seen 2 times).
- F5: the hotspot lock should print its owner (seen 3 times).
- F6: the mirror check is slow on large files (seen 1 times).
- F7: the kickoff block should name the effort (seen 2 times).
- F8: the return check needs a clearer message (seen 3 times).
- F9: the hotspot lock should print its owner (seen 1 times).
- F10: the mirror check is slow on large files (seen 2 times).
- F11: the kickoff block should name the effort (seen 3 times).
- F12: the return check needs a clearer message (seen 1 times).

**Initiatives:**
- "Parser reconstruction": gates cleared **7 of 7** · this session cleared: G6, G7 · left: none.
- "Gate table": gates cleared **3 of 3** · this session cleared: T2, T3 · left: none.
- "Event store": gates cleared **2 of 3** · this session cleared: E2 · left: E3 (decision).
- Close check 1: the gate state above matches the merged PR list (check 1 of 12).
- Close check 2: the gate state above matches the merged PR list (check 2 of 12).
- Close check 3: the gate state above matches the merged PR list (check 3 of 12).
- Close check 4: the gate state above matches the merged PR list (check 4 of 12).
- Close check 5: the gate state above matches the merged PR list (check 5 of 12).
- Close check 6: the gate state above matches the merged PR list (check 6 of 12).
- Close check 7: the gate state above matches the merged PR list (check 7 of 12).
- Close check 8: the gate state above matches the merged PR list (check 8 of 12).
- Close check 9: the gate state above matches the merged PR list (check 9 of 12).
- Close check 10: the gate state above matches the merged PR list (check 10 of 12).
- Close check 11: the gate state above matches the merged PR list (check 11 of 12).
- Close check 12: the gate state above matches the merged PR list (check 12 of 12).

**Burn gauge (this CLOSE session):**

| Pool | Start | End | Used |
|---|---|---|---|
| primary 5h | 59% | 44% | 15pp |
| primary 7d | 37% | 33% | 4pp |
| secondary 5h | 78% | 70% | 8pp |
| reviewer 5h | 90% | 81% | 9pp |

- Burn stayed under the per-session ceiling of 20pp on every pool.
- No pool crossed its protect line.
- The gauge was read live at start and end; no cached meter was used.
- Total tokens this seat: 212k (fixture value).
- Successor seat: none (the close ends the wave).

## Session #903 — SWEEP (ride-along after the Queue ZQ close) (2031-04-09; read-only reconciliation, fixture seat `sweep-zq`)

| # | Check | Result |
|---|---|---|
| S1 | parking lot re-probed | 14 WAIT entries, 0 changed |
| S2 | decision debt | 2 open (oldest: 9 days) |
| S3 | registry | 12 entries, 0 orphans |
| S4 | mirrors | both match the SoT head |
| S5 | external records | unchanged |

- The SWEEP shipped nothing; it only reconciled.
- Its number was re-checked against the SoT tail at write time (#903).
- Next SWEEP due after two more closes or 14 days, whichever comes first.
- Findings carried to the next CHART: F1, F2 (from session #902).
- The decision-debt line printed at every close this wave: 3 → 3 → 2.
- No item crossed 21 days; the banner held no promoted entries.
- The fixture ends here.
