# Launch-seat and Claude Code's folder-trust dialog

## Mechanism

Claude Code's folder-trust dialog is an interactive-session-only gate. It is
per-directory, and the directory that gets keyed depends on how the session
started (Claude Code Docs, [Configure permissions § Project allow rules and
workspace trust](https://code.claude.com/docs/en/permissions#project-allow-rules-and-workspace-trust)):

- Inside a git repository, Claude Code keys trust on the **git repository
  root**.
- Inside a [worktree](https://code.claude.com/docs/en/worktrees), it keys
  trust on the **main checkout's root**, not on the worktree's own path —
  the same rule saved permission rules already follow.
- Outside a repository, it keys trust on the literal directory the session
  started in, and that trust *does* cover every subdirectory underneath —
  "each covered subdirectory then counts as a folder whose parent you
  trusted."
- Started in the home directory, trust is held for that session only and
  never written to disk.
- The docs state this plainly: "Claude Code shows the trust dialog in
  interactive sessions only. A `claude -p` run or an SDK session never shows
  it, and trusting a parent folder doesn't count for these rules."

`launch-seat.sh` reads `grep -n trust scripts/launch-seat.sh` → 0 hits today:
the launcher has no trust-awareness of any kind. Its `--worktree
<repo-checkout>:<new-path>` flow (`scripts/launch-seat.sh:418-434`) runs `git
-C "$repo" worktree add -b "$branch" "$cwd" origin/main` and then, for a
`claude` harness seat, sends a real interactive `claude --model <id>` command
into a cmux terminal at that `$cwd` (`:450-452`) — `-p`/`--print` is one of
the flags the launcher explicitly refuses (`:479-483`), so every seat it
starts is exactly the kind of session that *does* show the dialog.

**The row's framing that a trusted parent under `~/work/` would matter is a
misconception the evidence rules out.** `~/work/` itself is not, and cannot
be, a `~/.claude.json` `projects` entry for a worktree's cwd, because
worktree trust is keyed on the *main checkout's* git root, not on any
ancestor of the worktree path. Reading the allowed one-liner over
`~/.claude.json` today shows exactly 4 `projects` entries. The paths below
are relative to the user's home:

```
~/code/claude-toolkit -> {'hasTrustDialogAccepted': True}
~/code/foundry -> {'hasTrustDialogAccepted': True}
<the other foundry checkout, not code/-prefixed> -> {'hasTrustDialogAccepted': False}
~/work/r3-gate/throwaway -> {'hasTrustDialogAccepted': True}
```

`git worktree list` inside this checkout shows dozens of linked worktrees
under `~/work/...` (this row's own worktree included, whose
`.git` file points at `~/code/claude-toolkit/.git/worktrees/...`)
— none of them has its own `projects` entry. That is consistent with, and
corroborates, the documented rule: trust for all of them resolves to the one
`~/code/claude-toolkit` entry, which is already `true`. The one
non-worktree entry, `~/work/r3-gate/throwaway`, is a plain
directory outside any repo and got its own key, as the "outside a
repository" rule predicts.

This also reframes the kickoff finding: a new-folder seat should *not* hit
the dialog when `--worktree`'s `<repo-checkout>` argument is already
trusted. The most likely way the dialog still fired is that `<repo-checkout>`
named a checkout that is not (or is no longer) trusted — the other, non-`code/`-
prefixed foundry checkout is sitting at `hasTrustDialogAccepted: False`
right now, a live example of exactly that state. See `## Open` for what only
a TUI run can confirm.

## Reproduction

Throwaway, non-interactive probe (never a real seat, never a real brief):

```
PROBE_DIR="$(mktemp -d)/probe" && mkdir -p "$PROBE_DIR" && cd "$PROBE_DIR" \
  && timeout 60 claude -p --model claude-haiku-4-5-20251001 "reply OK" < /dev/null
```

Result: printed `OK` immediately, exit 0 — no dialog, no hang, confirming
`-p` is exempt from the trust check exactly as documented. The allowed
one-liner was run over `~/.claude.json` before and after: the `projects` key
set was byte-identical (`diff` exit 0, still the same 4 paths above) — the
probe directory got **no** entry at all. `-p` mode is not merely silent
about trust, it appears not to persist a trust record for the directory
either, so there is nothing left behind for NY-157-style cleanup from this
specific probe.

This also means `-p` cannot be used to reproduce the dialog itself — by
design it never shows one. Reproducing the actual hang would require a real
interactive `claude` TUI session in an untrusted worktree, which this
investigation's rails forbid (never launch a real seat). That gap is
recorded under `## Open`.

## What ~/.claude.json records

Under the top-level `projects` key, one entry per trusted directory path,
each holding at minimum `hasTrustDialogAccepted` (boolean) plus other
per-project state not examined here (never read past key names and trust
booleans, per this investigation's rails). No entry exists for a directory
that has never been visited in an interactive session and no entry exists
for a worktree path distinct from its main checkout — trust for a worktree
is resolved by walking to the main checkout's key, not by writing a
worktree-specific key.

## The ONE recommended change

Add one validation check to `scripts/launch-seat.sh`'s `--worktree` branch,
immediately after `repo_abs` is computed (`:426`, before the `git
worktree add` call): read `~/.claude.json`'s `projects["$repo_abs"]
.hasTrustDialogAccepted` the same way this investigation did (a bounded
`python3 -c` one-liner, not a full parse-and-reuse of the file), and
`refuse launch_seat_worktree_repo_untrusted` with a message naming
`$repo_abs` and pointing at the one-time fix (visit that checkout
interactively once and accept the dialog, or hand-set the key in
`~/.claude.json`) when it is missing or `false`.

Why this is the smallest change: it adds no new flag, no new dependency, and
no change to how any seat is started — it only turns today's failure mode
(the seat launches, the TUI blocks on a dialog, the auto-mode classifier
refuses the keypress that would answer it, and the seat hangs invisibly)
into an immediate, loud refusal at launch time, before cmux ever opens a
workspace. It encodes, as an enforced check rather than tribal knowledge,
the one convention the mechanism above actually requires: `--worktree`'s
`<repo-checkout>` argument must always be a checkout that has already been
trusted interactively at least once.

What it does NOT solve: it does not pre-trust anything, and it does not help
a plain `--cwd` (non-`--worktree`) directory that is itself new and outside
any already-trusted repository or already-trusted outside-repo parent — that
case still needs one human to sit at a real TUI once and accept the dialog
(or someone to hand-set `hasTrustDialogAccepted` for that exact path). It
also does nothing for a checkout whose trust regresses after the fact (the
other-foundry-checkout case above) beyond naming it clearly instead of
hanging on it silently.

## Not recommended

- **Switch the seat's start line to `-p`/`--print`.** Confirmed exempt from
  the dialog, but `launch-seat.sh` already refuses `-p`/`--print` by design
  (`:479-483`) — CHART/ROLL/MERGE/SWEEP/continuation seats need a live,
  multi-turn interactive session with receipts, not a one-shot reply.
- **Use `--dangerously-skip-permissions` / `bypassPermissions` mode.** Also
  already a forbidden flag (`:479-483`); it skips far more than folder
  trust — all permission prompts, including protected-path (`.git`,
  `.claude`) writes — a much larger blast radius than this problem needs.
- **Have the launcher write `~/.claude.json` itself at launch time.** The
  docs frame hand-setting `projects["<path>"].hasTrustDialogAccepted` as a
  manual, one-off troubleshooting step, not a machine-driven default; having
  an unattended launcher mutate global Claude Code state on every run is a
  bigger and less reversible surface than a launch-time refusal, and this
  investigation's own rails forbid writing that file.
- **`--add-dir <path>` / `permissions.additionalDirectories`.** Grants file
  access to a secondary directory inside an already-running session; it does
  not change the primary working directory's trust status and does not
  apply to the directory the seat is actually started in.
- **Rely on `~/work/` as a "trusted parent."** Ruled out directly by the
  mechanism: outside-repo parent-directory trust only applies outside a git
  repository, and `--worktree` cwds are always inside one.

## Open

Only a real interactive TUI run (explicitly out of scope for this
investigation) can confirm: (1) that a worktree cut from an
already-trusted checkout truly never shows the dialog in the installed
Claude Code version — the docs describe current behavior but this
investigation could not exercise the TUI path itself; (2) the exact
checkout the (M) kickoff finding's seat was cut from, to confirm it lines
up with an untrusted-checkout explanation rather than a different failure
mode; and (3) whether the recommended launcher check's exact refuse message
and one-liner shape are what the next builder row should ship verbatim.
