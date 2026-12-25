# Grok no-tools second-review lane form

The Grok twin of `codex-exec-form.md` § *Second review* — used when a wave's
director substitutes this lane for the independent Codex second-review pass,
today because the Codex 7d meter reads above STOP. Copy the matching form; do
not reconstruct it from memory. **This file documents the pinned form only —
it does not itself decide when the substitution is admissible.** That is a
model-routing question; see *When this lane is admissible* below.

This is a **reviewer** lane (`omp -p`, read-only by construction). Do not
confuse it with the Grok **builder** lane (`grok -p`, the standalone Grok
Build CLI, in `second-harness-builder-form.md`) — different binary, different
model routing, different meter (`grok_build`, Grok Build weekly), and a
completely different tool-allowlist shape.

## Invocation (pinned)

```sh
pool-gate.sh xai --cap 2 --log <file> --wait -- omp -p --model xai-oauth/grok-4.7 --hook "$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs" --thinking=<high|low> --no-tools "<prompt>" < /dev/null
```

**Known defect, fixed 2026-09-16:** an earlier version of this form dropped
`--model` and passed `xai-oauth/grok-4.6` as a bare positional argument after
`-p`. Verified live (json-mode probes): positional `provider/model` after
`-p` is MESSAGE TEXT — OMP runs the default model; the effort-pin lint
enforces `--model`. Every Queue CX second-lane verdict this wave, and both
of #374's, ran on `gemini-3.7-flash` (`google-antigravity`) under this
defect, not on Grok — the verdicts themselves stand (they were still an
independent second pass), but the attribution recorded in the session
ledgers as "grok-4.6 second lane" is corrected to name the model that
actually ran.

- **Model:** `xai-oauth/grok-4.7`, dispatched through OMP's `-p` (print,
  headless) mode, pinned explicitly with `--model` — never as a bare
  positional argument (see the defect note above).
- **`--no-tools`:** the lane is read-only by construction — it has no repo
  access whatsoever. Everything it can cite must already be in the prompt.
  This is also its principal *limit*: it cannot verify a claim the diff does
  not show, and it cannot check whether a pattern it flags or defends already
  exists elsewhere in the repo outside the diff.
- **`--thinking=<high|low>`:** **high on code rows, low on docs rows** — pin
  it explicitly and record the level beside the verdict, the same discipline
  `codex-exec-form.md` § *Tier binding and governance* asks for its effort
  tier. One exception has been observed in this wave: a scoped follow-up
  round on a code row ran at `--thinking low`. Recorded here as an observed
  deviation, not a second rule — do not cite it as license to drop the level
  on later rounds without a reason.
- **Close stdin with `< /dev/null`.** Same rationale as the Codex form: an
  open stdin can hang the call indefinitely, and this CLI has no timeout of
  its own to fall back on.
- **`--hook`:** `managed_hook_prereq.py --harness omp` refuses a launch without it. Adapter: `~/.claude/hooks/destructive-command-guard.omp-hook.mjs`.
- **The prompt carries the full brief, not a pointer.** Because the lane
  cannot read the repository, the prompt must inline the PR title, the PR
  body, and the complete `gh pr diff` output. There is no partial-diff or
  "read the rest yourself" shortcut — anything omitted from the prompt is
  invisible to this lane.

## Prompt shape

The prompt is one assembled document, in this order:

1. A reviewer preamble, verbatim: "You are an independent, adversarial code
   reviewer with NO prior context and NO tools. Review the pull request
   below (title, body, full unified diff) for correctness, edge cases,
   security, consistency with the PR's own claims, and test quality
   (implementation-coupled, tautological, or layer-sliced tests are
   findings). Do not restate the diff. Be concrete: each finding names the
   file/hunk and the failure. You own no process, worktree, or stash you did not create. `pgrep -fl` to look, never `pkill`/`kill` a pid you did not spawn. Never `cp -R` a worktree. Never bare `git stash` (the stack is shared across worktrees)."
