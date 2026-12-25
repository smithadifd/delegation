# Second-harness builder seat form (Grok Build CLI, OMP)

The counterpart to `codex-exec-form.md` for a builder subprocess seat run
through a **second harness** sharing this machine with Claude Code — Grok
Build CLI (vendor-named client, headless mode) or OMP (multi-provider,
`omp -p`) — rather than through Codex. For Grok Build CLI, copy the matching
form; do not reconstruct it from memory. For OMP, use the executable composer
named in that section. **Reference material only: this file documents
the pinned invocations, it does not itself grant a standing dispatch lane**
the way the Codex-as-builder lane in `orchestrate/SKILL.md` § *Operational
mechanics* does — electing either client for a real row is a separate,
later decision.

Both forms below, and the measurements that produced them, are recorded
live in `spikes/omp-readiness-2026-09-02.md` (inside `<roadmaps>`) §§
*Verdicts 2*, *Addendum*, *Bucket verdict*, *Batch result* — that memo is
the authority on the exact flags; read it before touching either form, and
if this file and the memo ever disagree, the memo wins.

## Isolation properties — read before copying either form

Grok Build CLI's guard below is not a filesystem sandbox, and neither client
is structurally equivalent to a Claude `builder` agent type. OMP builders do
have the write-confinement wrapper pinned in the OMP section below. Read this
before treating either form as bounding a row's blast radius:

- **`--cwd` (both clients) selects a working directory, not a filesystem
  boundary.** The OMP form therefore wraps the whole client in `codex sandbox`
  workspace-write. That wrapper confines writes to the worktree, its computed
  Git common dir, its own git dir, and the invoking user's computed `~/.omp`;
  in a linked worktree every other worktree's git dir under
  `<common>/worktrees` stays read-only. Run the Grok Build CLI form only for
  work you would run without a filesystem sandbox.
- **The subagent guards — Grok's `--no-subagents`, OMP's `--tools`
  allowlist plus `overlay-deny-task.yml` — block the client's own
  NATIVE subagent/mailbox tool calls.** They are tool policy, not a sandbox.
  A Claude `builder` agent type is different **in kind, not degree**: its
  tool allowlist structurally omits the Agent tool. Do not treat
  the two as equivalent when choosing between them.
- **`--sandbox <profile>` (Grok Build CLI only, Q1, still open below)**
  is the control that would constrain the process at the OS level; no profile
  name has been pinned yet.

## Grok Build CLI

Use this when the builder subprocess is Grok Build CLI (`~/.grok/bin/grok`,
installed via `curl -fsSL https://x.ai/cli/install.sh | bash`; a `cmux`
shim on PATH ahead of `~/.local/bin` shadows nothing once `~/.local/bin`
leads). Headless mode is `-p`/`--single`; the prompt is a plain argument.

```sh
grok -p "<brief>" --output-format json -m grok-4.6 --cwd <worktree> \
  --no-subagents --disable-web-search --tools Bash,Edit,Glob,Grep,Read,Write \
  --max-turns <cap> --always-approve
```

- `-m grok-4.6` is the pinned model — the only two ids `grok models` lists
  are `grok-4.6` (default) and `grok-4.5`; OMP's own `grok-build` id is a
  proxy alias, not a Grok Build CLI model id (`-m grok-build` fails with
  "unknown model id").
