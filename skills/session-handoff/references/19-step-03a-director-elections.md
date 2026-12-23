### 3a-director. Lift director-channel elections
The close seat (the ROLL/CHART running `/session-handoff --write`) owns the
lift. When a director channel exists for the session (`<scratch>/reply-N.md` files
named by the kickoff), transcribe EVERY `reply-N.md` in the director directory into
the ledger stamp — every file gets exactly one line:

```
lifted: reply-N.md · <what changed> · <who elected, dated>
```
OR
```
skipped: reply-N.md · no lane/merge/standing-election change
```

When the election needs Andrew's hand, transcribe it ALSO into `needs-you.md` via
the existing append path (step 3b(a)).

**Write-rail:** reply-file count == lifted + skipped lines; a close that cannot
account for a file says so in one line.

