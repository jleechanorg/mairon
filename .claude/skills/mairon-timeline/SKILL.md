---
name: mairon-timeline
description: Mairon project and area focused timeline for a requested window (for example $mairon-timeline payments 2h). Filters to the requested project and area, plus shared dependencies. Without a scope, forecasts the whole fleet. Pins live owners, PRs and CI, runs a failure pre-mortem, and schedules parallel work with a Gantt.
---

# /mairon-timeline

Mairon's fleet-aware adaptation of `/timeline`. Built for the hourly coordinator loop (`mairon-hourly-loop`) and operator check-ins: plain-English user outcomes first, honest stage placement second, Gantt and critical-path estimates third.

## 0. Focus the forecast when requested

- Accept a natural-language project, area, or both, along with the requested window. Examples include `payments for 2h`, `WorldAI billing until 3 PM`, or `Mairon only for the next hour`.
- Resolve the project and area from live repository, PR, owner, task, and workstream evidence. If the name could refer to multiple projects or areas and the difference changes the forecast, ask one concise clarification before assigning work.
- When a project is named, include work owned by that project. When an area is named, include only matching work. When both are named, use their intersection. Always include a cross-project item only when it is a dependency or decision that directly affects an included item. Label such a row as a shared dependency and explain the link.
- Without an explicit project or area, retain the full-fleet forecast. A requested time window limits forecast and coordination to that window. It does not renew, extend, or otherwise change any worker's autonomy deadline or approval window.
- Scope filtering applies to milestones, the pre-mortem, lanes, Gantt rows, quota markers, and follow-up checks. Do not steer, reprioritize, or change owners of unrelated work. Never turn a shared dependency into permission to coordinate its unrelated project.

## 1. Zero-Context Plain-English Milestones First (Mandatory)
Assume the operator forgot every PR number and bead ID. **A bare PR #, branch name, bead ID, SHA, or file name is NEVER an explanation** — put identifiers only in parentheses at the end for lookup.
Before any chart, explain each active PR/workstream in plain language:
- **What bug or feature this is and what changes for the user**
- **Current progress & exact remaining step**
- **Bucket it explicitly:**
  - **Can reach Stage 5 (or merge) this hour** — green CI, clear diff, only review/approval/final promotion left.
  - **Moves to an earlier stage this hour** — fixes failing tests, resolves merge conflicts, gathers evidence, or completes draft work, even if Stage 5 waits for the next hour.
  - **Held / operator-only** — green or ready, waiting strictly on human sign-off (e.g. portrait stack test, `>150` prod LOC `MERGE APPROVED`, prod deploy — unless the repo explicitly grants standing approval).

## 2. Re-Pin Live State & Mandatory Pre-Mortem (Before Drawing)
- Query live git SHAs, `gh pr view` (`state`, `isDraft`, `mergeable`, `statusCheckRollup`), and active `cmux` / cloud owner states right before generating the forecast. Never copy stale counts from prior prose.
- Stamp the snapshot with absolute time and timezone (e.g. `2026-12-22 10:42 PT`).
- **Whole-fleet autonomy only:** Skip this step for a focused forecast. A forecast duration alone does not authorize a timer change. Only when the operator explicitly requests fleet-wide autonomy renewal and the skill is invoked directly by a **live human** (e.g. `mairon timeline next 8hr` — never from a cron, bot, or transcript), automatically refresh the active autonomy window to `now + <requested horizon>` (default `8h`, or the explicit live human duration) across `~/.local/state/gemini-agent/config.json` (`approved_until` / `until` + epoch fields) and `~/.local/state/mairon-orch/p0.json` (`approved_until`), and cite the refreshed deadline on the Gantt axis.
- **Always run a Pre-Mortem BEFORE drawing the Gantt (mandatory on every invocation — hourly loop, chat-first, and HTML alike).** Never omit it. Ground it in real observed failures from the last 8h (`mairon-audit`, `cloud.json`, `launchctl`, recent incidents) and output a compact table:
  `Failure Mode | Live Evidence | Preventive Fix | Owner | Status (done/dispatched/human)`
  Cover: disk/RAM/CPU floor, silent `2>/dev/null`/missed-`Enter` or stuck `Allow` dialogs, `launchd` scripts pointing at prunable `~/.worktrees/`, CI stalls/draft-gating hiding failures, stale checkouts/overlapping writes, deploy-order breaks, unverified visual/manual gates, and auth/quota expiry. **Act on actionable risks in advance** (fix, route, or alert the owner before emitting the timeline) — never output passive warnings alone. If a repeatable failure hit `>=2` times, trigger an immediate fix/RCA.

