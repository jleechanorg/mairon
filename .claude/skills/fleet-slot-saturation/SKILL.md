---
name: fleet-slot-saturation
description: Keep every multi-worker coding assistant fully saturated with 6 internal workers, continuous refill from the priority backlog, 30-minute first-progress checks, and single-area focus.
---

# Fleet slot saturation and continuous refill

Summary in [SOUL.md](../../../mairon/SOUL.md). Full procedure below.

## Capacity

- Always tell Dots to use **6 internal coding workers** on the **best model possible**. Never use Codex lanes or Codex plan quota, and do not block if a specific model name cannot be selected.
- Each Dot has at most one active dispatcher assignment. Within that assignment, use its own internal subagents or workers when useful; they do not create extra assignments or start a separate job.

## Continuous refill

- Every message to a multi-worker coder (Dots) ends with the continuous-refill footer: whenever any internal worker slot finishes, backfill it immediately from the priority backlog before replying, so slots never drop to 0/6.
- Footer text: `CONTINUOUS REFILL RULE: Whenever any of your 6 internal worker slots finishes, immediately backfill it from your priority backlog BEFORE replying — never batch-and-wait or drop to 0/6.`
- A dedicated review slot (see [stage5-review-slot](../stage5-review-slot/SKILL.md)) counts as one of the 6 slots and is refilled from the review queue.

## Progress and focus

- Require a first verifiable sign of progress (push, PR event, or named blocker) within 30 minutes of dispatch, else nudge or reassign.
- Keep each assistant focused on one assigned area rather than spending off-lane review cycles while its own lane has zero commits.
- Fix failing test setup once and post the failure on the PR (or the authorized task thread/bead for direct-to-main work) rather than looping broken variants.
- Repeated unchanged status notes are not progress; redirect the seat to its next concrete backlog item.
