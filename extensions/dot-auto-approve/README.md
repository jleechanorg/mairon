# Dot Auto-Approve (MV3 Extension)

Auto-clicks the approve button on ChatGPT Dot / ChatGPT tool, connector and action approval prompts on `https://chatgpt.com/*` and `https://chat.openai.com/*`, with a strict safety denylist, cooldown and per-card deduplication, and a clickable on/off status badge (`Dot auto-approve: ON · N`).

## How a card is recognised

Approval prompts are matched semantically, because ChatGPT does not expose stable approval `data-testid` markers:

1. Visible buttons (`button`, `[role="button"]`) are classified by label:
   - **always**: `Always allow`, `Allow always`, `Always approve`
   - **once**: `Allow once`, `Approve once`, `Only this time`
   - **allow**: `Allow`, `Approve`, `Confirm`, `Authorize`, `Grant`, `Accept`
   - **weak**: `Continue`, `Proceed`, `Run`, `Yes`, `OK` (only used when the card has a deny button and explicit approval wording)
   - **deny**: `Deny`, `Decline`, `Cancel`, `Reject`, `Not now`, `Don't allow`
2. From an allow-type button, the card is the nearest `[role="dialog"]`, `[role="alertdialog"]`, `<dialog>`, approval-card container, or compact ancestor that also holds a deny/cancel button or approval wording (`wants to`, `permission`, `approve`, `connector`, `allow … to`, …). If that container is only the button row, it is widened to the ancestor that holds the prompt text.
3. A card counts as an approval prompt only when an allow-type button is paired with a deny/cancel button or with explicit approval wording.
4. The click target is `Always allow` when present and **Prefer "Always allow"** is on; otherwise `Allow` / `Confirm` / `Approve`, then `Allow once`. With **Prefer "Always allow"** off, a persistent `Always allow` is never clicked.

Buttons and cards inside open shadow roots are included.

## Safety denylist

A card is **held** (never clicked, marked `data-dot-auto-approve="held"`) when its text or button labels mention:

- Purchases, checkout, payments, billing, subscriptions, upgrades, orders, credits / wallet top-ups
- Delete, remove, erase, destroy, reset, wipe, trash, permanently
- Sign out / log out
- Revoke, disconnect, unlink
- Sending, publishing, posting, emailing, DMs, replies, forwards to others
- Passwords, two-factor, API keys
- Destructive commands (`rm -r`, `git reset --hard`, `git clean -f`, force-push, `sudo`, `mkfs`, `dd if=`, shutdown/reboot, `kubectl delete`)

## Reliability

- Global cooldown between automatic clicks (popup setting, default 1500 ms).
- Per-card dedup: a clicked card is not clicked again for 6 s, including when it is re-rendered as a new element with the same text; after 3 attempts on a card that stays, it is left alone (`gave-up`).
- The card is re-read right before clicking.
- MutationObserver plus a 1.5 s interval fallback. The badge only updates the DOM when its text changes, so it does not flash.
- One live instance per page: reloading the extension replaces the previous instance.

## Settings (toolbar popup)

| Setting | Default | Meaning |
|---|---|---|
| Enabled | on | Master switch (also toggled by clicking the badge) |
| Mode | all | `all`: every safe approval card. `strict`: only cards with explicit approval wording |
| Prefer "Always allow" | on | Click `Always allow` when offered |
| Cooldown (ms) | 1500 | Minimum gap between automatic clicks |
| Approvals so far | – | Counter stored in `chrome.storage.local.daaApprovals` |

## Files

- `manifest.json`: MV3 manifest.
- `shared.js`: settings, label classification, denylist and decision rules.
- `content.js`: card detection, clicking, dedup and badge.
- `popup.html`, `popup.js`: settings popup.
- `icons/`: `icon16.png`, `icon48.png`, `icon128.png`.
- `package.sh`: builds a local zip.
- `test/dot-auto-approve.test.mjs`: `node --test` unit and headless-Chrome fixture tests.

## Install (Chrome / Chromium / Aside), unpacked

1. Open `chrome://extensions`.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and select the `extensions/dot-auto-approve` folder (the one containing `manifest.json`).
4. Open a ChatGPT Dot thread and check the **Dot auto-approve: ON** badge at the bottom right. Click it to toggle.
5. After changing files, click **Reload** on the extension card and refresh the ChatGPT tab.

This is a personal, local unpacked extension; it is not published to the Chrome Web Store.

## Test

```bash
node --test test/*.test.mjs
```

## Package

```bash
./package.sh          # runs the tests, then writes dist/dot-auto-approve-1.0.0.zip
```
