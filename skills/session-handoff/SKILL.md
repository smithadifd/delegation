---
name: session-handoff
kind: personal
version: 2.1.0
description: >
  Run the closing ritual of a delegation session — the stamp-and-handoff half of
  /orchestrate, the back bookend to chart-wave's front. At the end of an Opus /orchestrate
  run or a Fable judgment-only session: reconcile what the delegation SoT CLAIMS against
  live gh/CI state, stamp a dated session-ledger of per-item outcomes with each item's
  merge-class, render an Andrew-facing HANDOFF layer (a NEEDS-YOU banner, a plain-English
  "what shipped + why it matters" per item, a decisions-made-on-your-behalf digest, a
  regenerated wave-card artifact), then analyze the road ahead — gates cleared, new
  top-of-queue, decision-debt (count + oldest, items over 21 days promoted into the
  banner), the declared-vs-actual growth-share gauge, calibration-due triggers, whether a
  parking-lot SWEEP is due — and emit a paste-ready NEXT-SESSION kickoff (CHART, ROLL, or
  SWEEP). Report/dry-run FIRST; `--write` performs the write-back. Writes the
  ledger row state and stage-1/final stamp files — NEVER a wrapper, plist, job, secret or deploy.
  Use when the user says "close out this session", "stamp the handoff", "wrap up and hand off", "write the next-session
  kickoff", "do the end-of-session ritual", "session handoff", or at the natural end
  of an /orchestrate queue run.
---

# Session Handoff

The closing bookend of the CHART → ROLL loop ([`chart-wave`](../chart-wave/SKILL.md)
is the front one, [`orchestrate`](../orchestrate/SKILL.md) the middle). It stamps
what a delegation session did, reconciles the SoT against live `gh`/CI, renders the
Andrew-facing HANDOFF layer and emits the next session's kickoff — CHART, ROLL or
SWEEP. Report-first; `--write` performs the ledger and stamp writes. Durable
products are the stage-1/final stamps, report, kickoff file, wave-card and
`needs-you.md` — never a SoT edit, push or merge.
The full scope statement, including what it is NOT, is
`references/00-intro-and-scope.md`.

## Read this first: how to load this skill

**This file is the table of contents. The procedure lives in `references/`, one
chapter per step, and a chapter is read only when the close reaches it:**

```sh
sed -n '1,$p' skills/session-handoff/references/<chapter>.md
```

Never `cat` the directory and never read steps ahead. This is a rule with a
measured failure behind it, not a style preference. On 2026-09-21 (ROLL DE-8)
the pre-split body was 427 KB and arrived as **158,297 tokens
in one `Skill` call** (178,297 → 336,594), 68% past a 200k STOP with nothing
executed. A fresh seat is born at 55–58k, so no STANDARD seat could load that body
at all, worked or fresh; DE-7 and DE-8 both failed the in-seat close for exactly
this reason and closed by hand-written packet instead. Consequences:

- **A full close defaults to one fresh CLOSE process.** Launch it with
  `scripts/session-launch.sh close <ITEM>` for the first worked row in the
  packet. Pass `--harness claude --model <model> --name <name>`, optional
  `--effort <effort>`, and absolute paths for
  `--brief <packet> --scratch <shared scratch> --worktree <repo>:<dir>`.
  With no launcher registered, the command records the close as owed in
  `LEDGER_DB` (an absolute path to the existing ledger) and prints a line
  for the person to run. For an empty worked list use
  `scripts/session-launch.sh close --no-worked-rows` with the same options:
  the close still launches or prints, with no item to record or clear.
  The fresh process owns flow entrance, every
  step, the one canonical ledger heading, all write-back rails, continuation
  publication, and its own delivery. It runs `/session-handoff --write` from
  the supplied packet and scratch paths. It does not use WRAP/STOP succession.
- **Budget the selected shape.** The chapters total ~416 KB. The default CLOSE
  process reads each chapter only when it reaches that step. Explicit no-ops stay
  recorded. A fixture proves mechanics; only a measured live close proves context
  acceptance.
- **Reading order is fixed and the file names sort into it**: `00-`…`04-` before
  the flow, `10-`…`31-` the steps in order, and `90-`…`93-` the appendices.
  `python3 headless_close.py lint skills/session-handoff` lints the whole corpus
  in that order; pointing it at a single file still works.

## What it is (and is not) — `references/00-intro-and-scope.md`, 7.6 KB

- A docs/reporting skill. `--write` exclusively creates a validated stage-1
  stamp and kickoff file under `report_dir`; delivery finalizes the stamp.
  Row outcomes go through `row-item.sh close|link-pr|block`, maturation through
  a keyed `matured` note, and `session.closed` names the final stamp.
  The report, wave-card and NEEDS-YOU scratchpad remain reporting surfaces.
  No wave-SoT, Queue table, registry row or contract backfill is written.
