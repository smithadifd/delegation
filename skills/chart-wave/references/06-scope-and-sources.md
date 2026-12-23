## What this skill is (and is NOT)

- It is a **docs/reporting skill.** Survey read-only, then file each approved row through one `row-item.sh file --new` call. The report under `report_dir` carries the gate split, wave budget and stop condition, kickoff and registry delta. No Queue table, kickoff section or registry row is written.
- It **NEVER** edits a wrapper, plist, launchd job, scheduler, secret, `inventory/automations.md`, **the calibration SoT** (`calibration.md` is read live and never stamped, corrected or refreshed by this skill — § Calibration binding), or any repo's code; it never runs a deploy, `git push`, `gh pr create/merge`, or any machine-mutating command. It *scopes* work; *doing* the work is the ROLL session's `/orchestrate` job.
- It does **not** garden memory. It *reads* the memory index (and topic files) for latent threads; rewriting memory is `memory-gardener`'s job.
- **Read-only until explicit write.** Show proposed filings first; apply them only under `--write`. The report is the only markdown output.
- **It AUTHORS an interpretation of Andrew's intent; it never CERTIFIES one as buildable.** That is v3's root-cause fix (`standards/delegation-loop.md` § v3, the drowned-question autopsy): the session that writes the classification is never the session that clears it for a builder. chart-wave proposes `INTENT`, asks its `BLOCKING` questions, and stops. Certification is ROLL's job — a fresh-context, fail-closed pre-spawn lint that re-derives the classification from the contract and refuses to spawn on `UNRESOLVED` or on disagreement. Nothing this skill emits should read as "safe to build," only as "here is the honest classification and its evidence" (§ Intent contracts).

## Sources

Paths come from the effective config (override the SoT with a path arg);
expand `~`. The effective config is `defaults.json` next to this skill,
overlaid by `config.json` when that file is present, then by the per-user
override; a key set in a higher layer wins per field. Every path below
resolves through
`skills/_lib/harness_root.py` (CS2, D1): `harness_root` names the root (env
`HARNESS_ROOT` > the effective config's `harness_root.root` > the resolver's own
documented default, unset for a fresh checkout), with
`roadmaps`/`standards`/`topics` each overridable in config too, and every
bare filename/glob below is joined onto its subkey via
`resolve_relative()`. `trust_ladder_standard` and `trust_grants_standard`
take `resolve_standard()` instead (instance, then core; refused when in
neither, or in both without an override). **Never hardcode model ids or the pinning policy** —
read them live from the model-routing standard.

| Source | Resolved via | Used for |
|---|---|---|
| Wave SoT | `<roadmaps>/wave-current.md` (`sot_path`; path arg may redirect historical reads) | optional historical dedup pages, read-only |
| State ledger | `row-item.sh file --new` | authoritative row filing; one immutable intent wins |
| Calibration SoT | `<roadmaps>/calibration.md` (`calibration_sot`) | NORMATIVE portfolio priorities — the period's declared mode + band, the ratified tier table, the ranked outcomes, the audience grid. Read **live at CHART open** (Flow step 0); binds only while RATIFIED, un-stale, and fully parseable — all four fields **plus the ratification date** (§ Calibration binding). Read-only — never a write target |
| Meter board | `~/claude-toolkit/scripts/lanes/meter_board.py` (fixed path — `session-handoff`'s live combined pool snapshot) | run at Flow step 1 with no posture-specific flags; paste the complete output once and read its `Posture (meter board):` line. The primary Claude pool's binding 5h/7d window resolves LEAN or NORMAL; unavailable or malformed primary data resolves UNAVAILABLE (§ LEAN posture). Read-only |
| Roadmaps | `<roadmaps>/*.md` (`roadmaps_glob`) **minus every `sharpen-*.md` without a valid RATIFIED stamp** (next row) | latent ticket-shaped work (growth, agentic-maturity, harness-vNext, incubation, portfolio, dx-machine, fleet, retrofit-\*) |
| Design briefs | `<roadmaps>/<each design_briefs entry>.md` (`design_briefs`; empty by default, and any new brief) | first buildable slices vs still-open design questions |
| Memory index + topics | `harness_root.memory_index` + topic files | parked/owed/pending threads not captured as tickets (read-only) |
| Bespoke topic files — safety net ONLY | `<topics>/*.md` minus `README.md`/`TEMPLATE.md` (`topics_glob`) | NOT a work source: the promote-or-park convention (`topics/README.md`, ratified 2026-08-31) keeps parked items invisible to CHART **by design**, and a `PARKED` stamp is always honored. Scanned for exactly one thing — leak detection: a Close-ledger row whose emitted item carries NO disposition (neither a landed roadmaps line nor a dated PARKED stamp) becomes a **WARN in the report**, never a queue candidate (read-only) |
| Live state | `gh` (PRs/issues/runs), `git` | ground truth for dedup — what's already merged/open |
| State-ledger survey | `ledger_survey.py survey` (`LEDGER_DB` / `--db`) | ready items with current specs; read-only, no roadmap block required |
| Model-routing standard | `<standards>/model-routing.md` (`model_routing_standard`) | NORMATIVE model ids + pinning policy the kickoff cites (read-only) |
| Delegation-loop standard | `<standards>/delegation-loop.md` (`delegation_loop_standard`) | the operating model this skill implements, including § v3's intent-contract layer **and § *Elicitation demarcation — ELECTION vs SHARPEN*, the normative routing rule Flow step 5's classification gate implements** (read-only) |
| Ratified sharpening briefs | `<roadmaps>/sharpen-<slug>-<date>.md` (inside `roadmaps_glob`) | requirements material for rows a prior session routed to a sharpening session — must-dos, success criteria in Andrew's words, non-goals. **Survey material ONLY when its stamp passes the four-part authority check** (`sharpen` SKILL.md § Ratification: exactly one `**STATUS:` line · `RATIFIED <YYYY-MM-DD>` prefix · date not later than today · a non-empty, non-template payload). Read-only |
| **Sharpening briefs that are NOT ratified** — the exclusion | any `<roadmaps>/sharpen-*.md` failing that check (DRAFT, malformed stamp, future date, unfilled template) | **Nothing. Excluded from the survey at the source.** Not `ORIGIN`, not a candidate seed, not a "source" cell, not context briefed into a survey agent. The glob is generic and would otherwise sweep an in-flight draft into a Queue as ordinary roadmap material, which is the ratification gate bypassed one step upstream of where it is enforced. Its only legal appearance is **one line in the Gated-on-Andrew bucket** — `draft brief awaiting ratification` with its path and date — so it is visibly pending rather than silently consumed (§ Elicitation demarcation) |
| Trust-ladder standard | `<standards>/trust-ladder.md`, found by the ordered standards search (core) (`trust_ladder_standard`) | classes: NORMATIVE `/orchestrate` merge classes MC-0..MC-4 (§ 4) that the ceremony tag maps to (read-only) |
| Trust-grants standard | `<standards>/trust-grants.md`, found by the ordered standards search (instance) (`trust_grants_standard`) | this setup's rungs and grants: who merges at each rung (read-only) |
| Growth standard | `<roadmaps>/growth.md` (`growth_standard`) | NORMATIVE (a)/(b)/(c) decision rule a `GOAL: GROWTH` row's one-line why must cite (§1; read-only) |
| Report | `report_dir` (fixed, outside `harness_root`'s scope — a `~/.claude/logs/` path) `/<date>.md` | the dry-run's write target |
