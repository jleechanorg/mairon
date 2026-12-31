---
name: mairon-hourly-loop
description: Run Mairon's full hourly coordinator loop: quota + expiry report from the dedicated quota workspace, /mairon-audit --hours 1 last-hour audit, /timeline next-hour forecast, babysit/PR check, and scoped /harness --fix inside jleechanorg/mairon (SOUL.md/AGENTS.md <=200 lines, symlinks, skills, and deterministic Rust fleet scripts).
---

# Mairon Hourly Loop

Single entry point for Mairon's hourly coordinator pass. Composes the existing read-only launchd jobs (`org.mairon.audit` at `:00` and `org.mairon.babysit` at `:47`) with quota tracking, a `/timeline` forecast, and a repo-scoped `/harness --fix` pass on `jleechanorg/mairon`. For a repeating audit-and-forecast loop at any other duration, use `/mairon-loop`.

## Required Steps (Every Hour)

1. **Quota & Expiry Report (`cli-quota-audit`)**
   - Probe only idle surfaces in the dedicated `quota` cmux workspace (`workspace:1000500033`):
     - `surface:1000500265` (**`agy`**): run `/usage`, scroll to top, and **always report BOTH groups with reset/expiry times**:
       - `GEMINI MODELS` (weekly % + refresh, 5h % + refresh)
       - `CLAUDE AND GPT MODELS` (weekly % + refresh, 5h % + refresh — **do NOT spend unless the operator asks**)
     - `surface:1000500266` (**`claude`**): send one tiny test message (e.g. `test`) first if the session is fresh/0-token idle (otherwise `/usage` returns `Couldn't load usage data`), then run `/usage` and read weekly `% used` + reset timestamp; fall back to `https://claude.ai/settings/usage` via background Aside tab (`/browser` — never `focusTab`, verify focus unchanged, close tab after read) for holiday 2x/free-reset expiry and Duet credit.
     - `surface:1000500267` (**`codex`**): run `/status` (weekly % + exact reset timestamp).
   - Also list any visible wall/expiry timestamps on active CLI or cloud seats (e.g., Muse, `misc_codex_backend`) and the current autonomous time-box deadline.

2. **Last-Hour Audit (`/mairon-audit --hours 1`)**
   - Run `python3 ~/.claude/skills/mairon-audit/scripts/mairon_audit.py --hours 1`.
   - Read `~/.local/state/mairon-audit/latest-1h.md` (and verify no script errors before citing totals).
   - Report non-doc GitHub activity (`Remote`, `Main`, `Merged PRs`, `Opened PRs`, `Direct`, `supervised`/`local`/unknown split) alongside local CLI surface progress and the [per-agent cloud health report](../mairon-babysit/cloud-report.md).

