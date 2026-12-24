### 2a. Mature prior `pending` merge rows (trust-ladder §1/§4)
Before stamping this session, **reconcile every prior session-ledger `pending
(matures YYYY-MM-DD)` row whose date has arrived** (`≤ today`). This is the back
half of the evidence-maturation rule: a merge stamped `pending` at an earlier
handoff only *counts* once its 7-day revert window closes, and closing it is a
later handoff's job (`standards/trust-ladder.md` §4 ledger rule + §1
evidence-maturation, ticket T2).

Page prior ledger sections only:

```
python3 ~/claude-toolkit/skills/_lib/sot_rows.py section <resolved-sot> --sessions
```

Find due `pending` tokens in that output; never scan the rest of the SoT.

For each due pending row, use step-2 live recon to decide clean versus dirty.
Write `row-item.sh note <ID> --key matured "matured <YYYY-MM-DD>: clean|dirty"`
with the configured DB and harness/agent labels. The date is the original
pending maturity date, never re-derived. The two forms and their evidence are in
`~/claude-toolkit/skills/session-handoff/references/ledger-formats.md`
([in-repo](references/ledger-formats.md)) § *The matured-token forms (step 2a)*
— absolute path, never resolved relative to this file (§ Sources).

Never rewrite a prior stamp, Queue table or owner note. The keyed `matured`
note is idempotent; conflicting text stops for reconciliation. If no prior
pending rows are due, print "no pending rows to mature" and move on.

