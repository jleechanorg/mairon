# Mairon

Mairon brings chats, tracked work, and review decisions into one workspace. This repository contains the iOS and macOS app, the desktop web UI and local proxy, the Rust runtime, and Python integration tools.

See [Mairon's guide](mairon/README.md) for setup and the [desktop guide](mairon/desktop/README.md) for the web UI. The original directory layout keeps shared fixtures, scripts, and the application project relative to each other. Dot remains an optional external integration. No environment or account credentials are included; follow the setup docs to configure your own.

## Muse

Muse pauses on approval cards, so unattended or scheduled Muse tasks can stall waiting for a manual click. To reduce those manual approval prompts, use the [Auto Approve for Muse](https://chromewebstore.google.com/detail/muse-auto-approve/hbcimibdadjhancbpjibbhnhlcflmoii) browser extension (`muse-auto-approve`, [source](https://github.com/homieyangg/muse-auto-approve)), which clicks Allow on muse.ai approval cards.

Run it in **"Only what I trust"** mode, where new sites, actions, and chats still pause for you to approve. Avoid **"Allow everything"** combined with **"Include actions"**: in that combination, a checkout prompt phrased like a site-access request can be approved when the page's bridge data is missing, and an unmarked Allow/Deny dialog that names a domain can be auto-clicked.

## Auto-approver Chrome extensions

All auto-approver browser extensions live under [`extensions/`](extensions/). Each is a personal Manifest V3 extension loaded unpacked; none is published to the Chrome Web Store.

| Folder | Extension | Targets | What it approves |
|---|---|---|---|
| [`extensions/muse-auto-approve`](extensions/muse-auto-approve/) | Muse Auto-Approve 2.0.0 | `https://muse.ai/*`, `https://*.muse.ai/*` | Muse approval cards, using Muse's own card markers plus a MAIN-world bridge that reads Muse's approval data. Clicks **Always allow** (when preferred) or **Allow / Allow once**. Settings: enabled, mode (`all` or `trusted`), `includeActions`, `preferAlways`, `openBackground`, trust lists. |
| [`extensions/gemini-agent-auto-approve`](extensions/gemini-agent-auto-approve/) | Gemini Agent Auto-Approve 1.2.0 | `https://gemini.google.com/*` | Gemini Agent **Run Command** approval cards. Clicks **Allow**. |
| [`extensions/dot-auto-approve`](extensions/dot-auto-approve/) | Dot Auto-Approve 1.0.0 | `https://chatgpt.com/*`, `https://chat.openai.com/*` | ChatGPT Dot tool, connector and action approval prompts, matched semantically (an allow-type button such as **Always allow**, **Allow once**, **Allow**, **Approve** or **Confirm**, paired with a deny/cancel button or approval wording, inside a dialog or compact card). Settings: enabled, mode (`all` or `strict`), `preferAlways`, cooldown. |
| [`extensions/duet-auto-approve`](extensions/duet-auto-approve/) | Duet Auto-Approve 1.0.0 | `https://claude.ai/*` | Claude / Claude Duet tool, connector, MCP and computer-use approval prompts, matched semantically like Dot Auto-Approve (an allow-type button such as **Always allow**, **Allow for this chat**, **Allow once**, **Allow**, **Approve** or **Confirm**, paired with a deny/cancel button or approval wording, inside a dialog or compact card). Settings: enabled, mode (`all` or `strict`), `preferAlways`, cooldown. |

### Safety guardrails

- **Muse Auto-Approve** always holds purchases, checkout, payments and billing, and holds destructive commands (`rm -r`, `git reset --hard`, `git checkout -f`, `git clean -f`, `git branch -D`, force-push, `mkfs`, `dd if=`, `DROP TABLE`). The command denylist can be overridden with `maaDenyPatterns` in `chrome.storage.local`.
- **Gemini Agent Auto-Approve** holds destructive `rm -rf` outside `/tmp` or `/working_dir`, `sudo`, `mkfs`, `dd if=`, force-push, `git reset --hard`, `git clean -f`, `git branch -D`, `gh repo delete`, `gh api -X DELETE`, `DROP`/`TRUNCATE`, `gcloud`/`kubectl delete`, shutdown/reboot, `curl | sh`, and logout.
- **Dot Auto-Approve** never clicks cards about purchases, checkout, payments, billing or subscriptions; delete/remove/erase/reset; sign out/log out; revoke/disconnect; sending, posting, publishing, emailing or DMs; passwords or API keys; or destructive commands. Held cards are marked `data-dot-auto-approve="held"` and left for a person.
- **Duet Auto-Approve** uses the same denylist as Dot Auto-Approve: it never clicks cards about purchases, checkout, payments, billing or subscriptions; delete/remove/erase/reset; sign out/log out; revoke/disconnect; sending, posting, publishing, emailing or DMs; passwords or API keys; or destructive commands. Held cards are marked `data-duet-auto-approve="held"` and left for a person.
- All four use a cooldown and per-card deduplication so a card is not clicked twice or in a loop, and show a corner badge (`… auto-approve: ON · N`) that does not flash. Clicking the badge toggles the extension on or off.

### Install (Load unpacked, in Aside or Chrome)

1. Copy or pull this repository, for example to `~/projects/mairon`, and optionally copy the extension folder to `~/extensions/<name>`.
2. Open `chrome://extensions` in the browser profile that should use it.
3. Turn on **Developer mode** (top right).
4. Click **Load unpacked** and select the extension folder, the one that contains `manifest.json` (for example `extensions/dot-auto-approve`).
5. Open the target site and check that the corner badge appears.
6. For Muse, disable the older store extension **Auto Approve for Muse** (1.6.0) in the same profile so both do not click the same card.

Each browser profile keeps its own extension list, so repeat **Load unpacked** once in every profile that should run the extension.

### Updating

1. Pull the latest `main`.
2. If the extension was loaded from a copied folder such as `~/extensions/<name>`, copy the updated folder over it again.
3. On `chrome://extensions`, click **Reload** (circular arrow) on the extension card.
4. Refresh the target site's tabs so the new content script attaches.

### Tests

```sh
(cd extensions/muse-auto-approve && node --test test/*.test.js)
(cd extensions/gemini-agent-auto-approve && node --test)
(cd extensions/dot-auto-approve && node --test test/*.test.mjs)
(cd extensions/duet-auto-approve && node --test test/*.test.mjs)
```

## Checks

From the root, with Python 3.12, Node 22 and Rust 1.89 or later:

```sh
(cd mairon/desktop && npm ci && npm test && npm run build)
python -m unittest discover -s tests -p 'test_mairon_*.py'
python -m unittest mairon.desktop.test_server
cargo test --locked --manifest-path mairon/runtime/Cargo.toml
```

To also test the installed Dot capability, set `MAIRON_TEST_DOT_SCRIPT` to its script path. On a Mac with Xcode, `swift test --package-path mairon` runs the Swift core tests. The GitHub Actions build checks use an iPhone simulator and do not sign or publish an app.

The older monorepo continues to host its existing review branches and release setup. This repository's build workflow does not authorize or perform a merge or deploy.
