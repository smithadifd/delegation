# Unattended confinement broker

## Trust domains

The `claude`, `omp`, or `codex` harness process is the **unconfined broker**
relative to its confined execution domain. The confined domain is **every
process it spawns**. For excluding-principal seats, the broker and descendants
also run as the excluding macOS user, so ordinary filesystem permissions still
deny access to the owner's home (written `~/` from the owner's account);
“unconfined” means the broker is the only process allowed
to retain the lane's model transport, not that it acquires the owner's rights.
For Codex `workspace-write`, the harness owns the Seatbelt transition and the
launcher owns descendant-tree shutdown.

An unattended lane starts only after its per-harness `confinement-evidence/1`
record says `denied`. The schema is a closed contract of exactly seven fields:
`schema`, `harness`, `principal`, `probe`, `result`, `checked_at`, and `details`;
missing or extra keys refuse startup. Missing, stale, `wrote`, or `error`
evidence also refuses startup. The evidence is a prerequisite, not the
enforcement mechanism: OS identity permissions confine Claude/OMP, while Codex
keeps its existing `workspace-write` Seatbelt profile.

## Broker interface

There is no general RPC endpoint and no arbitrary-command escape. A confined
builder returns worktree files and a structured result. The root orchestrator
classifies the proposed action with the destructive-command policy, invokes
only the fixed command below, and records its status. Git commands additionally
cross the durable Git-state guard; a REFUSED latch requires attended review.

| Operation | Fixed broker command used today | Performer and returned data |
|---|---|---|
| Push | `python3 skills/orchestrate/git_state_guard.py git --state <state> --control <control> -- push <remote> <refspec>` (equivalently, the documented `git_state_guard.py git -- push` interface) | Root orchestrator after verification; exit status and Git output only. |
| Create PR | `gh pr create --repo <owner/repo> --head <branch> --base <base> --body-file <file>` | Root orchestrator tool call after guarded Git; PR URL/number only. |
| Edit PR | `python3 skills/orchestrate/pr_body_edit.py <pr> --repo <owner/repo> --body-file <file>` or `python3 skills/orchestrate/pr_body_edit.py <pr> --repo <owner/repo> --append <file>` | Root orchestrator tool call; the helper performs `gh pr edit` and preserves draft state. |
| GitHub reads | `gh pr view <pr> --repo <owner/repo> --json <fields>` and `gh run view <run> --repo <owner/repo> --json <fields>` | Root orchestrator; requested JSON fields only. |
| Keychain read | `security find-generic-password -s <service> -w` | Root orchestrator or an existing owner launcher; the secret stays in broker memory and is never returned to the confined domain. |
| 1Password read | `python3 launchd-kit/op-resolve.py --env-file <file> -- <fixed-command>` (legacy launchers use bounded `op read <op-ref>`) | Existing owner launcher; only the fixed child receives resolved values. |
| Model API egress | `claude -p ...`, `omp -p ...`, or `codex exec ...` | The harness broker; model response/result files only. Descendant shells receive neither API credentials nor independent network egress. |

The destructive-command classifier remains defense A. The broker does not
turn a model-authored string into a shell command, accept paths outside the
declared worktree/evidence roots, or return credential bytes. Shared Git common
directory access remains detection, not filesystem-level prevention: Codex's
whole-common-dir `--add-dir` grant is watched and latched by the guard.

## Credential, network, and IPC boundary

Confined descendants get no keychain/1Password tokens or model API keys in
their environment. Network is denied to descendants; model traffic terminates
in the harness broker. A Seatbelt profile for this boundary must default-deny
filesystem writes, network and each of these IPC channels:

- `mach-lookup`, including Keychain/security services;
- `ipc-posix-*` shared-memory and semaphore channels, plus Unix-domain sockets;
- Apple Events/`osascript` application control;
- pasteboard services and GUI clipboard access.

No Apple Events, pasteboard, Mach service, POSIX IPC, inherited file descriptor,
or Unix socket is a broker transport. The allowed interface is ordinary child
stdin/stdout/status plus files inside the explicit writable roots.

The excluding seat cannot modify the owner-controlled launcher, policy, probe,
or Git-state guard. Those files are readable/executable inputs outside the
seat-writable `home`, `work`, `tmp`, and `logs` subtrees. A missing or writable
helper is an unattended-start refusal, not a reason to copy it into a writable
directory.

## Harness evidence and limits

The [elected design red-team](https://github.com/smithadifd/claude-toolkit/blob/986a361a3fef826034feb470d252e2babaacbd36/docs/confinement-design-brief.md#6-per-harness-feasibility-table)
recorded that OMP 18.1.19 exposes no sandbox, the Claude Code builder sandbox
scope is **UNVERIFIED**, and Codex `workspace-write` is Seatbelt-confined while
its descendant lifecycle was open. The Codex lifecycle reproduction and
persistence guard originated in
[claude-toolkit#358](https://github.com/smithadifd/claude-toolkit/pull/358);
the launcher now closes the catchable-interruption process tree path. These
facts justify excluding-principal seats for unattended Claude/OMP lanes and
retaining Seatbelt only where Codex already has it. Attended seats are
unchanged.

## Decisions

D7: chose a two-file durable Git-state/control schema whose state transitions `initialized` → `armed` → `verified` → `consumed` and latches `refused`, while control binds the canonical paths, mirrored state, identity, device/inode, and hash, over a single mutable state record because replacement or tampering must remain detectable across process boundaries and block guarded Git — reversible by a versioned two-file schema migration after attended review.

D8: chose persisting the numeric UID, username, and full absolute sentinel paths in confinement evidence over pseudonymous principals and path hashes because the seat owner and launcher/orchestrator need attributable proof for the exact protected targets; only those operators and the local gate read it, and retained JSONL can be reversibly redacted for sharing by replacing those fields and paths with stable tokens while keeping the local original, with the numeric UID, username, and full absolute sentinel paths living inside the `details` string to keep the seven-field schema stable — reversible by a versioned evidence-schema change.

D9: chose plist `RunAtLoad` false, `ProcessType` `Background`, no `KeepAlive`, and no resource limits over boot launch, automatic restart, or template-level resource caps because an owner-controlled scheduler should produce fail-visible one-shot runs while lifecycle and limits remain launcher policy — reversible by a supervised template edit and rerender.

D10: chose "network denied to descendants; model traffic terminates in the harness broker" over descendant model/API egress because credentials and arbitrary exfiltration paths must not enter the confined execution domain — reversible by adding a separately reviewed fixed broker operation with equivalent credential isolation.
