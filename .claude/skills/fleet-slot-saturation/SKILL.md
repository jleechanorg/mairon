---
name: fleet-slot-saturation
description: Route full PR lifecycles to Instinct, Gemini Agent or local cmux. Give Dots one bounded coding task or independent review. Apply continuous refill only to eligible multi-worker lanes.
---

# Fleet capacity and role routing

Summary in [SOUL.md](../../../mairon/SOUL.md). Full procedure below.

## Role routing

- Instinct and Gemini Agent are end-to-end coders. They own implementation, `/pr` and progression through Stage 5 `FINAL_READY`.
- Local cmux coding lanes may own the same end-to-end lifecycle.
- jlc-wa, jlc-mini and dot-secondary are one-shot coders for bounded slices, or independent `/cs` and Stage 5 reviewers. Do not assign them a multi-stage PR-driving loop. A seat never reviews its own work.
- Give each Dot at most one active dispatcher assignment. The `N/6 slots` figures in fleet reports count the internal workers a Dot runs within that assignment, not extra assignments. A one-shot assignment ends with its bounded artifact, exact head and handoff to an identified lifecycle driver.
- Before moving an existing PR, identify its writer, branch, exact head, current action, reviews and blocker. Preserve the current writer's in-flight unit, then confirm the replacement driver's pickup. Never create parallel writers or reuse review approval after a head changes.

## Capacity

- The six-internal-worker target and best-model guidance apply only where the selected multi-worker lane supports them. Never use Codex lanes or plan quota for Dot work.

## Continuous refill

- Every message to a multi-worker coder ends with the continuous-refill footer: whenever any internal worker slot finishes, backfill it immediately from the priority backlog before replying, so slots never drop to 0/6. This does not apply to one-shot Dot assignments.
- Footer text: `CONTINUOUS REFILL RULE: Whenever any of your 6 internal worker slots finishes, immediately backfill it from your priority backlog BEFORE replying — never batch-and-wait or drop to 0/6.`
- A dedicated review slot (see [stage5-review-slot](../stage5-review-slot/SKILL.md)) counts as one of the 6 slots and is refilled from the review queue.

## Progress and focus

- Require a first verifiable sign of progress (push, PR event, or named blocker) within 30 minutes of dispatch, else nudge or reassign.
- Keep each assistant focused on one assigned area rather than spending off-lane review cycles while its own lane has zero commits.
- Fix failing test setup once and post the failure on the PR (or the authorized task thread/bead for direct-to-main work) rather than looping broken variants.
- Repeated unchanged status notes are not progress; redirect the seat to its next concrete backlog item.
