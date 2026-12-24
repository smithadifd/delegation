# Private consumers of the canonical Codex forms

The guard OMP lanes run is the hook module that `scripts/roll-queue.sh` passes with
`--hook`.

## `managed_hook_omp_adapter_absent`

Dispatch through `scripts/roll-queue.sh`, which composes that flag automatically.
An attended override is never the response to this reason.

The first response is always dispatch through `scripts/roll-queue.sh`,
which composes the flag automatically—never an attended override.

After every builder return, before accepting DONE: `scripts/roll-verify.sh --row <ID> --wt <worktree> --handback <handback-path>`; exit 2 = the row is not DONE — fix-forward round. Immutable row base B is the full 40-hex merge-base recorded before the first lane, outside every lane's writable roots (`<scratch>/dispatch/<row>.base`); later rounds never reread a mutable ref. Numeric fixes also require the protected launch record S/kind/M. Optional trusted `--diff-main` is elected before launch from independently observed upstream main, never a tracking ref, merge parent or hand-back. It scopes all whole-row scans to D=merge-base(M,HEAD), requiring B <= M <= HEAD, while B <= S <= HEAD still guards progress and counts stay S..HEAD. No M means conservative D=B. Evidence-only fixes waive only the zero-commit rule on an unchanged clean HEAD with fresh complete proof through the immutable protected snapshot; every other gate remains. The bare checker `--base B --handback <path>` remains a conservative whole-row check, not numeric fix admission.

Review and blind lanes (`scripts/lane-launch.sh --kind review|blind`, `scripts/claude-lane.sh --kind review`) cannot write the worktree or the git common dir, so a reviewer runs suites and mutations in its mutation copy under the hand-back dir, never in the worktree under review.

Builder commits must run the repository hooks: never use `git commit
--no-verify`. The return checker refuses a hand-back whose commit trail shows
that bypass.

Both consumers accept the additive optional `layer2` field: `managed_hook_prereq.py`
(the pre-spawn prerequisite checker) and `codex_builder_launcher.py`'s own
independent `_validate_confinement_evidence` gate.

**When the Codex 7d meter reads above STOP, the second lane is
`grok-review-form.md`** (`references/grok-review-form.md`) — the pinned
`omp -p --model xai-oauth/grok-4.7 --no-tools` form, not this one. Do not
improvise a substitute shape; copy the matching form.

- `gpt-6.1-sol` is the pinned id on this ChatGPT account, with `gpt-6-sol`
  as the launcher's one-shot fallback. The account-support 400 identifies a
  wrong model pin, not an outage.

## Policy ownership

`dotfiles-core` owns the source and applied policy; the toolkit checker only
reads and verifies it and contains no destructive-command parser.

## Guard corpus requirements

For a guard row from round 1 onward, put the following requirement in every
builder brief, including each fix-round brief, even when that round changes
only tests or corpus data:

> Run the full guard corpus against the `origin/main` version and this PR's
> version. Paste the main→PR transition matrix verbatim: counts for every
> from→to verdict and the name of every unintended main-deny→non-deny case.
> A round that adds an unintended transition is a BUG. The reviewer re-runs
> the matrix on the reviewed head in every round.

This applies to dotfiles-core `executable_*-guard.sh` and the
destructive-command policy, and to `scripts/lib/sandbox-envelope.sh`. In the
dotfiles-core repository, run `DD3_BASE_SHA="$(git rev-parse origin/main)" bash .tests/differential.test.sh` for the
destructive-command guard and policy. The other guard suites there are
`bash .tests/git-guard.test.sh`, `bash .tests/exfil-guard.test.sh`, and
`bash .tests/skill-load-guard.test.sh`; compare their per-case verdicts with
the `origin/main` and PR guard versions. For sandbox-envelope, no differential
corpus exists yet: run `bash scripts/ci/run-suite.sh --marker 'ALL TESTS PASSED' -- bash scripts/tests/test-sandbox-envelope.sh`
with `git show origin/main:scripts/lib/sandbox-envelope.sh` and again with the
PR version, then diff the per-case results to build the matrix. This suite
alone is a unit suite, not a differential.

## Confinement research and routing provenance

Per the E4 prior-art research pass, the
industry norm is per-harness OS-level confinement **plus** the OS-identity
boundary — never the identity boundary alone (ADR 0025's "dual-layer").
For OMP, the second layer reads GAP, not PASS, until CX22 wraps the OMP start
line in `sandbox-exec` (SandVault shape).

Three schema calls were lost at session #329 before the requirement for
`additionalProperties: false` and complete `required` lists was documented.

`max` was accepted on this account on 2026-08-19, but it is intentionally
outside the bound defaults until AZ3 rules on it.

## Account model provenance

Nine model ids were tested on this ChatGPT account on 2026-08-19. Only
`gpt-5.6-sol` worked; `gpt-5.6`, `gpt-5.6-codex`, `gpt-5.6-sol-mini`,
`gpt-5.4-codex`, `gpt-5.3-codex-spark`, `o3`, `spark`, and `sol` all returned
`400 invalid_request_error` saying that the model is not supported when Codex
uses a ChatGPT account. `gpt-5.3-codex` failed the same way on 2026-08-11, the
standing account-class precedent recorded in `standards/model-routing.md`.
On 2026-09-24, `gpt-6-sol` was accepted at high effort in a probe and two
builder rounds. `gpt-5.6` still returned the account-support 400:
`ERROR: {"type":"error","status":400,"error":{"type":"invalid_request_error","message":"The 'gpt-5.6' model is not supported when using Codex with a ChatGPT account."}}`.

`model-routing.md` § 95 forbids account-resolution for headless callers.

Do not use the `spark` alias. `codex-companion.mjs` maps it to
`gpt-5.3-codex-spark`, which also returns the account-support 400. That broken
mapping was confirmed by measurement, not inferred from the alias name.

## Local form history

- **#179 — nonexistent approval option.** `--ask-for-approval` does not exist
  on `codex exec` 0.147.0. The pasted form exited 2 and consumed a full cycle.
- **SWEEP #34 — misplaced repository bypass.** A pasted form treated
  `--skip-git-repo-check` as a general worktree option instead of the
  outside-a-repository exception. The missing context let the copy drift.
