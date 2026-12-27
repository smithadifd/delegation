## Files

| Path | What |
|---|---|
| `skills/chart-wave/SKILL.md` | this playbook |
| `skills/chart-wave/defaults.json` | the neutral base of the effective config: `harness_root` (CS2, D1) + wave-SoT / roadmaps-glob / model-routing / report keys, with no private value |
| `skills/chart-wave/config.json` | optional, private: overlays `defaults.json` when present, but `mirror_gap.py` does not read it; the notes on each key live here. The skill runs without it |
| `skills/chart-wave/ledger_survey.py` | read-only `survey`: ready items with current specs beside roadmap candidates |
| `scripts/row-item.sh` | `file --new` atomically owns the row's spec and relationships |
| `<roadmaps>/wave-current.md` (`sot_path`) | optional historical dedup evidence, read-only; no registry access |
| `<roadmaps>/calibration.md` (`calibration_sot`) | the calibration SoT: normative mode + band, ratified tiers, ranked outcomes, audience grid; § 2 is the CALIBRATE spec incl. the staleness/authority semantics. Read live at CHART open — **read-only, never written by this skill** |
| `<roadmaps>/last-stretch.md` | wave 1 / frozen history (the older #14–#17 ledgers, read-only if a deeper dedup check is needed) |
| `<standards>/delegation-loop.md` (`delegation_loop_standard`) | the operating model this skill's front bookend implements, incl. § v3 intent contracts **and § *Elicitation demarcation — ELECTION vs SHARPEN*** (read-only) |
| `.skills-upstream/skills/sharpen/SKILL.md` (`sharpen` comes from the pinned skills upstream, `skills-upstream.pin`; the plain install links it at `~/.claude/skills/sharpen`) | the SHARPEN-class instrument this skill routes to — the conversational session whose ratified mini-brief later becomes a row's `ORIGIN` ref |
| `<roadmaps>/sharpen-<slug>-<date>.md` | a sharpening session's mini-brief; charter material only once `STATUS: RATIFIED <date>` is stamped (read-only) |
| `<standards>/trust-ladder.md` (`trust_ladder_standard`) | classes (core): normative `/orchestrate` merge classes MC-0..MC-4 (§ 4) the ceremony tag maps to (read-only) |
| `<standards>/trust-grants.md` (`trust_grants_standard`) | this setup's rungs and grants (instance) (read-only) |
| `<standards>/model-routing.md` (`model_routing_standard`) | normative model ids + pinning policy (read-only) |
| `<roadmaps>/growth.md` (`growth_standard`) | normative (a)/(b)/(c) decision rule (§1) for `GOAL: GROWTH` rows (read-only) |
| `harness_root.memory_index` | latent parked threads, read-only |
| `report_dir` (fixed, outside `harness_root`)`/<date>.md` | the dry-run report (only write target until `--write`) |

## Config keys

The effective config is `defaults.json`, overlaid by `config.json` when present, then by the per-user override `~/.claude/skill-config/chart-wave.json`; each key resolves per field, the highest layer that sets it winning. `defaults.json` sets no `harness_root` value: the root is required and comes from `HARNESS_ROOT` or `harness_root.root` in the override, and with neither set the resolver refuses by name (`HarnessRootAbsent`, exit 2 for `mirror_gap.py`). A missing or malformed `defaults.json` is a broken install and refuses as `chart_wave_defaults_unreadable: <path>`.

`mirror_gap.py` reads only `defaults.json` and the per-user override, never `config.json`. A mirror directory meant for that script goes in the override. An override that is present but broken exits 2 and names its path.

- `sot_path`, `calibration_sot`, `roadmaps_glob`, `design_briefs`, `topics_glob`, `growth_standard`: bare names or globs under `<roadmaps>` (`topics_glob` under `<topics>`). `sot_path` is the rolling delegation SoT the skill reads and writes a fresh Queue into; override it with a path arg, never hardcode the name in skill logic. `design_briefs` lists the read-only survey targets and is empty by default.
- `calibration_sot`: the normative portfolio-priority declaration, read live at CHART open (§ Calibration binding) and never written by this skill. It binds only while ratified and un-stale; staleness comes from the file's own STALE stamp, not from a config key.
- `model_routing_standard`, `delegation_loop_standard`: bare names under `<standards>`; the skill reads model ids and pinning live from the standard and never hardcodes them. `trust_ladder_standard`, `trust_grants_standard`: resolved by `resolve_standard` (instance first, then core; refused when in neither, or in both without an override).
- `report_dir`: where the dry-run report is written.
- `sot_commit`: when true, `--write` lands the SoT (a `docs:` commit and push, ADR 0020). `defaults.json` sets false so a clean machine never commits without opting in.
- `handoff_mirror_path` is read only; session-handoff owns its write contract. The packaged close-paths-meter declaration supplies the fallback when `harness_root.delivery` names no mirror directory.
