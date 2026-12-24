## Model-selection heuristic (encode this explicitly; ids come from the standard)

Pick the **next session's** orchestration model from the shape of the top-of-
queue work. The tiers and the pinning rules are **normative in
`standards/model-routing.md`** — read it live; the names below are the current
policy, not a hardcode. If the standard and this list ever disagree, the
standard wins.

Each branch picks the **workflow (ROLL / CHART / judgment / supervised) and the
model together**, first-match. Before matching, settle one definition, because
branches 2 and 4 turn on it:

> **"Drained"** = every item in the current wave carries a *terminal* ledger
> stamp (merged / deferred / blocked / routed). **A HELD row is likewise not
> drained — it is decision debt, not completed work** (the same non-terminal
> reading `references/ledger-formats.md`'s five-outcome table and the
> decision-debt census above already give it; HELD stays off this terminal
> list on purpose — adding it would let an unmerged wave read as drained).
> **An open, unreviewed draft PR is
> NOT drained** — a stack of them means the next session's real job is to
> review/merge them (branch 1 continuation or branch 3), not to generate more
> scope. Never route to CHART (branch 2) while a ROLL session's PR backlog is
> still unreviewed.


**The merge-sitting eligibility predicate** (referenced from step 2's gate,
above, as "the Model-selection heuristic's merge-sitting eligibility test"):
**the wave holds one or more PRs that are recommend-rung, reviewed clean, and
unmerged** — every review pass due on the row has returned with **no PARK
verdict** (`orchestrate` § *The builder/reviewer split* — PARK means hold, do
not merge) **and no open finding**, and its **gate bundle is green** (CI +
fresh-review clean + codex pass — `orchestrate` § *Merge classes*, "Who
merges" step 4). **And it passes the draft-PR-and-review gate (step 2e,
NY-29(a))** — `gh pr view --json state,isDraft,body` shows the unmerged PR is
not draft and carries a transcribed `**Review:**` block, verified live rather
than trusted from the "no open finding" claim above; the serotine#215 incident
this gate closes is exactly a PR that satisfied every OTHER clause of this
predicate on paper while still failing this one. A PR carrying a PARK
verdict, an unresolved finding, a missing required review pass, a `FAIL` from
the draft-PR-and-review gate, or resolved to the **gated-apply** rung does
**not** qualify: a
gated-apply PR merges itself inside the interactive ROLL the moment its own
gate bundle is green (`orchestrate` § *Merge classes*, "Who merges" step 4 —
that is a ROLL action, not an Andrew sitting), so folding it into this
predicate would misassign the executor and spend Andrew's scarce time on work
the rung never asked him to do. Only a clean **recommend**-rung PR — whose
resolved rung already means "the user merges" — is genuinely waiting on
Andrew.

