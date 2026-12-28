## Sources

Paths come from `config.json` next to this skill (override the SoT with a path
arg); expand `~`. Every root-scoped path below resolves through
`skills/_lib/harness_root.py` (CS2, D1): `harness_root` names the root (env
`HARNESS_ROOT` > `config.json`'s `harness_root.root`; this skill's path CLI
refuses when neither is set — the resolver has no default root), with
`roadmaps`/`standards`/`decisions`/`topics` each overridable in config too,
and every bare filename below is joined onto its subkey via
`resolve_relative()`. `trust_ladder_standard` and `trust_grants_standard` take
`resolve_standard()` instead (instance, then core; refused when in neither, or
in both without an override). **Print the resolved set ONCE at step 1 and take every
root-scoped path from that print — never from a literal, never from memory:**

```
python3 ~/claude-toolkit/skills/session-handoff/harness_paths.py
```

(`key<TAB>path` per line; one key as the argument prints the bare path, for
`$(...)` substitution; `--json` prints one object.) `<roadmaps>` /
`<standards>` / `<decisions>` / `<topics>` below name that print's subkey
directories; the bare names in parentheses are `config.json`'s own keys.
`handoff_mirror_path` and `handoff_mirror_index_path` stay outside the root
(Desktop paths), read from `config.json`. `report_dir`, the folder the close
writes into, is outside the root too, but take it from the same print, where it
is the last key: the `--report-dir` flag when given, else the user's settings
override, else the packaged value, with a leading `~` expanded. Never read it
from `config.json`, which holds only the packaged default.
No `report_dir` in the `harness_paths.py` print means stop and show its stderr reason, never the default folder.
`harness_root.delivery` always includes `local`; mirror configuration selects
Desktop and `wakeup_report` selects the declared question adapter's status.
Missing targets produce the adapter-owned skip stamps, never a close failure.
Without an adapter the exact stamp clause is
`question transport skipped (no_transport_declared)`.
Presence stamps remain compatibility reporting, not send receipts.
**Never hardcode model ids or the pinning policy** — read them live
from the model-routing standard (see the model-selection section).
For a headless close under the launcher envelope, `local` writes the wake-up
report and ledger under `SEAT_SCRATCH`; the configured `report_dir` and Desktop
mirror are explicit stamp no-ops.

The CLI refuses (exit 2, the one-line fix on stderr, no path printed) when
neither `HARNESS_ROOT` nor `harness_root.root` names a root — STOP, write
nothing. `--init-root <path>` creates a minimal empty root only when asked
(the four subkey directories, an empty `wave-current.md` with a `## 0`
Active-waves registry stub, and `needs-you.md` with its section headers;
refuses if the path exists and is not empty). A `--write` or
`headless_close.py close` whose printed `sot_path` is not a file refuses with
exit 3 and a one-line stderr diagnostic. The explicit
`--report-only-if-sot-absent` degraded mode instead writes the report to
`report_dir`, says so in one line, and does not stamp, mirror, or register a
continuation.

**This skill's own `references/` files** — three companions holding the detail
this playbook points at rather than restates. The flow, the close checklist and
the NEEDS-YOU shape stay here; the formats live there.

**Open them by ABSOLUTE path: `~/claude-toolkit/skills/session-handoff/references/`.**
Do **not** resolve `references/…` relative to wherever this file was loaded
from — the installer symlinks this SKILL.md as a *single file* into
`~/.claude/commands/session-handoff.md` (`install.sh`'s Skills loop links
`skills/<name>/SKILL.md`, not the directory), so at runtime a relative
`references/…` resolves next to the symlink and finds nothing. Every pointer
below therefore carries the absolute path; the markdown links beside them are
for in-repo readers, not for the running agent.

- `~/claude-toolkit/skills/session-handoff/references/ledger-formats.md`
  ([in-repo](references/ledger-formats.md)) — every stamp grammar steps 2a/3
  write, incl. § *Per-reviewer attribution*.
