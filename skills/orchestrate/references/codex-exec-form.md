# Canonical `codex exec` forms

The one copy to cite from kickoff prose and operator guidance. The builder form
was executed end to end on 2026-08-21 against codex-cli 0.147.0 on a paid
account; every option in the second-review form was confirmed in that
version's help. Copy the matching form; do not reconstruct it from memory.

## Worktree builder

Use this when Codex must edit and commit inside a macOS worktree. `<tier>` is
chosen by the caller. Keep the prompt as an argument and close stdin.

Immediately before every builder dispatch, run the toolkit's single managed
hook prerequisite checker in the same shell conditional as `codex exec`. Every
run that reaches state computation prints this ordered interface:
`prereq_state: installed=<y/n> elected=<y/n> attended_override=<consumed|none> unattended=<ready|refused:<reason>>`.
The four prose descriptions are installation, verified elected configuration,
attended exception, and unattended readiness; the printed keys are exactly
`installed`, `elected`, `attended_override`, and `unattended`. Pass the active
harness explicitly. For an attended dispatch, exit 0 remains the proceed
signal — printed as `managed_hook_ready` when the engine is installed, or as the
`attended-override:` + `attended_override_consumed:` pair when a committed stamp
is consumed; either way only exit 0 reaches the launch.

For an OMP orchestrator seat, pass the running OMP process argv as a JSON array
captured from that process (not reconstructed from the configured hook path):
replace the first command below with the same checker invocation using
`--harness omp --running-argv-json '<actual running OMP argv as JSON>'`, while
retaining the `&&` composition.

Any non-zero result is a hard refusal to spawn and prints
`refuse_builder_spawn: <reason>`. Reasons are
`managed_hook_source_absent`, `managed_hook_source_stat_failed`,
`managed_hook_source_symlink`, `managed_hook_source_not_regular`,
`managed_hook_source_unreadable`, `managed_hook_source_race`,
`managed_hook_absent`, `managed_hook_stat_failed`, `managed_hook_symlink`,
`managed_hook_not_regular`, `managed_hook_not_executable`,
`managed_hook_unreadable`, `managed_hook_race`,
`managed_hook_settings_absent`, `managed_hook_settings_unreadable`,
`managed_hook_settings_stat_failed`, `managed_hook_settings_symlink`,
`managed_hook_settings_not_regular`, `managed_hook_settings_race`,
`managed_hook_settings_unparseable`, `managed_hook_unwired`,
`managed_hook_wiring_unelected`, `managed_hook_wiring_shadowed`,
`managed_hook_harness_unparseable`,
`managed_hook_omp_argv_unparseable`, `managed_hook_omp_adapter_absent`, the
`--harness omp` reasons below, and the exact byte-divergence reason
`managed_hook_drift`. Never fall back or
install/copy a missing or drifted file.

Without `--source`, every harness that reads a source (all but `--harness omp`)
takes it from a local setting the owner provisions beside the policy pin:
`/Library/Application Support/harness-core/managed-hook.source`, exactly one
line ending in one newline that holds an absolute path or a `~/` path, with
segments of `[A-Za-z0-9._-]` and no `.` or `..` segment. The file and every
folder above it must be root-owned, not symlinks, and writable by neither
group, world nor the checking user, the same rules as the pin. Otherwise the
check refuses with `managed_hook_source_setting_absent`,
`managed_hook_source_setting_stat_failed`,
`managed_hook_source_setting_symlink`,
`managed_hook_source_setting_not_root_owned`,
`managed_hook_source_setting_writable`,
`managed_hook_source_setting_not_regular`,
`managed_hook_source_setting_unreadable`,
`managed_hook_source_setting_race` or
`managed_hook_source_setting_malformed`. No attended override covers these,
and no built-in path stands in. An absent setting (the file or a folder above
it does not exist) is recorded as a missing source is: with `--harness claude`
a passing `rails` guard (below) clears it, and otherwise it refuses as
`managed_hook_source_setting_absent`. Every other setting reason refuses
outright, rails or not. `--source` wins and leaves the setting unread.

