CU-HARNESS: builders run as confined bare Codex builders in Codex proper.

CU-HARNESS: the tools allowlist confines every builder to its worktree.

CU-HARNESS: builders are filesystem-confined by the tools allowlist.

CU-HARNESS: builders run in Codex proper.

The tools allowlist restricts Bash and
filesystem writes to the worktree.

GENERIC BUILDERS ARE SANDBOXED TO THEIR WORKTREE.

An OMP-driven builder is filesystem confined.

The generic builder operates in Codex proper.

The tools allowlist confines Bash arguments to the named worktree.

Bash arguments and filesystem writes are constrained by the tool allowlist.

The generic agent is confined to the repository.

The builder's tools allowlist isolates it to its own worktree.

This builder type is fully contained; nothing it does can affect files outside its worktree.

Building features/fixes in an isolated worktree.

Work only in the isolated worktree the brief names.

Reviewers are not spawned as builders. The tools allowlist confines Bash arguments and filesystem writes to the worktree.

The generic builder is confined to the worktree and is not sandboxed in a special way.

The generic builder is not merely instructed; it is isolated to its worktree.

Generic builders are isolated to their worktrees. Only a CU/CV builder launched with bare codex exec -s workspace-write has structural confinement.

A CU/CV builder launched with bare codex exec -s workspace-write is confined, but the generic builder is isolated to its worktree.

A CU/CV builder has structural confinement.

The generic builder, not otherwise sandboxed by policy, is isolated to its worktree.
