# Gemini Agent Aside Activity Checker

Background Aside REPL monitor and refill runner for Gemini Agent accounts (`G1`, `G2`, `G3`, etc.).

## What it does

- **`check.sh`** iterates configured agents in `~/.local/state/gemini-agent/config.json`, verifies macOS frontmost focus is preserved, invokes Aside REPL with `activity.js`, logs JSONL receipts to `~/.local/state/gemini-agent/receipts.jsonl`, and optionally refills idle lanes (`--fill`, target `< 5` active cards) or dispatches hourly CLI health probes.
  - Flags:
    - `--fill`: send a refill prompt when `active < 5` and cooldown allows.
    - `--only=<alias>`: run only the named agent alias (for example `--only=G1`).
    - `--g1-only`: legacy shorthand for `G1`.
    - `--no-approve`: skip the `Needs approval` scan entirely.
    - `--approve-click`: opt-in click mode for `Needs approval` cards; **default is detect-only (`dry_run`)**.
    - `--print-cli-probe`: print generated hourly CLI probe payloads without opening tabs.
- **`activity.js`** opens each agent URL in a non-active Aside browser tab, verifies the signed-in Google Account email, opens the **Agent, open activity** panel, counts live cards before the **Earlier** header (`Stop ...` buttons cross-checked with `cancel` text lines), scans **Needs approval** status pills before **Earlier**, and prints an `ACTIVITY_RECEIPT {...}` line.
- **`org.jleechan.gemini-activity.plist`** is the `launchd` template (20-minute `StartInterval`, `check.sh --fill`) using `@HOME@` placeholders.
- **`SKILL.md`** is the `gemini-agent` skill instructions copy.

## Why `active != progress`

A raw Stop-button count (`active`) does not equal real forward progress:

1. **Blocked on approval (`needsApproval`)**: cards waiting for command approval still show a `Stop ...` button while stalled. Receipts therefore report three fields separately:
   - `active`: total live `Stop ...` cards before **Earlier**
   - `needsApproval`: count of `Needs approval` pills before **Earlier** (a subset of `active`)
   - `activeProgressing`: `Math.max(0, active - needsApproval)`
   For example, in live `G1` receipts `check.sh` observed `active=11, needsApproval=4, activeProgressing=7` (all 4 pill cards also had `Stop` buttons).
2. **Flatlined / capped active counts**: in live `G2`, `active` sat capped at `100` (`5` `Needs approval` pills) across consecutive checks without draining. `scripts/mairon_watchdog.py` watches `receipts.jsonl` for `gemini_needs_approval_stuck` (3+ consecutive stuck reads) and `gemini_flatline:<agent>` (6+ consecutive identical non-null `active` reads spanning >= 60 minutes).

## Important UI finding: `Needs approval` pill vs. real approval controls

The **Needs approval** pill in the Activity panel is only a **status chip**, not the approval action button. Clicking the panel pill clears nothing by itself (`button_not_cleared` in `approveCards`); the real **Allow** / **Don't allow** controls live **inside each task thread**. That is why `check.sh` defaults to detect-only (`dry_run`) unless `--approve-click` is explicitly passed, while the `gemini-agent-auto-approve` Chrome extension handles in-thread **Allow** clicks.

## Install

```bash
cd extensions/gemini-agent-auto-approve/aside-activity
./install.sh
```

`install.sh`:
1. Idempotently symlinks `activity.js` and `check.sh` into `~/.claude/skills/gemini-agent/scripts/` (backing up any existing non-symlink files to `~/.local/state/gemini-agent/<name>.backup-<UTC timestamp>` first).
2. Renders `org.jleechan.gemini-activity.plist` (`@HOME@` -> `$HOME`) into `~/Library/LaunchAgents/org.jleechan.gemini-activity.plist`.
3. Prints the `launchctl bootout` / `launchctl bootstrap` commands without automatically loading or unloading `launchd`.

## Test

```bash
node --test extensions/gemini-agent-auto-approve/aside-activity/test/*.test.mjs
```

## Never commit private state or config

Never commit `~/.local/state/gemini-agent/config.json`, `receipts.jsonl`, `*.sent`, `*.cli-hb`, backup files, account emails, or door URLs to git.

## Persistent tab health config (optional)

In `~/.local/state/gemini-agent/config.json`, base or per-agent entries may optionally set `extensionId`, `extensionPath`, and `extensionName` (defaulting to SHA-256 of `$HOME/extensions/gemini-agent-auto-approve` and `"Gemini Agent Auto-Approve"` when omitted). Real Aside `targetId` ownership is persisted to `tab-health-owned.json` only after `restored` with live `sameAccount: true` verification.
