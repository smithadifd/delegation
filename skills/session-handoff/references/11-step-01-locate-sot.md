### 1. Locate the SoT
Resolve the delegation doc: the path arg if given, else `sot_path` from
`config.json` resolved through `harness_root` — run `harness_paths.py` once
here (§ Sources) and take every root-scoped path below, and `report_dir`,
from its print. **If
that command exits 2, STOP with its stderr line; write nothing.** For a close,
run `harness_paths.py --write`: exit 3 `harness_paths_report_dir_unusable`
means the configured report directory is unset or uncreatable.
No `report_dir` in the `harness_paths.py` print means stop and show its stderr reason, never the default folder.
A missing SoT
does not block stamping or delivery; skip the historical pages below when
the resolved path is not a regular file. `--report-only-if-sot-absent` is
accepted and ignored with one stderr line. Never load the SoT end to end.
When present, page only the sections this step names:

```
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --heading '## 0. State notes'
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --queue <current>
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --sessions --last 1
```

These reads provide the state notes/registry, the current Queue table, and the
newest ledger stamp needed to establish this close's starting point. The
wave-SoT convention remains in `<standards>/delegation-loop.md`; do not infer
sections omitted by these pages. Read the memory index for prior state, and
any queue/roadmap the selected sections reference for item detail.

**Consult the `### Active waves` registry before rolling anything** — the
multi-wave layer adopted at Calibration 0 Q8 (`calibration.md` § 5). It is the
authority over which episodes are live and where each one's survivors land;
the generated mirror index only ever solved *discovery*, and rule 4 — "both
bookends consult this registry" — is what this paragraph discharges on the
closing side. Read the rules where they live (beneath the table, rules 1–8,
normative there); this paragraph implements them.

**Read it from its ONE home: `## 0` of the primary SoT — `config.json`'s
`sot_path` CONFIGURED DEFAULT (`<roadmaps>/wave-current.md`), not the
SoT this run resolved** (registry rule 5), using the same
`sot_rows.py section <primary-sot> --heading '## 0. State notes'` call above.
A path arg redirects *which queue gets stamped*, never *where the registry
lives*. On a primary close those paths are one file; on a side/project close
they are two targeted reads. Reading only the resolved SoT is how the close
that most needs the registry — a side wave's — misses it entirely and then
reports a project doc's perfectly normal shape as malformed. **A side or
project SoT carrying no registry table is normal, never a finding.** Take
three things off the table:
- **Which episode row this close is** — rows are per-EPISODE, named
  `<stem> (session N)` (rule 6), and "this SoT's row" means the stem's one
  non-`closed` row — and whether it has a row at all. An unregistered live wave
  is a **reconciliation finding**, stamped by stem in the ledger like any other
  doc-vs-live drift, and then resolved per step 3's two paths.
- **Rule 3 — a mirror stem must match a registered stem.** This skill is what
  writes `<YYYY-MM-DD>-<sot-stem>-session<N>.md` (step 6), so this is the only
  place rule 3 is enforceable at all: the `<sot-stem>` half of the filename
  about to be written is the stem that must appear in the table. A mismatch is
  the same finding as above — never resolved by renaming the mirror file to fit
  an unrelated row.
- **Which other episodes are `primary`/`side`/`merging`**, i.e. which rows this
  close may not speak for. A ledger stamps only what THIS wave did; an item
  claimed by another live episode is that episode's to close (rule 1), and
  reporting it here as DONE/HELD manufactures exactly the two-files-one-row
  ambiguity the registry exists to end.

A missing or unparseable registry table **at its home** is **reported, never a
blocker** (rule 8): name what was absent or wouldn't parse in the ledger's
reconciliation lines and close the session normally. Do not reconstruct the
table, do not infer other stems' statuses from their mirror files, and do not
defer the close over it — this skill's whole job is that the stamp lands.

**Mirror-gap check (BB4 — session-number-gap detector, run here at OPEN, not
at step 7's close-time mirror refresh).** § Safety rails (AZ10) and § Gotchas
both name this: the 2026-08-18 13:05 close died on the parent's own top-level
inference, zero tool calls, no report, no ledger stamp, no mirror write — and
the only trace it left was a hole in `handoff_mirror_path`'s own sequence,
session-148 missing between session-147 and session-149. Both sections say
the detector is chartered separately and is "not this skill's prose to
solve" — this paragraph is that detector's closing-side half (`chart-wave`
carries the opening-side half, its own § Flow step 1). It is a **distinct**
check from step 7's post-close mirror *refresh*: that step keeps THIS
session's own mirror file correct after further work happens; this one asks,
before anything else in this flow runs, whether a **prior** session's mirror
file is missing outright.