3. **Babysit & Active Fleet Check (`/mairon-babysit`)**
   - Read the latest `~/.local/state/mairon-babysit/YYYYMMDDTHH/report.md` (or check live `P0`–`P1` cmux surfaces if overdue) plus active PR CI / mergeability / hold states.
   - At every authorized hourly check, including green hours, follow the [Cloud Sat five checks](../../../docs/operations/cloud-sat-orch-brief.md#hourly-cloud-sat-pass). Reuse a current pass. Otherwise ask the existing Cloud Sat owner once via /cmux-steer, verify pickup and the resulting receipt. If no operator surface is running, cover only if authorized, otherwise report the missing owner. Never start another scheduler. Respect an active owner. Do not treat a missing result as idle.
   - Always add new surfaces inside an existing matching workspace (`cmux new-split` / `new-surface`) instead of creating duplicate workspaces; name every tab via `cmux rename-tab` and report human-readable **`workspace / surface` names** (never bare surface IDs alone).
   - Respect explicit holds (never merge held PRs, never push to branches owned by another live writer; when Claude Duet has credits under the currently authorized cap checked via `/browser` Aside, it may take P0 self-contained coding, review, or browser tasks).
   - Note which work belongs on **Mac**, **Linux (`jeff-ubuntu`)**, **cmux Cloud**, or **cloud assistants** (`direct vs local CLI vs cloud` rules in `cli-quota-audit`).

4. **Next-Hour Forecast (`/mairon-timeline`)**
   - Read [priorities.json](../../../mairon/priorities.json) as the source of truth for ordered priorities, user-facing milestones, and explicit holds.
   - Use [mairon-timeline](../mairon-timeline/SKILL.md): start with **plain-English user milestones** split into **can reach Stage 5 this hour** vs **moves to an earlier stage** vs **held for operator**, then print a compact text Gantt covering the next 60 minutes (active workers, CI completions, host/lane placement, `:00` audit, `:47` babysit, and quota burn/reset risks).
   - Escalate to Jeffrey **only** for truly human decisions via email (`gog gmail send -a jleechan@gmail.com`) and/or configured text route (note: `imessage` REPL works only in non-incognito Aside macOS agent tasks, not CLI REPL): include (1) proof why an LLM cannot resolve it, (2) exact file/line/rule evidence, and (3) **full ramp-up context assuming Jeffrey forgot everything**.

For P0 and P1 reviews and findings follow [assignment tracking](../mairon-steer/SKILL.md#track-reviews-and-findings-through-cloud-sat) at dispatch and each verified update. Reconcile changed recommendations in `cloud-sat-routine.json` with the original evidence. Only the existing coordinator decides acceptance or reassignment.

## Standing Coordinator Rules (Distilled 2026-12-22)
- **Dual hourly alert triage + root cause:** run `alerting / logging / alerts-triage-hourly (sonnet)` and **Instinct** in parallel (read-only Gmail/Slack). Every new or worsening P0/P1 alert gets a bounded read-only root-cause pass (exact redacted Cloud Logging line, pinned `GIT_COMMIT`, source `file:line`, and matching PR check) before digesting to P0 coord.
- **Full-viewport visual review:** UI critics must inspect the **entire viewport** (every visible card, tooltip, banner, and avatar ring text — never tunnel-vision on the focal modal), separate PR regressions from pre-existing `main` defects, and require deterministic CI layout regression tests when fixing alignment/overlap bugs.
- **Worktree-cwd-first & in-place CLI switching:** NEVER spawn a coding CLI (`claude`/`codex`/`agy`) with cwd in a primary repo checkout (`~/projects/<repo>`) — always create/select an isolated worktree under `~/.worktrees/<repo>/<name>` (via `diskm worktree-new`) and `cd` there BEFORE launch (use `/nb` only inside that worktree, never in a shared primary checkout; Claude Code requires `cd <worktree> && claude --resume <id>` to change an already-running session's root). Flag any active writer whose status line shows a primary checkout (`Local: main` in `~/projects/<repo>`). Reuse existing matching workspaces (`cmux new-split`/`new-surface`), exit `codex`/`agy` in-place rather than closing tabs, and always `cmux rename-tab` so reports use human-readable `workspace / surface` names.
- **Canonical `br` beads:** record one bead per distinct actionable operator ask in `~/roadmap` via `br` (and note local-only vs pushed to `origin/main` honestly).
- **Disk hygiene (`diskm` / `disk-magician`):** check free % on Mac and Linux (`jeff-ubuntu`) opportunistically; at `<= 5%` free, trigger `diskm-emergency` on `/tmp` and Scratch until **`25%` of total disk capacity** is reclaimed (checking active `cmux` owners first).
- **Zero-context user-milestone rule (mandatory):** NEVER dump process noise (check counts, drafts, reviewers, bare PR/bead/SHA lists). Group every status by **product area** with only two lines per item: **(1) User-facing milestone** (what players get), and **(2) Next step to ship it** — PR # / bead ID only in tiny parentheses at the end.
- **Standing `6/6` Dot refill rule (2026-12-23):** Never refill Dots reactively 1-by-1 on a 30-min drip. Keep a ready backlog, but respect [one active assignment per Dot](../fleet-slot-saturation/SKILL.md). Count internal workers separately from queued work. For Gemini Agents (`G1/G2/G3`), track cumulative observed progress separately from concurrent `X/6` slot counts (never equate them).
- **Claude Duet 30-min poll, auto-unblock & refill rule (2026-12-23):** On every 30-min sweep (never leave Duet tasks unchecked overnight!), read live `https://claude.ai/duet` + refresh `https://claude.ai/settings/usage` (lands on `https://claude.ai/new#settings/usage`) via background Aside `u0` (zero focus stealing). When fresh same-account dedicated Duet credit is verified strictly below the `$495` cap (never general weekly `%`; keep `nudgeEnabled=false`), auto-approve routine **`Needs input`** prompts (repo package/emulator installs, tests, branch push, draft PR — never billing, Prod deploy, force-push, 2FA, or secrets) and refill finished slots with P0 self-contained coding, review, or browser tasks (explicitly instructing Duet to execute inside `https://claude.ai/duet` and never start separate Claude Code sessions). Verify recovery in the next worker snapshot. Do not hand-edit alerts.
- **Muse 30-min poll, auto-unblock & refill rule (2026-12-23):** Manage Muse (`https://muse.ai/`) similarly to Duet on every 30-min sweep via background Aside `u0` (zero focus stealing). Verify live reachability (Tailscale + `muse.ai`) and quota; while healthy and under quota, auto-unblock routine prompts and refill finished slots with self-contained tasks. Never auto-answer human-gate approvals (billing, Prod deploy, force-push, 2FA, secrets, or credential changes).
- **Repeated-failure ×2 RCA rule (2026-12-23):** Any failure that repeats twice (e.g., failing launchd/babysit tick, stale state file, missing receipt, stuck PR check) **immediately triggers a dedicated root-cause analysis subagent** — never carry it forward across hourly rollups as a passive note.
- **Exact-head merge & `mergeable` check (2026-12-23):** Never delegate conditional self-gating ("merge once review passes") to a writer lane; read the exact-head independent verdict receipt directly (including `p1-orch`/cloud swarm JSON) and recheck live `mergeable` before issuing `gh pr merge --match-head-commit`.

5. **Scoped `/harness --fix` (`jleechanorg/mairon` ONLY)**
   - Automatically verify and fix drift **strictly inside `jleechanorg/mairon`**:
     - `mairon/SOUL.md` `<= 200` lines
     - `AGENTS.md` `<= 200` lines and `< 24,000` bytes
     - `CLAUDE.md` and `GEMINI.md` directly symlinked to `AGENTS.md` (never copied)
     - `.claude/skills/*` consistency (no conflicting rules across `cli-quota-audit`, `mairon-babysit`, `mairon-hourly-loop`, etc.)
     - Deterministic scripts/tests: keep changes minimal, verify before committing, and push directly to `origin/main` (`jleechanorg/mairon` is direct-to-`main` only; never force-push).
   - Do **not** auto-edit other repos or global `~/.claude` files from the hourly loop without separate scope.

## Deterministic Rust Fleet Tools (Direction)

As repeated checks stabilize, replace ad-hoc shell/Python glue inside `jleechanorg/mairon` with small, deterministic Rust CLIs covering:
- **Cloud fleet status & receipt checker** (Dots `X/6`, Gemini Agents `G1/G2/G3`, Instinct, Muse, owners mapping)
- **Local CLI fleet & quota probe** (`codex`/`agy`/`claude` workspace `1000500033` parser with exact expiry timestamps and stale-banner detection)
- **Compute routing / host selector** (`Mac` vs `Linux` vs `cmux Cloud` workload placement using live CPU idle, free Scratch budget, and hardware/OS requirements)
- **Always show prod LOC delta on merge asks:** Whenever surfacing any PR for merge approval, ALWAYS compute and print `prod +A/-D (total +T/-U)` from `gh pr view --json files` first — never ask for `MERGE APPROVED` on a test/doc-only or `<=150` prod LOC PR without showing the exact delta.
- **`cmux send` + `Enter` submit discipline (`agy` CLI delivery):** `cmux agent message` hook-wakes Claude Code only — for `agy` CLI surfaces (`coord`, `p1-orch`, `cloud-sat-orch`), **EVERY** `cmux send` MUST immediately chain `&& cmux send-key --surface <target> Enter` (never leave text unsubmitted in a composer!), and verify submission by reading back the tail when uncertain. Ensure orchestrator crons drain `cmux agent inbox` first. `cloud-sat-orch` owns **safe auto-repair** of degraded cloud seats before escalating human-only gates.
- **Cloud seat status taxonomy (report hourly):** Use UNVERIFIED where proof is missing. For verified capabilities report **`HEALTHY`** (direct setup works), **`DEGRADED`** (ideal setup broken, e.g. missing local `gh`/`gcloud`, **but Tailscale `POST /exec` or another workaround works**), or **`BLOCKED`** (cannot use the capability anywhere — local or Tailscale). Never lump `DEGRADED` and `BLOCKED` together.
- **Sidebar P-1 rule:** No `P-1 (TOP)` divider workspace — any workspace pinned **above `------ P0`** is implicitly **P-1 (release/top priority)**.

- **Live cloud refill:** follow the [P0 coord brief](../../../docs/operations/p0-coord-brief.md#cloud-refill-board). Coord owns the ranked active backlog and job specs. Cloud Sat is the sole sender. At each existing hourly check and on observed completion or newly available seats, reconcile fresh Activity, dispatch receipts, holds, active versus parked P1 coverage and Gemini `--fill` / extension routes. Run `python3 -B scripts/mairon_refill.py` for a preview without job targets, then add each immutable target and use `python3 -B scripts/mairon_refill_live.py claim < "$manifest"` for each live intent. Persist actual transport with `mairon_dispatch_receipt.py write --track`, independently verify pickup and result, then finish only with attempt-bound disposition proof. Keep ambiguous sends open across restart and never automatically resend. Use the four coord-confirmed idle streams when active owned work is exhausted: unowned WorldAI backend rewrites, bug or bad-code investigations, Slack/Gmail alert fixes and merged PR audits. Existing holds and the operator window remain binding.
