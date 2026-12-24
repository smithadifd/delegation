## Flow

**Declared-start interview — BINDING, before step 0 (main-wave kickoff
only).** A main wave stays Andrew's to initiate. When this CHART opens a
wave he is starting live — as distinct from a cadenced triage wave working
the § 4 board's Ready column, which is mechanical by construction and needs
no kickoff interview at all — it opens with a one-question **declared-start
interview** before step 0 runs: what shape is this wave, **wide** / **deep**
/ **bespoke** / **new**? His answer is not color; it sets step 2's fan-out
shape and step 3's ordering. **If the interview surfaces an unarticulated
need — a shape he can't yet name, or an answer that itself raises a
requirement neither of you had specified — sharpening is forced before this
CHART runs at all**: route to `sharpen` and stop. Charting against an
unsharpened need is exactly the "review gate, not a specification gate"
failure this brief exists to close. (The clog guard — feedback never rides a
main wave until it is a spec'd ticket a CHART chooses to pull — is a
separate, already-covered invariant; this gate is the interview and the
forced sharpen only.)

Source: `feedback-broker.md` (inside `<roadmaps>`) § 5 (RATIFIED 2026-08-30).
The rule: only the owner starts a main wave; its declared-start interview
(wide/deep/bespoke/new) runs live, and sharpening is forced before CHART.

**Director-fronted interview alignment (CW15).** When a CHART session is initiated or supervised by a director seat, interview questions and candidate elections respect the director protocol (`skills/orchestrate/references/director-seat.md`): front-load elections during active attended windows, send director alerts with bounded waits (≤15m) when Andrew is away, and record clear defaults rather than blocking the seat indefinitely.

**Inherited-claim pre-check — BINDING, before step 0.** A kickoff is a
starting pointer, not fresh evidence. Before acting on any inherited factual
claim, apply this check at this skill's flow entrance. Re-verify every
load-bearing inherited factual claim whose stated as-of time is older than
48h at this skill's flow entrance. An unstamped claim is the common case in
prose kickoffs, and any claim with an unresolvable as-of time counts as stale.
Here, load-bearing means the claim would change this CHART's scope, sequencing,
a gate, a classification, or an ask to Andrew. The load-bearing set includes
counts, line pointers, open/closed assertions, and every carried NEEDS-YOU
banner entry. Read the live source and print each mismatch before the action:
`inherited-claim: <claim> — kickoff <old> → live <new> (<source>)`. The
dependent action must use the live value, not the kickoff value. With no
mismatch, print `inherited-claim: checked <n> load-bearing claims — no
deltas`. This check does not replace step 3's candidate probe; it binds facts
the kickoff handed this session before the survey decides what to chart.

**BINDING CONSTRAINT check.** The launching brief must contain a `BINDING
CONSTRAINT:` line; empty is allowed only as `BINDING CONSTRAINT: none named`.
Read it here and print it as part of the opening receipt. A brief without
this line is malformed — stop and surface the defect before any survey.

### 0. Read the ratified calibration (CHART open — before the survey)
**Seat-confirmation print — mandatory, before any other work (seam fix b).**
As this CHART's own first printed line, state the resolved seat and its exact
context variant, never left implied:

```
Seat: <model id> (CHART default, model-routing.md § Session seats); context variant `<model id>` or `<model id>[1m]` (<elected in kickoff / the live settings.json default — say so>)
```

The election, when one exists, comes from the prior ROLL's kickoff MODEL line
(`session-handoff` step 5 carries the matching kickoff rule; `orchestrate` §
*Seat context posture* carries the same print shape for a ROLL's own open). A
CHART that finds itself on a `[1m]` variant with no such election names it as
the live `settings.json` default it inherited, never a silent inheritance.

Resolve `calibration_sot` from the effective config (expand `~`) and read it **live**. Resolve its state — RATIFIED-fresh-and-complete / STALE / unratified / unusable (§ Calibration binding) — which means **parsing every field you would bind AND the ratification date, not just the status**: a calibration whose metadata is otherwise clean but whose mode, tiers, ranked outcomes, audience grid **or ratification date** won't parse is unusable, and nothing binds. Hold either all four bindings **under a ratification date that parsed** or, when it does not bind, the reason **and the field that caused it**. **Print the one-line calibration verdict here, at open, before a single sub-agent is spawned**: it changes what the survey is hunting for, so discovering it after the fan-out is discovering it too late. This step is a read; the calibration SoT is never a write target.
