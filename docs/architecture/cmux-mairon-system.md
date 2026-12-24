# Mairon System Architecture (Evolving)

> **Status:** Living snapshot (December 2026). The native **Mairon iOS and macOS app** is a work in progress designed to standardize this workflow, and the architecture continues to evolve as we learn from daily operation.

## 1. Overview

Day-to-day coordination currently runs inside **macOS `cmux`** (a macOS terminal multiplexer for managing parallel AI coding agents) around a single ranked priority file ([`mairon/priorities.json`](../../mairon/priorities.json)) and an operating guide ([`mairon/SOUL.md`](../../mairon/SOUL.md)). Repository coding conventions live separately in [`AGENTS.md`](../../AGENTS.md).

Two kinds of workers participate:
- **Local agents:** terminal-based coding CLIs running inside `cmux` on macOS, or standard terminal agents on Linux hosts (where `cmux` is not installed).
- **Cloud agents:** browser- and API-based remote assistants grouped into two capacity tiers:
  - **High-capacity (used first):** ChatGPT-based assistants, Gemini Agents, and chat-bridged escalation assistants.
  - **Scarce (used selectively):** rate-limited or credit-capped web assistants.

```mermaid
flowchart TB
    Op["Human Operator"] --> Priorities["Priority Config (mairon/priorities.json)"]

    subgraph App["Future Target (WIP)"]
        Native["Mairon iOS / macOS App (standardized chat & review UX)"]
    end
    Native -.->|standardizes| Hub

    subgraph Hub["macOS cmux — Priority Hierarchy"]
        Tm1["Tier -1: Release Gate & Final Checks"]
        T0["Tier 0: Orchestrators & Critical Work"]
        T1["Tier 1: Secondary Active Work"]
        T2["Tier 2: Supporting / Backlog"]
    end

    Priorities --> Tm1
    Priorities --> T0
    Priorities --> T1
    Priorities --> T2

    T0 -->|"direct execution"| LocalMac["Local: macOS cmux CLI Agents"]
    T0 -->|"offload portable work"| LocalLinux["Local: Linux Terminal Agents"]
    T1 -->|"dispatch unclaimed work"| CloudHi["Cloud: High-Capacity Tier (used first)"]
    T1 -.->|"selective escalation"| CloudSc["Cloud: Scarce Tier"]

    LocalMac --> GH["GitHub (PRs, CI, Direct-to-Main)"]
    LocalLinux --> GH
    CloudHi --> GH
    CloudSc --> GH
```

### Priority workspace layout

Workspaces are ordered top-to-bottom by urgency so operators and agents can scan priorities at a glance:

| Tier | Purpose | Example contents |
|---|---|---|
| **Tier -1 (Release)** | Final pre-production release verification | Release audits, staging web/mobile checks |
| **Tier 0 (Critical)** | Orchestration hub and top-priority products | Orchestrator tabs, active high-priority PRs, core product lanes |
| **Tier 1 (Secondary)** | Active lower-priority and cloud-driven tracks | Audits, tooling prototypes, operations, alerting, disk cleanup |
| **Tier 2 (Supporting)** | Background, research, and maintenance work | Docs/wiki maintenance, scheduled cleanups, backlog items |

---

## 2. Orchestrator Split & Zero-LLM Watchdog

Running release gates, feature tracking, and cloud-agent health inside a single long LLM conversation leads to stale summaries and silent background expirations after context compaction. We split coordination into **two focused LLM orchestrators**, **one cloud-health orchestrator**, and **one deterministic zero-LLM watchdog**:

- **Release & Priority 0 coordinator:** live surface `------ P0` / `coord`. Owns release gates, high-priority fixes, merge holds, local Mac work, and human escalations.
- **Priority 1 coordinator:** live surface `------ P0` / `mairon p1`. Owns secondary roadmap tracks and dispatches unclaimed work to high-capacity cloud agents first.
- **Cloud health & saturation coordinator:** live surface `------ P0` / `cloud sat`. Keeps remote agent schedules, heartbeats, and mesh networking (such as Tailscale) healthy.
- **Deterministic watchdog:** [`scripts/mairon_watchdog.py`](../../scripts/mairon_watchdog.py), scheduled via [`launchd/org.mairon.watchdog.plist`](../../launchd/org.mairon.watchdog.plist) every 600 seconds. It makes **zero LLM calls**, never prints secrets or URLs, never edits agent configs, and never performs broad process kills. Tests live in [`tests/test_mairon_watchdog.py`](../../tests/test_mairon_watchdog.py).

