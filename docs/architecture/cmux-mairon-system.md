# Mairon + `cmux` System Architecture

> **Living document (snapshot: December 22, 2026).** This architecture is actively evolving as we learn from live operation. The **Mairon iOS/macOS app (`bd-ur1u`) is WIP** and designed to standardize the daily operator workflow described below—it does not replace `cmux` today.

## How we operate right now

Day-to-day coordination runs in **macOS `cmux`** around a single ranked priority config ([`mairon/priorities.json`](../../mairon/priorities.json)) and an operating contract ([`mairon/SOUL.md`](../../mairon/SOUL.md)). Repo coding rules live separately in [`AGENTS.md`](../../AGENTS.md) (`CLAUDE.md` and `GEMINI.md` are symlinked to it).

Work is split between:
- **Local agents:** `cmux` CLI agents on macOS (used for hardware, Xcode/simulator, browser automation, and dirty-worktree work when CLI quota allows) and terminal agents on Ubuntu (`jeff-ubuntu`, which has no `cmux`).
- **Cloud agents (unlimited tier — use first):** Dots (`jlc-wa`, `TestDot`, `jlc-mini`), Gemini Agents (`G1`/`G2`/`G3`), and Instinct.
- **Cloud agents (scarce tier — use discerningly):** Muse, Grokbot (`Grok Main`), and Claude Duet.

The future Mairon iOS/macOS app ([`bd-ur1u` design spec](../superpowers/specs/2026-12-22-mairon-conversation-ux-design.md), *Proposed — design only*) aims to put a durable, route-scoped chat and decision UI in front of **Instinct** and named **`cmux` surfaces** (gated on an explicit policy update and identity-bound send/receipt contract) without replacing the paired relay or ledger.

## 1. Architecture overview

```mermaid
flowchart TB
    Op["Operator (Jeffrey)"] --> Priorities["mairon/priorities.json (12 ranked priorities + holds)"]
    Op --> Cmux["macOS cmux Window"]
    Op -.->|WIP bd-ur1u| App["Mairon iOS / macOS App (paired relay + ledger)"]

    subgraph Pinned["Pinned cmux Workspace Tiers (Dec 22, 2026 snapshot)"]
        PM1["P-1 (TOP) + release"]
        P0["------ P0 (Orchestrator hub + P0 projects)"]
        P1["------ P1 (malfoid, alerting, disk, misc)"]
        P2["---- P2 (wiki, quota, auto approver, avatars, rest, newsletter)"]
    end

    Cmux --> PM1
    Cmux --> P0
    Cmux --> P1
    Cmux --> P2
    Priorities --> P0

    subgraph Local["Local Agents"]
        MacCLI["Mac cmux CLI agents (sim, Xcode, dirty worktrees)"]
        LinuxCLI["Ubuntu terminal agents (no cmux, heavy/headless builds)"]
    end

    subgraph Cloud["Cloud Agents (tiered by quota)"]
        Unlimited["Unlimited tier (use first): Dots, Gemini G1/G2/G3, Instinct"]
        Scarce["Scarce tier (discerningly): Muse, Grokbot, Claude Duet"]
    end

    P0 --> MacCLI
    P0 --> LinuxCLI
    P0 --> Unlimited
    P0 --> Scarce
    P1 --> Unlimited
    MacCLI --> GH["GitHub (PRs or direct-to-main per repo)"]
    LinuxCLI --> GH
    Unlimited --> GH
    Scarce --> GH
```

### Pinned `cmux` workspace layout (snapshot, Dec 22, 2026)

Workspace names evolve as projects move; this matches the live `cmux list-workspaces` layout on Dec 22, 2026:

| Tier | Role | Example workspaces |
| --- | --- | --- |
| **`P-1 (TOP)`** | Urgent release / top-priority operator focus | `release` |
| **`------ P0`** | Orchestrator hub and P0 active lanes | `------ P0` (hub), `claude-pr-12894`, `stage5-blitz`, `portrait-critic`, `signed out + retry`, `level up`, `payments`, `world`, `2d + autobattle`, `pet + work drop` |
| **`------ P1`** | Secondary active workstreams and ops | `malfoid / isostoryrpg`, `alerting / logging`, `disk`, `misc + schema reduc` |
| **`---- P2`** | Supporting, quota, and long-tail lanes | `wiki: edd`, `auto approver`, `rest`, `avatars`, `newsletter`, `prompt-audit`, `quota`, `hermes`, `ez action`, `char creation` |

## 2. Orchestrator split + zero-LLM watchdog (`------ P0`)

Inside workspace `------ P0`, coordination is split so expensive/primary reasoning does not get burned on polling or health checks:

- **Primary coordinator (`coord`)** handles P-1/P0 priorities, holds, and human escalations, writing `p0.json`.
- **Two split Helium LLM orchestrators:**
  - `p1-orch (helium)` drives P1 items and cloud-agent dispatches, writing `p1.json`.
  - `cloud-sat-orch (helium)` tracks cloud seat health, saturation, and Tailscale status, writing `cloud.json`.
