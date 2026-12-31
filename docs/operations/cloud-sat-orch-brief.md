**cloud sat** is the headless Cloud Agent Health, Saturation & Tailscale worker. It runs as launchd job `org.mairon.cloud-sat` (`scripts/mairon_cloud_sat.py --once`, every 600s) and is managed by `mairon p1`; no cmux surface is required. Tracking bead: `orch-beqq` (related: `bd-dirt`, `bd-7q7u`, `bd-3or9`).

## Worker contract (headless)

Each pass (`--once`):

1. Refreshes `mairon_watchdog.py` and `mairon_seats_collector.py` (the deterministic scripts; unchanged).
2. Reads live state: `gemini-agent/config.json` (`approved_until`, read-only), `receipts.jsonl` (latest per G1/G2/G3), `seats.json`, `tailscale status --json`, `launchctl list`.
3. Atomically writes `~/.local/state/mairon-orch/cloud.json` (<1KB) with `updated_at`, `tailscale_ok`, `dot_door_ok`, `gemini_approved_until`, `seats`, `util`, `alerts`.
4. Writes `cloud-sat-status.json` `{updated_at, ok, alerts, requests_pending, requests_handled, fingerprint}`.
5. Handles queued asks from `~/.local/state/mairon-orch/cloud-sat-requests/<id>.json`: `scan`, or `recheck` with `seat` in `G1|G2|G3` (skipped when the latest receipt is <5 minutes old); results in `handled/<id>.result.json`. `extend_approved_until`, `approve_held`, `merge`, `deploy`, `credential` are rejected.
6. With `--notify`, sends one `cmux agent message` to `mairon p1` when the sorted alert set changes.

The worker never writes `approved_until`, never approves a held payment card, never prints secrets/tokens/door URLs. Exit 0 clean, 1 alerts, 2 precondition error.

## Hourly Cloud Sat pass

Cloud Sat owns health, capacity observations and safe recovery. Coord owns P0 assignment and mairon p1 owns P1. At every authorized hourly check, even with a green headline, reconcile the most recent scheduled UTC slot and perform all five checks below. Reuse an active pass. Preserve the existing 10-minute worker and comparison jobs, 30-minute quota checks, hourly :47 babysit slot and operator deadline. Never start a second schedule or renew a window from a report.

Before checking, verify the current operator window, Gemini config for all three seats, launchd status and receipt freshness. Flag missing G3, repeated unverified reads or expired approval. Check DNS, Tailscale peers, Dot Door and the live auto-approve/nudger extensions. Report inaccessible browser tools explicitly.