- It NEVER edits a wrapper, plist, launchd job, scheduler, secret or
  `inventory/automations.md`, and never runs a deploy, `git push` or `gh pr merge`.
  Live-automation work it surfaces goes in the ledger as HELD/BLOCKED.
- It reads memory and never gardens it; it closes delegation sessions, and a LITE
  bespoke session closes through `/topic`, not here.
- Report-first: show the report and proposed ledger/stamp writes, then stop;
  `--write` (alias `--apply`) performs them only after the proposal is shown.
  Step 7 retains its bounded post-close reporting exemption.
  No named root → refuse with the path CLI's one-line fix and write
  nothing.

## Sources — `references/01-sources.md`, 12.7 KB

Every root-scoped path (`<standards>`, `<roadmaps>`, `<decisions>`, `<topics>`, the
SoT, `needs-you.md`, the calibration SoT, the memory index) comes from one
`python3 harness_paths.py` print resolved through config `harness_root` — never a
literal, never memory. Read this chapter at step 1.

## Mode: headless vs interactive — `references/02-headless-mode.md`, 9.6 KB

Detected once at flow entrance by `headless_close.py detect`, using the shared
`skills/_lib/terminal_markers.py` reader: a non-empty `TERM_PROGRAM` or any
environment name starting with an effective prefix means interactive. Built-in
prefixes remain enabled; optional `terminal-markers.json` only adds prefixes.
Refusals stop the close. Headless changes exactly two things: the close never
elicits (each of the seven registered sites takes its documented arm — S2/S3 park,
the other five are references with no call site) and `--write` is implied. The push
step stops and reports while BX10 is unmerged, and the report separates SHIPPED,
GATED and DELIVERED (CQ6, CT5). **The close-ask rule
(`references/03-close-ask-rule.md`, 2.4 KB) holds in every mode:** after the
escalation review a close never elicits; it takes the default and writes a
NEEDS-YOU entry.

Under the launcher envelope, the headless close also applies the three
documented destination no-ops in `references/02-headless-mode.md` and routes
the local wake-up report to the supplied scratch directory.

## Steps, chapter by chapter

Before step 1 read `references/04-flow-entrance.md` (2.2 KB): the BINDING
inherited-claim pre-check (re-verify every load-bearing kickoff claim older than
48h and print `inherited-claim:` lines) and the ride-along SWEEP spawn on a
wave-closing close. The "skip when" column is the chapter's own stated no-op
condition; when unsure, read the chapter.

After `references/04-flow-entrance.md`, read the remaining chapters one at a
time in the table order. Steps 0, 8, 9 and 10 were removed from the close;
the SWEEP-trigger evaluation was removed with step 4's former trigger
subsection. Remaining step numbers are intentionally unchanged so external
references do not drift.

| Step | Owner | Chapter | KB | What it does | Skip when |
|---|---|---|---|---|---|
| 1 | CLOSE | `11-step-01-locate-sot.md` | 10.1 | resolve the SoT; page `## 0`, current Queue and newest Session through `sot_rows.py`; refuse with the one-line fix when no root is named; the Active-waves registry home | never |
| 2 | CLOSE | `12-step-02-live-ground-truth.md` | 1.4 | `gh` recon of open PRs, CI and merges; live state beats the doc | never |
| 2a | CLOSE | `13-step-02a-mature-pending-merges.md` | 1.4 | record due maturation as a keyed ledger note | no pending rows |
| 2b | CLOSE | `14-step-02b-decisions-terminality.md` | 12.3 | audit DONE rows' ledger decision receipts with `decisions-show`; verify PR-less stamps; report waived rows | no worked rows |
| 2c | CLOSE | `15-step-02c-backfill-contracts.md` | 14.1 | historical reference only: no close-time backfill; chart files the spec | always |
| 2e | CLOSE | `17-step-02e-draft-pr-review-gate.md` | 5.7 | DONE requires a draft PR with a completed review (NY-29a); `draft_review_gate.py` | no PRs this session |
| 3 | CLOSE | `18-step-03-stamp-ledger.md` | 8.3 | the one canonical session-ledger stamp: per-row merge class and outcome; the cross-stamp rule | never |
| 3a | CLOSE | `19-step-03a-director-elections.md` | 0.7 | lift every director `reply-N.md` into the stamp as `lifted:` or `skipped:` | no director channel |
| 3b | CLOSE | `20-step-03b-andrew-facing-layer.md` | 36.8 | NEEDS-YOU banner (open) → HANDOFF projection → wave-card | never |
| 3c | CLOSE | `21-step-03c-governance-mirror.md` | 2.5 | FLAG-OFF mirror of an adjudication/freeze to `serotine.gov.v1` | flag off (default) |
| 4 | CLOSE | `22-step-04-look-ahead.md` | 23.0 | gates cleared, new top-of-queue, decision debt, the growth-share gauge and calibration due | never |
| 5 | CLOSE | `23-step-05-next-session-kickoff.md` | 32.4 | the paste-ready NEXT-SESSION kickoff (CHART / ROLL / SWEEP); the MODEL line names the context variant and the default one-process close | never |
| 5b | CLOSE | `24-step-05b-needs-you-close.md` | 3.9 | the same banner restated as the last thing printed | never |
| 6 | CLOSE | `25-step-06-write-back.md` | 70.7 | create stage-1 and kickoff files, finalize delivery and record ledger events | never |
| 6a | CLOSE | `26-step-06a-wake-up-report.md` | 5.9 | the close hands its report to `question_socket` via `wakeup_report.py`; mints nothing | no declared adapter |
| 6b | CLOSE | `27-step-06b-ticket-lifecycle.md` | 6.1 | Notion comment and Lane flip via `ticket_lifecycle.py` | no ticketed rows |
| 7 | CLOSE | `28-step-07-post-close-addendum.md` | 18.4 | the self-reporting refresh after a post-close state change | no post-close change |