- **`--tools <allowlist>` is REQUIRED, not optional — it is the
  security-critical value in this form under `--always-approve`** (§
  *Isolation properties* above: `--no-subagents` alone does not bound
  `Bash`). Every row's brief must supply a concrete list. **Grok Build CLI
  takes canonical PascalCase names, not the OMP lowercase set.** The stated
  minimum is `Bash,Edit,Glob,Grep,Read,Write`. Authority, local to this
  box, not a vendor URL: `grok --help` on grok 1.0.13 (`5e9a58528b76`)
  documents `--tools <TOOLS>` as "Built-in tools to allow
  (comma-separated)" and does not print the name list; the binary's own
  strings name `Bash` `Edit` `Glob` `Grep` `Read` `Write`; the #280 ROLL
  showed `--tools=bash,edit,glob,grep,read,write` exposed file tools but
  not the shell, and the re-spawn that ran used `--tools
  Bash,Edit,Glob,Grep,Read,Write` (`wave-current.md` § Session #280 STEP 5
  · § Session #283 POST-CLOSE ADDENDUM 1 item 3). Do not copy OMP's
  `bash,edit,glob,grep,read,write` onto this flag — that is a different
  client's namespace. A brief may narrow the six, but must never widen it,
  and must never leave the flag unset or pass it empty.
- `--cwd <worktree>` is a working-directory selection, not a sandbox — see
  § *Isolation properties* above; the same caveat applies here verbatim.
- The **served id is read from `modelUsage` in the JSON result**, not from
  the requested `-m` value: a measured run requesting `grok-4.6` was served
  as `grok-4.6-build` — a genuine request≠response echo, keyed per model in
  `modelUsage`, with per-model tokens/calls/cost attached. Read it there,
  never assume request==response for this client.
- `--disable-web-search` removes the network-search tool; `--always-approve`
  closes every interactive approval prompt so the row runs unattended. Both
  are load-bearing for a bounded row, but neither one bounds the process —
  the tool allowlist above is what does that work, within the limits §
  *Isolation properties* states.
- **`--sandbox <profile>` — open, DEFAULTABLE (Q1).** Grok Build CLI
  exposes a `--sandbox <PROFILE>` flag, but no profile names have been read
  from `grok inspect` as of this writing. Default: do not name a profile
  yet — leave this line open rather than guessing a value, and record that
  it is open wherever the form is copied. Reversible: add the flag once a
  profile name is confirmed; nothing above depends on it being set.

## OMP

Use this when the builder subprocess is OMP, on any of its provider lanes
(`xai-oauth`, the OpenAI ChatGPT lane, `google-antigravity`, ...). `omp -p`
is its headless print mode.

**`scripts/roll-queue.sh` is the only supported composition path.** The shell
forms below are last-resort reference material, not supported copy-and-launch
forms. Before using one manually, the operator must verify both fail-closed
checks that the executable composer performs: (1) resolve the worktree with
`pwd -P` and refuse it when the result is `/tmp`, below `/tmp`, `/private/tmp`,
or below `/private/tmp`; and (2) verify `codex` is available before emitting or
launching any builder argv, refusing rather than falling back to bare `omp -p`.
The composer also refuses a worktree whose own git dir (`git rev-parse
--git-dir`, resolved with `pwd -P`) is neither the common dir nor directly
under `<common>/worktrees/`. If any check cannot be completed, do not launch
the form.

```sh
worktree=$(cd <worktree> && pwd -P)
git_common=$(git -C "$worktree" rev-parse --git-common-dir)
case "$git_common" in /*) ;; *) git_common="$worktree/$git_common" ;; esac
git_common=$(cd "$git_common" && pwd -P)
git_dir=$(git -C "$worktree" rev-parse --git-dir)
case "$git_dir" in /*) ;; *) git_dir="$worktree/$git_dir" ;; esac
git_dir=$(cd "$git_dir" && pwd -P)
# :workspace makes the cwd's own git dir read-only, which wins over the
# common-dir write: a linked worktree also needs these two entries to commit.
own=(); [ "$git_dir" = "$git_common" ] || own=("$git_common/worktrees" read "$git_dir" write)
lane_filesystem=$(python3 -c 'import json,sys; a=sys.argv[1:]; print("{ " + ", ".join(json.dumps(p) + "=\"" + m + "\"" for p, m in zip(a[0::2], a[1::2])) + " }")' "$git_common" write ${own[@]+"${own[@]}"} "${HOME%/}/.omp" write)
codex sandbox -C "$worktree" --permission-profile lane \
  -c 'permissions.lane.extends=":workspace"' \
  -c "permissions.lane.filesystem=$lane_filesystem" \
  -c 'permissions.lane.network={ enabled=true }' -- \
omp -p --model <pinned id> --mode json --no-session --cwd "$worktree" \
  --tools=bash,edit,glob,grep,read,write \
  --config overlay-deny-task.yml \
  --no-skills --no-rules --no-extensions --no-lsp \
  --approval-mode yolo --max-time <cap> "<brief>" < /dev/null
```

When the pinned id is an `xai-oauth/` model, wrap that argv through the xai
pool gate (`--wait` so stdout, stderr, and exit pass through to the caller):

```sh
pool-gate.sh xai --cap 2 --log <file> --wait -- codex sandbox -C "$worktree" \
  --permission-profile lane \
  -c 'permissions.lane.extends=":workspace"' \
  -c "permissions.lane.filesystem=$lane_filesystem" \
  -c 'permissions.lane.network={ enabled=true }' -- \
  omp -p --model <pinned id> --mode json --no-session --cwd "$worktree" \
  --tools=bash,edit,glob,grep,read,write \
  --config overlay-deny-task.yml \
  --no-skills --no-rules --no-extensions --no-lsp \
  --approval-mode yolo --max-time <cap> "<brief>" < /dev/null
```

The executable ROLL composer is
[`scripts/roll-queue.sh`](../../../scripts/roll-queue.sh); it computes the same
roots, refuses a resolved worktree under `/tmp` or `/private/tmp`, and refuses
with `roll_queue_codex_missing` (exit 69) when `codex` is unavailable. It never
falls back to unwrapped `omp -p`. Judgment-seat launches are not wrapped.

- `--tools=bash,edit,glob,grep,read,write` is the measured builder guard
  (§ *Rails*, below) — it structurally removes `task` (subagent) and `hub`
  (mailbox) from the model's tool list; OMP's own print-mode enumeration
  confirmed exactly those six tools remain. This is the same shape as
  `agents/builder.md`'s own allowlist.
- `--config overlay-deny-task.yml` layers the deny overlay in this
  directory as a second, independent lever. **Measured:** an attempted
  `task` call is refused at policy (`Tool "task" is blocked by user
  policy`, `omp-readiness-2026-09-02.md` § *Verdicts 2* item 2(b)).
  The overlay's schema denies `hub`
  identically (`tools.approval: {task: deny, hub: deny}`); measure a refused
  `hub` call before relying on it. Use both levers per seat regardless
  — the allowlist and the overlay are defense-in-depth, not alternatives —
  and see § *Isolation properties* above.
- `--cwd <worktree>` is a working-directory selection, not a sandbox — see
  § *Isolation properties* above; the same caveat applies here verbatim.
- `--no-skills --no-rules --no-extensions --no-lsp` strip every surface
  that is not the bare tool allowlist above; `--no-session` keeps the run
  one-shot rather than resumable.
- `--model <pinned id>` — **always a concrete id at call time, never left
  as this literal placeholder.** OMP is multi-provider, so the id genuinely
  varies by which lane the row targets (`xai-oauth/grok-4.7`,
  `openai-codex/gpt-6.1-sol`, `google-antigravity/claude-sonnet-5-5`, ...);
  pin whichever one this row elects, per the model-routing standard
  § *Second-harness isolation & lane rules*.
- `--approval-mode yolo` is this seat's approval-mode default — it is what
  makes the tool allowlist and the deny overlay load-bearing rather than
  decorative, since nothing else in this form gates a tool call.

Probes are script files: Write at a literal absolute path, run exactly `bash /abs/x.sh > /abs/out.txt 2>&1`, Read the output.

### Layer 2 for an unattended OMP seat: `shellPath` → `sandbox-exec` (CX22)

E6 (A) closes part of the § *Isolation
properties* gap above for OMP specifically: OMP itself has no native
Seatbelt/bwrap/Landlock (prior-art research pass, `omp --help`
v18.1.19 has zero "sandbox" occurrences), but it exposes a `shellPath`
config key — the shell its `bash` tool spawns for every tool command,
default `$SHELL`. Pointing that at
[`scripts/unattended/omp-shell.sh`](../../../scripts/unattended/omp-shell.sh)
runs every tool command through a Seatbelt profile
([`scripts/unattended/omp.sb`](../../../scripts/unattended/omp.sb)) via
`sandbox-exec`, the same kernel-level primitive Codex (`-s
workspace-write`), Claude Code (`@anthropic-ai/sandbox-runtime`), and
Gemini CLI already use natively (ADR 0025 dual-layer;
the OMP row's `layer2` flips from `GAP` once
this is wired to a live seat and confirmed).

**This is a §3 config change to a live seat's OMP config — this repository
documents the line, it does not apply it.** For the `_unattended` seat's
OMP config:

```yaml
shellPath: <home>/code/claude-toolkit/scripts/unattended/omp-shell.sh
```

Replace `<home>` with the user's absolute home directory before saving this
config; OMP passes `shellPath` as a command path without shell expansion.

The wrapper itself needs two environment variables set on the seat before
OMP starts — `OMP_SANDBOX_WORKTREE` (the seat's worktree, write-allowed)
and `OMP_SANDBOX_TMP` (the seat's own scratch/tmp, write-allowed);
everything else is readable, network is denied by default (see the
profile's own header comment for the network stance and its rationale).
Missing either variable, or a missing profile file, is a fail-closed
refusal (`omp-shell.sh: refuse: ...`, non-zero exit) — never a silent
fall-through to an unconfined `$SHELL`.

**Scope: this wraps the shell OMP's bash tool spawns, not the `omp`
process itself.** The process-level half of the SandVault shape named by
E6 (A) — wrapping the unattended OMP *start line* itself in `sandbox-exec`
— is `pending-on: CX15 (#378)`: it belongs in
`scripts/unattended/seat-launcher.sh`, which does not exist on `main` yet.
See CX22's PR body for the exact deferred hunk and an honest note on where
that start line does and does not currently live in that script.

Once both this doc line is applied to a real seat's config **and** the
process-level wrap lands, the OMP seat's own lane tooling stamps its
`layer2` field from `GAP` to `"sandbox-exec (shellPath + start-line wrapper)"`
on the next §3 probe run
(`skills/orchestrate/references/codex-exec-form.md` § *`layer2`*).

## Rails (both clients)

- **Refuse if `<worktree>/.mcp.json` exists.** The executable check is
  `scripts/mcp-json-rail.sh <worktree>` (CC6 owns that script; this form
  only points at it — CC6 never edits this file). **Any nonzero exit
  refuses the row** (PR #283's fail-closed contract): exit 0 proceeds;
  exit 1 is `.mcp.json` present; exit 2 is a missing or uninspectable
  target. Until that script is on the tree, the equivalent gate is
  `test -e <worktree>/.mcp.json` and refuse on presence. Both clients
  mount project MCP by default (OMP: `mcp.enableProjectConfig`); a
  worktree carrying `.mcp.json` gets an MCP surface neither seat's tool
  allowlist accounts for. This is the recipe's own gate, not an optional
  precaution.
- **The Claude reviewer stays per row.** Whichever client builds, its
  adversarial reviewer is Claude — the model-routing standard
  § *Provider-diversity invariant*: a row's builder and its adversarial
  reviewer come from different providers, whichever way around, and the
  invariant binds per builder/reviewer pair, not per wave. A Grok Build CLI
  or OMP-on-xai/OpenAI/Google builder satisfies it against a Claude
  reviewer; a Claude reviewer never reviews a Claude-provider build under
  this lane (Antigravity-Claude is a candidate *review* seat, never a
  builder — same standard, § *Session seats*).
- **Per-row meter log line.** Before and after every row dispatched through
  either client, log `omp usage -p xai-oauth --json` → `.amount.used` (the
  SuperGrok Weekly Credits meter, `unit: percent`). It is an integer-percent
  meter: a `0` reading means usage has not yet resolved to a visible
  percentage point, not that the run was free — logging before/after every
  row is what calibrates tokens-per-percent the first time it does move.
- **403 stop rule.** A 403 on any lane of either client is a **stop, never
  a spoof retry** — no header-spoof, no client-impersonation workaround, on
  any lane, regardless of provider or account. Read the response for cause
  before deciding anything else; do not retry through a different
  presentation of the same request.
- **Start-line STOP rail (CD10, INPUT (w); OMP orchestrator seat only).** At session open, verify: cwd ==
  the resolved `harness_root` (read from a tool result, never the prompt's
  expectation) · hook is
  loaded · `## Session <prior>` is present in wave-current.md and `git -C <harness_root> status --short`
  is empty (no close still writing) · codex/google 5h < 60%. If any check fails,
  print the fix and do nothing else. Evidence line: #284 duplicate seat
  auto-switched to a temp dir when started from `~`, burning 19% of a window
  in an orphaned directory.
- **Spawner rail (CD10, INPUT (dd)).** An OMP orchestrator never launches `omp -p`
  children through `hub start` — use bash with `</dev/null --mode json --no-session`
  only. `hub start` remains legal only for `grok` and `codex`. Evidence line:
  ten zombie children at #285 hung on an open stdin pipe when spawned through `hub start`.
- **Research caps (CD10, INPUTs (ee)/(ff)).** Every researcher or spike subprocess
  must pass `--max-time <dur>` (e.g. `--max-time 8m`) on its argv — `--max-turns`
  does not exist in OMP 18.1.11. Only one researcher may run at a time. The
  leverage ranking for cost control is: research caps > context diet > driver model >
  reviewer model > lint model. Evidence line: #285 trial ran a 36-request
  "≤3 requests" loop without a time ceiling.
- **Close-time elections degrade (CD10, INPUT (z)).** A close-time or hub-child
  election must degrade to ESCALATE-AS-DRAFTED after a bounded wait. A hub child
  never poses an interactive `ask`. Evidence line: #284 hung for 36 minutes on a
  close-time ask from a detached hub child.
- **Close-from-evidence (CD10, INPUT (gg)).** A seat that hits `usage_limit_reached`
  or caps out mid-run still owes its session stamp — the next seat writes the stamp
  from `gh` PR heads and local transcripts/JSONL, never by attempting to resume
  or interrogate the dead seat. Evidence line: #285 dead-seat residual was
  cleanly reconstructed from evidence.
- **Seat-swap rule citation (CD2).** Under `usage_limit_reached` or any hard lane
  failure mid-run, a seat's replacement is read from § Per-role seat table's
  **Fallback order** column, never improvised in-run, and every swap is logged in
  the session stamp as `seat swap: <role> <from> → <to> · reason · <time>`.
  The cited paragraph is the model-routing standard § Seat
  contracts **as supplied by foundry#123** — this row depends on that PR;
  the citation is not already live on foundry `main`.
- **OMP / real-$HOME rail.** A builder never runs `install.sh --omp`,
  `omp config set`, or any OMP registration against real `$HOME`.
  OMP-touching verification runs only under the repository's sandboxed
  test harness (`test-install-omp.sh`) with its three stated rails, or
  with `HOME` pointed to a builder-owned scratch directory. `omp --help`,
  `omp config list`, and `omp agents unpack --dir <scratch>` remain
  allowed because they do not register against real HOME. The prohibition
  is the registration path against real HOME; those three read-only or
  scratch-dir commands are the only named exceptions. This is docs-only
  and has no runtime Seam.
- **Claude Code review-seat invocation and exact IDs (INPUT (g)).** Claude Code
  cells carry exact IDs: `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-2`,
  never an Antigravity alias, with this review-seat invocation:
  `claude -p --model claude-sonnet-5-5 --permission-mode bypassPermissions "<brief>" </dev/null > <file>` —
  ONE per bash call, launched detached, ≤ 2 running (through `pool-gate.sh` once
  CE1 lands; by hand until then) (evidence line: § Session #290, Antigravity
  quota burned instead of headless Claude; § Session #291, review pair lost to
  foreground wait kill).
- **Park WIP as a `wip:` commit, never `git stash` from a worktree (INPUT (h)).**
  Park WIP as a `wip:` commit on the branch, never `git stash` from a worktree
  (the shared stash stack; evidence line: § Session #290, two stashes
  cross-applied on the shared stack).
- **OMP timestamps are RECONSTRUCT (INPUT (n)).** OMP timestamps are
  RECONSTRUCT — a seat has no channel to its own tool-call times (evidence line:
  § Session #291 retro, 12 of 13 KNOW-labeled timestamps wrong with no
  consistent offset).
- **LAST re-attest rows build detached (INPUT (m)).** LAST re-attest rows that
  need a code edit build detached (a Grok builder from origin/main after all
  siblings merge) or the charter says in-seat explicitly (evidence line:
  § Session #291 addendum item (4), CD14 edits built in-seat).
- **The MERGE step names `scripts/merge-pr.sh` (INPUT (k)).** The MERGE step names
  `scripts/merge-pr.sh <PR URL> <full sha> --items ID[,ID]`. Read the full
  40-hex lowercase head SHA from `gh pr view <PR URL> --json headRefOid`
  immediately before the call; `--items` names the PR's ledger item ids.
  Optional `--remediation=JOB[,JOB...]` requires a standing grant. There is
  no by-hand merge fallback (evidence line: § Session #291, fabricated
  40-char SHA rejected by GitHub).
- **Fix-forward briefs point at the canonical form file (finding (l)).** A
  fix-forward brief points at the canonical form file and names the seat,
  never re-types an argv (evidence line: CZ14 r2/r3 lost time on a retyped
  argv).
- **Fix-round scope is closed.** Every fix-forward builder brief carries this line verbatim:

  FIX-ROUND SCOPE: Change nothing beyond what this brief names. If you conclude a further change is required, STOP and make no commit: report the change and why in the exact file named by `HANDBACK:` instead of making it.

- **Unattended fix-round history.** Render the fix-round draft with
  `python3 ~/claude-toolkit/scripts/mk-fix-brief.py <draft> <brief> --unattended`. The resulting
  brief says `History: make a new commit; never amend and never force-push. The orchestrator lands it with a plain push.` unless
  the row explicitly overrides it; pass that instruction with
  `--row-history '<row instruction>'`. Dispatch unattended fix rounds through
  `scripts/roll-queue.sh --unattended` with the same override, if any. Pass
  `--attended` to `roll-queue.sh` for an attended run.

- **Guard-row fix briefs carry the main→PR matrix on every round.** For any
  row editing dotfiles-core `executable_*-guard.sh`, the destructive-command
  policy, or `scripts/lib/sandbox-envelope.sh`, paste the following into the
  round-1 builder brief and every fix-round brief, even when the current round
  changes only tests or corpus data:

  > Run the full guard corpus against the `origin/main` version and this PR's
  > version. Paste the main→PR transition matrix verbatim: counts for every
  > from→to verdict and the name of every unintended main-deny→non-deny case.
  > A round that adds an unintended transition is a BUG. The reviewer re-runs
  > the matrix on the reviewed head in every round.

  In the dotfiles-core repository, run `DD3_BASE_SHA="$(git rev-parse origin/main)" bash .tests/differential.test.sh` for
  the destructive-command guard and policy. The other guard suites there are
  `bash .tests/git-guard.test.sh`, `bash .tests/exfil-guard.test.sh`, and
  `bash .tests/skill-load-guard.test.sh`; compare their per-case verdicts with
  the `origin/main` and PR guard versions. For sandbox-envelope, no differential
  corpus exists yet. From the checked-out PR head, use two temporary detached
  worktrees so the suite sources the library at each revision:

  ```bash
  review_tmp=$(mktemp -d)
  git worktree add --detach "$review_tmp/base" origin/main
  git worktree add --detach "$review_tmp/head" HEAD
  (cd "$review_tmp/base" && bash scripts/ci/run-suite.sh --marker 'ALL TESTS PASSED' -- bash scripts/tests/test-sandbox-envelope.sh) >"$review_tmp/base.log" 2>&1
  base_status=$?
  (cd "$review_tmp/head" && bash scripts/ci/run-suite.sh --marker 'ALL TESTS PASSED' -- bash scripts/tests/test-sandbox-envelope.sh) >"$review_tmp/head.log" 2>&1
  head_status=$?
  printf 'suite exit codes: base=%s head=%s\n' "$base_status" "$head_status"
  grep -E '^(PASS|FAIL):' "$review_tmp/base.log" >"$review_tmp/base.verdicts"
  grep -E '^(PASS|FAIL):' "$review_tmp/head.log" >"$review_tmp/head.verdicts"
  diff -u "$review_tmp/base.verdicts" "$review_tmp/head.verdicts"
  ```

  Inspect both suite exit codes and logs before interpreting the per-case verdict
  diff, then remove both worktrees with `git worktree remove`. This suite alone
  is a unit suite, not a differential.
