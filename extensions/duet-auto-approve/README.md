# Duet Auto-Approve 1.2.0 (MV3 Extension)

See also: [Auto-approve Chrome extensions](../README.md) for the extension comparison and shared install, update and packaging notes.

Auto-clicks the approve button on Claude / Claude Duet tool, connector, MCP and computer-use approval prompts on `https://claude.ai/*`, with a payment-only hold, cooldown and per-card deduplication, and a clickable on/off status badge (`Duet auto-approve: ON · N`, with `· held M` appended while any cards are held).

It follows the same architecture as [Dot Auto-Approve](../dot-auto-approve/) (semantic card detection, shared decision rules, cooldown, dedup, stuck-card cap, open Shadow DOM support, non-flashing badge, settings popup), adapted for Claude's approval buttons, including the session-scoped **Allow for this chat**.

## Background task discovery

Open Duet in a tab, then open the extension popup. It lists distinct **Needs input** links from loaded Duet views across windows in the same browsing context. Each tab checks its rendered task rows every 15 seconds and again when the popup asks. The badge exposes the count in `data-discovered-tasks`. Task text stays in memory. No new browser permissions are required.

Duet may report more tasks than it renders. The popup shows the reported totals, links found and visible permission counts separately. Use **View all tasks** to inspect the rest. Reload existing Duet tabs after updating the extension. Discovery never opens a task, sends a nudge or answers a question. Following a task link opens its normal Duet view, where the existing approval settings apply.

## How a card is recognised

Approval prompts are matched semantically, so the extension does not depend on Claude's internal class names or test ids:

1. Visible buttons (`button`, `[role="button"]`, button/submit inputs) are classified by label:
   - **always**: `Always allow`, `Allow always`, `Always approve`
   - **chat**: `Allow for this chat`, `Allow for this conversation`, `Allow for this session`, `Allow for this task`
   - **once**: `Allow once`, `Approve once`, `Only this time`
   - **allow**: `Allow`, `Approve`, `Confirm`, `Authorize`, `Grant`, `Accept`
   - **weak**: `Continue`, `Proceed`, `Run`, `Yes`, `OK` (only used when the card has a deny button and explicit approval wording)
   - **deny**: `Deny`, `Decline`, `Cancel`, `Reject`, `Not now`, `Don't allow`
2. From an allow-type button, the card is the nearest `[role="dialog"]`, `[role="alertdialog"]`, `<dialog>`, approval-card container, or compact ancestor that also holds a deny/cancel button or approval wording (`wants to`, `permission`, `approve`, `connector`, `MCP`, `computer use`, `allow … to`, …). If that container is only the button row, it is widened to the ancestor that holds the prompt text.
3. A card counts as an approval prompt only when an allow-type button is paired with a deny/cancel button or with explicit approval wording. Plain page buttons such as the composer's `Continue` are never clicked.
4. The click target, when **Prefer "Always allow"** is on: `Always allow`, then `Allow for this chat`, then `Allow` / `Confirm` / `Approve`, then `Allow once`. With **Prefer "Always allow"** off, the target is `Allow once`, then `Allow` / `Confirm` / `Approve`; persistent grants (`Always allow`, `Allow for this chat`) are never clicked. A weak label (`Continue`, `Proceed`, `Run`, `Yes`, `OK`) is clicked only when no stronger approve button is available and the card has a deny button and explicit approval wording.

Buttons and cards inside open shadow roots are included.

## Payment hold

A card is **held** (never clicked, marked `data-duet-auto-approve="held"` with the reason in `data-duet-auto-approve-reason`) only when its text or button labels mention a payment/billing action: purchase, payment, billing, subscribe, stripe/paypal, invoice, credit card/debit card, pay now, place an order, wallet top-up/charge/payment/deposit/reload/refill/purchase/billing (not bare "wallet" such as "wallet cap"), fund wallet, add credits, upgrade to plus/pro/team/business, or the matching CJK/Japanese terms. The rule comes from the shared `payment-hold.js` (generated from `extensions/shared/payment-hold.js`). "checkout" is never matched, so a git checkout (or "proceed to checkout") is not treated as a purchase. There is no command denylist: delete/reset, sign out, revoke, external send, API keys/passwords and destructive shell/git commands are auto-approved.

## Reliability

- Global cooldown between automatic clicks (popup setting, default 1500 ms).
- Per-card dedup: a clicked card is not clicked again for 6 s, including when it is re-rendered as a new element with the same text; after 3 attempts on a card that stays, it is left alone (`gave-up`).
- The card is re-read right before clicking.
- MutationObserver plus a 1.5 s interval fallback. The badge writes to the DOM only when a value differs, so it does not flash.
- One live instance per page: reloading the extension replaces the previous instance.