```mermaid
flowchart LR
    subgraph Orchs["Tier 0 Orchestrator Roles"]
        P0["P0 / Release Coordinator"]
        P1["P1 Coordinator"]
        CS["Cloud Health Coordinator"]
    end

    subgraph State["Local State Directory"]
        J0["p0.json"]
        J1["p1.json"]
        JC["cloud.json"]
        WJ["watchdog.json (under 1 KB)"]
    end

    subgraph Probes["System & Agent Probes"]
        GC["Optional External Agent Config"]
        GR["Optional Agent Receipts Log"]
        TS["Mesh Network Status (JSON)"]
        LD["Background Service Status"]
    end

    P0 -->|writes| J0
    P1 -->|writes| J1
    CS -->|writes| JC

    J0 --> WD["Deterministic Watchdog (0 LLM, every 10m)"]
    J1 --> WD
    JC --> WD
    GC --> WD
    GR --> WD
    TS --> WD
    LD --> WD

    WD -->|"atomic write + SHA-256 fingerprint"| WJ
    WD -.->|"notify on fingerprint change"| Out["Static Alert / Optional Hook Message"]
```

### Watchdog checks

From [`scripts/mairon_watchdog.py`](../../scripts/mairon_watchdog.py):
- **External agent window:** flags if an optional configured supervision window expires within 60 minutes or has already expired.
- **Receipt freshness:** flags if the latest agent receipt is older than 40 minutes, missing, or corrupt.
- **Orchestrator freshness:** flags if `p0.json`, `p1.json`, or `cloud.json` is missing, invalid, or older than 60 minutes.
- **Network & background daemons:** checks mesh network health (online state and warning count only — no hostnames or URLs logged) and verifies expected local background services are loaded.
- **Cloud-seat verification (`cloud_healthy_unverified:<seat>`):** flags any Gemini seat (`G1`/`G2`/`G3`) marked `s: "HEALTHY"` in `cloud.json` whose latest receipt is `action: "unverified"` or `active: null`, or whose latest valid read is 100% blocked (`needsApprovalRemaining > 0` and `needsApproval == active`).
- **Drain & seat-throughput helpers:** [`scripts/mairon_drain_report.py`](../../scripts/mairon_drain_report.py) computes branch-to-main commit drain ratios and flags idle open PRs (`> 4h`, `UNOWNED`/`STALE_OWNER`, `CONFLICTING`, `no review`); [`scripts/mairon_seat_metrics.py`](../../scripts/mairon_seat_metrics.py) classifies seat states and computes verified artifacts per slot-hour.
- **Pre-tick seats collector & dispatch receipts:** [`scripts/mairon_seats_collector.py`](../../scripts/mairon_seats_collector.py) atomically writes `seats.json` (`<= 4 KB`) enforcing fresh readable probes (`<= 45m`), zero non-payment stuck approvals, and class artifact timeouts (`90m` dot / `240m` gemini & instinct); [`scripts/mairon_dispatch_receipt.py`](../../scripts/mairon_dispatch_receipt.py) writes bounded dispatch receipts and lists overdue dispatches.
- **Diff-suppressed output:** writes `watchdog.json` atomically under 1,024 bytes with a SHA-256 fingerprint of sorted alert codes. By default it emits output only when the alert set changes; sending hook messages to coordinator tabs is opt-in.

---

## 3. Evolution After DevFest LA (Dec 2026)

This workflow evolved significantly after a December 2026 DevFest LA talk on AI-assisted development (earlier talk; deck not public):

| Area | Earlier workflow (Dec 2026 talk) | Current setup |
|---|---|---|
| **Top-level dispatch** | A single chat assistant assigned work and followed up from one message. | Three focused orchestrator roles backed by [`mairon/priorities.json`](../../mairon/priorities.json). |
| **Terminal multiplexer role** | Primarily used by a human to inspect what coding agents were doing. | Structured into priority tiers with tab reuse, in-place CLI switching, and human-readable naming ([`mairon/SOUL.md`](../../mairon/SOUL.md)). |
| **Health monitoring** | Humans and chat assistants checked progress manually. | Deterministic 0-LLM watchdog running every 10 minutes with SHA-256 diff suppression, plus scheduled hourly audit skills. |
| **Cloud vs. local split** | General parallel agents with manual oversight. | Explicit capacity tiers (high-capacity cloud seats first, scarce seats selectively) and local offloading between macOS and Linux. |
| **App standardization** | Manual terminal and chat glue. | Ongoing work on the native Mairon iOS and macOS app and a lightweight async event-bus design for cross-agent state. |

```mermaid
flowchart LR
    T1["Dec 2026: Single-Assistant Dispatch (DevFest LA talk)"] --> T2["Priority Tiers + Operating Guide in cmux"]
    T2 --> T3["3-Role Orchestrator Split + 0-LLM Watchdog"]
    T3 --> T4["WIP: Native Mairon iOS / macOS App & Async State Bus"]
```

## 4. Related docs

- [Interactive color-coded HTML diagram](cmux-mairon-system.html) (open locally in a browser)
- [Root README](../../README.md)
- [Mairon App Guide](../../mairon/README.md)
- [Desktop Web UI Guide](../../mairon/desktop/README.md)
- [Operating Guide (`mairon/SOUL.md`)](../../mairon/SOUL.md)
- [Repo Coding Rules (`AGENTS.md`)](../../AGENTS.md)