2. The required return shape, spelled out inline in the prompt:
   ```
   ## FINDINGS
   - <one finding per bullet; 'none' if clean>

   ## VERDICT
   <cleared|flagged> — <one sentence>

   INTERVAL: none
   ```
   The last non-blank line of the return is its INTERVAL record, with nothing after it: `INTERVAL: none` when the verdict relies on no measured time interval; otherwise one line per measured interval the verdict relies on, consecutive, in the form `INTERVAL: from <start event>, <start source> to <end event>, <end source> = <duration>` (every part non-empty, the duration a number then ms, s, m, h or d, like `41m`). The `grok-notools` adapter refuses a return that does not end with it.
3. A one-line PR header: `=== PR <repo>#<pr> — <title> (base <sha>, head
   <sha>) ===`.
4. `=== PR BODY ===` followed by the PR body verbatim.
5. `=== DIFF ===` followed by the complete `gh pr diff` output.

## Bookkeeping: result envelope, `.meta`, `spawns.tsv`

Per round, per row:

- The normalized result lands at `<scratch>/<row>/grok-r<round>.json` as a
  `lane-result/v1` envelope. Its `output_path`,
  `<scratch>/<row>/grok-r<round>.output.md`, is the substantive verdict; its
  `raw_output_path`, `<scratch>/<row>/grok-r<round>.events.jsonl`, preserves
  OMP stdout verbatim. **Result and verdict files are never overwritten by
  raw events.**
- `requested_model` records the provider-qualified selector passed by the
  dispatcher. `served_model` records OMP's final assistant model verbatim and
  may be bare or differ after legitimate alias resolution. The pair is
  provenance evidence, not a mismatch gate.
- A sibling `.meta` file (`<scratch>/<row>/grok-r<round>.meta`) records the
  dispatch as `id=… repo=… pr=… round=… base=<full 40-hex SHA>
  head=<full 40-hex SHA> delta=<7-hex>..<7-hex> model=xai-oauth/grok-4.7
  thinking=<level> was_ready=<0|1> started=<UTC timestamp>`. The base is an
  explicit, non-empty `--since` override or the preceding round's full
  `reviewed=` SHA. Metadata is reusable only when its dispatch line's
  `repo=`, `pr=`, and `round=` identify the current PR and previous round,
  and its full `head=` equals that `reviewed=` SHA.
- Delta resolution refuses rather than guessing `HEAD~1`. `since_empty`
  identifies an explicitly empty override; `reviewed_base_missing` identifies
  a missing or unsuccessful final completion; `reviewed_base_mismatch`
  identifies dispatch metadata not bound to this repo, PR, previous round,
  and reviewed head; `reviewed_base_not_distinct` and
  `reviewed_base_not_ancestor` reject an invalid range.
- A detached-process line adds `pid=… pgid=…`. After normalization, a
  completion line adds `finished=<UTC timestamp> exit=<code>
  lane_exit=<code>`. The last `finished=` line is authoritative. Only when
  that line records successful completion (`exit=0 lane_exit=0`) does it also
  carry `reviewed=<full 40-hex head SHA>`; failed, cap-hit, normalization-
  failed, and interrupted reviews never become a later round's reviewed base.
  A `.meta` file with only dispatch/process records and no `finished` line
  means the call is still running or died without exiting cleanly—check for a
  live process before treating it as a stall.
- The `spawns.tsv` line names the `.json` result envelope, never the raw event
  stream. Cross-check the sibling `.meta` file's authoritative successful
  `finished` line and `reviewed=` key before treating a ledger entry alone as
  proof of a completed pass.
- `omp`'s stderr and result-normalizer refusals are captured in a sibling
  `.err` file, never inlined into the verdict output.

## ≤2 concurrent lanes

No more than two review lanes run concurrently (the per-seat
`scripts/pool-gate.sh` gate). This lane counts toward that cap
the same as any other review dispatch — it is not a free third lane.

