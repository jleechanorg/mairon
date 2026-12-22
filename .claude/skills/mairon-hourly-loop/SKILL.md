---
name: mairon-hourly-loop
description: Run Mairon's full hourly coordinator loop: quota + expiry report from the dedicated quota workspace, /mairon-audit --hours 1 last-hour audit, /timeline next-hour forecast, babysit/PR check, and scoped /harness --fix inside jleechanorg/mairon (SOUL.md/AGENTS.md <=200 lines, symlinks, skills, and deterministic Rust fleet scripts).
---

# Mairon Hourly Loop

Single entry point for Mairon's hourly coordinator pass. Composes the existing read-only launchd jobs (`org.mairon.audit` at `:00` and `org.mairon.babysit` at `:47`) with quota tracking, a `/timeline` forecast, and a repo-scoped `/harness --fix` pass on `jleechanorg/mairon`.

## Required Steps (Every Hour)

1. **Quota & Expiry Report (`cli-quota-audit`)**
   - Probe only idle surfaces in the dedicated `quota` cmux workspace (`workspace:1000500033`):
     - `surface:1000500265` (**`agy`**): run `/usage`, scroll to top, and **always report BOTH groups with reset/expiry times**:
       - `GEMINI MODELS` (weekly % + refresh, 5h % + refresh)
       - `CLAUDE AND GPT MODELS` (weekly % + refresh, 5h % + refresh — **do NOT spend unless the operator asks**)
     - `surface:1000500266` (**`claude`**): read `https://claude.ai/settings/usage` via background Aside tab (`/browser` — never `focusTab`, verify focus unchanged, close tab after read) for exact weekly %, reset time, holiday 2x/free-reset expiry, and Duet credit (local `/usage` is blocked by `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`).
     - `surface:1000500267` (**`codex`**): run `/status` (weekly % + exact reset timestamp).
   - Also list any visible wall/expiry timestamps on active CLI or cloud seats (e.g., Muse, `misc_codex_backend`) and the current autonomous time-box deadline.

2. **Last-Hour Audit (`/mairon-audit --hours 1`)**
   - Run `python3 ~/.claude/skills/mairon-audit/scripts/mairon_audit.py --hours 1`.
   - Read `~/.local/state/mairon-audit/latest-1h.md` (and verify no script errors before citing totals).
   - Report non-doc GitHub activity (`Remote`, `Main`, `Merged PRs`, `Opened PRs`, `Direct`, `supervised`/`local`/unknown split) alongside local CLI surface progress and cloud assistant progress (3 Dots `X/6`, 3 Gemini Agents `G1/G2/G3`, Instinct, Muse).

3. **Babysit & Active Fleet Check (`/mairon-babysit`)**
   - Read the latest `~/.local/state/mairon-babysit/YYYYMMDDTHH/report.md` (or check live `P0`–`P1` cmux surfaces if overdue) plus active PR CI / mergeability / hold states.
   - Always add new surfaces inside an existing matching workspace (`cmux new-split` / `new-surface`) instead of creating duplicate workspaces; name every tab via `cmux rename-tab` and report human-readable **`workspace / surface` names** (never bare surface IDs alone).
   - Respect explicit holds (never merge held PRs, never push to branches owned by another live writer, never touch Claude Duet).
   - Note which work belongs on **Mac**, **Linux (`jeff-ubuntu`)**, **cmux Cloud**, or **cloud assistants** (`direct vs local CLI vs cloud` rules in `cli-quota-audit`).

4. **Next-Hour Forecast (`/mairon-timeline`)**
   - Read [priorities.json](../../../mairon/priorities.json) as the source of truth for ordered priorities, user-facing milestones, and explicit holds.
   - Use [mairon-timeline](../mairon-timeline/SKILL.md): start with **plain-English user milestones** split into **can reach Stage 5 this hour** vs **moves to an earlier stage** vs **held for operator**, then print a compact text Gantt covering the next 60 minutes (active workers, CI completions, host/lane placement, `:00` audit, `:47` babysit, and quota burn/reset risks).
   - Escalate to Jeffrey **only** for truly human decisions via email (`gog gmail send -a jleechan@gmail.com`) and/or configured text route: include (1) proof why an LLM cannot resolve it, (2) exact file/line/rule evidence, and (3) **full ramp-up context assuming Jeffrey forgot everything**.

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
