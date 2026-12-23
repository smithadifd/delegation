---
name: chart-wave
kind: personal
version: 1.15.0
description: >
  Refill a drained delegation queue from latent roadmap work — the OPENING bookend of the
  CHART → ROLL loop, the front half to /session-handoff's back half: a READ-ONLY survey of
  roadmaps, design briefs, the memory index and live gh state; every latent item
  classified AI-able-now / gated-on-Andrew / supervised-one-per-sitting /
  needs-design-first and tagged GROWTH/BAU/RECORDS; rows filed in the ledger with
  row-item.sh file --new; then the AI-able-now-vs-gated split, the growth-share,
  and the paste-ready /orchestrate ROLL kickoff in its report. Never edits
  wrappers, plists, secrets, or any live system. CHART proposes classifications; it never
  certifies a row buildable — that's ROLL's fresh-context lint. NOT for doing the
  delegated work itself (that's /orchestrate's ROLL) and NOT for gardening memory (that's
  memory-gardener). Use when the user says "chart the next wave", "refill the queue", "the
  /orchestrate queue is empty — find more work", "run chart-wave", "survey the roadmaps
  for AI-able work", or at the start of a session that session-handoff flagged as CHART.
---

# Chart Wave

The **opening** bracket on the delegation loop; [`session-handoff`](../session-handoff/SKILL.md) is the closing one. `session-handoff` *rolls the queue that exists* — it reconciles, stamps, and emits the next kickoff, but it does **not** generate new scope. When a wave drains, something has to **refill** it from the wider roadmap set. That is this skill.

Without a front bookend the loop starves: a drained wave reports "no `/orchestrate` queue left," and that reads as *stuck-on-Andrew* when it isn't — the wave only ever captured a *slice* while the roadmaps hold ungated AI-able work nobody scoped into tickets. `chart-wave` closes that gap. The operating model is the delegation-loop standard (`delegation_loop_standard`, inside `<standards>`); this skill is its front bookend.

## What this skill is (and is NOT)

CHART surveys read-only, then files rows through `row-item.sh file --new`
and writes its report after showing the proposed filings.
It writes no wave-SoT, Queue table, kickoff section or registry row.
Every filing is preceded by `pre_seat_lint.py --body-file F --row ID`.
It authors an intent interpretation; ROLL certifies rows in fresh context.
It never gardens memory or mutates a live system. Read the full
[scope and source notes](references/06-scope-and-sources.md).

## Sources

Paths come from the effective config: `defaults.json` next to this skill,
overlaid by `config.json` when that file is present, then by the per-user
override (`~/.claude/skill-config/chart-wave.json`). A path argument may
override the SoT. Resolve through `skills/_lib/harness_root.py`. Read model ids and
pinning live from the model-routing standard. Authoritative rows go to the
ledger; the report carries the kickoff. See [source notes](references/06-scope-and-sources.md).

| Source | Resolved via | Used for |
|---|---|---|
| Wave SoT | `<roadmaps>/wave-current.md` (`sot_path`) | optional historical dedup pages, read-only |
| State ledger | `ledger_survey.py survey` | ready items and existing row identities |
| Calibration SoT | `<roadmaps>/calibration.md` (`calibration_sot`) | live, read-only mode, tiers, outcomes, audience and ratification date |
| Meter board | `~/claude-toolkit/scripts/lanes/meter_board.py` | live primary-pool runway and posture verdict; read-only |
| Roadmaps | `<roadmaps>/*.md` (`roadmaps_glob`) | latent work; exclude unratified `sharpen-*.md` |
| Design briefs | `<roadmaps>/<each design_briefs entry>.md` (`design_briefs`; empty by default) | buildable slices and open questions |
| Memory index + topics | `harness_root.memory_index` + topic files | parked and pending threads; read-only |
| Bespoke topic files — safety net ONLY | `<topics>/*.md` minus `README.md`/`TEMPLATE.md` (`topics_glob`) | disposition leak WARN only; never a Queue source |
| Live state | `gh` (PRs/issues/runs), `git` | dedup against merges and open work |
| Model-routing standard | `<standards>/model-routing.md` (`model_routing_standard`) | normative model ids and pins |
| Delegation-loop standard | `<standards>/delegation-loop.md` (`delegation_loop_standard`) | intent, elicitation, operating model |
| Ratified sharpening briefs | `<roadmaps>/sharpen-<slug>-<date>.md` | requirements only after valid RATIFIED stamp |
| Sharpening briefs that are NOT ratified — the exclusion | unratified `<roadmaps>/sharpen-*.md` | exclude from agents and ORIGIN; report pending ratification |
| Trust-ladder standard | `<standards>/trust-ladder.md` by ordered search (core) (`trust_ladder_standard`) | classes |
| Trust grants | `<standards>/trust-grants.md` by ordered search (instance) (`trust_grants_standard`) | rungs, grants |
| Growth standard | `<roadmaps>/growth.md` (`growth_standard`) | goal growth verdict |
| Report | `report_dir` `/<date>.md` | dry-run report write target |