When that predicate holds, the next-session kickoff is the existing
branch-3/4 supervised-sitting kickoff block (Fable, Andrew present, PR list
in binding merge order — shape defined under step 5 above). **A `pending-on`
sibling dependency inside that binding order is merged with a merge-commit,
never a squash** (`orchestrate` § *Operational mechanics* — the branch-cut and
`pending-on` merge rule; PR #253 is the incident that rule guards against).
**Its PR list contains exactly and only the PRs satisfying this predicate.** One qualifying
PR arms the sitting, but does not widen its list: any other PR in the same
backlog — PARKed, carrying an open finding, missing a required review pass,
failing the draft-PR-and-review gate, or resolved to the gated-apply rung —
is omitted from the binding list and never rides along on a qualifying PR's
coattails. A PARKed PR specifically surfaces as **HELD** (decision debt, per
the "Drained" definition above — it is Andrew's call, not the ROLL's or this
sitting's); a PR still mid-review, missing a pass, or failing the
draft-PR-and-review gate simply stays in the ordinary backlog until the gap
closes, at which point it is re-evaluated against this same predicate at the
next close.

**SWEEP rides that sitting — and every other merge/deploy sitting —
unconditionally (delegation-loop.md § SWEEP; Andrew-elected 2026-08-31,
session #231; the binding close-time spawn mechanics live at § *Ride-along
SWEEP spawn*, above).** A merge sitting or a deploy sitting always ends by
running SWEEP as its own pinned Sonnet subagent, regardless of whether the
count/age trigger above reads fired: there is nothing to pre-empt and nothing
to defer, because the ride-along is structural, not a scheduling contest
between SWEEP and the sitting. **This does not create a fourth session
type** — a merge sitting is the existing Fable/branch-3 judgment block, with
SWEEP riding it as a subagent; the grammar stays CHART/ROLL/SWEEP, unchanged
from `delegation-loop.md`'s three-way grammar. **A standalone SWEEP session
runs only when Andrew explicitly calls one** — merging what is already
reviewed clean is still strictly cheaper than leaving it unmerged behind a
dedicated sitting, but that sitting no longer needs to out-rank a SWEEP to
justify going first, because SWEEP is never waiting in that queue: it always
rides the very sitting that would previously have had to preempt it.

Decision list (first match):
1. **The current wave still has un-terminal items** — ungated items left to build
   (implementation / multi-repo / PR-heavy / mechanical-with-judgment) OR an open
   draft-PR backlog to review/merge → **ROLL** the remaining wave, **Opus
   `/orchestrate`** (or, if what's left is purely review, branch 3). The
   orchestrator seat needs the strongest model because its context is the
   coordination state.
2. **The current wave is DRAINED (every item terminal, no unreviewed-PR backlog)
   AND the roadmaps / memory plausibly hold latent AI-able work** → **next session
   CHARTS**: recommend the [`chart-wave`](../chart-wave/SKILL.md) front bookend to
   refill the queue, NOT a wait-on-Andrew — seat per `model-routing.md` § Session
   seats (CHART is a judgment seat: **Fable default**, Opus acceptable when the
   refill is mechanical). *This branch is
   load-bearing.* A drained wave is a **CHART signal, not a stop** —
   `session-handoff` rolls the queue that exists; it does not generate scope, so
   when the wave empties the default must be to refill it, never to default to
   "blocked on Andrew" (`<standards>/delegation-loop.md`). Only skip to
   the wait/supervised branches if a *genuine* sweep would find nothing ungated —
   and that must be proven, not assumed. The scoping-gap rule: an item "routed to
   a blocked pipeline" (e.g. an unshared-Notion ai-tasks route) is **not**
   Andrew-gated if the work itself is a plain PR — that's CHART-able reclaim, not
   a wall. (Caveat from the classification rule: a PR touching live-sensitive code
   is CHART-able for the *code*, but its apply/arm stays §3 supervised — split it.)
3. **Next work is judgment-only** (PR review + merge, design briefs,
   architecture calls, supervised sittings) → **Fable** — the first-class
   judgment seat (`model-routing.md` § Session seats; plan-quota resident,
   don't hoard it). **If Fable is unavailable, fall back to Opus for the
   judgment seat** (never downgrade a judgment seat to Sonnet).
4. **The wave is drained AND a proven full sweep finds only gated/supervised/
   needs-design work** → surface the §3/§4/needs-design lists and recommend a
   supervised (Andrew-present, one-per-sitting) or judgment session. Only here is
   "wait on Andrew" the correct emit — and only after branch 2 has been ruled out
   by an actual survey.
5. **Purely mechanical, single-repo chores** → **Sonnet**.

Always, regardless of which branch fires:
- The **orchestrator seat takes the strongest model**; **builders/reviewers run
  one tier down**; **docs-accuracy / mechanical checks run at Sonnet**.
- **Pin every sub-agent's model** — an unpinned Agent call inherits the session
  model (which, when the session is Fable/Opus, silently over-spends).
- **Sub-agents never inherit Andrew's trust grants** (the app-deploy lane is
  orchestrator-seat, interactive-session only — granted in the trust-grants
  standard; rules in trust-ladder § 4 Deploy lane;
  sub-agents and unattended runners never).

Have the emitted kickoff **justify its model pick in one line** (e.g. "Opus
/orchestrate — Queue O is PR-heavy multi-repo implementation; the judgment
briefs are done"). When both a Fable and an Opus block are emitted, say whether
they can run in parallel and which gates serialize them.

