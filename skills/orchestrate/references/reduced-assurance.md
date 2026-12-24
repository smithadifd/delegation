# Reduced assurance

A row is `reduced-assurance` when its review lost a second model family, or
when the user's pool configuration ranks a model above the shipped order for
the row's work kind. The label is information, not a gate: the row builds,
reviews and merges as usual.

Compute it per row, once the builder model is chosen:
The check uses the first available model each review kind can run, in its
configured order; a later candidate does not supply assurance unless selected.

```
python3 ~/claude-toolkit/scripts/row_assurance.py --work-kind <kind> --builder <model> [--config <file>] [--unavailable-pool <pool> ...]
```

It prints `reduced-assurance: <one-line reason>` or `full-assurance` and exits 0
either way. A caller treats exit 3 (bad configuration) or 4 (undeclared work kind) as "no label, continue", never as a reason to stop the row. Pass `--unavailable-pool` for a pool the meter board shows exhausted.

The combined meter board also prints the status when given `--work-kind`,
`--builder`, and optionally `--pool-config` and `--unavailable-pool`.

Carry the one-line reason, verbatim, in three places:

- the continuation packet, on the row's line, as `reduced-assurance: <reason>`;
- the row's ledger note: `row-item.sh note <ID> 'reduced-assurance: <reason>' --key reduced-assurance` with common harness/agent options;
- the close's per-item outcome record, beside the outcome and merge class, as `reduced-assurance: <reason>`.

Never put it in a PR body or a code comment. Never park, refuse or skip a row
because of it. A full-assurance row carries no marker.
