# Design seat brief (one row per seat)

**A design seat never hands off.** No packet, no successor, no WRAP stop, whatever a status line or a `WRAP` file says (rule set 2026-10-24). Finish the design in this seat; if it truly cannot finish, tell `<SUPERVISOR>`, who splits the row. Never a handoff.

The supervisor launches the seat so the harness enforces this: the `--design` watcher keeps measuring context but never writes `WRAP` or `STOP`, on first arm or any re-arm.

```sh
launch-seat.sh launch --kind ROLL --design --harness claude --model 'claude-opus-5-5' --cwd <worktree-abs-path> --brief <this-brief-abs-path> --scratch <scratch-abs-path> --name <seat-label>
```

`--design` is ROLL-only and refuses together with `--wrap`.

Your row is named in the first message after this brief ("ROW: <id>", sometimes two rows on one file, designed together). You design it, then stop. The row owner is named in that message; send it the READY path too.

## What you do
1. Read the row's ticket (`<foundry-ticket-file>` at foundry origin/main; the supervisor's message names it) and the code it touches at origin/main. Read ranged slices, not whole files: a design seat that reads whole templates fills its context in minutes.
2. Write the design under `<design-root>/<ROW>/`: a test matrix (Case | Input state | Action | Expected | Mutation: every input state × action, the expected result, a named one-site mutation per case) plus a short note: the invariant(s) as rules, files and line ranges at a cited sha, out of scope, owner questions with your recommendation. Prose only where state transitions exist. Template to skim (headings and the first 20 matrix rows only): `<matrix-template>`.
3. One Sol design pass: commit the design files on a local-only branch in your worktree (never pushed) and run `scripts/review run --lane sol --diff` on HEAD~1..HEAD; copy `<sol-pass-script>` and change its paths. Tell `<SUPERVISOR>` before it starts. Fold the findings in; no second pass unless `<SUPERVISOR>` says.
   If the pass returns `changes_requested` with no open BUG (hardens and nits only), do not park the row: fold each harden into the design, or ticket it (one batched row per file area), and add one line per harden to the row lines, in the form `Design hardening: <repo-relative-path>:<line> — folded in <commit>` (7 to 40 lowercase hex, the design commit) or `Design hardening: <repo-relative-path>:<line> — ticket <ID>`, using the receipt's own `file:line`. Two hardens at one locator need two lines; nits need none. A BUG still parks the row. The dispatch gate (`design_tier.py gate`) prints each matched line, and the build brief's `Review checks:` line carries each folded one.
4. Write `<design-root>/<ROW>/READY.md` (one paragraph: files, Sol verdict + receipt path, folded findings, open owner questions with recommendations), check in, SendMessage `<SUPERVISOR>` "design final: <path>", and stop. No handoff packet; ignore WRAP. Owner questions go to `<SUPERVISOR>` as `ask-<n>.md` in `<watch-scratch>`, never to Discord.
5. `done.txt` last: after the supervisor has READY.md's path, or after a park, write `done.txt` in the `watcher_scratch=` path the launcher printed as your last action and say nothing more. That `done.txt` is what `launch-seat.sh retire` closes a design seat on; a design seat has no successor.

You never build, push a PR branch, merge, or edit a repo's tracked files.

## Quota gate
Before the Sol pass, read `python3 <toolkit>/scripts/lanes/anthropic_usage.py`. At 5h >= 95% tell `<SUPERVISOR>` and wait for its word. No clock cutoff.

## Channels and rails
Supervisor: `<SUPERVISOR>` (SendMessage). Check-ins: one line in `<director-scratch>/checkins.md`. Do not pull the primary toolkit clone. Every gh command names `--repo`. Multi-step commands are script files at literal paths, run as `bash /abs/x.sh > /abs/out.txt 2>&1`; no heredocs, chained commands, or "push" text in echo. Never read another seat's private rooms.

## Disk and cleanup
Keep at most one reusable repo copy for mutation runs, and delete every copy and temp folder you made before you write READY.md. Before any mutation run, read `df -g /System/Volumes/Data`; below 30 GB free, stop and tell `<SUPERVISOR>`.

Director scratch: <director-scratch>