## The efficiency line

Step 6's `delivery.py --scratch <dir> [--items <items.json>]` prints one
`efficiency:` line after the `delivery:` line and lands
`<date>-<sot>-session<N>-efficiency.md` beside the ledger
(`efficiency_line.py`, `references/25-step-06-write-back.md`): lane launches
and weighted tokens per merged row by model family, rounds-to-APPROVE by the
row's final builder family, the orchestrator's last recorded context and the
pool meter first to last. It reads `spawns.tsv`, the lane event streams, the
review receipts, `context.tsv`, `lane-picks.jsonl` and the step 3b items
JSON. Families come from exact model ids in the shared model registry, with
validated pool configuration and a required registry baseline. Only observed
families print, alphabetically with unknown ids under `other` last. Absent
session evidence prints `n/a`, never zero; invalid configuration skips only the
efficiency receipt with `EfficiencyFamilyRegistryError`, never the close.
It routes and gates nothing. The close report carries the printed line as is;
the ROLL no longer recounts these by hand. After it, the same call prints one `waste:`
line from `scripts/waste-audit.py --scope seat` (gate firings that could not
change what merged) and lands `<date>-<sot>-session<N>-waste.md`; a failure
prints `waste: unavailable (<reason>)` and never blocks the close.

## Removed close steps

Steps 0, 8, 9 and 10, their chapter files and close-path invocations are
removed. The SWEEP-trigger evaluation is also removed.

## Safety rails (non-negotiable) — `references/91-safety-rails.md`, 25.7 KB

The chapter carries the reasoning; this is the list, with the script that enforces
each rail where one exists. Docs/reporting plus the scoped write rails ·
529/429 overload failures retry once with a pause and every other error return
surfaces in the report, branch-specific · report-first, `--write` only after the
diff · no SoT edits; stage-1 then final stamp, ledger row state and registry delta
reporting only · question sinks are READ-ONLY · the wake-up report mints nothing and
sends through the declared adapter only · live state overrides the doc · provider-honest model ids from
the standard · supervised and Andrew-only work is surfaced with a date, never
scheduled · memory is read, not gardened · the Andrew-facing layer is report-only ·
the decisions digest is ledger-receipt-sourced only · receipt terminality is checked at
every close · the NEEDS-YOU banner is mandatory at OPEN and CLOSE, and the scratchpad
is APPEND-ONLY with `key:` dedup across the whole file (`origin_write_rail.py`,
`registry_write_rail.py`, `stamp_first_rail.py`, `primary_clean_rail.py`,
`close_ask_rail.py`, `close_records_rail.py`, `initiative_gate_rail.py`,
`pr_count_autodiff.py`) · ELECTION vs SHARPEN is classified before any
close-time question and a SHARPEN-class ask is
never posed · scheduling a session decides nothing, only a RATIFIED brief does · no
new session type or vocabulary · the calibration SoT is READ-ONLY and the gauge
widens nothing (`calibration_line_rail.py`) · the gauge measures declared-vs-actual
and prints the list · one outstanding checkpoint, one reminder, one escalation,
derived · the decision-debt line is mandatory at every close.

## Appendices

- `references/90-model-selection.md` (9.2 KB) — which model the kickoff names,
  three branches; ids come from `<standards>/model-routing.md`.
- `references/92-gotchas.md` (18.2 KB) — read when something looks off; every
  entry names the incident it prevents.
- `references/93-files.md` (29.2 KB) — every script in this directory and what it
  enforces; the mechanical rails named above are defined there.
- `references/contract-v3-fields.md`, `references/merge-classes.md`,
  `references/ledger-formats.md` — the read-side formats steps 2b, 3 and 3b use.

## Lessons go to rails, not into this skill

A retro finding becomes, in this order of preference, a script rail with a test, a
linter check, or a memory note — never a paragraph appended to a chapter. The
chapters above already exceed the standard's 15 KB body line (foundry
`standards/portable-core.md` § Harness layer budgets), the deletion pass (charter
row DF9-b) exists to shrink them, and foundry's `check-standards.sh` now reports a
skill body over 100 KB as a GAP so this file cannot grow back into the incident it
records.