1. **Approvals.** Read the latest receipt for each of G1, G2 and G3. Verify the bound account and loaded Gemini Activity panel in background Aside. Count current cards before Earlier using stop controls, never the header. Inspect pending command, target, requesting owner and authority. Advance only already authorized routine prompts, then verify the card cleared and execution resumed. Preserve drafts, focus and unresolved human gates.
2. **Work and refill.** Compare current actions with the previous report. Recheck short bursts and stale replies. Distinguish a pre-send count from an actual post-send pickup. Verify target revisions and live checks rather than recycling an earlier worker message. Diagnose holds, genuine idle, blocked work, stale telemetry or failed delivery. Report actionable gaps to the owning coordinator and verify pickup separately. Respect [one assignment per Dot](../../.claude/skills/fleet-slot-saturation/SKILL.md) and the original writer.
3. **Quota and login.** Verify Duet and Muse identity, live usage, remaining authorized budget and reset in Pacific time. Compare the dated `p0.json` Duet credit record with the provider page and the latest explicit operator limit. The documented $480 cap on a $500 grant stands unless explicitly superseded. A state file alone cannot authorize a higher cap. Flag discrepancies for the owner. A reset estimate or a usage increase alone cannot establish available quota or active work. Preserve caps and holds.
4. **Dot heartbeats.** Inspect `~/.local/state/mairon-babysit/YYYYMMDDTHH/` for started, receipts, follow, errors and completion. During a running slot report pending. Verify each exact seat and tag. Diagnose browser contention, login, lock holder, read failure and timeouts. Let the scheduled owner finish. Serialize manual reads outside that pass. Reconcile uncertain sends against the original request without resending. Verify repair on a subsequent automatic receipt. A manual read cannot clear a missing heartbeat.
5. **Per-agent Tailscale.** Use [the heartbeat protocol](../../.claude/skills/mairon-babysit/SKILL.md#pass). Reuse verified receipts first. Cross-check host audit logs where available. For uncovered agents check their own authorized routes to Mac and Ubuntu independently, one host at a time. Where allowed, request only the existing read-only hostname and UTC probe with remote exit status under a unique seat and slot tag. If the route, account or authority is unavailable record the specific gap and next owner. No borrowed credentials, alternate identity or duplicate request.

**Assignment reconciliation.** Read `cloud-sat-routine.json` and compare with source receipts. For each new eligible dispatch check the attempt, owner, check time, evidence references and observation revision. Flag missing inputs to the original writer using [tracking](../../.claude/skills/mairon-steer/SKILL.md#track-reviews-and-findings-through-cloud-sat). Preserve historical unknowns. Verify a changed verdict in the next automatic tick and check coordinator pickup separately from notification transport.

**Output.** Use the [shared report format](../../.claude/skills/mairon-babysit/cloud-report.md). Save a timestamped private receipt in the current hourly task directory, or under `~/.local/state/mairon-orch/cloud-health/` when no directory is assigned. Record evidence times, verified changes, unresolved actions, owner and next check before returning. Report new problems or recoveries without replaying unchanged alerts.

## Boundaries (do NOT cross)
- Do **NOT** touch P0/P1 PR code, merges, deploys, or `priorities.json`.
- Do **NOT** extend `approved_until` past the live human 8-hour renewal.
- Do **NOT** print secrets, tokens, or door URLs, and never `killall`.

## Legacy surface notes (kept for reference)
- `cloud.json` now comes from the worker; do not hand-edit it or add `next_check_pt` (the 600s launchd cadence is the check).
- Only ping `coord` or `mairon p1` on **state changes** (new outage, HTTP 401, expiring window <1h, or route recovered). Resolve those surfaces by name. For `agy` surfaces, chain `cmux send-key Enter` after `cmux send`. Read back the last 5 lines if unsure it submitted.

## First action right now
1. After a restart, run `python3 scripts/mairon_orch_recover.py` and read `docs/operations/orch-restart-recovery.md`.
2. Run read-only checks: `tailscale status` (summary only), `launchctl list | grep -E 'gemini-activity|dot-door|mairon\.babysit'`, latest `~/.local/state/gemini-agent/receipts.jsonl` tail, and latest `~/.local/state/mairon-babysit/` folder `assessment.md`.
3. Verify the worker refreshed `~/.local/state/mairon-orch/cloud.json`. Treat missing or stale output as a monitoring gap. Never hand-edit worker state.
4. Complete the [hourly Cloud Sat pass](#hourly-cloud-sat-pass) and report the verified baseline.

## Auto-repair mandate (Jeffrey 2026-12-22 16:29 PT)
Do NOT just monitor and flag degraded seats — **actively attempt safe, documented recovery first**:
- **`G2` / `G1` / `G3` `unverified`:** check `org.jleechan.gemini-activity`, inspect receipts/selector in background Aside if reachable, and kickstart the job if stale (never extend `approved_until` past live human renewal).
- **`jlc-mini` / `jlc-wa` / `TestDot`:** verify Tailscale + `dot-door` service, run safe read-only health check, diagnose HTTP `401`/offline cause (never print tokens/secrets).
- **`Instinct` `ConnectionRefusedError`:** check local listener/port owner, verify whether iMessage bridge works as backup.
- **Claude Duet 30-min poll, auto-unblock & refill (`https://claude.ai/duet`, current authorized cap and weekly grant):** check Duet tasks and refresh `https://claude.ai/settings/usage` (lands on `https://claude.ai/new#settings/usage`) via background Aside `u0` (dedicated Duet credit under `$495` cap, never general weekly `%`) (zero focus stealing, never `focusTab`). Auto-approve routine **`Needs input`** prompts (installing repo Python/Node packages, Firestore emulator, running tests, pushing branch, opening a draft PR) — **never** auto-approve billing, Prod deploy, force-push, 2FA, or secret changes. Report finished tasks + remaining cap to `coord`/`p1-orch` for immediate P0 refill.
- **Muse 30-min poll, auto-unblock & refill (`https://muse.ai/`):** check Muse reachability (Tailscale + `muse.ai`) and live quota every 30m via background Aside `u0` (zero focus stealing, never `focusTab`). While healthy and under quota, auto-unblock routine prompts and report finished slots to the dispatch owner for refill — **never** auto-answer human-gate approvals (billing, Prod deploy, force-push, 2FA, secrets, or credential changes). Report quota + status changes to `coord`.
- **Stale-alert hygiene & hysteresis:** verify the worker clears resolved alerts (e.g. `mac_disk_low_6gb` once `df -h /Volumes/diskm-scratch` is `>= 20 GiB` free). Do not escalate single-tick transient scrapes (`btn0_x1`); escalate only after `>= 2` consecutive failed ticks.
- Escalate to `coord` / Jeffrey **ONLY** when a fix truly requires human action (2FA, credential rotation, physical Chrome restart, or expired 8h window).
- On **every cron tick**, drain this surface's inbox by name first (`cmux agent message` does NOT auto-wake `agy` CLI!).

## Status taxonomy (`HEALTHY` | `DEGRADED` | `BLOCKED`)
For each capability in the report, use UNVERIFIED if evidence is missing. Otherwise state the verified status and `fallback_route` (`local` | `tailscale_exec` | `none`):
- **`HEALTHY`:** direct local capability works (`fallback_route: "local"`).
- **`DEGRADED`:** ideal setup broken (e.g. missing local `gh`/`gcloud`), **but Tailscale `POST /exec` or another workaround works** (`fallback_route: "tailscale_exec"`). Report the verified fallback to the dispatch owner.
- **`BLOCKED`:** cannot use the capability anywhere (neither local nor Tailscale; `fallback_route: "none"`). Do not dispatch; auto-repair or escalate only if human-gated.

## Scheduled assignment comparison

The separate 600-second `org.mairon.cloud-sat-routine` job reads the coordinator's open `dispatches/*.json` receipts and `p0-review-assignments.json` entries under `~/.local/state/mairon-orch`. Its only state change is to its own `cloud-sat-routine.json`. It does not send worker commands or alter dispatch ownership.

For new standard receipts, add `--track` to the existing `mairon_dispatch_receipt.py write` command. Use the real scoped backlog ID, dispatch time, deadline and authorized window. Pass one JSON object on stdin with `expected` (review or finding), `repo`, `head`, `finding_ref`, `check` and `hold`. Use null for inapplicable references and no active hold. The writer uses its unique receipt filename as the immutable attempt ID and starts with no evidence. Existing untracked writes are unchanged.

When the coordinator verifies new evidence, pipe an update to `python3 -B scripts/mairon_dispatch_receipt.py observe-work RECEIPT_PATH`. Supply the source-assigned `revision` (consecutive positive integer per attempt, starting at 1), `now`, the current `probe` and `hold` (null if absent), and `events` as an array of newly verified observations. Copy all six identity fields from the receipt's `comparison.work` into each event. Only the coordinator that checked original evidence should write observations. The command validates structure and linkage, not the authenticity of stdin. It serializes updates per receipt and atomically saves accumulated events under `dispatches/observations/<receipt filename>`. Each scheduled tick reads the latest update automatically. The original receipt stays unchanged. Sequence observations at verification time, even within a single minute. Submit delayed records in order without renumbering. A stale revision cannot lift or restore a hold.

For P0 or other upstream producers, store the [approved compare-work input](https://github.com/jleechanorg/roadmap/blob/6429eca68a22d5c475fc2000d8a830106f24033c/sq-mairon-cloud-work-design-v2-2026-12-28.md) under `comparison` on the receipt or individual P0 entry. Use integer UTC **Unix minutes** for all times. The adapter preparing the observation checks the original timestamps and source evidence, including issuer, outcome, hold and immutable attempt. Never copy verification claims from a worker. Use the dispatch backlog ID (P0 assignment key), exact seat and original dispatch time (P0 sent_at). Refresh observations with the same attempt only when supported by evidence.

Each tick compares against current time. It excludes events and probes dated after the recorded observation. Read `comparisons` in the stamp for the source, next check, proof, recommendation and legacy overdue flag. P0 records have no corresponding legacy seat-based verdict. Unenriched records remain unknown. A delivery status cannot prove acknowledgment. No inferred owner, check or attempt is used.

Coord receives counts of changed actionable recommendations or evidence gaps. Check the local stamp to identify the affected assignment. Wait and hold remain silent. Failed notification attempts remain eligible next tick. Existing health notifications are independent. A malformed update is reported as unknown. A comparison never changes the result of the legacy overdue command.

## Cloud refill board (REFILL-1228)

Use the [P0 live handoff](p0-coord-brief.md#cloud-refill-board) for the live target field, verified owner, sender isolation, actual send time and comparison input.

Cloud Sat is the sole sender for coord's eligible cloud backlog. On each existing hourly check and promptly when work completes or a seat becomes available, reconcile fresh Activity, current assignment receipts, holds, queue owner confirmation and the competing Gemini `--fill` / extension routes. Coord owns job ranking and specifications. Keep parked P1 out of active scope and mark it parked. Refresh the manifest with complete verified coverage and run `python3 -B scripts/mairon_refill_live.py claim < "$manifest"`; the live CLI writes one locked intent to `~/.local/state/mairon-orch/refill-live.jsonl`. Use the existing fill transport as the sole sender. Persist transport with `python3 -B scripts/mairon_dispatch_receipt.py write --track --owner OWNER --now SENT_ISO --source-file MANIFEST --seat SEAT --task TASK --expected-artifact ARTIFACT --deadline ISO --backlog-id JOB --window-end ISO`, supplying comparison metadata on stdin. Independently verify pickup and artifact. Finish only with a retained disposition proof bound to that attempt. Reconcile ambiguous sends instead of retrying. Recompute immediately on confirmed completion or availability. Continue within the current operator window and holds.

When the active owned queue is empty, ask coord for eligible jobs from the four confirmed fallback streams: unowned WorldAI backend rewrites, bug or bad-code investigations, Slack/Gmail alerts leading to draft fixes, and independent reviews of merged PRs. Preserve existing owners and exclusions. Report incompatible, unavailable, capacity, refresh, parked, and no-eligible-work distinctly. Unknown coverage is incomplete, never zero. Existing routes or stale signals leave the affected seat pending until resolved.

The headless routine signals newly idle seats during the authorized window. The Cloud Sat operator verifies current Activity and executes the handoff. A notification alone never dispatches work. Keep the approved ISO end in `~/.local/state/mairon-orch/refill-live-window.json` under `until`. The existing Gemini launch agent reads that same window. During LIVE it fills only open, staged, matching claims. Activity and approval scans continue. Standalone Gemini CLI prompts resume after the live window to avoid racing a new claim. Dot heartbeat schedules are unchanged.

### Periodic idle work

Every 10 minutes and after completion, Cloud Sat reads `~/.local/state/mairon-orch/cloud-sat-routine.json` and verifies each `idle_work` suggestion against fresh Activity, source, head, owner, holds and the live window. A cue does not authorize a send. Use the existing live claim and receipt procedure. Separate send expiry from work deadline. Coord checks pickup on its 30-minute tick and follows up on missed cues.

Coord atomically publishes `refill-idle.json` in the same folder. Version 1 requires scope P0, complete=true, revision, ISO generated_at and until within the authorized end, and ordered jobs with id, owner (coord), immutable target, eligible seat names, stream, task, first_action and evidence. After active work, use the existing ten-minute routine to refill an exhausted feed from open GitHub reviews. If no unreviewed heads remain, root-cause Slack/Gmail alerts, audit code, evidence and human intent on main (48 hours then seven days for each), then continue the WorldAI rewrite. A retry requires the latest proven undelivered attempt number in `retry_after_attempt`. Never reuse an ID for a different target. Refresh on `idle_status=refresh`, including missing or stale inputs. Keep checking the stamp after inbox delivery. See roadmap `mairon-periodic-idle-2026-12-29.md`.


### Open review refill (Jeffrey, December 30)

Cloud Sat keeps the sole send route. Confirm the current open head, holds, provider availability, draft and prior reviews before claiming. Leave Duet’s unsent draft intact. The routine creates the anchor using the existing handoff when the window changes. Resolve a conflicting live window by pause, drain and successor handoff. A PID is diagnostic only. Preserve a held sender lock.

A proven undelivered attempt appears in `DELIVERY_BLOCKED`. Rotate once to a different free seat. Reconcile ambiguous attempts before retrying. Check `activity_ticks` in the routine stamp for two hours of observations. Unknown readings do not prove idleness or activity. Count provider-confirmed active seat ticks over all scheduled seat ticks and report unknowns separately.