## 3. Schedule for Maximum Parallelism & Lane Placement
- Start longest poles first; run independent review/evidence alongside non-blocking fixes.
- Label **every row** with its owner and execution host class:
  - **Coordinator** (`<2m` checks, merges, steering)
  - **Mac** (Xcode/iOS sim, local dirty worktrees, Aside `/browser` checks)
  - **Linux (`jeff-ubuntu`)** (heavy test suites, Cargo, Godot headless)
  - **cmux Cloud** (portable background lanes when local hosts are tight)
  - **Cloud assistants** (3 Dots `X/6`, 3 Gemini Agents @ `https://gemini.google.com/agent`, Instinct — default for PR reviews and standalone repos)
- Include **quota & schedule markers** on the axis (e.g., `:47` babysit, `:00` audit, autonomous time-box deadline, `agy`/`codex`/`claude`/Muse reset windows). Leave `agy`'s `CLAUDE AND GPT MODELS` quota untouched unless requested.

## 4. Estimates: Double-Time Target (Mandatory) + 50% Flex + Repo-Local Calibration
- **Check repo-local `mairon-calibration` skill first:** Before setting estimates, look for `.claude/skills/mairon-calibration/SKILL.md` (or `.agents/skills/mairon-calibration/SKILL.md`, checking repo root and subproject root e.g. `worldai_2d/`). When present, apply its adaptive timeline ratchet — tighten `lo` and critical-path targets every time verified non-doc delivery beats the prior forecast, respect its measured physical floors by parallelizing around them, and include its calibration delta in the output.
- **Always target double time (`0.5×` of the requested horizon)** — e.g., a `12h` timeline MUST plan and schedule for completion in **`6h` max**, an `8h` timeline in **`4h` max**. Treat the full horizon as the outer buffer, never the target.
- Compress the critical path to meet the double-time target using **`/parallel` fan-out**: run independent reviews, body/contract checks, CI reruns, and cloud/self-hosted lanes concurrently instead of serially; flag any item that cannot fit inside `0.5×` horizon explicitly with the bottleneck and concrete split/offload plan.
- Each row gets `lo` (fastest realistic unpadded target in minutes) and `hi` (`1.5 × lo`, rounded halves up).
- Color rule (when rendering HTML): green `<10m` max, yellow `10–30m`, red `30m+`, grey unknown.
- Report the **double-time critical-path target** (`max(start + lo)`, capped at `0.5×` requested horizon) and **flex-capped ETA** (`1.5 ×` critical-path target), never summing overlapping parallel lanes. Put both the `0.5×` target marker and full-horizon marker on the Gantt axis.

## 5. Output Modes
- **Chat-first (default in hourly loop):** plain-English milestone buckets + compact fenced text Gantt with axis ticks, owner/host labels, and quota/checkpoint markers.
- **Full HTML + Gist (when requested or standalone `/mairon-timeline` run):** write a spec JSON and run `${CLAUDE_HOME:-$HOME/.claude}/skills/timeline/scripts/build.py spec.json` (plus `review.sh` to visually verify the PNG). Preserve the same path/gist/bead per scope; never commit tokens.

## Deterministic Rust Tool Target
Pair this skill with a future Rust CLI in `jleechanorg/mairon` that emits the pinned JSON spec directly from `gh pr view`, `mairon-audit`, and `quota` workspace probes (Mac vs Linux vs cmux Cloud placement).
