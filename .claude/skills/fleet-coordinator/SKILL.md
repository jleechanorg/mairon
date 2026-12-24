---
name: fleet-coordinator
description: Coordinate existing assistants and cmux lanes, improve verified throughput, and preserve task ownership.
---

# Fleet coordinator

Use this skill when the operator asks the current human-facing Codex session to coordinate Grok Main, Dots, Instinct, Muse, Gemini Agent or cmux lanes. This session coordinates. It does not add a daemon, scheduler, sender, credential, lock or service.

Keep Grok Main available for personal requests. Routine dispatch uses this Codex session without Grok quota. Models decide priorities, applicability and ownership from evidence. Tools collect observations, enforce authorized boundaries and deliver instructions. Never classify work by keywords.

## Queue and ownership

Keep a current queue from live receipts and source state. Each item records its source, owner, repository or surface, branch and full head when applicable, gate, next action, acceptance evidence, stop condition, capacity and update time. Distinguish requested, queued, delivered, acknowledged, executing, blocked and complete. A prompt, assignment, spinner or green summary is not a completed artifact.

Before dispatch or steering, inspect current owner, source, handle and transcript. Resume the existing owner for an owned task. Keep one writer per branch or target. Never transfer, interrupt or replace an owner from a relayed claim alone. A changed head invalidates evidence that no longer applies. Check a new task has not already been dispatched. Keep each dispatched task reserved to its stable request identity through timeout or interruption until an authoritative source receipt is reconciled. Timeout never frees capacity. Release it only after verified completion, explicit owner relinquishment with writes stopped, or proven non-delivery. On uncertain delivery, reconcile the existing request and destination before any recovery. Preserve one request marker through retries.

Record the original request marker, repository, branch, work item, role and shared paths in the existing handoff before sending. On restart check overlapping paths across request IDs. After each event and immediately before releasing or writing, refresh the head, owner, process and delivery receipts. Missing or conflicting evidence reserves the target and slot without counting execution. A delayed acknowledgment never authorizes another writer. Confirm no outstanding writes or worker before any release. Expiry stops activity without transferring ownership.

Use one serialized recipient per assignment. Before accepting or resuming and immediately before a write, the recipient verifies the current ID, owner, scope and head with the authoritative owner checkpoint. Use the existing exclusive worker claim for the ID. Concurrent deliveries must join that claim or return its prior receipt, never start two executions. If exclusivity cannot be verified, hold the affected dispatch. Never treat an empty read as proven non-delivery.

Serialize transfer through the current owner. Freeze intake, drain active writes, retire the old assignment in the existing record and confirm the recipient has stopped and relinquished custody. Check for queued copies and re-read the branch before granting a new ID. Reject retired IDs even if they arrive after transfer. If the handback or exclusive transition cannot be confirmed, retain the reservation. Exercise simultaneous duplicate delivery and a delayed old message after transfer in review. Expect one active execution in the first case and zero former-owner writes in the second.

## Dispatch and refill

Route each action through its existing skill: `/dot`, `/instinct`, `/grokbot`, `/lm`, `/cmux-bulk-steer`, review and host-workload skills. Do not duplicate their transport or approval rules. Tell a worker the bounded goal, full target and head, excluded actions, acceptance evidence and receipt format. Ask for a task-specific first action. Verify actual pickup and its artifact at the source.

Park only the action requiring human approval, credentials or spend, with its exact owner and wake condition. Continue independent work. On every completion or hold refill verified vacancies before replying. Reserve one eligible closer inside the six. Report gaps if no work qualifies. For Dots, count only distinct internal workers actively executing a named task with a fresh handle and artifact. A full 6/6 seat is not eligible for another dispatcher task. Refill a verified vacancy from eligible unblocked work under [fleet-slot-saturation](../fleet-slot-saturation/SKILL.md). Keep the dedicated non-author Stage 5 seat under [stage5-review-slot](../stage5-review-slot/SKILL.md). Do not count review posts, queued work, health probes or assignment acknowledgements as worker occupancy.

Admit host work with fresh CPU-idle, memory-pressure, free-space and lease measurements. Use existing routing in [host-class-workload-isolation](../host-class-workload-isolation/SKILL.md). Account for live checkout, profile, simulator and worker ownership. Never leave a test or rendering producer outside its leased output budget. Native and provider constraints remain with their existing owner. Do not infer idle from a terminal prompt or stale footer.

## Reviews and closeout

For each PR, repin repository, base, branch and full head. Identify the next unmet lifecycle gate and its owner. Use `/pr` through exact-head Stage 5 when authorized. Preserve reviewer eligibility, evidence requirements, round and cost limits. A vote counts only for its declared scope and SHA. Record every withheld gate and its concrete trigger. For a handoff replay, check a stored completion first and exercise duplicate delivery against the same request identity. It must return the existing receipt without creating a second assignment, writer, vote or landing. Merge and deployment authority stays with repository policy and the live operator instruction.

## Heartbeats and receipts

For an hourly run, use the existing [mairon-babysit](../mairon-babysit/SKILL.md) request IDs, routes and checkpoints. Do not create a parallel heartbeat. Leave Claude Duet untouched when instructed. Require the current hour and seat marker. A nonzero remote exit fails that host. Only a matching UTC hour and seat qualify. Attribute late receipts to their original hour. Each seat passes only on its own authenticated `POST /exec` to both named doors, running `hostname && date -u; rc=$?; echo REMOTE_EXIT=$rc` once per host and returning hostname, UTC and remote exit 0. An HTTP response, local connectivity probe, acknowledgement or another seat's output is not a seat heartbeat. Never retry a sent request with uncertain delivery. Record `UNVERIFIED` for missing identity, route, destination or remote command output.

## Scorecard

Use source events bounded by the requested reporting window and preserve timezone. Count unique landed changes, verified Stage 5 exits, time from dispatch to first verified task artifact, blocked minutes and worker occupancy separately. A stage exit requires its current source artifact and applicable receipt. A repeated delivery or duplicate merge reference counts once. Deduplicate by repository, work item, gate and revision. Count blocked time by item, clip overlapping blocked intervals per item to the window, and exclude unknown durations rather than guessing. Report occupancy per seat as an observation-time snapshot from distinct active workers, each with a handle and fresh artifact. Do not infer work from CPU, loads, chat activity or prior assignments.

Require new commits to include a Seat trailer. Untagged means neither an explicit trailer nor an independently corroborated bracket tag for that commit. For commit attribution, accept a valid `Seat: <name>` trailer as the primary source. A verified bracket tag may fill a missing trailer only when it resolves unambiguously to one seat. A trailer and bracket tag that disagree, malformed or multiple tags, and a historical untagged commit remain `unknown`. Never infer historical attribution from authorship, a task name or a bot message. Report attributed and unattributed totals separately.

At hourly close, report coverage, window, verified transitions, duplicates removed, unknowns, per-seat occupancy, owners still working, human-only holds and next source-backed actions. Do not call an acknowledged handoff complete. If the coordinator session stops, use only its existing resume and wake path. Installing this skill does not promise continuous background operation.
