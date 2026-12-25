---
name: mairon-timeline
description: Mairon adaptation of /timeline for hourly fleet forecasts. Always runs a mandatory Pre-Mortem (and handles actionable risks in advance), always targets double time (0.5× the requested horizon, e.g., 6h max for a 12h timeline) via maximum /parallel fan-out before drawing the Gantt. Groups every tracked PR and active workstream into plain-English user milestones, pins live SHAs/CI/owners across Mac, Linux, cmux Cloud, and cloud assistants, adds quota expiry markers, and uses 100% target + 50% flex estimates.
---

# /mairon-timeline

Mairon's fleet-aware adaptation of `/timeline`. Built for the hourly coordinator loop (`mairon-hourly-loop`) and operator check-ins: plain-English user outcomes first, honest stage placement second, Gantt and critical-path estimates third.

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

## 4. Estimates: Double-Time Target (Mandatory) + 50% Flex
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