- `~/claude-toolkit/skills/session-handoff/references/merge-classes.md`
  ([in-repo](references/merge-classes.md)) — class parsing for step 3; the #92
  cap ruling + rung-per-class for step 5.
- `~/claude-toolkit/skills/session-handoff/references/contract-v3-fields.md`
  ([in-repo](references/contract-v3-fields.md)) — the `contract: v3` block steps
  2b/3b parse.

They are part of the skill, not background: read the one a step names before
performing that step. **If one cannot be read, say so in
the report AND the final message, stamp it a records defect for SWEEP, and
complete the close from the rules in this file — never improvise a stamp
grammar, a merge-class call, or a `Calibration:` token this skill has not been
given.** A named missing reference costs detail; an invented format corrupts the
ledger the next close re-derives its whole checkpoint state from. Loud, never
fatal: a missing reference never blocks the handoff.

| Source | Resolved via | Used for |
|---|---|---|
| Delegation SoT | `<roadmaps>/wave-current.md` (config `sot_path`; a path arg may redirect it) | the live rolling doc being stamped + whose §6 is rewritten (read + the ONLY write target); `last-stretch.md` (also inside `<roadmaps>`) is wave 1 / frozen history |
| Active-waves registry | `## 0` of the **primary** SoT — `sot_path`'s **configured default** (`<roadmaps>/wave-current.md`), whatever a path arg resolved | the multi-wave authority (rules 1–8): which episodes are live, which rows this close may speak for, and the stem rule 3 checks the mirror filename against. Read at step 1 from this path always; row-updated inside edit (1) at step 3 **only on a primary close**, reported as a delta otherwise (read-only on every other run) |
| Memory index | `harness_root.memory_index` (a `~/.claude` path derived from the resolved root; the standalone `memory_index` key is gone) | prior state to reconcile against live (read-only) |
| Model-routing standard | `<standards>/model-routing.md` (config `model_routing_standard`) | NORMATIVE model ids + pinning policy the kickoff cites (read-only) |
| Delegation-loop standard | `<standards>/delegation-loop.md` (config `delegation_loop_standard`) | NORMATIVE SWEEP-trigger conditions + the independent-ask counting unit + the wave-SoT convention, PLUS (v3, § v3) the item intent contract shape (`contract: v3` block), the HANDOFF projection, the NEEDS-YOU banner, and the decision-debt definition (§ v3 Decision debt, T11) (read-only) |
| Trust-ladder standard | `<standards>/trust-ladder.md`, found by the ordered standards search (core) (config `trust_ladder_standard`) | classes: NORMATIVE merge classes (§4) + the 7-day evidence-maturation window (§1); the ceremony/MC prefix the ledger parses; **§4 cross-cutting rules — the #92 per-run-cap ruling the supervised-sitting kickoff cites** (read-only) |
| Trust-grants standard | `<standards>/trust-grants.md`, found by the ordered standards search (instance) (config `trust_grants_standard`) | this setup's rungs and grants: who merges at each rung, per-repo activation, the Deploy lane's standing grant (read-only) |
| Autonomy ADR | `<decisions>/0020-session-autonomy-recalibration.md` (config `autonomy_adr`) | (BX8) NORMATIVE for § *Headless-close mode*'s push step — § *Amendment — 2026-09-02* GRANT item 1 (commit + push the wave SoT and `needs-you.md`, **foundry only**, through BX10's `GIT_GUARD_ALLOW_PUSH_REPOS` exception), GRANT item 4 (stop-and-report until BX10 merges), the KEEP list, and the *Open* note on the headless signal. Its `STATUS:` line is read live by `headless_close.adr_status()` — `push-gate` opens it at this resolved path when `--adr-source` is omitted (read-only) |
| Git-guard hook | `~/.claude/hooks/git-guard.sh` (`interactive_context()`) | The shared `skills/_lib/terminal_markers.py` reader supplies additive prefixes to `headless_close.detect_context`; non-empty `TERM_PROGRAM` remains fixed. Optional `terminal-markers.json` belongs in the toolkit config directory only after the matching guard reader is deployed. Invalid declarations refuse. The hook is also probed by `headless_close.scoped_exception_present()` for the scoped push exception (read-only — this skill never edits a hook) |
| Git-guard push scope | `GIT_GUARD_ALLOW_PUSH_REPOS` in the close's own environment, checked against `harness_root`'s `origin` push remote (`headless_close.py guard-pin` prints the `host/owner/repo` the guard will accept, derived from the root — never typed) | the pin a headless push must carry. `push-gate`'s third bar: a pin that does not cover the root's remote is `STOP-AND-REPORT` with the exact `GIT_GUARD_ALLOW_PUSH_REPOS=<identity>` fix named — the guard's own rule run early, so a close against a relocated root stops with the fix in hand rather than mid-push (read-only: one `git -C <harness_root> remote get-url --push --all origin`) |
| Calibration SoT | `<roadmaps>/calibration.md` (config `calibration_sot`) | NORMATIVE declared mode + band + cadence + STALE horizon for step 4's declared-vs-actual gauge and calibration-due triggers, and the dated `CAL-CHK-n` answer stamps that tell the one-outstanding rule a checkpoint has been closed (**read-only — this skill never writes it**) |
| Referenced roadmaps/queues | linked from the SoT (`fleet.md`, `harness-vNext.md`, …) | source rows for queue items (read-only) |
| Item intent contracts and ledger receipts | `contract: v3` blocks beneath queue rows or live-chartered session stamps; `row-item.sh decisions-show <ID>` with common harness/agent options and configured ledger | blocks supply GOAL and QUESTIONS; ledger receipts alone supply decision indexes and canonical pointers for the digest and wave-card. Never read markdown decision values or infer rationale |
| Sharpen skill | `.skills-upstream/skills/sharpen/SKILL.md` (from the pinned skills upstream, `skills-upstream.pin`; installed at `~/.claude/skills/sharpen`) | the instrument a SHARPEN-class close-time ask is scheduled to (step 3b(a)) — its ratified mini-brief, not the sitting, is what clears the rows (read-only) |
| Orchestrate skill (§ Decision write-back) | `skills/orchestrate/SKILL.md` | the proposal-at-head write, seat-mediated review outputs and approved-proposal receipt copy that step 2b audits (read-only) |
| Question socket declaration | existing toolkit override `question-socket.json` | Selects the adapter for report render/send and delivery presence status. No declaration means no sends, a named refusal and continued parking; a broken declaration never falls back |
| Existing question references | registration store selected by `LK_CONTINUATION_DIR` or `--continuation-root` | Step 6a maps existing transport ids to question ids with `checkpoint_question_id`; the adapter owns record reads, attachment limits and sender. No mint, answer mark or secret resolution |
| NEEDS-YOU scratchpad | `<roadmaps>/needs-you.md` (config `needs_you_path`) | the standing durable backlog of Andrew-facing asks — the RATIFIED loop-chaining brief's Must-do (`<roadmaps>/sharpen-loop-chaining-2026-08-20.md` § *Must-dos*). Steps 3b(a) and 5b **render the NEEDS-YOU banner from this file** after reconciling it against this close's own aggregation: new asks appended, observed-answered entries moved to `## Resolved`. Read **and** written — a fourth named write surface of its own, never a fifth wave-SoT edit; append-only, nothing is ever deleted |
| Loop-chaining brief | `<roadmaps>/sharpen-loop-chaining-2026-08-20.md` | RATIFIED 2026-08-20 — the normative origin of the standing scratchpad above (§ *Must-dos*): *"per-close banners become renders of it rather than the only record"* (read-only) |
| Live state | `gh`, CI, `git worktree list`, logs | ground truth that overrides the doc |
| Report | `<report_dir>/<date>.md` (`report_dir` from the `harness_paths.py` print) | the dry-run's write target; the v3 HANDOFF layer (banner/projection) and the wave-card artifact render as part of this same report output |

<!-- headless-close: registry begin -->
