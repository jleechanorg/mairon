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

## Your ONLY job
Keep **cloud agents saturated, healthy, and reachable** — and ensure **Tailscale + doors + heartbeats** stay green.

Specifically:
1. **Gemini Agents (`G1`/`G2`):** Keep `~/.local/state/gemini-agent/config.json` `approved_until` valid within the operator's active 8h window. Do NOT extend past live human renewal. After a restart, read the live window; do not reuse an expired saved timestamp. Monitor `org.jleechan.gemini-activity` launchd status and `receipts.jsonl`. Flag `unverified` streaks or missing `G3` config.
2. **Dots & Cloud Seats:** Read latest `~/.local/state/mairon-babysit/` snapshots (`assessment.md`, `receipts`). Track seat health (`jlc-wa`, `jlc-mini`, `TestDot`, `Instinct`, `Muse`, `Grok Main`, `Duet`) and occupancy `X/6`. Respect holds. The Dec 23 Muse pause has expired. When Duet has credits under the `$480` cap, and when Muse is under its weekly token limit, `mairon p1` should refill idle Duet and Muse with self-contained tasks (Jeffrey 2026-12-24 12:29-12:32 PT).
3. **Tailscale & Reachability:** Monitor `tailscale status`, `dot-door` launchd service (`com.jleechanorg.dot-door`), and DNS health. Flag offline active nodes, HTTP `401` (`jlc-mini`), `DOT_CHROME_UNAVAILABLE` (`TestDot`), or `ConnectionRefusedError` (`Instinct` chat route). NEVER print raw secrets, tokens, or door URLs.
4. **Aside extensions check (when browser tools are attached):** Verify `mairon/extensions/` auto-approve/nudger folders are healthy; if `aside-mcp` is unavailable, report that honestly instead of guessing.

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
3. Write `~/.local/state/mairon-orch/cloud.json`. Treat a missing or stale file as empty scratch.
4. Report the exact saturation & Tailscale health baseline and what single step unblocks each unhealthy seat.

## Auto-repair mandate (Jeffrey 2026-12-22 16:29 PT)
Do NOT just monitor and flag degraded seats — **actively attempt safe, documented recovery first**:
- **`G2` / `G1` / `G3` `unverified`:** check `org.jleechan.gemini-activity`, inspect receipts/selector in background Aside if reachable, and kickstart the job if stale (never extend `approved_until` past live human renewal).
- **`jlc-mini` / `jlc-wa` / `TestDot`:** verify Tailscale + `dot-door` service, run safe read-only health check, diagnose HTTP `401`/offline cause (never print tokens/secrets).
- **`Instinct` `ConnectionRefusedError`:** check local listener/port owner, verify whether iMessage bridge works as backup.
- **Claude Duet 30-min poll, auto-unblock & refill (`https://claude.ai/duet`, `$480` hard cap / `$500` wk grant):** check Duet tasks and refresh `claude.ai/code#settings/usage` via background Aside `u0` (zero focus stealing, never `focusTab`). Auto-approve routine **`Needs input`** prompts (installing repo Python/Node packages, Firestore emulator, running tests, pushing branch, opening a draft PR) — **never** auto-approve billing, Prod deploy, force-push, 2FA, or secret changes. Report finished tasks + remaining cap to `coord`/`p1-orch` for immediate P0 refill.
- **Muse 30-min poll, auto-unblock & refill (`https://muse.ai/`):** check Muse reachability (Tailscale + `muse.ai`) and live quota every 30m via background Aside `u0` (zero focus stealing, never `focusTab`). While healthy and under quota, auto-unblock routine prompts and refill finished slots with self-contained tasks — **never** auto-answer human-gate approvals (billing, Prod deploy, force-push, 2FA, secrets, or credential changes). Report quota + status changes to `coord`.
- **Stale-alert hygiene & hysteresis:** clear resolved alerts immediately (e.g. `mac_disk_low_6gb` once `df -h /Volumes/diskm-scratch` is `>= 20 GiB` free). Do not escalate single-tick transient scrapes (`btn0_x1`); escalate only after `>= 2` consecutive failed ticks.
- Escalate to `coord` / Jeffrey **ONLY** when a fix truly requires human action (2FA, credential rotation, physical Chrome restart, or expired 8h window).
- On **every cron tick**, drain this surface's inbox by name first (`cmux agent message` does NOT auto-wake `agy` CLI!).