- **One deterministic zero-LLM watchdog (`bd-dirt`):** [`scripts/mairon_watchdog.py`](../../scripts/mairon_watchdog.py), scheduled via [`launchd/org.mairon.watchdog.plist`](../../launchd/org.mairon.watchdog.plist) every 600s (`StartInterval`), makes **zero LLM calls**, never prints secrets/tokens/door URLs, never edits `config.json`, and never performs broad process kills. Tests live in [`tests/test_mairon_watchdog.py`](../../tests/test_mairon_watchdog.py).

`------ P0` also keeps a `misc` terminal tab and a browser pane pinned to the roadmap portfolio doc.

```mermaid
flowchart LR
    subgraph Hub["Workspace: ------ P0"]
        Coord["coord (P-1 / P0 primary)"]
        P1Orch["p1-orch (helium) — P1 lanes"]
        CloudOrch["cloud-sat-orch (helium) — cloud & Tailscale"]
    end

    subgraph State["~/.local/state/mairon-orch/"]
        P0J["p0.json"]
        P1J["p1.json"]
        CloudJ["cloud.json"]
        WatchJ["watchdog.json (under 1 KB, SHA-256 fp)"]
    end

    subgraph Inputs["Local Health Inputs (read-only)"]
        GemCfg["gemini-agent/config.json (approved_until only)"]
        GemRcpt["gemini-agent/receipts.jsonl (last time)"]
        TS["tailscale status --json (BackendState, Online, Health)"]
        LD["launchctl list (dot-door, gemini-activity)"]
    end

    WD["scripts/mairon_watchdog.py (bd-dirt, 0 LLM, launchd 600s)"]
    Alert["Static alert on fp change (--notify-on-change; optional --notify-cmux)"]

    Coord --> P0J
    P1Orch --> P1J
    CloudOrch --> CloudJ

    P0J --> WD
    P1J --> WD
    CloudJ --> WD
    GemCfg --> WD
    GemRcpt --> WD
    TS --> WD
    LD --> WD

    WD -->|atomic write| WatchJ
    WD -.->|fingerprint changed| Alert
    Alert -.->|opt-in notify-cmux| CloudOrch
    Alert -.->|opt-in notify-cmux| Coord
```

### Watchdog thresholds and notification mode

From [`scripts/mairon_watchdog.py`](../../scripts/mairon_watchdog.py) (commit `f95ebe1`):
- **Gemini approval window:** warns when `approved_until` is under 60 minutes remaining; alerts if missing, invalid, or expired.
- **Gemini receipt freshness:** stale when the last `receipts.jsonl` timestamp is older than 40 minutes.
- **Orchestrator freshness:** stale when `p0.json`, `p1.json`, or `cloud.json` `updated_at` (or file mtime if absent) is older than 60 minutes.
- **Tailscale & `launchd`:** verifies `BackendState == "Running"`, `Self.Online == true`, zero `Health` warnings, and checks `com.jleechanorg.dot-door` and `org.jleechan.gemini-activity` in `launchctl list`.
- **Output & notify behavior:** writes `~/.local/state/mairon-orch/watchdog.json` atomically under 1,024 bytes with a SHA-256 `fingerprint` of the sorted alert codes. The launchd plist passes `--notify-on-change` (stdout only when the fingerprint changes); sending `cmux agent message` requires the opt-in `--notify-cmux` flag.

## 3. Evolution: DevFest LA vs. December 22, 2026

