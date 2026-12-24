## Flow

**Execution owner:** the default CLOSE process runs this entrance once.

**Inherited-claim pre-check — BINDING, before step 1.** Before this close acts
on a factual claim carried by its kickoff, apply this check at this skill's
flow entrance. Re-verify every load-bearing inherited factual claim whose
stated as-of time is older than 48h at this skill's flow entrance. An unstamped
claim is the common case in prose kickoffs, and any claim with an unresolvable
as-of time counts as stale. Here, load-bearing means the claim would change the
close's scope, sequencing, a gate, a classification, or an ask to Andrew. The
load-bearing set includes counts, line pointers, open/closed assertions, and
every carried NEEDS-YOU banner entry. Read the live source and report each
mismatch before its dependent action as `inherited-claim: <claim> — kickoff
<old> → live <new> (<source>)`. The dependent action must use the live value,
not the kickoff value. When nothing moved, print `inherited-claim: checked <n>
load-bearing claims — no deltas`. This close-time pass follows ROLL's open-time
pass but is not redundant: a long sitting can cross the freshness window, and
live state can move during the sitting. The live recon below still runs in
full; this check makes inherited drift visible before it can shape the stamp
or banner.
When an inherited claim's live source is the SoT, page only its named section
with `python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot>
--queue <letters>`, `--roll <letters>`, `--sessions --last <N>`, or `--heading
'<exact ## heading prefix>'`; use `sot_rows.py grep` first only when the claim
does not name its section.


**Ride-along SWEEP spawn — BINDING, at close open (2026-09-01; `delegation-loop.md` § *Close-time mechanization* rule 1).** When this close ends a wave-closing session — a merge/deploy sitting, or any close landing a wave's merges — spawn the ride-along SWEEP as a pinned Sonnet subagent NOW, as this ritual's first act, not at the close's tail and never as kickoff prose for a later step to remember: the 2026-08-31 (GD)/(GE) incident dropped SWEEP #48 precisely because its spawn lived downstream of a close that never ran. The SWEEP runs concurrent with this close; its stamp appends after this session's own, its number re-checked against the SoT tail at its own write time. Spawn, never elect (foundry#105). A SWEEP session itself, or a close that landed no merges, skips this — the ride-along duty belongs to the session whose merges it rides.

