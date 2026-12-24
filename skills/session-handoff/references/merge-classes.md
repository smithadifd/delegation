# Reference: merge classes

How a queue row's merge class is parsed and stamped, and which rung (trust-grants
standard) a PR sits at when a supervised-sitting kickoff lists it. Companion to
`~/claude-toolkit/skills/session-handoff/SKILL.md`
([in-repo](../SKILL.md)) — moved verbatim from SKILL.md's steps 3 and 5.
`<standards>/trust-ladder.md` (config `trust_ladder_standard`, the classes, in the
core; resolved through `harness_root` — SKILL.md § Sources) §4 stays the normative
source for the classes themselves; `<standards>/trust-grants.md` (config
`trust_grants_standard`, in the instance) holds this setup's rungs and grants.
This file is the closer's parse-and-cite detail.

Read § *Merge-class per row* before stamping a ledger row, and § *The merge-cap
ruling* + § *Which rung a PR sits at* before emitting a supervised-sitting
kickoff.

## Merge-class per row (step 3)

**Merge-class per row (parse, don't guess).** Each queue row encodes its class
as a prefix in the `Constraints / gate` cell — `**<ceremony>** (<MC>`, ceremony
∈ {`light`,`full`}, MC ∈ {MC-0..MC-4} (`standards/delegation-loop.md` v2
§ ceremony tags; emitted by `chart-wave`, ticket T1). Extract with
`\*\*(light|full)\*\* \((MC-[0-4])` — **but that regex returns only the
*leading* tag; the effective class comes from the max-MC scan in the first rule
below, so code that later trusts the regex alone will mis-stamp a mixed cell as
its leading class.** Two parse rules:
- **Mixed-class cell → highest MC.** If the cell names more than one `MC-N`
  (e.g. "MC-2 refactor + MC-3 additive index migration"), record the **highest**
  — a PR that mixes classes is judged as its highest class (trust-ladder §4). The
  regex grabs the leading tag; scan the whole cell for the max.
- **Record the reviewer-verified FINAL class, not just the charted prefix.** The
  FRESH-context reviewer verifies the label as part of review; a ROLL may
  **upgrade** a class mid-flight on surprise (never downgrade). Stamp the class
  the reviewer confirmed at merge, and note any upgrade (`charted MC-2 → upgraded
  MC-3 at review`). A row with no parseable prefix (pre-T1 queues) is stamped
  `MC-?` with the class inferred from the change's surface per trust-ladder §4 —
  flag it rather than inventing a clean class.

## The merge-cap ruling (#92) (step 5)

- **The merge-cap line — cite the ruling; do not re-ask it.** trust-ladder §4
  cross-cutting rules, as ruled at session #92: the per-run caps
  (≤3 merges/run, ≤10/week/class) **bind machine executors only — bounded-auto
  explicitly, gated-apply by extension — and never cap Andrew's own
  recommend-rung merges**. So a sitting kickoff **states the PR count and the merge order and
  moves on**. It does NOT ask for a cap-lift election, split the sitting at
  three, or otherwise spend an election on a question the standard already
  answered: cite the §4 ruling instead. **What is
  still worth stating** is anything the ruling does not cover: an unusually
  large batch's own risk (order, conflicts, a live-reach merge), and the fact
  that merges by a **machine** executor stay capped exactly as §4 says. Get
  that mapping right — §4's own "executor per rung" line is the authority, and
  a governance miscite inside a template that future sittings paste verbatim is
  worse than having no template at all:
  - **recommend** = PR opened, **Andrew merges**. This is the rung a supervised
    sitting operates at, and the rung the caps do not touch.
  - **gated-apply** = the **interactive `/orchestrate` session** merges when the
    gate bundle is green. Capped — a machine executor.
  - **bounded-auto** = an **unattended runner** merges within caps. §4 and
    the trust-grants standard are explicit about how narrow this is. The core
    ladder's § 4 says
    *"Unattended (bounded-auto) merge authority exists only where this table grants it."*
    The trust-grants standard, which records the sealed slices, names them:
    *"where this table grants unattended (bounded-auto) merge authority, today that is the two sealed MC-1 slices and nothing else"*
    (dependabot-sweep, homelab-sweep).
    The § Unattended-executor deploy class is a **deploy** grant, cell by cell
    as earned — it confers no merge authority, and a sitting kickoff must not
    conflate the two.
  If a future amendment narrows or reverses the cap ruling, cite the amendment;
  never fall back to re-asking.

## Which rung a PR sits at, and why (step 5)

The three routes are different and §4 keeps them apart:

  - **MC-4** is the only class with a **recommend hard ceiling** ("never"
    reaches bounded-auto; no machine gate exists for the class).
  - **MC-3's hard ceiling is gated-apply, not recommend.** Its *current rung*
    (the trust-grants standard) is "gated-apply in eligible repos; **recommend** in live-consumed repos
    (the #19 serotine HELD precedent)" — so an MC-3 PR is at recommend
    **because of the repo**, not because of the class, and a repo leaves that
    state by earning it (the merge ≠ deploy precondition verified, then ≥3
    clean in-repo merges bootstrapped through the recommend rung).
  - **MC-3-with-recommend-ceiling** is a third, narrower thing: §4's
    split-ticket provision for the *code half* of a live-**sensitive** ticket,
    whose apply/arm half is MC-4 and never enters an AI queue. Do not reach
    for this phrase to explain an ordinary MC-3 — they look alike in a
    sentence and are not the same authority.