## Blind-to-the-other-lane rule

Both review lanes — the fresh Sonnet reviewer and this Grok lane — launch
concurrently and are blind to each other for the entire run: neither sees
the other's prompt, output, existence, or verdict before returning its own
(`orchestrate/SKILL.md` § *The builder/reviewer split*, "Both review lanes
launch concurrently"). This lane is blind in a second, additional sense the
Sonnet lane is not: `--no-tools` means it never touches the repository at
all, so it is also blind to everything outside its own prompt — see the
`--no-tools` limit above.

The fresh Sonnet EMPIRICAL lane and this Grok no-tools lane are
complementary (never one in place of the other; #381 evidence: the Grok
second lane "found real defects on 15 of 17 code rows", inversions at #381 —
8 fresh-lane bare clears against Grok findings vs 2 Grok bare clears
against fresh findings, § Session #381, the A/B paragraph
(wave-current.md:34332 as of 2026-09-16) and Findings (2)
(wave-current.md:34624 as of 2026-09-16)). The empirical lane
probes live checkout and worktree state that no-tools cannot see, while
the no-tools lane evaluates logic and edge cases uninfluenced by
existing tree bias.

## The `**Review:**` attribution line shape

In the PR body's `**Review:**` block, this lane's finding line reads:

```
grok-4.7 second lane (xai-oauth, thinking <high|low>, no-tools, diff+body inline; substituted for the codex lane): <N> found (<N> unique · <N> shared) — <finding one>; <finding two>; … , verdict: <flagged|cleared>
```

A later round that only carries forward what changed narrows to:

```
grok-4.7 (thinking <level>) flagged: <carried finding, if any> + <N> NEW: <finding> · codex: not run — weekly meter > STOP
```

The per-round ledger line (never overwritten, one per round on disk) reads:

```
review rounds: <row> · <reviewer> · r<n> · <verdict> · <file>
```

for example (paths generalized to the scratch convention):
`review rounds: <row> · claude-sonnet-5-5 fresh · r1 · FLAGGED · <scratch>/<row>/sonnet-r1.md · <row> · grok-4.7 · r1 · flagged · <scratch>/<row>/grok-r1.md`.

## Contested-readings convention

When the two lanes disagree on a reading of the same code, record it as a
`contested readings:` line rather than silently picking one side:

```
contested readings: <N> — grok reads <X> as <claim>; <the rails' letter / the fresh reviewer's re-derivation / other resolution rule> says otherwise → not acted on. …
```

A **contested reading** is two lanes reaching different, each-individually-
plausible conclusions about the same code. This is distinct from an
**inversion** — one lane's stated claim being flatly contradicted by the
diff itself (for example, a lane asserting "never exported" about a variable
the diff visibly exports). An inversion is not adjudicated; it is corrected.
A contested reading is adjudicated and the resolution is recorded, one line
per contested item, with which reading stood and why.

## Two recorded gaps

### Gap 1 — xai pool; inline dispatch uses `--wait`

`scripts/pool-gate.sh`'s pool table, `pool_pattern()`, enumerates
six pools: `claude`, `antigravity`, `gemini`, `codex`, `grok`, `xai`. The `grok`
entry's pattern is the literal string `grok -p` — the standalone Grok Build
CLI's own headless invocation, i.e. the **builder** lane's shape. It does
not match, and was never written to match, `omp -p --model
xai-oauth/grok-4.7 …` — the shape this review lane actually dispatches. The
`xai` pool exists in `pool_pattern()` with pattern
`omp -p .*--model xai-oauth/`, matching both real forms: the builder
`… --thinking high --no-session --cwd …` and this review lane
`… --thinking=low --no-tools …`.

The pinned invocation above is the gated form:
`pool-gate.sh xai --cap 2 --log <file> --wait -- omp -p --model xai-oauth/grok-4.7 --hook "$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs" …`.
`--wait` runs the command in the foreground and relays stdout, stderr, and
exit code, so the verdict file is still the command's stdout (not the gate's
`--log`). Default (no `--wait`) stays detached. A third concurrent xai
launch is refused (`refusing spawn on xai: cap 2 reached`, exit 75). The
operator still checks `omp usage` by hand as the meter read (see *Meter
read before dispatch* below).

