## CHART brief template

The brief that launches a CHART seat must name the wave to refill, the
`BINDING CONSTRAINT:` line the queue must be sized against, and the
`Director scratch:` line when director-supervised.

```text
WAVE: <wave name / resolved SoT path>
BINDING CONSTRAINT: <constraint>
Director scratch: <absolute path>
```

Fill `<constraint>` with the binding limit for this wave — e.g. CI saturation,
lanes draining, a freeze, a pool floor. The `BINDING CONSTRAINT:` line is
**required**. If there is genuinely no binding constraint this wave, the only
allowed empty form is:

```text
BINDING CONSTRAINT: none named
```

A brief without a `BINDING CONSTRAINT:` line is malformed. The seat prints the
line in its opening receipt, includes it at the head of the survey header, and
sizes the queue against it.

A brief for a director-supervised CHART seat carries this line naming the
director's scratch directory (the seat appends routine check-ins to
`<that dir>/checkins.md`); omit it only when no director supervises the seat.
See the director card (`skills/orchestrate/references/seat-cards/director.md`)
for the requirement.