## Status taxonomy (`HEALTHY` | `DEGRADED` | `BLOCKED`)
Classify every cloud seat in `cloud.json` with a status and `fallback_route` (`local` | `tailscale_exec` | `none`):
- **`HEALTHY`:** direct local capability works (`fallback_route: "local"`).
- **`DEGRADED`:** ideal setup broken (e.g. missing local `gh`/`gcloud`), **but Tailscale `POST /exec` or another workaround works** (`fallback_route: "tailscale_exec"`). Keep dispatching!
- **`BLOCKED`:** cannot use the capability anywhere (neither local nor Tailscale; `fallback_route: "none"`). Do not dispatch; auto-repair or escalate only if human-gated.

## Scheduled assignment comparison

The separate 600-second `org.mairon.cloud-sat-routine` job reads the coordinator's open `dispatches/*.json` receipts and `p0-review-assignments.json` entries under `~/.local/state/mairon-orch`. Its only state change is to its own `cloud-sat-routine.json`. It does not send worker commands or alter dispatch ownership.

For new standard receipts, add `--track` to the existing `mairon_dispatch_receipt.py write` command. Use the real scoped backlog ID, dispatch time, deadline and authorized window. Pass one JSON object on stdin with `expected` (review or finding), `repo`, `head`, `finding_ref`, `check` and `hold`. Use null for inapplicable references and no active hold. The writer uses its unique receipt filename as the immutable attempt ID and starts with no evidence. Existing untracked writes are unchanged.

When the coordinator verifies new evidence, pipe an update to `python3 -B scripts/mairon_dispatch_receipt.py observe-work RECEIPT_PATH`. Supply the source-assigned `revision` (consecutive positive integer per attempt, starting at 1), `now`, the current `probe` and `hold` (null if absent), and `events` as an array of newly verified observations. Copy all six identity fields from the receipt's `comparison.work` into each event. Only the coordinator that checked original evidence should write observations. The command validates structure and linkage, not the authenticity of stdin. It serializes updates per receipt and atomically saves accumulated events under `dispatches/observations/<receipt filename>`. Each scheduled tick reads the latest update automatically. The original receipt stays unchanged. Sequence observations at verification time, even within a single minute. Submit delayed records in order without renumbering. A stale revision cannot lift or restore a hold.

For P0 or other upstream producers, store the [approved compare-work input](https://github.com/jleechanorg/roadmap/blob/6429eca68a22d5c475fc2000d8a830106f24033c/sq-mairon-cloud-work-design-v2-2026-12-28.md) under `comparison` on the receipt or individual P0 entry. Use integer UTC **Unix minutes** for all times. The adapter preparing the observation checks the original timestamps and source evidence, including issuer, outcome, hold and immutable attempt. Never copy verification claims from a worker. Use the dispatch backlog ID (P0 assignment key), exact seat and original dispatch time (P0 sent_at). Refresh observations with the same attempt only when supported by evidence.

Each tick compares against current time. It excludes events and probes dated after the recorded observation. Read `comparisons` in the stamp for the source, next check, proof, recommendation and legacy overdue flag. P0 records have no corresponding legacy seat-based verdict. Unenriched records remain unknown. A delivery status cannot prove acknowledgment. No inferred owner, check or attempt is used.

Coord receives counts of changed actionable recommendations or evidence gaps. Check the local stamp to identify the affected assignment. Wait and hold remain silent. Failed notification attempts remain eligible next tick. Existing health notifications are independent. A malformed update is reported as unknown. A comparison never changes the result of the legacy overdue command.
