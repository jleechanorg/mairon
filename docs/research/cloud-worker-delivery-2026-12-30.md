# Cloud worker delivery audit

December 30, 2026, Pacific time. The investigation started at midnight. Four parallel read-only lanes checked public documentation, GitHub results, queue state and heartbeat routing. The primary operator verified provider activity through background Aside tabs and checked the deployed code at 01e9f18.

## Where progress disappeared

* At 12:02 AM the Cloud Sat operator reconciled G3 attempt 55 and G1 attempt 57. The [G3 review](https://github.com/jleechanorg/worldarchitect.ai/pull/13289#issuecomment-8213502393) arrived at 11:22 PM and the [G1 review](https://github.com/jleechanorg/worldarchitect.ai/pull/13283#issuecomment-8214021499) at 11:46 PM on December 29. That left the completed work reserved for roughly 39 and 16 minutes. Sources include the live journal and verified-live-55.json and verified-live-57.json in the operator dispatch directory.
* The renewed sender window ended at 11:13 AM, but the ten-job owner feed expired at 8:56 PM the previous evening. The deployed [idle handoff](https://github.com/jleechanorg/mairon/blob/01e9f18/scripts/mairon_cloud_sat_routine.py#L155-L198) returns refresh for an expired feed. The [notification path](https://github.com/jleechanorg/mairon/blob/01e9f18/scripts/mairon_cloud_sat_routine.py#L210-L250) depends on newly idle seats for idle-work instructions. An expired list with no free seats can therefore remain silent.
* At 12:04 and 12:05 AM, the G2 and G1 send receipts each recorded zero active and a verified marker. The [collector](https://github.com/jleechanorg/mairon/blob/01e9f18/scripts/mairon_cloud_sat.py#L465-L493) displayed both as idle. Their later Activity panels each showed one task. A fresh send receipt can carry an activity count sampled before pickup.
* At 12:06 AM coord published periodic-idle-20261230-0006 after the audit request. The deployed allocator accepted all 12 entries through 11:13 AM. It returned no new offers with three existing reservations. Only G1, G2 and G3 were eligible. The scheduled routine last observed at 11:45 PM still showed the earlier refresh state.
* The [heartbeat reader](https://github.com/jleechanorg/mairon/blob/01e9f18/scripts/mairon_cloud_sat.py#L327-L358) expects a matching hourly tag. The 07 UTC slot had an empty receipts file when checked. Direct Dot replies do not satisfy that protocol. jlc-wa delivered a visual verdict at 11:58 PM. TestDot and jlc-mini reported zero active. jlc-mini reported no authorized host credential handle. No host outage follows from that result.
* Aside showed 11 Duet tasks needing input and a notice that a scheduled run had been skipped before the weekly reset. Muse reported exhausted usage. Grok Main last reported at 11:46 PM and Grok Alerting at 8:12 PM. Instinct replied at 12:04 AM about relaying review results. These are point observations, not evidence of sustained occupancy.

## Highest-value change

Join the existing reservation, provider observation and durable result by attempt before calculating availability. Record when each observation was made. Treat a verified send as awaiting pickup until a later observation or matching result arrives. On every cycle, reconcile exact results before allocating. Never resend an uncertain attempt. Report expired owner input separately even if all seats are reserved. Keep Cloud Sat as sole sender and preserve holds.

A useful replay check is to feed the recorded zero-count sends followed by active observations and then the matching comments twice. Expect one reservation per attempt, no duplicate delivery, one verified completion and a fresh allocation decision. This is a recommendation, not deployed behavior.

## Primary sources checked December 30, 2026

The [GitHub REST issue comment API](https://docs.github.com/en/rest/issues/comments#get-an-issue-comment) exposes the comment identifier, issue, author, time and body. Match those fields against the assigned target and revision before accepting the result. The [Amazon SQS Developer Guide](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html) describes duplicate delivery during processing and visibility timeout behavior. It supports the rationale for idempotent reconciliation. Mairon uses a local journal, so the SQS guidance is an analogy only.

## Follow-up at 12:08 AM

On P0 surface 275, coord received the owner-refresh request at 12:05 AM and published the new feed. Cloud Sat on surface 274 remained sole sender. G2 attempt 58 and G1 attempt 59 each showed one Gemini task awaiting approval on the second inspection. G3 attempt 60 was sent at 12:07:10 AM and produced [a matching review](https://github.com/jleechanorg/worldarchitect.ai/pull/13250#issuecomment-8214513947) at 12:08:01 AM. Its panel briefly showed zero in between. Neither zero activity nor a successful send is a terminal result. The operator reported the next reconciliation check for approximately 12:20 AM. No new release or continuous utilization was verified.