Sources verified directly for this comparison:
- **DevFest LA Google Slides ("Develop at Idea velocity: DevFest LA"):** [Google Slides deck](https://docs.google.com/presentation/d/151yFjsYhnloF7QbJBN0UZ31gsZFzPzSSSwMPir2Jeb4/edit) — revision `N71d6mg65LobFw`, last modified Dec 13, 2026 (`2026-12-13T20:01:30Z`), 26 slides (20 talk slides + 6 appendix slides), cross-checked against local roadmap notes (`~/roadmap/devfest-la-deck-review-2026-12-11.md`, `~/roadmap/devfest-la-speaker-notes-2026-12-12.md`, and `~/roadmap/2026-12-12-devfest-la-audience-reviews.md`).
- **Mairon repository history (`origin/main`):** 252 commits from `3aac4ef` (Dec 18, 2026 standalone import) through `f95ebe1` (Dec 22, 2026 `bd-dirt` watchdog).

```mermaid
flowchart LR
    D1["Dec 11–13: DevFest LA (Instinct + Hermes dispatch, manual cmux, 6-step loop)"]
    D2["Dec 13: Registry design proposal (sq-mairon-registry-design)"]
    D3["Dec 18: Standalone import (3aac4ef, AGENTS.md/SOUL.md, direct-to-main)"]
    D4["Dec 22 AM: priorities.json (e483fde), bd-ur1u UX spec (3611120)"]
    D5["Dec 22 PM: cloud_agent_tiers (5230f22), 2-LLM + 0-LLM watchdog split (bd-dirt, f95ebe1)"]
    D6["Next (WIP, evolving): bd-ur1u app UX + bd-7q7u async agent network"]

    D1 --> D2 --> D3 --> D4 --> D5 --> D6
```

| Dimension | Then — DevFest LA (Dec 12–13, 2026) | Now — Live Setup (Dec 22, 2026) |
| --- | --- | --- |
| **Top-level dispatch** | **Instinct** assigned work and followed up (earlier Slack setup used Hermes); slides 8–11, 23 describe "one message starts the work." | **Split `cmux` hub (`------ P0`):** `coord` (P-1/P0), `p1-orch (helium)` (P1), and `cloud-sat-orch (helium)` (cloud health/saturation/Tailscale), backed by [`mairon/priorities.json`](../../mairon/priorities.json). Instinct remains an unlimited-tier cloud agent and escalation bridge. |
| **`cmux` role** | Human inspection terminal — "I use cmux to see what the coding agents are doing in their terminals" (slide 11) and "check which agents need a decision" (slide 14). | Pinned priority workspace hierarchy (`P-1 (TOP)`, `------ P0`, `------ P1`, `---- P2`) with explicit tab reuse, in-place CLI switching, and human-readable `workspace / surface` naming ([`mairon/SOUL.md`](../../mairon/SOUL.md)). |
| **Health monitoring** | Not depicted on the supervision pyramid or 6-step loop (slides 11–12); humans and Instinct followed up directly. | Deterministic **0-LLM watchdog** (`scripts/mairon_watchdog.py`, `bd-dirt`) on a 600s `launchd` timer writing `< 1 KB` fingerprinted snapshots to `~/.local/state/mairon-orch/watchdog.json`, plus hourly loop skills ([`.claude/skills/mairon-hourly-loop/SKILL.md`](../../.claude/skills/mairon-hourly-loop/SKILL.md)). |
| **Assistant routing & quotas** | "Any assistant can take any task — no fixed roles" (slide 10), checking quota manually across Instinct, ChatGPT Dot, Muse, and Claude Duet. | Explicit `cloud_agent_tiers` in `priorities.json`: **unlimited first** (Dots `jlc-wa`/`TestDot`/`jlc-mini`, Gemini Agents `G1`/`G2`/`G3`, Instinct) vs **scarce** (Muse, Grokbot, Claude Duet); local `cmux` CLIs reserved for hardware/sim/dirty worktrees. |
| **Workers & hosts** | Claude Code, OpenAI Codex, and Cursor CLI in separate directories (slide 11); Dec 12 speaker notes backup slide 28 (earlier 29-slide PDF) notes Mac for Xcode and GPU hosts for specialized work. | Explicit local vs cloud split in [`AGENTS.md`](../../AGENTS.md): macOS `cmux` CLI agents for Apple/sim/browser work and Ubuntu terminal agents (`jeff-ubuntu`, no `cmux`) for heavy headless builds. |
| **Delivery & evidence discipline** | 6-step loop (Quick Plan -> Async AI Drive -> AI Evidence Review -> Human Evidence Review -> AI Code Review -> Human Merge; slide 12) and portable skills (slide 17). | Unchanged evidence-first bar, now codified per repo: PRs + Stage 5 on WorldAI repos vs **direct-to-`origin/main`** on `mairon`, `ai_pet`, and `worldai_2d` with cold independent subagent review (`AGENTS.md`). |
| **Standardized app UX** | Not yet in the deck. | [`bd-ur1u` spec](../superpowers/specs/2026-12-22-mairon-conversation-ux-design.md) (*Proposed — WIP*) designs unified route-scoped chat for Instinct and verified `cmux` surfaces on iOS/macOS, plus `bd-7q7u` (async cloud + local agent network design in `~/roadmap`). |

## What is still evolving

- **`bd-ur1u` (Mairon iOS/macOS conversation UX):** Design proposal only; still needs shared fixture contracts, WKWebView anchoring verification, and an explicit `MAI-004` policy decision before enabling direct `cmux` sends from the app.
- **`bd-7q7u` (Async cloud + local agent network):** Tracked in `priorities.json` as a P1 design-to-build handoff so cloud and local agents can exchange compact facts and claims with lower token burn.
- **Orchestrator & watchdog automation:** `launchd/org.mairon.watchdog.plist` currently emits change notifications to stdout (`--notify-on-change`); wiring opt-in `--notify-cmux`, refining seat health probes, and replacing repeated Python/shell checks with deterministic Rust CLIs remain ongoing work.
- **Expect drift:** Re-verify live `cmux` workspace names, `mairon/priorities.json`, and `scripts/mairon_watchdog.py` whenever making claims about current topology.

See also: [Root README](../../README.md) · [Mairon App Guide](../../mairon/README.md) · [`mairon/SOUL.md`](../../mairon/SOUL.md) · [`AGENTS.md`](../../AGENTS.md).
