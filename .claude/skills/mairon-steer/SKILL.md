---
name: mairon-steer
description: Steer local (cmux) and cloud agents (Dots, Gemini Agents G1-G3, Muse, Duet, Grok, Instinct) using Mairon, background Aside /browser, and the custom nudger extensions — appending new instructions to existing nudgeAssignments instead of replacing active work.
---

# /mairon-steer

Steer **local (`cmux`)** and **cloud** agents safely through Mairon without interrupting, duplicating, or replacing another agent's active work.

## Core Rules

1. **Append, never overwrite another agent's work.**
   - Before steering a seat or editing a nudger message, inspect its **live current task** (cmux screen/history, Dot `Activity` tab, Gemini Activity cards, or existing `nudgeAssignments[key]`).
   - When adding a task to an existing `nudgeAssignments` entry or `nudgeCustomMessage`, **read the current text first and append** a dated block (`\n\n[YYYY-MM-DD HH:MM PT — <TAG>] <new instruction>`) rather than replacing existing instructions.
   - Keep `one writer per branch/PR` — never assign a second agent to edit the same branch or PR.
   - Keep the combined nudger string **<= 2000 chars** (trim completed/merged items before dropping active ones).
2. **Role split (`mairon/surface-owners.json`):**
   - `coord` drives **P0** tasks (local + cloud agents).
   - `mairon p1` drives **P1** tasks (local + cloud agents).
   - `cloud sat` owns **cloud health and heartbeats** and is sole live sender for coord-ranked refill. Reconcile completed attempts before assignment.
   - Check `python3 scripts/mairon_owner.py <area>` before routing.
3. **Never steal focus.** Use headless `cmux` CLI for local surfaces and **background Aside** (`/browser`) for cloud assistants — record frontmost app (`lsappinfo front`) before and after the first interaction. Never activate a window or attach to personal Chrome.
4. **Holds stay intact.** Never auto-approve payment/billing writes, unauthorized prod deploys, force pushes, destructive deletes, secret/credential changes, or physical 2FA/passkeys.
5. **Proof over ACKs.** Count a steer as working only when a real artifact appears (branch SHA, PR comment, test output, or `nudgeSentCount` increment + cleared composer). ACKs alone never prove execution.
6. **Remind cloud agents to push every 5 minutes.** Cloud VM local disk is not stable/persistent — every cloud dispatch and `nudgeAssignments` steer MUST instruct the agent to commit and push in-progress work to its own remote branch every 5 minutes (WIP commits are fine; never force-push).
7. **Disk cleanup stays quiet and parallel.** Routine `diskm` maintenance uses existing scheduled jobs and owner checkpoints. It must not send inbox prompts, type into terminals, press Enter, wake, restart, or renew a worker. Preserve emergency disk recovery and its existing authority. Workers may check and clean their own eligible outputs at a natural checkpoint without pausing authorized work.

---

## 1. Steering Local Agents (`cmux`)

1. **Resolve live target by name** (surface IDs change across restarts):
   `CMUX_QUIET=1 cmux list-workspaces` and `CMUX_QUIET=1 cmux list-pane-surfaces --workspace <ws>`.
2. **Inspect before sending** (2 samples 20–30s apart before calling a seat idle):
   `CMUX_QUIET=1 cmux capture-pane --workspace <ws> --surface <sf> --scrollback --lines 1500`.
   Preserve drafts and unanswered dialogs.
3. **Use one message channel.** Wait for a busy Codex surface to finish. Never queue a follow-up or type into a working terminal. Send a direct terminal line with Enter only after two unchanged samples prove the terminal is idle and no task, draft, dialog, queued follow-up, or goal is active. For briefs >200 chars, write a file under `~/.local/state/mairon-orch/dispatches/` and send a pointer through that same channel:
   - Agent-to-agent queue: `CMUX_QUIET=1 cmux agent message <sf> --from "<role>" "<one-line message>"`
   - Direct terminal steer (recipe, not an installed helper): verify the exact live workspace/surface and sole writer, then type one literal line with `CMUX_QUIET=1 cmux send --workspace <ws> --surface <sf> -- "<one-line>"`. Check the send result and re-capture that same verified target; only if its composer holds the complete exact intended text, with no intervening draft, dialog, queued turn or ownership/identity change, issue `CMUX_QUIET=1 cmux send-key --workspace <ws> --surface <sf> enter` once. If typing or routing is uncertain, inspect rather than re-send or submit.
