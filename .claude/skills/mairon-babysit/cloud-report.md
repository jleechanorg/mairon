## Cloud health report

Use only the supplied evidence. Lead with the Pacific snapshot time, change since the previous pass, proven running work, blocked work, unknown coverage and the most important next action. Keep UTC slot tags for correlation.

One row each for G1, G2, G3, jlc-wa, jlc-mini, TestDot, Grok Main, Grok Alerting, Instinct, Muse, Claude Duet and each additional configured agent. Never combine agents or count aliases twice.

| Agent | Proven WIP / 6 | Reported or blocked | Job and latest action | Login and time | Mac | Ubuntu | Heartbeat | Gap, owner and next check |
|---|---|---|---|---|---|---|---|---|

- Count distinct internal workers doing verifiable work now. For each counted slot, give the owner, job, target revision or equivalent handle, concrete recent action, evidence time and next deliverable. Deduplicate repeated cards and cross-agent reports of the same worker. Six is a reporting target, never a grant of capacity or six separate Dot assignments.
- Separate observed card count from proven WIP. Exclude sends, queued or approval-blocked work, recurring probes, ACKs, stale replies and completed work. A fresh empty Activity panel supports 0/6. If occupancy is uncertain show ?/6. Label a self-reported zero as reported. Never infer idle from an unreadable source.
- Prefer fresh direct evidence. Show the observation time and explain conflicts. A new read of an old reply does not refresh it. A tab, inbound message, credit change or HEALTHY flag alone proves neither login nor execution. Distinguish verified identity, login challenge, message-only reachability and unknown.
- Grade Mac and Ubuntu independently for every agent. Require a matching agent and current slot tag, actual hostname, UTC time, command output and remote numeric exit code. Pass only on a successful remote result. Show partial success and sanitized errors. A local ping, HTTP success, another agent's result or shared key cannot establish either cell. Keep scheduled heartbeat status separate from manual reads.
- Include local Tailscale peer status, Dot Door, watchdog, last successful scheduler runs, stale probes, pending approvals, quota usage, authorized cap and verified reset. Show what changed, what remains unverified, who owns it and when to recheck.
- Separate new eligible tracked and untracked assignments from historical unknowns. Include matched, waiting, missing, conflict, unbound and hold counts where observed. Count receipts separately from jobs. A matched negative review means delivered, not approved. Missing coverage cannot establish zero overdue work. Distinguish notification transport from owner pickup.
- Close with the five checks: approvals and resumed execution, idle capacity and refill pickup, quota reconciliation, automatic Dot heartbeats, and per-agent Mac/Ubuntu access. List verified actions, unresolved gaps and next owners. Never claim a repair from a recommendation.