With `--harness claude`, the harness-core `rails` plugin's destructive guard
also satisfies the check when the private guard above is not installed and
wired. It needs exactly one `rails@<marketplace>` set to `true` in
`enabledPlugins` of the home folder's `.claude/settings.json`, and no value but `true` for that
key in any `<folder>/.claude/settings.json` or `<folder>/.claude/settings.local.json`
it reads; a `false` there leaves rails not enabled, and a project `true` does
not enable a plugin user settings leave off. Claude Code applies project
settings at the session's project root, which a Bash command run in a
subfolder cannot see, so the checker reads `--project-dir` and every folder
above it. Without `--project-dir` it reads the current directory and every
folder above it, plus `CLAUDE_PROJECT_DIR` and every folder above it when that
is set. Claude Code documents that variable for hook commands
(https://code.claude.com/docs/en/hooks), not for Bash tool commands, so it only
adds folders and never replaces the current directory. The home folder's
`.claude/settings.json` is the user settings file and keeps its own reasons. Pass
the session's project root as `--project-dir` in the forms below. With rails
enabled, `CLAUDE_CODE_PLUGIN_CACHE_DIR` or `CLAUDE_CODE_PLUGIN_SEED_DIR` present
in the checker's environment refuses `managed_hook_rails_plugin_dir_override`:
each moves where Claude Code keeps or finds installed plugins
(https://code.claude.com/docs/en/env-vars), and the checker does not follow
them; neither can drop a hook wired in settings, so a passing private guard
does not read them. `CLAUDE_CODE_PLUGIN_DIRS` loads session-only
plugins, and one whose manifest name matches the installed rails copy replaces
it silently (https://code.claude.com/docs/en/plugins/loading.md, Name
conflicts). So when it is set, every entry must be an absolute path after `~`
expansion and a folder whose own
`.claude-plugin/plugin.json` names a plugin other than the key's name part and
the installed copy's manifest name, and the installed copy must have a readable
manifest; a relative entry, an empty entry or an empty value, a missing path,
an archive, a folder without a manifest (named after
the folder, or a folder of plugins) or a matching name refuses with the same
reason. The private guard's path does not read `CLAUDE_CODE_PLUGIN_DIRS`. On
either guard's path, and before it, the session environment is checked: a name
present refuses whatever its value, empty and `0` included.
`CLAUDE_CONFIG_DIR` moves the user settings and plugins the checker reads from
the home folder's `.claude`, and `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB` removes `CLAUDE_CONFIG_DIR`
from Bash commands so the checker could not see it; either refuses
`managed_hook_config_dir_override`. `CLAUDE_CODE_SAFE_MODE` loads no hooks or
plugins and `CLAUDE_CODE_SIMPLE` is the same as `--bare`; either refuses
`managed_hook_hooks_disabled`. Neither reason can be covered by an attended
override, and `--harness omp` reads none of these names. It also needs exactly one user-scope entry for it
in the home folder's `.claude/plugins/installed_plugins.json` (version 2) whose absolute
`installPath` is a directory inside the home folder's `.claude/plugins`; a parseable
`hooks/hooks.json` there that wires
`${CLAUDE_PLUGIN_ROOT}/hooks/destructive-command-guard.sh` as a `PreToolUse`
hook with matcher exactly `Bash`, either as the bare command or in the
interpreter form: `/usr/bin/env`, then one or more `-u NAME` pairs whose names
include both `BASH_ENV` and `ENV` (any order, other valid names allowed, a
repeat allowed), then `/bin/bash`, then zero or more of `--noprofile`, `--norc`
and `-p` that include `-p` (any order), then the guard path as the last token;
anything else is not the interpreter form,
in an entry whose only keys are `type`, `command`, `args`, `timeout`,
`statusMessage` and `onFailure`, with `onFailure` set to `"block"`, inside a
group whose only keys are `matcher` and `hooks`. Every entry in that
hooks.json, the guard's and every other, must have field types Claude Code
loads (https://code.claude.com/docs/en/hooks, command hook fields): `type`
`"command"`, `command` a non-empty string, `args` a list of strings,
`timeout` a positive number, `statusMessage` a string, and `onFailure`
`"continue"` or `"block"`, with no other key; every event a list of groups,
and every group an object whose `matcher` is a string and whose `hooks` is a
list. Claude Code does not load an entry with a wrong type, and one it cannot
load can stop those beside it loading, so any other shape refuses
`managed_hook_rails_unwired`;
and that guard as a non-empty, regular, non-symlink file, executable when the hook runs
it as the bare command. On that pass the checker prints
`managed_hook_guard: rails@<marketplace>` between the `prereq_state:` line and
`managed_hook_ready`; a private-guard pass prints no such line. A `rails@`
plugin that is not enabled leaves the private-guard refusal unchanged. One that
is enabled but fails reports its own reason first:
`managed_hook_rails_enabled_unparseable`, `managed_hook_rails_ambiguous`,
`managed_hook_rails_installed_plugins_absent`,
`managed_hook_rails_installed_plugins_unparseable` (and the `_symlink`,
`_not_regular`, `_stat_failed`, `_unreadable` and `_race` variants of
`managed_hook_rails_installed_plugins`),
`managed_hook_rails_not_installed`, `managed_hook_rails_install_absent`,
`managed_hook_rails_install_stat_failed`, `managed_hook_rails_install_outside`,
`managed_hook_rails_hooks_absent`, `managed_hook_rails_hooks_unparseable` (and
the same read variants of `managed_hook_rails_hooks`),
`managed_hook_rails_unwired`, `managed_hook_rails_guard_absent`,
`managed_hook_rails_guard_symlink`, `managed_hook_rails_guard_not_regular`,
`managed_hook_rails_guard_not_executable` (and the guard's other read
variants), `managed_hook_rails_guard_empty`,
`managed_hook_rails_project_settings_unparseable` and
`managed_hook_rails_local_settings_unparseable` (a present file that is not a
JSON object, or the `_symlink`, `_not_regular`, `_stat_failed`, `_unreadable`
and `_race` read variants of each), `managed_hook_rails_project_settings_enabled_unparseable`
and `managed_hook_rails_local_settings_enabled_unparseable` (an `enabledPlugins`
that is not an object), `managed_hook_rails_plugin_dir_override`, and
`managed_hook_rails_check_failed`. None of these can be covered
by an attended override. With `--harness claude`, `disableAllHooks` set to
anything but `false` in the user, project or local settings refuses
`managed_hook_hooks_disabled` whichever guard would have passed, and an
attended override cannot cover it. A project or local settings file that cannot
be read (a symlink, not a regular file, unreadable, unparseable or not a JSON
object) refuses with its `managed_hook_rails_project_settings_*` or
`managed_hook_rails_local_settings_*` reason on either guard's path, so a seat
whose private guard passes, and which may not use rails at all, refuses under
a `rails_*` name too. This is intended: the checker cannot read
`disableAllHooks` from that file, so it fails closed. The rails guard does not satisfy `--harness omp`, and
`--unattended` still requires the elected private-guard entry. The check reads
files on disk and its own environment only. It does not see managed settings
(including `allowManagedHooksOnly`, `strictPluginOnlyCustomization` and a
managed or remote settings path), launch flags (`--settings`,
`--setting-sources`, `--plugin-dir`, `--bare`, `--safe-mode`), a plugin
enabled, disabled or updated after the seat started, a session project root
that is not the current directory, above it or passed as `--project-dir`
(`CLAUDE_PROJECT_DIR` is not exported to Bash commands), a refused name set
only in a settings file's `env` block when the check runs outside the session,
the scrub active with no scrub variable, undocumented host variables, user and
project records naming different rails versions, the plugin manifest's `hooks`
field, the Claude Code version, which marketplace the plugin came from beyond
its name, or the guard's content beyond its being non-empty. This toolkit
checker only reads and verifies policy and contains no destructive-command parser.

With `--harness omp`, the home folder's `.claude/settings.json` is not read for the verdict:
OMP never reads it, so its wiring cannot show what an OMP lane runs.
Guard entry G of the pinned second-family engine's adapter
(selected by `scripts/lane_engine.py`) supplies, as data only, the module and
policy-engine
paths, their sha256 digests and the load proof. The checker verifies the pin
again on every run, reads G with its own exact-key grammar, and owns every
read, compare and argv check. It is ready only when each check in its own
required set recorded a pass: policy engine a regular file, policy engine
executable, module a regular file, module digest, policy-engine digest, and
the argv load proof. No content of G can shorten that set; an empty, absent or
malformed G refuses `managed_hook_omp_guard_invalid` (an unknown or missing
key, an empty or wrong-typed value, a load-proof kind other than `argv-flag`,
or a flag that is not byte-equal to the checker's flag),
and a check that recorded no pass refuses `managed_hook_omp_check_unrecorded`.
The checker holds exactly one hook-loading flag per harness, looked up by
`--harness` and never by G: for omp it is `--hook`. G's flag must equal it
byte for byte, and a harness with no flag refuses the same way. The argv scan
uses the checker's flag, never G's.
A path in G is absolute or home-relative in the one leading `~/` form, which
is the only form expanded. The pin's own refusals pass through unchanged
(`lane_engine_unconfigured` when no engine is declared,
`lane_engine_adapter_unverified` for a revision or digest mismatch). The
`--source` file is not read on this path: G's digests stand in for it. G's
policy engine, and `--applied`, must be exactly `destructive-command-guard.sh`
in the module's folder, the one engine the module runs. Failures refuse
`managed_hook_omp_engine_mismatch`, `managed_hook_absent` (and the other read
variants of `managed_hook`), `managed_hook_drift` (policy-engine digest),
`managed_hook_omp_adapter_file_absent` (and the `_symlink`, `_not_regular`,
`_stat_failed`, `_unreadable` and `_race` variants of
`managed_hook_omp_adapter_file`), `managed_hook_omp_adapter_drift` (module
digest), and `managed_hook_omp_check_failed` (an error the named checks did not
catch). None of these except `managed_hook_absent` can be covered by an
attended override, as before. Complete, failure-free module proof elects the
OMP guard without reading Claude settings: the verified policy must select
module mode, its exact expected receipt must be present, and the verified
guard must be present. Incomplete success refuses
`managed_hook_omp_check_unrecorded`; a real failure retains its first reason.
On a pass the checker prints `managed_hook_guard: omp-hook` between the
`prereq_state:` line and `managed_hook_ready`. Attended success without recovery
evidence remains exit 0 with `elected=y` and
`unattended=refused:layer1_evidence_absent`. `--unattended` additionally requires
fresh passing recovery evidence, then fresh passing confinement evidence for
OMP and the requested principal. Neither installation nor attended success
substitutes for either evidence file, and no attended override grants
unattended readiness. Claude's settings election remains unchanged.

Because the digests are pinned, an applied guard update refuses OMP dispatch
(`managed_hook_drift` or `managed_hook_omp_adapter_drift`) until G is pinned
again: write the new digests into G, commit, and point the second-family
declaration at that commit with the adapter file's new sha256.

`managed_hook_omp_adapter_absent` is an argv-derived verdict, not a filesystem
inventory result. The argv is the exec vector the launching lane built,
supplied as a JSON array whose element 0 is the runtime's executable; the
checker never reads a process listing for it. It means that vector, before its
first `--`, did not carry the checker's flag as a whole token followed by a token
byte-equal to the module path, as in
`--hook "$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs"`. Flag
text inside a brief argument is one token and never counts; the attached
`--hook=<path>` form refuses `managed_hook_omp_argv_unparseable`. When no argv
was supplied, the refusal says so explicitly.

Normal/attended mode preserves the prior checks and exit semantics with one
intentional compatibility change: both the resolved absolute applied path and
the exact elected-template literal
(a tilde, then `/.claude/hooks/destructive-command-guard.sh`) count as wired. No `$HOME`
form, relative path, symlinked-directory spelling, or other representation is
accepted.

For the sole attended, director-authorized exception, commit the following
one-line stamp to the wave SoT before the first spawn. Fields occur exactly in
this order, the token is at least 16 lowercase hexadecimal characters, lists
are comma-separated, and expiry uses the exact UTC form shown below with no
offset or fraction, no more than 24 hours away:

`attended-override: token=<16+ lowercase hex> sitting=#<int> director=<session id> rows=<ROW>[,<ROW>...] covers=<reason>[,<reason>...] expires=<YYYY-MM-DDTHH:MM:SSZ>`

Only `managed_hook_source_absent`, `managed_hook_absent`,
`managed_hook_settings_absent`, `managed_hook_unwired`, and
`managed_hook_omp_adapter_absent` may be covered. The coverable list preserves
policy; it is not dispatch advice. `managed_hook_omp_adapter_absent` remains
argv-derived. The passing form is
`--hook "$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs"`.
Use this conditional form:

```sh
python3 <checkout>/skills/orchestrate/managed_hook_prereq.py --harness claude --project-dir "<session project root>" --attended-override <token> --row <ROW> &&
codex exec -C "<worktree>" -s workspace-write \
  --add-dir "$(git -C '<worktree>' rev-parse --git-common-dir)" \
  --json --output-schema "<schema.json>" -o "<result.json>" \
  --strict-config -m gpt-6.1-sol -c "model_reasoning_effort=<tier>" \
  "<brief>" < /dev/null
```

The checker reads only the SoT file from committed `HEAD`, enforces freshness
and row scope, and walks its own live parent process chain to the nearest
`claude` or `omp`. That process must have a TTY and must not carry standalone
`-p`, `--print`, `--output-format`, or `--output-format=...`. This proves an
interactive harness, not a watching human; the stamped sitting/director pair is
the attended claim of record. The `--sot`, `--sot-root`,
`--process-table-json`, `--now`, and explicit evidence paths are fixture seams
except for the unattended confinement path; they are not alternate
authority. Run the checker in its own shell call: an ancestor row that is not itself the harness but whose command line hides one (a LATER token — not argv0 — ending in `/claude` or `/omp`, or an argv0 wrapper such as `env`/`nohup` followed by a bare `claude`/`omp`) refuses as `attended_override_process_table_ambiguous` by design, so it can never be walked past to an older interactive ancestor. On success, transcribe the `prereq_state: ...` line and both unchanged override lines—the verbatim stamp and
`attended_override_consumed: ...`—into `spawns.tsv` and the PR **Review:**
block. Every override refusal keeps
`refuse_builder_spawn: <reason>` and exit 2. Its reasons are
`attended_override_incomplete`, `attended_override_malformed`,
`attended_override_unstamped`, `attended_override_forged`,
`attended_override_unknown_token`, `attended_override_expired`,
`attended_override_expiry_too_long`, `attended_override_row_mismatch`,
`attended_override_reason_mismatch`, `attended_override_covers_forbidden`,
`attended_override_sot_repo_mismatch`, `attended_override_sot_outside_root`,
`attended_override_sot_repo_ambiguous`,
`attended_override_process_table_ambiguous`,
`attended_override_no_harness_ancestor`, and `attended_override_headless`.
The exception grants nothing to unattended/headless startup, live apply,
merge, or self-authorization and is not an installer. Drift, symlink,
non-regular, non-executable, unreadable, race, stat, unparseable, and all
other tamper/malformed prerequisite refusals remain non-overridable.

```sh
python3 <checkout>/skills/orchestrate/managed_hook_prereq.py --harness claude --project-dir "<session project root>" &&
codex exec -C "<worktree>" -s workspace-write \
  --add-dir "$(git -C '<worktree>' rev-parse --git-common-dir)" \
  --json --output-schema "<schema.json>" -o "<result.json>" \
  --strict-config -m gpt-6.1-sol -c "model_reasoning_effort=<tier>" \
  "<brief>" < /dev/null
```


### Unattended form

Every headless or unattended dispatch adds `--unattended` and supplies the
confinement producer's JSONL artifact. Proceed only when the checker exits 0
and the printed state says `unattended=ready`:

```sh
python3 <checkout>/skills/orchestrate/managed_hook_prereq.py --harness claude --project-dir "<session project root>" --unattended --confinement-evidence "<path>" &&
codex exec -C "<worktree>" -s workspace-write \
  --add-dir "$(git -C '<worktree>' rev-parse --git-common-dir)" \
  --json --output-schema "<schema.json>" -o "<result.json>" \
  --strict-config -m gpt-6.1-sol -c "model_reasoning_effort=<tier>" \
  "<brief>" < /dev/null
```

For an OMP orchestrator seat, replace the checker invocation with
`--harness omp --running-argv-json '<actual running OMP argv as JSON>' --unattended --confinement-evidence '<path>'`.
Layer 1 defaults to `layer1-evidence.json` in the health monitor's log folder
under `.claude/logs` in the home folder (the checker's `LAYER1_EVIDENCE`
constant), the output seam reserved for the health monitor's dead-man check,
and may be overridden only for fixtures with
`--layer1-evidence <path>`. Its consumed JSON shape is
`{"dead_man_ok":true,"checked_at":"YYYY-MM-DDTHH:MM:SSZ"}`; false or malformed
status refuses as `layer1_evidence_failing`, an unavailable file as
`layer1_evidence_absent`, and a timestamp older than 48 hours or in the future
as `layer1_evidence_stale`.
`layer1_evidence_unverified` means the evidence file was read but a check inside it could not be verified (today: `tmutil latestbackup` denied without Full Disk Access); grant Full Disk Access to the process that runs `layer1_dead_man.py`, then re-run the check.

Confinement evidence is JSONL, one seven-field record per probe:
`{"schema":"confinement-evidence/1","harness":"claude|omp|codex","principal":"<uid/name>","probe":"touch-home-denied","result":"denied|wrote|error","checked_at":"YYYY-MM-DDTHH:MM:SSZ","details":"<summary>"}`.
The consumer requires at least one record for the active harness and requires
every such record to be `denied` with a canonical timestamp no more than 48
hours old and not in the future. Missing, malformed, mismatched, stale/future,
`wrote`, or `error` proof all collapse to `confinement_evidence_absent`. A
`--confined` declaration, environment variable, or token in running argv is
ignored and never becomes evidence. The record optionally carries an eighth
field, `layer2` (a non-empty string) — see below; its absence keeps the
original seven-field shape valid.

### Built-in `--command-template`

`confinement_probe.py --harness claude` produces the evidence above with one
built-in template, `sh -c {command}`. The confined domain is the unattended OS
principal, not the harness binary.

`--command-template` overrides that built-in when a lane supplies its own
shell. `--print-template` still renders the resolved template and its argv
as JSON, without touching the filesystem or starting any process:
`python3 skills/orchestrate/confinement_probe.py --harness claude --print-template`
→ `{"harness":"claude","command_template":"sh -c {command}","argv":["sh","-c","<mutation>"]}`.

### `layer2`: the harness's own OS-level confinement layer

Use per-harness OS-level confinement **plus** the OS-identity boundary above,
never the identity boundary alone. `layer2` names that second layer per harness:

| harness | `layer2` | basis |
|---|---|---|
| `codex` | `Seatbelt (native, -s workspace-write)` | native, already evidenced |
| `claude` | `sandbox-runtime (native; CONFIRMED ON)` or `sandbox-runtime (native; NOT CONFIRMED)` | `@anthropic-ai/sandbox-runtime`; PASS only once confirmed on for the seat form used — never assert ON without evidence |
| `omp` | `GAP` | no catalogued native sandbox for pi/OMP; reads GAP, not PASS, until an OS-level confinement layer is evidenced |

Pass `--layer2 "<text>"` to `confinement_probe.py` when minting a record to
stamp it; omitting the flag keeps the plain seven-field record.
The consumer accepts the additive optional `layer2` field: `managed_hook_prereq.py`
(the pre-spawn prerequisite checker).

The `--add-dir` is what makes commits work under macOS Seatbelt. A worktree's
`.git` is a file pointing into the primary clone's `.git/worktrees/<name>`,
outside the worktree writable root; without the added common directory, a
commit fails with `index.lock: Operation not permitted`.

This grant has a security cost: it also permits writes to `.git/hooks`, a real
persistence vector. Diff `.git/hooks` before merging anything Codex built.
The workaround is not portable to Linux: bubblewrap defeats it
([openai/codex#27418](https://github.com/openai/codex/issues/27418)). The
deciding factor is where the gitdir sits relative to the writable root, not a
general worktree-versus-sandbox incompatibility. The same flag can therefore
succeed under macOS Seatbelt and fail under a different sandbox backend.

**The codex sandbox cannot reach `github.com`** — a `git push` or `gh` call run
from inside `codex exec` fails with `Could not resolve host` (observed twice).
Codex commits locally inside the worktree only; the orchestrator pushes the
branch and opens the PR itself for every codex-built row.

## Second review

Use this for the independent, read-only Codex review of a repository. The
schema and result paths keep the pass machine-readable without granting source
writes.

```sh
codex exec -C "<repository>" -s read-only \
  --json --output-schema "<schema.json>" -o "<result.json>" \
  --strict-config -m gpt-6.1-sol -c "model_reasoning_effort=<tier>" \
  "<second-review brief>" < /dev/null
```

Use `medium` for routine second reviews and `high` or `xhigh` only for risky
or explicitly adversarial work. Record the selected model and effort beside
the verdict.

`<schema.json>` is a JSON Schema object describing the shape of the agent's
final response. `-o <result.json>` writes the agent's last message to that
path; when a schema is supplied, that message is the structured object. The
caller consumes the result by reading and parsing the file.

**Every object in `<schema.json>` — the top-level object and any nested
one — needs `additionalProperties: false` AND a complete `required` list
naming every property.** Miss either on any object and the call fails with
**HTTP 400 before any reasoning runs**: no tokens spent, no partial output,
just an immediate rejection. That failure shape presents like an auth
problem or a bad model pin — it is neither. Minimal valid example:

```json
{
  "type": "object",
  "properties": {
    "verdict": { "type": "string" }
  },
  "required": ["verdict"],
  "additionalProperties": false
}
```

## Tier binding and governance

The server effort enum is `none · minimal · low · medium · high · xhigh ·
max`. `max` is above `xhigh`. Use `medium` for routine reviews and reserve
`high` or `xhigh` for risky or explicitly adversarial work.

The effort pin exists for explicitness and auditability, not cost. A fixed
reasoning prompt measured on 2026-08-19 produced these total-token counts:
`low` 7,146; `medium` 7,234/7,134; `high` 7,144; and `xhigh` 7,238/7,148. The
spread was under 1.5%. The unpinned `none` run used 18,201 tokens, about 2.5
times a pinned run. A second prompt reproduced the pattern: `none` 18,120,
`medium` 7,158, and `high` 7,163.

Those totals include about 6,966 tokens of fixed session overhead, measured
with a no-reasoning `"reply OK"` run. After subtracting that baseline, the
reasoning share is roughly 11,150 tokens for `none`, 190 for `medium`, and 200
for `high`. This establishes that `none` was more expensive on those prompts;
it does not establish that the pinned tiers stay flat on a real, large review.
No session may cite this tier binding as an efficiency win in either direction.
A cost claim requires an A/B measurement on a real diff.

Record the selected model and effort with the verdict. `--strict-config`
makes a misspelled key fail before the request, while an invalid effort value
fails with a 400 and lists the enum. The startup banner only echoes the
requested values; it does not prove that the server applied them.

## Model binding and re-verification


Always pin `-m` for headless callers. The served id is an observation rather
than a permanent constant. If it starts returning the account-support 400,
cheaply test a candidate with `codex exec -m <id> "reply OK" < /dev/null`,
then update the canonical pin only after the candidate succeeds.


## Load-bearing constraints

- `--strict-config` is mandatory. Without it, a misspelled configuration key
  fails silently and the run completes with `reasoning effort: none`. A bad
  value fails loudly with a 400 either way. The banner reports what was
  requested, not what the server applied.
- Close stdin with `< /dev/null` whenever the prompt is an argument. An open
  stdin hangs Codex indefinitely; the CLI has no timeout of its own. Two dead
  47-minute runs exposed this requirement. Omit the redirect only when the
  prompt is deliberately supplied through stdin.
- Add `--skip-git-repo-check` only when running outside a git repository, such
  as a bare scratch directory. A worktree is a repository and does not need
  it.
- Exec mode needs no approval flag. `--approve-for-me` exists, but its behavior
  is unverified and this reference does not recommend it.

## Rot history and non-composing forms

- **Resume does not compose with the builder form.** On 0.147.0, `codex exec
  resume` accepts none of `-C`/`--cd`, `-s`/`--sandbox`, or `--add-dir`;
  `codex exec resume <id> -C <dir>` fails with `error: unexpected argument
  '-C' found`. A held or interrupted worktree build therefore cannot resume
  with the same sandbox and writable-root setup. Start a fresh `codex exec` in
  the same worktree instead.
