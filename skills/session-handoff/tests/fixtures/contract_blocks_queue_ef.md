## Queue EF — contract fixture slice (made-up rows EF1, EF53–EF57)

| # | Item | Who | Size | Source | Constraints / gate |
|---|------|-----|------|--------|--------------------|
| EF1 | Repair and complete the made-up label trial | AI (unattended) | S | Queue ZZ ZZ12; Z-LABEL (`docs/example-queue.md:11-18`) | T1 · Resume #9001 at `1111111`; ≤3 fresh rounds. TAG: GROWTH. example-repo MC-3 recommend; merge one at a time |
| EF53 | Print the blue labels from the label table | claude-as-builder | S | `docs/example-ledger.md:121-125` | T0 · Lane L · fixture apply only until a person allows a live run. TAG: GROWTH. example-repo MC-3 recommend |
| EF54 | Print the green labels beside the blue ones | claude-as-builder | S | `docs/example-ledger.md:131-135` | T0 · Lane L · fixture apply only until a person allows a live run. TAG: GROWTH. example-repo MC-3 recommend |
| EF55 | Read the label list from the label table | claude-as-builder | S | `docs/example-ledger.md:141-145` | T0 · Lane L · fixture apply only until a person allows a live run. TAG: GROWTH. example-repo MC-3 recommend |
| EF56 | Sort the label tray from the label table | claude-as-builder | S | `docs/example-ledger.md:151-155` | T0 · Lane L · fixture apply only until a person allows a live run. TAG: GROWTH. example-repo MC-3 recommend |
| EF57 | Fill in the label rows the tray needs | claude-as-builder | S | `docs/example-ledger.md:161-165` | T0 · Lane L · fixture apply only until a person allows a live run. TAG: GROWTH. example-repo MC-3 recommend |

**EF1**
contract: v3
INTENT: BOUNDED_EXPERIMENT
ORIGIN: structured-election(AskUserQuestion) — elected "Yes, print it (made-up option)" · print one tray of labels and compare it with the sample card, measured on agreement · should the label trial run this wave · 2000-01-01 · rejected: none on record (`docs/example-queue.md:14`; `<scratch>/example-note.md:21-23`)
GOAL: GROWTH — keep the made-up label printer only if one tray supports it (`docs/example-queue.md:15-16`).
OUTCOME: every label resolves through the flag and the tray holds all three colors ⊢ `cd <repo> && python3 -m pytest -q tests/test_example_labels.py && test -f "$SEAT_SCRATCH/labels.tsv" && test "$(awk -F '\t' 'NR>1 {seen[$1]=1} END {print length(seen)}' "$SEAT_SCRATCH/labels.tsv")" -eq 3`
QUESTIONS: none
DECISIONS: Resume #9001 at `1111111`; restore the sample card instead of changing the printer.
CHART: AI-able-now · route Opus+Sol · repo example-repo · depends none; one tray only · evidence `docs/example-queue.md:11-18`; PR #9001

**EF53**
contract: v3
INTENT: CONFIRMED
ORIGIN: made-up accepted record, decisions 1 and 6 (`docs/example-record.md:22-27,53-58`); ticket `docs/example-ledger.md:121-125`.
adr: 9999
follow_up: ZZ12
GOAL: Print the blue labels from the label table, so that the example has one plain goal.
OUTCOME: A fixture tray gives each label once, and a second run adds none; `--plan` writes nothing ⊢ `cd <repo> && python3 -m pytest -q tests/test_example_ef53.py`
QUESTIONS: none
DECISIONS: Keep the paper list beside the table; use stable keys so a second run adds no label.
CHART: AI-able-now · route Opus+Sol · repo example-repo · depends on the row above it · evidence `docs/example-ledger.md:121-125`; Probe: `test -e <repo>/tests/test_example_ef53.py` → ABSENT

**EF54**
contract: v3
INTENT: CONFIRMED
ORIGIN: made-up accepted record, decisions 1 and 6 (`docs/example-record.md:22-27,53-58`); ticket `docs/example-ledger.md:131-135`.
adr: 9999
follow_up: ZZ13
GOAL: Print the green labels beside the blue ones, so that the example has one plain goal.
OUTCOME: A fixture tray gives each label once, and a second run adds none; `--plan` writes nothing ⊢ `cd <repo> && python3 -m pytest -q tests/test_example_ef54.py`
QUESTIONS: none
DECISIONS: Keep the paper list beside the table; use stable keys so a second run adds no label.
CHART: AI-able-now · route Opus+Sol · repo example-repo · depends on the row above it · evidence `docs/example-ledger.md:131-135`; Probe: `test -e <repo>/tests/test_example_ef54.py` → ABSENT

**EF55**
contract: v3
INTENT: CONFIRMED
ORIGIN: made-up accepted record, decisions 1 and 6 (`docs/example-record.md:22-27,53-58`); ticket `docs/example-ledger.md:141-145`.
adr: 9999
follow_up: ZZ14
GOAL: Read the label list from the label table, so that the example has one plain goal.
OUTCOME: A fixture tray gives each label once, and a second run adds none; `--plan` writes nothing ⊢ `cd <repo> && python3 -m pytest -q tests/test_example_ef55.py`
QUESTIONS: none
DECISIONS: Keep the paper list beside the table; use stable keys so a second run adds no label.
CHART: AI-able-now · route Opus+Sol · repo example-repo · depends on the row above it · evidence `docs/example-ledger.md:141-145`; Probe: `test -e <repo>/tests/test_example_ef55.py` → ABSENT

**EF56**
contract: v3
INTENT: CONFIRMED
ORIGIN: made-up accepted record, decisions 1 and 6 (`docs/example-record.md:22-27,53-58`); ticket `docs/example-ledger.md:151-155`.
adr: 9999
follow_up: ZZ15
GOAL: Sort the label tray from the label table, so that the example has one plain goal.
OUTCOME: A fixture tray gives each label once, and a second run adds none; `--plan` writes nothing ⊢ `cd <repo> && python3 -m pytest -q tests/test_example_ef56.py`
QUESTIONS: none
DECISIONS: Keep the paper list beside the table; use stable keys so a second run adds no label.
CHART: AI-able-now · route Opus+Sol · repo example-repo · depends on the row above it · evidence `docs/example-ledger.md:151-155`; Probe: `test -e <repo>/tests/test_example_ef56.py` → ABSENT

**EF57**
contract: v3
INTENT: CONFIRMED
ORIGIN: made-up accepted record, decisions 1 and 6 (`docs/example-record.md:22-27,53-58`); ticket `docs/example-ledger.md:161-165`.
adr: 9999
follow_up: ZZ16
GOAL: Fill in the label rows the tray needs, so that the example has one plain goal.
OUTCOME: A fixture tray gives each label once, and a second run adds none; `--plan` writes nothing ⊢ `cd <repo> && python3 -m pytest -q tests/test_example_ef57.py`
QUESTIONS: none
DECISIONS: Keep the paper list beside the table; use stable keys so a second run adds no label.
CHART: AI-able-now · route Opus+Sol · repo example-repo · depends on the row above it · evidence `docs/example-ledger.md:161-165`; Probe: `test -e <repo>/tests/test_example_ef57.py` → ABSENT
