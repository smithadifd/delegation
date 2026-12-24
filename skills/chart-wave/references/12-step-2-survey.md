### 2. Fan out the READ-ONLY survey (one pinned sub-agent per cluster)
Print the `BINDING CONSTRAINT:` line from the brief at the head of the survey
header (or `BINDING CONSTRAINT: none named`). The fan-out and the eventual
queue size are scoped against this constraint.

Keep all file-reading OUT of the main context — the point is a distilled
ticket-list, not a context full of file dumps. Every survey read follows the
pin, read-only tool, ledger, bounded-digest, budget, and unavailable-pin STOP
contract in
[`skills/orchestrate/references/seat-read-delegation.md`](../orchestrate/references/seat-read-delegation.md).
Spawn one read delegate per cluster, **model pinned Sonnet** (the read-and-extract survey tier; an unpinned Agent inherits the session model) — `Explore` on Claude Code, Terra/Grok low on OMP, per that reference. Suggested clusters (adapt to the portfolio):

- **(a) Core roadmaps** — growth / agentic-maturity / harness-vNext / fleet (+ split the heavy set in two if large).
- **(b) Incubation / portfolio / dx-machine / retrofit-\*** — per-project and pre-ticket items.
- **(c) Design briefs** — first buildable slices vs open design questions, with the blocking decision named for each gated one.
- **(d) Memory index + topic files** — parked/owed/pending threads.
- **(e) Live `gh` state across repos** — open PRs (review candidates), open issues, recent merges (dedup).
- **(f) State ledger** — `python3 ~/claude-toolkit/skills/chart-wave/ledger_survey.py survey` prints ready ledger items with their current specs, including ledger-born rows with no roadmap block. `--roadmap-json <file>` lists roadmap candidates first and overlays known item status. The read is snapshot-consistent and read-only; a missing or unreadable ledger prints one `ledger survey skipped:` line and the other clusters continue.

Each agent returns latent work in **ticket shape**: `Title / Source (file:line) / Prompt (1–3 sentences, self-contained) / Size / Target repo / Gate hint`. Give every agent an explicit read-only binding ("do NOT edit, write, or run any mutating command").

**Bind the sharpening-brief exclusion into every agent whose cluster globs the roadmaps** (§ Sources): *"`sharpen-*.md` files are requirement briefs, not roadmap material. Read one ONLY if its first `**STATUS:` line reads `RATIFIED <YYYY-MM-DD>` with a real, non-future date and a filled-in payload; otherwise return it as `draft brief awaiting ratification — <path>` and extract nothing from it."* The glob is generic and the drafts live in the same directory, so an unbriefed agent returns an in-flight draft's contents as ordinary latent work and the ratification gate is bypassed a step upstream of where step 5 enforces it — the same class of miss as reading an asked-but-unanswered question as an answer.

**When the calibration binds, brief every agent with it** (step 0): the period's ranked outcomes and the tier of the projects in its cluster, with the instruction to surface work *toward those outcomes first* rather than whatever is most ticket-shaped, and to say plainly when its cluster holds nothing that serves them. This is the one lever against the harvest mechanism in § Calibration binding — an unbriefed survey returns the always-harvestable, which is how a wave drifts BAU without anyone choosing it. Under fallback (STALE / unratified / unusable), brief them as before and don't invent a direction to substitute.
