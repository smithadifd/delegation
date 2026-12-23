The generic builder is not filesystem confined by its tools allowlist.

Tool allowlists do not restrict Bash arguments or filesystem writes.

Generic Sonnet and OMP builders do not run in Codex proper and are not sandboxed.

The builder's tools allowlist does not isolate it to its own worktree.

This builder type is not contained by its tools allowlist.

In the CU/CV lane, a builder launched with bare
`codex exec -s workspace-write` is confined to the documented writable roots.

Generic builders are not confined or sandboxed to their worktrees.

Generic builders are not confined and sandboxed by their tools allowlist.

Builders are confined to documented writable roots when launched in the CU/CV
lane with bare `codex exec -s workspace-write`.
