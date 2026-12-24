---
name: orchestrate-core
kind: portable
description: >
  Drive a queue of work items through build, independent review, and merge recommendation.
---

# Orchestrate Core

Drive a queue of self-contained work items through implementation and adversarial review to a merge recommendation.

The core enforces a strict division of responsibility: worker agents build changes and conduct empirical reviews, while the orchestrator retains all evaluation, direction, and merge judgment.

## Core Lifecycle

Every work item in the queue advances through three distinct stages:

1. **Build**: An isolated worker receives a self-contained brief containing explicit requirements, constraints, and safety rails. The worker delivers changes onto a designated draft branch or pull request with verifiable mutation evidence.
2. **Independent Review**: One or more fresh-context reviewer agents examine the change independently. Reviewers operate in read-only isolation, probe observable behavior empirically (executing tests and reproduction commands), and submit structured findings.
3. **Merge Recommendation**: The orchestrator evaluates reviewer verdicts and verification evidence against configured policy to produce a merge recommendation.

## Inviolable Rails

The public core enforces these constraints by default:

- **Never merge on its own authority by default**: Merging requires direct operator approval. The default merge policy is `human`, preserving draft-pull-request landing.
- **Never read or manage secrets**: Credentials, tokens, and private key stores remain outside the execution boundary.
- **Never bypass verification**: Every change must produce concrete mutation proof before review.
- **Strict reviewer independence**: Reviewers must run in fresh contexts with no author memory and execute read-only empirical checks.

## Configuration Schema

The core is configured through nine keys, each providing standalone defaults requiring zero external services:

1. `scratch_root`: Path for run artifacts, logs, and builder outputs (`~` is expanded).
   - Default: `"./.orchestrate"`
2. `ticket_adapter`: Adapter for reading work briefs and reporting status.
   - Default: Local markdown file adapter (`MarkdownTicketAdapter`). Reads and durably writes tickets in documented Markdown format.
3. `sot_adapter`: Adapter for recording durable decisions and checkpoints.
   - Default: Local markdown log adapter (`MarkdownSotAdapter`). Durably records decisions and checkpoints to disk.
4. `notifier`: Broadcast notifications for blocking alerts or informational events.
   - Default: Standard output notifier (`StdoutNotifier`).
5. `pool_policy`: Worker allocation and concurrency policy for builders and reviewers.
   - Default: Single-lane concurrency (`SingleLanePoolPolicy`, 1 builder, 1 reviewer) with ordered providers and concurrency floors.
6. `review_lanes`: List of configured review lanes with independent context and verdict parsing.
   - Default: One unconfigured empirical review lane (`DefaultReviewLane`). Returns an unavailable verdict; a real review lane must be configured before anything can be recommended for merge.
7. `guard`: Safety policy guarding destructive actions, mutation proof, and confinement.
   - Default: Fails closed (`DefaultGuard`, refuse_destructive=True), refusing destructive commands, unrecognized operations, missing targets, and unverified mutation, confinement, envelope, and Git-state checks.
8. `merge_policy`: Merge recommendation behavior (`recommend`, `human`, or `session`).
   - Default: `human` (requires direct operator approval and preserves draft-PR landing).
9. `ci_reader`: Status reader for automated test and check results at individual job granularity.
   - Default: Local stub reporting unknown status (`DefaultCiReader`).
