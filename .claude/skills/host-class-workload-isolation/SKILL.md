---
name: host-class-workload-isolation
description: Route heavy headless, game-engine, and compile test workloads to secondary Linux workers so primary desktop and mobile build hosts stay free for Xcode, simulators, device checks, and browser automation.
---

# Host-class workload isolation

Summary in [SOUL.md](../../../mairon/SOUL.md). Full procedure below.

## Rule

- **When available (measured CPU idle, never load average), route local agents and cloud agents to the Linux box (`jeff-ubuntu`) via `/lm`, `/linux-mirror`, or `/linux-remote`.** Do not saturate the Mac while Linux has headroom; when both are below `25%` idle (or `<10%` idle), stop starting new heavy lanes until one recovers.
- Route heavy headless, game-engine (e.g. Godot), and compile/test-suite workloads to the configured **secondary Linux worker** over the configured Tailscale `POST /exec` gateway.
- Keep the **primary desktop host** uncontended for Xcode builds, iOS Simulator, physical device checks, and browser automation (e.g. Aside profiles).
- Never move these workloads to hosted GitHub Actions CI when the repository has turned that CI off. An exact-head pass on the designated host satisfies verification.
- A read-only heartbeat or reachability check against the primary host is allowed; it must not start heavy builds or tests there.

## Gateway use

- Use `POST /exec` at the configured base URL for the selected host, with the matching bearer secret from private configuration and `host` set in the JSON body. Never print keys, and never put host URLs or keys in tracked files.
- Serialize gateway calls. When the primary desktop host is overloaded, fall back to the Linux gateway for work that is allowed there.
- Verify the returned hostname in the command output to confirm which host actually ran the workload, and record it with the exact-head proof.

## Setup placement (separate concern)

Dots still set up full repo environments on their own cloud computer and use their own cloud browser first for web verification and captures. Host-class isolation applies to heavy headless/game-engine/compile runs, not to ordinary repo setup or web checks.
