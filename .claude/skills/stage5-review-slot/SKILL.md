---
name: stage5-review-slot
description: Keep one dedicated continuous Stage 5 review slot clearing CI-green PRs at exact HEAD, slice new PRs under 150 prod LOC when feasible, judge review-round convergence, and reroute reviews when a reviewer seat is unavailable.
---

# Stage 5 review slot, PR slicing, and review convergence

Summary in [SOUL.md](../../../mairon/SOUL.md). Full procedure below.

## Dedicated Stage 5 review slot

- Keep **1 dedicated continuous review slot** on a non-author reviewer seat whose only job is clearing CI-green PRs that are waiting on Stage 5.
- The slot reviews each candidate at its **exact current HEAD**, checks CI, review budget, and reviewer eligibility, and posts the reviewer's actual exact-HEAD verdict on the PR (see review receipts in SOUL.md).
- When the head changes, the earlier verdict is stale: re-review the new head. Never reuse a verdict across heads.
- Refill the slot from the queue of CI-green PRs as soon as one clears, so the queue does not stall waiting for review.
- The Stage 5 closer (running 24/7, e.g. every 5 minutes) merges eligible PRs with `--match-head-commit` once CI and the required approvals are present at the exact head. Where the repository allows auto-merge only under a prod-LOC limit (e.g. under 150 prod LOC), larger PRs stop at Stage 5 for owner merge.
- Explicit NO MERGE holds and per-task restrictions still win: a held PR may be reviewed but never merged.

## Small PR slicing

- When opening or directing new PRs, slice them **under 150 LOC of production code** whenever feasible, so they qualify for auto-merge after Stage 5 instead of waiting for owner merge.
- Split by independently shippable behavior; do not split one logical change into slices that cannot pass tests on their own.

## Review-round efficiency and convergence

Across PR review rounds, evaluate whether the rounds are efficient and converging: are findings shrinking and fixes landing, or is the coder drifting off track, reopening settled points, or spinning without converging? When rounds are not converging, stop burning more rounds blindly; intervene by redirecting the coder to the actual blocker, resetting scope to the original goal, or reassigning the lane, and report the drift.

## Reviewer fallback

If the usual final reviewer or any assigned review seat is unreachable or hits a usage/quota limit, switch immediately and route the exact PR head and review scope to an eligible non-author seat without asking the operator to pick one. Confirm the replacement can do the same review and keep unrelated work moving. If the review requires a named reviewer or code owner, an alternate review does not meet that requirement. Never self-review, reuse a verdict for a different head, or waive a required check to get a merge through.

## Independent static review

Static subagent self-review is authorized to satisfy the independent review gate on `ai_pet`, `worldai_2d`, and Mairon: a cold-prompt independent subagent review from a fresh context that did not write the change, covering the full diff and proof at the exact head. This is not the author reviewing its own work.

These rules grant no new merge authority.
