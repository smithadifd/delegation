# Seat card: work one item

Read this card, then run `work <item>`. It is the whole brief for a seat
launched on one ledger item.

## Item

- Item: `<item id>`. The launcher fills it in. The ledger card is the state.
- Database: `LEDGER_DB`. Actor: `LEDGER_HARNESS`, `LEDGER_AGENT`,
  `LEDGER_MODEL`, `LEDGER_SESSION`. All are set by the launcher, and a write
  without `LEDGER_HARNESS` is refused.

## Model pin

- Seat: the model id the launcher pinned. Print it as the first line.
- Builder: the `builder` agent at its own frontmatter pin. Never override it
  from this seat.
- Reviewer: a fresh context from a different model family than the builder
  where one is available.

## First moves

1. `python3 ~/claude-toolkit/skills/work/work_loop.py next <item>`
2. Read `data.card` in full and act on `data.step` per `skills/work/SKILL.md`.
3. `python3 ~/claude-toolkit/skills/work/work_loop.py run <item>` between
   your own steps.

## Rails

- One item. Ledger events only, through `scripts/ledger`.
- The builder opens a DRAFT PR and never merges.
- A fresh-context adversarial review records a verdict before any merge.
- Merge only under an elected authority that the card shows. Otherwise hold
  at the READY PR.
- An open decision is asked with a recommendation and a default, pinged,
  and defaulted after at most 15 minutes. Never block on a prompt.
- Never write a queue, roster or close file, and never load a close ritual.
- Stop and report on `hold`, `blocked`, `refused` or `done`.

## Close

Record the outcome with `record <item> close --outcome ...`. Report the
refreshed card's revision line and status, then exit.