One-line form: `pool-gate.sh xai --cap 2 --log <file> --wait -- omp -p
--model xai-oauth/grok-4.7 --hook "$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs" …`.

### Gap 2 — blind to the Sonnet lane by construction

Covered above under *Blind-to-the-other-lane rule*: this is a limit, not a
feature, and it is why the *Review-attribution record* (`orchestrate/SKILL.md`
§ *The builder/reviewer split*) exists — a `shared`-finding count only means
something because neither lane could have copied the other.

## Meter read before dispatch

Before dispatching this lane, the operator reads a fresh `omp usage` (fetched
in the same session, not carried over from an earlier check) and records both
readings that bear on the substitution decision — `codex_7d` (the meter this
lane is standing in for) and `grok_build` (Grok Build weekly, this lane's own
meter) — in the close, e.g. `codex_7d = 81.0% (resets in 3d18h)` /
`grok_build = Grok Build weekly 15.0%`. There is no automated gate on this
read; it is a manual discipline, not a scripted check.

## When this lane is admissible

This file documents the FORM only — not the policy for when the substitution
is allowed. That is decided at `standards/model-routing.md` (foundry repo) §
*Reviewers* and by election **E2 (A)**, the row that admits this lane as
either a per-session substitution or a standing second lane on code rows
whenever the Codex 7d meter reads above STOP. As of this row, the lane has
run twice as a **per-session director substitution**, not yet as a standing
rule. Cross-reference `standards/model-routing.md` and the E2 (A) record for
the current ruling; do not restate the standard here, and do not treat two
runs of a substitution as proof of a standing lane.

## Standing rules and #381 evidence: r1 + r2 budget and complementary lanes

Session #381 measured A/B evidence across builder and review lanes (§ Session #381, the A/B paragraph (wave-current.md:34332 as of 2026-09-16) and Findings (1) and (2) (wave-current.md:34624 as of 2026-09-16)), establishing two standing rules (the budget rule is repeated here because a reviewer sizing a round needs it; its home is chart-wave/model-routing):

1. **Grok rows budget r1 + r2:** CHART budgets r1 + r2 for every Grok row (one build + one fix-forward) — #381: 16 rows + 3 batches on Grok, 12 fix-forwards across 19 launches (§ Session #381, the A/B paragraph (wave-current.md:34332 as of 2026-09-16)); finding (1) records that every Grok row needed one (§ Session #381, Findings (1) (wave-current.md:34624 as of 2026-09-16); r1 median wall ~7 min, r2 ~7 min). At the planning and CHART level, **Grok rows budget r1 + r2** — one build plus one fix-forward is the measured norm, not an unexpected failure.
2. **Review lanes are complementary (never one in place of the other):** The Grok second lane (no-tools, `--thinking high`) "found real defects on 15 of 17 code rows" with inversions at #381 — 8 fresh-lane bare clears against Grok findings vs 2 Grok bare clears against fresh findings (§ Session #381, the A/B paragraph (wave-current.md:34332 as of 2026-09-16) and Findings (2) (wave-current.md:34624 as of 2026-09-16)). The fresh Sonnet EMPIRICAL lane and the Grok no-tools lane are complementary, never one in place of the other; neither lane substitutes for the other because each catches defect classes invisible to the other.

## Public posture

Nothing this lane produces — verdict files, `.meta` records, PR-body
`**Review:**` lines, roadmap write-backs — carries an API token, a
home-absolute path, or private transcript text where a human (or a public
repo) might read it. Cite artifact paths using the `<scratch>/<row>/...`
convention, never the literal on-disk `/Users/...` path.
