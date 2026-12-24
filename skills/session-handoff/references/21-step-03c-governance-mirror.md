### 3c. Optional (FLAG-OFF): mirror an adjudication/freeze to the `serotine.gov.v1` governance ledger
The paper ledger (this SoT) is and stays the **authoritative** system of record
for governance events (ADR 0016; `<decisions>/0016-governance-events.md`).
This step is a **dormant machine mirror only** — it emits nothing unless a
separate, supervised arming has set BOTH `SEROTINE_GOV_EMIT=1` and
`SEROTINE_GOV_SPOOL_DIR=<dir>`. Disarmed (the default), the invocation below is a
no-op that writes nothing; **do not arm it here** — arming is not this skill's
call. When it IS armed, mirror the two staged governance events this ritual
produces (the emitter is `scripts/adapters/telemetry/serotine_gov.py`, ADR 0016
adoption step 4):

- **A disputed-class adjudication (proposed).** When this handoff records a call
  the orchestrator *proposes* in-session (a `confirmed-harmful` / causal-class /
  farm-batch dispute, or a §2a maturation that came back **dirty** — trust-ladder
  §1 Adjudication), the disputed subject is *held* by a partnered **freeze** on
  the same decision. Emit the pair (both share one `serotine.gov.id`), and record
  the printed id next to the ledger line so a later SWEEP can resolve it:

  ```sh
  python3 scripts/adapters/telemetry/serotine_gov.py adjudication-freeze \
    --subject-type merge-class --subject-ref MC-3 --stage proposed \
    --cause "MC-3 additive-index merge came back dirty (revert <SHA>)" \
    --report "<SoT path>#<ledger anchor>"
  # prints the shared serotine.gov.id — stamp it beside the ledger row
  ```

- **Its SWEEP resolution (ratified | overturned).** When Andrew confirms or
  rejects that call at the next SWEEP (step 4/5), resolve the **same** decision by
  its id — the freeze thaws by riding the terminal stage (no separate kind):

  ```sh
  python3 scripts/adapters/telemetry/serotine_gov.py adjudication-freeze \
    --subject-type merge-class --subject-ref MC-3 --stage ratified \
    --gov-id "<the id printed at proposed>"
  ```

**A `freeze` never stands alone** (ADR 0016 § OQ5, settled at the emitter step):
it is only ever emitted partnered with its adjudication on the shared id via the
`adjudication-freeze` command above — there is no bare-freeze invocation. The
emitter never fails this run: disarmed it no-ops, and any write error warns and
continues. See `launchd-kit/telemetry/README.md` § Emitters for the full
contract, the actor/stage conventions, and the arming vars.

