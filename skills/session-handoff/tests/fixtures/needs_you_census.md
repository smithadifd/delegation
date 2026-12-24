# NEEDS-YOU — synthetic fixture (no personal content)

Ids, dates and keys are invented. Structure matches the standing scratchpad:
`### NY-<n> — title`, four mandatory fields, `added:`, `source:`, `key:`.
An entry with a `resolved:` line is closed.

## How this file works

- Pointer sections below are not asks.
- `### NY-0 — intro example that is not an entry` lives only in this prose
  and must not be counted: it is not under `## Open asks`.

## Open asks

### NY-1 — old open ask
- effort: 2 min
- unblocks: the oldest-item line
- default: stays open
- added: 2026-08-01
- source: fixture
- key: old-open-ask

### NY-2 — recent open ask
- effort: 1 min
- unblocks: the 24h due list
- default: stays open
- added: 2026-10-05
- source: fixture
- key: recent-open-ask

### NY-3 — brand new open ask
- effort: 1 min
- unblocks: nothing yet
- default: stays open
- added: 2026-10-07
- source: fixture
- key: brand-new-open-ask

### NY-4 — resolved while still listed under Open asks
- effort: 1 min
- unblocks: nothing
- default: n/a
- added: 2026-08-01
- source: fixture
- key: resolved-in-open
- resolved: 2026-10-01 — closed in place

### NY-5 — open ask with no added date
- effort: 1 min
- unblocks: the malformed report
- default: reported, not counted
- source: fixture
- key: missing-added

### Not-an-id — heading that is not an NY id
- effort: 1 min
- unblocks: the malformed report
- default: reported, not counted
- added: 2026-08-01
- source: fixture
- key: bad-heading

### NY-6 — combined fields on one line
- effort: 1 min
- unblocks: inline-field parse
- default: stays open
- added: 2026-09-01 · source: fixture · key: combined-line

### NY-7 — backdated added prefix
- effort: 1 min
- unblocks: the oldest-item line
- default: stays open
- added: ≤2026-07-11 (backdated in the fixture; never reset)
- source: fixture
- key: backdated-added

### NY-8 — exactly 21 days old
- effort: 1 min
- unblocks: the 21-day boundary
- default: not promoted
- added: 2026-09-16
- source: fixture
- key: exactly-21-days

### NY-9 — 22 days old
- effort: 1 min
- unblocks: the 21-day promotion list
- default: promoted
- added: 2026-09-15
- source: fixture
- key: twenty-two-days

## Held by Andrew

- held pointer · key: held-pointer — not an ask

## Carried, informational

- carried pointer · key: carried-pointer — not an ask

## Resolved

### NY-100 — old resolved ask
- effort: 1 min
- unblocks: nothing
- default: n/a
- added: 2026-07-01
- source: fixture
- key: old-resolved
- resolved: 2026-08-01 — answered
