# Deterministic pre-extract

Directors follow the read-delegate and handoff contract at
[`skills/orchestrate/references/seat-read-delegation.md`](../../orchestrate/references/seat-read-delegation.md).
Before launch, write `<scratch>/extract.tsv`, one tab-separated row per ORIGIN:

```text
name<TAB>path<TAB>start<TAB>end<TAB>one-line digest
```

Then run the model-free extractor:

```sh
~/claude-toolkit/scripts/launch-seat.sh extract --spec <scratch>/extract.tsv --scratch <scratch> [--force]
```

It writes `<scratch>/gh-state/<name>.md` with source range, whole-file SHA-256,
extraction time, and the one-line digest. Body rendering is line-exact: bytes of each selected line preserved; every line, including an unterminated last line, is terminated with LF. A missing file/range
refuses with `launch_seat_extract_range_missing`. An existing differing extract
refuses unless `--force` is explicit. An existing target that is not a regular
file (directory, FIFO, symlink) refuses with `launch_seat_extract_exists_differing`,
never overridden by `--force`. `launch` performs this step automatically
when `<scratch>/extract.tsv` exists, before lint, census, or seat startup. The
director rolls over to a continuation seat through its packet
`<scratch>/handoff-<seat>.txt` (director card § Tick protocol, with `--mode`
and `--mandate`) rather than growing its own context.

A continuation is launched as the kind its predecessor launched as: the
launcher reads `<prev>`'s launch row in `<scratch>` and applies that kind's
seat card, model rule, watcher and kickoff. The packet must be exactly
`<scratch>/handoff-<prev>.txt`; anything else refuses. A director's
continuation takes `--mode` and `--mandate` as a DIRECTOR does (an attended
one passes `--mode attended` and no `--mandate`):

```sh
~/claude-toolkit/scripts/launch-seat.sh launch --kind continuation --harness claude --model 'claude-opus-5-5' --mode unattended --mandate <mandate> --worktree <repo-checkout>:<path> --brief <scratch>/handoff-<prev>.txt --scratch <scratch> --name <title>
```