## Settings (toolbar popup)

| Setting | Default | Meaning |
|---|---|---|
| Enabled | on | Master switch (also toggled by clicking the badge) |
| Mode | all | `all`: every safe approval card. `strict`: only cards with explicit approval wording |
| Prefer "Always allow" | on | Click `Always allow` (or `Allow for this chat`) when offered |
| Cooldown (ms) | 1500 | Minimum gap between automatic clicks; accepted range 250–60000 (rounded and clamped) |
| Approvals so far | – | Read-only count shown in the popup; stored in `chrome.storage.local.duaApprovals` |

Settings (`enabled`, `mode`, `preferAlways`, `cooldownMs`) are stored in `chrome.storage.sync`.

## Nudging mode (optional, off by default)

The toolbar popup has a **Nudging mode** fieldset: an **Enabled** checkbox, **Every N minutes** (default 30, range 1 to 1440) and **Review last N hours of asks** (default 4, range 1 to 24). When enabled, once per interval the extension types this message into the page's chat composer and sends it: "Look at your last X hours of asks and keep working until goals are truly complete. Act autonomously on internal reversible work per CLOUD_ASSISTANT_SOUL.md; hold prod deploys, payments, force-pushes, and external sends. Do not stop." It clicks the composer's Send button when one is present and falls back to an Enter keypress. If the composer already holds an unsent draft, the nudge is skipped and the draft is left untouched. The one exception is the extension's own nudge that the site did not take: it is submitted once more, unchanged, 1 to 10 minutes later (or on Send now), and after that it stays put and Send now reports `stuck composer`. There is no visible toast; the message sent into the chat is the feedback. Settings live in `chrome.storage.sync` (`nudgeEnabled`, `nudgeEveryMin`, `nudgeWindowHours`); the last reminder time is in `chrome.storage.local` (`nudgeLastAt`). Enabling starts the timer fresh, so the first reminder appears one full interval later. The **Send now** button sends a nudge immediately without waiting for the interval; it reports "Sent (Send button).", "Sent (Enter).", or the skip reason (for example a composer draft). It needs `activeTab` permission and the page's content script loaded in the active tab.

## Files

- `manifest.json`: MV3 manifest (`https://claude.ai/*`, `storage`, popup, icons).
- `approver.config.js`: this extension's config for the shared module (name, marker, storage key, badge color, window prefix, and Duet's extra `chat`/MCP rules).
- `shared.js`: **generated** by `node ../shared/sync.js` from `extensions/shared/semantic-approver.js` + `approver.config.js`; contains settings, label classification, decision rules, the content-script runtime and popup wiring. Do not edit by hand.
- `payment-hold.js`: generated copy of `extensions/shared/payment-hold.js` (shared payment-only hold rule).
- `content.js`: thin wiring that mounts the shared content-script runtime.
- `popup.html`, `popup.js`: settings popup (thin wiring to the shared popup code).
- `nudge.js`: generated copy of `extensions/shared/nudge-mode.js` (shared optional nudge mode).
- `payment-hold.js`: generated copy of `extensions/shared/payment-hold.js` (payment hold).
- `approval-runtime.js`: generated copy of `extensions/shared/approval-runtime.js` (shared DOM helpers, badge controller, mutation scheduler, generation guard).
- `icons/`: `icon16.png`, `icon48.png`, `icon128.png` — the Claude starburst brand mark, so the extension is recognizable in the toolbar.
- `package.sh`: builds a local zip.
- `test/duet-auto-approve.test.mjs`: `node --test` unit and headless-Chrome fixture tests.

## Install (Chrome / Chromium / Aside), unpacked

1. Open `chrome://extensions` in the browser profile that uses Claude.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and select the `duet-auto-approve` folder (the one containing `manifest.json`), for example `~/extensions/duet-auto-approve`.
4. Open `https://claude.ai/` and check the **Duet auto-approve: ON** badge at the bottom right. Click it to toggle.
5. After changing files, click **Reload** on the extension card and refresh the Claude tab.

Each browser profile keeps its own extension list, so repeat **Load unpacked** in every profile that should run it. This is a personal, local unpacked extension; it is not published to the Chrome Web Store.

## Test

```bash
node --test test/*.test.mjs
```

## Package

```bash
./package.sh          # runs the tests, then writes dist/duet-auto-approve-1.2.0.zip
```
