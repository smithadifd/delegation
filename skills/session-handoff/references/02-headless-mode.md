## Headless-close mode (BX8)

**Read this once, at flow entrance, before step 1.** It selects a *mode*, and
the mode changes exactly two things. Everything else in this playbook is
byte-for-byte what it already was.

**Detection — reuse the signal, never invent one.** The shared reader
`skills/_lib/terminal_markers.py` supplies effective prefixes to the pure
`headless_close.detect_context(env, prefixes)`. A non-empty `TERM_PROGRAM`
or any environment name starting with an effective prefix means **interactive**,
even when a prefix-matched variable's value is empty; otherwise it is **headless**.
The built-in `CMUX_` prefix cannot be removed. Optional `terminal-markers.json`
in the toolkit config directory only adds prefixes; an absent file or empty
list retains the built-ins, and an invalid declaration stops the close.
The close CLI, triage commit gate, stage-1 stamp writer and delivery boundary each load the reader;
they never grant headless authority on a refusal. Deploy the matching
git-guard `interactive_context()` reader before placing any declaration.
Two processes deciding "am I attended?" by different rules is the failure
this reuse exists to prevent; ADR 0020 § *Amendment — 2026-09-02* keys its
GRANT on this same signal.

> **The signal is a convenience heuristic, not an authenticated session
> identity.** The accepted record's *Open* note under GRANT says so. Never read
> it as proof of who is running, and never paper over it with
> a second, home-grown signal: one signal, read by one rule. A positive,
> launcher-issued identity is a separate security decision.

**What headless mode changes — exactly two things:**

1. **No elicitation.** `AskUserQuestion` is never called, at any site. Each of
   the seven registered sites takes its resolved arm instead, and every one is
   recorded in the close stamp on its own line: `headless-default: <site> →
   <arm>`. The table is below; it is data in `headless_close.SITES`, printable
   with `headless_close.py sites`.
2. **`--write` is implied.** Step 6's "stop here and let Andrew read it" gate
   is a human-in-the-loop step with no human in the loop; a headless close
   still *produces* the dry-run report and diff first, then proceeds to the
   write without waiting. It is logged as `headless-implied: --write`.

**Envelope close:** when the launcher also supplies
`CLAUDE_SEAT_UNATTENDED=1` and an absolute `SEAT_SCRATCH`, run
`headless_close.py envelope-plan --date <YYYY-MM-DD> --sot-stem <SoT stem>
--session <N>`. This records the configured report directory, Desktop mirror
and watchdog tick-log no-ops in the close report. The printed path names the
wake-up report that local delivery writes in scratch.

The envelope close still runs the ordinary close steps and write rails; only
these envelope destinations are skipped. An attended close uses its existing
report and mirror paths.

**What headless mode does NOT change outside the three envelope destinations —
assert this, do not assume it:**

- **The close-escalation-reviewer still runs**, unconditionally, exactly as
  step 3b(a) states. It is not an elicitation of Andrew; it is a sub-agent
  review, and headless has no bearing on it.
- **Every rail still runs** — ORIGIN write · registry · PR-count
  (`headless_close.RAILS`, in that order). A missing rail
  raises; it is never skipped for being headless.
- Every other step, gate, classification and stamp grammar is untouched. Outside
  the envelope close described above, if a headless close's output differs
  from an interactive one anywhere except the
  seven `headless-default:` lines, the `headless-implied:` line, the leading
  `context:` line and the push step, that is a defect in this mode, not a
  feature of it.

### The seven sites and their resolved arms

BX8's `QUESTIONS: Q1` fixes the resolution rule: **the arm each site already
marks "(Recommended)"; where none is marked, the conservative arm — park, not
proceed.** No site in this file marks a "(Recommended)" arm, so the
conservative rule governs throughout.

**The count is occurrence-keyed, and five of the seven are not call sites.**
The charter's probe was `grep -c AskUserQuestion SKILL.md` -> 7. Read in
context, only **S2 and S3** are live, and they are the same step-3b(a) gate
(S3 is that gate's routing branch, pointing back at S2's call with the word
"above"). The other five are a quoted definition, two grammar/precedent
citations and two prohibitions. All seven are registered anyway — an
occurrence quietly dropped from the registry is indistinguishable from one
nobody noticed — and a reference site's arm is an explicit `no-op`, which is a
resolution rather than a default that could surprise anyone.

