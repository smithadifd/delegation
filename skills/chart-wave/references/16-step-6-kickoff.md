### 6. Emit the ROLL kickoff (the self-feeding deliverable)
Write a clean fenced block into `## 6. Kickoff prompts` that boots the next (ROLL) session verbatim. It MUST state: the recommended model (Opus `/orchestrate` for a PR-heavy wave — cite the model-routing standard, don't hardcode), which Queue to run, a pointer at `skills/orchestrate/references/seat-cards/roll.md` and `~/.claude/rules/harness.md` § Review and evidence for the review rule (do not re-word it), the binding constraints (**pin every sub-agent's model**; PR-only items never touch live systems; **skip §3/§4 entirely**; sub-agents never inherit trust grants; codex exec as second reviewer **uses the second-review form at `~/claude-toolkit/skills/orchestrate/references/codex-exec-form.md` — `medium` routine, `high`/`xhigh` risky/adversarial only**; conventional commits with landing session-owned per the delegation-loop standard), and — new under v3 — **the wave's declared item/agent budget + stop condition** (Flow step 4) and a reminder that **ROLL's pre-spawn lint refuses to spawn a builder on any row still `INTENT: UNRESOLVED`, or where a fresh-context re-read of the contract disagrees with chart-wave's classification** — park, don't guess. It MUST also carry the **calibration state** as read at step 0 (binding, with the mode and band, or the fallback reason) and the instruction that the lint **re-derives every row's `TAG:`** — a tag disagreement is a *finding* that re-tags the row and recomputes the growth-share, not a spawn blocker; only `UNRESOLVED` blocks a spawn. It MUST also carry a **`MERGE RUNG:` line** (residue 15, CX13(5)) — `session-handoff` § 5 is the canonical statement of that field's shape and rung mapping; cite it rather than restating it here. This satisfies the delegation-loop **self-feeding rule** — the CHART session ends by emitting the ROLL session's kickoff.

Every emitted ROLL block also carries these literal lines (the first is item
26 RULING clause (4), byte-exact; its historical identifier is not edited).
Under-1M seats only (apply from the seat's MODEL/context line): include the
READ-BUDGET line. A 1M seat's kickoff carries no read-budget percentage:

```text
the orchestrator does no source reads; builders/lint/reviews/reads are sub-agents or bare codex exec; pre-seat lint (CW12, reply-1); a STOP if the orchestrator passes 60% before its first build;
(annotation: the clause's historical "CW12" is the final CW14 in Queue CW, E1)
Under-1M seats only: READ-BUDGET before-first-build: <tokens or %> of window; STOP if >60% before the first build.
READS: follow skills/orchestrate/references/seat-read-delegation.md; run `omp models` / inspect the Claude roster at each dispatch, pin the exact ID, and STOP if unavailable—never guess or substitute.
MERGE RUNG: <rung — claude-toolkit/dotfiles-core/launchd-kit: recommend (MC-3), Andrew merges; foundry: session-owned landing (ADR 0020)>.
METER BOARD: run `python3 ~/claude-toolkit/scripts/lanes/meter_board.py` at open and paste its complete output exactly once — it samples the live Claude plan meter and every `omp usage` pool once, states healthy/UNAVAILABLE/unsampled readings explicitly and non-blockingly, and emits a notification-only heads-up when remaining quota share is less than remaining window share; never project burn or ask a question.
BUILDERS: route builders by row class per the builder-routing paragraph of `skills/orchestrate/references/seat-cards/roll.md` § Throughput; do not re-word it here.
```

**OMP manual-paste form — additive, harness-gated (CA9,
`sharpen-bridge-and-omp-seats-2026-09-04.md` must-do 4).** When the charted
wave's ROLL will run on harness `omp` rather than the default `claude`
(`launchd-kit/continuation.py`'s `--harness` field, CA4), this step ALSO
emits the OMP-shaped kickoff block `session-handoff` § 5 defines (its own §
*The OMP manual-paste form*) — same content as the Claude-form block above,
OMP-adapted, for Andrew to paste by hand into the first one to three OMP
runs. Cite that section rather than restating its content here. The
fenced block this step writes into `## 6. Kickoff prompts` for the `claude`
harness (the default, and every wave charted before CA4's election exists)
is unchanged, byte for byte, by this addition.
