---
name: cli-quota-audit
description: Audit local CLI agent quotas (codex, agy, claude) via safe read-only /status and /usage probes on idle cmux surfaces plus visible limit banners, warn on low quota, and recommend routing across local CLIs and cloud assistants.
---

# CLI Quota Audit (`codex` / `agy` / `claude`)

Check local CLI agent quota health before dispatching heavy coding or review work, warn on low remaining quota, and recommend whether to route to local CLI seats or cloud assistants (3 Dots, 3 Gemini Agents at `https://gemini.google.com/agent`, Instinct).

## Safety Rules
- **Never** send `/usage` or `/status` to a mid-turn active worker or a surface with a non-empty composer (user draft guard).
- **Never** print raw API keys, bearer tokens, auth cookies, or private door URLs.
- **Stale footer rule:** A quoted or scrolled-away quota banner is not proof of a current wall — corroborate with activity timestamps, growing timers, or a fresh `/status` / `/usage` output.
- When **Claude Duet** has confirmed remaining dedicated credit under the `$495` hard cap (never the general weekly `%`) (check via `/browser` Aside background mode), it may take P0 self-contained coding, review, or browser tasks.

## Procedure

### 1. Identify Idle vs Active Surfaces
Capture the tail of each non-self cmux terminal (e.g. `cmux read-screen --workspace <ws> --surface <sf> --lines 40`).
- Classify each surface by CLI (`codex`, `agy`, `claude`, `pi`) and state (`WORKING`, `IDLE`, `USER_DRAFT`, `QUOTA_WALL`).
- Scan visible buffers for explicit limit/quota signals (`usage limit`, `try again at`, `quota`, `credits`, `%/1.0M`, `auto-compact`, `Goal hit usage limits`).

### 2. Probe One Idle Surface per CLI Family
Send only to an **IDLE** surface with an empty composer (at most one per CLI family unless multi-account):
- **`codex`:** send `/status` + `enter`, wait 3s, read last 24 lines (extract 5h / weekly limit percentages and reset times).
- **`agy`:** send `/usage` + `enter`, wait 3s, read last 20 lines (note if `/usage` is UI-only / unavailable in that pane).
- **`claude`:** send one tiny test message (e.g. `test`) first if the session is fresh/0-token idle (otherwise `/usage` returns `Couldn't load usage data`), then run `/usage` and read weekly `% used` + reset timestamp; fall back to `https://claude.ai/settings/usage` via background Aside tab (`/browser`, never `focusTab`, close tab afterward) for holiday/promo/free-reset expiry and Duet credit.

### 3. Build the Quota & Routing Table
Report one compact row per CLI family / account:
- `CLI / Account` | `Remaining Quota (5h / Weekly)` | `Reset Time (PT)` | `Active Surfaces` | `Status (OK / LOW <25% / WALL / UNVERIFIED)` | `Routing Advice`

Thresholds:
- **OK (`>=25%` remaining):** safe for normal coding & review dispatch.
- **LOW (`<25%` remaining):** warn operator; stop starting new multi-hour local scopes; shift reviews/drafts to cloud assistants (3 Dots, 3 Gemini Agents at `https://gemini.google.com/agent`, Instinct).
- **WALL (`0%` / `hit your usage limit`):** record exact reset time; do not poke the walled account until reset passes; route work to healthy CLI family or cloud assistants.
- **UNVERIFIED:** state why (e.g. all surfaces active or UI-only command) — never invent a percentage.

### Dedicated `quota` Workspace
Use the dedicated idle **`quota` cmux workspace (`workspace:1000500033`)** with one clean surface per CLI family so active workers are never interrupted:
- `surface:1000500265` — **`agy`**: run `/usage` and scroll to top; **ALWAYS report BOTH groups**:
  1. **GEMINI MODELS** (weekly % + refresh, 5h % + refresh)
  2. **CLAUDE AND GPT MODELS** (weekly % + refresh, 5h % + refresh)
- `surface:1000500266` — **`claude`**: send one tiny test message (e.g. `test`) first if fresh/0-token idle (otherwise `/usage` returns `Couldn't load usage data`), then run `/usage` to capture weekly `% used` + reset time. Fall back to `https://claude.ai/settings/usage` (redirects to `/new#settings/usage`) via background Aside tab (`/browser`, `aside-mcp` `repl`, never `focusTab`, close tab when done) for 2x/promo windows, free reset expiry, and Duet credit.
- `surface:1000500267` — **`codex`**: run `/status` (report weekly % + reset time).

### Low-Quota `agy` Fallback
When `agy`'s **GEMINI MODELS** weekly quota drops below `25%`:
- Stop extra local Gemini `agy` workers (keep only the coordinator; leave `agy`'s `CLAUDE AND GPT MODELS` quota untouched unless the operator asks to spend it).
- Route remaining work from stopped `agy` surfaces to **Claude Code** local CLI surfaces or **cloud assistants** (3 Dots, 3 Gemini Agents @ `https://gemini.google.com/agent`, Instinct).

### Routing Guide: Direct vs Local CLI vs Cloud Assistants
| Route | Use For | Avoid When |
|---|---|---|
| **Work directly (coordinator)** | Fast <2 min actions: merging green PRs, reading logs/CI, tiny 1–2 line fixes, triaging, steering owners | Long builds, multi-round test suites, or blocking coordination |
| **Local CLI `cmux` surfaces** | Hardware/OS-bound tasks (macOS/Xcode/iOS sim), existing dirty local worktrees, fast local `git` + test loops | CLI family is `LOW` (`<25%`) or `WALL` |
| **Cloud assistants** (3 Dots, 3 Gemini Agents @ `https://gemini.google.com/agent`, Instinct) | **Default for PR reviews** (`/advice-assistant`), independent `/critic-loop` verifiers, standalone repos (e.g. PlayAlong), conflict-free rebases | Needs local Mac hardware/simulators or collides with an active local worktree owner |

### 4. Combine with 4-Hour Audit
When paired with a `mairon` audit, include all three lanes in one view:
1. **Local CLI work** (recent `cmux` activity, commits, active Claude/Codex/`agy` surfaces).
2. **Cloud assistant work** (Dots `X/6` + commits, Gemini Agents `G1/G2/G3` tasks, Instinct iMessage/PR lanes, Muse quota state).
3. **GitHub commits/PRs** across `jleechanorg` repos in the exact UTC window.
