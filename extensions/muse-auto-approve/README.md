# Muse Auto-Approve (MV3 Extension)

Auto-clicks **Always allow** (preferred) or **Allow** on Muse approval cards on `https://muse.ai/*` and `https://*.muse.ai/*`, including the task-wide "Allow Muse to access the web for this task?" card and connector action cards. A configurable denylist holds purchase/payment/billing cards and destructive actions for human review. Clicks are deduplicated per card, and a clickable status badge (`Muse auto-approve: ON · N`) toggles the extension without flashing.

This is a personal, local unpacked extension. It is not published to the Chrome Web Store.

## Safety denylist

A card is left unclicked and marked `held` when its text matches a denylist pattern, or when it (or a descendant) carries `data-maa-purchase` or `data-maa-deny`:
- Purchases: purchase, checkout, payment, pay now/with, credit/debit card, billing, subscribe/subscription, upgrade plan, buy, place order, Stripe, PayPal
- Destructive: `rm -r`/`rm -rf`, `git checkout -f`, `git reset --hard`, `git clean -f`, `git branch -D`, force-push (`--force-with-lease` is allowed), delete/drop/destroy/wipe/erase/truncate/purge, `mkfs`, `dd if=`, shutdown, reboot, deactivate, logout/sign out, revoke

Override the patterns by setting `maaDenyPatterns` (array of case-insensitive regex source strings) in `chrome.storage.local`.

## Enable / disable

- Click the status badge on the Muse page, or
- Set `maaEnabled` to `false`/`true` in `chrome.storage.local`.

## Install (Chrome / Chromium / Aside), unpacked

1. Open `chrome://extensions`.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and select the `extensions/muse-auto-approve` folder from this repo.
4. Open Muse and check that the **Muse auto-approve: ON** badge appears at the bottom right.
5. After updating the files, click **Reload** on the extension card and refresh the Muse tab.

## Package

```bash
./package.sh          # runs node --test, then writes dist/muse-auto-approve-1.0.0.zip
```

To install from the zip, unzip it and load the unzipped folder with **Load unpacked**.

## Tests

```bash
node --test test/*.test.js
```

Covers the manifest and icon sizes, auto-approval of the web-access and standard approval cards, blocking of purchase and destructive cards, the configurable denylist, the disable switch, and click deduplication.