- List `handoff_mirror_path` (config; a directory) and keep only filenames
  matching the strict pattern `<YYYY-MM-DD>-<sot-stem>-session<N>.md` — the
  same pattern `~/.claude/scripts/regen-claude-next-index.sh` parses on. A
  non-conforming (descriptive/legacy) name is a legacy candidate (below),
  never counted as satisfying a session number on its own.
- Take the numbers found for the **primary** stem — `sot_path`'s configured-
  default basename, e.g. `wave-current` — sorted, and find any integer
  missing from that stem's own min-to-max run.
- **First, for each missing N, check the WHOLE directory (every stem, not
  just the primary one) for a conforming file already carrying that exact
  number.** Found ⇒ accounted for, never alarmed, no registry lookup needed —
  the live `sharpen-digest-readability-session140.md` and
  `sharpen-serotine-product-cohesion-session141.md` files are why #140/#141
  are not gaps even though no `wave-current-session140.md`/`141.md` exists:
  those sessions' own mirrors just live under a different stem's name.
- **Only for a number still missing after that whole-directory check, fall
  back to the `### Active waves` registry just read above: a row that
  explicitly cross-stamps `§ Session #N` (or `Session #N`) to a *different*
  stem.** Found ⇒ accounted for, never alarmed — the live
  `calibration (session 2)` row's "ledger stamped `wave-current.md` §
  Session #121" is why #121 is not a gap even though no file anywhere is
  named `...session121.md`: that session's own mirror is
  `2026-08-11-calibration-session2.md`, using the calibration stem's own
  local count, and the registry row ties it back to global session #121.
  **A ledger sentence that merely narrates what session N did is not a
  cross-stamp and does not clear the gap** — #148's own "EXECUTED at session
  #148…" annotation names no other stem, which is exactly why #148 stays a
  gap after both checks.
- **Everything left is a real gap. Print it, dated, loud, every run —
  including the clean case, so silence never reads as "skipped":**
  ```
  Mirror-gap scan (wave-current, <today>): GAP — session #148 has no mirror file anywhere in ~/Desktop/CLAUDE-NEXT/ and is not cross-stamped to another stem in the Active-waves registry (sequence runs #147 → #149). A close for session #148 may never have completed its own write-back — verify before trusting its ledger entry.
  Mirror-gap scan (wave-current, <today>): sessions #96–#162 checked, 0 gaps in that range.
  ```
  A GAP line gets one more clause when a **legacy-named file** sits near it
  in date: `A legacy-named file dated <date> (\`<filename>\`) may be the same
  session, misnamed — rename to conform, or confirm it's unrelated, before
  treating the gap as real.` A misnamed file never silently closes the gap by
  itself; only a conforming filename or an Active-waves cross-stamp does.
- **Known limitation — the trailing edge is structurally out of reach.** The
  scanned range is bounded to `[min, max]` of what is actually on disk for
  the primary stem, so a close that dies on the very *newest* session — the
  freshest, least-likely-yet-noticed instance of the exact failure this
  check exists to catch — leaves nothing to find a gap *in*: no mirror file,
  and in the AZ10 zero-tool-call case (above), no ledger stamp either, so
  the observed max simply shrinks by one and the range checked never
  includes the dead session's number at all. A clean verdict is never a
  claim that the newest session's own close landed — only that no gap
  exists *inside* the range shown, which is why that range is now printed
  explicitly (`checked`, above) rather than left implicit. This is a
  structural limit of on-disk enumeration with no independent "how many
  sessions should exist" signal to check against once a session's death
  left zero trace — not an oversight to be patched with a staleness
  heuristic (a different, unchartered detector). See `D6` in this row's PR
  record. **Narrowed 2026-08-27 (the #209 mirror casualty):** when the dying
  close DID land its SoT ledger stamp — the common case, and the live
  instance (#209's stamp committed minutes before its mirror write died) —
  the SoT itself supplies the missing signal. Run
  `python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot>
  --sessions` and take the highest `## Session #N` it returns as an independent
  max: if that N has no conforming mirror file anywhere in the directory and
  no Active-waves cross-stamp, print the same GAP line with
  the tail clause — `the newest stamped session's close may have died
  between its SoT write and its mirror write (the #209 class)`. This is the
  same enumeration against a second max-source, not the staleness heuristic
  D6 ruled out; only the zero-trace case (no stamp AND no file, AZ10)
  remains structurally out of reach, exactly as documented above.
- **Read-only against the mirror dir and the SoT; it feeds this session's own
  recon, nothing else** (the write side stays step 6/7's, unchanged). A
  confirmed real gap is a reconciliation finding folded into step 3's ledger
  stamp like any other doc-vs-live drift caught at step 2 — never fixed by
  inventing content for the missing session.

