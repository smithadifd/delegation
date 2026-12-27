# Director Seat Protocol and Lifecycle

Date: 2026-09-15 · Status: **NORMATIVE** (Queue CW Row CW15, Sessions #365–#374, Andrew present)

A director seat is an interactive supervisory harness seat that oversees, unblocks, and sequences driver seats (CHART, ROLL, SWEEP, MERGE) without substituting for the driver's own builder/reviewer delegations or self-authoring policy.

## The Eight Numbered Elements

1. **INPUT:**
   - A director operates strictly on director-handoff state (its continuation packet `<scratch>/handoff-<seat>.txt`), seat status, scratch channel receipts, active duties, and standing safety rails.
   - It does not ingest entire codebase snapshots or raw review verdict files.

2. **CHANNEL:**
   - Communication with the directed seat is file-mediated via the scratch directory:
     - Asks: `<scratch>/ask-<n>.md`
     - Replies: `<scratch>/reply-<n>.md`
     - Handoffs: `<scratch>/handoff-<seat>.txt`
     - Draft stamps: `<scratch>/stamp-draft.md`
     - Terminal marker: `<scratch>/done`
   - Persistent file monitoring employs unmatched-glob safety (guards against unexpanded wildcards when checking for pending requests).
   - **Durable fallback:** if the cmux workspace a launcher created disappears from `cmux workspace list` while the seat's process stays alive, `read-screen`/`send` are gone for that seat entirely — there is no channel back to the workspace. Reach the seat instead over peer `SendMessage`, addressed by the name `ListAgents` reports for it (e.g. `chart-dc-89`): run `ListAgents` to find the seat's current name, then relay the same ask/reply pointer content through `SendMessage`. Recorded incident, root cause OPEN: `skills/launch-seat/references/08-known-failures.md`.

3. **DUTIES:**
   - At seat open, pull no live checkout. The checkout that runs the seats moves only on the operator's word, or under a grant that the seat's packet names, after main is green on that commit, with the old commit recorded first and a check after.
   - Answer driver questions strictly within Andrew's recorded consent and standing wave policies.
   - Direct fresh-workspace relaunches for continuation seats (never `omp -r`, which reloads stale context). Note that `launch-seat.sh` is interactive-only by design — an unattended caller never routes through it.
   - Count live OMP builders via `pgrep -f 'omp -p' | wc -l` (never print process args, which leak prompts). Never `pkill -f 'omp -p'` / `killall` — sibling lanes share the command shape; kill only a pid you created.
   - Verify that closing stamps, ledgers, and write-rails pass before accepting seat completion.
   - When the classifier denies a seat's Keychain-line commit, hand Andrew the line — never attempt a bypass.

4. **ELICITATION:**
   - Interactive native `AskUserQuestion` (or interactive OMP `ask`) is used only when Andrew has just written.
   - If Andrew is away: write the ask file inside the seat's `<scratch>`, then run `launchd-kit/elect.sh --scratch <scratch> <ask-file>` (or `notify-owner.sh`) in its own completed call, observe/print `discord-notify: ok (204)` or the printed failure, THEN open the Ask. A non-204 still opens the Ask. Bounded wait after the Ask is open (≤15 minutes). Never submit the ping and the Ask in one parallel tool turn.
   - If unanswered after 15 minutes: do NOT block execution indefinitely; fall back to safe defaults (HOLD, park, or mark OWED for the next attended sitting).

5. **RELAY:**
   - When Andrew replies, relay exactly one pointer line to the directed seat referencing the response file (`reply-<n>.md`).
   - Never inject arbitrary mid-tool content or override execution rails dynamically.

6. **RESIDUE:**
   - Capture dated, numbered, verbatim quotes for Andrew's decisions, accompanied by recommendations and an organized residue digest.
   - Maintain durable provenance across wave transitions.
   - Check the CLOSE process carries every lifted/skipped reply line in its one canonical stamp and completes its delivery before `done.txt`; the director launches/supervises the process or seats but never restamps.

7. **MODEL:**
   - Pinned high-tier reasoning model: Claude Opus (`claude-opus-5-5`), Codex (the pin in `references/codex-exec-form.md`), or Grok (`xai-oauth/grok-4.7`).
   - Never substitute weak or unreasoned models for the director role.

8. **LIFECYCLE:**
   - Supervise the seat through completion or context rail.
   - On context handoff, ensure the continuation seat launches with verified identity and clear handoff state (`launch-seat.sh` is interactive-only by design — an unattended caller never routes through it).