## Read this first: how to load this skill

This file holds the flow, decisions, and safety rails. Read a chapter when its
linked step needs the detail; do not load all chapters at birth. The numbered
`references/NN-*.md` files retain the complete pre-split rules and examples.
The source table above is the declared read set. Only row filings and the
report are written; all surveyed sources remain read-only.

## Ceremony & merge-class (the Queue-row contract)

At step 4 use [ceremony and merge-class](references/00-ceremony-and-merge-class.md).
Keep six Queue columns. Every ungated row starts its `Constraints / gate` cell
with `**light** (MC-N` or `**full** (MC-N`, records `Probe:`, and ends with one
`TAG: GROWTH|BAU|RECORDS` and its why.
Split live-apply work from PR-only work; never put MC-4 in the Queue.
Decompose Size L rows, mark their `SPLIT:` boundary, and charter a seam first
where sub-rows would collide on a file.

## Intent contracts (the v3 layer — `contract: v3`)

Read [intent contracts](references/01-intent-contracts.md) at steps 3–4.
Rows use six required keys in contract-chapter order. Accepted ADR follow-ups
add `adr: <id>` / `follow_up: <name>` after `ORIGIN`, copied from source.
CHART proposes classification; ROLL certifies it with fresh context. An
`UNRESOLVED` row remains in the Queue but cannot spawn.

### The block

See [the contract chapter](references/01-intent-contracts.md) for the full
ORIGIN grammar and terminal DECISIONS states.

ORIGIN: verbatim-Andrew "<quote>" (ref) | structured-election(<instrument>) <five-field record> | AI-inferred(from <what>) | AI-invented | sharpen-transcript <five-field record>

### INTENT — classified from observable triggers, not vibes

Apply the [trigger and lineage rules](references/01-intent-contracts.md). An
unanswered question or AI-authored artifact cannot confirm intent.
An accepted ADR's follow-up list is confirmed origin; write the pair.
`ORIGIN` prose alone is not.

### GOAL — and where the growth verdict does and doesn't apply

Use [the goal rules](references/01-intent-contracts.md); apply the growth
verdict only to `GOAL: GROWTH`.

### Where `UNRESOLVED` rows live

Keep them in the Queue with blocking questions; see [the contract chapter](references/01-intent-contracts.md).

## Elicitation demarcation (classify every question BEFORE batching it)

At steps 3 and 5, use [elicitation demarcation](references/02-elicitation-demarcation.md).
ELECTION questions with bounded options enter one CHART-close batch. A need
whose requirements are not yet articulated routes to sharpening; never invent
options to turn that need into an election. Print the routing split.

## Calibration binding (mode · tiers · ranked outcomes · the `TAG:` axis)

At step 0, read [calibration binding](references/03-calibration-binding.md).
Read the calibration live and print its state before any survey; bind all
four fields and a valid ratification date, or bind none. It is never a write
target. Every row still gets exactly one `TAG:` with a one-line why.

### What binds — and only while it binds

See [the binding rule](references/03-calibration-binding.md).

### The four states — resolve this FIRST, print the verdict always

Print RATIFIED-fresh-and-complete, STALE, unratified, or unusable; see
[the state rule](references/03-calibration-binding.md).

### The calibration print (mandatory in every state, including the clean one)

Use [the exact print forms](references/03-calibration-binding.md).

### Fallback = the pre-calibration behavior, plus a flag

On a nonbinding state, use [the fallback](references/03-calibration-binding.md).

### Row tags — `GROWTH` | `BAU` | `RECORDS`

See [row-tag definitions](references/03-calibration-binding.md).

### Growth-share in the gate-split

Print an honest growth-share in every state; see
[the gauge rule](references/03-calibration-binding.md).

## LEAN posture (meter-board runway — printed at session open, before the survey)

At step 1, use [LEAN posture](references/04-lean-posture.md). Run the meter
board and print its LEAN, NORMAL, or UNAVAILABLE line before step 2.
LEAN changes the survey shape and initial budget as defined there.

### The trigger

Read [trigger inputs and failure states](references/04-lean-posture.md).

### The print — mandatory every run: LEAN, NORMAL, or UNAVAILABLE

Use [the exact print form](references/04-lean-posture.md).

### Under LEAN — the session's named defaults

Use [the named defaults](references/04-lean-posture.md).

## Active-waves registry (the multi-wave layer — `## 0` of the PRIMARY SoT)

The [legacy registry rules](references/05-active-waves-registry.md) are historical,
not a read or write step. Report the registry delta on every run without
opening the registry. Atomic `file --new` filing prevents double-charting.

## Flow

