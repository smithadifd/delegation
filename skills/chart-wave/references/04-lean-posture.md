## LEAN posture (meter-board runway — printed at session open, before the survey)

This open-time print is orthogonal to § Calibration binding: that section
answers *what matters this wave*; this one answers *what the live primary-pool
runway says about survey breadth*.

### The trigger

Run exactly:

```
python3 ~/claude-toolkit/scripts/lanes/meter_board.py
```

The command takes no posture-specific flags. It samples the live Claude plan
meter and `omp usage` once, prints the full combined receipt, and includes one
line beginning exactly `Posture (meter board):`. Paste the complete command
output exactly once, then read that line as the posture verdict.
If the command exits before emitting that line or otherwise cannot run, print
`Posture (meter board): UNAVAILABLE — meter board could not run: <specific
error>.` Never infer NORMAL from an absent line.

`meter_board.py` selects the binding window from the primary Claude pool's
declared 5h and 7d windows. Its comparison is the posture rule:

```
remaining quota share <  remaining window share  → LEAN
remaining quota share >= remaining window share  → NORMAL
missing, unavailable, or malformed primary data  → UNAVAILABLE
```

The boundary is NORMAL. The helper validates both primary windows before
selecting the binding one, so a partial or malformed reading fails closed to
UNAVAILABLE rather than treating the remaining window as proof of NORMAL.
Other pools' runway lines remain useful facts in the same receipt,
but they do not select CHART posture.

`fable-weekly` is reported on the board and may raise the tight-runway
heads-up, but it does not set posture.

### The print — mandatory every run: LEAN, NORMAL, or UNAVAILABLE

The command emits exactly one of these line shapes:

```
Posture (meter board): LEAN — Claude <window> binding window has <quota>% quota share remaining < <window>% window share remaining.
Posture (meter board): NORMAL — Claude <window> binding window has <quota>% quota share remaining >= <window>% window share remaining.
Posture (meter board): UNAVAILABLE — <specific primary-pool failure>.
```

A run that emits no posture line is indistinguishable from one where the meter
read never happened. Print it every run in all three states. `UNAVAILABLE` is
a print, never a hold: charting proceeds with NORMAL-posture defaults, while
the stated failure remains visible. The runway heads-up is a notification,
never a prompt, and no posture state blocks charting.

### Under LEAN — the session's named defaults

```
LEAN defaults this session: single-vein wave · direct-read survey (not fanned
  out) · spawn target (advisory) · RECORDS candidates deprioritized ·
  codex-first review order. Teeth, not a gate — this is the reason for the
  wave's shape; it blocks no wave, no merge, no spawn, no ship.
```

- **Single-vein wave** — scope one thread deep rather than several shallow: fewer
  rows, each sharing more context with its neighbors, over a wide shallow batch.
- **Direct-read survey** — under LEAN, read a Flow step 2 cluster directly in
  the main loop instead of spawning a sub-agent for it, whenever the cluster is
  small enough not to flood context; step 2's one-sub-agent-per-cluster shape
  stays the NORMAL-posture default.
- **Spawn target — advisory, never a ceiling.** Under LEAN, this CHART proposes
  a smaller initial item/agent figure than it would at NORMAL, but **has no
  authority over the wave's own item/agent budget + stop condition** (Flow
  step 4 — `"all contracts terminal or budget exhausted"`,
  `standards/delegation-loop.md` § v3), which fires at whatever number the
  wave actually states, exactly as under NORMAL — **and is never itself
  lowered by this default.** The target shapes what a survey *proposes* up
  front; it carries no power to *refuse* a spawn the ROLL later judges
  warranted.
- **RECORDS candidates deprioritized — a scope preference at CHART time, not a
  withholding rule.** When this survey scopes a thinner, single-vein wave
  under LEAN, a candidate that would tag `RECORDS` (§ Row tags) is the one it
  prefers to leave for next wave's dedup set, named in the survey print with
  why — itself breakable at CHART time for a stated reason (it's the only
  viable AI-able-now candidate found, it blocks another row, Andrew asks for
  it), exactly like every other LEAN default here. It only shapes which
  candidates get *proposed* for the table, never withholds one this CHART
  actually put on it.
- **Codex-first review order — order only, never a substitute.** The ROLL
  kickoff (Flow step 6) already names codex exec as the pinned second-review
  invocation; under LEAN, state in that same kickoff block that codex runs
  **first** rather than second. **Both passes still run on every row that
  requires them** (`orchestrate` § *Merge-lane selection* — gated-apply needs
  a green fresh-review AND a green codex pass); reordering which goes first
  saves no cost on its own — that is not the claim here. No new invocation —
  the existing pinned command in step 6 is the one that fires, just earlier
  in the sequence.

**Teeth, not a gate — the exact promise, once.** LEAN never blocks an
already-selected row, an already-planned wave, a spawn the ROLL judges
warranted, a merge, or a ship. What LEAN actually does is upstream of all of
that: it shapes what a survey proposes to chart, what a wave's initial batch
plan names as its target, and what order two mandatory reviews run in. None of
that authority extends to refusing something already in motion. A LEAN print,
a spawn target, a `RECORDS` deprioritization, or a review-order choice that
reads as a blocker anywhere in this skill is a defect in the wording, not a
stricter reading of it.
