# Synthetic wave

## Queue DI — mixed merge receipts

| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| DI1 | Consistent receipt for `acme/toolkit#11` | builder | S | fixture | TAG: BAU |
| DI2 | PR: `acme/toolkit#22` | fixture | S | fixture | TAG: BAU |
| DI3 | Wrong merge commit receipt | builder | S | fixture | TAG: BAU |
| DI4 | PR: `https://github.com/acme/toolkit/pull/44` | fixture | S | fixture | TAG: BAU |
| DI5 | Consistent `--merged` form despite a differing stamp: `acme/toolkit#55` | builder | S | fixture | TAG: BAU |
| DI6 | Consistent live `RECEIPT MERGED` grammar: `acme/toolkit#88` | builder | S | fixture | TAG: BAU |
| DI8 | Mismatched `RECEIPT MERGED` time: `acme/toolkit#97` | builder | S | fixture | TAG: BAU |
| — | Not a row despite naming `acme/toolkit#99` | builder | S | fixture | orphan probe owns it |

**DI1**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: verify consistent receipt
OUTCOME: probe stays quiet
QUESTIONS: none
DECISIONS: 2026-09-24T10:00:00Z DI1 acme/toolkit#11 reviewed-head 1111111 MERGED aaaaaaa

**DI2**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: detect unstamped merge
OUTCOME: probe emits finding
QUESTIONS: none
DECISIONS: none yet

**DI3**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: detect receipt disagreement
OUTCOME: probe emits mismatch
QUESTIONS: none
DECISIONS: 2026-09-24T12:00:00Z DI3 https://github.com/acme/toolkit/pull/33 reviewed-head 3333333 MERGED deadbee

**DI4**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: ignore unmerged PR
OUTCOME: probe stays quiet
QUESTIONS: none
DECISIONS: none yet

**DI5**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: the `--merged` form's leading stamp is writeback's clock, not GitHub's mergedAt; only the commit is comparable in this grammar
OUTCOME: probe stays quiet
QUESTIONS: none
DECISIONS: 2026-09-24T13:00:00Z DI5 acme/toolkit#55 reviewed-head 5555555 MERGED ddddddd

**DI6**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: accept the live `--receipt` grammar when consistent
OUTCOME: probe stays quiet
QUESTIONS: none
DECISIONS: 2026-09-24T22:47:58Z DI6 acme/toolkit#88 reviewed-head ef38bc3 RECEIPT MERGED 2026-09-24T22:47:39Z as 85b6f6e0c024a5dc (squash, --match-head-commit), closing wave DH at 8 of 8.

**DI8**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: detect a `RECEIPT MERGED` time that disagrees with GitHub's mergedAt
OUTCOME: probe emits mismatch
QUESTIONS: none
DECISIONS: 2026-09-24T15:00:05Z DI8 acme/toolkit#97 reviewed-head 4444444 RECEIPT MERGED 2026-09-24T14:59:00Z as eeeeeee (squash, --match-head-commit), trailing prose after the sha.

## Queue DL — bare PR number, repo only from context

| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| DL1 | Receipt-only PR reference, no `repo#n` or URL anywhere in the row | builder | S | fixture | TAG: BAU |

**DL1**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: resolve a bare receipt PR number via --repo, and refuse (not skip) without it
OUTCOME: probe reports via --repo, could_not_verify without it
QUESTIONS: none
DECISIONS: 2026-09-24T22:47:58Z DL1 514 reviewed-head 343eed8 RECEIPT MERGED 2026-09-24T22:47:39Z as 784634f6ef0270e7 (squash, --match-head-commit), closing.

## Queue DJ — not selected

| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| DJ1 | PR: `acme/toolkit#77` | fixture | S | fixture | TAG: BAU |

## Queue DK — verification failure

| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| DK1 | Unverifiable receipt-owned PR | fixture | S | fixture | TAG: BAU |

**DK1**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: verify receipt-form ownership
OUTCOME: probe attempts live verification
QUESTIONS: none
DECISIONS: 2026-09-24T16:00:05Z DK1 acme/toolkit#66 reviewed-head 6666666 RECEIPT MERGED 2026-09-24T16:00:00Z as 6666666

## Queue DP — explicit PR field

| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| DP1 | PR: TBC / #77 | fixture | S | fixture | TAG: BAU |

**DP1**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: recognize a bare reference in an explicit PR field
OUTCOME: probe verifies the referenced pull request
QUESTIONS: none
DECISIONS: none yet

## Queue DN — explicit no-PR values

| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| DN1 | PR: none | fixture | S | fixture | TAG: BAU |
| DN2 | PR: n/a | fixture | S | fixture | TAG: BAU |
| DN3 | PR: TBC | fixture | S | fixture | TAG: BAU |

**DN1**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: represent a record with no pull request
OUTCOME: probe stays quiet
QUESTIONS: none
DECISIONS: none yet

**DN2**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: represent a record with no pull request
OUTCOME: probe stays quiet
QUESTIONS: none
DECISIONS: none yet

**DN3**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: represent a record with no pull request
OUTCOME: probe stays quiet
QUESTIONS: none
DECISIONS: none yet

## Queue DX — cited reference

| # | Item | Who | Size | Source | Constraints / gate |
|---|---|---|---|---|---|
| DX4 | Capacity notes cite another record's PR `homelab-infra#41`; this record owns no PR | fixture | S | fixture | TAG: BAU |

**DX4**
contract: v3
INTENT: MECHANICAL
ORIGIN: fixture
GOAL: distinguish a citation from ownership
OUTCOME: the citation is informational
QUESTIONS: none
DECISIONS: none yet