**Declared-start interview — BINDING, before step 0 (main-wave kickoff
only).** Ask Andrew wide/deep/bespoke/new when he initiates a main wave;
sharpen an unarticulated need before CHART. Cadenced Ready-board triage is
mechanical and needs no kickoff interview. Apply the director protocol to
front-loaded elections. Re-verify load-bearing inherited claims older than
48h, treating unstamped claims as stale; print mismatches before acting.
Read the full [flow entrance](references/10-step-0-calibration.md) and the
[CHART brief template](references/08-chart-brief.md).

### 0. Read the ratified calibration (CHART open — before the survey)

**Seat-confirmation print — mandatory, before any other work (seam fix b).**
Print the resolved model id and exact context variant. Read calibration live,
resolve all fields and ratification date, then print the state before a single
sub-agent is spawned. Use [step 0](references/10-step-0-calibration.md) and
[calibration rules](references/03-calibration-binding.md).

### 1. Locate the wave-SoT and the prior wave

Read available prior ledgers as historical dedup evidence; the current row
set comes from the ledger. Read director replies, the mirror-gap scan,
the un-stamped-merge probe, live meter board and board rollup. Do not read
the Active-waves registry; print its delta in the report.
Use [step 1](references/11-step-1-locate-sot.md) for historical read details
and [LEAN](references/04-lean-posture.md) for posture.

### 2. Fan out the READ-ONLY survey (one pinned sub-agent per cluster)

Keep all file-reading OUT of the main context in NORMAL posture. Use
read-only survey agents, **model pinned Sonnet**; an unpinned Agent inherits
the session model. Respect the
[seat-read delegation contract](../orchestrate/references/seat-read-delegation.md).
The five clusters in [step 2](references/12-step-2-survey.md) are:

- **(a) Core roadmaps** — growth / agentic-maturity / harness-vNext / fleet.
- **(b) Incubation / portfolio / dx-machine / retrofit-*** — pre-ticket work.
- **(c) Design briefs** — buildable slices and open design questions.
- **(d) Memory index + topic files** — parked and pending threads.
- **(e) Live `gh` state across repos** — open PRs, issues, recent merges.

Brief agents on binding calibration and exclude unratified sharpening briefs
from roadmap survey at the source. Return ticket-shaped lines, not file dumps.

### 3. Synthesize (the MAIN LOOP's job — never an agent's)

This is the judgment step; do it yourself. Classify exactly one bucket,
dedup, apply the two-outlet rollup rule, resolve intent/goal/tag, and
run the pre-flight probe (≤30s per candidate). thirty seconds of probe is
cheaper than one no-op agent. Use [step 3](references/13-step-3-synthesize.md)
and its linked contract, calibration, and elicitation chapters.

### 4. File fresh rows in the ledger

Prepare each row's body with its contract and DESIGN blocks byte for byte.
Lint it with `--body-file`, then file it with one `row-item.sh file --new`.
Print the gate split, budget, stop condition and registry delta in the report.
Use [step 4](references/14-step-4-write-queue.md) and
[ceremony](references/00-ceremony-and-merge-class.md).

### 5. Batch the CHART-close interview (the elicitation gate)

Batch BLOCKING ELECTION questions once; never ask mid-survey, never scatter
one-off questions across the fan-out. Route SHARPEN questions to a separate
requirements session. Use [step 5](references/15-step-5-interview.md) and
[elicitation rules](references/02-elicitation-demarcation.md).

### 6. Emit the ROLL kickoff (the self-feeding deliverable)

Emit the paste-ready kickoff using live model-routing ids and the gate split.
Use [step 6](references/16-step-6-kickoff.md).

### 7. Write-back (dry-run FIRST)

Show proposed filings first; under explicit write, step 4 files the rows.
Step 7 writes only the report: [write-back](references/17-step-7-write-back.md).

## When to run this (the CHART-vs-ROLL branch)

Do **not** run it when the wave still has ungated items. Use
[the branch rule](references/90-when-to-run-and-model-selection.md).

## Model-selection for the emitted kickoff (ids come from the standard)

Use [the live model-selection rule](references/90-when-to-run-and-model-selection.md).

## Safety rails (non-negotiable)

Read [all safety rails](references/91-safety-rails.md) before filing.
Read-only until explicit write; only ledger row filings and the report are written.
Never mutate calibration, wrappers, plists, secrets, code, deploys, or live systems.
ROLL alone certifies buildability. Malformed contracts never silently pass.

- **Skip room instances.** Never read `~/rooms` or anything under it, nor any `~/.claude/projects` dir for it (the encoded home plus `-rooms` or `-rooms-<name>`).

## Gotchas

Review [gotchas](references/92-gotchas.md) at the relevant step. In
particular, preserve six Queue columns, keep each contract field on one line,
and treat `\|` as a literal parser hazard in a cell.

## Files

The [file map](references/93-files.md) lists every configured source and
write target.
