# Gemini Agent Auto-Approve 1.5.0 (MV3 Extension)

See also: [Auto-approve Chrome extensions](../README.md) for the extension comparison and shared install, update and packaging notes.

Auto-clicks **Allow** on Gemini Agent `Run Command` approval cards on `https://gemini.google.com/*`, with a payment-only hold and a clickable on/off status badge (`Gemini auto-approve: ON · N`).

## Activity panel "Needs approval" tasks (v1.3.0)

Background tasks in the Gemini Agent **Activity** panel (right side of `https://gemini.google.com/agent`) can show a **Needs approval** pill while a different chat is open. When the open chat has no safe approval card left to click, auto-approve is ON, the user has not typed, clicked, or scrolled in the last 8 seconds, and the composer has no unsent draft, the extension opens one such task by clicking its pill (never its reply/cancel controls). The normal in-chat scan then approves the safe **Allow** button there, and later scans move on to the next **Needs approval** task.

A task whose card is held by a payment hold, whose approval does not clear, or that shows no approvable card within 12 seconds gets a 60-second per-task cooldown (5 minutes after 3 failed opens), so the extension moves on instead of thrashing. The badge exposes `data-sidebar-waiting` (count of **Needs approval** pills) and `data-last` (last action, e.g. `sidebar: opened ...`).

## Payment hold

Only payment/billing cards are held: a `Run Command` card whose text matches a payment/billing action from the shared `payment-hold.js` (generated from `extensions/shared/payment-hold.js`) is left unclicked for human review (marked `data-gemini-agent-auto-approve="held"` with the reason in `data-gemini-agent-auto-approve-reason`; the badge's `data-last` records `held: <reason>`). There is no command denylist: destructive commands (force-push, `git reset --hard`, `rm -rf`, `sudo`, `kubectl delete`, `gh api -X DELETE`, shutdown/reboot, and the rest) are auto-approved like any other command.

## Settings and storage

The toolbar popup (`action.default_popup: popup.html`, added in 1.4.0) has an **Enabled** checkbox, the approvals-so-far counter, a **Reset approval count** button and the optional **Nudging mode** controls. The floating badge toggles the same `gaaEnabled` flag. State is stored in `chrome.storage.local`: `gaaEnabled` (default `true`) and `gaaApprovedCount` (badge counter).

## Nudging mode (optional, off by default)

The toolbar popup has a **Nudging mode** fieldset: an **Enabled** checkbox, **Every N minutes** (default 30, range 1 to 1440) and **Review last N hours of asks** (default 4, range 1 to 24). When enabled, once per interval the extension types this message into the page's chat composer and sends it: "Look at your last X hours of asks and keep working until goals are truly complete. Act autonomously on internal reversible work per CLOUD_ASSISTANT_SOUL.md; hold prod deploys, payments, force-pushes, and external sends. Do not stop." It clicks the composer's Send button when one is present and falls back to an Enter keypress. If the composer already holds an unsent draft, the nudge is skipped and the draft is left untouched. The one exception is the extension's own nudge that the site did not take: it is submitted once more, unchanged, 1 to 10 minutes later (or on Send now), and after that it stays put and Send now reports `stuck composer`. There is no visible toast; the message sent into the chat is the feedback. Settings live in `chrome.storage.sync` (`nudgeEnabled`, `nudgeEveryMin`, `nudgeWindowHours`); the last reminder time is in `chrome.storage.local` (`nudgeLastAt`). Enabling starts the timer fresh, so the first reminder appears one full interval later. The **Send now** button sends a nudge immediately without waiting for the interval; it reports "Sent (Send button).", "Sent (Enter).", or the skip reason (for example a composer draft). It needs `activeTab` permission and the page's content script loaded in the active tab.

## Files

- `manifest.json`: MV3 manifest (icons, toolbar action popup, storage permission, content script).
- `content.js`: auto-approve logic, payment hold, and status badge.
- `payment-hold.js`: generated copy of `extensions/shared/payment-hold.js` (shared payment-only hold rule).
- `nudge.js`: generated copy of `extensions/shared/nudge-mode.js` (shared optional nudge mode).
- `payment-hold.js`: generated copy of `extensions/shared/payment-hold.js` (payment hold).
- `approval-runtime.js`: generated copy of `extensions/shared/approval-runtime.js` (shared DOM helpers, badge controller, mutation scheduler, generation guard).
- `popup.html`, `popup.js`: toolbar popup (Enabled checkbox, approval count, reset counter).
- `icons/`: `icon16.png`, `icon48.png`, `icon128.png` — the Gemini sparkle brand mark, so the extension is recognizable in the toolbar.
- `package.sh`: builds a clean, deterministic zip (does not run tests).
- `test/extension.test.js`: `node --test` checks for the manifest, icons, and behavior.

## Install locally (unpacked, Google Chrome / Chromium)

1. Get this folder, either by cloning the repo or by unzipping a packaged `gemini-agent-auto-approve-<version>.zip`.
2. Open `chrome://extensions` in Chrome (or `chrome://extensions` in another Chromium browser).
3. Turn on **Developer mode** (toggle in the top-right corner).
4. Click **Load unpacked**.
5. Select the `extensions/gemini-agent-auto-approve` folder (the one that contains `manifest.json`), or the unzipped package folder.
6. The extension appears with its check-mark icon. Pin it from the puzzle-piece menu if you want it in the toolbar; clicking the toolbar icon opens the popup.
7. Open or refresh `https://gemini.google.com/agent`. The `Gemini auto-approve: ON · 0` badge appears at the bottom right (the count starts at 0 on a fresh profile and is restored from `gaaApprovedCount`); click it to toggle auto-approve off or on.

To update after pulling changes, click the **Reload** (circular arrow) icon on the extension card, then refresh the Gemini tab.

## Package

```bash
cd extensions/gemini-agent-auto-approve
./package.sh            # writes <repo>/dist/gemini-agent-auto-approve-<version>.zip (or /tmp/gemini-agent-auto-approve-dist/ if <repo>/dist is not writable)
./package.sh /some/dir  # writes the zip to a custom directory
```
`<repo>` is two levels above the extension folder, so the default output is `<repo>/dist/gemini-agent-auto-approve-1.5.0.zip`, not `extensions/gemini-agent-auto-approve/dist/`. `package.sh` does not run the tests; it requires `python3` and builds the archive with the standard-library `zipfile` module.

The zip contains only runtime files (`manifest.json`, `payment-hold.js`, `nudge.js`, `content.js`, `popup.html`, `popup.js`, `icons/`, `README.md`) under a single top-level `gemini-agent-auto-approve-<version>/` folder; tests and repo metadata are excluded. Builds are deterministic (sorted entries, fixed timestamps). To install from the zip, unzip it and load the inner folder as unpacked (steps above).

## Test

```bash
cd extensions/gemini-agent-auto-approve
node --test
```

The tests check the manifest and PNG icon dimensions, that `content.js` parses, and run `content.js` in headless Chrome against mock approval cards to verify auto-approve clicks, payment holds, and the badge toggle. The browser tests are skipped if no Chrome/Chromium binary is found (override with `CHROME_BIN=/path/to/chrome`).