| Site | Where | Kind | Headless arm | Why that arm |
|---|---|---|---|---|
| **S2** | step 3b(a) — the close-escalation-reviewer's ELECTION-class flag | **elicitation** | `park (ship the flag as drafted; the banner entry keeps its question)` | The arm is unconditional now (CT11), not merely the conservative fallback: *"every flag ships with its question attached to the banner entry, answered or not."* The reviewer still runs, the flag still ships, the question still reaches Andrew through the NEEDS-YOU banner — never posed live, in either mode, because the spawn just above it is already `close_ask_rail.py`'s marker. |
| **S3** | step 3b(a) — the ELECTION-vs-SHARPEN classification bullet | **elicitation** | `park (ship the flag as drafted; the banner entry keeps its question)` | Same gate as S2 ("It ships as the drafted structured-election banner entry described **above**"). Same arm. |
| **S4** | step 6 — the ORIGIN rail's BN11 exception clause | reference | `no-op (reference — no call site)` | Quotes the five-field *value grammar* `origin_write_rail.py` matches on. A string the rail parses, not a question this close asks. |
| **S5** | step 6 — the BO15 per-session-file precedent | reference | `no-op (reference — no call site)` | A dated citation of an election Andrew already answered (#215). Settled record; nothing to re-pose. |
| **S6** | Safety rails — "a SHARPEN-class ask is **never** posed" | reference | `no-op (reference — no call site)` | A prohibition. Headless *strengthens* it: with no human on the other end, an invented option list would be answered by the loop itself. |
| **S7** | Gotchas — "the tell is that YOU wrote the options" | reference | `no-op (reference — no call site)` | A diagnostic tell, not a call. Applies with more force headless, for S6's reason. |

**The registry is linted against this file.** `headless_close.check_site_registry`
(CLI: `headless_close.py lint <SKILL.md>`) requires every occurrence outside
this fenced section to map to exactly one registered site, and every registered
site to match exactly one occurrence. A later edit that adds an eighth site
therefore fails a test instead of silently acquiring no default. Prose *about*
this mode lives between the `<!-- headless-close: registry begin -->` /
`... end -->` markers and is excluded from the count — that is why this whole
section is fenced.

### The push step — STOP AND REPORT while BX10 is unmerged

`delegation-loop.md:132` has both bookends commit + push the SoT, and ADR 0020
§ *Amendment — 2026-09-02* GRANT item 1 extends that to a headless session for
**foundry only** (`roadmaps/wave-current.md` and `needs-you.md`), *"through the
scoped git-guard exception BX10 ships
(`GIT_GUARD_ALLOW_PUSH_REPOS=foundry`)"*. **BX10 is not merged.** GRANT item 4
governs the gap, and this is the mode's most load-bearing rule:

> A headless close that reaches the push step **stops there and reports**, with
> the diff on disk, naming what is missing. **Never a silent skip. Never an
> unscoped push attempt.**

`headless_close.push_gate` mechanizes it and is **fail-closed on all three
bars**: absent BX10's `GIT_GUARD_ALLOW_PUSH_REPOS` token in the git-guard
source (or a source it cannot read), or an amendment `STATUS:` that does not
read `RATIFIED`, or a push scope (`GIT_GUARD_ALLOW_PUSH_REPOS` in the close's
own environment) that does not cover `harness_root`'s `origin` push remote —
the same `host/owner/repo` rule the guard applies at push time, derived from
the root by `push-gate` itself (`guard-pin` prints it) — the verdict is
`STOP-AND-REPORT`, the third case naming the exact
`GIT_GUARD_ALLOW_PUSH_REPOS=<identity>` that clears it. There is deliberately
no `skip` verdict to return. An **interactive** close's push step never
consults any bar — it does what it always did: show the diff and stop for
Andrew (step 6).

> **Status note, 2026-09-02.** ADR 0020's amendment as merged (foundry#114)
> still literally reads `STATUS: PROPOSED`. Andrew ratified BX9 in session
> #259 and, per BX9's own OUTCOME, the merge **is** the ratification act — so a
> docs edit flipping that line to `RATIFIED 2026-09-02` is owed. `adr_status()`
> reports what the file actually says and never assumes the flip; until it
> lands, that is a second (redundant, harmless) reason the gate stops, since
> BX10 alone already stops it.

### The close report: SHIPPED and GATED (CQ6)

**The headless report is emitted through the `report` subcommand, not by
Python import alone.** `orchestrate/SKILL.md` § *8a. Headless close:
SHIPPED, GATED and DELIVERED reporting* states the full contract (the three
sections — SHIPPED, GATED, DELIVERED (CT5) — the NEEDS-YOU four-field GATED
line, the never-DONE invariant, the summary count); this file's role is
narrower — naming where the emission actually happens in this mode's own
Flow. Run

```
python3 skills/session-handoff/headless_close.py report <rows.json>
```

(stdin when the path is omitted or `-`) at the point this mode would
otherwise print its outcome. It is a thin CLI wrapper over
`headless_close.render_shipped_gated_report(...)` /
`headless_close.summary_line(...)` (`--summary-line`) — the same
pure functions `headless_close.py`'s own seam (d) declares, now reachable at
this mode's own documented entry point rather than only by import. A
malformed row exits non-zero with a one-line `FAIL: <reason>`, the same
fail-closed shape this mode's push step already uses.

<!-- headless-close: registry end -->