4. **Verify submission** 5–15s later by targeted capture of the same workspace/surface, following the canonical [submission contract](https://github.com/jleechanorg/jleechan-skills/blob/212d5293d7431aa8b199359ef472c0c32bfc743f/.claude/skills/cmux-steer/references/submission-contract.md). Separate socket OK/typed text from a new turn or response bound to this payload and from first task action. Only when the complete identical pending composer is visibly untouched, no input was consumed, no new turn/response appeared and the verified target, writer and draft are unchanged, may you press one recovery Enter (not type the text again). Re-capture and verify afterward; if uncertain or still pending, stop and report. Never blindly resend, clear a prompt, submit another draft or press Enter on a shell/approval dialog.
5. **Placement hygiene:** Keep `payments`, `2d + autobattle`, and `pet` local when needed; offload portable WorldAI tests/reviews/Chrome to cloud seats when local CPU idle is `<25%`.

---

## 2. Steering Cloud Agents via `/browser` Aside

Use `aside repl --account <uN> [--profile <uuid>]` (run `aside account list` first). Use **`openTab(url)`** — never `openOrAttachTab` after a CDP `Page.enable` hang.

| Seat | Account / Route | Notes |
|---|---|---|
| **G1 / G2 / G3** | `u2` / `u4` via `~/.local/state/gemini-agent/config.json` (`https://gemini.google.com/agent`) | Check `receipts.jsonl` and inline `Allow` cards (never `Always allow`). |
| **Dots (`jlc-wa`, `jlc-mini`, `TestDot`)** | `python3 -B ~/.claude/skills/mairon-babysit/dot_aside.py --account <worldarchitect|jleechan|test> read 10000` via background Aside | Continuous authorized coding and review. Check `Activity` sidebar before declaring idle. `dot-secondary` aliases `TestDot`. |
| **Muse / Claude Duet / Grok** | Background Aside tab matching exact bot/app URL | Verify fresh same-account dedicated **Claude Duet credit** (`$495` cap, `<60s` old, never general weekly `%`) before claim/typing and again immediately before sending. Keep `nudgeEnabled=false` even after reset unless operator re-enables. For Grok bots follow `/grokbot` (verify URL + title + empty composer). |
| **Instinct** | `node ~/.claude/skills/instinct/scripts/instinct.mjs` (iMessage primary / WhatsApp fallback) | Always `--dry-run` first; never retarget handles. |

**Dots on Mac:** Use the same helper with `send-once PATH` for an authorized message file (submits an existing plain-text Dot draft instead of blocking: `same` submits once; `different` submits the draft as-is first, verifies cleared composer + rendered receipt, then sends the new message once; `empty` sends normally; `read` stays non-mutating; rich-attachment drafts stay blocked). This supersedes the Mac Chrome default in the generic Dot skill for Mairon workers. Use a unique marker. On any uncertain result (including `draft_sent`), reconcile by reading the original thread. Never resend blindly or switch profiles. `DOT_ASIDE_*` means unverified, not idle. Check reply and pickup separately, then record the dispatch receipt below.

**Other direct sends (Aside background):**
1. Record `FRONT_BEFORE=$(lsappinfo front | head -n 1)`.
2. Check existing tab with `listBrowserTabs()`; attach if present, else `openTab(url)`.
3. Verify URL, visible identity/title, and **empty composer** (never overwrite an unsent draft).
4. Insert text (`page.keyboard.insertText(msg)`), press `Enter`, wait 2.5s.
5. Verify **composer cleared**, **exact marker rendered** in page text, and **active status** (`Working on it` / `is working`).
6. Confirm `FRONT_AFTER == FRONT_BEFORE`.
7. Write a durable JSON receipt in `~/.local/state/mairon-orch/dispatches/` with `{seat, task, backlog_id, source_file, dispatched_at, deadline, class, owner}` (default 20–30m first-artifact SLA).

---

### Track reviews and findings through Cloud Sat

For P0 and P1 cloud reviews and named research findings, produce the receipt in step 7 using `python3 -B scripts/mairon_dispatch_receipt.py write --track` with the actual `--owner`, `--source-file`, `--now` (dispatch timestamp), `--window-end`, `--deadline`, `--seat`, `--task`, `--expected-artifact` and scoped `--backlog-id`. Supply the [tracking metadata](../../../docs/operations/cloud-sat-orch-brief.md#scheduled-assignment-comparison) on stdin. Keep each reviewer's work ID distinct. The returned receipt filename identifies the attempt. In the P0 assignment index include that basename as `dispatch_ref` alongside its exact `backlog_id`, seat and `sent_at` copied from the receipt's `dispatched_at`. No second dispatch.

At each verified acknowledgment, execution step, result or hold change, feed the verified update to `python3 -B scripts/mairon_dispatch_receipt.py observe-work RECEIPT_PATH`. Check original evidence before recording issuer and disposition. Assign consecutive revisions starting at 1 per attempt in source order. A cleared composer is delivery only. Preserve the active hold until its actual release. If authority, identity or evidence is missing, keep the receipt unbound and report the gap. Never reconstruct past attempts from seat activity.

## 3. Custom Nudger Extensions (`nudgeAssignments`)

All six Mairon browser extensions share `extensions/shared/nudge-mode.js`:
- `dot-auto-approve/` · `gemini-agent-auto-approve/` · `muse-auto-approve/` · `duet-auto-approve/` · `whatsapp-nudger/` · `telegram-nudger/`

**Storage keys:**
- `chrome.storage.sync`: `nudgeEnabled`, `nudgeEveryMin` (default 30), `nudgeWindowHours` (default 4), `nudgeCustomMessage`, **`nudgeAssignments`** (map keyed by assistant URL, path prefix, ID, or page title — supports `{hours}`, `{span}`, `{workers}` placeholders).
- `chrome.storage.local`: `nudgeSentCount`, `nudgeLastAt`, `nudgeLastAtByKey`, `nudgePendingSend`.

**Safe append workflow (NEVER replace active instructions):**
1. Open the extension popup (or read `chrome.storage.sync.get(['nudgeAssignments', 'nudgeCustomMessage'])` via Aside background tab).
2. Read the existing value for the exact tab key (e.g. `https://chatgpt.com/dots/...` or `https://gemini.google.com/u/1/agent`).
3. **Preserve every still-active line**; remove only items verified merged/closed on GitHub.
4. **Append** the new instruction block with timestamp & tag:
   ```text
   <existing active instructions>

   [2026-12-25 07:10Z — TAG] <repo/branch/SHA, concrete action, acceptance, 20-30m push rule, holds>
   ```
5. Save back via the popup (`#nudgeAssignmentSave`, or bulk `#nudgeAssignmentsJson` → `#nudgeAssignmentsImport`) — keep total length `<= 2000` chars.
6. **Verify live after editing code or popup settings:**
   - If extension source files changed: run `node extensions/shared/sync.js`, open background Aside `chrome://extensions`, click **`#dev-reload-button`**, check for `Errors`, refresh target tab (only if composer is empty).
   - Verify **submit, cleared composer, and `#nudgeSentCount` / floating `· nudges: N` badge** increment on the next **Send now** or interval tick.
   - An existing unsent draft is never overwritten (nudger skips safely instead).

---

For Cloud Sat follow the [hourly checks](../../../docs/operations/cloud-sat-orch-brief.md#hourly-cloud-sat-pass) and keep the [per-agent report](../mairon-babysit/cloud-report.md) separate from the dispatch receipt. A refill send proves no execution.

## 4. Closing Receipt

End every steering pass with a compact table:
`Seat | Target (PR/branch/area) | Action (appended/sent/skipped) | Verified (SHA/badge/composer) | Deadline (UTC) | Blocker`
