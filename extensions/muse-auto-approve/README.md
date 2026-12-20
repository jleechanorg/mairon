# Muse Auto-Approve 2.0.0 (MV3 Extension)

Behavioral clone of the installed **Auto Approve for Muse 1.6.0** extension, hardened so approvals "just work".
It is an independent reimplementation: it reuses Muse's own DOM markers and the 1.6.0 setting names, but contains none of the original extension's code, key, or store metadata.

Runs on `https://muse.ai/*` and `https://*.muse.ai/*` (the same match patterns as 1.6.0).

## What it clones from 1.6.0

- **Card detection** with Muse's markers: `[data-testid="hatch-inline-approval-card"]` (excluding the background "needs review" surface `[data-hatch-background-approval-surface="true"]`), combined-card items `[role="button"][aria-expanded]` with a primary action `[data-hatch-approval-primary-action="true"]`, the "more allow options" menu `[aria-haspopup="menu"]`, panel previews `button[aria-expanded="false"]`, and the avatar `[data-hatch-avatar-interaction="true"]`. Unmarked cards fall back to walking up from a Deny/Reject button.
- **Button choice**: Always allow / Allow / Allow once labels in English, Traditional/Simplified Chinese and Japanese; connector action buttons are recognised by the primary-action marker; broad "always allow everything" options are never picked.
- **MAIN-world bridge** (`bridge.js`) reads Muse's React approval data and marks cards with `data-maa-approval-id`, `data-maa-policy`, `data-maa-site`, `data-maa-purchase`, `data-maa-state`, per-button `data-maa-option-kind` / `data-maa-label-kind` / `data-maa-scope`, and all pending ids on `<html data-maa-pending>`. Purchases are detected from Muse's structured data in any language.
- **Settings** use the 1.6.0 storage layout: `chrome.storage.sync` keys `enabled`, `mode` (`all` | `trusted`), `preferAlways`, `openBackground`, `includeActions`, `sites`, `chats`, `actions`; `chrome.storage.local` key `allowOnce`. Trust lists (sites with subdomains, chats, actions/policies, chat scoping) work as in 1.6.0 when `mode` is `trusted`.
- **Background approvals**: when approvals wait in other chats or scheduled tasks, it opens the review banner / Approvals tab / avatar so they can be handled (`openBackground`).
- Popup to change the settings.

## What 2.0.0 changes / hardens

- Fresh installs default to `mode: "all"` and `includeActions: true`, so website and connector approvals are approved without first building a trust list. Setting `mode: "trusted"` restores 1.6.0's trust-list behaviour.
- Purchases, checkout, payments and billing are always held (only a popup "just this once" key in `allowOnce` can approve one). `git checkout` is not mistaken for a checkout.
- Configurable denylist holds destructive commands (`rm -r`/`rm -rf`, `git reset --hard`, `git checkout -f`, `git clean -f`, `git branch -D`, force-push; `--force-with-lease` allowed, `mkfs`, `dd if=`, `DROP TABLE`). Override with `maaDenyPatterns` (array of regex strings) in `chrome.storage.local`. A card carrying `data-maa-deny` is held.
- If the bridge cannot read React data for an action card, 2.0.0 falls back to the text rules instead of holding the card, so approvals are not stuck.
- Reliability: MutationObserver (including open shadow roots) plus a 1.5 s interval fallback; cards inside open shadow roots are found; one click per combined card per round with a 1 s settle window; a clicked card/approval id is not clicked again for 5 s, including when Muse re-renders the card as a new node; the card is re-read right before clicking.
- Status badge (`Muse auto-approve: ON · N · held M`) only updates the DOM when its text changes, so it does not flash. Click it to toggle `enabled`.
- The old `maaEnabled` switch from 1.0.0 of this folder is carried over once.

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
./package.sh          # runs node --test, then writes dist/muse-auto-approve-2.0.0.zip
```

To install from the zip, unzip it and load the unzipped folder with **Load unpacked**.

## Tests

```bash
node --test test/*.test.js
```

Unit tests cover the manifest, icons, real Muse selectors, `mode`, `includeActions`, `preferAlways`, trust lists, purchase and denylist holds, and label matching. Headless-Chrome tests run the real scripts against fixtures built with Muse's card markup: Always allow preference, connector primary buttons, menu-hidden Always allow, holds, settings, dedup, shadow DOM, and the badge toggle.
