# Muse Auto-Approve 2.1.0 (MV3 Extension)

See also: [Auto-approve Chrome extensions](../README.md) for the extension comparison and shared install, update and packaging notes.

Behavioral clone of the installed **Auto Approve for Muse 1.6.0** extension, hardened so approvals "just work".
It is an independent reimplementation: it reuses Muse's own DOM markers and the 1.6.0 setting names, but contains none of the original extension's code, key, or store metadata.

Runs on `https://muse.ai/*` and `https://*.muse.ai/*` (the same match patterns as 1.6.0).

## What it clones from 1.6.0

- **Card detection** with Muse's markers: `[data-testid="hatch-inline-approval-card"]` (excluding the background "needs review" surface `[data-hatch-background-approval-surface="true"]`), combined-card items `[role="button"][aria-expanded]` with a primary action `[data-hatch-approval-primary-action="true"]`, the "more allow options" menu `[aria-haspopup="menu"]`, panel previews `button[aria-expanded="false"]`, and the avatar `[data-hatch-avatar-interaction="true"]`. Unmarked cards fall back to walking up from a Deny/Reject button.
- **Button choice**: Always allow / Allow / Allow once labels in English, Traditional/Simplified Chinese and Japanese; connector action buttons are recognised by the primary-action marker. When Muse's structured option data is present, broad grants (`connector_all_actions` scope or `allow_all_web_access_for_this_task` label) are never picked; label-only fallback matches the same `ALWAYS_RE` / `ONCE_RE` regexes (the Japanese branch excludes labels containing `すべて`).
- **MAIN-world bridge** (`bridge.js`) reads Muse's React approval data and marks cards with `data-maa-approval-id`, `data-maa-policy`, `data-maa-site`, `data-maa-host`, `data-maa-purchase`, `data-maa-state`, per-button `data-maa-option-kind` / `data-maa-label-kind` / `data-maa-scope`, and all pending ids on `<html data-maa-pending>`. Purchases are detected from Muse's structured data in any language.
- **Settings** use the 1.6.0 storage layout: `chrome.storage.sync` keys `enabled`, `mode` (`all` | `trusted`), `preferAlways`, `openBackground`, `includeActions`, `sites`, `chats`, `actions`; `chrome.storage.local` keys `allowOnce`, `maaApprovals` (plus the legacy `maaEnabled` fallback, below). Trust lists (sites with optional subdomains, chats, actions/policies, and chat scoping) are consulted in both modes; in `trusted` mode they are the only path to approval.
- **Background approvals**: when approvals wait in other chats or scheduled tasks, it opens the review banner / Approvals tab / avatar so they can be handled (`openBackground`).
- **Popup**: changes `enabled`, `mode`, `includeActions`, `preferAlways` and `openBackground`, and shows the `maaApprovals` count ("Approvals so far"). Trust lists and `allowOnce` have no popup controls and are edited via `chrome.storage`.

## What 2.1.0 changes / hardens

- Fresh installs default to `mode: "all"` and `includeActions: true`, so website and connector approvals are approved without first building a trust list. Setting `mode: "trusted"` restores 1.6.0's trust-list behaviour.
- Payment/billing cards are always held (a key listed in `chrome.storage.local.allowOnce` grants one approval for that card, as in 1.6.0's "just this once"; once used, the key is removed. The bundled popup has no control for `allowOnce`). The shared payment rule (`payment-hold.js`, from `extensions/shared/payment-hold.js`) matches purchases, payments, billing, subscriptions, orders, wallet top-ups (plus CJK/Japanese terms). "checkout" is never matched, so a git checkout (or "proceed to checkout") is not treated as a purchase. There is no command denylist: destructive commands and every other non-payment card are approved.
- If the bridge cannot read React data for an action card, 2.0.0 falls back to the text rules instead of holding the card, so approvals are not stuck.
- Reliability: MutationObserver (including open shadow roots) plus a 1.5 s interval fallback; cards inside open shadow roots are found; one click per combined card per round with a 1 s settle window; a clicked card/approval id is not clicked again for 5 s, including when Muse re-renders the card as a new node; the card is re-read right before clicking.
- Status badge (`Muse auto-approve: ON · N`, with `· held M` appended while cards are held) writes to the DOM only when a value changes, so it does not flash. Click it to toggle `enabled` (stored in `chrome.storage.sync`).
- If `sync.enabled` is unset, a legacy `maaEnabled` boolean in `chrome.storage.local` (from 1.0.0 of this folder) is used as the enabled value. It is not written back to sync automatically.

## Nudging mode (optional, off by default)

The toolbar popup has a **Nudging mode** fieldset: an **Enabled** checkbox, **Every N minutes** (default 20, range 1 to 1440) and **Review last N hours of asks** (default 4, range 1 to 24). When enabled, once per interval the extension types this message into the page's chat composer and sends it: "Look at your last X hours of asks and keep working until goals are truly complete. Act autonomously on internal reversible work per CLOUD_ASSISTANT_SOUL.md; hold prod deploys, payments, force-pushes, and external sends. Do not stop." It clicks the composer's Send button when one is present and falls back to an Enter keypress. If the composer already holds an unsent draft, the nudge is skipped and the draft is left untouched. The one exception is the extension's own nudge that the site did not take: it is submitted once more, unchanged, 1 to 10 minutes later (or on Send now), and after that it stays put and Send now reports `stuck composer`. There is no visible toast; the message sent into the chat is the feedback. Settings live in `chrome.storage.sync` (`nudgeEnabled`, `nudgeEveryMin`, `nudgeWindowHours`); the last reminder time is in `chrome.storage.local` (`nudgeLastAt`). Enabling starts the timer fresh, so the first reminder appears one full interval later. The **Send now** button sends a nudge immediately without waiting for the interval; it reports "Sent (Send button).", "Sent (Enter).", or the skip reason (for example a composer draft). It needs `activeTab` permission and the page's content script loaded in the active tab.

## Install (Chrome / Chromium / Aside), unpacked

1. Open `chrome://extensions`.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and select the `extensions/muse-auto-approve` folder.
4. If the original "Auto Approve for Muse" is enabled in the same profile, disable it so both do not click the same card.
5. Open Muse and check the **Muse auto-approve: ON** badge at the bottom right.
6. After changing files, click **Reload** on the extension card and refresh the Muse tab.

This is a personal, local unpacked extension; it is not published to the Chrome Web Store.

## Package

```bash
./package.sh          # runs node --test, then writes dist/muse-auto-approve-2.1.0.zip
```

The zip contains the runtime files at the archive root (`manifest.json`, `payment-hold.js`, `approval-runtime.js`, `shared.js`, `nudge.js`, `content.js`, `bridge.js`, `popup.html`, `popup.js`, `icons/`, `README.md`). Unzip it into its own folder and load that folder with **Load unpacked**.

## Tests

```bash
node --test test/*.test.js
```

Unit tests cover the manifest, icons, real Muse selectors, `mode`, `includeActions`, `preferAlways`, trust lists, payment holds (destructive commands are approved), and label matching. Headless-Chrome tests run the real scripts against fixtures built with Muse's card markup: Always allow preference, connector primary buttons, menu-hidden Always allow, holds, settings, dedup, shadow DOM, and the badge toggle. Browser tests are skipped when no Chrome/Chromium binary is found (override with `CHROME_BIN=/path/to/chrome`).
