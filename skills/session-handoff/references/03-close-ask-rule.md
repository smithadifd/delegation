## The close-ask rule holds in every mode, not only headless (CS10)

§ *Headless-close mode*, above, states this rule (bullet 1, `:217`) as
though it belonged to that mode alone. It does not: the rule is not
headless-specific — the close-escalation-reviewer's own flagged questions
(the S2/S3 gate, step 3b(a)) are never posed live, in ANY mode, at any site;
every one of them ships as a drafted banner entry instead. Headless is only
the case where nobody could answer even if the call were made; an
**interactive** close carries the identical obligation, restated here
because `:216-230` (above) states it for headless only.

**The S2/S3 gate itself never poses a live question, in either mode — it
takes the conservative arm unconditionally:** `park (ship the flag as
drafted; the banner entry keeps its question)`, and every one of the
reviewer's flags rides the NEEDS-YOU banner instead of a prompt. This is not
a NEW resolution invented for this section; it is S2/S3's own default (step
3b(a), above) — no longer conditioned on whether Andrew answers, and no
longer conditioned on headlessness either. Nothing is decided on Andrew's
behalf, and nothing waits on him: there is no post-spawn moment where a
question is live and awaiting his answer, in either mode, because the gate
that would have posed it never does.

`~/.claude/CLAUDE.md` § Working agreement (ADR 0020,
`foundry/decisions/0020-session-autonomy-recalibration.md`) rules directly
on why: *"Never hold a session open waiting; a ping that isn't
actionable-now is a defect."* An interactive close is not exempt from that
line merely because a human is nominally reachable — the live #339 failure
was an INTERACTIVE `--write` close with nobody attending,
blocked on a serotine-registry question whose default was obvious
(`wave-current.md` § Session #339's reconstruction stamp; memory
`blocking-ask-inside-close-write-killed-339`).

`close_ask_rail.py` (§ *Write-back*, step 6, below) makes this mechanical in
BOTH modes: given the closing session's own transcript, it FAILs on any such
tool-use found after the escalation-review marker — the same
`close-escalation-reviewer` spawn step 3b(a) already runs unconditionally,
in every mode. It does not distinguish headless from interactive; the
marker and the rule are the same either way, which is the point.

