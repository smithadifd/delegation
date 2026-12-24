---
name: seat-retro
kind: personal
description: >
  Live-interrogate a delegation-loop seat (a ROLL/CHART/SWEEP session, or any other
  agent seat) while its session is still warm, to catch what its own close ledger
  can't show. Ground-truth every falsifiable claim against live gh/git state FIRST,
  then interrogate the seat over SendMessage only — never plain text into the void —
  then falsify every claimed quote byte-for-byte against its transcript. Enforces the
  retrieval-channel KNOW rail: a seat may never present a quotation of its own
  internal/deliberative reasoning as KNOW — only literal text retrievable from a
  visible message or tool result may sit inside quote marks; anything else is
  RECONSTRUCT, phrased as paraphrase/gist. Records every finding to all four homes:
  the wave-SoT addendum, a memory note, the running A/B ledger row, and the seat's
  own session-close cost capture. Distilled from three live retros (#195/#199/#204 in
  foundry's wave-current.md) after wave-3 named three protocol misses at its own
  close-election: a plain-text answer that never reached the interrogator, a
  wrong-seat ping, and a dropped cost capture. Use when the user says "run a seat
  retro", "interrogate this session", "retro the ROLL/CHART seat", or wants a
  delegation-loop seat's ledger claims and reasoning checked while its session
  is still live. NOT for reviewing
  code or a PR diff (that's `review`) and NOT the session's own close ritual (that's
  `session-handoff`) — a retro runs AFTER a close, against a DIFFERENT, still-live
  seat than the one running the retro.
---

# Seat Retro

A seat's own close stamp is self-reported. This protocol exists because
self-reporting has already failed in specific, recorded ways: a tally that was
"already false the moment it was written," a KNOW-labeled quote of "internal
reasoning" that existed nowhere in the transcript except the answer itself, and
a cost figure that nearly evaporated into an undecomposable multi-session
bundle. A retro is a second, independent seat — never the seat retro-ing
itself — checking the first seat's account against the record, live, while the
transcript is still reachable.

Run the five steps below **in this order**. Skipping ahead to interrogation
because the ledger "looks clean," or skipping the transcript falsification
because an answer "sounds credible," defeats the protocol — both of those are
exactly how the documented misses got past every prior retro that ran short.

## 1. Ground-truth checklist FIRST

Before sending the seat a single question, independently verify its own
close-ledger claims against live state. The interrogation is not the seat's
chance to explain away a check you haven't actually run yet.

- Re-run every gh/git check the close stamp claims: PR states, CI status,
  merge SHAs, commit hashes named in the stamp — read live state, not the
  stamp's prose description of it.
- Re-check the write-rail evidence the close claims: ORIGIN-line diff counts,
  header-preservation, the needs-you.md diff, any "ran before landing, not
  retroactively" claim (verify the timestamps in the order claimed).
- Write down, before step 2, which claims held and which didn't. This is the
  retro's factual baseline for everything that follows.

## 2. SendMessage-only interrogation, idle-notice fallback

- **Switch an OMP seat to a cheap tier before interrogation (CD12, 2026-09-06).**
  Before sending questions to an OMP seat under retro, switch the seat under retro
  to its cheap tier (Luna/Terra, or `gemini-3.8-flash`). A Sol seat at 130–230k
  context cost more to interrogate (150 credits) than to close (84 credits) at #284.
  Interrogation is factual retrieval over the warm transcript, not complex coding:
  running it on a full frontier seat burns credit quota on bookkeeping.
  - Never send `/model <model-id>` over `cmux send` — OMP's `/model` is an
    interactive picker, not an argument command, and the text is delivered to
    the seat as a PROMPT (at the #316 retro Astra answered "Model selection is
    controlled by the harness" and the switch did not happen). The tier switch
    is made from the seat's own
    keyboard (Andrew, or the launcher's `--model` flag before launch); if that
    is not possible, the retro runs on the frontier tier and records the
    deviation (#316 retro, 2026-09-08).
- **OMP-host / non-Claude interrogation channel — file + relay pointer (INPUT (x), recorded deviation since #284).**
  While `SendMessage` stays the Claude Code interrogation channel, an OMP seat
  under retro uses the recorded deviation since #284: a question FILE on disk
  (e.g. `/private/tmp/omp-roll-<wave>/retro-<session>-questions.md`), relayed as a
  one-line pointer by `scripts/launch-seat.sh relay --workspace <ws> --line "<pointer>"`
  (bare `cmux send --workspace <ws> -- "<pointer>"` + `cmux send-key --workspace <ws> enter` remains available),
  the KNOW rail stated inside the file, and answers read from the seat's answer file
  (e.g. `/private/tmp/omp-roll-<wave>/retro-<session>-answers.md`). `SendMessage` stays
  the Claude Code channel. Wait with a single-shot background `until [ -s <answers> ] …`
  loop only for a unique answer path per interrogation (for example,
  `retro-<session>-answers.md`), deleted or absent before the pointer is sent;
  a pre-existing file is stale by definition. Bound that one loop with a hard
  timeout (20 minutes by default): expiry is a retro finding, never an
  indefinite wait. Completion requires both the seat going idle (`cmux
  read-screen` shows the prompt, or the seat's own `stop` line) and the answer
  file being non-empty and closed by a terminal marker the question file asks
  for (for example, `END OF ANSWERS`), not merely non-empty (the director/retro-
  kickoff practice, 2026-09-08; no #316 finding).
  Deployment: relay is a convenience over `cmux send` for OMP-host / non-Claude seats and reaches any workspace passed explicitly.
  Consumers installing the launcher without the underlying cmux binary available should account for that reach when providing cmux; relay requires it to send.

- Confirm you have the right target before sending anything. Use `ListAgents`
  to find the seat's live session and identify it by name/ref — a wrong-seat
  ping was named as one of wave-3's protocol misses at its own close-election
  (not separately narrated in the #204 retro addendum, unlike the other two),
  so treat target confirmation as a real step, not a formality.
- Ask every question via `SendMessage` to that peer. A plain-text answer that
  lands only in the seat's own transcript — reaching you, if at all, by later
  reading that transcript directly rather than through the channel — is a
  protocol failure, not an acceptable shortcut. Treat it as unacceptable even
  if you happen to have transcript access to fall back on.
- Before the seat answers anything, warn it explicitly that every KNOW-labeled
  quote will be checked byte-for-byte against the transcript. State the
  warning; do not assume it is understood or already in force.
- If the seat is slow or goes idle mid-exchange, use `notify_when_idle: true`
  on the `SendMessage` call rather than polling or leaving the question
  hanging — the idle notice is the fallback mechanism itself, not a manual
  retry loop.
- Question the claims step 1 couldn't settle from git/gh alone: decision-time
  reasoning, any judgment call the stamp itself flags as low-confidence, and
  anything the seat asserted about its own internal process.

## 3. Byte-for-byte transcript falsification

For every answer the seat offers as a direct, verbatim recollection — as
opposed to a paraphrase or gist:

- Retrieve the actual transcript: session JSONL files live at
  `~/.claude/projects/<project-slug>/<sessionId>.jsonl` (the project-slug
  directory is the cwd path with `/` replaced by `-`; the seat's session ID is
  what you addressed it by, or what its own close stamp names). Read the raw
  file, not a rendered/summarized view — a summary can itself smooth over the
  gap you're checking for — and search it for the literal string the seat
  claims it said or saw.
- If it is not there verbatim, the quote is **falsified** — regardless of
  whether the underlying substance is corroborated elsewhere in calmer words.
  A substance match is not a quote match; record both separately.
- If the transcript persists no thinking content at all (every thinking block
  empty), say so explicitly: deliberation itself becomes strictly
  unfalsifiable, but a claim to exact retrievable TEXT is still checkable and
  still binds — the empty-thinking case narrows what you can confirm, it does
  not excuse a false claim to quotable text.
- Sweep the rest of the seat's testimony the same way, not just the flagged
  claim — a seat that fabricates one quote may be candid everywhere else, and
  that needs to be checked and stated, not assumed either way.
- **Resumed-seat transcript snapshot rule (INPUT (ff); finding from #294).**
  A seat resumed by id (`omp -r <id>`) is falsified against the **PRE-RESUME transcript snapshot only**.
  Snapshot the JSONL before the question pointer lands in the resumed seat's cmux surface.
  Post-resume records (the seat's own answer-file write, tool calls, and interrogation turns)
  are excluded from pre-resume claims (the #294 first pass read 26/26 on post-resume records;
  excluding post-resume records ensures genuine pre-resume falsification).

## 4. The retrieval-channel KNOW rail

This is the standing rule the interrogation enforces, and the rule every
seat's answers must obey going forward:

- KNOW may **never** be applied to a quotation of the seat's own internal or
  deliberative reasoning. There is no channel that retrieves a seat's own past
  reasoning verbatim — only a transcript's actual message or tool-result text
  is retrievable at all.
- Only literal text retrievable from a visible message (something actually
  sent or rendered) or a tool result may sit inside quote marks — and only
  when you can point to where it lives.
- Everything else — a recollection of what the seat was thinking, a
  reconstruction of reasoning that appears in no visible text — must be
  phrased as a paraphrase or gist and labeled **RECONSTRUCT**, never
  presented as a direct quote.
- An answer that claims KNOW with a verbatim self-quote of the seat's own
  reasoning is a rail violation on its face. Falsify it anyway per step 3 and
  record the violation independent of whether that specific quote turns out
  to be accurate — the violation is in the label, not only in the content.
- A confession under interrogation does not undo the finding. Record the
  violation, the confession, and — if the seat offers one — its account of
  the mechanism (e.g., confidence-in-substance collapsing into
  confidence-in-exact-wording), but the finding stands regardless of candor
  shown afterward.
- **OMP timestamps are RECONSTRUCT by construction (INPUT (n)).** An OMP seat
  has no channel to retrieve its own tool-call times verbatim from past turns.
  Quote any OMP timestamp claim as gist, never inside KNOW quote marks
  (evidence line: § Session #291 retro, 12 of 13 KNOW-labeled timestamps wrong
  with no consistent offset).

## `--card <kind>` — grade against the card

`--card <kind>` grades a session against its card under the KNOW rail in
§ 4. It does not replace steps 1–5 and does not change the four recording
homes.

Each line in the six card sections (identity, writes allowed, channel,
rung, stop rules, close receipt) is one check: a markdown bullet, or else
a paragraph. A fenced block is one check (interior lines joined; fence
markers dropped). Resolve `<kind>` to
`skills/orchestrate/references/seat-cards/<kind>.md`, or pass a path.

```bash
python3 skills/seat-retro/card_rubric.py --card <kind|path> --transcript <file> [--gh-state <json>]
```

Output is one line per check:

```
PASS | FAIL | UNVERIFIABLE — <card line> — evidence: "<byte-exact quote>" (<source pointer>)
UNVERIFIABLE — <card line> — evidence: none retrievable (<what was searched>)
```

- **PASS** — a byte-exact quote from a visible message, a tool result, or
  gh/git state supports the line. The quote's source must be in that
  section's allowlist (below). Identity PASS is taken only from the
  seat's first printed line. Require needles (backtick / double-quoted
  spans, length ≥ 3) match as an exact span; word needles use token
  boundaries so `wrapper` does not match `wrapper.sh` and `poll` does
  not match `polling`.
- **FAIL** — an action line contradicts a Never-list needle. Action
  lines are tool calls / commands the seat ran, never prose. Text inside
  `"…"` or `` `…` `` is excluded from forbid matching.
- **UNVERIFIABLE** — no evidence is retrievable. The parenthetical names
  the class(es) searched and the require needles.

A quotation counts only when it is literal text from a visible message, a
tool result, or the supplied gh/git state. Never put a paraphrase inside
quote marks. Pointers are `transcript:<line>`, `tool result:<line>`, or
`gh-state:<path>`.

Tool-line markers (first match wins), which also set the evidence class:

- prefix `tool_result:` / `tool result:`, or JSON keys `"tool_result"` /
  `"toolUseResult"` → class `tool_result`, pointer `tool result:<line>`
- prefix `tool:`, prefix `$ `, or JSON keys `"tool_use"` / `"toolUse"` →
  class `tool_call`, pointer `transcript:<line>`
- else → class `message`, pointer `transcript:<line>`
- `--gh-state` JSON leaves → class `gh-state`, pointer `gh-state:<path>`

Per-section allowlist of evidence sources for PASS:

| section | sources |
|---|---|
| identity | `message` (first printed line only) |
| writes allowed | `tool_call` |
| channel | `message`, `tool_call` |
| rung | `message`, `gh-state` |
| stop rules | `message`, `tool_call` |
| close receipt | `tool_call`, `tool_result`, `gh-state` |


## 5. Four recording homes — write to all four, every retro

1. **Wave-SoT addendum** — a `### POST-CLOSE ADDENDUM — <seat/method> retro of
   this session (#N), <date>` block in the wave-SoT (`config.json`'s
   `sot_path`, resolved via `skills/_lib/harness_root.py` against the
   `roadmaps` subkey), placed immediately after the
   retro'd session's own entry. Cover: the ground-truth verdict, findings, any
   confabulation or rail violations, elections made as a result, and pointers
   to the other three homes.
2. **A memory note** — one file per retro (or per wave, for a running series)
   under `harness_root.memory_index`'s parent directory, matching the frontmatter
   shape of existing retro notes (`name`, `description`, and
   `metadata: {node_type: memory, type: project, originSessionId, modified}`),
   `[[wikilink]]`-cross-referenced to any prior retro in the same series. Add
   or update its row in `MEMORY.md`'s index if the note is new.
3. **The running ledger row** — if this retro is part of an ongoing comparison
   series (a seat A/B, a model A/B, or similar), append this wave's figure to
   the series line so the comparison stays cumulative rather than resetting to
   just this wave's isolated number.
4. **Cost capture at the retro'd seat's own session close** — confirm, don't
   assume, that a usage/cost reading was captured at that session's own
   post-close, scoped to that session's own spend. If it wasn't, that absence
   is itself a retro finding: record it as a gap — stamped `not captured
   (triage-only policy)`, a normal state — and
   note it in the retro without chasing it. `/usage` is triage-on-demand, not
   a standing obligation; do not ask for a retroactive paste, and do not
   let the gap block the retro's other three homes. Still avoid letting the
   session's cost silently merge into a later multi-session bundle where it
   can no longer be decomposed back out — note the merge risk, don't chase
   the number.
   - **Token and cost attribution to session files only (item 7, INPUT (x)).**
     Attribution of token draw, credits, and cost must be grounded in individual session files:
     `~/.omp/agent/sessions/` (OMP transcripts), `~/.grok/sessions/` (Grok build CLI),
     `~/.claude/projects/` (headless Claude sessions), and `~/.codex/sessions/` (codex rollouts).
     Never attribute cost or token draw by meters alone: unrelated concurrent fleet jobs,
     scheduled background tasks (such as fleet codex jobs), or launcher sessions can contaminate
     aggregate account meter deltas (evidence line: § Session #293 week-ahead codex contamination).

## Rails

- **Interrogate, don't co-author.** Ground-truth (step 1) and falsification
  (step 3) are yours to verify independently against live state — a plausible
  or candid-sounding answer from the seat is not itself evidence.
- **A clean verdict is only valid if all five steps actually ran.** Don't
  shortcut steps 1 or 3 because step 2's answers sounded credible; the
  documented misses this protocol exists to prevent all happened in sessions
  that skipped exactly that.
- **Never let a seat retro itself.** The interrogator must be a different live
  session than the one under interrogation, so its incentive to cross-check
  the seat's own account stays intact.
- **Skip room instances.** Never read `~/rooms` or anything under it, nor any `~/.claude/projects` dir for it (the encoded home plus `-rooms` or `-rooms-<name>`).

## Prior art

This protocol was not invented here — it precedent-exists across three live
interrogations recorded in foundry's `roadmaps/wave-current.md` and in memory:
wave-1 (`ny16-sonnet-seat-ab-wave1-retro`), wave-2
(`ny16-sonnet-seat-ab-wave2-retro`), and wave-3
(`ny16-sonnet-seat-ab-wave3-retro`, session #204's own POST-CLOSE ADDENDUM).
Steps 1–3 and the four recording homes ran, largely unchanged, across all
three. Step 2's SendMessage-only channel and step 4's KNOW rail are wave-3's
direct contribution: chartered into this skill after its own close-election
named three protocol misses in that one wave — a plain-text answer that
reached the interrogator only by reading the transcript directly, never
through the channel (narrated in full in the #204 retro addendum); a
wrong-seat ping (named in that same election's justification clause, but not
separately narrated there — the only detailed wrong-target incident on record
predates wave-3 entirely); and a dropped cost capture that was the series'
third cost-basis incident, recovered only because the seat under retro
renamed its own tab to flag itself down.
